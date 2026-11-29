"""Every Reader-side process ends with the core that started it (Audit 3 F1 [ap:RIHX6I], WorkOrder [ap:8G00K9] item 1;
contract rev 1 §6 as amended by DECISIONs [ap:SH1LT7] and [ap:QEPPTB]; clarification 142 [ap:BQKQDF]). The fork parent
owns each child it forks (the front, every query process, the bulk one, the door) by its pidfd until it has ended,
whatever the core's links did meanwhile (the Reader off and on, a child replaced). At the core's end, a clean stop or
an abrupt exit, every door ends at once, so the public socket is free at once; every other child ends by itself on that
end-of-file, and one that cannot (frozen) is ended by its pidfd once ``reader.END_GRACE`` (twice the front's own
``EXIT_GRACE``) has passed. So no process of a gone core keeps the public listener or a read snapshot, and the next host
starts on the same root and socket the ordinary way.

Scratch hosts run on their own socket and ext4 state root. Every process signalled is one these tests started, held by
its pidfd from the moment its host names it; nothing is left behind (a frozen one gets SIGKILL at teardown).
"""
import json
import os
from pathlib import Path
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import time

import pytest

from claude_headless import reader
from test_claude_projector_seams import inline_store
from test_claude_reader_kit import (call, comm, descriptors, framed, health, parent, reader_pids, serving, start_host,
                                    stop_host, until)

SCRIPTS = Path(__file__).resolve().parent
END_GRACE = getattr(reader, 'END_GRACE', 2.0)  # the bound these tests state (2 s on bytes before it was named)
SLACK = 1.5  # a fixture budget for a loaded machine, never host policy

# A scratch core built as claude_host.py serve builds it (its fork parent first), whose Reader processes carry one
# fixture: once the test writes freeze_armed into the state root, the next read stops itself (SIGSTOP) inside its read
# transaction, after writing frozen.json (its pid, and that its transaction is open). Audit 3's reproduction, kept.
FREEZER = r'''
import asyncio, json, os, signal, sys
sys.path.insert(0, sys.argv[1])
import test_claude_catalog_v1 as base
from claude_headless import reader
from claude_headless.host import Host

real = reader._Reads.snapshot


def snapshot(self, read):
    def frozen_read():
        value = read()
        try:
            (self.store.root / 'freeze_armed').unlink()
        except FileNotFoundError:
            return value
        (self.store.root / 'frozen.json').write_text(json.dumps(
            {'pid': os.getpid(), 'in_transaction': self.store.db.in_transaction}))
        os.kill(os.getpid(), signal.SIGSTOP)
        return value
    return real(self, frozen_read)


reader._Reads.snapshot = snapshot
reader.fork_parent(mode='on', queries=1)
asyncio.run(Host(sys.argv[2], sys.argv[3], launch_builder=base.builder, auth_check=base.auth).serve())
'''


def _hold(pids, held=None):
    """A pidfd for each of these processes, now (into ``held``, skipping one it already holds): the exact process,
    whatever its pid names later."""
    held = {} if held is None else held
    for pid in pids:
        if pid and pid not in held:
            try:
                held[pid] = os.pidfd_open(pid)
            except ProcessLookupError:
                pass  # already ended
    return held


def _ended(pidfd):
    """Whether the process behind ``pidfd`` has exited (its pidfd is readable from then on)."""
    return bool(select.select([pidfd], [], [], 0)[0])


def _survivors(held):
    return sorted(pid for pid, pidfd in held.items() if not _ended(pidfd))


def _release(held):
    """Teardown: every held process still there killed by its pidfd (a frozen one too), then the pidfds closed."""
    for pidfd in held.values():
        if not _ended(pidfd):
            try:
                signal.pidfd_send_signal(pidfd, signal.SIGKILL)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and _survivors(held):
        time.sleep(0.02)
    for pidfd in held.values():
        os.close(pidfd)
    held.clear()


def _state(pid):
    stat = Path(f'/proc/{pid}/stat').read_text()
    return stat[stat.rfind(')') + 2:].split()[0]


def _owned(root, pid):
    prefix = str(root) + '/'
    return sorted({target[len(prefix):] for target in descriptors(pid).values() if target.startswith(prefix)})


def _refused(sock):
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(sock))
    except (ConnectionRefusedError, FileNotFoundError):
        return True
    return False


def _readers_children(link):
    """This core's Reader-side children, as its health names them: the fork parent and every process it forked (held
    first, checked by :func:`_forked` after, so a failed check still ends them at teardown)."""
    return [link['fork_parent_pid'], *reader_pids(link)]


def _forked(link):
    """Every Reader process ``link`` names is the fork parent's own child."""
    pids = reader_pids(link)
    assert all(parent(pid) == link['fork_parent_pid'] for pid in pids), [(pid, comm(pid)) for pid in pids]


def _replaced(sock, before):
    """The Reader turned off and on again: answers its health once every new process serves, none of them one of
    ``before``'s."""
    call(sock, 'reader_switch', to='off')
    call(sock, 'reader_switch', to='on')
    return until(lambda: (lambda link: link if serving(link) and not set(reader_pids(link)) & set(before)
                          else None)(health(sock)['reader']), timeout=20)


def _next_host(root, sock, gone):
    """The next host, by the ordinary start (``claude_host.py start``: its endpoint probe, then its bind) on the same
    root and socket: serving, with none of the gone core's processes."""
    second = start_host(root, sock)
    assert second['host_pid'] not in gone and second['reader']['state'] == 'serving'
    assert not set(reader_pids(second['reader'])) & set(gone)
    return second


@pytest.mark.parametrize('stop', ['clean', 'crash', 'replaced'])
def test_a_reader_frozen_in_its_snapshot_ends_with_the_core(tmp_path, stop):
    """A query process frozen inside its read transaction holds a snapshot of host.sqlite3 and cannot see the core's
    end-of-file. At a clean stop (SIGTERM: begin_shutdown, drain, os._exit), at an abrupt exit (SIGKILL), and after the
    Reader was turned off and on so that its core no longer links to it, the fork parent ends it by its pidfd once
    END_GRACE has passed (not before: every other child ends by itself), so the snapshot is released and the next
    host starts on the same root and socket."""
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    log = open(tmp_path / 'core.log', 'wb')
    core = subprocess.Popen([sys.executable, '-c', FREEZER, str(SCRIPTS), str(root), str(sock)], stdout=log,
                            stderr=subprocess.STDOUT)
    held, caller, second = {}, None, None
    try:
        first = until(lambda: (lambda h: h if h['host_pid'] == core.pid and serving(h['reader']) else None)(
            health(sock)), timeout=60)
        held = _hold(_readers_children(first['reader']))
        _forked(first['reader'])
        (root / 'freeze_armed').write_text('The next read stops inside its read transaction.\n')
        caller = socket.socket(socket.AF_UNIX)  # one Reader verb, left waiting on the query that freezes
        caller.connect(str(sock))
        caller.sendall(framed({'method': 'replay', 'params': {'limit': 1}}))
        frozen = until(lambda: json.loads((root / 'frozen.json').read_text()), timeout=20)
        pid = frozen['pid']
        until(lambda: _state(pid) == 'T', timeout=10)
        assert frozen['in_transaction'] and pid in held and comm(pid).startswith('claude-r')
        assert 'host.sqlite3-wal' in _owned(root, pid)  # its snapshot: the store's files, held open
        if stop == 'replaced':  # its core's links let it go; only the fork parent still owns it
            second_link = _replaced(sock, reader_pids(first['reader']))
            _hold(_readers_children(second_link), held)
            _forked(second_link)
            assert _state(pid) == 'T' and pid not in reader_pids(health(sock)['reader'])
        os.kill(core.pid, signal.SIGTERM if stop == 'clean' else signal.SIGKILL)
        core.wait(timeout=30)
        ended = time.monotonic()
        assert until(lambda: _refused(sock), timeout=1.0)  # the endpoint is free at once
        until(lambda: not _survivors(held), timeout=END_GRACE + SLACK + 10,
              why=lambda: f'still there: {_survivors(held)}')
        took = time.monotonic() - ended
        # The bound, stated: the frozen query is gone within about END_GRACE of the core's end, and not at once (the
        # grace is given: every child that can end by itself does; only one that cannot is ended).
        assert END_GRACE / 2 <= took <= END_GRACE + SLACK, took
        # No read snapshot is left: a truncating checkpoint completes, with nothing reading an older one.
        db = sqlite3.connect(root / 'host.sqlite3', timeout=5)
        try:
            assert db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()[0] == 0
        finally:
            db.close()
        # Only the frozen one was ended by the fork parent; its service log says so.
        logged = (tmp_path / 'core.log').read_bytes().decode(errors='replace')
        assert f'(pid {pid}) had not ended' in logged and logged.count('was ended by its pidfd') == 1, logged[-2000:]
        second = _next_host(root, sock, list(held))
    finally:
        if caller is not None:
            caller.close()
        if core.poll() is None:
            core.kill()
            core.wait(timeout=10)
        _release(held)
        if second is not None:
            stop_host(sock)
        log.close()


@pytest.mark.parametrize('stop', ['crash', 'clean'])
def test_a_frozen_door_replaced_across_off_and_on_ends_with_the_core(tmp_path, stop):
    """A frozen door still holds its copy of the public listening socket. Replaced by the Reader turned off and on, it
    is no longer the core's link, but the fork parent still owns it: at the core's end (an abrupt exit, or a clean
    stop) it ends every door at once, the old frozen one included, so the endpoint refuses at once, every process the
    core created is gone, and the next host binds the same socket by the ordinary start."""
    root, sock = tmp_path / 'state', tmp_path / 'h.sock'
    first = start_host(root, sock, queries=1)
    core, old = first['host_pid'], first['reader']['door']['pid']
    held, third = _hold([core, *_readers_children(first['reader'])]), None
    try:
        _forked(first['reader'])
        os.kill(old, signal.SIGSTOP)
        until(lambda: _state(old) == 'T', timeout=10)
        second = _replaced(sock, reader_pids(first['reader']))
        _hold(_readers_children(second), held)
        _forked(second)
        assert second['door']['pid'] != old and second['door']['listening']
        # Frozen, and still holding the core's own listening socket (the one socket both of them hold).
        sockets = lambda pid: {target for target in descriptors(pid).values() if target.startswith('socket:')}
        assert _state(old) == 'T' and sockets(old) & sockets(core)
        os.kill(core, signal.SIGKILL if stop == 'crash' else signal.SIGTERM)
        until(lambda: _ended(held[core]), timeout=30)
        ended = time.monotonic()
        until(lambda: _ended(held[old]), timeout=1.0)    # every door at once, the old frozen one included
        assert until(lambda: _refused(sock), timeout=1.0)  # so the endpoint is free at once
        until(lambda: not _survivors(held), timeout=END_GRACE + SLACK,
              why=lambda: f'still there: {_survivors(held)}')
        assert time.monotonic() - ended <= END_GRACE + SLACK
        third = _next_host(root, sock, list(held))
        assert third['reader']['door']['listening']
    finally:
        _release(held)
        if third is not None:
            stop_host(sock)


def test_a_frozen_projector_is_owned_and_ended_the_same_way(tmp_path):
    """R1's Projector is a ``reader.child``: the same fork parent forks and owns it. Its own exit is unchanged (it ends
    on its link's end-of-file); frozen at an abrupt core exit, it cannot, and is ended by its pidfd once END_GRACE has
    passed, like any Reader process, and named in service.log."""
    root, sock = inline_store(tmp_path), tmp_path / 'h.sock'
    first = start_host(root, sock, reader='on')
    core = first['host_pid']
    held = _hold([core, *_readers_children(first['reader'])])  # from the start: a failure below still ends them
    try:
        part = until(lambda: (lambda p: p if p['state'] == 'serving' and p['pid'] else None)(
            health(sock)['rows_projection']['projector']), timeout=30)
        pid, link = part['pid'], health(sock)['reader']
        _hold([pid, *_readers_children(link)], held)
        assert parent(pid) == link['fork_parent_pid']
        _forked(link)
        os.kill(pid, signal.SIGSTOP)
        until(lambda: _state(pid) == 'T', timeout=10)
        os.kill(core, signal.SIGKILL)
        until(lambda: _ended(held[core]), timeout=30)
        ended = time.monotonic()
        until(lambda: not _survivors(held), timeout=END_GRACE + SLACK + 10,
              why=lambda: f'still there: {_survivors(held)}')
        took = time.monotonic() - ended
        assert END_GRACE / 2 <= took <= END_GRACE + SLACK, took
        logged = (root / 'service.log').read_text(errors='replace')
        assert f'(pid {pid}) had not ended' in logged and logged.count('was ended by its pidfd') == 1, logged[-2000:]
    finally:
        _release(held)
