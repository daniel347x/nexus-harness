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
#   id=opc-neon-host@project_model_context_report,
#   slice_labels=opc-neon-host,
#   kind=ast,
#   comment=Pure MCP-only context projection: omit delivered pending rows without errors and internal source paths, digests or the redundant scalar invocation cache; keep incomplete evidence and host qualification unchanged without mutating the shared report or stored cards.,
# ]
def project_model_context_report(report):
    """Slim model output only, including the internal cache; host evidence and completion stay intact."""
    projected = dict(report)
    source = report.get('source')
    if isinstance(source, dict):
        omitted = {'path', 'artifact_root', 'capture_path', 'file_identity',
                    'prefix_sha256', 'tail_sha256', 'last_model_invocation_json'}
        # Only equal top-level copies are redundant; a differing identity stays visible.
        omitted.update(key for key in ('native_session_id', 'generation', 'context_epoch')
                       if key in report and source.get(key) == report[key])
        projected['source'] = {key: value for key, value in source.items() if key not in omitted}
    delivery = report.get('delivery')
    if isinstance(delivery, dict):
        rows = delivery.get('results') or []
        known_ids = [row['result_id'] for row in rows if isinstance(row, dict) and 'result_id' in row]
        # Host compact rows are required incomplete results. A delivered row only
        # enters that inventory because observation_pending qualifies the whole turn.
        kept = [row for row in rows if not isinstance(row, dict) or
                row.get('state') != 'delivered' or not row.get('observation_pending') or
                (row.get('original_error') or {}).get('state') == 'error']
        incomplete = [row['result_id'] for row in kept if isinstance(row, dict) and 'result_id' in row]
        # The host pairs ids and rows. Preserve any unpaired id rather than
        # silently declaring missing evidence complete in an unexpected report.
        incomplete.extend(rid for rid in delivery.get('incomplete_result_ids', []) if rid not in known_ids)
        projected['delivery'] = {**delivery, 'results': kept, 'incomplete_result_ids': incomplete,
                                 'required_incomplete': bool(incomplete)}
    return projected


# @beacon[
#   id=opc-neon-host@handle,
#   slice_labels=opc-neon-host,opc-host-callers,
#   kind=ast,
#   comment=One bound context_status call requests the host report and applies the pure model-only projection to both text and structured output; host reports and cards stay untouched, local protocol methods never poll, and the model cannot select another identity.,
# ]
def handle(message, bound, socket, *, call=None):
    """Request one bound host report and project both MCP payloads without changing its input."""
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
        report = project_model_context_report(report)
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
