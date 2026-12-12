"""Direct-Sol Phase 3 acceptance: retire Claude conversation storage, keep control and memory."""
import ast
import asyncio
import inspect
import importlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless.auth_witness import generation_auth_witness
from claude_headless.host import Host, NativeSession
from claude_headless.store import FORGET_TABLES, Store, private_dir
from claude_headless import reader
import claude_host
import oc_claude_usage
import session_display

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'transcription-pane'))
import claude_live
from claude_reader import ClaudeReader, ReaderError

DEAD = ('events', 'working_store', 'rows', 'row_parts', 'row_keys', 'row_diagnostics',
        'row_incidents', 'row_sets', 'inventory_duplicates_seen')


@pytest.fixture
def store(tmp_path):
    result = Store(tmp_path / 'state')
    try:
        yield result
    finally:
        result.db.close()


def row(sid, generation=1, **extra):
    return {'execution_id': 'cc-' + sid, 'native_uuid': sid, 'generation': generation,
            'owner': 'gone', 'state': 'exited', 'role': 'Manager', 'cwd': '/fixture',
            'pending_message_uuids': [], 'pending_escalations': [],
            'context_generation_started_at': 100.0, **extra}


def retained(store, sid, generation=1, label='one'):
    folder = private_dir(private_dir(store.root / sid) / f'g{generation:06d}')
    request = f'initialize-{generation}'
    launch = {'session_id': sid, 'effort': 'high',
              'account': {'label': label, 'epoch': 1, 'identity': label + '@example.test'}}
    reply = {'type': 'control_response', 'response': {'request_id': request, 'subtype': 'success',
             'response': {'account': {'apiProvider': 'firstParty', 'subscriptionType': 'max'}}}}
    init = {'type': 'system', 'subtype': 'init', 'session_id': sid, 'apiKeySource': 'none'}
    (folder / 'launch.json').write_text(json.dumps(launch))
    os.utime(folder / 'launch.json', (generation * 100.0, generation * 100.0))
    (folder / 'stdin.bin').write_text(json.dumps({'type': 'control_request', 'request_id': request,
                                               'request': {'subtype': 'initialize'}}) + '\n')
    (folder / 'stdout.bin').write_text(json.dumps(reply) + '\n' + json.dumps(init) + '\n')
    (folder / 'stderr.bin').write_bytes(b'unchanged stderr')
    witness = generation_auth_witness(launch, sid, generation, request, reply, init)
    return folder, witness


def host_for(store):
    host = Host.__new__(Host)
    host.store, host.root, host.syncer = store, store.root, None
    return host


@pytest.mark.parametrize('table', DEAD)
def test_direct_v1_drop_without_read_or_migration(tmp_path, table):
    root = private_dir(tmp_path / 'legacy')
    db = sqlite3.connect(root / 'host.sqlite3')
    db.execute(f'CREATE TABLE {table}(unreadable_legacy_payload BLOB)')
    db.execute(f"INSERT INTO {table} VALUES (X'FFFFFFFF')")
    db.execute('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT)')
    for key in ('rows_projection', 'rows_projection_running', 'working_store_revision'):
        db.execute('INSERT INTO meta VALUES (?,?)', (key, 'obsolete'))
    db.commit()
    db.close()
    (root / 'rows.sqlite3').write_bytes(b'obsolete derived data')
    (root / 'rows.sqlite3.bad-operator-keeps').write_bytes(b'operator cleanup only')
    opened = Store(root)
    try:
        names = {r[0] for r in opened.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not set(DEAD) & names
        assert not opened.db.execute("SELECT key FROM meta WHERE key IN "
            "('rows_projection','rows_projection_running','working_store_revision')").fetchall()
        assert not (root / 'rows.sqlite3').exists()
        assert (root / 'rows.sqlite3.bad-operator-keeps').read_bytes() == b'operator cleanup only'
    finally:
        opened.db.close()


def test_control_schema_and_forget_registry_survive(store):
    assert set(FORGET_TABLES) == {'receipts', 'controls', 'recoveries', 'results', 'stream_ends',
                               'workflowy_invocations', 'background_task_inputs', 'escalations'}
    names = {r[0] for r in store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(FORGET_TABLES) | {'sessions', 'observations', 'quota_checks', 'agy_sessions', 'agy_sends',
                               'agy_sources', 'agy_delivery', 'agy_live', 'agy_events'} <= names
    assert 'agy_records' not in names  # the joined Phase 4c control transfer has completed
    assert not set(DEAD) & names
    assert store.db.execute('PRAGMA journal_size_limit').fetchone()[0] == 64 * 1024 * 1024
    for symbol in ('event', 'event_head', 'retire_stream_batch', 'drop_inventory_duplicates',
                   'working_store_status', 'replay'):
        assert not hasattr(Store, symbol)


def test_read_and_cli_routes_have_no_conversation_verbs():
    retired = {'rows', 'rows_changed', 'row_witnesses', 'row_diagnostics', 'replay', 'working_store_status'}
    assert not retired & set(reader.READER_VERBS)
    assert not retired & set(claude_host.STATUS_METHODS)
    assert {'incident', 'inputs', 'background_task_input'} <= set(reader.READER_VERBS)
    assert not retired & set(claude_live.PaneHostClient.METHODS)
    from claude_headless.catalog.waits import HOLDS
    assert HOLDS == ('session', 'changes')
    assert not {'export_original', 'events', 'tool_step'} & set(reader.NEON_READER_OPERATIONS)


def test_removed_modules_and_row_beacons_are_gone():
    for file in ('scripts/claude_headless/projector.py', 'scripts/claude_headless/rows.py',
                 'scripts/claude_rows_compare.py', 'docs/architecture/opc-rows.md'):
        assert not (ROOT / file).exists()
    for parent in ('scripts', 'transcription-pane', 'manager-v2'):
        for path in (ROOT / parent).rglob('*.py'):
            if 'tests' in path.parts or path.name.startswith('test_'):
                continue
            for line in path.read_text().splitlines():
                if 'slice_labels=' in line:
                    assert 'opc-rows' not in line, str(path)


def test_display_has_one_home_and_no_pane_import_in_history():
    assert claude_live.host_row_fields is session_display.host_row_fields
    assert claude_live.normalize_agy_record is session_display.normalize_agy_record
    assert inspect.getmodule(claude_live.host_row_fields).__name__ == 'session_display'
    tree = ast.parse((ROOT / 'scripts/oc_history.py').read_text())
    assert not [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module == 'claude_live']
    for symbol in ('ClaudeFacade', 'PaneHostClient', 'HistoryRequestGone', '_OperationState',
                   'shared_history_read', 'HostGap', 'list_all', '_card_to_record',
                   'host_row_fields', 'normalize_agy_record'):
        assert hasattr(claude_live, symbol)
    for symbol in ('PaneReplaySource', 'StoredScope', 'LiveIndex', 'RowsIndex'):
        assert not hasattr(claude_live, symbol)


@pytest.mark.parametrize('module', [
    'server', 'history_archive', 'opencode_conversation', 'claude_launch', 'tools.pane_quiet',
])
def test_surviving_v1_imports_need_no_deleted_rows_module(module):
    assert importlib.import_module(module)


@pytest.mark.parametrize('role, labels, expected', [
    ('Manager', {}, 'manager'), ('worker', {'quick': True}, 'quick-worker'),
    ('worker', {'fork_source': 'conductor'}, 'conductor-fork'),
    ('worker', {'seat_role': 'lead'}, 'lead-seat'), ('helper', {}, 'helper'),
    ('conductor', {}, 'conductor'),
])
def test_pure_display_role_and_lineage_parity(role, labels, expected):
    sid = str(uuid.uuid4())
    record = row(sid, role=role, labels={**labels, 'manager_session': '[ap:ABC123]'})
    fields = session_display.host_row_fields(record)
    assert fields['uuid'] == sid
    assert fields['displayRole'] == expected
    assert fields['managerSession'] == '[ap:ABC123]'
    assert fields['title'] == sid
    assert claude_live.ClaudeFacade._display_role(record) == expected


def test_truncation_persists_witness_before_touching_bytes(store, monkeypatch):
    sid = str(uuid.uuid4())
    record = row(sid, exited_at=150.0)
    store.put('sessions', sid, record)
    folder, witness = retained(store, sid)
    kept = {name: (folder / name).read_bytes() for name in ('launch.json', 'stdin.bin', 'stderr.bin')}
    original = store.upsert_generation_auth
    observed = []
    def persist(*args, **kwargs):
        assert (folder / 'stdout.bin').stat().st_size > 0
        result = original(*args, **kwargs)
        other = sqlite3.connect(store.root / 'host.sqlite3')
        try:
            observed.extend(json.loads(other.execute(
                'SELECT prior_generations_json FROM sessions WHERE sid=?', (sid,)).fetchone()[0]))
        finally:
            other.close()
        return result
    monkeypatch.setattr(store, 'upsert_generation_auth', persist)
    assert asyncio.run(host_for(store).retire_generation_stdout(record, 1))
    assert observed[0]['auth_witness'] == witness
    assert (folder / 'stdout.bin').stat().st_size == 0
    assert all((folder / name).read_bytes() == data for name, data in kept.items())


@pytest.mark.parametrize('failure', ['no initialization', 'persistence failed', 'sync failed', 'open transaction'])
def test_missing_or_uncommitted_witness_never_truncates(store, monkeypatch, failure):
    sid = str(uuid.uuid4())
    record = row(sid)
    store.put('sessions', sid, record)
    folder, _ = retained(store, sid)
    if failure == 'no initialization':
        (folder / 'stdout.bin').write_bytes(b'no billing witness\n')
    before = (folder / 'stdout.bin').read_bytes()
    host = host_for(store)
    def broken(*args, **kwargs):
        raise sqlite3.OperationalError('synthetic persistence failure')
    if failure == 'persistence failed':
        monkeypatch.setattr(store, 'upsert_generation_auth', broken)
    if failure == 'sync failed':
        async def failed_sync():
            raise OSError('synthetic sync failure')
        host.syncer = SimpleNamespace(durable=failed_sync)
    if failure == 'open transaction':
        with store.batch():
            assert not asyncio.run(host.retire_generation_stdout(record, 1))
    else:
        assert not asyncio.run(host.retire_generation_stdout(record, 1))
    assert (folder / 'stdout.bin').read_bytes() == before


@pytest.mark.parametrize('current', [2, 1000001])
def test_startup_reclaims_ended_and_prior_but_not_current_live_stdout(store, current):
    sid = str(uuid.uuid4())
    record = row(sid, generation=current, owner='host', state='ready',
                 context_generation_started_at=current * 100.0)
    store.put('sessions', sid, record)
    one, _ = retained(store, sid, current - 1)
    two, _ = retained(store, sid, current)
    asyncio.run(host_for(store).cleanup_ended_stdout())
    assert one.joinpath('stdout.bin').stat().st_size == 0
    assert two.joinpath('stdout.bin').stat().st_size > 0
    assert len(store.generation_auth_entries(sid)) == 1
    assert store.generation_auth_entries(sid)[0]['started_at'] == (current - 1) * 100.0
    assert store.generation_auth_entries(sid)[0]['ended_at'] == current * 100.0


def test_cross_account_usage_survives_stdout_removal(store):
    sid = str(uuid.uuid4())
    record = row(sid, generation=3, context_generation_started_at=300.0)
    store.put('sessions', sid, record)
    for generation, label, started in ((1, 'personal', 100.0), (2, 'work', 200.0)):
        folder, witness = retained(store, sid, generation, label)
        store.upsert_generation_auth(sid, generation, started, started + 50, f'initialize-{generation}', witness)
        assert asyncio.run(host_for(store).retire_generation_stdout(record, generation))
        (folder / 'stdout.bin').unlink()
    result = oc_claude_usage.read_host(store.root / 'host.sqlite3')[sid]
    assert oc_claude_usage.usage_generation(result, 120.0)['account']['label'] == 'personal'
    assert oc_claude_usage.usage_generation(result, 220.0)['account']['label'] == 'work'
    for at in (120.0, 220.0):
        assert oc_claude_usage.auth_kind(oc_claude_usage.usage_generation(result, at)) == 'confirmed_max'
    with pytest.raises(ValueError) as error:
        store.raw(store.cursor(12))
    assert getattr(error.value, 'code', None) == 'raw_unavailable'
    assert store.raw_frames([store.cursor(12)])['skipped'][0]['reason'] == 'raw-unavailable'


def native_facade(tmp_path):
    sid = str(uuid.uuid4())
    project = tmp_path / 'projects' / '-fixture'
    project.mkdir(parents=True)
    records = [
        {'type': 'user', 'uuid': str(uuid.uuid4()), 'parentUuid': None,
         'sessionId': sid, 'version': 'synthetic-v1', 'origin': {'kind': 'human'},
         'message': {'role': 'user', 'content': 'Remember this exact question.'}},
    ]
    records.append({'type': 'assistant', 'uuid': str(uuid.uuid4()), 'parentUuid': records[0]['uuid'],
                    'sessionId': sid, 'version': 'synthetic-v1',
                    'message': {'role': 'assistant', 'content': 'The memory stays intact.'}})
    (project / (sid + '.jsonl')).write_text(''.join(json.dumps(r) + '\n' for r in records))
    native = ClaudeReader([{'id': 'fixture', 'root': str(project.parent), 'native': True}])
    calls = []
    def no_host_content(method, **params):
        calls.append(method)
        raise AssertionError('No host conversation IPC is allowed: ' + method)
    facade = claude_live.ClaudeFacade(native, SimpleNamespace(call=no_host_content), room=lambda *a, **k: {})
    state = row(sid, context={'state': 'measured', 'occupancy_tokens': 123,
                             'window_tokens': 200000, 'generation': 1, 'source': 'canonical card'})
    facade._authority_state = lambda *a, **k: state
    facade._target_fields = lambda target, execution, generation, state, archived: {
        'targetRef': target, 'executionId': execution, 'generation': generation,
        'source': 'host', 'sessionRef': facade._ref('session', (execution, generation)),
        'scopeRef': facade._ref('scope', (execution, generation, 'main'))}
    target = facade._ref('archive', ('cc-' + sid, 1))
    return facade, target, calls, project / (sid + '.jsonl')


def test_native_claude_events_and_refine_context_without_host_content_ipc(tmp_path):
    facade, target, calls, path = native_facade(tmp_path)
    page = facade.events(targetRef=target)
    assert [e['text'] for e in page['events']] == [
        'Remember this exact question.', 'The memory stays intact.']
    assert page['targetRef'] == target
    assert page['rowSource'] == 'native-transcript'
    assert page['contextReadout']['occupancy_tokens'] == 123
    assert not facade.summary_updates({}, page)
    context = facade.context(target, page['indexRevision'], historyMode='whole')
    assert 'Remember this exact question.' in context['text']
    assert 'The memory stays intact.' in context['text']
    assert context['targetRef'] == target
    assert not calls
    path.unlink()
    with pytest.raises(ReaderError):
        facade.context(target, page['indexRevision'], historyMode='whole')


def test_native_delta_uses_existing_tool_result_summary_join(tmp_path):
    import server
    facade, target, calls, path = native_facade(tmp_path)
    records = [json.loads(line) for line in path.read_text().splitlines()]
    records[-1]['message']['content'] = [
        {'type': 'tool_use', 'id': 'call-one', 'name': 'Read', 'input': {'file_path': '/fixture/file'}}]
    path.write_text(''.join(json.dumps(record) + '\n' for record in records))
    first = facade.events(targetRef=target)
    cursor = first['deltaCursor']
    result = {'type': 'user', 'uuid': str(uuid.uuid4()), 'parentUuid': records[-1]['uuid'],
              'sessionId': records[-1]['sessionId'], 'version': 'synthetic-v1',
              'message': {'role': 'user', 'content': [
                  {'type': 'tool_result', 'tool_use_id': 'call-one', 'content': 'native exact result'}]}}
    with path.open('a') as stream:
        stream.write(json.dumps(result) + '\n')
    for _ in range(10):
        delta = facade.events(targetRef=target, cursor=cursor, fileEpoch=first['fileEpoch'])
        if delta.get('status') not in ('indexing', 'validating'):
            break
    server.Handler._claude_summary_updates(SimpleNamespace(), facade, {'cursor': cursor}, delta)
    assert delta['summaryUpdates'][0]['id'] == 'call-one'
    assert delta['summaryUpdates'][0]['outputBytes'] == len(b'native exact result')
    assert not calls


def test_native_refine_keeps_the_existing_post_read_generation_check(tmp_path):
    facade, target, calls, _ = native_facade(tmp_path)
    page = facade.events(targetRef=target)
    original_state, original_context = facade._authority_state, facade.reader.context
    state = original_state('unused', 1)
    def current(execution, generation, archived=False):
        if state['generation'] != generation:
            raise ReaderError(409, 'stale-generation', 'generation changed during the native read')
        return state
    def raced(*args, **kwargs):
        result = original_context(*args, **kwargs)
        state['generation'] = 2
        return result
    facade._authority_state, facade.reader.context = current, raced
    with pytest.raises(ReaderError, match='generation changed during the native read'):
        facade.context(target, page['indexRevision'], historyMode='whole')
    assert not calls


def test_exit_rollover_vacuum_and_seed_readback_are_wired():
    exit_source = inspect.getsource(NativeSession.exited)
    assert exit_source.index('await asyncio.gather(self.tasks[1], self.tasks[2])') < exit_source.index(
        'await self.host.retire_generation_stdout') < exit_source.index('os.close(self.lock_fd)')
    assert 'await self.retire_generation_stdout' in inspect.getsource(Host.launch)
    assert 'await self.cleanup_ended_stdout' in inspect.getsource(Host.serve)
    assert callable(Host.seed_readback)
    reclaim = inspect.getsource(Host._reclaim_working_store_step)
    assert 'RECLAIM_IDLE_SECONDS' in reclaim and 'RECLAIM_TARGET_MS' in reclaim
    maintain = inspect.getsource(Host.maintain_once_slices)
    assert '_forgotten_observations_slice' in maintain and 'expire_finished_recovery' in maintain
    assert 'expire_control_step' in maintain
    from claude_headless.restart import RestartLifecycle
    compact = inspect.getsource(RestartLifecycle.compact_store)
    assert 'VACUUM' in compact and "'receipt_seq'" in compact
    assert 'rows.sqlite3' not in compact and 'working_store_revision' not in compact


def test_channel_stderr_retains_direct_checkpoint_without_an_event(store):
    sid = str(uuid.uuid4())
    state = row(sid, owner='host', state='ready')
    store.put('sessions', sid, state)
    class Stream:
        checkpoint = 0
        chunks = [b'native stderr', b'']
        async def read(self, size):
            return self.chunks.pop(0)
        def retained(self):
            return self.checkpoint
    stream = Stream()
    def update(**values):
        state.update(values)
        store.put('sessions', sid, state)
    session = SimpleNamespace(store=store, sid=sid, generation=1, record=state,
        process=SimpleNamespace(stderr=stream), host=SimpleNamespace(
            supervisor=SimpleNamespace(activity=lambda session: None)),
        on_channels=True, infrastructure_error=None, lost_bytes={'stderr': 0}, update=update)
    asyncio.run(NativeSession.stderr(session))
    assert stream.checkpoint == len(b'native stderr')
    assert store.db.execute('SELECT end FROM stream_ends WHERE sid=? AND stream=?',
                            (sid, 'stderr')).fetchone()[0] == stream.checkpoint


def test_direct_lifecycle_update_wakes_control_readers(store):
    sid = str(uuid.uuid4())
    state = row(sid, owner='host', state='ready')
    store.put('sessions', sid, state)
    changed = asyncio.Event()
    session = SimpleNamespace(store=store, sid=sid, record=state, settlement_probe=None,
        settled_since=None, host=SimpleNamespace(changed=changed, monotonic=time.monotonic, collector=None))
    NativeSession.update(session, ready=True)
    assert changed.is_set()
    assert store.get('sessions', sid)['ready'] is True


def test_offline_vacuum_preserves_identity_epoch_and_receipt_sequence(store):
    from claude_headless.restart import RestartLifecycle
    store.meta_set('store_epoch', '3')
    before = {key: store.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()[0]
              for key in ('identity', 'store_epoch', 'receipt_seq')}
    lifecycle = RestartLifecycle.__new__(RestartLifecycle)
    lifecycle.mode, lifecycle.root = 'guarded', store.root
    lifecycle.owner = SimpleNamespace(store=store)
    lifecycle.control, lifecycle.report = None, {'phases': {}}
    lifecycle.native_absence = lambda: None
    lifecycle.patch = lambda **values: None
    result = lifecycle.compact_store()
    assert result['state'] == 'completed'
    assert result['host']['after']['integrity_ok']
    assert result['host']['after']['receipt_seq'] == int(before['receipt_seq'])
    for key in before:
        assert store.db.execute('SELECT value FROM meta WHERE key=?', (key,)).fetchone()[0] == before[key]


def test_archive_measure_reads_the_actual_typed_control_schema(store):
    import oc_archive
    sid = str(uuid.uuid4())
    store.put('sessions', sid, row(sid, owner='host', state='ready'))
    store.db.execute('INSERT INTO workflowy_invocations VALUES (?,?,?,?,?,?,?)',
        (sid, 1, 'invocation', 'request', 'signature', '{"kept":"input"}', '{"outcomes":[]}'))
    detail = '{"category":"test","detail":{"text":"kept evidence"}}'
    store.db.execute('INSERT INTO escalations VALUES (?,?,?,?,?,?,?)',
                     ('incident', sid, 'test', 'open', detail, 123.0, None))
    store.commit()
    counts, missing = oc_archive.table_totals(store.db, [sid], payload=False)
    assert missing == []
    assert counts['workflowy_invocations'] == counts['escalations'] == 1
    measured, missing = oc_archive.table_totals(store.db, [sid], payload=True)
    assert missing == []
    assert measured['escalations'] == {'rows': 1, 'bytes': len(detail.encode())}
    assert measured['workflowy_invocations']['rows'] == 1
    assert measured['workflowy_invocations']['bytes'] == len(b'{"kept":"input"}{"outcomes":[]}')


@pytest.mark.parametrize('file', [
    'scripts/claude_rig/run.py', 'scripts/claude_rig/callers.py', 'scripts/claude_rig/host_main.py',
    'scripts/lifecycle_probes/claude_probe.py',
    'scripts/oc_archive.py', 'scripts/claude_headless/reader.py', 'scripts/claude_host.py',
])
def test_surviving_consumers_never_issue_retired_claude_operations(file):
    tree = ast.parse((ROOT / file).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            normalized = ' '.join(node.value.lower().split())
            assert not any(sql in normalized for sql in (
                'from events', 'join events', 'into events', 'from working_store',
                'join working_store', 'from row_parts', 'from row_sets'))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr in ('call', 'acall', 'host'):
                assert not (node.args and isinstance(node.args[0], ast.Constant)
                            and node.args[0].value in {'replay', 'rows', 'rows_changed', 'working_store_status'})
