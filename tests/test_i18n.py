"""The language switch: English catalogs are complete, safe to put into a template, and never touch what people typed."""
import ast
import json
import pathlib
import re

import pytest

from test_surveys_web_shell import client, msal, repo  # noqa: F401  (fixtures)
from veilback import i18n
from veilback.web import repo_viewlog
from veilback.web.screens import shell

ROOT = pathlib.Path(shell.__file__).resolve().parents[1]
TEMPLATES = sorted(p.relative_to(ROOT / "templates").as_posix() for p in (ROOT / "templates").rglob("*.html"))


@pytest.fixture
def english():
    token = i18n.use("en")
    yield
    i18n.reset(token)


def test_a_piece_is_text_an_attribute_or_a_literal_and_never_a_value_or_a_comment():
    src = '{# Коментар #}<p title="Підказка {{ n }} разів">Усього <b>{{ name }}</b> {{ "людина" if n == 1 else "людей" }}</p>'
    assert i18n.pieces(src) == ["Підказка", "разів", "Усього", "людина", "людей"]
    out = i18n.translate_source(src, {"Підказка": "Hint", "разів": "times", "Усього": "Total", "людина": "person", "людей": "people"}.get)
    assert out == '{# Коментар #}<p title="Hint {{ n }} times">Total <b>{{ name }}</b> {{ "person" if n == 1 else "people" }}</p>'


@pytest.mark.parametrize("name", TEMPLATES)
def test_every_template_piece_has_a_safe_english_text(name, english):
    source = (ROOT / "templates" / name).read_text(encoding="utf-8")
    catalog = i18n.template_catalog(name)
    keys = i18n.pieces(source)
    assert [k for k in keys if k not in catalog] == [], "no English text"
    assert [k for k in catalog if k not in keys] == [], "not in the template any more"
    for key, text in catalog.items():
        assert text.strip() and not i18n.CYRILLIC.search(text), key
        assert not re.search(r'["<>{}\\]', text), key  # it goes into a tag, an attribute or a literal as it is
    shell.templates.english.get_template(name)  # still a valid template


def test_every_tr_text_has_an_english_text_with_the_same_values():
    used = set()
    for path in ROOT.parent.rglob("*.py"):
        used |= {json.loads('"' + m.replace("\\'", "'") + '"') for m in re.findall(r'\btr\(\s*"((?:[^"\\]|\\.)*)"', path.read_text(encoding="utf-8"))}
    used.discard("Додано: {n}")  # the example in tr()'s own docstring
    catalog = i18n.code_catalog()
    assert sorted(t for t in used if i18n.CYRILLIC.search(t) and t not in catalog) == []
    for key, text in catalog.items():
        assert text.strip() and not i18n.CYRILLIC.search(text), key
        assert sorted(re.findall(r"\{(\w*)", key)) == sorted(re.findall(r"\{(\w*)", text)), key


def test_no_english_text_is_left_over():
    """A key that is no string of the code any more, or a catalog of a template that is gone."""
    strings = {n.value for path in ROOT.parent.rglob("*.py") for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
               if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    assert sorted(set(i18n.code_catalog()) - strings) == []
    folder = ROOT / "locale" / "en" / "templates"
    assert {p.relative_to(folder).as_posix().removesuffix(".json") for p in folder.rglob("*.json")} <= set(TEMPLATES)


def test_the_names_of_the_screens_in_the_view_log_have_an_english_text():
    assert [t for t in repo_viewlog.SCREENS.values() if i18n.CYRILLIC.search(t) and t not in i18n.code_catalog()] == []


def test_the_cookie_switches_the_page_and_an_unknown_value_is_ukrainian(client):
    assert '<html lang="uk">' in client.get("/app/").text
    client.cookies.set("sv-lang", "en", path="/app")
    page = client.get("/app/").text
    assert '<html lang="en">' in page and 'data-lang-set="uk"' in page
    client.cookies.set("sv-lang", "xx", path="/app")
    assert '<html lang="uk">' in client.get("/app/").text


def test_a_text_has_one_english_wording_in_all_code_catalogs():
    seen = {}
    for path in sorted((ROOT / "locale" / "en" / "py").glob("*.json")):
        for key, text in json.loads(path.read_text(encoding="utf-8")).items():
            assert seen.setdefault(key, text) == text, (path.name, key)
