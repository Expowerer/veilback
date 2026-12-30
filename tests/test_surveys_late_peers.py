"""Choosing several colleagues at once, adding colleagues to a launched list with an approval (0260), and the choices of
who is reviewed. The database tests need VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_peer_lists import World, w, web  # noqa: F401  (fixtures)
from test_surveys_020_letters import mail_run
from test_surveys_020_waiting import CFG
from test_surveys_guards import web_conn
from test_surveys_people import app_on, post, selected, signed
from veilback.core import notify as n, people
from veilback.jobs import notify_sender
from veilback.web import repo_cycles, repo_late, repo_web
from veilback.web.screens.nominate import MAX_PEERS, pick_colleagues

pg = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")

PEOPLE = [{"work_email": f"{n}@x.test", "display_name": n.title()} for n in ("ann", "bob", "cid", "dee")]


def test_several_colleagues_are_taken_all_or_none():
    picked, error = pick_colleagues(["bob@x.test", "Cid"], PEOPLE, "ann@x.test", [])
    assert (picked, error) == (["bob@x.test", "cid@x.test"], None)
    for texts, current in ((["bob@x.test", "bob@x.test"], []), (["bob@x.test", "ann@x.test"], []),
                           (["bob@x.test", "cid@x.test"], ["cid@x.test"]),
                           (["bob@x.test", "cid@x.test"], [f"{i}@x" for i in range(MAX_PEERS - 1)])):  # one too many
        picked, error = pick_colleagues(texts, PEOPLE, "ann@x.test", current)
        assert picked == [] and error.startswith(texts[1])
    assert pick_colleagues([], PEOPLE, "ann@x.test", []) == ([], "Оберіть колегу зі списку.")


def test_managers_and_everybody_else():
    directory = [{"email": "boss", "manager": "boss"}, {"email": "lead", "manager": "boss"},
                 {"email": "dev", "manager": "lead"}, {"email": "solo", "manager": "solo"}]
    assert people.by_role(directory) == (["boss", "lead"], ["dev", "solo"])


def launched(w, mode="employee", **kw):  # noqa: F811
    cid = w.cycle(mode, **kw)
    w.peers(cid, w.a, ["p1"], approved=True)
    w.launch(cid)  # a list whose names are all approved does not wait
    return cid


def hr_person(w):  # noqa: F811
    """A person with the HR right only (w.hr of the helper is the administrator)."""
    email = f"people-{w.tag}@x.test"
    w.conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, 'People', %s)",
                   (email, "k-people-" + w.tag))
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                   (email, "k-people-" + w.tag))
    return email


@pg
def test_asked_by_the_person_approved_by_the_manager_and_refused_to_the_others(w, web):  # noqa: F811
    cid = launched(w)
    # who may ask: the person and who may approve; a colleague and the manager of somebody else may not
    w.conn.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (w.z, w.p4))
    for stranger in (w.p1, w.z, w.b):
        assert repo_late.request_peers(web, cid, w.a, [w.p2], stranger, MAX_PEERS) == "denied"
        assert repo_late.approve_peers(web, cid, w.a, [w.p2], stranger, MAX_PEERS) == "denied"
        assert repo_late.withdraw_peer(web, cid, w.a, w.p2, stranger) == "denied"
    assert repo_late.request_peers(web, cid, w.a, [w.p2, w.p3], w.a, MAX_PEERS) == "ok"
    assert set(w.rows(cid, w.a)) == {w.p1}  # nothing in the cycle before the approval
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], w.a, MAX_PEERS) == "denied"  # never the own list
    assert repo_late.approve_peers(web, cid, w.a, [w.p2, w.p4], w.m, MAX_PEERS) == "changed"  # all or none
    assert repo_late.approve_peers(web, cid, w.a, [w.p2, w.p3], w.m, MAX_PEERS) == "ok"
    assert w.rows(cid, w.a) == {w.p1: True, w.p2: True, w.p3: True}
    assert repo_late.late_counts(web, cid) == {(w.a, "peer"): 2}  # the threshold rose with each
    assert repo_late.requests(web, cid) == {}
    log = w.conn.execute("SELECT action, actor FROM cycle_audit WHERE cycle_id = %s AND action = 'late_add'", (cid,)).fetchall()
    assert log == [("late_add", w.m)] * 2
    # the web role cannot write the requests itself
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("INSERT INTO late_peer_request VALUES (%s, %s, %s, %s)", (cid, w.a, w.p4, w.a))


@pg
def test_hr_approves_instead_only_with_the_right_and_an_administrator_of_the_cycle_never(w, web):  # noqa: F811
    cid = launched(w)
    who = hr_person(w)
    assert repo_late.request_peers(web, cid, w.a, [w.p2, w.p3], w.a, MAX_PEERS) == "ok"
    w.conn.execute("DELETE FROM directory_grant WHERE person_key = %s", ("k-people-" + w.tag,))
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], who, MAX_PEERS) == "denied"  # HR without the right
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_hr', %s)",
                   (who, "k-people-" + w.tag))
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], who, MAX_PEERS) == "ok"
    # the administrator of the cycle neither approves, asks nor takes back
    assert repo_late.right(web, cid, w.a, w.hr) is None
    assert repo_late.approve_peers(web, cid, w.a, [w.p3], w.hr, MAX_PEERS) == "denied"
    assert repo_late.request_peers(web, cid, w.a, [w.p4], w.hr, MAX_PEERS) == "denied"
    assert repo_late.withdraw_peer(web, cid, w.a, w.p3, w.hr) == "denied"
    assert set(w.rows(cid, w.a)) == {w.p1, w.p2}


@pg
def test_the_additional_approver_of_the_settings_approves_but_never_the_own_list(w, web, dbname):  # noqa: F811
    cid = w.cycle()
    w.peers(cid, w.a, ["p1"], approved=True)
    w.peers(cid, w.b, ["p2"], approved=True)
    w.conn.execute("UPDATE cycle SET late_approver = %s WHERE id = %s", (w.b, cid))
    w.launch(cid)
    assert repo_late.right(web, cid, w.a, w.b) == "extra" and repo_late.right(web, cid, w.b, w.b) != "extra"
    assert repo_late.request_peers(web, cid, w.a, [w.p2], w.a, MAX_PEERS) == "ok"
    assert repo_late.request_peers(web, cid, w.b, [w.p3], w.b, MAX_PEERS) == "ok"
    assert repo_late.approve_peers(web, cid, w.b, [w.p3], w.b, MAX_PEERS) == "denied"
    app = app_on(dbname)
    z, url = signed(app, w.b), f"/app/nominate?cycle={cid}"
    for person, told in ((w.b, True), (w.m, True), (w.a, False), (w.hr, False), (w.p1, False)):
        home = [c for c in repo_web.list_peer_choices(web, person) if c["id"] == cid and c.get("late_mine")]
        assert bool(home) == told, person
    assert 'name="request"' in z.get(url).text
    assert post(z, "/app/nominate/late-decide", cycle=str(cid), reviewee=w.a, request=[w.p2]).status_code == 303
    assert w.p2 in w.rows(cid, w.a)


@pg
def test_a_waiting_request_is_one_letter_to_the_manager_until_it_is_decided(w, web, dbname, monkeypatch):  # noqa: F811
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))
    cid = launched(w)

    def told(days=0):
        return mail_run(dbname, datetime.now(timezone.utc) + timedelta(days=days), n.LATE_WAIT, cid)

    assert told() == []
    assert repo_late.request_peers(web, cid, w.a, [w.p2], w.a, MAX_PEERS) == "ok"
    assert told() == [w.m] and told() == [w.m]  # one a day, however often the job runs
    sent = []
    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.send_pending(conn, datetime.now(timezone.utc), CFG,
                                   send=lambda url, p, **kw: sent.append(p) or SimpleNamespace(status="sent"))
    [letter] = [p for p in sent if p["kind"] == n.LATE_WAIT and f"nominate?cycle={cid}" in p["text"]]
    assert letter["recipient_email"] == w.m and f"nominate?cycle={cid}" in letter["text"] and w.a not in letter["text"]
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], w.m, MAX_PEERS) == "ok"
    with web_conn(dbname, "surveys_notify") as conn:
        assert conn.execute("SELECT count(*) AS k FROM late_peer_waiting() WHERE cycle_id = %s", (cid,)).fetchone()["k"] == 0


@pg
def test_the_additional_approver_is_chosen_in_the_settings_and_copied(w, web):  # noqa: F811
    cid = w.cycle()
    repo_cycles.set_late_approver(web, cid, w.z)
    assert repo_cycles.get_cycle(web, cid)["late_approver"] == w.z
    w.launch(cid)
    repo_cycles.set_late_approver(web, cid, None)  # only a draft changes
    assert repo_cycles.get_cycle(web, cid)["late_approver"] == w.z


@pg
def test_refusals_of_an_addition_after_launch(w, web):  # noqa: F811
    cid = launched(w)

    def ask(names, limit=MAX_PEERS):
        return repo_late.request_peers(web, cid, w.a, names, w.a, limit)

    assert ask([w.p1]) == "twice" and ask([w.m]) == "conflict" and ask([w.a]) == "people" and ask([]) == "empty"
    assert ask([w.p2, "nobody@x.test"]) == "people"
    assert ask([w.p2, w.p3], 2) == "peers" and repo_late.requests(web, cid) == {}  # all or none, one already there
    assert ask([w.p2], 2) == "ok" and ask([w.p3], 2) == "peers"  # a waiting request counts
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], w.m, 1) == "peers"
    assert [r["reviewer"] for r in repo_late.requests(web, cid)[w.a]] == [w.p2]  # kept, nothing added
    assert repo_late.withdraw_peer(web, cid, w.a, w.p2, w.a) == "ok" and repo_late.requests(web, cid) == {}
    # after the deadline nothing is asked for and nothing approved
    assert ask([w.p2]) == "ok"
    w.conn.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (datetime.now(timezone.utc) - timedelta(seconds=1), cid))
    assert ask([w.p3]) == "deadline"
    assert repo_late.approve_peers(web, cid, w.a, [w.p2], w.m, MAX_PEERS) == "deadline"
    assert not repo_late.takes_late(web, cid, w.a) and set(w.rows(cid, w.a)) == {w.p1}
    # a draft has its own editing: this door does not open there
    draft = w.cycle()
    assert repo_late.request_peers(web, draft, w.a, [w.p2], w.a, MAX_PEERS) == "denied"


@pg
def test_the_pages_of_a_launched_list(w, web, dbname):  # noqa: F811
    cid = launched(w)
    app = app_on(dbname)
    a, m, other = (signed(app, e) for e in (w.a, w.m, w.b))
    url = f"/app/nominate?cycle={cid}"
    mine = a.get(url).text
    assert "Редагувати список: додати колег" in mine and "До дедлайну колег можна лише додати, прибрати не можна." in mine
    picker = post(a, "/app/nominate/pick", cycle=str(cid), reviewee=w.a).text
    assert f'name="colleague" value="{w.p2}"' in picker and f'name="colleague" value="{w.p1}"' not in picker
    sent = post(a, "/app/nominate/late-add", cycle=str(cid), reviewee=w.a, colleague=[w.p2, w.p3])
    assert sent.status_code == 303
    assert "Очікує рішення" in a.get(url).text and 'name="request"' not in a.get(url).text
    assert 'name="request"' in m.get(url).text
    # the manager of somebody else (here: a colleague) is refused by the routes
    for route in ("late-add", "late-decide"):
        assert post(other, f"/app/nominate/{route}", cycle=str(cid), reviewee=w.a, colleague=w.p4).status_code == 403
    assert post(a, "/app/nominate/late-decide", cycle=str(cid), reviewee=w.a, request=[w.p2]).status_code == 403
    # HR, who takes no part here, reaches the waiting request to approve it instead
    boss_hr = hr_person(w)
    for kind in ("directory", "grants"):
        w.conn.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) ON CONFLICT (sync_type) "
                       "DO UPDATE SET last_success_at = now()", (kind,))
    assert 'name="request"' in signed(app, boss_hr).get(url).text
    done = post(m, "/app/nominate/late-decide", cycle=str(cid), reviewee=w.a, request=[w.p2, w.p3])
    assert done.status_code == 303 and set(w.rows(cid, w.a)) == {w.p1, w.p2, w.p3}


@pg
def test_several_at_once_in_a_draft(w, web, dbname):  # noqa: F811
    cid = w.cycle()
    a = signed(app_on(dbname), w.a)
    bad = post(a, "/app/nominate/add", cycle=str(cid), colleague=[w.p1, w.m])
    assert bad.status_code == 400 and w.rows(cid, w.a) == {}  # the manager among them: nobody is added
    assert post(a, "/app/nominate/add", cycle=str(cid), colleague=[w.p1, w.p2, w.p3]).status_code == 303
    assert set(w.rows(cid, w.a)) == {w.p1, w.p2, w.p3}


@pg
def test_who_is_reviewed_is_chosen_by_role_and_shown_before_it_is_added(w, dbname):  # noqa: F811
    cid = w.cycle(people=())
    for kind in ("directory", "grants"):  # privileged pages ask for a fresh directory
        w.conn.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) ON CONFLICT (sync_type) "
                       "DO UPDATE SET last_success_at = now()", (kind,))
    hr = signed(app_on(dbname), w.hr)
    step = f"/app/admin/cycles/{cid}/people"
    w.conn.execute("INSERT INTO person_group (id, name, created_by) VALUES (%s, %s, 'x')", (group := uuid.uuid4(), "G " + w.tag))
    w.conn.execute("INSERT INTO person_group_member (group_id, person_key, name) VALUES (%s, %s, 'P1')",
                   (group, f"k-p1-{w.tag}"))
    page = hr.get(step).text
    assert "Обрати всіх керівників (" in page and "Обрати всіх не керівників (" in page and "G " + w.tag in page

    def count():
        return w.conn.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND role = 'self'", (cid,)).fetchone()[0]

    managers = selected(post(hr, step, action="managers", op="add")).split()
    staff = selected(post(hr, step, action="staff", op="add")).split()
    assert w.m in managers and w.a not in managers and w.a in staff and w.m not in staff and count() == 0
    asked = post(hr, step, group=str(group), types_form="1", types="self").text
    assert "Буде додано людей: 1." in asked and count() == 0
    assert post(hr, step, group=str(group), types_form="1", types="self", confirm="1").status_code == 200 and count() == 1
