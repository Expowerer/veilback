"""Strict schema of a decrypted pulse answer, payload v1-pulse (design P10, P11, P20). Pure logic, no I/O.

Plaintext (UTF-8 JSON object, then only trailing spaces as padding):
    {"v": 1, "kind": "pulse", "salt": base64 of 32 bytes, "attempt": int 0-9,
     "answers": [{"q": str, "score": int | null}, ...], "seg": {} | {dimension: label}, "text": str | null}
The wave's frozen question set maps a code to its scale: nps11 (int 0-10) or agree5 (int 1-5). One answer per
question at most, blanks (null) allowed, no comments. `seg` is empty when the wave has no segment frame, and exactly one
label of the frame, under the frame's one dimension, when it has one. `text` is there only when the wave has an open
question (scale "text"): null or at most 500 characters. Anything else is refused with a
fixed message that never carries payload content. Separate from the 360 parser (answer_schema.py), which is untouched.
"""

from __future__ import annotations

import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any, Collection, Mapping

from veilback.core.answer_schema import target_commit

SCHEMA_VERSION = 1
KIND = "pulse"
MAX_PLAINTEXT_BYTES = 64 * 1024
SALT_BYTES = 32
MAX_ATTEMPT = 9
SEG_DIM = "department"  # the default dimension
SEG_DIMS = ("department", "location", "tenure")  # a wave is broken down by at most ONE of them
SCALES: dict[str, tuple[int, int]] = {"nps11": (0, 10), "agree5": (1, 5)}  # the scored scales
TEXT_SCALE = "text"  # the one optional open question of a wave
MAX_TEXT_CHARS = 500
# Every answer of a wave with an open question is padded to this ONE size, with or without text, so the length of the
# ciphertext says nothing. The longest answer (500 characters and a 200-character label, all as \uXXXX) is far below it.
TEXT_PAD_BYTES = 8 * 1024


class PulseSchemaError(ValueError):
    """The plaintext is not a valid pulse answer. Fixed message, no content."""

    def __init__(self) -> None:
        super().__init__("pulse answer does not match the schema")


PULSE_TARGET = "pulse"  # the one fixed "reviewee" of every pulse ballot; the wave is told apart by its cycle id


def pulse_target_commit(cycle_id: str, salt: bytes) -> bytes:
    """The commitment a pulse ballot's relay stores: the 360 `target_commit` for the fixed pulse target and role."""
    return target_commit(cycle_id, PULSE_TARGET, "pulse", salt)


@dataclass(frozen=True)
class ParsedPulse:
    salt: bytes
    attempt: int
    answers: dict[str, int | None]  # question code -> score; blanks kept as None; only codes that were sent
    seg: str | None = None  # the segment label of a wave with a frame
    text: str | None = None  # the answer to the open question, as typed


def _no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d: dict[str, Any] = {}
    for key, value in pairs:
        if key in d:
            raise PulseSchemaError()
        d[key] = value
    return d


def _refuse_constant(_name: str) -> Any:
    raise PulseSchemaError()  # NaN / Infinity


def parse_pulse_answer(
    plaintext: bytes, *, questions: Mapping[str, str], labels: Collection[str] = (), dim: str = SEG_DIM
) -> ParsedPulse:
    """Validate one decrypted pulse submission against the wave's frozen `questions` (code -> scale) and its frame `labels` (none: no segments)."""
    try:
        for scale in questions.values():
            if scale not in SCALES and scale != TEXT_SCALE:
                raise PulseSchemaError()
        if len(plaintext) > MAX_PLAINTEXT_BYTES:
            raise PulseSchemaError()
        doc = json.loads(plaintext.decode("utf-8"), object_pairs_hook=_no_dupes, parse_constant=_refuse_constant)
        return _check(doc, questions, labels, dim)
    except Exception:  # bad UTF-8, bad JSON, recursion, schema: all the same fixed error
        raise PulseSchemaError() from None


def _check(doc: Any, questions: Mapping[str, str], labels: Collection[str], dim: str) -> ParsedPulse:
    scored = {code: scale for code, scale in questions.items() if scale != TEXT_SCALE}
    open_question = len(scored) != len(questions)
    keys = {"v", "kind", "salt", "attempt", "answers", "seg"} | ({"text"} if open_question else set())
    if type(doc) is not dict or set(doc) != keys:
        raise PulseSchemaError()
    if type(doc["v"]) is not int or doc["v"] != SCHEMA_VERSION or doc["kind"] != KIND:
        raise PulseSchemaError()
    attempt, salt_b64 = doc["attempt"], doc["salt"]
    if type(attempt) is not int or not 0 <= attempt <= MAX_ATTEMPT or type(salt_b64) is not str:
        raise PulseSchemaError()
    try:
        salt = base64.b64decode(salt_b64, validate=True)
    except (binascii.Error, ValueError):
        raise PulseSchemaError() from None
    if len(salt) != SALT_BYTES:
        raise PulseSchemaError()
    seg, label = doc["seg"], None
    if type(seg) is not dict or set(seg) != ({dim} if labels else set()):
        raise PulseSchemaError()
    if labels:
        label = seg[dim]
        if type(label) is not str or label not in labels:
            raise PulseSchemaError()
    answers = doc["answers"]
    if type(answers) is not list:
        raise PulseSchemaError()
    out: dict[str, int | None] = {}
    for a in answers:
        if type(a) is not dict or set(a) != {"q", "score"}:  # a "comment" key (free text) is refused outright
            raise PulseSchemaError()
        q, score = a["q"], a["score"]
        if type(q) is not str or q not in scored or q in out:
            raise PulseSchemaError()
        if score is not None:
            lo, hi = SCALES[scored[q]]
            if type(score) is not int or not lo <= score <= hi:  # ints only, no 4.0 / True
                raise PulseSchemaError()
        out[q] = score
    text = doc.get("text")
    if text is not None and (type(text) is not str or len(text) > MAX_TEXT_CHARS):
        raise PulseSchemaError()
    return ParsedPulse(salt, attempt, out, label, text)
