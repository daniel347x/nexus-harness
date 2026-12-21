"""Locked containment proof: only fake systemd, kernel cgroups and native HTTP."""
from __future__ import annotations

import ast
import inspect
import os
from pathlib import Path
import socket
import subprocess
from unittest.mock import MagicMock, Mock

import pytest

import memory_cap_exec
import oc_engine
import opencode_server as s
import service_env
from engine.operations import schema as operations_schema
from engine.proxy import schema as proxy_schema
from engine.refusals import schema as refusals_schema
from engine.state import schema as state_schema
from engine.store import Store

UNIT = "oc-opencode.service"
START = ["sudo", "-n", "systemctl", "start", UNIT]
GROUP = "/engine-room.slice/oc-opencode.service"
PROPERTIES = ("ActiveState", "SubState", "Result", "MainPID", "InvocationID", "ControlGroup", "ExecMainStatus")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Record every external act; none can reach a live service."""
    state = dict(ok=True, active_state="active", sub_state="running", result="success",
                 main_pid=456, invocation_id="fixture", control_group=GROUP, exec_main_status=None)
    calls = []
    monkeypatch.setattr(s, "HOME", tmp_path)
    monkeypatch.setattr(s, "service_built", lambda: service_env.Built(env={"HOME": str(tmp_path)}, record={
        "service": "opencode", "inventory": "fixture", "manager": [], "starter": [],
        "built": [], "set": [], "fallback": False, "path_skipped": []}))
    monkeypatch.setattr(s, "service_pid", Mock(return_value=456))
    monkeypatch.setattr(oc_engine, "unit_state", Mock(return_value=state))
    monkeypatch.setattr(oc_engine, "unit_text", Mock(return_value="fixture unit\n"))
    monkeypatch.setattr(memory_cap_exec, "cgroup", Mock(return_value=GROUP))
    monkeypatch.setattr(s, "restart_proxy", lambda cfg: calls.append("proxy"))
    monkeypatch.setattr(s, "request_pty_handoff", lambda pid: (None, "fixture"))
    monkeypatch.setattr(s, "running_shell_jobs", lambda: {"sh_fixture"})
    monkeypatch.setattr(s, "stop_service_warm", lambda *args: calls.append("pidfd stop"))
    monkeypatch.setattr(s, "ensure_service_settings", lambda: calls.append("settings"))
    monkeypatch.setattr(s, "publish_pty_handoff", lambda ticket: calls.append("publish"))
    monkeypatch.setattr(s, "probe_candidate_config", Mock(side_effect=AssertionError("No probe")))
    monkeypatch.setattr(s, "install_files", Mock(side_effect=AssertionError("No config installation")))
    real_open = open
    monkeypatch.setattr(s, "open", lambda path, *a, **kw: real_open(tmp_path / "lock", *a, **kw), raising=False)

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return Mock(returncode=0, stdout="ok", stderr="")
    monkeypatch.setattr(s.subprocess, "run", run)
    return state, calls


def commands(calls):
    return [entry[0] for entry in calls if isinstance(entry, tuple)]


@pytest.mark.parametrize("caller", [
    "/engine-room.slice/oc-neon-fixture-g1.scope", "/init.scope",
    "/engine-room.slice/engine-room-tools.slice", "/system.slice/oc-opencode-restart.service",
])
def test_replacement_has_one_unit_start_not_a_caller_start(world, monkeypatch, caller):
    _, calls = world
    import memory_cap_host
    monkeypatch.setattr(memory_cap_host, "cgroup", lambda: caller)
    assert s.replace_service(None, warm=True, cfg={}) == (456, None)
    assert commands(calls)[-1] == START
    assert sum(cmd == START for cmd in commands(calls)) == 1
    assert not any(cmd[:3] == [str(s.BINARY), "service", "start"] for cmd in commands(calls))
    oc_engine.unit_state.assert_called_once_with(UNIT, properties=PROPERTIES)
    s.service_pid.assert_called_once_with()
    memory_cap_exec.cgroup.assert_called_once_with(456)
    assert "timeout" not in calls[-1][1]


@pytest.mark.parametrize("warm,ticket,stop", [(False, False, "native"), (False, True, "pidfd"), (True, False, "pidfd")])
def test_install_precedes_old_stop_and_start(world, monkeypatch, warm, ticket, stop):
    _, calls = world
    if ticket:
        monkeypatch.setattr(s, "request_pty_handoff", lambda pid: ({"ticket": "fixture"}, "prepared"))
    s.replace_service(123, warm=warm, cfg={})
    cmds = commands(calls)
    assert cmds[:3] == oc_engine.install_commands(unit_names=(UNIT,))
    stop_index = calls.index("pidfd stop") if stop == "pidfd" else next(
        i for i, item in enumerate(calls) if isinstance(item, tuple) and item[0] == [str(s.BINARY), "service", "stop"])
    assert stop_index > 2
    assert cmds[-1] == START
    assert not any("restart" in cmd for cmd in cmds)


@pytest.mark.parametrize("failed_at", ["tee", "chmod", "daemon-reload"])
def test_install_failure_stops_nothing(world, monkeypatch, failed_at):
    _, calls = world
    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        return Mock(returncode=1 if failed_at in argv else 0, stdout="", stderr="fixture denial")
    monkeypatch.setattr(s.subprocess, "run", run)
    with pytest.raises(RuntimeError, match="opencode_unit_install_failed"):
        s.replace_service(123, warm=True, cfg={})
    assert "pidfd stop" not in calls and "proxy" not in calls and "settings" not in calls
    assert START not in commands(calls)


@pytest.mark.parametrize("changes,group,pid,rc,error", [
    ({"active_state": "failed", "main_pid": None, "result": "exit-code", "exec_main_status": "124"}, GROUP, None, 1,
     "opencode_start_timed_out"),
    ({"active_state": "failed", "main_pid": None, "result": "exit-code", "exec_main_status": "1"}, GROUP, None, 1,
     "opencode_start_failed"),
    ({"main_pid": 999}, GROUP, 456, 0, "server_container_mismatch"),
    ({"main_pid": None}, GROUP, 456, 0, "server_container_mismatch"),
    ({}, "/engine-room.slice/oc-neon-fixture-g1.scope", 456, 0, "server_container_mismatch"),
    ({}, "/init.scope", 456, 0, "server_container_mismatch"),
    ({}, "/engine-room.slice/engine-room-tools.slice", 456, 0, "server_container_mismatch"),
    ({}, "/system.slice/oc-opencode-restart.service", 456, 0, "server_container_mismatch"),
    ({"control_group": None}, GROUP, 456, 0, "opencode_start_not_known"),
    ({"ok": False}, GROUP, 456, 0, "opencode_start_not_known"),
    ({"active_state": "inactive"}, GROUP, 456, 0, "opencode_start_not_known"),
    ({}, None, 456, 0, "opencode_start_not_known"),
    ({}, GROUP, None, 0, "opencode_start_not_known"),
    ({}, GROUP, 456, 1, "opencode_start_not_known"),
])
def test_start_outcomes_never_retry(world, tmp_path, monkeypatch, changes, group, pid, rc, error):
    state, calls = world
    state.update(changes)
    s.service_pid.return_value = pid
    if pid is None:
        s.service_pid.side_effect = ConnectionRefusedError("No native server")
    memory_cap_exec.cgroup.return_value = group
    if group is None:
        memory_cap_exec.cgroup.side_effect = OSError("Unreadable cgroup")
    monkeypatch.setattr(s.subprocess, "run", lambda argv, **kw: (
        calls.append((list(argv), kw)) or Mock(returncode=rc, stdout="", stderr="not classified")))
    exception = TimeoutError if error.endswith("timed_out") else (
        s.RestartOutcomeUncertainError if error.endswith("not_known") else RuntimeError)
    with pytest.raises(exception, match=error):
        s.start_service()
    assert commands(calls) == [START]
    s.service_pid.assert_called_once()
    oc_engine.unit_state.assert_called_once()
    # The actual drain keeps every start outcome not known after the old-stop boundary.
    calls.clear()
    s.service_pid.reset_mock()
    oc_engine.unit_state.reset_mock()
    def operation(args, *, on_restart_start=None, **kwargs):
        on_restart_start()
        return s.start_service()
    monkeypatch.setattr(s, "_run_service_operation", operation)
    boot = tmp_path / "boot"
    boot.write_text("boot-fixture\n")
    proc = tmp_path / "proc"
    proc.mkdir()
    with Store.open(tmp_path / "engine.sqlite3", create=True) as store:
        for schema in (state_schema, proxy_schema, refusals_schema, operations_schema):
            schema.ensure(store)
        with store.write("state") as tx:
            tx.execute("INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, covered_seq, started_at, close_on_done) "
                       "VALUES ('cc-primary', 'claude', 'manager', 'role:primary', 430, 1, 0, 90.0, 0)")
        with store.write("operations") as tx:
            tx.execute("INSERT INTO opencode_restart_requests (id, requested_by, requested_at, admission_state) "
                       "VALUES ('request-fixture', 'cc-primary', 100.0, 'ready')")
        result = s.drain_ready_opencode_restarts(invocation_id="fixture", store=store,
                                                 boot_id_path=boot, proc_root=proc, now=101.0,
                                                 notifier=lambda *a: None)
        assert result["status"] == "not known"
        assert s.read_restart_request_status(request_id="request-fixture", store=store)["effective_state"] == "not known"
    assert commands(calls) == [START]


def test_start_timeout_from_raw_systemctl_show_never_retries(monkeypatch):
    """Exercise the real unit parser, whose ExecMainStatus is a string, not an integer."""
    show = ["systemctl", "show"]
    for prop in PROPERTIES:
        show.extend(["-p", prop])
    show.append(UNIT)
    calls = []

    def run(argv, **kwargs):
        calls.append(list(argv))
        if argv == START:
            return Mock(returncode=1, stdout="", stderr="not classified")
        assert argv == show
        return Mock(returncode=0, stderr="", stdout=(
            "ActiveState=failed\nSubState=failed\nResult=exit-code\nMainPID=0\n"
            f"InvocationID=fixture\nControlGroup={GROUP}\nExecMainStatus=124\n"))

    monkeypatch.setattr(s.subprocess, "run", run)
    native_pid = Mock(side_effect=ConnectionRefusedError("No native server"))
    monkeypatch.setattr(s, "service_pid", native_pid)
    cgroup = Mock(side_effect=AssertionError("No native pid to inspect"))
    monkeypatch.setattr(memory_cap_exec, "cgroup", cgroup)
    with pytest.raises(TimeoutError, match="^opencode_start_timed_out$"):
        s.start_service()
    assert calls == [START, show]
    native_pid.assert_called_once_with()
    cgroup.assert_not_called()


@pytest.mark.parametrize("failure,expected", [("success", 0), ("nonzero", 1), ("timeout", 124), ("http", 1)])
def test_unit_start_native_readiness_and_one_notification(world, tmp_path, monkeypatch, failure, expected):
    _, calls = world
    address = str(tmp_path / "notify.sock")
    monkeypatch.setenv("NOTIFY_SOCKET", address)
    monkeypatch.setattr(s.fcntl, "flock", Mock(side_effect=AssertionError("No lock inside ExecStart")))
    notified = MagicMock()
    monkeypatch.setattr(s.socket, "socket", notified)
    def run(argv, **kwargs):
        calls.append((list(argv), kwargs))
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, 120)
        return Mock(returncode=1 if failure == "nonzero" else 0, stdout="", stderr="")
    monkeypatch.setattr(s.subprocess, "run", run)
    if failure == "http":
        s.service_pid.side_effect = RuntimeError("Native read failed")
    assert s.main(["--unit-start"]) == expected
    assert commands(calls) == [[str(s.BINARY), "service", "start"]]
    assert calls[0][1]["timeout"] == 120
    assert calls[0][1]["env"] == s.service_env()
    assert "NOTIFY_SOCKET" not in calls[0][1]["env"]
    if failure == "success":
        notified.assert_called_once_with(socket.AF_UNIX, socket.SOCK_DGRAM)
        notified.return_value.__enter__.return_value.sendto.assert_called_once_with(b"MAINPID=456\nREADY=1", address)
    else:
        notified.assert_not_called()
    if failure in ("nonzero", "timeout"):
        s.service_pid.assert_not_called()


def test_unit_start_refuses_missing_notify_socket_before_anything(world, monkeypatch):
    _, calls = world
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert callable(getattr(s, "unit_start", None))
    assert s.main(["--unit-start"]) == 2
    assert calls == []
    s.service_pid.assert_not_called()


@pytest.mark.parametrize("pid,contained,late", [(456, True, False), (456, False, False),
                                             (None, True, False), (456, False, True)])
def test_boot_start_checks_existing_server_or_installs_and_starts(world, pid, contained, late):
    state, calls = world
    s.service_pid.return_value = pid
    if pid is None:
        s.service_pid.side_effect = [ConnectionRefusedError("Absent"), 456]
    if not contained:
        state["main_pid"] = 999
    if late:
        state.update(active_state="failed", main_pid=None, result="exit-code", exec_main_status="124")
    if contained:
        assert s.cli_main(["--start"]) == 0
    else:
        with pytest.raises(RuntimeError, match="server_container_mismatch"):
            s.main(["--start"])
    cmds = commands(calls)
    if pid is None:
        assert cmds == [*oc_engine.install_commands(unit_names=(UNIT,)), START]
    else:
        assert cmds == []
    assert "pidfd stop" not in calls
    s.probe_candidate_config.assert_not_called()
    s.install_files.assert_not_called()


def test_unit_template_and_selected_install_are_exact(monkeypatch):
    text = oc_engine.unit_text(UNIT, user="fixture", home="/fixture", uid=123)
    entry = oc_engine.stable_entry("", origin=oc_engine.__file__)
    assert text == (
        "[Unit]\nDescription=OpenCode background service (opencode serve --service), started only by opencode_server.start_service\n"
        "After=network.target\n[Service]\nType=notify\nNotifyAccess=main\n"
        "User=fixture\nGroup=fixture\nEnvironment=HOME=/fixture\nWorkingDirectory=/fixture\n"
        "Slice=engine-room.slice\n# The server's MCP children and any opencode-pty daemon it forks stay alive here.\n"
        "KillMode=process\nRestart=no\nTimeoutStartSec=infinity\n"
        f'ExecStart=/bin/bash "{entry}/scripts/restart_oc_server.sh" --unit-start\n')
    assert UNIT in oc_engine.UNITS
    commands = oc_engine.install_commands(unit_names=(UNIT,))
    assert len(commands) == 3 and all("enable" not in command for command in commands)


def test_native_starters_are_only_in_unit_or_isolated_check():
    tree = ast.parse(Path(s.__file__).read_text())
    assert not any(isinstance(node, ast.Name) and node.id == "host_argv" for node in ast.walk(tree))
    for node in ast.walk(tree):
        if isinstance(node, ast.List):
            atoms = [item.value for item in node.elts if isinstance(item, ast.Constant)]
            assert atoms[-2:] != ["service", "restart"]
    root = Path(s.__file__).parent
    upgrade = (root / "oc_upgrade.sh").read_text()
    assert '"$BIN" api' not in upgrade and "from oc_client import oc_info" in upgrade
    assert "host_argv" not in (root / "memory_cap_host.py").read_text()
    check = (root / "oc_warm_handoff_check.py").read_text()
    assert "start_fn=" in check


def test_check_only_start_adapter_skips_production_owner(world):
    _, calls = world
    starter = Mock(return_value=456)
    assert "start_fn" in inspect.signature(s.replace_service).parameters
    assert s.replace_service(None, warm=True, cfg={}, start_fn=starter) == (456, None)
    starter.assert_called_once_with()
    assert commands(calls) == []
    oc_engine.unit_state.assert_not_called()


def test_boot_and_wrapper_route_to_nonrefreshing_owner():
    scripts = Path(s.__file__).parent
    boot = (scripts / "start_after_reboot.sh").read_text()
    assert 'bash "$HERE/restart_oc_server.sh" --start' in boot
    assert "memory_cap_host.py" not in boot and '"$OPENCODE_BIN" service start' not in boot
    wrapper = (scripts / "restart_oc_server.sh").read_text()
    assert "--unit-start|--start)" in wrapper and "_roc_refresh=0" in wrapper
