# -*- coding: utf-8 -*-
"""
news_aggregator.py — La Guía Ferlín daily news.

Pipeline:
  1. Read RSS feeds (clean source names, correct encoding).
  2. Deduplicate by title.
  3. Drop pure noise (sports/gossip) — full coverage of the
     SOURCES list otherwise, no personal-interest topic filtering.
  4. Fetch full article text (BeautifulSoup, not regex) + og:image.
  5. Write sourced Spanish briefings. Keep links separate when evidence is thin.
  6. Export data/news.json for the hub.
  7. The scheduled job handles delivery separately in morning.py.
"""

import feedparser
import requests
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import os
from pathlib import Path
import re
import json
import html
from difflib import SequenceMatcher

from collections import Counter
from urllib.parse import urlparse, urljoin
from concurrent.futures import ThreadPoolExecutor
import news_evidence as evidence
import news_editor as editor
import news_providers as providers
from bs4 import BeautifulSoup

import taste_profile as tp

# ============================================================
# FEEDS — clean display name + language per source.
# Fixes the old mojibake source names (feed titles were garbled).
# ============================================================
SOURCES = [
    # Metal / music
    {"url": "https://www.theprp.com/feed/",                                        "name": "The PRP",                    "lang": "en"},
    # General news (English)
    {"url": "https://www.nytimes.com/services/xml/rss/nyt/HomePage.xml",          "name": "New York Times",             "lang": "en"},
    {"url": "https://www.nytimes.com/services/xml/rss/nyt/Science.xml",           "name": "NYT Science",                "lang": "en"},
    {"url": "https://www.nytimes.com/services/xml/rss/nyt/Technology.xml",        "name": "NYT Tech",                   "lang": "en"},
    # General news (Spanish)
    {"url": "https://feeds.elpais.com/mrss-s/pages/ep/site/elpais.com/portada",   "name": "El País",                    "lang": "es"},
    {"url": "https://feeds.bbci.co.uk/mundo/rss.xml",                             "name": "BBC Mundo",                  "lang": "es"},
    {"url": "https://www.eldiario.es/rss/",                                       "name": "elDiario.es",                "lang": "es"},
    {"url": "https://maldita.es/feed/",                                           "name": "Maldita.es",                 "lang": "es"},
    {"url": "https://www.europapress.es/rss/rss.aspx?ch=66", "name": "Europa Press Nacional", "lang": "es"},
    {"url": "https://www.europapress.es/rss/rss.aspx?ch=69", "name": "Europa Press Internacional", "lang": "es"},
    {"url": "https://www.europapress.es/ciencia/", "name": "Europa Press Ciencia", "lang": "es", "listing": True, "channel": "298"},
    {"url": "https://www.europapress.es/portaltic/", "name": "Europa Press Tecnología", "lang": "es", "listing": True, "channel": "564"},
    # AI / tech Spanish
    {"url": "https://www.robotitus.com/feed/",                                    "name": "Robotitus",                  "lang": "es"},
    {"url": "https://www.xataka.com/index.xml",                                   "name": "Xataka",                     "lang": "es"},
    {"url": "https://hipertextual.com/feed",                                      "name": "Hipertextual",               "lang": "es"},
    # AI / tech English
    {"url": "https://www.theguardian.com/technology/artificialintelligenceai/rss","name": "The Guardian AI",            "lang": "en"},
    {"url": "https://www.technologyreview.com/feed/",                             "name": "MIT Tech Review",            "lang": "en"},
    {"url": "https://arstechnica.com/feed/",                                      "name": "Ars Technica",               "lang": "en"},
    {"url": "https://www.theverge.com/rss/index.xml",                             "name": "The Verge",                  "lang": "en"},
    {"url": "https://www.wired.com/feed/rss",                                     "name": "Wired",                      "lang": "en"},
    # Science
    {"url": "https://www.iflscience.com/rss/ifls-latest-rss.xml",                 "name": "IFLScience",                 "lang": "en"},
    {"url": "https://futurism.com/feed",                                          "name": "Futurism",                   "lang": "en"},
]

HOURS_BACK = 30  # a little over a day, to absorb feed/publish delays

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36")


# ============================================================
# UTILITIES
# ============================================================
def clean_html(text):
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"\s+([,.;:!?»”])", r"\1", text)
    return re.sub(r"([¿¡«“])\s+", r"\1", text)


def similar(a, b):
    return SequenceMatcher(None, a.lower(), b.lower()).ratio()


MUSIC = "The PRP"


def same_story(a, b):
    # Similar tour or release headlines can concern different bands.
    if MUSIC in (a.get("source"), b.get("source")):
        return a["title"].casefold() == b["title"].casefold()
    episodes = [re.search(r"\bep(?:isode|isodio)?\.?\s*(\d+)\b", x["title"], re.I) for x in (a,b)]
    if all(episodes) and episodes[0][1] != episodes[1][1]:
        return False
    return similar(a["title"], b["title"]) > 0.72


def eligible_news(article):
    return editor.eligible(article) and not tp.is_news_noise(
        article["title"], article.get("description", ""), article.get("source", ""))


def processing_order(articles):
    # Request priority is independent of the order readers see.
    counts = Counter()
    def rank(article):
        name = article["source"]
        counts[name] += 1
        return 0 if name == MUSIC else counts[name]
    return sorted(articles, key=rank)


def digest_order(items):
    music = [x for x in items if x["source"] == MUSIC]
    others = [x for x in items if x["source"] != MUSIC]
    return others[:3] + music + others[3:]


def remove_duplicates(articles):
    unique = []
    for article in articles:
        if not any(article["url"] == u["url"] or same_story(article, u) for u in unique):
            unique.append(article)
    return unique


def _decode(resp):
    """Decode a response body with the right charset (fixes mojibake)."""
    enc = resp.encoding
    if not enc or enc.lower() == "iso-8859-1":
        enc = resp.apparent_encoding or "utf-8"
    try:
        return resp.content.decode(enc, errors="replace")
    except (LookupError, TypeError):
        return resp.content.decode("utf-8", errors="replace")


# ============================================================
# RSS
# ============================================================
def rss_text(entry, source):
    lead = max((clean_html(entry.get(field) or "")
                for field in ("summary","description","subtitle")),key=len)
    for part in entry.get("content", []):
        content = BeautifulSoup(part.get("value", ""), "html.parser")
        paragraphs = content.find_all("p")
        body = "\n".join(clean_html(p.get_text(" ",strip=True)) for p in paragraphs) if paragraphs else clean_html(content.get_text(" ",strip=True))
        body = re.sub(r" +([,.;:!?])",r"\1",body)
        # feedparser maps NYT media:description to a plain text content entry.
        # It is a caption, never a replacement for the publisher's article lead.
        if (source in ("New York Times","NYT Science","NYT Tech")
                and entry.get("media_content") and part.get("type")=="text/plain"):
            topic = evidence.words(entry.get("title","")+" "+lead)
            if (lead and len(body)>=55 and not evidence.redundant(lead,body)
                    and topic & evidence.words(body)
                    and not re.search(r"\b(?:file photo|archive|illustration|undated|stock photo)\b",body,re.I)):
                lead += "\n"+body
        elif len(body)>len(lead):
            lead = body
    return lead


def cached_entries(src, url):
    """Public feed only. Ignore undated entries and links outside the publisher."""
    response = requests.get("https://api.rss2json.com/v1/api.json",params={"rss_url":url},timeout=7)
    response.raise_for_status()
    data = response.json()
    if data.get("status") != "ok" or data.get("feed",{}).get("url") != url:
        raise ValueError("No matching RSS feed")
    for item in data["items"][:10]:
        try:
            link = urlparse(item["link"])
            base = urlparse(src["url"])
            if (link.scheme != "https" or link.netloc != base.netloc or not link.path.startswith("/")
                    or (src.get("listing") and not link.path.startswith(base.path))):
                continue
            stamp = datetime.strptime(item["pubDate"],"%Y-%m-%d %H:%M:%S")
            entry = feedparser.FeedParserDict(title=item["title"],link=item["link"],
                       summary=item.get("description",""),content=[{"value":item.get("content","")}],
                       published_parsed=stamp.timetuple())
            enclosure = item.get("enclosure") or {}
            image = item.get("thumbnail") or (enclosure.get("link") if isinstance(enclosure,dict) else "")
            if image and image.startswith("https://"):
                entry.media_thumbnail = [{"url":image}]
            yield entry
        except (ValueError,TypeError,KeyError,AttributeError):
            continue


def supplemental_entries(payload, cutoff):
    """Only dated excerpts from the five approved public sources."""
    allowed = {x["name"]:x for x in SOURCES if x.get("listing") or x["name"] in ("The Guardian AI","Hipertextual",MUSIC)}
    for row in json.loads(payload):
        src = allowed[row["source"]]
        parsed = urlparse(row["url"])
        if (parsed.scheme!="https" or parsed.netloc!=urlparse(src["url"]).netloc
                or not parsed.path.startswith("/") or not row["title"]
                or (src.get("listing") and not parsed.path.startswith(urlparse(src["url"]).path))):
            raise ValueError("Invalid publisher link")
        if src["name"]==MUSIC and not re.fullmatch(r"/\d{4}/\d\d/\d\d/[^?#]+",parsed.path):
            raise ValueError("Invalid music link")
        date = datetime.fromisoformat(row["date"])
        if cutoff <= date <= datetime.utcnow():
            yield dict(source=src["name"],language=src["lang"],url=row["url"],date=date,
                       title=clean_html(row["title"]),description=clean_html(row["description"])[:1200],
                       rss_image="")


def section_entries(src, page):
    """Include new section stories even if the corresponding RSS has gone stale."""
    base = urlparse(src["url"])
    seen = set()
    for anchor in page.select('a[href*="noticia-"]'):
        link = urljoin(src["url"],anchor["href"])
        parsed = urlparse(link)
        if (parsed.scheme != "https" or parsed.netloc != base.netloc or
                not parsed.path.startswith(base.path) or parsed.path in seen):
            continue
        stamp = re.search(r"-(\d{14})\.html$",parsed.path)
        title = clean_html(anchor.get("title") or anchor.get_text(" ",strip=True))
        if not stamp or len(title)<20:
            continue
        try:
            local = datetime.strptime(stamp[1],"%Y%m%d%H%M%S").replace(tzinfo=ZoneInfo("Europe/Madrid"))
        except ValueError:
            continue
        seen.add(parsed.path)
        yield feedparser.FeedParserDict(title=title,link=parsed._replace(query="",fragment="").geturl(),
                                        published_parsed=local.utctimetuple())


def feed_entries(src, headers, cutoff):
    url = src["url"]
    if src.get("listing"):
        # A section page and its official feed can fail independently.
        url = "https://www.europapress.es/rss/rss.aspx?ch="+src["channel"]
        try:
            resp = requests.get(src["url"],headers={"User-Agent":UA},timeout=10)
            resp.raise_for_status()
            page = BeautifulSoup(_decode(resp),"html.parser")
            yield from section_entries(src,page)
        except requests.RequestException as exc:
            print("Unavailable section",src["name"],type(exc).__name__)
    fresh = False
    try:
        for entry in direct_entries(dict(src,url=url),headers,cutoff):
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            if stamp and datetime(*stamp[:6]) >= cutoff:
                fresh = True
            yield entry
    except requests.RequestException as exc:
        print("Unavailable feed",src["name"],type(exc).__name__)
        fresh = False
    if not fresh and (src.get("listing") or src["name"] in ("The Guardian AI","Hipertextual",MUSIC)):
        # No reader credentials or article URLs are sent to the aggregator.
        if not os.getenv("PUBLIC_FEED_BACKUP"):
            return
        try:
            cached = list(cached_entries(src,url))
            print("Public RSS backup",src["name"],len(cached))
            yield from cached
        except (requests.RequestException,ValueError,TypeError,KeyError,AttributeError) as exc:
            print("RSS backup unavailable",src["name"],type(exc).__name__)


def direct_entries(src, headers, cutoff):
    seen = set()
    for page in range(1, 7 if src["name"] == MUSIC else 2):
        url = src["url"] if page == 1 else src["url"].rstrip("/") + f"/?paged={page}"
        try:
            resp = requests.get(url, headers=headers, timeout=15)
        except (requests.Timeout,requests.ConnectionError):
            if src["name"] != MUSIC:
                raise
            print(f"Retrying {MUSIC} page {page} after connection failure")
            resp = requests.get(url, headers=headers, timeout=20)
        resp.raise_for_status()
        fresh = False
        for entry in feedparser.parse(resp.content).entries:
            link = entry.get("link")
            if not link or link in seen:
                continue
            seen.add(link)
            stamp = entry.get("published_parsed") or entry.get("updated_parsed")
            if stamp and datetime(*stamp[:6]) >= cutoff:
                fresh = True
            yield entry
        if not fresh:
            break


def fetch_articles():
    all_articles = []
    cutoff = datetime.utcnow() - timedelta(hours=HOURS_BACK)
    headers = {"User-Agent": UA,
               "Accept": "application/rss+xml, application/xml, text/xml, */*"}

    for src in SOURCES:
        source_name, lang = src["name"], src["lang"]
        print(f"Fetching: {source_name}")
        try:
            for entry in feed_entries(src, headers, cutoff):
                pub_date = None
                if getattr(entry, "published_parsed", None):
                    pub_date = datetime(*entry.published_parsed[:6])
                elif getattr(entry, "updated_parsed", None):
                    pub_date = datetime(*entry.updated_parsed[:6])
                if pub_date and (pub_date < cutoff or pub_date > datetime.utcnow() + timedelta(minutes=15)):
                    continue

                description = rss_text(entry,source_name)
                rss_image = ""
                if getattr(entry, "media_thumbnail", None):
                    rss_image = entry.media_thumbnail[0].get("url", "")
                elif getattr(entry, "media_content", None):
                    rss_image = entry.media_content[0].get("url", "")
                elif getattr(entry, "enclosures", None):
                    for enc in entry.enclosures:
                        if enc.get("type", "").startswith("image/"):
                            rss_image = enc.get("href", enc.get("url", ""))
                            break

                title = clean_html(entry.get("title", ""))
                # Live blogs often bury the actual update after a generic banner.
                title = re.sub(r"^.{0,90}\ben directo\s*\|\s*(?=.{35,})", "", title, flags=re.I)
                url = entry.get("link", "")
                if (title and url.startswith(("https://", "http://"))
                        and not re.search(r"/(?:deportes|gente|sports?|escaparate|ofertas-y-descuentos|branded|coupons|deals)/", url, re.I)):
                    all_articles.append({
                        "title": title,
                        "url": url,
                        "description": description,
                        "source": source_name,
                        "language": lang,
                        "date": pub_date,
                        "rss_image": rss_image,
                    })
        except Exception as e:
            print(f"  Error fetching {source_name}: {e}")

    payloads = []
    if (os.getenv("AUDIT_SENT") == "true" or os.getenv("REVIEW_DRAFT") == "true") and os.getenv("GITHUB_EVENT_PATH"):
        inputs = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text()).get("inputs",{})
        payloads.append(inputs.get("rss_snapshot") or "[]")
    folder = os.getenv("MORNING_FEEDS")
    if folder:
        for path in sorted(Path(folder).glob("*.json")):
            try:
                payloads.append(path.read_text(encoding="utf-8"))
            except (OSError,ValueError):
                print("Unreadable optional feed")
    for payload in payloads:
        try:
            additions = list(supplemental_entries(payload,cutoff))
            print("Supplemental feeds",Counter(x["source"] for x in additions))
            all_articles.extend(additions)
        except (ValueError,TypeError,KeyError,AttributeError):
            print("Rejected invalid optional feed")
    # Prefer the original metadata, retaining useful text even when the
    # publisher listing appeared before its own RSS entry.
    live = {}
    for item in all_articles:
        match = live.setdefault(item["url"],item)
        if len(item["description"])>len(match["description"]):
            match["description"] = item["description"]
        if not match.get("rss_image"):
            match["rss_image"] = item.get("rss_image","")
    all_articles = list(live.values())
    all_articles.sort(key=lambda x: x["date"] or datetime.min, reverse=True)
    unique = remove_duplicates(all_articles)
    print(f"\nTotal: {len(all_articles)} -> unique: {len(unique)}")
    return unique, len(all_articles)


# ============================================================
# ARTICLE CONTENT + IMAGE
# ============================================================
def structured_body(soup, url):
    """Use a single matching story, never recommended articles or a different URL."""
    candidates = []
    for node in soup.select('script[type="application/ld+json"]'):
        try:
            obj = json.loads(node.get_text())
        except (ValueError, RecursionError):
            continue
        queue = obj if isinstance(obj, list) else [obj]
        for item in queue:
            if not isinstance(item, dict):
                continue
            if isinstance(item.get('@graph'),list):
                queue.extend(item['@graph'])
            if not re.search(r'\b(?:NewsArticle|Article|ReportageNewsArticle|TechArticle|BlogPosting)\b', str(item.get('@type',''))):
                continue
            body = item.get('articleBody')
            if not isinstance(body,str) or len(body)<180 or item.get("isAccessibleForFree") in (False, "False", "false"):
                continue
            page = item.get("mainEntityOfPage")
            link = item.get("url") or (page.get("@id") if isinstance(page,dict) else page)
            if not isinstance(link,str) or not link.startswith(("http://","https://")):
                continue
            parsed, expected = urlparse(link), urlparse(url)
            if (parsed.hostname, parsed.path.rstrip('/')) != (expected.hostname, expected.path.rstrip('/')):
                continue
            candidates.append("\n".join(clean_html(t) for t in body.splitlines() if t.strip()))
    return candidates[0] if len(candidates)==1 else ""


def fetch_article_content_and_image(url):
    if not url:
        return "", ""
    try:
        resp = requests.get(url, headers={"User-Agent": UA}, timeout=15)
        resp.raise_for_status()
        if urlparse(resp.url).hostname != urlparse(url).hostname:
            return "", ""
        text = _decode(resp)
        soup = BeautifulSoup(text, "html.parser")

        image_url = ""
        og = soup.find("meta", property="og:image")
        if og and og.get("content"):
            image_url = og["content"].strip()

        structured = structured_body(soup, url)
        # Drop boilerplate before pulling paragraphs.
        for tag in soup(["script", "style", "nav", "header", "footer", "aside", "form"]):
            tag.decompose()

        if len(soup.find_all("article")) > 1 and not soup.select_one('[itemprop="articleBody"], .article-body, .entry-content'):
            return structured, image_url
        root = soup.select_one('[itemprop="articleBody"], .article-body, .entry-content') or soup.find("article") or soup.find("main")
        if not root:
            return structured, image_url
        for extra in root.select("aside, .related, .recommended, .newsletter, .comments, .advertisement"):
            extra.decompose()
        parts = []
        music = urlparse(url).hostname in ("www.theprp.com", "theprp.com")
        if music:
            for embed in root.select(".instagram-media, .twitter-tweet, .tiktok-embed"):
                embed.decompose()
        for p in root.find_all("p"):
            if p.find_parent(["figure", "aside"]) or (not music and p.find_parent("blockquote")):
                continue
            t = clean_html(p.get_text(" ", strip=True))
            if music:
                # Keep the first dates in tour lists without folding the entire
                # itinerary into one paragraph too large for the evidence check.
                if t.startswith("A post shared by "):
                    continue
                if len(t) > 800 and p.find("br"):
                    t = " | ".join(x.strip() for x in re.split(r"<br\s*/?>", str(p))[:8])
                    t = clean_html(t)
            # Skip short/boilerplate lines (cookie notices, share prompts...).
            if len(t) > 34 and not re.search(r"(cookie|newsletter|suscr|subscribe|©|\bshare\b)", t, re.I):
                parts.append(t)

        body = "\n".join(parts[:35])
        return (structured if len(body)<450 and len(structured)>len(body) else body), image_url
    except Exception as e:
        print(f"  Could not fetch content: {e}")
        return "", ""


desk = editor.Editor()


def material(article, fetched=None):
    if os.getenv("RSS_ONLY"):
        content, image = "", ""
    else:
        content, image = fetched if fetched is not None else fetch_article_content_and_image(article["url"])
    sources = [(origin, evidence.focus(article["url"], editor.passages(article["title"], body)))
               for origin, body in (("article",content),("rss",article.get("description","")))]
    origin, passages = max(sources, key=lambda pair:sum(map(len,pair[1][1:])))
    if article.get("source") == MUSIC:
        passages = passages[:1] + [sentence for part in passages[1:] for sentence in evidence.BOUNDARY.split(part)]
    date = article.get("date")
    return origin, passages, date.isoformat()+"Z" if date else "", image or article.get("rss_image","")


def summarize_article(article, fetched=None):
    if not editor.eligible(article):
        return None, ""
    origin, passages, date, image = material(article, fetched)
    result = desk.write(passages,date)
    return render_result(article["title"], origin, passages, image, result)


def render_result(title, origin, passages, image, result):
    if result == "descartar":
        return None, image
    if isinstance(result,dict):
        return dict(result, origin=origin, selection="editor"), image
    # Keep useful links without presenting incomplete extracts as reporting.
    if (len(passages)>1 and evidence.words(title) & evidence.words(" ".join(passages[1:]))
            and any(not evidence.redundant(title,p) for p in passages[1:])):
        return dict(que_paso="", datos=[], lectura="", conclusion="",
                    origin=origin, selection="link"), image
    return None, image


# ============================================================
# JSON EXPORT
# ============================================================
def export_json(summaries):
    os.makedirs("data", exist_ok=True)
    articles = []
    for item in summaries:
        s = item["summary"]
        articles.append({
            "title": item["title"],
            "url": item["url"],
            "image": item.get("image_url", ""),
            "source": item["source"],
            "language": item.get("language", "es"),
            "origin": s["origin"],
            "published": item.get("published", ""),
            "que_paso": s["que_paso"],
            "datos": s["datos"],
            "lectura": s["lectura"],
            "conclusion": s["conclusion"],
        })
    articles.sort(key=lambda x: not x["conclusion"])
    payload = {"generated": datetime.now(ZoneInfo("Europe/Madrid")).isoformat(), "count": len(articles), "articles": articles}
    with open("data/news.json", "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    print(f"Wrote data/news.json ({len(articles)} articles)")


# ============================================================
# EMAIL — dark design mirroring index.html
# ============================================================
_C = {
    "bg":    "#0e1116",
    "surf":  "#161a21",
    "surf2": "#1d232c",
    "line":  "#2a313d",
    "txt":   "#e8ebf0",
    "dim":   "#9aa5b4",
    "mute":  "#a1adbe",
    "sky":   "#38bdf8",
    "red":   "#f87171",
    "amber": "#fbbf24",
    "green": "#34d399",
}


def _summary_html(s):
    if not (s.get("lectura") and s.get("conclusion")):
        return ""
    rows = (("Qué ha pasado y los datos", " ".join([s["que_paso"], *s.get("datos",[])]), "sky"),
            ("Qué dicen esos datos", s["lectura"], "green"),
            ("Conclusión", s["conclusion"], "amber"))
    return "".join(
        f'<div style="font-size:12px;font-weight:700;color:{_C[color]};margin:0 0 4px">{label}</div>'
        f'<p style="margin:0 0 12px;line-height:1.55;color:{_C["txt"]};font-size:15px">{html.escape(text)}</p>'
        for label,text,color in rows)


def generate_email_html(summaries, stats):
    now = datetime.now(ZoneInfo("Europe/Madrid"))
    base_url = (os.getenv("HUB_URL") or "https://fernbs.github.io/weekly-hub/").split("#")[0]
    hub_url = html.escape(base_url + "#news")
    date_es = now.strftime("%d/%m/%Y")
    c = _C

    full = [x for x in summaries if all(x["summary"].get(k) for k in ("que_paso","lectura","conclusion"))]
    link_title = f"Ver los {len(full)} resúmenes en la web" if len(full)>1 else "Ver todo en la web"
    hub_btn = (
        f'<tr><td style="background:{c["surf2"]};padding:12px 32px;text-align:center;border-bottom:1px solid {c["line"]};">'
        f'<a href="{hub_url}" target="_blank" style="display:inline-block;background:{c["sky"]};'
        f'color:{c["bg"]};text-decoration:none;font-size:12px;font-weight:800;letter-spacing:1px;'
        f'text-transform:uppercase;padding:9px 22px;border-radius:6px;font-family:Arial,Helvetica,sans-serif;">'
        f'{link_title} &#8594;</a></td></tr>'
    ) if hub_url else ""

    summaries = digest_order(full or summaries)
    cards = ""
    included = 0
    for i, item in enumerate(summaries, 1):
        lang = item.get("language", "es")
        lang_bg = c["red"] if lang == "es" else c["sky"]
        lang_label = "ES" if lang == "es" else "EN"
        img = ""
        if item.get("image_url"):
            img = (f'<div style="margin-bottom:14px;border-radius:8px;overflow:hidden;">'
                   f'<img src="{html.escape(item["image_url"])}" alt="" '
                   f'style="width:100%;max-height:220px;object-fit:cover;display:block;" '
                   f'onerror="this.style.display=\'none\'"></div>')
        card = (
            f'<div style="background:{c["surf"]};border:1px solid {c["line"]};border-radius:10px;'
            f'padding:20px 22px;margin-bottom:14px;">'
            f'<div style="margin-bottom:10px;">'
            f'<span style="font-size:10px;font-weight:700;color:{c["bg"]};background:{lang_bg};'
            f'padding:2px 7px;border-radius:4px;margin-right:6px;">{lang_label}</span>'
            f'<span style="font-size:11px;font-weight:600;color:{c["mute"]};text-transform:uppercase;'
            f'letter-spacing:.8px;margin-left:4px;font-family:Arial,Helvetica,sans-serif;">{html.escape(item["source"])}</span>'
            f'<span style="font-size:11px;color:{c["mute"]};margin-left:6px;font-family:Arial,Helvetica,sans-serif;">#{i}</span>'
            f'</div>'
            f'<h2 style="margin:0 0 13px;font-size:17px;font-weight:700;line-height:1.4;'
            f'color:{c["txt"]};font-family:Georgia,serif;">{html.escape(item["title"])}</h2>'
            f'{img}'
            f'<div style="background:{c["surf2"]};border-radius:8px;padding:14px 16px;margin-bottom:14px;">'
            f'{_summary_html(item["summary"])}</div>'
            f'<a href="{html.escape(item["url"])}" style="display:inline-block;background:{c["surf2"]};'
            f'color:{c["sky"]};text-decoration:none;font-size:12px;font-weight:600;padding:8px 16px;'
            f'border-radius:6px;border:1px solid {c["line"]};text-transform:uppercase;'
            f'letter-spacing:.5px;font-family:Arial,Helvetica,sans-serif;">Leer artículo &#8594;</a>'
            f'</div>'
        )

        # Keep the morning digest short enough for mobile mail clients.
        if len((cards + card).encode()) > 85000:
            break
        cards += card
        included += 1

    if full and stats.get("file"):
        label = "PDF" if stats["file"].endswith(".pdf") else "archivo de texto"
        section = f"Edición completa · {len(full)} resúmenes en el {label} adjunto"
    else:
        section = "Lo relevante de hoy" if full else "Solo titulares · Ver las noticias en el medio original"
    unit = ("resumen" if included==1 else "resúmenes") if full else ("titular" if included==1 else "titulares")
    no_news = f'<p style="color:{c["mute"]};text-align:center;padding:40px;font-family:Arial,Helvetica,sans-serif;">Sin noticias relevantes hoy.</p>'

    return (
        f'<!DOCTYPE html><html lang="es"><head><meta charset="UTF-8">'
        f'<meta name="viewport" content="width=device-width,initial-scale=1.0">'
        f'<title>La Guía Ferlín</title></head>'
        f'<body style="margin:0;padding:0;background:{c["bg"]};font-family:Arial,Helvetica,sans-serif;">'
        f'<table width="100%" cellpadding="0" cellspacing="0" style="background:{c["bg"]};padding:20px 0;">'
        f'<tr><td align="center">'
        f'<table width="640" cellpadding="0" cellspacing="0" style="max-width:640px;width:100%;">'
        # Header
        f'<tr><td style="background:{c["surf"]};padding:28px 32px 22px;border-radius:10px 10px 0 0;border-bottom:1px solid {c["line"]};">'
        f'<div style="border-bottom:1px solid {c["line"]};padding-bottom:14px;margin-bottom:14px;">'
        f'<div style="font-size:11px;font-weight:700;color:{c["sky"]};letter-spacing:2px;text-transform:uppercase;'
        f'margin-bottom:8px;font-family:Arial,Helvetica,sans-serif;">La Guía Ferlín · Noticias</div>'
        f'<div style="font-size:26px;font-weight:800;color:{c["txt"]};font-family:Georgia,serif;">El resumen del día</div>'
        f'</div>'
        f'<div>'
        f'<span style="font-size:13px;color:{c["dim"]};font-family:Arial,Helvetica,sans-serif;">{date_es}</span>'
        f'<span style="font-size:12px;color:{c["sky"]};font-weight:700;float:right;font-family:Arial,Helvetica,sans-serif;">'
        f'{included} {unit}</span>'
        f'</div>'
        f'</td></tr>'
        # Hub button
        f'{hub_btn}'
        # Section label
        f'<tr><td style="background:{c["surf2"]};padding:10px 32px;border-top:1px solid {c["line"]};border-bottom:1px solid {c["line"]};">'
        f'<span style="font-size:11px;font-weight:700;color:{c["sky"]};text-transform:uppercase;'
        f'letter-spacing:1.5px;font-family:Arial,Helvetica,sans-serif;">{section}</span></td></tr>'
        # Cards
        f'<tr><td style="background:{c["bg"]};padding:16px 16px 8px;">'
        f'{cards if cards else no_news}'
        f'</td></tr>'
        # Footer
        f'<tr><td style="background:{c["surf"]};padding:18px 32px;border-radius:0 0 10px 10px;'
        f'border-top:1px solid {c["line"]};text-align:center;">'
        f'<p style="margin:0;font-size:11px;color:{c["mute"]};font-family:Arial,Helvetica,sans-serif;">'
        f'La Guía Ferlín · {now.strftime("%d/%m/%Y %H:%M")}</p>'
        f'</td></tr>'
        f'</table></td></tr></table></body></html>'
    )


def send_email(subject, html_content, attachment=None):
    sender = os.getenv("GMAIL_EMAIL")
    password = os.getenv("GMAIL_PASSWORD")
    recipient = os.getenv("RECIPIENT_EMAIL")
    if not all([sender, password, recipient]):
        print("Missing Gmail credentials — skipping email")
        return False
    msg = MIMEMultipart("mixed")
    msg["From"], msg["To"], msg["Subject"] = sender, recipient, subject
    msg.attach(MIMEText(html_content, "html", "utf-8"))
    if attachment:
        filename,content = attachment
        part = (MIMEApplication(content,_subtype="pdf") if filename.endswith(".pdf")
                else MIMEText(content.decode("utf-8"),"plain","utf-8"))
        part.add_header("Content-Disposition","attachment",filename=filename)
        msg.attach(part)
    try:
        context = ssl.create_default_context()
        server = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=30)
        try:
            server.login(sender, password)
            server.send_message(msg)
        finally:
            # A broken QUIT after a successful DATA reply must not cause another send.
            try:
                server.close()
            except OSError:
                pass
        print("Email sent")
        return True
    except Exception as e:
        print(f"Email error: {e}")
        return False


# ============================================================
# MAIN
# ============================================================
def review_candidates(feed, filename, today):
    """Refresh same-day URLs for a repeatable comparison. Never load a previous summary."""
    payload = json.loads(Path(filename).read_text(encoding="utf-8"))
    zone = ZoneInfo("Europe/Madrid")
    if datetime.fromisoformat(payload["generated"]).astimezone(zone).date() != today:
        raise ValueError("Reference edition must be from today")
    domains = {urlparse(x["url"]).hostname for x in feed}
    domains.update(urlparse(x["url"]).hostname for x in SOURCES)
    current = {x["url"]:x for x in feed}
    selected = {}
    for previous in payload["articles"]:
        url = previous["url"]
        if url in current:
            selected[url] = current[url]
            continue
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in domains or parsed.username or parsed.port:
            continue
        if not previous.get("published"):
            continue
        date = datetime.fromisoformat(previous["published"].replace("Z","+00:00"))
        if date.astimezone(zone).date()!=today:
            continue
        selected[url] = dict(title=previous["title"], url=url, source=previous["source"],
                             language=previous["language"], description="",rss_image="",
                             date=date.astimezone(ZoneInfo("UTC")).replace(tzinfo=None))
    print("Comparison URLs:",len(selected))
    for art in feed:
        selected.setdefault(art["url"],art)
    return sorted(selected.values(),key=lambda x:x["date"] or datetime.min,reverse=True)


def process_batch(articles):
    articles = processing_order(articles)
    # A slow web page must not consume a model slot. Keep input order for output.
    with ThreadPoolExecutor(max_workers=5) as pool:
        sources = list(pool.map(material,articles))
    for m in desk.models:
        if m.provider=="openrouter":
            remaining = providers.free_allowance()
            print("OpenRouter free requests remaining:",remaining)
            if remaining is not None:
                # Reserve any already-spent part of this job's per-provider budget.
                desk.calls[m] = max(desk.calls[m],m.limit-remaining)
    print("Models enabled:", [m.name for m in desk.models if desk.calls[m]<m.limit])
    outcomes = desk.batch([(passages,date,art["source"]) for art,(_,passages,date,_) in zip(articles,sources)])
    summaries, coverage = [], []
    for art,(origin,passages,date,image),(result,reason) in zip(articles,sources,outcomes):
        summary,image_url = render_result(art["title"],origin,passages,image,result)
        coverage.append({"url":art["url"],"title":art["title"],"source":art["source"],
                         "status":"complete" if isinstance(result,dict) else reason,
                         "model":reason if isinstance(result,dict) else "",
                         **({"music_rules":editor.MUSIC_RULES} if art["source"]==MUSIC else {}),
                         "origin":origin, "published":date, "characters":sum(map(len,passages[1:]))})
        if summary:
            summaries.append({
                "title":art["title"], "url":art["url"], "source":art["source"],
                "language":art.get("language","es"), "summary":summary, "image_url":image_url,
                "published":date,
            })
    if os.getenv("COVERAGE_PATH"):
        Path(os.environ["COVERAGE_PATH"]).write_text(json.dumps(coverage,ensure_ascii=False,indent=2),encoding="utf-8")
    print("Coverage:",Counter(x["status"] for x in coverage))
    print("The PRP:",Counter(x["status"] for x in coverage if x["source"] == MUSIC))
    return sorted(summaries, key=lambda x:x["published"], reverse=True)


def restore_music_links(current, coverage):
    """Retry dated publisher links from this edition even if the feed rolled over."""
    for row in coverage:
        url = row["url"]
        if (row.get("source") != MUSIC or url in current or not row.get("published")
                or not re.fullmatch(r"https://www\.theprp\.com/\d{4}/\d\d/\d\d/[^?#]+",url)):
            continue
        stamp = datetime.fromisoformat(row["published"].replace("Z","+00:00"))
        current[url] = dict(title=row["title"], url=url, source=MUSIC, language="en",
                            description="",rss_image="",
                            date=stamp.astimezone(ZoneInfo("UTC")).replace(tzinfo=None))


def restore_missing(current, coverage):
    """Reuse previously attempted public article URLs after a feed rotates."""
    sources = {x["name"]:x for x in SOURCES}
    aliases = {"El País":{"elpais.com","cincodias.elpais.com"}, "BBC Mundo":{"www.bbc.com"}}
    for row in coverage:
        src = sources.get(row.get("source"))
        url = row["url"]
        if not src or url in current or not row.get("published") or row["status"]=="complete":
            continue
        parsed = urlparse(url)
        if parsed.scheme!="https" or parsed.netloc not in aliases.get(src["name"],{urlparse(src["url"]).netloc}):
            continue
        date = datetime.fromisoformat(row["published"].replace("Z","+00:00"))
        article = dict(title=row["title"],url=url,source=src["name"],language=src["lang"],
                       description="",rss_image="",date=date.astimezone(ZoneInfo("UTC")).replace(tzinfo=None))
        if eligible_news(article):
            current[url] = article


def should_retry(row, number, final):
    status = row["status"]
    if status == "complete":
        return False
    if row.get("source") == MUSIC:
        return True
    if status == "descartar":
        # One independent review per edition, preserving explicit section exclusions.
        return number == 2 and row.get("characters",0) >= 180
    if status in ("unavailable","validation"):
        return True
    # Give short stories time to develop. Do not spend the same free requests
    # on unchanged snippets at every check. Always recheck at the end.
    if status in ("thin input","breve"):
        return final or number in (0,1,3,5)
    return False


def retry_pending(feed, folder):
    """Retry unresolved links without overwriting accepted stories."""
    folder = Path(folder)
    original = json.loads((folder/"news.json").read_text())
    zone = ZoneInfo("Europe/Madrid")
    if datetime.fromisoformat(original["generated"]).astimezone(zone).date()!=datetime.now(zone).date():
        raise ValueError("Only same-day previews are eligible for recovery")
    coverage = json.loads((folder/"coverage.json").read_text())
    by_url = {x["url"]:x for x in coverage}
    accepted = {x["url"]:x for x in original["articles"] if x.get("conclusion")}
    if set(accepted)!={x["url"] for x in coverage if x["status"]=="complete"}:
        raise ValueError("Coverage does not match the edition")
    # Use current RSS metadata, without assigning today's date to undated records.
    current = {x["url"]:x for x in feed}
    audit = os.getenv("AUDIT_SENT") == "true"
    restore_music_links(current, coverage)
    if audit or os.getenv("MORNING_ROUND"):
        restore_missing(current, coverage)
    # Revalidate a draft produced by an older editor only in manual preview.
    # A scheduled recovery must always preserve all accepted summaries.
    if not audit and os.getenv("REVIEW_DRAFT") == "true":
        for row in coverage:
            url = row["url"]
            if url not in accepted:
                continue
            outdated = row.get("source")==MUSIC and (
                row.get("music_rules")!=editor.MUSIC_RULES or editor.MUSIC_FILLER.search(accepted[url]["conclusion"]))
            if outdated or not editor.fits_source(accepted[url],row["characters"]):
                del accepted[url]
                row.update(status="validation",model="")
    round_number = int(os.getenv("MORNING_ROUND", "0"))
    final = os.getenv("FINAL_ROUND") == "true"
    pending = [current[x["url"]] for x in coverage if x["url"] in current
               and (should_retry(x, round_number, final) or
                    (audit and not round_number and x["status"]=="descartar"))]
    fresh = []
    if os.getenv("INCLUDE_FRESH")=="true":
        # A fast publisher must not set the watermark for slower feeds.
        latest = {}
        sections = {x["name"]:x["url"] for x in SOURCES if x.get("listing")}
        for row in coverage:
            if row.get("published"):
                name = row.get("source", "")
                # Earlier editions used the science and tech labels for other feeds.
                if name in sections and not row["url"].startswith(sections[name]):
                    continue
                stamp = datetime.fromisoformat(row["published"].replace("Z","+00:00"))
                date = stamp.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
                latest[name] = max(date, latest.get(name,datetime.min))
        fresh = [x for x in feed if x["url"] not in by_url and x.get("date")
                 and (audit or round_number or x["date"]>latest.get(x["source"],datetime.min) or x["source"]==MUSIC)
                 and not any(same_story(x,row) for row in coverage)]
        print("Fresh candidates:",len(fresh))
        # On the clock, give new arrivals the first turn for each source.
        pending = fresh + pending if round_number or audit else pending + fresh
    if pending:
        print("Retry candidates:",len(pending))
        if os.getenv("ONLY_ROUTER")=="true":
            desk.models = [m for m in desk.models if m.provider=="openrouter"]
            if not desk.models:
                raise RuntimeError("No OpenRouter secret available")
        desk.models.sort(key=lambda m:m.provider!="openrouter")
        summaries = process_batch(pending)
        revisions = json.loads(Path(os.environ["COVERAGE_PATH"]).read_text())
        for item in summaries:
            if not item["summary"]["conclusion"]:
                continue
            s = item["summary"]
            accepted[item["url"]] = dict(title=item["title"],url=item["url"],source=item["source"],
                 language=item["language"],image=item["image_url"],published=item["published"],
                 **{k:s[k] for k in ("origin","que_paso","datos","lectura","conclusion")})
        for row in revisions:
            if row["status"]!="unavailable" or row["url"] not in by_url:
                by_url[row["url"]] = row
    if fresh:
        by_url = {**{x["url"]:by_url[x["url"]] for x in fresh}, **by_url}
    if not accepted:
        raise ValueError("Recovery produced no validated summaries")
    ordered = [accepted[url] for url in by_url if url in accepted]
    if all(x.get("published") for x in ordered):
        ordered.sort(key=lambda x:x["published"], reverse=True)
    print("Final sources:", Counter(x["source"] for x in ordered))
    original.update(articles=ordered,
                    generated=datetime.now(zone).isoformat(), count=len(accepted))
    if audit:
        from morning import verified_gain
        verified_gain(json.loads((folder/"news.json").read_text()), original, list(by_url.values()), datetime.now(zone).date())
    Path("data/news.json").write_text(json.dumps(original,ensure_ascii=False,indent=2))
    Path(os.environ["COVERAGE_PATH"]).write_text(json.dumps(list(by_url.values()),ensure_ascii=False,indent=2))
    print("Final coverage:",Counter(x["status"] for x in by_url.values()))
    print("Editor:",desk.stats)


def main():
    print("=" * 60)
    print("LA GUÍA FERLÍN — NEWS")
    print("=" * 60)

    print("\n[1] Reading feeds...")
    articles, total_raw = fetch_articles()
    if not articles:
        print("No articles. Aborting.")
        raise SystemExit(1)

    print("\n[2] Filtering noise (sports/gossip)...")
    eligible = [x for x in articles if eligible_news(x)]
    print("Unique by source:", Counter(x["source"] for x in articles))
    print("Eligible by source:", Counter(x["source"] for x in eligible))
    if os.getenv("RETRY_FOLDER") and not os.getenv("RSS_ONLY"):
        return retry_pending(eligible,os.environ["RETRY_FOLDER"])
    if os.getenv("REFERENCE_FILE") and not os.getenv("RSS_ONLY"):
        articles = review_candidates(eligible,os.environ["REFERENCE_FILE"],datetime.now(ZoneInfo("Europe/Madrid")).date())
    else:
        articles = eligible
    print(f"Kept {len(articles)} articles")

    print("\n[3] Writing three-part briefings...")
    summaries = process_batch(articles)
    failed = len(articles)-len(summaries)

    full_count = sum(bool(x["summary"]["conclusion"]) for x in summaries)
    print(f"\n{full_count} briefings, {len(summaries)-full_count} headlines, {failed} omitted")
    if not summaries:
        raise SystemExit("Nothing to publish. Keeping previous edition.")
    print("Published by source:", Counter(x["source"] for x in summaries if x["summary"]["conclusion"]))
    print("Origins:", Counter(x["summary"]["origin"] for x in summaries))
    print("Selection:", Counter(x["summary"]["selection"] for x in summaries))
    print("Editor:", desk.stats)
    if full_count < len(summaries) / 2:
        print("::warning::Fewer than half the items have full briefings. Check model and source coverage.")


    print("\n[4] Export JSON...")
    # The digest and site show complete reporting. Keep unresolved links in
    # coverage.json for inspection. Only a total outage triggers headline mode.
    export_json([x for x in summaries if x["summary"]["conclusion"]] or summaries)

    print("\nDONE")


if __name__ == "__main__":
    main()
