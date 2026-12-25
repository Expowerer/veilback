"""The push check of tools/release_history.py: main holds one commit per release (RELEASING.md)."""
import importlib.util
import subprocess
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("release_history", Path(__file__).parents[1] / "tools" / "release_history.py")
rh = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(rh)
NONE = "0" * 40


@pytest.fixture
def commit(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                              cwd=tmp_path, check=True, capture_output=True, text=True).stdout.strip()

    def make(version, subject):
        (tmp_path / "pyproject.toml").write_text(f'version = "{version}"\n')
        git("add", ".")
        git("commit", "-q", "--allow-empty", "-m", subject)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ALLOW_HISTORY_REWRITE", raising=False)
    return make


def line(new, ref="refs/heads/main", old=NONE):
    return [f"x {new} {ref} {old}"]


def test_one_commit_per_release_passes(commit):
    first = commit("1.0.0", "Release 1.0.0")
    second = commit("1.0.1", "Release 1.0.1: fixes")
    assert rh.push(line(second, old=first) + line(second, "refs/tags/v1.0.1")) == []


def test_work_commits_branches_and_moved_tags_are_refused(commit):
    first = commit("1.0.0", "Release 1.0.0")
    assert rh.push(line(first, "refs/heads/feature"))
    assert rh.push(line(first, "refs/tags/v1.0.1"))
    assert rh.push(line(NONE, old=first))
    assert rh.push(line(commit("1.0.0", "Fix a typo"), old=first))
    assert rh.push(line(commit("1.0.0", "Release 1.0.0"), old=first))
    assert rh.push(line(commit("1.0.1", "Release 1.0.2"), old=first))


def test_published_history_is_replaced_only_on_purpose(commit, monkeypatch):
    first = commit("1.0.0", "Release 1.0.0")
    second = commit("1.0.1", "Release 1.0.1")
    assert rh.push(line(first, old=second))
    monkeypatch.setenv("ALLOW_HISTORY_REWRITE", "1")
    assert rh.push(line(first, old=second)) == []
