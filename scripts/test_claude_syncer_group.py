"""Line R2 · group sync on scratch hosts (contract [ap:GVRRGJ] R2.10 items 1-3 and 7; rulings [ap:IYPVIN], [ap:BQKQDF]
84): a stand-in CLI on the channels transport, the same store either mode, the rule that bites, the held Syncer, the
launch's barrier and the fall back. Every budget here is the fixture's own."""
import asyncio
from bisect import bisect_right
from contextlib import asynccontextmanager, contextmanager
import errno
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import struct
import sys
import threading
import time
import uuid

import pytest

from claude_headless import channels, reader, syncer
from claude_headless.host import Host, NativeSession
from claude_headless.store import private_file
from claude_headless.wire import read_packet, write_packet
from test_claude_headless_host import auth, until

HERE = Path(__file__).resolve()
NS = uuid.UUID('7c0d6a52-3f0e-4c11-9a51-2b8f0b6f7a10')
FIXED_SID = '3d2c1b0a-9f8e-4d7c-8b6a-5f4e3d2c1b0a'


def builder(run_dir, **kwargs):
    write = kwargs.get('write') or private_file  # group sync: the host's writer, its syncs in the round ([ap:BQKQDF] 139)
    for name in ('settings.json', 'mcp.json', 'prompt.md'):
        write(run_dir / name, b'fixture')
    return {'argv': [sys.executable, '-u', str(HERE), '--cli', str(run_dir)], 'env': dict(os.environ),
            'safe': {'fixture': True}}


def lines(path):
    complete = path.read_bytes().rpartition(b'\n')[0] if path.exists() else b''
    return [json.loads(value) for value in complete.splitlines()]


def seen(session):
    """Every stdin line the stand-in received."""
    return lines(Path(session.record['run_dir']) / 'seen.jsonl')


def asked(session):
    """Every request the stand-in wrote (logged before it is written)."""
    return lines(Path(session.record['run_dir']) / 'asked.jsonl')


def answers(session):
    counts = {}
    for frame in seen(session):
        if frame.get('type') == 'control_response':
            rid = frame['response']['request_id']
            counts[rid] = counts.get(rid, 0) + 1
    return counts


def written(session):
    """Frames the stand-in wrote: complete lines of its stdout file."""
    return (Path(session.record['run_dir']) / 'stdout.bin').read_bytes().count(b'\n')


def indexed(store, sid):
    return store.db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND stream='stdout' AND kind IN "
                            "('native_frame','unknown_frame','malformed_frame','unsupported_frame')", (sid,)).fetchone()[0]


@pytest.fixture
def mode():
    previous = syncer.start_override(None)
    yield syncer.start_override
    syncer.start_override(previous)


@asynccontextmanager
async def hosted(root):
    host = Host(root / 'state', root / 'host.sock', builder, auth, stdio_proof={'ok': True})
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.supervisor_task is not None)  # bound (an old socket file proves nothing)
    try:
        yield host
    finally:
        if host.syncer is not None:
            host.syncer.hold.clear()
        host.supervisor_task.cancel()
        await asyncio.gather(host.supervisor_task, return_exceptions=True)
        for task in host.supervisor.actions.values():
            task.cancel()
        for session in list(host.sessions.values()):
            if session.process.returncode is None:
                session.process.terminate()  # the exact, owned fixture PID only
            if session.infrastructure_error:
                for task in session.tasks:
                    task.cancel()
            else:
                await until(lambda: session.record.get('owner') == 'gone')
            await asyncio.gather(*session.tasks, return_exceptions=True)
            for task in session.control_tasks:
                task.cancel()
            await asyncio.gather(*session.control_tasks, return_exceptions=True)
            for reader in (session.process.stdout, session.process.stderr):
                if reader.fd is not None:
                    os.close(reader.fd)
                    reader.fd = None
            session.process.stdin.close()
            await until(lambda: session.process.returncode is not None)
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        host.store.db.close()
        os.close(host.host_lock)


async def launch(host, cwd, sid=None):
    row = await host.launch(native_uuid=sid or str(uuid.uuid4()), cwd=str(cwd), model='haiku', effort='low',
                            system_prompt='fixture')
    session = host.sessions[row['native_uuid']]
    await until(lambda: row.get('state') == 'ready' and not row.get('setting_control_pending')
                and not row.get('pending_control_requests') and not session.writer_busy)
    return session


async def send(session, text, mid=None, steer=False, done=True):
    mid = mid or str(uuid.uuid5(NS, f'{session.sid}-{text}-{time.monotonic_ns()}'))
    receipt = await session.send(mid, text, text, steer=steer)
    if done:
        await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
    return mid, receipt


# ------------------------------------------------------------------------------------------------- R2.10 item 1

def test_inline_by_default_and_the_switch(tmp_path, mode):
    async def scenario():
        async with hosted(tmp_path) as host:
            assert host.syncer is None and 'sync' not in await host.dispatch({'method': 'health'})
            assert host.store.sync_hook is None and host.store.raw_hook is None
            assert host.store.db.execute('PRAGMA synchronous').fetchone()[0] == 2
            session = await launch(host, tmp_path)
            assert session.process.stdout.at_end is None and host.channel_tail_task is not None
            await send(session, 'hello')
            assert await host.dispatch({'method': 'sync_switch', 'params': {}}) == {
                'mode': 'inline', 'next': 'inline', 'takes_effect': 'next warm restart'}
            assert (await host.dispatch({'method': 'sync_switch', 'params': {'to': 'group'}}))['next'] == 'group'
            with pytest.raises(ValueError):
                await host.dispatch({'method': 'sync_switch', 'params': {'to': 'fast'}})
        async with hosted(tmp_path) as host:  # the stored key decides the next start
            assert host.syncer is not None and host.syncer.mode == 'group'
            health = (await host.dispatch({'method': 'health'}))['sync']
            assert (health['mode'], health['next'], health['state'], health['epoch']) == ('group', 'group', 'running', 0)
            assert (await host.dispatch({'method': 'sync_switch', 'params': {'to': 'inline'}}))['next'] == 'inline'
        async with hosted(tmp_path) as host:
            assert host.syncer is None
            assert host.store.db.execute("SELECT value FROM meta WHERE key='sync_run'").fetchone() is None
    asyncio.run(scenario())


# ------------------------------------------------------------------------------- group mode, end to end; counters

def test_group_round_trip_tail_barriers_and_counters(tmp_path, mode):
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            assert sync.state == 'running' and host.channel_tail_task is None
            assert [host.store.db.execute(f'PRAGMA {name}').fetchone()[0]
                    for name in ('synchronous', 'wal_autocheckpoint')] == [1, 0]
            session = await launch(host, tmp_path)
            assert session.process.stdout.at_end is not None  # read as inline, no sync on the read path
            mid, _ = await send(session, 'hello')
            await send(session, 'stream 40 400')
            assert [frame['uuid'] for frame in seen(session) if frame.get('type') == 'user'].count(mid) == 1
            requests = [frame['request_id'] for frame in asked(session)]
            assert len(requests) >= 8
            await until(lambda: all(answers(session).get(rid) == 1 for rid in requests))
            await until(lambda: indexed(host.store, session.sid) == written(session))
            health = (await host.dispatch({'method': 'health'}))['sync']
            assert health['cycles'] > 0 and health['log_syncs'] > 0 and health['raw_syncs'] > 0
            assert health['barrier_ms']['count'] >= len(requests) and health['raw_lag_ms']['count'] > 0
            assert health['channels']['synced_for_barriers'] > 0  # each answer's session synced before it
            splits = health['barrier_split']  # clarification 123(1): every released waiter's time, split by part
            # a writer's barrier met at its call never waits, so is never split
            assert splits['writer']['released'] + health['barrier']['met_at_call'] >= len(requests)
            assert sum(split['released'] for split in splits.values()) == health['barrier_ms']['count']
            for split in splits.values():
                timed = split['released'] - split['released_inline']
                assert {hist['count'] for hist in split['parts_ms'].values()} == {timed}
                assert sum(split['rounds_missed'].values()) == timed
            assert health['syscalls_ms']['fsync']['count'] >= health['log_syncs'] - 1
            assert abs(health['log_round_parts_ms']['rounds'] - health['log_syncs']) <= 1
            assert health['thread'] == 'claude-syncer' and sync.thread.name == 'claude-syncer'
            durable = health['durable']
            stdout = Path(session.record['run_dir']) / 'stdout.bin'
            key = str(stdout.relative_to(host.store.root))
            assert 0 < durable[key] <= stdout.stat().st_size and durable['host.sqlite3-wal'] > 32
            assert health['durable_seq'] <= health['commit_seq']
    asyncio.run(scenario())


# ----------------------------------------------------------------------------------------------- R2.10 item 2

VOLATILE = {'pid', 'process_witness', 'context_binding_sha256', 'native_transcript_path_expected', 'auth'}
SEQ_KEYS = {'built_through', 'changed', 'seq', 'events_through', 'head', 'through'}  # event seqs held as numbers
OPAQUE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{64}|[0-9a-f]{32}')


def dump(root):
    """Every table of one finished store, normalized: times, pids and paths out; cursors and seqs as event ordinals;
    opaque ids as placeholders by first appearance in event order."""
    db = sqlite3.connect(f'file:{root / "host.sqlite3"}?mode=ro', uri=True)
    db.row_factory = sqlite3.Row
    identity = db.execute("SELECT value FROM meta WHERE key='identity'").fetchone()[0]
    seqs = [row[0] for row in db.execute('SELECT seq FROM events ORDER BY seq')]
    ordinal = {seq: index for index, seq in enumerate(seqs)}

    def rank(value):
        return bisect_right(seqs, value)  # a watermark as the count of surviving events at or below it
    names = {}

    def name(match):
        text = match.group(0)
        if text == FIXED_SID or text.startswith(FIXED_SID):
            return text
        return names.setdefault(text, f'<{len(names)}>')

    def normal(value):
        if isinstance(value, dict):
            return {key: rank(item) if key in SEQ_KEYS and type(item) is int else normal(item)
                    for key, item in sorted(value.items()) if key not in VOLATILE}
        if isinstance(value, list):
            return [normal(item) for item in value]
        if isinstance(value, float):
            return 0.0
        if isinstance(value, str):
            value = value.replace(str(root.parent), 'ROOT')
            value = re.sub(re.escape(identity) + r':(\d+)', lambda m: f'C{ordinal.get(int(m.group(1)), "?")}', value)
            return OPAQUE.sub(name, value)
        return value

    def body(text):
        try:
            return normal(json.loads(text))
        except (TypeError, ValueError):
            return normal(text)
    out = {'events': [(row['sid'], row['generation'], row['kind'], body(row['detail']), row['stream'], row['offset'],
                       row['length']) for row in db.execute('SELECT * FROM events ORDER BY seq')]}
    for table, key in (('receipts', 'mid'), ('permissions', 'rid'), ('controls', 'rid'), ('incidents', 'rid'),
                       ('recoveries', 'rid')):
        out[table] = sorted((normal(row['sid']), normal(row[key]), json.dumps(body(row['body']), sort_keys=True))
                            for row in db.execute(f'SELECT * FROM {table}'))
    out['sessions'] = sorted((row['sid'], json.dumps(body(row['record']), sort_keys=True))
                             for row in db.execute('SELECT * FROM sessions'))
    out['stream_ends'] = sorted(tuple(row) for row in db.execute('SELECT * FROM stream_ends'))
    out['task_inputs'] = sorted((row['sid'], row['generation'], row['kind'], normal(str(row['lookup_key'])),
                                 ordinal.get(row['seq'], row['seq'])) for row in db.execute('SELECT * FROM task_inputs'))
    out['results'] = sorted((row['sid'], normal(row['identity']), ordinal.get(row['seq']), row['background'],
                             json.dumps(body(row['body']), sort_keys=True)) for row in db.execute('SELECT * FROM results'))
    for table in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
        out[table] = sorted(json.dumps(normal({key: (rank(row[key]) if key in SEQ_KEYS and type(row[key]) is int else
                                                     (body(row[key]) if key == 'body' else row[key]))
                                               for key in row.keys()}), sort_keys=True)
                            for row in db.execute(f'SELECT * FROM {table}'))
    db.close()
    return out


def test_the_same_scripted_run_leaves_the_same_rows_either_mode(tmp_path, mode, monkeypatch):
    # The storage path's proof, event for event: the read-coalescing window (clarification 110(5)) moves only when a
    # read happens, and so how the reads interleave with the writer's evidence; it has its own test.
    monkeypatch.setattr(syncer, 'COALESCE_SECONDS', 0.0)
    original, failed = NativeSession.frame, []

    def frame(self, data, *args, **kwargs):
        if data is not None and b'FAIL-ONCE' in data and not failed:
            failed.append(True)
            raise sqlite3.OperationalError('fixture storage failure, once')
        return original(self, data, *args, **kwargs)
    monkeypatch.setattr(NativeSession, 'frame', frame)

    async def run(which):
        mode(which)
        failed.clear()
        root = tmp_path / ('mode-i' if which == 'inline' else 'mode-g')  # equal lengths: equal frame bytes
        root.mkdir()
        async with hosted(root) as host:
            assert (host.syncer is None) == (which == 'inline')
            session = await launch(host, root, FIXED_SID)
            await send(session, 'script 1', mid=str(uuid.uuid5(NS, 'm1')))
            await send(session, 'hello', mid=str(uuid.uuid5(NS, 'm2')))
            await send(session, 'steer-text', mid=str(uuid.uuid5(NS, 'm3')), steer=True)
            m4, _ = await send(session, 'script 2', mid=str(uuid.uuid5(NS, 'm4')), done=False)
            await until(lambda: session.infrastructure_error)  # the rollback
            await asyncio.sleep(.2)
            session.clear_infrastructure_error('fixture release')
            await until(lambda: (session.store.get('receipts', session.sid, m4) or {}).get('completed'))
            await send(session, 'exit', mid=str(uuid.uuid5(NS, 'm5')))
            await until(lambda: session.record.get('state') == 'exited' and session.record.get('owner') == 'gone')
            assert failed
        return dump(root / 'state')
    inline = asyncio.run(run('inline'))
    group = asyncio.run(run('group'))
    assert len(inline['events']) > 60 and any(event[2] == 'infrastructure_error_cleared' for event in inline['events'])
    for table in inline:
        assert group[table] == inline[table], table


# ----------------------------------------------------------------------------------------------- R2.10 item 3

class Tracer:
    """Every fsync and fdatasync, with its thread and its first frames outside the os module."""

    def __init__(self, monkeypatch):
        self.calls, self.on = [], False
        for name in ('fsync', 'fdatasync'):
            real = getattr(os, name)

            def traced(fd, real=real, name=name):
                if self.on and threading.get_ident() == threading.main_thread().ident:
                    frame, where = sys._getframe(1), []
                    while frame is not None and len(where) < 3:
                        where.append(f'{Path(frame.f_code.co_filename).name}:{frame.f_code.co_name}')
                        frame = frame.f_back
                    self.calls.append((name, ' < '.join(where)))
                return real(fd)
            monkeypatch.setattr(os, name, traced)

    async def window(self, sessions, text):
        """One streaming window: every session streams (Sends, frames, hook and permission answers); returns the
        core thread's syncs in it."""
        self.calls, self.on = [], True
        try:
            await asyncio.gather(*(send(session, text) for session in sessions))
            for session in sessions:
                await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
        finally:
            self.on = False
        return list(self.calls)


def test_the_core_thread_makes_no_sync_while_streaming_and_the_guard_bites(tmp_path, mode, monkeypatch):
    mode('group')
    tracer = Tracer(monkeypatch)

    async def scenario():
        async with hosted(tmp_path) as host:
            sessions = [await launch(host, tmp_path) for _ in range(3)]
            assert await tracer.window(sessions, 'stream 60 300') == []
            assert [host.store.db.execute(f'PRAGMA {name}').fetchone()[0]
                    for name in ('synchronous', 'wal_autocheckpoint')] == [1, 0]
            retained = channels.Reader.retained

            def planted(self):
                os.fsync(self.fd)  # a planted violation: a sync on the core's thread in every read
                return retained(self)
            monkeypatch.setattr(channels.Reader, 'retained', planted)
            caught = await tracer.window(sessions, 'stream 30 300')
            assert caught and all('planted' in where for _, where in caught)
            monkeypatch.setattr(channels.Reader, 'retained', retained)
            assert await tracer.window(sessions, 'stream 60 300') == []
            assert (await host.dispatch({'method': 'health'}))['sync']['state'] == 'running'
    asyncio.run(scenario())


def test_no_answer_is_written_while_the_syncer_is_held(tmp_path, mode):
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            mid, _ = await send(session, 'stream 400 120', done=False)
            await until(lambda: len(answers(session)) >= 2)
            host.syncer.hold.set()
            await until(lambda: not host.syncer.in_cycle)
            await asyncio.sleep(.3)  # writes released by a cycle that ended before the hold land now
            before, asked_before = dict(answers(session)), len(asked(session))
            await asyncio.sleep(2.0)
            assert answers(session) == before and len(asked(session)) > asked_before  # requests came, none answered
            assert (await host.dispatch({'method': 'health'}))['sync']['state'] == 'running'
            released = host.syncer.written_in_release
            host.syncer.hold.clear()
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            # Clarification 121: the writer that waited had its answer written by the barrier's own release.
            assert host.syncer.written_in_release > released
    asyncio.run(scenario())


def test_the_barrier_release_writes_only_under_its_condition_in_order_and_hands_back_errors(tmp_path, mode):
    """Clarification 121: a waiter's write is made by the release under exactly the condition that resolves it (its
    commit durable and its channel needs met), never for a cancelled writer, in the order the waiters came, and a
    write's error is handed back as the future's result; met at the call, the answer is None and the caller writes."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync, made, loop = host.syncer, [], asyncio.get_running_loop()
            sync.hold.set()  # no round of the Syncer's own releases these
            await until(lambda: not sync.in_cycle)

            def waiter(seq, name, needs=(), fail=None):
                future = loop.create_future()

                def write():
                    if fail is not None:
                        raise fail
                    made.append(name)
                sync.waiters.append((seq, future, time.monotonic(), needs, write))
                return future
            durable = sync.durable_seq
            later = waiter(durable + 1, 'later')                                    # its commit not yet durable
            blocked = waiter(durable, 'blocked', (('nowhere/stdout.bin', Path('/nonexistent'), 1),))  # its bytes not
            cancelled = waiter(durable, 'cancelled')
            cancelled.cancel()                                                      # its writer went away
            first, second = waiter(durable, 'first'), waiter(durable, 'second')
            broken = waiter(durable, 'broken', fail=BrokenPipeError(32, 'Broken pipe'))
            # Audit 3 F3: a write whose own storage guard holds its input back answers 'withheld', writing nothing.
            future = loop.create_future()
            sync.waiters.append((durable, future, time.monotonic(), (), lambda: 'withheld'))
            before, held_back = sync.written_in_release, getattr(sync, 'withheld_in_release', 0)
            sync._release(durable)
            assert future.result() == 'withheld' and sync.withheld_in_release == held_back + 1
            assert made == ['first', 'second'] and first.result() == second.result() == 'written'
            assert isinstance(broken.result(), BrokenPipeError) and sync.written_in_release == before + 2
            assert not later.done() and not blocked.done()
            sync._release(durable + 1)  # the round that makes its commit durable
            assert made == ['first', 'second', 'later'] and later.result() == 'written' and not blocked.done()
            sync.waiters = [entry for entry in sync.waiters if entry[1] is not blocked]
            blocked.cancel()
            met = sync.met_at_call
            assert await sync.durable(seq=durable, write=lambda: made.append('caller')) is None
            assert made[-1] == 'later' and sync.met_at_call == met + 1  # met at the call: the caller writes
            sync.hold.clear()
    asyncio.run(scenario())


def window_ways(before, after):
    """``health.sync.wave.ways`` over a window: each way's rounds and files, and by size, after minus before."""
    out = {}
    for way, end in after.items():
        start, sizes = before.get(way) or {}, {}
        for size, cell in end['by_files'].items():
            was = (start.get('by_files') or {}).get(size) or {'rounds': 0, 'files': 0}
            if cell['rounds'] - was['rounds']:
                sizes[size] = {'rounds': cell['rounds'] - was['rounds'], 'files': cell['files'] - was['files']}
        out[way] = {'rounds': end['rounds'] - start.get('rounds', 0), 'files': end['files'] - start.get('files', 0),
                    'by_files': sizes}
    return out


def test_a_round_s_file_syncs_run_in_turn_and_a_burst_s_round_as_one_wave(tmp_path, mode, monkeypatch):
    """Clarification 129, the adaptive wave: by default (WAVE_WIDTH 1, no pool) a log round's file syncs run one after
    another on the Syncer's thread (the wave cost B2 about 20 ms at p99 over W1). With a scratch host's wave wider than
    one, a round with fewer than WAVE_FROM still runs them in turn (two or three in flight each ran slower on this
    device), and a burst's round of at least WAVE_FROM as one wave on the pool. Every answer is still written only
    after its bytes and its commit are synced, either way; each way's rounds are counted by size."""
    mode('group')

    async def scenario(name, width, start):
        root = tmp_path / name
        root.mkdir()
        async with hosted(root) as host:
            sync = host.syncer
            assert (sync.wave, sync.wave_from) == (width, start) and (sync.pool is not None) == (width > 1)
            session = await launch(host, root)
            # The launch's own round syncs its new files and directories (clarification 134(2)(ii)), a burst by the
            # wave's rule: the ways judged here are the stream's alone, its window's rounds.
            before = (await host.dispatch({'method': 'health'}))['sync']['wave']['ways']
            await send(session, 'stream 40 300')
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            wave = (await host.dispatch({'method': 'health'}))['sync']['wave']
            assert wave['pool'] == (width if width > 1 else 0) and wave['from'] == start and wave['width']['count'] > 0
            return window_ways(before, wave['ways'])
    assert (syncer.WAVE_WIDTH, syncer.WAVE_FROM) == (1, 4)
    ways = asyncio.run(scenario('default', 1, 4))
    assert ways['wave']['rounds'] == 0 and ways['serial']['rounds'] > 0, ways  # no pool: never a wave
    assert sum(size['rounds'] for size in ways['serial']['by_files'].values()) == ways['serial']['rounds'], ways
    monkeypatch.setenv('CLAUDE_HOST_SYNC_WAVE', '16')
    ways = asyncio.run(scenario('adaptive', 16, 4))
    # One session's rounds hold its stdin.bin and its channel file at most: below the threshold, all in turn.
    assert ways['serial']['rounds'] > 0 and ways['wave']['rounds'] == 0, ways
    assert set(ways['serial']['by_files']) <= {'1', '2-3'} and not ways['wave']['by_files'], ways
    monkeypatch.setenv('CLAUDE_HOST_SYNC_WAVE_FROM', '2')
    ways = asyncio.run(scenario('from-2', 16, 2))
    # A round of two or more is now a wave; a round of one is synced in turn (counted by size either way).
    assert ways['wave']['rounds'] > 0 and ways['wave']['files'] >= 2 * ways['wave']['rounds'], ways
    assert ways['serial']['files'] == ways['serial']['rounds'], ways
    assert set(ways['serial']['by_files']) <= {'1'} and '1' not in ways['wave']['by_files'], ways


def test_the_barrier_wake_jumps_the_loop_queue_and_falls_back_to_its_back(tmp_path, mode):
    """Clarification 127: on CPython 3.12's selector loop the log round's wake goes to the front of the loop's ready
    queue, so its release runs before callbacks already queued; on any other loop (here: the front forced off) it
    goes to the back through call_soon_threadsafe, after them. Either way the covered waiter is released, and health
    names the path and counts each."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync, loop, order = host.syncer, asyncio.get_running_loop(), []
            if sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12):
                assert sync.front is not None and sync.front is loop._ready  # the fast path is the one 3.12 takes
            path = (await host.dispatch({'method': 'health'}))['sync']['barrier_wake']['path']
            assert path == ('front' if sync.front is not None else 'back')
            sync.hold.set()  # no round of the Syncer's own: this test schedules the wakes
            await until(lambda: not sync.in_cycle)
            durable = sync.durable_seq
            for front in (syncer._front(loop), None):
                sync.front, name = front, 'front' if front is not None else 'back'
                future = loop.create_future()
                sync.waiters.append((durable, future, time.monotonic(), (), lambda name=name: order.append(name)))
                for index in range(5):
                    loop.call_soon(order.append, f'{name} queued {index}')
                thread = threading.Thread(target=sync._schedule_wake, args=(durable,))  # as the Syncer's thread does
                thread.start()
                thread.join()
                await until(lambda: future.done())
                assert future.result() == 'written'
                queued = [index for index, item in enumerate(order) if item.startswith(f'{name} queued')]
                assert (order.index(name) < queued[0]) if front is not None else (order.index(name) > queued[-1]), order
            wakes = (await host.dispatch({'method': 'health'}))['sync']['barrier_wake']
            assert wakes['front'] >= 1 and wakes['back'] >= 1
            sync.front = syncer._front(loop)
            sync.hold.clear()
    asyncio.run(scenario())


def test_a_control_frame_s_reader_wake_and_its_task_jump_the_loop_queue_and_fall_back_to_its_back(tmp_path, mode):
    """Clarification 132(2)(a): a reader whose new bytes hold a control frame is woken at the front of the loop's
    ready queue and, on CPython 3.12's selector loop, its task (the event's waiter) resumes in the very next callback,
    before callbacks already queued; with the resume not possible its wake still runs first and the task resumes at the
    back; on any other loop both go to the back, after them. The loop's call_soon is never left shadowed. A streamed
    script's callback requests take the front path and are each answered once."""
    mode('group')

    class Waiting:                  # a reader's part the wake touches: its event, its path and offset for _Entry
        def __init__(self, name):
            self.name, self.wake, self.path, self.offset = name, asyncio.Event(), Path('/nonexistent') / name, 0

    async def scenario():
        async with hosted(tmp_path) as host:
            sync, loop, order = host.syncer, asyncio.get_running_loop(), []
            if sys.implementation.name == 'cpython' and sys.version_info[:2] == (3, 12):
                assert sync.front is loop._ready and sync.first_resume  # the fast path is the one 3.12 takes
                assert (await host.dispatch({'method': 'health'}))['sync']['reader_wake']['path'] == 'front+resume'
            sync.hold.set()  # no round of the Syncer's own: this test schedules the wakes
            await until(lambda: not sync.in_cycle)
            for front, resume in ((syncer._front(loop), True), (syncer._front(loop), False), (None, False)):
                sync.front, sync.first_resume = front, resume
                name = 'front+resume' if resume else 'front' if front is not None else 'back'
                reader = Waiting(name)
                entry = syncer._Entry(reader, None, name)

                async def reading(reader=reader):
                    await reader.wake.wait()
                    order.append(reader.name)  # in the step its resume runs
                task = asyncio.create_task(reading())
                await asyncio.sleep(0)         # it waits on its event now
                for index in range(5):
                    loop.call_soon(order.append, f'{name} queued {index}')
                thread = threading.Thread(target=sync._schedule_first, args=([entry], time.monotonic()))
                thread.start()                 # as the Syncer's thread does
                thread.join()
                await task
                queued = [index for index, item in enumerate(order) if item.startswith(f'{name} queued')]
                if resume:
                    assert order.index(name) < queued[0], order
                else:
                    assert order.index(name) > queued[-1], order
                assert entry.woke_path == ('first' if front is not None else 'back') and entry.woke_at is not None
                assert 'call_soon' not in vars(loop)  # the shadow is only ever around the wake's own set()
            wake = (await host.dispatch({'method': 'health'}))['sync']['reader_wake']
            assert wake['first'] >= 2 and wake['resumed_first'] >= 1, wake
            assert wake['lag_ms']['first']['count'] >= 2 and wake['lag_ms']['back']['count'] >= 1, wake
            sync.front, sync.first_resume = syncer._front(loop), syncer._first_resume(loop)
            sync.hold.clear()
            if sync.first_resume:          # the streamed path: a hook and a permission request, each answered once
                session = await launch(host, tmp_path)
                before = (await host.dispatch({'method': 'health'}))['sync']['reader_wake']
                await send(session, 'script 1')
                assert asked(session) and all(answers(session).get(f['request_id']) == 1 for f in asked(session))
                after = (await host.dispatch({'method': 'health'}))['sync']['reader_wake']
                assert after['first'] > before['first'] and after['resumed_first'] > before['resumed_first'], after
                assert after['resume_ms']['first']['count'] > before['resume_ms']['first']['count'], after
    asyncio.run(scenario())


def test_only_a_control_frame_s_wake_jumps_and_every_other_wake_is_decided_as_before(tmp_path):
    """Clarification 132(2)(a): the tail answers 'control' for new bytes holding a control frame, looked for first
    (so even as its window ends, or with the window off); a delta still waits in its window, a window that ended is
    'window', a turn's result and a file shorter than what was read are 'now', exactly as before. A control frame that
    begins past the woken read's first 64 KiB is counted (its read comes after the reader's own fairness yield)."""
    path = tmp_path / 'stdout.bin'
    path.write_bytes(b'')
    fd = os.open(path, os.O_RDONLY)
    sync = syncer.Syncer.__new__(syncer.Syncer)   # only _wake_now's own state
    sync.coalesce, sync.woken_by_window, sync.woken_by_control = .1, 0, 0
    sync.peeked_bytes = sync.control_past_first_read = 0

    class Read:
        path, offset = tmp_path / 'stdout.bin', 0

    def at(offset, due=None):
        entry = syncer._Entry(Read(), fd, 'stdout.bin')
        entry.seen = entry.peeked = offset
        entry.due = due
        return entry

    def grow(data):
        with open(path, 'ab') as handle:
            handle.write(data)
        return path.stat().st_size
    try:
        now = time.monotonic()
        one = grow(b'{"type":"stream_event","event":{"delta":{"text":"x"}}}\n')
        assert sync._wake_now(at(0), one, now) is False                 # a delta waits in its window
        assert sync._wake_now(at(0, due=now - 1), one, now) == 'window'  # its window over: after the barrier wake
        two = grow(b'{"type":"result","subtype":"success"}\n')
        assert sync._wake_now(at(one), two, now) == 'now'                # a turn's result: at once, in its order
        three = grow(b'{"type":"control_request","request_id":"r1","request":{"subtype":"can_use_tool"}}\n')
        assert sync._wake_now(at(two), three, now) == 'control'
        assert sync._wake_now(at(two, due=now - 1), three, now) == 'control'  # first, even as its window ends
        split = at(two)
        split.peeked = two + 5                                            # '"cont' seen by an earlier peek
        assert sync._wake_now(split, three, now) == 'control'             # a marker split by two writes is found
        assert sync._wake_now(at(three + 1), three, now) == 'now'         # shorter than what was read
        assert sync.control_past_first_read == 0
        far = grow(b'{"type":"assistant","text":"' + b'x' * 70000 + b'"}\n'
                   b'{"type":"control_request","request_id":"r2","request":{"subtype":"hook_callback"}}\n')
        assert sync._wake_now(at(three), far, now) == 'control' and sync.control_past_first_read == 1
        sync.coalesce = 0                                                 # the window off (a scratch knob)
        assert sync._wake_now(at(0), one, now) == 'now'
        assert sync._wake_now(at(two), three, now) == 'control'
    finally:
        os.close(fd)


# ------------------------------------------------------ clarification 125(b): the Send's reply written by the release

def send_packet(session, mid, text):
    return {'method': 'send', 'params': {'execution_id': session.record['execution_id'],
                                         'generation': session.generation, 'mid': mid, 'submitted': text,
                                         'original': text}}


async def raw_packet(reader):
    """One framed reply's exact payload bytes."""
    length = struct.unpack('!Q', await reader.readexactly(8))[0]
    return await reader.readexactly(length)


def at_barrier_with_reply(sync):
    return any(len(waiter) > 6 and waiter[6] is not None for waiter in sync.waiters)


def test_a_send_s_reply_is_written_once_by_its_barrier_s_release_and_replies_keep_their_order(tmp_path, mode,
                                                                                               monkeypatch):
    """Clarification 125(b): under group sync a Send that waits at its barrier is answered by the release itself:
    exactly one reply packet, byte for byte what the connection would have written for the Send's result, and the
    next request on the same connection gets the next packet. A refusal and every other verb are written by the
    connection as before, the release writing nothing for them."""
    mode('group')
    returned, real = [], NativeSession.send

    async def recording(self, *args, **kwargs):
        receipt = await real(self, *args, **kwargs)
        returned.append(receipt)
        return receipt
    monkeypatch.setattr(NativeSession, 'send', recording)

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            reader, writer = await asyncio.open_unix_connection(host.socket_path)
            try:
                sync.hold.set()             # the Send waits at its barrier until the hold ends
                await until(lambda: not sync.in_cycle)
                replied, mid = sync.replied_in_release, str(uuid.uuid4())
                await write_packet(writer, send_packet(session, mid, 'deltas 200 100'))
                await until(lambda: at_barrier_with_reply(sync))
                with pytest.raises(asyncio.TimeoutError):
                    await asyncio.wait_for(reader.readexactly(1), .3)  # nothing answered before its sync
                sync.hold.clear()
                payload = await asyncio.wait_for(raw_packet(reader), 10)
                assert sync.replied_in_release == replied + 1
                await until(lambda: returned)
                assert payload == json.dumps({'ok': True, 'result': returned[-1]}, ensure_ascii=False,
                                             separators=(',', ':')).encode('utf-8')
                # A refusal (its turn still streams): the connection's own packet, and only that one.
                await write_packet(writer, send_packet(session, str(uuid.uuid4()), 'refused'))
                refusal = json.loads(await asyncio.wait_for(raw_packet(reader), 10))
                assert not refusal['ok'] and refusal['error'] == 'RuntimeError' and 'busy' in refusal['message']
                await write_packet(writer, {'method': 'health'})  # every other verb as before, in its order
                health = json.loads(await asyncio.wait_for(raw_packet(reader), 10))
                assert health['ok'] and health['result']['sync']['barrier']['replied_in_release'] == replied + 1
                await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            finally:
                writer.close()
    asyncio.run(scenario())


def test_a_duplicate_send_waits_on_the_command_lock_and_finds_the_receipt_the_release_answered(tmp_path, mode):
    """Clarification 125(b): with the first Send at its barrier (holding the command lock), the same Send on another
    connection waits on the lock, then finds the receipt on disk: each caller one packet, the release writing only
    the first, the message written to the CLI once."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            first = await asyncio.open_unix_connection(host.socket_path)
            second = await asyncio.open_unix_connection(host.socket_path)
            try:
                sync.hold.set()
                await until(lambda: not sync.in_cycle)
                replied, mid = sync.replied_in_release, str(uuid.uuid4())
                await write_packet(first[1], send_packet(session, mid, 'hello'))
                await until(lambda: at_barrier_with_reply(sync))
                await write_packet(second[1], send_packet(session, mid, 'hello'))
                await asyncio.sleep(.2)
                assert session.command_lock.locked()  # the duplicate waits behind the first, at its barrier
                sync.hold.clear()
                one = json.loads(await asyncio.wait_for(raw_packet(first[0]), 10))
                two = json.loads(await asyncio.wait_for(raw_packet(second[0]), 10))
                assert one['ok'] and two['ok'] and one['result']['message_uuid'] == two['result']['message_uuid'] == mid
                assert sync.replied_in_release == replied + 1  # the duplicate's receipt came from the store
                await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
                lines = session.store.path(session.sid, session.generation, 'stdin').read_bytes().splitlines()
                assert sum(json.loads(line).get('uuid') == mid for line in lines) == 1
            finally:
                for _, writer in (first, second):
                    writer.close()
    asyncio.run(scenario())


def test_after_the_release_wrote_no_error_sends_a_second_packet_and_a_failed_write_closes_the_connection(
        tmp_path, mode, monkeypatch):
    """Clarification 125(b): an error raised after the release wrote a Send's reply never sends a second packet (the
    next request gets the next one); a write error in the release closes the connection as a failed reply does today,
    and the Send stands (accepted, written once); the host serves on."""
    mode('group')
    real, armed, breaking = NativeSession.send, [], []

    async def wrapped(self, *args, reply=None, **kwargs):
        if breaking and reply is not None:
            original = reply

            def reply(result):
                armed.append(True)
                try:
                    original(result)
                finally:
                    armed.clear()
        receipt = await real(self, *args, reply=reply, **kwargs)
        if not breaking:
            raise RuntimeError('an error after the release wrote')
        return receipt
    real_write = asyncio.StreamWriter.write

    def write(self, data):
        if armed:
            raise ConnectionResetError('the peer went away')
        return real_write(self, data)
    monkeypatch.setattr(NativeSession, 'send', wrapped)
    monkeypatch.setattr(asyncio.StreamWriter, 'write', write)

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            for broken in (False, True):
                if broken:
                    breaking.append(True)
                reader, writer = await asyncio.open_unix_connection(host.socket_path)
                try:
                    sync.hold.set()
                    await until(lambda: not sync.in_cycle)
                    mid = str(uuid.uuid4())
                    await write_packet(writer, send_packet(session, mid, 'hello'))
                    await until(lambda: at_barrier_with_reply(sync))
                    sync.hold.clear()
                    if not broken:
                        first = json.loads(await asyncio.wait_for(raw_packet(reader), 10))
                        assert first['ok'] and first['result']['message_uuid'] == mid
                        await write_packet(writer, {'method': 'health'})
                        assert 'protocol_version' in json.loads(await asyncio.wait_for(raw_packet(reader), 10))['result']
                    else:
                        with pytest.raises(asyncio.IncompleteReadError):
                            await asyncio.wait_for(read_packet(reader), 10)  # closed with no packet
                    receipt = session.store.get('receipts', session.sid, mid)  # the Send stands, answered or not
                    assert receipt['message_uuid'] == mid and receipt['durable']
                    await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
                finally:
                    writer.close()
            breaking.clear()
            assert (await host.dispatch({'method': 'health'}))['sync']['state'] == 'running'
    asyncio.run(scenario())


def test_an_input_decided_in_a_batch_waits_for_its_own_commit_and_no_later_one(tmp_path, mode, monkeypatch):
    """Clarification 123(1): an input decided inside a read's batch has that batch's commit as its writer's log
    target (the request's event, its decision and its intent are that one transaction), so the commits other sessions
    make after it never hold its barrier; an input decided outside a batch keeps the call-time target."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync, store, made = host.syncer, host.store, []
            monkeypatch.setattr(sync, '_needs', lambda session: ())  # the log target alone
            sync.hold.set()  # no round of the Syncer's own: each waiter is released by hand
            await until(lambda: not sync.in_cycle)

            def commit(value):
                with store.batch(defer_sync=True):
                    store.db.execute('INSERT OR REPLACE INTO meta VALUES (?,?)', ('leg6_probe', value))
                    if value == 'decided':
                        sync.prepare(None, 'inside')
            commit('decided')
            decided, before = store.commit_seq, sync.decided_targets
            commit('other session 1')
            commit('other session 2')  # as other sessions' reads would commit before this writer's barrier
            sync.prepare(None, 'outside')  # outside a batch: its writer keeps the call-time target
            assert decided > sync.durable_seq and store.commit_seq == decided + 2
            inside = asyncio.ensure_future(sync.durable(intent='inside', write=lambda: made.append('inside')))
            outside = asyncio.ensure_future(sync.durable(intent='outside', write=lambda: made.append('outside')))
            await until(lambda: len(sync.waiters) >= 2)
            assert sorted(entry[0] for entry in sync.waiters) == [decided, decided + 2], sync.waiters
            assert sync.decided_targets == before + 1
            sync._release(decided)  # the round its own commit kicked
            await until(lambda: inside.done())
            assert inside.result() == 'written' and made == ['inside'] and not outside.done()
            sync._release(decided + 2)
            await until(lambda: outside.done())
            assert outside.result() == 'written' and made == ['inside', 'outside']
            gap = (await host.dispatch({'method': 'health'}))['sync']['barrier']['target_gap_commits']
            assert gap['count'] >= 1 and gap['max'] >= 2
            # Clarification 125(a): decided outside a batch, the round it wants is kicked when the step ends, after
            # the step's last commit (a Send's receipt follows its intent), never in between.
            wanted = sync.wanted
            sync.prepare(None, 'a send')
            commit('the receipt after its intent')
            assert sync.wanted == wanted and sync.kick_soon  # nothing asked mid-step
            await asyncio.sleep(0)
            assert sync.wanted == store.commit_seq and not sync.kick_soon
            sync.hold.clear()
    asyncio.run(scenario())


def test_a_write_error_in_the_barrier_release_is_the_writer_s_stdin_uncertain(tmp_path, mode, monkeypatch):
    """Clarification 121: a release whose write failed (the CLI's stdin gone) hands its writer that error, which the
    writer journals as it would its own write's: stdin_uncertain, never a withheld input or a storage failure."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, real = host.syncer, host.syncer.durable

            async def failing(seq=None, session=None, intent=None, write=None):
                if intent is not None:  # an answer's barrier: its release's write fails
                    row = host.store.db.execute('SELECT detail FROM events WHERE seq=?',
                                                (host.store.parse_cursor(intent),)).fetchone()
                    if row and json.loads(row[0]).get('intent_kind') == 'permission':
                        return BrokenPipeError(32, 'Broken pipe')
                return await real(seq, session, intent, write)
            monkeypatch.setattr(sync, 'durable', failing)
            await send(session, 'script 1', done=False)  # a hook request, its answer awaited by the stand-in

            def uncertain():
                return [json.loads(row[0]) for row in host.store.db.execute(
                    "SELECT detail FROM events WHERE sid=? AND kind='stdin_uncertain'", (session.sid,))]
            await until(lambda: any(item.get('intent_kind') == 'permission' for item in uncertain()))
            assert session.infrastructure_error is None and not session.withheld
            assert not answers(session)  # nothing reached the stand-in
    asyncio.run(scenario())


def test_a_writer_waiting_at_its_barrier_stays_withheld_after_a_storage_failure(tmp_path, mode):
    """Audit 3 F3, the auditor's reproduction (WorkOrder [ap:8G00K9] item 3, clarification 141): a Send's line waits
    at its writer's barrier with the Syncer held; a later read fails storage meanwhile (failed_storage); once the
    Syncer runs again the release finds the writer's storage guard set and writes nothing. The line never reaches the
    CLI, the input is withheld as one found before the wait, and the failure's release marks its receipt withheld:
    never written, never replayed."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            mid, held_back = str(uuid.uuid4()), getattr(sync, 'withheld_in_release', 0)
            sending = asyncio.create_task(session.send(mid, 'Audit storage failure', 'Audit storage failure'))
            await until(lambda: any(waiter[4] is not None for waiter in sync.waiters))  # the writer at its barrier
            assert mid not in [frame.get('uuid') for frame in seen(session)]
            session.failed_storage(OSError(errno.EIO, 'A later read failed while the writer waited'))
            sync.hold.clear()
            receipt = await asyncio.wait_for(sending, 10)
            assert receipt['status'] == 'accepted'  # its admission was on disk before the failure, as inline answers
            await until(lambda: mid in session.withheld or mid in [frame.get('uuid') for frame in seen(session)])
            await asyncio.sleep(.3)  # a line the release had written would have reached the stand-in by now
            assert mid not in [frame.get('uuid') for frame in seen(session)], (
                'The barrier release wrote the input after failed_storage had withheld new input.')
            assert mid in session.withheld and sync.withheld_in_release == held_back + 1
            assert session.infrastructure_error == 'OSError' and session.process.paused
            # The failure's release (storage works again) treats it as one found before the wait: withheld.
            session.clear_infrastructure_error('fixture: storage works again')
            stored = host.store.get('receipts', session.sid, mid)
            assert stored['status'] == 'withheld' and stored['withheld'] and not stored['written']
            assert await session.send(mid, 'Audit storage failure', 'Audit storage failure') == stored  # no replay
            await asyncio.sleep(.3)
            assert mid not in [frame.get('uuid') for frame in seen(session)]
            assert not host.store.db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND kind='stdin_written' AND "
                                             "json_extract(detail,'$.message_uuid')=?", (session.sid, mid)).fetchone()[0]
    asyncio.run(scenario())


@pytest.mark.parametrize('way', ['release', 'met_at_call'])
@pytest.mark.parametrize('kind', ['user', 'permission', 'control'])
def test_a_storage_failure_while_an_input_waits_withholds_it_at_its_actual_write(tmp_path, mode, monkeypatch, kind, way):
    """Audit 3 F3, every input kind and both write points: a storage failure while a user line, a callback answer or a
    control waits at its writer's barrier, then the write made by the barrier's release (its commit covered by the
    failure's own inline sync) or by the writer after a met-at-call barrier. The writer's existing guard holds it back
    at that write, with the treatment a failure found before the wait gets: the stand-in never sees it, a user line is
    withheld (its receipt marked so at the release), a callback request stays pending, a control's row stays pending."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, real, armed, caught = host.syncer, host.syncer.durable, [kind], []
            loop = asyncio.get_running_loop()

            def intent_detail(intent):
                row = host.store.db.execute('SELECT detail FROM events WHERE seq=?',
                                            (host.store.parse_cursor(intent),)).fetchone()
                return json.loads(row[0]) if row else {}

            async def failing(seq=None, session=None, intent=None, write=None, reply=None):
                if write is None or not armed or intent_detail(intent).get('intent_kind') != armed[0]:
                    return await real(seq, session, intent, write, reply)
                armed.clear()
                caught.append({**intent_detail(intent), 'intent_cursor': intent})
                error = OSError(errno.EIO, f'a read failed while the {kind} input waited')
                if way == 'met_at_call':
                    session.failed_storage(error)
                    return await real(0, None, None, write)  # met at its call: None, and the writer makes the write
                future = loop.create_future()
                sync.waiters.append((host.store.commit_seq + 1, future, time.monotonic(), (), write))
                session.failed_storage(error)  # its incident's inline sync covers the waiter: the release writes
                return await future
            monkeypatch.setattr(sync, 'durable', failing)
            held_back, met = getattr(sync, 'withheld_in_release', 0), sync.met_at_call
            control = None
            if kind == 'user':
                mid = str(uuid.uuid4())
                receipt = await asyncio.wait_for(session.send(mid, 'hello', 'hello'), 10)
                assert receipt['status'] == 'accepted'
            elif kind == 'permission':
                await send(session, 'script 1', done=False)  # a hook request, its answer awaited by the stand-in
            else:
                from claude_headless.controls import dispatch_control
                control = asyncio.create_task(dispatch_control(session, 'get_settings', {}))
            await until(lambda: caught and session.infrastructure_error and not session.writer_busy)
            await asyncio.sleep(.3)  # bytes the write had made would have reached the stand-in by now
            detail = caught[0]
            if kind == 'user':
                assert detail['message_uuid'] not in [frame.get('uuid') for frame in seen(session)]
                assert detail['message_uuid'] in session.withheld
            elif kind == 'permission':
                assert detail['request_id'] not in answers(session)
                assert detail['request_id'] in (session.record.get('pending_native_requests') or {})
            else:
                assert detail['request_id'] not in [frame.get('request_id') for frame in seen(session)]
                assert host.store.get('controls', session.sid, detail['request_id'])['status'] == 'pending'
                assert detail['request_id'] in session.record.get('pending_control_requests', [])
                assert not control.done()  # its caller waits for a reply, as for a control withheld before the wait
                control.cancel()
                await asyncio.gather(control, return_exceptions=True)
            assert not host.store.db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND kind='stdin_written' AND "
                                             "json_extract(detail,'$.intent_cursor')=?",
                                             (session.sid, detail['intent_cursor'])).fetchone()[0]
            if way == 'release':  # held back at the release's write, or at the writer's own after a met-at-call one
                assert sync.withheld_in_release == held_back + 1
            else:
                assert sync.met_at_call == met + 1 and sync.withheld_in_release == held_back
    asyncio.run(scenario())


# ------------------------------------------------------------- clarifications 141 and 143: the acknowledgement fence

def receipt_packet(session, mid):
    return {'method': 'receipt', 'params': {'execution_id': session.record['execution_id'], 'message_uuid': mid}}


def session_packet(session):
    return {'method': 'session', 'params': {'id': session.record['execution_id'], 'include': ['last_receipt']}}


def foreign_boundary(root, mode, run='another run'):
    """A boundary file as another run's Syncer would have left it (never to be trusted by this run's Reader)."""
    record = syncer._BOUNDARY.pack(syncer.BOUNDARY_MAGIC, syncer.BOUNDARY_VERSION, mode, 0, 0,
                                   syncer._run_digest(run), 1)
    (Path(root) / syncer.BOUNDARY).write_bytes(record + record)


def _wait_fence_covered(reads, fence):
    """Poll ``syncer.fence_covered`` (part 1 R8's non-blocking front check) for in-process ``_Reads`` tests."""
    if fence is None:
        return
    polls = 0
    while True:
        check_run = polls > 0 and polls % syncer.FENCE_RUN_POLLS == 0
        if syncer.fence_covered(reads.store.root, fence, db=reads.db if check_run else None, check_run=check_run):
            return
        if fence[1][0] is None:
            shm = syncer._shm_position(reads.store.root)
            if shm is not None:
                fence = (fence[0], shm)
        time.sleep(syncer.FENCE_POLL_SECONDS)
        polls += 1


def reader_answer(reads, packet, context=None):
    response, fence = reads.answer(packet, context, with_fence=True)
    _wait_fence_covered(reads, fence)
    if fence is not None and response.get('ok'):
        response['result'] = reader.decorate_writer(reads.core_page, packet, response['result'])
    return response


def reader_look(reads, packet, ready, since, context=None):
    result, found, fence = reads.look(packet, ready, since, context, with_fence=True)
    _wait_fence_covered(reads, fence)
    if fence is not None:
        result = reader.decorate_writer(reads.core_page, packet, result)
    return result, found


def test_receipt_reads_do_not_acknowledge_an_unsynced_send(tmp_path, mode):
    """Audit 3 F2, the auditor's reproduction (WorkOrder [ap:8G00K9] item 2; clarifications 141 and 143): a Send
    committed and waiting at its barrier (the Syncer held) is reported accepted by no route. The core's receipt and
    session (last_receipt) and the Reader's actual read-only answers (_Reads.answer, and a held session's look) all
    wait, holding no read transaction. Once the round is released each gives the ordinary exact receipt, the Send
    answers, and its line is written once."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, loop = host.syncer, asyncio.get_running_loop()
            await until(lambda: getattr(host, 'catalog', None) is not None and host.catalog.serving())
            readers = [reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope}) for _ in range(3)]
            try:
                with sync.lock:
                    sync.hold.set()
                await until(lambda: not sync.in_cycle)
                mid, published = str(uuid.uuid4()), getattr(sync, 'boundary_seq', 0)
                sending = asyncio.create_task(session.send(mid, 'Audit early receipt', 'Audit early receipt'))
                await until(lambda: any(waiter[0] > sync.durable_seq for waiter in sync.waiters))
                assert host.store.get('receipts', session.sid, mid)['durable']  # committed and visible, not synced
                context = host.catalog.context()
                routes = {
                    'core receipt': asyncio.ensure_future(host.dispatch(receipt_packet(session, mid))),
                    'core session': asyncio.ensure_future(host.dispatch(session_packet(session))),
                    'reader receipt': loop.run_in_executor(None, reader_answer, readers[0], receipt_packet(session, mid)),
                    'reader session': loop.run_in_executor(None, reader_answer, readers[1], session_packet(session), context),
                    'reader look': loop.run_in_executor(None, reader_look, readers[2], session_packet(session),
                                                        lambda *args, **kwargs: True, 0, context)}
                await asyncio.sleep(.5)
                early = sorted(name for name, future in routes.items() if future.done())
                assert not early, f'reported accepted before the covering sync: {early}'
                assert not sending.done() and mid not in [frame.get('uuid') for frame in seen(session)]
                assert not any(reads.db.in_transaction for reads in readers)  # no snapshot held across the wait
                sync.hold.clear()
                got = {name: await asyncio.wait_for(future, 10) for name, future in routes.items()}
                receipt = await asyncio.wait_for(sending, 10)
                assert receipt['status'] == 'accepted' and receipt['durable']
                found = {'core receipt': got['core receipt'], 'core session': got['core session']['last_receipt'],
                         'reader receipt': got['reader receipt']['result'],
                         'reader session': got['reader session']['result']['last_receipt'],
                         'reader look': got['reader look'][0]['last_receipt']}
                for name, value in found.items():
                    assert value['message_uuid'] == mid and value['status'] == 'accepted' and value['durable'], name
                    assert value['original'] == value['submitted'] == 'Audit early receipt', name
                assert sync.boundary_seq > published
                await until(lambda: mid in [frame.get('uuid') for frame in seen(session)])
                await until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
                assert [frame.get('uuid') for frame in seen(session)].count(mid) == 1
            finally:
                sync.hold.clear()
                for reads in readers:
                    reads.db.close()
    asyncio.run(scenario())


def test_permission_and_control_receipts_wait_for_their_sync_on_every_route(tmp_path, mode):
    """Clarification 143: a callback's stored decision (permission_receipt, the core and the Reader) and a pending
    control's row (control_receipt, a core verb), committed but not yet synced, are answered only once the round
    covering them is done; the same rule (syncer.unsynced_acceptance) in the same functions."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, loop = host.syncer, asyncio.get_running_loop()
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            try:
                with sync.lock:
                    sync.hold.set()
                await until(lambda: not sync.in_cycle)
                rid, cid, eid = str(uuid.uuid4()), str(uuid.uuid4()), session.record['execution_id']
                with host.store.deferred():  # as a read's batch commits them: on disk only with the next round
                    host.store.permission(session.sid, session.generation, rid, {'request_id': rid, 'behavior': 'allow'})
                    host.store.put('controls', session.sid, {'request_id': cid, 'subtype': 'get_settings',
                                                             'generation': session.generation, 'status': 'pending'}, cid)
                assert host.store.commit_seq > sync.durable_seq
                permission = {'method': 'permission_receipt',
                              'params': {'execution_id': eid, 'generation': session.generation, 'request_id': rid}}
                control = {'method': 'control_receipt', 'params': {'execution_id': eid, 'request_id': cid}}
                routes = {'core permission': asyncio.ensure_future(host.dispatch(json.loads(json.dumps(permission)))),
                          'reader permission': loop.run_in_executor(None, reader_answer, reads, permission),
                          'core control': asyncio.ensure_future(host.dispatch(control))}
                await asyncio.sleep(.5)
                early = sorted(name for name, future in routes.items() if future.done())
                assert not early, f'answered before the covering sync: {early}'
                sync.hold.clear()
                got = {name: await asyncio.wait_for(future, 10) for name, future in routes.items()}
                assert got['core permission']['request_id'] == got['reader permission']['result']['request_id'] == rid
                assert got['core control']['request_id'] == cid and got['core control']['status'] == 'pending'
            finally:
                sync.hold.clear()
                reads.db.close()
    asyncio.run(scenario())


def test_a_boundary_file_of_another_run_is_never_trusted(tmp_path, mode):
    """Clarification 143: a boundary file another run left never lets this run's Reader answer early (marked inline,
    it is ignored and the answer waits for this run's own boundary) nor makes it wait (an inline run, no sync_run,
    answers at once whatever the file says)."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, loop = host.syncer, asyncio.get_running_loop()
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            try:
                with sync.lock:
                    sync.hold.set()
                await until(lambda: not sync.in_cycle)
                mid = str(uuid.uuid4())
                sending = asyncio.create_task(session.send(mid, 'stale boundary', 'stale boundary'))
                await until(lambda: any(waiter[0] > sync.durable_seq for waiter in sync.waiters))
                foreign_boundary(host.store.root, syncer.BOUNDARY_INLINE)  # "everything synced", by another run
                waiting = loop.run_in_executor(None, reader_answer, reads, receipt_packet(session, mid))
                await asyncio.sleep(.4)
                assert not waiting.done(), 'a boundary of another run let the Reader answer early'
                sync.hold.clear()  # this run's next round publishes its own record over it
                answer = await asyncio.wait_for(waiting, 10)
                assert answer['ok'] and answer['result']['message_uuid'] == mid
                await asyncio.wait_for(sending, 10)
            finally:
                sync.hold.clear()
                reads.db.close()
    asyncio.run(scenario())


def test_an_inline_start_removes_a_left_boundary_and_its_reader_answers_at_once(tmp_path, mode):
    """Clarification 143, inline byte-identical: an inline start removes a boundary file a group run left; with no
    sync_run its Reader answers at once whatever a file says (one of another run that would never cover anything), the
    same answer as the core's, which waits for nothing."""
    mode('inline')
    root = tmp_path / 'state'
    root.mkdir(mode=0o700)
    foreign_boundary(root, syncer.BOUNDARY_GROUP)

    async def scenario():
        async with hosted(tmp_path) as host:
            assert host.syncer is None and not (host.store.root / syncer.BOUNDARY).exists()
            session = await launch(host, tmp_path)
            mid = str(uuid.uuid4())
            host.store.put('receipts', session.sid, {'execution_id': session.record['execution_id'], 'message_uuid': mid,
                           'status': 'accepted', 'durable': True, 'written': False}, mid)  # an input not yet written
            foreign_boundary(host.store.root, syncer.BOUNDARY_GROUP)
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            try:
                began = time.monotonic()
                remote = reader_answer(reads, receipt_packet(session, mid))
                assert time.monotonic() - began < .5  # no wait: nothing to fence inline
                assert remote == {'ok': True, 'result': await host.dispatch(receipt_packet(session, mid))}
            finally:
                reads.db.close()
    asyncio.run(scenario())


def test_a_fall_back_while_a_reader_waits_ends_its_wait(tmp_path, mode):
    """Clarification 143: a Reader waiting on an unsynced receipt is answered once a fall back's own thread has synced
    what was left and the log and marked the boundary inline; the waiting Send answers an error (R2.8), its input
    withheld, as before."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync, loop = host.syncer, asyncio.get_running_loop()
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            try:
                with sync.lock:
                    sync.hold.set()
                await until(lambda: not sync.in_cycle)
                mid = str(uuid.uuid4())
                sending = asyncio.create_task(session.send(mid, 'fall back', 'fall back'))
                await until(lambda: any(waiter[0] > sync.durable_seq for waiter in sync.waiters))
                waiting = loop.run_in_executor(None, reader_answer, reads, receipt_packet(session, mid))
                await asyncio.sleep(.3)
                assert not waiting.done()
                sync._fall_back('fixture: a fall back while a Reader waits')
                with pytest.raises(OSError):
                    await asyncio.wait_for(sending, 10)
                answer = await asyncio.wait_for(waiting, 10)
                assert answer['ok'] and answer['result']['message_uuid'] == mid
                health = (await host.dispatch({'method': 'health'}))['sync']
                assert health['state'] == 'fallen_back' and health['boundary']['mode'] == 'inline'
                assert mid not in [frame.get('uuid') for frame in seen(session)]
            finally:
                reads.db.close()
    asyncio.run(scenario())


def test_a_request_read_past_what_is_durable_is_answered_only_after_its_bytes_are_synced(tmp_path, mode, monkeypatch):
    """Clarification 105: while channel syncs are withheld the tail keeps reading, so requests are read and decided
    past what is known durable, and none is answered until a barrier's round has synced their bytes."""
    mode('group')
    gate, real, real_channel = threading.Event(), syncer.Syncer._sync_paths, syncer._fsync_channel
    gate.set()

    def gated(self, paths):
        return real(self, paths) if gate.is_set() else 0  # withheld: nothing more is known durable

    def gated_channel(path):  # a log round's wave (clarification 123(1)): withheld, its length stays as it was
        return real_channel(path) if gate.is_set() else (0.0, 0, None)
    monkeypatch.setattr(syncer.Syncer, '_sync_paths', gated)
    monkeypatch.setattr(syncer, '_fsync_channel', gated_channel)

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            key = str((Path(session.record['run_dir']) / 'stdout.bin').relative_to(host.store.root))
            mid, _ = await send(session, 'stream 400 120', done=False)
            await until(lambda: len(answers(session)) >= 2)
            gate.clear()
            await asyncio.sleep(.3)  # answers whose bytes were synced before land now
            before, asked_before = dict(answers(session)), len(asked(session))
            await asyncio.sleep(1.5)
            newest = host.store.db.execute(
                "SELECT MAX(offset+length) FROM events WHERE sid=? AND kind='native_frame' AND stream='stdout' "
                "AND detail LIKE '%control_request%'", (session.sid,)).fetchone()[0]
            assert len(asked(session)) > asked_before and answers(session) == before  # read and decided, none answered
            assert host.syncer.durable_files.get(key, 0) < newest
            assert (await host.dispatch({'method': 'health'}))['sync']['state'] == 'running'
            gate.set()
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            assert host.syncer.durable_files[key] >= newest
    asyncio.run(scenario())


def test_a_launch_spawns_only_after_its_journal_is_synced(tmp_path, mode, monkeypatch):
    mode('group')
    spawned, real = [], channels.spawn

    async def scenario():
        async with hosted(tmp_path) as host:
            def spawn(*args, **kwargs):
                store = host.store
                intent = store.db.execute("SELECT COUNT(*) FROM events WHERE kind='launch_intent'").fetchone()[0]
                spawned.append((host.syncer.durable_seq, store.commit_seq, intent))
                return real(*args, **kwargs)
            monkeypatch.setattr(channels, 'spawn', spawn)
            first = await launch(host, tmp_path)
            assert len(spawned) == 1 and spawned[0][0] >= spawned[0][1] and spawned[0][2] == 1
            host.syncer.hold.set()
            await until(lambda: not host.syncer.in_cycle)
            task = asyncio.create_task(launch(host, tmp_path))
            await asyncio.sleep(.8)
            assert len(spawned) == 1 and not task.done()  # its journal is committed, not yet synced: no process
            host.syncer.hold.clear()
            second = await task
            assert len(spawned) == 2 and spawned[1][0] >= spawned[1][1] and spawned[1][2] == 2
            await send(first, 'hello')
            await send(second, 'hello')
    asyncio.run(scenario())


def test_a_launch_s_files_are_synced_by_its_pre_spawn_round_and_never_on_the_core_s_thread(tmp_path, mode, monkeypatch):
    """Clarification 134(2)(ii), [ap:BQKQDF] 139: under group sync a launch's new directories and files (its own and the
    builder's) are made with no sync on the core's thread and handed to the round its barrier before the spawn waits
    for; with that round withheld nothing is spawned and they wait; at the spawn none of them is still waiting.
    134(2)(iii): the launch's parts are timed, in health."""
    mode('group')
    tracer, spawned, real = Tracer(monkeypatch), [], channels.spawn

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer

            def spawn(*args, **kwargs):
                run = Path(kwargs['run_dir'])
                mine = {str(run / name) for name in ('prompt.md', 'settings.json', 'mcp.json', 'launch.json')}
                with sync.lock:
                    spawned.append((mine & sync.created, sync.created_syncs))
                return real(*args, **kwargs)
            monkeypatch.setattr(channels, 'spawn', spawn)
            tracer.calls, tracer.on = [], True
            try:
                first = await launch(host, tmp_path)
            finally:
                tracer.on = False
            assert [where for _, where in tracer.calls if 'private' in where or 'builder' in where] == []
            assert spawned[0][0] == set() and spawned[0][1] >= 7  # the 4 files, the generation, session and root dirs
            launch_health = (await host.dispatch({'method': 'health'}))['sync']['launch']
            assert launch_health['created']['synced'] >= 7 and launch_health['created']['waiting'] == 0
            parts = {'pre_builder', 'builder', 'post_builder', 'setup', 'sync_dir', 'readers', 'popen', 'witness',
                     'spawn', 'post_spawn'}
            assert parts <= set(launch_health['parts_ms'])
            assert all(launch_health['parts_ms'][part]['count'] == 1 for part in parts)
            sync.hold.set()  # the covering round withheld: no spawn, the files wait for it
            await until(lambda: not sync.in_cycle)
            task = asyncio.create_task(launch(host, tmp_path))
            await asyncio.sleep(.8)
            assert len(spawned) == 1 and not task.done()
            with sync.lock:
                waiting = set(sync.created)
            assert {Path(path).name for path in waiting} >= {'prompt.md', 'settings.json', 'mcp.json', 'launch.json'}
            sync.hold.clear()
            second = await task
            assert len(spawned) == 2 and spawned[1][0] == set()
            await send(first, 'hello')
            await send(second, 'hello')
    asyncio.run(scenario())


def test_a_control_s_commits_are_deferred_and_its_caller_is_answered_only_once_they_are_on_disk(
        tmp_path, mode, monkeypatch):
    """Clarification 134(2)(i), [ap:BQKQDF] 139: under group sync a control's issue and its reply's commits make no
    inline sync on the core's thread, and a caller is answered only once they are on disk: dispatch_control after its
    barrier (the covering round withheld, no answer), begin_control's pending row after its own."""
    mode('group')
    from claude_headless import controls
    inner, done, armed = controls._dispatch, [], []

    async def dispatching(session, method, params):
        answer = await inner(session, method, params)
        if not armed or session.sid != armed[0]:
            return answer  # every other control (a launch's own readback) as it is
        armed.clear()
        sync = session.host.syncer
        sync.hold.set()  # every commit of the control made; from here no round runs
        await until(lambda: not sync.in_cycle)
        with session.store.deferred():
            session.event('fixture_after_hold', {})  # one commit no round can cover while held
        done.append(session.store.commit_seq)
        return answer
    monkeypatch.setattr(controls, '_dispatch', dispatching)

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            ids = {'execution_id': session.record['execution_id'], 'generation': session.generation}
            armed.append(session.sid)
            task = asyncio.create_task(host.dispatch({'method': 'get_settings', 'params': dict(ids)}))
            await until(lambda: done)
            await asyncio.sleep(.5)
            assert not task.done()  # its commits not yet on disk: no answer
            sync.hold.clear()
            answer = await task
            assert answer['state'] == 'applied' and sync.durable_seq >= done[0]
            sites = (await host.dispatch({'method': 'health'}))['sync']['inline_syncs']['by_site']
            assert not [site for site in sites if 'controls.' in site], sites  # the launch's readback included
            row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model='haiku', effort='low',
                                    system_prompt='fixture', role='Manager')
            manager = host.sessions[row['native_uuid']]
            await until(lambda: row.get('state') == 'ready' and not row.get('setting_control_pending'))
            sync.hold.set()
            await until(lambda: not sync.in_cycle)
            pending = asyncio.create_task(host.begin_control(
                execution_id=row['execution_id'], generation=manager.generation, request_id=str(uuid.uuid4()),
                operation='interrupt', authority='fixture: the pane'))
            await asyncio.sleep(.5)
            assert not pending.done()  # its row is written, not on disk: no answer
            seq = host.store.commit_seq
            sync.hold.clear()
            assert (await pending)['state'] == 'pending' and sync.durable_seq >= seq
    asyncio.run(scenario())


def test_a_held_record_write_still_brings_the_card_s_live_fields_in_its_step(tmp_path, mode):
    """Clarification 137(5): under group sync a record write that changes only volatile keys is held, yet a moved
    settled clock or collection check reaches the card's live fields by the end of that step (the Catalog's touch,
    inside the batch): a reader's session answer shows them while the record's other bytes still wait."""
    mode('group')
    from claude_headless import catalog

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            store, records, sid = host.store, host.store.record_filter, session.sid
            await until(lambda: sid in store.session_cache and sid not in records.held)
            for change in ('settled', 'collecting', 'collected'):  # each in one step: no await from here to the checks
                stored = store.get('sessions', sid)
                if change == 'settled':
                    session.settled_since = host.monotonic() - 30
                else:
                    session.collection_in_progress = change == 'collecting'
                session.record['last_activity_at'] = time.time() + 1  # a volatile key alone: the write is held
                touched = records.live_touched
                with store.batch(defer_sync=True):
                    store.put('sessions', sid, session.record)
                assert sid in records.held and records.live_touched == touched + 1
                assert store.get('sessions', sid) == stored  # the record still waits
                seen = catalog.session(store.db, id='cc-' + sid, fields='record')['row']
                assert seen['collection_check_in_progress'] is session.collection_in_progress
                assert abs(seen['settled_age_seconds'] - 30) < 2
                assert seen['last_activity_at'] == stored['last_activity_at']  # the held bytes are not the card's
    asyncio.run(scenario())


# ----------------------------------------------------------------------------------------------- R2.10 item 7

def test_a_sync_error_falls_back_to_inline_and_keeps_the_session(tmp_path, mode, monkeypatch):
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'hello')
            run = syncer.Syncer._sync_fds

            def failing(self, fds):
                monkeypatch.setattr(syncer.Syncer, '_sync_fds', run)
                return [OSError(errno.EIO, 'fixture: planted sync error')]
            host.syncer.hold.set()
            await until(lambda: not host.syncer.in_cycle)
            monkeypatch.setattr(syncer.Syncer, '_sync_fds', failing)
            mid = str(uuid.uuid4())
            task = asyncio.create_task(session.send(mid, 'never written', 'never written'))
            await asyncio.sleep(.2)
            host.syncer.hold.clear()
            with pytest.raises(OSError):
                await task  # the waiting Send answers an error
            sync = host.syncer
            await until(lambda: sync.state == 'fallen_back' and session.infrastructure_error)
            assert sync.mode == 'inline' and 'planted sync error' in sync.reason
            assert [host.store.db.execute(f'PRAGMA {name}').fetchone()[0]
                    for name in ('synchronous', 'wal_autocheckpoint')] == [2, sync.autocheckpoint]
            assert host.channel_tail_task is not None and not host.channel_tail_task.done()
            assert session.process.stdout.at_end is None and host.store.raw_hook is None
            assert host.store.db.execute("SELECT COUNT(*) FROM incidents WHERE body LIKE '%group_sync_fell_back%'"
                                         ).fetchone()[0] == 1
            assert mid not in [frame.get('uuid') for frame in seen(session)]
            session.clear_infrastructure_error('fixture release')
            assert session.store.get('receipts', session.sid, mid)['status'] == 'withheld'
            # Inline now, and no session lost: the withheld input stays pending until released (today's rule), so
            # the next input is a steer.
            await send(session, 'stream 20 400', steer=True)
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            assert (await host.dispatch({'method': 'health'}))['sync']['mode'] == 'inline'
    asyncio.run(scenario())


def test_a_stalled_syncer_falls_back_after_its_limit(tmp_path, mode, monkeypatch):
    mode('group')
    monkeypatch.setattr(syncer, 'STALL_SECONDS', 1.0)

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            host.syncer.hold.set()
            await until(lambda: not host.syncer.in_cycle)
            with pytest.raises(OSError):
                await session.send(str(uuid.uuid4()), 'stalled', 'stalled')
            assert host.syncer.state == 'fallen_back' and 'no completed cycle' in host.syncer.reason
            await until(lambda: session.infrastructure_error)
            session.clear_infrastructure_error('fixture release')
            await send(session, 'hello', steer=True)
    asyncio.run(scenario())


# ------------------------------------------------------------------------------- item 94(a): the log restarts

STREAM_ROUNDS = 20  # R2 leg 12: stream_until's hang guard (the fixture's), never the window a property is counted in


async def stream_until(host, sessions, reached):
    """R2 leg 12: the two tail tests below count events, never inside one stream's time. A round is the same
    continuous write (three sessions each streaming 600 frames with their callbacks, every answer written once); the
    rounds go on until ``reached(health)`` holds. Both tests make the core's checkpoint tail due at every commit past
    RESTART_FRAMES (TAIL_FRAMES above any gap: whatever the checkpoint thread has left), so whether it runs is
    decided by its holds alone (clarification 110(3)), never by the checkpoint thread's pace against this fixture's
    write rate; a log round in flight at a commit is the Syncer thread's pace, so it decides how many rounds the events
    take, never the verdict. Answers the ``sync`` health and the rounds taken (None: not reached in STREAM_ROUNDS, and
    the caller's assertions fail on the health it saw)."""
    for taken in range(1, STREAM_ROUNDS + 1):
        await asyncio.gather(*(send(session, 'stream 600 300') for session in sessions))
        for session in sessions:
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
        health = (await host.dispatch({'method': 'health'}))['sync']
        if reached(health):
            return health, taken
    return health, None


def test_the_log_restarts_under_continuous_writes_and_stays_bounded(tmp_path, mode, monkeypatch):
    """Item 94(a): under continuous writes the core's checkpoint tail copies what the checkpoint thread left, right
    after a commit, so the log restarts again and again and stays bounded. On a device that keeps up: no sync counts
    slow whatever this machine's load (the stalling device is the next test's), so only a log round in flight holds
    the tail; the writes go on until it has run three times and the log restarted three times (stream_until)."""
    mode('group')
    monkeypatch.setattr(syncer, 'RESTART_FRAMES', 64)             # the fixture's scale; the host's own is 4096
    monkeypatch.setattr(syncer, 'TAIL_FRAMES', float('inf'))      # due at every commit past it (stream_until)
    monkeypatch.setattr(syncer, 'BULK_FRAMES', 16)
    monkeypatch.setattr(syncer, 'TAIL_SLOW_MS', float('inf'))     # no wall-time verdict: the device keeps up

    async def scenario():
        async with hosted(tmp_path) as host:
            sessions = [await launch(host, tmp_path) for _ in range(3)]
            health, rounds = await stream_until(host, sessions, lambda health: (
                health['log_bytes']['restarts'] >= 3 and health['checkpoints']['tail']['count'] >= 3))
            sites, tail = health['core_syncs']['by_site'], health['checkpoints']['tail']
            assert health['log_bytes']['restarts'] >= 3 and tail['count'] >= 3, (rounds, tail, health['log_bytes'])
            assert tail['slow'] == 0 and 'recently_slow' not in tail['skipped_by'], tail  # the premise held
            assert any(site.startswith('checkpoint tail') for site in sites)
            assert any(site.startswith('log header (restart)') for site in sites)
            assert tail['ms']['max'] < 250, tail  # two syncs: a short step (B6 itself is the rig's, on a quiet disk)
            page = host.store.db.execute('PRAGMA page_size').fetchone()[0]
            largest = (health['log_bytes']['largest'] - 32) / (page + 24)  # frames at the file's high-water mark
            written = health['log_bytes']['frames_written']
            # Bounded: it restarted (above), so the log is reused, never one log of the whole run. How large it grows
            # between restarts is how long rounds in flight hold the tail, the Syncer thread's pace on this machine,
            # so no ratio is asserted, as on the slow-device test below.
            assert largest < written, (largest, health['log_bytes'])
    asyncio.run(scenario())


def test_the_core_tail_waits_while_a_log_round_syncs_or_after_a_slow_sync():
    """Clarification 110(3): the core's checkpoint tail waits while a log round's syncs are in flight on the Syncer's
    thread, and until TAIL_QUIET_SECONDS after a slow tail or log round; past LOG_BOUND_FRAMES only a sync in flight
    holds it, so the log stays bounded."""
    sync = syncer.Syncer.__new__(syncer.Syncer)
    sync.log_syncing, sync.tail_quiet_until, sync.tail_skipped, sync.tail_skips = False, 0.0, 0, {}
    frames, bound = syncer.RESTART_FRAMES, syncer.LOG_BOUND_FRAMES
    assert sync._tail_wait(frames) is None
    sync.log_syncing = True
    assert sync._tail_wait(frames) == sync._tail_wait(bound) == 'log_sync_in_flight'  # even past the bound
    sync.log_syncing, sync.tail_quiet_until = False, time.monotonic() + 60
    assert sync._tail_wait(frames) == 'recently_slow'
    assert sync._tail_wait(bound) is None                                     # the log's bound
    sync.tail_quiet_until = time.monotonic() - .001
    assert sync._tail_wait(frames) is None
    sync._tail_skip('recently_slow')
    sync._tail_skip('recently_slow')
    assert (sync.tail_skipped, sync.tail_skips) == (2, {'recently_slow': 2})


def test_a_slow_device_holds_the_core_tail_and_the_log_still_restarts_within_its_bound(tmp_path, mode, monkeypatch):
    """Clarification 110(3) on a live host: with every sync counted slow the core's tail stays held, so no tail runs
    below the log's bound; the log still restarts once it passes the bound, and is reused (bounded). The tail is due at
    every commit past RESTART_FRAMES (stream_until), so every one below the bound is held there: by the slowness, or
    by a log round in flight (that reason is checked first); the writes go on until the slowness has held one, a tail
    has run past the bound and the log has restarted twice."""
    mode('group')
    monkeypatch.setattr(syncer, 'RESTART_FRAMES', 64)          # the fixture's scale; the host's own is 4096
    monkeypatch.setattr(syncer, 'TAIL_FRAMES', float('inf'))   # due at every commit past it (stream_until)
    monkeypatch.setattr(syncer, 'BULK_FRAMES', 16)
    monkeypatch.setattr(syncer, 'TAIL_SLOW_MS', 0.0)           # every tail and log round counts as slow ...
    monkeypatch.setattr(syncer, 'TAIL_QUIET_SECONDS', 3600.0)  # ... so the tail stays held all run ...
    monkeypatch.setattr(syncer, 'LOG_BOUND_FRAMES', 512)       # ... except past the log's bound

    async def scenario():
        async with hosted(tmp_path) as host:
            sessions = [await launch(host, tmp_path) for _ in range(3)]
            page = host.store.db.execute('PRAGMA page_size').fetchone()[0]

            def high_water(log):  # frames at the file's high-water mark
                return (log['largest'] - 32) / (page + 24)
            health, rounds = await stream_until(host, sessions, lambda health: (
                health['checkpoints']['tail']['skipped_by'].get('recently_slow', 0) > 0
                and health['checkpoints']['tail']['bound_runs'] >= 1 and health['log_bytes']['restarts'] >= 2
                and high_water(health['log_bytes']) >= 512))
            tail, log = health['checkpoints']['tail'], health['log_bytes']
            assert tail['skipped_by'].get('recently_slow', 0) > 0 and tail['bound_runs'] >= 1, (rounds, tail)
            assert tail['slow'] >= tail['count'] >= 1 and health['log_round_ms']['count'] > 0, tail
            assert log['restarts'] >= 2, log
            largest = high_water(log)
            assert largest >= 512, (largest, log)  # held until it passed its bound
            # Bounded: the log restarted, so it is reused, never one log of the whole run (how far past its bound a
            # log grows before a tail finds a commit with no log round in flight is the Syncer thread's pace, so no
            # ratio is asserted).
            assert largest < log['frames_written'], (largest, log)
    asyncio.run(scenario())


# ----------------------------------------- clarification 105: no sync on the read path; the barrier syncs what it needs

def test_reads_make_no_sync_and_a_barrier_syncs_what_its_session_read(tmp_path, mode, monkeypatch):
    """A channel file is read past what is known durable with no sync on the read path; a barrier acting for a session
    returns only once that session's channel files are synced through the bytes its input was decided from: what its
    readers had read when the input was decided (clarification 121), or at the call for a barrier with no input."""
    mode('group')
    checks, real = [], syncer.Syncer.durable

    async def checked(self, seq=None, session=None, intent=None, write=None):
        reader = getattr(getattr(session, 'process', None), 'stdout', None)
        entry = self.entries.get(id(reader)) if reader is not None else None
        kept = self.intents.get(intent) if intent is not None else None  # decision time (prepare, at enqueue)
        read = (None if entry is None else reader.offset if kept is None else  # kept: (needs, its log target)
                max((offset for key, _, offset in kept[0] if key == entry.key), default=0))
        outcome = await real(self, seq, session, intent, write)
        if entry is not None:
            checks.append(self.durable_files.get(entry.key, 0) >= read)
        return outcome  # 'written' (the release wrote) or None (the caller writes)
    monkeypatch.setattr(syncer.Syncer, 'durable', checked)

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            key = str((Path(session.record['run_dir']) / 'stdout.bin').relative_to(host.store.root))
            await send(session, 'hello')
            mid, _ = await send(session, 'deltas 300 400', done=False)  # no control request in it: no barrier
            before = sync.raw_syncs
            await until(lambda: indexed(host.store, session.sid) > 200)
            assert sync.raw_syncs == before  # hundreds of frames read and committed, no channel sync
            assert sync.durable_files.get(key, 0) < session.process.stdout.offset  # read past what is durable
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            checks.clear()
            await send(session, 'stream 60 300')  # a Send and callbacks: barriers acting for the session
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            assert checks and all(checks) and sync.raw_syncs > before
            await until(lambda: indexed(host.store, session.sid) == written(session))
            channels_health = sync.health()['channels']
            assert channels_health['synced_for_barriers'] > 0
            assert channels_health['wakes']['by_watch'] + channels_health['wakes']['by_sweep'] > 0  # the tail
    asyncio.run(scenario())


# ------------------------------------- clarification 110(5): the read-coalescing window that a control frame skips

def test_reads_coalesce_in_a_window_and_a_control_frame_is_never_held_behind_it(tmp_path, mode, monkeypatch):
    """Clarification 110(5): a waiting reader whose file grew with no control frame or result in the new bytes is woken when its
    read-coalescing window ends, so one read (and its fixed cost) takes the window's frames; new bytes that hold a
    control frame wake it at once, so a callback is never held behind the window."""
    mode('group')
    monkeypatch.setattr(syncer, 'COALESCE_SECONDS', .5)  # the fixture's: long enough to tell held from not held
    reads, real = {}, channels.Reader.read

    async def counted(self, n):
        data = await real(self, n)
        if data:
            reads[id(self)] = reads.get(id(self), 0) + 1
        return data
    monkeypatch.setattr(channels.Reader, 'read', counted)

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            assert sync.coalesce == .5
            session = await launch(host, tmp_path)
            await send(session, 'hello')
            reader = session.process.stdout
            before, indexed_before = reads.get(id(reader), 0), indexed(host.store, session.sid)
            await send(session, 'deltas 120 200')  # 0.6 s of frames, no control frame among them
            frames, count = indexed(host.store, session.sid) - indexed_before, reads.get(id(reader), 0) - before
            assert frames >= 120 and frames >= 8 * count, (frames, count)  # a window's frames a read, never one
            coalescing = sync.health()['channels']['coalescing']
            assert coalescing['windows'] > 0 and coalescing['woken_by_window'] > 0, coalescing
            by_control = coalescing['woken_by_control']
            started = time.monotonic()
            await send(session, 'script 1')  # a hook and a permission request, each awaited before the turn goes on
            elapsed = time.monotonic() - started
            assert all(answers(session).get(f['request_id']) == 1 for f in asked(session))
            # Held behind windows, the two requests and the turn's end would take three windows (1.5 s); the requests
            # (control frames) and the turn's result (it settles the pending input a next Send waits on) wake at once.
            assert elapsed < .5, elapsed
            assert sync.health()['channels']['coalescing']['woken_by_control'] >= by_control + 3
    asyncio.run(scenario())


def test_group_sync_shortens_the_interpreter_switch_interval_while_it_runs(tmp_path, mode, monkeypatch):
    """With SWITCH_SECONDS set (off by default; a scratch host's knob sets it), the interpreter's switch interval is
    that while group sync runs; a clean stop restores it, and inline never touches it."""
    monkeypatch.setattr(syncer, 'SWITCH_SECONDS', .001)
    before = sys.getswitchinterval()
    assert syncer.SWITCH_SECONDS < before

    async def scenario(which):
        mode(which)
        async with hosted(tmp_path / which) as host:
            if which == 'inline':
                assert host.syncer is None and sys.getswitchinterval() == before
                return
            assert sys.getswitchinterval() == syncer.SWITCH_SECONDS
            assert host.syncer.health()['switch_interval_s'] == syncer.SWITCH_SECONDS
            session = await launch(host, tmp_path)
            await send(session, 'hello')
    for which in ('inline', 'group'):
        (tmp_path / which).mkdir()
        asyncio.run(scenario(which))
        assert sys.getswitchinterval() == before  # restored at the clean stop


# --------------------------------------------------------------- item 94(c): the collector's commits are deferred

def test_the_collectors_commits_are_deferred(tmp_path, mode, monkeypatch):
    mode('group')
    from claude_headless import collection

    async def late(host, session, probe, **kwargs):
        return 'late', 'fixture: no snapshot followed'
    monkeypatch.setattr(collection, 'observe_readback', late)
    monkeypatch.setattr(collection, 'collection_refusal', lambda session: 'fixture: refused')
    monkeypatch.setattr(collection, 'settlement_blockers', lambda record, **kw: ['native background task level is unknown'])

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            await send(session, 'hello')
            await until(lambda: not session.writer_busy)
            inline, seq = sync.inline_count, host.store.commit_seq
            assert await collection.collect_session(host, session) is False  # refused: logged, deferred
            monkeypatch.setattr(collection, 'collection_refusal', lambda session: None)
            assert await collection.collect_session(host, session) is False  # the seed readback, then late
            assert host.store.commit_seq > seq + 4 and sync.inline_count == inline  # none synced on the core's thread
            await sync.durable()
            kinds = [row[0] for row in host.store.db.execute(
                "SELECT kind FROM events WHERE sid=? AND kind IN ('collection_refused','collection_readback_requested',"
                "'collection_skipped') ORDER BY seq", (session.sid,))]
            assert kinds == ['collection_refused', 'collection_readback_requested', 'collection_skipped']
            assert session.record['collection_refusal'] is None
            readbacks = [row[0] for row in host.store.db.execute(
                "SELECT rid FROM controls WHERE sid=? AND body LIKE '%settlement_readback%'", (session.sid,))]
            assert len(readbacks) == 1
            await until(lambda: [frame.get('request_id') for frame in seen(session)  # written once, after its sync
                                 if frame.get('type') == 'control_request'].count(readbacks[0]) == 1)
    asyncio.run(scenario())


# ------------------------------------------------------------------- R2.13: the record is written when it changes

def test_the_subagent_cursor_from_none_writes_at_once_and_between_cursors_is_held():
    class Store:
        session_cache, depth = {}, 0
    store = Store()
    records = syncer._Records(store)
    base = {'native_uuid': 's', 'state': 'running', 'last_native_cursor': 'i:1', 'last_activity_at': 1.0,
            'settled_since': None, 'last_subagent_cursor': None, 'tasks': {'a': [1, 2]}}

    def stored(record):
        store.session_cache = {'s': (json.loads(json.dumps(record)), json.dumps(record))}
    stored(base)
    assert records('s', {**base, 'last_native_cursor': 'i:2', 'last_activity_at': 2.0}) is False
    assert 's' in records.held                                          # volatile keys only: held
    assert records('s', {**base, 'settled_since': 123.0}) is True       # settled_since is not volatile: written at once
    assert 's' not in records.held
    assert records('s', {**base, 'last_subagent_cursor': 'i:3'}) is True  # None to a cursor: written at once
    assert 's' not in records.held
    stored({**base, 'last_subagent_cursor': 'i:3'})
    assert records('s', {**base, 'last_subagent_cursor': 'i:4', 'last_native_cursor': 'i:4'}) is False  # held
    assert records('s', {**base, 'last_subagent_cursor': None}) is True   # back to None: written
    assert records('s', {**base, 'last_subagent_cursor': 'i:3', 'tasks': {'a': [1, 3]}}) is True  # any other key
    assert records('s', {key: value for key, value in base.items() if key != 'state'} | {
        'last_subagent_cursor': 'i:3'}) is True                          # a key removed
    assert records('s', {**base, 'last_subagent_cursor': 'i:3', 'new_key': None}) is True  # a key added
    store.session_cache = None
    assert records('s', {**base, 'last_subagent_cursor': 'i:3'}) is True  # nothing to compare against: written


def test_a_record_flush_step_writes_about_its_time_budget_and_the_overdue_first():
    """Clarification 110(2) (B6): one flush step writes as many due records as about FLUSH_BUDGET_MS of writing allows
    (the budget over the measured cost of one record write, at least one), overdue ones first and the oldest first,
    whatever order they were held in; a step that stops there leaves due_left, so the next comes at once; a record
    not yet due waits; a clean stop writes all; the cost of a write follows what the steps measure."""
    batches, cost = [], [0.0]

    class Store:
        session_cache, depth = {}, 0

        @contextmanager
        def batch(self, defer_sync=False):
            assert defer_sync  # the Syncer's next cycle syncs it
            batches.append([])
            yield

        def put(self, table, sid, record):
            assert table == 'sessions'
            batches[-1].append(sid)
            time.sleep(cost[0])

    class Session:
        def __init__(self, sid):
            self.record = {'native_uuid': sid}
    records = syncer._Records(Store())
    now = time.monotonic()
    sessions = {}
    for n in range(6):                            # due (held 220 ms), held first
        sid = f'due{n}'
        sessions[sid] = Session(sid)
        records.held[sid] = (now - .22 + n * 1e-4, sessions[sid].record)
    for n in (3, 0, 9, 1, 8, 2, 7, 4, 6, 5):      # overdue (held over 250 ms), held after them and out of order
        sid = f'late{n}'
        sessions[sid] = Session(sid)
        records.held[sid] = (now - .4 + n * 1e-3, sessions[sid].record)
    sessions['young'] = Session('young')
    records.hold('young', sessions['young'].record)  # held just now: not due
    late, due = [f'late{n}' for n in range(10)], [f'due{n}' for n in range(6)]

    def step():
        records.record_ms = syncer.FLUSH_BUDGET_MS / 4  # pinned: a budget of four writes a step
        return records.flush(sessions)
    assert step() == 4 and records.due_left and batches[-1] == late[:4]
    assert step() == 4 and records.due_left and batches[-1] == late[4:8]
    assert step() == 4 and records.due_left and batches[-1] == late[8:] + due[:2]
    assert step() == 4 and not records.due_left and batches[-1] == due[2:]
    assert list(records.held) == ['young'] and step() == 0 and not records.due_left
    assert records.flush(sessions, everything=True) == 1 and batches[-1] == ['young'] and not records.held
    view = records.view()
    assert (view['flushed'], view['flushes'], view['capped'], view['flush_budget_ms']) == (17, 5, 3, syncer.FLUSH_BUDGET_MS)
    records.record_ms, cost[0] = .01, .002        # a budget of 500 writes; each now takes 2 ms
    for sid in due[:3]:
        records.held[sid] = (now - .3, sessions[sid].record)
    assert records.flush(sessions) == 3 and not records.due_left
    assert records.record_ms > .5                 # measured: the next step's count follows (about 8 now, not 500)
    assert max(1, int(syncer.FLUSH_BUDGET_MS / records.record_ms)) <= 9


def test_a_record_flush_step_ends_at_its_time_budget_when_its_writes_run_slower_than_estimated():
    """Clarification 129: the flush step's time check, record by record as Store.batch asks the filter before each
    write. Once the step's writes so far and its commit (the measured cost set aside, at most half the budget) reach
    FLUSH_BUDGET_MS, the remaining due records are held again exactly as they were (first-held time and record kept),
    due_left says the next step comes at once, and the step counts once as capped; a step's first record is always
    written, so the flush always moves on; a clean stop's flush is never cut."""
    cost, written, records = [0.0], [], None

    class Store:
        session_cache, depth = {}, 0

        def __init__(self):
            self.dirty = {}

        @contextmanager
        def batch(self, defer_sync=False):
            assert defer_sync
            yield
            for sid, record in list(self.dirty.items()):  # as Store.batch: the filter, then the record's write
                if records(sid, record):
                    time.sleep(cost[0])
                    written.append(sid)
            self.dirty.clear()
            if records.flush_began is not None:         # as Syncer._sync_hook, right after the commit
                records.committed_at = time.monotonic()

        def put(self, table, sid, record):
            assert table == 'sessions'
            self.dirty[sid] = record

    class Session:
        def __init__(self, sid):
            self.record = {'native_uuid': sid}
    records = syncer._Records(Store())
    now = time.monotonic()
    names = [f'r{n}' for n in range(10)]
    sessions = {sid: Session(sid) for sid in names}
    since = {sid: now - .4 + n * 1e-3 for n, sid in enumerate(names)}  # all overdue, r0 the oldest

    def hold_all():
        for sid in names:
            records.held[sid] = (since[sid], sessions[sid].record)

    def step():
        records.record_ms = .01                  # pinned: the estimate allows 500 a step, so only the check stops it
        return records.flush(sessions)
    hold_all()
    cost[0] = .002                               # each write takes 2 ms: about three fit in a 5 ms step
    count = step()
    assert 1 <= count < len(names) and written == names[:count], (count, written)
    assert records.due_left and records.over_budget == len(names) - count and records.capped == 1
    assert {sid: entry[0] for sid, entry in records.held.items()} == {sid: since[sid] for sid in names[count:]}
    assert all(records.held[sid][1] is sessions[sid].record for sid in names[count:])
    assert records.commit_ms > 0                 # measured from the last write's start to the commit's end
    view = records.view()
    assert view['slowest_flush']['written'] == count and view['slowest_flush']['left'] == len(names) - count
    total = count
    while records.held:                          # each next step goes on from the oldest left, at least one each
        before = len(written)
        total += step()
        assert len(written) > before
    assert total == len(names) and written == names and not records.due_left
    # A write slower than the whole budget: still one record a step, the flush moves on.
    written.clear()
    hold_all()
    cost[0] = .008
    assert step() == 1 and records.due_left and written == names[:1]
    # However large the commit's measured cost, at most half the budget is set aside for it: instant writes all go.
    records.commit_ms = 1000.0
    cost[0] = 0.0
    assert step() == len(names) - 1 and not records.held and written == names
    # A clean stop's flush writes every held record, whatever its time (20 ms here, four budgets).
    written.clear()
    hold_all()
    cost[0] = .002
    assert records.flush(sessions, everything=True) == len(names) and not records.held and written == names


def test_the_record_is_written_when_it_changes_and_flushed_within_its_bound(tmp_path, mode, monkeypatch):
    mode('group')
    # The fixture's scale: its stream forces a real write at every fifth frame (a hook), so a held record is flushed
    # within 20 ms instead of the host's 250 ms.
    monkeypatch.setattr(syncer, 'FLUSH_SECONDS', .02)
    monkeypatch.setattr(syncer, 'FLUSH_STEP', .01)
    # Its stream's hook every 33 ms falls inside a read-coalescing window, so every read would carry a real change:
    # the window off, reads come frame by frame, and most change only volatile keys (the filter's subject here).
    monkeypatch.setattr(syncer, 'COALESCE_SECONDS', 0.0)
    checks, flush = [], syncer._Records.flush

    def checked(self, sessions, everything=False):
        limit = max(1, int(syncer.FLUSH_BUDGET_MS / max(self.record_ms, .001)))
        count = flush(self, sessions, everything)
        assert everything or count <= limit  # one step writes about its time budget (clarification 110(2))
        if count and not self.store.depth:
            for sid, session in sessions.items():
                if sid not in self.held:  # at every flush the stored record equals memory
                    checks.append(self.store.get('sessions', sid) == json.loads(json.dumps(session.record)))
        return count
    monkeypatch.setattr(syncer._Records, 'flush', checked)

    async def scenario():
        async with hosted(tmp_path) as host:
            records = host.store.record_filter
            assert isinstance(records, syncer._Records)
            sessions = [await launch(host, tmp_path) for _ in range(2)]
            await asyncio.gather(*(send(session, 'stream 300 150') for session in sessions))
            for session in sessions:
                await until(lambda: indexed(host.store, session.sid) == written(session))
            view = records.view()
            # Volatile-only writes are held and later flushed. How many of all writes are held is how many frames
            # each read took, which the machine's load decides (held 35 of 159 on three heads alike at 22:48Z), so no
            # share is asserted.
            assert view['held_writes'] > 0 and view['flushed'] > 0, view
            assert checks and all(checks)
            assert view['longest_held_ms'] < syncer.FLUSH_SECONDS * 1000 + 250, view  # its bound, plus loop delay
            for session in sessions:
                await until(lambda: session.sid not in records.held)
                memory = json.loads(json.dumps(session.record))  # no await since: nothing changed in between
                assert host.store.get('sessions', session.sid) == memory  # flushed: the table equals memory
                assert host.store.session_cache[session.sid][0] == memory  # the cache follows the write
                assert session.record.get('last_subagent_cursor') is not None
    asyncio.run(scenario())


def test_rederive_restores_what_an_inline_host_had_stored(tmp_path, mode):
    """After kill -9 a held record trails memory by volatile keys only; reconstruction re-derives them from the
    committed events: last_native_cursor exactly, last_activity_at within the accepted 250 ms, last_subagent_cursor
    by its nullness (clarification 91)."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            # Delta frames only, every 7th a subagent's: each read changes volatile keys alone (key 4 after its first
            # None-to-cursor write), so the record is held at any read size, under any load. A stream with a hook every
            # 5th frame is never held once a loaded loop's reads each carry one.
            mid, _ = await send(session, 'deltas 400 200 child', done=False)
            held = host.store.record_filter.held
            await until(lambda: indexed(host.store, session.sid) > 60 and session.sid in held  # as a kill finds it
                        and session.record.get('last_subagent_cursor') is not None)
            memory = json.loads(json.dumps(session.record))  # what an inline host has stored: every batch's record
            stored = host.store.get('sessions', session.sid)
            differ = {key for key in set(stored) | set(memory) if stored.get(key) != memory.get(key)}
            assert differ and differ <= syncer.VOLATILE | {syncer.SUBAGENT_CURSOR}, differ
            root = os.path.realpath(host.root)
            syncer._rederive_roots.add(root)  # as a start finds sync_run after kill -9
            try:
                syncer.rederive(host, stored)
            finally:
                syncer._rederive_roots.discard(root)
            assert stored['last_native_cursor'] == memory['last_native_cursor']
            assert abs(stored['last_activity_at'] - memory['last_activity_at']) <= syncer.FLUSH_SECONDS
            assert (stored.get('last_subagent_cursor') is None) == (memory.get('last_subagent_cursor') is None)
            assert host.syncer.rederived >= 1
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
    asyncio.run(scenario())


# ------------------------------------------------------------------------------------------------- the stand-in

def cli(run):
    """A stand-in Claude Code on FIFO/file stdio: answers controls like the inert fixture; logs every stdin line it
    receives (seen.jsonl) and every request before it writes it (asked.jsonl). ``stream N RATE`` streams N frames at
    RATE a second with a hook callback every 5th frame and a permission request every 13th, answered whenever their
    answers come; ``deltas N RATE`` the same with no control request (``deltas N RATE child``: every 7th frame a
    subagent's); ``script K`` is a fixed turn that waits for each answer before it goes on; ``exit`` ends it. Its pid
    goes into its own run directory (standin.pid), so a crash proof reaps every generation it started by exact pid."""
    import random
    session = run.parent.name
    (run / 'standin.pid').write_text(f'{os.getpid()}\n')
    lock, waiting = threading.Lock(), {}
    log_in = (run / 'seen.jsonl').open('ab', buffering=0)
    log_out = (run / 'asked.jsonl').open('ab', buffering=0)

    def output(frame):
        data = (json.dumps(frame, ensure_ascii=False) + '\n').encode()
        with lock:
            while data:
                data = data[os.write(1, data):]

    def reply(event, body=None):
        output({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': event['request_id'],
                                                         'response': body or {}}})

    def delta(rng, n):
        return {'type': 'stream_event', 'event': {'type': 'content_block_delta', 'index': 1, 'delta': {
            'type': 'thinking_delta', 'thinking': f'{n} ' + ''.join(rng.choice('abcdefghij ') for _ in range(240))}},
            'session_id': session, 'uuid': str(uuid.UUID(int=rng.getrandbits(128)))}

    def request(kind, rid):
        tool = 'toolu_' + rid.replace('-', '')[:20]
        body = ({'subtype': 'hook_callback', 'callback_id': 'root-search-guard', 'tool_use_id': tool, 'input': {
                    'hook_event_name': 'PreToolUse', 'tool_name': 'Bash', 'tool_use_id': tool,
                    'tool_input': {'command': 'git status --short'}, 'cwd': str(run), 'session_id': session}}
                if kind == 'hook' else {'subtype': 'can_use_tool', 'tool_name': 'Read', 'tool_use_id': tool,
                                        'input': {'file_path': str(run / 'x')}, 'permission_suggestions': []})
        event = threading.Event()
        waiting[rid] = event
        log_out.write((json.dumps({'request_id': rid, 'kind': kind}) + '\n').encode())
        output({'type': 'control_request', 'request_id': rid, 'request': body})
        return event

    def result(mid):
        output({'type': 'result', 'uuid': str(uuid.uuid5(NS, 'result-' + mid)), 'subtype': 'success',
                'is_error': False, 'terminal_reason': 'completed', 'user_message_uuid': mid,
                'user_message_uuids': [mid], 'result_index': 0, 'result': 'done'})
        output({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})

    def stream(mid, count, rate):
        rng = random.Random()
        for n in range(count):
            frame = delta(rng, n)
            if n % 7 == 3:
                frame['parent_tool_use_id'] = 'toolu_child'  # a subagent's frame: last_subagent_cursor (R2.13 key 4)
            output(frame)
            if n % 5 == 4:
                request('hook', str(uuid.uuid4()))
            if n % 13 == 12:
                request('permission', str(uuid.uuid4()))
            time.sleep(1 / rate)
        result(mid)

    def deltas(mid, count, rate, child=False):  # a stream with no control request in it
        rng = random.Random()
        for n in range(count):
            frame = delta(rng, n)
            if child and n % 7 == 3:
                frame['parent_tool_use_id'] = 'toolu_child'  # last_subagent_cursor: None to a cursor, then on
            output(frame)
            time.sleep(1 / rate)
        result(mid)

    def script(mid, number):
        rng = random.Random(number)
        for n, (frames, kind) in enumerate(((6, 'hook'), (6, 'permission'), (3, None))):
            for _ in range(frames):
                output(delta(rng, n))
            if number == 2 and n == 1:  # alone in time, so its read is the same in either mode
                time.sleep(.4)
                output({'type': 'system', 'subtype': 'status', 'status': 'FAIL-ONCE'})
                time.sleep(.4)
            if kind and number == 1:
                request(kind, str(uuid.uuid5(NS, f'{session}-{number}-{n}'))).wait(30)
        result(mid)

    for raw in sys.stdin.buffer:
        log_in.write(raw)
        frame = json.loads(raw)
        if frame['type'] == 'control_request':
            subtype = frame['request']['subtype']
            if subtype == 'initialize':
                reply(frame, {'account': {'subscriptionType': 'Claude Max'}, 'session_state': 'idle'})
                output({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
            elif subtype == 'get_settings':
                reply(frame, {'applied': {'model': 'claude-haiku-5-5', 'effort': 'low'},
                              'effective': {'effortLevel': 'low'}})
            elif subtype == 'end_session':
                reply(frame)
                return
            else:
                reply(frame)
        elif frame['type'] == 'control_response':
            event = waiting.pop(frame['response']['request_id'], None)
            if event is not None:
                event.set()
        elif frame['type'] == 'user':
            mid, text = frame['uuid'], frame['message']['content']
            output({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': frame['message']})
            words = text.split()
            if words[0] == 'stream':
                threading.Thread(target=stream, args=(mid, int(words[1]), float(words[2])), daemon=True).start()
            elif words[0] == 'script':
                threading.Thread(target=script, args=(mid, int(words[1])), daemon=True).start()
            elif words[0] == 'deltas':
                threading.Thread(target=deltas, args=(mid, int(words[1]), float(words[2]), words[3:] == ['child']),
                                 daemon=True).start()
            else:
                result(mid)
                if words[0] == 'exit':
                    time.sleep(.5)  # every frame read before the exit is seen, either mode
                    return


def host_main(root, socket_path):
    """A scratch host process for the crash proofs (group mode through CLAUDE_HOST_SYNC, a test builder): SIGUSR1
    freezes group sync at a completed cycle and writes its durable lengths beside the store, for the imitated crash."""
    if os.environ.get('R2_FAKE_BOOT'):
        syncer._boot_id = lambda: os.environ['R2_FAKE_BOOT']
    host = Host(Path(root), Path(socket_path), builder, auth, stdio_proof={'ok': True})

    def freeze():
        sync = host.syncer
        with sync.lock:  # exact (clarification 136): no cycle begins after in_cycle reads False below
            sync.hold.set()
        sync.checkpoint_lock.acquire()
        while sync.in_cycle:
            time.sleep(.001)
        # Clarification 136: from here the imitated machine is down. An inline commit's own sync on the core's thread
        # would make later commits durable past the lengths written below and release barrier waiters (an answer, a
        # Send) whose commits the cut then removes: a loss no real crash at this moment would show. So an inline sync
        # after the freeze is inert (nothing synced or released, durable_seq unchanged), as the proof assumes, and
        # counted beside the store; R2_FREEZE_INERT=0 keeps it syncing and releasing (the old harness), and counts
        # the waiters it released.
        after, inert = {'inline_syncs': 0, 'released': 0, 'sites': {}}, os.environ.get('R2_FREEZE_INERT', '1') == '1'
        real, record = sync._inline, Path(root).parent / 'post_freeze.json'

        def after_freeze(site, needs=()):
            after['inline_syncs'] += 1
            after['sites'][site] = after['sites'].get(site, 0) + 1
            if not inert:
                waiting = len(sync.waiters)
                real(site, needs)
                after['released'] += waiting - len(sync.waiters)
            record.write_text(json.dumps({'inert': inert, **after}))
        sync._inline = after_freeze
        path = Path(root).parent / 'durable.json'
        path.write_text(json.dumps({'durable': sync._durable(), 'commit_seq': host.store.commit_seq,
                                    'durable_seq': sync.durable_seq}))

    async def serve():
        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, freeze)
        await host.serve()
    asyncio.run(serve())


if __name__ == '__main__':
    if sys.argv[1] == '--cli':
        cli(Path(sys.argv[2]))
    elif sys.argv[1] == '--host':
        host_main(sys.argv[2], sys.argv[3])


# ------------------------------------- R2 leg 11 (Audit 3 check 2, WorkOrder [ap:KE8UDC]): the complete admission

def accepted(answer, mid):
    """Does a Reader answer (``_Reads.answer``'s envelope) report ``mid`` accepted and durable?"""
    result = (answer or {}).get('result') if (answer or {}).get('ok') else None
    receipt = (result or {}).get('last_receipt') if isinstance(result, dict) and 'row' in result else result
    return isinstance(receipt, dict) and receipt.get('message_uuid') == mid and receipt.get('durable') is True


@pytest.mark.parametrize('method', ['receipt', 'session'])
def test_a_reader_cannot_accept_the_first_receipt_before_its_input_intent_exists(tmp_path, mode, monkeypatch, method):
    """WorkOrder [ap:KE8UDC] §1, the auditor's reproduction (check 2, case A): a Reader snapshot taken inside the
    Send's admission, before ``enqueue`` makes its intent, with an actual covering round let run then, never reports
    the Send accepted: under group sync the admission is one transaction, so that snapshot sees none of it (no receipt,
    or the session's earlier one). Once the admission is complete and synced both routes give the ordinary exact
    receipt, and the line is written once."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            await sync.durable(session=session)
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            mid = str(uuid.uuid4())
            start, sampled, answered = threading.Event(), threading.Event(), threading.Event()
            result, observed = {}, {}
            snapshot = reads.snapshot

            def observing_snapshot(work):
                value = snapshot(work)
                sampled.set()
                return value
            monkeypatch.setattr(reads, 'snapshot', observing_snapshot)
            packet = receipt_packet(session, mid) if method == 'receipt' else session_packet(session)

            def read():
                try:
                    if start.wait(5):
                        result['answer'] = reader_answer(reads, json.loads(json.dumps(packet)))
                except BaseException as error:
                    result['error'] = repr(error)
                finally:
                    answered.set()
            worker = threading.Thread(target=read, daemon=True)
            worker.start()
            enqueue = session.enqueue

            def before_intent(data, kind, detail=None, **options):
                if kind == 'user' and (detail or {}).get('message_uuid') == mid:
                    start.set()
                    assert sampled.wait(5), 'the Reader took no snapshot inside the admission'
                    sync.hold.clear()  # an actual covering round may run now
                    observed['answered'] = answered.wait(1)
                    observed['intents'] = host.store.db.execute(
                        "SELECT COUNT(*) FROM events WHERE kind='stdin_intent' AND json_extract(detail,'$.message_uuid')=?",
                        (mid,)).fetchone()[0]
                    observed['answer'] = dict(result)
                return enqueue(data, kind, detail, **options)
            monkeypatch.setattr(session, 'enqueue', before_intent)
            try:
                receipt = await session.send(mid, 'The complete admission', 'The exact original text')
                await until(lambda: answered.is_set())
                assert receipt['intent_cursor'] and observed['intents'] == 0
                assert not accepted(observed['answer'].get('answer'), mid), (
                    'The Reader reported accepted and durable while the admission had no input intent.')
                after = reader_answer(reads, json.loads(json.dumps(packet)))  # complete and synced: the ordinary receipt
                assert accepted(after, mid), after
                core = await host.dispatch(json.loads(json.dumps(packet)))
                core = core['last_receipt'] if method == 'session' else core
                assert core['message_uuid'] == mid and core['original'] == 'The exact original text'
                await until(lambda: mid in [frame.get('uuid') for frame in seen(session)])
                assert [frame.get('uuid') for frame in seen(session)].count(mid) == 1
            finally:
                sync.hold.clear()
                start.set()
                await asyncio.to_thread(worker.join, 5)
                reads.db.close()
    asyncio.run(scenario())


def test_a_reader_is_not_released_by_settle_when_the_failed_round_dropped_its_raw_file(tmp_path, mode, monkeypatch):
    """WorkOrder [ap:KE8UDC] §2, the auditor's reproduction (check 2, case B): a log round takes the dirty set and its
    sync of the admission's stdin.bin fails (one EIO). The failed round gives the file back, so the fall back's settle
    syncs it before it publishes the inline boundary; the Send keeps today's error, and the waiting Reader answers only
    after that raw sync succeeded."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            await sync.durable(session=session)
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            raw = str(host.store.path(session.sid, session.generation, 'stdin'))
            real_fd_sync, real_path_sync = syncer._fsync_fd, syncer._fsync_path
            failed, retried = [], []

            def fail_this_raw_sync(fd):
                if str(Path(f'/proc/self/fd/{fd}').resolve()) == raw and not failed:
                    failed.append(raw)
                    raise OSError(errno.EIO, 'Fixture: the round could not sync the new input bytes.')
                return real_fd_sync(fd)

            def record_retry(path):
                if str(path) == raw and failed:
                    retried.append(getattr(sync, 'boundary_inline', None))  # inline already published at the retry?
                return real_path_sync(path)
            monkeypatch.setattr(syncer, '_fsync_fd', fail_this_raw_sync)
            monkeypatch.setattr(syncer, '_fsync_path', record_retry)
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            mid = str(uuid.uuid4())
            sending = asyncio.create_task(session.send(mid, 'The raw file that failed', 'The exact original text'))
            waiting = None
            try:
                await until(lambda: any(waiter[4] is not None for waiter in sync.waiters))
                waiting = asyncio.get_running_loop().run_in_executor(None, reader_answer, reads, receipt_packet(session, mid))
                await asyncio.sleep(.1)
                assert not waiting.done()
                sync.hold.clear()
                with pytest.raises(OSError):
                    await asyncio.wait_for(sending, 10)  # the primary Send keeps today's error
                answer = await asyncio.wait_for(waiting, 10)
                assert failed, 'the intended raw-file sync did not fail'
                assert retried or not accepted(answer, mid), (
                    "The Reader reported durable acceptance although the failed round's raw file was never synced.")
                assert retried and retried[0] is False  # synced again before the inline boundary that released it
                assert sync.health()['boundary']['mode'] == 'inline'
                assert mid not in [frame.get('uuid') for frame in seen(session)]  # withheld, as before
            finally:
                sync.hold.clear()
                await asyncio.gather(sending, return_exceptions=True)
                if waiting is not None:
                    await asyncio.wait_for(asyncio.shield(waiting), 10)
                reads.db.close()
    asyncio.run(scenario())


def test_a_fallen_back_barrier_does_not_pass_a_raw_file_still_syncing_in_settle(tmp_path, mode, monkeypatch):
    """Audit 3 check 2 F2 (assigned to leg 11): an input admitted just before a fall back, its stdin.bin sync taken by
    the settle thread and still in flight: neither the Send's barrier nor its writer's passes until that sync is done,
    so the Send is reported durable, and the line written, only after its raw bytes are on disk."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            await sync.durable(session=session)
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            raw = str(host.store.path(session.sid, session.generation, 'stdin'))
            entered, release, completed = threading.Event(), threading.Event(), threading.Event()
            real_fsync = syncer._fsync_path

            def delayed_sync(path):
                if str(path) == raw and threading.current_thread().name == 'claude-syncer-settle':
                    entered.set()
                    release.wait(10)
                    value = real_fsync(path)
                    completed.set()
                    return value
                return real_fsync(path)
            monkeypatch.setattr(syncer, '_fsync_path', delayed_sync)
            mid, enqueue = str(uuid.uuid4()), session.enqueue

            def fall_back_before_writer(data, kind, detail=None, **options):
                cursor = enqueue(data, kind, detail, **options)
                if kind == 'user' and (detail or {}).get('message_uuid') == mid:
                    sync._fall_back('Fixture: the queued input precedes the fall back.')
                return cursor
            monkeypatch.setattr(session, 'enqueue', fall_back_before_writer)
            try:
                sending = asyncio.create_task(session.send(mid, 'The input before a fall back', 'The exact original text'))
                await until(lambda: entered.is_set())  # the settle holds this input's raw file, its sync in flight
                await asyncio.sleep(.3)
                assert not sending.done(), 'the Send was answered while its raw file was still syncing'
                assert mid not in [frame.get('uuid') for frame in seen(session)]
                release.set()
                receipt = await asyncio.wait_for(sending, 10)
                assert completed.is_set() and receipt['durable']  # durable only once its bytes are on disk
                await until(lambda: mid in [frame.get('uuid') for frame in seen(session)])
                assert [frame.get('uuid') for frame in seen(session)].count(mid) == 1
            finally:
                release.set()
                await until(lambda: completed.is_set())
    asyncio.run(scenario())


# ---------------------- R2 leg 13 (Audit 3 check 3, WorkOrder [ap:NXP6NK]): raw ownership, recovery and the rollback

def proc_path(fd):
    return str(Path(f'/proc/self/fd/{fd}').resolve())


def test_settle_cannot_overtake_the_failed_round_before_its_files_are_given_back(tmp_path, mode, monkeypatch):
    """WorkOrder [ap:NXP6NK] §1, the auditor's reproduction (check 3 F1): a log round's sync of the admission's stdin.bin
    stalls, the fall back begins meanwhile, then os.fsync fails, so the real _fsync_fd answers its ordinary error
    result. The round gives the file back before it lets the raw owner go (a scheduling point is held right there), so
    the waiting settle cannot take an empty set, publish inline and release the Reader: it syncs the file again first,
    and only then does the Reader answer."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            sync = host.syncer
            await sync.durable(session=session)
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            raw = str(host.store.path(session.sid, session.generation, 'stdin'))
            syncing, fail_now, giving_back, finish_return = (threading.Event() for _ in range(4))
            real_sync, real_return, real_path = syncer.os.fsync, sync._give_back, syncer._fsync_path
            retries = []

            def stalled_failure(fd):
                if threading.current_thread().name == 'claude-syncer' and proc_path(fd) == raw and not syncing.is_set():
                    syncing.set()
                    if not fail_now.wait(10):
                        raise AssertionError('the fixture did not release its own stalled sync')
                    raise OSError(errno.EIO, 'Fixture: the stalled raw sync failed.')
                return real_sync(fd)

            def delayed_return(files, created):
                if raw in files and threading.current_thread().name == 'claude-syncer':
                    giving_back.set()
                    if not finish_return.wait(10):
                        raise AssertionError('the fixture did not release its own ownership handoff')
                return real_return(files, created)

            def record_retry(path):
                if str(path) == raw:
                    retries.append(sync.boundary_inline)  # inline already published at the retry?
                return real_path(path)
            monkeypatch.setattr(syncer.os, 'fsync', stalled_failure)  # the real _fsync_fd makes it its error result
            monkeypatch.setattr(sync, '_give_back', delayed_return)
            monkeypatch.setattr(syncer, '_fsync_path', record_retry)
            reads = reader._Reads(host.root, {'cursor_scope': host.list_cursor_scope})
            mid = str(uuid.uuid4())
            sending = asyncio.create_task(session.send(mid, 'The round still owns this input', 'The exact original text'))
            waiting = None
            try:
                await until(lambda: any(waiter[4] is not None for waiter in sync.waiters))
                waiting = asyncio.get_running_loop().run_in_executor(None, reader_answer, reads, receipt_packet(session, mid))
                sync.hold.clear()
                await until(syncing.is_set)
                sync._fall_back('Fixture: the raw round stalled with work waiting.')
                fail_now.set()
                await until(giving_back.is_set)
                with pytest.raises(OSError):
                    await asyncio.wait_for(sending, 10)  # the Send keeps today's error
                await asyncio.sleep(.2)
                early = waiting.done() and accepted(waiting.result(), mid)
                assert not early or retries, 'The Reader was released while the failed round still owned an unsynced raw file.'
                assert not sync.boundary_inline and not retries  # the settle waits for the handoff, under the raw owner
                finish_return.set()
                answer = await asyncio.wait_for(asyncio.shield(waiting), 10)
                assert retries and retries[0] is False  # synced again before the inline boundary that released it
                assert retries or not accepted(answer, mid)
                assert sync.health()['boundary']['mode'] == 'inline'
                assert mid not in [frame.get('uuid') for frame in seen(session)]  # withheld, as before
            finally:
                fail_now.set()
                finish_return.set()
                sync.hold.clear()
                await asyncio.gather(sending, return_exceptions=True)
                await until(lambda: not sync.thread.is_alive())
                if waiting is not None:
                    await asyncio.wait_for(asyncio.shield(waiting), 10)
                reads.db.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('recovered', [True, False], ids=['storage-recovered', 'storage-still-failing'])
def test_a_failed_settle_does_not_permanently_reject_a_healthy_session_after_storage_recovers(
        tmp_path, mode, monkeypatch, recovered):
    """WorkOrder [ap:NXP6NK] §2, the auditor's reproduction (check 3 F2): the fall back's settle fails on the first
    session's raw file. That one attempt is not every later barrier's answer: once storage works, a healthy session's
    ordinary Send is covered by an inline sync of the work the settle gave back, then answered and its line written
    once; while storage still fails, it gets that attempt's own error, the work still owned, never a made-up success."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            first = await launch(host, tmp_path)
            healthy = await launch(host, tmp_path)
            sync = host.syncer
            await sync.durable(session=first)
            await sync.durable(session=healthy)
            with sync.lock:
                sync.hold.set()
            await until(lambda: not sync.in_cycle)
            raw = str(host.store.path(first.sid, first.generation, 'stdin'))
            real_sync, failures = syncer._fsync_path, []

            def failing_storage(path):
                settle = threading.current_thread().name == 'claude-syncer-settle'
                if str(path) == raw and (not recovered or (settle and not failures)):
                    failures.append(threading.current_thread().name)
                    raise OSError(errno.EIO, 'Fixture: storage is unavailable for this raw file.')
                return real_sync(path)
            monkeypatch.setattr(syncer, '_fsync_path', failing_storage)
            old_mid = str(uuid.uuid4())
            sending = asyncio.create_task(first.send(old_mid, 'The input at the storage failure', 'The exact original text'))
            await until(lambda: any(waiter[4] is not None for waiter in sync.waiters))
            sync._fall_back('Fixture: storage failed while inputs waited.')
            with pytest.raises(OSError):
                await asyncio.wait_for(sending, 10)
            await until(lambda: sync.settled is not None and sync.settled.done())
            settle_error = sync.settled.exception() or sync.settled.result()  # either representation of its failure
            assert isinstance(settle_error, OSError) and failures
            assert healthy.infrastructure_error is None
            new_mid, error = str(uuid.uuid4()), None
            try:
                await host.dispatch(send_packet(healthy, new_mid, 'The healthy input after the failed settle'))
            except OSError as caught:
                error = caught
            written = lambda: [frame.get('uuid') for frame in seen(healthy)]  # noqa: E731
            if recovered:
                assert error is None, 'The first failed settle permanently rejects later inputs after storage recovered.'
                assert healthy.infrastructure_error is None and raw not in sync.dirty
                await until(lambda: new_mid in written())
                assert written().count(new_mid) == 1
                assert sync.health()['boundary']['mode'] == 'inline'
            else:
                assert error is not None and error is not settle_error  # this attempt's own error, not the old one
                assert raw in sync.dirty  # still owned, for the next covering attempt
                await asyncio.sleep(.3)
                assert new_mid not in written()  # withheld: nothing accepted early
                assert sync.health()['boundary']['mode'] != 'inline'
            assert old_mid not in [frame.get('uuid') for frame in seen(first)]  # withheld, never replayed
    asyncio.run(scenario())


def failing_final_receipt(host, mid, failed):
    put = host.store.put

    def failing(table, sid, body, key=None):
        if table == 'receipts' and key == mid and body.get('intent_cursor') and not failed:
            failed.append(mid)
            raise sqlite3.OperationalError('Fixture: the final admission write failed.')
        return put(table, sid, body, key)
    return failing


def test_a_rolled_back_admission_leaves_no_unreleasable_pending_message(tmp_path, mode, monkeypatch):
    """WorkOrder [ap:NXP6NK] §3, the auditor's reproduction (check 3 F3, case A): the admission's last receipt write
    fails after enqueue, so its one transaction rolls back, and its live state goes with it: nothing of it is queued,
    its UUID is pending neither in memory nor in any later persisted record, release_input has nothing to release (no
    receipt), and after the storage release the next ordinary Send is answered and written once."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            mid, failed = str(uuid.uuid4()), []
            monkeypatch.setattr(host.store, 'put', failing_final_receipt(host, mid, failed))
            with pytest.raises(sqlite3.Error):
                await host.dispatch(send_packet(session, mid, 'The admission that rolls back'))
            assert failed
            await until(lambda: session.writes.empty() and not session.writer_busy)
            session.clear_infrastructure_error('Fixture: storage has recovered.')
            stored = host.store.get('sessions', session.sid)
            assert host.store.get('receipts', session.sid, mid) is None
            assert mid not in session.pending and mid not in (stored.get('pending_message_uuids') or []), (
                'A rolled-back admission left a pending message with no receipt after storage release.')
            with pytest.raises(ValueError, match='unknown message UUID'):
                host.supervisor.release_input(session.sid, 'Fixture: nothing of it remains.', message_uuids=[mid])
            following = str(uuid.uuid4())
            await host.dispatch(send_packet(session, following, 'The next ordinary input'))
            await until(lambda: following in [frame.get('uuid') for frame in seen(session)])
            assert mid not in [frame.get('uuid') for frame in seen(session)]
            assert [frame.get('uuid') for frame in seen(session)].count(following) == 1
    asyncio.run(scenario())


def test_a_rolled_back_input_is_not_written_when_storage_is_released_before_the_writer_resumes(
        tmp_path, mode, monkeypatch):
    """WorkOrder [ap:NXP6NK] §3, case B: the same rolled-back admission, the storage released before the writer's next
    turn. Nothing the aborted admission queued can reach the CLI: no line without a committed admission and intent,
    and no later error comes of it."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            mid, failed = str(uuid.uuid4()), []
            monkeypatch.setattr(host.store, 'put', failing_final_receipt(host, mid, failed))
            with pytest.raises(sqlite3.Error):
                await host.dispatch(send_packet(session, mid, 'The input whose admission was rolled back'))
            session.clear_infrastructure_error('Fixture: storage has recovered before the writer resumes.')
            await until(lambda: session.writes.empty() and not session.writer_busy)
            await asyncio.sleep(.3)
            intents = host.store.db.execute("SELECT COUNT(*) FROM events WHERE kind='stdin_intent' "
                                            "AND json_extract(detail,'$.message_uuid')=?", (mid,)).fetchone()[0]
            assert failed and intents == 0 and host.store.get('receipts', session.sid, mid) is None
            assert mid not in [frame.get('uuid') for frame in seen(session)], (
                'The CLI received an input whose admission and intent had rolled back.')
            assert session.infrastructure_error is None and mid not in session.pending
    asyncio.run(scenario())


def test_an_admission_whose_intent_fails_leaves_no_pending_message(tmp_path, mode, monkeypatch):
    """R2 leg 13, item 4 (a rollback after a live side effect, earlier in the admission): the input intent's own event
    fails inside enqueue, after the receipt was written and the UUID made pending. The rollback takes that live state
    with it: no pending UUID, nothing queued, and after the release the next Send goes through."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            mid, event, failed = str(uuid.uuid4()), host.store.event, []

            def failing(sid, generation, kind, detail=None, **raw):
                if kind == 'stdin_intent' and (detail or {}).get('message_uuid') == mid and not failed:
                    failed.append(mid)
                    raise sqlite3.OperationalError('Fixture: the input intent could not be written.')
                return event(sid, generation, kind, detail, **raw)
            monkeypatch.setattr(host.store, 'event', failing)
            with pytest.raises(sqlite3.Error):
                await host.dispatch(send_packet(session, mid, 'The admission whose intent fails'))
            assert failed and session.writes.empty()
            assert mid not in session.pending and mid not in (session.record.get('pending_message_uuids') or [])
            session.clear_infrastructure_error('Fixture: storage has recovered.')
            assert mid not in (host.store.get('sessions', session.sid).get('pending_message_uuids') or [])
            following = str(uuid.uuid4())
            await host.dispatch(send_packet(session, following, 'The next ordinary input'))
            await until(lambda: following in [frame.get('uuid') for frame in seen(session)])
            assert mid not in [frame.get('uuid') for frame in seen(session)]
    asyncio.run(scenario())


def test_an_admission_committed_before_its_sync_hook_fails_keeps_its_input(tmp_path, mode, monkeypatch):
    """R2 leg 13, item 4 (an error after the commit): the admission's transaction commits, then its sync hook fails.
    Nothing rolled back, so nothing is undone: the receipt and its pending UUID stay as committed, and its input is
    queued, then withheld by the storage guard like any input after a storage failure (so marked at the release, and
    released by release_input), never a pending UUID no writer holds."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            mid, failed, hook = str(uuid.uuid4()), [], host.store.sync_hook

            def failing_hook(deferred):
                hook(deferred)
                if not failed and (host.store.get('receipts', session.sid, mid) or {}).get('intent_cursor'):
                    failed.append(mid)
                    raise OSError(errno.EIO, 'Fixture: the commit is made, then its sync hook fails.')
            monkeypatch.setattr(host.store, 'sync_hook', failing_hook)
            with pytest.raises(OSError):
                await host.dispatch(send_packet(session, mid, 'The admission committed before the error'))
            assert failed and mid in session.pending
            assert host.store.get('receipts', session.sid, mid)['intent_cursor']
            await until(lambda: mid in session.withheld)  # queued, and withheld by the writer's guard
            session.clear_infrastructure_error('Fixture: storage has recovered.')
            assert host.store.get('receipts', session.sid, mid)['status'] == 'withheld'
            released = host.supervisor.release_input(session.sid, 'Fixture: the withheld input.', message_uuids=[mid])
            assert released['released'] == [mid]
            assert mid not in [frame.get('uuid') for frame in seen(session)]
    asyncio.run(scenario())


def test_a_cancelled_barrier_never_cancels_the_settle_others_wait_on(tmp_path, mode, monkeypatch):
    """R2 leg 13, item 4 (a cancellation): two barriers wait on one fall back's settle; cancelling one leaves the settle
    and the other alone, and that one goes on once the settle is done."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            await launch(host, tmp_path)
            sync = host.syncer
            entered, release = threading.Event(), threading.Event()
            real_sync = syncer.os.fsync

            def held_settle(fd):
                if threading.current_thread().name == 'claude-syncer-settle' and not release.is_set():
                    entered.set()
                    release.wait(10)
                return real_sync(fd)
            monkeypatch.setattr(syncer.os, 'fsync', held_settle)
            try:
                sync._fall_back('Fixture: a fall back with its settle held in a sync.')
                await until(entered.is_set)
                first, second = asyncio.create_task(sync.durable()), asyncio.create_task(sync.durable())
                await asyncio.sleep(.1)
                assert not first.done() and not second.done()
                first.cancel()
                await asyncio.gather(first, return_exceptions=True)
                assert first.cancelled() and not sync.settled.done()
                release.set()
                assert await asyncio.wait_for(second, 10) is None
                assert sync.settled.done() and sync.health()['boundary']['mode'] == 'inline'
            finally:
                release.set()
    asyncio.run(scenario())


def test_a_settle_that_fails_unexpectedly_still_ends_its_waiters_and_later_barriers_recover(tmp_path, mode, monkeypatch):
    """R2 leg 13, item 4 (an escaping exception on the settle's thread): the settle fails with an error that is no
    OSError. Its waiters still end, with a storage error (their inputs withheld, as for any failed settle), never left
    on a settle that died; a later barrier makes its own inline attempt and, storage working, goes on."""
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            await launch(host, tmp_path)
            sync = host.syncer
            entered, release = threading.Event(), threading.Event()
            real_sync, raised = syncer.os.fsync, []

            def broken_settle(fd):
                if threading.current_thread().name == 'claude-syncer-settle' and not raised:
                    entered.set()
                    release.wait(10)
                    raised.append(fd)
                    raise RuntimeError('Fixture: the settle failed unexpectedly.')
                return real_sync(fd)
            monkeypatch.setattr(syncer.os, 'fsync', broken_settle)
            try:
                sync._fall_back('Fixture: a fall back whose settle breaks.')
                await until(entered.is_set)
                waiting = asyncio.create_task(sync.durable())
                await asyncio.sleep(.1)
                release.set()
                with pytest.raises(OSError):
                    await asyncio.wait_for(waiting, 10)  # ended, never left hanging
                assert raised and await asyncio.wait_for(sync.durable(), 10) is None  # a later barrier's own attempt
                assert sync.health()['boundary']['mode'] == 'inline'
            finally:
                release.set()
    asyncio.run(scenario())
