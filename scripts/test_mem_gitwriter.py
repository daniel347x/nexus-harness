"""Targeted, temporary-repository checks for the shared memory writer."""
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oc_export_git import Repo
from memory import gitwriter
from memory.gitwriter import MemoryWriter, Queued, _paths


@pytest.fixture
def repo(tmp_path):
    value = Repo(tmp_path / "nexus-data")
    value.init()
    return value


def writer(repo, tmp_path, **kwargs):
    return MemoryWriter(repo.path, tmp_path / "state", **kwargs)


def names(repo, sha="HEAD"):
    return repo.git("diff-tree", "--no-commit-id", "--name-only", "-r", sha).splitlines()


def _mode_req(mw, *, program="[ap:31RYU5]", bar=(1,), grill="auto", message="memory · desk-modes"):
    return mw.submit(
        "mode",
        f"mode:{program}",
        {"program": program, "bar": list(bar), "grill": grill, "set_by": "test",
         "at": "2026-12-07T00:00:00Z", "message": message},
        dedupe=False,
    )


def test_busy_wait_times_out_queued_and_next_drain_commits(repo, tmp_path):
    mw = writer(repo, tmp_path)
    req = _mode_req(mw, message="memory test")
    with repo.foreground():
        with pytest.raises(Queued) as exc_info:
            mw.complete(req["id"], wait_s=0.05)
        assert exc_info.value.request_id == req["id"]
        assert not (repo.path / "memory/desk-modes.yaml").exists()
    assert gitwriter.read_request(tmp_path / "state", req["id"])["state"] == "pending"
    done = mw.complete(req["id"], wait_s=5.0)
    assert done["state"] == "done" and done["commit"] == repo.head()
    assert names(repo, done["commit"]) == ["memory/desk-modes.yaml"]


def test_exact_paths_reset_leftovers_and_memory_author(repo, tmp_path):
    repo.write("programs/leftover.md", b"not ours")
    repo.add(["programs/leftover.md"])
    repo.write("memory/not-requested.md", b"also not ours")
    mw = writer(repo, tmp_path)
    req = _mode_req(mw, message="memory test")
    done = mw.complete(req["id"])
    sha = done["commit"]
    assert names(repo, sha) == ["memory/desk-modes.yaml"]
    assert repo.git("show", "-s", "--format=%an <%ae>", sha).strip() == (
        "nexus-data memory <nexus-data@localhost>")
    assert f"Request: {req['id']}" in repo.git("show", "-s", "--format=%B", sha)
    assert not repo.staged()
    assert (repo.path / "programs/leftover.md").read_bytes() == b"not ours"
    assert not (tmp_path / "state/git-intent.json").exists()


def test_unchanged_bytes_make_no_commit(repo, tmp_path):
    mw = writer(repo, tmp_path)
    first = mw.complete(_mode_req(mw, message="first")["id"])
    assert first["commit"] == repo.head()
    second = mw.complete(_mode_req(mw, message="second")["id"])
    assert second["commit"] == "noop"
    assert repo.head() == first["commit"]
    assert not (tmp_path / "state/git-intent.json").exists()


def test_legacy_interrupted_git_intent_is_recovered_before_next_commit(repo, tmp_path):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    repo.write("memory/lost.md", b"kept")
    (state / "git-intent.json").write_text(json.dumps({
        "paths": ["memory/lost.md"], "message": "lost message", "at": 0,
    }))
    repo.write("programs/staged.md", b"not recovery")
    repo.add(["programs/staged.md"])
    mw = writer(repo, tmp_path)
    done = mw.complete(_mode_req(mw, message="next message")["id"])
    sha = done["commit"]
    assert names(repo, sha) == ["memory/desk-modes.yaml"]
    recovered = repo.git("rev-parse", "HEAD^").strip()
    assert names(repo, recovered) == ["memory/lost.md"]
    assert repo.git("show", "-s", "--format=%s", recovered).strip() == "memory · recovered · 1 files"
    assert repo.git("show", "-s", "--format=%an", recovered).strip() == "nexus-data memory"
    assert not (state / "git-intent.json").exists()


def test_legacy_recovery_skips_deleted_paths_and_handles_already_committed_intent(repo, tmp_path):
    mw = writer(repo, tmp_path)
    first = mw.complete(_mode_req(mw, message="first")["id"])
    sha = first["commit"]
    state = tmp_path / "state"
    (state / "git-intent.json").write_text(json.dumps({
        "paths": ["memory/desk-modes.yaml", "memory/missing.md"], "message": "interrupted", "at": 0}))
    second = mw.complete(_mode_req(mw, message="next")["id"])
    assert second["commit"] == "noop"
    assert repo.head() == sha
    assert not (state / "git-intent.json").exists()


@pytest.mark.parametrize("path", ["programs/a.md", "../outside", "/tmp/outside", "memory/../../outside"])
def test_only_memory_and_root_readme(repo, tmp_path, path):
    with pytest.raises(ValueError, match="memory path required"):
        _paths(repo, {path: b"no"})


def test_root_readme_is_permitted(repo, tmp_path):
    assert _paths(repo, {"README.md": b"updated root line"}) == ["README.md"]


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
