"""Executive heatmap and 9-box (mock results.html, tabs «Теплова карта» / «9-box»). Figures come only from RELEASED
reports (`report.payload`, already aggregated under A1-A8; the raw answers are gone, R5). Rules: RULES section M. Tabs are plain links (?tab=), no script (W5). The 9-box has no table: demo data, test mode only."""
import uuid

from fastapi import Depends, HTTPException, Request

from veilback.web import repo_heatmap
from veilback.web.demo import results as demo
from veilback.web.screens.report import _cell
from veilback.web.screens.shell import templates
from veilback.core.aggregate import MIN_K
from veilback.core.rounding import round_half_up

K_MIN = MIN_K  # M1: the A1 threshold for 360 groups
HEAT_SCOPES = {"surveys_exec", "surveys_hr"}  # R6: HR + the executive scope; managers never
TABS = (("hm", "Теплова карта"), ("nb", "9-box"))


def heat_class(mean):
    mean = round_half_up(mean)  # the colour follows the shown (rounded) value
    return "h1" if mean < 3.4 else "h2" if mean < 3.7 else "h3" if mean < 3.9 else "h4" if mean < 4.3 else "h5"


def heatmap(questions, reports, k=K_MIN):
    """Per department x question: mean of the members' shown averages. M1: a department with fewer than k released
    reviewees is one hidden row (no n, no cells). M2: a cell built from fewer than k shown averages is blank."""
    teams = {}
    for r in reports:
        teams.setdefault(r["department"] or "Без відділу", []).append(r["payload"] if isinstance(r["payload"], dict) else {})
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
    hidden = {key for key in counts if counts[key] < k}
    if len(hidden) == 1:  # M7: one blank alone is derivable from the total, so blank the smallest other too
        hidden.add(min((key for key in counts if key not in hidden), key=lambda key: counts[key]))
    return [{"title": title, "n": None if key in hidden else counts[key]} for key, title, _ in PERF_BANDS]


def demo_heat():
    heat = []
    for i, (team, n) in enumerate(demo.TEAMS):
        vals = demo.HEAT_VALUES[i % 9:] + demo.HEAT_VALUES[:i % 9]
        heat.append({"team": team, "n": None if n < K_MIN else n, "hidden": n < K_MIN,
                     "cells": [] if n < K_MIN else [{"text": f"{v:.1f}", "cls": heat_class(v)} for v in vals]})
    return heat


def register(app, repo, get_conn, signed_in_email, test_mode=False):
    @app.get("/app/heatmap")
    def heatmap_page(request: Request, tab: str = "hm", cycle: uuid.UUID | None = None,
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        if not repo.get_scopes(conn, email) & HEAT_SCOPES:
            raise HTTPException(status_code=403, detail="not allowed")
        tab = tab if tab in dict(TABS) else "hm"
        found = repo_heatmap.latest_cycle(conn, cycle)
        if found:
            questions, reports = repo_heatmap.load(conn, found["id"])
            head, heat, demo_heat_on = [q["text"] for q in questions], heatmap(questions, reports), False
            perf = performance(reports)
        else:
            head, heat, demo_heat_on = (demo.COMPETENCIES, demo_heat(), True) if test_mode else ([], [], False)
            perf = None
        ctx = {"tabs": TABS, "tab": tab, "cycle_name": found["name"] if found else (demo.CYCLE_NAME if test_mode else None),
               "heat": heat, "heat_head": head, "demo": demo_heat_on, "k": K_MIN,
               "nine": demo.NINE_BOX if test_mode else None, "perf": perf, "real_cycle": bool(found)}
        return templates.TemplateResponse(request, "heatmap.html", ctx)
