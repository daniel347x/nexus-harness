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


def _sudo_env(tmp_path: Path) -> tuple[dict[str, str], Path]:
    """PATH with a recording `sudo` stub first: it logs its argv, drops `-n` and execs the rest (never real root)."""
    bin_dir = tmp_path / "sudo-bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "sudo.log"
    stub = bin_dir / "sudo"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(log)!r}\n"
        "[ \"$1\" = -n ] || exit 64\n"
        "shift\n"
        "exec \"$@\"\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)
    return {**os.environ, "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"}, log


def _sudo_calls(log: Path) -> list[str]:
    return log.read_text(encoding="utf-8").splitlines() if log.exists() else []


def test_systemctl_acts_run_through_sudo_n_reads_stay_unprivileged(tmp_path):
    """reload, start, stop and restart reach systemctl through `sudo -n` ([ap:KHJSJP]); show and status do not."""
    env, log = _sudo_env(tmp_path)
    ctl_log = tmp_path / "ctl.log"
    fake_ctl = tmp_path / "systemctl"
    fake_ctl.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(ctl_log)!r}\n"
        "case \"$1\" in show) printf 'fixture-invocation\\n' ;; esac\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_ctl.chmod(0o755)
    for verb in ("start", "stop", "restart"):
        done = subprocess.run(
            ["bash", str(PROXY_SH), verb, "--systemctl", str(fake_ctl)],
            capture_output=True, text=True, check=False, env=env,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    subprocess.run(
        ["bash", str(PROXY_SH), "reload", "--state-dir", str(tmp_path / "state"), "--systemctl", str(fake_ctl)],
        capture_output=True, text=True, check=False, env=env,
    )
    subprocess.run(
        ["bash", str(PROXY_SH), "status", "--state-dir", str(tmp_path / "state"), "--systemctl", str(fake_ctl)],
        capture_output=True, text=True, check=False, env=env,
    )
    assert _sudo_calls(log) == [
        f"-n {fake_ctl} {verb} oc-payload-proxy.service" for verb in ("start", "stop", "restart", "reload")
    ]
    ctl_calls = ctl_log.read_text(encoding="utf-8").splitlines()
    assert [c for c in ctl_calls if c.split()[0] in ("start", "stop", "restart", "reload")] == [
        f"{verb} oc-payload-proxy.service" for verb in ("start", "stop", "restart", "reload")
    ]
    assert any(c.startswith("show ") for c in ctl_calls) and any(c.startswith("status ") for c in ctl_calls)


def _install_tee_chmod_stubs(bin_dir: Path, target: str, staged_unit: Path) -> None:
    """Stub `tee` and `chmod` behind `_sudo_env`'s `sudo` stub so install tests never touch `/etc`."""
    fake_tee = bin_dir / "tee"
    fake_tee.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"[ \"$#\" -eq 1 ] && [ \"$1\" = {target!r} ] || exit 65\n"
        "umask 077\n"
        f"PATH=/usr/bin:/bin tee {str(staged_unit)!r}\n",
        encoding="utf-8",
    )
    fake_tee.chmod(0o755)

    fake_chmod = bin_dir / "chmod"
    fake_chmod.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        f"[ \"$#\" -eq 2 ] && [ \"$2\" = {target!r} ] || exit 66\n"
        f"PATH=/usr/bin:/bin chmod \"$1\" {str(staged_unit)!r}\n",
        encoding="utf-8",
    )
    fake_chmod.chmod(0o755)


def test_default_install_writes_and_enables_through_sudo_n_as_calling_user(tmp_path):
    """Default `install` renders the calling user's fields and writes 0644 + runs systemctl through `sudo -n` ([ap:KHJSJP] item 2)."""
    env, sudo_log = _sudo_env(tmp_path)
    target = "/etc/systemd/system/oc-payload-proxy.service"
    staged_unit = tmp_path / "installed-unit.service"
    _install_tee_chmod_stubs(tmp_path / "sudo-bin", target, staged_unit)

    ctl_log = tmp_path / "ctl.log"
    fake_ctl = tmp_path / "systemctl"
    fake_ctl.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(ctl_log)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_ctl.chmod(0o755)

    done = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--systemctl", str(fake_ctl)],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout == f"installed {target}\n"
    assert _sudo_calls(sudo_log) == [
        f"-n tee {target}",
        f"-n chmod 0644 {target}",
        f"-n {fake_ctl} daemon-reload",
        f"-n {fake_ctl} enable oc-payload-proxy.service",
    ]
    assert ctl_log.read_text(encoding="utf-8").splitlines() == [
        "daemon-reload",
        "enable oc-payload-proxy.service",
    ]
    assert staged_unit.is_file()
    assert (staged_unit.stat().st_mode & 0o777) == 0o644

    unit_text = staged_unit.read_text(encoding="utf-8")
    pw = pwd.getpwuid(os.getuid())
    assert f"User={pw.pw_name}\n" in unit_text
    assert f"Environment=HOME={pw.pw_dir}\n" in unit_text
    assert "Environment=PATH=" in unit_text
    assert "ExecStart=/usr/bin/python3 " in unit_text
    assert "memory_cap_host.py" in unit_text
    assert "oc_payload_proxy.py supervise" in unit_text
    assert "WantedBy=multi-user.target\n" in unit_text


def test_install_unit_dir_and_no_systemctl_preserve_ordinary_write_and_flag_behavior(tmp_path):
    """`--unit-dir` stays an ordinary write by the calling user (no sudo for the file), and `--no-systemctl` skips systemctl."""
    case1 = tmp_path / "case1"
    case1.mkdir()
    env1, sudo_log1 = _sudo_env(case1)
    unit_dir1 = case1 / "custom-units"
    done1 = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--unit-dir", str(unit_dir1), "--no-systemctl"],
        capture_output=True,
        text=True,
        check=False,
        env=env1,
    )
    assert done1.returncode == 0, done1.stdout + done1.stderr
    assert _sudo_calls(sudo_log1) == []
    assert (unit_dir1 / "oc-payload-proxy.service").is_file()

    case2 = tmp_path / "case2"
    case2.mkdir()
    env2, sudo_log2 = _sudo_env(case2)
    unit_dir2 = case2 / "custom-units"
    ctl_log2 = case2 / "ctl.log"
    fake_ctl2 = case2 / "systemctl"
    fake_ctl2.write_text(
        "#!/usr/bin/env bash\n"
        f"printf '%s\\n' \"$*\" >> {str(ctl_log2)!r}\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake_ctl2.chmod(0o755)
    done2 = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--unit-dir", str(unit_dir2), "--systemctl", str(fake_ctl2)],
        capture_output=True,
        text=True,
        check=False,
        env=env2,
    )
    assert done2.returncode == 0, done2.stdout + done2.stderr
    assert (unit_dir2 / "oc-payload-proxy.service").is_file()
    assert _sudo_calls(sudo_log2) == [
        f"-n {fake_ctl2} daemon-reload",
        f"-n {fake_ctl2} enable oc-payload-proxy.service",
    ]
    assert ctl_log2.read_text(encoding="utf-8").splitlines() == [
        "daemon-reload",
        "enable oc-payload-proxy.service",
    ]

    case3 = tmp_path / "case3"
    case3.mkdir()
    env3, sudo_log3 = _sudo_env(case3)
    target = "/etc/systemd/system/oc-payload-proxy.service"
    staged3 = case3 / "staged-unit.service"
    _install_tee_chmod_stubs(case3 / "sudo-bin", target, staged3)
    done3 = subprocess.run(
        ["bash", str(PROXY_SH), "install", "--no-systemctl"],
        capture_output=True,
        text=True,
        check=False,
        env=env3,
    )
    assert done3.returncode == 0, done3.stdout + done3.stderr
    assert done3.stdout == f"installed {target}\n"
    assert _sudo_calls(sudo_log3) == [
        f"-n tee {target}",
        f"-n chmod 0644 {target}",
    ]
    assert staged3.is_file()
    assert (staged3.stat().st_mode & 0o777) == 0o644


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
        env, sudo_log = _sudo_env(tmp_path)
        done = subprocess.run(
            ["bash", str(PROXY_SH), "reload", "--state-dir", str(state_dir), "--systemctl", str(fake_ctl)],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert done.returncode != 0
        assert "not_handed_over" in done.stdout
        assert _sudo_calls(sudo_log) == [f"-n {fake_ctl} reload oc-payload-proxy.service"]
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


def test_shell_reload_preserves_systemctl_exit_seven(tmp_path):
    """The real report-reload receives exit 7, rather than the negated command's zero."""
    fake_ctl = tmp_path / "systemctl"
    fake_ctl.write_text(
        "#!/usr/bin/env bash\n"
        "case \"$1\" in\n"
        "show) printf 'fixture-invocation\\n'; exit 0 ;;\n"
        "reload) printf 'fixture reload failure\\n' >&2; exit 7 ;;\n"
        "*) exit 99 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_ctl.chmod(0o755)
    env, _sudo_log = _sudo_env(tmp_path)
    done = subprocess.run(
        ["bash", str(PROXY_SH), "reload", "--state-dir", str(tmp_path / "state"),
         "--systemctl", str(fake_ctl)],
        capture_output=True, text=True, check=False, env=env,
    )
    assert done.returncode == 7, done.stdout + done.stderr
    assert "systemctl reload failed (exit 7)" in done.stdout
    assert "fixture reload failure" in done.stdout


def test_stream_observation_no_live_socket_reads_supervisor_record(tmp_path):
    """Observation reads whole atomically-replaced epoch snapshots listed by current supervisor.json + I-9 read_process, with zero live socket or lock files."""
    import stream_observation as obs
    from engine.state.process import capture_witness

    obs_source = (ROOT / "proxy" / "stream_observation.py").read_text(encoding="utf-8")
    for deleted in ("_serve_live", "_sync_live_epochs", "live_observation_address", "SO_PEERCRED", "_readable", "stream-snapshots.lock", "observation-readers.lock"):
        assert deleted not in obs_source, f"forbidden token {deleted!r} still in stream_observation.py"
    assert not hasattr(obs, "live_observation_address")
    assert not hasattr(obs.ObservationStore, "_serve_live")
    assert not hasattr(obs.ObservationStore, "_sync_live_epochs")

    state_dir = tmp_path / "proxy-state"
    usage_dir = tmp_path / "usage"
    worker_a = obs.ObservationStore(state_dir, usage_dir=usage_dir, current_invocation_id="inv-live-1")
    assert worker_a.process_witness == capture_witness(os.getpid())
    witness_a = worker_a.process_witness
    assert witness_a is not None and {"pid", "pid_start", "boot_id"} <= set(witness_a)

    # Open an in-flight stream on worker A and publish its whole atomic epoch snapshot.
    rw = worker_a.open_exchange(
        headers={},
        session="ses_drain_live",
        route="openai",
        model="gpt-5",
        original_body=b"{}",
        started_at_ms=1_700_000_000_000,
        path="/openai/v1/responses",
    )
    rw.attempt(1)
    worker_a._persist()

    snap_file = state_dir / "stream-epochs" / f"{worker_a.epoch}.json"
    assert snap_file.is_file()
    snap_data = json.loads(snap_file.read_text(encoding="utf-8"))
    assert snap_data["writer"]["witness"] == witness_a
    assert snap_data["writer"]["pid_start"] == witness_a["pid_start"]
    assert snap_data["writer"]["boot_id"] == witness_a["boot_id"]
    assert not (state_dir / "stream-snapshots.lock").exists()
    assert not (worker_a.native_root / ".observation-readers.lock").exists()

    # Write supervisor.json naming worker A as draining under systemd invocation inv-live-1.
    proxy.write_supervisor_record(state_dir, {
        "schema": "proxy-supervisor/1",
        "invocation_id": "inv-live-1",
        "reload_seq": 1,
        "workers": [
            {
                "epoch": worker_a.epoch,
                "witness": witness_a,
                "commit": "abc1234",
                "started_for": "start",
                "state": "draining",
            },
        ],
    })

    view = obs.read_live_epochs(
        state_dir,
        current_invocation_id="inv-live-1",
        process_reader=lambda pid, start, boot: "alive" if (pid, start, boot) == (witness_a["pid"], witness_a["pid_start"], witness_a["boot_id"]) else "gone",
    )
    assert view["status"] == "current"
    assert len(view["workers"]) == 1
    assert view["workers"][0]["recorded_state"] == "draining"
    assert view["workers"][0]["liveness"] == "alive"
    assert view["workers"][0]["live"] is True
    assert worker_a.epoch in view["epochs"]
    assert len(view["streams"]) == 1
    assert view["streams"][0]["session_id"] == "ses_drain_live"
    assert view["streams"][0]["worker_recorded_state"] == "draining"
    assert view["streams"][0]["worker_liveness"] == "alive"

    # Peer ObservationStore sees the draining worker's stream via supervisor.json + I-9 without any socket.
    worker_b = obs.ObservationStore(
        state_dir,
        usage_dir=usage_dir,
        current_invocation_id="inv-live-1",
        process_reader=lambda pid, start, boot: "alive" if pid == witness_a["pid"] else "gone",
    )
    worker_b._sync_epochs()
    assert worker_b.health["supervisor_record"] == "current"
    peer_streams = worker_b.snapshot("ses_drain_live")["streams"]
    assert len(peer_streams) == 1
    assert peer_streams[0]["worker_recorded_state"] == "draining"
    assert peer_streams[0]["worker_liveness"] == "alive"
    worker_a.finish()
    worker_b.finish()


def test_stream_observation_stale_record_or_gone_worker_never_shown_live(tmp_path):
    """A mismatched/missing InvocationID yields record_not_current; gone or not-known workers never display live."""
    import stream_observation as obs

    state_dir = tmp_path / "proxy-state"
    usage_dir = tmp_path / "usage"
    worker = obs.ObservationStore(state_dir, usage_dir=usage_dir)
    rw = worker.open_exchange(
        headers={},
        session="ses_stale",
        route="openai",
        model="gpt-5",
        original_body=b"{}",
        started_at_ms=1_700_000_000_000,
        path="/openai/v1/responses",
    )
    rw.attempt(1)
    worker._persist()
    witness = {"pid": 999999, "pid_start": 4242, "boot_id": "boot-a"}
    proxy.write_supervisor_record(state_dir, {
        "schema": "proxy-supervisor/1",
        "invocation_id": "inv-old",
        "reload_seq": 0,
        "workers": [
            {
                "epoch": worker.epoch,
                "witness": witness,
                "commit": "deadbeef",
                "started_for": "start",
                "state": "accepting",
            },
        ],
    })

    # 1. Mismatched systemd InvocationID -> record_not_current, zero live workers/streams.
    stale = obs.read_live_epochs(
        state_dir,
        current_invocation_id="inv-new",
        process_reader=lambda *_a: "alive",
    )
    assert stale["status"] == "record_not_current"
    assert stale["workers"] == []
    assert stale["epochs"] == {}
    assert stale["streams"] == []

    # 2. Missing systemd InvocationID (unit inactive / crashed supervisor) -> record_not_current.
    inactive = obs.read_live_epochs(
        state_dir,
        invocation_reader=lambda: None,
        process_reader=lambda *_a: "alive",
    )
    assert inactive["status"] == "record_not_current"
    assert inactive["streams"] == []

    # Peer store also clears live views when supervisor.json is not current.
    peer = obs.ObservationStore(state_dir, usage_dir=usage_dir, current_invocation_id="inv-new", process_reader=lambda *_a: "alive")
    peer._sync_epochs()
    assert peer.health["supervisor_record"] == "record_not_current"
    assert peer.snapshot("ses_stale")["streams"] == []

    # 3. Matching InvocationID, I-9 read_process returns "gone" -> live display ended.
    gone_view = obs.read_live_epochs(
        state_dir,
        current_invocation_id="inv-old",
        process_reader=lambda *_a: "gone",
    )
    assert gone_view["status"] == "current"
    assert len(gone_view["workers"]) == 1
    assert gone_view["workers"][0]["recorded_state"] == "accepting"
    assert gone_view["workers"][0]["liveness"] == "gone"
    assert gone_view["workers"][0]["live"] is False
    assert gone_view["streams"] == []

    # 4. Matching InvocationID, I-9 read_process returns "not known" -> shown visibly beside recorded_state, never live.
    unknown_view = obs.read_live_epochs(
        state_dir,
        current_invocation_id="inv-old",
        process_reader=lambda *_a: "not known",
    )
    assert unknown_view["status"] == "current"
    assert len(unknown_view["workers"]) == 1
    assert unknown_view["workers"][0]["recorded_state"] == "accepting"
    assert unknown_view["workers"][0]["liveness"] == "not known"
    assert unknown_view["workers"][0]["live"] is False
    assert unknown_view["streams"] == []

    worker.finish()
    peer.finish()


def test_stream_observation_no_mtime_cursor_or_collect_before_restart(tmp_path):
    """Cursors use (st_dev, st_ino) + offset against st_size with zero mtime_ns, collect_before_restart, or legacy liveness helpers."""
    import stream_observation as obs

    obs_source = (ROOT / "proxy" / "stream_observation.py").read_text(encoding="utf-8")
    for forbidden in (
        "mtime_ns",
        "collect_before_restart",
        "retention_main",
        "snapshot_owner_alive",
        "process_is_alive",
        "process_start_ticks",
        "OC_STREAM_NATIVE_ROOT",
        "XDG_STATE_HOME",
        "except Exception",
        "os.kill",
    ):
        assert forbidden not in obs_source, f"forbidden token {forbidden!r} still in stream_observation.py"
    assert not hasattr(obs.ObservationStore, "collect_before_restart")
    assert not hasattr(obs, "snapshot_owner_alive")
    assert not hasattr(obs, "retention_main")

    state_dir = tmp_path / "proxy-state"
    native_root = tmp_path / "stream-native"
    epoch_dir = native_root / "11111111-1111-4111-8111-111111111111"
    epoch_dir.mkdir(parents=True)
    native_file = epoch_dir / "22222222-2222-4222-8222-222222222222.jsonl"
    line1 = json.dumps({
        "schema": 2,
        "type": "session.step.started",
        "native_epoch": epoch_dir.name,
        "plugin_generation": native_file.stem,
        "observation_seq": 1,
        "event_id": "evt-1",
        "session_id": "ses_cursor",
        "assistant_message_id": "msg-1",
        "aggregate_seq": 1,
        "created": 1_700_000_000_000,
        "observed_at_ms": 1_700_000_000_000,
    }) + "\n"
    native_file.write_text(line1, encoding="utf-8")

    store = obs.ObservationStore(state_dir, native_root=native_root)
    store._tail_native()
    store._persist()

    assert native_file in store.native_files
    cursor = store.native_files[native_file]
    st = native_file.stat()
    assert cursor["identity"] == (st.st_dev, st.st_ino)
    assert cursor["offset"] == st.st_size
    assert "mtime_ns" not in cursor

    snap = json.loads((state_dir / "stream-epochs" / f"{store.epoch}.json").read_text(encoding="utf-8"))
    files_ck = snap["native_checkpoint"]["files"]
    assert len(files_ck) == 1
    assert files_ck[0]["identity"] == [st.st_dev, st.st_ino]
    assert files_ck[0]["offset"] == st.st_size
    assert "mtime_ns" not in files_ck[0]

    # Truncating the file (st_size < offset) is detected by offset vs st_size without mtime_ns.
    native_file.write_text("", encoding="utf-8")
    store._tail_native()
    assert "native_file_replaced" in store.native_files[native_file]["coverage"]
    store.finish()
