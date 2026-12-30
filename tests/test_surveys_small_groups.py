"""The rule switch `small_groups`: the scores of one or two colleagues or direct reports are shown and counted; comments
keep their limit of three; everybody is told before answering; no number of answers is kept in the report."""
import base64
import json
import random

import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_020_letters import c, closed, listed  # noqa: F401  (c is a fixture)
from test_surveys_guards import web_conn
from veilback.core import notify, people
from veilback.core.answer_schema import target_commit
from veilback.core.report_build import build_reports
from veilback.jobs import notify_sender
from veilback.web.screens import report
from veilback.web.screens.shell import templates

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
CYCLE, WHO = "11111111-1111-1111-1111-111111111111", "b@x.test"


def sub(role, score, comment=None, q="q1"):
    salt = random.Random(f"{role}{score}{comment}{q}").randbytes(32)
    answers = [{"q": q, "score": score, **({"comment": comment} if comment else {})}]
    doc = {"v": 2, "reviewee": WHO, "role": role, "salt": base64.b64encode(salt).decode(), "attempt": 0,
           "answers": answers}
    return target_commit(CYCLE, WHO, role, salt), json.dumps(doc).encode()


def built(subs, **kw):
    assigned = {(WHO, r): 5 for r in ("manager", "peer", "report")}
    return build_reports(subs, cycle_id=CYCLE, questions=["q1"], manager_counts={WHO: 1}, assigned=assigned, k=3,
                         rng=random.Random(1), **kw).reports[WHO]


ONE_PEER = [sub("manager", 5, "from the manager"), sub("peer", 2, "from the colleague")]


def test_off_is_the_same_bytes_as_without_the_argument():
    assert json.dumps(built(ONE_PEER)) == json.dumps(built(ONE_PEER, small_groups=False))
    assert built(ONE_PEER)["questions"][0]["groups"]["peer"] == {"shown": False}


@pytest.mark.parametrize("role", ["peer", "report"])
def test_one_answer_is_shown_counted_on_its_own_line_without_a_number_or_a_comment(role):
    got = built([sub("manager", 5), sub(role, 2, "quiet words")], small_groups=True)
    q = got["questions"][0]
    assert q["groups"][role] == {"shown": True, "mean": 2.0} and q["groups"]["manager"]["mean"] == 5.0
    assert q["average"]["mean"] == 3.5 and got["total"]["average"]["mean"] == 3.5
    assert role not in q["comments"] and "quiet words" not in json.dumps(got)
    assert got["total"]["groups"][role]["mean"] == 2.0 and got["small_groups"] is True


def test_two_answers_and_comments_still_need_three():
    two = [sub("peer", 4, "first words"), sub("peer", 3, "second words")]
    got = built(two, small_groups=True)
    assert got["questions"][0]["groups"]["peer"]["mean"] == 3.5 and got["questions"][0]["comments"] == {}
    three = built([*two, sub("peer", 5, "third words")], small_groups=True)
    assert len(three["questions"][0]["comments"]["peer"]) == 3
    assert "n" not in three["questions"][0]["groups"]["peer"]  # no number, also for a larger group


@pytest.mark.parametrize("extra", [{"late": {(WHO, "peer"): 2}}, {"outside": {WHO: 1}}, {"reissues": {(WHO, "peer"): 1}}])
def test_a_raised_limit_keeps_holding_the_comments_but_not_the_score(extra):
    q = built([sub("peer", 4, "a"), sub("peer", 3, "b"), sub("peer", 5, "c")], small_groups=True, **extra)["questions"][0]
    assert q["groups"]["peer"]["mean"] == 4.0 and q["comments"] == {}


def test_nobody_answered_is_said_as_no_answer_not_as_hidden_for_a_small_group():
    got = built([sub("manager", 4)], small_groups=True)
    cell = report._cell(got["questions"][0]["groups"]["peer"], "peer")
    assert cell == {"shown": False, "silent": True} and report.why(cell, "peer") == "немає відповіді"


def test_a_cycle_under_the_other_rule_is_not_compared():
    form = [("q1", "Text")]
    on, off = built(ONE_PEER, small_groups=True), built(ONE_PEER)
    previous = {"cycle_name": "old", "released_at": None, "payload": off, "questions": []}
    assert report.build_view(on, form, False, previous=previous)["trend"]["differs"] is True
    assert report.build_view(off, form, False, previous=previous)["trend"]["differs"] is False
    assert report.build_view(on, form, False)["small_groups"] is True


def note(role, size, small=True):
    return templates.env.get_template("answer_form/_small_group.html").render(
        review={"role": role, "group_size": size, "small_groups": small}, k_min=3, closed=False)


def test_what_each_person_reads_before_answering():
    assert "єдина людина, яка оцінює цю людину в цій ролі" in note("peer", 1)
    assert "менше трьох людей, тож вашу оцінку можна вгадати" in note("report", 2)
    assert "лише один чи двоє" in note("peer", 6) and "менше трьох" not in note("peer", 6)
    assert not note("manager", 1).strip() and not note("self", 1).strip()
    assert "оцінок цієї групи у звіті не буде" in note("peer", 1, small=False)  # under 3 a score never appears
    assert "оцінок цієї групи у звіті не буде" in note("peer", 2, small=False) and not note("peer", 3, small=False).strip()


def test_one_or_two_are_told_that_no_answer_is_seen_too():
    said = "Якщо з вашої групи ніхто не відповість, це теж буде видно у звіті."
    assert said in note("peer", 1) and said in note("report", 2)
    assert said not in note("peer", 3) and said not in note("peer", 1, small=False)


def test_the_letter_says_the_same():
    assert notify.small_group_note([], "uk") == ""
    assert "єдина людина" in notify.small_group_note([1], "uk")
    both = notify.small_group_note([2, 7], "uk")
    assert "менше трьох людей" in both and "один чи двоє" in both and "єдина" not in both
    assert "only person" in notify.small_group_note([1], "en")


def test_the_setup_page_does_not_promise_hiding():
    assert people.group_outlook("peer", 1)[1].startswith("буде приховано")
    assert "приховано" not in people.group_outlook("peer", 1, small=True)[1]
    assert people.group_outlook("manager", 1, small=True) == people.group_outlook("manager", 1)


@needs_db
def test_in_the_database_the_letter_gets_the_sizes_and_there_is_no_list_by_name(c, dbname):  # noqa: F811
    staff = c.people(11)
    cid = closed(c, staff)
    listed(c, cid, c.z)
    c.conn.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 1)", (cid,))
    ask = "SELECT participation_access(%s, %s) AS a"
    sizes = {"c": cid, "r": staff[1].lower()}
    with web_conn(dbname, "surveys_notify") as job:
        assert job.execute(notify_sender.GROUP_SIZES_SQL, sizes).fetchall() == []  # off: the letter as it was
    with web_conn(dbname, "surveys_web") as web:
        assert web.execute(ask, (c.z, cid)).fetchone()["a"] == "yes"
    assert c.conn.execute("SELECT built FROM rule_switch WHERE code = 'small_groups'").fetchone()[0] is True
    with c.conn.transaction():
        c.conn.execute("SET LOCAL session_replication_role = replica")
        c.conn.execute("DELETE FROM cycle_rule WHERE cycle_id = %s", (cid,))
        c.conn.execute("INSERT INTO cycle_rule (cycle_id, code, version, is_on) VALUES (%s, 'small_groups', 1, true)", (cid,))
    with web_conn(dbname, "surveys_web") as web:
        assert web.execute(ask, (c.z, cid)).fetchone()["a"] == "no"
        assert web.execute("SELECT name, state FROM participation_list(%s, %s)", (c.z, cid)).fetchall() == []
    with web_conn(dbname, "surveys_notify") as job:
        found = job.execute(notify_sender.GROUP_SIZES_SQL, sizes).fetchall()
        assert [row["n"] for row in found] == [11]
