"""Shared fixtures for the Reader's tests (line B, contract rev 1 §6): scratch hosts started the real way
(``claude_host.py start`` on their own socket and ext4 state root), raw one-connection exchanges, a store populated by
a real fixture session, and process facts read from /proc. No test lives here.

Scratch processes are stopped only by the exact pids their own health names; nothing is killed by pattern.
"""
import asyncio
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
import time

from claude_headless.client import Client

CLAUDE_HOST = Path(__file__).resolve().parent / 'claude_host.py'


def recv_exact(sock, length):
    data = bytearray()
    while len(data) < length:
        chunk = sock.recv(min(1 << 20, length - len(data)))
        if not chunk:
            raise ConnectionError('connection closed before the reply ended')
        data.extend(chunk)
    return bytes(data)


def framed(packet):
    body = json.dumps(packet, ensure_ascii=False).encode('utf-8')
    return struct.pack('!Q', len(body)) + body


def read_reply(sock):
    """One framed reply's exact payload bytes."""
    return recv_exact(sock, struct.unpack('!Q', recv_exact(sock, 8))[0])


def exchange(socket_path, packet, timeout=30):
    """One request on its own connection, as every client sends it: the reply's exact payload bytes."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        sock.connect(str(socket_path))
        sock.sendall(framed(packet))
        return read_reply(sock)


def call(socket_path, method, **params):
    reply = json.loads(exchange(socket_path, {'method': method, 'params': params}))
    if not reply['ok']:
        raise RuntimeError(f"{reply['error']}: {reply.get('message')}")
    return reply['result']


def health(socket_path):
    return call(socket_path, 'health')


def until(predicate, timeout=30.0, every=0.02):
    """Poll ``predicate`` (a fixture budget, never host policy); answer its first true value."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            value = predicate()
        except (OSError, RuntimeError, ValueError, KeyError):
            value = None
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError('condition not reached within the fixture budget')
        time.sleep(every)


def start_host(root, socket_path, reader='on', timeout=60.0):
    """``claude_host.py start`` on a scratch root and socket; answers its first health once it answers (and, with the
    Reader on, once the Reader serves)."""
    argv = [sys.executable, str(CLAUDE_HOST), '--socket-path', str(socket_path), '--state-root', str(root)]
    if reader is not None:
        argv += ['--_reader', reader]
    started = subprocess.run(argv + ['start'], capture_output=True, text=True, timeout=timeout)
    assert started.returncode == 0, started.stderr
    pid = json.loads(started.stdout)['host_pid']

    def ready():
        answer = health(socket_path)
        if answer['host_pid'] != pid:
            return None
        if reader == 'on' and answer.get('reader', {}).get('state') != 'serving':
            return None
        return answer
    return until(ready, timeout)


def alive(pid):
    """A process that exists and is not a zombie."""
    try:
        stat = Path(f'/proc/{pid}/stat').read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat[stat.rfind(')') + 2:].split()[0] != 'Z'


def comm(pid):
    return Path(f'/proc/{pid}/comm').read_text().strip()


def parent(pid):
    stat = Path(f'/proc/{pid}/stat').read_text()
    return int(stat[stat.rfind(')') + 2:].split()[1])


def descriptors(pid):
    """``{fd: target}`` from /proc: what the process holds open now."""
    found = {}
    for name in os.listdir(f'/proc/{pid}/fd'):
        try:
            found[int(name)] = os.readlink(f'/proc/{pid}/fd/{name}')
        except OSError:
            pass
    return found


def stop_host(socket_path, timeout=30.0):
    """SIGTERM the exact core its health names (a warm stop: drain, then os._exit) and wait for the core, its fork
    parent and its Reader to be gone. Answers the pids it stopped."""
    try:
        answer = health(socket_path)
    except (OSError, RuntimeError):
        return []
    pids = [answer['host_pid'], (answer.get('reader') or {}).get('fork_parent_pid'),
            (answer.get('reader') or {}).get('pid')]
    pids = [pid for pid in pids if pid]
    os.kill(answer['host_pid'], signal.SIGTERM)
    until(lambda: not any(alive(pid) for pid in pids), timeout)
    return pids


def populate(base):
    """A store with a real fixture session's events, raw frames, rows and receipts (an in-process host and the
    fixture CLI, torn down), plus a permission, an incident, a recovery and a quota check written through the Store.
    Answers the facts the tests ask about."""
    from test_claude_headless_host import send, setup, teardown, until as host_until
    from claude_headless.store import Store

    async def run():
        host, serving, client, row, session = await setup(base)
        mids = []
        try:
            for text in ('first question', 'second question'):
                mid, _ = await send(client, row, text)
                await host_until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
                mids.append(mid)
        finally:
            await teardown(host, serving)
        return row, mids, session.sid
    row, mids, sid = asyncio.run(run())
    root = Path(base) / 'state'
    store = Store(root)
    try:
        generation = row['generation']
        store.permission(sid, generation, 'perm-1', {'request_id': 'perm-1', 'decision': 'allow'})
        store.put('incidents', sid, {'incident_id': 'inc-1', 'category': 'fixture'}, key='inc-1')
        store.event(sid, generation, 'incident', {'incident_id': 'inc-1', 'category': 'fixture'})
        store.put('recoveries', sid, {'recovery_id': 'rec-1', 'status': 'blocked', 'reason': 'fixture'},
                  key='rec-1')
        store.put('quota_checks', sid, {'check_id': 'q-1', 'state': 'fixture'}, key='q-1')
        frames = [item['cursor'] for item in store.replay(sid=sid, limit=500)['events'] if item['stream']]
    finally:
        store.db.close()
    return {'root': root, 'execution_id': row['execution_id'], 'sid': sid, 'generation': row['generation'],
            'mids': mids, 'frames': frames}
