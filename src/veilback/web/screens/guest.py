"""Reviewers from outside the company (migration 0069). Test and dev run modes only: in real mode `register` is not
called, so none of these routes exists.

The guest session is its own kind: `session["guest"]` = (invitation id, cycle id, start), never `session["email"]`.
`gate` (an app-wide dependency) refuses a guest on EVERY route outside `/app/guest/`, so a new route is closed to guests
without doing anything. Under `/app/guest/` every route after sign-in re-reads the invitation (`current`).

Sign-in: the mailed link is `/app/guest/i#<token>`, so the token reaches no URL the server sees; static/js/guest_link.js
posts it in a request body. Opening changes nothing; a POST mails a 6-digit code; a second POST opens the session. The
code is bound to the browser that asked for it (a random value in its session cookie, which only goes into the code's
keyed hash), so a code read later in a mail log works nowhere else. In test / dev the inviting admin is also shown, once,
a one-time test link that needs no code (no mail may be delivered there). The one-time code is never shown anywhere but
in the mail."""
import base64
import hashlib
import hmac
import re
import secrets
import time
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse

from veilback.core.cycle_kind import step_refusal
from veilback.i18n import tr
from veilback.web import comment_summaries
from veilback.web.settings import share_links_on
from veilback.web import issuance, repo_guest, repo_web
from veilback.web.screens import answer_form as af
from veilback.web.screens.nominate import MAX_PEERS
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PREFIX = "/app/guest/"
OPEN_TO_GUESTS = ("/app/test-mode.css",)  # the test banner's style sheet
SESSION_KEY = "guest"
BROWSER_KEY = "guest_browser"  # binds a mailed code to the browser that asked for it
SESSION_SECONDS = 2 * 3600
REFUSED = "not open to an outside reviewer"
ADMIN_SCOPE = "surveys_admin"
MAX_NAME = 200
_EMAIL = re.compile(r"[a-z0-9._%+'-]+@[a-z0-9-]+(\.[a-z0-9-]+)+")


def gate(request: Request) -> None:
    """Deny by default: with a live guest session only `/app/guest/...` answers. An expired one is dropped."""
    guest = request.session.get(SESSION_KEY)
    if guest is None:
        return
    if not isinstance(guest, dict) or time.time() - float(guest.get("at") or 0) > SESSION_SECONDS:
        request.session.clear()
        return
    path = request.url.path
    if not (path.startswith(PREFIX) or path in OPEN_TO_GUESTS):
        raise HTTPException(status_code=403, detail=REFUSED)


def clean_invite(email: str, name: str):
    """(email, name) or None: one plain address, a name of 1..MAX_NAME printable characters."""
    email = (email or "").strip().lower()
    name = " ".join((name or "").split())
    if len(email) > 254 or not _EMAIL.fullmatch(email) or not name or len(name) > MAX_NAME or not name.isprintable():
        return None
    return email, name


def digest(token: str) -> bytes:
    return hashlib.sha256(token.encode()).digest()


def register(app, repo, get_conn, signed_in_email, *, mode, secret, base_url, master_key=None,
             grepo=repo_guest) -> None:
    key = hashlib.sha256(b"sv-guest-code|" + secret.encode()).digest()
    app.state.guests_on = True  # the setup page shows the list and the form (repo_cycles.list_external)
    importmap_of = af.import_map  # the same vendored files and integrity entries as the staff form
    manifest = __import__("json").loads((af.STATIC / "vendor" / "MANIFEST.json").read_text(encoding="utf-8"))
    form_js_sri = af._sri((af.STATIC / "js" / "answer_form.js").read_bytes())
    importmap = importmap_of(manifest, form_js_sri)
    link_js_sri = af._sri((af.STATIC / "js" / "guest_link.js").read_bytes())

    def code_hash(guest_id, code: str, browser: str) -> bytes:
        return hmac.new(key, f"{guest_id}|{browser}|{code}".encode(), hashlib.sha256).digest()

    def page(request, name, status_code=200, **ctx):
        return templates.TemplateResponse(request, f"guest/{name}", {"csrf": csrf_token(request), **ctx},
                                          status_code=status_code)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)) -> str:
        if ADMIN_SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return email

    def draft_cycle(conn, cycle_id):
        cycle = conn.execute("SELECT id, name, status, real_run FROM cycle WHERE id = %s AND kind = '360'",
                             (cycle_id,)).fetchone()
        if cycle is None:
            raise HTTPException(status_code=404)
        if refusal := step_refusal(cycle, mode):
            raise HTTPException(status_code=409, detail=refusal)
        return cycle

    # --- admin
    @app.post("/app/admin/cycles/{cycle_id}/guest-invite")
    def invite(cycle_id: uuid.UUID, request: Request, reviewee: str = Form(""), email: str = Form(""),
               name: str = Form(""), actor: str = Depends(admin), conn=Depends(get_conn)):
        def back(code):
            return RedirectResponse(f"/app/admin/cycles/{cycle_id}?p={code}", status_code=303)

        cycle = draft_cycle(conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        clean = clean_invite(email, name)
        if clean is None:
            return back("ext_bad")
        token, test_token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        try:
            grepo.invite(conn, cycle_id, reviewee.strip().lower(), clean[0], clean[1], actor, digest(token),
                         digest(test_token), token, MAX_PEERS)
        except grepo.Refused as exc:
            if exc.reason == "not_draft":
                raise HTTPException(status_code=409, detail="the cycle is not a draft") from None
            return back(f"ext_{exc.reason}")
        return page(request, "invited.html", cycle=cycle, email=clean[0],
                    link=f"{base_url}{PREFIX}i#{test_token}")  # shown in this response only

    @app.post("/app/admin/cycles/{cycle_id}/guest-revoke")
    def revoke(cycle_id: uuid.UUID, guest_id: uuid.UUID = Form(), actor: str = Depends(admin),
               conn=Depends(get_conn)):
        draft_cycle(conn, cycle_id)
        done = grepo.revoke(conn, cycle_id, guest_id, actor)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?p={'ext_revoked' if done else 'ext_gone'}",
                                status_code=303)

    # --- sign-in (no session yet)
    @app.get(PREFIX + "i")
    def open_link(request: Request):
        """The token is in the fragment, which never arrives here."""
        return page(request, "signin.html", token=None, test_link=False, step="open", link_js_sri=link_js_sri)

    @app.post(PREFIX + "i")
    def open_token(request: Request, token: str = Form(""), conn=Depends(get_conn)):
        """Changes nothing: mail scanners open links."""
        return page(request, "signin.html", token=token, test_link=grepo.is_pass(conn, digest(token)), step="start")

    @app.post(PREFIX + "i/code")
    def send_code(request: Request, token: str = Form(""), conn=Depends(get_conn)):
        """One answer for every case (unknown link, not started yet, too many requests): no oracle."""
        browser = request.session.get(BROWSER_KEY) or secrets.token_urlsafe(32)
        request.session[BROWSER_KEY] = browser
        guest = grepo.by_token(conn, digest(token))
        if guest is not None:
            code = f"{secrets.randbelow(10 ** 6):06d}"
            grepo.new_code(conn, guest, code_hash(guest["id"], code, browser), code, secrets.token_hex(16))
        return page(request, "signin.html", token=token, test_link=False, step="code")

    def open_session(request: Request, guest_id, cycle_id):
        request.session.clear()  # no fixation, and never a staff and a guest identity together
        request.session[SESSION_KEY] = {"id": str(guest_id), "cycle": str(cycle_id), "at": int(time.time())}
        csrf_token(request)
        return RedirectResponse(PREFIX + "consent", status_code=303)

    @app.post(PREFIX + "i/verify")
    def verify(request: Request, token: str = Form(""), code: str = Form(""), conn=Depends(get_conn)):
        guest = grepo.by_token(conn, digest(token))
        code, browser = code.strip(), request.session.get(BROWSER_KEY) or ""
        if guest is None or not re.fullmatch(r"[0-9]{6}", code) or \
                not grepo.try_code(conn, guest["id"], code_hash(guest["id"], code, browser)):
            return page(request, "signin.html", 400, token=token, test_link=False, step="code", wrong=True)
        return open_session(request, guest["id"], guest["cycle_id"])

    @app.post(PREFIX + "i/enter")
    def enter(request: Request, token: str = Form(""), conn=Depends(get_conn)):
        row = grepo.use_pass(conn, digest(token))
        if row is None:
            return page(request, "signin.html", 400, token=token, test_link=False, step="dead")
        return open_session(request, row["id"], row["cycle_id"])

    # --- the guest session
    def current(request: Request, conn=Depends(get_conn)) -> dict:
        held = request.session.get(SESSION_KEY)
        row = grepo.session_row(conn, held["id"], held["cycle"]) if held else None
        if row is None:
            if held:
                request.session.clear()
            raise HTTPException(status_code=403, detail="not allowed")
        if step_refusal(row, mode):
            raise HTTPException(status_code=403, detail="not allowed")
        return row

    def consented(guest=Depends(current)) -> dict:
        if guest["consent_at"] is None:
            raise HTTPException(status_code=403, detail="consent required")
        return guest

    def form_url(conn, guest) -> str:
        """Test / dev: the link carries the cycle's code in the fragment, as the staff links do."""
        code = af.cycle_codes(conn, guest["email"], [guest["cycle_id"]]).get(str(guest["cycle_id"]))
        return PREFIX + "form" + (f"#k={code}" if code else "")

    @app.get(PREFIX + "consent")
    def consent_page(request: Request, guest=Depends(current), conn=Depends(get_conn)):
        return page(request, "consent.html", guest=guest, no_anonymity=tr(af.NO_ANONYMITY),
                    form_url=form_url(conn, guest) if guest["consent_at"] else None)

    @app.post(PREFIX + "consent")
    def give_consent(request: Request, agree: str = Form(""), guest=Depends(current), conn=Depends(get_conn)):
        if agree != "1":
            return page(request, "consent.html", 400, guest=guest, form_url=None, missing=True,
                        no_anonymity=tr(af.NO_ANONYMITY))
        grepo.consent(conn, guest["id"])
        return RedirectResponse(form_url(conn, guest), status_code=303)

    @app.get(PREFIX + "form")
    def form(request: Request, guest=Depends(current), conn=Depends(get_conn)):
        if guest["consent_at"] is None:
            return RedirectResponse(PREFIX + "consent", status_code=303)
        email, cycle_id, reviewee = guest["email"], guest["cycle_id"], guest["reviewee"]
        review = af.get_review(conn, email, cycle_id, reviewee, "peer")
        if review is None:
            raise HTTPException(status_code=404)
        level = review.get("report_access_level") or "share"
        request.state.importmap = importmap  # its hash goes into this page's CSP
        past = review["cycle_status"] == "launched" and af.past_deadline(review)
        closed = review["cycle_status"] != "launched" or past
        questions, summaries = comment_summaries.form_questions(review, "peer", af.get_questions(conn, cycle_id, "peer"))
        return templates.TemplateResponse(request, "answer_form/form.html", {
            "csrf": csrf_token(request), "guest": True, "review": review, "title": af.ROLE_TITLES["peer"],
            "closed": closed, "past": past, "closes": af.closes_label(review["closes_at"]), "rhash": af.reviewer_hash(email),
            "auto_close": af.auto_closes(review, mode),
            # past the deadline the row stays open: the page's clean-up must not drop a permit an extension can use
            "open_rows": [] if review["done"] or review["cycle_status"] != "launched" else [f"{cycle_id}:peer:{reviewee}"],
            "receipt": False,
            "questions": questions, "summaries": summaries, "scale": [tr(x) for x in af.SCALE], "k_min": af.K_MIN,
            "importmap": importmap, "form_js_sri": form_js_sri,
            "r4": af.r4_for(conn, review, level),
            "level_text": af.level_text(level, review.get("share_announced", True), share_links_on(request),
                                        bool(review.get("owner_rules"))),
            "score_rules": af.scoring_rules(conn, cycle_id, review.get("owner_rules")),
            "no_anonymity": tr(af.NO_ANONYMITY) if review.get("test_keys") else None})

    @app.get(PREFIX + "keys")
    def keys(guest=Depends(consented), conn=Depends(get_conn)):
        rows = repo_web.list_cycle_keys(conn, guest["cycle_id"], guest["email"])
        if not rows:
            raise HTTPException(status_code=403, detail="not allowed")
        return {"keys": [{"role": r["role"], "public_key": base64.b64encode(bytes(r["sign_public_key"])).decode(),
                          "fingerprint": r["sign_fingerprint"]} for r in rows]}

    @app.get(PREFIX + "hpke-key")
    def hpke_key(guest=Depends(consented), conn=Depends(get_conn)):
        row = af.get_hpke_key(conn, guest["cycle_id"], guest["email"])
        if row is None:
            raise HTTPException(status_code=403, detail="not allowed")
        return {"public_key": base64.b64encode(bytes(row["hpke_public_key"])).decode(),
                "fingerprint": row["hpke_fingerprint"]}

    @app.post(PREFIX + "ballots")
    async def ballots(request: Request, guest=Depends(consented), conn=Depends(get_conn)):
        """As the staff issuance, but the target must be the invitation's own assignment."""
        if master_key is None:
            raise HTTPException(status_code=503, detail="issuance is not configured")
        try:
            data = await request.json()
            ok = set(data) == {"reviewee", "role", "blinded"} and all(isinstance(v, str) for v in data.values())
        except (ValueError, TypeError):
            ok = False
        if not ok:
            raise HTTPException(status_code=400, detail="bad request")
        if data["role"] != "peer" or data["reviewee"].lower() != guest["reviewee"].lower():
            raise HTTPException(status_code=403, detail="not allowed")
        try:
            sig = await run_in_threadpool(issuance.issue_ballot, conn, master_key, guest["cycle_id"], guest["email"],
                                          data["reviewee"], "peer", data["blinded"].strip(), repo_web)
        except issuance.NotAllowed:
            raise HTTPException(status_code=403, detail="not allowed") from None
        except issuance.AlreadyIssued:
            raise HTTPException(status_code=409, detail="already issued") from None
        except issuance.BadMessage:
            raise HTTPException(status_code=400, detail="bad request") from None
        return PlainTextResponse(sig)

    @app.post(PREFIX + "done")
    def done(reviewee: str = Form(), role: str = Form(), guest=Depends(consented), conn=Depends(get_conn)):
        if role != "peer" or reviewee.lower() != guest["reviewee"].lower() or \
                not repo_web.mark_done(conn, guest["cycle_id"], guest["email"], reviewee, role):
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(PREFIX + "submitted", status_code=303)

    @app.get(PREFIX + "submitted")
    def submitted(request: Request, guest=Depends(current)):
        return page(request, "submitted.html")

    @app.post(PREFIX + "logout")
    def logout(request: Request):
        request.session.clear()
        return page(request, "signin.html", token=None, test_link=False, step="bye")
