"""Unit 3 3h+3i tests: restart_record sole SQL owner, simple restart lifecycle, CLI allowlist, zero removed machinery."""
from __future__ import annotations

import asyncio
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import sys
import threading
from typing import Any

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture
import claude_host
import oc_backend
import oc_claude_restart
import oc_client
from claude_headless import host as host_mod, host_start, restart, restart_record
from claude_headless.client import Client
from claude_headless.store import KEPT_TABLES, Store
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store as EngineStore
from engine.supervision import schema as supervision_schema


def _fake_spawn_writing_ready(
    *,
    child_pid: int = 42424,
    write_payload: dict[str, Any] | None = None,
    close_without_writing: bool = False,
    records: list[dict[str, Any]] | None = None,
):
    """Build an injected spawn_fn that spawns no real process and drives the real OS ready pipe."""

    def _spawn(*, operation_id: str, ready_fd: int, root: Path, socket_path: Path) -> int:
        if records is not None:
            records.append(
                {
                    "operation_id": operation_id,
                    "ready_fd": ready_fd,
                    "root": str(root),
                    "socket_path": str(socket_path),
                }
            )
        dup_fd = os.dup(ready_fd)

        def _writer() -> None:
            try:
                if not close_without_writing:
                    payload = (
                        dict(write_payload)
                        if write_payload is not None
                        else {
                            "host_pid": child_pid,
                            "process_witness": {"pid": child_pid, "pid_start": 9001, "boot_id": "boot-new"},
                            "operation_id": operation_id,
                        }
                    )
                    os.write(dup_fd, (json.dumps(payload) + "\n").encode("utf-8"))
            finally:
                os.close(dup_fd)

        threading.Thread(target=_writer, daemon=True).start()
        return child_pid

    return _spawn


def test_restart_record_writes_and_reads_in_order(tmp_path: Path) -> None:
    root = tmp_path / "host"
    assert restart_record.read_operations(root) == []
    assert restart_record.read_operations(root, "op-missing") is None
    assert restart_record.read_receipt(root, "op-missing") is None

    db_path = restart_record.ensure_schema(root)
    assert db_path == root / "host.sqlite3"
    assert db_path.exists()

    old_w = {"pid": 1111, "pid_start": 2222, "boot_id": "boot-a"}
    new_w = {"pid": 3333, "pid_start": 4444, "boot_id": "boot-a"}

    with Store(root) as store:
        rec = restart_record.RestartRecord(store)
        row = rec.create(
            operation_id="op-1",
            kind="warm",
            target_commit="a" * 40,
            old_host_witness=old_w,
            now=100.0,
        )
        assert row["phase"] == "planned"
        assert row["kind"] == "warm"
        assert row["old_host_pid"] == 1111
        assert row["old_host_drained"] == 0

        row = rec.set_phase("op-1", "stopping_old", now=101.0)
        assert row["phase"] == "stopping_old"
        assert row["updated_at"] == 101.0

        assert rec.mark_drained("op-1", old_host_witness=old_w, streams=[("cc-1", 1), ("agy-2", 3)], now=102.0) is True
        row = rec.set_phase("op-1", "old_stopped", now=103.0)
        assert row["phase"] == "old_stopped"
        assert row["old_host_drained"] == 1

        sw = rec.record_successor_witness("op-1", new_w, now=104.0)
        assert sw == {"operation_id": "op-1", "second_successor": False, "old_host_drained": 1}

        row = rec.set_phase("op-1", "completed", now=105.0)
        assert row["phase"] == "completed"
        assert row["new_host_pid"] == 3333
        assert rec.drained_streams("op-1") == [("agy-2", 3), ("cc-1", 1)]

        rec.create(operation_id="op-2", kind="start", target_commit="b" * 40, now=200.0)
        rec.record_error("op-2", "ready_pipe_eof", now=201.0)
        listed = rec.list(limit=1)
        assert [r["operation_id"] for r in listed] == ["op-2"]
        assert listed[0]["phase"] == "failed_uncertain"
        assert listed[0]["error"] == "ready_pipe_eof"

        all_rows = rec.list()
        assert [r["operation_id"] for r in all_rows] == ["op-2", "op-1"]

    ro_rows = restart_record.read_operations(root)
    assert isinstance(ro_rows, list)
    assert [r["operation_id"] for r in ro_rows] == ["op-2", "op-1"]
    receipt = restart_record.read_receipt(root, "op-1", public=True)
    assert receipt is not None
    assert receipt["operation_id"] == "op-1"
    assert receipt["phase"] == "completed"
    assert receipt["old_host_drained"] is True
    assert receipt["drained_streams"] == [
        {"session_id": "agy-2", "generation": 3},
        {"session_id": "cc-1", "generation": 1},
    ]
    assert "--status" in receipt["commands"]["status"]
    assert "recover" not in receipt["commands"]
    text = restart_record.warm_outcome_text(receipt)
    assert "Warm restart completed" in text
    assert "op-1" in text
    assert restart_record.public_value({"stdout": "secret", "msg": "at /home/dan/x"}) == {
        "msg": "at [private path]"
    }


def test_crashed_restart_is_rerun_as_new_operation(tmp_path: Path) -> None:
    """An earlier row left at any non-terminal phase never blocks or alters starting a new operation."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)
    with Store(root) as store:
        for idx, phase in enumerate(("planned", "stopping_old", "old_stopped", "compacting", "starting_new"), start=1):
            op_id = f"crashed-{idx}"
            restart_record.create_operation(
                store,
                operation_id=op_id,
                kind="warm",
                target_commit="1" * 40,
                now=10.0 + idx,
            )
            if phase != "planned":
                restart_record.set_phase(store, op_id, phase, now=20.0 + idx)

    report = restart.start_host(
        root=root,
        socket_path=tmp_path / "host.sock",
        operation_id="rerun-fresh",
        target_commit="2" * 40,
        spawn_fn=_fake_spawn_writing_ready(child_pid=70001),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 7001, "boot_id": "boot-rerun"},
    )
    assert report["operation_id"] == "rerun-fresh"
    assert report["phase"] == "completed"
    earlier = restart_record.read_operations(root, "crashed-5")
    assert earlier is not None and earlier["phase"] == "starting_new"


def test_cold_start_initializes_restart_operations_inside_restart_lock(tmp_path: Path) -> None:
    """Cold start on a fresh state root creates host.sqlite3 restart tables only while holding restart.lock."""
    root = tmp_path / "fresh-host"
    assert not (root / "host.sqlite3").exists()

    def _verify_lock_held(phase: str) -> None:
        if phase == "planned":
            lock_fd = os.open(root / "restart.lock", os.O_RDWR)
            try:
                with pytest.raises(BlockingIOError):
                    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(lock_fd)

    report = restart.start_host(
        root=root,
        socket_path=tmp_path / "fresh.sock",
        operation_id="op-cold",
        target_commit="c" * 40,
        spawn_fn=_fake_spawn_writing_ready(child_pid=51001),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 5101, "boot_id": "boot-cold"},
        phase_hook=_verify_lock_held,
    )
    assert report["phase"] == "completed"
    assert (root / "host.sqlite3").exists()
    with sqlite3.connect(root / "host.sqlite3") as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert set(KEPT_TABLES).issubset(tables)
    row = restart_record.read_operations(root, "op-cold")
    assert row is not None and row["kind"] == "start" and row["phase"] == "completed"


def test_concurrent_restart_start_and_compact_excluded_by_restart_lock(tmp_path: Path) -> None:
    """Holding restart.lock excludes start, warm restart, compact, and host_start.start_admission."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)

    with restart_record.restart_lock(root):
        for fn in (
            lambda: restart.start_host(root=root, socket_path=tmp_path / "h.sock", target_commit="a" * 40),
            lambda: restart.warm_restart(root=root, socket_path=tmp_path / "h.sock", target_commit="a" * 40),
            lambda: restart.compact_store(
                root=root,
                socket_path=tmp_path / "h.sock",
                host_already_stopped=True,
                target_commit="a" * 40,
            ),
        ):
            with pytest.raises(restart.RestartRefused) as exc_info:
                fn()
            assert exc_info.value.code == "restart_in_progress"

        with pytest.raises(restart_record.RestartLockHeld):
            with host_start.start_admission(root):
                pass


def test_phase_transitions_in_order(tmp_path: Path) -> None:
    """Warm, compact, and compact+warm write their exact phase sequences in order (no recovery half)."""
    root = tmp_path / "host"
    old_w = {"pid": 12001, "pid_start": 1201, "boot_id": "boot-p"}
    fake_r, fake_w = os.pipe()
    os.close(fake_w)
    os.close(fake_r)

    def _open_fake_pidfd(pid: int, pid_start: int, boot_id: str) -> tuple[str, int | None]:
        r_fd, w_fd = os.pipe()
        os.close(w_fd)
        return ("alive", r_fd)

    # 1. Warm restart: planned -> stopping_old -> old_stopped -> starting_new -> completed
    warm_phases: list[str] = []
    warm_res = restart.warm_restart(
        root=root,
        socket_path=tmp_path / "w.sock",
        operation_id="op-warm-phases",
        target_commit="1" * 40,
        health_fn=lambda: {"host_pid": 12001, "process_witness": old_w, "operation_id": "old-test-start"},
        open_pidfd_fn=_open_fake_pidfd,
        signal_pidfd_fn=lambda fd, sig: None,
        wait_pidfd_fn=lambda fd: None,
        read_process_fn=lambda pid, start, boot: "gone",
        spawn_fn=_fake_spawn_writing_ready(child_pid=12002),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 1202, "boot_id": "boot-p"},
        notice_fn=lambda msg: None,
        phase_hook=warm_phases.append,
    )
    assert warm_phases == ["planned", "stopping_old", "old_stopped", "starting_new", "completed"]
    assert warm_res["phase"] == "completed"

    # 2. Compact offline only (already stopped): planned -> old_stopped -> compacting -> completed
    compact_phases: list[str] = []
    compact_res = restart.compact_store(
        root=root,
        socket_path=tmp_path / "w.sock",
        operation_id="op-compact-only",
        warm=False,
        host_already_stopped=True,
        target_commit="2" * 40,
        health_fn=lambda: (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, "no socket")),
        phase_hook=compact_phases.append,
    )
    assert compact_phases == ["planned", "old_stopped", "compacting", "completed"]
    assert compact_res["phase"] == "completed"
    assert compact_res["compaction"] == {"integrity_ok": True}

    # 3. Compact + warm: planned -> stopping_old -> old_stopped -> compacting -> starting_new -> completed
    cw_phases: list[str] = []
    cw_res = restart.compact_store(
        root=root,
        socket_path=tmp_path / "w.sock",
        operation_id="op-compact-warm",
        warm=True,
        target_commit="3" * 40,
        health_fn=lambda: {"host_pid": 12001, "process_witness": old_w, "operation_id": "old-test-start"},
        open_pidfd_fn=_open_fake_pidfd,
        signal_pidfd_fn=lambda fd, sig: None,
        wait_pidfd_fn=lambda fd: None,
        read_process_fn=lambda pid, start, boot: "gone",
        spawn_fn=_fake_spawn_writing_ready(child_pid=12003),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 1203, "boot_id": "boot-p"},
        notice_fn=lambda msg: None,
        phase_hook=cw_phases.append,
    )
    assert cw_phases == ["planned", "stopping_old", "old_stopped", "compacting", "starting_new", "completed"]
    assert cw_res["phase"] == "completed"
    assert cw_res["warm_after_compact"] is True


def test_ready_epipe_keeps_serving(tmp_path: Path) -> None:
    """When the driver closes its ready-pipe read end before Host.serve binds, EPIPE is logged and Host keeps serving."""
    eng = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(eng)
    sock = tmp_path / "epipe.sock"
    r_fd, w_fd = os.pipe()
    os.close(r_fd)  # Guarantee EPIPE when Host._write_ready_pipe writes to w_fd.

    h = host_mod.Host(
        root=tmp_path / "host",
        socket_path=sock,
        engine_store=eng,
        operation_id="op-epipe",
        ready_fd=w_fd,
    )

    async def scenario() -> None:
        serve_task = asyncio.create_task(h.serve())
        # Yield briefly for asyncio.start_unix_server + _write_ready_pipe to run on the local loop.
        while h.server is None or h.ready_fd is not None:
            await asyncio.sleep(0.01)
            if serve_task.done():
                serve_task.result()
        assert not serve_task.done()
        health = await asyncio.to_thread(Client(sock).call, "health")
        assert health["host_pid"] == os.getpid()
        assert health["operation_id"] == "op-epipe"
        serve_task.cancel()
        await asyncio.gather(serve_task, return_exceptions=True)

    try:
        asyncio.run(scenario())
    finally:
        h.close_stores()
        eng.close()


def test_plain_start_is_kind_start_with_witness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """claude_host.py start executes kind='start', commits new_host witness before ready read, and prints envelope."""
    root = tmp_path / "host"
    sock = tmp_path / "host.sock"
    committed_before_ready: list[dict[str, Any] | None] = []

    def _spawn_checking_commit(*, operation_id: str, ready_fd: int, root: Path, socket_path: Path) -> int:
        dup_fd = os.dup(ready_fd)

        def _writer() -> None:
            # Wait briefly only in test thread until the driver commits record_successor_witness,
            # verifying the row carries new_host_* before ready completes.
            while True:
                row = restart_record.read_operations(root, operation_id)
                if isinstance(row, dict) and row.get("new_host_pid") == 61001:
                    committed_before_ready.append(row)
                    break
            try:
                payload = {
                    "host_pid": 61001,
                    "process_witness": {"pid": 61001, "pid_start": 6101, "boot_id": "boot-start"},
                    "operation_id": operation_id,
                }
                os.write(dup_fd, (json.dumps(payload) + "\n").encode("utf-8"))
            finally:
                os.close(dup_fd)

        threading.Thread(target=_writer, daemon=True).start()
        return 61001

    start_host = restart.start_host
    monkeypatch.setattr(restart, "start_host", lambda **kwargs: start_host(spawn_fn=_spawn_checking_commit, **kwargs))
    monkeypatch.setattr(
        restart,
        "_capture_witness",
        lambda pid: {"pid": pid, "pid_start": 6101, "boot_id": "boot-start"},
    )
    monkeypatch.setattr(restart, "_resolve_target_commit", lambda target_commit=None, **kw: "d" * 40)

    rc = claude_host.main(["--state-root", str(root), "--socket-path", str(sock), "--operation-id", "op-plain", "start"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["operation_id"] == "op-plain"
    assert out["kind"] == "start"
    assert out["phase"] == "completed"
    assert out["new_host"] == {"pid": 61001, "pid_start": 6101, "boot_id": "boot-start"}
    assert len(committed_before_ready) == 1
    assert not (root / "host-start-receipt.json").exists()


def test_pidfd_stop_and_ready_pipe_no_sleep_poll_or_receipt(tmp_path: Path) -> None:
    """Warm restart stops old host strictly via verified pidfd + SIGTERM + pidfd exit + I-9 gone and reads one ready line."""
    root = tmp_path / "host"
    old_w = {"pid": 31001, "pid_start": 3101, "boot_id": "boot-w"}
    events: list[str] = []
    notices: list[str] = []

    def _health() -> dict[str, Any]:
        events.append("health")
        return {"host_pid": 31001, "process_witness": old_w, "operation_id": "old-test-start"}

    def _open_pidfd(pid: int, pid_start: int, boot_id: str) -> tuple[str, int | None]:
        events.append(f"open_pidfd:{pid}:{pid_start}:{boot_id}")
        r_fd, w_fd = os.pipe()
        os.close(w_fd)
        return ("alive", r_fd)

    def _sig(fd: int, sig: int) -> None:
        events.append(f"sig:{sig}")

    def _wait(fd: int) -> None:
        events.append("wait_pidfd")

    def _read_proc(pid: int, pid_start: int, boot_id: str) -> str:
        events.append(f"i9:{pid}")
        return "gone"

    report = restart.warm_restart(
        root=root,
        socket_path=tmp_path / "w.sock",
        operation_id="op-warm-clean",
        target_commit="e" * 40,
        health_fn=_health,
        open_pidfd_fn=_open_pidfd,
        signal_pidfd_fn=_sig,
        wait_pidfd_fn=_wait,
        read_process_fn=_read_proc,
        spawn_fn=_fake_spawn_writing_ready(child_pid=31002),
        capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 3102, "boot_id": "boot-w"},
        notice_fn=notices.append,
    )
    assert report["phase"] == "completed"
    assert events == [
        "health",
        "open_pidfd:31001:3101:boot-w",
        f"sig:{int(signal.SIGTERM)}",
        "wait_pidfd",
        "i9:31001",
    ]
    assert len(notices) == 1 and "health" in notices[0]
    assert not (root / "host-start-receipt.json").exists()

    # EOF on ready pipe commits failed_uncertain with error.
    with pytest.raises(restart.RestartError) as exc_info:
        restart.start_host(
            root=root,
            socket_path=tmp_path / "w.sock",
            operation_id="op-eof",
            target_commit="e" * 40,
            spawn_fn=_fake_spawn_writing_ready(child_pid=31003, close_without_writing=True),
            capture_witness_fn=lambda pid: {"pid": pid, "pid_start": 3103, "boot_id": "boot-w"},
        )
    assert exc_info.value.code == "ready_pipe_eof"
    failed_row = restart_record.read_operations(root, "op-eof")
    assert failed_row is not None and failed_row["phase"] == "failed_uncertain"
    assert "ready_pipe_eof" in str(failed_row["error"])


def test_compact_store_host_stopped_only_no_sessions_scan(tmp_path: Path) -> None:
    """Offline compaction refuses when host.lock is held, refuses ENOENT without --host-already-stopped, and compacts host.sqlite3 alone."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)

    # Without --host-already-stopped, ENOENT refuses no_running_host touching nothing.
    with pytest.raises(restart.RestartRefused) as exc_no_host:
        restart.compact_store(
            root=root,
            socket_path=tmp_path / "missing.sock",
            operation_id="op-no-host",
            host_already_stopped=False,
            target_commit="f" * 40,
            health_fn=lambda: (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, "missing")),
        )
    assert exc_no_host.value.code == "no_running_host"
    assert restart_record.read_operations(root, "op-no-host") is None

    # Transport error refuses health_unreachable touching nothing.
    with pytest.raises(restart.RestartRefused) as exc_unreach:
        restart.warm_restart(
            root=root,
            socket_path=tmp_path / "bad.sock",
            operation_id="op-unreach",
            target_commit="f" * 40,
            health_fn=lambda: (_ for _ in ()).throw(ConnectionResetError("reset")),
        )
    assert exc_unreach.value.code == "health_unreachable"
    assert restart_record.read_operations(root, "op-unreach") is None

    # Held host.lock refuses host_lock_held even with --host-already-stopped.
    hlock = os.open(root / "host.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(hlock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        with pytest.raises(restart.RestartRefused) as exc_locked:
            restart.compact_store(
                root=root,
                socket_path=tmp_path / "missing.sock",
                operation_id="op-host-locked",
                host_already_stopped=True,
                target_commit="f" * 40,
                health_fn=lambda: (_ for _ in ()).throw(ConnectionRefusedError(errno.ECONNREFUSED, "refused")),
            )
        assert exc_locked.value.code == "host_lock_held"
    finally:
        os.close(hlock)

    # Once host.lock is free, compaction succeeds without touching engine.sqlite3 or any sessions table.
    res = restart.compact_store(
        root=root,
        socket_path=tmp_path / "missing.sock",
        operation_id="op-compact-ok",
        host_already_stopped=True,
        target_commit="f" * 40,
        health_fn=lambda: (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, "missing")),
    )
    assert res["phase"] == "completed"
    assert res["compaction"] == {"integrity_ok": True}
    assert not (root / "engine.sqlite3").exists()


def test_oc_claude_restart_no_detached_worker_or_launch_manager(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """oc_claude_restart.py runs synchronously, supports --operations/--status, and rejects deleted flags."""
    root = tmp_path / "host"
    restart_record.ensure_schema(root)
    with Store(root) as store:
        restart_record.create_operation(store, operation_id="op-sync", kind="warm", target_commit="a" * 40, now=50.0)
        restart_record.set_phase(store, "op-sync", "completed", now=51.0)

    assert oc_claude_restart.main(["--state-root", str(root), "--operations", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["total"] == 1
    assert listed["operations"][0]["operation_id"] == "op-sync"

    assert oc_claude_restart.main(["--state-root", str(root), "--status", "op-sync"]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert status_out["operation_id"] == "op-sync"
    assert status_out["phase"] == "completed"

    for removed_flag in ("--launch-manager", "--_worker", "--close-idle", "--recover", "--abort", "--stop-successor"):
        with pytest.raises(SystemExit) as exc_info:
            oc_claude_restart.main([removed_flag])
        assert exc_info.value.code == 2


def test_claude_host_call_allowlist_and_direct_route_refused() -> None:
    """claude_host.py call forwards allowlisted operator verbs and refuses direct session routes with direct_route_refused."""
    seen: list[tuple[str, dict[str, Any]]] = []

    class _FakeClient:
        def __init__(self, _sock: Any) -> None:
            pass

        def call(self, method: str, **params: Any) -> dict[str, Any]:
            seen.append((method, params))
            return {"ok": True, "method": method}

    assert claude_host.cmd_call("health", {}, client_factory=_FakeClient)["method"] == "health"
    assert claude_host.cmd_call("drain", {"sessions": []}, client_factory=_FakeClient)["method"] == "drain"
    assert claude_host.cmd_call("antigravity", {"operation": "quota_read"}, client_factory=_FakeClient)["method"] == "antigravity"
    assert [m for m, _ in seen] == ["health", "drain", "antigravity"]

    assert claude_host.cmd_call("interrupt_all", {}, client_factory=_FakeClient)["method"] == "interrupt_all"

    for forbidden in ("launch", "resume", "send", "close_session", "sync_switch", "quota"):
        with pytest.raises(ValueError) as exc_info:
            claude_host.cmd_call(forbidden, {}, client_factory=_FakeClient)
        assert getattr(exc_info.value, "code", None) == "direct_route_refused"

    for forbidden_neon in ("launch", "fork", "resume", "load", "send", "close"):
        with pytest.raises(ValueError) as exc_info:
            claude_host.cmd_call("antigravity", {"operation": forbidden_neon}, client_factory=_FakeClient)
        assert getattr(exc_info.value, "code", None) == "direct_route_refused"


def test_no_restart_control_flock_probe_or_sqlite_master() -> None:
    """restart_state.py is deleted and no C1/C2 production file contains forbidden removed machinery tokens."""
    scripts_dir = Path(__file__).resolve().parent
    assert not (scripts_dir / "claude_headless" / "restart_state.py").exists()

    forbidden = re.compile(
        r"RestartControl|poll_until|host-start-receipt|restart_state|lock_free|sqlite_master"
        r"|time\.sleep\(|timeout=|--recover|--abort|--stop-successor|not_started_by_a_driver"
        r"|go_fd|unfinished_restart_operation|DEFAULT_POLL_SECONDS|START_TIMEOUT_SECONDS"
        r"|list_all|import .*witness|--launch-manager|_worker|oc_restart|selector_snapshot"
        r"|selection_truth|record_kind"
    )
    checked_files = (
        scripts_dir / "claude_headless" / "restart_record.py",
        scripts_dir / "claude_headless" / "restart.py",
        scripts_dir / "claude_headless" / "host_start.py",
        scripts_dir / "claude_host.py",
        scripts_dir / "oc_claude_restart.py",
        scripts_dir / "claude_restart.sh",
    )
    for path in checked_files:
        text = path.read_text(encoding="utf-8")
        match = forbidden.search(text)
        assert match is None, f"forbidden token {match.group(0)!r} found in {path.name}"


def _stop_generation_reply(
    *,
    status: str = "already_absent",
    code: str | None = None,
    pids: list[int] | None = None,
    detail: str | None = None,
    scope: str = "identity_carrying_only",
) -> dict[str, Any]:
    """Build a real 7-key `close_task.stop_generation` reply dict for private-store tests."""
    return {
        "status": status,
        "code": code,
        "reason": "close",
        "pids": list(pids or []),
        "scope": scope,
        "detail": detail if detail is not None else f"{status} (test fixture)",
        "unknown_proc_entries": [],
    }


class _RecordingCloseHost:
    """In-memory host RPC transport double for tmp_path tests against real oc_seat.cmd_close."""

    def __init__(self, reply_fn: Any = None) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._reply_fn = reply_fn

    def call(self, method: str, **params: Any) -> dict[str, Any]:
        self.calls.append((method, params))
        if self._reply_fn is not None:
            return self._reply_fn(method, params)
        return _stop_generation_reply(status="already_absent")


def _seed_c4_session(
    store: EngineStore,
    *,
    sid: str,
    engine: str,
    role: str = "worker",
    seat: str | None = None,
    holds_seat: int = 0,
    covered_seq: int = 0,
    binding_sha: str | None = None,
    live_state: str = "running",
    stop_act_generation: int | None = None,
) -> None:
    # [ap:40QKKD] rev 5 §2.1/§2.2: seed live_state and stop_act_generation instead of retired close_requested_at/by.
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, role, seat, holds_seat,
                generation, binding_sha256, covered_seq, close_on_done, started_at,
                live_state, stop_act_generation
            ) VALUES (?, ?, NULL, 'freestanding', ?, ?, ?, 1, ?, ?, 0, 1000.0, ?, ?)
            """,
            (
                sid,
                engine,
                role,
                seat,
                holds_seat,
                binding_sha,
                covered_seq,
                live_state,
                stop_act_generation,
            ),
        )


def _seed_c4_message(
    store: EngineStore,
    *,
    key: str,
    kind: str = "steer",
    sender: str | None,
    to: str,
    state: str,
    passed_to: str,
    passed_seq: int | None = None,
) -> None:
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO messages (
                key, kind, sender, "to", body, wake, delivery, created_at,
                state, passed_to, claims, passed_seq
            ) VALUES (?, ?, ?, ?, 'body', 'now', 'steer', 1001.0, ?, ?, 1, ?)
            """,
            (key, kind, sender, to, state, passed_to, passed_seq),
        )


def test_oc_claude_restart_close_covered_closes_only_covered_claude_host_sessions_via_real_cmd_close(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Standalone --close-covered closes open claude/antigravity sessions with owes_work=False via real oc_seat.cmd_close."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    room = Room.over(eng)
    binding_secret = "c4-caller-secret"
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()

    try:
        # Active caller session (claude, owes_work=True via uncovered passed message) -> kept.
        _seed_c4_session(
            eng,
            sid="cc-caller",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            covered_seq=0,
            binding_sha=binding_sha,
        )
        _seed_c4_message(
            eng,
            key="msg:caller-active",
            sender="human",
            to="cc-caller",
            state="passed",
            passed_to="cc-caller",
            passed_seq=1,
        )

        # Covered claude worker (passed_seq=1 covered, plus uncovered job:oc-base-warm excluded by owes_work) -> closed.
        _seed_c4_session(eng, sid="cc-covered-worker", engine="claude", covered_seq=1, binding_sha=binding_sha)
        _seed_c4_message(
            eng,
            key="msg:covered-1",
            sender="cc-caller",
            to="cc-covered-worker",
            state="passed",
            passed_to="cc-covered-worker",
            passed_seq=1,
        )
        _seed_c4_message(
            eng,
            key="msg:warm-2",
            sender="job:oc-base-warm",
            to="cc-covered-worker",
            state="passed",
            passed_to="cc-covered-worker",
            passed_seq=2,
        )

        # Covered antigravity worker (no messages -> owes_work=False) -> closed.
        _seed_c4_session(eng, sid="agy-covered-worker", engine="antigravity", covered_seq=0, binding_sha=binding_sha)

        # Mismatched prefix: looks like OpenCode ('ses_') but recorded engine='claude' and covered -> closed.
        _seed_c4_session(eng, sid="ses_mismatched_claude_id", engine="claude", covered_seq=2, binding_sha=binding_sha)
        _seed_c4_message(
            eng,
            key="msg:mismatch-covered",
            sender="cc-caller",
            to="ses_mismatched_claude_id",
            state="passed",
            passed_to="ses_mismatched_claude_id",
            passed_seq=2,
        )

        # Claude worker with in-flight passing message -> owes_work=True -> kept.
        _seed_c4_session(eng, sid="cc-owes-passing", engine="claude", covered_seq=0, binding_sha=binding_sha)
        _seed_c4_message(
            eng,
            key="msg:passing-1",
            sender="cc-caller",
            to="cc-owes-passing",
            state="passing",
            passed_to="cc-owes-passing",
            passed_seq=None,
        )

        # Claude worker with uncovered NULL-sender carry -> owes_work=True -> kept.
        _seed_c4_session(eng, sid="cc-owes-carry", engine="claude", covered_seq=0, binding_sha=binding_sha)
        _seed_c4_message(
            eng,
            key="msg:carry-1",
            kind="carry",
            sender=None,
            to="cc-owes-carry",
            state="passed",
            passed_to="cc-owes-carry",
            passed_seq=1,
        )

        # Covered OpenCode sessions (ordinary and mismatched 'cc-' prefix) -> untouched by Claude-host restart act.
        _seed_c4_session(eng, sid="ses_opencode_covered", engine="opencode", covered_seq=0)
        _seed_c4_session(eng, sid="cc-mismatched-opencode-id", engine="opencode", covered_seq=0)

        # Already-stopped claude session -> not in Room.running_sessions(), untouched ([ap:40QKKD] rev 5 §2.1/§2.2).
        _seed_c4_session(
            eng,
            sid="cc-already-closed",
            engine="claude",
            covered_seq=0,
            binding_sha=binding_sha,
            live_state="stopped",
            stop_act_generation=1,
        )

        monkeypatch.setattr(
            restart,
            "main",
            lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("--close-covered must not call restart.main")),
        )
        monkeypatch.setattr(
            oc_client,
            "oc_interrupt",
            lambda sid: (_ for _ in ()).throw(AssertionError(f"--close-covered must not interrupt OpenCode {sid}")),
        )

        host = _RecordingCloseHost()
        caller_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-caller",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": binding_secret,
        }

        rc = oc_claude_restart.main(
            ["--close-covered", "--json"],
            store=eng,
            room=room,
            host=host,
            env=caller_env,
        )
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload == {
            "closed": ["agy-covered-worker", "cc-covered-worker", "ses_mismatched_claude_id"],
            "kept": ["cc-caller", "cc-owes-carry", "cc-owes-passing"],
            "failed": [],
        }
        assert host.calls == [
            ("antigravity", {"operation": "close", "session_id": "agy-covered-worker", "generation": 1,
                             "stop_id": room.stop_receipts("agy-covered-worker")["items"][0]["stop_id"]}),
            ("close_session", {"session_id": "cc-covered-worker", "generation": 1,
                               "stop_id": room.stop_receipts("cc-covered-worker")["items"][0]["stop_id"]}),
            ("close_session", {"session_id": "ses_mismatched_claude_id", "generation": 1,
                               "stop_id": room.stop_receipts("ses_mismatched_claude_id")["items"][0]["stop_id"]}),
        ]

        # Real store mutations committed by the one stop door oc_seat.stop_session -> sessions.mark_stopped(cause='act')
        # ([ap:40QKKD] rev 5 §2.1/§2.2/§4.1).
        for closed_sid in ("agy-covered-worker", "cc-covered-worker", "ses_mismatched_claude_id"):
            row = room.session(closed_sid, live=False)["data"]
            assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 1, True)
        for still_open_sid in (
            "cc-caller",
            "cc-owes-carry",
            "cc-owes-passing",
            "ses_opencode_covered",
            "cc-mismatched-opencode-id",
        ):
            row = room.session(still_open_sid, live=False)["data"]
            assert (row["live_state"], row["ended_by_act"]) == ("running", False)
        already = room.session("cc-already-closed", live=False)["data"]
        assert (already["live_state"], already["stop_act_generation"], already["ended_by_act"]) == ("stopped", 1, True)

        # Second pass in plain text closes nothing and makes zero additional host calls.
        host.calls.clear()
        rc2 = oc_claude_restart.main(
            ["--close-covered"],
            store=eng,
            room=room,
            host=host,
            env=caller_env,
        )
        assert rc2 == 0
        assert host.calls == []
        assert "close-covered: closed 0, kept 3" in capsys.readouterr().out
    finally:
        eng.close()


@pytest.mark.parametrize("failure", ["seat refusal", "raised stop error"])
def test_close_covered_reports_failed_close_and_main_exits_nonzero(monkeypatch, capsys, failure):
    # [ap:40QKKD] rev 5 §4.1: close_covered delegates to oc_seat.stop_session, which raises on refusals and engine errors.
    with _test_u3_host_fixture.open_union_engine_store() as eng:
        _seed_c4_session(eng, sid="cc-close-fails", engine="claude")
        room = Room.over(eng)

        def stop(*args, **kwargs):
            if failure == "raised stop error":
                raise RuntimeError("Private engine stop failed.")
            raise oc_backend.SeatError("no_authority: refused", oc_backend.EXIT_ERROR, code="no_authority")

        monkeypatch.setattr(oc_claude_restart.oc_seat, "stop_session", stop)
        assert oc_claude_restart.close_covered(store=eng, room=room, env={}) == {
            "closed": [], "kept": [], "failed": ["cc-close-fails"],
        }
        assert oc_claude_restart.main(
            ["--close-covered", "--json"], store=eng, room=room, env={},
        ) != 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["closed"] == [] and payload["failed"] == ["cc-close-fails"]


def test_oc_claude_restart_close_covered_standalone_flags_and_missing_identity_refusal(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """--close-covered rejects restart/read-only combinations and surfaces real stop_session no_identity refusals loudly."""
    eng = EngineStore.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(eng)
    # [ap:40QKKD] rev 5 §2.2/§5.5: Room.session reads purges and stop_session writes park_write_modules (state + supervision).
    purge_schema.ensure(eng)
    supervision_schema.ensure(eng)
    room = Room.over(eng)
    try:
        _seed_c4_session(eng, sid="cc-covered-only", engine="claude", covered_seq=0)
        host = _RecordingCloseHost()

        for bad_argv in (
            ["--close-covered", "--warm"],
            ["--close-covered", "--compact-store"],
            ["--close-covered", "--host-already-stopped"],
            ["--close-covered", "--status", "op-1"],
            ["--close-covered", "--operations"],
            ["--close-covered", "--all"],
            ["--close-covered", "--close-idle"],
            ["--close-covered=yes"],
        ):
            with pytest.raises(SystemExit) as exc_info:
                oc_claude_restart.main(bad_argv, store=eng, room=room, host=host, env={})
            assert exc_info.value.code == 2
        assert host.calls == []
        # [ap:40QKKD] rev 5 §2.1/§2.2: untouched row stays live_state='running', ended_by_act=False.
        row_before = room.session("cc-covered-only", live=False)["data"]
        assert (row_before["live_state"], row_before["ended_by_act"]) == ("running", False)

        # Without caller identity, real oc_seat.stop_session refuses no_identity loudly and touches neither row nor host.
        rc = oc_claude_restart.main(["--close-covered"], store=eng, room=room, host=host, env={})
        assert rc == oc_backend.EXIT_ERROR
        assert "no_identity" in capsys.readouterr().err
        assert host.calls == []
        row_after = room.session("cc-covered-only", live=False)["data"]
        assert (row_after["live_state"], row_after["ended_by_act"]) == ("running", False)
    finally:
        eng.close()


@pytest.mark.parametrize(
    "status,code,pids,detail,expect_unsettled",
    [
        ("already_absent", None, [], "already_absent (scope emptied)", False),
        ("orphans_ended", None, [77], "orphans_ended (scope emptied)", False),
        ("not_known", "process_not_known", [], "not known (frontend witness invalid)", True),
        ("close_stuck", "close_stuck", [42], "close_stuck (1 pid(s) remaining)", True),
    ],
)
def test_close_covered_propagates_real_native_stop_generation_outcomes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    status: str,
    code: str | None,
    pids: list[int],
    detail: str,
    expect_unsettled: bool,
) -> None:
    """WO-1 forcing proof: real oc_seat.stop_session commits the stop and files keyed Desk asks for unsettled outcomes ([ap:40QKKD] rev 5 §4.1/§5.6)."""
    eng = _test_u3_host_fixture.open_union_engine_store(tmp_path / "engine.sqlite3")
    room = Room.over(eng)
    binding_secret = "c4-wo1-secret"
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest()
    try:
        _seed_c4_session(
            eng,
            sid="cc-caller",
            engine="claude",
            role="manager",
            seat="role:primary",
            holds_seat=1,
            covered_seq=0,
            binding_sha=binding_sha,
        )
        _seed_c4_message(
            eng,
            key="msg:caller-active",
            sender="human",
            to="cc-caller",
            state="passed",
            passed_to="cc-caller",
            passed_seq=1,
        )
        _seed_c4_session(eng, sid="cc-target", engine="claude", covered_seq=0, binding_sha=binding_sha)
        _seed_c4_session(eng, sid="agy-target", engine="antigravity", covered_seq=0, binding_sha=binding_sha)

        host = _RecordingCloseHost(
            reply_fn=lambda _m, _p: _stop_generation_reply(
                status=status, code=code, pids=pids, detail=detail
            )
        )
        caller_env = {
            "CC_CONTEXT_EXECUTION_ID": "cc-caller",
            "CC_CONTEXT_GENERATION": "1",
            "CC_CONTEXT_BINDING": binding_secret,
        }
        rc = oc_claude_restart.main(
            ["--close-covered", "--json"],
            store=eng,
            room=room,
            host=host,
            env=caller_env,
        )
        captured = capsys.readouterr()
        payload = json.loads(captured.out)
        # [ap:40QKKD] rev 5 §4.1 step 4 / §5.6: settled and unsettled (close_stuck/not_known) stop acts both commit
        # and exit 0; unsettled outcomes file one keyed Desk ask lifecycle-unsettled:<sid>:<gen>:stop_<status>.
        assert rc == 0
        assert payload == {
            "closed": ["agy-target", "cc-target"],
            "kept": ["cc-caller"],
            "failed": [],
        }
        for sid in ("agy-target", "cc-target"):
            row = room.session(sid, live=False)["data"]
            assert (row["live_state"], row["stop_act_generation"], row["ended_by_act"]) == ("stopped", 1, True)
        desk_rows = eng.read(
            'SELECT key, kind, sender, "to", body FROM messages WHERE key LIKE ? ORDER BY key ASC',
            ("lifecycle-unsettled:%",),
        )
        if not expect_unsettled:
            assert desk_rows == []
        else:
            suffix = f":{code}" if code and code != status else ""
            expected_keys = [
                f"lifecycle-unsettled:agy-target:1:stop_{status}{suffix}",
                f"lifecycle-unsettled:cc-target:1:stop_{status}{suffix}",
            ]
            assert [r["key"] for r in desk_rows] == expected_keys
            for r in desk_rows:
                assert (r["kind"], r["sender"], r["to"]) == ("ask", "cc-caller", "role:desk")
                assert status in r["body"]
                assert str(code) in r["body"]
                assert detail in r["body"]
                for p in pids:
                    assert str(p) in r["body"]
    finally:
        eng.close()
