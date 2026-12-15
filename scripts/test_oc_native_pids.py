"""Unit 3 C4 locked tests for oc_native.py and native_check.py."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import native_check as nc  # noqa: E402
import native_surface  # noqa: E402
import oc_client  # noqa: E402
import oc_native  # noqa: E402

OC_NATIVE_PY = SCRIPTS / "oc_native.py"
NATIVE_CHECK_PY = SCRIPTS / "native_check.py"


def _write_verdict(state_root: Path, runtime: str, sha256: str, *, version: str, at: str,
                   state: str = "clean", items: list | None = None, path: str = "/bin/true") -> Path:
    state_root.mkdir(parents=True, exist_ok=True)
    doc = {
        "schema": 1,
        "runtime": runtime,
        "version": version,
        "binary": {"path": path, "sha256": sha256},
        "at": at,
        "mode": "static",
        "checks": [],
        "items": list(items or []),
        "state": state,
    }
    target = state_root / f"check-{runtime}-{sha256[:12]}.json"
    target.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    return target


def test_pids_from_systemd_health_and_opencode_info_no_engine_check_or_env_overrides(tmp_path, monkeypatch):
    """Authoritative PIDs come from systemd MainPID, I-9-verified host health, and OpenCode GET /api/info."""
    native_src = OC_NATIVE_PY.read_text(encoding="utf-8")
    check_src = NATIVE_CHECK_PY.read_text(encoding="utf-8")
    for forbidden in (
        "engine-check.json",
        "oc-native-check-",
        "OC_AGY_BIN",
        "OC_OPENCODE_BIN",
        "OC_PROXY_PORT",
        "OC_CLAUDE_HOST_SOCKET",
        "XDG_STATE_HOME",
        "MANAGER_BASE",
        "installed_verdict",
        "mtime_ns",
        "artifacts.json",
        "_alive",
        "_check_started",
        "_unit_active",
        "_check_item",
        "_newest_other_verdict",
    ):
        assert forbidden not in native_src, f"forbidden token {forbidden!r} still in oc_native.py"
    for forbidden in ("XDG_STATE_HOME", "mtime_ns", "fcntl", "_retain", "_previous_names", ".lock"):
        assert forbidden not in check_src, f"forbidden token {forbidden!r} still in native_check.py"

    # Authoritative PIDs: systemd system units (no --user), verified claude-host witness, and OpenCode HTTP /api/info.
    systemctl_calls: list[list[str]] = []
    unit_pids = {
        "oc-payload-proxy.service": "2101",
        "oc-manager-app.service": "2102",
        "oc-engine.service": "2103",
        "oc-base-warm.service": "0",
        "oc-upgrade-watch.service": "0",
        "oc-tripwire.service": "2106",
    }

    def fake_run(argv, **kwargs):
        systemctl_calls.append(list(argv))
        assert argv[:5] == ["systemctl", "show", "-p", "MainPID", "--value"]
        assert "--user" not in argv
        unit = argv[5]
        return subprocess.CompletedProcess(argv, 0, stdout=unit_pids[unit] + "\n", stderr="")

    witness_calls: list[tuple] = []

    def fake_read_process(pid, pid_start, boot_id):
        witness_calls.append((pid, pid_start, boot_id))
        return "alive"

    monkeypatch.setattr(oc_native.subprocess, "run", fake_run)
    monkeypatch.setattr(oc_native, "read_process", fake_read_process)
    monkeypatch.setattr(oc_client, "oc_info", lambda: {"pid": 3100, "version": "2.5.1"})

    unread: set[str] = set()
    pids = oc_native._service_pids(
        {"host_pid": 1100, "process_witness": {"pid": 1100, "pid_start": 999, "boot_id": "boot-1"}},
        unread=unread,
    )
    assert unread == set()
    assert pids == {
        "claude-host": 1100,
        "opencode": 3100,
        "payload-proxy": 2101,
        "manager-app": 2102,
        "engine": 2103,
        "tripwire": 2106,
    }
    assert witness_calls == [(1100, 999, "boot-1")]
    queried_units = {argv[5] for argv in systemctl_calls}
    assert queried_units == {
        "oc-payload-proxy.service",
        "oc-manager-app.service",
        "oc-engine.service",
        "oc-base-warm.service",
        "oc-upgrade-watch.service",
        "oc-tripwire.service",
    }

    # Unreadable PID sources are reported in `unread`, never silently treated as absent/clean.
    def failing_systemctl(argv, **kwargs):
        if argv[5] == "oc-payload-proxy.service":
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="bus error")
        return subprocess.CompletedProcess(argv, 0, stdout="0\n", stderr="")

    monkeypatch.setattr(oc_native.subprocess, "run", failing_systemctl)
    monkeypatch.setattr(oc_native, "read_process", lambda *a: "not known")
    monkeypatch.setattr(oc_client, "oc_info",
                        lambda: (_ for _ in ()).throw(oc_client.OpenCodeError(503, "Unavailable", "down")))

    unread_err: set[str] = set()
    pids_err = oc_native._service_pids(
        {"host_pid": 1100, "process_witness": {"pid": 1100, "pid_start": 999, "boot_id": "boot-1"}},
        unread=unread_err,
    )
    assert pids_err == {}
    assert {"service:claude-host", "service:opencode", "service:payload-proxy"} <= unread_err

    # Unreadable /proc/<pid>/environ reports service:<name> in unread, never clean.
    monkeypatch.setattr(oc_native, "DEFAULT_STATE_ROOT", tmp_path / "state")
    monkeypatch.setattr(oc_native, "BINARY_PATHS", {})
    monkeypatch.setattr(oc_native, "_load_inventory", lambda: native_surface)
    monkeypatch.setattr(oc_native, "_read_manager", lambda: {"HOME": "/h", "PATH": "/usr/bin"})
    monkeypatch.setattr(oc_native, "_service_pids", lambda h, *, unread=None: {"payload-proxy": 2101})
    monkeypatch.setattr(oc_native, "_read_proc_environ",
                        lambda pid: (_ for _ in ()).throw(PermissionError("denied")))
    reading = oc_native.reading(host_health={"host_pid": 1100}, now=10.0)
    assert "service:payload-proxy" in reading["unread"]
    assert reading["items"] == []


def test_review_previous_by_recorded_at_no_mtime(tmp_path, monkeypatch, capsys):
    """review compares against `--previous <sha>` or newest recorded `at` (ignoring mtime), naming unreadable files."""
    state = tmp_path / "state"
    binary = tmp_path / "claude-bin"
    binary.write_bytes(b"#!/bin/sh\ncurrent-binary\n")
    current_sha = hashlib.sha256(binary.read_bytes()).hexdigest()

    monkeypatch.setattr(oc_native, "BINARY_PATHS", {"claude": binary})
    monkeypatch.setattr(oc_native, "DEFAULT_STATE_ROOT", state)

    _write_verdict(
        state,
        "claude",
        current_sha,
        version="3.0.0",
        at="2026-12-15T12:00:00Z",
        state="items",
        items=[{"surface": "env", "name": "CLAUDE_FUTURE_TEST", "change": "new", "check": "session_lists"}],
        path=str(binary),
    )
    older_sha = "1" * 64
    newer_sha = "2" * 64
    older_path = _write_verdict(state, "claude", older_sha, version="1.0.0", at="2026-12-10T00:00:00Z")
    newer_path = _write_verdict(state, "claude", newer_sha, version="2.0.0", at="2026-12-14T00:00:00Z")
    corrupt_path = state / "check-claude-deadbeef0000.json"
    corrupt_path.write_text("{corrupt-json", encoding="utf-8")

    # Give the older recorded-`at` file a MUCH newer filesystem mtime to prove mtime is never used.
    os.utime(newer_path, (1_700_000_000, 1_700_000_000))
    os.utime(older_path, (1_800_000_000, 1_800_000_000))

    assert oc_native.main(["review", "claude", "--state-root", str(state)]) == 0
    out = capsys.readouterr().out
    packet = (state / f"review-claude-{current_sha[:12]}.txt").read_text(encoding="utf-8")
    assert f"previous: 2.0.0 sha256 {newer_sha}" in packet
    assert "check-claude-deadbeef0000.json" in packet
    assert "check-claude-deadbeef0000.json" in out

    # Explicit `--previous <sha>` overrides newest recorded `at`.
    assert oc_native.main(["review", "claude", "--previous", older_sha[:12], "--state-root", str(state)]) == 0
    capsys.readouterr()
    packet_explicit = (state / f"review-claude-{current_sha[:12]}.txt").read_text(encoding="utf-8")
    assert f"previous: 1.0.0 sha256 {older_sha}" in packet_explicit

    # Broken inventory prints the actual error visibly instead of swallowing.
    def broken_inv():
        raise native_surface.InventoryError("bad-toml-marker")

    monkeypatch.setattr(oc_native, "_load_inventory", broken_inv)
    assert oc_native.review("claude", previous=older_sha, state_root=state, out=lambda *_: None) == 0
    packet_err = (state / f"review-claude-{current_sha[:12]}.txt").read_text(encoding="utf-8")
    assert "InventoryError: bad-toml-marker" in packet_err

    # native_check.read_verdict raises visibly on corrupt JSON and write_verdict creates no .lock files.
    with pytest.raises(ValueError):
        nc.read_verdict("claude", "deadbeef0000", state_root=state)
    nc.write_verdict(
        "claude",
        binary_path=binary,
        sha256="3" * 64,
        version="3.1.0",
        mode="static",
        checks=[],
        state_root=state,
    )
    assert not list(state.glob("*.lock"))
