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


def configured():
    models = []
    if os.getenv("GROQ_API_KEY", "").strip():
        for name in dict.fromkeys([os.getenv("NEWS_MODEL") or "openai/gpt-oss-120b",
                                   "qwen/qwen3.8-27b", "openai/gpt-oss-20b"]):
            models.append(Model("groq", name, 3.2 if name.startswith("qwen/") else 6.1, 95))
    if os.getenv("GEMINI_API_KEY", "").strip():
        models.extend([Model("google", "gemini-3.5-flash-lite", 4.2, 175),
                       Model("google", "gemini-3.1-flash-lite", 4.2, 150),
                       Model("google", "gemma-4-31b-it", 5, 65),
                       Model("google", "gemini-3.8-flash", 12.2, 30)])
    if os.getenv("OPENROUTER_API_KEY", "").strip():
        models.append(Model("openrouter", "openrouter/free", 3.2, 45))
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
        else:
            url = "https://openrouter.ai/api/v1/chat/completions"
            key = os.environ["OPENROUTER_API_KEY"]
            data.update(max_tokens=1450, provider={"require_parameters": True,
                        "max_price": {"prompt": 0, "completion": 0, "request": 0}})
        headers = {"Authorization": f"Bearer {key.strip()}"}
    return requests.post(url, headers=headers, json=data, timeout=timeout, allow_redirects=False)


def decode(model, response):
    data = response.json()
    if model.provider == "google":
        parts = data["candidates"][0]["content"]["parts"]
        content = "".join(p["text"] for p in parts if not p.get("thought"))
    else:
        content = data["choices"][0]["message"]["content"]
    if model.name.startswith("gemma-"):
        content = re.sub(r"^\s*```(?:json)?\s*|\s*```\s*$", "", content)
    return json.loads(content)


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
        self.retryable = False
        self.models = configured()
        self.ready = dict.fromkeys(self.models, 0)
        self.calls = Counter()
        self.failures = Counter()
        self.stats = Counter()
        self.deadline = time.monotonic() + int(os.getenv("NEWS_BUDGET_SECONDS", "1200"))

    def can_resume(self, wait_limit=90):
        now = time.monotonic()
        return any(self.calls[m] < m.limit and self.ready[m] <= now + wait_limit
                   and max(now,self.ready[m]) < self.deadline - 3 for m in self.models)

    def next_model(self, tried, rejected, wait_limit=12):
        now = time.monotonic()
        available = [m for m in self.models if self.calls[m] < m.limit
                     and self.ready[m] < self.deadline - 2 and m not in tried]
        if not available or now >= self.deadline - 2:
            return None
        # A new provider can correct a mistake faster than a repeat from the same model.
        model = min(available, key=lambda m: (max(now, self.ready[m]), m.provider in rejected))
        delay = self.ready[model] - now
        if delay > wait_limit:
            return None
        if delay > 0:
            time.sleep(delay)
        return model

    def send(self, model, prompt, story, schema):
        self.calls[model] += 1
        self.ready[model] = time.monotonic() + model.interval
        try:
            response = request(model, prompt, story, schema,
                               min(16, max(1, self.deadline - time.monotonic())))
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
