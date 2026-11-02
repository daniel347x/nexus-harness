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

import pytest

from claude_headless import controls, workflowy
from claude_headless.host import ROOT_SEARCH_HOOK, INITIALIZE_HOOKS
from test_claude_headless_host import setup, teardown, builder, until
from test_claude_headless_controls import FakeSession, reply


CAPABLE = {'protocol': 1, 'instance_id': 'a' * 32}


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
    error = {'code': code, 'message': "forbidden parameter '_nexus'", 'outcome': 'not_sent', 'retry_after': 30}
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
        'code': code, 'outcome': 'not_sent', 'message': "forbidden parameter '_nexus'", 'retry_after': 1}})})
    retry = calls.prepare({**request, 'tool_use_id': 'c'}, first['input_raw'])
    assert retry['intent'] == 'recover' and retry['invocation_id'] == first['invocation_id']
    assert calls.input(retry, {}) is None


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
            raw_input = '{"verb":"append_note", "params":{"text":"\\u0061","wide":900719925474099312345,"n":1e309}}'
            def permission(rid, tool):
                text = ('{"type":"control_request","request_id":' + json.dumps(rid) + ',"request":'
                        '{"subtype":"can_use_tool","tool_name":' + json.dumps(tool) +
                        ',"tool_use_id":"tool-a","input":' + raw_input + '}}')
                session.permission(json.loads(text), text, 'test:permission')
                return text
            text = permission('call-a', 'mcp__workflowy__node')
            await until(lambda: host.store.permission(session.sid, 1, 'call-a'))
            decision = host.store.permission(session.sid, 1, 'call-a')
            answer = json.loads(decision['response_raw'])['response']['response']['updatedInput']
            key = answer['params']['_nexus']['invocation_id']
            assert uuid.UUID(key[5:]).version == 4
            assert decision['workflowy_invocation']['invocation_id'] == key
            assert raw_input == decision['input_raw']
            assert '900719925474099312345' in decision['response_raw'] and '1e309' in decision['response_raw']
            session.permission(json.loads(text), text, 'test:redelivery')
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
            session.permission(json.loads(retry), retry, 'test:retry')
            await until(lambda: host.store.permission(session.sid, 1, 'call-retry'))
            recovery = host.store.permission(session.sid, 1, 'call-retry')
            carrier = json.loads(recovery['updated_input_raw'])['params']['_nexus']
            assert carrier['invocation_id'] == key and carrier['intent'] == 'recover'
            assert readiness  # Transport/catalog is checked before the recovery permission is released.
            failed['message']['content'][0]['tool_use_id'] = 'tool-retry'
            session.project(failed, json.dumps(failed), 'test:lost-recovery')
            monkeypatch.setattr('claude_headless.host.probe_workflowy_invocation', lambda *args: {})
            rollback = text.replace('call-a', 'call-rollback').replace('tool-a', 'tool-rollback')
            session.permission(json.loads(rollback), rollback, 'test:rollback')
            await until(lambda: host.store.permission(session.sid, 1, 'call-rollback'))
            stopped = host.store.permission(session.sid, 1, 'call-rollback')
            answer = json.loads(stopped['response_raw'])['response']['response']
            assert answer['behavior'] == 'deny' and 'updatedInput' not in answer
            error = json.loads(answer['message'])['error']
            assert error['code'] == 'upstream_outcome_unknown' and error['invocation_id'] == key
            # Only root-search PreToolUse remains: one injector, never a second PreToolUse injector.
            assert INITIALIZE_HOOKS['PreToolUse'][0]['hookCallbackIds'] == [ROOT_SEARCH_HOOK]
            assert not any('workflowy' in hook.get('matcher', '') for hook in INITIALIZE_HOOKS['PreToolUse'])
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
