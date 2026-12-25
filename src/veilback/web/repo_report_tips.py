"""SQL of the recommendations of a report (migration 0165). Runs as `surveys_web`, which only reads the table: who may write,
and when, is decided inside the database function, which also writes the audit row. Read only for a report the page has
already let this viewer read."""
import json

from veilback.web import report_seal
from veilback.web.repo_report import OPEN_REPORT


def get(conn, cycle_id, reviewee) -> dict:
    """{entries: list or None (nothing stored), version, manager_name, manager_at, after_hr}; `after_hr` = the manager's
    change is newer than HR's last look."""
    row = conn.execute(
        """SELECT t.reviewee, t.recommendations, t.version, t.manager_at,
                  t.manager_at IS NOT NULL AND (t.hr_at IS NULL OR t.manager_at > t.hr_at) AS after_hr,
                  COALESCE((SELECT d.display_name FROM directory d WHERE lower(d.work_email) = t.manager_by
                             ORDER BY d.work_email LIMIT 1), t.manager_by) AS manager_name
             FROM report_recommendation t JOIN report r ON r.cycle_id = t.cycle_id AND r.reviewee = t.reviewee
            WHERE t.cycle_id = %s AND lower(t.reviewee) = lower(%s) AND """ + OPEN_REPORT, (cycle_id, reviewee)).fetchone()
    if row is None:
        return {"entries": None, "version": 0, "manager_name": None, "manager_at": None, "after_hr": False}
    text = report_seal.for_cycle(conn, cycle_id).open(row["reviewee"], "recommendations", row["recommendations"])
    return {**{k: row[k] for k in ("version", "manager_name", "manager_at", "after_hr")}, "entries": json.loads(text)}


def save(conn, email, who, cycle_id, reviewee, version, entries) -> str:
    """`who` = 'hr' | 'manager'; `reviewee` as stored in the report. 'ok' | 'moved' | 'refused'."""
    body = report_seal.for_cycle(conn, cycle_id).seal(reviewee, "recommendations", json.dumps(entries, ensure_ascii=False))
    return conn.execute("SELECT report_recommendation_save(%s, %s, %s, %s, %s, %s::jsonb) AS r",
                        (email, who, cycle_id, reviewee, version, body)).fetchone()["r"]


def for_list(conn, cycle_id) -> dict:
    """reviewee -> {manager_at, after_hr} of every report of the cycle that has recommendations. No text."""
    return {r["reviewee"]: r for r in conn.execute(
        "SELECT t.reviewee, t.manager_at, t.manager_at IS NOT NULL AND (t.hr_at IS NULL OR t.manager_at > t.hr_at) AS after_hr "
        "FROM report_recommendation t WHERE t.cycle_id = %s", (cycle_id,)).fetchall()}


def person(conn, cycle_id, reviewee) -> dict:
    """For the choice of a text: {role, lang}. A manager has direct reports in the cycle as it was fixed at launch (whose
    report they open, or who was asked about them as a direct report), else in the directory. `lang` = the language this
    person chose for the interface."""
    return conn.execute(
        """SELECT CASE WHEN EXISTS (SELECT 1 FROM report_recipient x WHERE x.cycle_id = r.cycle_id AND x.person_key = r.reviewee_person)
                         OR EXISTS (SELECT 1 FROM participant p WHERE p.cycle_id = r.cycle_id AND p.role = 'report' AND p.approved
                                       AND lower(p.reviewee) = lower(r.reviewee))
                         OR EXISTS (SELECT 1 FROM directory me JOIN directory d ON lower(d.manager_email) = lower(me.work_email)
                                     WHERE me.person_key = r.reviewee_person AND d.person_key IS DISTINCT FROM me.person_key)
                       THEN 'manager' ELSE 'employee' END AS role,
                  COALESCE((SELECT l.lang FROM person_language l WHERE l.person_key = r.reviewee_person), 'uk') AS lang
             FROM report r WHERE r.cycle_id = %s AND r.reviewee = %s AND """ + OPEN_REPORT, (cycle_id, reviewee)).fetchone()


def manager_of_checked(conn, email, cycle_id, reviewee) -> bool:
    """A manager of this report, which HR has checked: who may write into its recommendations until it is opened."""
    return conn.execute("SELECT report_manager_of_checked(%s, %s, %s) AS ok", (email, cycle_id, reviewee)).fetchone()["ok"]

