"""Exercise the real viewer probes with isolated connected peers, never the live pane."""
import scratch_settings  # noqa: F401
from contextlib import ExitStack, contextmanager
import errno
import fcntl
import os
from pathlib import Path
import select
import socket
import struct
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server  # noqa: E402


@contextmanager
def _connected_pair(*, high=False, tcp=False):
    """Own both ends; move only the observed end to a free high descriptor when requested."""
    with ExitStack() as cleanup:
        if tcp:
            listener = cleanup.enter_context(socket.socket())
            listener.settimeout(2)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            peer = cleanup.enter_context(socket.create_connection(listener.getsockname(), timeout=2))
            connection, _ = listener.accept()
            cleanup.enter_context(connection)
            listener.close()
        else:
            connection, peer = socket.socketpair()
            cleanup.enter_context(connection)
            cleanup.enter_context(peer)
        if high:
            descriptor = fcntl.fcntl(connection, fcntl.F_DUPFD_CLOEXEC, 1024)
            try:
                moved = socket.socket(fileno=descriptor)
            except BaseException:
                os.close(descriptor)
                raise
            cleanup.enter_context(moved)
            connection.close()
            connection = moved
            assert connection.fileno() >= 1024
        else:
            assert 0 <= connection.fileno() < 1024
        connection.settimeout(2)
        yield connection, peer


def _wait_ready(connection, mask):
    """Bound only the test's wait for its own peer event, not the production probe."""
    poller = select.poll()
    poller.register(connection, mask)
    events = poller.poll(1000)
    assert events and events[0][0] == connection.fileno()
    assert events[0][1] & mask, events
    return events[0][1]


class _PeekWitness:
    """Forward to the genuine socket while recording peeks and their actual errors."""

    def __init__(self, connection):
        self.connection = connection
        self.peeks = []
        self.errors = []

    def fileno(self):
        return self.connection.fileno()

    def recv(self, *args):
        self.peeks.append(args)
        try:
            return self.connection.recv(*args)
        except (OSError, ValueError) as error:
            self.errors.append(error)
            raise


@pytest.fixture(params=[False, True], ids=['below-1024', 'at-or-above-1024'])
def peer_pair(request):
    with _connected_pair(high=request.param) as pair:
        yield pair


@pytest.fixture(params=[('_client_gone', False), ('_history_connected', True)],
                ids=['client-gone', 'history-connected'])
def probe(request):
    name, present = request.param
    return getattr(server.Handler, name), present


def test_an_open_peer_is_present(peer_pair, probe):
    connection, peer = peer_pair
    method, present = probe
    assert peer.getpeername() == connection.getsockname()
    assert method(SimpleNamespace(connection=connection)) is present


def test_real_peer_eof_is_gone(peer_pair, probe):
    connection, peer = peer_pair
    method, present = probe
    peer.shutdown(socket.SHUT_WR)
    _wait_ready(connection, select.POLLIN)
    assert connection.recv(1, socket.MSG_PEEK) == b''
    assert method(SimpleNamespace(connection=connection)) is not present


def test_peek_leaves_pending_bytes_unconsumed(probe):
    method, present = probe
    with _connected_pair() as (connection, peer):
        peer.sendall(b'payload')
        _wait_ready(connection, select.POLLIN)
        assert method(SimpleNamespace(connection=connection)) is present
        assert connection.recv(7) == b'payload'


def test_buffered_bytes_before_eof_are_present_until_consumed(probe):
    method, present = probe
    with _connected_pair() as (connection, peer):
        peer.sendall(b'payload')
        peer.close()
        _wait_ready(connection, select.POLLHUP)
        assert method(SimpleNamespace(connection=connection)) is present
        assert connection.recv(7) == b'payload'
        assert method(SimpleNamespace(connection=connection)) is not present


def test_closed_socket_keeps_the_caught_error_answer(probe):
    method, present = probe
    with _connected_pair() as (connection, _):
        connection.close()
        assert connection.fileno() == -1
        assert method(SimpleNamespace(connection=connection)) is not present


def test_stale_descriptor_keeps_the_caught_error_answer(probe):
    method, present = probe
    with _connected_pair() as (connection, _):
        # No descriptor is opened between closing our end and probing its stale wrapper.
        stale = socket.socket(fileno=connection.fileno())
        connection.close()
        try:
            assert method(SimpleNamespace(connection=stale)) is not present
        finally:
            stale.detach()  # The wrapper must never close a possibly reused descriptor.


def test_reset_peer_keeps_the_caught_error_answer(probe):
    method, present = probe
    with _connected_pair(tcp=True) as (connection, peer):
        witness = _PeekWitness(connection)
        peer.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
        peer.close()
        _wait_ready(connection, select.POLLERR)
        assert method(SimpleNamespace(connection=witness)) is not present
        assert witness.peeks == [(1, socket.MSG_PEEK)]
        assert len(witness.errors) == 1
        assert witness.errors[0].errno == errno.ECONNRESET


@pytest.mark.parametrize('normal_bytes', [False, True], ids=['urgent-only', 'urgent-and-normal'])
def test_urgent_data_preserves_each_probes_exceptional_policy(probe, normal_bytes):
    method, present = probe
    with _connected_pair(tcp=True) as (connection, peer):
        witness = _PeekWitness(connection)
        if normal_bytes:
            peer.sendall(b'payload')
            _wait_ready(connection, select.POLLIN)
        assert peer.send(b'!', socket.MSG_OOB) == 1
        _wait_ready(connection, select.POLLPRI)
        assert method(SimpleNamespace(connection=witness)) is False
        # History rejects urgent data before peeking; the client probe ignores urgent data.
        assert witness.peeks == ([(1, socket.MSG_PEEK)] if normal_bytes and not present else [])
        assert witness.errors == []
        if normal_bytes:
            assert connection.recv(7) == b'payload'
