"""A page whose scripts did not all load: the answer form cannot be sent by the browser itself, library files are cached,
and shell.js reloads the page a limited number of times. No DB; the script runs under node on the real shell.js."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_surveys_answer_form import client, form_url, setting  # noqa: F401  (fixtures)

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "src/veilback/web"

NODE = r"""
const src = require("fs").readFileSync(process.argv[2], "utf8");
function visit(store, { typed = false, events = ["error"], type = "module", storage = true, posted = false } = {}) {
  const on = {}, timers = [], page = { firstChild: null, box: null, insertBefore(b) { this.box = b; } };
  let reloads = 0;
  const el = { setAttribute() {}, getAttribute(n) { return posted && n === "data-posted" ? "" : null; } };
  global.localStorage = { getItem() { return null; } };
  global.sessionStorage = storage ? { getItem: (k) => store[k] ?? null, setItem: (k, v) => { store[k] = v; },
    removeItem: (k) => { delete store[k]; } } : { getItem() { throw new Error("off"); } };
  const loaded = [];
  global.window = { addEventListener(t, f) { if (t === "load") loaded.push(f); }, location: { pathname: "/f", reload() { reloads++; } }, setTimeout(f) { timers.push(f); } };
  global.document = { readyState: "complete", documentElement: el, addEventListener(t, f, c) { if (c) on[t] = f; },
    getElementById() { return page.box; }, querySelector(s) { return s === "main.page" ? page : null; },
    querySelectorAll() { return []; }, createElement() { return { setAttribute() {} }; } };
  eval(src);
  if (typed) on.input({});
  events.forEach((e) => on[e] && on[e]({ target: { tagName: "SCRIPT", type } })); // one per script, as they arrive
  loaded.forEach((f) => f()); // then the whole page's load
  timers.forEach((f) => f());
  return { reloads, text: page.box ? page.box.textContent : null };
}
const s = {}, r = {};
r.failing = [1, 2, 3, 4].map(() => visit(s));
r.loaded = visit(s, { events: ["load", "load"] }); r.left = Object.keys(s).length;
const two = {};
r.oneOfTwo = [1, 2, 3, 4, 5].map(() => visit(two, { events: ["load", "error"] }));
r.posted = visit({}, { posted: true });
r.typed = visit({}, { typed: true });
r.other = visit({}, { type: "" });
r.noStorage = visit({}, { storage: false });
console.log(JSON.stringify(r));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_a_failed_page_script_reloads_the_page_three_times_and_never_over_typed_values(tmp_path):
    script = tmp_path / "partial.js"
    script.write_text(NODE, encoding="utf-8")
    r = subprocess.run(["node", str(script), str(WEB / "static/js/shell.js")], capture_output=True, text=True,
                       encoding="utf-8", timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert [v["reloads"] for v in out["failing"]] == [1, 1, 1, 0]
    assert "ще раз" in out["failing"][0]["text"] and "оновіть сторінку" in out["failing"][3]["text"]
    assert out["loaded"] == {"reloads": 0, "text": None} and out["left"] == 0  # a full load starts the count again
    for case in ("typed", "noStorage"):
        assert out[case]["reloads"] == 0 and "оновіть сторінку" in out[case]["text"]
    assert out["other"] == {"reloads": 0, "text": None}
    # one script that arrives does not restart the count: a page with a second, always failing one stays capped
    assert [v["reloads"] for v in out["oneOfTwo"]] == [1, 1, 1, 0, 0]
    # a page that answered a POST is never loaded again by itself
    assert out["posted"]["reloads"] == 0 and "Не оновлюйте" in out["posted"]["text"]


def test_a_page_that_answered_a_post_is_marked_for_the_watcher(client):
    marker = re.compile(r"<html[^>]* data-posted")
    refused = client.post("/app/logout", headers={"accept": "text/html"})  # no CSRF token: a page of the shell
    assert refused.status_code == 403 and "/js/shell.js" in refused.text and marker.search(refused.text)
    assert not marker.search(client.get(form_url()).text)


@pytest.mark.parametrize("template,form_id", [("answer_form/form.html", "af-form"), ("pulse_form.html", "pf-form")])
def test_the_browser_itself_can_never_send_an_answer_form(template, form_id):
    """method="dialog" outside a <dialog>: the browser's own submission does nothing at all (no request, no address),
    whether or not the script ran. The script's submit handler still gets the event and sends the sealed answer."""
    text = (WEB / "templates" / template).read_text(encoding="utf-8")
    assert re.findall(rf'<form id="{form_id}"[^>]*>', text) == [f'<form id="{form_id}" method="dialog" novalidate>']
    assert "<dialog" not in text and not re.search(r"\b(formaction|formmethod|formtarget)=|\saction=", text)


def test_send_button_is_off_until_the_script_turns_it_on(client):
    html = client.get(form_url()).text
    assert re.search(r'<button id="af-send"[^>]* disabled>', html)
    assert re.search(r'<button id="pf-send"[^>]* disabled>', (WEB / "templates/pulse_form.html").read_text(encoding="utf-8"))
    assert html.index("/js/shell.js") < html.index("/js/answer_form.js")  # the watcher runs before the script it watches


def test_only_versioned_library_files_are_cached(client):
    lib = client.get("/app/static/vendor/hpke-core-1.10.1/esm/mod.js")
    assert lib.status_code == 200 and lib.headers["cache-control"] == "public, max-age=31536000, immutable"
    for path, status in (("/app/static/js/answer_form.js", 200), ("/app/static/vendor/none.js", 404), (form_url(), 200)):
        r = client.get(path)
        assert (r.status_code, r.headers["cache-control"]) == (status, "no-store"), path
