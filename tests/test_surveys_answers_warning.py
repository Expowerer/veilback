"""Migration 0105: HR's once-a-day «too few answers» sentence, on a real Postgres. Needs VEILBACK_TEST_PG_DSN."""
import uuid

import pytest

from older_cycle import before_owner_rules, older_rules
from test_surveys_report_share import HR, PG, Env, env  # noqa: F401  (env is the fixture)
from veilback.web import repo_reissue

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")

SENTENCE = "відповідей може бути недостатньо"
NEUTRAL = "анонімних груп замало"


def cycle(env, groups=5, size=3, launched="2 days"):
    """A launched cycle with `groups` peer groups of `size`; returns its id."""
    cid = env.db.execute("INSERT INTO cycle (name, status) VALUES (%s, 'draft') RETURNING id",
                         ("TEST warn " + uuid.uuid4().hex[:6],)).fetchone()["id"]
    for g in range(groups):
        for i in range(size):
            env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                           "VALUES (%s, %s, %s, 'peer', true)", (cid, f"t{g}@x.test", f"r{g}-{i}@x.test"))
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() - %s::interval WHERE id = %s",
                   (launched, cid))
    return cid


def answer(env, cid, group, *people):
    for i in people:
        env.db.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s",
                       (cid, f"r{group}-{i}@x.test"))


def refresh(env, new_day=True):
    """One pass of the sender; `new_day` makes the stored state yesterday's first."""
    if new_day:
        env.db.execute("UPDATE answers_warning SET day = day - 1")
    with env.db.transaction():
        env.db.execute("SET LOCAL ROLE surveys_notify")
        env.db.execute("SELECT refresh_answers_warnings()")
    return {r["cycle_id"]: r["state"] for r in env.db.execute("SELECT * FROM answers_warning").fetchall()}


def test_two_short_groups_give_no_warning_and_three_do(env):
    """Everybody here answers in one group, so one group can be known to be short by the reader's own silence."""
    cid = cycle(env)
    assert refresh(env)[cid] == "short"
    for g in range(3):
        answer(env, cid, g, 0, 1, 2)
    answer(env, cid, 4, 0, 1)
    assert refresh(env, new_day=False)[cid] == "short"  # once a day: the answers of today change nothing
    assert refresh(env)[cid] == "ok"
    env.db.execute("UPDATE participant SET done = false WHERE cycle_id = %s AND reviewer = 'r0-0@x.test'", (cid,))
    assert refresh(env)[cid] == "short"


def test_no_warning_never_says_that_everybody_in_a_group_answered(env):
    """HR answers in one group of exactly three and keeps silent. Everybody else has answered, except perhaps one person in
    another group of three: the page is the same either way."""
    cid = cycle(env, groups=6)
    for g in range(6):
        answer(env, cid, g, 0, 1, 2)
    env.db.execute("UPDATE participant SET done = false WHERE cycle_id = %s AND reviewer = 'r0-0@x.test'", (cid,))
    state = refresh(env)[cid]
    env.db.execute("UPDATE participant SET done = false WHERE cycle_id = %s AND reviewer = 'r1-0@x.test'", (cid,))
    assert refresh(env)[cid] == state == "ok"


def test_a_cycle_where_one_person_answers_in_nearly_every_group_has_no_warning(env):
    cid = cycle(env, groups=6)
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE participant SET reviewer = 'r0-0@x.test' WHERE cycle_id = %s AND reviewer LIKE 'r%%-0@x.test'", (cid,))
    assert refresh(env)[cid] == "small"


def test_fewer_than_five_groups_and_the_first_hour(env):
    four = cycle(env, groups=4)
    unreachable = cycle(env, groups=5, size=2)
    fresh = cycle(env, launched="0 seconds")
    states = refresh(env)
    assert states[four] == states[unreachable] == "small"
    assert fresh not in states  # nothing until the first 09:00 after the launch


def test_a_late_person_and_a_reissue_change_nothing(env):
    with older_rules(env.db):  # 0.1.20: a new cycle opens no sent form again
        cid = cycle(env, size=4)
    for g in range(3):
        answer(env, cid, g, 0, 1, 2)
    assert refresh(env)[cid] == "ok"  # two short, one less than the warning needs
    env.db.execute("INSERT INTO late_reviewer_count (cycle_id, reviewee, role, n) VALUES (%s, 't0@x.test', 'peer', 1)",
                   (cid,))
    env.db.execute("INSERT INTO ballot_reissue (cycle_id, reviewer, reviewee, role) "
                   "VALUES (%s, 'r1-3@x.test', 't1@x.test', 'peer')", (cid,))
    assert refresh(env)[cid] == "ok"


def test_marked_done_by_hr_is_not_an_answer(env):
    cid = cycle(env)
    before_owner_rules(env.db, cid)  # cycles with the new rules have no «mark done»
    for g in range(2):
        answer(env, cid, g, 0, 1, 2)
    for g in (2, 3, 4):
        answer(env, cid, g, 0, 1)
        with env.web() as conn:
            assert repo_reissue.mark_done(conn, cid, f"r{g}-2@x.test", f"t{g}@x.test", "peer", HR)
    assert refresh(env)[cid] == "short"


def test_progress_page_shows_one_sentence_without_group_or_count_and_the_web_cannot_recompute(env):
    import psycopg

    many, few = cycle(env), cycle(env, groups=4)
    client = env.client(HR)
    assert SENTENCE not in client.get(f"/app/admin/progress/{many}").text  # a page load computes nothing
    refresh(env)
    page = client.get(f"/app/admin/progress/{many}").text
    note = page.split('id="few-answers">')[1].split("</div>")[0]
    assert SENTENCE in note and "t0" not in note and "5" not in note
    page = client.get(f"/app/admin/progress/{few}").text
    assert NEUTRAL in page and SENTENCE not in page
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        env.sql("SELECT refresh_answers_warnings()")
