"""Group decrypted submissions per reviewee and build the reports (RULES J3/J4/J5/J6/J8 bookkeeping).

Pure logic, no I/O. Decryption happens in the job; here a submission is
(target_commit, plaintext or None). None = it could not be decrypted. The target (reviewee, role) is read from the
plaintext and proven by the commitment. Nothing about a rejected submission's content is kept: only the count.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Collection, Iterable, Mapping, Sequence

from veilback.core.aggregate import Answer, Cell, QuestionResult, Report, aggregate_report
from veilback.core.answer_schema import AnswerSchemaError, ParsedAnswer, parse_answer


class ConflictingAnswers(ValueError):
    """J6/J8: more answers than assigned, or two answers with the same highest attempt. Fixed message, no person."""

    def __init__(self) -> None:
        super().__init__("conflicting answers")


@dataclass(frozen=True)
class BuildResult:
    reports: dict[str, dict[str, Any]]  # reviewee -> JSON-ready payload, sorted by reviewee
    received: int  # every answer seen (superseded J8 rows included; earlier versions of a changed answer not)
    rejected: int  # failed decryption, the J3 schema or the commitment
    superseded: int = 0  # submissions that were an earlier (or replayed) version of a changed answer


def _cell(c: Cell) -> dict[str, Any]:
    if not c.shown:
        # A1: a hidden group says only "hidden"; a cell whose question was not asked also says that
        return {"shown": False} if c.asked else {"shown": False, "asked": False}
    out: dict[str, Any] = {"shown": True}
    if c.mean is not None:  # an open question's cell has a count and no figure
        out["mean"] = c.mean
    if c.n is not None:
        out["n"] = c.n
    if c.band is not None:
        out["band"] = c.band
    return out


def _question(q: QuestionResult) -> dict[str, Any]:
    return {
        "question": q.question_id,
        "groups": {g: _cell(c) for g, c in q.groups.items()},
        "average": _cell(q.average),
        "comments": {g: list(cs) for g, cs in q.comments.items()},
        **({"open": True} if q.open else {}),
    }


def report_payload(report: Report) -> dict[str, Any]:
    """JSON-ready report: carries figures and shuffled comments only (A7 order kept)."""
    return {"questions": [_question(q) for q in report.questions], "total": _question(report.total)}


def over_cap(stored: Mapping[tuple[str, str], int], assigned: Mapping[tuple[str, str], int],
             reissues: Mapping[tuple[str, str], int] | None = None) -> bool:
    """J6: True when any reviewee x role has more answers than assigned participants + r (`reissues`: the pair's L5
    re-issues, absent = 0; a pair with no assigned participant counts as 0). Yes/no only: the caller must not say
    which pair or how many."""
    r = reissues or {}
    return any(n > assigned.get(key, 0) + r.get((key[0].lower(), key[1]), 0) for key, n in stored.items())


def without_surplus(received: int, rejected: int, spent: int) -> tuple[int, int]:
    """(received, rejected) with no more than one unreadable record per spent permit. One permit can send many versions
    of one answer; an unreadable one cannot be tied to its ballot, so it arrives as an extra rejected record. Counted,
    a single respondent could stop the whole cycle (J7). Records beyond one per permit (`received` has the readable
    earlier versions taken out already) are taken off the rejected ones, never below 0."""
    drop = min(rejected, max(0, received - spent))
    return received - drop, rejected - drop


def _keep_latest_version(parsed: list[ParsedAnswer]) -> tuple[list[ParsedAnswer], int]:
    """A changed answer arrives as one more submission with the same ballot id: only the highest version counts,
    whatever order the rows are read in. Returns (kept, number of superseded submissions). Two different answers under
    one ballot and version cannot come from the relay, so they are tampering."""
    latest: dict[bytes, ParsedAnswer] = {}
    kept: list[ParsedAnswer] = []
    superseded = 0
    for p in parsed:
        if p.ballot is None:
            kept.append(p)
            continue
        other = latest.get(p.ballot)
        if other is not None:
            superseded += 1
            if other.version == p.version and other.answers != p.answers:
                raise ConflictingAnswers()
        if other is None or p.version > other.version:
            latest[p.ballot] = p
    return kept + list(latest.values()), superseded


def _keep_highest_attempt(parsed: list[ParsedAnswer], manager_counts: Mapping[str, int]) -> list[ParsedAnswer]:
    """J8: self and a single assigned manager may hold two answers (re-issue); keep the highest attempt. A tie raises."""
    groups: dict[tuple[str, str], list[ParsedAnswer]] = {}
    rest: list[ParsedAnswer] = []
    for p in parsed:
        if p.role in ("self", "manager2") or (p.role == "manager" and manager_counts.get(p.reviewee, 0) == 1):
            groups.setdefault((p.reviewee, p.role), []).append(p)
        else:
            rest.append(p)
    for items in groups.values():
        top = max(p.attempt for p in items)
        best = [p for p in items if p.attempt == top]
        if len(best) > 1:
            raise ConflictingAnswers()
        rest.append(best[0])
    return rest


def build_reports(
    submissions: Iterable[tuple[bytes, bytes | None]],
    *,
    cycle_id: str,
    questions: Sequence[str],
    manager_counts: Mapping[str, int],
    assigned: Mapping[tuple[str, str], int],
    k: int,
    rng: Any = None,
    reissues: Mapping[tuple[str, str], int] | None = None,
    outside: Mapping[str, int] | None = None,
    free_text: bool = True,
    question_roles: Mapping[str, Collection[str]] | None = None,
    unscored: Collection[str] = (),
    late: Mapping[tuple[str, str], int] | None = None,
) -> BuildResult:
    """J3 + J6 + J8 + J4. `questions` is the cycle form's order; `manager_counts` maps reviewee to the number of
    ASSIGNED managers (a reviewee not in the map has none); `assigned` maps (reviewee, role) to the assigned count and
    `reissues` maps (reviewee, role) to r, the L5 re-issues (absent = 0): J6 stops above assigned + r, A1 shows a
    group from k + r answers. `outside` maps reviewee to the outside reviewers among the assigned peers (F4): the peer
    group is shown from that many answers more (J6 is unchanged). `late` maps (reviewee lower-case, role) to the
    reviewers added after launch (0087): the group is shown from that many answers more (J6 is unchanged, their rows are in
    `assigned`). Raises ConflictingAnswers (J6/J8) and ValueError from `aggregate_report`
    on an input error (A3); the job turns both into a full rollback.
    `question_roles` maps a question id to the roles it is asked to (None = all)."""
    parsed: list[ParsedAnswer] = []
    received = rejected = 0
    for commit, plaintext in submissions:
        received += 1
        try:
            if plaintext is None:
                raise AnswerSchemaError()
            parsed.append(parse_answer(plaintext, questions=questions, cycle_id=cycle_id, commit=commit,
                                       allow_comments=free_text,  # off: a comment-bearing answer counts as rejected
                                       question_roles=question_roles))
        except AnswerSchemaError:
            rejected += 1  # J3: counted, never aggregated, content not kept
    current, superseded = _keep_latest_version(parsed)
    received -= superseded  # published: answers, not versions of them
    kept = _keep_highest_attempt(current, manager_counts)
    counts: dict[tuple[str, str], int] = {}
    for p in kept:
        counts[(p.reviewee, p.role)] = counts.get((p.reviewee, p.role), 0) + 1
    if over_cap(counts, assigned, reissues):  # J6, after decryption
        raise ConflictingAnswers()
    by_reviewee: dict[str, list[Answer]] = {}
    for p in kept:
        by_reviewee.setdefault(p.reviewee, []).extend(p.answers)
    def raised(reviewee: str) -> dict[str, int]:
        """What each group of `reviewee` needs on top of k (A1)."""
        who_low = reviewee.lower()
        extra = {role: n for (who, role), n in (reissues or {}).items() if who.lower() == who_low}
        for (who, role), n in (late or {}).items():
            if who.lower() == who_low:
                extra[role] = extra.get(role, 0) + n
        extra["peer"] = extra.get("peer", 0) + (outside or {}).get(reviewee.lower(), 0)
        return extra

    reports = {
        reviewee: report_payload(
            aggregate_report(
                by_reviewee[reviewee],
                questions=questions,
                k=k,
                manager_count=manager_counts.get(reviewee, 0),
                rng=rng,
                reissues=raised(reviewee),
                allow_comments=free_text,
                question_roles=question_roles,
                unscored=unscored,
                second_manager=assigned.get((reviewee, "manager2"), 0) > 0,
            )
        )
        for reviewee in sorted(by_reviewee)
    }
    return BuildResult(reports, received, rejected, superseded)
