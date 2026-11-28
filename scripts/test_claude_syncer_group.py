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
import sys
import threading
import time
import uuid

import pytest

from claude_headless import channels, syncer
from claude_headless.host import Host, NativeSession
from claude_headless.store import private_file
from test_claude_headless_host import auth, until

HERE = Path(__file__).resolve()
NS = uuid.UUID('7c0d6a52-3f0e-4c11-9a51-2b8f0b6f7a10')
FIXED_SID = '3d2c1b0a-9f8e-4d7c-8b6a-5f4e3d2c1b0a'


def builder(run_dir, **kwargs):
    for name in ('settings.json', 'mcp.json', 'prompt.md'):
        private_file(run_dir / name, b'fixture')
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
            assert session.process.stdout.mark is None and host.channel_tail_task is not None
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

def test_group_round_trip_marks_barriers_and_counters(tmp_path, mode):
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            assert sync.state == 'running' and host.channel_tail_task is None
            assert [host.store.db.execute(f'PRAGMA {name}').fetchone()[0]
                    for name in ('synchronous', 'wal_autocheckpoint')] == [1, 0]
            session = await launch(host, tmp_path)
            assert session.process.stdout.mark is not None
            mid, _ = await send(session, 'hello')
            await send(session, 'stream 40 400')
            assert [frame['uuid'] for frame in seen(session) if frame.get('type') == 'user'].count(mid) == 1
            requests = [frame['request_id'] for frame in asked(session)]
            assert len(requests) >= 8
            await until(lambda: all(answers(session).get(rid) == 1 for rid in requests))
            await until(lambda: indexed(host.store, session.sid) == written(session))
            await until(lambda: session.process.stdout.mark == (Path(session.record['run_dir']) / 'stdout.bin').stat().st_size)
            health = (await host.dispatch({'method': 'health'}))['sync']
            assert health['cycles'] > 0 and health['log_syncs'] > 0 and health['raw_syncs'] > 0
            assert health['barrier_ms']['count'] >= len(requests) and health['raw_lag_ms']['count'] > 0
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
            host.syncer.hold.clear()
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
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
            assert session.process.stdout.mark is None and host.store.raw_hook is None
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

def test_the_log_restarts_under_continuous_writes_and_stays_bounded(tmp_path, mode, monkeypatch):
    mode('group')
    monkeypatch.setattr(syncer, 'RESTART_FRAMES', 64)  # the fixture's scale; the host's own is 4096
    monkeypatch.setattr(syncer, 'TAIL_FRAMES', 64)
    monkeypatch.setattr(syncer, 'BULK_FRAMES', 16)

    async def scenario():
        async with hosted(tmp_path) as host:
            sessions = [await launch(host, tmp_path) for _ in range(3)]
            await asyncio.gather(*(send(session, 'stream 600 300') for session in sessions))
            for session in sessions:
                await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            health = (await host.dispatch({'method': 'health'}))['sync']
            sites, tail = health['core_syncs']['by_site'], health['checkpoints']['tail']
            assert health['log_bytes']['restarts'] >= 3 and tail['count'] >= 3, health['log_bytes']
            assert any(site.startswith('checkpoint tail') for site in sites)
            assert any(site.startswith('log header (restart)') for site in sites)
            assert tail['ms']['max'] < 250, tail  # two syncs: a short step (B6 itself is the rig's, on a quiet disk)
            page = host.store.db.execute('PRAGMA page_size').fetchone()[0]
            largest = (health['log_bytes']['largest'] - 32) / (page + 24)  # frames at the file's high-water mark
            written = health['log_bytes']['frames_written']
            assert largest * 2 <= written, (largest, health['log_bytes'])  # reused: never one log of the whole run
    asyncio.run(scenario())


# ----------------------------------------------------------------------- item 94(b): channel files sync on demand

def test_a_channel_file_is_synced_when_its_reader_reaches_its_mark(tmp_path, mode):
    mode('group')

    async def scenario():
        async with hosted(tmp_path) as host:
            sync = host.syncer
            session = await launch(host, tmp_path)
            helpers = [thread for thread in threading.enumerate() if thread.name.startswith('claude-sync-')]
            assert len(helpers) == syncer.HELPERS
            mid, _ = await send(session, 'stream 400 200', done=False)
            await until(lambda: written(session) > 20)
            before, frames = sync.raw_syncs, written(session)
            time.sleep(.5)  # the loop held: the stand-in writes ~100 frames its reader cannot read meanwhile
            await until(lambda: indexed(host.store, session.sid) >= frames + 80)
            assert sync.raw_syncs - before <= 6  # what waited past the mark took a sync or two, not one a frame
            await until(lambda: (session.store.get('receipts', session.sid, mid) or {}).get('completed'))
            await until(lambda: all(answers(session).get(f['request_id']) == 1 for f in asked(session)))
            await until(lambda: indexed(host.store, session.sid) == written(session))
            await until(lambda: (lambda h: h['raw']['queued'] == 0)(sync.health()))
            health = sync.health()
            assert health['raw']['asked_by_reader'] + health['raw']['asked_by_watch'] == health['raw_syncs']
            assert health['raw']['asked_by_reader'] > 0 and health['raw_wait_ms']['count'] == health['raw_syncs']
            stdout = Path(session.record['run_dir']) / 'stdout.bin'
            assert session.process.stdout.mark == stdout.stat().st_size  # every byte read lies below its mark
    asyncio.run(scenario())


def test_helpers_take_urgent_requests_first_and_a_promoted_request_once(tmp_path, monkeypatch):
    order, gate = [], threading.Event()

    class Stub:
        def _raw_sync(self, entry):
            gate.wait(5)
            order.append(entry.name)

        def _failed(self, reason):
            raise AssertionError(reason)

    class Entry:
        def __init__(self, name, fd=None):
            self.name, self.taken, self.fd = name, 0, fd
    helpers = syncer._Helpers(Stub(), 1)
    try:
        helpers.submit([(Entry('busy'), 1)])  # the one helper is taken
        time.sleep(.05)
        a, b, c = Entry('a'), Entry('b'), Entry('c')
        helpers.submit([(a, 1), (b, 1)])
        # c asked urgent; b promoted while it waited, then b's next request (ticket 2) urgent too, all before
        # b's stale normal copy of ticket 1 comes up: that copy never runs after the newer one.
        helpers.submit([(c, 1), (b, 1), (b, 2)], True)
        gate.set()
        deadline = time.monotonic() + 5
        while len(order) < 5 and time.monotonic() < deadline:
            time.sleep(.01)
        time.sleep(.1)
        assert order == ['busy', 'c', 'b', 'b', 'a']  # urgent first; each of b's tickets synced once
    finally:
        helpers.close()
    path = tmp_path / 'stdout.bin'
    path.write_bytes(b'{"type":"stream_event"}\n{"type": "control_request", "request_id": "r"}\n')
    fd = os.open(path, os.O_RDONLY)
    try:
        entry, end = Entry('peek', fd), path.stat().st_size
        monkeypatch.setattr(syncer, 'URGENT_FIRST', False)
        assert syncer.Syncer._peek(None, entry, 0, end) is False  # switched off: no byte past a mark is read
        monkeypatch.setattr(syncer, 'URGENT_FIRST', True)
        assert syncer.Syncer._peek(None, entry, 24, end) is True
        assert syncer.Syncer._peek(None, entry, 0, 24) is False
    finally:
        os.close(fd)


def test_a_control_request_past_the_mark_waits_for_its_sync_and_its_file_goes_first(tmp_path, mode, monkeypatch):
    """Clarification 100: a control request planted past its file's durable mark is not answered before that file's
    sync covers it, and that file is synced ahead of the requests queued before it (one helper, held meanwhile)."""
    mode('group')
    monkeypatch.setattr(syncer, 'HELPERS', 1)
    gate, order, real = threading.Event(), [], syncer.Syncer._raw_sync

    def held(self, entry):
        order.append((entry.key, gate.is_set()))
        gate.wait(30)
        return real(self, entry)
    monkeypatch.setattr(syncer.Syncer, '_raw_sync', held)

    async def scenario():
        async with hosted(tmp_path) as host:
            gate.set()
            a, b, c = [await launch(host, tmp_path) for _ in range(3)]
            gate.clear()  # the one helper holds the next sync it takes; the rest queue behind it
            await send(b, 'deltas 40 100', done=False)
            await send(c, 'deltas 40 100', done=False)
            await until(lambda: any(not released for _, released in order) and host.syncer.helpers.queue)
            await send(a, 'stream 5 100', done=False)  # four deltas, then a hook callback: the planted request
            await until(lambda: len(asked(a)) == 1)
            rid, stdout = asked(a)[0]['request_id'], Path(a.record['run_dir']) / 'stdout.bin'
            await asyncio.sleep(.3)  # the sweep finds it in bytes past the mark while A's sync waits
            assert answers(a).get(rid) is None  # past its mark: not parsed, not answered
            assert a.process.stdout.mark < stdout.stat().st_size
            assert host.syncer.helpers.urgent  # A's request goes first
            gate.set()
            await until(lambda: answers(a).get(rid) == 1)
            released = [key for key, after in order if after]
            assert released and released[0] == str(stdout.relative_to(host.store.root)), released[:4]
            for session in (a, b, c):
                await until(lambda: indexed(host.store, session.sid) == written(session))
            assert host.syncer.health()['raw']['urgent_wait_ms']['count'] >= 1
    asyncio.run(scenario())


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
            'settled_age_seconds': None, 'last_subagent_cursor': None, 'tasks': {'a': [1, 2]}}

    def stored(record):
        store.session_cache = {'s': (json.loads(json.dumps(record)), json.dumps(record))}
    stored(base)
    assert records('s', {**base, 'last_native_cursor': 'i:2', 'last_activity_at': 2.0, 'settled_age_seconds': 3}) is False
    assert 's' in records.held                                          # volatile keys only: held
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


def test_a_record_flush_step_writes_at_most_its_limit_and_the_oldest_first():
    """Clarification 104 (B6): one flush step writes at most FLUSH_LIMIT held records, the oldest first; a step that
    stops there leaves due_left, so the next step comes at once; a record not yet due waits; a clean stop writes all."""
    batches = []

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

    class Session:
        def __init__(self, sid):
            self.record = {'native_uuid': sid}
    records, limit = syncer._Records(Store()), syncer.FLUSH_LIMIT
    sessions = {f's{n:03d}': Session(f's{n:03d}') for n in range(2 * limit + 5)}
    due = time.monotonic() - syncer.FLUSH_SECONDS
    for n, (sid, session) in enumerate(sessions.items()):
        records.held[sid] = (due + n * 1e-6, session.record)  # held in order of first hold, as hold() keeps them
    sessions['young'] = Session('young')
    records.hold('young', sessions['young'].record)           # held just now: not due
    names = sorted(sid for sid in sessions if sid != 'young')
    assert records.flush(sessions) == limit and records.due_left and batches[-1] == names[:limit]
    assert records.flush(sessions) == limit and records.due_left and batches[-1] == names[limit:2 * limit]
    assert records.flush(sessions) == 5 and not records.due_left and batches[-1] == names[2 * limit:]
    assert list(records.held) == ['young'] and records.flush(sessions) == 0 and not records.due_left
    assert records.flush(sessions, everything=True) == 1 and batches[-1] == ['young'] and not records.held
    view = records.view()
    assert (view['flushed'], view['flushes'], view['capped'], view['flush_limit']) == (2 * limit + 6, 4, 2, limit)


def test_the_record_is_written_when_it_changes_and_flushed_within_its_bound(tmp_path, mode, monkeypatch):
    mode('group')
    # The fixture's scale: its stream forces a real write at every fifth frame (a hook), so a held record is flushed
    # within 20 ms instead of the host's 250 ms.
    monkeypatch.setattr(syncer, 'FLUSH_SECONDS', .02)
    monkeypatch.setattr(syncer, 'FLUSH_STEP', .01)
    checks, flush = [], syncer._Records.flush

    def checked(self, sessions, everything=False):
        count = flush(self, sessions, everything)
        assert everything or count <= syncer.FLUSH_LIMIT  # one step writes at most its limit (clarification 104)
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
            assert view['held_writes'] > view['written'] / 2 and view['flushed'] > 0, view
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
            mid, _ = await send(session, 'stream 400 200', done=False)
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
    answers come; ``script K`` is a fixed turn that waits for each answer before it goes on; ``exit`` ends it."""
    import random
    session = run.parent.name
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

    def deltas(mid, count, rate):  # a stream with no control request in it
        rng = random.Random()
        for n in range(count):
            output(delta(rng, n))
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
                threading.Thread(target=deltas, args=(mid, int(words[1]), float(words[2])), daemon=True).start()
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
        sync.hold.set()
        sync.checkpoint_lock.acquire()
        while sync.in_cycle:
            time.sleep(.001)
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
