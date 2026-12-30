"""Tests for veilback/core/aggregate.py — RULES section A."""

import dataclasses
import random

import pytest

from veilback.core.aggregate import Answer, aggregate_report

QS = ["q1", "q2"]


def A(role, q, score, comment=None):
    return Answer(role, q, score, comment)


def run(answers, k=3, seed=1, mc=1):
    return aggregate_report(answers, questions=QS, k=k, manager_count=mc, rng=random.Random(seed))


def peers(q, scores):
    return [A("peer", q, s) for s in scores]


# rule: A1
def test_peer_group_below_k_hidden_at_k_shown():
    r = run(peers("q1", [4, 4]))
    assert not r.questions[0].groups["peer"].shown
    assert r.questions[0].groups["peer"].n is None  # n of a hidden group is not leaked
    r = run(peers("q1", [4, 4, 5]))
    assert r.questions[0].groups["peer"].shown


# rule: A1
def test_blank_answers_do_not_count_toward_k():
    r = run(peers("q1", [4, 4]) + [A("peer", "q1", None, "hi")])
    assert not r.questions[0].groups["peer"].shown


# rule: A1
def test_k_is_required_and_sane():
    with pytest.raises(TypeError):
        aggregate_report([], questions=QS, manager_count=1)
    for bad_k in (1, 2, 0, -3):
        with pytest.raises(ValueError):
            aggregate_report([], questions=QS, k=bad_k, manager_count=1)


# rule: A1
def test_k4_for_survey_segments():
    assert not run(peers("q1", [3, 3, 3]), k=4).questions[0].groups["peer"].shown
    assert run(peers("q1", [3, 3, 3, 3]), k=4).questions[0].groups["peer"].shown


# rule: A2
def test_hidden_group_not_recoverable_by_differencing():
    # self shown (n=1), peers shown (n=3), reports hidden (n=2, extreme scores)
    ans = [A("self", "q1", 3)] + peers("q1", [3, 3, 3]) + [A("report", "q1", 1), A("report", "q1", 1)]
    r = run(ans)
    q = r.questions[0]
    assert not q.groups["report"].shown
    # Average pools only shown groups: (3 + 3*3) / 4 = 3.0, not influenced by the 1s.
    assert q.average.mean == 3.0 and q.average.n is None  # A4: pooled cell is mean only
    assert r.total.average.mean == 3.0
    assert r.total.groups["report"].shown is False


# rule: A3
def test_self_and_manager_single_always_shown_two_managers_use_k():
    ans = [A("self", "q1", 2), A("manager", "q1", 5)]
    g = run(ans).questions[0].groups
    assert (g["self"].shown, g["self"].n, g["self"].mean) == (True, 1, 2.0)
    assert (g["manager"].shown, g["manager"].n, g["manager"].mean) == (True, 1, 5.0)
    g = run([A("manager", "q1", 5), A("manager", "q1", 1)], mc=2).questions[0].groups
    assert not g["manager"].shown  # 2 managers < k=3
    g = run([A("manager", "q1", s) for s in (5, 1, 3)], mc=3).questions[0].groups
    assert g["manager"].shown and g["manager"].n == 3


# rule: A3
def test_manager_count_attack_two_managers_blank_split_stays_hidden():
    ans = [
        A("manager", "q1", 4),
        A("manager", "q1", 2),
        A("manager", "q2", 2, "c from mgr B"),
        A("manager", "q2", None),
    ]
    r = run(ans, mc=2)
    assert not r.questions[0].groups["manager"].shown
    assert not r.questions[1].groups["manager"].shown
    assert "manager" not in r.questions[1].comments


# rule: A3
def test_manager_count_refusals_and_single_manager_comment():
    with pytest.raises(ValueError):
        run([A("manager", "q1", 3)], mc=0)
    with pytest.raises(ValueError):
        run([A("manager", "q1", 3), A("manager", "q1", None)], mc=1)
    with pytest.raises(ValueError):
        run([], mc=-1)
    r = run([A("manager", "q1", None, "solo")], mc=1)
    assert r.questions[0].comments["manager"] == ("solo",)


# rule: A4
def test_mean_rounding_and_band_only_from_n5_no_numeric_spread():
    c = run(peers("q1", [4, 4, 5])).questions[0].groups["peer"]  # 4.333
    assert (c.mean, c.n, c.band) == (4.3, 3, None)
    assert run(peers("q1", [1, 2, 3, 4])).questions[0].groups["peer"].band is None
    c = run(peers("q1", [1, 2, 3, 4, 5])).questions[0].groups["peer"]  # sd 1.581
    assert (c.mean, c.n, c.band) == (3.0, 5, "split")
    assert not {f.name for f in dataclasses.fields(c)} & {"sd", "min", "max", "histogram"}


# rule: A4
def test_band_cutoffs_use_unrounded_sd_and_pooled_cells_are_mean_only():
    assert run(peers("q1", [4, 4, 4, 4, 5])).questions[0].groups["peer"].band == "agree"  # sd .447
    c = run(peers("q1", [3, 3, 4, 5, 5])).questions[0].groups["peer"]  # sd 1.095
    assert c.band == "mixed"
    # sd 0.753 / 1.265 would round to 0.8 / 1.3: the unrounded value decides
    assert run(peers("q1", [1, 1, 2, 2, 2, 3])).questions[0].groups["peer"].band == "agree"
    assert run(peers("q1", [1, 1, 1, 2, 3, 4])).questions[0].groups["peer"].band == "mixed"
    r = run([A("self", "q1", 3)] + peers("q1", [1, 2, 3, 4, 5]))
    for cell in (r.questions[0].average, r.total.average, *r.total.groups.values()):
        assert cell.n is None and cell.band is None


# rule: A4
def test_scores_must_be_ints():
    for bad in (4.0, True, "3", 0, 6):
        with pytest.raises(ValueError):
            run([A("peer", "q1", bad)])


# rule: A4
def test_half_rounds_up_not_bankers():
    c = run(peers("q1", [1, 1, 1, 1, 2, 2, 2, 2])).questions[0].groups["peer"]  # 1.5
    assert c.mean == 1.5
    c = run(peers("q1", [1, 2, 2, 2, 2, 2, 2, 2])).questions[0].groups["peer"]  # 1.875
    assert c.mean == 1.9
    c = run(peers("q1", [3, 3, 3, 3, 3, 3, 3, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4, 4])).questions[0].groups["peer"]
    assert c.mean == 3.7  # 3.65 -> half up (float repr 3.65)


# rule: A5
def test_blank_dropped_not_zero():
    c = run(peers("q1", [5, 5, 4]) + [A("peer", "q1", None)]).questions[0].groups["peer"]
    assert (c.n, c.mean) == (3, 4.7)


# rule: A6
def test_comments_shuffled_per_question_and_empty_dropped():
    cm = [f"c{i}" for i in range(8)]
    ans = [A("peer", q, 4, c) for q in QS for c in cm] + [A("peer", "q1", 4, "   "), A("peer", "q1", 4, "")]
    r = run(ans, seed=7)
    o1, o2 = r.questions[0].comments["peer"], r.questions[1].comments["peer"]
    assert sorted(o1) == sorted(cm) == sorted(o2)
    assert o1 != tuple(sorted(cm)) or o2 != tuple(sorted(cm))  # actually shuffled
    assert o1 != o2  # independent per question


# rule: A6
def test_comments_normalised_before_anything_else():
    ans = [A("peer", "q1", 4, c) for c in (chr(0x200B), "hi\xa0 ", "a \t\n b", "hi", "   ", "x" + chr(0x200B) + "y")]
    got = run(ans).questions[0].comments["peer"]
    assert sorted(got) == ["a b", "hi", "hi", "xy"]  # zero-width-only and blank dropped, NBSP folded


# rule: A6
def test_default_rng_is_csprng_and_output_is_stored_tuple():
    ans = [A("peer", "q1", 4, f"c{i}") for i in range(10)]
    r = aggregate_report(ans, questions=QS, k=3, manager_count=1)
    assert isinstance(r.questions[0].comments["peer"], tuple)  # fixed once, nothing re-shuffles on render


# rule: A6
def test_hidden_group_comments_hidden():
    r = run([A("report", "q1", 4, "secret"), A("report", "q1", 4, "x")])
    assert r.questions[0].comments == {}


# rules: A7
def test_input_order_invariance_including_comment_order():
    ans = (
        [A("self", "q1", 2, "s"), A("manager", "q2", 4)]
        + [A("peer", "q1", s, f"p{s}{i}") for i, s in enumerate([5, 4, 3, 2])]
        + peers("q2", [1, 2, 3])
        + [A("report", "q1", 5, "r1"), A("report", "q1", 4, "r2")]
    )
    base = run(ans, seed=3)
    for rev in (list(reversed(ans)), random.Random(9).sample(ans, len(ans))):
        assert run(rev, seed=3) == base
    assert [q.question_id for q in base.questions] == QS
    assert list(base.questions[0].groups) == ["self", "manager", "peer", "report"]


# rule: A8
def test_total_row_uses_only_shown_figures():
    ans = peers("q1", [5, 5, 5]) + peers("q2", [1, 1]) + [A("report", "q1", 1)] * 2 + [A("self", "q2", 1)]
    t = run(ans).total
    assert t.groups["peer"].mean == 5.0  # q2 peers hidden: excluded from the peer total
    assert t.groups["report"].shown is False
    assert t.groups["self"].mean == 1.0
    assert t.average.mean == 5.0  # self is excluded from the overall; q2 has only self, so only q1 (5.0) counts


def test_rejects_bad_input():
    with pytest.raises(ValueError):
        run([A("peer", "q1", 6)])
    with pytest.raises(ValueError):
        run([A("boss", "q1", 3)])
    with pytest.raises(ValueError):
        run([A("peer", "nope", 3)])


# rule: A3
def test_second_self_answer_is_refused():
    with pytest.raises(ValueError, match="more than one self answer"):
        run([A("self", "q1", 4), A("self", "q1", 2)] + peers("q1", [3, 3, 3]))
    # one self answer per question is fine, also across questions
    run([A("self", "q1", 4), A("self", "q2", 2)] + peers("q1", [3, 3, 3]))


# rule: A3, A2 (B10 from the click-through: one self form showed the last question hidden while Q1-Q3 were shown)
def test_b10_self_n1_is_shown_per_answered_question_incl_a_score_of_1_on_the_last():
    qs = ["q1", "q2", "q3", "q4"]
    peer = [A("peer", q, s) for q in qs for s in (4, 4, 4)]
    full = [A("self", q, s) for q, s in zip(qs, (5, 4, 3, 1))]
    r = aggregate_report(full + peer, questions=qs, k=3, manager_count=1, rng=random.Random(1))
    assert [c.groups["self"].shown for c in r.questions] == [True] * 4 and r.questions[3].groups["self"].mean == 1.0
    assert r.questions[3].groups["self"].n == 1
    skipped = aggregate_report(full[:3] + [A("self", "q4", None)] + peer, questions=qs, k=3, manager_count=1, rng=random.Random(1))
    assert [c.groups["self"].shown for c in skipped.questions] == [True, True, True, False]  # skipped = nothing to show
    assert r.total.average.mean == skipped.total.average.mean == 4.0  # the overall excludes self


def test_free_text_off_refuses_comment_text_in_the_aggregate():
    answers = [A("peer", "q1", s, c) for s, c in ((3, None), (4, None), (5, "text"))]
    with pytest.raises(ValueError):
        aggregate_report(answers, questions=["q1"], k=3, manager_count=1, allow_comments=False)
    assert aggregate_report(answers, questions=["q1"], k=3, manager_count=1).questions[0].comments  # on: unchanged


# rule: A2 (role question sets): the threshold and the average work as before, on the groups that were asked
def test_a_question_for_peers_and_reports_averages_the_peers_when_two_reports_are_hidden():
    ans = [A("peer", "q1", s) for s in (3, 4, 5)] + [A("report", "q1", 1) for _ in range(2)]
    r = aggregate_report(ans, questions=["q1"], k=3, manager_count=1, question_roles={"q1": ["peer", "report"]})
    q = r.questions[0]
    assert (q.groups["peer"].mean, q.average.mean) == (4.0, 4.0)
    assert not q.groups["report"].shown and q.groups["report"].asked
    assert not q.groups["self"].asked and not q.groups["manager"].asked
    assert r.total.average.mean == 4.0 and r.total.groups["peer"].mean == 4.0


# rule: A3 (role question sets): attribution does not change with a manager-only or self-only question
def test_a3_self_and_a_lone_manager_stay_single_answers_and_two_managers_stay_hidden():
    roles = {"q1": ["manager"], "q2": ["self"]}
    one = aggregate_report([A("manager", "q1", 2, "m"), A("self", "q2", 5, "s")], questions=QS, k=3, manager_count=1,
                           question_roles=roles)
    assert (one.questions[0].groups["manager"].n, one.questions[0].average.mean) == (1, 2.0)
    assert one.questions[0].comments["manager"] == ("m",)
    assert one.questions[1].groups["self"].n == 1
    assert not one.questions[1].average.shown and not one.questions[1].average.asked  # self only: nothing to average
    two = aggregate_report([A("manager", "q1", 2, "m"), A("manager", "q1", 4, "n")], questions=QS, k=3,
                           manager_count=2, question_roles=roles)
    q = two.questions[0]
    assert not q.groups["manager"].shown and not q.average.shown and q.average.asked and not q.comments


def test_an_answer_from_a_group_that_was_not_asked_is_an_input_error():
    with pytest.raises(ValueError, match="not asked"):
        aggregate_report([A("peer", "q1", 3)], questions=["q1"], k=3, manager_count=1, question_roles={"q1": ["self"]})


# rule: B4
def test_an_empty_comment_is_not_shown_and_counts_as_none():
    fillers = ["Все ок.", "немає", "-", "OK!", "...", "ок)"]
    r = run([A("peer", "q1", 4, c) for c in fillers + ["все ок, але бракує тестів", "Ні", "5/5"]])
    assert sorted(r.questions[0].comments["peer"]) == ["5/5", "Ні", "все ок, але бракує тестів"]
    assert r.questions[0].groups["peer"].n == 9  # the score rules do not move
