"""SQL of the team screen (RULES R2, N4). Runs as `surveys_web`. Read queries only. The team = the directory rows whose
`manager_email` is the signed-in person. A report row is joined only where the person is the release-time access manager
of that reviewee (R2) (the same test as `repo_report.is_manager_of`), so a link on this page never 403s; the
payload leaves SQL only for a RELEASED report (an unreleased one is "not released", R2)."""

from veilback.web import report_seal
from veilback.web.repo_report import ACKNOWLEDGED, ME, RECIPIENT


def direct_reports(conn, email):
    rows = conn.execute(
        """SELECT lower(d.work_email) AS email, d.display_name,
                  x.cycle_id, x.cycle_name, COALESCE(x.released, false) AS released, x.released_at,
                  x.acknowledged_at, x.payload, x.calibrated, x.reviewee
             FROM directory d
             LEFT JOIN LATERAL (
                  SELECT c.id AS cycle_id, c.name AS cycle_name, r.reviewee,
                         (c.status IN ('closed', 'released') AND r.released_at IS NOT NULL) AS released,
                         r.released_at, """ + ACKNOWLEDGED + """ AS acknowledged_at,
                         CASE WHEN c.status IN ('closed', 'released') AND r.released_at IS NOT NULL THEN r.payload END AS payload,
                         CASE WHEN c.status IN ('closed', 'released') AND r.released_at IS NOT NULL THEN r.calibrated END AS calibrated
                    FROM report r JOIN cycle c ON c.id = r.cycle_id
                   WHERE r.reviewee_person = d.person_key
                     AND """ + RECIPIENT + """ AND NOT r.reviewee_left
                   ORDER BY (c.status IN ('closed', 'released') AND r.released_at IS NOT NULL) DESC,
                            r.released_at DESC NULLS LAST, c.name DESC
                   LIMIT 1) x ON true
            WHERE lower(d.manager_email) = lower(%s)
               OR EXISTS (SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id
                           WHERE r.reviewee_person = d.person_key AND c.recipients_fixed AND NOT r.reviewee_left
                             AND r.released_at IS NOT NULL AND """ + RECIPIENT + """)
            ORDER BY d.display_name""",
        (email, email, email),
    ).fetchall()
    seals, out = {}, []
    for row in rows:
        if row["released"]:
            if row["cycle_id"] not in seals:
                seals[row["cycle_id"]] = report_seal.for_cycle(conn, row["cycle_id"])
            row = seals[row["cycle_id"]].open_row(row, row["reviewee"])
        out.append(row)
    return out
