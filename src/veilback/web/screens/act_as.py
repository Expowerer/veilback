"""«Діяти як…» (docs/test-mode.md): in test and dev mode a listed admin acts as another person, with writes. The design
and every rule are described there; the second lock is migration 0216.

How a request runs: `Middleware` (inside the session middleware) finds the number of the acting in the signed cookie, asks
the database who it is, and for this one request replaces the admin's session with a separate one of the acted person, with
its own CSRF token. `gate` (an app-wide dependency) then allows only the addresses named below and writes the journal line.
Afterwards the admin's own session is put back as it was."""
import hashlib
import hmac
import html
import logging
import re
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from veilback.i18n import tr
from veilback.web import dev_gate, repo_act_as
from veilback.web.screens.shell import templates
from veilback.web.screens.view_as import ROLE_LABELS
from veilback.web.security import SAFE_METHODS, csrf_token

KEY = "act_as"  # the only thing the cookie holds about it: the id of the row
ADMIN_SCOPE = "surveys_admin"
PATH, STOP, CSS = "/app/act-as", "/app/act-as/stop", "/app/act-as.css"
CYCLE, REPORT, PULSE = "/app/admin/cycles/{cycle_id}", "/app/reports/{cycle_id}/{report_key}", "/app/pulse"
FORM, HOLDER = "/app/reviews/a/{handle}", "/app/holder/key"
ENDED = "Режим «Діяти як…» завершено: минув його час або зникла умова, за якої він діє. Останню дію не виконано."
KEY_HOLDER = "Дії тримача ключа"
SETTINGS = "Налаштування, вхід і підключення"
RIGHTS = "Права й довідник людей"
MAIL = "Листи вручну"
OTHER = "Ця дія"

# Every state-changing address of the app, by its route template, is in exactly one of the two lists: an address in
# neither is refused, and tests/test_surveys_act_as.py fails until somebody decides.
ALLOWED = frozenset({
    STOP, "/app/logout",
    # the person's own forms
    "/app/cycles/{cycle_id}/ballots", "/app/cycles/{cycle_id}/done", FORM + "/decline", FORM + "/take-back",
    PULSE + "/answer/{cycle_id}/ballot",
    # colleagues
    *("/app/nominate/" + x for x in ("open", "add", "decide", "confirm", "approve-list", "pick", "late-add", "late-decide")),
    "/app/form-changes/ask",
    # reports
    *(REPORT + x for x in ("/ack", "/meeting-link", "/meeting-confirm", "/share", "/share/{share_id}/withdraw", "/check",
                           "/recommendations", "/followup-tips")),
    "/app/results/check", "/app/results/calibrate", "/app/results/release", "/app/heatmap/potential",
    # admin and HR steps of a cycle
    "/app/admin/cycles", CYCLE,
    *(CYCLE + x for x in ("/archive", "/participants", "/guest", "/close", "/copy", "/questions/preview", "/questions/add",
                          "/questions/from", "/people", "/add-people", "/launch", "/guest-revoke", "/report-blocks",
                          "/report-topics", "/team-intro")),
    *("/app/admin/templates" + x for x in ("", "/{template_id}/use", "/{template_id}/delete")),
    *("/app/admin/manage/{cycle_id}" + x for x in ("/rename", "/deadline", "/cancel", "/delete", "/delete-finished",
                                            "/report-access")),
    "/app/admin/manage/series/{series_id}/delete",
    *("/app/admin/groups" + x for x in ("", "/{group_id}", "/{group_id}/delete")),
    *("/app/admin/competencies" + x for x in ("", "/{link_id}/remove", "/{link_id}/restore", "/description",
                                              "/description/{item_id}", "/description/{item_id}/remove")),
    *("/app/library" + x for x in ("", "/{item_id}", "/{item_id}/remove")),
    *("/app/admin/recommendations" + x for x in ("", "/{item_id}", "/{item_id}/step")),
    "/app/admin/support/reissue-wave", "/app/admin/support/reissue", "/app/admin/support/done", "/app/admin/support/search",
    "/app/admin/progress/{cycle_id}/fake-fill", "/app/admin/progress/{cycle_id}/fake-fill-others",
    "/app/unlock/{cycle_id}/open", "/app/unlock/{cycle_id}/cancel", "/app/unlock/{cycle_id}/test-keys",
    # pulse
    PULSE + "/series", PULSE + "/series/{series_id}/waves",
    *(PULSE + "/waves/{cycle_id}" + x for x in ("/launch", "/close", "/fake-fill")),
})
REFUSED = {
    HOLDER: KEY_HOLDER, HOLDER + "/challenge": KEY_HOLDER, HOLDER + "/verify": KEY_HOLDER, HOLDER + "/revoke": KEY_HOLDER,
    "/app/holder/code/{cycle_id}/announced": KEY_HOLDER, "/app/unlock/{cycle_id}/share": KEY_HOLDER,
    **{"/app/comparison/" + x: RIGHTS for x in ("open", "rate", "readers/add", "readers/remove", "delete")},  # 0334
    "/app/results/access": RIGHTS, CYCLE + "/access": RIGHTS,
    **{"/app/form-changes/" + x: RIGHTS for x in ("decide", "undo/ask", "undo/decide")},  # 0328: two people; the database refuses too
    "/app/cycle-stop/{cycle_id}/ask": RIGHTS, "/app/cycle-stop/{cycle_id}/decide": RIGHTS,  # 0350: the database too
    "/app/cycle-stop/{cycle_id}/copy": RIGHTS,
    "/app/results/report-access": RIGHTS, REPORT + "/problem": MAIL,  # 0310, 0311: the database refuses too
    REPORT + "/own-share": RIGHTS, REPORT + "/own-share/{share_id}/withdraw": RIGHTS,  # 0300: the person alone
    "/app/admin/trial": OTHER, "/app/admin/trial/{cycle_id}/{step}": OTHER,
    "/app/report-files/{cycle_id}": OTHER,  # one file of many reports: taken as oneself (what the running app did already)
    **{CYCLE + "/administrators/" + x: RIGHTS for x in ("add", "remove", "take")},
    "/app/admin/employees/manager": RIGHTS, "/app/admin/employees/manager/undo": RIGHTS,
    "/app/admin/employees/add": RIGHTS, "/app/admin/employees/remove": RIGHTS,
    "/app/account/language": SETTINGS, "/app/account/assistant": SETTINGS, "/app/assistant": SETTINGS,
    "/app/test-login": SETTINGS, "/app/system/scores": SETTINGS, "/app/system/send-mode": SETTINGS,
    "/app/system/rules/switch": SETTINGS, "/app/system/rules/confirm": SETTINGS,  # the confirmation is one's own (0325)
    "/app/admin/progress/{cycle_id}/remind": MAIL, PULSE + "/waves/{cycle_id}/remind": MAIL,
    CYCLE + "/notify-closed": MAIL, CYCLE + "/guest-invite": MAIL,
    "/app/admin/employees/edit": RIGHTS, PATH + "/search": OTHER, "/app/view-as/search": OTHER,
    PATH: OTHER, "/app/view-as": OTHER, "/app/view-as/stop": OTHER,
}
# Pages that are refused too: a key holder's own pages, sign-in, outside reviewers, a second acting or viewing.
REFUSED_PAGES = re.compile(r"^/app/(holder(/.*)?|guest/.*|login|auth/callback|view-as|act-as|unlock/[^/]+/window)$")
# Reading that leaves a journal line of its own under the acted person: the request line names the admin beside it.
AUDITED_PAGES = frozenset({"/app/admin/support", "/app/results/export.csv", PULSE + "/waves/{cycle_id}/results.csv"})
QUIET_PATHS = ("/app/static/", CSS, "/app/test-mode.css", "/healthz")  # no person, no database


class ActAsRefused(StarletteHTTPException):
    """403 whose `detail` is the page text."""

    def __init__(self, what):
        super().__init__(status_code=403, detail=tr("{what}: недоступно в режимі «Діяти як…». Щоб зробити це від себе, зупиніть режим.",
                                                    what=tr(what)))


def acting(request) -> dict | None:
    """{"real", "real_name", "email", "name", "id"} of a request made while acting, else None."""
    return getattr(request.state, KEY, None)


def derived_token(own_token: str, ident: str) -> str:
    """The CSRF token of one acting: a page rendered before the start, after the stop or as another person has another."""
    return hmac.new(str(own_token).encode(), f"act-as|{ident}".encode(), hashlib.sha256).hexdigest()


class ActAs:
    """What the app knows about the mode; built only when the setting is on, in test or dev mode."""

    def __init__(self, admins, seconds, repo, connect, store=repo_act_as):
        self.admins, self.seconds, self.repo, self.connect, self.store = frozenset(admins), seconds, repo, connect, store

    def real_email(self, conn, session) -> str | None:
        """The signed-in person as the app itself finds them: by the bound account, else by the address."""
        email = session.get("email")
        if session.get("account"):
            tenant, _, account = str(session["account"]).partition(":")
            email = self.repo.identity_email(conn, tenant, account)
        return str(email).lower() if email else None

    def allowed(self, conn, email) -> bool:
        return bool(email) and email in self.admins and ADMIN_SCOPE in self.repo.get_scopes(conn, email)

    def resolve(self, session) -> dict | None:
        """Who acts as whom now; None = this acting is over (the row is closed in the same step)."""
        with self.connect() as conn:
            try:
                ident = str(uuid.UUID(str(session[KEY])))
            except ValueError:
                return None
            real = None if session.get("view_as") or session.get("guest") else self.real_email(conn, session)
            who = self.store.person(conn, ident, real) if self.allowed(conn, real) else None
            person = self.repo.get_person(conn, who) if who else None
            if person is None:
                self.store.stop(conn, ident)  # the cookie is signed: the number is this browser's own
                return None
            admin = self.repo.get_person(conn, real) or {}
            return {"id": ident, "real": real, "real_name": admin.get("display_name") or real, "email": who,
                    "name": person["display_name"] or who, "csrf": derived_token(session.get("csrf", ""), ident)}

    def gate(self, request: Request) -> None:
        """App-wide dependency, after the CSRF check. The journal line comes first: a request that cannot be written
        down is not carried out, a refused one is written down too."""
        now = acting(request)
        if now is None:
            return
        route = getattr(request.scope.get("route"), "path", None)
        writes = request.method not in SAFE_METHODS
        if (writes and route != STOP) or route in AUDITED_PAGES:
            with self.connect() as conn:
                if not self.store.request(conn, now["id"], now["real"]):
                    raise HTTPException(status_code=403, detail=tr(ENDED))
        if writes and route not in ALLOWED:
            raise ActAsRefused(REFUSED.get(route, OTHER))
        if not writes and REFUSED_PAGES.match(request.url.path.rstrip("/")):
            raise ActAsRefused(KEY_HOLDER if route and ("holder" in route or "unlock" in route) else OTHER)

    def end(self, request: Request, how: str) -> None:
        """`how` = "stop" (back to the admin) or "logout" (the admin signs out too)."""
        now = acting(request)
        if now:
            with self.connect() as conn:
                self.store.stop(conn, now["id"])
            now["end"] = how


class Middleware:
    """Must sit directly inside SessionMiddleware: that one writes `scope["session"]` into the cookie when the response
    starts, so by then the admin's own session is back in place."""

    def __init__(self, app, mode: ActAs):
        self.app, self.mode = app, mode

    async def __call__(self, scope, receive, send):
        own = scope.get("session") if scope["type"] == "http" else None
        if not own or not own.get(KEY) or scope["path"].startswith(QUIET_PATHS):
            await self.app(scope, receive, send)
            return
        now = await run_in_threadpool(self.mode.resolve, own)
        if now is None:
            own.pop(KEY, None)
            logging.getLogger("surveys.web").info("act-as: ended")
            if "text/html" in Request(scope).headers.get("accept", ""):
                own["error"] = ENDED  # the home page shows it once
                answer = RedirectResponse("/app/", status_code=303)
            else:
                answer = JSONResponse({"detail": tr(ENDED)}, status_code=403)
            await answer(scope, receive, send)  # the request itself is never carried out
            return
        scope["session"] = {"email": now["email"], "csrf": now["csrf"]}
        scope.setdefault("state", {})[KEY] = now

        async def put_back(message):
            if message["type"] == "http.response.start":
                if now.get("end") == "logout":
                    own.clear()
                elif now.get("end"):
                    own.pop(KEY, None)
                scope["session"] = own
            await send(message)

        try:
            await self.app(scope, receive, put_back)
        finally:
            scope["session"] = own


def bar_html(now) -> str:
    return ('<div class="act-as-bar" role="alert">%s <form method="post" action="%s">'
            '<input type="hidden" name="csrf" value="%s"><button type="submit">%s</button></form></div>'
            % (tr("<b>{real}</b> діє як <b>{name}</b> ({email}). Усе, що ви тут робите, робиться від імені цієї людини.",
                  real=html.escape(now["real_name"]), name=html.escape(now["name"]), email=html.escape(now["email"])),
               STOP, html.escape(now["csrf"]), html.escape(tr("Зупинити"))))


def inject_bar(page: str, now) -> str:
    """After the test-mode banner when there is one (both are sticky), else right after <body>."""
    page = re.sub(r'(<body[^>]*>(?:<div class="test-mode-banner".*?</div>)?)', lambda m: m.group(1) + bar_html(now), page,
                  count=1, flags=re.I | re.S)
    return page.replace("</head>", f'<link rel="stylesheet" href="{CSS}"></head>', 1)


def bar_css(test_mode: bool) -> str:
    top, below = ("31px", "65px") if test_mode else ("0", "34px")
    return (f".act-as-bar{{position:sticky;top:{top};z-index:9998;background:#7d0014;color:#fff;font:600 14px/1.4 sans-serif;"
            "text-align:center;padding:5px 10px;border-bottom:2px solid #ffb3bd}.act-as-bar form{display:inline}"
            ".act-as-bar button{background:#fff;color:#7d0014;border:0;border-radius:4px;padding:2px 10px;margin-left:8px;"
            "cursor:pointer;font:inherit}\n"
            f".top{{top:{below}}}.side{{top:{below};height:calc(100vh - {below})}}\n")


def entry_allowed(request: Request) -> bool:
    """The account page offers the mode: it is on, the person is listed and nobody is acted as or viewed already."""
    mode = getattr(request.app.state, KEY, None)
    own = request.session
    return bool(mode) and not acting(request) and not own.get("view_as") and str(own.get("email") or "").lower() in mode.admins \
        and ADMIN_SCOPE in getattr(request.state, "scopes", ())


def register(app, mode: ActAs, repo, get_conn, signed_in_email, test_mode: bool, settings) -> None:
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)) -> str:
        """Anybody else gets a plain 404: the mode is invisible."""
        if request.session.get("view_as") or not mode.allowed(conn, str(email).lower()) or not mode.store.possible(conn):
            raise HTTPException(status_code=404)
        if msg := dev_gate.stale_message(settings, repo, conn):
            raise HTTPException(status_code=503, detail=msg)
        return str(email).lower()

    @app.get(CSS)
    def css():
        return Response(bar_css(test_mode), media_type="text/css")

    def show(request, conn, email, q):
        people = [dict(r, roles=[tr(ROLE_LABELS.get(s, s)) for s in r["scopes"]])
                  for r in repo.search_directory(conn, q) if str(r["work_email"]).lower() != email]
        return templates.TemplateResponse(request, "act_as.html", {
            "csrf": csrf_token(request), "q": q, "people": people, "hours": f"{mode.seconds / 3600:g}".replace(".", ",")})

    @app.get(PATH)
    def picker(request: Request, email: str = Depends(admin), conn=Depends(get_conn)):
        return show(request, conn, email, "")

    @app.post(PATH + "/search")  # a name or an address is never part of an address line
    def search(request: Request, q: str = Form(""), email: str = Depends(admin), conn=Depends(get_conn)):
        return show(request, conn, email, q)

    @app.post(PATH)
    def start(request: Request, person: str = Form(), email: str = Depends(admin), conn=Depends(get_conn)):
        ident = mode.store.start(conn, email, person.strip(), mode.seconds)
        if ident is None:
            raise HTTPException(status_code=404)
        request.session[KEY] = ident
        return RedirectResponse("/app/", status_code=303)

    @app.post(STOP)
    def stop(request: Request):
        """Without an acting (a second press) only the way back."""
        mode.end(request, "stop")
        return RedirectResponse(PATH, status_code=303)
