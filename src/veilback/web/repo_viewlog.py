"""One audit row for every opening of someone else's 360 report (migration 0096). Runs as `surveys_web`.

The row says who (the really signed-in address), when, and which report by its random `audit_ref`: never a name or an
address of the person it is about. A person's own report is not logged. A repeat by the same person, of the same
report, through the same kind of screen within `REPEAT_MINUTES` counts once (a reload, a tab switch). The row is
written before anything is shown: if it cannot be written, the page fails."""

REPEAT_MINUTES = 10
PAGE, SHARED, CALIBRATION, TEAM, NINEBOX = "page", "shared link", "calibration table", "team list", "9-box"


def actor_of(request, email) -> tuple[str, str]:
    """(the real person, the detail suffix): under view-as the actor is who really signed in."""
    if request.session.get("view_as"):
        return request.session["email"], f"; view-as {email}"[:120]
    return email, ""


def record(conn, request, email, cycle_id, reviewees, via) -> None:
    reviewees = list(reviewees)
    if not reviewees:
        return
    actor, suffix = actor_of(request, email)
    actor = actor.lower()
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 96))", (actor,))  # two tabs at once: one row
        conn.execute(
            """INSERT INTO cycle_audit (cycle_id, action, actor, detail)
               SELECT r.cycle_id, 'report_view', %(actor)s, x.detail
                 FROM report r
                CROSS JOIN LATERAL (SELECT left('report 360 ' || %(via)s || '; report ' || r.audit_ref || %(suffix)s, 200)
                                        AS detail) x
                WHERE r.cycle_id = %(cycle)s AND lower(r.reviewee) = ANY(%(who)s)
                  AND NOT CASE WHEN r.reviewee_person IS NULL THEN lower(r.reviewee) = %(actor)s
                               ELSE r.reviewee_person IS NOT DISTINCT FROM
                                    (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = %(actor)s) END
                  AND NOT EXISTS (SELECT 1 FROM cycle_audit a
                                   WHERE a.cycle_id = r.cycle_id AND a.action = 'report_view' AND a.actor = %(actor)s
                                     AND a.detail = x.detail AND a.at > now() - make_interval(mins => %(mins)s))""",
            {"actor": actor, "via": via, "suffix": suffix, "cycle": str(cycle_id), "mins": REPEAT_MINUTES,
             "who": [r.lower() for r in reviewees]})
