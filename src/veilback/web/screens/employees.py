"""«Співробітники»: the copy of the company directory for `surveys_admin` and `surveys_hr`: name, work email, department,
manager, access state, location, the band of the length of service, people who left, when the copy was last refreshed, and the mismatch list of the last refresh (W6).
The source system is where a person is changed or removed. An admin may correct a manager and add a person by hand (0151):
both live beside the copy and outlast the refresh; neither gives a right to sign in. No answer or form state."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_directory
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SCOPES = {"surveys_admin", "surveys_hr"}
ADMIN = "surveys_admin"
ACCESS = {"new": ("", "Ще не входив(ла)"), "listed": ("", "У довіднику"),
          "joined": ("ok", "Приєднався(лась)"), "left": ("", "Деактивовано")}
SAVED = {"manager": "Керівника виправлено. Наступні оновлення довідника цього не змінять.",
         "undone": "Виправлення прибрано: діє керівник із кадрової системи.",
         "added": "Людину додано. Листа їй не надіслано; увійти вона зможе, коли зʼявиться в кадровій системі.",
         "removed": "Людину прибрано."}
REFUSED = {
    "person": "Такої людини в довіднику немає.",
    "manager": "Такого керівника в довіднику немає.",
    "self": "Людина не може бути власним керівником.",
    "own_row": "Свого керівника не змінюють самі: це має зробити інший адміністратор.",
    "own": "Себе не можна записати керівником людини: це має зробити інший адміністратор.",
    "loop": "Обрана людина сама підпорядковується цьому співробітнику. Спершу змініть її керівника.",
    "address": "Вкажіть робочу пошту, наприклад name@company.com.",
    "domain": "Це не робоча пошта компанії. Людину ззовні запрошують у чернетку циклу як зовнішнього рецензента.",
    "exists": "Людина з такою поштою вже є в довіднику.",
    "guest": "Цю адресу вже запрошено як зовнішнього рецензента. Спершу відкличте запрошення.",
    "none": "Цю людину додано не вручну, або вона вже є в кадровій системі.",
    "used": "Людина вже бере участь у циклі або є чиїмось керівником: прибрати її не можна.",
}
REASONS = {
    "never_signed_in": "Ще жодного разу не входив(ла) в сервіс",
    "ambiguous_address": "Одна пошта в кількох активних записах: такої людини в списку немає",
    "no_source_id": "Запис без ідентифікатора: такої людини в списку немає",
    "hand_conflict": "Додано вручну, а система HR має на цю пошту запис іншої людини. Самі вони не обʼєднуються: перевірте, чи це одна людина",
}


def synced_at(conn) -> str | None:
    """Time of the last successful directory refresh, Kyiv time (UTC if the tz database is missing), or None."""
    row = conn.execute("SELECT last_success_at FROM sync_status WHERE sync_type = 'directory'").fetchone()
    if row is None:
        return None
    try:
        return tr("{when} (Київ)", when=row["last_success_at"].astimezone(ZoneInfo("Europe/Kyiv")).strftime("%d.%m.%Y %H:%M"))
    except ZoneInfoNotFoundError:
        return row["last_success_at"].strftime("%d.%m.%Y %H:%M UTC")


def register(app, repo, get_conn, signed_in_email):
    def show(request, conn, scopes, status_code=200, error=None, form=None):
        rows = [{**r, "tenure": r["tenure_band"] and tr(r["tenure_band"]), "chip": (ACCESS[r["access"]][0], tr(ACCESS[r["access"]][1]))} for r in repo_directory.people(conn)]
        me = request.session["email"]
        edit = ((form or {}).get("person") or "").strip().lower()
        if repo_directory.is_own_row(edit, me):  # 0241: no form for one's own manager
            edit, error, status_code = "", error or "own_row", 409
        saved = SAVED.get(request.query_params.get("saved"))
        return templates.TemplateResponse(request, "employees.html", {
            "csrf": csrf_token(request), "people": rows, "left": repo_directory.left(conn), "synced": synced_at(conn),
            "can_edit": ADMIN in scopes, "me": me.lower(), "editing": next((r for r in rows if r["work_email"] == edit), None),
            "error": tr(REFUSED[error]) if error else None, "saved": tr(saved) if saved else None, "form": form or {},
            "left_chip": tr(ACCESS["left"][1]),
            "mismatches": [{**r, "why": tr(REASONS.get(r["reason"], r["reason"]))} for r in repo_directory.mismatches(conn)
                           if r["reason"] != "never_signed_in" or repo_directory.collecting(conn)]},
            status_code=status_code)

    @app.get("/app/admin/employees")
    def employees(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = set(repo.get_scopes(conn, email))
        if not SCOPES & scopes:
            raise HTTPException(status_code=403, detail="not allowed")
        return show(request, conn, scopes)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if ADMIN not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    async def change(request, conn, saved, act):
        """`act(form, actor)` -> 'ok' or a code of REFUSED."""
        form = {k: str(v).strip() for k, v in (await request.form()).items()}
        code = await run_in_threadpool(act, form, request.session["email"])
        if code == "ok":
            return RedirectResponse(f"/app/admin/employees?saved={saved}", status_code=303)
        return await run_in_threadpool(show, request, conn, {ADMIN}, 409, code, form)

    @app.post("/app/admin/employees/edit")
    async def edit(request: Request, conn=Depends(admin)):
        form = {"person": str((await request.form()).get("person") or "")}
        return await run_in_threadpool(show, request, conn, {ADMIN}, 200, None, form)

    @app.post("/app/admin/employees/manager")
    async def manager(request: Request, conn=Depends(admin)):
        return await change(request, conn, "manager", lambda f, me: repo_directory.correct_manager(
            conn, f.get("person", ""), f.get("manager", ""), me))

    @app.post("/app/admin/employees/manager/undo")
    async def undo(request: Request, conn=Depends(admin)):
        return await change(request, conn, "undone", lambda f, me: "own_row" if repo_directory.is_own_row(
            f.get("person", ""), me) else "ok" if repo_directory.undo_correction(conn, f.get("person", ""), me) else "person")

    @app.post("/app/admin/employees/add")
    async def add(request: Request, conn=Depends(admin)):
        return await change(request, conn, "added", lambda f, me: repo_directory.add_person(
            conn, f.get("email", ""), f.get("name", ""), f.get("manager", ""), me))

    @app.post("/app/admin/employees/remove")
    async def remove(request: Request, conn=Depends(admin)):
        return await change(request, conn, "removed", lambda f, me: repo_directory.remove_person(conn, f.get("person", ""), me))
