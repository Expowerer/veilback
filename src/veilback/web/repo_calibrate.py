"""SQL of calibration and release (RULES V). Runs as `surveys_web`. Every write is one transaction that first locks the
cycle row and needs it `closed`; migration 0019 repeats those guards in the database. Audit `detail` is a count, never a
name or an answer."""
from veilback.core import db_guard
from veilback.web import report_seal
from veilback.web.repo_report import OPEN_REPORT


class NotClosed(Exception):
    """The cycle is not `closed` (or not there): nothing was changed."""


class ReasonNeeded(NotClosed):
    """A released report's item came without a reason (V3): the form was read before another person released the report.
    A kind of NotClosed, so the screen answers 409 and nothing is saved."""


class NotChecked(NotClosed):
    """HR has not marked the report as checked (0120): it is not opened to the person."""


class NotAggregated(Exception):
    """The cycle has no reports or its raw answers are not destroyed yet (V4): nothing was changed."""


def lock_closed(conn, cycle_id, statuses=("closed",)):
    row = conn.execute("SELECT name, status, real_run, access_closed_at, report_check FROM cycle WHERE id = %s FOR UPDATE",
                       (cycle_id,)).fetchone()
    if row is None or row["status"] not in statuses or row["access_closed_at"]:  # closed access: no write on its reports
        raise NotClosed()
    return row


def audit(conn, cycle_id, action, actor, detail):
    conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, %s, %s)",
                 (cycle_id, action, actor, detail))


def get_cycle(conn, cycle_id):
    return conn.execute("SELECT id, name, status, kind, owner_rules, real_run, report_check, EXISTS (SELECT 1 FROM cycle_cancel_request q "
                        "WHERE q.cycle_id = cycle.id) AS cancelling FROM cycle WHERE id = %s AND access_closed_at IS NULL",
                        (cycle_id,)).fetchone()


def list_state(conn, cycle_id):
    """reviewee -> {calibrated, calibration_reason, released_at, acknowledged_at, payload}."""
    rows = conn.execute("SELECT r.reviewee, r.calibrated, r.calibration_reason, r.released_at, r.acknowledged_at, r.payload "
                        "FROM report r WHERE r.cycle_id = %s AND " + OPEN_REPORT, (cycle_id,)).fetchall()
    if not rows:
        return {}
    seal = report_seal.for_cycle(conn, cycle_id)
    return {r["reviewee"]: seal.open_row(r, r["reviewee"]) for r in rows}


def save_calibration(conn, cycle_id, actor, items) -> int:
    """items = [(reviewee, calibrated or None, reason or None)] with the V2 checks already done. An unreleased report is
    updated in place; a RELEASED one is frozen (V3): its old version is archived in `report_version` and
    the report becomes version + 1, both done by the database trigger (0031; web cannot write either itself). Returns how many reports differ from before.
    A `released` cycle accepts only that correction path (recalibration after publication; the trigger allows it from 0051).
    Whether a report is released is read again under the cycle lock (a release takes the same lock): an item of a released
    report without a reason refuses the whole save (ReasonNeeded)."""
    with conn.transaction():
        cycle = lock_closed(conn, cycle_id, ("closed", "released"))
        if cycle.get("real_run"):  # the screens refuse it first
            raise NotClosed()
        status = cycle["status"]
        bare = [reviewee for reviewee, _, reason in items if not (reason or "").strip()]
        if bare and conn.execute("SELECT 1 FROM report WHERE cycle_id = %s AND reviewee = ANY(%s) AND released_at IS NOT NULL "
                                 "LIMIT 1", (cycle_id, bare)).fetchone():
            raise ReasonNeeded()
        changed = corrected = 0
        seal = None
        for reviewee, value, reason in items:
            row = conn.execute("SELECT calibrated, calibration_reason, released_at FROM report "
                               "WHERE cycle_id = %s AND reviewee = %s", (cycle_id, reviewee)).fetchone()
            # in a `released` cycle only a released report is corrected
            if row is None or (row["released_at"] is None and status != "closed"):
                continue
            seal = seal or report_seal.for_cycle(conn, cycle_id)
            # the stored values are ciphertext, different on every write: "did it change" is decided here
            value = None if value is None else report_seal.score(value)
            if value is not None and not (reason or "").strip():
                raise ValueError("a calibrated score needs a reason")
            if (seal.open(reviewee, "calibrated", row["calibrated"]) == value
                    and seal.open(reviewee, "calibration_reason", row["calibration_reason"]) == reason):
                continue
            # a released report: the database trigger (0031) archives the old version and sets version/corrected_at
            done = conn.execute(
                "UPDATE report SET calibrated = %s::jsonb, calibration_reason = %s::jsonb, calibrated_by = %s "
                "WHERE cycle_id = %s AND reviewee = %s",
                (seal.seal(reviewee, "calibrated", value), seal.seal(reviewee, "calibration_reason", reason), actor,
                 cycle_id, reviewee)).rowcount
            if row["released_at"] is None:
                changed += done
            else:
                corrected += done
        if changed:
            audit(conn, cycle_id, "calibrate", actor, f"змінено оцінок: {changed}")
        if corrected:
            audit(conn, cycle_id, "correct", actor, f"виправлено випущених звітів (нова версія): {corrected}")
    return changed + corrected


def release(conn, cycle_id, actor, reviewee=None) -> int:
    """One reviewee, or (None) every report of the cycle, which also moves the cycle to `released` (C3). In a cycle with the
    check step (0120) only checked reports open: one that is not is refused (NotChecked), "all" leaves the unchecked ones
    and moves the cycle only when none is left."""
    with conn.transaction():
        if reviewee is None:  # the cycle status change; a per-reviewee release leaves the status alone
            db_guard.take_transition_lock(conn)
        check = lock_closed(conn, cycle_id)["report_check"]
        if reviewee is None and not conn.execute(
                "SELECT EXISTS (SELECT 1 FROM report WHERE cycle_id = %s) AND EXISTS "
                "(SELECT 1 FROM published_counts WHERE cycle_id = %s AND destroyed > 0) AS ok",
                (cycle_id, cycle_id)).fetchone()["ok"]:
            raise NotAggregated()  # the database trigger of 0022 repeats this
        n = conn.execute(
            "UPDATE report SET released_at = now() WHERE cycle_id = %s AND released_at IS NULL "
            "AND (%s::text IS NULL OR reviewee = %s)" + (" AND checked_at IS NOT NULL" if check else ""),
            (cycle_id, reviewee, reviewee)).rowcount
        waiting = check and conn.execute("SELECT 1 FROM report WHERE cycle_id = %s AND released_at IS NULL "
                                         "AND (%s::text IS NULL OR reviewee = %s) LIMIT 1",
                                         (cycle_id, reviewee, reviewee)).fetchone() is not None
        if waiting and reviewee is not None:
            raise NotChecked()
        if reviewee is None and not waiting:
            conn.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cycle_id,))
        if n:
            audit(conn, cycle_id, "release", actor, f"випущено звітів: {n}" + (" (весь цикл)" if reviewee is None and not waiting else ""))
    return n
