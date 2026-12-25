"""Comparison of two cycles, for one person and for a team, and the team score. Pure logic, no I/O, no scoring: plain
published figures go in.

Rules
- Only competencies that both reports show a figure for get a difference (names through core/competency_map.py). The
  difference of the total is made from those alone. A missing competency is left out, it is never a zero.
- A team figure needs `MIN_PEOPLE` people. A team difference is made from the same people in both cycles.
- Reports the reader cannot open never enter a team figure. This is the privacy rule (docs/anonymity.md, «Team score
  and comparison of two cycles»): two team figures over sets of people that differ by one person, or one team figure
  and the reader's own total, give a colleague's total by subtraction. When everything that went in can be opened by
  the reader anyway, there is nothing to work out. It is checked here, not left to the caller: a person whose
  `can_open` is not exactly True looks the same as a person without a report.
- Cycles counted by different rules (formula, weights) are shown next to each other without any difference.
- A figure may come in as an exact fraction (formula 3): means are made of the fractions, only what comes out is
  rounded. A difference is that of the two shown figures."""
from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
from typing import Any, Mapping, Sequence

from veilback.core.aggregate import MIN_K
from veilback.core.competency_map import clean, end, key
from veilback.core.scoring import round2

MIN_PEOPLE = MIN_K
NEW_MIN_PEOPLE = 4  # cycles launched under the rules of 0190: a team figure and a comparison of a team
PLACES = 2

# Row states: a difference is shown only for BOTH
BOTH = "both"
NEW = "new"  # «нова»: the earlier form did not have it
NOT_RATED = "not_rated"  # «не оцінювалась»: one of the two reports has no figure for it
UNCLEAR = "unclear"  # two names of one form mean the same competency: which one to compare is not known
FEW = "few"  # team only: fewer than MIN_PEOPLE people have it in both cycles

Topics = Sequence[tuple[str, "float | None"]]  # (competency as named in that cycle, its figure or None when not shown)


def _exact(value) -> Fraction:
    return value if isinstance(value, Fraction) else Fraction(str(value))


def mean(values: Sequence[Any]) -> float:
    return round2(sum(_exact(v) for v in values) / len(values))


def _shown(value) -> "float | None":
    return round2(value) if isinstance(value, Fraction) else value


def _out(row: dict) -> dict:
    return {**row, "now": _shown(row["now"]), "before": _shown(row["before"])}


def change(now: float, before: float) -> float:
    return float(Decimal(str(now)) - Decimal(str(before)))


def same_rules(now: Any, before: Any) -> bool:
    """Whatever describes how a cycle was counted (formula version and weights). Not known = not the same."""
    return now is not None and now == before


def _by_end(topics: Topics, links: Mapping[str, str]) -> dict[str, list[tuple[str, float | None]]]:
    out: dict[str, list] = {}
    for name, figure in topics:
        if key(name):
            out.setdefault(end(links, key(name)), []).append((clean(name), figure))
    return out


def _row(name, now, before, state, was=None) -> dict:
    return {"name": name, "was": was, "now": now, "before": before, "state": state, "diff": None}


def _pairs(now: Topics, before: Topics, links: Mapping[str, str]) -> list[tuple[str, dict]]:
    """[(end key, row)] in the order of the new form, then what only the earlier form had."""
    new, old, out = _by_end(now, links), _by_end(before, links), []
    for k, here in new.items():
        there = old.get(k, [])
        if len(here) > 1 or len(there) > 1:
            out += [(k, _row(n, f, None, UNCLEAR)) for n, f in here] + [(k, _row(n, None, f, UNCLEAR)) for n, f in there]
        elif not there:
            out.append((k, _row(*here[0], None, NEW)))
        else:
            (name, a), (was, b) = here[0], there[0]
            state = BOTH if a is not None and b is not None else NOT_RATED
            out.append((k, _row(name, a, b, state, was if key(was) != key(name) else None)))
    for k, there in old.items():
        if k not in new:
            out += [(k, _row(n, None, f, NOT_RATED)) for n, f in there]
    return out


def compare_person(now: Topics, before: Topics, links: Mapping[str, str], *, rules_now: Any, rules_before: Any) -> dict:
    """One person's two reports: {"rows": [{name, was, now, before, state, diff}], "total": {now, before, diff,
    topics} or None, "rules_differ": bool}. `total` is over the common competencies only, so it is not the total the
    report page shows; None = nothing in common, or the cycles were counted by different rules."""
    raw = [row for _, row in _pairs(now, before, links)]
    rows = [_out(row) for row in raw]
    comparable = same_rules(rules_now, rules_before)
    common = [r for r in rows if r["state"] == BOTH]
    total = None
    if comparable and common:
        for r in common:
            r["diff"] = change(r["now"], r["before"])
        exact = [r for r in raw if r["state"] == BOTH]
        a, b = mean([r["now"] for r in exact]), mean([r["before"] for r in exact])
        total = {"now": a, "before": b, "diff": change(a, b), "topics": len(common)}
    return {"rows": rows, "total": total, "rules_differ": not comparable}


def _open(team: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    """The people whose report the reader may open and that has a total. Fail closed: no flag = not open."""
    return {k: p for k, p in team.items() if p.get("can_open") is True and p.get("total") is not None}


def team_score(team: Mapping[str, Mapping[str, Any]], min_people: int = MIN_PEOPLE) -> dict:
    """`team` = {person key: {"can_open": bool, "total": figure, "topics": Topics}}, the direct reports in one cycle.
    {"score": the mean of the totals or None below `min_people`, "people": how many are in it, "without": the keys that
    are not in it (no report, or none this reader may open: not said which)}."""
    used = _open(team)
    return {"score": mean([p["total"] for p in used.values()]) if len(used) >= min_people else None,
            "people": len(used), "without": [k for k in team if k not in used]}


def team_median(team: Mapping[str, Mapping[str, Any]], min_people: int = MIN_PEOPLE) -> float | None:
    """The median of the totals of `team_score`, over the same people; two middle ones: their mean."""
    ordered = sorted(_exact(p["total"]) for p in _open(team).values())
    middle = (len(ordered) - 1) // 2
    return mean(ordered[middle:len(ordered) - middle]) if len(ordered) >= min_people else None


def team_columns(team: Mapping[str, Mapping[str, Any]], min_people: int = MIN_PEOPLE) -> list[float | None]:
    """The team's figure per column of the form, over the people of `team_score`: `columns` of a person = their figures
    in the order of the form (None when not shown). None = fewer than `min_people` figures."""
    rows = [p.get("columns") or () for p in _open(team).values()]
    got = [[v for v in column if v is not None] for column in zip(*rows, strict=True)]
    return [mean(values) if len(values) >= min_people else None for values in got]


def _team_rows(pairs: Sequence[Sequence[tuple[str, dict]]], comparable: bool, min_people: int) -> list[dict]:
    """One row per competency over the people of both cycles; each figure from `min_people` people."""
    found: dict[str, list[dict]] = {}
    for person in pairs:
        for k, row in person:
            found.setdefault(k, []).append(row)
    out = []
    for rows in found.values():
        states = {r["state"] for r in rows}
        both = [r for r in rows if r["state"] == BOTH]
        first = next((r for r in rows if r["state"] == BOTH), rows[0])
        if UNCLEAR in states:
            out += [_row(name, None, None, UNCLEAR) for name in dict.fromkeys(r["name"] for r in rows)]
        elif both:
            row = _row(first["name"], None, None, BOTH if len(both) >= min_people else FEW, first["was"])
            if row["state"] == BOTH:
                row["now"], row["before"] = mean([r["now"] for r in both]), mean([r["before"] for r in both])
                row["diff"] = change(row["now"], row["before"]) if comparable else None
            out.append(row)
        else:
            row = _row(first["name"], None, None, NEW if states == {NEW} else NOT_RATED, first["was"])
            for side in ("now", "before"):
                got = [r[side] for r in rows if r[side] is not None]
                row[side] = mean(got) if len(got) >= min_people else None
            out.append(row)
    return out


def compare_team(now: Mapping[str, Mapping[str, Any]], before: Mapping[str, Mapping[str, Any]],
                 links: Mapping[str, str], *, rules_now: Any, rules_before: Any,
                 min_people: int = MIN_PEOPLE) -> dict:
    """The team in two cycles (`now`, `before` as in `team_score`; the team of each cycle as it was THEN).
    {"people": the keys compared: in the team in both cycles, both reports open to this reader; "without": the other
    keys of either cycle; "rows": as in `compare_person`, no figure below `min_people`; "total": {now, before, diff,
    people} over each person's common competencies, or None; "rules_differ"}."""
    here, there = _open(now), _open(before)
    people = [k for k in now if k in here and k in there]
    comparable = same_rules(rules_now, rules_before)
    pairs, totals = [], []
    for k in people:
        a, b = here[k].get("topics") or (), there[k].get("topics") or ()
        rows = _pairs(a, b, links)
        pairs.append(rows)
        common = [row for _, row in rows if row["state"] == BOTH]
        if common:  # this person's two exact totals over the common competencies
            totals.append({side: sum(_exact(r[side]) for r in common) / len(common) for side in ("now", "before")})
    total = None
    if comparable and len(totals) >= min_people:
        a, b = mean([t["now"] for t in totals]), mean([t["before"] for t in totals])
        total = {"now": a, "before": b, "diff": change(a, b), "people": len(totals)}
    enough = len(people) >= min_people
    return {"people": people, "without": [k for k in dict.fromkeys([*now, *before]) if k not in people],
            "rows": _team_rows(pairs, comparable, min_people) if enough else [], "total": total, "rules_differ": not comparable}
