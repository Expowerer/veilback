import base64
import json

import pytest

from veilback.core.answer_schema import (
    PAD_BUCKETS, AnswerSchemaError, pad_plaintext, parse_answer, target_commit,
)

Q = ["q1", "q2"]
CYCLE = "11111111-1111-4111-8111-111111111111"
SALT = bytes(range(32))


def _doc(**over):
    d = {"v": 2, "reviewee": "b@x", "role": "peer", "salt": base64.b64encode(SALT).decode(), "attempt": 0,
         "answers": [{"q": "q1", "score": 4, "comment": "ok"}, {"q": "q2", "score": None}]}
    d.update(over)
    return json.dumps(d).encode()


def _parse(raw, commit=None):
    return parse_answer(raw, questions=Q, cycle_id=CYCLE, commit=commit or target_commit(CYCLE, "b@x", "peer", SALT))


# rule: J3
def test_j3_valid_answer_parses_and_target_comes_from_the_payload():
    got = _parse(_doc())
    assert (got.reviewee, got.role, got.attempt) == ("b@x", "peer", 0)
    assert [(a.question_id, a.score, a.comment) for a in got.answers] == [("q1", 4, "ok"), ("q2", None, None)]


# rule: J3
def test_j3_commitment_mismatch_is_rejected():
    for raw in (_doc(reviewee="c@x"), _doc(role="report"),
                _doc(salt=base64.b64encode(bytes(32)).decode())):
        with pytest.raises(AnswerSchemaError):
            _parse(raw)
    with pytest.raises(AnswerSchemaError):  # a commitment of another cycle
        parse_answer(_doc(), questions=Q, cycle_id="22222222-2222-4222-8222-222222222222",
                     commit=target_commit(CYCLE, "b@x", "peer", SALT))


@pytest.mark.parametrize("raw", [
    _doc(v=1),
    _doc(extra=1),
    _doc(attempt=-1), _doc(attempt=10), _doc(attempt=True), _doc(attempt="0"),
    _doc(salt="not base64!"), _doc(salt=base64.b64encode(b"short").decode()),
    _doc(answers=[{"q": "zz", "score": 3}]),  # not a question of the form
    _doc(answers=[{"q": "q1", "score": 3}, {"q": "q1", "score": 3}]),  # duplicate question
    _doc(answers=[{"q": "q1", "score": 6}]),
    _doc(answers=[{"q": "q1", "score": 4.0}]),  # A4: no 4.0
    _doc(answers=[{"q": "q1", "score": True}]),
    _doc(answers=[{"q": "q1", "score": 3, "who": "me"}]),
    _doc(answers=[{"q": "q1"}]),
    _doc(answers=[{"q": "q1", "score": 3, "comment": 5}]),
    b'{"v":2,"v":2}',  # duplicate key
    b"\xff\xfe", b"not json", b"[]", b"",
])
def test_j3_rejects_bad_plaintext_with_fixed_error(raw):
    with pytest.raises(AnswerSchemaError) as e:
        _parse(raw)
    assert str(e.value) == "answer does not match the schema"


def test_j3_error_never_carries_content():
    with pytest.raises(AnswerSchemaError) as e:
        _parse(_doc(answers=[{"q": "q1", "score": 3, "comment": "SECRET-TEXT", "x": 1}]))
    assert "SECRET-TEXT" not in repr(e.value) and e.value.__cause__ is None


# rule: H5
def test_h5_padding_reaches_the_bucket_and_still_parses():
    raw = _doc()
    padded = pad_plaintext(raw)
    assert len(padded) == PAD_BUCKETS[0] and padded.startswith(raw) and set(padded[len(raw):]) == {0x20}
    assert _parse(padded).answers[0].score == 4
    assert len(pad_plaintext(b"x" * 2049)) == PAD_BUCKETS[1]
    assert len(pad_plaintext(b"x" * (PAD_BUCKETS[-1] + 1))) == PAD_BUCKETS[-1] + 1  # above the top bucket: as is


def test_free_text_off_refuses_any_comment_text_but_keeps_scores():
    commit = target_commit(CYCLE, "b@x", "peer", SALT)
    with pytest.raises(AnswerSchemaError):
        parse_answer(_doc(), questions=Q, cycle_id=CYCLE, commit=commit, allow_comments=False)
    blank = _doc(answers=[{"q": "q1", "score": 4, "comment": "  "}, {"q": "q2", "score": 3}])
    assert [a.score for a in parse_answer(blank, questions=Q, cycle_id=CYCLE, commit=commit, allow_comments=False).answers] == [4, 3]


# rule: J3 (role question sets)
def test_j3_an_answer_to_a_question_not_asked_to_the_role_rejects_the_whole_submission():
    commit = target_commit(CYCLE, "b@x", "peer", SALT)
    roles = {"q1": ["peer", "report"], "q2": ["self"]}
    args = {"questions": Q, "cycle_id": CYCLE, "commit": commit, "question_roles": roles}
    with pytest.raises(AnswerSchemaError):
        parse_answer(_doc(), **args)  # q2 is self-only, the payload is a peer's
    omitted = _doc(answers=[{"q": "q1", "score": 4}])
    assert [a.question_id for a in parse_answer(omitted, **args).answers] == ["q1"]  # leaving a question out is fine
    assert len(parse_answer(_doc(answers=[]), **args).answers) == 0
