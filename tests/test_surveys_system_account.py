"""'Система' (surveys_admin only) and 'Меню акаунта' (everyone signed in): scope gating, demo data only in test mode.
No DB: a fake connection answers the two queries of the system screen."""
import contextlib
import dataclasses

import pytest
from fastapi.testclient import TestClient

from veilback.web.screens import system
from veilback.web.screens.shell import nav_groups
from veilback.web.web import create_app
from test_surveys_web_shell import SETTINGS, FakeRepo, msal, sign_in  # noqa: F401  (fixtures)


class FakeConn:
    def execute(self, sql, *a):
        row = ({"total": 5, "active": 2, "finished": 2, "draft": 1} if "FROM cycle" in sql
               else {"weight_manager": 1, "weight_peer": 1, "weight_report": 1, "level_medium": 3.01, "level_high": 4,
                     "set_by": None, "set_at": None} if "FROM score_rule" in sql
               else {"pending": 3, "failed": 0} if "notify_outbox" in sql else {"?column?": 1})
        return type("R", (), {"fetchone": lambda self: row})()


class Repo(FakeRepo):
    def __init__(self):
        super().__init__()
        self.people.add("adm@x.test")
        self.scopes["adm@x.test"] = {"surveys_admin"}

    def get_person(self, conn, email):
        p = super().get_person(conn, email)
        return p and {**p, "display_name": "Ann Test"}


def make(msal, test_mode):
    settings = dataclasses.replace(SETTINGS, test_mode=test_mode) if test_mode else SETTINGS
    app = create_app(settings, connect=lambda: contextlib.nullcontext(FakeConn()), repo=Repo(),
                     msal_app=None if test_mode else msal)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


def login_test(client, email):
    client.get("/app/login")
    client.post("/app/test-login", data={"email": email})


def test_system_needs_sign_in_and_the_admin_scope(msal):
    c = make(msal, False)
    assert c.get("/app/system").status_code == 401
    sign_in(c, msal, "ann@x.test")  # only surveys_hr
    assert c.get("/app/system").status_code == 403


def test_system_for_admin_shows_real_counts_and_no_demo_outside_test_mode(msal):
    c = make(msal, False)
    sign_in(c, msal, "adm@x.test")
    r = c.get("/app/system")
    assert r.status_code == 200 and "<b>5</b>" in r.text and "Циклів усього" in r.text
    assert "демо-дані" not in r.text and "21 день" not in r.text and "немає даних" not in r.text
    assert "час відповіді" in r.text and "3 у черзі, 0 із помилкою" in r.text and system.package_version() in r.text
    assert "остання синхронізація 1 хв тому" in r.text  # FakeRepo: both copies synced 60 s ago


def test_system_rows_are_real_and_a_stale_or_missing_grants_copy_is_visible():
    repo = Repo()
    rows = {r["name"]: r for r in system.health_rows(FakeConn(), repo, 3600)}
    assert list(rows) == ["База даних", "Версія пакета", "Черга сповіщень", "Копія довідника", "Копія прав доступу"]
    assert all(r["ok"] for r in rows.values()) and "demo" not in rows["База даних"]
    repo.ages = {"directory": 60.0, "grants": 7200.0}
    stale = {r["name"]: r for r in system.health_rows(FakeConn(), repo, 3600)}
    assert stale["Копія прав доступу"]["ok"] is False and "застаріла" in stale["Копія прав доступу"]["detail"]
    assert stale["Копія довідника"]["ok"] is True
    repo.ages = {"directory": 60.0}  # grants never synced
    assert {r["name"]: r for r in system.health_rows(FakeConn(), repo, 3600)}["Копія прав доступу"]["detail"] == "ще не синхронізовано"


def test_account_for_everyone_signed_in_with_logout_form(msal):
    c = make(msal, False)
    assert c.get("/app/account").status_code == 401
    sign_in(c, msal, "ann@x.test")
    r = c.get("/app/account")
    assert r.status_code == 200 and "Ann Test" in r.text and "ann@x.test" in r.text and "Звіти HR" in r.text
    assert 'action="/app/logout"' in r.text
    assert "disabled" not in r.text and "Мова й часовий пояс" not in r.text and "не в POC" not in r.text


@pytest.mark.parametrize("scopes,has_system", [(set(), False), ({"surveys_admin"}, True)])
def test_nav_entries(scopes, has_system):
    labels = [i["label"] for g in nav_groups(scopes, "/app/") for i in g["items"]]
    assert ("Система" in labels) is has_system and "Акаунт" in labels


def test_account_theme_options_and_shell_toggle_no_inline_script(msal):
    c = make(msal, False)
    sign_in(c, msal, "ann@x.test")
    text = c.get("/app/account").text
    for mode in ("light", "dark", "auto"):
        assert f'data-theme-set="{mode}"' in text
    assert "Як у системі" in text and "data-theme-toggle" in text
    assert "<script>" not in text and "onclick" not in text
