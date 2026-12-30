"""Rights around who sees a report (migrations 0217, 0218 and the changes to 0191, 0206): every refused way in, by page,
by form and by the database. Real Postgres, the web as `surveys_web`."""
import base64
import pathlib
import re
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

import veilback
from test_surveys_access import ANN, BOB, built, check, choose, draft, hr_right, release, send_all, url
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from veilback.core import notify
from veilback.web import access, cycle_access, holders, repo_access, repo_cycles, repo_directory, repo_progress, repo_report
from veilback.web import testkeys
from veilback.web.screens import act_as

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ADM, BOSS, BOX, EVE, HR = mail("adm"), mail("boss"), mail("box"), mail("eve"), mail("hr")


def admin_right(env, who):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_admin', %s)",
                   (mail(who), "k-" + who))


def owned_by_adm(env, cid):  # noqa: F811
    env.db.execute("INSERT INTO cycle_admin (cycle_id, person_key, owner, added_by) VALUES (%s, 'k-adm', true, '')", (cid,))


def approve(web, cid, approver="k-exec", actor=ADM):
    assert repo_access.save_hr_list(web, cid, ["k-hr"], approver, actor) == "ok"


def confirmed(env, cid):  # noqa: F811
    return env.db.execute("SELECT access_confirmed_at AS at FROM cycle WHERE id = %s", (cid,)).fetchone()["at"] is not None


# --- 11: nobody writes themself in as a manager
def test_an_administrator_cannot_make_themself_a_manager_by_page_form_or_database(env):  # noqa: F811
    cid = draft(env)
    adm = browsers(app_of(env), "adm")["adm"]
    before = env.db.execute("SELECT reviewee, reviewer, role FROM participant WHERE cycle_id = %s ORDER BY 1, 2, 3",
                            (cid,)).fetchall()
    base = f"/app/admin/cycles/{cid}"
    r = post(adm, base + "/participants", action="set_manager", reviewee=ANN, manager=ADM)
    assert r.headers["location"].endswith("p=selfmgr")
    assert "себе не можна призначити" in adm.get(r.headers["location"]).text
    post(adm, base + "/people", save_manager=ANN, manager=ADM)
    post(adm, base + "/people", save_second=ANN, second=ADM, open_second="1")
    with env.web() as conn:
        assert repo_cycles.set_manager(conn, cid, ANN, ADM, ADM) == "self_manager"
        assert repo_cycles.set_second_manager(conn, cid, ANN, ADM, ADM) == "self_manager"
        for role, by in (("manager2", ADM), ("manager2", None)):
            with pytest.raises(psycopg.errors.RaiseException, match="themself"):
                conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, set_by) "
                             "VALUES (%s, %s, %s, %s, true, %s)", (cid, ANN, ADM, role, by))
        assert repo_directory.correct_manager(conn, ANN, ADM, ADM) == "own"
        with pytest.raises(psycopg.errors.RaiseException, match="themself"):
            conn.execute("SELECT correct_manager(%s, %s, %s)", (ANN, ADM, ADM))
    assert env.db.execute("SELECT reviewee, reviewer, role FROM participant WHERE cycle_id = %s ORDER BY 1, 2, 3",
                          (cid,)).fetchall() == before


def test_the_directory_manager_stays_free_to_name_themself(env):  # noqa: F811
    env.db.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (ADM, ANN))
    cid = draft(env)
    with env.web() as conn:
        assert repo_cycles.set_manager(conn, cid, ANN, ADM, ADM) == "ok"


def test_a_manager_changed_by_another_administrator_is_on_the_card_and_in_the_letter(env, monkeypatch):  # noqa: F811
    admin_right(env, "boss")
    cid = draft(env)
    with env.web() as conn:
        assert repo_cycles.set_manager(conn, cid, ANN, ADM, BOSS) == "ok"  # somebody else names the administrator
        assert repo_cycles.set_second_manager(conn, cid, BOB, EVE, ADM) == "ok"
        for who in ("ann", "cat", "dan"):
            assert repo_access.decide(conn, cid, mail(who), True, False, [], False, ADM) == "ok"
        assert repo_access.decide(conn, cid, BOB, True, True, [], False, ADM) == "ok"
        approve(conn, cid)
        changed = [{"person": "Ann", "manager": "Adm", "second": False, "directory": "Mgr"},
                   {"person": "Bob", "manager": "Eve", "second": True, "directory": "Mgr"}]
        assert repo_access.facts(conn, cid)["changed"] == changed
    card = browsers(app_of(env), "adm")["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert 'id="access-changed"' in card and "Ann: Adm; у довіднику: Mgr" in card
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["changed"] == changed  # the same from what the launch wrote
    [(_, text)] = [m for m in send_all(env, monkeypatch, cid)[mail("exec")] if m[0] == notify.ACCESS_APPROVAL]
    assert "Ann: Adm (у довіднику: Mgr)" in text and "Bob: Eve (другий керівник) (у довіднику: Mgr)" in text


def test_a_manager_set_by_hand_by_an_administrator_is_named_on_the_card_and_in_the_letter(env, monkeypatch):  # noqa: F811
    admin_right(env, "boss")  # an administrator, but not of this cycle: their own entry is not marked
    web = browsers(app_of(env), "adm", "boss")
    zed, yan = mail("zed"), mail("yan")
    post(web["adm"], "/app/admin/employees/add", email=zed, name="Zed", manager=ADM)  # the self rule has nothing to refuse
    post(web["boss"], "/app/admin/employees/add", email=yan, name="Yan", manager=mail("mgr"))
    cid = draft(env)
    owned_by_adm(env, cid)
    with env.web() as conn:
        for who, manager, by in ((zed, ADM, ADM), (yan, mail("mgr"), None)):
            for reviewer, role in ((who, "self"), (manager, "manager")):
                conn.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, set_by) "
                             "VALUES (%s, %s, %s, %s, true, %s)", (cid, who, reviewer, role, by))
        for who in (ANN, BOB, mail("cat"), mail("dan"), zed, yan):
            assert repo_access.decide(conn, cid, who, True, False, [], False, ADM) == "ok"
        approve(conn, cid)
        facts = repo_access.facts(conn, cid)
        assert facts["changed"] == [] and facts["by_hand"] == [{"person": "Zed", "manager": "Adm", "why": "self"}]
    card = web["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert 'id="access-by-hand"' in card and "Zed: Adm" in card and "Yan: Mgr" not in card
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["by_hand"] == [{"person": "Zed", "manager": "Adm", "why": "self"}]
    [(_, text)] = [m for m in send_all(env, monkeypatch, cid)[mail("exec")] if m[0] == notify.ACCESS_APPROVAL]
    assert "Керівника вписано вручну" in text and "- Zed: Adm (людина сама вписала себе керівником)" in text
    assert "Yan: Mgr" not in text


def test_a_corrected_manager_who_administers_or_was_named_by_an_administrator_is_named(env, monkeypatch):  # noqa: F811
    admin_right(env, "boss")  # an administrator, not of this cycle
    web = browsers(app_of(env), "adm", "boss")
    for by, who, manager in (("boss", ANN, ADM),  # the manager administers the cycle
                             ("adm", BOB, EVE),  # who corrected administers the cycle
                             ("boss", mail("cat"), EVE)):  # neither: an ordinary correction of the directory
        post(web[by], "/app/admin/employees/manager", person=who, manager=manager)
    cid = draft(env)
    owned_by_adm(env, cid)
    env.db.execute("UPDATE participant p SET reviewer = d.manager_email FROM directory d WHERE p.cycle_id = %s "
                   "AND p.role = 'manager' AND lower(d.work_email) = lower(p.reviewee)", (cid,))
    named = [{"person": "Ann", "manager": "Adm", "why": "administers"}, {"person": "Bob", "manager": "Eve", "why": "admin"}]
    with env.web() as conn:
        for who in ("ann", "bob", "cat", "dan"):
            assert repo_access.decide(conn, cid, mail(who), True, False, [], False, ADM) == "ok"
        approve(conn, cid)
        facts = repo_access.facts(conn, cid)
        assert facts["changed"] == [] and facts["by_hand"] == named
    card = web["adm"].get(f"/app/admin/cycles/{cid}/launch").text
    assert 'id="access-by-hand"' in card and "Ann: Adm" in card and "Cat: Eve" not in card
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.web() as conn:
        assert repo_access.facts(conn, cid)["by_hand"] == named
    [(_, text)] = [m for m in send_all(env, monkeypatch, cid)[mail("exec")] if m[0] == notify.ACCESS_APPROVAL]
    assert "- Ann: Adm (керівник адмініструє цей цикл)" in text and "Cat: Eve" not in text
    assert "- Bob: Eve (вписано адміністратором цього циклу)" in text


# --- C4: the choice «managers read first» is gone
def test_no_cycle_has_a_choice_that_opens_a_report_to_managers_first(env):  # noqa: F811
    assert env.db.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'cycle' "
                          "AND column_name = 'manager_first'").fetchone() is None
    assert "report_readable" not in notify.KINDS


# --- 12: who approves neither fills in nor launches
def test_the_approver_neither_fills_in_the_page_nor_launches(env):  # noqa: F811
    admin_right(env, "boss")
    cid = draft(env)
    choose(env, cid)  # filled in by adm, approved by exec
    with env.web() as conn:
        assert access.launch_refusal(conn, cid, ADM) is None
        approve(conn, cid, approver="k-boss")
        assert access.launch_refusal(conn, cid, ADM) is None
        assert "Затвердити вибір не може" in access.launch_refusal(conn, cid, BOSS)  # the approver launches
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.web() as conn, pytest.raises(psycopg.errors.RaiseException, match="approver"):
        conn.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', %s, 'x')", (cid, BOSS))

    other = draft(env)
    with env.web() as conn:  # boss filled something in, then is named as the approver by somebody else
        for who in ("ann", "bob", "cat", "dan"):
            assert repo_access.decide(conn, other, mail(who), True, False, [], False, BOSS) == "ok"
        approve(conn, other, approver="k-boss")
        assert "Затвердити вибір не може" in access.launch_refusal(conn, other, ADM)


# --- 13: a later change clears the approval
def test_a_change_of_lists_recipients_or_managers_clears_the_approval(env):  # noqa: F811
    cid = draft(env)
    choose(env, cid)
    with env.web() as conn:
        for change in (lambda: repo_access.decide(conn, cid, ANN, False, False, [], True, ADM),
                       lambda: repo_access.decide(conn, cid, ANN, False, False, ["k-eve"], False, ADM),
                       lambda: repo_access.set_protected(conn, cid, "k-eve", True, ADM),
                       lambda: repo_access.set_protected(conn, cid, "k-eve", False, ADM),
                       lambda: repo_cycles.set_second_manager(conn, cid, BOB, EVE, ADM),
                       lambda: repo_cycles.set_second_manager(conn, cid, BOB, "", ADM),
                       lambda: repo_cycles.set_manager(conn, cid, ANN, EVE, ADM),
                       lambda: conn.execute("DELETE FROM cycle_hr_viewer WHERE cycle_id = %s", (cid,))):
            approve(conn, cid)
            assert confirmed(env, cid)
            change()
            assert not confirmed(env, cid)
        assert "Списки або керівників змінено" in access.launch_refusal(conn, cid, ADM)
        approve(conn, cid)
        repo_access.decide(conn, cid, BOB, True, False, [], False, ADM)  # the same again changes nothing
        assert confirmed(env, cid)
    page = browsers(app_of(env), "adm")["adm"]
    assert 'id="access-cleared"' not in page.get(f"/app/admin/cycles/{cid}/access").text


# --- S5: a cycle has a creator who is in the directory
def test_the_database_takes_no_new_cycle_without_its_creator(env):  # noqa: F811
    with env.web() as conn, pytest.raises(psycopg.errors.RaiseException, match="person of the directory"):
        conn.execute("INSERT INTO cycle (name) VALUES ('TEST nobody')")


# --- L2: the administrator of this cycle
def test_another_administrator_neither_approves_a_list_nor_moves_the_deadline(env):  # noqa: F811
    admin_right(env, "box")
    cid = draft(env)
    owned_by_adm(env, cid)
    env.db.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'peer')", (cid, ANN, EVE))
    with env.web() as conn:
        ask = "SELECT approve_peer_list(%s, %s, %s, %s::text[]) AS code"
        assert conn.execute(ask, (cid, ANN, BOX, [EVE])).fetchone()["code"] == "denied"
        assert conn.execute(ask, (cid, ANN, ADM, [EVE])).fetchone()["code"] == "ok"
    choose(env, cid)
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now(), closes_at = now() + interval '5 days' "
                   "WHERE id = %s", (cid,))
    later = datetime.now(timezone.utc) + timedelta(days=9)
    with env.web() as conn:
        move = "SELECT move_deadline(%s, %s, %s) AS code"
        assert conn.execute(move, (cid, BOX, later)).fetchone()["code"] == "denied"
        assert conn.execute(move, (cid, ADM, later)).fetchone()["code"] == "ok"
        assert conn.execute(move, (cid, HR, later + timedelta(days=1))).fetchone()["code"] == "ok"


# --- L3: no new cycle without the decision about access
def test_neither_the_launch_nor_the_database_goes_past_the_missing_decision(env):  # noqa: F811
    cid = draft(env)
    env.db.execute("UPDATE cycle SET closes_at = now() + interval '5 days' WHERE id = %s", (cid,))
    with env.web() as conn, pytest.raises(psycopg.errors.RaiseException, match="decided before the launch"):
        conn.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    with env.web() as conn, pytest.raises(holders.Refused, match="хто з HR"):
        testkeys.launch(conn, cid, ADM, base64.urlsafe_b64encode(b"k" * 32).decode(), 1024)


# --- L5, L9 + N5, X-d: who of HR sees anything
def closed_with_list(env):  # noqa: F811
    cid = built(env)
    return cid


def access_to_list(env, cid):  # noqa: F811
    with env.web() as conn:
        return conn.execute("SELECT participation_access(%s, %s) AS a", (HR, cid)).fetchone()["a"]


def test_a_reviewed_person_who_holds_the_hr_right_today_is_closed_to_hr(env):  # noqa: F811
    cid = closed_with_list(env)
    with env.web() as conn:
        ask = "SELECT hr_sees_scores(%s, %s, %s) AS yes"
        assert conn.execute(ask, (HR, cid, ANN)).fetchone()["yes"]
        hr_right(env, "ann")  # after the launch: not frozen as protected
        assert not conn.execute(ask, (HR, cid, ANN)).fetchone()["yes"]
        assert conn.execute(ask, (HR, cid, BOB)).fetchone()["yes"]


def test_the_list_by_name_asks_the_hr_list_and_the_record_of_the_aggregation(env):  # noqa: F811
    cid = closed_with_list(env)
    assert access_to_list(env, cid) == "no"  # no submission row, but nothing says the answers were destroyed
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8) "
                   "ON CONFLICT (cycle_id) DO UPDATE SET destroyed = 8", (cid,))
    assert access_to_list(env, cid) == "yes"
    for who in ("ann", "bob", "cat", "dan"):  # no report whose scores this HR person may see
        hr_right(env, who)
    assert access_to_list(env, cid) == "yes"
    env.db.execute("DELETE FROM directory_grant WHERE person_key = 'k-hr'")
    assert access_to_list(env, cid) == "no"


def test_a_system_person_stored_on_the_list_opens_nothing(env, monkeypatch):  # noqa: F811
    cid = closed_with_list(env)
    env.db.execute("INSERT INTO published_counts (cycle_id, destroyed) VALUES (%s, 8) ON CONFLICT DO NOTHING", (cid,))
    hr = browsers(app_of(env), "hr")["hr"]
    assert hr.get(url(cid)).status_code == 200
    monkeypatch.setenv("SURVEYS_SYSTEM_PEOPLE", HR.upper())
    assert hr.get(url(cid)).status_code == 403
    with env.web() as conn:
        assert repo_report.hr_scores_report(conn, cid, ANN, HR) is None
        assert not repo_progress.participation_access(conn, HR, cid)
    assert hr.get(f"/app/admin/progress/{cid}/participation").status_code == 404  # as an unknown cycle


# --- X-c: tables with no actor column are held by the route alone
@pytest.mark.parametrize("data", [
    {"action": "protect", "person": "k-eve"}, {"action": "unprotect", "person": "k-eve"}, {"action": "managers"},
    {"action": "decide", "reviewee": ANN, "nobody": "1"}, {"action": "decide", "reviewee": ANN, "first": "1"}])
def test_hr_who_does_not_administer_the_cycle_changes_no_choice(env, data):  # noqa: F811
    cid = draft(env)
    owned_by_adm(env, cid)
    hr = browsers(app_of(env), "hr")["hr"]
    path = f"/app/admin/cycles/{cid}/access"
    assert post(hr, path, **data).status_code == 403
    admin_right(env, "hr")  # an administrator, of other cycles only
    assert post(browsers(app_of(env), "hr")["hr"], path, **data).status_code == 404
    for table in ("cycle_protected_person", "manager_recipient_choice"):
        assert env.db.execute(f"SELECT count(*) AS n FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()["n"] == 0
    delete = f"/app/admin/manage/{cid}/delete"
    assert post(browsers(app_of(env), "hr")["hr"], delete, confirm_name="x").status_code in (403, 404)


# --- S8: everything that takes a cycle
def test_every_field_that_carries_a_cycle_is_one_the_gate_reads():
    root = pathlib.Path(veilback.__file__).parent / "web"
    fields = set()
    for path in root.rglob("*.py"):
        if path.name == "relay.py":  # the anonymous ballot relay: its JSON names a cycle, no administrator right is asked
            continue
        text = path.read_text(encoding="utf-8")
        fields |= set(re.findall(r"""(?:form|query_params|data|body)(?:\.get\(|\[)\s*["'](\w*cycle\w*|source)["']""", text))
        fields |= set(re.findall(r"""^\s*(?:async )?def \w+\(.*?\b(cycle|source)\b\s*:\s*(?:str|uuid\.UUID)""", text, re.M))
    assert fields - {"cycle_type"} <= set(cycle_access._FIELDS), fields  # a type of cycle names none


def test_every_assistant_tool_that_takes_a_cycle_is_read_only():
    from veilback.web.screens import assistant
    tools = assistant.tool_list()
    takes = {t["name"] for t in tools if "cycle" in str(t.get("inputSchema", {}))}
    assert takes == {"my_report", "team_report", "cycle_reports", "report", "heatmap", "cycle_summary"}
    assert all(t["annotations"]["readOnlyHint"] for t in tools)  # none of them is an administrator's step


# --- X-a: nothing done while acting sends a letter
P, C, R = "/app/pulse", "/app/admin/cycles/{cycle_id}", "/app/reports/{cycle_id}/{report_key}"
# address allowed while acting -> the kinds of letter its step could lead to (0218 silences them)
LETTERS = {
    **{a: ("launched", "access_approval", "lists_wait", "choose_peers", "approve_list")
       for a in (C + "/launch", P + "/waves/{cycle_id}/launch")},
    **{a: ("closed",) for a in (C + "/close", P + "/waves/{cycle_id}/close")},
    **{a: ("choose_peers", "approve_list") for a in ("/app/admin/cycles", C, "/app/nominate/open")},
    **{"/app/nominate/" + x: ("approve_list",) for x in ("add", "decide", "confirm", "approve-list")},
    "/app/nominate/late-add": ("late_wait",),
    "/app/form-changes/ask": ("form_change_wait",),
    "/app/results/release": ("report_released", "report_received", "one_to_one", "follow_up"),
    R + "/check": ("one_to_one",), "/app/results/check": ("one_to_one",),
    R + "/share": ("report_shared",),
}
# these queue a row in the request itself, which is dropped
QUEUED = frozenset({C + "/add-people", C + "/people", C + "/guest", "/app/admin/support/reissue",
                    "/app/admin/support/reissue-wave"})
# these lead to no letter. Named one by one: a new allowed address fails the test until somebody has decided about it.
# The letter about an unlock window goes for real cycles only, and nobody acts where a real cycle was ever launched (0216).
SILENT = frozenset({
    "/app/nominate/pick", "/app/nominate/late-decide",  # an approval queues only what 0218 already drops
    act_as.STOP, "/app/logout", "/app/cycles/{cycle_id}/ballots", "/app/cycles/{cycle_id}/done",
    act_as.FORM + "/decline", act_as.FORM + "/take-back", P + "/answer/{cycle_id}/ballot",
    *(R + x for x in ("/ack", "/meeting-link", "/meeting-confirm", "/share/{share_id}/withdraw", "/recommendations",
                        "/followup-tips")),
    "/app/results/calibrate", "/app/heatmap/potential",
    *(C + x for x in ("/archive", "/participants", "/copy", "/questions/preview", "/questions/add", "/questions/from",
                      "/guest-revoke", "/report-blocks", "/report-topics", "/team-intro")),
    *("/app/admin/templates" + x for x in ("", "/{template_id}/use", "/{template_id}/delete")),
    *("/app/admin/manage/{cycle_id}" + x for x in ("/rename", "/deadline", "/cancel", "/delete", "/delete-finished",
                                                   "/report-access")),
    "/app/admin/manage/series/{series_id}/delete",
    *("/app/admin/groups" + x for x in ("", "/{group_id}", "/{group_id}/delete")),
    *("/app/admin/competencies" + x for x in ("", "/{link_id}/remove", "/{link_id}/restore", "/description",
                                              "/description/{item_id}", "/description/{item_id}/remove")),
    *("/app/library" + x for x in ("", "/{item_id}", "/{item_id}/remove")),
    *("/app/admin/recommendations" + x for x in ("", "/{item_id}", "/{item_id}/step")),
    "/app/admin/support/done", "/app/admin/support/search",
    *("/app/admin/progress/{cycle_id}" + x for x in ("/fake-fill", "/fake-fill-others")),
    *("/app/unlock/{cycle_id}" + x for x in ("/open", "/cancel", "/test-keys")),
    P + "/series", P + "/series/{series_id}/waves", P + "/waves/{cycle_id}/fake-fill",
})


def test_every_address_allowed_while_acting_is_silent_about_its_letters():
    named = [set(LETTERS), set(QUEUED), set(SILENT)]
    assert set().union(*named) == set(act_as.ALLOWED) and sum(map(len, named)) == len(act_as.ALLOWED)
    migrations = pathlib.Path(veilback.__file__).parent / "migrations"
    sql = "".join((migrations / name).read_text(encoding="utf-8")
                  for name in ("0218_acted_mail.sql", "0260_late_peer_requests.sql",
                                "0328_form_changes.sql",
                                "0296_report_followup_reminder.sql"))
    silenced = {k for group in re.findall(r"acted_mail_mark\(('[^)]*')\)", sql) for k in re.findall(r"'(\w+)'", group)}
    assert {k for kinds in LETTERS.values() for k in kinds} == silenced <= set(notify.KINDS)


def acting(env):  # noqa: F811
    env.db.execute("SET surveys.act_as = 'test'")


def kinds(env, monkeypatch, cid):  # noqa: F811
    return {k for letters in send_all(env, monkeypatch, cid).values() for k, _ in letters}


def test_a_launch_and_a_release_while_acting_send_nothing(env, monkeypatch):  # noqa: F811
    cid = draft(env)
    choose(env, cid)
    acting(env)
    env.db.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    env.db.execute("RESET surveys.act_as")
    env.db.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', %s, 'x')", (cid, ADM))
    assert kinds(env, monkeypatch, cid) & {notify.LAUNCHED, notify.ACCESS_APPROVAL} == set()

    cid = built(env)
    people = browsers(app_of(env), "hr")
    check(people["hr"], cid)
    env.db.execute("UPDATE report SET checked_at = now(), checked_by = %s WHERE cycle_id = %s AND checked_at IS NULL", (HR, cid))
    acting(env)
    env.db.execute("UPDATE report SET released_at = now() WHERE cycle_id = %s", (cid,))
    env.db.execute("RESET surveys.act_as")
    got = kinds(env, monkeypatch, cid)
    assert not got & {notify.REPORT_RELEASED, notify.ONE_TO_ONE}, got

    control = built(env)  # the same without acting does write them
    check(people["hr"], control)
    release(people["hr"], control)
    assert {notify.REPORT_RELEASED, notify.ONE_TO_ONE} <= kinds(env, monkeypatch, control)


def test_what_a_request_queues_while_acting_is_dropped(env):  # noqa: F811
    cid = built(env)
    acting(env)
    for table in ("notify_added", "notify_reopened"):
        env.db.execute(f"INSERT INTO {table} (cycle_id, recipient) VALUES (%s, %s)", (cid, ANN))
        assert env.db.execute(f"SELECT count(*) AS n FROM {table} WHERE cycle_id = %s", (cid,)).fetchone()["n"] == 0, table
    env.db.execute("RESET surveys.act_as")
