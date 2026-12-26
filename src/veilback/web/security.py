"""CSP and CSRF of the surveys web app (RULES W5)."""
import hmac
import secrets

from fastapi import HTTPException, Request

# W5: no inline script, no inline style. Browser crypto is served only from our own vendored files
#, each included with an SRI `integrity` attribute.
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'; font-src 'self'"
)
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
CSRF_HEADER = "x-csrf-token"
VENDOR_PATH = "/app/static/vendor/"
CSRF_FIELD = "csrf"
ASSISTANT_PATH = "/app/assistant"
BAD_TOKEN = "bad CSRF token"


def csp_middleware(app):
    @app.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        # Library files sit in folders named by version and the page pins their hashes, so the browser may keep them.
        # Without this one form page asks for ~40 files on every visit, enough to hit a proxy's request limit.
        cacheable = request.url.path.startswith(VENDOR_PATH) and response.status_code in (200, 304)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if cacheable else "no-store"
        return response


def csrf_token(request: Request) -> str:
    """The session's CSRF token (created on first use)."""
    token = request.session.get("csrf")
    if not token:
        token = request.session["csrf"] = secrets.token_urlsafe(32)
    return token


async def require_csrf(request: Request) -> None:
    """App-wide dependency: every state-changing request must carry the session's token (header or form field)."""
    # scope["path"], not url.path: the exemption follows the routed path, never a header
    if request.method in SAFE_METHODS or request.scope["path"] == ASSISTANT_PATH:
        return  # that one route reads no cookie at all: its bearer secret is the only credential (screens/assistant.py)
    expected = request.session.get("csrf")
    sent = request.headers.get(CSRF_HEADER)
    if sent is None:  # the framework says what a form is (in any letter case); anything else reads as an empty one
        sent = (await request.form()).get(CSRF_FIELD)
    if not expected or not sent or not hmac.compare_digest(str(sent), expected):
        raise HTTPException(status_code=403, detail=BAD_TOKEN)
