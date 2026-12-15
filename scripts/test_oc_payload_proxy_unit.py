"""Tests for oc-payload-proxy.service unit installer, inherited-listener warm reload, and zero broker socket."""
from __future__ import annotations

import importlib.util
import json
import os
import pwd
import signal
import socket
import subprocess
import sys
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROXY_SH = ROOT / "proxy" / "oc_payload_proxy.sh"
PROXY_PY = ROOT / "proxy" / "oc_payload_proxy.py"

_spec = importlib.util.spec_from_file_location("oc_payload_proxy_unit_mod", PROXY_PY)
proxy = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(proxy)


def _get_status(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/_proxy/status", timeout=5) as resp:
        assert resp.status == 200
        return json.load(resp)


def test_systemd_unit_no_pid_files_ss_or_env_overrides(tmp_path):
    """Installer writes a clean Type=notify-reload system unit with User=/Environment= and zero legacy shell plumbing."""
    unit_dir = tmp_path / "systemd-system"
    done = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--unit-dir", str(unit_dir), "--no-systemctl"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    unit_file = unit_dir / "oc-payload-proxy.service"
    assert unit_file.is_file()
    unit_text = unit_file.read_text(encoding="utf-8")

    pw = pwd.getpwuid(os.getuid())
    assert f"User={pw.pw_name}\n" in unit_text
    assert f"Environment=HOME={pw.pw_dir}\n" in unit_text
    assert "Environment=PATH=" in unit_text
    assert "Type=notify-reload\n" in unit_text
    assert "ReloadSignal=SIGHUP\n" in unit_text
    assert "NotifyAccess=main\n" in unit_text
    assert "KillMode=control-group\n" in unit_text
    assert "Restart=on-failure\n" in unit_text
    assert "TimeoutStartSec=infinity\n" in unit_text
    assert "TimeoutStopSec=infinity\n" in unit_text
    assert "WatchdogSec=" not in unit_text
    assert "RuntimeMaxSec=" not in unit_text
    assert "memory_cap_host.py" in unit_text
    assert "oc_payload_proxy.py supervise" in unit_text

    shell_text = PROXY_SH.read_text(encoding="utf-8")
    for forbidden in (
        "proxy.pid",
        "proxy.draining.pid",
        "proxy.registration.json",
        "proxy.control.lock",
        "OC_PROXY_PORT",
        "OC_PROXY_READY_FILE",
        "XDG_STATE_HOME",
        "listener_inodes",
        "inode_present",
        "live_tasks",
        "collect_before_restart",
        "ss -",
    ):
        assert forbidden not in shell_text, f"forbidden token {forbidden!r} still in oc_payload_proxy.sh"

    # config/native_surface.toml [service.payload-proxy] carries none of the deleted starter overrides.
    sys.path.insert(0, str(ROOT / "scripts"))
    import native_surface
    starter = set(native_surface.service("payload-proxy")["starter"])
    for removed in ("OC_PROXY_READY_FILE", "OC_PROXY_PORT", "OC_PROXY_UPSTREAM", "OC_STREAM_NATIVE_ROOT", "XDG_STATE_HOME"):
        assert removed not in starter


def test_reload_inherited_listener_go_ready_then_drain(tmp_path):
    """SIGHUP warm reload hands over on the same listener inode while an in-flight stream drains cleanly on the predecessor."""
    entered_upstream = threading.Event()
    release_upstream = threading.Event()

    class SlowUpstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        def log_message(self, *args):
            pass
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n:
                self.rfile.read(n)
            entered_upstream.set()
            assert release_upstream.wait(10)
            body = b"data: drained-ok\n\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), SlowUpstream)
    upstream.daemon_threads = True
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    upstream_origin = f"http://127.0.0.1:{upstream.server_address[1]}"

    state_dir = tmp_path / "proxy-state"
    notifications: list[str] = []
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        upstream=upstream_origin,
        invocation_id="inv-reload-1",
        notify=notifications.append,
        entry_resolver=lambda _rel: PROXY_PY,
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        assert notifications == ["READY=1"]
        first_worker = control.active
        assert first_worker is not None
        first_status = _get_status(control.port)
        assert first_status["pid"] == first_worker.proc.pid
        listener_ino = first_status["listener_inode"]

        # Start an in-flight request that blocks at the upstream while reload runs.
        stream_result: list[tuple[int, bytes]] = []
        def run_stream():
            req = urllib.request.Request(
                f"http://127.0.0.1:{control.port}/v1/test",
                data=b"{}",
                headers={"Content-Type": "application/json", "x-opencode-session-id": "ses_drain"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                stream_result.append((resp.status, resp.read()))

        t = threading.Thread(target=run_stream)
        t.start()
        assert entered_upstream.wait(10)

        # Reload: predecessor closes listener copy and enters draining while successor serves new requests on same inode.
        assert control.reload() is True
        assert notifications[-2].startswith("RELOADING=1\nMONOTONIC_USEC=")
        assert notifications[-1] == "READY=1"
        second_worker = control.active
        assert second_worker is not None and second_worker.proc.pid != first_worker.proc.pid
        assert len(control.draining) == 1 and control.draining[0].proc.pid == first_worker.proc.pid

        second_status = _get_status(control.port)
        assert second_status["pid"] == second_worker.proc.pid
        assert second_status["listener_inode"] == listener_ino

        # Release the in-flight request: predecessor finishes streaming and exits 0.
        release_upstream.set()
        t.join(10)
        assert stream_result == [(200, b"data: drained-ok\n\n")]
        assert first_worker.proc.wait(timeout=10) == 0
        control.reap_drainers()
        assert control.draining == []
    finally:
        release_upstream.set()
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        for d in control.draining:
            d.proc.terminate()
            d.proc.wait(timeout=5)
        control.close()
        upstream.shutdown()


def test_reload_failure_keeps_old_acceptor_exits_nonzero(tmp_path):
    """A successor that fails before accepting leaves the predecessor serving, records not_handed_over, and reload exits non-zero."""
    state_dir = tmp_path / "proxy-state"
    failing_worker = tmp_path / "failing_worker.py"
    failing_worker.write_text("import sys\nsys.exit(7)\n", encoding="utf-8")

    entries = iter([PROXY_PY, failing_worker])
    notifications: list[str] = []
    control = proxy._ProxyControl(
        bind="127.0.0.1",
        port=0,
        state_dir=state_dir,
        invocation_id="inv-fail-1",
        notify=notifications.append,
        entry_resolver=lambda _rel: next(entries),
        use_source_entry=False,
    )
    try:
        assert control.start() is True
        pred = control.active
        assert pred is not None
        rec_before = json.loads((state_dir / "supervisor.json").read_text(encoding="utf-8"))

        assert control.reload() is False
        assert notifications[-1] == "READY=1"
        assert control.active is pred
        assert _get_status(control.port)["pid"] == pred.proc.pid

        # Controller reload report must exit non-zero on not_handed_over.
        rc, report, lines = proxy.evaluate_reload_report(
            invocation_before="inv-fail-1",
            record_before=rec_before,
            reload_returncode=0,
            invocation_after="inv-fail-1",
            state_dir=state_dir,
        )
        assert rc != 0
        assert report["outcome"] == "not_handed_over"
        assert any("not_handed_over" in line for line in lines)

        # Also prove oc_payload_proxy.sh reload exits non-zero with a fake systemctl script that triggers the failed reload.
        after_reload_bytes = (state_dir / "supervisor.json").read_bytes()
        after_file = tmp_path / "after-supervisor.json"
        after_file.write_bytes(after_reload_bytes)
        proxy.write_supervisor_record(state_dir, rec_before)
        fake_ctl = tmp_path / "fake_systemctl.sh"
        fake_ctl.write_text(
            "#!/usr/bin/env bash\n"
            "if [ \"$1\" = show ]; then echo 'inv-fail-1'; exit 0; fi\n"
            f"if [ \"$1\" = reload ]; then cp {str(after_file)!r} {str(state_dir / 'supervisor.json')!r}; exit 0; fi\n"
            "exit 0\n",
            encoding="utf-8",
        )
        fake_ctl.chmod(0o755)
        done = subprocess.run(
            ["bash", str(PROXY_SH), "reload", "--state-dir", str(state_dir), "--systemctl", str(fake_ctl)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode != 0
        assert "not_handed_over" in done.stdout
    finally:
        if control.active is not None:
            control.active.proc.terminate()
            control.active.proc.wait(timeout=5)
        control.close()


def test_no_listener_broker_socket():
    """ListenerBroker, receive_listener, and SO_PEERCRED are deleted whole from oc_payload_proxy.py."""
    source = PROXY_PY.read_text(encoding="utf-8")
    assert not hasattr(proxy, "ListenerBroker")
    assert not hasattr(proxy, "receive_listener")
    assert not hasattr(proxy, "listener_address")
    for token in ("ListenerBroker", "receive_listener", "SO_PEERCRED", "features.json", "lifetime_class"):
        assert token not in source
