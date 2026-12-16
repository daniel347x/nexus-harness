"""Offline checks for the retained plain host transport; retired quota/cap readers are gone."""
from pathlib import Path
import json
import struct

import pytest

import oc_backend as B


class Client:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def call(self, method, **params):
        self.calls.append((method, params))
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


@pytest.mark.parametrize('wait', [False, True])
def test_absent_socket_is_not_sent_without_retry(tmp_path, monkeypatch, wait):
    attempts, closed = [], []

    class Socket:
        def connect(self, path):
            attempts.append(path)
            raise FileNotFoundError(path)
        def close(self):
            closed.append(True)

    monkeypatch.setattr(B.socket, 'socket', lambda *args: Socket())
    with pytest.raises(B._HostNotSent):
        B._UnixSocketClient(tmp_path / 'absent.sock').request('health', connect_wait=wait)
    assert attempts == [str(tmp_path / 'absent.sock')] and closed == [True]


def test_real_absent_socket_returns_named_not_sent(tmp_path):
    with pytest.raises(B._HostNotSent):
        B._UnixSocketClient(tmp_path / 'absent.sock')._connect(wait=True)


def test_connect_checks_the_single_health_reply(tmp_path):
    good = Client({'protocol_version': 1, 'seat_interface': B.SEAT_INTERFACE})
    host = B.connect(tmp_path / 'host.sock', client=good)
    assert host.health['seat_interface'] == B.SEAT_INTERFACE
    assert good.calls == [('health', {})]
    with pytest.raises(B.SeatError, match='unknown protocol'):
        B.connect(tmp_path / 'host.sock', client=Client({'protocol_version': 2}))
    with pytest.raises(B.SeatError) as error:
        B.connect(tmp_path / 'host.sock', client=Client({'protocol_version': 1}))
    assert error.value.exit_code == B.EXIT_NO_HOST


@pytest.mark.parametrize('failure,lost,code', [
    (B._HostNotSent(FileNotFoundError()), False, B.EXIT_NO_HOST),
    (B._HostReplyLost('reply lost'), True, B.EXIT_UNKNOWN),
    (BrokenPipeError(), True, B.EXIT_UNKNOWN),
    (B._HostRpcError('named refusal', error={'code': 'refused', 'message': 'named refusal', 'extra': None}),
     False, B.EXIT_ERROR),
])
def test_failures_keep_their_transport_meaning(tmp_path, failure, lost, code):
    client = Client(failure)
    with pytest.raises(B.SeatError) as error:
        B.HostConnection(tmp_path / 'host.sock', client).call('send')
    assert error.value.lost is lost and error.value.exit_code == code
    assert client.calls == [('send', {})]


def test_possible_write_loss_never_reconnects(tmp_path, monkeypatch):
    connections, writes = [], []

    class Socket:
        def connect(self, path):
            connections.append(path)
        def sendall(self, data):
            writes.append(data)
        def recv(self, length):
            return b''
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass

    monkeypatch.setattr(B.socket, 'socket', lambda *args: Socket())
    with pytest.raises(B._HostReplyLost):
        B._UnixSocketClient(tmp_path / 'host.sock').request('send', connect_wait=True, text='one message')
    assert len(connections) == len(writes) == 1


def test_named_reader_gap_is_reported_once(tmp_path):
    from claude_headless.client import HostError
    from claude_headless.errors import READER_UNAVAILABLE

    client = Client(HostError('reader gap', code=READER_UNAVAILABLE))
    with pytest.raises(B.SeatError) as error:
        B.HostConnection(tmp_path / 'host.sock', client, wait=True).call('state')
    assert error.value.exit_code == B.EXIT_UNKNOWN and not error.value.lost
    assert client.calls == [('state', {})]
