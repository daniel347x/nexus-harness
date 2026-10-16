"""Durable row ownership, resumable pages, read contracts and failure envelopes (offline only)."""
import asyncio
import copy
import json
import os
import uuid

import pytest

from claude_headless.host import Host
from claude_headless.lexical import ReaderError
from claude_headless.rows import (MemoryRows, SqliteRows, RowsSource, RowProjector,
                                  project_through, backfill_rows_page)
from claude_headless.store import Store, private_dir
from test_claude_headless_host import auth, builder
from test_claude_rows import memory_index


def host_at(path):
    return Host(path / 'state', path / 'host.sock', builder, auth)


def close(host):
    host.store.db.close()
    os.close(host.host_lock)


def append(host, sid, value=None, *, kind='native_frame', detail=None, generation=1, frames=True):
    store = host.store
    with store.batch():
        raw = (json.dumps(value, ensure_ascii=False) + '\n').encode() if value is not None else None
        offset = None
        if raw is not None:
            private_dir(store.path(sid, generation, 'stdout').parent)
            offset = store.append_bytes(sid, generation, 'stdout', raw)
        return store.event(sid, generation, kind,
            detail if detail is not None else {'type': value['type']},
            'stdout' if raw is not None else None, offset, len(raw) if raw is not None else None,
            arrival_time=1800000000, _frame=raw if frames else None)


def assistant(n, *, scope=None, call=None):
    content = [{'type': 'text', 'text': f'answer {n}'}]
    if call:
        content.append({'type': 'tool_use', 'id': call, 'name': 'Read', 'input': {}})
    return {'type': 'assistant', 'uuid': str(n), 'parent_tool_use_id': scope,
            'message': {'role': 'assistant', 'content': content}}


def queue(store, sid, *, empty=False):
    with store.batch():
        if empty:
            for table in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
                store.db.execute(f'DELETE FROM {table} WHERE sid=?', (sid,))
        backend = SqliteRows(store, sid)
        backend.data['status'] = 'queued'
        backend.save()
    return backend


def view(store, sid):
    backend = SqliteRows(store, sid)
    return {
        'rows': [SqliteRows.decode(r[0], store, sid) for r in store.db.execute('SELECT body FROM rows WHERE sid=? ORDER BY ordinal', (sid,))],
        'parts': [tuple(r) for r in store.db.execute('SELECT origin,part,body FROM row_parts WHERE sid=? ORDER BY origin,part', (sid,))],
        'keys': [tuple(r) for r in store.db.execute('SELECT kind,k,body FROM row_keys WHERE sid=? ORDER BY kind,k', (sid,))],
        'diagnostics': [json.loads(r[0]) for r in store.db.execute("SELECT body FROM row_diagnostics WHERE sid=? ORDER BY json_extract(body,'$.revision')", (sid,))],
        'incidents': [json.loads(r[0]) for r in store.db.execute('SELECT body FROM row_incidents WHERE sid=? ORDER BY n', (sid,))],
        'watermark': backend.built_through, 'counts': backend.data['counts'],
        'maps': [backend.agent_tasks, backend.child_tasks, backend.agent_info]}


def drain(store, sid):
    backend = SqliteRows(store, sid)
    while backend.data['status'] != 'complete':
        backend = backfill_rows_page(store, sid, backend)
    return backend


def test_backfill_rederives_writer_sessions_and_interruption_resumes_exactly(tmp_path):
    host = host_at(tmp_path)
    try:
        sids = [str(uuid.uuid4()) for _ in range(3)]
        for n in range(540):
            for sid in sids:
                append(host, sid, assistant(n))
        expected = {sid: view(host.store, sid) for sid in sids}
        for sid in sids:
            queue(host.store, sid, empty=True)
            backend = backfill_rows_page(host.store, sid)
            assert backend.data['status'] == 'running' and sum(backend.data['counts'].values()) == 250
            # Throw away the driver, exactly the durable interruption boundary.
            backend = drain(host.store, sid)
            assert backend.data['status'] == 'complete'
            assert view(host.store, sid) == expected[sid]
            before = view(host.store, sid)
            backfill_rows_page(host.store, sid)  # a complete set is never projected
            assert view(host.store, sid) == before
    finally:
        close(host)


def test_stream_parts_append_once_without_growing_row_body_and_survive_reload(tmp_path):
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    def stream(value):
        return {'type': 'stream_event', 'event': value}
    try:
        append(host, sid, stream({'type': 'message_start', 'message': {'id': 'long'}}))
        append(host, sid, stream({'type': 'content_block_start', 'index': 0,
                                 'content_block': {'type': 'text', 'text': ''}}))
        for n in range(120):
            append(host, sid, stream({'type': 'content_block_delta', 'index': 0,
                                     'delta': {'type': 'text_delta', 'text': 'word '}}))
            if n == 0:
                size = host.store.db.execute('SELECT length(body) FROM rows').fetchone()[0]
        body = host.store.db.execute('SELECT body FROM rows').fetchone()[0]
        assert 'text_parts' not in json.loads(body)
        assert len(body) < size + 100  # counts grow, witness lists do not get rewritten
        assert host.store.db.execute('SELECT COUNT(*) FROM row_parts').fetchone()[0] == 120
        row = host.rows('cc-' + sid)['rows'][0]
        assert len(row['text_parts']) == 120 and row['prose_bytes'] == 600
        part_rows = [tuple(r) for r in host.store.db.execute('SELECT * FROM row_parts ORDER BY part')]
        append(host, sid, {'type': 'assistant', 'uuid': 'final',
            'message': {'id': 'long', 'role': 'assistant', 'content': [{'type': 'text', 'text': 'word ' * 120}]}})
        assert host.rows('cc-' + sid)['rows'][0]['text_parts'] == []
        assert [tuple(r) for r in host.store.db.execute('SELECT * FROM row_parts ORDER BY part')] == part_rows
    finally:
        close(host)


def test_rows_comparison_renders_stored_structure_without_replaying_projector(tmp_path, monkeypatch):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'transcription-pane'))
    import claude_live as live
    import claude_reader as reader
    from claude_rows_compare import stored_facade, session_dump, StoreClient
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    eid = 'cc-' + sid
    try:
        host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': eid, 'generation': 1,
                                       'owner': 'gone', 'state': 'exited', 'role': 'worker', 'cwd': str(tmp_path)})
        append(host, sid, assistant('main'))
        append(host, sid, assistant('child', scope='child'))
        history = reader.ClaudeReader([])
        history.host_turn_ledger = lambda *a, **k: None
        expected = session_dump(live.ClaudeFacade(history, StoreClient(host.store)), eid, 1)
        def forbidden(*args, **kwargs):
            raise AssertionError('stored source must not call replay/projector')
        monkeypatch.setattr(RowProjector, 'project', forbidden)
        monkeypatch.setattr(host.store, 'replay', forbidden)
        actual = session_dump(stored_facade(live, history, host.store), eid, 1)
        assert actual == expected
        queue(host.store, sid)
        with pytest.raises(ValueError, match='building'):
            session_dump(stored_facade(live, history, host.store), eid, 1)
    finally:
        close(host)


def test_three_way_policy_matches_rows_diagnostics_incidents_and_source_limit(tmp_path, monkeypatch):
    import claude_headless.rows as module
    monkeypatch.setattr(module, 'SOURCE_LIMIT', 700)
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    try:
        append(host, sid, assistant('first'))
        append(host, sid, kind='malformed_frame', detail={})
        append(host, sid, {'type': 'user', 'uuid': 'large', 'message': {'role': 'user', 'content': 'x' * 900}})
        append(host, sid, kind='incident', detail={'incident_id': 'fixture', 'category': 'silence'})
        append(host, sid, kind='protocol_attention', detail={})
        append(host, sid, kind='raw_reconciliation_gap', detail={})
        append(host, sid, {'type': 'stream_event', 'event': {'type': 'message_start', 'message': {'id': 'open'}}})
        append(host, sid, {'type': 'stream_event', 'event': {'type': 'content_block_start', 'index': 0,
                                                           'content_block': {'type': 'future'}}})
        append(host, sid, assistant('child', scope='child'))
        expected = view(host.store, sid)
        idx = memory_index()
        idx.execution = 'cc-' + sid
        assert project_through(RowsSource(host.store), sid, RowProjector(MemoryRows(idx)))
        memory_rows = copy.deepcopy(idx.rows)
        for row in memory_rows:
            row.pop('_summary_size', None)
            row['seq'] = sum(r['scope'] == row['scope'] and r['ordinal'] < row['ordinal'] for r in idx.rows)
        assert json.loads(json.dumps(memory_rows)) == json.loads(json.dumps(expected['rows']))
        assert idx.diagnostics == expected['diagnostics'] and idx.incidents == expected['incidents']
        assert 'source-limit' in [d['status'] for d in idx.diagnostics]
        queue(host.store, sid, empty=True)
        drain(host.store, sid)
        assert view(host.store, sid) == expected
    finally:
        close(host)


def test_backfill_yields_without_a_batch_and_streaming_queued_session_is_exactly_once(tmp_path, monkeypatch):
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    try:
        for n in range(530):
            append(host, sid, assistant(n))
        queue(host.store, sid, empty=True)
        real_sleep, observations = asyncio.sleep, []
        async def yielded(delay):
            assert host.store.depth == 0 and not host.store.db.in_transaction  # catches a batch across await
            state = SqliteRows(host.store, sid).data
            observations.append((state['status'], state['built_through']))
            if len(observations) == 1:
                before = view(host.store, sid)
                append(host, sid, assistant('while-queued'))
                assert view(host.store, sid) == before  # live writer does not project running/queued
                assert (await host.dispatch({'method': 'list', 'params': {}})) == []
            await real_sleep(0)
        monkeypatch.setattr(asyncio, 'sleep', yielded)
        asyncio.run(host.backfill_rows())
        assert len(observations) >= 3
        health = asyncio.run(host.dispatch({'method': 'health', 'params': {}}))
        assert health['row_schema'] == 1 and health['rows_backfill']['status'] == 'complete'
        assert health['rows_backfill']['remaining_sessions'] == 0
        actual = view(host.store, sid)
        assert len(actual['rows']) == 531 and [r['seq'] for r in actual['rows']] == list(range(531))
        assert actual['watermark'] == host.store.cursor(host.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (sid,)).fetchone()[0])
    finally:
        close(host)


def test_raw_read_failure_is_queued_named_unreadable_and_walk_continues(tmp_path):
    host = host_at(tmp_path)
    good, bad = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        append(host, good, assistant('good'))
        append(host, bad, assistant('bad'))  # newest first => bad session before good
        for sid in (bad, good):
            queue(host.store, sid, empty=True)
        host.store.path(bad, 1, 'stdout').unlink()  # scratch fixture only
        with pytest.raises(ReaderError) as live_error:
            with host.store.batch():
                backend = SqliteRows(host.store, bad)
                backend.data['status'] = 'complete'  # inject a failed first raw read into the live driver seam
                backend.save()
                host.append_rows(bad)
        assert live_error.value.code == 502 and live_error.value.status == 'read-failure'
        assert view(host.store, bad)['rows'] == [] and view(host.store, bad)['diagnostics'] == []
        with pytest.raises(ReaderError) as error:
            idx = memory_index()
            idx.execution = 'cc-' + bad
            project_through(RowsSource(host.store), bad, RowProjector(MemoryRows(idx)))
        assert error.value.code == 502 and error.value.status == 'read-failure'
        assert not idx.rows and not idx.diagnostics and idx.cursor is None
        asyncio.run(host.backfill_rows())
        assert SqliteRows(host.store, bad).data['status'] == 'queued'
        assert view(host.store, bad)['rows'] == []
        assert SqliteRows(host.store, good).data['status'] == 'complete'
        assert len(view(host.store, good)['rows']) == 1
        assert host.rows_health()['unreadable'] == ['cc-' + bad]
        assert host.rows_health()['remaining_sessions'] == 1
    finally:
        close(host)


def test_old_writer_growth_is_requeued_on_open_with_epoch_and_positions_preserved(tmp_path, capfd):
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    try:
        append(host, sid, assistant('before'))
        epoch = SqliteRows(host.store, sid).data['epoch']
        host.store.rows_writer = None  # the older host does not know about rows
        append(host, sid, assistant('old-writer'))
        root = host.store.root
        close(host)
        capfd.readouterr()
        store = Store(root)
        try:
            assert SqliteRows(store, sid).data['status'] == 'queued'
            assert SqliteRows(store, sid).data['epoch'] == epoch
            drain(store, sid)
            assert [r['seq'] for r in view(store, sid)['rows']] == [0, 1]
            assert SqliteRows(store, sid).data['epoch'] == epoch
            resumed = view(store, sid)
            queue(store, sid, empty=True)
            drain(store, sid)
            assert view(store, sid) == resumed  # continuation equals an uninterrupted full derivation
            assert store.db.execute("SELECT value FROM meta WHERE key='migration_rows'").fetchone()
        finally:
            store.db.close()
        capfd.readouterr()
        store = Store(root)
        assert SqliteRows(store, sid).data['status'] == 'complete'
        assert capfd.readouterr().err == ''
        store.db.close()
    except BaseException:
        # The normal close occurred before reopen; do not double-close its connection/lock.
        raise


def test_agent_window_cross_scope_paging_exclusive_edges_tail_and_single_scope(tmp_path):
    host = host_at(tmp_path)
    sid = str(uuid.uuid4())
    eid = 'cc-' + sid
    try:
        for n in range(605):
            append(host, sid, assistant(n, scope='A' if n % 2 else 'B'))
        append(host, sid, assistant('main'))
        expected = list(range(1, 604))
        values, low = [], 0
        while True:
            page = host.rows(eid, agent_window=[low, 604], limit=500)
            assert page['next_from_seq'] is None
            values.extend(page['rows'])
            assert all({'scope', 'seq', 'ordinal'} <= r.keys() for r in page['rows'])
            if not page['has_more']:
                break
            low = page['next_after_ordinal']
        assert [r['ordinal'] for r in values] == expected
        assert len({(r['scope'], r['seq']) for r in values}) == len(expected)
        tail = host.rows(eid, agent_window=[603, None])
        assert [r['ordinal'] for r in tail['rows']] == [604]
        single = host.rows(eid, scope='agent:A', agent_window=[-1, None], limit=500)
        assert all(r['scope'] == 'agent:A' and r['ordinal'] % 2 for r in single['rows'])
        with pytest.raises(ValueError, match='never main'):
            host.rows(eid, scope='main', agent_window=[-1, None])
        plan = ' '.join(str(tuple(r)) for r in host.store.db.execute(
            "EXPLAIN QUERY PLAN SELECT body FROM rows WHERE sid=? AND scope LIKE 'agent:%' AND ordinal>? AND ordinal<? ORDER BY ordinal LIMIT 501",
            (sid, -1, 604)))
        assert 'rows_by_ordinal' in plan
    finally:
        close(host)


def test_read_shapes_changes_tie_group_incident_pages_and_stored_session(tmp_path):
    host = host_at(tmp_path)
    sid, eid = str(uuid.uuid4()), None
    eid = 'cc-' + sid
    try:
        for n in range(3):
            append(host, sid, assistant(n, call='shared'))
        append(host, sid, {'type': 'user', 'uuid': 'result-carrier', 'message': {'role': 'user', 'content': [
            {'type': 'tool_result', 'tool_use_id': 'shared', 'content': 'result'}]}})
        changed = host.store.db.execute('SELECT MAX(seq) FROM events').fetchone()[0]
        rows, point = [], [changed, -1]
        while True:
            page = host.rows_changed(eid, since_changed=point[0], after_seq=point[1], limit=2)
            rows.extend(page['rows'])
            if not page['has_more']:
                break
            point = page['next']
        assert [r['seq'] for r in rows] == [0, 1, 2, 3]
        for n in range(105):
            append(host, sid, kind='incident', detail={'incident_id': str(n), 'category': 'fixture'})
        for _ in range(3):
            append(host, sid, kind='protocol_attention', detail={})
        newest = host.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        before = view(host.store, sid)
        trace = []
        host.store.db.set_trace_callback(trace.append)
        page = host.rows(eid, from_seq=1, limit=2)
        assert [r['seq'] for r in page['rows']] == [1, 2] and page['next_from_seq'] == 3
        assert page['incident_count'] == 105 and len(page['incidents']) == 100
        assert len(host.rows(eid, incident_offset=100)['incidents']) == 5
        assert [r['seq'] for r in host.rows(eid, limit=2)['rows']] == [2, 3]  # tail default
        assert host.rows(eid, by_origin=page['rows'][0]['origin'])['rows'] == [page['rows'][0]]
        diag = host.row_diagnostics(eid, limit=2)
        assert len(diag['diagnostics']) == 2 and diag['has_more'] and diag['next_offset'] == 2
        assert len(host.row_diagnostics(eid, offset=2)['diagnostics']) == 1
        for method in ('rows', 'rows_changed', 'row_witnesses', 'row_diagnostics'):
            response = asyncio.run(host.dispatch({'method': method, 'params': {'execution_id': eid}}))
            assert response['as_of'] == newest and response['built_through'] == newest
            assert response['epoch'].startswith('rows-') and response['status'] == 'complete'
        assert host.row_witnesses(eid)['witnesses']
        assert not any(sql.startswith(('INSERT', 'UPDATE', 'DELETE', 'COMMIT')) for sql in trace)
        assert view(host.store, sid) == before
        # No NativeSession is resident: the exact same stored tables answer after eviction/exit.
        assert sid not in host.sessions and host.rows(eid, from_seq=1, limit=2) == page
    finally:
        close(host)


def test_backfill_serves_list_state_and_send_between_pages(tmp_path, monkeypatch):
    from test_claude_storage import _fed_session
    async def scenario():
        host, session, process, stdout = await _fed_session(tmp_path)
        try:
            for n in range(530):
                append(host, session.sid, assistant(n))
            queue(host.store, session.sid, empty=True)
            real_sleep, sent = asyncio.sleep, []
            async def yielded(delay):
                assert not host.store.depth and not host.store.db.in_transaction
                if not sent:
                    assert (await host.dispatch({'method': 'state', 'params': {'execution_id': session.record['execution_id']}}))['state'] == 'ready'
                    assert len(await host.dispatch({'method': 'list', 'params': {}})) == 1
                    receipt = await host.dispatch({'method': 'send', 'params': {
                        'execution_id': session.record['execution_id'], 'generation': 1,
                        'mid': str(uuid.uuid4()), 'submitted': 'during backfill', 'original': 'during backfill'}})
                    assert receipt['status'] == 'accepted' and receipt['durable']
                    sent.append(receipt)
                await real_sleep(0)
            monkeypatch.setattr(asyncio, 'sleep', yielded)
            await host.backfill_rows()
            assert len(sent) == 1 and SqliteRows(host.store, session.sid).data['status'] == 'complete'
            assert len(view(host.store, session.sid)['rows']) == 530
        finally:
            process.stdout.feed_eof()
            await stdout
            close(host)
    asyncio.run(scenario())


def test_migration_only_seeds_existing_logs_and_second_open_is_write_free(tmp_path, capfd):
    root = tmp_path / 'old-store'
    store = Store(root)
    sids = [str(uuid.uuid4()) for _ in range(2)]
    for sid in sids:
        for _ in range(3):
            store.event(sid, 1, 'ignored')
    for table in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
        store.db.execute(f'DROP TABLE {table}')
    store.db.execute("DELETE FROM meta WHERE key IN ('row_schema','migration_rows')")
    store.db.commit()
    store.db.close()
    capfd.readouterr()
    store = Store(root)
    assert 'rows migration' in capfd.readouterr().err
    assert store.db.execute('SELECT COUNT(*) FROM rows').fetchone()[0] == 0
    assert all(SqliteRows(store, sid).data['status'] == 'queued' for sid in sids)
    record = store.db.execute("SELECT value FROM meta WHERE key='migration_rows'").fetchone()[0]
    assert json.loads(record)['queued_sessions'] == 2
    store.db.close()
    store = Store(root)
    assert capfd.readouterr().err == ''
    assert store.db.execute("SELECT value FROM meta WHERE key='migration_rows'").fetchone()[0] == record
    store.db.close()


def test_backfill_chooses_live_sessions_before_newer_ended_logs(tmp_path, monkeypatch):
    import claude_headless.host as module
    host = host_at(tmp_path)
    live, ended = str(uuid.uuid4()), str(uuid.uuid4())
    try:
        append(host, live, assistant('older-live'))
        append(host, ended, assistant('newer-ended'))
        for sid in (live, ended):
            queue(host.store, sid, empty=True)
        host.sessions[live] = object()  # ordering only; no NativeSession/process is started
        actual, real = [], module.backfill_rows_page
        def page(store, sid, backend=None):
            actual.append(sid)
            return real(store, sid, backend)
        monkeypatch.setattr(module, 'backfill_rows_page', page)
        asyncio.run(host.backfill_rows())
        assert actual == [live, ended]
    finally:
        close(host)


@pytest.mark.parametrize('residency', ['live', 'evicted', 'ended'])
def test_every_append_path_advances_to_newest_for_all_residencies(tmp_path, residency):
    from test_claude_storage import _fed_session, _read, _line
    async def scenario():
        host, session, process, stdout = await _fed_session(tmp_path)
        stderr = asyncio.create_task(session.stderr())
        writer = asyncio.create_task(session.writer())
        session.lock_fd = os.open('/dev/null', os.O_RDONLY)
        session.tasks = [writer, stdout, stderr]
        sid = session.sid
        if residency != 'live':
            del host.sessions[sid]
            session.record.update(owner='gone', state='exited')
        def current():
            newest = host.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (sid,)).fetchone()[0]
            assert SqliteRows(host.store, sid).data['built_through'] == newest
        try:
            await _read(process, _line(assistant('stdout')))
            current()
            process.stderr.feed_data(b'fixture stderr')
            while process.stderr._buffer:
                await asyncio.sleep(0)
            current()
            session.enqueue(b'{}\n', 'control', {'request_id': 'fixture'})
            while session.writes.qsize():
                await asyncio.sleep(0)
            current()  # stdin intent and the writer's stdin_written evidence
            host.supervisor.incident(session.record, 'fixture')
            current()
            host.store.append_bytes(sid, 1, 'stderr', b'unindexed retained bytes')
            assert host.index_raw_gaps(session.record)
            current()
            # Every control/collection/input-close/launch/reconnect append is one of these two funnels.
            for kind in ('control_authority', 'control_applied', 'collection_readback_requested',
                         'input_close_authorized', 'launch_intent', 'conversation_reconnected'):
                (session.event(kind) if kind.startswith(('control', 'collection', 'input'))
                 else host.store.event(sid, 1, kind))
                current()
            process.stdout.feed_eof()
            process.stderr.feed_eof()
            await asyncio.gather(stdout, stderr)
            current()
            live_rows = host.rows('cc-' + sid)['rows']
            process.returncode = 0
            await session.exited()  # actual process_exit + process_drains_settled journaling
            current()
            assert host.rows('cc-' + sid)['rows'] == live_rows
            before = host.rows('cc-' + sid)
            host.sessions.pop(sid, None)
            assert host.rows('cc-' + sid) == before
        finally:
            process.stdout.feed_eof()
            process.stderr.feed_eof()
            session.writes.put_nowait(None)
            await asyncio.gather(stdout, stderr, writer)
            close(host)
    asyncio.run(scenario())
