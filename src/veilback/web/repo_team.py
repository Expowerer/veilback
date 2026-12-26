"""SQL of the team screen (RULES R2, N4). Runs as `surveys_web`. Read queries only. The team = the directory rows whose
`manager_email` is the signed-in person. A report row is joined only where the person is the release-time access manager
of that reviewee (R2) (the same test as `repo_report.is_manager_of`), so a link on this page never 403s; the
payload leaves SQL only for a report the manager may read: `released` in a row says that. With the check step (0120) it is
true from HR's mark on, and `released_at` stays None until the person has the report too; a finished report without the
mark is not in the rows at all."""

from veilback.web import report_seal
from veilback.web.repo_report import ACKNOWLEDGED, ME, MANAGER_MAY_READ, OPEN_REPORT, RECIPIENT, STILL_HERE

_RECIPIENT = RECIPIENT.replace("%s", "%(me)s")
_READABLE = "(c.status IN ('closed', 'released') AND " + MANAGER_MAY_READ + ")"


def has_anyone(conn, email) -> bool:
    """Whether the menu offers «Моя команда»: exactly when the page has something for this person: somebody reports to them
    today, they may read somebody's report as its recipient now, or they approve the lists of an open cycle whose lists are
    open to them. A draft its administrators still prepare and a report that is not open yet put
    nothing on the page, so the menu does not hint at them."""
    return conn.execute(
        """SELECT EXISTS (SELECT 1 FROM directory WHERE lower(manager_email) = lower(%(me)s))
                  OR EXISTS (SELECT 1 FROM cycle c WHERE c.kind = '360' AND c.trial_owner IS NULL
                              AND c.reviewer_mode = 'approver' AND lower(c.peer_approver) = lower(%(me)s)
                              AND (c.status = 'launched' OR c.status = 'draft' AND c.peers_open))
                  OR EXISTS (SELECT 1 FROM report r JOIN cycle c ON c.id = r.cycle_id
                              WHERE c.status IN ('closed', 'released') AND c.trial_owner IS NULL AND NOT r.reviewee_left
                                AND """ + " AND ".join((MANAGER_MAY_READ, _RECIPIENT, STILL_HERE, OPEN_REPORT)) + """) AS yes""",
        {"me": email}).fetchone()["yes"]


def direct_reports(conn, email):
    rows = conn.execute(
        """SELECT lower(d.work_email) AS email, d.display_name, lower(d.manager_email) AS manager,
                  x.cycle_id, x.cycle_name, COALESCE(x.released, false) AS released, x.released_at,
                  x.ack_enabled, x.acknowledged_at, x.payload, x.calibrated, x.reviewee, x.link_key
             FROM directory d
             LEFT JOIN LATERAL (
                  SELECT c.id AS cycle_id, c.name AS cycle_name, r.reviewee, r.link_key,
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
