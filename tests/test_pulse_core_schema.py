import base64
import json

import pytest

from veilback.core.pulse_schema import PulseSchemaError, parse_pulse_answer

QS = {"enps": "nps11", "q1": "agree5", "q2": "agree5"}
SALT = base64.b64encode(bytes(32)).decode()


def doc(**over):
    d = {"v": 1, "kind": "pulse", "salt": SALT, "attempt": 0, "answers": [{"q": "enps", "score": 10}], "seg": {}}
    d.update(over)
    return d


def parse(d, qs=QS):
    raw = d if isinstance(d, bytes) else json.dumps(d).encode()
    return parse_pulse_answer(raw, questions=qs)


def test_valid_with_blank_padding_and_partial_answers():
    p = parse(json.dumps(doc(answers=[{"q": "enps", "score": 0}, {"q": "q1", "score": None}])).encode() + b" " * 2000)
    assert p.answers == {"enps": 0, "q1": None} and p.attempt == 0


@pytest.mark.parametrize(
    "d",
    [
        doc(v=2),
        doc(kind="360"),
        doc(seg={"team": "A"}),  # a wave without a frame: seg must be empty
        doc(seg={"department": "A"}),
        doc(seg=[]),
        doc(attempt=10),
        doc(salt="AAAA"),
        doc(answers=[{"q": "enps", "score": 11}]),
        doc(answers=[{"q": "enps", "score": -1}]),
        doc(answers=[{"q": "q1", "score": 0}]),  # agree5 is 1-5
        doc(answers=[{"q": "q1", "score": 6}]),
        doc(answers=[{"q": "q1", "score": 4.0}]),
        doc(answers=[{"q": "q1", "score": True}]),
        doc(answers=[{"q": "nope", "score": 3}]),
        doc(answers=[{"q": "q1", "score": 3}, {"q": "q1", "score": 4}]),  # one answer per question
        doc(answers=[{"q": "q1", "score": 3, "comment": "free text"}]),  # no free text
        doc(answers=[{"q": "q1", "score": 3, "comment": None}]),
        doc(answers=[{"q": "q1"}]),
        {k: v for k, v in doc().items() if k != "seg"},
        doc(extra=1),
    ],
)
def test_rejected(d):
    with pytest.raises(PulseSchemaError):
        parse(d)


@pytest.mark.parametrize("raw", [b"\xff", b"[]", b"not json", b'{"v":1,"v":1}', b'{"v": NaN}', "deep"])
def test_garbage_rejected_with_fixed_text(raw):
    raw = b"[" * 100000 if raw == "deep" else raw
    with pytest.raises(PulseSchemaError) as e:
        parse(raw)
    assert str(e.value) == "pulse answer does not match the schema"


def test_error_never_echoes_content():
    secret = "SECRET-TEXT-123"
    with pytest.raises(PulseSchemaError) as e:
        parse(doc(answers=[{"q": secret, "score": 3}]))
    assert secret not in str(e.value) and e.value.__cause__ is None


def test_oversize_and_bad_scale_set():
    with pytest.raises(PulseSchemaError):
        parse(json.dumps(doc()).encode() + b" " * 70000)
    with pytest.raises(PulseSchemaError):
        parse(doc(), qs={"enps": "text"})


LABELS = {"Продажі": 6, "Без підрозділу": 5}


def test_a_frame_takes_exactly_one_of_its_labels():
    p = parse_pulse_answer(json.dumps(doc(seg={"department": "Продажі"})).encode(), questions=QS, labels=LABELS)
    assert p.seg == "Продажі" and parse(doc()).seg is None


@pytest.mark.parametrize("seg", [{}, {"department": "продажі"}, {"department": "x"}, {"department": None},
                                 {"department": ["Продажі"]}, {"department": "Продажі", "team": "A"},
                                 {"team": "Продажі"}, [], "Продажі", None])
def test_a_frame_refuses_everything_else(seg):
    with pytest.raises(PulseSchemaError) as e:
        parse_pulse_answer(json.dumps(doc(seg=seg)).encode(), questions=QS, labels=LABELS)
    assert str(e.value) == "pulse answer does not match the schema"
