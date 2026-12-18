import base64
import json
import random

import pytest

from veilback.core.answer_schema import target_commit
from veilback.core.report_build import ConflictingAnswers, build_reports

Q = ["q1", "q2"]
CYCLE = "11111111-1111-4111-8111-111111111111"
ASSIGNED = {("b@x", "self"): 1, ("b@x", "manager"): 1, ("b@x", "peer"): 5, ("c@x", "peer"): 5}


def _sub(reviewee, role, score, q="q1", comment=None, attempt=0):
    """(commit, plaintext) as the job sees a stored row; each answer gets its own salt."""
    salt = random.Random(f"{reviewee}{role}{score}{attempt}{comment}").randbytes(32)
    a = {"q": q, "score": score}
    if comment is not None:
        a["comment"] = comment
    doc = {"v": 2, "reviewee": reviewee, "role": role, "salt": base64.b64encode(salt).decode(), "attempt": attempt,
           "answers": [a]}
    return target_commit(CYCLE, reviewee, role, salt), json.dumps(doc).encode()


def _build(subs, managers=None, k=3, assigned=None):
    return build_reports(subs, cycle_id=CYCLE, questions=Q, manager_counts=managers or {},
                         assigned=ASSIGNED if assigned is None else assigned, k=k, rng=random.Random(1))


# rule: J3
def test_j3_bad_and_undecryptable_are_counted_rejected_not_aggregated():
    wrong_commit = (b"\x00" * 32, _sub("b@x", "peer", 2)[1])  # a payload under a commitment that is not its own
    subs = [_sub("b@x", "self", 5), (b"\x01" * 32, b"{}"), (b"\x02" * 32, None), wrong_commit]
    r = _build(subs)
    assert (r.received, r.rejected) == (4, 3)
    assert r.reports["b@x"]["questions"][0]["groups"]["self"]["mean"] == 5.0
    assert r.reports["b@x"]["questions"][0]["groups"]["peer"] == {"shown": False}


# rule: J4
def test_j4_grouped_per_reviewee_with_form_order_and_k():
    subs = [_sub("b@x", "peer", s) for s in (3, 4, 5)] + [_sub("c@x", "peer", 1), _sub("c@x", "peer", 2)]
    r = _build(subs)
    assert list(r.reports) == ["b@x", "c@x"]
    assert [q["question"] for q in r.reports["b@x"]["questions"]] == Q  # A7 form order
    assert r.reports["b@x"]["questions"][0]["groups"]["peer"] == {"shown": True, "mean": 4.0, "n": 3}
    assert r.reports["c@x"]["questions"][0]["groups"]["peer"] == {"shown": False}  # A1 below k


# rule: J4
def test_j4_manager_count_comes_from_setup_not_answers():
    one = _build([_sub("b@x", "manager", 4)], {"b@x": 1})
    assert one.reports["b@x"]["questions"][0]["groups"]["manager"]["shown"] is True
    two = _build([_sub("b@x", "manager", 4)], {"b@x": 2}, assigned={("b@x", "manager"): 2})
    assert two.reports["b@x"]["questions"][0]["groups"]["manager"] == {"shown": False}


# rule: A1, J6
def test_a1_j6_reissues_r_raises_the_threshold_and_the_cap_per_pair():
    subs = [_sub("b@x", "peer", s) for s in (3, 4, 5)]
    shown = lambda r: r.reports["b@x"]["questions"][0]["groups"]["peer"]["shown"]  # noqa: E731
    assert shown(_build(subs)) is True
    assert shown(build_reports(subs, cycle_id=CYCLE, questions=Q, manager_counts={}, assigned=ASSIGNED, k=3,
                               rng=random.Random(1), reissues={("b@x", "peer"): 1})) is False  # k + r = 4 > 3 answers
    six = [_sub("b@x", "peer", s) for s in (1, 2, 3, 4, 5)] + [_sub("b@x", "peer", 3, comment="x")]
    with pytest.raises(ConflictingAnswers):
        _build(six)  # 6 > 5 assigned
    ok = build_reports(six, cycle_id=CYCLE, questions=Q, manager_counts={}, assigned=ASSIGNED, k=3,
                       rng=random.Random(1), reissues={("b@x", "peer"): 1})  # 6 <= 5 + 1
    assert ok.received == 6


# rule: J4
def test_j4_payload_has_no_reviewer_or_order_data_and_is_json():
    r = _build([_sub("b@x", "peer", 3, comment="hello")])
    text = json.dumps(r.reports["b@x"])
    assert "reviewer" not in text and "id" not in json.loads(text)


# rule: J6
def test_j6_over_cap_is_true_when_any_reviewee_role_has_more_answers_than_assigned():
    from veilback.core.report_build import over_cap
    assigned = {("b@x", "self"): 1, ("b@x", "manager"): 2, ("c@x", "self"): 1}
    assert over_cap({("b@x", "self"): 1, ("b@x", "manager"): 2}, assigned) is False
    assert over_cap({("b@x", "manager"): 3}, assigned) is True
    assert over_cap({("c@x", "self"): 2}, assigned) is True
    assert over_cap({("d@x", "peer"): 1}, assigned) is True  # nobody assigned
    assert over_cap({("b@x", "manager"): 3}, assigned, reissues={("b@x", "manager"): 1}) is False  # r re-issues widen the bound
    assert over_cap({("b@x", "manager"): 3}, assigned, reissues={("b@x", "peer"): 1}) is True  # r is per pair


# rule: J6
def test_j6_more_decrypted_answers_than_assigned_stops_the_build():
    subs = [_sub("c@x", "peer", s) for s in (1, 2, 3, 4, 5)]
    assert _build(subs).received == 5
    with pytest.raises(ConflictingAnswers):
        _build(subs + [_sub("c@x", "peer", 1, comment="a sixth")])


# rule: J8
def test_j8_self_and_single_manager_keep_the_highest_attempt_superseded_count_as_received():
    subs = [_sub("b@x", "self", 2, attempt=0), _sub("b@x", "self", 5, attempt=1),
            _sub("b@x", "manager", 1), _sub("b@x", "manager", 4, attempt=2)]
    r = _build(subs, {"b@x": 1})
    g = r.reports["b@x"]["questions"][0]["groups"]
    assert (g["self"]["mean"], g["manager"]["mean"]) == (5.0, 4.0)
    assert (r.received, r.rejected) == (4, 0)


# rule: J8
def test_j8_equal_highest_attempts_stop_like_j6():
    with pytest.raises(ConflictingAnswers):
        _build([_sub("b@x", "self", 2), _sub("b@x", "self", 3)])
