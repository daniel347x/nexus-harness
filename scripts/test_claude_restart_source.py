"""Targeted published-source tests for Claude host & restart lifecycle (§6.1, §9.3).

Covers real SQLite restart journal admission, target-pinned recovery after origin/main advances,
source-aware service_evidence verification, warm-adoption preservation of native launch
snapshots, host health/start-receipt source attestation, and canonical stable_entry seat paths.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import sys
import types

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import published_source  # noqa: E402
from claude_headless import accounts, host_start, launch, restart, restart_state, seat_prompt  # noqa: E402
from test_claude_accounts import native  # noqa: E402
from test_claude_headless_restart import CANONICAL, HOST_PID, NEW_PID, SERVER, Harness, rec, wit  # noqa: E402
from test_published_source_fixture import build_published_source_harness  # noqa: E402


def _make_source_dict(commit: str, root: Path, checkout: Path) -> dict:
    return {
        "schema": 1,
        "repository": "opencode-companion",
        "remote": "origin",
        "branch": "main",
        "commit": commit,
        "tree": "f" * 40,
        "root": str(root),
        "checkout": str(checkout),
    }


def _make_warm_harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target_commit: str | None = None) -> Harness:
    home = tmp_path / "home"
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    native(home)
    h = Harness(
        [rec(9001, owner="host", state="ready", channels=1, pending_message_uuids=["busy-Manager"])],
        state_root=str(tmp_path / "host"),
    )
    h.operation_id = "src-warm-op"
    h.warm = {"adopted": [SERVER], "ended": [], "pipe": [], "uncertain": []}
    h.new_health_source = (
        _make_source_dict(target_commit, tmp_path / "snap" / target_commit, tmp_path / "checkout")
        if target_commit
        else None
    )
    original = h.client.handler

    def health(method, params):
        answer = original(method, params)
        if method == "health" and h.phase != "old":
            answer["warm"] = deepcopy(h.warm)
            if h.new_health_source is not None:
                answer["source"] = deepcopy(h.new_health_source)
        return answer

    h.client.handler = health
    with restart_state.journal(h.state_root) as owner:
        for record in h.rows:
            owner.store.put("sessions", record["native_uuid"], record)
    return h


def test_admit_binds_target_source_before_stop(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commit = "1" * 40
    h = _make_warm_harness(tmp_path, monkeypatch, target_commit=commit)
    target = deepcopy(h.new_health_source)

    observed_before_stop: list[dict] = []
    original_kill = h.kill

    def check_kill(pid):
        row = restart_state.read_operations(h.state_root, h.operation_id)
        observed_before_stop.append(deepcopy(row["transition"]["recipe"]["target_source"]))
        original_kill(pid)

    h.kill = check_kill
    result = restart.guarded_restart(
        h.client,
        mode="warm",
        operation_id=h.operation_id,
        state_root=h.state_root,
        witness_fn=h.witness,
        kill_fn=h.kill,
        starter=h.starter,
        clock=h.clock,
        sleep=h.sleep,
        interval=1,
        timeout=2,
        target_source=target,
    )
    assert observed_before_stop == [target]
    assert result["service"]["state"] == "ready"
    assert result["service"]["source"]["commit"] == commit
    assert result["target_source"]["commit"] == commit
    assert f"source {commit[:8]}" in restart_state.warm_outcome_text(result)


def test_live_admit_refuses_unbound_null_source(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A real live restart (no test starter/witness/kill injection) refuses unbound checkout fallback."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    native(home)
    h = Harness([], state_root=str(tmp_path / "host"))
    h.operation_id = "unbound-live-op"

    with pytest.raises(restart.RestartRefused, match="bound published snapshot"):
        restart.guarded_restart(
            h.client,
            mode="warm",
            operation_id=h.operation_id,
            state_root=h.state_root,
            clock=h.clock,
            sleep=h.sleep,
            interval=1,
            timeout=2,
            target_source=None,
        )
    assert h.kills == [] and h.starts == 0


def test_recover_materializes_recorded_commit_after_main_moves(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--recover materializes and launches recipe['target_source']['commit'] even after origin/main advances."""
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={"scripts/claude_host.py": "# v1 host\n"},
    )
    store = published_source.SourceStore({"opencode-companion": harness.primary}, root=harness.runtime_root)
    snap_v1 = store.select_published("opencode-companion", refresh=False)

    h = _make_warm_harness(tmp_path / "restart-state", monkeypatch, target_commit=snap_v1.commit)
    h.new_health_source = snap_v1.to_dict()

    # Step 1: admit and stop host, then crash before start_host_fresh runs.
    class _CrashAfterStop(BaseException):
        pass

    orig_kill = h.kill

    def kill_then_crash(pid):
        orig_kill(pid)
        raise _CrashAfterStop("simulated crash after old host exited")

    h.kill = kill_then_crash
    with pytest.raises(_CrashAfterStop):
        restart.guarded_restart(
            h.client,
            mode="warm",
            operation_id=h.operation_id,
            state_root=h.state_root,
            witness_fn=h.witness,
            kill_fn=h.kill,
            starter=h.starter,
            clock=h.clock,
            sleep=h.sleep,
            interval=1,
            timeout=2,
            target_source=snap_v1.to_dict(),
            source_store=store,
        )
    h.kill = orig_kill

    # Step 2: Advance origin/main to v2 and delete snap_v1 from disk to prove --recover re-materializes v1.
    v2_commit = harness.commit_and_push_from_worktree(
        {"scripts/claude_host.py": "# v2 host\n"},
        message="advance claude_host to v2",
    )
    assert v2_commit != snap_v1.commit
    import shutil

    shutil.rmtree(snap_v1.root)
    assert not snap_v1.root.exists()

    launched_scripts: list[Path] = []

    def fake_start_host_fresh(socket_path=None, state_root=None, *, operation_id=None, start_token=None, host_script=None, **kw):
        assert host_script is not None
        launched_scripts.append(Path(host_script))
        return h.starter()

    monkeypatch.setattr(restart, "start_host_fresh", fake_start_host_fresh)

    # Step 3: Run --recover (passing NO starter so observe_or_start uses _start_bound_host -> store.materialize).
    result = restart.guarded_restart(
        h.client,
        mode="warm",
        recover=True,
        operation_id=h.operation_id,
        state_root=h.state_root,
        witness_fn=h.witness,
        kill_fn=h.kill,
        starter=None,
        clock=h.clock,
        sleep=h.sleep,
        interval=1,
        timeout=2,
        source_store=store,
    )
    assert result["service"]["state"] == "ready"
    assert result["service"]["source"]["commit"] == snap_v1.commit
    assert launched_scripts == [snap_v1.root / "scripts" / "claude_host.py"]
    assert (snap_v1.root / published_source.MANIFEST_NAME).is_file()
    assert (snap_v1.root / "scripts" / "claude_host.py").read_text(encoding="utf-8") == "# v1 host\n"


def test_service_evidence_rejects_wrong_commit_and_accepts_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    expected_commit = "a" * 40
    wrong_commit = "b" * 40
    selector = {"account": {"label": "personal", "config_dir": "/tmp/claude", "epoch": 1, "identity": "p"}}
    transition = {
        "operation_id": "op-ev",
        "start_token": "tok-1",
        "start_account": deepcopy(selector["account"]),
        "host_stop_intended": True,
        "candidate": {
            "process_witness": wit(NEW_PID),
            "account": deepcopy(selector["account"]),
            "operation_id": "op-ev",
            "start_token": "tok-1",
        },
        "request": {"namespace": {"state_root": str(tmp_path), "socket_path": str(tmp_path / "host.sock")}},
        "recipe": {
            "old_host": {"host_pid": HOST_PID, "process_witness": wit(HOST_PID)},
            "target_source": _make_source_dict(expected_commit, tmp_path / expected_commit, tmp_path / "checkout"),
            "start_tokens": {"normal": "tok-1"},
        },
    }
    base_health = {
        "host_pid": NEW_PID,
        "process_witness": wit(NEW_PID),
        "state_root": str(tmp_path),
        "socket_path": str(tmp_path / "host.sock"),
        "account": deepcopy(selector["account"]),
        "start_binding": {"operation_id": "op-ev", "start_token": "tok-1"},
    }
    witness_fn = lambda pid: wit(pid) if pid == NEW_PID else None

    # Missing source is rejected when target_source is bound.
    assert restart_state.service_evidence(transition, dict(base_health), selector, witness_fn, source="health") is None

    # Wrong commit is rejected.
    wrong_health = {**base_health, "source": _make_source_dict(wrong_commit, tmp_path / wrong_commit, tmp_path / "checkout")}
    assert restart_state.service_evidence(transition, wrong_health, selector, witness_fn, source="health") is None

    # Matching commit is accepted and carries verified source.
    right_health = {**base_health, "source": _make_source_dict(expected_commit, tmp_path / expected_commit, tmp_path / "checkout")}
    ev = restart_state.service_evidence(transition, right_health, selector, witness_fn, source="health")
    assert ev is not None
    assert ev["state"] == "ready"
    assert ev["source"]["commit"] == expected_commit

    # End-to-end lifecycle refusal when replacement host answers with wrong commit.
    h = _make_warm_harness(tmp_path / "mismatch", monkeypatch, target_commit=wrong_commit)
    target = _make_source_dict(expected_commit, tmp_path / expected_commit, tmp_path / "checkout")
    with pytest.raises(restart.RestartError, match="endpoint source mismatch"):
        restart.guarded_restart(
            h.client,
            mode="warm",
            operation_id="mismatch-op",
            state_root=h.state_root,
            witness_fn=h.witness,
            kill_fn=h.kill,
            starter=h.starter,
            clock=h.clock,
            sleep=h.sleep,
            interval=1,
            timeout=2,
            target_source=target,
        )


def test_warm_adoption_preserves_native_snapshot_identity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fresh launches record companion_source + quick_worker_agents_sha256; resume/fork preserve stored snapshot identity."""
    old_commit = "c" * 40
    new_commit = "d" * 40
    old_source = _make_source_dict(old_commit, tmp_path / old_commit, tmp_path / "checkout")
    new_source = _make_source_dict(new_commit, tmp_path / new_commit, tmp_path / "checkout")

    monkeypatch.setattr(host_start, "_identity_from_file", lambda _p: deepcopy(old_source))
    monkeypatch.setattr(launch, "BROKER_TOKEN_PATH", tmp_path / "broker_token")
    env = {"PATH": "/usr/bin", "WORKFLOWY_MCP_BEARER": "test-bearer-token"}

    fresh_dir = tmp_path / "runs" / "g000001"
    fresh_dir.mkdir(parents=True)
    fresh = launch.build_launch(
        fresh_dir,
        native_uuid="11111111-1111-4111-8111-111111111111",
        cwd=str(tmp_path),
        model="claude-opus-5-5",
        effort="high",
        system_prompt="hello fresh",
        environ=env,
        workflowy_url="http://127.0.0.1:8766/mcp",
        quick_worker_agents_sha256="e" * 64,
    )
    assert fresh["safe"]["companion_source"]["commit"] == old_commit
    assert fresh["safe"]["quick_worker_agents_sha256"] == "e" * 64
    (fresh_dir / "launch.json").write_text(json.dumps(fresh["safe"]), encoding="utf-8")

    # Host upgrades to new_commit; resuming the retained session preserves old_commit without relabelling.
    monkeypatch.setattr(host_start, "_identity_from_file", lambda _p: deepcopy(new_source))
    resumed_dir = tmp_path / "runs" / "g000002"
    resumed_dir.mkdir(parents=True)
    resumed = launch.build_launch(
        resumed_dir,
        native_uuid="11111111-1111-4111-8111-111111111111",
        cwd=str(tmp_path),
        model="claude-opus-5-5",
        effort="high",
        system_prompt="hello fresh",
        resume=True,
        snapshot_source=str(fresh_dir),
        environ=env,
        workflowy_url="http://127.0.0.1:8766/mcp",
    )
    assert resumed["safe"]["companion_source"]["commit"] == old_commit
    assert resumed["safe"]["quick_worker_agents_sha256"] == "e" * 64


def test_host_start_receipt_and_seat_prompt_stable_entry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commit = "9" * 40
    src = _make_source_dict(commit, tmp_path / commit, tmp_path / "checkout")
    receipt = host_start.write_start_receipt(
        tmp_path,
        tmp_path / "host.sock",
        operation_id="op-receipt",
        start_token="tok-r",
        account={"label": "personal"},
        source=src,
    )
    assert receipt["source"]["commit"] == commit
    stored = json.loads((tmp_path / "host-start-receipt.json").read_text(encoding="utf-8"))
    assert stored["source"]["commit"] == commit

    # Seat prompt paths and restart operator commands point to canonical stable_entry, never runtime store.
    assert "/var/lib/opencode-companion/runtime" not in seat_prompt.OC_SEAT
    assert seat_prompt.OC_SEAT.endswith("/scripts/oc_seat.sh")
    assert seat_prompt.OC_SELF_RESUME.endswith("/scripts/oc_self_resume.sh")
    cmds = restart_state.commands(
        "op-123",
        {"namespace": {"state_root": str(tmp_path), "socket_path": str(tmp_path / "host.sock")}},
        public=False,
    )
    assert "/var/lib/opencode-companion/runtime" not in cmds["status"]
    assert "scripts/claude_restart.sh" in cmds["recover"]
