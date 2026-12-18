"""Targeted tests for D4-9 Windows-side scheduled duties (`access-heal`, `workflowy-tab`, `windows-watch`)
and `config/windows_watch.toml` (Design §5.1 act 11, 11-s11:21,72).

Runs against real `Store.memory()` with real `UnitNotices.observe` and real `Room.unit_notice`.
Fakes only the Windows subprocess and NEXUS broker edges; zero Chrome launches, zero sleeps, zero live writes.
"""
from __future__ import annotations

import errno
import inspect
import json
import os
from pathlib import Path
import subprocess
from typing import Any

import pytest

import oc_engine
import oc_workflowy_tab
from engine import windows_duties
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema


@pytest.fixture(autouse=True)
def _isolate_added_integration_observation(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """These existing duty tests fake the added OS edge; integration production paths have their own tests."""
    from engine import wsl_integration

    monkeypatch.setattr(wsl_integration, "sample", lambda: {
        **{key: {"outcome": "success"} for key in ("wsl_app", "windows_app", "windows_control")},
        "mounts": {key: {"outcome": "success"} for key in ("fresh_c", "fresh_e", "keeper_c", "keeper_e")},
    })
    monkeypatch.setattr(wsl_integration, "evidence_folder", lambda: tmp_path / "integration")


def _memory_store() -> Store:
    store = Store.memory()
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


def _healthy_serve_json(host: str = "workstation1.tailnet42a.ts.net") -> dict[str, Any]:
    return {
        "TCP": {"443": {"HTTPS": True}, "8501": {"HTTPS": True}, "8505": {"HTTPS": True}},
        "Web": {
            f"{host}:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:9911"}}},
            f"{host}:8501": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8501"}}},
            f"{host}:8505": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8505"}}},
        },
    }


def _broker_reply(*, endpoints: int) -> str:
    eps = [{"endpoint_id": f"ep-{i}", "connection_id": "chrome-personal"} for i in range(endpoints)]
    return json.dumps(
        {
            "success": True,
            "browser_connections": [{"connection_id": "chrome-personal", "ws_open": True, "endpoint_count": endpoints}],
            "endpoints": eps,
        }
    )


class _FakeBroker:
    def __init__(self, *responses: Any) -> None:
        self._iter = iter(responses)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    async def __aenter__(self) -> "_FakeBroker":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def call(self, family: str, verb: str, params: dict[str, Any]) -> str:
        self.calls.append((family, verb, dict(params)))
        item = next(self._iter)
        if isinstance(item, Exception):
            raise item
        return item


# ---------------------------------------------------------------------------------------------- config & hygiene

def test_windows_watch_config_loads_and_source_has_zero_sleep_timeout_or_file_age() -> None:
    cfg = windows_duties.load_windows_watch_config()
    assert cfg["schema_version"] == 1
    assert cfg["tailscale"]["service"] == "Tailscale"
    assert cfg["tailscale"]["host"] == "workstation1.tailnet42a.ts.net"
    assert cfg["tailscale"]["serve"] == {
        "443": "http://127.0.0.1:9911",
        "8501": "http://127.0.0.1:8501",
        "8505": "http://127.0.0.1:8505",
    }
    assert cfg["nexus"] == {"check_ping": True, "check_broker": True}
    assert [t["name"] for t in cfg["scheduled_tasks"]] == ["oc-tripwire-e", "wsl-backup-watchdog"]

    assert not hasattr(windows_duties, "_resolve_wsl_interop")
    src = inspect.getsource(windows_duties)
    assert "sleep(" not in src
    assert "timeout=" not in src
    assert "st_mtime" not in src
    assert "/mnt/e" not in src
    assert "_resolve_wsl_interop" not in src
    assert "*_interop" not in src
    assert "/run/WSL" not in src


# ---------------------------------------------------------------------------------------------- Duty 1: access-heal

def test_access_heal_read_unavailable_repairs_nothing_and_reports_once() -> None:
    store = _memory_store()
    calls: list[list[str]] = []
    try:
        def _fail_win(argv: list[str]) -> dict[str, Any]:
            calls.append(list(argv))
            return {"ok": False, "error": "WSL interop unavailable"}

        r1 = oc_engine.access_heal(store, run_windows=_fail_win, clock=lambda: 1000.0)
        assert r1["ok"] is True and r1["repairs"] == []
        assert len(calls) == 1  # Read service only; zero Start-Service or Serve repair calls.
        assert r1["results"][0]["notice_result"]["published"] is True
        head = Room.over(store).unit_notice("windows", "tailscale")["data"]
        assert head["meaning"] == "fault" and head["reason"] == "read_unavailable"

        # Identical read_unavailable on next tick dedupes to unchanged_fault.
        r2 = oc_engine.access_heal(store, run_windows=_fail_win, clock=lambda: 1300.0)
        assert r2["repairs"] == []
        assert r2["results"][0]["notice_result"]["published"] is False
        assert r2["results"][0]["notice_result"]["action"] == "unchanged_fault"
    finally:
        store.close()


def test_access_heal_starts_stopped_service_once_and_restores_missing_serve_port_once() -> None:
    store = _memory_store()
    try:
        # Step 1: positively Stopped Tailscale -> Start-Service once -> Running -> missing port 8505 -> restored once.
        svc_reads = iter(["Stopped", "Running"])
        broken_serve = _healthy_serve_json()
        del broken_serve["Web"]["workstation1.tailnet42a.ts.net:8505"]
        serve_reads = iter([broken_serve, _healthy_serve_json()])
        commands: list[list[str]] = []

        def _win(argv: list[str]) -> dict[str, Any]:
            commands.append(list(argv))
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                return {"ok": True, "stdout": next(svc_reads) + "\n", "error": None}
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Start-Service" in argv[-1]:
                return {"ok": True, "stdout": "", "error": None}
            if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                return {"ok": True, "stdout": json.dumps(next(serve_reads)), "error": None}
            if argv[:2] == [windows_duties.TAILSCALE_EXE, "serve"]:
                return {"ok": True, "stdout": "", "error": None}
            raise AssertionError(f"unexpected command: {argv}")

        res = oc_engine.access_heal(store, run_windows=_win, clock=lambda: 2000.0)
        assert res["ok"] is True
        assert [r["target"] for r in res["repairs"]] == ["tailscale", "tailscale-8505"]
        assert res["repairs"][1]["command"] == [
            "tailscale.exe", "serve", "--bg", "--yes", "--https=8505", "http://127.0.0.1:8505"
        ]
        # Zero notices opened when single-attempt repairs succeeded and no prior fault existed.
        assert store.read("SELECT COUNT(*) AS n FROM messages")[0]["n"] == 0

        # Step 2: lasting Serve failure opens ONE fault, dedupes on next tick, then clears ONCE on recovery.
        always_missing = _healthy_serve_json()
        del always_missing["Web"]["workstation1.tailnet42a.ts.net:8501"]

        def _still_broken(argv: list[str]) -> dict[str, Any]:
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                return {"ok": True, "stdout": "Running\n", "error": None}
            if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                return {"ok": True, "stdout": json.dumps(always_missing), "error": None}
            if argv[:2] == [windows_duties.TAILSCALE_EXE, "serve"]:
                return {"ok": False, "stdout": "", "error": "serve refused"}
            raise AssertionError(f"unexpected: {argv}")

        f1 = oc_engine.access_heal(store, run_windows=_still_broken, clock=lambda: 3000.0)
        f2 = oc_engine.access_heal(store, run_windows=_still_broken, clock=lambda: 3300.0)
        row_8501_1 = next(r for r in f1["results"] if r["unit"] == "tailscale-8501")
        row_8501_2 = next(r for r in f2["results"] if r["unit"] == "tailscale-8501")
        assert row_8501_1["notice_result"]["published"] is True
        assert row_8501_2["notice_result"]["published"] is False
        assert row_8501_2["notice_result"]["action"] == "unchanged_fault"

        # Step 3: windows_watch observing the EXACT SAME broken 8501 dedupes against access_heal's head (no second alert!).
        ww = oc_engine.windows_watch(
            store,
            run_windows=lambda argv: (
                {"ok": True, "stdout": "Running\n", "error": None}
                if "Get-Service" in argv[-1]
                else {"ok": True, "stdout": json.dumps(always_missing), "error": None}
                if argv[:3] == ["tailscale.exe", "serve", "status"]
                else {"ok": True, "stdout": json.dumps({"TaskName": "x", "State": "Ready", "LastRunTime": "2026-12-15T00:00:00Z", "LastTaskResult": 0}), "error": None}
            ),
            read_nexus=lambda **_kw: {"ok": True, "ping_ok": True, "endpoint_count": 1},
            clock=lambda: 3400.0,
        )
        ww_8501 = next(o for o in ww["observations"] if o["unit"] == "tailscale-8501")
        assert ww_8501["notice_result"]["published"] is False
        assert ww_8501["notice_result"]["action"] == "unchanged_fault"

        # Step 4: healthy read clears the open fault ONCE.
        rec = oc_engine.access_heal(
            store,
            run_windows=lambda argv: (
                {"ok": True, "stdout": "Running\n", "error": None}
                if "Get-Service" in argv[-1]
                else {"ok": True, "stdout": json.dumps(_healthy_serve_json()), "error": None}
            ),
            clock=lambda: 3600.0,
        )
        rec_8501 = next(r for r in rec["results"] if r["unit"] == "tailscale-8501")
        assert rec_8501["notice_result"]["published"] is True
        assert rec_8501["notice_result"]["meaning"] == "all_clear"
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- Duty 2: workflowy-tab

def test_workflowy_tab_unreachable_healthy_single_open_anti_loop_and_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = _memory_store()
    try:
        replace_calls: list[str] = []
        fake_profile = oc_workflowy_tab.Profile(Path("/mnt/c/Users/dan/AppData/Local/Google/Chrome/User Data"), "Default", "Personal", "dan@example.net")

        async def _fake_replace(wf: Any, *, present=None, url: str = "") -> dict[str, Any]:
            replace_calls.append(url)
            return {"outcome": "opened", "profile": fake_profile, "connections": set(), "url": url}

        monkeypatch.setattr(oc_workflowy_tab, "replace_tab", _fake_replace)

        # 1. Broker unreachable -> read_unavailable, ZERO launches.
        r_unreach = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(OSError("connection refused")),
            clock=lambda: 1000.0,
        )
        assert r_unreach["action"] == "read_unavailable" and r_unreach["launched"] is False
        assert replace_calls == []
        assert Room.over(store).unit_notice("windows", "workflowy-tab")["data"]["reason"] == "read_unavailable"

        # 2. Positive endpoint -> clears read_unavailable fault, ZERO launches.
        r_ok = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=1)),
            clock=lambda: 1300.0,
        )
        assert r_ok["action"] == "healthy" and r_ok["launched"] is False
        assert r_ok["notice_result"]["published"] is True and r_ok["notice_result"]["meaning"] == "all_clear"
        assert replace_calls == []

        # 3. Positive zero -> calls replace_tab ONCE; immediate readback still 0 -> opens opened_unregistered fault.
        r_open = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0), _broker_reply(endpoints=0)),
            clock=lambda: 1600.0,
        )
        assert r_open["action"] == "opened_unregistered" and r_open["launched"] is True
        assert len(replace_calls) == 1
        assert r_open["notice_result"]["published"] is True
        head = Room.over(store).unit_notice("windows", "workflowy-tab")["data"]
        assert head["meaning"] == "fault" and head["reason"] == "infrastructure_failed"
        assert json.loads(head["native_facts_json"])["attempt_state"] == "opened_unregistered"

        # 4. Second tick while open fault stands -> suppressed, ZERO additional tab opens, unchanged_fault!
        r_sup = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0)),
            clock=lambda: 1900.0,
        )
        assert r_sup["action"] == "suppressed" and r_sup["launched"] is False
        assert len(replace_calls) == 1  # Still 1 total!
        assert r_sup["notice_result"]["published"] is False
        assert r_sup["notice_result"]["action"] == "unchanged_fault"

        # 5. Later positive endpoint -> clears fault (recovered) and unlocks future single recovery!
        r_rec = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=1)),
            clock=lambda: 2200.0,
        )
        assert r_rec["action"] == "healthy"
        assert r_rec["notice_result"]["published"] is True and r_rec["notice_result"]["meaning"] == "all_clear"

        # 6. Next outage -> unlocked; opens ONE tab and immediate readback sees 1 endpoint -> recovered!
        r_next = oc_engine.workflowy_tab(
            store,
            wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0), _broker_reply(endpoints=1)),
            clock=lambda: 2500.0,
        )
        assert r_next["action"] == "opened_registered" and r_next["launched"] is True
        assert len(replace_calls) == 2
    finally:
        store.close()


def test_workflowy_tab_launch_failed_suppresses_repeat_launches(monkeypatch: pytest.MonkeyPatch) -> None:
    store = _memory_store()
    try:
        attempts: list[int] = []

        async def _fail_launch(_wf: Any, **_kw: Any) -> dict[str, Any]:
            attempts.append(1)
            raise oc_workflowy_tab.LaunchFailed("Chrome launch failed")

        monkeypatch.setattr(oc_workflowy_tab, "replace_tab", _fail_launch)

        r1 = oc_engine.workflowy_tab(store, wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0)), clock=lambda: 1000.0)
        assert r1["action"] == "launch_failed" and r1["notice_result"]["published"] is True
        assert len(attempts) == 1

        r2 = oc_engine.workflowy_tab(store, wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0)), clock=lambda: 1300.0)
        assert r2["action"] == "suppressed" and r2["notice_result"]["published"] is False
        assert len(attempts) == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- Duty 3: windows-watch

def test_windows_watch_strips_last_run_time_from_fault_identity_and_handles_recovery() -> None:
    store = _memory_store()
    try:
        task_state = {
            "oc-tripwire-e": {"State": "Running", "LastRunTime": "2026-12-15T10:00:00Z", "LastTaskResult": 267009},
            "wsl-backup-watchdog": {"State": "Ready", "LastRunTime": "2026-12-15T10:00:00Z", "LastTaskResult": 1},
        }
        nexus_state: dict[str, Any] = {"ok": True, "ping_ok": True, "endpoint_count": 2}

        def _run_win(argv: list[str]) -> dict[str, Any]:
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                return {"ok": True, "stdout": "Running\n", "error": None}
            if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                return {"ok": True, "stdout": json.dumps(_healthy_serve_json()), "error": None}
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-ScheduledTask" in argv[-1]:
                for name, vals in task_state.items():
                    if f"'{name}'" in argv[-1]:
                        return {"ok": True, "stdout": json.dumps({"TaskName": name, **vals}), "error": None}
            raise AssertionError(f"unexpected: {argv}")

        # Tick 1: oc-tripwire-e healthy (0x41301 running); wsl-backup-watchdog failed (LastTaskResult=1) -> 1 notice.
        r1 = oc_engine.windows_watch(store, run_windows=_run_win, read_nexus=lambda **_kw: dict(nexus_state), clock=lambda: 1000.0)
        by_unit_1 = {o["unit"]: o for o in r1["observations"]}
        assert by_unit_1["oc-tripwire-e"]["action"] == "healthy"
        assert by_unit_1["wsl-backup-watchdog"]["action"] == "fault"
        assert by_unit_1["wsl-backup-watchdog"]["notice_result"]["published"] is True

        # Tick 2: ONLY LastRunTime changes on wsl-backup-watchdog -> notices.py strips LastRunTime -> unchanged_fault!
        task_state["wsl-backup-watchdog"]["LastRunTime"] = "2026-12-15T10:05:00Z"
        r2 = oc_engine.windows_watch(store, run_windows=_run_win, read_nexus=lambda **_kw: dict(nexus_state), clock=lambda: 1300.0)
        by_unit_2 = {o["unit"]: o for o in r2["observations"]}
        assert by_unit_2["wsl-backup-watchdog"]["notice_result"]["published"] is False
        assert by_unit_2["wsl-backup-watchdog"]["notice_result"]["action"] == "unchanged_fault"

        # Tick 3: LastTaskResult changes to 267014 (terminated/timeout) -> ONE superseding notice published!
        task_state["wsl-backup-watchdog"]["LastTaskResult"] = 267014
        r3 = oc_engine.windows_watch(store, run_windows=_run_win, read_nexus=lambda **_kw: dict(nexus_state), clock=lambda: 1600.0)
        by_unit_3 = {o["unit"]: o for o in r3["observations"]}
        assert by_unit_3["wsl-backup-watchdog"]["notice_result"]["published"] is True

        # Tick 4: task recovers (LastTaskResult=0) and NEXUS ping fails -> 1 recovery + 1 nexus fault.
        task_state["wsl-backup-watchdog"]["LastTaskResult"] = 0
        nexus_state = {"ok": False, "error": "nexus unreachable"}
        r4 = oc_engine.windows_watch(store, run_windows=_run_win, read_nexus=lambda **_kw: dict(nexus_state), clock=lambda: 1900.0)
        by_unit_4 = {o["unit"]: o for o in r4["observations"]}
        assert by_unit_4["wsl-backup-watchdog"]["notice_result"]["published"] is True
        assert by_unit_4["wsl-backup-watchdog"]["notice_result"]["meaning"] == "all_clear"
        assert by_unit_4["nexus-daemon"]["action"] == "read_unavailable"
        assert by_unit_4["nexus-daemon"]["notice_result"]["published"] is True
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- run-class systemd units

def test_windows_duty_systemd_units_are_run_class_without_halt_lock_and_carry_1h_floor() -> None:
    for base, verb in (
        ("oc-access-heal", "access-heal"),
        ("oc-workflowy-tab", "workflowy-tab"),
        ("oc-windows-watch", "windows-watch"),
    ):
        svc_raw = (oc_engine.HERE / "systemd" / f"{base}.service").read_text(encoding="utf-8")
        assert "Type=oneshot" in svc_raw
        assert "TimeoutStartSec=3600" in svc_raw
        assert "TimeoutStopSec=3600" in svc_raw
        assert "KillMode=control-group" in svc_raw
        assert "Environment=XDG_RUNTIME_DIR=/run/user/@UID@" in svc_raw
        assert f'ExecStart=/bin/bash "@OC_SH@" engine {verb}' in svc_raw
        assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in svc_raw
        assert "ConditionPathExists=" not in svc_raw
        assert "halt.lock" not in svc_raw

        timer_raw = (oc_engine.HERE / "systemd" / f"{base}.timer").read_text(encoding="utf-8")
        assert f"Unit={base}.service" in timer_raw
        assert "WantedBy=timers.target" in timer_raw


def test_empty_and_whitespace_serve_stdout_fail_closed_for_access_heal_and_windows_watch() -> None:
    """WO 19 (F2): empty or whitespace-only `tailscale serve status --json` stdout returns
    `empty_serve_status_output` (read_unavailable, zero repairs); only explicit JSON object (e.g. `{}`) is ok=True."""
    # 1. Direct _read_tailscale_serve contract.
    assert windows_duties._read_tailscale_serve(lambda _argv: {"ok": True, "stdout": "", "error": None}) == {
        "ok": False,
        "error": "empty_serve_status_output",
    }
    assert windows_duties._read_tailscale_serve(lambda _argv: {"ok": True, "stdout": " \t\r\n ", "error": None}) == {
        "ok": False,
        "error": "empty_serve_status_output",
    }
    assert windows_duties._read_tailscale_serve(lambda _argv: {"ok": True, "stdout": "{}", "error": None}) == {
        "ok": True,
        "data": {},
    }

    # 2. access_heal: empty and whitespace stdout run ZERO repairs and publish read_unavailable.
    for blank_stdout in ("", "  \n\t "):
        store = _memory_store()
        commands: list[list[str]] = []
        try:
            def _win_blank(argv: list[str], _out: str = blank_stdout) -> dict[str, Any]:
                commands.append(list(argv))
                if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                    return {"ok": True, "stdout": "Running\n", "error": None}
                if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                    return {"ok": True, "stdout": _out, "error": None}
                raise AssertionError(f"access_heal must not run repairs on blank Serve output: {argv}")

            res = oc_engine.access_heal(store, run_windows=_win_blank, clock=lambda: 4000.0)
            assert res["ok"] is True
            assert res["repairs"] == []
            assert not any(c[:2] == [windows_duties.TAILSCALE_EXE, "serve"] and c[2:3] != ["status"] for c in commands)
            for port in ("443", "8501", "8505"):
                head = Room.over(store).unit_notice("windows", f"tailscale-{port}")["data"]
                assert head["meaning"] == "fault"
                assert head["reason"] == "read_unavailable"
                assert head["error_code"] == "empty_serve_status_output"
        finally:
            store.close()

    # 3. windows_watch: empty and whitespace stdout publish read_unavailable (never infrastructure_failed).
    for blank_stdout in ("", "\r\n  "):
        store = _memory_store()
        try:
            def _watch_blank(argv: list[str], _out: str = blank_stdout) -> dict[str, Any]:
                if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                    return {"ok": True, "stdout": "Running\n", "error": None}
                if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                    return {"ok": True, "stdout": _out, "error": None}
                if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-ScheduledTask" in argv[-1]:
                    return {
                        "ok": True,
                        "stdout": json.dumps(
                            {"TaskName": "t", "State": "Ready", "LastRunTime": "2026-12-15T00:00:00Z", "LastTaskResult": 0}
                        ),
                        "error": None,
                    }
                raise AssertionError(f"unexpected: {argv}")

            ww = oc_engine.windows_watch(
                store,
                run_windows=_watch_blank,
                read_nexus=lambda **_kw: {"ok": True, "ping_ok": True, "endpoint_count": 1},
                clock=lambda: 5000.0,
            )
            by_unit = {o["unit"]: o for o in ww["observations"]}
            for port in ("443", "8501", "8505"):
                assert by_unit[f"tailscale-{port}"]["action"] == "read_unavailable"
                head = Room.over(store).unit_notice("windows", f"tailscale-{port}")["data"]
                assert head["meaning"] == "fault"
                assert head["reason"] == "read_unavailable"
                assert head["error_code"] == "empty_serve_status_output"
        finally:
            store.close()

    # 4. Explicit JSON `{}` still counts as a positive zero-mapping answer and triggers Serve repairs in access_heal.
    store = _memory_store()
    try:
        serve_reads = iter(["{}", json.dumps(_healthy_serve_json())])

        def _win_explicit_empty(argv: list[str]) -> dict[str, Any]:
            if argv[0] == windows_duties.WINDOWS_POWERSHELL and "Get-Service" in argv[-1]:
                return {"ok": True, "stdout": "Running\n", "error": None}
            if argv[:3] == [windows_duties.TAILSCALE_EXE, "serve", "status"]:
                return {"ok": True, "stdout": next(serve_reads), "error": None}
            if argv[:2] == [windows_duties.TAILSCALE_EXE, "serve"]:
                return {"ok": True, "stdout": "", "error": None}
            raise AssertionError(f"unexpected: {argv}")

        res_obj = oc_engine.access_heal(store, run_windows=_win_explicit_empty, clock=lambda: 6000.0)
        assert [r["target"] for r in res_obj["repairs"]] == ["tailscale-443", "tailscale-8501", "tailscale-8505"]
    finally:
        store.close()


# ---------------------------------------------------------------------------------------------- systemd PATH resolution

def test_default_run_windows_resolves_canonical_wsl_binaries_under_systemd_path(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Systemd system services lack Windows PATH dirs; `_default_run_windows` must resolve canonical WSL paths."""
    systemd_env = {
        "HOME": "/home/test",
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin",
    }
    canonical_ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    canonical_ts = "/mnt/c/Program Files/Tailscale/tailscale.exe"

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), dict(kwargs)))
        return subprocess.CompletedProcess(argv, 0, stdout="Running\n", stderr="")

    monkeypatch.setattr(windows_duties.subprocess, "run", _fake_run)
    monkeypatch.setattr(Path, "is_file", lambda p: str(p) in {canonical_ps, canonical_ts})

    res_ps = windows_duties._default_run_windows(
        [windows_duties.WINDOWS_POWERSHELL, "-NoProfile", "-NonInteractive", "-Command", "Write-Output ok"],
        env=systemd_env,
    )
    res_ts = windows_duties._default_run_windows(
        [windows_duties.TAILSCALE_EXE, "serve", "status", "--json"],
        env=systemd_env,
    )

    assert res_ps["ok"] is True
    assert res_ts["ok"] is True
    assert len(calls) == 2
    assert calls[0][0][0] == canonical_ps
    assert calls[0][1].get("stdin") is subprocess.DEVNULL
    assert "WSL_INTEROP" not in calls[0][1]["env"]
    assert calls[1][0][0] == canonical_ts
    assert calls[1][1].get("stdin") is subprocess.DEVNULL
    assert "WSL_INTEROP" not in calls[1][1]["env"]

    # When PATH already provides the binary, honour PATH over the canonical fallback.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    custom_ts = bin_dir / "tailscale.exe"
    custom_ts.write_text("#!/bin/sh\n", encoding="utf-8")
    custom_ts.chmod(0o755)
    monkeypatch.setattr(Path, "is_file", lambda p: str(p) in {canonical_ps, canonical_ts, str(custom_ts)})

    calls.clear()
    res_path = windows_duties._default_run_windows(
        [windows_duties.TAILSCALE_EXE, "serve", "status", "--json"],
        env={"HOME": "/home/test", "PATH": f"{bin_dir}{os.pathsep}/usr/bin"},
    )
    assert res_path["ok"] is True
    assert calls[0][0][0] in {windows_duties.TAILSCALE_EXE, str(custom_ts)}

    # When neither PATH nor the canonical mount has the binary, fail closed honestly (FileNotFoundError).
    monkeypatch.setattr(Path, "is_file", lambda _p: False)

    def _raise_fnf(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(windows_duties.subprocess, "run", _raise_fnf)
    res_missing = windows_duties._default_run_windows(
        [windows_duties.WINDOWS_POWERSHELL, "-Command", "ok"],
        env=systemd_env,
    )
    assert res_missing["ok"] is False
    assert res_missing["returncode"] is None
    assert "FileNotFoundError" in str(res_missing["error"])


def test_default_run_windows_strips_hostile_ambient_interop_never_scans_run_wsl_and_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Revision 2: strip hostile ambient WSL_INTEROP without mutating caller env, never glob /run/WSL, and fail closed."""
    systemd_env = {
        "HOME": "/home/test",
        "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin",
    }
    canonical_ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    canonical_ts = "/mnt/c/Program Files/Tailscale/tailscale.exe"
    real_is_file = Path.is_file
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda p: True if str(p) in {canonical_ps, canonical_ts} else real_is_file(p),
    )

    calls: list[tuple[list[str], dict[str, Any]]] = []

    def _fake_ok(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((list(argv), dict(kwargs)))
        return subprocess.CompletedProcess(argv, 0, stdout="Running\n", stderr="")

    monkeypatch.setattr(windows_duties.subprocess, "run", _fake_ok)

    # 1. Hostile ambient WSL_INTEROP: stripped from child env copy; caller dict and os.environ stay unmutated.
    hostile = tmp_path / "hostile_interop"
    hostile.write_text("", encoding="utf-8")
    explicit_env = {**systemd_env, "WSL_INTEROP": str(hostile)}
    res_explicit = windows_duties._default_run_windows(
        [windows_duties.WINDOWS_POWERSHELL, "-Command", "ok"],
        env=explicit_env,
    )
    assert res_explicit["ok"] is True
    assert "WSL_INTEROP" not in calls[-1][1]["env"]
    assert explicit_env["WSL_INTEROP"] == str(hostile)

    monkeypatch.setenv("WSL_INTEROP", str(hostile))
    res_ambient = windows_duties._default_run_windows(
        [windows_duties.WINDOWS_POWERSHELL, "-Command", "ok"],
        env=None,
    )
    assert res_ambient["ok"] is True
    assert "WSL_INTEROP" not in calls[-1][1]["env"]
    assert os.environ["WSL_INTEROP"] == str(hostile)

    # 2. Absence of canonical owner (/run/WSL/1_interop absent) with foreign sockets present: zero glob, zero injection.
    monkeypatch.delenv("WSL_INTEROP", raising=False)
    real_is_dir = Path.is_dir
    real_exists = Path.exists
    real_glob = Path.glob
    glob_calls: list[tuple[str, str]] = []

    def _spy_glob(p: Path, pattern: str) -> Any:
        glob_calls.append((str(p), pattern))
        if str(p) == "/run/WSL":
            return [Path("/run/WSL/999_interop"), Path("/run/WSL/2123_interop")]
        return real_glob(p, pattern)

    with monkeypatch.context() as mp:
        mp.setattr(Path, "is_dir", lambda p: True if str(p) == "/run/WSL" else real_is_dir(p))
        mp.setattr(
            Path,
            "exists",
            lambda p: (
                False
                if str(p) == "/run/WSL/1_interop"
                else (True if str(p) in {"/run/WSL/999_interop", "/run/WSL/2123_interop"} else real_exists(p))
            ),
        )
        mp.setattr(Path, "glob", _spy_glob)
        res_no_owner = windows_duties._default_run_windows(
            [windows_duties.TAILSCALE_EXE, "serve", "status", "--json"],
            env=systemd_env,
        )
    assert res_no_owner["ok"] is True
    assert glob_calls == []
    assert "WSL_INTEROP" not in calls[-1][1]["env"]

    # 3. Honest fail-closed propagation on interop unavailability (non-zero /init exit and OSError ENOEXEC).
    def _fail_nonzero(argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            argv,
            1,
            stdout="",
            stderr="UtilConnectUnix: /run/WSL/1_interop: No such file or directory",
        )

    def _fail_enoexec(_argv: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise OSError(errno.ENOEXEC, "Exec format error")

    for fake_fail, expected_rc, expected_text in (
        (_fail_nonzero, 1, "UtilConnectUnix"),
        (_fail_enoexec, None, "Exec format error"),
    ):
        monkeypatch.setattr(windows_duties.subprocess, "run", fake_fail)
        direct = windows_duties._default_run_windows(
            [windows_duties.WINDOWS_POWERSHELL, "-Command", "ok"],
            env=systemd_env,
        )
        assert direct["ok"] is False
        assert direct["returncode"] is expected_rc
        assert expected_text in str(direct["error"])
        assert len(str(direct["error"])) <= 240

        heal_store = _memory_store()
        try:
            heal_res = oc_engine.access_heal(heal_store, clock=lambda: 7000.0)
            assert heal_res["ok"] is True
            assert heal_res["repairs"] == []
            assert heal_res["results"][0]["notice_result"]["published"] is True
            head = Room.over(heal_store).unit_notice("windows", "tailscale")["data"]
            assert head["meaning"] == "fault"
            assert head["reason"] == "read_unavailable"
            assert expected_text in str(head["error_code"])
        finally:
            heal_store.close()

        watch_store = _memory_store()
        try:
            watch_res = oc_engine.windows_watch(
                watch_store,
                read_nexus=lambda **_kw: {"ok": True, "ping_ok": True, "endpoint_count": 1},
                clock=lambda: 7100.0,
            )
            assert watch_res["ok"] is True
            by_unit = {o["unit"]: o for o in watch_res["observations"]}
            for unit in (
                "tailscale",
                "tailscale-443",
                "tailscale-8501",
                "tailscale-8505",
                "oc-tripwire-e",
                "wsl-backup-watchdog",
            ):
                assert by_unit[unit]["action"] == "read_unavailable"
                assert by_unit[unit]["notice_result"]["published"] is True
                head = Room.over(watch_store).unit_notice("windows", unit)["data"]
                assert head["meaning"] == "fault"
                assert head["reason"] == "read_unavailable"
                assert expected_text in str(head["error_code"])
        finally:
            watch_store.close()


def test_workflowy_tab_real_replace_tab_fails_closed_on_interop_unavailable_and_suppresses_repeat_opens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Revision 2: real oc_workflowy_tab.replace_tab -> open_tab fails closed to launch_failed and suppresses retries."""
    canonical_ps = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    chrome = "/mnt/c/Program Files/Google/Chrome/Application/chrome.exe"
    fake_profile = oc_workflowy_tab.Profile(
        Path("/mnt/c/Users/dan/AppData/Local/Google/Chrome/User Data"),
        "Default",
        "Personal",
        "dan@example.net",
    )
    real_is_file = Path.is_file
    monkeypatch.setenv("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin")
    monkeypatch.setattr(oc_workflowy_tab, "chrome_roots", lambda: [fake_profile.root])
    monkeypatch.setattr(oc_workflowy_tab, "resolve_profile", lambda _roots: fake_profile)
    monkeypatch.setattr(
        Path,
        "is_file",
        lambda p: True if str(p) in {chrome, canonical_ps} else real_is_file(p),
    )

    failures = (
        subprocess.CalledProcessError(
            1,
            [canonical_ps],
            output="",
            stderr="UtilConnectUnix: /run/WSL/1_interop: No such file or directory",
        ),
        OSError(errno.ENOEXEC, "Exec format error"),
    )
    for exc in failures:
        store = _memory_store()
        run_calls: list[tuple[list[str], dict[str, Any]]] = []
        try:
            def _raise_interop(argv: list[str], _exc: Exception = exc, **kwargs: Any) -> Any:
                run_calls.append((list(argv), dict(kwargs)))
                raise _exc

            monkeypatch.setattr(oc_workflowy_tab.subprocess, "run", _raise_interop)

            r1 = oc_engine.workflowy_tab(
                store,
                wf_factory=lambda: _FakeBroker(
                    _broker_reply(endpoints=0),
                    _broker_reply(endpoints=0),
                    _broker_reply(endpoints=0),
                ),
                clock=lambda: 8000.0,
            )
            assert len(run_calls) == 1
            assert "WSL_INTEROP" not in run_calls[0][1]["env"]
            assert r1["action"] == "launch_failed"
            assert r1["launched"] is False
            assert r1["notice_result"]["published"] is True
            head = Room.over(store).unit_notice("windows", "workflowy-tab")["data"]
            assert head["meaning"] == "fault"
            assert head["reason"] == "infrastructure_failed"
            assert json.loads(head["native_facts_json"])["attempt_state"] == "launch_failed"

            r2 = oc_engine.workflowy_tab(
                store,
                wf_factory=lambda: _FakeBroker(_broker_reply(endpoints=0)),
                clock=lambda: 8300.0,
            )
            assert r2["action"] == "suppressed"
            assert r2["launched"] is False
            assert r2["notice_result"]["published"] is False
            assert r2["notice_result"]["action"] == "unchanged_fault"
            assert len(run_calls) == 1
        finally:
            store.close()
