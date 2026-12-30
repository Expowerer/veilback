"""Competencies with descriptions and the library of materials with links (0290). The database tests need
VEILBACK_TEST_PG_ADMIN_URL."""
import re

import pytest

from veilback import i18n
from veilback.core import competency_map
from veilback.web import repo_competency_map as rmap
from veilback.web import repo_report
from veilback.web import repo_tip_library as store
from veilback.web.screens.shell import nav_groups, templates
from test_surveys_competency_map import cycle
from test_surveys_form_templates import client
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)

COMPETENCIES, LIBRARY = "/app/admin/competencies", "/app/library"


def test_only_a_plain_https_address_is_kept():
    assert competency_map.https_url(" https://example.org/a?b=1#c ") == "https://example.org/a?b=1#c"
    for bad in ("http://example.org", "javascript:alert(1)", "//example.org", "https://", "https:///x", "HTTPS://a.b",
                "https://user:pw@example.org", "https://exa mple.org", "https://a.org/\nx", "https://a.org\\@b.org",
                "https://a.org:port", "https://[", "https://a.org/" + "x" * 500, ""):
        assert competency_map.https_url(bad) is None, bad


def test_everybody_has_the_materials_item_in_the_menu():
    assert LIBRARY in [i["href"] for g in nav_groups(set(), "/app/") for i in g["items"]]


@pytest.fixture
def clean_db(conns):  # noqa: F811
    for table in ("competency_info", "library_material", "competency_rename", "cycle_question"):
        conns[0].execute("DELETE FROM " + table)
    return conns


def csrf_of(page):
    return re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)


@db
def test_hr_keeps_the_list_and_a_template_shows_the_description_by_name(clean_db):
    admin, web, _ = clean_db
    cycle(admin, "TEST one", "Команда")
    c = client(web, {"surveys_hr"})
    page = c.get(COMPETENCIES)
    assert "без опису: Команда" in page.text
    csrf = csrf_of(page)
    url = COMPETENCIES + "/description"
    assert c.post(url, data={"csrf": csrf, "name": " Команда ", "description_uk": "Перший рядок\r\nДругий",
                             "description_en": "Works with others"}).status_code == 303
    again = c.post(url, data={"csrf": csrf, "name": "команда", "description_uk": "інше"})
    assert again.status_code == 400 and "вже є в переліку" in again.text and "Перший рядок" in again.text
    assert c.post(url, data={"csrf": csrf, "name": "Без опису", "description_uk": " "}).status_code == 400
    item = rmap.descriptions(web)["команда"]
    assert item["name"] == "Команда" and item["description_uk"] == "Перший рядок\nДругий"

    class Request:
        class state:
            conn = web

    from veilback.web.screens.shell import _competency_info
    find = _competency_info(Request())
    for language, expected in (("uk", "Другий"), ("en", "Works with others")):
        token = i18n.use(language)
        try:
            shown = templates.get_template("_competency_description.html").render(competency="КОМАНДА",
                                                                               competency_info=find, lang=i18n.lang)
            none = templates.get_template("_competency_description.html").render(competency="інша", competency_info=find)
        finally:
            i18n.reset(token)
        assert expected in shown and not none.strip()

    assert c.post(f"{url}/{item['id']}", data={"csrf": csrf, "name": "Команда", "description_uk": "Новий"}).status_code == 303
    assert rmap.descriptions(web)["команда"]["description_uk"] == "Новий"
    assert c.post(f"{url}/{item['id']}/remove", data={"csrf": csrf}).status_code == 303
    assert c.post(f"{url}/{item['id']}/remove", data={"csrf": csrf}).status_code == 400 and not rmap.descriptions(web)
    other = client(web, {"surveys_admin"})
    assert other.post(url, data={"csrf": csrf, "name": "x", "description_uk": "y"}).status_code == 403


@db
def test_a_cancelled_replacement_is_shown_as_cancelled(clean_db):
    admin, web, _ = clean_db
    cycle(admin, "TEST old", "Організація")
    cycle(admin, "TEST new", "Планування")
    c = client(web, {"surveys_hr"})
    csrf = csrf_of(c.get(COMPETENCIES))
    assert rmap.add(web, "організація", "планування", "hr@example.org") is None
    link = rmap.in_force(web)[0]["id"]
    done = c.post(f"{COMPETENCIES}/{link}/remove", data={"csrf": csrf}, follow_redirects=True)
    assert "Заміну скасовано" in done.text and "заміну скасовано" in done.text and "стара назва нікуди не зникає" in done.text
    assert rmap.restore(web, link, "hr@example.org") is None
    text = c.get(COMPETENCIES).text
    assert "скасовано, потім додано знову" in text and f"{link}/restore" not in text


@db
def test_materials_are_written_by_hr_and_read_by_those_with_a_report(clean_db, monkeypatch):
    _, web, _ = clean_db
    hr = client(web, {"surveys_hr"})
    csrf = csrf_of(hr.get(LIBRARY))
    good = {"csrf": csrf, "title": "Читати", "url": "https://example.org/x", "competency": "Команда"}
    refused = hr.post(LIBRARY, data={**good, "url": "http://example.org/x"})
    assert refused.status_code == 400 and "https://" in refused.text and not store.materials(web)
    assert hr.post(LIBRARY, data=good).status_code == 303
    item = store.materials(web)[0]["id"]

    reader = client(web, set())
    monkeypatch.setattr(repo_report, "list_visible", lambda conn, email, is_hr: [])
    closed = reader.get(LIBRARY).text
    assert "разом із вашим звітом" in closed and "example.org/x" not in closed
    monkeypatch.setattr(repo_report, "list_visible", lambda conn, email, is_hr: [{}])
    open_page = reader.get(LIBRARY).text
    assert ">https://example.org/x</a>" in open_page and 'rel="noopener noreferrer"' in open_page
    assert "material-add" not in open_page and f"{LIBRARY}/{item}" not in open_page
    for path in (LIBRARY, f"{LIBRARY}/{item}", f"{LIBRARY}/{item}/remove"):
        assert reader.post(path, data=good).status_code == 403, path

    assert hr.post(f"{LIBRARY}/{item}", data={**good, "title": "Ще"}).status_code == 303
    assert store.materials(web)[0]["title"] == "Ще"
    assert hr.post(f"{LIBRARY}/{item}/remove", data={"csrf": csrf}).status_code == 303 and not store.materials(web)
