"""Declining one form (migration 0094): the database rules against real Postgres (needs VEILBACK_TEST_PG_ADMIN_URL), and
the screens with fake queries."""
import threading
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from older_cycle import older_rules
from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fresh database per module)
from test_surveys_answer_form import CYCLE, client, form_url, review, setting  # noqa: F401
from veilback.jobs import notify_sender
from veilback.web import repo_reissue, repo_web
from veilback.web.screens import answer_form

needs_db = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set")
INSERT = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, true)"


def launched(admin, closes_in=timedelta(days=5)):  # noqa: F811
    cid = uuid.uuid4()
    admin.execute("INSERT INTO cycle (id, name, closes_at) VALUES (%s, 'TEST decline', %s)",
                  (cid, datetime.now(timezone.utc) + closes_in))
    for reviewee, reviewer, role in (("a@x.test", "a@x.test", "self"), ("a@x.test", "b@x.test", "peer"),
                                     ("c@x.test", "b@x.test", "peer")):
        admin.execute(INSERT, (cid, reviewee, reviewer, role))
    with older_rules(admin):  # these rules of declining are the ones of a cycle launched before 0190
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    return cid


def issue(conn, cid, reviewee="a@x.test"):
    with conn.transaction():
        return repo_web.claim_issuance(conn, cid, "b@x.test", reviewee, "peer", b"h" * 32)


def declined(admin, cid):  # noqa: F811
    return admin.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND declined", (cid,)).fetchone()[0]


def as_web(dbname):  # noqa: F811
    from psycopg.rows import dict_row
    conn = psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True, row_factory=dict_row)
    conn.execute("SET ROLE surveys_web")
    return conn


@needs_db
def test_a_declined_form_gets_no_permission_and_no_reminder_until_taken_back(admin, dbname, as_role):  # noqa: F811
    cid = launched(admin)
    open_forms = lambda: notify_sender.OPEN_SQL  # noqa: E731

    def reminded():
        with as_role("surveys_notify") as c:
            people = {r[0] for r in c.execute(open_forms(), (cid,)).fetchall()}
            return people, c.execute(notify_sender.OWN_FORMS_SQL, (cid, "b@x.test")).fetchone()

    with as_web(dbname) as web:
        assert repo_web.set_declined(web, cid, "B@x.test", "a@x.test", "peer", True)
        assert issue(web, cid) is None  # no permission for a declined form, so nothing is used up
        assert reminded() == ({"a@x.test", "b@x.test"}, (2, 1))  # the other form of b is still open
        assert repo_web.set_declined(web, cid, "b@x.test", "c@x.test", "peer", True)
        assert reminded() == ({"a@x.test"}, (2, 0))
        row = admin.execute("SELECT count(*) FILTER (WHERE done), count(*) FROM participant WHERE cycle_id = %s",
                            (cid,)).fetchone()
        assert row == (0, 3)  # progress and every denominator are as before
        assert admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
        assert repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", False)
        assert issue(web, cid) == "a@x.test"


@needs_db
def test_what_cannot_be_declined(admin, dbname):  # noqa: F811
    cid, late = launched(admin), launched(admin, timedelta(seconds=-1))
    with as_web(dbname) as web:
        assert not repo_web.set_declined(web, cid, "a@x.test", "a@x.test", "self", True)
        assert not repo_web.set_declined(web, cid, "a@x.test", "c@x.test", "peer", True)  # not an own row
        assert not repo_web.set_declined(web, late, "b@x.test", "a@x.test", "peer", True)  # after the deadline
        assert issue(web, cid) == "a@x.test"
        assert not repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)  # permission already out
        admin.execute("DELETE FROM issuance WHERE cycle_id = %s", (cid,))
        admin.execute("INSERT INTO ballot_reissue (cycle_id, reviewer, reviewee, role) VALUES (%s, 'b@x.test', "
                      "'a@x.test', 'peer')", (cid,))
        assert not repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)  # an answer may be in
    assert declined(admin, cid) == 0 and declined(admin, late) == 0


@needs_db
def test_closing_erases_every_refusal(admin, dbname):  # noqa: F811
    cid = launched(admin)
    with as_web(dbname) as web:
        assert repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)
        web.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        assert declined(admin, cid) == 0
        assert not repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)


@needs_db
@pytest.mark.parametrize("first", ["decline", "issue"])
def test_a_decline_and_a_permission_never_both_happen(admin, dbname, first):  # noqa: F811
    cid = launched(admin)
    result = {}
    with as_web(dbname) as one, as_web(dbname) as two:
        def decline(conn):
            return repo_web.set_declined(conn, cid, "b@x.test", "a@x.test", "peer", True)

        a, b = (decline, lambda c: issue(c, cid)) if first == "decline" else (lambda c: issue(c, cid), decline)
        with one.transaction():
            assert a(one)
            other = threading.Thread(target=lambda: result.update(second=b(two)))
            other.start()
            other.join(0.5)
            assert other.is_alive()  # waits for the first one
        other.join(10)
    assert not result["second"]


def test_screens_ask_to_confirm_then_show_no_form_until_taken_back(client, setting, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(repo_web, "set_declined", lambda conn, cid, who, reviewee, role, value: (
        calls.append((who, reviewee, role, value)), True)[1])
    url = form_url()
    page = client.get(url).text
    assert f'href="{url}/decline"' in page
    csrf = page.split('data-csrf="')[1].split('"')[0]
    ask = client.get(f"{url}/decline").text
    assert "Відмовитися від форми" in ask and "<script type=" not in ask and not calls
    assert client.post(f"{url}/decline").status_code == 403  # no CSRF token
    assert client.post(f"{url}/decline", data={"csrf": csrf}).headers["location"] == "/app/reviews"
    setting["review"] = {**review(), "declined": True}
    page = client.get(url)
    assert "Повернути форму" in page.text and 'id="af-form"' not in page.text
    assert client.post(f"{url}/take-back", data={"csrf": csrf}).headers["location"] == url
    assert calls == [("ann@x.test", "bob@x.test", "peer", True), ("ann@x.test", "bob@x.test", "peer", False)]
    monkeypatch.setattr(repo_web, "set_declined", lambda *a: False)
    assert client.post(f"{url}/decline", data={"csrf": csrf}).status_code == 409


@pytest.mark.parametrize("change", [{"role": "self"}, {"done": True}, {"issued": True}, {"issue_gen": 1},
                                    {"cycle_status": "closed"},
                                    {"closes_at": datetime(2000, 1, 1, tzinfo=timezone.utc)}])
def test_no_decline_is_offered(change):
    assert answer_form.can_decline(review())
    assert not answer_form.can_decline({**review(), **change})


@needs_db
def test_after_the_deadline_a_refusal_can_be_taken_back_but_not_made(admin, dbname):  # noqa: F811
    cid = launched(admin)
    with as_web(dbname) as web:
        assert repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)
        admin.execute("UPDATE cycle SET closes_at = now() - interval '1 second' WHERE id = %s", (cid,))
        assert not repo_web.set_declined(web, cid, "b@x.test", "c@x.test", "peer", True)
        assert repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", False)
    assert declined(admin, cid) == 0


@needs_db
def test_marking_a_declined_form_done_clears_the_refusal(admin, dbname):  # noqa: F811
    cid = launched(admin)
    with as_web(dbname) as web:
        assert repo_web.set_declined(web, cid, "b@x.test", "a@x.test", "peer", True)
        assert repo_reissue.mark_done(web, cid, "b@x.test", "a@x.test", "peer", "hr@x.test")
    assert declined(admin, cid) == 0


def test_a_declined_form_offers_take_back_after_the_deadline(client, setting):  # noqa: F811
    setting["review"] = {**review(), "declined": True, "closes_at": datetime.now(timezone.utc) - timedelta(days=1)}
    assert "Повернути форму" in client.get(form_url()).text
