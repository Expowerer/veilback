"""Pulse demo screens: only in test mode, rights per the mock's role, every block marked demo, nothing enabled."""
import contextlib
import re

import pytest
from fastapi.testclient import TestClient

from test_surveys_web_shell import IdentityFake
from veilback.web import web
from veilback.web.settings import Settings
from veilback.web.web import create_app

ROLES = {"adm@x.test": {"surveys_admin"}, "emp@x.test": set()}


class Repo(IdentityFake):
    def get_person(self, conn, email):
        return {"work_email": email} if email.lower() in ROLES else None

    def record_signin(self, conn, email):
        pass

    def get_scopes(self, conn, email):
        return set(ROLES.get(email.lower(), ()))

    def list_my_cycles(self, conn, email):
        return []

    def list_my_tasks(self, conn, email):
        return []


def client(monkeypatch, email=None, test_mode=True):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": e, "display_name": e} for e in ROLES])
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost",
                        test_mode=test_mode)
    c = TestClient(create_app(settings, connect=contextlib.nullcontext, repo=Repo(), msal_app=object()),
                   base_url="http://localhost", follow_redirects=False)
    if email and test_mode:
        csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
        c.post("/app/test-login", data={"csrf": csrf, "email": email})
    return c


def test_form_is_for_any_signed_in_person_and_all_controls_are_disabled(monkeypatch):
    c = client(monkeypatch, "emp@x.test")
    r = c.get("/app/pulse")
    assert r.status_code == 200 and "демо-дані" in r.text
    page = r.text.split("<main", 1)[1]
    buttons = re.findall(r"<button[^>]*>", page)
    assert len(buttons) == 27 and all("disabled" in b for b in buttons)  # 11 + 3x5 scale + submit
    assert "style=" not in r.text.split("<main", 1)[1]  # CSP: no inline style
    assert client(monkeypatch).get("/app/pulse").status_code == 401


@pytest.mark.parametrize("path", ["/app/pulse/new", "/app/pulse/results"])
def test_admin_screens_need_the_admin_scope(monkeypatch, path):
    r = client(monkeypatch, "adm@x.test").get(path)
    assert r.status_code == 200 and "демо-дані" in r.text and "не в POC" in r.text
    assert "disabled" in r.text and "style=" not in r.text.split("<main", 1)[1]
    assert client(monkeypatch, "emp@x.test").get(path).status_code == 403


def test_results_hide_small_segments_and_nav_shows_demo_entries(monkeypatch):
    text = client(monkeypatch, "adm@x.test").get("/app/pulse/results").text
    assert text.count("недостатньо відповідей для анонімності") == 2 and "+32" in text
    assert "Незабаром" in text and "Пульс: конструктор" in text and 'href="/app/pulse/new"' not in text


def test_outside_test_mode_no_routes_no_nav(monkeypatch):
    c = client(monkeypatch, test_mode=False)
    assert c.get("/app/pulse").status_code in (401, 404) and c.get("/app/pulse/new").status_code in (401, 404)
    from veilback.web.screens.shell import nav_groups
    hrefs = [i["href"] for g in nav_groups({"surveys_admin"}, "/app/", pulse_demo=False) for i in g["items"]]
    assert not [h for h in hrefs if h and h.startswith("/app/pulse")]
