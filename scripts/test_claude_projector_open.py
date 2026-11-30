"""Line R1, Audit 2's F1 (WorkOrder [ap:P6XFH2] W1; Report [ap:D2V2HQ]; clarification [ap:BQKQDF] 140): in rows file
mode the host's start never waits on the Projector, and the Projector serves without first reading its whole file.

A rows file grown as Audit 2's ``repro/open_time.py`` grows one, to ``CLAUDE_PROJECTOR_BIG_GIB`` GiB (default 2), is set
against a new file on the same store. The time from the start to the public socket's bind, and to the Projector
serving, are the same within noise, on the fork parent (the live shape) and from disk alike. The whole-file check
(``PRAGMA quick_check``) runs on a short-lived read-only thread beside the passes, and
``health.rows_projection.projector.check`` says while it runs. A slow check that then fails holds up neither a projection
nor a forget's confirmation. Only after it fails is the file set aside (renamed, never deleted) and made again from the
store's history."""
import asyncio
import json
import os
import shutil
import socket
import sqlite3
import struct
import time

import pytest

from claude_headless import projector
from claude_headless.host import Host
from claude_headless.rows import SqliteRows
from claude_headless.store import private_dir
from test_claude_headless_host import auth, builder, until
from test_claude_reader_kit import alive, health, start_host, stop_host, until as poll

GIB = float(os.environ.get('CLAUDE_PROJECTOR_BIG_GIB', '2'))
NOISE = 0.5  # seconds: the big file against a new one, each the better of two starts, on a shared, loaded machine
SID = '55555555-5555-4555-8555-555555555555'   # forgotten while the check runs
KEEP = '66666666-6666-4666-8666-666666666666'  # kept, and made again once the file is set aside
GROWN = '-1111-4111-8111-111111111111'


def frame(store, sid, n):
    value = {'type': 'assistant', 'uuid': f'{sid[:4]}-{n}', 'session_id': sid,
             'message': {'role': 'assistant', 'id': f'm-{n}', 'content': [{'type': 'text', 'text': f'line {n}'}]}}
    raw = (json.dumps(value) + '\n').encode()
    with store.batch():
        private_dir(store.path(sid, 1, 'stdout').parent)
        offset = store.append_bytes(sid, 1, 'stdout', raw)
        store.event(sid, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), time.time(), _frame=raw)


def grow(state, gib):
    """``rows.sqlite3`` grown as ``repro/open_time.py`` grows it: 5,000 rows and their 20,000 parts a conversation.
    Each such conversation has one event in the store and a complete set built through it, so nothing sweeps it."""
    path = state / 'rows.sqlite3'
    store, db = sqlite3.connect(state / 'host.sqlite3', timeout=10), sqlite3.connect(path, timeout=10)
    db.execute('PRAGMA synchronous=OFF')
    body = json.dumps({'origin': 'store:123456', 'text': 'x' * 900, 'calls': [], 'thinking': {}})
    part = json.dumps([['text', ['store:123456', 0, 40, 3]]] * 6)
    n = 0

    def size():
        wal = path.with_name(path.name + '-wal')
        return path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    while size() < gib * (1 << 30):
        sid = f'{n // 5000:08d}{GROWN}'
        seq = store.execute("INSERT INTO events(sid,generation,time,kind,detail) VALUES (?,1,?,'grown','{}')",
                            (sid, time.time())).lastrowid
        store.commit()
        data = SqliteRows.empty()
        data.update(built_through=seq, as_of=seq)
        with db:
            db.executemany('INSERT INTO rows VALUES (?,?,?,?,?,?,?,?,?,?,?)', [
                (sid, 'main', n + i, n + i, f'store:{n + i}', 1, 'assistant', f'u{n + i}', n + i, n + i, body)
                for i in range(5000)])
            db.executemany('INSERT INTO row_parts VALUES (?,?,?,?)', [
                (sid, f'store:{n + i}', k, part) for i in range(5000) for k in range(4)])
            db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)', (sid, json.dumps(data)))
        n += 5000
    db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    db.close()
    store.close()


@pytest.fixture(scope='module')
def big(tmp_path_factory):
    """One file-mode store whose rows file is grown to GIB, with two real conversations of three frames each; removed
    whole at the end (a literal scratch path)."""
    base = tmp_path_factory.mktemp('big')
    state = base / 'state'
    previous = projector.start_override('file')
    try:
        host = Host(state, base / 'build.sock', builder, auth)
    finally:
        projector.start_override(previous)
    try:
        for n in range(3):
            frame(host.store, SID, n)
            frame(host.store, KEEP, n)
        with host.store.batch():
            host.store.db.execute("INSERT OR REPLACE INTO meta VALUES ('rows_projection', 'file')")
        projector.main(None, {'root': str(state), 'events_from': 0, 'until_idle': True})  # the rows file, made
        grow(state, GIB)
        projector.main(None, {'root': str(state), 'events_from': 0, 'until_idle': True})  # its bookkeeping, caught up
    finally:
        host.store.db.close()
        os.close(host.host_lock)
    yield state
    shutil.rmtree(base, ignore_errors=True)


def without_rows_file(big, to):
    shutil.copytree(big, to, ignore=shutil.ignore_patterns('rows.sqlite3*'))
    return to


def projector_part(sock):
    return health(sock)['rows_projection']['projector']


def test_a_big_rows_file_delays_neither_the_bind_nor_the_projector_on_the_fork_parent(big, tmp_path):
    """The live shape (``claude_host.py start``, the Reader on, the Projector a child of the fork parent): the better of
    two starts each, big file against new. Then the big file's check, seen running beside a serving Projector, ends
    ok and the file stays where it is."""
    new = without_rows_file(big, tmp_path / 'new')
    times, checks = {'new': [], 'big': []}, []
    for _ in range(2):
        for name, root in (('new', new), ('big', big)):
            for path in new.glob('rows.sqlite3*'):  # the last run's own file: each 'new' start makes one
                path.unlink()
            sock = tmp_path / f'{name}.sock'
            invoked = time.time()
            start_host(root, sock, reader='on')
            pid = None
            try:
                part = poll(lambda: (lambda p: p if p['state'] == 'serving' else None)(projector_part(sock)), 30,
                            every=0.005)
                serving, pid = time.time() - invoked, part['pid']
                times[name].append((health(sock)['load']['startup']['bound_at'] - invoked, serving))
                if name == 'big':
                    first = part.get('check')
                    last = first if first is None else poll(
                        lambda: (lambda c: c if c.get('state') != 'running' else None)(projector_part(sock)['check']), 60)
                    checks.append((first, last))
            finally:
                stop_host(sock)
                if pid is not None:
                    poll(lambda: not alive(pid), 30)  # the Projector followed its core's end-of-file
    best = {name: (min(b for b, _ in runs), min(s for _, s in runs)) for name, runs in times.items()}
    print('START TIMES (bind, serving) from the start command, seconds:', times, 'GiB', GIB)
    assert best['big'][0] - best['new'][0] < NOISE, times  # the bind does not depend on the rows file
    assert best['big'][1] - best['new'][1] < NOISE, times  # nor does the Projector's serving
    for first, last in checks:
        assert first is not None and last is not None, checks
        if GIB >= 1:
            assert first['state'] == 'running', checks  # health says while the whole-file check still runs
        assert last['state'] == 'ok' and last['seconds'] is not None, checks
    assert not list(big.glob('rows.sqlite3.bad-*'))


def test_the_projectors_first_status_comes_before_its_ready(big):
    """The order on its link that the start above relies on: the Projector's first status comes before its ready, so
    the core never reads ``serving`` without the Projector's own account (``check`` was missing in that window once the
    host answered health in under a millisecond). That status comes before any pass and claims nothing not yet done:
    the kept file's whole-file check still running, the backfill not complete."""
    core, child = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
    proc = projector._child_from_disk(child, {'root': str(big), 'events_from': 0})
    child.close()  # only the Projector keeps its end
    heard = []
    try:
        core.settimeout(30)
        while not heard or heard[-1].get('op') != 'ready':
            data = core.recv(65536)
            assert data, heard  # the Projector ended before its ready
            heard.append(json.loads(data))
    finally:
        core.close()  # its end-of-file: the Projector interrupts its check and exits
        try:
            proc.wait(30)
        except Exception:
            proc.kill()
            raise
    assert [message['op'] for message in heard] == ['status', 'ready'], heard
    first = heard[0]
    assert first['passes'] == 0 and first['backfill'] == 'running', first
    assert first['check']['state'] in (('running',) if GIB >= 1 else ('running', 'ok')), first
    assert not list(big.glob('rows.sqlite3.bad-*'))


def damage_last_freelist_trunk(path):
    """Free eight grown conversations' pages, then damage the last trunk page of the freelist: only a whole-file check
    walks it. A read never does, and a write takes free pages from the first trunk, dozens of trunks away."""
    db = sqlite3.connect(path)
    sids = [row[0] for row in db.execute('SELECT sid FROM row_sets WHERE sid LIKE ? ORDER BY sid LIMIT 8',
                                         (f'%{GROWN}',))]
    with db:
        for table in ('rows', 'row_parts'):
            db.execute(f'DELETE FROM {table} WHERE sid IN ({",".join("?" * len(sids))})', sids)
    db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    page = db.execute('PRAGMA page_size').fetchone()[0]
    db.close()
    with open(path, 'r+b') as out:
        out.seek(32)
        trunk, trunks = struct.unpack('>I', out.read(4))[0], 0
        while True:
            out.seek((trunk - 1) * page)
            following = struct.unpack('>I', out.read(4))[0]
            trunks += 1
            if not following:
                break
            trunk = following
        assert trunks >= 4, trunks
        out.seek((trunk - 1) * page + 4)
        out.write(struct.pack('>I', 0xFFFFFFF0))  # its leaf count, past what a page can hold


def tombstone(host, sid):
    host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1,
                                     'state': 'exited', 'owner': 'gone',
                                     'archived': {'at': 1, 'key': 'claude:cc-' + sid, 'by': 'forget'},
                                     'forget_pending': True})


def close(host):
    for name in ('_rows_file_reader', '_rows_legacy_reader'):
        cached = getattr(host.store, name, None)
        reader = cached[1] if isinstance(cached, tuple) else cached
        if reader is not None and reader is not host.store:
            reader.db.close()
    host.store.db.close()
    os.close(host.host_lock)


async def served(state, during=None):
    """An in-process host on ``state`` (no fork parent: the Projector's disk start): seconds from ``Host.serve``'s entry
    to the bind, and to the Projector serving; ``during(host)`` runs while it serves."""
    previous = projector.start_override('file')
    try:
        host = Host(state, state.parent / 'h.sock', builder, auth)
    finally:
        projector.start_override(previous)
    entered = time.monotonic()
    serving = asyncio.create_task(host.serve())
    try:
        await until(lambda: host.server is not None)
        bound = time.monotonic() - entered
        await until(lambda: host.projector.state == 'serving')
        ready = time.monotonic() - entered
        if during is not None:
            await during(host)
        return bound, ready
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        close(host)


def test_a_big_rows_file_delays_neither_the_bind_nor_serving_from_disk(big, tmp_path):
    """W1's own measure, from ``Host.serve``'s entry, on an in-process host (no fork parent: the Projector's disk start,
    never awaited either): the big file against a new one, the better of two serves each."""
    new = without_rows_file(big, tmp_path / 'new' / 'state')
    times = {'new': [], 'big': []}
    for _ in range(2):
        for name, state in (('new', new), ('big', big)):
            for path in new.glob('rows.sqlite3*'):  # the last serve's own file
                path.unlink()
            times[name].append(asyncio.run(served(state)))
    best = {name: (min(b for b, _ in runs), min(s for _, s in runs)) for name, runs in times.items()}
    print('SERVE TIMES (bind, serving) from Host.serve, seconds:', times, 'GiB', GIB)
    assert best['big'][0] - best['new'][0] < NOISE, times
    assert best['big'][1] - best['new'][1] < NOISE, times
    assert not list(big.glob('rows.sqlite3.bad-*'))


def test_a_slow_check_that_fails_holds_up_neither_the_start_nor_a_projection_nor_a_forget(big, tmp_path):
    """Clarification 140's proof: the big file with its freelist damaged where only the whole-file check looks, served
    in-process. The bind and the Projector's serving take no longer than with a new file. While the slow check runs,
    a new frame is projected and a forget is confirmed. Then the check fails, the file is set aside whole, never
    deleted, and made again from the store's history; the forgotten one stays gone."""
    bad = tmp_path / 'bad' / 'state'
    shutil.copytree(big, bad)
    damage_last_freelist_trunk(bad / 'rows.sqlite3')
    size = (bad / 'rows.sqlite3').stat().st_size
    new = without_rows_file(big, tmp_path / 'new' / 'state')
    seen = {}

    async def during(host):
        def check():
            return host.projector.health_part()['rows_projection']['projector'].get('check') or {}
        await until(lambda: check().get('state') == 'running')
        frame(host.store, KEEP, 3)
        newest = host.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (KEEP,)).fetchone()[0]
        await until(lambda: host.rows('cc-' + KEEP)['as_of'] == newest)
        seen['projected'] = check().get('state')
        tombstone(host, SID)
        host.queue_forget(SID)
        await until(lambda: host.forget_status in ('complete', 'failed'))
        seen['forgot'] = (host.forget_status, host.forget_done, check().get('state'))
        await until(lambda: check().get('state') == 'failed')
        seen['failed'] = check()
        await until(lambda: (lambda head: head['status'] == 'complete' and len(head['rows']) == 4)(
            host.rows('cc-' + KEEP)))
        seen['forgotten'] = host.rows('cc-' + SID)['rows']

    times = {'new': asyncio.run(served(new)), 'bad': asyncio.run(served(bad, during))}
    print('SERVE TIMES (bind, serving) from Host.serve, seconds:', times, 'GiB', GIB, seen)
    assert times['bad'][0] - times['new'][0] < NOISE, times
    assert times['bad'][1] - times['new'][1] < NOISE, times
    assert seen['projected'] == 'running', seen               # projected while the check still ran
    assert seen['forgot'] == ('complete', 1, 'running'), seen  # and a forget confirmed while it ran
    assert 'freelist' in (seen['failed'].get('error') or '').lower(), seen
    assert seen['forgotten'] == []
    aside = [p for p in bad.glob('rows.sqlite3.bad-*') if not p.name.endswith(('-wal', '-shm'))]
    assert len(aside) == 1 and aside[0].stat().st_size >= size, aside  # set aside whole, never deleted
