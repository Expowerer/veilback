"""Where form changes (0328), the stop of a cycle (0350), the start check (0340) and the pilot comparison (0334) meet.
Needs VEILBACK_TEST_PG_ADMIN_URL."""
from datetime import datetime, timezone

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, dbname  # noqa: F401  (fixtures)
from test_surveys_cycle_stop import person, real
from test_surveys_form_changes import ask, back, back_ask, decide, hr_of, removed, running, switch
from test_surveys_late_peers import hr_person
from test_surveys_peer_lists import World, ballot, w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, post, signed
from veilback.core import notify as n
from veilback.core import schema_check
from veilback.jobs import notify_sender
from veilback.web import repo_manage
from veilback.web.screens.trust import latest_counts

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def job_conn(dbname):  # noqa: F811
    return psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname, options="-c role=surveys_notify"),
                           autocommit=True, row_factory=psycopg.rows.dict_row)


def letters(w, cid, status="pending"):  # noqa: F811
    return w.conn.execute("SELECT kind, recipient FROM notify_outbox WHERE cycle_id = %s AND status = %s ORDER BY 1, 2",
                          (cid, status)).fetchall()


def stoppable(w, cid):  # noqa: F811
    """A cycle launched as a test one becomes a real one with a second HR person on its list."""
    second, key = person(w, "second", "surveys_hr")
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET real_run = true, owner_rules = true WHERE id = %s", (cid,))
        w.conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, %s)", (cid, key))
    w.conn.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))
    return second, w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]


def test_a_waiting_removal_and_undo_end_with_the_stop_and_no_letter_follows(w, web, dbname):  # noqa: F811
    cid = running(w)
    hr, boss = hr_of(w), w.m
    removed(w, web, cid, w.p2)
    assert back_ask(web, cid, w.p2, boss, w.a) == "ok"  # an undo waits
    assert ask(web, cid, w.p1, boss, w.a) == "ok"  # and a removal waits
    second, name = stoppable(w, cid)
    with job_conn(dbname) as job:
        notify_sender.queue_events(job, datetime.now(timezone.utc))
    assert (n.FORM_CHANGE_WAIT, hr) in letters(w, cid)
    assert repo_manage.ask_stop(web, cid, second, name, "wrong list") == "ok"
    assert repo_manage.decide_stop(web, cid, hr, True) == "ok"
    assert decide(web, cid, w.p1, hr, w.a) == "denied" and decide(web, cid, w.p1, boss, w.a, False) == "denied"
    assert back(web, cid, w.p2, hr, w.a) == "denied"
    assert ask(web, cid, w.p3, boss, w.a) == "denied" and back_ask(web, cid, w.p2, hr, w.a) == "denied"
    with job_conn(dbname) as job:
        notify_sender.queue_events(job, datetime.now(timezone.utc))
        notify_sender.queue_events(job, datetime.now(timezone.utc))
    assert {kind for kind, _ in letters(w, cid)} <= {n.CYCLE_STOPPED}


def test_one_letter_to_who_can_confirm_a_stop(w, web, dbname, monkeypatch):  # noqa: F811
    from types import SimpleNamespace

    cid, hr1, hr2, sec, unlisted = real(w)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]

    def told():
        with job_conn(dbname) as job:
            notify_sender.queue_events(job, datetime.now(timezone.utc))
        return sorted(r for k, r in letters(w, cid) if k == n.CYCLE_STOP_WAIT)

    assert told() == []
    assert repo_manage.ask_stop(web, cid, hr1, name, "wrong manager") == "ok"
    assert told() == sorted([hr2, sec]) and told() == sorted([hr2, sec])  # not the asker, once
    sent_out = []
    monkeypatch.setattr(notify_sender.wiring, "notifier",
                        lambda: SimpleNamespace(send=None, blocked_errors=(), send_errors=()))

    def send(url, payload, **kw):
        sent_out.append(payload)
        return SimpleNamespace(status="sent")

    with job_conn(dbname) as job:
        notify_sender.send_pending(job, datetime.now(timezone.utc), {
            "webhook_url": "u", "link": "https://surveys.test/app/", "mode": "live", "allowlist": None, "secret": None,
            "dev_env": False}, send=send)
    mine = [p for p in sent_out if p["kind"] == n.CYCLE_STOP_WAIT and name in p["text"]]
    assert len(mine) == 2 and all("/app/cycle-stop" in p["text"] and "wrong manager" not in p["text"] for p in mine)
    assert repo_manage.decide_stop(web, cid, hr1, False) == "ok"  # taken back: nothing waits
    assert w.conn.execute("SELECT count(*) FROM notify_outbox WHERE cycle_id = %s AND kind = 'cycle_stop_wait' "
                          "AND status = 'pending'", (cid,)).fetchone() == (0,)


def test_the_trust_page_with_a_form_change_and_a_stop(w, web, dbname):  # noqa: F811
    cid = running(w)
    hr = hr_of(w)
    removed(w, web, cid, w.p2)
    second, name = stoppable(w, cid)
    w.conn.execute("UPDATE published_counts SET issued = 7 WHERE cycle_id = %s", (cid,))
    assert repo_manage.ask_stop(web, cid, second, name, "wrong list") == "ok"
    assert repo_manage.decide_stop(web, cid, hr, True) == "ok"
    web.row_factory = psycopg.rows.dict_row
    counts = latest_counts(web)
    assert counts is None or counts["cycle_name"] != name
    page = signed(app_on(dbname), w.a).get("/app/trust")
    assert page.status_code == 200 and f"({name})" not in page.text


def test_hr_of_the_list_copies_the_stopped_cycle_and_nothing_else(w, web, dbname):  # noqa: F811
    cid, hr1, hr2, sec, unlisted = real(w)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    w.conn.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x "
                   "ON CONFLICT DO NOTHING")
    app = app_on(dbname)
    one, url = signed(app, hr1), f"/app/cycle-stop/{cid}/copy"
    assert post(one, url, name="early " + w.tag, people="none").status_code == 403  # still running
    assert repo_manage.ask_stop(web, cid, hr1, name, "wrong manager") == "ok"
    assert repo_manage.decide_stop(web, cid, hr2, True) == "ok"
    for who in (sec, unlisted):
        assert post(signed(app, who), url, name="no " + w.tag, people="none").status_code == 403, who
    assert f'action="{url}"' in one.get("/app/cycle-stop").text
    assert post(one, url, name="", people="none").status_code == 400
    done = post(one, url, name="again " + w.tag, people="peers")
    assert done.status_code == 303 and done.headers["location"].endswith("done=copied"), done.text
    new = w.conn.execute("SELECT id, status, cycle_without_administrator(id) FROM cycle WHERE name = %s",
                         ("again " + w.tag,)).fetchall()
    assert [r[1:] for r in new] == [("draft", True)]  # an administrator takes it over
    assert w.conn.execute("SELECT take_over_cycle(%s, %s)", (new[0][0], w.hr)).fetchone() == ("ok",)
    assert one.get(f"/app/admin/cycles/{cid}/copy").status_code == 403  # the admin pages stay the administrators'


def test_originals_stay_barred_after_a_removal_was_undone(w, web):  # noqa: F811
    before = lambda cid: w.conn.execute("UPDATE cycle SET free_text = true, ai_paraphrase = true, "  # noqa: E731
                                        "originals_until = current_date + 30 WHERE id = %s", (cid,))
    for code in ("comments_summary", "comments_compare"):
        switch(w, True, code)
    cid = running(w, before=before)
    for code in ("comments_summary", "comments_compare"):
        switch(w, False, code)
    hr = hr_of(w)
    removed(w, web, cid, w.p2)
    assert back_ask(web, cid, w.p2, w.m, w.a) == "ok" and back(web, cid, w.p2, hr, w.a) == "ok"
    removed(w, web, cid, w.p3)
    sec, _ = person(w, "security", "surveys_security")
    for who in (w.p2, w.p3, w.a, w.m):
        assert w.conn.execute("SELECT comparison_reader_add(%s, %s, %s)", (sec, cid, who)).fetchone() == ("barred",), who


def test_a_database_with_0340_but_without_0350_is_refused(w, web):  # noqa: F811
    files = schema_check.required()
    assert files.index("0340_schema_missing.sql") < files.index("0350_cycle_stop.sql") == len(files) - 1
    with w.conn.transaction() as tx:
        w.conn.execute("INSERT INTO schema_migrations (filename) SELECT unnest(%s::text[]) ON CONFLICT DO NOTHING",
                       (files,))
        schema_check.check(web)  # own connection: sees nothing uncommitted
        w.conn.execute("DELETE FROM schema_migrations WHERE filename = '0350_cycle_stop.sql'")
        with pytest.raises(schema_check.SchemaOutdated, match="0350"):
            schema_check.check(w.conn)
        raise psycopg.Rollback(tx)
