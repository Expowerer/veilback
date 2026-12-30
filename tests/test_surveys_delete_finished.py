"""Deleting a finished cycle for good (0142): what is refused, what goes, what stays. Every test works on a database of
its own, made for it and dropped after it (the `env` fixture)."""
import threading
import uuid

import psycopg
import pytest

from veilback.jobs import retention_purge
from veilback.web import repo_cycles, repo_manage
from sealed import sealed
from test_surveys_archive import app_of, browsers, needs_db, post
from test_surveys_assistant import both_rules, rules, env, mail  # noqa: F401 (env is a fixture)

pytestmark = needs_db


def name_of(env, cid):
    return env.db.execute("SELECT name FROM cycle WHERE id = %s", (cid,)).fetchone()["name"]


def tables(env):
    """Every table of the schema with a cycle id."""
    return [r["t"] for r in env.db.execute(
        "SELECT c.table_name AS t FROM information_schema.columns c JOIN information_schema.tables t USING (table_schema, table_name) "
        "WHERE c.table_schema = 'public' AND c.column_name = 'cycle_id' AND t.table_type = 'BASE TABLE'")]


def rows(env, cid):
    found = {t: env.db.execute(f"SELECT count(*) AS n FROM {t} WHERE cycle_id = %s", (cid,)).fetchone()["n"] for t in tables(env)}
    return {t: n for t, n in found.items() if n}


def fill(env, cid):
    """A row in the tables the seed left empty; the rules that no longer let it in are off."""
    ann, bob = mail("ann"), mail("bob")
    with env.db.transaction():
        run = env.db.execute
        run("SET LOCAL session_replication_role = replica")
        run("UPDATE report SET reviewee_person = 'k-' || split_part(reviewee, '@', 1) WHERE cycle_id = %s", (cid,))
        for sql, *params in (
                ("INSERT INTO cycle_key (cycle_id, hpke_public_key, hpke_fingerprint) VALUES (%s, %s, 'f')", b"k" * 32),
                ("INSERT INTO cycle_role_key (cycle_id, role, sign_public_key, sign_fingerprint, sign_private_key_enc) "
                 "VALUES (%s, 'self', 'p', 'f', 'secret')",),
                ("INSERT INTO cycle_holder (cycle_id, idx, email, public_key, fingerprint) VALUES (%s, 1, 'h@x.test', %s, %s)",
                 b"k" * 32, "f" * 64),
                ("INSERT INTO wrapped_share (cycle_id, idx, ciphertext) VALUES (%s, 1, %s)", b"c" * 60),
                ("INSERT INTO submission (cycle_id, id, target_commit, ciphertext) VALUES (%s, %s, %s, %s)",
                 uuid.uuid4(), b"t" * 32, b"c" * 60),
                ("INSERT INTO unlock_window (cycle_id, opened_by, status) VALUES (%s, 'adm@x.test', 'done')",),
                ("INSERT INTO report_version (cycle_id, reviewee, version, payload, released_at) SELECT cycle_id, reviewee, 1, "
                 "payload, now() FROM report WHERE cycle_id = %s",),
                ("INSERT INTO report_potential (cycle_id, person_key, potential) VALUES (%s, 'k-ann', %s)",
                 sealed(env.db, cid, ann, "high", "potential")),
                ("INSERT INTO ballot_reissue (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'self')", ann, ann),
                ("INSERT INTO hr_marked_done (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'self')", bob, bob),
                ("INSERT INTO notify_outbox (cycle_id, kind, recipient, slot) VALUES (%s, 'closed', %s, 'once')", ann),
                ("INSERT INTO cycle_cancel_request (cycle_id, requested_by, reason) VALUES (%s, 'adm@x.test', 'why')",),
                ("INSERT INTO one_to_one (cycle_id, reviewee, link, link_by, link_at) VALUES (%s, %s, 'https://x.test/', 'k-mgr', now())", ann),
                ("INSERT INTO report_recommendation (cycle_id, reviewee, recommendations) VALUES (%s, %s, %s)", ann,
                 sealed(env.db, cid, ann, "[]", "recommendations")),
                ("INSERT INTO one_to_one_notice (cycle_id, person_key, sent_on, last_on) VALUES (%s, 'k-mgr', '2027-03-05', '2027-03-05')",),
                ("INSERT INTO cycle_protected_person (cycle_id, person_key) VALUES (%s, 'k-hr') ON CONFLICT DO NOTHING",),
                ("INSERT INTO cycle_admin (cycle_id, person_key, added_by) VALUES (%s, 'k-mgr', '')",),
                ("INSERT INTO cycle_hr_viewer (cycle_id, person_key) VALUES (%s, 'k-hr') ON CONFLICT DO NOTHING",),
                ("INSERT INTO report_recipient_named (cycle_id, reviewee, person_key) VALUES (%s, %s, 'k-mgr')", ann),
                ("INSERT INTO fill_range (cycle_id, day, range) VALUES (%s, '2027-03-05', 'few')",),
                ("INSERT INTO peer_list (cycle_id, reviewee, entered_by, entered_role, entered_at, held) VALUES (%s, %s, %s, 'self', now(), true) ON CONFLICT DO NOTHING",
                 ann, ann),
                ("INSERT INTO held_form (cycle_id, reviewee, reviewer, role) VALUES (%s, %s, %s, 'self') ON CONFLICT DO NOTHING", ann, ann),
                ("INSERT INTO reminder_middle_done (cycle_id, slot) VALUES (%s, '2027-03-05')",),
                ("INSERT INTO fill_moment (cycle_id, moment, day, range) VALUES (%s, 'middle', '2027-03-05', 'few')",),
                ("INSERT INTO fill_base (cycle_id, reviewee, reviewer, role) SELECT cycle_id, reviewee, reviewer, role "
                 "FROM participant WHERE cycle_id = %s",),
                ("INSERT INTO peer_choice_open (cycle_id) VALUES (%s) ON CONFLICT DO NOTHING",),
                ("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, 'launch', 'adm@x.test', 'test launch')",)):
            run(sql, (cid, *params))
        run("INSERT INTO unlock_share (window_id, idx, holder_email, ciphertext) SELECT id, 1, 'h@x.test', %s FROM unlock_window "
            "WHERE cycle_id = %s", (b"c" * 60, cid))


def archived(env):
    cid = env.cycle("released")
    with env.web() as conn:
        assert repo_cycles.set_archived(conn, cid, "adm@x.test", True)
    return cid


@both_rules
def test_everything_of_the_cycle_goes_and_the_audit_rows_stay(env):  # noqa: F811
    cid, other = archived(env), archived(env)
    fill(env, cid)
    fill(env, other)
    before, beside = rows(env, cid), rows(env, other)
    assert {"submission", "wrapped_share", "cycle_key", "cycle_role_key", "report", "report_version", "participant"} <= set(before)
    assert NEW <= set(before)  # filled here, so it is proven that they are emptied
    audit = env.db.execute("SELECT count(*) AS n FROM cycle_audit WHERE cycle_id = %s", (cid,)).fetchone()["n"]
    name = name_of(env, cid)
    with env.web() as conn:
        assert repo_manage.delete_finished(conn, cid, "adm@x.test", name) == "ok"
        assert repo_manage.delete_finished(conn, cid, "adm@x.test", name) == "not_found"  # a second click
    assert set(rows(env, cid)) == {"cycle_change"}
    assert env.db.execute("SELECT count(*) AS n FROM unlock_share").fetchone()["n"] == 1  # the other cycle's
    assert rows(env, other) == beside
    log = env.db.execute("SELECT action, actor, detail FROM cycle_change WHERE cycle_id = %s ORDER BY id", (cid,)).fetchall()
    assert [r["action"] for r in log] == ["archive"] + ["cycle_history"] * audit + ["delete_cycle"]
    assert (log[-1]["actor"], log[-1]["detail"]) == ("adm@x.test", f"released: {name}")
    assert "launch: test launch" in [r["detail"] for r in log]
    assert env.db.execute("SELECT count(*) AS n FROM cycle_delete_ticket").fetchone()["n"] == 0


# every table with a cycle id that came after 0.1.18; the second group is only part of a transaction or stays on purpose
NEW = {"one_to_one", "one_to_one_notice", "reminder_middle_done", "peer_list", "report_recommendation", "fill_range", "cycle_protected_person",
       "held_form",
       "fill_moment", "fill_base", "peer_choice_open", "cycle_admin",
       "cycle_hr_viewer", "report_recipient_named"}


def test_a_new_table_of_a_cycle_joins_this_test(env):  # noqa: F811
    """`delete_finished_cycle` finds a table by its `cycle_id`; one that names a cycle by another column would be left."""
    refs = {(r["t"], r["col"]) for r in env.db.execute(
        "SELECT k.conrelid::regclass::text AS t, a.attname AS col FROM pg_constraint k JOIN pg_attribute a "
        "ON a.attrelid = k.conrelid AND a.attnum = k.conkey[1] WHERE k.contype = 'f' AND k.confrelid = 'cycle'::regclass")}
    assert {col for _, col in refs} == {"cycle_id"} and NEW <= set(tables(env))


def test_the_audit_rows_that_stay_name_nobody(env):  # noqa: F811
    cid, long = archived(env), "a" * 190 + "@x.test"
    lines = (("late_add", "додано після запуску: eve@x.test → ann@x.test (peer)"),
             ("late_add", "додано після запуску нову людину: ann@x.test (self, manager)"),
             ("participants", ("peer list approved (hr): " + long)[:200]), ("participants", "group added 7: 2 added"),
             ("support_lookup", "пошук за адресою: Ann Smith"), ("mark_done", "told <ann@x.test>, bob@x.test"))
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        for action, detail in lines:
            env.db.execute("INSERT INTO cycle_audit (cycle_id, action, actor, detail) VALUES (%s, %s, 'adm@x.test', %s)",
                           (cid, action, detail))
    with env.web() as conn:
        assert repo_manage.delete_finished(conn, cid, "adm@x.test", name_of(env, cid)) == "ok"
    kept = [r["detail"] for r in env.db.execute("SELECT detail FROM cycle_change WHERE cycle_id = %s AND action = 'cycle_history' "
                                                "ORDER BY id DESC LIMIT 6", (cid,))][::-1]
    assert kept == ["late_add: додано після запуску", "late_add: додано після запуску нову людину",
                    "participants: peer list approved (hr)", "participants: group added 7: 2 added", "support_lookup: ",
                    "mark_done: told <[address]>, [address]"]


def test_no_table_can_be_forgotten(env):  # noqa: F811
    """A table that hangs off a cycle's rows without a `cycle_id` of its own would stop every delete: name it in 0142."""
    children = {r["child"] for r in env.db.execute(
        "SELECT k.conrelid::regclass::text AS child FROM pg_constraint k WHERE k.contype = 'f' AND k.confdeltype <> 'c' "
        "AND k.confrelid::regclass::text = ANY (%s)", (tables(env),))}
    assert children - set(tables(env)) == {"unlock_share"}


@pytest.mark.parametrize("stage", ["draft", "launched", "closed", "published", "released", "abandoned"])
def test_anything_but_an_archived_cycle_is_refused_by_the_server_and_the_database(env, stage):  # noqa: F811
    cid = env.cycle("closed" if stage == "abandoned" else stage)
    if stage == "abandoned":
        with env.db.transaction():
            env.db.execute("SET LOCAL session_replication_role = replica")
            env.db.execute("UPDATE cycle SET status = 'abandoned' WHERE id = %s", (cid,))
    before, name = rows(env, cid), name_of(env, cid)
    code = "not_archived" if stage in ("released", "abandoned") else "not_finished"
    with env.web() as conn:
        assert repo_manage.delete_finished(conn, cid, "adm@x.test", name) == code
    adm = browsers(app_of(env), "adm")["adm"]
    page = adm.get(f"/app/admin/manage/{cid}")
    assert page.status_code == 200 and "delete-finished" not in page.text
    assert post(adm, f"/app/admin/manage/{cid}/delete-finished", confirm_name=name).status_code == 409
    assert rows(env, cid) == before and name_of(env, cid) == name
    if stage != "draft":  # whoever asks, the owner of the tables too
        with pytest.raises(psycopg.errors.RaiseException, match="only an archived cycle"):
            env.db.execute("DELETE FROM cycle WHERE id = %s", (cid,))


def test_the_page_lists_what_goes_and_wants_the_exact_name(env):  # noqa: F811
    cid = archived(env)
    name = name_of(env, cid)
    people = browsers(app_of(env), "adm", "hr", "ann")
    page = people["adm"].get(f"/app/admin/manage/{cid}").text
    assert "Незворотно" in page and "журнал дій" in page and f"/app/admin/manage/{cid}/delete-finished" in page
    assert f"/app/admin/manage/{cid}#erase" in people["adm"].get("/app/admin/cycles?view=archive").text
    url = f"/app/admin/manage/{cid}/delete-finished"
    for who in ("hr", "ann"):
        assert post(people[who], url, confirm_name=name).status_code == 403
    assert people["adm"].post(url, data={"confirm_name": name}).status_code == 403  # no form token
    for wrong in ("", name.lower(), name + "x"):
        assert post(people["adm"], url, confirm_name=wrong).status_code == 400
    assert name_of(env, cid) == name
    done = post(people["adm"], url, confirm_name=name)
    assert done.status_code == 303 and "Цикл видалено назавжди" in people["adm"].get(done.headers["location"]).text
    assert people["adm"].get(f"/app/admin/manage/{cid}").status_code == 404
    assert people["ann"].get(f"/app/reports/{cid}/{mail('ann')}").status_code == 403  # as for an unknown cycle


def test_a_test_deployment_does_not_delete_a_real_cycle(env):  # noqa: F811
    cid = archived(env)
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
    adm = browsers(app_of(env), "adm")["adm"]
    page = adm.get(f"/app/admin/manage/{cid}").text
    assert "delete-finished" not in page and f"/app/admin/manage/{cid}/report-access" in page  # closing is for real ones too
    assert post(adm, f"/app/admin/manage/{cid}/delete-finished", confirm_name=name_of(env, cid)).status_code == 409


@pytest.mark.parametrize("mode", [True, False])
def test_a_real_cycle_is_never_deleted(env, mode):  # noqa: F811
    cid = archived(env)
    with env.db.transaction():
        env.db.execute("SET LOCAL session_replication_role = replica")
        env.db.execute("UPDATE cycle SET real_run = true WHERE id = %s", (cid,))
    before, name = rows(env, cid), name_of(env, cid)
    with env.web() as conn:
        assert repo_manage.delete_finished(conn, cid, "adm@x.test", name) == "real"
    with pytest.raises(psycopg.errors.RaiseException, match="only an archived cycle"):
        with env.db.transaction():  # even with the ticket of the function
            env.db.execute("INSERT INTO cycle_delete_ticket VALUES (pg_current_xact_id(), %s)", (cid,))
            env.db.execute("DELETE FROM cycle WHERE id = %s", (cid,))
    assert rows(env, cid) == before


@both_rules
def test_nobody_goes_around_the_function(env):  # noqa: F811
    cid = archived(env)
    fill(env, cid)
    with env.web() as conn:
        for sql in ("DELETE FROM cycle WHERE id = %s", "INSERT INTO cycle_delete_ticket VALUES (pg_current_xact_id(), %s)",
                    "DELETE FROM cycle_key WHERE cycle_id = %s"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                conn.execute(sql, (cid,))
    for table in ("cycle_key", "cycle_role_key", "report_version"):  # the rules of the frozen rows hold for the owner
        with pytest.raises(psycopg.errors.RaiseException):
            env.db.execute(f"DELETE FROM {table} WHERE cycle_id = %s", (cid,))
    with env.web() as conn:
        conn.execute("RESET ROLE")
        conn.execute(f"SET ROLE {retention_purge.ROLE}")  # the purge job still removes old report versions
        assert conn.execute("DELETE FROM report_version WHERE cycle_id = %s", (cid,)).rowcount == 4


def test_two_deletes_at_once_delete_once(env):  # noqa: F811
    cid = archived(env)
    name, codes = name_of(env, cid), []

    def go():
        with env.web() as conn:
            codes.append(repo_manage.delete_finished(conn, cid, "adm@x.test", name))

    threads = [threading.Thread(target=go) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert sorted(codes) == ["not_found", "ok"]
