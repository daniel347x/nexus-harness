"""P1.1 tests for I-9 (scripts/engine/state/process.py) and B1/B3 CLI contract."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest

from engine.state import process as state_process
from engine.state.process import capture_witness, read_process
import proc_witness


def _stat_line(pid: int, state: str, start_ticks: int, comm: str = "worker",
               utime: int = 10, stime: int = 20) -> str:
    """One /proc/<pid>/stat line: field 3=state, fields 14/15=utime/stime, field 22=start_ticks."""
    # Fields after comm: index 0=state(f3), 11=utime(f14), 12=stime(f15), 19=starttime(f22).
    after = [state] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + [str(start_ticks)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(after) + "\n"


def _make_fake_proc(tmp_path: Path, boot: str = "boot-aaa") -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(f"{boot}\n", encoding="utf-8")
    return proc, boot_path


def _write_stat(proc: Path, pid: int, text: str) -> Path:
    stat_path = proc / str(pid) / "stat"
    stat_path.parent.mkdir(parents=True, exist_ok=True)
    stat_path.write_text(text, encoding="utf-8")
    return stat_path


def test_absent_stat_is_gone(tmp_path):
    proc, boot_path = _make_fake_proc(tmp_path, "boot-1")
    assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=boot_path) == "gone"


def test_other_read_failure_is_not_known(tmp_path, monkeypatch):
    proc, boot_path = _make_fake_proc(tmp_path, "boot-1")
    # Invalid / missing pid or pid_start -> "not known" (never "gone", never TypeError).
    for bad_pid in (None, 0, -5, True, False, "4242", 42.0):
        assert read_process(bad_pid, 100, "boot-1", proc=proc, boot_id_path=boot_path) == "not known"
    _write_stat(proc, 4242, _stat_line(4242, "S", 100))
    for bad_start in (None, True, False, "", "   ", "abc", "12.5", 100.0, []):
        assert read_process(4242, bad_start, "boot-1", proc=proc, boot_id_path=boot_path) == "not known"

    # Non-ENOENT OSError (PermissionError and ProcessLookupError) -> "not known".
    target = proc / "4242" / "stat"
    real_read_text = Path.read_text

    def raise_perm(self, *args, **kwargs):
        if self == target:
            raise PermissionError("EACCES")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", raise_perm)
    assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=boot_path) == "not known"

    def raise_esrch(self, *args, **kwargs):
        if self == target:
            raise ProcessLookupError("ESRCH")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", raise_esrch)
    assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=boot_path) == "not known"
    monkeypatch.setattr(Path, "read_text", real_read_text)

    # Unparseable stat lines (no paren, no space after final ')', too few fields, non-int field 22) -> "not known".
    bad_field22 = "4242 (w) S " + " ".join(["0"] * 18 + ["notanint"]) + "\n"
    for bad_text in ("", "no paren here", "4242 (w)S " + " ".join(["0"] * 20), "4242 (w) S 1 2", bad_field22):
        _write_stat(proc, 4242, bad_text)
        assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=boot_path) == "not known"


def test_missing_boot_id_is_not_known(tmp_path):
    proc, boot_path = _make_fake_proc(tmp_path, "boot-1")
    _write_stat(proc, 4242, _stat_line(4242, "S", 100))
    for missing in (None, "", "   ", 123):
        assert read_process(4242, 100, missing, proc=proc, boot_id_path=boot_path) == "not known"


def test_other_boot_is_gone(tmp_path):
    proc, boot_path = _make_fake_proc(tmp_path, "boot-new")
    _write_stat(proc, 4242, _stat_line(4242, "S", 100))
    assert read_process(4242, 100, "boot-old", proc=proc, boot_id_path=boot_path) == "gone"


def test_unreadable_current_boot_is_not_known(tmp_path):
    proc = tmp_path / "proc"
    _write_stat(proc, 4242, _stat_line(4242, "S", 100))
    missing_boot = proc / "sys" / "kernel" / "random" / "boot_id"
    assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=missing_boot) == "not known"

    missing_boot.parent.mkdir(parents=True, exist_ok=True)
    missing_boot.write_text("   \n", encoding="utf-8")
    assert read_process(4242, 100, "boot-1", proc=proc, boot_id_path=missing_boot) == "not known"


@pytest.mark.parametrize("state", ["Z", "X"])
def test_zombie_and_dead_state_is_gone(tmp_path, state):
    """B1: Design §3.2 zombie (Z) and dead (X) states read 'gone'."""
    proc, boot_path = _make_fake_proc(tmp_path, "boot-1")
    _write_stat(proc, 4242, _stat_line(4242, state, 555, comm="my (worker) cmd"))
    assert read_process(4242, 555, "boot-1", proc=proc, boot_id_path=boot_path) == "gone"

    if state == "Z":
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        try:
            deadline = time.monotonic() + 10.0
            stat_path = Path("/proc") / str(child.pid) / "stat"
            cur_boot = Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip()
            actual_start = None
            while time.monotonic() < deadline:
                txt = stat_path.read_text(encoding="utf-8", errors="replace")
                end = txt.rfind(")")
                parts = txt[end + 2:].split() if end >= 0 else []
                if len(parts) >= 20 and parts[0] == "Z":
                    actual_start = int(parts[19])
                    break
                time.sleep(0.02)
            assert actual_start is not None, "child never entered Z state"
            assert read_process(child.pid, actual_start, cur_boot) == "gone"
            assert capture_witness(child.pid) is None
        finally:
            child.wait()


def test_same_boot_different_start_time_is_gone(tmp_path):
    """B1: same boot with a different start time reads 'gone'; matching int or decimal str reads 'alive'."""
    proc, boot_path = _make_fake_proc(tmp_path, "boot-same")
    _write_stat(proc, 4242, _stat_line(4242, "S", 987654321, comm="foo (bar) baz"))
    assert read_process(4242, 987654321, "boot-same", proc=proc, boot_id_path=boot_path) == "alive"
    assert read_process(4242, " 987654321 ", " boot-same ", proc=proc, boot_id_path=boot_path) == "alive"
    assert read_process(4242, 987654322, "boot-same", proc=proc, boot_id_path=boot_path) == "gone"
    assert read_process(4242, "987654322", "boot-same", proc=proc, boot_id_path=boot_path) == "gone"


def test_capture_whole_or_none(tmp_path):
    proc, boot_path = _make_fake_proc(tmp_path, "boot-cap")
    _write_stat(proc, 4242, _stat_line(4242, "S", 777, comm="cmd (with parens)"))
    assert capture_witness(4242, proc=proc, boot_id_path=boot_path) == {
        "pid": 4242, "pid_start": 777, "boot_id": "boot-cap",
    }

    # Live self check against real /proc.
    live = capture_witness(os.getpid())
    assert live is not None
    assert live["pid"] == os.getpid()
    assert type(live["pid_start"]) is int and live["pid_start"] > 0
    assert isinstance(live["boot_id"], str) and live["boot_id"]
    assert read_process(live["pid"], live["pid_start"], live["boot_id"]) == "alive"

    # Partial or invalid cases return None (never a partial dict).
    for bad_pid in (0, -1, True, False, "4242", None):
        assert capture_witness(bad_pid, proc=proc, boot_id_path=boot_path) is None
    _write_stat(proc, 4243, _stat_line(4243, "Z", 777))
    assert capture_witness(4243, proc=proc, boot_id_path=boot_path) is None
    _write_stat(proc, 4244, _stat_line(4244, "X", 777))
    assert capture_witness(4244, proc=proc, boot_id_path=boot_path) is None
    assert capture_witness(9999, proc=proc, boot_id_path=boot_path) is None
    _write_stat(proc, 4245, "4245 (bad) S 1 2\n")
    assert capture_witness(4245, proc=proc, boot_id_path=boot_path) is None

    # Unreadable or empty boot_id yields None, never partial witness.
    boot_path.write_text("", encoding="utf-8")
    assert capture_witness(4242, proc=proc, boot_id_path=boot_path) is None
    boot_path.unlink()
    assert capture_witness(4242, proc=proc, boot_id_path=boot_path) is None


def test_cli_answers_three_values(tmp_path, monkeypatch, capsys):
    """B3: verify and pid-cpu keep alive/gone/not known distinct in text, JSON (no 'alive' key), and exits 0/1/3 (+2 corrupt)."""
    proc, boot_path = _make_fake_proc(tmp_path, "boot-cli")
    _write_stat(proc, 5001, _stat_line(5001, "S", 3210, comm="svc (1)"))
    (proc / "5001" / "status").write_text("Name:\tsvc\nVmRSS:\t2048 kB\n", encoding="utf-8")
    monkeypatch.setattr(proc_witness, "PROC", proc)
    monkeypatch.setattr(proc_witness, "BOOT_ID_PATH", boot_path)
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)

    reg = tmp_path / "svc.runtime.json"
    assert proc_witness.main(["write", "--file", str(reg), "--service", "svc", "--pid", "5001"]) == 0
    capsys.readouterr()

    # verify: alive -> exit 0, JSON has "process": "alive" and NO "alive" key, text has "process alive".
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["process"] == "alive" and "alive" not in out
    rc = proc_witness.main(["verify", "--file", str(reg)])
    assert rc == 0 and "process alive" in capsys.readouterr().out

    # verify: gone -> exit 1, JSON has "process": "gone" and NO "alive" key, text has "process gone".
    (proc / "5001" / "stat").unlink()
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["process"] == "gone" and "alive" not in out
    rc = proc_witness.main(["verify", "--file", str(reg)])
    assert rc == 1 and "process gone" in capsys.readouterr().out

    # verify: not known (missing file) -> exit 3, JSON has "process": "not known" and NO "alive" key.
    rc = proc_witness.main(["verify", "--file", str(tmp_path / "missing.json"), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3 and out["process"] == "not known" and "alive" not in out
    rc = proc_witness.main(["verify", "--file", str(tmp_path / "missing.json")])
    assert rc == 3 and "process not known" in capsys.readouterr().out

    # verify: corrupt -> exit 2, JSON has "reason": "corrupt", NO "alive" key.
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    rc = proc_witness.main(["verify", "--file", str(corrupt), "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["reason"] == "corrupt" and "alive" not in out

    # pid-cpu: alive -> exit 0; not known (no witness) -> exit 3; gone after sleep -> exit 1; NO "alive" key.
    _write_stat(proc, 5001, _stat_line(5001, "S", 3210, comm="svc (1)"))
    rc = proc_witness.main(["pid-cpu", "--pid", "5001", "--sample-ms", "1", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 0 and out["process"] == "alive" and "alive" not in out
    rc = proc_witness.main(["pid-cpu", "--pid", "5001", "--sample-ms", "1"])
    assert rc == 0 and "process alive" in capsys.readouterr().out

    rc = proc_witness.main(["pid-cpu", "--pid", "9999", "--sample-ms", "1000", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 3 and out["process"] == "not known" and "alive" not in out
    assert out["cpu_pct"] is None and out["rss_bytes"] is None and out["state"] is None

    def vanish_during_sleep(_secs):
        (proc / "5001" / "stat").unlink()

    monkeypatch.setattr(proc_witness.time, "sleep", vanish_during_sleep)
    rc = proc_witness.main(["pid-cpu", "--pid", "5001", "--sample-ms", "1", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["process"] == "gone" and "alive" not in out
    assert out["cpu_pct"] is None and out["rss_bytes"] is None and out["state"] is None
