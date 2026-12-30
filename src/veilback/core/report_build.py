"""Group decrypted submissions per reviewee and build the reports (RULES J3/J4/J5/J6/J8 bookkeeping).

Pure logic, no I/O. Decryption happens in the job; here a submission is
(target_commit, plaintext or None). None = it could not be decrypted. The target (reviewee, role) is read from the
plaintext and proven by the commitment. Nothing about a rejected submission's content is kept: only the count.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Collection, Iterable, Mapping, Sequence

from veilback.core.aggregate import Answer, Cell, QuestionResult, Report, aggregate_report, SMALL_GROUPS
from veilback.core import comment_summary, scoring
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
    # reviewee -> competency key -> one text per author, only where enough people wrote; never stored (ai_summary)
    summary_texts: dict[str, dict[str, list[str]]] = field(default_factory=dict, repr=False)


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


def _two_decimals(payload: dict[str, Any]) -> dict[str, Any]:
    """Marks every question figure as one of two decimals: a screen shows it as it was made."""
    for q in payload["questions"]:
        for cell in q["groups"].values():
            if "mean" in cell:
                cell["places"] = scoring.PLACES
    return payload


def report_payload(report: Report) -> dict[str, Any]:
    """JSON-ready report: carries figures and shuffled comments only (A7 order kept)."""
    return {"questions": [_question(q) for q in report.questions], "total": _question(report.total)}


def scored_payload(made: Report, rules: scoring.Rules | None,
                   competencies: Mapping[str, str | None] | None = None) -> dict[str, Any]:
    """One aggregated report as it is stored: its payload and, with score rules, the scores on top."""
    payload = report_payload(made)
    if rules is None:
        return payload
    exact = {q.question_id: {g: c.exact for g, c in q.groups.items() if c.shown} for q in made.questions}
    return scoring.add_scores(_two_decimals(payload), competencies or {}, rules, exact)


def mark_small_groups(payload: dict[str, Any]) -> None:
    """A report of a cycle with `small_groups`: no number of colleagues or direct reports who answered stays in it, and
    a group of theirs without a figure is one where nobody answered, not one hidden for being small."""
    payload["small_groups"] = True
    scored = [q for q in payload["questions"] if not q.get("open")]
    for block in [*scored, payload.get("total") or {}, *(payload.get("topics") or [])]:
        for group, cell in (block.get("groups") or {}).items():
            if group not in SMALL_GROUPS:
                continue
            cell.pop("n", None)
            cell.pop("band", None)  # a band says «five or more answered»
            if cell.get("shown") is False and cell.get("asked") is not False and not cell.get("none"):
                cell["silent"] = True
    for q in payload["questions"]:
        for group in SMALL_GROUPS:
            (q.get("groups") or {}).get(group, {}).pop("n", None)


def strip_touched_groups(payload: dict[str, Any], roles: Collection[str]) -> None:
    """Switch `form_changes`: a group with a cancelled form keeps no number of answers and no word for why it has no
    figure. Forms given out minus the cancelled one, set beside the number, would say whether that person answered."""
    for block in [*payload["questions"], payload.get("total") or {}, *(payload.get("topics") or [])]:
        for group, cell in (block.get("groups") or {}).items():
            if group in roles:
                for key in ("n", "band", "silent"):
                    cell.pop(key, None)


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
    rules: scoring.Rules | None = None,
    competencies: Mapping[str, str | None] | None = None,
    summary_questions: Mapping[str, str] | None = None,
    summary_extra: Mapping[str, int] | None = None,
    signed_comments: bool = False,
    small_groups: bool = False,
    cancelled: Mapping[tuple[str, str], int] | None = None,
) -> BuildResult:
    """J3 + J6 + J8 + J4. `questions` is the cycle form's order; `manager_counts` maps reviewee to the number of
    ASSIGNED managers (a reviewee not in the map has none); `assigned` maps (reviewee, role) to the assigned count and
    `reissues` maps (reviewee, role) to r, the L5 re-issues (absent = 0): J6 stops above assigned + r, A1 shows a
    group from k + r answers. `outside` maps reviewee to the outside reviewers among the assigned peers (F4): the peer
    group is shown from that many answers more (J6 is unchanged). `late` maps (reviewee lower-case, role) to the
    reviewers added after launch (0087): the group is shown from that many answers more (J6 is unchanged, their rows are in
    `assigned`). Raises ConflictingAnswers (J6/J8) and ValueError from `aggregate_report`
    on an input error (A3); the job turns both into a full rollback.
    `question_roles` maps a question id to the roles it is asked to (None = all).
    `rules` = the score rules the cycle stored at launch (None = an older cycle, the older formula); `competencies` maps
    a question id to its competency.
    `small_groups`: the cycle's switch (see `aggregate_report`); the payload says so and holds no count of them.
    `cancelled` = a cycle with `form_changes` (None = without): (reviewee lower-case, role) -> forms cancelled or
    colleagues removed after the launch. Such a group never gets the small-groups rule: who is left to answer was chosen
    after the launch, so it is shown from k + r answers again. It keeps no number of answers, its cancelled forms do not
    count as given out for a summary, and the person has a report even when nobody answered (else «a report exists»
    would say that the one form left was sent).
    `summary_questions` (core/comment_summary.collected) = a cycle with comment summaries: no comment reaches a report
    payload, and the texts of the competencies with enough authors come back in `summary_texts`. `summary_extra` maps a
    reviewee (lower case) to the people asked both as peer and direct report."""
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
    submissions_of: dict[str, list[ParsedAnswer]] = {}
    for p in kept:
        submissions_of.setdefault(p.reviewee, []).append(p)
        by_reviewee.setdefault(p.reviewee, []).extend(
            p.answers if summary_questions is None else [replace(a, comment=None) for a in p.answers])
    def raised(reviewee: str) -> dict[str, int]:
        """What each group of `reviewee` needs on top of k (A1)."""
        who_low = reviewee.lower()
        extra = {role: n for (who, role), n in (reissues or {}).items() if who.lower() == who_low}
        for (who, role), n in (late or {}).items():
            if who.lower() == who_low:
                extra[role] = extra.get(role, 0) + n
        extra["peer"] = extra.get("peer", 0) + (outside or {}).get(reviewee.lower(), 0)
        return extra

    touched: dict[str, set[str]] = {}
    for who, role in cancelled or {}:
        touched.setdefault(who.lower(), set()).add(role)
    answered = {reviewee.lower() for reviewee in by_reviewee}
    for reviewee, _ in sorted(assigned):
        if reviewee.lower() in touched and reviewee.lower() not in answered:
            by_reviewee[reviewee] = []
            answered.add(reviewee.lower())

    reports = {
        reviewee: scored_payload(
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
                places=1 if rules is None else scoring.PLACES,
                small=small_groups,
                firm=touched.get(reviewee.lower(), ()),
            ),
            rules, competencies,
        )
        for reviewee in sorted(by_reviewee)
    }
    if small_groups:
        for payload in reports.values():
            mark_small_groups(payload)
            if cancelled is not None:
                payload["firm_groups"] = True  # said for every report of the cycle: it names nobody
    for reviewee, payload in reports.items():
        strip_touched_groups(payload, touched.get(reviewee.lower(), ()))
    summary_texts: dict[str, dict[str, list[str]]] = {}
    for reviewee, found in (submissions_of.items() if summary_questions is not None else ()):
        need = comment_summary.needed(k, (summary_extra or {}).get(reviewee.lower(), 0) + sum(
            n for (who, role), n in (reissues or {}).items()
            if who.lower() == reviewee.lower() and role in comment_summary.SOURCE_ROLES))
        given = sum(assigned.get((reviewee, role), 0) - (cancelled or {}).get((reviewee.lower(), role), 0)
                    for role in comment_summary.SOURCE_ROLES)
        enough = comment_summary.eligible(comment_summary.texts_per_author(found, summary_questions), need, given)
        if enough:
            summary_texts[reviewee] = enough
    for reviewee, found in (submissions_of.items() if signed_comments and summary_questions is not None else ()):
        signed = comment_summary.signed_texts(found, summary_questions, {
            role: n for (who, role), n in assigned.items() if who == reviewee})
        if signed and reviewee in reports:
            reports[reviewee]["signed_comments"] = signed
    return BuildResult(reports, received, rejected, superseded, summary_texts)
