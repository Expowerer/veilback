"""Pulse is administered by its own right, apart from the 360 administrator right (migration 0285): the upgrade of a
filled database, the pages of each right, and the key holder rule. Real Postgres, the web as `surveys_web`."""
import uuid

import psycopg
import pytest
from psycopg.rows import dict_row

from test_surveys_access import draft
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env, mail  # noqa: F401 (env is a fixture)
from veilback.jobs import apply_migrations
from veilback.web import cycle_access, holders, repo_web
from veilback.web.screens.shell import nav_groups

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")
ADM, HR, PAT = mail("adm"), mail("hr"), mail("eve")  # adm holds surveys_admin, hr surveys_hr; eve gets the pulse right


def grant(env, who, scope):  # noqa: F811
    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)", (mail(who), scope, "k-" + who))


def scopes(env, email):  # noqa: F811
    with env.web() as conn:
        return repo_web.get_scopes(conn, email)


def administers(env, email, cid):  # noqa: F811
    with env.web() as conn:
        return cycle_access.administers(conn, email, cid)


def new_wave(c, series="Monthly"):
    sid = post(c, "/app/pulse/series", name=series, template="monthly").headers["location"].rsplit("/", 1)[1]
    made = post(c, f"/app/pulse/series/{sid}/waves", name="TEST wave " + series, closes_on="2099-01-05")
    assert made.status_code == 303, made.text
    return sid, made.headers["location"].rsplit("/", 1)[1]


def links(env, email):  # noqa: F811
    return {i["href"] for g in nav_groups(scopes(env, email), "/app/") for i in g["items"]}


def test_administrators_of_an_earlier_database_keep_both_rights(tmp_path, monkeypatch):
    old = tmp_path / "migrations"
    old.mkdir()
    for f in apply_migrations.MIGRATIONS.iterdir():
        if f.name.endswith(".sql") and f.name < "0280":
            (old / f.name).write_bytes(f.read_bytes())
    name = "vb_up_" + uuid.uuid4().hex[:8]
    dsn = psycopg.conninfo.make_conninfo(PG, dbname=name)
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        real = apply_migrations.MIGRATIONS
        monkeypatch.setattr(apply_migrations, "MIGRATIONS", old)
        assert apply_migrations.main() == 0
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:  # the filled database of the earlier release
            for who in ("old", "new", "hr"):
                db.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES (%s, %s, %s)",
                           (mail(who), who, "k-" + who))
            grants = "INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, %s, %s)"
            db.execute(grants, (mail("old"), "surveys_admin", "k-old"))
            db.execute(grants, (mail("hr"), "surveys_hr", "k-hr"))
            db.execute("INSERT INTO pulse_series (name, template_code, created_by) VALUES ('S', 'monthly', 'k-old')")
            wave = db.execute("INSERT INTO cycle (name, kind, created_by) VALUES ('TEST w', 'pulse', 'k-old') RETURNING id").fetchone()["id"]
            full = db.execute("INSERT INTO cycle (name, created_by) VALUES ('TEST c', 'k-old') RETURNING id").fetchone()["id"]
            monkeypatch.setattr(apply_migrations, "MIGRATIONS", real)
            assert apply_migrations.main() == 0

            def right(who, cid):
                return db.execute("SELECT administers(%s, %s) AS ok", (mail(who), cid)).fetchone()["ok"]

            db.execute("SET ROLE surveys_web")
            assert repo_web.get_scopes(db, mail("old")) == {"surveys_admin", "surveys_pulse"}
            assert repo_web.get_scopes(db, mail("hr")) == {"surveys_hr"}
            assert right("old", wave) and right("old", full)
            db.execute("RESET ROLE")
            db.execute("DELETE FROM directory_grant")  # the next grants sync: a replace-all, with a new administrator
            for who in ("old", "new"):
                db.execute(grants, (mail(who), "surveys_admin", "k-" + who))
            assert repo_web.get_scopes(db, mail("old")) == {"surveys_admin", "surveys_pulse"}
            assert repo_web.get_scopes(db, mail("new")) == {"surveys_admin"}  # granted after the upgrade: 360 only
            db.execute("DELETE FROM directory_grant WHERE email = %s", (mail("old"),))
            assert repo_web.get_scopes(db, mail("old")) == set()  # the carried right goes with the administrator right
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def test_each_right_opens_its_own_pages_and_menu_only(env):  # noqa: F811
    grant(env, "eve", "surveys_pulse")
    full = draft(env)
    app = app_of(env)
    c = browsers(app, "adm", "eve")
    adm, pat = c["adm"], c["eve"]

    sid, wave = new_wave(pat)
    for path in (f"/app/pulse/series/{sid}", f"/app/pulse/waves/{wave}", f"/app/admin/manage/{wave}", f"/app/admin/manage/series/{sid}",
                 f"/app/admin/cycles/{wave}/administrators", "/app/unlock"):
        assert pat.get(path).status_code == 200, path
    assert administers(env, PAT, wave) and not administers(env, PAT, full)

    for path in ("/app/pulse/new", "/app/pulse/results", f"/app/pulse/series/{sid}", f"/app/pulse/waves/{wave}",
                 f"/app/admin/manage/{wave}", f"/app/admin/manage/series/{sid}", f"/app/admin/cycles/{wave}/administrators"):
        assert adm.get(path).status_code in (403, 404), path
    assert post(adm, "/app/pulse/series", name="X", template="monthly").status_code == 403
    assert post(adm, f"/app/pulse/waves/{wave}/launch").status_code in (403, 404)
    assert post(adm, f"/app/admin/manage/{wave}/delete", confirm_name="TEST wave Monthly").status_code == 404
    assert post(adm, f"/app/admin/manage/series/{sid}/delete", confirm_name="Monthly").status_code == 404
    empty = post(pat, "/app/pulse/series", name="Empty", template="monthly").headers["location"].rsplit("/", 1)[1]
    assert post(adm, f"/app/admin/manage/series/{empty}/delete", confirm_name="Empty").status_code == 403  # no wave to ask about
    assert not administers(env, ADM, wave) and administers(env, ADM, full)

    for path in ("/app/admin/cycles", f"/app/admin/cycles/{full}", "/app/admin/progress", "/app/system", "/app/admin/groups"):
        assert pat.get(path).status_code in (403, 404), path
    assert post(pat, "/app/admin/cycles", name="TEST mine").status_code == 403
    for path in (f"/app/admin/manage/{full}", f"/app/admin/cycles/{full}/administrators"):
        assert pat.get(path).status_code == 404, path
    assert post(pat, f"/app/admin/manage/{full}/delete", confirm_name="x").status_code == 404

    pulse_admin_links = {"/app/pulse/new", "/app/pulse/results"}
    assert pulse_admin_links <= links(env, PAT) and "/app/admin/cycles" not in links(env, PAT)
    assert "/app/admin/cycles" in links(env, ADM) and not pulse_admin_links & links(env, ADM)
    assert post(pat, f"/app/admin/manage/{wave}/delete", confirm_name="TEST wave Monthly").status_code == 303


def test_hr_still_reads_pulse_results_and_cannot_manage(env):  # noqa: F811
    grant(env, "eve", "surveys_pulse")
    app = app_of(env)
    c = browsers(app, "eve", "hr")
    sid, wave = new_wave(c["eve"])
    assert c["hr"].get("/app/pulse/results").status_code == 200
    assert c["hr"].get(f"/app/pulse/series/{sid}").status_code == 200
    assert c["hr"].get(f"/app/pulse/waves/{wave}").status_code == 404  # a draft is its administrators' alone
    assert c["hr"].get("/app/pulse/new").status_code == 403
    assert post(c["hr"], "/app/pulse/series", name="X", template="monthly").status_code == 403


def test_a_pulse_administrator_holds_no_key(env):  # noqa: F811
    grant(env, "eve", "surveys_pulse")
    with env.web() as conn:
        assert {PAT, ADM} <= holders.admin_emails(conn)
    full = draft(env)
    with pytest.raises(psycopg.errors.CheckViolation, match="U3"):
        env.db.execute("INSERT INTO cycle_holder (cycle_id, idx, email, person_key, public_key, fingerprint) "
                       "VALUES (%s, 1, %s, 'k-eve', %s, %s)", (full, PAT, b"0" * 32, "f" * 64))
    grant(env, "eve", "surveys_key_holder")
    assert browsers(app_of(env), "eve")["eve"].get("/app/holder/key").status_code == 403
