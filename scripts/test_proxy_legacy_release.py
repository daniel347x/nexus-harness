"""Independent shell lifecycle: whole-incarnation release, exact readiness and truthful outcome.

Private fixtures only. No live proxy/service/native/state/capture is read or signalled: every
process this file terminates was created by this file, ports are private ephemeral-range ports,
and every state root is a pytest temporary directory. Wait bounds only diagnose fixture failure;
they are never a product deadline, and no subprocess here is given a timeout.

Two fixtures stand in for real proxy behaviour:

* ``LegacyFixtureRig`` runs a plain (non-SO_REUSEPORT) listener process whose argv the launcher
  owns. On TERM with ``LEGACY_HOLD_AT=1`` its leader task exits by ``pthread_exit`` while a
  non-leader task keeps the fd table (state Z, empty cmdline, listener still LISTEN) until the
  test kills that exact pid: the diagnosed leader-gone/resource-still-held shape.
* ``RealProxyRig`` copies the selected checkout's proxy bytes and runs the real same-listener
  handoff, for the adjacent modern and no-FD-broker controls.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest

from test_published_source_fixture import write_bound_snapshot_manifest
from test_service_env import stage_host_launcher

ROOT = Path(__file__).resolve().parents[1]
# A pre-fix sensitivity run points this at a scoped copy of the baseline bytes; the working
# tree is never rolled back or stashed.
SHELL_SOURCE = Path(os.environ.get("OC_TEST_PROXY_SHELL", ROOT / "proxy" / "oc_payload_proxy.sh"))
RECEIPT_DIR = os.environ.get("OC_TEST_PROXY_RECEIPTS")

FIXTURE_PROXY = r'''#!/usr/bin/env python3
"""Private fixture: one legacy proxy incarnation (test-only)."""
import ctypes, json, os, select, signal, socket, sys, threading, time
from pathlib import Path

STATE = Path(os.environ["LEGACY_FIXTURE_DIR"])
args = sys.argv[1:]
_manifest_path = Path(__file__).resolve().parents[1] / ".published-source.json"
try:
    _bound_commit = json.loads(_manifest_path.read_text(encoding="utf-8")).get("commit", "")
except Exception:
    _bound_commit = ""


def value(flag):
    return args[args.index(flag) + 1]


port = int(value("--port"))
handoff = "--handoff-pid" in args
with (STATE / "launches").open("a") as record:
    record.write(f"{os.getpid()} {'handoff' if handoff else 'cold'}\n")
count = len((STATE / "launches").read_text().splitlines())
hold = bool(os.environ.get("LEGACY_HOLD_AT")) and count == int(os.environ["LEGACY_HOLD_AT"])
if os.environ.get("LEGACY_FAIL_AT") and count == int(os.environ["LEGACY_FAIL_AT"]):
    print("[fixture] failed newcomer", file=sys.stderr, flush=True)
    raise SystemExit(17)
if handoff:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError as error:
            raise SystemExit(98 if error.errno == 98 else 1)
    print("[fixture] listener handoff unavailable; existing listener unchanged", file=sys.stderr, flush=True)
    raise SystemExit(75)
listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", port))
listener.listen(128)
stop = threading.Event()


def terminate(*_):
    if hold:
        ctypes.CDLL(None).pthread_exit(None)
    stop.set()


signal.signal(signal.SIGTERM, terminate)
if hold:
    # The holder must never take the process-directed TERM: only the leader task
    # exits, keeping the fd table (and the listener) alive for the holder task.
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    threading.Thread(target=lambda: time.sleep(600), daemon=False).start()
    signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
ready = os.environ.get("OC_PROXY_READY_FILE")
if ready:
    Path(ready).write_text(str(os.getpid()), encoding="ascii")
while not stop.is_set():
    try:
        readable, _, _ = select.select([listener], [], [], 0.05)
    except InterruptedError:
        continue
    if readable:
        try:
            conn, _ = listener.accept()
            with conn:
                conn.settimeout(1.0)
                conn.recv(4096)
                payload = json.dumps({"pid": os.getpid(), "source": {"commit": _bound_commit}}).encode("utf-8")
                conn.sendall(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    + f"Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n".encode("ascii")
                    + payload
                )
        except OSError:
            pass
'''

REAL_WRAPPER = '''import os
import implementation as p
_route = p.route
def _routed(path):
    _name, _origin, _up_path = _route(path)
    return (_name, os.environ["OC_PROXY_UPSTREAM"], _up_path) if _name == "openai" else (_name, _origin, _up_path)
p.route = _routed
if os.environ.get("LEGACY_NO_FD_BROKER"):
    class LegacyBroker:
        def __init__(self, server):
            pass
        def start(self):
            return self
        def stop(self):
            pass
    p.ListenerBroker = LegacyBroker
raise SystemExit(p.main())
'''


def free_port():
    import random
    for port in random.sample(range(22000, 32000), 1000):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise AssertionError("no private test port available")


def alive(pid):
    return proc_state(pid)[0] not in (None, "Z")


def proc_state(pid):
    """(state, starttime) from /proc without being confused by a comm containing spaces."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return None, None
    fields = stat[stat.rindex(")") + 2:].split()
    return fields[0], fields[19]


def live_tasks(pid):
    """Any non-zombie task: after a leader exits, the task group can still hold the fd table."""
    try:
        tasks = list(Path(f"/proc/{pid}/task").glob("*/stat"))
    except (FileNotFoundError, ProcessLookupError):
        return 0
    live = 0
    for task in tasks:
        try:
            text = task.read_text()
        except OSError:
            continue
        fields = text[text.rindex(")") + 2:].split()
        live += fields[0] != "Z"
    return live


def eventually(predicate, timeout=20, what="condition"):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = predicate()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError(f"fixture condition not reached in {timeout}s: {what}")


def listener_pids(port):
    rows = subprocess.run(["ss", "-Hltnp", f"sport = :{port}"], capture_output=True, text=True)
    return {int(pid) for pid in re.findall(r"pid=(\d+),", rows.stdout)}


def port_is_bound(port):
    """A listening socket on the port; accepted/TIME_WAIT sockets are not a bound listener."""
    rows = subprocess.run(["ss", "-Hltn", "-l", f"sport = :{port}"], capture_output=True, text=True)
    return bool(rows.stdout.strip())


def source_bytes(path):
    return (ROOT / path).read_bytes()


class BaseRig:
    """One private shell state root, a fresh HOME/TMP and a private port."""

    def __init__(self, root: Path, shell_source: Path | None = None):
        self.root = root
        self.home = root / "home"
        self.tmp = root / "tmp"
        self.native = root / "native"
        # Bound snapshot layout: proxy/ beside .published-source.json and scripts/, matching test_proxy_handoff.py.
        self.code = root / "proxy"
        self.fixture_dir = root / "fixture"
        for directory in (self.home, self.tmp, self.native, self.code, self.fixture_dir):
            directory.mkdir(parents=True)
        stage_host_launcher(root / "scripts")
        shutil.copyfile(ROOT / "scripts" / "published_source.py", root / "scripts" / "published_source.py")
        # The proxy's start line builds its own environment: the inventory and the module beside it.
        (root / "config").mkdir()
        shutil.copyfile(ROOT / "scripts" / "service_env.py", root / "scripts" / "service_env.py")
        shutil.copyfile(ROOT / "scripts" / "native_surface.py", root / "scripts" / "native_surface.py")
        shutil.copyfile(ROOT / "config" / "native_surface.toml", root / "config" / "native_surface.toml")
        bin_dir = root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'systemctl').write_text('#!/bin/sh\n# A controlled user manager for this fixture: it re-emits the fixture\'s own context, so the builder is the only thing\n# that decides what a service gets and every other name here stays behind.\nfor name in HOME PATH XDG_STATE_HOME XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME LANG TMPDIR \\\n            OC_PROXY_PORT OC_PROXY_UPSTREAM OC_STREAM_NATIVE_ROOT OC_CLAUDE_HOST_SOCKET OC_DOORBELL_DIR \\\n            TEST_START_FAILURE TEST_LEGACY_LISTENER TEST_NO_FD_BROKER \\\n            LEGACY_FIXTURE_DIR LEGACY_HOLD_AT LEGACY_FAIL_AT LEGACY_NO_FD_BROKER \\\n            COLLECTOR_PIDS QUIET_CALLS REFUSE; do\n  eval "value=\\${$name-}"\n  [ -n "$value" ] && printf \'%s=%s\\n\' "$name" "$value"\ndone\nexit 0\n', encoding='utf-8')
        (bin_dir / 'systemctl').chmod(0o755)

        self.manifest = write_bound_snapshot_manifest(root)
        shutil.copyfile(shell_source or SHELL_SOURCE, self.code / "oc_payload_proxy.sh")
        self.port = free_port()
        self.children: list[subprocess.Popen] = []
        self.pids: set[int] = set()
        self.started = time.monotonic()
        self.env = {
            "PATH": f"{root}/bin:" + os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "HOME": str(self.home),
            "TMPDIR": str(self.tmp),
            "XDG_STATE_HOME": str(self.home / "xdg"),
            "OC_PROXY_PORT": str(self.port),
            # Inert transports: no live provider, Claude host, doorbell or capture root.
            "OC_PROXY_URL": "http://127.0.0.1:1",
            "OC_PROXY_UPSTREAM": "http://127.0.0.1:1",
            "OC_CLAUDE_HOST_SOCKET": str(root / "no-claude-host.sock"),
            "OC_DOORBELL_DIR": str(root / "doorbells"),
            "OC_STREAM_NATIVE_ROOT": str(self.native),
            "PYTHONDONTWRITEBYTECODE": "1",
            "LANG": "C.UTF-8",
        }
        (self.home / "xdg").mkdir()

    @property
    def state(self):
        return self.home / "xdg" / "opencode-payload-proxy"

    @property
    def pid(self):
        return int((self.state / "proxy.pid").read_text())

    def control(self, command, *, extra=None):
        # No deadline: the product is never killed by the test's own timer.
        process = subprocess.Popen(["bash", str(self.code / "oc_payload_proxy.sh"), command],
                                   env={**self.env, **(extra or {})},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.children.append(process)
        out, err = process.communicate()
        self.remember()
        return process.returncode, out, err

    def control_async(self, command, *, extra=None):
        process = subprocess.Popen(["bash", str(self.code / "oc_payload_proxy.sh"), command],
                                   env={**self.env, **(extra or {})},
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.children.append(process)
        return process

    def remember(self):
        for source in (self.state / "proxy.pid", self.state / "proxy.draining.pid"):
            if source.exists():
                for line in source.read_text().split():
                    if line.isdigit():
                        self.pids.add(int(line))
        self.pids.update(p for p in self.launch_pids() if p)

    def launch_pids(self):
        launches = self.fixture_dir / "launches"
        if not launches.exists():
            return []
        return [int(line.split()[0]) for line in launches.read_text().splitlines() if line.strip()]

    def launch_lines(self):
        launches = self.fixture_dir / "launches"
        return launches.read_text().splitlines() if launches.exists() else []

    def listener_pids(self):
        return listener_pids(self.port)

    def status(self):
        return self.control("status")

    def log(self):
        path = self.state / "proxy.log"
        return path.read_text() if path.exists() else ""

    def close(self):
        # Cleanup only ever signals exact fixture pids this rig created.
        self.remember()
        for pid in sorted(self.pids):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        until = time.monotonic() + 3
        while any(alive(pid) or live_tasks(pid) for pid in self.pids) and time.monotonic() < until:
            time.sleep(0.02)
        for pid in sorted(self.pids):
            if alive(pid) or live_tasks(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        until = time.monotonic() + 10
        while any(live_tasks(pid) for pid in self.pids) and time.monotonic() < until:
            time.sleep(0.02)
        for child in self.children:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()


class LegacyFixtureRig(BaseRig):
    def __init__(self, root: Path, shell_source: Path | None = None):
        super().__init__(root, shell_source)
        (self.code / "oc_payload_proxy.py").write_text(FIXTURE_PROXY, encoding="utf-8")
        # The restart path may run native retention before its replacement; this rig's
        # private stub exits immediately so no native evidence root is touched.
        (self.code / "stream_observation.py").write_text(
            '"""Private fixture: no native retention is exercised here."""\nraise SystemExit(0)\n',
            encoding="utf-8")
        self.env["LEGACY_FIXTURE_DIR"] = str(self.fixture_dir)


class RealProxyRig(BaseRig):
    """The selected checkout's bytes: real modern listener handoff, private state."""

    def __init__(self, root: Path, shell_source: Path | None = None):
        super().__init__(root, shell_source)
        for name in ("stream_observation.py", "raw_argument_recorder.py"):
            (self.code / name).write_bytes(source_bytes(f"proxy/{name}"))
        (self.root / "scripts" / "allocator_providers.py").write_bytes(source_bytes("scripts/allocator_providers.py"))
        (self.root / "scripts" / "transport_routes.py").write_bytes(source_bytes("scripts/transport_routes.py"))
        (self.root / "config").mkdir(exist_ok=True)
        # The proxy reads its routes, its wire contract and the lifetime-class vocabulary from committed config.
        for name in ("allocator-providers.json", "transport_routes.json", "proxy_wire_contract.json",
                     "session_metadata.schema.json"):
            (self.root / "config" / name).write_bytes(source_bytes(f"config/{name}"))
        (self.code / "implementation.py").write_bytes(source_bytes("proxy/oc_payload_proxy.py"))
        (self.code / "oc_payload_proxy.py").write_text(REAL_WRAPPER, encoding="utf-8")

    def status_json(self):
        import urllib.request
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{self.port}/_proxy/status", timeout=3) as response:
            return json.load(response)


@pytest.fixture
def legacy(tmp_path):
    rig = LegacyFixtureRig(tmp_path)
    try:
        yield rig
    finally:
        rig.close()


@pytest.fixture
def modern(tmp_path):
    rig = RealProxyRig(tmp_path)
    try:
        yield rig
    finally:
        rig.close()


def receipt(name, rig, **data):
    if not RECEIPT_DIR:
        return
    record = {
        "test": name,
        "port": rig.port,
        "shell_source": str(SHELL_SOURCE),
        "shell_sha256": sha256(SHELL_SOURCE.read_bytes()),
        "elapsed_s": round(time.monotonic() - rig.started, 3),
        **data,
    }
    Path(RECEIPT_DIR).mkdir(parents=True, exist_ok=True)
    (Path(RECEIPT_DIR) / f"{name}.json").write_text(json.dumps(record, indent=2, sort_keys=True))


def sha256(blob: bytes) -> str:
    import hashlib
    return hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------------------- tests


def test_legacy_restart_waits_for_the_whole_incarnation_then_replaces_it(legacy):
    """Leader gone (zombie, empty cmdline) is not release while its tasks hold the listener."""
    code, out, _ = legacy.control("start", extra={"LEGACY_HOLD_AT": "1"})
    assert code == 0 and "started" in out, out
    old = legacy.pid
    assert legacy.listener_pids() == {old}

    restart = legacy.control_async("restart", extra={"LEGACY_HOLD_AT": "1"})
    # The first (capability) newcomer is a legacy one; the old leader then TERMs and
    # exits its main task while its holder task keeps the listener.
    eventually(lambda: len(legacy.launch_lines()) == 2, what="legacy stop/start began")
    eventually(lambda: proc_state(old)[0] == "Z" and live_tasks(old) > 0,
               what="leader gone while its task group still holds the listener")
    assert legacy.listener_pids() == {old} or port_is_bound(legacy.port)
    held_while_listening = port_is_bound(legacy.port)
    launches_while_held = len(legacy.launch_lines())
    # The replacement must not be started while the known listener is still held.
    time.sleep(0.8)
    assert restart.poll() is None, "the launcher must still be waiting for the incarnation"
    assert len(legacy.launch_lines()) == launches_while_held == 2, legacy.launch_lines()

    # Release the holder task exactly (this rig created it) and let the incarnation finish.
    os.kill(old, signal.SIGKILL)
    eventually(lambda: not port_is_bound(legacy.port), what="old listener released")
    out, err = restart.communicate()
    assert restart.returncode == 0, out + err + legacy.log()
    new = legacy.pid
    assert "legacy stop/start" in out and f"replaced pid {old}" in out
    assert new != old and alive(new) and legacy.listener_pids() == {new}
    assert not alive(old) and not live_tasks(old)
    assert len(legacy.launch_lines()) == 3
    stop_code, stop_out, _ = legacy.control("stop")
    assert stop_code == 0 and "stopped" in stop_out
    receipt("legacy-whole-incarnation-release", legacy, old_pid=old, new_pid=new,
            held_while_listening=held_while_listening, launches_before_held=launches_while_held,
            launches=legacy.launch_lines())


def test_failed_newcomer_after_legacy_stop_reports_down_and_stopped(legacy):
    """After a legacy stop, a failed replacement must not claim the old was untouched."""
    code, out, _ = legacy.control("start", extra={"LEGACY_FAIL_AT": "3"})
    assert code == 0 and "started" in out, out
    old = legacy.pid
    result, out, err = legacy.control("restart", extra={"LEGACY_FAIL_AT": "3"})
    assert result == 17, out + err + legacy.log()
    assert f"after stopping pid {old}" in out and "DOWN" in out
    assert "existing processes were not replaced" not in out
    assert not alive(old) and not live_tasks(old)
    assert not port_is_bound(legacy.port)
    assert not (legacy.state / "proxy.pid").exists()
    status_code, status_out, _ = legacy.control("status")
    assert "NOT running" in status_out
    receipt("legacy-failed-newcomer-down", legacy, rc=result, old_pid=old,
            stdout=out.strip(), launch_lines=legacy.launch_lines())


def test_modern_handoff_keeps_the_exact_listener_and_positive_readiness(modern):
    """Adjacent control: the exact-readiness check must accept a real shared listener."""
    code, out, _ = modern.control("start")
    assert code == 0 and "started" in out, out + modern.log()
    old = modern.pid
    inode = modern.status_json()["listener_inode"]
    assert modern.listener_pids() == {old}
    result, out, err = modern.control("restart")
    assert result == 0 and "handoff" in out, out + err + modern.log()
    new = modern.pid
    assert new != old and alive(new)
    assert modern.listener_pids() == {new}
    assert modern.status_json()["pid"] == new
    assert modern.status_json()["listener_inode"] == inode
    eventually(lambda: not alive(old), what="retired acceptor exits")
    stop_code, stop_out, _ = modern.control("stop")
    assert stop_code == 0 and "stopped" in stop_out
    receipt("modern-handoff-control", modern, old_pid=old, new_pid=new, listener_inode=inode)


def test_modern_listener_without_fd_broker_is_untouched_and_reported(modern):
    """Adjacent control: rc 75 still leaves the healthy owner alone and says so."""
    code, out, _ = modern.control("start", extra={"LEGACY_NO_FD_BROKER": "1"})
    assert code == 0 and "started" in out, out + modern.log()
    old = modern.pid
    inode = modern.status_json()["listener_inode"]
    result, out, err = modern.control("restart", extra={"LEGACY_NO_FD_BROKER": "1"})
    assert result == 75, out + err + modern.log()
    assert "existing processes were not replaced" in out
    assert modern.pid == old and modern.listener_pids() == {old}
    assert modern.status_json()["listener_inode"] == inode and alive(old)
    modern.control("stop")
    receipt("modern-no-broker-control", modern, rc=result, old_pid=old, listener_inode=inode)


def test_foreign_listener_refuses_without_constructing_or_mutating(legacy):
    """Adjacent bind control: nothing started, no pid/log state, the holder untouched."""
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", legacy.port))
        occupied.listen()
        result, out, err = legacy.control("start")
        assert result == 1, out + err
        assert "not a tracked proxy; nothing started or stopped" in out
        # Naming the holder is a truthful-reporting improvement, not the control's contract.
        assert not (legacy.state / "proxy.pid").exists()
        assert not (legacy.state / "proxy.log").exists()
        assert legacy.launch_lines() == []
        assert legacy.listener_pids() == {os.getpid()}
        assert occupied.fileno() >= 0
    receipt("foreign-listener-bind-control", legacy, rc=1, holder=os.getpid())
