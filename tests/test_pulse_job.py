"""Pulse aggregate-and-destroy job (pulse rules P1, P8, P16) on a real throwaway Postgres: set VEILBACK_TEST_PG_ADMIN_URL
to a superuser DSN of a scratch server. Without it the module is skipped. Synthetic waves only."""
import base64
import json
import os
import uuid

import psycopg
import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from older_cycle import any_creator
from veilback.core import protocol
from veilback.core.hpke import encrypt_answer
from veilback.core.pulse_schema import pulse_target_commit
from veilback.core.shamir import new_secret, public_key_fingerprint, split_secret
from veilback.jobs import aggregate_destroy as base_job
from veilback.jobs import apply_migrations
from veilback.jobs import pulse_aggregate_destroy as job
from veilback.jobs import retention_purge

ADMIN_URL = os.environ.get("VEILBACK_TEST_PG_ADMIN_URL")
pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


@pytest.fixture(scope="module")
def dbname():
    name = "pulsejob_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as c:
        c.execute(f'CREATE DATABASE "{name}"')
    try:
        yield name
    finally:
        with psycopg.connect(ADMIN_URL, autocommit=True) as c:
            c.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture(scope="module")
def admin(dbname):
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as conn:
        for f in sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name):
            with conn.transaction():
                conn.execute("SELECT set_config('surveys.protocol_namespace', %s, true)", (protocol.namespace(),))
                conn.execute(f.read_text(encoding="utf-8"))
        any_creator(conn)
        yield conn


@pytest.fixture
def agg(dbname, admin):
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as c:
        c.execute("SET ROLE surveys_aggregate")
        yield c


def plaintext(salt: bytes, score=9, attempt=0) -> bytes:
    doc = {"v": 1, "kind": "pulse", "salt": base64.b64encode(salt).decode(), "attempt": attempt,
           "answers": [{"q": "enps", "score": score}, {"q": "pride", "score": 4}], "seg": {}}
    return json.dumps(doc).encode().ljust(2048)


class Wave:
    """A closed, flushed, reshuffled pulse wave: `issued` roster rows, one submission per spec in `answers`
    (a spec is a ready (commit, ciphertext) or a score)."""

    def __init__(self, admin, answers, issued=12):
        self.cid = str(uuid.uuid4())
        self.secret = new_secret()
        self.shares = split_secret(self.secret)[:2]
        self.pub = X25519PrivateKey.from_private_bytes(self.secret).public_key().public_bytes_raw()
        cid, sid = self.cid, uuid.uuid4()
        admin.execute("INSERT INTO cycle (id, name, kind) VALUES (%s, 'TEST wave', 'pulse')", (cid,))
        admin.execute("INSERT INTO pulse_series (id, name, template_code, created_by) VALUES (%s, 's', 't', 'pk')", (sid,))
        admin.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on, audience_count) "
                      "VALUES (%s, %s, 1, '2030-01-01', %s)", (cid, sid, issued))
        admin.execute("INSERT INTO pulse_wave_question VALUES (%s, 1, 'enps', 'nps11'), (%s, 2, 'pride', 'agree5')", (cid, cid))
        for i in range(issued):
            admin.execute("INSERT INTO pulse_audience VALUES (%s, %s)", (cid, f"pk{i}"))
        admin.execute("INSERT INTO cycle_key VALUES (%s, %s, %s)", (cid, self.pub, public_key_fingerprint(self.secret)))
        admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
        for i in range(issued):
            admin.execute("INSERT INTO pulse_issuance VALUES (%s, %s)", (cid, f"pk{i}"))
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        for i, a in enumerate(answers):
            commit, ct = a if isinstance(a, tuple) else self.ballot(a)
            admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                          (uuid.uuid4(), cid, commit, ct))
            admin.execute("INSERT INTO spent_token (cycle_id, token) VALUES (%s, %s)", (cid, uuid.uuid4().bytes))
        admin.execute("INSERT INTO cycle_flushed VALUES (%s)", (cid,))
        admin.execute("INSERT INTO cycle_reshuffled VALUES (%s)", (cid,))

    def ballot(self, score, *, commit_cycle=None, salt=None):
        salt = salt or os.urandom(32)
        return (pulse_target_commit(commit_cycle or self.cid, salt),
                encrypt_answer(self.pub, self.cid, plaintext(salt, score)))


def left(admin, cid):
    q = lambda sql: admin.execute(sql, (cid,)).fetchone()[0]
    return {t: q(f"SELECT count(*) FROM {t} WHERE cycle_id = %s") for t in
            ("submission", "spent_token", "pulse_result", "pulse_audience", "pulse_issuance")}


def test_full_flow_12_answers(admin, agg):
    w = Wave(admin, [9, 9, 9, 10, 8, 7, 7, 6, 3, 9, 10, 9])
    counts = job.run(agg, w.cid, w.shares)
    assert counts == {"received": 12, "rejected": 0, "destroyed": 12, "results": 1}
    assert left(admin, w.cid) == {"submission": 0, "spent_token": 0, "pulse_result": 1, "pulse_audience": 0, "pulse_issuance": 0}
    payload = admin.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s AND dim = 'total'", (w.cid,)).fetchone()[0]
    enps = payload["questions"][0]["enps"]
    assert (enps["n"], enps["promoters"], enps["detractors"], enps["score"]) == (12, 7, 2, 42)
    assert admin.execute("SELECT received, rejected, destroyed, issued FROM published_counts WHERE cycle_id = %s",
                         (w.cid,)).fetchone() == (12, 0, 12, 12)
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (w.cid,)).fetchone()[0] == "closed"
    assert admin.execute("SELECT count(*) FROM receipt WHERE cycle_id = %s", (w.cid,)).fetchone()[0] == 12
    with pytest.raises(base_job.AggregateError, match="already aggregated"):  # P1: once
        job.run(agg, w.cid, w.shares)


def test_nine_answers_abandoned_unread(admin, agg):
    w = Wave(admin, [9] * 9)
    assert job.run(agg, w.cid, w.shares) == {"received": 9, "rejected": 0, "destroyed": 9, "results": 0}
    assert left(admin, w.cid) == {"submission": 0, "spent_token": 0, "pulse_result": 0, "pulse_audience": 0, "pulse_issuance": 0}
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (w.cid,)).fetchone()[0] == "abandoned"
    assert admin.execute("SELECT received, destroyed, issued FROM published_counts WHERE cycle_id = %s",
                         (w.cid,)).fetchone() == (9, 9, 12)


def test_forged_commitment_is_rejected(admin, agg):
    w = Wave(admin, [], issued=12)
    forged = (pulse_target_commit(w.cid, os.urandom(32)), w.ballot(9)[1])  # right ciphertext, commitment of another salt
    w = _refill(admin, w, [8] * 11 + [forged])
    counts = job.run(agg, w.cid, w.shares)
    assert counts["rejected"] == 1
    n = admin.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s", (w.cid,)).fetchone()[0]["questions"][0]["enps"]["n"]
    assert n == 11


def _refill(admin, w, specs):
    """Replace a Wave's submissions (before the flush marker would normally forbid it: remove it, insert, put it back)."""
    admin.execute("DELETE FROM cycle_flushed WHERE cycle_id = %s", (w.cid,))
    for spec in specs:
        commit, ct = spec if isinstance(spec, tuple) else w.ballot(spec)
        admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                      (uuid.uuid4(), w.cid, commit, ct))
    admin.execute("INSERT INTO cycle_flushed VALUES (%s)", (w.cid,))
    return w


def test_replayed_copy_is_counted_once(admin, agg):
    w = Wave(admin, [], issued=12)
    dup = w.ballot(9)
    w = _refill(admin, w, [8] * 10 + [dup, dup])
    counts = job.run(agg, w.cid, w.shares)
    assert counts["rejected"] == 1
    assert admin.execute("SELECT payload FROM pulse_result WHERE cycle_id = %s", (w.cid,)).fetchone()[0][
        "questions"][0]["enps"]["n"] == 11


def test_too_many_rejected_destroys_nothing(admin, agg):
    w = Wave(admin, [8] * 9 + [(b"\x00" * 32, b"\x01" * 40)] * 3)
    before = left(admin, w.cid)
    with pytest.raises(base_job.SchemaCutoffError):
        job.run(agg, w.cid, w.shares)
    assert left(admin, w.cid) == before and before["submission"] == 12 and before["pulse_issuance"] == 12


def test_more_valid_answers_than_issued_is_a_conflict(admin, agg):
    w = Wave(admin, [8] * 12, issued=11)
    with pytest.raises(base_job.ConflictError):
        job.run(agg, w.cid, w.shares)
    assert left(admin, w.cid)["submission"] == 12


def test_failure_mid_transaction_leaves_everything(admin, agg, monkeypatch):
    w = Wave(admin, [8] * 12)

    def boom(*a, **k):
        raise RuntimeError("disk")
    monkeypatch.setattr(job, "destroy_cycle_data", boom)  # after the result row was written
    with pytest.raises(RuntimeError):
        job.run(agg, w.cid, w.shares)
    assert left(admin, w.cid) == {"submission": 12, "spent_token": 12, "pulse_result": 0, "pulse_audience": 12, "pulse_issuance": 12}
    assert admin.execute("SELECT destroyed FROM published_counts WHERE cycle_id = %s", (w.cid,)).fetchone()[0] == 0


def test_wrong_shares_and_a_360_cycle_are_refused(admin, agg):
    w = Wave(admin, [8] * 12)
    with pytest.raises(base_job.AggregateError, match="key shares"):
        job.run(agg, w.cid, split_secret(new_secret())[:2])
    c360 = str(uuid.uuid4())
    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, 'TEST 360')", (c360,))
    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (c360,))
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (c360,))
    with pytest.raises(base_job.AggregateError, match="not a pulse wave"):
        job.run(agg, c360, w.shares)
    assert left(admin, w.cid)["submission"] == 12


def test_retention_class_pulse_results(admin):
    assert retention_purge.DEFAULT_DAYS["pulse_results"] == 1825 and "pulse_results" in retention_purge.CLASS_ORDER
    assert retention_purge.retention_days({})["pulse_results"] == 1825
