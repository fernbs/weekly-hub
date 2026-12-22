"""Madrid newsletter delivery. The edition and the send receipt are independent."""
from datetime import datetime
import json
from pathlib import Path
import os
import sys
import time
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
EDITION = Path("data/news.json")
RECEIPT = Path("state/mail-date.txt")


def now():
    return datetime.now(MADRID)


def target(day, hour=7, minute=0):
    return day.astimezone(MADRID).replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)


def action(start, last_sent, manual=False):
    if manual:
        return "preview"
    start = start.astimezone(MADRID)
    if last_sent == start.date().isoformat():
        return "skip"
    # Bound waiting within the six-hour runner limit, including DST changes.
    if target(start).timestamp() - start.timestamp() > 5.25 * 3600:
        return "skip"
    return "morning"


def wait_until(when):
    delay = when.timestamp() - time.time()
    if delay > 0:
        print(f"Waiting until {when.isoformat()}", flush=True)
        time.sleep(delay)


def authorized():
    return os.environ.get("GITHUB_EVENT_NAME") == "schedule" or (
        os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and os.environ.get("DELIVERY") == "true")


def gate():
    start = now()
    mode = action(start, RECEIPT.read_text().strip(), manual=not authorized())
    print(f"{start.isoformat()} -> {mode}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"mode={mode}", file=out)
    if mode == "morning":
        wait_until(target(start, 5, 30))
        if now() >= target(start):
            print("::warning::Late start. Deliver as soon as the edition is ready.")


def deliver(preview=False):
    from news_aggregator import generate_email_html, send_email
    start = now()
    day = start.date().isoformat()
    if not preview and (not authorized() or RECEIPT.read_text().strip() == day):
        print("No delivery due")
        return
    data = json.loads(EDITION.read_text())
    generated = datetime.fromisoformat(data["generated"]).astimezone(MADRID)
    if not data["articles"] or generated.date() != start.date():
        raise SystemExit("Missing or stale morning edition")
    articles = [dict(x, summary=x, image_url=x.get("image")) for x in data["articles"]]
    body = generate_email_html(articles, {"summarized": len(articles)})
    print(f"Prepared {len(articles)} stories, {len(body.encode())} bytes")
    if preview:
        return
    deadline = target(start)
    wait_until(deadline)
    # SMTP retries stay in the same serialized workflow. A later run can
    # recover an unsuccessful delivery even if the web edition already exists.
    for delay in (0, 60, 180, 300, 600):
        if delay:
            time.sleep(delay)
        current = now()
        if current < deadline or current.date() != start.date():
            raise SystemExit("Clock or edition date changed")
        if send_email(f"La Guía Ferlín · {deadline:%d/%m/%Y}", body):
            RECEIPT.write_text(day + "\n")
            print(f"SMTP accepted {now().isoformat()}")
            return
    raise SystemExit("SMTP failed. No receipt written. Next trigger will retry.")


if __name__ == "__main__":
    {"gate": gate, "deliver": deliver, "preview": lambda: deliver(True)}[sys.argv[1]]()
