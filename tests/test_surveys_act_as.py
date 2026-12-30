"""«Діяти як…» (docs/test-mode.md, migration 0216): a listed admin acts as another person on a test installation. The real
app on the real database as `surveys_web`; needs VEILBACK_TEST_PG_ADMIN_URL (those tests are skipped without it)."""
import base64
import contextlib
import dataclasses
import json
import re
import uuid
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient
from itsdangerous import TimestampSigner
from psycopg.rows import dict_row

from older_cycle import decided
from test_surveys_testkeys import ADMIN_URL, db, dbname, draft  # noqa: F401  (fixtures)
from test_surveys_view_as import DEV_ENV
from veilback.core import protocol
from veilback.core.run_mode import RunModeError
from veilback.jobs import apply_migrations
from veilback.web import repo_viewlog, testkeys
from veilback.web.screens import act_as
from veilback.web.settings import SESSION_COOKIE_NAME, Settings, load_settings
from veilback.web.web import check_act_as, create_app

MASTER = base64.urlsafe_b64encode(b"k" * 32).decode()
SECRET = "s" * 32
OLHA, OTHER, HOLDER, BOSS = "olha@x.test", "adam@x.test", "holder@x.test", "boss@x.test"
ANN, BOB, EVE = "ann@x.test", "bob@x.test", "eve@x.test"
ON = Settings("postgresql://surveys_web@h/surveys_dev", "", "", "", SECRET, "http://localhost", test_mode=True,
              act_as_admins=frozenset({OLHA}), test_keys=True, test_fill=True, assistant=True)
HTML = {"accept": "text/html"}
ACT_ENV = {**{k: v for k, v in DEV_ENV.items() if "VIEW_AS" not in k and "IMPERSONATION" not in k},
           "SURVEYS_ACT_AS": "1", "SURVEYS_ACT_AS_ADMINS": " Olha@x.test ,"}


# --- the setting
def test_the_setting_is_off_by_default_separate_and_refused_in_real_mode():
    got = load_settings(ACT_ENV)
    assert got.act_as_admins == {OLHA} and got.act_as_seconds == 7200 and not got.view_as_admins
    assert not load_settings(DEV_ENV).act_as_admins  # the view-only settings do not switch it on
    real = {k: v for k, v in ACT_ENV.items() if k != "SURVEYS_DEV_TEST_LAUNCH"}
    for bad in (real, {**real, "SURVEYS_ACT_AS": ""}, {**ACT_ENV, "SURVEYS_ACT_AS": "yes"},
                {**ACT_ENV, "SURVEYS_ACT_AS_SECONDS": "0"}, {**ACT_ENV, "SURVEYS_ACT_AS_SECONDS": "90000"}):
        with pytest.raises(RuntimeError, match="SURVEYS_ACT_AS"):
            load_settings(bad)
    with pytest.raises(RunModeError):  # settings built past load_settings
        create_app(dataclasses.replace(ON, test_mode=False), connect=contextlib.nullcontext, msal_app=object())


def test_the_view_log_names_the_admin_not_the_acted_person():
    request = SimpleNamespace(session={"email": ANN}, state=SimpleNamespace(act_as={"real": OLHA, "email": ANN}))
    assert repo_viewlog.actor_of(request, ANN) == (OLHA, "; act-as " + ANN)
    assert repo_viewlog.actor_of(SimpleNamespace(session={"email": ANN}, state=SimpleNamespace()), ANN) == (ANN, "")


def every_route():
    """All state-changing addresses of the app with every option on, in test and in dev mode."""
    out = set()
    for test in (True, False):
        app = create_app(dataclasses.replace(ON, test_mode=test, dev_test_launch=not test, share_links=True, pulse_segments=True,
                                             view_as_admins=frozenset({OLHA}), impersonation=True),
                         connect=contextlib.nullcontext, msal_app=object(), master_key=MASTER)
        out |= {r.path for r in app.routes if set(getattr(r, "methods", None) or ()) - {"GET", "HEAD", "OPTIONS"}}
    return out


def test_every_state_changing_address_is_allowed_or_refused_by_name():
    """A new route fails here until somebody decides; until then the running app refuses it."""
    found = {p for p in every_route() if not p.startswith("/app/guest/")}  # refused as a whole
    named = act_as.ALLOWED | set(act_as.REFUSED)
    assert found - named == set() and named - found == set()
    assert not act_as.ALLOWED & set(act_as.REFUSED)


# --- the app
class World:
    def __init__(self, name):
        self.dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name)
        self.admin = psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row)

    @contextlib.contextmanager
    def web(self):
        with psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row) as c:
            c.execute("SET ROLE surveys_web")
            yield c

    def client(self, settings=ON):
        app = create_app(settings, connect=self.web, master_key=MASTER, msal_app=object())
        return TestClient(app, base_url="http://localhost", follow_redirects=False)

    def one(self, sql, *args):
        return next(iter(self.admin.execute(sql, args).fetchone().values()))

    def audit(self, action):
        return [(r["actor"], r["detail"]) for r in self.admin.execute(
            "SELECT actor, detail FROM cycle_audit WHERE action = %s ORDER BY id", (action,)).fetchall()]


@pytest.fixture(scope="module")
def migrated(dbname):  # noqa: F811
    w = World(dbname)
    for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
        with w.admin.transaction():
            w.admin.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
            w.admin.execute(f.read_text(encoding="utf-8"))
    for e, boss in ((OLHA, BOSS), (OTHER, None), (HOLDER, None), (BOSS, None), (ANN, None), (BOB, None), (EVE, None)):
        w.admin.execute("INSERT INTO directory (work_email, display_name, person_key, manager_email) VALUES (%s, %s, %s, %s)",
                        (e, e.split("@")[0].title(), "pk-" + e, boss))
    for e, scope in ((OLHA, "surveys_admin"), (OLHA, "surveys_hr"), (OTHER, "surveys_admin"), (HOLDER, "surveys_key_holder"),
                     (BOSS, "surveys_admin")):
        w.admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (e, scope, "pk-" + e))
    yield w
    w.admin.close()


@pytest.fixture
def w(migrated):
    """Every test sees no journal lines, no acting and no mark of a real cycle from the one before."""
    migrated.admin.execute("DELETE FROM cycle_audit WHERE action LIKE 'act_as%'; DELETE FROM act_as_session; "
                           "ALTER TABLE real_cycle_seen DISABLE TRIGGER USER; DELETE FROM real_cycle_seen; "
                           "ALTER TABLE real_cycle_seen ENABLE TRIGGER USER; DELETE FROM directory_signin")
    return migrated


def token(c, path="/app/account"):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path, headers=HTML).text).group(1)


def sign_in(c, who=OLHA):
    page = c.get("/app/login")
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    assert c.post("/app/test-login", data={"email": who, "csrf": csrf}).status_code == 303
    return c


def act(c, who, **kw):
    return c.post("/app/act-as", data={"person": who, "csrf": kw.get("csrf") or token(c)}, headers=HTML)


def stop(c):
    return c.post("/app/act-as/stop", data={"csrf": token(c)}, headers=HTML)


def session_of(c):
    raw = TimestampSigner(SECRET).unsign(next(k.value for k in c.cookies.jar if k.name == SESSION_COOKIE_NAME).strip('"').encode())
    return json.loads(base64.b64decode(raw))


def forge(c, secret=SECRET, **fields):
    value = TimestampSigner(secret).sign(base64.b64encode(json.dumps({**session_of(c), **fields}).encode())).decode()
    c.cookies.clear()
    c.cookies.set(SESSION_COOKIE_NAME, value, domain="localhost.local", path="/app")


def launched(w, reviewee=EVE, reviewers=(ANN, BOB)):
    cid = draft(w.admin, f"TEST {uuid.uuid4().hex[:6]}")
    for r in reviewers:
        w.admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', true)",
                        (cid, reviewee, r))
    with w.web() as conn:
        decided(w.admin, cid)
        testkeys.launch(conn, cid, OLHA, MASTER, 1024)
    return cid


def blinded(w, cid, who, reviewee=EVE):
    """What the form's script sends: a really blinded message, so the whole issuance path runs."""
    from cryptography.hazmat.primitives import serialization
    from veilback.core import blind_ballot as bb
    der = w.one("SELECT sign_public_key FROM cycle_role_key WHERE cycle_id = %s AND role = 'peer'", cid)
    pub = serialization.load_der_public_key(bytes(der))
    return base64.b64encode(b"\x01" * (pub.key_size // 8)).decode()


def ask_ballot(w, c, cid, who, csrf=None):
    return c.post(f"/app/cycles/{cid}/ballots", headers={"x-csrf-token": csrf or token(c)},
                  json={"reviewee": EVE, "role": "peer", "blinded": blinded(w, cid, who)})


@db
def test_off_the_mode_does_not_exist_and_a_crafted_request_or_field_does_nothing(w):
    c = sign_in(w.client(dataclasses.replace(ON, act_as_admins=frozenset())))
    assert "Діяти як" not in c.get("/app/account").text
    assert c.get("/app/act-as").status_code == 404 and act(c, ANN).status_code == 404
    with w.web() as conn:  # even a live row and a well signed field: the app does not look at them
        ident = conn.execute("SELECT act_as_start(%s, %s, 7200) AS i", (OLHA, ANN)).fetchone()["i"]
    forge(c, act_as=str(ident))
    page = c.get("/app/account").text
    assert OLHA in page and "act-as-bar" not in page and ANN not in page


@db
def test_only_a_listed_admin_who_still_holds_the_right_may_start(w):
    for who in (OTHER, ANN):  # an admin who is not listed, an employee
        c = sign_in(w.client(), who)
        assert "Діяти як" not in c.get("/app/account").text
        assert c.get("/app/act-as").status_code == 404 and act(c, BOB).status_code == 404
    c = sign_in(w.client(dataclasses.replace(ON, act_as_admins=frozenset({OLHA, ANN}))), ANN)
    assert act(c, BOB).status_code == 404  # listed, but no surveys_admin
    assert w.audit("act_as_start") == [] and w.one("SELECT count(*) FROM act_as_session") == 0


@db
def test_acting_shows_the_person_the_bar_and_stops_with_one_press(w):
    c = sign_in(w.client())
    before = session_of(c)
    assert "Діяти як…" in c.get("/app/account").text and "Ann" in c.get("/app/act-as").text
    assert act(c, ANN).headers["location"] == "/app/"
    page = c.get("/app/account", headers=HTML)
    assert "<b>Olha</b> діє як <b>Ann</b> (ann@x.test)" in page.text and 'action="/app/act-as/stop"' in page.text
    assert "Діяти як…</a>" not in page.text and "Переглянути як" not in page.text and "HR-адмін" not in page.text
    assert "act-as-bar" in c.get("/app/nothing-here", headers=HTML).text  # any page at all
    assert "act-as-bar" in c.get("/app/admin/cycles", headers=HTML).text  # an error page too: Ann is no admin
    assert c.get("/app/act-as.css").status_code == 200
    assert {k: v for k, v in session_of(c).items() if k != "act_as"} == before  # nothing of Ann in the admin's session
    assert stop(c).headers["location"] == "/app/act-as"
    assert session_of(c) == before
    page = c.get("/app/account", headers=HTML).text
    assert OLHA in page and "act-as-bar" not in page
    assert w.audit("act_as_start") == [(OLHA, "як " + ANN)] == w.audit("act_as_stop")
    assert w.one("SELECT count(*) FROM directory_signin WHERE work_email = %s", ANN) == 0  # not «signed in»


@db
def test_two_people_answer_about_the_same_colleague_and_nothing_mixes(w):
    cid = launched(w)
    c = sign_in(w.client())
    act(c, ANN)
    ann_page = c.get("/app/", headers=HTML).text
    ann_form = c.get(re.search(r'href="(/app/reviews/a/[^"#]+)', ann_page).group(1), headers=HTML).text
    ann_token, ann_rh = token(c), re.search(r'data-rh="([0-9a-f]{32})"', ann_page).group(1)
    got = ask_ballot(w, c, cid, ANN)
    assert got.status_code == 200, got.text
    stop(c)
    act(c, BOB)
    bob_page = c.get("/app/", headers=HTML).text
    bob_rh = re.search(r'data-rh="([0-9a-f]{32})"', bob_page).group(1)
    assert ann_rh != bob_rh and ann_rh not in bob_page and ANN not in bob_page
    assert ann_token not in bob_page and ann_token in ann_form
    # Ann's page, still open: its token is worth nothing now, neither as Bob nor as the admin
    assert ask_ballot(w, c, cid, BOB, csrf=ann_token).status_code == 403
    assert ask_ballot(w, c, cid, BOB).status_code == 200
    rows = w.admin.execute("SELECT reviewer FROM issuance WHERE cycle_id = %s ORDER BY 1", (cid,)).fetchall()
    assert [r["reviewer"] for r in rows] == [ANN, BOB]  # business rows: the acted people
    done = {"reviewee": EVE, "role": "peer"}
    assert c.post(f"/app/cycles/{cid}/done", data={**done, "csrf": token(c)}).status_code == 303
    stop(c)
    own = c.get("/app/", headers=HTML).text  # the admin's own page: neither person, no form of theirs
    assert ann_rh not in own and bob_rh not in own and "/app/reviews/a/" not in own
    stale = c.post(f"/app/cycles/{cid}/done", data={**done, "csrf": ann_token}, headers=HTML)
    assert stale.status_code == 403 and "Сторінка застаріла" in stale.text
    act(c, ANN)
    again = c.get("/app/", headers=HTML).text
    assert ann_rh in again and bob_rh not in again and ann_token not in again
    assert w.one("SELECT done FROM participant WHERE cycle_id = %s AND reviewer = %s", cid, ANN) is False


@db
def test_the_journal_names_the_admin_and_the_hour_but_no_form(w):
    cid = launched(w)
    c = sign_in(w.client())
    act(c, ANN)
    ask_ballot(w, c, cid, ANN)
    c.post(f"/app/cycles/{cid}/done", data={"reviewee": EVE, "role": "peer", "csrf": token(c)})
    c.post("/app/account/language", data={"lang": "en", "csrf": token(c)})  # refused, written down too
    assert w.audit("act_as_request") == [(OLHA, "як " + ANN)] * 3
    assert w.one("SELECT bool_and(cycle_id IS NULL AND at = date_trunc('hour', at)) FROM cycle_audit WHERE action = 'act_as_request'")


@db
def test_the_cycle_is_marked_for_good_only_when_an_answer_permit_was_taken(w):
    marked, plain = launched(w), launched(w)
    c = sign_in(w.client())
    act(c, ANN)
    ask_ballot(w, c, marked, ANN)
    stop(c)
    off = sign_in(w.client(dataclasses.replace(ON, act_as_admins=frozenset())))  # also when the mode is off again
    note = "є відповіді, внесені в режимі тестування"
    for path in ("/app/admin/cycles/", "/app/admin/manage/"):
        assert note in off.get(f"{path}{marked}").text and note not in off.get(f"{path}{plain}").text
    with w.web() as conn, pytest.raises(psycopg.errors.InsufficientPrivilege):
        conn.execute("DELETE FROM cycle_acted")


REFUSED_POSTS = [("/app/holder/key", {}), ("/app/holder/key/challenge", {}), ("/app/holder/key/verify", {}),
                 ("/app/holder/key/revoke", {}), ("/app/holder/code/{id}/announced", {}), ("/app/unlock/{id}/share", {}),
                 ("/app/results/access", {}), ("/app/admin/employees/manager", {}), ("/app/admin/employees/add", {}),
                 ("/app/account/language", {"lang": "en"}), ("/app/account/assistant", {"action": "create"}), ("/app/assistant", {}),
                 ("/app/system/scores", {}), ("/app/system/send-mode", {}), ("/app/test-login", {"email": BOB}), ("/app/act-as", {"person": BOB}),
                 ("/app/admin/progress/{id}/remind", {}), ("/app/admin/cycles/{id}/notify-closed", {}),
                 ("/app/admin/cycles/{id}/guest-invite", {}), ("/app/guest/i/enter", {})]


@db
def test_key_holder_rights_settings_mail_sign_in_and_a_third_person_are_refused(w):
    cid = launched(w)
    c = sign_in(w.client())
    for who in (HOLDER, BOSS):  # a key holder; the admin's own manager, an admin too
        act(c, who)
        csrf = token(c)
        for path, data in REFUSED_POSTS:
            r = c.post(path.format(id=cid), data={**data, "csrf": csrf}, headers=HTML)
            assert r.status_code == 403 and "Недоступно, поки ви дієте" in r.text, (who, path, r.status_code)
        for path in ("/app/holder/key", "/app/holder/code", f"/app/unlock/{cid}/window", "/app/login", "/app/act-as", "/app/guest/form"):
            assert c.get(path, headers=HTML).status_code == 403, path
        stop(c)
    assert w.audit("act_as_start") == [(OLHA, "як " + HOLDER), (OLHA, "як " + BOSS)]  # nobody else was started
    assert w.one("SELECT count(*) FROM holder_key") == 0 and w.one("SELECT count(*) FROM directory_signin") == 1


@db
def test_a_trial_is_neither_started_nor_moved_on_while_acting_and_no_letter_is_queued(w):
    """0218 and the trial (0231) together: the trial of the acted person is theirs, and acting only reads it."""
    settings = dataclasses.replace(ON, trial=True)
    boss = sign_in(w.client(settings), BOSS)
    r = boss.post("/app/admin/trial", data={"draft": "", "csrf": token(boss)}, headers=HTML)
    assert r.status_code == 303, r.text
    url = r.headers["location"]
    queued = w.one("SELECT count(*) FROM notify_outbox")
    c = sign_in(w.client(settings))
    act(c, BOSS)
    assert c.get(url, headers=HTML).status_code == 200  # read, not changed
    csrf = token(c)
    for path in ("/app/admin/trial", *(f"{url}/{step}" for step in
                                       ("peers", "launch", "fill", "close", "open", "check", "publish", "remove"))):
        r = c.post(path, data={"csrf": csrf}, headers=HTML)
        assert r.status_code == 403 and "Недоступно, поки ви дієте" in r.text, (path, r.status_code)
    stop(c)
    assert w.one("SELECT count(*) FROM cycle WHERE trial_owner IS NOT NULL AND status = 'draft'") == 1
    assert w.one("SELECT count(*) FROM notify_outbox") == queued
    assert boss.post(url + "/remove", data={"csrf": token(boss)}, headers=HTML).status_code == 303


@db
def test_the_database_refuses_too(w):
    cid = launched(w)
    with w.web() as conn:
        ident = str(conn.execute("SELECT act_as_start(%s, %s, 7200) AS i", (OLHA, HOLDER)).fetchone()["i"])
        for bad in ((ANN, BOB, 7200), (OLHA, OLHA, 7200), (OLHA, "nobody@x.test", 7200), (OLHA, BOB, 0), (OLHA, BOB, 999999)):
            assert conn.execute("SELECT act_as_start(%s, %s, %s) AS i", bad).fetchone()["i"] is None
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM act_as_session")
        conn.execute("SELECT set_config('surveys.act_as', %s, false)", (ident,))
        for sql in ("INSERT INTO directory_signin (work_email) VALUES ('holder@x.test')",
                    "INSERT INTO holder_key (email, public_key, fingerprint) VALUES ('holder@x.test', '\\x00', 'x')",
                    f"INSERT INTO cycle_code_announced (cycle_id, idx, holder_email) VALUES ('{cid}', 1, 'holder@x.test')",
                    f"INSERT INTO notify_close_request (cycle_id, requested_by) VALUES ('{cid}', 'x')",
                    f"INSERT INTO report_access_override (cycle_id, reviewee, manager_email, set_by) VALUES ('{cid}', 'a@x.test', 'b@x.test', 'x')"):
            with pytest.raises(psycopg.errors.RaiseException, match="while acting"):
                conn.execute(sql)
    w.admin.execute("SELECT set_config('surveys.act_as', %s, false)", (ident,))
    try:  # the owner's connection: the rights table refuses as well
        with pytest.raises(psycopg.errors.RaiseException, match="while acting"):
            w.admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES ('ann@x.test', 'surveys_hr', 'pk-ann@x.test')")
    finally:
        w.admin.execute("SELECT set_config('surveys.act_as', '', false)")


@db
def test_it_ends_with_the_time_the_right_the_list_or_the_stop_and_the_late_request_is_not_carried_out(w):
    cid = launched(w)

    def late(c, csrf):
        r = ask_ballot(w, c, cid, ANN, csrf=csrf)
        assert r.status_code == 403 and "act_as" not in session_of(c)
        return c.get("/app/account", headers=HTML).text

    c = sign_in(w.client())
    act(c, ANN)
    csrf = token(c)
    w.admin.execute("UPDATE act_as_session SET started_at = now() - interval '3 hours', expires_at = now() - interval '1 hour'")
    assert OLHA in late(c, csrf)
    assert w.audit("act_as_stop") == [(OLHA, "як " + ANN)]
    act(c, ANN)
    csrf = token(c)
    w.admin.execute("DELETE FROM directory_grant WHERE email = %s AND scope = 'surveys_admin'", (OLHA,))
    try:
        assert "act-as-bar" not in late(c, csrf)
    finally:
        w.admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)", (OLHA, "pk-" + OLHA))
    act(c, ANN)
    kept = {k.name: k.value for k in c.cookies.jar}[SESSION_COOKIE_NAME]  # the cookie of the acting, kept by somebody
    stop(c)
    replay = w.client()
    replay.cookies.set(SESSION_COOKIE_NAME, kept, domain="localhost.local", path="/app")
    back = replay.get("/app/account", headers=HTML)
    assert back.status_code == 303 and back.headers["location"] == "/app/"
    assert "Режим «Діяти як…» завершено" in replay.get("/app/", headers=HTML).text
    unlisted = w.client(dataclasses.replace(ON, act_as_admins=frozenset({OTHER})))
    act(c, ANN)
    unlisted.cookies.set(SESSION_COOKIE_NAME, {k.name: k.value for k in c.cookies.jar}[SESSION_COOKIE_NAME], domain="localhost.local", path="/app")
    assert unlisted.get("/app/account").status_code == 403
    assert w.one("SELECT count(*) FROM issuance WHERE cycle_id = %s", cid) == 0


@db
def test_a_forged_session_field_gives_nothing(w):
    c = sign_in(w.client())
    forge(c, secret="x" * 32, act_as=str(uuid.uuid4()))  # not signed with the app's secret
    assert c.get("/app/account").status_code == 401
    for value in (str(uuid.uuid4()), ANN, "1", {"email": ANN}):  # signed, but no such acting
        c = sign_in(w.client())
        forge(c, act_as=value)
        assert c.get("/app/account").status_code == 403
    with w.web() as conn:  # an acting of another admin
        ident = conn.execute("SELECT act_as_start(%s, %s, 7200) AS i", (OTHER, ANN)).fetchone()["i"]
    c = sign_in(w.client())
    forge(c, act_as=str(ident))
    assert c.get("/app/account").status_code == 403


@db
def test_no_acting_while_viewing_and_signing_out_ends_both(w):
    both = dataclasses.replace(ON, view_as_admins=frozenset({OLHA}), impersonation=True)
    c = sign_in(w.client(both))
    c.post("/app/view-as", data={"email": BOB, "csrf": token(c)})
    assert act(c, ANN).status_code == 403
    c.post("/app/view-as/stop", data={"csrf": token(c)})
    act(c, ANN)
    assert c.post("/app/view-as", data={"email": BOB, "csrf": token(c)}).status_code == 403
    assert c.post("/app/logout", data={"csrf": token(c)}).status_code == 303
    assert c.get("/app/account").status_code == 401 and len(w.audit("act_as_stop")) == 1


@db
def test_a_real_cycle_now_or_ever_switches_it_off_everywhere(w):
    c = sign_in(w.client())
    act(c, ANN)
    cid = draft(w.admin, "Autumn")
    with w.admin.transaction():  # as the launch would, without its key ceremony
        w.admin.execute("ALTER TABLE cycle DISABLE TRIGGER real_run_launch_check")
        decided(w.admin, cid)
        w.admin.execute("UPDATE cycle SET real_run = true, status = 'launched' WHERE id = %s", (cid,))
        w.admin.execute("ALTER TABLE cycle ENABLE TRIGGER real_run_launch_check")
    assert c.get("/app/account").status_code == 403  # the running acting ends at once
    w.admin.execute("SET session_replication_role = replica")
    w.admin.execute("DELETE FROM cycle_question WHERE cycle_id = %s", (cid,))
    w.admin.execute("DELETE FROM cycle WHERE id = %s", (cid,))
    w.admin.execute("SET session_replication_role = origin")
    assert w.one("SELECT count(*) FROM cycle WHERE real_run") == 0  # gone, but remembered
    assert c.get("/app/act-as").status_code == 404 and act(c, ANN).status_code == 404
    with w.web() as conn:
        assert conn.execute("SELECT act_as_start(%s, %s, 7200) AS i", (OLHA, ANN)).fetchone()["i"] is None
    with pytest.raises(RunModeError, match="launched as real"):
        check_act_as(ON, connect=lambda dsn: w.web())
    check_act_as(dataclasses.replace(ON, act_as_admins=frozenset()), connect=None)  # off: nothing is asked
    with pytest.raises(psycopg.errors.RaiseException):
        w.admin.execute("DELETE FROM real_cycle_seen")


@db
def test_admin_steps_and_colleagues_work_as_that_person(w):
    c = sign_in(w.client())
    act(c, BOSS)
    r = c.post("/app/admin/cycles", data={"name": "TEST acted", "csrf": token(c)}, headers=HTML)
    assert r.status_code == 303, r.text[-300:]
    cid = uuid.UUID(r.headers["location"].split("?")[0].rsplit("/", 1)[1])
    r = c.post(f"/app/admin/manage/{cid}/rename", data={"name": "TEST acted 2", "csrf": token(c)}, headers=HTML)
    assert r.status_code == 303
    assert w.one("SELECT actor FROM cycle_change WHERE cycle_id = %s AND action = 'rename'", cid) == BOSS
    assert w.audit("act_as_request") == [(OLHA, "як " + BOSS)] * 2
    stop(c)
    cid = launched(w)
    act(c, BOB)
    form = re.search(r'href="(/app/reviews/a/[^"#]+)', c.get("/app/", headers=HTML).text).group(1)
    assert c.post(form + "/decline", data={"csrf": token(c)}, headers=HTML).status_code == 303
    # the first form of the list is that of whichever cycle sorts first by its random name, not always `cid`
    assert w.one("SELECT count(*) FROM participant WHERE reviewer = %s AND declined", BOB) == 1
