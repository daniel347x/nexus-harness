"""Targeted command memory cap tests, plus an opt-in disposable systemd proof."""
import asyncio
from contextlib import closing
import json
import os
from pathlib import Path
import shlex
import signal
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from claude_headless import launch
import memory_cap_exec as cap
import memory_cap_host as hosts
import oc_memory_cap as watcher


SID = "ses_proof1"
CCID = "cc-159e644c-1d08-4a65-a065-2381aa4866c1"
CALL = "b" * 32


@pytest.fixture
def receipt(tmp_path):
    config = cap.Profile(tmp_path / "events")
    cap.initialize(config)
    _, scope, path = cap.scope_for(config, "opencode", SID, CALL)
    record = {"backend": "opencode", "session": SID, "scope": path, "command": "compile the fixture",
              "session_limits": config.session, "shared_limits": config.shared, "test": False}
    cap.remember(config, CALL, record)
    return config, scope, path, record


def kernel_event(path, parent, *, task="cc1", pid=4321):
    return {"_TRANSPORT": "kernel", "__REALTIME_TIMESTAMP": "1700000000000000",
            "MESSAGE": f"oom-kill:constraint=CONSTRAINT_MEMCG,oom_memcg={parent},"
                       f"task_memcg={path},task={task},pid={pid},uid=1000"}


def test_scope_identity_and_notice_dedup(receipt):
    config, scope, path, _ = receipt
    assert cap.scope_for(config, "opencode", SID, "a" * 32)[0] == cap.scope_for(config, "opencode", SID, CALL)[0]
    assert cap.scope_for(config, "claude", CCID, CALL)[0] != cap.scope_for(config, "opencode", SID, CALL)[0]
    assert watcher.event_command(config, {"MESSAGE": "memory.high 84"}) is None
    assert watcher.event_command(config, kernel_event("/system.slice/other.scope", "/system.slice")) is None
    event = kernel_event(path, config.parent)
    watcher.record_event(config, event)
    watcher.record_event(config, event)
    watcher.record_event(config, {"_PID": "1", "UNIT": scope, "__REALTIME_TIMESTAMP": event["__REALTIME_TIMESTAMP"],
                                  "MESSAGE": watcher.SYSTEMD_OOM})
    row = watcher.outstanding(config, CALL)
    record = json.loads(row[1])
    assert record["trigger"] == "shared tools limit"
    assert record["victim"] == "cc1 (PID 4321)"
    assert watcher.outstanding(config) == [(CALL,)]
    line = watcher.notice_text(CALL, row[0], record, {"program": "[ap:DEMO]", "socket": "[ap:SOCKET]"})
    assert all(word in line for word in (SID, "compile the fixture", "64 / 80 / 8", "160 / 192 / 24",
                                         "[ap:DEMO]", "[ap:SOCKET]", "You may wait"))


def test_kernel_evidence_still_names_a_claude_session_without_a_wrapper_record(receipt):
    config, _, _, _ = receipt
    _, _, path = cap.scope_for(config, "claude", CCID, "f" * 32)
    _, record = watcher.event_command(config, kernel_event(path, str(Path(path).parent)))
    assert (record["backend"], record["session"], record["trigger"]) == ("claude", CCID, "session limit")


@pytest.fixture
def feed_watch_journal(monkeypatch):
    """Feed complete journal lines through the watch loop without a live recipient or journal process."""
    reading, writing = os.pipe()
    with os.fdopen(reading, "rb", buffering=0) as stream, os.fdopen(writing, "wb", buffering=0) as sink:
        reader = SimpleNamespace(stdout=stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
        monkeypatch.setattr(watcher, "journal", lambda _: reader)

        def feed(*events):
            for event in events:
                line = event if isinstance(event, bytes) else json.dumps(event).encode()
                sink.write(line + b"\n")

        yield feed


def test_watch_decodes_byte_array_and_skips_bad_lines_without_replaying_them(receipt, feed_watch_journal, capsys):
    config, _, path, _ = receipt
    good = kernel_event(path, config.parent)
    byte_array = list(good["MESSAGE"].replace("task=cc1", "task=cc\xff").encode("latin-1"))
    feed_watch_journal(
        {**good, "__CURSOR": "byte-array-cursor", "MESSAGE": byte_array},
        {**good, "__CURSOR": "bad-field-cursor", "MESSAGE": ["do not log this payload"]},
        b"not a JSON record",
        good,
    )
    assert watcher.watch(config, ["/usr/bin/true"], once=True) == 0
    assert watcher.outstanding(config) == [(CALL,)]
    record = json.loads(watcher.outstanding(config, CALL)[1])
    assert record["victim"] == "cc\ufffd (PID 4321)"
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 2 and any("cursor bad-field-cursor" in line for line in lines)
    assert all("do not log this payload" not in line and "not a JSON record" not in line for line in lines)


def test_watch_retries_a_busy_record_and_outbox_without_dropping_the_kill(receipt, feed_watch_journal, monkeypatch, capsys):
    config, _, path, _ = receipt
    feed_watch_journal({**kernel_event(path, config.parent), "__CURSOR": "locked-cursor"})
    attempts = {}

    def fail_first(function):
        def call(*args, **kwargs):
            name = function.__name__
            attempts[name] = attempts.get(name, 0) + 1
            if attempts[name] == 1:
                raise sqlite3.OperationalError("database is locked")
            return function(*args, **kwargs)

        return call

    monkeypatch.setattr(cap, "initialize", fail_first(cap.initialize))
    monkeypatch.setattr(watcher, "record_event", fail_first(watcher.record_event))
    monkeypatch.setattr(watcher, "outstanding", fail_first(watcher.outstanding))
    monkeypatch.setattr(watcher, "DB_RETRY_S", 0.01)
    assert watcher.watch(config, ["/usr/bin/true"], once=True) == 0
    assert attempts == {"initialize": 2, "record_event": 2, "outstanding": 2}
    assert watcher.outstanding(config) == [(CALL,)]
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 3
    assert any("startup database error" in line for line in lines)
    assert any("cursor locked-cursor" in line and "queued for retry" in line for line in lines)
    assert any("outbox database error" in line for line in lines)


def test_watch_bounds_only_its_delivery_subprocess_and_keeps_the_native_receipt(receipt, feed_watch_journal,
                                                                         monkeypatch, capsys):
    config, _, path, _ = receipt
    watcher.record_event(config, kernel_event(path, config.parent))
    receipt = {"conversation": "ses_fixture", "message_id": "msg_pinned"}
    watcher.transition(config, CALL, "sending", receipt)
    monkeypatch.setattr(watcher, "DELIVERY_TIMEOUT_S", 0.15)
    assert watcher.watch(config, ["/bin/bash", "-c", "exec /usr/bin/sleep 30"], once=True) == 124
    _, _, phase, saved = watcher.outstanding(config, CALL)
    assert phase == "sending" and json.loads(saved) == receipt
    assert f"delivery subprocess stopped for incident {CALL} (exit 124)" in capsys.readouterr().err


def test_missing_attach_runs_once_with_original_environment_cwd_and_status(receipt, monkeypatch, tmp_path, capfd):
    config, _, _, _ = receipt

    def unavailable(*_):
        raise OSError("test attach not available")

    monkeypatch.setattr(cap, "attach", unavailable)
    monkeypatch.chdir(tmp_path)
    result = cap.run_command(["/bin/bash", "-c", 'printf "%s|%s\\n" "$PWD" "$EXACT" >> output; exit 42'],
                             {**os.environ, "EXACT": "x; $1"}, config, "opencode", SID)
    assert result == 42
    assert (tmp_path / "output").read_text() == f"{tmp_path}|x; $1\n"
    assert "attachment not confirmed" in capfd.readouterr().err


def test_host_escape_moves_only_current_pid_and_warns_without_refusing(monkeypatch, capfd):
    moved = []
    monkeypatch.setattr(hosts, "cgroup", lambda: "/init.scope")
    monkeypatch.setattr(hosts, "move_to", lambda *args: moved.append(args))
    hosts.escape_host()
    assert not moved
    monkeypatch.setattr(hosts, "cgroup", lambda: hosts.TOOLS_PARENT + "/fixture.scope")
    hosts.escape_host()
    assert moved == [("/init.scope", os.getpid())]

    def unavailable(*_):
        raise OSError("test migration not available")

    monkeypatch.setattr(hosts, "move_to", unavailable)
    hosts.escape_host()
    assert "starting it anyway" in capfd.readouterr().err


def test_claude_binds_destination_uuid_without_wrapping_mcp_or_prefix(tmp_path):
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


def test_no_recipient_is_retried_and_exact_dispatch_is_not_repeated(receipt, monkeypatch):
    import oc_managers
    import oc_steer

    config, _, path, _ = receipt
    watcher.record_event(config, kernel_event(path, config.parent))
    attempts = []
    messages = {}
    monkeypatch.setattr(watcher, "_mail_get", lambda message_id=None, key=None: messages.get("row"))
    monkeypatch.setattr(oc_managers, "read_own", lambda *_: {"metadata": {"program": "[ap:PROOF]"}})

    async def duty(**_):
        return {"current": "100", "caller": {"kind": "session", "label": "Command memory cap"}}

    async def route(args, text, handle, **_):
        attempts.append((handle, args.asks, text))
        if len(attempts) == 1:
            return 1
        messages["row"] = {"id": 42, "state": "pending"}
        args.on_dispatch({"backend": "mail", "conversation": "manager", "message_id": "M-42", "mail_id": 42})
        return 0

    monkeypatch.setattr(oc_managers, "manager_state", duty)
    monkeypatch.setattr(oc_steer, "run_manager", route)
    assert asyncio.run(watcher.deliver(config, CALL)) == 1
    assert cap.read_notice(config, CALL) == "pending"
    assert asyncio.run(watcher.deliver(config, CALL)) == 1
    assert cap.read_notice(config, CALL) == "sending"
    messages["row"]["state"] = "delivered"
    assert asyncio.run(watcher.deliver(config, CALL)) == 0
    assert cap.read_notice(config, CALL) == "admitted"
    assert len(attempts) == 2 and all(row[0] == "current" and "[ap:PROOF]" in row[2] for row in attempts)


REAL = pytest.mark.skipif(not os.environ.get("OC_MEMORY_CAP_SYSTEMD_TEST"),
                          reason="requires passwordless sudo and a disposable systemd cgroup namespace")


def lab_command(root, text, *, sid=SID, claude=False):
    env = {**os.environ, cap.REAL_SHELL: "/bin/bash"}
    env.pop(cap.CLAUDE_ID, None)
    env[cap.CLAUDE_ID if claude else "OPENCODE_SESSION_ID"] = sid
    return subprocess.Popen([str(root / "bash"), "-c", text], cwd=root, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)


def print_membership(proc, config, owner):
    pid = int(proc.stdout.readline().strip())
    where = cap.cgroup(pid)
    assert where.startswith(f"{config.parent}/{config.slice}-{owner}.slice/oc-mem-")
    assert cap.cgroup(proc.pid) == cap.cgroup()  # The observer stays outside the lab, even in a capped runner.
    session_path = str(Path(where).parent)
    assert cap.limits_at(session_path) == config.session
    assert cap.limits_at(config.parent) == config.shared
    directory = cap.CGROUP / where.lstrip("/")
    seen = (directory / "memory.events.local").read_text()
    assert "oom_kill 0" in seen
    assert (directory / "memory.oom.group").read_text().strip() == "0"
    print(f"PID {pid}: {where} · session {config.session} · shared {config.shared} · {seen.strip().replace(chr(10), ', ')}")
    return where


def assert_inbox_delivery(config, key, monkeypatch, tmp_path):
    """Exercise real duty routing, inbox admission and native steer composition against a capture boundary."""
    import oc_inbox_agent
    import oc_managers
    import oc_steer

    inbox = "ses_disposable_inbox"
    monkeypatch.setattr(oc_inbox_agent, "STATE_DIR", tmp_path / "inbox")
    monkeypatch.setattr(oc_managers, "read_own", lambda *_: {"metadata": {"program": "[ap:TEST01]",
                                                                      "socket": "[ap:TEST02]"}})

    async def state(*, who, **_):
        return {"current": "326", "caller": who, "inbox_agent": {"status": "covering", "session": inbox,
                                                               "title": "Inbox fixture"}}

    captured = []

    def post(sid, text, *, id, delivery, metadata):
        captured.append((sid, id, text))
        assert delivery == "steer"
        return 200, {"id": id}

    monkeypatch.setattr(oc_managers, "manager_state", state)
    monkeypatch.setattr(oc_steer, "oc_sessions", lambda: [{"id": inbox}])
    monkeypatch.setattr(oc_steer, "oc_status", lambda: (True, {inbox: "idle"}))
    monkeypatch.setattr(oc_steer, "oc_prompt", post)
    monkeypatch.setattr(oc_steer, "confirm_prompt", lambda sid, mid: ("delivered", f"{mid} went to {sid}"))
    assert asyncio.run(watcher.deliver(config, key)) == 0
    assert asyncio.run(watcher.deliver(config, key)) == 0
    assert len(captured) == 1 and captured[0][0] == inbox
    assert "📥1" in captured[0][2] and "DISPOSABLE TEST ONLY" in captured[0][2]
    assert "[ap:TEST01]" in captured[0][2] and "[ap:TEST02]" in captured[0][2]
    assert oc_inbox_agent.load()["items"]["1"]["state"] == "new"
    assert cap.read_notice(config, key) == "admitted"
    print(f"Disposable inbox admitted one item: {captured[0][1]}.")


@REAL
def test_disposable_shared_session_parallel_build_and_host_escape(tmp_path):
    root = tmp_path / "lab"
    with watcher.lab(root) as (config, _):
        (root / "tiny.c").write_text("int main(void) { return 0; }\n")
        a = lab_command(root, 'printf "%s\\n" "$$"; sleep 2; /usr/bin/cc tiny.c -o tiny-a && ./tiny-a')
        b = lab_command(root, 'printf "%s\\n" "$$"; sleep 2; /usr/bin/cc tiny.c -o tiny-b && ./tiny-b')
        c = lab_command(root, 'printf "%s\\n" "$$"; sleep 2', sid=CCID, claude=True)
        where_a = print_membership(a, config, "opencode_" + SID)
        where_b = print_membership(b, config, "opencode_" + SID)
        where_c = print_membership(c, config, "claude_" + CCID[3:].replace("-", ""))
        assert Path(where_a).parent == Path(where_b).parent and where_a != where_b
        assert Path(where_a).parent != Path(where_c).parent
        code = ("import sys; sys.path.insert(0, " + repr(str(watcher.HERE)) + "); "
                "import memory_cap_host as h; import os; print(h.cgroup(), flush=True); "
                f"h.escape_host({config.parent!r}); print(h.cgroup(), os.getpid(), flush=True)")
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
def test_disposable_small_oom_and_independent_watch(tmp_path, monkeypatch, drop_shim):
    root = tmp_path / "lab"
    with watcher.lab(root) as (config, _):
        # Report the victim from inside the scope before allocating, so the test only ever signals its own shim.
        code = ("import os, time; print(os.getpid(), flush=True); time.sleep(0.6)\n" + watcher.ALLOCATOR)
        worker = lab_command(root, "exec /usr/bin/python3 -c " + shlex.quote(code))
        path = print_membership(worker, config, "opencode_" + SID)
        survivor = lab_command(root, 'printf "%s\\n" "$$"; exec sleep 12')
        if drop_shim:
            worker.send_signal(signal.SIGKILL)
        survivor_path = print_membership(survivor, config, "opencode_" + SID)
        assert Path(path).parent == Path(survivor_path).parent
        try:
            assert watcher.watch(config, ["/usr/bin/true"], once=True, test_worker=worker) == 0
            with closing(cap.connection(config)) as db:
                rows = db.execute("SELECT id, body, state FROM notices").fetchall()
            assert len(rows) == 1
            key, text, state = rows[0]
            record = json.loads(text)
            assert state == "pending" and record["scope"] == path
            if drop_shim:
                assert record["source"] in ("kernel OOM journal", "systemd scope OOM journal")
            assert_inbox_delivery(config, key, monkeypatch, tmp_path)
            _, stderr = worker.communicate(timeout=10)
            assert worker.returncode == -signal.SIGKILL and survivor.poll() is None
            events = (cap.CGROUP / str(Path(path).parent).lstrip("/") / "memory.events").read_text()
            assert "oom_kill 1\n" in events and "oom_group_kill 0\n" in events
            print(f"Persisting session events: {events.strip().replace(chr(10), ', ')}")
        finally:
            if survivor.poll() is None:
                survivor.terminate()
            survivor.communicate(timeout=5)
        if not drop_shim:
            assert stderr.count("the kernel killed a process from this command") == 1
            assert "the Manager's route accepted the notice" in stderr
            print(stderr.strip())


def test_memory_cap_install_uses_commits_dir_and_relative_symlinks_no_sidecar(tmp_path, monkeypatch, capsys):
    """The shim and every shell alias are commit-addressed relative symlinks; no sidecar, no unversioned copy, and
    both the running watcher's cmdline commit and the installed link's commit are read for status."""
    import shutil

    commit, runtime_commit = "1" * 40, "2" * 40
    install_root = tmp_path / "usr/local/lib/oc-memory-cap"
    units_dir = tmp_path / "units"
    config = cap.Profile(tmp_path / "state", "engine-room-tools")
    monkeypatch.setattr(watcher.cap, "INSTALL_DIR", install_root)
    monkeypatch.setattr(watcher.cap, "profile", lambda: config)
    monkeypatch.setattr(watcher, "UNITS", units_dir)
    monkeypatch.setattr(watcher.subprocess, "run",
                        lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))

    def fake_sudo(*args):
        command = args[0]
        if command == "/usr/bin/install":
            if "-d" in args:
                for path in args[4:]:
                    Path(path).mkdir(parents=True, exist_ok=True)
                return
            mode = args[args.index("-m") + 1]
            source, target = Path(args[-2]), Path(args[-1])
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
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

    watcher.install(source={"commit": commit})
    shim = install_root / "commits" / commit / "memory_cap_exec.py"
    assert shim.is_file()
    for name in (*cap.ALIASES, "memory_cap_exec.py"):
        link = install_root / name
        assert link.is_symlink() and os.readlink(link) == f"commits/{commit}/memory_cap_exec.py"
    assert not list(install_root.rglob("source.json"))
    unit = (units_dir / "oc-memory-cap-watch.service").read_text(encoding="utf-8")
    assert f'ExecStart=/bin/bash "{watcher.launcher()}" memory_cap --watch' in unit
    assert "/var/lib/opencode-companion/runtime" not in unit

    # --status: the watcher's own /proc cmdline commit and the installed link's commit, read separately.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)",
                              f"/var/lib/opencode-companion/runtime/opencode-companion/{runtime_commit}/scripts/oc_memory_cap.py"])

    def status_run(argv, **kw):
        if argv[:2] == ["/usr/bin/systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        if argv[:2] == ["/usr/bin/systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, f"{child.pid}\n", "")
        raise AssertionError(argv)

    try:
        monkeypatch.setattr(watcher.cap, "INSTALL_DIR", Path("/usr/local/lib/oc-memory-cap"))
        monkeypatch.setattr(watcher.os, "readlink", lambda path: f"commits/{commit}/memory_cap_exec.py")
        monkeypatch.setattr(watcher.subprocess, "run", status_run)
        watcher.status(config)
    finally:
        child.terminate()
        child.wait(timeout=5)
    shown = capsys.readouterr().out
    assert f"watcher {runtime_commit[:8]} (its /proc cmdline)" in shown
    assert f"shim {commit[:8]} (commits/{commit}/memory_cap_exec.py)" in shown
