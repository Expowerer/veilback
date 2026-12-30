"""The two rules of migration 0330 as the web asks them: `files_within_rights` (a file of what the reader sees) and
`hr_full_report` (HR reads the whole report its person opened to them), and the files made of one person's report.
Both exist only in cycles with the rules of 0190; with a switch off every answer here is «no»."""
from veilback.core.rule_switches import is_on
from veilback.i18n import tr
from veilback.web import repo_report

FILES, HR_FULL = "files_within_rights", "hr_full_report"
FULL = "full"  # cycle.report_access_level: the second condition of every file
KINDS = {"csv": lambda: "CSV", "print": lambda: tr("Версія для друку"),
         "list csv": lambda: tr("CSV у складі кількох звітів"), "list print": lambda: tr("Друк у складі кількох звітів")}


def files_on(conn, cycle_id) -> bool:
    return conn is not None and repo_report.has_owner_rules(conn, cycle_id) and is_on(conn, cycle_id, FILES)


def hr_full(conn, cycle_id) -> bool:
    return conn is not None and is_on(conn, cycle_id, HR_FULL)


def hr_full_comments(conn, cycle_id) -> bool:
    """The comments on a page opened to HR need both switches: the full report for HR and the summaries of comments."""
    return hr_full(conn, cycle_id) and is_on(conn, cycle_id, "comments_summary")


def cycle_allows_list(conn, cycle_id) -> bool:
    """A file of several reports: the switch, the access level with export, and every report of the cycle open (a file
    made half way could be compared with a later one)."""
    if not files_on(conn, cycle_id):
        return False
    return conn.execute(
        """SELECT 1 FROM cycle c WHERE c.id = %s AND c.report_access_level = %s AND c.access_closed_at IS NULL
              AND NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = c.id AND r.released_at IS NULL)""",
        (cycle_id, FULL)).fetchone() is not None


def made(conn, cycle_id, audit_ref) -> list:
    """For the person the report is about: every file somebody else made of it, newest first."""
    rows = conn.execute(
        """SELECT a.at AT TIME ZONE 'Europe/Kyiv' AS at, COALESCE(w.display_name, a.actor) AS who,
                  substring(a.detail FROM '^report 360 (.*?); report ') AS kind
             FROM cycle_audit a
             JOIN report r ON r.cycle_id = a.cycle_id AND r.audit_ref = %s
             LEFT JOIN directory w ON lower(w.work_email) = lower(a.actor)
            WHERE a.cycle_id = %s AND a.action = 'report_export' AND a.detail LIKE %s
              AND w.person_key IS DISTINCT FROM r.reviewee_person
            ORDER BY a.at DESC, a.id DESC LIMIT 100""",
        (audit_ref, cycle_id, f"report 360 %; report {audit_ref}%")).fetchall()
    return [{**r, "kind": KINDS.get(r["kind"], lambda: r["kind"])()} for r in rows]
