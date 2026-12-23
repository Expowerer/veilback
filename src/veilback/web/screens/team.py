"""Team screen "Моя команда" (approved mock team.html): the direct reports of the signed-in manager (directory
`manager_email`), their RELEASED 360 reports as group averages only (R2: the page never shows a comment), and the
peer nominations waiting for the manager's decision (N4; the buttons post to the nomination screen's routes).
In approver mode the pending lists go to the cycle's approver instead of the manager.
A person with no direct reports sees an empty state."""
from fastapi import Depends, Request

from veilback.i18n import tr
from veilback.web import repo_nominate, repo_team, repo_viewlog
from veilback.web.screens.nominate import admin_picks, is_approver, preparing
from veilback.web.screens.report import _cell
from veilback.web.screens import shell
from veilback.web.screens.shell import templates
from veilback.web.security import csrf_token

MONTHS = ("січня", "лютого", "березня", "квітня", "травня", "червня", "липня", "серпня", "вересня", "жовтня",
          "листопада", "грудня")


def date_label(d) -> str:
    return f"{d.day} {tr(MONTHS[d.month - 1])}"


def initials(name: str) -> str:
    return shell.name_initials(name)


def report_row(r: dict) -> dict:
    """One direct report -> what the table shows. Not released = no figures at all (the payload is None from SQL)."""
    out = {"name": r["display_name"], "initials": initials(r["display_name"]), "released": bool(r["released"]),
           "link": None, "released_on": None, "avg": None, "by_hand": False, "ack": None,
           "cycle": r.get("cycle_name"), "waiting": bool(r.get("cycle_id")) and not r["released"]}
    if not r["released"]:
        return out
    out["released_on"] = date_label(r["released_at"])
    payload = r["payload"] if isinstance(r["payload"], dict) else {}
    total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
    calibrated = r.get("calibrated")  # the value the report page and the 9-box show (V7)
    avg = _cell({"shown": True, "mean": float(calibrated)} if calibrated is not None else total.get("average"), "avg")
    out["avg"] = avg if avg["shown"] else None
    out["by_hand"] = calibrated is not None  # a value changed by hand is never shown unmarked
    out["ack"] = date_label(r["acknowledged_at"]) if r["acknowledged_at"] else None
    out["link"] = f"/app/reports/{r['cycle_id']}/{r.get('reviewee') or r['email']}"
    return out


def register(app, get_conn, signed_in_email, test_mode, trepo=repo_team, nrepo=repo_nominate):
    @app.get("/app/team")
    def team_page(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        people = trepo.direct_reports(conn, email)
        me = email.lower()
        for cid in {p["cycle_id"] for p in people if p["released"]}:  # 0096: their averages are on this page
            repo_viewlog.record(conn, request, email, cid,
                                [p["reviewee"] for p in people if p["released"] and p["cycle_id"] == cid],
                                repo_viewlog.TEAM)
        led = [c for c in nrepo.open_cycles(conn, me) if (c.get("leads") or c.get("to_decide")) and not admin_picks(c) and not preparing(c)]
        wanted = request.query_params.get("cycle")
        cycle = next((c for c in led if str(c["id"]) == wanted), None) or \
            repo_nominate.choose_cycle(led, ("to_decide",))
        approver_mode = bool(cycle) and cycle.get("reviewer_mode") == "approver"
        approver = bool(cycle) and is_approver(cycle, me)
        if not people and not approver:
            cycle = None
        pending = []
        if cycle is not None:
            if not approver_mode:
                names = {p["email"]: p["display_name"] for p in people}
            elif approver:  # every list but their own, direct reports or not
                names = {r["work_email"]: r["display_name"]
                         for r in nrepo.reviewees(conn, cycle["id"], None) if r["work_email"] != me}
            else:  # the manager does not decide in this mode
                names = {}
            rows = nrepo.list_nominations(conn, cycle["id"], list(names))
            for n in [n for n in rows if not n["approved"]]:
                pending.append({"who": names[n["reviewee"]], "colleague": n["name"], "reviewee": n["reviewee"],
                                "reviewer": n["reviewer"]})
        reports = [report_row(p) for p in people]
        names = {r["cycle"] for r in reports if r["cycle"]}  # each report is the person's latest, so cycles can differ
        reports_cycle = names.pop() if len(names) == 1 else None
        return templates.TemplateResponse(request, "team.html", {
            "csrf": csrf_token(request), "reports": reports, "manual": getattr(request.app.state, "manual_scores", False), "pending": pending, "cycle": cycle,
            "reports_cycle": reports_cycle, "approver": approver, "approver_mode": approver_mode,
            "switcher": led if len(led) > 1 else [], "cycle_id": str(cycle["id"]) if cycle else None, "nominations_cycle": (cycle or {}).get("name"), "count": len(people), "test_mode": test_mode})
