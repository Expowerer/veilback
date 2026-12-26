"""The address of a report: `/app/reports/<cycle>/<key>`, where the key is the random `report.link_key` (0250). An address
stays in the browser's history, in a bookmark and in the logs of a proxy, so it never holds a person's e-mail or name.

The key opens nothing: every route asks the reader's rights as before, and an unknown key goes the same way as the key of
somebody else's report. An address from before 0250 (with the e-mail) moves a reader who may open that very report to the
new one, with the method and the body of the request (307); for everybody else it is an unknown address."""
import uuid

from fastapi import Depends, HTTPException, Request

from veilback.web import repo_report

ROUTE = "/app/reports/{cycle_id}/{report_key}"
UNKNOWN = "-"  # no address of a person: the routes find no report for it


def path(cycle_id, key) -> str:
    return ROUTE.format(cycle_id=cycle_id, report_key=key)


def here(request: Request) -> str:
    """The page of the report this request is about (for the way back after a form)."""
    return path(request.path_params["cycle_id"], request.path_params["report_key"])


def reviewee(get_conn, signed_in_email):
    """The dependency of every route under ROUTE: whose report the address names, or UNKNOWN."""
    def found(request: Request, cycle_id: uuid.UUID, report_key: str, email: str = Depends(signed_in_email),
              conn=Depends(get_conn)) -> str:
        who = repo_report.by_key(conn, cycle_id, report_key)
        if who is None and "@" in report_key:
            key = repo_report.key_of(conn, cycle_id, report_key)
            if key and request.app.state.report_opens(request, conn, email, cycle_id, report_key):
                to = request.scope["route"].path.format(**{**request.path_params, "report_key": key})
                raise HTTPException(status_code=307, detail="moved", headers={
                    "Location": to + (f"?{request.url.query}" if request.url.query else "")})
        return who or UNKNOWN

    return found
