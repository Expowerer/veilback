"""«Назви компетенцій» (0170): HR keeps old name -> new name. The database tests need VEILBACK_TEST_PG_ADMIN_URL."""
import re
import threading

import psycopg
import pytest

from veilback.web import repo_competency_map as rmap
from veilback.web.screens.shell import nav_groups
from test_surveys_form_templates import client
from test_surveys_web_shell import FakeRepo
from test_surveys_testkeys import ADMIN_URL, conns, db, dbname  # noqa: F401  (fixtures)

URL = "/app/admin/competencies"


@pytest.fixture
def links_db(conns):  # noqa: F811
    """The module shares one database: every test starts without links and cycles' questions."""
    conns[0].execute("DELETE FROM competency_rename")
    conns[0].execute("DELETE FROM cycle_question")
    return conns


def cycle(admin, name, *competencies):
    cid = admin.execute("INSERT INTO cycle (name) VALUES (%s) RETURNING id", (name,)).fetchone()[0]
    for i, c in enumerate(competencies, 1):
        admin.execute("INSERT INTO cycle_question (cycle_id, position, question_id, text, competency) "
                      "VALUES (%s, %s, %s, 'Q?', %s)", (cid, i, f"q{i}", c))
    return cid


def test_only_hr_has_the_menu_item():
    def has(scopes):
        return URL in [i["href"] for g in nav_groups(scopes, "/app/") for i in g["items"]]

    assert has({"surveys_hr"}) and not has({"surveys_admin", "surveys_exec", "surveys_key_holder"}) and not has(set())


@db
def test_hr_adds_removes_and_puts_back_a_link(links_db):
    admin, web, _ = links_db
    since = admin.execute("SELECT clock_timestamp()").fetchone()[0]
    cycle(admin, "TEST old", "Організація", "Команда")
    draft = cycle(admin, "TEST new", "Планування", "Команда", "Результат")
    c = client(web, {"surveys_hr"})
    page = c.get(URL)
    assert page.status_code == 200 and "Відповідників ще немає" in page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)

    def add(old, new):
        return c.post(URL, data={"csrf": csrf, "old": old, "new": new})

    assert add("організація", "планування").status_code == 303
    assert rmap.links(web) == {"організація": "планування"}
    for old, new, text in (("організація", "команда", "вже має відповідник"), ("планування", "організація", "коло"),
                           ("команда", "команда", "однакові"), ("команда", "вигадана", "Оберіть обидві"),
                           ("", "", "Оберіть обидві")):
        refused = add(old, new)
        assert refused.status_code == 400 and text in refused.text, (old, new)
    assert c.post(URL, data={"old": "команда", "new": "результат"}).status_code == 403  # no token
    assert add("планування", "результат").status_code == 303
    text = c.get(URL).text
    assert "далі веде до: Результат" in text and "не порівнюється" in text  # both names are in the draft's form

    admin.execute("DELETE FROM cycle_question WHERE cycle_id = %s AND competency = 'Результат'", (draft,))
    assert "нікуди не веде" in c.get(URL).text

    link = next(r for r in rmap.in_force(web) if r["old_key"] == "планування")["id"]
    assert c.post(f"{URL}/{link}/remove", data={"csrf": csrf}).status_code == 303
    assert c.post(f"{URL}/{link}/remove", data={"csrf": csrf}).status_code == 400  # a second click changes nothing
    assert "Скасовані" in c.get(URL).text and rmap.links(web) == {"організація": "планування"}
    back = c.post(f"{URL}/{link}/restore", data={"csrf": csrf})
    assert back.status_code == 400 and "Оберіть обидві" in back.text  # the name is in no form any more

    first = rmap.in_force(web)[0]["id"]
    assert c.post(f"{URL}/{first}/restore", data={"csrf": csrf}).status_code == 400  # in force: nothing to put back
    assert c.post(f"{URL}/{first}/remove", data={"csrf": csrf}).status_code == 303
    assert c.post(f"{URL}/{first}/restore", data={"csrf": csrf}).status_code == 303
    assert rmap.links(web) == {"організація": "планування"}
    assert c.post(f"{URL}/{first}/restore", data={"csrf": csrf}).status_code == 400  # already back

    log = admin.execute("SELECT actor, detail FROM cycle_audit WHERE action = 'competency_rename' "
                        "AND at >= %s ORDER BY at", (since,)).fetchall()
    assert [(a, " ".join(d.split()[:2])) for a, d in log] == [("ann@x.test", f"link {w}") for w in (
        "added", "added", "removed", "removed", "restored")]


@db
@pytest.mark.parametrize("scopes", [{"surveys_admin"}, {"surveys_exec"}, {"surveys_key_holder"}, set()])
def test_nobody_but_hr_opens_or_changes_it_by_direct_link(links_db, scopes, monkeypatch):
    admin, web, _ = links_db
    cycle(admin, "TEST", "A", "B")
    assert rmap.add(web, "A", "B", "hr@x.test") is None
    link = rmap.in_force(web)[0]["id"]
    c = client(web, {"surveys_hr"})
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(URL).text).group(1)
    monkeypatch.setattr(FakeRepo, "get_scopes", lambda self, conn, email: scopes)  # a valid token, the right is gone
    assert c.get(URL).status_code == 403
    for url in (URL, f"{URL}/{link}/remove", f"{URL}/{link}/restore"):
        refused = c.post(url, data={"csrf": csrf, "old": "b", "new": "a"})
        assert refused.status_code == 403 and "CSRF" not in refused.text
    assert rmap.links(web) == {"a": "b"}


@db
def test_the_database_refuses_circles_edits_and_deletes(links_db):
    admin, web, _ = links_db

    def put(old, new):
        web.execute("INSERT INTO competency_rename (old_name, old_key, new_name, new_key, created_by) "
                    "VALUES (%s, %s, %s, %s, 'hr')", (old, old, new, new))

    put("a", "b")
    put("b", "c")
    for old, new in (("c", "a"), ("c", "b"), ("d", "d")):
        with pytest.raises(psycopg.errors.CheckViolation):
            put(old, new)
    with pytest.raises(psycopg.errors.UniqueViolation):
        put("a", "c")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("DELETE FROM competency_rename")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        web.execute("UPDATE competency_rename SET new_key = 'x'")
    with pytest.raises(psycopg.errors.CheckViolation):
        admin.execute("UPDATE competency_rename SET new_key = 'x'")
    web.execute("UPDATE competency_rename SET removed_by = 'hr', removed_at = now() WHERE old_key = 'b'")
    with pytest.raises(psycopg.errors.CheckViolation):
        web.execute("UPDATE competency_rename SET removed_by = NULL, removed_at = NULL WHERE old_key = 'b'")
    put("c", "a")  # b -> c is withdrawn, so this is no circle any more


@db
def test_two_people_at_once_cannot_make_a_circle(links_db, dbname):  # noqa: F811
    _, web, _ = links_db
    sql = ("INSERT INTO competency_rename (old_name, old_key, new_name, new_key, created_by) "
           "VALUES (%s, %s, %s, %s, 'hr')")
    refused = []

    def second():
        with psycopg.connect(psycopg.conninfo.make_conninfo(ADMIN_URL, dbname=dbname), autocommit=True) as other:
            try:
                other.execute(sql, ("b", "b", "a", "a"))
            except psycopg.errors.CheckViolation:
                refused.append(True)

    with web.transaction():
        web.execute(sql, ("a", "a", "b", "b"))
        t = threading.Thread(target=second)
        t.start()
        t.join(1)
        assert t.is_alive()  # it waits for the first writer
    t.join(20)
    assert refused == [True] and rmap.links(web) == {"a": "b"}


@db
def test_the_audit_lists_keep_what_other_migrations_added(links_db):
    admin, _, _ = links_db
    cid = cycle(admin, "TEST")
    for action in ("view_as_start", "person_group", "competency_rename"):
        admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (NULL, %s, 'x')", (action,))
    admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (%s, 'participants', 'x')", (cid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        admin.execute("INSERT INTO cycle_audit (cycle_id, action, actor) VALUES (NULL, 'participants', 'x')")
