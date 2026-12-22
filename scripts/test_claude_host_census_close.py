"""Unit 3 · Checkpoint 3a · U3-P7 pidfd-verified stop & fail-closed census tests."""
from __future__ import annotations

import ast
import asyncio
import errno
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from claude_headless import census, close_task
from engine.state import process as process_state


def _spawn_sleeper(
    *,
    env: dict[str, str] | None = None,
    ignore_sigterm: bool = False,
) -> subprocess.Popen:
    code = (
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)"
        if ignore_sigterm
        else "import time; print('ready', flush=True); time.sleep(60)"
    )
    full_env = {**os.environ, **(env or {})}
    child = subprocess.Popen([sys.executable, "-c", code], env=full_env, stdout=subprocess.PIPE)
    # Mirror /proc only after the fixture has executed and installed its signal policy.
    assert child.stdout is not None
    try:
        assert child.stdout.readline() == b"ready\n"
    finally:
        child.stdout.close()
    return child


def _mirror_live_child_proc(proc_root: Path, pid: int, *, environ_bytes: bytes | None = None) -> dict:
    """Create a private tmp_path/proc/<pid> mirroring a live child's /proc/<pid>/stat & environ.

    Keeps Linux kernel os.pidfd_open/pidfd_send_signal/loop.add_reader live on the real child while
    isolating census.by_binding from WSL's permanent EACCES uid=1000 systemd/(sd-pam)/gpg-agent entries.
    """
    real_stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    real_env = environ_bytes if environ_bytes is not None else Path(f"/proc/{pid}/environ").read_bytes()
    entry = proc_root / str(pid)
    entry.mkdir(parents=True, exist_ok=True)
    (entry / "stat").write_text(real_stat, encoding="utf-8")
    (entry / "environ").write_bytes(real_env)
    witness = process_state.capture_witness(pid)
    assert witness is not None
    return witness


def _refresh_mirrored_stat(proc_root: Path, pid: int) -> None:
    """Sync mirrored stat to real /proc/<pid>/stat (or remove it once reaped)."""
    real_stat_path = Path(f"/proc/{pid}/stat")
    mirror_dir = proc_root / str(pid)
    if not mirror_dir.exists():
        return
    if real_stat_path.exists():
        (mirror_dir / "stat").write_text(real_stat_path.read_text(encoding="utf-8"), encoding="utf-8")
    else:
        for child in mirror_dir.iterdir():
            child.unlink()
        mirror_dir.rmdir()


def _make_stat_text(pid: int, state: str, ppid: int, start_ticks: int) -> str:
    # /proc/<pid>/stat: pid (comm) state ppid pgrp session tty_nr tpgid flags minflt cminflt majflt
    # cmajflt utime stime cutime cstime priority nice num_threads itrealvalue starttime
    rest = [state, str(ppid)] + ["0"] * 17 + [str(start_ticks)]
    return f"{pid} (proc) {' '.join(rest)}\n"


def _busctl_result(returncode: int = 0):
    """Fake CompletedProcess rejecting any stdout/stderr text access (KillUnit outcome never reads it)."""

    class _Result:
        def __init__(self) -> None:
            self.returncode = returncode

        @property
        def stdout(self):
            raise AssertionError("KillUnit stdout text must not be read")

        @property
        def stderr(self):
            raise AssertionError("KillUnit stderr text must not be read")

    return _Result()


def _cgroup_world(tmp_path: Path, scope_unit: str = "oc-neon-teardown-g1.scope"):
    """Private boot id, cgroup root with one engine-room.slice scope and populated cgroup.events."""
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-A\n", encoding="utf-8")
    cg_root = tmp_path / "cgroup"
    scope_dir = cg_root / "engine-room.slice" / scope_unit
    scope_dir.mkdir(parents=True)
    events = scope_dir / "cgroup.events"
    events.write_text("populated 1\n", encoding="utf-8")
    run_scope = f"/engine-room.slice/{scope_unit}"
    return boot_file, cg_root, scope_dir, events, run_scope


def test_stop_uses_pidfd_verified_against_start_ticks(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """L364 proof: open_verified_pidfd checks start_ticks + boot_id while holding fd; reused PID is never signaled."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-pidfd-1", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)

        # 1. Wrong start_ticks (PID reuse) -> returns 'gone' and NEVER sends signal.
        sent_signals: list[tuple[int, int]] = []
        real_send = signal.pidfd_send_signal

        def _spy_send(fd: int, sig: int) -> None:
            sent_signals.append((fd, sig))
            real_send(fd, sig)

        monkeypatch.setattr(signal, "pidfd_send_signal", _spy_send)
        bad_witness = {**witness, "pid_start": witness["pid_start"] + 99999}
        state, fd = close_task.open_verified_pidfd(
            bad_witness["pid"], bad_witness["pid_start"], bad_witness["boot_id"]
        )
        assert (state, fd) == ("gone", None)
        assert sent_signals == []
        assert child.poll() is None  # Still alive; reused PID untouched!

        # 2. Exact matching witness -> Host.stop_session delegates to stop_generation (pidfd_open + verify + pidfd_send_signal).
        from claude_headless import host as host_mod

        fake_host = object.__new__(host_mod.Host)
        fake_host.sessions = {}
        fake_host.engine_store = None
        fake_host.proc = Path("/proc")
        fake_host.boot_id_path = Path("/proc/sys/kernel/random/boot_id")
        fake_host.cgroup_root = Path("/sys/fs/cgroup")
        res = asyncio.run(
            host_mod.Host.stop_session(
                fake_host,
                "cc-pidfd-1",
                1,
                witness=witness,
                run_scope=None,
                reason="close",
                stop_grace_s=2.0,
                kill_grace_s=1.0,
                proc=Path("/proc"),  # Test stat verify directly against real /proc on open_verified_pidfd
            )
        )
        # Child exited via pidfd_send_signal (real /proc scan may report not_known due to WSL EACCES entries,
        # so assert kernel signal delivery and child exit directly!).
        assert len(sent_signals) >= 1
        child.wait(timeout=5)
        assert child.returncode is not None
        assert res["status"] in ("orphans_ended", "not_known")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_census_by_binding_no_proc_swallows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """census.by_binding names unreadable iterdir, stat, stat_parse, and environ entries with zero swallows."""
    # 1. iterdir OSError -> recorded in unknown_proc_entries (never silently empty).
    missing_proc = tmp_path / "no-such-proc"
    res_missing = census.by_binding("cc-s1", 1, proc=missing_proc)
    assert res_missing["processes"] == []
    assert len(res_missing["unknown_proc_entries"]) == 1
    assert res_missing["unknown_proc_entries"][0]["step"] == "iterdir"

    # 2. Unparseable stat + unreadable stat + unreadable environ -> all named in unknown_proc_entries.
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    p_bad_stat = proc_root / "101"
    p_bad_stat.mkdir()
    (p_bad_stat / "stat").write_text("corrupt stat line", encoding="utf-8")
    (p_bad_stat / "environ").write_bytes(b"")

    p_no_perm_stat = proc_root / "102"
    p_no_perm_stat.mkdir()
    stat_102 = p_no_perm_stat / "stat"
    stat_102.write_text(_make_stat_text(102, "S", 1, 1000), encoding="utf-8")
    (p_no_perm_stat / "environ").write_bytes(b"")

    p_no_perm_env = proc_root / "103"
    p_no_perm_env.mkdir()
    (p_no_perm_env / "stat").write_text(_make_stat_text(103, "S", 1, 2000), encoding="utf-8")
    env_103 = p_no_perm_env / "environ"
    env_103.write_bytes(b"CC_CONTEXT_EXECUTION_ID=cc-s1\0CC_CONTEXT_GENERATION=1\0")

    stat_102.chmod(0o000)
    env_103.chmod(0o000)
    try:
        res = census.by_binding("cc-s1", 1, proc=proc_root, host_uid=os.getuid())
        by_pid = {row["pid"]: row["step"] for row in res["unknown_proc_entries"]}
        assert by_pid[101] == "stat_parse"
        assert by_pid[102] == "stat"
        assert by_pid[103] == "environ"
        assert res["processes"] == []
    finally:
        stat_102.chmod(0o600)
        env_103.chmod(0o600)

    # 3. neon_login_path ignores OC_NEON_LOGIN_PATH completely.
    monkeypatch.setenv("OC_NEON_LOGIN_PATH", str(tmp_path / "forged-login"))
    assert census.neon_login_path() == census.NEON_LOGIN_PATH
    assert census.neon_login_path(tmp_path / "explicit-test-login") == tmp_path / "explicit-test-login"


def test_reap_defunct_immediate_no_age_timer(tmp_path: Path) -> None:
    """reap_defunct immediately reaps freshly exited zombie children with zero 3600 s age threshold."""
    # Real freshly exited zombie child (age ~0s) reaped immediately on real /proc.
    zombie = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        # Wait via kernel pidfd until the child exits into zombie state 'Z' (before waitpid).
        zfd = os.pidfd_open(zombie.pid)
        try:
            ready, _, _ = select.select([zfd], [], [], 5.0)
            assert ready == [zfd]
        finally:
            os.close(zfd)
        reaped = census.reap_defunct()
        assert zombie.pid in reaped
    finally:
        if zombie.poll() is None:
            zombie.wait(timeout=5)

    # Injectable proc + waitpid check (non-matching ppid & non-Z skipped; matching Z reaped; iterdir OSError propagates).
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    for pid, state, ppid in ((201, "Z", 9999), (202, "S", 9999), (203, "Z", 8888)):
        d = proc_root / str(pid)
        d.mkdir()
        (d / "stat").write_text(_make_stat_text(pid, state, ppid, 100), encoding="utf-8")

    waited: list[tuple[int, int]] = []

    def _fake_waitpid(pid: int, flags: int) -> tuple[int, int]:
        waited.append((pid, flags))
        return (pid, 0)

    assert census.reap_defunct(proc=proc_root, host_pid=9999, waitpid=_fake_waitpid) == [201]
    assert waited == [(201, os.WNOHANG)]

    with pytest.raises(FileNotFoundError):
        census.reap_defunct(proc=tmp_path / "missing-proc")


def test_close_task_returns_stuck_and_orphans_to_caller_no_collector() -> None:
    """close_task.py has zero collector/session_card/card_writer/host.sqlite3 dependencies or writes."""
    src = Path(close_task.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    for forbidden in ("session_card", "card_writer", "collector", "sqlite3"):
        assert forbidden not in imported
    for forbidden in ("session_card", "card_writer", "collector"):
        assert forbidden not in src
    # Verify zero sqlite3 calls/references in executable code (AST Name/Attribute nodes).
    names_in_ast = {
        n.id for n in ast.walk(tree) if isinstance(n, ast.Name)
    } | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    assert "sqlite3" not in names_in_ast


def test_by_binding_own_uid_only_unknown_entries_named(tmp_path: Path) -> None:
    """by_binding filters to host_uid only and unknown_proc_entries forces stop_generation to not_known."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()

    # Matching process under os.getuid()
    p_match = proc_root / "301"
    p_match.mkdir()
    (p_match / "stat").write_text(_make_stat_text(301, "S", 1, 5555), encoding="utf-8")
    (p_match / "environ").write_bytes(b"CC_CONTEXT_EXECUTION_ID=cc-uid\0CC_CONTEXT_GENERATION=2\0")

    # Wrong generation must NOT match
    p_other_gen = proc_root / "302"
    p_other_gen.mkdir()
    (p_other_gen / "stat").write_text(_make_stat_text(302, "S", 1, 6666), encoding="utf-8")
    (p_other_gen / "environ").write_bytes(b"CC_CONTEXT_EXECUTION_ID=cc-uid\0CC_CONTEXT_GENERATION=1\0")

    # Own UID sees 301 only; foreign host_uid skips own-UID entries cleanly (returns empty).
    own = census.by_binding("cc-uid", 2, proc=proc_root, host_uid=os.getuid())
    assert own == {"processes": [{"pid": 301, "pid_start": 5555}], "unknown_proc_entries": []}
    foreign = census.by_binding("cc-uid", 2, proc=proc_root, host_uid=os.getuid() + 1)
    assert foreign == {"processes": [], "unknown_proc_entries": []}

    # Unreadable same-user environ forces stop_generation to not_known (proc_entries_unreadable), never already_absent!
    p_unreadable = proc_root / "303"
    p_unreadable.mkdir()
    (p_unreadable / "stat").write_text(_make_stat_text(303, "S", 1, 7777), encoding="utf-8")
    env_303 = p_unreadable / "environ"
    env_303.write_bytes(b"CC_CONTEXT_EXECUTION_ID=cc-other\0CC_CONTEXT_GENERATION=1\0")
    env_303.chmod(0o000)
    try:
        res = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-absent-session",
                1,
                witness=None,
                run_scope=None,
                reason="close",
                proc=proc_root,
            )
        )
        assert res["status"] == "not_known"
        assert res["code"] == "proc_entries_unreadable"
        assert res["reason"] == "close"
        assert res["scope"] == "identity_carrying_only"
        assert any(row["pid"] == 303 and row["step"] == "environ" for row in res["unknown_proc_entries"])
    finally:
        env_303.chmod(0o600)


def _unreadable_environ_entry(
    proc_root: Path, monkeypatch: pytest.MonkeyPatch, *, start_ticks: int
) -> list[Path]:
    """One own-UID candidate with a readable stat and a deterministically unreadable environ."""
    entry = proc_root / "756"
    entry.mkdir(parents=True)
    (entry / "stat").write_text(_make_stat_text(756, "S", 1, start_ticks), encoding="utf-8")
    env_path = entry / "environ"
    reads: list[Path] = []
    real_read = Path.read_bytes

    def read_bytes(path: Path) -> bytes:
        if path == env_path:
            reads.append(path)
            raise PermissionError(errno.EACCES, "fixture environ is unreadable", str(path))
        return real_read(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    return reads


def test_older_unreadable_entry_is_not_a_candidate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from oc_seat import _validate_native_stop_result

    proc_root = tmp_path / "proc"
    environ_reads = _unreadable_environ_entry(proc_root, monkeypatch, start_ticks=563)
    current_boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
    assert current_boot is not None
    res = asyncio.run(close_task.stop_generation(
        None, "cc-floor", 1,
        witness={"pid": 99999999, "pid_start": 141817, "boot_id": current_boot},
        run_scope=None, proc=proc_root,
    ))
    assert res["status"] == "already_absent"
    assert res["unknown_proc_entries"] == []
    assert environ_reads == []  # The stat floor applies before reading environ.
    _validate_native_stop_result("claude", "cc-floor", res)


@pytest.mark.parametrize("start_ticks", [141817, 141818])
def test_unreadable_entry_not_older_than_floor_stays_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, start_ticks: int
) -> None:
    from oc_seat import EngineStopFailed, _validate_native_stop_result

    proc_root = tmp_path / "proc"
    _unreadable_environ_entry(proc_root, monkeypatch, start_ticks=start_ticks)
    current_boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
    assert current_boot is not None
    res = asyncio.run(close_task.stop_generation(
        None, "cc-floor", 1,
        witness={"pid": 99999999, "pid_start": 141817, "boot_id": current_boot},
        run_scope=None, proc=proc_root,
    ))
    assert res["status"] == "not_known"
    assert res["code"] == "proc_entries_unreadable"
    assert [(row["pid"], row["step"]) for row in res["unknown_proc_entries"]] == [(756, "environ")]
    with pytest.raises(EngineStopFailed) as exc:
        _validate_native_stop_result("claude", "cc-floor", res)
    assert exc.value.code == "proc_entries_unreadable"


@pytest.mark.parametrize("pid_start, boot_id, kernel_boot", [
    (None, "boot-A", "boot-A"),
    ("141817", "boot-A", "boot-A"),
    (True, "boot-A", "boot-A"),
    (141817, None, "boot-A"),
    (141817, "boot-B", "boot-A"),
    (141817, "boot-A", None),
])
def test_by_binding_unusable_floor_excludes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid_start, boot_id, kernel_boot
) -> None:
    proc_root = tmp_path / "proc"
    _unreadable_environ_entry(proc_root, monkeypatch, start_ticks=563)
    boot_file = tmp_path / "boot_id"
    if kernel_boot is not None:
        boot_file.write_text(kernel_boot + "\n", encoding="utf-8")
    res = census.by_binding(
        "cc-floor", 1, proc=proc_root, pid_start=pid_start, boot_id=boot_id, boot_id_path=boot_file,
    )
    assert res["processes"] == []
    assert [(row["pid"], row["step"]) for row in res["unknown_proc_entries"]] == [(756, "environ")]


def test_stop_forwards_witness_floor_to_both_scans(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Both real census calls get the captured witness, not recorded_boot_id or a replacement row."""
    proc_root = tmp_path / "proc"
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-two-scans", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        _unreadable_environ_entry(proc_root, monkeypatch, start_ticks=563)
        original_scan = census.by_binding
        floors: list[tuple] = []

        def scan(*args, **kwargs):
            floors.append((kwargs.get("pid_start"), kwargs.get("boot_id")))
            if len(floors) > 1:
                _refresh_mirrored_stat(proc_root, child.pid)
            return original_scan(*args, **kwargs)

        monkeypatch.setattr(census, "by_binding", scan)
        res = asyncio.run(close_task.stop_generation(
            None, "cc-two-scans", 1, witness=witness, proc=proc_root,
            stop_grace_s=2.0, kill_grace_s=1.0,
        ))
        assert floors == [(witness["pid_start"], witness["boot_id"])] * 2
        assert res["status"] == "orphans_ended"
        assert res["unknown_proc_entries"] == []
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_close_stuck_after_bounded_waits_never_stored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When a process survives STOP_GRACE_S and KILL_GRACE_S, close_stuck is returned synchronously and never stored."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-stuck-1", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        sent: list[int] = []
        # Suppress actual signal delivery to prove bounded escalation SIGTERM -> SIGKILL -> close_stuck deterministically.
        monkeypatch.setattr(signal, "pidfd_send_signal", lambda _fd, sig: sent.append(sig))

        class _ImmutableOwner:
            def __setattr__(self, name, value):
                raise AssertionError(f"stop_generation must never mutate owner ({name}={value!r})")

        res = asyncio.run(
            close_task.stop_generation(
                _ImmutableOwner(),
                "cc-stuck-1",
                1,
                witness=witness,
                run_scope=None,
                reason="close",
                stop_grace_s=0.05,
                kill_grace_s=0.05,
                proc=proc_root,
            )
        )
        assert sent == [signal.SIGTERM, signal.SIGKILL]
        assert res["status"] == "close_stuck"
        assert res["code"] == "close_stuck"
        assert res["reason"] == "close"
        assert res["pids"] == [child.pid]
        assert res["scope"] == "identity_carrying_only"
        assert set(res) == {"status", "code", "reason", "pids", "scope", "detail", "unknown_proc_entries"}
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_close_wait_off_loop_pidfd_reader(tmp_path: Path) -> None:
    """_await_pidfds / stop_generation uses loop.add_reader so concurrent coroutines keep running off-loop."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    # Child ignores SIGTERM so stop_generation waits through stop_grace_s then kills via SIGKILL.
    child = _spawn_sleeper(
        env={"CC_CONTEXT_EXECUTION_ID": "cc-offloop", "CC_CONTEXT_GENERATION": "1"},
        ignore_sigterm=True,
    )
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        ticks = 0

        async def _run() -> dict:
            nonlocal ticks

            async def _ticker() -> None:
                nonlocal ticks
                loop = asyncio.get_running_loop()
                for _ in range(5):
                    fut = loop.create_future()
                    loop.call_later(0.02, fut.set_result, None)
                    await fut
                    ticks += 1

            task = asyncio.create_task(_ticker())
            res = await close_task.stop_generation(
                None,
                "cc-offloop",
                1,
                witness=witness,
                run_scope=None,
                reason="close",
                stop_grace_s=0.15,
                kill_grace_s=2.0,
                proc=proc_root,
            )
            await task
            return res

        # Sync mirrored stat after child dies so rescan sees zombie/gone cleanly.
        orig_by_binding = census.by_binding
        calls = 0

        def _syncing_by_binding(*a, **kw):
            nonlocal calls
            calls += 1
            if calls > 1:
                _refresh_mirrored_stat(proc_root, child.pid)
            return orig_by_binding(*a, **kw)

        mp = pytest.MonkeyPatch()
        mp.setattr(census, "by_binding", _syncing_by_binding)
        try:
            res = asyncio.run(_run())
        finally:
            mp.undo()

        assert ticks >= 5  # Event loop stayed completely unblocked while pidfd wait ran!
        assert res["status"] == "orphans_ended"
        assert res["pids"] == [child.pid]
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_reclose_stops_population_when_frontend_gone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """When the frontend is already gone (or witness=None), population stop still runs and ends lingering children."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    orphan = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-reclose", "CC_CONTEXT_GENERATION": "2"})
    try:
        _mirror_live_child_proc(proc_root, orphan.pid)
        current_boot = process_state._read_boot_id(process_state.BOOT_ID_PATH)
        assert current_boot is not None
        # Frontend witness points to a dead/non-existent PID (already gone).
        gone_frontend_witness = {"pid": 99999999, "pid_start": 1, "boot_id": current_boot}

        orig_by_binding = census.by_binding
        scan_count = 0

        def _syncing_by_binding(*a, **kw):
            nonlocal scan_count
            scan_count += 1
            if scan_count > 1:
                _refresh_mirrored_stat(proc_root, orphan.pid)
            return orig_by_binding(*a, **kw)

        monkeypatch.setattr(census, "by_binding", _syncing_by_binding)
        res1 = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-reclose",
                2,
                witness=gone_frontend_witness,
                run_scope=None,
                reason="close",
                stop_grace_s=2.0,
                kill_grace_s=1.0,
                proc=proc_root,
            )
        )
        assert res1["status"] == "orphans_ended"
        assert res1["code"] is None
        assert res1["pids"] == [orphan.pid]
        orphan.wait(timeout=5)
        _refresh_mirrored_stat(proc_root, orphan.pid)

        # Second close once population is empty returns already_absent.
        res2 = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-reclose",
                2,
                witness=gone_frontend_witness,
                run_scope=None,
                reason="close",
                proc=proc_root,
            )
        )
        assert res2["status"] == "already_absent"
        assert res2["code"] is None
        assert res2["pids"] == []
    finally:
        if orphan.poll() is None:
            orphan.kill()
        orphan.wait(timeout=5)


def test_orphans_ended_identity_scope_stated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Identity-carrying Claude stop explicitly states scope='identity_carrying_only' in result and detail."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-scope-msg", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        orig_by_binding = census.by_binding
        n = 0

        def _syncing(*a, **kw):
            nonlocal n
            n += 1
            if n > 1:
                _refresh_mirrored_stat(proc_root, child.pid)
            return orig_by_binding(*a, **kw)

        monkeypatch.setattr(census, "by_binding", _syncing)
        res = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-scope-msg",
                1,
                witness=witness,
                run_scope=None,
                reason="close",
                stop_grace_s=2.0,
                kill_grace_s=1.0,
                proc=proc_root,
            )
        )
        assert res["status"] == "orphans_ended"
        assert res["scope"] == "identity_carrying_only"
        assert res["detail"] == "orphans_ended (identity-carrying processes only)"
        assert res["pids"] == [child.pid]
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_stop_generation_replace_writes_no_close_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reason='replace' stops generation g without mutating owner or writing close_requested_at; old boot short-circuits."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-replace-1", "CC_CONTEXT_GENERATION": "3"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        orig_by_binding = census.by_binding
        n = 0

        def _syncing(*a, **kw):
            nonlocal n
            n += 1
            if n > 1:
                _refresh_mirrored_stat(proc_root, child.pid)
            return orig_by_binding(*a, **kw)

        monkeypatch.setattr(census, "by_binding", _syncing)

        class _GuardOwner:
            def __setattr__(self, name, value):
                raise AssertionError(f"replace stop must not mutate owner ({name})")

        res = asyncio.run(
            close_task.stop_generation(
                _GuardOwner(),
                "cc-replace-1",
                3,
                witness=witness,
                run_scope=None,
                reason="replace",
                stop_grace_s=2.0,
                kill_grace_s=1.0,
                proc=proc_root,
            )
        )
        assert res["status"] == "orphans_ended"
        assert res["code"] is None
        assert res["reason"] == "replace"
        assert res["pids"] == [child.pid]
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)

    # Boot-id mismatch short-circuits to already_absent for BOTH reason='close' and reason='replace'.
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-current-222\n", encoding="utf-8")
    for reason in ("close", "replace"):
        res_old_boot = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-old-boot",
                1,
                witness={"pid": 12345, "pid_start": 99, "boot_id": "boot-old-111"},
                run_scope=None,
                reason=reason,  # type: ignore[arg-type]
                boot_id_path=boot_file,
                proc=tmp_path / "unreadable-proc-not-touched",
            )
        )
        assert res_old_boot["status"] == "already_absent"
        assert res_old_boot["code"] is None
        assert res_old_boot["reason"] == reason
        assert res_old_boot["pids"] == []


def test_stop_generation_replace_stuck_refuses_no_spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reason='replace' returns code='old_generation_stop_stuck' naming remaining pids when stop stays stuck."""
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-rep-stuck", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        monkeypatch.setattr(signal, "pidfd_send_signal", lambda _fd, _sig: None)

        res = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-rep-stuck",
                1,
                witness=witness,
                run_scope=None,
                reason="replace",
                stop_grace_s=0.05,
                kill_grace_s=0.05,
                proc=proc_root,
            )
        )
        assert res["status"] == "close_stuck"
        assert res["code"] == "old_generation_stop_stuck"
        assert res["reason"] == "replace"
        assert res["pids"] == [child.pid]
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_stop_generation_replace_unreadable_witness_refuses_frontend_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Malformed or unreadable witness signals nothing and returns frontend_not_known (replace) / process_not_known (close)."""
    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: sent.append((fd, sig)))

    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-same\n", encoding="utf-8")

    # Malformed witness (pid=None on same boot) -> signals nothing, frontend_not_known on replace / process_not_known on close
    res_rep = asyncio.run(
        close_task.stop_generation(
            None,
            "cc-bad-wit",
            1,
            witness={"pid": None, "pid_start": None, "boot_id": "boot-same"},
            run_scope=None,
            reason="replace",
            boot_id_path=boot_file,
        )
    )
    assert res_rep["status"] == "not_known"
    assert res_rep["code"] == "frontend_not_known"
    assert res_rep["pids"] == []

    res_cls = asyncio.run(
        close_task.stop_generation(
            None,
            "cc-bad-wit",
            1,
            witness={"pid": None, "pid_start": None, "boot_id": "boot-same"},
            run_scope=None,
            reason="close",
            boot_id_path=boot_file,
        )
    )
    assert res_cls["status"] == "not_known"
    assert res_cls["code"] == "process_not_known"
    assert res_cls["pids"] == []

    # Unreadable boot_id -> signals nothing, not_known
    res_boot = asyncio.run(
        close_task.stop_generation(
            None,
            "cc-bad-wit",
            1,
            witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "boot-same"},
            run_scope=None,
            reason="replace",
            boot_id_path=tmp_path / "missing-boot-id",
        )
    )
    assert res_boot["status"] == "not_known"
    assert res_boot["code"] == "frontend_not_known"
    assert sent == []


def test_scope_emptied_one_rule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """ONE scope-emptied rule (Design §3.1:27) + KillUnit + off-loop epoll wait without cgroup.procs."""
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-A\n", encoding="utf-8")
    cg_root = tmp_path / "cgroup"
    parent_slice = cg_root / "engine-room.slice"
    scope_dir = parent_slice / "agy-gen-1.scope"
    scope_dir.mkdir(parents=True)
    events = scope_dir / "cgroup.events"

    # 1. populated 0 -> emptied; populated 1 -> populated; malformed -> not_known
    events.write_text("populated 0\nfrozen 0\n", encoding="utf-8")
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "emptied"

    events.write_text("populated 1\nfrozen 0\n", encoding="utf-8")
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "populated"

    events.write_text("frozen 0\n", encoding="utf-8")
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"

    # 2. Boot-id mismatch -> emptied even if scope directory still has populated 1
    events.write_text("populated 1\n", encoding="utf-8")
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-OLD", boot_id_path=boot_file, cgroup_root=cg_root) == "emptied"

    # 3. Unreadable boot_id or missing recorded_boot_id -> not_known
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id=None, boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=tmp_path / "missing-boot", cgroup_root=cg_root) == "not_known"

    # 4. Path traversal & malformed scope paths -> not_known
    for bad_scope in (None, "", "/", "//engine-room.slice/a", "/engine-room.slice/../etc", "/engine-room.slice/./a", "relative/scope"):
        assert census.scope_emptied(bad_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"

    # 5. ENOENT under present parent -> emptied; ENOENT under absent parent -> not_known
    events.unlink()
    scope_dir.rmdir()
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "emptied"
    parent_slice.rmdir()
    assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"

    # 6. EACCES on cgroup.events -> not_known
    scope_dir.mkdir(parents=True)
    events.write_text("populated 0\n", encoding="utf-8")
    events.chmod(0o000)
    try:
        assert census.scope_emptied("/engine-room.slice/agy-gen-1.scope", recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"
    finally:
        events.chmod(0o600)

    # 7. Real epoll on a regular tmp_path file fails closed to not_known (zero sleep fallback!).
    events.write_text("populated 1\n", encoding="utf-8")
    res_reg = asyncio.run(
        close_task._await_scope_emptied(
            "/engine-room.slice/agy-gen-1.scope",
            recorded_boot_id="boot-A",
            wait_s=0.5,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert res_reg == "not_known"

    # 8. Off-loop _await_scope_emptied + stop_generation with KillUnit + real pipe-backed epoll waking loop.add_reader!
    events.write_text("populated 1\n", encoding="utf-8")

    r_fd, w_fd = os.pipe()
    real_epoll = select.epoll
    kill_calls: list[list[str]] = []

    class _PipeEpoll:
        def register(self, _fd: int, _mask: int) -> None:
            pass

        def fileno(self) -> int:
            return r_fd

        def poll(self, _timeout: float = 0) -> list[tuple[int, int]]:
            try:
                os.read(r_fd, 64)
            except OSError:
                pass
            return [(r_fd, select.EPOLLPRI)]

        def close(self) -> None:
            pass

    def _fake_busctl_run(argv, **kwargs):
        kill_calls.append(list(argv))
        return _busctl_result(0)

    monkeypatch.setattr(select, "epoll", _PipeEpoll)
    monkeypatch.setattr(subprocess, "run", _fake_busctl_run)
    try:
        async def _run_scoped() -> dict:
            loop = asyncio.get_running_loop()

            def _simulate_kernel_empty() -> None:
                events.write_text("populated 0\n", encoding="utf-8")
                os.write(w_fd, b"x")

            loop.call_later(0.03, _simulate_kernel_empty)
            return await close_task.stop_generation(
                None,
                "agy-scoped-1",
                1,
                witness=None,
                run_scope="/engine-room.slice/agy-gen-1.scope",
                recorded_boot_id="boot-A",
                reason="close",
                stop_grace_s=0.1,
                kill_grace_s=2.0,
                boot_id_path=boot_file,
                cgroup_root=cg_root,
            )

        res_scoped = asyncio.run(_run_scoped())
        assert res_scoped["status"] == "orphans_ended"
        assert res_scoped["code"] is None
        assert res_scoped["scope"] == "/engine-room.slice/agy-gen-1.scope"
        assert res_scoped["detail"] == "orphans_ended (scope emptied)"
        assert kill_calls == [[
            "sudo", "-n", "/usr/bin/busctl", "--system", "call",
            "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
            "org.freedesktop.systemd1.Manager", "KillUnit", "ssi",
            "agy-gen-1.scope", "all", "9",
        ]]
        assert not (scope_dir / "cgroup.kill").exists()
    finally:
        os.close(r_fd)
        os.close(w_fd)
        monkeypatch.setattr(select, "epoll", real_epoll)

    # 9. KillUnit refusal is decided by census.scope_emptied -> known refusal, never not_known/process_not_known.
    events.write_text("populated 1\n", encoding="utf-8")
    monkeypatch.setattr(subprocess, "run", lambda argv, **kwargs: _busctl_result(1))
    res_kill_err = asyncio.run(
        close_task.stop_generation(
            None,
            "agy-scoped-2",
            1,
            witness=None,
            run_scope="/engine-room.slice/agy-gen-1.scope",
            recorded_boot_id="boot-A",
            reason="close",
            stop_grace_s=0.1,
            kill_grace_s=0.05,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert res_kill_err["status"] == "scope_stop_failed"
    assert res_kill_err["code"] == "scope_kill_refused"
    assert not (scope_dir / "cgroup.kill").exists()


def _expected_killunit_argv(unit: str) -> list[str]:
    return [
        "sudo", "-n", "/usr/bin/busctl", "--system", "call",
        "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
        "org.freedesktop.systemd1.Manager", "KillUnit", "ssi",
        unit, "all", "9",
    ]


def _install_fake_busctl(monkeypatch: pytest.MonkeyPatch, *, returncode: int = 0, failure: str | None = None, on_call=None):
    """Install a fake subprocess.run for the KillUnit door and return the recorded argv calls."""
    calls: list[list[str]] = []

    def _fake_run(argv, **kwargs):
        calls.append(list(argv))
        if on_call is not None:
            on_call()
        if failure == "oserror":
            raise OSError(errno.EACCES, "busctl launch refused")
        return _busctl_result(returncode)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    return calls


def test_scope_emptied_errno_rules(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """§2.2: ENODEV/ENOENT with present parent -> emptied; parent missing or is_dir OSError -> not_known; other errno -> not_known."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path)
    original_read_text = Path.read_text
    original_is_dir = Path.is_dir
    parent = scope_dir.parent
    missing_root = tmp_path / "missing-cgroup"

    def _events_raiser(err: OSError):
        def _raise(self: Path, *args, **kwargs):
            if self.name == "cgroup.events":
                raise err
            return original_read_text(self, *args, **kwargs)
        return _raise

    def _parent_check_error():
        def _raise(self: Path, *args, **kwargs):
            if self == parent:
                raise OSError(errno.EIO, "I/O error")
            return original_is_dir(self)
        return _raise

    for err_no in (errno.ENODEV, errno.ENOENT):
        exc = OSError(err_no, os.strerror(err_no))
        monkeypatch.setattr(Path, "read_text", _events_raiser(exc))
        assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "emptied"
        assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=missing_root) == "not_known"
        monkeypatch.setattr(Path, "is_dir", _parent_check_error())
        try:
            assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"
        finally:
            monkeypatch.setattr(Path, "is_dir", original_is_dir)

    # Real filesystem ENOENT keeps the same parent rule: present parent -> emptied; absent parent -> not_known.
    monkeypatch.setattr(Path, "read_text", original_read_text)
    events.unlink()
    scope_dir.rmdir()
    assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "emptied"
    parent.rmdir()
    assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"

    # Any other errno (EACCES, EPERM, EIO, EAGAIN, EBUSY) stays not_known even with the parent present.
    scope_dir.mkdir(parents=True)
    events.write_text("populated 1\n", encoding="utf-8")
    for err_no in (errno.EACCES, errno.EPERM, errno.EIO, errno.EAGAIN, errno.EBUSY):
        monkeypatch.setattr(Path, "read_text", _events_raiser(OSError(err_no, os.strerror(err_no))))
        assert census.scope_emptied(run_scope, recorded_boot_id="boot-A", boot_id_path=boot_file, cgroup_root=cg_root) == "not_known"


@pytest.mark.parametrize("stage", ["open", "pread", "epoll_new", "epoll_register"])
@pytest.mark.parametrize("err_no", [errno.ENOENT, errno.ENODEV])
def test_await_scope_emptied_errno_delegates_to_census(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, err_no: int
) -> None:
    """§2.2: _await_scope_emptied returns census.scope_emptied on ENOENT/ENODEV from open, pread, or epoll; never not_known first."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path)
    real_scope_emptied = census.scope_emptied
    census_calls: list[str] = []

    def _spy_scope_emptied(run_scope_arg, *, recorded_boot_id, boot_id_path, cgroup_root):
        census_calls.append(run_scope_arg)
        return real_scope_emptied(
            run_scope_arg,
            recorded_boot_id=recorded_boot_id,
            boot_id_path=boot_id_path,
            cgroup_root=cgroup_root,
        )

    monkeypatch.setattr(census, "scope_emptied", _spy_scope_emptied)
    err = OSError(err_no, os.strerror(err_no))

    def _empty_then_raise() -> None:
        events.write_text("populated 0\n", encoding="utf-8")

    if stage == "open":
        real_open = os.open

        def _fake_open(path, flags, *args, **kwargs):
            if Path(path) == events:
                _empty_then_raise()
                raise err
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", _fake_open)
    elif stage == "pread":
        def _fake_pread(fd, n, off):
            _empty_then_raise()
            raise err

        monkeypatch.setattr(os, "pread", _fake_pread)
    elif stage == "epoll_new":
        def _fake_epoll():
            _empty_then_raise()
            raise err

        monkeypatch.setattr(select, "epoll", _fake_epoll)
    else:
        class _FailingRegisterEpoll:
            def register(self, fd, mask):
                _empty_then_raise()
                raise err

            def close(self) -> None:
                pass

        monkeypatch.setattr(select, "epoll", lambda: _FailingRegisterEpoll())

    result = asyncio.run(
        close_task._await_scope_emptied(
            run_scope,
            recorded_boot_id="boot-A",
            wait_s=1.0,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert result == "emptied"
    assert len(census_calls) == 2  # initial populated read + delegated census.scope_emptied after the errno


@pytest.mark.parametrize("stage", ["open", "pread", "epoll_new", "epoll_register"])
@pytest.mark.parametrize("err_no", [errno.EACCES, errno.EPERM, errno.EIO])
def test_await_scope_emptied_other_errno_stays_not_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, err_no: int
) -> None:
    """§2.2: any other OSError on open/pread/epoll remains not_known without a second reader call."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path)
    real_scope_emptied = census.scope_emptied
    census_calls: list[str] = []

    def _spy_scope_emptied(*args, **kwargs):
        census_calls.append(args[0] if args else "")
        return real_scope_emptied(*args, **kwargs)

    monkeypatch.setattr(census, "scope_emptied", _spy_scope_emptied)
    err = OSError(err_no, os.strerror(err_no))

    if stage == "open":
        real_open = os.open

        def _fake_open(path, flags, *args, **kwargs):
            if Path(path) == events:
                raise err
            return real_open(path, flags, *args, **kwargs)

        monkeypatch.setattr(os, "open", _fake_open)
    elif stage == "pread":
        def _fake_pread(fd, n, off):
            raise err

        monkeypatch.setattr(os, "pread", _fake_pread)
    elif stage == "epoll_new":
        def _fake_epoll():
            raise err

        monkeypatch.setattr(select, "epoll", _fake_epoll)
    else:
        class _FailingRegisterEpoll:
            def register(self, fd, mask):
                raise err

            def close(self) -> None:
                pass

        monkeypatch.setattr(select, "epoll", lambda: _FailingRegisterEpoll())

    result = asyncio.run(
        close_task._await_scope_emptied(
            run_scope,
            recorded_boot_id="boot-A",
            wait_s=1.0,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert result == "not_known"
    assert len(census_calls) == 1


def test_stop_generation_killunit_runs_off_loop_in_worker_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§2.3: KillUnit argv exact and invoked via asyncio.to_thread while the listener loop stays responsive."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path, "oc-neon-kill-g1.scope")
    calls: list[dict] = []
    entered = threading.Event()
    release = threading.Event()
    main_ident = threading.get_ident()

    def _blocking_busctl(argv, **kwargs):
        calls.append({"argv": list(argv), "kwargs": dict(kwargs), "thread": threading.current_thread()})
        entered.set()
        assert release.wait(timeout=5.0), "listener loop never ticked while KillUnit blocked"
        events.write_text("populated 0\n", encoding="utf-8")
        return _busctl_result(0)

    monkeypatch.setattr(subprocess, "run", _blocking_busctl)

    async def _run() -> tuple[dict, int]:
        ticks = 0

        async def _ticker() -> None:
            nonlocal ticks
            for _ in range(200):
                if entered.is_set():
                    break
                await asyncio.sleep(0.005)
            if not entered.is_set():
                return
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks += 1
            release.set()

        ticker = asyncio.create_task(_ticker())
        res = await close_task.stop_generation(
            None,
            "agy-killunit-1",
            1,
            witness=None,
            run_scope=run_scope,
            recorded_boot_id="boot-A",
            reason="close",
            stop_grace_s=0.1,
            kill_grace_s=2.0,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
        await ticker
        return res, ticks

    res, ticks = asyncio.run(_run())
    assert ticks >= 5
    assert len(calls) == 1
    assert calls[0]["thread"] is not threading.main_thread()
    assert calls[0]["thread"].ident != main_ident
    assert calls[0]["argv"] == _expected_killunit_argv("oc-neon-kill-g1.scope")
    assert not any("--timeout" in part for part in calls[0]["argv"])
    assert "timeout" not in calls[0]["kwargs"]
    assert res["status"] == "orphans_ended"
    assert res["code"] is None
    assert res["scope"] == run_scope
    assert res["detail"] == "orphans_ended (scope emptied)"
    assert not (scope_dir / "cgroup.kill").exists()


@pytest.mark.parametrize("reason", ["close", "replace"])
@pytest.mark.parametrize("failure", ["nonzero", "oserror"])
def test_stop_generation_killunit_failure_populated_is_scope_stop_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str, failure: str
) -> None:
    """§2.3: any KillUnit failure with census populated -> scope_stop_failed/scope_kill_refused (never process_not_known)."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path, "oc-neon-fail-g1.scope")
    calls = _install_fake_busctl(
        monkeypatch,
        returncode=-1 if failure == "nonzero" else 0,
        failure=None if failure == "nonzero" else "oserror",
    )

    res = asyncio.run(
        close_task.stop_generation(
            None,
            "agy-fail-1",
            1,
            witness=None,
            run_scope=run_scope,
            recorded_boot_id="boot-A",
            reason=reason,  # type: ignore[arg-type]
            stop_grace_s=0.1,
            kill_grace_s=0.05,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert calls == [_expected_killunit_argv("oc-neon-fail-g1.scope")]
    assert res["status"] == "scope_stop_failed"
    assert res["code"] == "scope_kill_refused"
    assert res["reason"] == reason
    assert res["pids"] == []
    assert res["scope"] == run_scope
    assert not (scope_dir / "cgroup.kill").exists()


@pytest.mark.parametrize("failure", ["nonzero", "oserror"])
def test_stop_generation_killunit_failure_emptied_takes_success_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """§2.3: after a KillUnit failure, census emptied takes the existing success path (orphans_ended)."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path, "oc-neon-fail-empty-g1.scope")
    calls = _install_fake_busctl(
        monkeypatch,
        returncode=1,
        failure=None if failure == "nonzero" else "oserror",
        on_call=lambda: events.write_text("populated 0\n", encoding="utf-8"),
    )

    res = asyncio.run(
        close_task.stop_generation(
            None,
            "agy-fail-empty-1",
            1,
            witness=None,
            run_scope=run_scope,
            recorded_boot_id="boot-A",
            reason="close",
            stop_grace_s=0.1,
            kill_grace_s=0.05,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert calls == [_expected_killunit_argv("oc-neon-fail-empty-g1.scope")]
    assert res["status"] == "orphans_ended"
    assert res["code"] is None
    assert res["detail"] == "orphans_ended (scope emptied)"
    assert res["pids"] == []


def test_stop_generation_killunit_failure_not_known_census_is_scope_stop_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§2.3: after a KillUnit failure, census not_known is also the known refusal, not not_known."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path, "oc-neon-fail-nk-g1.scope")

    def _remove_scope_tree() -> None:
        events.unlink()
        scope_dir.rmdir()
        scope_dir.parent.rmdir()

    calls = _install_fake_busctl(monkeypatch, returncode=1, on_call=_remove_scope_tree)
    res = asyncio.run(
        close_task.stop_generation(
            None,
            "agy-fail-nk-1",
            1,
            witness=None,
            run_scope=run_scope,
            recorded_boot_id="boot-A",
            reason="close",
            stop_grace_s=0.1,
            kill_grace_s=0.05,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert calls == [_expected_killunit_argv("oc-neon-fail-nk-g1.scope")]
    assert res["status"] == "scope_stop_failed"
    assert res["code"] == "scope_kill_refused"
    assert res["scope"] == run_scope


def test_stop_generation_invalid_scope_segment_refuses_without_killunit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """§2.3: final run_scope segment must end .scope; invalid segment is the existing invalid-path not_known without busctl."""
    boot_file, cg_root, scope_dir, events, _ = _cgroup_world(tmp_path, "oc-neon-nosuffix-g1")
    calls: list[list[str]] = []

    def _fake_run(argv, **kwargs):
        calls.append(list(argv))
        return _busctl_result(0)

    monkeypatch.setattr(subprocess, "run", _fake_run)
    res = asyncio.run(
        close_task.stop_generation(
            None,
            "agy-invalid-seg-1",
            1,
            witness=None,
            run_scope="/engine-room.slice/oc-neon-nosuffix-g1",
            recorded_boot_id="boot-A",
            reason="close",
            stop_grace_s=0.1,
            kill_grace_s=0.05,
            boot_id_path=boot_file,
            cgroup_root=cg_root,
        )
    )
    assert calls == []
    assert res["status"] == "not_known"
    assert res["code"] == "process_not_known"
    assert "invalid" in res["detail"]
    assert res["scope"] == "/engine-room.slice/oc-neon-nosuffix-g1"
    assert not (scope_dir / "cgroup.kill").exists()


@pytest.mark.parametrize("stage", ["epoll_event", "pread_event"])
@pytest.mark.parametrize(("err_no", "expected"), [
    (errno.ENOENT, "populated"),
    (errno.ENODEV, "populated"),
    (errno.EACCES, "not_known"),
    (errno.EIO, "not_known"),
])
def test_scope_event_errors_follow_the_same_single_reader_rule(tmp_path, monkeypatch, stage, err_no, expected):
    """A callback error delegates removal errno once, even if the direct reader still says populated."""
    boot_file, cg_root, scope_dir, events, run_scope = _cgroup_world(tmp_path)
    read_fd, write_fd = os.pipe()
    pread = os.pread
    reads = 0
    census_calls = []
    scope_reader = census.scope_emptied

    def observed_reader(*args, **kwargs):
        census_calls.append(args[0])
        return scope_reader(*args, **kwargs)

    class EventEpoll:
        def register(self, fd, mask):
            pass

        def fileno(self):
            return read_fd

        def poll(self, timeout):
            os.read(read_fd, 1)
            if stage == "epoll_event":
                raise OSError(err_no, "Fixture event error")
            return []

        def close(self):
            pass

    def event_pread(fd, size, offset):
        nonlocal reads
        reads += 1
        if stage == "pread_event" and reads > 1:
            raise OSError(err_no, "Fixture read error")
        return pread(fd, size, offset)

    monkeypatch.setattr(select, "epoll", EventEpoll)
    monkeypatch.setattr(os, "pread", event_pread)
    monkeypatch.setattr(census, "scope_emptied", observed_reader)

    async def run():
        asyncio.get_running_loop().call_soon(os.write, write_fd, b"x")
        return await close_task._await_scope_emptied(
            run_scope, recorded_boot_id="boot-A", wait_s=1,
            boot_id_path=boot_file, cgroup_root=cg_root,
        )

    try:
        assert asyncio.run(run()) == expected
        assert len(census_calls) == (3 if err_no in (errno.ENOENT, errno.ENODEV) else 2)
    finally:
        os.close(read_fd)
        os.close(write_fd)


def test_by_binding_skips_setuid_and_vanished_environ_eacces_but_keeps_own_uid_nondumpable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PermissionError on environ re-checks kernel ownership: vanished/setuid skip; own-UID non-dumpable stays unknown."""
    import shutil

    uid = os.getuid()
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    boot_file = tmp_path / "boot_id"
    boot_file.write_text("boot-test\n", encoding="utf-8")

    # PID 401: setuid sudo post-exec (euid=0, suid=0) racing between initial lstat and environ read.
    # PID 404: setuid sudo temporarily dropping euid=uid while suid=0.
    # PID 402: transient process that vanishes immediately on/after environ EACCES.
    # PID 403: genuinely own-UID (ruid=euid=suid=fsuid=uid) non-dumpable post-floor process -> stays honest unknown.
    specs = {
        401: f"Name:\tsudo\nUid:\t{uid}\t0\t0\t0\n",
        404: f"Name:\tsudo\nUid:\t{uid}\t{uid}\t0\t{uid}\n",
        402: f"Name:\tsudo\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n",
        403: f"Name:\tagent\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\n",
    }
    for pid, status_text in specs.items():
        d = proc_root / str(pid)
        d.mkdir()
        (d / "stat").write_text(_make_stat_text(pid, "S", 1, 2000), encoding="utf-8")
        (d / "status").write_text(status_text, encoding="utf-8")
        (d / "environ").write_bytes(b"")

    real_read_bytes = Path.read_bytes
    denied = {proc_root / str(pid) / "environ" for pid in specs}

    def fake_read_bytes(path: Path) -> bytes:
        if path in denied:
            if path.parent.name == "402" and path.parent.exists():
                shutil.rmtree(path.parent)
            raise PermissionError(errno.EACCES, "Permission denied", str(path))
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)
    res = census.by_binding(
        "cc-eacces", 1, proc=proc_root, host_uid=uid,
        pid_start=1000, boot_id="boot-test", boot_id_path=boot_file,
    )
    assert res["processes"] == []
    assert [(row["pid"], row["step"]) for row in res["unknown_proc_entries"]] == [(403, "environ")]


def test_stop_generation_uses_post_signal_rescan_unknowns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A transient unreadable entry present only during pre-signal scan must not poison a clean post-signal rescan."""
    import shutil

    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    child = _spawn_sleeper(env={"CC_CONTEXT_EXECUTION_ID": "cc-rescan-clean", "CC_CONTEXT_GENERATION": "1"})
    try:
        witness = _mirror_live_child_proc(proc_root, child.pid)
        transient = proc_root / "98765"
        transient.mkdir()
        (transient / "stat").write_text(
            _make_stat_text(98765, "S", 1, witness["pid_start"] + 10), encoding="utf-8",
        )
        (transient / "status").write_text(
            f"Name:\ttransient\nUid:\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\t{os.getuid()}\n",
            encoding="utf-8",
        )
        transient_env = transient / "environ"
        transient_env.write_bytes(b"")

        real_read_bytes = Path.read_bytes

        def fake_read_bytes(path: Path) -> bytes:
            if path == transient_env:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return real_read_bytes(path)

        monkeypatch.setattr(Path, "read_bytes", fake_read_bytes)

        orig_by_binding = census.by_binding
        calls = 0

        def _syncing(*a, **kw):
            nonlocal calls
            calls += 1
            if calls > 1:
                _refresh_mirrored_stat(proc_root, child.pid)
                if transient.exists():
                    shutil.rmtree(transient)
            return orig_by_binding(*a, **kw)

        monkeypatch.setattr(census, "by_binding", _syncing)
        res = asyncio.run(
            close_task.stop_generation(
                None,
                "cc-rescan-clean",
                1,
                witness=witness,
                run_scope=None,
                reason="close",
                stop_grace_s=2.0,
                kill_grace_s=1.0,
                proc=proc_root,
            )
        )
        assert calls == 2
        assert res["status"] == "orphans_ended"
        assert res["code"] is None
        assert res["pids"] == [child.pid]
        assert res["unknown_proc_entries"] == []
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)
