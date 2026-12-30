"""Step «Учасники» of the cycle wizard: who is REVIEWED (everyone, a manager's branch, departments, named people or a
pasted list), the table of the chosen people with what each report will show at the threshold of 3, and removing. Admin
scope; every run mode (choosing the participants of a draft touches no answer). One person or one reviewer is removed
at once, with the way back shown beside the news; removing many is asked first. Server-rendered, no script (W5): what is
chosen but not yet added travels in the form, everything posts, so no name is ever in a URL."""
import uuid

from urllib.parse import parse_qsl

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core.rule_switches import is_on
from veilback.core import cycle_stage, people as outlook
from veilback.i18n import tr
from veilback.web import repo_cycles, repo_groups, repo_people, repo_directory

SCOPE = "surveys_admin"
SEARCH_LIMIT = 50
MANAGERS = "managers"  # the id of the ready group
LIST_STATES = {"approved": ("ok", "Погоджено"), "waits": ("warn", "Чекає"), "unused": ("", "Не потрібне")}
MESSAGES = {"added": ("ok", "Додано людей на оцінювання: {n}."),
            "none": ("warn", "Нікого не додано: усі обрані вже є серед оцінюваних або нікого не обрано."),
            "removed": ("ok", "Прибрано."),
            "removed_many": ("ok", "Прибрано людей: {n}."),
            "gone": ("warn", "Такого рядка вже немає.")}


def all_groups(data, conn, directory) -> list[dict]:
    """The ready group «all managers» (never stored), then the saved ones."""
    saved = data.groups(conn) if hasattr(data, "groups") else []
    return [{"id": MANAGERS, "name": tr("Усі керівники"), "members": outlook.managers(directory)}, *saved]


def context(data, conn, cycle, params=None, state=None) -> dict:
    """Everything the step shows. `data` = repo_people; `state` = what this request chose, searched or asks to confirm."""
    state = state or {}
    params = state.get("params") or params  # an action answered on the page itself, with no address to carry them
    directory, rows = data.directory(conn), data.rows(conn, cycle["id"])
    shown = outlook.table(directory, rows, conn is not None and is_on(conn, cycle["id"], "small_groups"))
    if not any(p["manager"] for p in shown["people"]):  # no manager form in this cycle: nothing was «changed»
        for p in shown["people"]:
            p["changed"] = False
    access = data.recipient_choices(conn, cycle["id"]) if hasattr(data, "recipient_choices") else {}
    for p in shown["people"]:
        p["open_first"], p["open_second"] = access.get(p["key"], (False, False))
    approved, off = data.list_facts(conn, cycle["id"]) if hasattr(data, "list_facts") else (set(), ())
    to_fill = cycle_stage.forms_to_fill(rows, off)  # given and planned forms: never what was sent or declined
    for p in shown["people"]:
        listed = sum(1 for r in p["reviewers"] if r["role"] == "peer")
        kind = cycle_stage.list_state(cycle.get("reviewer_mode") != "admin", listed,
                                       sum(1 for r in p["reviewers"] if r["role"] == "peer" and not r["approved"]),
                                       p["key"] in approved)
        p["list_chip"] = (LIST_STATES[kind][0], tr(LIST_STATES[kind][1]))
        p["to_fill"] = to_fill.get(p["key"], 0)
    # not the approved rows only: a form held for a list still waiting is planned, the total must not drop at launch
    shown["forms"], shown["answering"] = sum(to_fill.values()), len(to_fill)
    chosen = {p["key"] for p in shown["people"]}
    selected = set(state.get("sel", ()))
    counts = {}
    for d in directory:
        counts[d["department"]] = counts.get(d["department"], 0) + 1
    needle = outlook.normal(state.get("dq", ""))
    departments = [{"value": name, "label": name or tr("Без відділу"), "n": n, "shown": needle in outlook.normal(name or tr("Без відділу"))}
                   for name, n in sorted(counts.items(), key=lambda kv: (not kv[0], outlook.name_key(kv[0])))]
    tq, tdep = outlook.normal(state.get("tq", "")), state.get("tdep")
    status, n = (params or {}).get("m"), (params or {}).get("n", "")
    msg = MESSAGES.get(status)
    groups = [{**g, **outlook.group_count(directory, g["members"], chosen | selected)}
              for g in all_groups(data, conn, directory)]
    managers, staff = outlook.by_role(directory)
    saved = [g for g in groups if g["id"] != MANAGERS]  # «all managers» has its own choice
    return {**shown, "managers_n": len(managers), "staff_n": len(staff), "saved_groups": saved, "by_hand": data.by_hand(conn, cycle["id"]) if cycle["status"] == "draft" and hasattr(data, "by_hand") else [],
            "groups": groups, "group_result": state.get("group_result"), "directory": directory, "total": len(directory), "heads": outlook.heads(directory),
            "departments": departments, "sel": [d["email"] for d in directory if d["email"] in selected],
            "everyone": bool(selected and state.get("everyone")),
            "to_add": [d for d in directory if d["email"] in selected - chosen], "already": len(selected & chosen),
            "types": state.get("types", list(repo_cycles.AUTO_TYPES)),
            "rows_shown": [p for p in shown["people"] if tq in outlook.normal(p["name"])
                           and (tdep is None or p["department"] == tdep)],
            "table_departments": sorted({p["department"] for p in shown["people"]}, key=lambda d: (not d, outlook.name_key(d))),
            "tq": state.get("tq", ""), "tdep": tdep, "open": state.get("open", ""), "dq": state.get("dq", ""),
            "ticked_departments": state.get("departments", []), "q": state.get("q", ""), "found": state.get("found"),
            "chosen": chosen, "unknown": state.get("unknown", []), "deactivated": state.get("deactivated", []), "ambiguous": state.get("ambiguous", []),
            "list_text": state.get("list_text", ""), "editing": state.get("editing"), "confirm": state.get("confirm"), "at": state.get("at"), "removed": state.get("removed"),
            "note": state.get("note") or ((msg[0], tr(msg[1], n=n if n.isdigit() else "0")) if msg else None)}


def register(app, repo, get_conn, signed_in_email, cycles=repo_cycles):
    data = getattr(cycles, "people_repo", repo_people)

    def admin(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if SCOPE not in repo.get_scopes(conn, email):
            raise HTTPException(status_code=403, detail="not allowed")
        return conn

    def cycle_360(conn, cycle_id):
        cycle = cycles.get_cycle(conn, cycle_id)
        if cycle is None or cycle["kind"] != "360":
            raise HTTPException(status_code=404)
        return cycle

    @app.get("/app/admin/cycles/{cycle_id}/people")
    def show(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        return request.app.state.setup_page(request, conn, cycle_360(conn, cycle_id), step="p")

    @app.post("/app/admin/cycles/{cycle_id}/people")
    async def change(cycle_id: uuid.UUID, request: Request, conn=Depends(admin)):
        cycle = await run_in_threadpool(cycle_360, conn, cycle_id)
        if cycle["status"] != "draft":
            raise HTTPException(status_code=409, detail="the cycle is not a draft")
        form = await request.form()
        actor = request.session["email"]  # `admin` ran signed_in_email, so the session holds it
        return await run_in_threadpool(act, request, conn, cycle, form, actor)

    def act(request, conn, cycle, form, actor):
        cycle_id, base = cycle["id"], f"/app/admin/cycles/{cycle['id']}"
        directory = data.directory(conn)
        known = [d["email"] for d in directory]
        sel = dict.fromkeys(e for e in (form.get("sel") or "").split() if e in set(known))
        rows = data.rows(conn, cycle_id)
        reviewed = {r["reviewee"].lower(): r["reviewee_name"] for r in rows if r["role"] == "self"}
        dep = form.get("tdep")
        state = {"sel": sel, "types": [t for t in repo_cycles.AUTO_TYPES if t in form.getlist("types") or "types_form" not in form],
                 "everyone": form.get("everyone") == "1", "tq": (form.get("tq") or "").strip()[:100],
                 "tdep": None if dep in (None, "*") else dep}

        def page():
            return request.app.state.setup_page(request, conn, cycle, step="p", flow_state=state)

        def forget(removed):  # a person HR has just removed is not offered again as "to be added"
            for email in removed:
                sel.pop(email, None)

        def back(query):
            # only an action that does not add them keeps the choice: after «add» it is used up
            if form.get("action") == "commit" or not any(e not in reviewed for e in sel):
                return RedirectResponse(f"{base}/people?{query}", status_code=303)
            state["params"] = dict(parse_qsl(query))  # a redirect would lose the people chosen and not yet added
            return page()

        def to_setup(code):
            if any(e not in reviewed for e in sel):
                return back(f"p={code}")
            return RedirectResponse(f"{base}?p={code}", status_code=303)

        def done(result):
            if result == "not_draft":
                raise HTTPException(status_code=409, detail="the cycle is not a draft")
            return result

        def ask(**confirm):
            state["confirm"] = confirm
            return page()

        def lower(name):
            return (form.get(name) or "").strip().lower()

        action = form.get("action") or ("remove_person" if "one" in form else "")
        confirmed = form.get("confirm") == "1"

        if "unpick" in form:
            sel.pop(lower("unpick"), None)
            return page()
        if "edit" in form:
            state["editing"] = lower("edit")
            return page()
        if "save_manager" in form:
            result = done(cycles.set_manager(conn, cycle_id, lower("save_manager"), lower("manager"), actor))
            code = {'ok': 'ok', 'peer_conflict': 'peer', 'self_manager': 'selfmgr'}.get(result, 'bad')
            return to_setup(code)
        if "save_second" in form:
            key = lower("save_second")
            result = done(cycles.set_second_manager(conn, cycle_id, key, lower("second"), actor))
            ticked = "1" in (form.get("open_first"), form.get("open_second"))
            decided = bool(getattr(data, "recipient_choices", None)) and key in data.recipient_choices(conn, cycle_id)
            if result == "ok" and (ticked or decided):  # the ticks on the same form are about the person just chosen
                done(cycles.set_recipients(conn, cycle_id, key, form.get("open_first") == "1",
                                           bool(lower("second")) and form.get("open_second") == "1", actor))
            code = {"ok": "ok", "second_conflict": "second", "no_manager": "nofirst",
                    "self_manager": "selfmgr"}.get(result, "bad")
            return to_setup(code)
        def removed(result, **back_way):  # the news with the way back, on the page itself: no name goes into an address
            if result != "ok":
                return back("m=gone")
            state.update(at="table", removed=back_way)
            return page()

        def drop(role, reviewee, reviewer):  # one reviewer of one person
            names = {d["email"]: d["name"] for d in directory}
            result = done(data.remove_reviewer(conn, cycle_id, reviewee, reviewer, role, actor))
            return removed(result, role=role, reviewee=reviewee, reviewer=reviewer,
                           reviewee_name=names.get(reviewee, reviewee), reviewer_name=names.get(reviewer, reviewer))

        if "drop" in form:
            role, reviewee, reviewer = ((form.get("drop") or "").split() + ["", "", ""])[:3]
            return drop(role, reviewee.lower(), reviewer.lower())

        if action == "table":
            return page()
        if action == "clear":
            sel.clear()
            return page()
        if action == "remove_reviewer":
            return drop(form.get("role") or "", lower("reviewee"), lower("reviewer"))
        if action == "remove_person":
            reviewee = lower("one") or lower("reviewee")
            about = [r for r in rows if r["reviewee"].lower() == reviewee]
            result = done(data.remove_person(conn, cycle_id, reviewee, actor))
            forget([reviewee])
            return removed(result, reviewee=reviewee, reviewee_name=reviewed.get(reviewee, reviewee),
                           types=[t for t in repo_cycles.AUTO_TYPES if any(r["role"] == t for r in about)],
                           peers=sum(1 for r in about if r["role"] == "peer"))
        if action == "restore":  # the way back after «remove_person»: the forms the directory gives, nothing else
            email = lower("reviewee")
            types = tuple(t for t in repo_cycles.AUTO_TYPES if t in form.getlist("restore_type"))
            if email not in set(known) or not types:
                raise HTTPException(status_code=400, detail="bad action")
            if email in reviewed:
                return back("m=none")
            added = cycles.generate_participants(conn, cycle_id, actor, [email], types,
                                                 real=request.app.state.run_mode == "real")
            done("not_draft" if added is None else "ok")
            return back(f"m=added&n={added['self']}")
        if action in ("remove_selected", "remove_all"):
            if action == "remove_all":
                ticks = list(reviewed)
            else:
                ticks = [t.lower() for t in (form.getlist("tick") or (form.get("ticks") or "").split())]
                ticks = [t for t in dict.fromkeys(ticks) if t in reviewed]
            if not ticks:
                state.update(at="table", note=("warn", tr("Нікого не позначено.")))
                return page()
            if not confirmed:
                return ask(action=action, ticks=ticks, names=sorted(reviewed[t] for t in ticks))
            removed = done(data.remove_people(conn, cycle_id, ticks, actor))
            forget(ticks)
            return back(f"m=removed_many&n={removed}")
        if action == "commit":
            wanted = [e for e in sel if e not in reviewed]
            if not wanted:
                return back("m=none")
            if state["everyone"] and reviewed and not confirmed:
                return ask(action=action, have=len(reviewed), more=len(wanted))
            if not state["types"]:
                state["note"] = ("warn", tr("Позначте, які форми створити."))
                return page()
            added = cycles.generate_participants(conn, cycle_id, actor, wanted, tuple(state["types"]),
                                                 real=request.app.state.run_mode == "real")
            done("not_draft" if added is None else "ok")
            return back(f"m=added&n={added['self']}" if added["self"] else "m=none")

        if "group" in form:  # «Додати групу»: who and how many first; then its members of this moment are reviewees
            state["open"] = "groups"
            group = next((g for g in all_groups(data, conn, directory) if g["id"] == form.get("group")), None)
            if group is None:
                state["note"] = ("warn", tr("Такої групи вже немає."))
                return page()
            if not state["types"]:
                state["note"] = ("warn", tr("Позначте, які форми створити."))
                return page()
            count = outlook.group_count(directory, group["members"], set(reviewed))
            wanted = [e for e in count["emails"] if e not in reviewed]
            if not confirmed and wanted:
                names = {d["email"]: d["name"] for d in directory}
                state.update(open="groups")
                return ask(action="group", group=group["id"], name=group["name"], already=count["n"], gone=count["gone"],
                           names=[names[e] for e in wanted])
            with conn.transaction():
                added = cycles.generate_participants(conn, cycle_id, actor, wanted, tuple(state["types"]),
                                                 real=request.app.state.run_mode == "real")
                done("not_draft" if added is None else "ok")
                repo_groups.audit_use(conn, cycle_id, actor, group["id"], added["self"], count["n"], len(count["gone"]))
            state["group_result"] = {"name": group["name"], "added": added["self"], "already": count["n"],
                                     "gone": count["gone"]}
            return page()

        # everything else changes what is chosen but not yet added
        adding = form.get("op") != "del"
        picked = []
        if action == "everyone":
            state.update(open="everyone", everyone=adding)
            picked = known
        elif action in ("managers", "staff"):
            state["open"] = "roles"
            picked = outlook.by_role(directory)[action == "staff"]
        elif action == "block":
            state["open"] = "block"
            picked = outlook.block(directory, lower("head"), form.get("with_head") == "1")
            if not picked:
                state["note"] = ("warn", tr("Оберіть керівника команди."))
        elif action in ("departments", "dep_remove", "dep_search", "dep_all", "dep_none"):
            state.update(open="departments", dq=(form.get("dq") or "").strip()[:100],
                         departments=form.getlist("department"))
            if action == "dep_search":
                return page()
            if action == "dep_all":
                state["departments"] = [d["department"] for d in directory]
                return page()
            if action == "dep_none":
                state["departments"] = []
                return page()
            adding = action != "dep_remove"
            names = set(state.pop("departments"))
            picked = [d["email"] for d in directory if d["department"] in names]
            if not picked:
                state["note"] = ("warn", tr("Позначте хоча б один відділ."))
        elif action in ("search", "named", "list"):
            state.update(open="people", q=(form.get("q") or "").strip()[:100])
            if action == "search":
                if needle := outlook.normal(state["q"]):
                    state["found"] = [d for d in directory if needle in outlook.normal(d["name"])][:SEARCH_LIMIT]
                return page()
            if action == "named":
                picked = [e for e in (p.lower() for p in form.getlist("person")) if e in set(known)]
            else:
                text = form.get("text") or ""
                if len(text) > outlook.MAX_LIST_CHARS:
                    state["note"] = ("warn", tr("Список задовгий: додайте його частинами."))
                    return page()
                picked, unknown, state["ambiguous"] = outlook.match_list(directory, text)
                gone = {outlook.normal(v) for p in (repo_directory.left(conn) if conn is not None else [])
                        for v in (p["work_email"], p["display_name"]) if v}
                state["deactivated"] = [u for u in unknown if outlook.normal(u) in gone]
                state["unknown"] = [u for u in unknown if u not in state["deactivated"]]
                if state["unknown"] or state["ambiguous"] or state["deactivated"]:
                    state["list_text"] = text
        else:
            raise HTTPException(status_code=400, detail="bad action")
        if adding:
            sel.update(dict.fromkeys(picked))
        else:
            for email in picked:
                sel.pop(email, None)
        return page()
