"""The anonymity rule switches and their lock (migration 0325): who may turn and confirm, what a launched cycle keeps,
and what stops a real launch, in the web and by direct SQL. Needs VEILBACK_TEST_PG_ADMIN_URL."""
import uuid

import psycopg
import pytest

from test_surveys_people import N, O, Y, app_on, clean, post, signed  # noqa: F401  (fixtures)
from test_surveys_real_launch import LAUNCHED, UNTOUCHED, Draft, client_for, connect, shown_error  # noqa: F401
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from veilback.core import rule_switches
from veilback.core.rule_switches import SWITCHES, is_on
from veilback.web import holders, repo_rules, repo_web

pytestmark = db
FILES = "files_within_rights"


def person(admin, email, *scopes):
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                  (email, email.split("@")[0], "pk-" + email))
    for scope in scopes:
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (email, scope, "pk-" + email))


@pytest.fixture
def lock(conns):  # noqa: F811
    """(owner, web) with no switch on, no answers, and «files» built. `sys@` turns, `sec@` confirms."""
    admin, web, _ = conns
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("DELETE FROM cycle_rule")
        admin.execute("DELETE FROM rule_switch_log")
        admin.execute("UPDATE rule_switch SET is_on = false, built = (code = %s), version = 1, turned_on_by = NULL", (FILES,))
    person(admin, "sys@x.test", "surveys_admin", "surveys_scores")
    person(admin, "sec@x.test", "surveys_security")
    return admin, web


def turn(web, on=True, actor="sys@x.test", code=FILES):
    return web.execute("SELECT rule_switch_set(%s, %s, %s) AS c", (actor, code, on)).fetchone()["c"]


def confirm(web, yes=True, actor="sec@x.test", version=1):
    web.execute("SELECT rule_switch_confirm(%s, %s, %s, %s)", (actor, FILES, version, yes))


def confirmed(web):
    return web.execute("SELECT rule_confirmation(%s) IS NOT NULL AS c", (FILES,)).fetchone()["c"]


def refused(call, error=psycopg.errors.InsufficientPrivilege):
    with pytest.raises(error):
        call()


def test_the_registry_and_the_database_hold_the_same_switches(conns):  # noqa: F811
    rows = {r[0]: (r[1], r[2]) for r in conns[0].execute("SELECT code, version, built FROM rule_switch").fetchall()}
    assert rows == {s.code: (s.version, s.built) for s in SWITCHES}


def test_only_the_system_administrator_turns_and_only_a_built_rule(lock):
    admin, web = lock
    person(admin, "hr@x.test", "surveys_admin", "surveys_hr")  # an administrator without the scoring right
    for actor in ("hr@x.test", "sec@x.test", "nobody@x.test"):
        refused(lambda: turn(web, actor=actor))
    refused(lambda: turn(web, code="small_groups"), psycopg.DatabaseError)
    assert turn(web) is True and turn(web) is False
    assert [tuple(r) for r in admin.execute("SELECT action, actor FROM rule_switch_log").fetchall()] == [("on", "sys@x.test")]


def test_only_the_security_owner_confirms_and_never_their_own(lock):
    admin, web = lock
    refused(lambda: confirm(web), psycopg.DatabaseError)  # off: nothing to confirm
    turn(web)
    person(admin, "both@x.test", "surveys_security", "surveys_hr")
    for actor in ("sys@x.test", "both@x.test", "nobody@x.test"):
        refused(lambda: confirm(web, actor=actor))
    # the same person, who lost the administrator rights and was then made security owner
    admin.execute("DELETE FROM directory_grant WHERE person_key = 'pk-sys@x.test'")
    person(admin, "sys@x.test", "surveys_security")
    refused(lambda: confirm(web, actor="sys@x.test"))
    assert not confirmed(web)
    confirm(web)
    assert confirmed(web)
    confirm(web, yes=False)
    assert not confirmed(web)


def test_a_new_rule_text_or_a_new_turn_on_asks_again(lock):
    admin, web = lock
    turn(web)
    confirm(web)
    admin.execute("UPDATE rule_switch SET version = 2 WHERE code = %s", (FILES,))
    assert not confirmed(web)
    refused(lambda: confirm(web, version=1), psycopg.DatabaseError)
    confirm(web, version=2)
    assert confirmed(web)
    turn(web, on=False)
    turn(web)
    assert not confirmed(web)


def test_the_web_role_writes_nothing_itself_and_the_log_is_append_only(lock):
    admin, web = lock
    turn(web)
    cid = admin.execute("INSERT INTO cycle (name, status) VALUES ('TEST w', 'launched') RETURNING id").fetchone()[0]
    for sql in ("UPDATE rule_switch SET built = true", "UPDATE rule_switch SET is_on = false",
                "INSERT INTO rule_switch_log (code, version, action, actor, person_key) VALUES ('files_within_rights', 1, 'confirm', 'a', 'b')",
                "DELETE FROM rule_switch_log", "UPDATE cycle_rule SET is_on = false", "DELETE FROM cycle_rule",
                f"INSERT INTO cycle_rule VALUES ('{cid}', 'small_groups', 1, true, NULL)"):
        refused(lambda: web.execute(sql))
    for sql in ("UPDATE rule_switch_log SET actor = 'x'", "DELETE FROM rule_switch_log",
                "UPDATE cycle_rule SET is_on = true", "DELETE FROM cycle_rule"):  # not even the owner of the tables
        refused(lambda: admin.execute(sql), psycopg.errors.RaiseException)


def test_a_test_cycle_takes_a_rule_without_a_confirmation_and_keeps_it(lock):
    admin, web = lock
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST t') RETURNING id").fetchone()[0]
    assert not is_on(web, cid, FILES)
    turn(web)
    assert is_on(web, cid, FILES)  # a draft follows the page
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    turn(web, on=False)
    assert is_on(web, cid, FILES) and not is_on(web, cid, "small_groups")
    other = admin.execute("INSERT INTO cycle (name, status) VALUES ('TEST later', 'launched') RETURNING id").fetchone()[0]
    turn(web)
    assert not is_on(web, other, FILES) and not is_on(web, uuid.uuid4(), FILES)
    with pytest.raises(KeyError):
        is_on(web, cid, "no_such")


def test_a_real_launch_in_the_web_needs_the_confirmation_and_names_the_rules(lock, connect, monkeypatch):  # noqa: F811
    admin, web = lock
    turn(web)
    x, page = Draft(admin), client_for(connect)
    with monkeypatch.context() as m:
        m.setattr(repo_web, "generate_role_keys", lambda *a: pytest.fail("keys were made"))
        shown = page.get(x.url).text
        assert 'id="starting-rules"' in shown and "Файли" in shown and "не підтверджено" in shown
        r = page.post(x.url, data=x.picks())
        assert r.status_code == 400 and x.row() == UNTOUCHED
        assert shown_error(r) == holders.LAUNCH_CHECK["rules"] + " Не підтверджено: Файли."
    confirm(web)
    assert page.post(x.url, data=x.picks()).status_code == 303 and x.row() == LAUNCHED
    turn(web, on=False)
    assert is_on(web, x.cid, FILES)


def direct_launch(web, x):
    """What a launch writes, sent by the web role itself, past every check of the app."""
    with web.transaction():
        web.execute("UPDATE cycle SET status = 'launched', launched_at = now(), real_run = true WHERE id = %s", (x.cid,))


def test_a_real_launch_by_direct_sql_is_refused_for_the_same_reason(lock):
    admin, web = lock
    turn(web)
    x = Draft(admin)
    with pytest.raises(psycopg.Error) as e:
        direct_launch(web, x)
    assert e.value.sqlstate == "SV301" and e.value.diag.message_detail == "rules" and x.row()[0] == "draft"
    assert not admin.execute("SELECT 1 FROM cycle_rule WHERE cycle_id = %s", (x.cid,)).fetchone()


def test_a_second_key_holder_from_hr_stops_a_real_launch(lock, connect, monkeypatch):  # noqa: F811
    admin, web = lock
    x = Draft(admin)
    for key in x.keys[:2]:
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT work_email, 'surveys_hr', person_key "
                      "FROM directory WHERE person_key = %s", (key,))
    page = client_for(connect)
    with monkeypatch.context() as m:
        m.setattr(repo_web, "generate_role_keys", lambda *a: pytest.fail("keys were made"))
        r = page.post(x.url, data=x.picks())
        assert r.status_code == 400 and shown_error(r) == repo_rules.HR_HOLDERS and x.row() == UNTOUCHED
    with monkeypatch.context() as m:  # past the web check: the database says the same
        m.setattr(repo_rules, "hr_holders", lambda *a: 0)
        r = page.post(x.url, data=x.picks())
        assert r.status_code == 409 and shown_error(r) == repo_rules.HR_HOLDERS and x.row() == UNTOUCHED
    admin.execute("DELETE FROM directory_grant WHERE person_key = %s AND scope = 'surveys_hr'", (x.keys[1],))
    assert page.post(x.url, data=x.picks()).status_code == 303 and x.row() == LAUNCHED


def test_the_page_turns_and_confirms_by_right(lock, clean, dbname):  # noqa: F811
    admin = clean[0]
    for email, scope in ((Y, "surveys_scores"), (N, "surveys_security")):
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (email, scope, "pk-" + email))
    app = app_on(dbname)
    boss, sec, plain = signed(app, Y), signed(app, N), signed(app, O)
    switch, answer = "/app/system/rules/switch", "/app/system/rules/confirm"

    page = boss.get("/app/system").text
    assert page.count("Ще не готово") == len(SWITCHES) - 1 and "Увімкнути" in page and "Підтверджую" not in page
    assert plain.get("/app/system").status_code == 403
    assert post(plain, switch, code=FILES, on="1").status_code == 403
    assert post(sec, switch, code=FILES, on="1").status_code == 403
    assert post(boss, switch, code="small_groups", on="1").status_code == 409
    assert post(boss, switch, code="nope", on="1").status_code == 400
    assert post(boss, switch, code=FILES, on="1").status_code == 303

    assert post(boss, answer, code=FILES, version="1", yes="1").status_code == 403
    own = sec.get("/app/system")
    assert own.status_code == 200 and "Підтверджую" in own.text and "Увімкнути" not in own.text
    assert "Циклів усього" not in own.text and "Як надсилаються форми" not in own.text
    assert post(sec, answer, code=FILES, version="2", yes="1").status_code == 409
    assert post(sec, answer, code=FILES, version="1", yes="1").headers["location"] == "/app/system?saved=1#anonymity-rules"
    done = boss.get("/app/system").text
    assert "Увімкнено й підтверджено" in done and 'id="rule-history"' in done and N in done

    app_en = signed(app, Y)
    app_en.cookies.set("sv-lang", "en")
    english = app_en.get("/app/system").text
    assert "Anonymity rules" in english and "On and confirmed" in english and "Not ready yet" in english
    assert rule_switches.BY_CODE[FILES].changes not in english and "print what they see" in english
