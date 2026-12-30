"""HR closes ONE published report and opens it again, with a reason (migration 0310). The database function decides who may
(the HR right, the HR list of a cycle with the new rules, never one's own report) and logs every step."""
import uuid

from fastapi import Depends, Form, HTTPException
from fastapi.responses import RedirectResponse

from veilback.core.cycle_kind import step_refusal
from veilback.core.notify import KYIV
from veilback.i18n import tr
from veilback.web import repo_calibrate, repo_report
from veilback.web.holders import is_system_person

MAX_REASON = 500


def card(conn, cycle_id, email) -> list[dict]:
    """The published reports of a cycle whose access is not closed as a whole: name, `own`, and the closing, if any."""
    rows = conn.execute(
        """SELECT r.reviewee, COALESCE(p.display_name, d.display_name, r.reviewee) AS name, r.access_closed_at AS at,
                  r.access_closed_reason AS reason,
                  COALESCE((SELECT w.display_name FROM directory w WHERE lower(w.work_email) = r.access_closed_by
                             ORDER BY w.work_email LIMIT 1), r.access_closed_by) AS who,
                  COALESCE(r.reviewee_person = """ + repo_report.ME + """, false) OR lower(r.reviewee) = lower(%s) AS own
             FROM report r JOIN cycle c ON c.id = r.cycle_id
             LEFT JOIN directory p ON p.person_key = r.reviewee_person
             LEFT JOIN directory d ON lower(d.work_email) = lower(r.reviewee)
            WHERE r.cycle_id = %s AND r.released_at IS NOT NULL AND c.trial_owner IS NULL
              AND """ + repo_report.CYCLE_OPEN + " ORDER BY name, r.reviewee", (email, email, cycle_id)).fetchall()
    return [{**r, "at": r["at"] and r["at"].astimezone(KYIV)} for r in rows]


def set_closed(conn, email, cycle_id, reviewee, closed: bool, reason: str) -> str:
    """'ok' | 'refused' | 'reason' | 'status'."""
    if is_system_person(email):
        return "refused"
    return conn.execute("SELECT set_report_access_closed(%s, %s, %s, %s, %s) AS r",
                        (email, cycle_id, reviewee, closed, reason)).fetchone()["r"]


def register(app, get_conn, signed_in_email, repo, mode):
    @app.post("/app/results/report-access")
    def change(cycle: uuid.UUID = Form(...), reviewee: str = Form(""), action: str = Form(""), reason: str = Form(""),
               email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if "surveys_hr" not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        if action not in ("close", "open"):
            raise HTTPException(status_code=400, detail="bad request")
        found = repo_calibrate.get_cycle(conn, cycle)  # None also for a cycle whose access is closed as a whole
        if found is None:
            raise HTTPException(status_code=404)
        if refusal := step_refusal(found, mode):
            raise HTTPException(status_code=409, detail=tr(refusal))
        result = set_closed(conn, email, cycle, reviewee, action == "close", reason.replace("\x00", ""))
        if result == "refused":
            raise HTTPException(status_code=403, detail="not allowed")
        if result == "reason":
            raise HTTPException(status_code=400, detail=tr("Напишіть причину, до 500 символів."))
        if result != "ok":
            raise HTTPException(status_code=409, detail="the report is not in the state this step needs")
        return RedirectResponse(f"/app/results?tab=rel&cycle={cycle}&saved=1#report-access", status_code=303)
