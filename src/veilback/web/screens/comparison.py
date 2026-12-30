"""The pilot comparison of comments (migration 0334): the security owner names the readers and can delete early; a
named reader sees the originals and the AI summaries in one mixed list and marks each text. Which of the two a text is
shows only after it is marked. The database checks who may read and writes down every opening; texts are opened here
with the report key. Every step is a POST, so «view as» and «act as» can never read or change anything."""
import secrets
import uuid

import psycopg
from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import comparison
from veilback.core import report_crypto as rc
from veilback.i18n import tr
from veilback.web import report_seal
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

PAGE = "/app/comparison"
ADDED = {"unknown": "Такої людини в довіднику немає.",
         "barred": ("Ця людина не може читати: вона має право HR чи адміністратора опитувань або в цьому циклі "
                    "відповідала, кого оцінювали чи була керівником."),
         "over": "Оригінали цього циклу вже видалено або їхній строк минув."}


def is_owner(scopes) -> bool:
    scopes = set(scopes)
    return "surveys_security" in scopes and not {"surveys_admin", "surveys_hr"} & scopes


def opened(conn, actor, cycle_id) -> list[dict]:
    """The texts this reader sees now, in a new random order. One call is one opening in the record."""
    rows = conn.execute("SELECT id, sealed, meaning, recognised FROM comparison_open(%s, %s)", (actor, cycle_id)).fetchall()
    if not rows:
        return []
    key = conn.execute("SELECT kid, wrapped FROM comparison_key_of(%s, %s)", (actor, cycle_id)).fetchone()
    private = report_seal.private_key()
    if key is None or key["kid"] != rc.fingerprint(rc.public_of(private)):
        raise rc.ReportKeyError("the originals were sealed for another report key")
    data_key = rc.unwrap_data_key(private, str(cycle_id), bytes(key["wrapped"]))
    out = []
    for r in rows:
        kind, text = comparison.open_item(data_key, str(cycle_id), str(r["id"]), r["sealed"])
        out.append({"id": str(r["id"]), "kind": kind, "text": text, "rated": r["meaning"] is not None,
                    "meaning": r["meaning"], "recognised": r["recognised"]})
    secrets.SystemRandom().shuffle(out)
    return sorted(out, key=lambda x: x["rated"])  # still to do first, each part in its random order


def rate(conn, actor, cycle_id, item_id, meaning: bool, recognised: bool) -> None:
    kind = next((i["kind"] for i in opened(conn, actor, cycle_id) if i["id"] == str(item_id)), None)
    if kind is None:
        raise HTTPException(status_code=404)
    conn.execute("SELECT comparison_rate(%s, %s, %s, %s, %s, %s)", (actor, cycle_id, item_id, kind, meaning, recognised))


def listing(conn, actor, owner: bool) -> list[dict]:
    out = []
    for c in conn.execute("SELECT cycle_id, name, until, deleted, may_read FROM comparison_cycles(%s)", (actor,)).fetchall():
        entry = {**c, "id": str(c["cycle_id"]), "readers": [], "totals": []}
        if owner:
            entry["readers"] = conn.execute("SELECT person_key, email FROM comparison_readers(%s, %s)",
                                            (actor, c["cycle_id"])).fetchall()
            entry["totals"] = conn.execute("SELECT kind, rated, meaning, recognised FROM comparison_totals(%s, %s)",
                                           (actor, c["cycle_id"])).fetchall()
        out.append(entry)
    return out


def register(app, repo, get_conn, signed_in_email):
    def show(request, conn, email, **more):
        owner = is_owner(repo.get_scopes(conn, email))
        cycles = listing(conn, email, owner)
        if not owner and not cycles:
            raise HTTPException(status_code=404)
        response = templates.TemplateResponse(request, "comparison.html", {
            "csrf": csrf_token(request), "owner": owner, "cycles": cycles, "texts": None, "opened_cycle": None,
            "note": None, **more})
        response.headers["Cache-Control"] = "no-store"
        return response

    async def read_form(request):
        form = await request.form()
        try:
            return form, uuid.UUID(str(form.get("cycle")))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad request") from None

    async def database(work):
        try:
            return await run_in_threadpool(work)
        except psycopg.errors.InsufficientPrivilege:
            raise HTTPException(status_code=403, detail="not allowed") from None
        except rc.ReportKeyError:
            raise HTTPException(status_code=503, detail="the originals do not open with this key") from None

    def texts_page(request, conn, email, cycle_id):
        texts = opened(conn, email, cycle_id)
        return show(request, conn, email, texts=texts, opened_cycle=str(cycle_id))

    @app.get(PAGE)
    def page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        return show(request, conn, email)

    @app.post(PAGE + "/open")
    async def open_texts(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        _, cycle_id = await read_form(request)
        return await database(lambda: texts_page(request, conn, email, cycle_id))

    @app.post(PAGE + "/rate")
    async def mark(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form, cycle_id = await read_form(request)
        try:
            item_id = uuid.UUID(str(form.get("item")))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad request") from None
        values = [form.get("meaning"), form.get("recognised")]
        if any(v not in ("0", "1") for v in values):
            raise HTTPException(status_code=400, detail="bad request")

        def work():
            rate(conn, email, cycle_id, item_id, values[0] == "1", values[1] == "1")
            return texts_page(request, conn, email, cycle_id)

        return await database(work)

    def owners_only(conn, email):
        if not is_owner(repo.get_scopes(conn, email)):
            raise HTTPException(status_code=403, detail="not allowed")

    @app.post(PAGE + "/readers/add")
    async def add_reader(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form, cycle_id = await read_form(request)
        person = str(form.get("email") or "").strip()[:200]

        def work():
            owners_only(conn, email)
            result = conn.execute("SELECT comparison_reader_add(%s, %s, %s) AS r", (email, cycle_id, person)).fetchone()["r"]
            if result == "added":
                return RedirectResponse(PAGE, status_code=303)
            return show(request, conn, email, note=tr(ADDED[result]))

        return await database(work)

    @app.post(PAGE + "/readers/remove")
    async def remove_reader(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form, cycle_id = await read_form(request)

        def work():
            owners_only(conn, email)
            conn.execute("SELECT comparison_reader_remove(%s, %s, %s)", (email, cycle_id, str(form.get("person") or "")))
            return RedirectResponse(PAGE, status_code=303)

        return await database(work)

    @app.post(PAGE + "/delete")
    async def delete(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form, cycle_id = await read_form(request)
        if form.get("sure") != "1":
            raise HTTPException(status_code=400, detail="bad request")

        def work():
            owners_only(conn, email)
            conn.execute("SELECT comparison_delete(%s, %s)", (email, cycle_id))
            return RedirectResponse(PAGE, status_code=303)

        return await database(work)
