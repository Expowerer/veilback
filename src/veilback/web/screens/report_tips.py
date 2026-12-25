"""The recommendations of a 360 report (migration 0165), in cycles where HR checks a report first. HR gets a draft from the
library for every low topic and edits it before the mark; the manager may edit after the mark, until the report is opened to
the person; every reader of the report sees the result in the place of the block «Поради для розвитку». A text goes to no
log, no audit row and not to the assistant."""
import uuid
from urllib.parse import quote

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.core import report_tips as rt
from veilback.core.notify import KYIV
from veilback.core.report_blocks import chosen
from veilback.i18n import tr
from veilback.web import repo_report, repo_report_tips, repo_tip_library
from veilback.web.screens.shell import templates

STATES = {rt.DRAFT: ("brand", "Чернетка з бібліотеки"), rt.NO_MATCH: ("warn", "Немає відповідного тексту"),
          rt.SAVED: ("ok", "Збережено"), rt.EMPTY: ("", "Без тексту")}


class Moved(Exception):
    """Somebody else saved the recommendations while this form was open: nothing was changed."""


def in_use(report) -> bool:
    """The cycle checks its reports and its report has the block; an older cycle keeps the fixed tips."""
    return (bool(report.get("report_check")) and not report.get("owner_rules")  # 0190: no recommendations
            and "tips" in chosen(report.get("report_blocks")))


def _comments(view, competency) -> list[dict]:
    """The comments of one competency, only those the page may show this reader."""
    return [{"question": q["short"], "title": b["title"], "texts": b["texts"]}
            for q in view["comments"] if competency and q["competency"] == competency for b in q["blocks"]]


def _form(conn, report, view, kept, hr: bool) -> list[dict]:
    if not hr:
        return rt.fields(view, kept["entries"])
    who = repo_report_tips.person(conn, report["cycle_id"], report["reviewee"])
    return rt.fields(view, kept["entries"], repo_tip_library.approved(conn), who["role"], who["lang"])


def panel(conn, email, report, view, is_hr: bool, typed=None):
    """What the report page shows, or None (an older cycle, or the block is off). `shown` = the texts of the report; `edit`
    = "hr" | "manager" | None with `fields`; `changed` = who changed them after HR's check and when, for HR only. `typed` = ({key: text}, version) of a form that
    was not saved: its words come back with its own version, so a text somebody else saved meanwhile is still not replaced."""
    if conn is None or not in_use(report):
        return None
    opened, checked = report["released_at"] is not None, report["checked_at"] is not None
    kept = repo_report_tips.get(conn, report["cycle_id"], report["reviewee"])
    edit = None
    if not opened and not checked:
        edit = "hr" if is_hr else None
    elif not opened and repo_report_tips.manager_of_checked(conn, email, report["cycle_id"], report["reviewee"]):
        edit = "manager"
    fields = _form(conn, report, view, kept, edit == "hr") if edit else []
    version = kept["version"]
    if edit == "hr" and typed and typed[0]:
        words, version = typed
        for f in fields:
            f["text"] = words.get(f["key"], f["text"])
    for f in fields:
        f["chip"] = (STATES[f["state"]][0], tr(STATES[f["state"]][1]))
        f["comments"] = _comments(view, f["competency"]) if edit == "hr" else []
    changed = None
    if is_hr and kept["manager_at"]:
        changed = {"name": kept["manager_name"], "at": kept["manager_at"].astimezone(KYIV)}
    return {"shown": rt.shown(kept["entries"]) if checked or opened else [], "by_manager": kept["after_hr"], "edit": edit,
            "fields": fields, "version": version, "changed": changed, "max": rt.MAX_TEXT}


def save(conn, email, who, report, view, keys, texts, known, version: str, marking=False) -> bool:
    """Store the posted fields as `who` ('hr' | 'manager'). False = no right or not this step. Nothing differs = nothing is
    written, except that HR's mark also confirms a text the manager changed before. KeyError / ValueError: a bad form."""
    kept = repo_report_tips.get(conn, report["cycle_id"], report["reviewee"])
    entries = rt.posted(_form(conn, report, view, kept, who == "hr"), kept["entries"], keys, texts, known)
    if keys and version != str(kept["version"]):
        raise Moved()
    if entries == (kept["entries"] or []) and not (marking and keys and kept["after_hr"]):
        return True
    result = repo_report_tips.save(conn, email, who, report["cycle_id"], report["reviewee"], kept["version"], entries)
    if result == "moved":
        raise Moved()
    return result == "ok"


def moved_page(request, report, keys, texts, titles, summary=None):
    """409 that gives the typed words back: they are nowhere else."""
    typed = [{"title": titles.get(k, ""), "text": t} for k, t in zip(keys, texts) if t.strip()]
    return templates.TemplateResponse(request, "report_tips_moved.html", {
        "back": f"/app/reports/{report['cycle_id']}/{quote(report['reviewee'])}", "typed": typed, "summary": summary},
        status_code=409)


def titles_of(view) -> dict:
    return {t["key"]: t["title"] for t in rt.low(view)}


def register(app, get_conn, signed_in_email, view_of):
    """`view_of(conn, report)` = the report's figures (screens/report_check.figures_of)."""
    @app.post("/app/reports/{cycle_id}/{reviewee}/recommendations")
    def edit(cycle_id: uuid.UUID, reviewee: str, request: Request, tip_key: list[str] = Form([]),
             tip_text: list[str] = Form([]), tip_known: list[str] = Form([]), tip_version: str = Form(""),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The manager, and only this field. Not theirs, not checked, already open, archived, not there: one answer."""
        report = (repo_report.get_unopened(conn, cycle_id, reviewee, email, True, False)
                  if repo_report_tips.manager_of_checked(conn, email, cycle_id, reviewee) else None)
        if report is None or not in_use(report):
            raise HTTPException(status_code=403, detail="not allowed")
        view = view_of(conn, report)
        try:
            done = save(conn, email, "manager", report, view, tip_key, tip_text, tip_known, tip_version)
        except Moved:
            return moved_page(request, report, tip_key, tip_text, titles_of(view))
        except KeyError:
            raise HTTPException(status_code=400, detail="bad request") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="the recommendation is too long") from None
        if not done:
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(f"/app/reports/{cycle_id}/{quote(report['reviewee'])}?tips=saved#tips-edit", status_code=303)
