"""Picks a recommendation from the library HR approved (migration 0160) for one topic of a 360 report. Pure logic, no I/O.

Only figures the report SHOWS go in. A hidden group is dropped before anything is compared, so neither the choice nor
the «nothing fits» mark can tell a reader anything about it: a topic that is low only because of a hidden group is
answered exactly as if nobody in particular had scored low."""
from __future__ import annotations

from typing import Any, Mapping, NamedTuple, Sequence

from veilback.core.rounding import round_half_up

LOWEST, LOW_MAX = 1.0, 3.0  # a topic (and a group) scored low: 3.0 or lower
PERSON_ROLES = ("any", "employee", "manager")
LOW_GROUPS = ("any", "manager", "peer", "report")
STATES = ("draft", "approved", "retired")
MAX_COMPETENCY, MAX_LINES, MAX_LINE = 100, 6, 300  # one line of a text = one action

NOT_NEEDED, NO_MATCH, FOUND = "not_needed", "no_match", "found"


class Suggestion(NamedTuple):
    """`status`: NOT_NEEDED (the topic is not low, or its score is hidden), NO_MATCH (low, but no approved text fits:
    nothing is put in and HR is told) or FOUND, then `item` is the library row."""
    status: str
    item: Mapping[str, Any] | None = None


def topic_key(name: str | None) -> str:
    """Competency names are the same whatever their case and spaces, as in core/competency.py."""
    return " ".join((name or "").split()).casefold()


def _figure(value) -> float | None:
    return None if value is None or isinstance(value, bool) or not isinstance(value, (int, float)) else float(value)


def low_groups(cells: Mapping[str, Mapping[str, Any]]) -> dict[str, float]:
    """{who: lowest shown figure} of the groups that visibly scored the topic low. `cells` = the topic's row as the
    report shows it (role -> {"shown": bool, "mean": float}). Self-review is nobody else's opinion and is left out;
    the second manager counts as a manager."""
    out: dict[str, float] = {}
    for role, cell in cells.items():
        who = "manager" if role == "manager2" else role
        mean = _figure(cell.get("mean")) if cell.get("shown") is True else None
        if who in LOW_GROUPS[1:] and mean is not None and mean <= LOW_MAX:
            out[who] = min(mean, out.get(who, mean))
    return out


def suggest(library: Sequence[Mapping[str, Any]], competency: str | None, score: float | None, person_role: str,
            cells: Mapping[str, Mapping[str, Any]]) -> Suggestion:
    """The best approved text for one topic. `score` = the topic's figure as the report shows it (None = hidden);
    `person_role` = "employee" or "manager" (has direct reports); `library` = rows of `recommendation`.

    Every condition of a text must hold; "any" always holds. Of several, the one that says most about this person wins:
    a text for the role before one for any role, then a text for a group that scored low before one for anybody (the
    lowest group first), then the narrower score range, then the one approved last."""
    score = _figure(score)
    if score is None or score > LOW_MAX:
        return Suggestion(NOT_NEEDED)
    topic, place, low = topic_key(competency), round_half_up(score), low_groups(cells)
    fits = [r for r in library if r["state"] == "approved" and topic and topic_key(r["competency"]) == topic
            and float(r["score_from"]) <= place <= float(r["score_to"])
            and r["person_role"] in ("any", person_role) and (r["low_group"] == "any" or r["low_group"] in low)]
    if not fits:
        return Suggestion(NO_MATCH)

    def rank(r):
        return (r["person_role"] == "any", r["low_group"] == "any", low.get(r["low_group"], 0.0),
                float(r["score_to"]) - float(r["score_from"]), -r["approved_at"].timestamp(), str(r["id"]))

    return Suggestion(FOUND, min(fits, key=rank))


def text_of(item: Mapping[str, Any], language: str) -> str:
    """The words in the reader's language; Ukrainian when there is no English text."""
    return item["text_en"] if language == "en" and item["text_en"] else item["text_uk"]


class BadText(ValueError):
    """`field` = the form field that cannot be saved."""

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


def _text(value, field, required):
    lines = [" ".join(x.split()) for x in str(value or "").splitlines() if x.strip()]
    if (required and not lines) or len(lines) > MAX_LINES or any(len(x) > MAX_LINE for x in lines):
        raise BadText(field)
    return "\n".join(lines)


def _score(value, field):
    try:
        number = float(str(value or "").strip().replace(",", "."))
    except ValueError:
        raise BadText(field) from None
    if not LOWEST <= number <= LOW_MAX or round(number, 1) != number:
        raise BadText(field)
    return number


def parse(form: Mapping[str, Any]) -> dict:
    """The posted form -> the columns to store; BadText for the first wrong field."""
    competency = " ".join(str(form.get("competency") or "").split())
    if not 1 <= len(competency) <= MAX_COMPETENCY:
        raise BadText("competency")
    low, high = _score(form.get("score_from"), "score_from"), _score(form.get("score_to"), "score_to")
    if low > high:
        raise BadText("score_to")
    for field, allowed in (("person_role", PERSON_ROLES), ("low_group", LOW_GROUPS)):
        if form.get(field) not in allowed:
            raise BadText(field)
    return {"competency": competency, "score_from": low, "score_to": high, "person_role": form["person_role"],
            "low_group": form["low_group"], "text_uk": _text(form.get("text_uk"), "text_uk", True),
            "text_en": _text(form.get("text_en"), "text_en", False)}
