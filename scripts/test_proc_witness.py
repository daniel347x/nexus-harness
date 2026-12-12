"""W1-F1 proc_witness: the shared stdlib /proc identity, zombie-safe and boot-id protected."""
from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

import proc_witness


def _stat_line(pid: int, state: str, start_ticks: int, comm: str = "worker") -> str:
    """One /proc/<pid>/stat line: field 3 is the state, field 22 (index 19 after comm) the start tick."""
    fields = [str(pid), f"({comm})", state] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 10
    return " ".join(fields) + "\n"


@pytest.fixture
def synthetic(monkeypatch):
    """Read one given stat text in place of the real /proc file."""
    def install(text):
        monkeypatch.setattr(proc_witness, "_read_stat", lambda pid: text)
    return install


def test_proc_witness_parses_comm_with_spaces_and_parentheses(synthetic):
    synthetic(_stat_line(4242, "S", 987654321, comm="foo (bar) baz"))
    assert proc_witness.proc_witness(4242, include_boot_id=False) == {
        "pid": 4242, "start_ticks": 987654321, "state": "S", "boot_id": None}


def test_proc_witness_reads_live_self_and_the_kernel_boot_id():
    live = proc_witness.proc_witness(os.getpid())
    assert live is not None and live["pid"] == os.getpid()
    assert type(live["start_ticks"]) is int and live["start_ticks"] > 0
    assert live["state"] not in proc_witness.DEAD_STATES
    kernel_boot_id = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
    assert live["boot_id"] == proc_witness.boot_id() == kernel_boot_id
    without = proc_witness.proc_witness(os.getpid(), include_boot_id=False)
    assert without is not None and without["boot_id"] is None


@pytest.mark.parametrize("state", ["Z", "X"])
def test_proc_witness_returns_none_for_zombie_and_dead_states(synthetic, state):
    synthetic(_stat_line(4242, state, 5))
    assert proc_witness.proc_witness(4242) is None


def test_proc_witness_returns_none_for_a_real_zombie_process():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            text = proc_witness._read_stat(child.pid)
            parsed = None if text is None else proc_witness._parse_stat(text)
            if parsed is not None and parsed["state"] == "Z":
                break
            time.sleep(0.02)
        else:
            pytest.fail("the child never reached the zombie state")
        assert proc_witness.proc_witness(child.pid) is None
        assert proc_witness.witness_matches(
            {"pid": child.pid, "start_ticks": 1, "boot_id": None}) is False
    finally:
        child.wait()


def test_proc_witness_returns_none_for_an_absent_pid(monkeypatch):
    monkeypatch.setattr(proc_witness, "_read_stat", lambda pid: None)
    assert proc_witness.proc_witness(4242) is None


@pytest.mark.parametrize("pid", [0, -4242, True, False, "4242", 42.0, None])
def test_proc_witness_returns_none_for_invalid_pids(pid):
    assert proc_witness.proc_witness(pid) is None


@pytest.mark.parametrize("text", ["", "no parenthesis here", "1 (x) S 1 2"])
def test_proc_witness_returns_none_for_malformed_stat_text(synthetic, text):
    synthetic(text)
    assert proc_witness.proc_witness(4242) is None


def test_witness_matches_accepts_live_int_and_legacy_string_start_ticks():
    live = proc_witness.proc_witness(os.getpid())
    assert proc_witness.witness_matches(live) is True
    assert proc_witness.witness_matches({**live, "start_ticks": str(live["start_ticks"])},
                                        current_boot_id=live["boot_id"]) is True


def test_witness_matches_fails_closed_on_cross_boot_and_start_tick_mismatch():
    live = proc_witness.proc_witness(os.getpid())
    assert proc_witness.witness_matches(
        {**live, "boot_id": "previous-boot"}, current_boot_id=live["boot_id"]) is False
    assert proc_witness.witness_matches({**live, "start_ticks": live["start_ticks"] + 1}) is False


def test_witness_matches_is_false_for_a_zombie_or_absent_process(synthetic):
    synthetic(_stat_line(4242, "Z", 5))
    assert proc_witness.witness_matches({"pid": 4242, "start_ticks": 5, "boot_id": None}) is False
    synthetic(None)
    assert proc_witness.witness_matches({"pid": 4242, "start_ticks": 5}) is False


@pytest.mark.parametrize("recorded", [
    None, {}, {"pid": 4242}, {"start_ticks": 5}, {"pid": "4242", "start_ticks": 5},
    {"pid": True, "start_ticks": 5}, {"pid": 4242, "start_ticks": "later"},
    {"pid": 4242, "start_ticks": None}, [("pid", 4242), ("start_ticks", 5)],
])
def test_witness_matches_returns_none_for_malformed_records(recorded):
    assert proc_witness.witness_matches(recorded) is None


def test_c1_f2_witness_honors_explicit_current_boot_id():
    live = proc_witness.proc_witness(os.getpid(), include_boot_id=False)
    recorded = {**live, "boot_id": "synthetic-boot"}
    assert proc_witness.witness_matches(recorded, current_boot_id="synthetic-boot") is True
    assert proc_witness.witness_matches(recorded, current_boot_id="other-boot") is False


def test_c1_f2_witness_rejects_unverified_boot_but_preserves_legacy(monkeypatch):
    live = proc_witness.proc_witness(os.getpid(), include_boot_id=False)
    monkeypatch.setattr(proc_witness, "boot_id", lambda: None)
    assert proc_witness.witness_matches({**live, "boot_id": "previous-boot"}, current_boot_id=None) is False
    assert proc_witness.witness_matches(live) is True
    assert proc_witness.witness_matches({k: v for k, v in live.items() if k != "boot_id"}) is True


@pytest.mark.parametrize("state,expected", [("S", True), ("Z", False), ("X", False)])
def test_process_group_alive_uses_the_shared_proc_reader(tmp_path, monkeypatch, state, expected):
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    (proc / "not-a-pid").mkdir()
    # Fields after comm are state, ppid, pgrp; comm may contain parentheses.
    (proc / "4242" / "stat").write_text(f"4242 (worker (child)) {state} 1 73 0\n")
    monkeypatch.setattr(proc_witness, "PROC", proc)
    monkeypatch.setattr(proc_witness, "boot_id", lambda: "this-boot")
    assert proc_witness.process_group_alive(73, "this-boot") is expected
    assert proc_witness.process_group_alive(74, "this-boot") is False
    assert proc_witness.process_group_alive(73, "older-boot") is False
    assert proc_witness.process_group_alive(None, "this-boot") is False


def test_process_group_alive_keeps_unreadable_evidence_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(proc_witness, "boot_id", lambda: None)
    with pytest.raises(OSError, match="proc_boot_id_unreadable"):
        proc_witness.process_group_alive(73, "this-boot")
    monkeypatch.setattr(proc_witness, "PROC", tmp_path / "absent-proc")
    with pytest.raises(OSError, match="proc_unreadable"):
        proc_witness.process_group_alive(73)


def test_cpu_counters_use_the_explicit_proc_root(tmp_path):
    proc = tmp_path / "proc"
    (proc / "4242").mkdir(parents=True)
    text = _stat_line(4242, "S", 7, comm="worker (child)")
    fields = text.rsplit(")", 1)[1].split()
    fields[11:13] = ["5", "9"]
    (proc / "4242" / "stat").write_text("4242 (worker (child)) " + " ".join(fields))
    (proc / "uptime").write_text("123.5 42.0\n")
    assert proc_witness.read_cpu_counters(4242, proc=proc) == {
        "ticks": 14, "at": 123.5, "hz": os.sysconf("SC_CLK_TCK")}
    with pytest.raises(ValueError, match="unavailable"):
        proc_witness.read_cpu_counters(9999, proc=proc)
