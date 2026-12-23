"""0.1.15 setup rows over a real Postgres as surveys_web (VEILBACK_TEST_PG_ADMIN_URL): cycle intro text (0089)."""
import psycopg
import pytest

from veilback.web import repo_copy, repo_cycles
from veilback.web.screens import cycle_setup
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

QUESTIONS = [("A?", False)]


def draft(admin, name="TEST a"):
    return admin.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]


def intro_of(web, cid):
    return repo_cycles.get_cycle(web, cid)["intro"]


def test_intro_is_saved_kept_copied_and_locked_after_launch(conns):
    admin, web, _ = conns
    cid = draft(admin)
    text = "Мета.\n\nІнструкція."
    assert repo_cycles.save_draft(web, cid, "TEST a", "summary", False, None, QUESTIONS, intro=text)
    assert intro_of(web, cid) == text
    assert repo_cycles.save_draft(web, cid, "TEST a", "summary", False, None, QUESTIONS)  # no box sent: kept
    assert intro_of(web, cid) == text
    copy = repo_copy.copy_cycle(web, cid, "TEST b", "none", "hr@x.test", 6, False)
    assert intro_of(web, copy["id"]) == text
    with admin.transaction():  # past the launch guards: only the status matters here
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    with pytest.raises(psycopg.errors.RaiseException, match="intro"):
        web.execute("UPDATE cycle SET intro = 'later' WHERE id = %s", (cid,))


def test_intro_form_field_is_normalised_and_capped():
    class Form(dict):
        def getlist(self, key):
            return []

    assert cycle_setup.parse_form(Form(intro=" a\r\n\r\nb "))["intro"] == "a\n\nb"
    assert cycle_setup.parse_form(Form())["intro"] is None
    values = cycle_setup.parse_form(Form(name="x", intro="y" * 4001))
    assert any("4000" in message for _, _, message in cycle_setup.problems(values))
