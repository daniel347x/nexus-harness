"""Targeted command memory cap tests, plus an opt-in disposable systemd proof."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import signal
import subprocess
import sys

import pytest

from claude_headless import launch
from engine import identity as engine_identity
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from engine.supervision import schema as supervision_schema
import memory_cap_exec as cap
import memory_cap_host as hosts
import oc_memory_cap as watcher


REPO = Path(__file__).resolve().parent.parent
SID = "ses_proof1"
CCID = "cc-159e644c-1d08-4a65-a065-2381aa4866c1"
CALL = "b" * 32


@pytest.fixture
def receipt(tmp_path: Path):
    config = cap.Profile(tmp_path / "events")
    cap.initialize(config)
    _, scope, path = cap.scope_for(config, SID, CALL)
    record = {
        "session": SID,
        "scope": path,
        "command": "compile the fixture",
        "session_limits": list(config.session),
        "shared_limits": list(config.shared),
        "test": False,
    }
    cap.remember(config, CALL, record)
    return config, scope, path, record


def kernel_event(path: str, parent: str, *, task: str = "cc1", pid: int = 4321) -> dict:
    return {
        "_TRANSPORT": "kernel",
        "__REALTIME_TIMESTAMP": "1700000000000000",
        "MESSAGE": (
            f"oom-kill:constraint=CONSTRAINT_MEMCG,oom_memcg={parent},"
            f"task_memcg={path},task={task},pid={pid},uid=1000"
        ),
    }


def test_scope_identity_and_event_attribution(receipt):
    config, scope, path, _ = receipt
    assert cap.scope_for(config, SID, "a" * 32)[0] == cap.scope_for(config, SID, CALL)[0]
    assert cap.scope_for(config, CCID, CALL)[0] != cap.scope_for(config, SID, CALL)[0]
    assert watcher.event_command(config, {"MESSAGE": "memory.high 84"}) is None
    assert watcher.event_command(config, kernel_event("/system.slice/other.scope", "/system.slice")) is None

    event = kernel_event(path, config.parent)
    found = watcher.event_command(config, event)
    assert found is not None
    key, record = found
    assert key == CALL
    assert record["trigger"] == "shared tools limit"
    assert record["victim"] == "cc1 (PID 4321)"
    assert record["scope_unit"] == scope

    # Byte-array MESSAGE field decodes cleanly with replacement on invalid UTF-8 bytes.
    byte_array = list(event["MESSAGE"].replace("task=cc1", "task=cc\xff").encode("latin-1"))
    found_bytes = watcher.event_command(config, {**event, "MESSAGE": byte_array})
    assert found_bytes is not None
    assert found_bytes[1]["victim"] == "cc\ufffd (PID 4321)"

    # PID 1 systemd OOM line matches the exact same command key and scope unit.
    found_pid1 = watcher.event_command(
        config,
        {"_PID": "1", "UNIT": scope, "__REALTIME_TIMESTAMP": event["__REALTIME_TIMESTAMP"], "MESSAGE": watcher.SYSTEMD_OOM},
    )
    assert found_pid1 is not None
    assert found_pid1[0] == CALL
    assert found_pid1[1]["source"] == "systemd scope OOM journal"

    line = watcher.notice_text(CALL, 1700000000.0, record, {"program": "[ap:DEMO]", "socket": "[ap:SOCKET]"})
    assert all(
        word in line
        for word in (SID, "compile the fixture", "64 / 80 / 8", "160 / 192 / 24", "[ap:DEMO]", "[ap:SOCKET]", "You may wait")
    )


def test_host_escape_moves_only_current_pid_and_refuses_on_error(monkeypatch: pytest.MonkeyPatch, capfd):
    moved: list[tuple] = []
    monkeypatch.setattr(hosts, "cgroup", lambda: "/init.scope")
    monkeypatch.setattr(hosts, "move_to", lambda *args: moved.append(args))
    hosts.escape_host()
    assert not moved

    monkeypatch.setattr(hosts, "cgroup", lambda: hosts.TOOLS_PARENT + "/fixture.scope")
    hosts.escape_host()
    assert moved == [("/init.scope", os.getpid())]

    def unavailable(*_args):
        raise OSError("test migration not available")

    monkeypatch.setattr(hosts, "move_to", unavailable)
    with pytest.raises(SystemExit) as exc:
        hosts.escape_host()
    assert exc.value.code != 0
    assert "escape_failed: test migration not available" in capfd.readouterr().err


def test_claude_binds_destination_uuid_without_wrapping_mcp_or_prefix(tmp_path: Path):
    (tmp_path / "bash").symlink_to("/bin/bash")
    env = {"SHELL": "/bin/bash", "CLAUDE_CODE_SHELL_PREFIX": "operator-prefix", "WORKFLOWY_MCP_BEARER": "fixture"}
    launch.command_memory_environment(env, CCID[3:], install=tmp_path)
    assert env[cap.CLAUDE_SHELL] == str(tmp_path / "bash")
    assert env[cap.CLAUDE_ID] == CCID
    assert env[cap.REAL_SHELL] == "/bin/bash"
    assert env["CLAUDE_CODE_SHELL_PREFIX"] == "operator-prefix"
    assert env["WORKFLOWY_MCP_BEARER"] == "fixture"
    assert cap.CLAUDE_SHELL in launch.ENVELOPE_REVIEWED_PROFILE_ENV
    assert cap.REAL_SHELL not in launch.sanitize_environment(env)[0]
    shutil_env = {**env, cap.CLAUDE_SHELL: "/bin/bash"}
    launch.command_memory_environment(shutil_env, CCID[3:], install=tmp_path / "missing")
    assert shutil_env[cap.CLAUDE_SHELL] == "/bin/bash"


def test_memory_cap_install_uses_commits_dir_and_relative_symlinks_no_sidecar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    """The closure and every JSON-configured shell alias are commit-addressed relative symlinks; status verifies
    watcher commit, shim commit, published commit, closure SHA-256, journald-oc-oom.conf, and python3 -I."""
    commit, runtime_commit = "1" * 40, "2" * 40
    install_root = tmp_path / "usr/local/lib/oc-memory-cap"
    units_dir = tmp_path / "units"
    journald_dir = tmp_path / "journald"
    config = cap.Profile(tmp_path / "state", "engine-room-tools")
    monkeypatch.setattr(watcher.cap, "INSTALL_DIR", install_root)
    monkeypatch.setattr(watcher.cap, "profile", lambda: config)
    monkeypatch.setattr(watcher, "UNITS", units_dir)
    monkeypatch.setattr(watcher, "JOURNALD_DROPIN_DIR", journald_dir)

    real_run = subprocess.run

    def fake_install_run(argv, *a, **kw):
        if argv[:2] == ["/usr/bin/systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        if argv[:2] == ["/usr/bin/systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, "0\n", "")
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(watcher.subprocess, "run", fake_install_run)

    def fake_sudo(*args: str) -> None:
        command = args[0]
        if command == "/usr/bin/install":
            if "-d" in args:
                for path in args[4:]:
                    Path(path).mkdir(parents=True, exist_ok=True)
                return
            mode = args[args.index("-m") + 1]
            source, target = Path(args[-2]), Path(args[-1])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(source.read_bytes())
            target.chmod(int(mode, 8))
        elif command == "/usr/bin/ln":
            target, staging = args[-2], args[-1]
            Path(staging).unlink(missing_ok=True)
            os.symlink(target, staging)
        elif command == "/usr/bin/mv":
            os.replace(Path(args[-2]), Path(args[-1]))
        elif command == "/usr/bin/systemctl":
            return
        else:
            raise AssertionError(args)

    monkeypatch.setattr(watcher, "sudo", fake_sudo)
    install_root.mkdir(parents=True)
    legacy = install_root / "memory_cap_exec.py"
    legacy.write_text("# a legacy unversioned copy\n", encoding="utf-8")

    watcher.install(source={"commit": commit, "root": str(REPO)}, repo_root=REPO)
    shim = install_root / "commits" / commit / "memory_cap_exec.py"
    assert shim.is_file()
    for name in (*cap.aliases(REPO / "config" / "command_memory_cap.json"), "memory_cap_exec.py"):
        link = install_root / name
        assert link.is_symlink() and os.readlink(link) == f"commits/{commit}/memory_cap_exec.py"
    assert not list(install_root.rglob("source.json"))
    unit = (units_dir / "oc-memory-cap-watch.service").read_text(encoding="utf-8")
    assert f'ExecStart=/bin/bash "{watcher.launcher()}" memory_cap --watch' in unit
    assert 'ExecStopPost=/bin/bash "' in unit and '" engine stopped' in unit
    assert "Type=notify" in unit
    assert "/var/lib/opencode-companion/runtime" not in unit
    assert (journald_dir / "journald-oc-oom.conf").is_file()

    # --status reads watcher /proc cmdline commit and installed shim link commit separately.
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(120)",
            f"/var/lib/opencode-companion/runtime/opencode-companion/{runtime_commit}/scripts/oc_memory_cap.py",
        ]
    )

    def status_run(argv, *a, **kw):
        if argv[:2] == ["/usr/bin/systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        if argv[:2] == ["/usr/bin/systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, f"{child.pid}\n", "")
        return real_run(argv, *a, **kw)

    try:
        monkeypatch.setattr(watcher.subprocess, "run", status_run)
        rc = watcher.status(config, published_source={"commit": commit, "root": str(REPO)}, repo_root=REPO)
        assert rc == 1  # watcher commit != shim commit
    finally:
        child.terminate()
        child.wait(timeout=5)
    shown = capsys.readouterr().out
    assert f"watcher {runtime_commit[:8]}" in shown
    assert f"shim {commit[:8]}" in shown


REAL = pytest.mark.skipif(
    not os.environ.get("OC_MEMORY_CAP_SYSTEMD_TEST"),
    reason="requires passwordless sudo and a disposable systemd cgroup namespace",
)


def lab_command(root: Path, text: str, *, sid: str = SID, claude: bool = False):
    env = {**os.environ, cap.REAL_SHELL: "/bin/bash"}
    for name in (cap.CLAUDE_ID, "CC_CONTEXT_EXECUTION_ID", "OPENCODE_SESSION_ID", "AGY_CONTEXT_EXECUTION_ID"):
        env.pop(name, None)
    env["CC_CONTEXT_EXECUTION_ID" if claude else "OPENCODE_SESSION_ID"] = sid
    return subprocess.Popen(
        [str(root / "bash"), "-c", text],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )


def print_membership(proc, config: cap.Profile, owner: str) -> str:
    pid = int(proc.stdout.readline().strip())
    where = cap.cgroup(pid)
    assert where.startswith(f"{config.parent}/{config.slice}-{owner}.slice/oc-mem-")
    assert cap.cgroup(proc.pid) == cap.cgroup()  # The observer stays outside the lab, even in a capped runner.
    session_path = str(Path(where).parent)
    assert cap.limits_at(session_path) == config.session
    assert cap.limits_at(config.parent) == config.shared
    directory = cap.CGROUP / where.lstrip("/")
    seen = (directory / "memory.events.local").read_text(encoding="utf-8")
    assert "oom_kill 0" in seen
    assert (directory / "memory.oom.group").read_text(encoding="utf-8").strip() == "0"
    print(f"PID {pid}: {where} · session {config.session} · shared {config.shared} · {seen.strip().replace(chr(10), ', ')}")
    return where


@REAL
def test_disposable_shared_session_parallel_build_and_host_escape(tmp_path: Path):
    root = tmp_path / "lab"
    with watcher.lab(root) as (config, _):
        (root / "tiny.c").write_text("int main(void) { return 0; }\n", encoding="utf-8")
        a = lab_command(root, 'printf "%s\\n" "$$"; sleep 2; /usr/bin/cc tiny.c -o tiny-a && ./tiny-a')
        b = lab_command(root, 'printf "%s\\n" "$$"; sleep 2; /usr/bin/cc tiny.c -o tiny-b && ./tiny-b')
        c = lab_command(root, 'printf "%s\\n" "$$"; sleep 2', sid=CCID, claude=True)
        where_a = print_membership(a, config, cap.session_slice_key(SID))
        where_b = print_membership(b, config, cap.session_slice_key(SID))
        where_c = print_membership(c, config, cap.session_slice_key(CCID))
        assert Path(where_a).parent == Path(where_b).parent and where_a != where_b
        assert Path(where_a).parent != Path(where_c).parent
        code = (
            "import sys; sys.path.insert(0, " + repr(str(watcher.HERE)) + "); "
            "import memory_cap_host as h; import os; print(h.cgroup(), flush=True); "
            f"h.escape_host({config.parent!r}); print(h.cgroup(), os.getpid(), flush=True)"
        )
        d = lab_command(root, "exec /usr/bin/python3 -c " + shlex.quote(code))
        output, errors = d.communicate(timeout=10)
        assert not d.returncode and not errors and output.splitlines()[0].startswith(config.parent + "/")
        assert output.splitlines()[-1].startswith("/init.scope ")
        print("Host exec boundary:", output.strip().replace("\n", " → "))
        for process in (a, b, c):
            output, errors = process.communicate(timeout=10)
            assert process.returncode == 0, (output, errors)
        assert (root / "tiny-a").is_file() and (root / "tiny-b").is_file()


@REAL
@pytest.mark.parametrize("drop_shim", [False, True])
def test_disposable_small_oom_and_independent_watch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, drop_shim: bool):
    root = tmp_path / "lab"
    cg_file = tmp_path / "proc_self_cgroup"
    cg_file.write_text("0::/system.slice/oc-memory-cap-watch.service\n", encoding="utf-8")
    ns_link = tmp_path / "proc_self_ns_cgroup"
    os.symlink(engine_identity.INIT_CGROUP_NS, ns_link)
    monkeypatch.setattr(engine_identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(engine_identity, "DEFAULT_NS_LINK", ns_link)

    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    try:
        with watcher.lab(root) as (config, _):
            code = "import os, time; print(os.getpid(), flush=True); time.sleep(0.6)\n" + watcher.ALLOCATOR
            worker = lab_command(root, "exec /usr/bin/python3 -c " + shlex.quote(code))
            path = print_membership(worker, config, cap.session_slice_key(SID))
            survivor = lab_command(root, 'printf "%s\\n" "$$"; exec sleep 12')
            if drop_shim:
                worker.send_signal(signal.SIGKILL)
            survivor_path = print_membership(survivor, config, cap.session_slice_key(SID))
            assert Path(path).parent == Path(survivor_path).parent
            sent_scopes: list[str] = []
            try:
                assert watcher.watch(
                    config,
                    store=store,
                    env={"HOME": str(tmp_path)},
                    once=True,
                    test_worker=worker,
                    sent_scopes=sent_scopes,
                ) == 0
                assert len(sent_scopes) == 1
                ans = Room(store).message_by_key(f"memory-cap:{sent_scopes[0]}")
                assert ans["ok"] is True and ans["data"]["sender"] == "job:oc-memory-cap-watch"
                _, stderr = worker.communicate(timeout=10)
                assert worker.returncode == -signal.SIGKILL and survivor.poll() is None
                events = (cap.CGROUP / str(Path(path).parent).lstrip("/") / "memory.events").read_text(encoding="utf-8")
                assert "oom_kill 1\n" in events and "oom_group_kill 0\n" in events
            finally:
                if survivor.poll() is None:
                    survivor.terminate()
                survivor.communicate(timeout=5)
            if not drop_shim:
                assert "kernel OOM killer ended a process from this command" in stderr
    finally:
        store.close()
