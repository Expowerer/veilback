"""Own groups of people (0103). The database test needs VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py)."""
import re

import an_admin
from veilback.core import people
from test_surveys_form_templates import client
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

DIRECTORY = [
    {"email": "boss@x.test", "name": "Боса", "manager": "boss@x.test", "key": "k1"},
    {"email": "lead@x.test", "name": "Лід", "manager": "boss@x.test", "key": "k2"},
    {"email": "dev@x.test", "name": "Дев", "manager": "lead@x.test", "key": "k3"},
]


def test_all_managers_and_the_count_against_a_group():
    assert [m["key"] for m in people.managers(DIRECTORY)] == ["k1", "k2"]
    members = [{"key": "k1", "name": "Боса"}, {"key": "k2", "name": "Лід"}, {"key": "k9", "name": "Пішла"}]
    assert people.group_count(DIRECTORY, members, {"boss@x.test"}) == {
        "emails": ["boss@x.test", "lead@x.test"], "m": 2, "n": 1, "missing": ["Лід"], "gone": ["Пішла"]}


@db
def test_a_group_is_copied_into_a_draft_by_person_and_audited_without_names(conns):  # noqa: F811
    admin, web, _ = conns
    for key, name, manager in (("k1", "Боса", None), ("k2", "Лід", "boss@x.test"), ("k3", "Дев", "lead@x.test")):
        email = {"k1": "boss@x.test", "k2": "lead@x.test", "k3": "dev@x.test"}[key]
        admin.execute("INSERT INTO directory (work_email, display_name, manager_email, person_key) "
                      "VALUES (%s, %s, %s, %s)", (email, name, manager, key))
    an_admin.make(admin)
    c = client(web, {"surveys_admin"})
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get("/app/admin/groups").text).group(1)

    made = c.post("/app/admin/groups", data={"csrf": csrf, "name": "Власники"})
    assert made.status_code == 303
    url = made.headers["location"]
    group = url.split("/")[-1]
    again = c.post("/app/admin/groups", data={"csrf": csrf, "name": "Власники"})
    assert again.status_code == 400 and "вже є" in again.text
    assert c.post(url, data={"csrf": csrf, "name": "Власники", "member": ["k1", "k3", "nobody"]}).status_code == 303
    assert admin.execute("SELECT count(*) FROM person_group_member").fetchone()[0] == 2

    # the address of one member changes and another member leaves: the person is followed, the leaver is named
    admin.execute("UPDATE directory SET work_email = 'boss.new@x.test' WHERE person_key = 'k1'")
    admin.execute("DELETE FROM directory WHERE person_key = 'k3'")
    cycle = str(admin.execute("INSERT INTO cycle (name) VALUES ('TEST groups') RETURNING id").fetchone()[0])
    step = f"/app/admin/cycles/{cycle}/people"
    add = {"csrf": csrf, "group": group, "types_form": "1", "types": ["self"], "confirm": "1"}
    first = c.post(step, data=add)
    assert first.status_code == 200
    assert "Додано людей: 1. Уже були в циклі: 0." in first.text and "не додано: Дев" in first.text
    assert "Обрано 1 з 1 у цій групі." in first.text
    assert "Додано людей: 0. Уже були в циклі: 1." in c.post(step, data=add).text

    # «all managers» is offered without being stored (now only Боса has a direct report)
    admin.execute("UPDATE directory SET manager_email = 'boss.new@x.test' WHERE person_key = 'k2'")
    assert "Додано людей: 0. Уже були в циклі: 1." in c.post(step, data={**add, "group": "managers"}).text

    # a later change or removal of the group does not change the cycle
    assert c.post(url, data={"csrf": csrf, "name": "Інші", "member": ["k2"]}).status_code == 303
    assert "Так, видалити" in c.post(f"{url}/delete", data={"csrf": csrf}).text
    assert c.post(f"{url}/delete", data={"csrf": csrf, "confirm": "1"}).status_code == 303
    assert admin.execute("SELECT reviewee FROM participant WHERE cycle_id = %s", (cycle,)).fetchall() == [
        ("boss.new@x.test",)]
    assert c.post(step, data=add).text.count("Такої групи вже немає.") == 1

    details = [r[0] for r in admin.execute("SELECT detail FROM cycle_audit ORDER BY at").fetchall()]
    assert sum(d.startswith("group ") for d in details) == 7  # created, changed x2, deleted, used x3
    assert not any(w in d for d in details for w in ("Боса", "Дев", "@", "Власники"))

    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cycle,))
    assert c.post(step, data={**add, "group": "managers"}).status_code == 409
    assert client(web, {"surveys_exec"}).get("/app/admin/groups").status_code == 403
    assert client(web, {"surveys_hr"}).get("/app/admin/groups").status_code == 200
