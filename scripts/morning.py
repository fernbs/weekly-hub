"""Madrid newsletter delivery. The edition and the send receipt are independent."""
from datetime import datetime, timedelta
import json
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
from zoneinfo import ZoneInfo

MADRID = ZoneInfo("Europe/Madrid")
EDITION = Path("data/news.json")
RECEIPT = Path("state/mail-date.txt")
COVERAGE = Path("coverage.json")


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


def head_start():
    """Split overnight waiting across runners, including the 25-hour autumn day."""
    start = now()
    if authorized() and RECEIPT.read_text().strip() != start.date().isoformat():
        wait_until(target(start, 3, 0))


def gate():
    start = now()
    mode = action(start, RECEIPT.read_text().strip(), manual=not authorized())
    print(f"{start.isoformat()} -> {mode}")
    with open(os.environ["GITHUB_OUTPUT"], "a") as out:
        print(f"mode={mode}", file=out)
    if mode == "morning":
        wait_until(target(start, 5, 0))
        # Leave time for a second pass even when GitHub starts late.
        first_seconds = max(180, min(1800, int(target(start, 6, 32).timestamp() - now().timestamp())))
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            print(f"first_seconds={first_seconds}", file=out)
        if now() >= target(start):
            print("::warning::Late start. Deliver as soon as the edition is ready.")


def verified_gain(first, candidate, report, day):
    """Only promote a larger same-day edition preserving every accepted article."""
    if datetime.fromisoformat(candidate["generated"]).astimezone(MADRID).date() != day:
        raise ValueError("Wrong recovery date")
    saved = {x["url"]: x for x in first["articles"] if x.get("conclusion")}
    refreshed = {x["url"]: x for x in candidate["articles"]}
    if not refreshed or len(refreshed) != len(candidate["articles"]) or candidate["count"] != len(refreshed):
        raise ValueError("Duplicate or incomplete recovery")
    if any(not x.get(k) for x in refreshed.values() for k in ("title","que_paso","lectura","conclusion")):
        raise ValueError("Incomplete briefing")
    if any(refreshed.get(url) != item for url,item in saved.items()):
        raise ValueError("Existing briefing changed")
    if set(refreshed) != {x["url"] for x in report if x["status"]=="complete"}:
        raise ValueError("Coverage does not match the recovery")
    return len(refreshed) - len(saved)


# All Madrid times. Each slot is a checkpoint, not a separate Actions trigger.
SLOTS = ((5,15), (5,30), (5,45), (6,0), (6,15), (6,30), (6,42))
MIN_SECONDS = 180


def recovery_window(start, rehearsal):
    if rehearsal:
        # Exercise the same recovery pipeline without waiting for tomorrow.
        return [start, start], start + timedelta(minutes=16)
    return [target(start,h,m) for h,m in SLOTS], target(start,6,50)


def sync_feeds():
    """Fetch only today's successful main-branch reader jobs. A slow Mac never gates delivery."""
    folder = os.getenv("MORNING_FEEDS")
    if not folder or not os.getenv("GH_TOKEN"):
        return
    root = Path(folder)
    env = {k:os.environ[k] for k in ("PATH","HOME","GH_TOKEN") if k in os.environ}
    def github(*args):
        return subprocess.check_output(["gh","run",*args,"--repo","fernbs/weekly-hub"],
                                       env=env,timeout=8,text=True,stderr=subprocess.DEVNULL)
    try:
        root.mkdir(exist_ok=True,parents=True)
        checks = json.loads(github("list","--workflow","feed-check.yml","--branch","main",
                         "--event","workflow_dispatch","--status","success","--limit","8",
                         "--json","databaseId,displayTitle,createdAt"))
        today = now().date()
        for row in checks:
            if row["displayTitle"]!="Madrid public feeds":
                continue
            if datetime.fromisoformat(row["createdAt"].replace("Z","+00:00")).astimezone(MADRID).date()!=today:
                continue
            run_id = str(int(row["databaseId"]))
            dest = root / (run_id+".json")
            if dest.exists():
                break
            with tempfile.TemporaryDirectory(dir=root) as work:
                github("download",run_id,"-n","public-feeds","-D",work)
                source = Path(work)/"feeds.json"
                if source.is_symlink() or source.stat().st_size>100000:
                    raise ValueError("Invalid public feed size")
                if not isinstance(json.loads(source.read_text()),list):
                    raise ValueError("Invalid feed format")
                source.replace(dest)
                print("Loaded local public feeds",run_id,flush=True)
            break
    except (OSError,ValueError,TypeError,KeyError,subprocess.SubprocessError) as exc:
        print("Optional feed not available",type(exc).__name__,flush=True)


def recover(rehearsal=False):
    """Retry in one runner. Coalesce missed slots and never block the send window."""
    start = now()
    day = start.date()
    if rehearsal:
        if authorized() or os.getenv("GITHUB_EVENT_NAME") != "workflow_dispatch":
            raise ValueError("Rehearsal is preview-only")
    elif not authorized() or RECEIPT.read_text().strip()==day.isoformat():
        print("No recovery due")
        return
    slots, cutoff = recovery_window(start, rehearsal)
    if start >= cutoff:
        print("Late start, prioritizing first edition")
        return
    first = json.loads(EDITION.read_text())
    if not first["articles"] or datetime.fromisoformat(first["generated"]).astimezone(MADRID).date()!=day:
        raise ValueError("Missing or stale initial edition")
    initial = sum(bool(x.get("conclusion")) for x in first["articles"])
    completed = 0
    while slots:
        slot = slots.pop(0)
        if not rehearsal:
            wait_until(slot)
        current = now()
        if current.date() != day:
            break
        # If a late start took us past several windows, run just one now.
        while not rehearsal and slots and slots[0] <= current:
            slot = slots.pop(0)
        limit = slots[0] if slots and not rehearsal else cutoff
        if not rehearsal and (completed == 0 or current >= target(current,6,15)):
            sync_feeds()
            current = now()
        remaining = int((limit-current).total_seconds())
        if remaining < MIN_SECONDS:
            continue
        seconds = min(remaining, 480 if rehearsal else 900)
        number = completed + 1
        print(f"Recovery {number} at {current.isoformat()}, {seconds}s available", flush=True)
        try:
            gain = recover_once(day, cutoff, seconds, number, final=not slots)
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            print(f"::warning::Recovery {number} failed ({type(exc).__name__}). Keeping last edition.")
            if rehearsal:
                raise
            continue
        completed += 1
        print(f"Recovery {number}: +{gain} validated briefings")
    total = sum(bool(x.get("conclusion")) for x in json.loads(EDITION.read_text())["articles"])
    print(f"Recovery complete: {completed} passes, {initial} -> {total} briefings")
    if rehearsal and completed != 2:
        raise RuntimeError("Incomplete rehearsal")


def recover_once(day, cutoff, remaining, number, final):
    # The child can write only its staged edition. A timeout, a partial write
    # or a provider failure cannot corrupt the first pass.
    first = json.loads(EDITION.read_text())
    with tempfile.TemporaryDirectory(dir=EDITION.parent) as tmp:
        work = Path(tmp).resolve()
        source = work / "reference"
        source.mkdir()
        (work / "data").mkdir()
        shutil.copyfile(EDITION, source / "news.json")
        shutil.copyfile(COVERAGE, source / "coverage.json")
        env = dict(os.environ, RETRY_FOLDER=str(source), COVERAGE_PATH="coverage.json",
                   ONLY_ROUTER="false", INCLUDE_FRESH="true",
                   REVIEW_DRAFT="false", MORNING_ROUND=str(number),
                   FINAL_ROUND="true" if final else "false",
                   NEWS_BUDGET_SECONDS=str(remaining-75))
        env.pop("GH_TOKEN",None)
        script = Path(__file__).resolve().with_name("news_aggregator.py")
        subprocess.run([sys.executable, "-u", str(script)], cwd=work, env=env,
                       timeout=remaining, check=True)
        updated = work / "data/news.json"
        report = work / "coverage.json"
        gain = verified_gain(first, json.loads(updated.read_text()), json.loads(report.read_text()), day)
        if now() >= cutoff:
            return 0
        # Retain new pending URLs even when the editor added no summaries.
        # If promotion fails, put the original report back beside its edition.
        report.replace(COVERAGE)
        if gain:
            try:
                updated.replace(EDITION)
            except OSError:
                (source / "coverage.json").replace(COVERAGE)
                raise
        return gain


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
    from edition_file import attachment
    file = attachment(data["articles"],start.date())
    if file:
        print(f"Full edition {file[0]} ({len(file[1])} bytes)")
    body = generate_email_html(articles, {"summarized": len(articles),"file":file[0] if file else ""})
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
        if send_email(f"La Guía Ferlín · {deadline:%d/%m/%Y}", body, file):
            RECEIPT.write_text(day + "\n")
            print(f"SMTP accepted {now().isoformat()}")
            return
    raise SystemExit("SMTP failed. No receipt written. Next trigger will retry.")


if __name__ == "__main__":
    {"feeds": sync_feeds, "head_start": head_start, "gate": gate, "recover": recover, "rehearse": lambda: recover(True), "deliver": deliver, "preview": lambda: deliver(True)}[sys.argv[1]]()
