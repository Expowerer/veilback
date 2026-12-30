"""Pulse respondent path end to end on a real throwaway Postgres (set VEILBACK_TEST_PG_ADMIN_URL; skipped without it):
launch -> keys -> blind issuance -> encrypted answer through the real relay (as surveys_submit) -> close -> flush ->
reshuffle -> the real pulse job -> the real results page and CSV. The browser side is driven from Python with the same
core primitives the 360 tests use (blind_ballot, hpke); tests/test_pulse_form.py proves the JS module builds the same."""
import base64
import contextlib
import csv
import io
import json
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient
from psycopg.rows import dict_row
from starlette.middleware.sessions import SessionMiddleware

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (module fixtures: one fresh database per module)
from test_surveys_ballot import SAFE_P, SAFE_Q
from veilback.core import blind_ballot as bb
from veilback.core.hpke import encrypt_answer
from veilback.core.pulse_aggregate import aggregate_wave
from veilback.core.pulse_schema import PULSE_TARGET
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs import aggregate_destroy, lifecycle
from veilback.jobs import pulse_aggregate_destroy as pulse_job
from veilback.web import issuance, relay, repo_cycles, repo_progress, repo_pulse, repo_web
from veilback.web.screens import pulse, pulse_admin

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
MASTER = Fernet.generate_key().decode()
PEOPLE = [f"e{i:02d}@x.test" for i in range(1, 13)]  # e01 is also the surveys admin
ADM = {"x-user": PEOPLE[0]}
SK = bb.private_from_primes(SAFE_P, SAFE_Q)  # a fixed safe-prime key instead of minutes of key generation
b64e = lambda b: base64.b64encode(b).decode()  # noqa: E731
b64d = base64.b64decode


@pytest.fixture(scope="module")
def env(dbname, admin):  # noqa: F811
    for i, e in enumerate(PEOPLE, 1):
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (e, f"Emp {i:02d}", f"ek{i}"))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', 'ek1')", (PEOPLE[0],))
    admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_pulse', 'ek1')", (PEOPLE[0],))
    url = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)

    @contextlib.contextmanager
    def connect(role, rows=dict_row):
        with psycopg.connect(url, row_factory=rows, autocommit=True) as c:
            c.execute(f"SET ROLE {role}")
            yield c

    def get_conn():
        with connect("surveys_web") as c:
            yield c

    def signed_in_email(request: Request, conn=Depends(get_conn)):
        if not request.headers.get("x-user"):
            raise HTTPException(status_code=401)
        return request.headers["x-user"]

    app = FastAPI()
    app.add_middleware(SessionMiddleware, secret_key="s" * 32)
    pulse.register(app, repo_web, get_conn, signed_in_email, True, master_key=MASTER)
    pulse_admin.register(app, repo_web, get_conn, signed_in_email, True, MASTER, bits=512, connect=lambda: connect("surveys_web"))

    class SubmitPool:  # the relay's pool interface, connected as the relay's own role
        @contextlib.contextmanager
        def connection(self):
            with connect("surveys_submit", rows=None) as c:
                yield c

    pool = SubmitPool()
    batcher = relay._pg_batcher(pool)
    return SimpleNamespace(web=TestClient(app, follow_redirects=False), connect=connect, batcher=batcher,
                           relay=TestClient(relay.create_app(relay.PgStore(pool), batcher)))


def launch(env, monkeypatch, series_name):
    """A TEST wave of the 'monthly' template launched through repo_pulse.launch_wave (the real launch transaction) with
    an answer key whose secret the test keeps."""
    monkeypatch.setattr(bb, "generate_keypair", lambda bits: SK)
    secret = new_secret()
    pub = X25519PrivateKey.from_private_bytes(secret).public_key().public_bytes_raw()
    keys = SimpleNamespace(hpke_public_key=pub, hpke_fingerprint=public_key_fingerprint(secret), wrapped=[])
    with env.connect("surveys_web") as c:
        sid = repo_pulse.create_series(c, series_name, "monthly", "ek1")
        cid = str(repo_pulse.draft_wave(c, sid, "TEST " + series_name, date(2099, 1, 5)))
        repo_pulse.launch_wave(c, cid, PEOPLE[0], [], MASTER, 1024, keys)
    return cid, split_secret(secret)[:2]


def ballot(env, cid, email):
    """The browser: fetch + check the keys, blind for cycle | pulse | pulse, get the blind signature, unblind."""
    who = {"x-user": email}
    k = env.web.get(f"/app/pulse/answer/{cid}/keys", headers=who)
    assert k.status_code == 200, k.status_code
    k = k.json()
    der, hpke = b64d(k["sign"]["public_key"]), b64d(k["hpke"]["public_key"])
    pk = serialization.load_der_public_key(der)
    assert bb.fingerprint(pk) == k["sign"]["fingerprint"]
    info = bb.ballot_info(cid, PULSE_TARGET, "pulse")
    b = bb.blind(pk, bb.prepare(bb.ballot_message(cid, PULSE_TARGET, "pulse")), info)
    r = env.web.post(f"/app/pulse/answer/{cid}/ballot", content=json.dumps({"blinded": b64e(b.blinded_msg)}), headers=who)
    assert r.status_code == 200, r.status_code
    return SimpleNamespace(message=b.message, sig=bb.finalize(pk, b, b64d(r.text)), hpke=hpke, blinded=b.blinded_msg)


def post_ballot(env, cid, email, blinded):
    return env.web.post(f"/app/pulse/answer/{cid}/ballot", content=json.dumps({"blinded": b64e(blinded)}), headers={"x-user": email})


def fresh_blind(cid):
    info = bb.ballot_info(cid, PULSE_TARGET, "pulse")
    return bb.blind(SK.public_key(), bb.prepare(bb.ballot_message(cid, PULSE_TARGET, "pulse")), info)


def body(cid, bal, scores, *, salt=None, inner_salt=None, tamper=False):
    salt = salt or os.urandom(32)
    doc = {"v": 1, "kind": "pulse", "salt": b64e(inner_salt or salt), "attempt": 0,
           "answers": [{"q": q, "score": s} for q, s in scores.items()], "seg": {}}
    ct = bytearray(encrypt_answer(bal.hpke, cid, json.dumps(doc).encode().ljust(2048)))
    if tamper:
        ct[-1] ^= 1  # one bit of the AEAD tag
    return json.dumps({"cycle_id": cid, "reviewee": PULSE_TARGET, "role": "pulse", "salt": b64e(salt),
                       "message": b64e(bal.message), "signature": b64e(bal.sig), "ciphertext": b64e(bytes(ct))})


def submit(env, raw):
    r = env.relay.post("/b/submit", content=raw, headers={"content-type": "application/json"})
    return r.status_code, r.json()["status"]


def close_and_run(env, cid, shares, admin):  # noqa: F811
    with env.connect("surveys_web") as c:
        assert repo_cycles.close_cycle(c, cid)
    env.batcher.flush_cycle(cid)  # G3/G7: what the relay tick does for a closed cycle
    with env.connect("surveys_aggregate", rows=None) as agg:
        aggregate_destroy.reshuffle(agg, cid)
        return pulse_job.run(agg, cid, shares)


def scores(i):
    return {"enps": (10, 9, 9, 8, 7, 6, 10, 3, 9, 9)[i % 10], "impact": 4, "resources": (i % 5) + 1, "voice": None}


def count(admin, table, cid):  # noqa: F811
    return admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()[0]


def c360(admin, with_key=True):  # noqa: F811
    """A launched 360 cycle with a 'peer' signing key (the same fixed RSA key) and an answer key."""
    cid = str(uuid.uuid4())
    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, 'TEST 360')", (cid,))
    if with_key:
        der = SK.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
        admin.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                      "VALUES (%s, 'peer', %s, %s, '\\x00')", (cid, der, bb.fingerprint(SK.public_key())))
        admin.execute("INSERT INTO cycle_key VALUES (%s, %s, 'f')", (cid, os.urandom(32)))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    return cid


def test_twelve_people_answer_through_the_relay_and_the_results_page_shows_the_job_row(env, admin, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Main")
    assert count(admin, "pulse_audience", cid) == 12
    other = c360(admin)
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('late@x.test', 'Late J', 'ek-late')")
    late = {"x-user": "late@x.test"}
    # outside the frozen audience: no form, no keys, no ballot (and no issuance row)
    assert env.web.get(f"/app/pulse/answer/{cid}", headers=late).status_code == 404
    assert env.web.get(f"/app/pulse/answer/{cid}/keys", headers=late).status_code == 403
    assert env.web.post(f"/app/pulse/answer/{cid}/ballot", content=json.dumps({"blinded": b64e(b"\x01" * 256)}), headers=late).status_code == 403
    form = env.web.get(f"/app/pulse/answer/{cid}", headers={"x-user": PEOPLE[1]})
    assert form.status_code == 200 and f'data-cycle-id="{cid}"' in form.text
    assert f"/app/pulse/answer/{cid}#k={bb.pulse_keyset_code(*_keys(admin, cid))}" in env.web.get("/app/pulse", headers={"x-user": PEOPLE[1]}).text

    ballots = [ballot(env, cid, e) for e in PEOPLE]
    # P21: a second issuance for another blinded message is refused; nothing was added
    r = post_ballot(env, cid, PEOPLE[0], b"\x02" * len(ballots[0].blinded))
    assert r.status_code == 409
    assert count(admin, "pulse_issuance", cid) == 12
    assert env.web.post(f"/app/pulse/answer/{other}/ballot", content=json.dumps({"blinded": b64e(ballots[0].blinded)}),
                        headers=ADM).status_code == 403  # no pulse ballot from a 360 cycle

    valid = [body(cid, ballots[i], scores(i)) for i in range(10)]
    for raw in valid:
        assert submit(env, raw) == (200, "stored")
    assert submit(env, valid[0]) == (200, "already_stored")  # a replayed ballot: one row only
    assert submit(env, body(cid, ballots[1], scores(1))) == (200, "already_stored")  # the same ballot, another answer
    assert submit(env, body(cid, ballots[10], scores(10), tamper=True)) == (200, "stored")  # the relay can't see inside
    assert submit(env, body(cid, ballots[11], scores(11), inner_salt=os.urandom(32))) == (200, "stored")  # forged salt
    # a 360 ballot on the wave, and the wave's pulse ballot on a 360 cycle, are refused at the relay
    info360 = bb.ballot_info(other, PEOPLE[2], "peer")
    b360 = bb.blind(SK.public_key(), bb.prepare(bb.ballot_message(other, PEOPLE[2], "peer")), info360)
    sig360 = bb.finalize(SK.public_key(), b360, bb.blind_sign(SK, b360.blinded_msg, info360))
    for cyc, role, reviewee in ((cid, "peer", PEOPLE[2]), (cid, "pulse", PULSE_TARGET)):
        raw = json.loads(body(cid, ballots[0], scores(0)))
        raw.update(cycle_id=cyc, role=role, reviewee=reviewee, message=b64e(b360.message), signature=b64e(sig360))
        assert submit(env, json.dumps(raw)) == (400, "not_accepted")
    raw = json.loads(body(cid, ballots[2], scores(2)))
    raw["cycle_id"] = other
    assert submit(env, json.dumps(raw)) == (400, "not_accepted")

    counts = close_and_run(env, cid, shares, admin)
    assert counts == {"received": 12, "rejected": 2, "destroyed": 12, "results": 1}  # altered + forged: not counted
    for t in ("submission", "spent_token", "pulse_audience", "pulse_issuance", "wrapped_share"):
        assert count(admin, t, cid) == 0, t
    payload = admin.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s AND dim = 'total'", (cid,)).fetchone()[0]
    expected = aggregate_wave([scores(i) for i in range(10)], {"enps": "nps11", "impact": "agree5", "resources": "agree5",
                                                               "voice": "agree5"}, k_total=10)
    assert repo_pulse.wave_result_from_payload(payload) == expected  # the job's writer and the web reader round-trip
    page = env.web.get(f"/app/pulse/waves/{cid}/results", headers=ADM)
    assert page.status_code == 200 and f">{expected.questions[0].enps.score}<" in page.text and "Відповіло 10 з 12" in page.text
    rows = list(csv.reader(io.StringIO(env.web.get(f"/app/pulse/waves/{cid}/results.csv", headers=ADM).text)))
    assert [tuple(r[1:]) for r in rows[1:]] == [(q, m, str(v)) for q, m, v in repo_pulse.shown_cells(expected)]
    assert not [r for r in rows if r[1] == "voice"]  # every answer blank: hidden, no cell
    wave = env.web.get(f"/app/pulse/waves/{cid}", headers=ADM).text  # published_counts as the job wrote them
    assert "видано бюлетенів: 12 · отримано відповідей: 12" in wave and 'id="abandoned"' not in wave
    receipt = bb.receipt_hash(bb.ballot_token(ballots[0].message))
    listed = {bytes(r[0]) for r in admin.execute("SELECT receipt_hash FROM receipt WHERE cycle_id = %s", (cid,))}
    assert len(listed) == 12 and receipt in listed  # T3: the browser's receipt is on the published list


def test_lost_issuance_response_is_retried_and_the_answer_counts(env, admin, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Lost")
    b = fresh_blind(cid)
    lost = post_ballot(env, cid, PEOPLE[0], b.blinded_msg)  # signed and committed; the browser never sees this response
    again = post_ballot(env, cid, PEOPLE[0].upper(), b.blinded_msg)
    assert lost.status_code == again.status_code == 200 and lost.text == again.text  # the scheme signs deterministically
    assert count(admin, "pulse_issuance", cid) == 1
    assert post_ballot(env, cid, PEOPLE[0], fresh_blind(cid).blinded_msg).status_code == 409  # never a second message
    assert post_ballot(env, cid, PEOPLE[0], b.blinded_msg).text == lost.text  # and the refusal changed nothing
    # a malformed message leaves no row behind, so the person can still get a ballot
    assert post_ballot(env, cid, PEOPLE[1], b"\x01" * 7).status_code == 400 and count(admin, "pulse_issuance", cid) == 1
    # a row from before 0058 has no hash: refused, whatever is sent
    admin.execute("INSERT INTO pulse_issuance (cycle_id, person_key) VALUES (%s, 'ek12')", (cid,))
    assert post_ballot(env, cid, PEOPLE[11], b.blinded_msg).status_code == 409
    sig = bb.finalize(SK.public_key(), b, b64d(again.text))
    first = SimpleNamespace(message=b.message, sig=sig, hpke=bytes(_keys(admin, cid)[1]))
    assert submit(env, body(cid, first, scores(0))) == (200, "stored")
    for i in range(1, 10):
        assert submit(env, body(cid, ballot(env, cid, PEOPLE[i]), scores(i))) == (200, "stored")
    with env.connect("surveys_web") as c:
        assert repo_cycles.close_cycle(c, cid)
    assert admin.execute("SELECT count(*), count(blinded_hash) FROM pulse_issuance WHERE cycle_id = %s", (cid,)).fetchone() == (11, 0)
    assert post_ballot(env, cid, PEOPLE[0], b.blinded_msg).status_code == 403  # closed: no retry either
    env.batcher.flush_cycle(cid)
    with env.connect("surveys_aggregate", rows=None) as agg:
        aggregate_destroy.reshuffle(agg, cid)
        assert pulse_job.run(agg, cid, shares) == {"received": 10, "rejected": 0, "destroyed": 10, "results": 1}


def test_concurrent_requests_of_one_person_give_signatures_on_one_message_only(env, admin, monkeypatch):  # noqa: F811
    cid, _ = launch(env, monkeypatch, "Race")

    def race(email, messages):
        gate = threading.Barrier(len(messages))

        def one(m):
            with env.connect("surveys_web") as c:
                gate.wait()
                try:
                    return repo_pulse.issue_ballot(c, MASTER, cid, email, b64e(m))
                except issuance.AlreadyIssued:
                    return None
        with ThreadPoolExecutor(len(messages)) as ex:
            return list(ex.map(one, messages))

    for n, email in enumerate(PEOPLE[:5], 1):
        same = race(email, [fresh_blind(cid).blinded_msg] * 4)
        assert None not in same and len(set(same)) == 1 and count(admin, "pulse_issuance", cid) == n
    for n, email in enumerate(PEOPLE[5:10], 6):
        got = race(email, [fresh_blind(cid).blinded_msg for _ in range(4)])
        assert len([s for s in got if s]) == 1 and count(admin, "pulse_issuance", cid) == n


def test_a_close_during_an_issuance_waits_and_clears_its_hash(env, admin, monkeypatch):  # noqa: F811
    cid, _ = launch(env, monkeypatch, "Close race")

    def close():
        with env.connect("surveys_web") as c:
            return repo_cycles.close_cycle(c, cid)
    with ThreadPoolExecutor(1) as ex, env.connect("surveys_web") as c:
        with c.transaction():  # the issuance has signed and claimed its row, but not committed yet
            repo_pulse.issue_ballot(c, MASTER, cid, PEOPLE[0], b64e(fresh_blind(cid).blinded_msg))
            closing = ex.submit(close)
            with pytest.raises(TimeoutError):
                closing.result(timeout=1)
        assert closing.result(timeout=20) is True
    assert admin.execute("SELECT blinded_hash FROM pulse_issuance WHERE cycle_id = %s", (cid,)).fetchall() == [(None,)]


def _keys(admin, cid):  # noqa: F811
    return admin.execute("SELECT k.sign_public_key, h.hpke_public_key FROM cycle_role_key k JOIN cycle_key h USING (cycle_id) "
                         "WHERE k.cycle_id = %s AND k.role = 'pulse'", (cid,)).fetchone()


def test_fewer_than_ten_answers_end_abandoned_with_nothing_shown(env, admin, monkeypatch):  # noqa: F811
    cid, shares = launch(env, monkeypatch, "Small")
    for i, e in enumerate(PEOPLE[:9]):
        assert submit(env, body(cid, ballot(env, cid, e), scores(i))) == (200, "stored")
    assert close_and_run(env, cid, shares, admin) == {"received": 9, "rejected": 0, "destroyed": 9, "results": 0}
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "abandoned"
    assert count(admin, "pulse_result", cid) == 0 and count(admin, "submission", cid) == 0 and count(admin, "pulse_issuance", cid) == 0
    for path in ("results", "results.csv"):
        assert env.web.get(f"/app/pulse/waves/{cid}/{path}", headers=ADM).status_code == 409
    wave = env.web.get(f"/app/pulse/waves/{cid}", headers=ADM).text
    assert "видано бюлетенів: 9 · отримано відповідей: 9" in wave and 'id="abandoned"' in wave


class Spy:
    def __init__(self, conn):
        self.conn, self.sql = conn, []

    def execute(self, sql, params=()):
        self.sql.append(sql)
        return self.conn.execute(sql, params)

    def transaction(self):
        return self.conn.transaction()


def test_abandon_of_an_unopenable_pulse_wave_destroys_the_roster_and_the_360_path_is_unchanged(env, admin, monkeypatch):  # noqa: F811
    cid, _ = launch(env, monkeypatch, "Leaked")
    for i, e in enumerate(PEOPLE[:3]):
        assert submit(env, body(cid, ballot(env, cid, e), scores(i))) == (200, "stored")
    with env.connect("surveys_web") as c:
        assert repo_cycles.close_cycle(c, cid)
    env.batcher.flush_cycle(cid)
    with env.connect("surveys_aggregate", rows=None) as agg:
        assert lifecycle.abandon_cycle(agg, cid, admin="a@x.test", holder="b@x.test") == {"received": 3, "rejected": 0, "destroyed": 3}
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()[0] == "abandoned"
    assert admin.execute("SELECT received, destroyed, issued FROM published_counts WHERE cycle_id = %s", (cid,)).fetchone() == (3, 3, 3)
    for t in ("submission", "spent_token", "pulse_audience", "pulse_issuance", "wrapped_share", "pulse_result"):
        assert count(admin, t, cid) == 0, t
    assert [r for r in admin.execute("SELECT * FROM retention_raw_leftovers()") if str(r[0]) == cid] == []
    # 360: the same statements as before the kind branch (bar the kind column), nothing pulse-shaped runs
    cyc = c360(admin, with_key=False)
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cyc,))
    with env.connect("surveys_aggregate", rows=None) as agg:
        spy = Spy(agg)
        lifecycle.abandon_cycle(spy, cyc, admin="a@x.test", holder="b@x.test")
    assert not [s for s in spy.sql if "pulse" in s]
    assert "SELECT status, kind FROM cycle WHERE id = %s" in spy.sql and any("issued = issued_count(%s)" in s for s in spy.sql)


def test_360_cycle_lists_do_not_show_pulse_waves(env, admin, monkeypatch):  # noqa: F811
    wave, _ = launch(env, monkeypatch, "Lists")
    cyc = c360(admin, with_key=False)
    with env.connect("surveys_web") as c:
        for lister in (repo_cycles.list_cycles, repo_progress.list_cycles):
            ids = {str(r["id"]) for r in lister(c)}
            assert cyc in ids and wave not in ids, lister.__module__
