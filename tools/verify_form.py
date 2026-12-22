#!/usr/bin/env python3
"""Check that a Veilback server gives a browser the same scripts as a public release. Standard library only.

Get the release (the version your organisation announced, not one the server itself names):

    git clone --branch vX.Y.Z --depth 1 https://github.com/Expowerer/veilback.git
    or download https://github.com/Expowerer/veilback/archive/refs/tags/vX.Y.Z.zip

Then, with the answer form saved from your browser (open the form, "view page source", save it as form.html):

    python verify_form.py --server https://portal.example --release veilback --page form.html

`--release` is a checkout directory or a release archive (.zip, .tar.gz). Script files are downloaded without
sign-in. If your server asks for sign-in for them, save them from the browser into one directory, keeping the paths
after /app/static/ (js/answer_form.js, vendor/...), and give it as `--saved DIR`; a saved file is used instead of a
download. Exit code: 0 = everything matches, 1 = anything else.

The result describes what was checked at the moment of the run. A server can give this program other files than it
gives a browser (files saved from your own browser are the stronger check). This is not an outside audit.
"""
import argparse
import base64
import hashlib
import io
import json
import pathlib
import re
import sys
import tarfile
import urllib.error
import urllib.request
import zipfile
from html.parser import HTMLParser

STATIC_IN_REPO = "src/veilback/web/static/"
URL_BASE = "/app/static/"
MANIFEST_DIR = "docs/form-hashes"
SCRIPT_SUFFIXES = (".js", ".mjs")
FORM_SCRIPTS = ("js/answer_form.js", "js/pulse_form.js")  # a page running one of these is an answer form
MAX_BYTES = 5_000_000


class Release:
    """The files of a release this check needs: `scripts` (path under static/ -> bytes), version, hash manifest."""

    def __init__(self, files: dict):
        """`files`: repository-relative path -> bytes."""
        self.scripts = {p[len(STATIC_IN_REPO):]: data for p, data in files.items()
                        if p.startswith(STATIC_IN_REPO) and p.endswith(SCRIPT_SUFFIXES)}
        if "js/answer_form.js" not in self.scripts:
            raise ValueError("this is not a Veilback release: " + STATIC_IN_REPO + "js/answer_form.js is not in it")
        match = re.search(r'^version\s*=\s*"([^"]+)"', files.get("pyproject.toml", b"").decode("utf-8", "replace"), re.M)
        self.version = match.group(1) if match else "unknown"
        self.hashes = files.get(f"{MANIFEST_DIR}/v{self.version}.txt")
        vendor = json.loads(files.get(STATIC_IN_REPO + "vendor/MANIFEST.json", b'{"libs": []}'))
        self.imports = {lib["name"]: f"{URL_BASE}vendor/{lib['dir']}/esm/mod.js"
                        for lib in vendor["libs"] if lib["name"] == "@hpke/common"}


def _wanted(path: str) -> bool:
    return path == "pyproject.toml" or path.startswith((STATIC_IN_REPO, MANIFEST_DIR + "/"))


def _from_archive(names, read) -> dict:
    """Archive members (`veilback-X.Y.Z/src/...`) -> repository-relative files. Nothing is extracted to disk."""
    marker = STATIC_IN_REPO + "js/answer_form.js"
    roots = [n[:-len(marker)] for n in names if n.endswith(marker)]
    if not roots:
        return {}
    root = min(roots, key=len)
    return {n[len(root):]: read(n) for n in names if n.startswith(root) and _wanted(n[len(root):])}


def load_release(path) -> Release:
    path = pathlib.Path(path)
    if path.is_dir():
        files = {}
        for part in ("pyproject.toml", STATIC_IN_REPO, MANIFEST_DIR):
            base = path / part
            for f in ([base] if base.is_file() else base.rglob("*")):
                if f.is_file():
                    files[f.relative_to(path).as_posix()] = f.read_bytes()
    elif zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as z:
            files = _from_archive([n for n in z.namelist() if not n.endswith("/")], z.read)
    elif path.is_file() and tarfile.is_tarfile(path):
        with tarfile.open(path) as t:
            members = {m.name: m for m in t.getmembers() if m.isfile()}
            files = _from_archive(list(members), lambda n: t.extractfile(members[n]).read())
    else:
        raise ValueError(f"release not found: {path} (give a checkout directory, a .zip or a .tar.gz)")
    return Release(files)


def manifest_text(release: Release) -> bytes:
    """`sha256sum -c` format, paths from the repository root."""
    return "".join(f"{hashlib.sha256(data).hexdigest()}  {STATIC_IN_REPO}{p}\n"
                   for p, data in sorted(release.scripts.items())).encode()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # a redirect is a sign-in page, not the file


def fetch(url: str):
    """(bytes, None) or (None, why not)."""
    try:
        with urllib.request.build_opener(_NoRedirect).open(url, timeout=20) as r:
            if r.headers.get_content_type() == "text/html":
                return None, "the server sent a web page instead of the file (sign-in?): save it from the browser"
            data = r.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None, "the server does not have it (404)"
        return None, f"the server did not give it (HTTP {e.code}): sign-in needed? save it from the browser"
    except (urllib.error.URLError, OSError, ValueError) as e:
        return None, f"download failed: {e}"
    return (data, None) if len(data) <= MAX_BYTES else (None, "the file is far larger than any release file")


def saved_files(directory: pathlib.Path, release: Release):
    """(release path -> bytes, [saved script files that match no release path]). A file is matched by its path under
    the directory, or by its bare name when only one release file has that name."""
    found, extra = {}, []
    for f in sorted(directory.rglob("*")):
        if not f.is_file() or f.suffix not in SCRIPT_SUFFIXES:
            continue
        rel = f.relative_to(directory).as_posix()
        hits = [p for p in release.scripts if rel == p or rel.endswith("/" + p)]
        if not hits and "/" not in rel:
            hits = [p for p in release.scripts if p.rsplit("/", 1)[-1] == rel]
        if len(hits) == 1:
            found[hits[0]] = f.read_bytes()
        else:
            extra.append(rel)
    return found, extra


def check_files(release: Release, server: str | None, saved: dict) -> list:
    """[(status, path, note)] for every script of the release."""
    out = []
    for path, expected in sorted(release.scripts.items()):
        if path in saved:
            got, why = saved[path], None
        elif server:
            got, why = fetch(server + URL_BASE + path)
        else:
            got, why = None, "not saved and no --server given"
        if got is None:
            out.append(("MISSING", path, why))
        elif got == expected:
            out.append(("matches", path, ""))
        else:
            endings = got.replace(b"\r\n", b"\n") == expected.replace(b"\r\n", b"\n")
            out.append(("DIFFERS", path, "only the line endings differ" if endings else ""))
    return out


class _Page(HTMLParser):
    """Everything on a page that can run code."""

    def __init__(self):
        super().__init__()
        self.scripts, self.problems, self._open = [], [], None

    def handle_starttag(self, tag, attrs):
        first = {}
        for name, value in attrs:
            first.setdefault(name, value or "")  # a browser keeps the first of two equal attributes
        if tag == "base":
            self.problems.append("a <base> tag moves where scripts are loaded from")
        if any(n.startswith("on") for n in first):
            self.problems.append(f"an inline event handler on <{tag}>")
        if any(v.strip().lower().startswith("javascript:") for v in first.values()):
            self.problems.append(f"a javascript: address on <{tag}>")
        if tag == "script":
            self._open = [first, ""]
            self.scripts.append(self._open)

    def handle_data(self, data):
        if self._open is not None:
            self._open[1] += data

    def handle_endtag(self, tag):
        if tag == "script":
            self._open = None


def _sri(data: bytes) -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(data).digest()).decode()


def check_page(release: Release, html: str, name: str):
    """([(status, what, note)], is this an answer-form page). Checks the script tags and the import map of a saved
    page against the release."""
    page = _Page()
    page.feed(html)
    page.close()
    out = [("EXTRA", name, p) for p in page.problems]
    used, maps = set(), []
    for attrs, body in page.scripts:
        kind = attrs.get("type", "").strip().lower()
        if kind == "importmap":
            maps.append(body)
        elif kind in ("application/json", "application/ld+json"):
            continue
        elif "src" not in attrs:
            out.append(("EXTRA", name, "a script written inside the page"))
        else:
            src = attrs["src"]
            path = src[len(URL_BASE):] if src.startswith(URL_BASE) else None
            if path not in release.scripts:
                out.append(("EXTRA", name, f"a script that is not in the release: {src}"))
                continue
            used.add(path)
            if attrs.get("integrity") != _sri(release.scripts[path]):
                out.append(("DIFFERS", name, f"integrity value of {src} is not the release file's"))
    is_form = any(p in used for p in FORM_SCRIPTS)
    if len(maps) > 1:
        out.append(("EXTRA", name, "more than one import map"))
    if not maps:
        if is_form:
            out.append(("MISSING", name, "the answer form has no import map"))
        return out, False
    for body in maps:
        out += _check_import_map(release, body, used, name)
    if not out:
        out.append(("matches", name, "script tags and import map"))
    return out, is_form


def _check_import_map(release: Release, body: str, used: set, name: str) -> list:
    try:
        doc = json.loads(body)
        imports, integrity = dict(doc["imports"]), dict(doc["integrity"])
    except (ValueError, KeyError, TypeError):
        return [("DIFFERS", name, "the import map cannot be read")]
    out = [("EXTRA", name, f"import map section: {k}") for k in sorted(set(doc) - {"imports", "integrity"})]
    for key in sorted(set(imports) | set(release.imports)):
        if key not in release.imports:
            out.append(("EXTRA", name, f"import map redirects {key} to {imports[key]}"))
        elif imports.get(key) != release.imports[key]:
            out.append(("DIFFERS", name, f"import map sends {key} to {imports.get(key, 'nothing')}"))
    listed = set()
    for url, value in sorted(integrity.items()):
        path = url[len(URL_BASE):] if url.startswith(URL_BASE) else None
        if path not in release.scripts:
            out.append(("EXTRA", name, f"import map lists a script that is not in the release: {url}"))
            continue
        listed.add(path)
        if value != _sri(release.scripts[path]):
            out.append(("DIFFERS", name, f"import map integrity of {url} is not the release file's"))
    needed = {p for p in release.scripts if p.startswith("vendor/")} | (used - {"js/shell.js"})
    out += [("MISSING", name, f"import map has no integrity value for {p}") for p in sorted(needed - listed)]
    return out


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(1, f"{self.prog}: {message}\n")


def main(argv=None) -> int:
    ap = _Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--release", required=True, help="checkout directory or release archive of the public tag")
    ap.add_argument("--server", help="address of the portal, e.g. https://portal.example")
    ap.add_argument("--saved", help="directory with script files saved from your browser")
    ap.add_argument("--page", action="append", default=[], help="answer form page saved from your browser (repeatable)")
    ap.add_argument("--static-only", action="store_true", help="check the script files only, not the import map")
    ap.add_argument("--write-manifest", action="store_true", help="release step: write docs/form-hashes/v<version>.txt")
    args = ap.parse_args(argv)
    try:
        release = load_release(args.release)
        if args.write_manifest:
            target = pathlib.Path(args.release) / MANIFEST_DIR / f"v{release.version}.txt"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(manifest_text(release))
            print(f"written: {target}")
            return 0
        if not args.server and not args.saved:
            ap.error("give --server, --saved or both")
        server = args.server.rstrip("/").removesuffix("/app") if args.server else None
        if server and not server.startswith(("https://", "http://")):
            ap.error("--server must start with https:// or http://")
        saved, unknown = saved_files(pathlib.Path(args.saved), release) if args.saved else ({}, [])
        pages = [(p, pathlib.Path(p).read_text(encoding="utf-8-sig", errors="replace")) for p in args.page]
    except (OSError, ValueError, zipfile.BadZipFile, tarfile.TarError) as e:
        print(f"cannot check: {e}")
        return 1

    print(f"release version: {release.version} ({args.release})")
    if server and server.startswith("http://"):
        print("warning: http:// is not protected on the way; use https:// for a real server")
    results = []
    if release.hashes is None:
        print("note: this release has no hash list, so your copy of it is taken as it is")
    elif release.hashes.replace(b"\r\n", b"\n") != manifest_text(release):
        results.append(("DIFFERS", f"{MANIFEST_DIR}/v{release.version}.txt",
                        "your release copy does not match its own hash list: get it again"))
    results += check_files(release, server, saved)
    results += [("EXTRA", p, "saved file that is not in the release") for p in unknown]
    form_seen = False
    for name, html in pages:
        found, is_form = check_page(release, html, name)
        results += found
        form_seen = form_seen or is_form
    if not form_seen and not args.static_only:
        results.append(("MISSING", "answer-form import map",
                        "not checked: save the answer form from your browser and give it with --page"))

    for status, what, note in results:
        print(f"{status:8} {what}" + (f"  -- {note}" if note else ""))
    counts = {s: sum(1 for r in results if r[0] == s) for s in ("matches", "DIFFERS", "MISSING", "EXTRA")}
    print(", ".join(f"{s.lower()}: {n}" for s, n in counts.items()))
    ok = counts["matches"] == len(results)
    if ok:
        print("RESULT: everything checked matches the release, at the moment of this run. This is not an outside audit."
              + (" The import map was not checked (--static-only)." if not form_seen else ""))
    else:
        print("RESULT: NOT confirmed. See the lines above that are not 'matches'.")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
