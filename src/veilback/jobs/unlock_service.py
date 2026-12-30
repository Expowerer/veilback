"""Unlock service: does the two operator steps between a closed cycle and its results. Not security audited.

    SURVEYS_AGGREGATE_DATABASE_URL=postgresql://surveys_aggregate@host/surveys_dev SURVEYS_RUN_MODE=dev \\
        SURVEYS_EXPECTED_DB=surveys_dev python -m veilback.jobs.unlock_service
    python -m veilback.jobs.unlock_service --healthcheck      # exit 0 when the last pass is recent; no network

Every pass: abandon the cycles that can never be opened (as the worker does at start), reshuffle every closed, flushed and not yet
reshuffled cycle or wave (`aggregate_destroy.reshuffle`), and serve every open unlock window with the worker logic of
`unlock_worker` (`start`, `poll_once`). One advisory lock per window, held on this process's connection, keeps a second service
or a hand-started worker off it. The one-time keys live only in this process's memory; a clean stop withdraws the public halves
and deletes the shares sent to them. Holders still confirm in the browser: nothing here opens a share it was not sent.

In test / dev mode it runs on the database `surveys_dev` only and never touches a cycle launched as real.

Real windows (off by default; NOT independently reviewed): SURVEYS_UNLOCK_REAL=1 in real mode with SURVEYS_REAL_CYCLES=1 and
a signing key file (SURVEYS_UNLOCK_SIGNING_KEY). Then it serves ONLY real cycles: reshuffle, VACUUM FULL, and each window
key signed (core/window_sign.py) so that a holder's browser can check it against the fingerprint the holder pinned. It
runs no deadline or cancellation, abandons nothing, and leaves alone a cycle the manual worker would abandon.

    python -m veilback.jobs.unlock_service --make-key FILE    # new signing key, private part in FILE only
    python -m veilback.jobs.unlock_service --register FILE    # its public part, with the database owner login
    python -m veilback.jobs.unlock_service --vacuum CYCLE     # PostgreSQL < 17 only, with the database owner login

Logs carry ids and states only.
"""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Mapping, Sequence

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from psycopg import Error as DatabaseError
from psycopg import conninfo, errors

if __name__ == "__main__":  # run as a file: repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from veilback.core import db_guard, protocol, schema_check, window_sign  # noqa: E402
from veilback.core.run_mode import ENV_REAL_CYCLES, REAL, RunModeError, run_mode  # noqa: E402
from veilback.jobs import aggregate_destroy as job  # noqa: E402
from veilback.jobs import apply_migrations, lifecycle, unlock_worker  # noqa: E402
from veilback.web import report_seal  # noqa: E402
from veilback.web.settings import TEST_DB_NAME, dev_test_launch_reasons  # noqa: E402

ENV_HEARTBEAT = "SURVEYS_UNLOCK_HEARTBEAT"  # default <tmp>/veilback_unlock_service.heartbeat
ENV_POLL = "SURVEYS_UNLOCK_POLL_SECONDS"
ENV_REAL = "SURVEYS_UNLOCK_REAL"  # "1" = serve real windows (default off)
ENV_SIGNING_KEY = "SURVEYS_UNLOCK_SIGNING_KEY"  # path of the private signing key file
ENV_OWNER = "SURVEYS_OWNER_DATABASE_URL"  # --register and --vacuum only
REPLACED_MESSAGE = "the window key was replaced: the window is closed, nothing changed"
VACUUM_UNKNOWN = ("the server's VACUUM report could not be read, nothing is marked: allow this login to set lc_messages "
                  "(operator guide)")
# cycles the manual worker would abandon (leak reports, holders gone): this service neither serves nor abandons them
OPENABLE = "AND NOT EXISTS (SELECT 1 FROM unopenable_cycles() u WHERE u.cycle_id = c.id) "
DEFAULT_POLL_SECONDS = 3.0
AI_STATUS_SECONDS = 60.0  # how often the service repeats whether it has an AI key (0242)
DEFAULT_MAX_AGE_SECONDS = 900.0  # one pass can hold a whole aggregation (with AI calls), so the limit is generous


class Refused(RuntimeError):
    """The service must not run here. Fixed texts, no DSN."""


def ai_ready(env: Mapping[str, str]) -> bool:
    """This process could summarise the comments of a cycle: a key it may use in this mode, or the sample provider."""
    try:
        try:
            return unlock_worker.paraphraser_from_env(env, False).client is not None
        except RunModeError:  # a real installation is ready when its key may serve summaries (0333)
            if run_mode(env) != REAL:
                raise
            return unlock_worker.paraphraser_from_env(env, False, summaries_only=True).client is not None
    except (RunModeError, ValueError):  # a key this mode refuses, a bad provider setting
        return False


def check_environment(env: Mapping[str, str]) -> str:
    """The DSN, or `Refused`: real mode without its own setting, or a DSN / environment that does not fit the mode."""
    real = run_mode(env) == REAL  # a bad value raises RunModeError
    if real and env.get(ENV_REAL) != "1":
        raise Refused(f"the unlock service is refused in real mode without {ENV_REAL}=1")
    if not real and env.get(ENV_REAL) == "1":
        raise Refused(f"{ENV_REAL}=1 is for real mode only")
    dsn = env.get(job.ENV_DSN)
    if not dsn:
        raise Refused(f"{job.ENV_DSN} is not set")
    if real:
        if env.get(ENV_REAL_CYCLES) != "1":
            raise Refused(f"{ENV_REAL}=1 needs real cycles to be on ({ENV_REAL_CYCLES}=1)")
        if _dbname(dsn) in (None, TEST_DB_NAME):
            raise Refused(f"{ENV_REAL}=1 needs a database URL that names a database other than {TEST_DB_NAME!r}")
        if not env.get(ENV_SIGNING_KEY):
            raise Refused(f"{ENV_SIGNING_KEY} is not set")
    elif reasons := dev_test_launch_reasons(env, job.ENV_DSN):
        raise Refused("the unlock service runs only on the dev / test database: " + "; ".join(reasons))
    return dsn


def _dbname(dsn: str) -> str | None:
    try:
        return conninfo.conninfo_to_dict(dsn).get("dbname")
    except DatabaseError:
        return None


def load_signing_key(env: Mapping[str, str]) -> ec.EllipticCurvePrivateKey:
    try:
        with open(env[ENV_SIGNING_KEY], "rb") as fh:
            key = serialization.load_pem_private_key(fh.read(), password=None)
    except (OSError, ValueError, TypeError):  # fixed text: never the file's content
        raise Refused("the signing key file cannot be read") from None
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.curve.name != window_sign.CURVE.name:
        raise Refused("the signing key file is not a P-256 key")
    return key


def check_registered(conn, key: ec.EllipticCurvePrivateKey) -> None:
    row = conn.execute("SELECT public_key FROM unlock_service_key").fetchone()
    if row is None or bytes(row[0]) != window_sign.public_bytes(key):
        raise Refused("the signing key is not the registered one: register it with --register")


def connect(env: Mapping[str, str]):
    """A checked surveys_aggregate connection. The database the server reports counts, not only the one the DSN names."""
    dsn = check_environment(env)
    conn = db_guard.connect(dsn, env, autocommit=True)
    try:
        database, role = conn.execute("SELECT current_database(), current_user").fetchone()
        if run_mode(env) == REAL:
            if database == TEST_DB_NAME or database != _dbname(dsn):
                raise Refused("the connected database is not the real database the URL names")
        elif database != TEST_DB_NAME:
            raise Refused(f"the unlock service runs only on the database {TEST_DB_NAME!r}")
        if role != job.ROLE:
            raise Refused(f"the unlock service must run as {job.ROLE}")
        protocol.check_db(conn)
        schema_check.check(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def log(message: str) -> None:
    print(message, flush=True)


def vacuum_answers(conn, cycle_id: str) -> bool | None:
    """VACUUM FULL of the answers table, so the pre-reshuffle row versions leave the table file, then the cycle's marker.
    False (no marker, try again) when the table was not rewritten (no right: PostgreSQL only warns) or when an open
    transaction, a running dump for one, made it keep old row versions. None (no marker either) when the server's report
    could not be read, so it is unknown whether old versions stayed. Outside a transaction (autocommit).

    A plain VACUUM goes first. VACUUM FULL also keeps what its OWN snapshot could still see, and that snapshot is held back by
    a writing transaction in any database of the server; a plain VACUUM looks at the transactions of this database only.
    What it has removed VACUUM FULL no longer finds, and VACUUM FULL's own report still decides.

    The count of kept versions is only in PostgreSQL's VERBOSE message, so the messages are switched to English first
    (a superuser, or the SET right migration 0102 grants where it can). Without that English line the answer is None."""
    notes: list[str] = []

    def note(diag) -> None:
        notes.append(f"{diag.message_primary} {diag.message_detail or ''}")

    def filenode():
        row = conn.execute("SELECT pg_relation_filenode('submission') AS n").fetchone()
        return row["n"] if isinstance(row, dict) else row[0]

    before = filenode()
    conn.add_notice_handler(note)
    try:
        conn.execute("SET lock_timeout = '10s'")
        try:
            conn.execute("SET lc_messages = 'C'")
        except errors.InsufficientPrivilege:
            pass  # the server's own language stays: a report that is not English reads as unknown
        conn.execute("VACUUM submission")
        conn.execute("VACUUM (FULL, VERBOSE) submission")
    finally:
        conn.remove_notice_handler(note)
        if not conn.broken:
            conn.execute("RESET lock_timeout")
            try:
                conn.execute("RESET lc_messages")
            except errors.InsufficientPrivilege:
                pass
    if filenode() == before:
        return False
    kept = re.findall(r"(\d+) dead row versions cannot be removed", " ".join(notes))
    if not kept:
        return None
    if any(int(n) for n in kept):
        return False
    conn.execute("INSERT INTO cycle_vacuumed (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cycle_id,))
    return True


class Service:
    """The state of one connection: the windows it holds the lock and the one-time key of."""

    def __init__(self, conn: Any, env: Mapping[str, str], *, k: int = 3,
                 third_wait: float = unlock_worker.THIRD_WAIT_SECONDS) -> None:
        self.conn, self.env, self.k, self.third_wait = conn, env, k, third_wait
        self.real = run_mode(env) == REAL  # then: real cycles only, signed window keys
        self.signing_key = load_signing_key(env) if self.real else None
        if self.real:
            check_registered(conn, self.signing_key)
        self.held: dict[str, dict] = {}  # window id -> cycle, private key, paraphraser, 3rd-holder deadline
        self.ignored: set[str] = set()  # a window another key took over: never fought for
        self._last: dict[str, str] = {}
        self._ai_ready = ai_ready(env)
        self._ai_said: float | None = None

    def _note(self, key: str, state: str) -> None:
        """One log line per change of state, not one per pass."""
        if self._last.get(key) != state:
            self._last[key] = state
            log(f"{key}: {state}")

    def _failed(self, key: str, exc: Exception) -> None:
        """One failing cycle never stops the pass; a dead connection does (the caller reconnects)."""
        if self.conn.broken:
            raise exc
        self._note(key, f"failed ({type(exc).__name__}), will retry")

    def _say_ai(self) -> None:
        """The web app cannot see this process's key: it refuses to launch a cycle with comments while this says no."""
        if self._ai_said is None or time.monotonic() - self._ai_said >= AI_STATUS_SECONDS:
            self.conn.execute("INSERT INTO ai_service_status (ready) VALUES (%s) ON CONFLICT (one) DO UPDATE "
                              "SET ready = excluded.ready, last_seen = now()", (self._ai_ready,))
            self._ai_said = time.monotonic()

    def run_once(self) -> None:
        if self.real:
            self._run_real_steps()
        else:
            self._run_test_steps()
        try:
            self._say_ai()
        except Exception as exc:
            self._failed("AI status", exc)
        try:  # trials older than 14 days go (0232); the web app does the same when it is asked for one
            with self.conn.transaction():
                db_guard.take_transition_lock(self.conn)
                self.conn.execute("SELECT purge_trial_cycles()")
        except Exception as exc:
            self._failed("old trials", exc)
        self._serve()

    def _run_real_steps(self) -> None:
        """Nothing here closes or cancels a cycle, and it abandons only what two people stopped (0350). The heartbeat
        row is for the opening page's alarm."""
        try:
            for cycle_id in lifecycle.carry_out_cancellations(self.conn):
                log(f"cycle {cycle_id}: stopped, answers destroyed")
        except Exception as exc:
            self._failed("stopped cycles", exc)
        check_registered(self.conn, self.signing_key)  # a re-registered key stops this process (Refused)
        self.conn.execute("INSERT INTO unlock_service_status (version) VALUES (%s) ON CONFLICT (one) DO UPDATE "
                          "SET version = excluded.version, last_seen = now()", (unlock_worker.image_identity(self.env),))

    def _run_test_steps(self) -> None:
        try:  # deadlines and cancellations first: a cancelled cycle must not be opened below
            for what, ids in lifecycle.run_pending(self.conn, self.env).items():
                for cycle_id in ids:
                    log(f"cycle {cycle_id}: {what}")
        except Exception as exc:
            self._failed("deadlines and cancellations", exc)
        try:
            for cycle_id in lifecycle.abandon_unopenable(self.conn):
                log(f"cycle {cycle_id}: can never be opened, abandoned")
        except Exception as exc:
            self._failed("abandon", exc)

    def _serve(self) -> None:
        for cycle_id in self._to_reshuffle():
            try:
                job.reshuffle(self.conn, cycle_id)
                self._note(f"cycle {cycle_id}", "answers reshuffled")
            except Exception as exc:
                self._failed(f"cycle {cycle_id}", exc)
        for cycle_id in self._to_vacuum() if self.real else []:
            try:
                done = vacuum_answers(self.conn, cycle_id)
                self._note(f"cycle {cycle_id} vacuum", "done" if done else VACUUM_UNKNOWN if done is None
                           else "old row versions still there, will retry")
            except Exception as exc:
                self._failed(f"cycle {cycle_id} vacuum", exc)
        for window_id, cycle_id in self._open_windows():
            if window_id not in self.held and window_id not in self.ignored:
                try:
                    self._take(window_id, cycle_id)
                except Exception as exc:
                    self._failed(f"window {window_id}", exc)
        for window_id in list(self.held):
            try:
                self._poll(window_id)
            except Exception as exc:
                self._failed(f"window {window_id}", exc)

    def _to_reshuffle(self) -> list[str]:
        return [str(r[0]) for r in self.conn.execute(
            "SELECT c.id FROM cycle c WHERE c.status = 'closed' AND (c.real_run = %s OR c.trial_owner IS NOT NULL) "
            "AND EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM cycle_reshuffled s WHERE s.cycle_id = c.id) " + (OPENABLE if self.real else "") +
            "AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)",
            (self.real,)).fetchall()]

    def _to_vacuum(self) -> list[str]:
        return [str(r[0]) for r in self.conn.execute(
            "SELECT c.id FROM cycle c WHERE c.status = 'closed' AND c.real_run "
            "AND EXISTS (SELECT 1 FROM cycle_reshuffled s WHERE s.cycle_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM cycle_vacuumed v WHERE v.cycle_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)").fetchall()]

    def _open_windows(self) -> list[tuple[str, str]]:
        return [(str(w), str(c)) for w, c in self.conn.execute(
            "SELECT w.id, w.cycle_id FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id "
            "WHERE w.status = 'open' AND w.expires_at > now() AND (c.trial_owner IS NOT NULL OR (c.real_run = %s "
            + (OPENABLE + "AND EXISTS (SELECT 1 FROM cycle_vacuumed v WHERE v.cycle_id = c.id) " if self.real else "") + ")) "
            "ORDER BY w.opened_at", (self.real,)).fetchall()]

    def _signer(self, cycle_id: str, window_id: str, public_key: bytes, expires: int) -> bytes:
        return window_sign.sign(self.signing_key, window_sign.message(
            cycle_id, window_id, public_key, expires, unlock_worker.image_identity(self.env)))

    def _take(self, window_id: str, cycle_id: str) -> None:
        if not unlock_worker.claim(self.conn, window_id):
            self._note(f"window {window_id}", "served by another worker")
            return
        try:
            how = job.ai_for_cycle(self.conn, cycle_id, self.env)
            paraphraser = unlock_worker.paraphraser_from_env(
                self.env, job.real_data_for(self.conn, cycle_id, self.env),
                **how)
            if self.real:  # before the holders are asked: without the report key the run would only spend their shares
                report_seal.job_public_key(self.conn)
            private_raw, _ = unlock_worker.start(self.conn, window_id, unlock_worker.image_identity(self.env),
                                                 self._signer if self.real else None)
            signature = self.conn.execute("SELECT worker_signature FROM unlock_window WHERE id = %s",
                                          (window_id,)).fetchone()[0]
        except BaseException:
            if not self.conn.broken:
                unlock_worker.release(self.conn, window_id)
            raise
        if paraphraser is not None:  # a long AI run must not look like a stuck service
            paraphraser.progress = lambda: beat(heartbeat_path(self.env))
        self.held[window_id] = {"cycle": cycle_id, "key": private_raw, "paraphraser": paraphraser, "deadline": None,
                                "signature": None if signature is None else bytes(signature)}
        self._note(f"window {window_id}", f"key published (cycle {cycle_id})")

    def _poll(self, window_id: str) -> None:
        w = self.held[window_id]
        if self.real:
            if self.conn.execute("SELECT 1 FROM cycle c WHERE c.id = %s " + OPENABLE, (w["cycle"],)).fetchone() is None:
                self._note(f"window {window_id}", "the cycle can no longer be opened, key withdrawn")
                self._withdraw(window_id)
                return
            if self._close_if_replaced(window_id):
                return
        state = unlock_worker.poll_once(self.conn, window_id, w["key"], k=self.k, paraphraser=w["paraphraser"],
                                        wait_third=w["deadline"] is None or time.monotonic() < w["deadline"])
        if state == "two":  # U7: give a 3rd holder a short while, then run with the 2
            if w["deadline"] is None:
                w["deadline"] = time.monotonic() + self.third_wait
            state = "waiting"
        self._note(f"window {window_id}", state)
        if state == "waiting":
            return
        if state == "replaced" and self.real and self._close_if_replaced(window_id):
            return
        if state == "replaced":
            self.ignored.add(window_id)
        del self.held[window_id]
        unlock_worker.release(self.conn, window_id)

    def _close_if_replaced(self, window_id: str) -> bool:
        """Real windows: this process holds the window's lock, so a key or signature it did not write was planted. The
        window ends as refused (shares deleted, red on the opening page); the admin opens a new one."""
        w = self.held[window_id]
        with self.conn.transaction():
            row = self.conn.execute("SELECT status, worker_public_key, worker_signature FROM unlock_window "
                                    "WHERE id = %s FOR UPDATE", (window_id,)).fetchone()
            if row is None or row[0] != "open":
                return False  # poll_once handles a finished window
            if (row[1] is not None and bytes(row[1]) == unlock_worker._public_of(w["key"])
                    and row[2] is not None and bytes(row[2]) == w["signature"]):
                return False
            unlock_worker._finish(self.conn, window_id, w["cycle"], "refused", REPLACED_MESSAGE,
                                  "window key replaced, window closed")
        self._note(f"window {window_id}", "key replaced, window closed")
        del self.held[window_id]
        unlock_worker.release(self.conn, window_id)
        return True

    def _withdraw(self, window_id: str) -> None:
        w = self.held[window_id]
        try:
            with self.conn.transaction():
                row = self.conn.execute(
                    "SELECT worker_public_key FROM unlock_window WHERE id = %s AND status = 'open' FOR UPDATE",
                    (window_id,)).fetchone()
                if row and row[0] is not None and bytes(row[0]) == unlock_worker._public_of(w["key"]):
                    self.conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
                    self.conn.execute("UPDATE unlock_window SET worker_public_key = NULL, worker_fingerprint = NULL, "
                                      "worker_signature = NULL WHERE id = %s", (window_id,))
            unlock_worker.release(self.conn, window_id)
        except Exception as exc:
            log(f"window {window_id}: not withdrawn ({type(exc).__name__})")
        del self.held[window_id]

    def shutdown(self) -> None:
        """Clean stop: the keys die with the process, so withdraw their public halves and the shares sealed to them."""
        for window_id in list(self.held):
            self._withdraw(window_id)


def heartbeat_path(env: Mapping[str, str]) -> str:
    return env.get(ENV_HEARTBEAT) or os.path.join(tempfile.gettempdir(), "veilback_unlock_service.heartbeat")


def beat(path: str) -> None:
    with open(path, "w", encoding="ascii") as fh:
        fh.write(str(int(time.time())))


def healthy(path: str, max_age: float) -> bool:
    try:
        return time.time() - os.path.getmtime(path) <= max_age
    except OSError:
        return False


def serve(env: Mapping[str, str], stop: threading.Event, *, poll: float = DEFAULT_POLL_SECONDS, **service_args: Any) -> None:
    """Passes until `stop` is set. A lost database reconnects (the advisory locks and keys start over); a wrong one raises."""
    service: Service | None = None
    try:
        while not stop.is_set():
            try:
                if service is None:
                    service = Service(connect(env), env, **service_args)
                    log("connected")
                service.run_once()
                beat(heartbeat_path(env))
            except (Refused, db_guard.WrongDatabase, protocol.ProtocolNamespaceError):
                raise
            except Exception as exc:  # never the cause chain: it could carry content
                log(f"pass failed ({type(exc).__name__}), reconnecting")
                if service is not None:
                    service.conn.close()
                    service = None
            stop.wait(poll)
    finally:
        if service is not None:
            service.shutdown()
            service.conn.close()


def make_key(path: str) -> str:
    """A new signing key in `path` (must not exist; mode 0600). Returns the fingerprint."""
    key = ec.generate_private_key(window_sign.CURVE)
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(pem)
    return window_sign.fingerprint(window_sign.public_bytes(key))


def _owner_connect(env: Mapping[str, str]):
    if not env.get(ENV_OWNER):
        raise Refused(f"{ENV_OWNER} is not set")
    conn = db_guard.connect(env[ENV_OWNER], env, autocommit=True)
    apply_migrations.check_owner_role(conn, env)
    return conn


def register_key(env: Mapping[str, str], path: str) -> str:
    """The public half of the key in `path` becomes the registered service key. Owner only."""
    public = window_sign.public_bytes(load_signing_key({ENV_SIGNING_KEY: path}))
    with _owner_connect(env) as conn:
        conn.execute("INSERT INTO unlock_service_key (public_key) VALUES (%s) ON CONFLICT (one) DO UPDATE "
                     "SET public_key = excluded.public_key, registered_at = now()", (public,))
    return window_sign.fingerprint(public)


def owner_vacuum(env: Mapping[str, str], cycle_id: str) -> bool | None:
    with _owner_connect(env) as conn:
        if conn.execute("SELECT 1 FROM cycle_reshuffled WHERE cycle_id = %s", (cycle_id,)).fetchone() is None:
            raise Refused("the cycle is not reshuffled yet")
        return vacuum_answers(conn, cycle_id)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--healthcheck", action="store_true", help="exit 0 when the last pass is recent")
    ap.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_SECONDS)
    ap.add_argument("--make-key", metavar="FILE", help="create a new signing key file, print its fingerprint")
    ap.add_argument("--register", metavar="FILE", help="register the public half of this signing key (database owner)")
    ap.add_argument("--vacuum", metavar="CYCLE", help="PostgreSQL < 17: vacuum and mark one reshuffled cycle (owner)")
    args = ap.parse_args(argv)
    if args.make_key or args.register or args.vacuum:
        try:
            if args.vacuum:
                done = owner_vacuum(os.environ, str(uuid.UUID(args.vacuum)))
                print("vacuumed and recorded" if done else VACUUM_UNKNOWN if done is None
                      else "old row versions are still there: run it again later")
                return 0 if done else 1
            fp = make_key(args.make_key) if args.make_key else register_key(os.environ, args.register)
        except Exception as exc:
            text = str(exc) if isinstance(exc, (Refused, db_guard.WrongDatabase)) else type(exc).__name__
            print(f"unlock_service: {text}", file=sys.stderr)
            return 2
        print("service key fingerprint (give it to the key holders outside the application):")
        print(window_sign.display(fp))
        print("full: " + fp)
        return 0
    if args.healthcheck:
        return 0 if healthy(heartbeat_path(os.environ), args.max_age) else 1
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    try:
        check_environment(os.environ)
        serve(os.environ, stop, poll=float(os.environ.get(ENV_POLL) or DEFAULT_POLL_SECONDS))
    except Exception as exc:
        text = str(exc) if isinstance(exc, (Refused, db_guard.WrongDatabase)) else type(exc).__name__
        print(f"unlock_service refused: {text}", file=sys.stderr)
        return 2
    log("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
