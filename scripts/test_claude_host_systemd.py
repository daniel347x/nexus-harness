"""KCOMXG: production start, notify exec, and warm lifetime without a live unit."""
from __future__ import annotations

import asyncio
import configparser
import inspect
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import textwrap
from types import SimpleNamespace

import pytest

import _test_u3_host_fixture
import memory_cap_exec
import oc_engine
from claude_headless import host as host_mod, restart, restart_record
from claude_headless.store import Store
from engine.state import schema
from engine.store import Store as EngineStore

HERE = Path(__file__).resolve().parent
TEMPLATE = "oc-claude-host@.service"
WITNESS = {"pid": 61234, "pid_start": 1234, "boot_id": "test-boot"}


class Systemd:
    """Fake manager at the command boundary, driven by the actual unit properties."""

    def __init__(self, monkeypatch, *, result="success", active="active", rc=0):
        self.calls = []
        self.result, self.active, self.rc = result, active, rc
        self.cgroup = "/engine.slice/engine-room.slice/oc-neon-caller-g1.scope"
        self.control_group = None
        self.cgroup_reads = []
        self.unit = None
        self.text = None
        self.starts = 0
        self.reads = 0
        monkeypatch.setattr(restart.subprocess, "run", self.run)
        monkeypatch.setattr(restart.subprocess, "Popen", self.no_popen)
        monkeypatch.setattr(
            memory_cap_exec, "cgroup", lambda pid="self": self.cgroup_reads.append(pid) or self.cgroup,
        )
        monkeypatch.setattr(oc_engine, "stable_entry", lambda rel, **kw: HERE.parent / rel)

    def no_popen(self, *args, **kwargs):
        raise AssertionError("Production host start reached Popen")

    def run(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        assert "timeout" not in kwargs
        if argv[:3] == ["sudo", "-n", "tee"]:
            self.text = kwargs["input"]
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            self.starts += 1
            self.unit = argv[4]
            assert self.text is not None
            self.control_group = f"/engine.slice/engine-room.slice/{self.unit}"
            self.cgroup = self.control_group
            return SimpleNamespace(returncode=self.rc, stdout="", stderr="Misleading message text")
        if argv[:2] == ["systemctl", "show"]:
            self.reads += 1
            assert argv[-1] == self.unit
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    f"ActiveState={self.active}\nSubState={'running' if self.active == 'active' else 'failed'}\n"
                    f"Result={self.result}\nMainPID={WITNESS['pid'] if self.active == 'active' else 0}\n"
                    "InvocationID=test-invocation\n"
                    + (f"ControlGroup={self.control_group}\n"
                       if "ControlGroup" in argv and self.control_group is not None else "")
                ),
                stderr="",
            )
        assert argv[:3] == ["sudo", "-n", "chmod"] or argv == ["sudo", "-n", "systemctl", "daemon-reload"]
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def start(tmp_path, **kwargs):
    return restart.start_host(
        root=tmp_path / "host",
        socket_path=tmp_path / "h.sock",
        operation_id="the-held-operation",
        target_commit="a" * 40,
        capture_witness_fn=lambda pid: dict(WITNESS),
        **kwargs,
    )


def test_production_start_from_neon_scope_uses_instance_notify_and_no_pipe(tmp_path, monkeypatch):
    manager = Systemd(monkeypatch)
    monkeypatch.setattr(restart.os, "pipe", lambda: pytest.fail("Production start opened a ready pipe"))
    with Store(tmp_path / "host") as store:
        restart_record.create_operation(
            store, operation_id="stranded-start", kind="warm", target_commit="b" * 40
        )
        restart_record.set_phase(store, "stranded-start", "starting_new")
    report = start(tmp_path)
    assert report["phase"] == "completed"
    assert report["new_host"] == WITNESS
    assert report["ready"]["operation_id"] == "the-held-operation"
    assert manager.unit == "oc-claude-host@the-held-operation.service"
    assert manager.cgroup == manager.control_group == f"/engine.slice/engine-room.slice/{manager.unit}"
    assert manager.reads == manager.starts == 1
    assert "--operation-id %i" in manager.text
    assert "--_ready-fd" not in manager.text
    assert restart_record.read_operations(tmp_path / "host", "stranded-start")["phase"] == "starting_new"


@pytest.mark.parametrize("kind", ["start", "warm", "account"])
def test_nested_systemd_control_group_completes_with_successor_witness(tmp_path, monkeypatch, kind):
    """The real start and unit reader use the manager's path, not a reconstructed slice path."""
    from test_u3_restart_account_switch import _setup_accounts_fixture

    manager = Systemd(monkeypatch)
    options = {}
    engine = None
    if kind == "account":
        fixture = _setup_accounts_fixture(tmp_path)
        engine = fixture["engine_store"]
        options = {key: fixture[key] for key in (
            "engine_store", "registry_file", "auth_reader", "profile_reader",
        )}
        options.update(account_target="work", expected_active="personal")

    def capture(pid):
        assert pid == WITNESS["pid"]
        assert manager.starts == manager.reads == 1
        row = restart_record.read_operations(tmp_path / "host", "nested-slice-operation")
        assert row["phase"] == "starting_new" and row["new_host_pid"] is None
        return dict(WITNESS)

    try:
        report = restart.run_restart(
            kind, root=tmp_path / "host", socket_path=tmp_path / "h.sock",
            operation_id="nested-slice-operation", target_commit="a" * 40,
            health_fn=lambda: {"host_pid": 42,
                               "process_witness": {"pid": 42, "pid_start": 7, "boot_id": "old"},
                               "operation_id": "old-operation"},
            open_pidfd_fn=lambda *args: ("gone", None),
            read_process_fn=lambda *args: "gone",
            capture_witness_fn=capture,
            **options,
        )
    finally:
        if engine is not None:
            engine.close()
    assert report["phase"] == "completed" and report["new_host"] == WITNESS
    assert report["ready"]["operation_id"] == "nested-slice-operation"
    row = restart_record.read_operations(tmp_path / "host", "nested-slice-operation")
    assert row["phase"] == "completed" and row["new_host_pid"] == WITNESS["pid"]
    assert manager.control_group == manager.cgroup
    assert manager.cgroup != f"/engine-room.slice/{manager.unit}"
    assert manager.cgroup_reads == [WITNESS["pid"]]
    show = [argv for argv, _ in manager.calls if argv[:2] == ["systemctl", "show"]]
    assert show == [[
        "systemctl", "show", "-p", "ActiveState", "-p", "SubState", "-p", "Result",
        "-p", "MainPID", "-p", "InvocationID", "-p", "ControlGroup", manager.unit,
    ]]
    assert manager.starts == manager.reads == 1
    if kind == "account":
        assert report["selection_answer"] == "committed"


def test_install_and_reload_precede_verified_old_main_stop(tmp_path, monkeypatch):
    manager = Systemd(monkeypatch)
    events = []
    real_run = manager.run

    def run(argv, **kwargs):
        if argv[-1] == "daemon-reload":
            events.append("reload")
        if argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            events.append("start")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(restart.subprocess, "run", run)
    read_fd, write_fd = os.pipe()
    os.close(write_fd)
    report = restart.warm_restart(
        root=tmp_path / "host", socket_path=tmp_path / "h.sock",
        operation_id="warm-held-id", target_commit="a" * 40,
        health_fn=lambda: {"host_pid": 42, "process_witness": {"pid": 42, "pid_start": 7, "boot_id": "old"},
                           "operation_id": "old-popen-id-not-a-unit"},
        open_pidfd_fn=lambda *a: (events.append("pidfd") or ("alive", read_fd)),
        signal_pidfd_fn=lambda fd, sig: events.append(("signal", sig)),
        wait_pidfd_fn=lambda fd: events.append("exit"),
        read_process_fn=lambda *a: events.append("gone") or "gone",
        capture_witness_fn=lambda pid: dict(WITNESS),
        notice_fn=lambda words: None,
    )
    assert report["phase"] == "completed"
    assert events == ["reload", "pidfd", ("signal", signal.SIGTERM), "exit", "gone", "start"]
    assert not any("stop" in argv or "enable" in argv for argv, _ in manager.calls)


@pytest.mark.parametrize(("result", "expected"), [
    ("resources", "spawn_failed"),
    ("exit-code", "ready_pipe_eof"),
    ("signal", "ready_pipe_eof"),
    ("protocol", "ready_pipe_eof"),
])
def test_definitive_start_failure_uses_unit_result_and_existing_error_writer(
    tmp_path, monkeypatch, result, expected
):
    manager = Systemd(monkeypatch, result=result, active="failed", rc=1)
    with pytest.raises(restart.RestartError) as raised:
        start(tmp_path)
    assert raised.value.code == expected
    assert raised.value.code in restart._NEW_HOST_DIED_CODES
    row = restart_record.read_operations(tmp_path / "host", "the-held-operation")
    assert row["phase"] == "failed_uncertain"
    assert row["error"].startswith(expected + ":")
    assert manager.starts == manager.reads == 1


@pytest.mark.parametrize("lost", [True, False])
def test_unknown_start_outcome_cannot_trigger_plain_start(tmp_path, monkeypatch, lost):
    manager = Systemd(monkeypatch, active="activating", rc=1)
    run = manager.run

    def incomplete(argv, **kwargs):
        if lost and argv[:4] == ["sudo", "-n", "systemctl", "start"]:
            manager.starts += 1
            manager.unit = argv[4]
            raise OSError("Lost command outcome")
        return run(argv, **kwargs)

    monkeypatch.setattr(restart.subprocess, "run", incomplete)
    with pytest.raises(restart.RestartError) as raised:
        start(tmp_path)
    assert raised.value.code not in restart._NEW_HOST_DIED_CODES
    assert manager.starts == manager.reads == 1


def test_unavailable_unit_read_is_not_a_definitive_spawn_failure(tmp_path, monkeypatch):
    manager = Systemd(monkeypatch, rc=1)
    monkeypatch.setattr(oc_engine, "unit_state", lambda *a, **kw: {"ok": False, "error": "Unavailable"})
    with pytest.raises(restart.RestartError) as raised:
        start(tmp_path)
    assert raised.value.code not in restart._NEW_HOST_DIED_CODES
    assert manager.starts == 1


def test_successor_witness_is_written_after_notify_and_before_completed(tmp_path, monkeypatch):
    manager = Systemd(monkeypatch)
    phases = []

    def capture(pid):
        assert manager.reads == 1
        row = restart_record.read_operations(tmp_path / "host", "the-held-operation")
        assert row["new_host_pid"] is None
        assert row["phase"] == "starting_new"
        return dict(WITNESS)

    report = restart.start_host(
        root=tmp_path / "host", socket_path=tmp_path / "h.sock",
        operation_id="the-held-operation", target_commit="a" * 40,
        capture_witness_fn=capture, phase_hook=phases.append,
    )
    assert phases == ["planned", "starting_new", "completed"]
    assert report["new_host"] == WITNESS


def test_template_install_uses_existing_command_owner_without_enabling():
    commands = oc_engine.install_commands(unit_names=(TEMPLATE,))
    assert commands == [
        ["sudo", "-n", "tee", f"/etc/systemd/system/{TEMPLATE}"],
        ["sudo", "-n", "chmod", "0644", f"/etc/systemd/system/{TEMPLATE}"],
        ["sudo", "-n", "systemctl", "daemon-reload"],
    ]


def test_rendered_template_warm_children_survive_main_exit_and_unit_stop():
    text = oc_engine.unit_text(TEMPLATE, user="fixture", home="/fixture", uid=123)
    unit = configparser.ConfigParser(interpolation=None, strict=False)
    unit.read_string(text)
    service = unit["Service"]
    assert service["Type"] == "notify" and service["NotifyAccess"] == "main"
    assert service["Slice"] == "engine-room.slice"
    assert service["Restart"] == "no" and service["TimeoutStartSec"] == "infinity"
    assert service["User"] == service["Group"] == "fixture"
    assert "--operation-id %i" in service["ExecStart"]
    assert "WantedBy" not in text

    def stop(mode):
        # Fake systemd cgroup, not process sessions: setsid does not remove members.
        population = {"main": {"alive": True, "setsid": False},
                      "warm-child": {"alive": True, "setsid": True}}
        population["main"]["alive"] = False  # The host-main pidfd handoff.
        for name, process in population.items():
            if mode == "control-group" or name == "main":
                process["alive"] = False
        return population["warm-child"]["alive"]

    assert stop("control-group") is False
    assert stop(service["KillMode"]) is True


@pytest.mark.parametrize("kill_mode", ["control-group", "template"])
def test_fake_systemd_stop_respects_template_for_real_setsid_fixture_processes(tmp_path, kill_mode):
    """Only disposable test processes are signalled; systemd and their cgroup membership are fakes."""
    unit = configparser.ConfigParser(interpolation=None)
    unit.read_string(oc_engine.unit_text(TEMPLATE))
    mode = unit["Service"]["KillMode"] if kill_mode == "template" else kill_mode
    # The fake cgroup records its members when born, never discovers them by scanning.
    members = [
        subprocess.Popen([sys.executable, "-c", "import signal; signal.pause()"], start_new_session=True)
        for _ in range(2)
    ]
    scope = tmp_path / "fake-cgroup"
    scope.mkdir()
    (scope / "cgroup.procs").write_text("".join(f"{member.pid}\n" for member in members))
    try:
        assert all(os.getsid(member.pid) == member.pid for member in members)
        targets = [members[0].pid] if mode == "process" else [
            int(pid) for pid in (scope / "cgroup.procs").read_text().splitlines()
        ]
        for pid in targets:
            fd = os.pidfd_open(pid)
            try:
                signal.pidfd_send_signal(fd, signal.SIGTERM)
            finally:
                os.close(fd)
        members[0].wait(timeout=5)
        if mode == "control-group":
            members[1].wait(timeout=5)
            assert members[1].returncode == -signal.SIGTERM
        else:
            assert members[1].poll() is None
    finally:
        for member in members:
            if member.poll() is None:
                member.terminate()
            member.wait(timeout=5)


def test_claude_host_exec_carries_notify_socket(tmp_path):
    """Run the real serve environment re-exec, replacing only host work and OS source inputs."""
    wrapper = tmp_path / "exec_probe.py"
    wrapper.write_text(textwrap.dedent(f"""
        import json, os, sys
        sys.path.insert(0, {str(HERE)!r})
        import claude_host, service_env
        service_env._read_manager_env = lambda: {{"PATH": "/usr/bin:/bin"}}
        service_env._is_wsl = lambda: False
        class Probe:
            def __init__(self, *args, **kwargs): pass
            async def serve(self):
                print(json.dumps({{"notify": os.environ.get("NOTIFY_SOCKET"),
                                  "caller": os.environ.get("OPENCODE_SESSION_ID"),
                                  "built": "--env-built" in sys.argv}}))
        claude_host.Host = Probe
        raise SystemExit(claude_host.main(reexec_env=True))
    """))
    env = dict(os.environ, NOTIFY_SOCKET=str(tmp_path / "notify.sock"), OPENCODE_SESSION_ID="caller-session")
    done = subprocess.run([sys.executable, str(wrapper), "serve"], env=env, capture_output=True, text=True, check=True)
    after_exec = json.loads(done.stdout)
    assert after_exec == {"notify": env["NOTIFY_SOCKET"], "caller": None, "built": True}


def test_host_serve_notifies_after_binding_with_test_socket(tmp_path, monkeypatch):
    notify_path = tmp_path / "notify.sock"
    receiver = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    receiver.bind(str(notify_path))
    receiver.setblocking(False)
    monkeypatch.setenv("NOTIFY_SOCKET", str(notify_path))
    eng = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    schema.ensure(eng)
    host = host_mod.Host(tmp_path / "host", tmp_path / "h.sock", engine_store=eng, operation_id="notify-id")

    async def scenario():
        task = asyncio.create_task(host.serve())
        try:
            message = await asyncio.wait_for(asyncio.get_running_loop().sock_recv(receiver, 1024), 3)
            assert message == b"READY=1"
            assert host.server is not None and host.socket_path.is_socket()
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        receiver.close()
        host.close_stores()
        eng.close()


def test_production_spawn_source_has_no_host_popen_or_escape():
    source = inspect.getsource(restart._default_spawn_host)
    assert "Popen" not in source
    assert "host_argv" not in source and "escape_host" not in source


@pytest.mark.parametrize("old_operation", [None, "", " "])
def test_missing_old_operation_id_refuses_without_stopping_or_installing(tmp_path, monkeypatch, old_operation):
    manager = Systemd(monkeypatch)
    with pytest.raises(restart.RestartRefused) as raised:
        restart.warm_restart(
            root=tmp_path / "host", socket_path=tmp_path / "h.sock", target_commit="a" * 40,
            health_fn=lambda: {"host_pid": WITNESS["pid"], "process_witness": WITNESS,
                               "operation_id": old_operation},
        )
    assert raised.value.code == "old_host_operation_id_missing"
    assert manager.calls == []


def test_failed_template_reload_leaves_old_host_untouched(tmp_path, monkeypatch):
    manager = Systemd(monkeypatch)
    run = manager.run

    def refuse_reload(argv, **kwargs):
        if argv[-1] == "daemon-reload":
            return SimpleNamespace(returncode=1, stdout="", stderr="Refused")
        return run(argv, **kwargs)

    monkeypatch.setattr(restart.subprocess, "run", refuse_reload)
    with pytest.raises(restart.RestartError) as raised:
        restart.warm_restart(
            root=tmp_path / "host", socket_path=tmp_path / "h.sock", target_commit="a" * 40,
            operation_id="reload-refusal",
            health_fn=lambda: {"host_pid": WITNESS["pid"], "process_witness": WITNESS, "operation_id": "old"},
            open_pidfd_fn=lambda *a: pytest.fail("Old host was stopped before completed daemon-reload"),
        )
    assert raised.value.code == "host_unit_install_failed"
    assert manager.starts == 0
    assert restart_record.read_operations(tmp_path / "host", "reload-refusal")["phase"] == "failed_uncertain"


@pytest.mark.parametrize("wrong", [
    "/init.scope",
    "/engine.slice/engine-room.slice/engine-room-tools.slice/a.scope",
    "/engine.slice/engine-room.slice/oc-neon-other-g1.scope",
    "/engine-room.slice/oc-claude-host@the-held-operation.service",
])
def test_notified_host_in_wrong_container_is_not_a_successful_escape(tmp_path, monkeypatch, wrong):
    manager = Systemd(monkeypatch)
    monkeypatch.setattr(memory_cap_exec, "cgroup", lambda pid: wrong)
    with pytest.raises(restart.RestartError) as raised:
        start(tmp_path)
    assert raised.value.code == "host_container_mismatch"
    assert raised.value.code not in restart._NEW_HOST_DIED_CODES
    assert manager.starts == 1


@pytest.mark.parametrize("reported", [None, ""])
def test_missing_reported_control_group_does_not_use_a_constructed_path(tmp_path, monkeypatch, reported):
    manager = Systemd(monkeypatch)
    run = manager.run

    def omit_group(argv, **kwargs):
        if argv[:2] == ["systemctl", "show"]:
            manager.control_group = reported
        return run(argv, **kwargs)

    monkeypatch.setattr(restart.subprocess, "run", omit_group)
    monkeypatch.setattr(
        memory_cap_exec, "cgroup", lambda pid: "/engine-room.slice/oc-claude-host@the-held-operation.service",
    )
    with pytest.raises(restart.RestartError) as raised:
        start(tmp_path)
    assert raised.value.code == "host_container_mismatch"
    assert raised.value.code not in restart._NEW_HOST_DIED_CODES
    assert manager.starts == manager.reads == 1
    row = restart_record.read_operations(tmp_path / "host", "the-held-operation")
    assert row["phase"] == "failed_uncertain" and row["new_host_pid"] is None


@pytest.mark.parametrize(("first_result", "first_active", "starts"), [
    ("resources", "failed", 2),
    ("exit-code", "failed", 2),
    ("success", "activating", 1),
])
def test_cli_start_outcome_reaches_exactly_the_existing_plain_recovery(
    tmp_path, monkeypatch, first_result, first_active, starts
):
    manager = Systemd(monkeypatch, result=first_result, active=first_active, rc=1)
    run = manager.run

    def next_attempt(argv, **kwargs):
        if argv[:4] == ["sudo", "-n", "systemctl", "start"] and manager.starts:
            manager.active, manager.result, manager.rc = "active", "success", 0
        return run(argv, **kwargs)

    monkeypatch.setattr(restart.subprocess, "run", next_attempt)
    monkeypatch.setattr(restart, "_default_health", lambda path: {
        "host_pid": 42, "process_witness": {"pid": 42, "pid_start": 7, "boot_id": "old"},
        "operation_id": "old-popen-start",
    })
    monkeypatch.setattr(restart, "_open_verified_pidfd", lambda *a: ("gone", None))
    monkeypatch.setattr(restart, "_read_process", lambda *a: "gone")
    monkeypatch.setattr(restart, "_capture_witness", lambda pid: dict(WITNESS))
    monkeypatch.setattr(restart, "_resolve_target_commit", lambda *a, **kw: "a" * 40)
    notes = []
    code = restart.main(
        ["--state-root", str(tmp_path / "host"), "--socket-path", str(tmp_path / "h.sock")],
        notifier=lambda title, body: notes.append((title, body)), env={},
    )
    assert code == restart.ERROR_EXIT
    assert manager.starts == manager.reads == starts
    operations = restart_record.read_operations(tmp_path / "host")
    assert len(operations) == starts
    assert sum(row["kind"] == "start" for row in operations) == starts - 1
    if starts == 2:
        assert any(row["phase"] == "completed" for row in operations)
        assert "Plain start DONE" in notes[0][1]
    else:
        assert "Plain start" not in notes[0][1]
