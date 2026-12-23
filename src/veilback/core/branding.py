"""Product identity of the surveys app (surveys-split slice 2). The generic core is the product "Veilback" (the 360
cycle is "Veilback 360") and names no company. A host overlays its own identity by returning a `Branding` from its
adapters module (`branding()`, see `wiring.branding`): plain text values plus two optional directories, one of extra
Jinja templates (looked up first) and one of extra static files (served under `/app/static/overlay/`)."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Branding:
    title: str = "Veilback"  # page-title suffix, footer, the pulse demo header
    logo_text: str = "Veilback"  # the word next to the sidebar logo
    logo_img: str = ""  # URL of a logo image; empty = text only
    logo_alt: str = ""
    icon: str = ""  # URL of the browser-tab icon; empty = none
    workspace: str = "Veilback 360"  # the line under the logo
    sso: str = "SSO"  # how the test sign-in page names the real login
    employer: str = "цієї організації"  # "що ви працівник <employer>" on the sign-in page
    org_acc: str = "вашу компанію"  # "порекомендуєте <org_acc> як місце роботи" in the pulse demo
    extra_css: str = ""  # URL of one extra stylesheet loaded after surveys.css
    template_dir: str = ""  # absolute path; templates here shadow the core ones and fill `branding/*` includes
    static_dir: str = ""  # absolute path; served at /app/static/overlay/
    trust_page: bool = True  # False: no «Як захищена анонімність» page (404) and no link to it on any screen


DEFAULT = Branding()
