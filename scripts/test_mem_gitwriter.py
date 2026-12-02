"""Targeted, temporary-repository checks for the shared memory writer."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc_export_git import Busy, Repo
from memory.gitwriter import MemoryWriter


@pytest.fixture
def repo(tmp_path):
    value = Repo(tmp_path / "nexus-data")
    value.init()
    return value


def writer(repo, tmp_path, **kwargs):
    return MemoryWriter(repo.path, tmp_path / "state", **kwargs)


def names(repo, sha="HEAD"):
    return repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines()


def test_polling_times_out_and_unlocks(repo, tmp_path):
    tick = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        tick[0] += seconds

    repo.lock()
    try:
        with pytest.raises(Busy, match="nexus-data busy: 5 s"):
            writer(repo, tmp_path, sleep=sleep, clock=lambda: tick[0]).commit(
                {"memory/a.md": b"a"}, "memory test", lock_wait_s=5)
    finally:
        repo.unlock()
    assert sleeps == [2, 2, 1]
    assert not (repo.path / "memory/a.md").exists()


def test_polling_acquires_when_export_releases(repo, tmp_path):
    tick = [0.0]
    sleeps = []
    repo.lock()

    def sleep(seconds):
        sleeps.append(seconds)
        tick[0] += seconds
        repo.unlock()

    sha = writer(repo, tmp_path, sleep=sleep, clock=lambda: tick[0]).commit(
        {"memory/a.md": b"a"}, "memory test", lock_wait_s=5)
    assert sha == repo.head()
    assert sleeps == [2]


def test_exact_paths_reset_leftovers_and_memory_author(repo, tmp_path):
    repo.write("programs/leftover.md", b"not ours")
    repo.add(["programs/leftover.md"])
    repo.write("memory/not-requested.md", b"also not ours")
    sha = writer(repo, tmp_path).commit({"memory/a.md": b"ours"}, "memory test")
    assert names(repo, sha) == ["memory/a.md"]
    assert repo.git("show", "-s", "--format=%an <%ae>", sha).strip() == (
        "nexus-data memory <nexus-data@localhost>")
    assert not repo.staged()
    assert (repo.path / "programs/leftover.md").read_bytes() == b"not ours"
    assert not (tmp_path / "state/git-intent.json").exists()


def test_unchanged_bytes_make_no_commit(repo, tmp_path):
    value = writer(repo, tmp_path)
    first = value.commit({"memory/a.md": b"same"}, "first")
    assert value.commit({"memory/a.md": b"same"}, "second") is None
    assert repo.head() == first
    assert not (tmp_path / "state/git-intent.json").exists()
    assert value.commit({}, "empty") is None


def test_interrupted_write_is_recovered_before_next_commit(repo, tmp_path, monkeypatch):
    value = writer(repo, tmp_path)
    original = Repo.add

    def crash(self, paths):
        original(self, paths)
        raise RuntimeError("simulated crash after staging")

    with monkeypatch.context() as patch:
        patch.setattr(Repo, "add", crash)
        with pytest.raises(RuntimeError, match="simulated crash"):
            value.commit({"memory/lost.md": b"kept"}, "lost message")
    intent = tmp_path / "state/git-intent.json"
    record = json.loads(intent.read_text())
    assert record["paths"] == ["memory/lost.md"]
    assert record["message"] == "lost message"
    assert isinstance(record["at"], int)
    assert not repo.staged()
    repo.write("programs/staged.md", b"not recovery")
    repo.add(["programs/staged.md"])
    sha = value.commit({"memory/next.md": b"next"}, "next message")
    assert names(repo, sha) == ["memory/next.md"]
    recovered = repo.git("rev-parse", "HEAD^").strip()
    assert names(repo, recovered) == ["memory/lost.md"]
    assert repo.git("show", "-s", "--format=%s", recovered).strip() == "memory · recovered · 1 files"
    assert repo.git("show", "-s", "--format=%an", recovered).strip() == "nexus-data memory"
    assert not intent.exists()


def test_recovery_skips_deleted_paths_and_handles_already_committed_intent(repo, tmp_path):
    value = writer(repo, tmp_path)
    sha = value.commit({"memory/a.md": b"a"}, "first")
    state = tmp_path / "state"
    (state / "git-intent.json").write_text(json.dumps({
        "paths": ["memory/a.md", "memory/missing.md"], "message": "interrupted", "at": 0}))
    assert value.commit({"memory/a.md": b"a"}, "next") is None
    assert repo.head() == sha
    assert not (state / "git-intent.json").exists()


@pytest.mark.parametrize("path", ["programs/a.md", "../outside", "/tmp/outside", "memory/../../outside"])
def test_only_memory_and_root_readme(repo, tmp_path, path):
    with pytest.raises(ValueError, match="memory path required"):
        writer(repo, tmp_path).commit({path: b"no"}, "not written")


def test_root_readme_is_permitted(repo, tmp_path):
    sha = writer(repo, tmp_path).commit({"README.md": b"updated root line"}, "memory · README")
    assert names(repo, sha) == ["README.md"]
