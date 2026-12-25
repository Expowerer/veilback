"""0.1.15 setup rows over a real Postgres as surveys_web (VEILBACK_TEST_PG_ADMIN_URL): cycle intro text (0089), form preview."""
import contextlib
import re

import psycopg
import pytest
from older_cycle import older_rules
from fastapi.testclient import TestClient

import an_admin
from veilback.web import holders, repo_copy, repo_cycles, repo_heatmap, repo_progress, repo_report, repo_team
from veilback.web.screens import cycle_setup
from veilback.web.web import create_app
from sealed import sealed
from test_surveys_cycle_setup import SETTINGS, FakeRepo
from test_surveys_web_shell import STATE, FakeMsal
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

QUESTIONS = [("A?", False)]


def draft(admin, name="TEST a"):
    return admin.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]


@pytest.fixture
def client_on_db(conns):
    """Signed-in client over the real repo_cycles as surveys_web; grants from a fake."""
    web = conns[1]

    def make(email, scopes):
        repo = FakeRepo()
        repo.scopes = {email: scopes}
        if "surveys_admin" in scopes:
            an_admin.make(conns[0], email)
        msal = FakeMsal()
        msal.email = email
        client = TestClient(create_app(SETTINGS, connect=lambda: contextlib.nullcontext(web), repo=repo, msal_app=msal),
                            base_url="https://surveys.test", follow_redirects=False)
        client.get("/app/login")
        client.get("/app/auth/callback", params={"state": STATE, "code": "c"})
        return client

    return make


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


def test_preview_shows_the_roles_own_questions_and_nothing_to_send(conns, client_on_db):
    admin, web, _ = conns
    cid = draft(admin, "TEST p")
    assert repo_cycles.save_draft(web, cid, "TEST p", "summary", False, None, [("Для всіх?", True), ("Лише колегам?", False)],
                                  free_text=True, question_roles=[["self", "peer"], ["peer"]], intro="Вітаємо.\n\nДругий абзац.",
                                  ai_paraphrase=True)
    admin.execute("UPDATE cycle_question SET competency = 'Тема' WHERE cycle_id = %s", (cid,))
    client = client_on_db("ann@x.test", {"surveys_admin"})
    page = client.get(f"/app/admin/cycles/{cid}/preview?role=peer").text
    assert "Вітаємо.\n\nДругий абзац." in page and "Лише колегам?" in page and "<textarea" in page
    assert "<form method" not in page.split('id="af"')[1] and "answer_form.js" not in page
    assert "Лише колегам?" not in client.get(f"/app/admin/cycles/{cid}/preview?role=self").text
    assert client_on_db("bob@x.test", {"surveys_hr"}).get(f"/app/admin/cycles/{cid}/preview").status_code == 403


def test_employee_list_for_admin_and_hr_only(conns, client_on_db):
    admin = conns[0]
    admin.execute("DELETE FROM directory")
    admin.execute("INSERT INTO directory (work_email, display_name, department, manager_email) VALUES "
                  "('boss@x.test', 'Boss B', 'Ops', NULL), ('ann@x.test', 'Ann A', 'Dev', 'boss@x.test')")
    admin.execute("INSERT INTO directory_mismatch (work_email, display_name, reason) "
                  "VALUES ('dup@x.test', 'Dup D', 'ambiguous_address')")
    admin.execute("INSERT INTO sync_status (sync_type, last_success_at) VALUES ('directory', '2026-12-23 08:00+00') "
                  "ON CONFLICT (sync_type) DO UPDATE SET last_success_at = excluded.last_success_at")
    for scope in ("surveys_admin", "surveys_hr"):
        page = client_on_db("h@x.test", {scope}).get("/app/admin/employees").text
        for piece in ("ann@x.test", "Boss B", "Dev", "dup@x.test", "23.12.2026 10:00"):
            assert piece in page
    assert client_on_db("ann@x.test", set()).get("/app/admin/employees").status_code == 403


def test_after_a_person_leaves_the_manager_loses_their_report_and_progress_marks_them(conns):
    admin, web, _ = conns
    admin.execute("DELETE FROM directory")
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES "
                  "('m@x.test', 'M', 'k-m'), ('l@x.test', 'L', 'k-l')")
    cid = draft(admin, "TEST left")
    admin.execute("INSERT INTO participant VALUES (%s, 'l@x.test', 'l@x.test', 'self', true), "
                  "(%s, 'm@x.test', 'm@x.test', 'self', true)", (cid, cid))
    with admin.transaction():  # a published report, without the launch and release steps
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at, reviewee_person, access_manager, "
                      "access_manager_person) VALUES (%s, 'l@x.test', %s, now(), 'k-l', 'm@x.test', 'k-m')", (cid, sealed(admin, cid, "l@x.test", {})))

    def manager_sees():
        one = repo_report.is_manager_of(web, "m@x.test", cid, "l@x.test")
        listed = any(r["cycle_id"] == cid for r in repo_report.list_visible(web, "m@x.test", False))
        return one, listed

    assert manager_sees() == (True, True)
    assert [r["left_company"] for r in repo_progress.reviewer_rows(web, cid)] == [False, False]
    admin.execute("DELETE FROM directory WHERE person_key = 'k-l'")
    assert manager_sees() == (False, False)
    assert any(r["cycle_id"] == cid for r in repo_report.list_visible(web, "hr@x.test", True))
    assert {r["email"]: r["left_company"] for r in repo_progress.reviewer_rows(web, cid)} == {
        "l@x.test": True, "m@x.test": False}


def test_launch_readiness_names_people_without_a_manager_and_below_five_reviewers(conns):
    admin, web, _ = conns
    admin.execute("DELETE FROM directory")
    cid = draft(admin, "TEST ready")
    rows = [("a@x.test", "a@x.test", "self"), ("a@x.test", "m@x.test", "manager")]
    rows += [("a@x.test", f"p{i}@x.test", "peer") for i in range(3)]  # four besides self
    rows += [("b@x.test", "b@x.test", "self")]
    rows += [("b@x.test", f"r{i}@x.test", "report") for i in range(5)]  # five, but no manager
    for reviewee, reviewer, role in rows:
        admin.execute("INSERT INTO participant VALUES (%s, %s, %s, %s, true)", (cid, reviewee, reviewer, role))
    ready = holders.readiness(web, cid)
    assert ready["few"] == [("a@x.test", 1)] and ready["no_manager"] == ["b@x.test"]
    admin.execute("INSERT INTO participant VALUES (%s, 'a@x.test', 'p9@x.test', 'peer', true)", (cid,))
    assert holders.readiness(web, cid)["few"] == []


def test_a_launched_admin_picks_cycle_says_who_chooses_instead_of_no_cycle(conns, client_on_db):
    admin = conns[0]
    admin.execute("DELETE FROM directory")
    admin.execute("INSERT INTO directory (work_email, display_name) VALUES ('e@x.test', 'E'), ('o@x.test', 'O')")
    cid = draft(admin, "TEST picks")
    admin.execute("UPDATE cycle SET reviewer_mode = 'admin' WHERE id = %s", (cid,))
    admin.execute("INSERT INTO participant VALUES (%s, 'e@x.test', 'e@x.test', 'self', true)", (cid,))
    text = "колег для оцінки призначає адміністратор"
    assert text not in client_on_db("e@x.test", set()).get("/app/nominate").text  # a draft is not named
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    try:
        page = client_on_db("e@x.test", set()).get("/app/nominate").text
        assert text in page and "TEST picks" in page
        assert "TEST picks" not in client_on_db("o@x.test", set()).get("/app/nominate").text
    finally:
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))


def test_archive_restore_and_type_filter(conns, client_on_db):
    admin, web, _ = conns
    ids = {}
    for name, kind in (("TEST annual-x", "annual"), ("TEST quarter-x", "quarterly")):
        ids[kind] = draft(admin, name)
        admin.execute("UPDATE cycle SET cycle_type = %s WHERE id = %s", (kind, ids[kind]))
    assert not repo_cycles.set_archived(web, ids["annual"], "a@x.test", True)  # a draft is not finished
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (ids["annual"],))
    client = client_on_db("ann@x.test", {"surveys_admin"})
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/admin/cycles").text).group(1)
    url = f"/app/admin/cycles/{ids['annual']}/archive"
    assert client.post(url, data={"csrf": token}).status_code == 303
    assert "TEST annual-x" not in client.get("/app/admin/cycles").text
    assert "TEST annual-x" in client.get("/app/admin/cycles?view=archive").text
    assert client.post(url, data={"csrf": token, "action": "restore"}).status_code == 303
    page = client.get("/app/admin/cycles?type=annual").text
    assert "TEST annual-x" in page and "TEST quarter-x" not in page
    assert [r[0] for r in admin.execute("SELECT action FROM cycle_change WHERE cycle_id = %s ORDER BY id",
                                        (ids["annual"],)).fetchall()] == ["archive", "restore"]
    assert client.post(f"/app/admin/cycles/{ids['quarterly']}/archive", data={"csrf": token}).status_code == 409


def released_report(admin, cid, reviewee, person, manager_person=None):
    """A published report, without the launch and release steps."""
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
        admin.execute("INSERT INTO report (cycle_id, reviewee, payload, released_at, reviewee_person, access_manager, "
                      "access_manager_person) VALUES (%s, %s, %s, now(), %s, 'm@x.test', %s)",
                      (cid, reviewee, sealed(admin, cid, reviewee, {}), person, manager_person))


def test_a_person_who_left_after_publication_reads_as_left_not_as_waiting(conns):
    admin, web, _ = conns
    admin.execute("DELETE FROM directory")
    admin.execute("INSERT INTO directory (work_email, display_name, person_key) VALUES ('l@x.test', 'L', 'k-gone')")
    cid = draft(admin, "TEST gone")
    released_report(admin, cid, "l@x.test", "k-gone")
    dict_rows = web

    def state():
        listed = [r for r in repo_report.list_visible(dict_rows, "hr@x.test", True) if r["cycle_id"] == cid]
        return (listed[0]["reviewee_left"], repo_report.get_report(dict_rows, cid, "l@x.test")["reviewee_left"],
                repo_heatmap.load_nine(dict_rows, cid)[0]["left_company"])

    assert state() == (False, False, False)
    admin.execute("DELETE FROM directory")
    assert state() == (True, True, True)


def test_the_team_page_never_gives_a_reused_address_the_previous_persons_report(conns):
    admin, web, _ = conns
    admin.execute("DELETE FROM directory")
    admin.execute("INSERT INTO directory (work_email, display_name, person_key, manager_email) VALUES "
                  "('m@x.test', 'M', 'k-boss', NULL), ('l@x.test', 'New L', 'k-new', 'm@x.test'), "
                  "('renamed@x.test', 'R', 'k-ren', 'm@x.test')")
    cid = draft(admin, "TEST reuse")
    released_report(admin, cid, "l@x.test", "k-old", "k-boss")
    released_report(admin, cid, "r@x.test", "k-ren", "k-boss")  # published under the address before a rename
    seen = {r["email"]: (r["cycle_id"], r["reviewee"]) for r in repo_team.direct_reports(web, "m@x.test")}
    assert seen == {"l@x.test": (None, None), "renamed@x.test": (cid, "r@x.test")}


def test_only_a_published_or_cancelled_cycle_is_archived_and_its_page_says_so(conns, client_on_db):
    admin, web, _ = conns
    cid = draft(admin, "TEST closed-x")
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (cid,))
    assert not repo_cycles.set_archived(web, cid, "a@x.test", True)
    client = client_on_db("ann@x.test", {"surveys_admin"})
    token = re.search(r'name="csrf" value="([^"]+)"', client.get("/app/admin/cycles").text).group(1)
    assert client.post(f"/app/admin/cycles/{cid}/archive", data={"csrf": token}).status_code == 409
    assert f"/app/admin/cycles/{cid}/archive" not in client.get("/app/admin/cycles").text
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'released' WHERE id = %s", (cid,))
    assert 'id="archived"' not in client.get(f"/app/admin/cycles/{cid}").text
    assert repo_cycles.set_archived(web, cid, "a@x.test", True)
    assert 'id="archived"' in client.get(f"/app/admin/cycles/{cid}").text


def test_the_preview_carries_the_real_forms_notes_and_button(conns, client_on_db):
    admin, web, _ = conns
    cid = draft(admin, "TEST notes")
    assert repo_cycles.save_draft(web, cid, "TEST notes", "summary", False, None, QUESTIONS)
    client = client_on_db("ann@x.test", {"surveys_admin"})
    for role, alone in (("self", True), ("manager", True), ("peer", False), ("report", False)):
        page = client.get(f"/app/admin/cycles/{cid}/preview?role={role}").text
        assert ('id="af-named"' in page) is alone, role
        assert (">Надіслати анонімно</button>" in page) is not alone, role
        assert (">Надіслати</button>" in page) is alone, role
        assert 'id="af-keep" type="checkbox" checked disabled' in page
