"""Team screen "Моя команда" (approved mock team.html): the direct reports of the signed-in manager (directory
`manager_email`), their RELEASED 360 reports as group averages only (R2: the page never shows a comment), and the
peer nominations waiting for the manager's decision (N4; the buttons post to the nomination screen's routes).
A person with no direct reports sees an empty state. "Shared work" of a nomination has no table: test-only demo
text (marked) in test mode, a dash otherwise."""
from fastapi import Depends, Request

from veilback.web import repo_nominate, repo_team
from veilback.web.demo import team as demo
from veilback.web.screens.report import _cell
from veilback.web.screens import shell
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

MONTHS = ("січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня", "вересня", "жовтня",
          "листопада", "грудня")


def date_label(d) -> str:
    return f"{d.day} {MONTHS[d.month - 1]}"


def initials(name: str) -> str:
    return shell.name_initials(name)


def report_row(r: dict) -> dict:
    """One direct report -> what the table shows. Not released = no figures at all (the payload is None from SQL)."""
    out = {"name": r["display_name"], "initials": initials(r["display_name"]), "released": bool(r["released"]),
           "link": None, "released_on": None, "avg": None, "ack": None}
    if not r["released"]:
        return out
    out["released_on"] = date_label(r["released_at"])
    payload = r["payload"] if isinstance(r["payload"], dict) else {}
    total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
    avg = _cell(total.get("average"), "avg")
    out["avg"] = avg if avg["shown"] else None
    out["ack"] = date_label(r["acknowledged_at"]) if r["acknowledged_at"] else None
    out["link"] = f"/app/reports/{r['cycle_id']}/{r['email']}"
    return out


def register(app, get_conn, signed_in_email, test_mode, trepo=repo_team, nrepo=repo_nominate):
    @app.get("/app/team")
    def team_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        people = trepo.direct_reports(conn, email)
        cycle = nrepo.pick_cycle(conn) if people else None
        pending = []
        if cycle is not None:
            names = {p["email"]: p["display_name"] for p in people}
            rows = nrepo.list_nominations(conn, cycle["id"], list(names))
            for i, n in enumerate([n for n in rows if not n["approved"]]):
                pending.append({"who": names[n["reviewee"]], "colleague": n["name"], "reviewee": n["reviewee"],
                                "reviewer": n["reviewer"], "note": demo.collab_note(i) if test_mode else None})
        reports = [report_row(p) for p in people]
        reports_cycle = next((p["cycle_name"] for p in people if p["cycle_name"]), None)  # the reports come from their own cycle
        return templates.TemplateResponse(request, "team.html", {
            "csrf": csrf_token(request), "reports": reports, "pending": pending, "cycle": cycle,
            "reports_cycle": reports_cycle, "nominations_cycle": (cycle or {}).get("name"), "count": len(people), "test_mode": test_mode})
