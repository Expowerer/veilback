"""HR checks a finished report before anybody else gets it (migration 0120): the list on «Результати циклу» with its bulk
mark, and the panel on one report's page (general description, mark, take the mark back). `surveys_hr` only; never about
the report on oneself. A report with a low topic is marked only from its own page."""
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.core import report_check as rc
from veilback.core.cycle_kind import step_refusal
from veilback.core.notify import KYIV, today_kyiv
from veilback.core.one_to_one import clean_link
from veilback.core.run_mode import mode_for
from veilback.i18n import tr
from veilback.web import (repo_calibrate, repo_one_to_one, repo_report, repo_report_check, repo_report_followup,
                          repo_report_tips, report_address)
from veilback.web.screens import report_tips
from veilback.web.screens.one_to_one import with_term
from veilback.web.screens.report import HR_SCOPE, build_view

STATES = {rc.BUILT: ("warn", "Чекає перевірки"), rc.CHECKED: ("brand", "Перевірено"),
          rc.OPENED: ("ok", "Відкрито працівнику"), rc.ACKNOWLEDGED: ("ok", "Ознайомлено")}
# the rules of 0190: the words of the statuses, and «checked» is a green tick (it opens nothing)
OWNER_STATES = {rc.BUILT: ("warn", "На перевірці"), rc.CHECKED: ("ok", "✓ Перевірено"),
                rc.OPENED: ("ok", "Відкрито"), rc.ACKNOWLEDGED: ("ok", "Ознайомлено")}


def hr_cycle(repo, conn, email, cycle_id, mode):
    """The cycle an HR write goes to: the right, a real / test cycle in its mode, closed and with the check step."""
    if HR_SCOPE not in repo.get_scopes(conn, email):
        raise HTTPException(status_code=403, detail="not allowed")
    cycle = repo_calibrate.get_cycle(conn, cycle_id)
    if cycle is None:
        raise HTTPException(status_code=404)
    if refusal := step_refusal(cycle, mode):
        raise HTTPException(status_code=409, detail=tr(refusal))
    if cycle["status"] != "closed" or not cycle["report_check"]:
        raise HTTPException(status_code=409, detail="the cycle has no report waiting for a check")
    return cycle


def _figures(form, payload):
    return build_view(payload, [(q["question_id"], q["text"]) for q in form], False, None, {q["question_id"]: q for q in form})


def figures_of(conn, report):
    """The figures of one opened report row, without comments."""
    return _figures(repo_report.get_questions(conn, report["cycle_id"]), report["payload"])


def low_reports(conn, cycle_id, reports) -> dict:
    """reviewee -> the titles of its low topics. `reports` = opened rows with `payload`."""
    form = repo_report.get_questions(conn, cycle_id)
    return {r["reviewee"]: rc.low_topics(_figures(form, r["payload"])) for r in reports}


def _changed(row):
    """The day the manager changed the recommendations HR had checked, or None."""
    return row["manager_at"].astimezone(KYIV) if row and row["after_hr"] else None


def waits_for(meeting, opened: bool) -> str | None:
    """Whose step is next: the manager's link, HR opening the report, the person's confirmation. None = all done, or
    'nobody': no recipient of the report holds the meeting."""
    if not meeting["link_at"]:
        return "manager" if meeting["managers"] else "nobody"
    return None if meeting["confirmed_at"] else "person" if opened else "opening"


def cycle_list(conn, cycle, reports, email, is_hr: bool, now) -> dict:
    """What `_report_check.html` shows. Without the HR right: names and states only, nothing made from an answer."""
    rows = repo_report_check.list_states(conn, cycle["id"], email)
    owner = repo_report.has_owner_rules(conn, cycle["id"])
    # with the rules of 0190 the list is names and states only: nothing made from an answer or written about a person
    marks = is_hr and not owner
    # SHR-7: with the new rules only the HR list of the cycle sees which reports have a low topic, and only for the
    # reports whose scores it may read (never one's own, never a protected one); the list stays in the order of names
    seen = {r["reviewee"] for r in rows if r["sees_scores"]} if is_hr and owner else set()
    if is_hr and owner and repo_report.on_hr_list(conn, email, cycle["id"]):
        low = low_reports(conn, cycle["id"], [r for r in reports if r["reviewee"] in seen])
    else:
        low = low_reports(conn, cycle["id"], reports) if marks else {}
    meetings = repo_one_to_one.for_cycle(conn, cycle["id"]) if is_hr else {}
    tips = repo_report_tips.for_list(conn, cycle["id"]) if marks else {}
    written = repo_report_followup.written(conn, cycle["id"]) if is_hr and owner else {}  # REP-12: the day, never the text
    today = today_kyiv(now)
    out = []
    for r in rows:
        state = rc.state(r)
        closed = r["closed"]
        words = OWNER_STATES if owner else STATES
        # before the opening nobody has been told who receives the report: no word about a meeting yet
        meeting = None if closed or r["own"] or (owner and r["released_at"] is None) else meetings.get(r["reviewee"])
        if meeting:
            done = bool(meeting["link_at"] and meeting["confirmed_at"])
            # FUP-2: with the new rules the link goes to HR only for a report whose scores it may read
            link = meeting["link"] if (not owner or r["sees_scores"]) else None
            meeting = with_term({**meeting, "link": clean_link(link), "done": done,
                                 "waits": waits_for(meeting, r["released_at"] is not None)}, today)
        out.append({"reviewee": r["reviewee"], "link_key": r["link_key"], "name": r["name"], "own": r["own"], "state": state,
                    "chip": ("warn", tr("Доступ закрито")) if closed else (words[state][0], tr(words[state][1])), "closed": closed,
                    "written": None if r["own"] or r["reviewee"] not in written else written[r["reviewee"]].astimezone(KYIV),
                    "described": r["described"] and marks,
                    "waits_ack": owner and state == rc.OPENED and cycle.get("ack_enabled"),
                    "sees": owner and r["sees_scores"],
                    "tips": not r["own"] and r["reviewee"] in tips, "tips_changed": None if r["own"] else _changed(tips.get(r["reviewee"])),
                    "low": [] if r["own"] else low.get(r["reviewee"], []), "meeting": meeting,
                    "checked_by": r["checked_by"], "checked_at": r["checked_at"] and r["checked_at"].astimezone(KYIV)})
    ready = [r for r in out if r["state"] != rc.BUILT]
    own_waits = is_hr and any(r["own"] and r["state"] in (rc.BUILT, rc.CHECKED) for r in out)
    return {"rows": out, "owner": owner, "alone": own_waits and not repo_report_check.another_hr(conn, email), "total": len(out), "ready": len(ready), "hr": is_hr,
            "can_open": sum(r["state"] == rc.CHECKED for r in out),
            "left": [r["name"] for r in out if r["state"] == rc.BUILT],
            "no_meeting": sum(1 for r in out if r["meeting"] and not r["meeting"]["done"] and r["meeting"]["waits"] != "nobody")}


def register(app, repo, get_conn, signed_in_email, test_mode=False, dev_launch=False):
    mode = mode_for(test_mode, dev_launch)
    whose = report_address.reviewee(get_conn, signed_in_email)

    def bulk(conn, email, raw_cycle, chosen, everybody):
        try:
            cycle_id = uuid.UUID(str(raw_cycle))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad cycle") from None
        hr_cycle(repo, conn, email, cycle_id, mode)
        unsaid = repo_report.states_unsaid(conn, email, cycle_id)
        if unsaid and not everybody:  # before anything is looked up: the answer would tell who has a report
            raise HTTPException(status_code=403, detail="not allowed")
        if not chosen and not unsaid:
            raise HTTPException(status_code=400, detail="choose at least one report")
        found = repo_calibrate.list_state(conn, cycle_id)
        chosen = list(found) if unsaid else chosen
        reports = [{"reviewee": who, "payload": found[who]["payload"]} for who in chosen if who in found]
        if repo_report.has_owner_rules(conn, cycle_id):  # 0190: the mark says the report is technically ready
            wanted = [r["reviewee"] for r in reports]
        else:
            low = low_reports(conn, cycle_id, reports)
            tips = repo_report_tips.for_list(conn, cycle_id)  # recommendations are read one by one, also those HR added by hand
            wanted = [r["reviewee"] for r in reports if not low[r["reviewee"]] and r["reviewee"] not in tips]
        try:
            n = repo_report_check.mark(conn, cycle_id, email, wanted)
        except (repo_calibrate.NotClosed, repo_report_check.NotNow):
            raise HTTPException(status_code=409, detail="the cycle has no report waiting for a check") from None
        return cycle_id, "saved=1" if unsaid else f"marked={n}&left={len(chosen) - n}"

    def mark_only(conn, cycle_id, reviewee, email, action, written):
        """A cycle with the rules of 0190: the mark and taking it back, from the list; no page of the report, no text."""
        if action not in ("mark", "unmark") or written:
            raise HTTPException(status_code=400, detail="bad request")
        who = repo_report_check.waiting(conn, cycle_id, reviewee, email)
        if who is None:  # one's own, an opened one and one that is not there are the same answer
            raise HTTPException(status_code=404)
        step = repo_report_check.mark if action == "mark" else repo_report_check.unmark
        try:
            done = step(conn, cycle_id, email, [who] if action == "mark" else who)
        except (repo_calibrate.NotClosed, repo_report_check.NotNow):
            done = 0
        if not done:
            raise HTTPException(status_code=409, detail="the report is not waiting for a check")
        return RedirectResponse(f"/app/results?tab=rel&cycle={cycle_id}&saved=1", status_code=303)

    @app.post("/app/results/check")
    async def check_many(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        form = await request.form()
        chosen = list(dict.fromkeys(str(x) for x in form.getlist("reviewee")))
        cycle_id, done = await run_in_threadpool(bulk, conn, email, form.get("cycle"), chosen, form.get("all") == "1")
        return RedirectResponse(f"/app/results?tab=rel&cycle={cycle_id}&{done}", status_code=303)

    @app.post(report_address.ROUTE + "/check")
    def check_one(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose), action: str = Form(""), summary: str = Form(""),
                  tip_key: list[str] = Form([]), tip_text: list[str] = Form([]), tip_known: list[str] = Form([]), tip_version: str = Form(""),
                  seen: str = Form(rc.fingerprint(None)), email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """save = the description and the recommendations; mark = the same and the mark; unmark. One's own report, an open one and
        one that is not there are the same answer. A description somebody else saved since the page was opened (`seen`) is
        not replaced: the page comes back with it and with everything that was typed."""
        hr_cycle(repo, conn, email, cycle_id, mode)
        if repo_report.states_unsaid(conn, email, cycle_id):  # the same for every person and for an unknown address
            raise HTTPException(status_code=403, detail="not allowed")
        if repo_report.has_owner_rules(conn, cycle_id):
            return mark_only(conn, cycle_id, reviewee, email, action, summary or tip_key)
        report = repo_report.get_unopened(conn, cycle_id, reviewee, email, False, True)
        if report is None:
            raise HTTPException(status_code=404)
        who, view = report["reviewee"], figures_of(conn, report)
        try:
            if action == "unmark":
                repo_report_check.unmark(conn, cycle_id, email, who)
            elif action in ("save", "mark"):
                with conn.transaction():
                    repo_report_check.save_summary(conn, cycle_id, email, who, rc.clean_summary(summary), seen)
                    if report_tips.in_use(report) and not report_tips.save(
                            conn, email, "hr", report, view, tip_key, tip_text, tip_known, tip_version, action == "mark"):
                        raise repo_report_check.NotNow()
                    if action == "mark" and not repo_report_check.mark(conn, cycle_id, email, [who]):
                        raise repo_report_check.NotNow()
            else:
                raise HTTPException(status_code=400, detail="bad request")
        except report_tips.Moved:
            return report_tips.moved_page(request, report, tip_key, tip_text, report_tips.titles_of(view), summary.strip())
        except repo_report_check.Changed:
            return request.app.state.report_page(request, conn, email, cycle_id, who, typed=summary, status_code=409,
                                                 typed_tips=(dict(zip(tip_key, tip_text)), tip_version))
        except KeyError:
            raise HTTPException(status_code=400, detail="bad request") from None
        except ValueError as long:
            raise HTTPException(status_code=400, detail=str(long)) from None
        except (repo_calibrate.NotClosed, repo_report_check.NotNow):
            raise HTTPException(status_code=409, detail="the report is not waiting for a check") from None
        return RedirectResponse(f"{report_address.here(request)}?check={action}", status_code=303)
