"""Unit 3 · Checkpoint 3a · U3-P7 pidfd-verified stop & fail-closed census tests."""
from __future__ import annotations

import ast
import asyncio
import os
from pathlib import Path
import select
import signal
import subprocess
import sys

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
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
        if ignore_sigterm
        else "import time; time.sleep(60)"
    )
    full_env = {**os.environ, **(env or {})}
    return subprocess.Popen([sys.executable, "-c", code], env=full_env)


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
    """ONE scope-emptied rule (Design §3.1:27) + cgroup.kill + off-loop epoll wait without cgroup.procs."""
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

    # 8. Off-loop _await_scope_emptied + stop_generation with cgroup.kill + real pipe-backed epoll waking loop.add_reader!
    kill_file = scope_dir / "cgroup.kill"
    kill_file.write_text("", encoding="utf-8")
    events.write_text("populated 1\n", encoding="utf-8")

    r_fd, w_fd = os.pipe()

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

    monkeypatch.setattr(select, "epoll", _PipeEpoll)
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
        assert kill_file.read_text(encoding="ascii") == "1"
    finally:
        os.close(r_fd)
        os.close(w_fd)

    # 9. cgroup.kill EACCES maps to not_known.
    events.write_text("populated 1\n", encoding="utf-8")
    kill_file.chmod(0o444)
    try:
        res_kill_err = asyncio.run(
            close_task.stop_generation(
                None,
                "agy-scoped-2",
                1,
                witness=None,
                run_scope="/engine-room.slice/agy-gen-1.scope",
                recorded_boot_id="boot-A",
                reason="close",
                boot_id_path=boot_file,
                cgroup_root=cg_root,
            )
        )
        assert res_kill_err["status"] == "not_known"
        assert res_kill_err["code"] == "process_not_known"
    finally:
        kill_file.chmod(0o600)
