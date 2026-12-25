"""The public history is one commit per release.

    release_history.py make X.Y.Z <branch>   # prints one commit after main with the files of <branch>
    release_history.py push <remote>         # git pre-push hook (reads the ref list on stdin)

A commit on main has one parent (the first has none), a subject "Release X.Y.Z[: text]", a version above the previous one
that equals pyproject.toml, and only main and the vX.Y.Z tags are pushed. Rewriting pushed history needs
ALLOW_HISTORY_REWRITE=1 in the environment.
"""
import os
import re
import subprocess
import sys

ZERO = re.compile(r"0+\Z")
SUBJECT = re.compile(r"Release (\d+)\.(\d+)\.(\d+)(?::|\Z)")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def problems(tip: str) -> list[str]:
    """Why the history that ends at `tip` is not one commit per release (empty = fine)."""
    out, last = [], (-1, -1, -1)
    for line in git("log", "--reverse", "--topo-order", "--format=%H%x09%P%x09%s", tip).splitlines():
        sha, parents, subject = line.split("\t", 2)
        found = SUBJECT.match(subject)
        if len(parents.split()) > 1 or not found:
            out.append(f"{sha[:7]} is not one release commit: {subject[:60]}")
            continue
        version = tuple(int(n) for n in found.groups())
        text = ".".join(found.groups())
        if version <= last:
            out.append(f"{sha[:7]}: {text} does not come after the previous release")
        if not re.search(rf'^version = "{re.escape(text)}"', git("show", f"{sha}:pyproject.toml"), re.M):
            out.append(f"{sha[:7]}: pyproject.toml does not say {text}")
        last = version
    return out


def is_ancestor(old: str, new: str) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", old, new], capture_output=True).returncode == 0


def push(lines) -> list[str]:
    out = []
    rewrite = os.environ.get("ALLOW_HISTORY_REWRITE") == "1"
    for line in lines:
        _, new, ref, old = line.split()
        if ZERO.match(new):
            out += [] if rewrite else [f"{ref}: deleting needs ALLOW_HISTORY_REWRITE=1"]
            continue
        tag = re.fullmatch(r"refs/tags/v(\d+\.\d+\.\d+)", ref)
        if ref != "refs/heads/main" and not tag:
            out.append(f"{ref}: only main and vX.Y.Z tags are pushed; working branches stay local")
            continue
        out += problems(new)
        if tag and not re.match(rf"Release {re.escape(tag[1])}(:|\Z)", git("log", "-1", "--format=%s", new)):
            out.append(f"{ref} does not point at the commit of that release")
        if not ZERO.match(old) and not rewrite and (tag or not is_ancestor(old, new)):
            out.append(f"{ref} would replace what is already published")
    return out


def make(version: str, branch: str) -> str:
    """The release commit (not on any branch yet); `git merge --ff-only <sha>` on main takes it."""
    commit = git("commit-tree", f"{branch}^{{tree}}", "-p", git("rev-parse", "main"), "-m", f"Release {version}")
    bad = problems(commit)
    if bad:
        sys.exit("\n".join(bad))
    return commit


if __name__ == "__main__":
    if sys.argv[1:2] == ["make"] and len(sys.argv) == 4:
        print(make(sys.argv[2], sys.argv[3]))
    elif sys.argv[1:2] == ["push"]:
        found = push(sys.stdin.read().splitlines())
        if found:
            sys.exit("push refused, the public history is one commit per release:\n  " + "\n  ".join(dict.fromkeys(found)))
    else:
        sys.exit(__doc__)
