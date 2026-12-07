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


# seats
from memory import seats


@pytest.mark.parametrize("kind", ["desk", "proxy", "claim-writer"])
def test_start_seat_composes_live_prompt_labels_role_and_id(tmp_path, kind):
    from claude_headless.context import RUNTIME

    agents = tmp_path / "repo/agents/memory"
    agents.mkdir(parents=True)
    agent = agents / f"{kind}.md"
    agent.write_text("You are the memory seat.\n")
    calls = []
    choices = []
    receipt = {"execution_id": "cc-test", "generation": 1, "message_uuid": "message",
               "acknowledged": True, "receipt": {"accepted": True}}

    def start(**kwargs):
        calls.append(kwargs)
        return receipt

    def choice(**kwargs):
        choices.append(kwargs)
        return {"model": "claude-opus-5-5", "effort": "high"}

    kwargs = dict(model="anthropic/claude-opus-5-5", effort="high", context_target=0.6,
                  extra_labels={"run": "DK-20261202-111800", "desk": "Desk-014"},
                  repo_root=tmp_path / "repo", start=start,
                  new_execution_id=lambda: "cc-test", launch_choice=choice)
    result = seats.start_seat(kind, tmp_path / "run", "Read this batch.", **kwargs)
    assert result is receipt
    assert choices == [{"model": "anthropic/claude-opus-5-5", "variant": "high"}]
    assert calls == [{
        "model": "claude-opus-5-5", "effort": "high",
        "system_prompt": "You are the memory seat.\n\n\n---\n\n" + RUNTIME,
        "prompt": f"You are the {kind} (session cc-test).\n\nRead this batch.",
        "role": "worker", "cwd": str(tmp_path / "run"), "execution_id": "cc-test",
        "context_target": 0.6,
        "labels": {"kind": kind, "memory_role": kind, "run": "DK-20261202-111800", "desk": "Desk-014"},
    }]
    agent.write_text("Updated at call time.")
    seats.start_seat(kind, tmp_path / "run", lambda eid: f"Use --parent-seat {eid}.", **kwargs)
    assert calls[-1]["system_prompt"] == "Updated at call time.\n\n---\n\n" + RUNTIME
    assert "Use --parent-seat cc-test." in calls[-1]["prompt"]
    assert "cc-test" not in calls[-1]["system_prompt"]
    assert "message_uuid" not in calls[-1]
    seats.start_seat(kind, tmp_path / "run", "Pinned first input.", message_uuid="11111111-2222-4333-8444-555555555555",
                     **kwargs)
    assert calls[-1]["message_uuid"] == "11111111-2222-4333-8444-555555555555"


def test_start_seat_propagates_start_failure(tmp_path):
    class FakeSeatError(RuntimeError):
        pass

    agent = tmp_path / "agents/memory/desk.md"
    agent.parent.mkdir(parents=True)
    agent.write_text("Desk prompt.")

    def fail(**kwargs):
        raise FakeSeatError("quota refused")

    with pytest.raises(FakeSeatError, match="quota refused"):
        seats.start_seat("desk", tmp_path / "run", "First message.",
                         model="anthropic/claude-opus-5-5", effort="xhigh", context_target=0.6,
                         repo_root=tmp_path, start=fail, new_execution_id=lambda: "cc-failed",
                         launch_choice=lambda **kw: {"model": "claude-opus-5-5", "effort": "xhigh"})


@pytest.mark.parametrize(("who", "record", "expected"), [
    ({"conversation": None, "kind": "unknown"}, None, "terminal"),
    ({"conversation": "cc-manager", "kind": "manager", "backend": "claude"}, None, "manager"),
    ({"conversation": "ses_manager", "kind": "manager", "backend": "opencode"}, None, "manager"),
    ({"conversation": "cc-desk", "kind": "worker", "backend": "claude"},
     {"labels": {"kind": "desk", "run": "DK-example"}}, "desk"),
    ({"conversation": "cc-proxy", "kind": "worker", "backend": "claude"},
     {"labels": {"kind": "proxy"}}, "proxy"),
    ({"conversation": "cc-writer", "kind": "worker", "backend": "claude"},
     {"labels": {"kind": "claim-writer"}}, "claim-writer"),
    ({"conversation": "cc-other", "kind": "worker", "backend": "claude"},
     {"labels": {"kind": "future-kind"}}, "future-kind"),
    ({"conversation": "cc-missing", "kind": "worker", "backend": "claude"}, None, "other"),
    ({"conversation": "cc-unlabelled", "kind": "worker", "backend": "claude"}, {}, "other"),
    ({"conversation": "ses_worker", "kind": "worker", "backend": "opencode"},
     {"labels": {"kind": "desk"}}, "other"),
])
def test_caller_categories_and_run_label(who, record, expected):
    reads = []

    def read(backend, cid):
        reads.append((backend, cid))
        return record

    kwargs = {"identity_reader": lambda: who, "record_reader": read}
    details = seats.caller_details(**kwargs)
    assert details["category"] == expected
    assert details["identity"] is who
    assert details["run"] == ("DK-example" if expected == "desk" else None)
    assert seats.caller_category(**kwargs) == expected
    if who.get("conversation") and who.get("kind") != "manager" and who.get("backend") == "claude":
        assert reads == [("claude", who["conversation"])] * 2
    else:
        assert reads == []
