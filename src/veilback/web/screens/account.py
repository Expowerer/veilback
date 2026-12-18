"""'Меню акаунта' (mock account.html): identity, scopes, theme (light/dark/system, kept in the browser), language (not built), trust link, sign-out. For every
signed-in person; shows only the person's own directory row and their own scopes."""
from fastapi import Depends, Request

from veilback.web.screens import view_as
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE_TITLES = {
    "surveys_admin": "HR-адмін", "surveys_hr": "Звіти HR", "surveys_key_holder": "Тримач ключа",
    "surveys_ninebox": "9-box",
    "surveys_exec": "Керівництво (CEO)",
}


def register(app, repo, get_conn, signed_in_email):
    @app.get("/app/account")
    def account_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        person = repo.get_person(conn, email) or {}
        scopes = sorted(repo.get_scopes(conn, email))
        return templates.TemplateResponse(request, "account.html", {
            "csrf": csrf_token(request), "view_as_entry": view_as.entry_allowed(request), "name": person.get("display_name") or email, "email": email,
            "scopes": [{"scope": s, "title": SCOPE_TITLES.get(s, s)} for s in scopes]})
