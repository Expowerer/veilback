"""Unlock service (test / dev only): does the two operator steps between a closed cycle and its results. Not security audited.

    SURVEYS_AGGREGATE_DATABASE_URL=postgresql://surveys_aggregate@host/surveys_dev SURVEYS_RUN_MODE=dev \\
        SURVEYS_EXPECTED_DB=surveys_dev python -m veilback.jobs.unlock_service
    python -m veilback.jobs.unlock_service --healthcheck      # exit 0 when the last pass is recent; no network

Every pass: abandon the cycles that can never be opened (as the worker does at start), reshuffle every closed, flushed and not yet
reshuffled cycle or wave (`aggregate_destroy.reshuffle`), and serve every open unlock window with the worker logic of
`unlock_worker` (`start`, `poll_once`). One advisory lock per window, held on this process's connection, keeps a second service
or a hand-started worker off it. The one-time keys live only in this process's memory; a clean stop withdraws the public halves
and deletes the shares sent to them. Holders still confirm in the browser: nothing here opens a share it was not sent.

It refuses to start in real mode (a real cycle's window key comes from a worker the operator starts and vouches for, rule U2) and
on any database but `surveys_dev`; cycles launched as real are never touched. Logs carry ids and states only.
"""

from __future__ import annotations

import argparse
import os
import signal
import sys
import tempfile
import threading
import time
from typing import Any, Mapping, Sequence

if __name__ == "__main__":  # run as a file: repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from veilback.core import db_guard, protocol  # noqa: E402
from veilback.core.run_mode import REAL, run_mode  # noqa: E402
from veilback.jobs import aggregate_destroy as job  # noqa: E402
from veilback.jobs import lifecycle, unlock_worker  # noqa: E402
from veilback.web.settings import TEST_DB_NAME, dev_test_launch_reasons  # noqa: E402

ENV_HEARTBEAT = "SURVEYS_UNLOCK_HEARTBEAT"  # default <tmp>/veilback_unlock_service.heartbeat
ENV_POLL = "SURVEYS_UNLOCK_POLL_SECONDS"
DEFAULT_POLL_SECONDS = 3.0
DEFAULT_MAX_AGE_SECONDS = 900.0  # one pass can hold a whole aggregation (with AI calls), so the limit is generous


class Refused(RuntimeError):
    """The service must not run here. Fixed texts, no DSN."""


def check_environment(env: Mapping[str, str]) -> str:
    """The DSN, or `Refused`: real mode, or a DSN / environment that is not the dev / test database."""
    if run_mode(env) == REAL:  # a bad value raises RunModeError
        raise Refused("the unlock service is refused in real mode")
    dsn = env.get(job.ENV_DSN)
    if not dsn:
        raise Refused(f"{job.ENV_DSN} is not set")
    if reasons := dev_test_launch_reasons(env, job.ENV_DSN):
        raise Refused("the unlock service runs only on the dev / test database: " + "; ".join(reasons))
    return dsn


def connect(env: Mapping[str, str]):
    """A checked surveys_aggregate connection. The database the server reports counts, not only the one the DSN names."""
    conn = db_guard.connect(check_environment(env), env, autocommit=True)
    try:
        database, role = conn.execute("SELECT current_database(), current_user").fetchone()
        if database != TEST_DB_NAME:
            raise Refused(f"the unlock service runs only on the database {TEST_DB_NAME!r}")
        if role != job.ROLE:
            raise Refused(f"the unlock service must run as {job.ROLE}")
        protocol.check_db(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def log(message: str) -> None:
    print(message, flush=True)


class Service:
    """The state of one connection: the windows it holds the lock and the one-time key of."""

    def __init__(self, conn: Any, env: Mapping[str, str], *, k: int = 3,
                 third_wait: float = unlock_worker.THIRD_WAIT_SECONDS) -> None:
        self.conn, self.env, self.k, self.third_wait = conn, env, k, third_wait
        self.held: dict[str, dict] = {}  # window id -> cycle, private key, paraphraser, 3rd-holder deadline
        self.ignored: set[str] = set()  # a window another key took over: never fought for
        self._last: dict[str, str] = {}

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

    def run_once(self) -> None:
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
        for cycle_id in self._to_reshuffle():
            try:
                job.reshuffle(self.conn, cycle_id)
                self._note(f"cycle {cycle_id}", "answers reshuffled")
            except Exception as exc:
                self._failed(f"cycle {cycle_id}", exc)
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
            "SELECT c.id FROM cycle c WHERE c.status = 'closed' AND NOT c.real_run "
            "AND EXISTS (SELECT 1 FROM cycle_flushed f WHERE f.cycle_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM cycle_reshuffled s WHERE s.cycle_id = c.id) "
            "AND NOT EXISTS (SELECT 1 FROM published_counts p WHERE p.cycle_id = c.id AND p.destroyed > 0)").fetchall()]

    def _open_windows(self) -> list[tuple[str, str]]:
        return [(str(w), str(c)) for w, c in self.conn.execute(
            "SELECT w.id, w.cycle_id FROM unlock_window w JOIN cycle c ON c.id = w.cycle_id "
            "WHERE w.status = 'open' AND w.expires_at > now() AND NOT c.real_run ORDER BY w.opened_at").fetchall()]

    def _take(self, window_id: str, cycle_id: str) -> None:
        if not unlock_worker.claim(self.conn, window_id):
            self._note(f"window {window_id}", "served by another worker")
            return
        try:
            paraphraser = unlock_worker.paraphraser_from_env(
                self.env, job.real_data_for(self.conn, cycle_id, self.env))
            private_raw, _ = unlock_worker.start(self.conn, window_id, unlock_worker.image_identity(self.env))
        except BaseException:
            if not self.conn.broken:
                unlock_worker.release(self.conn, window_id)
            raise
        if paraphraser is not None:  # a long AI run must not look like a stuck service
            paraphraser.progress = lambda: beat(heartbeat_path(self.env))
        self.held[window_id] = {"cycle": cycle_id, "key": private_raw, "paraphraser": paraphraser, "deadline": None}
        self._note(f"window {window_id}", f"key published (cycle {cycle_id})")

    def _poll(self, window_id: str) -> None:
        w = self.held[window_id]
        state = unlock_worker.poll_once(self.conn, window_id, w["key"], k=self.k, paraphraser=w["paraphraser"],
                                        wait_third=w["deadline"] is None or time.monotonic() < w["deadline"])
        if state == "two":  # U7: give a 3rd holder a short while, then run with the 2
            if w["deadline"] is None:
                w["deadline"] = time.monotonic() + self.third_wait
            state = "waiting"
        self._note(f"window {window_id}", state)
        if state == "waiting":
            return
        if state == "replaced":
            self.ignored.add(window_id)
        del self.held[window_id]
        unlock_worker.release(self.conn, window_id)

    def shutdown(self) -> None:
        """Clean stop: the keys die with the process, so withdraw their public halves and the shares sealed to them."""
        for window_id, w in list(self.held.items()):
            try:
                with self.conn.transaction():
                    row = self.conn.execute(
                        "SELECT worker_public_key FROM unlock_window WHERE id = %s AND status = 'open' FOR UPDATE",
                        (window_id,)).fetchone()
                    if row and row[0] is not None and bytes(row[0]) == unlock_worker._public_of(w["key"]):
                        self.conn.execute("DELETE FROM unlock_share WHERE window_id = %s", (window_id,))
                        self.conn.execute("UPDATE unlock_window SET worker_public_key = NULL, worker_fingerprint = NULL "
                                          "WHERE id = %s", (window_id,))
                unlock_worker.release(self.conn, window_id)
            except Exception as exc:
                log(f"window {window_id}: not withdrawn ({type(exc).__name__})")
            del self.held[window_id]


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


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--healthcheck", action="store_true", help="exit 0 when the last pass is recent")
    ap.add_argument("--max-age", type=float, default=DEFAULT_MAX_AGE_SECONDS)
    args = ap.parse_args(argv)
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
