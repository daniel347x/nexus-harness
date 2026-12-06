"""The core accepts every connection in one pass ([ap:BQKQDF] 133; line B leg 4): the front door's listener checks the
peer's uid and, when the whole first packet is already there, reads exactly that packet and hands it off, answers it
or starts the connection's ordinary loop with it, all in the accept's own pass; a packet not there yet takes today's
path. Contract §6 holds word for word: one packet, one request per connection, trailing bytes refused, nothing
awaited, ReaderUnavailable at once. ``health.reader.accepted`` counts how connections came in.

Scratch hosts run on their own socket and ext4 state root, started the real way and stopped by exact pid. This one
runs the Reader without its door (``CLAUDE_HOST_READER_DOOR=off``), so the core's own listener takes every connection;
the door, which accepts beside it, is ``test_claude_frontdoor_door.py``'s.
"""
import json
import socket
import struct
import time

from test_claude_reader_kit import (call, exchange, framed, health, read_reply, seed_events, start_host, stop_host,
                                    until)

ONE_REQUEST = b'{"ok":false,"error":"ValueError","message":"one request per connection","code":"operation_failed"}'


def _accepted(sock):
    return health(sock)['reader']['accepted']


def test_each_connection_is_taken_in_the_accept_pass_and_section_6_holds(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 50)
    first = start_host(root, sock, queries=2, door=False)
    try:
        assert first['reader']['accepted']['one_pass'] is True
        before = _accepted(sock)
        # A Reader verb whose packet is there at once: handed off in the accept's pass, answered by the Reader.
        replay = json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 5}}))
        assert replay['ok'] and len(replay['result']['events']) == 5
        after = _accepted(sock)
        assert after['handed_in_pass'] >= before['handed_in_pass'] + 1, (before, after)
        assert after['in_pass'] > before['in_pass']

        # A core verb's connection keeps today's loop: the first packet read in the accept, the next one by the loop.
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect(str(sock))
            conn.sendall(framed({'method': 'account_status', 'params': {}}))
            one = json.loads(read_reply(conn))
            conn.sendall(framed({'method': 'account_status', 'params': {}}))
            two = json.loads(read_reply(conn))
            assert one['ok'] and two['ok'] and one['result'].keys() == two['result'].keys()

        # A packet sent late, after the accept: today's path reads it, for a Reader verb and a core verb alike.
        later = _accepted(sock)['read_later']
        for packet in ({'method': 'replay', 'params': {'limit': 1}}, {'method': 'account_status', 'params': {}}):
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(str(sock))
                time.sleep(0.3)
                conn.sendall(framed(packet))
                assert json.loads(read_reply(conn))['ok']
        assert _accepted(sock)['read_later'] >= later + 2

        # Trailing bytes behind a Reader verb: refused, nothing forwarded, then end-of-file (never a reset).
        refused = health(sock)['reader']['refused']['one_request']
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect(str(sock))
            conn.sendall(framed({'method': 'replay', 'params': {}}) + framed({'method': 'replay', 'params': {}}))
            assert read_reply(conn) == ONE_REQUEST
            assert conn.recv(1) == b''
        assert health(sock)['reader']['refused']['one_request'] == refused + 1

        # reader_switch is answered in the core, in the accept's pass.
        assert call(sock, 'reader_switch', to='status')['mode'] == 'on'

        # What read_packet refuses closes the connection unanswered, and the host goes on serving.
        for raw in (b'', struct.pack('!Q', 1 << 40), framed([1, 2]), struct.pack('!Q', 3) + b'{x}'):
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(str(sock))
                if raw:
                    conn.sendall(raw)
                else:
                    conn.shutdown(socket.SHUT_WR)
                assert conn.recv(1) == b''
        assert until(lambda: health(sock)['host_pid'] == first['host_pid'], timeout=5)
        assert json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 1}}))['ok']
    finally:
        stop_host(sock)
