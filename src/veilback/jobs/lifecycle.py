"""Cycle close (RULES C5) and abandon (C4). Each is one transaction; any error rolls it all back.

close_cycle runs as surveys_web (launched -> closed, signing private keys deleted in the same step).
abandon_cycle runs as surveys_aggregate (closed -> abandoned, final): the J5 deletes with no report, the
counts published, and an audit row. No UI yet.

    python -m veilback.jobs.lifecycle --abandon <cycle uuid> --operator <work email>

is the operator's confirmation for a REAL cycle that can never be opened because two of its holders are gone from the
directory: the unlock worker only reports such a cycle and leaves it closed. The answers are destroyed unread, for good.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from typing import Sequence

if __name__ == "__main__":  # run as a file (`python veilback/jobs/x.py --help`): repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psycopg

from veilback.core import db_guard, protocol, schema_check
from veilback.core.run_mode import REAL, run_mode
from veilback.jobs import pulse_aggregate_destroy as pulse_job
from veilback.jobs.aggregate_destroy import ENV_DSN, destroy_cycle_data, set_published_counts, spent_count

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
        spent = spent_count(conn, cycle_id)  # before the tokens go
        destroyed = destroy_cycle_data(conn, cycle_id)
        # published as answers, one per spent permit: further versions of a changed answer are not counted
        destroyed = min(destroyed, spent) or destroyed
        if conn.execute("SELECT cycle_stopped(%s)", (cycle_id,)).fetchone()[0]:
            destroyed = 0  # 0350: a cycle two people stopped: no number of its answers is published or returned
        elif row[1] == "pulse":  # pulse rule P16: issued from the pulse roster (before it goes), then the roster goes
            pulse_job._publish_counts(conn, cycle_id, destroyed, 0, destroyed)
            conn.execute("SELECT pulse_destroy_roster(%s)", (cycle_id,))
        else:
            set_published_counts(conn, cycle_id, destroyed, 0, destroyed)
        if reason is not None:  # C4: the published counts say why
            conn.execute("UPDATE published_counts SET abandon_reason = %s WHERE cycle_id = %s", (reason, cycle_id))
        conn.execute("SELECT abandon_cycle_finish(%s, %s, %s)", (cycle_id, actor, holder))  # status + audit, last
    return {"received": destroyed, "rejected": 0, "destroyed": destroyed}


SYSTEM_ACTOR = "system:holders"  # the audit actor of an abandon nobody confirmed
LEFT = "holders_left"  # the `unopenable_cycles()` reason that is a guess from the directory copy, not a holder's own report


def abandon_unopenable(conn: psycopg.Connection) -> dict[str, dict[str, int]]:
    """C4, K14, U3-L: abandon every closed, not yet aggregated cycle that can never be opened: two holders reported a leak
    (the answers are destroyed unread) or two named holders are gone from the directory. The second ground never touches a
    REAL cycle (`awaiting_operator`): a wrong directory copy would destroy real answers. The list comes from the definer
    function `unopenable_cycles()` (migrations 0029, 0059). Runs as surveys_aggregate; one transaction per cycle. Returns
    {cycle id: published counts}. Called by `unlock_worker.main` at start."""
    with conn.transaction():
        found = _unopenable(conn)
    return {c: _abandon(conn, c, SYSTEM_ACTOR, holder, reason) for c, reason, holder, held in found if not held}


def _unopenable(conn: psycopg.Connection) -> list[tuple[str, str, str, bool]]:
    """(cycle id, reason, holder, held): `held` = a real cycle whose holders appear gone, which only an operator abandons."""
    return [(str(c), reason, holder, real and reason == LEFT) for c, reason, holder, real in conn.execute(
        "SELECT u.cycle_id, u.reason, u.holder, c.real_run FROM unopenable_cycles() u JOIN cycle c ON c.id = u.cycle_id").fetchall()]


def awaiting_operator(conn: psycopg.Connection) -> list[str]:
    """The real cycles that stay closed until a named operator confirms their abandon. Reads only."""
    with conn.transaction():
        return [c for c, _, _, held in _unopenable(conn) if held]


def abandon_confirmed(conn: psycopg.Connection, cycle_id: str, *, operator: str) -> dict[str, int]:
    """The operator's confirmation for ONE real cycle whose holders are gone. The state is read again under the transition lock,
    so a cycle whose holders are back in the directory is refused. `operator` becomes the audit actor; this function checks
    only its shape (whoever holds the job's database credential states the name)."""
    cycle_id = str(uuid.UUID(cycle_id))
    operator = validate_identity(operator, "operator")
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        holder = next((h for c, _, h, held in _unopenable(conn) if held and c == cycle_id), None)
        if holder is None:
            raise LifecycleError("this cycle is not a real one waiting for an operator's confirmation, nothing changed")
        return _abandon(conn, cycle_id, operator, holder, LEFT)


CANCEL_HOLDER = "system:cancel"  # the audit's second name of a cancel: the request itself is the confirmation


def close_due(conn: psycopg.Connection) -> list[str]:
    """Close every test cycle and wave whose deadline passed (C5: signing keys deleted in the same step). The definer
    function of migration 0076 does the two writes of `close_cycle`; this role has no UPDATE on a cycle. One
    transaction each; one failure never stops the rest. Returns the closed ids."""
    closed = []
    for (cycle_id,) in conn.execute("SELECT due_cycles()").fetchall():
        try:
            with conn.transaction():
                db_guard.take_transition_lock(conn)
                if conn.execute("SELECT close_due_cycle(%s)", (cycle_id,)).fetchone()[0]:
                    closed.append(str(cycle_id))
        except Exception as exc:
            if conn.broken:
                raise
            print(f"cycle {cycle_id}: not closed ({type(exc).__name__}), will retry", flush=True)
    return closed


def carry_out_cancellations(conn: psycopg.Connection) -> list[str]:
    """Abandon every test cycle an administrator cancelled and every real cycle two people stopped (0350): the answers
    are destroyed unread, with the reason 'cancelled' (counts only for a test cycle). A cycle whose relay close flush is
    not done yet waits. Returns the abandoned ids."""
    done = []
    for cycle_id, actor in conn.execute("SELECT cycle_id, actor FROM pending_cycle_cancellations()").fetchall():
        try:
            _abandon(conn, str(cycle_id), actor, CANCEL_HOLDER, "cancelled")
            done.append(str(cycle_id))
        except Exception as exc:
            if conn.broken:
                raise
            print(f"cycle {cycle_id}: not cancelled ({type(exc).__name__}), will retry", flush=True)
    return done


def run_pending(conn: psycopg.Connection, env=None) -> dict[str, list[str]]:
    """The step of the test / dev loop service: deadlines first, then cancellations. `conn` = an autocommit
    surveys_aggregate connection. Refused in real mode, where only people close and nothing is cancelled."""
    if run_mode(os.environ if env is None else env) == REAL:
        raise LifecycleError("not available in real mode")
    return {"closed": close_due(conn), "cancelled": carry_out_cancellations(conn)}


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Abandon one real cycle whose key holders are gone, or carry out the "
                                             "stops two people confirmed (final, answers destroyed unread).")
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--abandon", type=uuid.UUID, metavar="CYCLE", help="the cycle's id, as the unlock worker printed it")
    what.add_argument("--cancellations", action="store_true", help="destroy the answers of the confirmed stops")
    ap.add_argument("--operator", help="your work email, stored in the audit log (with --abandon)")
    args = ap.parse_args(argv)
    if args.abandon and not args.operator:
        ap.error("--abandon needs --operator")
    dsn = os.environ.get(ENV_DSN)
    if not dsn:
        print("the surveys_aggregate connection env var is not set", file=sys.stderr)
        return 2
    try:
        with db_guard.connect(dsn, autocommit=True) as conn:
            protocol.check_db(conn)  # refuses to run when the database namespace differs from the configured one
            schema_check.check(conn)
            if args.cancellations:
                counts = {"cancelled": carry_out_cancellations(conn)}
            else:
                counts = abandon_confirmed(conn, str(args.abandon), operator=args.operator)
    except LifecycleError as exc:  # our own fixed texts
        print(f"refused: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # never print the cause chain
        print(f"lifecycle failed: {type(exc).__name__}", file=sys.stderr)
        return 1
    print(json.dumps(counts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
