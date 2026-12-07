"""P3 W2.8: the App owns a memo, and one batch child owns every telemetry read."""
import scratch_settings  # noqa: F401
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import tokenize

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "transcription-pane"))
sys.path.insert(0, str(ROOT / "scripts"))

import oc_telemetry as T
import pane_telemetry as P

PROGRAM_A = ("p", "[ap:PROGAA]")
PROGRAM_B = ("p", "[ap:PROGBB]")
PROGRAM_C = ("p", "[ap:PROGCC]")


def entry(sid, *, pid=None):
    return {"sid": sid, "lastT": 999_000, "pid": pid,
            "segments": [{"shortDone": "finished", "shortLive": "so far", "live": False}]}


# Only fixture records enter this real child. Its patched library functions run
# behind the production batch entry, so a thread masquerading as a child fails.
CHILD = r"""
import io, json, os, pathlib, signal, sys, threading, time
mode = os.environ["TELEMETRY_TEST_MODE"]
if mode in ("hung", "partial"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
import oc_telemetry as t
root = pathlib.Path(os.environ["TELEMETRY_TEST_ROOT"])
payload = sys.stdin.read()
(root / ("batch-" + str(os.getpid()) + ".json")).write_text(payload)
sys.stdin = io.StringIO(payload)
class Inventory:
    con = None
    def get(self, sid):
        return {"sid": sid}
t.Inventory = Inventory
t.program_signature = lambda inv, prog: ((prog, 1),)
t.probe = lambda inv, session: (session["sid"], 1)
def session(inv, sid, use_cache=True):
    return {"sid": sid, "lastT": 999000, "pid": os.getpid(),
            "segments": [{"shortDone": "finished", "shortLive": "so far"}]}
def program(inv, prog, use_cache=True, memo=None):
    if mode == "hung" or (mode == "partial" and prog == "[ap:PROGBB]"):
        while True:
            time.sleep(1)
    if mode == "gate":
        while not (root / "release").exists():
            time.sleep(0.01)
    return {"sessions": {"cc-a": session(inv, "cc-a")}, "problems": [],
            "rollup": {"pid": os.getpid(), "thread": threading.current_thread().name,
                       "nice": os.getpriority(os.PRIO_PROCESS, 0)}}
t.pane_program = program
t.pane_session = session
t.cache_sweep = lambda: (root / "swept").write_text(str(os.getpid()))
raise SystemExit(t.main(["--pane-batch", "--json"]))
"""


class Clock:
    def __init__(self):
        self.now = 1_000.0

    def __call__(self):
        return self.now


@contextmanager
def running_pane(tmp_path, *, mode="normal", deferred=False):
    clock, calls, children, threads, pending = Clock(), [], [], [], []
    settings = {"mode": mode}

    def spawn(argv, **kwargs):
        calls.append(argv)
        env = dict(os.environ, PYTHONPATH=str(ROOT / "scripts"),
                   OC_TELEMETRY_DIR=str(tmp_path / "cache"),
                   TELEMETRY_TEST_ROOT=str(tmp_path),
                   TELEMETRY_TEST_MODE=settings["mode"])
        child = subprocess.Popen(["nice", "-n", "10", sys.executable, "-u", "-c", CHILD],
                                 env=env, **kwargs)
        children.append(child)
        return child

    def start(work):
        if deferred:
            pending.append(work)
        else:
            launch(work)

    def launch(work):
        thread = threading.Thread(target=work, name="fixture-telemetry-supervisor", daemon=True)
        threads.append(thread)
        thread.start()

    pane = P.PaneTelemetry(clock=clock, monotonic=clock, start=start, popen=spawn)
    try:
        yield pane, clock, calls, children, settings, pending, launch
    finally:
        clock.now += 121
        with pane.ready:
            pane.ready.notify_all()
        for child in children:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
        for thread in threads:
            thread.join(5)
            assert not thread.is_alive(), "the fixture's supervisor did not finish"
        for child in children:
            child.wait(timeout=5)


def wait_memo(pane, key, *, failure=False):
    def ready():
        hit = pane.memo.get(key)
        return hit is not None and bool(hit[1].get("failure")) == failure

    with pane.ready:
        assert pane.ready.wait_for(ready, timeout=5), f"no telemetry memo for {key}"
        return pane.memo[key][1]


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_TELEMETRY_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(T, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(T, "OC_DB", tmp_path / "opencode.sqlite3")
    monkeypatch.setattr(T, "HOST_DB", tmp_path / "host.sqlite3")


def test_computation_runs_in_a_child_not_a_thread(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("telemetry ran in the App process")

    for name in ("Inventory", "program_signature", "probe", "pane_program", "pane_session", "cache_sweep"):
        monkeypatch.setattr(T, name, forbidden)
    with running_pane(tmp_path) as (pane, clock, calls, children, *_):
        assert pane.program("PROGAA")["status"] == "computing"
        result = wait_memo(pane, PROGRAM_A)
        assert result["rollup"]["pid"] != os.getpid()
        assert result["rollup"]["thread"] == "MainThread"
        assert result["rollup"]["nice"] >= 10
        assert calls == [["nice", "-n", "10", "bash", str(P.OC_SH),
                          "telemetry", "--pane-batch", "--json"]]
        assert Path(P.OC_SH) == ROOT / "scripts" / "oc.sh"
        assert pane.program("PROGAA")["computedAt"] == result["computedAt"]


def test_one_child_at_a_time_and_one_run_a_minute(tmp_path):
    with running_pane(tmp_path, mode="gate") as (pane, clock, calls, children, *_):
        pane.program("PROGAA")
        with pane.ready:
            assert pane.ready.wait_for(lambda: pane.child is not None, timeout=5)
        # The first child is held, and several more asks cannot create a child.
        for _ in range(8):
            pane.program("PROGBB")
        (tmp_path / "release").write_text("go")
        wait_memo(pane, PROGRAM_A)
        assert len(calls) == 1
        clock.now += 59.9
        pane.program("PROGBB")
        assert len(calls) == 1, "even a new cold key obeys the global minute floor"
        clock.now += 0.1
        pane.program("PROGBB")
        wait_memo(pane, PROGRAM_B)
        assert len(calls) == 2
        assert children[0].poll() is not None, "a second child overlapped the first"


def test_hung_child_killed_and_slot_freed(tmp_path, monkeypatch):
    assert P.CHILD_SECONDS == 120.0
    assert P.TERM_GRACE_SECONDS == 10.0
    monkeypatch.setattr(P, "CHILD_SECONDS", 0.6)
    monkeypatch.setattr(P, "TERM_GRACE_SECONDS", 0.1)
    sent, killpg = [], os.killpg

    def signal_group(pid, sig):
        sent.append(sig)
        killpg(pid, sig)

    monkeypatch.setattr(P.os, "killpg", signal_group)
    with running_pane(tmp_path, mode="hung") as (pane, clock, calls, children, settings, *_):
        pane.program("PROGAA")
        failed = wait_memo(pane, PROGRAM_A, failure=True)
        assert "120" in failed["failure"]["error"]
        assert sent[:2] == [signal.SIGTERM, signal.SIGKILL]
        assert children[0].poll() is not None
        assert pane.program("PROGAA")["status"] == "computing"
        assert len(calls) == 1
        settings["mode"] = "normal"
        clock.now += 60
        pane.program("PROGAA")
        wait_memo(pane, PROGRAM_A)
        assert len(calls) == 2


def test_answer_path_does_no_io(monkeypatch):
    pane = P.PaneTelemetry(clock=lambda: 1_000.0, start=lambda work: None)
    sessions = {f"ses_{n:08d}": entry(f"ses_{n:08d}") for n in range(1_112)}
    stored = {"computedAt": 900.0, "sessions": sessions, "rollup": {}, "problems": []}
    pane.memo[PROGRAM_A] = (["signature"], stored)

    def forbidden(*args, **kwargs):
        raise AssertionError("an answer opened a file or database")

    with monkeypatch.context() as denied:
        denied.setattr("builtins.open", forbidden)
        denied.setattr(io, "open", forbidden)
        denied.setattr(os, "open", forbidden)
        denied.setattr(os, "stat", forbidden)
        denied.setattr(sqlite3, "connect", forbidden)
        before = time.perf_counter()
        answer = pane.program("PROGAA")
        elapsed = time.perf_counter() - before
    assert elapsed <= 0.100
    assert len(answer["sessions"]) == 1_112
    assert answer["computedAt"] == 900.0
    assert answer["sessions"]["ses_00000000"]["segments"][0]["short"] == "so far"
    assert stored["sessions"]["ses_00000000"]["segments"][0]["live"] is False


def test_unchanged_signature_skipped_in_the_child(monkeypatch, capsys):
    calls = []

    class Inventory:
        con = None

        def __init__(self):
            calls.append("inventory")

    monkeypatch.setattr(T, "Inventory", Inventory)
    monkeypatch.setattr(T, "program_signature", lambda inv, prog: ((prog, (1, 2)),))
    monkeypatch.setattr(T, "pane_program", lambda *args: calls.append("compute") or {
        "sessions": {}, "rollup": {}, "problems": []})
    monkeypatch.setattr(T, "cache_sweep", lambda: calls.append("sweep"))

    request = {"requests": [{"key": list(PROGRAM_A), "signature": None}]}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert T.main(["--pane-batch", "--json"]) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["answer"]["computedAt"] > 0
    request["requests"][0]["signature"] = first["signature"]
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
    assert T.main(["--pane-batch", "--json"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again == {"key": list(PROGRAM_A), "signature": first["signature"], "unchanged": True}
    assert calls == ["inventory", "compute", "sweep", "inventory", "sweep"]


def test_stopped_run_delivers_finished_lines_and_unfinished_go_first(tmp_path, monkeypatch):
    monkeypatch.setattr(P, "CHILD_SECONDS", 0.7)
    monkeypatch.setattr(P, "TERM_GRACE_SECONDS", 0.1)
    with running_pane(tmp_path, mode="partial", deferred=True) as (
            pane, clock, calls, children, settings, pending, launch):
        old = {"computedAt": 500.0, "sessions": {"cc-old": entry("cc-old")}, "rollup": {}, "problems": []}
        pane.memo[PROGRAM_B] = (["older signature"], old)
        for core in ("PROGAA", "PROGBB", "PROGCC"):
            pane.program(core)
        assert len(pending) == 1
        launch(pending.pop())
        finished = wait_memo(pane, PROGRAM_A)
        wait_memo(pane, PROGRAM_C, failure=True)
        assert pane.program("PROGAA")["computedAt"] == finished["computedAt"]
        assert "failure" not in pane.program("PROGAA")
        preserved = pane.program("PROGBB")
        assert preserved["status"] == "complete"
        assert preserved["computedAt"] == 500.0
        assert set(preserved["sessions"]) == {"cc-old"}
        assert "failure" in preserved
        settings["mode"] = "normal"
        clock.now += 60
        pane.program("PROGBB")
        wait_memo(pane, PROGRAM_B)
        wait_memo(pane, PROGRAM_C)
        with pane.ready:
            assert pane.ready.wait_for(lambda: pane.child is None, timeout=5)
        assert len(children) == 2
        second = json.loads((tmp_path / f"batch-{children[1].pid}.json").read_text())
        assert [row["key"] for row in second["requests"]] == [
            list(PROGRAM_B), list(PROGRAM_C), list(PROGRAM_A)]
        assert pane.program("PROGAA")["computedAt"] == finished["computedAt"], "an unchanged memo was replaced"


def test_session_form_and_sweep_run_in_the_child(tmp_path):
    ids = [f"ses_{n:08d}" for n in range(40)]
    with running_pane(tmp_path) as (pane, clock, calls, children, *_):
        assert pane.sessions(ids)["status"] == "computing"
        stored = wait_memo(pane, ("s", tuple(ids)))
        answer = pane.sessions(ids)
        assert answer["status"] == "complete"
        assert answer["computedAt"] == stored["computedAt"]
        assert set(answer["sessions"]) == set(ids)
        assert {row["pid"] for row in answer["sessions"].values()} == {children[0].pid}
        # Wait for the supervisor's completion notification, after the child swept.
        with pane.ready:
            assert pane.ready.wait_for(lambda: pane.child is None, timeout=5)
        assert (tmp_path / "swept").read_text() == str(children[0].pid)


def test_np7_has_only_the_pure_import_in_production_python():
    found = []
    for path in sorted((ROOT / "transcription-pane").glob("*.py")):
        tokens = tokenize.generate_tokens(io.StringIO(path.read_text()).readline)
        source = tokenize.untokenize(token for token in tokens if token.type != tokenize.COMMENT)
        found.extend((path.name, line.strip()) for line in source.splitlines() if "oc_telemetry" in line)
    assert found == [("pane_telemetry.py", "from oc_telemetry import mark_live")]
