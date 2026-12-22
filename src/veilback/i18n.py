"""Interface language (used by core, web and jobs): Ukrainian (the source text) or English, chosen per browser with the `sv-lang` cookie.

Ukrainian stays in the code and the templates. English comes from catalogs under `locale/en`:
  templates/<template path>.json   {"Ukrainian piece": "English piece"}, applied to the template SOURCE when it is loaded
  py/<area>.json                   the same for `tr("...")` in Python code
The template source is translated before any value is put into it, so what people typed (names, questions, comments) is
never touched. A piece without a translation stays Ukrainian on the page; tests/test_i18n.py fails on it."""
import functools
import json
import pathlib
import re
from contextvars import ContextVar
from http.cookies import CookieError, SimpleCookie

import jinja2

LANGS = ("uk", "en")
COOKIE = "sv-lang"
LOCALE = pathlib.Path(__file__).resolve().parent / "web" / "locale" / "en"
CYRILLIC = re.compile(r"[А-Яа-яІіЇїЄєҐґ]")
_lang: ContextVar[str] = ContextVar("veilback_lang", default="uk")

JINJA = r"\{#.*?#\}|\{%.*?%\}|\{\{.*?\}\}"
TOKEN = re.compile(rf"({JINJA}|<(?=[A-Za-z/!])(?:{JINJA}|\"(?:{JINJA}|[^\"])*\"|[^>\"])*>)", re.S)
IN_TAG = re.compile(rf"({JINJA})", re.S)
LITERAL = re.compile(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'", re.S)


def lang() -> str:
    return _lang.get()


def use(value: str):
    """Set the language of the current context (a request; a test). Returns the token for `reset`."""
    return _lang.set(value if value in LANGS else "uk")


def reset(token) -> None:
    _lang.reset(token)


def norm(text: str) -> str:
    return " ".join(text.split())


def translate_source(source: str, look) -> str:
    """Template source with every Ukrainian piece replaced by `look(piece)`. A piece is the text between tags and
    expressions, an attribute value (or its part around an expression), or a string literal inside an expression."""
    def piece(text):
        if not CYRILLIC.search(text):
            return text
        lead, trail = text[:len(text) - len(text.lstrip())], text[len(text.rstrip()):]
        return lead + look(norm(text)) + trail

    def expression(token):
        if token.startswith("{#"):
            return token
        return LITERAL.sub(lambda m: m[0][0] + piece(m[0][1:-1]) + m[0][-1], token)

    out = []
    for i, part in enumerate(TOKEN.split(source)):
        if i % 2 == 0:
            out.append(piece(part))
        elif part.startswith("{"):
            out.append(expression(part))
        else:
            for j, bit in enumerate(IN_TAG.split(part)):
                out.append(expression(bit) if j % 2 else '"'.join(piece(x) for x in bit.split('"')))
    return "".join(out)


def pieces(source: str) -> list[str]:
    """Every Ukrainian piece of a template source, in page order, without repeats: the keys of its catalog."""
    found = {}
    translate_source(source, lambda text: found.setdefault(text, text))
    return list(found)


@functools.cache
def template_catalog(name: str) -> dict[str, str]:
    path = LOCALE / "templates" / (name + ".json")
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


@functools.cache
def code_catalog() -> dict[str, str]:
    merged = {}
    for path in sorted((LOCALE / "py").glob("*.json")):
        merged.update(json.loads(path.read_text(encoding="utf-8")))
    return merged


def tr(text: str, **values) -> str:
    """The text in the current language. With values: `tr("Додано: {n}", n=3)`; the catalog key is the unfilled text."""
    out = code_catalog().get(text, text) if lang() == "en" else text
    return out.format(**values) if values else out


class EnglishLoader(jinja2.BaseLoader):
    """The wrapped loader's templates with their Ukrainian pieces replaced from the catalog of the same name."""
    def __init__(self, inner):
        self.inner = inner

    def get_source(self, environment, template):
        source, filename, fresh = self.inner.get_source(environment, template)
        catalog = template_catalog(template)
        return translate_source(source, lambda text: catalog.get(text, text)), filename, fresh

    def list_templates(self):
        return self.inner.list_templates()


class LanguageMiddleware:
    """Pure ASGI: sets the language from the cookie before anything of the request runs (thread-pool code included)."""
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        raw = b"; ".join(v for k, v in scope.get("headers", ()) if k == b"cookie").decode("latin-1")
        try:
            found = SimpleCookie(raw).get(COOKIE)
        except CookieError:
            found = None
        token = use(found.value if found else "uk")
        try:
            await self.app(scope, receive, send)
        finally:
            reset(token)
