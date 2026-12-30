"""The stage and the next action of a 360 cycle (core/cycle_stage)."""
import pytest

from veilback.core import cycle_stage as cs


@pytest.mark.parametrize("status,reports,index", [("draft", False, 0), ("launched", False, 1), ("closed", False, 2),
                                                  ("closed", True, 3), ("released", True, 4), ("abandoned", False, None)])
def test_stage(status, reports, index):
    assert cs.stage_index(status, reports) == index


@pytest.mark.parametrize("facts,code,who", [
    (dict(status="draft", missing=("people", "questions")), "questions", "admin"),
    (dict(status="draft", missing=("access",)), "access", "admin"),
    (dict(status="draft", deadline="ahead"), "launch", "admin"),
    (dict(status="draft", deadline="ahead", waiting=2, few_peers=1), "open_lists", "admin"),
    (dict(status="draft", few_peers=1), "open_peers", "admin"),
    (dict(status="draft"), "open_deadline", "admin"),
    (dict(status="draft", missing=("access", "deadline")), "deadline", "admin"),
    (dict(status="draft", waiting=2, missing=("questions",)), "questions", "admin"),
    (dict(status="launched", deadline="ahead"), "wait", "staff"),
    (dict(status="launched", deadline="ahead", lists_wait=True), "lists", "admin"),
    (dict(status="launched", deadline="passed", lists_wait=True), "close", "admin"),
    (dict(status="launched"), "close_any_time", "admin"),
    (dict(status="launched", cancelling=True), "cancelling", None),
    (dict(status="closed"), "open_results", "admin"),
    (dict(status="closed", has_reports=True, report_check=True, unchecked=1, unopened=2), "check", "hr"),
    (dict(status="closed", has_reports=True, report_check=True, unopened=2), "publish", "hr"),
    (dict(status="closed", has_reports=True, unchecked=2, unopened=2), "publish", "hr"),
    (dict(status="closed", has_reports=True), "finish", "hr"),
    (dict(status="released", has_reports=True), "done", "staff"),
    (dict(status="abandoned"), "abandoned", None),
    (dict(status="released", archived=True), "archived", None),
    (dict(status="released", archived=True, access_closed=True), "access_closed", None),
])
def test_next_action(facts, code, who):
    got = cs.next_action(cs.Facts(admin=True, hr=True, **facts))
    assert (got.code, got.who, got.may) == (code, who, who is not None)


def test_a_reader_without_the_right_is_told_who_does_it():
    hr_only = cs.next_action(cs.Facts(status="closed", hr=True))
    assert (hr_only.code, hr_only.may, hr_only.who) == ("open_results", False, "admin")
    admin_only = cs.next_action(cs.Facts(status="closed", has_reports=True, report_check=True, unchecked=1, admin=True))
    assert (admin_only.code, admin_only.may, admin_only.who) == ("check", False, "hr")
    assert cs.next_action(cs.Facts(status="released", has_reports=True, hr=True)).may


def test_what_a_draft_leaves_open_and_who_is_told():
    facts = cs.Facts(status="draft", waiting=2, few_peers=1, admin=True)
    assert cs.draft_open(facts) == [("open_lists", 2), ("open_peers", 1), ("open_deadline", 0)]
    assert cs.draft_open(cs.Facts(status="draft", deadline="ahead")) == []
    assert cs.next_action(cs.Facts(status="draft", waiting=2, hr=True)).code == "launch"  # no numbers for HR


def test_tabs_of_each_reader():
    assert [t for t, _ in cs.tabs(True, False, "launched")] == list(cs.TABS)
    assert cs.tabs(False, True, "launched") == [("progress", True), ("reports", True)]
    assert cs.tabs(False, False, "launched") == []
    assert [t for t, on in cs.tabs(True, True, "draft") if on] == ["questions", "people", "rules"]


def test_report_and_list_states():
    state = cs.report_state
    assert state(True, True, False, None, None, None) == "waiting"
    assert state(True, True, True, None, None, None) == "checking"
    assert state(True, True, True, 1, None, None) == "checked"
    assert state(False, True, True, None, None, None) == "ready"
    assert state(True, True, True, 1, 1, None) == "opened"
    assert state(True, True, True, 1, 1, 1) == "read" and state(True, False, True, 1, 1, 1) == "opened"
    assert cs.list_state(False, 0, 0, False) == "unused"
    assert cs.list_state(True, 0, 0, False) == "waits" and cs.list_state(True, 0, 0, True) == "approved"
    assert cs.list_state(True, 2, 1, False) == "waits" and cs.list_state(True, 2, 0, False) == "approved"


def test_forms_to_fill_counts_given_and_planned_forms_only():
    rows = [{"reviewer": "A@x.test", "role": "self", "approved": True, "done": True, "declined": False},
            {"reviewer": "a@x.test", "role": "peer", "approved": True, "done": False, "declined": True},
            {"reviewer": "a@x.test", "role": "peer", "approved": False},
            {"reviewer": "a@x.test", "role": "report", "approved": True},
            {"reviewer": "a@x.test", "role": "manager", "approved": False}]  # waits for the list: planned
    assert cs.forms_to_fill(rows) == {"a@x.test": 4}
    assert cs.forms_to_fill(rows, off=("report",)) == {"a@x.test": 3}


def test_one_rule_says_whether_a_draft_may_be_launched():
    ready = dict(questions=3, open_questions=0, people=2, two_managers=False, no_forms=False, deadline="ahead")
    assert cs.launch_blockers(**ready) == ()
    got = cs.launch_blockers(**{**ready, "open_questions": 1, "deadline": "passed"}, access="undecided")
    assert got == ("open_question", "deadline_passed", "undecided")  # the first one is the next action
    assert cs.next_action(cs.Facts(status="draft", missing=got, admin=True)).code == "open_question"


def test_the_only_unchecked_report_being_the_readers_own_is_not_theirs_to_check():
    mine = cs.Facts(status="closed", has_reports=True, report_check=True, unchecked=1, own_unchecked=1, hr=True)
    assert cs.next_action(mine).code == "check_other" and not cs.next_action(mine).may
    assert cs.next_action(mine._replace(unchecked=2)).code == "check"
