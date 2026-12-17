"""Tests for rebuilt 8-step pidfd keeper capture (`scripts/engine/capture.py`, 11-s11:93,112,176).

Real here: fixture subprocesses armed through real `capture.arm()`, real `os.pidfd_open`, real
`/proc/self/fdinfo/<fd>`, real `/proc/<pid>/status` SigCgt, real `signal.pidfd_send_signal`, real
Linux `inotify` spool collection, and real receipt persistence. Faked only at the systemd edge
(`read_main_pid` and `/proc/<pid>/cgroup` returning `0::/system.slice/oc-engine.service`).
No live keeper is signalled, nothing is restarted, and no live store is touched.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
from typing import Any

import pytest

import oc_engine
from engine import capture

SCRIPTS = Path(__file__).resolve().parent
WAIT = 8.0

FIXTURE = '''
import asyncio, signal, sys, threading, time
sys.path.insert(0, {scripts!r})
mode, folder = sys.argv[2], sys.argv[3]
from engine import capture

state = {{"pass": 38979, "step": "mail"}}
if mode != "unarmed":
    armed = capture.arm(folder=folder, context=lambda: dict(state))
    assert armed["armed"], armed
held = threading.Event()
threading.Thread(target=held.wait, name="workflowy-bounded", daemon=True).start()


async def reply():
    await asyncio.Event().wait()


async def read_note():
    return await reply()


async def main():
    asyncio.get_running_loop().create_task(read_note(), name="read-note")
    await asyncio.sleep(0)
    print("ready", flush=True)
    await asyncio.sleep(3600)


if mode == "blocked":
    signal.pthread_sigmask(signal.SIG_BLOCK, {{signal.SIGUSR2}})
    print("ready", flush=True)
    time.sleep(3600)
else:
    asyncio.run(main())
'''


@pytest.fixture
def spawn(tmp_path: Path):
    """Start a stand-in keeper and wait for its `ready`; every one is killed at teardown."""
    procs: list[subprocess.Popen[str]] = []

    def start(mode: str, *, folder: Path | None = None) -> subprocess.Popen[str]:
        script = tmp_path / f"{mode}-{len(procs)}" / "oc_engine.py"
        script.parent.mkdir(parents=True)
        script.write_text(FIXTURE.format(scripts=str(SCRIPTS)), encoding="utf-8")
        proc = subprocess.Popen(
            [sys.executable, "-X", "utf8", str(script), "run", mode, str(folder or tmp_path / "captures")],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        procs.append(proc)
        ready, _, _ = select.select([proc.stdout], [], [], 30)
        line = proc.stdout.readline() if ready else ""
        assert line.strip() == "ready", (line, proc.poll(), proc.stderr.read() if proc.poll() is not None else "")
        return proc

    yield start
    for proc in procs:
        proc.kill()
        proc.wait(timeout=10)


def _proc_reader_with_cgroup(target_pid: int, cgroup_line: str = capture.EXPECTED_CGROUP):
    """Read real /proc files while projecting only `/proc/<target_pid>/cgroup` to the unit cgroup."""
    cgroup_path = capture.PROC / str(target_pid) / "cgroup"

    def _read(path: Path | str) -> str:
        if Path(path) == cgroup_path:
            return cgroup_line + "\n"
        return Path(path).read_text(encoding="utf-8")

    return _read


def test_deleted_legacy_helpers_are_gone() -> None:
    for retired in ("_alive", "_prune", "is_keeper", "_choose", "_read"):
        assert not hasattr(capture, retired), f"retired symbol {retired} still exists on engine.capture"


def test_real_armed_keeper_captured_end_to_end_via_eight_step_pidfd_and_inotify(spawn, tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    proc = spawn("hung", folder=folder)
    receipt = capture.take(
        folder=folder,
        why="test",
        wait=WAIT,
        read_main_pid=lambda: proc.pid,
        read_proc_file=_proc_reader_with_cgroup(proc.pid),
    )
    assert (receipt["outcome"], receipt["pid"], receipt["failure"], receipt["failure_code"]) == (
        capture.CAPTURED,
        proc.pid,
        None,
        None,
    )
    out = Path(receipt["path"])
    assert out.parent == folder and out.name.endswith(f"-pid{proc.pid}")
    assert sorted(p.name for p in out.iterdir()) == ["capture.json", "faulthandler.txt", "python.txt"]
    stacks = (out / "faulthandler.txt").read_text(encoding="utf-8")
    assert "Current thread 0x" in stacks or "Thread 0x" in stacks
    assert stacks.count("Thread 0x") + stacks.count("thread 0x") >= 2
    view = (out / "python.txt").read_text(encoding="utf-8")
    assert "workflowy-bounded" in view and "MainThread" in view
    assert "'read-note'" in view
    chain = view[view.index("'read-note'") :]
    assert chain.index("in read_note") < chain.index("in reply")
    assert '"pass": 38979' in view and '"step": "mail"' in view
    record = json.loads((out / "capture.json").read_text(encoding="utf-8"))
    assert record["outcome"] == "captured" and record["pid"] == proc.pid and record["why"] == "test"
    assert record["python"]["tasks"] >= 2 and record["python"]["loops"] == 1 and record["python"]["threads"] == 2
    assert record["faulthandler"]["threads"] == 2
    assert proc.poll() is None
    said = capture.summary(receipt)
    assert said.startswith(f"Captured the keeper (pid {proc.pid}) → {out}: 2 threads, 2 pending asyncio task(s)")
    assert "read_note" not in said and "File " not in said


def test_blocked_main_thread_returns_partial_c_stacks(spawn, tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    proc = spawn("blocked", folder=folder)
    receipt = capture.take(
        folder=folder,
        why="test",
        wait=0.5,
        read_main_pid=lambda: proc.pid,
        read_proc_file=_proc_reader_with_cgroup(proc.pid),
    )
    assert receipt["outcome"] == capture.PARTIAL and receipt["pid"] == proc.pid
    assert "no Python view within 0.5 s" in receipt["failure"]
    out = Path(receipt["path"])
    assert sorted(p.name for p in out.iterdir()) == ["capture.json", "faulthandler.txt"]
    stacks = (out / "faulthandler.txt").read_text(encoding="utf-8")
    assert "in <module>" in stacks and "in wait" in stacks
    assert proc.poll() is None
    assert capture.summary(receipt).startswith("Capture partial")


def test_unarmed_process_is_refused_capture_not_armed_and_lives_on(spawn, tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    proc = spawn("unarmed", folder=folder)
    receipt = capture.take(
        folder=folder,
        why="test",
        wait=0.5,
        read_main_pid=lambda: proc.pid,
        read_proc_file=_proc_reader_with_cgroup(proc.pid),
    )
    assert receipt["outcome"] == capture.FAILED
    assert receipt["failure_code"] == capture.CAPTURE_NOT_ARMED
    assert proc.poll() is None
    assert capture.summary(receipt).startswith("⚠️ CAPTURE FAILED")


def test_wrong_cgroup_refuses_capture_target_unbound_and_never_signals(spawn, tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    proc = spawn("hung", folder=folder)
    spool = folder / f"keeper-{proc.pid}.spool"
    before = spool.stat().st_size
    receipt = capture.take(
        folder=folder,
        why="test",
        wait=0.5,
        read_main_pid=lambda: proc.pid,
        read_proc_file=_proc_reader_with_cgroup(proc.pid, cgroup_line="0::/system.slice/other.service"),
    )
    assert receipt["outcome"] == capture.FAILED
    assert receipt["failure_code"] == capture.CAPTURE_TARGET_UNBOUND
    assert spool.stat().st_size == before == 0
    assert proc.poll() is None


def test_missing_spool_refuses_capture_not_armed(spawn, tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    proc = spawn("hung", folder=folder)
    (folder / f"keeper-{proc.pid}.spool").unlink()
    receipt = capture.take(
        folder=folder,
        why="test",
        wait=0.5,
        read_main_pid=lambda: proc.pid,
        read_proc_file=_proc_reader_with_cgroup(proc.pid),
    )
    assert receipt["outcome"] == capture.FAILED
    assert receipt["failure_code"] == capture.CAPTURE_NOT_ARMED
    assert proc.poll() is None


def test_no_main_pid_and_busy_lock_fail_closed(tmp_path: Path) -> None:
    folder = tmp_path / "captures"
    no_pid = capture.take(folder=folder, why="test", wait=0.1, read_main_pid=lambda: 0)
    assert no_pid["outcome"] == capture.FAILED
    assert no_pid["failure_code"] == capture.CAPTURE_NO_MAIN_PID

    with capture._alone(folder) as alone:
        assert alone
        busy = capture.take(folder=folder, why="test", wait=0.1, read_main_pid=lambda: os.getpid())
    assert busy["outcome"] == capture.FAILED
    assert "another capture is running now" in (busy["failure"] or "")


def test_describe_fails_closed_on_unreadable_sigcgt_without_zero_swallow(tmp_path: Path) -> None:
    seen = capture.describe(
        12345,
        read_proc_file=lambda p: "Name:\tpython3\nState:\tS (sleeping)\nSigCgt:\tnot-hex\n",
    )
    assert seen["armed"] is None
    assert seen["error_code"] == capture.CAPTURE_PROC_UNREADABLE

    missing = capture.describe(
        12345,
        read_proc_file=lambda p: "Name:\tpython3\nState:\tS (sleeping)\n",
    )
    assert missing["armed"] is None
    assert missing["error_code"] == capture.CAPTURE_PROC_UNREADABLE

    def _raise_eperm(_p: Path | str) -> str:
        raise PermissionError("denied")

    denied = capture.describe(12345, read_proc_file=_raise_eperm)
    assert denied["alive"] is None
    assert denied["armed"] is None
    assert denied["error_code"] == capture.CAPTURE_PROC_UNREADABLE


def test_engine_capture_keeper_and_restart_wire_rebuilt_take(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    folder = tmp_path / "captures"
    folder.mkdir()
    target_pid = 42424
    spool = folder / f"keeper-{target_pid}.spool"
    spool.write_bytes(b"")
    sigusr2_mask = f"{1 << (int(signal.SIGUSR2) - 1):016x}"

    def _fake_proc(path: Path | str) -> str:
        s = str(path)
        if s == "/proc/self/fdinfo/88":
            return f"pos:\t0\nPid:\t{target_pid}\n"
        if s == f"/proc/{target_pid}/cgroup":
            return capture.EXPECTED_CGROUP + "\n"
        if s == f"/proc/{target_pid}/status":
            return f"State:\tS (sleeping)\nSigCgt:\t{sigusr2_mask}\n"
        raise AssertionError(f"unexpected /proc read: {s}")

    def _fake_send(_fd: int, _sig: int) -> None:
        payload = (
            "Current thread 0x1:\n  File \"x.py\", line 1\n"
            f"{capture.BEGIN}\n"
            '{"threads": 1, "tasks": 0, "loops": 0, "keeper": {"pass": 7}}\n'
            f"{capture.END}\n"
        )
        spool.write_text(payload, encoding="utf-8")

    receipt = oc_engine.capture_keeper(
        "by hand",
        read_unit=lambda _n, _u: {"ok": True, "active_state": "active", "sub_state": "running", "main_pid": target_pid},
        folder=folder,
        wait=0.2,
        pidfd_open=lambda _p, _f=0: 88,
        pidfd_send_signal=_fake_send,
        read_proc_file=_fake_proc,
        close_fd=lambda _fd: None,
    )
    assert receipt["outcome"] == capture.CAPTURED
    assert receipt["pid"] == target_pid
    assert receipt["facts"]["unit"]["main_pid"] == target_pid

    # Restart calls capture_keeper before synchronous systemctl restart (WO 12 / F18).
    called_cmds: list[list[str]] = []
    res = oc_engine.restart(
        run=lambda cmd, **_kw: called_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", ""),
        read_unit=lambda _n, _u: {"ok": True, "active_state": "active", "sub_state": "running", "main_pid": 999},
        take_capture=lambda _why: receipt,
    )
    assert called_cmds == [["sudo", "-n", "systemctl", "restart", "oc-engine.service"]]
    assert res["restart"]["ok"] is True
    saved = json.loads((Path(receipt["path"]) / "capture.json").read_text(encoding="utf-8"))
    assert saved["restart"]["ok"] is True


def test_the_service_arms_its_capture_before_its_first_pass(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    from engine.keeper import Keeper
    from engine.state import schema as state_schema
    from engine.store import Store, default_path

    with Store.open(default_path(), create=True) as _init_store:
        state_schema.ensure(_init_store)

    order: list[Any] = []
    monkeypatch.setattr(
        capture,
        "arm",
        lambda **kw: order.append(("arm", kw["context"].__name__))
        or {"armed": True, "signal": "SIGUSR2", "spool": "/state/captures/keeper-7.spool", "python_view": True},
    )
    monkeypatch.setattr(
        Keeper,
        "run_pass",
        lambda self: order.append("run_pass") or {"pass": 1, "errors": [], "mail": {"did": []}},
    )
    assert oc_engine.main(["run", "--passes", "1"]) == 0
    assert order == [("arm", "capture_context"), "run_pass"]
    assert capsys.readouterr().out.startswith("capture armed: SIGUSR2 → /state/captures/keeper-7.spool")
