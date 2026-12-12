"""Direct-Sol Phase 2 acceptance: control facts survive without conversation history."""
import ast
import asyncio
from contextlib import contextmanager
import inspect
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import adoption, channels, reader
from claude_headless.auth_witness import (
    ensure_generation_auth_witness, generation_auth_witness, retained_generation_auth,
)
from claude_headless.host import Host, NativeSession
from claude_headless.store import FORGET_TABLES, Store, private_dir
from claude_headless.workflowy import WorkflowyInvocations
import claude_host
import oc_claude_usage as usage


SCRIPTS = Path(__file__).parent


def record(sid, generation=1, **values):
    return {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': generation,
            'state': 'ready', 'owner': 'host', 'initialized': True, 'role': 'worker',
            'pending_message_uuids': [], 'pending_native_requests': {}, 'pending_escalations': [],
            'background_tasks': {}, 'native_session_state': 'idle', 'primary_turn_open': False,
            'context_generation_started_at': 100.0, **values}


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / 'state')
    try:
        yield value
    finally:
        value.db.close()


def host_session(store, **values):
    sid = str(uuid.uuid4())
    private_dir(store.root / sid)
    private_dir(store.root / sid / 'g000001')
    row = record(sid, **values)
    store.put('sessions', sid, row)
    host = Host.__new__(Host)
    host.store, host.sessions, host.root = store, {}, store.root
    host.changed, host.stopping, host.collector = asyncio.Event(), False, None
    host.monotonic, host.observations, host.syncer = time.monotonic, None, None
    host.native_register = SimpleNamespace(observe=lambda *args, **kwargs: None)
    host.supervisor = SimpleNamespace(clock=time.time, incident=lambda *args, **kwargs: None,
        result=lambda *args, **kwargs: None, recovery_result=lambda *args: None)
    process = SimpleNamespace(pid=123, returncode=None, stdin=None)
    session = NativeSession(host, row, process, None)
    host.sessions[sid] = session
    return host, session


def emit(session, frame):
    data = (json.dumps(frame, ensure_ascii=False) + '\n').encode()
    with session.store.batch():
        offset = session.store.append_bytes(session.sid, session.generation, 'stdout', data)
        session.frame(data, offset, len(data))
    return session.store.cursor(session.store.event_head())


@contextmanager
def no_event_reads(store):
    def authorize(action, table, column, database, source):
        if action == sqlite3.SQLITE_READ and table in ('events', 'task_inputs'):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    store.db.set_authorizer(authorize)
    try:
        yield
    finally:
        store.db.set_authorizer(None)


def account(label):
    return {'label': label, 'config_dir': '/accounts/' + label, 'identity': label + '-identity', 'epoch': 1}


def initialization(sid, generation, *, label='work', request_id='initialize-one'):
    launch = {'session_id': sid, 'account': account(label), 'effort': 'high'}
    response = {'type': 'control_response', 'response': {'subtype': 'success', 'request_id': request_id,
        'response': {'account': {'tokenSource': 'CLAUDE_CODE_OAUTH_TOKEN', 'apiProvider': 'firstParty'}}}}
    init = {'type': 'system', 'subtype': 'init', 'session_id': sid, 'apiKeySource': 'none', 'tools': []}
    return launch, response, init


def retained(store, sid, generation, started_at, label):
    folder = private_dir(private_dir(store.root / sid) / f'g{generation:06d}')
    request_id = f'initialize-{generation}'
    launch, response, init = initialization(sid, generation, label=label, request_id=request_id)
    (folder / 'launch.json').write_text(json.dumps(launch))
    (folder / 'stdin.bin').write_text(json.dumps({'type': 'control_request', 'request_id': request_id,
                                               'request': {'subtype': 'initialize'}}) + '\n')
    (folder / 'stdout.bin').write_text(json.dumps(response) + '\n' + json.dumps(init) + '\n')
    store.event(sid, generation, 'launch_intent', arrival_time=started_at)
    store.event(sid, generation, 'stdin_written', {'intent_kind': 'control', 'request_id': request_id})
    return generation_auth_witness(launch, sid, generation, request_id, response, init)


def test_direct_stream_extents_and_zero_missing_default_without_events(store):
    host, session = host_session(store)
    with no_event_reads(store):
        assert channels.stream_end(store, session.sid, 1, 'stdin') == 0
        store.append_bytes(session.sid, 1, 'stdin', b'input\n')
        store.commit()
        assert channels.stream_end(store, session.sid, 1, 'stdin') == 6
        # A channel reader advances only the parsed frame boundary, never file size.
        emit(session, {'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
        checkpoint = channels.stream_end(store, session.sid, 1, 'stdout')
        with store.path(session.sid, 1, 'stdout').open('ab') as stream:
            stream.write(b'partial')
        session.record['channels'] = 1
        assert host.index_raw_gaps(session.record) == []
        assert channels.stream_end(store, session.sid, 1, 'stdout') == checkpoint


def test_raw_only_input_intent_retains_gap_proof_without_a_new_protocol_hold(store):
    host, session = host_session(store, channels=1)
    store.path(session.sid, 1, 'stdin').write_bytes(b'raw input intent\n')
    with no_event_reads(store):
        gaps = host.index_raw_gaps(session.record)
        assert [(item['stream'], item['offset'], item['length']) for item in gaps] == [('stdin', 0, 17)]
        assert not session.record.get('protocol_attention')
        assert session.record['raw_reconciliation_gap'] is True
        assert not host.empty_conversation_proved(session.sid, session.record)
        stale = {key: value for key, value in session.record.items() if key != 'raw_reconciliation_gap'}
        assert not host.empty_conversation_proved(session.sid, stale)


def test_existing_schema_adds_columns_and_transfers_control_facts(tmp_path):
    root = private_dir(tmp_path / 'legacy')
    sid, identity = str(uuid.uuid4()), 'a' * 32
    folder = private_dir(private_dir(root / sid) / 'g000001')
    request = {'type': 'control_request', 'request_id': 'dialog', 'request': {'subtype': 'dialog'}}
    raw = json.dumps(request).encode()
    (folder / 'stdout.bin').write_bytes(raw)
    row = record(sid, pending_native_requests={'dialog': {'cursor': identity + ':12', 'subtype': 'dialog'}},
                 last_input_at=50.0)
    receipt = {'message_uuid': 'mid', 'original': 'hello', 'generation': 1,
               'intent_cursor': identity + ':9', 'lifecycle': [{'state': 'started', 'cursor': identity + ':10'}]}
    db = sqlite3.connect(root / 'host.sqlite3')
    db.executescript('''
        CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);
        CREATE TABLE sessions(sid TEXT PRIMARY KEY,record TEXT NOT NULL);
        CREATE TABLE receipts(sid TEXT,mid TEXT,body TEXT NOT NULL,PRIMARY KEY(sid,mid));
        CREATE TABLE results(sid TEXT,identity TEXT,seq INTEGER,background INTEGER,body TEXT,PRIMARY KEY(sid,identity));
        CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT,sid TEXT,generation INTEGER,time REAL,
                            kind TEXT,detail TEXT,stream TEXT,offset INTEGER,length INTEGER);
    ''')
    db.execute('INSERT INTO meta VALUES (?,?)', ('identity', identity))
    db.execute('INSERT INTO sessions VALUES (?,?)', (sid, json.dumps(row)))
    db.execute('INSERT INTO receipts VALUES (?,?,?)', (sid, 'mid', json.dumps(receipt)))
    db.execute('INSERT INTO results VALUES (?,?,?,?,?)', (sid, 'result', 11, 0, None))
    for seq, kind, detail, stream, length in [
            (10, 'native_frame', {'type': 'command_lifecycle'}, None, None),
            (11, 'native_frame', {'type': 'result', 'parent_tool_use_id': None}, None, None),
            (12, 'native_frame', {'type': 'control_request'}, 'stdout', len(raw)),
            (13, 'stdin_closed', {}, None, None)]:
        db.execute('INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?)',
                   (seq, sid, 1, float(seq), kind, json.dumps(detail), stream, 0, length))
    db.commit()
    db.close()
    value = Store(root)
    try:
        facts = value.db.execute('SELECT * FROM sessions WHERE sid=?', (sid,)).fetchone()
        assert facts['first_turn_at'] == 10.0 and facts['stdin_closed_generation'] == 1
        assert json.loads(facts['pending_native_requests_json'])['dialog']['length'] == len(raw)
        assert tuple(value.db.execute('SELECT generation,parent_tool_use_id FROM results').fetchone()) == (1, None)
        stored = value.get('receipts', sid, 'mid')
        assert stored['lifecycle'][0]['is_primary'] is True and stored['delivered_kind'] == 'command_lifecycle'
        assert value.generation_auth_entries(sid) == []  # no initialization is invented
    finally:
        value.db.close()


def legacy_invocation(sid, generation, *, v2=False):
    payload = '{"verb":"edit","params":{"count":1.50,"note":"雪"}}'
    request = '{"subtype":"can_use_tool","tool_name":"mcp__workflowy__node","input":' + payload + '}'
    key = 'nxi1-' + str(uuid.uuid4())
    invocation = {'invocation_id': key, 'intent': 'invoke', 'state': 'pending',
                  'signature': [None, 'mcp__workflowy__node', payload], 'input_raw': payload,
                  'tool_use_id': 'original-tool', 'permission_request_id': 'permission-one', 'keyed': True}
    decision = {'request_id': 'permission-one', 'request_cursor': 'legacy-store:27',
                'decision_generation': generation, 'request_raw': request,
                'response_raw': '{"type":"control_response","exact":1.50,"note":"雪"}',
                'workflowy_invocation': invocation, 'unused_legacy_payload': 'not retained'}
    digest = hashlib.sha256(request.encode()).hexdigest()
    if not v2:
        return key, invocation, decision, digest
    encoded = {'storage_version': 2, 'receipt': {key: value for key, value in decision.items()
               if key not in ('request_raw', 'workflowy_invocation')},
               'request_ref': {'cursor': 'legacy-store:27', 'path': ['request'], 'sha256': digest},
               'association': {'facts': {key: value for key, value in invocation.items()
                               if key not in ('signature', 'input_raw')},
                               'signature_prefix': invocation['signature'][:2], 'input_raw': payload}}
    return key, invocation, encoded, digest


@pytest.mark.parametrize('v2', [False, True])
def test_active_workflowy_control_transfer_preserves_recovery_and_drops_legacy_permissions(store, v2):
    active, closed = str(uuid.uuid4()), str(uuid.uuid4())
    store.put('sessions', active, record(active, 2))
    store.put('sessions', closed, record(closed, owner='gone', state='exited'))
    store.db.execute('CREATE TABLE permissions(sid TEXT,generation INTEGER,rid TEXT,body TEXT,'
                     'PRIMARY KEY(sid,generation,rid))')
    expected, invocation, body, digest = legacy_invocation(active, 2, v2=v2)
    store.db.execute('INSERT INTO permissions VALUES (?,?,?,?)', (active, 2, 'permission-one', json.dumps(body)))
    for sid, gen in ((active, 1), (closed, 1)):
        key, _, stale, _ = legacy_invocation(sid, gen, v2=v2)
        store.db.execute('INSERT INTO permissions VALUES (?,?,?,?)', (sid, gen, 'permission-one', json.dumps(stale)))
        store.event(sid, gen, 'workflowy_invocation_outcome',
                    {'invocation_id': key, 'tool_use_id': 'original-tool', 'state': 'resolved'})
    store.event(active, 2, 'workflowy_invocation_outcome',
                {'invocation_id': expected, 'tool_use_id': 'original-tool', 'state': 'ambiguous'})
    store.commit()
    store.phase1_control_schema()
    assert store.db.execute("SELECT name FROM sqlite_master WHERE name='permissions'").fetchone() is None
    assert [tuple(row) for row in store.db.execute(
        'SELECT sid,generation,invocation_id FROM workflowy_invocations')] == [(active, 2, expected)]
    with no_event_reads(store):
        decisions, outcomes = store.workflowy_invocation_facts(active, 2)
        decision, = decisions
        assert decision['request_hash'] == digest
        assert decision['response_raw'] == '{"type":"control_response","exact":1.50,"note":"雪"}'
        assert 'request_raw' not in decision and 'unused_legacy_payload' not in decision
        calls = WorkflowyInvocations()
        calls.restore(decisions, outcomes)
        reissue = calls.prepare({'request_id': 'reissue', 'tool_use_id': 'next-tool',
                                 'tool_name': 'mcp__workflowy__node'}, invocation['input_raw'])
        assert reissue['invocation_id'] == expected and reissue['intent'] == 'recover'
    store.phase1_control_schema()  # a settled start has no legacy table to transfer again
    assert store.db.execute('SELECT COUNT(*) FROM workflowy_invocations').fetchone()[0] == 1


def test_active_control_transfer_and_legacy_drop_share_one_transaction(store):
    sid = str(uuid.uuid4())
    store.put('sessions', sid, record(sid))
    _, _, body, _ = legacy_invocation(sid, 1)
    store.db.execute('CREATE TABLE permissions(sid TEXT,generation INTEGER,rid TEXT,body TEXT)')
    store.db.execute('INSERT INTO permissions VALUES (?,?,?,?)', (sid, 1, 'permission-one', json.dumps(body)))
    store.commit()
    store.db.set_authorizer(lambda action, table, *args:
        sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_DROP_TABLE and table == 'permissions' else sqlite3.SQLITE_OK)
    try:
        with pytest.raises(sqlite3.DatabaseError):
            store.phase1_control_schema()
    finally:
        store.db.set_authorizer(None)
    assert store.db.execute('SELECT COUNT(*) FROM permissions').fetchone()[0] == 1
    assert store.db.execute('SELECT COUNT(*) FROM workflowy_invocations').fetchone()[0] == 0
    store.phase1_control_schema()
    assert store.db.execute("SELECT name FROM sqlite_master WHERE name='permissions'").fetchone() is None
    assert store.db.execute('SELECT COUNT(*) FROM workflowy_invocations').fetchone()[0] == 1


def test_primary_first_turn_and_result_parent_facts_without_events(store):
    host, session = host_session(store)
    with no_event_reads(store):
        assert host.empty_conversation_proved(session.sid, session.record)
        emit(session, {'type': 'assistant', 'parent_tool_use_id': 'agent-child', 'message': {'content': []}})
        assert host.empty_conversation_proved(session.sid, session.record)
        emit(session, {'type': 'system', 'subtype': 'init', 'session_id': session.sid, 'tools': []})
        assert not host.empty_conversation_proved(session.sid, session.record)
        store.put_result(session.sid, 'child', store.cursor(999), True,
                         parent_tool_use_id='agent-child', generation=1)
        row = store.db.execute("SELECT parent_tool_use_id,generation FROM results WHERE identity='child'").fetchone()
        assert tuple(row) == ('agent-child', 1)


@pytest.mark.parametrize('kind', ['send', 'steer'])
def test_reconcile_named_and_stale_inputs_uses_control_facts(store, kind):
    host, session = host_session(store)
    mid = str(uuid.uuid4())
    receipt = {'message_uuid': mid, 'generation': 1, 'kind': kind, 'original': 'hello',
               'submitted': 'hello', 'status': 'accepted'}
    with store.batch():
        store.admit_receipt(session.sid, mid, receipt)
        session.pending.add(mid)
        session.update(pending_message_uuids=[mid], last_input_uuid=mid)
    with no_event_reads(store):
        if kind == 'steer':
            emit(session, {'type': 'user', 'isReplay': True, 'uuid': mid, 'message': {'content': 'hello'}})
        else:
            emit(session, {'type': 'command_lifecycle', 'command_uuid': mid, 'state': 'started'})
        # A primary unnamed closed result after delivery proves stale, not completed.
        emit(session, {'type': 'result', 'uuid': 'unnamed', 'origin': 'background', 'subtype': 'success'})
        receipt = store.get('receipts', session.sid, mid)
        assert receipt['released_as_stale'] is True and not receipt.get('completed')
        # Its later named primary result still completes it.
        emit(session, {'type': 'result', 'uuid': 'named', 'origin': 'user', 'subtype': 'success',
                       'user_message_uuid': mid, 'user_message_uuids': [mid]})
        assert store.get('receipts', session.sid, mid)['completed'] is True
        assert session.record['last_outcome']['input'] == mid
        assert mid not in session.pending


@pytest.mark.parametrize('reverse', [False, True])
def test_live_auth_witness_current_generation_one_waits_for_both_facts(store, reverse, monkeypatch):
    async def scenario():
        host, session = host_session(store, initialize_request_id='initialize-one')
        launch, response, init = initialization(session.sid, 1)
        session.record['launch'] = launch
        store.put('controls', session.sid, {'subtype': 'initialize', 'generation': 1}, 'initialize-one')
        async def no_settings():
            return None
        monkeypatch.setattr(session, 'verify_initial_settings', no_settings)
        frames = [init, response] if reverse else [response, init]
        emit(session, frames[0])
        assert store.generation_auth_entries(session.sid) == []
        emit(session, frames[1])
        entry, = store.generation_auth_entries(session.sid)
        expected = generation_auth_witness(launch, session.sid, 1, 'initialize-one', response, init)
        assert entry == {'generation': 1, 'started_at': 100.0, 'ended_at': None,
                         'initialize_request_id': 'initialize-one', 'auth_witness': expected}
        await asyncio.gather(*session.control_tasks)
    asyncio.run(scenario())


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('startup_transfer', [False, True])
def test_adoption_between_initialization_facts_keeps_the_generation_witness(
        store, reverse, startup_transfer, monkeypatch):
    async def scenario():
        host, session = host_session(store, initialize_request_id='initialize-one')
        launch, response, init = initialization(session.sid, 1)
        session.record['launch'] = launch
        (store.path(session.sid, 1, 'stdout').parent / 'launch.json').write_text(json.dumps(launch))
        store.put('controls', session.sid, {'subtype': 'initialize', 'generation': 1}, 'initialize-one')
        async def no_settings():
            return None
        monkeypatch.setattr(session, 'verify_initial_settings', no_settings)
        frames = [init, response] if reverse else [response, init]
        emit(session, frames[0])
        if startup_transfer:
            # An older writer had no tiny init proof; startup must transfer that partial fact while raw exists.
            session.record.pop('generation_init_auth', None)
            store.put('sessions', session.sid, session.record)
            store.db.execute("DELETE FROM meta WHERE key='phase2_control_backfill'")
            store.commit()
            store.phase2_control_schema()
        adopted = NativeSession(host, store.get('sessions', session.sid), session.process, None)
        host.sessions[session.sid] = adopted
        monkeypatch.setattr(adopted, 'verify_initial_settings', no_settings)
        original = Path.open
        def no_runtime_stdout(path, *args, **kwargs):
            mode = args[0] if args else kwargs.get('mode', 'r')
            if path.name == 'stdout.bin' and 'r' in mode:
                raise AssertionError('live auth completion must use retained control facts, not raw reads')
            return original(path, *args, **kwargs)
        monkeypatch.setattr(Path, 'open', no_runtime_stdout)
        with no_event_reads(store):
            emit(adopted, frames[1])
            entry, = store.generation_auth_entries(session.sid)
        assert entry['auth_witness'] == generation_auth_witness(
            launch, session.sid, 1, 'initialize-one', response, init)
        assert 'generation_init_auth' not in store.get('sessions', session.sid)
        await asyncio.gather(*session.control_tasks, *adopted.control_tasks)
    asyncio.run(scenario())


def test_generation_rollover_preserves_witness_before_record_overwrite(store):
    sid = str(uuid.uuid4())
    old = record(sid, account=account('first'))
    store.put('sessions', sid, old)
    launch, response, init = initialization(sid, 1, label='first')
    witness = generation_auth_witness(launch, sid, 1, 'initialize-one', response, init)
    store.upsert_generation_auth(sid, 1, 100.0, None, 'initialize-one', witness)
    new = record(sid, 2, account=account('second'), context_generation_started_at=200.0)
    observed = []
    store.record_hook = lambda *args: observed.append(store.generation_auth_entries(sid)[0])
    with store.batch():
        store.stamp_generation_end(sid, 1, 200.0)
        store.put('sessions', sid, new)
    assert observed[0]['ended_at'] == 200.0
    assert observed[0]['auth_witness'] == witness
    assert store.get('sessions', sid)['account']['label'] == 'second'
    source = inspect.getsource(Host.launch)
    assert source.index('stamp_generation_end') < source.index("self.store.put('sessions', sid, record)",
                                                             source.index('stamp_generation_end'))


@pytest.mark.parametrize('generations', [1, 3])
def test_startup_backfills_every_generation_including_current_one(store, generations):
    sid = str(uuid.uuid4())
    store.put('sessions', sid, record(sid, generations, context_generation_started_at=100.0 * generations))
    expected = {g: retained(store, sid, g, 100.0 * g, f'account-{g}') for g in range(1, generations + 1)}
    store.db.execute("DELETE FROM meta WHERE key='phase2_control_backfill'")
    store.commit()
    root = store.root
    store.db.close()
    store.db = sqlite3.connect(root / 'host.sqlite3')
    store.db.row_factory = sqlite3.Row
    store.phase2_control_schema()
    entries = store.generation_auth_entries(sid)
    assert [entry['generation'] for entry in entries] == list(range(1, generations + 1))
    for entry in entries:
        gen = entry['generation']
        assert entry['auth_witness'] == expected[gen]
        assert entry['started_at'] == 100.0 * gen
        assert entry['ended_at'] == (100.0 * (gen + 1) if gen < generations else None)
    with no_event_reads(store):
        store.phase2_control_schema()  # the startup marker prevents another history scan


def test_pretruncation_helper_and_usage_cross_account_need_no_event_or_stdout_reads(store, monkeypatch):
    sid = str(uuid.uuid4())
    current = record(sid, 2, account=account('second'), context_generation_started_at=200.0,
                     auth={'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty',
                           'subscriptionType': 'max', 'apiKey': False})
    store.put('sessions', sid, current)
    expected = retained(store, sid, 1, 100.0, 'first')
    with no_event_reads(store):
        entry = ensure_generation_auth_witness(store, store.path(sid, 1, 'stdout').parent, sid, 1,
                                               started_at=100.0, ended_at=200.0)
    assert entry['auth_witness'] == expected
    store.db.execute('DROP TABLE events')
    store.commit()
    original = Path.open
    def no_stdout(path, *args, **kwargs):
        if path.name == 'stdout.bin':
            raise AssertionError('usage must not open retained stdout')
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', no_stdout)
    with no_event_reads(store):
        assert ensure_generation_auth_witness(store, store.path(sid, 1, 'stdout').parent, sid, 1) == entry
    rows = usage.read_host(store.root / 'host.sqlite3', since=90.0)
    before, after = usage.usage_generation(rows[sid], 150.0), usage.usage_generation(rows[sid], 250.0)
    assert before['account']['label'] == 'first' and after['account']['label'] == 'second'
    assert usage.auth_kind(before) == usage.auth_kind(after) == 'confirmed_max'


@pytest.mark.parametrize('change', ['request', 'api_key', 'foreign', 'child', 'conflict'])
def test_auth_witness_never_manufactures_verified_route(change):
    sid = str(uuid.uuid4())
    launch, response, init = initialization(sid, 1)
    if change == 'request':
        response['response']['request_id'] = 'other'
    elif change == 'api_key':
        response['response']['response']['apiKey'] = 'present'
    elif change == 'foreign':
        init['session_id'] = str(uuid.uuid4())
    elif change == 'child':
        init['parent_tool_use_id'] = 'agent'
    else:
        response['response']['response']['account']['auth_conflict'] = True
    assert generation_auth_witness(launch, sid, 1, 'initialize-one', response, init) == {}


def test_inputs_indexed_paging_missing_and_forgotten_endpoints(store):
    sid = str(uuid.uuid4())
    store.put('sessions', sid, record(sid))
    for i in range(6):
        with store.batch():
            store.admit_receipt(sid, f'input-{i}', {'generation': 1, 'original': f'exact {i}',
                'message_uuid': f'input-{i}', 'status': 'accepted', 'stamp': {'kind': 'operator'}})
    with no_event_reads(store):
        first = store.inputs(sid, 'input-0', 'input-5', limit=2)
        second = store.inputs(sid, 'input-0', 'input-5', first['next_after_seq'], limit=2)
        third = store.inputs(sid, 'input-0', 'input-5', second['next_after_seq'], limit=2)
        assert [item['id'] for p in (first, second, third) for item in p['inputs']] == [f'input-{i}' for i in range(1, 6)]
        assert first['has_more'] and second['has_more'] and not third['has_more']
        assert all(item['read'] is True for item in first['inputs'])
        assert store.inputs(sid, 'unknown', 'input-5')['complete'] is False
        store.db.execute('DELETE FROM receipts WHERE sid=? AND mid=?', (sid, 'input-5'))
        assert store.inputs(sid, 'input-0', 'input-5')['complete'] is False
        assert store.inputs('missing')['complete'] is False
        store.put('sessions', sid, record(sid, archived={'at': 1}))
        assert store.inputs(sid)['complete'] is False
    plan = ' '.join(str(tuple(row)) for row in store.db.execute(
        'EXPLAIN QUERY PLAN SELECT mid FROM receipts WHERE sid=? AND queued=1 AND accepted_seq>? '
        'AND accepted_seq<=? ORDER BY accepted_seq', (sid, 0, 5)))
    assert 'receipts_by_accepted' in plan


def test_adoption_resolves_unwritten_from_queued_receipts_and_pending_coordinates(store):
    host, session = host_session(store)
    queued = {'message_uuid': 'queued', 'generation': 1, 'original': 'one', 'status': 'accepted'}
    with store.batch():
        store.admit_receipt(session.sid, 'queued', queued)
    store.put('receipts', session.sid, {'message_uuid': 'never', 'generation': 1,
                                      'original': 'two', 'status': 'accepted'}, 'never')
    with no_event_reads(store):
        adoption.resolve_unwritten(store, session.sid, 1)
        assert store.get('receipts', session.sid, 'queued')['status'] == 'uncertain'
        assert store.get('receipts', session.sid, 'never')['status'] == 'withheld'
        frame = {'type': 'control_request', 'request_id': 'open', 'request': {'subtype': 'dialog'}}
        emit(session, frame)
        pending = json.loads(store.db.execute('SELECT pending_native_requests_json FROM sessions WHERE sid=?',
                                             (session.sid,)).fetchone()[0])
        assert set(pending) == {'open'}
        entry = pending['open']
        assert entry['length'] > 0
        assert adoption.committed_frame(session, entry['cursor'])[0] == frame
        session.update(pending_native_requests={})
        assert adoption.committed_frame(session, entry['cursor']) is None
        store.workflowy_invocation_put(session.sid, 1, {'invocation_id': 'call', 'signature': []},
                                      outcome={'state': 'done'})
        assert adoption.invocation_facts(store, session.sid, 1)[1] == [{'state': 'done'}]


def test_writer_commits_closed_generation_atomically(store, monkeypatch):
    from claude_headless import close_task
    async def scenario():
        host, session = host_session(store, close_reason='forced')
        session.process.end_input = lambda: None
        monkeypatch.setattr(close_task, 'effect_started', lambda *args, **kwargs: None)
        monkeypatch.setattr(close_task, 'start', lambda *args, **kwargs: None)
        session.writes.put_nowait('close_input')
        session.writes.put_nowait(None)
        await session.writer()
        assert session.input_ended.is_set()
        assert store.db.execute('SELECT stdin_closed_generation FROM sessions WHERE sid=?',
                                (session.sid,)).fetchone()[0] == 1
        assert store.db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND kind='stdin_closed'",
                                (session.sid,)).fetchone()[0] == 1
    asyncio.run(scenario())


def background_frame(tool_id='tool', command='sleep 60', *, name='Bash'):
    return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'id': tool_id, 'name': name,
             'input': {'command': command, 'run_in_background': True}}]}}


@pytest.mark.parametrize('task_first', [False, True])
def test_startup_transfers_active_input_and_lifecycle_without_record_tool_binding(store, task_first):
    host, session = host_session(store, background_tasks={
        'task': {'task_id': 'task', 'run_id': 'run', 'tool_input': {'command': 'old preview ' * 1000}}})
    assistant = background_frame(command='sleep 60; ' + ' ' * 2000 + 'date -u')
    lifecycle = {'type': 'system', 'subtype': 'task_started', 'task_id': 'task', 'run_id': 'run',
                 'tool_use_id': 'tool', 'is_backgrounded': True}
    for event in ([lifecycle, assistant] if task_first else [assistant, lifecycle]):
        raw = (json.dumps(event) + '\n').encode()
        with store.batch():
            offset = store.append_bytes(session.sid, 1, 'stdout', raw)
            store.event(session.sid, 1, 'native_frame', {key: event.get(key) for key in ('type', 'subtype')},
                        stream='stdout', offset=offset, length=len(raw))
    assert store.get_background_task_input(session.sid, 1, 'tool') is None
    store.db.execute("DELETE FROM meta WHERE key='phase2_control_backfill'")
    store.commit()
    store.phase2_control_schema()
    with no_event_reads(store):
        item = store.get_background_task_input(session.sid, 1, task_id='task', run_id='run')
        assert item['tool_use_id'] == 'tool' and len(json.loads(item['input_raw'])['command']) > 2000
        assert 'tool_input' not in store.get('sessions', session.sid)['background_tasks']['task']


@pytest.mark.parametrize('task_first', [False, True])
def test_background_full_inputs_correlate_both_orders_and_keep_record_lean(store, task_first):
    host, session = host_session(store)
    task = {'type': 'system', 'subtype': 'task_started', 'task_id': 'task', 'run_id': 'run',
            'tool_use_id': 'tool', 'is_backgrounded': True, 'description': 'long summary ' * 1000}
    frame = background_frame(command='echo ' + 'x' * 20000)
    with no_event_reads(store):
        for item in ([task, frame] if task_first else [frame, task]):
            emit(session, item)
        direct = store.get_background_task_input(session.sid, 1, 'tool')
        correlated = store.get_background_task_input(session.sid, 1, task_id='task', run_id='run')
        assert direct == correlated
        assert len(json.loads(direct['input_raw'])['command']) == 20005
        assert len(json.dumps(session.record['background_tasks']).encode()) <= 1024
        assert 'tool_input' not in json.dumps(session.record['background_tasks'])
        assert host.background_task_input(session.record['execution_id'], 1, 'tool')['available'] is True
        plan = ' '.join(row[3] for row in store.db.execute(
            'EXPLAIN QUERY PLAN SELECT * FROM background_task_inputs WHERE sid=? AND generation=? '
            'AND task_id=? AND run_id IS ?', (session.sid, 1, 'task', 'run')))
        assert 'background_task_inputs_by_task' in plan
    store.put('sessions', session.sid, {**session.record, 'owner': 'gone'})
    assert store.get_background_task_input(session.sid, 1, 'tool') is None
    assert store.db.execute('SELECT pending_native_requests_json FROM sessions WHERE sid=?',
                            (session.sid,)).fetchone()[0] is None


def test_background_input_and_first_turn_facts_roll_back_with_the_native_read(store):
    host, session = host_session(store)
    raw = (json.dumps(background_frame()) + '\n').encode()
    with pytest.raises(RuntimeError, match='fixture rollback'):
        with store.batch():
            offset = store.append_bytes(session.sid, 1, 'stdout', raw)
            session.frame(raw, offset, len(raw))
            assert store.get_background_task_input(session.sid, 1, 'tool') is not None
            raise RuntimeError('fixture rollback')
    session.restore_committed()
    with no_event_reads(store):
        assert store.get_background_task_input(session.sid, 1, 'tool') is None
        assert channels.stream_end(store, session.sid, 1, 'stdout') == 0
        assert store.db.execute('SELECT first_turn_at FROM sessions WHERE sid=?',
                                (session.sid,)).fetchone()[0] is None


def test_background_utf8_byte_check_oversize_and_forget_membership(store):
    host, session = host_session(store)
    exact = '{"command":"' + 'x' * (65536 - len('{"command":""}')) + '"}'
    frame = background_frame()
    text = json.dumps(frame).replace(json.dumps(frame['message']['content'][0]['input']), exact)
    with store.batch():
        store.capture_background_inputs(session.sid, 1, json.loads(text), text, {})
    assert len(store.get_background_task_input(session.sid, 1, 'tool')['input_raw'].encode()) == 65536
    emit(session, background_frame('oversize', '雪' * 23000))
    item = store.get_background_task_input(session.sid, 1, 'oversize')
    assert item['oversize'] == 1 and item['input_raw'] is None
    assert host.background_task_input(session.record['execution_id'], 1, 'oversize')['available'] is False
    with pytest.raises(sqlite3.IntegrityError):
        store.db.execute('UPDATE background_task_inputs SET input_raw=? WHERE tool_use_id=?',
                         ('雪' * 23000, 'tool'))
    store.db.rollback()
    assert 'background_task_inputs' in FORGET_TABLES and 'task_inputs' not in FORGET_TABLES
    assert not {'task_inputs', 'task_inputs_uncovered'} & {row[0] for row in store.db.execute('SELECT name FROM sqlite_master')}
    assert not hasattr(Store, 'mark_task_inputs_complete') and not hasattr(Host, 'tool_snapshot')


def test_exited_generation_drain_never_reinserts_background_inputs(store, monkeypatch):
    host, session = host_session(store, owner='gone', state='exited')
    session.process.returncode = 0
    def no_capture(*args, **kwargs):
        raise AssertionError('an exited generation must not recreate active task inputs while draining')
    monkeypatch.setattr(store, 'capture_background_inputs', no_capture)
    emit(session, background_frame())
    assert store.get_background_task_input(session.sid, 1, 'tool') is None


def test_retained_inputs_accept_json_escaped_surrogate_tool_and_task_ids(store):
    host, session = host_session(store)
    tool, task, run = 'tool-\ud800', 'task-\ud801', 'run-\ud802'
    event = background_frame(tool)
    text = json.dumps(event)  # retain the actual JSON escape bytes, not an invalid UTF-8 string
    with store.batch():
        store.capture_background_inputs(session.sid, 1, event, text, {})
        store.correlate_background_inputs(session.sid, 1, {task: {'tool_use_id': tool, 'run_id': run}})
    direct = store.get_background_task_input(session.sid, 1, tool)
    assert direct['tool_use_id'] == tool
    assert store.get_background_task_input(session.sid, 1, task_id=task, run_id=run) == direct


def test_readonly_ipc_registration_reader_and_stop_dispatch(store):
    host, session = host_session(store)
    emit(session, background_frame())
    for verb, params in [('inputs', {'execution_id': session.record['execution_id']}),
                         ('background_task_input', {'execution_id': session.record['execution_id'],
                                                    'generation': 1, 'tool_use_id': 'tool'})]:
        assert verb in reader.READER_VERBS and verb in claude_host.STATUS_METHODS
        host.stopping = True
        with no_event_reads(store):
            direct = asyncio.run(host.dispatch({'method': verb, 'params': params}))
            shim = reader.read_host(store, {})
            assert reader.complete(shim.dispatch({'method': verb, 'params': params})) == direct


def test_feed_pages_and_background_consumers_use_only_new_ipc(store):
    from claude_headless import observations
    from engine.meta.feeds import HostClaude
    import oc_doorbells
    host, session = host_session(store)
    emit(session, background_frame(command='sleep 60; ' + ' ' * 2000 + 'date -u'))
    for i in range(5):
        with store.batch():
            store.admit_receipt(session.sid, f'mid-{i}', {'original': 'text', 'message_uuid': f'mid-{i}',
                'generation': 1, 'status': 'accepted', 'stamp': {'kind': 'operator'}})
    calls = []
    def call(method, **params):
        calls.append((method, dict(params)))
        params.pop('wait', None)
        if method == 'inputs':
            params['limit'] = 2
        return asyncio.run(host.dispatch({'method': method, 'params': params}))
    feed = HostClaude()
    feed._call = call
    with no_event_reads(store):
        inputs, complete = feed.inputs(session.record['execution_id'], 'mid-0', 'mid-4', after=1_000_000.0)
        assert complete and [item['id'] for item in inputs] == [f'mid-{i}' for i in range(1, 5)]
        assert len(calls) == 2 and all(method == 'inputs' for method, _ in calls)
        assert feed.inputs(session.record['execution_id'], 'forgotten', 'mid-4')[1] is False
        source, reason = observations.full_task_input(host, session, {'tool_use_id': 'tool'})
        assert reason is None and len(source['input']['command']) > 2000
        preview, command, note = oc_doorbells.task_input(SimpleNamespace(call=call),
            session.record, {'tool_use_id': 'tool'})
        assert preview['name'] == 'Bash' and command == source['input']['command'] and note == ''
        assert calls[-1][0] == 'background_task_input'
    # Explicit oversize is unavailable to both consumers, never a cropped command fallback.
    emit(session, background_frame('large', '雪' * 23000))
    source, reason = observations.full_task_input(host, session, {'tool_use_id': 'large'})
    assert source is None and 'oversize' in reason
    assert oc_doorbells.task_input(SimpleNamespace(call=call), session.record,
                                  {'tool_use_id': 'large'})[:2] == (None, None)


def test_archive_measurement_knows_dedicated_input_payload(store, monkeypatch):
    import oc_archive
    host, session = host_session(store)
    emit(session, background_frame())
    monkeypatch.setattr(oc_archive, 'FORGET_TABLES', ('background_task_inputs',))
    totals, missing = oc_archive.table_totals(store.db, [session.sid], payload=True)
    assert not missing and totals['background_task_inputs']['rows'] == 1
    assert totals['background_task_inputs']['bytes'] == len(
        store.get_background_task_input(session.sid, 1, 'tool')['input_raw'].encode())


def test_pre_cutover_observation_cursor_never_blocks_the_same_executed_input(store, monkeypatch):
    from claude_headless import observations
    from claude_headless.host import witness
    async def scenario():
        host, session = host_session(store, background_level_known=True)
        session.process.pid = os.getpid()
        proof = session.record['process_witness'] = witness(os.getpid())
        emit(session, background_frame())
        task = {'task_id': 'task', 'run_id': 'run', 'tool_use_id': 'tool', 'task_type': 'local_bash'}
        session.update(background_tasks={'task': task})
        source, reason = observations.full_task_input(host, session, task)
        assert reason is None
        legacy_source = {**source, 'cursor': 'old-store:123'}
        oid = observations.identity('claude', session.record['execution_id'], 1, 'task', 'run')
        row = {'observation_id': oid, 'status': 'armed', 'detachable': True, 'source': legacy_source,
               'owner': {'backend': 'claude', 'session': session.record['execution_id'], 'generation': 1,
                         'task_id': 'task', 'run_id': 'run', 'tool_use_id': 'tool'},
               'owner_process': proof, 'process_binding': 'exact_shell',
               'processes': [{'witness': proof, 'argv': ['sleep', '60']}]}
        ledger = observations.ObservationLedger(host)
        with no_event_reads(store):
            assert ledger.retirement_refusal(session, [row]) is None
            changed = {**row, 'source': {**legacy_source, 'input': {'command': 'touch real-work'}}}
            assert 'evidence changed' in ledger.retirement_refusal(session, [changed])
            ledger.save(row, 'fixture_observation')
            monkeypatch.setattr(observations, 'task_processes', lambda *args: (row['processes'], None))
            monkeypatch.setattr(session, 'control', lambda subtype, request, request_id: {
                'request_id': request_id, 'generation': 1, 'status': 'pending'})
            answer = await ledger.stop(oid, authority='fixture explicit switch')
        assert answer['status'] == 'stop_uncertain'
    asyncio.run(scenario())


def test_claude_phase_cache_probe_never_opens_the_host_database(store, tmp_path, monkeypatch):
    import oc_telemetry
    transcript = tmp_path / 'native.jsonl'
    transcript.write_text('{}\n')
    monkeypatch.setattr(oc_telemetry, 'transcript_path', lambda *args: transcript)
    def no_database(*args, **kwargs):
        raise AssertionError('Claude phase cache invalidation must not open the host database')
    monkeypatch.setattr(oc_telemetry.sqlite3, 'connect', no_database)
    row = {'backend': 'claude', 'sid': 'cc-' + str(uuid.uuid4()), 'host_db': str(store.root / 'host.sqlite3')}
    first = oc_telemetry.probe(SimpleNamespace(), row)
    assert first[-1] == 'phases unavailable'
    transcript.write_text('{}\n{}\n')
    assert oc_telemetry.probe(SimpleNamespace(), row) != first


def test_cutover_removes_nonconversation_fallbacks_and_trim():
    import oc_telemetry
    from claude_headless import observations
    from engine.meta import feeds
    import oc_doorbells
    for function in (channels.stream_end, Host.index_raw_gaps, Host.empty_conversation_proved,
                     Host.reconcile_pending_inputs, adoption.resolve_unwritten, adoption.build,
                     adoption.committed_frame, observations.full_task_input, feeds.HostClaude.inputs,
                     oc_doorbells.task_input, usage.read_host, oc_telemetry.probe):
        source = inspect.getsource(function)
        assert not re.search(r'\b(?:from|join)\s+events\b', source, re.IGNORECASE)
        assert 'task_inputs WHERE' not in source and 'tool_snapshot' not in source
    for symbol in ('_replayed', '_walk_start', '_replay_complete', '_replay_revision'):
        assert not hasattr(feeds, symbol)
    assert not hasattr(usage, '_retained_auth')
    assert not hasattr(oc_telemetry, 'claude_phase_steps')
    source = (SCRIPTS / 'oc_telemetry.py').read_text()
    assert source.count('phases unavailable') >= 2
    assert (SCRIPTS / 'usage_db_phases.py').is_file()
    assert callable(oc_telemetry.agy_steps)
    # Keep Phase 3 and Phase 4 artifacts intact.
    for name in ('projector.py', 'rows.py'):
        assert (SCRIPTS / 'claude_headless' / name).is_file()
    ast.parse(source)
