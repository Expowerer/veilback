"""Aggregation of one 360-degree report from decrypted answers (RULES section A).

Pure logic, no I/O. The output carries no reviewer identifier, ballot id,
submission time or input order: answers are reduced to per-question per-group figures.
"""

from __future__ import annotations

import secrets
import statistics
from fractions import Fraction
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Collection, Iterable, Mapping, Sequence

from veilback.core.rounding import round_half_up

GROUPS: tuple[str, ...] = ("self", "manager", "peer", "report")  # A7 fixed group order
SECOND = "manager2"  # the second manager: a group of one, present only in a report of a person who has one
ALL_GROUPS: tuple[str, ...] = ("self", "manager", SECOND, "peer", "report")
MANAGERS: tuple[str, ...] = ("manager", SECOND)
BAND_MIN_N = 5  # A4: agreement band only from this n
BAND_MIXED_FROM = 0.8  # A4: SD < 0.8 -> "agree"
BAND_SPLIT_FROM = 1.3  # A4: SD >= 1.3 -> "split"; between -> "mixed"
MIN_K = 3  # A1
SMALL_GROUPS: tuple[str, ...] = ("peer", "report")  # the groups the switch `small_groups` shows from one answer
TOTAL_ID = "TOTAL"


@dataclass(frozen=True)
class Answer:
    role: str
    question_id: str
    score: int | None = None
    comment: str | None = None


@dataclass(frozen=True)
class Cell:
    shown: bool
    mean: float | None = None
    n: int | None = None
    band: str | None = None  # A4: "agree" | "mixed" | "split", only for groups with n >= 5
    asked: bool = True  # False: the question was not put to this group (always hidden)
    exact: Fraction | None = None  # the unrounded mean of a shown cell (formula 3); never stored or shown as it is


HIDDEN = Cell(shown=False)
NOT_ASKED = Cell(shown=False, asked=False)


@dataclass(frozen=True)
class QuestionResult:
    question_id: str
    groups: dict[str, Cell]
    average: Cell  # pooled over shown groups only, self excluded (A2)
    comments: dict[str, tuple[str, ...]] = field(default_factory=dict)  # shown groups only (A6)
    open: bool = False  # an open question: comments only, no figures


@dataclass(frozen=True)
class Report:
    questions: tuple[QuestionResult, ...]
    total: QuestionResult  # A8: built only from shown cells


def _cell(scores: list[int], is_shown: bool, places: int = 1) -> Cell:
    if not is_shown or not scores:
        return HIDDEN
    band = None
    if len(scores) >= BAND_MIN_N:
        sd = statistics.stdev(scores)  # unrounded; never leaves this function
        band = "agree" if sd < BAND_MIXED_FROM else ("mixed" if sd < BAND_SPLIT_FROM else "split")
    return Cell(True, round_half_up(sum(scores) / len(scores), places), len(scores), band,
                exact=Fraction(sum(scores), len(scores)))


def _is_single(group: str, manager_count: int) -> bool:
    # A3: self, and a lone assigned manager, are labelled single answers
    return group in ("self", SECOND) or (group == "manager" and manager_count == 1)


def _group_shown(group: str, n: int, k: int, manager_count: int) -> bool:
    if n == 0:
        return False
    if _is_single(group, manager_count):
        return True  # A3: A1 does not apply
    return n >= k  # A1 (also 2+ assigned managers, regardless of blanks)


def normalize_comment(text: str) -> str:
    """A6: NFKC, drop format chars (Cf), collapse whitespace runs, trim. May return ''."""
    text = unicodedata.normalize("NFKC", text)
    text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return " ".join(text.split())


# Fillers people type into a required or unwanted comment field. A closed list: only a comment that is nothing but one of
# these (or has no letter or digit at all) is dropped, so «все ок, але бракує тестів» stays.
EMPTY_COMMENTS = frozenset((
    "ок", "ok", "окей", "okay", "все ок", "все ok", "всё ок", "всё ok", "все окей", "все добре", "все гаразд", "все норм",
    "норм", "немає", "нема", "нет", "n/a", "н/д", "none",
))


def is_empty_comment(text: str) -> bool:
    """B4: a normalized comment that says nothing; it is not shown and counts as no comment."""
    words = " ".join(text.casefold().split()).strip(" .,;:!?)(-–—+«»\"'…")
    return words in EMPTY_COMMENTS or not any(c.isalnum() for c in text)


def aggregate_report(
    answers: Iterable[Answer],
    *,
    questions: Sequence[str],
    k: int,
    manager_count: int,
    rng: Any = None,
    reissues: Mapping[str, int] | None = None,
    allow_comments: bool = True,
    question_roles: Mapping[str, Collection[str]] | None = None,
    unscored: Collection[str] = (),
    second_manager: bool = False,
    places: int = 1,
    small: bool = False,
    firm: Collection[str] = (),
) -> Report:
    """Aggregate one reviewee's answers. `questions` gives the form order (A7).

    `reissues` maps a role to r, the L5 re-issues for this reviewee (absent = 0): A1 shows a group from k + r answers,
    and the manager input-error bound is manager_count + r.

    `question_roles` maps a question id to the roles it is asked to (absent id or None = all roles). A cell of a
    group that was not asked is NOT_ASKED; an answer from such a group is an input error.

    `unscored` = the ids of the open questions: a score sent for one is dropped, it enters no average and no total,
    and a group's comments are shown from k + r written comments (self and a lone manager: from one, A3).

    `allow_comments` False (a cycle with free text off) refuses any answer that carries comment text.

    `second_manager` True: the person has a second manager, a group of its own (`manager2`), asked whatever the manager
    is asked and treated as a lone manager is: a labelled single answer, never hidden by the threshold.

    `places` = the decimals of a question's figures (2 for a cycle with score rules, whose averages and total
    core/scoring.py then makes from the shown figures; the ones made here are the older formula's).

    `small` (switch `small_groups`): the SCORES of colleagues and direct reports are shown and counted from one answer.
    Comments keep k + r, on a scored and on an open question alike.
    `firm` = the roles of this reviewee that `small` does not apply to (a form of the group was cancelled).

    `manager_count` is the number of ASSIGNED managers from the cycle setup (A3), never
    derived from the answers. `rng` needs `.shuffle(list)`; default is
    `secrets.SystemRandom()` (A6).
    """
    if isinstance(k, bool) or not isinstance(k, int) or k < MIN_K:
        raise ValueError(f"k must be an int >= {MIN_K}")
    if isinstance(manager_count, bool) or not isinstance(manager_count, int) or manager_count < 0:
        raise ValueError("manager_count must be an int >= 0")
    r = reissues or {}
    qset = set(questions)
    if len(qset) != len(questions):
        raise ValueError("duplicate question ids")
    rng = rng if rng is not None else secrets.SystemRandom()
    groups_here = ALL_GROUPS if second_manager else GROUPS
    asked = {q: GROUPS if question_roles is None else question_roles.get(q, GROUPS) for q in questions}
    if second_manager:
        asked = {q: (*roles, SECOND) if "manager" in roles else roles for q, roles in asked.items()}

    scores: dict[tuple[str, str], list[int]] = {}
    comments: dict[tuple[str, str], list[str]] = {}
    self_seen: set[tuple[str, str]] = set()
    manager_rows: dict[tuple[str, str], int] = {}
    for a in answers:
        if a.role not in groups_here:
            raise ValueError(f"unknown role {a.role!r}")
        if a.question_id not in qset:
            raise ValueError(f"unknown question {a.question_id!r}")
        if a.role not in asked[a.question_id]:
            raise ValueError(f"question {a.question_id!r} was not asked to role {a.role!r}")
        key = (a.question_id, a.role)
        if a.role == "self":  # A3: at most one self answer per question
            if key in self_seen:
                raise ValueError(f"more than one self answer for question {a.question_id!r}")
            self_seen.add(key)
        if a.role in MANAGERS:  # A3: more answers than assigned managers is an input error
            seen = (a.question_id, a.role)
            manager_rows[seen] = manager_rows.get(seen, 0) + 1
            if manager_rows[seen] > (manager_count if a.role == "manager" else 1) + r.get(a.role, 0):
                raise ValueError(f"more manager answers than assigned managers for {a.question_id!r}")
        if a.score is not None and a.question_id not in unscored:  # A5: blank dropped
            if type(a.score) is not int or not 1 <= a.score <= 5:  # A4: ints only, no 4.0/True
                raise ValueError("score must be an int 1-5 or None")
            scores.setdefault(key, []).append(a.score)
        if a.comment is not None:
            text = normalize_comment(a.comment)  # A6
            if text and not allow_comments:  # free text is off for this cycle: no comment may arrive at all
                raise ValueError("comment text in a cycle without free text")
            if text and not is_empty_comment(text):
                comments.setdefault(key, []).append(text)

    results: list[QuestionResult] = []
    raw_group: dict[str, list[float]] = {g: [] for g in groups_here}  # unrounded means: rounded once, at the Total
    raw_avg: list[float] = []
    for qid in questions:
        cells: dict[str, Cell] = {}
        pooled: list[int] = []
        shown_comments: dict[str, tuple[str, ...]] = {}
        if qid in unscored:
            for g in groups_here:
                cs = sorted(comments.get((qid, g), []))
                if g not in asked[qid]:
                    cells[g] = NOT_ASKED
                elif cs and (_is_single(g, manager_count) or len(cs) >= k + r.get(g, 0)):
                    rng.shuffle(cs)
                    shown_comments[g] = tuple(cs)
                    cells[g] = Cell(True, n=len(cs))
                else:
                    cells[g] = HIDDEN
            results.append(QuestionResult(qid, cells, HIDDEN, shown_comments, open=True))
            continue
        for g in groups_here:
            if g not in asked[qid]:
                cells[g] = NOT_ASKED
                continue
            s = scores.get((qid, g), [])
            full = _group_shown(g, len(s), k + r.get(g, 0), manager_count)  # A1: k + r
            shown = full or (small and g in SMALL_GROUPS and g not in firm and bool(s))
            cells[g] = _cell(s, shown, places)
            if shown:
                raw_group[g].append(sum(s) / len(s))
                if g != "self":  # A2: the overall excludes self
                    pooled.extend(s)
            cs = comments.get((qid, g))
            # A6: comments of a hidden group are hidden. A labelled single answer's comment
            # is shown even when its score is blank (A3); other groups need a shown cell.
            if cs and (full or _is_single(g, manager_count)):
                cs = sorted(cs)  # canonical start so output does not depend on input order
                rng.shuffle(cs)
                shown_comments[g] = tuple(cs)
        if pooled:
            raw_avg.append(sum(pooled) / len(pooled))
        others = any(g != "self" for g in asked[qid])  # a self-only question has no average to hide
        avg = Cell(True, round_half_up(sum(pooled) / len(pooled))) if pooled else (HIDDEN if others else NOT_ASKED)  # A4: mean only
        results.append(QuestionResult(qid, cells, avg, shown_comments))

    total_cells: dict[str, Cell] = {}
    for g in groups_here:
        means = raw_group[g]
        total_cells[g] = Cell(True, round_half_up(sum(means) / len(means))) if means else HIDDEN
    total_avg = Cell(True, round_half_up(sum(raw_avg) / len(raw_avg))) if raw_avg else HIDDEN
    return Report(tuple(results), QuestionResult(TOTAL_ID, total_cells, total_avg))
