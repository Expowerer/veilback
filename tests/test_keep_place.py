"""An HR person setting up a cycle does not lose their place: shell.js keeps the scroll position and the step across a
sent form, and a page reached from a cycle leads back to it. The script runs under node; the database tests need
VEILBACK_TEST_PG_ADMIN_URL."""
import json
import pathlib
import re
import shutil
import subprocess

import pytest

import report_addresses
from sealed import sealed
from test_surveys_cycle_manage import client, cycle
from test_surveys_testkeys import conns, db, dbname  # noqa: F401  (fixtures)
from veilback.web import repo_cycles

SHELL = pathlib.Path(__file__).resolve().parents[1] / "src/veilback/web/static/js/shell.js"

NODE = r"""
const src = require("fs").readFileSync(process.argv[2], "utf8");
const store = {};
function note(cls, text, top, extra = {}) {
  return { className: "note " + cls, textContent: text, id: "", top, shown: false,
    getClientRects() { return [1]; }, getBoundingClientRect() { return { top: this.top, bottom: this.top + 30 }; },
    scrollIntoView() { this.shown = true; },
    cloneNode() { const of = this; return { removeAttribute() {}, setAttribute() {}, addEventListener() {}, remove() {},
      classList: { add() {} }, of }; }, ...extra };
}
function visit({ notes = [], focus = null, path = "/c", search = "", hash = "", send = null, tabs = null } = {}) {
  const on = {}, out = { y: null, tab: null };
  global.localStorage = { getItem() { return null; } };
  global.sessionStorage = { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; } };
  global.location = { pathname: path, search, hash };
  global.window = { pageYOffset: send ? send.y : 0, innerHeight: 800, location: global.location,
    addEventListener() {}, scrollTo(to) { out.y = to.top; } };
  const button = (name) => ({ getAttribute: () => name, addEventListener() {}, removeAttribute() {}, setAttribute() {},
    classList: { toggle(c, is) { if (is) out.tab = name; } } });
  const bar = tabs && { getAttribute: () => "g",
    querySelectorAll: () => tabs.map(button),
    querySelector: (s) => tabs.map((t) => `[data-tab="${t}"]`).includes(s) ? {} : null };
  const pick = (s) => {
    if (s === "[data-tabs]") return bar ? [bar] : [];
    if (s === "[autofocus]") return focus ? [focus] : [];
    if (!s.startsWith(".note") && !s.startsWith("[role=alert]")) return [];
    const found = [];
    for (const one of s.split(", ")) {
      for (const n of notes) {
        const hit = one === "[role=alert]" ? false : one.split(".").slice(1).every((c) => n.className.split(" ").includes(c));
        if (hit && !found.includes(n)) found.push(n);
      }
    }
    return found;
  };
  global.setTimeout = () => 0;
  global.document = { readyState: "complete", documentElement: { setAttribute() {}, getAttribute() { return null; } },
    body: { appendChild(copy) { copy.of.shown = "here"; } },
    addEventListener(t, f) { if (t === "submit") on.submit = f; }, getElementById() { return null; },
    querySelector() { return null; }, querySelectorAll: pick, createElement() { return { setAttribute() {} }; } };
  eval(src);
  if (send) on.submit({ defaultPrevented: !!send.held, target: { getAttribute: (n) =>
    n === "method" ? (send.method || "post") : null } });
  return out;
}
const r = {}, standing = () => note("warn", "standing", -500);
// the same place after a send, once
visit({ notes: [standing()], send: { y: 900 } });
r.back = visit({ notes: [standing()] }).y;
r.again = visit({}).y;
// a new success message out of sight comes to the person, who stays in place; repeated on the next send, again
const saved = () => note("ok", "Saved.", -700);
let msg = saved();
visit({ send: { y: 900 } });
r.savedY = visit({ notes: [msg], send: { y: 900 } }).y;
r.first = msg.shown; msg = saved(); visit({ notes: [msg] }); r.repeated = msg.shown;
// a message in sight leaves the place alone
msg = note("ok", "Saved.", 100); visit({ send: { y: 40 } }); r.seenY = visit({ notes: [msg] }).y; r.seen = msg.shown;
// an error wins over a success; the field the server focused is kept in sight
const bad = note("bad", "Wrong", 2000), ok = note("ok", "Saved.", -700);
visit({ send: { y: 100 } }); visit({ notes: [ok, bad] }); r.error = [bad.shown, ok.shown];
const field = note("", "", 3000);
visit({ send: { y: 100 } }); visit({ focus: field }); r.focus = field.shown;
// another page, a #block in the address, a held form, a GET form: nothing is restored
visit({ send: { y: 900 } }); r.otherPage = visit({ path: "/d" }).y;
visit({ send: { y: 900 } }); r.hash = visit({ hash: "#block" }).y;
visit({ send: { y: 900, held: true } }); r.held = visit({}).y;
visit({ send: { y: 900, method: "get" } }); r.get = visit({}).y;
r.text = (() => { visit({ notes: [note("ok", "ann@x.test added", 0)], send: { y: 1 } }); return JSON.stringify(store); })();
// the step: the address names it, else the remembered one
store["sv-tab:/c:g"] = "f";
r.remembered = visit({ tabs: ["f", "s"] }).tab;
r.named = visit({ tabs: ["f", "s"], search: "?step=s" }).tab;
console.log(JSON.stringify(r));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_sent_form_comes_back_to_the_same_place_and_a_message_is_still_seen(tmp_path):
    script = tmp_path / "place.js"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script), str(SHELL)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["back"] == 900 and out["again"] is None
    assert out["first"] == out["repeated"] == "here" and out["savedY"] == 900
    assert out["seenY"] == 40 and not out["seen"]
    assert out["error"] == [True, False] and out["focus"]
    assert [out[k] for k in ("otherPage", "hash", "held", "get")] == [None] * 4
    assert "ann@x.test" not in out["text"]  # hashes only
    assert out["remembered"] == "f" and out["named"] == "s"


@db
def test_saving_or_deleting_a_template_keeps_the_way_back_to_the_cycle(conns, dbname):  # noqa: F811
    cid, name = cycle(conns[0])
    assert repo_cycles.save_draft(conns[1], cid, name, "summary", False, None, [("A?", False)],
                                  question_roles=[["self", "manager", "peer", "report"]])  # a form for every role
    c = client(dbname)
    page = f"/app/admin/templates?cycle={cid}"
    csrf = re.search(r'name="csrf" value="([^"]+)"', c.get(page).text).group(1)
    saved = c.post("/app/admin/templates", data={"csrf": csrf, "cycle": str(cid), "name": "T"})
    assert saved.status_code == 303, saved.text[:3000]
    assert saved.headers["location"] == f"{page}&saved=1"
    assert f'name="cycle" value="{cid}"' in c.get(page).text.split("/delete", 1)[1]
    template = conns[0].execute("SELECT id FROM form_template").fetchone()[0]
    gone = c.post(f"/app/admin/templates/{template}/delete", data={"csrf": csrf, "cycle": str(cid)})
    assert gone.headers["location"] == page
    other = c.post(f"/app/admin/templates/{template}/delete", data={"csrf": csrf, "cycle": "//evil.test"})
    assert other.headers["location"] == "/app/admin/templates"


@db
def test_hr_reading_a_report_has_a_way_back_to_the_cycle(conns, dbname):  # noqa: F811
    owner = conns[0]
    cid, _ = cycle(owner, "closed", flushed=True)
    owner.execute("INSERT INTO report (cycle_id, reviewee, payload) VALUES (%s, %s, %s)",
                  (cid, "a@x.test", sealed(owner, cid, "a@x.test", {})))
    page = client(dbname, scopes=("surveys_hr",)).get(report_addresses.path(owner, cid, "a@x.test"))
    assert page.status_code == 200
    assert f'id="to-cycle-reports" href="/app/admin/cycles/{cid}/reports"' in page.text
