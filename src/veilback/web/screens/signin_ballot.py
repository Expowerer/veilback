"""The "Моя участь" screen (approved mock signin.html): the state
of their anonymous ballot per open form. Read-only: it never issues a ballot and touches no crypto (RULES B, D1, F4, F6,
L1). Server state = the `issuance` row per own assignment (ids only, B8); browser state (a stored, not yet sent
ballot attempt, F6) is shown by `static/js/signin_ballot.js`, because the server must not know it."""
import base64
import hashlib

from fastapi import Depends, Request

from veilback.web.screens.answer_form import ROLE_TITLES, cycle_codes, form_href, link_code_cycle_ids, past_deadline, reviewer_hash
from veilback.web.security import csrf_token
from veilback.web.screens.shell import APP_DIR

BALLOT_JS = APP_DIR / "static" / "js" / "signin_ballot.js"
BALLOT_JS_SRI = "sha384-" + base64.b64encode(hashlib.sha384(BALLOT_JS.read_bytes()).digest()).decode()


def list_ballot_rows(conn, email):
    """Own open assignments of launched cycles with `issued` = an issuance row exists (D1: one ballot per row)."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name AS cycle_name, p.reviewee, p.role, p.done, p.declined, c.closes_at, c.owner_rules,
                  form_cancelled(p.cycle_id, p.reviewee, p.reviewer, p.role) AS cancelled,
                  COALESCE(d.display_name, p.reviewee) AS reviewee_name,
                  (i.cycle_id IS NOT NULL) AS issued
             FROM participant p JOIN cycle c ON c.id = p.cycle_id
             LEFT JOIN directory d ON lower(d.work_email) = lower(p.reviewee)
             LEFT JOIN issuance i ON i.cycle_id = p.cycle_id AND lower(i.reviewer) = lower(p.reviewer)
                                 AND lower(i.reviewee) = lower(p.reviewee) AND i.role = p.role
            WHERE c.status = 'launched' AND p.approved AND lower(p.reviewer) = lower(%s)
            ORDER BY c.name, p.role, p.reviewee""", (email,)).fetchall()


def ballot_state(row) -> str:
    """done = answer sent; issued = ballot taken, answer not sent yet; none = not issued yet."""
    if row["done"]:
        return "done"
    return "issued" if row["issued"] else "none"


def register(app, get_conn, signed_in_email, templates, test_mode: bool, dev_launch: bool = False) -> None:
    @app.get("/app/signin")
    def signin_ballot(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        viewing = getattr(request.state, "view_as", None)  # «view as» shows a declined form like an unanswered one
        rows = [r for r in list_ballot_rows(conn, email) if (viewing or not r.get("declined")) and not (r.get("cancelled") and not r["done"])]
        ids = link_code_cycle_ids([r["cycle_id"] for r in rows if not r["done"]],
                                  {str(r["cycle_id"]): r["cycle_name"] for r in rows}, test_mode, dev_launch)
        codes = cycle_codes(conn, email, ids) if ids else None
        rows = [{**r, "state": ballot_state(r), "past": past_deadline(r), "href": form_href(r["cycle_id"], r["role"], r["reviewee"], codes),
                 "role_title": ROLE_TITLES.get(r["role"], r["role"])} for r in rows]
        rh = reviewer_hash(email)
        for r in rows:
            r["browser_key"] = f"sv-ballot:{rh}:{r['cycle_id']}:{r['role']}:{r['reviewee']}"
        return templates.TemplateResponse(request, "signin_ballot.html", {
            "csrf": csrf_token(request), "email": email, "test_mode": test_mode, "rows": rows,
            "started": any(r["state"] not in ("none", "done") for r in rows),
            "sent": sum(r["state"] == "done" for r in rows), "ballot_js_sri": BALLOT_JS_SRI})
