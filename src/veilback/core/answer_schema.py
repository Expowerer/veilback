"""Strict schema of a decrypted survey answer (RULES J3, J8, H5). Pure logic, no I/O.

Plaintext v2 (UTF-8 JSON object, then only trailing spaces as padding, H5):
    {"v": 2, "reviewee": str, "role": str, "salt": base64 of 32 bytes, "attempt": int 0-9,
     "answers": [{"q": str, "score": int 1-5 | null, "comment": str | null}, ...]}
`comment` may be left out. Any other key, type or value is refused. The stored row names no target: it holds
`target_commit(cycle, reviewee, role, salt)` and the payload must reproduce it (J3). Errors carry a
fixed message and never any of the content (J3: the content is never logged).
v3 (an answer that can be changed, core/edit_ballot.py) is v2 plus "ballot" (base64 of 32 bytes) and "version"
(int 1-50), and must reproduce `edit_ballot.commit(...)` instead.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any, Collection, Mapping

from veilback.core import edit_ballot, protocol
from veilback.core.aggregate import ALL_GROUPS, GROUPS, Answer
from veilback.core.blind_ballot import ballot_info, key_role

SCHEMA_VERSION = 2
CHANGEABLE_VERSION = 3
MAX_PLAINTEXT_BYTES = 64 * 1024  # same bound as the relay's body limit (G2)
MAX_COMMENT_CHARS = 4000
MAX_REVIEWEE_CHARS = 320  # the relay's bound (veilback/web/relay.py)
SALT_BYTES = 32
MAX_ATTEMPT = 9
# H5: padding buckets. 46 KiB, not 48: 48 KiB of plaintext cannot fit the relay's 64 KiB body after base64 + signature.
PAD_BUCKETS = tuple(k * 1024 for k in (2, 4, 8, 16, 32, 46))


class AnswerSchemaError(ValueError):
    """The plaintext is not a valid answer. Fixed message, no content."""

    def __init__(self) -> None:
        super().__init__("answer does not match the schema")


@dataclass(frozen=True)
class ParsedAnswer:
    reviewee: str
    role: str
    attempt: int
    answers: list[Answer]
    ballot: bytes | None = None  # v3 only: the same for every version of one ballot
    version: int = 0


def target_commit(cycle_id: str, reviewee: str, role: str, salt: bytes) -> bytes:
    """SHA-256 over a domain tag, the canonical B7 info (cycle | reviewee | role, length-prefixed) and the 32-byte salt."""
    if len(salt) != SALT_BYTES:
        raise ValueError("salt must be 32 bytes")
    return hashlib.sha256(protocol.prefix(2) + b"target\x00" + ballot_info(cycle_id, reviewee, role) + salt).digest()


def pad_plaintext(plaintext: bytes) -> bytes:
    """H5: trailing 0x20 bytes up to the next bucket; a plaintext above the top bucket is returned as it is."""
    for size in PAD_BUCKETS:
        if len(plaintext) <= size:
            return plaintext + b" " * (size - len(plaintext))
    return plaintext


def _no_dupes(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    d: dict[str, Any] = {}
    for key, value in pairs:
        if key in d:
            raise AnswerSchemaError()
        d[key] = value
    return d


def _refuse_constant(_name: str) -> Any:
    raise AnswerSchemaError()  # NaN / Infinity


def parse_answer(
    plaintext: bytes, *, questions: Collection[str], cycle_id: str, commit: bytes, allow_comments: bool = True,
    question_roles: Mapping[str, Collection[str]] | None = None,
) -> ParsedAnswer:
    """Validate one decrypted submission against the commitment stored with it; return its target and answers.
    `allow_comments` False (a cycle with free text off): a payload carrying any comment text is refused.
    `question_roles` maps a question id to the roles it is asked to (absent id or None = all roles): an answer to a
    question not asked to the proven role refuses the whole submission. A question left out is accepted."""
    try:
        if len(plaintext) > MAX_PLAINTEXT_BYTES:
            raise AnswerSchemaError()
        doc = json.loads(
            plaintext.decode("utf-8"), object_pairs_hook=_no_dupes, parse_constant=_refuse_constant
        )
        return _check(doc, questions, cycle_id, commit, allow_comments, question_roles)
    except AnswerSchemaError:
        raise AnswerSchemaError() from None
    except Exception:  # bad UTF-8, bad JSON, recursion: all the same fixed error
        raise AnswerSchemaError() from None


def _check(doc: Any, questions: Collection[str], cycle_id: str, commit: bytes, allow_comments: bool = True,
           question_roles: Mapping[str, Collection[str]] | None = None) -> ParsedAnswer:
    keys = {"v", "reviewee", "role", "salt", "attempt", "answers"}
    changeable = type(doc) is dict and type(doc.get("v")) is int and doc["v"] == CHANGEABLE_VERSION
    if type(doc) is not dict or set(doc) != (keys | {"ballot", "version"} if changeable else keys):
        raise AnswerSchemaError()
    if type(doc["v"]) is not int or doc["v"] not in (SCHEMA_VERSION, CHANGEABLE_VERSION):
        raise AnswerSchemaError()
    reviewee, role, salt_b64, attempt = doc["reviewee"], doc["role"], doc["salt"], doc["attempt"]
    if type(reviewee) is not str or not 0 < len(reviewee) <= MAX_REVIEWEE_CHARS or role not in ALL_GROUPS:
        raise AnswerSchemaError()
    if type(attempt) is not int or not 0 <= attempt <= MAX_ATTEMPT or type(salt_b64) is not str:
        raise AnswerSchemaError()
    try:
        salt = base64.b64decode(salt_b64, validate=True)
    except (binascii.Error, ValueError):
        raise AnswerSchemaError() from None
    ballot, version = None, 0
    if changeable:
        ballot_b64, version = doc["ballot"], doc["version"]
        if type(ballot_b64) is not str or type(version) is not int:
            raise AnswerSchemaError()
        ballot = base64.b64decode(ballot_b64, validate=True)  # a bad one raises: parse_answer turns it into the same error
        expected = edit_ballot.commit(cycle_id, reviewee, role, ballot, version, salt)
    else:
        expected = target_commit(cycle_id, reviewee, role, salt)
    if not hmac.compare_digest(expected, commit):
        raise AnswerSchemaError()
    answers = doc["answers"]
    if type(answers) is not list:
        raise AnswerSchemaError()
    qset = set(questions)
    if question_roles is not None:  # only the questions asked to the role the commitment has just proven
        qset = {q for q in qset if key_role(role) in question_roles.get(q, GROUPS)}
    seen: set[str] = set()
    out: list[Answer] = []
    for a in answers:
        if type(a) is not dict or not {"q", "score"} <= set(a) <= {"q", "score", "comment"}:
            raise AnswerSchemaError()
        q, score, comment = a["q"], a["score"], a.get("comment")
        if type(q) is not str or q not in qset or q in seen:
            raise AnswerSchemaError()
        seen.add(q)
        if score is not None and (type(score) is not int or not 1 <= score <= 5):  # A4: ints, no 4.0/True
            raise AnswerSchemaError()
        if comment is not None and (type(comment) is not str or len(comment) > MAX_COMMENT_CHARS):
            raise AnswerSchemaError()
        if not allow_comments and comment and comment.strip():  # free text is off for this cycle
            raise AnswerSchemaError()
        out.append(Answer(role, q, score, comment))
    return ParsedAnswer(reviewee, role, attempt, out, ballot, version)
