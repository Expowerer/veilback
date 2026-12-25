"""SQL of the team screen (RULES R2, N4). Runs as `surveys_web`. Read queries only. The team = the directory rows whose
`manager_email` is the signed-in person. A report row is joined only where the person is the release-time access manager
of that reviewee (R2) (the same test as `repo_report.is_manager_of`), so a link on this page never 403s; the
payload leaves SQL only for a report the manager may read: `released` in a row says that. With the check step (0120) it is
true from HR's mark on, and `released_at` stays None until the person has the report too; a finished report without the
mark is not in the rows at all."""

from veilback.web import report_seal
from veilback.web.repo_report import ACKNOWLEDGED, ME, MANAGER_MAY_READ, OPEN_REPORT, RECIPIENT

_READABLE = "(c.status IN ('closed', 'released') AND " + MANAGER_MAY_READ + ")"


def has_anyone(conn, email) -> bool:
    """Whether the menu offers «Моя команда»: somebody reports to this person, they receive somebody's report, they
    answer as somebody's manager in an open cycle, or they approve its lists. Wider than the page is harmless."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM directory WHERE lower(manager_email) = lower(%(me)s))
                  OR EXISTS (SELECT 1 FROM report_recipient x JOIN directory d ON d.person_key = x.person_key
                              WHERE lower(d.work_email) = lower(%(me)s) AND x.role IN ('manager', 'manager2'))
                  OR EXISTS (SELECT 1 FROM cycle c WHERE c.status IN ('draft', 'launched')
                              AND lower(c.peer_approver) = lower(%(me)s))
                  OR EXISTS (SELECT 1 FROM participant p JOIN cycle c ON c.id = p.cycle_id
                              WHERE c.status IN ('draft', 'launched') AND p.role IN ('manager', 'manager2')
                                AND lower(p.reviewer) = lower(%(me)s)) AS yes""", {"me": email}).fetchone()["yes"]


def direct_reports(conn, email):
    rows = conn.execute(
        """SELECT lower(d.work_email) AS email, d.display_name, lower(d.manager_email) AS manager,
                  x.cycle_id, x.cycle_name, COALESCE(x.released, false) AS released, x.released_at,
                  x.ack_enabled, x.acknowledged_at, x.payload, x.calibrated, x.reviewee
             FROM directory d
             LEFT JOIN LATERAL (
                  SELECT c.id AS cycle_id, c.name AS cycle_name, r.reviewee,
                         """ + _READABLE + """ AS released, c.ack_enabled,
                         r.released_at, """ + ACKNOWLEDGED + """ AS acknowledged_at,
                         CASE WHEN """ + _READABLE + """ THEN r.payload END AS payload,
                         CASE WHEN """ + _READABLE + """ THEN r.calibrated END AS calibrated
                    FROM report r JOIN cycle c ON c.id = r.cycle_id
                   WHERE r.reviewee_person = d.person_key
                     AND """ + RECIPIENT + """ AND NOT r.reviewee_left AND """ + OPEN_REPORT + """
                     AND (""" + MANAGER_MAY_READ + """ OR NOT c.report_check)
                   ORDER BY """ + _READABLE + """ DESC,
                            COALESCE(r.released_at, r.checked_at) DESC NULLS LAST, c.name DESC
                   LIMIT 1) x ON true
            WHERE lower(d.manager_email) = lower(%s)
               OR EXISTS (SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id
                           WHERE r.reviewee_person = d.person_key AND c.recipients_fixed AND NOT r.reviewee_left
                             AND """ + MANAGER_MAY_READ + " AND " + RECIPIENT + " AND " + OPEN_REPORT + """)
            ORDER BY d.display_name""",
        (email, email, email),
    ).fetchall()
    seals, out = {}, []
    for row in rows:
        if row["released"]:
            if row["cycle_id"] not in seals:
                seals[row["cycle_id"]] = report_seal.for_cycle(conn, row["cycle_id"])
            row = seals[row["cycle_id"]].open_row(row, row["reviewee"])
        # a second manager, or the manager at the launch of somebody moved since, has the row but no direct report
        out.append({**row, "direct": row["manager"] == email.lower()})
    return out
