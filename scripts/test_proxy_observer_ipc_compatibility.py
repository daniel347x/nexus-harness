"""Real private AF_UNIX rolling IPC, with historical send-first/passive actors.

No production endpoint, credentials, model call or wall-clock throughput bar.
Actor barriers establish order; fixture waits diagnose failures, not work expiry.
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import inspect
import json
import multiprocessing
import os
from pathlib import Path
import select
import socket
import struct
import sys
import threading
import uuid

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import stream_observation as observation
from stream_observation import ObservationStore, live_observation_address
from proxy_observation_legacy_fixture import LegacyObservationStore, RevisionObservationStore
from test_oc_stream_observation import frame, row
from test_proxy_observer_overlap import queue_exchange, read_snapshot, wait_for


REQUEST_PREFIX = b"\0oc-stream-request/"
PAIRS = [
    (LegacyObservationStore, LegacyObservationStore),
    (ObservationStore, LegacyObservationStore),
    (LegacyObservationStore, ObservationStore),
    (ObservationStore, ObservationStore),
    (RevisionObservationStore, ObservationStore),
    (ObservationStore, RevisionObservationStore),
    (RevisionObservationStore, RevisionObservationStore),
]
PAIR_IDS = ["old_old_control", "new_reader_old_server", "old_reader_new_server", "new_new",
            "revision_reader_new_server", "new_reader_revision_server", "revision_control"]


def source_snapshot(store):
    return {"schema": 2, "proxy_epoch": store.epoch, "final": False,
            "writer": {**store._writer(), "live_observation": True}, "streams": []}


def attach(reader, source):
    reader.epoch_snapshots = {source.epoch: source_snapshot(source)}


def populate(store, count):
    if not count:
        return None
    witness = queue_exchange(store, data=frame("response.completed", response={"id": "resp_fixture"}))
    original = witness.cell
    for n in range(1, count):
        key = (f"{store.epoch}:history_{n}", 1)
        store.transport[key] = {**original, "exchange_id": key[0], "session_id": f"ses_history_{n}"}
    return witness


def receive(channel):
    chunks = []
    while chunk := channel.recv(65536):
        chunks.append(chunk)
    return json.loads(b"".join(chunks))


@pytest.mark.parametrize("reader_type,server_type", PAIRS, ids=PAIR_IDS)
@pytest.mark.parametrize("count", [0, 1619], ids=["empty", "accumulated"])
def test_supported_rolling_pairs_keep_complete_original_facts(tmp_path, reader_type, server_type, count):
    source = server_type(tmp_path / "state")
    source.health = {**source.health, "worker_state": "observing"}
    populate(source, count)
    source._start_live()
    reader = reader_type(source.state_dir, native_root=source.native_root)
    attach(reader, source)
    try:
        reader._sync_live_epochs()
        assert source.epoch in reader.live_snapshots, "complete supported replies must not disappear on a close reset"
        assert "live_observation_unavailable" not in reader.health["coverage"]
        assert len(reader.foreign_live) == count
        assert all(r["proxy_epoch"] == source.epoch and r["proxy_pid"] == source.pid
                   for r in reader.foreign_live.values())
        assert not reader.transport and not reader.retained, "live projection is not durable adoption"
        reader._persist()
        assert read_snapshot(reader)["streams"] == [], "only the original writes original rows"
    finally:
        source.finish(); reader.finish()


def test_fixture_legacy_methods_are_pinned_source_not_a_relabelled_handshake():
    expected = {"_serve_live": "912a3345fad72963971e661cac1781083dc696cead1a09e65e89092f79ff3cbe",
                "_sync_live_epochs": "b0012dd1689260d8eaa54c7f88edce3b8da0268a7a6dae81e26a779d1a4860cb"}
    actual = {name: hashlib.sha256(inspect.getsource(getattr(LegacyObservationStore, name)).encode()).hexdigest()
              for name in expected}
    assert actual == expected
    assert "sendall" not in inspect.getsource(LegacyObservationStore._sync_live_epochs)
    assert "recv(" not in inspect.getsource(LegacyObservationStore._serve_live)
    for name, expected_hash in {"_serve_live": "77b7bf1fcab40d0c4f5afe9174886ac948346881b51bdaa848325df82d45fad5",
                               "_sync_live_epochs": "4ba45430af1aa1846b8ff236d4e48556616a1e068a711b8751e836c6d2c5a6c7"}.items():
        assert hashlib.sha256(inspect.getsource(getattr(RevisionObservationStore, name)).encode()).hexdigest() == expected_hash
    print("legacy IPC source hashes", actual)


class SocketView:
    """Barrier/trace adapter only: all I/O and credentials remain real sockets."""
    def __init__(self, channel, *, before_recv=None, before_send=None, reset=None):
        self.channel = channel
        self.before_recv, self.before_send, self.reset = before_recv, before_send, reset

    def __getattr__(self, name):
        return getattr(self.channel, name)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.channel.close()

    def recv(self, *args):
        if self.before_recv:
            self.before_recv()
        try:
            return self.channel.recv(*args)
        except ConnectionResetError:
            if self.reset is not None:
                self.reset.append(True)
            raise

    def sendall(self, *args):
        if self.before_send:
            self.before_send()
        return self.channel.sendall(*args)


class ListenerView:
    def __init__(self, listener, wrap):
        self.listener, self.wrap = listener, wrap

    def __getattr__(self, name):
        return getattr(self.listener, name)

    def accept(self):
        channel, address = self.listener.accept()
        return self.wrap(channel), address


def test_declared_revision_reuse_waits_for_split_request_not_history_and_refreshes_health(tmp_path, monkeypatch):
    when = [1_800_000_000_000]
    source = ObservationStore(tmp_path / "state", clock=lambda: when[0])
    source.health = {**source.health, "worker_state": "observing"}
    populate(source, 1619)
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    attach(reader, source)
    try:
        # Initial availability is setup, not the measured revision schedule.
        # A qualified unavailable poll creates no cache; require an actual
        # validated reply before dereferencing it. Exercise that boundary with
        # a genuinely absent private endpoint, not a longer product timeout.
        reader._sync_live_epochs()
        assert source.epoch not in reader.live_snapshots and "live_observation_unavailable" in reader.health["coverage"]
        source._start_live()
        wait_for(lambda: (reader._sync_live_epochs() or source.epoch in reader.live_snapshots),
                 message="validated original reply before the measured revision schedule")
        previous = reader.live_snapshots[source.epoch]
        projected = []
        original_project = source._project
        monkeypatch.setattr(source, "_project", lambda *args: (projected.append(True), original_project(*args))[1])
        receiving, second_recv = threading.Event(), threading.Event()
        recv_calls = []
        def before_recv():
            recv_calls.append(True)
            (receiving if len(recv_calls) == 1 else second_recv).set()
        source.live_socket = ListenerView(source.live_socket, lambda channel: SocketView(channel, before_recv=before_recv))
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.bind(REQUEST_PREFIX + str(uuid.uuid4()).encode())
            client.connect(live_observation_address(source.state_dir, source.epoch))
            assert receiving.wait(5), "server must explicitly recognize request framing before projection"
            assert not projected
            request = (json.dumps({"since": previous["revision"]}) + "\n").encode()
            client.sendall(request[:5])
            assert second_recv.wait(5)
            assert not projected, "a fragmented request must not trigger whole-history fallback"
            source.jobs.put(("request", ("invented", b"{}")))
            when[0] += 17
            source.health = {**source.health, "job_failure": {"exception_type": "ValueError",
                "location": "_consume.request", "failed_at_ms": when[0], "count": 1}}
            client.sendall(request[5:])
            payload = receive(client)
        assert payload["unchanged"] and "streams" not in payload and not projected
        assert payload["observation"]["progress"]["oldest_pending_age_ms"] == 17
        assert payload["writer"]["job_failure"]["count"] == 1
        reader._sync_live_epochs()
        observed = reader.health["sources"][0]
        assert observed["progress"]["queued_jobs"] == source.jobs.snapshot()["queued_jobs"]
        assert observed["job_failure"]["count"] == 1 and "observer_processing_error" in observed["coverage"]
        assert not projected, "both unchanged polls skip every accumulated stream projection"
        witness = queue_exchange(source, session="ses_changed")
        reader._sync_live_epochs()
        assert (witness.base["exchange_id"], 1) in reader.foreign_live and len(projected) == 1620
    finally:
        source.finish(); reader.finish()


def test_unmarked_revision_request_sent_after_projection_cannot_reset_old_reader(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state")
    source.health = {**source.health, "worker_state": "observing"}
    populate(source, 1)
    projected, release = threading.Event(), threading.Event()
    original = source._project
    def held(*args):
        projected.set()
        assert release.wait(5)
        return original(*args)
    monkeypatch.setattr(source, "_project", held)
    source._start_live()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(live_observation_address(source.state_dir, source.epoch))
            assert projected.wait(5), "unnamed passive clients must reach projection without sending a request"
            # The server already chose send-first, so this old revision request
            # is necessarily late, not a lucky accept/send scheduling race.
            client.sendall(b'{"since": null}')
            release.set()
            assert len(receive(client)["streams"]) == 1, "old client reads through EOF without a reset handler"
    finally:
        release.set(); source.finish()


def test_predeclaration_revision_request_already_queued_reuses_without_projection(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state")
    source.health = {**source.health, "worker_state": "observing"}
    populate(source, 1619)
    projected = []
    original = source._project
    monkeypatch.setattr(source, "_project", lambda *args: (projected.append(True), original(*args))[1])
    source.live_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    source.live_socket.bind(live_observation_address(source.state_dir, source.epoch))
    source.live_socket.listen()
    revision = [source.transport_revision, source.enrichment_revision, "observing", None, []]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(live_observation_address(source.state_dir, source.epoch))
            client.sendall(json.dumps({"since": revision}).encode())
            # Causal request-before-accept control for already-running unmarked
            # revision peers. They do not know the new source-address declaration.
            source.live_thread = threading.Thread(target=source._serve_live)
            source.live_thread.start()
            payload = receive(client)
        assert payload["unchanged"] and "streams" not in payload and not projected
    finally:
        source.finish()


def test_declared_client_that_never_requests_does_not_retire_endpoint(tmp_path):
    source = ObservationStore(tmp_path / "state")
    source.live_socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    source.live_socket.bind(live_observation_address(source.state_dir, source.epoch))
    source.live_socket.listen()
    closed = threading.Event()
    class IdleChannel(SocketView):
        def __exit__(self, *args):
            super().__exit__(*args)
            closed.set()
    real_listener = source.live_socket
    source.live_socket = ListenerView(real_listener, IdleChannel)
    source.live_thread = threading.Thread(target=source._serve_live)
    source.live_thread.start()
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.bind(REQUEST_PREFIX + str(uuid.uuid4()).encode())
            client.connect(live_observation_address(source.state_dir, source.epoch))
            assert closed.wait(5), "the pre-existing observation-only timeout releases a stalled request"
            assert client.recv(65536) == b""
        source.live_socket = real_listener
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(live_observation_address(source.state_dir, source.epoch))
            assert receive(client)["proxy_epoch"] == source.epoch
        assert source.health["worker_state"] != "failed" and source.live_thread.is_alive()
    finally:
        source.finish()


@pytest.mark.parametrize("schedule", ["stalled_recovery", "exact_source_ack"])
def test_actual_legacy_source_keeps_scoped_recovery_and_exact_ack_contracts(tmp_path, monkeypatch, capsys, schedule):
    # Reuse the maintained causal schedules with just the first source's IPC
    # methods pinned old. This tests recovery/acknowledgement, not only transport.
    import test_proxy_observer_live_proofs as proofs
    import test_proxy_observer_scheduling as scheduling
    target = scheduling if schedule == "stalled_recovery" else proofs
    instances = []
    def store(*args, **kwargs):
        instance = (LegacyObservationStore if not instances else ObservationStore)(*args, **kwargs)
        instances.append(instance)
        return instance
    monkeypatch.setattr(target, "ObservationStore", store)
    if schedule == "stalled_recovery":
        scheduling.test_continuing_old_stalled_peer_needs_share_actual_recovery_without_primary_replay(
            tmp_path, monkeypatch, capsys)
    else:
        proofs.test_live_only_resolution_waits_for_exact_source_ack_and_cached_view_cannot_resurrect(
            tmp_path, monkeypatch)
    assert isinstance(instances[0], LegacyObservationStore)
    assert all(instance.live_thread is None for instance in instances)


@contextmanager
def scripted_endpoint(source, replies):
    """Unread request gives a genuine Linux close reset, after exact reply bytes."""
    errors = []
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(live_observation_address(source.state_dir, source.epoch))
    listener.listen()
    listener.settimeout(5)
    def serve():
        try:
            for reply in replies:
                channel, _ = listener.accept()
                with channel:
                    channel.settimeout(5)
                    assert select.select([channel], [], [], 5)[0], "fixture needs the real unread client request"
                    channel.sendall(reply)
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=serve)
    thread.start()
    try:
        yield
    finally:
        thread.join(6)
        listener.close()
        assert not thread.is_alive() and not errors, errors


def reply(source, *, streams=None, **fields):
    return {**source_snapshot(source), "streams": streams if streams is not None else [],
            "as_of_ms": source.clock(), **fields}


@pytest.mark.parametrize("ending", ["complete", "partial", "malformed", "trailing", "wrong_revision", "bad_streams", "bad_row", "bad_coverage"])
def test_reset_boundary_accepts_only_complete_valid_json_and_qualifies_cached_facts(tmp_path, monkeypatch, ending):
    source = ObservationStore(tmp_path / "state")
    witness = populate(source, 1)
    payload = reply(source, streams=[source._project(witness.cell, None, source.clock())], revision=[1])
    good = json.dumps(payload).encode()
    variant = {"complete": good, "partial": good[:-1], "malformed": b'{"schema": !}',
               "trailing": good + b" trailing invalid data", "wrong_revision": json.dumps(
                   reply(source, unchanged=True, revision=[2])).encode(),
               "bad_streams": json.dumps(reply(source, streams="invalid")).encode(),
               "bad_row": json.dumps(reply(source, streams=[{}])).encode(),
               "bad_coverage": json.dumps(reply(source, streams=[{**payload["streams"][0], "coverage": [{}]}])).encode()}[ending]
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    attach(reader, source)
    resets = []
    real_socket = socket.socket
    try:
        with scripted_endpoint(source, [good, variant]):
            monkeypatch.setattr(observation.socket, "socket", lambda *args, **kw: SocketView(real_socket(*args, **kw), reset=resets))
            reader._sync_live_epochs()
            assert source.epoch in reader.live_snapshots, "the complete control must validate before fault injection"
            cached = reader.live_snapshots[source.epoch]
            reader._sync_live_epochs()
        assert len(resets) == 2, "the regression must exercise real complete/partial close resets"
        assert len(reader.foreign_live) == 1
        actual = next(iter(reader.foreign_live.values()))
        assert ("live_observation_unavailable" in actual["coverage"]) == (ending != "complete")
        if ending != "complete":
            assert reader.live_snapshots[source.epoch] is cached, "invalid bytes cannot replace last valid original facts"
    finally:
        source.finish(); reader.finish()


@pytest.mark.parametrize("fault", ["schema", "epoch", "pid", "start_ticks", "missing_streams", "uncached_unchanged"])
def test_response_incarnation_and_uncached_revision_are_not_invented(tmp_path, fault):
    source = ObservationStore(tmp_path / "state")
    payload = reply(source)
    if fault == "schema":
        payload["schema"] = 3
    elif fault == "epoch":
        payload["proxy_epoch"] = str(uuid.uuid4())
    elif fault in ("pid", "start_ticks"):
        payload["writer"] = {**payload["writer"], fault: payload["writer"][fault] + 1}
    elif fault == "missing_streams":
        del payload["streams"]
    else:
        payload.update(unchanged=True, revision=[1])
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    attach(reader, source)
    try:
        with scripted_endpoint(source, [json.dumps(payload).encode()]):
            reader._sync_live_epochs()
        assert not reader.live_snapshots and not reader.foreign_live
        assert "live_observation_unavailable" in reader.health["coverage"]
    finally:
        source.finish(); reader.finish()


def test_unavailable_endpoint_keeps_last_facts_and_final_authority_supersedes_cache(tmp_path):
    source = ObservationStore(tmp_path / "state")
    source.health = {**source.health, "worker_state": "observing"}
    populate(source, 1); source._start_live()
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    attach(reader, source)
    try:
        reader._sync_live_epochs()
        assert len(reader.foreign_live) == 1
        source.finish()
        reader._sync_live_epochs()
        assert len(reader.foreign_live) == 1 and "live_observation_unavailable" in reader.health["coverage"]
        reader.epoch_snapshots[source.epoch]["final"] = True
        reader._sync_live_epochs()
        assert not reader.foreign_live and not reader.live_snapshots
    finally:
        source.finish(); reader.finish()


def rejected_peer_endpoint(address, report):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(address); listener.listen(); listener.settimeout(5)
        report.send({"pid": os.getpid(), "uid": os.getuid(), "start_ticks": observation.process_start_ticks(os.getpid())})
        channel, _ = listener.accept()
        with channel:
            channel.settimeout(5)
            report.send({"client_bytes": len(channel.recv(65536))})
    report.close()


@pytest.mark.parametrize("fault", ["pid", "uid", "start_ticks"])
def test_real_socket_credentials_and_connect_time_start_witness_precede_request(tmp_path, monkeypatch, fault):
    source = ObservationStore(tmp_path / "state")
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    parent, child_pipe = multiprocessing.get_context("fork").Pipe()
    child = multiprocessing.get_context("fork").Process(target=rejected_peer_endpoint,
        args=(live_observation_address(source.state_dir, source.epoch), child_pipe))
    child.start(); child_pipe.close()
    try:
        assert parent.poll(5)
        identity = parent.recv()
        assert identity["pid"] == child.pid and identity["uid"] == os.getuid()
        data = source_snapshot(source)
        data["writer"].update(pid=identity["pid"], start_ticks=identity["start_ticks"])
        if fault == "pid":
            # Both processes really live; only the endpoint's exact owner differs.
            data["writer"].update(pid=os.getpid(), start_ticks=observation.process_start_ticks(os.getpid()))
        elif fault == "uid":
            actual_uid = os.getuid()
            monkeypatch.setattr(observation.os, "getuid", lambda: actual_uid + 1)
        else:
            original = observation.process_start_ticks
            calls = []
            def reused_after_alive_check(pid):
                calls.append(pid)
                return original(pid) + (len(calls) > 1)
            monkeypatch.setattr(observation, "process_start_ticks", reused_after_alive_check)
        reader.epoch_snapshots = {source.epoch: data}
        reader._sync_live_epochs()
        assert not reader.live_snapshots and "live_observation_unavailable" in reader.health["coverage"]
        assert parent.poll(5) and parent.recv() == {"client_bytes": 0}, "identity failure cannot send a request"
        child.join(5)
        assert child.exitcode == 0
        print("private credential fixture", {**identity, "fault": fault, "exit": child.exitcode})
    finally:
        parent.close()
        if child.is_alive():
            child.terminate(); child.join(5)  # exact owned fixture only
        source.finish(); reader.finish()


def test_server_same_user_check_rejects_without_retiring_endpoint(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state")
    source._start_live()
    actual_uid = os.getuid()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(observation.os, "getuid", lambda: actual_uid + 1)
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(5)
                client.connect(live_observation_address(source.state_dir, source.epoch))
                assert client.recv(65536) == b""
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(live_observation_address(source.state_dir, source.epoch))
            assert receive(client)["proxy_epoch"] == source.epoch
    finally:
        source.finish()


def test_stopped_reader_does_not_own_physical_publication_fifo_or_later_observation(tmp_path, monkeypatch):
    source = ObservationStore(tmp_path / "state").start()
    reader = ObservationStore(source.state_dir, native_root=source.native_root)
    send_entered, release_send = threading.Event(), threading.Event()
    send_finished, send_errors = threading.Event(), []
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    retired = threading.Event()
    finish_thread = None
    try:
        wait_for(lambda: source.health["worker_state"] == "observing")
        populate(source, 1619)
        class StoppedChannel(SocketView):
            def sendall(self, *args):
                send_entered.set()
                assert release_send.wait(10)
                try:
                    return self.channel.sendall(*args)
                except OSError as exc:
                    send_errors.append(type(exc).__name__)
                    raise
                finally:
                    send_finished.set()
        def wrap(channel):
            channel.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
            return StoppedChannel(channel)
        real_listener = source.live_socket
        source.live_socket = ListenerView(real_listener, wrap)
        client.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        client.connect(live_observation_address(source.state_dir, source.epoch))
        assert send_entered.wait(5)
        witness = queue_exchange(source, session="ses_while_reader_stopped", data=frame("response.completed"))
        assert row(source, witness)["relay_phase"] == "normal_end", "IPC cannot own physical ending publication"
        wait_for(lambda: source.jobs.empty() and source.jobs.snapshot()["in_flight"] is None)
        assert row(source, witness)["semantic"]["terminal_type"] == "response.completed"
        assert not release_send.is_set(), "own FIFO completed while IPC send was still blocked"
        source.live_socket = real_listener  # only the already accepted channel stays stopped
        release_send.set()
        # A later successful poll must follow the actual blocked-send failure,
        # not a sleep chosen near the observation-only timeout.
        assert send_finished.wait(5) and send_errors == ["TimeoutError"]
        attach(reader, source)
        reader._sync_live_epochs()
        assert source.epoch in reader.live_snapshots and "live_observation_unavailable" not in reader.health["coverage"]
        assert (witness.base["exchange_id"], 1) in reader.foreign_live
        finish_thread = threading.Thread(target=lambda: (source.finish(), retired.set()))
        finish_thread.start()
        assert retired.wait(5)
        assert read_snapshot(source)["final"] and not source.worker.is_alive()
    finally:
        release_send.set(); client.close()
        if finish_thread:
            finish_thread.join(5)
        source.finish(); reader.finish()
