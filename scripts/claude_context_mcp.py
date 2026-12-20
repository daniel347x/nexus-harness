"""No-argument native context MCP adapter over Room.session and the core I-3 caller verifier.

The startup environment fixes one session, generation and binding. Each call verifies
that identity and reads Room in the same read-only snapshot. There is no host RPC,
cached context, alternate generation, fabricated zero or model-derived window.
The Neon entry point shares this protocol and reader; stdout is JSON-RPC only.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from engine import identity  # noqa: E402
from engine.room import Room, _SnapshotTx  # noqa: E402
from engine.state import StateRefused, sessions  # noqa: E402
from engine.store import StoreError  # noqa: E402
from oc_claude import format_context_status  # noqa: E402

MAX_LINE_BYTES = 64 * 1024 * 1024          # stdin framing bound per message
_PROTOCOL_FALLBACK = '2025-06-18'
_PROTOCOLS = ('2025-06-18', '2025-03-26', '2024-11-05')
_SERVER_NAME = 'claude-context'
_SERVER_VERSION = '1.0.0'
_TOOL_NAME = 'context_status'
_NATIVE_TOOL_NAME = 'mcp__context__context_status'
_EXECUTION_ID = re.compile(
    r'(?:cc|agy)-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')
_BINDING_TOKEN = re.compile(r'[A-Za-z0-9._~-]{32,4096}\Z')
_JSONRPC_METHOD = re.compile(r'^[A-Za-z0-9_.\-/]+$')
_CALL_KEYS = frozenset({'name', 'arguments', '_meta'})

_TOOL_DESCRIPTION = (
    'Report the bound session\'s recorded context tokens, window, timestamp, generation, model and role. '
    'This adapter is bound to exactly one native execution; the tool takes no parameters and '
    'cannot address another session, model or threshold. Missing context stays null and is marked '
    'not_known; stale identity and Room failures are structured tool errors. The measurement is '
    'the input of the previous completed model call, not exact tool-time occupancy.'
)
_TOOL_SCHEMA = {'type': 'object', 'properties': {}, 'additionalProperties': False}

class BindingError(RuntimeError):
    """The startup environment does not name one exact, well-formed binding."""


# @beacon[
#   id=opc@context_binding_from_env,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Capture one native startup identity through engine.identity.session_identity, preserving its generation and private binding for the core I-3 verifier; no socket or caller-selected session is accepted.,
# ]
def context_binding_from_env(environ=None, *, engine='claude'):
    """Capture one launcher identity; the core verifier checks its recorded generation and binding on each read."""
    env = os.environ if environ is None else environ
    execution_id = identity.session_identity(env)
    prefix = 'CC' if engine == 'claude' else 'AGY'
    id_key = f'{prefix}_CONTEXT_EXECUTION_ID'
    generation_key = f'{prefix}_CONTEXT_GENERATION'
    binding_key = f'{prefix}_CONTEXT_BINDING'
    if not isinstance(execution_id, str) or not _EXECUTION_ID.match(execution_id):
        raise BindingError(f'{id_key} must name an exact native execution id')
    if env.get(id_key) != execution_id:
        raise BindingError(f'{id_key} must be the sole launcher identity')
    binding = env.get(binding_key)
    if not isinstance(binding, str) or not _BINDING_TOKEN.match(binding):
        raise BindingError(f'{binding_key} must be the private generation token')
    return {id_key: execution_id, generation_key: env.get(generation_key), binding_key: binding}


# @beacon[
#   id=opc@bound_context_call,
#   slice_labels=opc-claude-restart,opc-claude-seats,
#   kind=ast,
#   comment=Verify startup identity and read Room.session(live=False) in one read-only snapshot; return recorded engine size, tokens, time, model, role and context_target with measurement availability state, never a G7 evaluation. Close owned Room handles; no host connection, retry or context cache.,
# ]
def bound_call(bound_env, *, room=None):
    """Read attested recorded context and the stored target; state is measurement availability."""
    session_id = identity.session_identity(bound_env)
    owned = room is None
    active = Room.open() if owned else room
    try:
        with active.store.read_snapshot() as snapshot:
            tx = _SnapshotTx(snapshot)
            sessions.check_caller(tx, env=bound_env)
            answer = active.session(session_id, tx=tx, live=False)
        if not answer['ok']:
            return answer
        row = answer['data']
        fields = ('id', 'engine', 'generation', 'model', 'role', 'context_tokens', 'context_window',
                  'context_at', 'context_target')
        report = {key: row[key] for key in fields}
        known = all(row[key] is not None for key in ('context_tokens', 'context_window', 'context_at'))
        return {'ok': True, 'state': 'ok' if known else 'not_known', **report}
    finally:
        if owned:
            active.store.close()


def _clean(message, bound_env):
    """Never let either native binding token out through an error or log surface."""
    text = str(message)
    for key in ('CC_CONTEXT_BINDING', 'AGY_CONTEXT_BINDING'):
        binding = bound_env.get(key)
        if isinstance(binding, str) and binding:
            text = text.replace(binding, '[bound binding]')
    return text


class MessageReader:
    """Bounded newline framing over a binary stream; oversized lines are skipped.

    ``read1`` is required on real pipe streams: ``BufferedReader.read(n)`` waits
    for the full size or EOF, which would stall a single small request until the
    CLI closes stdin.  ``read1`` returns as soon as one raw read has data.
    """

    def __init__(self, stream, limit):
        self.stream = stream
        self.limit = limit
        self.buffer = bytearray()
        self.discarding = False
        self.eof = False
        self._read = getattr(stream, 'read1', None) or stream.read

    def next_line(self):
        """Return (line, None), ('oversize', None) or (None, None) at EOF."""
        while True:
            newline = self.buffer.find(b'\n')
            if newline >= 0:
                if newline > self.limit:
                    del self.buffer[:newline + 1]
                    return ('oversize', None)
                line = bytes(self.buffer[:newline])
                del self.buffer[:newline + 1]
                return (line.rstrip(b'\r'), None)
            if len(self.buffer) > self.limit:
                self.buffer.clear()
                self.discarding = True
                return ('oversize', None)
            chunk = self._read(65536)
            if not chunk:
                self.eof = True
                if self.discarding:
                    return (None, None)
                if self.buffer:
                    line = bytes(self.buffer)
                    self.buffer = bytearray()
                    return (line.rstrip(b'\r'), None)
                return (None, None)
            newline = chunk.find(b'\n')
            if self.discarding:
                if newline >= 0:
                    self.discarding = False
                    self.buffer.extend(chunk[newline + 1:])
            elif newline >= 0 and len(self.buffer) + newline > self.limit:
                # This line ends inside this chunk: keep only its post-newline tail.
                self.buffer.clear()
                self.buffer.extend(chunk[newline + 1:])
                return ('oversize', None)
            else:
                self.buffer.extend(chunk)


def _error(request_id, code, message):
    return {'jsonrpc': '2.0', 'id': request_id, 'error': {'code': code, 'message': message}}


def _text_result(text, *, is_error=False, structured=None):
    result = {'content': [{'type': 'text', 'text': text}], 'isError': is_error}
    if structured is not None:
        result['structuredContent'] = structured
    return result


def tool_definitions():
    return [{'name': _TOOL_NAME, 'description': _TOOL_DESCRIPTION, 'inputSchema': _TOOL_SCHEMA}]


# @beacon[
#   id=opc@tool_result,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build model-visible JSON through one format_context_status call after bound_call: add supported window, guard_state, handoff, land_by, crossed_line and text without overwriting recorded context_window or measurement state. Crossed warnings are advice; refusals name the refusal line. Preserve Room and I-3 errors.,
# ]
def tool_result(params, bound_env, *, room=None):
    """Return bound_call's JSON plus one format_context_status projection, or an MCP error; recorded state kept."""
    if not isinstance(params, dict):
        return None, (-32602, 'tools/call params must be an object')
    unexpected = sorted(key for key in params if key not in _CALL_KEYS)
    if unexpected:
        return None, (-32602,
                      f'unexpected tools/call params: {", ".join(unexpected)}; session, model and '
                      'threshold are bound at process startup and cannot be selected')
    name = params.get('name')
    arguments = params.get('arguments', {})
    if name != _TOOL_NAME:
        shown = '<missing>' if name is None else repr(name)
        return _text_result(
            f'unknown tool: {shown}; this adapter exposes exactly {_TOOL_NAME!r}',
            is_error=True), None
    if not isinstance(arguments, dict) or arguments:
        return None, (-32602,
                      f'{_NATIVE_TOOL_NAME} takes no arguments; session, model and threshold are '
                      'bound at process startup')
    try:
        result = bound_call(bound_env, room=room)
    except (StateRefused, identity.IdentityRefused) as exc:
        result = {'ok': False, 'code': exc.code, 'message': _clean(exc.message, bound_env)}
    except (StoreError, OSError, sqlite3.Error) as exc:
        result = {'ok': False, 'code': type(exc).__name__, 'message': _clean(exc, bound_env)}
    if not isinstance(result, dict):
        return None, (-32001, 'Room reply is not a JSON object')
    if result.get('ok') is True:
        context = format_context_status(result)
        result.update(
            supported_window=context['supported_window'],
            supported_window_source=context['source'],
            recorded_engine_size=context['recorded_window'],
            refuse=context['refuse'],
            refusal_line=context['refusal_line'],
            handoff=context['handoff'],
            land_by=context['land_by'],
            guard_state=context['guard_state'],
            crossed_line=context['crossed_line'],
            text=context['text'],
        )
    try:
        text = json.dumps(result, ensure_ascii=False, separators=(',', ':'), sort_keys=True)
        structured = json.loads(text)
    except (TypeError, ValueError):
        return None, (-32001, 'Room reply is not JSON serializable')
    return _text_result(text, is_error=result.get('ok') is False, structured=structured), None


def handle_message(message, bound_env, *, room=None, server_name=_SERVER_NAME):
    """Return one full JSON-RPC response object, or None for a notification."""
    if not isinstance(message, dict):
        return None
    has_id = 'id' in message
    request_id = message.get('id')
    if has_id and not isinstance(request_id, (str, int, float, type(None))):
        return _error(None, -32600, 'id must be a string, number or null')
    method = message.get('method')
    if not isinstance(method, str) or not _JSONRPC_METHOD.match(method):
        return _error(request_id, -32600, 'expected a JSON-RPC 2.0 request object') if has_id else None
    if not has_id:
        return None  # notifications, notifications/initialized included, never get a response
    params = message.get('params')
    if method == 'initialize':
        requested = params.get('protocolVersion') if isinstance(params, dict) else None
        version = requested if requested in _PROTOCOLS else _PROTOCOL_FALLBACK
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {
            'protocolVersion': version,
            'capabilities': {'tools': {}},
            'serverInfo': {'name': server_name, 'version': _SERVER_VERSION}}}
    if method == 'ping':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {}}
    if method == 'tools/list':
        return {'jsonrpc': '2.0', 'id': request_id, 'result': {'tools': tool_definitions()}}
    if method == 'tools/call':
        result, error = tool_result(params, bound_env, room=room)
        if error is not None:
            return _error(request_id, error[0], error[1])
        return {'jsonrpc': '2.0', 'id': request_id, 'result': result}
    return _error(request_id, -32601, f'method not found: {method}')


# @beacon[
#   id=opc@serve,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Run the shared Claude and Neon stdio loop with one fixed startup identity, one envelope per request id and no notification replies; tools read the attested Room snapshot, and stdout carries protocol output only.,
# ]
def serve(bound_env, stdin=None, stdout=None, *, room=None, server_name=_SERVER_NAME):
    """Serve one fixed native identity until stdin EOF, using the shared Room-backed tool handler."""
    stdin = sys.stdin.buffer if stdin is None else stdin
    output = sys.stdout if stdout is None else stdout

    def write(message):
        print(message, file=output, flush=True)

    reader = MessageReader(stdin, MAX_LINE_BYTES)
    while True:
        line, _ = reader.next_line()
        if line is None:
            break
        if line == 'oversize':
            write(json.dumps(_error(None, -32700,
                                    'request exceeds the 64 MiB stdin framing bound')))
            continue
        if not line.strip():
            continue
        try:
            message = json.loads(line.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            write(json.dumps(_error(None, -32700, 'invalid JSON')))
            continue
        response = handle_message(message, bound_env, room=room, server_name=server_name)
        if response is not None:
            write(json.dumps(response, ensure_ascii=False))


def main(argv=None, *, engine='claude', server_name=_SERVER_NAME):
    if argv is None:
        argv = sys.argv[1:]
    if argv and argv != ['--version']:
        sys.stderr.write(f'{server_name}: no arguments accepted; bind via environment\n')
        return 2
    if argv == ['--version']:
        sys.stderr.write(f'{server_name} {_SERVER_VERSION}\n')
        return 0
    try:
        bound_env = context_binding_from_env(engine=engine)
    except (BindingError, identity.IdentityRefused) as exc:
        sys.stderr.write(f'{server_name}: {exc}\n')
        return 2
    try:
        serve(bound_env, server_name=server_name)
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
