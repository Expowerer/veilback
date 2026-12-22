"""`tools/verify_form.py`: compares what a server gives a browser with a release, and the release hash list is current.
The end-to-end test runs the app itself on a local port and saves the pages it renders."""
import contextlib
import dataclasses
import importlib.util
import json
import pathlib
import shutil
import tarfile
import threading
import time
import zipfile

import httpx
import pytest
import uvicorn

from veilback.web.screens import holder_code, pulse, unlock
from veilback.web.web import create_app
from test_surveys_answer_form import form_url, setting  # noqa: F401  (fixture)
from test_surveys_web_shell import SETTINGS, STATE, FakeMsal, FakeRepo

ROOT = pathlib.Path(__file__).resolve().parents[1]
STATIC = ROOT / "src/veilback/web/static"
_spec = importlib.util.spec_from_file_location("verify_form", ROOT / "tools/verify_form.py")
vf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vf)


def test_hash_list_is_current_for_the_version_in_the_tree():
    release = vf.load_release(ROOT)
    target = ROOT / f"docs/form-hashes/v{release.version}.txt"
    assert target.read_bytes() == vf.manifest_text(release), (
        "regenerate: python tools/verify_form.py --release . --write-manifest")


@pytest.fixture
def server(setting):  # noqa: F811
    """The app on a free local port, plain http (the test client signs in by hand: the cookie is Secure)."""
    app = create_app(dataclasses.replace(SETTINGS), connect=contextlib.nullcontext, repo=FakeRepo(),
                     msal_app=(msal := FakeMsal()))
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(200):
        if srv.started:
            break
        time.sleep(0.05)
    assert srv.started
    url = f"http://127.0.0.1:{srv.servers[0].sockets[0].getsockname()[1]}"
    msal.email = "ann@x.test"

    def get(path, cookies):
        r = httpx.get(url + path, headers={"cookie": "; ".join(f"{k}={v}" for k, v in cookies.items())})
        cookies.update(r.cookies)
        return r

    cookies = {}
    get("/app/login", cookies)
    get(f"/app/auth/callback?state={STATE}&code=c", cookies)
    page = get(form_url(), cookies)
    assert page.status_code == 200
    yield url, page.text
    srv.should_exit = True
    thread.join(10)


def run(capsys, *args):
    code = vf.main([str(a) for a in args])
    return code, capsys.readouterr().out


def test_a_running_app_matches_the_tree_and_each_kind_of_change_is_reported(server, tmp_path, capsys):
    url, html = server
    page = tmp_path / "form.html"
    page.write_text(html, encoding="utf-8")
    base = ("--server", url, "--release", ROOT)

    code, out = run(capsys, *base, "--page", page)
    assert code == 0 and "RESULT: everything checked matches" in out and "differs: 0, missing: 0, extra: 0" in out

    code, out = run(capsys, *base)  # without the page the import map is not confirmed
    assert code == 1 and "MISSING  answer-form import map" in out
    assert run(capsys, *base, "--static-only")[0] == 0

    release = tmp_path / "release"  # a release that differs from the server in three ways
    shutil.copytree(STATIC, release / vf.STATIC_IN_REPO)
    shutil.copy(ROOT / "pyproject.toml", release)
    js = release / vf.STATIC_IN_REPO / "js"
    (js / "receipt.js").write_bytes((js / "receipt.js").read_bytes() + b"// x\n")
    (js / "only_in_release.js").write_bytes(b"1;\n")
    code, out = run(capsys, "--server", url, "--release", release, "--static-only")
    assert code == 1 and "DIFFERS  js/receipt.js" in out and "MISSING  js/only_in_release.js" in out

    saved = tmp_path / "saved"  # a file saved from the browser wins over the download
    saved.mkdir()
    (saved / "answer_form.js").write_bytes(b"changed();\n")
    (saved / "spy.js").write_bytes(b"spy();\n")
    code, out = run(capsys, *base, "--saved", saved, "--page", page)
    assert code == 1 and "DIFFERS  js/answer_form.js" in out and "EXTRA    spy.js" in out


def _page(importmap: str, script: str, extra: str = "") -> str:
    release = vf.load_release(ROOT)
    return (f'<head><script type="importmap">{importmap}</script><script type="module" '
            f'src="/app/static/js/{script}" integrity="{vf._sri(release.scripts["js/" + script])}"></script>{extra}</head>')


def test_the_import_maps_the_app_builds_pass_and_changed_ones_do_not():
    release = vf.load_release(ROOT)
    manifest = json.loads((STATIC / "vendor/MANIFEST.json").read_text(encoding="utf-8"))
    pulse_map = pulse.pulse_import_map(manifest, vf._sri(release.scripts["js/answer_form.js"]),
                                       vf._sri(release.scripts["js/pulse_form.js"]))
    for importmap, script, is_form in ((pulse_map, "pulse_form.js", True),
                                       (unlock.unlock_import_map(), "unlock.js", False),
                                       (holder_code.page_import_map(), "holder_code.js", False)):
        found, form = vf.check_page(release, _page(importmap, script), script)
        assert [r[0] for r in found] == ["matches"] and form is is_form, found

    doc = json.loads(pulse_map)
    bad = json.loads(pulse_map)
    bad["imports"]["../vendor/hpke-core-1.10.1/esm/mod.js"] = "/app/static/js/evil.js"
    bad["integrity"]["/app/static/js/pulse_form.js"] = "sha384-AAAA"
    del bad["integrity"]["/app/static/vendor/hpke-common-1.13.0/esm/mod.js"]
    found, _ = vf.check_page(release, _page(json.dumps(bad), "pulse_form.js"), "p")
    assert {r[0] for r in found} == {"EXTRA", "DIFFERS", "MISSING"}

    for extra in ('<script>spy()</script>', '<script src="https://cdn.example/x.js"></script>',
                  '<img src="x" onerror="spy()">', '<base href="/other/">'):
        found, _ = vf.check_page(release, _page(json.dumps(doc), "pulse_form.js", extra), "p")
        assert [r[0] for r in found] == ["EXTRA"], (extra, found)


def test_release_archives_are_read_like_a_checkout(tmp_path):
    release = vf.load_release(ROOT)
    files = ["pyproject.toml"] + [vf.STATIC_IN_REPO + p for p in [*release.scripts, "vendor/MANIFEST.json"]]
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as z, tarfile.open(tmp_path / "a.tar.gz", "w:gz") as t:
        for name in files:
            z.write(ROOT / name, f"veilback-9/{name}")
            t.add(ROOT / name, f"veilback-9/{name}")
    for archive in ("a.zip", "a.tar.gz"):
        got = vf.load_release(tmp_path / archive)
        assert got.scripts == release.scripts and got.version == release.version and got.imports == release.imports


def test_bad_input_exits_1(tmp_path, capsys):
    assert run(capsys, "--release", tmp_path, "--server", "https://x.test")[0] == 1
    with pytest.raises(SystemExit) as e:
        vf.main(["--release", str(ROOT)])
    assert e.value.code == 1
