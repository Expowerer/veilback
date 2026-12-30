"""One summary of the written comments per competency (cycles launched with `owner_rules` and free text). Pure logic.

A summary is made of the texts of peers and direct reports together, only when enough DIFFERENT people wrote and more
forms were given out than that, so that a summary never says that everybody wrote; the self
review and the managers are neither counted nor read. In such a cycle no single comment ever reaches a report.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from veilback.core.aggregate import is_empty_comment, normalize_comment

MIN_AUTHORS = 3
SOURCE_ROLES = ("peer", "report")
MIN_WORDS = 5  # an author counts only with one text at least this long


def on(cycle: Mapping[str, Any]) -> bool:
    """A launched cycle whose comments become summaries (the settings are locked at the launch)."""
    return bool(cycle.get("owner_rules") and cycle.get("free_text"))


def key(name: str | None) -> str:
    """How a competency is matched: without case and extra spaces, as core/competency.py does."""
    return " ".join((name or "").split()).casefold()


def collected(questions: Iterable[tuple[str, str | None, bool]]) -> dict[str, str]:
    """question id -> competency key, for the questions whose text counts. `questions` = (id, competency, scored). A
    competency is summarised beside its scores, so it needs a scale question; a question without one is not read."""
    rows = [(qid, key(name), scored) for qid, name, scored in questions]
    with_scale = {k for _, k, scored in rows if k and scored}
    return {qid: k for qid, k, _ in rows if k in with_scale}


def needed(k: int, extra: int = 0) -> int:
    """Authors a summary needs: 3 (or the cycle's higher threshold), plus one for each way the same person could have
    sent two answers (a ballot issued again, one person asked in both groups)."""
    return max(MIN_AUTHORS, k) + max(0, extra)


def texts_per_author(answers: Iterable[Any], questions: Mapping[str, str]) -> dict[str, list[str]]:
    """competency key -> one text for each author who wrote something there. `answers` = the parsed submissions of ONE
    reviewee, one per author. Several texts of one author are one entry; a text without any letter is no text. An author
    none of whose texts on the competency has MIN_WORDS words is neither counted nor sent."""
    out: dict[str, list[str]] = {}
    for submission in answers:
        if submission.role not in SOURCE_ROLES:
            continue
        own: dict[str, list[str]] = {}
        long_enough: set[str] = set()
        for a in submission.answers:
            where = questions.get(a.question_id)
            text = normalize_comment(a.comment or "")
            if where and any(c.isalpha() for c in text) and not is_empty_comment(text):
                own.setdefault(where, []).append(text)
                if sum(any(c.isalpha() for c in word) for word in text.split()) >= MIN_WORDS:
                    long_enough.add(where)
        for where, parts in own.items():
            if where not in long_enough:
                continue
            out.setdefault(where, []).append("\n".join(parts))
    return out


def signed_texts(answers: Iterable[Any], questions: Mapping[str, str],
                 assigned: Mapping[str, int]) -> dict[str, dict[str, str]]:
    """competency key -> role -> what the one manager of that role wrote there, as written: a manager is not anonymous.
    A role held by more than one person is not taken. `assigned` = role -> forms given out."""
    out: dict[str, dict[str, list[str]]] = {}
    for submission in answers:
        if submission.role not in ("manager", "manager2") or assigned.get(submission.role) != 1:
            continue
        for a in submission.answers:
            where = questions.get(a.question_id)
            text = normalize_comment(a.comment or "")
            if where and any(c.isalpha() for c in text) and not is_empty_comment(text):
                out.setdefault(where, {}).setdefault(submission.role, []).append(text)
    return {where: {role: "\n".join(parts) for role, parts in roles.items()} for where, roles in out.items()}


def eligible(texts: Mapping[str, list[str]], need: int, given: int) -> dict[str, list[str]]:
    """`given` = peer and direct report forms given out about the person, together: at least one more than `need`."""
    if given <= need:
        return {}
    return {where: list(found) for where, found in texts.items() if len(found) >= need}
