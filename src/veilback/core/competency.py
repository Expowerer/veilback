"""Competencies: an optional group name per question (migration 0093). Pure logic, no I/O.

The report's figures per competency and the self-minus-others difference are made ONLY from figures the same page
already shows, so they say nothing new: nothing hidden goes in, and nothing hidden can be subtracted back out.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Mapping, Sequence

from veilback.core.rounding import round_half_up

Cell = Mapping[str, Any]  # a report view cell: {"shown": bool, "mean": float, "asked": False, "none": True}


def arrange(items: Sequence[Mapping[str, Any]]) -> list[tuple[str | None, list]]:
    """[(competency name, its items)] in order of first appearance, the items without one last. Names are matched
    without case and extra spaces; the first spelling is the one shown."""
    named: dict[str, tuple[str, list]] = {}
    rest: list = []
    for item in items:
        name = " ".join((item.get("competency") or "").split())
        if name:
            named.setdefault(name.casefold(), (name, []))[1].append(item)
        else:
            rest.append(item)
    return [*named.values(), *([(None, rest)] if rest else [])]


def ordered(items: Sequence[Mapping[str, Any]]) -> list[dict]:
    """The questions in the order the form and the report show them, each with its block's spelling of the name."""
    return [{**item, "competency": name} for name, block in arrange(items) for item in block]


def summary(cells: Sequence[Cell]) -> dict[str, Any]:
    """One column of one competency: the mean of the SHOWN figures of its rows; hidden rows are left out."""
    means = [Decimal(str(c["mean"])) for c in cells if c["shown"]]
    if means:
        return {"shown": True, "mean": round_half_up(sum(means) / len(means))}
    if cells and all(c.get("asked") is False for c in cells):
        return {"shown": False, "asked": False}
    if cells and all(c.get("none") for c in cells):
        return {"shown": False, "none": True}
    return {"shown": False}


def difference(own: Cell, others: Cell, rows: Sequence[tuple[Cell, Cell]] = ()) -> float | None:
    """Self minus the others' average, both as shown. None when either is hidden, or (for a summary, `rows` = its
    (self, average) pairs) when the two figures were not made from the same rows and so cannot be compared."""
    if not (own["shown"] and others["shown"]) or any(a["shown"] != b["shown"] for a, b in rows):
        return None
    return float(Decimal(str(own["mean"])) - Decimal(str(others["mean"])))


def difference_text(value: float, places: int = 1) -> str:
    """"+0.5", "−0.5" (a real minus sign: a spreadsheet must not read it as a formula), "0.0"."""
    sign = "+" if value > 0 else "\u2212" if value < 0 else ""
    return f"{sign}{abs(value):.{places}f}"
