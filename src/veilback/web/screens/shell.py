"""The app shell every built screen shares (approved mock: sidebar + top bar + page + footer). One Jinja2 environment
with a context processor, so a template gets `nav` without each route passing it. Items for screens that are not
built in this POC are rendered as non-link "not in this POC" entries, never as dead links."""
import base64
import hashlib
import pathlib

import jinja2
from fastapi.templating import Jinja2Templates

from veilback.core import protocol, wiring

APP_DIR = pathlib.Path(__file__).resolve().parents[1]
SHELL_JS = APP_DIR / "static" / "js" / "shell.js"
SHELL_JS_SRI = "sha384-" + base64.b64encode(hashlib.sha384(SHELL_JS.read_bytes()).digest()).decode()

# (label, href or None = screen not built in this POC, path prefixes that mark the item as current)
EMPLOYEE = (
    ("Головна", "/app/", ("/app/",), "home"),
    ("Вхід і участь", "/app/signin", ("/app/signin",), "key"),
    ("Мої оцінювання", "/app/reviews", ("/app/reviews",), "form"),
    ("Обрати колег для оцінки", "/app/nominate", ("/app/nominate",), "people"),
    ("Мій звіт", "/app/reports", ("/app/reports",), "chart"),
)
SOON_TITLE = "Незабаром"
SOON = (("Пульс-форма", None, (), "form"), ("Пульс: конструктор", None, (), "plus"),
        ("Пульс: результати", None, (), "chart"))
MANAGER = (("Моя команда", "/app/team", ("/app/team",), "people"),)  # no scope: the page itself shows an empty state
HR_ADMIN = (
    ("Цикли", "/app/admin/cycles", ("/app/admin/cycles",), "cal"),
    ("Прогрес", "/app/admin/progress", ("/app/admin/progress",), "list"),
    ("Результати циклу", "/app/results", ("/app/results",), "chart"),
    ("Відкриття результатів", "/app/unlock", ("/app/unlock",), "key"),  # U1: the admin opens the window
)
KEY_HOLDER = (("Ключ тримача", "/app/holder/key", ("/app/holder",), "key"),
              ("Відкриття результатів", "/app/unlock", ("/app/unlock",), "key"))
EXEC = (("Теплова карта й 9-box", "/app/heatmap", ("/app/heatmap",), "chart"),)
PORTAL_ADMIN = (("Система", "/app/system", ("/app/system",), "list"),)
EVERYONE = (("Як захищена анонімність", "/app/trust", ("/app/trust",), "shield"),
            ("Акаунт", "/app/account", ("/app/account",), "people"))

# W3: which R1 scope opens which group (employee items need none)
GROUPS = (
    ("Мій кабінет", None, EMPLOYEE),
    ("Моя команда", None, MANAGER),
    ("Керування циклами", "surveys_admin", HR_ADMIN),
    ("Звіти й підтримка HR", "surveys_hr", (("Звіти 360°", "/app/reports", ("/app/reports",), "chart"),
                                ("Прогрес", "/app/admin/progress", ("/app/admin/progress",), "list"),
                                ("Допомога учасникам", "/app/admin/support", ("/app/admin/support",), "people"))),
    ("Тримач ключа", "surveys_key_holder", KEY_HOLDER),
    ("Керівництво", "surveys_exec", EXEC),  # R6: the one executive scope
    ("Система", "surveys_admin", PORTAL_ADMIN),
    (SOON_TITLE, None, SOON),  # the pulse / eNPS demo screens: greyed, not links (shown in test mode only)
    ("Довідка", None, EVERYONE),
)


def nav_groups(scopes, path, pulse_demo=True):
    """Groups visible to a person with these scopes; each item gets `on` when `path` is under one of its prefixes
    (the home item matches only exactly, otherwise it would be current everywhere). The pulse demo entries exist
    only in test mode (`pulse_demo`)."""
    out = []
    seen = set()  # W3: a person with several scopes sees each (label, link) once, in the first group that has it
    for title, scope, items in GROUPS:
        if scope is not None and scope not in scopes:
            continue
        if title == SOON_TITLE and not pulse_demo:
            continue
        rows = []
        for label, href, prefixes, icon in items:
            if (label, href) in seen:
                continue
            seen.add((label, href))
            on = any(path == p if p == "/app/" else path.startswith(p) for p in prefixes)
            rows.append({"label": label, "href": href, "icon": icon, "on": on})
        out.append({"title": title, "items": rows})
    return out


def name_initials(name: str) -> str:
    """First + last initial of a display name («Ірина Петренко» -> «ІП»; three words use the first and the last)."""
    words = (name or "").split()
    return ((words[0][0] + words[-1][0]) if len(words) > 1 else (words[0][0] if words else "?")).upper()


def initials(email: str) -> str:
    parts = [p for p in email.split("@")[0].replace("_", ".").split(".") if p]
    return name_initials(" ".join(parts))


def shell_context(request):
    email = (getattr(request.state, "view_as", None) or {}).get("email") or request.scope.get("session", {}).get("email")
    scopes = getattr(request.state, "scopes", frozenset())
    pulse_demo = getattr(request.app.state, "pulse_demo", False)
    return {"csrf": request.scope.get("session", {}).get("csrf", ""),  # the session's own token: forms in any shell page
            "nav_groups": nav_groups(scopes, request.url.path, pulse_demo) if email else [], "nav_email": email,
            "nav_initials": initials(email) if email else "", "shell_js_sri": SHELL_JS_SRI,
            "protocol_namespace": protocol.namespace()}  # handed to the crypto JS as data-ns (veilback/core/protocol.py)


def make_templates(brand) -> Jinja2Templates:
    """One Jinja environment for a given `Branding`: the overlay's templates (if any) shadow the core ones, and `brand`
    is a global every template can read."""
    t = Jinja2Templates(directory=str(APP_DIR / "templates"), context_processors=[shell_context])
    if brand.template_dir:
        t.env.loader = jinja2.ChoiceLoader([jinja2.FileSystemLoader(brand.template_dir), t.env.loader])
    t.env.globals["brand"] = brand
    t.env.filters["initials"] = name_initials
    return t


BRAND = wiring.branding()
templates = make_templates(BRAND)
