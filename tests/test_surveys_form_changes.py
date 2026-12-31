"""Switch `form_changes` (migration 0328): a colleague is taken off a launched list by two people, and nothing anybody
sees tells whether that colleague had already answered. Needs VEILBACK_TEST_PG_ADMIN_URL."""
from datetime import datetime, timezone
from types import SimpleNamespace

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_late_peers import hr_person, mail_run
from test_surveys_peer_lists import INSERT, World, ballot, w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, post, signed
from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_late, repo_reissue, repo_web
from veilback.web.screens import act_as
from veilback.web.screens.nominate import MAX_PEERS

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def switch(w, on, code="form_changes"):  # noqa: F811
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE rule_switch SET is_on = %s WHERE code = %s", (on, code))


def hr_of(w):  # noqa: F811
    """The HR person on the HR list of the cycle that `running` made."""
    return f"people-{w.tag}@x.test"


def running(w, on=True, before=None, **kw):  # noqa: F811
    switch(w, on)
    cid = w.cycle(**kw)
    w.peers(cid, w.a, ["p1", "p2", "p3", "p4"], approved=True)
    hr_person(w)
    w.conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, %s)", (cid, "k-people-" + w.tag))
    if before:
        before(cid)
    w.launch(cid)
    switch(w, False)  # a launched cycle keeps what it was launched with
    return cid


def ask(web, cid, reviewer, actor, reviewee, reason="not_worked", role="peer"):  # noqa: F811
    return web.execute("SELECT ask_form_cancel(%s, %s, %s, %s, %s, '', %s) AS c",
                       (cid, reviewee, reviewer, actor, reason, role)).fetchone()["c"]


def decide(web, cid, reviewer, actor, reviewee, yes=True, role="peer"):  # noqa: F811
    return web.execute("SELECT decide_form_cancel(%s, %s, %s, %s, %s, %s) AS c",
                       (cid, reviewee, reviewer, actor, yes, role)).fetchone()["c"]


def sent(w, web, cid, reviewer):  # noqa: F811
    assert ballot(web, cid, reviewer, w.a) and repo_web.mark_done(web, cid, reviewer, w.a, "peer")


def figures(w, cid):  # noqa: F811
    """Everything counted from the forms: the base of the range, the daily base, the thresholds, the rows."""
    one = lambda sql: w.conn.execute(sql, (cid,)).fetchall()  # noqa: E731
    return (one("SELECT fill_of_base(%s)"), one("SELECT reviewee, reviewer, sent FROM counted_forms(%s) ORDER BY 1, 2"),
            one("SELECT * FROM late_reviewer_counts(%s)"), one("SELECT * FROM low_teams(%s)"),
            one("SELECT reviewer, approved, done, declined FROM participant WHERE cycle_id = %s ORDER BY 1, 2"))


def test_the_same_answer_journal_and_figures_whatever_the_state_of_the_form(w, web, dbname):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    sent(w, web, cid, w.p2)                                   # answered
    assert ballot(web, cid, w.p3, w.a)                        # begun
    assert repo_web.set_declined(web, cid, w.p4, w.a, "peer", True)  # declined; p1 has not touched it
    before = figures(w, cid)
    app = app_on(dbname)
    boss, person = signed(app, w.m), signed(app, hr)
    url = f"/app/form-changes?cycle={cid}"
    assert boss.post("/app/form-changes/ask", data={"cycle": str(cid)}).status_code == 403  # no token
    seen = []
    for p in (w.p1, w.p2, w.p3, w.p4):
        row = {"cycle": str(cid), "reviewee": w.a, "reviewer": p, "role": "peer"}
        one = post(boss, "/app/form-changes/ask", reason="wrong_person", **row)
        two = post(person, "/app/form-changes/decide", yes="1", **row)
        seen.append([(r.status_code, r.headers["location"]) for r in (one, two)])
        twice = post(boss, "/app/form-changes/ask", reason="other", **row)
        assert twice.status_code == 409
    assert all(s == seen[0] for s in seen) and seen[0][1][1].endswith("done=cancelled")
    log = [r[0].replace(p, "X") for p, r in zip(
        (w.p1, w.p2, w.p3, w.p4), w.conn.execute(
            "SELECT detail FROM cycle_audit WHERE cycle_id = %s AND detail LIKE 'form cancelled%%' ORDER BY id", (cid,)))]
    assert len(set(log)) == 1
    page = person.get(url).text
    assert page.count(">Прибрано<") == 4
    assert figures(w, cid) == before  # nothing counted moves, before and after compare equal
    # reminders: no difference either, nobody of the four
    from veilback.jobs.notify_sender import _unfinished
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify"),
                         autocommit=True, row_factory=psycopg.rows.dict_row) as job:
        assert not {w.p1, w.p2, w.p3, w.p4} & set(_unfinished(job, cid))
    # the persons: not sent reads one sentence and opens nothing; sent stays sent
    for p, answered in ((w.p1, False), (w.p2, True), (w.p3, False), (w.p4, False)):
        c = signed(app, p)
        home, mine = c.get("/app/").text, c.get("/app/reviews").text
        assert ("data-cancelled" in mine) is not answered and ("data-cancelled" in home) is not answered
        assert ("Надіслано ✓" in mine) is answered and "Передумали?" not in mine
        if not answered:
            handle = mine  # no link to a form
            assert ">Заповнити<" not in handle
    for p in (w.p1, w.p4):
        assert not ballot(web, cid, p, w.a)
        with pytest.raises(psycopg.errors.RaiseException):  # also past the query
            w.conn.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash) "
                           "VALUES (%s, %s, %s, 'peer', '\\x01')", (cid, p, w.a))
    assert repo_web.mark_done(web, cid, w.p3, w.a, "peer")  # a permit taken before: what it sent is counted


def test_two_people_the_right_ones_until_the_deadline(w, web):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    for stranger in (w.a, w.b, w.p2, w.z, w.hr):  # the reviewee, colleagues, an administrator of the cycle
        assert ask(web, cid, w.p1, stranger, w.a) == "denied" and decide(web, cid, w.p1, stranger, w.a) == "denied"
    assert ask(web, cid, w.p1, w.m, w.a, "because") == "reason"
    assert ask(web, cid, w.a, w.m, w.a) == "status" and ask(web, cid, w.m, hr, w.a) == "status"  # self and manager
    assert ask(web, cid, w.p1, w.m, w.a) == "ok" and decide(web, cid, w.p1, w.m, w.a) == "own"
    assert ballot(web, cid, w.p1, w.a)  # only asked for: the form works
    assert decide(web, cid, w.p1, hr, w.a) == "ok" and decide(web, cid, w.p1, hr, w.a) == "changed"
    assert ask(web, cid, w.p2, hr, w.a) == "ok" and decide(web, cid, w.p2, w.m, w.a, False) == "ok"
    assert ask(web, cid, w.p2, hr, w.a) == "ok"
    w.conn.execute("UPDATE cycle SET closes_at = now() - interval '1 minute' WHERE id = %s", (cid,))
    assert decide(web, cid, w.p2, w.m, w.a) == "deadline" and ask(web, cid, w.p3, w.m, w.a) == "deadline"
    for sql in ("INSERT INTO cancelled_form SELECT * FROM cancelled_form", "DELETE FROM cancelled_form",
                "UPDATE cancelled_form SET confirmed_by = 'x', confirmed_at = now()"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute(sql)


def test_a_second_access_is_neither_given_after_nor_telling_before(w, web):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    sent(w, web, cid, w.p2)
    for p in (w.p1, w.p2):
        assert ask(web, cid, p, w.m, w.a) == "ok" and decide(web, cid, p, hr, w.a) == "ok"
        with pytest.raises(repo_reissue.Refused):
            repo_reissue.reissue(web, cid, p, w.a, "peer", hr)
    assert repo_reissue.reissue_counts(w.conn, cid) == {}
    assert len({r[0] for r in w.conn.execute(
        "SELECT detail FROM cycle_audit WHERE cycle_id = %s AND action = 'ballot_reissue'", (cid,))}) == 1
    # given before the cancel: the one answer more is taken back while the form cannot bring two
    assert ballot(web, cid, w.p3, w.a)
    repo_reissue.reissue(web, cid, w.p3, w.a, "peer", hr)
    left = "SELECT reviewee, role, r FROM cancelled_reissue_counts(%s)"
    assert w.conn.execute(left, (cid,)).fetchall() == []
    assert ask(web, cid, w.p3, w.m, w.a) == "ok" and decide(web, cid, w.p3, hr, w.a) == "ok"
    assert w.conn.execute(left, (cid,)).fetchall() == [(w.a, "peer", 1)]


def test_with_the_switch_off_there_is_nothing_new(w, web, dbname):  # noqa: F811
    cid = running(w, on=False)
    switch(w, True)  # turned on after the launch: not for this cycle
    hr = hr_of(w)
    assert ask(web, cid, w.p1, w.m, w.a) == "denied" and ask(web, cid, w.p1, hr, w.a) == "denied"
    app = app_on(dbname)
    boss = signed(app, w.m)
    assert boss.get(f"/app/form-changes?cycle={cid}").status_code == 404
    lists = boss.get(f"/app/nominate?cycle={cid}").text
    assert 'id="list-frozen"' in lists and "list-changes" not in lists and "form-changes" not in lists
    mine = signed(app, w.p1).get("/app/reviews").text
    assert "data-cancelled" not in mine
    switch(w, False)


def test_the_list_marks_the_removed_one_and_it_is_not_proposed_again(w, web, dbname):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    assert ask(web, cid, w.p1, w.m, w.a) == "ok" and decide(web, cid, w.p1, hr, w.a) == "ok"
    boss = signed(app_on(dbname), w.m)
    page = boss.get(f"/app/nominate?cycle={cid}").text
    assert 'id="list-changes"' in page and "form-changes?cycle=" in page and page.count(">Прибрано<") == 1
    assert repo_late.request_peers(web, cid, w.a, [w.p1], w.m, MAX_PEERS) == "twice"  # not added a second time
    from veilback.web import repo_copy
    w.finish(cid)
    rows = [r["reviewer"] for r in repo_copy._source_rows(web, cid, True) if r["role"] == "peer"]
    assert sorted(rows) == sorted([w.p2, w.p3, w.p4])


RIGHT = "SELECT form_change_right(%s, %s, %s) AS r"


def test_hr_only_from_the_list_of_the_cycle_and_only_with_the_current_rules(w, web, dbname):  # noqa: F811
    cid = running(w)
    other = f"other-{w.tag}@x.test"  # the HR right, not on the list of this cycle
    w.conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'Other', %s)", (other, "k-o-" + w.tag))
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)", (other, "k-o-" + w.tag))
    right = lambda who: web.execute(RIGHT, (cid, w.a, who)).fetchone()["r"]  # noqa: E731
    assert right(hr_of(w)) == "confirm" and right(other) is None
    assert signed(app_on(dbname), other).get(f"/app/form-changes?cycle={cid}").status_code == 404
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET owner_rules = false WHERE id = %s", (cid,))
    assert right(hr_of(w)) is None and right(w.m) == "confirm"  # the manager's own right stays


def test_the_additional_approver_confirms_when_hr_alone_asked_and_there_is_no_manager(w, web):  # noqa: F811
    def no_manager(cid):
        w.conn.execute("DELETE FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'manager'", (cid, w.a))
        w.conn.execute("UPDATE directory SET manager_email = NULL WHERE work_email = %s", (w.a,))
        w.conn.execute("UPDATE cycle SET late_approver = %s WHERE id = %s", (w.z, cid))

    cid = running(w, before=no_manager)
    hr = hr_of(w)
    assert web.execute(RIGHT, (cid, w.a, w.z)).fetchone()["r"] == "confirm"
    assert ask(web, cid, w.p1, hr, w.a) == "ok" and decide(web, cid, w.p1, hr, w.a) == "own"
    assert decide(web, cid, w.p1, w.z, w.a) == "ok"
    assert ask(web, cid, w.p2, w.z, w.a) == "ok" and decide(web, cid, w.p2, w.z, w.a) == "own"  # never who asked


@pytest.mark.parametrize("hr, approver, offered", [(True, False, True), (False, False, False), (False, True, True)])
def test_where_nobody_else_can_confirm_the_page_says_so(w, web, dbname, hr, approver, offered):  # noqa: F811
    def before(cid):
        if not hr:
            w.conn.execute("DELETE FROM cycle_hr_viewer WHERE cycle_id = %s", (cid,))
        if approver:
            w.conn.execute("UPDATE cycle SET late_approver = %s WHERE id = %s", (w.z, cid))

    cid = running(w, before=before)
    page = signed(app_on(dbname), w.m).get(f"/app/form-changes?cycle={cid}").text
    assert ("Попросити прибрати" in page) is offered and ("data-nobody-confirms" in page) is not offered


def test_the_form_of_the_named_role_is_the_one_taken(w, web, dbname):  # noqa: F811
    def both(cid):
        w.conn.execute(INSERT, (cid, w.a, w.p1, "report", True, w.a))

    cid = running(w, before=both)
    boss, person = signed(app_on(dbname), w.m), signed(app_on(dbname), hr_of(w))
    row = {"cycle": str(cid), "reviewee": w.a, "reviewer": w.p1}
    marked = "SELECT role, confirmed_at IS NOT NULL AS done FROM cancelled_form WHERE cycle_id = %s ORDER BY role"
    for role in ("report", "peer"):
        assert post(boss, "/app/form-changes/ask", reason="wrong_role", role=role, **row).status_code == 303
    assert w.conn.execute(marked, (cid,)).fetchall() == [("peer", False), ("report", False)]
    assert post(person, "/app/form-changes/decide", yes="1", role="report", **row).status_code == 303
    assert w.conn.execute(marked, (cid,)).fetchall() == [("peer", False), ("report", True)]
    assert 'name="role" value="peer"' in person.get(f"/app/form-changes?cycle={cid}").text


def test_one_letter_and_a_count_for_those_who_can_confirm(w, web, dbname, monkeypatch):  # noqa: F811
    sent_out = []
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
    cid = running(w)
    hr = hr_of(w)

    def told():
        return mail_run(dbname, datetime.now(timezone.utc), n.FORM_CHANGE_WAIT, cid)

    assert told() == []
    assert ask(web, cid, w.p1, w.m, w.a) == "ok"
    assert told() == [hr] and told() == [hr]  # not who asked, and not again

    def send(url, payload, **kw):
        sent_out.append(payload)
        return SimpleNamespace(status="sent")

    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify"),
                         autocommit=True, row_factory=psycopg.rows.dict_row) as job:
        notify_sender.send_pending(job, datetime.now(timezone.utc), {
            "webhook_url": "u", "link": "https://surveys.test/app/", "mode": "live", "allowlist": None, "secret": None,
            "dev_env": False}, send=send)
    [letter] = [p for p in sent_out if p["kind"] == n.FORM_CHANGE_WAIT and str(cid) in p["text"]]
    assert f"form-changes?cycle={cid}" in letter["text"]
    assert not any(x in letter["text"] for x in (w.p1, w.a, "відповід", "надісла"))
    app = app_on(dbname)
    note = "Чекають на ваше підтвердження: 1"
    assert note in signed(app, hr).get(f"/app/nominate?cycle={cid}").text
    mine = signed(app, w.m)  # asked by them: nothing to confirm
    assert note not in mine.get(f"/app/nominate?cycle={cid}").text and note not in mine.get(f"/app/team?cycle={cid}").text
    assert ask(web, cid, w.p2, hr, w.a) == "ok"
    assert note in mine.get(f"/app/nominate?cycle={cid}").text and note in mine.get(f"/app/team?cycle={cid}").text


def test_no_decision_while_acting_as_somebody(w, web):  # noqa: F811
    cid = running(w)
    assert ask(web, cid, w.p1, w.m, w.a) == "ok"
    web.execute("SET surveys.act_as = 'test'")
    assert decide(web, cid, w.p1, hr_of(w), w.a) == "denied" and decide(web, cid, w.p1, w.m, w.a, False) == "denied"
    web.execute("RESET surveys.act_as")
    assert decide(web, cid, w.p1, hr_of(w), w.a) == "ok"
    assert "/app/form-changes/decide" in act_as.REFUSED


def test_a_refused_request_keeps_the_note_and_the_own_list_says_who_removes(w, web, dbname):  # noqa: F811
    cid = running(w)
    app = app_on(dbname)
    answer = post(signed(app, w.m), "/app/form-changes/ask", cycle=str(cid), reviewee=w.a, reviewer=w.p1, role="peer",
                  reason="", note="двічі у списку")
    assert answer.status_code == 409 and 'value="двічі у списку"' in answer.text and "<details open>" in answer.text
    assert "Прибрати колегу може керівник або HR" in signed(app, w.a).get(f"/app/nominate?cycle={cid}").text


def back_ask(web, cid, reviewer, actor, reviewee, note="помилка", role="peer"):  # noqa: F811
    return web.execute("SELECT ask_form_restore(%s, %s, %s, %s, %s, %s) AS c",
                       (cid, reviewee, reviewer, actor, note, role)).fetchone()["c"]


def back(web, cid, reviewer, actor, reviewee, yes=True, role="peer"):  # noqa: F811
    return web.execute("SELECT decide_form_restore(%s, %s, %s, %s, %s, %s) AS c",
                       (cid, reviewee, reviewer, actor, yes, role)).fetchone()["c"]


def removed(w, web, cid, reviewer):  # noqa: F811
    assert ask(web, cid, reviewer, w.m, w.a) == "ok" and decide(web, cid, reviewer, hr_of(w), w.a) == "ok"


def test_the_undo_has_the_rights_and_rules_of_the_removal(w, web):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    assert back_ask(web, cid, w.p1, w.m, w.a) == "status"  # nothing removed
    removed(w, web, cid, w.p1)
    for stranger in (w.a, w.b, w.p2, w.z, w.hr):
        assert back_ask(web, cid, w.p1, stranger, w.a) == "denied" and back(web, cid, w.p1, stranger, w.a) == "denied"
    assert back_ask(web, cid, w.p1, w.m, w.a, "  ") == "reason" and back_ask(web, cid, w.p1, w.m, w.a, "x" * 201) == "reason"
    web.execute("SET surveys.act_as = 'test'")
    assert back_ask(web, cid, w.p1, w.m, w.a) == "denied"
    web.execute("RESET surveys.act_as")
    assert back_ask(web, cid, w.p1, w.m, w.a) == "ok" and back_ask(web, cid, w.p1, hr, w.a) == "twice"
    assert back(web, cid, w.p1, w.m, w.a) == "own" and not ballot(web, cid, w.p1, w.a)  # only asked: still removed
    web.execute("SET surveys.act_as = 'test'")
    assert back(web, cid, w.p1, hr, w.a) == "denied"
    web.execute("RESET surveys.act_as")
    assert back(web, cid, w.p1, hr, w.a, False) == "ok" and back(web, cid, w.p1, hr, w.a) == "changed"
    assert not ballot(web, cid, w.p1, w.a)  # declined: still removed
    assert back_ask(web, cid, w.p1, hr, w.a) == "ok"
    w.conn.execute("UPDATE cycle SET closes_at = now() - interval '1 minute' WHERE id = %s", (cid,))
    assert back(web, cid, w.p1, w.m, w.a) == "deadline" and back_ask(web, cid, w.p1, w.m, w.a) == "deadline"
    with w.conn.transaction():  # closed, the aggregation may run: nothing comes back
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET status = 'closed', closes_at = now() + interval '1 day' WHERE id = %s", (cid,))
    assert back(web, cid, w.p1, w.m, w.a) in ("denied", "status")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("DELETE FROM restored_form")
    assert "/app/form-changes/undo/ask" in act_as.REFUSED and "/app/form-changes/undo/decide" in act_as.REFUSED


def test_after_the_undo_the_form_works_and_nothing_tells_whether_it_was_sent(w, web, dbname):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    sent(w, web, cid, w.p2)
    before = figures(w, cid)
    app = app_on(dbname)
    boss, person = signed(app, w.m), signed(app, hr)
    seen = []
    for p in (w.p1, w.p2):
        removed(w, web, cid, p)
        row = {"cycle": str(cid), "reviewee": w.a, "reviewer": p, "role": "peer"}
        one = post(boss, "/app/form-changes/undo/ask", note="не та людина", **row)
        assert "Просять повернути" in person.get(f"/app/form-changes?cycle={cid}").text
        two = post(person, "/app/form-changes/undo/decide", yes="1", **row)
        seen.append([(r.status_code, r.headers["location"]) for r in (one, two)])
    assert seen[0] == seen[1] and seen[0][1][1].endswith("done=restored")
    log = {r[0].replace(w.p1, "X").replace(w.p2, "X") for r in w.conn.execute(
        "SELECT detail FROM cycle_audit WHERE cycle_id = %s AND detail LIKE 'form reopened%%'", (cid,))}
    assert len(log) == 1
    assert figures(w, cid) == before
    assert ballot(web, cid, w.p1, w.a)
    assert "data-cancelled" not in signed(app, w.p1).get("/app/reviews").text
    assert "Надіслано ✓" in signed(app, w.p2).get("/app/reviews").text
    from veilback.jobs.notify_sender import _unfinished
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify"),
                         autocommit=True, row_factory=psycopg.rows.dict_row) as job:
        assert w.p1 in _unfinished(job, cid) and w.p2 not in _unfinished(job, cid)


def test_a_group_once_touched_stays_touched(w, web):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    touched = "SELECT reviewee, role, n FROM cancelled_group_counts(%s)"
    for _ in range(2):  # remove and undo, twice
        removed(w, web, cid, w.p1)
        assert w.conn.execute(touched, (cid,)).fetchall() == [(w.a, "peer", 1)]
        assert back_ask(web, cid, w.p1, hr, w.a) == "ok" and back(web, cid, w.p1, w.m, w.a) == "ok"
        assert w.conn.execute(touched, (cid,)).fetchall() == [(w.a, "peer", 0)]
    assert ask(web, cid, w.p1, w.m, w.a) == "ok" and decide(web, cid, w.p1, hr, w.a, False) == "ok"
    assert w.conn.execute(touched, (cid,)).fetchall() == [(w.a, "peer", 0)]


def test_undo_with_a_second_access_and_a_replacement(w, web):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    assert ballot(web, cid, w.p1, w.a)
    repo_reissue.reissue(web, cid, w.p1, w.a, "peer", hr)
    removed(w, web, cid, w.p1)
    assert repo_late.request_peers(web, cid, w.a, [w.b], w.m, MAX_PEERS) == "ok"  # the replacement
    assert repo_late.approve_peers(web, cid, w.a, [w.b], hr, MAX_PEERS) == "ok"
    late = repo_late.late_counts(web, cid)
    assert back_ask(web, cid, w.p1, w.m, w.a) == "ok" and back(web, cid, w.p1, hr, w.a) == "ok"
    assert repo_late.late_counts(web, cid) == late == {(w.a, "peer"): 1}  # both kept, the late-add rule stays
    assert w.conn.execute("SELECT * FROM cancelled_reissue_counts(%s)", (cid,)).fetchall() == []
    assert repo_reissue.reissue_counts(w.conn, cid) == {(w.a, "peer"): 1}
    assert ballot(web, cid, w.p1, w.a) and ballot(web, cid, w.b, w.a)


def test_the_person_is_told_the_same_way_and_the_waiting_undo_reaches_the_second_person(w, web, dbname, monkeypatch):  # noqa: F811
    out = []
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
    cid = running(w)
    hr = hr_of(w)
    sent(w, web, cid, w.p2)
    removed(w, web, cid, w.p1)
    removed(w, web, cid, w.p2)

    def told(kind):
        return sorted(mail_run(dbname, datetime.now(timezone.utc), kind, cid))

    assert told(n.FORM_REOPENED) == []
    assert back_ask(web, cid, w.p1, w.m, w.a) == "ok"
    assert told(n.FORM_CHANGE_WAIT) == [hr]
    assert "Чекають на ваше підтвердження: 1" in signed(app_on(dbname), hr).get(f"/app/nominate?cycle={cid}").text
    assert back(web, cid, w.p1, hr, w.a) == "ok"
    assert back_ask(web, cid, w.p2, hr, w.a) == "ok" and back(web, cid, w.p2, w.m, w.a) == "ok"
    assert told(n.FORM_REOPENED) == sorted([w.p1, w.p2])

    def send(url, payload, **kw):
        out.append(payload)
        return SimpleNamespace(status="sent")

    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify"),
                         autocommit=True, row_factory=psycopg.rows.dict_row) as job:
        notify_sender.send_pending(job, datetime.now(timezone.utc), {
            "webhook_url": "u", "link": "https://surveys.test/app/", "mode": "live", "allowlist": None, "secret": None,
            "dev_env": False}, send=send)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    letters = [p for p in out if p["kind"] == n.FORM_REOPENED and name in p["text"] and "app/reviews" in p["text"]]
    assert len(letters) == 2 and len({p["text"] for p in letters}) == 1  # sent or not: the same words


@pytest.mark.parametrize("small, gone, says", [
    (False, 0, "знадобиться на одну відповідь більше"),
    (False, 1, "У цій групі три людини"),
    (False, 2, "У цій групі менше трьох людей"),
    (True, 0, "покажуть лише від 3 відповідей"),
    (True, 1, "лишиться менше трьох людей. Якщо відповідей буде менше трьох"),
    (True, 2, "лишиться менше трьох людей"),
])
def test_before_the_confirm_button_the_page_says_what_happens_to_the_group(w, web, dbname, small, gone, says):  # noqa: F811
    switch(w, small, "small_groups")
    cid = running(w)
    switch(w, False, "small_groups")
    hr = hr_of(w)
    for p in (w.p1, w.p2)[:gone]:
        removed(w, web, cid, p)
    assert ask(web, cid, w.p4, w.m, w.a) == "ok"
    app = app_on(dbname)
    page = signed(app, hr).get(f"/app/form-changes?cycle={cid}").text
    note = page.split("data-group-effect>")[1].split("</div>")[0]
    assert says in note and page.index("data-group-effect") < page.index('value="1">Підтвердити')
    assert ("Заміна людини в групі з трьох" in note) is (small and gone == 1)
    assert "data-group-effect" not in signed(app, w.m).get(f"/app/form-changes?cycle={cid}").text  # asked by them
