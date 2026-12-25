"""«Екрани учасника»: what a person without any role sees (home, my reviews, the form, their own report), for the cycle
admin. The participants' real templates filled with made-up people and figures: nothing is read about anyone, nothing
can be sent. Admin scope."""
from datetime import date

from fastapi import Depends, HTTPException, Request

from veilback.core import scoring
from veilback.core.report_blocks import chosen
from veilback.i18n import tr
from veilback.web.screens import answer_form
from veilback.web.screens.report import build_view
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

BASE = "/app/admin/participant-screens"
PAGES = {"home": "Головна", "reviews": "Мої оцінювання", "form": "Форма", "report": "Мій звіт"}


def _forms():
    cycle, person, colleague = tr("Приклад циклу"), tr("Олена Приклад"), tr("Тарас Зразок")
    base = {"cycle_id": "sample", "cycle_name": cycle, "href": f"{BASE}/form", "done": False, "declined": False,
            "issued": False, "reopened": False}
    return cycle, [{**base, "role": "self", "reviewee": "olena@example.test", "reviewee_name": person},
                   {**base, "role": "peer", "reviewee": "taras@example.test", "reviewee_name": colleague}]


def _questions():
    return [{"question_id": "q1", "text": tr("Виконує домовленості вчасно."), "has_comment": True, "scored": True},
            {"question_id": "q2", "text": tr("Ділиться знаннями з командою."), "has_comment": False, "scored": True}]


def _payload():
    def cell(mean, n):
        return {"shown": True, "mean": mean, "places": scoring.PLACES, "n": n}

    groups = {"self": cell(4.0, 1), "manager": cell(4.0, 1), "peer": cell(4.25, 4), "report": {"shown": False}}
    comments = {"peer": [tr("Завжди пояснює, чому вирішили саме так.")]}
    return scoring.add_scores({"questions": [{"question": "q1", "comments": comments, "groups": groups},
                                             {"question": "q2", "groups": groups}],
                               "total": {"question": "TOTAL", "groups": groups}}, {}, scoring.Rules())


def context(page: str, by_author: bool) -> tuple[str, dict]:
    """(template, its context) for one participant page, all of it made up."""
    cycle, forms = _forms()
    who = forms[0]["reviewee_name"]
    if page == "home":
        return "landing.html", {"email": "olena@example.test", "tasks": forms, "cycles": [{"id": "sample", "name": cycle}],
                                "role_titles": answer_form.ROLE_TITLES, "waves": [], "peer_choices": [],
                                "system_key_cycles": [], "open_cycles": True, "rhash": "sample"}
    if page == "reviews":
        return "answer_form/reviews.html", {"reviews": forms, "role_titles": answer_form.ROLE_TITLES, "rhash": "sample"}
    if page == "form":
        return "answer_form/preview.html", {
            "sample": True, "cycle": {"name": cycle}, "role": "peer", "title": answer_form.ROLE_TITLES["peer"],
            "role_titles": answer_form.ROLE_TITLES, "closes": None, "level_text": answer_form.level_text("share", True, False),
            "k_min": answer_form.K_MIN, "r4": answer_form.r4_texts("summary", False, "share"),
            "review": {"free_text": True}, "scale": [tr(x) for x in answer_form.SCALE], "questions": _questions()}
    payload = _payload()
    report = {"cycle_id": "sample", "reviewee": "olena@example.test", "reviewee_name": who, "cycle_name": cycle,
              "released_at": date(2026, 1, 20), "acknowledged_at": date(2026, 1, 22), "report_access_level": "share"}
    view = build_view(payload, [(q["question_id"], q["text"]) for q in _questions()], True,
                      {"self": 1, "manager": 1, "peer": 4, "report": 0})
    return "report_page.html", {"report": report, "view": view, "own": True, "comments_allowed": True,
                                "blocks": chosen(None), "cal": None, "by_author": by_author, "share": None}


def register(app, repo, get_conn, signed_in_email):
    def admin(email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if "surveys_admin" not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")

    @app.get(BASE, dependencies=[Depends(admin)])
    @app.get(BASE + "/{page}", dependencies=[Depends(admin)])
    def show(request: Request, page: str = "home", comments: str = ""):
        if page not in PAGES:
            raise HTTPException(status_code=404)
        name, ctx = context(page, comments == "author")
        request.state.scopes = frozenset()  # the menu of a person without any role
        return templates.TemplateResponse(request, name, {
            "csrf": csrf_token(request), "sample_page": page,
            "sample_pages": [(key, f"{BASE}/{key}", tr(label)) for key, label in PAGES.items()], **ctx})
