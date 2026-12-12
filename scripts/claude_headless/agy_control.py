"""Pure codecs for the five typed Neon control tables; no database or file I/O."""
from __future__ import annotations

import hashlib
import json

from . import host_enums


LIVE_KINDS = ('control', 'hook', 'hook_sha', 'batch', 'call')
KINDS = ('execution', 'receipt', 'source', 'result', *LIVE_KINDS)
TABLES = {'execution': 'agy_sessions', 'receipt': 'agy_sends', 'source': 'agy_sources',
          'result': 'agy_delivery', **{kind: 'agy_live' for kind in LIVE_KINDS}}
COLUMNS = {
    'execution': (
        'host_uuid', 'execution_id', 'native_session_id', 'native_tier_name', 'role', 'state',
        'owner', 'model', 'effort', 'agent', 'program', 'socket', 'parent', 'run_dir',
        'forgotten', 'first_launched_at', 'labels_json', 'body_json'),
    'receipt': (
        'host_uuid', 'message_uuid', 'generation', 'accepted_at', 'status', 'write_intent',
        'original', 'submitted', 'body_sha256', 'stamp_sender_kind', 'consumption_step',
        'consumed', 'completed', 'body_json'),
    'source': (
        'host_uuid', 'generation', 'native_session_id', 'path', 'artifact_root', 'offset',
        'prefix_sha256', 'tail_sha256', 'last_step', 'file_identity', 'pending', 'prefix_ok',
        'reconciled', 'continuity_lost', 'reason', 'attached_prior_offset',
        'attached_prior_last_step', 'last_model_invocation_json', 'body_json'),
    'result': (
        'host_uuid', 'result_id', 'generation', 'native_session_id', 'step_index',
        'tool_call_id', 'route', 'state', 'completion_cursor', 'artifact_path',
        'source_bytes', 'source_sha256', 'observation_pending', 'body_json'),
}
for _kind in LIVE_KINDS:
    COLUMNS[_kind] = ('host_uuid', 'generation', 'kind', 'record_key', 'body_json')

KEYS = {'execution': None, 'receipt': 'message_uuid', 'source': 'generation', 'result': 'result_id',
        **{kind: 'record_key' for kind in LIVE_KINDS}}
BOOLS = {'write_intent', 'consumed', 'completed', 'pending', 'prefix_ok', 'reconciled',
         'continuity_lost', 'observation_pending'}
JSON_COLUMNS = {'file_identity', 'last_model_invocation_json'}
_PRESENT = '_typed_fields'


def text(body):
    """Stable public text for write-on-change comparisons, including observer overlays."""
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


def argument_digest(value):
    """Preserve the old JSON-value equality check without retaining another argument body."""
    def normalize(item):
        if isinstance(item, bool) or isinstance(item, float) and item.is_integer():
            return int(item)
        if isinstance(item, list):
            return [normalize(part) for part in item]
        if isinstance(item, dict):
            return {key: normalize(part) for key, part in item.items()}
        return item
    return hashlib.sha256(text(normalize(value)).encode('utf-8')).hexdigest()


def location(kind, host_uuid, key=''):
    """One typed primary-key predicate, never a legacy-table fallback."""
    table, column = TABLES[kind], KEYS[kind]
    where, args = 'host_uuid=?', [host_uuid]
    if column is not None:
        where += f' AND {column}=?'
        args.append(int(key) if kind == 'source' else str(key))
    elif str(key):
        # Execution records have exactly one identity, not a second keyed namespace.
        where += ' AND 0'
    if kind in LIVE_KINDS:
        where += ' AND kind=?'
        args.append(kind)
    return table, where, args


# @beacon[
#   id=opc-neon-host@agy_control.encode,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=Pack surviving Neon controls into typed columns and small residual JSON; canonicalize execution states and REAL timestamp affinity so repeated puts remain zero-commit no-ops, retain equality-preserving tool-argument digests, and compact exact Sends without losing receipt flags or copying prompt and callback payloads.,
# ]
def encode(kind, host_uuid, key, body, *, generation=None):
    """Return a worker-ready put whose comparison text matches typed SQLite values, including REAL timestamps."""
    if kind not in KINDS:
        raise ValueError('unsupported Antigravity record kind')
    body = dict(body)
    if kind == 'execution':
        body.pop('system_prompt', None)
        if 'state' in body:
            body['state'] = host_enums.normalize_agy_execution_state(body['state'], strict=True)
    elif kind == 'result':
        if 'tool_args' in body:
            body['tool_args_sha256'] = argument_digest(body.pop('tool_args'))
        boundary = body.get('conflicting_boundary')
        if isinstance(boundary, dict) and 'tool_args' in boundary:
            boundary = dict(boundary)
            boundary['tool_args_sha256'] = argument_digest(boundary.pop('tool_args'))
            body['conflicting_boundary'] = boundary
    elif kind == 'call':
        body.pop('native_update', None)
    elif kind == 'batch':
        body.pop('callback', None)
    cols = {column: body.get(column) for column in COLUMNS[kind]}
    cols['host_uuid'] = host_uuid
    if kind == 'execution':
        cols['execution_id'] = body.get('execution_id') or 'agy-' + host_uuid
        cols['state'] = body.get('state') or 'registered'
        tier = body.get('native_tier')
        cols['native_tier_name'] = body.get('native_tier_name') or (
            tier.get('name') if isinstance(tier, dict) else tier if isinstance(tier, str) else None)
        cols['forgotten'] = int(bool(body.get('forgotten')))
        cols['labels_json'] = text(body.get('labels') or {})
        cols['_generation'] = body.get('generation')
    elif kind == 'receipt':
        original = body.get('original') or ''
        submitted = body.get('submitted')
        cols.update(message_uuid=str(key), generation=body.get('generation') or generation or 1,
                    accepted_at=body.get('accepted_at') or 0, status=body.get('status') or 'accepted',
                    original=original, submitted=None if submitted is None or submitted == original else submitted,
                    body_sha256=hashlib.sha256(original.encode('utf-8')).hexdigest(),
                    stamp_sender_kind=body.get('stamp_sender_kind') or (body.get('stamp') or {}).get('sender_kind'))
        # These are the exact IPC contract even for a historical compact receipt.
        body.update(original=original, submitted=original if submitted is None else submitted,
                    body_sha256=cols['body_sha256'])
    elif kind == 'source':
        cols['generation'] = int(key)
        cols['offset'] = body.get('offset') or 0
    elif kind == 'result':
        cols.update(result_id=str(key), generation=body.get('generation') or generation or 1,
                    step_index=body.get('native_step_index', body.get('step_index')))
    else:
        inferred = str(key).partition(':')[0] if kind == 'hook_sha' else None
        cols.update(generation=body.get('generation') or (
            int(inferred) if inferred and inferred.isdigit() else None) or generation or 1,
            kind=kind, record_key=str(key))
    # SQLite REAL affinity returns these as floats even when the caller supplied an integer.
    # Canonicalize before comparison, not by rewriting an identical row on every repeated put.
    for column in ('first_launched_at', 'accepted_at'):
        if isinstance(cols.get(column), (int, float)):
            cols[column] = float(cols[column])
    for column in BOOLS & cols.keys():
        cols[column] = int(bool(body.get(column, column == 'prefix_ok')))
    for column in JSON_COLUMNS & cols.keys():
        value = cols[column]
        cols[column] = None if value is None else text(value)
    # Keep presence, including explicit nulls, without a duplicate of any promoted value.
    # Forgotten is a small structured tombstone; the typed flag indexes it, not its payload.
    special = {'body_json', 'kind', 'record_key', 'labels_json', 'forgotten', 'native_tier_name',
               'stamp_sender_kind'} if kind == 'execution' else {'body_json', 'kind', 'record_key'}
    promoted = [column for column in COLUMNS[kind] if column not in special and column in body]
    if kind == 'result' and 'native_step_index' in body:
        promoted.append('native_step_index')
    rest = {name: value for name, value in body.items() if name not in promoted}
    if kind == 'execution':
        rest.pop('labels', None)
        if 'labels' in body:
            promoted.append('labels')
    rest[_PRESENT] = promoted
    rest['_typed_nulls'] = [name for name in promoted if body[name] is None]
    rest['_typed_ints'] = [name for name in promoted
                          if name == 'completion_cursor' and type(body[name]) is int]
    cols['body_json'] = text(rest)
    public = decode(kind, cols)
    facts = None
    if kind == 'execution' and not str(key):
        from .catalog.rules import socket_core
        facts = (public.get('program'), socket_core(public.get('socket')), public.get('parent'))
    return host_enums.AgyEncodedPut(kind, host_uuid, str(key), text(public), facts, cols)


# @beacon[
#   id=opc-neon-host@agy_control.decode,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=Rehydrate typed Neon controls at one pure read boundary, restoring promoted JSON and scalar fields with their exact null or integer shapes and submitted=original for compact Sends while preserving every residual receipt status flag.,
# ]
def decode(kind, row):
    """Rehydrate one public dictionary, restoring equal submitted text and every residual status flag."""
    cols = dict(row) if hasattr(row, 'keys') else dict(zip(COLUMNS[kind], row))
    body = json.loads(cols['body_json'])
    if not isinstance(body, dict):
        raise ValueError('Neon control residual must be a JSON object')
    present = body.pop(_PRESENT, [])
    nulls, integers = body.pop('_typed_nulls', []), body.pop('_typed_ints', [])
    for name in present:
        column = 'step_index' if name == 'native_step_index' else name
        if name == 'labels':
            value = json.loads(cols['labels_json'])
        else:
            value = cols[column]
            if column in JSON_COLUMNS and value is not None:
                value = json.loads(value)
            if column in BOOLS:
                value = bool(value)
        if name in nulls:
            value = None
        elif name in integers and value is not None:
            value = int(value)
        body[name] = value
    if kind == 'receipt':
        body.update(original=cols['original'],
                    submitted=cols['original'] if cols['submitted'] is None else cols['submitted'],
                    body_sha256=cols['body_sha256'])
    return body
