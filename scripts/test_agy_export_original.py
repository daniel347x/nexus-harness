"""Part 1 R4's export piece ([ap:NQ6Z23] §5.3, rev 13): ``export_original``, one execution's stored original, read-only
and paged, nothing derived. The pages concatenated are exactly the store's ``agy_records`` and ``agy_events`` rows of
that execution; a 2 MiB row travels as a page by itself; every page's ``cut`` is equal while nothing is written and
differs once a record is written between two pages; an unknown id answers None; the core path and a read-only
connection (the Reader worker's kind) answer the same bytes.
"""
import asyncio
import json
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_reads, reader
from claude_headless.antigravity import Runtime
from claude_headless.errors import error_code
from claude_headless.store import Store
from test_agy_read_purity import execution
from test_agy_runtime import publish_cards

MIB2 = 2 * 1024 * 1024


def fixture(root):
    """One execution with rows of every kind its store holds and events across two generations (one 2 MiB row of
    each), its card published (derived rows present, so their absence from the export is a check), and a second
    execution beside it."""
    store = Store(root)
    runtime = Runtime(SimpleNamespace(store=store))
    record = execution(generation=2, system_prompt='the whole prompt', native_session_id=str(uuid.uuid4()))
    sid = record['host_uuid']
    record['run_dir'] = str(root / 'native' / sid)
    store.agy_put('execution', sid, record)
    other = execution()
    other['run_dir'] = str(root / 'native' / other['host_uuid'])
    store.agy_put('execution', other['host_uuid'], other)
    publish_cards(runtime)  # derived rows (agy_cards, agy_backfill, agy_versions) exist: the export holds none
    for kind, key, body in (('receipt', str(uuid.uuid4()), {'written': True, 'original': 'hello'}),
                            ('receipt', str(uuid.uuid4()), {'written': True, 'original': 'r' * MIB2}),
                            ('result', 'result-1', {'state': 'delivered'}), ('hook', 'cb-1', {'state': 'emitted'}),
                            ('source', '1', {'offset': 10, 'reconciled': True}),
                            ('source', '2', {'offset': 20, 'reconciled': True}),
                            ('native', 'n-1', {'step_index': 1}), ('batch', 'b-1', {'results': ['result-1']})):
        store.agy_put(kind, sid, body, key)
    for generation in (1, 2):
        for n in range(3):
            store.agy_event(sid, generation, 'acp_frame', {'n': n, 'generation': generation})
    store.agy_event(sid, 2, 'acp_frame', {'pad': 'e' * MIB2})
    store.agy_event(other['host_uuid'], 1, 'acp_frame', {'other': True})
    return store, runtime, record


def pages(answer, eid, part, limit=None):
    found, after = [], None
    while True:
        params = {'execution_id': eid, 'part': part, **({'after': after} if after is not None else {}),
                  **({'limit': limit} if limit is not None else {})}
        page = answer(params)
        found.append(page)
        if not page['has_more']:
            assert page['next_after'] is None
            return found
        after = page['next_after']


def test_the_pages_are_the_stored_rows_exactly_and_nothing_derived(tmp_path):
    store, runtime, record = fixture(tmp_path / 'state')
    try:
        sid, eid, db = record['host_uuid'], record['execution_id'], store.db
        answer = lambda params: agy_reads.answer(db, 'export_original', **params)
        stored_records = [{'kind': kind, 'record_key': key, 'body': json.loads(body)} for kind, key, body in db.execute(
            'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=? ORDER BY kind, record_key', (sid,))]
        stored_events = [{'seq': seq, 'generation': generation, 'time': at, 'kind': kind, 'body': json.loads(body)}
                         for seq, generation, at, kind, body in db.execute(
                             'SELECT seq, generation, time, kind, body FROM agy_events WHERE host_uuid=? ORDER BY seq',
                             (sid,))]
        assert {row['kind'] for row in stored_records} >= {'execution', 'receipt', 'result', 'hook', 'source', 'native',
                                                          'batch'}
        assert {row['generation'] for row in stored_events} == {1, 2}
        for limit in (None, 1, 3):
            for part, stored in (('records', stored_records), ('events', stored_events)):
                found = pages(answer, eid, part, limit)
                rows = [row for page in found for row in page['rows']]
                assert rows == stored, (part, limit)  # exactly the store's rows, in order: no derived row
                assert all(len(page['rows']) <= (limit or 200) for page in found)
                assert len({json.dumps(page['cut'], sort_keys=True) for page in found}) == 1
                for page in found:
                    size = len(json.dumps({'ok': True, 'result': page}, ensure_ascii=False,
                                          separators=(',', ':')).encode())
                    assert size < 1024 * 1024 or len(page['rows']) == 1  # a 2 MiB row is a page by itself, whole
                assert any(len(json.dumps(row)) > MIB2 for row in rows)
                assert ('record' in found[0]) == (part == 'records')
                assert all('record' not in page for page in found[1:])
        first = answer({'execution_id': eid, 'part': 'records'})
        assert first['record'] == record and first['record']['system_prompt'] == 'the whole prompt'  # whole
        assert first['cut'] == {'records_version': db.execute('SELECT records_version FROM agy_versions WHERE '
                                                              'host_uuid=?', (sid,)).fetchone()[0],
                                'events_through': stored_events[-1]['seq']}
        assert answer({'execution_id': 'agy-' + str(uuid.uuid4()), 'part': 'records'}) is None
        for bad in ({'part': 'cards'}, {'part': 'events', 'after': 'x'}, {'part': 'records', 'after': 5}):
            with pytest.raises(ValueError):
                answer({'execution_id': eid, **bad})
        with pytest.raises(ValueError) as raised:
            answer({'execution_id': eid, 'part': 'events', 'limit': 201})
        assert error_code(raised.value) == 'limit_too_large'
    finally:
        store.db.close()


def test_a_record_written_between_two_pages_changes_the_cut(tmp_path):
    store, runtime, record = fixture(tmp_path / 'state')
    try:
        sid, eid = record['host_uuid'], record['execution_id']
        first = agy_reads.answer(store.db, 'export_original', execution_id=eid, part='records', limit=2)
        assert first['has_more']
        store.agy_put('receipt', sid, {'written': True, 'original': 'a later input'}, str(uuid.uuid4()))
        second = agy_reads.answer(store.db, 'export_original', execution_id=eid, part='records', limit=2,
                                  after=first['next_after'])
        assert second['cut']['records_version'] != first['cut']['records_version']
        store.agy_event(sid, 2, 'acp_frame', {'late': True})
        third = agy_reads.answer(store.db, 'export_original', execution_id=eid, part='events', limit=2)
        assert third['cut']['events_through'] > first['cut']['events_through']
    finally:
        store.db.close()


def test_the_core_path_and_a_read_only_connection_answer_alike(tmp_path):
    """The core answers it by Runtime.dispatch; a Reader worker's read-only connection by agy_reads.answer: one
    function, the same bytes (until R4's routing hands it to the Reader, the core answers it)."""
    root = tmp_path / 'state'
    store, runtime, record = fixture(root)
    eid, readonly = record['execution_id'], reader._connect(root)
    try:
        for part in ('records', 'events'):
            for limit in (None, 2):
                params = {'execution_id': eid, 'part': part, **({'limit': limit} if limit else {})}
                core = asyncio.run(runtime.dispatch('export_original', **params))
                readonly.execute('BEGIN')
                try:
                    other = agy_reads.answer(readonly, 'export_original', **params)
                finally:
                    readonly.execute('ROLLBACK')
                assert reader.reply_bytes({'ok': True, 'result': other}) == reader.reply_bytes(
                    {'ok': True, 'result': core})
        assert 'export_original' in runtime.health()['antigravity_operations']
    finally:
        readonly.close()
        store.db.close()
