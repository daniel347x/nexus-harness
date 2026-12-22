"""Both real client adapters against a credential-free synthetic JSON/SSE peer.

The peer models only the locked wire contract, not the concurrently built daemon.
Every effect and every attempted tools/call is counted, including lost replies.
"""
import asyncio
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import threading
import uuid

import pytest

import workflowy_invocation as I


PRIVATE_NOT_SENT_DATA = {'code': 'upstream_not_sent', 'outcome': 'not_sent', 'retryable': True}


def private_not_sent_error():
    return {'code': -32603, 'message': 'Client failed to connect: All connection attempts failed',
            'data': deepcopy(PRIVATE_NOT_SENT_DATA)}


def result(payload, **extra):
    return {"content": [{"type": "text", "text": json.dumps(payload)}], "structuredContent": payload, **extra}


class Peer:
    def __init__(self, fault=None, *, advertised=True, sse=False, fault_on=None, rejection=None,
                 recovery_outcome='receipt', restart_after_marker=False):
        self.fault, self.advertised, self.sse = fault, advertised, sse
        self.requests, self.initializes, self.effects = [], [], []
        self.receipts = {}
        self.tool_faults = 0
        self.reader = None
        self.fault_on = fault_on
        self.rejection = rejection
        self.recovery_outcome = recovery_outcome
        self.restart_after_marker = restart_after_marker

    def tool(self, request):
        self.requests.append(deepcopy(request))
        args = request['params']['arguments']
        params = args.get('params') or {}
        params = json.loads(params) if isinstance(params, str) else deepcopy(params)
        carrier = params.pop('_nexus', None)
        key = carrier['invocation_id'] if carrier else None
        if carrier is not None:
            I.validate_invocation_id(key)
        recover = carrier and carrier['intent'] == 'recover'
        fault = self.fault if not self.fault_on or self.fault_on == (request['params']['name'], args['verb']) else None
        if fault == 'private-not-sent' and not self.tool_faults:
            self.tool_faults += 1
            return ('rpc-error', private_not_sent_error())
        if fault == 'recover-private-not-sent' and recover:
            if self.tool_faults == 1:
                self.tool_faults += 1
                return ('rpc-error', private_not_sent_error())
            if self.restart_after_marker and self.tool_faults == 2:
                self.tool_faults += 1
                return I.error_result({'code': 'restarting', 'message': 'draining', 'outcome': 'not_sent',
                                       'retryable': True, 'retry_after': 0.001, 'invocation_id': key})
            if self.recovery_outcome == 'conflict':
                return I.error_result({'code': 'invocation_key_conflict', 'message': 'conflict',
                                       'outcome': 'not_sent', 'retryable': False, 'invocation_id': key})
        if fault == '404' and not self.tool_faults:
            self.tool_faults += 1
            return '404'
        if fault == 'recover-404' and recover and self.tool_faults == 1:
            self.tool_faults += 1
            return '404'
        if fault in {'forbidden', 'recover-forbidden'} and carrier and (fault == 'forbidden' or recover):
            return I.error_result({'code': 'forbidden_parameter', 'message': "forbidden parameter '_nexus'",
                                   'extra': {'parameters': ['_nexus']}})
        if fault == 'restarting' and not self.tool_faults:
            self.tool_faults += 1
            return I.error_result({'code': 'restarting', 'message': 'draining', 'outcome': 'not_sent',
                                   'retryable': True, 'retry_after': 0.001, 'restart_id': 'r', 'invocation_id': key})
        if fault == 'conflict':
            return I.error_result({'code': 'invocation_key_conflict', 'message': 'conflict', 'outcome': 'not_sent',
                                   'retryable': False, 'invocation_id': key})
        if recover:
            if fault == 'unknown' or self.recovery_outcome == 'unknown':
                return I.error_result({'code': 'upstream_outcome_unknown', 'message': 'receipt missing',
                                       'outcome': 'unknown', 'retryable': False, 'reason': 'not_found',
                                       'invocation_id': key, 'recovery': 'read_back_before_retry'})
            receipt = deepcopy(self.receipts[key])
            receipt['_meta'][I.META_KEY]['replayed'] = True
            return receipt
        self.effects.append((request['params']['name'], args['verb'], params))
        payload = self.reader(request) if self.reader else {'success': True, 'handle': '[ap:ABC123]',
                                                           'job_id': 'etch-' + 'a' * 32}
        reply = result(payload)
        if key:
            reply['_meta'] = {I.META_KEY: {'protocol': 1, 'invocation_id': key, 'state': 'completed',
                                          'replayed': False, 'retained': True}}
            self.receipts[key] = deepcopy(reply)
        if fault in {'lost', 'unknown', 'recover-404', 'rollback', 'recover-forbidden', 'lost-sse',
                     '500', 'malformed', 'recover-private-not-sent'} and not self.tool_faults:
            self.tool_faults += 1
            if fault == 'rollback':
                self.advertised = False
            return fault if fault in {'lost-sse', '500', 'malformed'} else 'lost'
        return reply


@contextmanager
def serving(peer):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *args):
            pass

        def answer(self, status, body=b'', *, session=None, sse=False):
            self.send_response(status)
            self.send_header('Content-Type', 'text/event-stream' if sse else 'application/json')
            self.send_header('Content-Length', str(len(body)))
            if session:
                self.send_header('Mcp-Session-Id', session)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.answer(405)

        def do_DELETE(self):
            self.answer(204)

        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            method = request['method']
            if method == 'server/discover':
                self.answer(200, json.dumps({'jsonrpc': '2.0', 'id': request['id'],
                                            'error': {'code': -32601, 'message': 'Method not found'}}).encode())
                return
            if method == 'initialize':
                session = f'session-{len(peer.initializes)}'
                peer.initializes.append(request)
                reply = {'protocolVersion': '2025-03-26', 'capabilities': {'tools': {}},
                         'serverInfo': {'name': 'synthetic-workflowy', 'version': '1'}}
                if peer.advertised:
                    reply['_meta'] = {I.META_KEY: {'protocol': 1}}
                self.answer(200, json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': reply}).encode(), session=session)
                return
            if method.startswith('notifications/'):
                self.answer(202)
                return
            if method == 'tools/list':
                reply = {'tools': []}
            elif method == 'tools/call':
                reply = peer.tool(request)
            else:
                raise AssertionError(method)
            if reply == '404':
                if peer.rejection is None:
                    self.answer(404, b'Session not found')
                else:
                    status, error = peer.rejection
                    self.answer(status, json.dumps({'jsonrpc': '2.0',
                                                    'id': None if status == 404 else request['id'],
                                                    'error': error}).encode())
                return
            if reply == '500':
                self.answer(500, b'Interrupted upstream reply')
                return
            if reply == 'malformed':
                self.answer(200, b'{"jsonrpc":')
                return
            if reply == 'lost':
                self.close_connection = True
                self.connection.shutdown(socket.SHUT_RDWR)
                self.connection.close()
                return
            if reply == 'lost-sse':
                self.answer(200, b'event: message\ndata: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progressToken":0,"progress":1}}\n\n', sse=True)
                return
            member, payload = ('error', reply[1]) if isinstance(reply, tuple) and reply[0] == 'rpc-error' else ('result', reply)
            message = json.dumps({'jsonrpc': '2.0', 'id': request['id'], member: payload}).encode()
            if peer.sse:
                message = b': keepalive\r\n\r\nevent: message\r\ndata: ' + message + b'\r\n\r\n'
            self.answer(200, message, sse=peer.sse)

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/mcp'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def _stage_workflowy_config(
    tmp_path,
    monkeypatch,
    *,
    url: str,
    token: str = 'synthetic-only-no-credentials',
    name: str = 'opencode-wf.json',
):
    import workflowy_endpoint
    tok_file = tmp_path / f'{name}.token'
    tok_file.write_text(f'{token}\n', encoding='utf-8')
    cfg = tmp_path / name
    cfg.write_text(
        json.dumps(
            {
                'mcp': {
                    'servers': {
                        'workflowy': {
                            'url': url,
                            'headers': {'Authorization': f'Bearer {{file:{tok_file}}}'},
                        }
                    }
                }
            }
        ),
        encoding='utf-8',
    )
    monkeypatch.setattr(workflowy_endpoint, 'DEFAULT_OPENCODE_CONFIG', cfg)
    return cfg


def workflowy_adapter(route, *, config_path=None):
    import oc_common
    import oc_view
    if route == 'http':
        return oc_common.WorkflowyHTTP(config_path=config_path)
    if route == 'view-http':
        return oc_view.WorkflowyHTTP(config_path=config_path)
    assert route in {'fastmcp', 'sdk'}
    return oc_view.Workflowy(lightweight=route == 'sdk', config_path=config_path)


@pytest.fixture(params=['http', 'view-http', 'fastmcp', 'sdk'])
def adapter(request, tmp_path, monkeypatch):
    if request.param in {'fastmcp', 'sdk'}:
        pytest.importorskip('fastmcp')
    original_sleep = asyncio.sleep
    async def fast_sleep(delay):
        await original_sleep(0)
    monkeypatch.setattr(I.asyncio, 'sleep', fast_sleep)
    def connect(url):
        config = _stage_workflowy_config(tmp_path, monkeypatch, url=url)
        return workflowy_adapter(request.param, config_path=config)
    return connect


def observe_adapter_sends(wf, *, after_error=None):
    """Observe the real adapter; never replace its transport or recovery algorithm."""
    attempts, failures = [], []
    original = wf._send_tool

    async def send(family, args):
        attempts.append({'family': family, 'arguments': deepcopy(args)})
        try:
            return await original(family, args)
        except Exception as error:
            leaves = I._leaves(error)
            failures.append({'type': type(error).__module__ + '.' + type(error).__name__,
                             'errors': [I.as_dict(getattr(leaf, 'error', None)) for leaf in leaves],
                             'not_sent': I.not_sent(error)})
            if after_error:
                after_error()
            raise

    wf._send_tool = send
    return attempts, failures


def carriers(peer):
    return [r['params']['arguments']['params'].get('_nexus') for r in peer.requests]


@pytest.mark.parametrize('sse', [False, True], ids=['json', 'sse'])
def test_private_rpc_not_sent_reopens_same_canonical_invocation(adapter, sse, record_property):
    peer = Peer('private-not-sent', sse=sse)
    params = {'node_handle': 'x', 'text': 'once', 'nested': {'values': ['original']}}
    semantic = deepcopy(params)
    with serving(peer) as url:
        wf = adapter(url)
        attempts, failures = observe_adapter_sends(
            wf, after_error=lambda: params['nested']['values'].append('caller mutation after await'))

        async def run():
            async with wf:
                answer = json.loads(await wf.call('node', 'append_note', params))
                assert answer['success']
                assert wf.last_result['_meta'][I.META_KEY]['invocation_id'] == wf.last_invocation_id
        asyncio.run(run())
    assert params != semantic
    assert len(peer.effects) == 1 and len(peer.initializes) == 2
    sent = carriers(peer)
    assert len(sent) == len(attempts) == 2
    assert len({item['invocation_id'] for item in sent}) == 1
    I.validate_invocation_id(sent[0]['invocation_id'])
    assert [item['intent'] for item in sent] == ['invoke', 'invoke']
    assert attempts[0] == attempts[1]
    assert peer.effects[0][2] == semantic
    assert len(failures) == 1 and failures[0]['not_sent'] is True
    assert failures[0]['errors'] == [private_not_sent_error()]
    record_property('actual_failures', json.dumps(failures))
    record_property('attempts', json.dumps(attempts))


@pytest.mark.parametrize('sse', [False, True], ids=['json', 'sse'])
@pytest.mark.parametrize('outcome', ['receipt', 'unknown', 'conflict'])
@pytest.mark.parametrize('restarting', [False, True], ids=['marker', 'marker-then-restarting'])
def test_private_rpc_not_sent_keeps_earlier_recover_intent(adapter, sse, outcome, restarting, record_property):
    peer = Peer('recover-private-not-sent', sse=sse, recovery_outcome=outcome,
                restart_after_marker=restarting)
    params = {'node_handle': 'x', 'text': 'once', 'nested': ['unchanged']}
    with serving(peer) as url:
        wf = adapter(url)
        attempts, failures = observe_adapter_sends(wf)

        async def run():
            async with wf:
                answer = json.loads(await wf.call('node', 'append_note', params))
                if outcome == 'receipt':
                    assert answer['success'] and wf.last_result['_meta'][I.META_KEY]['replayed'] is True
                else:
                    expected = 'upstream_outcome_unknown' if outcome == 'unknown' else 'invocation_key_conflict'
                    assert answer['error']['code'] == expected and answer['error']['retryable'] is False
        asyncio.run(run())
    sent = carriers(peer)
    assert len(peer.effects) == 1
    assert len(sent) == len(attempts) == len(peer.initializes) == (4 if restarting else 3)
    assert len({item['invocation_id'] for item in sent}) == 1
    assert [item['intent'] for item in sent] == ['invoke'] + ['recover'] * (len(sent) - 1)
    assert all({k: v for k, v in a['arguments']['params'].items() if k != '_nexus'} == params for a in attempts)
    assert len(failures) == 2
    assert failures[0]['not_sent'] is False
    assert failures[1]['not_sent'] is True and failures[1]['errors'] == [private_not_sent_error()]
    record_property('actual_failures', json.dumps(failures))
    record_property('attempts', json.dumps(attempts))


@pytest.mark.parametrize('error_type', ['rpc', 'sdk'])
@pytest.mark.parametrize('wrapping', ['direct', 'cause', 'group'])
@pytest.mark.parametrize('rpc_code,data,expected', [
    pytest.param(-32603, PRIVATE_NOT_SENT_DATA, True, id='complete'),
    pytest.param(-32603, {**PRIVATE_NOT_SENT_DATA, 'unrelated': {'accepted': True}}, True, id='extra-keys'),
    pytest.param(-32602, PRIVATE_NOT_SENT_DATA, False, id='wrong-numeric-code'),
    pytest.param(-32603, None, False, id='missing-or-null-data'),
    pytest.param(-32603, {}, False, id='empty-data'),
    pytest.param(-32603, [], False, id='list-data'),
    pytest.param(-32603, 'upstream_not_sent not_sent true', False, id='prose-data'),
    pytest.param(-32603, {**PRIVATE_NOT_SENT_DATA, 'code': 'other'}, False, id='wrong-data-code'),
    pytest.param(-32603, {**PRIVATE_NOT_SENT_DATA, 'outcome': 'unknown'}, False, id='wrong-outcome'),
] + [
    pytest.param(-32603, {k: v for k, v in PRIVATE_NOT_SENT_DATA.items() if k != member}, False,
                 id='missing-' + member) for member in PRIVATE_NOT_SENT_DATA
] + [
    pytest.param(-32603, {**PRIVATE_NOT_SENT_DATA, 'retryable': value}, False, id='retryable-' + label)
    for label, value in [('false', False), ('null', None), ('string', 'true'), ('one', 1), ('zero', 0)]
])
def test_private_rpc_not_sent_requires_exact_data_and_preserved_envelope(error_type, wrapping, rpc_code, data, expected):
    from mcp.shared.exceptions import MCPError
    message = 'Client failed to connect: All connection attempts failed; upstream_not_sent not_sent true'
    error = (I.RPCFailure({'code': rpc_code, 'message': message, 'data': deepcopy(data)})
             if error_type == 'rpc' else MCPError(rpc_code, message, deepcopy(data)))
    error.__cause__ = ConnectionRefusedError('old socket refusal must not override the received envelope')
    assert I.not_sent(wrap_error(error, wrapping)) is expected
    assert I.not_sent(ExceptionGroup('all leaves must qualify', [error, ConnectionRefusedError()])) is expected
    assert not I.not_sent(ExceptionGroup('mixed safe and ambiguous', [error, ConnectionResetError()]))
    assert not I.not_sent(I.RPCFailure({'code': '-32603', 'message': message, 'data': PRIVATE_NOT_SENT_DATA}))
    assert not I.not_sent(RuntimeError(message))
    assert I.not_sent(ConnectionRefusedError())
    assert I.not_sent(MCPError(-32600, 'Session not found'))


def test_external_nexus_private_not_sent_recovery(tmp_path, monkeypatch, record_property):
    """J1 child: only an explicitly supplied disposable NEXUS fixture may select this test."""
    config_file = os.environ.get('OC_NEXUS_JOIN_CONFIG')
    if not config_file:
        pytest.skip('external disposable NEXUS fixture was not supplied; this is not joined evidence')
    config = json.loads(Path(config_file).read_text(encoding='utf-8'))
    route, join_case = config['adapter'], config['join_case']
    assert route in {'http', 'view-http', 'fastmcp', 'sdk'}
    assert join_case in {'initial collision', 'earlier loss'}
    cfg = _stage_workflowy_config(tmp_path, monkeypatch, url=config['endpoint'], token=config['token'])
    wf = workflowy_adapter(route, config_path=cfg)
    attempts, failures = observe_adapter_sends(wf)
    params = {'join_case': join_case, 'text': 'once'}

    async def run():
        async with wf:
            assert wf._invocation_capable is True
            answer = json.loads(await wf.call('system', 'effect', params))
            assert answer['params'] == params and isinstance(answer['worker_pid'], int)
            assert not I.tool_error(wf.last_result)
            return I.as_dict(wf.last_result)
    reply = asyncio.run(run())
    assert len(reply['content']) == 2
    assert reply['content'][0]['text'] == 'complete result ' * 25000
    assert reply['content'][1]['data'] == 'AA==' and reply['content'][1]['mimeType'] == 'image/png'
    assert reply['_meta']['fixture'] == 'retained upstream metadata'
    sent = [a['arguments']['params']['_nexus'] for a in attempts]
    assert len({item['invocation_id'] for item in sent}) == 1
    I.validate_invocation_id(sent[0]['invocation_id'])
    assert [item['intent'] for item in sent] == (
        ['invoke', 'invoke'] if join_case == 'initial collision' else ['invoke', 'recover', 'recover'])
    assert all({k: v for k, v in a['arguments']['params'].items() if k != '_nexus'} == params for a in attempts)
    marked = [error for error in failures if error['not_sent']]
    assert len(marked) == 1 and marked[0]['errors'] == [private_not_sent_error()]
    assert len(failures) == (1 if join_case == 'initial collision' else 2)
    metadata = reply['_meta'][I.META_KEY]
    assert metadata['invocation_id'] == sent[0]['invocation_id']
    assert metadata['replayed'] is (join_case == 'earlier loss')
    import importlib.metadata
    import subprocess
    import sys
    import fastmcp
    import mcp
    root = Path(__file__).resolve().parents[1]
    evidence = {'adapter': route, 'join_case': join_case, 'attempts': attempts, 'failures': failures,
                'metadata': metadata, 'python': sys.executable, 'source': str(Path(I.__file__).resolve()),
                'commit': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip(),
                'tree': subprocess.check_output(['git', 'rev-parse', 'HEAD^{tree}'], cwd=root, text=True).strip(),
                'fastmcp': importlib.metadata.version('fastmcp'), 'mcp': importlib.metadata.version('mcp'),
                'fastmcp_import': fastmcp.__file__, 'mcp_import': mcp.__file__}
    record_property('joined_companion_evidence', json.dumps(evidence))
    print('J1_COMPANION_EVIDENCE ' + json.dumps(evidence))


@pytest.mark.parametrize('fault', ['lost', 'lost-sse', 'restarting', '404', 'recover-404', '500', 'malformed'])
@pytest.mark.parametrize('sse', [False, True])
def test_restart_recovery_one_effect_same_key_and_receipt(adapter, fault, sse):
    peer = Peer(fault, sse=sse)
    with serving(peer) as url:
        wf = adapter(url)
        async def run():
            async with wf:
                text = await wf.call('node', 'append_note', {'node_handle': 'x', 'text': 'once'})
                assert json.loads(text)['handle'] == '[ap:ABC123]'
                assert wf.last_result['_meta'][I.META_KEY]['invocation_id'] == wf.last_invocation_id
        asyncio.run(run())
    keys = carriers(peer)
    assert len(peer.effects) == 1
    assert len(peer.initializes) >= 2
    assert len({c['invocation_id'] for c in keys}) == 1
    assert [c['intent'] for c in keys] == (['invoke', 'invoke'] if fault in {'restarting', '404'} else
                                           ['invoke', 'recover', 'recover'] if fault == 'recover-404' else ['invoke', 'recover'])


@pytest.mark.parametrize('fault', ['unknown', 'conflict'])
def test_unknown_and_conflict_surface_verbatim_without_resend(adapter, fault):
    peer = Peer(fault)
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                return json.loads(await wf.call('anchor', 'point.capture', {'name': 'one'}))
        reply = asyncio.run(run())
    expected = 'upstream_outcome_unknown' if fault == 'unknown' else 'invocation_key_conflict'
    assert reply['error']['code'] == expected
    assert reply['error']['retryable'] is False
    assert len(peer.requests) == (2 if fault == 'unknown' else 1)
    assert len(peer.effects) == (1 if fault == 'unknown' else 0)
    if fault == 'unknown':
        assert reply['error']['reason'] == 'not_found'


@pytest.mark.parametrize('advertised', [False, True])
def test_pre_p4_no_keys_or_forbidden_fallback(adapter, advertised):
    peer = Peer('forbidden', advertised=advertised)
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                return json.loads(await wf.call('node', 'append_note', {'text': 'one'}))
        assert asyncio.run(run())['success']
    assert len(peer.effects) == 1
    assert carriers(peer) == ([carriers(peer)[0], None] if advertised else [None])


@pytest.mark.parametrize('fault,advertised', [('rollback', True), ('recover-forbidden', True), ('lost', False)])
def test_lost_write_cannot_turn_into_unkeyed_execution(adapter, fault, advertised):
    peer = Peer(fault, advertised=advertised)
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                await wf.call('node', 'append_note', {'text': 'one'})
        with pytest.raises(I.OutcomeUnknown) as error:
            asyncio.run(run())
    assert error.value.error['outcome'] == 'unknown'
    assert error.value.error['recovery'] == 'read_back_before_retry'
    assert len(peer.effects) == 1
    assert len(peer.requests) == (2 if fault == 'recover-forbidden' else 1)


def test_pre_p4_safe_poll_reopens_and_repeats_same_job(adapter):
    peer = Peer('lost', advertised=False)
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                await wf.call('system', 'job.status', {'job_id': 'etch-original'})
        asyncio.run(run())
    assert [p for _, _, p in peer.effects] == [{'job_id': 'etch-original'}] * 2
    assert len(peer.initializes) == 2
    assert carriers(peer) == [None, None]


def test_intentionally_identical_calls_have_distinct_keys(adapter):
    peer = Peer()
    params = {'text': 'same'}
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                await wf.call('node', 'append_note', params)
                await wf.call('node', 'append_note', params)
        asyncio.run(run())
    assert params == {'text': 'same'}
    a, b = carriers(peer)
    assert a['invocation_id'] != b['invocation_id']
    assert len(peer.effects) == 2


def test_connection_refused_before_send_keeps_invoke_key(adapter):
    peer = Peer()
    with serving(peer) as url:
        wf = adapter(url)
        send = wf._send_tool
        attempts = []
        async def refuse_once(family, args):
            attempts.append(deepcopy(args))
            if len(attempts) == 1:
                raise ConnectionRefusedError('synthetic TCP refused')
            return await send(family, args)
        wf._send_tool = refuse_once
        async def run():
            async with wf:
                await wf.call('node', 'append_note', {'text': 'one'})
        asyncio.run(run())
    assert attempts[0] == attempts[1]
    assert attempts[0]['params']['_nexus']['intent'] == 'invoke'
    assert len(peer.effects) == 1


def test_codec_canonical_keys_copy_and_string_params():
    key = I.mint_invocation_id()
    assert str(uuid.UUID(key[5:], version=4)) == key[5:]
    params = {'nested': [1, {'exact': 'value'}]}
    encoded = I.arguments('edit', params, key, 'recover')
    assert params == {'nested': [1, {'exact': 'value'}]}
    assert encoded['params']['_nexus']['intent'] == 'recover'
    assert json.loads(I.arguments('edit', json.dumps(params), key)['params'])['nested'] == params['nested']
    assert I.arguments('ping', None) == {'verb': 'ping', 'params': {}}
    precise = ' {"x":1.234567890123456789123456789, "keep": [1,2]} \n'
    assert precise[:precise.rfind('}')] in I.arguments('edit', precise, key)['params']
    assert not I.capable({'capabilities': {}})
    assert I.capable({'_meta': {I.META_KEY: {'protocol': 1}}})


def test_only_request_specific_evidence_is_not_sent():
    assert not I.not_sent(ConnectionResetError('reset after send'))
    assert not I.not_sent(TimeoutError('reply silence'))
    assert not I.not_sent(I.TransportFailure('unknown'))
    assert I.not_sent(I.TransportFailure('404 for this POST', not_sent=True))
    assert not I.not_sent(ExceptionGroup('mixed', [ConnectionRefusedError(), ConnectionResetError()]))


def wrap_error(error, wrapping):
    if wrapping == 'cause':
        outer = RuntimeError('adapter task failed')
        outer.__cause__ = error
        return outer
    if wrapping == 'group':
        return ExceptionGroup('adapter task group', [error])
    return error


@pytest.mark.parametrize('wrapping', ['direct', 'cause', 'group'])
@pytest.mark.parametrize('fault', ['404', 'recover-404'])
def test_structured_session_rejection_reopens_actual_adapter_with_same_key(adapter, fault, wrapping, record_property):
    """The SDK preserves JSON errors on 404; plain text exercises a different path."""
    from mcp.shared.exceptions import MCPError
    peer = Peer(fault, rejection=(404, {'code': -32600, 'message': 'Session not found'}))
    failures = []
    with serving(peer) as url:
        wf = adapter(url)
        original = wf._send_tool

        async def send(family, args):
            try:
                return await original(family, args)
            except Exception as error:
                failures.append({'type': type(error).__module__ + '.' + type(error).__name__,
                                 'sdk_error': isinstance(error, MCPError),
                                 'error': I.as_dict(getattr(error, 'error', None)),
                                 'not_sent': I.not_sent(error)})
                raise wrap_error(error, wrapping)

        wf._send_tool = send

        async def run():
            async with wf:
                answer = json.loads(await wf.call('node', 'append_note', {'text': 'once'}))
                assert answer['success'] and wf.last_result['_meta'][I.META_KEY]['retained']
        asyncio.run(run())
    assert len(peer.effects) == 1 and len(peer.initializes) == (2 if fault == '404' else 3)
    sent = carriers(peer)
    assert len({item['invocation_id'] for item in sent}) == 1
    assert [item['intent'] for item in sent] == (['invoke', 'invoke'] if fault == '404' else
                                               ['invoke', 'recover', 'recover'])
    import oc_view
    rejection = failures[-1]
    if isinstance(wf, oc_view.WorkflowyHTTP):
        assert rejection['type'] == 'workflowy_invocation.TransportFailure' and rejection['not_sent']
    else:
        assert rejection['sdk_error'] is True
        assert rejection['error'] == {'code': -32600, 'message': 'Session not found'}
    record_property('actual_failures', json.dumps(failures))
    record_property('carriers', json.dumps(sent))


@pytest.mark.parametrize('status,error', [
    (200, {'code': -32602, 'message': 'Session not found'}),
    (200, {'code': -32600, 'message': 'Session not found in the user document'}),
    (401, {'code': -32001, 'message': 'Unauthorized: Session not found'}),
    (403, {'code': -32003, 'message': 'Forbidden: Session not found'}),
], ids=['application-code', 'application-message', 'unauthorized', 'forbidden'])
def test_actual_adapter_conclusive_rpc_errors_do_not_reconnect(adapter, status, error):
    peer = Peer('404', rejection=(status, error))
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                await wf.call('node', 'append_note', {'text': 'not executed'})
        with pytest.raises(Exception) as caught:
            asyncio.run(run())
    assert error['message'] in str(caught.value)
    assert len(peer.requests) == len(peer.initializes) == 1 and peer.effects == []


def test_structured_session_evidence_outranks_earlier_socket_cause():
    from mcp.shared.exceptions import MCPError
    for error in [I.RPCFailure({'code': -32602, 'message': 'Session not found'}),
                  MCPError(-32602, 'Session not found'),
                  I.TransportFailure('current send may have run')]:
        error.__cause__ = ConnectionRefusedError('earlier connection refused')
        assert not I.not_sent(error)
        if not isinstance(error, I.TransportFailure):
            assert not I.transport_loss(error)
    for error in [RuntimeError('Session not found'), MCPError(-32000, 'Session not found')]:
        assert not I.not_sent(error) and not I.transport_loss(error)
    stale = MCPError(-32600, 'Session not found')
    stale.__cause__ = ConnectionResetError('earlier reply lost')
    assert I.not_sent(stale)
    assert not I.not_sent(ExceptionGroup('different requests', [stale, ConnectionResetError('current loss')]))


def test_initial_refused_tcp_connect_reopens_before_delivering_work(adapter, tmp_path, monkeypatch):
    import workflowy_endpoint
    peer = Peer()
    with serving(peer) as url, socket.socket() as refused:
        refused.bind(('127.0.0.1', 0))  # bound but not listening: genuinely refused, no other service
        unavailable = f'http://127.0.0.1:{refused.getsockname()[1]}/mcp'
        wf = adapter(url)
        cfg_unavailable = _stage_workflowy_config(tmp_path, monkeypatch, url=unavailable, name='opencode-unavailable.json')
        cfg_live = _stage_workflowy_config(tmp_path, monkeypatch, url=url, name='opencode-live.json')
        orig_endpoint = workflowy_endpoint.endpoint
        lookups = []
        def next_endpoint(config_path=None):
            lookups.append(True)
            return orig_endpoint(cfg_unavailable if len(lookups) == 1 else cfg_live)
        monkeypatch.setattr(workflowy_endpoint, 'endpoint', next_endpoint)
        async def run():
            async with wf:
                await wf.call('node', 'append_note', {'text': 'once'})
        asyncio.run(run())
    assert len(lookups) >= 2 and len(peer.effects) == 1
    assert len(peer.initializes) == 1


def test_authentication_reply_is_not_an_endless_connection_retry():
    class HTTPStatusError(Exception):
        __module__ = 'httpx2'
        response = type('Response', (), {'status_code': 401})()
    assert not I.transport_loss(HTTPStatusError('unauthorized'))


def test_typed_retry_advice_waits_as_given_and_retains_one_identity(monkeypatch):
    waits, sent = [], []
    class Client:
        _invocation_capable = True
        _session_generation = 0
        async def _wait_connected(self):
            pass
        async def _reopen(self, generation=None):
            pass
        async def _send_tool(self, family, args):
            sent.append(args)
            if len(sent) == 1:
                return I.error_result({'code': 'restarting', 'outcome': 'not_sent', 'retryable': True, 'retry_after': 30})
            return result({'success': True})
    async def sleep(delay):
        waits.append(delay)
    monkeypatch.setattr(I.asyncio, 'sleep', sleep)
    asyncio.run(I.call_with_recovery(Client(), 'node', 'append_note', {'text': 'once'}))
    assert waits == [30] and sent[0] == sent[1]


def big_reader(*sizes):
    """Replies of these note sizes in turn (the wire event is about twice that: text plus structuredContent)."""
    sizes = list(sizes)
    return lambda request: {'success': True, 'note': 'x' * (sizes.pop(0) if len(sizes) > 1 else sizes[0])}


def test_reply_over_one_mib_reads_whole(adapter):
    peer = Peer(sse=True)
    peer.reader = big_reader(1 << 20)
    with serving(peer) as url:
        async def run():
            async with adapter(url) as wf:
                return json.loads(await wf.call('node', 'read', {'node_handle': 'big'}))
        assert len(asyncio.run(asyncio.wait_for(run(), 60))['note']) == 1 << 20
    assert len(peer.requests) == 1 and len(peer.initializes) == 1


@pytest.mark.parametrize('verb', ['read', 'append_note'])
def test_reply_over_the_limit_fails_at_once_and_the_session_stays_usable(adapter, monkeypatch, verb):
    import oc_common
    import oc_view
    monkeypatch.setattr(oc_view, 'SSE_EVENT_LIMIT', 64 * 1024)
    peer = Peer(sse=True)
    peer.reader = big_reader(100 * 1024, 10)
    with serving(peer) as url:
        wf = adapter(url)
        async def run():
            async with wf:
                if isinstance(wf, oc_view.WorkflowyHTTP):
                    return await wf.call('node', verb, {'node_handle': 'big'})  # the stdlib client has no limit
                with pytest.raises(I.ReplyTooLarge) as error:
                    await wf.call('node', verb, {'node_handle': 'big'})
                assert 'SSE event limit' in str(error.value) and 'stdlib client' in str(error.value)
                assert error.value.error['code'] == I.REPLY_TOO_LARGE
                return await wf.call('node', 'read', {'node_handle': 'small'})
        asyncio.run(asyncio.wait_for(run(), 60))
    assert len(peer.effects) == len(peer.requests) == (1 if isinstance(wf, oc_view.WorkflowyHTTP) else 2)
    assert len(peer.initializes) == 1


def test_seal_client_reads_a_reply_above_the_sse_limit(tmp_path, monkeypatch):
    """The concrete client the repaired bookkeeping adapters build reads whole what the SDK rejects:
    the same controlled peer and patched limit as the transport proof above, on SealClient itself."""
    import oc_view
    monkeypatch.setattr(oc_view, 'SSE_EVENT_LIMIT', 64 * 1024)
    peer = Peer(sse=True)
    peer.reader = big_reader(100 * 1024)
    with serving(peer) as url:
        _stage_workflowy_config(tmp_path, monkeypatch, url=url)

        async def run():
            from oc_seal import SealClient
            async with SealClient() as wf:
                return json.loads(await wf.call('node', 'read', {'node_handle': 'big'}))
        reply = asyncio.run(asyncio.wait_for(run(), 60))
    assert len(reply['note']) == 100 * 1024
    assert len(peer.requests) == 1 and len(peer.initializes) == 1


def test_sdk_without_the_lift_preserves_pair_specific_final_error(adapter, monkeypatch, record_property):
    """The floor SDK exhausts the existing stream-end recovery; the current SDK rejects once conclusively."""
    from importlib.metadata import version
    from mcp.shared.exceptions import MCPError
    from packaging.version import Version
    import oc_view
    sdk_version = version('mcp')
    current_sdk = Version(sdk_version) >= Version('2.4.0')
    peer = Peer(sse=True)
    peer.reader = big_reader(600 * 1024)
    with serving(peer) as url:
        wf = adapter(url)
        if isinstance(wf, oc_view.WorkflowyHTTP):
            pytest.skip('the stdlib client has no SSE event limit')
        import httpx2
        from mcp.client import streamable_http
        monkeypatch.setattr(streamable_http, 'EventSource', httpx2.EventSource)
        monkeypatch.setattr(oc_view, '_lift_sse_limit', lambda: None)
        async def run():
            async with wf:
                await wf.call('node', 'read', {'node_handle': 'big'})
        with pytest.raises(MCPError if current_sdk else I.ReplyTooLarge) as error:
            asyncio.run(asyncio.wait_for(run(), 60))
    if current_sdk:
        assert I.as_dict(error.value.error) == {
            'code': -32000,
            'message': 'SSE stream failed: Server-sent event exceeded the 1048576 byte limit.',
        }
        assert not I.not_sent(error.value) and not I.transport_loss(error.value)
        assert len(peer.requests) == len(peer.initializes) == 1
    else:
        assert f'lost {I.STREAM_ENDED_LIMIT} times in a row' in str(error.value)
        assert len(peer.requests) == len(peer.initializes) == I.STREAM_ENDED_LIMIT
    assert len(peer.effects) == 1
    record_property('unlifted_parser', json.dumps({
        'sdk_version': sdk_version, 'error_type': type(error.value).__name__,
        'error': I.as_dict(error.value.error), 'requests': len(peer.requests), 'effects': len(peer.effects),
    }))


@pytest.mark.parametrize('capable_peer,family,verb', [(False, 'node', 'read'), (True, 'node', 'append_note')])
def test_stream_ended_cap_counts_consecutive_losses_only(monkeypatch, capable_peer, family, verb):
    script = []
    class Client:
        _invocation_capable = capable_peer
        _session_generation = 0
        async def _wait_connected(self):
            pass
        async def _reopen(self, generation=None):
            pass
        async def _send_tool(self, family, args):
            step = script.pop(0)
            if step == 'ended':
                raise RuntimeError('SSE stream ended without a response')
            if step == 'refused':
                raise ConnectionRefusedError('daemon restarting')
            return result({'success': True})
    async def sleep(delay):
        pass
    monkeypatch.setattr(I.asyncio, 'sleep', sleep)
    script[:] = ['ended', 'ended', 'refused', 'ended', 'ended', 'ok']
    asyncio.run(I.call_with_recovery(Client(), family, verb, {}))
    assert script == []
    script[:] = ['ended'] * 5
    with pytest.raises(I.ReplyTooLarge) as error:
        asyncio.run(I.call_with_recovery(Client(), family, verb, {}))
    assert len(script) == 5 - I.STREAM_ENDED_LIMIT
    assert ('read back before retry' in str(error.value)) is (verb != 'read')
    assert not I.transport_loss(error.value) and not I.not_sent(error.value)  # final, whoever classifies it


@pytest.mark.parametrize('broken_observer', [False, True])
def test_a_lost_reply_reaches_the_observer_and_the_retry_is_unchanged(monkeypatch, broken_observer):
    """Visibility only (Dan's headless rule): each lost reply about to be re-sent reaches the client's on_lost_reply
    with its call, handle, attempt and clocks; a refusal before sending is no lost reply; the sends and waits are the
    same as with no observer, and an observer that fails never stops the call."""
    script, sent, events, waits = [], [], [], []
    class Client:
        _invocation_capable = True
        _session_generation = 0
        def on_lost_reply(self, event):
            events.append(event)
            if broken_observer:
                raise OSError('receipt not writable')
        async def _wait_connected(self):
            pass
        async def _reopen(self, generation=None):
            pass
        async def _send_tool(self, family, args):
            sent.append(args)
            step = script.pop(0)
            if step == 'lost':
                raise TimeoutError('timed out')
            if step == 'refused':
                raise ConnectionRefusedError('daemon restarting')
            return result({'success': True})
    async def sleep(delay):
        waits.append(delay)
    monkeypatch.setattr(I.asyncio, 'sleep', sleep)
    script[:] = ['lost', 'refused', 'lost', 'ok']
    ans = asyncio.run(I.call_with_recovery(Client(), 'node', 'scry', {'root_handle': '2e98e700', 'size_limit': 0}))
    assert script == [] and len(sent) == 4 and waits == [1, 2, 4]
    assert [(event['call'], event['handle'], event['attempt']) for event in events] == [
        ('node scry', '2e98e700', 1), ('node scry', '2e98e700', 3)]
    assert all(event['sentAt'] <= event['lostAt'] and event['error'] == 'timed out' for event in events)
    if broken_observer:
        assert 'lost_reply_unrecorded' in ans
        assert ans['lost_reply_unrecorded'].startswith('lost_reply_unrecorded: OSError: receipt not writable')
    else:
        assert 'lost_reply_unrecorded' not in ans


def test_pass_deadline_symbols_deleted_from_workflowy_invocation():
    for deleted in (
        'PassDeadline', 'pass_deadline', 'current_pass_deadline', 'CANCEL_GRACE',
        'CLAUDE_HOST_CALL', 'pass_mark', 'pass_host_mark', 'missed_since',
        'host_missed_since', 'finish', 'ClaudeHostUnreachable',
    ):
        assert not hasattr(I, deleted)
    # ObservationBudget* stays solely for non-L7 callers (oc_seat, oc_socket_wait, oc_map_refresh).
    for kept in ('ObservationBudget', 'ObservationBudgetExpired', 'observer_recovery_budget',
                 'current_observation_budget', 'check_observation_budget',
                 'call_with_recovery', 'connect_with_retry', 'tool_error'):
        assert hasattr(I, kept)


@pytest.mark.parametrize('lightweight', [False, True])
def test_sdk_keeps_parallel_calls_parallel(tmp_path, monkeypatch, lightweight):
    import oc_view
    _stage_workflowy_config(tmp_path, monkeypatch, url='http://127.0.0.1:1/mcp', token='synthetic-only')
    async def run():
        wf = oc_view.Workflowy(lightweight=lightweight)
        wf._invocation_capable = True
        both_started = asyncio.Event()
        sent = []
        async def send(family, args):
            sent.append(args)
            if len(sent) == 2:
                both_started.set()
            await both_started.wait()
            return result({'success': True})
        wf._send_tool = send
        await asyncio.wait_for(asyncio.gather(wf.call('node', 'read', {'node_handle': 'a'}),
                                              wf.call('node', 'read', {'node_handle': 'b'})), 1)
        assert len({args['params']['_nexus']['invocation_id'] for args in sent}) == 2
    asyncio.run(run())


def test_tool_error_reader_handles_envelopes_exceptions_and_rejects_prose():
    envelope = {'success': False, 'operation': 'node.read',
                'error': {'code': 'not_found', 'message': 'missing', 'extra': {'handle': 'h1'}}}
    assert I.tool_error({'structuredContent': envelope}) == envelope['error']
    assert I.tool_error({'structuredContent': {'result': envelope}}) == envelope['error']
    assert I.tool_error({'isError': True, 'content': [{'type': 'text', 'text': json.dumps(envelope)}]}) == envelope['error']
    assert I.tool_error(json.dumps(envelope)) == envelope['error']
    assert I.tool_error_code(envelope) == 'not_found'
    # Success reply or real note text starting with '{' is never misread as an error.
    assert I.tool_error({'success': True, 'diff': '{"error": {"code": "not_found"}}'}) == {}
    assert I.tool_error('{"error": "real node title"}\nbody line') == {}
    assert I.tool_error_code(RuntimeError('did not resolve / not found')) is None
    # Exception attributes and __cause__ chains preserve typed errors without prose parsing.
    wrapped = I.WorkflowyToolError('node.read failed', error=envelope['error'])
    outer = ValueError('outer')
    outer.__cause__ = wrapped
    assert I.tool_error_code(outer) == 'not_found'
    rpc = I.RPCFailure({'code': -32000, 'message': 'blocked', 'data': {'code': 'account_write_blocked', 'message': 'WFB'}})
    assert I.tool_error_code(rpc) == 'account_write_blocked'
    text_err = I.WorkflowyErrorText('{"code": "rate_limited"', error={'code': 'rate_limited', 'message': 'slow'})
    assert I.tool_error_code(text_err) == 'rate_limited'
    assert I.tool_error_code({'success': False, 'error': 'generic text'}) == 'operation_failed'
    # forbidden_parameters reads only extra.parameters, never message prose.
    assert I.forbidden_parameters({'success': False, 'error': {'code': 'forbidden_parameter',
                                   'message': "forbidden parameter '_nexus'"}}) == []
    assert I.forbidden_parameters({'success': False, 'error': {'code': 'forbidden_parameter',
                                   'message': 'rejected', 'extra': {'parameters': ['_nexus', 'view']}}}) == ['_nexus', 'view']


def test_call_with_recovery_ignores_prose_only_forbidden_parameter():
    sent = []

    class Client:
        _invocation_capable = True
        _session_generation = 0

        async def _wait_connected(self):
            pass

        async def _send_tool(self, family, args):
            sent.append(args)
            return I.error_result({'code': 'forbidden_parameter',
                                   'message': "forbidden parameter '_nexus' mentioned in prose only",
                                   'extra': {'parameters': ['other']}})

    client = Client()
    answer = asyncio.run(I.call_with_recovery(client, 'node', 'read', {'node_handle': 'a'}))
    assert len(sent) == 1 and client._invocation_capable is True
    assert I.tool_error_code(answer) == 'forbidden_parameter'


@pytest.mark.parametrize('bad_key', [
    f"nxi1-{uuid.uuid5(uuid.NAMESPACE_URL, 'opencode-companion/u2/k/capture')}",
    'nxi1-AAAAAAAA-2222-4333-8444-555555555555',
    'nxi1-11111111-2222-4333-0444-555555555555',  # bad variant nibble (0, not 8/9/a/b)
    'nxi1-11111111-2222-4333-c444-555555555555',  # bad variant nibble (c)
    'nxi1-11111111-2222-4333-8444-555555555555\n',
    '11111111-2222-4333-8444-555555555555',
    'one-key',
    '',
    12345,
])
def test_malformed_invocation_id_fails_before_the_wire_and_in_peer(bad_key):
    with pytest.raises(ValueError, match='invalid Workflowy invocation_id'):
        I.validate_invocation_id(bad_key)
    with pytest.raises(ValueError, match='invalid Workflowy invocation_id'):
        I.arguments('edit', {'node_handle': 'x'}, bad_key)

    called = []

    class Client:
        _invocation_capable = False
        _session_generation = 0

        async def _wait_connected(self):
            called.append('wait')

        async def _send_tool(self, family, args):
            called.append('send')
            return result({'success': True})

    with pytest.raises(ValueError, match='invalid Workflowy invocation_id'):
        asyncio.run(I.call_with_recovery(Client(), 'anchor', 'point.capture', {'name': 'x'}, invocation_id=bad_key))
    assert called == []

    peer = Peer()
    with pytest.raises(ValueError, match='invalid Workflowy invocation_id'):
        peer.tool({'params': {'name': 'anchor', 'arguments': {
            'verb': 'point.capture',
            'params': {'_nexus': {'protocol': 1, 'invocation_id': bad_key, 'intent': 'invoke'}},
        }}})
    assert peer.effects == []
