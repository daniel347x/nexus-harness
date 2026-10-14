"""Durable host projection and guarded Manager bridge beside native history.

Only summaries and immutable raw cursors survive a request. Browser handles never
contain host cursors, paths or execution IDs. Only registered Manager authority can drive a turn.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import socket
import struct
import time
import uuid
from functools import wraps
from collections import OrderedDict
from dataclasses import dataclass, field

from claude_reader import (BODY_LIMIT, PAGE_LIMIT, PAGE_EVENTS, SOURCE_LIMIT,
                           HANDLE_LIMIT, INDEX_FILES, INDEX_RECORDS,
                           INDEX_SUMMARY_BYTES, ReaderError, envelope, digest,
                           parse_record, projection, result_projection,
                           preview_data, scalar, utf8_tail, unwrap_paste, open_contained)


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


# @beacon[
#   id=opc-pane@PaneHostClient,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Read-only fixed local host IPC with a shared observer budget; whitelist forbids execution/control calls and disconnect never changes native work.,
# ]
class PaneHostClient:
    """Bounded *reader* IPC; deadlines disconnect only this reader, never the CLI."""
    METHODS = frozenset(('list', 'state', 'replay', 'raw', 'receipt', 'control_receipt'))

    def call(self, method, **params):
        if method not in self.METHODS:
            raise ValueError('read-only pane host client')
        import os
        path = '/tmp/opencode/cc-' + str(os.getuid()) + '/host.sock'
        data = json.dumps({'method': method, 'params': params}).encode()
        deadline = min(time.monotonic() + 12, getattr(self, 'reader_deadline', float('inf')))
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(12)
            connection.connect(path)
            connection.sendall(struct.pack('!Q', len(data)) + data)
            def exact(length):
                body = bytearray()
                while len(body) < length:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError('host reader deadline')
                    connection.settimeout(remaining)
                    chunk = connection.recv(min(65536, length - len(body)))
                    if not chunk:
                        raise OSError('host reader disconnected')
                    body.extend(chunk)
                return body
            size = struct.unpack('!Q', exact(8))[0]
            if size > 64 * 1024 * 1024:
                raise ReaderError(413, 'response-limit', 'host IPC response exceeds transport limit')
            reply = json.loads(exact(size))
            if not reply.get('ok'):
                message = str(reply.get('message', 'host read refused'))
                if reply.get('error') in ('ValueError', 'RuntimeError'):
                    raise ReaderError(409, 'refused', message)
                status = 'gap' if 'cursor' in message or 'gap' in message else 'read-failure'
                raise ReaderError(409 if status == 'gap' else 502, status, message)
            return reply['result']


# @beacon[
#   id=opc-pane@PaneManagerClient,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Fixed local send/begin-control transport; caller IDs reconcile a lost observer reply without semantic retry or native cancellation.,
# ]
class PaneManagerClient(PaneHostClient):
    METHODS = frozenset(('send', 'begin_control'))


@dataclass
class LiveIndex:
    execution: str
    epoch: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    cursor: str | None = None
    revision: int = 0
    rows: list = field(default_factory=list)
    active: dict = field(default_factory=dict)
    identities: dict = field(default_factory=dict)
    results: dict = field(default_factory=dict)
    calls_by_id: dict = field(default_factory=dict)
    by_origin: dict = field(default_factory=dict)
    dirty: dict = field(default_factory=dict)
    content_witnesses: set = field(default_factory=set)
    incidents: list = field(default_factory=list)
    diagnostics: list = field(default_factory=list)
    summary_bytes: int = 0
    indexed_bytes: int = 0
    status: str = 'indexing'


def reader_operation(fn):
    """One observer budget across all read slices; nested facade reads share it."""
    @wraps(fn)
    def bounded(self, *args, **kwargs):
        with self.lock:
            previous = getattr(self, '_deadline', None)
            if previous is None:
                self._deadline = time.monotonic() + 12
            try:
                value = fn(self, *args, **kwargs)
                if time.monotonic() > self._deadline:
                    raise ReaderError(502, 'read-failure', 'pane host read deadline; native execution untouched')
                return value
            finally:
                self._deadline = previous
    return bounded


# @beacon[
#   id=opc-pane@ClaudeFacade,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Scoped durable host viewer and registered exact-generation Manager Send/control authority beside unchanged contained native history.,
# ]
class ClaudeFacade:
    def __init__(self, history, host_client=None, *, command_client=None, index_records=INDEX_RECORDS,
                 summary_limit=INDEX_SUMMARY_BYTES):
        self.history = history
        self.client = host_client or PaneHostClient()
        self.command_client = command_client or host_client or PaneManagerClient()
        self.lock = history.lock  # one lock covers original native seams and facade dispatch
        self.handles, self.reverse, self.indexes = OrderedDict(), {}, OrderedDict()
        self.store_ref = secrets.token_urlsafe(24)
        self.index_records, self.summary_limit = index_records, summary_limit

    def __getattr__(self, name):
        # Compatibility for callers/tests using the original history inspection seams.
        return getattr(self.history, name)

    def _ref(self, kind, identity):
        key = (kind, identity)
        ref = self.reverse.get(key)
        if ref not in self.handles:
            ref = secrets.token_urlsafe(24)
            self.reverse[key] = ref
            self.handles[ref] = key
        self.handles.move_to_end(ref)
        while len(self.handles) > HANDLE_LIMIT:
            old, key = self.handles.popitem(last=False)
            self.reverse.pop(key, None)
        return ref

    def _get_live(self, ref, kind):
        value = self.handles.get(ref)
        if value is None:
            raise ReaderError(409, 'stale', 'host handle expired; reselect')
        if value[0] != kind:
            raise ReaderError(400, 'schema', 'wrong host handle kind')
        return value[1]

    def _call(self, method, **params):
        try:
            deadline = getattr(self, '_deadline', None)
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError('pane observer deadline')
            if isinstance(self.client, PaneHostClient):
                self.client.reader_deadline = deadline if deadline is not None else time.monotonic() + 12
            value = self.client.call(method, **params)
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError('pane observer deadline')
            return value
        except ReaderError:
            raise
        except (OSError, RuntimeError, ValueError, AttributeError) as error:
            raise ReaderError(502, 'read-failure', 'host unavailable; retained history is independent') from error

    @staticmethod
    def _capabilities(record=None):
        manager = bool(record and record.get('role') == 'Manager' and record.get('initialized') is True
                       and record.get('owner') in ('host', 'owned')
                       and record.get('state') == 'ready')
        return {'history': True, 'live': True, 'context': True, 'inspect': True,
                'nativeInput': manager, 'controls': manager}

    @staticmethod
    def _live_state(record):
        # Observations, not a guessed busy/idle flag. Never requested settings as applied.
        keys = ('state', 'owner', 'initialized', 'pending_message_uuids', 'native_retry_active',
                'last_retry', 'background_tasks', 'background_unsettled', 'pending_recovery',
                'pending_escalations', 'silence', 'silence_observation', 'last_activity_at',
                'protocol_attention', 'infrastructure_error', 'incident_unpersisted',
                'setting_control_pending', 'settings_mismatch', 'controls_effective',
                'actual_model', 'actual_effort', 'model', 'effort', 'exit_code', 'stdout_eof',
                'setting_control_state', 'setting_control_block_reason', 'setting_control_disclosure',
                'setting_control_request_id')
        result, used = {}, 0
        for key in keys:
            if key not in record:
                continue
            value = record[key]
            size = len(json.dumps(value, ensure_ascii=False).encode())
            if size > 16 * 1024 or used + size > 32 * 1024:
                result[key] = {'status': 'detail-limit', 'message': 'Host observation exceeds viewer metadata bound; not inferred.'}
            else:
                result[key] = value
                used += size
        return result

    def _inventory_record(self, record):
        summary = {k: record[k] for k in ('execution_id', 'native_uuid', 'generation', 'role', 'cwd', 'title') if k in record}
        for key in ('cwd', 'title'):
            if key in summary and (not isinstance(summary[key], str) or len(summary[key].encode()) > 4096):
                summary[key] = 'unknown/label-limit'
        summary.update(self._live_state(record))
        return summary

    @reader_operation
    def sessions(self, cursor=None, storeRef=None, workspace=None):
        with self.lock:
            if cursor in self.handles:
                stage, native_cursor, position, records, filters = self._get_live(cursor, 'inventory')
                if filters != (storeRef, workspace):
                    raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
            else:
                stage, native_cursor, position, records = 'host', cursor, 0, []
                if not cursor:
                    # As with native discovery, a fresh inventory invalidates old
                    # scan cursors. Do not retain full host state across many scans.
                    for old in [h for h, value in self.handles.items() if value[0] == 'inventory']:
                        self.reverse.pop(self.handles.pop(old), None)
                    try:
                        records = self._call('list')
                        if not isinstance(records, list) or len(records) > 4096:
                            raise ReaderError(413, 'inventory-limit', 'host inventory exceeds 4096 records')
                        records = [self._inventory_record(r) for r in records]
                        if sum(len(json.dumps(r, ensure_ascii=False).encode()) for r in records) > PAGE_LIMIT:
                            raise ReaderError(413, 'inventory-limit', 'host inventory summaries exceed 8 MiB; not truncated')
                    except ReaderError as error:
                        native = self.history.sessions(storeRef=storeRef, workspace=workspace)
                        for row in native['sessions']:
                            row.update(role='history', executionId=None, generation=None,
                                       state='unmanaged-history')
                        native['diagnostics'].append({'source': 'host', 'status': error.status,
                                                      'message': str(error)})
                        return native
            if stage == 'host' and position < len(records):
                rows = []
                end = min(position + 8, len(records))
                for record in records[position:end]:
                    execution, generation = record.get('execution_id'), record.get('generation')
                    if (not isinstance(execution, str) or not execution.startswith('cc-') or
                            type(generation) is not int):
                        continue
                    if storeRef not in (None, self.store_ref) or (workspace is not None and record.get('cwd') != workspace):
                        continue
                    idx = self.indexes.get(execution)
                    rows.append({'storeRef': self.store_ref,
                        'sessionRef': self._ref('session', (execution, generation)),
                        'uuid': record.get('native_uuid', execution[3:]),
                        'title': record.get('title') or (str(record.get('role', 'unknown')) + ' · ' + execution),
                        'cwd': record.get('cwd', 'unknown'), 'status': record.get('state', 'unknown'),
                        'fileEpoch': idx.epoch if idx else None,
                        'scopes': [{'label': 'main', 'scopeRef': self._ref('scope', (execution, generation, 'main'))}],
                        'source': 'host', 'role': record.get('role', 'unknown'),
                        'executionId': execution, 'generation': generation,
                        'state': record.get('state', 'unknown'), 'liveState': self._live_state(record),
                        'capabilities': self._capabilities(record),
                        'historySeam': {'policy': 'independent-provenance',
                            'message': 'Prior native history is an explicit separate source boundary; only UUID+scope+exact content witnessed mirrors are hidden.'}})
                more = end < len(records) or storeRef != self.store_ref
                next_stage = 'host' if end < len(records) else 'native'
                return envelope(sessions=rows, diagnostics=[], hasMore=more,
                    nextCursor=self._ref('inventory', (next_stage, None, end, tuple_records(records),
                                                      (storeRef, workspace))) if more else None,
                    status='discovering' if more else 'complete')
            if storeRef == self.store_ref:
                return envelope(sessions=[], diagnostics=[], hasMore=False, nextCursor=None, status='complete')
            native = self.history.sessions(cursor=native_cursor, storeRef=storeRef, workspace=workspace)
            visible = []
            for row in native['sessions']:
                owner = next((r for r in records if r.get('native_uuid') == row['uuid']), None)
                row.update(role='history', executionId=None, generation=None,
                           state='unmanaged-history', capabilities={**row['capabilities'], 'controls': False})
                if owner:
                    idx = self.indexes.get(owner['execution_id'])
                    with self.history.lock:
                        index = self.history._session(row['sessionRef'])
                        conversations = [r for r in index.records if r.scope == 'main' and r.kind in ('user', 'assistant')]
                        # Only complete supported main records with strong identity can prove a
                        # pure mirror. No text-only/provider-message-only or newest-file guessing.
                        exact_mirror = bool(idx and idx.status == 'complete' and index.status == 'complete' and conversations and
                            all(not r.reason and (r.kind, r.scope, r.uuid, r.content_hash) in idx.content_witnesses
                                for r in conversations))
                        if exact_mirror:
                            # Same-size writes can share a filesystem timestamp tick.
                            # Cached content witnesses alone must never hide changed
                            # history. Verify one bounded current prefix, or retain the
                            # explicit boundary rather than scan all tool bodies.
                            if index.offset > self.history.scan_bytes:
                                exact_mirror = False
                            else:
                                with open_contained(index.root, index.path) as source:
                                    current = source.read(index.offset + 1)
                                exact_mirror = (len(current) == index.offset and
                                    hashlib.sha256(current).digest() == index.prefix_hash.digest())
                                if not exact_mirror:
                                    self.history._reset(index)
                    if exact_mirror:
                        continue
                    row['title'] = 'Native history boundary · ' + row['title']
                    row['historySeam'] = {'executionId': owner['execution_id'],
                        'policy': 'independent-provenance', 'overlap': 'unmerged',
                        'message': 'Separate native history of this host UUID; not the live target.'}
                visible.append(row)
            native['sessions'] = visible
            if native['hasMore']:
                native['nextCursor'] = self._ref('inventory', ('native', native['nextCursor'], 0,
                    tuple_records(records), (storeRef, workspace)))
            return native

    def _index_live(self, execution, epoch=None):
        idx = self.indexes.get(execution)
        if idx is None:
            if epoch:
                raise ReaderError(409, 'stale-epoch', 'host index evicted; reselect')
            idx = LiveIndex(execution)
            self.indexes[execution] = idx
        if epoch and epoch != idx.epoch:
            raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
        self.indexes.move_to_end(execution)
        while len(self.indexes) > INDEX_FILES:
            self.indexes.popitem(last=False)
        return idx

    def _state(self, execution, generation):
        state = self._call('state', execution_id=execution)
        if not state or state.get('execution_id') != execution:
            raise ReaderError(409, 'stale', 'registered host identity unavailable')
        if state.get('generation') != generation:
            raise ReaderError(409, 'stale-generation', 'host generation changed; reselect')
        return state

    def _raw(self, cursor, cache):
        if cursor in cache:
            return cache[cursor]
        chunks, start, total = [], 0, None
        while True:
            page = self._call('raw', cursor=cursor, start=start, length=4 * 1024 * 1024)
            if type(page.get('total')) is not int or page['total'] > SOURCE_LIMIT:
                raise ReaderError(413, 'source-limit', 'native frame exceeds 16 MiB reader limit; raw retained by host')
            if total is not None and page['total'] != total:
                raise ReaderError(409, 'gap', 'raw frame size changed')
            total = page['total']
            chunk = base64.b64decode(page['base64'], validate=True)
            if page.get('start') != start or page.get('next_start') != start + len(chunk):
                raise ReaderError(409, 'gap', 'raw slice witness mismatch')
            chunks.append(chunk)
            start += len(chunk)
            if not page['has_more']:
                if start != total:
                    raise ReaderError(409, 'gap', 'raw frame incomplete')
                break
            if not chunk:
                raise ReaderError(409, 'gap', 'raw slice made no progress')
        value = parse_record(b''.join(chunks))
        # Request-local only, bounded combined bodies. Repeated 40 blocks reuse one frame.
        if sum(len(v[0].encode()) for v in cache.values()) + total <= SOURCE_LIMIT:
            cache[cursor] = value
        return value

    def _validated_raw(self, cursor, expected_hash, cache):
        value = self._raw(cursor, cache)
        if expected_hash is None or digest(value[0].encode()) != expected_hash:
            raise ReaderError(409, 'stale-epoch', 'indexed durable raw witness changed; no substitute body')
        return value

    @staticmethod
    def _scope(fields):
        parent = scalar(fields, 'parent_tool_use_id')
        if parent is not None and not isinstance(parent, str):
            raise ValueError('invalid parent tool identity')
        return 'agent:' + parent if parent else 'main'

    def _new_row(self, idx, event, kind, scope, uuid=None):
        row = {'origin': event['cursor'], 'generation': event['generation'], 'scope': scope,
               'kind': kind, 'uuid': uuid, 'frame': None, 'calls': [], 'text_parts': [],
               'changed': idx.revision, 'body_changed': idx.revision, 'prose_bytes': 0,
               'origin_uuid': uuid, 'status': 'partial', 'genuine': False}
        idx.rows.append(row)
        idx.by_origin[row['origin']] = row
        idx.dirty[row['origin']] = row
        return row

    def _touch(self, idx, row, body=True):
        row['changed'] = idx.revision
        idx.dirty[row['origin']] = row
        if body:
            row['body_changed'] = idx.revision

    def _diagnostic(self, idx, event, status):
        idx.diagnostics.append({'cursor': event['cursor'], 'status': status,
                                'generation': event['generation'], 'revision': idx.revision})

    def _project(self, idx, event, cache):
        kind = event['kind']
        if kind == 'incident':
            # Full permission requests remain private host receipts/raw, never a bar-page payload.
            item = {k: event['detail'][k] for k in ('incident_id', 'execution_id', 'generation', 'time',
                    'category', 'handler', 'source_cursor', 'message_uuids', 'task_acceptance', 'escalation')
                    if k in event['detail']}
            item.update(cursor=event['cursor'], revision=idx.revision)
            idx.incidents.append(item)
            return
        if kind in ('raw_reconciliation_gap', 'unsupported_frame', 'malformed_frame', 'unknown_frame',
                    'protocol_attention', 'receipt_mismatch'):
            self._diagnostic(idx, event, kind)
            return
        if kind != 'native_frame' or event.get('stream') != 'stdout':
            return
        typ = event['detail'].get('type')
        if typ not in ('user', 'assistant', 'stream_event', 'result'):
            return
        text, root = self._raw(event['cursor'], cache)
        fields = root.members()
        typ, uuid = scalar(fields, 'type', 'string'), scalar(fields, 'uuid', 'string')
        session = scalar(fields, 'session_id', 'string')
        if session is not None and session != idx.execution[3:]:
            raise ValueError('foreign native session in host feed')
        scope, gen = self._scope(fields), event['generation']
        stream_key = (gen, scope)
        if typ == 'stream_event':
            stream = fields['event'].members()
            sub = scalar(stream, 'type', 'string')
            if sub == 'message_start':
                message = stream['message'].members()
                row = self._new_row(idx, event, 'assistant', scope)
                row['message_id'] = scalar(message, 'id', 'string')
                row['start_hash'] = digest(text.encode())
                row['origin_hash'] = row['start_hash']
                idx.active[stream_key] = row
            else:
                row = idx.active.get(stream_key)
                if row is None:
                    self._diagnostic(idx, event, 'unpaired-partial-stream')
                    return
                number = scalar(stream, 'index')
                # Numeric lexical spans have no coerced scalar in the shared parser.
                if 'index' in stream:
                    number = int(projection(text, stream['index']))
                if sub == 'content_block_start':
                    block = stream['content_block'].members()
                    if scalar(block, 'type', 'string') == 'tool_use':
                        callid, name = scalar(block, 'id', 'string'), scalar(block, 'name', 'string')
                        if not callid or not name or any(c['block'] == number for c in row['calls']):
                            raise ValueError('conflicting partial tool block')
                        row['calls'].append({'block': number, 'id': callid, 'name': name,
                            'frame': event['cursor'], 'partial': [], 'partial_hashes': {}, 'inputBytes': None,
                            'previewData': {'schemaVersion': 1, 'status': 'unavailable', 'reason': 'input streaming'},
                            'status': 'not-final-fragment', 'input_path': 'stream'})
                        idx.calls_by_id.setdefault((gen, scope, callid), []).append((row, row['calls'][-1]))
                    elif scalar(block, 'type', 'string') == 'text' and scalar(block, 'text', 'string'):
                        row['text_parts'].append((event['cursor'], 'start', digest(text.encode())))
                        row['prose_bytes'] += len(scalar(block, 'text', 'string').encode())
                elif sub == 'content_block_delta':
                    delta = stream['delta'].members()
                    if scalar(delta, 'type', 'string') == 'text_delta':
                        scalar(delta, 'text', 'string')
                        row['text_parts'].append((event['cursor'], 'delta', digest(text.encode())))
                        row['prose_bytes'] += len(scalar(delta, 'text', 'string').encode())
                    elif scalar(delta, 'type', 'string') == 'input_json_delta':
                        fragment = scalar(delta, 'partial_json', 'string')
                        calls = [c for c in row['calls'] if c['block'] == number]
                        if len(calls) != 1 or fragment is None:
                            raise ValueError('unpaired input fragment')
                        call = calls[0]
                        call['partial'].append(event['cursor'])
                        call['partial_hashes'][event['cursor']] = digest(text.encode())
                        call['inputBytes'] = (call['inputBytes'] or 0) + len(fragment.encode())
                        # A bounded parseable fragment can already drive the ordinary preview.
                        # Never retain an unbounded growing tool body in the summary index.
                        if call['inputBytes'] <= 64 * 1024:
                            value = call.get('preview_fragment', '') + fragment
                            call['preview_fragment'] = value
                            try:
                                preview_text, preview_root = parse_record(value.encode())
                                call['previewData'] = preview_data(preview_text, preview_root)
                            except (ValueError, UnicodeError, RecursionError):
                                pass
                        else:
                            call.pop('preview_fragment', None)
                            call['previewData'] = {'schemaVersion': 1, 'status': 'unavailable',
                                                   'reason': 'partial preview limit; raw fragment available on Inspect'}
                elif sub == 'message_stop':
                    row['stream_stopped'] = True
                self._touch(idx, row)
            return
        if typ == 'result':
            # Visible result/error/denial receipt, never an assistant context message.
            key = (gen, scope, typ, uuid or event['cursor'])
            fingerprint = digest(text.encode())
            previous = idx.identities.get(key)
            if previous:
                if previous[0] != fingerprint:
                    self._diagnostic(idx, event, 'conflicting-result-identity')
                return
            row = self._new_row(idx, event, 'result', scope, uuid)
            row.update(frame=event['cursor'], frame_hash=fingerprint, origin_hash=fingerprint,
                       status='result-receipt; task acceptance unjudged')
            idx.identities[key] = (fingerprint, row)
            return
        message = fields['message'].members()
        if scalar(message, 'role', 'string') != typ:
            raise ValueError('native role mismatch')
        content = message.get('content')
        if content is None or content.kind not in ('string', 'array'):
            raise ValueError('native content unsupported')
        message_id = scalar(message, 'id', 'string')
        key = (gen, scope, typ, uuid) if uuid else (gen, scope, typ, event['cursor'])
        fingerprint = digest(projection(text, content).encode())
        previous = idx.identities.get(key)
        if previous:
            if previous[0] == fingerprint and previous[1].get('message_id') == message_id:
                previous[1]['replays'] = previous[1].get('replays', 0) + 1
                return
            self._diagnostic(idx, event, 'conflicting-event-identity')
            return
        genuine = False
        if typ == 'user' and scope == 'main' and scalar(fields, 'isReplay', default=False) and uuid:
            # Read proof before mutating summaries: an interrupted receipt read must
            # not leave a half-created row which duplicates on reconnect.
            receipt = self._call('receipt', execution_id=idx.execution, message_uuid=uuid)
            external = content.scalar if content.kind == 'string' else (
                scalar(content.children[0].members(), 'text', 'string') if len(content.children) == 1 and
                scalar(content.children[0].members(), 'type', 'string') == 'text' else None)
            genuine = bool(receipt and not receipt.get('recovery_id') and external is not None and
                           receipt.get('submitted') == external)
            # A resume echo can repeat an earlier *input*, not submit a new one.
            # Its durable receipt's original generation plus UUID/exact content
            # proves lineage. Never apply this to provider IDs or bare same text.
            original_generation = receipt.get('generation') if receipt else None
            prior = idx.identities.get((original_generation, scope, 'user', uuid))
            if original_generation != gen and prior and prior[0] == fingerprint and receipt.get('submitted') == external:
                prior_row = prior[1]
                prior_row['replays'] = prior_row.get('replays', 0) + 1
                prior_row.setdefault('replay_generations', []).append(gen)
                idx.identities[key] = (fingerprint, prior_row)
                self._touch(idx, prior_row, body=False)
                return
        row = idx.active.get(stream_key) if typ == 'assistant' else None
        blocks = content.children if content.kind == 'array' else []
        final_calls = []
        for number, block in enumerate(blocks):
            b = block.members()
            if scalar(b, 'type', 'string') == 'tool_use':
                callid, name = scalar(b, 'id', 'string'), scalar(b, 'name', 'string')
                if typ != 'assistant' or not callid or not name:
                    raise ValueError('invalid final tool use')
                inp = projection(text, b.get('input'))
                final_calls.append({'block': number, 'id': callid, 'name': name,
                    'frame': event['cursor'], 'partial': [], 'input_path': 'final',
                    'inputBytes': len(inp.encode()) if inp is not None else None,
                    'previewData': preview_data(text, b.get('input')),
                    'status': 'pending-or-missing'})
            elif scalar(b, 'type', 'string') == 'tool_result':
                callid = scalar(b, 'tool_use_id', 'string')
                if typ != 'user' or not callid:
                    raise ValueError('invalid model-facing result')
                out = result_projection(text, b.get('content'))
                result = {'frame': event['cursor'], 'block': number, 'uuid': uuid,
                    'frame_hash': digest(text.encode()),
                    'outputBytes': len(out.encode()) if out is not None else None,
                    'error': scalar(b, 'is_error', default=False)}
                idx.results.setdefault((gen, scope, callid), []).append(result)
                for old, _ in idx.calls_by_id.get((gen, scope, callid), []):
                    self._touch(idx, old, body=False)
            elif scalar(b, 'type', 'string') not in ('text', 'thinking', 'redacted_thinking'):
                raise ValueError('unsupported-native-block:' + str(scalar(b, 'type', 'string')))
        # Stream->final joins need current stream lifecycle + generation/scope/message
        # and all observed block/tool IDs. Provider message.id alone never deduplicates.
        if row and (not message_id or row.get('message_id') != message_id or
                    any(not any((c['block'], c['id'], c['name']) == (f['block'], f['id'], f['name'])
                                for f in final_calls) for c in row['calls'])):
            self._diagnostic(idx, event, 'partial-final-identity-conflict')
            row = None
        if row is None:
            row = self._new_row(idx, event, typ, scope, uuid)
        for oldcall in row['calls']:
            k = (gen, scope, oldcall['id'])
            idx.calls_by_id[k] = [(r, c) for r, c in idx.calls_by_id.get(k, []) if r is not row]
        row.update(frame=event['cursor'], uuid=uuid, message_id=message_id,
                   frame_hash=digest(text.encode()), status='stored', calls=final_calls,
                   text_parts=[], content_hash=fingerprint)
        if row['origin'] == event['cursor']:
            row['origin_hash'] = row['frame_hash']
        for call in final_calls:
            idx.calls_by_id.setdefault((gen, scope, call['id']), []).append((row, call))
        if typ == 'assistant':
            row['genuine'] = scope == 'main' and not fields.get('origin') and not scalar(fields, 'isMeta', default=False)
            idx.active.pop(stream_key, None)
        else:
            row['genuine'] = genuine
        # Summaries retain byte counts, not prose bodies. Tool-only bars never reread
        # their full frame on paging; deliberately selected input/output is separate.
        prose = self._frame_prose(fields, content, row)
        row['prose_bytes'] = len(prose.encode())
        idx.identities[key] = (fingerprint, row)
        idx.content_witnesses.add((typ, scope, uuid, fingerprint))
        self._touch(idx, row)

    def _refresh(self, idx):
        if idx.status == 'index-limit':
            return
        page = self._call('replay', execution_id=idx.execution, cursor=idx.cursor, limit=100)
        if page.get('gap'):
            raise ReaderError(409, 'gap', 'durable replay gap; reselect')
        work, cache, deadline = 0, {}, time.monotonic() + 12
        for event in page['events']:
            if (len(idx.rows) >= self.index_records or idx.revision >= self.index_records or idx.summary_bytes >= self.summary_limit):
                idx.status = 'index-limit'
                return
            if work >= 1024 * 1024 or time.monotonic() > deadline:
                idx.status = 'indexing'
                return
            idx.revision += 1
            idx.dirty.clear()
            try:
                self._project(idx, event, cache)
            except ReaderError as error:
                if error.code in (409, 502):
                    idx.revision -= 1
                    raise
                self._diagnostic(idx, event, error.status)
            except (ValueError, TypeError, KeyError, UnicodeError, RecursionError) as error:
                self._diagnostic(idx, event, 'unsupported:' + str(error)[:160])
            # Charge retained row deltas, not every rewritten copy of a live row.
            # The event allowance covers other cursor/identity/diagnostic metadata.
            idx.summary_bytes += 256
            for row in idx.dirty.values():
                retained = len(repr({k: v for k, v in row.items() if k != '_summary_size'}).encode())
                idx.summary_bytes += retained - row.get('_summary_size', 0)
                row['_summary_size'] = retained
            idx.cursor = event['cursor']
            work += event.get('length') or 0
            idx.indexed_bytes += event.get('length') or 0
        idx.status = 'indexing' if page['has_more'] else 'complete'
        while len(self.indexes) > 1 and sum(i.summary_bytes for i in self.indexes.values()) > self.summary_limit:
            old = next(iter(self.indexes))
            if old == idx.execution:
                break
            self.indexes.pop(old)

    @staticmethod
    def _permitted(text, user=False):
        value = text.lstrip()
        return not value.startswith(('<command-', '<local-command-', '<system-reminder>',
                                     '<bash-input>', '<bash-stdout>')) and not (user and value.startswith(('/', '!')))

    def _frame_prose(self, fields, content, row):
        if scalar(fields, 'isMeta', default=False):
            return ''
        if content.kind == 'string':
            value = content.scalar
        else:
            value = '\n\n'.join(scalar(b.members(), 'text', 'string') for b in content.children
                if scalar(b.members(), 'type', 'string') == 'text' and
                self._permitted(scalar(b.members(), 'text', 'string'), row['kind'] == 'user'))
        if row['kind'] == 'user':
            return unwrap_paste(value) if row['genuine'] and self._permitted(value, True) else ''
        return value if self._permitted(value) else ''

    def _prose(self, row, cache):
        if row['prose_bytes'] == 0:
            return ''
        if row['frame']:
            _, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            return self._frame_prose(fields, fields['message'].members()['content'], row)
        pieces = []
        for cursor, kind, expected_hash in row['text_parts']:
            _, root = self._validated_raw(cursor, expected_hash, cache)
            event = root.members()['event'].members()
            part = event['delta' if kind == 'delta' else 'content_block'].members()
            pieces.append(scalar(part, 'text', 'string'))
            if sum(len(v.encode()) for v in pieces) > BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'partial prose exceeds 8 MiB')
        value = ''.join(pieces)
        return value if self._permitted(value) else ''

    def _record_ref(self, idx, row):
        return self._ref('record', (idx.execution, idx.epoch, row['origin']))

    def _join(self, idx, row, call):
        key = (row['generation'], row['scope'], call['id'])
        inputs = idx.calls_by_id.get(key, [])
        outputs = idx.results.get(key, [])
        if len(inputs) != 1 or len(outputs) > 1:
            return 'ambiguous', None
        if call['input_path'] == 'stream':
            return 'not-final-fragment', None
        if not outputs:
            return 'pending-or-missing', None
        return ('error' if outputs[0]['error'] else 'stored'), outputs[0]

    def _calls(self, idx, row):
        calls = []
        for call in row['calls']:
            status_call, output = self._join(idx, row, call)
            cref = self._ref('call', (idx.execution, idx.epoch, row['origin'], row['generation'],
                                    row['scope'], call['block'], call['id'], call['name']))
            calls.append({key: call[key] for key in ('block', 'id', 'name', 'inputBytes', 'previewData')})
            calls[-1].update(callRef=cref, outputBytes=output['outputBytes'] if output else None,
                             status=status_call)
        return calls

    def _event(self, idx, row, cache):
        receipt = None
        if row['kind'] == 'result':
            text, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            receipt = {k: json.loads(text[v.start:v.end]) for k, v in fields.items() if k in (
                'subtype', 'is_error', 'terminal_reason', 'errors', 'permission_denials',
                'origin', 'result_index', 'user_message_uuid', 'user_message_uuids', 'queued_turn_count')}
            receipt['task_acceptance'] = 'unjudged'
            prose = scalar(fields, 'result', 'string', default='')
            size, status = len(prose.encode()), row['status']
        else:
          try:
            prose = self._prose(row, cache)
            size = row['prose_bytes']
            status = 'body-limit' if size > BODY_LIMIT else row['status']
          except ReaderError as error:
            if error.code != 413:
                raise
            prose, size, status = None, None, error.status
        return {'recordRef': self._record_ref(idx, row), 'uuid': row['uuid'],
                'kind': row['kind'], 'scope': row['scope'], 'status': status,
                'text': prose if size is None or size <= BODY_LIMIT else None,
                'textBytes': size, 'calls': self._calls(idx, row), 'orphanResults': [],
                'replays': row.get('replays', 0), 'source': 'host',
                'generation': row['generation'], 'provenance': 'host-durable-feed',
                'replayGenerations': row.get('replay_generations', []),
                **({'receipt': receipt} if receipt is not None else {})}

    @reader_operation
    def events(self, *, sessionRef=None, scopeRef=None, leafRef=None, fileEpoch=None,
               targetRef=None, cursor=None):
        ref = targetRef or sessionRef
        if ref not in self.handles:
            return self.history.events(sessionRef=sessionRef, scopeRef=scopeRef, leafRef=leafRef,
                                       fileEpoch=fileEpoch, targetRef=targetRef, cursor=cursor)
        with self.lock:
            if targetRef:
                if any((sessionRef, scopeRef, leafRef, fileEpoch)):
                    raise ReaderError(400, 'schema', 'mixed addressing forms')
                execution, generation, epoch, boundary, revision = self._get_live(targetRef, 'target')
                scope = 'main'
            else:
                execution, generation = self._get_live(sessionRef, 'session')
                ex, gen, scope = self._get_live(scopeRef, 'scope')
                if (ex, gen) != (execution, generation):
                    raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
                epoch, boundary, revision = fileEpoch, None, None
            state = self._state(execution, generation)
            idx = self._index_live(execution, epoch)
            self._refresh(idx)
            rows = [r for r in idx.rows if r['scope'] == scope]
            start, mode, old_revision = 0, 'forward', idx.revision
            diagnostic_start, incident_start = 0, 0
            if cursor:
                value = self._get_live(cursor, 'events')
                ex, ep, sc, gen, start, mode, old_revision = value[:7]
                diagnostic_start, incident_start = value[7:9] if len(value) >= 9 else (0, 0)
                if (ex, ep, sc, gen) != (execution, idx.epoch, scope, generation):
                    raise ReaderError(409, 'stale-epoch', 'host cursor identity changed')
            if leafRef:
                ex, ep, sc, count, rev = self._get_live(leafRef, 'leaf')
                if (ex, ep, sc) != (execution, idx.epoch, scope):
                    raise ReaderError(409, 'stale-epoch', 'host leaf identity changed')
                if mode != 'delta':
                    rows = rows[:count]
            if boundary is not None and mode != 'delta':
                rows = rows[:boundary]
                if any(r['body_changed'] > revision for r in rows):
                    raise ReaderError(409, 'changed-context', 'frozen host prefix changed; reselect')
            cache, events, used, end = {}, [], 0, start
            for number in range(start, len(rows)):
                row = self._event(idx, rows[number], cache)
                size = len(json.dumps(row, ensure_ascii=False).encode())
                if size > PAGE_LIMIT - 64 * 1024:
                    row = {**row, 'text': None, 'calls': [], 'status': 'response-limit', 'bodyBytes': size}
                    size = len(json.dumps(row).encode())
                if events and (len(events) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024):
                    break
                events.append(row)
                used += size
                end = number + 1
            updates, summaries = [], []
            if mode == 'delta':
                for row in rows[:start]:
                    if row['changed'] <= old_revision:
                        continue
                    value = self._event(idx, row, cache) if row['body_changed'] > old_revision else None
                    summary = [{'recordRef': self._record_ref(idx, row), **call} for call in self._calls(idx, row)]
                    size = len(json.dumps([value, summary], ensure_ascii=False).encode())
                    if len(updates) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024:
                        # Do not publish a cursor which silently loses earlier replacements.
                        raise ReaderError(409, 'reload-required', 'changed live rows exceed one page; reload')
                    if value is not None:
                        updates.append(value)
                    used += size
                    summaries.extend(summary)
            pinned_revision = revision if targetRef and mode != 'delta' else idx.revision
            identity = (execution, idx.epoch, scope, len(rows), pinned_revision)
            diagnostic_end = min(diagnostic_start + 100, len(idx.diagnostics))
            incident_end = min(incident_start + 100, len(idx.incidents))
            more = end < len(rows) or idx.status == 'indexing' or diagnostic_end < len(idx.diagnostics) or incident_end < len(idx.incidents)
            leaf = self._ref('leaf', identity)
            unsafe = any(d['status'] != 'result-receipt; task acceptance unjudged' for d in idx.diagnostics)
            target = self._ref('target', (execution, generation, idx.epoch, len(rows), pinned_revision)) if scope == 'main' and idx.status == 'complete' and not unsafe else None
            result = envelope(sessionRef=self._ref('session', (execution, generation)),
                scopeRef=self._ref('scope', (execution, generation, scope)), leafRef=leaf,
                fileEpoch=idx.epoch, targetRef=target, events=events, branches=[],
                traces=sorted({r['scope'] for r in idx.rows if r['scope'] != 'main'}),
                diagnostics=[{k: v for k, v in d.items() if k != 'revision'} for d in idx.diagnostics[diagnostic_start:diagnostic_end]],
                incidents=idx.incidents[incident_start:incident_end], liveState=self._live_state(state),
                source='host', role=state.get('role', 'unknown'), executionId=execution, generation=generation,
                indexRevision=idx.revision, snapshotRevision=pinned_revision, status=idx.status,
                indexLimit={'status': 'index-limit', 'message': 'Later history not indexed; durable raw is retained.',
                    'indexedRecords': len(idx.rows), 'indexedBytes': idx.indexed_bytes, 'sourceBytes': None,
                    'summaryBytes': idx.summary_bytes, 'summaryLimitBytes': self.summary_limit,
                    'recordLimit': self.index_records} if idx.status == 'index-limit' else None,
                hasMore=more,
                nextCursor=self._ref('events', (execution, idx.epoch, scope, generation, end, 'forward', idx.revision, diagnostic_end, incident_end)) if more else None,
                deltaCursor=self._ref('events', (execution, idx.epoch, scope, generation, end, 'delta', idx.revision, diagnostic_end, incident_end)),
                change='append' if mode == 'delta' else 'snapshot', eventUpdates=updates, summaryUpdates=summaries)
            if target:
                result['targetInfo'] = self.target_info(result)
            return result

    def summary_updates(self, args, result):
        # Host summaries are projected atomically with the page. Native server seam remains.
        return result.get('source') == 'host'

    @reader_operation
    def target_info(self, result):
        ref = result['targetRef']
        if ref not in self.handles:
            return None
        execution, generation, epoch, boundary, revision = self._get_live(ref, 'target')
        state = self._state(execution, generation)
        idx = self._index_live(execution, epoch)
        rows = [r for r in idx.rows if r['scope'] == 'main'][:boundary]
        return envelope(targetRef=ref, storeRef=self.store_ref, sessionRef=result['sessionRef'],
            scopeRef=result['scopeRef'], leafRef=result['leafRef'], fileEpoch=epoch, scope='main',
            uuid=execution[3:], leafUuid=canonical_leaf(rows),
            title=state.get('title') or str(state.get('role', 'unknown')) + ' · ' + execution,
            source='host', role=state.get('role', 'unknown'), executionId=execution,
            generation=generation, state=state.get('state', 'unknown'), liveState=self._live_state(state),
            capabilities=self._capabilities(state), status='complete', bindingRef=None,
            contextIdentity=self._ref('context', (execution, generation, epoch, boundary, revision)))

    def _manager_identity(self, targetRef, executionId, generation, *, recovery=False):
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if recovery and targetRef not in self.handles:
            # A pane restart invalidates opaque view refs, not the independent host's receipts.
            # Read-only reconciliation may use exact registry identity; it never adopts a writer.
            if (not isinstance(executionId, str) or not executionId.startswith('cc-') or
                    not canonical_uuid(executionId[3:])):
                raise ReaderError(409, 'target-mismatch', 'exact registered execution required')
            execution, gen = executionId, generation
        elif targetRef in self.handles:
            execution, gen, *_ = self._get_live(targetRef, 'target')
        else:
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if execution != executionId or type(generation) is not int or generation < 1:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and generation required')
        state = self._call('state', execution_id=execution)
        if (state.get('execution_id') != execution or state.get('native_uuid') != execution[3:]
                or not canonical_uuid(execution[3:]) or state.get('role') != 'Manager'):
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions permit this operation')
        current = state.get('generation')
        if (type(current) is not int or (not recovery and (gen != generation or current != generation))
                or (recovery and not 1 <= generation <= current)):
            raise ReaderError(409, 'generation', 'generation changed; reselect before mutation')
        return state, envelope(targetRef=targetRef, source='host', role='Manager',
            executionId=execution, generation=generation, currentGeneration=current,
            uuid=state['native_uuid'], capabilities=self._capabilities(state))

    def _command(self, method, **params):
        try:
            return self.command_client.call(method, **params)
        except ReaderError:
            raise
        except (RuntimeError, ValueError) as error:
            raise ReaderError(409, 'refused', str(error)) from error
        except (OSError, AttributeError) as error:
            raise ReaderError(502, 'uncertain', 'host reply unavailable; query the same receipt, never resend') from error

    # @beacon[
    #   id=opc-pane@ClaudeFacade.manager_operation,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Opaque target authority checks Manager role/exact identity/generation, preserves old scoped receipts and delegates one idempotent native intent.,
    # ]
    @reader_operation
    def manager_operation(self, action, targetRef, executionId, generation, **fields):
        recovery = action in ('receipt', 'control-receipt')
        state, result = self._manager_identity(targetRef, executionId, generation, recovery=recovery)
        if action == 'state':
            return {**result, 'liveState': self._live_state(state)}
        if action == 'send':
            mid = fields['messageUuid']
            if not canonical_uuid(mid) or not isinstance(fields['original'], str) or not isinstance(fields['submitted'], str) or not fields['submitted']:
                raise ReaderError(400, 'schema', 'canonical message UUID and exact original/nonempty submitted text required')
            value = self._call('receipt', execution_id=executionId, message_uuid=mid)
            if value is not None:
                if value.get('original') != fields['original'] or value.get('submitted') != fields['submitted']:
                    raise ReaderError(409, 'refused', 'message UUID already bound to different original/submission')
            else:
                self.validate_target(targetRef)
                value = self._command('send', execution_id=executionId, generation=generation,
                    mid=mid, original=fields['original'], submitted=fields['submitted'])
        elif action == 'receipt':
            mid = fields['messageUuid']
            if not canonical_uuid(mid):
                raise ReaderError(400, 'schema', 'canonical message UUID required')
            value = self._call('receipt', execution_id=executionId, message_uuid=mid)
        elif action == 'control':
            rid = fields['requestId']
            if not canonical_uuid(rid):
                raise ReaderError(400, 'schema', 'canonical request UUID required')
            self.validate_target(targetRef)
            operation = fields['operation']
            params = ({'model': fields['model']} if operation == 'set_model' else
                      {'effort': fields['effort']} if operation == 'apply_effort' else
                      {'reason': fields.get('reason'), 'cancel_queued': True})
            value = self._command('begin_control', execution_id=executionId, generation=generation,
                request_id=rid, operation=operation, authority='explicit pane Manager control', **params)
        elif action == 'control-receipt':
            rid = fields['requestId']
            if not canonical_uuid(rid):
                raise ReaderError(400, 'schema', 'canonical request UUID required')
            value = self._call('control_receipt', execution_id=executionId, request_id=rid)
        else:
            raise ReaderError(400, 'schema', 'unknown Manager operation')
        if value is not None and (value.get('generation') != generation or
                (action in ('send', 'receipt') and value.get('execution_id') != executionId)):
            raise ReaderError(502 if action in ('send', 'control') else 409, 'receipt-mismatch',
                'receipt does not match exact execution/generation; query only, never resend')
        if action in ('send', 'receipt'):
            if value is not None:
                value = {**value, 'accepted': value.get('durable') is True,
                         'uncertain': value.get('status') == 'uncertain' or
                         (not value.get('completed') and bool(state.get('infrastructure_error') or
                          state.get('state') == 'ownership_unknown'))}
            return {**result, 'status': 'accepted' if action == 'send' else 'receipt', 'receipt': value}
        return {**result, 'controlReceipt': value}

    @reader_operation
    def validate_target(self, targetRef):
        if targetRef not in self.handles:
            return self.history.validate_target(targetRef)
        with self.lock:
            execution, generation, epoch, boundary, revision = self._get_live(targetRef, 'target')
            self._state(execution, generation)
            idx = self._index_live(execution, epoch)
            if any(r['body_changed'] > revision for r in [r for r in idx.rows if r['scope'] == 'main'][:boundary]):
                raise ReaderError(409, 'changed-context', 'frozen host prose changed; reselect')
            return envelope(targetRef=targetRef, fileEpoch=epoch, indexRevision=revision,
                            executionId=execution, generation=generation, status='valid')

    @reader_operation
    def context(self, targetRef, targetRevision, budgetBytes=50 * 1024):
        if targetRef not in self.handles:
            return self.history.context(targetRef, targetRevision, budgetBytes)
        if type(budgetBytes) is not int or not 5 * 1024 <= budgetBytes <= 400 * 1024 or type(targetRevision) is not int or not 0 <= targetRevision <= 2**53 - 1:
            raise ReaderError(400, 'schema', 'invalid context revision/budget')
        with self.lock:
            self.validate_target(targetRef)
            execution, generation, epoch, boundary, revision = self._get_live(targetRef, 'target')
            idx = self._index_live(execution, epoch)
            self._refresh(idx)
            if idx.status != 'complete' or any(d['status'] != 'result-receipt; task acceptance unjudged' for d in idx.diagnostics):
                raise ReaderError(409, 'incomplete-context', 'host context requires a complete unambiguous replay')
            self.validate_target(targetRef)
            rows = [r for r in idx.rows if r['scope'] == 'main'][:boundary]
            blocks, users, exclusions, cache = [], 0, [], {}
            for row in reversed(rows):
                if not row['genuine'] or row['status'] != 'stored':
                    exclusions.append({'uuid': row['uuid'], 'reason': 'partial/internal/recovery/tool/unknown'})
                    continue
                prose = self._prose(row, cache)
                if not prose or len(prose.encode()) > BODY_LIMIT:
                    continue
                label = '[USER]' if row['kind'] == 'user' else '[ASSISTANT]'
                block = label + '\n' + prose
                room = budgetBytes - len('\n\n---\n\n'.join(blocks).encode()) - (7 if blocks else 0)
                if len(block.encode()) > room:
                    room -= len((label + '\n…').encode())
                    if room > 0:
                        blocks.append(label + '\n…' + utf8_tail(prose, room))
                        users += row['kind'] == 'user'
                    break
                blocks.append(block)
                users += row['kind'] == 'user'
            self.validate_target(targetRef)
            result = '\n\n---\n\n'.join(reversed(blocks))
            leaf = self._ref('leaf', (execution, epoch, 'main', boundary, revision))
            return envelope(targetRef=targetRef, targetRevision=targetRevision, storeRef=self.store_ref,
                sessionRef=self._ref('session', (execution, generation)), scopeRef=self._ref('scope', (execution, generation, 'main')),
                leafRef=leaf, fileEpoch=epoch, leafUuid=canonical_leaf(rows),
                indexRevision=revision, executionId=execution, generation=generation, source='host',
                contextIdentity=self._ref('context', (execution, generation, epoch, boundary, revision)),
                text=result, bytes=len(result.encode()), turns=len(blocks), users=users,
                readAt=int(time.time() * 1000), exclusions=exclusions[:100], status='stored')

    def _call_row(self, callRef, fileEpoch):
        execution, epoch, origin, generation, scope, number, callid, name = self._get_live(callRef, 'call')
        if fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch mismatch')
        idx = self._index_live(execution, epoch)
        row = idx.by_origin.get(origin)
        matches = [(row, c) for c in row['calls'] if (c['block'], c['id'], c['name']) == (number, callid, name)] if row and row['generation'] == generation and row['scope'] == scope else []
        if len(matches) != 1:
            raise ReaderError(409, 'ambiguous', 'host call witness unavailable')
        return idx, matches[0][0], matches[0][1]

    @reader_operation
    def witness(self, callRef, fileEpoch):
        if callRef not in self.handles:
            return None
        idx, row, call = self._call_row(callRef, fileEpoch)
        # Reopen immutable origin, not a mutable final hash in mailbox identity.
        text, _ = self._validated_raw(row['origin'], row['origin_hash'], {})
        leaf = self._ref('call-leaf', (idx.execution, idx.epoch, row['origin'], row['generation'], row['scope']))
        identity = {'storeRef': self.store_ref, 'sessionRef': self._ref('session', (idx.execution, row['generation'])),
            'scopeRef': self._ref('scope', (idx.execution, row['generation'], row['scope'])),
            'leafRef': leaf, 'leafUuid': row['origin_uuid'], 'recordUuid': row['origin_uuid'],
            'recordRef': self._record_ref(idx, row), 'sessionUuid': idx.execution[3:],
            'scope': row['scope'],
            'recordHash': digest(text.encode()), 'blockIndex': call['block'], 'callId': call['id'],
            'callRef': callRef, 'fileEpoch': fileEpoch}
        return envelope(identity=identity, callRef=callRef, fileEpoch=fileEpoch,
                        toolName=call['name'], source='host', sessionTitle=idx.execution,
                        workspaceName='host-owned', provenance='host-durable-feed')

    @reader_operation
    def snapshot(self, callRef, fileEpoch):
        if callRef not in self.handles:
            return self.history.snapshot(callRef, fileEpoch)
        with self.lock:
            idx, row, call = self._call_row(callRef, fileEpoch)
            self._refresh(idx)
            idx, row, call = self._call_row(callRef, fileEpoch)
            cache = {}
            if call['input_path'] == 'stream':
                pieces = []
                for cursor in call['partial']:
                    _, root = self._validated_raw(cursor, call['partial_hashes'][cursor], cache)
                    pieces.append(scalar(root.members()['event'].members()['delta'].members(), 'partial_json', 'string'))
                    if sum(len(p.encode()) for p in pieces) > BODY_LIMIT:
                        raise ReaderError(413, 'body-limit', 'stream input exceeds 8 MiB; not cropped')
                inp = ''.join(pieces) if pieces else None
            else:
                text, root = self._validated_raw(call['frame'], row['frame_hash'], cache)
                block = root.members()['message'].members()['content'].children[call['block']].members()
                inp = projection(text, block.get('input'))
            status, output = self._join(idx, row, call)
            out = None
            if output:
                text, root = self._validated_raw(output['frame'], output['frame_hash'], cache)
                block = root.members()['message'].members()['content'].children[output['block']].members()
                out = result_projection(text, block.get('content'))
            counts = [len(v.encode()) if v is not None else None for v in (inp, out)]
            if sum(v or 0 for v in counts) > BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'combined stored host snapshot exceeds 8 MiB; not cropped')
            state = self._call('state', execution_id=idx.execution)
            blocked = (state.get('generation') != row['generation'] or state.get('owner') in ('gone', 'unknown') or
                       state.get('state') in ('ownership_unknown', 'infrastructure_error') or
                       bool(state.get('infrastructure_error')))
            return envelope(callRef=callRef, fileEpoch=fileEpoch, input=inp, output=out,
                inputBytes=counts[0], outputBytes=counts[1], status=status,
                inputAvailability='stored' if inp is not None else 'missing',
                outputAvailability='stored' if out is not None else status, caption='stored', artifactRef=None,
                inputFinal=call['input_path'] == 'final', live=True,
                terminal=status in ('stored', 'error', 'ambiguous') or idx.status == 'index-limit' or blocked,
                liveState=self._live_state(state),
                provenance='host-durable-feed', outputProvenance='native model-facing tool_result; diagnostic payload is not output')

    def artifact(self, artifactRef, callRef, fileEpoch):
        if callRef in self.handles:
            raise ReaderError(404, 'missing', 'host offload stub is the recorded result; no verified artifact reference')
        return self.history.artifact(artifactRef, callRef, fileEpoch)


def tuple_records(records):
    """Bounded immutable inventory snapshot usable as an opaque-handle identity."""
    return tuple(FrozenRecord(r) if not isinstance(r, FrozenRecord) else r for r in records)


class FrozenRecord(dict):
    def __hash__(self):
        return hash(json.dumps(self, sort_keys=True, ensure_ascii=False))


def canonical_leaf(rows):
    from claude_reader import UUID
    uid = rows[-1]['uuid'] if rows else None
    return uid if isinstance(uid, str) and UUID.fullmatch(uid) else None
