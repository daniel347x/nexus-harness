"""Durable host projection and guarded Manager bridge beside native history.

Only summaries and immutable raw cursors survive a request. Browser handles never
contain host cursors, paths or execution IDs. Only registered Manager authority can drive a turn;
an ended registered Manager keeps a read-only archived authority for Refine and revalidation.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import secrets
import socket
import struct
import time
import uuid
from functools import wraps
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

import sys

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
# The host's own reconnect rule (stdlib only, never the host process): pane and host agree.
from claude_headless.settlement import reconnect_blockers as host_reconnect_blockers  # noqa: E402

from claude_reader import (BODY_LIMIT, PAGE_LIMIT, PAGE_EVENTS, SOURCE_LIMIT, SLASH_COMMAND,
                           HANDLE_LIMIT, INDEX_FILES, INDEX_RECORDS,
                           INDEX_SUMMARY_BYTES, ReaderError, envelope, digest, check_from_seq,
                           parse_record, projection, result_projection,
                           preview_data, scalar, utf8_tail, unwrap_paste, open_contained,
                           thinking_projection, call_facts)

# One viewer request drains durable replay continuations for at most this long before
# handing the honest partial index back; _settle passes its own absolute observer
# deadline instead. The envelope's continuation cursor resumes the rest.
DRAIN_BUDGET_SECONDS = 2.0

# The pane's native window scan is a bounded reverse read of the generation's raw stream
# for the last result frame; the reported window is the CLI's own modelUsage value.
HOST_CONTEXT_TAIL_BYTES = 16 * 1024 * 1024
HOST_CONTEXT_CHUNK_BYTES = 256 * 1024
HOST_WINDOW_CACHE_FILES = 8

# One reconnect may run the host's native launch preflight (auth status/version) before
# it answers; this only lengthens this read's own observation, never a host deadline.
RECONNECT_OBSERVER_BUDGET = 60.0

# Host events one conversation's index processes before the pane asks (Dan's ruling, Manager
# Session 185). It counts streamed deltas, not memory: a two-day Manager holds 40k-60k events,
# about 0.3 KB of index each. Reaching it is a visible warning whose "Keep indexing" lifts it
# for that session; the row and summary-byte bounds stay the memory limits.
HOST_INDEX_EVENTS = 250_000

# Host rows per sidebar inventory page (each row is a cheap summary; no history read).
HOST_INVENTORY_PAGE = 64

# Replay diagnostic that is a receipt observation, not a damaged row.
RESULT_RECEIPT_DIAGNOSTIC = 'result-receipt; task acceptance unjudged'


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
    METHODS = frozenset(('list', 'state', 'replay', 'raw', 'receipt', 'control_receipt', 'incident'))

    def call(self, method, **params):
        if method not in self.METHODS:
            raise ValueError('read-only pane host client')
        import os
        path = '/tmp/opencode/cc-' + str(os.getuid()) + '/host.sock'
        data = json.dumps({'method': method, 'params': params}).encode()
        # The facade arms this reader's own budget before every call; without one, a
        # bounded default still disconnects only this reader, never the CLI.
        deadline = getattr(self, 'reader_deadline', None) or (time.monotonic() + 12)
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
    METHODS = frozenset(('send', 'steer', 'begin_control', 'reconnect', 'get_settings', 'resolve_incident'))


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
    # Why status is 'index-limit': 'events' (the event bound, liftable) or 'memory'.
    limit_reason: str | None = None
    activity: dict = field(default_factory=dict)
    permission_requests: dict = field(default_factory=dict)
    # (generation, native task_id) -> the primary Agent call ID that owns it: a local_agent's
    # own lifecycle, and the background tasks its subagent started (owned_by_subagent).
    agent_tasks: dict = field(default_factory=dict)
    child_tasks: dict = field(default_factory=dict)
    # (generation, Agent call ID) -> display label/state of that subagent, in start order.
    agent_info: dict = field(default_factory=dict)
    # Row origins sent before their transcript record (thinking level) had landed; bounded.
    facts_pending: OrderedDict = field(default_factory=OrderedDict)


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
#   comment=Durable block-scoped streaming and native task progress beside independent parent-labelled child transcripts; exact-generation registered Managers alone Send and control, while an ended session keeps only archived Refine/revalidation authority.,
# ]
class ClaudeFacade:
    def __init__(self, history, host_client=None, *, command_client=None, index_records=INDEX_RECORDS,
                 summary_limit=INDEX_SUMMARY_BYTES, index_events=HOST_INDEX_EVENTS, names=None):
        self.history = history
        # Display-only names chosen at New Manager launch (claude_launch.SessionNames), or None.
        self.names = names
        self.client = host_client or PaneHostClient()
        self.command_client = command_client or host_client or PaneManagerClient()
        self.lock = history.lock  # one lock covers original native seams and facade dispatch
        self.handles, self.reverse, self.indexes = OrderedDict(), {}, OrderedDict()
        self.store_ref = secrets.token_urlsafe(24)
        self.index_records, self.summary_limit, self.index_events = index_records, summary_limit, index_events
        # Executions whose event bound Dan lifted ("Keep indexing"); this pane-server process only.
        self.event_overrides = set()
        # Inventory snapshots by token: a cursor names its snapshot, never hashes every record.
        self.inventories = OrderedDict()
        # Open incident bodies by (execution, incident id) for the Manager panel; bounded.
        self.incident_cache = OrderedDict()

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
        self.handles.move_to_end(ref)  # Actively observed session targets remain live in the bounded LRU.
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
            if method in ('state', 'list') and self.names is not None:
                self._attach_names(value)
            return value
        except ReaderError:
            raise
        except (OSError, RuntimeError, ValueError, AttributeError) as error:
            raise ReaderError(502, 'read-failure', 'host unavailable; retained history is independent') from error

    def _attach_names(self, value):
        """Copy the launch name onto host records as `label` (display only, never identity)."""
        try:
            names = self.names.all()
        except Exception:  # noqa: BLE001 - a name is cosmetic; never fail a read for it
            return
        for record in (value if isinstance(value, list) else [value]):
            if isinstance(record, dict) and not record.get('label') and names.get(record.get('native_uuid')):
                record['label'] = names[record['native_uuid']]

    @classmethod
    def _capabilities(cls, record=None):
        manager = bool(record and record.get('role') == 'Manager' and record.get('initialized') is True
                       and record.get('owner') in ('host', 'owned')
                       and record.get('state') == 'ready')
        # `reconnect` is Send's reconnect-on-demand authority: a registered Manager whose
        # conversation has no live process (collected sleeping, or proved ended) can be
        # woken by one Send; a writable Manager is already live. History, other roles and
        # unproved ownership never carry it.
        return {'history': True, 'live': True, 'context': True, 'inspect': True,
                'nativeInput': manager, 'controls': manager, 'subagents': True,
                'reconnect': bool(record and (manager or cls._reconnectable(record)))}

    def _live_state(self, record):
        # Observations, not a guessed busy/idle flag. Never requested settings as applied.
        keys = ('state', 'owner', 'initialized', 'pending_message_uuids', 'native_retry_active',
                'last_retry', 'background_tasks', 'background_unsettled', 'pending_recovery',
                'pending_escalations', 'silence', 'silence_observation', 'last_activity_at',
                'protocol_attention', 'infrastructure_error', 'incident_unpersisted',
                'setting_control_pending', 'settings_mismatch', 'controls_effective',
                'settings_unverified', 'settings_unverified_disclosure',
                'actual_model', 'actual_effort', 'model', 'effort', 'exit_code', 'stdout_eof',
                'setting_control_state', 'setting_control_block_reason', 'setting_control_disclosure',
                'setting_control_request_id', 'close_reason', 'settled_age_seconds',
                'collected_settled_age_seconds', 'native_session_state', 'native_state_required',
                'native_queued_turns', 'pending_native_requests', 'collection_threshold_seconds',
                'primary_turn_open')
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
        idx = self.indexes.get(record.get('execution_id'))
        result['activity'] = self._activity(record, idx)
        return result

    @staticmethod
    def _activity(record, idx=None):
        states = ('idle', 'thinking', 'writing', 'tool', 'retrying', 'permission', 'unknown')
        activity = {'state': 'unknown', 'thinkingTokens': None, 'tool': None,
                    'attempt': None, 'lastEventAt': None}
        observed = record.get('activity')
        if not isinstance(observed, dict) and idx and idx.status == 'complete':
            observed = idx.activity.get(record.get('generation'))
        if isinstance(observed, dict):
            activity.update({k: observed.get(k) for k in activity})
        if activity['state'] not in states:
            activity['state'] = 'unknown'
        for key in ('thinkingTokens', 'attempt'):
            if type(activity[key]) is not int or not 0 <= activity[key] <= 2**53 - 1:
                activity[key] = None
        if not isinstance(activity['tool'], str) or len(activity['tool'].encode()) > 256:
            activity['tool'] = None
        stamp = activity['lastEventAt']
        if type(stamp) not in (float, int) or not math.isfinite(stamp) or stamp < 0:
            activity['lastEventAt'] = None
        if record.get('native_retry_active'):
            activity.update(state='retrying', tool=None)
            retry = record.get('last_retry') or {}
            retry = retry if isinstance(retry, dict) else {}
            attempt = retry.get('attempt')
            activity['attempt'] = attempt if type(attempt) is int and 0 <= attempt <= 2**53 - 1 else None
        # A fresh initialized, verified and explicitly settled host is idle even
        # before its first assistant stream. Missing fields never mean settled.
        if (not isinstance(record.get('activity'), dict) and activity['state'] == 'unknown' and
                (idx is None or idx.status == 'complete') and
                record.get('state') == 'ready' and record.get('initialized') is True and
                record.get('owner') in ('host', 'owned') and record.get('pending_message_uuids') == [] and
                record.get('setting_control_state') == 'applied' and
                not any(record.get(k) for k in ('setting_control_pending', 'settings_mismatch',
                    'native_retry_active', 'background_unsettled', 'pending_recovery',
                    'pending_escalations', 'protocol_attention', 'infrastructure_error', 'incident_unpersisted')) and
                not (idx and any(g == record.get('generation') for g, _ in idx.permission_requests))):
            activity['state'] = 'idle'
        if activity['lastEventAt'] is None:
            stamp = record.get('last_activity_at')
            if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0:
                activity['lastEventAt'] = stamp
        if (record.get('owner') in ('unknown', 'gone', 'draining') or
                record.get('state') in ('ownership_unknown', 'infrastructure_error', 'exited', 'exited_draining') or
                record.get('infrastructure_error') or record.get('incident_unpersisted')):
            activity.update(state='unknown', tool=None, attempt=None)
        elif activity['state'] == 'idle' and (record.get('background_unsettled') or
                record.get('pending_recovery') or record.get('pending_message_uuids')):
            activity['state'] = 'unknown'  # main result is not background settlement
        if activity['state'] != 'tool':
            activity['tool'] = None
        if activity['state'] != 'retrying':
            activity['attempt'] = None
        return activity

    # @beacon[
    #   id=opc-pane@ClaudeFacade._observe_activity,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Current-generation durable arrival-order activity; thinking counts are native telemetry and silence never drives execution.,
    # ]
    def _observe_activity(self, idx, event, fields=None, text=None):
        """Arrival-order observations only; neither silence nor this viewer drives work."""
        gen = event['generation']
        a = idx.activity.setdefault(gen, {'state': 'unknown', 'thinkingTokens': None,
            'tool': None, 'attempt': None, 'lastEventAt': None})
        detail = event.get('detail') or {}
        quiet = event['kind'] == 'incident' and detail.get('category') in (
            'silence', 'long_silence', 'silence_recovered')
        stamp = event.get('time')
        if not quiet and type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0:
            a['lastEventAt'] = stamp
        if fields is None:
            if quiet:
                return  # observer's silence report is not a new native event
            if event['kind'] == 'stdin_written' and detail.get('intent_kind') == 'permission':
                key = (gen, detail.get('request_id'))
                if key in idx.permission_requests:
                    tool = idx.permission_requests.pop(key)
                    waiting = any(g == gen for g, _ in idx.permission_requests)
                    a.update(state='permission' if waiting else 'tool' if tool else 'unknown',
                             tool=tool if not waiting else None, attempt=None)
            elif event['kind'] in ('process_exit', 'raw_reconciliation_gap', 'unsupported_frame',
                                  'malformed_frame', 'unknown_frame', 'infrastructure_error'):
                a.update(state='unknown', tool=None, attempt=None)
            elif event['kind'] == 'incident':
                category = event.get('detail', {}).get('category')
                if category == 'native_retry':
                    a.update(state='retrying', tool=None)
                elif category not in ('silence', 'silence_recovered', 'permission_request', 'permission_allow'):
                    a.update(state='unknown', tool=None)
            return
        if self._scope(fields) != 'main':
            return
        def value(key):
            return json.loads(text[fields[key].start:fields[key].end]) if key in fields else None
        typ = scalar(fields, 'type', 'string')
        state, tool = None, None
        if typ == 'system':
            sub = scalar(fields, 'subtype', 'string')
            if sub == 'thinking_tokens':
                count = value('estimated_tokens')
                a['thinkingTokens'] = count if type(count) is int and 0 <= count <= 2**53 - 1 else None
                state = 'thinking'
            elif sub == 'status':
                status = value('status')
                state = {'thinking': 'thinking', 'writing': 'writing', 'idle': 'idle',
                    'requesting': 'unknown', 'compacting': 'unknown', 'retrying': 'retrying',
                    'waiting_for_permission': 'permission'}.get(status, 'unknown') if isinstance(status, str) else 'unknown'
            elif sub == 'api_retry':
                state = 'retrying'
                attempt = value('attempt')
                a['attempt'] = attempt if type(attempt) is int and 0 <= attempt <= 2**53 - 1 else None
        elif typ == 'command_lifecycle':
            state = {'queued': 'unknown', 'started': 'unknown', 'completed': 'idle',
                     'failed': 'unknown', 'cancelled': 'unknown'}.get(value('state'))
            if value('state') in ('queued', 'started'):
                a['thinkingTokens'] = None
        elif typ == 'control_request':
            request = fields.get('request')
            if request and scalar(request.members(), 'agent_id', 'string'):
                return  # a background subagent's own tool permission is not the Manager's turn
            if request and scalar(request.members(), 'subtype', 'string') in ('can_use_tool', 'elicitation'):
                req = request.members()
                rid = scalar(fields, 'request_id', 'string')
                tool_id = scalar(req, 'tool_use_id', 'string')
                name = scalar(req, 'tool_name', 'string')
                # Restore only a tool whose native start preceded this exact
                # permission request. An allow decision alone is not execution.
                prior = a.get('tool') if (a['state'] == 'tool' and
                    ((tool_id and tool_id == a.get('toolUseId')) or
                     (not tool_id and name and name == a.get('tool')))) else None
                if isinstance(rid, str) and len(rid) <= 256:
                    idx.permission_requests[(gen, rid)] = prior
                state = 'permission'
        elif typ == 'control_response':
            response = fields.get('response')
            if response:
                rid = scalar(response.members(), 'request_id', 'string')
                if (gen, rid) in idx.permission_requests:
                    idx.permission_requests.pop((gen, rid), None)
                    state = 'unknown'  # approval is not tool execution evidence
        elif typ == 'stream_event':
            stream = fields['event'].members()
            sub = scalar(stream, 'type', 'string')
            if sub == 'message_start':
                state = 'unknown'
                a['thinkingTokens'] = None
                a['toolUseId'] = None
            elif sub in ('content_block_start', 'content_block_delta'):
                block = stream['content_block' if sub == 'content_block_start' else 'delta'].members()
                btyp = scalar(block, 'type', 'string')
                state = {'thinking': 'thinking', 'redacted_thinking': 'thinking', 'thinking_delta': 'thinking',
                         'text': 'writing', 'text_delta': 'writing', 'tool_use': 'tool',
                         'input_json_delta': 'tool'}.get(btyp)
                tool = scalar(block, 'name', 'string') if btyp == 'tool_use' else a.get('tool')
                if btyp == 'tool_use':
                    a['toolUseId'] = scalar(block, 'id', 'string')
        elif typ == 'assistant':
            content = fields['message'].members().get('content')
            if content and content.kind == 'array' and content.children:
                b = content.children[-1].members()
                state = {'thinking': 'thinking', 'redacted_thinking': 'thinking', 'text': 'writing',
                         'tool_use': 'tool'}.get(scalar(b, 'type', 'string'))
                tool = scalar(b, 'name', 'string')
                if scalar(b, 'type', 'string') == 'tool_use':
                    a['toolUseId'] = scalar(b, 'id', 'string')
        elif typ == 'result':
            # Every primary result closes the Manager's own turn (2.1.299 alternates primary
            # system/init and result strictly; the host's primary_turn_open uses the same rule).
            # A task-notification result closes a notification-started turn: idle too, or that
            # turn's last 'writing' would stay on screen until Dan's next Send.
            state = 'idle'  # terminal receipt, never task acceptance
            for key in [key for key in idx.permission_requests if key[0] == gen]:
                idx.permission_requests.pop(key)
        if state:
            a.update(state=state, tool=tool if state == 'tool' else None,
                     attempt=a.get('attempt') if state == 'retrying' else None)

    # @beacon[
    #   id=opc-pane@ClaudeFacade._display_role,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Sidebar role badge and grouping from the host registry role refined by the oc_* seat labels (quick worker, helper); a name mentioning a Manager Session never makes a session a Manager. Display only.,
    # ]
    @staticmethod
    def _display_role(record):
        """The session's real role for the sidebar badge and grouping (display only, never authority).

        The host registry's role, refined by the labels the oc_* scripts stamp on a seat: a quick
        seat is a quick worker, a helper is a helper. A name or first message that mentions a
        Manager Session never makes a session a Manager."""
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        role = str(record.get('role') or '').lower()
        if role == 'manager':
            return 'manager'
        if role == 'conductor' or labels.get('kind') == 'conductor':
            return 'conductor'
        if role == 'helper' or labels.get('kind') == 'helper':
            return 'helper'
        if role == 'worker':
            if labels.get('quick') is True:
                return 'quick-worker'
            return 'lead-seat' if ClaudeFacade._seat_role(labels) == 'lead' else 'worker'
        return 'base' if role == 'base' else 'unknown'

    @staticmethod
    def _seat_role(labels):
        """A fresh seat's role: seat_role when stamped; before it was (efdd0f6), a fresh lead was kind seat and a
        fresh worker kind worker."""
        if labels.get('seat_role') in ('lead', 'worker'):
            return labels['seat_role']
        if labels.get('fresh') is True and labels.get('kind') in ('seat', 'worker'):
            return 'lead' if labels['kind'] == 'seat' else 'worker'
        return None

    # @beacon[
    #   id=opc-pane@ClaudeFacade._lineage,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The program tree's edge data for one host record, from the immutable launch labels only (program core, Conductor number, Conductor id, helper's lead, seat role, quick/full, Manager Session); malformed values drop out, the title prefix is only the fallback for a missing number. Display only.,
    # ]
    @staticmethod
    def _lineage(record):
        """Where a host session sits in its program's tree (display only), or None for a non-program session.

        Every field comes from labels the oc_* scripts stamp at launch (immutable); a value of the wrong shape is
        dropped, never guessed. The `[ap:CORE]-NNN` title prefix is read only when no number was stamped."""
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        program = record.get('program') if isinstance(record.get('program'), str) else ''
        found = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', program.strip())
        core = found.group(1) if found else labels.get('program_core')
        if not isinstance(core, str) or not re.fullmatch(r'[A-Z0-9]{6}', core):
            return None
        role = str(record.get('role') or '').lower()
        kind = labels.get('kind') if labels.get('kind') in ('conductor', 'seat', 'worker', 'helper') else None
        kind = 'conductor' if role == 'conductor' else 'helper' if role == 'helper' else kind or 'seat'
        lineage = {'program': core, 'kind': kind}

        def number(value):
            return value if type(value) is int and 1 <= value <= 999 else None

        n = number(labels.get('registry_n') if kind == 'conductor' else labels.get('conductor_n'))
        title = labels.get('title') if isinstance(labels.get('title'), str) and len(labels['title']) <= 4096 else None
        if n is None and title:
            prefix = re.match(r'\s*\[ap:' + core + r'\]-(\d{3})(?!\d)', title)
            if prefix and number(int(prefix.group(1))):
                n, lineage['numberSource'] = int(prefix.group(1)), 'title'
        if n is not None:
            lineage['conductorN'] = n
        ident = r'(?:cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[A-Za-z0-9]{8,64})'
        for key, values in (('conductorId', (labels.get('conductor_id'), record.get('owning_conductor'))),
                            ('parentSeat', (labels.get('parent_seat'), record.get('parent')))):
            value = next((v for v in values if isinstance(v, str) and re.fullmatch(ident, v)), None)
            if value and kind != 'conductor':
                lineage[key] = value
        if kind != 'conductor' and ClaudeFacade._seat_role(labels):
            lineage['seatRole'] = ClaudeFacade._seat_role(labels)
        for key, label in (('quick', 'quick'), ('fresh', 'fresh'), ('quickProgram', 'quick_program')):
            if isinstance(labels.get(label), bool):
                lineage[key] = labels[label]
        if labels.get('entry_action') in ('seeded', 'resume'):
            lineage['entryAction'] = labels['entry_action']
        if isinstance(labels.get('manager_session'), str) and re.fullmatch(r'[0-9]{1,6}', labels['manager_session']):
            lineage['managerSession'] = labels['manager_session']
        if title:
            lineage['title'] = title.strip()
        return lineage

    def _inventory_record(self, record, successor=None):
        summary = {k: record[k] for k in ('execution_id', 'native_uuid', 'generation', 'role', 'cwd', 'createdAt') if k in record}
        summary['title'] = self._label(record)
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        summary['displayRole'] = self._display_role(record)
        lineage = self._lineage(record)
        if lineage:
            summary['lineage'] = lineage  # the program tree's edges (display only)
        if isinstance(labels.get('manager_session'), str) and re.fullmatch(r'[0-9]{1,6}', labels['manager_session']):
            summary['managerSession'] = labels['manager_session']  # the Manager Session it was started under
        if isinstance(record.get('label'), str) and record['label'].strip():
            summary['sessionLabel'] = summary['title']  # the name chosen at launch wins in the sidebar
        elif (summary['title'] == record.get('native_uuid') and isinstance(labels.get('title'), str)
                and labels['title'].strip() and len(labels['title'].encode()) <= 4096):
            summary['title'] = labels['title'].strip()  # a seat's own title beats a bare UUID
        if not isinstance(summary.get('cwd'), str) or len(summary['cwd'].encode()) > 4096:
            summary['cwd'] = 'unknown/label-limit'
        summary.update(self._live_state(record))
        summary['lifecycle'] = self._lifecycle(record)
        if record.get('role') == 'Manager' and self._ended(record):
            summary['successor'] = successor
            blocked = self._reconnect_blockers(record)
            summary['reconnectBlocked'] = blocked[0] if blocked else None
            summary['reconnectBlockers'] = blocked  # decided on the full record, not this summary
        return summary

    def _host_list(self):
        """The host's records in its summary mode (no launch argv, tool lists or result copies).

        A host that predates the mode ignores the parameter and answers full records; every
        field the pane reads is in both."""
        records = self._call('list', summary=True)
        if not isinstance(records, list):
            raise ReaderError(502, 'read-failure', 'host inventory has an unexpected shape')
        return records

    @reader_operation
    def sessions(self, cursor=None, storeRef=None, workspace=None):
        with self.lock:
            if cursor in self.handles:
                stage, native_cursor, position, snapshot, filters = self._get_live(cursor, 'inventory')
                if filters != (storeRef, workspace):
                    raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
                records = self.inventories.get(snapshot)
                if records is None:
                    raise ReaderError(409, 'stale', 'the session list was read again meanwhile; reload it')
            else:
                stage, native_cursor, position, records = 'host', cursor, 0, []
                snapshot = secrets.token_urlsafe(12)
                if not cursor:
                    # A fresh inventory is its own snapshot: another reader's scan (a second tab,
                    # the 10-second sidebar refresh) keeps paging its own. The snapshot LRU in
                    # _inventory_cursor bounds the retained host state.
                    try:
                        records = self._host_list()
                        # Live ready writable Managers lead the inventory (newest first), and an
                        # ended Manager names its newest ready same-cwd replacement as metadata.
                        # No record-count cap: the host's own transport bound is the limit.
                        self._learn_windows(records)
                        records = self._order_records(records)
                        successors = self._successors(records)
                        records = [self._inventory_record(r, successors.get(r.get('execution_id'))) for r in records]
                    except ReaderError as error:
                        native = self.history.sessions(storeRef=storeRef, workspace=workspace)
                        for row in native['sessions']:
                            row.update(role=row.get('role', 'history'), executionId=None, generation=None,
                                       state='unmanaged-history')
                        native['diagnostics'].append({'source': 'host', 'status': error.status,
                                                      'message': str(error)})
                        return native
            if stage == 'host' and position < len(records):
                rows = []
                end = min(position + HOST_INVENTORY_PAGE, len(records))
                for record in records[position:end]:
                    execution, generation = record.get('execution_id'), record.get('generation')
                    if (not isinstance(execution, str) or not execution.startswith('cc-') or
                            type(generation) is not int):
                        continue
                    if storeRef not in (None, self.store_ref) or (workspace is not None and record.get('cwd') != workspace):
                        continue
                    idx = self.indexes.get(execution)
                    row = {'storeRef': self.store_ref,
                        'sessionRef': self._ref('session', (execution, generation)),
                        # Session-only observation authority: parent validation can run
                        # alongside a cold history load, without draining replay first.
                        'targetRef': self._ref('archive' if self._ended(record) else 'target', (execution, generation)),
                        'uuid': record.get('native_uuid', execution[3:]),
                        'title': record.get('title') or (str(record.get('role', 'unknown')) + ' · ' + execution),
                        'cwd': record.get('cwd', 'unknown'), 'status': record.get('state', 'unknown'),
                        'fileEpoch': idx.epoch if idx else None,
                        'scopes': [{'label': 'main', 'scopeRef': self._ref('scope', (execution, generation, 'main'))}],
                        'source': 'host', 'role': record.get('role', 'unknown'),
                        'executionId': execution, 'generation': generation,
                        'createdAt': record.get('createdAt') or None,
                        'state': record.get('state', 'unknown'), 'liveState': self._live_state(record),
                        'capabilities': self._capabilities(record),
                        'lifecycle': record.get('lifecycle', self._lifecycle(record)),
                        'historySeam': {'policy': 'independent-provenance',
                            'message': 'Prior native history is an explicit separate source boundary; only UUID+scope+exact content witnessed mirrors are hidden.'}}
                    if record.get('displayRole'):
                        row['displayRole'], row['roleSource'] = record['displayRole'], 'host'
                    if record.get('managerSession'):
                        row['managerSession'] = record['managerSession']
                    if record.get('lineage'):
                        row['lineage'] = record['lineage']
                    if 'successor' in record:
                        row['successor'] = record['successor']
                    if record.get('reconnectBlocked'):
                        row['reconnectBlocked'] = record['reconnectBlocked']
                    rows.append(row)
                more = end < len(records) or storeRef != self.store_ref
                next_stage = 'host' if end < len(records) else 'native'
                return envelope(sessions=rows, diagnostics=[], hasMore=more,
                    nextCursor=self._inventory_cursor((next_stage, None, end), snapshot, records,
                                                      (storeRef, workspace)) if more else None,
                    status='discovering' if more else 'complete')
            if storeRef == self.store_ref:
                return envelope(sessions=[], diagnostics=[], hasMore=False, nextCursor=None, status='complete')
            native = self.history.sessions(cursor=native_cursor, storeRef=storeRef, workspace=workspace)
            visible = []
            owners = {r.get('native_uuid'): r for r in records}
            for row in native['sessions']:
                owner = owners.get(row['uuid'])
                row.update(role=row.get('role', 'history'), executionId=None, generation=None,
                           state='unmanaged-history', capabilities={**row['capabilities'], 'controls': False})
                if row.get('parentUuid'):
                    if owner:
                        _, child_path = self.history._get(row['sessionRef'], 'session')
                        row.update(self.history._agent_labels(self.history._get(row['sessionRef'], 'session')[0],
                            child_path, owner.get('title') or row['parentUuid']))
                    visible.append(row)
                    continue  # A child is neither its parent's native mirror nor its Send target.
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
                    # The same conversation's native transcript: it takes its host row's real role
                    # and the sidebar shows it under that row rather than as a second session.
                    if owner.get('displayRole'):
                        row['displayRole'], row['roleSource'] = owner['displayRole'], 'host-twin'
                    row['hostTwin'] = True
                    row['historySeam'] = {'executionId': owner['execution_id'],
                        'policy': 'independent-provenance', 'overlap': 'unmerged',
                        'message': 'Separate native history of this host UUID; not the live target.'}
                visible.append(row)
            native['sessions'] = visible
            if native['hasMore']:
                native['nextCursor'] = self._inventory_cursor(('native', native['nextCursor'], 0), snapshot,
                                                              records, (storeRef, workspace))
            return native

    def _inventory_cursor(self, position, snapshot, records, filters):
        """A continuation over one inventory snapshot, held by token: hashing every record into
        each cursor's identity made a long list quadratic. A few concurrent readers fit."""
        self.inventories[snapshot] = records
        self.inventories.move_to_end(snapshot)
        while len(self.inventories) > 8:
            self.inventories.popitem(last=False)
        return self._ref('inventory', (*position, snapshot, filters))

    @reader_operation
    def subagents(self, sessionRef, cursor=None):
        with self.lock:
            if sessionRef not in self.handles:
                return self.history.subagents(sessionRef, cursor)
            execution, generation = self._get_live(sessionRef, 'session')
            record = self._state(execution, generation)
            sid, path = self.history.transcript_path(record.get('native_uuid'), record.get('cwd'))
            if sid is None:
                return envelope(sessions=[], diagnostics=[], hasMore=False, nextCursor=None, status='no-transcript-yet')
            parent = self.history._ref('session', (sid, path))
            return self.history.subagents(parent, cursor, parent_title=record.get('title') or record.get('native_uuid'))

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

    ENDED_STATES = frozenset(('exited', 'exited_draining', 'ownership_unknown', 'launch_failed', 'collected'))

    @classmethod
    def _ended(cls, state):
        """Terminal host states: stored target authority then requires reselection."""
        return (state.get('state') in cls.ENDED_STATES or state.get('owner') in ('gone', 'draining')
                or state.get('exit_code') is not None)

    @classmethod
    def _sleeping(cls, record):
        """A collected conversation: the host closed a settled process on purpose.

        Nothing is lost (resume restores the conversation exactly), so the pane shows
        `sleeping (reconnects on Send)` instead of `ended`. Only the host's durable
        `collected` close reason distinguishes it from a crash or a manual close."""
        return (cls._ended(record) and record.get('role') == 'Manager'
                and record.get('state') != 'ownership_unknown'
                and (record.get('close_reason') or record.get('state')) == 'collected')

    # @beacon[
    #   id=opc-pane@ClaudeFacade._reconnect_blockers,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The pane offers reconnect exactly when the host that answered would accept it: the host's own reconnect_blockers under that host's stamped policy, plain-words reasons with the way out.,
    # ]
    @classmethod
    def _reconnect_blockers(cls, record):
        """Plain-words reasons Send cannot reconnect this ended Manager ([] = it can).

        The very function the host's ``reconnect`` enforces, under the policy stamped on the
        record by the host that produced it, so the pane never offers what that host refuses."""
        if record.get('role') != 'Manager' or not cls._ended(record):
            return ['only an ended registered Manager conversation is reconnected by Send.']
        if isinstance(record.get('reconnectBlockers'), list):
            return list(record['reconnectBlockers'])  # an inventory summary carries the full record's verdict
        execution, uuid_value = record.get('execution_id'), record.get('native_uuid')
        if not (isinstance(execution, str) and isinstance(uuid_value, str)
                and execution == 'cc-' + uuid_value and canonical_uuid(uuid_value)):
            return ['its host identity is incomplete.']
        if record.get('state') == 'collected' and record.get('owner') == 'gone':
            record = {**record, 'state': 'exited'}  # a collected transport is a proved, settled exit
        return host_reconnect_blockers(record)

    @classmethod
    def _reconnectable(cls, record):
        """A registered Manager conversation a Send may wake (the host's own rule)."""
        return not cls._reconnect_blockers(record)

    @staticmethod
    def _label(record, execution=None):
        """The optional launch label when the host recorded one; the native UUID otherwise.

        A host record carries no name by default, so the honest title is the session UUID;
        an explicit `label`/`title` field, when present, is preferred."""
        for key in ('label', 'title'):
            value = record.get(key)
            if isinstance(value, str) and value.strip() and len(value.encode()) <= 4096:
                return value.strip()
        uuid = record.get('native_uuid')
        if not isinstance(uuid, str) or not uuid:
            uuid = execution[3:] if isinstance(execution, str) and execution.startswith('cc-') else execution
        return uuid if isinstance(uuid, str) and uuid else 'unknown'

    @classmethod
    def _lifecycle(cls, record):
        """Live (ready, writable Manager) / sleeping (collected) / ended (terminal) / pending.

        Derived from the same observations as the capabilities, never a guessed busy flag."""
        if cls._ended(record) and record.get('state') != 'ownership_unknown':
            return 'sleeping' if cls._sleeping(record) else 'ended'
        return 'live' if cls._capabilities(record)['nativeInput'] else 'pending'

    @classmethod
    def _record_recency(cls, record):
        """Best available launch/resume stamp: ordering and successor choice, never authority."""
        cutoff = cls._host_generation_cutoff(record)
        if cutoff is not None:
            return cutoff
        stamp = record.get('last_activity_at')
        if type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0:
            return float(stamp)
        return 0.0

    def _learn_windows(self, records):
        """Remember each model's CLI-reported context window from host records (display only)."""
        known = getattr(self.history, 'known_windows', None)
        if not isinstance(known, dict):
            return
        for record in records:
            windows = record.get('context_windows') if isinstance(record, dict) else None
            if isinstance(windows, dict):
                for model, window in windows.items():
                    if isinstance(model, str) and len(model) <= 128 and type(window) is int and window > 0:
                        known[model] = window

    def _record_created(self, record):
        """When the session was created (display order only): its transcript's first record,
        else its generation start, else its last activity; 0 when nothing is known."""
        try:
            stamp = self.history.created_for_uuid(record.get('native_uuid'), record.get('cwd'))
        except Exception:  # noqa: BLE001 - an order stamp is cosmetic; never fail the list
            stamp = None
        if stamp is None:
            stamp = self._host_generation_cutoff(record)
        if stamp is None:
            stamp = record.get('last_activity_at')
        return float(stamp) if type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0 else 0.0

    # @beacon[
    #   id=opc-pane@ClaudeFacade._order_records,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Sidebar order: live ready writable Managers lead the host inventory so a fresh launch is a first-page row, then every other record newest first by creation time (transcript first record), never by name.,
    # ]
    def _order_records(self, records):
        """Live ready writable Managers first, then everything else; each part newest created first.

        Each record gains `createdAt` (epoch seconds, display order only) for the pane."""
        for record in records:
            if isinstance(record, dict):
                record['createdAt'] = self._record_created(record)
        live = [r for r in records if self._capabilities(r)['nativeInput']]
        rest = [r for r in records if not self._capabilities(r)['nativeInput']]
        live.sort(key=lambda r: r.get('createdAt') or 0.0, reverse=True)
        rest.sort(key=lambda r: r.get('createdAt') or 0.0, reverse=True)
        return live + rest

    # @beacon[
    #   id=opc-pane@ClaudeFacade._successors,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Ended Manager -> newest ready Manager in the same cwd as naming metadata for the pane row; it grants that row nothing and is never silently targeted.,
    # ]
    def _successors(self, records):
        """Ended Manager execution_id -> its newest ready same-cwd Manager, as metadata.

        The successor names the replacement row; it grants that row nothing and never
        silently targets it. A candidate must itself be a ready, writable Manager."""
        managers = [r for r in records if r.get('role') == 'Manager' and self._capabilities(r)['nativeInput']]
        found = {}
        for record in records:
            if record.get('role') != 'Manager' or not self._ended(record):
                continue
            best = None
            for candidate in managers:
                if (candidate.get('native_uuid') == record.get('native_uuid') or
                        candidate.get('cwd') != record.get('cwd')):
                    continue
                if best is None or self._record_recency(candidate) > self._record_recency(best):
                    best = candidate
            successor = None
            if best is not None:
                execution, generation = best.get('execution_id'), best.get('generation')
                title = self._label(best, execution)
                successor = {'executionId': execution, 'generation': generation, 'uuid': best.get('native_uuid'),
                             'title': title, 'name': title, 'cwd': best.get('cwd'),
                             'sessionRef': self._ref('session', (execution, generation)),
                             # A usable row link even when that workspace's Manager is
                             # beyond the currently mounted inventory page. These are
                             # observation refs; the parent still validates before Send.
                             'source': 'host', 'role': 'Manager', 'state': 'ready', 'lifecycle': 'live',
                             'capabilities': self._capabilities(best),
                             'targetRef': self._ref('target', (execution, generation)),
                             'scopes': [{'label': 'main',
                                         'scopeRef': self._ref('scope', (execution, generation, 'main'))}]}
            found[record.get('execution_id')] = successor
        return found

    def _successor_for(self, state):
        """One bounded inventory read; successor metadata never breaks a live page."""
        if state.get('role') != 'Manager':
            return None
        try:
            records = self._host_list()
        except ReaderError:
            return None
        return self._successors(records).get(state.get('execution_id'))

    def _ended_message(self, state):
        if self._lifecycle(state) not in ('ended', 'sleeping') or state.get('role') != 'Manager':
            return 'host session exited or ownership is unknown; reselect'
        successor = self._successor_for(state)
        replacement = ('The live Manager is ' + successor['title'] + '.' if successor else
                       'No live Manager in this workspace is ready yet; the list refreshes automatically.')
        if self._sleeping(state):
            return 'This Manager is sleeping (reconnects on Send). ' + replacement
        return 'This Manager has ended. ' + replacement + ' Send to it reconnects the conversation.'

    def _get_target(self, ref):
        """Resolve a session-authority ref: a live Send/observation target or an ended
        session's archived (read-only Refine/revalidation) authority."""
        value = self.handles.get(ref)
        if value is None:
            raise ReaderError(409, 'stale', 'host handle expired; reselect')
        if value[0] not in ('target', 'archive'):
            raise ReaderError(400, 'schema', 'wrong host handle kind')
        self.handles.move_to_end(ref)
        return value[0], value[1]

    @staticmethod
    def _authority(archived):
        return 'archived' if archived else 'live'

    # @beacon[
    #   id=opc-pane@ClaudeFacade._authority_state,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Splits live target authority (a live owner is required) from an ended session's archived read-only Refine/revalidation authority; both stay bound to exact execution+generation.,
    # ]
    def _authority_state(self, execution, generation, archived=False):
        """State behind a target: live authority needs a live owner; archived authority is
        the ended session's read-only history, still bound to its exact generation."""
        state = self._state(execution, generation)
        if not archived and self._ended(state):
            raise ReaderError(409, 'exit', self._ended_message(state))
        return state

    def _target_state(self, execution, generation):
        """Stable host target authority: exact execution/generation and a live owner.
        The selection-time leaf is deliberately not part of it; transcript growth and
        per-block partial->final swaps keep a target valid, an ended session does not."""
        return self._authority_state(execution, generation)

    # @beacon[
    #   id=opc-pane@ClaudeFacade._settle,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Catches a strict context read's durable index up inside the observer budget; refuses specifically instead of publishing an incomplete frozen read.,
    # ]
    def _settle(self, idx):
        """Catch a strict context read's durable index up inside this reader's observer
        budget. Target/Send authority never depends on this: a stored host target is
        echoed at any honest index status, while a Refine context read must be complete
        to freeze a whole-history path. A too-deep backlog refuses specifically."""
        deadline = getattr(self, '_deadline', None) or (time.monotonic() + 12)
        self._refresh(idx, deadline)
        while idx.status == 'indexing' and time.monotonic() < deadline - 0.5:
            self._refresh(idx, deadline)
        if idx.status == 'indexing':
            raise ReaderError(409, 'indexing', 'host durable index is still catching up; retry in a moment')
        if idx.status != 'complete':
            # The newest turns are past the bound, so a context from the indexed prefix would be stale.
            way = ('press Keep indexing under the conversation, then Refine again' if idx.limit_reason == 'events'
                   else 'Refine without conversation context, or select its native transcript row')
            raise ReaderError(409, 'index-limit', 'host Refine context: the newest turns are not indexed ('
                              + ('the 250,000-event bound' if idx.limit_reason == 'events' else 'the index memory bound')
                              + ' was reached); ' + way + '. Session Send authority is unchanged')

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
        stamp = event.get('time')
        row = {'origin': event['cursor'], 'generation': event['generation'], 'scope': scope,
               'time': stamp if type(stamp) in (int, float) and math.isfinite(stamp) and stamp >= 0 else None,
               'ordinal': len(idx.rows),
               'kind': kind, 'uuid': uuid, 'frame': None, 'calls': [], 'text_parts': [],
               'changed': idx.revision, 'body_changed': idx.revision, 'prose_bytes': 0,
               'origin_uuid': uuid, 'status': 'partial', 'genuine': False,
               'stream_types': {}, 'final_blocks': {}, 'thinking': {}, 'text_bytes': {}}
        idx.rows.append(row)
        idx.by_origin[row['origin']] = row
        idx.dirty[row['origin']] = row
        return row

    @staticmethod
    def _note_model(row, message):
        """The model a native frame says answered this message (display only; never a guess).

        Every frame of one message must name the same model: two different names leave none."""
        node = message.get('model')
        stated, model, _ = call_facts(node.scalar if node is not None and node.kind == 'string' else None, None, None)
        if not stated:
            return
        if row.get('model', model) != model:
            row['model_conflict'] = True
        row['model'] = model

    def _turn_facts(self, idx, row, turns):
        """A Claude block's label facts: the model its own frames name and, from the session's
        native transcript record with the same UUID (and message id), the thinking level that
        call was sent with. Each is None unless recorded for exactly this message."""
        model = None if row.get('model_conflict') else row.get('model')
        level = None
        entry = turns.entries.get(row['uuid']) if turns is not None and row['uuid'] and row['scope'] == 'main' else None
        if model and entry is not None:
            message_id, recorded, effort = entry
            if recorded == model and (message_id is None or row.get('message_id') in (None, message_id)):
                level = effort
        elif model and turns is not None and row['uuid'] and row['scope'] == 'main' and row['status'] != 'partial':
            # The transcript line can trail the host frame: re-send this row once its record lands.
            idx.facts_pending[row['origin']] = None
            while len(idx.facts_pending) > 256:
                idx.facts_pending.popitem(last=False)
        return {'model': model, 'effort': level}

    def _touch(self, idx, row, body=True):
        row['changed'] = idx.revision
        idx.dirty[row['origin']] = row
        if body:
            row['body_changed'] = idx.revision

    def _diagnostic(self, idx, event, status):
        idx.diagnostics.append({'cursor': event['cursor'], 'status': status,
                                'generation': event['generation'], 'revision': idx.revision})

    # @beacon[
    #   id=opc-pane@ClaudeFacade._project,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Block-witnessed streams/finals and keyed native task-progress rows; progress is display-only, separate from main prose/context and exact tool snapshots.,
    # ]
    def _project(self, idx, event, cache):
        kind = event['kind']
        self._observe_activity(idx, event)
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
        if typ not in ('user', 'assistant', 'stream_event', 'result', 'system', 'tool_progress',
                       'command_lifecycle', 'control_request', 'control_response'):
            return
        text, root = self._raw(event['cursor'], cache)
        fields = root.members()
        typ, uuid = scalar(fields, 'type', 'string'), scalar(fields, 'uuid', 'string')
        session = scalar(fields, 'session_id', 'string')
        if session is not None and session != idx.execution[3:]:
            raise ValueError('foreign native session in host feed')
        subtype = scalar(fields, 'subtype', 'string')
        if typ == 'tool_progress' or (typ == 'system' and subtype in ('task_started', 'task_progress', 'task_notification')):
            scope, gen = self._scope(fields), event['generation']
            task = scalar(fields, 'task_id', 'string') or scalar(fields, 'tool_use_id', 'string')
            if not task or len(task) > 256:
                raise ValueError('invalid native task progress identity')
            # Subagent attribution from native identities only: a local_agent task names the
            # primary Agent call (tool_use_id); a task its subagent starts says
            # owned_by_subagent + parent_task_id (the agent's task_id). Its later
            # notification carries only task_id, so the mapping is remembered here.
            if subtype == 'task_started' and scalar(fields, 'task_type', 'string') == 'local_agent':
                agent_call = scalar(fields, 'tool_use_id', 'string')
                if agent_call and len(agent_call) <= 256:
                    idx.agent_tasks[(gen, task)] = agent_call
                    info = idx.agent_info.setdefault((gen, agent_call), {'index': len(idx.agent_info)})
                    info.update(agentId=task, state='running', started=event.get('time'),
                        description=(scalar(fields, 'description', 'string') or '')[:300] or None,
                        subagentType=(scalar(fields, 'subagent_type', 'string') or '')[:120] or None)
            if subtype == 'task_notification' and (gen, task) in idx.agent_tasks:
                info = idx.agent_info.get((gen, idx.agent_tasks[(gen, task)]))
                status = scalar(fields, 'status', 'string')
                if info is not None and status in ('completed', 'failed', 'stopped', 'killed'):
                    info.update(state=status, finished=event.get('time'))
            if scalar(fields, 'owned_by_subagent', default=False) is True:
                owner = idx.agent_tasks.get((gen, scalar(fields, 'parent_task_id', 'string')))
                if not owner:
                    return  # Never attribute a child's own nested task to the primary session.
                idx.child_tasks[(gen, task)] = owner
            key = (gen, scope, 'native-task', task)
            if (gen, task) in idx.child_tasks:
                scope = 'agent:' + idx.child_tasks[(gen, task)]
                key = (gen, scope, 'native-task', task)
            elif (gen, task) in idx.agent_tasks and typ == 'system':
                # The agent's own start/finish become entries of its activity group; its
                # per-tool progress repeats the forwarded child calls and is not a row.
                if subtype == 'task_progress':
                    return
                scope = 'agent:' + idx.agent_tasks[(gen, task)]
                key = (gen, scope, 'native-task', task + ':' + subtype)
            prior = idx.identities.get(key)
            row = prior[1] if prior else self._new_row(idx, event, 'task', scope, 'task:'+key[3])
            row.update(frame=event['cursor'], frame_hash=digest(text.encode()),
                       status=subtype or 'tool_progress', origin_hash=row.get('origin_hash') or digest(text.encode()))
            idx.identities[key] = (None, row)
            self._touch(idx, row)
            return
        if typ not in ('user', 'assistant', 'result'):
            self._observe_activity(idx, event, fields, text)
        if typ not in ('user', 'assistant', 'stream_event', 'result'):
            return
        scope, gen = self._scope(fields), event['generation']
        stream_key = (gen, scope)
        if typ == 'stream_event':
            stream = fields['event'].members()
            sub = scalar(stream, 'type', 'string')
            if sub == 'message_start':
                message = stream['message'].members()
                if stream_key in idx.active:
                    self._diagnostic(idx, event, 'overlapping-message-stream')
                row = self._new_row(idx, event, 'assistant', scope)
                row['message_id'] = scalar(message, 'id', 'string')
                self._note_model(row, message)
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
                    number = json.loads(projection(text, stream['index']))
                    if type(number) is not int or not 0 <= number < INDEX_RECORDS:
                        raise ValueError('invalid stream block index')
                if sub == 'content_block_start':
                    block = stream['content_block'].members()
                    btyp = scalar(block, 'type', 'string')
                    if number is None or number in row['stream_types']:
                        raise ValueError('conflicting partial content block')
                    if btyp not in ('text', 'thinking', 'redacted_thinking', 'tool_use'):
                        raise ValueError('unsupported partial content block')
                    row['stream_types'][number] = btyp
                    row['current_block'] = number
                    row['status'] = 'partial'
                    if btyp == 'tool_use':
                        callid, name = scalar(block, 'id', 'string'), scalar(block, 'name', 'string')
                        if not callid or not name or len(callid) > 256 or len(name) > 256:
                            raise ValueError('conflicting partial tool block')
                        row['calls'].append({'block': number, 'id': callid, 'name': name,
                            'frame': event['cursor'], 'partial': [], 'partial_hashes': {}, 'inputBytes': None,
                            'previewData': {'schemaVersion': 1, 'status': 'unavailable', 'reason': 'input streaming'},
                            'status': 'not-final-fragment', 'input_path': 'stream'})
                        idx.calls_by_id.setdefault((gen, scope, callid), []).append((row, row['calls'][-1]))
                    elif btyp == 'text':
                        value = scalar(block, 'text', 'string', default='')
                        row['text_bytes'][number] = len(value.encode())
                        if value:
                            row['text_parts'].append((event['cursor'], 'start', digest(text.encode()), number))
                            row['prose_bytes'] += len(value.encode())
                    else:
                        summary, _ = thinking_projection(block, number, BODY_LIMIT, streaming=True)
                        row['thinking'][number] = {'type': btyp, 'bytes': summary['textBytes'],
                            'parts': [(event['cursor'], 'start', digest(text.encode()))], 'stopped': False}
                elif sub == 'content_block_delta':
                    delta = stream['delta'].members()
                    dtyp = scalar(delta, 'type', 'string')
                    expected = {'text_delta': 'text', 'thinking_delta': 'thinking',
                                'signature_delta': 'thinking', 'input_json_delta': 'tool_use'}.get(dtyp)
                    if expected is None or row['stream_types'].get(number) != expected or number in row['final_blocks']:
                        raise ValueError('unpaired content delta')
                    if dtyp == 'text_delta':
                        value = scalar(delta, 'text', 'string')
                        if value is None:
                            raise ValueError('missing text delta')
                        row['text_parts'].append((event['cursor'], 'delta', digest(text.encode()), number))
                        row['prose_bytes'] += len(value.encode())
                        row['text_bytes'][number] += len(value.encode())
                    elif dtyp == 'thinking_delta':
                        value = scalar(delta, 'thinking', 'string')
                        if value is None:
                            raise ValueError('missing thinking delta')
                        summary = row['thinking'][number]
                        summary['parts'].append((event['cursor'], 'delta', digest(text.encode())))
                        summary['bytes'] += len(value.encode())
                    elif dtyp == 'input_json_delta':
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
                elif sub == 'content_block_stop':
                    if number not in row['stream_types']:
                        raise ValueError('unpaired block stop')
                    if number in row['thinking']:
                        row['thinking'][number]['stopped'] = True
                elif sub == 'message_stop':
                    row['stream_stopped'] = True
                    if all(n in row['final_blocks'] for n in row['stream_types']):
                        idx.active.pop(stream_key, None)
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
            self._observe_activity(idx, event, fields, text)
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
        self._observe_activity(idx, event, fields, text)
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
        # Native 2.1.299 emits a final assistant frame for EACH block before its
        # block_stop, not one full final message. Only the active scoped lifecycle
        # and observed block type/tool identity authorize that join.
        mapping = list(range(len(blocks)))
        conflict = bool(row and (not message_id or row.get('message_id') != message_id))
        if row and not conflict:
            if len(blocks) == 1:
                btyp = scalar(blocks[0].members(), 'type', 'string')
                candidates = [n for n, t in row['stream_types'].items()
                              if t == btyp and n not in row['final_blocks']]
                current = row.get('current_block')
                if current in candidates:
                    mapping = [current]
                elif len(candidates) == 1:
                    mapping = candidates
                else:
                    conflict = True
            elif any(row['stream_types'].get(n) != scalar(b.members(), 'type', 'string')
                     for n, b in enumerate(blocks)):
                conflict = True
            if not conflict:
                for source_block, block in enumerate(blocks):
                    b = block.members()
                    if scalar(b, 'type', 'string') == 'tool_use' and not any(
                            (c['block'], c['id'], c['name']) == (mapping[source_block],
                                scalar(b, 'id', 'string'), scalar(b, 'name', 'string')) for c in row['calls']):
                        conflict = True
                        break
        if conflict:
            self._diagnostic(idx, event, 'partial-final-identity-conflict')
            row = None
            mapping = list(range(len(blocks)))
        final_calls = []
        final_thinking = {}
        finals = {}
        for source_block, block in enumerate(blocks):
            number = mapping[source_block]
            b = block.members()
            btyp = scalar(b, 'type', 'string')
            finals[number] = {'type': btyp, 'frame': event['cursor'],
                'frame_hash': digest(text.encode()), 'source_block': source_block,
                'genuine': typ == 'assistant' and scope == 'main' and not fields.get('origin')
                           and not scalar(fields, 'isMeta', default=False)}
            if scalar(b, 'type', 'string') == 'tool_use':
                callid, name = scalar(b, 'id', 'string'), scalar(b, 'name', 'string')
                if typ != 'assistant' or not callid or not name or len(callid) > 256 or len(name) > 256:
                    raise ValueError('invalid final tool use')
                inp = projection(text, b.get('input'))
                final_calls.append({'block': number, 'id': callid, 'name': name,
                    'frame': event['cursor'], 'partial': [], 'input_path': 'final',
                    'frame_hash': digest(text.encode()), 'source_block': source_block,
                    'inputBytes': len(inp.encode()) if inp is not None else None,
                    'previewData': preview_data(text, b.get('input')),
                    'status': 'pending-or-missing'})
            elif scalar(b, 'type', 'string') == 'tool_result':
                callid = scalar(b, 'tool_use_id', 'string')
                if typ != 'user' or not callid:
                    raise ValueError('invalid model-facing result')
                out = result_projection(text, b.get('content'))
                result = {'frame': event['cursor'], 'block': source_block, 'uuid': uuid,
                    'frame_hash': digest(text.encode()),
                    'outputBytes': len(out.encode()) if out is not None else None,
                    'error': scalar(b, 'is_error', default=False)}
                idx.results.setdefault((gen, scope, callid), []).append(result)
                for old, _ in idx.calls_by_id.get((gen, scope, callid), []):
                    self._touch(idx, old, body=False)
            elif btyp in ('thinking', 'redacted_thinking'):
                summary, _ = thinking_projection(b, number, BODY_LIMIT)
                final_thinking[number] = {'type': btyp, 'bytes': summary['textBytes'], 'stopped': True}
            elif btyp == 'text':
                value = scalar(b, 'text', 'string')
                if value is None:
                    raise ValueError('missing final text')
                finals[number]['bytes'] = len(value.encode())
            else:
                raise ValueError('unsupported-native-block:' + str(scalar(b, 'type', 'string')))
        # Stream->final joins need current stream lifecycle + generation/scope/message
        # and all observed block/tool IDs. Provider message.id alone never deduplicates.
        if row and any(c['block'] in finals and not any(
                (c['block'], c['id'], c['name']) == (f['block'], f['id'], f['name'])
                for f in final_calls) for c in row['calls']):
            self._diagnostic(idx, event, 'partial-final-identity-conflict')
            row = None
        if row is None:
            row = self._new_row(idx, event, typ, scope, uuid)
        for oldcall in [c for c in row['calls'] if c['block'] in finals]:
            k = (gen, scope, oldcall['id'])
            idx.calls_by_id[k] = [(r, c) for r, c in idx.calls_by_id.get(k, []) if r is not row]
        row.update(frame=event['cursor'], uuid=uuid, message_id=message_id,
                   frame_hash=digest(text.encode()), status='stored',
                   calls=[c for c in row['calls'] if c['block'] not in finals] + final_calls,
                   text_parts=[p for p in row['text_parts'] if p[3] not in finals], content_hash=fingerprint)
        if typ == 'assistant':
            self._note_model(row, message)
        row['final_blocks'].update(finals)
        row['thinking'].update(final_thinking)
        if row['stream_types'] and any(n not in row['final_blocks'] for n in row['stream_types']):
            row['status'] = 'partial'
        elif row.get('stream_stopped'):
            idx.active.pop(stream_key, None)
        if row['origin'] == event['cursor']:
            row['origin_hash'] = row['frame_hash']
        for call in final_calls:
            idx.calls_by_id.setdefault((gen, scope, call['id']), []).append((row, call))
        if typ == 'assistant':
            row['genuine'] = (scope == 'main' and not fields.get('origin') and
                not scalar(fields, 'isMeta', default=False) and all(b['genuine'] for b in row['final_blocks'].values()))
        else:
            row['genuine'] = genuine
        # Summaries retain byte counts, not prose bodies. Tool-only bars never reread
        # their full frame on paging; deliberately selected input/output is separate.
        if row['stream_types']:
            for n, b in finals.items():
                if b['type'] == 'text':
                    row['text_bytes'][n] = b['bytes']
            row['prose_bytes'] = sum(row['text_bytes'].values()) + max(0, len(row['text_bytes']) - 1) * 2
        else:
            prose = self._frame_prose(fields, content, row)
            row['prose_bytes'] = len(prose.encode())
        idx.identities[key] = (fingerprint, row)
        idx.content_witnesses.add((typ, scope, uuid, fingerprint))
        self._touch(idx, row)

    def _index_bound(self, idx):
        """Which bound stops this index now: 'memory' (rows or summary bytes, the real memory
        limits), 'events' (the host-event bound, unless Dan lifted it for this session) or None."""
        if len(idx.rows) >= self.index_records or idx.summary_bytes >= self.summary_limit:
            return 'memory'
        if idx.revision >= self.index_events and idx.execution not in self.event_overrides:
            return 'events'
        return None

    def _stop_at_bound(self, idx):
        bound = self._index_bound(idx)
        if bound:
            idx.status, idx.limit_reason = 'index-limit', bound
        return bound

    def _index_limit(self, idx):
        """The envelope's visible account of a bound: why, the numbers, and the way through."""
        if idx.status != 'index-limit':
            return None
        events = idx.limit_reason == 'events'
        message = ('Later history not indexed: this conversation passed the pane’s '
                   f'{self.index_events:,}-event index bound ({idx.revision:,} host events processed). '
                   'Keep indexing lifts the bound for this session.' if events else
                   'Later history not indexed: this conversation reached the pane’s index memory bound '
                   f'({len(idx.rows):,} rows, {idx.summary_bytes / 2**20:.0f} MiB of index). Durable raw is '
                   'retained; its native transcript row reads it separately.')
        return {'status': 'index-limit', 'reason': idx.limit_reason, 'overridable': events, 'message': message,
                'indexedRecords': len(idx.rows), 'indexedBytes': idx.indexed_bytes, 'sourceBytes': None,
                'events': idx.revision, 'eventLimit': self.index_events,
                'summaryBytes': idx.summary_bytes, 'summaryLimitBytes': self.summary_limit,
                'recordLimit': self.index_records}

    # @beacon[
    #   id=opc-pane@ClaudeFacade.lift_event_limit,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Keep indexing: Dan lifts the 250,000-event index bound for one session (this pane-server process); the memory bounds stay, and the next read drains on.,
    # ]
    @reader_operation
    def lift_event_limit(self, sessionRef):
        with self.lock:
            execution, _ = self._get_live(sessionRef, 'session')
            self.event_overrides.add(execution)
            idx = self.indexes.get(execution)
            if idx is not None and idx.status == 'index-limit' and self._index_bound(idx) is None:
                idx.status, idx.limit_reason = 'indexing', None
            return envelope(executionId=execution, status='lifted', eventLimit=None,
                            memoryBound=bool(idx and self._index_bound(idx) == 'memory'))

    # @beacon[
    #   id=opc-pane@ClaudeFacade._refresh,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Bounded durable-replay drain: 500-event continuations until the indexed tail is scanned, the budget is spent or a bound stops it (memory, or the liftable 250,000-event bound), keeping an honest partial index and cursor.,
    # ]
    def _refresh(self, idx, until=None):
        """Bounded durable-replay drain: consume replay continuations (500-event pages)
        until the indexed tail is reached ('complete'), the time budget is spent
        ('indexing', resumable from the retained cursor), or a bound stops it
        ('index-limit', with `limit_reason`). `until` is _settle's absolute observer
        deadline; without one, a request drains for at most DRAIN_BUDGET_SECONDS."""
        if idx.status == 'index-limit' and self._stop_at_bound(idx):
            return
        deadline = until if until is not None else time.monotonic() + DRAIN_BUDGET_SECONDS
        while True:
            if self._stop_at_bound(idx):
                return
            if time.monotonic() >= deadline:
                idx.status = 'indexing'
                return
            page = self._call('replay', execution_id=idx.execution, cursor=idx.cursor, limit=500)
            if page.get('gap'):
                raise ReaderError(409, 'gap', 'durable replay gap; reselect')
            cache = {}
            for event in page['events']:
                if self._stop_at_bound(idx):
                    return
                if time.monotonic() > deadline:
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
                idx.indexed_bytes += event.get('length') or 0
            if not page['has_more']:
                idx.status = 'complete'
                break
            if time.monotonic() > deadline or not page['events']:
                # Budget spent, or a continuation made no progress: keep the honest
                # partial status; the envelope's continuation cursor resumes it.
                idx.status = 'indexing'
                return
        while len(self.indexes) > 1 and sum(i.summary_bytes for i in self.indexes.values()) > self.summary_limit:
            old = next(iter(self.indexes))
            if old == idx.execution:
                break
            self.indexes.pop(old)

    @staticmethod
    def _row_frames(row):
        """Every durable frame cursor a row's content came from (its origin, finals, stream parts)."""
        frames = {row['origin'], row.get('frame')}
        frames.update(b.get('frame') for b in row['final_blocks'].values())
        frames.update(part[0] for part in row['text_parts'])
        frames.update(c.get('frame') for c in row['calls'])
        frames.discard(None)
        return frames

    @staticmethod
    def _permitted(text, user=False):
        # A message of Dan's that starts with a path (`/mnt/e/…`) or `!` is prose; only a
        # slash-command-shaped first word (`/compact`) is a command, not conversation.
        value = text.lstrip()
        return not value.startswith(('<command-', '<local-command-', '<system-reminder>',
                                     '<bash-input>', '<bash-stdout>')) and not (user and SLASH_COMMAND.match(value))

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
        if row['prose_bytes'] > BODY_LIMIT:
            raise ReaderError(413, 'body-limit', 'prose exceeds 8 MiB')
        if row['frame'] and not row['stream_types']:
            _, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            return self._frame_prose(fields, fields['message'].members()['content'], row)
        pieces, used = {}, 0
        for number, block in row['final_blocks'].items():
            if block['type'] != 'text':
                continue
            _, root = self._validated_raw(block['frame'], block['frame_hash'], cache)
            fields = root.members()
            if scalar(fields, 'isMeta', default=False):
                continue
            content = fields['message'].members()['content']
            value = scalar(content.children[block['source_block']].members(), 'text', 'string')
            if self._permitted(value):
                pieces[number] = [value]
                used += len(value.encode())
        for cursor, kind, expected_hash, number in row['text_parts']:
            _, root = self._validated_raw(cursor, expected_hash, cache)
            event = root.members()['event'].members()
            part = event['delta' if kind == 'delta' else 'content_block'].members()
            value = scalar(part, 'text', 'string')
            pieces.setdefault(number, []).append(value)
            used += len(value.encode())
            if used > BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'partial prose exceeds 8 MiB')
        value = '\n\n'.join(v for n in sorted(pieces) if self._permitted(v := ''.join(pieces[n])))
        if len(value.encode()) > BODY_LIMIT:
            raise ReaderError(413, 'body-limit', 'combined prose exceeds 8 MiB')
        return value if self._permitted(value) else ''

    def _thinking(self, row, cache, remaining):
        items = []
        for number, summary in sorted(row['thinking'].items()):
            streaming = not summary['stopped'] and number not in row['final_blocks'] and not row.get('stream_stopped')
            base = {'blockIndex': number, 'text': '', 'textBytes': summary['bytes'],
                    'availability': 'omitted', 'streaming': streaming}
            if summary['type'] == 'redacted_thinking':
                base['availability'] = 'redacted'
            elif summary['bytes'] > remaining:
                base['availability'] = 'body-limit'
            elif summary['bytes']:
                final = row['final_blocks'].get(number)
                if final:
                    _, root = self._validated_raw(final['frame'], final['frame_hash'], cache)
                    block = root.members()['message'].members()['content'].children[final['source_block']].members()
                    base, _ = thinking_projection(block, number, remaining, streaming=streaming)
                else:
                    pieces = []
                    for cursor, kind, expected_hash in summary['parts']:
                        _, root = self._validated_raw(cursor, expected_hash, cache)
                        event = root.members()['event'].members()
                        block = event['delta' if kind == 'delta' else 'content_block'].members()
                        pieces.append(scalar(block, 'thinking', 'string', default=''))
                    base.update(text=''.join(pieces), availability='stored')
                remaining -= summary['bytes']
            items.append(base)
        return items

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

    def _event(self, idx, row, cache, turns=None):
        receipt = None
        if row['kind'] == 'task':
            text, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            parts = ['Native task observation (not task acceptance or parent context)']
            for key in ('task_id', 'description', 'subagent_type', 'status', 'last_tool_name', 'summary', 'tool_name'):
                value = scalar(fields, key, 'string')
                if value:
                    parts.append(key+': '+(value if len(value) <= 4096 else value[:4096]+' [display label shortened]'))
            prose = '\n'.join(parts)
            size, status = len(prose.encode()), row['status']
        elif row['kind'] == 'result':
            text, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            receipt = {k: json.loads(text[v.start:v.end]) for k, v in fields.items() if k in (
                'subtype', 'is_error', 'terminal_reason', 'errors', 'permission_denials',
                'origin', 'result_index', 'user_message_uuid', 'user_message_uuids', 'queued_turn_count')}
            receipt['task_acceptance'] = 'unjudged'
            # Fixed numeric telemetry only; never transport arbitrary new receipt
            # objects or double the assistant's prose to render a compact marker.
            cost_span = fields.get('total_cost_usd')
            if cost_span and cost_span.kind == 'number' and cost_span.end - cost_span.start <= 128:
                cost = json.loads(projection(text, cost_span))
                if type(cost) in (int, float) and math.isfinite(cost) and cost >= 0:
                    receipt['total_cost_usd'] = cost
            usage = fields.get('usage')
            if usage and usage.kind == 'object':
                counters = {}
                for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens', 'cache_creation_input_tokens'):
                    value = usage.members().get(key)
                    if value and value.kind == 'number' and value.end - value.start <= 32:
                        n = json.loads(projection(text, value))
                        if type(n) is int and 0 <= n <= 2**53 - 1:
                            counters[key] = n
                if counters:
                    receipt['usage'] = counters
            prose = scalar(fields, 'result', 'string', default='')
            size, status = len(prose.encode()), row['status']
        else:
          try:
            prose = self._prose(row, cache)
            size = len(prose.encode())
            status = 'body-limit' if size > BODY_LIMIT else row['status']
          except ReaderError as error:
            if error.code != 413:
                raise
            prose, size, status = None, None, error.status
        thinking = self._thinking(row, cache, max(0, BODY_LIMIT - (size or 0)))
        facts = self._turn_facts(idx, row, turns) if row['kind'] == 'assistant' else {}
        return {**facts, 'recordRef': self._record_ref(idx, row), 'uuid': row['uuid'],
                'kind': row['kind'], 'scope': row['scope'], 'status': status,
                'text': prose if size is None or size <= BODY_LIMIT else None,
                'textBytes': size, 'calls': self._calls(idx, row), 'orphanResults': [],
                'thinking': thinking, 'partial': row['status'] == 'partial',
                'replays': row.get('replays', 0), 'source': 'host', 'time': row.get('time'),
                'generation': row['generation'], 'provenance': 'host-durable-feed',
                'replayGenerations': row.get('replay_generations', []),
                **({'receipt': receipt} if receipt is not None else {})}

    @staticmethod
    def _host_raw_bytes(state):
        """The retained raw stream size for one host record: a stat only, never content.

        The durable raw files are the host's own private state; the viewer reports their
        total so a slow first index explains itself. A generation directory that exists
        with no bytes yet is a known zero; an uninspectable run_dir is unknown (None).
        """
        run_dir = state.get("run_dir") if isinstance(state, dict) else None
        uuid = state.get("native_uuid") if isinstance(state, dict) else None
        if not isinstance(run_dir, str) or not run_dir.startswith("/") or not isinstance(uuid, str):
            return None
        base = Path(run_dir).parent
        if base.name != uuid or not base.is_dir():
            return None
        total = 0
        try:
            for generation in base.glob("g*/"):
                for name in ("stdout.bin", "stdin.bin", "stderr.bin"):
                    candidate = generation / name
                    if candidate.is_file():
                        total += candidate.stat().st_size
        except OSError:
            return None
        return total

    # Bounded LRU of native window scans: (uuid, run_dir) -> (stdout signature, {model: window}).
    window_cache = OrderedDict()

    @staticmethod
    def _host_generation_cutoff(state):
        """The exact start of a host session's current generation.

        The record's own launch stamp when present; otherwise launch.json's mtime, written
        just before the process starts and never rewritten. Never the run directory's
        st_ctime (it moves when a new stream file is created) and never a previous
        generation's transcript call: a resumed generation must not borrow the call it
        resumed from. An unknown cutoff returns None and the caller refuses to guess.
        """
        stamp = state.get("context_generation_started_at") if isinstance(state, dict) else None
        if type(stamp) in (int, float) and math.isfinite(stamp) and stamp > 0:
            return float(stamp)
        run_dir = state.get("run_dir") if isinstance(state, dict) else None
        if not isinstance(run_dir, str) or not run_dir.startswith("/"):
            return None
        try:
            created = os.stat(Path(run_dir) / "launch.json").st_mtime
        except OSError:
            return None
        return float(created) if created > 0 else None

    @staticmethod
    def _scan_result_windows(path, size):
        """Bounded reverse scan of one raw stream for its latest result frame's windows."""
        floor = max(0, size - HOST_CONTEXT_TAIL_BYTES)
        base, buffer = size, b""
        try:
            with path.open("rb") as stream:
                while True:
                    candidates = buffer.split(b"\n")[:-1]
                    for index in range(len(candidates) - 1, (-1 if base == 0 else 0) - 1, -1):
                        line = candidates[index]
                        if b'"modelUsage"' not in line:
                            continue
                        try:
                            frame = json.loads(line)
                        except (ValueError, UnicodeError):
                            continue
                        if not isinstance(frame, dict) or frame.get("type") != "result":
                            continue
                        usage = frame.get("modelUsage")
                        if not isinstance(usage, dict):
                            continue
                        windows = {}
                        for model, detail in usage.items():
                            window = detail.get("contextWindow") if isinstance(detail, dict) else None
                            if isinstance(model, str) and type(window) is int and window > 0:
                                windows[model] = window
                        if windows:
                            return windows
                    if base <= floor:
                        return None
                    new_base = max(floor, base - HOST_CONTEXT_CHUNK_BYTES)
                    stream.seek(new_base)
                    chunk = stream.read(base - new_base)
                    if not chunk:
                        return None
                    buffer = chunk + buffer
                    base = new_base
        except OSError:
            return None

    @classmethod
    def _host_context_windows(cls, state):
        """The CLI's own reported context window per model, from the raw stream's result tail.

        `modelUsage[model].contextWindow` is the actual window; a bounded reverse scan of
        the current generation's stdout is read-only and stat-cached. Unknown (None) beats
        an assumed 1M — the pane still shows measured tokens without a window.
        """
        run_dir = state.get("run_dir") if isinstance(state, dict) else None
        uuid = state.get("native_uuid") if isinstance(state, dict) else None
        if not isinstance(run_dir, str) or not run_dir.startswith("/") or not isinstance(uuid, str):
            return None
        path = Path(run_dir) / "stdout.bin"
        try:
            st = os.stat(path)
        except OSError:
            return None
        signature = (st.st_ino, st.st_size, st.st_mtime_ns)
        key = (uuid, run_dir)
        cached = cls.window_cache.get(key)
        if cached is not None and cached[0] == signature:
            cls.window_cache.move_to_end(key)
            return cached[1]
        windows = cls._scan_result_windows(path, st.st_size)
        cls.window_cache[key] = (signature, windows)
        cls.window_cache.move_to_end(key)
        while len(cls.window_cache) > HOST_WINDOW_CACHE_FILES:
            cls.window_cache.popitem(last=False)
        return windows

    # @beacon[
    #   id=opc-pane@ClaudeFacade.host_context_readout,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Host context for the pane: matching-generation host call first, else a bounded cutoff-checked native transcript read with the CLI's own modelUsage window; rides the first events page.,
    # ]
    def _host_context_readout(self, state, generation):
        """The last completed model call for a host session: matching-generation snapshot first.

        A host-recorded call for THIS generation is exact, so it wins outright. Otherwise the
        native transcript is read through the shared bounded witness scan, cut off at the
        exact generation start; a call from a previous generation is never borrowed, and an
        unknown cutoff refuses rather than guesses. The window prefers the host-recorded
        `context_windows`, else the CLI's own modelUsage value from the raw stream's result
        tail. The figure arrives with the first page, independent of the durable-feed index.
        """
        record = {key: state.get(key) for key in ("execution_id", "generation", "role", "context_target")}
        record["native_uuid"] = state.get("native_uuid")
        windows = state.get("context_windows") if isinstance(state.get("context_windows"), dict) else None
        try:
            call = state.get("last_completed_model_call")
            if not windows or (isinstance(call, dict) and call.get("model") not in windows):
                observed = self._host_context_windows(state)
                windows = {**(windows or {}), **(observed or {})} or None
            if (isinstance(call, dict) and call.get("generation") == generation
                    and isinstance(call.get("usage"), dict) and call["usage"]):
                return self.history.context_report(
                    call["usage"], call.get("measured_at"), record=record,
                    source=call.get("source") or "host completed model call", windows=windows,
                    model=call.get("model"), message_id=call.get("message_id"))
            cutoff = self._host_generation_cutoff(state)
            if cutoff is None:
                return self.history._context_unavailable(
                    record, "native-transcript",
                    "no matching-generation host call and the generation cutoff is unknown")
            return self.history.context_readout_for_uuid(
                state.get("native_uuid"), cwd=state.get("cwd"), record=record,
                windows=windows, not_before=cutoff)
        except Exception as error:  # noqa: BLE001 — the context line never breaks the live page
            return self.history._context_unavailable(record, "native-transcript", "context read failed: " + str(error)[:120])

    # @beacon[
    #   id=opc-pane@ClaudeFacade.events,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Paging plus a session-authority target: stable per execution+generation across growth, partial->final swaps and replay diagnostics (which gate Refine context, never Send), with an optional frozen-path pin and an archived ref for an ended session.,
    # ]
    @reader_operation
    def events(self, *, sessionRef=None, scopeRef=None, leafRef=None, fileEpoch=None,
               targetRef=None, cursor=None, fromSeq=None):
        ref = targetRef or sessionRef
        if ref not in self.handles:
            return self.history.events(sessionRef=sessionRef, scopeRef=scopeRef, leafRef=leafRef,
                                       fileEpoch=fileEpoch, targetRef=targetRef, cursor=cursor, fromSeq=fromSeq)
        check_from_seq(fromSeq, targetRef, leafRef, cursor)
        with self.lock:
            if targetRef:
                # A host targetRef is the session's authority — exact execution, generation
                # and live role/capabilities — never the selection-time leaf. Transcript
                # growth, per-block partial->final swaps and a replaced leaf record keep it
                # valid; only a generation change or an ended session require reselection.
                # An optional leafRef(+fileEpoch) pins a frozen context path (Refine),
                # validated against the durable index without re-reading prose.
                if any((sessionRef, scopeRef)):
                    raise ReaderError(400, 'schema', 'mixed addressing forms')
                kind, (execution, generation) = self._get_target(targetRef)
                archived = kind == 'archive'
                scope = 'main'
                state = self._authority_state(execution, generation, archived)
                idx = self._index_live(execution)
                # Drain within the normal refresh budget; a still-cold or saturated
                # index is honest metadata, never a loss of session Send authority.
                if leafRef:
                    # A context pin is different: unprocessed final replacements can
                    # change its old prefix. Catch up before claiming it unchanged.
                    self._settle(idx)
                else:
                    self._refresh(idx)
                epoch = idx.epoch
                boundary, revision = None, None
                if fileEpoch is not None and fileEpoch != epoch:
                    raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
                if leafRef:
                    # Frozen-context pin: the path witness is validated against the durable
                    # complete index; unlike session authority it must observe every
                    # pending replacement before claiming the frozen read unchanged.
                    ex, ep, sc, count, pinned = self._get_live(leafRef, 'leaf')
                    if (ex, ep, sc) != (execution, epoch, scope):
                        raise ReaderError(409, 'stale-epoch', 'host frozen path identity changed; reselect')
                    boundary, revision = count, pinned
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
            # fromSeq: a first page that starts at that row position (seq) with fresh cursors; the
            # viewer resyncs the rows already on screen after a pane-server restart voided its handles.
            start, mode, old_revision = min(fromSeq or 0, len(rows)), 'forward', idx.revision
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
                    raise ReaderError(409, 'changed-context', 'frozen host path changed; reselect')
            cache, events, used, end = {}, [], 0, start
            # Thinking levels come from the session's own native transcript records; an
            # unreadable or missing transcript only leaves the levels out (display only).
            try:
                turns = self.history.host_turn_ledger(state.get('native_uuid'), state.get('cwd')) if scope == 'main' else None
            except (ReaderError, OSError):
                turns = None
            for number in range(start, len(rows)):
                row = self._event(idx, rows[number], cache, turns)
                size = len(json.dumps(row, ensure_ascii=False).encode())
                if size > PAGE_LIMIT - 64 * 1024:
                    row = self._limit_event(row, size)
                    size = len(json.dumps(row).encode())
                if events and (len(events) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024):
                    break
                # Its position in this scope's rows (stable within the epoch): the viewer keeps
                # its resident window one contiguous run and can never splice a silent gap.
                row['seq'] = number
                events.append(row)
                used += size
                end = number + 1
            updates, summaries = [], []
            # A forward continuation also refreshes the durable index. Its earlier
            # rows may still be streaming (even when opening completed history).
            # Advancing the cursor revision without their replacements permanently
            # strands the browser on that first partial body.
            if cursor:
                for number, row in enumerate(rows[:start]):
                    if row['changed'] <= old_revision:
                        continue
                    value = self._event(idx, row, cache, turns) if row['body_changed'] > old_revision else None
                    if value is not None:
                        body_size = len(json.dumps(value, ensure_ascii=False).encode())
                        if body_size > PAGE_LIMIT - 64 * 1024:
                            value = self._limit_event(value, body_size)
                        value['seq'] = number
                    summary = [{'recordRef': self._record_ref(idx, row), **call} for call in self._calls(idx, row)]
                    size = len(json.dumps([value, summary], ensure_ascii=False).encode())
                    if len(updates) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024:
                        # Do not publish a cursor which silently loses earlier replacements.
                        raise ReaderError(409, 'reload-required', 'changed live rows exceed one page; reload')
                    if value is not None:
                        updates.append(value)
                    used += size
                    summaries.extend(summary)
                used = self._late_facts(idx, rows, start, scope, turns, cache, updates, used)
            activity, agents =self._subagent_activity(idx, rows, start, end, mode, old_revision, bool(cursor), cache,
                max(0, min(1024 * 1024, PAGE_LIMIT - 128 * 1024 - used))) if scope == 'main' else ([], [])
            pinned_revision = revision if (targetRef and boundary is not None and mode != 'delta') else idx.revision
            identity = (execution, idx.epoch, scope, len(rows), pinned_revision)
            diagnostic_end = min(diagnostic_start + 100, len(idx.diagnostics))
            incident_end = min(incident_start + 100, len(idx.incidents))
            more = end < len(rows) or idx.status == 'indexing' or diagnostic_end < len(idx.diagnostics) or incident_end < len(idx.incidents)
            leaf = self._ref('leaf', identity)
            # A requested target is echoed: its authority is the live session (or the ended
            # session's archived read-only authority), never this page's completion. A fresh
            # selection mints session authority too: replay diagnostics and index progress
            # gate Refine context (the context read re-checks both) but never Send or
            # observation authority. Selection during initialization therefore already has
            # an observation target the pane can keep revalidating to writable.
            if targetRef:
                target = targetRef
            elif scope == 'main':
                target = self._ref('archive' if self._ended(state) else 'target', (execution, generation))
            else:
                target = None
            result = envelope(sessionRef=self._ref('session', (execution, generation)),
                scopeRef=self._ref('scope', (execution, generation, scope)), leafRef=leaf,
                fileEpoch=idx.epoch, targetRef=target, events=events, branches=[],
                traces=sorted({r['scope'] for r in idx.rows if r['scope'] != 'main'}),
                diagnostics=[{k: v for k, v in d.items() if k != 'revision'} for d in idx.diagnostics[diagnostic_start:diagnostic_end]],
                incidents=idx.incidents[incident_start:incident_end], liveState=self._live_state(state),
                source='host', role=state.get('role', 'unknown'), executionId=execution, generation=generation,
                indexRevision=idx.revision, snapshotRevision=pinned_revision, status=idx.status,
                indexLimit=self._index_limit(idx), hasMore=more,
                nextCursor=self._ref('events', (execution, idx.epoch, scope, generation, end, 'forward', idx.revision, diagnostic_end, incident_end)) if more else None,
                deltaCursor=self._ref('events', (execution, idx.epoch, scope, generation, end, 'delta', idx.revision, diagnostic_end, incident_end)),
                change='append' if mode == 'delta' else 'snapshot', eventUpdates=updates, summaryUpdates=summaries,
                indexingContinuation=self._ref('events', (execution, idx.epoch, scope, generation, end,
                    'forward', idx.revision, diagnostic_end, incident_end))
                    if idx.status == 'indexing' and end == len(rows) else None)
            # The context line rides every page: the figure arrives with the first page
            # (bounded transcript tail read), never after the whole durable feed replays.
            result['subagentActivity'] = activity
            result['subagents'] = agents
            result['contextReadout'] = self._host_context_readout(state, generation)
            result['sourceProgress'] = {'indexedBytes': idx.indexed_bytes, 'indexedRecords': len(idx.rows),
                'sourceBytes': self._host_raw_bytes(state), 'status': idx.status, 'kind': 'host-raw'}
            if target:
                result['targetInfo'] = self.target_info(result, state)
            return result

    def _late_facts(self, idx, rows, start, scope, turns, cache, updates, used):
        """Re-send earlier rows whose transcript record (their thinking level) landed after they were sent.

        A display-only replacement: no row revision moves, so frozen Refine paths are untouched."""
        if turns is None or not idx.facts_pending:
            return used
        sent, positions = {u['recordRef'] for u in updates}, None
        for origin in list(idx.facts_pending):
            row = idx.by_origin.get(origin)
            if row is None or row['scope'] != scope or row['uuid'] not in turns.entries:
                if row is None or row['scope'] != scope:
                    idx.facts_pending.pop(origin, None)
                continue
            if positions is None:
                positions = {id(r): n for n, r in enumerate(rows)}
            number = positions.get(id(row))
            if number is None or number >= start or self._record_ref(idx, row) in sent:
                idx.facts_pending.pop(origin, None)
                continue
            try:
                value = self._event(idx, row, cache, turns)
            except ReaderError:
                idx.facts_pending.pop(origin, None)  # its body is not readable now: the label waits for a reload
                continue
            value['seq'] = number
            size = len(json.dumps(value, ensure_ascii=False).encode())
            if len(updates) >= PAGE_EVENTS:
                break  # still pending: the next poll carries it
            if used + size > PAGE_LIMIT - 64 * 1024:
                continue
            idx.facts_pending.pop(origin, None)
            updates.append(value)
            used += size
        return used

    ACTIVITY_LIMIT = 400

    # @beacon[
    #   id=opc-pane@ClaudeFacade._subagent_activity,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Display-only subagent activity for the Manager view from the host's forwarded child frames (parent_tool_use_id) and attributed native task events: one compact entry per child call/text/background task, anchored to the preceding primary turn; never main rows, leaf, cursor or Refine context.,
    # ]
    def _subagent_activity(self, idx, rows, start, end, mode, old_revision, continued, cache, budget=1024 * 1024):
        """Child rows interleaved with this page's main rows, as compact display entries.

        The window is the stretch of arrival order this page covers (after main row
        start-1, before main row end, or to the tail); a delta page sends only entries
        changed since its cursor, wherever they sit, so a running call's status updates
        in place. ``after`` names the preceding primary turn (Dan's message or an
        assistant row) so the browser groups per subagent between primary turns."""
        low = rows[start - 1]['ordinal'] if 0 < start <= len(rows) else -1
        high = rows[end]['ordinal'] if end < len(rows) else None
        anchors = [r for r in rows if r['kind'] == 'assistant' or (r['kind'] == 'user' and r.get('genuine'))]
        entries = []
        for row in idx.rows:
            if not row['scope'].startswith('agent:'):
                continue
            ordinal = row['ordinal']
            if high is not None and ordinal >= high:
                break
            if mode == 'delta' or (continued and ordinal <= low):
                if row['changed'] <= old_revision:
                    continue
            elif ordinal <= low:
                continue
            for entry in self._activity_entries(idx, row, cache):
                after = None
                for anchor in anchors:
                    if anchor['ordinal'] < ordinal:
                        after = anchor
                    else:
                        break
                entry['after'] = self._record_ref(idx, after) if after else None
                entries.append(entry)
        # Bounded like any page: the newest entries win (they are where the work is now).
        kept, used = [], 0
        for entry in reversed(entries):
            size = len(json.dumps(entry, ensure_ascii=False).encode())
            if len(kept) >= self.ACTIVITY_LIMIT or used + size > budget:
                break
            kept.append(entry)
            used += size
        entries = list(reversed(kept))
        agents = []
        for (gen, call), info in idx.agent_info.items():
            agents.append({'agent': call, 'generation': gen, **{k: info.get(k) for k in (
                'index', 'agentId', 'description', 'subagentType', 'state', 'started', 'finished')}})
        return entries, agents

    def _activity_entries(self, idx, row, cache):
        agent = row['scope'][6:]
        base = {'agent': agent, 'time': row.get('time'), 'ordinal': row['ordinal'],
                'generation': row['generation']}
        record = self._record_ref(idx, row)
        if row['kind'] == 'task':
            text, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            value = lambda key: (scalar(fields, key, 'string') or '')[:400] or None
            return [{**base, 'key': record, 'type': 'task', 'status': row['status'],
                     'taskType': value('task_type'), 'taskStatus': value('status'),
                     'description': value('description'), 'summary': value('summary')}]
        if row['kind'] != 'assistant':
            return []
        out = []
        if row['prose_bytes']:
            try:
                prose = self._prose(row, cache)
            except ReaderError:
                prose = None
            if prose:
                out.append({**base, 'key': record + ':text', 'type': 'text',
                            'text': prose[:400], 'textBytes': len(prose.encode())})
        for call in self._calls(idx, row):
            preview = call.get('previewData')
            if preview is not None and len(json.dumps(preview, ensure_ascii=False).encode()) > 8 * 1024:
                preview = {'schemaVersion': 1, 'status': 'unavailable', 'reason': 'activity preview limit'}
            out.append({**base, 'key': record + ':' + str(call['block']) + ':' + call['id'], 'type': 'call',
                        'name': call['name'], 'id': call['id'], 'block': call['block'], 'callRef': call['callRef'],
                        'status': call['status'], 'previewData': preview,
                        'inputBytes': call.get('inputBytes'), 'outputBytes': call.get('outputBytes')})
        return out

    @staticmethod
    def _limit_event(row, size):
        result = {**row, 'text': None, 'calls': [], 'status': 'response-limit', 'bodyBytes': size,
                'thinking': [{**b, 'text': '', 'availability': 'body-limit' if b['availability'] == 'stored'
                              else b['availability']} for b in row.get('thinking', [])]}
        if len(json.dumps(result, ensure_ascii=False).encode()) > PAGE_LIMIT - 64 * 1024:
            result = {'recordRef': row['recordRef'], 'kind': row['kind'], 'status': 'response-limit',
                      'text': None, 'textBytes': row.get('textBytes'), 'bodyBytes': size,
                      'calls': [], 'thinking': [], 'thinkingStatus': 'response-limit',
                      'thinkingBlocks': len(row.get('thinking', [])), 'partial': row['partial'],
                      'source': 'host', 'generation': row['generation']}
        return result

    def summary_updates(self, args, result):
        # Host summaries are projected atomically with the page. Native server seam remains.
        return result.get('source') == 'host'

    @reader_operation
    def target_info(self, result, state=None):
        ref = result['targetRef']
        if ref not in self.handles:
            return None
        kind, (execution, generation) = self._get_target(ref)
        archived = kind == 'archive'
        state = state if state is not None else self._authority_state(execution, generation, archived)
        idx = self._index_live(execution)
        rows = [r for r in idx.rows if r['scope'] == 'main']
        leaf = self.handles.get(result.get('leafRef'))
        boundary, revision = len(rows), idx.revision
        if leaf and leaf[0] == 'leaf' and leaf[1][:3] == (execution, idx.epoch, 'main') and leaf[1][3] <= len(rows):
            boundary, revision = leaf[1][3], leaf[1][4]
        rows = rows[:boundary]
        cwd = state.get('cwd')
        cwd = cwd if isinstance(cwd, str) and len(cwd.encode()) <= 4096 else 'unknown'
        return envelope(targetRef=ref, storeRef=self.store_ref, sessionRef=result['sessionRef'],
            scopeRef=result['scopeRef'], leafRef=result['leafRef'], fileEpoch=idx.epoch, scope='main',
            uuid=execution[3:], leafUuid=canonical_leaf(rows),
            title=self._label(state, execution), cwd=cwd,
            source='host', role=state.get('role', 'unknown'), executionId=execution,
            generation=generation, state=state.get('state', 'unknown'), liveState=self._live_state(state),
            capabilities=self._capabilities(state), status=idx.status, bindingRef=None,
            authority=self._authority(archived), archived=archived, lifecycle=self._lifecycle(state),
            successor=self._successor_for(state) if archived else None,
            reconnectBlocked=((self._reconnect_blockers(state) or [None])[0]
                              if state.get('role') == 'Manager' and self._ended(state) else None),
            contextIdentity=self._ref('context', (execution, generation, idx.epoch, boundary, revision)))

    def _manager_identity(self, targetRef, executionId, generation, *, recovery=False, mutation=False):
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if recovery and targetRef not in self.handles:
            # A pane restart invalidates opaque view refs, not the independent host's receipts.
            # Read-only reconciliation may use exact registry identity; it never adopts a writer.
            if (not isinstance(executionId, str) or not executionId.startswith('cc-') or
                    not canonical_uuid(executionId[3:])):
                raise ReaderError(409, 'target-mismatch', 'exact registered execution required')
            execution, gen, archived = executionId, generation, False
        elif targetRef in self.handles:
            kind, (execution, gen) = self._get_target(targetRef)
            archived = kind == 'archive'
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
        if mutation and archived:
            # Archived authority is the ended session's read-only history: Refine and
            # revalidation only, never Send or control.
            raise ReaderError(409, 'exit', self._ended_message(state))
        capabilities = self._capabilities(state)
        if not recovery and not archived:
            # Live authority, not a captured leaf: the exact session must still be owned
            # and unexited, and mutations additionally need the current Manager capability.
            if self._ended(state):
                raise ReaderError(409, 'exit', self._ended_message(state))
            if mutation and not (capabilities['nativeInput'] and capabilities['controls']):
                raise ReaderError(409, 'authority', 'Manager native input authority is unavailable; reselect')
        return state, envelope(targetRef=targetRef, source='host', role='Manager',
            executionId=execution, generation=generation, currentGeneration=current,
            uuid=state['native_uuid'], capabilities=capabilities,
            authority=self._authority(archived), archived=archived, lifecycle=self._lifecycle(state))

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
    #   comment=Opaque target authority checks Manager role/exact identity/generation, refuses Send/control from an archived ended authority, preserves old scoped receipts and delegates one idempotent native intent (a Send with steer:true is the host steer, accepted while the Manager's turn runs).,
    # ]
    INCIDENTS_SHOWN = 20

    def _open_incidents(self, state):
        """The open escalations of this Manager, summarized for the panel (category, time, what happened)."""
        shown = []
        for incident in (state.get('pending_escalations') or [])[-self.INCIDENTS_SHOWN:]:
            if not isinstance(incident, str):
                continue
            key = (state.get('execution_id'), incident)
            body = self.incident_cache.get(key)
            if body is None:
                try:
                    body = self._call('incident', execution_id=state.get('execution_id'), incident_id=incident)
                except ReaderError:
                    body = None  # a host that cannot answer still lists the id
                if isinstance(body, dict):
                    self.incident_cache[key] = body
                    while len(self.incident_cache) > 256:
                        self.incident_cache.popitem(last=False)
            body = body if isinstance(body, dict) else {}
            detail = body.get('detail') if isinstance(body.get('detail'), dict) else {}
            what = next((detail[k] for k in ('disclosure', 'terminal_error', 'message', 'reason', 'error')
                         if isinstance(detail.get(k), str) and detail[k].strip()), None)
            if what is None and detail:
                what = json.dumps(detail, ensure_ascii=False)
            shown.append({'incidentId': incident, 'category': body.get('category') or 'unknown',
                          'time': body.get('time') if type(body.get('time')) in (int, float) else None,
                          'summary': what[:300] if isinstance(what, str) else None})
        return shown

    @reader_operation
    def manager_operation(self, action, targetRef, executionId, generation, **fields):
        recovery = action in ('receipt', 'control-receipt')
        state, result = self._manager_identity(targetRef, executionId, generation, recovery=recovery,
                                               mutation=action in ('send', 'control'))
        if action == 'state':
            return {**result, 'liveState': self._live_state(state), 'openIncidents': self._open_incidents(state)}
        if action == 'resolve-incident':
            # Dan's disposition of one open incident (an escalation addressed to him) through the
            # host's own resolve verb: recorded on the incident, never a Send or a native control.
            incident, disposition = fields['incidentId'], fields['disposition']
            if incident not in (state.get('pending_escalations') or []):
                raise ReaderError(409, 'refused', 'that incident is no longer open for this Manager')
            if not disposition.strip() or len(disposition) > 2000:
                raise ReaderError(400, 'schema', 'a nonempty disposition of at most 2000 characters is required')
            body = self._command('resolve_incident', execution_id=executionId, incident_id=incident,
                                 disposition=disposition.strip())
            self.incident_cache.pop((executionId, incident), None)
            return {**result, 'status': 'resolved', 'incidentId': incident,
                    'disposition': body.get('disposition') if isinstance(body, dict) else None}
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
                # A steer goes to the busy Manager now: Claude Code queues it and hands it to the
                # model at its next tool step. Same receipt journal, never a resend.
                method = 'steer' if fields.get('steer') is True else 'send'
                try:
                    value = self._command(method, execution_id=executionId, generation=generation,
                        mid=mid, original=fields['original'], submitted=fields['submitted'])
                except ReaderError as error:
                    if method == 'steer' and 'unknown method' in str(error):
                        raise ReaderError(409, 'refused', 'this Claude host predates Send while the Manager '
                            'is busy (its guarded restart enables it); nothing was sent') from error
                    raise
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
            if operation == 'get_settings':
                # Read-only native readback (allowed busy): a matching applied model/effort clears
                # a stale settings gate; nothing is set, sent or repeated.
                value = self._command('get_settings', execution_id=executionId, generation=generation)
                return {**result, 'settingsReadback': {k: value.get(k) for k in (
                    'state', 'applied', 'model', 'effort', 'blocks_send', 'disclosure', 'gate', 'effective')
                    if isinstance(value, dict) and k in value}}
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

    # @beacon[
    #   id=opc-pane@ClaudeFacade.reconnect,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One idempotent reconnect for an ended registered Manager conversation: exact execution and expected old generation, ownership proved settled, no browser launch arguments; a live generation is reused and at most one replacement is launched before the pane's own new Send.,
    # ]
    @reader_operation
    def reconnect(self, targetRef, executionId, generation):
        """Reconnect an ended or collected registered Manager conversation on demand.

        The pane's Send path calls this first, then rebinds to the returned generation
        and delivers one new journaled Send. Identity is exact (execution + expected old
        generation, passed through to the host unchanged); the host reuses a live
        generation for that expectation and launches at most one replacement, only when
        the old owner is proved gone and its lock is free — a stale expectation whose
        transport is already ended refuses instead of resuming behind the pane's back.
        Ownership uncertainty, other roles and unregistered history all refuse;
        reconnect is never a Send and never repeats an uncertain one."""
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if targetRef not in self.handles:
            raise ReaderError(409, 'stale', 'host handle expired; reselect before reconnect')
        kind, (execution, expected) = self._get_target(targetRef)
        if execution != executionId or type(generation) is not int or generation < 1 or expected != generation:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and expected generation required')
        # One reconnect may run the host's launch preflight before it answers: lengthen
        # only this reader's observation window, never a host deadline.
        deadline = getattr(self, '_deadline', None)
        if deadline is not None:
            self._deadline = deadline = max(deadline, time.monotonic() + RECONNECT_OBSERVER_BUDGET)
            for client in (self.client, self.command_client):
                if isinstance(client, PaneHostClient):
                    client.reader_deadline = deadline
        state = self._call('state', execution_id=execution)
        if (state.get('execution_id') != execution or state.get('native_uuid') != execution[3:]
                or not canonical_uuid(execution[3:]) or state.get('role') != 'Manager'):
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions reconnect')
        current = state.get('generation')
        if type(current) is not int or current < generation:
            raise ReaderError(409, 'generation', 'generation changed; reselect before reconnect')
        if self._ended(state):
            blocked = self._reconnect_blockers(state)
            if blocked:
                unproved = state.get('state') == 'ownership_unknown' or state.get('owner') in ('unknown', 'draining')
                raise ReaderError(409, 'ownership' if unproved else 'refused', blocked[0])
        elif not self._ownership_settled(state):
            raise ReaderError(409, 'ownership', 'ownership is not proved settled; reconnect withheld')
        try:
            # The pane's ORIGINAL expected generation is what the host decides on: a live
            # newer owner may be reused for it, while a stale generation whose transport is
            # ended refuses rather than resuming a conversation the pane no longer knows.
            record = self.command_client.call('reconnect', execution_id=execution, generation=generation)
        except ReaderError:
            raise
        except (RuntimeError, ValueError) as error:
            raise ReaderError(409, 'refused', str(error)) from error
        except (OSError, AttributeError) as error:
            # A lost reconnect reply is not an uncertain Send: reconnect is idempotent.
            raise ReaderError(502, 'reply-lost',
                'host reconnect reply unavailable; reconnect is idempotent — re-read state or Send again') from error
        if (not isinstance(record, dict) or record.get('execution_id') != execution
                or record.get('native_uuid') != execution[3:] or record.get('role') != 'Manager'):
            raise ReaderError(502, 'reply-mismatch', 'host reconnect answered a different session; re-read state')
        current = record.get('generation')
        if type(current) is not int or current < generation:
            raise ReaderError(502, 'reply-mismatch', 'host reconnect answered an impossible generation; re-read state')
        return envelope(targetRef=self._ref('archive' if self._ended(record) else 'target', (execution, current)),
            executionId=execution, previousGeneration=generation, generation=current,
            uuid=record['native_uuid'], role='Manager', state=record.get('state', 'unknown'),
            liveState=self._live_state(record), lifecycle=self._lifecycle(record),
            capabilities=self._capabilities(record))

    @classmethod
    def _ownership_settled(cls, record):
        """The old owner question is answered and no storage/protocol incident withholds it."""
        return (record.get('state') != 'ownership_unknown' and record.get('owner') not in ('unknown', 'draining')
                and not record.get('infrastructure_error') and not record.get('incident_unpersisted'))

    @reader_operation
    def validate_target(self, targetRef):
        if targetRef not in self.handles:
            return self.history.validate_target(targetRef)
        with self.lock:
            # Authority only: exact execution/generation, live owner (or the ended session's
            # archived read-only authority), no leaf/path freeze. Refine's frozen history is
            # validated by its own context read and pinned path.
            kind, (execution, generation) = self._get_target(targetRef)
            archived = kind == 'archive'
            state = self._authority_state(execution, generation, archived)
            idx = self._index_live(execution)
            return envelope(targetRef=targetRef, fileEpoch=idx.epoch, indexRevision=idx.revision,
                            executionId=execution, generation=generation, status='valid',
                            authority=self._authority(archived), archived=archived,
                            lifecycle=self._lifecycle(state),
                            capabilities=self._capabilities(state))

    @reader_operation
    def context(self, targetRef, targetRevision, budgetBytes=50 * 1024):
        if targetRef not in self.handles:
            return self.history.context(targetRef, targetRevision, budgetBytes)
        if type(budgetBytes) is not int or not 5 * 1024 <= budgetBytes <= 400 * 1024 or type(targetRevision) is not int or not 0 <= targetRevision <= 2**53 - 1:
            raise ReaderError(400, 'schema', 'invalid context revision/budget')
        with self.lock:
            kind, (execution, generation) = self._get_target(targetRef)
            archived = kind == 'archive'
            self._authority_state(execution, generation, archived)
            idx = self._index_live(execution)
            self._settle(idx)
            if idx.status != 'complete':
                raise ReaderError(409, 'incomplete-context', 'host context requires a complete replay')
            # Freeze this read's own main path. The provider must see exactly this
            # history: growth beyond it stays out, and content changing inside it while
            # reading refuses rather than publishing text no longer reproducible.
            rows = [r for r in idx.rows if r['scope'] == 'main']
            boundary, revision = len(rows), idx.revision
            blocks, users, exclusions, cache = [], 0, [], {}
            # A replay diagnostic (an unknown block, an overlapping stream, a skipped event)
            # excludes the rows its frame touched and is listed, never the whole conversation.
            damaged = {d['cursor']: d['status'] for d in idx.diagnostics if d['status'] != RESULT_RECEIPT_DIAGNOSTIC}
            touched = set()
            for row in reversed(rows):
                hit = next((damaged[c] for c in self._row_frames(row) if c in damaged), None) if damaged else None
                if hit is not None:
                    touched.update(c for c in self._row_frames(row) if c in damaged)
                    exclusions.append({'uuid': row['uuid'], 'reason': 'replay diagnostic: ' + str(hit)[:160]})
                    continue
                if not row['genuine'] or row['status'] != 'stored':
                    exclusions.append({'uuid': row['uuid'], 'reason': 'partial/internal/recovery/tool/unknown'})
                    continue
                if row['prose_bytes'] > BODY_LIMIT:
                    exclusions.append({'uuid': row['uuid'], 'reason': 'body-limit'})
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
            # Diagnostics no context row carries (an event skipped whole) are listed first.
            exclusions[:0] = [{'uuid': None, 'reason': 'replay diagnostic, not in context: ' + str(status)[:160]}
                              for cursor, status in damaged.items() if cursor not in touched][:20]
            self._authority_state(execution, generation, archived)
            if any(r['body_changed'] > revision for r in rows):
                raise ReaderError(409, 'changed-context', 'frozen host prose changed; reselect')
            result = '\n\n---\n\n'.join(reversed(blocks))
            leaf = self._ref('leaf', (execution, idx.epoch, 'main', boundary, revision))
            return envelope(targetRef=targetRef, targetRevision=targetRevision, storeRef=self.store_ref,
                sessionRef=self._ref('session', (execution, generation)), scopeRef=self._ref('scope', (execution, generation, 'main')),
                leafRef=leaf, fileEpoch=idx.epoch, leafUuid=canonical_leaf(rows),
                indexRevision=idx.revision, executionId=execution, generation=generation, source='host',
                authority=self._authority(archived), archived=archived,
                contextIdentity=self._ref('context', (execution, generation, idx.epoch, boundary, revision)),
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
                text, root = self._validated_raw(call['frame'], call.get('frame_hash', row['frame_hash']), cache)
                block = root.members()['message'].members()['content'].children[call.get('source_block', call['block'])].members()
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
                liveState=self._live_state(state), time=row.get('time'),
                provenance='host-durable-feed', outputProvenance='native model-facing tool_result; diagnostic payload is not output')

    def artifact(self, artifactRef, callRef, fileEpoch):
        if callRef in self.handles:
            raise ReaderError(404, 'missing', 'host offload stub is the recorded result; no verified artifact reference')
        return self.history.artifact(artifactRef, callRef, fileEpoch)


def canonical_leaf(rows):
    from claude_reader import UUID
    uid = rows[-1]['uuid'] if rows else None
    return uid if isinstance(uid, str) and UUID.fullmatch(uid) else None
