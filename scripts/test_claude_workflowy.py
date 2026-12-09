"""C-H contract fixtures: no credentials, inference, live host or live MCP daemon."""
import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import io
import os
from pathlib import Path
import sys
import threading
import uuid
from types import MethodType, SimpleNamespace

import pytest

from claude_headless import adoption, controls, workflowy
from claude_headless.host import ROOT_SEARCH_HOOK, RETIRED_CONDUCTOR_HOOK, INITIALIZE_HOOKS
from claude_headless.host import NativeSession
from claude_headless.store import Store
from test_claude_headless_host import setup, teardown, builder, until
from test_claude_headless_controls import FakeSession, reply


CAPABLE = {'protocol': 1, 'instance_id': 'a' * 32}


RAW_CALL = '{"verb":"append_note","params":{"text":"same \\u0061","wide":900719925474099312345}}'


def prepare_call(calls, tool_id, agent=None, raw=RAW_CALL, tool='mcp__workflowy__node'):
    return calls.prepare({'tool_name': tool, 'tool_use_id': tool_id, 'agent_id': agent}, raw)


@pytest.mark.parametrize('order', [(0, 1), (1, 0)])
@pytest.mark.parametrize('terminal', ['success', 'completed-error', 'unknown', 'conflict'])
def test_pending_recoveries_share_one_effect_until_terminal_delivery(order, terminal):
    async def run():
        calls = workflowy.WorkflowyInvocations()
        first = prepare_call(calls, 'original')
        key = first['invocation_id']
        receipts, wire, effects = {}, [], []
        releases = [asyncio.Event(), asyncio.Event()]
        async def dispatch(row, release=None):
            carrier = json.loads(calls.input(row, CAPABLE))['params']['_nexus']
            wire.append(carrier)
            if carrier['intent'] == 'invoke' and carrier['invocation_id'] not in receipts:
                effects.append(carrier['invocation_id'])
                receipts[carrier['invocation_id']] = 'original receipt'
            if release:
                await release.wait()
            return receipts.get(carrier['invocation_id'])
        await dispatch(first)
        calls.observe({'tool_use_id': 'original', 'is_error': True, 'content': 'Connection closed'})
        rows = [prepare_call(calls, 'retry-1')]
        sends = [asyncio.create_task(dispatch(rows[0], releases[0]))]
        await asyncio.sleep(0)  # First recovery is at the peer's held-reply barrier.
        rows.append(prepare_call(calls, 'retry-2'))
        sends.append(asyncio.create_task(dispatch(rows[1], releases[1])))
        await asyncio.sleep(0)
        try:
            assert [w['invocation_id'] for w in wire] == [key] * 3
            assert [w['intent'] for w in wire] == ['invoke', 'recover', 'recover']
            assert effects == [key] and not any(send.done() for send in sends)
            i, j = order
            releases[i].set()
            assert await sends[i] == 'original receipt'
            block = {'tool_use_id': rows[i]['tool_use_id'], 'content': 'done'}
            if terminal != 'success':
                block.update(is_error=True, content=json.dumps({'error': {'code': {
                    'completed-error': 'domain_failure', 'unknown': 'upstream_outcome_unknown',
                    'conflict': 'invocation_key_conflict'}[terminal]}}))
            calls.observe(block)
            assert prepare_call(calls, 'fresh-after-terminal')['invocation_id'] != key
            releases[j].set()
            assert await sends[j] == 'original receipt'
            calls.observe({'tool_use_id': rows[j]['tool_use_id'], 'is_error': True, 'content': 'lost sibling'})
            assert prepare_call(calls, 'after-stale-ambiguity')['invocation_id'] != key
        finally:
            for release in releases:
                release.set()
            await asyncio.gather(*sends)
    asyncio.run(run())


def test_repeated_ambiguous_and_refused_recoveries_keep_order_and_isolation():
    calls = workflowy.WorkflowyInvocations()
    first, independent = prepare_call(calls, 'a'), prepare_call(calls, 'b')
    ka, kb = first['invocation_id'], independent['invocation_id']
    assert ka != kb
    for row in (first, independent):
        calls.input(row, CAPABLE)
        calls.observe({'tool_use_id': row['tool_use_id'], 'is_error': True, 'content': 'lost'})
    for tool_id in ('r1', 'r2', 'r3'):
        row = prepare_call(calls, tool_id)
        assert (row['invocation_id'], row['intent']) == (ka, 'recover')
        calls.input(row, CAPABLE)
    calls.observe({'tool_use_id': 'r1', 'is_error': True, 'content': 'lost recovery'})
    calls.observe({'tool_use_id': 'r2', 'is_error': True, 'content': json.dumps({'error': {
        'code': 'restarting', 'outcome': 'not_sent', 'retry_after': 2}})})
    assert prepare_call(calls, 'r4')['invocation_id'] == ka
    for changed in (prepare_call(calls, 'agent', agent='child'), prepare_call(calls, 'input', raw='{}'),
                    prepare_call(calls, 'tool', tool='mcp__workflowy__anchor')):
        assert changed['invocation_id'] not in (ka, kb)
    calls.observe({'tool_use_id': 'r3', 'content': 'done'})
    assert prepare_call(calls, 'next-group')['invocation_id'] == kb


@pytest.mark.parametrize('affinity', ['known', 'missing', 'old-boolean'])
def test_legacy_attempt_affinity_cannot_disable_new_capable_instance(affinity):
    calls = workflowy.WorkflowyInvocations()
    first = prepare_call(calls, 'original')
    calls.input(first, CAPABLE if affinity != 'missing' else {'protocol': 1})
    calls.observe({'tool_use_id': 'original', 'is_error': True, 'content': json.dumps({'error': {
        'code': 'forbidden_parameter', 'message': "forbidden parameter '_nexus'",
        'extra': {'parameters': ['_nexus']}}})})
    if affinity == 'old-boolean':
        first.pop('legacy_instance', None)
        first['unkeyed_fallback'] = True  # Old persisted rows are readable, not proof about C.
    assert calls.capability == {}
    retry = prepare_call(calls, 'retry')
    actual = calls.input(retry, {'protocol': 1, 'instance_id': 'c' * 32})
    assert json.loads(actual)['params']['_nexus'] == {
        'protocol': 1, 'invocation_id': first['invocation_id'], 'intent': 'invoke'}
    assert retry['keyed'] is True


def test_fresh_incapable_invoke_and_uncertain_incapable_recover_remain_distinct():
    calls = workflowy.WorkflowyInvocations()
    first = prepare_call(calls, 'a')
    assert calls.input(first, {}) == RAW_CALL
    calls.observe({'tool_use_id': 'a', 'is_error': True, 'content': 'lost'})
    assert calls.input(prepare_call(calls, 'b'), {}) is None


def permission_session(store, sid, generation):
    events, sends = [], []
    session = SimpleNamespace(sid=sid, generation=generation, store=store, pending=set(), root_search_hooked={},
        record={'pending_native_requests': {}}, workflowy_invocations=workflowy.WorkflowyInvocations(),
        workflowy_permission_tasks={}, host=SimpleNamespace(supervisor=SimpleNamespace(incident=lambda *a, **k: None)),
        reset_settlement=lambda: None, event=lambda kind, detail=None: events.append((kind, detail)),
        reset_for_input=lambda *a: None)
    session.update = lambda **kw: session.record.update(kw)
    session.enqueue = lambda payload, kind, detail: sends.append(payload)
    session.permission = MethodType(NativeSession.permission, session)
    session.project = MethodType(NativeSession.project, session)
    # project returns after observing a child result, avoiding unrelated primary-turn projection.
    return session, events, sends


def permission_text(rid='cached', tool_id='original', raw=RAW_CALL, agent='original-agent'):
    return ('{"type":"control_request","request_id":' + json.dumps(rid) + ',"request":'
            '{"subtype":"can_use_tool","tool_name":"mcp__workflowy__node","tool_use_id":' + json.dumps(tool_id) +
            ',"agent_id":' + json.dumps(agent) + ',"input":' + raw + '}}')


def project_loss(session, tool_id='original', content='Connection closed', failed=True):
    event = {'type': 'user', 'parent_tool_use_id': 'agent-parent', 'message': {'content': [{
        'type': 'tool_result', 'tool_use_id': tool_id, 'is_error': failed, 'content': content}]}}
    session.project(event, json.dumps(event), 'fixture:result')


@pytest.mark.parametrize('generation', [1, 2])
def test_cached_permission_restores_original_association_before_enqueue_and_observes_loss(tmp_path, generation):
    store = Store(tmp_path / 'cache-observer')
    sid = str(uuid.uuid4())
    old, _, original_sends = permission_session(store, sid, 1)
    text = permission_text()
    try:
        old.permission(json.loads(text), text, 'evt:1', workflowy_capability=CAPABLE)
        cached = store.permission(sid, 1, 'cached', view='decision')
        key = cached['workflowy_invocation']['invocation_id']
        current, events, sends = permission_session(store, sid, generation)
        unrelated = prepare_call(current.workflowy_invocations, 'unrelated', agent='other')
        snapshot = dict(unrelated)
        actual_enqueue = current.enqueue
        def enqueue(payload, kind, detail):
            assert ('original-agent', 'original') in current.workflowy_invocations.calls
            actual_enqueue(payload, kind, detail)
        current.enqueue = enqueue
        changed = permission_text(tool_id='changed-incoming', raw='{}', agent='wrong-incoming')
        for _ in range(2):
            current.permission(json.loads(changed), changed, 'evt:2')
        assert sends == original_sends * 2 == [(cached['response_raw'] + '\n').encode('utf-8')] * 2
        assert store.db.execute('SELECT count(*) FROM permissions').fetchone()[0] == 1
        assert unrelated == snapshot
        project_loss(current)
        outcome = next(detail for kind, detail in events if kind == 'workflowy_invocation_outcome')
        assert (outcome['invocation_id'], outcome['state']) == (key, 'ambiguous')
        retry = permission_text('retry', 'retry-tool')
        current.permission(json.loads(retry), retry, 'evt:3', workflowy_capability=CAPABLE)
        carrier = json.loads(sends[-1])['response']['response']['updatedInput']['params']['_nexus']
        assert carrier == {'protocol': 1, 'invocation_id': key, 'intent': 'recover'}
        assert ('wrong-incoming', 'changed-incoming') not in current.workflowy_invocations.calls
        assert prepare_call(current.workflowy_invocations, 'different-agent', agent='different')['invocation_id'] != key
    finally:
        store.db.close()


@pytest.mark.parametrize('state', ['live', 'resolved', 'committed-resolved'])
def test_cached_pending_decision_never_resets_newer_or_conclusive_observer(tmp_path, state):
    store = Store(tmp_path / 'cache-preserve')
    sid = str(uuid.uuid4())
    session, _, _ = permission_session(store, sid, 1)
    text = permission_text()
    try:
        session.permission(json.loads(text), text, 'evt:1', workflowy_capability=CAPABLE)
        key = store.permission(sid, 1, 'cached', view='decision')['workflowy_invocation']['invocation_id']
        project_loss(session)
        row = prepare_call(session.workflowy_invocations, 'newer', agent='original-agent')
        if state != 'live':
            project_loss(session, 'newer', content='completed', failed=False)
        if state == 'committed-resolved':
            store.event(sid, 1, 'workflowy_invocation_outcome', {'tool_use_id': 'original',
                'invocation_id': key, 'state': 'resolved'})
            session, _, _ = permission_session(store, sid, 2)
        snapshot = {identity: dict(value) for identity, value in session.workflowy_invocations.calls.items()}
        session.permission(json.loads(text), text, 'evt:2')
        for identity, value in snapshot.items():
            assert session.workflowy_invocations.calls[identity] == value
        fresh = prepare_call(session.workflowy_invocations, 'after-cache', agent='original-agent')
        assert (fresh['invocation_id'] == key) is (state == 'live')
    finally:
        store.db.close()


@pytest.mark.parametrize('outcome', ['pending', 'ambiguous', 'resolved'])
def test_redelivered_cached_association_survives_warm_adoption_without_old_generation_bulk_restore(tmp_path, outcome):
    store = Store(tmp_path / 'cache-warm')
    sid = str(uuid.uuid4())
    old, _, _ = permission_session(store, sid, 1)
    text = permission_text()
    try:
        cursor = store.event(sid, 1, 'fixture_request')
        old.permission(json.loads(text), text, cursor, workflowy_capability=CAPABLE)
        original = store.permission(sid, 1, 'cached', view='decision')
        key = original['workflowy_invocation']['invocation_id']
        unrelated = permission_text('unrelated-old-rid', 'unrelated-old-tool')
        old.permission(json.loads(unrelated), unrelated, store.event(sid, 1, 'fixture_request'), workflowy_capability=CAPABLE)
        current, _, sends = permission_session(store, sid, 2)
        current.event = lambda kind, detail=None: store.event(sid, 2, kind, detail)
        current.permission(json.loads(text), text, store.event(sid, 2, 'fixture_redelivery'))
        current_text = permission_text('current-rid', 'current-tool', raw='{}')
        current.permission(json.loads(current_text), current_text, store.event(sid, 2, 'fixture_request'),
                           workflowy_capability=CAPABLE)
        current_key = store.permission(sid, 2, 'current-rid', view='decision')['workflowy_invocation']['invocation_id']
        if outcome != 'pending':
            project_loss(current, content='done' if outcome == 'resolved' else 'lost', failed=outcome != 'resolved')
        restored = workflowy.WorkflowyInvocations()
        restored.restore(*adoption.invocation_facts(store, sid, 2))
        assert list(restored.calls) == [('original-agent', 'original'), ('original-agent', 'current-tool')]
        assert restored.calls[('original-agent', 'original')]['invocation_id'] == key
        assert restored.calls[('original-agent', 'current-tool')]['invocation_id'] == current_key != key
        assert sends[0] == (original['response_raw'] + '\n').encode()
        assert store.db.execute('SELECT count(*) FROM permissions WHERE rid="cached"').fetchone()[0] == 1
        if outcome == 'pending':
            restored.observe({'tool_use_id': 'original', 'is_error': True, 'content': 'lost after warm adoption'})
        retry = prepare_call(restored, 'after-warm', agent='original-agent')
        assert (retry['invocation_id'] == key) is (outcome != 'resolved')
        if outcome != 'resolved':
            assert retry['intent'] == 'recover'
    finally:
        store.db.close()


@pytest.mark.parametrize('params', [
    ' {"value":900719925474099312345,"fraction":1.00000000000000001,"exp":1e309,"s":"\\u0061"} ',
    json.dumps('{"value":900719925474099312345,"exp":1e309}'), '{}', 'null', None])
def test_splice_preserves_other_values_and_zero_argument_shapes(params):
    original = '{ "verb" : "capture", "outside":-0.0' + (', "params":' + params if params else '') + ' }'
    key = 'nxi1-' + str(uuid.uuid4())
    actual = workflowy.splice_workflowy_invocation(original, key, 'invoke')
    assert '"outside":-0.0' in actual
    decoded = json.loads(actual)
    body = decoded['params']
    if isinstance(body, str):
        body = json.loads(body)
        assert '900719925474099312345' in decoded['params'] and '1e309' in decoded['params']
    elif params and params.strip().startswith('{'):
        for token in ('900719925474099312345', '1.00000000000000001', '1e309', '\\u0061'):
            if token in params:
                assert token in actual
    assert body['_nexus'] == {'protocol': 1, 'invocation_id': key, 'intent': 'invoke'}


def test_distinct_calls_replay_and_ambiguous_reissue_adoption():
    calls = workflowy.WorkflowyInvocations()
    original = '{"verb":"append_note","params":{"node_handle":"x","text":"same"}}'
    def prepare(tool_id):
        return calls.prepare({'tool_name': 'mcp__workflowy__node', 'tool_use_id': tool_id}, original)
    first = prepare('a')
    assert calls.input(first, CAPABLE) == calls.input(prepare('a'), CAPABLE)
    concurrent = prepare('b')
    assert concurrent['invocation_id'] != first['invocation_id']  # identical intentional calls are distinct
    calls.observe({'tool_use_id': 'a', 'is_error': True, 'content': 'Connection closed'})
    retry = prepare('c')
    assert retry['invocation_id'] == first['invocation_id'] and retry['intent'] == 'recover'
    assert calls.input(retry, {}) is None  # Rollback never turns an unknown write into unkeyed execution.
    unknown = {'success': False, 'error': {'code': 'upstream_outcome_unknown', 'outcome': 'unknown',
                                        'retryable': False, 'invocation_id': first['invocation_id']}}
    calls.observe({'tool_use_id': 'c', 'is_error': True, 'content': json.dumps(unknown)})
    assert prepare('d')['invocation_id'] not in (first['invocation_id'], concurrent['invocation_id'])


@pytest.mark.parametrize('code,state,intent', [('restarting', 'not_sent', 'invoke'),
                                             ('forbidden_parameter', 'legacy', 'invoke'),
                                             ('invocation_key_conflict', 'resolved', 'invoke')])
def test_typed_outcomes_and_pre_p4_unkeyed_fallback(code, state, intent):
    calls = workflowy.WorkflowyInvocations()
    request = {'tool_name': 'mcp__workflowy__node', 'tool_use_id': 'a'}
    first = calls.prepare(request, '{"verb":"capture","params":{}}')
    calls.input(first, CAPABLE)
    error = {'code': code, 'message': "forbidden parameter '_nexus'", 'outcome': 'not_sent', 'retry_after': 30,
             **({'extra': {'parameters': ['_nexus']}} if code == 'forbidden_parameter' else {})}
    block = {'tool_use_id': 'a', 'is_error': True, 'content': [{'type': 'text', 'text': json.dumps({'error': error})}]}
    before = json.dumps(block)
    calls.observe(block)
    assert json.dumps(block) == before  # Unknown/conflict/restarting reach the model unchanged.
    assert first['state'] == state
    retry = calls.prepare({**request, 'tool_use_id': 'b'}, first['input_raw'])
    assert retry['intent'] == intent
    if state != 'resolved':
        assert retry['invocation_id'] == first['invocation_id']
    if code == 'forbidden_parameter':
        assert calls.input(retry, CAPABLE) == first['input_raw']


def test_completed_error_is_resolved_not_an_ambiguous_transport_error():
    result = {'is_error': True, 'content': json.dumps({'_meta': {workflowy.INVOCATION_META: {
        'protocol': 1, 'state': 'completed', 'replayed': True, 'retained': True}}})}
    assert workflowy.call_outcome(result) == ('resolved', None)
    # Real 2.1.300/2.1.316 stdio shape: an opaque failed result's full receipt metadata
    # survives in tool_use_result even when the model-facing block has only its error text.
    assert workflowy.call_outcome({'is_error': True, 'content': 'OPAQUE TERMINAL FAILURE'}, {
        'content': 'Error: OPAQUE TERMINAL FAILURE', '_meta': {workflowy.INVOCATION_META: {
            'protocol': 1, 'state': 'completed', 'replayed': True, 'retained': True}}}) == ('resolved', None)


def test_diagnostic_mcp_error_flag_keeps_the_original_key_unresolved():
    block = {'type': 'tool_result', 'tool_use_id': 'a', 'content': 'Connection closed'}
    assert workflowy.call_outcome(block, {'isError': True, 'content': 'Connection closed'}) == ('ambiguous', None)


@pytest.mark.parametrize('code', ['restarting', 'forbidden_parameter'])
def test_refusing_a_recovery_never_authorizes_fresh_execution(code):
    calls = workflowy.WorkflowyInvocations()
    request = {'tool_name': 'mcp__workflowy__anchor', 'tool_use_id': 'a'}
    first = calls.prepare(request, '{"verb":"point.capture","params":{}}')
    calls.observe({'tool_use_id': 'a', 'is_error': True, 'content': 'Connection closed'})
    recovery = calls.prepare({**request, 'tool_use_id': 'b'}, first['input_raw'])
    assert recovery['intent'] == 'recover'
    calls.observe({'tool_use_id': 'b', 'is_error': True, 'content': json.dumps({'error': {
        'code': code, 'outcome': 'not_sent', 'message': "forbidden parameter '_nexus'", 'retry_after': 1,
        **({'extra': {'parameters': ['_nexus']}} if code == 'forbidden_parameter' else {})}})})
    retry = calls.prepare({**request, 'tool_use_id': 'c'}, first['input_raw'])
    assert retry['intent'] == 'recover' and retry['invocation_id'] == first['invocation_id']
    assert calls.input(retry, {}) is None


def test_forbidden_parameter_legacy_requires_typed_extra_parameters():
    prose_only = {'tool_use_id': 'a', 'is_error': True, 'content': json.dumps({'success': False, 'error': {
        'code': 'forbidden_parameter', 'message': "forbidden parameter '_nexus'"}})}
    other_param = {'tool_use_id': 'a', 'is_error': True, 'content': json.dumps({'success': False, 'error': {
        'code': 'forbidden_parameter', 'message': "allowed parameters do not include '_nexus'",
        'extra': {'parameters': ['other']}}})}
    typed = {'tool_use_id': 'a', 'is_error': True, 'content': json.dumps({'success': False, 'error': {
        'code': 'forbidden_parameter', 'message': 'rejected', 'extra': {'parameters': ['_nexus']}}})}
    assert workflowy.call_outcome(prose_only)[0] == 'resolved'
    assert workflowy.call_outcome(other_param)[0] == 'resolved'
    assert workflowy.call_outcome(typed)[0] == 'legacy'


def test_permission_wire_stable_key_cached_with_decision_non_workflowy_unchanged(tmp_path, monkeypatch):
    monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: CAPABLE, raising=False)
    readiness = []
    async def ready(session):
        readiness.append(session.sid)
        session.update(workflowy_ready=True)
    monkeypatch.setattr(controls, 'ensure_workflowy_ready', ready, raising=False)
    async def run():
        host, serving, client, row, session = await setup(tmp_path)
        try:
            session.update(workflowy_readiness_required=True)
            session.record['launch']['workflowy_url'] = 'http://fixture.invalid/mcp'
            from claude_headless.store import private_dir
            def journal(frame_text):
                raw = (frame_text + '\n').encode('utf-8')
                private_dir(host.store.path(session.sid, 1, 'stdout').parent)
                with host.store.batch():
                    off = host.store.append_bytes(session.sid, 1, 'stdout', raw)
                    return host.store.event(session.sid, 1, 'native_frame', {'type': 'control_request'},
                                            'stdout', off, len(raw))
            raw_input = '{"verb":"append_note", "params":{"text":"\\u0061","wide":900719925474099312345,"n":1e309}}'
            def permission(rid, tool):
                text = ('{"type":"control_request","request_id":' + json.dumps(rid) + ',"request":'
                        '{"subtype":"can_use_tool","tool_name":' + json.dumps(tool) +
                        ',"tool_use_id":"tool-a","input":' + raw_input + '}}')
                session.permission(json.loads(text), text, journal(text))
                return text
            text = permission('call-a', 'mcp__workflowy__node')
            await until(lambda: host.store.permission(session.sid, 1, 'call-a', view='decision'))
            decision = host.store.permission(session.sid, 1, 'call-a')
            answer = json.loads(decision['response_raw'])['response']['response']['updatedInput']
            key = answer['params']['_nexus']['invocation_id']
            assert uuid.UUID(key[5:]).version == 4
            assert decision['workflowy_invocation']['invocation_id'] == key
            assert raw_input == decision['input_raw']
            assert '900719925474099312345' in decision['response_raw'] and '1e309' in decision['response_raw']
            session.permission(json.loads(text), text, journal(text))
            assert host.store.permission(session.sid, 1, 'call-a')['response_raw'] == decision['response_raw']
            permission('other', 'mcp__other__node')
            other = host.store.permission(session.sid, 1, 'other')
            assert workflowy.INVOCATION_META not in other['response_raw'] and '_nexus' not in other['response_raw']
            assert '"updatedInput":' + raw_input in other['response_raw']
            # The model's byte-identical reissue after an ambiguous native error adopts K for recovery.
            failed = {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'tool-a',
                                                              'is_error': True, 'content': 'Connection closed'}]}}
            session.project(failed, json.dumps(failed), 'test:failed')
            retry = text.replace('call-a', 'call-retry').replace('tool-a', 'tool-retry')
            session.permission(json.loads(retry), retry, journal(retry))
            await until(lambda: host.store.permission(session.sid, 1, 'call-retry', view='decision'))
            recovery = host.store.permission(session.sid, 1, 'call-retry')
            carrier = json.loads(recovery['updated_input_raw'])['params']['_nexus']
            assert carrier['invocation_id'] == key and carrier['intent'] == 'recover'
            assert readiness  # Transport/catalog is checked before the recovery permission is released.
            failed['message']['content'][0]['tool_use_id'] = 'tool-retry'
            session.project(failed, json.dumps(failed), 'test:lost-recovery')
            monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: {})
            rollback = text.replace('call-a', 'call-rollback').replace('tool-a', 'tool-rollback')
            session.permission(json.loads(rollback), rollback, journal(rollback))
            await until(lambda: host.store.permission(session.sid, 1, 'call-rollback', view='decision'))
            stopped = host.store.permission(session.sid, 1, 'call-rollback')
            answer = json.loads(stopped['response_raw'])['response']['response']
            assert answer['behavior'] == 'deny' and 'updatedInput' not in answer
            error = json.loads(answer['message'])['error']
            assert error['code'] == 'upstream_outcome_unknown' and error['invocation_id'] == key
            # The Workflowy hook only denies retired writes; permission still owns the sole injector.
            root_hook, retired_hook = INITIALIZE_HOOKS['PreToolUse']
            assert root_hook['hookCallbackIds'] == [ROOT_SEARCH_HOOK]
            assert root_hook['matcher'] == 'Bash|Grep|Glob'
            assert retired_hook['hookCallbackIds'] == [RETIRED_CONDUCTOR_HOOK]
            assert retired_hook['matcher'] == 'mcp__workflowy__node|mcp__workflowy__anchor|mcp__workflowy__tag'
        finally:
            await teardown(host, serving)
    asyncio.run(run())


def test_native_mcp_controls_have_correlated_receipts_and_reconnect_is_not_readiness():
    async def run():
        session = FakeSession()
        session.script('mcp_status', lambda rid, req: reply(rid, response={'mcpServers': [
            {'name': 'workflowy', 'status': 'failed', 'tools': []}]}))
        status = await controls.dispatch_control(session, 'mcp_status', {'generation': 1})
        assert status['operation_class'] == 'mcp' and status['request_id'] == 'rid-1'
        assert controls.workflowy_status(status)[1] is False
        session.script('mcp_reconnect', lambda rid, req: reply(rid, response={}))
        reconnect = await controls.dispatch_control(session, 'mcp_reconnect', {'generation': 1, 'serverName': 'workflowy'})
        assert session.requests[-1]['request'] == {'serverName': 'workflowy'}
        assert reconnect['request_id'] != status['request_id'] and not session.record.get('workflowy_ready')
        with pytest.raises(ValueError, match='wrong generation'):
            await controls.dispatch_control(session, 'mcp_status', {'generation': 2})
    asyncio.run(run())


@pytest.mark.parametrize('tools', [None, [], [{}], [{'name': ''}]])
def test_connected_without_actual_named_tools_is_not_ready(tools):
    server, ready = controls.workflowy_status({'response': {'response': {'mcpServers': [
        {'name': 'workflowy', 'status': 'connected', 'tools': tools}]}}})
    assert server['status'] == 'connected' and ready is False


@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_initialize_sse_with_notifications_and_protocol_line_endings(newline):
    response = io.BytesIO(newline.join([
        'event: message', 'data: {"jsonrpc":"2.0","method":"notifications/message","params":{}}', '',
        'event: message', 'data: {"jsonrpc":"2.0","id":1,"result":{"_meta":{"workflowy-nexus/invocation":{"protocol":1}}}}',
        '', '']).encode())
    response.headers = {'Content-Type': 'text/event-stream'}
    assert workflowy._response_json(response)['result']['_meta'][workflowy.INVOCATION_META]['protocol'] == 1


@contextmanager
def peer(capable=True):
    class Handler(BaseHTTPRequestHandler):
        calls = []
        def log_message(self, *args):
            pass
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            method = request['method']
            self.calls.append(method)
            first = self.calls == ['initialize']
            result = {'tools': [{'name': 'node', 'inputSchema': {'type': 'object'}}]} if method == 'tools/list' else {
                'protocolVersion': '2025-03-26', 'capabilities': {}, 'serverInfo': {'name': 'fixture', 'version': '1'},
                '_meta': {workflowy.INVOCATION_META: {'protocol': 1}} if capable else {}}
            payload = json.dumps({'jsonrpc': '2.0', 'id': request.get('id'), 'result': result}).encode()
            self.send_response(503 if first else 200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/mcp', Handler.calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.mark.parametrize('capable', [False, True])
def test_initialize_probe_honours_actual_capability_without_dispatch(capable):
    with peer(capable) as (url, calls):
        with pytest.raises(OSError):
            workflowy.probe_workflowy_invocation(url)  # First connect fails; never a capability guess.
        capability = workflowy.probe_workflowy_invocation(url)
        assert capability['protocol'] == (1 if capable else None)
        invocations = workflowy.WorkflowyInvocations()
        raw = '{"verb":"capture","params":{"name":"x"}}'
        row = invocations.prepare({'tool_name': 'mcp__workflowy__anchor', 'tool_use_id': 'a'}, raw)
        actual = invocations.input(row, capability)
        assert ('_nexus' in actual) is capable
        assert calls == ['initialize', 'initialize']  # No tools/call or model health probe.


def test_failed_first_connection_restores_actual_tools_before_host_send(tmp_path):
    with peer() as (url, calls):
        def mcp_builder(run_dir, **kwargs):
            spec = builder(run_dir, **kwargs)
            spec['argv'] = [sys.executable, str(Path(__file__).parent / 'fixtures/claude_workflowy_cli.py')]
            spec['env'] = {'PATH': os.environ['PATH'], 'FIXTURE_MCP_URL': url}
            spec['safe']['workflowy_url'] = url
            return spec
        async def run():
            host, serving, client, row, session = await setup(tmp_path, mcp_builder)
            try:
                # Send itself waits, even without an oc_* wait_ready caller (the pane has this path).
                answer = await asyncio.wait_for(client.acall('send', execution_id=row['execution_id'], generation=1,
                    mid=str(uuid.uuid4()), submitted='the job', original='the job'), 10)
                assert session.record.get('workflowy_ready') is True
                await until(lambda: (host.store.get('receipts', session.sid, answer['message_uuid']) or {}).get('acknowledged'))
                assert session.record['workflowy_ready'] is True and calls[:3] == ['initialize', 'initialize', 'tools/list']
                assert session.record['workflowy_status']['tools'][0]['name'] == 'node'
                events = host.store.replay(sid=session.sid, limit=500)['events']
                ready = next(i for i, event in enumerate(events) if event['kind'] == 'workflowy_tools_ready')
                delivered = next(i for i, event in enumerate(events) if event['kind'] == 'stdin_intent'
                                 and event['detail']['intent_kind'] == 'user')
                assert ready < delivered
                requests = [json.loads(line) for line in (Path(session.record['run_dir']) / 'stdin.bin').read_text().splitlines()
                            if json.loads(line)['type'] == 'control_request']
                assert requests[0]['request']['hooks'] == INITIALIZE_HOOKS
                reconnect = next(request for request in requests if request['request']['subtype'] == 'mcp_reconnect')
                assert reconnect['request']['serverName'] == 'workflowy'
                assert uuid.UUID(reconnect['request_id']).version == 4
                assert requests[-1]['request']['subtype'] == 'mcp_status'  # ack followed by observed catalog
                initialization = host.store.get('controls', session.sid, session.record['initialize_request_id'])
                duplicate = {'type': 'control_response', 'response': initialization['response']}
                session.project(duplicate, json.dumps(duplicate), 'test:duplicate-initialize')
                assert session.record['state'] == 'ready' and session.record['workflowy_ready'] is True
            finally:
                await teardown(host, serving)
        asyncio.run(run())


def test_send_waits_in_initializing_and_the_existing_socket_guard_sees_it_busy(tmp_path, monkeypatch):
    from oc_backend import seat_busy
    async def run():
        host, serving, client, row, session = await setup(tmp_path)
        release = asyncio.Event()
        async def ready(_session):
            await release.wait()
            session.update(workflowy_ready=True, state='ready')
        monkeypatch.setattr(controls, 'ensure_workflowy_ready', ready)
        try:
            session.update(state='initializing', workflowy_readiness_required=True, workflowy_ready=False)
            assert seat_busy(session.record) is True
            mid = str(uuid.uuid4())
            send = asyncio.create_task(client.acall('send', execution_id=row['execution_id'], generation=1,
                                                    mid=mid, submitted='job', original='job'))
            await asyncio.sleep(.03)  # Fixture observation only; no product deadline.
            assert not send.done() and host.store.get('receipts', session.sid, mid) is None
            release.set()
            assert (await asyncio.wait_for(send, 5))['status'] == 'accepted'
        finally:
            release.set()
            await teardown(host, serving)
    asyncio.run(run())


def test_wait_ready_and_deliver_do_not_send_to_failed_first_catalog(tmp_path):
    from test_oc_claude import FakeHost, live, Clock
    import oc_claude
    record = live(workflowy_readiness_required=True, workflowy_ready=False,
                  workflowy_status={'status': 'failed'})
    host = FakeHost(tmp_path, record)
    host.health['workflowy_readiness'] = 1
    eid = record['execution_id']
    host.sequence[eid] = [{}, {'workflowy_status': {'status': 'connected', 'tools': []}},
                          {'workflowy_ready': True, 'workflowy_status': {'status': 'connected', 'tools': [{'name': 'node'}]}}]
    timer = Clock()
    answer = oc_claude.deliver(host, eid, 1, 'job', out=lambda _: None, clock=timer, sleep=lambda _: None)
    assert answer['acknowledged']
    assert host.methods()[:4] == ['state', 'state', 'state', 'send']
