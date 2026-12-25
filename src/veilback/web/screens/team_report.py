"""«Звіт команди»: a manager's team in one cycle and the comparison with the cycle before. Rules: docs/anonymity.md,
«Team score and comparison of two cycles»; core/cycle_compare.py keeps them, this page only says for each cycle on its own
which reports the reader may open now. Anybody else, an unknown cycle and a cycle without such a report get the same 403."""
import uuid
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request

from veilback.core import cycle_compare, scoring
from veilback.core.competency import difference_text
from veilback.i18n import tr
from veilback.web import repo_competency_map, repo_report, repo_team_report, repo_viewlog
from veilback.web.screens.people_map import figures, people_map, value
from veilback.web.screens.shell import templates

URL = "/app/team/report"
PLACES = cycle_compare.PLACES


def state_text(state) -> str:
    """Why a row of a comparison has no difference."""
    return {cycle_compare.BOTH: "", cycle_compare.NEW: tr("у попередньому циклі не було"), cycle_compare.NOT_RATED: tr("не оцінювалась"),
            cycle_compare.UNCLEAR: tr("незрозуміло, з чим порівнювати"), cycle_compare.FEW: tr("замало людей")}[state]


def rules_key(stored):
    """What two cycles must share to be compared: the formula and the weights. The limits of the levels change no figure.
    None = an older formula, which is never compared."""
    rules = scoring.rules_of(stored)
    return None if rules is None else rules.key


def number(x) -> str | None:
    return None if x is None else f"{x:.{PLACES}f}"


def pair_texts(row) -> dict:
    diff = row.get("diff")
    return {"now": number(row["now"]), "before": number(row["before"]),
            "diff": None if diff is None else difference_text(diff, PLACES)}


def for_compare(team, form) -> dict:
    """The people of one cycle as core/cycle_compare.py takes them; no figure of a report the reader cannot open."""
    out = {}
    for key, p in team.items():
        out[key] = {"can_open": p["can_open"]}
        if p["can_open"] is True:
            got = figures(p["payload"], form)
            # formula 3: team figures are made from the stored fractions, only what the page shows is rounded
            exact = {t["name"].casefold(): scoring.exact_value(t["average"])
                     for t in p["payload"].get("topics", []) if "exact" in t["average"]}
            total = value(got["total"])
            if total is not None:
                total = scoring.exact_value(scoring.total_average(p["payload"]))
            figure = {(title, name): exact.get(title.casefold(), value(c)) if value(c) is not None else None
                      for title, name, c in got["columns"]}
            out[key].update(total=total, columns=[figure[title, name] for title, name, _ in got["columns"]],
                            topics=[(name, figure[title, name]) for title, name, _ in got["columns"] if name])
    return out


NO_TEAM_REPORT = ("Звіт команди зʼявляється після публікації звітів вашої команди. Бал команди показуємо, коли є "
                  "щонайменше {need} опубліковані звіти.")


def compare(now, before, names, links, rules_now, rules_before, need=cycle_compare.MIN_PEOPLE) -> dict:
    """The comparison as the page shows it. `names` = {key: name} of both teams."""
    rules = {"rules_now": rules_now, "rules_before": rules_before}
    got = cycle_compare.compare_team(now, before, links, **rules, min_people=need)
    people = []
    for key in got["people"]:
        one = cycle_compare.compare_person(now[key]["topics"], before[key]["topics"], links, **rules)["total"]
        people.append({"name": names[key], "topics": one and one["topics"],
                       **pair_texts(one or {"now": None, "before": None})})
    return {"need": need, "differs": got["rules_differ"], "people": people, "without": sorted({names[k] for k in got["without"]}),
            "rows": [{"name": r["name"], "was": r["was"], "state": state_text(r["state"]), **pair_texts(r)}
                     for r in got["rows"]],
            "total": got["total"] and {"people": got["total"]["people"], **pair_texts(got["total"])}}


def register(app, get_conn, signed_in_email):
    @app.get(URL)
    def team_report(request: Request, cycle: uuid.UUID | None = None, email: str = Depends(signed_in_email),
                    conn=Depends(get_conn)):
        if not getattr(request.app.state, "team_reports", False):
            raise HTTPException(status_code=403, detail="not allowed")
        mine = repo_team_report.cycles(conn, email)
        found = next((c for c in mine if cycle is None or c["id"] == cycle), None)
        if found is None:  # the rule only: nothing about anybody's report, the same for every reader and cycle
            return templates.TemplateResponse(request, "error.html", {
                "heading": tr("Немає доступу"),
                "text": tr(NO_TEAM_REPORT, need=cycle_compare.NEW_MIN_PEOPLE)},
                status_code=403)
        team = repo_team_report.team(conn, email, found["id"])
        opened = {k: p for k, p in team.items() if p["can_open"] is True}
        repo_viewlog.record(conn, request, email, found["id"], [p["reviewee"] for p in opened.values()],
                            repo_viewlog.TEAM_REPORT)  # 0096: before anything is shown
        form = repo_report.get_questions(conn, found["id"])
        now = for_compare(team, form)
        grid = people_map([{**p, "link": f"/app/reports/{found['id']}/{quote(p['reviewee'])}"} for p in opened.values()], form)
        new = bool(found.get("owner_rules"))
        need = cycle_compare.NEW_MIN_PEOPLE if new else cycle_compare.MIN_PEOPLE
        score = cycle_compare.team_score(now, need)
        last, past = repo_team_report.previous(conn, email, found["id"], opened), None
        if last:
            old = repo_team_report.team(conn, email, last["id"])
            past = compare(now, for_compare(old, repo_report.get_questions(conn, last["id"])),
                           {k: p["name"] for k, p in {**old, **team}.items()}, repo_competency_map.links(conn),
                           rules_key(found["score_rules"]), rules_key(last["score_rules"]),
                           cycle_compare.NEW_MIN_PEOPLE if new or last.get("owner_rules") else need)
            # the earlier reports whose figures are on the page: open to this reader in both cycles
            repo_viewlog.record(conn, request, email, last["id"], [p["reviewee"] for k, p in old.items()
                                                                  if p["can_open"] is True and k in opened],
                                repo_viewlog.COMPARISON)
        return templates.TemplateResponse(request, "team_report.html", {
            "cycle": found, "cycles": mine, "grid": grid, "score": number(score["score"]), "people": score["people"],
            "without": [team[k]["name"] for k in score["without"]], "need": need, "new_rules": new,
            "median": number(cycle_compare.team_median(now, need)) if new else None,
            "columns": [number(v) for v in cycle_compare.team_columns(now, need)], "last": last, "past": past})
