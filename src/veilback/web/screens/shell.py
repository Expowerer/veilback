"""The app shell every built screen shares (approved mock: sidebar + top bar + page + footer). One Jinja2 environment
with a context processor, so a template gets `nav` without each route passing it."""
import base64
import hashlib
import pathlib

import jinja2
from fastapi.templating import Jinja2Templates

from veilback.core import protocol, wiring
from veilback import i18n
from veilback.web import labels

APP_DIR = pathlib.Path(__file__).resolve().parents[1]
SHELL_JS = APP_DIR / "static" / "js" / "shell.js"
SHELL_JS_SRI = "sha384-" + base64.b64encode(hashlib.sha384(SHELL_JS.read_bytes()).digest()).decode()

# (label, href, path prefixes that mark the item as current; the prefixes in EXACT match only themselves)
EXACT = ("/app/", "/app/pulse")
PULSE_RESULTS = ("Пульс: результати", "/app/pulse/results",
                 ("/app/pulse/results", "/app/pulse/series", "/app/pulse/waves"), "chart")
HEATMAP = ("Теплова карта", "/app/heatmap", ("/app/heatmap",), "chart")
EMPLOYEE = (
    ("Головна", "/app/", ("/app/",), "home"),
    ("Вхід і участь", "/app/signin", ("/app/signin",), "key"),
    ("Мої оцінювання", "/app/reviews", ("/app/reviews",), "form"),
    ("Обрати колег для оцінки", "/app/nominate", ("/app/nominate",), "people"),
    ("Мій звіт", "/app/reports", ("/app/reports",), "chart"),
    ("Пульс-форма", "/app/pulse", ("/app/pulse", "/app/pulse/answer"), "form"),
)
MANAGER = (("Моя команда", "/app/team", ("/app/team",), "people"),)  # no scope: the page itself shows an empty state
HR_ADMIN = (
    ("Цикли", "/app/admin/cycles", ("/app/admin/cycles",), "cal"),
    ("Прогрес", "/app/admin/progress", ("/app/admin/progress",), "list"),
    ("Співробітники", "/app/admin/employees", ("/app/admin/employees",), "people"),
    ("Групи", "/app/admin/groups", ("/app/admin/groups",), "people"),
    ("Результати циклу", "/app/results", ("/app/results",), "chart"),
    ("Відкриття результатів", "/app/unlock", ("/app/unlock",), "key"),  # U1: the admin opens the window
    ("Пульс: конструктор", "/app/pulse/new", ("/app/pulse/new",), "plus"),
    PULSE_RESULTS,
)
KEY_HOLDER = (("Ключ тримача", "/app/holder/key", ("/app/holder",), "key"),
              ("Відкриття результатів", "/app/unlock", ("/app/unlock",), "key"))
EXEC = (HEATMAP,)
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
                                ("Співробітники", "/app/admin/employees", ("/app/admin/employees",), "people"),
                                ("Групи", "/app/admin/groups", ("/app/admin/groups",), "people"),
                                ("Бібліотека рекомендацій", "/app/admin/recommendations", ("/app/admin/recommendations",), "list"),
                                ("Допомога учасникам", "/app/admin/support", ("/app/admin/support",), "people"),
                                ("Назви компетенцій", "/app/admin/competencies", ("/app/admin/competencies",), "list"),
                                PULSE_RESULTS, HEATMAP)),  # the same scopes as those pages: surveys_hr may read them
    ("Тримач ключа", "surveys_key_holder", KEY_HOLDER),
    ("Керівництво", "surveys_exec", EXEC),  # R6: the one executive scope
    ("Система", "surveys_admin", PORTAL_ADMIN),
    ("Довідка", None, EVERYONE),
)


def trust_page_on() -> bool:
    """`Branding.trust_page`, read where the templates read it (`brand`), so the pages, the menu and the route agree."""
    return templates.env.globals["brand"].trust_page


def nav_groups(scopes, path, own_report=False, has_team=True):
    """Groups visible to a person with these scopes; each item gets `on` when `path` is under one of its prefixes
    (a prefix in EXACT matches only exactly, otherwise it would be current on its sub-pages). `own_report` = the page is
    the reader's own report: its address does not say so (0250)."""
    # HR has both report items: the own report belongs to «Мій звіт», everything else to «Звіти 360°»
    both = "surveys_hr" in scopes
    out = []
    seen = set()  # W3: a person with several scopes sees each (label, link) once, in the first group that has it
    for title, scope, items in GROUPS:
        if scope is not None and scope not in scopes:
            continue
        rows = []
        for label, href, prefixes, icon in items:
            if (label, href) in seen or (href == "/app/holder/key" and "surveys_admin" in scopes):
                continue  # U3: an admin cannot hold a key, the page refuses them
            if href == "/app/trust" and not trust_page_on():
                continue
            if href == "/app/team" and not has_team and not path.startswith(href):
                continue  # nobody to show there
            seen.add((label, href))
            on = any(path == p if p in EXACT else path.startswith(p) for p in prefixes)
            if href == "/app/reports":  # somebody else's report is not «Мій звіт»
                if label == "Мій звіт":
                    on = on and (own_report or path == href and not both)
                elif both:
                    on = on and not own_report
            rows.append({"label": i18n.tr(label), "href": href, "icon": icon, "on": on})
        if rows:
            out.append({"title": i18n.tr(title), "items": rows})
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
    facts = getattr(request.app.state, "menu_facts", None)
    if email and facts and not (hasattr(request.state, "scopes") and hasattr(request.state, "has_team")):
        facts(request)
    scopes = getattr(request.state, "scopes", frozenset())
    return {"csrf": request.scope.get("session", {}).get("csrf", ""),  # the session's own token: forms in any shell page
            "nav_groups": nav_groups(scopes, request.url.path, getattr(request.state, "own_report", False), getattr(request.state, "has_team", True)) if email else [], "nav_email": email,
            "nav_initials": initials(email) if email else "",
            "support": getattr(request.app.state, "support", ("", "")), "shell_js_sri": SHELL_JS_SRI,
            "kept_open": getattr(request.state, "kept_open", None),  # which kept answer copies the browser may hold
            "protocol_namespace": protocol.namespace()}  # handed to the crypto JS as data-ns (veilback/core/protocol.py)


class LanguageTemplates(Jinja2Templates):
    """The same templates in both languages: `english` is a second environment whose loader translates the source."""
    english: jinja2.Environment

    def get_template(self, name):
        return (self.english if i18n.lang() == "en" else self.env).get_template(name)


def _access_frame(request):
    from veilback.web import cycle_frame  # here: that module reaches this one through its imports
    return cycle_frame.around_access(request)


def make_templates(brand) -> LanguageTemplates:
    """One Jinja environment for a given `Branding`: the overlay's templates (if any) shadow the core ones, and `brand`
    is a global every template can read."""
    t = LanguageTemplates(directory=str(APP_DIR / "templates"), context_processors=[shell_context])
    if brand.template_dir:
        t.env.loader = jinja2.ChoiceLoader([jinja2.FileSystemLoader(brand.template_dir), t.env.loader])
    t.env.globals["brand"] = brand
    t.env.filters["initials"] = name_initials
    labels.install(t.env)
    t.env.globals.update(lang=i18n.lang, tr=i18n.tr)
    t.env.globals["access_frame"] = _access_frame
    t.english = t.env.overlay(loader=i18n.EnglishLoader(t.env.loader), cache_size=400)
    return t


BRAND = wiring.branding()
templates = make_templates(BRAND)
