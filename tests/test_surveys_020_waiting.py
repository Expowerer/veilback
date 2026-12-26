"""Business-logic fixes of 0.1.20 around the launch: lists of peers that wait are said aloud, letters are not repeated, people
added by hand and the only person of HR are named. Needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_guards import web_conn
from test_surveys_peer_lists import w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, post, signed
from older_cycle import older_rules
from veilback.core import notify as n
from veilback.jobs import notify_sender
from veilback.web import repo_nominate, repo_web

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
CFG = {"webhook_url": "https://x.test", "mode": "live", "allowlist": [], "link": "https://s/app/", "secret": "s", "dev_env": False}


@pytest.fixture
def run(admin, dbname, monkeypatch):  # noqa: F811
    """One pass of the mail job: [(kind, recipient, subject, text)] of what went out about this cycle (the database is shared by the
    tests of the module)."""
    monkeypatch.setattr(notify_sender.wiring, "notifier", lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))

    def go(cid, now=None, send=True):
        now, sent = now or datetime.now(timezone.utc), []
        with web_conn(dbname, role="surveys_notify") as conn:
            notify_sender.queue_events(conn, now)
            if send:
                notify_sender.send_pending(conn, now, CFG, send=lambda url, p, **kw: sent.append(p) or SimpleNamespace(status="sent"))
        return [(p["kind"], p["recipient_email"], p["subject"], p["text"]) for p in sent
                if p["cycle_name"] == admin.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]]
    return go


def synced(w):
    w.conn.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x ON CONFLICT DO NOTHING")


# ---- lists that wait
def test_whoever_approves_gets_one_letter_that_lists_wait(w, web, run):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"])  # b chose nobody: that list waits too
    w.launch_older(cid)
    waits = [m for m in run(cid) if m[0] == n.LISTS_WAIT]
    assert [m[1] for m in waits] == [w.m] and f"/app/nominate?cycle={cid}" in waits[0][3]
    assert f"A {w.tag}" not in waits[0][3] and not any(ch.isdigit() for ch in waits[0][3].split("https://")[0].replace(w.tag, ""))
    assert not [m for m in run(cid) if m[0] == n.LISTS_WAIT]
    # the named approver instead of the manager; nobody where only an admin may finish the lists
    other = w.cycle(mode="approver", approver=w.z)
    w.launch_older(other)
    closed = w.cycle(peers_open=False)
    w.peers(closed, w.a, ["p1"])
    w.launch_older(closed)
    assert [m[1] for m in run(other) if m[0] == n.LISTS_WAIT] == [w.z]


def test_no_letter_about_lists_that_were_approved_meanwhile(w, web, run):
    cid = w.cycle(people=("a",))
    w.peers(cid, w.a, ["p1"])
    w.launch(cid)
    run(cid, send=False)
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1]) == "ok"
    assert not [m for m in run(cid) if m[0] == n.LISTS_WAIT]


def test_the_admins_letter_says_that_lists_wait_and_no_more(w, web, run):
    letter = lambda **kw: n.render_letter([], [{"name": "c", "range": "few", "deadline": None, **kw}], "l", "a")[1]  # noqa: E731
    assert "не погоджені списки колег" in letter(lists_wait=True) and "списки" not in letter(lists_wait=False)
    cid = w.cycle(people=("a",))
    w.launch(cid)
    ask = "SELECT peer_lists_wait(%s)"
    assert w.conn.execute(ask, (cid,)).fetchone()[0]
    w.conn.execute("DELETE FROM directory WHERE work_email = %s", (w.a,))  # who left waits for nothing
    assert not w.conn.execute(ask, (cid,)).fetchone()[0]


def test_an_unconfirmed_list_is_shown_to_the_manager_after_the_launch_and_named_at_the_closing(w, web, dbname):  # noqa: F811
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"])
    web.execute("INSERT INTO peer_list (cycle_id, reviewee, prefilled) VALUES (%s, %s, true)", (cid, w.a))
    synced(w)

    def asked():
        return next((c for c in repo_web.list_peer_choices(web, w.m) if c["id"] == cid), None)

    assert asked() is None  # in the draft it is the person's turn
    w.launch(cid)
    assert asked()["to_decide"]
    app = app_on(dbname)
    boss, hr = signed(app, w.m), signed(app, w.hr)
    page = boss.get(f"/app/team?cycle={cid}").text.split('id="lists-wait"')[1]
    assert f"<b>A {w.tag}</b>: колеги з минулого циклу, людина їх не підтвердила" in page
    assert f"<b>B {w.tag}</b>: список порожній" in page
    edit = f"/app/admin/cycles/{cid}"
    assert 'id="close-lists-wait"' in hr.get(edit).text
    assert post(boss, "/app/nominate/approve-list", cycle=str(cid), reviewee=w.a, seen=[w.p1, w.p2, w.p3]).status_code == 303
    assert asked()["adds"]  # b's empty list
    assert repo_nominate.add_peer(web, cid, w.b, w.p1, w.m, True, 50)
    assert repo_nominate.approve_list(web, cid, w.b, w.m, [w.p1]) == "ok"
    assert asked() is None and 'id="close-lists-wait"' not in hr.get(edit).text


# ---- a form that comes later
def test_a_later_form_has_its_own_letter_once_a_day(w, web, run):
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "z"])
    w.peers(cid, w.b, ["p1", "p2"])
    w.launch_older(cid)

    def letters(now=None):
        return sorted((to, "ще форма" in subject) for kind, to, subject, _ in run(cid, now) if kind == n.LAUNCHED)

    assert letters() == [(who, False) for who in sorted((w.a, w.b, w.m))]
    assert repo_nominate.approve_list(web, cid, w.a, w.m, [w.p1, w.z]) == "ok"
    assert letters() == [(who, False) for who in sorted((w.p1, w.z))]  # their first letter about this cycle
    assert repo_nominate.approve_list(web, cid, w.b, w.m, [w.p1, w.p2]) == "ok"
    assert letters() == [(w.p2, False)]  # p1 had one today
    tomorrow = datetime.now(n.KYIV) + timedelta(days=1)
    assert letters(tomorrow.replace(hour=0, minute=10)) == []  # not at night
    assert letters(tomorrow.replace(hour=10, minute=5)) == [(w.p1, True)]
    assert letters(tomorrow.replace(hour=12)) == []


def test_two_lists_approved_together_bring_one_letter(w, web, run):
    cid = w.cycle()
    for who in (w.a, w.b):
        w.peers(cid, who, ["p1"])
    w.launch_older(cid)
    run(cid)
    for who in (w.a, w.b):
        assert repo_nominate.approve_list(web, cid, who, w.m, [w.p1]) == "ok"
    assert [m[1] for m in run(cid) if m[0] == n.LAUNCHED] == [w.p1]
    assert not [m for m in run(cid, datetime.now(n.KYIV).replace(hour=11) + timedelta(days=1)) if m[0] == n.LAUNCHED]


# ---- people added by hand
def test_a_reviewer_added_by_hand_is_named_before_the_launch_and_gets_no_letters(w, web, run, dbname):
    cid = w.cycle()
    for who, mail in (("p1", w.p1), ("m", w.m)):  # one peer, and the manager of both people
        w.conn.execute("INSERT INTO manual_person (person_key, work_email, display_name, added_by) VALUES (%s, %s, 'x', 'hr')",
                       (f"hand:{who}-{w.tag}", mail))
        w.conn.execute("UPDATE directory SET person_key = %s WHERE work_email = %s", (f"hand:{who}-{w.tag}", mail))
    w.peers(cid, w.a, ["p1", "p2"], approved=True)
    synced(w)
    hr = signed(app_on(dbname, real_cycles=True), w.hr)
    for path in ("launch", "people"):
        note = hr.get(f"/app/admin/cycles/{cid}/{path}").text.split('id="by-hand"')[1].split("</div>")[0]
        assert "(2)" in note and f"M {w.tag}, P1 {w.tag}" in note and f"P2 {w.tag}" not in note, path
    w.launch_older(cid)
    assert {(kind, to) for kind, to, _, _ in run(cid)} == {(n.LAUNCHED, w.a), (n.LAUNCHED, w.b), (n.LAUNCHED, w.p2)}
    w.conn.execute("UPDATE manual_person SET joined_at = now() WHERE work_email = %s", (w.p1,))  # the HR system has them now
    assert (n.LAUNCHED, w.p1) in {(kind, to) for kind, to, _, _ in run(cid)}
    assert 'id="by-hand"' not in hr.get(f"/app/admin/cycles/{cid}/people").text  # nothing about a running cycle


# ---- who checks the report of HR
def test_the_launch_page_says_when_nobody_can_check_the_report_of_hr(w, web, dbname):
    cid = w.cycle(people=("a", "z"))
    synced(w)
    w.conn.execute("DELETE FROM directory_grant WHERE scope = 'surveys_hr'")
    page = lambda: signed(app_on(dbname, real_cycles=True), w.hr).get(f"/app/admin/cycles/{cid}/launch").text  # noqa: E731
    assert "Права HR зараз не має ніхто" in page()

    def grant(who, letter):
        w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)", (who, f"k-{letter}-{w.tag}"))
    grant(w.z, "z")
    note = page().split('id="no-free-hr"')[1].split("</div>")[0]
    assert "Єдину людину" in note and f"Z {w.tag}" in note
    grant(w.p4, "p4")
    assert 'id="no-free-hr"' not in page()


# ---- own lists, proposals, wording
def test_an_admin_with_a_manager_does_not_approve_the_own_list_by_a_direct_request(w, web, dbname):
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.m, w.hr))
    synced(w)
    hr = signed(app_on(dbname), w.hr)
    for mode, approver in (("employee", None), ("manager", None), ("admin", None), ("approver", w.z)):
        cid = w.cycle(mode=mode, approver=approver, people=("a", "hr") if mode != "approver" else ("a",))
        if mode == "approver":
            w.conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'self', true)", (cid, w.hr, w.hr))
        w.peers(cid, w.hr, ["p1"])
        one = {"cycle": str(cid), "reviewee": w.hr}
        assert post(hr, "/app/nominate/decide", **one, reviewer=w.p1, action="approve").status_code == 403, mode
        assert post(hr, "/app/nominate/approve-list", **one, seen=[w.p1]).status_code == 403, mode
        if mode == "manager":  # added there = approved at once
            assert post(hr, "/app/nominate/add", **one, colleague=w.p2).status_code == 403
        w.launch(cid)
        assert repo_nominate.approve_list(web, cid, w.hr, w.hr, [w.p1]) == "denied", mode
        assert mode == "admin" or repo_nominate.approve_list(web, cid, w.hr, w.z if approver else w.m, [w.p1]) == "ok", mode
    w.conn.execute("UPDATE directory SET manager_email = NULL WHERE work_email = %s", (w.hr,))  # nobody above
    cid = w.cycle(people=("hr",))
    w.peers(cid, w.hr, ["p1"])
    assert repo_nominate.approve_list(web, cid, w.hr, w.hr, [w.p1]) == "denied"  # the cycle still names a manager (0241)
    w.conn.execute("DELETE FROM participant WHERE cycle_id = %s AND role = 'manager'", (cid,))
    assert repo_nominate.approve_list(web, cid, w.hr, w.hr, [w.p1]) == "ok"
    assert repo_nominate.peer_lists(web, cid)[w.hr]["approved_role"] == "hr"
    page = hr.get(f"/app/nominate?cycle={cid}").text
    assert "(адміністратор)" in page and "(HR)" not in page


def test_peers_are_proposed_only_where_people_choose_and_only_from_a_cycle_of_the_same_kind(w, web):
    last = w.cycle(people=("a",))
    w.peers(last, w.a, ["p1", "p2"], approved=True)
    w.launch(last)
    w.finish(last)

    def proposed(mode, **kw):
        cid = w.cycle(mode=mode, approver=w.z if mode == "approver" else None, people=("a",))
        return repo_nominate.prefill(web, cid, [w.a], w.hr, **kw)

    assert [proposed(m) for m in ("employee", "approver", "manager", "admin")] == [1, 1, 0, 0]
    assert proposed("employee", real=True) == 0  # a test cycle never feeds a real one
    w.conn.execute("SET session_replication_role = replica")
    w.conn.execute("UPDATE cycle SET real_run = true WHERE id = %s", (last,))
    w.conn.execute("SET session_replication_role = origin")
    assert (proposed("employee", real=True), proposed("employee")) == (1, 0)


def test_the_counter_of_waiting_lists_leaves_out_who_left(w, web):
    cid = w.cycle()
    w.launch(cid)
    waits = lambda: sum(x["waits"] for x in repo_nominate.peer_lists(web, cid).values())  # noqa: E731
    assert waits() == 2
    w.conn.execute("DELETE FROM directory WHERE work_email = %s", (w.b,))
    assert waits() == 1

def test_the_letters_about_lists_go_to_the_manager_the_cycle_names(w, run):
    cid = w.cycle(people=("a",))
    w.conn.execute("UPDATE participant SET reviewer = %s WHERE cycle_id = %s AND role = 'manager'", (w.z, cid))
    w.launch(cid)
    assert [m[1] for m in run(cid) if m[0] == n.LISTS_WAIT] == [w.z]  # not the directory's manager, who is refused
    w.conn.execute("UPDATE peer_list SET entered_by = %s, entered_role = 'self', entered_at = now() WHERE cycle_id = %s",
                   (w.a, cid))
    assert w.conn.execute("SELECT email FROM peer_approval_waiting(false) WHERE cycle_id = %s",
                          (cid,)).fetchall() == [(w.z,)]


def test_a_real_cycle_asks_about_lists_only_after_the_code_is_announced(w):
    cid = w.cycle(people=("a",))
    w.launch(cid)  # nobody chose: the list is held
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
    asked = "SELECT email FROM peer_choice_waiting() WHERE cycle_id = %s"
    assert w.conn.execute(asked, (cid,)).fetchall() == []
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("INSERT INTO cycle_code_announced (cycle_id, idx, holder_email, announced_at) "
                       "VALUES (%s, 1, 'h@x.test', now())", (cid,))
    assert w.conn.execute(asked, (cid,)).fetchall() == [(w.a,)]

