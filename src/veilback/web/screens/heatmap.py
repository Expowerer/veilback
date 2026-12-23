"""Executive heatmap and 9-box (mock results.html, tabs «Теплова карта» / «9-box»). Figures come only from RELEASED
reports (`report.payload`, already aggregated under A1-A8; the raw answers are gone, R5). Rules: RULES section M. Tabs are plain links (?tab=), no script (W5). The 9-box: result = the real calibrated score, potential = set by HR per person (table report_potential,
migration 0052); HR sees names, exec only counts (a cell under k is blank, and so is any cell it could be worked out from). Demo data stays for the heatmap in test mode only."""
import uuid

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_heatmap, repo_viewlog
from veilback.web.security import csrf_token
from veilback.web.demo import results as demo
from veilback.web.screens.report import _cell
from veilback.web.screens.shell import templates
from veilback.core import competency
from veilback.core.aggregate import MIN_K
from veilback.core.cycle_summary import summary
from veilback.core.rounding import round_half_up

K_MIN = MIN_K  # M1: the A1 threshold for 360 groups
HEAT_SCOPES = {"surveys_exec", "surveys_hr"}  # R6: HR + the executive scope; managers never
TABS = (("hm", "Теплова карта"), ("nb", "9-box"), ("sum", "Підсумок"))


def heat_class(mean):
    mean = round_half_up(mean)  # the colour follows the shown (rounded) value
    return "h1" if mean < 3.4 else "h2" if mean < 3.7 else "h3" if mean < 3.9 else "h4" if mean < 4.3 else "h5"


def heatmap(questions, reports, k=K_MIN):
    """Per department x question: mean of the members' shown averages. M1: a department with fewer than k released
    reviewees is one hidden row (no n, no cells). M2: a cell built from fewer than k shown averages is blank."""
    teams = {}
    for r in reports:
        teams.setdefault(r["department"] or tr("Без відділу"), []).append(r["payload"] if isinstance(r["payload"], dict) else {})
    rows = []
    for team in sorted(teams):
        members = teams[team]
        if len(members) < k:
            rows.append({"team": team, "n": None, "hidden": True, "cells": []})
            continue
        cells = []
        for q in questions:
            vals = []
            for m in members:
                item = next((x for x in m.get("questions", []) if isinstance(x, dict) and x.get("question") == q["question_id"]), {})
                c = _cell(item.get("average"), "avg")
                if c["shown"]:
                    vals.append(c["mean"])
            mean = round_half_up(sum(vals) / len(vals)) if len(vals) >= k else None  # the shown value, half-up
            cells.append({"text": f"{mean:.1f}", "cls": heat_class(mean)} if mean is not None else None)
        rows.append({"team": team, "n": len(members), "hidden": False, "cells": cells})
    return rows


def by_competency(questions, heat):
    """Heat map columns = competencies: the mean of the SHOWN question cells of a department, blank when none is shown,
    so no rule gets weaker. A question without a competency keeps its own column. Returns (column titles, rows)."""
    columns = [{"i": i, "text": q["text"], "competency": q.get("competency")} for i, q in enumerate(questions)]
    groups = []
    for name, block in competency.arrange(columns):
        groups += [(name, block)] if name else [(c["text"], [c]) for c in block]
    rows = []
    for team in heat:
        cells = []
        for _, block in ([] if team["hidden"] else groups):
            vals = [float(team["cells"][c["i"]]["text"]) for c in block if team["cells"][c["i"]]]
            mean = round_half_up(sum(vals) / len(vals)) if vals else None
            cells.append({"text": f"{mean:.1f}", "cls": heat_class(mean)} if mean is not None else None)
        rows.append({**team, "cells": cells})
    return [title for title, _ in groups], rows


def hidden_counts(counts, k=K_MIN):
    """Which counts of one group with a known total stay hidden: those under k and, where these could be worked out from
    the total, the smallest shown ones too. They can be when there is one alone, when all are 0 or when all are k-1 (the
    lowest and the highest sum they can have); any other sum of hidden small counts fits several splits. Ties are hidden
    together: then swapping two hidden counts gives the same page, so even a reader who knows this rule cannot tell them apart."""
    hidden = {i for i, n in enumerate(counts) if n < k}
    total = sum(counts[i] for i in hidden)
    if hidden and (len(hidden) == 1 or total in (0, len(hidden) * (k - 1))):
        shown = [n for i, n in enumerate(counts) if i not in hidden]
        hidden |= {i for i, n in enumerate(counts) if shown and n == min(shown)}
    return hidden


PERF_BANDS = (("high", "Результат: високий", 4.0), ("mid", "Результат: середній", 3.5), ("low", "Результат: низький", 0.0))


def performance(reports, k=K_MIN):
    """M7: the 9-box performance axis from real released reports: the calibrated value when set, else the calculated
    overall (`payload.total.average`, shown cells only). Returns the people count per band (None for a band under k, P9), or None when
    fewer than k reports have a value (no band count then, as M1). Potential has no data source, so this is a list, not a grid."""
    values = []
    for r in reports:
        cal = r.get("calibrated")
        if cal is not None and not isinstance(cal, bool):
            values.append(float(cal))
            continue
        payload = r["payload"] if isinstance(r["payload"], dict) else {}
        total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
        c = _cell(total.get("average"), "avg")
        if c["shown"]:
            values.append(c["mean"])
    if len(values) < k:
        return None
    counts = {"high": 0, "mid": 0, "low": 0}
    for v in values:
        counts["high" if v >= 4.0 else "mid" if v >= 3.5 else "low"] += 1
    # P9: k applies per band too. A band under k shows no count (n None), so a small band cannot point at people.
    hidden = hidden_counts([counts[key] for key, _, _ in PERF_BANDS], k)  # M7: nor can it be worked out from the total
    return [{"title": tr(title), "n": None if i in hidden else counts[key]} for i, (key, title, _) in enumerate(PERF_BANDS)]


# 9-box: rows from the top (high result first), columns from the left (low potential first): (title, tone)
NINE_ROWS = (
    (("Потенційні зірки", "g"), ("Зірки", "g"), ("Ключові гравці", "g")),
    (("Недореалізований потенціал", "y"), ("Стабільні виконавці", "y"), ("Сильні виконавці", "g")),
    (("Ризик", "r"), ("Потребує підтримки", "y"), ("Фахівці", "y")),
)
NINE_RESULT = ("high", "mid", "low")  # row order, as PERF_BANDS
NINE_POTENTIAL = ("low", "mid", "high")  # column order
POTENTIAL_TITLES = {"low": "низький", "mid": "середній", "high": "високий"}


def result_value(row):
    """The result axis of one person: the calibrated value when set, else the calculated overall (shown cells only)."""
    cal = row.get("calibrated")
    if cal is not None and not isinstance(cal, bool):
        return float(cal)
    payload = row["payload"] if isinstance(row["payload"], dict) else {}
    total = payload.get("total") if isinstance(payload.get("total"), dict) else {}
    c = _cell(total.get("average"), "avg")
    return c["mean"] if c["shown"] else None


def result_band(value):
    return "high" if value >= 4.0 else "mid" if value >= 3.5 else "low"


def ninebox(rows, with_names, perf=None, k=K_MIN):
    """The 9 cells from released reports that have both a result and a potential. HR (with_names): names and the count of
    every cell. Everyone else (exec): a count only, and a cell under k shows no count at all ('too little data', n None).

    A hidden cell must not follow from what else the exec sees: `perf` (the band list of `performance`, on the same tab) is
    the total of each row, and the department counts of the heatmap add up to the grand total. So: a row whose band is
    hidden is hidden whole (its shown cells would bound the band), and every other row is a group with a known total
    (`hidden_counts`). Column totals (how many people have a given potential) are shown nowhere, and nothing else on the
    page depends on a potential, so a column gives no second equation. Without `perf` every row is hidden."""
    grid = [[[] for _ in NINE_POTENTIAL] for _ in NINE_RESULT]
    for r in rows:
        value = result_value(r)
        if value is None or r["potential"] not in NINE_POTENTIAL:
            continue
        grid[NINE_RESULT.index(result_band(value))][NINE_POTENTIAL.index(r["potential"])].append(r["name"])
    out = []
    for ri, row in enumerate(NINE_ROWS):
        if with_names:
            hidden = set()
        elif not perf or perf[ri]["n"] is None:
            hidden = set(range(len(row)))
        else:
            hidden = hidden_counts([len(names) for names in grid[ri]], k)
        cells = []
        for ci, (title, tone) in enumerate(row):
            names = grid[ri][ci]
            cell = {"title": tr(title), "tone": tone, "n": len(names), "names": names if with_names else [], "hidden": False}
            if ci in hidden:
                cell.update(n=None, hidden=True)
            cells.append(cell)
        out.append(cells)
    return out


def demo_heat():
    heat = []
    for i, (team, n) in enumerate(demo.TEAMS):
        vals = demo.HEAT_VALUES[i % 9:] + demo.HEAT_VALUES[:i % 9]
        heat.append({"team": team, "n": None if n < K_MIN else n, "hidden": n < K_MIN,
                     "cells": [] if n < K_MIN else [{"text": f"{v:.1f}", "cls": heat_class(v)} for v in vals]})
    return heat


def register(app, repo, get_conn, signed_in_email, test_mode=False, repo_heatmap=repo_heatmap):
    @app.post("/app/heatmap/potential")
    async def set_potential(request: Request, email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if "surveys_hr" not in repo.get_scopes(conn, email):  # only HR sets it; exec and managers never
            raise HTTPException(status_code=403, detail="not allowed")
        form = await request.form()
        try:
            cycle_id = uuid.UUID(str(form.get("cycle", "")))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad request") from None
        person, potential = str(form.get("person", ""))[:200], str(form.get("potential", ""))
        if not person or potential not in (*repo_heatmap.POTENTIALS, ""):
            raise HTTPException(status_code=400, detail="bad request")
        try:
            await run_in_threadpool(repo_heatmap.set_potential, conn, cycle_id, person, potential or None, email)
        except repo_heatmap.NotReleased:
            raise HTTPException(status_code=409, detail="the cycle is not fully released") from None
        return RedirectResponse(f"/app/heatmap?tab=nb&cycle={cycle_id}", status_code=303)

    @app.get("/app/heatmap")
    def heatmap_page(request: Request, tab: str = "hm", cycle: uuid.UUID | None = None,
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = repo.get_scopes(conn, email)
        if not scopes & HEAT_SCOPES:
            raise HTTPException(status_code=403, detail="not allowed")
        tab = tab if tab in dict(TABS) else "hm"
        found = repo_heatmap.latest_cycle(conn, cycle)
        nine, nine_rows, is_hr = None, [], "surveys_hr" in scopes
        digest = None
        if found:
            questions, reports = repo_heatmap.load(conn, found["id"])
            heat, demo_heat_on = heatmap(questions, reports), False
            perf = performance(reports)
            by_hand = any(r.get("calibrated") is not None for r in reports)
            if tab == "sum":
                digest = summary(questions, heat)
            head, heat = by_competency(questions, heat)
            if tab == "nb":
                nine_rows = [dict(r, name=f"{r['name']} ({tr('не працює в компанії')})") if r.get("left_company") else r
                             for r in repo_heatmap.load_nine(conn, found["id"])]  # left after publication
                nine_rows = [dict(r, name=f"{r['name']} ({tr('після калібрування')})") if r.get("calibrated") is not None
                             else r for r in nine_rows]  # a value changed by hand is never used unmarked
                nine = ninebox(nine_rows, with_names=is_hr, perf=perf)
                if is_hr:  # 0096: the named grid places each person by their result
                    repo_viewlog.record(conn, request, email, found["id"], [r["reviewee"] for r in nine_rows],
                                        repo_viewlog.NINEBOX)
        else:
            head, heat, demo_heat_on = (demo.COMPETENCIES, demo_heat(), True) if test_mode else ([], [], False)
            perf, by_hand = None, False
        ctx = {"tabs": [(key, tr(title)) for key, title in TABS], "tab": tab, "cycle_name": found["name"] if found else (demo.CYCLE_NAME if test_mode else None),
               "heat": heat, "heat_head": head, "demo": demo_heat_on, "k": K_MIN,
               "nine": nine, "summary": digest, "perf": perf, "by_hand": by_hand, "manual": getattr(request.app.state, "manual_scores", False), "real_cycle": bool(found), "is_hr": is_hr, "csrf": csrf_token(request),
               "cycles": repo_heatmap.released_cycles(conn),
               "cycle_id": found["id"] if found else None, "people": nine_rows if is_hr else [],
               "potentials": [(key, tr(POTENTIAL_TITLES[key])) for key in NINE_POTENTIAL],
               "potential_titles": {key: tr(title) for key, title in POTENTIAL_TITLES.items()},
               "result_titles": (tr("Результат: високий"), tr("середній"), tr("низький"))}
        return templates.TemplateResponse(request, "heatmap.html", ctx)
