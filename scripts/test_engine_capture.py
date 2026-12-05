"""The keeper's capture before a restart (scripts/engine/capture.py; Dan's authorization [ap:16HJLP], on the incident
[ap:NQ8WW9]: a hung keeper was restarted with nothing saved of what it was stuck on). A keeper armed by `oc.sh engine
run` answers SIGUSR2 with every thread's stack (faulthandler, from C, whatever the interpreter is doing) and, once its
main thread runs Python, its threads by name, its pending asyncio tasks with their await chains and the keeper's own
context. `take` verifies the process first and never signals one that is not the armed keeper (SIGUSR2's default action
would end it); what the signal added is saved in a folder of its own with capture.json, and the receipt names the folder
or the precise failure, never the stacks. `oc.sh engine restart` captures first, then restarts; a failed capture is
said first and never holds the restart.

Real here: fixture processes started by these tests, named `oc_engine.py run` like the keeper and armed through the
real arm(), the signal, the spool and /proc, the store's heartbeat. Faked only at the edge: systemd (unit_state's
reading, the restart's subprocess). No live keeper is signalled, nothing is restarted and nothing is sent."""
from __future__ import annotations

import json
import os
from pathlib import Path
import select
import subprocess
import sys

import pytest

import oc_engine
from engine import capture
from engine.store import Store

SCRIPTS = Path(__file__).resolve().parent
WAIT = 8.0          # the tests' wait for a dump: the real one's, a little shorter
RESTART = ["sudo", "-n", "systemctl", "restart", "oc-engine.service"]

# A stand-in keeper: named oc_engine.py and started with `run`, as the service's process is, armed through the real
# arm() (unless `unarmed`), with a named thread blocked like an abandoned Workflowy reader and a task whose reply never
# comes. `blocked`: its main thread masks the signal and sleeps where no Python runs, so the signal lands on the other
# thread: the C dump is written, the Python view cannot be.
FIXTURE = '''
import asyncio, signal, sys, threading, time
sys.path.insert(0, {scripts!r})
mode, folder = sys.argv[2], sys.argv[3]
from engine import capture

state = {{"pass": 38979, "step": "meta"}}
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
def spawn(tmp_path):
    """Start a stand-in keeper and wait for its `ready`; every one is killed at the test's end."""
    procs: list[subprocess.Popen] = []

    def start(mode: str, *, name: str = "oc_engine.py", folder: Path | None = None) -> subprocess.Popen:
        script = tmp_path / f"{mode}-{len(procs)}" / name
        script.parent.mkdir()
        script.write_text(FIXTURE.format(scripts=str(SCRIPTS)), encoding="utf-8")
        proc = subprocess.Popen([sys.executable, "-X", "utf8", str(script), "run", mode,
                                 str(folder or tmp_path / "captures")],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        procs.append(proc)
        ready, _, _ = select.select([proc.stdout], [], [], 30)
        line = proc.stdout.readline() if ready else ""
        assert line.strip() == "ready", (line, proc.poll(), proc.stderr.read() if proc.poll() is not None else "")
        return proc

    yield start
    for proc in procs:
        proc.kill()
        proc.wait(timeout=10)


def gone_pid() -> int:
    """A process id that was this test's child and has exited (reaped): nothing runs under it now."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    assert proc.wait(timeout=30) == 0
    return proc.pid


def heartbeat(pid: int, number: int = 38979, at: float = 1_800_000_000.0) -> None:
    """The keeper's heartbeat row, written by process `pid` (Keeper._beat's columns)."""
    with Store.open() as store, store.write("engine") as tx:
        tx.execute("INSERT INTO engine_heartbeat(id, pass, started_at, ended_at, pid, steps, errors) "
                   "VALUES (1,?,?,NULL,?,'{}','{}') ON CONFLICT(id) DO UPDATE SET pass=excluded.pass, "
                   "started_at=excluded.started_at, ended_at=NULL, pid=excluded.pid", (number, at, pid))


def spool_size(folder: Path, pid: int) -> int | None:
    path = folder / f"keeper-{pid}.spool"
    return path.stat().st_size if path.exists() else None


# ---------------------------------------------------------------------------------------------- what is saved

def test_a_hung_keepers_threads_and_pending_tasks_are_saved_in_a_folder_of_their_own(spawn, tmp_path):
    folder = tmp_path / "captures"
    proc = spawn("hung")
    receipt = capture.take([("heartbeat", proc.pid), ("unit", proc.pid)], folder=folder, why="test", wait=WAIT)
    assert (receipt["outcome"], receipt["pid"], receipt["failure"]) == (capture.CAPTURED, proc.pid, None)
    out = Path(receipt["path"])
    assert out.parent == folder and out.name.endswith(f"-pid{proc.pid}")
    assert sorted(p.name for p in out.iterdir()) == ["capture.json", "faulthandler.txt", "python.txt"]
    stacks = (out / "faulthandler.txt").read_text(encoding="utf-8")
    assert "Current thread 0x" in stacks or "Thread 0x" in stacks          # faulthandler's own dump, from C
    assert stacks.count("Thread 0x") + stacks.count("thread 0x") >= 2      # every thread, the blocked reader's too
    assert "select" in stacks                                              # the main thread, in the loop's selector
    view = (out / "python.txt").read_text(encoding="utf-8")
    assert "workflowy-bounded" in view and "MainThread" in view            # threads by name, with full stacks
    assert "'read-note'" in view                                           # the pending task …
    chain = view[view.index("'read-note'"):]
    assert chain.index("in read_note") < chain.index("in reply")           # … and its await chain, outer to inner
    assert '"pass": 38979' in view and '"step": "meta"' in view            # the keeper's own context
    record = json.loads((out / "capture.json").read_text(encoding="utf-8"))
    assert record["outcome"] == "captured" and record["pid"] == proc.pid and record["why"] == "test"
    assert record["python"]["tasks"] >= 2 and record["python"]["loops"] == 1 and record["python"]["threads"] == 2
    assert record["faulthandler"]["threads"] == 2
    assert [c["from"] for c in record["candidates"]] == ["heartbeat, unit"]   # one process, named by both
    assert record["process"]["state"].startswith(("S", "R")) and len(record["process"]["threads"]) >= 2
    assert proc.poll() is None                                             # a capture is not a restart
    said = capture.summary(receipt)
    assert said.startswith(f"Captured the keeper (pid {proc.pid}) → {out}: 2 threads, 2 pending asyncio task(s)")
    assert "read_note" not in said and "File " not in said              # the folder, never the stacks


def test_a_keeper_whose_main_thread_runs_no_python_still_gives_every_threads_stack(spawn, tmp_path):
    folder = tmp_path / "captures"
    proc = spawn("blocked")
    receipt = capture.take([("heartbeat", proc.pid)], folder=folder, why="test", wait=1.0)
    assert receipt["outcome"] == capture.PARTIAL and receipt["pid"] == proc.pid
    assert "no Python view within 1 s" in receipt["failure"]
    out = Path(receipt["path"])
    assert sorted(p.name for p in out.iterdir()) == ["capture.json", "faulthandler.txt"]
    stacks = (out / "faulthandler.txt").read_text(encoding="utf-8")
    assert "in <module>" in stacks and "in wait" in stacks   # the main thread's sleep, the reader's Event.wait
    assert json.loads((out / "capture.json").read_text(encoding="utf-8"))["outcome"] == "partial"
    assert proc.poll() is None
    assert capture.summary(receipt).startswith("Capture partial")


# ---------------------------------------------------------------------------------------------- never the wrong process

def test_a_keeper_that_never_armed_is_never_signalled_and_lives_on(spawn, tmp_path):
    folder = tmp_path / "captures"
    proc = spawn("unarmed")
    receipt = capture.take([("heartbeat", proc.pid)], folder=folder, why="test", wait=1.0)
    assert receipt["outcome"] == capture.FAILED and receipt["pid"] == proc.pid
    assert f"pid {proc.pid}) never armed its capture" in receipt["failure"] and "not signalled" in receipt["failure"]
    assert proc.poll() is None                         # SIGUSR2 with no handler would have ended it
    record = json.loads((Path(receipt["path"]) / "capture.json").read_text(encoding="utf-8"))
    assert record["outcome"] == "failed" and record["process"]["armed"] is False   # what /proc said is kept
    assert capture.summary(receipt).startswith("⚠️ CAPTURE FAILED")


def test_a_process_that_is_not_the_keeper_is_never_signalled(spawn, tmp_path):
    folder = tmp_path / "captures"
    proc = spawn("hung", name="other.py")              # armed, but not oc_engine.py run
    before = spool_size(folder, proc.pid)
    receipt = capture.take([("heartbeat", proc.pid)], folder=folder, why="test", wait=1.0)
    assert receipt["outcome"] == capture.FAILED and receipt["pid"] is None
    assert "no live keeper process" in receipt["failure"] and "not the keeper" in receipt["failure"]
    assert spool_size(folder, proc.pid) == before == 0 and proc.poll() is None


def test_missing_and_dead_pids_are_said_and_the_next_candidate_is_taken(spawn, tmp_path):
    folder = tmp_path / "captures"
    nothing = capture.take([("heartbeat", None), ("unit", None)], folder=folder, why="test", wait=1.0)
    assert nothing["outcome"] == capture.FAILED and nothing["pid"] is None
    assert nothing["failure"] == "no live keeper process: heartbeat: no pid; unit: no pid"
    assert json.loads((Path(nothing["path"]) / "capture.json").read_text(encoding="utf-8"))["outcome"] == "failed"
    dead = gone_pid()
    died = capture.take([("heartbeat", dead), ("unit", None)], folder=folder, why="test", wait=1.0)
    assert died["failure"] == f"no live keeper process: heartbeat: pid {dead} is not running; unit: no pid"
    proc = spawn("hung")
    taken = capture.take([("heartbeat", dead), ("unit", proc.pid)], folder=folder, why="test", wait=WAIT)
    assert (taken["outcome"], taken["pid"]) == (capture.CAPTURED, proc.pid)
    assert [c["verdict"] for c in taken["candidates"]] == [f"pid {dead} is not running", "the keeper"]


def test_one_capture_at_a_time_and_empty_spools_of_gone_keepers_are_pruned(tmp_path):
    folder = tmp_path / "captures"
    folder.mkdir()
    with capture._alone(folder) as alone:
        assert alone
        busy = capture.take([("heartbeat", os.getpid())], folder=folder, why="test", wait=1.0)
    assert busy["outcome"] == capture.FAILED and "another capture is running now" in busy["failure"]
    dead = gone_pid()
    (folder / f"keeper-{dead}.spool").write_bytes(b"")                  # a gone keeper's, never signalled: pruned
    (folder / f"keeper-{dead + 1}.spool").write_bytes(b"Thread 0x1\n")   # one with a dump nobody copied: kept
    (folder / f"keeper-{os.getpid()}.spool").write_bytes(b"")           # a live process's: kept
    capture._prune(folder)
    assert sorted(p.name for p in folder.glob("keeper-*.spool")) == sorted(
        [f"keeper-{dead + 1}.spool", f"keeper-{os.getpid()}.spool"])


def test_is_keeper_reads_the_services_command_line():
    keeper = ["/venv/bin/python", "-X", "utf8", "/repo/scripts/oc_engine.py", "run"]
    assert capture.is_keeper({"alive": True, "cmdline": keeper})
    assert not capture.is_keeper({"alive": True, "cmdline": keeper[:-1] + ["check"]})   # the minute check
    assert not capture.is_keeper({"alive": True, "cmdline": ["/bin/bash", "/repo/scripts/oc.sh", "engine", "run"]})
    assert not capture.is_keeper({"alive": False, "cmdline": keeper})


# ---------------------------------------------------------------------------------------------- the restart route

def test_engine_restart_saves_the_capture_before_it_restarts_and_names_it(spawn, monkeypatch, capsys):
    folder = capture.default_folder()                  # the store's own captures folder (the test's, OC_ENGINE_DIR)
    proc = spawn("hung", folder=folder)
    heartbeat(proc.pid)
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {"active": "active", "sub": "running",
                                                                     "main_pid": proc.pid})
    seen: dict = {}

    def run(argv, **kw):                               # the restart itself, faked: nothing reaches systemd
        found = sorted(folder.glob(f"*-pid{proc.pid}"))
        seen["argv"], seen["saved"] = argv, [sorted(p.name for p in d.iterdir()) for d in found]
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(oc_engine.subprocess, "run", run)
    assert oc_engine.main(["restart"]) == 0
    assert seen["argv"] == RESTART
    assert seen["saved"] == [["capture.json", "faulthandler.txt", "python.txt"]]   # saved before the restart ran
    shown = capsys.readouterr().out
    first, second = shown.splitlines()[:2]
    assert first.startswith(f"Captured the keeper (pid {proc.pid}") and str(folder) in first
    assert second.startswith("Restarted oc-engine")
    [out] = sorted(folder.glob(f"*-pid{proc.pid}"))
    record = json.loads((out / "capture.json").read_text(encoding="utf-8"))
    assert record["why"] == "restart" and record["restart"]["ok"] is True and record["restart"]["command"] == \
        " ".join(RESTART)
    assert record["facts"]["heartbeat"]["pass"] == 38979 and record["facts"]["unit"]["main_pid"] == proc.pid


def test_a_failed_capture_is_said_first_and_never_holds_the_restart(monkeypatch, capsys):
    monkeypatch.setattr(oc_engine, "unit_state", lambda name=None: {"active": "inactive", "sub": "dead",
                                                                     "main_pid": None})
    calls: list = []
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **kw: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 0, "", ""))
    assert oc_engine.main(["restart"]) == 3          # restarted; its capture failed, and the exit says so
    shown = capsys.readouterr().out.splitlines()
    assert shown[0].startswith("⚠️ CAPTURE FAILED: no live keeper process: heartbeat: no pid; unit: no pid")
    assert shown[1].startswith("Restarted oc-engine") and calls == [RESTART]
    monkeypatch.setattr(oc_engine.subprocess, "run", lambda argv, **kw: calls.append(argv) or
                        subprocess.CompletedProcess(argv, 1, "", "sudo: a password is required"))
    assert oc_engine.main(["restart"]) == 2          # the restart itself failed: said, with what sudo said
    assert "NOT restarted" in capsys.readouterr().out and len(calls) == 2
    assert oc_engine.main(["capture"]) == 1 and len(calls) == 2   # a capture alone restarts nothing
    assert capsys.readouterr().out.startswith("⚠️ CAPTURE FAILED")


def test_the_service_arms_its_capture_before_its_first_pass(monkeypatch, capsys):
    from engine.keeper import Keeper
    order: list = []
    monkeypatch.setattr(capture, "arm", lambda **kw: order.append(("arm", kw["context"].__name__)) or {
        "armed": True, "signal": "SIGUSR2", "spool": "/state/captures/keeper-7.spool", "python_view": True})
    monkeypatch.setattr(Keeper, "run", lambda self, **kw: order.append("run"))
    assert oc_engine.main(["run", "--passes", "1"]) == 0
    assert order == [("arm", "capture_context"), "run"]
    assert capsys.readouterr().out.startswith("capture armed: SIGUSR2 → /state/captures/keeper-7.spool")
