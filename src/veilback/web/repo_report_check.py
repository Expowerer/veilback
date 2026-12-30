"""SQL of the check of finished reports by HR (migration 0120). Runs as `surveys_web`. Every write first locks the cycle
row and needs it `closed`; the database repeats the order of the steps and refuses a mark on the marker's own report.
Audit `detail` is a count, never a name or the text."""
from veilback.core.report_check import fingerprint
from veilback.web import report_seal, repo_calibrate
from veilback.web.repo_report import ACKNOWLEDGED, BEFORE_OPENING, CYCLE_OPEN, ME, OPEN_REPORT


class NotNow(Exception):
    """The report is not in the state this step needs, is the actor's own, or is not there: nothing was changed."""


class Changed(Exception):
    """Somebody else saved another description since this page was opened: nothing was changed."""


def list_states(conn, cycle_id, email) -> list[dict]:
    """Every report of a cycle with the check step: name, state columns, `own` (it is about the reader)."""
    return conn.execute(
        """SELECT r.reviewee, r.link_key, COALESCE(p.display_name, d.display_name, r.reviewee) AS name, r.checked_at, r.released_at,
                  r.summary IS NOT NULL AS described, c.owner_rules, r.access_closed_at IS NOT NULL AS closed, hr_sees_scores(%s, r.cycle_id, r.reviewee) AS sees_scores, """ + ACKNOWLEDGED + """ AS acknowledged_at,
                  COALESCE(r.reviewee_person = """ + ME + """, false) OR lower(r.reviewee) = lower(%s) AS own,
                  COALESCE((SELECT w.display_name FROM directory w WHERE lower(w.work_email) = lower(r.checked_by)
                             ORDER BY w.work_email LIMIT 1), r.checked_by) AS checked_by
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory p ON p.person_key = r.reviewee_person
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE r.cycle_id = %s AND c.report_check AND """ + CYCLE_OPEN + " ORDER BY name, r.reviewee",
        (email, email, email, cycle_id)).fetchall()


def waiting(conn, cycle_id, reviewee, email) -> str | None:
    """The address of a report that is not opened yet and is not the actor's own, or None."""
    row = conn.execute("SELECT r.reviewee FROM report r JOIN cycle c ON c.id = r.cycle_id WHERE r.cycle_id = %s AND "
                       "lower(r.reviewee) = lower(%s) AND " + OPEN_REPORT + " AND " + BEFORE_OPENING,
                       (cycle_id, reviewee, email, email, email)).fetchone()
    return row["reviewee"] if row else None


def another_hr(conn, email) -> bool:
    """Somebody else has the HR right: they can check the report about this person of HR."""
    return conn.execute("SELECT EXISTS (SELECT 1 FROM directory_grant g JOIN directory d ON d.person_key = g.person_key "
                        "WHERE g.scope = 'surveys_hr' AND lower(d.work_email) <> lower(%s)) AS yes", (email,)).fetchone()["yes"]


def alone_with_own(conn, cycle_id, email) -> bool:
    """This person of HR is reviewed in the cycle and nobody else has the HR right. Read from the forms, never from the
    reports: it does not tell whether there is a report about them."""
    return not another_hr(conn, email) and conn.execute(
        "SELECT 1 FROM participant WHERE cycle_id = %s AND lower(reviewee) = lower(%s) LIMIT 1", (cycle_id, email)).fetchone() is not None


def _write(conn, cycle_id, actor, sql, params, action, detail) -> int:
    with conn.transaction():
        if not repo_calibrate.lock_closed(conn, cycle_id)["report_check"]:
            raise NotNow()
        n = conn.execute("UPDATE report r SET " + sql + " AND r.cycle_id = %s AND " + BEFORE_OPENING,
                         (*params, cycle_id, actor, actor, actor)).rowcount
        if n:
            repo_calibrate.audit(conn, cycle_id, action, actor, f"{detail}: {n}")
    return n


def mark(conn, cycle_id, actor, reviewees) -> int:
    """Mark as checked. Returns how many were marked: one already marked, open, or the actor's own is left as it is."""
    return _write(conn, cycle_id, actor, "checked_at = now(), checked_by = %s FROM cycle c WHERE c.id = r.cycle_id "
                  "AND r.checked_at IS NULL AND r.reviewee = ANY(%s)", (actor.lower(), list(reviewees)),
                  "report_check", "позначено перевіреними")


def unmark(conn, cycle_id, actor, reviewee) -> int:
    return _write(conn, cycle_id, actor, "checked_at = NULL, checked_by = NULL FROM cycle c WHERE c.id = r.cycle_id "
                  "AND r.checked_at IS NOT NULL AND r.reviewee = %s", (reviewee,), "report_uncheck", "знято позначку")


def save_summary(conn, cycle_id, actor, reviewee, text, seen) -> None:
    """`text` None = no description. Only before the mark (NotNow otherwise). `seen` = the fingerprint of the description
    the page showed; another one stored meanwhile is not overwritten (Changed)."""
    with conn.transaction():
        repo_calibrate.lock_closed(conn, cycle_id)
        row = conn.execute("SELECT r.summary FROM report r JOIN cycle c ON c.id = r.cycle_id WHERE r.cycle_id = %s "
                           "AND r.reviewee = %s AND r.checked_at IS NULL AND " + OPEN_REPORT + " AND " + BEFORE_OPENING,
                           (cycle_id, reviewee, actor, actor, actor)).fetchone()
        if row is None:
            raise NotNow()
        if text is None and row["summary"] is None:
            return
        seal = report_seal.for_cycle(conn, cycle_id)
        stored = seal.open(reviewee, "summary", row["summary"])
        if stored == text:
            return
        if fingerprint(stored) != seen:
            raise Changed()
        _write(conn, cycle_id, actor, "summary = %s::jsonb FROM cycle c WHERE c.id = r.cycle_id "
               "AND r.checked_at IS NULL AND r.reviewee = %s", (seal.seal(reviewee, "summary", text), reviewee),
               "report_text", "змінено загальний опис")


def to_open(conn, cycle_id) -> int:
    """How many reports «open all checked» would open now."""
    return conn.execute("SELECT count(*)::integer AS n FROM report r JOIN cycle c ON c.id = r.cycle_id WHERE r.cycle_id = %s "
                        "AND c.status = 'closed' AND r.released_at IS NULL AND (r.checked_at IS NOT NULL OR NOT c.report_check) "
                        "AND " + OPEN_REPORT, (cycle_id,)).fetchone()["n"]
