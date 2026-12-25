"""Saved form templates (0097) and the hints on free text before sending. The database test needs
VEILBACK_TEST_PG_ADMIN_URL (as in test_surveys_testkeys.py); the hints run under node."""
import contextlib
import json
import pathlib
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from veilback.web import repo_copy, repo_cycles
from veilback.web.web import create_app
from test_surveys_cycle_setup import SETTINGS
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
import an_admin
from test_surveys_web_shell import STATE, FakeMsal, FakeRepo

ROOT = pathlib.Path(__file__).resolve().parents[1]
ALL = ["self", "manager", "peer", "report"]


def client(web, scopes):
    repo = FakeRepo()
    repo.scopes["ann@x.test"] = scopes
    app = create_app(SETTINGS, connect=lambda: contextlib.nullcontext(web), repo=repo, msal_app=FakeMsal())
    c = TestClient(app, base_url="https://surveys.test", follow_redirects=False)
    c.get("/app/login")
    c.get("/app/auth/callback", params={"code": "c", "state": STATE})
    return c


@db
def test_a_template_is_a_copy_of_the_questions_that_starts_a_draft(conns):  # noqa: F811
    import re
    admin, web, _ = conns
    an_admin.make(admin)
    src = admin.execute("INSERT INTO cycle (name) VALUES ('TEST src') RETURNING id").fetchone()[0]
    assert repo_cycles.save_draft(web, src, "TEST src", "summary", False, None, [("A?", True), ("B?", True)],
                                  free_text=True, question_roles=[ALL, ALL],
                                  extras=[{"title": "T", "competency": "Команда", "required": True,
                                           "text_self": "s"}, {"scored": False}])
    c = client(web, {"surveys_admin"})
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(f"/app/admin/templates?cycle={src}").text).group(1)
    save = {"csrf": csrf, "cycle": str(src), "name": "Базова"}
    assert c.post("/app/admin/templates", data=save).status_code == 303
    assert c.post("/app/admin/templates", data=save).status_code == 303  # a double click is one save
    other = admin.execute("INSERT INTO cycle (name) VALUES ('TEST other') RETURNING id").fetchone()[0]
    assert repo_cycles.save_draft(web, other, "TEST other", "summary", False, None, [("C?", True)],
                                  free_text=True, question_roles=[ALL],
                                  extras=[{"title": "T", "competency": "Команда", "required": True}])
    again = c.post("/app/admin/templates", data={**save, "cycle": str(other)})
    assert again.status_code == 400 and "вже є" in again.text
    empty = admin.execute("INSERT INTO cycle (name) VALUES ('TEST empty') RETURNING id").fetchone()[0]
    assert c.post("/app/admin/templates", data={**save, "cycle": str(empty), "name": "E"}).status_code == 400

    template = admin.execute("SELECT id FROM form_template").fetchone()[0]
    before = repo_cycles.list_questions(web, src)
    made = c.post(f"/app/admin/templates/{template}/use", data={"csrf": csrf, "name": "TEST new"})
    assert made.status_code == 303
    new = made.headers["location"].split("/")[-1].split("?")[0]
    assert repo_cycles.list_questions(web, new) == before
    assert admin.execute("SELECT status, free_text FROM cycle WHERE id = %s", (new,)).fetchone() == ("draft", True)

    # changes in the source and in the new draft leave the template as it was
    stored = admin.execute("SELECT questions FROM form_template").fetchone()[0]
    assert repo_cycles.save_draft(web, new, "TEST new", "summary", False, None, [("Z?", False)], question_roles=[ALL])
    assert admin.execute("SELECT questions FROM form_template").fetchone()[0] == stored

    # a template that no longer passes the rules leaves no half-made draft
    cycles = admin.execute("SELECT count(*) FROM cycle").fetchone()[0]
    assert repo_copy.create_from_template(web, template, "TEST no", lambda rows: "no") == ("refused", "no")
    assert admin.execute("SELECT count(*) FROM cycle").fetchone()[0] == cycles

    other = client(web, {"surveys_hr"})
    assert other.get("/app/admin/templates").status_code == 403
    assert c.post(f"/app/admin/templates/{template}/delete", data={"csrf": csrf}).status_code == 303
    assert admin.execute("SELECT count(*) FROM form_template").fetchone()[0] == 0
    assert c.post(f"/app/admin/templates/{template}/use", data={"csrf": csrf, "name": "TEST x"}).status_code == 404


SCRIPT = """
import { register } from "node:module";
import { pathToFileURL } from "node:url";
const root = process.argv[2];
const vendor = pathToFileURL(root + "/src/veilback/web/static/vendor/").href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, next) {
  if (s === "@hpke/common") return next(${JSON.stringify(vendor + "hpke-common-1.13.0/esm/mod.js")}, c);
  return next(s, c);
}`));
const { textHints } = await import(pathToFileURL(root + "/src/veilback/web/static/js/answer_form.js").href);
const cases = JSON.parse(process.argv[3]);
console.log(JSON.stringify(cases.map(([text, open]) => textHints(text, open))));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_hints_are_plain_rules_over_the_text(tmp_path):
    cases = [("", False, []), ("  \n ", False, []), ("Нормально працює", False, ["short"]),
             ("Він лінивий", False, ["short", "person"]),
             ("Завжди допомагає команді та добре пояснює задачі", False, ["example"]),
             ("Коли впав реліз, швидко знайшла причину й пояснила команді", False, []),
             ("Завжди допомагає команді та добре пояснює задачі", True, []),
             ("He is rude to people in the team", False, ["example", "person"]),
             ("In May 2026 she rewrote the release checklist", False, []),
             ("У лютому після наради вона сама переписала чекліст релізу", False, []),
             ("On the project she rewrote the release checklist herself", False, []),
             ("Абсолютно завжди допомагає команді та пояснює задачі", False, ["example"])]
    script = tmp_path / "hints.mjs"
    script.write_text(SCRIPT, encoding="utf-8")
    r = subprocess.run(["node", str(script), ROOT.as_posix(), json.dumps([c[:2] for c in cases])], text=True,
                       encoding="utf-8", capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [c[2] for c in cases]
