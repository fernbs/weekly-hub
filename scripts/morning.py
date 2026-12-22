"""Schedule the Madrid edition independently of GitHub's queue time."""
from datetime import datetime
import json
from pathlib import Path
import os
import sys
import time
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
EDITION = Path("data/news.json")


def now():
    return datetime.now(MADRID)


def target(day, hour=7, minute=0):
    return day.astimezone(MADRID).replace(hour=hour, minute=minute, second=0, microsecond=0, fold=0)


def action(start, last, manual=False):
    if manual:
        return 'preview'
    start = start.astimezone(MADRID)
    if last and last.astimezone(MADRID).date() == start.date():
        return 'skip'
    seconds = target(start).timestamp() - start.timestamp()
    if seconds > 5.5 * 3600:
        return 'skip'
    return 'morning' if seconds > 0 else 'preview'


def wait_until(when):
    delay = when.timestamp() - time.time()
    if delay > 0:
        print(f"Waiting until {when.isoformat()}", flush=True)
        time.sleep(delay)


def gate():
    start = now()
    last = None
    if EDITION.exists():
        stamp = json.loads(EDITION.read_text())['generated']
        last = datetime.fromisoformat(stamp)
        if last.tzinfo is None:  # Older editions on Actions used naive UTC.
            last = last.replace(tzinfo=ZoneInfo('UTC'))
    mode = action(start, last, os.environ['GITHUB_EVENT_NAME'] != 'schedule')
    print(f"{start.isoformat()} -> {mode}")
    with open(os.environ['GITHUB_OUTPUT'], 'a') as f:
        print(f'mode={mode}', file=f)
    if mode == 'morning':
        wait_until(target(start, 6, 25))
    elif mode == 'preview' and os.environ['GITHUB_EVENT_NAME'] == 'schedule':
        print("::warning::Late start. Publishing on the web only.")


def deliver(preview=False):
    from news_aggregator import generate_email_html, send_email
    data = json.loads(EDITION.read_text())
    generated = datetime.fromisoformat(data['generated']).astimezone(MADRID)
    if not data['articles'] or generated.date() != now().date():
        raise SystemExit("Missing or stale morning edition")
    articles = [dict(x, summary=x, image_url=x.get('image')) for x in data['articles']]
    body = generate_email_html(articles, {'summarized': len(articles)})
    print(f"Prepared {len(articles)} stories, {len(body.encode())} bytes")
    if preview or os.environ.get('GITHUB_EVENT_NAME') != 'schedule':
        return
    deadline = target(generated)
    wait_until(deadline)
    if not 0 <= time.time() - deadline.timestamp() < 60:
        raise SystemExit("Missed the Madrid 07:00 window. Refusing late delivery.")
    if not send_email(f"La Guía Ferlín · {deadline:%d/%m/%Y}", body):
        raise SystemExit("Delivery failed")


if __name__ == '__main__':
    {'gate': gate, 'deliver': deliver, 'preview': lambda: deliver(preview=True)}[sys.argv[1]]()
