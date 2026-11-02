"""Credential-free native control peer for C-H tests, never a model or product policy."""
import json
import os
import sys
import urllib.request


def rpc(method):
    data = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': method}).encode()
    with urllib.request.urlopen(urllib.request.Request(os.environ['FIXTURE_MCP_URL'], data,
            {'Content-Type': 'application/json'}), timeout=5) as response:
        return json.load(response)['result']


def emit(rid, body=None, error=None):
    response = {'subtype': 'error' if error else 'success', 'request_id': rid}
    response.update({'error': error} if error else {'response': body or {}})
    print(json.dumps({'type': 'control_response', 'response': response}), flush=True)


status, tools = 'pending', []
for line in sys.stdin:
    event = json.loads(line)
    if event['type'] == 'control_request':
        rid, request = event['request_id'], event['request']
        sub = request['subtype']
        if sub in ('initialize', 'mcp_reconnect'):
            try:
                rpc('initialize')
                status = 'connected'
                tools = []
            except Exception:
                status, tools = 'failed', []
            emit(rid, {'account': {'subscriptionType': 'Claude Max'}} if sub == 'initialize' else {})
        elif sub == 'get_settings':
            emit(rid, {'applied': {'model': 'claude-haiku-5-5', 'effort': 'low'}})
        elif sub == 'mcp_status':
            if status == 'connected':
                tools = rpc('tools/list')['tools']
            emit(rid, {'mcpServers': [{'name': 'workflowy', 'status': status, 'tools': tools}]})
    elif event['type'] == 'user':
        if status != 'connected' or not tools:
            raise RuntimeError('TOOLLESS DELIVERY')
        print(json.dumps({'type': 'user', 'uuid': event['uuid'], 'isReplay': True,
                         'message': event['message']}), flush=True)
        print(json.dumps({'type': 'result', 'uuid': event['uuid'], 'subtype': 'success',
            'user_message_uuid': event['uuid'], 'result': 'tools restored', 'result_index': 0}), flush=True)
