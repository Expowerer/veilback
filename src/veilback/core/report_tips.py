"""The recommendations of one report (migration 0165): which topics need one, what HR and the manager have in the form,
what a reader sees. Pure logic, no I/O. The stored value is a list of {"key", "title", "text"}: the report's own copy of the
words. An empty text = somebody decided that this topic has none, so the library is not asked again."""
from __future__ import annotations

from typing import Mapping, Sequence

from veilback.core import report_check, tip_library

MAX_TEXT = 2000
GENERAL = "general"  # a text about the person, not about one topic
DRAFT, NO_MATCH, SAVED, EMPTY = "draft", "no_match", "saved", "empty"


def _as_shown(cells) -> dict:
    """The groups' figures as the reader sees them (one decimal), like the score of the topic itself."""
    return {g: {"shown": True, "mean": float(c["text"])} for g, c in cells.items() if c.get("shown") is True and "text" in c}


def low(view) -> list[dict]:
    """The topics with a score of 3.0 or lower, each once: a competency by its name, a question without one by its text."""
    out = {}
    for competency, title, row in report_check.low_rows(view):
        key = "c:" + tip_library.topic_key(competency) if competency else "q:" + row["text"]
        out.setdefault(key, {"key": key, "title": title, "competency": competency, "score": row["average"]["text"],
                             "cells": _as_shown(row["cells"])})
    return list(out.values())


def fields(view, stored: Sequence[Mapping] | None, library=None, person_role="employee", language="uk") -> list[dict]:
    """What the form holds, in the order of the report: the low topics, whatever else is stored, the general text.
    `library` = the approved texts (HR), None = no drafts are offered (the manager). `known`: an empty field posted back
    means «no text here»; without it (nothing was offered yet) an empty field stays open for a later text."""
    have = {e["key"]: e for e in stored or []}
    out = []
    for topic in low(view):
        entry = have.pop(topic["key"], None)
        text, state = (entry["text"], SAVED if entry["text"] else EMPTY) if entry else ("", NO_MATCH)
        if entry is None and library is not None:
            found = tip_library.suggest(library, topic["competency"], float(topic["score"]), person_role, topic["cells"])
            if found.status == tip_library.FOUND:
                text, state = tip_library.text_of(found.item, language), DRAFT
        out.append({"key": topic["key"], "title": topic["title"], "competency": topic["competency"], "score": topic["score"],
                    "text": text, "state": state, "known": state != NO_MATCH})
    general = have.pop(GENERAL, None)
    out += [{"key": e["key"], "title": e["title"], "competency": None, "score": None, "text": e["text"],
             "state": SAVED if e["text"] else EMPTY, "known": True} for e in have.values()]
    text = general["text"] if general else ""
    out.append({"key": GENERAL, "title": "", "competency": None, "score": None, "text": text,
                "state": SAVED if text else EMPTY, "known": False})
    return out


def clean(text) -> str:
    """Raises ValueError when it is too long."""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if len(text) > MAX_TEXT:
        raise ValueError("the recommendation is too long")
    return text


def posted(form: Sequence[Mapping], stored: Sequence[Mapping] | None, keys: Sequence[str], texts: Sequence[str],
           known: Sequence[str]) -> list[dict]:
    """The entries to store. `form` = `fields` of now, `known` = the keys whose text was on the writer's screen. A field that
    was not posted keeps what is stored. KeyError: a topic this report does not have. ValueError: too long."""
    if len(keys) != len(texts) or len(set(keys)) != len(keys):
        raise KeyError("fields")
    allowed, have, typed = {f["key"] for f in form}, {e["key"]: e for e in stored or []}, dict(zip(keys, texts))
    if not allowed >= set(keys):
        raise KeyError("topic")
    out = []
    for field in form:
        key = field["key"]
        if key not in typed:
            if key in have:
                out.append(dict(have[key]))
            continue
        text = clean(typed[key])
        if text or (key in known and key != GENERAL):
            out.append({"key": key, "title": field["title"], "text": text})
    return out


def shown(stored: Sequence[Mapping] | None) -> list[dict]:
    """What the report itself shows: only topics with a text, one line = one action."""
    return [{"title": e["title"], "lines": [x.strip() for x in e["text"].splitlines() if x.strip()]}
            for e in stored or [] if e["text"]]
