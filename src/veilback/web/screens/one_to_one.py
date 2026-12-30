"""The 1-2-1 after a review (migration 0121): the manager adds a link to the summary, the person confirms the meeting.
The database decides who may; a refusal is the same for «not yours», «not checked yet» and «no such report»."""
import os
import uuid

from fastapi import Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse

from veilback.core.notify import today_kyiv
from veilback.core.one_to_one import clean_link, parse_hosts, term
from veilback.i18n import tr
from veilback.web import repo_one_to_one, report_address


def report_panel(conn, email, report, is_hr: bool):
    """The block of a report page (`_one_to_one.html`), or None: an older cycle, or nothing for this reader to do or see.
    With the new rules (0205) there is no meeting before the report is opened or without a manager, and HR reads two
    statuses only (`statuses_only`)."""
    if not report.get("report_check") or not report.get("checked_at"):
        return None
    relation = repo_one_to_one.relation(conn, email, report["cycle_id"], report["reviewee"])
    if relation is None and not is_hr:
        return None
    meeting = repo_one_to_one.of_report(conn, report["cycle_id"], report["reviewee"])
    new = repo_one_to_one.cycle_rules(conn, report["cycle_id"])
    if new and relation is None and (not report.get("released_at")
                                     or not repo_one_to_one.has_manager(conn, report["cycle_id"], report["reviewee"])):
        return None
    statuses_only = new and relation is None
    hidden = relation == "reviewee" or statuses_only  # they learn only that it is there
    return {**meeting, "relation": relation, "statuses_only": statuses_only, "new_rules": new,
            "hr_link": repo_one_to_one.hr_reads_link(conn, report["cycle_id"]),
            "has_link": bool(meeting["link_at"]), "link": None if hidden else meeting["link"]}


ENV_LINK_HOSTS = "SURVEYS_SUMMARY_LINK_HOSTS"


def team_rows(conn, email, now) -> list[dict]:
    today = today_kyiv(now)
    return [with_term(r, today) for r in repo_one_to_one.for_manager(conn, email)]


def with_term(row, today) -> dict:
    """`due_on` of this report, and `late`: it passed and the manager's part, the link, is missing."""
    due = term(row["sent_on"], row["checked_at"])
    return {**row, "due_on": due, "late": bool(due and due < today and not row["link"])}


def register(app, get_conn, signed_in_email):
    link_hosts = parse_hosts(os.environ.get(ENV_LINK_HOSTS))  # new cycles only; empty = any https address
    whose = report_address.reviewee(get_conn, signed_in_email)

    @app.post(report_address.ROUTE + "/meeting-link")
    def add_link(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose), link: str = Form(""), back: str = Form(""),
                 email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if repo_one_to_one.relation(conn, email, cycle_id, reviewee) != "manager":
            raise HTTPException(status_code=403, detail="not allowed")
        new = repo_one_to_one.cycle_rules(conn, cycle_id)
        address = clean_link(link, https_only=new, hosts=link_hosts if new else ())
        if address is None:
            raise HTTPException(status_code=400, detail=(tr("Потрібне посилання https:// на підсумок зустрічі в дозволеній системі")
                                                         if new else "a link starts with http:// or https://"))
        if not repo_one_to_one.add_link(conn, email, cycle_id, reviewee, address):
            raise HTTPException(status_code=403, detail="not allowed")
        page = "/app/team" if back == "team" else report_address.here(request)
        return RedirectResponse(page + "?meeting=saved#one-to-one", status_code=303)

    @app.post(report_address.ROUTE + "/meeting-confirm")
    def confirm(cycle_id: uuid.UUID, request: Request, reviewee: str = Depends(whose),
                email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not repo_one_to_one.confirm(conn, email, cycle_id, reviewee):
            raise HTTPException(status_code=403, detail="not allowed")
        return RedirectResponse(report_address.here(request) + "#one-to-one", status_code=303)
