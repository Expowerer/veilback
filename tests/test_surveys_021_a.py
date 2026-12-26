"""Fixes of 0.1.21 (migrations 0240-0242): an HR right without a person, the cycle gate and the letter case of a content
type, one's own manager and one's own list, what an approval says about a person, a missing AI key, and the two copies of
one sync pass. Real Postgres, the web as `surveys_web`."""
import json
import types
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import psycopg
import pytest
from starlette.requests import Request
from starlette.responses import Response
from starlette.testclient import TestClient

from test_surveys_access import ANN, BOB, choose, draft, hr_right
from test_surveys_access_rights import admin_right, owned_by_adm
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from test_surveys_comment_summaries import _closed_cycle, _left, _stored, GOOD, Writer
from test_pulse_migrations import admin, as_role, dbname  # noqa: F401  (fixtures)
from veilback.core import cycle_stage
from veilback.jobs import ai_paraphrase, aggregate_destroy, directory_sync, unlock_service
from veilback.web import access, comment_summaries, cycle_frame, labels, repo_access, repo_directory, repo_nominate
from veilback.web.screens import launch as launch_screen

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ADM, BOSS, EVE, HR, MGR = mail("adm"), mail("boss"), mail("eve"), mail("hr"), mail("mgr")


def launched(env, cid):  # noqa: F811
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now(), closes_at = now() + interval '5 days' "
                   "WHERE id = %s", (cid,))


def person(env, cid, who, reviewer, role, approved=True):  # noqa: F811
    env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, %s)",
                   (cid, who, reviewer, role, approved))


# --- 726: an HR right whose address the directory does not know
def test_an_hr_right_without_a_person_counts_for_nobody_and_does_not_stop_a_launch(env):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES ('ghost@x.test', 'surveys_hr', NULL)")
    cid = draft(env)
    page = browsers(app_of(env), "adm")["adm"].get(f"/app/admin/cycles/{cid}/access")
    assert page.status_code == 200
    with env.web() as conn:
        assert [p["key"] for p in repo_access.hr_people(conn, cid)] == ["k-hr"]
        assert repo_access.protected_keys(conn, cid) == {"k-hr"}
    choose(env, cid)
    with env.web() as conn:
        before = repo_access.facts(conn, cid)
    launched(env, cid)
    assert [r["person_key"] for r in env.db.execute(
        "SELECT person_key FROM cycle_protected_person WHERE cycle_id = %s", (cid,)).fetchall()] == ["k-hr"]
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["exceptions"] == before["exceptions"] == []
        assert "g.person_key IS NOT NULL" in env.db.execute(
            "SELECT pg_get_functiondef('access_facts(uuid)'::regprocedure) AS d").fetchone()["d"]


# --- 725: a content type in any letter case
FORMS = ("application/x-www-FORM-urlencoded", "APPLICATION/X-WWW-FORM-URLENCODED; charset=utf-8", "multipart/FORM-data; boundary=zz")


def send(client, path, content_type, token_in_form=False, **data):
    data = {**data, "csrf": client.csrf} if token_in_form else data
    body = urlencode(data) if "multipart" not in content_type else "".join(
        f'--zz\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n' for k, v in data.items()) + "--zz--\r\n"
    headers = {"content-type": content_type, **({} if token_in_form else {"x-csrf-token": client.csrf})}
    return client.post(path, content=body.encode(), headers=headers)


def form_is_read(content_type) -> bool:
    """Whether the installed framework reads a form of this type."""
    async def app(scope, receive, send_):
        found = await Request(scope, receive).form()
        await Response("yes" if found.get("csrf") else "no")(scope, receive, send_)

    return send(types.SimpleNamespace(csrf="t", post=TestClient(app).post), "/", content_type, token_in_form=True).text == "yes"


@pytest.mark.parametrize("content_type", FORMS)
def test_the_gate_reads_a_form_whatever_the_letter_case_of_its_type(env, content_type):  # noqa: F811
    admin_right(env, "box")
    theirs, own = draft(env), draft(env)
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-box', true, '')", (theirs,))
    owned_by_adm(env, own)
    adm = browsers(app_of(env), "adm")["adm"]
    opened = lambda c: env.db.execute("SELECT peers_open AS o FROM cycle WHERE id = %s", (c,)).fetchone()["o"]  # noqa: E731
    was = opened(theirs)
    flip = "0" if was else "1"
    assert send(adm, "/app/nominate/open", content_type, cycle=theirs, open=flip).status_code == 404
    assert send(adm, "/app/admin/templates", content_type, cycle=theirs, name="Taken").status_code == 404
    assert send(adm, f"/app/admin/cycles/{own}/questions/from", content_type, source=theirs).status_code == 404
    assert opened(theirs) == was
    assert env.db.execute("SELECT count(*) AS n FROM form_template WHERE name = 'Taken'").fetchone()["n"] == 0
    # the same rule for the token: a form is a form, and a form without the token is refused
    # (an older framework reads no form of such a type at all: then nobody's token is found, and nothing happens)
    reads, before = form_is_read(content_type), opened(own)
    sent = send(adm, "/app/nominate/open", content_type, token_in_form=True, cycle=own, open=flip).status_code
    assert (sent, opened(own)) == ((303, flip == "1") if reads else (403, before))
    csrf, adm.csrf = adm.csrf, "wrong"
    assert send(adm, "/app/nominate/open", content_type, token_in_form=True, cycle=own, open="1").status_code == 403
    adm.csrf = csrf


# --- 734: what an approval says about a person
def test_an_approval_answers_the_same_for_not_reviewed_and_for_not_yours(env):  # noqa: F811
    cid = draft(env)
    person(env, cid, ANN, EVE, "peer", approved=False)
    env.db.execute("UPDATE cycle SET peers_open = true WHERE id = %s", (cid,))
    env.db.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (MGR, EVE))  # led, not reviewed here
    ask = "SELECT approve_peer_list(%s, %s, %s, %s::text[]) AS code"

    def code(who, by, seen=(EVE,)):
        with env.web() as conn:
            return conn.execute(ask, (cid, who, by, list(seen))).fetchone()["code"]
    for by in (EVE, BOB, BOSS):
        assert code(ANN, by) == code(EVE, by) == code("nobody@x.test", by) == "denied"
    assert code(EVE, MGR) == "denied"  # their own person: not told either
    assert code(EVE, ADM) == code(EVE, HR) == "status"  # who sees every list still learns why
    env.db.execute("UPDATE cycle SET reviewer_mode = 'approver', peer_approver = %s WHERE id = %s", (BOSS, cid))
    assert code(ANN, MGR) == code(EVE, MGR) == "denied"
    env.db.execute("UPDATE cycle SET reviewer_mode = 'employee', peer_approver = NULL WHERE id = %s", (cid,))
    assert code(ANN, MGR) == "ok"


@pytest.mark.parametrize("stage", ["draft", "launched"])
def test_the_forms_of_the_list_page_tell_nobody_who_is_reviewed(env, stage):  # noqa: F811
    cid = draft(env)
    person(env, cid, ANN, EVE, "peer", approved=False)
    env.db.execute("UPDATE cycle SET peers_open = true WHERE id = %s", (cid,))
    if stage == "launched":
        choose(env, cid)
        launched(env, cid)
    people = browsers(app_of(env), "eve", "bob")

    def answers(who, reviewee):
        out = []
        for path, extra in (("approve-list", {"seen": EVE}), ("decide", {"action": "approve", "reviewer": EVE}),
                            ("decide", {"action": "remove", "reviewer": EVE}), ("decide", {"action": "approve", "reviewer": MGR}),
                            ("add", {"colleague": MGR})):
            r = post(people[who], "/app/nominate/" + path, cycle=str(cid), reviewee=reviewee, **extra)
            out.append((r.status_code, r.text.replace(reviewee, "WHO")))
        return out
    for who, status in (("eve", 404), ("bob", 403)):  # eve only answers about Ann; Bob is reviewed himself
        about_ann = answers(who, ANN)
        assert about_ann == answers(who, HR), who  # HR is not reviewed
        assert {code for code, _ in about_ann} == {status}, who
        assert not any("TEST draft" in text for _, text in about_ann)
    assert post(people["eve"], "/app/nominate/confirm", cycle=str(cid)).status_code == 404
    assert env.db.execute("SELECT count(*) AS n FROM participant WHERE cycle_id = %s AND role = 'peer'", (cid,)).fetchone()["n"] == 1


# --- 733: one's own manager and one's own list
def test_an_administrator_does_not_change_their_own_manager(env):  # noqa: F811
    env.db.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (MGR, ADM))
    adm = browsers(app_of(env), "adm")["adm"]
    listed = adm.get("/app/admin/employees").text
    assert "Змінити керівника: Ann" in listed and f'name="person" value="{ADM}"' not in listed

    def refused():
        for own in (ADM, ADM.upper()):
            for path, data in (("edit", {}), ("manager", {"manager": ""}), ("manager", {"manager": EVE}), ("manager/undo", {})):
                r = post(adm, "/app/admin/employees/" + path, person=own, **data)
                assert r.status_code == 409 and "Свого керівника не змінюють самі" in r.text, (path, own)
                assert 'id="edit-manager"' not in r.text
        with env.web() as conn:
            assert conn.execute("SELECT correct_manager(%s, '', %s) AS c", (ADM, ADM)).fetchone()["c"] == "own_row"
            with pytest.raises(psycopg.errors.RaiseException, match="their own manager"):
                conn.execute("SELECT undo_manager_correction(%s, %s)", (ADM, ADM))
        return env.db.execute("SELECT manager_email AS m FROM directory WHERE work_email = %s", (ADM,)).fetchone()["m"]
    assert refused() == MGR
    with env.web() as conn:  # another administrator may, and that is not undone by the person either
        assert repo_directory.correct_manager(conn, ADM, BOSS, HR) == "ok"
    assert refused() == BOSS
    assert post(adm, "/app/admin/employees/manager", person=ANN, manager=EVE).status_code == 303
    assert post(adm, "/app/admin/employees/manager/undo", person=ANN).status_code == 303


@pytest.mark.parametrize("role", ["manager", "manager2"])
def test_an_own_list_is_not_approved_while_the_cycle_names_a_manager(env, role):  # noqa: F811
    cid = draft(env)
    person(env, cid, ADM, ADM, "self")
    person(env, cid, ADM, EVE, "peer", approved=False)
    person(env, cid, ADM, BOSS, role)  # the directory names nobody above the administrator
    adm = browsers(app_of(env), "adm")["adm"]
    ask = "SELECT approve_peer_list(%s, %s, %s, %s::text[]) AS code"
    page = adm.get(f"/app/nominate?cycle={cid}")
    assert page.status_code == 200 and "data-approve-list" not in page.text  # no button that is always refused
    with env.web() as conn:
        assert repo_nominate.own_list_needs_another(conn, cid, ADM)
        assert not repo_nominate.approve(conn, cid, ADM, EVE, ADM, True)
        assert conn.execute(ask, (cid, ADM, ADM, [EVE])).fetchone()["code"] == "denied"
    assert post(adm, "/app/nominate/approve-list", cycle=str(cid), reviewee=ADM, seen=EVE).status_code == 403
    assert post(adm, "/app/nominate/decide", cycle=str(cid), reviewee=ADM, reviewer=EVE, action="approve").status_code == 403
    env.db.execute("DELETE FROM directory WHERE work_email = %s", (BOSS,))  # a manager who left decides nothing
    assert "data-approve-list" in adm.get(f"/app/nominate?cycle={cid}").text
    with env.web() as conn:
        assert conn.execute(ask, (cid, ADM, ADM, [EVE])).fetchone()["code"] == "ok"


# --- summaries of the comments and no AI key
@pytest.mark.parametrize("pp", [None, lambda: ai_paraphrase.Paraphraser(None, drop_on_fallback=True)])
def test_without_an_ai_key_the_opening_stops_and_nothing_is_destroyed(admin, as_role, dbname, monkeypatch, pp):  # noqa: F811
    monkeypatch.setenv("SURVEYS_EXPECTED_DB", dbname)
    monkeypatch.setattr(ai_paraphrase, "_sleep", lambda seconds: None)
    cid, shares = _closed_cycle(admin, as_role, ("peer", "peer", "report", "peer"))
    before = _left(admin, cid)
    with as_role("surveys_aggregate") as agg, pytest.raises(aggregate_destroy.AiError) as refused:
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=pp and pp())
    assert str(refused.value) == aggregate_destroy.AI_NO_KEY_MESSAGE and "ключ" in labels.RESULTS[str(refused.value)]
    assert _left(admin, cid) == before and before[0] == 4 and before[3] == 0
    with as_role("surveys_aggregate") as agg:  # the key is there now
        aggregate_destroy.run(agg, cid, shares, k=3, paraphraser=ai_paraphrase.Paraphraser(Writer(), drop_on_fallback=True))
    assert _stored(admin, cid)["summaries"]["комунікація"]["text"] == GOOD


@pytest.mark.parametrize("settings, ready", [
    ({"SURVEYS_RUN_MODE": "test"}, False),
    ({"SURVEYS_RUN_MODE": "test", "SURVEYS_ANTHROPIC_API_KEY": "k"}, True),
    ({"SURVEYS_RUN_MODE": "dev", "SURVEYS_ANTHROPIC_API_KEY": "k"}, False),  # dev does not use it
    ({"SURVEYS_RUN_MODE": "dev", "SURVEYS_AI_PROVIDER": "fake"}, True),
    ({"SURVEYS_RUN_MODE": "real", "SURVEYS_ANTHROPIC_API_KEY": "k"}, False),
    ({"SURVEYS_RUN_MODE": "dev", "SURVEYS_AI_PROVIDER": "other"}, False)])
def test_the_service_knows_whether_it_could_summarise(settings, ready):
    assert unlock_service.ai_ready(settings) is ready


def test_a_cycle_with_comments_is_not_launched_while_the_service_says_it_has_no_key(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("UPDATE cycle SET ai_paraphrase = true, closes_at = now() + interval '5 days' WHERE id = %s", (cid,))
    env.db.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND question_id = 'q2'", (cid,))
    choose(env, cid)
    adm = browsers(app_of(env), "adm")["adm"]
    path = f"/app/admin/cycles/{cid}/launch"

    def missing(**change):
        with env.web() as conn:
            cycle = {**cycle_frame.read(conn, cid), **change}
            return "no_ai_key" in cycle_frame.blockers(conn, cycle, {"rows": 1}, False)
    assert not missing() and 'id="no-ai-key"' not in adm.get(path).text  # nobody said anything

    def service(ready):
        conn = env.web()
        conn.execute("RESET ROLE")
        conn.execute("SET ROLE surveys_aggregate")
        with conn:
            one = types.SimpleNamespace(conn=conn, _ai_ready=ready, _ai_said=None)
            unlock_service.Service._say_ai(one)
            assert one._ai_said is not None
    service(False)
    assert missing() and not missing(ai_paraphrase=False) and not missing(free_text=False)
    page = adm.get(path).text
    assert 'id="no-ai-key"' in page and "для сервісу ШІ не задано ключ" in page
    assert "Налаштуйте сервіс ШІ або вимкніть коментарі" in page  # the next action says the same
    env.db.execute("UPDATE ai_service_status SET last_seen = now() - interval '11 minutes'")
    assert not missing()  # an old word is no word
    service(True)
    assert not missing() and 'id="no-ai-key"' not in adm.get(path).text


def test_the_launch_itself_is_refused_without_the_key(env, monkeypatch):  # noqa: F811
    from veilback.web.settings import Settings
    from veilback.web.web import create_app
    cid = draft(env)
    env.db.execute("UPDATE cycle SET ai_paraphrase = true, closes_at = now() + interval '5 days' WHERE id = %s", (cid,))
    env.db.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND question_id = 'q2'", (cid,))
    choose(env, cid)
    env.db.execute("INSERT INTO ai_service_status (ready) VALUES (false)")
    app = create_app(Settings("postgresql://surveys_web@h/surveys_dev", "", "t", "", "s" * 32, "http://testserver",
                              test_mode=True, test_keys=True), connect=env.web, master_key="a" * 43 + "=")
    monkeypatch.setattr(launch_screen.testkeys, "launch", lambda *a, **k: pytest.fail("launched"))
    r = post(browsers(app, "adm")["adm"], f"/app/admin/cycles/{cid}/launch", test_keys="1")
    assert r.status_code == 400 and "для сервісу ШІ не задано ключ" in r.text
    assert env.db.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()["status"] == "draft"


def test_the_missing_key_is_a_decision_of_the_draft():
    rest = dict(questions=1, open_questions=0, people=1, two_managers=False, no_forms=False, deadline="ahead")
    assert cycle_stage.launch_blockers(**rest) == () and cycle_stage.launch_blockers(**rest, no_ai_key=True) == ("no_ai_key",)
    assert not comment_summaries.key_missing(None, {"free_text": True, "ai_paraphrase": True})


# --- one sync pass, two transactions
def test_a_failed_read_of_the_rights_keeps_the_new_directory(env, monkeypatch):  # noqa: F811
    record = lambda who: {"Zoho_ID": "z-" + who, "EmailID": mail(who), "Full_Name_EN": who.title(),  # noqa: E731
                          "Reporting_To.MailID": None, "Employeestatus": "Active", "Department": "Dev"}
    rights = [{"email": ADM, "scope": "surveys_admin"}]

    class Grants:
        def open(self):
            import contextlib
            return contextlib.nullcontext(self)

        def rows(self):
            if rights is None:
                raise ConnectionError("the host's database is away")
            return rights
    staff = ["adm", "ann", "hr"]
    monkeypatch.setattr(directory_sync.wiring, "directory_source",
                        lambda: types.SimpleNamespace(fetch=lambda: [record(w) for w in staff]))
    monkeypatch.setattr(directory_sync.wiring, "grants_provider", Grants)
    # the role is taken on at the connection, so the test needs no login of its own (a server may ask every login to prove itself)
    monkeypatch.setenv("SURVEYS_SYNC_DATABASE_URL", psycopg.conninfo.make_conninfo(env.dsn, options="-c role=surveys_sync"))
    assert directory_sync.main([]) == 0
    stamps = lambda: {r["sync_type"]: r["last_success_at"] for r in env.db.execute("SELECT * FROM sync_status").fetchall()}  # noqa: E731
    held = lambda: [r["email"] for r in env.db.execute("SELECT email FROM directory_grant ORDER BY 1").fetchall()]  # noqa: E731
    first = stamps()
    assert held() == [ADM]

    staff.remove("adm")
    rights = None
    with pytest.raises(ConnectionError):  # the run still ends as failed
        directory_sync.main([])
    assert [r["work_email"] for r in env.db.execute("SELECT work_email FROM directory ORDER BY 1").fetchall()] == [ANN, HR]
    after = stamps()
    assert after["directory"] > first["directory"] and after["grants"] == first["grants"]
    assert held() == [ADM]  # the old copy, which now leads to nobody
    from veilback.web import repo_web
    with env.web() as conn:
        assert not repo_web.get_scopes(conn, ADM)
