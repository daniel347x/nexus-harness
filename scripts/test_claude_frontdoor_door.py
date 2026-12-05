"""The door (DECISION [ap:QEPPTB], amending contract rev 1 §6; line B leg 5): a process that accepts beside the core on
the one public socket. It admits each connection as the core's accept does (the uid check, exactly one packet), hands
a Reader verb straight to the Reader's front, passes every other verb to the core with its packet read, and refuses
trailing bytes and what the Reader cannot take itself. The core accepts whatever the door does not: a frozen or killed
door costs only what it held. Every live-field touch is committed by the end of the core step that made it (term 1),
so a read the door hands off sees it with no flush. At begin_shutdown the shared listening socket refuses at once,
whatever the door's state; at the core's end the fork parent ends a door that cannot end itself.

Scratch hosts run on their own socket and ext4 state root, started the real way and stopped by exact pid.
"""
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time
import uuid

from test_claude_reader_kit import (alive, call, comm, descriptors, exchange, framed, health, parent, read_reply,
                                    seed_events, start_host, stop_host, until)

SCRIPTS = Path(__file__).resolve().parent
ONE_REQUEST = b'{"ok":false,"error":"ValueError","message":"one request per connection","code":"operation_failed"}'


def _door(sock):
    return health(sock)['reader']['door']


def _owned(root, targets):
    prefix = str(root) + '/'
    return sorted({target[len(prefix):] for target in targets.values() if target.startswith(prefix)})


def _by_door(sock, exchange_once, count, tries=40):
    """``exchange_once()`` until the door is the one that took it (its ``count`` moved): an idle core, woken by the
    same connection, sometimes accepts first, which is right (the core takes whatever the door does not); under load
    the door takes nearly all. Answers what the door-taken exchange answered."""
    for _ in range(tries):
        seen = _count(_door(sock), count)
        answer = exchange_once()
        if _count(_door(sock), count) > seen:
            return answer
    raise AssertionError(f'the door never took the connection ({count})')


def _count(door, path):
    for key in path.split('.'):
        door = door[key]
    return door


def test_the_door_accepts_beside_the_core_and_health_names_it(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    seed_events(root, 40)
    first = start_host(root, sock, queries=1)
    try:
        link, door = first['reader'], first['reader']['door']
        assert {'state', 'pid', 'restarts', 'accepted', 'to_reader', 'to_core', 'stranded'} <= set(door)
        assert door['state'] == 'serving' and door['restarts'] == 0 and door['stranded'] == 0
        assert door['listening'] and door['attached'] and alive(door['pid'])
        assert [row['role'] for row in link['processes']][-1] == 'door'
        assert (comm(door['pid']), parent(door['pid'])) == ('claude-door', link['fork_parent_pid'])
        held = descriptors(door['pid'])  # stdio, its sockets, its page: no store file, no host.lock
        assert _owned(root, held) == ['service.log'] and not any(t.endswith('host.lock') for t in held.values())

        # A Reader verb: taken by the door and handed straight to the Reader (handed_off counts the whole read path).
        handed = health(sock)['reader']['handed_off']
        replay = _by_door(sock, lambda: json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 5}})),
                          'to_reader')
        assert replay['ok'] and len(replay['result']['events']) == 5
        assert health(sock)['reader']['handed_off'] >= handed + 1

        # A core verb: passed to the core with its packet read; its connection keeps today's loop (a second packet).
        def twice():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(str(sock))
                conn.sendall(framed({'method': 'account_status', 'params': {}}))
                one = json.loads(read_reply(conn))
                conn.sendall(framed({'method': 'account_status', 'params': {}}))
                return one, json.loads(read_reply(conn))
        one, two = _by_door(sock, twice, 'to_core')
        assert one['ok'] and two['ok'] and one['result'].keys() == two['result'].keys()

        # A packet sent late, and in two parts: the door waits for it (never spinning on what is partly there).
        def late(packet):
            def send():
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(10)
                    conn.connect(str(sock))
                    time.sleep(0.2)
                    data = framed(packet)
                    conn.sendall(data[:5])  # part of the header, then the rest
                    time.sleep(0.1)
                    conn.sendall(data[5:])
                    return json.loads(read_reply(conn))
            return send
        assert _by_door(sock, late({'method': 'replay', 'params': {'limit': 1}}), 'to_reader')['ok']
        assert _by_door(sock, late({'method': 'account_status', 'params': {}}), 'to_core')['ok']
        assert _door(sock)['late'] == 0 and _door(sock)['held'] == 0

        # Trailing bytes behind a Reader verb: the door's own refusal, nothing forwarded, then end-of-file.
        def trailing():
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(str(sock))
                conn.sendall(framed({'method': 'replay', 'params': {}}) + framed({'method': 'replay', 'params': {}}))
                return read_reply(conn), conn.recv(1)
        refused = health(sock)['reader']['refused']['one_request']
        assert _by_door(sock, trailing, 'refused.one_request') == (ONE_REQUEST, b'')
        assert health(sock)['reader']['refused']['one_request'] >= refused + 1

        # What read_packet refuses closes the connection unanswered; the door goes on holding nothing.
        for raw in (b'', struct.pack('!Q', 1 << 40), framed([1, 2]), struct.pack('!Q', 3) + b'{x}'):
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(10)
                conn.connect(str(sock))
                if raw:
                    conn.sendall(raw)
                else:
                    conn.shutdown(socket.SHUT_WR)
                assert conn.recv(1) == b''
        assert _door(sock)['held'] == 0 and _door(sock)['state'] == 'serving'

        # The door frozen: the core accepts every connection itself and hands the read off (the door counts none).
        door = _door(sock)
        os.kill(door['pid'], signal.SIGSTOP)
        try:
            handed = health(sock)['reader']['handed_off']
            started = time.monotonic()
            assert json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 2}}))['ok']
            assert time.monotonic() - started < 2.0
            now = health(sock)['reader']
            assert now['handed_off'] == handed + 1 and now['door']['to_reader'] == door['to_reader']
            assert now['door']['state'] == 'serving'  # a frozen door is not seen as gone: it holds what it held
        finally:
            os.kill(door['pid'], signal.SIGCONT)
        until(lambda: json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 1}}))['ok']
              and _door(sock)['to_reader'] > door['to_reader'], timeout=5)  # it takes connections again

        # The door killed: the core keeps accepting; a new door, restarted with its backoff, takes over again.
        os.kill(door['pid'], signal.SIGKILL)
        killed = time.monotonic()
        assert json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 1}}))['ok']
        back = until(lambda: (lambda d: d if d['state'] == 'serving' and d['pid'] != door['pid'] and d['listening']
                               and d['attached'] else None)(_door(sock)), timeout=10)
        assert 0.9 <= time.monotonic() - killed < 5 and back['restarts'] == 1 and back['stranded'] == 0
        assert not alive(door['pid'])
        assert _by_door(sock, lambda: json.loads(exchange(sock, {'method': 'replay', 'params': {'limit': 1}})),
                        'to_reader')['ok']
    finally:
        stop_host(sock)


# A scratch core built as claude_host.py serve builds it (its fork parent first), with one test verb: test_touch makes
# one core step that touches a card's attention (Supervisor.session_failure of a known failure again: count and last_at,
# catalog.touch, no record write) and, with hold, puts a 2 s sleep at the front of the loop's queue right behind it, so
# no other core step runs until a read the door takes after that step has been answered.
TOUCHER = r'''
import asyncio, sys, time
sys.path.insert(0, sys.argv[1])
import test_claude_catalog_v1 as base
from claude_headless import reader
from claude_headless.host import Host

reader.fork_parent(mode='on')
host = Host(sys.argv[2], sys.argv[3], launch_builder=base.builder, auth_check=base.auth)
dispatch = host.dispatch


async def tested(packet, *args, **kwargs):  # Host.dispatch's own signature passed through (R2's reply=, 125(b))
    if packet.get('method') != 'test_touch':
        return await dispatch(packet, *args, **kwargs)
    sid, hold = packet['params']['sid'], packet['params'].get('hold', 0)
    loop = asyncio.get_running_loop()

    def step():
        host.supervisor.session_failure(sid, 'silence', OSError())
        if hold:
            loop._ready.appendleft(asyncio.Handle(time.sleep, (hold,), loop))
    loop.call_soon(step)
    return {'scheduled': True}
host.dispatch = tested
asyncio.run(host.serve())
'''


def _attention(sock, eid):
    rows = call(sock, 'state', execution_id=eid).get('supervision_attention') or []
    return {row['phase']: row['count'] for row in rows}


def test_a_touch_made_in_one_core_step_is_in_the_readers_answer_through_the_door(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    log = open(tmp_path / 'core.log', 'wb')
    proc = subprocess.Popen([sys.executable, '-c', TOUCHER, str(SCRIPTS), str(root), str(sock)], stdout=log,
                            stderr=subprocess.STDOUT)
    try:
        until(lambda: (lambda h: h['host_pid'] == proc.pid and h.get('questions') == 1
                       and (h['reader']['door'] or {}).get('listening'))(health(sock)), timeout=60)
        sid = str(uuid.uuid4())
        eid = 'cc-' + sid
        call(sock, 'reinstate', execution_id=eid, transcript_path=None,
             record={'native_uuid': sid, 'execution_id': eid, 'generation': 1, 'cwd': '/w', 'role': 'worker'})
        call(sock, 'test_touch', sid=sid)  # the first failure: an incident and the card's attention, count 1
        until(lambda: _attention(sock, eid) == {'silence': 1}, timeout=10)
        door = _door(sock)
        call(sock, 'test_touch', sid=sid, hold=2.0)  # one core step: count 2 by catalog.touch alone, then held
        time.sleep(0.3)                               # that step has run; the core's loop is held for 2 s
        started = time.monotonic()
        seen = _attention_via_door(sock, eid)
        assert time.monotonic() - started < 1.0       # the door's: answered while the core's loop was held
        assert seen == {'silence': 2}, seen           # the touch was committed by the end of the step that made it
        assert _door(sock)['to_reader'] >= door['to_reader'] + 1
    finally:
        stop_host(sock, pid=proc.pid)  # this test's own core: stopped by its pid even if its health never answered
        proc.wait(30)
        log.close()


def _attention_via_door(sock, eid):
    """``state``'s attention, read by one request the door takes (health, a core verb, would wait for the held core)."""
    answer = json.loads(exchange(sock, {'method': 'state', 'params': {'execution_id': eid}}, timeout=10))
    assert answer['ok'], answer
    return {row['phase']: row['count'] for row in answer['result'].get('supervision_attention') or []}


def _refused(sock):
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(sock))
    except (ConnectionRefusedError, FileNotFoundError):
        return True
    return False


def test_begin_shutdown_refuses_at_once_whatever_the_door_and_a_crashed_core_ends_a_frozen_door(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    first = start_host(root, sock, queries=1)
    door, core = first['reader']['door']['pid'], first['host_pid']
    os.kill(door, signal.SIGSTOP)
    try:
        os.kill(core, signal.SIGTERM)  # a warm stop: begin_shutdown, with the door frozen holding its listener copy
        assert until(lambda: _refused(sock), timeout=1.0)  # refused at once: the shared socket was shut down
        until(lambda: not alive(core), timeout=30)
        until(lambda: not alive(door), timeout=3)  # the fork parent ended the frozen door with the core
    finally:
        if alive(door):
            os.kill(door, signal.SIGCONT)
    second = start_host(root, sock, queries=1)  # its probe found the path free
    try:
        door, core = second['reader']['door']['pid'], second['host_pid']
        os.kill(door, signal.SIGSTOP)
        os.kill(core, signal.SIGKILL)  # a crash: no begin_shutdown; the frozen door still holds the listener
        killed = time.monotonic()
        until(lambda: not alive(door), timeout=3)  # the fork parent saw the core's end-of-file and killed it
        assert time.monotonic() - killed < 3
        assert until(lambda: _refused(sock), timeout=2)
    finally:
        if alive(door):
            os.kill(door, signal.SIGCONT)
    third = start_host(root, sock, queries=1)
    try:
        assert third['host_pid'] not in (first['host_pid'], second['host_pid'])
        assert third['reader']['door']['listening']
    finally:
        stop_host(sock)
