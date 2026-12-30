"""«Код циклу»: the page where a seated key holder gets the cycle's verification code and records that it was posted.

The app never gives a respondent of a real cycle the code, because a server that swapped the keys would hand out a matching
code too. The holders publish it: each one's BROWSER computes it from the public keys (static/js/holder_code.js, the answer
form's own functions), they compare it with each other, one posts one identical link for all staff. The server side here
serves public keys and stores the fact «Код оголошено»; it never computes, stores or logs the code."""
import base64
import json
import uuid

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.core import cycle_kind
from veilback.web import holders
from veilback.web.screens import answer_form
from veilback.web.screens.holder_keys import ADMIN_SCOPE, SCOPE
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

JS_DIR = answer_form.STATIC / "js"
# announce_code.js is loaded by the landing and the reviews page, whose routes belong to other modules
templates.env.globals["announce_js_sri"] = answer_form._sri((JS_DIR / "announce_code.js").read_bytes())
templates.env.globals["own_shared_js_sri"] = answer_form._sri((JS_DIR / "own_shared.js").read_bytes())  # _own_shared_note.html


def list_seats(conn, email):
    """The launched 360 cycles in which this PERSON holds a seat (person_key, so a renamed address keeps the seat), with the
    announcement if there is one."""
    return conn.execute(
        """SELECT c.id AS cycle_id, c.name, c.real_run, h.idx, lower(d.work_email) AS holder_email, a.announced_at,
                  COALESCE(p.display_name, a.holder_email) AS announced_by
             FROM cycle_holder h JOIN directory d ON d.person_key = h.person_key JOIN cycle c ON c.id = h.cycle_id
             LEFT JOIN cycle_code_announced a ON a.cycle_id = c.id
             LEFT JOIN directory p ON lower(p.work_email) = a.holder_email
            WHERE lower(d.work_email) = lower(%s) AND c.status = 'launched' AND c.kind = '360'
            ORDER BY c.name, c.id""", (email,)).fetchall()


def public_keys(conn, cycle_id) -> dict:
    """The five public keys the code covers, in the shape the answer form's check reads. Nothing private is selected."""
    def item(key, fingerprint):
        return {"public_key": base64.b64encode(bytes(key)).decode(), "fingerprint": fingerprint}
    roles = conn.execute("SELECT role, sign_public_key, sign_fingerprint FROM cycle_role_key WHERE cycle_id = %s ORDER BY role",
                         (cycle_id,)).fetchall()
    answer = conn.execute("SELECT hpke_public_key, hpke_fingerprint FROM cycle_key WHERE cycle_id = %s", (cycle_id,)).fetchone()
    return {"keys": [{"role": r["role"], **item(r["sign_public_key"], r["sign_fingerprint"])} for r in roles],
            "hpke": item(answer["hpke_public_key"], answer["hpke_fingerprint"]) if answer else None}


def announce_state(conn, cycle_id) -> dict | None:
    """What the launch and progress pages say about «Код циклу»: only a launched 360 cycle with people as holders."""
    if conn is None:  # unit tests without a database
        return None
    cycle = conn.execute("SELECT c.real_run, a.announced_at FROM cycle c LEFT JOIN cycle_code_announced a ON a.cycle_id = c.id "
                         "WHERE c.id = %s AND c.status = 'launched' AND c.kind = '360' AND NOT c.test_keys",
                         (cycle_id,)).fetchone()
    names = [h["name"] for h in holders.list_cycle_holders(conn, cycle_id)] if cycle else []
    if not names:
        return None
    return {"names": names, "real": cycle["real_run"], "announced": answer_form.closes_label(cycle["announced_at"])}


def announce(conn, seat) -> bool:
    """Once per cycle: the first holder's click writes the row and the audit entry, any later one changes nothing."""
    with conn.transaction():
        new = conn.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email) VALUES (%s, %s, %s) "
                           "ON CONFLICT DO NOTHING", (seat["cycle_id"], seat["idx"], seat["holder_email"])).rowcount == 1
        if new:
            holders.audit(conn, seat["cycle_id"], "announce_code", seat["holder_email"])
    return new


def page_import_map() -> str:
    """The answer form's import map (this page runs its functions) plus the integrity of the page's own script."""
    manifest = json.loads((answer_form.STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    m = json.loads(answer_form.import_map(manifest, answer_form._sri((JS_DIR / "answer_form.js").read_bytes())))
    m["integrity"]["/app/static/js/holder_code.js"] = answer_form._sri((JS_DIR / "holder_code.js").read_bytes())
    return json.dumps(m, sort_keys=True, separators=(",", ":"))


def register(app, repo, get_conn, signed_in_email, *, cycles_repo, base_url):
    """`cycles_repo` is part of the call in web.py; the seat query already returns what the admission check needs."""
    importmap = page_import_map()
    js_sri = answer_form._sri((JS_DIR / "holder_code.js").read_bytes())

    def seats(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)) -> dict:
        """{cycle id: seat} of the signed-in holder, only cycles this process may act on. No seat = no page."""
        scopes = repo.get_scopes(conn, email)
        if SCOPE not in scopes or ADMIN_SCOPE in scopes:  # U3, as on the key page
            raise HTTPException(status_code=403, detail="not allowed")
        mine = {s["cycle_id"]: s for s in list_seats(conn, email)
                if cycle_kind.step_refusal(s, request.app.state.run_mode) is None}
        return mine  # none: the page says so, every action needs a seat

    def seat(cycle_id: uuid.UUID, mine: dict = Depends(seats)) -> dict:
        if cycle_id not in mine:
            raise HTTPException(status_code=403, detail="not allowed")
        return mine[cycle_id]

    @app.get("/app/holder/code")
    def code_page(request: Request, mine: dict = Depends(seats)):
        request.state.importmap = importmap  # the CSP allows exactly this import map
        return templates.TemplateResponse(request, "holder_code.html", {
            "importmap": importmap, "code_js_sri": js_sri, "csrf": csrf_token(request), "base_url": base_url,
            "place": request.app.state.announce_place,
            "cycles": [dict(s, announced=answer_form.closes_label(s["announced_at"])) for s in mine.values()]})

    @app.get("/app/holder/code/{cycle_id}/keys")
    def code_keys(seat: dict = Depends(seat), conn=Depends(get_conn)):
        return public_keys(conn, seat["cycle_id"])

    @app.post("/app/holder/code/{cycle_id}/announced")
    def announced(seat: dict = Depends(seat), conn=Depends(get_conn)):
        try:
            announce(conn, seat)
        except psycopg.errors.RaiseException:  # the 0059 guard: the cycle was closed, or the seat lost, since the check above
            raise HTTPException(status_code=409, detail="the cycle is no longer open") from None
        return RedirectResponse("/app/holder/code", status_code=303)
