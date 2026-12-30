"""«Переглянути як…» (RULES W7): the admin, on dev or in the local POC only, opens the app as another
directory person to check what HR, managers, employees, executives and key holders see. Read-only: every state-changing
request is refused while viewing (`refuse_writes`), only test cycles are visible (`restrict_to_test_cycles`), and the
start and stop are audited. The session keeps the REAL person in `email`; the viewed person is `view_as`."""
import html
import re

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException

from veilback.i18n import tr
from veilback.web import dev_gate
from veilback.web.screens.shell import templates
from veilback.web.security import SAFE_METHODS

TEST_CYCLE_PREFIX = "TEST"
EXEMPT_PATHS = ("/app/view-as", "/app/view-as/search", "/app/view-as/stop", "/app/logout")  # starting, switching, stopping, signing out


class ViewAsReadOnly(StarletteHTTPException):
    """403 with the Ukrainian note; the page handler shows `detail` as the page text."""

    def __init__(self, who):
        super().__init__(status_code=403, detail=tr("Перегляд як {who} лише для читання. Вийдіть з перегляду, щоб щось змінити.", who=who))


def who_label(request) -> str:
    s = request.session
    return f"{s.get('view_as_name') or s.get('view_as')} ({s.get('view_as')})"


def refuse_writes(request: Request) -> None:
    """App-wide dependency: while a view-as session is open, nothing that changes state goes through. The cookie never
    reaches /b/ (path /app), and the only way to get a ballot credential (the issuance POST) is refused here."""
    if request.method in SAFE_METHODS or not request.session.get("view_as"):
        return
    if request.url.path.rstrip("/") in EXEMPT_PATHS:
        return
    raise ViewAsReadOnly(who_label(request))


def restrict_to_test_cycles(conn) -> None:
    """Per-request connection while viewing: the search path puts the view `view_as.cycle` (migration 0040: read-only,
    every cycle; 0038 filtered by the TEST name) before `public.cycle`. View-as exists only on dev or in the
    local POC (settings refuse the env var elsewhere), where every cycle is test data."""
    conn.execute("SET search_path TO view_as, public")


def bar_html(name, email, csrf) -> str:
    return ('<div class="view-as-bar" role="status">%s <b>%s</b> (%s) · '
            '<form method="post" action="/app/view-as/stop"><input type="hidden" name="csrf" value="%s">'
            '<button type="submit">%s</button></form></div>'
            % (html.escape(tr("Ви переглядаєте як")), html.escape(name), html.escape(email), html.escape(csrf),
               html.escape(tr("Вийти з перегляду"))))


def inject_bar(page: str, name, email, csrf) -> str:
    """After the test-mode banner when there is one (both are sticky), else right after <body>."""
    page = re.sub(r'(<body[^>]*>(?:<div class="test-mode-banner".*?</div>)?)',
                  lambda m: m.group(1) + bar_html(name, email, csrf), page, count=1, flags=re.I | re.S)
    return page.replace("</head>", '<link rel="stylesheet" href="/app/view-as.css"></head>', 1)


def bar_css(test_mode: bool) -> str:
    top, below = ("31px", "62px") if test_mode else ("0", "31px")  # the test banner is 31px high and sticky too
    return (f".view-as-bar{{position:sticky;top:{top};z-index:9998;background:#7a4b00;color:#fff;font:600 14px/1.4 sans-serif;"
            "text-align:center;padding:5px 10px}.view-as-bar form{display:inline}"
            ".view-as-bar button{background:#fff;color:#7a4b00;border:0;border-radius:4px;padding:2px 8px;cursor:pointer;font:inherit}\n"
            f".top{{top:{below}}}.side{{top:{below};height:calc(100vh - {below})}}\n")


def entry_allowed(request: Request) -> bool:
    """The real signed-in person may start view-as (and the feature is on)."""
    real = str(request.session.get("email") or "").lower()
    return bool(real) and real in getattr(request.app.state, "view_as_admins", frozenset())


def register(app, repo, get_conn, test_mode: bool, settings=None) -> None:
    def real_admin(request: Request, conn) -> str:
        """The REAL person (never the viewed one) when allowed; anything else is a plain 404, the feature is invisible.
        Allowed = on the allowlist AND still holding a current grant (the synced copy, not the session) AND the copies
        fresh: a person whose last grant was revoked gets 403 and no list."""
        real = request.session.get("email")
        if not entry_allowed(request) or repo.get_person(conn, real) is None:
            raise HTTPException(status_code=404)
        if not repo.get_scopes(conn, real):
            raise HTTPException(status_code=403, detail="not allowed")
        if settings is not None and (msg := dev_gate.stale_message(settings, repo, conn)):
            raise HTTPException(status_code=503, detail=msg)
        request.state.scopes = repo.get_scopes(conn, real)  # the sidebar of the real person
        return str(real).lower()

    @app.get("/app/view-as.css")
    def css():
        return Response(bar_css(test_mode), media_type="text/css")

    def show(request, conn, q: str = ""):
        real_admin(request, conn)
        people = []
        if q.strip():
            people = [dict(r, roles=[tr(ROLE_LABELS.get(s, s)) for s in r["scopes"]]) for r in repo.search_directory(conn, q)]
        return templates.TemplateResponse(request, "view_as.html", {
            "q": q, "people": people, "viewing": request.session.get("view_as")})

    @app.get("/app/view-as")
    def picker(request: Request, conn=Depends(get_conn)):
        return show(request, conn)

    @app.post("/app/view-as/search")  # a name or an address is never part of an address line
    def search(request: Request, q: str = Form(""), conn=Depends(get_conn)):
        return show(request, conn, q)

    @app.post("/app/view-as")
    def start(request: Request, email: str = Form(), conn=Depends(get_conn)):
        real = real_admin(request, conn)
        target = repo.get_person(conn, email.strip())
        if target is None:
            raise HTTPException(status_code=404)
        target_email = str(target["work_email"]).lower()
        if target_email != real:
            repo.audit_view_as(conn, "view_as_start", real, target_email)
            request.session["view_as"] = target_email
            request.session["view_as_name"] = target["display_name"] or target_email
        return RedirectResponse("/app/", status_code=303)

    @app.post("/app/view-as/stop")
    def stop(request: Request, conn=Depends(get_conn)):
        target = request.session.pop("view_as", None)
        request.session.pop("view_as_name", None)
        real = request.session.get("email")
        if target and real:
            repo.audit_view_as(conn, "view_as_stop", real, target)
        return RedirectResponse("/app/view-as" if target and entry_allowed(request) else "/app/", status_code=303)


ROLE_LABELS = {"surveys_hr": "HR", "surveys_admin": "Адмін циклів", "surveys_exec": "Керівництво",
               "surveys_pulse": "Пульс-адмін",
               "surveys_key_holder": "Тримач ключа", "surveys_ninebox": "9-box",
               "surveys_scores": "Ваги та рівні оцінок",
               "surveys_security": "Безпека правил"}
