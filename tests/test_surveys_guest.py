"""Outside reviewers (migration 0069). Pure: the default-deny walk over every route of the real app, the sign-in
mail texts and the link with the token in the fragment. Database (VEILBACK_TEST_PG_ADMIN_URL): the walk invite -> launch -> mail -> code ->
consent -> ballot -> relay on the real screens and roles, the refusals, the code limits, the threshold, retention."""
import base64
import datetime as dt
import json
import random
import re
import time
import uuid
from contextlib import contextmanager
from types import SimpleNamespace

import itsdangerous
import psycopg
import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from starlette.routing import Mount

from older_cycle import decided, older_rules
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_testkeys_walk import ADMIN, ANN, PEERS, relay_for, seed_cycle
from veilback.core import notify
from veilback.core.shamir import split_secret
from veilback.jobs import aggregate_destroy, notify_sender, retention_purge
from veilback.web import dev_fake_fill, repo_cycles, repo_guest
from veilback.web.screens import answer_form, guest
from veilback.web.settings import Settings
from veilback.web.web import create_app
from sealed import opened

SECRET = "s" * 32


# --- deny by default: every route of the real app
def settings(mode):
    return Settings(database_url="postgresql://w@h/surveys_dev", entra_client_id="c",
                    entra_tenant_id=str(uuid.uuid4()), entra_client_secret="x", session_secret=SECRET,
                    base_url="http://localhost:8000", test_mode=mode == "test", dev_test_launch=mode == "dev",
                    view_as_admins=frozenset() if mode == "real" else frozenset({ADMIN}),
                    impersonation=mode != "real", pulse_segments=mode != "real")


class NoDb:
    def __getattr__(self, name):
        raise AssertionError("a refused guest request reached the database")


@contextmanager
def no_db():
    yield NoDb()


def app_for(mode, connect=no_db):
    return create_app(settings(mode), connect=connect, msal_app=object() if mode != "test" else None,
                      master_key=MASTER)


def client_of(app, https):
    return TestClient(app, base_url="https://testserver" if https else "http://testserver", follow_redirects=False,
                      raise_server_exceptions=False)


def with_session(client, data):
    signed = itsdangerous.TimestampSigner(SECRET).sign(base64.b64encode(json.dumps(data).encode())).decode()
    client.cookies.set("surveys_session", signed)
    return client


def guest_session(**extra):
    return {"guest": {"id": str(uuid.uuid4()), "cycle": str(uuid.uuid4()), "at": int(time.time())}, "csrf": "t", **extra}


def all_api_routes(app):
    return [r for r in app.routes if isinstance(r, APIRoute)]


@pytest.mark.parametrize("mode", ["test", "dev", "real"])
def test_a_guest_session_is_refused_by_every_route_outside_app_guest(mode):
    app = app_for(mode)
    # nothing but API routes and static mounts exists, so the walk below misses nothing
    others = [r for r in app.routes if not isinstance(r, APIRoute)]
    assert all(isinstance(r, Mount) and r.path.startswith("/app/static") for r in others)
    walked = 0
    client = client_of(app, https=mode != "test")
    for route in all_api_routes(app):
        if route.path.startswith(guest.PREFIX) or route.path in guest.OPEN_TO_GUESTS:
            continue
        url = re.sub(r"\{[^}]+\}", str(uuid.uuid4()), route.path)
        for method in route.methods:
            client.cookies.clear()
            # even a session that also claims a staff identity stays refused
            with_session(client, guest_session(email=ADMIN, account="t:a"))
            answer = client.request(method, url, headers={"x-csrf-token": "t"})
            assert (answer.status_code, answer.json()) == (403, {"detail": guest.REFUSED}), (method, route.path)
            walked += 1
    assert walked > 50


def test_real_mode_has_no_guest_route():
    paths = {r.path for r in all_api_routes(app_for("real"))}
    assert not [p for p in paths if p.startswith(guest.PREFIX) or "guest-" in p]
    paths = {r.path for r in all_api_routes(app_for("test"))}
    assert {p for p in paths if p.startswith(guest.PREFIX)} == {guest.PREFIX + p for p in (
        "i", "i/code", "i/verify", "i/enter", "consent", "form", "keys", "hpke-key",
        "ballots", "done", "submitted", "logout")}


def test_mails_and_the_link():
    subject, text = notify.render_guest("guest_code", "TEST\nx", "http://h/app/", "123456")
    assert "123456" in text and "\n" not in subject and "http" not in text
    assert notify_sender.guest_link("http://h/app/", "tok") == "http://h/app/guest/i#tok"
    assert notify_sender.guest_link("http://h", "tok") == "http://h/app/guest/i#tok"
    assert not [r.path for r in all_api_routes(app_for("test")) if "token" in r.path]  # no token in any URL path
    assert guest.clean_invite(" A@B.example ", " Ann  Lee ") == ("a@b.example", "Ann Lee")
    assert guest.clean_invite("a@b", "x") is None and guest.clean_invite("a@b.example", " ") is None


# --- database
CLIENT = "client@outside.example"


def role_conn(dbname, role):  # noqa: F811
    conn = psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True,
                           row_factory=psycopg.rows.dict_row)
    conn.execute(f"SET ROLE {role}")
    return conn


@contextmanager
def held(conn):
    yield conn


def real_app(web):
    for e in (ADMIN, ANN, *PEERS):
        web.admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) "
                          "ON CONFLICT DO NOTHING", (e, e.split("@")[0], "pk-" + e))
    web.admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s) "
                      "ON CONFLICT DO NOTHING", (ADMIN, "pk-" + ADMIN))
    return app_for("test", connect=lambda: held(web.web))


class Env:
    def __init__(self, admin, web):
        self.admin, self.web = admin, web


@pytest.fixture
def env(conns, monkeypatch):  # noqa: F811
    admin, web, _ = conns
    monkeypatch.setenv("SURVEYS_TEST_MODE", "1")  # the test-only launch reads it
    monkeypatch.setattr(notify_sender.wiring, "notifier", notify_sender.wiring.notifier)
    for table in ("notify_outbox", "external_reviewer"):
        admin.execute(f"DELETE FROM {table}")
    return Env(admin, web)


def draft_with_peers(env, peers=(), name=None):
    cid = seed_cycle(env.admin, name or "TEST g " + uuid.uuid4().hex[:8])
    env.admin.execute("DELETE FROM participant WHERE cycle_id = %s AND role = 'peer'", (cid,))
    for p in peers:
        env.admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                          "VALUES (%s, %s, %s, 'peer', true)", (cid, ANN, p))
    return cid


def staff(app):
    client = client_of(app, https=False)
    with_session(client, {"email": ADMIN, "csrf": "t"})
    return client


def post(client, url, **data):
    return client.post(url, data=data, headers={"x-csrf-token": "t"})


def invite(client, cid, email=CLIENT, name="Client Person", reviewee=ANN):
    return post(client, f"/app/admin/cycles/{cid}/guest-invite", email=email, name=name, reviewee=reviewee)


def outbox(env, kind):
    return env.admin.execute("SELECT status, secret, recipient FROM notify_outbox WHERE kind = %s ORDER BY id",
                             (kind,)).fetchall()


def launch(env, client, cid):
    """The test-only launch: real role keys and answer key."""
    from veilback.web.web import launch_test_cycle
    decided(env.admin, cid)
    launch_test_cycle(env.web, cid, MASTER, bits=1024)  # safe primes: 2048 takes a minute


def send_mail(env, dbname):  # noqa: F811
    notify_sender.wiring.notifier = lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=(OSError,))  # restored by `env`
    sent = []

    class Outcome:
        status = "sent"

    def send(url, payload, **kw):
        sent.append(payload)
        return Outcome()

    cfg = {"mode": "live", "webhook_url": None, "link": "http://localhost:8000/app/", "allowlist": frozenset(),
           "secret": None, "dev_env": False, "announce_place": ""}
    with role_conn(dbname, "surveys_notify") as conn:
        notify_sender.run_pass(conn, dt.datetime.now(dt.timezone.utc), cfg, send)
    return sent


def guest_client(app):
    client = client_of(app, https=False)
    with_session(client, {"csrf": "t"})
    return client


def reset_session_csrf(client):
    """The app issued a new session (and token); read it back from the signed cookie."""
    raw = client.cookies.get("surveys_session")
    return json.loads(base64.b64decode(itsdangerous.TimestampSigner(SECRET).unsign(raw.encode())))["csrf"]


def gpost(client, url, **data):
    return client.post(url, data=data, headers={"x-csrf-token": reset_session_csrf(client)})


def only_cookie(client, response):
    """httpx keeps the hand-set and the server-set cookie under different domains; keep the server's."""
    value = response.cookies.get("surveys_session")
    if value is not None:
        client.cookies.clear()
        client.cookies.set("surveys_session", value)
    return response


@db
def test_invite_refusals(env):
    app = real_app(env)
    admin = staff(app)
    cid = draft_with_peers(env)
    where = lambda r: r.headers["location"].rsplit("p=", 1)[1]  # noqa: E731
    assert where(invite(admin, cid, email=ANN)) == "ext_directory"
    assert where(invite(admin, cid, email="other@x.test")) == "ext_domain"
    assert where(invite(admin, cid, email="other@sub.x.test")) == "ext_domain"
    assert where(invite(admin, cid, email="broken")) == "ext_bad"
    assert where(invite(admin, cid, reviewee="nobody@x.test")) == "ext_peer"
    assert env.admin.execute("SELECT count(*) FROM external_reviewer").fetchone()[0] == 0  # rolled back whole
    outsider = client_of(app, https=False)
    with_session(outsider, {"email": PEERS[0], "csrf": "t"})
    assert invite(outsider, cid).status_code == 403  # not surveys_admin
    env.admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert invite(admin, cid).status_code == 409  # draft only
    with pytest.raises(psycopg.Error, match="draft"):  # and in the database
        env.web.execute("INSERT INTO external_reviewer (cycle_id, email, display_name, invited_by, token_hash, "
                        "token_expires_at) VALUES (%s, %s, 'n', 'a', %s, now())", (cid, CLIENT, b"t" * 32))


@db
def test_invite_revoke_and_what_the_web_role_may_not_do(env):
    app = real_app(env)
    admin = staff(app)
    cid = draft_with_peers(env, PEERS[:2])
    env.admin.execute("UPDATE cycle SET reviewer_mode = 'manager' WHERE id = %s", (cid,))
    shown = invite(admin, cid)
    assert shown.status_code == 200 and "/app/guest/i#" in shown.text
    row = env.admin.execute("SELECT role, approved, nominated_by FROM participant WHERE cycle_id = %s AND reviewer = %s",
                            (cid, CLIENT)).fetchone()
    assert row == ("peer", True, ADMIN)  # approved in every reviewer mode
    assert invite(admin, cid).headers["location"].endswith("p=ext_already")
    setup = admin.get(f"/app/admin/cycles/{cid}").text
    assert "Запросити людину з-поза компанії" in setup and "Відкликати запрошення" in setup and CLIENT in setup
    (_, token, _), = outbox(env, "guest_invite")
    assert token and token not in shown.text  # the mailed link is not the one the admin sees
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        env.web.execute("SELECT secret FROM notify_outbox")
    with pytest.raises(psycopg.Error, match="invited outside reviewers only"):
        env.web.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, secret) "
                        "VALUES ('guest_code', %s, 'x@y.example', 's', '1')", (cid,))
    drafted = send_mail(env, env.admin.info.dbname)  # a draft: the invitation waits for the launch; 0204 asks the
    assert {m["kind"] for m in drafted} <= {"choose_peers"}  # reviewed people for their lists, never the guest
    assert CLIENT not in {m["recipient_email"] for m in drafted}
    with pytest.raises(psycopg.Error, match="outside reviewers cannot be launched as real"):
        env.admin.execute("UPDATE cycle SET status = 'launched', real_run = true WHERE id = %s", (cid,))
    gid = env.admin.execute("SELECT id FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    assert post(admin, f"/app/admin/cycles/{cid}/guest-revoke", guest_id=str(gid)).status_code == 303
    assert not outbox(env, "guest_invite")
    assert not env.admin.execute("SELECT 1 FROM participant WHERE cycle_id = %s AND reviewer = %s",
                                 (cid, CLIENT)).fetchone()
    assert invite(admin, cid).status_code == 200  # a withdrawn invitation can be made again


@db
def test_walk_link_code_consent_ballot_relay_and_threshold(env, dbname, monkeypatch):  # noqa: F811
    app = real_app(env)
    admin = staff(app)
    cid = draft_with_peers(env, PEERS[:2])  # two staff peers: the client makes the group visible
    other = draft_with_peers(env)
    assert invite(admin, cid).status_code == 200
    launch(env, admin, cid)

    mails = send_mail(env, dbname)
    mine = [m for m in mails if m["recipient_email"] == CLIENT]
    assert [m["kind"] for m in mine] == ["guest_invite"]  # none of the staff mails
    link = mine[0]["link"].removeprefix("http://localhost:8000")
    assert link in mine[0]["text"] and outbox(env, "guest_invite")[0][:2] == ("sent", None)

    path, token = link.split("#")
    assert path == "/app/guest/i"
    client = guest_client(app)
    before = env.admin.execute("SELECT code_total, pass_hash, consent_at FROM external_reviewer").fetchone()
    opening = client.get(path)
    assert "/app/static/js/guest_link.js" in opening.text and "<noscript>" in opening.text
    assert gpost(client, path, token=token).status_code == 200  # opening changes nothing
    assert env.admin.execute("SELECT code_total, pass_hash, consent_at FROM external_reviewer").fetchone() == before
    assert not outbox(env, "guest_code")

    first = only_cookie(client, gpost(client, path + "/code", token=token))
    assert first.status_code == 200
    again = only_cookie(client, gpost(client, path + "/code", token=token))  # within a minute: no second code
    assert again.status_code == 200 and len(outbox(env, "guest_code")) == 1
    code = outbox(env, "guest_code")[0][1]
    assert code not in first.text and code not in again.text
    assert [m["text"].count(code) for m in send_mail(env, dbname) if m["kind"] == "guest_code"] == [1]

    wrong = "000000" if code != "000000" else "111111"
    assert gpost(client, path + "/verify", token=token, code=wrong).status_code == 400
    # the right link and the right code, read from a mail log: another browser gets nothing, asked or not
    thief = guest_client(app)
    assert gpost(thief, path + "/verify", token=token, code=code).status_code == 400
    only_cookie(thief, gpost(thief, path + "/code", token=token))  # its own browser value, within the minute: no code
    assert gpost(thief, path + "/verify", token=token, code=code).status_code == 400
    opened = only_cookie(client, gpost(client, path + "/verify", token=token, code=code))
    assert opened.headers["location"] == "/app/guest/consent"
    assert gpost(guest_client(app), path + "/verify", token=token, code=code).status_code == 400  # spent

    # signed in: every staff route is closed, the own ones need consent
    for url in ("/app/", "/app/reviews", "/app/trust", "/app/nominate", f"/app/cycles/{cid}/keys",
                f"/app/admin/cycles/{cid}"):
        assert client.get(url).status_code == 403, url
    assert client.get("/app/guest/keys").status_code == 403
    assert client.get("/app/guest/form").headers["location"] == "/app/guest/consent"
    ballot = {"reviewee": ANN, "role": "peer", "blinded": "AAAA"}
    head = {"x-csrf-token": reset_session_csrf(client)}
    assert client.post("/app/guest/ballots", json=ballot, headers=head).status_code == 403
    with pytest.raises(psycopg.Error, match="after consent"):  # and in the database
        env.web.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role) VALUES (%s, %s, %s, 'peer')",
                        (cid, CLIENT, ANN))
    assert gpost(client, "/app/guest/consent").status_code == 400
    to_form = only_cookie(client, gpost(client, "/app/guest/consent", agree="1"))
    assert to_form.headers["location"].startswith("/app/guest/form#k=")

    form = client.get("/app/guest/form")
    assert form.status_code == 200 and 'data-issue-url="/app/guest/ballots"' in form.text
    assert "/app/trust" not in form.text and "/app/reviews" not in form.text
    assert "'sha256-" in form.headers["content-security-policy"]
    assert [k["role"] for k in client.get("/app/guest/keys").json()["keys"]] == ["manager", "peer", "report", "self"]
    assert client.get("/app/guest/hpke-key").status_code == 200
    with monkeypatch.context() as late:  # past the deadline: locked, but the row stays open, so no permit is cleaned away
        late.setattr(answer_form, "past_deadline", lambda review: True)
        html = client.get("/app/guest/form").text
    assert 'data-closed="1"' in html and f"data-open='[\"{cid}:peer:{ANN}\"]'" in html

    # one ballot, own assignment only, and the relay stores the same row as for staff
    store, batcher, pool = relay_for(dbname, monkeypatch)
    try:
        def over_http(conn, master, cycle_id, reviewer, reviewee, role, blinded_b64, repo=None):
            head = {"x-csrf-token": reset_session_csrf(client)}
            body = {"reviewee": reviewee, "role": role, "blinded": blinded_b64}
            assert client.post("/app/guest/ballots", json={**body, "role": "self"}, headers=head).status_code == 403
            answer = client.post("/app/guest/ballots", json=body, headers=head)
            assert answer.status_code == 200, answer.text
            return answer.text

        relay, posted = TestClient(store), []

        def post_to_relay(body):
            posted.append(body)
            return relay.post("/b/submit", content=body, headers={"content-type": "application/json"}).json()["status"]

        # the same client-side crypto as the browser; only the issuance goes through the guest route
        monkeypatch.setattr(dev_fake_fill, "issuance", SimpleNamespace(issue_ballot=over_http))
        ctx = dev_fake_fill.load_context(env.web, cid)
        assignment = {"reviewer": CLIENT, "reviewee": ANN, "role": "peer"}
        status = dev_fake_fill.fill_one(env.web, ctx, MASTER, cid, assignment, 0.0, random.Random(1), post_to_relay)
        assert status == "stored"
        assert len(posted) == 1
    finally:
        pool.close()
    done = gpost(client, "/app/guest/done", reviewee=ANN, role="peer")
    assert done.headers["location"] == "/app/guest/submitted"
    assert gpost(client, "/app/guest/done", reviewee=PEERS[0], role="peer").status_code == 403
    assert env.admin.execute("SELECT done FROM participant WHERE cycle_id = %s AND reviewer = %s",
                             (cid, CLIENT)).fetchone()[0]

    # withdrawn: the open session stops at once; the other cycle never knew this address
    gid = env.admin.execute("SELECT id FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    assert post(admin, f"/app/admin/cycles/{cid}/guest-revoke", guest_id=str(gid)).status_code == 303
    assert client.get("/app/guest/form").status_code == 403
    assert "Надіслати код" in gpost(guest_client(app), path, token=token).text
    assert not repo_guest.session_row(env.web, gid, other)


@db
def test_the_test_link_works_once_and_code_limits(env):
    app = real_app(env)
    admin = staff(app)
    cid = draft_with_peers(env)
    shown = invite(admin, cid).text
    pass_token = re.search(r"/app/guest/i#([A-Za-z0-9_-]+)", shown).group(1)
    client = guest_client(app)
    assert gpost(client, "/app/guest/i/enter", token=pass_token).status_code == 400  # not launched yet, and not spent
    env.admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert "Увійти" in gpost(client, "/app/guest/i", token=pass_token).text
    assert gpost(client, "/app/guest/i/enter", token=pass_token).headers["location"] == "/app/guest/consent"
    assert gpost(guest_client(app), "/app/guest/i/enter", token=pass_token).status_code == 400

    gid = env.admin.execute("SELECT id FROM external_reviewer").fetchone()[0]
    who = {"id": gid, "cycle_id": cid}
    assert repo_guest.new_code(env.web, who, b"h" * 32, "1", "a")
    for _ in range(repo_guest.CODE_TRIES):
        assert not repo_guest.try_code(env.web, gid, b"x" * 32)
    assert not repo_guest.try_code(env.web, gid, b"h" * 32)  # locked
    later = lambda: env.admin.execute("UPDATE external_reviewer SET code_sent_at = now() - interval '2 minutes'")  # noqa: E731
    for n in range(repo_guest.CODES_PER_HOUR - 1):
        later()
        assert repo_guest.new_code(env.web, who, b"h" * 32, "1", f"s{n}")
    later()
    assert not repo_guest.new_code(env.web, who, b"h" * 32, "1", "over")  # per hour
    env.admin.execute("UPDATE external_reviewer SET code_expires_at = now() - interval '1 second'")
    assert not repo_guest.try_code(env.web, gid, b"h" * 32)  # expired


@db
def test_retention_takes_the_guest_of_a_cycle_that_was_never_aggregated(env, dbname):  # noqa: F811
    app = real_app(env)
    cid = draft_with_peers(env, PEERS[:1])
    assert invite(staff(app), cid).status_code == 200
    with role_conn(dbname, "surveys_retention") as conn:
        conn.row_factory = psycopg.rows.tuple_row
        now = dt.datetime.now(dt.timezone.utc)
        with conn.transaction():
            retention_purge.purge_class(conn, "participation", 30, mode="scheduled", now=now)
        assert env.admin.execute("SELECT count(*) FROM external_reviewer").fetchone()[0] == 1
        with conn.transaction():
            retention_purge.purge_class(conn, "participation", 30, mode="scheduled", now=now + dt.timedelta(days=31))
    assert env.admin.execute("SELECT count(*) FROM external_reviewer").fetchone()[0] == 0
    assert not outbox(env, "guest_invite")
    left = [r[0] for r in env.admin.execute("SELECT reviewer FROM participant WHERE cycle_id = %s AND role = 'peer'",
                                            (cid,)).fetchall()]
    assert left == [PEERS[0]]  # staff rows of an unaggregated cycle stay


@db
@pytest.mark.parametrize("guests,staff_peers,shown", [(2, 1, False), (2, 2, False), (2, 3, True)])
def test_each_guest_raises_the_peer_threshold(env, dbname, monkeypatch, guests, staff_peers, shown):  # noqa: F811
    """F4, through the real relay and the real aggregation: with 2 guests the peer group shows from 5 answers, so at
    least 3 are from employees; a guest's stored row looks like a staff one. The count survives the guest rows."""
    app = real_app(env)
    staff_rows = (*PEERS, "extra@x.test")[:staff_peers]
    env.admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('extra@x.test', 'extra', "
                      "'pk-extra') ON CONFLICT DO NOTHING")
    cid = draft_with_peers(env, staff_rows)
    outsiders = [f"g{i}@outside.example" for i in range(guests)]
    admin = staff(app)
    for email in outsiders:
        assert invite(admin, cid, email=email).status_code == 200
    setup = admin.get(f"/app/admin/cycles/{cid}/people").text
    assert f"потрібно щонайменше {3 + guests}" in setup or f"відповість щонайменше {3 + guests}" in setup
    env.admin.execute("UPDATE cycle_question SET text = 'Q' WHERE cycle_id = %s", (cid,))
    from veilback.web.web import launch_test_cycle
    decided(env.admin, cid)
    priv = launch_test_cycle(env.web, cid, MASTER, bits=1024)
    env.web.execute("UPDATE external_reviewer SET consent_at = now()")
    env.web.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))  # the real launch step does this
    store, batcher, pool = relay_for(dbname, monkeypatch)
    try:
        relay, rng = TestClient(store), random.Random(3)
        ctx = dev_fake_fill.load_context(env.web, cid)
        for reviewer, role in [(ANN, "self"), *[(p, "peer") for p in (*staff_rows, *outsiders)]]:
            assert dev_fake_fill.fill_one(
                env.web, ctx, MASTER, cid, {"reviewer": reviewer, "reviewee": ANN, "role": role}, 0.0, rng,
                lambda body: relay.post("/b/submit", content=body).json()["status"]) == "stored"
        assert repo_cycles.close_cycle(env.web, cid)
        batcher.flush_cycle(str(cid))
    finally:
        pool.close()
    lengths = env.admin.execute("SELECT DISTINCT length(ciphertext), length(target_commit) FROM submission "
                                "WHERE cycle_id = %s", (cid,)).fetchall()
    assert len(lengths) == 1
    env.admin.execute("DELETE FROM external_reviewer WHERE cycle_id = %s", (cid,))  # what the retention purge does
    with role_conn(dbname, "surveys_aggregate") as agg:
        agg.row_factory = psycopg.rows.tuple_row
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            agg.execute("SELECT * FROM external_reviewer")
        aggregate_destroy.reshuffle(agg, str(cid))
        aggregate_destroy.run(agg, str(cid), split_secret(bytes.fromhex(priv))[:2], k=3)
    payload = opened(env.admin, cid, ANN, env.admin.execute(
        "SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()[0])
    cell = payload["questions"][0]["groups"]["peer"]
    assert (cell["shown"], cell.get("n")) == ((True, guests + staff_peers) if shown else (False, None)), cell


def times(env):
    return env.admin.execute("SELECT code_sent_at, code_expires_at, code_window_at, code_window_count, code_total "
                             "FROM external_reviewer").fetchone()


@db
def test_no_code_or_consent_time_stays_next_to_the_guests_address(env):  # migration 0079
    admin = staff(real_app(env))
    cid = draft_with_peers(env)
    assert invite(admin, cid).status_code == 200
    env.admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    gid = env.admin.execute("SELECT id FROM external_reviewer").fetchone()[0]
    who = {"id": gid, "cycle_id": cid}

    for n in range(repo_guest.CODES_PER_HOUR):  # five sign-ins in a row: the hourly limit survives each one
        assert repo_guest.new_code(env.web, who, b"h" * 32, "1", f"u{n}")
        assert repo_guest.try_code(env.web, gid, b"h" * 32)
        sent, expires, window, count, total = times(env)
        assert (sent, expires, count, total) == (None, None, n + 1, n + 1)
        assert (window.minute, window.second, window.microsecond) == (0, 0, 0)
        assert window > dt.datetime.now(dt.timezone.utc)
        assert not outbox(env, "guest_code")
    assert not repo_guest.new_code(env.web, who, b"h" * 32, "1", "over")

    repo_guest.consent(env.web, gid)
    assert type(env.admin.execute("SELECT consent_at FROM external_reviewer").fetchone()[0]) is dt.date

    env.admin.execute("UPDATE external_reviewer SET code_window_at = NULL")
    assert repo_guest.new_code(env.web, who, b"h" * 32, "1", "unused")
    assert None not in times(env)[:3] and outbox(env, "guest_code")
    env.web.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert times(env)[:4] == (None, None, None, 0)
    assert not outbox(env, "guest_code")


@db
def test_the_consent_page_says_what_is_not_private_and_the_form_when_it_closes(env):
    app = real_app(env)
    admin = staff(app)
    cid = draft_with_peers(env)
    token = re.search(r"/app/guest/i#([A-Za-z0-9_-]+)", invite(admin, cid).text).group(1)
    env.admin.execute("UPDATE cycle SET closes_at = now() + interval '3 days', intro = 'Вступ для гостя.' "
                      "WHERE id = %s", (cid,))
    with older_rules(env.admin):  # such a test cycle closes by itself
        launch(env, admin, cid)
    client = guest_client(app)
    only_cookie(client, gpost(client, "/app/guest/i/enter", token=token))
    page = client.get("/app/guest/consent").text
    assert 'id="guest-admin-link"' in page and "НЕ анонімні" not in page
    env.admin.execute("ALTER TABLE cycle DISABLE TRIGGER USER")  # the flag is locked after launch
    env.admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    env.admin.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    for page in (client.get("/app/guest/consent").text, gpost(client, "/app/guest/consent").text):
        assert "НЕ анонімні" in page and "жодної гарантії анонімності" in page
    only_cookie(client, gpost(client, "/app/guest/consent", agree="1"))
    form = client.get("/app/guest/form").text
    assert "Після цього надіслати відповідь буде неможливо" in form
    assert 'id="af-intro">Вступ для гостя.</div>' in form
    assert 'id="guest-out"' in form and 'action="/app/guest/logout"' in form  # 7.2


@db
def test_the_sent_launch_letter_names_the_deadline(env, dbname):  # noqa: F811  (7.4)
    admin = staff(real_app(env))
    cid = draft_with_peers(env, name="TEST letter deadline")
    env.admin.execute("UPDATE cycle SET closes_at = '2030-03-01 15:00+00' WHERE id = %s", (cid,))
    with older_rules(env.admin):  # under the new rules a person with no peer list has no form to be told about yet
        launch(env, admin, cid)
    sent = []
    while batch := send_mail(env, dbname):  # other tests of this module left cycles whose letters go first
        sent += batch
    letters = [m for m in sent if m["kind"] == notify.LAUNCHED and "TEST letter deadline" in m["subject"]]
    assert letters and all("Дедлайн: 01.03.2030 17:00" in m["text"] for m in letters)
