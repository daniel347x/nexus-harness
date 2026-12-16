"""Fixture tests for oc.sh vitals: a fake /proc, fake probes, a real framed UNIX socket for the host's health, and a
fake sudo for the installer. Nothing real is read, probed or installed."""
import gzip
import json
import socket
import struct
import subprocess
import threading
import time
from datetime import date, timedelta
from pathlib import Path

import pytest

import oc_vitals as v

HZ = 100
PAGE = 4096


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def fake_proc(root, *, cores, total, procs, ctxt=1000, uptime=1000.0, disk=(10, 20, 500)):
    """A /proc with the files the sampler reads. cores/total: tick rows (user nice system idle iowait irq softirq
    steal); procs: [(pid, comm, ppid, ticks, start, rss_pages, threads, argv)]."""
    lines = ["cpu  " + " ".join(map(str, total)) + " 0 0"]
    lines += [f"cpu{i} " + " ".join(map(str, row)) + " 0 0" for i, row in enumerate(cores)]
    lines += [f"ctxt {ctxt}", "procs_running 3", "procs_blocked 1"]
    write(root / "stat", "\n".join(lines) + "\n")
    write(root / "meminfo", "MemTotal: 1048576 kB\nMemFree: 1 kB\nMemAvailable: 524288 kB\nSwapTotal: 2048 kB\n"
                            "SwapFree: 1024 kB\nDirty: 4096 kB\n")
    write(root / "loadavg", "1.50 2.00 2.50 3/400 999\n")
    for name in ("cpu", "io", "memory"):
        write(root / "pressure" / name, "some avg10=1.00 avg60=2.50 avg300=3.00 total=1\n"
                                        "full avg10=0.00 avg60=0.50 avg300=0.00 total=1\n")
    write(root / "self" / "mountinfo", "22 1 8:48 / / rw,relatime - ext4 /dev/sdd rw\n")
    reads, writes, io_ms = disk
    write(root / "diskstats", f"   8      48 sdd 1 0 {reads} 0 1 0 {writes} 0 0 {io_ms} 0\n")
    write(root / "sys" / "fs" / "file-nr", "4321\t0\t99999\n")
    write(root / "uptime", f"{uptime} 0\n")
    for pid, comm, ppid, ticks, start, rss, threads, argv in procs:
        fields = ["S", ppid, 1, 1, 0, -1, 0, 0, 0, 0, 0, ticks, 0, 0, 0, 20, 0, threads, 0, start, 0, rss]
        write(root / str(pid) / "stat", f"{pid} ({comm}) " + " ".join(map(str, fields)) + "\n")
        (root / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        (root / str(pid) / "fd").mkdir(exist_ok=True)
        for fd in range(3):
            (root / str(pid) / "fd" / str(fd)).write_text("")
    return root


HOST_ARGV = ["/usr/bin/python3", "/x/scripts/claude_host.py", "--socket-path", str(v.HOST_SOCKET)]
PROCS = [(10, "python3", 1, 500, 50, 1000, 7, HOST_ARGV),
         (11, "claude-reader", 10, 300, 60, 500, 1, HOST_ARGV),
         (20, "claude", 10, 100, 70, 2000, 9, ["claude"]),
         (21, "claude", 1, 50, 70, 2000, 9, ["claude"]),
         (30, "agy", 1, 10, 80, 3000, 4, ["agy"]),
         (40, "opencode", 1, 700, 40, 4000, 30, ["/home/u/.opencode/bin/opencode", "serve", "--service"]),
         (50, "python3", 1, 200, 45, 800, 10, ["python3", "/r/proxy/oc_payload_proxy.py", "--port", "4097"]),
         (60, "python", 1, 900, 46, 900, 1, ["/v/python", "-X", "utf8", "/r/scripts/oc_engine.py", "run"]),
         (70, "MainThread", 1, 5, 47, 100, 2, ["node", "/home/u/.local/bin/ssh-mcp"]),
         (80, "bash", 1, 1, 48, 10, 1, [])]


def health(busy_s, uptime_s, stalls, stall_s, recent=(), pid=10, since=111.0,
           antigravity=None, fenced=None, **load):
    reader = {"queued": 2}
    if fenced is not None:
        reader["fenced"] = fenced
    payload = {"host_pid": pid, "verbs": {"since": since, "uptime_s": uptime_s},
               "slow_steps": {"busy_s": busy_s, "busy_fraction": busy_s / uptime_s, "stalls": stalls, "stall_s": stall_s,
                              "recent": list(recent)},
               "load": {"loop_lag_ms_max_60s": 250.0, "wal_bytes": 3 * v.MB, **load},
               "reader": reader}
    if antigravity is not None:
        payload["antigravity"] = antigravity
    return (payload, 150_000, 4.2)


def probes(host=None, windows=None, opencode_active=3):
    return {"host": (host, None) if host else (None, "ConnectionRefusedError: host down"),
            "opencode": ({"answer_ms": 12.0, "pid": 40}, None),
            "opencode_active": (opencode_active, None),
            "daemon": ({"control_ms": 2.0, "pid": 999, "active_work": 1, "active_operations": 1,
                        "active_background": 0}, None),
            "workflowy": ({"handshake_ms": 9.0, "read_ms": 1200.0}, None),
            "windows": (windows, None) if windows else (None, "RuntimeError: tasklist did not list the process")}


def test_first_then_second_sample_deltas(tmp_path):
    proc = fake_proc(tmp_path / "p1", cores=[[100, 0, 0, 900, 0, 0, 0, 0], [0, 0, 0, 1000, 0, 0, 0, 0]],
                     total=[100, 0, 0, 1900, 0, 0, 0, 0], procs=PROCS)
    rec, state = v.build({}, now=1000.0, read_t=1000.0, proc=proc,
                         probes=probes(health(10.0, 100.0, 4, 1.0), {"pid": 999, "cpu_s": 50, "at": 1000.0, "ws_mb": 2048}))
    first = v.finish(rec)
    assert first["v"] == 1 and first["interval_s"] is None and first["missing"]["interval_s"] == "first sample"
    assert first["cpu"]["busy_pct"] is None and "no previous sample" in first["missing"]["cpu.busy_pct"]
    assert first["claude_host"]["busy_pct"] is None and first["claude_host"]["loop_lag_max_ms"] == 250.0
    assert first["sessions"]["claude_host_held"] is None and "predates" in first["missing"]["sessions.claude_host_held"]
    assert first["procs"]["claude"]["n"] == 2 and first["procs"]["claude_host"]["n"] == 2   # the core and its Reader
    assert first["procs"]["node"]["n"] == 1 and first["procs"]["python"]["n"] == 2 and first["procs"]["other"]["n"] == 1
    assert first["components"]["claude_host"]["pid"] == 10 and first["components"]["claude_host"]["fds"] == 3
    assert first["components"]["opencode_server"]["pid"] == 40
    assert first["components"]["payload_proxy"]["pid"] == 50 and first["components"]["engine_keeper"]["pid"] == 60
    assert first["components"]["manager_app"]["pid"] is None and first["missing"]["components.manager_app"] == \
        "not running here"
    assert first["sessions"]["claude_host_children"] == 1 and first["sessions"]["opencode_active"] == 3
    assert first["mem"] == {"total_mb": 1024, "available_mb": 512, "swap_total_mb": 2, "swap_used_mb": 1, "dirty_mb": 4}
    assert first["psi"]["io_full_pct"] == 0.5 and "cpu_full_pct" not in first["psi"]
    assert first["files"]["open"] == 4321 and first["disk"]["device"] == "sdd"

    later = [(pid, comm, ppid, ticks + (600 if pid == 10 else 100), start, rss, threads, argv)
             for pid, comm, ppid, ticks, start, rss, threads, argv in PROCS]
    later.append((90, "python3", 1, 300, 1000 * HZ + 50, 10, 1, ["python3", "x.py"]))   # started since
    proc = fake_proc(tmp_path / "p2", cores=[[1100, 0, 0, 900, 0, 0, 0, 0], [0, 0, 0, 2000, 0, 0, 0, 0]],
                     total=[1100, 0, 0, 2900, 0, 0, 0, 0], procs=later, ctxt=7000, uptime=1060.0,
                     disk=(2058, 20, 30500))
    recent = [{"at": 1001.0, "ms": 75.0}, {"at": 1050.0, "ms": 340.0}, {"at": 990.0, "ms": 999.0}]
    rec, _ = v.build(state, now=1060.0, read_t=1060.0, proc=proc, slot=30,
                     probes=probes(health(
                         25.0, 160.0, 10, 2.5, recent,
                         antigravity={"observer": {"worker": "running", "loop_ms_max": 11.5, "frame_bytes_max": 300_000,
                                                   "frame_puts_max": 40, "oversize_units": 0, "oversize": [],
                                                   "failing": 0, "oldest_failing_s": None, "tick_error": None,
                                                   "last_error": None}},
                         fenced={"count": 0, "peak": 4, "oldest_age_s": None},
                         sessions_held=5, sessions_running=4),
                                   {"pid": 999, "cpu_s": 80, "at": 1060.0, "ws_mb": 2048}))
    second = v.finish(rec)
    assert second["interval_s"] == 60.0
    assert second["cpu"]["busy_pct"] == 50.0 and second["cpu"]["busiest_core_pct"] == 100.0
    assert second["cpu"]["cores_busy_90"] == 1 and second["cpu"]["ctxt_per_s"] == 100.0
    assert second["disk"]["read_mb_s"] == round(2048 * 512 / v.MB / 60, 2) and second["disk"]["busy_pct"] == 50.0
    assert second["claude_host"]["busy_pct"] == 25.0 and second["claude_host"]["stalls"] == 6
    assert second["claude_host"]["stall_s"] == 1.5 and second["claude_host"]["worst_step_ms"] == 340.0
    assert second["components"]["claude_host"]["cpu_pct"] == 10.0   # 600 ticks at 100 Hz: 6 CPU-s in 60 s
    assert second["procs"]["python"]["cpu_pct"] == pytest.approx(100 * 100 / HZ / 60 * 2 + 100 * 300 / HZ / 60, abs=0.1)
    assert second["components"]["nexus_daemon"]["cpu_pct"] == 50.0
    assert second["sessions"]["claude_host_held"] == 5 and second["sessions"]["claude_host_running"] == 4
    assert second["sampler"]["start_lag_ms"] == 10_000   # (1060 - 30) % 60: ten seconds after its :30 slot
    assert set(second["missing"]) == {"components.manager_app", "sampler.source"}


def test_failed_sources_and_a_host_restart(tmp_path):
    proc = fake_proc(tmp_path / "p", cores=[[1, 0, 0, 1, 0, 0, 0, 0]], total=[1, 0, 0, 1, 0, 0, 0, 0], procs=PROCS)
    _, state = v.build({}, now=1000.0, read_t=1000.0, proc=proc, probes=probes(health(1.0, 10.0, 0, 0.0)))
    rec, _ = v.build(state, now=1060.0, read_t=1060.0, proc=proc, probes=probes())
    out = v.finish(rec)
    assert out["claude_host"]["answer_ms"] is None and out["missing"]["claude_host"].startswith("ConnectionRefusedError")
    assert "claude_host.answer_ms" not in out["missing"]
    assert out["missing"]["components.nexus_daemon"].startswith("RuntimeError")
    assert out["sessions"]["claude_host_held"] is None
    assert out["missing"]["sessions.claude_host_held"].startswith("ConnectionRefusedError")
    assert any("claude_host" in reason for reason in v.slow_reasons(out))
    rec, _ = v.build(state, now=1060.0, read_t=1060.0, proc=proc, probes=probes(health(1.0, 5.0, 0, 0.0, since=222.0)))
    out = v.finish(rec)
    assert out["claude_host"]["busy_pct"] is None
    assert out["missing"]["claude_host.busy_pct"] == "the host restarted since the previous sample"
    assert not any("restarted" in reason for reason in v.slow_reasons(out))


def test_kind_and_shares():
    assert v.kind_of("claude", "") == "claude" and v.kind_of("MainThread", "/x/claude") == "claude"
    assert v.kind_of("claude-rq-0", "python3") == "claude_host" and v.kind_of("MainThread", "node") == "node"
    assert v.kind_of("python3", "") == "python" and v.kind_of("agy", "") == "agy" and v.kind_of("sh", "") == "other"
    assert v.shares([0] * 8, [50, 0, 0, 40, 10, 0, 0, 0]) == (50.0, 10.0, 0.0)
    assert v.shares([1] * 8, [1] * 8) is None


def test_run_probes_joins_threads_and_records_reasons():
    def broken():
        raise ConnectionRefusedError(111, "Connection refused")

    found = v.run_probes({"ok": lambda: 7, "broken": broken})
    assert found["ok"] == (7, None)
    assert found["broken"][0] is None and found["broken"][1].startswith("ConnectionRefusedError")
    assert v._why(RuntimeError("Bearer abc123 refused")) == "RuntimeError: Bearer … refused"


def test_workflowy_read_is_one_bounded_mcp_session():
    """A fake daemon speaking Streamable HTTP: JSON for initialize, 202 for the notification, SSE for the tool call."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    seen = []

    class Daemon(BaseHTTPRequestHandler):
        answer_text = "[name: not editable] #opc-basic\n"

        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((body["method"], self.headers.get("Authorization"), self.headers.get("Mcp-Session-Id")))
            if "id" not in body:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if body["method"] == "initialize":
                payload, kind = json.dumps({"jsonrpc": "2.0", "id": body["id"],
                                            "result": {"protocolVersion": "2025-03-26"}}), "application/json"
            else:
                assert body["params"] == {"name": "node", "arguments": {
                    "verb": "read", "params": {"node_handle": v.WORKFLOWY_PROBE_NODE, "max_lines": 5}}}
                result = {"content": [{"type": "text", "text": Daemon.answer_text}]}
                payload = ("event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result})
                           + "\n\n")
                kind = "text/event-stream"
            data = payload.encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Mcp-Session-Id", "s1")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self):
            seen.append(("DELETE", None, self.headers.get("Mcp-Session-Id")))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Daemon)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    endpoint = lambda: (f"http://127.0.0.1:{server.server_port}/mcp", "tok")  # noqa: E731
    try:
        found = v.workflowy_read(endpoint=endpoint)
        assert found["handshake_ms"] >= 0 and found["read_ms"] >= 0
        assert [m for m, _, _ in seen] == ["initialize", "notifications/initialized", "tools/call", "DELETE"]
        assert seen[0][1] == "Bearer tok" and seen[0][2] is None and seen[2][2] == "s1"
        Daemon.answer_text = "Error: node not found"
        with pytest.raises(RuntimeError, match="node.read answered: Error: node not found"):
            v.workflowy_read(endpoint=endpoint)
    finally:
        server.shutdown()


def test_host_health_speaks_the_framed_protocol(tmp_path):
    path = tmp_path / "h.sock"
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(path))
    server.listen(1)
    seen = {}

    def answer():
        conn, _ = server.accept()
        with conn:
            length = struct.unpack("!Q", conn.recv(8))[0]
            seen["request"] = json.loads(conn.recv(length))
            body = json.dumps({"ok": True, "result": {"host_pid": 5, "load": {}}}).encode()
            conn.sendall(struct.pack("!Q", len(body)) + body)

    thread = threading.Thread(target=answer)
    thread.start()
    result, size, elapsed = v.host_health(path)
    thread.join()
    server.close()
    assert seen["request"] == {"method": "health", "params": {}, "caller": "oc_vitals"}  # P1 §5.1's label
    assert result == {"host_pid": 5, "load": {}} and size > 0 and elapsed >= 0
    with pytest.raises(OSError):
        v.host_health(tmp_path / "absent.sock")


def test_windows_process_parses_tasklist():
    class Done:
        returncode = 0
        stdout = '"python.exe","33456","Console","1","9,761,680 K","Unknown","PC\\dan","1:02:03","N/A"\r\n'.encode()

    found = v.windows_process(33456, run=lambda *a, **k: Done())
    assert found["cpu_s"] == 3723 and found["ws_mb"] == pytest.approx(9_761_680 / 1024)
    Done.stdout = b"INFO: No tasks are running which match the specified criteria."
    with pytest.raises(RuntimeError):
        v.windows_process(33456, run=lambda *a, **k: Done())


def test_housekeeping_gzips_closed_days_and_keeps_retention(tmp_path):
    today = date(2026, 12, 6)
    for day in (today, today - timedelta(days=1), today - timedelta(days=200)):
        v.day_file(day, tmp_path).write_text(json.dumps({"t": 1}) + "\n")
    (tmp_path / "state.json").write_text("{}")
    done = v.housekeep(today, tmp_path, retain=120)
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ["2026-12-05.jsonl.gz", "2026-12-06.jsonl", "state.json"]
    assert "removed 2026-05-20.jsonl.gz" in done
    with gzip.open(tmp_path / "2026-12-05.jsonl.gz", "rt") as stream:
        assert json.loads(stream.read()) == {"t": 1}


def test_reader_windows_slow_and_hourly(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(v, "LOG_DIR", tmp_path)
    base = 1_796_580_000.0   # 2026-12-06 UTC
    quiet = {"t": base, "cpu": {"busy_pct": 5.0}, "claude_host": {"answer_ms": 4.0, "loop_lag_max_ms": 30.0,
             "busy_pct": 10.0}, "workflowy": {"read_ms": 1100.0}, "mem": {"available_mb": 900, "total_mb": 1000},
             "missing": {"cpu.busy_pct": "no previous sample within the hour"}}
    slow = {**quiet, "t": base + 60, "claude_host": {"answer_ms": 4.0, "loop_lag_max_ms": 2500.0, "busy_pct": 70.0},
            "missing": {"workflowy": "timeout (still running after 12 s)"}}
    day = v.day_file(date(2026, 12, 6), tmp_path)
    day.write_text(json.dumps(quiet) + "\n" + json.dumps(slow) + "\n{torn")
    older = {**quiet, "t": base - 86400}
    with gzip.open(v.day_file(date(2026, 12, 5), tmp_path).with_suffix(".jsonl.gz"), "wt") as stream:
        stream.write(json.dumps(older) + "\n")
    assert [r["t"] for r in v.load(base - 90000, base + 120, tmp_path)] == [base - 86400, base, base + 60]
    assert v.slow_reasons(quiet) == []
    assert v.slow_reasons(slow) == ["host loop lag 2500", "host busy 70",
                                    "workflowy: timeout (still running after 12 s)"]
    rows = v.hourly(v.load(base, base + 120, tmp_path), utc=True)
    assert rows[0]["samples"] == 2 and rows[0]["slow_minutes"] == 1
    assert rows[0]["claude_host.loop_lag_max_ms"]["worst"] == 2500.0
    assert rows[0]["mem.available_mb"]["worst"] == 900
    monkeypatch.setattr(v.time, "time", lambda: base + 120)
    assert v.main(["--since", "5m", "--slow", "--utc"]) == 0
    printed = capsys.readouterr().out
    assert "host loop lag 2500" in printed and printed.count("12-06 ") == 1
    assert v.main(["--since", "5m", "--json"]) == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 2
    assert v.parse_when("2h", 10_000.0) == 2_800.0


def test_default_vitals_summarizes_and_shows_slow_plus_tail_and_all(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(v, "LOG_DIR", tmp_path)
    base = 1_796_580_000.0   # 2026-12-06 UTC
    records = []
    for i in range(60):
        rec = {
            "t": base + i * 60,
            "cpu": {"busy_pct": 4.0 + (i % 3), "busiest_core_pct": 50.0, "load1": 12.0},
            "mem": {"available_mb": 170 * 1024, "total_mb": 200 * 1024},
            "claude_host": {"answer_ms": 15.0, "loop_lag_max_ms": 200.0, "busy_pct": 25.0},
            "workflowy": {"read_ms": 1100.0, "control_ms": 3.0},
            "opencode": {"answer_ms": 14.0},
            "procs": {"claude": {"n": 100}, "agy": {"n": 20}, "python": {"n": 80}},
            "components": {"nexus_daemon": {"cpu_pct": 10.0, "ws_mb": 8 * 1024}},
            "missing": {},
        }
        if i in (10, 25):
            rec["claude_host"]["busy_pct"] = 65.0
        records.append(rec)
    v.day_file(date(2026, 12, 6), tmp_path).write_text("\n".join(json.dumps(r) for r in records) + "\n")
    monkeypatch.setattr(v.time, "time", lambda: base + 60 * 60)

    # Default: summary + 2 slow minutes + last 5 minutes = 7 table rows, +53 omitted nominal minutes.
    assert v.main(["--since", "2h", "--utc"]) == 0
    out = capsys.readouterr().out
    assert "Vitals · 60 samples · 2 slow/failed" in out
    assert "Summary (min/p50/max):" in out
    assert "host busy 65" in out
    assert "+53 more nominal minutes · --all" in out
    assert "host = Claude host health answer" not in out
    data_rows = [ln for ln in out.splitlines() if ln.startswith("12-06 ")]
    assert len(data_rows) == 7

    # --all: every minute in the window, no cap line.
    assert v.main(["--since", "2h", "--utc", "--all"]) == 0
    full = capsys.readouterr().out
    assert "+53" not in full and "--all" not in full
    assert len([ln for ln in full.splitlines() if ln.startswith("12-06 ")]) == 60

    # Quiet window: no slow minutes -> only summary + last 5 minutes + cap line (no why column).
    quiet = [{**r, "claude_host": {**r["claude_host"], "busy_pct": 20.0}} for r in records]
    v.day_file(date(2026, 12, 6), tmp_path).write_text("\n".join(json.dumps(r) for r in quiet) + "\n")
    assert v.main(["--since", "2h", "--utc"]) == 0
    q_out = capsys.readouterr().out
    assert "0 slow/failed" in q_out and "   why" not in q_out
    assert "+55 more nominal minutes · --all" in q_out
    assert len([ln for ln in q_out.splitlines() if ln.startswith("12-06 ")]) == 5


def test_install_renders_units_and_rewrites_only_changes(tmp_path, monkeypatch):
    calls = []

    def fake(*command, input_text=None):
        calls.append(command)
        if command[0] == "tee":
            Path(command[1]).write_text(input_text)
        return ""

    monkeypatch.setattr(v.os, "geteuid", lambda: 1000)
    assert v.install(tmp_path, run=fake, out=lambda *_: None) == 0
    service = (tmp_path / "oc-vitals.service").read_text()
    timer = (tmp_path / "oc-vitals.timer").read_text()
    assert "@" not in service.replace("@beacon", "") and 'vitals --sample --slot 30' in service
    assert "Environment=PYTHONDONTWRITEBYTECODE" not in service   # cached bytecode keeps each minute cheap
    assert f"OnCalendar=*-*-* *:*:{v.SLOT_SECOND}" in timer
    assert ("systemctl", "enable", "--now", "oc-vitals.timer") in calls
    calls.clear()
    v.install(tmp_path, run=fake, out=lambda *_: None)
    assert not any(command[0] == "tee" for command in calls)
    v.uninstall(tmp_path, run=lambda *c, **k: (Path(c[-1]).unlink() if c[0] == "rm" else ""), out=lambda *_: None)
    assert not (tmp_path / "oc-vitals.timer").exists()


def test_vitals_x12_registry_derives_user_manager_and_refuses_bad_registry(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(v.Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setattr(v, "LOG_DIR", tmp_path / "vitals-logs")

    user_reg = tmp_path / "vitals-user.toml"
    user_reg.write_text(
        '[[units]]\nunit = "oc-vitals.service"\nowner_unit = "unit9"\n'
        'manager = "user"\nclass = "timer_job"\ntimer = "oc-vitals.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )

    calls = []

    def fake_subprocess(argv, *, input=None, capture_output=False, text=False, **kwargs):
        assert "timeout" not in kwargs
        calls.append(tuple(argv))
        if argv[0] == "tee":
            Path(argv[1]).write_text(input or "", encoding="utf-8")
        elif argv[0] == "rm":
            Path(argv[-1]).unlink(missing_ok=True)
        elif argv[:3] == ["systemctl", "--user", "is-enabled"]:
            return subprocess.CompletedProcess(argv, 0, "enabled\n", "")
        elif argv[:3] == ["systemctl", "--user", "is-active"]:
            return subprocess.CompletedProcess(argv, 0, "active\n", "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(v.subprocess, "run", fake_subprocess)

    # Synthetic manager=user installs into ~/.config/systemd/user with zero sudo and systemctl --user.
    assert v.install(out=lambda *_: None, registry_path=user_reg) == 0
    user_dir = fake_home / ".config" / "systemd" / "user"
    assert (user_dir / "oc-vitals.service").is_file() and (user_dir / "oc-vitals.timer").is_file()
    assert all(c[0] != "sudo" for c in calls)
    assert ("systemctl", "--user", "daemon-reload") in calls
    assert ("systemctl", "--user", "enable", "--now", "oc-vitals.timer") in calls

    calls.clear()
    v.status(out=lambda *_: None, registry_path=user_reg)
    assert ("systemctl", "--user", "is-enabled", "oc-vitals.timer") in calls
    assert ("systemctl", "--user", "is-active", "oc-vitals.timer") in calls

    calls.clear()
    assert v.uninstall(out=lambda *_: None, registry_path=user_reg) == 0
    assert ("systemctl", "--user", "disable", "--now", "oc-vitals.timer") in calls
    assert ("systemctl", "--user", "daemon-reload") in calls
    assert not (user_dir / "oc-vitals.timer").exists()

    # Missing timer row, unreadable registry, and target-path mismatch refuse fail-closed.
    calls.clear()
    missing_reg = tmp_path / "vitals-missing.toml"
    missing_reg.write_text(
        '[[units]]\nunit = "oc-other.service"\nowner_unit = "unit9"\n'
        'manager = "system"\nclass = "timer_job"\ntimer = "oc-other.timer"\nhalt_class = "pause"\n',
        encoding="utf-8",
    )
    out_dir = tmp_path / "never-written"
    with pytest.raises(ValueError, match="timer_not_in_registry"):
        v.install(out_dir, out=lambda *_: None, registry_path=missing_reg)
    with pytest.raises(OSError):
        v.status(out_dir, out=lambda *_: None, registry_path=tmp_path / "absent.toml")
    assert not out_dir.exists() and calls == []

    bad_dir = tmp_path / "systemd" / "user"
    bad_dir.mkdir(parents=True)

    def write_only(*command, input_text=None):
        calls.append(command)
        if command[0] == "tee":
            Path(command[1]).write_text(input_text or "", encoding="utf-8")
        return ""

    with pytest.raises(ValueError, match="timer_path_manager_mismatch"):
        v.install(bad_dir, run=write_only, out=lambda *_: None)
    assert not any(c[0] == "systemctl" for c in calls)


def test_claude_host_24h_capture_records_slow_steps_observer_and_fenced(tmp_path):
    """P1 §8 / R8 / P2 §8 minute capture from the single read-only health payload (lifecycle & rows_behind_sets removed)."""
    proc = fake_proc(tmp_path / "p", cores=[[100, 0, 0, 900, 0, 0, 0, 0]], total=[100, 0, 0, 900, 0, 0, 0, 0], procs=PROCS)
    recent = [
        {"at": 990.0, "ms": 500.0, "step": "Host.connection", "operation": "antigravity.card", "caller": "old"},
        {"at": 1010.0, "ms": 88.4, "step": "Host.connection", "operation": "antigravity.(other)", "caller": "hook"},
        {"at": 1045.5, "ms": 212.7, "step": "Host.connection", "operation": "antigravity.state", "caller": "oc_seat"},
    ]
    oversize_entry = {"execution_id": "agy-1234", "puts": 1, "bytes": 2_200_000, "at": 1040.0, "extra": "ignored"}
    full_health = health(
        20.0, 100.0, 3, 0.5, recent,
        antigravity={
            "observer": {
                "worker": "running",
                "loop_ms_max": 46.769,
                "frame_bytes_max": 842_763,
                "frame_puts_max": 55,
                "oversize_units": 1,
                "oversize": [oversize_entry],
                "failing": 2,
                "oldest_failing_s": 4120.5,
                "tick_error": "RuntimeError: transient",
                "last_error": "malformed line",
            },
        },
        fenced={"count": 2, "peak": 7, "oldest_age_s": 0.142, "oldest_age_ms": 142.0},
        sessions_held=10,
        sessions_running=8,
    )
    first_health = health(10.0, 40.0, 1, 0.2, [], sessions_held=10, sessions_running=8)
    _, state = v.build({}, now=1000.0, read_t=1000.0, proc=proc, probes=probes(first_health))
    rec, _ = v.build(state, now=1060.0, read_t=1060.0, proc=proc,
                     probes=probes(full_health, {"pid": 999, "cpu_s": 10, "at": 1060.0, "ws_mb": 1024}))
    out = v.finish(rec)
    ch = out["claude_host"]

    assert ch["worst_step_ms"] == 212.7
    assert ch["slow_steps"] == {
        "worst_ms": 212.7,
        "worst_step": "Host.connection",
        "worst_operation": "antigravity.state",
        "worst_caller": "oc_seat",
        "stored_neon_reads": 1,
        "recent": [
            {"at": 1010.0, "ms": 88.4, "step": "Host.connection", "operation": "antigravity.(other)", "caller": "hook"},
            {"at": 1045.5, "ms": 212.7, "step": "Host.connection", "operation": "antigravity.state", "caller": "oc_seat"},
        ],
    }
    assert ch["observer"] == {
        "worker": "running",
        "loop_ms_max": 46.769,
        "frame_bytes_max": 842_763,
        "frame_puts_max": 55,
        "oversize_units": 1,
        "oversize": [{"execution_id": "agy-1234", "puts": 1, "bytes": 2_200_000, "at": 1040.0}],
        "failing": 2,
        "oldest_failing_s": 4120.5,
        "failing_over_1h": True,
        "tick_error": "RuntimeError: transient",
        "last_error": "malformed line",
    }
    assert ch["reader_fenced"] == {"count": 2, "peak": 7, "oldest_age_s": 0.142}
    assert "lifecycle" not in ch
    assert "rows_behind_sets" not in ch
    assert not any(key.startswith("claude_host") for key in out["missing"])
    # Backwards compatibility: existing readers still format the extended record cleanly.
    assert v.line(out, utc=True).startswith("01-01 ")
    assert v.summary_lines([out], 0, utc=True)[0].startswith("Vitals · 1 samples")
    assert v.hourly([out], utc=True)[0]["samples"] == 1


def test_claude_host_24h_capture_tolerates_missing_and_partial_subdicts(tmp_path):
    """Older hosts, partial sub-dicts, and down hosts never crash or raise spurious --slow alerts."""
    proc = fake_proc(tmp_path / "p", cores=[[1, 0, 0, 1, 0, 0, 0, 0]], total=[1, 0, 0, 1, 0, 0, 0, 0], procs=PROCS)

    # 1. Host unreachable -> all 3 sub-dict keys are None under the single claude_host missing entry.
    rec, _ = v.build({}, now=1000.0, read_t=1000.0, proc=proc, probes=probes())
    down = v.finish(rec)
    for key in ("slow_steps", "observer", "reader_fenced"):
        assert down["claude_host"][key] is None
        assert f"claude_host.{key}" not in down["missing"]
    assert "claude_host" in down["missing"]

    # 2. Older host without observer or reader.fenced -> None with benign 'predates' reasons.
    rec, _ = v.build({}, now=1000.0, read_t=1000.0, proc=proc,
                     probes=probes(health(1.0, 10.0, 0, 0.0), {"pid": 999, "cpu_s": 1, "at": 1000.0, "ws_mb": 512}))
    older = v.finish(rec)
    assert older["claude_host"]["slow_steps"] == {
        "worst_ms": 0.0, "worst_step": None, "worst_operation": None, "worst_caller": None,
        "stored_neon_reads": 0, "recent": [],
    }
    for key in ("observer", "reader_fenced"):
        assert older["claude_host"][key] is None
        assert "predates" in older["missing"][f"claude_host.{key}"]
    assert v.slow_reasons(older) == []

    # 3. Partial / odd-shaped sub-dicts never crash and keep present values cleanly.
    partial_health = (
        {
            "host_pid": 10,
            "verbs": {"since": 111.0, "uptime_s": 20.0},
            "slow_steps": {"busy_s": 1.0, "busy_fraction": 0.05, "stalls": 1, "stall_s": 0.1,
                           "recent": ["not-a-dict", {"at": 1050.0}, {"at": 1055.0, "ms": 62.5}]},
            "load": {"loop_lag_ms_max_60s": 10.0, "wal_bytes": v.MB},
            "reader": {"queued": 0, "fenced": {"count": 1}},
            "antigravity": {"observer": {"worker": "starting", "oversize": "bad"}},
        },
        10_000,
        2.0,
    )
    rec, _ = v.build({}, now=1060.0, read_t=1060.0, proc=proc,
                     probes=probes(partial_health, {"pid": 999, "cpu_s": 1, "at": 1060.0, "ws_mb": 512}))
    partial = v.finish(rec)
    assert partial["claude_host"]["slow_steps"]["worst_ms"] == 62.5
    assert partial["claude_host"]["slow_steps"]["stored_neon_reads"] == 0
    assert partial["claude_host"]["observer"]["worker"] == "starting"
    assert partial["claude_host"]["observer"]["oversize"] == []
    assert partial["claude_host"]["observer"]["failing_over_1h"] is False
    assert partial["claude_host"]["reader_fenced"] == {"count": 1, "peak": None, "oldest_age_s": None}
