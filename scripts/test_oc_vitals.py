"""Fixture tests for oc.sh vitals: a fake /proc, fake probes, a real framed UNIX socket for the host's health, and a
fake sudo for the installer. Nothing real is read, probed or installed."""
import gzip
import json
import socket
import struct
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


def health(busy_s, uptime_s, stalls, stall_s, recent=(), pid=10, since=111.0, **load):
    return ({"host_pid": pid, "verbs": {"since": since, "uptime_s": uptime_s},
             "slow_steps": {"busy_s": busy_s, "busy_fraction": busy_s / uptime_s, "stalls": stalls, "stall_s": stall_s,
                            "recent": list(recent)},
             "load": {"loop_lag_ms_max_60s": 250.0, "wal_bytes": 3 * v.MB, "rows_behind_sets": 0, **load},
             "reader": {"queued": 2}}, 150_000, 4.2)


def probes(host=None, windows=None):
    return {"host": (host, None) if host else (None, "timeout (still running after 12 s)"),
            "opencode": ({"answer_ms": 12.0, "pid": 40, "active": 3, "active_error": None}, None),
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
                     probes=probes(health(25.0, 160.0, 10, 2.5, recent, sessions_held=5, sessions_running=4),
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
    assert out["claude_host"]["answer_ms"] is None and out["missing"]["claude_host"].startswith("timeout")
    assert "claude_host.answer_ms" not in out["missing"]
    assert out["missing"]["components.nexus_daemon"].startswith("RuntimeError")
    assert out["sessions"]["claude_host_held"] is None
    assert out["missing"]["sessions.claude_host_held"].startswith("timeout")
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


def test_run_probes_bounds_and_reasons():
    def slow():
        time.sleep(5)

    def broken():
        raise ConnectionRefusedError(111, "Connection refused")

    started = time.monotonic()
    found = v.run_probes({"ok": lambda: 7, "slow": slow, "broken": broken}, overall=0.3)
    assert time.monotonic() - started < 2
    assert found["ok"] == (7, None) and found["slow"][1].startswith("timeout (still running")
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
        found = v.workflowy_read(wait=5, endpoint=endpoint)
        assert found["handshake_ms"] >= 0 and found["read_ms"] >= 0
        assert [m for m, _, _ in seen] == ["initialize", "notifications/initialized", "tools/call", "DELETE"]
        assert seen[0][1] == "Bearer tok" and seen[0][2] is None and seen[2][2] == "s1"
        Daemon.answer_text = "Error: node not found"
        with pytest.raises(RuntimeError, match="node.read answered: Error: node not found"):
            v.workflowy_read(wait=5, endpoint=endpoint)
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
    result, size, elapsed = v.host_health(path, wait=2)
    thread.join()
    server.close()
    assert seen["request"] == {"method": "health", "params": {}, "caller": "oc_vitals"}  # P1 §5.1's label
    assert result == {"host_pid": 5, "load": {}} and size > 0 and elapsed >= 0
    with pytest.raises(OSError):
        v.host_health(tmp_path / "absent.sock", wait=0.5)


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
