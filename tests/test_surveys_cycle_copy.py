"""Copy a cycle, bring questions in. The question-file rules are pure; the copy and the append run over a real Postgres
as surveys_web (VEILBACK_TEST_PG_ADMIN_URL), the upload also through the routes."""
import contextlib
import dataclasses
import re
import uuid

import pytest
from fastapi.testclient import TestClient

from veilback.core import question_file as qf
from veilback.web import repo_copy, repo_cycles, repo_pulse
from veilback.web.screens import cycle_setup
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
import an_admin
from test_surveys_web_shell import STATE, FakeMsal, FakeRepo

ALL = list(qf.ROLES)


def test_the_limits_are_those_of_the_setup_form():
    assert (qf.MAX_QUESTIONS, qf.MAX_TEXT, list(qf.ROLES)) == (
        cycle_setup.MAX_QUESTIONS, cycle_setup.MAX_TEXT, list(cycle_setup.ROLES))


def test_pasted_lines_json_and_csv_read_the_same_questions_and_the_export_reads_back():
    items, errors = qf.parse_file("set.csv", "\ufefftext;scale;comment;roles\r\nПерше?;1-5;так;self peer\r\n"
                                             "Друге?;;;\r\n".encode())
    assert not errors and items == [{"text": "Перше?", "has_comment": True, "roles": ["self", "peer"]},
                                    {"text": "Друге?", "has_comment": False, "roles": ALL}]
    assert qf.parse_file("x.JSON", qf.dump_json(items).encode()) == (items, [])
    assert qf.parse_lines("\n Перше? \n\nДруге?\n")[0] == [
        {"text": "Перше?", "has_comment": False, "roles": ALL}, {"text": "Друге?", "has_comment": False, "roles": ALL}]


@pytest.mark.parametrize("name, body, message", [
    ("a.json", '{"questions": [{"text": "a"}, {"text": "b", "scale": "0-10"}]}', "Питання 2: шкала"),
    ("a.json", '{"questions": [{"text": "a", "roles": ["boss"]}]}', "Питання 1: невідома роль"),
    ("a.json", '{"questions": [{"text": "a", "weight": 2}]}', "Питання 1: дозволені лише поля"),
    ("a.json", '{"questions": [{"text": "a\\u0000"}]}', "службові символи"),
    ("a.json", '{"questions": [{"text": "a\\ud800"}]}', "службові символи"),
    ("a.json", "[" * 100000, "Це не JSON"),
    ("a.json", '{"questions": []}', "Немає жодного"),
    ("a.csv", "text,comment\nok?,maybe\n", "Рядок 2: comment"),
    ("a.csv", "text,comment\nok?\n", "Рядок 2: кількість стовпців"),
    ("a.csv", "question\nok?\n", "Рядок 1: заголовок"),
    ("a.csv", "text\n" + "q\n" * 61, "Забагато питань"),
    ("a.csv", "text\n" + "x" * 501 + "\n", "довше за 500"),
    ("a.csv", "x" * (qf.MAX_BYTES + 1), "Завеликий обсяг"),
    ("a.txt", "text\n", ".json або .csv"),
], ids=[f"case{i}" for i in range(14)])
def test_anything_wrong_gives_no_question_and_a_plain_message(name, body, message):
    items, errors = qf.parse_file(name, body.encode())
    assert items == [] and any(message in e for e in errors), errors


# --- database
def person(admin, email, manager=None):
    admin.execute("INSERT INTO directory (work_email, display_name, manager_email) VALUES (%s, %s, %s)",
                  (email, email.split("@")[0], manager))


def rows_of(admin, cid):
    return {tuple(r) for r in admin.execute(
        "SELECT reviewee, reviewer, role, approved FROM participant WHERE cycle_id = %s", (cid,)).fetchall()}


def source_cycle(admin, web, status="released"):
    """boss <- ann, bob <- cat. ann and bob are reviewed; cat and a person who then leaves are ann's colleagues."""
    admin.execute("DELETE FROM directory")
    for email, manager in (("boss@x.test", None), ("ann@x.test", "boss@x.test"), ("bob@x.test", "boss@x.test"),
                           ("cat@x.test", "bob@x.test"), ("dan@x.test", None), ("gone@x.test", None)):
        person(admin, email, manager)
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST source') RETURNING id").fetchone()[0]
    assert repo_cycles.save_draft(web, cid, "TEST source", "full", True, None, [("A?", True), ("B?", True)],
                                  ai_paraphrase=True, free_text=True, reviewer_mode="approver",
                                  report_access_level="view", cycle_type="annual", peer_approver="dan@x.test",
                                  question_roles=[["self", "manager"], ALL],
                                  extras=[{"title": "T", "note": "n", "text_self": "s", "text_manager": "m",
                                           "text_report": "r"}, {"scored": False}])
    for who in ("ann@x.test", "bob@x.test", "gone@x.test"):
        admin.execute("INSERT INTO participant VALUES (%s, %s, %s, 'self', true)", (cid, who, who))
    admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, set_by) "  # changed by hand
                  "VALUES (%s, 'ann@x.test', 'dan@x.test', 'manager', true, 'adm@x.test')", (cid,))
    for reviewer, approved in (("cat@x.test", True), ("gone@x.test", True), ("dan@x.test", False)):
        admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved, nominated_by) "
                      "VALUES (%s, 'ann@x.test', %s, 'peer', %s, 'ann@x.test')", (cid, reviewer, approved))
    admin.execute("UPDATE participant SET done = true WHERE cycle_id = %s", (cid,))
    with admin.transaction():  # a finished run with everything that must not travel
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = %s, launched_at = now(), closes_at = now(), test_keys = true "
                      "WHERE id = %s", (status, cid))
        admin.execute("INSERT INTO published_counts (cycle_id, issued) VALUES (%s, 3)", (cid,))
    admin.execute("DELETE FROM directory WHERE work_email = 'gone@x.test'")
    return cid


def test_every_column_of_the_setup_tables_is_decided():
    for table in ("cycle", "cycle_question", "participant"):
        assert not set(repo_copy.COPIED[table]) & set(repo_copy.NOT_COPIED[table])


OPEN_AND_WORDED = [
    {"text": "Перше?", "has_comment": False, "roles": ALL, "title": "Т", "note": "н", "text_self": "Я?",
     "text_manager": "Підлеглий?", "text_report": "Керівник?"},
    {"text": "Відкрите?", "has_comment": True, "roles": ALL, "scored": False}]


def test_role_wordings_and_open_questions_travel_through_json_and_csv():
    assert qf.parse_json(qf.dump_json(OPEN_AND_WORDED)) == (OPEN_AND_WORDED, [])
    csv_text = ("text,scale,title,note,text_self,text_manager,text_report\nПерше?,1-5,Т,н,Я?,Підлеглий?,Керівник?\n"
                "Відкрите?,open,,,,,\n")
    assert qf.parse_csv(csv_text) == (OPEN_AND_WORDED, [])
    assert set(qf.EXTRA_TEXTS.items()) == set(cycle_setup.EXTRA_TEXTS.items())
    for bad, message in (({"title": "x" * 101}, "title: до 100"), ({"note": 5}, "note має бути текстом"),
                         ({"text_self": "a\u0000b"}, "службові символи"), ({"scale": 5}, "шкала")):
        assert message in qf.parse_json(qf.json.dumps({"questions": [{"text": "a", **bad}]}))[1][0]


@db
def test_an_open_question_is_added_only_where_free_text_is_on(conns):  # noqa: F811
    admin, web, _ = conns
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST open') RETURNING id").fetchone()[0]
    add = lambda: repo_copy.add_questions(web, cid, OPEN_AND_WORDED, lambda rows: None)  # noqa: E731
    assert add() == ("refused", repo_copy.OPEN_NEEDS_TEXT) and repo_cycles.list_questions(web, cid) == []
    admin.execute("UPDATE cycle SET free_text = true WHERE id = %s", (cid,))
    assert add() == ("ok", None)
    assert qf.parse_json(qf.dump_json(repo_cycles.list_questions(web, cid))) == (OPEN_AND_WORDED, [])


@db
def test_the_copy_equals_the_source_in_every_copied_column_and_has_nothing_else(conns):  # noqa: F811
    admin, web, _ = conns
    src = source_cycle(admin, web)
    for table in repo_copy.COPIED:
        columns = {r[0] for r in admin.execute("SELECT column_name FROM information_schema.columns "
                                               "WHERE table_schema = 'public' AND table_name = %s", (table,))}
        assert columns == set(repo_copy.COPIED[table]) | set(repo_copy.NOT_COPIED[table]), table
    admin.execute("UPDATE cycle SET hr_sees_comments = true WHERE id = %s", (src,))
    done = repo_copy.copy_cycle(web, src, "TEST copy", "none", "admin@x.test", 6, True)
    new = done["id"]
    assert admin.execute("SELECT hr_sees_comments FROM cycle WHERE id = %s", (new,)).fetchone()[0] is False
    cols = ", ".join(repo_copy.COPIED["cycle"])
    q = f"SELECT {cols} FROM cycle WHERE id = %s"
    assert admin.execute(q, (new,)).fetchone() == admin.execute(q, (src,)).fetchone()
    cols = ", ".join(repo_copy.COPIED["cycle_question"])
    q = f"SELECT {cols} FROM cycle_question WHERE cycle_id = %s ORDER BY position"
    assert admin.execute(q, (new,)).fetchall() == admin.execute(q, (src,)).fetchall()
    assert admin.execute("SELECT name, kind, status, launched_at, closes_at, test_keys, real_run FROM cycle WHERE id = %s",
                         (new,)).fetchone() == ("TEST copy", "360", "draft", None, None, False, False)
    for table in ("participant", "cycle_audit", "published_counts", "report", "cycle_key", "cycle_role_key", "issuance"):
        assert admin.execute(f"SELECT count(*) FROM {table} WHERE cycle_id = %s", (new,)).fetchone()[0] == 0, table
    assert repo_copy.copy_cycle(web, uuid.uuid4(), "TEST none", "none", "admin@x.test", 6, True) is None
    off = repo_copy.copy_cycle(web, src, "TEST no ai", "none", "admin@x.test", 6, False)["id"]
    assert admin.execute("SELECT ai_paraphrase FROM cycle WHERE id = %s", (off,)).fetchone()[0] is False


@db
@pytest.mark.parametrize("status", ["draft", "launched", "closed", "abandoned"])
def test_people_are_copied_as_they_are_less_whoever_left(conns, status):  # noqa: F811
    admin, web, _ = conns
    src = source_cycle(admin, web, status)
    # built anew by the directory of today (bob's manager, cat under bob); ann's manager, changed by hand, is kept
    fixed = {("ann@x.test", "ann@x.test", "self", True), ("bob@x.test", "bob@x.test", "self", True),
             ("ann@x.test", "dan@x.test", "manager", True), ("bob@x.test", "boss@x.test", "manager", True),
             ("bob@x.test", "cat@x.test", "report", True)}
    done = repo_copy.copy_cycle(web, src, "TEST r", "reviewed", "boss@x.test", 6, True)
    assert rows_of(admin, done["id"]) == fixed and (done["people"], done["gone"], done["peers"]) == (2, 1, 0)
    done = repo_copy.copy_cycle(web, src, "TEST p", "peers", "boss@x.test", 6, True)
    # where people choose their own peers the copy brings a proposal, which they may still change (0150)
    assert rows_of(admin, done["id"]) == fixed | {("ann@x.test", "cat@x.test", "peer", False)}
    assert (done["peers"], done["skipped_peers"]) == (1, 1)  # the pending pick is not counted: it is not approved
    assert admin.execute("SELECT count(*) FROM participant WHERE cycle_id = %s AND done", (done["id"],)).fetchone()[0] == 0
    # 0217: whoever the hand-set manager row names does not copy it themself
    own = repo_copy.copy_cycle(web, src, "TEST own", "reviewed", "dan@x.test", 6, True)
    assert rows_of(admin, own["id"]) == (fixed - {("ann@x.test", "dan@x.test", "manager", True)}
                                         | {("ann@x.test", "boss@x.test", "manager", True)})
    assert [(n["was"], n["now"], n["reason"]) for n in repo_copy.not_carried(web, src, own["id"], "dan@x.test")] == [
        ("dan@x.test", "boss@x.test", "self")]


@db
def test_an_approver_who_left_leaves_the_choice_to_the_admin(conns):  # noqa: F811
    admin, web, _ = conns
    src = source_cycle(admin, web)
    admin.execute("DELETE FROM directory WHERE work_email = 'dan@x.test'")
    done = repo_copy.copy_cycle(web, src, "TEST a", "none", "boss@x.test", 6, True)
    assert done["approver_gone"]
    assert admin.execute("SELECT reviewer_mode, peer_approver FROM cycle WHERE id = %s",
                         (done["id"],)).fetchone() == ("admin", None)


@db
def test_upload_preview_and_add_through_the_routes_on_the_database(conns):  # noqa: F811
    admin, web, _ = conns
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST q') RETURNING id").fetchone()[0]
    repo = FakeRepo()
    repo.scopes["ann@x.test"] = {"surveys_admin"}
    an_admin.make(admin)
    app = create_app(dataclasses.replace(SETTINGS), connect=lambda: contextlib.nullcontext(web), repo=repo,
                     msal_app=FakeMsal())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.get("/app/login")
    c.get("/app/auth/callback", params={"code": "c", "state": STATE})
    base = f"/app/admin/cycles/{cid}"
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(base + "/questions").text).group(1)

    def preview(body, name="a.csv"):
        return c.post(base + "/questions/preview", data={"csrf": csrf}, files={"file": (name, body.encode())})

    bad = preview("text,roles\ngood?,self\nbad?,boss\n")
    assert bad.status_code == 400 and "Рядок 3: невідома роль" in bad.text
    only_self = preview("text,roles\nme?,self\n")
    assert only_self.status_code == 400 and "Без питань: Керівник" in only_self.text
    ok = preview("text,comment,roles\nA?,так,\nB?,,self\n")
    assert ok.status_code == 200 and "поля коментарів не буде додано" in ok.text
    assert repo_cycles.list_questions(web, cid) == []  # a preview saves nothing
    payload = qf.dump_json(qf.parse_csv("text,comment,roles\nA?,так,\nB?,,self\n")[0])
    assert c.post(base + "/questions/add", data={"csrf": csrf, "payload": payload}).status_code == 303
    assert c.post(base + "/questions/add", data={"csrf": csrf, "payload": payload}).status_code == 303
    got = repo_cycles.list_questions(web, cid)
    assert [(q["position"], q["text"], q["has_comment"]) for q in got] == [
        (1, "A?", False), (2, "B?", False), (3, "A?", False), (4, "B?", False)]
    exported = c.get(base + "/questions.json")
    assert qf.parse_json(exported.text)[0][1] == {"text": "B?", "has_comment": False, "roles": ["self"]}
    many = qf.dump_json([{"text": f"q{i}", "has_comment": False, "roles": ALL} for i in range(57)])
    assert c.post(base + "/questions/add", data={"csrf": csrf, "payload": many}).status_code == 400
    assert len(repo_cycles.list_questions(web, cid)) == 4

    copy_page = c.get(base + "/copy")
    assert 'value="TEST q (копія)"' in copy_page.text
    made = c.post(base + "/copy", data={"csrf": csrf, "name": "TEST q2", "people": "none"})
    assert made.status_code == 303 and "Копію створено" in c.get(made.headers["location"]).text

    admin.execute("UPDATE cycle SET status = 'launched' WHERE id = %s", (cid,))
    assert c.post(base + "/questions/add", data={"csrf": csrf, "payload": payload}).status_code == 409
    assert c.get(base + "/questions").status_code == 409
    repo.scopes["ann@x.test"] = {"surveys_hr"}
    for path in ("/copy", "/questions.json", "/questions"):
        assert c.get(base + path).status_code == 403, path


@db
def test_a_second_pulse_wave_takes_the_questions_of_the_series(conns):  # noqa: F811
    admin, web, _ = conns
    series = repo_pulse.create_series(web, "TEST s", "monthly", "k1")
    close_on = repo_pulse.min_close_date(__import__("datetime").date.today())
    first = repo_pulse.draft_wave(web, series, "TEST w1", close_on)
    with admin.transaction():
        admin.execute("SET LOCAL session_replication_role = replica")
        admin.execute("UPDATE cycle SET status = 'closed' WHERE id = %s", (first,))
    second = repo_pulse.draft_wave(web, series, "TEST w2", close_on)
    assert repo_pulse.wave_questions(web, second) == repo_pulse.wave_questions(web, first)
    assert repo_copy.copy_cycle(web, first, "TEST w3", "none", "a@x.test", 6, True) is None  # waves are not copied
