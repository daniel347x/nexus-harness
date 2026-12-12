"""Lean native Manager host contract, using the existing Store and synthetic ACP peer.

No live account, Workflowy call, shared database, service restart or model turn.
"""
import asyncio
import copy
import hashlib
import json
import shlex
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

import prompt_composer
from claude_headless.agy_context import Transcript, context_report
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.agy_lifecycle import agy_fork_blockers
from claude_headless.antigravity import Runtime
from claude_headless.client import HostError
from claude_headless.delete_guard import Decision
from claude_headless.host import Host
from claude_headless.manager import (
    MANAGER_PATH, compose_agy_manager_prompt,
)
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at
from test_agy_feed import execution
from test_agy_lifecycle import LifecycleHarness
from test_agy_recurring import MultiTurnHarness
from claude_headless import agy_reads
from test_agy_runtime import until


def test_manager_role_and_default_worker_launch_hash(tmp_path):
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            facts, worker = await rig.launch()
            legacy = {key: facts[key] for key in (
                'model', 'effort', 'system_prompt', 'doctrine_source', 'agent',
                'program', 'socket', 'parent', 'labels', 'context_target')}
            assert worker.record['launch_sha256'] == sha(canonical(legacy).encode())
            same = await rig.client.acall('antigravity', operation='launch', **facts, role='worker')
            assert same['execution_id'] == worker.record['execution_id']
            assert same['role'] == 'worker'

            manager_facts, manager = await rig.launch(
                role='Manager', socket=None, program=None, agent='manager',
                labels={'manager_session': '364-a', 'title': 'Renamed native Manager'})
            eid = manager.record['execution_id']
            assert manager.record['role'] == 'Manager'
            assert manager.record['labels']['manager_session'] == '364-a'
            assert manager.record['labels']['result_required'] == 'false'
            assert manager.record['cwd'] != str(MANAGER_PATH.parent)
            again = await rig.client.acall('antigravity', operation='launch', **manager_facts)
            assert again['execution_id'] == eid and again['generation'] == 1
            selected = await rig.client.acall('antigravity', operation='select', by='role', value='Manager')
            assert [row['execution_id'] for row in selected['rows']] == [eid]
            assert selected['rows'][0]['host_uuid'] == manager.record['host_uuid']
            assert selected['rows'][0]['role'] == 'Manager'
            with pytest.raises(HostError, match='changed launch facts'):
                await rig.client.acall('antigravity', operation='launch', **facts, role='Manager')
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_durable_manager_send_duplicate_busy_and_stored_events(tmp_path, monkeypatch):
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch(role='Manager', socket=None, program=None, agent='manager')
            eid = session.record['execution_id']
            mid = str(uuid.uuid4())
            args = dict(execution_id=eid, generation=1, message_uuid=mid,
                        original='hold turn', submitted='hold turn', only_if_idle=True)
            receipt = await rig.client.acall('antigravity', operation='send', **args)
            assert receipt['durable'] is True
            await until(lambda: Path(str(rig.turn_gate) + '.holding').exists())
            duplicate = await rig.client.acall('antigravity', operation='send', **args)
            assert duplicate['rpc_id'] == receipt['rpc_id']
            assert duplicate['message_uuid'] == mid and duplicate['durable'] is True
            with pytest.raises(HostError, match='SendBusy: busy: own_turn'):
                await rig.client.acall('antigravity', operation='send', **{
                    **args, 'message_uuid': str(uuid.uuid4())})
            rig.turn_gate.touch()
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
            next_mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', **{**args, 'message_uuid': next_mid})
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, next_mid).get('completed'))
            from claude_headless import agy_reads
            # Background publication settles first: a publication is a version change, not the read's.
            await until(lambda: not agy_reads.marked(rig.host.store.db, 1) and not rig.host.antigravity.card_tasks)

            before = rig.host.store.agy_version()
            monkeypatch.setattr(Transcript, 'observe', lambda *a, **k: pytest.fail('events observed native files'))
            runtime = rig.host.antigravity
            monkeypatch.setattr(runtime, 'reconcile_owned', lambda *a, **k: pytest.fail('events observed'))
            page = await rig.client.acall('antigravity', operation='events', execution_id=eid, limit=2)
            tail = await rig.client.acall('antigravity', operation='events', execution_id=eid,
                                         offset=page['next_offset'], limit=2)
            rows = page['rows'] + tail['rows']
            assert [row['kind'] for row in rows] == ['user', 'assistant', 'user', 'assistant']
            assert [row['seq'] for row in rows] == list(range(4))
            users = [row for row in rows if row['kind'] == 'user']
            assert [row['text'] for row in users] == ['hold turn', 'hold turn']
            assert users[0]['uuid'] != users[1]['uuid']
            assert all(row['calls'] == [] and row['partial'] is False for row in rows)
            assert not any('recordRef' in row or 'star' in row for row in rows)
            assert page['total'] == 4 and page['has_more'] and not tail['has_more']
            assert page['epoch'] == tail['epoch']
            assert rig.host.store.agy_version() == before

            # The ordinary host dispatcher admits stored reads during a stop.
            host = SimpleNamespace(stopping=True, antigravity=runtime)
            stopped_page = await Host.dispatch(host, {'method': 'antigravity', 'params': {
                'operation': 'events', 'execution_id': eid, 'limit': 2}})
            assert stopped_page == page
            old = await rig.client.acall('antigravity', operation='receipt',
                                        execution_id=eid, message_uuid=mid)
            assert old['generation'] == 1 and old['message_uuid'] == mid
            assert old['completed'] and old['durable']
        finally:
            monkeypatch.undo()
            await rig.finish()
    asyncio.run(scenario())


def _native(store, record, step, text, *, generation=1, kind='PLANNER_RESPONSE',
            source='MODEL', payload=None):
    native = record['native_session_id']
    normalized = {'cursor': f'{generation}:{step}:fixture', 'step_index': step,
                  'type': kind, 'source': source, 'status': 'DONE',
                  'content_texts': [text], 'model': 'gemini-4-neon-xhigh'}
    if payload is not None:
        normalized['payload_texts'] = payload
    store.agy_put('native', record['host_uuid'], {
        'generation': generation, 'native_session_id': native, 'status': 'DONE',
        'created_at': '2026-12-06T03:30:00Z', 'arrival_at': 100,
        'normalized': normalized}, normalized['cursor'])


def test_events_preserve_first_source_across_resume_without_mutable_enrichment(tmp_path):
    store = Store(tmp_path / 'store')
    try:
        record = execution(role='Manager')
        sid, eid = record['host_uuid'], record['execution_id']
        store.agy_put('execution', sid, record)
        runtime = Runtime(SimpleNamespace(store=store))
        _native(store, record, 0, '<USER_REQUEST>\nExact request\n</USER_REQUEST>\nNative metadata',
                kind='USER_INPUT', source='USER_EXPLICIT')
        _native(store, record, 1, 'Same answer')
        first = agy_reads.answer(store.db, 'events', execution_id=eid)
        assert first['rows'][0]['text'] == 'Exact request'
        assert first['rows'][0]['textBytes'] == len('Exact request'.encode())

        record['generation'] = 2
        store.agy_put('execution', sid, record)
        _native(store, record, 0, 'A later copy cannot rewrite committed history', generation=2,
                kind='USER_INPUT', source='USER_EXPLICIT')
        _native(store, record, 1, 'Same answer', generation=2)
        _native(store, record, 2, 'Same answer', generation=2)
        _native(store, record, 3, 'BEGIN TOOL RESULT DATA', generation=2,
                kind='USER_INPUT', source='SYSTEM_SDK')
        _native(store, record, 4, 'Unknown native data', generation=2,
                kind='FUTURE_KIND', source='MODEL')
        _native(store, record, 5, 'Wrapped representation', generation=2,
                kind='USER_INPUT', source='USER_EXPLICIT', payload=['Typed payload'])
        store.agy_put('call', sid, {'tool_call_id': 'late call', 'native_step_index': 1,
                                   'native_status': 'completed'}, 'late call')
        second = agy_reads.answer(store.db, 'events', execution_id=eid)
        assert second['rows'][:2] == first['rows']
        assert second['epoch'] == first['epoch'] and second['generation'] == 2
        assert second['rows'][1]['text'] == second['rows'][2]['text']
        assert second['rows'][1]['uuid'] != second['rows'][2]['uuid']
        assert [row['seq'] for row in second['rows']] == list(range(6))
        assert all(row['isMeta'] and row['kind'] == 'meta' for row in second['rows'][3:5])
        assert second['rows'][5]['text'] == 'Typed payload'
        assert all(row['calls'] == [] for row in second['rows'])
        assert agy_reads.answer(store.db, 'events', execution_id=eid, offset=50)['rows'] == []
        assert agy_reads.answer(store.db, 'events', execution_id='agy-' + str(uuid.uuid4())) is None
        for args in ({'offset': -1}, {'offset': True}, {'limit': 0}, {'limit': True}):
            with pytest.raises(ValueError):
                agy_reads.answer(store.db, 'events', execution_id=eid, **args)
        version = store.agy_version()
        assert agy_reads.answer(store.db, 'events', execution_id=eid) == second
        assert store.agy_version() == version
    finally:
        store.db.close()


def test_role_index_reopens_existing_records_without_rewriting_them(tmp_path):
    root = tmp_path / 'store'
    store = Store(root)
    manager, worker = execution(role='Manager'), execution()
    for record in (manager, worker):
        store.agy_put('execution', record['host_uuid'], record)
    before = list(store.db.execute('SELECT * FROM agy_records ORDER BY host_uuid'))
    version = store.agy_version()
    store.db.execute('DROP INDEX agy_records_by_role')
    store.db.close()
    reopened = Store(root)
    try:
        assert list(reopened.db.execute('SELECT * FROM agy_records ORDER BY host_uuid')) == before
        assert reopened.agy_version() == version
        assert [agy_reads.json.loads(row[0])['host_uuid'] for row in agy_reads.selected(reopened.db, 'role',
                                                                                       'Manager')] == [manager['host_uuid']]
        assert agy_reads.selected(reopened.db, 'role', 'conductor') == []
    finally:
        reopened.db.close()


def test_native_shell_hook_reuses_shared_root_and_delete_policy(tmp_path, monkeypatch):
    from claude_headless import delete_guard
    store = Store(tmp_path / 'store')
    try:
        record = execution(role='Manager', cwd=str(tmp_path / 'workspace'))
        runtime = Runtime(SimpleNamespace(store=store))
        session = SimpleNamespace(record=record, sid=record['host_uuid'])
        repo = tmp_path / 'repository'
        (repo / '.git').mkdir(parents=True)
        seen = []

        def check(command, cwd, **facts):
            seen.append((command, cwd, facts))
            return Decision(True, 'Shared delete decision', {'outcome': 'refused'})
        monkeypatch.setattr(delete_guard, 'check', check)

        def invoke(command):
            return asyncio.run(runtime.pre_tool(session, {'toolCall': {
                'id': str(uuid.uuid4()), 'name': 'run_command',
                'args': {'CommandLine': command, 'Cwd': str(repo)}}}, '{}', {}, 3))
        root_denial = json.loads(invoke('grep -r needle .'))
        assert root_denial['decision'] == 'deny' and 'root' in root_denial['reason'].lower()
        assert seen == []
        deletion = json.loads(invoke('rm -rf nonexistent'))
        assert deletion == {'decision': 'deny', 'reason': 'Shared delete decision'}
        assert seen[0][1] == str(repo)
        assert seen[0][2]['session'] == record['execution_id']
        assert seen[0][2]['backend'] == 'antigravity'
        assert seen[0][2]['context']['role'] == 'Manager'
        monkeypatch.setattr(delete_guard, 'check', lambda *a, **k: Decision(
            False, None, {'outcome': 'would_refuse'}))
        assert invoke('rm -rf nonexistent') is None  # Shared shadow policy is not made enforcing.
    finally:
        store.db.close()


def test_manager_self_fork_keeps_existing_native_proofs_and_no_context_cutoff():
    record = execution(role='Manager', own_turn='running', context_target=.01,
                       context={'occupancy': 999999})
    assert agy_fork_blockers(record, self_call=True) == []
    assert agy_fork_blockers({**record, 'role': 'worker'}, self_call=True)
    assert agy_fork_blockers({**record, 'owner': 'unknown'}, self_call=True)
    assert agy_fork_blockers({**record, 'labels': {'kind': 'fork'}}, self_call=True)
    assert agy_fork_blockers({**record, 'role': 'worker', 'labels': {
        'standing_role': 'conductor'}}, self_call=True) == []


def test_manager_native_self_fork_and_resume_keep_distinct_worker_and_original_receipt(tmp_path):
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            prompt = compose_agy_manager_prompt()
            _, manager = await rig.launch(
                role='Manager', agent='manager', socket=None, program=None,
                system_prompt=prompt['text'], doctrine_source=prompt['doctrine_source'],
                labels={'manager_session': '364-a'})
            eid, sid = manager.record['execution_id'], manager.sid
            native = manager.record['native_session_id']
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid, original='hold midturn', submitted='hold midturn',
                                   only_if_idle=True)
            await until(lambda: (tmp_path / 'turn-gate.holding').exists())

            child_uuid = str(uuid.uuid4())
            child_eid = 'agy-' + child_uuid
            await rig.client.acall(
                'antigravity', operation='fork', execution_id=eid, host_uuid=child_uuid, parent=eid,
                labels={'kind': 'fork', 'fork_source': 'manager', 'manager_session': '364-a',
                        'result_required': 'false'},
                fork_self_binding=rig.bindings[eid])
            child = rig.host.antigravity.sessions[child_uuid]
            await child.ready.wait()
            assert child.record['role'] == 'worker'
            assert child.record['parent'] == eid
            assert child.record['native_session_id'] != native
            assert child.record['context_binding_hash'] != manager.record['context_binding_hash']
            assert child.record['pending_inputs'] == [] and child.record['active_response'] is None
            assert child.record['labels']['fork_source'] == 'manager'
            child_mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=child_eid, generation=1,
                                   message_uuid=child_mid, original='fork only', submitted='fork only',
                                   only_if_idle=True)
            await until(lambda: rig.host.store.agy_get('receipt', child_uuid, child_mid).get('completed'))
            managers = await rig.client.acall('antigravity', operation='select', by='role', value='Manager')
            assert [row['execution_id'] for row in managers['rows']] == [eid]

            rig.turn_gate.touch()
            await until(lambda: rig.host.store.agy_get('receipt', sid, mid).get('completed'))
            before = agy_reads.answer(rig.host.store.db, 'events', execution_id=eid)
            original = copy.deepcopy(rig.host.store.agy_get('receipt', sid, mid))
            assert original['generation'] == 1 and original['durable'] is True
            closed = await rig.client.acall('antigravity', operation='close', execution_id=eid,
                                           only_if_idle=True)
            assert closed['closed'] is True
            resumed = await rig.client.acall('antigravity', operation='resume', execution_id=eid)
            assert resumed['generation'] == 2
            successor = rig.host.antigravity.sessions[sid]
            await successor.ready.wait()
            assert successor.record['role'] == 'Manager'
            assert successor.record['native_session_id'] == native
            assert successor.record['labels']['manager_session'] == '364-a'
            assert agy_reads.answer(rig.host.store.db, 'events', execution_id=eid)['rows'] == before['rows']

            follow_mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=2,
                                   message_uuid=follow_mid, original='after resume', submitted='after resume',
                                   only_if_idle=True)
            await until(lambda: rig.host.store.agy_get('receipt', sid, follow_mid).get('completed'))
            historical = await rig.client.acall('antigravity', operation='receipt',
                                               execution_id=eid, message_uuid=mid)
            assert historical == original
            after = agy_reads.answer(rig.host.store.db, 'events', execution_id=eid)
            assert after['rows'][:len(before['rows'])] == before['rows']
            assert after['epoch'] == before['epoch'] and after['generation'] == 2
            added = after['rows'][len(before['rows']):]
            # The existing native peer emits a resume notice between input and
            # answer. It remains a metadata row, not an extra prose message.
            assert [row['kind'] for row in added] == ['user', 'meta', 'assistant']
            assert added[1]['isMeta'] is True and added[1]['native_type'] == 'SYSTEM_MESSAGE'
            assert after['total'] == before['total'] + 3
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('target', [.80, .90])
def test_context_echoes_actual_advisory_target(tmp_path, target):
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        record['context_target'] = target
        source = source_at(tmp_path, record, [model_row()])
        assert Transcript(store, record).observe(source)['ok']
        report = context_report(store, record, Delivery(store, record))
        assert report['advisory']['target_fraction'] == target
        assert report['advisory']['preparation_fraction'] == target
        assert report['advisory']['strong_landing_fraction'] == .95
        assert report['advisory']['enforcement'] == 'advisory only; no launch or Send refusal'
    finally:
        store.db.close()


def test_manager_prompt_uses_shared_doctrine_and_native_mechanics():
    result = compose_agy_manager_prompt(strict=True)
    assert result == compose_agy_manager_prompt(strict=True)
    text = result['text']
    assert result['doctrine_source'] == str(MANAGER_PATH)
    assert result['source_sha256'] == hashlib.sha256(MANAGER_PATH.read_bytes()).hexdigest()
    assert result['prompt_sha256'] == hashlib.sha256(text.encode()).hexdigest()
    assert result['bytes'] == len(text.encode())
    assert result['overrides'] == prompt_composer.compose('agy_manager', strict=True)['slots_applied']
    assert set(result['overrides']) == {
        'native_workflowy_tools', 'native_mcp_discovery', 'native_context',
        'native_oversized_output', 'native_grep_glob', 'manager_gpt_bridge'}
    assert result['warnings'] == result['drifted'] == []
    assert '# CONVERSATION CONTINUITY AGENT' in text
    assert 'systemPrompt.append' in text and 'supersedes' in text
    assert 'mcp_context_context_status' in text and 'mcp_workflowy_node' in text
    assert 'mcp__workflowy__' not in text and 'mcp__context__' not in text
    assert 'BEGIN TOOL RESULT DATA' in text
    assert 'IsDaemon: false' in text and 'WaitMsBeforeAsync: 500' in text
    assert 'Never poll `manage_task` `Action: "status"`' in text
    assert 'isolated launch workspace' in text and '--fork-self' in text
    assert 'model: openai/' not in text and 'permissions:' not in text
    assert 'never launch, Send or fork cutoffs' in text


def test_manager_prompt_slot_drift_warns_by_default_and_strict_is_explicit(tmp_path):
    source = tmp_path / 'manager.md'
    source.write_text(MANAGER_PATH.read_text().replace('<!-- @end:native_workflowy_tools -->', '', 1))
    result = compose_agy_manager_prompt(source=source)
    assert 'slot_nested:native_workflowy_tools:native_mcp_discovery' in result['drifted']
    assert any('PROMPT SLOT DRIFT' in warning for warning in result['warnings'])
    with pytest.raises(prompt_composer.PromptSlotError):
        compose_agy_manager_prompt(source=source, strict=True)


def test_manager_call_binding_uses_current_original_words_and_native_background_lifetime(tmp_path):
    """Two identical shell calls have different bindings; no historical or completed call is a substitute."""
    store = Store(tmp_path / 'store')
    try:
        record = execution(role='Manager', generation=1, context_binding_hash=hashlib.sha256(b'generation').hexdigest())
        store.agy_put('execution', record['host_uuid'], record)
        runtime = Runtime(SimpleNamespace(store=store))
        session = SimpleNamespace(record=record, sid=record['host_uuid'])
        command = """bash /absolute/scripts/oc.sh seat quick --fork-self --row IMPL.repair --title 'Check $58'"""
        original = {'CommandLine': command, 'WaitMsBeforeAsync': 1, 'IsDaemon': False}
        tokens = {}
        for call_id in ('old identical call', 'current identical call'):
            store.agy_put('call', session.sid, {'native_status': 'in_progress'}, call_id)
            response = json.loads(asyncio.run(runtime.pre_tool(
                session, {'toolCall': {'id': call_id, 'name': 'run_command', 'args': original}}, '{}', {}, 1)))
            assert response['decision'] == 'auto_approve'
            rewritten = response['overwrite']
            assert rewritten['CommandLine'].endswith('\n' + command)
            assert {k: v for k, v in rewritten.items() if k != 'CommandLine'} == {
                k: v for k, v in original.items() if k != 'CommandLine'}
            assignments = shlex.split(rewritten['CommandLine'].split('\n')[0].rstrip(';'))[1:]
            token = dict(word.split('=', 1) for word in assignments)['AGY_CONTEXT_TOOL_CALL_BINDING']
            assert token not in command
            tokens[call_id] = token
        assert len(set(tokens.values())) == 2
        old = store.agy_get('call', session.sid, 'old identical call')
        old.update(post_hook=True, native_status='completed')
        store.agy_put('call', session.sid, old, 'old identical call')

        def proof(call_id='current identical call', token=None, generation=1):
            return asyncio.run(runtime.dispatch(
                'fork_call', execution_id=record['execution_id'], generation=generation, binding='generation',
                tool_call_id=call_id, tool_call_binding=tokens[call_id] if token is None else token))

        witness = proof()
        assert witness['original_args'] == original
        assert witness['tool_call_id'] == 'current identical call'
        assert witness['native_session_id'] == record['native_session_id']
        assert witness['rewritten_args']['CommandLine'] != command
        with pytest.raises(ValueError, match='not positively active'):
            proof('old identical call')
        with pytest.raises(ValueError, match='binding does not match'):
            proof(token=tokens['old identical call'])
        with pytest.raises(ValueError, match='current generation'):
            proof(generation=2)

        # Initial native non-daemon background return keeps the actual invocation
        # active. It is not the final PostToolUse callback or completed ACP update.
        record.update(own_turn='idle', fully_idle=False, tasks={'coverage': 'complete', 'items': [{'id': 'task-4'}]})
        store.agy_put('execution', session.sid, record)
        assert proof() == witness
        current = store.agy_get('call', session.sid, 'current identical call')
        current['native_status'] = 'completed'  # Also rejects a completed call whose final hook was lost.
        store.agy_put('call', session.sid, current, 'current identical call')
        with pytest.raises(ValueError, match='not positively active'):
            proof()
    finally:
        store.db.close()
