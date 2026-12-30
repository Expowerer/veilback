"""A running real cycle is stopped by two people (migration 0350): HR of its list asks, another person confirms, the
answers are destroyed unread and counted nowhere. Needs VEILBACK_TEST_PG_ADMIN_URL."""
from datetime import datetime, timezone

import psycopg
import pytest

from test_pulse_migrations import ADMIN_URL, admin, as_role, dbname  # noqa: F401  (fixtures)
from test_surveys_late_peers import hr_person
from test_surveys_peer_lists import World, ballot, w, web  # noqa: F401  (fixtures)
from test_surveys_people import app_on, post, signed
from veilback.jobs import lifecycle, notify_sender
from veilback.web import repo_manage
from veilback.web.screens.trust import latest_counts

pytestmark = pytest.mark.skipif(not ADMIN_URL, reason="VEILBACK_TEST_PG_ADMIN_URL not set (needs a scratch Postgres)")


def person(w, name, scope):  # noqa: F811
    email, key = f"{name}-{w.tag}@x.test", f"k-{name}-{w.tag}"
    w.conn.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)", (email, name, key))
    w.conn.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, scope, key))
    return email, key


def real(w):  # noqa: F811
    """A launched real cycle with one answer sent, its HR list (two people), a security owner and the letters out."""
    cid = w.cycle()
    w.peers(cid, w.a, ["p1", "p2", "p3"], approved=True)
    w.launch(cid)
    hr1, (hr2, key2), (sec, _), (out, _) = (hr_person(w), person(w, "second", "surveys_hr"),
                                            person(w, "security", "surveys_security"), person(w, "unlisted", "surveys_hr"))
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET real_run = true, owner_rules = true WHERE id = %s", (cid,))
        for key in ("k-people-" + w.tag, key2):
            w.conn.execute("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, %s)", (cid, key))
    w.conn.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (cid,))
    w.conn.execute("INSERT INTO notify_outbox (kind, cycle_id, recipient, slot, status) VALUES "
                   "('launched', %s, %s, 'once', 'sent'), ('launched', %s, %s, 'once', 'pending')", (cid, w.p1, cid, w.p2))
    return cid, hr1, hr2, sec, out


def test_two_people_and_only_the_right_ones(w, web):  # noqa: F811
    cid, hr1, hr2, sec, unlisted = real(w)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    for who in (w.hr, w.m, w.a, w.p1, unlisted, sec):  # administrator, manager, person, colleague, HR not listed
        assert repo_manage.ask_stop(web, cid, who, name, "wrong manager") == "denied", who
    assert repo_manage.ask_stop(web, cid, hr1, "x", "why") == "name"
    assert repo_manage.ask_stop(web, cid, hr1, name, " ") == "reason"
    web.execute("SELECT set_config('surveys.act_as', 'somebody', false)")
    assert repo_manage.ask_stop(web, cid, hr1, name, "why") == "denied"
    web.execute("SELECT set_config('surveys.act_as', '', false)")
    assert repo_manage.ask_stop(web, cid, hr1, name, "wrong manager") == "ok"
    assert repo_manage.ask_stop(web, cid, hr2, name, "again") == "twice"
    assert repo_manage.decide_stop(web, cid, hr1, True) == "own"
    assert repo_manage.decide_stop(web, cid, w.hr, True) == "denied"
    assert ballot(web, cid, w.p3, w.a)  # only asked for: the cycle runs as before
    w.conn.execute("UPDATE cycle SET closes_at = now() - interval '1 minute' WHERE id = %s", (cid,))
    assert repo_manage.decide_stop(web, cid, hr2, True) == "deadline"
    assert repo_manage.decide_stop(web, cid, hr1, False) == "ok"  # the asker takes it back
    assert repo_manage.ask_stop(web, cid, hr1, name, "late") == "deadline"
    w.conn.execute("UPDATE cycle SET closes_at = now() + interval '1 day' WHERE id = %s", (cid,))
    assert repo_manage.ask_stop(web, cid, hr1, name, "wrong manager") == "ok"
    assert repo_manage.decide_stop(web, cid, sec, True) == "ok"
    assert repo_manage.decide_stop(web, cid, hr2, True) == "changed"


def test_nothing_answered_or_counted_and_one_letter(w, web, as_role):  # noqa: F811
    cid, hr1, hr2, _, _ = real(w)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    assert ballot(web, cid, w.p1, w.a)
    assert repo_manage.ask_stop(web, cid, hr1, name, "wrong question") == "ok"
    assert repo_manage.decide_stop(web, cid, hr2, True) == "ok"
    assert not ballot(web, cid, w.p3, w.a)
    with as_role("surveys_aggregate") as agg:
        agg.autocommit = True
        assert lifecycle.carry_out_cancellations(agg) == []  # the relay has not flushed yet
        w.conn.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
        assert lifecycle.carry_out_cancellations(agg) == [str(cid)]
    one = lambda sql: w.conn.execute(sql, (cid,)).fetchone()  # noqa: E731
    assert one("SELECT status FROM cycle WHERE id = %s") == ("abandoned",)
    assert one("SELECT count(*) FROM submission WHERE cycle_id = %s") == (0,)
    assert one("SELECT issued, received, rejected, destroyed, abandon_reason FROM published_counts WHERE cycle_id = %s") \
        == (0, 0, 0, 0, "cancelled")
    assert one("SELECT count(*) FROM cycle_aggregation_time WHERE cycle_id = %s") == (1,)  # retention still counts
    with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=w.conn.info.dbname, options="-c role=surveys_notify"),
                         autocommit=True, row_factory=psycopg.rows.dict_row) as job:
        now = datetime.now(timezone.utc)
        notify_sender._queue_stopped(job, now)
        assert notify_sender._queue_stopped(job, now) == 0  # once
    assert w.conn.execute("SELECT kind, recipient, status FROM notify_outbox WHERE cycle_id = %s ORDER BY kind",
                          (cid,)).fetchall() == [("cycle_stopped", w.p1, "pending"), ("launched", w.p1, "sent")]
    web.row_factory = psycopg.rows.dict_row
    counts = latest_counts(web)
    assert counts is None or counts["cycle_name"] != name


def test_a_real_cycle_nobody_stopped_is_never_taken(w, as_role):  # noqa: F811
    cid = real(w)[0]
    with w.conn.transaction():
        w.conn.execute("SET LOCAL session_replication_role = replica")
        w.conn.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    w.conn.execute("INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) VALUES (%s, 'x', 'y')", (cid,))
    w.conn.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    with as_role("surveys_aggregate") as agg:
        agg.autocommit = True
        assert str(cid) not in lifecycle.carry_out_cancellations(agg)


def test_the_two_steps_on_the_screen(w, dbname):  # noqa: F811
    cid, hr1, hr2, sec, _ = real(w)
    name = w.conn.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()[0]
    w.conn.execute("INSERT INTO sync_status SELECT x, now() FROM unnest(ARRAY['directory', 'grants']) x ON CONFLICT DO NOTHING")
    app = app_on(dbname)
    one, two, admin_of_it = signed(app, hr1), signed(app, hr2), signed(app, w.hr)
    got = admin_of_it.get("/app/cycle-stop")
    assert got.status_code == 404, got.text
    page = one.get("/app/cycle-stop")
    assert page.status_code == 200 and name in page.text and "Незворотно" in page.text and "/app/cycle-stop" in page.text
    asked = post(one, f"/app/cycle-stop/{cid}/ask", confirm_name=name, reason="помилка в питанні")
    assert asked.status_code == 303, asked.text
    assert "Зупинити назавжди" not in one.get("/app/cycle-stop").text
    assert "Зупинити назавжди" in two.get("/app/cycle-stop").text
    assert post(two, f"/app/cycle-stop/{cid}/decide", yes="1").status_code == 400  # not ticked
    assert post(two, f"/app/cycle-stop/{cid}/decide", yes="1", sure="1").status_code == 303
    assert "Опитування зупинено" in one.get("/app/cycle-stop").text
