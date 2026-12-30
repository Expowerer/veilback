"""A person opens their own report to one more reader (migration 0300, cycles with `owner_rules`): a person of the
approved HR list, or their direct manager when the manager receives no report of theirs. The database decides who; these
routes add one rule of the web: nothing here works while somebody views or acts as another person. The reader gets the
page of the report without any form or assistant, and without the figures made of other reports (team, earlier cycle).
With the switch `hr_full_report` (0330) the HR reader also reads the comment summaries, and with `files_within_rights`
too, at the access level with export, may save or print exactly this page while the access is live."""
import datetime
import uuid
from zoneinfo import ZoneInfo

from fastapi import Depends, Form, HTTPException, Path, Request
from fastapi.responses import RedirectResponse, Response

from veilback.core import comment_summary
from veilback.core.report_blocks import chosen
from veilback.i18n import tr
from veilback.web import comment_summaries, repo_act_as, repo_own_share, repo_report, repo_viewlog, report_address, report_files, testkeys
from veilback.web.screens import report_export
from veilback.web.screens.report import build_view, calibrated_view
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

SUGGESTED_DAYS, MOST_DAYS = 30, 90
MESSAGES = {  # ?open=<code>: a fixed text only
    "ok": "Доступ відкрито. Людина отримає лист без оцінок.", "withdrawn": "Доступ забрано.",
    "already": "Ця людина вже має доступ. Щоб змінити дату, заберіть доступ і відкрийте знову.",
    "recipient": "Цій людині не можна відкрити звіт. Виберіть людину зі списку.",
    "protected": "Ваш звіт захищений: колегам з HR його відкрити не можна. Його бачите ви та ваш безпосередній керівник.",
    "date": "Вкажіть дату від сьогодні й не далі ніж за 90 днів."}
GONE = ("Цей доступ не діє", "Доступ закінчився, його забрали або вам його не відкривали.")


def today() -> datetime.date:
    return datetime.datetime.now(ZoneInfo("Europe/Kyiv")).date()


def _borrowed(request, email) -> bool:
    """The request is made while viewing or acting as somebody."""
    return bool(repo_viewlog.actor_of(request, email)[1])


def section(conn, request, email, report) -> dict | None:
    """The block on the person's own report page; None = not for this page."""
    if conn is None or getattr(request.state, "for_export", False) or getattr(request.state, "view_via", None):
        return None
    cycle_id, reviewee = report["cycle_id"], report["reviewee"]
    can = repo_own_share.mine(conn, email, cycle_id, reviewee) and not _borrowed(request, email)
    shares = repo_own_share.history(conn, email, cycle_id, reviewee)
    if not can and not shares:
        return None
    now = today()
    rules = comment_summaries.settings(conn, cycle_id)
    full = report_files.hr_full(conn, cycle_id)
    full_comments = report_files.hr_full_comments(conn, cycle_id)
    has_comments = bool(rules and comment_summary.on(rules) and "comments" in chosen(report.get("report_blocks")))
    return {"hr_full": full, "hr_full_comments": full_comments and has_comments,
            "hr_files": full and report_files.files_on(conn, cycle_id) and report.get("report_access_level") == "full",
            "can": can, "shares": shares, "people": repo_own_share.choices(conn, email, cycle_id, reviewee) if can else [],
            "protected": repo_own_share.protected(conn, email, cycle_id),
            "hr_comments": bool(rules and comment_summary.on(rules) and rules.get("summaries_for_hr") is True
                                and "comments" in chosen(report.get("report_blocks"))),
            "first": now.isoformat(), "suggested": (now + datetime.timedelta(SUGGESTED_DAYS)).isoformat(),
            "last": (now + datetime.timedelta(MOST_DAYS)).isoformat(),
            "message": tr(MESSAGES.get(request.query_params.get("open"), "")), "today": now}


def opened_to_me(conn, request, email) -> list:
    """The reports other people opened to the reader, for the list of reports."""
    if conn is None or getattr(request.state, "own_report_only", False) or _borrowed(request, email):
        return []
    return repo_own_share.opened_to_me(conn, email)


def reader_may_file(conn, got, report) -> bool:
    """The HR reader of an opened report may save it: both switches and the access level with export."""
    cycle_id = got["cycle_id"]
    return (got["kind"] == "hr" and report.get("report_access_level") == "full"
            and report_files.hr_full(conn, cycle_id) and report_files.files_on(conn, cycle_id))


def register(app, report_repo, get_conn, signed_in_email):
    whose = report_address.reviewee(get_conn, signed_in_email)
    app.state.own_share, app.state.own_shared_list = section, opened_to_me  # what report.py shows of this

    def refused(request):
        """The same page for every number, naming nobody."""
        return templates.TemplateResponse(request, "error.html", {
            "heading": tr(GONE[0]), "text": tr(GONE[1]), "back": "/app/reports"}, status_code=403)

    @app.post(report_address.ROUTE + "/own-share")
    def open_own(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose), recipient: str = Form(""),
                 until: str = Form(""), email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if _borrowed(request, email):
            raise HTTPException(status_code=403, detail="not allowed")
        try:
            day = datetime.date.fromisoformat(until)
        except ValueError:
            day = None
        result = repo_own_share.create(conn, email, cycle_id, reviewee, recipient.strip(), day)
        if result not in MESSAGES:
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(f"{report_address.here(request)}?open={result}#own-share", status_code=303)

    @app.post(report_address.ROUTE + "/own-share/{share_id}/withdraw")
    def take_back(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                  share_id: int = Path(ge=1, le=2**63 - 1), email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """The share id alone decides; the path only says where to go back."""
        if _borrowed(request, email) or not repo_own_share.withdraw(conn, email, share_id):
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(f"{report_address.here(request)}?open=withdrawn#own-share", status_code=303)

    @app.get("/app/own-shared/{share_id}/live")
    def still_open(request: Request, share_id: int = Path(ge=1, le=2**63 - 1),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        """Asked by an open page, so that taking back clears it too. Says yes or no, writes nothing."""
        ok = not _borrowed(request, email) and repo_own_share.live(conn, email, share_id) is not None
        return Response(status_code=204 if ok else 403, headers={"Cache-Control": "no-store"})

    @app.get("/app/own-shared/{share_id}")
    def read(request: Request, share_id: int = Path(ge=1, le=2**63 - 1),
             email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        got = None if _borrowed(request, email) else repo_own_share.open_report(conn, email, share_id)
        report = report_repo.get_report(conn, got["cycle_id"], got["reviewee"]) if got else None
        if report is None:
            return refused(request)
        cycle_id = got["cycle_id"]
        repo_viewlog.record(conn, request, email, cycle_id, [report["reviewee"]], repo_viewlog.OWN_SHARE)
        form = report_repo.get_questions(conn, cycle_id)
        view = build_view(report["payload"], [(q["question_id"], q["text"]) for q in form], False,
                          report_repo.assigned_roles(conn, cycle_id, report["reviewee"]),
                          {q["question_id"]: q for q in form})
        blocks = chosen(report.get("report_blocks"))
        summaries, rules = {}, comment_summaries.settings(conn, cycle_id)
        # the manager gets no comments (they are not a recipient); HR when the cycle said so before its launch, or when
        # the switch of 0330 is on: the person opened the report themselves
        full = got["kind"] == "hr" and report_files.hr_full_comments(conn, cycle_id)
        if rules and comment_summary.on(rules) and report["free_text"] and "comments" in blocks:
            summaries = comment_summaries.for_report(conn, rules, report, form, own=full, recipient=False,
                                                     is_hr=got["kind"] == "hr")
        return templates.TemplateResponse(request, "report_page.html", {
            "csrf": csrf_token(request), "report": {k: v for k, v in report.items() if k not in ("payload", "link_key")},
            "opened": True, "comments_allowed": False, "blocks": [b for b in blocks if b not in ("comments", "trend")],
            "layout": [b for b in blocks if b != "trend"],  # the summaries stand where the comments would
            "summaries": summaries, "cal": calibrated_view(report.get("calibrated")), "view": view, "own": False,
            "no_anonymity": tr(testkeys.NO_ANONYMITY) if testkeys.is_flagged(conn, cycle_id) else None,
            "acted_note": repo_act_as.note(conn, cycle_id), "shared_until": got["until_day"],
            "self_shared": {"id": share_id, "comments": bool(summaries), "files": reader_may_file(conn, got, report)}},
            headers={"Cache-Control": "no-store"})

    def file_of_opened(request, share_id, email, conn):
        """The page of a live access, for a file; an ended or refused access gets no file (no opening is recorded)."""
        got = None if _borrowed(request, email) else repo_own_share.live(conn, email, share_id)
        report = report_repo.get_report(conn, got["cycle_id"], got["reviewee"]) if got else None
        if report is None or not reader_may_file(conn, got, report):
            raise HTTPException(status_code=403, detail="not allowed")
        request.state.for_export = True
        page = read(request, share_id, email, conn)
        if page.status_code != 200:
            raise HTTPException(status_code=403, detail="not allowed")
        return page, got["cycle_id"], report["audit_ref"]

    @app.get("/app/own-shared/{share_id}/export.csv")
    def opened_csv(request: Request, share_id: int = Path(ge=1, le=2**63 - 1),
                   email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page, cycle_id, ref = file_of_opened(request, share_id, email, conn)
        response = report_export.file_response(
            report_export.to_csv(page.context, [report_export.made_line(email)]), f"report-360-{cycle_id}.csv")
        report_export.audit(conn, request, cycle_id, email, "csv", ref)
        return response

    @app.get("/app/own-shared/{share_id}/print")
    def opened_print(request: Request, share_id: int = Path(ge=1, le=2**63 - 1),
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        page, cycle_id, ref = file_of_opened(request, share_id, email, conn)
        body = report_export.marked(report_export.printable(page.body.decode("utf-8")), report_export.made_line(email))
        report_export.audit(conn, request, cycle_id, email, "print", ref)
        return Response(body, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})
