"""High-descriptor readiness regressions; only private sockets, never live services."""
from __future__ import annotations

from array import array
import fcntl
import json
import resource
import select
import socket
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "proxy"))
import oc_payload_proxy as proxy
import stream_observation as observation


@pytest.fixture
def high_socket():
    """Duplicate above FD_SETSIZE without filling or overwriting existing descriptors."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    assert hard == resource.RLIM_INFINITY or hard > 1024
    target = 2048 if hard == resource.RLIM_INFINITY else min(2048, hard)
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, target), hard))
    sockets = []

    def duplicate(original):
        duplicate = socket.socket(fileno=fcntl.fcntl(original, fcntl.F_DUPFD_CLOEXEC, 1024))
        sockets.append(duplicate)
        assert duplicate.fileno() >= 1024
        return duplicate

    try:
        yield duplicate
    finally:
        for channel in sockets:
            channel.close()
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.mark.parametrize("module", [proxy, observation], ids=["relay", "observation"])
@pytest.mark.parametrize("timeout_s", [0, .05])
def test_readable_above_select_limit(high_socket, module, timeout_s):
    left, right = socket.socketpair()
    with left, right:
        channel = high_socket(left)
        with pytest.raises(ValueError, match="filedescriptor out of range"):
            select.select([channel], [], [], timeout_s)
        assert module._readable(channel, timeout_s) is False
        right.sendall(b"x")
        assert module._readable(channel, timeout_s) is True
        assert channel.recv(1) == b"x"
        assert module._readable(channel, timeout_s) is False
        right.shutdown(socket.SHUT_WR)
        assert module._readable(channel, timeout_s) is True
        assert channel.recv(1) == b""


def test_client_gone_above_select_limit(high_socket):
    left, right = socket.socketpair()
    with left, right:
        relay = SimpleNamespace(connection=high_socket(left))
        # Previously ValueError was swallowed as a false client disconnect,
        # so any 429 backoff ended before its next upstream attempt.
        assert proxy.Relay._client_gone(relay) is False
        right.sendall(b"x")
        assert proxy.Relay._client_gone(relay) is False
        assert relay.connection.recv(1) == b"x"  # readiness must not consume data
        right.shutdown(socket.SHUT_WR)
        assert proxy.Relay._client_gone(relay) is True


def test_listener_broker_above_select_limit(high_socket, tmp_path):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        address = str(tmp_path / "listener")
        listener.bind(address)
        listener.listen()
        broker = proxy.ListenerBroker.__new__(proxy.ListenerBroker)
        broker.socket = high_socket(listener)
        broker.listener = listener
        broker.stopped = threading.Event()
        errors = []

        def run():
            try:
                broker._run()
            except Exception as error:
                errors.append(error)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(2)
                client.connect(address)
                message, controls, _, _ = client.recvmsg(1, socket.CMSG_SPACE(array("i").itemsize))
                received = array("i")
                for level, kind, data in controls:
                    if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
                        received.frombytes(data[:len(data) - len(data) % received.itemsize])
                try:
                    assert message == b"L" and len(received) == 1
                finally:
                    for fd in received:
                        socket.close(fd)
        finally:
            broker.stopped.set()
            thread.join(2)
        assert not thread.is_alive() and not errors


@pytest.mark.parametrize("request_first", [False, True], ids=["passive", "revision"])
def test_live_endpoint_above_select_limit(high_socket, tmp_path, request_first):
    store = observation.ObservationStore(tmp_path / "state")
    accepted = []

    class HighListener:
        def fileno(self):
            return listener.fileno()

        def accept(self):
            channel, address = listener.accept()
            with channel:
                high = high_socket(channel)
            accepted.append(high.fileno())
            return high, address

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as original:
        address = str(tmp_path / "observation")
        original.bind(address)
        original.listen()
        listener = high_socket(original)
        store.live_socket = HighListener()
        thread = threading.Thread(target=store._serve_live, daemon=True)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(2)
            client.connect(address)
            if request_first:
                revision = [store.transport_revision, store.enrichment_revision,
                            store.health["worker_state"], store.health.get("worker_failure"),
                            store.health["coverage"]]
                client.sendall(json.dumps({"since": revision}).encode())
            thread.start()
            try:
                chunks = []
                while chunk := client.recv(65536):
                    chunks.append(chunk)
                payload = json.loads(b"".join(chunks))
                assert payload["proxy_epoch"] == store.epoch
                if request_first:
                    assert payload["unchanged"] is True
                else:
                    assert payload["streams"] == []
            finally:
                store.live_stopped.set()
                client.shutdown(socket.SHUT_WR)
                thread.join(2)
        assert not thread.is_alive()
        assert accepted and min(accepted) >= 1024
