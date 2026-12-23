"""Surveys web ASGI app (RULES W1-W5, G5). Every route lives under /app/ (W2). Connects only as `surveys_web`
(`veilback.web.db`), reads grants only from the synced copy (W4), imports nothing from the host application (W1)."""
import base64
import hashlib
import importlib
import importlib.util
import json
import os
import re
import uuid
from urllib.parse import urlsplit

from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

import logging

from veilback.core import cycle_kind, db_guard
from veilback.core.report_crypto import ReportKeyError
from veilback.core.run_mode import REAL, RunModeError, mode_for, run_mode, startup_line
from veilback import i18n
from veilback.i18n import tr
from veilback.web import auth, db, dev_gate, report_seal, issuance, labels, repo_cycles, repo_pulse, repo_report, repo_web
from veilback.web.screens import account, add_people, assistant, answer_form, cycle_export, cycle_setup, guest, heatmap, holder_keys, launch, nominate, progress, pulse, pulse_admin, receipt, reissue, report, report_blocks, report_export, results, signin_ballot, system, team, trust, unlock, view_as
from veilback.web.screens import cycle_copy, cycle_manage, employees, groups, participant_preview, people, shell
from veilback.web.screens.shell import templates
from veilback.web.security import csp_middleware, csrf_token, require_csrf
from veilback.web.settings import (
    LOGIN_COOKIE_MAX_AGE_SECONDS, LOGIN_COOKIE_NAME, SESSION_COOKIE_NAME, SESSION_COOKIE_PATH, SESSION_MAX_AGE_SECONDS, Settings, load_settings,
)

ROLES = ("self", "manager", "manager2", "peer", "report")
SIGN_IN_FAILED = "Не вдалося увійти. Спробуйте ще раз; якщо не вийде, зверніться до HR."
SIGN_IN_FOREIGN = "Не вдалося увійти. Потрібен робочий акаунт компанії: увійдіть ним або зверніться до HR."
FOREIGN_REASONS = ("guest_account", "wrong_tenant", "no_email_claim")  # trying again cannot help these
# W3: screen -> the R1 scope that opens it (employee/manager views need no scope).
SCREEN_SCOPES = {
    "admin": "surveys_admin", "hr": "surveys_hr", "ninebox": "surveys_ninebox",
    "heatmap": "surveys_exec", "exec": "surveys_exec", "holder": "surveys_key_holder",
}
# Test mode only. The banner goes on every HTML page; the only launch step that exists
# in test mode refuses any cycle whose name does not start with TEST_CYCLE_PREFIX (a real cycle).
BANNER_TEXT = "ТЕСТОВИЙ РЕЖИМ: реальні оцінювання не збираються. Усі дані вигадані."
BANNER_HTML = f'<div class="test-mode-banner" role="alert">{BANNER_TEXT}</div>'
BANNER_CSS = (".test-mode-banner{position:sticky;top:0;z-index:9999;background:#b00020;color:#fff;"
              "font:700 14px/1.4 sans-serif;text-align:center;padding:6px 10px}\n"
              ".top{top:31px}.side{top:31px;height:calc(100vh - 31px)}\n")  # the shell's sticky bars sit below it
TEST_CYCLE_PREFIX = "TEST"


class RealLaunchRefused(Exception):
    """Test mode launches test cycles only."""


ROLE_LABELS = {"surveys_hr": "HR", "surveys_admin": "Адмін циклів", "surveys_exec": "Керівництво",
               "surveys_key_holder": "Тримач ключа", "surveys_ninebox": "9-box"}


def list_test_users(conn):
    """Test mode only: every directory person with their surveys rights as plain role labels (who is HR, exec...)."""
    rows = conn.execute(
        "SELECT d.work_email, d.display_name, COALESCE(array_agg(g.scope ORDER BY g.scope) "
        "FILTER (WHERE g.scope IS NOT NULL), '{}') AS scopes FROM directory d "
        "LEFT JOIN directory_grant g ON lower(g.email) = lower(d.work_email) "
        "GROUP BY d.work_email, d.display_name "
        "ORDER BY (count(g.scope) = 0), d.display_name").fetchall()
    return [dict(r, roles=[tr(ROLE_LABELS.get(s, s)) for s in r["scopes"]]) for r in rows]


def inject_banner(html: str) -> str:
    html = re.sub(r"(<body[^>]*>)", lambda m: m.group(1) + BANNER_HTML.replace(BANNER_TEXT, tr(BANNER_TEXT)), html, count=1, flags=re.I)
    return html.replace("</head>", '<link rel="stylesheet" href="/app/test-mode.css"></head>', 1)


def launch_test_cycle(conn, cycle_id, master_key, repo=repo_web, cycles_repo=repo_cycles, bits=4096) -> str:
    """The test-only launch step: role signing keys + the cycle's HPKE key, then draft -> launched. Returns the
    HPKE private key (hex, shown once; the POC has no key-holder ceremony). HARD CHECKS, before anything is written:
    the process must run in test mode (env SURVEYS_TEST_MODE=1) AND the cycle must be named TEST...; otherwise
    RealLaunchRefused. So the private key (which breaks anonymity, RULES K/S) can never leave a real deployment or a
    real cycle. Used only by the seed scripts and tests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

    if run_mode(os.environ) != "test":
        raise RealLaunchRefused("not in test mode")

    cycle = cycles_repo.get_cycle(conn, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404)
    if not str(cycle["name"]).startswith(TEST_CYCLE_PREFIX):
        raise RealLaunchRefused(cycle["name"])
    if cycle["status"] != "draft":
        raise HTTPException(status_code=409, detail="the cycle is not a draft")
    sk = X25519PrivateKey.generate()
    pub = sk.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    priv = sk.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    signing_keys = repo.generate_role_keys(master_key, bits)  # a minute or more: no transaction and no lock held
    with conn.transaction():
        db_guard.take_transition_lock(conn)
        repo.store_role_keys(conn, cycle_id, signing_keys)
        conn.execute("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, %s)",
                     (cycle_id, pub, hashlib.sha256(pub).hexdigest()))
        conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cycle_id,))
    return priv.hex()


PAGE_ERRORS = {403: ("Немає доступу", "У вас немає права відкрити цю сторінку."),
               404: ("Сторінку не знайдено", "Такої сторінки немає, або вона вам недоступна."),
               503: ("Дані прав застаріли", "Дані прав доступу давно не оновлювалися. Спробуйте пізніше.")}


def wants_page(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "") and not request.url.path.startswith("/b/")


HOLDER_CODE_SCREEN = "veilback.web.screens.holder_code"


def holder_code_screen():
    """The holder page «Код циклу», or None while the package does not contain it: no module = no route. A module that is
    there but does not import raises, so a broken screen is never skipped silently."""
    return importlib.import_module(HOLDER_CODE_SCREEN) if importlib.util.find_spec(HOLDER_CODE_SCREEN) else None


def create_app(settings: Settings, connect=None, repo=repo_web, msal_app=None, master_key=None,
               cycles_repo=repo_cycles) -> FastAPI:
    """`connect()` returns a context manager yielding a connection (default: the real surveys_web connection).
    `master_key` decrypts a role signing key per issuance request; None = issuance answers 503."""
    connect = connect or (lambda: db.connect(settings.database_url))
    test_mode = settings.test_mode
    mode = mode_for(test_mode, settings.dev_test_launch)  # both on = refuse to build the app
    if settings.real_cycles and (mode != REAL or master_key is None):
        raise RunModeError("real cycles need real mode and the master key")
    logging.getLogger("surveys.web").info(startup_line(mode, settings.real_cycles))
    logging.getLogger("surveys.web").info("manual score change: %s", "on" if settings.manual_scores else "off")
    if not test_mode:  # test mode has no Entra; building the client would also call out
        msal_app = msal_app or auth.build_msal_app(
            settings.entra_client_id, settings.entra_tenant_id, settings.entra_client_secret)
    stash = auth.FlowStash()

    def log_signin_failure(reason: str) -> None:
        """A failed sign-in leaves ONE line with a fixed reason class: never the address, token or any claim value."""
        logging.getLogger("surveys.web").warning("sign-in failed: reason=%s", reason)

    redirect_uri = f"{settings.base_url}/app/auth/callback"

    def signed_in_language(request: Request, conn, email: str, response: Response) -> Response:
        """After a sign-in: the saved language becomes the browser's cookie (same attributes as shell.js); with none
        saved, the cookie's value is saved. Never blocks the sign-in: on an error the page keeps the browser's language."""
        try:
            saved = repo.sign_in_language(conn, email, request.cookies.get(i18n.COOKIE))
        except Exception as exc:
            logging.getLogger("surveys.web").warning("saved language not applied: %s", type(exc).__name__)
            return response
        if saved in i18n.LANGS:
            response.set_cookie(i18n.COOKIE, saved, max_age=31536000, path="/app", secure=not test_mode, samesite="lax")
        return response

    # view-as: only on dev (SURVEYS_DEV_TEST_LAUNCH=1, surveys_dev) or in test mode, only for the allowlist
    # and only when impersonation is switched on (real-cycle mode = off: the routes do not exist)
    view_as_admins = (settings.view_as_admins if settings.impersonation and (test_mode or settings.dev_test_launch)
                      else frozenset())
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None,
                  dependencies=[Depends(guest.gate), Depends(require_csrf), Depends(view_as.refuse_writes)])
    app.state.view_as_admins = view_as_admins
    # What every screen may read at request time (request.app.state), set before any screen registers:
    app.state.run_mode = mode  # with core/cycle_kind.py: launch_refusal(cycle, run_mode, real_cycles), step_refusal(cycle, run_mode)
    app.state.real_cycles = settings.real_cycles  # gates LAUNCH only
    app.state.manual_scores = settings.manual_scores  # off: no screen offers a score change and the save route refuses
    app.state.announce_place = settings.announce_place  # where the holders post the cycle code
    app.state.share_links = settings.share_links  # off: no screen offers or opens a report link
    app.state.assistant = settings.assistant  # off: no assistant route, no account section, no cycle switch
    app.state.support = (settings.support_contact, settings.support_response)  # menu and error pages
    app.add_middleware(  # W2
        SessionMiddleware, secret_key=settings.session_secret, session_cookie=SESSION_COOKIE_NAME,
        path=SESSION_COOKIE_PATH, same_site="lax", https_only=not test_mode,  # test mode: http://localhost tunnel
        max_age=SESSION_MAX_AGE_SECONDS,
    )
    csp_middleware(app)  # W5

    def refusal_page(request, status, detail):
        """400 / 409 / 422 of a page route: a plain sentence and a way back."""
        ref = urlsplit(request.headers.get("referer", ""))
        same = ref.netloc in ("", request.url.netloc) and ref.path.startswith("/app/")
        back = ref.path + (f"?{ref.query}" if ref.query else "") if same else "/app/"
        return templates.TemplateResponse(request, "error.html", {
            "heading": tr("Дію не виконано"), "text": labels.error_text(status, detail), "back": back}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError):
        if wants_page(request):
            return refusal_page(request, 422, None)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(ReportKeyError)
    async def report_key_missing(request: Request, exc: ReportKeyError):
        """0095: a missing or wrong report key. Fixed page, the reason (never content or a key) goes to the log."""
        logging.getLogger("surveys.web").error("report key: %s", exc)
        text = tr("Звіти зараз недоступні: ключ звітів не налаштований або не той. Зверніться до адміністратора.")
        if wants_page(request):
            return templates.TemplateResponse(request, "error.html",
                                              {"heading": tr("Дію не виконано"), "text": text}, status_code=503)
        return PlainTextResponse(text, status_code=503)

    @app.exception_handler(StarletteHTTPException)
    async def page_errors(request: Request, exc: StarletteHTTPException):
        """Browser page requests (Accept: text/html) get a sign-in redirect / a Ukrainian page; API and fetch routes
        (Accept */*, JSON) and the /b/ ballot API keep the JSON answer."""
        if wants_page(request) and (exc.status_code == 401 or exc.status_code in PAGE_ERRORS):
            if exc.status_code == 401:
                return RedirectResponse("/app/", status_code=303)
            heading, text = (tr(x) for x in PAGE_ERRORS[exc.status_code])
            if isinstance(exc, view_as.ViewAsReadOnly):
                heading, text = tr("Лише для читання"), exc.detail
            return templates.TemplateResponse(request, "error.html", {"heading": heading, "text": text},
                                              status_code=exc.status_code)
        if wants_page(request) and exc.status_code in labels.ERROR_BY_STATUS:
            return refusal_page(request, exc.status_code, exc.detail)
        return await http_exception_handler(request, exc)
    if test_mode:
        @app.middleware("http")
        async def test_banner(request, call_next):
            response = await call_next(request)
            if not response.headers.get("content-type", "").startswith("text/html"):
                return response
            body = b"".join([chunk async for chunk in response.body_iterator]).decode("utf-8")
            out = Response(inject_banner(body), status_code=response.status_code)
            out.raw_headers = [(k, v) for k, v in response.raw_headers if k.lower() != b"content-length"] + [
                (b"content-length", str(len(out.body)).encode())]
            return out

        @app.get("/app/test-mode.css")
        def banner_css():
            return Response(BANNER_CSS, media_type="text/css")

    if view_as_admins:  # outer than the test banner: the bar goes in after it
        @app.middleware("http")
        async def view_as_bar(request, call_next):
            response = await call_next(request)
            bar = getattr(request.state, "view_as", None)
            if not bar or not response.headers.get("content-type", "").startswith("text/html"):
                return response
            body = b"".join([chunk async for chunk in response.body_iterator]).decode("utf-8")
            out = Response(view_as.inject_bar(body, bar["name"], bar["email"], bar["csrf"]), status_code=response.status_code)
            out.raw_headers = [(k, v) for k, v in response.raw_headers if k.lower() != b"content-length"] + [
                (b"content-length", str(len(out.body)).encode())]
            return out

    @app.get("/healthz", include_in_schema=False)
    def healthz():  # compose healthcheck: fixed text, no session, no database
        return PlainTextResponse("ok")

    def get_conn(request: Request):
        with connect() as conn:
            if request.session.get("view_as"):
                view_as.restrict_to_test_cycles(conn)  # TEST cycles only while viewing as someone
            yield conn

    def current_identity(request: Request, conn):
        """The person the pages are rendered for: the signed-in one, or, in a valid view-as session, the viewed one
        (re-checked on every request: feature on, signed-in person on the allowlist, viewed person in the directory).
        None = not signed in."""
        email = request.session.get("email")
        if request.session.get("account"):  # real sign-in: the account id is the identity, the address is looked up
            tenant, _, account = request.session["account"].partition(":")
            email = repo.identity_email(conn, tenant, account)  # follows a rename; None = left / unbound
            if email:
                request.session["email"] = email
        if not email or repo.get_person(conn, email) is None:
            return None
        if dev_gate.denied_message(settings, repo, conn, email):  # dev only: the SIGNED-IN person (never the
            request.state.dev_gate_denied = True                   # viewed one) must hold a surveys grant
            return None
        target = request.session.get("view_as")
        if not target:
            return email
        allowed = str(email).lower() in view_as_admins and repo.get_scopes(conn, email)  # current grants, not the session
        person = repo.get_person(conn, target) if allowed else None
        if person is None:
            request.session.pop("view_as", None)
            request.session.pop("view_as_name", None)
            return email
        name = person["display_name"] or str(target)
        request.session["view_as_name"] = name
        request.state.view_as = {"name": name, "email": str(target), "csrf": csrf_token(request)}
        return str(target)

    def kept_open(request: Request, email: str, cycles) -> None:
        """For shell.js: the person's own open cycles and deadlines, so a kept copy of an answer is dropped as soon as
        its cycle is not open for them. Not while viewing as someone else: the browser is not that person's."""
        if not getattr(request.state, "view_as", None):
            request.state.kept_open = {"rh": answer_form.reviewer_hash(email), "cycles": {
                str(c["id"]): c["closes_at"].isoformat() if c.get("closes_at") else "" for c in cycles}}

    def signed_in_email(request: Request, conn=Depends(get_conn)) -> str:
        """W3: the session email, re-checked against the directory copy on every request."""
        email = current_identity(request, conn)
        if email is None:
            request.session.clear()
            raise HTTPException(status_code=401, detail="sign in required")
        request.state.scopes = repo.get_scopes(conn, email)  # for the sidebar: which screens to offer
        if request.state.scopes and dev_gate.privileged_path(request.url.path):  # stale copies: no privileged action
            if msg := dev_gate.stale_message(settings, repo, conn):
                if not dev_gate.own_report_request(
                        request.url.path, lambda cid, who: repo_report.is_reviewee(conn, email, cid, who)):
                    raise HTTPException(status_code=503, detail=msg)
                request.state.own_report_only = True  # the report screens then use no scope and no one else's row
        if request.method == "GET":  # every portal page tidies the browser's kept answer copies
            kept_open(request, email, repo.list_my_cycles(conn, email))
        return email

    @app.get("/app/")
    def landing(request: Request, conn=Depends(get_conn)):
        email = current_identity(request, conn)
        error = request.session.pop("error", None)  # stored in Ukrainian, read in the request's language
        ctx = {"email": None, "error": error and tr(error), "role_titles": answer_form.ROLE_TITLES}
        if getattr(request.state, "dev_gate_denied", False):  # dev only: grant removed -> signed out
            request.session.clear()
            ctx["error"] = tr(dev_gate.DENIED_MESSAGE)
        if email:
            request.state.scopes = repo.get_scopes(conn, email)
            tasks = repo.list_my_tasks(conn, email)
            my_cycles = repo.list_my_cycles(conn, email)
            kept_open(request, email, my_cycles)
            ids = answer_form.link_code_cycle_ids([t["cycle_id"] for t in tasks if not t["done"]],
                                                  {str(c["id"]): c["name"] for c in my_cycles},
                                                  test_mode, settings.dev_test_launch)
            codes = (answer_form.cycle_codes(conn, email, ids, lambda *a: repo.list_cycle_keys(*a))
                     if ids else None)  # test mode / dev TEST cycles: link carries #k=
            viewing = getattr(request.state, "view_as", None)  # «view as» shows a declined form like an unanswered one
            tasks = [{**t, "declined": bool(t.get("declined")) and not viewing,
                      "reopened": bool(t.get("reopened")) and not viewing,  # the person's own notice only
                      "href": answer_form.form_href(t["cycle_id"], t["role"], t["reviewee"], codes)} for t in tasks]
            ctx["waves"] = [{**w, "reopened": bool(w.get("reopened")) and not viewing,
                             "href": pulse.answer_href(repo_pulse, conn, w["cycle_id"], email,
                                                       test_mode or settings.dev_test_launch)}
                            for w in repo.list_my_waves(conn, email)]
            ctx["peer_choices"] = repo.list_peer_choices(conn, email)
            ctx["open_cycles"] = [c for c in my_cycles if not c.get("test_keys")]
            ctx["system_key_cycles"] = [c["name"] for c in my_cycles if c.get("test_keys")]
            ctx.update(email=email, csrf=csrf_token(request), cycles=my_cycles, tasks=tasks,
                       rhash=answer_form.reviewer_hash(email),
                       **receipt.receipt_context(request, email))
        return templates.TemplateResponse(request, "landing.html", ctx)

    if test_mode:
        @app.get("/app/login")
        def login(request: Request, conn=Depends(get_conn)):
            return templates.TemplateResponse(
                request, "test_login.html", {"users": list_test_users(conn), "csrf": csrf_token(request)})

        @app.post("/app/test-login")
        def test_login(request: Request, email: str = Form(), conn=Depends(get_conn)):
            try:
                picked = auth.pick_test_user(email, [u["work_email"] for u in list_test_users(conn)])
            except auth.SignInError as exc:
                log_signin_failure(exc.reason)
                request.session.clear()
                request.session["error"] = SIGN_IN_FAILED
                return RedirectResponse("/app/", status_code=303)
            request.session.clear()  # no session fixation
            repo.record_signin(conn, picked)
            request.session["email"] = picked
            csrf_token(request)
            return signed_in_language(request, conn, picked, RedirectResponse("/app/", status_code=303))
    else:
        @app.get("/app/login")
        def login():
            auth_uri, nonce = auth.start_sign_in(msal_app, redirect_uri, stash)
            resp = RedirectResponse(auth_uri, status_code=303)
            resp.set_cookie(  # binds the OIDC state to this browser; never reaches /b/
                LOGIN_COOKIE_NAME, nonce, max_age=LOGIN_COOKIE_MAX_AGE_SECONDS, path=SESSION_COOKIE_PATH,
                httponly=True, secure=True, samesite="lax")
            return resp

        @app.get("/app/auth/callback")
        def callback(request: Request, conn=Depends(get_conn)):
            def back(message=None):
                if message:
                    request.session["error"] = message
                resp = RedirectResponse("/app/", status_code=303)
                resp.delete_cookie(LOGIN_COOKIE_NAME, path=SESSION_COOKIE_PATH)
                return resp

            try:
                who = auth.complete_sign_in(
                    msal_app, stash, request.query_params, request.cookies.get(LOGIN_COOKIE_NAME),
                    settings.entra_tenant_id)
            except auth.SignInError as exc:
                log_signin_failure(exc.reason)
                request.session.clear()
                return back(SIGN_IN_FOREIGN if exc.reason in FOREIGN_REASONS else SIGN_IN_FAILED)
            request.session.clear()  # no session fixation
            # W3: the person is the bound ACCOUNT (tenant + oid); the address only picks the directory row to bind to,
            # and only for a person who has no account yet. Not in the directory / not bindable -> refused.
            person = repo.bind_identity(conn, who.tenant_id, who.account_id, who.email)
            if person is None:
                log_signin_failure("not_in_directory")
                return back("Вашого акаунта немає в довіднику працівників. Зверніться до HR.")
            email = person["work_email"]
            if msg := dev_gate.denied_message(settings, repo, conn, email):  # dev only: grant holders
                log_signin_failure("no_grant_dev")
                return back(msg)
            repo.record_signin(conn, email)  # W6 (autocommit connection)
            request.session["email"] = email
            request.session["account"] = who.key
            csrf_token(request)
            return signed_in_language(request, conn, email, back())

    @app.post("/app/logout")
    def logout(request: Request):
        request.session.clear()
        return RedirectResponse("/app/", status_code=303)

    @app.post("/app/cycles/{cycle_id}/done")
    def done(cycle_id: uuid.UUID, reviewee: str = Form(), role: str = Form(),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """G5: only the participant reviewer for this reviewee x role may set the flag."""
        if role not in ROLES or not repo.mark_done(conn, cycle_id, email, reviewee, role):
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse("/app/", status_code=303)

    @app.get("/app/cycles/{cycle_id}/keys")
    def cycle_keys(cycle_id: uuid.UUID, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """F1: public data the form checks against the fingerprints published before launch (B4)."""
        rows = repo.list_cycle_keys(conn, cycle_id, email)
        if not rows:
            raise HTTPException(status_code=403, detail="not allowed")
        return {"keys": [{"role": r["role"], "public_key": base64.b64encode(bytes(r["sign_public_key"])).decode(),
                          "fingerprint": r["sign_fingerprint"]} for r in rows]}

    @app.post("/app/cycles/{cycle_id}/ballots")
    async def issue(cycle_id: uuid.UUID, request: Request,
                    email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """D1/B2: body (JSON) = {"reviewee", "role", "blinded": the blinded message, base64}, answer = the blind
        signature (base64). The target is in the body only, never in the URL (N4). Never logged."""
        if master_key is None:
            raise HTTPException(status_code=503, detail="issuance is not configured")
        raw = await request.body()
        try:
            data = json.loads(raw)
            reviewee, role, body = data["reviewee"], data["role"], data["blinded"]
            ok = set(data) == {"reviewee", "role", "blinded"} and all(isinstance(v, str) for v in (reviewee, role, body))
        except (ValueError, KeyError, TypeError):
            ok, reviewee, role, body = False, "", "", ""
        if not ok:
            raise HTTPException(status_code=400, detail="bad request")
        if role not in ROLES:
            raise HTTPException(status_code=403, detail="not allowed")
        # A cycle this process may not run gets no ballot, whoever launched it (e.g. real_run=false in real mode).
        cycle = await run_in_threadpool(cycles_repo.get_cycle, conn, cycle_id)
        if cycle is None or cycle_kind.step_refusal(cycle, mode):
            raise HTTPException(status_code=403, detail="not allowed")
        body = body.strip()
        try:
            sig = await run_in_threadpool(
                issuance.issue_ballot, conn, master_key, cycle_id, email, reviewee, role, body, repo)
        except issuance.NotAllowed:
            raise HTTPException(status_code=403, detail="not allowed") from None
        except issuance.AlreadyIssued:
            raise HTTPException(status_code=409, detail="already issued") from None
        except issuance.BadMessage:
            raise HTTPException(status_code=400, detail="bad request") from None
        return PlainTextResponse(sig)

    if shell.BRAND.static_dir:  # the host overlay's files, before the catch-all mount below
        app.mount("/app/static/overlay", StaticFiles(directory=shell.BRAND.static_dir), name="static_overlay")
    app.mount("/app/static", StaticFiles(directory=str(answer_form.STATIC)), name="static")  # one mount, all screens
    cycle_setup.register(app, repo, cycles_repo, get_conn, signed_in_email, test_mode, dev_launch=settings.dev_test_launch)
    participant_preview.register(app, repo, get_conn, signed_in_email)  # an ordinary participant's screens, made up
    cycle_copy.register(app, repo, get_conn, signed_in_email, test_mode, cycles_repo, dev_launch=settings.dev_test_launch)  # copy a cycle, question files
    people.register(app, repo, get_conn, signed_in_email, cycles_repo)  # step «Учасники»: who is reviewed
    employees.register(app, repo, get_conn, signed_in_email)  # read-only directory: admin and HR
    groups.register(app, repo, get_conn, signed_in_email)  # 0103: own lists of people to copy into a draft
    add_people.register(app, repo, get_conn, signed_in_email, mode, cycles_repo)  # 0087: people added after launch
    cycle_manage.register(app, repo, get_conn, signed_in_email, mode)  # delete, rename, deadline, cancel
    report.register(app, repo, repo_report, get_conn, signed_in_email)  # A, R2, R3
    report_export.register(app, get_conn, signed_in_email)  # CSV + print view of one report (after report.register)
    report_blocks.register(app, repo, repo_report, get_conn, signed_in_email)  # 0100: blocks of the report, per cycle
    trust.register(app, get_conn, signed_in_email)  # anonymity-page
    nominate.register(app, repo, get_conn, signed_in_email)  # N1-N7
    system.register(app, repo, get_conn, signed_in_email, test_mode, settings.sync_max_age_seconds,
                    mode, settings.real_cycles)  # Система (surveys_admin)
    account.register(app, repo, get_conn, signed_in_email)  # Меню акаунта
    if view_as_admins:
        view_as.register(app, repo, get_conn, test_mode, settings)  # «Переглянути як…» (dev / test mode only)
    unlock.register(app, repo, get_conn, signed_in_email, test_mode, cycles_repo, dev_launch=settings.dev_test_launch,
                    test_keys=settings.test_keys, master_key=master_key)  # U1-U9 unlock window (TEST cycles)
    progress.register(app, repo, get_conn, signed_in_email, master_key, settings.dev_test_launch, connect, test_fill=settings.test_fill)  # Q10 fake fill: dev only; mock «Прогрес»
    reissue.register(app, repo, get_conn, signed_in_email)  # L4 mark done + L5 re-issue (surveys_hr)
    team.register(app, get_conn, signed_in_email, test_mode)  # team screen (R2, N4)
    cycle_export.register(app, repo, get_conn, signed_in_email)  # one CSV for a whole published cycle
    heatmap.register(app, repo, get_conn, signed_in_email, test_mode)  # M: exec heatmap + 9-box
    if settings.assistant:  # after the report and heat map screens: it answers from their endpoints
        assistant.register(app, settings, repo, get_conn, signed_in_email, connect)
    results.register(app, repo, get_conn, signed_in_email, test_mode, dev_launch=settings.dev_test_launch)  # results: heatmap, 9-box, calibration, release
    holder_keys.register(app, repo, get_conn, signed_in_email, master_key=master_key)  # K2, K3, K8: holder key page
    if (code := holder_code_screen()) is not None:  # «Код циклу»: the seated holder's code page, once it exists
        code.register(app, repo, get_conn, signed_in_email, cycles_repo=cycles_repo, base_url=settings.base_url)
    launch.register(app, repo, get_conn, signed_in_email, test_mode, master_key, cycles_repo, dev_launch=settings.dev_test_launch,
                    test_keys=settings.test_keys, connect=connect)  # K4, K7 launch + K9 reminders
    receipt.register(app, get_conn, signed_in_email, test_mode, cycles_repo, dev_launch=settings.dev_test_launch)  # T: receipt list

    @app.get("/app/screen/{area}")
    def screen(area: str, request: Request, conn=Depends(get_conn)):
        scope = SCREEN_SCOPES.get(area)
        if scope is None:
            raise HTTPException(status_code=404)
        if scope not in repo.get_scopes(conn, signed_in_email(request, conn)):
            raise HTTPException(status_code=403, detail="not allowed")
        return {"screen": area}

    pulse.register(app, repo, get_conn, signed_in_email, test_mode, master_key=master_key,
                   dev_launch=settings.dev_test_launch)  # pulse respondent screens: form, keys, ballot issuance
    pulse_admin.register(app, repo, get_conn, signed_in_email, test_mode, master_key, settings.dev_test_launch,
                         segments=settings.pulse_segments, connect=connect, test_fill=settings.test_fill)  # pulse builder, launch, close, results, CSV
    answer_form.register(app, get_conn, signed_in_email, templates, test_mode, settings.session_secret,
                         dev_launch=settings.dev_test_launch)  # F1-F5
    signin_ballot.register(app, get_conn, signed_in_email, templates, test_mode, dev_launch=settings.dev_test_launch)  # sign-in + ballot state
    if mode != REAL:  # reviewers from outside the company: test / dev only
        guest.register(app, repo, get_conn, signed_in_email, mode=mode, secret=settings.session_secret,
                       base_url=settings.base_url, master_key=master_key)
    app.add_middleware(i18n.LanguageMiddleware)  # last = outermost: the banner and the view-as bar follow the language too
    return app


def check_report_key(settings, env=None, connect=None) -> None:
    """0095, at start: real mode refuses to run without the report key; a key that is set must be valid and must open
    what is stored. Its proof is recorded in the database (the aggregate job relies on it). Test / dev without a key
    start, but every report page answers 503 and the aggregate job refuses."""
    env = os.environ if env is None else env
    real = not (settings.test_mode or settings.dev_test_launch)
    if not real and not env.get(report_seal.ENV_PRIVATE):
        logging.getLogger("surveys.web").warning("%s is not set: reports are unavailable", report_seal.ENV_PRIVATE)
        return
    report_seal.private_key(env)  # ReportKeyError names the variable, never its value
    with (connect or db.connect)(settings.database_url) as conn:
        report_seal.register_web_key(conn, env)


def app_factory() -> FastAPI:
    """`uvicorn veilback.web.web:app_factory --factory`"""
    settings = load_settings()
    check_report_key(settings)
    return create_app(settings, master_key=os.environ.get("SURVEYS_MASTER_KEY") or None)
