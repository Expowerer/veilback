"""Changing one's mind about a cycle (migration 0076): delete, rename, deadline, cancel, auto-close. Every refusal is
checked twice: in the SQL (as surveys_web / surveys_aggregate) and through the route. Needs a scratch Postgres."""
import contextlib
import dataclasses
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone

import psycopg
import pytest
from fastapi.testclient import TestClient
from older_cycle import older_rules
from psycopg.rows import dict_row

from veilback.core.run_mode import mode_for
from veilback.jobs import lifecycle
from veilback.web import repo_manage, repo_pulse
from veilback.web.web import create_app
from sealed import sealed
from test_surveys_cycle_setup import SETTINGS
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)
import an_admin
from test_surveys_web_shell import STATE, FakeMsal, FakeRepo

DEV = {"SURVEYS_RUN_MODE": "dev"}
pytestmark = db


def uniq(prefix="TEST c"):
    return f"{prefix} {uuid.uuid4().hex[:6]}"


def cycle(admin, status="draft", closes=None, real=False, launched_ago=2, flushed=False):
    """(id, name). A launched / closed cycle has its signing keys, one question, one person and two sealed answers."""
    cid, name = uuid.uuid4(), uniq()
    admin.execute("INSERT INTO cycle (id, name, closes_at) VALUES (%s, %s, %s)", (cid, name, closes))
    admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id) VALUES (%s, 1, 'q1')", (cid,))
    admin.execute("INSERT INTO participant VALUES (%s, 'a@x.test', 'a@x.test', 'self', true)", (cid,))
    if status != "draft":
        admin.execute("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                      "VALUES (%s, 'self', 'p', 'f', 'secret')", (cid,))
        with older_rules(admin):  # closing by itself and the free deadline: cycles launched before 0190
            admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() - make_interval(hours => %s) "
                          "WHERE id = %s", (launched_ago, cid))
        admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING", (cid,))  # as at launch
        for _ in range(2):
            admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                          (uuid.uuid4(), cid, b"t" * 32, b"c" * 60))
    if status in ("closed", "released", "abandoned"):
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    if flushed:
        admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    if real or status in ("released", "abandoned"):  # states a test cannot reach the honest way
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE cycle SET real_run = %s, status = %s WHERE id = %s", (real, status, cid))
    return cid, name


def one(admin, sql, *params):
    return admin.execute(sql, params).fetchone()[0]


def status(admin, cid):
    row = admin.execute("SELECT status FROM cycle WHERE id = %s", (cid,)).fetchone()
    return row and row[0]


def answers(admin, cid):
    return one(admin, "SELECT count(*) FROM submission WHERE cycle_id = %s", cid)


def keys_left(admin, cid):
    return one(admin, "SELECT count(*) FROM cycle_role_key WHERE cycle_id = %s AND sign_private_key_enc IS NOT NULL", cid)


@contextlib.contextmanager
def web_conn(dbname):  # a connection of its own, so two requests really run at once
    dsn = psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname)
    with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as c:
        c.execute("SET ROLE surveys_web")
        yield c


def client(dbname, mode="dev", scopes=("surveys_admin", "surveys_pulse")):
    repo = FakeRepo()
    repo.scopes["ann@x.test"] = set(scopes)
    if "surveys_admin" in scopes:
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as owner:
            an_admin.make(owner)
            owner.execute("INSERT INTO directory_grant (email, scope, person_key) SELECT email, 'surveys_pulse', person_key "
                          "FROM directory_grant WHERE email = 'ann@x.test' AND scope = 'surveys_admin' ON CONFLICT DO NOTHING")
    settings = dataclasses.replace(SETTINGS, dev_test_launch=mode == "dev", test_mode=False)
    assert mode_for(settings.test_mode, settings.dev_test_launch) == mode
    app = create_app(settings, connect=lambda: web_conn(dbname), repo=repo, msal_app=FakeMsal())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.get("/app/login")
    c.get("/app/auth/callback", params={"code": "c", "state": STATE})
    token = re.search(r'name="csrf" value="([^"]+)"', c.get(f"/app/admin/manage/{NOTHING_DRAFT}").text)
    c.csrf = token.group(1) if token else None
    return c


NOTHING_DRAFT = uuid.uuid4()


@pytest.fixture(scope="module", autouse=True)
def _token_page(conns):  # noqa: F811
    conns[0].execute("INSERT INTO cycle (id, name) VALUES (%s, 'TEST token page')", (NOTHING_DRAFT,))


def post(c, cid, action, **data):
    return c.post(f"/app/admin/manage/{cid}/{action}", data={"csrf": c.csrf, **data})


def later(hours=48):
    return datetime.now(timezone.utc) + timedelta(hours=hours)


# --- delete
def test_delete_draft_in_sql(conns):  # noqa: F811
    admin, web, agg = conns
    cid, name = cycle(admin)
    admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'participants', 'a', 'gen')", (cid,))
    assert repo_manage.delete_draft(web, cid, "adm", name + "x") == "name" and status(admin, cid) == "draft"
    for state in ("launched", "closed", "released", "abandoned"):
        other, other_name = cycle(admin, state)
        assert repo_manage.delete_draft(web, other, "adm", other_name) == "status" and status(admin, other) == state
    real, real_name = cycle(admin, real=True)
    assert repo_manage.delete_draft(web, real, "adm", real_name) == "real"
    for conn in (web, agg):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM cycle WHERE id = %s", (cid,))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        agg.execute("SELECT delete_draft_cycle(%s, 'x', %s)", (cid, name))
    assert repo_manage.delete_draft(web, cid, "adm", name) == "ok" and status(admin, cid) is None
    assert [r[0] for r in admin.execute("SELECT action FROM cycle_change WHERE cycle_id = %s ORDER BY id", (cid,))] == [
        "draft_history", "delete_draft"]
    assert repo_manage.delete_draft(web, cid, "adm", name) == "not_found"


def test_every_table_that_points_at_a_cycle_is_decided(conns):  # noqa: F811
    admin = conns[0]
    found = {r[0] for r in admin.execute(
        "SELECT conrelid::regclass::text FROM pg_constraint WHERE contype = 'f' "
        "AND confdeltype <> 'c' "  # ON DELETE CASCADE: the database itself removes the rows with the draft
        "AND confrelid IN ('cycle'::regclass, 'pulse_wave'::regclass, 'participant'::regclass)")}
    body = one(admin, "SELECT prosrc FROM pg_proc WHERE proname = 'delete_draft_cycle'")
    deleted = set(re.findall(r"DELETE FROM (\w+)", body))
    never_on_a_draft = {  # written only from launch on; a row here makes the delete fail, nothing is lost
        "cycle_key", "cycle_role_key", "issuance", "submission", "spent_token", "report", "published_counts",
        "cycle_flushed", "relay_event", "cycle_holder", "wrapped_share", "submission_receipt", "unlock_window",
        "holder_leak", "report_access", "cycle_reshuffled", "reissue_log", "notify_outbox", "notify_request",
        "notify_close_request", "retention_purge", "cycle_code_announced", "pulse_issuance", "pulse_result",
        "cycle_cancel_request", "reminder_record", "cycle_aggregation_time", "receipt", "relay_unclean_start",
        "ballot_reissue", "outside_reviewer_count", "late_reviewer_count", "cycle_reviewee_person", "notify_added"}
    undecided = found - deleted - never_on_a_draft
    known = {r[0] for r in admin.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")}
    assert not undecided, f"decide what delete_draft_cycle does with {undecided} (known tables: {sorted(known)})"


def test_delete_series_and_draft_wave_in_sql(conns):  # noqa: F811
    admin, web, _ = conns
    close_on = repo_pulse.min_close_date(date.today())
    name = uniq("TEST s")
    series = repo_pulse.create_series(web, name, "monthly", "k1")
    wave = repo_pulse.draft_wave(web, series, "TEST w1", close_on)
    assert repo_manage.delete_series(web, series, "adm", "wrong") == "name"
    assert repo_manage.delete_series(web, series, "adm", name) == "ok"
    assert status(admin, wave) is None and repo_manage.get_series(web, series) is None
    name = uniq("TEST s")
    series = repo_pulse.create_series(web, name, "monthly", "k1")
    wave = repo_pulse.draft_wave(web, series, "TEST w1", close_on)
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (wave,))
    assert repo_manage.delete_series(web, series, "adm", name) == "status"
    assert repo_manage.delete_draft(web, wave, "adm", "TEST w1") == "status"
    assert status(admin, wave) == "launched"


def test_delete_through_the_routes(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    c, real_mode = client(dbname), None
    cid, name = cycle(admin)
    page = c.get(f"/app/admin/manage/{cid}")
    assert page.status_code == 200 and "Видалити чернетку" in page.text
    wrong = post(c, cid, "delete", confirm_name="nope")
    assert wrong.status_code == 400 and "Назва не збігається" in wrong.text and status(admin, cid) == "draft"
    closed_page = c.get(f"/app/admin/cycles/{cycle(admin, 'closed')[0]}").text
    assert 'id="no-reopen"' in closed_page and "Копіювати цикл" in closed_page
    assert client(dbname, scopes=("surveys_hr",)).get(f"/app/admin/manage/{cid}").status_code == 403
    launched, launched_name = cycle(admin, "launched")
    r = post(c, launched, "delete", confirm_name=launched_name)
    assert r.status_code == 409 and status(admin, launched) == "launched"
    real, real_name = cycle(admin, real=True)
    r = post(c, real, "delete", confirm_name=real_name)
    assert r.status_code == 409 and 'id="real-path"' in r.text and status(admin, real) == "draft"
    ok = post(c, cid, "delete", confirm_name=name)
    assert ok.status_code == 303 and ok.headers["location"] == "/app/admin/cycles" and status(admin, cid) is None
    assert post(c, cid, "delete", confirm_name=name).status_code == 404

    series_name = uniq("TEST s")
    series = repo_pulse.create_series(web, series_name, "monthly", "k1")
    wave = repo_pulse.draft_wave(web, series, "TEST w1", repo_pulse.min_close_date(date.today()))
    base = f"/app/admin/manage/series/{series}"
    assert "Видалити серію" in c.get(base).text
    bad = c.post(base + "/delete", data={"csrf": c.csrf, "confirm_name": "no"})
    assert bad.status_code == 400 and status(admin, wave) == "draft"
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (wave,))
    assert c.post(base + "/delete", data={"csrf": c.csrf, "confirm_name": series_name}).status_code == 409
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'draft' WHERE id = %s", (wave,))
    assert c.post(base + "/delete", data={"csrf": c.csrf, "confirm_name": series_name}).status_code == 303
    assert status(admin, wave) is None


# --- rename and deadline
def test_rename_in_sql(conns):  # noqa: F811
    admin, web, _ = conns
    for state in ("draft", "launched", "closed"):
        cid, _name = cycle(admin, state)
        new = uniq("TEST r")
        assert repo_manage.rename(web, cid, "adm", new) == "ok"
        assert one(admin, "SELECT name FROM cycle WHERE id = %s", cid) == new
    for state in ("released", "abandoned"):
        cid, _name = cycle(admin, state)
        assert repo_manage.rename(web, cid, "adm", "TEST z") == "status"
        with pytest.raises(psycopg.errors.RaiseException):
            web.execute("UPDATE cycle SET name = 'TEST z' WHERE id = %s", (cid,))
    real, _name = cycle(admin, "launched", real=True)
    assert repo_manage.rename(web, real, "adm", "TEST z") == "real"
    cid, _name = cycle(admin)
    for bad in ("", " x", "x" * 201):
        assert repo_manage.rename(web, cid, "adm", bad) == "bad_name"


def test_deadline_in_sql_and_a_pulse_wave_follows(conns):  # noqa: F811
    admin, web, _ = conns
    cid, _ = cycle(admin, "launched", closes=later(200))
    for closes in (later(400), later(1)):
        assert repo_manage.move_deadline(web, cid, "adm", closes) == "ok"
        assert one(admin, "SELECT closes_at FROM cycle WHERE id = %s", cid) == closes
    assert repo_manage.move_deadline(web, cid, "adm", later(-1)) == "past"
    assert repo_manage.move_deadline(web, cid, "adm", None) == "past"
    for state in ("draft", "closed", "released", "abandoned"):
        other, _n = cycle(admin, state)
        assert repo_manage.move_deadline(web, other, "adm", later()) == "status"
    real, _n = cycle(admin, "launched", real=True)
    assert repo_manage.move_deadline(web, real, "adm", later()) == "real"

    series = repo_pulse.create_series(web, uniq("TEST s"), "monthly", "k1")
    wave = repo_pulse.draft_wave(web, series, "TEST w1", repo_pulse.min_close_date(date.today()))
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (wave,))
    moved = later(24 * 30)
    assert repo_manage.move_deadline(web, wave, "adm", moved) == "ok"
    assert repo_pulse.get_wave(web, wave)["closes_on"] == one(
        admin, "SELECT (%s::timestamptz AT TIME ZONE 'Europe/Kyiv')::date", moved)
    with pytest.raises(psycopg.errors.RaiseException):  # nothing else of a launched wave moves
        web.execute("UPDATE pulse_wave SET wave_no = 9 WHERE cycle_id = %s", (wave,))
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (wave,))
    with pytest.raises(psycopg.errors.RaiseException):
        web.execute("UPDATE pulse_wave SET closes_on = closes_on + 1 WHERE cycle_id = %s", (wave,))


def test_rename_and_deadline_through_the_routes(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    c = client(dbname)
    cid, _name = cycle(admin, "launched")
    assert post(c, cid, "rename", name="").status_code == 400
    new = uniq("TEST r")
    assert post(c, cid, "rename", name=new).status_code == 303
    assert one(admin, "SELECT name FROM cycle WHERE id = %s", cid) == new
    past = post(c, cid, "deadline", closes_at="2001-01-01T10:00")
    assert past.status_code == 400 and "в майбутньому" in past.text
    assert post(c, cid, "deadline", closes_at="garbage").status_code == 400
    assert post(c, cid, "deadline", closes_at="2099-05-06T12:00").status_code == 303
    assert one(admin, "SELECT to_char(closes_at AT TIME ZONE 'Europe/Kyiv', 'DD.MM.YYYY HH24:MI') FROM cycle "
                      "WHERE id = %s", cid) == "06.05.2099 12:00"
    closed, _n = cycle(admin, "closed")
    assert post(c, closed, "deadline", closes_at="2099-05-06T12:00").status_code == 409
    assert "Відкрити приймання відповідей знову неможливо" in c.get(f"/app/admin/manage/{closed}").text
    released, _n = cycle(admin, "released")
    assert post(c, released, "rename", name="TEST z").status_code == 409
    real, real_name = cycle(admin, "launched", real=True)
    for action, data in (("rename", {"name": "TEST z"}), ("deadline", {"closes_at": "2099-05-06T12:00"})):
        assert post(c, real, action, **data).status_code == 409
    assert one(admin, "SELECT name FROM cycle WHERE id = %s", real) == real_name

    series = repo_pulse.create_series(web, uniq("TEST s"), "monthly", "k1")
    wave = repo_pulse.draft_wave(web, series, "TEST w1", repo_pulse.min_close_date(date.today()))
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (wave,))
    assert post(c, wave, "deadline", closes_on=date.today().isoformat()).status_code == 400  # under 3 working days
    assert post(c, wave, "deadline", closes_on="2099-05-06").status_code == 303
    assert repo_pulse.get_wave(web, wave)["closes_on"] == date(2099, 5, 6)


# --- cancel
def test_cancel_refusals_in_sql(conns):  # noqa: F811
    admin, web, agg = conns
    cid, name = cycle(admin, "launched")
    assert repo_manage.request_cancel(web, cid, "adm", name + "!", "why") == "name"
    assert repo_manage.request_cancel(web, cid, "adm", name, "  ") == "reason"
    assert status(admin, cid) == "launched" and keys_left(admin, cid) == 1
    for state in ("draft", "released", "abandoned"):
        other, other_name = cycle(admin, state)
        assert repo_manage.request_cancel(web, other, "adm", other_name, "why") == "status"
    real, real_name = cycle(admin, "launched", real=True)
    assert repo_manage.request_cancel(web, real, "adm", real_name, "why") == "real"
    assert status(admin, real) == "launched" and keys_left(admin, real) == 1
    opened, opened_name = cycle(admin, "closed", flushed=True)
    admin.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', %s)",
                  (opened, sealed(admin, opened, "a@x.test", {})))
    assert repo_manage.request_cancel(web, opened, "adm", opened_name, "why") == "opened"
    opening, opening_name = cycle(admin, "closed", flushed=True)
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s)", (opening,))
    admin.execute("INSERT INTO unlock_window (cycle_id, opened_by) VALUES (%s, 'adm')", (opening,))
    assert repo_manage.request_cancel(web, opening, "adm", opening_name, "why") == "opening"
    for sql in ("DELETE FROM submission", "INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) "
                "VALUES (gen_random_uuid(), 'a', 'b')"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            web.execute(sql)
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        agg.execute("SELECT request_cycle_cancel(%s, 'a', %s, 'r')", (cid, name))


def test_the_job_destroys_the_answers_of_a_cancelled_cycle_and_nothing_else_opens_it(conns):  # noqa: F811
    admin, web, agg = conns
    cid, name = cycle(admin, "launched")
    bystander, _ = cycle(admin, "closed", flushed=True)
    assert repo_manage.request_cancel(web, cid, "adm@x.test", name, " wrong people ") == "ok"
    assert status(admin, cid) == "closed" and keys_left(admin, cid) == 0 and answers(admin, cid) == 2
    assert repo_manage.request_cancel(web, cid, "adm", name, "again") == "already"
    assert cid.__str__() not in lifecycle.carry_out_cancellations(agg)  # the relay has not written its last ballot
    assert answers(admin, cid) == 2
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    admin.execute("INSERT INTO cycle_reshuffled (cycle_id) VALUES (%s)", (cid,))
    for sql in ("INSERT INTO unlock_window (cycle_id, opened_by) VALUES (%s, 'adm')",
                "INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, 'a@x.test', '{}')"):
        with pytest.raises(psycopg.errors.RaiseException, match="being cancelled"):
            admin.execute(sql, (cid,))
    assert lifecycle.run_pending(agg, DEV)["cancelled"] == [str(cid)]
    assert status(admin, cid) == "abandoned" and answers(admin, cid) == 0
    assert admin.execute("SELECT received, rejected, destroyed, abandon_reason FROM published_counts WHERE cycle_id = %s",
                         (cid,)).fetchone() == (2, 0, 2, "cancelled")
    assert admin.execute("SELECT actor, holder FROM cycle_audit WHERE cycle_id = %s AND action = 'abandon'",
                         (cid,)).fetchone() == ("adm@x.test", "system:cancel")
    assert one(admin, "SELECT reason FROM cycle_cancel_request WHERE cycle_id = %s", cid) == "wrong people"
    assert lifecycle.carry_out_cancellations(agg) == []
    assert status(admin, bystander) == "closed" and answers(admin, bystander) == 2


def test_one_failing_cancel_does_not_stop_the_next(conns, monkeypatch):  # noqa: F811
    admin, web, agg = conns
    ids = []
    for _ in range(2):
        cid, name = cycle(admin, "closed", flushed=True)
        assert repo_manage.request_cancel(web, cid, "adm", name, "why") == "ok"
        ids.append(str(cid))
    real_abandon = lifecycle._abandon

    def broken(conn, cycle_id, *args):
        if cycle_id == ids[0]:
            raise RuntimeError("boom")
        return real_abandon(conn, cycle_id, *args)
    monkeypatch.setattr(lifecycle, "_abandon", broken)
    done = lifecycle.carry_out_cancellations(agg)
    assert ids[1] in done and ids[0] not in done and answers(admin, ids[0]) == 2


def test_cancel_through_the_routes(conns, dbname):  # noqa: F811
    admin, _, agg = conns
    c = client(dbname)
    cid, name = cycle(admin, "launched")
    assert "Скасувати цикл" in c.get(f"/app/admin/manage/{cid}").text
    wrong = post(c, cid, "cancel", confirm_name="x", reason="why")
    assert wrong.status_code == 400 and "Назва не збігається" in wrong.text and status(admin, cid) == "launched"
    assert post(c, cid, "cancel", confirm_name=name, reason="").status_code == 400
    hr = client(dbname, scopes=("surveys_hr",))
    assert hr.post(f"/app/admin/manage/{cid}/cancel", data={"csrf": hr.csrf or "", "confirm_name": name,
                                                            "reason": "x"}).status_code == 403
    draft, draft_name = cycle(admin)
    assert post(c, draft, "cancel", confirm_name=draft_name, reason="why").status_code == 409
    real, real_name = cycle(admin, "closed", real=True)
    page = c.get(f"/app/admin/manage/{real}").text
    assert 'id="real-path"' in page and "veilback." not in page and "Скасувати цикл" not in page
    assert "про витік" not in page and 'id="stop-path"' not in page  # a closed cycle is not stopped (0350)
    assert post(c, real, "cancel", confirm_name=real_name, reason="why").status_code == 409
    ok = post(c, cid, "cancel", confirm_name=name, reason="why")
    assert ok.status_code == 303
    assert 'id="cancel-pending"' in c.get(ok.headers["location"]).text
    assert post(c, cid, "cancel", confirm_name=name, reason="why").status_code == 409
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (cid,))
    lifecycle.carry_out_cancellations(agg)
    assert status(admin, cid) == "abandoned"
    assert "знищено непрочитаними. Причина: why" in c.get(f"/app/admin/manage/{cid}").text


def test_two_requests_at_once(conns, dbname):  # noqa: F811
    admin, _, _ = conns

    def both(call):
        with ThreadPoolExecutor(2) as pool:
            return sorted(pool.map(call, range(2)))

    def sql(fn, *args):
        def call(_):
            with web_conn(dbname) as conn:
                return fn(conn, *args)
        return call

    cid, name = cycle(admin, "launched")
    assert both(sql(repo_manage.request_cancel, cid, "adm", name, "why")) == ["already", "ok"]
    cid, name = cycle(admin)
    assert both(sql(repo_manage.delete_draft, cid, "adm", name)) == ["not_found", "ok"]

    clients = [client(dbname), client(dbname)]
    cid, name = cycle(admin, "launched")
    assert both(lambda i: post(clients[i], cid, "cancel", confirm_name=name, reason="why").status_code) == [303, 409]
    assert one(admin, "SELECT count(*) FROM cycle_cancel_request WHERE cycle_id = %s", cid) == 1
    cid, name = cycle(admin)
    assert both(lambda i: post(clients[i], cid, "delete", confirm_name=name).status_code) == [303, 404]


def test_real_mode_refuses_everything_but_a_draft_delete(conns, dbname):  # noqa: F811
    admin, _, agg = conns
    c = client(dbname, mode="real")
    cid, name = cycle(admin)
    launched, launched_name = cycle(admin, "launched")
    for target, action, data in ((cid, "rename", {"name": "TEST z"}),
                                 (launched, "deadline", {"closes_at": "2099-05-06T12:00"}),
                                 (launched, "cancel", {"confirm_name": launched_name, "reason": "r"})):
        r = post(c, target, action, **data)
        assert r.status_code == 409 and 'id="real-path"' in r.text, action
    assert status(admin, cid) == "draft" and status(admin, launched) == "launched"
    assert post(c, cid, "delete", confirm_name=name).status_code == 303 and status(admin, cid) is None
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.run_pending(agg, {})


# --- the deadline
def test_a_passed_deadline_closes_the_test_cycle_and_only_that(conns):  # noqa: F811
    admin, web, agg = conns
    due, _ = cycle(admin, "launched", closes=later(-0.5))
    untouched = {
        "in grace": cycle(admin, "launched", closes=datetime.now(timezone.utc) - timedelta(seconds=10))[0],
        "future": cycle(admin, "launched", closes=later(1))[0],
        "no date": cycle(admin, "launched")[0],
        "passed before launch": cycle(admin, "launched", closes=later(-5), launched_ago=1)[0],
        "real": cycle(admin, "launched", closes=later(-0.5), real=True)[0],
    }
    closed = lifecycle.run_pending(agg, DEV)["closed"]
    assert str(due) in closed and status(admin, due) == "closed" and keys_left(admin, due) == 0
    assert answers(admin, due) == 2
    for why, cid in untouched.items():
        assert str(cid) not in closed and status(admin, cid) == "launched" and keys_left(admin, cid) == 1, why
        assert agg.execute("SELECT close_due_cycle(%s)", (cid,)).fetchone()[0] is False, why
    assert one(admin, "SELECT count(*) FROM cycle_change WHERE cycle_id = %s AND action = 'auto_close'", due) == 1
    for conn, sql in ((agg, "UPDATE cycle SET status = 'closed'"), (web, "SELECT close_due_cycle(gen_random_uuid())")):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(sql)
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.run_pending(agg, {"SURVEYS_RUN_MODE": "real"})


def test_a_cancelled_pulse_wave_is_destroyed_by_the_same_job(conns, dbname):  # noqa: F811
    admin, web, agg = conns
    series = repo_pulse.create_series(web, uniq("TEST s"), "monthly", "k1")
    name = uniq("TEST w")
    wave = repo_pulse.draft_wave(web, series, name, repo_pulse.min_close_date(date.today()))
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched', launched_at = now() WHERE id = %s", (wave,))
    admin.execute("INSERT INTO published_counts (cycle_id) VALUES (%s)", (wave,))
    admin.execute("INSERT INTO submission (id, cycle_id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                  (uuid.uuid4(), wave, b"t" * 32, b"c" * 60))
    assert repo_manage.request_cancel(web, wave, "adm", name, "why") == "ok"
    admin.execute("INSERT INTO cycle_flushed (cycle_id) VALUES (%s)", (wave,))
    with pytest.raises(psycopg.errors.RaiseException, match="being cancelled"):
        admin.execute("INSERT INTO pulse_result (cycle_id) VALUES (%s)", (wave,))
    assert str(wave) in lifecycle.carry_out_cancellations(agg)
    assert status(admin, wave) == "abandoned" and answers(admin, wave) == 0
    page = client(dbname).get(f"/app/pulse/waves/{wave}")
    assert 'id="cancelled"' in page.text and 'id="abandoned"' not in page.text
