"""Select complete sentences from one publisher. Model output is never displayed."""
import re
from difflib import SequenceMatcher

# Exclude navigational copy, descriptions of the article and incomplete snippets.
NOISE = re.compile(
    r"\b(?:cookies?|newsletter|suscr[ií]bete|suscripci[oó]n|hazte socio|subscribe|"
    r"sign up|read more|leer m[aá]s|seguir leyendo|all rights reserved|publicidad|"
    r"contenido patrocinado|sponsored content|share on|click here|pincha aqu[ií]|"
    r"seg[uú]n (?:la noticia|el art[ií]culo|el titular)|el contenido explica|el art[ií]culo lleva por t[ií]tulo|"
    r"en este (?:art[ií]culo|v[ií]deo|reportaje)|te (?:contamos|explicamos)|"
    r"(?:el|este|la|esta) (?:art[ií]culo|noticia|texto|titular|reportaje|v[ií]deo) "
    r"(?:habla|trata|aborda|describe|menciona|analiza|explica|contiene|presenta|incluye|se centra|dice|no)|"
    r"(?:the|this) (?:article|story|headline|video|piece)\b|in this (?:report|post)|"
    r"you need to know|todo lo que debes saber)\b|https?://|\.{3}|…", re.I)
BOUNDARY = re.compile(r'(?<=[.!?])\s+(?=[¿¡«“"A-ZÁÉÍÓÚÑ0-9])|\n+')
ABBR = re.compile(r'\b(?:[A-Z]|Sr|Sra|Srta|Mr|Mrs|Ms|Dr|Dra|Prof|EE|UU|U\.S|U\.K|St)\.$')
DEPENDENT = re.compile(r'^(?:[¿¡]|(?:este|esta|esto|ello|él|ella|ellos|ellas|también|'
                       r'además|así|pero|aquell[ao]s?|por (?:un|otro) lado|sin embargo|it|he|she|they|this|that|'
                       r'these|those|however|but|and)\b)', re.I)


def words(s):
    return set(re.findall(r"\b[\wáéíóúñ]{4,}\b", s.casefold())) - {
        'para', 'como', 'desde', 'entre', 'este', 'esta', 'sobre', 'hasta',
        'cuando','según','otro','otra','esta','esas','esos','hace','unos','unas','como',
        'mismo','misma','pero','también','mucho','todo','toda','tiene','está','esta',
        'antes','ayer','lunes','martes','miércoles','jueves','viernes','sábado','domingo',
        'enero','febrero','marzo','abril','mayo','junio','julio','agosto','septiembre',
        'octubre','noviembre','diciembre','después','este','años','será','dice','dijo',
        'primer','primera','primero','cada','solo','todos','todas','sería','parte',
        'that', 'with', 'from', 'have', 'this', 'will', 'after', 'their', 'more'}


def redundant(a, b):
    if SequenceMatcher(None, a.casefold(), b.casefold()).ratio() > .83:
        return True
    x, y = words(a), words(b)
    return bool(x and y and len(x & y) / len(x | y) > .72)


def candidates(title, text):
    """Preserve qualifiers, dates, roles, negations and attribution verbatim."""
    parts = []
    for part in BOUNDARY.split(text):
        if parts and ABBR.search(parts[-1]):
            parts[-1] += " " + part
        else:
            parts.append(part.strip())
    result = []
    for s in parts:
        if not (35 <= len(s) <= 360 and 7 <= len(s.split()) <= 58):
            continue
        if NOISE.search(s) or not s.endswith(('.', '!', '»', '”', '"')) or s.startswith(('»','”')):
            continue
        if s.count('«') != s.count('»') or s.count('“') != s.count('”') or s.count('"') % 2:
            continue
        if redundant(title, s) or s in result:
            continue
        result.append(s)
        if len(result) == 22:
            break
    return result


def rank(title, lines):
    terms = words(title)
    def score(i):
        s = lines[i]
        overlap = len(terms & words(s))
        return (min(3, overlap) + 2 * bool(re.search(r'\d', s))
                + 2 * bool(re.search(r'[%€$]|\b(?:millones|billion|million|miles)\b', s))
                + 2 / (i + 1) - 4 * bool(DEPENDENT.match(s)))
    return sorted(range(len(lines)), key=score, reverse=True)


def brief(title, lines, origin, preferred=None):
    if not lines:
        return None
    local = rank(title, lines)
    ids = preferred if isinstance(preferred, list) else []
    ids = [i for i in ids if type(i) is int and 0 <= i < len(lines)]
    # An unrelated body (login wall, recommendations, site footer) must not
    # become a briefing. Prefer an independent lead near the start.
    terms = words(title)
    leads = [i for i in range(min(5, len(lines)))
             if not DEPENDENT.match(lines[i]) and (not terms or terms & words(lines[i]))]
    if not leads:
        return None
    lead = next((i for i in ids if i in leads), max(leads, key=lambda i: (
        min(len(terms & words(lines[i])), 3) + 1.5 / (i + 1))))
    selected = [lines[lead]]
    # A number on its own often comes from a different update in a live blog.
    focus = {word for word in terms | words(lines[lead]) if not word.isdecimal()}
    for i in dict.fromkeys(ids + local):
        s = lines[i]
        if len(selected) >= 4:
            break
        if (DEPENDENT.match(s) or any(redundant(s, prev) for prev in selected)
                or sum(len(x.split()) for x in selected) + len(s.split()) > 108):
            continue
        if not words(s) & focus:
            continue
        selected.append(s)
    return {"que_paso": selected[0], "datos": selected[1:], "conclusion": "",
            "origin": origin, "selection": "model" if ids else "local"}


def focus_live_update(url, summary):
    """Live pages mix unrelated stories from one desk, date or institution."""
    if not re.search(r'(?:en[-_]directo|ultima[-_]hora|live[-_/]|liveblog|liveupdates)', url, re.I):
        return summary
    shared_context = {'congreso', 'gobierno', 'presidente', 'ministro', 'anunciado',
                      'declarado', 'última', 'hora', 'actualidad', 'confirmado',
                      'país', 'explicado', 'directo', 'said', 'today', 'president'}
    terms = words(summary['que_paso']) - shared_context
    related = [s for s in summary['datos'] if len(words(s) & terms) >= 2]
    return dict(summary, datos=related)
