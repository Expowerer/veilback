"""Unit tests (FastAPI TestClient, no DB) of the surveys web shell: RULES W1-W5, G5."""
import ast
import contextlib
import dataclasses
import html
import pathlib
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.web import auth, db
from veilback.web.security import CSP
from veilback.web.settings import Settings, load_settings
from veilback.web.web import create_app

ROOT = pathlib.Path(__file__).resolve().parents[1]
PKG = ROOT / "src/veilback/web"
CYCLE = str(uuid.uuid4())
STATE = "state-1"


class IdentityFake:
    """Stand-in for repo_web.bind_identity / identity_email: an account binds to the person at its address once;
    afterwards the account (not the address) finds the person. The SQL is tested on the Postgres tier."""
    bound = None

    def bind_identity(self, conn, tenant, account, email):
        self.bound = {} if self.bound is None else self.bound
        self.bind_calls = getattr(self, "bind_calls", []) + [(tenant, account, email)]
        if (tenant, account) not in self.bound:
            if self.get_person(conn, email) is None or email in self.bound.values():
                return None
            self.bound[(tenant, account)] = email
        return {"work_email": self.bound[(tenant, account)], "display_name": "x"}

    def identity_email(self, conn, tenant, account):
        return (self.bound or {}).get((tenant, account))


class FakeRepo(IdentityFake):
    """In-memory stand-in for veilback.web.repo_web (the SQL itself is tested on the Postgres tier)."""

    def __init__(self):
        self.people = {"ann@x.test", "bob@x.test"}
        self.scopes = {"ann@x.test": {"surveys_hr"}}
        self.tasks = {("ann@x.test", "bob@x.test", "peer"): False}
        self.signins = []
        self.ages = {"directory": 60.0, "grants": 60.0}  # seconds since the last successful sync

    def sync_ages(self, conn):
        return dict(self.ages)

    def record_signin(self, conn, email):
        self.signins.append(email.lower())

    def list_cycle_keys(self, conn, cycle_id, email):  # dev flag: the landing asks for the link code of every cycle
        return []

    def get_person(self, conn, email):
        return {"work_email": email} if email.lower() in self.people else None

    def get_scopes(self, conn, email):
        return set(self.scopes.get(email.lower(), ()))

    def list_peer_choices(self, conn, email):
        return []

    def list_my_cycles(self, conn, email):
        return [{"id": CYCLE, "name": "Cycle One"}] if any(k[0] == email for k in self.tasks) else []

    def list_my_waves(self, conn, email):
        return []

    def list_my_tasks(self, conn, email):
        return [{"cycle_id": CYCLE, "reviewee": k[1], "role": k[2], "done": v}
                for k, v in self.tasks.items() if k[0] == email]

    def mark_done(self, conn, cycle_id, reviewer, reviewee, role):
        if (reviewer, reviewee, role) not in self.tasks:
            return False
        self.tasks[(reviewer, reviewee, role)] = True
        return True


class FakeMsal:
    email = "ann@x.test"
    tid = "tid"
    upn = None
    omit_email = False
    oid = None
    sub = None
    acct = None

    def initiate_auth_code_flow(self, scopes, redirect_uri, prompt=None):
        return {"state": STATE, "auth_uri": "https://login.example/authorize"}

    def acquire_token_by_auth_code_flow(self, flow, params):
        claims = {"tid": self.tid, "preferred_username": self.upn or self.email,
                  }
        oid = "oid-" + self.email.lower() if self.oid is None else self.oid  # "" = the IdP sends no oid
        if oid:
            claims["oid"] = oid
        if self.sub:
            claims["sub"] = self.sub
        if self.acct:
            claims["acct"] = self.acct
        if not self.omit_email:
            claims["email"] = self.email
        return {"id_token_claims": claims}


SETTINGS = Settings("postgresql://surveys_web@h/surveys", "cid", "tid", "sec", "s" * 32, "https://surveys.test")


@pytest.fixture
def repo():
    return FakeRepo()


@pytest.fixture
def msal():
    return FakeMsal()


@pytest.fixture
def client(repo, msal):
    app = create_app(SETTINGS, connect=contextlib.nullcontext, repo=repo, msal_app=msal)
    return TestClient(app, base_url="https://surveys.test", follow_redirects=False)


def sign_in(client, msal, email="ann@x.test"):
    msal.email = email
    client.get("/app/login")
    return client.get("/app/auth/callback", params={"state": STATE, "code": "c"})


def csrf_of(client):
    return re.search(r'name="csrf" value="([^"]+)"', client.get("/app/").text).group(1)


def test_w1_no_main_db_field_and_no_portal_imports():  # rule: W1
    assert not [f.name for f in dataclasses.fields(Settings) if "main" in f.name or f.name == "dsn"]
    assert [f.name for f in dataclasses.fields(Settings)].count("database_url") == 1
    for py in PKG.rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            for m in mods:
                top = m.split(".")[0]
                assert top not in ("app", "transport", "jobs"), f"{py.name} imports {m}"
                # the shared anonymity core is allowed; the rest of core is not
                assert top != "core" or m.startswith("veilback.core"), f"{py.name} imports {m}"


def test_w1_web_connects_only_as_surveys_web():  # rule: W1
    db.check_role("surveys_web")
    for other in ("surveys_submit", "surveys_sync", "postgres"):
        with pytest.raises(RuntimeError):
            db.check_role(other)


def test_w2_session_cookie_attributes_and_paths(client, msal):  # rule: W2
    all_cookies = sign_in(client, msal).headers["set-cookie"]  # also carries the pre-auth cookie's deletion
    cookie = all_cookies[all_cookies.index("surveys_session="):]
    low = cookie.lower()
    assert "httponly" in low and "secure" in low and "samesite=lax" in low and "path=/app" in low
    paths = {r.path for r in client.app.routes if hasattr(r, "methods")}
    paths.discard("/healthz")  # the one route outside /app: fixed text, no session (SURVDEPLOY2)
    assert paths and all(p.startswith("/app/") for p in paths), paths


def test_w3_directory_member_signs_in_and_sees_only_own_cycles(client, msal):  # rule: W3
    assert sign_in(client, msal).headers["location"] == "/app/"
    page = client.get("/app/").text
    assert "ann@x.test" in page and "Cycle One" in page and "bob@x.test (Оцінка колеги)" in page
    client.post("/app/logout", data={"csrf": csrf_of(client)})
    sign_in(client, msal, "bob@x.test")
    assert "Cycle One" not in client.get("/app/").text


def test_w3_not_in_directory_is_refused(client, msal):  # rule: W3
    sign_in(client, msal, "eve@x.test")
    assert "акаунта немає в довіднику" in client.get("/app/").text
    assert client.get("/app/screen/hr").status_code == 401


def test_w3_screens_need_their_scope(client, msal, repo):  # rule: W3
    assert client.get("/app/screen/hr").status_code == 401
    sign_in(client, msal)
    assert client.get("/app/screen/hr").status_code == 200
    assert client.get("/app/screen/admin").status_code == 403
    assert client.get("/app/screen/nope").status_code == 404


def test_w4_web_reads_the_synced_grant_copy_each_request(client, msal, repo):  # rule: W4
    sign_in(client, msal)
    assert client.get("/app/screen/hr").status_code == 200
    repo.scopes["ann@x.test"] = set()  # the next sync dropped the grant
    assert client.get("/app/screen/hr").status_code == 403
    repo.people.discard("ann@x.test")  # and the directory copy
    assert client.get("/app/").text.count("Ви увійшли як") == 0


def test_w5_csp_has_no_inline_script_and_templates_have_none(client):  # rule: W5
    csp = client.get("/app/").headers["content-security-policy"]
    assert csp == CSP
    script_src = re.search(r"script-src ([^;]*)", csp).group(1)
    assert "unsafe-inline" not in script_src and "unsafe-eval" not in script_src
    for tpl in (PKG / "templates").rglob("*.html"):
        for tag in re.findall(r"<script\b[^>]*>", tpl.read_text(encoding="utf-8")):
            if tag == '<script type="importmap">':  # F3: data, not code; its CSP hash is checked in test_surveys_answer_form
                continue
            assert "src=" in tag and "integrity=" in tag, f"{tpl.name}: {tag}"


def test_w5_csrf_required_on_every_state_changing_request(client, msal):  # rule: W5
    sign_in(client, msal)
    token = csrf_of(client)
    assert client.post("/app/logout").status_code == 403
    assert client.post("/app/logout", data={"csrf": "wrong"}).status_code == 403
    assert client.post("/app/logout", headers={"x-csrf-token": token}).status_code == 303


def test_g5_reviewer_marks_own_row_done(client, msal, repo):  # rule: G5
    sign_in(client, msal)
    body = {"reviewee": "bob@x.test", "role": "peer", "csrf": csrf_of(client)}
    assert client.post(f"/app/cycles/{CYCLE}/done", data=body).status_code == 303
    assert repo.tasks[("ann@x.test", "bob@x.test", "peer")] is True


def test_g5_other_person_or_row_or_missing_csrf_is_refused(client, msal, repo):  # rule: G5
    sign_in(client, msal, "bob@x.test")  # bob is the reviewee, not the reviewer
    body = {"reviewee": "bob@x.test", "role": "peer", "csrf": csrf_of(client)}
    assert client.post(f"/app/cycles/{CYCLE}/done", data=body).status_code == 403
    assert client.post(f"/app/cycles/{CYCLE}/done", data={**body, "role": "boss"}).status_code == 403
    assert client.post(f"/app/cycles/{CYCLE}/done", data={k: v for k, v in body.items() if k != "csrf"}).status_code == 403
    assert repo.tasks[("ann@x.test", "bob@x.test", "peer")] is False


def test_sign_in_state_is_single_use():
    stash, msal = auth.FlowStash(), FakeMsal()
    _, nonce = auth.start_sign_in(msal, "https://x/cb", stash)
    assert auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, "tid").email == "ann@x.test"
    with pytest.raises(auth.SignInError):
        auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, "tid")


def test_w2_login_sets_preauth_cookie_and_callback_needs_it(client, msal):  # rule: W2
    cookie = client.get("/app/login").headers["set-cookie"].lower()
    assert cookie.startswith("surveys_login=")
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie and "path=/app" in cookie
    victim = TestClient(client.app, base_url="https://surveys.test", follow_redirects=False)  # no cookie
    victim.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    assert "Не вдалося увійти" in victim.get("/app/").text
    # the attacker's own browser could still not replay it: state is single-use
    assert "Ви увійшли як" not in client.get("/app/").text
    client.get("/app/login")
    client.cookies.set("surveys_login", "forged", path="/app")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    assert "Не вдалося увійти" in client.get("/app/").text


def test_w2_callback_clears_the_preauth_cookie(client, msal):  # rule: W2
    assert "surveys_login=" in sign_in(client, msal).headers["set-cookie"]
    assert client.cookies.get("surveys_login") is None


def test_w3_token_from_another_tenant_is_refused(client, msal):  # rule: W3
    msal.tid = "other-tenant"
    sign_in(client, msal)
    assert "Не вдалося увійти" in client.get("/app/").text


def test_w3_identity_is_the_email_claim_case_insensitively(msal):  # rule: W3
    stash = auth.FlowStash()
    msal.email = "Ann@X.test"
    _, nonce = auth.start_sign_in(msal, "https://x/cb", stash)
    assert auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, "TID").email == "ann@x.test"
    msal.upn = "mallory@x.test"  # a differing preferred_username is not trusted
    _, nonce = auth.start_sign_in(msal, "https://x/cb", stash)
    with pytest.raises(auth.SignInError):
        auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, "tid")
    msal.upn = None
    msal.omit_email = True  # no email claim -> no identity
    _, nonce = auth.start_sign_in(msal, "https://x/cb", stash)
    with pytest.raises(auth.SignInError):
        auth.complete_sign_in(msal, stash, {"state": STATE}, nonce, "tid")


@pytest.mark.parametrize("tenant", ["common", "organizations", "consumers", "contoso.onmicrosoft.com"])
def test_w3_settings_refuse_a_non_guid_tenant(tenant):  # rule: W3
    env = {"SURVEYS_WEB_DATABASE_URL": "x", "SURVEYS_ENTRA_CLIENT_ID": "c", "SURVEYS_ENTRA_TENANT_ID": tenant,
           "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_SESSION_SECRET": "s", "SURVEYS_BASE_URL": "https://x"}
    with pytest.raises(RuntimeError):
        load_settings(env)
    assert load_settings({**env, "SURVEYS_ENTRA_TENANT_ID": str(uuid.uuid4())})


def test_flow_stash_is_capped_oldest_evicted():
    stash = auth.FlowStash(max_entries=3)
    for i in range(5):
        stash.put({"state": f"s{i}"}, "n")
    assert stash.pop("s0") is None and stash.pop("s1") is None and stash.pop("s4") is not None


def test_w6_sign_in_records_the_marker_only_for_directory_members(client, msal, repo):  # rule: W6
    sign_in(client, msal, "Ann@x.test")
    assert repo.signins == ["ann@x.test"]
    client.post("/app/logout", data={"csrf": csrf_of(client)})
    sign_in(client, msal, "eve@x.test")
    assert repo.signins == ["ann@x.test"]


def test_w3_nav_shows_each_link_once_across_scopes_but_every_scope_keeps_its_own():  # rule: W3
    from veilback.web.screens.shell import nav_groups

    def hrefs(scopes):
        return [(i["label"], i["href"]) for g in nav_groups(scopes, "/app/") for i in g["items"]]

    many = hrefs({"surveys_admin", "surveys_hr", "surveys_key_holder"})
    assert len(many) == len(set(many))
    assert ("Прогрес", "/app/admin/progress") in hrefs({"surveys_hr"}) and ("Відкрити результати", "/app/unlock") in hrefs({"surveys_key_holder"})


def test_nav_pulse_and_heatmap_entries_follow_the_page_scopes():
    from veilback.web.screens.shell import nav_groups

    def links(scopes, path="/app/"):
        return {i["href"]: i for g in nav_groups(scopes, path) for i in g["items"]}

    assert "/app/pulse" in links(set()) and not {"/app/pulse/new", "/app/pulse/results", "/app/heatmap"} & set(links(set()))
    hr = links({"surveys_hr"})
    assert "/app/pulse/results" in hr and "/app/heatmap" in hr and "/app/pulse/new" not in hr
    assert not {"/app/pulse/new", "/app/pulse/results"} & set(links({"surveys_admin"}))  # Pulse has its own right
    assert {"/app/pulse/new", "/app/pulse/results"} <= set(links({"surveys_pulse"})) and "/app/admin/cycles" not in links({"surveys_pulse"})
    assert "/app/heatmap" not in links({"surveys_admin", "surveys_pulse"})
    on = links({"surveys_pulse"}, "/app/pulse/new")
    assert on["/app/pulse/new"]["on"] and not on["/app/pulse"]["on"]
    assert all(i["href"] for g in nav_groups({"surveys_admin"}, "/app/") for i in g["items"])  # no greyed entries


def test_w3_hr_keeps_the_reports_link_next_to_my_report():  # rule: W3
    from veilback.web.screens.shell import nav_groups
    labels = [i["label"] for g in nav_groups({"surveys_hr"}, "/app/") for i in g["items"]]
    assert "Мій звіт" in labels and "Звіти 360°" in labels  # same page, different meaning: both stay


HTML = {"accept": "text/html,application/xhtml+xml"}


def test_page_errors_are_redirect_or_ukrainian_page_but_json_stays_json(client, msal):  # click-fix 4
    keys = f"/app/cycles/{CYCLE}/keys"
    assert client.get(keys).json() == {"detail": "sign in required"}  # fetch/API: JSON as before
    r = client.get(keys, headers=HTML)
    assert r.status_code == 303 and r.headers["location"] == "/app/"  # a page: back to the sign-in page
    sign_in(client, msal)
    r = client.get("/app/no-such-page", headers=HTML)
    assert r.status_code == 404 and "Сторінку не знайдено" in r.text and "Not Found" not in r.text
    assert client.get("/app/no-such-page").json() == {"detail": "Not Found"}
    assert client.get("/b/whatever", headers=HTML).json() == {"detail": "Not Found"}  # the ballot API never gets a page


def test_every_portal_page_names_only_the_persons_open_cycles_for_the_kept_copies(client, msal, repo):
    assert 'name="sv-open"' not in client.get("/app/").text  # signed out: nothing
    sign_in(client, msal)
    for path in ("/app/", "/app/account"):
        meta = re.search(r'<meta name="sv-open" data-rh="[0-9a-f]{32}" data-kept-open="([^"]*)">', client.get(path).text)
        assert html.unescape(meta.group(1)) == '{"%s": ""}' % CYCLE
    repo.tasks.clear()  # the cycle closed: the list is empty, so the browser drops its copy
    meta = re.search(r'data-kept-open="([^"]*)"', client.get("/app/account").text)
    assert html.unescape(meta.group(1)) == "{}"


def test_only_one_report_item_is_current_for_hr():
    from veilback.web.screens import shell
    scopes = frozenset({"surveys_hr"})
    for own, label in ((True, "Мій звіт"), (False, "Звіти 360°")):  # the address is a random key and does not say it
        on = [i["label"] for g in shell.nav_groups(scopes, "/app/reports/c1/k1", own) for i in g["items"] if i["on"]]
        assert on == [label], label
