"""Shared database guards for every engine connection and every cycle state change.

1. Target identity: right after connecting, `current_database()` must equal env SURVEYS_EXPECTED_DB. An unset
   value refuses, unless SURVEYS_TEST_MODE=1. Nothing is read or written before this check passes.
2. Transition lock: every cycle status change takes `pg_advisory_xact_lock(TRANSITION_LOCK_KEY)` inside its own
   transaction, so an operator tool holding the same lock on a session (a backup guard around a dump) serializes
   with launch, close, abandon, release and the aggregation run.
"""

from __future__ import annotations

import os
from typing import Any, Mapping

ENV_EXPECTED_DB = "SURVEYS_EXPECTED_DB"
ENV_TEST_MODE = "SURVEYS_TEST_MODE"
TRANSITION_LOCK_KEY = 715360101
TRANSITION_LOCK_WAIT_MS = 10_000  # fail fast instead of hanging a web request behind a long dump


class WrongDatabase(RuntimeError):
    """The connection does not point at the configured surveys database. The message carries no DSN."""


def _first(row: Any) -> Any:
    return next(iter(row.values())) if isinstance(row, dict) else row[0]


def check_target(conn: Any, env: Mapping[str, str] | None = None) -> None:
    """Refuse (raise WrongDatabase) unless the connected database is the expected one."""
    env = os.environ if env is None else env
    expected = (env.get(ENV_EXPECTED_DB) or "").strip()
    if not expected:
        if env.get(ENV_TEST_MODE) == "1":
            return
        raise WrongDatabase(f"{ENV_EXPECTED_DB} is not set: refusing to use this database")
    actual = _first(conn.execute("SELECT current_database()").fetchone())
    if actual != expected:
        raise WrongDatabase(f"connected to database {actual!r}, expected {expected!r}: refusing")


def connect(dsn: str, env: Mapping[str, str] | None = None, **kwargs: Any):
    """psycopg.connect + check_target; the connection is closed again when the check fails."""
    import psycopg
    conn = psycopg.connect(dsn, **kwargs)
    try:
        check_target(conn, env)
    except BaseException:
        conn.close()
        raise
    return conn


def take_transition_lock(conn: Any) -> None:
    """Call first inside the transaction of a cycle status change. Blocks at most TRANSITION_LOCK_WAIT_MS, then the
    database raises lock_not_available and the transaction rolls back with nothing changed."""
    conn.execute("SELECT set_config('lock_timeout', %s, true)", (str(TRANSITION_LOCK_WAIT_MS),))
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (TRANSITION_LOCK_KEY,))
    conn.execute("SELECT set_config('lock_timeout', '0', true)")  # later row locks of the transaction wait as before
