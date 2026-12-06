"""Small no-argument context MCP adapter bound to one native Antigravity generation."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, os.environ.get('AGY_SCRIPTS', str(Path(__file__).resolve().parent)))
from claude_context_mcp import (  # noqa: E402
    MessageReader, MAX_LINE_BYTES, _PROTOCOLS, _PROTOCOL_FALLBACK, _error, _text_result)
from claude_headless.agy_hooks import binding_from_env  # noqa: E402
from claude_headless.client import Client  # noqa: E402

SCHEMA = {'type': 'object', 'properties': {}, 'additionalProperties': False}
DESCRIPTION = (
    'Report this bound native execution and generation: one previous completed invocation input plus '
    'cache read, output separately, reported native window, measured planning reference, advisory target, '
    'UTC and New York clock, and every pending or incomplete Workflowy delivery. No arguments. '
    'Unknown source or continuity is unavailable, never zero or another generation count.')


# @beacon[
#   id=opc-neon-host@handle,
#   slice_labels=opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=One explicit bound context_status tool call sends one host context request; initialize, ping and tools/list stay local, and an idle context MCP process does not poll the host or accept a model-selected session identity.,
# ]
def handle(message, bound, socket, *, call=None):
    """Reuse the existing framing and host Client; no model-supplied identity selection."""
    if not isinstance(message, dict) or 'id' not in message:
        return None
    identity, method = message.get('id'), message.get('method')
    if method == 'initialize':
        params = message.get('params')
        requested = params.get('protocolVersion') if isinstance(params, dict) else None
        return {'jsonrpc': '2.0', 'id': identity, 'result': {
            'protocolVersion': requested if requested in _PROTOCOLS else _PROTOCOL_FALLBACK,
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'antigravity-context', 'version': '1'}}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': identity, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': identity, 'result': {
            'tools': [{'name': 'context_status', 'description': DESCRIPTION, 'inputSchema': SCHEMA}]}}
    if method != 'tools/call':
        return _error(identity, -32601, 'unknown bound context method')
    params = message.get('params')
    if (not isinstance(params, dict) or set(params) - {'name', 'arguments', '_meta'} or
            params.get('name') != 'context_status' or params.get('arguments', {}) != {}):
        return _error(identity, -32602, 'context_status takes no arguments; execution and generation are host bound')
    try:
        if call is not None:
            report = call('antigravity', operation='context', **bound)
        else:
            report = Client(socket).call('antigravity', operation='context', connect_wait=True, **bound)
        text = json.dumps(report, ensure_ascii=False)
        return {'jsonrpc': '2.0', 'id': identity,
                'result': _text_result(text, is_error=not report.get('ok', False), structured=report)}
    except Exception as error:
        return _error(identity, -32001, 'bound native context is unavailable: ' + type(error).__name__)


# @beacon[
#   id=opc@agy_context_mcp_main,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Expose only no-argument context_status with the original private frontend binding; wait before host connection across a warm gap without replaying a possible request or inheriting a caller-selected identity.,
# ]
def main():
    try:
        bound, socket = binding_from_env()
    except ValueError:
        print('Antigravity context generation binding is invalid', file=sys.stderr)
        return 2
    reader = MessageReader(sys.stdin.buffer, MAX_LINE_BYTES)
    while True:
        line, _ = reader.next_line()
        if line is None:
            break
        try:
            if line == 'oversize':
                raise ValueError('oversize')
            message = json.loads(line.decode('utf-8'))
            result = handle(message, bound, socket)
        except (ValueError, UnicodeError):
            result = _error(None, -32700, 'invalid context JSON framing')
        if result is not None:
            print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
