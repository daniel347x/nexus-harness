"""Destination 2 Unit 8 O6 real-boundary contract tests for command memory cap and stallwatch retirement."""
from __future__ import annotations

import ast
from contextlib import closing
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tomllib
from types import SimpleNamespace

import pytest

from engine import identity as engine_identity
from engine.room import Room
from engine.state import StateRefused, schema as state_schema
from engine.store import Store
from engine.supervision import UnitNotices, schema as supervision_schema
import memory_cap_exec as cap
import memory_cap_host as hosts
import oc_memory_cap as watcher


REPO = Path(__file__).resolve().parent.parent
SID = "ses_o6proof1"
CCID = "cc-159e644c-1d08-4a65-a065-2381aa4866c1"
CALL = "a" * 32


class FakeSystemdBus:
    """In-process deterministic SystemdBus proving every D-Bus subscribe/JobRemoved/disconnect race."""

    def __init__(self) -> None:
        self.events: list[str] = []
        self.kept_results: dict[str, str] = {}
        self.disconnected: str | None = None
        self.closed = False
        self.get_state_fn = None
        self.wait_fn = None
        self.pending_signals: list[tuple[str, str]] = []
        self.run_cmd_seen: list[str] | None = None

    def subscribe(self) -> None:
        self.events.append("subscribe")

    def emit_job_removed(self, job_path: str, result: str) -> None:
        self.kept_results[job_path] = result

    def queue_ordered_signal(self, job_path: str, result: str) -> None:
        self.pending_signals.append((job_path, result))

    def run_while_dispatching(self, cmd: list[str]) -> tuple[int, str, str]:
        self.events.append("run_while_dispatching")
        self.run_cmd_seen = list(cmd)
        return 0, 'o "/org/freedesktop/systemd1/job/1"\n', ""

    def dispatch_pending(self) -> None:
        self.events.append("dispatch_pending")
        while self.pending_signals:
            jp, res = self.pending_signals.pop(0)
            self.kept_results[jp] = res

    def get_job_state(self, job_path: str) -> str | None:
        self.events.append(f"get_job_state:{job_path}")
        if self.get_state_fn is not None:
            return self.get_state_fn(job_path, self)
        return None

    def wait_for_job(self, job_path: str) -> str:
        self.events.append(f"wait_for_job:{job_path}")
        if self.wait_fn is not None:
            return self.wait_fn(job_path, self)
        if self.disconnected is not None:
            raise cap.AttachError(f"memory_cap_unattached: {self.disconnected}")
        return self.kept_results[job_path]

    def close(self) -> None:
        self.events.append("close")
        self.closed = True


@pytest.fixture
def attested_watch_unit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Attest real engine.identity.attested_unit() as job:oc-memory-cap-watch using real files, zero fake modules."""
    cg_file = tmp_path / "proc_self_cgroup"
    cg_file.write_text("0::/system.slice/oc-memory-cap-watch.service\n", encoding="utf-8")
    ns_link = tmp_path / "proc_self_ns_cgroup"
    os.symlink(engine_identity.INIT_CGROUP_NS, ns_link)
    monkeypatch.setattr(engine_identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(engine_identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", REPO / "config" / "field_ownership.toml")
    return {"HOME": str(tmp_path)}


def _kernel_oom_event(path: str, parent: str, *, task: str = "cc1", pid: int = 4321, ts_us: str = "1700000000000000"):
    return {
        "_TRANSPORT": "kernel",
        "__REALTIME_TIMESTAMP": ts_us,
        "MESSAGE": (
            f"oom-kill:constraint=CONSTRAINT_MEMCG,oom_memcg={parent},"
            f"task_memcg={path},task={task},pid={pid},uid=1000"
        ),
    }


def _pid1_oom_event(scope: str, *, ts_us: str = "1700000000000000"):
    return {
        "_PID": "1",
        "UNIT": scope,
        "__REALTIME_TIMESTAMP": ts_us,
        "MESSAGE": watcher.SYSTEMD_OOM,
    }


def _open_test_store(path: Path) -> Store:
    store = Store.open(path, create=True)
    state_schema.ensure(store)
    supervision_schema.ensure(store)
    return store


def _stage_fake_cgroup(tmp_path: Path, config: cap.Profile, expected: str, *, oom_group: str = "0") -> Path:
    root = tmp_path / "cgroup"
    shared_dir = root / config.parent.lstrip("/")
    scope_dir = root / expected.lstrip("/")
    session_dir = scope_dir.parent
    scope_dir.mkdir(parents=True, exist_ok=True)
    for name, val in zip(cap.MEMORY_FILES, config.shared):
        (shared_dir / name).write_text(f"{val}\n", encoding="utf-8")
    for name, val in zip(cap.MEMORY_FILES, config.session):
        (session_dir / name).write_text(f"{val}\n", encoding="utf-8")
    (scope_dir / "memory.oom.group").write_text(f"{oom_group}\n", encoding="utf-8")
    (scope_dir / "memory.events.local").write_text("oom_kill 0\noom_group_kill 0\n", encoding="utf-8")
    return root


# --------------------------------------------------------------------------- 19 locked contract test IDs (15-s15:326-335)


def test_attach_failure_refuses_no_uncapped_run(tmp_path: Path, capfd):
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)
    marker = tmp_path / "should_never_exist"

    def fail_attach(_pid, _session, _scope, _expected):
        raise cap.AttachError("memory_cap_unattached: synthetic refusal")

    code = cap.run_command(
        ["/bin/bash", "-c", f"touch {marker}; exit 0"],
        dict(os.environ),
        config,
        SID,
        attach_fn=fail_attach,
    )
    assert code == 126
    assert not marker.exists()
    assert "memory_cap_unattached: synthetic refusal" in capfd.readouterr().err

    # Unreadable config/command_memory_cap.json must also refuse exit 126, never uncapped exec.
    with pytest.raises(SystemExit) as exc:
        cap.shim(
            ["-c", f"touch {marker}"],
            {cap.REAL_SHELL: "/bin/bash", "OPENCODE_SESSION_ID": SID},
            config_path=tmp_path / "missing_cap.json",
        )
    assert exc.value.code == 126
    assert not marker.exists()


def test_unknown_identity_runs_capped_labelled_not_known(tmp_path: Path):
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)
    seen: list[tuple[list[str], str, str | None]] = []

    def fake_run(argv, _env, _cfg, sid, *, identity_error=None):
        seen.append((argv, sid, identity_error))
        return 0

    # No identity env var -> still runs capped labelled "not known" (no uncapped execvpe).
    with pytest.raises(SystemExit) as exc1:
        cap.shim(
            ["-c", "echo hi"],
            {cap.REAL_SHELL: "/bin/bash"},
            config_path=REPO / "config" / "command_memory_cap.json",
            profile_fn=lambda: config,
            run_fn=fake_run,
        )
    assert exc1.value.code == 0

    # Multiple identity env vars -> IdentityRefused("several_identities") -> capped labelled "not known".
    with pytest.raises(SystemExit) as exc2:
        cap.shim(
            ["-c", "echo hi"],
            {cap.REAL_SHELL: "/bin/bash", "OPENCODE_SESSION_ID": SID, "CC_CONTEXT_EXECUTION_ID": CCID},
            config_path=REPO / "config" / "command_memory_cap.json",
            profile_fn=lambda: config,
            run_fn=fake_run,
        )
    assert exc2.value.code == 0

    assert seen == [
        (["/bin/bash", "-c", "echo hi"], "not known", "no_identity"),
        (["/bin/bash", "-c", "echo hi"], "not known", "several_identities"),
    ]
    session_slice, scope_unit, expected = cap.scope_for(config, "not known", CALL)
    assert session_slice == "engine-room-tools-unknown.slice"
    assert scope_unit == f"oc-mem-{CALL}.scope"
    assert expected == f"/engine.slice/engine-room.slice/engine-room-tools.slice/{session_slice}/{scope_unit}"


def test_oom_only_from_memory_events_not_sigkill(tmp_path: Path, capfd):
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)

    # kills() sums oom_kill + oom_group_kill and returns None on error or missing keys.
    ev_path = tmp_path / "memory.events.local"
    ev_path.write_text("low 0\nhigh 0\nmax 0\noom 0\noom_kill 0\noom_group_kill 0\n", encoding="utf-8")
    fd_zero = os.open(ev_path, os.O_RDONLY)
    try:
        assert cap.kills(fd_zero) == 0
    finally:
        os.close(fd_zero)

    ev_group = tmp_path / "memory.events.group"
    ev_group.write_text("oom_kill 0\noom_group_kill 2\n", encoding="utf-8")
    fd_group = os.open(ev_group, os.O_RDONLY)
    try:
        assert cap.kills(fd_group) == 2
    finally:
        os.close(fd_group)

    ev_bad = tmp_path / "memory.events.bad"
    ev_bad.write_text("low 0\nhigh 0\n", encoding="utf-8")
    fd_bad = os.open(ev_bad, os.O_RDONLY)
    try:
        assert cap.kills(fd_bad) is None
    finally:
        os.close(fd_bad)
    assert cap.kills(-1) is None

    # SIGKILL with oom_kill=0 and oom_group_kill=0 must say "killed by SIGKILL", NEVER OOM.
    fd_zero = os.open(ev_path, os.O_RDONLY)
    try:
        child = subprocess.Popen(["/bin/sleep", "30"])
        os.kill(child.pid, signal.SIGKILL)
        code = cap.await_command(child.pid, fd_zero, config, CALL, {"session": SID})
        assert code == -signal.SIGKILL
        err = capfd.readouterr().err
        assert "killed by SIGKILL" in err
        assert "OOM" not in err
    finally:
        os.close(fd_zero)

    # SIGKILL with unreadable counter (fd=-1) must ALSO say "killed by SIGKILL", NEVER OOM.
    child2 = subprocess.Popen(["/bin/sleep", "30"])
    os.kill(child2.pid, signal.SIGKILL)
    code2 = cap.await_command(child2.pid, -1, config, CALL, {"session": SID})
    assert code2 == -signal.SIGKILL
    err2 = capfd.readouterr().err
    assert "killed by SIGKILL" in err2
    assert "OOM" not in err2

    # Positive oom_group_kill reports OOM.
    fd_group = os.open(ev_group, os.O_RDONLY)
    try:
        child3 = subprocess.Popen(["/bin/true"])
        code3 = cap.await_command(child3.pid, fd_group, config, CALL, {"session": SID})
        assert code3 == 0
        err3 = capfd.readouterr().err
        assert "kernel OOM killer ended a process from this command" in err3
    finally:
        os.close(fd_group)


def test_watch_exits_on_mail_failure_and_replays_by_boot(tmp_path: Path, attested_watch_unit):
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    with closing(cap.connection(config)) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert tables == {"commands"}

    _, scope1, path1 = cap.scope_for(config, SID, CALL)
    cap.remember(
        config,
        CALL,
        {
            "session": SID,
            "scope": path1,
            "command": "compile heavy",
            "session_limits": list(config.session),
            "shared_limits": list(config.shared),
            "test": False,
        },
    )

    store = _open_test_store(tmp_path / "engine.sqlite3")
    try:
        ev1 = _kernel_oom_event(path1, config.parent)
        raw1 = json.dumps(ev1).encode("utf-8")

        # 1. Mail.send failure (unattested env carrying a session env var -> IdentityRefused/StateRefused) exits non-zero.
        bad_env = {**attested_watch_unit, "OPENCODE_SESSION_ID": SID}
        r_fd, w_fd = os.pipe()
        with os.fdopen(r_fd, "rb", buffering=0) as r_stream, os.fdopen(w_fd, "wb", buffering=0) as w_stream:
            w_stream.write(raw1 + b"\n")
            reader = SimpleNamespace(stdout=r_stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            with pytest.raises(StateRefused) as err:
                watcher.watch(
                    config,
                    store=store,
                    env=bad_env,
                    notify=lambda _p: None,
                    list_boots=lambda: ["boot-cur"],
                    open_live=lambda _b: reader,
                    quiet_wake_s=0.05,
                    once=True,
                )
            assert err.value.code == "not_attested"

        # 2. Valid attested job:oc-memory-cap-watch replays older boot first, notifies READY=1 before replay, commits Mail.
        order: list[str] = []
        r2, w2 = os.pipe()
        with os.fdopen(r2, "rb", buffering=0) as r_stream2, os.fdopen(w2, "wb", buffering=0) as _w_stream2:
            reader2 = SimpleNamespace(stdout=r_stream2, poll=lambda: None, terminate=lambda: None, wait=lambda: None)

            def _notify(payload: str) -> None:
                order.append(f"notify:{payload}")

            def _list_boots() -> list[str]:
                order.append("list_boots")
                return ["boot-old", "boot-cur"]

            def _replay_boot(boot_id: str) -> list[bytes]:
                order.append(f"replay:{boot_id}")
                return [raw1]

            rc = watcher.watch(
                config,
                store=store,
                env=attested_watch_unit,
                notify=_notify,
                list_boots=_list_boots,
                replay_boot=_replay_boot,
                open_live=lambda _b: reader2,
                quiet_wake_s=0.05,
                once=True,
            )
            assert rc == 0

        assert order == ["notify:READY=1", "list_boots", "replay:boot-old", "notify:WATCHDOG=1"]
        ans = Room(store).message_by_key(f"emergency:job:oc-memory-cap-watch:memory-cap:{scope1}")
        assert ans["ok"] is True
        msg = ans["data"]
        assert msg["sender"] == "job:oc-memory-cap-watch"
        assert msg["to"] == "role:primary"
        assert msg["kind"] == "notice"
        assert msg["delivery"] == "steer"
        assert msg["wake"] == "now"
        assert SID in msg["body"] and "compile heavy" in msg["body"]
    finally:
        store.close()


def test_install_closure_and_status_sha_import(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys):
    commit = "1" * 40
    install_root = tmp_path / "usr/local/lib/oc-memory-cap"
    units_dir = tmp_path / "etc/systemd/system"
    journald_dir = tmp_path / "etc/systemd/journald.conf.d"
    config = cap.Profile(tmp_path / "state", "engine-room-tools")
    cgroup_root = _stage_fake_cgroup(
        tmp_path,
        config,
        f"{config.parent}/engine-room-tools-ses_ok.slice/oc-mem-{CALL}.scope",
    )

    monkeypatch.setattr(watcher.cap, "INSTALL_DIR", install_root)
    monkeypatch.setattr(watcher.cap, "CGROUP", cgroup_root)
    monkeypatch.setattr(watcher.cap, "profile", lambda: config)
    monkeypatch.setattr(watcher, "UNITS", units_dir)
    monkeypatch.setattr(watcher, "JOURNALD_DROPIN_DIR", journald_dir)

    sudo_calls: list[tuple[str, ...]] = []

    def fake_sudo(*args: str) -> None:
        sudo_calls.append(args)
        cmd = args[0]
        if cmd == "/usr/bin/install":
            if "-d" in args:
                for p in args[4:]:
                    Path(p).mkdir(parents=True, exist_ok=True)
                return
            mode = args[args.index("-m") + 1]
            src, dst = Path(args[-2]), Path(args[-1])
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
            dst.chmod(int(mode, 8))
        elif cmd == "/usr/bin/ln":
            target, staging = args[-2], args[-1]
            Path(staging).unlink(missing_ok=True)
            os.symlink(target, staging)
        elif cmd == "/usr/bin/mv":
            os.replace(Path(args[-2]), Path(args[-1]))
        elif cmd == "/usr/bin/systemctl":
            return
        else:
            raise AssertionError(args)

    monkeypatch.setattr(watcher, "sudo", fake_sudo)

    # Spawn a dummy process whose /proc cmdline names the matching published runtime commit.
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import time; time.sleep(60)",
            f"/var/lib/opencode-companion/runtime/opencode-companion/{commit}/scripts/oc_memory_cap.py",
        ]
    )
    real_run = subprocess.run

    def fake_run(argv, *a, **kw):
        if argv[:2] == ["/usr/bin/systemctl", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        if argv[:2] == ["/usr/bin/systemctl", "show"]:
            return subprocess.CompletedProcess(argv, 0, f"{proc.pid}\n", "")
        return real_run(argv, *a, **kw)

    monkeypatch.setattr(watcher.subprocess, "run", fake_run)
    try:
        rc = watcher.install(source={"commit": commit, "root": str(REPO)}, repo_root=REPO)
        assert rc == 0

        commit_dir = install_root / "commits" / commit
        for _src_rel, closure_rel, _mode in watcher.CLOSURE_FILES:
            assert (commit_dir / closure_rel).is_file()
        manifest = json.loads((commit_dir / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["commit"] == commit
        assert set(manifest["files"]) == {c for _, c, _ in watcher.CLOSURE_FILES}

        expected_aliases = cap.aliases(REPO / "config" / "command_memory_cap.json")
        assert "shell" in expected_aliases
        for name in (*expected_aliases, "memory_cap_exec.py"):
            link = install_root / name
            assert link.is_symlink() and os.readlink(link) == f"commits/{commit}/memory_cap_exec.py"

        journald_file = journald_dir / "journald-oc-oom.conf"
        assert journald_file.is_file()
        assert "Storage=persistent" in journald_file.read_text(encoding="utf-8")
        assert any(call == ("/usr/bin/systemctl", "restart", "systemd-journald.service") for call in sudo_calls)

        # Standalone /usr/bin/python3 -I proof against installed closure.
        watcher.verify_closure_python_i(commit_dir)

        # Tampering with a closure file fails status with sha256 mismatch.
        (commit_dir / "engine" / "identity.py").write_text("# tampered\n", encoding="utf-8")
        assert watcher.status(config, published_source={"commit": commit, "root": str(REPO)}, repo_root=REPO) == 1
        assert "sha256 mismatch" in capsys.readouterr().out

        # Restore closure file; tampering with journald-oc-oom.conf also fails status.
        (commit_dir / "engine" / "identity.py").write_bytes((REPO / "scripts" / "engine" / "identity.py").read_bytes())
        journald_file.write_text("[Journal]\nStorage=volatile\n", encoding="utf-8")
        assert watcher.status(config, published_source={"commit": commit, "root": str(REPO)}, repo_root=REPO) == 1
        assert "journald-oc-oom.conf: sha256 mismatch" in capsys.readouterr().out

        # Disallowed import in shim is refused BEFORE touching install links.
        bad_repo = tmp_path / "bad_repo"
        for src_rel, _c, _m in watcher.CLOSURE_FILES:
            dst = bad_repo / src_rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes((REPO / src_rel).read_bytes())
        (bad_repo / "scripts" / "memory_cap_exec.py").write_text("import engine.store\n", encoding="utf-8")
        with pytest.raises(ValueError, match="disallowed"):
            watcher.validate_closure_imports(bad_repo)
    finally:
        proc.terminate()
        proc.wait(timeout=5)


def test_attach_uses_replace_mode(monkeypatch: pytest.MonkeyPatch):
    bus = FakeSystemdBus()
    seen_cmd: list[str] = []
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"
    monkeypatch.setattr(cap, "cgroup", lambda pid="self": expected if pid == 4242 else "/init.scope")

    def run_start(cmd, b):
        seen_cmd.extend(cmd)
        b.emit_job_removed("/org/freedesktop/systemd1/job/7", "done")
        return 0, 'o "/org/freedesktop/systemd1/job/7"\n', ""

    cap.attach(
        4242,
        "engine-room-tools-ses_a.slice",
        f"oc-mem-{CALL}.scope",
        expected,
        bus_factory=lambda: bus,
        run_start_unit=run_start,
    )
    idx = seen_cmd.index("StartTransientUnit")
    assert seen_cmd[idx + 2] == f"oc-mem-{CALL}.scope"
    assert seen_cmd[idx + 3] == "replace"
    assert "fail" not in seen_cmd


def test_attach_waits_job_result_subscribed_first(monkeypatch: pytest.MonkeyPatch):
    bus = FakeSystemdBus()
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"
    checked_pids: list[int | str] = []

    def fake_cgroup(pid="self"):
        checked_pids.append(pid)
        return expected if pid == 9001 else "/init.scope"

    monkeypatch.setattr(cap, "cgroup", fake_cgroup)

    def run_start(_cmd, b):
        b.events.append("start_transient_unit")
        return 0, 'o "/org/freedesktop/systemd1/job/9"\n', ""

    bus.get_state_fn = lambda _jp, _b: "running"

    def wait_fn(jp, b):
        b.emit_job_removed(jp, "done")
        return b.kept_results[jp]

    bus.wait_fn = wait_fn
    cap.attach(
        9001,
        "engine-room-tools-ses_a.slice",
        f"oc-mem-{CALL}.scope",
        expected,
        bus_factory=lambda: bus,
        run_start_unit=run_start,
    )
    assert bus.events.index("subscribe") < bus.events.index("start_transient_unit")
    assert bus.events.index("start_transient_unit") < bus.events.index("get_job_state:/org/freedesktop/systemd1/job/9")
    assert bus.events.index("get_job_state:/org/freedesktop/systemd1/job/9") < bus.events.index(
        "wait_for_job:/org/freedesktop/systemd1/job/9"
    )
    assert checked_pids == [9001]
    assert bus.closed is True


def test_refused_attach_reaps_unexecuted_child_then_126(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd):
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)
    marker = tmp_path / "ran"
    forked_pids: list[int] = []

    def refuse_after_recording(pid, _session, _scope, _expected):
        forked_pids.append(pid)
        raise cap.AttachError("memory_cap_unattached: failed")

    code = cap.run_command(
        ["/bin/bash", "-c", f"touch {marker}"],
        dict(os.environ),
        config,
        SID,
        attach_fn=refuse_after_recording,
    )
    assert code == 126
    assert not marker.exists()
    assert len(forked_pids) == 1
    with pytest.raises(ChildProcessError):
        os.waitpid(forked_pids[0], os.WNOHANG)
    assert "memory_cap_unattached: failed" in capfd.readouterr().err

    # Also prove limit-readback mismatch AFTER attach still reaps child without exec and exits 126.
    bad_cg_root = tmp_path / "bad_cg"
    monkeypatch.setattr(cap, "CGROUP", bad_cg_root)
    forked_pids2: list[int] = []

    def attach_ok_bad_limits(pid, _session, _scope, expected):
        forked_pids2.append(pid)
        _stage_fake_cgroup(tmp_path / "bad_cg_stage", config, expected, oom_group="1")
        # Point CGROUP to staged dir where memory.oom.group == "1" (must refuse!).
        monkeypatch.setattr(cap, "CGROUP", tmp_path / "bad_cg_stage" / "cgroup")

    code2 = cap.run_command(
        ["/bin/bash", "-c", f"touch {marker}"],
        dict(os.environ),
        config,
        SID,
        attach_fn=attach_ok_bad_limits,
    )
    assert code2 == 126
    assert not marker.exists()
    assert len(forked_pids2) == 1
    with pytest.raises(ChildProcessError):
        os.waitpid(forked_pids2[0], os.WNOHANG)


def test_replay_all_retained_boots_kernel_and_pid1(tmp_path: Path, attested_watch_unit):
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    k1, k2, k3 = "1" * 32, "2" * 32, "3" * 32
    _, s1, p1 = cap.scope_for(config, SID, k1)
    _, s2, p2 = cap.scope_for(config, CCID, k2)
    _, s3, p3 = cap.scope_for(config, SID, k3)
    for k, sid, p in ((k1, SID, p1), (k2, CCID, p2), (k3, SID, p3)):
        cap.remember(
            config,
            k,
            {
                "session": sid,
                "scope": p,
                "command": f"cmd-{k[:4]}",
                "session_limits": list(config.session),
                "shared_limits": list(config.shared),
                "test": False,
            },
        )

    # Verify build_journal_cmd carries BOTH kernel and PID 1 match sets plus --boot.
    cmd_replay = watcher.build_journal_cmd(boot_id="boot-a", follow=False)
    assert "--boot=boot-a" in cmd_replay
    assert "_TRANSPORT=kernel" in cmd_replay and "+" in cmd_replay and "_PID=1" in cmd_replay
    cmd_live = watcher.build_journal_cmd(boot_id="boot-c", follow=True)
    assert "--boot=boot-c" in cmd_live and "--follow" in cmd_live and "--lines=all" in cmd_live

    store = _open_test_store(tmp_path / "engine.sqlite3")
    try:
        replayed_boots: list[str] = []
        boot_lines = {
            "boot-a": [json.dumps(_kernel_oom_event(p1, config.parent)).encode("utf-8")],
            "boot-b": [json.dumps(_pid1_oom_event(s2)).encode("utf-8")],
        }
        r_fd, w_fd = os.pipe()
        with os.fdopen(r_fd, "rb", buffering=0) as r_stream, os.fdopen(w_fd, "wb", buffering=0) as w_stream:
            # Current boot delivers BOTH kernel and PID 1 lines for k3 (must deduplicate to ONE notice by I-5 key).
            w_stream.write(json.dumps(_kernel_oom_event(p3, config.parent)).encode("utf-8") + b"\n")
            w_stream.write(json.dumps(_pid1_oom_event(s3)).encode("utf-8") + b"\n")
            live_boots: list[str] = []
            reader = SimpleNamespace(stdout=r_stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)

            def _replay(bid: str) -> list[bytes]:
                replayed_boots.append(bid)
                return boot_lines[bid]

            def _open_live(bid: str):
                live_boots.append(bid)
                return reader

            rc = watcher.watch(
                config,
                store=store,
                env=attested_watch_unit,
                notify=lambda _p: None,
                list_boots=lambda: ["boot-a", "boot-b", "boot-c"],
                replay_boot=_replay,
                open_live=_open_live,
                quiet_wake_s=0.05,
                max_wakes=1,
            )
            assert rc == 0

        assert replayed_boots == ["boot-a", "boot-b"]
        assert live_boots == ["boot-c"]
        room = Room(store)
        for scope in (s1, s2, s3):
            ans = room.message_by_key(f"emergency:job:oc-memory-cap-watch:memory-cap:{scope}")
            assert ans["ok"] is True
        listed = room.messages(to="role:primary", wake="now", kind="notice", newest=True, limit=20)
        assert listed["ok"] is True
        keys = [row["key"] for row in listed["items"]]
        assert sorted(keys) == sorted([f"emergency:job:oc-memory-cap-watch:memory-cap:{s}" for s in (s1, s2, s3)])
    finally:
        store.close()


def test_escape_host_refuses(monkeypatch: pytest.MonkeyPatch, capfd):
    monkeypatch.setattr(hosts, "cgroup", lambda: hosts.TOOLS_PARENT + "/fixture.scope")

    def fail_move(_path, _pid):
        raise OSError("sudo tee denied")

    monkeypatch.setattr(hosts, "move_to", fail_move)
    with pytest.raises(SystemExit) as exc:
        hosts.escape_host()
    assert exc.value.code != 0
    assert "escape_failed: sudo tee denied" in capfd.readouterr().err

    def fail_cgroup():
        raise OSError("unreadable /proc/self/cgroup")

    monkeypatch.setattr(hosts, "cgroup", fail_cgroup)
    with pytest.raises(SystemExit) as exc2:
        hosts.escape_host()
    assert exc2.value.code != 0
    assert "escape_failed: unreadable /proc/self/cgroup" in capfd.readouterr().err

def test_event_without_row_notices_not_known(tmp_path: Path, attested_watch_unit):
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    missing_k1, missing_k2 = "d" * 32, "e" * 32
    _, scope1, path1 = cap.scope_for(config, CCID, missing_k1)
    _, scope2, _ = cap.scope_for(config, SID, missing_k2)

    # Kernel OOM with no commands row: must NOT reconstruct CCID from slice path, must label "not known".
    res1 = watcher.event_command(config, _kernel_oom_event(path1, str(Path(path1).parent)))
    assert res1 is not None
    key1, rec1 = res1
    assert key1 == missing_k1
    assert rec1["session"] == "not known"
    assert rec1["command"] == "(not recorded)"
    assert CCID not in rec1["session"]

    # PID 1 OOM with no commands row: also returns valid record labelled "not known".
    res2 = watcher.event_command(config, _pid1_oom_event(scope2))
    assert res2 is not None
    key2, rec2 = res2
    assert key2 == missing_k2
    assert rec2["session"] == "not known"
    assert rec2["command"] == "(not recorded)"

    # Both commit keyed Mail notices cleanly.
    store = _open_test_store(tmp_path / "engine.sqlite3")
    try:
        msg1, created1 = watcher.send_oom_notice(
            config, key1, 1700000000.0, rec1, store=store, env=attested_watch_unit
        )
        msg2, created2 = watcher.send_oom_notice(
            config, key2, 1700000001.0, rec2, store=store, env=attested_watch_unit
        )
        assert created1 is True and created2 is True
        assert msg1["key"] == f"emergency:job:oc-memory-cap-watch:memory-cap:{scope1}" and "Session: not known" in msg1["body"]
        assert msg2["key"] == f"emergency:job:oc-memory-cap-watch:memory-cap:{scope2}" and "Session: not known" in msg2["body"]
    finally:
        store.close()


def test_attach_keeps_early_result_before_job_path(monkeypatch: pytest.MonkeyPatch):
    bus = FakeSystemdBus()
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"
    monkeypatch.setattr(cap, "cgroup", lambda pid="self": expected)

    def early_done(_cmd, b):
        # Signal arrives BEFORE busctl exits and hands back the job path.
        b.emit_job_removed("/org/freedesktop/systemd1/job/42", "done")
        return 0, 'o "/org/freedesktop/systemd1/job/42"\n', ""

    cap.attach(
        100,
        "engine-room-tools-ses_a.slice",
        f"oc-mem-{CALL}.scope",
        expected,
        bus_factory=lambda: bus,
        run_start_unit=early_done,
    )
    assert not any(ev.startswith("get_job_state:") for ev in bus.events)
    assert not any(ev.startswith("wait_for_job:") for ev in bus.events)

    # Early non-done result refuses immediately.
    bus_fail = FakeSystemdBus()

    def early_failed(_cmd, b):
        b.emit_job_removed("/org/freedesktop/systemd1/job/43", "failed")
        return 0, 'o "/org/freedesktop/systemd1/job/43"\n', ""

    with pytest.raises(cap.AttachError, match="memory_cap_unattached: failed"):
        cap.attach(
            100,
            "engine-room-tools-ses_a.slice",
            f"oc-mem-{CALL}.scope",
            expected,
            bus_factory=lambda: bus_fail,
            run_start_unit=early_failed,
        )


def test_attach_ordered_read_resolves_gone_job(monkeypatch: pytest.MonkeyPatch):
    bus = FakeSystemdBus()
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"
    monkeypatch.setattr(cap, "cgroup", lambda pid="self": expected)

    def start_without_signal(_cmd, _b):
        return 0, 'o "/org/freedesktop/systemd1/job/55"\n', ""

    def ordered_unknown(job_path, b):
        # On the ordered bus, JobRemoved reached the connection just before UnknownObject.
        b.queue_ordered_signal(job_path, "done")
        return None

    bus.get_state_fn = ordered_unknown
    cap.attach(
        101,
        "engine-room-tools-ses_a.slice",
        f"oc-mem-{CALL}.scope",
        expected,
        bus_factory=lambda: bus,
        run_start_unit=start_without_signal,
    )
    assert "get_job_state:/org/freedesktop/systemd1/job/55" in bus.events
    assert not any(ev.startswith("wait_for_job:") for ev in bus.events)

    # Gone job with NO kept result refuses "not known".
    bus_missing = FakeSystemdBus()
    bus_missing.get_state_fn = lambda _jp, _b: None
    with pytest.raises(cap.AttachError, match="memory_cap_unattached: not known"):
        cap.attach(
            101,
            "engine-room-tools-ses_a.slice",
            f"oc-mem-{CALL}.scope",
            expected,
            bus_factory=lambda: bus_missing,
            run_start_unit=start_without_signal,
        )


def test_attach_waits_live_job_no_time_limit(monkeypatch: pytest.MonkeyPatch):
    bus = FakeSystemdBus()
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"
    monkeypatch.setattr(cap, "cgroup", lambda pid="self": expected)

    bus.get_state_fn = lambda _jp, _b: "running"
    waited: list[str] = []

    def wait_live(jp, b):
        waited.append(jp)
        b.emit_job_removed(jp, "done")
        return "done"

    bus.wait_fn = wait_live
    cap.attach(
        102,
        "engine-room-tools-ses_a.slice",
        f"oc-mem-{CALL}.scope",
        expected,
        bus_factory=lambda: bus,
        run_start_unit=lambda _c, _b: (0, 'o "/org/freedesktop/systemd1/job/77"\n', ""),
    )
    assert waited == ["/org/freedesktop/systemd1/job/77"]

    # Live job ending in non-done result refuses with systemd's result.
    bus2 = FakeSystemdBus()
    bus2.get_state_fn = lambda _jp, _b: "waiting"
    bus2.wait_fn = lambda jp, _b: "canceled"
    with pytest.raises(cap.AttachError, match="memory_cap_unattached: canceled"):
        cap.attach(
            102,
            "engine-room-tools-ses_a.slice",
            f"oc-mem-{CALL}.scope",
            expected,
            bus_factory=lambda: bus2,
            run_start_unit=lambda _c, _b: (0, 'o "/org/freedesktop/systemd1/job/78"\n', ""),
        )


def test_attach_connection_loss_refuses():
    expected = "/engine.slice/engine-room.slice/engine-room-tools.slice/engine-room-tools-ses_a.slice/oc-mem-" + CALL + ".scope"

    # Case 1: disconnect during StartTransientUnit.
    bus1 = FakeSystemdBus()

    def drop_during_start(_cmd, b):
        b.disconnected = "bus connection lost"
        return 0, 'o "/org/freedesktop/systemd1/job/80"\n', ""

    with pytest.raises(cap.AttachError, match="memory_cap_unattached: bus connection lost"):
        cap.attach(103, "engine-room-tools-ses_a.slice", f"oc-mem-{CALL}.scope", expected,
                   bus_factory=lambda: bus1, run_start_unit=drop_during_start)

    # Case 2: disconnect during wait_for_job.
    bus2 = FakeSystemdBus()
    bus2.get_state_fn = lambda _jp, _b: "running"

    def drop_during_wait(_jp, b):
        b.disconnected = "systemd manager disconnected"
        raise cap.AttachError(f"memory_cap_unattached: {b.disconnected}")

    bus2.wait_fn = drop_during_wait
    with pytest.raises(cap.AttachError, match="memory_cap_unattached: systemd manager disconnected"):
        cap.attach(103, "engine-room-tools-ses_a.slice", f"oc-mem-{CALL}.scope", expected,
                   bus_factory=lambda: bus2,
                   run_start_unit=lambda _c, _b: (0, 'o "/org/freedesktop/systemd1/job/81"\n', ""))


def test_watcher_quiet_wake_notifies(tmp_path: Path, attested_watch_unit):
    assert watcher.WATCH_QUIET_WAKE_S == 60.0
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    store = _open_test_store(tmp_path / "engine.sqlite3")
    notifications: list[tuple[str, int]] = []
    main_tid = threading.get_ident()
    try:
        r_fd, w_fd = os.pipe()
        with os.fdopen(r_fd, "rb", buffering=0) as r_stream, os.fdopen(w_fd, "wb", buffering=0) as _w_stream:
            reader = SimpleNamespace(stdout=r_stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            rc = watcher.watch(
                config,
                store=store,
                env=attested_watch_unit,
                notify=lambda payload: notifications.append((payload, threading.get_ident())),
                list_boots=lambda: ["boot-cur"],
                open_live=lambda _b: reader,
                quiet_wake_s=0.02,
                max_wakes=2,
            )
            assert rc == 0
        assert [p for p, _t in notifications] == ["READY=1", "WATCHDOG=1", "WATCHDOG=1"]
        assert all(tid == main_tid for _p, tid in notifications)
        with store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 0
    finally:
        store.close()


def test_attach_sets_no_time_limit(monkeypatch: pytest.MonkeyPatch):
    assert "--timeout=infinity" in cap.BUS
    assert "--timeout=2s" not in cap.BUS

    seen_kwargs: list[dict] = []

    def fake_run(cmd, **kw):
        seen_kwargs.append(kw)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(cap.subprocess, "run", fake_run)
    monkeypatch.setattr(cap, "cgroup", lambda _pid="self": "/init.scope")
    cap.move_to("/init.scope", 999)
    assert seen_kwargs and "timeout" not in seen_kwargs[0]

    source = (REPO / "scripts" / "memory_cap_exec.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute) and node.func.attr == "sleep":
                raise AssertionError(f"forbidden sleep call in memory_cap_exec.py line {node.lineno}")
            for kw in node.keywords:
                assert kw.arg != "timeout", f"forbidden timeout= kwarg in memory_cap_exec.py line {node.lineno}"


def test_shim_runs_new_recovery_commands_capped_during_halt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Route (a): halt.lock standing does NOT cause memory_cap_exec.shim to refuse a new recovery command.
    halt_lock = tmp_path / "halt.lock"
    halt_lock.write_text("incident-99\n", encoding="utf-8")
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)
    out_file = tmp_path / "recovery.out"

    def fake_attach(_pid, _session, _scope, expected):
        cg_root = _stage_fake_cgroup(tmp_path / "cg_halt", config, expected)
        monkeypatch.setattr(cap, "CGROUP", cg_root)

    monkeypatch.setattr(cap, "attach", fake_attach)
    with pytest.raises(SystemExit) as exc:
        cap.shim(
            ["-c", f"printf 'recovery-ok' > {out_file}"],
            {**os.environ, cap.REAL_SHELL: "/bin/bash", "CC_CONTEXT_EXECUTION_ID": CCID},
            config_path=REPO / "config" / "command_memory_cap.json",
            profile_fn=lambda: config,
        )
    assert exc.value.code == 0
    assert out_file.read_text(encoding="utf-8") == "recovery-ok"
    assert halt_lock.is_file()
    exec_src = (REPO / "scripts" / "memory_cap_exec.py").read_text(encoding="utf-8")
    assert "halt.lock" not in exec_src and "Store.reader" not in exec_src


def test_no_deleted_room_mail_get_uses_message_by_key(tmp_path: Path, attested_watch_unit):
    watch_src = (REPO / "scripts" / "oc_memory_cap.py").read_text(encoding="utf-8")
    for forbidden in (
        "mail_get",
        "oc_managers",
        "oc_steer",
        "oc_archive_schedule",
        "reconcile_dispatch",
        "DELIVERY_TIMEOUT_S",
        "DB_RETRY_S",
        "record_kind",
    ):
        assert forbidden not in watch_src, f"retired token {forbidden!r} found in oc_memory_cap.py"

    # Also verify AST imports of oc_memory_cap.py stay clean.
    tree = ast.parse(watch_src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for retired_mod in ("oc_managers", "oc_steer", "oc_archive_schedule"):
        assert retired_mod not in imported

    # Live Store + Room.message_by_key / Room.messages round-trip.
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    _, scope, path = cap.scope_for(config, SID, CALL)
    store = _open_test_store(tmp_path / "engine.sqlite3")
    try:
        rec = {
            "session": SID,
            "scope": path,
            "scope_unit": scope,
            "command": "pytest",
            "source": "kernel OOM journal",
            "session_limits": list(config.session),
            "shared_limits": list(config.shared),
            "test": False,
        }
        msg, created = watcher.send_oom_notice(
            config, CALL, 1700000000.0, rec, store=store, env=attested_watch_unit
        )
        assert created is True
        room = Room(store)
        by_key = room.message_by_key(f"emergency:job:oc-memory-cap-watch:memory-cap:{scope}")
        assert by_key["ok"] is True and by_key["data"]["id"] == msg["id"]
        listed = room.messages(to="role:primary", wake="now", kind="notice", newest=True, limit=20)
        assert listed["ok"] is True
        assert any(row["key"] == f"emergency:job:oc-memory-cap-watch:memory-cap:{scope}" for row in listed["items"])
    finally:
        store.close()


# --------------------------------------------------------------------------- Unit-deadline, journald, prune, stallwatch proofs


def test_watch_service_unit_deadlines_and_notify_contract():
    unit_text = (REPO / "scripts" / "systemd" / "oc-memory-cap-watch.service").read_text(encoding="utf-8")
    assert "Type=notify\n" in unit_text
    assert "NotifyAccess=main\n" in unit_text
    assert "WatchdogSec=3600\n" in unit_text
    assert "TimeoutStartSec=3600\n" in unit_text
    assert "TimeoutStopSec=3600\n" in unit_text
    assert "TimeoutAbortSec=3600\n" in unit_text
    assert "[ap:ERSQ0A]" in unit_text
    assert "2026-12-14" in unit_text
    assert 'ExecStart=/bin/bash "@OC_SH@" memory_cap --watch\n' in unit_text
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped\n' in unit_text
    assert "infinity" not in unit_text

    # Tool slices carry StopWhenUnneeded=yes and ZERO timeout/watchdog directives.
    slice_text = (REPO / "scripts" / "systemd" / "engine-room-tools.slice").read_text(encoding="utf-8")
    dropin_text = (
        REPO / "scripts" / "systemd" / "engine-room-tools-.slice.d" / "50-session-memory.conf"
    ).read_text(encoding="utf-8")
    assert "StopWhenUnneeded=yes\n" in dropin_text
    for text in (slice_text, dropin_text):
        for directive in ("TimeoutStartSec=", "TimeoutStopSec=", "TimeoutAbortSec=", "RuntimeMaxSec=", "WatchdogSec="):
            assert directive not in text


def test_journald_oc_oom_conf_and_field_ownership_row():
    jpath = REPO / "scripts" / "systemd" / "journald-oc-oom.conf"
    assert jpath.is_file()
    assert watcher.JOURNALD_DROPIN_NAME == "journald-oc-oom.conf"
    jtext = jpath.read_text(encoding="utf-8")
    assert "[Journal]\n" in jtext
    assert "Storage=persistent\n" in jtext
    assert "MaxRetentionSec=90day\n" in jtext
    assert "SystemMaxUse=" in jtext

    ownership = tomllib.loads((REPO / "config" / "field_ownership.toml").read_text(encoding="utf-8"))
    watch_units = [row for row in ownership["units"] if row["unit"] == "oc-memory-cap-watch.service"]
    assert watch_units == [
        {
            "unit": "oc-memory-cap-watch.service",
            "owner_unit": "unit8",
            "manager": "system",
            "class": "watchdog_daemon",
        }
    ]
    watch_actors = [row for row in ownership["non_session_actors"] if row["id"] == "job:oc-memory-cap-watch"]
    assert len(watch_actors) == 1
    assert set(watch_actors[0]["acts"]) >= {"own_failure", "notice"}


def test_stallwatch_deleted_whole():
    for rel in (
        "scripts/stallwatch/load_recorder.sh",
        "scripts/stallwatch/observer_check.py",
        "scripts/stallwatch/proxy_watchdog.sh",
        "scripts/stallwatch/wake.sh",
    ):
        assert not (REPO / rel).exists(), f"{rel} must be deleted whole"


def test_prune_holds_on_unreadable_cgroup_and_deletes_only_confirmed_absent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    config = cap.Profile(tmp_path / "state")
    cap.initialize(config)
    old_at = time.time() - 8 * 86400
    k_absent, k_live = "4" * 32, "5" * 32
    _, _, p_absent = cap.scope_for(config, SID, k_absent)
    _, _, p_live = cap.scope_for(config, SID, k_live)
    with closing(cap.connection(config)) as db, db:
        db.execute("INSERT INTO commands VALUES (?, ?, ?)", (k_absent, old_at, json.dumps({"scope": p_absent})))
        db.execute("INSERT INTO commands VALUES (?, ?, ?)", (k_live, old_at, json.dumps({"scope": p_live})))

    # Unreadable / absent cgroup root -> holds, deletes 0 rows.
    monkeypatch.setattr(cap, "CGROUP", tmp_path / "missing_cgroup_root")
    assert watcher.prune(config) == 0
    with closing(cap.connection(config)) as db:
        assert len(db.execute("SELECT id FROM commands").fetchall()) == 2

    # Readable cgroup root with p_live present and p_absent absent -> deletes ONLY k_absent.
    cg_root = tmp_path / "real_cgroup_root"
    (cg_root / p_live.lstrip("/")).mkdir(parents=True)
    monkeypatch.setattr(cap, "CGROUP", cg_root)
    assert watcher.prune(config) == 1
    with closing(cap.connection(config)) as db:
        remaining = [r[0] for r in db.execute("SELECT id FROM commands").fetchall()]
    assert remaining == [k_live]


def test_watch_completed_pass_clears_open_fault_and_noops_without_fault(tmp_path: Path, attested_watch_unit):
    """WO-1 (Design §3.15.4 / D4-22 (iv)): clean watch pass clears open fault head via UnitNotices.completed_pass, no-ops cleanly without fault, and fails loud on supervision read errors."""
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)

    # 1. Seed an open fault head via real UnitNotices.stopped; watch(max_wakes=1) clears it BEFORE WATCHDOG=1.
    store = _open_test_store(tmp_path / "engine_fault.sqlite3")
    try:
        with store.write(("state", "supervision")) as tx:
            fault = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-memory-cap-watch.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-memory-cap-watch",
                    "invocation_id": "inv-mem-fail-1",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
        fault_msg_id = fault["message_id"]
        assert Room.over(store).unit_notice("system", "oc-memory-cap-watch.service")["data"]["meaning"] == "fault"

        seen_notifies: list[tuple[str, str]] = []
        r_fd, w_fd = os.pipe()
        with os.fdopen(r_fd, "rb", buffering=0) as r_stream, os.fdopen(w_fd, "wb", buffering=0) as _w_stream:
            reader = SimpleNamespace(stdout=r_stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)

            def _notify(payload: str) -> None:
                head_now = Room.over(store).unit_notice("system", "oc-memory-cap-watch.service")["data"]["meaning"]
                seen_notifies.append((payload, head_now))

            rc = watcher.watch(
                config,
                store=store,
                env={**attested_watch_unit, "INVOCATION_ID": "inv-mem-ok-2"},
                notify=_notify,
                list_boots=lambda: ["boot-cur"],
                open_live=lambda _b: reader,
                quiet_wake_s=0.02,
                max_wakes=1,
            )
            assert rc == 0

        assert seen_notifies == [("READY=1", "fault"), ("WATCHDOG=1", "all_clear")]
        head_ans = Room.over(store).unit_notice("system", "oc-memory-cap-watch.service")
        assert head_ans["ok"] is True
        head = head_ans["data"]
        assert head["meaning"] == "all_clear"
        assert head["reason"] == "completed_pass"
        assert head["source"] == "completed_pass"
        assert head["invocation_id"] == "inv-mem-ok-2"

        msg_ans = Room.over(store).message_by_key(f"unit-notice:system:oc-memory-cap-watch.service:clear:{fault_msg_id}")
        assert msg_ans["ok"] is True
        msg = msg_ans["data"]
        assert msg["id"] == head["message_id"]
        assert msg["sender"] == "job:oc-memory-cap-watch"
        assert msg["to"] == "role:primary"
        assert msg["kind"] == "notice"
        assert msg["delivery"] == "steer"
        assert msg["wake"] == "now"
        assert msg["supersedes"] == fault_msg_id

        # Second clean pass after all_clear is a no-op (still exactly 2 messages: fault + all_clear).
        r_fd2, w_fd2 = os.pipe()
        with os.fdopen(r_fd2, "rb", buffering=0) as r_stream2, os.fdopen(w_fd2, "wb", buffering=0) as _w_stream2:
            reader2 = SimpleNamespace(stdout=r_stream2, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            rc2 = watcher.watch(
                config,
                store=store,
                env={**attested_watch_unit, "INVOCATION_ID": "inv-mem-ok-2"},
                notify=lambda _p: None,
                list_boots=lambda: ["boot-cur"],
                open_live=lambda _b: reader2,
                quiet_wake_s=0.02,
                max_wakes=1,
            )
            assert rc2 == 0
        with store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 2
    finally:
        store.close()

    # 2. Clean no-op (zero Mail message) when no fault head exists.
    clean_store = _open_test_store(tmp_path / "engine_clean.sqlite3")
    try:
        r_fd3, w_fd3 = os.pipe()
        with os.fdopen(r_fd3, "rb", buffering=0) as r_stream3, os.fdopen(w_fd3, "wb", buffering=0) as _w_stream3:
            reader3 = SimpleNamespace(stdout=r_stream3, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            rc3 = watcher.watch(
                config,
                store=clean_store,
                env=attested_watch_unit,
                notify=lambda _p: None,
                list_boots=lambda: ["boot-cur"],
                open_live=lambda _b: reader3,
                quiet_wake_s=0.02,
                max_wakes=1,
            )
            assert rc3 == 0
        assert Room.over(clean_store).unit_notice("system", "oc-memory-cap-watch.service")["code"] == "not_found"
        with clean_store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 0
    finally:
        clean_store.close()

    # 3. Read error (missing supervision schema -> unknown_coverage) propagates loudly and suppresses WATCHDOG=1.
    broken_store = Store.open(tmp_path / "engine_no_supervision.sqlite3", create=True)
    state_schema.ensure(broken_store)
    broken_notifies: list[str] = []
    try:
        r_fd4, w_fd4 = os.pipe()
        with os.fdopen(r_fd4, "rb", buffering=0) as r_stream4, os.fdopen(w_fd4, "wb", buffering=0) as _w_stream4:
            reader4 = SimpleNamespace(stdout=r_stream4, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            with pytest.raises(RuntimeError, match="supervision unit_notice read failed: unknown_coverage"):
                watcher.watch(
                    config,
                    store=broken_store,
                    env=attested_watch_unit,
                    notify=broken_notifies.append,
                    list_boots=lambda: ["boot-cur"],
                    open_live=lambda _b: reader4,
                    quiet_wake_s=0.02,
                    max_wakes=1,
                )
        assert broken_notifies == ["READY=1"]
    finally:
        broken_store.close()


def test_watch_completed_pass_refuses_unattested_caller_when_fault_open(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    """WO-1 ([ap:BFXY9D], Design §3.1/I-3): unattested callers (plain shell, wrong unit, session env var, missing 'notice' act) cannot clear an open fault head via _clear_open_fault_on_completed_pass or watch(), write zero all_clear rows, and suppress WATCHDOG=1; no-fault passes still return None with zero writes."""
    config = cap.Profile(tmp_path / "cap-state")
    cap.initialize(config)
    ns_link = tmp_path / "proc_self_ns_cgroup"
    os.symlink(engine_identity.INIT_CGROUP_NS, ns_link)
    cg_file = tmp_path / "proc_self_cgroup"
    monkeypatch.setattr(engine_identity, "DEFAULT_NS_LINK", ns_link)
    monkeypatch.setattr(engine_identity, "DEFAULT_CGROUP_FILE", cg_file)
    monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", REPO / "config" / "field_ownership.toml")

    # 1. Seed a real open fault head for oc-memory-cap-watch.service.
    store = _open_test_store(tmp_path / "engine_unattested.sqlite3")
    try:
        with store.write(("state", "supervision")) as tx:
            fault = UnitNotices.stopped(
                tx,
                {
                    "manager": "system",
                    "unit": "oc-memory-cap-watch.service",
                    "meaning": "fault",
                    "reason": "execution_failed",
                    "source": "stop",
                    "sender": "job:oc-memory-cap-watch",
                    "invocation_id": "inv-mem-fail-unattested",
                    "service_result": "watchdog",
                    "exit_code": "killed",
                    "exit_status": 6,
                    "observed_at": 1000.0,
                },
            )
        fault_msg_id = fault["message_id"]

        def _assert_fault_unchanged() -> None:
            head_ans = Room.over(store).unit_notice("system", "oc-memory-cap-watch.service")
            assert head_ans["ok"] is True
            assert head_ans["data"]["meaning"] == "fault"
            assert head_ans["data"]["message_id"] == fault_msg_id
            assert (
                Room.over(store).message_by_key(
                    f"unit-notice:system:oc-memory-cap-watch.service:clear:{fault_msg_id}"
                )["ok"]
                is False
            )
            with store.read_snapshot() as snap:
                rows = snap.read("SELECT id, key, sender FROM messages")
                assert len(rows) == 1
                assert rows[0]["id"] == fault_msg_id

        cases = [
            (
                "plain_shell",
                "0::/user.slice/user-1000.slice/session-1.scope\n",
                {"HOME": str(tmp_path)},
                "not_attested",
            ),
            (
                "wrong_listed_unit",
                "0::/system.slice/oc-boom.service\n",
                {"HOME": str(tmp_path)},
                "not_attested",
            ),
            (
                "session_env_present",
                "0::/system.slice/oc-memory-cap-watch.service\n",
                {"HOME": str(tmp_path), "OPENCODE_SESSION_ID": SID},
                "not_attested",
            ),
        ]

        for label, cg_line, call_env, expected_code in cases:
            cg_file.write_text(cg_line, encoding="utf-8")

            # Direct helper refuses before store.write / UnitNotices.completed_pass.
            with pytest.raises(engine_identity.IdentityRefused) as direct_err:
                watcher._clear_open_fault_on_completed_pass(store, env=call_env)
            assert direct_err.value.code == expected_code, label
            _assert_fault_unchanged()

            # watch() quiet-wake pass propagates IdentityRefused loudly and MUST NOT emit WATCHDOG=1.
            seen_notifies: list[str] = []
            r_fd, w_fd = os.pipe()
            with os.fdopen(r_fd, "rb", buffering=0) as r_stream, os.fdopen(w_fd, "wb", buffering=0) as _w_stream:
                reader = SimpleNamespace(stdout=r_stream, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
                with pytest.raises(engine_identity.IdentityRefused) as watch_err:
                    watcher.watch(
                        config,
                        store=store,
                        env=call_env,
                        notify=seen_notifies.append,
                        list_boots=lambda: ["boot-cur"],
                        open_live=lambda _b: reader,
                        quiet_wake_s=0.02,
                        max_wakes=1,
                    )
                assert watch_err.value.code == expected_code, label
            assert seen_notifies == ["READY=1"], label
            _assert_fault_unchanged()

        # Boot-replay pass also refuses unattested caller and suppresses WATCHDOG=1.
        cg_file.write_text("0::/system.slice/oc-boom.service\n", encoding="utf-8")
        replay_notifies: list[str] = []
        with pytest.raises(engine_identity.IdentityRefused) as replay_err:
            watcher.watch(
                config,
                store=store,
                env={"HOME": str(tmp_path)},
                notify=replay_notifies.append,
                list_boots=lambda: ["boot-old", "boot-cur"],
                replay_boot=lambda _b: [],
                open_live=lambda _b: (_ for _ in ()).throw(AssertionError("open_live must not run")),
                quiet_wake_s=0.02,
                max_wakes=1,
            )
        assert replay_err.value.code == "not_attested"
        assert replay_notifies == ["READY=1"]
        _assert_fault_unchanged()

        # Listed unit missing 'notice' act raises IdentityRefused("act_not_listed") and suppresses WATCHDOG=1.
        cg_file.write_text("0::/system.slice/oc-memory-cap-watch.service\n", encoding="utf-8")
        no_notice_toml = tmp_path / "field_ownership_no_notice.toml"
        no_notice_toml.write_text(
            '[[non_session_actors]]\n'
            'id = "job:oc-memory-cap-watch"\n'
            'kind = "job"\n'
            'unit = "oc-memory-cap-watch.service"\n'
            'acts = ["own_failure"]\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", no_notice_toml)
        act_notifies: list[str] = []
        r_fd2, w_fd2 = os.pipe()
        with os.fdopen(r_fd2, "rb", buffering=0) as r_stream2, os.fdopen(w_fd2, "wb", buffering=0) as _w_stream2:
            reader2 = SimpleNamespace(stdout=r_stream2, poll=lambda: None, terminate=lambda: None, wait=lambda: None)
            with pytest.raises(engine_identity.IdentityRefused) as act_err:
                watcher.watch(
                    config,
                    store=store,
                    env={"HOME": str(tmp_path)},
                    notify=act_notifies.append,
                    list_boots=lambda: ["boot-cur"],
                    open_live=lambda _b: reader2,
                    quiet_wake_s=0.02,
                    max_wakes=1,
                )
            assert act_err.value.code == "act_not_listed"
        assert act_notifies == ["READY=1"]
        _assert_fault_unchanged()
    finally:
        store.close()

    # 2. Without an open fault head (not_found), unattested caller returns None with zero SQLite writes.
    monkeypatch.setattr(engine_identity, "DEFAULT_OWNERSHIP_CONFIG", REPO / "config" / "field_ownership.toml")
    cg_file.write_text("0::/user.slice/user-1000.slice/session-1.scope\n", encoding="utf-8")
    clean_store = _open_test_store(tmp_path / "engine_no_fault.sqlite3")
    try:
        assert watcher._clear_open_fault_on_completed_pass(clean_store, env={"HOME": str(tmp_path)}) is None
        with clean_store.read_snapshot() as snap:
            assert snap.read("SELECT count(*) AS c FROM messages")[0]["c"] == 0
            assert snap.read("SELECT count(*) AS c FROM unit_notices")[0]["c"] == 0
    finally:
        clean_store.close()
