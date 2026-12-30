"""0.1.23, the HR pages: how forms are sent is the system administrator's setting (0305), not HR's; several protected
people are added at once. Needs VEILBACK_TEST_PG_DSN (skipped without it)."""
import pytest

from test_surveys_access import draft
from test_surveys_archive import app_of, browsers, post
from test_surveys_assistant import PG, env, mail  # noqa: F401  (env is a fixture)

from veilback.web import repo_copy, repo_cycles

pytestmark = pytest.mark.skipif(not PG, reason="VEILBACK_TEST_PG_DSN not set")


def together(env, cid):  # noqa: F811
    return env.db.execute("SELECT forms_together AS t FROM cycle WHERE id = %s", (cid,)).fetchone()["t"]


def test_only_the_system_administrator_sees_and_changes_how_forms_are_sent(env):  # noqa: F811
    before = draft(env)
    adm = browsers(app_of(env), "adm")["adm"]  # runs cycles: `surveys_admin` alone
    assert 'id="send-mode"' not in adm.get("/app/system").text
    assert post(adm, "/app/system/send-mode", mode="launch").status_code == 403
    # HR's settings page neither offers the choice nor takes it from a posted form
    assert "forms_together" not in adm.get(f"/app/admin/cycles/{before}").text
    post(adm, f"/app/admin/cycles/{before}", action="save", name="TEST x", together_form="1")
    assert together(env, before) is True

    env.db.execute("INSERT INTO directory_grant (email, scope, person_key) VALUES (%s, 'surveys_scores', 'k-adm')",
                   (mail("adm"),))
    assert 'id="send-mode"' in adm.get("/app/system").text
    assert post(adm, "/app/system/send-mode", mode="other").status_code == 400
    r = post(adm, "/app/system/send-mode", mode="launch")
    assert r.status_code == 303 and "saved=1" in r.headers["location"]
    assert "saved=0" in post(adm, "/app/system/send-mode", mode="launch").headers["location"]
    log = env.db.execute("SELECT forms_together, changed_by FROM send_mode_log").fetchall()
    assert [(r["forms_together"], r["changed_by"]) for r in log] == [(False, mail("adm"))]

    with env.web() as conn:
        after = repo_cycles.create_draft(conn, "TEST new", mail("adm"))
        copied = repo_copy.copy_cycle(conn, before, "TEST copy", "none", mail("adm"), 50, False)["id"]
    assert [together(env, c) for c in (before, after, copied)] == [True, False, False]
    page = adm.get(f"/app/admin/cycles/{after}/launch").text
    assert "Самооцінку, форми керівника й підлеглих надсилаємо із запуском" in page


def test_several_people_are_protected_in_one_save_and_one_is_taken_back_by_its_cross(env):  # noqa: F811
    cid = draft(env)
    adm = browsers(app_of(env), "adm")["adm"]
    path = f"/app/admin/cycles/{cid}/access"
    free = [r["person_key"] for r in env.db.execute(
        "SELECT person_key FROM directory WHERE person_key IN ('k-eve', 'k-exec') ORDER BY person_key").fetchall()]
    assert len(free) == 2
    assert post(adm, path, action="save_protected", person=free).headers["location"].endswith("m=ok")

    def added():
        rows = env.db.execute("SELECT person_key FROM cycle_protected_person WHERE cycle_id = %s", (cid,)).fetchall()
        return sorted(r["person_key"] for r in rows)

    assert added() == free
    page = adm.get(path).text
    assert f'name="action" value="drop:{free[0]}"' in page
    assert post(adm, path, action=f"drop:{free[0]}").headers["location"].endswith("m=ok")
    assert added() == free[1:]
