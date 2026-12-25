"""The scores of a 360 report launched with stored score rules (formula 2, migration 0130; formula 3, 0200). Pure logic,
no I/O.

One function (`add_scores`) makes every topic score and total, once, when the results are opened; the finished figures
are stored in the report and every screen, export and comparison reads them from there (`total_average`, `topics`).

It is given the question figures the report SHOWS and nothing else: no answer, no count of a hidden group. So every
figure it makes can be worked out from the rows above it, and none can be used to work a hidden group or a single
answer back out (docs/anonymity.md, «Topic scores, totals and two decimals»).

1. The figure of a group in a topic is the mean of its shown question figures.
2. The two managers, when a person has two, are one group: the mean of both.
3. A topic score is the weighted mean of the shown groups manager, colleagues and direct reports. The self review
   never counts. A group that is hidden or was not asked drops out of the sum and of the weights.
4. The total is the mean of the topic scores; a group's total is the mean of its topic figures.
Formula 2: every step is rounded half up to two decimals and the next one uses the rounded figure.
Formula 3 (cycles launched under the rules of 0190): the same steps on exact fractions made from the answers, only the
shown figure is rounded. The total and the topic scores are stored as a fraction too (`exact`, "13/3"), for the figures
made of several reports; it never reaches a page, a file or a log. An average with nothing to count is marked `short`
(«not enough data»). Which groups count is decided per question by core/aggregate.py, never per topic.

A report without `scoring` is of an older cycle: its figures were made by the older formula and stay as they are."""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any, Mapping, Sequence

from veilback.core import competency

FORMULA = 2
EXACT = 3  # no rounding between the steps
FORMULAS = (FORMULA, EXACT)
PLACES = 2
COUNTED = ("manager", "peer", "report")  # the weighted groups; `manager2` is part of the first
MAX_WEIGHT = 10
LEVELS = ("low", "medium", "high")

Cell = Mapping[str, Any]
HIDDEN = {"shown": False}
NOT_ASKED = {"shown": False, "asked": False}


@dataclass(frozen=True)
class Rules:
    """The weights and the two limits of the levels, as a cycle keeps them from its launch."""
    manager: int = 1
    peer: int = 1
    report: int = 1
    medium: float = 3.01
    high: float = 4.0
    formula: int = FORMULA

    def __post_init__(self):
        weights = (self.manager, self.peer, self.report)
        if any(type(w) is not int or not 0 <= w <= MAX_WEIGHT for w in weights) or not any(weights):
            raise ValueError("a weight is a whole number 0-10 and not all of them are 0")
        if not 1 < self.medium < self.high <= 5:
            raise ValueError("the limits of the levels must rise and lie within the scale")

    @property
    def weights(self) -> tuple[int, int, int]:
        return self.manager, self.peer, self.report

    @property
    def key(self) -> tuple:
        """What two reports must share to be compared. The limits of the levels change no figure."""
        return self.formula, self.weights

    def stored(self) -> dict:
        return {"formula": self.formula, "manager": self.manager, "peer": self.peer, "report": self.report,
                "medium": self.medium, "high": self.high}


def rules_of(raw) -> Rules | None:
    """What a cycle or a report stores -> Rules, None for an older cycle. Anything else raises: a cycle with rules this
    version does not know must not be opened with a guess."""
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or raw.get("formula") not in FORMULAS or not {"medium", "high"} <= set(raw):
        raise ValueError("unknown score rules")
    return Rules(*(raw.get(g) for g in COUNTED), float(raw["medium"]), float(raw["high"]), raw["formula"])


def round2(value) -> float:
    """Half up to two decimals, exact: 4.335 -> 4.34 (a binary float would give 4.33)."""
    x = Fraction(str(value)) if isinstance(value, float) else Fraction(value)
    return float(Fraction((200 * x + 1) // 2, 100))


def _exact(value) -> Fraction:
    return value if isinstance(value, Fraction) else Fraction(str(value))


def mean(values: Sequence[float]) -> float:
    return round2(sum(_exact(v) for v in values) / len(values))


def _average(values: Sequence[Fraction]) -> Fraction:
    return sum(_exact(v) for v in values) / len(values)


def exact_value(cell) -> Fraction | None:
    """The figure of a stored cell for further counting: its fraction (formula 3), else the shown figure. None = hidden.
    Never for a page."""
    if not isinstance(cell, Mapping) or cell.get("shown") is not True or cell.get("mean") is None:
        return None
    return _exact(cell["exact"] if "exact" in cell else cell["mean"])


def _shown(value: float) -> dict:
    return {"shown": True, "mean": value, "places": PLACES}


def column(cells: Sequence[Cell], step=round2) -> dict:
    """One group (or the average) over several rows: the mean of the shown figures; hidden rows are left out. `step` is
    what a mean goes through: rounding (formula 2) or nothing (formula 3)."""
    values = [c["mean"] for c in cells if c.get("shown") is True and c.get("mean") is not None]
    if values:
        return _shown(step(_average(values)))
    if cells and all(c.get("none") for c in cells):
        return {"shown": False, "none": True}
    return dict(NOT_ASKED if cells and all(c.get("asked") is False for c in cells) else HIDDEN)


def weighted(groups: Mapping[str, Cell], rules: Rules, step=round2) -> dict:
    """The score of one row from its group figures. Self is never read."""
    managers = [groups[g] for g in ("manager", "manager2") if g in groups]
    parts = {"manager": column(managers, step), "peer": groups.get("peer", HIDDEN), "report": groups.get("report", HIDDEN)}
    counted = [(getattr(rules, g), cell) for g, cell in parts.items()]
    shown = [(w, _exact(cell["mean"])) for w, cell in counted if w and cell.get("shown") is True]
    if shown:
        return _shown(step(sum(w * m for w, m in shown) / sum(w for w, _ in shown)))
    if all(cell.get("asked") is False for _, cell in counted):
        return dict(NOT_ASKED)
    # only groups with weight 0 were asked: nothing is being protected, there is simply no score
    return dict(HIDDEN) if any(w and cell.get("asked") is not False for w, cell in counted) else {"shown": False, "none": True}


def _published(cell: Cell, keep: bool = False, average: bool = False) -> dict:
    """A cell of formula 3 as it is stored: the figure rounded now; `keep` also stores the fraction. An average that
    has nothing to count is marked: the page says «not enough data»."""
    if cell.get("shown") is True:
        x = cell["mean"]
        return {**_shown(round2(x)), **({"exact": f"{x.numerator}/{x.denominator}"} if keep else {})}
    if average and cell.get("asked") is not False:
        return {"shown": False, "short": True}
    return dict(cell)


def add_scores(payload: dict, names: Mapping[str, str | None], rules: Rules,
               exact: Mapping[str, Mapping[str, Fraction]] | None = None) -> dict:
    """The report payload (question figures already made and hidden) with its scores: the average of every question, the
    `topics` of the form, the `total`. `names` = question id -> its competency; a question without one is a topic of its own
    in the total and has no row in `topics`. `exact` (formula 3) = question id -> {group: the unrounded mean of a SHOWN
    cell}: only what the report shows goes in."""
    three = rules.formula == EXACT
    if three and exact is None:
        raise ValueError("formula 3 needs the unrounded means")
    step = _exact if three else round2
    rows = [q for q in payload["questions"] if not q.get("open")]
    work = []  # (row, its group cells as they are counted, its average)
    for q in rows:
        groups = q["groups"] if not three else {
            g: _shown(exact[q["question"]][g]) if c.get("shown") is True else c for g, c in q["groups"].items()}
        work.append((q, groups, weighted(groups, rules, step)))
    topics, scored, loose = [], [], []
    for name, block in competency.arrange([{"competency": names.get(q["question"]), "w": (q, g, a)} for q, g, a in work]):
        if name is None:
            loose += [item["w"][0]["question"] for item in block]
            scored += [(item["w"][1], item["w"][2]) for item in block]
            continue
        groups = {g: column([item["w"][1][g] for item in block], step) for g in block[0]["w"][1]}
        average = weighted(groups, rules, step)
        topics.append({"name": name, "questions": [item["w"][0]["question"] for item in block], "groups": groups,
                       "average": average})
        scored.append((groups, average))
    total = payload["total"]
    total["groups"] = {g: column([groups[g] for groups, _ in scored], step) for g in total["groups"]}
    total["average"] = column([average for _, average in scored], step) if scored else dict(HIDDEN)
    for q, _, average in work:
        q["average"] = _published(average, q["question"] in loose, average=True) if three else average
    if three:
        for topic in topics:
            topic["groups"] = {g: _published(c) for g, c in topic["groups"].items()}
            topic["average"] = _published(topic["average"], True, average=True)
        total["groups"] = {g: _published(c) for g, c in total["groups"].items()}
        total["average"] = _published(total["average"], True, average=True)
    return {**payload, "topics": topics, "scoring": rules.stored()}


def of_report(payload) -> Rules | None:
    """The rules a stored report was made with; None = the older formula."""
    return rules_of(payload.get("scoring")) if isinstance(payload, Mapping) else None


def total_average(payload) -> Mapping | None:
    """The stored total of one report (a cell). The only way a screen gets a total."""
    total = payload.get("total") if isinstance(payload, Mapping) else None
    return total.get("average") if isinstance(total, Mapping) else None


def topics(payload, questions: Sequence[Mapping[str, Any]]) -> list[tuple[str, str | None, Mapping | None]]:
    """[(title, competency, stored score cell)] of a formula 2 report in the order of the form: its topics, then the
    questions without one. `questions` = [{"question_id", "text", "competency"}]."""
    stored = {t["name"].casefold(): t["average"] for t in payload.get("topics", [])}
    by_id = {q.get("question"): q for q in payload.get("questions", [])}
    out = []
    for name, block in competency.arrange(questions):
        if name:
            out.append((name, name, stored.get(name.casefold())))
        else:
            out += [(q["text"], None, by_id.get(q["question_id"], {}).get("average")) for q in block]
    return out


def level(value: float, rules: Rules) -> str:
    return "high" if value >= rules.high else "medium" if value >= rules.medium else "low"
