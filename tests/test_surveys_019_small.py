"""Small findings closed in 0.1.19."""
import re
import threading
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

from veilback.jobs import notify_sender
from veilback.web import repo_cycles, repo_guest, repo_manage, repo_nominate, repo_people
from veilback.web.screens import holder_keys, progress
from veilback.web.screens.nominate import MAX_PEERS
from test_surveys_cycle_manage import client, cycle
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname, draft  # noqa: F401  (fixtures)


def test_the_technical_maximum_of_colleagues_holds_when_several_people_add_at_once(conns, dbname):
    admin = conns[0]
    cid = draft(admin, "TEST maximum")
    admin.execute("INSERT INTO participant VALUES (%s, 'a@x.test', 'a@x.test', 'self', true)", (cid,))
    for i in range(49):
        assert repo_nominate.add_peer(conns[1], cid, "a@x.test", f"p{i}@x.test", "hr@x.test", True, MAX_PEERS)
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    writers = [psycopg.connect(dsn, autocommit=True, row_factory=dict_row) for _ in range(2)]
    try:
        for w in writers:
            w.execute("SET ROLE surveys_web")
        added = []
        with writers[0].transaction():  # the first has its row in, not yet committed
            added.append(repo_nominate.add_peer(writers[0], cid, "a@x.test", "q0@x.test", "hr@x.test", True, MAX_PEERS))
            second = threading.Thread(target=lambda: added.append(
                repo_nominate.add_peer(writers[1], cid, "a@x.test", "q1@x.test", "hr@x.test", True, MAX_PEERS)))
            second.start()
            second.join(1)
            assert second.is_alive(), "the second writer waits for the first"
        second.join(30)
        assert added == [True, False]
    finally:
        for w in writers:
            w.close()
    count = admin.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND role = 'peer'", (cid,)).fetchone()[0]
    assert count == MAX_PEERS == 50
    # a repeat of a colleague already on the full list is the usual "nothing inserted", not an error
    assert not repo_nominate.add_peer(conns[1], cid, "a@x.test", "p0@x.test", "hr@x.test", True, MAX_PEERS)


def test_a_pending_cancellation_sends_no_close_mail_and_queues_none(conns):
    admin, web, _ = conns
    now = datetime.now(timezone.utc)
    cid, name = cycle(admin, "launched", closes=now - timedelta(minutes=5))
    control, _ = cycle(admin, "closed", closes=now - timedelta(minutes=5))
    assert repo_manage.request_cancel(web, cid, "adm@x.test", name, "why") == "ok"
    admin.execute("INSERT INTO notify_close_request (cycle_id, requested_by) VALUES (%s, 'hr@x.test')", (cid,))
    admin.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot) VALUES ('closed', %s, 'b@x.test', 'once')",
                  (cid,))  # queued a moment before the request
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=admin.info.dbname)
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as sender:
        sender.execute("SET ROLE surveys_notify")
        notify_sender.queue_events(sender, now)
        notify_sender.tidy(sender, now)
    queued = "SELECT count(*) FROM notify_outbox WHERE cycle_id = %s AND kind = 'closed'"
    assert admin.execute(queued, (cid,)).fetchone()[0] == 0
    assert admin.execute(queued, (control,)).fetchone()[0] == 1


def test_a_pending_cancellation_refuses_access_changes_and_shows_no_next_step(conns, dbname):
    admin, web, _ = conns
    cid, name = cycle(admin, "launched")
    assert repo_manage.request_cancel(web, cid, "adm@x.test", name, "why") == "ok"
    c = client(dbname, scopes=("surveys_admin", "surveys_hr"))
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(f"/app/admin/cycles/{cid}").text).group(1)
    access = c.post("/app/results/access", data={"csrf": csrf, "cycle": str(cid), "reviewee": "a@x.test",
                                                      "manager": "m@x.test"})
    assert access.status_code == 409 and "Скасування" in access.text
    assert c.post(f"/app/admin/cycles/{cid}/notify-closed", data={"csrf": csrf}).status_code == 409
    for url in (f"/app/admin/cycles/{cid}?closed=1", f"/app/admin/progress/{cid}"):
        page = c.get(url).text
        assert 'id="cancelling"' in page
        assert "notify-closed" not in page and "Цикл закрито. Далі" not in page and "/app/unlock?cycle=" not in page
        assert f"/app/admin/cycles/{cid}/launch" not in page


@pytest.mark.parametrize("scopes,button", [(("surveys_hr",), False), (("surveys_hr", "surveys_admin"), True)])
def test_the_open_results_button_is_only_for_an_admin(conns, dbname, scopes, button):
    cid, _ = cycle(conns[0], "closed")
    page = client(dbname, scopes=scopes).get(f"/app/admin/progress/{cid}")
    assert page.status_code == 200 and (f"href=\"/app/unlock?cycle={cid}\"" in page.text) is button


def test_a_leak_report_without_the_tick_revokes_nothing():
    revoked = []
    app = FastAPI()
    holder_keys.register(app, SimpleNamespace(get_scopes=lambda c, e: {"surveys_key_holder"}), lambda: None,
                         lambda: "h@x.test", SimpleNamespace(revoke_keys=lambda *a: revoked.append(a)), b"k" * 32)
    c = TestClient(app, follow_redirects=False)
    assert c.post("/app/holder/key/revoke").status_code == 400 and not revoked
    assert c.post("/app/holder/key/revoke", data={"confirm": "1"}).status_code == 303 and len(revoked) == 1


def test_the_deadline_date_on_the_progress_page_is_the_kyiv_one():
    closes = datetime(2027, 3, 1, 22, 30, tzinfo=timezone.utc)  # 00:30 on the 2nd in Kyiv
    assert "02.03.2027" in progress.deadline_line(closes, now=datetime(2027, 3, 1, 12, tzinfo=timezone.utc))


def test_removing_an_outside_reviewers_row_withdraws_the_invitation(conns):
    admin, web, _ = conns
    cid = draft(admin, "TEST guest row")
    admin.execute("INSERT INTO participant VALUES (%s, 'a@x.test', 'a@x.test', 'self', true)", (cid,))
    repo_guest.invite(web, cid, "a@x.test", "out@other.test", "Out", "hr@x.test", b"t" * 32, b"p" * 32, "token", 6)
    assert repo_people.remove_reviewer(web, cid, "a@x.test", "out@other.test", "peer", "hr@x.test") == "ok"
    assert admin.execute("SELECT revoked_at IS NOT NULL FROM external_reviewer WHERE cycle_id = %s", (cid,)).fetchone()[0]
    assert admin.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
    repo_guest.invite(web, cid, "a@x.test", "out@other.test", "Out", "hr@x.test", b"u" * 32, b"q" * 32, "token2", 6)


def test_the_manager_can_be_changed_for_addresses_with_capitals(conns):
    admin, web, _ = conns
    admin.execute("INSERT INTO directory (work_email, display_name) VALUES ('Cap.Boss@x.test', 'B'), "
                  "('Cap.Two@x.test', 'T') ON CONFLICT DO NOTHING")
    cid = draft(admin, "TEST capitals")
    admin.execute("INSERT INTO participant VALUES (%s, 'Cap.Me@x.test', 'Cap.Me@x.test', 'self', true)", (cid,))
    assert repo_cycles.set_manager(web, cid, "cap.me@x.test", "cap.boss@x.test", "hr@x.test") == "ok"
    assert repo_cycles.set_second_manager(web, cid, "cap.me@x.test", "cap.two@x.test", "hr@x.test") == "ok"
    rows = admin.execute("SELECT role, reviewee, reviewer FROM participant WHERE cycle_id = %s AND role <> 'self' "
                         "ORDER BY role", (cid,)).fetchall()
    assert rows == [("manager", "Cap.Me@x.test", "Cap.Boss@x.test"), ("manager2", "Cap.Me@x.test", "Cap.Two@x.test")]


def test_people_chosen_but_not_added_survive_a_removal(conns, dbname):
    admin = conns[0]
    admin.execute("INSERT INTO directory (work_email, display_name) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                  ("n@x.test", "N"))
    cid, _ = cycle(admin)
    c = client(dbname)
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(f"/app/admin/cycles/{cid}").text).group(1)
    page = c.post(f"/app/admin/cycles/{cid}/people", data={"csrf": csrf, "action": "remove_person", "confirm": "1",
                                                           "reviewee": "a@x.test", "sel": "n@x.test"})
    assert page.status_code == 200 and 'name="sel" value="n@x.test"' in page.text
    assert admin.execute("SELECT count(*) FROM participant WHERE cycle_id = %s", (cid,)).fetchone()[0] == 0
