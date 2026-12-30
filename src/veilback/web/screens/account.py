"""'Меню акаунта' (mock account.html): identity, scopes, theme (light/dark/system, kept in the browser), trust link, sign-out. For every
signed-in person; shows only the person's own directory row and their own scopes."""
from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import Response

from veilback import i18n
from veilback.i18n import tr
from veilback.web.screens import act_as, assistant, view_as
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPE_TITLES = {
    "surveys_admin": "HR-адмін", "surveys_hr": "Звіти HR", "surveys_key_holder": "Тримач ключа",
    "surveys_exec": "Керівництво (CEO)", "surveys_ninebox": "9-box", "surveys_pulse": "Пульс-адмін",
    "surveys_scores": "Ваги та рівні оцінок",
    "surveys_security": "Безпека правил",
}


def register(app, repo, get_conn, signed_in_email):
    @app.post("/app/account/language")
    def save_language(request: Request, lang: str = Form(""), email: str = Depends(signed_in_email),
                      conn=Depends(get_conn)):
        """The UA/EN button of a signed-in person: the language of their mails and of their next sign-in. A guest never
        gets here (guest.gate); a view-as session would name the viewed person, so it writes nothing."""
        if request.session.get("view_as"):
            raise HTTPException(status_code=403, detail="not allowed")
        if lang not in i18n.LANGS:
            raise HTTPException(status_code=400, detail="bad request")
        repo.set_language(conn, email, lang)
        return Response(status_code=204)

    @app.get("/app/account")
    def account_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        person = repo.get_person(conn, email) or {}
        scopes = sorted(repo.get_scopes(conn, email))
        return templates.TemplateResponse(request, "account.html", {
            "csrf": csrf_token(request), "view_as_entry": view_as.entry_allowed(request), "act_as_entry": act_as.entry_allowed(request), "name": person.get("display_name") or email, "email": email,
            "scopes": [{"scope": s, "title": tr(SCOPE_TITLES.get(s, s))} for s in scopes],
            **assistant.account_context(request, conn, email)})
