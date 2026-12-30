"""SQL of the two settings of 0295 and of the recommendations under the rules of 0190. Runs as `surveys_web`; who may
write, and when, is decided inside the database function."""
import json

from veilback.web import report_seal
from veilback.web.repo_report import OPEN_REPORT

OFF = {"owner_rules": False, "tips_in_report": False, "low_reminder": False, "low_reminder_days": 3}


def settings(conn, cycle_id) -> dict:
    return conn.execute("SELECT owner_rules, tips_in_report, low_reminder, low_reminder_days FROM cycle WHERE id = %s",
                        (cycle_id,)).fetchone() or OFF


def save_settings(conn, cycle_id, tips: bool, remind: bool, every: int) -> None:
    """A draft only; it gets the rules of 0190 at its launch (the settings do nothing without them)."""
    conn.execute("UPDATE cycle SET tips_in_report = %s, low_reminder = %s, low_reminder_days = %s "
                 "WHERE id = %s AND status = 'draft'", (tips, remind, every, cycle_id))


def is_direct_manager(conn, email, cycle_id, reviewee) -> bool:
    """The holder of the 1-2-1 of an opened report (0205)."""
    return conn.execute("SELECT one_to_one_relation(%s, %s, %s) AS r", (email, cycle_id, reviewee)).fetchone()["r"] == "manager"


def published(conn, cycle_id, reviewee) -> bool:
    row = conn.execute("SELECT t.published_at FROM report_recommendation t JOIN report r ON r.cycle_id = t.cycle_id "
                       "AND r.reviewee = t.reviewee WHERE t.cycle_id = %s AND t.reviewee = %s AND " + OPEN_REPORT,
                       (cycle_id, reviewee)).fetchone()
    return bool(row and row["published_at"])


def save(conn, email, cycle_id, reviewee, version, entries, filled: bool) -> str:
    """'ok' | 'moved' | 'refused'."""
    body = report_seal.for_cycle(conn, cycle_id).seal(reviewee, "recommendations", json.dumps(entries, ensure_ascii=False))
    return conn.execute("SELECT report_followup_save(%s, %s, %s, %s, %s::jsonb, %s) AS r",
                        (email, cycle_id, reviewee, version, body, filled)).fetchone()["r"]


def written(conn, cycle_id) -> dict:
    """reviewee -> since when the person sees the recommendations (REP-12: HR is told that day and never the text)."""
    return {r["reviewee"]: r["published_at"] for r in conn.execute(
        "SELECT reviewee, published_at FROM report_recommendation WHERE cycle_id = %s AND published_at IS NOT NULL",
        (cycle_id,)).fetchall()}


def note(conn, cycle_id, reviewee) -> None:
    conn.execute("SELECT report_followup_note(%s, %s)", (cycle_id, reviewee))
