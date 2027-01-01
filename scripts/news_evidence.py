"""Source cleaning and similarity checks for the news editor."""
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


def focus(url, passages):
    """Keep live feeds on a single subject before sending any text to the editor."""
    # "live-video" in a music slug is a concert recording, not live coverage.
    if url.startswith(("https://www.theprp.com/", "https://theprp.com/")):
        return passages
    if not re.search(r'(?:en[-_]directo|ultima[-_]hora|live[-_/]|liveblog|liveupdates)', url, re.I):
        return passages
    shared = {'congreso', 'gobierno', 'presidente', 'ministro', 'anunciado',
              'declarado', 'última', 'hora', 'actualidad', 'confirmado',
              'país', 'explicado', 'directo', 'said', 'today', 'president'}
    terms = words(passages[0]) - shared
    return passages[:1] + [s for s in passages[1:] if len((words(s)-shared) & terms)>=2]
