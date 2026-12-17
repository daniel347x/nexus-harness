"""Tests for the simple payload-proxy supervisor warm handoff (Unit 3 C1, narrowed by [ap:95BZJ7] item 5)."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROXY_PY = ROOT / "proxy" / "oc_payload_proxy.py"
PROXY_SH = ROOT / "proxy" / "oc_payload_proxy.sh"

_spec = importlib.util.spec_from_file_location("oc_payload_proxy_sup_mod", PROXY_PY)
proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proxy)


def _get_status(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_proxy/status", timeout=5) as resp:
        assert resp.status == 200
        return json.load(resp)


def test_reload_hands_over_to_one_acceptor(tmp_path):
    """After a clean reload, exactly one accepting worker serves on the shared socket and supervisor.json records handed_over."""
    state_dir = tmp_path / "state"
    notifications: list[str] = []
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        invocation_id="inv-handover-1",
        notify=notifications.append,
        entry_resolver=lambda _rel: PROXY_PY,
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        first = control.active
        assert first is not None
        assert control.reload() is True
        second = control.active
        assert second is not None and second.proc.pid != first.proc.pid
        assert first.proc.wait(timeout=10) == 0
        control.reap_drainers()

        record = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))
        assert record["invocation_id"] == "inv-handover-1"
        assert record["reload_seq"] == 1
        assert record["last_reload"]["state"] == "handed_over"
        assert record["last_reload"]["epoch"] == second.epoch
        accepting = [w for w in record["workers"] if w["state"] == "accepting"]
        assert len(accepting) == 1
        assert accepting[0]["witness"]["pid"] == second.proc.pid
        assert isinstance(accepting[0]["witness"]["pid_start"], int)
        assert isinstance(accepting[0]["witness"]["boot_id"], str) and accepting[0]["witness"]["boot_id"]

        for _ in range(5):
            assert _get_status(control.port)["pid"] == second.proc.pid
    finally:
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        for d in control.draining:
            d.proc.terminate()
            d.proc.wait(timeout=5)
        control.close()


def test_successor_dies_before_accepting_predecessor_keeps_accepting(tmp_path):
    """A successor that acks ready then dies before accepting leaves the predecessor serving unchanged."""
    state_dir = tmp_path / "state"
    die_after_ready = tmp_path / "die_after_ready.py"
    die_after_ready.write_text(
        "import argparse, json, os, sys\n"
        "p = argparse.ArgumentParser()\n"
        "p.add_argument('mode')\n"
        "p.add_argument('--listener-fd', type=int)\n"
        "p.add_argument('--cmd-fd', type=int)\n"
        "p.add_argument('--ack-fd', type=int)\n"
        "p.add_argument('--epoch')\n"
        "args, _ = p.parse_known_args()\n"
        "ack = os.fdopen(args.ack_fd, 'w', encoding='utf-8', buffering=1)\n"
        "cmd = os.fdopen(args.cmd_fd, 'r', encoding='utf-8', buffering=1)\n"
        "ack.write(json.dumps({'type': 'ready', 'epoch': args.epoch, 'commit': 'a' * 40}) + '\\n')\n"
        "ack.flush()\n"
        "cmd.readline()\n"
        "sys.exit(9)\n",
        encoding="utf-8",
    )
    entries = iter([PROXY_PY, die_after_ready])
    notifications: list[str] = []
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        invocation_id="inv-die-before-accept",
        notify=notifications.append,
        entry_resolver=lambda _rel: next(entries),
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        pred = control.active
        assert pred is not None
        assert control.reload() is False
        assert control.active is pred
        assert notifications[-1] == "READY=1"
        assert _get_status(control.port)["pid"] == pred.proc.pid

        record = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))
        assert record["last_reload"]["state"] == "not_handed_over"
        assert record["last_reload"]["reason"] == "successor_exited_before_accepting"
        assert [w["witness"]["pid"] for w in record["workers"]] == [pred.proc.pid]
    finally:
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        control.close()


def test_predecessor_closes_listener_before_drain(tmp_path):
    """While draining an in-flight connection, the predecessor has already closed its copy of the listening socket FD."""
    entered = threading.Event()
    release = threading.Event()

    class HoldUpstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            entered.set()
            assert release.wait(10)
            payload = b"ok"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), HoldUpstream)
    upstream.daemon_threads = True
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    origin = f"http://127.0.0.1:{upstream.server_address[1]}"

    state_dir = tmp_path / "state"
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        upstream=origin,
        invocation_id="inv-close-before-drain",
        notify=lambda _msg: None,
        entry_resolver=lambda _rel: PROXY_PY,
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        pred = control.active
        assert pred is not None
        listener_ino = os.fstat(control.listener.fileno()).st_ino
        listener_target = f"socket:[{listener_ino}]"

        def open_targets(pid: int) -> set[str]:
            out = set()
            for fd in (Path(f"/proc/{pid}/fd")).iterdir():
                try:
                    out.add(os.readlink(fd))
                except OSError:
                    pass
            return out

        assert listener_target in open_targets(pred.proc.pid)

        def call_upstream():
            req = urllib.request.Request(
                f"http://127.0.0.1:{control.port}/v1/hold",
                data=b"{}",
                headers={"Content-Type": "application/json", "x-opencode-session-id": "ses_hold"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                assert resp.read() == b"ok"

        t = threading.Thread(target=call_upstream)
        t.start()
        assert entered.wait(10)

        assert control.reload() is True
        succ = control.active
        assert succ is not None
        # Predecessor is still alive draining, yet its listener FD copy is already closed!
        assert pred.proc.poll() is None
        assert listener_target not in open_targets(pred.proc.pid)
        assert listener_target in open_targets(succ.proc.pid)

        release.set()
        t.join(10)
        assert pred.proc.wait(timeout=10) == 0
    finally:
        release.set()
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        for d in control.draining:
            d.proc.terminate()
            d.proc.wait(timeout=5)
        control.close()
        upstream.shutdown()


def test_reload_report_reads_record_only_for_systemds_current_invocation(tmp_path):
    """supervisor.json from another systemd InvocationID is reported record_not_current and never trusted."""
    state_dir = tmp_path / "state"
    proxy.write_supervisor_record(
        state_dir,
        {
            "schema": 1,
            "invocation_id": "old-invocation-id",
            "reload_seq": 2,
            "last_reload": {"seq": 2, "state": "handed_over", "epoch": "epoch-3", "commit": "b" * 40, "reason": None},
            "reloads": {},
            "workers": [
                {
                    "epoch": "epoch-3",
                    "witness": {"pid": 999999, "pid_start": 1, "boot_id": "boot-a"},
                    "commit": "b" * 40,
                    "started_for": "reload:2",
                    "state": "accepting",
                }
            ],
        },
    )
    status, rec = proxy.read_current_supervisor_record(state_dir, current_invocation_id="new-invocation-id")
    assert status == "record_not_current" and rec is None

    rc, report, lines = proxy.evaluate_reload_report(
        invocation_before="new-invocation-id",
        record_before=None,
        reload_returncode=0,
        invocation_after="new-invocation-id",
        state_dir=state_dir,
    )
    assert rc != 0
    assert report["outcome"] == "record_not_current"
    assert any("record_not_current" in line for line in lines)

    # Different invocation before vs after reports cold restart.
    rc_cold, rep_cold, lines_cold = proxy.evaluate_reload_report(
        invocation_before="inv-a",
        record_before={"reload_seq": 1},
        reload_returncode=0,
        invocation_after="inv-b",
        state_dir=state_dir,
    )
    assert rc_cold != 0
    assert rep_cold["outcome"] == "cold_restart"
    assert any("cold restart: admitted streams lost" in line for line in lines_cold)


def test_unit_timers_named_infinity_no_watchdog(tmp_path):
    """oc-payload-proxy.service names TimeoutStartSec=infinity and TimeoutStopSec=infinity with zero WatchdogSec/RuntimeMaxSec."""
    unit_dir = tmp_path / "units"
    done = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--unit-dir", str(unit_dir), "--no-systemctl"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    lines = (unit_dir / "oc-payload-proxy.service").read_text(encoding="utf-8").splitlines()
    assert "Type=notify-reload" in lines
    assert "TimeoutStartSec=infinity" in lines
    assert "TimeoutStopSec=infinity" in lines
    assert not any(line.startswith("WatchdogSec=") for line in lines)
    assert not any(line.startswith("RuntimeMaxSec=") for line in lines)


def test_worker_spawned_through_stable_entry_reports_commit(tmp_path):
    """Supervisor calls stable_entry('proxy/oc_payload_proxy.py') and records the worker's bound commit in supervisor.json."""
    # Stage a synthetic published-snapshot tree with a valid .published-source.json manifest.
    commit = "1234567890abcdef1234567890abcdef12345678"
    tree = "abcdef1234567890abcdef1234567890abcdef12"
    snap = tmp_path / "snapshot"
    (snap / "proxy").mkdir(parents=True)
    for rel in (
        "proxy/oc_payload_proxy.py",
        "proxy/stream_observation.py",
        "proxy/raw_argument_recorder.py",
    ):
        (snap / rel).write_bytes((ROOT / rel).read_bytes())
    os.symlink(ROOT / "scripts", snap / "scripts")
    os.symlink(ROOT / "config", snap / "config")
    (snap / ".published-source.json").write_text(
        json.dumps({
            "schema": 1,
            "repository": "opencode-companion",
            "remote": "origin",
            "branch": "main",
            "commit": commit,
            "tree": tree,
            "root": str(snap.resolve()),
            "checkout": str(ROOT),
            "mode": "published",
        }),
        encoding="utf-8",
    )

    resolved_calls: list[str] = []

    def fake_stable_entry(rel: str) -> Path:
        resolved_calls.append(rel)
        return snap / rel

    state_dir = tmp_path / "state"
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        invocation_id="inv-commit-1",
        notify=lambda _msg: None,
        entry_resolver=fake_stable_entry,
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        assert resolved_calls == ["proxy/oc_payload_proxy.py"]
        record = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))
        assert record["workers"][0]["commit"] == commit

        assert control.reload() is True
        assert resolved_calls == ["proxy/oc_payload_proxy.py", "proxy/oc_payload_proxy.py"]
        record2 = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))
        assert record2["last_reload"]["state"] == "handed_over"
        assert record2["last_reload"]["commit"] == commit
    finally:
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        for d in control.draining:
            d.proc.terminate()
            d.proc.wait(timeout=5)
        control.close()
