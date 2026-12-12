"""Stored native feed and gone-owner truth; no real native seat or live service."""
import asyncio
import copy
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import uuid

import pytest

import oc_agy
from claude_headless import agy_reads
from claude_headless.antigravity import Native, Runtime, owner_evidence, work_status, terminal_error
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery
from claude_headless.errors import error_code
from claude_headless.host import Host
from claude_headless.store import Store
from types import SimpleNamespace
from test_agy_runtime import settled_state, stored


def execution(**values):
    sid = str(uuid.uuid4())
    return {
        'host_uuid': sid, 'execution_id': 'agy-' + sid, 'backend': 'antigravity',
        'generation': 1, 'owner': 'owned', 'durability': 'verified', 'state': 'ready',
        'role': 'worker', 'agent': 'quick-neon-xhigh', 'model': 'gemini-4-neon', 'effort': 'xhigh',
        'native_session_id': str(uuid.uuid4()), 'first_launched_at': 10,
        'setup_complete': True, 'choices': {'verified': True}, 'own_turn': 'idle',
        'tasks': {'coverage': 'complete', 'items': []}, 'wake_pending': False,
        'fully_idle': True, 'pending_inputs': [], 'active_response': None,
        'final_response': {'stopReason': 'end_turn'},
        'hook_coverage': {'state': 'observed', 'counts': {}}, **values,
    }


def delivery(**values):
    return {'results': [], 'complete': True, 'required_incomplete': False,
            'observation_pending': False, **values}


def test_gone_owner_running_history_is_attention_not_running():
    import seat_turn
    from claude_headless.card_writer import neon_card
    record = execution(owner='gone', own_turn='running', fully_idle=None,
                       final_response=None, active_response='old RPC', pending_inputs=['old input'])
    before = copy.deepcopy(record)
    assert work_status(record, delivery())['phase'] == 'attention'
    assert record == before
    # turn_end consumes the canonical card, not the legacy record's private phase hint.
    current = neon_card(record, source={}, delivery=delivery())
    turn = seat_turn.turn_end(record['execution_id'], record=current)
    assert (turn.phase, turn.owner, turn.live) == ('attention', 'gone', False)


@pytest.mark.parametrize('change', [
    {'own_turn': 'running'}, {'pending_inputs': ['unresolved input']},
    {'active_response': 'old RPC'}, {'final_response': None}, {'fully_idle': None},
    {'wake_pending': True}, {'tasks': {'coverage': 'unknown', 'items': []}},
    {'protocol_unknown_reason': 'unresolved native setup'},
    {'terminal_error': 'legacy terminal error'}, {'choices': {'verified': False}},
])
def test_gone_without_all_settled_facts_is_attention(change):
    """P2 rev 2.6 §3.3 rule 7 & §3.5: every gone owner without settled delivery reads attention."""
    assert work_status(execution(owner='gone', **change), delivery())['phase'] == 'attention'


def test_gone_done_and_unknown_ownership_keep_the_six_value_oracle():
    assert work_status(execution(owner='gone'), delivery())['phase'] == 'done'
    # P2 rev 2.6 §3.3 rule 4 excludes unknown owners; falls to rule 6 unknown (row 6).
    assert work_status(execution(owner='unknown', own_turn='running'), delivery())['phase'] == 'unknown'
    for report, expected in ((delivery(complete=False), 'attention'),
                             (delivery(observation_pending=True), 'unknown'),
                             (delivery(required_incomplete=True), 'attention')):
        # P2 rev 2.6: rows 7 & 9 map to delivery_incomplete -> attention; row 8 transient observation -> unknown.
        assert work_status(execution(owner='gone'), report)['phase'] == expected


def test_gone_occupancy_requires_stored_positive_absence(tmp_path, monkeypatch):
    from claude_headless import host
    run = tmp_path / 'native run'
    run.mkdir()
    (run / 'owner.lock').touch()
    expected = {'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'}
    record = execution(owner='gone', own_turn='running', run_dir=str(run),
                       pid=expected['pid'], process_witness=expected)
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    record['owner_evidence'] = owner_evidence(record)
    assert not oc_agy.socket_occupied(record)
    for key in ('process_witness', 'run_dir', 'owner_evidence'):
        changed = copy.deepcopy(record)
        changed.pop(key)
        assert oc_agy.socket_occupied(changed)
    for key, value in (('process_checked', False), ('process_absent', False),
                       ('lock_held', True), ('lock_held', None), ('generation', 2)):
        changed = copy.deepcopy(record)
        changed['owner_evidence'][key] = value
        assert oc_agy.socket_occupied(changed)
    record['owner'] = 'unknown'
    assert oc_agy.socket_occupied(record)
    record['owner'] = 'gone'
    monkeypatch.setattr(host, 'witness', lambda pid: expected)
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    fd = os.open(run / 'owner.lock', os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record['owner_evidence'] = owner_evidence(record)
        assert oc_agy.socket_occupied(record)
    finally:
        os.close(fd)
    (run / 'owner.lock').unlink()
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)
    assert not (run / 'owner.lock').exists()  # Checking never recreates missing evidence.
    run.rmdir()
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)


def test_reconstruct_stores_absence_and_preserves_the_historical_turn(tmp_path, monkeypatch):
    from claude_headless import host
    run = tmp_path / 'native run'
    run.mkdir()
    (run / 'owner.lock').touch()
    record = execution(owner='owned', own_turn='running', run_dir=str(run), pid=123456,
                       process_witness={'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'})
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    store = Store(tmp_path / 'store')
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        runtime.reconstruct(record)
        state = settled_state(runtime, record['execution_id'])
        assert state['owner'] == 'gone' and state['own_turn'] == 'running'
        assert state['phase'] == 'attention'
        assert 'native frontend exited without settled completion' in state['reasons']
        assert not oc_agy.socket_occupied(state)
        assert store.agy_get('execution', record['host_uuid'])['owner_evidence'] == state['owner_evidence']
    finally:
        store.db.close()


@pytest.fixture
def feed(tmp_path):
    store = Store(tmp_path / 'feed store')
    runtime = Runtime(SimpleNamespace(store=store))
    try:
        yield runtime
    finally:
        store.db.close()


def changes(feed, since=0, limit=200):
    """The stored changes page without publishing: rows carry the records' own versions (publication is itself a
    version change, [ap:NQ6Z23] §5.7)."""
    return agy_reads.answer(feed.store.db, 'changes', since=since, limit=limit)


def select(feed, by, value):
    return agy_reads.answer(feed.store.db, 'select', by=by, value=value)


def stored_inputs(runtime, eid, seen=None, newest=None):
    """The stored inputs interval as the pin answered it, {complete, inputs}: part 1 R3 deletes Runtime.inputs, and
    agy_reads.answer pages it by the receipt index (has_more, next_after and version beside)."""
    answer = agy_reads.answer(runtime.store.db, 'inputs', execution_id=eid, seen=seen, newest=newest)
    assert answer['has_more'] is False and answer['next_after'] is None
    return {'complete': answer['complete'], 'inputs': answer['inputs']}


def put(feed, record):
    record.setdefault('run_dir', str(feed.store.root / 'native' / record['host_uuid']))
    feed.store.agy_put('execution', record['host_uuid'], record)
    return record['execution_id']


@pytest.mark.parametrize('kind', [
    'execution', 'receipt', 'control', 'hook', 'hook_sha', 'call', 'result', 'batch', 'source',
])
def test_every_agy_put_kind_atomically_advances_the_owner_version(feed, kind):
    record = execution()
    eid = put(feed, record)
    store, before = feed.store, changes(feed)
    version = before['version']
    # A changed body: an unchanged one writes nothing and advances no version (part 1 R1, N6).
    body = {**record, 'own_turn': 'running'} if kind == 'execution' else {'stored': 'Native fixture record.'}
    if kind == 'result':
        body.update(result_id='fixture result', state='delivered', required=False)
    key = '' if kind == 'execution' else '1' if kind == 'source' else 'fixture key'
    with sqlite3.connect(store.root / 'host.sqlite3') as other:
        with store.batch():
            store.agy_put(kind, record['host_uuid'], body, key)
            assert store.agy_version() == version + 1
            assert int(other.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0]) == version
            assert other.execute('SELECT version FROM agy_versions WHERE host_uuid=?',
                                 (record['host_uuid'],)).fetchone()[0] == version
        assert int(other.execute("SELECT value FROM agy_meta WHERE key='version'").fetchone()[0]) == version + 1
    answer = changes(feed, version)
    assert len(answer['rows']) == 1 and answer['rows'][0]['id'] == eid
    assert answer['rows'][0]['version'] == answer['rows'][0]['agy_version'] == version + 1
    assert answer['rows'][0]['updated_at'] >= before['rows'][0]['updated_at']
    committed = store.agy_get(kind, record['host_uuid'], key)
    with pytest.raises(RuntimeError, match='Rollback'):
        with store.batch():
            store.agy_put(kind, record['host_uuid'], {**body, 'rollback': True}, key)
            raise RuntimeError('Rollback the native record and version together.')
    assert store.agy_version() == version + 1
    assert store.agy_get(kind, record['host_uuid'], key) == committed
    assert changes(feed, version + 1)['rows'] == []


def test_versions_do_not_depend_on_events_or_touch_claude(feed):
    store = feed.store
    record = execution()
    put(feed, record)
    before = store.agy_version()
    calls = []
    store.record_hook = lambda *args: calls.append('Claude record hook.')
    store.journal_hook = lambda *args: calls.append('Claude journal hook.')
    mutations = []
    store.db.set_trace_callback(mutations.append)
    try:
        store.agy_put('execution', record['host_uuid'], {**record, 'own_turn': 'running'})
        assert store.agy_version() == before + 1
        assert store.db.execute('SELECT COUNT(*) FROM agy_events').fetchone()[0] == 0
        store.agy_event(record['host_uuid'], 1, 'Native event alone.')
        assert store.agy_version() == before + 1
    finally:
        store.db.set_trace_callback(None)
    assert not calls
    assert not store.sessions()
    for sql in mutations:
        if sql.startswith(('INSERT', 'UPDATE', 'DELETE')):
            assert 'agy_' in sql
    assert store.db.execute('SELECT COUNT(*) FROM agy_events').fetchone()[0] == 1


def test_changes_paging_is_complete_through_and_has_no_extra_row_cap(feed):
    records = [execution() for _ in range(3)]
    for record in records:
        put(feed, record)
    # An update moves an older row beyond the first page; every current row still arrives.
    feed.store.agy_put('receipt', records[0]['host_uuid'], {'message_uuid': 'changed'}, 'changed')
    first = changes(feed, since=0, limit=1)
    assert first['has_more'] and first['version'] == first['rows'][-1]['version']
    assert first['rows'][0]['id'] == records[1]['execution_id']
    second = changes(feed, since=first['version'], limit=1)
    assert second['has_more'] and second['rows'][0]['id'] == records[2]['execution_id']
    # A version without an execution card still belongs to the store head.
    feed.store.agy_put('receipt', str(uuid.uuid4()), {'message_uuid': 'not an execution'}, 'not an execution')
    last = changes(feed, since=second['version'], limit=1)
    assert not last['has_more'] and last['rows'][0]['id'] == records[0]['execution_id']
    assert last['version'] == feed.store.agy_version() > last['rows'][0]['version']
    assert changes(feed, last['version']) == {
        'store': feed.store.identity, 'version': last['version'], 'has_more': False, 'rows': []}
    assert first['store'] == second['store'] == last['store']
    with feed.store.batch():
        for _ in range(505):
            put(feed, execution())
    # Part 1 R4 (§5.3): a limit above 200 is refused limit_too_large; pages of 200 reach every row.
    with pytest.raises(ValueError) as refused:
        changes(feed, 0, 1000)
    assert error_code(refused.value) == 'limit_too_large'
    seen, since = [], 0
    while True:
        page = changes(feed, since, 200)
        seen += page['rows']
        if not page['has_more']:
            break
        since = page['version']
    assert len(seen) == 508 and len(changes(feed, 0, 200)['rows']) == 200


def test_select_uses_exact_launch_facts_and_catalog_socket_normalization(feed):
    first = execution(program='[ap:PROG]', socket='Label [ap:SOCK] text', parent='cc-parent verbatim')
    second = execution(program='[ap:OTHER]', socket='[ap:SOCK]', parent='ses_OpenCodeParent')
    third = execution(program='PROG', socket='[ap:ELSE]', parent='agy-parent')
    for record in (first, second, third):
        put(feed, record)
    ids = lambda by, value: {row['id'] for row in select(feed, by, value)['rows']}
    assert ids('program', '[ap:PROG]') == {first['execution_id']}
    assert ids('program', 'PROG') == {third['execution_id']}
    assert ids('program', ' [ap:PROG] ') == set()
    assert ids('socket', 'SOCK') == {first['execution_id'], second['execution_id']}
    assert ids('socket', ' prefix [ap:SOCK] suffix ') == ids('socket', '[ap:SOCK]')
    assert ids('parent', 'cc-parent verbatim') == {first['execution_id']}
    assert ids('parent', 'ses_OpenCodeParent') == {second['execution_id']}
    assert ids('parent', 'cc-parent verbatim ') == set()
    assert ids('execution_id', first['execution_id']) == {first['execution_id']}
    assert ids('execution_id', 'agy-' + str(uuid.uuid4())) == set()


def test_inputs_order_and_exact_seen_through_newest_interval(feed):
    record = execution()
    eid = put(feed, record)
    mids = [str(uuid.UUID(int=index + 1)) for index in range(4)]
    for index in (3, 1, 0, 2):
        feed.store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mids[index], 'generation': 1, 'accepted_at': (index // 2) + 10,
            'status': 'responded', 'consumed': index > 0, 'completed': index > 1,
            'stamp': {'v': 1, 'kind': 'fixture'}, 'original': 'Private input text.',
        }, mids[index])
    answer = stored_inputs(feed, eid)
    assert answer['complete'] and [row['id'] for row in answer['inputs']] == mids
    assert set(answer['inputs'][0]) == {
        'id', 'generation', 'accepted_at', 'status', 'consumed', 'completed', 'stamp', 'read'}
    assert not answer['inputs'][0]['read'] and answer['inputs'][1]['read']
    assert all(row['stamp'] == {'v': 1, 'kind': 'fixture'} for row in answer['inputs'])
    assert [row['id'] for row in stored_inputs(feed, eid, mids[0], mids[2])['inputs']] == mids[1:3]
    assert [row['id'] for row in stored_inputs(feed, eid, None, mids[0])['inputs']] == mids[:1]
    assert [row['id'] for row in stored_inputs(feed, eid, mids[1])['inputs']] == mids[2:]
    assert stored_inputs(feed, eid, mids[1], mids[1]) == {'complete': True, 'inputs': []}
    for seen, newest in (('missing', None), (None, 'missing'), (mids[3], mids[0])):
        assert stored_inputs(feed, eid, seen, newest) == {'complete': False, 'inputs': []}
    assert stored_inputs(feed, 'agy-' + str(uuid.uuid4())) == {'complete': False, 'inputs': []}


@pytest.mark.parametrize('live', [False, True])
@pytest.mark.parametrize('coverage', ['observed', 'unknown'])
def test_feed_is_stored_only_read_only_and_has_no_per_row_context_work(feed, monkeypatch, live, coverage):
    from claude_headless import antigravity, agy_delivery
    record = execution(labels={'title': 'Stored native worker.'}, run_dir='/not a real native directory',
                       hook_coverage={'state': coverage, 'counts': {}})
    eid = put(feed, record)
    if live:
        # Deliberately disagree with memory: only committed host facts belong in this feed.
        feed.sessions[record['host_uuid']] = SimpleNamespace(
            record={**record, 'own_turn': 'running'}, last_hook_reference={'transcriptPath': '/not a transcript'})
    stored(feed, 'changes')  # the publisher has run: from here a read only reads the stored card
    before = list(feed.store.db.iterdump())
    def forbidden(*args, **kwargs):
        raise AssertionError('A feed must not observe, reconcile, compute context or touch native files.')
    feed.store.db.execute('PRAGMA query_only=ON')
    try:
        # Restore these before pytest formats a failure, not only at fixture teardown.
        with monkeypatch.context() as blocked:
            blocked.setattr(antigravity, 'context_report', forbidden)
            blocked.setattr(Transcript, 'observe', forbidden)
            blocked.setattr(Transcript, 'rows', forbidden)
            blocked.setattr(Delivery, 'reconcile', forbidden)
            blocked.setattr(Delivery, 'report', forbidden)  # the card is stored: no read builds a report
            blocked.setattr(Native, 'reconcile_receipts', forbidden)
            blocked.setattr(agy_delivery, 'private_dir', forbidden)
            blocked.setattr(Path, 'stat', forbidden)
            blocked.setattr(Path, 'open', forbidden)
            blocked.setattr(os, 'fsync', forbidden)
            blocked.setattr(os, 'mkdir', forbidden)
            card, = changes(feed)['rows']
            assert select(feed, 'execution_id', eid)['rows'] == [card]
            assert stored_inputs(feed, eid) == {'complete': True, 'inputs': []}
        # This record has a completed turn. Known incomplete delivery is attention on card/1,
        # not an unknown phase inferred independently by the legacy feed.
        assert card['phase'] == ('done' if coverage == 'observed' else 'attention') and not card['busy']
        assert card['occupied'] == oc_agy.socket_occupied(record)
        assert card['version'] == card['agy_version'] > 0 and card['updated_at'] is not None
        assert card['delivery'] == {'complete': coverage == 'observed', 'required_incomplete': False,
                                   'observation_pending': False, 'incomplete_count': 0,
                                   'hook_coverage_known': coverage == 'observed',
                                   'source': 'stored host delivery report'}
        assert set(card) == {
            'id', 'execution_id', 'backend', 'native_session_id', 'host_uuid', 'generation', 'version',
            'agy_version', 'updated_at',
            'role', 'agent', 'model', 'effort', 'program', 'socket', 'parent', 'labels', 'created', 'recency',
            'last_input_uuid', 'last_input_at', 'owner', 'durability', 'state', 'phase', 'delivery_attention',
            'occupied', 'busy', 'ready', 'archived', 'own_turn', 'fully_idle', 'wake_pending', 'tasks',
            'pending_inputs', 'delivery', 'terminal_error', 'reasons',
            'card_version', 'delivery_report', 'context', 'card1'}  # stored card additions (§5.5, §5.7)
        assert card['card_version'] == card['version']
        assert list(feed.store.db.iterdump()) == before
    finally:
        feed.store.db.execute('PRAGMA query_only=OFF')


@pytest.mark.parametrize('error, expected', [
    ('interrupted in legacy prose', {'category': 'runtime', 'message': 'interrupted in legacy prose'}),
    ({'category': 'interrupted', 'message': 'Native cancellation.'},
     {'category': 'interrupted', 'message': 'Native cancellation.'}),
    ({'category': 'provider', 'message': 'Native provider failure.'},
     {'category': 'provider', 'message': 'Native provider failure.'}),
    ({'category': 'new category', 'message': 'Future native error.'},
     {'category': 'unknown', 'message': 'Future native error.'}),
])
def test_terminal_error_objects_and_legacy_reader(feed, error, expected):
    record = execution(terminal_error=error)
    eid = put(feed, record)
    card, = stored(feed, 'select', by='execution_id', value=eid)['rows']
    assert terminal_error(error) == card['terminal_error'] == expected
    assert card['phase'] == 'attention' and card['reasons'] == [expected['message']]
    assert not card['busy'] and not card['occupied']
    state = settled_state(feed, eid)
    assert state['terminal_error'] == state['work']['terminal_error'] == expected
    assert state['reasons'] == [expected['message']]


def test_health_and_stopping_route_allow_the_three_reads(feed):
    health = feed.health()
    assert health['antigravity_feed'] == health['antigravity_interface'] == 1
    assert health['antigravity_send_only_if_idle'] == 1
    assert health['antigravity_operations'] == [
        'launch', 'send', 'state', 'list', 'receipt', 'context', 'changes', 'select', 'inputs',
        'turn_reply', 'close', 'hold', 'release', 'fork', 'resume', 'load', 'fork_call', 'card',
        'resolve', 'delivery', 'neon_gate', 'drain', 'quota_read']
    assert health['antigravity_native_fork'] == 1
    assert health['antigravity_native_resume'] == 1
    assert health['antigravity_native_load'] == 1
    eid = put(feed, execution())
    host = SimpleNamespace(stopping=True, antigravity=feed)
    async def dispatch(operation, **params):
        return await Host.dispatch(host, {'method': 'antigravity', 'params': {'operation': operation, **params}})
    assert asyncio.run(dispatch('changes', since=0, limit=1))['rows'][0]['id'] == eid
    assert asyncio.run(dispatch('select', by='execution_id', value=eid))['rows'][0]['id'] == eid
    inputs = asyncio.run(dispatch('inputs', execution_id=eid))
    assert {key: inputs[key] for key in ('complete', 'inputs')} == {'complete': True, 'inputs': []}
    assert inputs['has_more'] is False and inputs['next_after'] is None
    for operation in ('launch', 'send', 'close', 'fork', 'resume', 'load', '_hook', '_hook_emitted'):
        with pytest.raises(RuntimeError, match='host stopping'):
            asyncio.run(dispatch(operation))


def test_pre_feed_records_seed_once_and_keep_unknown_historical_write_time(tmp_path):
    root = tmp_path / 'old store'
    store = Store(root)
    record = execution(program='[ap:PROG]', socket='[ap:SOCK]', parent='ses_Parent',
                       run_dir=str(tmp_path / 'native history'))
    # Reproduce the old writer's exact body table without any feed metadata, then let Store's Phase 4c
    # transfer move the surviving execution row and seed its indexed version once.
    store.db.close()
    legacy = sqlite3.connect(root / 'host.sqlite3')
    legacy.execute('CREATE TABLE agy_records(kind TEXT NOT NULL, host_uuid TEXT NOT NULL, '
                   'record_key TEXT NOT NULL, body TEXT NOT NULL, PRIMARY KEY(kind,host_uuid,record_key))')
    legacy.execute('INSERT INTO agy_records VALUES (?,?,?,?)',
                   ('execution', record['host_uuid'], '', json.dumps(record)))
    legacy.execute('DROP TABLE agy_versions')
    legacy.execute('DROP TABLE agy_meta')
    legacy.commit()
    legacy.close()
    store = Store(root)
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        card, = agy_reads.answer(store.db, 'changes')['rows']
        assert card['id'] == record['execution_id'] and card['version'] > 0
        assert card['updated_at'] is None
        assert agy_reads.answer(store.db, 'select', by='socket', value='SOCK')['rows'] == [card]
        store.db.close()
        store = Store(root)
        runtime = Runtime(SimpleNamespace(store=store))
        assert agy_reads.answer(store.db, 'changes')['rows'] == [card]
        store.agy_put('execution', record['host_uuid'], record)  # unchanged: writes nothing (part 1 R1, N6)
        assert agy_reads.answer(store.db, 'changes', since=card['version'])['rows'] == []
        store.agy_put('execution', record['host_uuid'], {**record, 'own_turn': 'running'})
        changed, = agy_reads.answer(store.db, 'changes', since=card['version'])['rows']
        assert changed['version'] > card['version'] and changed['updated_at'] is not None
    finally:
        store.db.close()


def test_natural_hooks_and_acp_response_store_done_without_a_state_read(tmp_path, monkeypatch):
    from test_agy_runtime import Harness, until
    from claude_headless import antigravity
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            assert session.record['setup_complete']
            # Launch has already answered its state. From here only the feed may be read.
            monkeypatch.setattr(agy_reads, 'stored_state', lambda *a, **k: pytest.fail('No state read allowed.'))
            # No boundary on the loop computes a context report: the card publisher computes it off the loop, in
            # agy_reads.card_body (DECISION [ap:MBACWL] item 1); only the bound context computes one fresh.
            monkeypatch.setattr(antigravity, 'context_report', lambda *a, **k: pytest.fail('No context read allowed.'))
            eid, mid = session.record['execution_id'], str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                  message_uuid=mid, original='ordinary work', submitted='ordinary work')
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
            card, = stored(rig.host.antigravity, 'select', by='execution_id', value=eid)['rows']
            assert card['phase'] == 'done' and card['delivery']['complete'] and not card['pending_inputs']
            assert not card['occupied'] and not card['busy']
            inputs = stored_inputs(rig.host.antigravity, eid)
            assert inputs['complete'] and inputs['inputs'][0]['completed']
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_native_exit_records_positive_absence_and_releases_the_generation(feed, tmp_path, monkeypatch):
    from claude_headless import host
    run = tmp_path / 'native exit'
    run.mkdir()
    lock = run / 'owner.lock'
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    record = execution(own_turn='running', final_response=None, run_dir=str(run), pid=123456,
                       process_witness={'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'})
    feed.host.changed = asyncio.Event()
    native = Native(feed, record, None, fd)
    async def wait():
        return 0
    native.process = SimpleNamespace(wait=wait)
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    asyncio.run(native.exited())
    assert native.lock_fd is None
    assert record['owner'] == 'gone' and record['own_turn'] == 'idle'
    assert record['close']['state'] == 'closed'
    assert record['release']['generation'] == record['generation']
    assert record['release']['released_at'] is not None
    assert record['owner_evidence']['process_absent'] is True
    assert record['owner_evidence']['lock_held'] is False
    card, = stored(feed, 'select', by='execution_id', value=record['execution_id'])['rows']
    # P1's terminal owner clears the live turn. The pure gone/running oracle is tested separately;
    # this boundary test checks stored positive absence and completed resource release.
    assert not card['occupied'] and not card['busy']
    assert card['card1']['process']['state'] == 'absent'
    assert card['card1']['turn']['state'] == 'idle'


@pytest.mark.parametrize('change, expected', [
    ({'state': 'registered', 'setup_complete': False, 'own_turn': 'starting'}, 'starting'),
    ({'own_turn': 'running'}, 'running'),
    ({'wake_pending': True}, 'waiting'),
    ({}, 'done'),
    ({'terminal_error': 'Native failure.'}, 'attention'),
    ({'owner': 'unknown'}, 'unknown'),
])
def test_card_phase_and_busy_use_the_one_native_oracle(feed, change, expected):
    record = execution(**change)
    put(feed, record)
    card, = stored(feed, 'changes')['rows']
    assert card['phase'] == work_status(record, Delivery(feed.store, record).report())['phase'] == expected
    assert card['busy'] == (expected in ('starting', 'running'))
    assert card['occupied'] == oc_agy.socket_occupied(record)


@pytest.mark.parametrize('result, error, expected', [
    ({'stopReason': 'cancelled'}, None, 'interrupted'),
    ({'stopReason': 'max_tokens'}, None, 'runtime'),
    (None, {'category': 'provider', 'message': 'Native provider error.'}, 'provider'),
    (None, {'code': -1, 'message': 'Native protocol error.'}, 'protocol'),
])
def test_native_prompt_response_writes_structured_terminal_error(feed, result, error, expected):
    record = execution(run_dir=str(feed.store.root / 'native response'))
    mid, rpc = str(uuid.uuid4()), str(uuid.uuid4())
    feed.host.changed = asyncio.Event()
    native = Native(feed, record, None, None)
    native.reconcile_receipts = native.save
    feed.missing_hooks = lambda *args: None
    feed.store.agy_put('receipt', record['host_uuid'], {
        'message_uuid': mid, 'generation': 1, 'rpc_id': rpc}, mid)
    frame = {'id': rpc, 'error': error} if error else {'id': rpc, 'result': result}
    native.prompt_response(rpc, frame, 1)
    native.save()
    saved = feed.store.agy_get('execution', record['host_uuid'])
    assert saved['terminal_error']['category'] == expected
    assert isinstance(saved['terminal_error']['message'], str)
    assert stored(feed, 'select', by='execution_id', value=record['execution_id'])['rows'][0]['terminal_error'] == \
        saved['terminal_error']


def test_cancelled_stop_hook_writes_interrupted_category(tmp_path):
    from test_agy_runtime import Harness
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, native = await rig.launch()
            payload = {'hookEventName': 'Stop', 'conversationId': native.record['native_session_id'],
                       'terminationReason': 'INTERRUPTED', 'fullyIdle': True, 'error': 'Fixture interruption.'}
            await rig.host.antigravity.hook(
                execution_id=native.record['execution_id'], generation=1, binding=native.binding,
                raw=json.dumps(payload), instance_id='Fixture interrupted Stop.')
            assert native.record['terminal_error'] == {
                'category': 'interrupted', 'message': 'Fixture interruption.'}
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_narrow_reads_use_selector_indexes_and_cost_their_rows(feed):
    for index in range(1000):
        put(feed, execution(program='[ap:OTHER]', socket='[ap:OTHER]', parent='ses_Other'))
    record = execution(program='[ap:PROG]', socket='[ap:SOCK]', parent='ses_Parent')
    put(feed, record)
    statements, steps = [], []
    feed.store.db.set_trace_callback(statements.append)
    feed.store.db.set_progress_handler(lambda: steps.append(1) or 0, 1)
    try:
        assert changes(feed, feed.store.agy_version() - 1, 1)['rows'][0]['id'] == record['execution_id']
        for by, value in (('program', '[ap:PROG]'), ('socket', 'SOCK'),
                          ('parent', 'ses_Parent'), ('execution_id', record['execution_id'])):
            assert len(select(feed, by, value)['rows']) == 1
    finally:
        feed.store.db.set_trace_callback(None)
        feed.store.db.set_progress_handler(None, 0)
    assert len(steps) < 2000  # Clock-free: no walk of the thousand unrelated executions.
    queries = [sql for sql in statements if sql.startswith('SELECT r.')]
    assert len(queries) == 5
    assert 'agy_versions_by_version' in queries[0]
    for sql, index in zip(queries[1:4], ('program', 'socket', 'parent')):
        plan = ' '.join(str(tuple(row)) for row in feed.store.db.execute('EXPLAIN QUERY PLAN ' + sql))
        assert f'agy_versions_by_{index}' in plan and 'SEARCH v' in plan
