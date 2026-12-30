"""«Повідомити про проблему» on the report page (migration 0311): a short text for the support contact. The sender job
mails it. It opens nothing and carries nothing of the report: the cycle, who wrote and the text."""
import re
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import report_address

MAX_TEXT = 500
# the setting is free text shown in the menu: the letter goes to the first mail address in it
ADDRESS = re.compile(r"[^\s@<>(),;:\"']+@[^\s@<>(),;:\"']+\.[^\s@<>(),;:\"'.]+")


def support_address(app) -> str | None:
    found = ADDRESS.search((getattr(app.state, "support", None) or ("",))[0] or "")
    return found[0] if found else None


def panel(request: Request, cycle_id, link_key, is_hr=False):
    """What `_report_problem.html` shows, or None: no support address, no button (HR reads that the address is not
    set)."""
    if not support_address(request.app):
        return {"unset": True} if is_hr else None
    return {"cycle_id": cycle_id, "key": link_key, "max": MAX_TEXT, "result": request.query_params.get("problem")}


def register(app, get_conn, signed_in_email):
    whose = report_address.reviewee(get_conn, signed_in_email)

    @app.post(report_address.ROUTE + "/problem")
    def send(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose), text: str = Form(""),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        to = support_address(request.app)
        if not to or not request.app.state.report_opens(request, conn, email, cycle_id, reviewee):
            raise HTTPException(status_code=403, detail="not allowed")
        text = text.replace("\r\n", "\n").replace("\x00", "").strip()
        result = conn.execute("SELECT report_problem_add(%s, %s, %s, %s) AS r", (email, cycle_id, to, text)).fetchone()["r"]
        if result == "empty":
            raise HTTPException(status_code=400, detail=tr("Напишіть, що сталося, до 500 символів."))
        return RedirectResponse(f"{report_address.here(request)}?problem={'sent' if result == 'ok' else 'limit'}#problem",
                                status_code=303)
