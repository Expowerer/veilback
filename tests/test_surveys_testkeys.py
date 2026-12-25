"""Test keys (migration 0057, veilback/web/testkeys.py): admission, derivation, the two guards, and launch + unlock of a
flagged cycle through the real screens, the real database and the real unlock worker. The database tests need a scratch
Postgres: set VEILBACK_TEST_PG_ADMIN_URL to a superuser DSN (one fresh database per module); without it they are skipped."""
import base64
import contextlib
import hashlib
import logging
import os
import subprocess
import sys
import uuid

import psycopg
import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

import an_admin
from older_cycle import any_creator
from older_cycle import decided
from veilback.core import protocol
from veilback.jobs import apply_migrations, unlock_worker
from veilback.web import holders, repo_cycles, repo_unlock, testkeys
from veilback.web.screens import launch as launch_screen, unlock as unlock_screen
from veilback.web.settings import load_settings

ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
MASTER = base64.urlsafe_b64encode(b"k" * 32).decode()  # a Fernet-shaped master key, as the real one is


# --- admission and derivation: pure
def cyc(name="TEST x"):
    return {"id": uuid.uuid4(), "name": name, "status": "draft"}


def test_admission_needs_the_setting_a_test_run_mode_and_a_test_cycle():
    testkeys.require_admission(cyc(), True, False, True)  # test mode, TEST name, setting on
    testkeys.require_admission(cyc("any name"), False, True, True)  # dev host: every cycle is test data
    for args in ((cyc(), True, False, False),  # setting off
                 (cyc(), False, False, True),  # real run mode, even with the setting on
                 (cyc("Q3 360"), True, False, True)):  # not a TEST cycle
        with pytest.raises(holders.Refused):
            testkeys.require_admission(*args)


def test_the_setting_refuses_to_start_in_real_mode():
    base = {"SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys", "SURVEYS_SESSION_SECRET": "s" * 32,
            "SURVEYS_BASE_URL": "https://x", "SURVEYS_ENTRA_TENANT_ID": str(uuid.uuid4()), "SURVEYS_ENTRA_CLIENT_ID": "c",
            "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_TEST_KEYS": "1"}
    with pytest.raises(RuntimeError, match="real run mode"):
        load_settings(base)
    dev = {**base, "SURVEYS_RUN_MODE": "dev", "SURVEYS_WEB_DATABASE_URL": "postgresql://w@h/surveys_dev"}
    assert load_settings(dev).test_keys and not load_settings({**dev, "SURVEYS_TEST_KEYS": ""}).test_keys


def test_derived_seat_keys_are_stable_across_processes_and_differ_per_cycle_seat_and_master():
    cid = uuid.uuid4()
    here = [r["fingerprint"] for r in testkeys.seat_rows(MASTER, cid)]
    code = ("import sys; from veilback.web import testkeys; "
            "print(' '.join(r['fingerprint'] for r in testkeys.seat_rows(sys.argv[1], sys.argv[2])))")
    out = subprocess.run([sys.executable, "-c", code, MASTER, str(cid)], capture_output=True, text=True, check=True,
                         env={**os.environ, "PYTHONPATH": "src"}).stdout.split()
    assert out == here
    assert len(set(here)) == 3  # per seat
    assert not set(here) & {r["fingerprint"] for r in testkeys.seat_rows(MASTER, uuid.uuid4())}  # per cycle
    assert not set(here) & {r["fingerprint"] for r in testkeys.seat_rows("another-master", cid)}  # per master key
    assert all(r["email"].endswith(".invalid") for r in testkeys.seat_rows(MASTER, cid))  # never a directory person


# --- database
@pytest.fixture(scope="module")
def dbname():
    name = "tk_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def conns(dbname):
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    with psycopg.connect(dsn, autocommit=True) as admin:
        for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
            with admin.transaction():
                admin.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                admin.execute(f.read_text(encoding="utf-8"))
        any_creator(admin)
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as web, psycopg.connect(dsn, autocommit=True) as agg:
            web.execute("SET ROLE surveys_web")
            agg.execute("SET ROLE surveys_aggregate")
            yield admin, web, agg


def draft(admin, name="TEST k2"):
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, %s)", (cid, name))
    if admin.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'cycle' "
                     "AND column_name = 'forms_together'").fetchone():  # not on the old schema of an upgrade test
        admin.execute("UPDATE cycle SET closes_at = now() + interval '30 days', forms_together = false WHERE id = %s",
                      (cid,))  # 0.1.20: a 360 launch needs a deadline; these walks have no list to approve
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    return cid


def close(admin, cid):
    for s in ("launched", "closed"):
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s AND status <> %s", (s, cid, s))
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))


def audits(admin, cid):
    return [r[0] for r in admin.execute("SELECT action FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall()]


@db
def test_the_flag_can_change_only_while_draft(conns):
    admin, _, _ = conns
    cid = draft(admin)
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle SET test_keys = false WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    with pytest.raises(psycopg.Error, match="test-keys flag"):
        admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))


def seats(admin, cid, emails, known=()):
    """Normal-cycle holders (public keys only); `known` addresses are put into the directory."""
    for e in known:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (e, e, "pk-" + e))
    for i, e in enumerate(emails, 1):
        pub = bytes([i]) * 32
        admin.execute("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) VALUES (%s, %s, %s, %s, %s)",
                      (cid, i, e, pub, hashlib.sha256(pub).hexdigest()))


def open_window(admin, cid):
    close(admin, cid)
    wid = admin.execute("INSERT INTO unlock_window (cycle_id, opened_by) VALUES (%s, 'adm') RETURNING id", (cid,)).fetchone()[0]
    pub = b"\x07" * 32
    admin.execute("UPDATE unlock_window SET worker_public_key = %s, worker_fingerprint = %s WHERE id = %s",
                  (pub, hashlib.sha256(pub).hexdigest(), wid))
    return wid


@db
def test_a_normal_cycle_still_rejects_a_share_from_a_non_holder_or_a_system_seat(conns):
    admin, web, _ = conns
    cid = draft(admin)
    me = f"real-{cid.hex[:6]}@x.test"
    seats(admin, cid, [me, f"b-{cid.hex[:6]}@x.test", testkeys.seat_email(3)], known=[me])
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    wid = open_window(admin, cid)
    ins = "INSERT INTO unlock_share (window_id, idx, holder_email, ciphertext) VALUES (%s, %s, %s, %s)"
    ct = b"\x01" * 60
    with pytest.raises(psycopg.Error, match="no open window"):
        web.execute(ins, (wid, 1, "stranger@x.test", ct))  # not a holder
    with pytest.raises(psycopg.Error, match="no open window"):
        web.execute(ins, (wid, 3, testkeys.seat_email(3), ct))  # a system seat on a cycle without the flag
    web.execute(ins, (wid, 1, me, ct))  # the real, in-directory holder still passes


@db
def test_a_normal_cycle_is_still_abandoned_when_holders_leave_the_directory_and_a_flagged_one_is_not(conns):
    admin, _, agg = conns
    normal = draft(admin)
    seats(admin, normal, [f"a-{normal.hex[:6]}@x.test", f"b-{normal.hex[:6]}@x.test", f"c-{normal.hex[:6]}@x.test"],
          known=[f"a-{normal.hex[:6]}@x.test"])
    flagged = draft(admin)
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (flagged,))
    seats(admin, flagged, [testkeys.seat_email(i) for i in (1, 2, 3)])
    close(admin, normal)
    close(admin, flagged)
    listed = {r[0]: r[1] for r in agg.execute("SELECT cycle_id, reason FROM unopenable_cycles()").fetchall()}
    assert listed.get(normal) == "holders_left"
    assert flagged not in listed


# --- the screens, the real database and the real worker
def make_app(web, test_mode=True, dev=False, enabled=True):
    class Repo:
        def get_scopes(self, conn, email):
            return {"surveys_admin"}

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    get_conn = lambda: web  # noqa: E731
    def me(request: Request):
        return "admin@x.test"
    launch_screen.register(app, Repo(), get_conn, me, test_mode, MASTER, bits=1024, dev_launch=dev, test_keys=enabled,
                           connect=lambda: contextlib.nullcontext(web))
    unlock_screen.register(app, Repo(), get_conn, me, test_mode, dev_launch=dev, test_keys=enabled, master_key=MASTER)
    return TestClient(app, follow_redirects=False)


def private_traces(cid):
    """Everything key-like that must never appear: each seat's private key as hex and base64, and share text."""
    out = ["fps1:"]
    for i in (1, 2, 3):
        raw = testkeys._seat_private(MASTER, cid, i)
        out += [raw.hex(), base64.b64encode(raw).decode(), base64.urlsafe_b64encode(raw).decode()]
    return out


@db
def test_launch_and_unlock_of_a_flagged_cycle_end_to_end_through_the_real_worker(conns, caplog):
    admin, web, agg = conns
    caplog.set_level(logging.DEBUG)
    cid = draft(admin)
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                  "VALUES (%s, 'a@x.test', 'a@x.test', 'self', true)", (cid,))  # nobody = no launch
    an_admin.make(admin, "admin@x.test")
    client = make_app(web)
    page = client.get(f"/app/admin/cycles/{cid}/launch")
    assert page.status_code == 200 and "жодної гарантії анонімності" in page.text
    texts = [page.text]
    decided(admin, cid)
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"})
    assert r.status_code == 303
    assert admin.execute("SELECT test_keys, status FROM cycle WHERE id = %s", (cid,)).fetchone() == (True, "launched")
    assert admin.execute("SELECT count(*) FROM holder_key").fetchone()[0] == 0  # nobody registered a key
    rows = admin.execute("SELECT email, person_key FROM cycle_holder WHERE cycle_id = %s ORDER BY idx", (cid,)).fetchall()
    assert rows == [(testkeys.seat_email(i), None) for i in (1, 2, 3)]
    texts.append(client.get(f"/app/admin/cycles/{cid}/launch").text)
    assert "жодної гарантії анонімності" in texts[-1]
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}).status_code == 303  # double click: already launched

    close(admin, cid)
    repo_unlock.open_window(web, cid, "admin@x.test")
    wid = str(web.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()["id"])
    texts.append(client.get("/app/unlock").text)
    assert "жодної гарантії анонімності" in texts[-1]
    assert f"/app/unlock/{cid}/test-keys" in texts[-1]  # the one button does not wait for the worker: the press does
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert unlock_worker.poll_once(agg, wid, priv) == "waiting"  # nothing confirmed yet
    texts.append(client.get("/app/unlock").text)
    assert f"/app/unlock/{cid}/test-keys" in texts[-1]
    assert client.post(f"/app/unlock/{cid}/test-keys").status_code == 303
    assert unlock_worker.poll_once(agg, wid, priv) == "done"  # the unchanged worker rebuilds the key and runs the J job
    win = admin.execute("SELECT status, result_message FROM unlock_window WHERE id = %s", (wid,)).fetchone()
    assert win == ("done", unlock_worker.OK_MESSAGE)
    assert admin.execute("SELECT count(*) FROM wrapped_share WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0  # destroyed by the run
    assert audits(admin, cid).count("launch_test_keys") == 1 and audits(admin, cid).count("unlock_test_keys") == 1

    details = " ".join(str(x) for x in admin.execute("SELECT detail, holder, actor FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall())
    haystack = " ".join(texts) + caplog.text + details
    for trace in private_traces(cid):
        assert trace not in haystack


@db
@pytest.mark.parametrize("mode", ["real", "setting_off", "not_test_name"])
def test_launch_and_unlock_are_refused_without_all_three_admissions(conns, monkeypatch, mode):
    admin, web, agg = conns
    monkeypatch.setattr(testkeys, "launch", lambda *a, **k: pytest.fail("launched"))
    monkeypatch.setattr(testkeys, "unlock", lambda *a, **k: pytest.fail("unlocked"))
    cid = draft(admin, "Q3 360" if mode == "not_test_name" else "TEST k2")
    an_admin.make(admin, "admin@x.test")
    client = make_app(web, test_mode=mode != "real", enabled=mode != "setting_off")
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"})
    assert r.status_code in (409, 400) and admin.execute("SELECT status, test_keys FROM cycle WHERE id = %s", (cid,)).fetchone() == ("draft", False)
    # the unlock action refuses too, on a closed cycle that really is flagged
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    close(admin, cid)
    assert client.post(f"/app/unlock/{cid}/test-keys").status_code in (409, 400)


@db
def test_the_unlock_action_refuses_a_cycle_without_the_flag(conns):
    admin, web, agg = conns
    cid = draft(admin)
    seats(admin, cid, [f"{i}-{cid.hex[:6]}@x.test" for i in "abc"])
    wid = open_window(admin, cid)
    with pytest.raises(holders.Refused):
        testkeys.unlock(web, cid, "admin@x.test", MASTER)
    assert admin.execute("SELECT count(*) FROM unlock_share WHERE window_id = %s", (wid,)).fetchone()[0] == 0
