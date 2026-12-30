"""«Хто бачить звіти»: the draft step where the administrator chooses who of HR sees scores, who receives each report and
who else is protected (cycles launched with the rules of 0190-0192); what the launch refuses without it; what the answer
form says about readers. Admin scope only."""
import json
import uuid

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.notify import KYIV
from veilback.i18n import tr
from veilback.web import repo_access, repo_cycles
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

NAMED_SHOWN = 10  # names in one refusal
NO_CHOICE = ("Оберіть, хто з HR побачить оцінки (список людей або «ніхто з HR»), на сторінці «Хто бачить звіти», "
             "а потім затвердіть вибір у чеклісті запуску.")
UNDECIDED = "Ще не вирішено, хто отримає звіт, у {n}: {names}. Відкрийте сторінку «Хто бачить звіти»."
APPROVER_GONE = "Того, хто затвердив вибір, більше немає в довіднику. Затвердіть вибір ще раз у чеклісті запуску."
CLEARED = ("Списки або керівників змінено після затвердження, тому його скасовано. Оберіть цю людину ще раз і "
           "затвердіть у чеклісті запуску.")
CLEARED_BY = ("Списки або керівників змінено після затвердження, тому його скасовано. Змінено: {what} ({who}, {when}). "
              "Оберіть цю людину ще раз і затвердіть у чеклісті запуску.")
CHANGED = {"hr": "список HR", "recipients": "отримувачів звітів", "protected": "захищені звіти",
           "managers": "керівників", "people": "людей у циклі"}
SAME_PERSON = ("Затвердити вибір не може ні той, хто заповнював сторінку «Хто бачить звіти», ні той, хто запускає цикл. "
               "Оберіть іншу людину й затвердіть ще раз.")
PROTECTED = ("Звіт про людину з HR отримує лише прямий керівник. Приберіть інших отримувачів: {names}.")
MESSAGES = {"ok": "Збережено.", "bad": "Не збережено: оберіть отримувачів або «ніхто» (не обидва разом).",
            "name": "Не збережено: оберіть із довідника, хто затвердив вибір. Себе назвати не можна.",
            "noright": "Не збережено: у списку може бути лише людина з правом HR.",
            "self": "Не збережено: себе не можна додати в інші названі люди.",
            "hr": "Не збережено: оберіть людей з HR або «ніхто з HR» (не обидва разом).",
            "protected": "Не збережено: звіт про людину з HR отримує лише прямий керівник.",
            "same": "Не затверджено: ця людина заповнювала сторінку «Хто бачить звіти». Оберіть іншу.",
            "unsettled": "Не затверджено: спершу закрийте інші пункти про доступ до звітів."}
APPROVAL_CODES = ("access", "access_cleared", "approver_gone", "approver_same")
CODES = APPROVAL_CODES + ("undecided", "protected")


def _names(people) -> str:
    names = [p["name"] for p in people]
    return ", ".join(names[:NAMED_SHOWN]) + (" …" if len(names) > NAMED_SHOWN else "")


def _decided(p) -> bool:
    """A decision that still holds: a chosen manager the cycle no longer has is none."""
    return p["decided"] and not (p["first"] and not p["manager"]) and not (p["other"] and not p["second"])


def cleared_text(conn, cycle_id) -> str:
    """What cancelled the approval, in words."""
    found = repo_access.cancelled_by(conn, cycle_id)
    if not found["what"]:
        return tr(CLEARED)
    return tr(CLEARED_BY, what=", ".join(tr(CHANGED[code]) for code in found["what"]), who=found["who"],
              when=found["at"].astimezone(KYIV).strftime("%d.%m.%Y %H:%M"))


def open_items(conn, cycle_id, actor=None) -> list[dict]:
    """Everything about access that still stops the launch of this draft, the approval last: the lines of the launch
    checklist as {code, title, href}. [] exactly when `launch_obstacle` finds nothing."""
    obstacle = launch_obstacle(conn, cycle_id, actor)
    if obstacle is None:
        return []
    page = f"/app/admin/cycles/{cycle_id}/access"
    out = []
    if repo_access.confirmation(conn, cycle_id)["at"] is None and not repo_access.hr_decided(conn, cycle_id):
        out.append({"code": "hr", "title": tr("Виберіть, хто з HR бачить оцінки (або «ніхто з HR»)"),
                    "href": f"{page}#access-hr"})
    people = repo_access.recipients(conn, cycle_id)
    if wrong := [p for p in people if p["protected"] and (p["other"] or p["named"])]:
        out.append({"code": "protected", "title": tr(PROTECTED, names=_names(wrong)), "href": f"{page}#access-recipients"})
    if waiting := [p for p in people if not _decided(p)]:
        out.append({"code": "undecided", "href": f"{page}#access-recipients",
                    "title": tr("Не вирішено, хто отримає звіт, у {n}: {names}.", n=len(waiting), names=_names(waiting))})
    if obstacle[0] in APPROVAL_CODES:
        title = tr("Затвердіть, хто бачить звіти (власник компанії)") if obstacle[0] == "access" else obstacle[1]
        out.append({"code": "approval", "title": title, "href": f"/app/admin/cycles/{cycle_id}/launch#approval"})
    return out


def launch_obstacle(conn, cycle_id, actor=None) -> tuple[str, str] | None:
    """(code of `cycle_stage.DECISIONS`, the refusal) for what stops the launch of this draft about access, or None."""
    confirmed = repo_access.confirmation(conn, cycle_id)
    if confirmed["at"] is None:
        cleared = repo_access.approval_cleared(conn, cycle_id)
        return ("access_cleared", cleared_text(conn, cycle_id)) if cleared else ("access", tr(NO_CHOICE))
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
    """What the launch page shows about access: the facts the approver's letter will say, and the approval."""
    people = repo_access.recipients(conn, cycle_id)
    items = open_items(conn, cycle_id)
    return {"confirmed": repo_access.confirmation(conn, cycle_id),
            "cleared": cleared_text(conn, cycle_id) if repo_access.approval_cleared(conn, cycle_id) else None,
            "facts": repo_access.facts(conn, cycle_id),
            "undecided": sum(not _decided(p) for p in people),
            "unseen": repo_access.questions_without_competency(conn, cycle_id),
            "hr_decided": repo_access.hr_decided(conn, cycle_id),
            "to_approve": any(i["code"] == "approval" for i in items),
            "settled": all(i["code"] == "approval" for i in items),
            "directory": repo_access.directory(conn), "filled": repo_access.filled_by(conn, cycle_id)}


def for_viewer(conn, shown, email) -> dict | None:
    """The launch card with the reader marked on the HR list."""
    return shown and {**shown, "me": repo_access.person_of(conn, email)}


def parse_page(form) -> dict:
    """Outside bytes of the one save -> {rows, hr, protect, unprotect, managers} (`repo_access.save_page`). Each `row`
    field holds what the page showed for one person; a shape the page does not write is refused."""
    def keys(values):
        return sorted({str(v) for v in values if v})

    try:
        rows = []
        for i, raw in enumerate(form.getlist("row")):
            reviewee, first, other, nobody, named = json.loads(raw)
            rows.append({"reviewee": str(reviewee),
                         "was": {"first": bool(first), "other": bool(other), "nobody": bool(nobody), "named": keys(named)},
                         "now": {"first": form.get(f"first_{i}") == "1", "other": form.get(f"other_{i}") == "1",
                                 "nobody": form.get(f"nobody_{i}") == "1", "named": keys(form.getlist(f"named_{i}"))}})
        hr = None
        if raw := form.get("hr_was"):
            listed, nobody = json.loads(raw)
            hr = {"was": {"keys": keys(listed), "nobody": bool(nobody)},
                  "now": {"keys": keys(form.getlist("viewer")), "nobody": form.get("nobody") == "1"}}
    except (ValueError, TypeError):
        raise HTTPException(status_code=400, detail="bad request") from None
    action = str(form.get("action") or "")
    dropped = [action.removeprefix("drop:")] if action.startswith("drop:") else []  # the × beside a protected name
    return {"rows": rows, "hr": hr, "protect": keys(form.getlist("person")),
            "unprotect": keys([*form.getlist("unprotect"), *dropped]), "managers": action == "save_managers"}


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

    def render(request, conn, cycle, email, errors=None, sent=None):
        """The page with what is stored; after a refused save, with what was sent."""
        cycle_id, draft = cycle["id"], cycle["status"] == "draft"
        facts = repo_access.facts(conn, cycle_id)
        hr = repo_access.hr_people(conn, cycle_id)
        confirmed = repo_access.confirmation(conn, cycle_id)
        listed = sorted(h["key"] for h in hr if h["listed"] and h["holds"])
        nobody = not any(h["listed"] for h in hr) and (confirmed["at"] is not None or repo_access.hr_decided(conn, cycle_id))
        hr_state = {"now": {"keys": listed, "nobody": nobody}, "was": {"keys": listed, "nobody": nobody}}
        rows = {r["reviewee"]: r for r in (sent or {}).get("rows", ())}
        people = []
        for p in repo_access.recipients(conn, cycle_id):
            row = rows.get(p["reviewee"])
            was = row["was"] if row else repo_access.visible(p)
            people.append({**p, "shown": row["now"] if row else was, "row": json.dumps(
                [p["reviewee"], was["first"], was["other"], was["nobody"], was["named"]], ensure_ascii=False),
                "error": errors and errors.get(f"row:{p['reviewee']}") and tr(MESSAGES[errors[f"row:{p['reviewee']}"]])})
        if sent and sent["hr"]:
            hr_state = sent["hr"]
        code = request.query_params.get("m")
        return templates.TemplateResponse(request, "access.html", {
            "csrf": csrf_token(request), "cycle": cycle, "editable": draft,
            "note": tr("Нічого не збережено: виправте позначені поля. Введене лишилося на сторінці.") if errors
            else tr(MESSAGES[code]) if code in MESSAGES else None,
            "saved": not errors and code == "ok", "refused": bool(errors), "hr": hr, "hr_state": hr_state,
            "hr_was": json.dumps([hr_state["was"]["keys"], hr_state["was"]["nobody"]], ensure_ascii=False),
            "field_errors": {k: tr(MESSAGES[v]) for k, v in (errors or {}).items() if k in ("hr", "protect")},
            "protect": (sent or {}).get("protect") or (), "unprotect": (sent or {}).get("unprotect", ()),
            "confirmed": confirmed, "people": people,
            "directory": repo_access.directory(conn), "added": repo_access.added_keys(conn, cycle_id),
            "me": repo_access.person_of(conn, email), "self_added": {h["key"] for h in facts["hr"] if h["self"]},
            "protected": repo_access.protected_keys(conn, cycle_id),
            "unseen": repo_access.questions_without_competency(conn, cycle_id),
            "cleared": cleared_text(conn, cycle_id) if repo_access.approval_cleared(conn, cycle_id) else None},
            status_code=400 if errors else 200)

    @app.get("/app/admin/cycles/{cycle_id}/access")
    def show(cycle_id: uuid.UUID, request: Request, email: str = Depends(signed_in_email), conn=Depends(admin)):
        return render(request, conn, cycle_360(conn, cycle_id), email)

    def save_all(request, conn, cycle_id, form, actor):
        """The one save of the page: nothing is written when a field is refused."""
        cycle = cycle_360(conn, cycle_id)
        sent = parse_page(form)
        errors = repo_access.save_page(conn, cycle_id, sent, actor) if cycle["status"] == "draft" else {"page": "not_draft"}
        if "page" in errors:
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        if errors:
            return render(request, conn, cycle, actor, errors, sent)
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/access?m=ok", status_code=303)

    def approve(conn, cycle_id, form, actor):
        """The one approval, from the launch checklist: only when nothing else about access is open."""
        cycle = cycle_360(conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        if any(i["code"] != "approval" for i in open_items(conn, cycle_id)):
            result = "unsettled"
        else:
            result = repo_access.approve(conn, cycle_id, str(form.get("approver") or ""), actor)
        if result == "not_draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/launch?m={result}#approval", status_code=303)

    def act(conn, cycle_id, form, actor) -> str:
        cycle = cycle_360(conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        action = form.get("action")
        if action == "hr":  # the list and the approval in one request: no page sends it, the rule of `approve` holds
            keys, nobody = [str(k) for k in form.getlist("viewer")], form.get("nobody") == "1"
            if nobody == bool(keys):
                return "hr"
            with conn.transaction() as whole:
                result = repo_access.save_hr_list(conn, cycle_id, keys, str(form.get("approver") or ""), actor)
                if result == "ok" and any(i["code"] != "approval" for i in open_items(conn, cycle_id)):
                    result = "unsettled"
                    raise psycopg.Rollback(whole)
            return result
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
        action = str(form.get("action") or "")
        if action in ("save", "save_managers", "save_protected") or action.startswith("drop:"):
            return await run_in_threadpool(save_all, request, conn, cycle_id, form, email)
        if form.get("action") == "approve":
            return await run_in_threadpool(approve, conn, cycle_id, form, email)
        result = await run_in_threadpool(act, conn, cycle_id, form, email)
        if result == "not_draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}/access?m={result}", status_code=303)
