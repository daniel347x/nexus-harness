"""Real-process proxy handoffs, isolated state/native roots and ports below the ephemeral range.

The stream/backoff/status hammer schedules adapt the 11-02 handoff/backoff/parallel_c/shelltest rigs.
All waits here are test assertions, never production drain deadlines. No live service is used.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import http.client
import json
import os
import random
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from test_service_env import stage_host_launcher

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "proxy"))
from stream_observation import ObservationStore


def free_port():
    for port in random.sample(range(22000, 32000), 1000):
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    raise AssertionError("no private test port available")


def eventually(predicate, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        value = predicate()
        if value:
            return value
        time.sleep(0.01)
    raise AssertionError(f"condition not reached in {timeout}s: {predicate}")


def alive(pid):
    try:
        return Path(f"/proc/{pid}/stat").read_text().split()[2] != "Z"
    except FileNotFoundError:
        return False


class Gate:
    def __init__(self, *, backoff=False, held=True):
        self.backoff = backoff
        self.calls = 0
        self.started = threading.Event()
        self.retrying = threading.Event()
        self.release = threading.Event()
        if not held:
            self.release.set()


class Rig:
    def __init__(self, root):
        self.root = root
        self.home = root / "state"
        self.native = root / "native"
        # The real bound layout: proxy/ beside .published-source.json and scripts/, exactly where
        # proxy/oc_payload_proxy.sh and proxy/oc_payload_proxy.py look for their snapshot and helpers.
        self.code = root / "proxy"
        self.code.mkdir()
        stage_host_launcher(root / "scripts")
        for name in ("published_source.py", "allocator_providers.py", "transport_routes.py"):
            shutil.copyfile(ROOT / "scripts" / name, root / "scripts" / name)
        (root / "config").mkdir(exist_ok=True)
        # The proxy reads its routes, its wire contract and the lifetime-class vocabulary from committed config; the
        # isolated snapshot needs the same three files for the same reasons the real checkout does.
        for name in ("allocator-providers.json", "transport_routes.json", "proxy_wire_contract.json",
                     "session_metadata.schema.json"):
            shutil.copyfile(ROOT / "config" / name, root / "config" / name)
        # The proxy's start line builds its own environment: the inventory and the module beside it.
        shutil.copyfile(ROOT / "scripts" / "service_env.py", root / "scripts" / "service_env.py")
        shutil.copyfile(ROOT / "scripts" / "native_surface.py", root / "scripts" / "native_surface.py")
        shutil.copyfile(ROOT / "config" / "native_surface.toml", root / "config" / "native_surface.toml")
        bin_dir = root / 'bin'
        bin_dir.mkdir(exist_ok=True)
        (bin_dir / 'systemctl').write_text('#!/bin/sh\n# A controlled user manager for this fixture: it re-emits the fixture\'s own context, so the builder is the only thing\n# that decides what a service gets and every other name here stays behind.\nfor name in HOME PATH XDG_STATE_HOME XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME LANG TMPDIR \\\n            OC_PROXY_PORT OC_PROXY_UPSTREAM OC_STREAM_NATIVE_ROOT OC_CLAUDE_HOST_SOCKET OC_DOORBELL_DIR \\\n            TEST_START_FAILURE TEST_LEGACY_LISTENER TEST_NO_FD_BROKER \\\n            LEGACY_FIXTURE_DIR LEGACY_HOLD_AT LEGACY_FAIL_AT LEGACY_NO_FD_BROKER \\\n            COLLECTOR_PIDS QUIET_CALLS REFUSE; do\n  eval "value=\\${$name-}"\n  [ -n "$value" ] && printf \'%s=%s\\n\' "$name" "$value"\ndone\nexit 0\n', encoding='utf-8')
        (bin_dir / 'systemctl').chmod(0o755)

        self.commit = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:40]
        self.tree = hashlib.sha256(b"tree:" + str(root).encode("utf-8")).hexdigest()[:40]
        # The proxy shell's owned() recognizes this snapshot's own proxy through the manifest checkout it reads.
        # A temp runtime root cannot sit under the fixed production store path, so the fixture's canonical checkout
        # is the snapshot root itself (the legacy first-upgrade shape) and the runtime-store form is exercised by a
        # spawned cmdline in test_proxy_owned_matches_prior_commit_and_legacy_path.
        self.manifest = {
            "schema": 1, "repository": "opencode-companion", "remote": "origin", "branch": "main",
            "commit": self.commit, "tree": self.tree, "root": str(root), "checkout": str(root),
        }
        (root / ".published-source.json").write_text(json.dumps(self.manifest, indent=2) + "\n", encoding="utf-8")
        self.gates = {}
        self.pids = set()
        self.children = []
        for name in ("oc_payload_proxy.sh", "stream_observation.py", "raw_argument_recorder.py"):
            shutil.copyfile(ROOT / "proxy" / name, self.code / name)
        shutil.copyfile(ROOT / "proxy" / "oc_payload_proxy.py", self.code / "implementation.py")
        # Use the exact worktree bytes; only fake-provider routing and test retry durations differ.
        (self.code / "oc_payload_proxy.py").write_text(
            "import os\nimport implementation as p\n"
            "if os.environ.get('TEST_START_FAILURE'): raise SystemExit(17)\n"
            "_route = p.route\n"
            "def _routed(path):\n"
            "    _name, _origin, _up_path = _route(path)\n"
            "    return (_name, os.environ['OC_PROXY_UPSTREAM'], _up_path) if _name == 'openai' else (_name, _origin, _up_path)\n"
            "p.route = _routed\n"
            "p.FEATURES['retry'].update(initial_s=1, factor=1, max_wait_s=1)\n"
            "if os.environ.get('TEST_LEGACY_LISTENER') or os.environ.get('TEST_NO_FD_BROKER'):\n"
            " if os.environ.get('TEST_LEGACY_LISTENER'): p.HandoffServer.allow_reuse_port = False\n"
            " class LegacyBroker:\n"
            "  def __init__(self, server): pass\n"
            "  def start(self): return self\n"
            "  def stop(self): pass\n"
            " p.ListenerBroker = LegacyBroker\n"
            "raise SystemExit(p.main())\n")
        rig = self

        class Provider(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                gate = rig.gates[self.headers["x-opencode-session-id"]]
                gate.calls += 1
                if gate.backoff and gate.calls == 1:
                    self.send_response(429)
                    self.send_header("Retry-After", "1")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    gate.retrying.set()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()

                def send(typ, **fields):
                    part = ("data: " + json.dumps({"type": typ, **fields}) + "\n\n").encode()
                    self.wfile.write(f"{len(part):X}\r\n".encode() + part + b"\r\n")
                    self.wfile.flush()

                send("response.output_text.delta", delta="tick0")
                gate.started.set()
                assert gate.release.wait(30), "test did not release fake provider"
                for i in range(1, 12):
                    send("response.output_text.delta", delta=f"tick{i}")
                send("response.completed", response={"usage": {"input_tokens": 7, "output_tokens": 12}})
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()

        self.upstream = ThreadingHTTPServer(("127.0.0.1", free_port()), Provider)
        self.upstream.daemon_threads = True
        self.up_thread = threading.Thread(target=self.upstream.serve_forever, daemon=True)
        self.up_thread.start()
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.env = {
            "PATH": f"{root}/bin:" + os.environ["PATH"], "HOME": str(root / "home"),
            "XDG_STATE_HOME": str(self.home),
            "OC_STREAM_NATIVE_ROOT": str(self.native), "OC_PROXY_PORT": str(self.port),
            "OC_PROXY_UPSTREAM": f"http://127.0.0.1:{self.upstream.server_port}",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @property
    def state(self):
        return self.home / "opencode-payload-proxy"

    @property
    def pid(self):
        return int((self.state / "proxy.pid").read_text())

    def control(self, command, *, extra=None, check=True):
        result = subprocess.run(["bash", str(self.code / "oc_payload_proxy.sh"), command],
                                env={**self.env, **(extra or {})}, capture_output=True, text=True, timeout=20)
        if (self.state / "proxy.pid").exists():
            self.pids.add(self.pid)
        assert not check or result.returncode == 0, result.stdout + result.stderr + self.log()
        return result

    def log(self):
        path = self.state / "proxy.log"
        return path.read_text() if path.exists() else ""

    def status(self):
        with self.opener.open(self.base + "/_proxy/status", timeout=3) as response:
            return json.load(response)

    def listener_pids(self):
        import re
        rows = subprocess.check_output(["ss", "-Hltnp", f"sport = :{self.port}"], text=True, timeout=5)
        return {int(p) for p in re.findall(r"pid=(\d+),", rows)}

    def open(self, session, *, held=True, backoff=False):
        self.gates[session] = Gate(held=held, backoff=backoff)
        return self.request(session)

    def request(self, session):
        request = urllib.request.Request(self.base + "/openai/v1/responses",
            data=b'{"model":"test","stream":true}',
            headers={"Content-Type": "application/json", "x-opencode-session-id": session})
        return self.opener.open(request, timeout=20)

    def persisted(self):
        reader = ObservationStore(self.state, native_root=self.native)
        try:
            reader._load()
            return reader.snapshot()
        finally:
            reader.finish()

    def receipt(self, name, **data):
        record = {"rig": name, **data}
        print(json.dumps(record, sort_keys=True), flush=True)
        if root := os.environ.get("OC_PROXY_HANDOFF_RECEIPTS"):
            Path(root).mkdir(parents=True, exist_ok=True)
            (Path(root) / (name + ".json")).write_text(json.dumps(record, indent=2, sort_keys=True))

    def close(self):
        for gate in self.gates.values():
            gate.release.set()
        try:
            self.control("stop")
        finally:
            for child in self.children:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=5)
            for pid in self.pids:
                if alive(pid):
                    os.kill(pid, signal.SIGTERM)
            # Only failed test cleanup can escalate, and only to exact scratch PIDs owned by this rig.
            for pid in self.pids:
                try:
                    eventually(lambda: not alive(pid), timeout=5)
                except AssertionError:
                    os.kill(pid, signal.SIGKILL)
            self.upstream.shutdown()
            self.upstream.server_close()
            self.up_thread.join(5)


@pytest.fixture
def rig(tmp_path):
    rig = Rig(tmp_path)
    try:
        yield rig
    finally:
        rig.close()


def test_stream_and_429_survive_handoff_with_final_observer_checkpoint(rig):
    rig.control("start")
    old = rig.pid
    old_epoch = rig.status()["observation"]["proxy_epoch"]
    listener_inode = rig.status()["listener_inode"]
    stream = rig.open("ses_stream")
    prefix = stream.readline()
    assert b"tick0" in prefix
    retry_gate = rig.gates["ses_backoff"] = Gate(backoff=True)
    with concurrent.futures.ThreadPoolExecutor() as pool:
        retry = pool.submit(lambda: rig.request("ses_backoff").read())
        assert retry_gate.retrying.wait(5)
        eventually(lambda: rig.status()["sessions"].get("ses_backoff", {}).get("phase") == "backoff")
        start = time.monotonic()
        message = rig.control("restart").stdout
        handoff_ms = round((time.monotonic() - start) * 1000)
        new = rig.pid
        assert "handoff" in message and new != old
        assert rig.listener_pids() == {new} and alive(old)
        status = rig.status()
        assert status["pid"] == new and status["listener_inode"] == listener_inode
        eventually(lambda: rig.status()["observation"]["worker_state"] == "observing")
        # B persists independently while A still owns two held physical calls.
        with rig.open("ses_new", held=False) as response:
            assert response.read().count(b'"delta": "tick') == 12
        # A reader can now see current physical facts before their durable
        # checkpoint. This assertion is specifically an independent-write
        # barrier, so wait for the actual original snapshot, not its live view.
        eventually(lambda: any(data["proxy_epoch"] != old_epoch and
            any(row["session_id"] == "ses_new" for row in data["streams"])
            for path in (rig.state / "stream-epochs").glob("*.json")
            for data in [json.loads(path.read_text())]))
        assert alive(old)
        snapshots = [json.loads(path.read_text()) for path in (rig.state / "stream-epochs").glob("*.json")]
        assert any(data["proxy_epoch"] != old_epoch and any(row["session_id"] == "ses_new" for row in data["streams"]) for data in snapshots)
        rig.gates["ses_stream"].release.set()
        retry_gate.release.set()
        body = prefix + stream.read()
        stream.close()
        retried = retry.result(timeout=10)
    assert body.count(b'"delta": "tick') == 12 and b"response.completed" in body
    assert retried.count(b'"delta": "tick') == 12 and retry_gate.calls == 2
    eventually(lambda: not alive(old))
    expected = {"ses_stream", "ses_backoff", "ses_new"}
    eventually(lambda: {r["session_id"] for r in rig.persisted()["streams"]} == expected)
    persisted = rig.persisted()
    rows = persisted["streams"]
    assert len(rows) == 3 and len({r["exchange_id"] for r in rows}) == 3
    assert {r["proxy_epoch"] for r in rows} == {old_epoch, rig.status()["observation"]["proxy_epoch"]}
    assert all(r["relay_phase"] == "normal_end" and r["terminator_flushed"] for r in rows)
    assert "proxy_restart" in next(r for r in rows if r["session_id"] == "ses_stream")["coverage"]
    assert not list(rig.state.rglob("*.tmp"))
    assert not {"persistence_read_error", "persistence_writer_error"} & set(rig.status()["observation"]["coverage"])
    usage = eventually(lambda: (rig.home / "opencode-companion" / "openai-usage.jsonl").exists())
    assert usage
    eventually(lambda: len((rig.home / "opencode-companion" / "openai-usage.jsonl").read_text().splitlines()) == 3)
    # A later positive session end resolves the inherited row, without changing join/retention policy.
    import uuid
    epoch, generation = str(uuid.uuid4()), str(uuid.uuid4())
    native = rig.native / epoch / (generation + ".jsonl")
    native.parent.mkdir(parents=True)
    now = int(time.time() * 1000) + 1
    native.write_text(json.dumps({"schema": 2, "native_epoch": epoch, "plugin_generation": generation,
        "type": "session.execution.interrupted", "event_id": "ended", "session_id": "ses_stream",
        "observation_seq": 1, "created": now, "observed_at_ms": now}) + "\n")
    eventually(lambda: {r["session_id"] for r in rig.persisted()["streams"]} == expected - {"ses_stream"})
    rig.receipt("stream-backoff-observer", handoff_ms=handoff_ms, cut_streams=0, backoff_upstream_calls=2,
                persisted_rows=3, persisted_epochs=2, resolved_old_row=True, old_pid=old, new_pid=new,
                same_listener_inode=listener_inode, successor_persisted_during_overlap=True)


def test_accepted_connection_can_send_headers_after_term_and_quiet_glance(rig):
    rig.control("start")
    old = rig.pid
    sock = socket.create_connection(("127.0.0.1", rig.port), timeout=5)
    try:
        sock.sendall(b"GET /_proxy/status HTTP/1.1\r\nHost: test\r\n")
        rig.control("restart")
        assert rig.listener_pids() == {rig.pid} and alive(old)
        os.kill(old, signal.SIGTERM)  # repeated TERM must not escalate and cut the accepted connection
        time.sleep(0.35)  # beyond the quiet glance; admission was counted before the handler ran
        assert alive(old)
        sock.sendall(b"Connection: close\r\n\r\n")
        response = http.client.HTTPResponse(sock)
        response.begin()
        assert response.status == 200 and json.loads(response.read())["pid"] == old
        response.close()
    finally:
        sock.close()
    eventually(lambda: not alive(old))


def test_repeated_swaps_under_load_and_stop_waits_for_every_drainer(rig):
    rig.control("start")
    streams = []
    held = []
    samples = Counter()
    errors = []
    finish = threading.Event()

    def hammer():
        while not finish.is_set():
            try:
                samples[rig.status()["pid"]] += 1
            except Exception as exc:
                errors.append(type(exc).__name__ + ": " + str(exc))

    workers = [threading.Thread(target=hammer) for _ in range(8)]
    for worker in workers:
        worker.start()
    closed_ms = []
    try:
        for n in range(4):
            session = f"ses_overlap_{n}"
            stream = rig.open(session)
            assert b"tick0" in stream.readline()
            streams.append(stream)
            held.append(rig.pid)
            time.sleep(0.15)
            start = time.monotonic()
            assert "handoff" in rig.control("restart").stdout
            closed_ms.append(round((time.monotonic() - start) * 1000))
            assert rig.listener_pids() == {rig.pid}
        time.sleep(0.2)
    finally:
        finish.set()
        for worker in workers:
            worker.join(10)
    assert not errors, errors[:10]
    assert all(not worker.is_alive() for worker in workers)
    assert len(samples) >= 4 and sum(samples.values()) > 100
    status = rig.control("status").stdout
    assert all(f"draining (pid {pid})" in status for pid in held)
    assert set(map(int, (rig.state / "proxy.draining.pid").read_text().split())) == set(held)
    stopper = subprocess.Popen(["bash", str(rig.code / "oc_payload_proxy.sh"), "stop"], env=rig.env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    rig.children.append(stopper)
    eventually(lambda: not rig.listener_pids())
    time.sleep(0.3)
    assert stopper.poll() is None and all(alive(pid) for pid in held)
    for gate in rig.gates.values():
        gate.release.set()
    for stream in streams:
        assert stream.read().count(b'"delta": "tick') == 11
        stream.close()
    out, err = stopper.communicate(timeout=15)
    assert stopper.returncode == 0, out + err + rig.log()
    assert not any(alive(pid) for pid in rig.pids) and not rig.listener_pids()
    rows = rig.persisted()["streams"]
    assert len(rows) == 4 and len({r["proxy_epoch"] for r in rows}) == 4
    assert len({r["exchange_id"] for r in rows}) == 4
    assert not list(rig.state.rglob("*.tmp"))
    rig.receipt("repeated-overlap-load-stop", swaps=4, requests=sum(samples.values()),
                refused_or_reset=len(errors), cut_streams=0, listener_retirement_ms=closed_ms,
                persisted_rows=len(rows), persisted_epochs=4, answering_pids=dict(samples))


def test_legacy_listener_falls_back_once_then_hands_off(rig):
    rig.control("start", extra={"TEST_LEGACY_LISTENER": "1"})
    old = rig.pid
    assert "legacy stop/start" in rig.control("restart").stdout
    assert rig.pid != old and not alive(old) and rig.status()["pid"] == rig.pid
    assert "handoff" in rig.control("restart").stdout


def test_failed_newcomer_leaves_healthy_owner_and_start_is_idempotent(rig):
    rig.control("start")
    old = rig.pid
    assert "already running" in rig.control("start").stdout
    result = rig.control("restart", extra={"TEST_START_FAILURE": "1"}, check=False)
    assert result.returncode == 17 and "FAILED" in result.stdout
    assert rig.pid == old and rig.listener_pids() == {old} and rig.status()["pid"] == old


def test_modern_listener_without_fd_broker_is_not_replaced_by_an_independent_queue(rig):
    rig.control("start", extra={"TEST_NO_FD_BROKER": "1"})
    old = rig.pid
    inode = rig.status()["listener_inode"]
    result = rig.control("restart", check=False)
    assert result.returncode == 75 and "FAILED" in result.stdout
    assert rig.pid == old and rig.listener_pids() == {old}
    assert rig.status()["listener_inode"] == inode and alive(old)


def test_actual_bind_failure_does_not_construct_or_mutate_observer_state(rig):
    rig.control("start")
    old = rig.pid
    eventually(lambda: rig.status()["observation"]["persistence_state"] == "written")
    before = {p.relative_to(rig.state): p.read_bytes() for p in rig.state.rglob("*.json")}
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", free_port()))
        occupied.listen()
        result = subprocess.run([sys.executable, str(rig.code / "oc_payload_proxy.py"), "--port", str(occupied.getsockname()[1])],
            env=rig.env, capture_output=True, text=True, timeout=5)
    assert result.returncode == 98
    after = {p.relative_to(rig.state): p.read_bytes() for p in rig.state.rglob("*.json")}
    assert after == before and rig.pid == old and rig.status()["pid"] == old


def test_twelve_model_streams_survive_one_warm_handoff(rig):
    rig.control("start")
    old = rig.pid
    inode = rig.status()["listener_inode"]
    streams = []
    try:
        for i in range(12):
            stream = rig.open(f"ses_twelve_{i}")
            assert b"tick0" in stream.readline()
            streams.append(stream)
        assert "handoff" in rig.control("restart").stdout
        assert rig.status()["listener_inode"] == inode and alive(old)
        for gate in rig.gates.values():
            gate.release.set()
        for stream in streams:
            assert stream.read().count(b'"delta": "tick') == 11
            stream.close()
        eventually(lambda: not alive(old))
        eventually(lambda: len(rig.persisted()["streams"]) == 12)
        assert len({r["exchange_id"] for r in rig.persisted()["streams"]}) == 12
        rig.receipt("twelve-model-streams", streams=12, cut_streams=0, same_listener_inode=inode, old_pid=old, new_pid=rig.pid)
    finally:
        for gate in rig.gates.values():
            gate.release.set()
        for stream in streams:
            stream.close()


def _fake_proxy_process(path, port):
    """A live process whose argv is exactly a proxy invocation at `path` for `port` (owned() reads /proc)."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(path), "--port", str(port)])


def test_proxy_owned_matches_prior_commit_and_legacy_path(rig):
    """Commit B's shell owns commit A's proxy, and the legacy checkout's: both argv shapes, and the exact port only."""
    children = []
    try:
        paths = [rig.root / "proxy" / "oc_payload_proxy.py",                       # the legacy canonical-checkout form
                 Path("/var/lib/opencode-companion/runtime/opencode-companion") / ("c" * 40) /
                 "proxy" / "oc_payload_proxy.py"]                                  # any materialized prior commit
        for path in paths:
            child = _fake_proxy_process(path, rig.port)
            children.append(child)
            rig.state.mkdir(parents=True, exist_ok=True)
            (rig.state / "proxy.pid").write_text(str(child.pid), encoding="utf-8")
            assert f"running (pid {child.pid})" in rig.control("status").stdout
        # The same argv on another port is not ours: --port is part of ownership, never the script name alone.
        other = _fake_proxy_process(paths[1], rig.port + 1)
        children.append(other)
        (rig.state / "proxy.pid").write_text(str(other.pid), encoding="utf-8")
        assert "NOT running" in rig.control("status").stdout
    finally:
        for child in children:
            child.terminate()
        for child in children:
            child.wait(timeout=5)


def test_proxy_status_endpoint_includes_source(rig):
    """GET /_proxy/status carries the exact immutable identity the running proxy captured from its snapshot."""
    rig.control("start")
    status = rig.status()
    assert status["source"] == {**rig.manifest, "mode": "published"}
    assert status["source"]["commit"] == rig.commit and status["source"]["root"] == str(rig.root)
