"""The defects of the three-person walk (0.1.6): the HR's own peer list, the right cycle of two, a launch with nobody or
with unfinished lists, «Прибрати зі списку». The database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import contextlib
import uuid
from datetime import date

import pytest
from fastapi.testclient import TestClient

from older_cycle import older_rules
from test_surveys_testkeys import ADMIN_URL, MASTER, conns, db, dbname  # noqa: F401  (module fixtures)
from test_surveys_testkeys_walk import ADMIN, as_, make_app
from test_surveys_web_shell import STATE, FakeMsal
from veilback.web import dev_gate, holders, labels, repo_nominate, repo_report, repo_web
from veilback.web.once import Once
from veilback.web.screens import nominate, results
from veilback.web.settings import load_settings
from veilback.web.web import create_app
from sealed import sealed

TID = "11111111-1111-4111-8111-111111111111"
ENV = {"SURVEYS_RUN_MODE": "dev", "SURVEYS_WEB_DATABASE_URL": "postgresql://surveys_web@127.0.0.1/surveys_dev",
       "SURVEYS_SESSION_SECRET": "s" * 32, "SURVEYS_BASE_URL": "https://surveys.test", "SURVEYS_ENTRA_TENANT_ID": TID,
       "SURVEYS_ENTRA_CLIENT_ID": "c", "SURVEYS_ENTRA_CLIENT_SECRET": "s", "SURVEYS_TEST_KEYS": "1",
       "SURVEYS_MANUAL_SCORES": "1"}


def person(admin, email, name=None, manager=None, scopes=()):
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email, person_key) VALUES (%s, %s, %s, %s) "
                  "ON CONFLICT DO NOTHING", (email, name or email.split("@")[0], manager, "pk-" + email))
    admin.execute("INSERT INTO person_source (source_id, person_key) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                  ("s-" + email, "pk-" + email))
    for s in scopes:
        admin.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                      (email, s, "pk-" + email))


def cycle(admin, name, status="draft", rows=(), mode="employee", approver=None):
    """rows: (reviewee, reviewer, role[, approved])."""
    cid = admin.execute("INSERT INTO cycle (name, reviewer_mode, peer_approver) VALUES (%s, %s, %s) RETURNING id",
                        (name, mode, approver)).fetchone()[0]
    for reviewee, reviewer, role, *ap in rows:
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) VALUES (%s, %s, %s, %s, %s)",
                      (cid, reviewee, reviewer, role, ap[0] if ap else True))
    if status != "draft":
        admin.execute("UPDATE cycle SET status = %s, launched_at = now() WHERE id = %s", (status, cid))
    return cid


def signed_in(web, email):
    """The real app in dev mode on the real database, one person signed in through the fake identity provider."""
    msal = FakeMsal()
    msal.tid, msal.email = TID, email
    app = create_app(load_settings(ENV), connect=lambda: contextlib.nullcontext(web), msal_app=msal, master_key=MASTER)
    client = TestClient(app, base_url="https://surveys.test", follow_redirects=False, headers={"accept": "text/html"})
    client.get("/app/login")
    client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
    client.get("/app/")
    return client


def token(client):
    return client.get("/app/").text.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def fresh_sync(admin):
    for kind in ("directory", "grants"):
        admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES (%s, now()) "
                      "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = now()", (kind,))


# --- 1: the HR's own list
def test_the_named_approver_never_decides_their_own_list_even_as_admin():
    cyc = {"reviewer_mode": "approver", "peer_approver": "eve@x.test"}
    assert not nominate.may_decide(cyc, "eve@x.test", "eve@x.test", "approve", True)
    assert nominate.may_decide(cyc, "eve@x.test", "eve@x.test", "remove", True)
    assert nominate.may_decide(cyc, "boss@x.test", "boss@x.test", "approve", True)


@db
def test_the_approve_statement_refuses_the_approvers_own_list_and_passes_an_admin(conns):  # noqa: F811
    admin, web, _ = conns
    a, b = "own-a@x.test", "own-b@x.test"
    person(admin, a)
    person(admin, b)
    cid = cycle(admin, "own " + uuid.uuid4().hex, rows=[(a, a, "self"), (a, b, "peer", False)], mode="approver", approver=a)
    assert not repo_nominate.approve(web, cid, a, b, a, True)
    other = cycle(admin, "own " + uuid.uuid4().hex, rows=[(a, a, "self"), (a, b, "peer", False)])
    assert repo_nominate.approve(web, other, a, b, a, True)


# --- 2: two open cycles
@db
def test_the_cycle_where_the_person_has_something_to_do_is_picked_and_both_are_offered(conns):  # noqa: F811
    admin, web, _ = conns
    boss, me, peer = "two-boss@x.test", "two-me@x.test", "two-peer@x.test"
    person(admin, boss)
    person(admin, me, manager=boss)
    person(admin, peer)
    empty = cycle(admin, "two A empty " + uuid.uuid4().hex, status="launched")
    mine = cycle(admin, "two B mine " + uuid.uuid4().hex, rows=[(me, me, "self"), (me, peer, "peer", False)])
    for who, want in ((me, mine), (boss, mine)):
        cycles = repo_nominate.open_cycles(web, who)
        assert repo_nominate.choose_cycle(cycles)["id"] == want
    assert repo_nominate.choose_cycle([])is None
    assert {empty, mine} <= {c["id"] for c in repo_nominate.open_cycles(web, me)}
    fresh_sync(admin)
    person(admin, me, scopes=("surveys_admin",))
    page = signed_in(web, me).get("/app/nominate").text
    assert 'id="cycle-switch"' in page and f"/app/nominate?cycle={empty}" in page and f'btn sm primary" href="/app/nominate?cycle=' in page


# --- 3: launch
@db
def test_launch_refuses_nobody_and_warns_about_unfinished_lists(conns):  # noqa: F811
    admin, web, _ = conns
    client = make_app(web, enabled=True)
    nobody = cycle(admin, "TEST nobody " + uuid.uuid4().hex)
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (nobody,))
    r = client.post(f"/app/admin/cycles/{nobody}/launch", data={"test_keys": "1"}, headers=as_(ADMIN))
    assert r.status_code == 400 and holders.NO_PARTICIPANTS.split(":")[0] in r.text
    r = client.post(f"/app/admin/cycles/{nobody}/launch", data={}, headers=as_(ADMIN))
    assert r.status_code != 303
    assert admin.execute("SELECT status FROM cycle WHERE id = %s", (nobody,)).fetchone()[0] == "draft"

    person(admin, "thin@x.test", "Тетяна Тонка")
    person(admin, "w@x.test")
    thin = cycle(admin, "TEST thin " + uuid.uuid4().hex,
                 rows=[("thin@x.test", "thin@x.test", "self"), ("thin@x.test", "w@x.test", "peer", False)])
    ready = holders.readiness(web, thin)
    assert ready == {"rows": 2, "thin": ["Тетяна Тонка"], "pending": ["Тетяна Тонка"],
                     "no_manager": ["Тетяна Тонка"], "few": [("Тетяна Тонка", 4)],  # 0.1.20, lists go out together: the listed name counts before approval
                     "two_managers": [], "reviewees": {"thin@x.test"}, "no_forms": [], "waiting": [],
                     "by_hand": [], "rated_hr": [], "free_hr": ready["free_hr"],
                     "together": True, "none_approved": True, "types_off": [], "no_deadline": True}
    page = client.get(f"/app/admin/cycles/{thin}/launch", headers=as_(ADMIN)).text
    assert 'id="unfinished"' in page and "Тетяна Тонка" in page and 'id="test-keys-card"' in page


# --- 4: mark done
@db
def test_a_form_is_marked_done_by_its_person_only_after_the_permission_to_send_was_issued(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me, boss = "done-me@x.test", "done-boss@x.test"
    person(admin, me, scopes=("surveys_hr",))
    person(admin, boss)
    cid = cycle(admin, "TEST done " + uuid.uuid4().hex, status="launched", rows=[(boss, me, "report")])
    client = signed_in(web, me)
    assert "Прибрати зі списку" not in client.get("/app/").text
    data = {"csrf": token(client), "reviewee": boss, "role": "report"}
    assert client.post(f"/app/cycles/{cid}/done", data=data).status_code == 403
    assert not repo_web.mark_done(web, cid, me, boss, "report")

    admin.execute("INSERT INTO issuance (cycle_id, reviewer, reviewee, role, blinded_hash) VALUES (%s, %s, %s, 'report', %s)",
                  (cid, me, boss, b"h" * 32))
    page = client.get("/app/").text
    assert "Прибрати зі списку" in page and "після цього надіслати її вже не можна" in page and "required>" in page
    assert client.post(f"/app/cycles/{cid}/done", data=data).status_code == 303
    assert admin.execute("SELECT done FROM participant WHERE cycle_id = %s", (cid,)).fetchone()[0]


# --- 5: the home page asks for an open pulse wave
@db
def test_the_home_page_lists_an_unanswered_pulse_wave_until_the_ballot_is_taken(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me = "wave-me@x.test"
    person(admin, me, scopes=("surveys_admin",))
    series = admin.execute("INSERT INTO pulse_series (name, template_code, created_by) VALUES ('s', 'enps', 'k') "
                           "RETURNING id").fetchone()[0]
    wid = cycle(admin, "Пульс вдома " + uuid.uuid4().hex)
    admin.execute("UPDATE cycle SET kind = 'pulse' WHERE id = %s", (wid,))
    admin.execute("INSERT INTO pulse_wave (cycle_id, series_id, wave_no, closes_on) VALUES (%s, %s, 1, '2031-02-03')",
                  (wid, series))
    admin.execute("INSERT INTO pulse_wave_question (cycle_id, position, question_code, scale) "
                  "VALUES (%s, 1, 'enps', 'nps11')", (wid,))
    admin.execute("INSERT INTO pulse_audience (cycle_id, person_key) VALUES (%s, %s)", (wid, "pk-" + me))
    admin.execute("UPDATE pulse_wave SET audience_count = 1 WHERE cycle_id = %s", (wid,))
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (wid,))
    client = signed_in(web, me)
    page = client.get("/app/").text
    assert f"/app/pulse/answer/{wid}" in page and "відкрито до 03.02.2031" in page
    assert "Зараз немає форм" not in page
    admin.execute("INSERT INTO pulse_issuance (cycle_id, person_key, blinded_hash) VALUES (%s, %s, %s)",
                  (wid, "pk-" + me, b"p" * 32))
    assert f"/app/pulse/answer/{wid}" not in client.get("/app/").text


# --- 6: double click
def test_once_makes_one_thing_per_window():
    now, made = [0.0], []
    once = Once(window=5, clock=lambda: now[0])
    make = lambda: made.append(1) or len(made)  # noqa: E731
    assert (once("k", make), once("k", make), once("other", make)) == (1, 1, 2)
    now[0] = 6
    assert once("k", make) == 3
    with pytest.raises(ZeroDivisionError):
        once("bad", lambda: 1 / 0)
    assert once("bad", make) == 4


@db
def test_a_double_click_creates_one_cycle_one_series_and_one_wave(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me = "twice@x.test"
    person(admin, me, scopes=("surveys_admin", "surveys_pulse"))
    client = signed_in(web, me)
    csrf, name = token(client), "Двічі " + uuid.uuid4().hex
    first, second = (client.post("/app/admin/cycles", data={"csrf": csrf, "name": name}) for _ in range(2))
    assert first.headers["location"] == second.headers["location"]
    assert admin.execute("SELECT count(*) FROM cycle WHERE name = %s", (name,)).fetchone()[0] == 1
    first, second = (client.post("/app/pulse/series", data={"csrf": csrf, "name": name, "template": "enps"})
                     for _ in range(2))
    assert first.headers["location"] == second.headers["location"]
    url = first.headers["location"] + "/waves"
    data = {"csrf": csrf, "name": name + " 1", "closes_on": "2031-03-03"}
    first, second = client.post(url, data=data), client.post(url, data=data)
    assert (first.status_code, second.status_code) == (303, 303)
    assert first.headers["location"] == second.headers["location"]


# --- 7: the manager for report access
def test_the_reports_manager_is_shown_with_who_chose_it():
    base = {"released_at": None, "dir_manager": "d@x.test", "override_manager": None, "access_name": None}
    assert results.access_manager(base) == {"email": "d@x.test", "name": "d@x.test", "by_hr": False, "can_reset": False}
    assert results.access_manager({**base, "override_manager": "h@x.test"})["can_reset"]
    assert not results.access_manager({**base, "override_manager": "d@x.test"})["by_hr"]
    out = results.access_manager({**base, "released_at": 1, "access_manager": "s@x.test", "override_manager": "h@x.test"})
    assert out["email"] == "s@x.test" and not out["can_reset"]


@db
def test_report_access_takes_only_a_directory_person_and_can_return_to_the_directory(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    hr, me, boss = "ov-hr@x.test", "ov-me@x.test", "ov-boss@x.test"
    person(admin, hr, scopes=("surveys_hr",))
    person(admin, boss)
    person(admin, me, manager=boss)
    cid = cycle(admin, "TEST access " + uuid.uuid4().hex, status="launched", rows=[(me, me, "self")])
    admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    with admin.transaction():  # a cycle launched before 0104: only there HR may still name the manager
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET recipients_fixed = false WHERE id = %s", (cid,))
    client = signed_in(web, hr)
    csrf = token(client)

    def post(**data):
        return client.post("/app/results/access", data={"csrf": csrf, "cycle": str(cid), "reviewee": me, **data})

    def override():
        row = admin.execute("SELECT manager_email FROM report_access_override WHERE cycle_id = %s", (cid,)).fetchone()
        return row and row[0]

    r = post(manager="stranger@x.test")
    assert r.status_code == 400 and "немає в довіднику" in r.text and override() is None
    assert post(manager=hr).status_code == 303 and override() == hr
    assert post(action="reset").status_code == 303 and override() == boss
    assert repo_report.directory_manager(web, hr) is None


# --- 8: a page, not JSON
def test_known_refusals_read_as_ukrainian_sentences():
    assert labels.error_text(409, "the cycle is not a draft").startswith("Цикл уже не чернетка")
    assert labels.error_text(409, "Лише для тестових циклів") == "Лише для тестових циклів"
    assert labels.error_text(400, "bad request") == labels.ERROR_BY_STATUS[400]
    assert labels.ua_date(date(2031, 2, 3)) == labels.ua_date("2031-02-03") == "03.02.2031"


@db
def test_a_refused_page_request_is_a_page_with_a_way_back_and_a_fetch_stays_json(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me = "err@x.test"
    person(admin, me, scopes=("surveys_admin",))
    cid = cycle(admin, "TEST err " + uuid.uuid4().hex)
    client = signed_in(web, me)
    csrf = token(client)
    back = f"https://surveys.test/app/admin/cycles/{cid}"
    r = client.post(f"/app/admin/cycles/{cid}/close", data={"csrf": csrf}, headers={"referer": back})
    assert r.status_code == 409 and r.headers["content-type"].startswith("text/html")
    assert f'href="/app/admin/cycles/{cid}"' in r.text and "the cycle is not" not in r.text
    r = client.post("/app/cycles/not-a-uuid/done", data={"csrf": csrf}, headers={"referer": "https://evil.test/app/x"})
    assert r.status_code == 422 and "evil.test" not in r.text and 'href="/app/"' in r.text
    r = client.post(f"/app/admin/cycles/{cid}/close", data={"csrf": csrf}, headers={"accept": "*/*"})
    assert r.status_code == 409 and r.json()["detail"]


# --- 10: stale rights copies and the person's own report
def test_only_the_own_report_passes_when_the_copies_are_stale():
    cid = uuid.uuid4()
    mine = lambda c, who: who == "me@x.test"  # noqa: E731
    for tail in ("", "/ack", "/print", "/export.csv"):
        assert dev_gate.own_report_request(f"/app/reports/{cid}/me@x.test{tail}", mine)
        assert not dev_gate.own_report_request(f"/app/reports/{cid}/other@x.test{tail}", mine)
    assert dev_gate.own_report_request("/app/reports", mine)
    for path in ("/app/results", "/app/admin/cycles", "/app/reports/nope/me@x.test", "/app/heatmap",
                 f"/app/reports/{cid}/me@x.test/anything"):
        assert not dev_gate.own_report_request(path, mine)


@db
def test_a_scoped_person_with_stale_copies_opens_their_own_report_list_and_nothing_privileged(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me = "stale@x.test"
    person(admin, me, scopes=("surveys_hr",))
    client = signed_in(web, me)
    admin.execute("UPDATE sync_status SET last_success_at = now() - interval '30 days'")
    try:
        assert client.get("/app/reports").status_code == 200
        assert client.get(f"/app/reports/{uuid.uuid4()}/other@x.test").status_code == 503
        assert client.get("/app/results").status_code == 503
        assert client.get("/app/admin/progress").status_code == 503
    finally:
        fresh_sync(admin)


@db
def test_an_admin_without_a_manager_approves_her_own_list_on_the_page(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    hr, boss, peer = "solo-hr@x.test", "solo-boss@x.test", "solo-peer@x.test"
    person(admin, hr, scopes=("surveys_admin",))
    person(admin, boss)
    person(admin, peer)
    cid = cycle(admin, "solo " + uuid.uuid4().hex, rows=[(hr, hr, "self"), (hr, peer, "peer", False)])
    client = signed_in(web, hr)
    page = client.get(f"/app/nominate?cycle={cid}").text
    assert 'value="approve"' in page.split("Мій список")[1].split("Усі списки")[0]
    admin.execute("UPDATE directory SET manager_email = %s WHERE work_email = %s", (boss, hr))
    page = client.get(f"/app/nominate?cycle={cid}").text
    assert 'value="approve"' not in page.split("Мій список")[1].split("Усі списки")[0]
    admin.execute("UPDATE directory SET manager_email = NULL WHERE work_email = %s", (hr,))
    data = {"csrf": token(client), "cycle": str(cid), "reviewee": hr, "reviewer": peer, "action": "approve"}
    assert client.post("/app/nominate/decide", data=data).status_code == 303


# --- 9: words
@db
def test_the_pages_speak_ukrainian_and_name_people(conns):  # noqa: F811
    with older_rules(conns[0]):  # what a cycle launched before 0190 does
        admin, web, _ = conns
        fresh_sync(admin)
        me, ann = "words@x.test", "words-ann@x.test"
        person(admin, me, scopes=("surveys_admin", "surveys_hr"))
        person(admin, ann, "Ганна Слово")
        cid = cycle(admin, "TEST words " + uuid.uuid4().hex, status="launched", rows=[(ann, me, "peer"), (ann, ann, "self")])
        client = signed_in(web, me)
        page = client.get(f"/app/admin/cycles/{cid}/launch").text
        assert ">Триває збір</span>" in page and ">launched<" not in page
        assert "Відповіді колег і підлеглих показуємо лише разом." in client.get("/app/").text

        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)", (cid, ann, sealed(admin, cid, ann, {})))
        r = client.post("/app/results/calibrate",
                        data={"csrf": token(client), "cycle": str(cid), f"c:{ann}": "9", f"w:{ann}": "x"})
        assert r.status_code == 400 and "Ганна Слово: оцінка має бути" in r.text and f"{ann}: оцінка" not in r.text


@db
def test_the_home_page_does_not_promise_anonymity_for_a_cycle_with_system_keys(conns):  # noqa: F811
    admin, web, _ = conns
    fresh_sync(admin)
    me = "keys-me@x.test"
    person(admin, me, scopes=("surveys_admin",))
    cid = cycle(admin, "TEST keys " + uuid.uuid4().hex, rows=[(me, me, "self")])
    admin.execute("UPDATE cycle SET test_keys = true WHERE id = %s", (cid,))
    admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (cid,))
    page = signed_in(web, me).get("/app/").text
    assert 'id="home-test-keys"' in page and "показують лише групою" not in page
