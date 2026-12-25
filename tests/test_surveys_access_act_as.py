"""Who sees a report (0191-0194) meets «Діяти як…» (0216): acting reads what the acted person reads, every opening names
the real administrator, the choices stay closed, and no report of a real cycle can be reached that way at all."""
import dataclasses

import psycopg
import pytest

from test_surveys_access import ANN, BOB, built, check, draft, hr_right, release, url
from test_surveys_archive import post
from test_surveys_assistant import PG, csrf_of, env, mail, session  # noqa: F401 (env is a fixture)
from veilback.web.settings import Settings
from veilback.web.web import create_app

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ADM = mail("adm")


def admin(env):  # noqa: F811
    settings = Settings("postgresql://surveys_web@h/surveys_dev", "", "t", "", "s" * 32, "http://testserver",
                        test_mode=True, act_as_admins=frozenset({ADM}))
    client = session(create_app(settings, connect=env.web), "adm")
    client.csrf = csrf_of(client)
    return client


def act(client, who):
    assert post(client, "/app/act-as", person=mail(who)).status_code == 303
    client.csrf = csrf_of(client)
    return client


def stop(client):
    assert post(client, "/app/act-as/stop").status_code == 303
    client.csrf = csrf_of(client)


def opened_by(env):  # noqa: F811
    return [(r["actor"], r["detail"]) for r in env.db.execute(
        "SELECT actor, detail FROM cycle_audit WHERE action = 'report_view' ORDER BY id").fetchall()]


def test_acting_reads_what_the_person_reads_and_the_opening_names_the_admin(env):  # noqa: F811
    hr_right(env, "boss")  # of HR, not on the list
    cid = built(env)
    env.db.execute("INSERT INTO cycle_acted (cycle_id) VALUES (%s)", (cid,))
    c = admin(env)
    assert c.get(url(cid)).status_code == 403  # the administrator alone reads nothing

    act(c, "hr")  # on the list: totals, with the mark of the cycle
    page = c.get(url(cid))
    assert page.status_code == 200 and 'id="hr-scores"' in page.text and 'id="acted-note"' in page.text
    assert [(a, d.endswith("; act-as " + mail("hr"))) for a, d in opened_by(env)] == [(ADM, True)]
    assert c.get(url(cid) + "/print").status_code == 403
    assert check(c, cid).status_code == 303 and release(c, cid).status_code == 303
    stop(c)

    act(c, "mgr")  # the recipient, once the report is opened
    page = c.get(url(cid))
    assert page.status_code == 200 and 'id="hr-scores"' not in page.text and 'id="acted-note"' in page.text
    assert opened_by(env)[-1][0] == ADM and opened_by(env)[-1][1].endswith("; act-as " + mail("mgr"))
    stop(c)

    act(c, "boss")  # of HR, off the list, not this person's manager
    assert c.get(url(cid)).status_code == 403
    assert {a for a, _ in opened_by(env)} == {ADM}


def test_a_protected_report_is_closed_to_the_listed_hr_person_while_acted_as(env):  # noqa: F811
    cid = built(env, protected=("ann",))
    c = admin(env)
    act(c, "hr")
    assert c.get(url(cid)).status_code == 403 and c.get(url(cid, BOB)).status_code == 200
    assert check(c, cid).status_code == 303 and release(c, cid).status_code == 303
    assert c.get(url(cid)).status_code == 403
    stop(c)
    act(c, "ann")  # the protected person themselves
    assert c.get(url(cid)).status_code == 200 and opened_by(env)[-1][0] == ADM


def test_the_choices_of_who_sees_reports_are_closed_while_acting_in_page_and_database(env):  # noqa: F811
    cid = draft(env)
    c = act(admin(env), "hr")
    refused = post(c, f"/app/admin/cycles/{cid}/access", action="hr", nobody="1", approved_by="Somebody")
    assert refused.status_code == 403 and "недоступно в режимі" in refused.text
    with env.web() as conn:
        conn.execute("SELECT set_config('surveys.act_as', 'x', false)")
        for sql in ("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr')",
                    "INSERT INTO report_recipient_named (cycle_id, reviewee, person_key) VALUES (%s, 'ann@x.test', 'k-eve')",
                    "UPDATE cycle SET access_confirmed_by = (SELECT display_name FROM directory WHERE person_key = 'k-boss'), "
                    "access_confirmed_person = 'k-boss', access_confirmed_actor = 'adm@x.test', access_confirmed_at = now() "
                    "WHERE id = %s"):
            with pytest.raises(psycopg.errors.RaiseException, match="while acting"):
                conn.execute(sql, (cid,))


def test_who_administers_a_cycle_cannot_be_changed_while_acting(env):  # noqa: F811
    cid = draft(env)
    hr_right(env, "boss")
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', 'k-boss')", (mail("boss"),))
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-adm', true, '') "
                   "ON CONFLICT DO NOTHING", (cid,))
    with env.web() as conn:
        conn.execute("SELECT set_config('surveys.act_as', 'x', false)")
        with pytest.raises(psycopg.errors.RaiseException, match="while acting"):
            conn.execute("SELECT add_cycle_admin(%s, %s, 'k-boss')", (cid, ADM))
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, added_by) VALUES (%s, 'k-boss', 'x')", (cid,))
    with env.web() as conn:
        conn.execute("SELECT set_config('surveys.act_as', 'x', false)")
        with pytest.raises(psycopg.errors.RaiseException, match="while acting"):
            conn.execute("SELECT remove_cycle_admin(%s, %s, 'k-boss')", (cid, ADM))


def test_no_report_of_a_real_cycle_is_reachable_by_acting(env):  # noqa: F811
    cid = built(env)
    c = act(admin(env), "hr")
    assert c.get(url(cid)).status_code == 200
    env.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    env.db.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
    env.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    # the triggers were off: the permanent mark is absent, the living rule still refuses
    assert c.get(url(cid)).status_code == 403  # the running acting is over
    with env.web() as conn:
        for who in ("hr", "mgr", "ann"):
            assert conn.execute("SELECT act_as_start(%s, %s, 7200) AS i", (ADM, mail(who))).fetchone()["i"] is None
    assert c.get("/app/act-as").status_code == 404
    # and a cycle that becomes real the ordinary way leaves the mark that outlives it
    env.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    env.db.execute("UPDATE cycle SET real_run = false WHERE id = %s", (cid,))
    env.db.execute("ALTER TABLE cycle ENABLE TRIGGER real_cycle_seen_update")
    env.db.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
    env.db.execute("ALTER TABLE cycle DISABLE TRIGGER USER")
    env.db.execute("UPDATE cycle SET real_run = false WHERE id = %s", (cid,))
    env.db.execute("ALTER TABLE cycle ENABLE TRIGGER USER")
    assert env.db.execute("SELECT act_as_possible() AS ok").fetchone()["ok"] is False
