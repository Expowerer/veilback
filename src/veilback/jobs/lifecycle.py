"""Cycle close (RULES C5) and abandon (C4). Each is one transaction; any error rolls it all back.

close_cycle runs as surveys_web (launched -> closed, signing private keys deleted in the same step).
abandon_cycle runs as surveys_aggregate (closed -> abandoned, final): the J5 deletes with no report, the
counts published, and an audit row. No UI yet.
"""

from __future__ import annotations

import re
import uuid

import psycopg

from veilback.core import db_guard
from veilback.jobs import pulse_aggregate_destroy as pulse_job
from veilback.jobs.aggregate_destroy import destroy_cycle_data, set_published_counts

WEB_ROLE = "surveys_web"
ABANDON_ROLE = "surveys_aggregate"
_IDENTITY = re.compile(r"^[^@\s]+@[^@\s]+$")


class LifecycleError(RuntimeError):
    """A refused or failed lifecycle step. Messages carry no key material."""


def _current_user(conn: psycopg.Connection) -> str:
    return conn.execute("SELECT current_user").fetchone()[0]


def validate_identity(value: str, what: str) -> str:
    """An identity is a work email, lower-cased. Anything else is refused."""
    v = (value or "").strip().lower()
    if not _IDENTITY.match(v):
        raise LifecycleError(f"{what} must be a work email")
    return v


def close_cycle(conn: psycopg.Connection, cycle_id: str) -> None:
    """C5: launched -> closed and every signing private key deleted, in one transaction."""
    cycle_id = str(uuid.UUID(cycle_id))
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        if _current_user(conn) != WEB_ROLE:
            raise LifecycleError(f"must run as {WEB_ROLE}")
        moved = conn.execute(
            "UPDATE cycle SET status = 'closed' WHERE id = %s AND status = 'launched'", (cycle_id,)).rowcount
        if moved != 1:
            raise LifecycleError("cycle is not launched")
        conn.execute("UPDATE cycle_role_key SET sign_private_key_enc = NULL WHERE cycle_id = %s", (cycle_id,))


def abandon_cycle(conn: psycopg.Connection, cycle_id: str, *, admin: str, holder: str) -> dict[str, int]:
    """C4: closed -> abandoned (final). `admin` is the confirming surveys_admin and `holder` the one named
    key holder. Holders are not built yet (K2-K4), so both are validated identity parameters only: this
    function does not check that `admin` holds the surveys_admin grant or that `holder` is one of the
    cycle's 3 holders. The caller (a later screen) must. Runs the J5 deletes with no report, publishes the
    counts (every deleted submission counts as received and destroyed; none is read, so none is rejected)
    and writes the audit row. Returns the published counts."""
    cycle_id = str(uuid.UUID(cycle_id))
    admin = validate_identity(admin, "admin")
    holder = validate_identity(holder, "holder")
    if admin == holder:
        raise LifecycleError("admin and holder must be two different people")
    return _abandon(conn, cycle_id, admin, holder, None)


def _abandon(conn: psycopg.Connection, cycle_id: str, actor: str, holder: str, reason: str | None) -> dict[str, int]:
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        if _current_user(conn) != ABANDON_ROLE:
            raise LifecycleError(f"must run as {ABANDON_ROLE}")
        row = conn.execute("SELECT status, kind FROM cycle WHERE id = %s", (cycle_id,)).fetchone()
        if row is None or row[0] != "closed":
            raise LifecycleError("cycle is not closed")
        destroyed = destroy_cycle_data(conn, cycle_id)
        if row[1] == "pulse":  # pulse rule P16: issued from the pulse roster (before it goes), then the roster goes
            pulse_job._publish_counts(conn, cycle_id, destroyed, 0, destroyed)
            conn.execute("SELECT pulse_destroy_roster(%s)", (cycle_id,))
        else:
            set_published_counts(conn, cycle_id, destroyed, 0, destroyed)
        if reason is not None:  # C4: the published counts say why
            conn.execute("UPDATE published_counts SET abandon_reason = %s WHERE cycle_id = %s", (reason, cycle_id))
        conn.execute("SELECT abandon_cycle_finish(%s, %s, %s)", (cycle_id, actor, holder))  # status + audit, last
    return {"received": destroyed, "rejected": 0, "destroyed": destroyed}


SYSTEM_ACTOR = "system:holders"  # the audit actor of an abandon nobody confirmed


def abandon_unopenable(conn: psycopg.Connection) -> dict[str, dict[str, int]]:
    """C4, K14, U3-L: abandon every closed, not yet aggregated cycle that can never be opened: two holders reported a leak
    (the answers are destroyed unread) or two named holders are gone from the directory. The list comes from the definer
    function `unopenable_cycles()` (migration 0029). Runs as surveys_aggregate; one transaction per cycle. Returns
    {cycle id: published counts}. Called by `unlock_worker.main` at start."""
    with conn.transaction():
        found = conn.execute("SELECT cycle_id, reason, holder FROM unopenable_cycles()").fetchall()
    return {str(c): _abandon(conn, str(c), SYSTEM_ACTOR, holder, reason) for c, reason, holder in found}
