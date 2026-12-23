"""Cycle changes of 0.1.16: delete a draft in real mode, move a real cycle's deadline (0091), choose which forms are
generated, and the kept copy of an answer following a moved deadline. The database tests need a scratch Postgres."""
import pathlib
import shutil
import subprocess
from datetime import datetime, timedelta, timezone

import pytest

from veilback.web import repo_copy, repo_cycles, repo_manage
from test_surveys_cycle_copy import person, rows_of, source_cycle
from test_surveys_cycle_manage import _token_page, client, cycle, later, one, post, status  # noqa: F401  (csrf page)
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)

STATIC = pathlib.Path(__file__).resolve().parents[1] / "src/veilback/web/static/js"


def closes(admin, cid):
    return one(admin, "SELECT closes_at FROM cycle WHERE id = %s", cid)


@db
def test_a_draft_is_deleted_in_real_mode_and_a_launched_cycle_is_not(conns, dbname):  # noqa: F811
    admin, _, _ = conns
    c = client(dbname, mode="real")
    cid, name = cycle(admin)
    assert 'id="m-delete"' in c.get(f"/app/admin/manage/{cid}").text
    assert post(c, cid, "delete", confirm_name="nope").status_code == 400
    assert post(c, cid, "delete", confirm_name=name).status_code == 303 and status(admin, cid) is None
    launched, launched_name = cycle(admin, "launched", real=True)
    assert post(c, launched, "delete", confirm_name=launched_name).status_code == 409
    assert status(admin, launched) == "launched"


@db
def test_a_real_deadline_only_moves_later_with_the_name_typed_and_is_audited(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    cid, name = cycle(admin, "launched", closes=later(48), real=True)
    before = closes(admin, cid)
    move = lambda when, typed=name, target=cid: repo_manage.move_real_deadline(web, target, "adm", when, typed)
    assert move(before + timedelta(days=3), "wrong") == "name"
    assert move(before - timedelta(hours=1)) == "earlier" and move(before) == "earlier"
    assert move(datetime.now(timezone.utc) + timedelta(seconds=30)) == "too_early"
    assert move(None) == "too_early"
    test_cycle, test_name = cycle(admin, "launched")
    assert move(before + timedelta(days=3), test_name, test_cycle) == "status"
    closed, closed_name = cycle(admin, "closed", real=True)
    assert move(before + timedelta(days=3), closed_name, closed) == "status"
    undated, undated_name = cycle(admin, "launched", real=True)
    assert move(datetime.now(timezone.utc) + timedelta(days=2), undated_name, undated) == "ok"
    assert closes(admin, cid) == before

    assert 'id="real-deadline"' not in client(dbname).get(f"/app/admin/manage/{cid}").text  # a dev deployment
    refused = post(client(dbname), cid, "deadline", closes_at="2099-05-06T12:00", confirm_name=name)
    assert refused.status_code == 409 and closes(admin, cid) == before
    c = client(dbname, mode="real")
    assert 'id="real-deadline"' in c.get(f"/app/admin/manage/{cid}").text
    assert post(c, cid, "deadline", closes_at="2099-05-06T12:00").status_code == 400  # no name
    assert post(c, cid, "deadline", closes_at="2099-05-06T12:00", confirm_name=name).status_code == 303
    assert closes(admin, cid).year == 2099 and status(admin, cid) == "launched"
    assert one(admin, "SELECT count(*) FROM cycle_change WHERE cycle_id = %s AND action = 'deadline'", cid) == 1
    back = post(c, cid, "deadline", closes_at="2098-05-06T12:00", confirm_name=name)
    assert back.status_code == 400 and closes(admin, cid).year == 2099


def company(admin):
    """boss <- ann <- bob; boss and ann are chosen."""
    admin.execute("DELETE FROM directory")
    for email, manager in (("boss@x.test", None), ("ann@x.test", "boss@x.test"), ("bob@x.test", "ann@x.test")):
        person(admin, email, manager)


@db
@pytest.mark.parametrize("types, want", [
    (("self",), {("ann", "ann", "self", True), ("boss", "boss", "self", True)}),
    (("manager",), {("ann", "ann", "self", False), ("boss", "boss", "self", False), ("ann", "boss", "manager", True)}),
    (("report",), {("ann", "ann", "self", False), ("boss", "boss", "self", False), ("boss", "ann", "report", True),
                   ("ann", "bob", "report", True)}),
    (("self", "manager", "report"), {("ann", "ann", "self", True), ("boss", "boss", "self", True),
                                     ("ann", "boss", "manager", True), ("boss", "ann", "report", True),
                                     ("ann", "bob", "report", True)}),
])
def test_only_the_chosen_forms_are_generated(conns, types, want):  # noqa: F811
    admin, web, _ = conns
    company(admin)
    cid = admin.execute("INSERT INTO cycle (name) VALUES ('TEST types') RETURNING id").fetchone()[0]
    repo_cycles.generate_participants(web, cid, "adm", ["ann@x.test", "boss@x.test"], types)
    got = {(r.split("@")[0], p.split("@")[0], role, ok) for r, p, role, ok in rows_of(admin, cid)}
    assert got == want
    assert repo_cycles.count_people(web, cid) == 2  # without a self form the person is still reviewed


@db
def test_a_copy_keeps_hand_made_changes_and_names_who_is_left_out(conns, dbname):  # noqa: F811
    admin, web, _ = conns
    src = source_cycle(admin, web)  # ann's manager was changed to dan; no report rows at all; gone has left
    for reviewer, role in (("gone@x.test", "report"), ("cat@x.test", "report")):
        with admin.transaction():
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute("INSERT INTO participant (cycle_id, reviewee, reviewer, role, approved) "
                          "VALUES (%s, 'bob@x.test', %s, %s, true)", (src, reviewer, role))
    done = repo_copy.copy_cycle(web, src, "TEST kept", "reviewed", "adm", 6, True)
    assert rows_of(admin, done["id"]) == {
        ("ann@x.test", "ann@x.test", "self", True), ("bob@x.test", "bob@x.test", "self", True),
        ("ann@x.test", "dan@x.test", "manager", True), ("bob@x.test", "cat@x.test", "report", True)}
    assert (done["people"], done["gone"], done["skipped_reviewers"]) == (2, 1, 1)
    left = repo_copy.left_behind(web, src, False)
    assert left["people"] == ["gone@x.test"]
    assert [(r["reviewer"], r["reviewee"], r["role"]) for r in left["reviewers"]] == [("gone@x.test", "bob@x.test", "report")]
    c = client(dbname)
    made = c.post(f"/app/admin/cycles/{src}/copy", data={"csrf": c.csrf, "name": "TEST kept 2", "people": "peers"})
    assert made.status_code == 303 and "@" not in made.headers["location"]
    page = c.get(made.headers["location"]).text
    assert 'id="left-people"' in page and "gone@x.test → ann@x.test" in page and "gone@x.test → bob@x.test" in page


@db
def test_the_current_deadline_is_told_only_to_a_signed_in_person(conns, dbname):  # noqa: F811
    admin, _, _ = conns
    cid, _ = cycle(admin, "launched", closes=later(48))
    c = client(dbname)
    assert datetime.fromisoformat(c.get(f"/app/reviews/{cid}/deadline").json()["closes_at"]) == closes(admin, cid)
    assert c.get(f"/app/reviews/{cycle(admin)[0]}/deadline").json() == {"closes_at": None}  # a draft says nothing
    c.cookies.clear()
    assert c.get(f"/app/reviews/{cid}/deadline").status_code == 401


NODE = r"""
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
import vm from "node:vm";
import { register } from "node:module";
const dir = process.argv[2], key = "sv-ballot:R:C1:self:bob@x";
const hpkeAt = pathToFileURL(dir + "/../vendor/hpke-common-1.13.0/esm/mod.js").href;
register("data:text/javascript," + encodeURIComponent(`export async function resolve(s, c, n) { return s === "@hpke/common" ? { url: ${JSON.stringify(hpkeAt)}, shortCircuit: true } : n(s, c); }`));
const store = new Map();
const storage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k),
  get length() { return store.size; }, key: (i) => [...store.keys()][i] };
const put = (until) => { store.clear(); store.set(key, JSON.stringify({ answers: [1], until })); };
const PAST = "2000-01-01T00:00:00+00:00", LATER = "2999-01-01T00:00:00+00:00";

async function page(answer) { // one page load of shell.js; `answer` = what the server says, undefined = unreachable
  const link = { hidden: true }, none = { hidden: false }, asked = [];
  const el = { getAttribute: () => key, querySelectorAll: (s) => (s === "[data-edit-link]" ? [link] : [none]) };
  const nothing = () => {};
  const document = { readyState: "complete", addEventListener: nothing, getElementById: () => null, querySelector: () => null,
    querySelectorAll: (s) => (s === "[data-edit-key]" ? [el] : []), documentElement: { setAttribute: nothing, getAttribute: () => null, lang: "uk" } };
  const window = { localStorage: storage, sessionStorage: storage, location: { pathname: "/app/" }, addEventListener: nothing, setTimeout: nothing, matchMedia: () => ({ matches: false }),
    fetch: async (url) => { asked.push(url); if (answer === undefined) throw new Error("offline"); return { ok: answer !== null, json: async () => answer }; } };
  vm.runInNewContext(readFileSync(dir + "/shell.js", "utf8"), { window, document, localStorage: storage, location: { protocol: "https:", pathname: "/app/" },
    setTimeout: nothing, sessionStorage: storage, encodeURIComponent, URLSearchParams });
  for (let i = 0; i < 5; i++) await new Promise((r) => setImmediate(r));
  return { link, asked };
}
put(PAST);
let p = await page({ closes_at: LATER }); // moved since the copy was made: kept, with the new date
assert.deepEqual(p.asked, ["/app/reviews/C1/deadline"]);
assert.ok(JSON.parse(store.get(key)).until === LATER && p.link.hidden === false);
p = await page({ closes_at: LATER });
assert.deepEqual(p.asked, []); // not past: nothing is asked
put(PAST); await page(undefined); assert.ok(store.has(key)); // offline or signed out: decided later
put(PAST); await page(null); assert.ok(store.has(key));
put(PAST); await page({ closes_at: null }); assert.ok(!store.has(key));
put(PAST); await page({ closes_at: PAST }); assert.ok(!store.has(key));

const af = await import(pathToFileURL(dir + "/answer_form.js").href);
put(PAST);
af.moveDeadlines(storage, "R", { C1: LATER });
assert.equal(JSON.parse(store.get(key)).until, LATER);
af.moveDeadlines(storage, "other", { C1: PAST }); // another reviewer's copy is not touched
assert.equal(JSON.parse(store.get(key)).until, LATER);
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_kept_copy_follows_a_moved_deadline(tmp_path):
    script = tmp_path / "moved.mjs"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script), STATIC.as_posix()], text=True, capture_output=True, timeout=60)
    assert r.returncode == 0, r.stderr[-1500:]
