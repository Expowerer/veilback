"""The one-page summary of a published cycle and the calibration hints. Pure logic, rules only, no I/O, no AI.

The summary is made from the cells the heatmap SHOWS and from nothing else: every number in it can be worked out from
that page, so it reveals nothing new. There is no company figure over all reports on purpose: with the shown
departments it would give away the hidden ones by subtraction."""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from veilback.core import competency
from veilback.core.aggregate import MIN_K
from veilback.core.rounding import round_half_up

TOP = 3
HINT_DELTA = 0.5  # a manager's average this far from the company's is pointed out


def _mean(values: Sequence[float]) -> float:
    return round_half_up(sum(values) / len(values))


def summary(questions: Sequence[Mapping[str, Any]], heat: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """`questions` = the heatmap's columns ({"text", "competency"}), `heat` = its rows as `heatmap()` returns them.
    One item per competency (a question without one is an item of its own). A department's figure is the mean of its
    shown cells; an item's figure is the mean of the departments that have one, each counted once."""
    shown = [t for t in heat if not t["hidden"]]
    columns = [{"i": i, "text": q["text"], "competency": q.get("competency")} for i, q in enumerate(questions)]
    groups = []
    for name, block in competency.arrange(columns):
        groups += [(name, block)] if name else [(c["text"], [c]) for c in block]
    items = []
    for title, block in groups:
        by_team = []
        for team in shown:
            cells = [float(team["cells"][c["i"]]["text"]) for c in block if team["cells"][c["i"]]]
            if cells:
                by_team.append((team["team"], _mean(cells)))
        if not by_team:
            continue
        low = min(by_team, key=lambda x: x[1])
        high = max(by_team, key=lambda x: x[1])
        items.append({"title": title, "mean": _mean([m for _, m in by_team]), "teams": len(by_team),
                      "low": low, "high": high,
                      "gap": round_half_up(high[1] - low[1]) if len(by_team) > 1 else None})
    ranked = sorted(items, key=lambda x: -x["mean"])
    top = min(TOP, (len(ranked) + 1) // 2)
    strong = ranked[:top]
    # equal shown figures are not both a strength and a growth area; with no difference left there is one plain list
    if strong and ranked[-1]["mean"] == strong[-1]["mean"]:  # the tie reaches the bottom: only what is above it is strong
        strong = [x for x in strong if x["mean"] > ranked[-1]["mean"]]
    weak = [x for x in ranked[::-1] if strong and x["mean"] < strong[-1]["mean"]][:min(TOP, len(ranked) - len(strong))]
    return {"plain": [] if weak else ranked,
            "teams": len(shown), "hidden_teams": len(heat) - len(shown), "reports": sum(t["n"] for t in shown),
            "strong": strong, "weak": weak,
            "gaps": sorted((x for x in items if x["gap"] is not None), key=lambda x: -x["gap"])}


def calibration_hints(scores: Iterable[tuple[str, float]], min_n: int = MIN_K,
                      delta: float = HINT_DELTA) -> dict[str, Any] | None:
    """`scores` = (manager, the shown manager-group overall of one report that has exactly that one manager). The
    company figure is the mean of all of them. A manager is listed from `min_n` reports; one with fewer is only
    counted. None below `min_n` reports in all. Nothing is changed: a hint for HR."""
    by_manager: dict[str, list[float]] = {}
    for manager, value in scores:
        by_manager.setdefault(manager, []).append(value)
    everyone = [v for values in by_manager.values() for v in values]
    if len(everyone) < min_n:
        return None
    company = _mean(everyone)
    rows = []
    for manager, values in by_manager.items():
        if len(values) < min_n:
            continue
        mean = _mean(values)
        diff = round_half_up(mean - company)
        rows.append({"manager": manager, "n": len(values), "mean": mean, "diff": diff,
                     "flag": "high" if diff >= delta else "low" if diff <= -delta else None})
    rows.sort(key=lambda r: (-abs(r["diff"]), r["manager"]))
    return {"company": company, "rows": rows, "few": len(by_manager) - len(rows), "delta": delta, "min_n": min_n}
