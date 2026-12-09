"""Native Store fixtures only: the shared reducer, archival lifecycle and explicit trim exemption."""
import copy
import json
from types import SimpleNamespace

import pytest

import history_trim as t
import oc_history as h
from claude_headless import agy_reads
from claude_headless.antigravity import Runtime
from claude_headless.store import Store
from test_agy_feed import execution
from test_agy_manager import _native
from test_oc_history import FakeSources, FakeTelemetry, body, isolated_settings  # noqa: F401
from test_agy_runtime import stored


@pytest.fixture
def native(tmp_path):
    store = Store(tmp_path / 'native-store')
    record = execution(role='Manager')
    record.update(first_launched_at=1796526000.0, recency=1796527800.0,
                  labels={'manager_session': '365', 'title': 'Manager-Session-365'}, program=None,
                  run_dir=str(tmp_path / 'native-run'))
    sid = record['host_uuid']
    store.agy_put('execution', sid, record)
    runtime = Runtime(SimpleNamespace(store=store))
    calls = []

    def call(method, **params):
        assert method == 'antigravity'
        operation = params.pop('operation')
        calls.append(operation)
        if operation == 'receipt':
            return store.agy_get('receipt', sid, params['message_uuid'])
        assert operation in ('events', 'inputs', 'select', 'changes')
        if operation in ('select', 'changes'):
            return stored(runtime, operation, **params)  # part 1 R2: stored reads, once the publisher has run
        return agy_reads.answer(store.db, operation, **params)  # part 1 R3: the range reads

    yield SimpleNamespace(store=store, record=record, runtime=runtime, call=call, calls=calls)
    store.db.close()


def populate(n):
    _native(n.store, n.record, 0, '<USER_REQUEST>\nKeep these exact four human words.\n</USER_REQUEST>\nMetadata',
            kind='USER_INPUT', source='USER_EXPLICIT')
    _native(n.store, n.record, 1, 'A Manager answer with exact prose.')
    for step, kind, source in ((2, 'USER_INPUT', 'SYSTEM_SDK'), (3, 'SYSTEM_MESSAGE', 'SYSTEM'),
                               (4, 'GENERIC', 'MODEL'), (5, 'THINKING', 'MODEL'),
                               (6, 'FUTURE_KIND', 'USER_EXPLICIT')):
        _native(n.store, n.record, step, 'BEGIN TOOL RESULT DATA\nPlausible human words are still injected.',
                kind=kind, source=source)
    _native(n.store, n.record, 7, 'A Manager answer with exact prose.')


def test_shared_reducer_uses_native_classification_ids_clocks_and_resume_prefix(native):
    populate(native)
    r = h.reduce_antigravity(native.call, native.record['execution_id'], record=native.record, page_size=2)
    assert [t['role'] for t in r.turns] == ['user', 'assistant', 'assistant']
    assert r.turns[0]['text'] == 'Keep these exact four human words.'
    assert r.turns[0]['ts'] == 1796527800000
    assert r.turns[1]['id'] != r.turns[2]['id']
    assert h.valid_turns(r.turns)
    assert 'BEGIN TOOL RESULT DATA' not in h.compact(r.turns)
    assert all(op in ('events', 'inputs') for op in native.calls)
    native.record['generation'] = 2
    native.store.agy_put('execution', native.record['host_uuid'], native.record)
    _native(native.store, native.record, 0, 'A copied prompt cannot rewrite the original.',
            generation=2, kind='USER_INPUT', source='USER_EXPLICIT')
    _native(native.store, native.record, 8, 'A later genuine request has exact words.',
            generation=2, kind='USER_INPUT', source='USER_EXPLICIT')
    resumed = h.reduce_antigravity(native.call, native.record['execution_id'], record=native.record, page_size=2)
    assert resumed.turns[:3] == r.turns
    assert resumed.turns[-1]['id'] not in {t['id'] for t in r.turns}
    assert h._older_capture(r.witness, resumed.witness)
    assert not h._older_capture(resumed.witness, r.witness)


def test_stamped_automated_explicit_input_never_becomes_dan(native):
    text = 'An automated opener with otherwise ordinary words.'
    _native(native.store, native.record, 0, text, kind='USER_INPUT', source='USER_EXPLICIT')
    mid = '11111111-1111-4111-8111-111111111111'
    native.store.agy_put('receipt', native.record['host_uuid'], {
        'message_uuid': mid, 'generation': 1, 'consumed': True, 'consumption_step': 0,
        'accepted_at': 1, 'stamp': {'sender_kind': 'script', 'sender': 'launcher'}}, mid)
    reduced = h.reduce_antigravity(native.call, native.record['execution_id'], record=native.record)
    assert reduced.turns[0]['origin'] == 'synthetic'
    from memory.l1_history import classify_turn
    assert classify_turn(reduced.turns[0]).kind == 'drop'
    earlier = json.loads(reduced.witness)
    earlier['automation'] = []
    assert h._older_capture(h.compact(earlier), reduced.witness)
    assert not h._older_capture(reduced.witness, h.compact(earlier))


class NativeSources(FakeSources):
    def __init__(self, root, native):
        super().__init__(root)
        self.native = native

    def antigravity_list(self, role=None):
        return [copy.deepcopy(self.native.record)]

    def antigravity_reduce(self, record):
        return h.reduce_antigravity(self.native.call, record['execution_id'], record=record, page_size=2)


def test_archive_verify_export_rebuild_and_overlap_use_one_native_witness(native, tmp_path):
    populate(native)
    settings = h.oc_history_settings.load()
    sources = NativeSources(tmp_path / 'projects', native)
    con = h.open_archive(settings.archive_path)
    try:
        first = h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        key = 'antigravity:' + native.record['execution_id']
        assert first['written'] == [key] and not first['failures']
        row = dict(con.execute('SELECT * FROM sessions WHERE key=?', (key,)).fetchone())
        assert row['backend'] == 'antigravity' and row['role'] == 'Manager'
        assert row['unit_key'] == 'session:' + key and row['manager_session'] == '365'
        old = sources.antigravity_reduce(native.record)
        assert body(con, key) == old.turns
        assert h.export_archive(con, settings)['exported']
        assert h.verified(key, con=con, settings=settings, sources=sources)[0]
        same = h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        assert same['unchanged'] == 1 and not same['written']
        _native(native.store, native.record, 8, 'A later exact native answer.')
        changed = h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        assert changed['written'] == [key]
        assert h.write_session(con, h.antigravity_session(native.record), old, ledger={}, unit_telemetry=None,
                               settings=settings) is False
        h.export_archive(con, settings)
        target = tmp_path / 'rebuilt.sqlite3'
        h.rebuild(settings.export_dir, target)
        rebuilt = h.open_archive(target, readonly=True)
        try:
            assert body(rebuilt, key) == body(con, key)
            assert dict(rebuilt.execute('SELECT key,backend,witness FROM sessions').fetchone()) == dict(
                con.execute('SELECT key,backend,witness FROM sessions').fetchone())
        finally:
            rebuilt.close()
    finally:
        con.close()


def test_native_rows_are_explicitly_exempt_from_every_trim(native, tmp_path):
    """Without closed-with-proof / export_original / forget_neon, Neon rows stay held under R3 and write_originals keeps live."""
    populate(native)
    settings = h.oc_history_settings.load()
    sources = NativeSources(tmp_path / 'projects', native)
    con = h.open_archive(settings.archive_path)
    pins = SimpleNamespace(standing=lambda: {'state': 'ok', 'pins': {}, 'path': '/fixture/stars', 'detail': None})
    host = SimpleNamespace(call=lambda *a, **k: {'implemented': ['forget'], 'state_root': str(tmp_path / 'host')})
    try:
        h.archive(con, h.Selection(all=True), sources=sources, telemetry=FakeTelemetry(), settings=settings)
        plan = t.plan(con=con, settings=settings, sources=sources, host=host, pins=pins, ledger={},
                           keeps={'conversations': {}, 'targets': [], 'error': None})
        key = 'antigravity:' + native.record['execution_id']
        assert key not in plan['eligible']
        row = next(r for r in plan['freestanding'] if r['key'] == key)
        assert row['rule'] == 'R3' and 'not ended on the host' in row['reason']
        with pytest.raises(t.OriginalChanged, match='live copy kept'):
            t._write_originals(con, settings, row, [key], sources=sources, host=host)
        result = t.run(con=con, settings=settings, sources=sources, host=host, pins=pins,
                         print_report=False, automatic=True)
        assert result['deleted'] == [] and key not in result['plan']['eligible']
    finally:
        con.close()


def test_sources_read_incremental_native_changes_without_observing_state(native, tmp_path):
    populate(native)
    source = h.Sources(tmp_path / 'projects')
    source._host = SimpleNamespace(call=lambda method, wait=False, **params: native.call(method, **params))
    assert source.antigravity_list(role='Manager')[0]['execution_id'] == native.record['execution_id']
    assert next(iter(source.antigravity_list()))['execution_id'] == native.record['execution_id']
    assert not {'state', 'list', 'send'} & set(native.calls)


def test_actual_shared_store_reader_feeds_memory_and_verified_quotes(native, tmp_path, monkeypatch):
    from memory import l1_history, manager_turns, quote, store
    populate(native)
    for step, text in enumerate((
        'Greetings! Please node.read [ap:DOCTRN].',
        'Desk-001 writes: an automated request.',
        'This is the authorized disposable Desk delivery proof for [ap:7STAEC], not a daily Manager handover.',
    ), 8):
        _native(native.store, native.record, step, text, kind='USER_INPUT', source='USER_EXPLICIT')
    monkeypatch.setattr(l1_history.time, 'time', lambda: 1796527900.0)
    source = manager_turns.AntigravityLive(NativeSources(tmp_path / 'projects', native))
    index = store.open_index(tmp_path / 'memory.sqlite3')
    try:
        result = l1_history.ingest(SimpleNamespace(store=index, full=True), {}, sessions=[], agy=source)
        assert result['live_docs'] == 1
        reduced = h.reduce_antigravity(native.call, native.record['execution_id'], record=native.record)
        ref = 'h:antigravity:' + native.record['execution_id'] + '#' + reduced.turns[0]['id']
        assert quote.find(index, 'Keep these exact four human words.', source_ref=ref).found
        assert not quote.find(index, 'Plausible human words are still injected.').found
        feed = manager_turns.select(rows=[], agy=source, now_ms=1796527900000)
        entries = [entry for _, group, _ in feed['recent'] for entry in group]
        assert any(e.who == 'dan' and e.text == 'Keep these exact four human words.' for e in entries)
        assert not any(e.who == 'dan' and ('delivery proof' in e.text or 'automated' in e.text) for e in entries)
    finally:
        index.close()
