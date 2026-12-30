"""Retention purge: delete data that outlived its retention period, one transaction per class.
Each class commits on its own: a failure or an alert later in the run does not undo classes already purged.

    python -m veilback.jobs.retention_purge                  # scheduled run (daily is plenty)
    python -m veilback.jobs.retention_purge --dry-run        # counts per class, nothing changes
    python -m veilback.jobs.retention_purge --after-restore  # the same purge, run right after a restore

AFTER A RESTORE: restoring a backup brings back data that an earlier purge had already removed. Run this job with
--after-restore BEFORE access to the restored database is reopened (web, relay and every other job stay stopped until it
has finished and exited 0). It applies exactly the same rules; the flag only marks the purge records. Restoring data
older than the longest backup period can no longer bring raw answers back, because aggregation deleted them.

Classes (days are counted from the anchor; a row is removed once its anchor is MORE than that many days old):
  reports        released reports with their versions, shown comment texts and manager-access overrides:
                 from the report's release                                       SURVEYS_RETENTION_REPORT_DAYS        1825
                 A report that was never opened to its person: from the closing of the cycle.
  receipts       the cycle's receipt list: from the cycle's aggregation          SURVEYS_RETENTION_RECEIPT_DAYS         90
  audit          the audit journal and reminder records: from the row's time    SURVEYS_RETENTION_AUDIT_DAYS          365
                 Also the record of changes to cycles, and the cancel requests of cycles already abandoned (an open
                 request is what keeps its cycle from being opened, so it stays).
  participation  who was assigned and who got a ballot: from the aggregation     SURVEYS_RETENTION_PARTICIPATION_DAYS  365
                 Outside reviewers (address, name, their queued mail) go with it; for a cycle never aggregated, that long
                 after the invitation.
  reissue        ballot re-issue records: from the aggregation                   SURVEYS_RETENTION_REISSUE_DAYS        365
  directory      sign-in markers, the saved language, the memberships of own
                 groups, the record of having left and the changes made by hand of
                 people no longer in
                 the directory: from the first run that found them missing (the
                 directory keeps no history, so a first run starts that clock)   SURVEYS_RETENTION_DIRECTORY_DAYS      365
  pulse_results  a pulse wave's result cells: from the wave's aggregation         SURVEYS_RETENTION_PULSE_RESULTS_DAYS  1825
  comparison     originals and AI versions of a pilot comparison: after the date the cycle chose (no setting here)
  raw_answers    not a purge: raw answers, spent tokens and key shares must not exist for an aggregated cycle. Any
                 that do are a violation: it is recorded and reported, exit code 3, and the raw rows are NOT deleted.
                 This check runs last. Every other class has already been purged and committed by then.

Each run writes purge records (class, cycle id, rows removed, mode, time) to retention_purge_record. They hold no name,
email or other person data. The job is idempotent: a second run finds nothing more to remove.

Environment (the DSN is never printed):
  SURVEYS_RETENTION_DATABASE_URL  connection as role surveys_retention
  SURVEYS_EXPECTED_DB             name of the database this run is meant for; the job refuses on any other
Exit codes: 0 done, 2 refused or failed, 3 raw data found for an aggregated cycle.
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from collections import Counter
from typing import Any, Mapping, Sequence

if __name__ == "__main__":  # run as a file: repo root on sys.path first
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import psycopg  # noqa: E402

from veilback.core import db_guard, schema_check  # noqa: E402

ROLE = "surveys_retention"
ENV_DSN = "SURVEYS_RETENTION_DATABASE_URL"
ENV_EXPECTED_DB = "SURVEYS_EXPECTED_DB"
EXIT_REFUSED = 2
EXIT_VIOLATION = 3

DEFAULT_DAYS = {"reports": 1825, "receipts": 90, "audit": 365, "participation": 365, "reissue": 365, "directory": 365,
                "pulse_results": 1825}
ENV_DAYS = {c: f"SURVEYS_RETENTION_{c.upper()}_DAYS".replace("REPORTS_", "REPORT_").replace("RECEIPTS_", "RECEIPT_")
            for c in DEFAULT_DAYS}


class PurgeRefused(RuntimeError):
    """The job refused to run. The message never carries a DSN or data."""


def retention_days(env: Mapping[str, str]) -> dict[str, int]:
    out = {}
    for cls, default in DEFAULT_DAYS.items():
        raw = env.get(ENV_DAYS[cls], "").strip()
        try:
            days = int(raw) if raw else default
        except ValueError:
            raise PurgeRefused(f"{ENV_DAYS[cls]} must be a whole number of days") from None
        if days < 1:
            raise PurgeRefused(f"{ENV_DAYS[cls]} must be at least 1 day")
        out[cls] = days
    return out


def check_target(conn: psycopg.Connection, env: Mapping[str, str]) -> None:
    """Refuse unless this is the intended database (shared guard; the name is required here, test mode does not waive
    it) and the intended role."""
    if not env.get(ENV_EXPECTED_DB, "").strip():
        raise PurgeRefused(f"{ENV_EXPECTED_DB} is not set")
    try:
        db_guard.check_target(conn, env)
    except db_guard.WrongDatabase:
        raise PurgeRefused(f"connected database does not match {ENV_EXPECTED_DB}") from None
    if conn.execute("SELECT current_user").fetchone()[0] != ROLE:
        raise PurgeRefused(f"must run as {ROLE}")


# A step is (table, WHERE clause, RETURNING expression). Clauses use %(cut)s, the class cutoff timestamp, and nothing
# else from outside. Order inside a class matters (children before parents).
_AGED_CYCLES = "SELECT cycle_id FROM cycle_aggregation_time WHERE aggregated_at < %(cut)s"
# An outside reviewer goes with the participation of an aggregated cycle, or, for a cycle that was never aggregated,
# that long after the invitation (their address is personal data of someone outside the company).
_GUEST_AGED = ("SELECT 1 FROM external_reviewer e WHERE e.cycle_id = {t}.cycle_id AND e.email = lower({t}.{who}) AND "
               "e.invited_at < %(cut)s AND e.cycle_id NOT IN (SELECT cycle_id FROM cycle_aggregation_time)")
_GUEST_GONE = (f"cycle_id IN ({_AGED_CYCLES}) OR (invited_at < %(cut)s AND cycle_id NOT IN "
               "(SELECT cycle_id FROM cycle_aggregation_time))")
# Never opened (0120: nobody could check it, or nobody did): from the closing of the cycle (0186).
_OLD_REPORT = ("({r}.released_at < %(cut)s OR ({r}.released_at IS NULL AND EXISTS (SELECT 1 FROM cycle_closed_time z "
               "WHERE z.cycle_id = {r}.cycle_id AND z.closed_at < %(cut)s)))")
_REPORT_AGED = ("SELECT 1 FROM report r WHERE r.cycle_id = {t}.cycle_id AND lower(r.reviewee) = lower({t}.reviewee) AND " + _OLD_REPORT.format(r="r"))
STEPS: dict[str, list[tuple[str, str, str]]] = {
    "reports": [
        ("report_access_override", f"EXISTS ({_REPORT_AGED.format(t='report_access_override')})", "cycle_id"),
        ("report_version", f"EXISTS ({_REPORT_AGED.format(t='report_version')})", "cycle_id"),
        ("report", _OLD_REPORT.format(r="report"), "cycle_id"),
        ("cycle_report_key", "NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = cycle_report_key.cycle_id)",
         "cycle_id"),  # 0095: the cycle's data key goes with its last report
        # 0121: a report takes its 1-2-1 row (ON DELETE CASCADE), the last one the letters' dates
        ("one_to_one_notice", "NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = one_to_one_notice.cycle_id)",
         "cycle_id"),
        # 0191, 0192: who sees and who is protected live as long as the reports of the cycle
        *((t, f"{where}cycle_id IN ({_AGED_CYCLES}) AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = {t}.cycle_id)",
           "cycle_id") for t, where in (("cycle_hr_viewer", ""), ("cycle_protected_person", ""),
                                        ("report_recipient", "role = 'named' AND "))),
    ],
    "receipts": [("receipt", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id")],
    "pulse_results": [("pulse_result", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id")],
    "audit": [("cycle_audit", "at < %(cut)s", "cycle_id"), ("reminder_record", "created_at < %(cut)s", "cycle_id"),
              ("cycle_change", "at < %(cut)s", "cycle_id"),
              ("cycle_cancel_request", "at < %(cut)s AND cycle_id IN (SELECT id FROM cycle WHERE status = 'abandoned')",
               "cycle_id"),
              ("cycle_stop_request", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id")],
    "reissue": [("ballot_reissue", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id")],
    "participation": [
        ("notify_outbox", "kind IN ('guest_invite', 'guest_code') AND EXISTS (SELECT 1 FROM external_reviewer e WHERE "
                          "e.cycle_id = notify_outbox.cycle_id AND e.email = notify_outbox.recipient AND "
                          f"(e.cycle_id IN ({_AGED_CYCLES}) OR e.invited_at < %(cut)s))", "cycle_id"),
        ("ballot_reissue", f"EXISTS ({_GUEST_AGED.format(t='ballot_reissue', who='reviewer')})", "cycle_id"),
        ("issuance", f"cycle_id IN ({_AGED_CYCLES}) OR EXISTS ({_GUEST_AGED.format(t='issuance', who='reviewer')})",
         "cycle_id"),
        ("participant", f"EXISTS ({_GUEST_AGED.format(t='participant', who='reviewer')})", "cycle_id"),
        # a participant row still referenced by a re-issue record waits for the (possibly longer) re-issue period
        ("participant", f"cycle_id IN ({_AGED_CYCLES}) AND NOT EXISTS (SELECT 1 FROM ballot_reissue b WHERE "
                        "b.cycle_id = participant.cycle_id AND b.reviewee = participant.reviewee AND "
                        "b.reviewer = participant.reviewer AND b.role = participant.role)", "cycle_id"),
        ("external_reviewer", _GUEST_GONE, "cycle_id"),
        # needed until the results are opened, so only the age of the aggregation counts
        ("outside_reviewer_count", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("late_reviewer_count", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("manager_recipient_choice", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("peer_list", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("held_form", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("late_peer_request", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("cancelled_form", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("report_recipient", f"role <> 'named' AND cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("report_recipient_named", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("cycle_reviewee_person", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
        ("notify_added", f"cycle_id IN ({_AGED_CYCLES})", "cycle_id"),
    ],
}
CLASS_ORDER = ["reports", "receipts", "audit", "reissue", "participation", "directory", "pulse_results"]


def _directory_clock(conn: psycopg.Connection, now: dt.datetime) -> None:
    """Note who is signed-in-but-missing from the directory since when; forget those who are back."""
    conn.execute("INSERT INTO directory_gone (work_email, first_missing_at) SELECT s.work_email, %(now)s "
                 "FROM directory_signin s WHERE NOT EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = "
                 "lower(s.work_email)) ON CONFLICT DO NOTHING", {"now": now})
    conn.execute("DELETE FROM directory_gone g WHERE EXISTS (SELECT 1 FROM directory d WHERE lower(d.work_email) = "
                 "lower(g.work_email))")
    conn.execute("INSERT INTO person_language_gone (person_key, first_missing_at) SELECT l.person_key, %(now)s "
                 "FROM person_language l WHERE NOT EXISTS (SELECT 1 FROM directory d WHERE d.person_key = l.person_key) "
                 "ON CONFLICT DO NOTHING", {"now": now})
    conn.execute("DELETE FROM person_language_gone g WHERE EXISTS (SELECT 1 FROM directory d WHERE d.person_key = "
                 "g.person_key)")
    conn.execute("INSERT INTO person_group_gone (person_key, first_missing_at) SELECT DISTINCT m.person_key, "
                 "%(now)s::timestamptz FROM person_group_member m WHERE NOT EXISTS (SELECT 1 FROM directory d WHERE "
                 "d.person_key = m.person_key) ON CONFLICT DO NOTHING", {"now": now})
    conn.execute("DELETE FROM person_group_gone g WHERE EXISTS (SELECT 1 FROM directory d WHERE d.person_key = "
                 "g.person_key)")


def purge_class(conn: psycopg.Connection, cls: str, days: int, *, mode: str, now: dt.datetime) -> Counter:
    """Purge one class in the CURRENT transaction; write its purge records. Returns rows removed per cycle id (None key = no cycle)."""
    cut = now - dt.timedelta(days=days)
    removed: Counter = Counter()
    if cls == "directory":
        _directory_clock(conn, now)
        rows = conn.execute("DELETE FROM directory_signin s USING directory_gone g WHERE lower(s.work_email) = "
                            "lower(g.work_email) AND g.first_missing_at < %(cut)s RETURNING NULL::uuid", {"cut": cut}).fetchall()
        removed[None] += len(rows)
        conn.execute("DELETE FROM directory_gone g WHERE g.first_missing_at < %(cut)s AND NOT EXISTS "
                     "(SELECT 1 FROM directory_signin s WHERE lower(s.work_email) = lower(g.work_email))", {"cut": cut})
        rows = conn.execute("DELETE FROM person_language l USING person_language_gone g WHERE l.person_key = g.person_key "
                            "AND g.first_missing_at < %(cut)s RETURNING NULL::uuid", {"cut": cut}).fetchall()
        removed[None] += len(rows)
        conn.execute("DELETE FROM person_language_gone g WHERE g.first_missing_at < %(cut)s", {"cut": cut})
        rows = conn.execute("DELETE FROM person_group_member m USING person_group_gone g WHERE m.person_key = "
                            "g.person_key AND g.first_missing_at < %(cut)s RETURNING NULL::uuid", {"cut": cut}).fetchall()
        removed[None] += len(rows)
        conn.execute("DELETE FROM person_group_gone g WHERE g.first_missing_at < %(cut)s", {"cut": cut})
        for table in ("manager_correction", "manual_person", "directory_left"):  # the record itself last: it is the clock
            rows = conn.execute(f"DELETE FROM {table} t WHERE EXISTS (SELECT 1 FROM directory_left g WHERE "
                                "g.person_key = t.person_key AND g.left_at < %(cut)s) RETURNING NULL::uuid", {"cut": cut}).fetchall()
            removed[None] += len(rows)
    else:
        for table, where, ret in STEPS[cls]:
            for (cycle_id,) in conn.execute(f"DELETE FROM {table} WHERE {where} RETURNING {ret}", {"cut": cut}):
                removed[cycle_id] += 1
    records = [(cid, n) for cid, n in removed.items() if n] or [(None, 0)]  # a run with nothing to remove still leaves a record
    for cid, n in records:
        conn.execute("INSERT INTO retention_purge_record (class, cycle_id, rows_removed, mode, run_at) "
                     "VALUES (%s, %s, %s, %s, %s)", (cls, cid, n, mode, now))
    return removed


def raw_leftovers(conn: psycopg.Connection) -> list[tuple[Any, str, int]]:
    return [tuple(r) for r in conn.execute("SELECT cycle_id, class, n FROM retention_raw_leftovers() ORDER BY 1, 2")]


def run(conn: psycopg.Connection, days: Mapping[str, int], *, mode: str = "scheduled", dry_run: bool = False,
        now: dt.datetime | None = None) -> dict[str, Any]:
    """One transaction per class. dry_run runs the same statements and rolls each back, so the counts are the real ones
    and nothing changes. Returns {class: rows removed, "violations": [(cycle id, kind, n)]}."""
    now = now or dt.datetime.now(dt.timezone.utc)
    result: dict[str, Any] = {}
    for cls in CLASS_ORDER:
        with conn.transaction(force_rollback=dry_run):
            result[cls] = sum(purge_class(conn, cls, days[cls], mode=mode, now=now).values())
    with conn.transaction(force_rollback=dry_run):
        # 0334: originals of a pilot comparison past their date; nothing is written when there are none
        gone = [cid for (cid,) in conn.execute("SELECT comparison_purge()").fetchall()]
        for cid in gone:
            conn.execute("INSERT INTO retention_purge_record (class, cycle_id, rows_removed, mode, run_at) "
                         "VALUES ('comparison_originals', %s, 1, %s, %s)", (cid, mode, now))
        if gone:
            result["comparison_originals"] = len(gone)
    with conn.transaction(force_rollback=dry_run):
        found = raw_leftovers(conn)
        for cid, kind, n in found:
            conn.execute("INSERT INTO retention_purge_record (class, cycle_id, rows_removed, mode, run_at) "
                         "VALUES (%s, %s, %s, %s, %s)", (f"violation_raw_{kind}", cid, n, mode, now))
    result["violations"] = found
    return result


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Delete data past its retention period (see the module docstring).")
    ap.add_argument("--dry-run", action="store_true", help="print the counts per class; change nothing")
    ap.add_argument("--after-restore", action="store_true", help="same purge, marked as run after a restore")
    args = ap.parse_args(argv)
    env = os.environ if env is None else env
    try:
        days = retention_days(env)
        if not env.get(ENV_DSN):
            raise PurgeRefused(f"{ENV_DSN} is not set")
        with psycopg.connect(env[ENV_DSN], autocommit=True) as conn:
            check_target(conn, env)
            schema_check.check(conn)
            result = run(conn, days, mode="after_restore" if args.after_restore else "scheduled", dry_run=args.dry_run)
    except PurgeRefused as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except psycopg.Error as exc:
        print(f"failed: {type(exc).__name__}", file=sys.stderr)  # no message: it may echo a DSN or a value
        return EXIT_REFUSED
    for cls in CLASS_ORDER:
        print(f"{cls}: {result[cls]} row(s) {'would be ' if args.dry_run else ''}removed")
    if result.get("comparison_originals"):
        print(f"comparison originals: {result['comparison_originals']} cycle(s) {'would be ' if args.dry_run else ''}deleted")
    for cid, kind, n in result["violations"]:
        print(f"VIOLATION: cycle {cid} still has {n} {kind} row(s) after aggregation", file=sys.stderr)
    return EXIT_VIOLATION if result["violations"] else 0


if __name__ == "__main__":
    sys.exit(main())
