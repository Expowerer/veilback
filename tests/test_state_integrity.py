"""Target identity of every engine connection, the shared cycle-transition lock, and the unlock worker's recheck
under its final lock. Fake connections only; the real-database behaviour is proven by the host's DB tier."""
import contextlib
from types import SimpleNamespace

import psycopg
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from veilback.core import db_guard
from veilback.jobs import aggregate_destroy, apply_migrations, directory_sync, lifecycle, notify_sender, unlock_worker
from veilback.web import db as web_db, relay_batch


class Result:
    def __init__(self, row=None, rows=None):
        self._row, self._rows, self.rowcount = row, rows, 0

    def fetchone(self):
        return self._row

    def fetchall(self):
        return self._rows or []


class FakeConn:
    """Answers current_database()/current_user; records every other statement."""

    def __init__(self, database="other_db", user="surveys_web", fail_lock=False):
        self.database, self.user, self.fail_lock, self.sql, self.closed = database, user, fail_lock, [], False

    def execute(self, sql, params=()):
        if "current_database()" in sql and "pg_database" not in sql:
            return Result((self.database,))
        if "current_user" in sql:
            return Result((self.user,))
        if "pg_advisory_xact_lock" in sql and self.fail_lock:
            raise psycopg.errors.LockNotAvailable("held elsewhere")
        self.sql.append(sql)
        return Result((1,))

    @contextlib.contextmanager
    def transaction(self):
        yield

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("SURVEYS_TEST_MODE", raising=False)
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", "surveys_x")
    for name in ("SURVEYS_OWNER_DATABASE_URL", "SURVEYS_AGGREGATE_DATABASE_URL", "SURVEYS_SYNC_DATABASE_URL",
                 "SURVEYS_NOTIFY_DATABASE_URL"):
        monkeypatch.setenv(name, "dsn")
    return monkeypatch


def test_check_target_matrix():
    ok = FakeConn(database="surveys_x")
    db_guard.check_target(ok, {"SURVEYS_EXPECTED_DB": "surveys_x"})
    with pytest.raises(db_guard.WrongDatabase):
        db_guard.check_target(FakeConn(), {"SURVEYS_EXPECTED_DB": "surveys_x"})
    with pytest.raises(db_guard.WrongDatabase):
        db_guard.check_target(ok, {})  # unset refuses
    db_guard.check_target(object(), {"SURVEYS_TEST_MODE": "1"})  # unset + test mode: no query at all


def test_every_service_refuses_a_wrong_database_before_any_work(env, monkeypatch):
    conns = []
    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: conns.append(FakeConn(user="u")) or conns[-1])
    monkeypatch.setattr(unlock_worker.lifecycle, "abandon_unopenable", lambda c: pytest.fail("worked"))
    monkeypatch.setattr(notify_sender, "config_from_env", lambda: {"mode": "allowlist"})
    monkeypatch.setattr(notify_sender, "run_pass", lambda *a, **k: pytest.fail("worked"))
    monkeypatch.setattr(apply_migrations.sys, "argv", ["x"])
    with pytest.raises(db_guard.WrongDatabase):
        apply_migrations.main()
    with pytest.raises(db_guard.WrongDatabase):
        directory_sync.main(["--grants"])
    with pytest.raises(db_guard.WrongDatabase):
        notify_sender.main()
    assert aggregate_destroy.main(["--cycle", "c", "--reshuffle"]) == 1
    assert unlock_worker.main(["--window", "w"]) == 1
    with pytest.raises(db_guard.WrongDatabase):
        web_db.connect("dsn")
    with pytest.raises(db_guard.WrongDatabase):
        relay_batch.ConnPool("dsn").connection().__enter__()
    assert len(conns) == 7 and all(c.closed for c in conns)


def test_migrator_refuses_a_login_that_is_not_the_owner_role():
    conn = FakeConn(user="surveys_web")
    with pytest.raises(RuntimeError, match="owner role"):
        apply_migrations.check_owner_role(conn, {"SURVEYS_OWNER_ROLE": "surveys_owner"})
    apply_migrations.check_owner_role(FakeConn(user="surveys_owner"), {"SURVEYS_OWNER_ROLE": "surveys_owner"})


def test_transition_takes_the_shared_lock_first_and_fails_fast_when_it_is_held():
    held = FakeConn(user="surveys_web", fail_lock=True)
    with pytest.raises(psycopg.errors.LockNotAvailable):
        lifecycle.close_cycle(held, "6f1d1f44-0000-4000-8000-000000000001")
    assert held.sql == [] or all("UPDATE cycle" not in s for s in held.sql)  # no status change happened
    free = FakeConn(user="surveys_web")
    with pytest.raises(lifecycle.LifecycleError):  # runs on to the status update (the fake affects no row)
        lifecycle.close_cycle(free, "6f1d1f44-0000-4000-8000-000000000001")
    assert "lock_timeout" in free.sql[0] and "pg_advisory_xact_lock" in free.sql[1]  # before the status update
    assert db_guard.TRANSITION_LOCK_KEY == 715360101


# --- the unlock worker's final recheck ------------------------------------------------------------------

class UnlockConn:
    def __init__(self, pub, dues, pubs, shares_now=None):
        self.pub, self.dues, self.pubs = pub, list(dues), list(pubs)
        self.stored = [(1, b"a"), (2, b"b")]
        self.shares_now = shares_now
        self.sql = []

    def execute(self, sql, params=()):
        if "FOR UPDATE" in sql and "unlock_window" in sql:
            return Result(("cyc", "open", self.dues.pop(0), self.pubs.pop(0)))
        if sql.startswith("SELECT status, expires_at"):
            return Result(("open", self.dues.pop(0), self.pubs.pop(0)))
        if "FROM unlock_share" in sql and sql.startswith("SELECT"):
            self.reads = getattr(self, "reads", 0) + 1
            return Result(rows=self.stored if self.reads == 1 or self.shares_now is None else self.shares_now)
        if "count(*)" in sql:
            return Result((2,))
        self.sql.append(sql)
        return Result((1,))

    @contextlib.contextmanager
    def transaction(self):
        yield


@pytest.fixture
def worker(monkeypatch):
    private = X25519PrivateKey.generate()
    raw = private.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    pub = private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    ran = []
    monkeypatch.setattr(unlock_worker.hpke, "open_unlock_share", lambda k, c, w, idx, ct: str(idx))
    monkeypatch.setattr(unlock_worker.shamir.Share, "decode", staticmethod(lambda t: SimpleNamespace(index=int(t))))
    monkeypatch.setattr(unlock_worker.job, "run", lambda *a, **k: ran.append(1))
    return raw, pub, ran


WINDOW = "6f1d1f44-0000-4000-8000-0000000000aa"


def test_window_that_expires_between_read_and_run_is_not_aggregated(worker):
    raw, pub, ran = worker
    conn = UnlockConn(pub, dues=[False, True], pubs=[pub, pub])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "expired"
    assert ran == [] and any("DELETE FROM unlock_share" in s for s in conn.sql)


def test_worker_replaced_while_open_does_not_aggregate_or_touch_the_new_workers_shares(worker):
    raw, pub, ran = worker
    other = X25519PrivateKey.generate().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    conn = UnlockConn(pub, dues=[False, False], pubs=[pub, other])  # swapped between the read and the final lock
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "replaced"
    assert ran == [] and not any("DELETE FROM unlock_share" in s for s in conn.sql)
    first = UnlockConn(pub, dues=[False], pubs=[other])  # replaced before this pass even started
    assert unlock_worker.poll_once(first, WINDOW, raw) == "replaced"


def test_share_set_changed_since_decryption_runs_nothing(worker):
    raw, pub, ran = worker
    conn = UnlockConn(pub, dues=[False, False], pubs=[pub, pub], shares_now=[(1, b"a"), (2, b"CHANGED")])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "waiting"
    assert ran == []


def test_stable_window_runs_once(worker):
    raw, pub, ran = worker
    conn = UnlockConn(pub, dues=[False, False], pubs=[pub, pub])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "done"
    assert ran == [1]


class BusyLockConn(UnlockConn):
    """The cycle-transition lock times out (lock_not_available) wherever the worker takes it."""
    def execute(self, sql, params=()):
        if "pg_advisory_xact_lock" in sql:
            raise psycopg.errors.LockNotAvailable("held elsewhere")
        return super().execute(sql, params)


def _untouched(conn):
    return not any("UPDATE unlock_window" in s or "DELETE FROM unlock_share" in s for s in conn.sql)


def test_busy_transition_lock_when_finishing_a_done_run_waits_and_retries(worker):
    raw, pub, ran = worker
    conn = BusyLockConn(pub, dues=[False, False], pubs=[pub, pub])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "waiting"  # no refusal, no exit
    assert _untouched(conn)


def test_busy_transition_lock_at_expiry_waits_and_retries(worker):
    raw, pub, ran = worker
    conn = BusyLockConn(pub, dues=[True], pubs=[pub])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "waiting"
    assert ran == [] and _untouched(conn)


def test_busy_transition_lock_inside_the_run_is_not_a_refusal(worker, monkeypatch):
    raw, pub, ran = worker

    def run(*a, **k):
        raise psycopg.errors.LockNotAvailable("held elsewhere")
    monkeypatch.setattr(unlock_worker.job, "run", run)
    conn = UnlockConn(pub, dues=[False, False], pubs=[pub, pub])
    assert unlock_worker.poll_once(conn, WINDOW, raw) == "waiting"
    assert _untouched(conn)  # the window was not refused and its shares were not deleted
