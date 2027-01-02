# -*- coding: utf-8 -*-
"""
taste_profile.py — Central taste profile for La Guía Ferlín.

Single source of truth for what Fernando cares about — used to guide plans
and concerts. News is deliberately NOT personal-interest filtered: it's
full coverage of the SOURCES list in news_aggregator.py, minus pure noise
(NEGATIVE keywords below).

Named taste_profile (not profile) to avoid clashing with Python's stdlib
`profile` module.
"""

import re
import unicodedata

# ── News noise: the only thing that excludes a news article ─────────────────
# Sports scores and celebrity gossip are the two categories Fernando confirmed
# he wants kept out. No personal-interest topics here — see the module
# docstring above.
NEGATIVE = {
    "sports": {
        "penalty": 6,
        "keywords": [
            "futbol", "football", "soccer", "fifa", "uefa", "laliga", "la liga",
            "champions league", "real madrid", "fc barcelona", "atletico de madrid",
            "baloncesto", "basketball", "nba", "tenis", "tennis", "golf",
            "motogp", "formula 1", "formula uno", "boxeo", "boxing", "ufc",
            "olimpic", "olympic", "mundial de futbol", "world cup", "premier league",
            "goleador", "gol de", "penalti", "penalty kick",
        ],
    },
    "gossip": {
        "penalty": 6,
        "keywords": [
            "celebrity", "celebridad", "famoso", "famosa", "royal", "realeza",
            "kardashian", "influencer", "gossip", "cotilleo", "prensa del corazon",
            "reality show", "gran hermano", "operacion triunfo", "horoscopo",
            "horoscope", "zodiac", "signo del zodiaco", "loteria", "lottery",
            "boda de", "divorcio de", "romance", "novia de", "novio de",
        ],
    },
    "commercial": {
        "penalty": 6,
        "keywords": [
            "coupon", "coupons", "promo code", "promo codes", "discount code",
            "discount codes", "promocode", "voucher code", "deals this", "código descuento", "descuento exclusivo", "contenido patrocinado",
        ],
    },
}

# ── Plans profile ────────────────────────────────────────────────────────────
# Weighted interest topics tuned for Madrid leisure listings (Spanish event
# text, culture-heavy). Used to score/rank the weekly plans so they match
# Fernando's interests instead of leaking generic theatre. Keywords are
# matched accent-insensitively; short ones need a full word boundary (see
# _compile). This is separate from news, which has no topic scoring at all.
PLAN_TOPICS = {
    "geek": {
        "weight": 5,
        "label": "Cultura geek",
        "keywords": [
            "comic", "manga", "marvel", "superheroe", "videojuego", "gaming",
            "arcade", "retro", "vintage", "nostalgia", "80s", "90s", "juego de mesa",
            "juegos de mesa", "rol", "lego", "star wars", "anime", "friki",
            "cosplay", "fantasia", "ciencia ficcion", "pixel",
        ],
    },
    "ai_tech": {
        "weight": 5,
        "label": "IA & tecnología",
        "keywords": [
            "inteligencia artificial", "robot", "robotica", "tecnolog",
            "realidad virtual", "impresion 3d", "innovacion tecnologica",
            "digital",
        ],
    },
    "science": {
        "weight": 4,
        "label": "Ciencia",
        "keywords": [
            "ciencia", "cientific", "astronom", "espacio", "planetario",
            "dinosaurio", "fisica", "biolog", "quimica", "naturaleza",
            "universo", "cosmos", "geolog", "evolucion", "microscop",
        ],
    },
    "art": {
        "weight": 4,
        "label": "Arte & diseño",
        "keywords": [
            "arte", "exposicion", "museo", "pintura", "escultura", "fotografia",
            "ilustracion", "galeria", "diseno", "arquitectura", "instalacion",
            "grabado", "acuarela", "artistic",
        ],
    },
    "history": {
        "weight": 3,
        "label": "Historia",
        "keywords": [
            "historia", "historic", "arqueolog", "patrimonio", "medieval",
            "romano", "antiguo", "siglo", "imperio", "prehistor",
        ],
    },
    "mystery": {
        "weight": 3,
        "label": "Misterio & curiosidades",
        "keywords": [
            "misterio", "secreto", "oculto", "enigma", "curiosidad", "insolito",
            "inmersiv", "escape room", "paranormal", "leyenda", "crimen",
        ],
    },
    "cinema": {
        "weight": 3,
        "label": "Cine",
        "keywords": [
            "cine", "pelicula", "film", "documental", "proyeccion",
            "cortometraje", "filmoteca", "estreno",
        ],
    },
    "fiestas_locales": {
        "weight": 3,
        "label": "Fiestas y tradiciones",
        "keywords": [
            "fiesta de pueblo", "fiestas de pueblo", "fiesta patronal",
            "fiestas patronales", "verbena", "tardeo", "fiesta diurna",
            "fiestas populares", "romeria", "pregon", "feria popular",
        ],
    },
    "teatro": {
        # Deliberately NOT "teatro" alone: scraped titles often carry the
        # venue name (e.g. "El Rey Leon Teatro Lope de Vega Madrid"), which
        # would wrongly score musicals as this topic. filters.yml's bare
        # "musical" exclude keyword blocks those before this ever matters,
        # but keep these phrases specific regardless.
        "weight": 3,
        "label": "Teatro",
        "keywords": [
            "obra de teatro", "obra teatral", "monologo", "stand up",
            "stand-up", "comedia", "dramaturgia", "puesta en escena",
            "funcion teatral", "representacion teatral", "improvisacion",
            "microteatro", "reparto", "escenario", "actores",
        ],
    },
    "ruta": {
        # Guided routes/walks and nature outings — a real category the
        # scraper/AI enricher already recognise ("Ruta" in CATEGORY_GUIDE)
        # but that had no PLAN_TOPIC at all, so these never scored above
        # PLAN_MIN_SCORE and got dropped before reaching the AI.
        "weight": 3,
        "label": "Rutas y naturaleza",
        "keywords": [
            "ruta guiada", "ruta historica", "ruta tematica", "paseo historico",
            "paseo cultural", "tour guiado", "senderismo", "naturaleza",
            "itinerario guiado", "visita nocturna guiada", "visita guiada",
        ],
    },
    "gastronomy": {
        "weight": 2,
        "label": "Gastronomía",
        "keywords": [
            "gastronom", "cocina", "gourmet", "tapas", "degustacion", "chef",
            "mercado gastronomico",
        ],
    },
}

# A plan needs to touch at least one interest to survive (gastronomy alone = 2).
PLAN_MIN_SCORE = 2

# What Fernando is about, in prose — injected into the AI system prompt so
# summaries are written for him, not for a generic reader.
READER_CONTEXT = (
    "The reader is an operations manager and AI builder. He cares about "
    "artificial intelligence and agents, technology, science, business and "
    "operations, geek culture (comics, video games, board games, sci-fi), "
    "metal and rock music, and Spain/Madrid. He values substance, hard data, "
    "and the practical takeaway. He dislikes fluff, hype and vague language."
)


def _norm(text: str) -> str:
    """Lowercase, strip accents, collapse whitespace — for robust matching."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = text.lower()
    text = re.sub(r"\s+", " ", text).strip()
    return text


def _compile(keywords) -> "re.Pattern":
    """
    Build one word-boundary regex from a keyword list.
    - Long keywords match as a word prefix ("comic" -> "comics", "astronom"
      -> "astronomia"), so stems work.
    - Short keywords (<=3 chars, e.g. "ai", "ia", "gpt") require a full word
      boundary on both sides, so they don't match inside longer words
      ("ia" must not match "andalucia").
    """
    parts = []
    for kw in keywords:
        k = _norm(kw)
        if not k:
            continue
        esc = re.escape(k)
        if len(k) <= 3:
            parts.append(rf"\b{esc}\b")
        else:
            parts.append(rf"\b{esc}")
    return re.compile("|".join(parts)) if parts else re.compile(r"(?!x)x")


# Pre-compile every pattern once at import time.
for _cfg in NEGATIVE.values():
    _cfg["_re"] = _compile(_cfg["keywords"])
for _cfg in PLAN_TOPICS.values():
    _cfg["_re"] = _compile(_cfg["keywords"])


# Names of acts or releases can contain words like "Romance" or "Royal".
# Look for a performance or release in the headline, never the boilerplate.
_MUSIC_REPORT = re.compile(
    r"\b(?:played|performed|performs|covers?|debut(?:s|ed)?|premiere[sd]?|"
    r"releases?|released|tour(?:s|ing)?|concerts?|festivals?|album[s]?|singles?|"
    r"music video|live video|live set|on stage|lineup)\b", re.I)


def is_news_noise(title: str, description: str = "", source: str = "") -> bool:
    """
    True if the title/description trips a NEGATIVE keyword (sports or
    gossip) — the only thing that excludes a news article. News is full
    coverage of the SOURCES list in news_aggregator.py, not a
    personal-interest filter: no topic scoring, no topic labelling.
    """
    headline = _norm(title)
    lead = _norm((description or "")[:200])
    if NEGATIVE["commercial"]["_re"].search(headline+" "+lead):
        return True
    # General publishers often mention an athlete, celebrity or a famous
    # product in passing. A lead alone cannot establish the subject.
    if source != "The PRP" and NEGATIVE["sports"]["_re"].search(headline):
        return True
    if not NEGATIVE["gossip"]["_re"].search(headline):
        return False
    if _MUSIC_REPORT.search(headline) and (source=="The PRP" or re.search(
            r"\b(?:live|band|gig|guitar|record|singer|music|festival|album|concert|song)\b",headline)):
        return False
    # Generic adjectives and proper names need corroboration. Keep explicit
    # tabloid categories and personal-life stories excluded.
    context = re.sub(r"\b(?:famos[ao]s?|royal|celebridad(?:es)?|celebrity)\b", "", headline)
    return bool(NEGATIVE["gossip"]["_re"].search(context) or re.search(
        r"\b(?:wedding|dating|divorce|affair|royals?|pareja|boda|separacion|divorcio|novi[ao])\b",
        context+" "+lead))


def filter_news(articles: list) -> list:
    """
    Keep every eligible source in the time window, in feed order.
    """
    return [a for a in articles if not is_news_noise(
        a.get("title", ""), a.get("description", ""), a.get("source", ""))]


# ── Plans scoring ────────────────────────────────────────────────────────────
def score_event(title: str, description: str = "", category: str = "") -> dict:
    """
    Count each interest once for inclusion. Prefer the public title over
    incidental mentions in descriptions when choosing the displayed topic.
    """
    fields = (_norm(title), _norm(category), _norm((description or "")[:300]))
    score = 0
    best_topic = None
    best_rank = (0, 0)
    for topic, cfg in PLAN_TOPICS.items():
        for priority, text in zip((3, 2, 1), fields):
            if cfg["_re"].search(text):
                score += cfg["weight"]
                rank = (priority, cfg["weight"])
                if rank > best_rank:
                    best_rank = rank
                    best_topic = topic
                break

    label = PLAN_TOPICS[best_topic]["label"] if best_topic else ""
    return {"score": score, "topic": best_topic or "", "label": label}


def rank_plans(events: list) -> list:
    """
    Attach relevance to each plan, drop those below PLAN_MIN_SCORE, and sort
    best-first. Each event must have 'titulo'/'descripcion'/'categoria'. Adds
    '_relevance', '_topic', '_topic_label'.
    """
    kept = []
    for e in events:
        r = score_event(e.get("titulo", ""), e.get("descripcion", ""),
                         e.get("categoria", ""))
        e["_relevance"]   = r["score"]
        e["_topic"]       = r["topic"]
        e["_topic_label"] = r["label"]
        if r["score"] >= PLAN_MIN_SCORE:
            kept.append(e)
    kept.sort(key=lambda x: x["_relevance"], reverse=True)
    return kept
