"""Migration 0087: people added to a launched cycle, and reminders only to people with an open form. The threshold
rule is pure; everything about the database needs VEILBACK_TEST_PG_ADMIN_URL (skipped without it)."""
import contextlib
import dataclasses
import itertools
import re
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psycopg
import pytest
from fastapi.testclient import TestClient

import an_admin
from test_pulse_migrations import ADMIN_URL, admin, cycle, dbname  # noqa: F401  (fixtures and seeds)
from test_surveys_guards import web_conn
from veilback.core import notify
from veilback.core.aggregate import Answer, aggregate_report
from veilback.jobs import notify_sender
from veilback.web import repo_late
from veilback.web.screens import add_people as add_screen
from veilback.web.screens import system

pg = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")
K = 3


# --- the rule (pure): adding people can never open a group the launch list alone did not open
@pytest.mark.parametrize("launched,reissued,added", list(itertools.product(range(5), range(2), range(4))))
def test_a_group_is_shown_only_if_the_launch_list_alone_could_show_it(launched, reissued, added):
    """Every possible number of answers from the launch reviewers (with re-issues) and from the added ones."""
    for old in range(launched + reissued + 1):
        for new in range(added + 1):
            answers = [Answer("peer", "q1", 4) for _ in range(old + new)]
            if not answers:
                continue
            report = aggregate_report(answers, questions=["q1"], k=K, manager_count=0,
                                      reissues={"peer": reissued + added})
            if report.questions[0].groups["peer"].shown:
                assert old >= K + reissued, (old, new)


def test_build_reports_raises_the_group_of_that_reviewee_whatever_the_address_case(monkeypatch):
    from veilback.core import report_build

    monkeypatch.setattr(report_build, "parse_answer", lambda plain, **kw: SimpleNamespace(
        reviewee="A@x.test", role="peer", attempt=0, ballot=None, version=0, answers=[Answer("peer", "q1", 5)]))
    args = dict(cycle_id="c", questions=["q1"], manager_counts={}, assigned={("A@x.test", "peer"): 4}, k=K)
    subs = [(b"c", b"p")] * 3
    assert report_build.build_reports(subs, **args).reports["A@x.test"]["questions"][0]["groups"]["peer"]["shown"]
    late = report_build.build_reports(subs, **args, late={("a@x.test", "peer"): 1})
    assert late.reports["A@x.test"]["questions"][0]["groups"]["peer"] == {"shown": False}


# --- the database
def seed(admin, peers=2, closes=timedelta(days=5), launch=True):  # noqa: F811
    """A launched 360 cycle: one reviewee with self, manager and `peers` peers (a group that is to stay hidden), and
    a few directory people who are not in it."""
    cid = cycle(admin, kind="360")
    tag = str(cid)[:8]
    who = {n: f"{n}-{tag}@x.test" for n in ("a", "m", "b", "c", "d", "n", "p0", "p1")}
    for name, email in who.items():
        admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                      (email, name.upper() + tag, f"k-{name}-{tag}"))
    rows = [(who["a"], "self"), (who["m"], "manager")] + [(who[f"p{i}"], "peer") for i in range(peers)]
    for reviewer, role in rows:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)",
                      (cid, who["a"], reviewer, role))
    admin.execute("UPDATE cycle SET closes_at = %s WHERE id = %s", (datetime.now(timezone.utc) + closes, cid))
    if launch:
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    return cid, who


def add(conn, cid, reviewee, rows, new=False, preview=False):
    return repo_late.add(conn, cid, reviewee, rows, new, "adm@x.test", 6, preview=preview)


def refused(conn, cid, code, reviewee, rows, new=False):
    with pytest.raises(repo_late.Refused) as e:
        add(conn, cid, reviewee, rows, new)
    assert e.value.code == code


def participants(admin, cid):  # noqa: F811
    return sorted(admin.execute("SELECT reviewee, reviewer, role FROM participant WHERE cycle_id = %s", (cid,)).fetchall())


def late_rows(admin, cid):  # noqa: F811
    return sorted(admin.execute("SELECT reviewee, role, n FROM late_reviewer_count WHERE cycle_id = %s", (cid,)).fetchall())


@pg
def test_the_web_role_cannot_go_around_the_function(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    before = participants(admin, cid)
    insert = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, 'peer', true)"
    with web_conn(dbname) as web:
        for sql, args in (
                (insert, (cid, who["a"], who["b"])),
                ("INSERT INTO participant_late_ticket VALUES (pg_current_xact_id(), %s, %s, %s, 'peer')",
                 (cid, who["a"], who["b"])),
                ("SELECT * FROM participant_late_ticket", ()),
                ("INSERT INTO late_reviewer_count VALUES (%s, %s, 'peer', 1)", (cid, who["a"])),
                ("UPDATE late_reviewer_count SET n = 1", ()),
                ("DELETE FROM late_reviewer_count", ()),
                ("DELETE FROM cycle_reviewee_person", ()),
                ("INSERT INTO notify_added (cycle_id, recipient) VALUES (%s, 'z@x.test')", (cid,)),
                ("UPDATE cycle SET status = 'draft' WHERE id = %s", (cid,))):
            with pytest.raises(psycopg.Error):
                web.execute(sql, args)
        # a ticket does not outlive the function call, so the same row cannot go in again by hand
        with web.transaction():
            add(web, cid, who["a"], [(who["b"], "peer")])
            with pytest.raises(psycopg.errors.RaiseException), web.transaction():
                web.execute(insert, (cid, who["a"], who["c"]))
    assert participants(admin, cid) == sorted(before + [(who["a"], who["b"], "peer")])


@pg
def test_adding_people_one_by_one_never_opens_the_hidden_peer_group(admin, dbname):  # noqa: F811
    cid, who = seed(admin, peers=2)
    with web_conn(dbname) as web:
        for n, name in enumerate(("b", "c", "d", "n"), 1):
            assert add(web, cid, who["a"].upper(), [(who[name].upper(), "peer")]) == 1
            assert late_rows(admin, cid) == [(who["a"], "peer", n)]
            # every added peer answers, plus one of the two of the launch: still one short, forever
            answers = [Answer("peer", "q1", 4) for _ in range(1 + n)]
            report = aggregate_report(answers, questions=["q1"], k=K, manager_count=1, reissues={"peer": n})
            assert not report.questions[0].groups["peer"].shown
    # stored under the reviewee's own spelling, the directory's spelling for the reviewer: no second report
    assert {r[0] for r in participants(admin, cid)} == {who["a"]}
    with web_conn(dbname, "surveys_aggregate") as agg:
        assert repo_late.late_counts(agg, cid) == {(who["a"], "peer"): 4}
    actions = admin.execute("SELECT count(*), min(actor) FROM cycle_audit WHERE cycle_id = %s AND action = 'late_add'",
                            (cid,)).fetchone()
    assert actions == (4, "adm@x.test")
    assert admin.execute("SELECT count(*) FROM notify_added WHERE cycle_id = %s", (cid,)).fetchone()[0] == 4


@pg
def test_a_new_reviewee_gets_a_whole_set_in_one_step_and_it_is_frozen_after(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    rows = [(who["n"], "self"), (who["m"], "manager"), (who["b"], "report"), (who["c"], "peer"), (who["d"], "peer")]
    with web_conn(dbname) as web:
        assert add(web, cid, who["n"], rows, new=True, preview=True) == 5
        assert all(r[0] == who["a"] for r in participants(admin, cid))  # a preview keeps nothing
        assert admin.execute("SELECT count(*) FROM notify_added WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
        assert add(web, cid, who["n"], rows, new=True) == 5
        refused(web, cid, "reviewee", who["n"], rows, new=True)
        with pytest.raises(psycopg.errors.RaiseException, match="fixed at launch"):
            web.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                        "VALUES (%s, %s, %s, 'peer', true)", (cid, who["n"], who["p0"]))
        assert late_rows(admin, cid) == []  # a whole new set starts from k, like a launch
        add(web, cid, who["n"], [(who["p0"], "peer")])  # afterwards: the rule for existing people
        assert late_rows(admin, cid) == [(who["n"], "peer", 1)]
    assert len([r for r in participants(admin, cid) if r[0] == who["n"]]) == 6


@pg
def test_a_changed_address_does_not_make_a_reviewed_person_new(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    renamed = "renamed-" + who["a"]
    admin.execute("UPDATE directory SET work_email = %s WHERE work_email = %s", (renamed, who["a"]))
    with web_conn(dbname) as web:
        refused(web, cid, "reviewee", renamed, [(renamed, "self"), (who["b"], "peer")], new=True)


@pg
def test_refusals(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    a, n = who["a"], who["n"]
    before = participants(admin, cid)
    with web_conn(dbname) as web:
        refused(web, cid, "shape", a, [(who["b"], "self")])
        refused(web, cid, "shape", a, [(a, "peer")])
        refused(web, cid, "shape", a, [(who["b"], "boss")])
        refused(web, cid, "shape", a, [(who["b"], "peer"), (who["c"], "peer")])
        refused(web, cid, "shape", n, [(who["b"], "peer")], new=True)
        refused(web, cid, "people", a, [("nobody@x.test", "peer")])
        refused(web, cid, "people", "nobody@x.test", [("nobody@x.test", "self")], new=True)
        refused(web, cid, "twice", a, [(who["p0"], "peer")])
        refused(web, cid, "twice", a, [(who["m"], "peer")])  # W4: a manager is not also a colleague
        refused(web, cid, "twice", n, [(n, "self"), (who["b"], "peer"), (who["b"], "report")], new=True)
        refused(web, cid, "manager", a, [(who["b"], "manager")])
        refused(web, cid, "manager", n, [(n, "self"), (who["b"], "manager"), (who["c"], "manager")], new=True)
        refused(web, cid, "reviewee", n, [(who["b"], "peer")])
        refused(web, cid, "reviewee", a, [(a, "self")], new=True)
        with pytest.raises(repo_late.Refused):
            repo_late.add(web, cid, a, [(who["b"], "peer")], False, "adm@x.test", 2)  # the peer cap
        for draft_or_late, code in ((dict(launch=False), "status"), (dict(closes=timedelta(seconds=-1)), "deadline")):
            other, w = seed(admin, **draft_or_late)
            refused(web, other, code, w["a"], [(w["b"], "peer")])
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        refused(web, cid, "status", a, [(who["b"], "peer")])
    assert participants(admin, cid) == before and late_rows(admin, cid) == []


@pg
def test_a_manager_is_added_where_there_is_none(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    with web_conn(dbname) as web:
        add(web, cid, who["n"], [(who["n"], "self")], new=True)
        add(web, cid, who["n"], [(who["m"], "manager")])
    assert late_rows(admin, cid) == []  # a lone manager is a labelled single answer: there is no group to raise


# --- reminders
@pytest.fixture
def notifier(monkeypatch):
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, send_errors=(OSError,), blocked_errors=(), modes=("off", "live")))


def mails(dbname, admin, cid, now):  # noqa: F811
    sent = []

    def send(url, payload, **kw):
        sent.append(payload)
        return SimpleNamespace(status="sent")

    cfg = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
           "dev_env": False}
    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.send_pending(conn, now, cfg, send)
    tag = str(cid)[:8]
    return sorted((p["recipient_email"], p["kind"], p["text"]) for p in sent if tag in p["recipient_email"])


def queue(dbname, now):
    with web_conn(dbname, "surveys_notify") as conn:
        notify_sender.tidy(conn, now)
        return notify_sender.queue_events(conn, now)


@pg
def test_reminders_go_only_to_people_with_an_open_form_and_leave_no_count(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin)
    now = datetime(2027, 3, 3, 10, 0, tzinfo=timezone.utc)  # a Wednesday, after 10:00 Kyiv
    admin.execute("UPDATE cycle SET closes_at = %s, launched_at = %s WHERE id = %s",
                  (now + timedelta(days=30), now - timedelta(days=10), cid))
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = ANY(%s)",
                  (cid, [who["a"], who["m"]]))
    admin.execute("INSERT INTO notify_request (cycle_id, requested_day, slot, requested_by) VALUES (%s, %s, %s, 'hr')",
                  (cid, now.date(), notify.slot_label(now.date())))
    queue(dbname, now)
    queued = lambda: sorted(r[0] for r in admin.execute(
        "SELECT recipient FROM notify_outbox WHERE cycle_id = %s AND kind = 'reminder_manual'", (cid,)).fetchall())
    assert queued() == sorted([who["p0"], who["p1"]])
    with web_conn(dbname) as web:  # «Система» (HR's admins) sees no queue count of reminders
        assert system.outbox_counts(web) == {"pending": 0, "failed": 0}
    assert admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'notify'", (cid,)).fetchone()[0] == 0
    # one of them finishes before the mail leaves: no mail, no row
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s AND reviewer = %s", (cid, who["p0"]))
    out = mails(dbname, admin, cid, now)
    assert [(r, k) for r, k, _ in out] == [(who["p1"], "reminder_manual")]
    assert "Незаповнених форм у вас залишилося: 1." in out[0][2]
    assert queued() == [who["p1"]]


@pg
def test_no_printed_or_returned_count_includes_a_reminder(admin, dbname, notifier, capsys):  # noqa: F811
    cid, who = seed(admin)
    admin.execute("DELETE FROM notify_outbox")
    now = datetime(2027, 3, 3, 10, 0, tzinfo=timezone.utc)
    admin.execute("UPDATE cycle SET closes_at = %s, launched_at = %s WHERE id = %s",
                  (now + timedelta(days=30), now - timedelta(days=10), cid))
    admin.execute("UPDATE cycle SET launched_at = %s WHERE id <> %s", (now - timedelta(days=10), cid))
    admin.execute("INSERT INTO notify_request (cycle_id, requested_day, slot, requested_by) VALUES (%s, %s, %s, 'hr')",
                  (cid, now.date(), notify.slot_label(now.date())))
    queue(dbname, now)
    assert admin.execute("SELECT count(*) FROM notify_outbox WHERE kind = 'reminder_manual'").fetchone()[0] > 1
    cfg = {"mode": "live", "webhook_url": "u", "link": "https://x.test/app", "allowlist": frozenset(), "secret": None,
           "dev_env": False}

    def down(url, payload, **kw):
        raise OSError("down")

    none = {"sent": 0, "dropped_dev": 0, "failed": 0, "retry": 0, "blocked": 0}
    with web_conn(dbname, "surveys_notify") as conn:
        assert notify_sender.send_pending(conn, now, cfg, down) == none
        assert capsys.readouterr().out.count("\n") == 1  # said once, however many mails failed
        assert notify_sender.send_pending(conn, now, cfg, lambda *a, **k: SimpleNamespace(status="sent")) == none
    assert admin.execute("SELECT count(*) FROM notify_outbox WHERE kind = 'reminder_manual' AND status <> 'sent'"
                         ).fetchone()[0] == 0


@pg
def test_added_people_get_the_invitation_mail_once(admin, dbname, notifier):  # noqa: F811
    cid, who = seed(admin)
    admin.execute("UPDATE cycle SET launched_at = now() - interval '10 days' WHERE id = %s", (cid,))
    with web_conn(dbname) as web:
        add(web, cid, who["n"], [(who["n"], "self"), (who["b"], "peer")], new=True)
    now = datetime.now(timezone.utc)
    queue(dbname, now)
    assert [(r, k) for r, k, _ in mails(dbname, admin, cid, now)] == [(who["b"], "launched"), (who["n"], "launched")]
    queue(dbname, now)
    assert mails(dbname, admin, cid, now) == []


# --- the screen
def test_the_need_shown_before_confirming_counts_assigned_people_only():
    peer = [("x@x.test", "peer")]
    one = add_screen.group_needs(peer, {"peer": 2}, {"peer": 1, "report": 0}, False)
    assert [(g["now"], g["after"], g["need"], g["short"]) for g in one] == [(2, 3, 5, True)]  # 3 + 1 added before + this one
    assert not add_screen.group_needs(peer, {"peer": 6}, {}, False)[0]["short"]
    new = add_screen.group_needs([("a@x.test", "self"), ("b@x.test", "report")] + peer * 3, {}, {}, True)
    assert [(g["after"], g["need"], g["short"]) for g in new] == [(3, 3, False), (1, 3, True)]
    assert add_screen.group_needs([("m@x.test", "manager")], {}, {}, False) == []


@pg
def test_the_web_role_reads_the_counts_the_job_adds_to_k(admin, dbname):  # noqa: F811
    cid, who = seed(admin)
    with web_conn(dbname) as web:
        assert repo_late.group_extras(web, cid, who["a"].upper()) == {"peer": 0, "report": 0}
        add(web, cid, who["a"], [(who["b"], "peer")])
        assert repo_late.group_extras(web, cid, who["a"]) == {"peer": 1, "report": 0}


@pg
def test_the_screen_shows_what_happens_and_needs_the_typed_word(admin, dbname):  # noqa: F811
    from test_surveys_cycle_setup import SETTINGS, FakeRepo
    from test_surveys_web_shell import STATE, FakeMsal
    from veilback.web.web import create_app

    cid, who = seed(admin)

    @contextlib.contextmanager
    def connect():
        with web_conn(dbname) as conn:
            yield conn

    msal = FakeMsal()
    app = create_app(dataclasses.replace(SETTINGS, dev_test_launch=True),  # a TEST cycle may run
                      connect=connect, repo=FakeRepo(), msal_app=msal)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False)

    def sign_in(email):
        msal.email = email
        client.get("/app/login")
        client.get("/app/auth/callback", params={"state": STATE, "code": "c"})

    url = f"/app/admin/cycles/{cid}/add-people"
    sign_in("bob@x.test")  # HR, not admin
    assert client.get(url).status_code == 403
    an_admin.make(admin)  # the administrator of the fake grants, as the database knows them
    sign_in("ann@x.test")
    page = client.get(url)
    assert page.status_code == 200 and 'id="add-one"' in page.text and 'id="add-new"' in page.text
    token = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    data = {"csrf": token, "kind": "one", "reviewee": who["a"], "reviewer": who["b"], "role": "peer"}
    first = client.post(url, data=data)
    assert first.status_code == 200 and 'id="raise"' in first.text
    assert client.post(url, data={**data, "confirm": "так"}).status_code == 400
    assert late_rows(admin, cid) == []
    done = client.post(url, data={**data, "confirm": "ДОДАТИ"})
    assert done.status_code == 303 and done.headers["location"].endswith("added=1")
    assert late_rows(admin, cid) == [(who["a"], "peer", 1)]
    again = client.post(url, data={**data, "confirm": "ДОДАТИ"})
    assert again.status_code == 409 and 'id="add-error"' in again.text
    new = client.post(url, data={"csrf": token, "kind": "new", "reviewee": who["n"], "manager": who["m"],
                                 "peers": [who["c"], who["d"]], "confirm": "ДОДАТИ"})
    assert new.headers["location"].endswith("added=4")


@pg
@pytest.mark.parametrize("with_self", [False, True])
def test_a_person_added_late_follows_the_cycles_choice_of_self_forms(admin, dbname, with_self):  # noqa: F811
    cid, who = seed(admin, launch=False)
    admin.execute("UPDATE participant SET approved = %s WHERE cycle_id = %s AND role = 'self'", (with_self, cid))
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with web_conn(dbname) as web:
        assert repo_late.no_self_forms(web, cid) is not with_self
        add(web, cid, who["n"], [(who["n"], "self"), (who["b"], "peer")], new=True)
    assert admin.execute("SELECT approved FROM participant WHERE cycle_id = %s AND reviewee = %s AND role = 'self'",
                         (cid, who["n"])).fetchone()[0] is with_self
    told = {r[0] for r in admin.execute("SELECT recipient FROM notify_added WHERE cycle_id = %s", (cid,)).fetchall()}
    assert told == ({who["n"], who["b"]} if with_self else {who["b"]})  # no form, no invitation
