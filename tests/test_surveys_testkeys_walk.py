"""Test keys, the whole walk (Product Owner 2026-12-22: nothing may ask for three key holders when the option is on). One
TEST cycle goes setup -> launch with system keys -> real encrypted answers through the relay -> close -> reshuffle -> unlock
window -> worker -> «Відкрити тестовими ключами» -> aggregated, on the real screens and the real database; a pulse wave goes
launch -> close -> unlock (its respondent path is another lane's). The second walk: with the setting OFF every step still
demands holders. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import contextlib
import random
from types import SimpleNamespace
from datetime import datetime, timezone

import psycopg
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

import an_admin
from older_cycle import decided
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (module fixtures)
from veilback.jobs import aggregate_destroy, notify_sender, unlock_worker
from veilback.web import dev_fake_fill, relay, repo_cycles, repo_pulse, report_seal, testkeys
from veilback.web.relay_batch import ConnPool
from veilback.web.screens import (answer_form, cycle_setup, launch as launch_screen, pulse, pulse_admin, receipt, trust,
                                  unlock as unlock_screen)
from veilback.web.screens.shell import templates

ADMIN, HR = "admin@x.test", "hr@x.test"
ANN, PEERS = "ann@x.test", ["p1@x.test", "p2@x.test", "p3@x.test"]
PICKER = 'name="holder1"'  # the holder picker's first select


def make_app(web, enabled):
    class Repo:
        def get_scopes(self, conn, email):
            return {ADMIN: {"surveys_admin", "surveys_pulse"}, HR: {"surveys_hr"}}.get(email, set())

    def me(request: Request, conn=None):  # pulse_admin calls it as (request, conn)
        if not request.headers.get("x-user"):
            raise HTTPException(status_code=401)
        return request.headers["x-user"]

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    get_conn = lambda: web  # noqa: E731
    cycle_setup.register(app, Repo(), repo_cycles, get_conn, me, True)
    launch_screen.register(app, Repo(), get_conn, me, True, MASTER, bits=1024, test_keys=enabled, connect=lambda: contextlib.nullcontext(web))  # web.py wiring line 1
    unlock_screen.register(app, Repo(), get_conn, me, True, test_keys=enabled, master_key=MASTER)  # web.py wiring line 2
    pulse.register(app, Repo(), get_conn, me, True, master_key=MASTER)
    pulse_admin.register(app, Repo(), get_conn, me, True, MASTER, bits=1024, connect=lambda: contextlib.nullcontext(web))  # reads the setting the launch screen recorded
    answer_form.register(app, get_conn, me, templates, True, "form-secret")
    receipt.register(app, get_conn, me, True)
    trust.register(app, get_conn, me)
    return TestClient(app, follow_redirects=False)


def as_(who):
    return {"x-user": who}


def seed_cycle(admin, name):
    """A draft with one question and four approved assignments (self + 3 peers of Ann): what setup produces."""
    for e in [ANN, *PEERS, ADMIN, HR]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (e, e.split("@")[0], "pk-" + e))
    an_admin.make(admin, ADMIN)
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT email, 'surveys_pulse', person_key "
                  "FROM directory_grant WHERE email = %s AND scope = 'surveys_admin' ON CONFLICT DO NOTHING", (ADMIN,))
    cid = admin.execute("INSERT INTO cycle (name, closes_at) VALUES (%s, now() + interval '30 days') RETURNING id",
                        (name,)).fetchone()[0]  # 0.1.20: a 360 cycle is not launched without a deadline
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    for reviewer, role in [(ANN, "self"), *[(p, "peer") for p in PEERS]]:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, ANN, reviewer, role))
    return cid


def relay_for(dbname, monkeypatch):  # noqa: F811
    """The real relay app on the real tables, as surveys_submit (the batcher writes when the cycle is flushed at close)."""
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    pool = ConnPool(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_submit"))
    batcher = relay._pg_batcher(pool)
    return relay.create_app(relay.PgStore(pool), batcher, tick=3600), batcher, pool


@db
def test_with_the_setting_on_nothing_asks_for_holders_from_setup_to_results(conns, dbname, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    client = make_app(web, enabled=True)
    cid = seed_cycle(admin, "TEST walk")
    pages = {"setup": client.get(f"/app/admin/cycles/{cid}", headers=as_(ADMIN)).text}
    assert PICKER not in pages["setup"]
    draft_page = client.get(f"/app/admin/cycles/{cid}/launch", headers=as_(ADMIN)).text
    assert draft_page.index('id="test-keys-card"') < draft_page.index('<details class="card" id="real-holders">') < draft_page.index(PICKER)
    assert testkeys.NO_ANONYMITY in draft_page

    decided(admin, cid)
    assert client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    pages["launched"] = client.get(f"/app/admin/cycles/{cid}/launch", headers=as_(ADMIN)).text
    pages["setup_after"] = client.get(f"/app/admin/cycles/{cid}", headers=as_(ADMIN)).text
    assert testkeys.NO_ANONYMITY in pages["launched"] and testkeys.SYSTEM_HOLDER in pages["launched"]
    assert testkeys.NO_ANONYMITY in pages["setup_after"]

    # the launch notifications go to participants only (the real queue job, as surveys_notify)
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row) as nc:
        nc.execute("SET ROLE surveys_notify")
        notify_sender.queue_events(nc, datetime.now(timezone.utc))

    # three peers and Ann answer through the real participant path: blind issuance, HPKE answer, the relay over HTTP
    rng = random.Random(7)
    app, batcher, pool = relay_for(dbname, monkeypatch)
    with TestClient(app) as rc:
        ctx = dev_fake_fill.load_context(web, cid)
        for reviewer, role in [(ANN, "self"), *[(p, "peer") for p in PEERS]]:
            handle = answer_form.form_href(cid, role, ANN).rsplit("/", 1)[1]
            pages["form_" + reviewer] = client.get(f"/app/reviews/a/{handle}", headers=as_(reviewer)).text
            status = dev_fake_fill.fill_one(web, ctx, MASTER, cid, {"reviewer": reviewer, "reviewee": ANN, "role": role},
                                            0.0, rng, post=lambda body: rc.post("/b/submit", content=body).json()["status"])
            assert status == "stored"
        rcpt = client.get(f"/app/cycles/{cid}/receipts", headers=as_(PEERS[0])).json()
        assert client.post(f"/app/admin/cycles/{cid}/close", headers=as_(ADMIN)).status_code == 303
        batcher.flush_cycle(str(cid))  # what the relay tick does for a closed cycle (G3, G7)
    pool.close()
    assert all(testkeys.NO_ANONYMITY in pages["form_" + r] for r in [ANN, *PEERS])
    assert rcpt["no_anonymity"] == testkeys.NO_ANONYMITY
    assert admin.execute("SELECT count(*) FROM submission WHERE cycle_id = %s", (cid,)).fetchone()[0] == 4

    assert aggregate_destroy.reshuffle(agg, str(cid)) == 4
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    pages["unlock"] = client.get("/app/unlock", headers=as_(ADMIN)).text
    assert testkeys.NO_ANONYMITY in pages["unlock"] and f'action="/app/unlock/{cid}/test-keys"' in pages["unlock"]
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303  # no holder step at all
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    assert admin.execute("SELECT status FROM unlock_window WHERE id = %s", (wid,)).fetchone()[0] == "done"
    counts = admin.execute("SELECT received, destroyed FROM published_counts WHERE cycle_id = %s", (cid,)).fetchone()
    assert counts == (4, 4)  # aggregated: the four answers were read and destroyed
    assert admin.execute("SELECT count(*) FROM report WHERE cycle_id = %s", (cid,)).fetchone()[0] >= 1
    sealed = web.execute("SELECT payload FROM report WHERE cycle_id = %s AND reviewee = %s", (cid, ANN)).fetchone()["payload"]
    made = report_seal.for_cycle(web, cid).open(ANN, "payload", sealed)  # 0130: made with the rules of the launch
    peers = made["questions"][0]["groups"]["peer"]
    assert made["scoring"] == {"formula": 3, "manager": 1, "peer": 1, "report": 1, "medium": 3.01, "high": 4.0}
    assert peers["places"] == 2 and made["total"]["average"]["mean"] == peers["mean"]
    assert 'id="score-rules"' in pages["launched"] and 'id="score-rules"' in draft_page

    pages["trust"] = client.get("/app/trust", headers=as_(PEERS[0])).text
    assert testkeys.TRUST_NOTE in pages["trust"]
    holder_emails = [r[0] for r in admin.execute("SELECT email FROM cycle_holder WHERE cycle_id = %s", (cid,)).fetchall()]
    assert holder_emails == [testkeys.seat_email(i) for i in (1, 2, 3)]
    assert admin.execute("SELECT count(*) FROM holder_key").fetchone()[0] == 0
    outbox = {r[0] for r in admin.execute("SELECT recipient FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchall()}
    assert outbox and outbox <= {ANN, *PEERS} and not outbox & set(holder_emails)
    for name, text in pages.items():
        assert PICKER not in text, name  # no holder picker on any page of the flagged cycle


@db
def test_a_pulse_wave_launches_and_unlocks_with_system_keys(conns, dbname):  # noqa: F811
    admin, web, agg = conns
    for e in [ADMIN, *(f"w{i}@x.test" for i in range(12))]:
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (e, e.split("@")[0], "pk-" + e))
    client = make_app(web, enabled=True)
    sid = client.post("/app/pulse/series", data={"name": "S", "template": "enps"}, headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    cid = client.post(f"/app/pulse/series/{sid}/waves", data={"name": "TEST pulse", "closes_on": "2099-01-05"},
                      headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    draft_page = client.get(f"/app/pulse/waves/{cid}", headers=as_(ADMIN)).text
    assert draft_page.index('id="test-keys-card"') < draft_page.index(PICKER)
    assert client.post(f"/app/pulse/waves/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 303
    assert admin.execute("SELECT status, test_keys FROM cycle WHERE id = %s", (cid,)).fetchone() == ("launched", True)
    wave_page = client.get(f"/app/pulse/waves/{cid}", headers=as_(ADMIN)).text
    assert testkeys.NO_ANONYMITY in wave_page and PICKER not in wave_page and "відбиток" not in wave_page
    # the respondent pages say so too, and none of the anonymity claims is left on them
    for path in ("/app/pulse", f"/app/pulse/answer/{cid}"):
        page = client.get(path, headers=as_("w3@x.test")).text
        assert testkeys.NO_ANONYMITY in page and "TEST pulse" in page, path
        rest = page.replace(testkeys.NO_ANONYMITY, "")
        assert not [t for t in ("анонімна", "анонімно", "двома з трьох", "Як це захищено") if t in rest], path
    # beside an ordinary wave the list warns once and keeps the description, limited to the ordinary one
    sid2 = client.post("/app/pulse/series", data={"name": "S9", "template": "enps"}, headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    plain = client.post(f"/app/pulse/series/{sid2}/waves", data={"name": "TEST plain", "closes_on": "2099-01-05"},
                        headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    repo_pulse.launch_wave(web, plain, ADMIN, [], MASTER, 1024, SimpleNamespace(hpke_public_key=b"\x01" * 32, hpke_fingerprint="f", wrapped=[]))
    listed = client.get("/app/pulse", headers=as_("w3@x.test")).text
    assert listed.count(testkeys.NO_ANONYMITY) == 1 and "Опис нижче не стосується" in listed and "двома з трьох" in listed
    form = client.get(f"/app/pulse/answer/{plain}", headers=as_("w3@x.test")).text
    assert testkeys.NO_ANONYMITY not in form and "Відповідь анонімна" in form and "двома з трьох" in form
    assert client.post(f"/app/pulse/waves/{cid}/close", headers=as_(ADMIN)).status_code == 303
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))  # the relay's close write (no pulse answers here)
    aggregate_destroy.reshuffle(agg, cid)
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    wid = str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0])
    priv, _ = unlock_worker.start(agg, wid, "test-image")
    assert client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN)).status_code == 303
    assert unlock_worker.poll_once(agg, wid, priv) == "done"
    assert admin.execute("SELECT count(*) FROM holder_key").fetchone()[0] == 0
    assert audits_of(admin, cid).count("launch_test_keys") == 1


def audits_of(admin, cid):
    return [r[0] for r in admin.execute("SELECT action FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchall()]


@db
def test_with_the_setting_off_every_step_still_demands_holders(conns):  # noqa: F811
    admin, web, agg = conns
    client = make_app(web, enabled=False)
    cid = seed_cycle(admin, "TEST off")
    page = client.get(f"/app/admin/cycles/{cid}/launch", headers=as_(ADMIN)).text
    assert PICKER in page and 'id="test-keys-card"' not in page and "Потрібно щонайменше 3" in page
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN))
    assert r.status_code == 409 and testkeys.OFF in r.text
    r = client.post(f"/app/admin/cycles/{cid}/launch", data={}, headers=as_(ADMIN))
    assert r.status_code == 400 and "Потрібно три різні тримачі ключа." in r.text
    assert admin.execute("SELECT status, test_keys FROM cycle WHERE id = %s", (cid,)).fetchone() == ("draft", False)

    sid = client.post("/app/pulse/series", data={"name": "S2", "template": "enps"}, headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    wid = client.post(f"/app/pulse/series/{sid}/waves", data={"name": "TEST p off", "closes_on": "2099-01-05"},
                      headers=as_(ADMIN)).headers["location"].rsplit("/", 1)[1]
    wave = client.get(f"/app/pulse/waves/{wid}", headers=as_(ADMIN)).text
    assert PICKER in wave and 'id="test-keys-card"' not in wave
    assert client.post(f"/app/pulse/waves/{wid}/launch", data={"test_keys": "1"}, headers=as_(ADMIN)).status_code == 409
    assert admin.execute("SELECT status, test_keys FROM cycle WHERE id = %s", (wid,)).fetchone() == ("draft", False)

    # unlock: even a flagged closed cycle with a published worker key gets no test-key button or action
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    for s in ("launched", "closed"):
        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (s, cid))
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s)", (cid,))
    assert client.post(f"/app/unlock/{cid}/open", headers=as_(ADMIN)).status_code == 303
    unlock_worker.start(agg, str(admin.execute("SELECT id FROM unlock_window WHERE cycle_id = %s", (cid,)).fetchone()[0]), "t")
    text = client.get("/app/unlock", headers=as_(ADMIN)).text
    assert f'action="/app/unlock/{cid}/test-keys"' not in text and testkeys.NO_ANONYMITY in text  # the warning follows the flag
    r = client.post(f"/app/unlock/{cid}/test-keys", headers=as_(ADMIN))
    assert r.status_code == 409 and testkeys.OFF in r.text
