"""P1.1 CLI tests for scripts/proc_witness.py rebuilt over I-9 (B3 three-value encoding)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import proc_witness


def _stat_line(pid: int, state: str, start_ticks: int, comm: str = "worker",
               utime: int = 10, stime: int = 20) -> str:
    after = [state] + ["0"] * 10 + [str(utime), str(stime)] + ["0"] * 6 + [str(start_ticks)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(after) + "\n"


def _setup_proc(tmp_path: Path, monkeypatch, boot: str = "boot-pw") -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(f"{boot}\n", encoding="utf-8")
    monkeypatch.setattr(proc_witness, "PROC", proc)
    monkeypatch.setattr(proc_witness, "BOOT_ID_PATH", boot_path)
    return proc, boot_path


def _write_stat(proc: Path, pid: int, text: str) -> Path:
    path = proc / str(pid) / "stat"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_legacy_liveness_helpers_deleted():
    for removed in ("witness_matches", "process_group_alive", "proc_witness",
                    "DEAD_STATES", "boot_id", "read_cpu_counters"):
        assert not hasattr(proc_witness, removed), f"{removed} must be deleted from proc_witness"


def test_write_publishes_complete_registration_atomically(tmp_path, monkeypatch, capsys):
    proc, boot_path = _setup_proc(tmp_path, monkeypatch, "boot-write")
    _write_stat(proc, 4242, _stat_line(4242, "S", 98765, comm="svc (a)"))
    reg = tmp_path / "sub" / "svc.runtime.json"

    rc = proc_witness.main([
        "write", "--file", str(reg), "--service", "oc-demo", "--pid", "4242",
        "--port", "4097", "--commit", "abc123", "--mode", "dev",
    ])
    assert rc == 0
    data = json.loads(reg.read_text(encoding="utf-8"))
    assert data["schema"] == "service-runtime/1"
    assert data["service"] == "oc-demo"
    assert data["pid"] == 4242
    assert data["start_ticks"] == 98765
    assert data["boot_id"] == "boot-write"
    assert data["port"] == 4097
    assert data["commit"] == "abc123"
    assert data["mode"] == "dev"
    assert isinstance(data["started_at"], float)

    # Absent pid, zombie pid, or unreadable boot_id -> exit 1 and writes no file.
    missing_reg = tmp_path / "absent.json"
    assert proc_witness.main(["write", "--file", str(missing_reg), "--service", "x", "--pid", "9999"]) == 1
    assert not missing_reg.exists()
    assert "no live process" in capsys.readouterr().err

    _write_stat(proc, 4243, _stat_line(4243, "Z", 98765))
    zombie_reg = tmp_path / "zombie.json"
    assert proc_witness.main(["write", "--file", str(zombie_reg), "--service", "x", "--pid", "4243"]) == 1
    assert not zombie_reg.exists()

    boot_path.unlink()
    noboot_reg = tmp_path / "noboot.json"
    assert proc_witness.main(["write", "--file", str(noboot_reg), "--service", "x", "--pid", "4242"]) == 1
    assert not noboot_reg.exists()


def test_verify_alive_gone_corrupt_and_not_known(tmp_path, monkeypatch, capsys):
    proc, boot_path = _setup_proc(tmp_path, monkeypatch, "boot-v1")
    _write_stat(proc, 6001, _stat_line(6001, "S", 11111))
    reg = tmp_path / "reg.json"

    def write_reg(payload):
        reg.write_text(json.dumps(payload), encoding="utf-8")

    # Alive -> exit 0 (stray 'alive', 'ok', or 'process' keys in registration cannot leak or overwrite per P1.1.R6)
    write_reg({
        "schema": "service-runtime/1", "service": "s", "pid": 6001, "start_ticks": 11111, "boot_id": "boot-v1",
        "alive": False, "ok": False, "process": "gone",
    })
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 0 and body["ok"] is True and body["process"] == "alive" and "alive" not in body
    assert body["pid"] == 6001 and body["start_ticks"] == 11111

    # Gone: start_ticks mismatch, other boot, zombie, absent stat -> exit 1
    for payload in (
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": 22222, "boot_id": "boot-v1"},
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": 11111, "boot_id": "boot-old"},
        {"schema": "service-runtime/1", "pid": 6999, "start_ticks": 11111, "boot_id": "boot-v1"},
    ):
        write_reg(payload)
        rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
        body = json.loads(capsys.readouterr().out)
        assert rc == 1 and body["ok"] is False and body["process"] == "gone" and "alive" not in body

    _write_stat(proc, 6002, _stat_line(6002, "Z", 11111))
    write_reg({"schema": "service-runtime/1", "pid": 6002, "start_ticks": 11111, "boot_id": "boot-v1"})
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 1 and body["process"] == "gone" and "alive" not in body

    # Corrupt -> exit 2 (malformed JSON, bad UTF-8, wrong schema, non-int/bool pid or start_ticks)
    reg.write_bytes(b"\xff\xfe\xfd")
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 2 and body["reason"] == "corrupt" and body["process"] == "not known" and "alive" not in body
    rc = proc_witness.main(["verify", "--file", str(reg)])
    assert rc == 2 and "corrupt:" in capsys.readouterr().out

    for bad in (
        {"schema": "other/1", "pid": 6001, "start_ticks": 11111, "boot_id": "boot-v1"},
        {"schema": "service-runtime/1", "pid": True, "start_ticks": 11111, "boot_id": "boot-v1"},
        {"schema": "service-runtime/1", "pid": "6001", "start_ticks": 11111, "boot_id": "boot-v1"},
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": "11111", "boot_id": "boot-v1"},
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": False, "boot_id": "boot-v1"},
        ["not", "a", "dict"],
    ):
        write_reg(bad)
        rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
        body = json.loads(capsys.readouterr().out)
        assert rc == 2 and body["reason"] == "corrupt" and "alive" not in body

    # Not known -> exit 3: missing file, non-ENOENT OSError, missing/null/empty boot_id, unreadable kernel boot_id
    rc = proc_witness.main(["verify", "--file", str(tmp_path / "does-not-exist.json"), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 3 and body["process"] == "not known" and body["reason"] == "missing" and "alive" not in body

    dir_path = tmp_path / "a_dir"
    dir_path.mkdir()
    rc = proc_witness.main(["verify", "--file", str(dir_path), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 3 and body["process"] == "not known" and body["reason"] == "unreadable" and "alive" not in body

    for missing_boot in (
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": 11111},
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": 11111, "boot_id": None},
        {"schema": "service-runtime/1", "pid": 6001, "start_ticks": 11111, "boot_id": "  "},
    ):
        write_reg(missing_boot)
        rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
        body = json.loads(capsys.readouterr().out)
        assert rc == 3 and body["process"] == "not known" and "alive" not in body

    write_reg({"schema": "service-runtime/1", "pid": 6001, "start_ticks": 11111, "boot_id": "boot-v1"})
    boot_path.unlink()
    rc = proc_witness.main(["verify", "--file", str(reg), "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 3 and body["process"] == "not known" and "alive" not in body


def test_pid_cpu_three_values_no_sleep_and_no_fabricated_zero(tmp_path, monkeypatch, capsys):
    proc, boot_path = _setup_proc(tmp_path, monkeypatch, "boot-cpu")
    _write_stat(proc, 7001, _stat_line(7001, "R", 4444, utime=100, stime=50))
    (proc / "7001" / "status").write_text("Name:\tworker\nVmRSS:\t4096 kB\n", encoding="utf-8")

    # When capture_witness returns None (absent pid), exit 3 immediately WITHOUT calling time.sleep.
    def fail_if_slept(_secs):
        raise AssertionError("pid-cpu must not sleep when initial capture_witness returns None")

    monkeypatch.setattr(proc_witness.time, "sleep", fail_if_slept)
    rc = proc_witness.main(["pid-cpu", "--pid", "9999", "--sample-ms", "5000", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 3 and body["process"] == "not known" and "alive" not in body
    assert body["cpu_pct"] is None and body["rss_bytes"] is None and body["state"] is None
    rc = proc_witness.main(["pid-cpu", "--pid", "9999", "--sample-ms", "5000"])
    text = capsys.readouterr().out
    assert rc == 3 and "process not known" in text and "cpu ?" in text and "rss ?" in text

    # Alive with valid VmRSS -> exit 0, measured cpu_pct and rss_bytes = 4096 * 1024.
    monkeypatch.setattr(proc_witness.time, "sleep", lambda _s: _write_stat(proc, 7001, _stat_line(7001, "S", 4444, utime=120, stime=60)))
    rc = proc_witness.main(["pid-cpu", "--pid", "7001", "--sample-ms", "10", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 0 and body["process"] == "alive" and "alive" not in body
    assert body["state"] == "S" and body["pid_start"] == 4444 and body["boot_id"] == "boot-cpu"
    assert isinstance(body["cpu_pct"], float) and body["cpu_pct"] >= 0.0
    assert body["rss_bytes"] == 4096 * 1024

    # Alive with missing /proc/<pid>/status -> rss_bytes is None, NEVER fabricated 0.
    (proc / "7001" / "status").unlink()
    rc = proc_witness.main(["pid-cpu", "--pid", "7001", "--sample-ms", "10", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 0 and body["process"] == "alive" and body["rss_bytes"] is None

    # Post-sleep process becomes not known (boot_id disappears during sleep) -> exit 3, cpu_pct/rss_bytes/state None.
    monkeypatch.setattr(proc_witness.time, "sleep", lambda _s: boot_path.unlink())
    rc = proc_witness.main(["pid-cpu", "--pid", "7001", "--sample-ms", "10", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 3 and body["process"] == "not known" and "alive" not in body
    assert body["cpu_pct"] is None and body["rss_bytes"] is None and body["state"] is None

    # Real self pid check on live /proc.
    monkeypatch.undo()
    rc = proc_witness.main(["pid-cpu", "--pid", str(os.getpid()), "--sample-ms", "1", "--json"])
    body = json.loads(capsys.readouterr().out)
    assert rc == 0 and body["process"] == "alive" and "alive" not in body
    assert body["pid"] == os.getpid() and isinstance(body["rss_bytes"], int) and body["rss_bytes"] > 0
