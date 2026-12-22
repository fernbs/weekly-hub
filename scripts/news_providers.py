"""Model-specific HTTP, pacing and backoff. Only dated public passages leave the job."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
import os
import re
import time

import requests


@dataclass(frozen=True)
class Model:
    provider: str
    name: str
    interval: float
    limit: int


ROUTER_MODELS = ("google/gemma-4-31b-it:free", "google/gemma-4-26b-a4b-it:free", "openrouter/free")


def free_allowance():
    """Read only the remaining request count. Never print the API key or response body."""
    try:
        response = requests.get("https://openrouter.ai/api/v1/key", timeout=8, allow_redirects=False,
                                headers={"Authorization": "Bearer "+os.environ["OPENROUTER_API_KEY"].strip()})
        if response.status_code == 200:
            remaining = response.json()["data"]["free_model_daily_requests"]["remaining"]
            if type(remaining) is int and remaining>=0:
                return remaining
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    return None


def configured():
    models = []
    if os.getenv("GROQ_API_KEY", "").strip():
        for name in dict.fromkeys([os.getenv("NEWS_MODEL") or "openai/gpt-oss-120b",
                                   "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]):
            models.append(Model("groq", name, 3.2 if name.startswith("qwen/") else 6.1, 95))
    if os.getenv("OPENROUTER_API_KEY", "").strip():
        models.append(Model("openrouter", "openrouter/free", 3.2, 45))
    if os.getenv("GEMINI_API_KEY", "").strip():
        models.extend([Model("google", "gemini-3.5-flash-lite", 4.2, 175),
                       Model("google", "gemini-3.1-flash-lite", 4.2, 150),
                       Model("google", "gemini-helium", 12.2, 50),
                       Model("google", "gemma-4-26b-a4b-it", 6.2, 50),
                       Model("google", "gemma-4-31b-it", 5, 65),
                       Model("google", "gemini-3.8-flash", 12.2, 30)])
    if (os.getenv("CLOUDFLARE_AI_TOKEN","").strip()
            and re.fullmatch("[0-9a-fA-F]{32}", os.getenv("CLOUDFLARE_ACCOUNT_ID",""))):
        models.append(Model("cloudflare","@cf/meta/llama-3.3-70b-instruct-fp8-fast",4,45))
    return models


def request(model, prompt, story, schema, timeout):
    message = json.dumps(story, ensure_ascii=False, separators=(',', ':'))
    if model.provider == "google":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model.name}:generateContent"
        headers = {"x-goog-api-key": os.environ["GEMINI_API_KEY"].strip()}
        data = {"systemInstruction": {"parts": [{"text": prompt}]},
                "contents": [{"role": "user", "parts": [{"text": message}]}],
                "generationConfig": {"maxOutputTokens": 1800, "responseMimeType": "application/json",
                                     "responseJsonSchema": schema, "thinkingConfig": {"thinkingLevel": "LOW"}}}
        if model.name.startswith("gemma-"):
            # Gemma does not require the Gemini structured-output extension.
            shape = {"tipo":"noticia", **{k:{"texto":"...", "refs":[1]} for k in ("hecho","lectura","cierre")},
                     "prueba_cierre":"fragmento literal de la fuente"}
            guide = prompt+"\nDevuelve solo JSON con esta forma exacta. "+json.dumps(shape)
            data = {"contents":[{"role":"user","parts":[{"text":guide},{"text":message}]}],
                    "generationConfig":{"maxOutputTokens":1500, "temperature":0.1}}
    else:
        data = {"model": model.name, "temperature": 0,
                "messages": [{"role": "system", "content": prompt}, {"role": "user", "content": message}],
                "response_format": {"type": "json_schema", "json_schema":
                                    {"name": "noticia", "strict": True, "schema": schema}}}
        if model.provider == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            key = os.environ["GROQ_API_KEY"]
            data.update(max_completion_tokens=1200,
                        reasoning_effort="none" if model.name.startswith("qwen/") else "low")
        elif model.provider == "cloudflare":
            account = os.environ["CLOUDFLARE_ACCOUNT_ID"]
            url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/v1/chat/completions"
            key = os.environ["CLOUDFLARE_AI_TOKEN"]
            data.update(max_tokens=1100, response_format={"type":"json_schema","json_schema":schema})
        elif model.provider == "openrouter":
            url = "https://openrouter.ai/api/v1/chat/completions"
            key = os.environ["OPENROUTER_API_KEY"]
            # Some free providers use the entire completion allowance for
            # reasoning. Reserve enough output and make the shape explicit.
            data["messages"][0]["content"] += (
                '\nResponde únicamente con un objeto JSON según este esquema: '
                + json.dumps(schema, ensure_ascii=False))
            # One zero-price route and one quota across all three choices.
            del data["model"]
            data.update(models=list(ROUTER_MODELS), response_format={"type":"json_object"},
                        max_tokens=2400, reasoning={"effort":"none","exclude":True},
                        provider={"max_price":{"prompt":0, "completion":0, "request":0}})
        else:
            raise ValueError("Unknown provider")
        headers = {"Authorization": f"Bearer {key.strip()}"}
    return requests.post(url, headers=headers, json=data, timeout=timeout, allow_redirects=False)


def decode(model, response):
    data = response.json()
    if model.provider == "google":
        parts = data["candidates"][0]["content"]["parts"]
        content = "".join(p["text"] for p in parts if not p.get("thought"))
    else:
        choice = data["choices"][0]
        if choice.get("finish_reason") == "length":
            raise ValueError("truncated")
        content = choice["message"]["content"]
        if isinstance(content,list):
            content = "".join(p.get("text","") for p in content if p.get("type")=="text")
        if isinstance(content,dict):
            return content
        if not content:
            raise ValueError("empty response")
    if model.name.startswith("gemma-") or model.provider=="openrouter":
        content = re.sub(r"^\s*<think>.*?</think>\s*", "",content,flags=re.S)
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content)
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        raise ValueError("malformed JSON") from None


def backoff(response, failures):
    """Respect server delays, including HTTP dates and Google's RetryInfo."""
    base = 8 if response.status_code == 503 else 15
    delay = min(600, base * (2 ** min(failures - 1, 6)))
    retry = response.headers.get("retry-after")
    if retry:
        try:
            delay = max(delay, float(retry) + 1)
        except (ValueError, TypeError):
            try:
                delay = max(delay, (parsedate_to_datetime(retry) - datetime.now(timezone.utc)).total_seconds() + 1)
            except (TypeError, ValueError, OverflowError):
                pass
    if response.status_code == 429:
        try:
            for d in response.json()["error"].get("details", []):
                value = d.get("retryDelay", "")
                if re.fullmatch(r"\d+(?:\.\d+)?s", value):
                    delay = max(delay, float(value[:-1]) + 1)
                if any("perday" in i.get("quotaId","").lower() for i in d.get("violations", [])):
                    return float("inf")
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
    return delay


class Pool:
    def __init__(self):
        self.models = configured()
        self.ready = dict.fromkeys(self.models, 0)
        self.calls = Counter()
        self.failures = Counter()
        self.stats = Counter()
        self.deadline = time.monotonic() + int(os.getenv("NEWS_BUDGET_SECONDS", "1200"))

    def send(self, model, prompt, story, schema):
        self.calls[model] += 1
        self.ready[model] = time.monotonic() + model.interval
        try:
            response = request(model, prompt, story, schema,
                               min(65 if model.provider=="openrouter" else 35, max(1, self.deadline - time.monotonic())))
        except requests.RequestException:
            self.failures[model] += 1
            self.ready[model] = time.monotonic() + min(600, 40 * 2**min(4,self.failures[model]))
            self.stats[f"{model.name} network"] += 1
            return None
        status = response.status_code
        if status != 200:
            self.stats[f"{model.name} HTTP {status}"] += 1
            self.failures[model] += 1
            delay = backoff(response, self.failures[model])
            if status in (401, 402, 403, 404) or (status == 400 and self.failures[model] >= 2):
                delay = float("inf")
            self.ready[model] = time.monotonic() + delay
            print(f"  {model.name} HTTP {status}, pause {delay:.0f}s")
            return None
        self.failures[model] = 0
        return response
