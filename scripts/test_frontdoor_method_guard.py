"""A first packet whose 'method' is not a string is a typed refusal, never a TypeError in the front door.

A packet read off the wire is checked only for being a JSON object. A dict (or list, number or None) 'method' then
reached ``method in READER_VERBS`` (reader.py), ``method in CATALOG_VERBS`` (frontdoor.py) and the send/steer
comparison in ``Host.connection``, each raising ``TypeError: unhashable type: 'dict'`` and killing the request with no
answer at all. Every admission path now answers the same typed ``invalid_request`` envelope and logs who sent it.
"""
import asyncio
import json
import os
import socket
import struct
import time
from types import SimpleNamespace

import pytest

from claude_headless import errors, frontdoor, host as host_module, reader

BAD_METHODS = [{'nested': 1}, ['a', 'b'], 7, None]


def _framed(packet):
    payload = json.dumps(packet).encode('utf-8')
    return struct.pack('!Q', len(payload)) + payload


def _reply(data):
    assert isinstance(data, (bytes, bytearray)) and len(data) >= 8, data
    (length,) = struct.unpack('!Q', bytes(data[:8]))
    return json.loads(bytes(data[8:8 + length]))


def _read_reply(sock):
    """Everything the peer writes before it closes: one framed reply."""
    chunks = []
    sock.settimeout(10)
    while True:
        try:
            chunk = sock.recv(1 << 16)
        except socket.timeout:
            break
        if not chunk:
            break
        chunks.append(chunk)
    return _reply(b''.join(chunks))


def _assert_invalid_request(reply):
    assert reply['ok'] is False
    assert reply['error'] == 'ValueError'
    assert reply['code'] == errors.INVALID_REQUEST
    assert 'must be a string' in reply['message']


class _Writer:
    """The little of an asyncio StreamWriter FrontDoor.take uses before it routes."""

    def __init__(self):
        self.written = bytearray()

    def write(self, data):
        self.written.extend(data)

    def get_extra_info(self, name):
        return SimpleNamespace(fileno=lambda: -1)


@pytest.mark.parametrize('method', BAD_METHODS)
def test_reader_bound_never_hashes_a_non_string_method(method):
    assert reader.reader_bound({'method': method}) is False
    assert reader.reader_bound({'method': 'list', 'params': {}}) is True
    assert reader.reader_bound({'method': 'antigravity', 'params': {'operation': 'state'}}) is True


@pytest.mark.parametrize('method', BAD_METHODS)
def test_first_packet_carries_the_packet_and_peer_pid_for_a_non_string_method(method):
    server, client = socket.socketpair()
    try:
        client.sendall(_framed({'method': method, 'caller': 'tester'}))
        kind, value = frontdoor.first_packet(server)
    finally:
        server.close()
        client.close()
    assert kind == 'invalid_method'
    packet, peer_pid = value
    assert packet == {'method': method, 'caller': 'tester'}
    assert peer_pid == os.getpid()
    # A string method is still the ordinary admission.
    server, client = socket.socketpair()
    try:
        client.sendall(_framed({'method': 'list', 'params': {}}))
        kind, value = frontdoor.first_packet(server)
    finally:
        server.close()
        client.close()
    assert kind == 'packet' and value[0] == {'method': 'list', 'params': {}}


@pytest.mark.parametrize('method', BAD_METHODS)
def test_front_door_route_and_take_answer_and_log(method, capsys):
    door = frontdoor.FrontDoor(SimpleNamespace(reader=None, catalog=None))
    packet = {'method': method, 'caller': 'tester'}
    _assert_invalid_request(_reply(door.route(packet, False, -1, time.monotonic())))
    writer = _Writer()
    assert door.take(packet, None, writer) is True
    _assert_invalid_request(_reply(writer.written))
    err = capsys.readouterr().err
    assert f"caller='tester'" in err and f'method_type={type(method).__name__}' in err


def test_the_core_accept_answers_and_closes_on_a_non_string_method(tmp_path, capsys):
    path = str(tmp_path / 'host.sock')
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(8)
    listener.setblocking(False)
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    client.connect(path)
    client.sendall(_framed({'method': {'nested': 1}, 'caller': 'tester'}))
    door = frontdoor.FrontDoor(SimpleNamespace(reader=None, catalog=None))
    door.make = lambda *args, **kwargs: pytest.fail('a whole small reply is sent on the socket, no transport')
    try:
        door._accept(listener)
        reply = _read_reply(client)
    finally:
        listener.close()
        client.close()
    _assert_invalid_request(reply)
    assert door.accepted['in_pass'] == 1
    err = capsys.readouterr().err
    assert "caller='tester'" in err and 'method_type=dict' in err and f'peer_pid={os.getpid()}' in err


def test_the_door_answers_and_closes_on_a_non_string_method(tmp_path, capsys):
    core, core_peer = socket.socketpair()
    door = frontdoor._Door(core)
    door.client, door.server = socket.socketpair()
    try:
        door.client.sendall(_framed({'method': [1, 2], 'caller': 'tester'}))
        door._admit(door.server, check_uid=False)
        _assert_invalid_request(_read_reply(door.client))
        door.client, door.server = socket.socketpair()
        door.server.setblocking(False)  # as first_packet leaves every door connection
        door._route(door.server, {'method': 7, 'caller': 'tester'}, b'{"method":7}', False, time.monotonic())
        _assert_invalid_request(_read_reply(door.client))
    finally:
        for sock in (door.client, door.server, core_peer):
            sock.close()
        door.selector.close()
        core.close()
    err = capsys.readouterr().err
    assert err.count("caller='tester'") == 2
    assert 'method_type=list' in err and 'method_type=int' in err


def test_host_connection_answers_and_closes_on_a_non_string_method(tmp_path, capsys):
    """The slow path (a host with no front door): the loop reads the packet, and the core answers the typed refusal."""
    dispatched = []

    async def scenario():
        async def handle(stream_reader, writer):
            await host_module.Host.connection(stub, stream_reader, writer,
                                              {'method': {'nested': 1}, 'caller': 'tester'})
        stub = type('Stub', (), {
            'frontdoor': None, 'metrics': None, 'syncer': None,
            'dispatch': lambda self, packet, reply=None: dispatched.append(packet),
        })()
        path = str(tmp_path / 'host.sock')
        server = await asyncio.start_unix_server(handle, path=path)
        async with server:
            client_reader, client_writer = await asyncio.open_unix_connection(path)
            try:
                data = await asyncio.wait_for(client_reader.read(), 10)
            finally:
                client_writer.close()
        return data

    data = asyncio.run(scenario())
    _assert_invalid_request(_reply(data))
    assert dispatched == []
    err = capsys.readouterr().err
    assert "caller='tester'" in err and 'method_type=dict' in err and f'peer_pid={os.getpid()}' in err


@pytest.mark.parametrize('method', BAD_METHODS)
def test_host_dispatch_refuses_a_non_string_method_with_the_typed_code(method, capsys):
    stub = type('Stub', (), {})()
    with pytest.raises(ValueError) as raised:
        asyncio.run(host_module.Host.dispatch(stub, {'method': method, 'caller': 'tester'}))
    assert errors.error_code(raised.value) == errors.INVALID_REQUEST
    assert 'must be a string' in str(raised.value)
    err = capsys.readouterr().err
    assert f"caller='tester'" in err and f'method_type={type(method).__name__}' in err
