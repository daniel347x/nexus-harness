"""Unit 4 4g tests for rebuilt scripts/oc_map_refresh.py (11-s11:82,107,179).

All tests run strictly offline against tmp_path git repos, tmp_path mark directories,
Store.open(tmp_path / ...), and injected fake Workflowy clients — zero live daemon,
zero live ~/.local/state writes, zero real sleeps.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS_DIR))

import oc_map_refresh as mod  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
from workflowy_invocation import OutcomeUnknown  # noqa: E402

ROOT_UUID = "25a49a99-1dbc-4f66-9cd3-d8a9f60ec976"
JOB_ID = "carto-refresh-folder-a1b2c3d4"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _make_repo(tmp_path: Path) -> tuple[Path, str, str]:
    """Create a real 2-commit tmp_path git repo on branch 'main', returning (repo, c1, c2)."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "app.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "initial")
    c1 = _git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("def alpha():\n    return 2\n", encoding="utf-8")
    _git(repo, "add", "app.py")
    _git(repo, "commit", "-m", "change app")
    c2 = _git(repo, "rev-parse", "HEAD")
    return repo, c1, c2


def _write_initial_mark(mark_dir: Path, root: str, commit: str) -> Path:
    mark_dir.mkdir(parents=True, exist_ok=True)
    path = mark_dir / f"{root}.json"
    path.write_text(
        json.dumps({"at": "2026-12-15T00:00:00Z", "ok": True, "refreshed_through": commit, "mode": "folder"}) + "\n",
        encoding="utf-8",
    )
    return path


def _make_args(
    node: str = ROOT_UUID,
    *,
    repo_path: str | None = None,
    no_probe: bool = False,
    expect_symbol: str | None = None,
    timeout: int = 120,
    poll: int = 5,
    dry_run: bool = False,
    no_notify: bool = True,
) -> argparse.Namespace:
    return argparse.Namespace(
        node=node,
        mode="folder",
        repo_path=repo_path,
        no_probe=no_probe,
        expect_symbol=expect_symbol,
        timeout=timeout,
        poll=poll,
        dry_run=dry_run,
        no_notify=no_notify,
    )


class FakeWorkflowy:
    """In-memory Workflowy client matching oc_common.WorkflowyHTTP's async interface."""

    def __init__(
        self,
        *,
        repo: Path,
        launch_reply: Any = None,
        status_replies: list[dict[str, Any]] | None = None,
        resolve_replies: list[dict[str, Any]] | None = None,
    ) -> None:
        self.repo = repo
        self.launch_reply = launch_reply
        self.status_replies = list(status_replies or [])
        self.resolve_replies = list(resolve_replies or [])
        self.calls: list[tuple[str, str, dict[str, Any], str | None]] = []

    async def __aenter__(self) -> "FakeWorkflowy":
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def read_note_text(self, handle: str) -> str:
        self.calls.append(("node", "read", {"node_handle": handle}, None))
        return f"Root: {self.repo}\n"

    async def call(
        self,
        family: str,
        verb: str,
        params: dict[str, Any] | None = None,
        *,
        invocation_id: str | None = None,
    ) -> str:
        payload = dict(params or {})
        self.calls.append((family, verb, payload, invocation_id))
        if (family, verb) == ("node", "resolve"):
            return json.dumps({"uuid": ROOT_UUID, "short": ROOT_UUID[:8], "ap_id": "no anchor point available"})
        if (family, verb) == ("beacon", "map.refresh"):
            if isinstance(self.launch_reply, BaseException):
                raise self.launch_reply
            if isinstance(self.launch_reply, str):
                return self.launch_reply
            return json.dumps(self.launch_reply)
        if (family, verb) == ("system", "job.status"):
            reply = self.status_replies.pop(0) if len(self.status_replies) > 1 else self.status_replies[0]
            return json.dumps(reply)
        if (family, verb) == ("beacon", "resolve"):
            reply = self.resolve_replies.pop(0) if len(self.resolve_replies) > 1 else self.resolve_replies[0]
            return json.dumps(reply)
        raise AssertionError(f"unexpected call: {(family, verb, payload)}")


def _make_fake_clock(start: float = 1000.0):
    now = [start]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    async def sleep(sec: float) -> None:
        sleeps.append(sec)
        now[0] += sec

    return clock, sleep, sleeps


def _seed_session(store: Store, sid: str) -> dict[str, str]:
    secret = f"secret-{sid}"
    bhash = hashlib.sha256(secret.encode("utf-8")).hexdigest()
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                generation, boot_id, binding_sha256, run_dir,
                seat, seat_number, holds_seat, covered_seq,
                started_at, close_requested_at, program_kind, close_on_done
            ) VALUES (?, 'claude', NULL, NULL, NULL, 'conductor', 1, 'boot-1', ?, '/tmp/r',
                      NULL, NULL, 0, 0, 1000.0, NULL, 'freestanding', 0)""",
            (sid, bhash),
        )
    return {
        "CC_CONTEXT_EXECUTION_ID": sid,
        "CC_CONTEXT_GENERATION": "1",
        "CC_CONTEXT_BINDING": secret,
    }


@pytest.mark.parametrize(
    "launch_reply",
    [
        OutcomeUnknown("nxi1-00000000-0000-4000-8000-000000000001", "transport dropped after POST"),
        "not json at all",
        {"success": True, "status": "running"},  # missing explicit job_id
        {"success": False, "error": {"code": "transport_lost", "outcome": "unknown"}},
    ],
)
def test_unknown_launch_exits_unknown_mark_unchanged(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    launch_reply: Any,
) -> None:
    repo, c1, _c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)
    before = mark_path.read_text(encoding="utf-8")
    wf = FakeWorkflowy(repo=repo, launch_reply=launch_reply)
    clock, sleep, sleeps = _make_fake_clock()

    rc = asyncio.run(
        mod.main(
            _make_args(no_probe=True, expect_symbol="alpha"),
            wf_factory=lambda: wf,
            mark_dir=mark_dir,
            clock=clock,
            sleep=sleep,
        )
    )
    err = capsys.readouterr().err
    assert rc == mod.EXIT_UNKNOWN == 6
    assert "not known" in err.lower()
    assert "do not re-fire" in err.lower()
    assert mark_path.read_text(encoding="utf-8") == before
    assert sleeps == []
    # Launched once only; never adopts another job or re-fires.
    assert [verb for _, verb, _, _ in wf.calls if verb == "map.refresh"] == ["map.refresh"]
    assert [verb for _, verb, _, _ in wf.calls if verb == "job.status"] == []


def test_cooldown_active_fails_immediately_no_sleep(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, c1, _c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)
    before = mark_path.read_text(encoding="utf-8")
    probe_file = repo / mod.PROBE_NAME
    probe_file.write_text("# original probe\n", encoding="utf-8")

    wf = FakeWorkflowy(
        repo=repo,
        launch_reply={
            "success": False,
            "error": {"code": "cooldown_active", "message": "cooldown active", "retry_after": 120},
        },
    )
    clock, sleep, sleeps = _make_fake_clock()

    rc = asyncio.run(
        mod.main(
            _make_args(),
            wf_factory=lambda: wf,
            mark_dir=mark_dir,
            clock=clock,
            sleep=sleep,
        )
    )
    err = capsys.readouterr().err
    assert rc == mod.EXIT_REFUSED == 3
    assert "cooldown_active" in err
    assert sleeps == []
    assert mark_path.read_text(encoding="utf-8") == before
    assert probe_file.read_text(encoding="utf-8") == "# original probe\n"
    assert [verb for _, verb, _, _ in wf.calls if verb == "map.refresh"] == ["map.refresh"]


def test_read_mark_refuses_corrupt_json(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    assert mod._read_mark(missing) is None

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(mod.MarkError, match="mark_corrupt_json"):
        mod._read_mark(corrupt)

    non_dict = tmp_path / "list.json"
    non_dict.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(mod.MarkError, match="mark_corrupt_json"):
        mod._read_mark(non_dict)


def test_read_mark_refuses_non_enoent_oserror(tmp_path: Path) -> None:
    directory = tmp_path / "is_a_dir.json"
    directory.mkdir()
    with pytest.raises(mod.MarkError, match="mark_unreadable"):
        mod._read_mark(directory)


def test_write_mark_requires_completed_not_warnings_and_sentinel(tmp_path: Path) -> None:
    repo, c1, c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)
    before = mark_path.read_text(encoding="utf-8")

    with pytest.raises(mod.MarkError, match="completed_with_warnings"):
        mod._write_mark(
            mark_path,
            repo,
            c2,
            "folder",
            status="completed_with_warnings",
            sentinel_resolved=True,
        )
    assert mark_path.read_text(encoding="utf-8") == before

    with pytest.raises(mod.MarkError, match="sentinel"):
        mod._write_mark(
            mark_path,
            repo,
            c2,
            "folder",
            status="completed",
            sentinel_resolved=False,
        )
    assert mark_path.read_text(encoding="utf-8") == before

    record = mod._write_mark(
        mark_path,
        repo,
        c2,
        "folder",
        status="completed",
        sentinel_resolved=True,
    )
    assert record["refreshed_through"] == c2
    assert json.loads(mark_path.read_text(encoding="utf-8"))["refreshed_through"] == c2


def test_completed_with_warnings_leaves_mark_unchanged_exits_7(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, c1, _c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)
    before = mark_path.read_text(encoding="utf-8")

    wf = FakeWorkflowy(
        repo=repo,
        launch_reply={"success": True, "job_id": JOB_ID, "status": "running"},
        status_replies=[
            {
                "status": "completed_with_warnings",
                "warnings": ["beacon block_not_mapped in scripts/foo.py"],
                "result_summary": {"files_refreshed": 2},
            }
        ],
        resolve_replies=[{"success": True, "match_count": 1}],
    )
    clock, sleep, _sleeps = _make_fake_clock()

    rc = asyncio.run(
        mod.main(
            _make_args(no_probe=True, expect_symbol="alpha"),
            wf_factory=lambda: wf,
            mark_dir=mark_dir,
            clock=clock,
            sleep=sleep,
        )
    )
    captured = capsys.readouterr()
    assert rc == mod.EXIT_WARNINGS == 7
    assert "beacon block_not_mapped in scripts/foo.py" in captured.out
    assert mark_path.read_text(encoding="utf-8") == before
    assert [verb for _, verb, _, _ in wf.calls if verb == "resolve" and _ == "beacon"] == []


def test_completion_notice_uses_exact_root_job_key(tmp_path: Path) -> None:
    repo, c1, c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)

    store = Store.open(tmp_path / "map_refresh_notice.sqlite3", create=True)
    state_schema.ensure(store)
    try:
        caller_env = _seed_session(store, "cc-conductor-99")
        wf = FakeWorkflowy(
            repo=repo,
            launch_reply={"success": True, "job_id": JOB_ID, "status": "running"},
            status_replies=[{"status": "completed", "result_summary": {"files_refreshed": 1}, "warnings": []}],
            resolve_replies=[{"success": True, "match_count": 1}],
        )
        clock, sleep, _sleeps = _make_fake_clock()

        rc = asyncio.run(
            mod.main(
                _make_args(no_probe=True, expect_symbol="alpha", no_notify=False),
                wf_factory=lambda: wf,
                mark_dir=mark_dir,
                store=store,
                env=caller_env,
                clock=clock,
                sleep=sleep,
            )
        )
        assert rc == 0
        assert json.loads(mark_path.read_text(encoding="utf-8"))["refreshed_through"] == c2

        expected_key = f"map-refresh:{ROOT_UUID}:{JOB_ID}"
        hit = Room.over(store).message_by_key(expected_key)
        assert hit["ok"] is True
        row = hit["data"]
        assert row["key"] == expected_key
        assert row["kind"] == "notice"
        assert row["sender"] == "cc-conductor-99"
        assert row["to"] == "cc-conductor-99"
        assert row["delivery"] == "steer"
        assert row["wake"] == "now"
        assert JOB_ID in (row["body"] or "")
    finally:
        store.close()


def test_observation_budget_expired_exits_timeout_mark_unchanged_no_running_claim(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, c1, _c2 = _make_repo(tmp_path)
    mark_dir = tmp_path / "marks"
    mark_path = _write_initial_mark(mark_dir, ROOT_UUID, c1)
    before = mark_path.read_text(encoding="utf-8")

    wf = FakeWorkflowy(
        repo=repo,
        launch_reply={"success": True, "job_id": JOB_ID, "status": "queued"},
        status_replies=[{"status": "running", "progress": {"completed_files": 1, "total_files": 5}}],
    )
    clock, sleep, _sleeps = _make_fake_clock()

    rc = asyncio.run(
        mod.main(
            _make_args(no_probe=True, expect_symbol="alpha", timeout=10, poll=6),
            wf_factory=lambda: wf,
            mark_dir=mark_dir,
            clock=clock,
            sleep=sleep,
        )
    )
    err = capsys.readouterr().err
    assert rc == mod.EXIT_TIMEOUT == 5
    assert mark_path.read_text(encoding="utf-8") == before
    assert "still running" not in err.lower()
    assert JOB_ID in err
    assert "last observed status" in err.lower()


def test_no_probe_without_expect_symbol_refused(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    repo, _c1, _c2 = _make_repo(tmp_path)
    wf = FakeWorkflowy(repo=repo, launch_reply={})
    rc = asyncio.run(
        mod.main(
            _make_args(no_probe=True, expect_symbol=None),
            wf_factory=lambda: wf,
            mark_dir=tmp_path / "marks",
        )
    )
    err = capsys.readouterr().err
    assert rc == mod.EXIT_USAGE == 2
    assert "--expect-symbol" in err
    assert wf.calls == []


def test_fixed_mark_path_ignores_xdg_state_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "poisoned-xdg"))
    expected = Path.home() / ".local" / "state" / "opencode-companion" / "map-refresh" / f"{ROOT_UUID}.json"
    assert mod._mark_path(ROOT_UUID) == expected
    assert mod._mark_path(ROOT_UUID, mark_dir=tmp_path / "m") == tmp_path / "m" / f"{ROOT_UUID}.json"


def test_no_forbidden_patterns_in_source() -> None:
    source = (SCRIPTS_DIR / "oc_map_refresh.py").read_text(encoding="utf-8")
    forbidden = re.compile(
        r"_adopt_running_job|_find_job_id|BLIND_GRACE_S|oc_doorbell|XDG_STATE_HOME|def _j\("
    )
    assert forbidden.search(source) is None
