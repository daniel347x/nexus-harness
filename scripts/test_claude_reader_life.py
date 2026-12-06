"""The Reader's life (line B, contract rev 1 §6, slice 1; §6 as amended: the front and its worker processes): a fork
parent made before Host(...), descriptors closed in every child, the Reader started before the public socket binds,
restarted with backoff, switched by the operator, gone with the core, visible in health. An in-process Host with no
fork parent attaches nothing.

Scratch hosts run on their own socket and ext4 state root, started the real way and stopped by exact pid.
"""
import asyncio
import os
import signal
import socket
import threading
import time

import pytest

from claude_headless import frontdoor, reader
from claude_headless.host import Host
from test_claude_reader_kit import (alive, call, comm, descriptors, exchange, framed, health, parent, read_reply,
                                    reader_pids, start_host, stop_host, until)


async def _auth():
    return {'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty', 'subscriptionType': 'max'}


def _builder(run_dir, **kwargs):
    raise AssertionError('no session is launched here')


def test_an_in_process_host_attaches_no_front_door_reader_or_health_key(tmp_path):
    assert not reader.registered()

    async def run():
        host = Host(tmp_path / 'state', tmp_path / 'h.sock', launch_builder=_builder, auth_check=_auth)
        try:
            assert host.frontdoor is None and host.reader is None
            assert not any(isinstance(part, reader.ChildLink) for part in host.serve_parts)  # other lines' parts stay
            assert not any(getattr(part, '__self__', None) is not None and isinstance(part.__self__, reader.ChildLink)
                           for part in host.health_parts)
            answer = await host.dispatch({'method': 'health', 'params': {}})
            assert not {'reader_handoff', 'reader', 'since_wait'} & set(answer)
            with pytest.raises(ValueError, match='unknown method'):
                await host.dispatch({'method': 'reader_switch', 'params': {'to': 'status'}})
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(run())
    assert frontdoor.attach(object()) is None and reader.attach(object()) is None


def test_the_fork_parent_is_refused_once_a_thread_runs(monkeypatch):
    monkeypatch.setattr(threading, 'active_count', lambda: 2)
    with pytest.raises(RuntimeError, match='single-threaded'):
        reader.fork_parent()
    assert not reader.registered()
    with pytest.raises(ValueError):
        reader.fork_parent(mode='sometimes')


def test_the_reader_imports_nothing_from_disk():
    with pytest.raises(ImportError, match='reads no module from disk'):
        reader._NoDiskImport.find_spec('claude_headless.some_newer_module')


def _owned(root, targets):
    """What of the state root a process holds: names relative to the root."""
    prefix = str(root) + '/'
    return sorted({target[len(prefix):] for target in targets.values() if target.startswith(prefix)})


def test_fork_parent_and_reader_hold_no_lock_and_end_with_a_killed_core(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    first = start_host(root, sock)
    core, link = first['host_pid'], first['reader']
    forker, read_pid = link['fork_parent_pid'], link['pid']
    pids = reader_pids(link)
    try:
        assert first['reader_handoff'] == 1 and link['mode'] == 'on' and link['state'] == 'serving'
        assert link['restarts'] == 0 and link['queued'] == 0 and link['held'] == 0
        assert link['query_processes'] == reader.QUERY_PROCESSES and pids[0] == read_pid
        assert [row['role'] for row in link['processes']] == (['front'] + ['query'] * reader.QUERY_PROCESSES
                                                              + ['bulk', 'door'])
        assert (comm(forker), parent(forker)) == ('claude-forker', core)
        # Every Reader process is the fork parent's child, each with its own name (the door last: DECISION
        # [ap:QEPPTB]).
        names = ['claude-reader', *(f'claude-rq-{slot}' for slot in range(reader.QUERY_PROCESSES)), 'claude-rbulk',
                 'claude-door']
        assert [(comm(pid), parent(pid)) for pid in pids] == [(name, forker) for name in names]
        # The fork parent: its stdio, its control socket and one pidfd for each process it forked (it owns each one
        # until it has ended, and ends them with the core: Audit 3 F1), nothing else (no host.lock, no store, no FIFO).
        held = descriptors(forker)
        assert sorted(held)[:3] == [0, 1, 2] and len(held) == 4 + len(pids), held
        targets = sorted(target for fd, target in held.items() if fd > 2)
        assert targets[:-1] == ['anon_inode:[pidfd]'] * len(pids) and targets[-1].startswith('socket:'), held
        # Each Reader process: stdio, its sockets (the front's loop its own too) and its read-only store files (the
        # front's are its watcher's, each worker's its one connection); the door no store file at all; never
        # host.lock.
        for pid in pids:
            mine = descriptors(pid)
            files = ['service.log'] if comm(pid) == 'claude-door' else [
                'host.sqlite3', 'host.sqlite3-shm', 'host.sqlite3-wal', 'service.log']
            assert _owned(root, mine) == files, (comm(pid), mine)
            assert not any(target.endswith('host.lock') for target in mine.values())
        assert 'host.lock' in _owned(root, descriptors(core))
        # A burst of reads in flight on the Reader, and the core killed with SIGKILL at its exact pid.
        stop = threading.Event()

        def reads():
            while not stop.is_set():
                try:
                    exchange(sock, {'method': 'replay', 'params': {'limit': 500}}, timeout=5)
                except (OSError, ConnectionError, ValueError):
                    pass
        workers = [threading.Thread(target=reads) for _ in range(8)]
        for worker in workers:
            worker.start()
        time.sleep(.3)
        os.kill(core, signal.SIGKILL)
        killed = time.monotonic()
        until(lambda: not alive(forker) and not any(alive(pid) for pid in pids), timeout=2.0)
        assert time.monotonic() - killed < 2.0
        stop.set()
        for worker in workers:
            worker.join()
        # A new host takes the lock and binds on the same root and socket, with its own Reader.
        second = start_host(root, sock)
        assert second['host_pid'] != core and second['reader']['state'] == 'serving'
        assert second['reader']['pid'] not in (read_pid, forker)
        assert not set(reader_pids(second['reader'])) & {forker, *pids}
    finally:
        stop_host(sock)


def test_a_killed_reader_restarts_with_backoff_and_the_operator_switches_it(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    start_host(root, sock)
    try:
        delays = []
        for restarts in (1, 2):
            before = health(sock)['reader']
            os.kill(before['pid'], signal.SIGKILL)
            gone = time.monotonic()
            after = until(lambda: (lambda r: r if r['restarts'] == restarts and r['state'] == 'serving'
                                   else None)(health(sock)['reader']), timeout=20)
            delays.append(time.monotonic() - gone)
            assert after['pid'] != before['pid'] and not alive(before['pid'])
        assert 0.9 <= delays[0] < 3.0 and delays[1] >= 1.9  # 1 s, then 2 s
        assert reader_pids(after)[1:] == reader_pids(before)[1:]  # the front's restarts left every worker running
        # While it is down, a Reader verb is refused at once: never answered by the core.
        switched = call(sock, 'reader_switch', to='off')
        assert switched['mode'] == 'off' and switched['state'] == 'off'
        assert all(row['state'] == 'off' for row in switched['processes'])
        until(lambda: not any(alive(pid) for pid in reader_pids(after)), timeout=3)  # the switch ends every process
        handed = health(sock)['reader']['handed_off']
        assert call(sock, 'replay', limit=1)['events'] == []          # answered by the core itself
        assert health(sock)['reader']['handed_off'] == handed
        status = call(sock, 'reader_switch', to='status')
        assert status['mode'] == 'off' and 'since_wait' not in health(sock)
        call(sock, 'reader_switch', to='on')
        back = until(lambda: (lambda r: r if r['state'] == 'serving' else None)(health(sock)['reader']), timeout=10)
        assert back['pid'] != after['pid']
        assert call(sock, 'replay', limit=1)['events'] == []
        assert health(sock)['reader']['handed_off'] == handed + 1
        refused = exchange(sock, {'method': 'reader_switch', 'params': {'to': 'sometimes'}})
        assert b'"error":"ValueError"' in refused and b'reader_switch takes exactly' in refused
    finally:
        stop_host(sock)


def test_a_warm_stop_ends_every_process(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    first = start_host(root, sock)
    started = time.monotonic()
    pids = stop_host(sock, timeout=10)
    # the core, the fork parent, the front, every query process, the bulk one and the door
    assert len(pids) == 5 + first['reader']['query_processes'] and first['host_pid'] in pids
    assert time.monotonic() - started < 10
    # The next start finds the lock free and the socket refusing, exactly as after any warm stop.
    second = start_host(root, sock, reader='off')
    try:
        assert second['reader']['mode'] == 'off' and second['reader']['state'] == 'off'
        assert alive(second['reader']['fork_parent_pid']) and second['reader']['pid'] is None
    finally:
        stop_host(sock)


def test_a_handed_off_caller_gets_its_whole_reply_and_a_later_packet_is_refused(tmp_path):
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    start_host(root, sock)
    try:
        handed = health(sock)['reader']['handed_off']
        with socket.socket(socket.AF_UNIX) as conn:
            conn.settimeout(10)
            conn.connect(str(sock))
            conn.sendall(framed({'method': 'replay', 'params': {'limit': 1}}))
            first = read_reply(conn)
            assert first.startswith(b'{"ok":true,"result":{"events":[]')
            conn.sendall(framed({'method': 'health', 'params': {}}))  # a core verb on the Reader's connection
            assert read_reply(conn) == b'{"ok":false,"error":"ValueError","message":"one request per connection","code":"operation_failed"}'
            assert conn.recv(1) == b''  # and the Reader closes it
        with socket.socket(socket.AF_UNIX) as conn:  # two packets sent at once: refused, nothing forwarded
            conn.settimeout(10)
            conn.connect(str(sock))
            conn.sendall(framed({'method': 'replay', 'params': {}}) + framed({'method': 'replay', 'params': {}}))
            assert read_reply(conn) == b'{"ok":false,"error":"ValueError","message":"one request per connection","code":"operation_failed"}'
        after = health(sock)['reader']
        assert after['handed_off'] == handed + 1 and after['refused']['one_request'] == 1
        assert until(lambda: health(sock)['reader']['later_refused'] == 1, timeout=5)
    finally:
        stop_host(sock)
