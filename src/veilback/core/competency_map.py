"""Renamed competencies: «old name -> new name», kept by HR (migration 0170). Pure logic, no I/O.

A link says that two names of different cycles mean the same competency. It changes no score and no report: only the
comparison of two cycles reads it. Links may follow each other (A -> B, later B -> C): every name is read as the end
of its chain, on both sides of a comparison, so A of one cycle meets B of another and C of a third."""
from __future__ import annotations

from typing import Iterable, Mapping, Sequence
from urllib.parse import urlsplit


def clean(name: str | None) -> str:
    return " ".join((name or "").split())


def key(name: str | None) -> str:
    """Names are the same without case and extra spaces, as everywhere else (core/competency.py)."""
    return clean(name).casefold()


def end(links: Mapping[str, str], start: str) -> str:
    """The end of the chain of a key. In a circle (the database refuses one) the name stays itself: joined with
    nothing is the safe answer."""
    seen, at = {start}, start
    while at in links:
        at = links[at]
        if at in seen:
            return start
        seen.add(at)
    return at


def refusal(links: Mapping[str, str], known: Iterable[str], old: str, new: str) -> str | None:
    """Why this link cannot be added, or None. `links` = {old key: new key} in force, `known` = the keys of the names
    that some form uses. 'unknown' (one of the two is in no form: the chain would lead nowhere), 'same', 'taken' (the
    old name has a link already), 'circle' (following the links would come back to the old name)."""
    old, new, known = key(old), key(new), set(known)
    if old not in known or new not in known:
        return "unknown"
    if old == new:
        return "same"
    if old in links:
        return "taken"
    if end(links, new) == old:
        return "circle"
    return None


def notes(links: Mapping[str, str], forms: Sequence[Iterable[str]], old: str) -> dict:
    """What HR should know about the link of the key `old`: {"end": key, "nowhere": the end is in no form any more
    (a draft was deleted), "together": some form has two names that now mean the same, so they are not compared}."""
    last = end(links, old)
    forms = [set(f) for f in forms]
    return {"end": last, "nowhere": not any(last in f for f in forms),
            "together": any(old in f and sum(end(links, k) == last for k in f) > 1 for f in forms)}


def https_url(value: str) -> str | None:
    """The address of a material as it is kept, or None: https only, with a host, no name or password in it, no spaces
    or control characters. The server never opens it."""
    value = (value or "").strip()
    if len(value) > 500 or any(c.isspace() or not c.isprintable() or c == "\\" for c in value):
        return None
    try:
        parts = urlsplit(value)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return None
    if parts.scheme != "https" or not host or "@" in parts.netloc or not value.startswith("https://"):
        return None
    return value
