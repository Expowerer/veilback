"""The tab «Звіти» of one cycle: one list, the state of each report in plain words, filtered by state. No figure of any
report is read here, so there is nothing to record in the log of openings. The administrator of the cycle and HR.

A person nobody answered about has no report: as on «Результати циклу», only HR is told that."""
import uuid

from fastapi import Depends, HTTPException, Request

from veilback.core import cycle_stage
from veilback.i18n import tr
from veilback.web import cycle_access, cycle_frame, repo_report
from veilback.web.screens.shell import templates

PATH = "/app/admin/cycles/{cycle_id}/reports"
STATES = {"waiting": ("", "Чекає на відкриття"), "checking": ("warn", "На перевірці"), "checked": ("brand", "Перевірено"),
          "ready": ("brand", "Готовий, не відкрито"), "opened": ("ok", "Відкрито"), "read": ("ok", "Прочитано"),
          "none": ("", "Звіту немає")}


def people(conn, cycle_id, email) -> list:
    """Everybody under review with the state columns of their report, if there is one."""
    return conn.execute(
        """WITH rated AS (SELECT DISTINCT lower(reviewee) AS reviewee FROM participant WHERE cycle_id = %s AND approved),
                rep AS (SELECT r.reviewee, r.reviewee_person, r.checked_at, r.released_at, """ + repo_report.ACKNOWLEDGED + """ AS acknowledged_at
                          FROM report r WHERE r.cycle_id = %s AND """ + repo_report.OPEN_REPORT + """)
           SELECT coalesce(rep.reviewee, rated.reviewee) AS reviewee,
                  coalesce(p.display_name, d.display_name, rep.reviewee, rated.reviewee) AS name,
                  rep.reviewee IS NOT NULL AS has_row, rep.checked_at, rep.released_at, rep.acknowledged_at,
                  coalesce(rep.reviewee_person = """ + repo_report.ME + """, false)
                      OR coalesce(lower(rep.reviewee), rated.reviewee) = lower(%s) AS own
             FROM rated FULL JOIN rep ON lower(rep.reviewee) = rated.reviewee
             LEFT JOIN directory p ON p.person_key = rep.reviewee_person
             LEFT JOIN directory d ON lower(d.work_email) = coalesce(lower(rep.reviewee), rated.reviewee)
            ORDER BY 2, 1""", (cycle_id, cycle_id, email, email)).fetchall()


def may_read(conn, cycle, reviewee, email, own: bool) -> bool:
    """With the rules of 0190 the HR right alone opens nothing: the report page asks the same."""
    if own or not cycle.get("owner_rules"):
        return True
    return bool(repo_report.hr_scores_report(conn, cycle["id"], reviewee, email)) \
        or repo_report.is_manager_of(conn, email, cycle["id"], reviewee)


def listing(conn, cycle: dict, email: str, hr: bool) -> dict:
    """`cycle` = `cycle_frame.read` with `ack_enabled`. The rows and the states present, in their order."""
    found = people(conn, cycle["id"], email)
    results = bool((cycle.get("reports") or {}).get("n"))
    rows = []
    for r in found:
        state = cycle_stage.report_state(bool(cycle.get("report_check")), bool(cycle.get("ack_enabled")), r["has_row"],
                                         r["checked_at"], r["released_at"], r["acknowledged_at"])
        if results and not r["has_row"]:
            if not hr:
                continue
            state = "none"
        rows.append({"reviewee": r["reviewee"], "name": r["name"], "own": r["own"], "state": state,
                     "chip": (STATES[state][0], tr(STATES[state][1])),
                     # the report page decides who reads; HR gets the way to it once it exists
                     "link": hr and r["has_row"] and not (r["own"] and r["released_at"] is None)
                     and may_read(conn, cycle, r["reviewee"], email, r["own"])})
    present = [(key, tr(label), sum(x["state"] == key for x in rows)) for key, (_, label) in STATES.items()]
    return {"rows": rows, "states": [s for s in present if s[2]]}


def register(app, repo, get_conn, signed_in_email):
    def reader(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not {cycle_access.ADMIN, cycle_access.HR} & set(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        return conn

    @app.get(PATH)
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(reader)):
        cycle = cycle_frame.read(conn, cycle_id)
        if cycle is None or cycle_access.hidden_draft(conn, cycle_id, cycle, cycle_access.reader(request)):
            raise HTTPException(status_code=404)
        cycle["ack_enabled"] = conn.execute("SELECT ack_enabled FROM cycle WHERE id = %s", (cycle_id,)).fetchone()["ack_enabled"]
        frame = cycle_frame.build(request, conn, cycle, "reports")
        if frame is None:  # HR without the right here, or an administrator of another cycle: as if there is no cycle
            raise HTTPException(status_code=404)
        hr = cycle_access.HR in request.state.scopes
        found = listing(conn, cycle, cycle_access.reader(request), hr)
        wanted = request.query_params.get("state")
        wanted = wanted if wanted in STATES else None
        return templates.TemplateResponse(request, "cycle_reports.html", {
            "frame": frame, "cycle": cycle, "hr": hr, "wanted": wanted, "states": found["states"], "total": len(found["rows"]),
            "people": [r for r in found["rows"] if wanted in (None, r["state"])],
            "results": bool((cycle.get("reports") or {}).get("n"))})
