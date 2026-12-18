"""Focused revision 1 fixtures: actual watcher, core notices, capture and native probe boundaries."""
from __future__ import annotations

import base64
import copy
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import threading
from typing import Any

import pytest

from engine import windows_duties as duties
from engine import wsl_integration as probe
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import UnitNotices, schema as supervision_schema


def healthy() -> dict[str, Any]:
    return {
        **{name: {"outcome": "success", "status": 200, "elapsed_s": 7.1}
           for name in ("wsl_app", "windows_app", "windows_control")},
        "mounts": {name: {"outcome": "success"} for name in ("fresh_c", "fresh_e", "keeper_c", "keeper_e")},
        "collected_utc": "2026-12-18T15:00:00Z",
    }


@pytest.fixture
def edges(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    store = Store.memory()
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    observation = healthy()
    folder = tmp_path / "evidence"
    duplicate = "TCP 127.0.0.1:9911 0.0.0.0:0 LISTENING 56772\n" * 2
    monkeypatch.setattr(probe, "_command", lambda argv, seconds=20: {
        "ok": True, "stdout": "fixture " + " ".join(argv), "started_utc": "2026-12-18T15:00:01Z",
    })
    monkeypatch.setattr(probe, "windows_probe", lambda mode: {
        "ok": False, "error": "OSError: [Errno 5] Input/output error",
    } if observation["windows_app"]["outcome"] == "unavailable" else {
        "ok": True, "data": {"netstat": duplicate, "tcp": [{"LocalPort": 9911}, {"LocalPort": 9911}]},
    })
    monkeypatch.setattr(probe, "_text", lambda path: {"ok": True, "text": "fixture mount view"}
                        if not str(path).endswith("latest-success.json")
                        else {"ok": True, "text": Path(path).read_text()} if Path(path).exists()
                        else {"ok": False, "error": "No preceding successful sample"})

    def old_windows(argv):
        if "Get-Service" in argv[-1]:
            return {"ok": True, "stdout": "Running"}
        if argv[:3] == ["tailscale.exe", "serve", "status"]:
            return {"ok": True, "stdout": json.dumps({
                "TCP": {p: {"HTTPS": True} for p in ("443", "8501", "8505")},
                "Web": {f"workstation1.tailnet42a.ts.net:{p}": {"Handlers": {"/": {"Proxy": target}}}
                        for p, target in duties.load_windows_watch_config()["tailscale"]["serve"].items()},
            })}
        return {"ok": True, "stdout": json.dumps({"State": "Ready", "LastTaskResult": 0, "LastRunTime": "now"})}

    def tick(now=1797606000):
        return duties.windows_watch(
            store, run_windows=old_windows, read_nexus=lambda **kw: {"ok": True, "ping_ok": True, "endpoint_count": 1},
            read_integration=lambda: copy.deepcopy(observation), integration_folder=folder, clock=lambda: now,
        )
    yield store, observation, folder, tick
    store.close()


def test_first_fault_core_suppression_positive_recovery_and_retention(edges):
    store, observation, folder, tick = edges
    assert tick()["observations"][0]["notice_result"]["published"] is False
    observation["windows_app"].update(outcome="timeout", error="curl exit 28")
    first = tick()["observations"][0]
    assert first["notice_result"]["published"] is True
    path = Path(first["evidence"]["path"])
    assert hashlib.sha256(path.read_bytes()).hexdigest() == first["evidence"]["sha256"]
    bundle = json.loads(path.read_text())
    assert bundle["windows"]["data"]["netstat"].count("LISTENING") == 2
    assert len(bundle["windows"]["data"]["tcp"]) == 2
    assert "-p Id -p MainPID" in bundle["linux"]["units"]["stdout"]
    assert json.loads(bundle["preceding_success"]["text"])["windows_app"]["outcome"] == "success"
    head = Room.over(store).unit_notice("windows", "wsl-integration")["data"]
    assert head["reason"] == "infrastructure_failed"
    assert json.loads(head["native_facts_json"])["windows_app"] == "timeout"
    message = store.read("SELECT * FROM messages WHERE id = ?", (head["message_id"],))[0]
    assert message["sender"] == "job:oc-windows-watch" and message["to"] == "role:primary"
    assert str(path) in message["body"] and first["evidence"]["sha256"] in message["body"]
    assert "https://mgr.example-app.test/m" in message["body"]

    # Changing diagnostics do not create a second fault or a second capture.
    observation["windows_app"].update(error="Another timeout at a later clock", elapsed_s=20.01)
    unchanged = tick(1797606300)["observations"][0]
    assert unchanged["notice_result"]["action"] == "unchanged_fault"
    assert len(list(folder.glob("wsl-*.json"))) == 1
    assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 1

    observation["windows_app"].update(outcome="success", status=200, elapsed_s=7.4)
    recovered = tick()["observations"][0]["notice_result"]
    assert recovered["meaning"] == "all_clear" and recovered["supersedes"] == head["message_id"]
    assert tick()["observations"][0]["notice_result"]["published"] is False
    old = folder / "wsl-old.json"
    old.write_text("old diagnostic bundle")
    os.utime(old, (1, 1))
    tick()
    assert not old.exists() and path.exists() and (folder / "latest-success.json").exists()


@pytest.mark.parametrize("failure", ["both_http", "fresh_c", "keeper_c", "windows_unavailable"])
def test_observed_failures_and_unavailable_never_clear_an_open_fault(edges, failure):
    store, observation, folder, tick = edges
    observation["windows_app"]["outcome"] = "timeout"
    tick()
    if failure == "both_http":
        observation["wsl_app"]["outcome"] = "failed"
    elif failure == "windows_unavailable":
        observation["windows_app"]["outcome"] = "unavailable"
    else:
        observation["windows_app"]["outcome"] = "success"
        observation["mounts"][failure] = {"outcome": "EIO", "errno": errno.EIO, "error": "Input/output error"}
    result = tick()
    row = result["observations"][0]
    assert row["action"] == "fault"
    assert Room.over(store).unit_notice("windows", "wsl-integration")["data"]["meaning"] == "fault"
    assert all(r["action"] == "healthy" for r in result["observations"][1:])
    assert "native Windows watcher" in json.loads(Path(row["evidence"]["path"]).read_text())["capture_limit"]
    if failure == "windows_unavailable":
        bundle = json.loads(Path(row["evidence"]["path"]).read_text())
        assert bundle["windows"]["ok"] is False and "Input/output error" in bundle["windows"]["error"]
        assert bundle["linux"]["listeners"]["ok"] is True


def test_evidence_failure_still_publishes_and_preserves_existing_duties(edges, monkeypatch):
    store, observation, folder, tick = edges
    observation["windows_app"]["outcome"] = "timeout"
    def cannot_write(*args):
        raise OSError(errno.EIO, "fixture evidence volume unavailable")
    monkeypatch.setattr(probe, "capture", cannot_write)
    result = tick()
    assert result["observations"][0]["notice_result"]["published"] is True
    assert "fixture evidence volume unavailable" in result["observations"][0]["evidence"]["capture_error"]
    assert len(result["observations"]) == 8


@pytest.mark.parametrize("returncode,status,elapsed,outcome", [
    (0, 200, 7.2, "success"), (28, 0, 20.0, "timeout"),
    (7, 0, 0.1, "failed"), (0, 503, 0.1, "failed"), (0, 0, 0.1, "failed"),
])
def test_http_budget_slow_success_and_real_http_failures(monkeypatch, returncode, status, elapsed, outcome):
    def run(argv, **kw):
        assert argv[argv.index("--max-time") + 1] == "20"
        assert kw["timeout"] == 25 and kw["stdin"] is subprocess.DEVNULL
        return subprocess.CompletedProcess(argv, returncode, json.dumps({"http_code": status, "time_total": elapsed}), "fixture error")
    monkeypatch.setattr(probe.subprocess, "run", run)
    assert probe._http()["outcome"] == outcome
    assert probe._http()["elapsed_s"] == elapsed


def test_sample_starts_all_three_os_observations_in_parallel(monkeypatch):
    barrier = threading.Barrier(3)
    def linux():
        barrier.wait(timeout=2)
        return {"outcome": "success"}
    def windows(mode):
        barrier.wait(timeout=2)
        return {"ok": True, "data": {"app": {"outcome": "timeout"}, "control": {"outcome": "success"}}}
    def mounts():
        barrier.wait(timeout=2)
        return healthy()["mounts"]
    monkeypatch.setattr(probe, "_http", linux)
    monkeypatch.setattr(probe, "windows_probe", windows)
    monkeypatch.setattr(probe, "_mounts", mounts)
    sample = probe.sample()
    assert sample["windows_app"]["outcome"] == "timeout" and sample["wsl_app"]["outcome"] == "success"


def test_mount_metadata_alone_cannot_hide_eio(monkeypatch):
    class DeadRead(io.BytesIO):
        def fileno(self):
            return 10
        def read(self, *args):
            raise OSError(errno.EIO, "Input/output error")
    monkeypatch.setattr("builtins.open", lambda *args: DeadRead())
    monkeypatch.setattr(probe.os, "fstat", lambda fd: os.stat_result((0,) * 10))
    assert probe._read_file("/fixture/win.ini")["outcome"] == "EIO"


@pytest.mark.parametrize("dead_view", ["fresh", "keeper", "neither"])
def test_actual_keeper_mount_view_and_start_witness(monkeypatch, dead_view):
    calls = []
    monkeypatch.setattr(probe, "_command", lambda *args: {"ok": True, "stdout": "MainPID=123\nExecMainStartTimestamp=fixture\n"})
    monkeypatch.setattr(probe, "_witness", lambda pid: {"pid": pid, "start_ticks": "456", "mount_namespace": "mnt:[9]"})
    def read(path):
        calls.append(path)
        view = "keeper" if path.startswith("/proc/123/root") else "fresh"
        return {"outcome": "EIO" if view == dead_view and path.endswith("win.ini") else "success"}
    monkeypatch.setattr(probe, "_read_file", read)
    result = probe._mounts()
    assert f"/proc/123/root{probe.C_FILE}" in calls
    assert result["keeper_before"] == result["keeper_after"]
    for view in ("fresh", "keeper"):
        assert result[f"{view}_c"]["outcome"] == ("EIO" if dead_view == view else "success")
        assert result[f"{view}_e"]["outcome"] == "success"


def test_keeper_replacement_is_unavailable_not_recovery(monkeypatch):
    ticks = iter(["123", "456"])
    monkeypatch.setattr(probe, "_command", lambda *args: {"ok": True, "stdout": "MainPID=123\n"})
    monkeypatch.setattr(probe, "_witness", lambda pid: {"pid": pid, "start_ticks": next(ticks)})
    monkeypatch.setattr(probe, "_read_file", lambda path: {"outcome": "success"})
    assert probe._mounts()["keeper_c"]["outcome"] == "unavailable"


def test_mount_collection_clock_precedes_the_first_read(monkeypatch):
    events = []
    def utc():
        events.append("clock")
        return "2026-12-18T15:00:00Z"
    def read(path):
        events.append("read")
        return {"outcome": "success"}
    monkeypatch.setattr(probe, "_utc", utc)
    monkeypatch.setattr(probe, "_read_file", read)
    monkeypatch.setattr(probe, "_command", lambda *args: {"ok": True, "stdout": "MainPID=0\n"})
    probe._mounts()
    assert events[:2] == ["clock", "read"]


def test_native_probe_uses_current_script_and_retains_launch_error(monkeypatch):
    commands = []
    def unavailable(argv, seconds):
        commands.append((argv, seconds))
        return {"ok": False, "error": "OSError: [Errno 5] Input/output error"}
    monkeypatch.setattr(probe, "_command", unavailable)
    result = probe.windows_probe("sample")
    assert result["ok"] is False and "Input/output error" in result["error"]
    command, seconds = commands[0]
    script = base64.b64decode(command[-1]).decode("utf-16-le")
    assert "20 --output NUL" in script and "app = 9911; control = 4096" in script
    assert "Get-NetTCPConnection" in script and "netstat.exe -ano" in script
    assert seconds == 25


def test_core_identity_is_shared_with_evidence_not_reimplemented():
    first = duties._base_watch_fact(unit="wsl-integration", sender="job:oc-windows-watch",
                                   meaning="fault", reason="infrastructure_failed", now=1,
                                   native_facts={"windows_app": "timeout", "LastRunTime": "one"})
    prior = dict(first, invocation_id="old invocation")
    later = dict(first, observed_at=2, detail="A new path and timestamp", invocation_id="new invocation",
                 native_facts_json=json.dumps({"windows_app": "timeout", "LastRunTime": "two"}))
    assert UnitNotices.same_fault(prior, later)
    later["native_facts_json"] = json.dumps({"windows_app": "unavailable"})
    assert not UnitNotices.same_fault(prior, later)
