"""«Переглянути як…» (RULES W7): allowlist-only, dev / test mode only, read-only, TEST cycles
only, audited. No DB: fake repo and a recording connection; the SQL is on the Postgres tier (test_surveys_view_as_db)."""
import contextlib
import dataclasses

import pytest
from fastapi.testclient import TestClient

from veilback.web.settings import load_settings
from veilback.web.web import create_app
from test_surveys_web_shell import CYCLE, SETTINGS, FakeRepo, csrf_of, msal, sign_in  # noqa: F401  (fixtures)

ADMIN = "adm@x.test"
DEV = dataclasses.replace(SETTINGS, dev_test_launch=True, view_as_admins=frozenset({ADMIN}), impersonation=True)
DEV_ENV = {
    "SURVEYS_DEV_TEST_LAUNCH": "1", "SURVEYS_VIEW_AS_ADMINS": " Adm@X.test ,", "SURVEYS_ALLOW_IMPERSONATION": "1",
    "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db:5432/surveys_dev", "SURVEYS_SESSION_SECRET": "s" * 32,
    "SURVEYS_BASE_URL": "https://surveys-dev.example.test", "SURVEYS_ENTRA_TENANT_ID": "7f1c0a3e-1b7d-4c1c-9d54-2f6a1a1b2c3d",
    "SURVEYS_ENTRA_CLIENT_ID": "cid", "SURVEYS_ENTRA_CLIENT_SECRET": "real-secret",
}


class Conn:
    def __init__(self):
        self.sql = []

    def execute(self, sql, *a):
        self.sql.append(sql)


class Repo(FakeRepo):
    def __init__(self):
        super().__init__()
        self.people |= {ADMIN}
        self.scopes[ADMIN] = {"surveys_admin"}
        self.scopes["bob@x.test"] = {"surveys_exec"}
        self.audit = []
        self.issued = []

    def get_person(self, conn, email):
        return {"work_email": email, "display_name": email.split("@")[0].title()} if email.lower() in self.people else None

    def search_directory(self, conn, q):
        return [{"work_email": "bob@x.test", "display_name": "Bob", "scopes": ["surveys_exec"]}]

    def audit_view_as(self, conn, action, actor, target):
        self.audit.append((action, actor, target))

    def claim_issuance(self, *a):
        self.issued.append(a)
        return "bob@x.test"


def make(msal, settings=DEV, repo=None):
    conn = Conn()
    app = create_app(settings, connect=lambda: contextlib.nullcontext(conn), repo=repo or Repo(), msal_app=msal,
                     master_key=b"k" * 32)
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.conn = conn
    return c


def start(c, who="bob@x.test"):
    return c.post("/app/view-as", data={"email": who, "csrf": csrf_of(c)})


def test_env_allowlist_refused_off_dev_and_parsed_on_dev():
    assert load_settings(DEV_ENV).view_as_admins == {ADMIN}
    for env in ({k: v for k, v in DEV_ENV.items() if k != "SURVEYS_DEV_TEST_LAUNCH"},  # no dev flag
                {**DEV_ENV, "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@db/surveys"}):  # the prod database
        with pytest.raises(RuntimeError):
            load_settings(env)


def test_off_dev_the_feature_does_not_exist_even_with_an_allowlist(msal):
    c = make(msal, dataclasses.replace(SETTINGS, view_as_admins=frozenset({ADMIN}), impersonation=True))  # no dev flag
    sign_in(c, msal, ADMIN)
    assert c.get("/app/view-as").status_code == 404
    assert "Переглянути як" not in c.get("/app/account").text


def test_only_the_allowlist_may_start_not_hr_not_anyone(msal):
    c = make(msal)
    sign_in(c, msal, "ann@x.test")  # surveys_hr
    assert c.get("/app/view-as").status_code == 404
    assert start(c).status_code == 404
    assert "view_as" not in c.get("/app/").text and "Переглянути як" not in c.get("/app/account").text


def test_start_shows_bar_renders_as_target_and_audits(msal):
    c = make(msal)
    sign_in(c, msal, ADMIN)
    assert "Переглянути як…" in c.get("/app/account").text and c.get("/app/view-as?q=bo").status_code == 200
    assert start(c).headers["location"] == "/app/"
    page = c.get("/app/account", headers={"accept": "text/html"})
    assert "Ви переглядаєте як <b>Bob</b> (bob@x.test)" in page.text and "Вийти з перегляду" in page.text
    assert "bob@x.test" in page.text and "Звіти HR" not in page.text and "Керівництво (CEO)" in page.text  # Bob's scopes
    assert c.get("/app/view-as.css").status_code == 200
    assert c.app.state.view_as_admins == {ADMIN}
    assert any("search_path TO view_as" in s for s in c.conn.sql)  # TEST cycles only


def test_every_write_is_refused_while_viewing_incl_ballot_issuance(msal):
    repo = Repo()
    c = make(msal, repo=repo)
    sign_in(c, msal, ADMIN)
    start(c, "ann@x.test")  # Ann has a task, so these would work for her
    token = csrf_of(c)
    html = {"accept": "text/html"}
    done = c.post(f"/app/cycles/{CYCLE}/done", data={"csrf": token, "reviewee": "bob@x.test", "role": "peer"}, headers=html)
    assert done.status_code == 403 and "лише для читання" in done.text and "Ann (ann@x.test)" in done.text
    assert repo.tasks[("ann@x.test", "bob@x.test", "peer")] is False
    ballot = c.post(f"/app/cycles/{CYCLE}/ballots", headers={"x-csrf-token": token},
                    json={"reviewee": "bob@x.test", "role": "peer", "blinded": "AAAA"})
    assert ballot.status_code == 403 and "лише для читання" in ballot.json()["detail"] and repo.issued == []


def test_get_handlers_that_write_do_nothing_while_viewing(msal, monkeypatch):
    """The method-only gate let the support lookup (audit INSERT as the viewed HR person) and
    GET /app/unlock (expire_due UPDATE/DELETE) write during view-as."""
    from veilback.web import repo_reissue, repo_unlock
    writes = []
    monkeypatch.setattr(repo_reissue, "list_launched", lambda conn: [{"id": CYCLE, "name": "TEST"}])
    monkeypatch.setattr(repo_reissue, "find_rows", lambda *a: writes.append(("find_rows", a)) or [])
    monkeypatch.setattr(repo_unlock, "expire_due", lambda conn: writes.append(("expire_due",)))
    from veilback.web import holders
    monkeypatch.setattr(repo_unlock, "my_holder_cycles", lambda *a: [])
    monkeypatch.setattr(holders, "leak_warnings", lambda *a: [])
    c = make(msal)
    sign_in(c, msal, ADMIN)
    start(c, "ann@x.test")  # Ann is surveys_hr
    def search():  # the address goes in a form body
        return c.post("/app/admin/support/search", data={"csrf": csrf_of(c), "q": "bob@x.test"}, headers={"accept": "text/html"})

    lookup = search()
    c.get("/app/unlock", headers={"accept": "text/html"})
    assert lookup.status_code == 403 and "лише для читання" in lookup.text
    assert c.get("/app/admin/support", headers={"accept": "text/html"}).status_code == 200  # the empty page still shows
    assert writes == []
    c.post("/app/view-as/stop", data={"csrf": csrf_of(c)})  # control: the same lookup as the real person is audited
    sign_in(c, msal, "ann@x.test")
    assert search().status_code == 200
    assert [w[0] for w in writes] == ["find_rows"]


def test_non_test_cycles_are_hidden_via_the_per_request_connection(msal):
    c = make(msal)
    sign_in(c, msal, ADMIN)
    c.get("/app/")
    assert not any("search_path" in s for s in c.conn.sql)  # not viewing: nothing shadowed
    start(c)
    c.get("/app/")
    assert any("search_path TO view_as" in s for s in c.conn.sql)


def test_stop_restores_own_identity_audits_and_writes_work_again(msal):
    repo = Repo()
    c = make(msal, repo=repo)
    sign_in(c, msal, ADMIN)
    start(c)
    stop = c.post("/app/view-as/stop", data={"csrf": csrf_of(c)})
    assert stop.status_code == 303
    assert repo.audit == [("view_as_start", ADMIN, "bob@x.test"), ("view_as_stop", ADMIN, "bob@x.test")]
    page = c.get("/app/account", headers={"accept": "text/html"})
    assert ADMIN in page.text and "Ви переглядаєте" not in page.text
    again = c.post(f"/app/cycles/{CYCLE}/done", data={"csrf": csrf_of(c), "reviewee": "bob@x.test", "role": "peer"})
    assert "лише для читання" not in again.text  # the normal G5 answer (not a participant), not the view-as note



def test_bar_goes_in_after_the_test_banner_and_escapes_the_name():
    from veilback.web.screens.view_as import inject_bar
    page = inject_bar('<html><head></head><body class="x"><div class="test-mode-banner" role="alert">T</div><main/>', "<i>B</i>", "b@x", "tok")
    assert page.index("test-mode-banner") < page.index("view-as-bar") < page.index("<main/>") and "<i>B</i>" not in page


def test_dev_gate_checks_the_signed_in_admin_not_the_viewed_person(msal):
    """The dev sign-in gate applies to the real session, so the admin can view as an employee
    with no surveys grant; an admin who loses their own grant is signed out."""
    repo = Repo()
    repo.people |= {"carl@x.test"}  # an employee with no surveys grant
    c = make(msal, repo=repo)
    sign_in(c, msal, ADMIN)
    assert start(c, "carl@x.test").headers["location"] == "/app/"
    page = c.get("/app/account", headers={"accept": "text/html"})
    assert page.status_code == 200 and "carl@x.test" in page.text
    repo.scopes[ADMIN] = set()
    assert c.get("/app/account").status_code == 401
