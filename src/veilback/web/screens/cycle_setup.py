"""Cycle setup screen (RULES C1-C3): list cycles, create a draft, edit name + the two visibility settings
(R2/R3) + the ordered question list, only while the cycle is a draft. Launch is a later unit (key ceremony)."""
import os
import re
import secrets
import uuid
from functools import partial
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.rule_switches import is_on
from veilback.web.settings import share_links_on
from veilback.web import ai_questions, comment_summaries, cycle_access, cycle_frame, repo_access, repo_act_as, repo_nominate, repo_people, repo_report, report_files, testkeys, repo_rules
from veilback.web.screens import answer_form
from veilback.web.once import Once
from veilback.web.screens import people as people_step
from veilback.web.screens.shell import templates
from veilback.i18n import tr
from veilback.web.security import csrf_token
from veilback.core.cycle_kind import step_refusal
from veilback.core.notify import MAX_REMINDER_DAYS, MAX_REMINDERS, NEW_PLAN, parse_reminder_days, reminder_days_text
from veilback.core.run_mode import REAL, mode_for
from veilback.jobs import ai_themes
from veilback.web.screens.nominate import MAX_PEERS

SCOPE = "surveys_admin"
FINISHED = ("released", "abandoned")  # what can be archived: published or cancelled (0089)
VIEWS = ("summary", "full")  # R2, default first
MODES = ("employee", "manager", "approver", "admin")  # reviewer selection mode, default first; locked at launch (0064)
CYCLE_TYPES = {"annual": "Річний", "half_year": "Піврічний", "quarterly": "Квартальний",
               "probation": "Випробувальний термін"}  # NULL = not set (0064)
ACCESS_LEVELS = ("share", "view", "full")  # report access level, default first; locked at launch (0050)
ROLES = {"self": "Самооцінка", "manager": "Керівник", "peer": "Колеги", "report": "Підлеглі"}  # who is asked (0065)
MAX_QUESTIONS, MAX_TEXT, MAX_NAME, MAX_INTRO = 60, 500, 200, 4000
STEPS = ("t", "f", "p", "s")  # the wizard's steps in their order
QUESTION_TYPES = {"score": "Оцінка 1–5", "comment": "Оцінка 1–5 з коментарем", "open": "Відкрите питання"}
EMPTY_QUESTION = "Порожнє питання: впишіть текст або видаліть рядок."
ORPHAN_TEXT = "Заповніть спільний текст питання: без нього назву, примітку й формулювання не збережено."
COMMENT_NEEDS_TEXT = ("Коментар — це вільний текст: увімкніть «Вільний текст (коментарі)» або змініть тип на "
                      "«Оцінка 1–5».")
AI_NEEDS_TEXT = ("Зовнішній ШІ працює лише з вільним текстом: увімкніть «Вільний текст (коментарі)» або вимкніть ШІ.")
EXTRA_TEXTS = {"title": 100, "note": MAX_TEXT, "text_self": MAX_TEXT, "text_manager": MAX_TEXT,
               "text_report": MAX_TEXT, "competency": 100}  # the optional texts of one question and their lengths (0075)
OPEN_NEEDS_TEXT = ("Відкрите питання відповідається лише текстом: увімкніть «Вільний текст (коментарі)» в "
                   "налаштуваннях або видаліть це питання.")
PMSG = {"ok": ("ok", "Учасників оновлено."),
        "peer": ("warn", "Частину пар не додано: одна людина вже затверджена колегою іншої (анонімність). "
                         "Приберіть колегу зі списку колег для оцінки, потім додайте керівника."),
        "second": ("warn", "Другого керівника не додано: ця людина вже має інше місце серед рецензентів цієї особи "
                           "(колега, підлеглий чи керівник) або ця особа є серед її колег. Приберіть той рядок."),
        "nofirst": ("warn", "Другого керівника не додано: спершу потрібен перший."),
        "bad": ("warn", "Не вдалося: людини немає в циклі, або керівника немає в довіднику, або це та сама людина."),
        "selfmgr": ("warn", "Не вдалося: себе не можна призначити керівником людини, якщо довідник цього не каже."),
        "guest": ("ok", "Рецензента додано."),
        "guestbad": ("warn", "Не додано: рецензент має бути людиною з довідника поза згенерованим списком, "
                             "не більше {max_peers} колег, і не керівник чи підлеглий цієї особи (анонімність)."),
        "ext_bad": ("warn", "Не запрошено: вкажіть імʼя та коректну пошту."),
        "ext_directory": ("warn", "Не запрошено: це людина з довідника, додайте її як звичайного рецензента."),
        "ext_domain": ("warn", "Не запрошено: пошта на домені компанії."),
        "ext_already": ("warn", "Не запрошено: на цю пошту в цьому циклі вже є запрошення."),
        "ext_peer": ("warn", "Не запрошено: людини немає в циклі, або в неї вже {max_peers} колег."),
        "ext_revoked": ("ok", "Запрошення відкликано."),
        "ext_gone": ("warn", "Такого чинного запрошення немає.")}
KYIV = ZoneInfo("Europe/Kyiv")


def question_type(row: dict) -> str:
    """score | comment | open: what the type box of a row shows, and what `parse_form` reads back."""
    if not row.get("scored", True):
        return "open"
    return "comment" if row.get("has_comment") else "score"


def new_question(kind: str) -> dict:
    row = {"text": "", "has_comment": kind != "score", "roles": list(ROLES)}
    return {**row, "scored": False} if kind == "open" else row


def apply_action(rows: list[dict], action: str) -> list[dict]:
    """The list-editing buttons: `add[:score|comment|open]`, `remove:i`, `up:i`, `down:i`. Order is the list
    order (C2)."""
    verb, _, arg = action.partition(":")
    i = int(arg) if arg.isdigit() else -1
    rows = [dict(r) for r in rows]
    if verb == "add" and len(rows) < MAX_QUESTIONS:
        rows.append(new_question(arg if arg in QUESTION_TYPES else "score"))
    elif verb == "add_open" and len(rows) < MAX_QUESTIONS:
        rows.append(new_question("open"))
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


def closes_raw_of(form) -> str:
    """`closes_at` (the day) and `closes_time` (typed digits: 18:00, 1800, 9.30, 18) -> the `YYYY-MM-DDTHH:MM` that
    `parse_closes_at` takes. What cannot be read stays as typed, so it is refused and shown again. A request without
    `closes_time` carries the whole moment in `closes_at`."""
    day = (form.get("closes_at") or "").strip()
    typed = form.get("closes_time")
    if typed is None or "T" in day:
        return day
    typed = typed.strip()[:10]
    if not day and not typed:
        return ""
    got = re.fullmatch(r"(\d{1,2})(?:[:. ]?(\d{2}))?", typed, re.ASCII)
    return f"{day}T{got[1]:0>2}:{got[2] or '00'}" if got else f"{day}T{typed}"


def one_line(value: str) -> str:
    """A question and its wordings are one paragraph: a line break typed or pasted into the box is stored as a space."""
    return " ".join(part.strip() for part in value.splitlines() if part.strip())


def parse_form(form) -> dict:
    """Outside bytes -> clean values. Unknown view -> the default (R2); checkbox absent -> off (R3)."""
    view = form.get("manager_report_view")
    closes_raw = closes_raw_of(form)
    types = form.getlist("q_type")  # one per question, same order; unknown or absent = a plain score
    rows = [{"text": one_line(t), "has_comment": False} for t in form.getlist("q_text")]
    for row, kind in zip(rows, types):
        row["has_comment"] = kind in ("comment", "open")
        if kind == "open":
            row["scored"] = False
    ticked = {role: set(form.getlist(f"role_{role}")) for role in ROLES}
    for i, row in enumerate(rows):  # without the marker the form had no role boxes: every role
        row["roles"] = [role for role in ROLES if str(i) in ticked[role]] if form.get("roles_form") else list(ROLES)
    must = set(form.getlist("q_required"))  # ticked rows only; the key is absent when not required
    for i, row in enumerate(rows):
        if str(i) in must:
            row["required"] = True
    for key in EXTRA_TEXTS:  # one field per question, same order; an empty one is left out
        for row, value in zip(rows, form.getlist(f"q_{key}")):
            if one_line(value):
                row[key] = one_line(value)
    return {
        "name": (form.get("name") or "").strip(),
        # None = the page sent no intro box: the stored text is left alone
        "intro": None if form.get("intro") is None else form.get("intro").replace("\r\n", "\n").strip(),
        "manager_report_view": view if view in VIEWS else VIEWS[0],
        "hr_sees_comments": form.get("hr_sees_comments") == "1",
        "assistant_access": form.get("assistant_access") == "1",
        "free_text": form.get("free_text") == "1",  # default off: an explicit opt-in
        "ai_paraphrase": form.get("ai_paraphrase") == "1",
        "summaries_for_hr": form.get("summaries_for_hr") == "1",  # default off
        "originals_until": None if form.get("originals_until") is None else form.get("originals_until").strip(),
        "reviewer_mode": form.get("reviewer_mode") if form.get("reviewer_mode") in MODES else MODES[0],
        "report_access_level": form.get("report_access_level") if form.get("report_access_level") in ACCESS_LEVELS
        else ACCESS_LEVELS[0],
        "cycle_type": form.get("cycle_type") if form.get("cycle_type") in CYCLE_TYPES else None,
        # kept only in approver mode: no other mode has an appointed person
        # None = the page sent no box (nothing changes); "" = nobody
        "late_approver": None if form.get("late_approver") is None else form.get("late_approver").strip().lower(),
        "peer_approver": ((form.get("peer_approver") or "").strip().lower() or None)
        if form.get("reviewer_mode") == "approver" else None,
        # None = the page sent no schedule box: the stored days are left alone
        "reminder_raw": form.get("reminder_days"),
        "reminder_days": None if form.get("reminder_days") is None else parse_reminder_days(form.get("reminder_days")),
        "reminder_plan": None if form.get("reminder_days") is None else {k: form.get(k) == "1" for k in NEW_PLAN},
        "low_letter": form.get("low_letter") == "1",  # the same block of the form (0190, 0203)
        "closes_raw": closes_raw,
        "closes_at": parse_closes_at(closes_raw) if closes_raw else None,
        "rows": rows,  # never cut: too many is refused, so nothing is lost
        "action": form.get("action") or "save",
        "at": form.get("at") if form.get("at") in STEPS else None,  # the step the page showed
    }


def problems(values: dict, fields: dict | None = None) -> list[tuple]:
    """Why the draft cannot be saved: (question index or None, wizard step, message). `fields` is filled with the
    message of each refused setting by the name of its input."""
    out = []
    fields = {} if fields is None else fields

    def at(name, message):
        fields[name] = message
        out.append((None, "t" if name in ("name", "intro") else "s", message))
    rows = values["rows"]
    if not values["name"] or len(values["name"]) > MAX_NAME:
        at("name", tr("Назва обовʼязкова, до {n} символів.", n=MAX_NAME))
    if len(values.get("intro") or "") > MAX_INTRO:
        at("intro", tr("Вступний текст: до {n} символів.", n=MAX_INTRO))
    if values.get("reminder_raw") is not None and values["reminder_days"] is None:
        at("reminder_days", tr("Дні нагадувань: до {count} цілих чисел від 0 до {days} через кому.",
                               count=MAX_REMINDERS, days=MAX_REMINDER_DAYS))
    if len(rows) > MAX_QUESTIONS:
        out.append((None, "f", tr("Не більше {n} питань.", n=MAX_QUESTIONS)))
    for i, r in enumerate(rows):
        if not r["text"]:
            out.append((i, "f", tr(ORPHAN_TEXT if any(key in r for key in EXTRA_TEXTS) else EMPTY_QUESTION)))
        if len(r["text"]) > MAX_TEXT:
            out.append((i, "f", tr("Питання: до {n} символів.", n=MAX_TEXT)))
        if len(r.get("competency") or "") > EXTRA_TEXTS["competency"]:
            out.append((i, "f", tr("Компетенція: до {n} символів.", n=EXTRA_TEXTS["competency"])))
        if any(len(r.get(key) or "") > limit for key, limit in EXTRA_TEXTS.items() if key != "competency"):
            out.append((i, "f", tr("Коротка назва: до {title} символів; примітка й формулювання: до {text}.",
                                  title=EXTRA_TEXTS["title"], text=MAX_TEXT)))
        if not values.get("free_text") and question_type(r) != "score":
            out.append((i, "f", tr(OPEN_NEEDS_TEXT if question_type(r) == "open" else COMMENT_NEEDS_TEXT)))
        if not r["roles"]:
            out.append((i, "f", tr("Для кожного питання позначте хоча б одну роль, яка на нього відповідає.")))
    # PRT-4: a role with no question switches that form type off (0195); the launch page says which
    if values["closes_raw"] and (values["closes_at"] is None or values["closes_at"] <= datetime.now(timezone.utc)):
        at("closes_at", tr("Дата закриття: вкажіть майбутній момент (час за Києвом) або залиште порожнім."))
    if values.get("ai_paraphrase") and not values.get("free_text"):
        at("ai_paraphrase", tr(AI_NEEDS_TEXT))
    return out


def suggested(conn, rows: list[dict], role: str, competencies) -> tuple[list[dict], int]:
    """The editor's rows plus the AI's drafts (plain scored questions for every role), and the first new row."""
    if len(rows) >= MAX_QUESTIONS:
        raise ai_questions.Refused(tr(ai_questions.NO_ROOM))
    have = {r["text"].casefold() for r in rows}
    new = [{**new_question("score"), "text": p["text"], **({"competency": p["competency"]} if p["competency"] else {})}
           for p in ai_questions.suggest(conn, role, competencies, MAX_TEXT) if p["text"].casefold() not in have]
    if not new:
        raise ai_questions.Refused(tr(ai_questions.NOTHING_NEW))
    return (rows + new)[:MAX_QUESTIONS], len(rows)


def validate(values: dict) -> str | None:
    found = problems(values)
    return found[0][2] if found else None


def duplicates(rows) -> dict[int, int]:
    """Row index -> the number (from 1) of an earlier row with the same text. A warning only."""
    seen, out = {}, {}
    for i, r in enumerate(rows):
        key = " ".join(r["text"].split()).casefold()
        if key and key in seen:
            out[i] = seen[key]
        elif key:
            seen[key] = i + 1
    return out


def questions_context(cycle, rows, found=(), confirm=None, focus=None) -> dict:
    """What step «Форми» needs beside the rows: errors and warnings per row, and the free text prompt."""
    row_errors = {}
    for i, _, message in found:
        if i is not None:
            row_errors.setdefault(i, []).append(message)
    return {"row_errors": row_errors, "dups": duplicates(rows), "confirm": confirm, "focus": focus,
            "question_types": {code: tr(label) for code, label in QUESTION_TYPES.items()}, "question_type": question_type, "max_questions": MAX_QUESTIONS,
            "dropped": comment_summaries.dropped(cycle, rows),
            "needs_text": not cycle["free_text"] and any(question_type(r) != "score" for r in rows)}


def notice(conn, cycle_id) -> dict:
    """What the comment rules (0333) add to a form's preview: the same two facts a real form reads."""
    if conn is None:
        return {}
    found = conn.execute("SELECT rule_on(%s, 'comments_summary') AS comments_rule, "
                         "(SELECT n.kept_until FROM comment_notice(%s) n) AS originals_until", (cycle_id, cycle_id)).fetchone()
    return dict(found) if found else {}


def register(app, repo, cycles, get_conn, signed_in_email, test_mode=None, dev_launch=False):
    """Mounts the routes. `repo` = the web repo (grant copy, W4); `cycles` = veilback.web.repo_cycles.
    P3: the AI paraphrase switch works only in test mode until the CEO confirms the key. `test_mode=None` reads
    what pulse.register stored in app.state (the same flag); web.py passes it explicitly."""
    def ai_allowed(conn=None) -> bool:
        # a real installation: only for the summaries of a confirmed rule (0333); the launch checks the confirmation
        if mode == REAL and conn is not None and repo_rules.switch_on(conn, "comments_summary"):
            return True
        if bool(test_mode) or bool(getattr(app.state, "pulse_demo", False)):  # both = settings.test_mode
            return True
        return bool(dev_launch) and (ai_themes.fake_selected(os.environ)
                                     or ai_themes.openrouter_selected(os.environ))

    mode = mode_for(test_mode, dev_launch)

    once = Once()

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """C1: every route here needs the surveys_admin scope (re-read from the synced copy each request)."""
        scopes = repo.get_scopes(conn, email)
        if SCOPE not in scopes:
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.reader = email
        if getattr(request.state, "scopes", None) is None:  # the frame of a cycle reads them
            request.state.scopes = frozenset(scopes)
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
        return tr("Оберіть із довідника людину, яка затверджуватиме колег.")

    def late_approver_refusal(conn, values) -> str | None:
        chosen = values["late_approver"]
        if not chosen or chosen in {o["work_email"].lower() for o in cycles.directory_options(conn)}:
            return None
        return tr("Додатковий погоджувач має бути людиною з довідника.")

    def approved_peers_warning(conn, cycle) -> bool:
        """A draft switched to `approver` keeps the peers approved before; the page says so."""
        return (cycle["status"] == "draft" and cycle["reviewer_mode"] == "approver"
                and cycles.has_approved_peers(conn, cycle["id"]))

    def external_guests(conn, cycle_id):
        """Outside reviewers of the cycle; None = the guest screen is not registered (real mode)."""
        fetch = getattr(cycles, "list_external", None) if getattr(app.state, "guests_on", False) else None
        return fetch(conn, cycle_id) if fetch else None

    def pmsg_of(code):
        found = PMSG.get(code)
        return (found[0], tr(found[1], max_peers=MAX_PEERS)) if found else None

    def page(request, name, status_code=200, **ctx):
        return templates.TemplateResponse(request, f"cycle_setup/{name}", {"csrf": csrf_token(request), "dev_launch": dev_launch,
                                          "test_keys_on": testkeys.enabled_on(app), "no_anonymity": tr(testkeys.NO_ANONYMITY),
                                          "cycle_types": {k: tr(v) for k, v in CYCLE_TYPES.items()},
                                          "ai_questions": ai_questions.enabled(),
                                          "roles": {k: tr(v) for k, v in ROLES.items()}, **ctx},
                                          status_code=status_code)

    def step_context(request, conn, cycle, step=None, flow_state=None):
        """The wizard's tabs and step «Учасники». A forced step gets its own tab group, so the step the browser kept for
        this page does not override it."""
        data = getattr(cycles, "people_repo", repo_people)
        return {"real_mode": mode == REAL, "step": step, "tabs": f"bw-{secrets.token_hex(3)}" if step else "bw",
                "flow": people_step.context(data, conn, cycle, request.query_params, flow_state)}

    def frame_context(request, conn, cycle, step):
        """The frame above the page, with the tab of the pane shown."""
        shown = step if step in ("f", "p", "s") else "s" if step == "t" or cycle["status"] == "draft" else "p"
        tab = {"f": "questions", "p": "people", "s": "rules"}[shown]
        page_has = cycle_frame.has_access_page(request.app)
        return {"frame": cycle_frame.build(request, conn, cycle, tab), "access_page": page_has,
                "access_state": cycle_frame.access_state(conn, cycle["id"]) if page_has and conn is not None else None}

    def setup_page(request, conn, cycle, status_code=200, step=None, flow_state=None):
        """The wizard with the stored values of the cycle. Step «Учасники» (screens/people) renders through it."""
        cycle_id = cycle["id"]
        people = cycles.list_people(conn, cycle_id)
        asked = request.query_params.get("step")
        step = step or (asked if asked in STEPS else "p" if request.query_params.get("p") else None)
        rows = cycles.list_questions(conn, cycle_id)
        removed = repo_report.removed_reports(conn, cycle["id"]) if cycle["status"] in ("closed", "released") else []
        flow = step_context(request, conn, cycle, step, flow_state)
        closes = cycle.get("closes_at")
        return page(request, "edit.html", status_code, **frame_context(request, conn, cycle, flow["step"]), cycle=cycle, rows=rows,
                    deadline_past=closes is not None and closes <= datetime.now(timezone.utc), added=request.query_params.get("added"), removed=removed,
                    acted_note=repo_act_as.note(conn, cycle_id),
                    **questions_context(cycle, rows),
                    editable=cycle["status"] == "draft", error=None, saved=request.query_params.get("saved"),
                    ai_allowed=ai_allowed(conn),
                    summaries_switch=conn is not None and repo_rules.switch_on(conn, "comments_summary"),
                    small_groups_on=conn is not None and repo_rules.switch_on(conn, "small_groups"),
                    compare_switch=conn is not None and repo_rules.switch_on(conn, "comments_summary")
                    and repo_rules.switch_on(conn, "comments_compare"), kept_peers=approved_peers_warning(conn, cycle),
                    closes_value=closes_input(cycle["closes_at"]), people=people,
                    reminder_value=reminder_days_text(cycle.get("reminder_days")),
                    approvers=cycles.directory_options(conn) if cycle["status"] == "draft" else [],
                    guests=cycles.guest_options(conn, cycle_id) if people and cycle["status"] == "draft" else [],
                    external=external_guests(conn, cycle_id),
                    pmsg=pmsg_of((flow_state or {}).get("params", request.query_params).get("p")), closed=request.query_params.get("closed"),
                    closenotice=request.query_params.get("closenotice"),
                    lists_wait=cycle["status"] == "launched" and conn is not None and repo_nominate.unapproved_lists(conn, cycle_id),
                    **flow)

    app.state.setup_page = setup_page

    def list_view(request, conn, status_code=200, error=None):
        """The list, or with `?view=archive` the archived cycles; `?type=` keeps one cycle type."""
        archive = request.query_params.get("view") == "archive"
        kind = request.query_params.get("type")
        kind = kind if kind in CYCLE_TYPES else None
        email = cycle_access.reader(request)
        rows = cycle_access.only(conn, email, repo.get_scopes(conn, email), cycles.list_cycles(conn))
        return page(request, "list.html", status_code, orphans=cycle_access.without_administrator(conn), error=error, archive=archive, type_filter=kind,
                    finished=FINISHED, archived_count=sum(1 for c in rows if c.get("archived_at")),
                    cycles=[c for c in rows if bool(c.get("archived_at")) == archive
                            and (kind is None or c.get("cycle_type") == kind)],
                    where={c["id"]: cycle_frame.row(request, conn, c) for c in rows
                           if bool(c.get("archived_at")) == archive and (kind is None or c.get("cycle_type") == kind)})

    @app.get("/app/admin/cycles")
    def list_page(request: Request, conn=Depends(admin)):
        return list_view(request, conn)

    @app.post("/app/admin/cycles")
    async def create(request: Request, conn=Depends(admin)):
        name = ((await request.form()).get("name") or "").strip()
        if not name or len(name) > MAX_NAME:
            return await run_in_threadpool(list_view, request, conn, 400,
                                           tr("Назва обовʼязкова, до {n} символів.", n=MAX_NAME))
        cycle_id = await run_in_threadpool(once, (request.session.get("email"), "cycle", name),
                                           partial(cycles.create_draft, conn, name, cycle_access.reader(request)))
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}", status_code=303)

    @app.get("/app/admin/cycles/{cycle_id}")
    def edit_page(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return setup_page(request, conn, cycle_360(conn, cycle_id))

    @app.post("/app/admin/cycles/{cycle_id}/archive")
    async def archive(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        on = (await request.form()).get("action") != "restore"
        if cycle["status"] == "closed":
            if await run_in_threadpool(repo_report.states_unsaid, conn, cycle_access.reader(request), cycle_id):  # no number
                raise HTTPException(status_code=409, detail=tr("Архівувати ще не можна: спершу відкрийте всі звіти й завершіть публікацію."))
            waiting = await run_in_threadpool(cycles.reports_to_open, conn, cycle_id)
            raise HTTPException(status_code=409, detail=tr(
                "Архівувати ще не можна: спершу відкрийте всі звіти й завершіть публікацію (ще не відкрито: {n}).", n=waiting))
        if cycle["status"] not in FINISHED:
            raise HTTPException(status_code=409, detail="the cycle is not published or cancelled")
        await run_in_threadpool(cycles.set_archived, conn, cycle_id, request.session["email"], on)  # twice = no change
        return RedirectResponse("/app/admin/cycles" + ("" if on else "?view=archive&restored=1"), status_code=303)

    @app.get("/app/admin/cycles/{cycle_id}/preview")
    def preview(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """The form as a reviewer of `?role=` sees it, read-only: no key, no ballot, nothing to submit."""
        cycle = cycle_360(conn, cycle_id)
        role = request.query_params.get("role")
        role = role if role in ROLES or role == "manager2" else "self"
        level = cycle.get("report_access_level") or "share"
        asked = cycles.get_questions(conn, cycle_id, role)
        questions, summaries = comment_summaries.form_questions({**cycle, **notice(conn, cycle["id"])}, role, asked)
        shown = {q["question_id"] for q in questions if cycle["free_text"] or q.get("scored") is not False}
        left_out = [q.get("title") or q["text"] for q in asked if q["question_id"] not in shown]
        named = cycle["status"] == "draft" or cycle.get("owner_rules")  # the readers sentence, not the old settings
        if cycle["status"] == "draft" and not repo_access.anybody_chosen(conn, cycle_id):
            r4 = answer_form.r4_undecided()
        elif named:
            r4 = answer_form.r4_readers()
        else:
            r4 = answer_form.r4_texts(cycle["manager_report_view"], cycle["hr_sees_comments"], level)
        return templates.TemplateResponse(request, "answer_form/preview.html", {
            "csrf": csrf_token(request), "cycle": cycle, "role": role, "title": answer_form.ROLE_TITLES[role],
            "role_titles": answer_form.ROLE_TITLES, "closes": answer_form.closes_label(cycle["closes_at"]),
            "level_text": answer_form.level_text(level, cycle.get("share_announced", True),
                                                 share_links_on(request), bool(named)), "k_min": answer_form.K_MIN,
            "r4": r4,
            "review": {"free_text": cycle["free_text"], "summaries_for_hr": cycle.get("summaries_for_hr"),
                       "report_access_level": level, "hr_full_report": report_files.hr_full_comments(conn, cycle_id),
                       "files_within_rights": report_files.files_on(conn, cycle_id),
                       "small_groups": is_on(conn, cycle_id, "small_groups"),
                       "role": role, **notice(conn, cycle["id"])},
            "score_rules": answer_form.scoring_rules(conn, cycle_id, cycle["status"] == "draft" or cycle.get("owner_rules")),
            "summaries": summaries,
            "must_choose": role == "self" and (cycle["status"] == "draft" or not cycle.get("self_cannot_rate", True)), "scale": [tr(x) for x in answer_form.SCALE],
            "questions": questions, "left_out": left_out})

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
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?p={ {'ok': 'ok', 'peer_conflict': 'peer', 'self_manager': 'selfmgr'}.get(result, 'bad') }", status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}/guest")
    async def add_guest(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        """Draft only: a directory person outside the generated set becomes an approved peer reviewer of one person; with
        `role=report` any directory person becomes a direct report of theirs."""
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        who = ((form.get("reviewee") or "").strip().lower(), (form.get("reviewer") or "").strip().lower())
        if form.get("role") == "report":
            result = await run_in_threadpool(cycles.add_direct_report, conn, cycle_id, *who, request.session["email"])
        else:
            result = await run_in_threadpool(cycles.add_extra_reviewer, conn, cycle_id, *who, request.session["email"],
                                             MAX_PEERS)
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
        if cycle.get("cancelling"):
            raise HTTPException(status_code=409, detail="the cycle is being cancelled")
        queued = await run_in_threadpool(cycles.request_close_notice, conn, cycle_id, request.session["email"])
        return RedirectResponse(f"/app/admin/cycles/{cycle_id}?closenotice={'queued' if queued else 'already'}",
                                status_code=303)

    @app.post("/app/admin/cycles/{cycle_id}")
    async def save(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":  # C1/C2: nothing changes once launched
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        values = parse_form(form)
        values["ai_paraphrase"] = values["ai_paraphrase"] and await run_in_threadpool(ai_allowed, conn)  # the server decides
        action = values["action"]
        verb, _, arg = action.partition(":")
        index = int(arg) if arg.isdigit() else -1
        rows, found, error, confirm, focus = values["rows"], [], None, None, None
        step = "f"
        ai, field_errors = {}, {}
        if action != "suggest":
            pass
        elif not ai_questions.enabled():
            raise HTTPException(status_code=403, detail="not allowed")
        if action == "save" or (verb == "next" and arg in STEPS) or (verb == "go" and arg in ("paste", "from", "preview")):
            found = problems(values, field_errors)
            if refusal := comment_summaries.originals_problem(values["originals_until"], values["free_text"],
                                                              values["ai_paraphrase"], values["closes_at"]):
                found.append((None, "s", tr(refusal)))
            if refusal := await run_in_threadpool(approver_refusal, conn, values):
                found.append((None, "s", refusal))
                field_errors["peer_approver"] = refusal
            if refusal := await run_in_threadpool(late_approver_refusal, conn, values):
                found.append((None, "s", refusal))
                field_errors["late_approver"] = refusal
            if not found:
                ok = await run_in_threadpool(
                    cycles.save_draft, conn, cycle_id, values["name"], values["manager_report_view"],
                    values["hr_sees_comments"], values["closes_at"], [(r["text"], r["has_comment"]) for r in rows],
                    values["ai_paraphrase"], values["free_text"], values["reviewer_mode"], values["report_access_level"], values["cycle_type"],
                    values["peer_approver"], [r["roles"] for r in rows],
                    **({"extras": rows} if any("scored" in r or r.get("required") or EXTRA_TEXTS.keys() & r.keys() for r in rows) else {}),
                    **({"intro": values["intro"]} if values["intro"] is not None else {}),
                    **({"reminder_days": values["reminder_days"], "reminder_plan": {**values["reminder_plan"], "low_letter": values["low_letter"]}}
                       if values["reminder_days"] is not None else {}))
                if not ok:
                    raise HTTPException(status_code=409, detail="the cycle is not a draft")
                await run_in_threadpool(comment_summaries.save_draft, conn, cycle_id, values["summaries_for_hr"],
                                        values["originals_until"])
                if getattr(request.app.state, "assistant", False):  # no box on the page without the setting: the stored value stays
                    await run_in_threadpool(cycles.set_assistant, conn, cycle_id, values["assistant_access"])
                if values["late_approver"] is not None:
                    await run_in_threadpool(cycles.set_late_approver, conn, cycle_id, values["late_approver"] or None)
                here = f"/app/admin/cycles/{cycle_id}"
                if verb == "go":
                    target = {"paste": "questions", "from": "questions/from", "preview": "preview"}[arg]
                    return RedirectResponse(f"{here}/{target}", status_code=303)
                after = arg if verb == "next" else values["at"]
                return RedirectResponse(f"{here}?saved=1" + (f"&step={after}" if after else ""), status_code=303)
            step = min((s for _, s, _ in found), key=STEPS.index)  # open on the step that has the error
            general = [message for i, _, message in found if i is None]
            if any(i is not None for i, _, _ in found):
                general.append(tr("Виправте питання, позначені на вкладці «Питання»."))
            error = " ".join(general)
        elif verb == "remove" and 0 <= index < len(rows) and (rows[index]["text"] or EXTRA_TEXTS.keys() & rows[index].keys()):
            confirm = index  # a question with text is removed by the second press only
        elif action == "suggest":  # proposals join the editor unsaved: only an explicit save stores them
            ai = {"ai_role": (form.get("ai_role") or "")[:100], "ai_comps": [c[:100] for c in form.getlist("ai_comp")][:5]}
            try:
                rows, focus = await run_in_threadpool(suggested, conn, rows, ai["ai_role"], ai["ai_comps"])
            except ai_questions.Refused as refused:
                ai["ai_note"] = str(refused)
        elif action == "free_text_on":
            values["free_text"] = True
        else:
            rows = apply_action(rows, f"remove:{arg}" if verb == "confirm_remove" else action)
            if len(rows) > len(values["rows"]):
                focus = len(rows) - 1
            elif verb in ("up", "down") and rows != values["rows"]:
                focus = index - 1 if verb == "up" else index + 1
        shown = {**cycle, "originals_until": values["originals_until"], "name": values["name"], "manager_report_view": values["manager_report_view"],
                 "assistant_access": values["assistant_access"], "summaries_for_hr": values["summaries_for_hr"],
                 "hr_sees_comments": values["hr_sees_comments"], "ai_paraphrase": values["ai_paraphrase"],
                 "free_text": values["free_text"], "reviewer_mode": values["reviewer_mode"],
                 "report_access_level": values["report_access_level"], "cycle_type": values["cycle_type"],
                 "peer_approver": values["peer_approver"], **(values["reminder_plan"] or {}),
                 **({} if values["reminder_raw"] is None else {"low_letter": values["low_letter"]}),
                 "intro": cycle.get("intro") if values["intro"] is None else values["intro"],
                 **({} if values["late_approver"] is None else {"late_approver": values["late_approver"]})}
        return page(request, "edit.html", 400 if error else 200, cycle=shown, rows=rows, editable=True,
                    **await run_in_threadpool(frame_context, request, conn, shown, step),
                    error=error, field_errors=field_errors, saved=None, unsaved=True, closes_value=values["closes_raw"],
                    reminder_value=reminder_days_text(cycle.get("reminder_days")) if values["reminder_raw"] is None
                    else values["reminder_raw"],
                    added=None, **ai, **questions_context(shown, rows, found, confirm, focus),
                    kept_peers=await run_in_threadpool(approved_peers_warning, conn, shown),
                    people=(people := await run_in_threadpool(cycles.list_people, conn, cycle_id)),
                    **await run_in_threadpool(step_context, request, conn, shown, step),
                    approvers=await run_in_threadpool(cycles.directory_options, conn),
                    guests=await run_in_threadpool(cycles.guest_options, conn, cycle_id) if people else [], pmsg=None,
                    external=await run_in_threadpool(external_guests, conn, cycle_id))
