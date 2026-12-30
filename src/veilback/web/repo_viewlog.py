"""One audit row for every opening of someone else's 360 report (migration 0096). Runs as `surveys_web`.

The row says who (the really signed-in address), when, and which report by its random `audit_ref`: never a name or an
address of the person it is about. A person's own report is not logged. A repeat by the same person, of the same
report, through the same kind of screen within `REPEAT_MINUTES` counts once (a reload, a tab switch), except in a cycle
with the rules of 0190, where every opening is a row. The row is
written before anything is shown: if it cannot be written, the page fails. `reviewees` are the addresses as the
report rows hold them (`report.reviewee`), never today's directory address: one that matches no report of the cycle
fails the page too. Under view-as of the person the report is about, the viewed address is left out of the row."""

from veilback.i18n import tr

REPEAT_MINUTES = 10
PAGE, SHARED, CALIBRATION, TEAM, NINEBOX = "page", "shared link", "calibration table", "team list", "9-box"
COMPARISON = "comparison"  # an earlier report shown next to the one that was opened
OWN_SHARE = "own share"  # a report its person opened to this reader (0300)
TEAM_REPORT, HEATMAP = "team report", "heat map"  # the scores of many named people on one page
ASSISTANT = "assistant"  # read by the viewer's own assistant (screens/assistant.py): replaces the screen's own name
SCREENS = {PAGE: "Звіт", SHARED: "Звіт за посиланням", CALIBRATION: "Таблиця оцінок", TEAM: "Моя команда",
           NINEBOX: "9-box", COMPARISON: "Порівняння з попереднім циклом",
           TEAM_REPORT: "Звіт команди", HEATMAP: "Теплова карта за людьми", ASSISTANT: "Асистент",
           OWN_SHARE: "Звіт, відкритий самим працівником"}
SHOWN = 100  # the newest lines HR sees


def actor_of(request, email) -> tuple[str, str]:
    """(the real person, the detail suffix): under view-as and while acting the actor is who really signed in."""
    if now := getattr(getattr(request, "state", None), "act_as", None):
        return now["real"], f"; act-as {email}"[:120]
    if request.session.get("view_as"):
        return request.session["email"], f"; view-as {email}"[:120]
    return email, ""


def record(conn, request, email, cycle_id, reviewees, via) -> None:
    reviewees = list(reviewees)
    if not reviewees:
        return
    via = getattr(getattr(request, "state", None), "view_via", None) or via
    actor, suffix = actor_of(request, email)
    actor = actor.lower()
    viewed = email.lower() if suffix else None
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 96))", (actor,))  # two tabs at once: one row
        unknown = conn.execute(
            """SELECT 1 FROM unnest(%s::text[]) w(address)
                WHERE NOT EXISTS (SELECT 1 FROM report r WHERE r.cycle_id = %s AND lower(r.reviewee) = lower(w.address))
                LIMIT 1""", (reviewees, str(cycle_id))).fetchone()
        if unknown:  # the row would be missing: nothing is shown
            raise LookupError("view log: no report for an address that is about to be shown")
        conn.execute(
            """INSERT INTO cycle_audit (cycle_id, action, actor, detail)
               SELECT r.cycle_id, 'report_view', %(actor)s, x.detail
                 FROM report r
                CROSS JOIN LATERAL (SELECT left('report 360 ' || %(via)s || '; report ' || r.audit_ref
                        || CASE WHEN CASE WHEN r.reviewee_person IS NULL THEN lower(r.reviewee) = %(viewed)s::text
                                          ELSE r.reviewee_person IS NOT DISTINCT FROM (SELECT d.person_key FROM directory d
                                                                    WHERE lower(d.work_email) = %(viewed)s::text) END
                                THEN %(bare)s ELSE %(suffix)s END, 200) AS detail) x
                WHERE r.cycle_id = %(cycle)s AND lower(r.reviewee) = ANY(%(who)s)
                  AND NOT CASE WHEN r.reviewee_person IS NULL THEN lower(r.reviewee) = %(actor)s
                               ELSE r.reviewee_person IS NOT DISTINCT FROM
                                    (SELECT d.person_key FROM directory d WHERE lower(d.work_email) = %(actor)s) END
                  AND (EXISTS (SELECT 1 FROM cycle oc WHERE oc.id = r.cycle_id AND oc.owner_rules)
                       OR NOT EXISTS (SELECT 1 FROM cycle_audit a
                                   WHERE a.cycle_id = r.cycle_id AND a.action = 'report_view' AND a.actor = %(actor)s
                                     AND a.detail = x.detail AND a.at > now() - make_interval(mins => %(mins)s)))""",
            {"actor": actor, "viewed": viewed, "via": via, "suffix": suffix, "bare": suffix.rpartition(" ")[0],
             "cycle": str(cycle_id), "mins": REPEAT_MINUTES,
             "who": [r.lower() for r in reviewees]})


def openings(conn, cycle_id) -> list[dict]:
    """For HR: who opened whose report, when and on which screen, newest first. One line per person, screen and minute;
    a screen that shows many people at once (the table of scores) is one line with their number."""
    rows = conn.execute(
        """SELECT date_trunc('minute', a.at) AS at, COALESCE(max(w.display_name), a.actor) AS who,
                  substring(a.detail FROM '^report 360 (.*?); report ') AS via, count(DISTINCT r.reviewee) AS n,
                  max(COALESCE(d.display_name, r.reviewee)) AS person,
                  (count(DISTINCT a.id) / count(DISTINCT r.reviewee))::integer AS times  -- equal openings of the minute
             FROM cycle_audit a
             JOIN report r ON r.cycle_id = a.cycle_id AND r.audit_ref::text = substring(a.detail FROM '; report ([0-9a-f-]{36})')
             LEFT JOIN directory d ON d.person_key = r.reviewee_person
             LEFT JOIN directory w ON lower(w.work_email) = a.actor
            WHERE a.cycle_id = %s AND a.action = 'report_view'
            GROUP BY 1, a.actor, 3, CASE WHEN a.detail LIKE ANY(%s) THEN NULL ELSE r.reviewee END
            ORDER BY 1 DESC, 2, 3, 5 LIMIT %s""",
        (str(cycle_id), [f"report 360 {v};%" for v in (CALIBRATION, TEAM, NINEBOX, TEAM_REPORT, HEATMAP)], SHOWN)).fetchall()
    return [{**r, "person": r["person"] if r["n"] == 1 else None, "screen": tr(SCREENS.get(r["via"], "Звіт"))} for r in rows]
