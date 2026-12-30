"""Migration 0079: a cycle that was past draft when it ran cannot pass its reports on. Needs a real Postgres."""
import shutil
import uuid

import pytest

from test_surveys_report_share import ANN, BOB, MGR, PG, Env, base, post
from veilback.jobs import apply_migrations
from veilback.web.screens import answer_form as af
from older_cycle import older_rules, one_step
from sealed import sealed

pytestmark = pytest.mark.skipif(not PG, reason="no test Postgres configured")


@pytest.fixture
def old_env(monkeypatch, tmp_path):
    """A database migrated to 0076; `upgrade()` then applies the rest."""
    import psycopg
    from psycopg.conninfo import make_conninfo
    from psycopg.rows import dict_row

    name = "vb_told_" + uuid.uuid4().hex[:8]
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        dsn = make_conninfo(PG, dbname=name)
        monkeypatch.setenv("SURVEYS_OWNER_DATABASE_URL", dsn)
        monkeypatch.setenv("SURVEYS_EXPECTED_DB", name)
        monkeypatch.delenv("SURVEYS_OWNER_ROLE", raising=False)
        monkeypatch.setattr("sys.argv", ["apply_migrations"])
        full = apply_migrations.MIGRATIONS
        for f in full.iterdir():
            if f.name.endswith(".sql") and f.name < "0077":
                shutil.copy(str(f), tmp_path / f.name)
        monkeypatch.setattr(apply_migrations, "MIGRATIONS", tmp_path)
        assert apply_migrations.main() == 0

        def upgrade():
            monkeypatch.setattr(apply_migrations, "MIGRATIONS", full)
            assert apply_migrations.main() == 0

        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
            yield Env(db, dsn), upgrade
    finally:
        with psycopg.connect(PG, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def test_only_a_draft_or_new_cycle_may_pass_its_report_on(old_env):
    import psycopg

    env, upgrade = old_env
    launched = env.report("full", released=False)  # past draft before the upgrade
    draft = env.db.execute("INSERT INTO cycle (name, report_access_level) VALUES ('TEST draft', 'share') "
                           "RETURNING id").fetchone()["id"]
    upgrade()
    flags = {r["id"]: r["share_announced"] for r in env.db.execute("SELECT id, share_announced FROM cycle").fetchall()}
    assert flags == {launched: False, draft: True}

    env.db.execute("INSERT INTO cycle_question (cycle_id, question_id, position, text) VALUES (%s, 'q1', 1, 'Q')", (draft,))
    with older_rules(env.db):  # sharing is what a cycle launched before 0190 has
        for status in ("launched", "closed"):
            env.db.execute("UPDATE cycle SET status = %s WHERE id = %s", (status, draft))
    one_step(env.db, draft)
    assert env.db.execute("SELECT count(*) AS n FROM report").fetchone()["n"] == 0  # 0095 drops the test reports
    for cid in (launched, draft):
        env.db.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                       (cid, ANN, sealed(env.db, cid, ANN, {})))
    env.db.execute("UPDATE report SET released_at = now()")

    for actor in (ANN, MGR):
        assert env.create(actor, launched, BOB) == "refused"
        client = env.client(actor)
        assert 'id="share"' not in client.get(base(launched)).text
        assert post(client, base(launched) + "/share", recipient=BOB).status_code == 403
    assert env.shares() == []
    ann = env.client(ANN)
    assert 'id="share"' in ann.get(base(draft)).text
    assert post(ann, base(draft) + "/share", recipient=BOB).status_code == 303
    assert env.open(BOB, env.shares()[0]["id"]) is True

    for cid, value in ((launched, True), (draft, False)):
        with pytest.raises(psycopg.errors.RaiseException, match="locked"):
            env.db.execute("UPDATE cycle SET share_announced = %s WHERE id = %s", (value, cid))


def test_the_respondent_text_follows_the_flag():
    for level in ("share", "full"):
        assert "можуть показати звіт іншій людині" in af.level_text(level, True, share_links=True)
        told_off = af.level_text(level, False, share_links=True)
        assert "можуть показати" not in told_off and "не можна" in told_off
    assert af.level_text("view", True, True) == af.level_text("view", False, True) == af.LEVEL_TEXTS["view"]


def test_with_report_links_off_no_respondent_text_promises_passing_on():
    for level in ("view", "share", "full"):
        assert "передаван" not in af.level_text(level, True).lower()
        assert "показати іншій" not in af.level_text(level, True)
