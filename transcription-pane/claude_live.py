"""Stateless Claude and Neon conversation and Manager authority for the App.

Every answer here is read at the moment of the request from the one owner of each fact: Room's
recorded session row (``Room.session``: generation, process, close request, transcript path),
the Claude host's control acts, the engine readers' conversation bodies (``agy_records`` for
Neon), and native Claude JSONL through ``claude_reader``. Nothing is kept between requests: no
follower, Hub snapshot, card map, per-session host state read, RAM status cache, retry loop,
sleep, wall-clock deadline or filesystem guess lives here. A host call ends by its own answer or
a transport error; a missing fact raises loudly by name.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import secrets
import struct
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from dataclasses import dataclass, field
from functools import wraps
from pathlib import Path

import conversation_rows
import item_keys

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from claude_headless.client import HostNotSent, connect_host_socket  # noqa: E402
from claude_headless.errors import (EVENT_NOT_RETAINED, EXECUTION_NOT_FOUND, INVALID_LIST_CURSOR,  # noqa: E402
                                    OPERATION_FAILED, RAW_UNAVAILABLE, READER_UNAVAILABLE,
                                    decode_error, error_code, error_dict)
from claude_headless.host import SOCKET_PATH  # noqa: E402  (the host's one socket path; never composed here)
from session_display import host_row_fields  # noqa: E402,F401  (re-exported for history_archive.py)

from claude_reader import (BODY_LIMIT, PAGE_LIMIT, PAGE_EVENTS, HANDLE_LIMIT, UUID,  # noqa: E402
                           ReaderError, envelope, HistoryBlocks, check_history_mode,
                           check_from_seq, project_host_waits, project_row_wake)

# P2 rev 2.6 A5: callers take these host refusal codes as final — never treat as a gap or retry.
FINAL_REFUSAL_CODES = frozenset(('account_mismatch', 'account_unknown', 'neon_gate_closed'))


# ------------------------------------------------------------------ Room, read directly per request
# Every helper below opens its own read-only Store for exactly one request and closes it in the
# same call: there is no process-wide reader, no cached row and no second copy of a fact. A test
# injects its own reader through ``ClaudeFacade(room=...)``.

def _uuid_text(value):
    """A canonical lowercase UUID string, or False: a request-id validator, never an identity guess."""
    return isinstance(value, str) and UUID.fullmatch(value) is not None


def room_session(session_id):
    """One Room session envelope from one read-only store for exactly this request.

    Returns ``Room.session``'s own answer unchanged: ``{'ok': True, 'data': {...}}`` or
    ``{'ok': False, 'code': ..., 'message': ...}``. The store this call opened is closed before
    it returns; an unreadable store is a loud 503 by name.
    """
    from engine.room import Room
    from engine.store import Store, StoreError
    try:
        store = Store.reader()
    except StoreError as error:
        raise ReaderError(503, 'read-failure', f'the engine store could not open: {error}') from error
    try:
        return Room.over(store).session(session_id)
    except StoreError as error:
        raise ReaderError(503, 'read-failure', f'the engine store could not answer: {error}') from error
    finally:
        store.close()


def room_open_managers():
    """Room's unclosed Manager rows (``items``) for this request, from one store it closes itself."""
    from engine.room import Room
    from engine.store import Store, StoreError
    try:
        store = Store.reader()
    except StoreError as error:
        raise ReaderError(503, 'read-failure', f'the engine store could not open: {error}') from error
    try:
        answer = Room.over(store).open_sessions(role='manager', live=False)
    except StoreError as error:
        raise ReaderError(503, 'read-failure', f'the engine store could not answer: {error}') from error
    finally:
        store.close()
    if not answer.get('ok'):
        raise ReaderError(503, 'read-failure',
                          f"Room.open_sessions(role='manager') answered {answer.get('code') or 'no envelope'}")
    items = answer.get('items')
    if not isinstance(items, list):
        raise ReaderError(503, 'read-failure', 'Room.open_sessions(role=\'manager\') returned no items list')
    return items


# ------------------------------------------------------------------ host IPC
class PaneHostClient:
    """Read-only IPC on fresh sockets; a call ends by the host's own answer or a transport error.

    There is no observer budget: the request's own connection is the only lifetime, and a host
    that never answers keeps the connection open rather than being cancelled by a guess. Only
    the transport's framing limit bounds a reply.
    """

    METHODS = frozenset(('list', 'session', 'state', 'raw', 'raw_frames', 'receipt',
                         'control_receipt', 'health', 'program_activity', 'changes', 'antigravity'))

    def __init__(self, socket_path=None):
        self.socket_path = socket_path

    def _path(self):
        return self.socket_path or str(SOCKET_PATH)

    def call(self, method, **params):
        if method not in self.METHODS:
            raise ValueError('read-only pane host client')
        data = json.dumps({'method': method, 'params': params, 'caller': 'app'}).encode()  # P1 §5.1's label
        connection, _ = connect_host_socket(self._path())
        with connection:
            connection.sendall(struct.pack('!Q', len(data)) + data)

            def exact(length):
                body = bytearray()
                while len(body) < length:
                    chunk = connection.recv(min(65536, length - len(body)))
                    if not chunk:
                        raise ConnectionResetError('host reader disconnected')
                    body.extend(chunk)
                return body

            size = struct.unpack('!Q', exact(8))[0]
            if size > 64 * 1024 * 1024:
                raise ReaderError(413, 'response-limit', 'host IPC response exceeds transport limit')
            reply = json.loads(exact(size))
            if not isinstance(reply, dict) or type(reply.get('ok')) is not bool:
                raise ReaderError(502, 'read-failure', 'invalid host envelope')
            if not reply['ok']:
                decoded = decode_error(reply)
                if decoded is None:
                    raise ReaderError(502, 'read-failure', 'invalid host error envelope')
                err_obj, legacy_type = decoded
                message = err_obj['message'] or 'host read refused'
                if err_obj['code'] in FINAL_REFUSAL_CODES:
                    raise ReaderError(409, 'refused', message, error=err_obj)
                if err_obj['code'] == READER_UNAVAILABLE:
                    # The host is up but its Reader is gone or full, and nothing ran (contract §6).
                    raise HostGap(502, 'read-failure', f'Claude host reader not answering: {message}',
                                  error=err_obj)
                if err_obj['code'] == EVENT_NOT_RETAINED:
                    raise ReaderError(409, 'stale-epoch', message, error=err_obj)
                if err_obj['code'] == RAW_UNAVAILABLE:
                    raise ReaderError(502, 'read-failure', message, error=err_obj)
                if err_obj['code'] == EXECUTION_NOT_FOUND:
                    raise ReaderError(404, 'missing', message, error=err_obj)
                if (legacy_type in ('ValueError', 'RuntimeError', 'QuestionRefused', 'SendBusy', 'LaunchRefused')
                        or (legacy_type is None and err_obj['code'] != OPERATION_FAILED)):
                    raise ReaderError(409, 'refused', message, error=err_obj)
                status = 'gap' if err_obj['code'] == INVALID_LIST_CURSOR or 'cursor' in message or 'gap' in message else 'read-failure'
                raise ReaderError(409 if status == 'gap' else 502, status, message, error=err_obj)
            return reply['result']


# @beacon[
#   id=opc-pane@PaneManagerClient,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Local control transport for the host's own acts: begin_control, settings readback and Antigravity operations; a failed connect is HostNotSent and is reported not-sent, never retried here.,
# ]
class PaneManagerClient(PaneHostClient):
    METHODS = frozenset(('health', 'begin_control', 'get_settings', 'antigravity'))


class HostGap(ReaderError):
    """Nothing of this step reached the host: the App reports it not-sent and never retries on its own."""


class HistoryRequestGone(Exception):
    """The HTTP viewer disappeared before observation started; no native work is involved."""


@dataclass
class _SharedHistoryRead:
    future: Future = field(default_factory=Future)
    checks: list = field(default_factory=list)


class _OperationState(threading.local):
    """One thread's nested operation; no observer can reset another's state."""
    def __init__(self):
        self.read_depth = 0
        self.start_check = None
        self.last_host_ms = None


def _operation_field(name):
    return property(lambda self: getattr(self._operation, name),
                    lambda self, value: setattr(self._operation, name, value))


# @beacon[
#   id=opc-pane@reader_operation,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Share the existing per-thread operation owner across nested native-history or control operations on their existing independent lanes; no deadline, no retry and no host-row publication remains.,
# ]
def reader_operation(fn=None, *, lane='history'):
    """Observe on the existing lane, without coupling native history to a host conversation store."""
    if fn is None:
        return lambda operation: reader_operation(operation, lane=lane)

    @wraps(fn)
    def bounded(self, *args, **kwargs):
        lock = self.history_lock if lane == 'history' else self.control_lock if lane == 'control' else nullcontext()
        with lock:
            depth = self._read_depth
            if depth == 0 and lane != 'control':
                check = self._operation.start_check
                if check is not None and not check():
                    raise HistoryRequestGone()
            self._read_depth = depth + 1
            if depth == 0:
                self._operation.last_host_ms = None
            try:
                return fn(self, *args, **kwargs)
            finally:
                self._read_depth = depth
    return bounded


# @beacon[
#   id=opc-pane@control_operation,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Manager authority and commands serialize on their own reentrant control lane; the one operation wrapper supplies thread-local nesting without ever waiting for the history lane.,
# ]
def control_operation(fn):
    """Use the existing operation owner, but never a history reader's lock."""
    return reader_operation(fn, lane='control')


# @beacon[
#   id=opc-pane@shared_history_read,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Only identical in-flight events addresses share one read; OpenCode and History events use this same coalescer, not a second scheduler. One leader runs, every caller gets its own answer or the same failure, and a departed leader keeps going for a live waiter. Nothing is cached after completion.,
# ]
def shared_history_read(fn):
    """Coalesce before the history lock; never hold maps while waiting or copying a page."""
    signature = inspect.signature(fn)

    @wraps(fn)
    def shared(self, *args, **kwargs):
        if self._read_depth:
            return fn(self, *args, **kwargs)
        bound = signature.bind(self, *args, **kwargs)
        bound.apply_defaults()
        key = (fn.__name__, tuple((name, value) for name, value in bound.arguments.items() if name != 'self'))
        check = self._operation.start_check
        with self.maps_lock:
            entry = self._shared_reads.get(key)
            leader = entry is None
            if leader:
                entry = self._shared_reads[key] = _SharedHistoryRead()
            entry.checks.append(check)
        if not leader:
            value = entry.future.result()
            if check is not None and not check():
                raise HistoryRequestGone()
            return deepcopy(value)

        def any_observer():
            # A departed leader must not discard the same page a live waiter still requested.
            with self.maps_lock:
                checks = tuple(entry.checks)
            return any(current is None or current() for current in checks)

        self._operation.start_check = any_observer
        try:
            value = fn(self, *args, **kwargs)
            entry.future.set_result(deepcopy(value))
            return value
        except BaseException as error:
            entry.future.set_exception(error)
            raise
        finally:
            self._operation.start_check = check
            with self.maps_lock:
                self._shared_reads.pop(key, None)

    return shared


def _resume_session():
    """U2-P5's one admitted resume act (Wave 18 Unit 2's ``oc_seat.resume_session``).

    It is the only resume path for the App: it admits attested ``app:oc-manager-app`` under Dan
    door 1 or 2 (I-13 act ``"resume"``), dispatches by the recorded engine, and writes the new
    generation. It is absent from this base, so the import fails loudly by name rather than a
    substitute path being invented.
    """
    from oc_seat import resume_session
    return resume_session


def _agy_epoch(state, total):
    """A deterministic validator for one Neon read: the recorded path and the row count it read.

    It is the read's own witness, not a file-system guess: a growing transcript changes it, and a
    cursor bound to it refuses a different extent.
    """
    path = state.get('transcript_path')
    return 'agyrec_' + hashlib.sha256(f'{path}@{total}'.encode('utf-8')).hexdigest()[:32]


# @beacon[
#   id=opc-pane@ClaudeFacade,
#   slice_labels=opc-pane,opc-manager,
#   kind=ast,
#   comment=Stateless Claude and Neon conversation authority: Room.session gives the recorded row (generation, process, close request, transcript path, context fields) on every request, the host accepts the control acts, and Claude native JSONL and agy_records give conversation bodies. No follower, card map, per-session host state read, status cache, deadline or retry survives.,
# ]
class ClaudeFacade:
    _read_depth = _operation_field('read_depth')

    def __init__(self, history, host_client=None, *, command_client=None, names=None,
                 room=None, open_managers=None, resume=None, clock=time.time):
        self.history = self.reader = history
        self._operation = _OperationState()
        # Room's own session envelope reader; the default reads the engine store for this request.
        self.room = room if room is not None else room_session
        self.open_managers = open_managers if open_managers is not None else room_open_managers
        # U2-P5's one admitted resume act (Wave 18 Unit 2); injectable so its call is testable
        # without the producer, and loud by name when it is absent.
        self.resume = resume if resume is not None else (lambda *args, **kwargs: _resume_session()(*args, **kwargs))
        # Display-only names chosen at New Manager launch (claude_launch.SessionNames), or None.
        self.names = names
        self.client = host_client or PaneHostClient()
        self.command_client = command_client or host_client or PaneManagerClient()
        self.clock = clock
        # Lock order: control -> history (native validate_target only) -> maps.
        self.history_lock = history.lock
        self.control_lock, self.maps_lock = threading.RLock(), threading.RLock()
        self.lock = self.control_lock  # the Send/target lane, not history
        self.handles, self.reverse = OrderedDict(), {}
        self.evictable_handles = OrderedDict()
        self.store_ref = secrets.token_urlsafe(24)
        self._shared_reads = {}

    def __getattr__(self, name):
        # The original history inspection seams remain reachable through the history reader.
        return getattr(self.history, name)

    @contextmanager
    def history_request(self, start_check):
        """Bind the handler's connected-viewer check to this thread, never to controls."""
        previous = self._operation.start_check
        self._operation.start_check = start_check
        try:
            yield
        finally:
            self._operation.start_check = previous

    # ---- opaque response references (identity vocabulary, never a store of facts)

    def _ref(self, kind, identity):
        with self.maps_lock:
            key = (kind, identity)
            ref = self.reverse.get(key)
            if ref not in self.handles:
                ref = secrets.token_urlsafe(24)
                self.reverse[key] = ref
                self.handles[ref] = key
            self.handles.move_to_end(ref)
            self.evictable_handles[ref] = None
            self.evictable_handles.move_to_end(ref)
            self._trim_handles()
            return ref

    def _trim_handles(self):
        """Trim handles under maps_lock; a handle is a name for an identity, never a cached fact."""
        while len(self.evictable_handles) > HANDLE_LIMIT:
            old, _ = self.evictable_handles.popitem(last=False)
            key = self.handles.pop(old, None)
            if key is not None and self.reverse.get(key) == old:
                self.reverse.pop(key)

    def _has_live(self, ref):
        with self.maps_lock:
            return ref in self.handles

    def _get_live(self, ref, kind):
        with self.maps_lock:
            value = self.handles.get(ref)
            if value is None:
                raise ReaderError(409, 'stale', 'host handle expired; reselect')
            if value[0] != kind:
                raise ReaderError(400, 'schema', 'wrong host handle kind')
            self.handles.move_to_end(ref)
            if ref in self.evictable_handles:
                self.evictable_handles.move_to_end(ref)
            return value[1]

    def _get_target(self, ref):
        """Resolve a session-authority ref: a live target or an ended session's archived authority."""
        with self.maps_lock:
            value = self.handles.get(ref)
            if value is None:
                raise ReaderError(409, 'stale', 'host handle expired; reselect')
            if value[0] not in ('target', 'archive'):
                raise ReaderError(400, 'schema', 'wrong host handle kind')
            self.handles.move_to_end(ref)
            if ref in self.evictable_handles:
                self.evictable_handles.move_to_end(ref)
            return value[0], value[1]

    # ---- Room's recorded row, read per request

    def _record(self, execution):
        """One Room session row, or a loud refusal naming what Room answered."""
        answer = self.room(execution)
        if not isinstance(answer, dict) or answer.get('ok') is not True:
            code = answer.get('code') if isinstance(answer, dict) else None
            message = answer.get('message') if isinstance(answer, dict) else None
            if code == 'not_found':
                raise ReaderError(404, 'no-session-row', f'no session row for {execution!r}')
            raise ReaderError(503, 'read-failure',
                              f'Room.session({execution!r}) answered {code or "no envelope"}'
                              + (f': {message}' if isinstance(message, str) and message else ''))
        data = answer.get('data')
        if not isinstance(data, dict):
            raise ReaderError(503, 'read-failure', f'Room.session({execution!r}) returned no session data')
        return dict(data)

    def _state(self, execution, generation):
        """Room's recorded row for exactly this generation, else ``stale_generation``.

        Room is the one owner of the row (generation, process, close request, transcript path);
        the host owns only its acts. There is no per-session host state read: the host implements
        no such verb, and a second reader of the same question is exactly what the architecture
        forbids."""
        row = self._record(execution)
        current = row.get('generation')
        if type(current) is not int or current != generation:
            raise ReaderError(409, 'stale-generation', 'generation changed; reselect before acting')
        state = dict(row)
        state['execution_id'] = execution
        state['generation'] = current
        state['engine'] = row.get('engine')
        state['role'] = row.get('role')
        state['process'] = row.get('process')
        state['transcript_path'] = row.get('transcript_path')
        return state

    def _authority_state(self, execution, generation, archived=False):
        """State behind a target: live authority needs a live owner; archived authority is read-only.

        Neither path needs a host answer: Room's recorded row and its transcript path are the whole
        authority, so a live target is checked against the recorded process and an archived target
        (Refine revalidation, a frozen pin) stays readable when no host runs."""
        state = self._state(execution, generation)
        if not archived and self._terminal(state):
            raise ReaderError(409, 'exit', self._ended_message(state))
        return state

    def _authority(self, archived):
        return 'archived' if archived else 'live'

    # ---- capabilities and lifecycle, from recorded facts

    @staticmethod
    def _terminal(record):
        """Ended, from Room's recorded facts: a close request, or a process read of gone."""
        if not isinstance(record, dict):
            return False
        return record.get('close_requested_at') is not None or record.get('process') == 'gone'

    @classmethod
    def _capabilities(cls, record):
        """What this recorded row permits right now, one rule per capability.

        ``controls`` needs a live Claude/Neon process and no close request; ``reconnect`` is the
        locked App rule (a Manager, engine claude or antigravity, not close-requested, process
        gone); ``history`` and ``context`` need a recorded transcript path; ``subagents`` and
        ``inspect`` are Claude-only surfaces."""
        engine = record.get('engine')
        process = record.get('process')
        closed = record.get('close_requested_at') is not None
        alive = process == 'alive' and not closed
        manager = record.get('role') == 'Manager'
        transcript = bool(record.get('transcript_path'))
        return {'history': transcript,
                'live': process in ('alive', 'gone'),
                'context': transcript,
                'inspect': engine == 'claude',
                'nativeInput': bool(manager and alive),
                'controls': bool(engine in ('claude', 'antigravity') and alive),
                'subagents': engine == 'claude',
                'reconnect': bool(manager and engine in ('claude', 'antigravity') and not closed
                                  and process == 'gone')}

    @classmethod
    def _lifecycle_word(cls, record):
        """The display word beside Room's recorded facts: live / pending / sleeping / ended."""
        process = record.get('process')
        closed = record.get('close_requested_at') is not None
        if process == 'alive':
            return 'pending' if closed else 'live'
        if process == 'gone':
            # A Manager that ended without a close request is asleep: Send reconnects it.
            return 'sleeping' if record.get('role') == 'Manager' and not closed else 'ended'
        return 'pending'

    @classmethod
    def _reconnect_blockers(cls, record):
        """The locked App rule for Reconnect, as plain words ([] = it may reconnect)."""
        if record.get('role') != 'Manager':
            return ['only a registered Manager conversation is reconnected by the App.']
        if record.get('engine') not in ('claude', 'antigravity'):
            return ['this engine has no App reconnect act.']
        if record.get('close_requested_at') is not None:
            return ['it is closed; start a fresh Manager with New Manager.']
        if record.get('process') == 'alive':
            return ['it is still alive; reconnect is for a conversation whose process is gone.']
        if record.get('process') != 'gone':
            return ['its process is not known to be gone; reconnect withheld.']
        return []

    @classmethod
    def _reconnectable(cls, record):
        return not cls._reconnect_blockers(record)

    def _successor_for(self, state):
        """The newest live Manager in this workspace, from Room's open managers (display only)."""
        if state.get('role') != 'Manager':
            return None, True
        rows = [row for row in self.open_managers()
                if isinstance(row, dict) and row.get('id') != state.get('execution_id')
                and row.get('process') == 'alive' and row.get('close_requested_at') is None
                and (state.get('engine') == 'antigravity' or row.get('cwd') == state.get('cwd'))]
        if not rows:
            return None, True
        best = max(rows, key=lambda row: row.get('started_at') if type(row.get('started_at')) in (int, float) else 0)
        execution, generation = best.get('id'), best.get('generation')
        title = self._recorded_title(best, execution)
        return {'executionId': execution, 'generation': generation,
                'uuid': self._recorded_native(best),
                'title': title, 'name': title,
                'cwd': best.get('cwd'),
                'sessionRef': self._ref('session', (execution, generation)),
                'source': 'host', 'role': 'Manager', 'state': 'ready', 'lifecycle': 'live',
                'capabilities': self._capabilities(best),
                'targetRef': self._ref('target', (execution, generation)),
                'scopes': [{'label': 'main', 'scopeRef': self._ref('scope', (execution, generation, 'main'))}]}, True

    @staticmethod
    def _recorded_native(record):
        """The session's own recorded native identity (the row's native_uuid or engine_session_id)."""
        for key in ('native_uuid', 'engine_session_id'):
            value = record.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    def _recorded_title(self, state, execution):
        """The chosen display name for this exact session id, else its recorded label or its id (display only)."""
        if self.names is not None:
            name = self.names.get(execution)
            if name:
                return name
        label = state.get('label') if isinstance(state, dict) else None
        if isinstance(label, str) and label.strip() and len(label.encode()) <= 4096:
            return label.strip()
        return execution

    def _ended_message(self, state):
        if self._lifecycle_word(state) not in ('ended', 'sleeping'):
            return 'host session exited or ownership is unknown; reselect'
        successor, _known = self._successor_for(state)
        replacement = ('The live Manager is ' + successor['title'] + '.' if successor else
                       'No live Manager in this workspace is ready yet; the list reads Room on every refresh.')
        if self._lifecycle_word(state) == 'sleeping':
            return 'This Manager is sleeping (reconnects on Send). ' + replacement
        return 'This Manager has ended. ' + replacement + ' Send to it reconnects the conversation.'

    # ---- host reads

    def _call(self, method, **params):
        try:
            started = time.monotonic()
            value = self._client_call(self.client, method, **params)
            self._operation.last_host_ms = (time.monotonic() - started) * 1000
            return value
        except ReaderError as error:
            code = error_code(error)
            if code == EVENT_NOT_RETAINED and (error.code != 409 or error.status != 'stale-epoch'):
                raise ReaderError(409, 'stale-epoch', str(error) or 'event not retained; reselect',
                                  error=error_dict(error)) from error
            if code == RAW_UNAVAILABLE and (error.code != 502 or error.status != 'read-failure'):
                raise ReaderError(502, 'read-failure', str(error) or 'Required raw data is unavailable.',
                                  error=error_dict(error)) from error
            raise
        except (HostNotSent, ConnectionError) as error:
            raise HostGap(502, 'read-failure', 'Claude host not answering; retained history is independent') from error
        except (OSError, RuntimeError, ValueError, AttributeError) as error:
            code = error_code(error)
            err_obj = error_dict(error)
            if code == EVENT_NOT_RETAINED:
                raise ReaderError(409, 'stale-epoch', str(error) or 'event not retained; reselect',
                                  error=err_obj) from error
            if code == RAW_UNAVAILABLE:
                raise ReaderError(502, 'read-failure', str(error) or 'Required raw data is unavailable.',
                                  error=err_obj) from error
            raise ReaderError(502, 'read-failure', 'the App could not read the Claude host response') from error

    @staticmethod
    def _client_call(client, method, **params):
        """Call the client's own ``call`` without passing any observer budget."""
        return client.call(method, **params)

    def _attach_names(self, value):
        """Copy the chosen display name onto a record as `label` (display only, never identity)."""
        if self.names is None:
            return value
        names = self.names.all()
        for record in (value if isinstance(value, list) else [value]):
            if isinstance(record, dict) and not record.get('label') and names.get(record.get('native_uuid')):
                record['label'] = names[record['native_uuid']]
        return value

    # ---- live state projection (host facts, with recorded Room facts beside them)

    def _live_state(self, record):
        # Observations, not guessed busy/idle. Reserve the activity evidence first; task
        # summaries keep bounded background tool inputs/start times, never expose prompts or
        # turn a dict registry into a detail-limit stub.
        record = dict(record)
        keys = ('backend', 'state', 'primary_turn_open', 'pending_message_uuids', 'background_tasks',
                'owner', 'initialized', 'ready', 'durability', 'native_session_id', 'own_turn', 'phase',
                'turn_live', 'settled', 'process_kept', 'projected', 'process', 'turn', 'shows',
                'idle_since', 'tokens', 'context_tokens', 'context_window', 'context_at',
                'fully_idle', 'wake_pending', 'active_response', 'terminal_error', 'reasons', 'choices',
                'native_retry_active', 'last_retry', 'background_unsettled', 'pending_recovery',
                'pending_escalations', 'silence', 'silence_observation', 'last_activity_at',
                'protocol_attention', 'infrastructure_error', 'incident_unpersisted',
                'setting_control_pending', 'settings_mismatch', 'controls_effective',
                'settings_unverified', 'settings_unverified_disclosure',
                'actual_model', 'actual_effort', 'model', 'effort', 'exit_code', 'stdout_eof',
                'setting_control_state', 'setting_control_block_reason', 'setting_control_disclosure',
                'setting_control_request_id', 'close_reason', 'settled_age_seconds',
                'collected_settled_age_seconds', 'native_session_state', 'native_state_required',
                'native_queued_turns', 'pending_native_requests', 'collection_threshold_seconds',
                'quota_halt', 'last_quota_halt', 'wait', 'wake')
        result, used = {}, 0
        for key in keys:
            if key not in record:
                continue
            value = record[key]
            projected = key == 'background_tasks' and isinstance(value, dict)
            if projected:
                fields = ('task_id', 'run_id', 'task_type', 'status', 'description', 'tool_use_id', 'subagent_type',
                          'tool_input', 'started_at')
                value = {task_id: {field: (detail[:200] if field == 'description' and isinstance(detail, str) else detail)
                                  for field, detail in task.items() if field in fields} if isinstance(task, dict) else task
                         for task_id, task in value.items()}
                for task in value.values():
                    if not isinstance(task, dict):
                        continue
                    if 'tool_input' in task:
                        tool_input = task['tool_input']
                        if isinstance(tool_input, dict):
                            task['tool_input'] = {field: tool_input[field][:limit]
                                if isinstance(tool_input.get(field), str) else ''
                                for field, limit in (('name', None), ('command', 1024), ('description', 256))}
                        else:
                            del task['tool_input']
                    if 'started_at' in task and type(task['started_at']) not in (int, float):
                        del task['started_at']
                if len(json.dumps(value, ensure_ascii=False).encode()) > 16 * 1024:
                    value = {task_id: {field: detail for field, detail in task.items()
                                      if field in ('task_id', 'run_id', 'task_type')} if isinstance(task, dict) else task
                             for task_id, task in value.items()}
            size = len(json.dumps(value, ensure_ascii=False).encode())
            if not projected and (size > 16 * 1024 or used + size > 32 * 1024):
                result[key] = {'status': 'detail-limit', 'message': 'Host observation exceeds viewer metadata bound; not inferred.'}
            else:
                result[key] = value
                used += size
        result['activity'] = self._activity(record)
        wake = project_row_wake(result) or project_row_wake(record)
        if wake is not None:
            result['wake'] = wake
        elif 'wake' in result:
            result.pop('wake', None)
        if not isinstance(result.get('wait'), (dict, list)):
            waits = project_host_waits(result, wake=wake)
            if waits:
                result['wait'] = waits
            elif 'wait' in result:
                result.pop('wait', None)
        return result

    @staticmethod
    def _activity(record, idx=None):
        states = ('idle', 'thinking', 'writing', 'tool', 'retrying', 'permission', 'unknown')
        activity = {'state': 'unknown', 'thinkingTokens': None, 'tool': None,
                    'attempt': None, 'lastEventAt': None}
        if record.get('engine') == 'antigravity':
            if record.get('owner') == 'owned' and record.get('state') == 'ready':
                if (record.get('own_turn') == 'running' or record.get('active_response')
                        or record.get('phase') == 'running'):
                    activity['state'] = 'writing'
                elif (record.get('own_turn') == 'idle' and not record.get('pending_message_uuids')
                        and not record.get('wake_pending')):
                    activity['state'] = 'idle'
            stamp = record.get('last_activity_at') or record.get('recency') or record.get('updated_at')
            if type(stamp) in (int, float) and math.isfinite(stamp):
                activity['lastEventAt'] = stamp
            return activity
        observed = record.get('activity')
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
        if (not isinstance(record.get('activity'), dict) and activity['state'] == 'unknown' and
                record.get('state') == 'ready' and record.get('initialized') is True and
                record.get('owner') in ('host', 'owned') and record.get('pending_message_uuids') == [] and
                record.get('setting_control_state') == 'applied' and
                not any(record.get(k) for k in ('setting_control_pending', 'settings_mismatch',
                    'native_retry_active', 'background_unsettled', 'pending_recovery',
                    'pending_escalations', 'protocol_attention', 'infrastructure_error', 'incident_unpersisted'))):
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

    # ---- conversation addresses

    def live_address(self, session_id, agent=None):
        """(sessionRef, scopeRef) for one exact recorded session id (cc-… or agy-…).

        The row's own recorded engine decides where its content lives; a row without a recorded
        generation, transcript or native identity answers None rather than a guessed address."""
        answer = self.room(session_id)
        if not isinstance(answer, dict) or answer.get('ok') is not True:
            return None
        row = answer.get('data') or {}
        generation = row.get('generation')
        if type(generation) is not int:
            return None
        if row.get('engine') == 'antigravity':
            if agent is not None or not isinstance(row.get('transcript_path'), str):
                return None
            return [self._ref('session', (session_id, generation)),
                    self._ref('scope', (session_id, generation, 'main'))]
        if row.get('engine') == 'claude':
            if (agent is not None or not isinstance(row.get('transcript_path'), str)
                    or not row['transcript_path'].strip()
                    or not isinstance(self._recorded_native(row), str)):
                return None
            return [self._ref('session', (session_id, generation)),
                    self._ref('scope', (session_id, generation, 'main'))]
        return None

    # ---- native Claude and Neon conversation pages

    # @beacon[
    #   id=opc-pane@ClaudeFacade.events,
    #   slice_labels=opc-pane,opc-host-callers,
    #   kind=ast,
    #   comment=Read Claude conversation pages only from native JSONL through ClaudeReader.events(recorded_session, ...) using Room's recorded generation, engine_session_id and transcript_path (zero retired live_address or sessionRef/scopeRef pass-through); Neon pages come from agy_records at the recorded transcript path.,
    # ]
    @shared_history_read
    @reader_operation
    def events(self, *, sessionRef=None, scopeRef=None, leafRef=None, fileEpoch=None,
               targetRef=None, cursor=None, fromSeq=None):
        """Native Claude content and Room's control authority are independent sources."""
        if targetRef is None and (sessionRef is None or scopeRef is None):
            raise ReaderError(400, 'schema', 'sessionRef and scopeRef, or targetRef, are required')
        check_from_seq(fromSeq, targetRef, leafRef, cursor)
        addressed_to_target = bool(targetRef)
        if targetRef:
            if sessionRef or scopeRef:
                raise ReaderError(400, 'schema', 'mixed addressing forms')
            kind, (execution, generation) = self._get_target(targetRef)
            archived, scope = kind == 'archive', 'main'
        else:
            execution, generation = self._get_live(sessionRef, 'session')
            ex, gen, scope = self._get_live(scopeRef, 'scope')
            if (ex, gen) != (execution, generation):
                raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
            row = self._record(execution)
            archived = self._terminal(row)
            targetRef = self._ref('archive' if archived else 'target', (execution, generation))
        state = self._authority_state(execution, generation, archived)
        if state.get('engine') == 'antigravity':
            return self._agy_events(execution=execution, generation=generation, scope=scope,
                state=state, targetRef=targetRef, archived=archived, leafRef=leafRef, fileEpoch=fileEpoch,
                cursor=cursor, fromSeq=fromSeq)
        native = self._recorded_native(state)
        transcript_path = state.get('transcript_path')
        if not isinstance(native, str) or not isinstance(transcript_path, str) or not transcript_path.strip():
            return envelope(**{**self._target_fields(targetRef, execution, generation, state, archived),
                'events': [], 'branches': [], 'traces': [], 'diagnostics': [],
                'status': 'no-transcript-yet', 'hasMore': False, 'nextCursor': None, 'deltaCursor': None,
                'leafRef': None, 'fileEpoch': None, 'indexRevision': 0,
                'rowSource': 'native-transcript', 'sourceComplete': False})
        recorded = {
            'id': execution,
            'engine_session_id': native,
            'transcript_path': transcript_path,
            'copy': 'live',
        }
        page = self.reader.events(recorded, scope=scope, cursor=cursor, from_seq=fromSeq,
                                  leaf=leafRef, settle=addressed_to_target)
        if fileEpoch is not None and page.get('fileEpoch') != fileEpoch:
            raise ReaderError(409, 'stale-epoch', 'file epoch changed; reselect')
        native_target = page.get('targetRef')
        fields = self._target_fields(targetRef, execution, generation, state, archived)
        result = {**page, **fields, 'nativeTargetRef': native_target, 'rowSource': 'native-transcript',
                  'sourceComplete': page.get('status') in ('complete', 'incomplete-tail'),
                  'contextIdentity': native_target}
        result['targetInfo'] = self.target_info(result, state)
        return result

    ACTIVITY_LIMIT = 400

    @staticmethod
    def _limit_event(row, size):
        # The one substitution is conversation_rows.limit_row: identity, scope/time/model, star,
        # receipt, runId and turnEnd all stay; only the bodies go.
        substituted = conversation_rows.limit_row(row, body_bytes=size, limit_bytes=PAGE_LIMIT)
        if len(json.dumps(substituted, ensure_ascii=False).encode()) > PAGE_LIMIT - 64 * 1024:
            result = {'status': 'response-limit', 'text': None, 'bodyBytes': size, 'limitBytes': PAGE_LIMIT,
                      'calls': [], 'thinking': [], 'thinkingStatus': 'response-limit',
                      'thinkingBlocks': substituted.get('thinkingBlocks', 0), 'source': 'host',
                      'generation': row['generation']}
            result.update({key: substituted[key] for key in (
                'recordRef', 'uuid', 'kind', 'scope', 'time', 'partial', 'textBytes', 'star',
                'receipt', 'runId', 'turnEnd', 'model', 'effort', 'isMeta',
                'rowId', 'aliases', 'semanticKind', 'prose') if key in substituted})
            return result
        return substituted

    def summary_updates(self, args, result):
        """Let the existing native handler join later tool results; native-transcript pages never do."""
        return result.get('source') == 'host' and result.get('rowSource') != 'native-transcript'

    def _agy_transcript(self, state):
        """One Neon conversation through the one Neon decoder at its recorded transcript path."""
        from agy_records import AgyReadError, CopyUnavailableError, read_conversation
        path = state.get('transcript_path')
        engine_sid = state.get('engine_session_id')
        host_sid = state.get('id')
        if not isinstance(path, str) or not path or not isinstance(engine_sid, str) or not isinstance(host_sid, str):
            raise ReaderError(409, 'copy-unavailable', 'this Neon session has no recorded transcript path')
        try:
            # The retained-original bodies Unit 3 writes beside ``run_dir`` are not built yet
            # (Wave 18 Unit 3: agy_result_codec.retained_body); ``agy_records`` reads the
            # committed transcript rows meanwhile and reports what it cannot verify.
            return read_conversation(path, engine_session_id=engine_sid, host_session_id=host_sid,
                                     retained=None, include_tool_bodies=True)
        except CopyUnavailableError as error:
            raise ReaderError(404, 'copy-unavailable', str(error)) from error
        except AgyReadError as error:
            raise ReaderError(502, 'read-failed', str(error)) from error

    def _result_frame(self, text, native_session_id):
        """Unit 3's one retained-result frame codec, or a loud absence by name."""
        try:
            from claude_headless.agy_result_codec import result_frame
        except ImportError:
            raise ReaderError(503, 'unavailable',
                              'claude_headless.agy_result_codec is not installed (Wave 18 Unit 3 3l); '
                              'the retained-result frame cannot be identified') from None
        return result_frame(text, native_session_id)

    # @beacon[
    #   id=opc-manager@ClaudeFacade._agy_event,
    #   slice_labels=opc-manager,opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=Adapt one agy_records row to the shared grammar: adapter calls become shared calls with agy-call refs and permanent keys through stamp_row; a positively identified injected BEGIN TOOL RESULT DATA frame gets empty text and toolResults=1; thinking and orphanResults stay empty. Never reclassifies native types.,
    # ]
    def _agy_event(self, execution, generation, epoch, row):
        """Adapt one agy_records row, preserving row identity and permanent keys."""
        raw_kind = row.get('kind')
        if raw_kind == 'meta':
            kind = 'metadata'
        elif isinstance(raw_kind, str) and raw_kind:
            kind = raw_kind
        else:
            kind = 'unknown'
        is_meta = kind == 'metadata' or raw_kind == 'meta' or row.get('isMeta') is True
        text = row.get('text') if isinstance(row.get('text'), str) else ''
        text_bytes = row.get('textBytes') if type(row.get('textBytes')) is int else len(text.encode('utf-8'))
        origin_kind = row.get('native_type') if isinstance(row.get('native_type'), str) and row.get('native_type') else None
        is_injected_frame = (
            raw_kind == 'meta' and origin_kind == 'USER_INPUT' and row.get('native_source') == 'SYSTEM_SDK'
            and self._result_frame(text, row.get('native_session_id')) is not None
        )
        if is_injected_frame:
            text, text_bytes = '', 0
        calls = []
        for call in row.get('calls') or ():
            calls.append({key: call[key] for key in ('block', 'id', 'name', 'inputBytes', 'previewData')})
            calls[-1].update(
                callRef=self._ref('agy-call', (execution, generation, epoch, row['native_session_id'],
                                              row['step_index'], row['uuid'], call['block'], call['id'])),
                outputBytes=call['outputBytes'], status=call['status'], time=row.get('time'), resultTime=None)
        event = {
            'recordRef': self._ref('record', (execution, epoch, row['uuid'])),
            'seq': row['seq'],
            'uuid': row['uuid'],
            'kind': kind,
            'scope': 'main',
            'status': 'stored',
            'text': text,
            'textBytes': text_bytes,
            'time': row.get('time'),
            'generation': row.get('generation'),
            'model': row.get('model'),
            'partial': False,
            'isMeta': is_meta,
            'calls': calls,
            'orphanResults': [],
            'thinking': [],
            'source': 'host',
            'backend': 'antigravity',
            'provenance': 'host-agy-stored',
        }
        if is_injected_frame:
            event['toolResults'] = 1
        if origin_kind:
            event['originKind'] = origin_kind
        if isinstance(row.get('native_source'), str) and row['native_source']:
            event['nativeSource'] = row['native_source']
        if isinstance(row.get('native_status'), str) and row['native_status']:
            event['nativeStatus'] = row['native_status']
        if type(row.get('step_index')) is int:
            event['stepIndex'] = row['step_index']
        item_keys.stamp_row(event, item_keys.antigravity_session(execution), row['uuid'])
        event.update(conversation_rows.make_row_record(event))
        return event

    # @beacon[
    #   id=opc-manager@ClaudeFacade._agy_events,
    #   slice_labels=opc-manager,opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=Page one complete Neon conversation decoded by agy_records at its Room-recorded path; one row is one App event, UUIDs and seq are kept, tail-open walks backward from the newest rows, cursors are bound to the read's own extent witness and continuations byte-limited. eventUpdates stay empty.,
    # ]
    def _agy_events(self, *, execution, generation, scope, state, targetRef, archived, leafRef, fileEpoch, cursor, fromSeq):
        """Page one Neon conversation from agy_records rows; authority is Room's recorded row."""
        if scope != 'main':
            raise ReaderError(400, 'schema', 'Antigravity conversations expose only the main scope')
        snapshot = self._agy_transcript(state)
        rows = [row for row in snapshot.get('rows') or () if isinstance(row, dict)]
        total = int(snapshot.get('total_rows') if type(snapshot.get('total_rows')) is int else len(rows))
        mode, start = 'forward', 0
        cursor_epoch = None
        if cursor:
            value = self._get_live(cursor, 'events')
            ex, ep, sc, gen, start, mode, _old_rev = value[:7]
            if (ex, sc, gen) != (execution, scope, generation):
                raise ReaderError(409, 'stale-epoch', 'host cursor identity changed')
            cursor_epoch = ep
        leaf_epoch, leaf_boundary = None, None
        if leafRef:
            ex, ep, sc, count, _rev = self._get_live(leafRef, 'leaf')
            if (ex, sc) != (execution, scope):
                raise ReaderError(409, 'stale-epoch', 'host leaf identity changed')
            leaf_epoch, leaf_boundary = ep, count
        epoch = _agy_epoch(state, total)
        if fileEpoch is not None and fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
        if cursor_epoch is not None and cursor_epoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host cursor epoch changed')
        if leaf_epoch is not None and (leaf_epoch != epoch or leaf_boundary > total):
            raise ReaderError(409, 'stale-epoch', 'host frozen path identity changed; reselect')
        limit_total = leaf_boundary if (leaf_boundary is not None and mode != 'delta') else total
        limit_total = max(0, min(limit_total, total))
        raw_rows = [row for row in rows if type(row.get('seq')) is int and row['seq'] < limit_total]
        raw_rows.sort(key=lambda row: row['seq'])
        events, used, end = [], 0, 0
        tail_open = fromSeq is None and not cursor and not leafRef
        if tail_open:
            window = raw_rows[-PAGE_EVENTS:] if PAGE_EVENTS > 0 else []
            end = window[0]['seq'] if window else max(0, total - PAGE_EVENTS)
            for raw in reversed(window):
                row = self._agy_event(execution, generation, epoch, raw)
                size = len(json.dumps(row, ensure_ascii=False).encode())
                if size > PAGE_LIMIT - 64 * 1024:
                    row = self._limit_event(row, size)
                    size = len(json.dumps(row).encode())
                if events and (len(events) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024):
                    break
                events.append(row)
                used += size
                end = row['seq']
            events.reverse()
            end = (events[-1]['seq'] + 1) if events else max(0, total - PAGE_EVENTS)
        else:
            req_offset = start if cursor else (fromSeq or 0)
            start = max(0, min(req_offset, limit_total))
            end = start
            for raw in raw_rows:
                if raw['seq'] < start:
                    continue
                if len(events) >= PAGE_EVENTS:
                    break
                row = self._agy_event(execution, generation, epoch, raw)
                size = len(json.dumps(row, ensure_ascii=False).encode())
                if size > PAGE_LIMIT - 64 * 1024:
                    row = self._limit_event(row, size)
                    size = len(json.dumps(row).encode())
                if events and used + size > PAGE_LIMIT - 64 * 1024:
                    break
                events.append(row)
                used += size
                end = row['seq'] + 1
        more = end < limit_total
        pinned_revision = leaf_boundary if (targetRef and leaf_boundary is not None and mode != 'delta') else total
        leaf = self._ref('leaf', (execution, epoch, scope, limit_total, pinned_revision))
        target = targetRef if targetRef else self._ref('archive' if self._terminal(state) else 'target', (execution, generation))
        result = envelope(
            backend='antigravity',
            sessionRef=self._ref('session', (execution, generation)),
            scopeRef=self._ref('scope', (execution, generation, scope)),
            leafRef=leaf,
            fileEpoch=epoch,
            targetRef=target,
            events=events,
            branches=[],
            traces=[],
            diagnostics=[],
            incidents=[],
            liveState=self._live_state(state),
            source='host',
            role=state.get('role', 'unknown'),
            executionId=execution,
            generation=generation,
            indexRevision=total,
            snapshotRevision=pinned_revision,
            status='complete',
            indexLimit=None,
            hasMore=more,
            rowSource='host',
            rowsUnreadable=False,
            rowsAhead=more,
            nextCursor=self._ref('events', (execution, epoch, scope, generation, end, 'forward', total, 0, 0)) if more else None,
            deltaCursor=self._ref('events', (execution, epoch, scope, generation, end, 'delta', total, 0, 0)),
            change='append' if mode == 'delta' else 'snapshot',
            eventUpdates=[],
            summaryUpdates=[],
            indexingContinuation=None,
        )
        result['subagentActivity'] = []
        result['subagents'] = []
        result['sourceProgress'] = {'indexedBytes': 0, 'indexedRecords': total,
                                    'sourceBytes': None, 'status': 'complete', 'kind': 'host-agy-stored'}
        if target:
            leaf_uuid = canonical_leaf(events)
            fields = self._target_fields(target, execution, generation, state, archived if targetRef else self._terminal(state))
            result['targetInfo'] = envelope(**{
                **fields,
                'backend': 'antigravity',
                'sessionRef': result['sessionRef'], 'scopeRef': result['scopeRef'], 'leafRef': leaf,
                'fileEpoch': epoch, 'leafUuid': leaf_uuid, 'status': 'complete',
                'contextIdentity': self._ref('context', (execution, generation, epoch, limit_total, pinned_revision)),
            })
        return item_keys.stamp_refs(result, 'antigravity', [result['sessionRef'], result['scopeRef']])

    @reader_operation(lane=None)
    def target_info(self, result, state=None):
        """Add Room's authority to this already-rendered native or Neon history page."""
        ref = result.get('targetRef')
        if not self._has_live(ref):
            return None
        kind, (execution, generation) = self._get_target(ref)
        archived = kind == 'archive'
        state = state if state is not None else self._authority_state(execution, generation, archived)
        fields = self._target_fields(ref, execution, generation, state, archived)
        if state.get('engine') == 'antigravity':
            epoch = result.get('fileEpoch')
            total = result.get('indexRevision') if type(result.get('indexRevision')) is int else 0
            return envelope(**{**fields, 'backend': 'antigravity',
                'sessionRef': result['sessionRef'], 'scopeRef': result['scopeRef'],
                'leafRef': result.get('leafRef'), 'fileEpoch': epoch,
                'leafUuid': canonical_leaf(result.get('events') or []), 'status': 'complete',
                'contextIdentity': self._ref('context', (execution, generation, epoch, total, total))})
        leaf = result.get('leafRef')
        if leaf is not None:
            _, leaf_uuid = self.reader._get(leaf, 'leaf')
        else:
            leaf_uuid = None
        return envelope(**{**fields,
            'backend': state.get('engine'), 'sessionRef': result.get('sessionRef'),
            'scopeRef': result.get('scopeRef'), 'leafRef': result.get('leafRef'),
            'fileEpoch': result.get('fileEpoch'), 'indexRevision': result.get('indexRevision', 0),
            'leafUuid': leaf_uuid,
            'contextIdentity': result.get('contextIdentity') or result.get('nativeTargetRef'),
            'sourceComplete': result.get('sourceComplete', True), 'status': result.get('status')})

    def _target_fields(self, ref, execution, generation, state, archived):
        """A target's session authority, from Room's recorded row alone (no history field)."""
        cwd = state.get('cwd')
        cwd = cwd if isinstance(cwd, str) and len(cwd.encode()) <= 4096 else 'unknown'
        successor, known = self._successor_for(state) if archived else (None, True)
        uid = self._recorded_native(state)
        backend = state.get('engine')
        fields = dict(targetRef=ref, storeRef=self.store_ref,
            sessionRef=self._ref('session', (execution, generation)),
            scopeRef=self._ref('scope', (execution, generation, 'main')), scope='main',
            uuid=uid, title=self._recorded_title(state, execution), cwd=cwd,
            source='host', role=state.get('role', 'unknown'), executionId=execution,
            generation=generation, state=state.get('state', 'unknown'), liveState=self._live_state(state),
            capabilities=self._capabilities(state), bindingRef=None,
            authority=self._authority(archived), archived=archived, lifecycle=self._lifecycle_word(state),
            successor=successor,
            reconnectBlocked=((self._reconnect_blockers(state) or [None])[0]
                              if state.get('role') == 'Manager' and self._terminal(state) else None),
            **({} if known else {'successorUnknown': True}))
        if backend == 'antigravity':
            fields['backend'] = 'antigravity'
        return fields

    # @beacon[
    #   id=opc-pane@ClaudeFacade.target_authority,
    #   slice_labels=opc-pane,opc-v2-toggle,
    #   kind=ast,
    #   comment=Control-lane selection authority read from Room.session per request (Claude or Neon): a targetRef keeps its kind, while sessionRef+scopeRef or an exact executionId mint the targetRef/sessionRef/scopeRef kind on demand; zero list scan and zero cached card, and Refine's separate history pin stays untouched.,
    # ]
    @control_operation
    def target_authority(self, targetRef=None, sessionRef=None, scopeRef=None, executionId=None):
        """Control-lane authority from Room's recorded row, without taking the history lock."""
        has_target = targetRef is not None
        has_session = sessionRef is not None or scopeRef is not None
        has_exec = executionId is not None
        if sum((has_target, has_session, has_exec)) > 1:
            raise ReaderError(400, 'schema', 'mixed addressing forms')
        if not (has_target or has_exec) and (sessionRef is None or scopeRef is None):
            raise ReaderError(400, 'schema', 'targetRef, executionId, or sessionRef with scopeRef, required')
        if has_exec:
            if not isinstance(executionId, str) or not executionId:
                raise ReaderError(400, 'schema', 'exact recorded session id required')
        elif not self._has_live(targetRef if targetRef is not None else sessionRef):
            raise ReaderError(409, 'history-target', 'not a host session handle; its history read validates it')
        with self.control_lock:
            if targetRef is not None:
                kind, (execution, generation) = self._get_target(targetRef)
                archived = kind == 'archive'
                state = self._authority_state(execution, generation, archived)
            elif has_exec:
                execution = executionId
                row = self._record(execution)
                generation = row.get('generation')
                if type(generation) is not int or generation < 1:
                    raise ReaderError(409, 'stale', 'registered host identity unavailable')
                archived = self._terminal(row)
                state = row if archived else self._state(execution, generation)
                targetRef = self._ref('archive' if archived else 'target', (execution, generation))
            else:
                execution, generation = self._get_live(sessionRef, 'session')
                ex, gen, scope = self._get_live(scopeRef, 'scope')
                if (ex, gen) != (execution, generation):
                    raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
                if scope != 'main':
                    raise ReaderError(400, 'schema', 'only the main conversation can be targeted')
                state = self._authority_state(execution, generation, False)
                archived = self._terminal(state)
                targetRef = self._ref('archive' if archived else 'target', (execution, generation))
            backend = state.get('engine')
            info = envelope(**{**self._target_fields(targetRef, execution, generation, state, archived),
                               'backend': backend,
                               'leafRef': None, 'fileEpoch': None, 'leafUuid': None,
                               'contextIdentity': None, 'status': 'authority'})
            return envelope(backend=backend, targetRef=targetRef, sessionRef=info['sessionRef'], scopeRef=info['scopeRef'],
                            status='authority', source='host', role=info['role'], executionId=execution,
                            generation=generation, liveState=info['liveState'], targetInfo=info)

    # ---- control acts

    def _command(self, method, **params):
        try:
            return self._client_call(self.command_client, method, **params)
        except ReaderError:
            raise
        except HostNotSent as error:
            raise HostGap(409, 'not-sent', 'the Claude host cannot be reached; nothing was sent') from error
        except (RuntimeError, ValueError) as error:
            raise ReaderError(409, 'refused', str(error), error=error_dict(error)) from error
        except (OSError, AttributeError) as error:
            raise ReaderError(502, 'uncertain', 'host reply unavailable; query the same receipt, never resend') from error

    def _manager_identity(self, targetRef, executionId, generation, *, mutation=False, action=None):
        """Room's exact Manager identity for one control act, with no cached record."""
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if not self._has_live(targetRef):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        kind, (execution, gen) = self._get_target(targetRef)
        archived = kind == 'archive'
        if execution != executionId or type(generation) is not int or generation < 1:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and generation required')
        row = self._record(execution)
        uid = self._recorded_native(row)
        if uid is None:
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions permit this operation')
        current = row.get('generation')
        if type(current) is not int or gen != generation or current != generation:
            raise ReaderError(409, 'generation', 'generation changed; reselect before mutation')
        if row.get('role') != 'Manager':
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions permit this operation')
        if mutation and archived:
            raise ReaderError(409, 'exit', self._ended_message(row))
        if mutation and (self._terminal(row) or row.get('process') != 'alive'):
            raise ReaderError(409, 'exit', 'the recorded process is not alive; controls need a live Manager')
        capabilities = self._capabilities(row)
        if mutation and action == 'control' and not capabilities['controls']:
            raise ReaderError(409, 'refused', 'native runtime controls are unavailable for this Manager; Send remains independent')
        backend = row.get('engine')
        return row, envelope(backend=backend, targetRef=targetRef, source='host', role='Manager',
            executionId=execution, generation=generation, currentGeneration=current,
            uuid=uid, capabilities=capabilities,
            authority=self._authority(archived), archived=archived, lifecycle=self._lifecycle_word(row))

    # @beacon[
    #   id=opc-pane@ClaudeFacade.manager_operation,
    #   slice_labels=opc-pane,opc-manager,opc-host-callers,
    #   kind=ast,
    #   comment=One live Manager control act on the control lane: interrupt and effort go through the Claude host's begin_control for the press's exact recorded generation (a stale one refuses), and a model change is the one admitted U2-P5 resume with --model, never an in-place set. Room.session supplies identity on every request; nothing is cached and nothing is retried.,
    # ]
    def manager_operation(self, action, targetRef, executionId, generation, *, door=None, **fields):
        """One Manager control act; the host itself is the only transport for it."""
        return self._manager_operation(action, targetRef, executionId, generation, door=door, **fields)

    @control_operation
    def _manager_operation(self, action, targetRef, executionId, generation, *, door=None, **fields):
        """Keep identity and one intent together on the control lane."""
        if action not in ('interrupt', 'apply_effort', 'resume_model'):
            raise ReaderError(400, 'schema', 'Manager control is interrupt, apply_effort or resume_model')
        state, result = self._manager_identity(targetRef, executionId, generation,
                                               mutation=action in ('interrupt', 'apply_effort'),
                                               action='control')
        is_agy = state.get('engine') == 'antigravity'
        if action == 'resume_model':
            # A model change is a new generation through U2-P5's one admitted resume, never an
            # in-place mutation of the running conversation.
            self.resume(executionId, model=fields['model'], expect_generation=generation,
                   live_replacement=False, attested_actor=True, door=door)
            row = self._record(executionId)
            return {**result, 'status': 'resumed', 'generation': row.get('generation'),
                    'liveState': self._live_state(dict(row, execution_id=executionId,
                                                       generation=row.get('generation'),
                                                       engine=row.get('engine'), role=row.get('role'),
                                                       process=row.get('process')))}
        if is_agy:
            raise ReaderError(409, 'refused',
                              'native runtime controls are not supported for Neon Managers; idle Send remains available')
        rid = fields['requestId']
        if not _uuid_text(rid):
            raise ReaderError(400, 'schema', 'canonical request UUID required')
        if action == 'interrupt':
            value = self._command('begin_control', execution_id=executionId, generation=generation,
                request_id=rid, operation='interrupt',
                authority='explicit pane Manager control', reason=fields.get('reason'), cancel_queued=True)
        else:
            value = self._command('begin_control', execution_id=executionId, generation=generation,
                request_id=rid, operation='apply_effort', authority='explicit pane Manager control',
                effort=fields['effort'])
        return {**result, 'controlReceipt': value}

    # @beacon[
    #   id=opc-pane@ClaudeFacade.reconnect,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One control intent reconnects a gone Manager through U2-P5's one admitted resume (oc_seat.resume_session with the press's expected generation, live_replacement=False, attested_actor and the verified door) only when Room records a Manager, engine claude or antigravity, no close request and process gone; zero cwd, effort, system prompt, wait, retry or substitute transport.,
    # ]
    def reconnect(self, targetRef, executionId, generation, *, door):
        """Reconnect a gone registered Manager through U2-P5's admitted resume act."""
        return self._reconnect(targetRef, executionId, generation, door=door)

    @control_operation
    def _reconnect(self, targetRef, executionId, generation, *, door):
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if not self._has_live(targetRef):
            raise ReaderError(409, 'stale', 'host handle expired; reselect before reconnect')
        kind, (execution, expected) = self._get_target(targetRef)
        if execution != executionId or type(generation) is not int or generation < 1:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and expected generation required')
        if expected != generation:
            raise ReaderError(409, 'stale-generation', 'generation changed; reselect before reconnect')
        row = self._record(execution)
        current = row.get('generation')
        if type(current) is not int or current != generation:
            raise ReaderError(409, 'stale-generation', 'generation changed; reselect before reconnect')
        blocked = self._reconnect_blockers(row)
        if blocked:
            raise ReaderError(409, 'refused', blocked[0])
        self.resume(execution, expect_generation=generation, live_replacement=False,
               attested_actor=True, door=door)
        # A lost reply is not an uncertain Send: re-reading Room proves the commit (g + 1).
        row = self._record(execution)
        current = row.get('generation')
        if type(current) is not int or current < generation:
            raise ReaderError(502, 'reply-mismatch', 'the resume act answered no generation; re-read Room state')
        return envelope(backend=row.get('engine'),
            targetRef=self._ref('archive' if self._terminal(row) else 'target', (execution, current)),
            executionId=execution, previousGeneration=generation, generation=current,
            uuid=self._recorded_native(row), role='Manager', state=row.get('state', 'unknown'),
            liveState=self._live_state(row), lifecycle=self._lifecycle_word(row),
            capabilities=self._capabilities(row))

    @control_operation
    def validate_target(self, targetRef):
        if not self._has_live(targetRef):
            return self.history.validate_target(targetRef)
        with self.control_lock:
            kind, (execution, generation) = self._get_target(targetRef)
            archived = kind == 'archive'
            state = self._authority_state(execution, generation, archived)
            if state.get('engine') == 'antigravity':
                snapshot = self._agy_transcript(state)
                total = int(snapshot.get('total_rows') or len(snapshot.get('rows') or ()))
                epoch = _agy_epoch(state, total)
                return envelope(backend='antigravity', targetRef=targetRef, fileEpoch=epoch, indexRevision=total,
                                executionId=execution, generation=generation, status='valid',
                                authority=self._authority(archived), archived=archived,
                                lifecycle=self._lifecycle_word(state),
                                capabilities=self._capabilities(state))
            return envelope(targetRef=targetRef, fileEpoch=None, indexRevision=0,
                            executionId=execution, generation=generation, status='valid',
                            authority=self._authority(archived), archived=archived,
                            lifecycle=self._lifecycle_word(state),
                            capabilities=self._capabilities(state))

    # @beacon[
    #   id=opc-host-callers@ClaudeFacade._agy_context,
    #   slice_labels=opc-host-callers,
    #   kind=ast,
    #   comment=Acquire one complete Neon conversation from agy_records between two exact-generation Room checks before selecting whole or budgeted Refine prose; no native wake and no conversation-length page cap.,
    # ]
    def _agy_context(self, targetRef, targetRevision, execution, generation, state, archived, mode, budgetBytes, before):
        """Exact-generation Neon Refine context from agy_records; admits only genuine prose."""
        snapshot = self._agy_transcript(state)
        raw_rows = [row for row in snapshot.get('rows') or () if isinstance(row, dict)]
        total = int(snapshot.get('total_rows') or len(raw_rows))
        epoch = _agy_epoch(state, total)
        self._authority_state(execution, generation, archived)
        boundary = len(raw_rows)
        history, exclusions = HistoryBlocks(mode, budgetBytes), []
        found = before is None
        for raw in reversed(raw_rows):
            if not found:
                found = raw.get('uuid') == before
                continue
            event = self._agy_event(execution, generation, epoch, raw)
            if event['textBytes'] > BODY_LIMIT:
                exclusions.append({'uuid': event['uuid'], 'kind': 'body_limit', 'reason': 'body-limit'})
                continue
            admitted = conversation_rows.context_prose(event)
            if admitted is None:
                if event['kind'] in ('user', 'assistant') and not event['isMeta'] and not event['text'].strip():
                    continue
                exclusions.append({'uuid': event['uuid'], 'kind': 'filtered',
                                   'reason': 'meta/tool/unknown'})
                continue
            label, prose = admitted
            status = history.add(event['uuid'], label, prose)
            if status != 'fits':
                if status == 'truncated':
                    history.users += event['kind'] == 'user'
                break
            history.users += event['kind'] == 'user'
        if not found:
            raise ReaderError(409, 'missing', "that message is not on this conversation's main path")
        result, boundaries = history.finish()
        frozen = (execution, epoch, 'main', boundary, boundary)
        leaf = self._ref('leaf', frozen)
        return envelope(
            backend='antigravity',
            targetRef=targetRef, targetRevision=targetRevision, storeRef=self.store_ref,
            sessionRef=self._ref('session', (execution, generation)),
            scopeRef=self._ref('scope', (execution, generation, 'main')),
            leafRef=leaf, fileEpoch=epoch, leafUuid=canonical_leaf(raw_rows),
            indexRevision=total, executionId=execution, generation=generation, source='host',
            rowSource='host', authority=self._authority(archived), archived=archived,
            contextIdentity=self._ref('context', (execution, generation, epoch, boundary, boundary)),
            text=result, bytes=len(result.encode()), turns=len(boundaries), users=history.users,
            historyMode=mode, historyBoundaries=boundaries,
            readAt=int(time.time() * 1000), exclusions=exclusions[:100], status='stored',
        )

    # @beacon[
    #   id=opc-pane@ClaudeFacade.context,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Build Claude Refine context strictly through native JSONL with its frozen main path and exclusions; its target read and the native context read each settle the native index in-request, so no timer or retry; the exact recorded generation is checked before and after prose reading, and Neon prose comes from agy_records.,
    # ]
    @reader_operation
    def context(self, targetRef, targetRevision, budgetBytes=50 * 1024, historyMode='budgeted', before=None):
        """Read native Refine prose and recheck its exact recorded generation before publishing."""
        mode = check_history_mode(historyMode)
        if not self._has_live(targetRef):
            return self.reader.context(targetRef, targetRevision, budgetBytes, mode, before=before)
        kind, (execution, generation) = self._get_target(targetRef)
        archived = kind == 'archive'
        state = self._authority_state(execution, generation, archived)
        if state.get('engine') == 'antigravity':
            return self._agy_context(targetRef, targetRevision, execution, generation, state, archived,
                                     mode, budgetBytes, before)
        page = self.events(targetRef=targetRef)
        native_target = page.get('nativeTargetRef')
        if native_target is None:
            raise ReaderError(409, 'indexing', 'native transcript context is not yet available')
        result = self.reader.context(native_target, targetRevision, budgetBytes, mode, before=before)
        self._authority_state(execution, generation, archived)
        return envelope(**{**result, **self._target_fields(targetRef, execution, generation, state, archived),
                           'rowSource': 'native-transcript', 'contextIdentity': native_target})

    # ---- tool witnesses and snapshots

    def _agy_call(self, callRef, fileEpoch):
        """Resolve one native call's fixed handle identity through the agy_records snapshot."""
        identity = self._get_live(callRef, 'agy-call')
        execution, generation, epoch, native, step, uid, block, callid = identity
        if fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch mismatch')
        state = self._state(execution, generation)
        snapshot = self._agy_transcript(state)
        if _agy_epoch(state, int(snapshot.get('total_rows') or 0)) != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch changed; reselect')
        row = next((row for row in snapshot.get('rows') or ()
                    if (row.get('native_session_id'), row.get('step_index')) == (native, step)), None)
        if row is None or not 0 <= block < len(row.get('_tool_bodies') or ()):
            raise ReaderError(404, 'missing', 'registered Antigravity tool step unavailable')
        if row.get('uuid') != uid or row['_tool_bodies'][block]['call']['id'] != callid:
            raise ReaderError(409, 'ambiguous', 'host call witness unavailable')
        response = {**row['_tool_bodies'][block], 'uuid': row['uuid'], 'epoch': epoch,
                    'generation': row.get('generation'),
                    'native_session_id': native, 'step_index': step, 'time': row.get('time')}
        return identity, response

    @reader_operation
    # @beacon[
    #   id=opc-pane@ClaudeFacade.witness,
    #   slice_labels=opc-pane,opc-manager,
    #   kind=ast,
    #   comment=Build Neon call witness identity from agy_records' tool-body snapshot and committed line digest; native Claude items already carry their JSONL identity, without host replay or row reads.,
    # ]
    def witness(self, callRef, fileEpoch):
        """Native Claude items carry JSONL identity; Neon witnesses use agy_records' snapshot."""
        if not self._has_live(callRef):
            return None
        with self.maps_lock:
            kind = self.handles[callRef][0]
        if kind == 'agy-call':
            handle, response = self._agy_call(callRef, fileEpoch)
            execution, generation, epoch, native, step, uid, block, callid = handle
            call = response['call']
            identity = {
                'storeRef': self.store_ref, 'sessionRef': self._ref('session', (execution, generation)),
                'scopeRef': self._ref('scope', (execution, generation, 'main')),
                'leafRef': self._ref('call-leaf', (execution, epoch, uid)),
                'leafUuid': uid, 'recordUuid': uid,
                'recordRef': self._ref('record', (execution, epoch, uid)),
                'sessionUuid': execution[4:], 'scope': 'main', 'recordHash': response.get('recordSha256'),
                'blockIndex': block, 'callId': callid, 'callRef': callRef, 'fileEpoch': epoch,
            }
            return envelope(identity=identity, callRef=callRef, fileEpoch=epoch, rowSource='host',
                            toolName=call['name'], source='host', sessionTitle=execution,
                            workspaceName='host-owned', provenance='host-agy-stored')

        return None

    # @beacon[
    #   id=opc-pane@ClaudeFacade.snapshot,
    #   slice_labels=opc-pane,opc-manager,
    #   kind=ast,
    #   comment=Read selected tool snapshots for Inspect, phone tool bars, stars and notes: Claude through the native JSONL reader, Neon through agy_records with canonical original input, committed or SHA-256-verified retained output and stored liveState. No Claude replay, raw-event or host row read remains.,
    # ]
    @reader_operation
    def snapshot(self, callRef, fileEpoch):
        """Use the native Claude reader or agy_records, preserving the selected call identity."""
        if not self._has_live(callRef):
            return self.reader.snapshot(callRef, fileEpoch)
        with self.maps_lock:
            kind = self.handles[callRef][0]
        if kind == 'agy-call':
            handle, response = self._agy_call(callRef, fileEpoch)
            execution, generation = handle[:2]
            if response['bodyLimit']:
                raise ReaderError(413, 'body-limit', 'combined stored host snapshot exceeds 8 MiB; not cropped')
            call = response['call']
            inp, out = response['input'], response['output']
            counts = [len(value.encode('utf-8')) if value is not None else None for value in (inp, out)]
            return envelope(backend='antigravity', callRef=callRef, fileEpoch=fileEpoch, input=inp, output=out,
                diff=None, rowSource='host', inputBytes=counts[0], outputBytes=counts[1],
                status=call['status'], inputAvailability='stored' if inp is not None else 'missing',
                outputAvailability='stored' if out is not None else call['status'],
                caption='stored', artifactRef=None, inputFinal=True, live=True, terminal=True,
                liveState=self._live_state(self._state(execution, generation)), time=response['time'],
                resultTime=None, provenance='host-agy-stored', outputProvenance=response['outputProvenance'])

        return self.reader.snapshot(callRef, fileEpoch)

    @reader_operation
    def artifact(self, artifactRef, callRef, fileEpoch):
        if self._has_live(callRef):
            raise ReaderError(404, 'missing', 'host offload stub is the recorded result; no verified artifact reference')
        return self.history.artifact(artifactRef, callRef, fileEpoch)


def canonical_leaf(rows):
    uid = rows[-1]['uuid'] if rows else None
    return uid if isinstance(uid, str) and UUID.fullmatch(uid) else None
