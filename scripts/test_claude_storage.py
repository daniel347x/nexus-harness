"""Host unit 2 (audit [ap:GEHGQK] Group B): one store transaction per native read with the raw bytes fsynced first,
result copies in their own rows, ended sessions released from memory, and every live process checked each collection
pass. Real Store/NativeSession code; a fake process only where the test must choose the read boundaries."""
import asyncio
import json
import os
import sqlite3
import uuid

import pytest

import oc_claude
from claude_headless.host import Host, NativeSession
from claude_headless.store import Store, private_dir
from test_claude_headless_host import auth, builder, until
from test_claude_headless_supervision import cleanup, setup


class _Stdin:
    def write(self, data):
        self.data = getattr(self, 'data', b'') + data

    async def drain(self):
        pass

    def close(self):
        pass

    async def wait_closed(self):
        pass


class _Process:
    """A process whose stdout delivers exactly the reads a test feeds it."""
    def __init__(self):
        self.stdout, self.stderr = asyncio.StreamReader(limit=2 ** 30), asyncio.StreamReader()
        self.stdin, self.returncode, self.pid = _Stdin(), None, os.getpid()


def _line(event):
    return (json.dumps(event) + '\n').encode()


async def _fed_session(tmp_path):
    host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
    sid = str(uuid.uuid4())
    record = {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1, 'role': 'worker', 'state': 'ready',
              'owner': 'host', 'pending_message_uuids': [], 'pending_control_requests': [],
              'pending_native_requests': {}, 'pending_escalations': [], 'launch': {'argv': ['claude'] * 50}}
    private_dir(host.store.root / sid / 'g000001')
    host.store.put('sessions', sid, record)
    process = _Process()
    session = NativeSession(host, record, process, -1)
    host.sessions[sid] = session
    task = asyncio.create_task(session.stdout())
    await asyncio.sleep(0)
    return host, session, process, task


async def _read(process, data):
    """Deliver one stdout read and let the drain take it whole."""
    process.stdout.feed_data(data)
    while process.stdout._buffer:  # noqa: SLF001 - the fixture waits until the reader took this read
        await asyncio.sleep(0)
    await asyncio.sleep(0)


def _stream_frames(n):
    return [_line({'type': 'stream_event', 'uuid': str(uuid.uuid4()), 'parent_tool_use_id': None,
                   'event': {'type': 'content_block_delta', 'index': 0,
                             'delta': {'type': 'text_delta', 'text': f'word {i} '}}}) for i in range(n)]


def test_one_read_is_one_transaction_after_its_raw_bytes_are_fsynced(tmp_path, monkeypatch):
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        trace, order = [], []
        host.store.db.set_trace_callback(trace.append)
        real_append = host.store.append_bytes
        def append(*args):
            offset = real_append(*args)
            order.append(('raw fsynced', len(trace)))
            return offset
        monkeypatch.setattr(host.store, 'append_bytes', append)
        try:
            frames = _stream_frames(12)
            await _read(process, b''.join(frames))
            commits = [i for i, sql in enumerate(trace) if sql == 'COMMIT']
            assert len(commits) == 1
            assert len([sql for sql in trace if sql.startswith('INSERT INTO sessions')]) == 1
            assert len(order) == 1 and order[0][1] < commits[0]
            assert host.store.db.execute(
                "SELECT end FROM stream_ends WHERE sid=? AND generation=1 AND stream='stdout'",
                (session.sid,)).fetchone()[0] == sum(map(len, frames))
            assert host.store.get('sessions', session.sid)['last_activity_at'] == session.record['last_activity_at']
            trace.clear()
            tail = _stream_frames(1)[0]
            await _read(process, tail[:10])
            await _read(process, tail[10:])
            assert trace.count('COMMIT') == 2
            assert host.store.db.execute(
                "SELECT end FROM stream_ends WHERE sid=? AND generation=1 AND stream='stdout'",
                (session.sid,)).fetchone()[0] == sum(map(len, frames)) + len(tail)
        finally:
            process.stdout.feed_eof()
            await task
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_a_failure_inside_a_read_rolls_back_its_direct_control_projection(tmp_path, monkeypatch):
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        try:
            initial = b''.join(_stream_frames(2))
            await _read(process, initial)
            frame, seen = session.frame, []
            def failing(data, *args, **kwargs):
                if len(seen) == 2:
                    raise sqlite3.OperationalError('disk I/O error (fixture)')
                frame(data, *args, **kwargs)
                seen.append(session.frame_ref['cursor'])
            monkeypatch.setattr(session, 'frame', failing)
            frames = b''.join(_stream_frames(4))
            await _read(process, frames)
            monkeypatch.setattr(session, 'frame', frame)
            assert session.infrastructure_error == 'OperationalError' and session.stdout_broken
            assert host.store.db.execute(
                "SELECT end FROM stream_ends WHERE sid=? AND generation=1 AND stream='stdout'",
                (session.sid,)).fetchone()[0] == len(initial)
            assert host.store.path(session.sid, 1, 'stdout').read_bytes() == initial + frames
            gap = session.clear_infrastructure_error('storage works again (fixture)')
            assert gap['raw_gaps'] == [{'stream': 'stdout', 'offset': len(initial), 'length': len(frames)}]
            tail = _stream_frames(1)[0]
            await _read(process, tail)
            assert host.store.db.execute(
                "SELECT end FROM stream_ends WHERE sid=? AND generation=1 AND stream='stdout'",
                (session.sid,)).fetchone()[0] == len(initial + frames + tail)
            assert session.frame_ref['cursor'] not in seen
        finally:
            process.stdout.feed_eof()
            await task
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_after_a_rolled_back_read_memory_matches_the_store_again(tmp_path, monkeypatch):
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        try:
            mid = str(uuid.uuid4())
            host.store.put('receipts', session.sid, {'message_uuid': mid, 'submitted': 'x', 'original': 'x',
                'status': 'acknowledged', 'completed': False, 'results': []}, mid)
            session.pending.add(mid)
            session.update(pending_message_uuids=[mid])
            frame = session.frame
            def failing(data, *args, **kwargs):
                if data is not None and b'fixture_unknown' in data:
                    raise sqlite3.OperationalError('disk I/O error (fixture)')
                return frame(data, *args, **kwargs)
            monkeypatch.setattr(session, 'frame', failing)
            await _read(process, b''.join([
                _line({'type': 'result', 'uuid': 'r', 'subtype': 'success', 'is_error': False,
                       'user_message_uuid': mid, 'result': 'answered'}),
                _line({'type': 'system', 'subtype': 'init', 'apiKeySource': 'ANTHROPIC_API_KEY'}),
                _line({'type': 'system', 'subtype': 'fixture_unknown'})]))
            assert session.infrastructure_error == 'OperationalError'
            assert mid in session.pending and session.record['pending_message_uuids'] == [mid]
            assert not session.record.get('financial_route_attention') and not session.record.get('last_result_cursor')
            assert not host.store.get('receipts', session.sid, mid)['completed']
            assert not host.store.db.execute('SELECT 1 FROM results WHERE sid=?', (session.sid,)).fetchone()
            for key in session.record['pending_escalations']:
                assert host.store.incident(session.sid, key)['category'] == 'infrastructure_error'
        finally:
            process.stdout.feed_eof()
            await task
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_batch_reads_see_their_own_deferred_record_and_nest(tmp_path):
    store = Store(tmp_path / 'state')
    record = {'native_uuid': 's', 'n': 1}
    store.put('sessions', 's', record)
    with store.batch():
        record['n'] = 2
        store.put('sessions', 's', record)
        with store.batch():
            record['n'] = 3
            store.put('sessions', 's', record)
            assert store.get('sessions', 's')['n'] == 3 and store.sessions()[0]['n'] == 3
        # Written once, at the outermost commit: the row itself still holds the value before the batch.
        assert json.loads(store.db.execute("SELECT record FROM sessions WHERE sid='s'").fetchone()[0])['n'] == 1
    assert json.loads(store.db.execute("SELECT record FROM sessions WHERE sid='s'").fetchone()[0])['n'] == 3
    with pytest.raises(RuntimeError):
        with store.batch():
            store.put('sessions', 's', {'native_uuid': 's', 'n': 4})
            raise RuntimeError('fixture')
    assert store.get('sessions', 's')['n'] == 3
    store.db.close()


def test_result_copies_are_rows_of_their_own_and_duplicates_are_still_caught(tmp_path):
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        try:
            wake = _line({'type': 'result', 'uuid': 'wake-1', 'subtype': 'success', 'is_error': False,
                          'origin': {'kind': 'task-notification'}, 'result': 'the worker is done.'})
            await _read(process, wake)
            await _read(process, wake)  # the same native result again, caught by the result identity
            assert 'synthetic_results' not in session.record and 'result_identities' not in session.record
            assert 'synthetic_results' not in host.store.get('sessions', session.sid)
            state = await host.dispatch({'method': 'state', 'params': {'execution_id': session.record['execution_id']}})
            assert state['last_synthetic_result']['result'] == 'the worker is done.'
            assert state['last_synthetic_result']['category'] == 'turn_receipt'  # classified before it was written
            assert oc_claude._wake_result(state)['result'] == 'the worker is done.'
            listed = await host.dispatch({'method': 'list', 'params': {}})
            assert 'last_synthetic_result' not in listed[0]  # `state` answers it; list rows stay lean
        finally:
            process.stdout.feed_eof()
            await task
            host.store.db.close()
    asyncio.run(scenario())


def test_old_records_are_migrated_once_on_open(tmp_path, capfd):
    root = tmp_path / 'state'
    store = Store(root)
    sid = str(uuid.uuid4())
    legacy = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'last_result_cursor': f'{store.identity}:9',
              'result_identities': ['a' * 64, 'b' * 64],
              'synthetic_results': [{'cursor': f'{store.identity}:5', 'result': 'older'},
                                    {'cursor': f'{store.identity}:9', 'result': 'newest wake-up'}]}
    store.put('sessions', sid, legacy)
    store.put('sessions', 'unreadable', {'native_uuid': 'unreadable'})
    store.db.execute("UPDATE sessions SET record='{not json' || '\"result_identities\"' WHERE sid='unreadable'")
    store.db.execute("DELETE FROM meta WHERE key='migration_unit2_scanned'")  # a pre-line-E store: the scan has not run
    store.db.commit()
    store.db.close()
    capfd.readouterr()
    reopened = Store(root)
    log = capfd.readouterr().err
    assert 'one-time migration' in log and '"result_copies_moved_from_records": 1' in log
    record = reopened.get('sessions', sid)
    assert 'result_identities' not in record and 'synthetic_results' not in record
    assert reopened.result_seen(sid, 'a' * 64) and reopened.result_seen(sid, 'b' * 64)
    assert reopened.last_background_result(sid)['result'] == 'newest wake-up'
    assert oc_claude._wake_result({**record, 'last_synthetic_result': reopened.last_background_result(sid)})
    assert json.loads(reopened.db.execute("SELECT value FROM meta WHERE key='migration_unit2'").fetchone()[0])
    reopened.db.close()
    capfd.readouterr()
    Store(root).db.close()
    assert 'one-time migration' not in capfd.readouterr().err  # a second open finds nothing to do


def test_an_ended_session_is_released_and_everything_reads_its_stored_record(tmp_path):
    async def scenario():
        host, session, clock = await setup(tmp_path, role='worker')
        try:
            eid, sid = session.record['execution_id'], session.sid
            mid = str(uuid.uuid4())
            await session.send(mid, 'hello', 'hello')
            await until(lambda: host.store.get('receipts', sid, mid)['completed'])
            await host.dispatch({'method': 'close_input', 'params': {'execution_id': eid, 'generation': 1}})
            await until(lambda: session.record.get('owner') == 'gone')
            assert sid not in host.sessions
            state = await host.dispatch({'method': 'state', 'params': {'execution_id': eid}})
            assert state['owner'] == 'gone' and state['state'] == 'exited' and state['generation'] == 1
            assert eid in [r['execution_id'] for r in await host.dispatch({'method': 'list', 'params': {}})]
            assert (await host.dispatch({'method': 'receipt', 'params': {'execution_id': eid,
                                                                         'message_uuid': mid}}))['completed']
            released = await host.dispatch({'method': 'release_input', 'params': {'execution_id': eid,
                                                                                  'disposition': 'fixture'}})
            assert released['released'] == [] and released['completed'] == []  # nothing unfinished to release
            # An interrupt receipt of an ended session is settled from its stored records.
            rid = str(uuid.uuid4())
            host.store.put('controls', sid, {'request_id': rid, 'operation_class': 'interrupt',
                                             'pending_message_uuids': [mid], 'settlement': {'settled': False}}, rid)
            receipt = await host.dispatch({'method': 'control_receipt', 'params': {'execution_id': eid,
                                                                                   'request_id': rid}})
            assert receipt['settlement']['settled'] is True
            # A follow-up on the stopped seat resumes the same conversation from the stored record.
            row = await host.dispatch({'method': 'resume', 'params': {'execution_id': eid}})
            assert row['generation'] == 2 and host.sessions[sid].generation == 2
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def _assistant_frames():
    return [_line({'type': 'stream_event', 'event': event}) for event in [
        {'type': 'message_start', 'message': {'id': 'message'}},
        {'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}},
        {'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'hello'}}]]



def test_every_startup_event_read_uses_one_sid_index_range_or_the_event_primary_key(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    sid = str(uuid.uuid4())
    store = Store(root)
    private_dir(root / sid / 'g000001')
    store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1})
    store.append_bytes(sid, 1, 'stdout', b'abc')
    # The startup transfer already settled this checkpoint; a settled start needs no event re-derivation.
    store.db.commit()
    store.db.close()
    connect = sqlite3.connect
    trace = []
    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(trace.append)
        return db
    monkeypatch.setattr(sqlite3, 'connect', traced)
    for start in (1, 2):
        trace.clear()
        host = Host(root, tmp_path / 'host.sock', builder, auth)
        host.store.db.set_trace_callback(None)
        try:
            reads = [sql for sql in trace if sql.lstrip().upper().startswith('SELECT') and 'FROM events' in sql]
            # Direct control facts replaced startup event scans: neither start reads event history at all.
            assert reads == []
            stream_reads = [sql for sql in trace if sql.startswith('SELECT end FROM stream_ends')]
            # The first start walks the ownerless record; proved gone, it is finished and skipped from then on.
            assert len(stream_reads) == (3 if start == 1 else 0)
            assert host.startup['finished_skipped'] == start - 1
            for sql in stream_reads:
                plan = ' '.join(row[3] for row in host.store.db.execute('EXPLAIN QUERY PLAN ' + sql))
                assert 'sqlite_autoindex_stream_ends_1 (sid=? AND generation=? AND stream=?)' in plan, plan
        finally:
            host.store.db.close()
            os.close(host.host_lock)
