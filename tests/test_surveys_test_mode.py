"""Surveys POC test mode: prod-looking refusal, banner on every page, test-user sign-in,
real-cycle launch refusal. No DB: fake repo/connection, as in test_surveys_web_shell."""
import contextlib
import re

import pytest
from fastapi.testclient import TestClient

from veilback.web import web
from veilback.web.settings import Settings, load_settings
from veilback.web.web import create_app

GOOD_ENV = {
    "SURVEYS_TEST_MODE": "1",
    "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys_dev",
    "SURVEYS_SESSION_SECRET": "s" * 32,
    "SURVEYS_BASE_URL": "http://localhost:18090",
}


def test_test_mode_loads_without_entra():
    s = load_settings(GOOD_ENV)
    assert s.test_mode and s.entra_client_secret == ""


@pytest.mark.parametrize("extra", [
    {"SURVEYS_ENV": "prod"},
    {"APP_ENV": "Production"},
    {"SURVEYS_BASE_URL": "https://surveys.example.test"},
    {"SURVEYS_ENTRA_CLIENT_SECRET": "real"},
    {"SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys"},
])
def test_test_mode_refuses_prod_looking_env(extra):
    with pytest.raises(RuntimeError, match="looks like prod"):
        load_settings({**GOOD_ENV, **extra})


def test_without_the_flag_entra_is_still_required():
    with pytest.raises(RuntimeError, match="missing env var"):
        load_settings({k: v for k, v in GOOD_ENV.items() if k != "SURVEYS_TEST_MODE"})


class Repo:
    people = {"ann@x.test"}

    def get_person(self, conn, email):
        return {"work_email": email} if email.lower() in self.people else None

    def record_signin(self, conn, email):
        pass

    def get_scopes(self, conn, email):
        return set()

    def list_peer_choices(self, conn, email):
        return []

    def list_my_cycles(self, conn, email):
        return []

    def list_my_waves(self, conn, email):
        return []

    def list_my_tasks(self, conn, email):
        return []


def make_client(monkeypatch, test_mode=True):
    monkeypatch.setattr(web, "list_test_users", lambda conn: [{"work_email": "ann@x.test", "display_name": "Ann"}])
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", "s" * 32, "http://localhost",
                        test_mode=test_mode)
    app = create_app(settings, connect=contextlib.nullcontext, repo=Repo(), msal_app=object())
    return TestClient(app, base_url="http://localhost", follow_redirects=False)


def test_banner_on_every_html_page_and_css_served(monkeypatch):
    c = make_client(monkeypatch)
    for path in ("/app/", "/app/login"):
        r = c.get(path)
        assert "ТЕСТОВИЙ РЕЖИМ: реальні оцінювання не збираються" in r.text and "/app/test-mode.css" in r.text
    assert "text/css" in c.get("/app/test-mode.css").headers["content-type"]


def test_no_banner_outside_test_mode(monkeypatch):
    c = make_client(monkeypatch, test_mode=False)
    assert "ТЕСТОВИЙ РЕЖИМ" not in c.get("/app/").text
    assert c.get("/app/test-mode.css").status_code in (404, 405)


def test_pick_a_test_user_signs_in_and_unknown_is_refused(monkeypatch):
    c = make_client(monkeypatch)
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
    assert c.post("/app/test-login", data={"csrf": csrf, "email": "evil@x.test"}).status_code == 303
    assert "Ви увійшли як" not in c.get("/app/").text
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/login").text).group(1)
    c.post("/app/test-login", data={"csrf": csrf, "email": "ANN@x.test"})
    assert "Ви увійшли як ann@x.test" in c.get("/app/").text


class Cycles:
    def __init__(self, name):
        self.cycle = {"id": "c", "name": name, "status": "draft", "real_run": False}

    def get_cycle(self, conn, cycle_id):
        return self.cycle


class Conn:
    def __init__(self):
        self.writes = 0

    def transaction(self):
        self.writes += 1
        return contextlib.nullcontext()

    def execute(self, *a, **k):
        self.writes += 1


def test_launching_a_real_cycle_is_refused_before_any_write(monkeypatch):
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")
    conn = Conn()
    with pytest.raises(web.RealLaunchRefused):
        web.launch_test_cycle(conn, "c", "k", repo=object(), cycles_repo=Cycles("Annual 360 2027"))
    assert conn.writes == 0


def test_launch_test_cycle_refuses_outside_test_mode_even_for_a_test_name(monkeypatch):
    """The HPKE private key is returned: outside test mode the function must refuse, whatever the cycle is called."""
    monkeypatch.delenv("SURVEYS_TEST_MODE", raising=False)
    conn = Conn()
    with pytest.raises(web.RealLaunchRefused):
        web.launch_test_cycle(conn, "c", "k", repo=object(), cycles_repo=Cycles("TEST demo"))
    assert conn.writes == 0


def test_test_cycle_launch_writes_keys_and_flips_status(monkeypatch):
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")

    class KeyRepo:
        calls = []

        def generate_role_keys(self, master_key, bits):
            self.calls.append(bits)
            return {}

        def store_role_keys(self, conn, cycle_id, keys):
            assert keys == {}

    conn = Conn()
    priv = web.launch_test_cycle(conn, "c", "k", repo=KeyRepo(), cycles_repo=Cycles("TEST demo"), bits=2048)
    assert KeyRepo.calls == [2048] and len(bytes.fromhex(priv)) == 32 and conn.writes >= 2
