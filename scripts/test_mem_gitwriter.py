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


def _seed_req(mw, *, message="memory · README"):
    return mw.submit(
        "seed",
        "seed:readme",
        {"part": "readme", "message": message},
        dedupe=False,
    )


def test_busy_wait_times_out_queued_and_next_drain_commits(repo, tmp_path):
    mw = writer(repo, tmp_path)
    req = _seed_req(mw, message="memory test")
    with repo.foreground():
        with pytest.raises(Queued) as exc_info:
            mw.complete(req["id"], wait=False)
        assert exc_info.value.request_id == req["id"]
        assert not (repo.path / "memory/README.md").exists()
    assert gitwriter.read_request(tmp_path / "state", req["id"])["state"] == "pending"
    done = mw.complete(req["id"], wait=True)
    assert done["state"] == "done" and done["commit"] == repo.head()
    assert names(repo, done["commit"]) == ["memory/README.md"]


def test_exact_paths_reset_leftovers_and_memory_author(repo, tmp_path):
    repo.write("programs/leftover.md", b"not ours")
    repo.add(["programs/leftover.md"])
    repo.write("memory/not-requested.md", b"also not ours")
    mw = writer(repo, tmp_path)
    req = _seed_req(mw, message="memory test")
    done = mw.complete(req["id"])
    sha = done["commit"]
    assert names(repo, sha) == ["memory/README.md"]
    assert repo.git("show", "-s", "--format=%an <%ae>", sha).strip() == (
        "nexus-data memory <nexus-data@localhost>")
    assert f"Request: {req['id']}" in repo.git("show", "-s", "--format=%B", sha)
    assert not repo.staged()
    assert (repo.path / "programs/leftover.md").read_bytes() == b"not ours"


def test_unchanged_bytes_make_no_commit(repo, tmp_path):
    mw = writer(repo, tmp_path)
    first = mw.complete(_seed_req(mw, message="first")["id"])
    assert first["commit"] == repo.head()
    second = mw.complete(_seed_req(mw, message="second")["id"])
    assert second["commit"] == "noop"
    assert repo.head() == first["commit"]


@pytest.mark.parametrize("path", ["programs/a.md", "../outside", "/tmp/outside", "memory/../../outside"])
def test_only_memory_and_root_readme(repo, tmp_path, path):
    with pytest.raises(ValueError, match="memory path required"):
        _paths(repo, {path: b"no"})


def test_root_readme_is_permitted(repo, tmp_path):
    assert _paths(repo, {"README.md": b"updated root line"}) == ["README.md"]


def _done_request(state, name, rec):
    folder = gitwriter.done_dir(state)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(json.dumps(rec), encoding="utf-8")
    return path


def test_corrupt_request_json_is_loudly_unreadable(tmp_path):
    state = tmp_path / "state"
    path = _done_request(state, "000000000001-bad.json",
                         {"id": "bad", "seq": 1, "state": "pending", "created_at": 1})
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(gitwriter.RequestUnreadableError, match="request_unreadable"):
        gitwriter.read_request(state, "bad")


def test_prune_done_requests_uses_recorded_timestamps_only(tmp_path):
    state = tmp_path / "state"
    now = 1_800_000_000.0
    old_ms = int((now - 2 * 86_400) * 1000)
    very_old_ms = int((now - 8 * 86_400) * 1000)
    new_ms = int((now - 60) * 1000)
    _done_request(state, "000000000001-a.json", {"id": "a", "seq": 1, "state": "done", "finished_at": old_ms})
    _done_request(state, "000000000002-b.json", {"id": "b", "seq": 2, "state": "done", "finished_at": new_ms})
    _done_request(state, "000000000003-c.json", {"id": "c", "seq": 3, "state": "failed", "created_at": very_old_ms})
    _done_request(state, "000000000004-d.json", {"id": "d", "seq": 4, "state": "failed", "created_at": new_ms})
    _done_request(state, "000000000005-e.json", {"id": "e", "seq": 5, "state": "done"})
    result = gitwriter.prune_done_requests(state, now=now)
    assert result["pruned_done"] == 1 and result["pruned_failed"] == 1
    assert [Path(path).name for path in result["missing_timestamp"]] == ["000000000005-e.json"]
    assert result["unlink_errors"] == []
    assert sorted(path.name for path in gitwriter.done_dir(state).iterdir()) == [
        "000000000002-b.json", "000000000004-d.json", "000000000005-e.json"]


# --- memory seats (C2 rebuild): every launch goes through the U2-P5 dispatcher seam.

from memory import seats


def test_start_seat_dispatches_through_u2_p5_with_declared_row(tmp_path):
    agents = tmp_path / "agents/memory"
    agents.mkdir(parents=True)
    (agents / "desk.md").write_text("You are the memory seat.\n")
    calls, policy = [], []

    def dispatch(**kwargs):
        calls.append(kwargs)
        return {"session": "ses_desk", "message_id": "msg_1", "key": "memory:desk:fixture"}

    receipt = seats.start_seat(
        "desk", tmp_path / "run", "Read this batch.",
        model="provider/model", repo_root=tmp_path,
        resolve_backend=lambda target: "opencode",
        check_policy=lambda **kwargs: policy.append(kwargs),
        dispatch=dispatch,
    )
    assert receipt == {"execution_id": "ses_desk", "session": "ses_desk",
                       "message_id": "msg_1", "key": "memory:desk:fixture",
                       "deduped": False, "engine": "opencode"}
    assert policy == [{"backend": "opencode", "row": "MGR_TOOL.desk", "launcher": "memory.desk"}]
    sent = calls[0]
    assert sent["engine"] == "opencode" and sent["row"] == "MGR_TOOL.desk" and sent["role"] == "worker"
    assert sent["agent"] is None and sent["cwd"] == str(tmp_path / "run")
    assert sent["target"] == 0.65 and sent["no_wait"] is True and sent["host"] is None
    assert sent["body"]("ses_desk") == "You are the desk (session ses_desk).\n\nRead this batch."
    assert sent["system_prompt"].startswith("This is a memory seat, not an ordinary quick worker.")
    assert "You are the memory seat." in sent["system_prompt"]
    assert "no Workflowy reporting socket is required" in sent["system_prompt"]


def test_start_seat_proxy_uses_declared_row_and_admits_neon(tmp_path):
    """Proxy seats use the Desk row and launch on Neon through the declared policy."""
    agents = tmp_path / "agents/memory"
    agents.mkdir(parents=True)
    (agents / "proxy.md").write_text("You are the proxy seat.\n", encoding="utf-8")
    seen = []
    receipt = seats.start_seat(
        "proxy", tmp_path / "run", "First message.",
        model="openai/gpt-5", repo_root=tmp_path,
        resolve_backend=lambda target: "opencode",
        check_policy=lambda **kwargs: seen.append(kwargs),
        dispatch=lambda **kwargs: {"session": "ses_proxy"},
    )
    assert receipt["session"] == "ses_proxy" and receipt["engine"] == "opencode"
    assert seen == [{"backend": "opencode", "row": "MGR_TOOL.desk", "launcher": "memory.proxy"}]
    neon_launches = []
    neon_receipt = seats.start_seat(
        "proxy", tmp_path / "run", "First message.",
        model="google/gemini-4-neon", agent="quick-neon-xhigh", repo_root=tmp_path,
        resolve_backend=lambda target: "antigravity",
        dispatch=lambda **kwargs: (neon_launches.append(kwargs), {"session": "ses_proxy_neon"})[1],
    )
    assert neon_receipt["session"] == "ses_proxy_neon" and neon_receipt["engine"] == "antigravity"
    assert neon_launches[0]["row"] == "MGR_TOOL.desk" and neon_launches[0]["engine"] == "antigravity"


def test_start_seat_propagates_dispatch_failure(tmp_path):
    class FakeSeatError(RuntimeError):
        pass

    def fail(**kwargs):
        raise FakeSeatError("quota refused")

    with pytest.raises(FakeSeatError, match="quota refused"):
        seats.start_seat("claim-writer", tmp_path / "run", "First message.",
                         model="provider/model", repo_root=tmp_path,
                         system_prompt="Seat prompt.",
                         resolve_backend=lambda target: "opencode",
                         check_policy=lambda **kwargs: None, dispatch=fail)
