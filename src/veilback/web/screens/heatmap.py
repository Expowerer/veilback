"""Executive heatmap and 9-box (mock results.html, tabs «Теплова карта» / «9-box»). Figures come only from RELEASED
reports (`report.payload`, already aggregated under A1-A8; the raw answers are gone, R5). Rules: RULES section M. Tabs are plain links (?tab=), no script (W5). The 9-box: result = the real calibrated score, potential = set by HR per person (table report_potential,
migration 0052); HR sees names, exec only counts (a cell under k is blank, and so is any cell it could be worked out from). Demo data stays for the heatmap in test mode only."""
import uuid
from decimal import Decimal
from fractions import Fraction
from urllib.parse import quote

from fastapi import Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse

from veilback.i18n import tr
from veilback.web import repo_groups, repo_heatmap, repo_report, repo_viewlog
from veilback.web.security import csrf_token
from veilback.web.demo import results as demo
from veilback.web.screens import people_map, role_radar
from veilback.web.screens.report import _cell, total_cell
from veilback.web.screens.shell import templates
from veilback.core import competency, scoring
from veilback.core.aggregate import MIN_K
from veilback.core.cycle_summary import summary
from veilback.core.rounding import round_half_up
from veilback.core.team_average import may_show

K_MIN = MIN_K  # M1: the A1 threshold for 360 groups
NEW_K = 4  # the department map (screen and file) of a cycle launched under the rules of 0190
HEAT_SCOPES = {"surveys_exec", "surveys_hr"}  # R6: HR + the executive scope; managers never
TABS = (("hm", "Теплова карта"), ("nb", "9-box"), ("sum", "Підсумок"))
HR_TABS = (*TABS, ("rd", "Радар ролі"))  # figures by role are for HR only: next to the departments they could be subtracted


def may_set_potential(conn, email, cycle_id, person_key) -> bool:
    """A cycle under the rules of 0190: may this reader set, and see listed, the potential of this person? Setting one
    moves the 9-box counts and so tells which result band the person is in: only somebody who may see that person's
    score. HOOK: nobody until `hr_sees_scores(actor, cycle, reviewee)` exists; then ask it here."""
    return False


def potential_open(conn, email, cycle_id) -> bool:
    """May this reader set the potential of anybody in a cycle of the new rules? HOOK together with `may_set_potential`:
    while it is False the 9-box has no tab."""
    return False


def heat_class(mean):
    mean = round_half_up(mean)  # the colour follows the shown (rounded) value
    return "h1" if mean < 3.4 else "h2" if mean < 3.7 else "h3" if mean < 3.9 else "h4" if mean < 4.3 else "h5"


def topic_columns(questions, reports):
    """(columns, reports) for `heatmap`. In a cycle with score rules a column is a topic and a person's figure in it is
    the topic score their report shows, instead of the figures of its questions; older cycles come back as they are.
    The department figures keep one decimal in every cycle: two would say more about each person in a small department."""
    if not any(scoring.of_report(r["payload"]) for r in reports):
        return questions, reports
    columns = [{"question_id": f"topic{i}", "text": title, "competency": None}
               for i, (title, _, _) in enumerate(scoring.topics({}, questions))]
    return columns, [{**r, "payload": {"questions": [
        {"question": f"topic{i}", "average": cell}
        for i, (_, _, cell) in enumerate(scoring.topics(r["payload"], questions))]}} for r in reports]


def heatmap(questions, reports, k=K_MIN):
    """Per department x question: mean of the members' shown averages. M1: a department with fewer than k released
    reviewees is one hidden row (no n, no cells). M2: a cell built from fewer than k shown averages is blank. Both also
    when only one or two of these people are unknown to the reader (`may_show`; `known` of a report, absent = unknown)."""
    teams = {}
    for r in reports:
        teams.setdefault(r["department"] or tr("Без відділу"), []).append(
            (r["payload"] if isinstance(r["payload"], dict) else {}, bool(r.get("known"))))
    rows = []
    for team in sorted(teams):
        members = teams[team]
        if not may_show((known for _, known in members), k):
            rows.append({"team": team, "n": None, "hidden": True, "cells": []})
            continue
        cells = []
        for q in questions:
            vals = []
            for m, known in members:
                item = next((x for x in m.get("questions", []) if isinstance(x, dict) and x.get("question") == q["question_id"]), {})
                c = _cell(item.get("average"), "avg")
                if c["shown"]:  # formula 3: the department figure is made from the fractions, then rounded
                    exact = "exact" in item["average"]
                    vals.append((scoring.exact_value(item["average"]) if exact else c["mean"], known))
            enough = may_show((x for _, x in vals), k)
            mean = None
            if enough:  # the shown value, half-up
                average = sum(v for v, _ in vals) / len(vals)
                mean = round_half_up(Decimal(average.numerator) / average.denominator
                                     if isinstance(average, Fraction) else average)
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


def relative_colours(heat):
    """The five colours of a cycle with score rules: a fifth of the figures this map shows each, with a word (INS-4). Older
    cycles keep the fixed limits of `heat_class`."""
    cells = [c for row in heat for c in row["cells"] if c]
    for c in cells:
        c["mean"] = float(c["text"])
    people_map.colour(cells)
    return heat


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


def hidden_for_reader(counts, unknown, k):
    """`hidden_counts`, for a reader who already knows some of these people (rules of 0190): a group that holds 1 to
    k-1 people unknown to them is hidden too, and more groups go with it until what is hidden together is neither one
    group, nor a forced sum, nor 1 to k-1 unknown people that subtraction from the total would give."""
    hidden = hidden_counts(counts, k) | {i for i, n in enumerate(unknown) if 0 < n < k}
    while hidden:
        rest = [i for i in range(len(counts)) if i not in hidden]
        alone = len(hidden) == 1 or sum(counts[i] for i in hidden) in (0, len(hidden) * (k - 1))
        if not rest or not (alone or 0 < sum(unknown[i] for i in hidden) < k):
            break
        low = min(counts[i] for i in rest)
        hidden |= {i for i in rest if counts[i] == low}
    return hidden


def performance(reports, k=K_MIN, by_reader=False):
    """M7: the 9-box performance axis from real released reports: the calibrated value when set, else the calculated
    overall (`payload.total.average`, shown cells only). Returns the people count per band (None for a band under k, P9), or None when
    fewer than k reports have a value (no band count then, as M1). Potential has no data source, so this is a list, not a grid.
    `by_reader` (rules of 0190): the `may_show` rule of the department map, with the `known` flag of each report."""
    values = []
    for r in reports:
        value = result_value(r)
        if value is not None:
            values.append((value, bool(r.get("known"))))
    if len(values) < k or (by_reader and not may_show((known for _, known in values), k)):
        return None
    counts = {"high": 0, "mid": 0, "low": 0}
    unknown = dict(counts)
    for v, known in values:
        counts[result_band(v)] += 1
        unknown[result_band(v)] += not known
    # P9: k applies per band too. A band under k shows no count (n None), so a small band cannot point at people.
    per_band = [counts[key] for key, _, _ in PERF_BANDS]
    hidden = (hidden_for_reader(per_band, [unknown[key] for key, _, _ in PERF_BANDS], k) if by_reader
              else hidden_counts(per_band, k))  # M7: nor can it be worked out from the total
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
    c = total_cell(row["payload"])
    return c["mean"] if c["shown"] else None


def result_band(value):
    return "high" if value >= 4.0 else "mid" if value >= 3.5 else "low"


def ninebox(rows, with_names, perf=None, k=K_MIN, known=None):
    """The 9 cells from released reports that have both a result and a potential. HR (with_names): names and the count of
    every cell. Everyone else (exec): a count only, and a cell under k shows no count at all ('too little data', n None).

    A hidden cell must not follow from what else the exec sees: `perf` (the band list of `performance`, on the same tab) is
    the total of each row, and the department counts of the heatmap add up to the grand total. So: a row whose band is
    hidden is hidden whole (its shown cells would bound the band), and every other row is a group with a known total
    (`hidden_counts`). Column totals (how many people have a given potential) are shown nowhere, and nothing else on the
    page depends on a potential, so a column gives no second equation. Without `perf` every row is hidden.
    `known` (rules of 0190): the reports this reader can open, so that `hidden_for_reader` applies to the cells."""
    grid = [[[] for _ in NINE_POTENTIAL] for _ in NINE_RESULT]
    unknown = [[0 for _ in NINE_POTENTIAL] for _ in NINE_RESULT]
    for r in rows:
        value = result_value(r)
        if value is None or r["potential"] not in NINE_POTENTIAL:
            continue
        ri, ci = NINE_RESULT.index(result_band(value)), NINE_POTENTIAL.index(r["potential"])
        grid[ri][ci].append(r["name"])
        unknown[ri][ci] += known is not None and r.get("reviewee") not in known
    out = []
    for ri, row in enumerate(NINE_ROWS):
        if with_names:
            hidden = set()
        elif not perf or perf[ri]["n"] is None:
            hidden = set(range(len(row)))
        elif known is None:
            hidden = hidden_counts([len(names) for names in grid[ri]], k)
        else:
            hidden = hidden_for_reader([len(names) for names in grid[ri]], unknown[ri], k)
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
        if conn is not None and await run_in_threadpool(repo_heatmap.is_owner_rules, conn, cycle_id) \
                and not may_set_potential(conn, email, cycle_id, person):
            raise HTTPException(status_code=403, detail="not allowed")
        try:
            await run_in_threadpool(repo_heatmap.set_potential, conn, cycle_id, person, potential or None, email)
        except repo_heatmap.NotReleased:
            raise HTTPException(status_code=409, detail="the cycle is not fully released") from None
        return RedirectResponse(f"/app/heatmap?tab=nb&cycle={cycle_id}", status_code=303)

    @app.get("/app/heatmap")
    def heatmap_page(request: Request, tab: str = "hm", cycle: uuid.UUID | None = None, by: str = "", role: str = "",
                     email: str = Depends(signed_in_email), conn=Depends(get_conn)):
        scopes = repo.get_scopes(conn, email)
        if not scopes & HEAT_SCOPES:
            raise HTTPException(status_code=403, detail="not allowed")
        found = repo_heatmap.latest_cycle(conn, cycle)
        new = bool(found and found.get("owner_rules"))  # 0190: no list of people by score, HR staff in no summary
        nine_closed = False
        if new and (tab == "rd" or by == "people"):
            raise HTTPException(status_code=403, detail="not allowed")
        tabs = HR_TABS if "surveys_hr" in scopes and not new else TABS
        # 0190: while nobody can set potential the 9-box has no tab, and its address says why
        nine_closed = new and not potential_open(conn, email, found["id"])
        if nine_closed:  # the hook of N4: see potential_open
            tabs = tuple(t for t in tabs if t[0] != "nb")
        tab = tab if tab in dict(tabs) or (nine_closed and tab == "nb") else "hm"
        nine, nine_rows, is_hr = None, [], "surveys_hr" in scopes
        digest, people, relative, groups, role_view = None, None, False, [], None
        if found:
            # under 0190 the HR right opens no report by itself: the reader knows only their own and received ones
            questions, reports = repo_heatmap.load(conn, found["id"], email, is_hr and not new)
            questions, topic_reports = topic_columns(questions, reports)
            heat, demo_heat_on = heatmap(questions, topic_reports, NEW_K if new else K_MIN), False
            perf = performance(reports, NEW_K, by_reader=True) if new else performance(reports)
            by_hand = any(r.get("calibrated") is not None for r in reports)
            if tab == "sum":
                digest = summary(questions, heat)
            head, heat = by_competency(questions, heat)
            relative = any(scoring.of_report(r["payload"]) for r in reports)
            if relative:
                relative_colours(heat)
            if is_hr and tab == "hm" and by == "people":  # INS-1: only for a reader who may open every one of these reports
                rows = repo_heatmap.load_nine(conn, found["id"])
                repo_viewlog.record(conn, request, email, found["id"], [r["reviewee"] for r in rows], repo_viewlog.HEATMAP)
                people = people_map.people_map([{**r, "link": f"/app/reports/{found['id']}/{quote(r['reviewee'])}"}
                                                for r in rows], repo_report.get_questions(conn, found["id"]))
            if tab == "rd":
                groups = repo_groups.listing(conn)
                made = {r["person_key"]: r["payload"] for r in repo_heatmap.load_nine(conn, found["id"])}
                keys = role_radar.members(role, groups, repo_heatmap.managers(conn), set(made))
                if keys is not None:
                    role_view = role_radar.role_radar(dict(role_radar.options(groups))[role], keys, made,
                                                      repo_report.get_questions(conn, found["id"]))
            if tab == "nb" and not nine_closed:
                nine_rows = [dict(r, name=f"{r['name']} ({tr('не працює в компанії')})") if r.get("left_company") else r
                             for r in repo_heatmap.load_nine(conn, found["id"])]  # left after publication
                nine_rows = [dict(r, name=f"{r['name']} ({tr('після калібрування')})") if r.get("calibrated") is not None
                             else r for r in nine_rows]  # a value changed by hand is never used unmarked
                nine = ninebox(nine_rows, with_names=is_hr and not new, perf=perf, k=NEW_K if new else K_MIN,
                               known={r["reviewee"] for r in reports if r.get("known")} if new else None)
                if new:  # counts only; listed: the people whose potential this reader may set
                    nine_rows = [r for r in nine_rows if may_set_potential(conn, email, found["id"], r["person_key"])]
                elif is_hr:  # 0096: the named grid places each person by their result
                    repo_viewlog.record(conn, request, email, found["id"], [r["reviewee"] for r in nine_rows],
                                        repo_viewlog.NINEBOX)
        else:
            sample = test_mode and not (conn is not None and repo_heatmap.any_cycle(conn))
            head, heat, demo_heat_on = (demo.COMPETENCIES, demo_heat(), True) if sample else ([], [], False)
            perf, by_hand = None, False
        ctx = {"tabs": [(key, tr(title)) for key, title in tabs], "tab": tab, "people_grid": people, "relative": relative,
               "legend": people_map.legend(), "roles": role_radar.options(groups), "role": role, "role_view": role_view, "cycle_name": found["name"] if found else (demo.CYCLE_NAME if demo_heat_on else None),
               "heat": heat, "heat_head": head, "demo": demo_heat_on, "k": NEW_K if new else K_MIN,
               "nine_closed": new and nine_closed,
               "nine": nine, "summary": digest, "perf": perf, "by_hand": by_hand, "manual": getattr(request.app.state, "manual_scores", False), "real_cycle": bool(found), "is_hr": is_hr, "csrf": csrf_token(request),
               "cycles": repo_heatmap.released_cycles(conn),
               "cycle_id": found["id"] if found else None, "people": nine_rows if is_hr else [],
               "new_rules": new, "dept_k": NEW_K if new else K_MIN,
               # closed cycles of the new rules that still have reports to open (0190)
               "waiting": repo_heatmap.not_opened(conn) if conn is not None else [],
               "potentials": [(key, tr(POTENTIAL_TITLES[key])) for key in NINE_POTENTIAL],
               "potential_titles": {key: tr(title) for key, title in POTENTIAL_TITLES.items()},
               "result_titles": (tr("Результат: високий"), tr("середній"), tr("низький"))}
        return templates.TemplateResponse(request, "heatmap.html", ctx)
