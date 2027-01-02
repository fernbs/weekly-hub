"""Optional launchd companion. Read public publisher excerpts, never the mailbox."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse, urljoin
from zoneinfo import ZoneInfo
import json
import os
import re
import subprocess
import sys

from bs4 import BeautifulSoup
import feedparser

MADRID = ZoneInfo("Europe/Madrid")
GH = str(Path.home()/".local/bin/gh")
FEEDS = {"The Guardian AI":"https://www.theguardian.com/technology/artificialintelligenceai/rss",
         "Hipertextual":"https://hipertextual.com/feed",
         "The PRP":"https://www.theprp.com/feed/"}
SECTIONS = {"Europa Press Ciencia":"https://www.europapress.es/ciencia/",
            "Europa Press Tecnología":"https://www.europapress.es/portaltic/"}


def read(url):
    # curl uses the Mac's verified system trust store.
    return subprocess.check_output(["/usr/bin/curl","-q","--proto","=https","-fsSL",
                                    "--max-time","14","--max-filesize","6000000",url],timeout=17)


def rows(source, base, cutoff, now):
    if source in FEEDS:
        for e in feedparser.parse(read(base)).entries:
            parsed = urlparse(e.get("link",""))
            stamp = e.get("published_parsed") or e.get("updated_parsed")
            if not stamp or parsed.netloc!=urlparse(base).netloc or parsed.scheme!="https":
                continue
            if source=="The PRP" and not re.fullmatch(r"/\d{4}/\d\d/\d\d/[^?#]+",parsed.path):
                continue
            date = datetime(*stamp[:6])
            if cutoff<=date<=now and e.get("title"):
                excerpt = BeautifulSoup(e.get("summary",""),"html.parser").get_text(" ",strip=True)
                yield dict(source=source,date=date.isoformat(),title=e.title,url=e.link,description=excerpt[:1200])
    else:
        page = BeautifulSoup(read(base),"html.parser")
        seen = set()
        for a in page.select('a[href*="noticia-"]'):
            url = urlparse(urljoin(base,a["href"]))._replace(query="",fragment="").geturl()
            match = re.search(r"-(\d{14})\.html$",url)
            title = a.get("title") or a.get_text(" ",strip=True)
            if not url.startswith(base) or url in seen or not match or len(title)<20:
                continue
            local = datetime.strptime(match[1],"%Y%m%d%H%M%S").replace(tzinfo=MADRID)
            date = local.astimezone(timezone.utc).replace(tzinfo=None)
            if not cutoff<=date<=now:
                continue
            seen.add(url)
            try:
                doc = BeautifulSoup(read(url),"html.parser")
                body = doc.select_one('[itemprop="articleBody"]')
                lead = " ".join(x.get_text(" ",strip=True) for x in body.select("p")[:3]) if body else ""
            except subprocess.SubprocessError:
                lead = ""
            yield dict(source=source,date=date.isoformat(),title=title,url=url,description=lead[:750])
            if len(seen)>=12:
                break


def collect(now):
    sources = []
    for name,url in {**FEEDS,**SECTIONS}.items():
        try:
            sources.append(list(rows(name,url,now-timedelta(hours=30),now)))
        except Exception as exc:
            print("Optional feed unavailable",name,type(exc).__name__)
    # Interleave publishers, leaving headroom for the dispatch envelope.
    output = []
    for i in range(max(map(len,sources),default=0)):
        for group in sources:
            if i<len(group) and len(json.dumps(output+[group[i]],ensure_ascii=False).encode())<=56000:
                output.append(group[i])
    return output


def main():
    now = datetime.now(MADRID)
    if "--test" not in sys.argv and not (4*60+20<=now.hour*60+now.minute<6*60+38):
        return
    articles = collect(now.astimezone(timezone.utc).replace(tzinfo=None))
    print(now.isoformat(),"Public feeds",Counter(x["source"] for x in articles),flush=True)
    if not articles or "--check" in sys.argv:
        return
    payload = json.dumps(dict(rss_snapshot=json.dumps(articles,ensure_ascii=False)),ensure_ascii=False)
    token = subprocess.check_output([GH,"auth","token","--hostname","github.com","--user","fernbs"],
                                    text=True,timeout=12).strip()
    subprocess.run([GH,"workflow","run","feed-check.yml","--repo","fernbs/weekly-hub","--ref","main","--json"],
                   text=True,input=payload,check=True,timeout=30,
                   env=dict(os.environ,GH_TOKEN=token,GH_PROMPT_DISABLED="1"))


if __name__=="__main__":
    main()
