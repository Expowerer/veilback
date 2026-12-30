"""Findings of the base review closed in 0.1.20."""
import contextlib
import re
import threading
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from veilback.jobs import apply_migrations
from veilback.web import repo_guest, repo_nominate, repo_unlock
from veilback.web.screens import unlock as unlock_screen
from test_surveys_cycle_manage import client, cycle
from test_surveys_nominate import _mode, env  # noqa: F401  (env is a fixture)
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname, draft  # noqa: F401  (fixtures)

NOW = datetime(2027, 3, 1, 12, tzinfo=timezone.utc)


def csrf_of(c, path):
    return re.search(r'name="csrf" value="([^"]+)"', c.get(path).text).group(1)


# --- 1. participants step
@db
@pytest.mark.parametrize("data", [{"action": "remove_person", "reviewee": "a@x.test"},
                                  {"action": "remove_selected", "ticks": "a@x.test"}, {"action": "remove_all"}])
def test_a_removed_person_leaves_the_selection(conns, dbname, data):  # noqa: F811
    admin = conns[0]
    for who in ("a", "n"):
        admin.execute("INSERT INTO directory (work_email, display_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                      (f"{who}@x.test", who.upper()))
    cid, _ = cycle(admin)
    c = client(dbname)
    page = c.post(f"/app/admin/cycles/{cid}/people",
                  data={"csrf": csrf_of(c, f"/app/admin/cycles/{cid}"), "confirm": "1", "sel": "a@x.test n@x.test", **data})
    assert page.status_code == 200 and 'name="sel" value="n@x.test"' in page.text


# --- 2. the cancel button of an opening window
def window(**over):
    return {"status": "open", "result_message": None, **over}


def seats(*minutes):
    return [{"received_at": None if m is None else NOW - timedelta(minutes=m)} for m in minutes]


@pytest.mark.parametrize("w,holders,alarm,stale,shown", [
    (window(), seats(1, 1, 1), None, False, False),  # the opening is under way
    (window(), seats(1, 1, None), None, False, True),
    (window(), seats(9, 9, 1), None, False, False),  # counted from the last confirmation
    (window(), seats(9, 9, 6), None, False, True),
    (window(), seats(1, 1, 1), None, True, True),  # the service is silent
    (window(), seats(1, 1, 1), "unsigned", False, True),  # the alarm says «cancel the window»
    (window(result_message="bad_share"), seats(1, 1, 1), None, False, True),
    (window(status="done"), seats(9, 9, 9), None, True, False),
    (None, [], None, True, False)])
def test_when_a_window_can_be_cancelled(w, holders, alarm, stale, shown):
    assert unlock_screen.can_cancel(w, holders, alarm, {"stale": stale}, NOW) is shown
    if not stale and not alarm:
        assert unlock_screen.can_cancel(w, holders, None, None, NOW) is shown  # no service registered


@db
def test_the_page_shows_the_cancel_button_again_after_some_minutes(conns, dbname, monkeypatch):  # noqa: F811
    cid, _ = cycle(conns[0], "closed", flushed=True)
    received = [datetime.now(timezone.utc)] * 3
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, c: None if c != cid else {
        "id": uuid.uuid4(), "status": "open", "has_key": True, "result_message": None, "worker_image": None,
        "worker_fingerprint": None, "expires_at": NOW})
    monkeypatch.setattr(repo_unlock, "window_holders", lambda conn, c, w: [
        {"idx": i, "name": "H", "received_at": at, "left": False} for i, at in enumerate(received, 1)])
    c, button = client(dbname), f'action="/app/unlock/{cid}/cancel"'
    page = c.get("/app/unlock").text
    assert f'data-cycle="{cid}"' in page and button not in page
    received[:] = [received[0] - timedelta(minutes=6)] * 3
    assert button in c.get("/app/unlock").text


# --- 3. progress page of an archived cycle
@db
def test_the_progress_page_says_that_the_access_is_closed(conns, dbname):  # noqa: F811
    admin = conns[0]
    cid, _ = cycle(admin, "released")
    c, url = client(dbname), f"/app/admin/progress/{cid}"
    page = c.get(url).text
    assert f"/app/admin/cycles/{cid}/reports" in page and 'id="access-closed"' not in page
    admin.execute("SELECT set_cycle_archived(%s, 'adm@x.test', true)", (cid,))
    assert 'id="access-closed"' not in c.get(url).text  # the archive alone says nothing about reports
    admin.execute("SELECT set_cycle_access_closed(%s, 'adm@x.test', true, 'why')", (cid,))
    page, link = c.get(url).text, f"/app/admin/manage/{cid}#report-access"
    assert "tab=rel" not in page and 'id="access-closed"' in page and link in page
    assert link not in client(dbname, scopes=("surveys_hr",)).get(url).text


# --- 4. cancelling too late
@db
@pytest.mark.parametrize("last,code", [("done", 409), ("refused", 409), ("cancelled", 303), ("expired", 303)])
def test_cancelling_after_the_opening_has_finished_says_so(conns, dbname, monkeypatch, last, code):  # noqa: F811
    cid, _ = cycle(conns[0], "closed", flushed=True)
    c = client(dbname)
    csrf = csrf_of(c, f"/app/admin/cycles/{cid}")
    real = repo_unlock.last_window
    monkeypatch.setattr(repo_unlock, "last_window", lambda conn, cc: {
        "id": uuid.uuid4(), "status": last, "has_key": True, "result_message": None, "worker_image": None,
        "worker_fingerprint": None, "expires_at": NOW} if cc == cid else real(conn, cc))
    answer = c.post(f"/app/unlock/{cid}/cancel", data={"csrf": csrf})
    assert answer.status_code == code
    assert code == 303 or "відкриття результатів завершилося раніше" in answer.text


# --- 6. outside reviewers of drafts
def guest_state(admin, cid):
    withdrawn = admin.execute("SELECT revoked_at IS NOT NULL FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    lines = admin.execute("SELECT count(*) FROM cycle_audit WHERE cycle_id = %s AND action = 'participants' "
                          "AND detail = 'external reviewer withdrawn'", (cid,)).fetchone()[0]
    return withdrawn, lines


def guest_draft(admin, web, name):
    cid = draft(admin, name)
    for who in ("a", "b"):
        admin.execute("INSERT INTO participant VALUES (%s, %s, %s, 'self', true)", (cid, f"{who}@x.test", f"{who}@x.test"))
    repo_guest.invite(web, cid, "a@x.test", "out@other.test", "Out", "hr@x.test", uuid.uuid4().bytes * 2,
                      uuid.uuid4().bytes * 2, "token", 6)
    return cid


@contextlib.contextmanager
def writers(dbname):  # noqa: F811
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as one, \
            psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as two:
        for w in (one, two):
            w.execute("SET ROLE surveys_web")
        yield one, two


def overlap(first_conn, first, second):
    """`first` is done and not yet committed while `second` starts; both are committed at the end."""
    with first_conn.transaction():
        first()
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(1)
        assert thread.is_alive(), "the second writer waits for the first"
    thread.join(30)
    assert not thread.is_alive()


def drop(conn, cid, reviewee):
    assert repo_nominate.remove(conn, cid, reviewee, "out@other.test", "hr@x.test", True)


ADD = "INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, 'b@x.test', 'out@other.test', 'peer', true)"


@db
def test_a_withdrawal_by_removing_the_row_is_audited_once(conns):  # noqa: F811
    admin, web, _ = conns
    cid = guest_draft(admin, web, "TEST guest audit")
    drop(web, cid, "a@x.test")
    assert guest_state(admin, cid) == (True, 1)
    cid = guest_draft(admin, web, "TEST guest button")
    guest = admin.execute("SELECT id FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    assert repo_guest.revoke(web, cid, guest, "hr@x.test")
    assert guest_state(admin, cid) == (True, 1)


@db
def test_two_writers_never_leave_the_invitation_and_the_rows_apart(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    rows = "SELECT count(*) FROM participant WHERE cycle_id = %s AND role = 'peer'"
    with writers(dbname) as (one, two):
        # the last row goes while another is being added: the invitation stays
        cid = guest_draft(admin, web, "TEST guest add")
        overlap(one, lambda: one.execute(ADD, (cid,)), lambda: drop(two, cid, "a@x.test"))
        assert guest_state(admin, cid) == (False, 0) and admin.execute(rows, (cid,)).fetchone()[0] == 1
        # a row is added while the last one goes: withdrawn, and no row under it
        cid = guest_draft(admin, web, "TEST guest late")
        overlap(one, lambda: drop(one, cid, "a@x.test"), lambda: two.execute(ADD, (cid,)))
        assert guest_state(admin, cid) == (True, 1) and admin.execute(rows, (cid,)).fetchone()[0] == 0
        # both of two rows go at once: withdrawn
        cid = guest_draft(admin, web, "TEST guest both")
        admin.execute(ADD, (cid,))
        overlap(one, lambda: drop(one, cid, "a@x.test"), lambda: drop(two, cid, "b@x.test"))
        assert guest_state(admin, cid) == (True, 1)


@db
def test_the_upgrade_withdraws_outside_reviewers_left_without_a_row_in_a_draft():
    files = sorted((f for f in apply_migrations.MIGRATIONS.iterdir() if f.name.endswith(".sql")), key=lambda f: f.name)
    name = "up_" + uuid.uuid4().hex[:10]
    with psycopg.connect(ADMIN_URL, autocommit=True) as server:
        server.execute(f'CREATE DATABASE "{name}"')
        try:
            with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=name), autocommit=True) as admin:
                def apply(some):
                    for f in some:
                        with admin.transaction():
                            admin.execute(f.read_text(encoding="utf-8"))
                apply(f for f in files if f.name < "0112")
                ids = {}
                for case, status, row in (("lost", "draft", False), ("kept", "draft", True), ("launched", "launched", False)):
                    ids[case] = cid = uuid.uuid4()
                    admin.execute("INSERT INTO cycle (id, name) VALUES (%s, %s)", (cid, "TEST " + case))
                    admin.execute("INSERT INTO external_reviewer (cycle_id, email, display_name, invited_by, token_hash, "
                                  "pass_hash, token_expires_at) VALUES (%s, 'out@other.test', 'Out', 'hr@x.test', %s, %s, "
                                  "now() + interval '1 day')", (cid, cid.bytes, cid.bytes))
                    admin.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, secret) "
                                  "VALUES ('guest_invite', %s, 'out@other.test', 'once', 't')", (cid,))
                    if row:
                        admin.execute(ADD, (cid,))
                    with admin.transaction():
                        admin.execute("SET LOCAL session_replication_role = replica")
                        admin.execute("UPDATE cycle SET status = %s WHERE id = %s", (status, cid))
                apply(f for f in files if f.name >= "0112")
                mails = {c: admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", (i,)).fetchone()[0]
                         for c, i in ids.items()}
                assert {c: guest_state(admin, i) for c, i in ids.items()} == {
                    "lost": (True, 1), "kept": (False, 0), "launched": (False, 0)}
                assert mails == {"lost": 0, "kept": 1, "launched": 1}
        finally:
            server.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


# --- 7. an admin's own list
@pytest.mark.parametrize("mode", ["admin", "manager"])
def test_an_admin_with_a_manager_removes_but_does_not_approve_on_their_own_list(env, monkeypatch, mode):  # noqa: F811
    web, fake, sign_in = env
    _mode(monkeypatch, mode, status="draft")
    admin = "ann@x.test"
    monkeypatch.setattr(repo_nominate, "get_person", lambda conn, email: {
        "work_email": email, "display_name": "Me", "manager_name": "Boss", "manager_department": None})
    monkeypatch.setattr(repo_nominate, "list_nominations", lambda conn, cid, emails: [
        {"reviewee": admin, "reviewer": f"{who}@x.test", "approved": approved, "nominated_by": admin, "name": who,
         "department": None} for who, approved in (("wait", False), ("sure", True))])
    sign_in(admin)
    page = web.get("/app/nominate").text
    mine = page[page.index("Мій список"):].split("</table>")[0]
    assert 'value="approve"' not in mine and mine.count('value="remove"') == 2 and "Відхилити" not in mine
