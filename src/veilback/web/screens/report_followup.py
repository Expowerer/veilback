"""The two settings of 0295 on the pages: the recommendations of an opened report under the rules of 0190 (the direct
manager checks the library draft and saves it; only then anybody else sees it), and the note of low reports at the opening
for the weekly reminder (0296)."""
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.core import report_followup as rules
from veilback.core import report_tips as rt
from veilback.web import repo_calibrate, repo_report, repo_report_followup, repo_report_tips, repo_tip_library, report_address
from veilback.web.screens import report_tips


def _fields(conn, report, view, stored) -> list[dict]:
    who = repo_report_tips.person(conn, report["cycle_id"], report["reviewee"])
    return rt.fields(view, stored, repo_tip_library.approved(conn), who["role"], who["lang"])


def panel(conn, email, report, view):
    """What `_report_followup.html` shows, or None: the setting is off, or there is nothing for this reader."""
    if conn is None or not report.get("owner_rules") or report["released_at"] is None:
        return None
    cycle_id, reviewee = report["cycle_id"], report["reviewee"]
    if not repo_report_followup.settings(conn, cycle_id)["tips_in_report"]:
        return None
    edit = repo_report_followup.is_direct_manager(conn, email, cycle_id, reviewee)
    published = repo_report_followup.published(conn, cycle_id, reviewee)
    if not (edit or published):
        return None
    kept = repo_report_tips.get(conn, cycle_id, reviewee)
    fields = _fields(conn, report, view, kept["entries"]) if edit else []
    return {"edit": "manager" if edit else None, "published": published, "fields": fields, "version": kept["version"],
            "shown": rt.shown(kept["entries"]) if published else [], "max": rt.MAX_TEXT,
            "drafts": any(f["state"] == rt.DRAFT for f in fields)}


def release(conn, cycle_id, actor, reviewee, view_of) -> int:
    """`repo_calibrate.release`; in a cycle with the reminder it also notes, in the same transaction, the opened reports
    that show a low average."""
    if not repo_report_followup.settings(conn, cycle_id)["low_reminder"]:
        return repo_calibrate.release(conn, cycle_id, actor, reviewee)
    with conn.transaction():
        opened = repo_calibrate.release(conn, cycle_id, actor, reviewee)
        for who, row in repo_calibrate.list_state(conn, cycle_id).items():
            if row["released_at"] is not None and (reviewee is None or who == reviewee):
                if rules.has_low(view_of(conn, {"cycle_id": cycle_id, "payload": row["payload"]})):
                    repo_report_followup.note(conn, cycle_id, who)
    return opened


def register(app, get_conn, signed_in_email, view_of):
    """`view_of(conn, report)` = the report's figures (screens/report_check.figures_of)."""
    whose = report_address.reviewee(get_conn, signed_in_email)

    @app.post(report_address.ROUTE + "/followup-tips")
    def save(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose), tip_key: list[str] = Form([]),
             tip_text: list[str] = Form([]), tip_known: list[str] = Form([]), tip_version: str = Form(""),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The direct manager, after the opening. Every refusal is one answer."""
        report = repo_report.get_report(conn, cycle_id, reviewee)
        if (report is None or not report.get("owner_rules") or not request.app.state.report_opens(request, conn, email, cycle_id, reviewee)
                or not repo_report_followup.is_direct_manager(conn, email, cycle_id, report["reviewee"])
                or not repo_report_followup.settings(conn, cycle_id)["tips_in_report"]):
            raise HTTPException(status_code=403, detail="not allowed")
        view = view_of(conn, report)
        kept = repo_report_tips.get(conn, cycle_id, report["reviewee"])
        try:
            entries = rt.posted(_fields(conn, report, view, kept["entries"]), kept["entries"], tip_key, tip_text, tip_known)
        except KeyError:
            raise HTTPException(status_code=400, detail="bad request") from None
        except ValueError:
            raise HTTPException(status_code=400, detail="the recommendation is too long") from None
        filled = bool(rt.shown(entries))
        result = "moved" if tip_version != str(kept["version"]) else repo_report_followup.save(
            conn, email, cycle_id, report["reviewee"], kept["version"], entries, filled)
        if result == "moved":
            return report_tips.moved_page(request, report, tip_key, tip_text, report_tips.titles_of(view))
        if result != "ok":
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(report_address.here(request) + f"?tips={'saved' if filled else 'empty'}#tips-edit",
                                status_code=303)
