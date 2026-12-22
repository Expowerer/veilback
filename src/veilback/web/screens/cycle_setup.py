"""Cycle setup screen (RULES C1-C3): list cycles, create a draft, edit name + the two visibility settings
(R2/R3) + the ordered question list, only while the cycle is a draft. Launch is a later unit (key ceremony)."""
import os
import secrets
import uuid
from functools import partial
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.web import repo_people, testkeys
from veilback.web.once import Once
from veilback.web.screens import people as people_step
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token
from veilback.core.cycle_kind import step_refusal
from veilback.core.run_mode import mode_for
from veilback.jobs import ai_themes
from veilback.web.screens.nominate import MAX_PEERS

SCOPE = "surveys_admin"
VIEWS = ("summary", "full")  # R2, default first
MODES = ("employee", "manager", "approver", "admin")  # reviewer selection mode, default first; locked at launch (0064)
CYCLE_TYPES = {"annual": "Річний", "half_year": "Піврічний", "quarterly": "Квартальний",
               "probation": "Випробувальний термін"}  # NULL = not set (0064)
ACCESS_LEVELS = ("share", "view", "full")  # report access level, default first; locked at launch (0050)
ROLES = {"self": "Самооцінка", "manager": "Керівник", "peer": "Колеги", "report": "Підлеглі"}  # who is asked (0065)
MAX_QUESTIONS, MAX_TEXT, MAX_NAME = 60, 500, 200
EXTRA_TEXTS = {"title": 100, "note": MAX_TEXT, "text_self": MAX_TEXT, "text_manager": MAX_TEXT,
               "text_report": MAX_TEXT}  # the optional texts of one question and their lengths (0075)
OPEN_NEEDS_TEXT = ("Відкрите питання відповідається лише текстом: увімкніть «Вільний текст (коментарі)» в "
                   "налаштуваннях або видаліть це питання.")
PMSG = {"ok": ("ok", "Учасників оновлено."),
        "peer": ("warn", "Частину пар не додано: одна людина вже затверджена колегою іншої (анонімність). "
                         "Приберіть колегу зі списку колег для оцінки, потім додайте керівника."),
        "bad": ("warn", "Не вдалося: людини немає в циклі, або керівника немає в довіднику, або це та сама людина."),
        "guest": ("ok", "Рецензента додано."),
        "guestbad": ("warn", "Не додано: рецензент має бути людиною з довідника поза згенерованим списком, "
                             f"не більше {MAX_PEERS} колег, і не керівник чи підлеглий цієї особи (анонімність)."),
        "ext_bad": ("warn", "Не запрошено: вкажіть імʼя та коректну пошту."),
        "ext_directory": ("warn", "Не запрошено: це людина з довідника, додайте її як звичайного рецензента."),
        "ext_domain": ("warn", "Не запрошено: пошта на домені компанії."),
        "ext_already": ("warn", "Не запрошено: на цю пошту в цьому циклі вже є запрошення."),
        "ext_peer": ("warn", f"Не запрошено: людини немає в циклі, або в неї вже {MAX_PEERS} колег."),
        "ext_revoked": ("ok", "Запрошення відкликано."),
        "ext_gone": ("warn", "Такого чинного запрошення немає.")}
KYIV = ZoneInfo("Europe/Kyiv")


def apply_action(rows: list[dict], action: str) -> list[dict]:
    """The list-editing buttons: `add`, `remove:i`, `up:i`, `down:i`. Order is the list order (C2)."""
    verb, _, arg = action.partition(":")
    i = int(arg) if arg.isdigit() else -1
    rows = [dict(r) for r in rows]
    if verb == "add" and len(rows) < MAX_QUESTIONS:
        rows.append({"text": "", "has_comment": False, "roles": list(ROLES)})
    elif verb == "add_open" and len(rows) < MAX_QUESTIONS:
        rows.append({"text": "", "has_comment": True, "roles": list(ROLES), "scored": False})
    elif verb == "remove" and 0 <= i < len(rows):
        del rows[i]
    elif verb == "up" and 0 < i < len(rows):
        rows[i - 1], rows[i] = rows[i], rows[i - 1]
    elif verb == "down" and 0 <= i < len(rows) - 1:
        rows[i + 1], rows[i] = rows[i], rows[i + 1]
    return rows


def parse_closes_at(raw: str) -> datetime | None:
    """The `datetime-local` value (`2026-12-20T18:00`, Kyiv wall time, the zone the answer form shows) -> aware
    datetime, or None when empty or not that shape."""
    try:
        naive = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return naive.replace(tzinfo=KYIV) if naive.tzinfo is None else None


def closes_input(closes_at) -> str:
    """Stored instant -> the Kyiv wall time the form field takes."""
    return closes_at.astimezone(KYIV).strftime("%Y-%m-%dT%H:%M") if closes_at else ""


def parse_form(form) -> dict:
    """Outside bytes -> clean values. Unknown view -> the default (R2); checkbox absent -> off (R3)."""
    view = form.get("manager_report_view")
    closes_raw = (form.get("closes_at") or "").strip()
    comment_idx = {v for v in form.getlist("comment") if v.isdigit()}
    rows = [{"text": t.strip(), "has_comment": str(i) in comment_idx} for i, t in enumerate(form.getlist("q_text"))]
    ticked = {role: set(form.getlist(f"role_{role}")) for role in ROLES}
    for i, row in enumerate(rows):  # without the marker the form had no role boxes: every role
        row["roles"] = [role for role in ROLES if str(i) in ticked[role]] if form.get("roles_form") else list(ROLES)
    for key in EXTRA_TEXTS:  # one field per question, same order; an empty one is left out
        for row, value in zip(rows, form.getlist(f"q_{key}")):
            if value.strip():
                row[key] = value.strip()
    for i, row in enumerate(rows):
        if str(i) in form.getlist("unscored"):
            row.update(scored=False, has_comment=True)
    return {
        "name": (form.get("name") or "").strip(),
        "manager_report_view": view if view in VIEWS else VIEWS[0],
        "hr_sees_comments": form.get("hr_sees_comments") == "1",
        "free_text": form.get("free_text") == "1",  # default off: an explicit opt-in
        "ai_paraphrase": form.get("ai_paraphrase") == "1",
        "reviewer_mode": form.get("reviewer_mode") if form.get("reviewer_mode") in MODES else MODES[0],
        "report_access_level": form.get("report_access_level") if form.get("report_access_level") in ACCESS_LEVELS
        else ACCESS_LEVELS[0],
        "cycle_type": form.get("cycle_type") if form.get("cycle_type") in CYCLE_TYPES else None,
        # kept only in approver mode: no other mode has an appointed person
        "peer_approver": ((form.get("peer_approver") or "").strip().lower() or None)
        if form.get("reviewer_mode") == "approver" else None,
        "closes_raw": closes_raw,
        "closes_at": parse_closes_at(closes_raw) if closes_raw else None,
        "rows": rows[:MAX_QUESTIONS],
        "action": form.get("action") or "save",
    }


def validate(values: dict) -> str | None:
    if not values["name"] or len(values["name"]) > MAX_NAME:
        return f"Назва обовʼязкова, до {MAX_NAME} символів."
    if any(len(r["text"]) > MAX_TEXT for r in values["rows"]):
        return f"Питання: до {MAX_TEXT} символів."
    if any(len(r.get(key, "")) > limit for r in values["rows"] for key, limit in EXTRA_TEXTS.items()):
        return f"Коротка назва: до {EXTRA_TEXTS['title']} символів; примітка й формулювання: до {MAX_TEXT}."
    if any(not r["text"] and any(key in r for key in EXTRA_TEXTS) for r in values["rows"]):
        return "Заповніть спільний текст питання: без нього назву, примітку й формулювання не збережено."
    if not values.get("free_text") and any(r["text"] and not r.get("scored", True) for r in values["rows"]):
        return OPEN_NEEDS_TEXT
    if any(not r["roles"] for r in values["rows"] if r["text"]):
        return "Для кожного питання позначте хоча б одну роль, яка на нього відповідає."
    asked = {role for r in values["rows"] if r["text"] for role in r["roles"]}
    if asked and (missing := [label for role, label in ROLES.items() if role not in asked]):
        return f"Кожна роль повинна мати хоча б одне питання. Без питань: {', '.join(missing)}."
    if values["closes_raw"] and (values["closes_at"] is None or values["closes_at"] <= datetime.now(timezone.utc)):
        return "Дата закриття: вкажіть майбутній момент (час за Києвом) або залиште порожнім."
    return None


def register(app, repo, cycles, get_conn, signed_in_email, test_mode=None, dev_launch=False):
    """Mounts the routes. `repo` = the web repo (grant copy, W4); `cycles` = veilback.web.repo_cycles.
    P3: the AI paraphrase switch works only in test mode until the CEO confirms the key. `test_mode=None` reads
    what pulse.register stored in app.state (the same flag); web.py passes it explicitly."""
    def ai_allowed() -> bool:
        if bool(test_mode) or bool(getattr(app.state, "pulse_demo", False)):  # both = settings.test_mode
            return True
        return bool(dev_launch) and ai_themes.fake_selected(os.environ)  # dev: the sample provider only, no outside call

    mode = mode_for(test_mode, dev_launch)

    once = Once()

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """C1: every route here needs the surveys_admin scope (re-read from the synced copy each request)."""
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_360(conn, cycle_id):
        """The 360 cycle of this id, else 404. `get_cycle` does not check `kind`; `list_cycles` holds 360 cycles only, so
        a pulse wave (its screens are under /app/pulse) is never opened or changed here."""
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or all(c["id"] != cycle_id for c in cycles.list_cycles(conn)):
            raise HTTPException(status_code=404)
        return cycle

    def approver_refusal(conn, values) -> str | None:
        """Mode `approver` needs a person of the directory, whatever the form sent."""
        if values["reviewer_mode"] != "approver":
            return None
        if values["peer_approver"] in {o["work_email"].lower() for o in cycles.directory_options(conn)}:
            return None
        return "Оберіть із довідника людину, яка затверджуватиме колег."

    def approved_peers_warning(conn, cycle) -> bool:
        """A draft switched to `approver` keeps the peers approved before; the page says so."""
        return (cycle["status"] == "draft" and cycle["reviewer_mode"] == "approver"
                and cycles.has_approved_peers(conn, cycle["id"]))

    def external_guests(conn, cycle_id):
        """Outside reviewers of the cycle; None = the guest screen is not registered (real mode)."""
        fetch = getattr(cycles, "list_external", None) if getattr(app.state, "guests_on", False) else None
        return fetch(conn, cycle_id) if fetch else None

    def page(request, name, status_code=200, **ctx):
        return templates.TemplateResponse(request, f"cycle_setup/{name}", {"csrf": csrf_token(request), "dev_launch": dev_launch,
                                          "test_keys_on": testkeys.enabled_on(app), "no_anonymity": testkeys.NO_ANONYMITY,
                                          "cycle_types": CYCLE_TYPES, "roles": ROLES, **ctx},
                                          status_code=status_code)

    def step_context(request, conn, cycle, step=None, flow_state=None):
        """The wizard's tabs and step «Учасники». A forced step gets its own tab group, so the step the browser kept for
        this page does not override it."""
        data = getattr(cycles, "people_repo", repo_people)
        return {"step": step, "tabs": f"bw-{secrets.token_hex(3)}" if step else "bw",
                "flow": people_step.context(data, conn, cycle, request.query_params, flow_state)}

    def setup_page(request, conn, cycle, status_code=200, step=None, flow_state=None):
        """The wizard with the stored values of the cycle. Step «Учасники» (screens/people) renders through it."""
        cycle_id = cycle["id"]
        people = cycles.list_people(conn, cycle_id)
        step = step or ("p" if request.query_params.get("p") else None)
        return page(request, "edit.html", status_code, cycle=cycle, rows=cycles.list_questions(conn, cycle_id),
                    editable=cycle["status"] == "draft", error=None, saved=request.query_params.get("saved"),
                    ai_allowed=ai_allowed(), kept_peers=approved_peers_warning(conn, cycle),
                    closes_value=closes_input(cycle["closes_at"]), people=people,
                    approvers=cycles.directory_options(conn) if cycle["status"] == "draft" else [],
                    guests=cycles.guest_options(conn, cycle_id) if people and cycle["status"] == "draft" else [],
                    external=external_guests(conn, cycle_id),
                    pmsg=PMSG.get(request.query_params.get("p")), closed=request.query_params.get("closed"),
                    closenotice=request.query_params.get("closenotice"),
                    **step_context(request, conn, cycle, step, flow_state))

    app.state.setup_page = setup_page

    @app.get("/app/admin/cycles")
    def list_page(request: Request, conn=Depends(admin)):
        return page(request, "list.html", cycles=cycles.list_cycles(conn), error=None)

    @app.post("/app/admin/cycles")
    async def create(request: Request, conn=Depends(admin)):
        name = ((await request.form()).get("name") or "").strip()
        if not name or len(name) > MAX_NAME:
            return page(request, "list.html", 400, cycles=await run_in_threadpool(cycles.list_cycles, conn),
                        error=f"Назва обовʼязкова, до {MAX_NAME} символів.")
        cycle_id = await run_in_threadpool(once, (request.session.get("email"), "cycle", name),
                                           partial(cycles.create_draft, conn, name))
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}", status_code=303)

    @app.get("/app/admin/cycles/{cycle_id}")
    def edit_page(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return setup_page(request, conn, cycle_360(conn, cycle_id))

    @app.post("/app/admin/cycles/{cycle_id}/participants")
    async def participants(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """C6-C8: generate the fixed rows from the directory, or change one person's manager for this cycle."""
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":  # C9
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        actor = request.session["email"]  # `admin` ran signed_in_email, so the session holds it
        if form.get("action") == "set_manager":
            result = await run_in_threadpool(
                cycles.set_manager, conn, cycle_id, (form.get("reviewee") or "").strip().lower(),
                (form.get("manager") or "").strip().lower(), actor)
        else:
            result = "ok" if await run_in_threadpool(cycles.generate_participants, conn, cycle_id, actor) is not None \
                else "not_draft"
        if result == "not_draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?p={ {'ok': 'ok', 'peer_conflict': 'peer'}.get(result, 'bad') }", status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}/guest")
    async def add_guest(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """Draft only: a directory person outside the generated set becomes an approved peer reviewer of one person."""
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        result = await run_in_threadpool(
            cycles.add_extra_reviewer, conn, cycle_id, (form.get("reviewee") or "").strip().lower(),
            (form.get("reviewer") or "").strip().lower(), request.session["email"], MAX_PEERS)
        if result == "not_draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?p={'guest' if result == 'ok' else 'guestbad'}",
                                status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}/close")
    async def close(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """C11: a launched cycle this process may act on (a real one in real mode, a test one in test / dev) -> closed (C5: signing keys deleted in the same step); the relay's
        tick then writes its close marker (G3, G7). Anything else: 409, nothing written."""
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if refusal := step_refusal(cycle, mode):
            raise HTTPException(status_code=409, detail=refusal)
        if cycle["status"] != "launched":
            raise HTTPException(status_code=409, detail="the cycle is not launched")
        if not await run_in_threadpool(cycles.close_cycle, conn, cycle_id):
            raise HTTPException(status_code=409, detail="the cycle is not launched")
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?closed=1", status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}/notify-closed")
    async def notify_closed(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """X10: queue the all-participants "closed" mail once per cycle. The result is neutral (no count, nothing about
        who answered); a second click says "already"."""
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] not in ("closed", "released"):
            raise HTTPException(status_code=409, detail="the cycle is not closed")
        queued = await run_in_threadpool(cycles.request_close_notice, conn, cycle_id, request.session["email"])
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?closenotice={'queued' if queued else 'already'}",
                                status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}")
    async def save(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":  # C1/C2: nothing changes once launched
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        values = parse_form(await request.form())
        values["ai_paraphrase"] = values["ai_paraphrase"] and values["free_text"] and ai_allowed()  # the server decides, not the form
        rows = apply_action(values["rows"], values["action"])
        if values["action"] == "save":
            rows = [r for r in rows if r["text"]]  # blank rows are dropped on save, kept while editing
            if not values["free_text"]:  # no free text: no question may carry a comment field (open ones: refused)
                rows = [{**r, "has_comment": False} if r.get("scored", True) else r for r in rows]
            error = validate(values) or await run_in_threadpool(approver_refusal, conn, values)
            if error is None:
                ok = await run_in_threadpool(
                    cycles.save_draft, conn, cycle_id, values["name"], values["manager_report_view"],
                    values["hr_sees_comments"], values["closes_at"], [(r["text"], r["has_comment"]) for r in rows],
                    values["ai_paraphrase"], values["free_text"], values["reviewer_mode"], values["report_access_level"], values["cycle_type"],
                    values["peer_approver"], [r["roles"] for r in rows],
                    **({"extras": rows} if any("scored" in r or EXTRA_TEXTS.keys() & r.keys() for r in rows) else {}))
                if not ok:
                    raise HTTPException(status_code=409, detail="the cycle is not a draft")
                return RedirectResponse(f"/app/admin/cycles/{cycle_id}?saved=1", status_code=303)
        else:
            error = None
        shown = {**cycle, "name": values["name"], "manager_report_view": values["manager_report_view"],
                 "hr_sees_comments": values["hr_sees_comments"], "ai_paraphrase": values["ai_paraphrase"],
                 "free_text": values["free_text"], "reviewer_mode": values["reviewer_mode"],
                 "report_access_level": values["report_access_level"], "cycle_type": values["cycle_type"],
                 "peer_approver": values["peer_approver"]}
        return page(request, "edit.html", 400 if error else 200, cycle=shown, rows=rows, editable=True,
                    error=error, saved=None, unsaved=True, closes_value=values["closes_raw"], ai_allowed=ai_allowed(),
                    kept_peers=await run_in_threadpool(approved_peers_warning, conn, shown),
                    people=(people := await run_in_threadpool(cycles.list_people, conn, cycle_id)),
                    **await run_in_threadpool(step_context, request, conn, shown,
                                              "f" if values["action"] != "save" else None),
                    approvers=await run_in_threadpool(cycles.directory_options, conn),
                    guests=await run_in_threadpool(cycles.guest_options, conn, cycle_id) if people else [], pmsg=None,
                    external=await run_in_threadpool(external_guests, conn, cycle_id))
