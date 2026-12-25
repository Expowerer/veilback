"""«Хто бачить звіти»: the draft step where the administrator chooses who of HR sees scores, who receives each report and
who else is protected (cycles launched with the rules of 0190-0192); what the launch refuses without it; what the answer
form says about readers. Admin scope only."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_access, repo_cycles
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

NAMED_SHOWN = 10  # names in one refusal
NO_CHOICE = ("Оберіть, хто з HR побачить оцінки (список людей або «ніхто з HR»), і вкажіть, хто це затвердив: "
             "сторінка «Хто бачить звіти».")
UNDECIDED = "Ще не вирішено, хто отримає звіт, у {n}: {names}. Відкрийте сторінку «Хто бачить звіти»."
APPROVER_GONE = ("Того, хто затвердив вибір, більше немає в довіднику. Збережіть список HR ще раз: "
                 "сторінка «Хто бачить звіти».")
CLEARED = ("Списки або керівників змінено після того, як було обрано, хто затверджує. Оберіть цю людину ще раз "
           "і збережіть список HR: сторінка «Хто бачить звіти».")
SAME_PERSON = ("Затвердити вибір не може ні той, хто заповнював сторінку «Хто бачить звіти», ні той, хто запускає цикл. "
               "Оберіть іншу людину на цій сторінці.")
PROTECTED = ("Звіт про людину з HR отримує лише прямий керівник. Приберіть інших отримувачів: {names}.")
MESSAGES = {"ok": "Збережено.", "bad": "Не збережено: оберіть отримувачів або «ніхто» (не обидва разом).",
            "name": "Не збережено: оберіть із довідника, хто затвердив вибір. Себе назвати не можна.",
            "noright": "Не збережено: у списку може бути лише людина з правом HR.",
            "self": "Не збережено: себе не можна додати в інші названі люди.",
            "hr": "Не збережено: оберіть людей з HR або «ніхто з HR» (не обидва разом).",
            "protected": "Не збережено: звіт про людину з HR отримує лише прямий керівник."}


def _names(people) -> str:
    names = [p["name"] for p in people]
    return ", ".join(names[:NAMED_SHOWN]) + (" …" if len(names) > NAMED_SHOWN else "")


def _decided(p) -> bool:
    """A decision that still holds: a chosen manager the cycle no longer has is none."""
    return p["decided"] and not (p["first"] and not p["manager"]) and not (p["other"] and not p["second"])


def launch_obstacle(conn, cycle_id, actor=None) -> tuple[str, str] | None:
    """(code of `cycle_stage.DECISIONS`, the refusal) for what stops the launch of this draft about access, or None."""
    confirmed = repo_access.confirmation(conn, cycle_id)
    if confirmed["at"] is None:
        cleared = repo_access.approval_cleared(conn, cycle_id)
        return ("access_cleared", tr(CLEARED)) if cleared else ("access", tr(NO_CHOICE))
    if confirmed["person"] and confirmed["person"] not in {d["key"] for d in repo_access.directory(conn)}:
        return "approver_gone", tr(APPROVER_GONE)
    if confirmed["person"] and (confirmed["person"] == (actor and repo_access.person_of(conn, actor))
                                or confirmed["person"] in repo_access.filled_by(conn, cycle_id)):
        return "approver_same", tr(SAME_PERSON)
    people = repo_access.recipients(conn, cycle_id)
    if wrong := [p for p in people if p["protected"] and (p["other"] or p["named"])]:
        return "protected", tr(PROTECTED, names=_names(wrong))
    if waiting := [p for p in people if not _decided(p)]:
        return "undecided", tr(UNDECIDED, n=len(waiting), names=_names(waiting))
    return None


def launch_refusal(conn, cycle_id, actor=None) -> str | None:
    """Why the launch of this draft is refused for reasons of access, or None."""
    found = launch_obstacle(conn, cycle_id, actor)
    return found and found[1]


def summary(conn, cycle_id) -> dict:
    """What the launch page shows about access: the facts the approver's letter will say."""
    people = repo_access.recipients(conn, cycle_id)
    return {"confirmed": repo_access.confirmation(conn, cycle_id),
            "cleared": repo_access.approval_cleared(conn, cycle_id),
            "facts": repo_access.facts(conn, cycle_id),
            "undecided": sum(not _decided(p) for p in people),
            "unseen": repo_access.questions_without_competency(conn, cycle_id)}


def for_viewer(conn, shown, email) -> dict | None:
    """The launch card with the reader marked on the HR list."""
    return shown and {**shown, "me": repo_access.person_of(conn, email)}


def register(app, repo, get_conn, signed_in_email):
    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if "surveys_admin" not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_360(conn, cycle_id):
        cycle = repo_cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":
            raise HTTPException(status_code=404)
        return cycle

    @app.get("/app/admin/cycles/{cycle_id}/access")
    def show(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        cycle = cycle_360(conn, cycle_id)
        draft = cycle["status"] == "draft"
        facts = repo_access.facts(conn, cycle_id)
        return templates.TemplateResponse(request, "access.html", {
            "csrf": csrf_token(request), "cycle": cycle, "editable": draft,
            "note": tr(MESSAGES[request.query_params["m"]]) if request.query_params.get("m") in MESSAGES else None,
            "saved": request.query_params.get("m") == "ok", "hr": repo_access.hr_people(conn, cycle_id),
            "confirmed": repo_access.confirmation(conn, cycle_id), "people": repo_access.recipients(conn, cycle_id),
            "directory": repo_access.directory(conn), "added": repo_access.added_keys(conn, cycle_id),
            "me": repo_access.person_of(conn, email), "self_added": {h["key"] for h in facts["hr"] if h["self"]},
            "protected": repo_access.protected_keys(conn, cycle_id),
            "unseen": repo_access.questions_without_competency(conn, cycle_id),
            "cleared": repo_access.approval_cleared(conn, cycle_id)})

    def act(conn, cycle_id, form, actor) -> str:
        cycle = cycle_360(conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        action = form.get("action")
        if action == "hr":
            keys, nobody = [str(k) for k in form.getlist("viewer")], form.get("nobody") == "1"
            if nobody == bool(keys):
                return "hr"
            return repo_access.save_hr_list(conn, cycle_id, keys, str(form.get("approver") or ""), actor)
        if action == "managers":
            return repo_access.managers_for_everybody(conn, cycle_id, actor)
        if action == "decide":
            return repo_access.decide(conn, cycle_id, (form.get("reviewee") or "").strip().lower(),
                                      form.get("first") == "1", form.get("other") == "1",
                                      [str(k) for k in form.getlist("named") if k], form.get("nobody") == "1", actor)
        if action in ("protect", "unprotect"):
            return repo_access.set_protected(conn, cycle_id, str(form.get("person") or ""), action == "protect", actor)
        raise HTTPException(status_code=400, detail="bad request")

    @app.post("/app/admin/cycles/{cycle_id}/access")
    async def change(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        form = await request.form()
        result = await run_in_threadpool(act, conn, cycle_id, form, email)
        if result == "not_draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/access?m={result}", status_code=303)
