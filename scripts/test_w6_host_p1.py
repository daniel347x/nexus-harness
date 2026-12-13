"""Direct-Sol Phase 1 acceptance: inert stores, exact control IPC and branch-only retirement."""
import ast
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import host_enums
from claude_headless.host import Host, NativeSession
from claude_headless.store import Store, FORGET_TABLES, RECOVERY_KEEP_SECONDS, encode_incident
from claude_headless.supervision import Supervisor
from claude_headless import syncer

SCRIPTS = Path(__file__).parent
DEAD = {'permissions', 'incidents', 'watch_coverage', 'watch_notices', 'row_sets', 'events', 'working_store',
        'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'inventory_duplicates_seen'}
FLAGS = ('acknowledged', 'delivered', 'started', 'completed', 'withheld', 'status',
         'superseded_by_recovery', 'released_by_reconnect', 'released_by_operator', 'released_as_stale')


def record(sid, **values):
    return {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': 1,
            'state': 'ready', 'owner': 'host', 'role': 'Manager', 'initialized': True,
            'pending_message_uuids': [], 'pending_escalations': [], **values}


@pytest.fixture
def store(tmp_path):
    value = Store(tmp_path / 'state')
    try:
        yield value
    finally:
        value.db.close()


def legacy(root, *, receipt=True, v2=False):
    """A pre-cutover database, including an open Manager alert and unrelated dead junk."""
    original = '  exact original\r\n雪\t\u0000line\n'
    store = Store(root)
    db = store.db
    sid, mid = str(uuid.uuid4()), str(uuid.uuid4())
    body = {'incident_id': 'open-alert', 'execution_id': 'cc-' + sid, 'native_uuid': sid,
            'generation': 1, 'time': 123.25, 'category': 'auth', 'message_uuids': [mid],
            'detail': {'native': 'exact detail'}, 'escalation': {'status': 'pending', 'target': 'Dan'},
            'handler': 'alert_no_retry', 'source_cursor': 'original source'}
    db.execute('CREATE TABLE incidents(sid TEXT,rid TEXT,body TEXT,PRIMARY KEY(sid,rid))')
    db.execute('INSERT INTO incidents VALUES (?,?,?)',
               (sid, 'open-alert', json.dumps(encode_incident(body, None) if v2 else body)))
    db.execute('INSERT INTO incidents VALUES (?,?,?)', (sid, 'junk', '{"category":"junk"}'))
    for table in DEAD - {'incidents'}:
        db.execute(f'CREATE TABLE {table}(body TEXT)')
        db.execute(f'INSERT INTO {table} VALUES (?)', ('junk bytes',))
    store.put('sessions', sid, record(sid, pending_escalations=['open-alert']))
    cursor = f'{store.identity}:27'  # a legacy intent coordinate; the event log itself is dead in Phase 3
    db.execute('DROP TABLE receipts')
    db.execute('CREATE TABLE receipts(sid TEXT,mid TEXT,body TEXT NOT NULL,PRIMARY KEY(sid,mid))')
    if receipt:
        db.execute('INSERT INTO receipts VALUES (?,?,?)', (sid, mid, json.dumps({
            'message_uuid': mid, 'original': original, 'submitted': original, 'accepted_at': 42.5,
            'intent_cursor': cursor,
            'status': 'accepted', **{flag: {'exact': flag} for flag in FLAGS if flag != 'status'}})))
    db.execute("INSERT OR REPLACE INTO meta VALUES ('stream_ends_through','999')")
    db.commit()
    store.db.close()
    return sid, mid, original, cursor, body


@pytest.mark.parametrize('v2', [False, True])
def test_direct_v1_drop_and_open_escalation_transfer(tmp_path, v2):
    root = tmp_path / 'state'
    sid, mid, original, cursor, alert = legacy(root, v2=v2)
    store = Store(root)
    try:
        tables = {row[0] for row in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not DEAD & tables
        assert {'agy_sessions', 'agy_sends', 'agy_sources', 'agy_delivery', 'agy_live', 'agy_events',
                'background_task_inputs', 'escalations', 'workflowy_invocations',
                'receipts', 'stream_ends'} <= tables
        assert 'agy_records' not in tables
        assert store.db.execute("SELECT value FROM meta WHERE key='stream_ends_through'").fetchone() is None
        assert store.incident(sid, 'open-alert') == {**alert, 'disposition': None, 'resolved_at': None}
        assert store.incident(sid, 'junk') is None
        assert store.db.execute('SELECT COUNT(*) FROM escalations').fetchone()[0] == 1
        assert [r['name'] for r in store.db.execute('PRAGMA table_info(agy_sessions)')][:4] == [
            'host_uuid', 'execution_id', 'native_session_id', 'native_tier_name']
        assert [r['name'] for r in store.db.execute('PRAGMA table_info(agy_live)')] == [
            'host_uuid', 'generation', 'kind', 'record_key', 'body_json']
        assert not hasattr(Store, 'migrate_typed_columns')
        assert not hasattr(Store, 'permission') and not hasattr(Store, 'incidents')
    finally:
        store.db.close()


def legacy_incident(sid, rid, **values):
    """The baseline attention body, retaining its original identity, detail and clock."""
    return {'incident_id': rid, 'execution_id': 'cc-' + sid, 'native_uuid': sid,
            'generation': 1, 'time': 123.25, 'category': 'reconstruction_failed',
            'detail': {'message': 'Original diagnostic 雪', 'session': sid},
            'escalation': {'status': 'pending', 'target': 'Dan'}, **values}


def legacy_incidents(root, records, incidents):
    """Seed v1 directly, before any current Store has created or migrated its schema."""
    root.mkdir()
    with sqlite3.connect(root / 'host.sqlite3') as db:
        db.execute('CREATE TABLE sessions(sid TEXT PRIMARY KEY,record TEXT NOT NULL)')
        db.execute('CREATE TABLE incidents(sid TEXT,rid TEXT,body TEXT,PRIMARY KEY(sid,rid))')
        db.executemany('INSERT INTO sessions VALUES (?,?)', records.items())
        db.executemany('INSERT INTO incidents VALUES (?,?,?)', [
            (sid, rid, json.dumps(body, ensure_ascii=False) if isinstance(body, dict) else body)
            for sid, rid, body in incidents])


def assert_session_scoped_escalations(db):
    columns = list(db.execute('PRAGMA table_info(escalations)'))
    assert [row['name'] for row in sorted(columns, key=lambda row: row['pk']) if row['pk']] == ['sid', 'id']
    assert [row['name'] for row in db.execute('PRAGMA index_info(escalations_by_session)')] == ['sid', 'status']


def resolve_shared_escalations(store, sids, rid):
    """Use the real singular readers and resolver, without a live host or native process."""
    host = SimpleNamespace(store=store, sessions={}, changed=asyncio.Event(),
                           state=lambda sid: store.get('sessions', sid))
    supervisor = Supervisor(host, clock=lambda: 500.5)
    first, second = sids
    before = store.incident(second, rid)
    assert supervisor.resolve_incident(first, rid, 'Handled first session')['resolved_at'] == 500.5
    assert store.incident(second, rid) == before
    assert store.incident(first, rid)['disposition'] == 'Handled first session'
    assert store.get('sessions', first)['pending_escalations'] == []
    assert store.get('sessions', second)['pending_escalations']
    supervisor.resolve_incident(second, rid, 'Handled second session')
    assert store.incident(second, rid)['disposition'] == 'Handled second session'
    assert store.incident(first, rid)['disposition'] == 'Handled first session'
    assert {row[0] for row in store.db.execute('SELECT status FROM escalations')} == {'resolved'}


@pytest.mark.parametrize('rid', [
    hashlib.sha256(json.dumps([1, 'reconstruction_failed', None, None], sort_keys=True).encode()).hexdigest(),
    'adoption-1-lock_held', 'root-search-hook-1-default', 'undecodable-session-record',
], ids=['baseline-hash', 'adoption', 'root-search', 'undecodable'])
@pytest.mark.parametrize('duplicate', [False, True], ids=['single', 'duplicate-pending'])
def test_cutover_session_scoped_legacy_escalation_identity(tmp_path, rid, duplicate):
    root = tmp_path / 'legacy'
    sids = [str(uuid.uuid4()), str(uuid.uuid4())]
    records = {sid: json.dumps(record(sid, pending_escalations=[rid] * (2 if duplicate else 1))) for sid in sids}
    bodies = {sid: legacy_incident(sid, rid) for sid in sids}
    legacy_incidents(root, records, [(sid, rid, bodies[sid]) for sid in sids])
    store = Store(root)
    try:
        assert_session_scoped_escalations(store.db)
        assert dict(store.db.execute('SELECT sid,record FROM sessions')) == records
        assert store.db.execute('SELECT COUNT(*) FROM escalations').fetchone()[0] == 2
        for sid in sids:
            assert store.incident(sid, rid) == {**bodies[sid], 'disposition': None, 'resolved_at': None}
        resolve_shared_escalations(store, sids, rid)
    finally:
        store.db.close()


@pytest.mark.parametrize('writer', ['store', 'supervisor'])
def test_live_session_scoped_explicit_escalation_identity(store, writer):
    sids, rid = [str(uuid.uuid4()), str(uuid.uuid4())], 'adoption-1-lock_held'
    host = SimpleNamespace(store=store, sessions={}, changed=asyncio.Event())
    supervisor = Supervisor(host, clock=lambda: 123.25)
    for sid in sids:
        rec = record(sid, pending_escalations=[rid] if writer == 'store' else [])
        store.put('sessions', sid, rec)
        if writer == 'store':
            store.put('escalations', sid, legacy_incident(sid, rid), rid)
        else:
            alert = supervisor.incident(rec, 'reconstruction_failed', attention=True, key=rid,
                                        detail={'session': sid})
            assert supervisor.incident(rec, 'reconstruction_failed', attention=True, key=rid) == (
                store.incident(sid, rid))
            assert alert['incident_id'] == rid
    assert store.db.execute('SELECT COUNT(*) FROM escalations').fetchone()[0] == 2
    assert {store.incident(sid, rid)['native_uuid'] for sid in sids} == set(sids)
    resolve_shared_escalations(store, sids, rid)


@pytest.mark.parametrize('abort', [False, True], ids=['commit', 'rollback'])
def test_existing_global_escalation_key_upgrade_is_atomic_and_lossless(tmp_path, monkeypatch, abort):
    root = tmp_path / 'legacy'
    root.mkdir()
    rows = [('open', 'one', 'auth', 'open', '{"detail":{"exact":"雪"}}', 12.25, None),
            ('done', 'two', 'auth', 'resolved', '{"disposition":"Handled"}', 2.5, 10.75),
            (None, 'three', 'auth', 'open', '{}', 3.5, None)]
    with sqlite3.connect(root / 'host.sqlite3') as db:
        db.execute('CREATE TABLE escalations(id TEXT PRIMARY KEY,sid TEXT NOT NULL,kind TEXT NOT NULL,'
                   "status TEXT NOT NULL CHECK(status IN ('open','resolved')),"
                   'detail_json TEXT NOT NULL CHECK(json_valid(detail_json)),created_at REAL NOT NULL,resolved_at REAL)')
        db.execute('CREATE INDEX escalations_by_session ON escalations(sid,status)')
        db.executemany('INSERT INTO escalations VALUES (?,?,?,?,?,?,?)', rows)
    original = sqlite3.connect
    if abort:
        def connect(*args, **kwargs):
            db = original(*args, **kwargs)
            db.set_authorizer(lambda action, name, *_: sqlite3.SQLITE_DENY
                              if action == sqlite3.SQLITE_DROP_TABLE and name == 'escalations' else sqlite3.SQLITE_OK)
            return db
        monkeypatch.setattr(sqlite3, 'connect', connect)
        with pytest.raises(sqlite3.DatabaseError):
            Store(root)
        with original(root / 'host.sqlite3') as db:
            assert list(db.execute('SELECT * FROM escalations ORDER BY rowid')) == rows
            assert {row[1]: row[5] for row in db.execute('PRAGMA table_info(escalations)')}['sid'] == 0
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='escalations_new'").fetchone()
        monkeypatch.setattr(sqlite3, 'connect', original)
    for _ in range(2):
        store = Store(root)
        try:
            assert_session_scoped_escalations(store.db)
            assert [tuple(row) for row in store.db.execute('SELECT * FROM escalations ORDER BY rowid')] == rows
        finally:
            store.db.close()


def test_fresh_session_scoped_escalation_schema_is_idempotent(tmp_path):
    for _ in range(2):
        store = Store(tmp_path / 'state')
        try:
            assert_session_scoped_escalations(store.db)
        finally:
            store.db.close()


@pytest.mark.parametrize('damaged', [
    ('{', b'\xff\xfe'), ('[1, 2]', 'null'), ('42', '"Not an object"'),
    ('{}'.encode('utf-16'), None),
], ids=['json-and-utf8', 'array-and-null', 'number-and-string', 'utf16-and-missing'])
def test_cutover_preserves_undecodable_and_host_wide_attention(tmp_path, damaged):
    root = tmp_path / 'legacy'
    sids = [str(uuid.uuid4()), str(uuid.uuid4())]
    records = {sid: raw for sid, raw in zip(sids, damaged) if raw is not None}
    rid = 'undecodable-session-record'
    bodies = [(sid, rid, legacy_incident(sid, rid, time=101.25 + index)) for index, sid in enumerate(sids)]
    bodies.append(('', 'host-crash', legacy_incident('', 'host-crash',
                  category='group_sync_machine_crash', time=99.125)))
    excluded = [
        ('', 'acknowledged', legacy_incident('', 'acknowledged', escalation={'status': 'acknowledged'})),
        ('', 'resolved', legacy_incident('', 'resolved', escalation={'status': 'resolved'})),
        ('', 'disposition', legacy_incident('', 'disposition', disposition='Already handled')),
        ('', 'notice', legacy_incident('', 'notice', escalation=None)),
        ('', 'bad-json', '{'), ('', 'bad-utf8', b'\xff\xfe'),
        ('', 'bad-shape', '[]'), ('', 'missing-fields', {'escalation': {'status': 'pending'}}),
    ]
    legacy_incidents(root, records, bodies + excluded)
    store = Store(root)
    try:
        assert dict(store.db.execute('SELECT sid,record FROM sessions')) == records
        assert not store.db.execute("SELECT 1 FROM sqlite_master WHERE name='incidents'").fetchone()
        rows = {(row['sid'], row['id']): row for row in store.db.execute('SELECT * FROM escalations')}
        assert set(rows) == {(sid, key) for sid, key, _ in bodies}
        assert len(rows) == 3
        for sid, key, body in bodies:
            row = rows[sid, key]
            assert (row['kind'], row['status'], row['created_at'], row['resolved_at']) == (
                body['category'], 'open', body['time'], None)
            assert json.loads(row['detail_json']) == body
            assert store.incident(sid, key) == {**body, 'disposition': None, 'resolved_at': None}
    finally:
        store.db.close()


def test_straddling_receipts_backfill_exact_read_boundary(tmp_path):
    root = tmp_path / 'state'
    sid, mid, original, cursor, _ = legacy(root)
    store = Store(root)
    try:
        row = store.db.execute('SELECT * FROM receipts WHERE sid=? AND mid=?', (sid, mid)).fetchone()
        body = json.loads(row['body'])
        sha = hashlib.sha256(original.encode('utf-8')).hexdigest()
        assert body['original'] == original and body['submitted'] is None
        assert row['queued'] == 1 and row['accepted_seq'] == int(cursor.rsplit(':', 1)[-1])
        assert row['created_at'] == 42.5 and row['body_sha256'] == sha
        read = store.get('receipts', sid, mid)
        assert read['original'].encode() == read['submitted'].encode() == original.encode()
        assert read['body_sha256'] == sha
        assert read == store.get_receipt(sid, mid) == store.receipts(sid)[0]
        for flag in FLAGS:
            assert read[flag] == ('accepted' if flag == 'status' else {'exact': flag})
        assert int(store.meta_get('receipt_seq')) >= row['accepted_seq']
    finally:
        store.db.close()


def test_backfill_cursor_and_never_queued_receipts(tmp_path):
    root = tmp_path / 'state'
    sid, mid, _, _, _ = legacy(root, receipt=False)
    con = sqlite3.connect(root / 'host.sqlite3')
    con.executemany('INSERT INTO receipts VALUES (?,?,?)', [
        (sid, mid, json.dumps({'original': 'one', 'submitted': 'different', 'intent_cursor': 'old:900'})),
        (sid, 'never', json.dumps({'original': '', 'submitted': '', 'status': 'withheld'})),
    ])
    con.commit()
    con.close()
    store = Store(root)
    try:
        rows = {r['mid']: r for r in store.db.execute('SELECT * FROM receipts')}
        assert rows[mid]['accepted_seq'] == 900 and rows[mid]['queued'] == 1
        assert rows['never']['accepted_seq'] is None and rows['never']['queued'] == 0
        assert store.get_receipt(sid, mid)['submitted'] == 'different'
        assert int(store.meta_get('receipt_seq')) == 900
    finally:
        store.db.close()


def test_atomic_drop_and_receipt_recreate_rollback(tmp_path, monkeypatch):
    root = tmp_path / 'state'
    legacy(root)
    def fail(body):
        raise OSError('injected receipt failure')
    monkeypatch.setattr(Store, '_receipt_storage', staticmethod(fail))
    with pytest.raises(OSError, match='injected'):
        Store(root)
    con = sqlite3.connect(root / 'host.sqlite3')
    try:
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert DEAD <= tables and 'receipts_new' not in tables
        assert [r[1] for r in con.execute('PRAGMA table_info(receipts)')] == ['sid', 'mid', 'body']
        assert con.execute('SELECT COUNT(*) FROM escalations').fetchone()[0] == 0
        assert con.execute("SELECT value FROM meta WHERE key='stream_ends_through'").fetchone() == ('999',)
    finally:
        con.close()


def test_receipt_counter_atomic_admission_and_no_duplicate_bytes(store):
    sid, mid = 'sid', 'mid'
    body = {'original': 'same\r\n雪', 'submitted': 'same\r\n雪', 'status': 'accepted'}
    old = store.meta_get('receipt_seq')
    with pytest.raises(RuntimeError):
        with store.batch():
            store.admit_receipt(sid, mid, body)
            raise RuntimeError('abort admission')
    assert store.get_receipt(sid, mid) is None and store.meta_get('receipt_seq') == old
    with store.batch():
        first = store.admit_receipt(sid, mid, body)
    store.put('receipts', sid, {**store.get_receipt(sid, mid), 'completed': True}, mid)
    row = store.db.execute('SELECT * FROM receipts').fetchone()
    assert row['queued'] == 1 and row['accepted_seq'] == first
    assert json.loads(row['body'])['submitted'] is None
    with store.batch():
        assert store.admit_receipt(sid, 'next', body) == first + 1


def test_live_singular_incident_resolve_and_health(tmp_path):
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock',
                    launch_builder=lambda *a, **k: None, auth_check=lambda: None)
        sid = str(uuid.uuid4())
        rec = record(sid)
        host.store.put('sessions', sid, rec)
        try:
            notice = host.supervisor.incident(rec, 'notice', attention=False)
            assert notice['category'] == 'notice' and host.store.incident(sid, notice['incident_id']) is None
            alert = host.supervisor.incident(rec, 'auth', attention=True, detail={'message': 'exact'})
            health = await host.dispatch({'method': 'health'})
            assert health['open_escalations'] == 1 and health['open_escalation_sessions'] == ['cc-' + sid]
            assert {'incident', 'resolve_incident'} <= set(health['implemented'])
            assert not {'incidents', 'permission_receipt', 'subscribe'} & set(health['implemented'])
            read = await host.dispatch({'method': 'incident', 'params': {
                'execution_id': 'cc-' + sid, 'incident_id': alert['incident_id']}})
            assert read['detail'] == {'message': 'exact'} and read['resolved_at'] is None
            assert read['disposition'] is None
            answer = await host.dispatch({'method': 'resolve_incident', 'params': {
                'execution_id': 'cc-' + sid, 'incident_id': alert['incident_id'], 'disposition': 'handled'}})
            assert answer['disposition'] == 'handled' and answer['resolved_at'] is not None
            assert not host.state(sid)['pending_escalations']
            assert (await host.dispatch({'method': 'health'}))['open_escalations'] == 0
            assert await host.dispatch({'method': 'receipt', 'params': {
                'execution_id': 'cc-' + sid, 'message_uuid': str(uuid.uuid4())}}) is None
            mid = str(uuid.uuid4())
            original = '\t exact\r\n雪\u0000'
            host.store.put('receipts', sid, {
                'original': original, 'submitted': original, **{flag: flag for flag in FLAGS}}, mid)
            wire = json.loads(json.dumps(await host.dispatch({'method': 'receipt', 'params': {
                'execution_id': 'cc-' + sid, 'message_uuid': mid}})))
            assert wire['original'].encode() == wire['submitted'].encode() == original.encode()
            assert wire['body_sha256'] == hashlib.sha256(original.encode()).hexdigest()
            assert all(wire[flag] == flag for flag in FLAGS)
            # The indexed session include must use the same exact read boundary as receipt IPC.
            from claude_headless.catalog import questions
            rec['last_input_uuid'] = mid
            host.store.put('sessions', sid, rec)
            included = questions.session(host.store.db, id='cc-' + sid, include=['last_receipt'])['last_receipt']
            assert included == wire
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def inert_session(store, sid, generation=1):
    """No service or native process: exercise the real admission and permission owners."""
    host = SimpleNamespace(store=store, root=store.root, changed=asyncio.Event(), sessions={},
                           monotonic=lambda: 100.0, syncer=None, observer_switch=None, stopping=False)
    host.supervisor = Supervisor(host, clock=lambda: 1000.0)
    rec = record(sid, generation=generation)
    store.path(sid, generation, 'stdin').parent.mkdir(parents=True, exist_ok=True)
    session = NativeSession(host, rec, SimpleNamespace(returncode=None), None)
    host.sessions[sid] = session
    store.put('sessions', sid, rec)
    return host, session


def test_native_send_is_atomic_before_enqueue_and_exactly_idempotent(store, monkeypatch):
    async def scenario():
        sid, mid = str(uuid.uuid4()), str(uuid.uuid4())
        host, session = inert_session(store, sid)
        original = '\t exact original\r\n雪\n'
        answer = await session.send(mid, original, original)
        assert answer == store.get_receipt(sid, mid)
        row = store.db.execute('SELECT * FROM receipts WHERE sid=? AND mid=?', (sid, mid)).fetchone()
        assert row['queued'] == 1 and row['accepted_seq'] > 0
        assert json.loads(row['body'])['submitted'] is None
        assert session.writes.qsize() == 1 and not store.db.in_transaction
        seq, version = store.meta_get('receipt_seq'), store.commit_seq
        assert await session.send(mid, original, original) == answer
        assert (seq, version) == (store.meta_get('receipt_seq'), store.commit_seq)
        assert session.writes.qsize() == 1
        # The same admitted identity remains an exact-byte binding, not a new input.
        with pytest.raises(ValueError, match='different'):
            await session.send(mid, original + 'changed', original)
        session.pending.clear()
        session.record['pending_message_uuids'] = []
        def fail(*args, **kwargs):
            assert store.depth and store.db.in_transaction
            raise OSError('injected enqueue failure')
        monkeypatch.setattr(session, 'enqueue', fail)
        next_mid = str(uuid.uuid4())
        with pytest.raises(OSError, match='enqueue'):
            await session.send(next_mid, 'different submission', 'different original')
        assert store.get_receipt(sid, next_mid) is None
        assert store.meta_get('receipt_seq') == seq and session.writes.qsize() == 1
    asyncio.run(scenario())


def test_native_permission_memory_and_workflowy_warm_adoption(store):
    async def scenario():
        sid = str(uuid.uuid4())
        host, session = inert_session(store, sid)
        def request(rid, tool):
            event = {'type': 'control_request', 'request_id': rid, 'request': {
                'subtype': 'can_use_tool', 'tool_name': tool, 'tool_use_id': rid + '-tool',
                'input': {'verb': 'read', 'params': {'exact': '雪'}}}}
            return event, json.dumps(event, ensure_ascii=False)
        event, text = request('ordinary', 'Read')
        session.permission(event, text, store.cursor(0))
        response = session._permission_decision('ordinary')['response_raw']
        session.permission(event, text, store.cursor(0))
        assert session._permission_decision('ordinary')['response_raw'] == response
        assert not store.workflowy_invocation_facts(sid, 1)[0]
        event, text = request('workflowy', 'mcp__workflowy__node')
        session.permission(event, text, store.cursor(0))
        decision = session._permission_decision('workflowy')
        key = decision['workflowy_invocation']['invocation_id']
        assert len(store.workflowy_invocation_facts(sid, 1)[0]) == 1
        warm = NativeSession(host, dict(session.record), SimpleNamespace(returncode=None), None)
        warm.permission(event, text, store.cursor(0))
        assert warm._permission_decision('workflowy')['response_raw'] == decision['response_raw']
        assert warm._permission_decision('workflowy')['workflowy_invocation']['invocation_id'] == key
        _, fresh = inert_session(store, sid, generation=2)
        fresh.permission(event, text, store.cursor(0))
        assert fresh._permission_decision('workflowy')['workflowy_invocation']['invocation_id'] != key
        assert all(isinstance(identity, tuple) and identity[:2] == (sid, 1)
                   for identity in warm.permission_decisions)
    asyncio.run(scenario())


def test_workflowy_active_generation_storage_and_retirement(store):
    sid = 'sid'
    invocation = {'invocation_id': 'nxi1-test', 'tool_use_id': 'tool',
                  'signature': [None, 'mcp__workflowy__node', '{"verb":"read"}'],
                  'input_raw': '{"verb":"read"}', 'state': 'pending', 'intent': 'invoke'}
    decision = {'request_id': 'request', 'request_cursor': store.cursor(0),
                'request_hash': 'exact hash', 'response_raw': '{"exact":true}',
                'decision_generation': 1, 'workflowy_invocation': invocation}
    store.workflowy_invocation_put(sid, 1, invocation, decision=decision)
    outcome = {'invocation_id': 'nxi1-test', 'tool_use_id': 'tool', 'state': 'resolved'}
    store.workflowy_invocation_put(sid, 1, invocation, outcome=outcome)
    assert store.workflowy_invocation_facts(sid, 1) == ([decision], [outcome])
    store.workflowy_invocation_put(sid, 2, invocation, decision=decision)
    store.put('controls', sid, {'generation': 1, 'response': {'ok': True}, 'status': 'success'}, 'answered')
    store.put('controls', sid, {'generation': 1, 'status': 'pending'}, 'pending')
    store.retire_generation(sid, 1)
    assert store.workflowy_invocation_facts(sid, 1) == ([], [])
    assert store.workflowy_invocation_facts(sid, 2)[0]
    assert store.get('controls', sid, 'answered') is None
    assert store.get('controls', sid, 'pending') is not None
    assert {'workflowy_invocations', 'escalations'} <= set(FORGET_TABLES)
    assert not DEAD & set(FORGET_TABLES)


@pytest.mark.parametrize('batched', [False, True])
def test_committed_session_closure_retires_generation_control_rows(store, batched):
    from contextlib import nullcontext
    invocation = {'invocation_id': 'nxi1-closed', 'signature': [], 'input_raw': '{}'}
    store.workflowy_invocation_put('closed', 1, invocation)
    store.put('controls', 'closed', {'generation': 1, 'status': 'success'}, 'terminal')
    with store.batch() if batched else nullcontext():
        store.put('sessions', 'closed', record('closed', owner='gone', state='exited'))
    assert not store.workflowy_invocation_facts('closed', 1)[0]
    assert store.db.execute('SELECT COUNT(*) FROM workflowy_invocations').fetchone()[0] == 0
    assert store.get('controls', 'closed', 'terminal') is None


def test_receipt_status_flags_reach_batch_read_boundary(store, monkeypatch):
    import oc_claude
    from engine.seats.batch import _host_receipt
    sid = 'sid'
    fake = SimpleNamespace(call=lambda *a, **k: store.get_receipt(sid, 'mid'))
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: fake)
    store.put('receipts', sid, {'original': 'x', 'submitted': 'x', 'withheld': True, 'status': 'withheld'}, 'mid')
    assert _host_receipt('cc-' + sid, 'mid') == 'absent'
    for flag in ('acknowledged', 'delivered', 'started', 'completed'):
        body = {'original': 'x', 'submitted': 'x', 'withheld': True, 'status': 'withheld', flag: True}
        store.put('receipts', sid, body, 'mid')
        assert _host_receipt('cc-' + sid, 'mid') == 'accepted'


def test_wo4_unchanged_frame_has_zero_commit_and_hooks(store):
    store.agy_put('execution', 'one', {'state': 'ready'})
    text = json.dumps(store.agy_get('execution', 'one'), ensure_ascii=False)
    before = store.commit_seq, store.agy_version(), store.db.total_changes
    wakes, syncs, sql = [], [], []
    store.agy_card_hook, store.sync_hook = wakes.append, syncs.append
    store.db.set_trace_callback(sql.append)
    assert store.agy_put_encoded([('execution', 'one', '', text, None)]) == 0
    store.db.set_trace_callback(None)
    assert before == (store.commit_seq, store.agy_version(), store.db.total_changes)
    assert not wakes and not syncs and not any(s in ('BEGIN', 'COMMIT') for s in sql)


def test_batched_versions_intra_frame_changes_and_post_commit_wake(store):
    trace, wakes = [], []
    store.db.set_trace_callback(trace.append)
    def wake(sid):
        assert not store.depth or not store.db.in_transaction
        wakes.append(sid)
    store.agy_card_hook = wake
    start = store.agy_version()
    puts = [
        host_enums.AgyEncodedPut('execution', 'a', '', '{"state":"ready"}', ('p', 's', None)),
        ('control', 'a', 'r', '{"status":"pending"}', None),
        ('execution', 'b', '', '{"state":"ready"}', ('p', 's', None)),
        ('control', 'a', 'r', '{"status":"success"}', None),
        ('control', 'a', 'r', '{"status":"pending"}', None),
    ]
    with store.batch(defer_sync=True):
        assert store.agy_put_encoded(puts) == 5
        assert not wakes
    assert wakes == ['a', 'b'] and store.agy_version() == start + 2
    assert sum("UPDATE agy_meta SET value=CAST(value AS INTEGER)+" in s for s in trace) == 1
    assert store.agy_get('control', 'a', 'r')['status'] == 'pending'
    assert store.agy_records_version('a') == 4
    before = list(wakes)
    with pytest.raises(RuntimeError):
        with store.batch():
            store.agy_put('control', 'a', {'status': 'error'}, 'r')
            raise RuntimeError('rollback')
    assert wakes == before and store.agy_get('control', 'a', 'r')['status'] == 'pending'


@pytest.mark.parametrize('state', ['starting', 'running', 'stopping', 'failed'])
def test_created_hook_defers_only_running(state):
    value = object.__new__(syncer.Syncer)
    value.state = state
    made = []
    value._made = lambda *paths: made.extend(paths)
    assert value._created_hook(Path('/capture')) is (state == 'running')
    assert made == ([Path('/capture')] if state == 'running' else [])


@pytest.mark.parametrize('deferred', [False, True])
def test_created_capture_directory_hook_and_inline_fallback(store, monkeypatch, deferred):
    import claude_headless.store as module
    calls, offered = [], []
    monkeypatch.setattr(module, 'sync_directory', calls.append)
    store.created_hook = lambda path: offered.append(path) or deferred
    path = store.root / 'capture.bin'
    store.agy_raw_append(path, 0, b'exact')
    assert offered == [store.root]
    assert calls == ([] if deferred else [store.root])
    assert path.read_bytes() == b'exact'


def test_observer_frame_roundtrip_is_typed_v1_without_columns():
    from claude_headless.agy_observer_worker import encode_frame, decode_frame, _PREFIX
    frame = {'puts': [host_enums.AgyEncodedPut('source', 'sid', '1', '{"exact":"雪"}', None)],
             'raw': None, 'files': [], 'keys': [], 'units': ['observation'], 'oversize': False}
    wire = encode_frame({}, frame)
    header_size, payload_size = _PREFIX.unpack(wire[:_PREFIX.size])
    header = json.loads(wire[_PREFIX.size:_PREFIX.size + header_size])
    payload = wire[_PREFIX.size + header_size:]
    assert len(payload) == payload_size
    decoded = decode_frame(header, payload)
    assert decoded['puts'] == frame['puts'] and decoded['puts'][0].cols is None


def test_control_ttls_are_bounded_and_preserve_open_facts(store):
    now = 200 * 86400.0
    store.put('sessions', 'closed', record('closed', owner='gone', state='exited', exited_at=now - 31 * 86400))
    store.put('sessions', 'live', record('live'))
    for sid in ('closed', 'live'):
        store.put('receipts', sid, {'original': 'x', 'submitted': 'x', 'accepted_at': 1}, 'mid')
    store.put('escalations', 'closed', {'category': 'auth', 'time': 1, 'resolved_at': now - 31 * 86400}, 'done')
    store.put('escalations', 'live', {'category': 'auth', 'time': 1}, 'open')
    store.put('quota_checks', '', {'detected_at': now - 91 * 86400}, 'old')
    store.put('quota_checks', '', {'detected_at': now}, 'new')
    store.agy_event('neon', 1, 'native hook', {})
    store.db.execute('UPDATE agy_events SET time=?', (now - 31 * 86400,))
    store.db.commit()
    first = store.expire_control_step(now)
    assert first == {'receipts': 1, 'escalations': 1, 'quota_checks': 1, 'agy_events': 1}
    store.expire_control_step(now)
    assert store.get_receipt('closed', 'mid') is None
    assert store.get_receipt('live', 'mid') is not None
    assert store.incident('live', 'open') is not None and store.incident('closed', 'done') is None
    assert store.get('quota_checks', '', 'new') is not None
    assert RECOVERY_KEEP_SECONDS == 7 * 86400


@pytest.mark.parametrize('legacy,canonical', host_enums.AGY_EXECUTION_STATE_ALIASES.items())
def test_canonical_states_accept_legacy_reads(legacy, canonical):
    assert host_enums.normalize_agy_execution_state(legacy) == canonical
    assert host_enums.normalize_agy_execution_state(canonical) == canonical


@pytest.mark.parametrize('answer', [
    None, {'ok': False, 'coverage': {'store': 'ok'}, 'data': {'sessions': []}},
    {'ok': True, 'coverage': {'store': 'unknown_coverage'}, 'data': {'sessions': []}},
    {'ok': True, 'coverage': {'store': 'ok'}, 'data': {}},
])
def test_prune_and_trim_reference_seam_is_fail_closed(answer):
    import history_trim as trim
    references, error = trim._reference_state(lambda: answer)
    assert error and not references


def test_room_reference_reader_closes_owned_store_on_error(monkeypatch):
    import history_trim as trim
    from engine.room import Room
    closed = []
    def failed():
        raise OSError('unreadable Room')
    room = SimpleNamespace(store=SimpleNamespace(close=lambda: closed.append(True)),
                           active_session_references=failed)
    monkeypatch.setattr(Room, 'open', lambda: room)
    assert trim._reference_state()[1]
    assert closed == [True]


@pytest.mark.parametrize('problem', ['references', 'escalations'])
def test_host_pruner_refuses_unreadable_guard_before_any_delete(problem):
    import history_host_prune as hp
    calls = []
    health = {'open_escalations': 0, 'open_escalation_sessions': []}
    if problem == 'escalations':
        health = {}
    def call(method, **kwargs):
        calls.append(method)
        assert method == 'health'
        return health
    con = sqlite3.connect(':memory:')
    try:
        with pytest.raises(RuntimeError, match='unreadable'):
            hp.prune_host(
                con, SimpleNamespace(), sources=SimpleNamespace(), host=SimpleNamespace(call=call),
                pins=SimpleNamespace(standing=lambda: {'state': 'ok', 'pins': {}}), ledger={},
                keeps={'conversations': {}, 'targets': [], 'error': None}, relay=set(), persisted=set(),
                now=1_800_000_000_000, dry_run=True,
                active_refs={'ok': False} if problem == 'references' else {
                    'ok': True, 'coverage': {'store': 'ok'}, 'data': {'sessions': []}})
        assert calls == ['health']
    finally:
        con.close()


@pytest.mark.parametrize('activity', [None, 1_700_000_000_000])
def test_first_launch_is_a_floor_even_with_missing_or_old_activity(activity):
    import history_host_prune as hp
    now = 1_800_000_000_000
    adapter = SimpleNamespace(activity=lambda row: activity, launched=lambda row: now - 1000)
    assert hp._within_grace(adapter, {}, now, 15)


def test_slim_stdlib_enums_have_no_dead_schema_authority():
    for name in ('HOST_SCHEMA_VERSION', 'ROWS_SCHEMA_VERSION', 'EVENT_INTENT_KINDS', 'PERMISSION_BEHAVIORS',
                 'AGY_RECORD_KINDS', 'ROW_SCOPE_KINDS', 'ROW_SET_STATUSES', 'ColumnSpec', 'TABLE_COLUMNS',
                 'split_row_scope', 'extract_agy_columns', 'extract_table_columns',
                 '_events', '_permissions', '_watch_notices', '_rows', '_row_diagnostics', '_row_sets'):
        assert not hasattr(host_enums, name)
    tree = ast.parse(Path(host_enums.__file__).read_text())
    assert {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)} <= {'dataclasses', 'typing'}
    assert host_enums.ESCALATION_STATUSES == ('open', 'resolved')
    assert host_enums.AgyEncodedPut('execution', 'sid', '', '{}', None).cols is None


def test_phase1_production_reader_writer_and_preservation_contract():
    agy = (SCRIPTS / 'claude_headless/antigravity.py').read_text()
    assert "state='setup failed'" not in agy and "state='closing failed start'" not in agy
    assert "state='observer gap'" not in agy
    assert "self.event('ACP frame'" not in agy and "self.event('native stderr'" not in agy
    assert "'native hook'" in agy
    for filename in ('engine/door.py', 'oc_agy.py', 'oc_steer.py'):
        source = (SCRIPTS / filename).read_text()
        assert 'closing_failed_start' in source and 'closing failed start' in source
    for filename in ('app.js', 'm.js', 'sessions.js'):
        source = (SCRIPTS.parent / 'transcription-pane/static' / filename).read_text()
        assert "'setup_failed'" in source and "'setup failed'" in source
    assert 'def seed_readback(' in (SCRIPTS / 'claude_headless/host.py').read_text()
    assert 'def _seed(' in (SCRIPTS / 'engine/meta/closes.py').read_text()
    assert 'def _reclaim_working_store_step(' in (SCRIPTS / 'claude_headless/host.py').read_text()
    assert 'forget_neon' in (SCRIPTS / 'history_host_prune.py').read_text()
    for filename in ('history_host_prune.py', 'history_trim.py'):
        source = (SCRIPTS / filename).read_text()
        assert 'active_session_references' in source and 'first_launched_at' in source
        assert 'escalation' in source


def test_neon_fixture_reaches_ready_without_frame_event_copies(tmp_path):
    """Use the real offline peer with a fixture-only observation budget and owned-process cleanup."""
    from test_agy_runtime import Harness
    async def scenario():
        rig = Harness(tmp_path)
        try:
            await rig.start()
            try:
                async with asyncio.timeout(15):
                    _, session = await rig.launch()
            except TimeoutError:
                facts = [{key: row.get(key) for key in (
                    'state', 'terminal_error', 'start_failure', 'protocol_unknown_reason', 'owner')}
                         for row in rig.host.store.agy_records('execution')]
                raise AssertionError(f'offline Neon readiness did not complete: {facts}') from None
            assert session.record['state'] == 'ready'
            assert rig.host.store.db.execute(
                "SELECT COUNT(*) FROM agy_events WHERE kind IN ('ACP frame','native stderr')").fetchone()[0] == 0
        finally:
            # These are only this fixture's explicitly spawned local peer processes, not host policy.
            for session in list(rig.host.antigravity.sessions.values()):
                process = session.process
                if process is not None and process.returncode is None:
                    process.terminate()
                    await asyncio.wait_for(process.wait(), 5)
            if rig.serving is not None:
                rig.serving.cancel()
                await asyncio.gather(rig.serving, return_exceptions=True)
            rig.host.store.db.close()
            os.close(rig.host.host_lock)
    asyncio.run(scenario())


def test_restore_proof_observes_singular_open_escalations_without_live_services():
    from history_restore_proof import Proof
    calls = []
    def call(method, **params):
        calls.append((method, params))
        if method == 'state':
            return {'pending_escalations': ['open', 'absent']}
        if method == 'incident':
            return {'incident_id': 'open'} if params['incident_id'] == 'open' else None
        if method == 'recoveries':
            return [{'recovery_id': 'retained'}]
        raise AssertionError(method)
    proof = object.__new__(Proof)
    proof.cc_key, proof.host = 'claude:cc-fixture', SimpleNamespace(call=call)
    assert proof.host_observations() == {
        'incidents': [{'incident_id': 'open'}], 'recoveries': [{'recovery_id': 'retained'}]}
    assert [method for method, _ in calls] == ['state', 'incident', 'incident', 'recoveries']


def test_metadata_only_legacy_receipt_still_exposes_all_read_boundary_fields(store):
    store.put('receipts', 'sid', {'status': 'withheld', 'withheld': True}, 'mid')
    receipt = store.get_receipt('sid', 'mid')
    assert receipt['original'] is None and receipt['submitted'] is None
    assert receipt['body_sha256'] == hashlib.sha256(b'').hexdigest()
    assert receipt['withheld'] and receipt['status'] == 'withheld'
