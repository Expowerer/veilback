"""SQL of the team screen (RULES R2, N4). Runs as `surveys_web`. Read queries only. The team = the directory rows whose
`manager_email` is the signed-in person. A report row is joined only where the person is the release-time access manager
of that reviewee (R2) (the same test as `repo_report.is_manager_of`), so a link on this page never 403s; the
payload leaves SQL only for a RELEASED report (an unreleased one is "not released", R2)."""

from veilback.web.repo_report import ACKNOWLEDGED, ME


def direct_reports(conn, email):
    return conn.execute(
        """SELECT lower(d.work_email) AS email, d.display_name,
                  x.reviewee, x.cycle_id, x.cycle_name, COALESCE(x.released, false) AS released, x.released_at,
                  x.acknowledged_at, x.payload, x.calibrated
             FROM directory d
             LEFT JOIN LATERAL (
                  SELECT r.reviewee, c.id AS cycle_id, c.name AS cycle_name,
                         (c.status IN ('closed', 'released') AND r.released_at IS NOT NULL) AS released,
                         r.released_at, """ + ACKNOWLEDGED + """ AS acknowledged_at,
                         CASE WHEN c.status IN ('closed', 'released') AND r.released_at IS NOT NULL THEN r.payload END AS payload,
                         CASE WHEN c.status IN ('closed', 'released') AND r.released_at IS NOT NULL THEN r.calibrated END AS calibrated
                    FROM report r JOIN cycle c ON c.id = r.cycle_id
                   WHERE r.reviewee_person = d.person_key
                     AND r.access_manager_person = """ + ME + """ AND NOT r.reviewee_left
                   ORDER BY (c.status IN ('closed', 'released') AND r.released_at IS NOT NULL) DESC,
                            r.released_at DESC NULLS LAST, c.name DESC
                   LIMIT 1) x ON true
            WHERE lower(d.manager_email) = lower(%s)
            ORDER BY d.display_name""",
        (email, email),
    ).fetchall()
