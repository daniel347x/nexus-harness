"""Durable host projection and guarded Manager bridge beside native history.

Only summaries and immutable raw cursors survive a request. Browser handles never
contain host cursors, paths or execution IDs. Only registered Manager authority can drive a turn;
an ended registered Manager keeps a read-only archived authority for Refine and revalidation.
"""
from __future__ import annotations

import base64
import hashlib
import inspect
import json
import math
import os
import re
import secrets
import socket
import struct
import threading
import time
import uuid
from functools import wraps
from itertools import islice
from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager, nullcontext
from concurrent.futures import Future
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

import sys
import conversation_rows
import item_keys
import pane_room
from tool_diff import claude_diff, recorded_value

_SCRIPTS = str(Path(__file__).resolve().parent.parent / 'scripts')
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)
from engine.room import SESSION_EVENT_KINDS  # noqa: E402  (the canonical tuple; filtered at use to EVENT_KINDS)
from engine.store import EVENT_KINDS as _ENGINE_EVENT_KINDS  # noqa: E402
# The host's own reconnect rule (stdlib only, never the host process): pane and host agree.
from claude_headless.settlement import reconnect_blockers as host_reconnect_blockers  # noqa: E402
from claude_headless.agy_delivery_evidence import result_frame  # noqa: E402
from claude_headless import errors as host_errors, rows as host_rows  # noqa: E402
from claude_headless.rows import (MemoryRows, RowProjector, frame_prose, join_status,
                                  permitted, project_through, read_frame, scope_for)  # noqa: E402
from claude_headless.context import timestamp_seconds  # noqa: E402
from claude_headless.host import list_program, list_recency  # noqa: E402
from claude_headless.catalog.rules import (in_window as host_in_window, is_kept as host_is_kept,
                                          LIST_WINDOW_DAYS)  # noqa: E402
from claude_headless.client import HostNotSent, connect_host_socket, list_all  # noqa: E402
from claude_headless.errors import (INVALID_LIST_CURSOR, OPERATION_FAILED, READER_UNAVAILABLE, UNKNOWN_METHOD,  # noqa: E402
                                    decode_error, error_code, error_dict)
from oc_backend import seat_busy  # noqa: E402
from oc_agy import pages as agy_pages  # noqa: E402
import seat_turn  # noqa: E402
import session_card  # noqa: E402
from universe import UniverseEvidence, session_key  # noqa: E402

from claude_reader import (BODY_LIMIT, PAGE_LIMIT, PAGE_EVENTS, SOURCE_LIMIT,
                           HANDLE_LIMIT, INDEX_FILES,
                           INDEX_SUMMARY_BYTES, ReaderError, envelope, digest, check_from_seq,
                           projection, result_projection, scalar, utf8_tail, open_contained,
                           thinking_projection, HistoryBlocks, check_history_mode,
                           attach_display_projection, project_host_waits, project_row_wake)

EVENT_NOT_RETAINED = getattr(host_errors, 'EVENT_NOT_RETAINED', 'event_not_retained')
RAW_UNAVAILABLE = getattr(host_errors, 'RAW_UNAVAILABLE', 'raw_unavailable')
# P2 rev 2.6 A5: callers take these host refusal codes as final — never treat as a gap or retry.
FINAL_REFUSAL_CODES = frozenset(('account_mismatch', 'account_unknown', 'neon_gate_closed'))

_SOURCE_LOSS_DIAGNOSTICS = frozenset((
    'short-read', 'raw_reconciliation_gap', 'unsupported_frame',
    'malformed_frame', 'unknown_frame', 'source-limit',
    EVENT_NOT_RETAINED, RAW_UNAVAILABLE,
))
_PROJECT_THROUGH_HAS_DOMAIN = 'domain' in inspect.signature(host_rows.project_through).parameters


def _session_event_kinds() -> tuple[str, ...]:
    """The canonical Room session kinds this store knows (filtered at use to the closed EVENT_KINDS list)."""
    return tuple(kind for kind in SESSION_EVENT_KINDS if kind in _ENGINE_EVENT_KINDS)


def _valid_conductor_n(room_item) -> int | None:
    """One Room item's Conductor number when it is a real registry number (never a bool or a stamp)."""
    if not isinstance(room_item, dict):
        return None
    tenure = room_item.get('tenure')
    for value in (room_item.get('conductor_n'),
                  tenure.get('number') if isinstance(tenure, dict) else None):
        if type(value) is int and 1 <= value <= 999:
            return value
    return None


def _replay_complete(page, domain):
    """Frozen schema-1 replay-coverage predicate (used before Host exports rows.replay_complete)."""
    if not isinstance(page, dict):
        return False
    if not page.get('gap'):
        return True
    ret = page.get('retention')
    return (isinstance(ret, dict) and ret.get('schema') == 1
            and isinstance(ret.get('complete'), dict)
            and ret['complete'].get(domain) is True)


replay_complete = getattr(host_rows, 'replay_complete', _replay_complete)


def _retention_revision(page):
    """Own-sid schema-1 working-store revision from a replay page, 0 when absent, or None if malformed."""
    if not isinstance(page, dict):
        return 0
    ret = page.get('retention')
    if ret is None:
        return 0
    if isinstance(ret, dict) and ret.get('schema') == 1:
        rev = ret.get('revision')
        if type(rev) is int and rev >= 0:
            return rev
    return None


def _source_complete_from_diagnostics(diagnostics):
    return not any(isinstance(d, dict) and d.get('status') in _SOURCE_LOSS_DIAGNOSTICS for d in diagnostics)


def _run_project_through(source, sid, projector, *, stop=None, domain='rows'):
    if _PROJECT_THROUGH_HAS_DOMAIN:
        return project_through(source, sid, projector, stop=stop, domain=domain)
    return project_through(source, sid, projector, stop=stop)

# One viewer request drains durable replay continuations for at most this long before
# handing the honest partial index back; _settle passes its own absolute observer
# deadline instead. The envelope's continuation cursor resumes the rest.
DRAIN_BUDGET_SECONDS = 2.0

# One reconnect may run the host's native launch preflight (auth status/version) before
# it answers; this only lengthens this read's own observation, never a host deadline.
RECONNECT_OBSERVER_BUDGET = 60.0

# Between two laps of a required operation across a host gap: a host that accepts and then
# drops a preflight read is not yet back, and this keeps that lap from spinning.
HOST_GAP_PAUSE_SECONDS = 0.25

# Host rows per App snapshot page; encoded rows also close a page at 4 MiB.
HOST_INVENTORY_PAGE = 200
LIST_PAGE_BYTES = 4 * 1024 * 1024
LIST_LOG_SECONDS = 600
LIST_CURSOR_SECONDS = 120

# A fresh or reset mirror takes its first ``since`` from ``changes`` asked beyond the head, which
# answers no rows, ``has_more`` false and the store's own version: complete through it ([ap:BQKQDF] items 43, 102).
HELD_PROBE_SINCE = 1 << 62
# A window or program core no Programs request asked for in this long is let go, with the rows only it held (looked
# at once a minute); asked again, it is read whole through v1 once more.
HELD_IDLE_SECONDS = 600.0
HELD_SWEEP_SECONDS = 60.0
SLOW_LAP_SECONDS = 30.0  # a follower lap at least this long says so in the log, with its own CPU time


class _ListRows:
    """Persistent hash trie: publishing a few changed rows never copies the week's map.

    Nodes are tuples, leaves are immutable (key, value) pairs. A snapshot owns a root;
    updating a row replaces only its hash path. Public rows themselves are never edited.
    """
    def __init__(self, root=()):
        self.root = root

    @staticmethod
    def _hash(key):
        return int.from_bytes(hashlib.sha256(key.encode()).digest(), 'big')

    def get(self, key, default=None):
        node, code = self.root, self._hash(key)
        while node:
            if len(node) == 2 and isinstance(node[0], str):
                return node[1] if node[0] == key else default
            node = node[code & 15]
            code >>= 4
        return default

    def __getitem__(self, key):
        value = self.get(key)
        if value is None:
            raise KeyError(key)
        return value

    def put(self, key, value):
        def put(node, code, depth):
            if not node:
                return (key, value) if value is not None else ()
            if len(node) == 2 and isinstance(node[0], str):
                if node[0] == key:
                    return (key, value) if value is not None else ()
                if value is None:
                    return node
                branches = [()] * 16
                old_code = self._hash(node[0]) >> (4 * depth)
                branches[old_code & 15] = node
                node = tuple(branches)
            branches = list(node)
            branches[code & 15] = put(node[code & 15], code >> 4, depth + 1)
            return tuple(branches)
        return _ListRows(put(self.root, self._hash(key), 0))

    def items(self):
        def walk(node):
            if not node:
                return
            if len(node) == 2 and isinstance(node[0], str):
                yield node
            else:
                for child in node:
                    yield from walk(child)
        return walk(self.root)


@dataclass(frozen=True)
class _ListSnapshot:
    instance: str
    seq: int
    rows: _ListRows
    records: _ListRows
    members: dict
    log: tuple
    floor: int
    host: dict
    health: dict
    cards: _ListRows = field(default_factory=_ListRows)
    card_rev: int = 0
    card_revs: _ListRows = field(default_factory=_ListRows)

    @property
    def version(self):
        return f'{self.instance}.{self.seq}'

    @property
    def cards_version(self):
        return f'{self.instance}.{self.card_rev}'


LOOKUPS_IN_FLIGHT = 4  # the lookup lane's exact reads in flight across the App ([ap:Y1I5DT] W2.6)


@dataclass
class _LookupRead:
    """One id's exact read in flight on the lookup lane; a second ask for the same id waits on it."""
    done: threading.Event = field(default_factory=threading.Event)
    row: dict | None = None
    card: dict | None = None
    error: Exception | None = None


@dataclass(frozen=True)
class _LookupRow:
    """One row of the lookup table: the card/1 read through seat_turn.card, its projected record and display row
    (None for OpenCode ids), read time, native version and whether transient native enrichment needs retry."""
    card: dict
    record: dict | None
    row: dict | None
    at: float
    version: int
    retry_native: bool = False


def _card_version(record):
    version = record.get('version') if isinstance(record, dict) else None
    return version if type(version) is int else None


def _row_newer(lookup, held, held_record=None):
    """Compare native versions, letting a known equal-version lookup replace a recovered Room overlay.

    A queued Room-unknown lookup cannot supersede a record whose Room lifecycle is already known.
    Ordinary Claude, Neon and OpenCode cards retain their existing version ordering.
    """
    room_record = held_record if isinstance(held_record, dict) else lookup.record
    room_known = isinstance(room_record, dict) and room_record.get('_room_state') not in (None, 'unknown')
    lookup_unknown = 'room_unknown' in (lookup.card.get('unknown') or ())
    if room_known and lookup_unknown:
        return False
    if held is None and held_record is None:
        return True
    version = _card_version(held)
    if version is None:
        version = _card_version(held_record)
    recovered_equal = (room_known and version == lookup.version and isinstance(held, dict)
                       and 'room_unknown' in (held.get('unknown') or ()) and not lookup_unknown)
    return version is None or version < lookup.version or recovered_equal


_BASE_SESSION_FIELDS = (
    'cwd', 'workspace', 'first_launched_at', 'account', 'context_target',
    'collection_threshold_seconds', 'collected_settled_age_seconds', 'durability',
)
_BASE_GENERATION_FIELDS = (
    'run_dir', 'context_generation_started_at', 'choices',
    'model', 'effort', 'actual_model', 'actual_effort',
    'setting_control_pending', 'settings_mismatch', 'controls_effective',
    'settings_unverified', 'settings_unverified_disclosure',
    'setting_control_state', 'setting_control_block_reason', 'setting_control_disclosure',
    'setting_control_request_id', 'pending_escalations', 'silence', 'silence_observation',
    'quota_halt', 'last_quota_halt', 'last_retry', 'activity', 'stdout_eof',
    'native_state_required', 'native_queued_turns', 'pending_native_requests',
    'protocol_attention', 'incident_unpersisted', 'close_reason', 'reconnect_policy',
)
_STALE_CARD_CODES = frozenset(('read_unavailable', 'card1_missing', 'card_stale', 'card_pending'))


def _valid_conductor_n(room_item) -> int | None:
    """One Room item's Conductor number when it is a real registry number (never a bool or a stamp)."""
    if not isinstance(room_item, dict):
        return None
    tenure = room_item.get('tenure')
    for value in (room_item.get('conductor_n'),
                  tenure.get('number') if isinstance(tenure, dict) else None):
        if type(value) is int and 1 <= value <= 999:
            return value
    return None


def _program_core(handle) -> str | None:
    """The bare six-character core of one program handle, or None for anything else."""
    found = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', handle.strip()) if isinstance(handle, str) else None
    return found.group(1) if found else None


def _drain_reason(answer, error, fallback: str) -> str:
    """One concrete reader message from a failed Room drain: its error message, the exception, or the fallback."""
    if isinstance(answer, dict):
        failure = answer.get('error')
        if isinstance(failure, dict) and isinstance(failure.get('message'), str) and failure['message'].strip():
            return failure['message']
    if error is not None and str(error).strip():
        return str(error)
    return fallback


def _card_to_record(card, base=None, *, now=None):
    """Project one card/1 into the host record shape consumed by ClaudeFacade (P3 W2.1/W2.2).

    Lifecycle phase, reasons and authority come strictly from card/1 and session_card (no shadow phase).
    ``base`` (the follower's held summary record for the same execution, when present) supplies only
    complementary generation-scoped host metadata not carried by card/1 and never overrides card/1 lifecycle
    facts; card/1's own public account (never ``config_dir``), display, prompt drift and context displace any
    stale base copies, and the retired window-learning fields are never carried.
    """
    if not isinstance(card, dict):
        return None
    unknown_codes = tuple(card.get('unknown') or ())
    if 'not_found' in unknown_codes:
        return None
    execution = card.get('id')
    if not isinstance(execution, str) or not execution:
        return None

    runtime = card.get('runtime')
    backend = 'antigravity' if runtime == 'neon' else 'claude' if runtime == 'claude' else 'opencode'
    generation = card.get('generation') if type(card.get('generation')) is int else None
    base_dict = base if isinstance(base, dict) else {}
    same_gen = bool(base_dict) and generation is not None and base_dict.get('generation') == generation

    out = {}
    for key in _BASE_SESSION_FIELDS:
        if key in base_dict:
            out[key] = deepcopy(base_dict[key])
    if same_gen:
        for key in _BASE_GENERATION_FIELDS:
            if key in base_dict:
                out[key] = deepcopy(base_dict[key])

    # Single-carrier card/1 facts win over any stale base copy: public account (never config_dir), the display
    # fields, the neutral prompt drift, and the one context payload. The retired window-learning fields never
    # ride along, so a base record cannot resurrect them.
    if isinstance(card.get('account'), dict):
        out['account'] = {key: value for key, value in card['account'].items()
                          if key in ('label', 'identity', 'epoch')}
    if isinstance(card.get('display'), dict):
        for key in ('cwd', 'actual_model', 'actual_effort', 'workflowy_ready'):
            if card['display'].get(key) is not None:
                out[key] = card['display'][key]
    out['prompt_drift'] = session_card.prompt_drift_of(card)
    out['context'] = deepcopy(card['context']) if isinstance(card.get('context'), dict) else None

    identity = card.get('identity') if isinstance(card.get('identity'), dict) else {}
    labels = dict(card.get('labels')) if isinstance(card.get('labels'), dict) else {}
    card_title = labels.get('title').strip() if isinstance(labels.get('title'), str) and labels['title'].strip() else None
    if isinstance(base_dict.get('label'), str) and base_dict['label'].strip():
        if card_title is None or card_title == base_dict['label'].strip():
            out['label'] = base_dict['label']

    phase = session_card.phase(card)
    reasons = session_card.phase_reasons(card)
    writer = card.get('writer') if isinstance(card.get('writer'), dict) else {}
    process = card.get('process') if isinstance(card.get('process'), dict) else {}
    turn = card.get('turn') if isinstance(card.get('turn'), dict) else {}
    episode = card.get('episode') if isinstance(card.get('episode'), dict) else {}
    work = card.get('work') if isinstance(card.get('work'), dict) else {}
    close = card.get('close') if isinstance(card.get('close'), dict) else {}
    faults = [f for f in (card.get('faults') or ()) if isinstance(f, dict)]
    forgotten = card.get('forgotten')
    process_state = process.get('state', 'unknown')
    process_ready = process.get('ready') is True
    witness = process.get('witness') if isinstance(process.get('witness'), dict) else None
    stale_writer = (bool(writer.get('stalled') or writer.get('behind'))
                    or card.get('format') != session_card.FORMAT
                    or any(code in _STALE_CARD_CODES for code in unknown_codes))

    out['execution_id'] = execution
    if backend == 'antigravity':
        out['backend'] = 'antigravity'
        host_uid = execution_uuid(execution) or out.get('host_uuid')
        if host_uid:
            out['host_uuid'] = host_uid
            out['native_uuid'] = host_uid
        out['native_session_id'] = card.get('native_id')
    elif backend == 'claude':
        native_uid = card.get('native_id') or execution_uuid(execution)
        if native_uid:
            out['native_uuid'] = native_uid
    else:
        out['backend'] = 'opencode'

    if generation is not None:
        out['generation'] = generation
    for key in ('role', 'program', 'socket', 'parent', 'agent'):
        if identity.get(key) is not None:
            out[key] = identity[key]
        else:
            out.setdefault(key, None)
    out['labels'] = labels
    version = _card_version(card)
    if version is not None:
        out['version'] = version
    out['phase'] = phase
    out['reasons'] = reasons
    # The same pure assessment Room serves (P3 W2.1; W1-F2 A2): turn, settlement and process availability,
    # never a lifecycle verdict of this App's own.
    assessment = session_card.assess(card)
    out['turn_live'] = (assessment.get('work') or {}).get('turn_live')
    out['settled'] = (assessment.get('work') or {}).get('settled')
    out['process_kept'] = (assessment.get('lifecycle') or {}).get('process_kept')
    out['lifecycle'] = assessment.get('lifecycle')
    out['projected'] = True  # this row carries canonical card/1 facts, never raw host fields

    out.pop('archived', None)
    out.pop('exit_code', None)
    if forgotten and not stale_writer:
        out['archived'] = deepcopy(forgotten)
        out['owner'] = 'gone'
        out['ready'] = False
        out['initialized'] = True
        out['state'] = 'exited'
        out['close_reason'] = None
    elif stale_writer or process_state == 'unknown':
        out['owner'] = 'unknown'
        out['ready'] = False
        out['initialized'] = False
        out['state'] = 'unknown' if backend == 'antigravity' else 'ownership_unknown'
    elif process_state == 'absent':
        out['owner'] = 'gone'
        out['ready'] = False
        out['initialized'] = True
        collected = ((close.get('decider') or {}).get('kind') == 'collector'
                     or (same_gen and base_dict.get('close_reason') == 'collected'))
        out['close_reason'] = 'collected' if collected else None
        out['state'] = 'collected' if collected else 'exited'
        if same_gen and base_dict.get('exit_code') is not None:
            out['exit_code'] = base_dict['exit_code']
    elif process_state == 'draining':
        out['owner'] = 'draining'
        out['ready'] = False
        out['initialized'] = False
        out['state'] = 'exited_draining'
    elif process_state == 'starting':
        out['owner'] = 'owned' if backend == 'antigravity' else 'host'
        out['ready'] = False
        out['initialized'] = False
        out['state'] = 'starting'
    else:
        out['owner'] = 'owned' if backend == 'antigravity' else 'host'
        out['ready'] = process_ready
        out['initialized'] = process_ready
        out['state'] = 'ready'
        out['close_reason'] = None

    if witness is not None:
        out['process_witness'] = dict(witness)
        if witness.get('pid') is not None:
            out['pid'] = witness['pid']
    if backend == 'claude' and (process.get('absence_proved') or witness is not None):
        out.setdefault('reconnect_policy', 2)

    turn_state = turn.get('state')
    ep_state = episode.get('state')
    out['own_turn'] = 'running' if turn_state == 'in_progress' else 'idle' if turn_state == 'idle' else 'unknown'
    out['active_response'] = turn_state == 'in_progress'
    out['primary_turn_open'] = ep_state == 'open'
    out['busy'] = phase in ('starting', 'running')
    wake = work.get('wake')
    out['wake_pending'] = True if wake == 'pending' else False if wake == 'none' else None
    out['fully_idle'] = work.get('native_idle')
    out['native_retry_active'] = bool(work.get('retry'))
    out['pending_recovery'] = bool(work.get('recovery'))
    out['background_unsettled'] = bool(
        work.get('coverage') == 'unknown' and not stale_writer and process_state != 'absent'
    )

    base_tasks = base_dict.get('background_tasks') if same_gen and isinstance(base_dict.get('background_tasks'), dict) else {}
    running_tasks = {}
    for task in work.get('tasks') or ():
        if isinstance(task, dict) and task.get('state') == 'running' and task.get('id') is not None:
            tid = str(task['id'])
            running_tasks[tid] = dict(base_tasks[tid]) if isinstance(base_tasks.get(tid), dict) else {
                'task_id': tid, 'status': 'running',
            }
    out['background_tasks'] = running_tasks

    pending_count = work.get('pending_inputs') if type(work.get('pending_inputs')) is int else 0
    if pending_count <= 0:
        pending_list = []
    elif (same_gen and isinstance(base_dict.get('pending_message_uuids'), list)
          and len(base_dict['pending_message_uuids']) == pending_count):
        pending_list = list(base_dict['pending_message_uuids'])
    elif (same_gen and isinstance(base_dict.get('pending_inputs'), list)
          and len(base_dict['pending_inputs']) == pending_count):
        pending_list = list(base_dict['pending_inputs'])
    else:
        ep_in = episode.get('input')
        pending_list = ([ep_in] if isinstance(ep_in, str) and ep_in else [])
        while len(pending_list) < pending_count:
            pending_list.append(f'pending-{len(pending_list)}')
    out['pending_message_uuids'] = pending_list
    if backend == 'antigravity':
        out['pending_inputs'] = list(pending_list)
    out['last_input_uuid'] = episode.get('input')

    if backend == 'claude':
        if turn_state == 'in_progress':
            out['native_session_state'] = 'running'
        elif work.get('native_idle') is True:
            out['native_session_state'] = 'idle'
        elif work.get('native_idle') is False:
            out['native_session_state'] = 'running'

    infra = next((f.get('detail') or 'infrastructure_error' for f in faults if f.get('code') == 'infrastructure_error'), None)
    term = next((f.get('detail') or 'terminal_error' for f in faults if f.get('code') == 'terminal_error'), None)
    if infra is not None:
        out['infrastructure_error'] = infra
    else:
        out.pop('infrastructure_error', None)
    if term is not None:
        out['terminal_error'] = term
    else:
        out.pop('terminal_error', None)

    boundary_at = (turn.get('boundary_at') or {}).get('at') if isinstance(turn.get('boundary_at'), dict) else None
    settled_since = card.get('settled_since') if isinstance(card.get('settled_since'), dict) else None
    settled_at = settled_since.get('at') if settled_since is not None else None
    if type(boundary_at) in (int, float) and math.isfinite(boundary_at):
        out['last_activity_at'] = boundary_at
    elif 'last_activity_at' in base_dict:
        out['last_activity_at'] = base_dict['last_activity_at']
    elif type(settled_at) in (int, float) and math.isfinite(settled_at):
        out['last_activity_at'] = settled_at
    if type(settled_at) in (int, float) and math.isfinite(settled_at) and type(now) in (int, float):
        out['settled_age_seconds'] = max(0.0, float(now) - float(settled_at))

    if backend == 'antigravity':
        if not out.get('cwd') and isinstance(out.get('workspace'), str):
            out['cwd'] = out['workspace']
        return normalize_agy_record(out)
    return out


# @beacon[
#   id=opc-pane@session_projection,
#   slice_labels=opc-pane,opc-session-lifecycle,
#   kind=ast,
#   comment=The Manager App's one projection of Room's session envelope: phase, turn_live, settled, process_kept and lifecycle read from Room.session's canonical answer, with activity gated by that truth so a resident process is never a live turn. No card, host record or local rule stands in when the envelope is unknown.,
# ]
def session_projection(data):
    """Room's five facts from one Room session envelope, or all-unknown when there is none.

    ``data`` is ``Room.session(id)["data"]`` (Room.sessions items carry the same keys). Canonical
    unknown, stale or silent evidence stays unknown: this projection never falls through to a raw
    host record, a host-published card or a locally derived one (W1-F2 A2, Lead correction).
    """
    blank = {'phase': 'unknown', 'turn_live': None, 'settled': None, 'process_kept': None,
             'lifecycle': None, 'state': None, 'end_reason': None, 'projected': False}
    if not isinstance(data, dict) or not data:
        return blank
    assessment = data.get('assessment') if isinstance(data.get('assessment'), dict) else {}
    work = assessment.get('work') if isinstance(assessment.get('work'), dict) else {}
    lifecycle = assessment.get('lifecycle') if isinstance(assessment.get('lifecycle'), dict) else None
    phase = data.get('phase') or work.get('phase') or 'unknown'
    if phase not in session_card.PHASES:
        phase = 'unknown'
    unknown = phase == 'unknown'
    return {'phase': phase,
            'turn_live': work.get('turn_live') if not unknown else None,
            'settled': work.get('settled') if not unknown else None,
            'process_kept': data.get('process_kept') if not unknown else None,
            'lifecycle': lifecycle if not unknown else None,
            'state': data.get('state'), 'end_reason': data.get('end_reason'), 'projected': True}


def projected_activity(record, projection):
    """The display activity gated by a projection: a closed canonical turn is idle, an unknown one unknown."""
    try:
        observed = ClaudeFacade._activity(record)
    except Exception:  # noqa: BLE001 — activity is display; its failure is an unknown, never a crash
        observed = {'state': 'unknown'}
    if projection.get('phase') == 'unknown' or projection.get('turn_live') is None:
        return {**observed, 'state': 'unknown', 'tool': None, 'attempt': None}
    if projection.get('turn_live') is not True:
        return {**observed, 'state': 'idle', 'tool': None, 'attempt': None}
    return observed


def room_sessions(ids):
    """Room's canonical session envelopes for these ids, or {} when Room cannot answer.

    The one accepted source (W4-E P4): ONE batched ``Room.sessions_by_id(ids)`` read, never a per-id
    ``Room.session`` loop and never a native fallback. No direct Meta, Store or default_path access; an
    unreadable Room is unknown evidence, never a guessed state."""
    wanted = [sid for sid in dict.fromkeys(ids or ()) if isinstance(sid, str) and sid]
    if not wanted:
        return {}
    room = pane_room.open_room()
    if room is None:
        return {}
    try:
        return dict(room.sessions_by_id(wanted) or {})
    except pane_room.ROOM_READ_ERRORS:
        return {}
    finally:
        pane_room.close_room(room)


class _LapCardClient:
    """Reader transport adapter passed to seat_turn.card/changes via ContextVar.

    Records the last host error (seat_turn.card turns exceptions into unknown cards) and, on a follower lap,
    replays the lap's already-drained Neon changes pages and quiet Claude changes envelopes so watched cards
    cost zero extra host calls when quiet or when only Neon changed.
    """

    def __init__(self, read, *, lap_feed=None):
        self._read = read
        self._lap_feed = lap_feed or {}
        self.last_error = None

    def call(self, method, **params):
        if method == 'antigravity' and params.get('operation') == 'changes':
            feed = self._lap_feed.get('agy')
            if feed is not None and params.get('since') == feed['from_version']:
                wanted = set(params['ids']) if isinstance(params.get('ids'), list) else None
                rows = [r for r in feed['rows']
                        if isinstance(r, dict) and (wanted is None or r.get('execution_id') in wanted)]
                answer = {'store': feed['to_store'], 'version': feed['to_version'],
                          'rows': rows, 'has_more': False}
                if feed.get('writer') is not None:
                    answer['writer'] = feed['writer']
                return answer
        elif method == 'changes' and params.get('fields') == 'card':
            feed = self._lap_feed.get('claude')
            ids = params.get('ids')
            if (feed is not None and params.get('since') == feed['from_version']
                    and isinstance(ids, list) and not (set(ids) & feed['changed_ids'])):
                answer = {'store': feed['to_store'], 'version': feed['to_version'],
                          'rows': [], 'has_more': False}
                if feed.get('writer') is not None:
                    answer['writer'] = feed['writer']
                return answer
        try:
            return self._read(method, **params)
        except Exception as error:
            self.last_error = error
            raise


# @beacon[
#   id=opc-pane@ClaudeList,
#   slice_labels=opc-pane,opc-manager,opc-host-callers,opc-programs,opc-room-api,
#   kind=ast,
#   comment=One shared Room list and card-map mirror: drain Room changes track backend coverage and enrich watched native cards while reconciling canonical projections from the follower's own Room inventory (self._room_items) even on quiet laps, reading Room through pane_room only for held IDs that inventory does not back and never on a steady healthy lap. Projected records govern membership ordering and Manager successors; immutable snapshots serve every tab and initial no-store startup retains native inventory only.,
# ]
class ClaudeList:
    """The App's single list and card-map owner (contracts [ap:FVLKUJ], [ap:Y1I5DT] W2.1/W2.6).

    The condition protects demand, watched-card timestamps, wake receipts and cursor bookkeeping
    only. Host reads, membership, labels and row builders never hold it or history_lock.
    Published snapshots structurally share rows and cards; deltas inspect only the log tail.
    """
    def __init__(self, facade):
        self.facade, self.clock = facade, facade.clock
        self.condition = threading.Condition()
        self.follow_lock = threading.Lock()  # single writer, never acquired by a request
        self.autostart, self.thread, self.closed = True, None, False
        self.asked = {'Manager': self.clock(), 'week': self.clock()}
        self.last_asked, self.completed, self.sleeping = -math.inf, 0, True
        self.last_started = -math.inf
        self.snapshot = None
        self.instance, self.seq = secrets.token_hex(12), 0
        self.rows, self.observed, self.evidence = {}, {}, {}
        self.manager_ids, self.admitted = set(), frozenset()
        self.manager_selection = set()
        self.published_one_rows = frozenset()
        self.host_store, self.host_version, self.process = None, None, None
        self.agy_store, self.agy_version = None, None
        self.room_store_id, self.room_cursor = None, None
        self.room_coverage = {}
        self._running_program_cores: set[str] = set()  # Room programs running=True, refreshed with each program drain
        self._room_error: str | None = None            # the last concrete lap-level Room read failure, cleared by a clean lap
        self._programs_error: str | None = None        # the last program-drain failure, cleared only by a clean program drain
        self._enrichment_error: str | None = None      # the last native host enrichment failure, cleared by a clean pass
        self._enrichment_retry_at: float = -math.inf   # one bounded refill retry a minute while that error stands
        self._room_observed_at: float | None = None    # the last successful Room observation behind the snapshot
        self._room_items: dict[str, dict] = {}  # follower-owned Room inventory and placement provenance
        self._unknown_checked_at: dict[str, float] = {}  # last clean healthy probe of persistently-unknown rows
        self._ledger_at: float = -math.inf
        self._ledger_cache: dict | None = None
        self.health, self.health_at = {}, -math.inf
        self.loaded, self.programs, self.ids = set(), set(), set()
        self.dirty, self.one_rows = set(), {}
        self.members, self.signatures, self.successors = {}, {}, {}
        self.names, self.places = {}, {}
        self._places_complete = False
        self.inputs, self.minute, self.activity_at = None, None, -math.inf
        self.other_input, self.other_signature = None, ()
        self.log, self.floor, self.encoded = (), 0, {}
        self.cursors, self.orders = {}, {}
        self.pinned_refs = set()
        self.host = {'state': 'filling', 'since': self.clock(), 'answeredAt': None,
                     'tookMs': None, 'rowsAsOf': None}
        self.last_error = None
        self._host_error = None
        # The card map (P3 W2.1): card_wanted is demand (under self.condition); cards, card_cursor,
        # card_rev and _cards_dirty are follower-only and published with each immutable _ListSnapshot.
        self.card_wanted = {}
        self.cards, self.card_cursor = {}, {}
        self._card_recovery = set()  # watched Room overlays still awaiting a conclusive native read
        self.card_rev, self._cards_dirty = 0, set()
        # The lookup lane: one lock over its table (read by list/card answers, drained by the follower) and its reads
        # in flight per id; at most LOOKUPS_IN_FLIGHT reads at once across the App.
        self.lookup_lock = threading.Lock()
        self.lookup_rows, self.lookup_reads = {}, {}
        self.lookup_slots = threading.BoundedSemaphore(LOOKUPS_IN_FLIGHT)

    def watch_card(self, execution):
        """Record that a tab has selected, opened or holds an unresolved receipt on ``execution`` (600 s window)."""
        if not isinstance(execution, str) or not execution:
            return
        with self.condition:
            now = self.clock()
            self.card_wanted[execution] = self.last_asked = now
            self._start()
            self.condition.notify_all()

    def card_for(self, execution):
        """Return ``(card/1, base_record)`` from the follower's snapshot card map or lookup table (zero host
        calls once watched). A known equal-version lookup supersedes a recovered Room overlay; current unknown
        Room records still overlay request answers. Cold first touches run one bounded seat_turn.card lookup."""
        self.watch_card(execution)
        snapshot = self.snapshot
        snap_card = snapshot.cards.get(execution) if snapshot is not None else None
        base = snapshot.records.get(execution) if snapshot is not None else None
        with self.lookup_lock:
            entry = self.lookup_rows.get(execution)
        if snap_card is not None or entry is not None:
            if entry is not None and _row_newer(entry, snap_card, base):
                base = base or entry.record
                return self._room_card(execution, entry.card, record=base), base
            base = base or (entry.record if entry is not None else None)
            return self._room_card(execution, snap_card, record=base), base
        card = self._lookup_card(execution)
        snapshot = self.snapshot
        base = snapshot.records.get(execution) if snapshot is not None else None
        with self.lookup_lock:
            entry = self.lookup_rows.get(execution)
        if card is None:
            return None, base
        snap_card = snapshot.cards.get(execution) if snapshot is not None else None
        if snap_card is not None and (entry is None or not _row_newer(entry, snap_card, base)):
            return self._room_card(execution, snap_card, record=base), base
        base = base or (entry.record if entry is not None else None)
        return self._room_card(execution, card, record=base), base

    def request_view(self, view):
        with self.condition:
            self.asked[view] = self.clock()
            self.condition.notify_all()

    def mark_dirty(self, execution):
        with self.condition:
            self.dirty.add(execution)

    @staticmethod
    def _refs(row):
        refs = {row.get(k) for k in ('sessionRef', 'targetRef')}
        refs.update(scope['scopeRef'] for scope in row.get('scopes', []))
        successor = row.get('successor') or {}
        refs.update(successor.get(k) for k in ('sessionRef', 'targetRef'))
        refs.update(scope['scopeRef'] for scope in successor.get('scopes', []))
        return refs - {None}

    def pin(self, row):
        refs = self._refs(row)
        with self.facade.maps_lock:
            self.pinned_refs.update(refs)
            for ref in refs:
                self.facade.evictable_handles.pop(ref, None)

    def _prune_refs(self):
        refs = set()
        for _, row in self.snapshot.rows.items():
            refs.update(self._refs(row))
        with self.lookup_lock:
            lookups = tuple(self.lookup_rows.values())
        for entry in lookups:  # a lookup row is served before any snapshot holds it
            if entry.row is not None:
                refs.update(self._refs(entry.row))
        now, orders_seen = self.clock(), set()
        with self.condition:
            self.cursors = {k: v for k, v in self.cursors.items() if now - v[0] <= LIST_CURSOR_SECONDS}
            self.orders = {k: v for k, v in self.orders.items() if k[0] == self.snapshot.version}
            cursors = tuple(self.cursors.values())
        for used, snapshot, ordered, _, _ in cursors:
            if now - used <= LIST_CURSOR_SECONDS and id(ordered) not in orders_seen:
                orders_seen.add(id(ordered))
                for row in ordered:
                    refs.update(self._refs(row))
        with self.facade.maps_lock:
            for ref in self.pinned_refs - refs:
                if ref in self.facade.handles:
                    self.facade.evictable_handles[ref] = None
            self.pinned_refs = refs
            self.facade._trim_handles()

    def close(self):
        with self.condition:
            self.closed = True
            self.condition.notify_all()

    def _start(self):
        if self.autostart and (self.thread is None or not self.thread.is_alive()):
            self.thread = threading.Thread(target=self._run, daemon=True, name='claude-list-follower')
            self.thread.start()

    # @beacon[
    #   id=opc-host-callers@ClaudeList._run,
    #   slice_labels=opc-host-callers,
    #   kind=ast,
    #   comment=Run one list follower at most once a second while list or row demand is recent; sleep after 60 s without a request while held views retain their separate ten-minute lifetime.,
    # ]
    def _run(self):
        while True:
            with self.condition:
                if self.closed:
                    return
                if self.clock() - self.last_asked > 60:
                    self.sleeping = True
                    self.condition.wait()
                    continue
                remaining = 1 - (time.monotonic() - self.last_started)
                if remaining > 0:
                    self.condition.wait(remaining)
                    continue
                self.sleeping, self.last_started = False, time.monotonic()
            self.follow()

    def _wake(self, view, *, wait=True):
        with self.condition:
            self.asked[view] = self.last_asked = self.clock()
            before, slept = self.completed, self.sleeping
            self._start()
            self.condition.notify_all()
            if not self.autostart or not wait:
                return
            unfilled = self.snapshot is None or view not in self.snapshot.members
            deadline = time.monotonic() + (10 if unfilled else 2 if slept else 0)
            while ((self.snapshot is None or view not in self.snapshot.members) or
                   (slept and self.completed == before)):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.condition.wait(remaining)
                if self.completed != before and self.last_error is not None:
                    break
                if self.snapshot is not None and view in self.snapshot.members and view == 'Manager':
                    break  # the Manager fill never waits behind the week

    def _host_read(self, method, **params):
        """One stored host read on the list's transport, names attached at build; no follower bookkeeping, so the
        lookup lane reads through it directly."""
        return self.facade._inventory_read(self.facade._source_client(), method, params, names=False)

    def _read(self, method, **params):
        """The follower's host read: its lap's host error and the list's answered-at timing."""
        started = time.monotonic()
        try:
            result = self._host_read(method, **params)
        except Exception as error:
            self._host_error = error
            raise
        self.host = {**self.host, 'answeredAt': self.clock(), 'tookMs': (time.monotonic() - started) * 1000}
        return result

    def _manager(self, record):
        if self.health.get('questions') != 1:
            return record.get('role') == 'Manager' and record.get('execution_id') in self.manager_selection
        days = self.health.get('list_window_days')
        if type(days) not in (int, float) or not math.isfinite(days) or days <= 0:
            days = LIST_WINDOW_DAYS
        return record.get('role') == 'Manager' and host_in_window(record, self.clock() - days * 86400)

    def _agy_enabled(self):
        ops = self.health.get('antigravity_operations')
        return (self.health.get('antigravity_manager') == 1
                or (isinstance(ops, list) and 'changes' in ops and ('select' in ops or 'card' in ops)))

    def _agy_select_one(self, execution):
        if not self._agy_enabled():
            return []
        answer = self._read('antigravity', operation='select', by='execution_id', value=execution)
        rows = answer.get('rows') if isinstance(answer, dict) else ()
        return [normalize_agy_record(r) for r in (rows or ()) if isinstance(r, dict)]

    @staticmethod
    def _room_place(room_item) -> dict | None:
        if not isinstance(room_item, dict):
            return None
        place = {}
        prog = room_item.get('program')
        if isinstance(prog, str) and re.fullmatch(r'\[ap:[A-Z0-9]{6}\]', prog.strip()):
            place['program'] = prog.strip()
        parent = room_item.get('parent')
        if isinstance(parent, str) and parent:
            place['parent'] = parent
        n = _valid_conductor_n(room_item)
        if n is not None:
            place['conductor_n'] = n
        tenure = room_item.get('tenure')
        if room_item.get('is_conductor') is True or (
                isinstance(tenure, dict) and tenure.get('role') == 'conductor'):
            place['is_conductor'] = True
        if isinstance(tenure, dict):
            place['tenure'] = dict(tenure)
        return place or None

    def _apply_room_place(self, sid: str, room_item: dict) -> None:
        """Apply Room placement only on the follower; exact request reads use a local place map."""
        self._room_items[sid] = dict(room_item)
        place = self._room_place(room_item)
        if place:
            self.places[sid] = place
        else:
            self.places.pop(sid, None)

    def _is_room_provenance(self, execution: str) -> bool:
        return execution in self._room_items or '_room_state' in (self.rows.get(execution) or {})

    # @beacon[
    #   id=opc-programs@ClaudeList._room_to_record,
    #   slice_labels=opc-programs,
    #   kind=ast,
    #   comment=Pure Room inventory projection into the existing Claude and Neon display record; takes Room's promoted generation (a truthful 0 kept), public account, manager_session handle, display fields, neutral prompt drift and the one context payload as its only source, normalizes stamp codebook rows into host display roles, types a Conductor self-fork from Room's fork fields (fork labels, worker role, base number preserved) and never lets a non-Conductor's raw conductor role through, promotes a Room Conductor (never a fork) to the Conductor slot with its tenure and registry number, maps every lifecycle reading, and keeps closed resumable rows distinct from archived ended rows.,
    # ]
    @staticmethod
    def _room_to_record(item: dict) -> dict:
        """Synthesize host display roles and all five Room lifecycle readings, without native I/O."""
        sid = item['id']
        is_agy = is_agy_execution(sid)
        uid = sid[4:] if is_agy else sid[3:]
        raw_state = item.get('state')
        rstate = raw_state if raw_state in ('starting', 'open', 'closed', 'ended') else 'unknown'
        raw_phase = item.get('phase')
        rphase = raw_phase if isinstance(raw_phase, str) and raw_phase else 'unknown'
        created = (float(item['created']) if isinstance(item.get('created'), (int, float))
                   and not isinstance(item.get('created'), bool) else None)
        recency_raw = item.get('recency') if item.get('recency') is not None else item.get('created')
        recency = (float(recency_raw) if isinstance(recency_raw, (int, float))
                   and not isinstance(recency_raw, bool) else None)
        title = item.get('title') or sid
        # A Conductor's self-fork is typed by Room (fork_source), an explicit kind, or a fork lifetime class. It is
        # never a Conductor slot: its labels keep the fork provenance and any raw wire conductor role is normalized.
        fork_source = item.get('fork_source')
        is_fork = (fork_source == 'conductor' or item.get('kind') == 'conductor_fork'
                   or (item.get('kind') == 'fork' and item.get('lifetime_class') == 'conductor'))
        excluded = (is_fork or item.get('kind') in ('fork', 'conductor_fork')
                    or fork_source == 'conductor' or item.get('is_conductor') is False)
        # Room's role can be a stamp row (IMPL.code, RECON_FALLBACK, MGR_TOOL.desk_report), not a host role.
        # Keep only host vocabulary here; kind supplies the display fallback. A codebook CONDUCTOR stamp is a
        # typed pre-sync Conductor and stays displayable, while the exact wire role 'conductor' never survives a
        # non-Conductor or a fork.
        raw_role = str(item.get('role') or '')
        role = raw_role.lower()
        display_roles = ('manager', 'conductor', 'worker', 'helper', 'base')
        if role not in display_roles:
            role = item.get('kind') if item.get('kind') in display_roles else 'worker'
        if raw_role.strip() == 'conductor' and excluded:
            role = 'worker'
        # Room's promoted session facts are the only source here: a typed generation (a truthful 0 stays 0), the
        # public account keys, the display fields, the neutral drift and the one context payload. A Room that
        # predates those keys simply carries none of them.
        raw_gen = item.get('generation')
        gen = raw_gen if type(raw_gen) is int and not isinstance(raw_gen, bool) else 0
        raw_acct = item.get('account')
        acct = ({key: value for key, value in raw_acct.items()
                 if key in ('label', 'identity', 'epoch')}
                if isinstance(raw_acct, dict) else {})
        out = {
            'execution_id': sid, 'generation': gen, 'backend': 'antigravity' if is_agy else 'claude',
            'native_uuid': uid, **({'host_uuid': uid} if is_agy else {}),
            'role': 'Manager' if role == 'manager' else role,
            'program': item.get('program'), 'socket': item.get('socket'), 'parent': item.get('parent'),
            'title': title, 'label': title, 'cwd': None, 'first_launched_at': created,
            'last_activity_at': recency,
            'labels': {k: v for k, v in (
                ('program', item.get('program')), ('socket', item.get('socket')),
                ('parent_seat', item.get('parent')), ('kind', item.get('kind')), ('title', title))
                if v is not None},
            'account': acct, '_room_state': rstate,
        }
        manager_session = item.get('manager_session')
        if isinstance(manager_session, str) and manager_session.strip():
            out['labels']['manager_session'] = manager_session.strip()
        if isinstance(item.get('display'), dict):
            for key in ('cwd', 'actual_model', 'actual_effort', 'workflowy_ready'):
                if item['display'].get(key) is not None:
                    out[key] = item['display'][key]
        out['prompt_drift'] = (list(item['prompt_drift'])
                               if isinstance(item.get('prompt_drift'), (list, tuple)) else None)
        out['context'] = deepcopy(item['context']) if isinstance(item.get('context'), dict) else None
        if is_fork:
            # Room's typed fork fields win over any host wire role: the row keeps the fork provenance and the
            # base Conductor number below, and can never be read as a Conductor slot.
            out['labels']['fork_source'] = 'conductor'
            out['labels']['fork'] = True
            out['role'] = 'worker'
        tenure = item.get('tenure')
        fork_source = item.get('fork_source')
        is_cond = (item.get('is_conductor') is True or (
            isinstance(tenure, dict) and tenure.get('role') == 'conductor')
        ) and item.get('kind') not in ('fork', 'conductor_fork') and fork_source != 'conductor'
        n = _valid_conductor_n(item)
        if is_cond:
            out['role'] = 'conductor'
            out['labels']['kind'] = 'conductor'
            out['_room_is_conductor'] = True
            out['_room_tenure'] = dict(tenure) if isinstance(tenure, dict) else None
            if n is not None:
                out['labels']['conductor_n'] = n
                out['labels']['registry_n'] = n
                out['_room_conductor_n'] = n
        elif n is not None:
            # A non-Conductor keeps its own role and only learns which Conductor it belongs to.
            out['labels']['conductor_n'] = n
            out['_room_conductor_n'] = n
        if rstate == 'ended':
            out.update(owner='gone', ready=False, initialized=True, busy=False, active_response=False,
                       own_turn='idle', state='exited', phase='gone')
            if item.get('end_reason') in ('trimmed', 'forgotten', 'archived'):
                out['archived'] = {'at': item.get('ended_at'), 'by': 'forget', 'decider': item.get('decider')}
        elif rstate == 'closed':
            collected = (item.get('decider') or {}).get('kind') == 'collector'
            out.update(owner='gone', ready=False, initialized=True, busy=False, active_response=False,
                       own_turn='idle', state='collected' if collected else 'exited',
                       close_reason='collected' if collected else None,
                       phase=rphase if rphase in ('done', 'attention') else 'done')
        elif rstate == 'starting':
            out.update(owner='owned' if is_agy else 'host', ready=False, initialized=False, busy=True,
                       active_response=False, own_turn='unknown', state='starting', phase='starting')
        elif rstate == 'open':
            is_running = rphase in ('running', 'recovering')
            is_busy = rphase in ('starting', 'running', 'recovering')
            out.update(owner='owned' if is_agy else 'host', ready=True, initialized=True, busy=is_busy,
                       active_response=is_running, own_turn='running' if is_running else 'idle',
                       state='ready', phase=rphase)
            if not is_agy:
                out.update(primary_turn_open=is_running, native_session_state='busy' if is_running else 'idle')
        else:
            out.update(owner='unknown', ready=False, initialized=False, busy=False, active_response=False,
                       own_turn='unknown', state='unknown' if is_agy else 'ownership_unknown', phase='unknown')
        return out

    # @beacon[
    #   id=opc-programs@ClaudeList._merge_room_host,
    #   slice_labels=opc-programs,
    #   kind=ast,
    #   comment=Pure native display enrichment beneath Room relationships and current lifecycle on every refresh; takes Room's typed generation, public account, manager_session handle, display fields, prompt drift and context as authoritative over a stale host record (a present-but-absent context clears the host copy), preserves native host roles instead of stamp codebook rows, clears stale lifecycle fields, retains fork provenance, never promotes a typed `conductor_fork` / `fork_source='conductor'` Room row, promotes a Room Conductor (never a fork) over a stale host wire role while propagating a non-Conductor's Conductor number, and mutates no input records or follower maps.,
    # ]
    def _merge_room_host(self, room_item: dict, host_rec: dict | None) -> dict:
        """Room owns relationships and current lifecycle; native records retain host roles and display facts."""
        base_room = self._room_to_record(room_item)
        sid = base_room['execution_id']
        is_agy, uid = is_agy_execution(sid), base_room['native_uuid']
        if not isinstance(host_rec, dict):
            return dict(base_room)
        out = deepcopy(normalize_agy_record(host_rec))
        out['execution_id'] = sid
        out.setdefault('native_uuid', uid)
        if is_agy:
            out.setdefault('host_uuid', uid)
        out['backend'] = base_room['backend']
        if type(out.get('generation')) is not int:
            out['generation'] = 0
        # Room's promoted facts are authoritative over a stale or absent host record: a typed generation (never
        # regressing a real >= 1 to 0, a truthful 0 kept), the public account keys, and — when the key is present
        # at all — the neutral drift and the one context payload, so a card without context clears a stale host
        # copy. A Room that predates those keys carries none and the host record stands.
        raw_gen = room_item.get('generation')
        if type(raw_gen) is int and not isinstance(raw_gen, bool):
            out['generation'] = raw_gen
        raw_acct = room_item.get('account')
        if isinstance(raw_acct, dict):
            out['account'] = {key: value for key, value in raw_acct.items()
                              if key in ('label', 'identity', 'epoch')}
        labels = dict(out.get('labels') or {})
        was_fork = (labels.get('kind') == 'fork' or labels.get('fork') is True
                    or host_rec.get('kind') == 'fork')
        if 'program' in room_item:
            prog = out['program'] = room_item['program']
            labels.pop('program_core', None)
            if prog is not None:
                labels['program'] = prog
            else:
                labels.pop('program', None)
        if 'parent' in room_item:
            parent = out['parent'] = room_item['parent']
            if parent is not None:
                labels['parent_seat'] = parent
            else:
                for key in ('parent_seat', 'launched_by', 'conductor_id'):
                    labels.pop(key, None)
                out.pop('owning_conductor', None)
        if 'socket' in room_item:
            sock = out['socket'] = room_item['socket']
            if sock is not None:
                labels['socket'] = sock
            else:
                labels.pop('socket', None)
        if not out.get('role'):
            out['role'] = base_room['role']
        if room_item.get('kind') is not None:
            labels['kind'] = room_item['kind']
        if was_fork and labels.get('kind') != 'warm':
            labels['fork'] = True
        if room_item.get('title') and not labels.get('title'):
            labels['title'] = room_item['title']
        out['labels'] = labels
        raw_ms = room_item.get('manager_session')
        if isinstance(raw_ms, str) and raw_ms.strip():
            labels['manager_session'] = raw_ms.strip()
        if isinstance(room_item.get('display'), dict):
            for key in ('cwd', 'actual_model', 'actual_effort', 'workflowy_ready'):
                if room_item['display'].get(key) is not None:
                    out[key] = room_item['display'][key]
        if 'prompt_drift' in room_item:
            out['prompt_drift'] = (list(room_item['prompt_drift'])
                                   if isinstance(room_item['prompt_drift'], (list, tuple)) else None)
        if 'context' in room_item:
            out['context'] = (deepcopy(room_item['context'])
                              if isinstance(room_item['context'], dict) else None)
        out['_room_state'] = base_room['_room_state']
        lifecycle = ('owner', 'ready', 'initialized', 'busy', 'active_response', 'own_turn', 'state', 'phase')
        out.update({key: base_room[key] for key in lifecycle})
        for key in ('close_reason', 'archived', 'primary_turn_open', 'native_session_state'):
            if key in base_room:
                out[key] = base_room[key]
            else:
                out.pop(key, None)
        # Room's Conductor identity governs; the native wire role (Neon's stamped 'worker') never wins over it, and a
        # typed Conductor self-fork is never promoted whatever its native record says.
        tenure = room_item.get('tenure')
        room_fork_source = room_item.get('fork_source')
        room_is_cond = (room_item.get('is_conductor') is True or (
            isinstance(tenure, dict) and tenure.get('role') == 'conductor')
        ) and room_item.get('kind') not in ('fork', 'conductor_fork') and room_fork_source != 'conductor'
        n = _valid_conductor_n(room_item)
        if room_is_cond and not was_fork and labels.get('fork_source') != 'conductor':
            out['role'] = 'conductor'
            labels['kind'] = 'conductor'
            out['_room_is_conductor'] = True
            out['_room_tenure'] = dict(tenure) if isinstance(tenure, dict) else None
            if n is not None:
                labels['conductor_n'] = n
                labels['registry_n'] = n
                out['_room_conductor_n'] = n
        elif n is not None:
            out['_room_conductor_n'] = n
            labels.setdefault('conductor_n', n)
        return out

    # @beacon[
    #   id=opc-programs@ClaudeList._room_card,
    #   slice_labels=opc-programs,
    #   kind=ast,
    #   comment=Overlay current Room-unknown lifecycle onto card/1 while preserving its native version and store; after recovery replace missing or synthetic native facts with an honest version-zero room_only card, including request-local records without follower mutation.,
    # ]
    def _room_card(self, sid: str, card: dict | None, *, record: dict | None = None) -> dict | None:
        """Keep unknown Room readings authoritative; recovered missing native facts become Room-only, not live."""
        rec = record if isinstance(record, dict) else self.rows.get(sid)
        if not isinstance(rec, dict) or '_room_state' not in rec:
            return card
        unknown = rec.get('_room_state') == 'unknown'
        if not unknown and isinstance(card, dict) and 'room_unknown' not in (card.get('unknown') or ()):
            return card
        ver = (_card_version(card) or 0) if unknown else 0
        if unknown and record is None:
            ver = max(ver, _card_version(self.cards.get(sid)) or 0)
        raw_store = card.get('store') if unknown and isinstance(card, dict) and isinstance(card.get('store'), dict) else None
        store = (raw_store if raw_store and raw_store.get('kind') in session_card.STORE_KINDS else
                 {'kind': 'engine', 'identity': self.room_store_id[0] if self.room_store_id else None})
        prior_codes = [c for c in ((card.get('unknown') or ()) if unknown and isinstance(card, dict) else ())
                       if isinstance(c, str) and c and c != 'not_found']
        return session_card.unknown_card(
            id=sid, runtime='neon' if is_agy_execution(sid) else 'claude',
            native_id=rec.get('native_uuid'), generation=rec.get('generation'),
            identity={k: rec.get(k) for k in ('role', 'program', 'socket', 'parent', 'agent')
                      if rec.get(k) is not None},
            labels=rec.get('labels') or {}, store=store, version=ver,
            updated_at=rec.get('last_activity_at') or (card.get('updated_at') if isinstance(card, dict) else None),
            codes=tuple(dict.fromkeys(prior_codes + ['room_unknown' if unknown else 'room_only'])))

    def _hold(self, records, touched):
        values = [normalize_agy_record(raw) for raw in records]
        values = [value for value in values if isinstance(value, dict)
                  and isinstance(value.get('execution_id'), str)]
        for value in values:
            execution = value['execution_id']
            old = self.rows.get(execution)
            changed = old is None or (old != value and self._bytes(old) != self._bytes(value))
            self.rows[execution] = dict(value)
            if value.get('role') == 'Manager':
                self.manager_ids.add(execution)
            else:
                self.manager_ids.discard(execution)
            self.observed[execution] = self.clock()
            if changed:
                touched.add(execution)
        self._refresh_projections(values, touched)

    # @beacon[
    #   id=opc-programs@ClaudeList._refresh_projections,
    #   slice_labels=opc-programs,opc-host-callers,
    #   kind=ast,
    #   comment=Reconcile held rows from the follower's own Room inventory (self._room_items) independently of host summary changes; only held IDs that inventory does not back are read through room_sessions via pane_room, and an injected reader keeps its own answers. Changed canonical facts replace universe evidence and dirty the served row without any host RPC or new host observation timestamp.,
    # ]
    def _refresh_projections(self, records, touched):
        values = list(records)
        if self.facade.room is room_sessions:
            envelopes = {r['execution_id']: self._room_items[r['execution_id']] for r in values
                         if r['execution_id'] in self._room_items}
            missing = [r['execution_id'] for r in values if r['execution_id'] not in self._room_items]
            if missing:
                envelopes.update(self.facade._room_envelopes(missing))
        else:
            envelopes = self.facade._room_envelopes([r['execution_id'] for r in values]) if values else {}
        for record, projection in zip(values, self.facade._universe_rows(values, envelopes=envelopes)):
            execution = record['execution_id']
            old = self.evidence.get(execution)
            if old is None or self._bytes(old) != self._bytes(projection):
                self.evidence[execution] = projection
                touched.add(execution)

    def _project_record(self, record):
        """Join a held host record to its current canonical Room facts in one place."""
        projection = self.evidence.get(record.get('execution_id')) or {}
        return {**record, **{key: projection.get(key) for key in
                            ('phase', 'turn_live', 'settled', 'process_kept', 'lifecycle', 'projected')}}

    # @beacon[
    #   id=opc-programs@ClaudeList._drain_lookups,
    #   slice_labels=opc-programs,
    #   kind=ast,
    #   comment=Follower intake of newer lookup rows holds Room lifecycle and placement before card storage, enrolls transient cold native failures for recovery and clears recovery on real native cards. Known equal-version cards replace recovered Room overlays; obsolete Room-unknown lookups are ignored. Publishes with existing membership without host reads.,
    # ]
    def _drain_lookups(self, touched):
        """Hold authoritative lookup rows, carry transient native retry intent and preserve Room overlays."""
        with self.lookup_lock:
            entries = dict(self.lookup_rows)
        if not entries:
            return set()
        now = self.clock()
        host_entries = set()
        for execution, entry in entries.items():
            if _row_newer(entry, self.cards.get(execution), self.rows.get(execution)):
                if entry.record is not None:
                    if ('room_only' in (entry.card.get('unknown') or ())
                            or ('_room_state' in entry.record and execution not in self._room_items)):
                        merged = dict(entry.record)
                        if execution in self._room_items:
                            merged = self._merge_room_host(self._room_items[execution], merged)
                        else:
                            place = self._room_place(merged)
                            if place:
                                self.places[execution] = place
                            else:
                                self.places.pop(execution, None)
                    else:
                        merged = _card_to_record(entry.card, base=self.rows.get(execution), now=entry.at)
                        if merged is not None and execution in self._room_items:
                            merged = self._merge_room_host(self._room_items[execution], merged)
                    if merged is not None:
                        self._hold([merged], touched)
                        self.observed[execution] = entry.at
                self._store_card(execution, entry.card)
                if entry.retry_native:
                    self._card_recovery.add(execution)
                elif not {'room_only', 'room_unknown'} & set(entry.card.get('unknown') or ()):
                    self._card_recovery.discard(execution)
            if entry.row is not None:
                self.one_rows[execution] = now
                host_entries.add(execution)
        touched.update(host_entries)  # this lap closes their view membership
        old = self.snapshot
        if old is None or old.instance != self.instance:
            return set(entries)
        self._build(host_entries, old.members, complete=False)
        return set(entries)

    def _state(self, state, **fields):
        now = self.clock()
        self.host = {**self.host, **fields, 'state': state,
                     'since': self.host['since'] if self.host['state'] == state else now}
        old = self.snapshot
        if old is not None:
            self.snapshot = _ListSnapshot(old.instance, old.seq, old.rows, old.records, old.members,
                                          old.log, old.floor, dict(self.host), dict(self.health),
                                          old.cards, old.card_rev, old.card_revs)
        with self.condition:
            self.condition.notify_all()

    # @beacon[
    #   id=opc-programs@ClaudeList._fill,
    #   slice_labels=opc-programs,opc-room-api,opc-data-questions,
    #   kind=ast,
    #   comment=Room-owned Claude and Neon inventory refill validates the unfiltered head probe and both DRAIN_PAGE drains plus running programs before changing publication, enriches through native selectors with explicit enrichment-error disclosure, then commits lifecycle placement and the backend coverage baseline; cold/established-Room-loss/reset refills run without any temporary revision side channel, established Room loss retains the prior list, and initial no-store start keeps legacy host fill.,
    # ]
    def _fill(self, touched, views, *, reset=False):
        """Validate complete Room inventory, initialize backend coverage, and enrich its members natively."""
        room = None
        try:
            room = pane_room.open_room()
            if room is None:
                if self.room_store_id is not None:
                    self._room_error = 'established Room store unavailable'
                    raise ReaderError(502, 'read-failure', 'established Room store unavailable')
            else:
                store_id = pane_room.store_identity()
                try:
                    probe = room.changes(since=0, limit=1)
                except pane_room.ROOM_READ_ERRORS:
                    probe = None
                probe_ok = (isinstance(probe, dict) and bool(probe.get('ok'))
                            and (probe.get('coverage') or {}).get('store') != 'silent'
                            and isinstance((probe.get('data') or {}).get('head'), int)
                            and not isinstance((probe.get('data') or {}).get('head'), bool))
                try:
                    cc_items, cc_ans = pane_room.drain_sessions(
                        room, backend='claude', page_size=pane_room.DRAIN_PAGE)
                except pane_room.ROOM_READ_ERRORS:
                    cc_items, cc_ans = [], None
                try:
                    agy_items, agy_ans = pane_room.drain_sessions(
                        room, backend='antigravity', page_size=pane_room.DRAIN_PAGE)
                except pane_room.ROOM_READ_ERRORS:
                    agy_items, agy_ans = [], None
                if not (probe_ok and pane_room.drain_ok(cc_ans) and pane_room.drain_ok(agy_ans)):
                    self._room_error = 'Room inventory drain failed'
                    raise ReaderError(502, 'read-failure', 'Room inventory drain failed')
                self._room_error = None
                try:
                    prog_items, prog_ans = pane_room.drain_programs(room, running=True, page_size=200)
                except pane_room.ROOM_READ_ERRORS as error:
                    self._programs_error = _drain_reason(None, error, 'Room programs drain failed')
                else:
                    if (pane_room.drain_ok(prog_ans)
                            and not (prog_ans.get('has_more') and prog_ans.get('next_cursor'))):
                        self._running_program_cores = {
                            core for item in prog_items if isinstance(item, dict)
                            and (core := _program_core(item.get('program')))}
                        self._programs_error = None
                        self._room_observed_at = float(self.clock())
                    else:
                        self._programs_error = _drain_reason(prog_ans, None, 'Room programs drain failed')

                self._state('filling')
                host_by_id: dict[str, dict] = {}
                enrichment_errors: list[str] = []
                try:
                    for r in self._read('list', summary=True, role='Manager'):
                        if isinstance(r, dict) and isinstance(r.get('execution_id'), str):
                            host_by_id[r['execution_id']] = r
                except ReaderError as error:
                    enrichment_errors.append(f'native host enrichment failed: {error}')
                    self._host_error = None
                covered = {'Manager'}
                settings = self.facade.universe.settings
                for view in sorted(views - {'Manager'}, key=lambda v: ('all', 'month', 'week', 'live').index(v)):
                    if ((view == 'week' and covered & {'month', 'all'})
                            or (view == 'month' and 'all' in covered)
                            or (view == 'live' and covered & {'week', 'month', 'all'})):
                        continue
                    params = ({'live': True} if view == 'live' else {'all': True} if view == 'all' else
                              {'window_days': settings.view_wide_window_days if view == 'month'
                               else settings.view_window_days})
                    try:
                        for r in self._read('list', summary=True, **params):
                            if isinstance(r, dict) and isinstance(r.get('execution_id'), str):
                                host_by_id[r['execution_id']] = r
                        covered.add(view)
                    except ReaderError as error:
                        enrichment_errors.append(f'native host enrichment failed: {error}')
                        self._host_error = None
                if self._agy_enabled():
                    try:
                        for selected in agy_pages(lambda **cursor: self._read(
                                'antigravity', operation='select', by='role', value='Manager', **cursor)):
                            for r in selected.get('rows') or ():
                                if isinstance(r, dict):
                                    norm = normalize_agy_record(r)
                                    if isinstance(norm.get('execution_id'), str):
                                        host_by_id[norm['execution_id']] = norm
                    except ReaderError as error:
                        enrichment_errors.append(f'native host enrichment failed: {error}')
                        self._host_error = None
                    for item in agy_items:
                        sid = item.get('id')
                        if not isinstance(sid, str) or sid in host_by_id:
                            continue
                        try:
                            for norm in self._agy_select_one(sid):
                                if isinstance(norm.get('execution_id'), str):
                                    host_by_id[norm['execution_id']] = norm
                        except ReaderError as error:
                            enrichment_errors.append(f'native host enrichment failed: {error}')
                            self._host_error = None
                            break
                self._enrichment_error = '; '.join(dict.fromkeys(enrichment_errors)) or None

                reset = reset or (self.room_store_id is not None and store_id != self.room_store_id)
                if reset:
                    self.instance, self.seq, self.log, self.floor = secrets.token_hex(12), 0, (), 0
                    self.encoded = {}
                    self.card_rev = 0
                    self._cards_dirty = set(self.cards)
                previous = set(self.rows)
                self.rows, self._room_items, self.places = {}, {}, {}
                self.observed, self.evidence, self.signatures = {}, {}, {}
                self.manager_ids = set()
                self.loaded, self.programs, self.ids = set(), set(), set()
                self._places_complete = True
                merged = []
                for item in (*cc_items, *agy_items):
                    sid = item['id']
                    self._apply_room_place(sid, item)
                    merged.append(self._merge_room_host(item, host_by_id.get(sid)))
                self._hold(merged, touched)
                for missing in set(self.one_rows) - set(self.rows):
                    self.one_rows.pop(missing, None)
                self.manager_selection = {r['execution_id'] for r in merged if r.get('role') == 'Manager'}
                self.loaded.update({'Manager', 'week', 'month', 'all', 'live'})
                self.room_store_id = store_id
                self.room_cursor = int(probe['data']['head'])
                self.room_coverage = dict(cc_ans.get('coverage') or {})
                self._room_observed_at = float(self.clock())
                self._room_error = None
                touched.update(previous)
                return
        finally:
            pane_room.close_room(room)

        # A genuinely initial no-store start retains the existing host-only path.
        self._state('filling')
        if self.health.get('questions') == 1:
            probe = self._read('changes', since=HELD_PROBE_SINCE, fields='card', limit=1)
            store, version = probe.get('store'), probe.get('version')
            if type(version) is not int or store is None:
                raise ReaderError(502, 'read-failure', 'the App could not read the Claude list version')
            reset = reset or (self.host_store is not None and
                             (store != self.host_store or version < self.host_version))
            self.host_store, self.host_version = store, version
        if reset:
            self.instance, self.seq, self.log, self.floor = secrets.token_hex(12), 0, (), 0
            self.encoded = {}
            self.card_rev = 0
            self._cards_dirty = set(self.cards)
        previous = set(self.rows)
        self.rows, self.observed, self.evidence = {}, {}, {}
        self.signatures = {}
        self.manager_ids = set()
        self.loaded, self.programs, self.ids = set(), set(), set()
        manager_rows = self._read('list', summary=True, role='Manager')
        self.manager_selection = {r.get('execution_id') for r in manager_rows if r.get('role') == 'Manager'}
        self._hold(manager_rows, touched)
        if self._agy_enabled():
            try:
                agy_probe = self._read('antigravity', operation='changes', since=HELD_PROBE_SINCE, limit=1)
                agy_store, agy_version = agy_probe.get('store'), agy_probe.get('version')
                if type(agy_version) is int and agy_store is not None:
                    self.agy_store, self.agy_version = agy_store, agy_version
                agy_rows = [normalize_agy_record(r)
                            for agy_selected in agy_pages(lambda **cursor: self._read(
                                'antigravity', operation='select', by='role', value='Manager', **cursor))
                            for r in (agy_selected.get('rows') or ())
                            if isinstance(r, dict) and r.get('role') == 'Manager']
                self.manager_selection.update(r.get('execution_id') for r in agy_rows if r.get('execution_id'))
                self._hold(agy_rows, touched)
            except ReaderError:
                pass  # a host without Antigravity Manager support keeps the Claude list healthy
        self.loaded.add('Manager')
        # Publish the small view before any window read, at startup and on refill.
        managers = frozenset(k for k in self.manager_ids if self._manager(self.rows[k]))
        partial_members = {**(self.snapshot.members if self.snapshot is not None else {}), 'Manager': managers}
        if not reset or self.snapshot is None:
            self._build(touched, partial_members, complete=False)
            touched.difference_update(managers)
        for view in sorted(views - {'Manager'}, key=lambda v: ('all', 'month', 'week', 'live').index(v)):
            self._load_view(view, touched)
        if self.one_rows:
            wanted = set(self.one_rows)
            cc_wanted = sorted(k for k in wanted if not is_agy_execution(k))
            agy_wanted = sorted(k for k in wanted if is_agy_execution(k))
            exact = list(self._read('list', summary=True, execution_ids=cc_wanted)) if cc_wanted else []
            for execution in agy_wanted:
                exact.extend(self._agy_select_one(execution))
            found = {r.get('execution_id') for r in exact}
            for missing in wanted - found:
                self.one_rows.pop(missing, None)
            self._hold(exact, touched)
            touched.update(wanted)
        touched.update(previous)

    def _load_view(self, view, touched):
        covered = ((view == 'week' and self.loaded & {'month', 'all'}) or
                   (view == 'month' and 'all' in self.loaded) or
                   (view == 'live' and self.loaded & {'week', 'month', 'all'}))
        if covered:
            self.loaded.add(view)
            return
        if view == 'Manager':
            params = {'role': 'Manager'}
        elif view == 'live':
            params = {'live': True}
        elif view == 'all':
            params = {'all': True}
        else:
            settings = self.facade.universe.settings
            params = {'window_days': settings.view_wide_window_days if view == 'month' else settings.view_window_days}
        self._hold(self._read('list', summary=True, **params), touched)
        self.loaded.add(view)

    # @beacon[
    #   id=opc-programs@ClaudeList._membership,
    #   slice_labels=opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=Close views over canonical projected evidence and Room program or exact session edges, admitting every running Room program's sessions into week whatever their age; commit coverage and signatures only after successful closure so failed reads retry unchanged demand. Canonical process retention and lifecycle govern live membership while unknown rows remain non-live; pins seals windows and native startup inventory keep their existing lanes.,
    # ]
    def _membership(self, views, touched, force, *, room_full_fill=False):
        """Close program and parent edges without caching failed Room reads as covered."""
        f, now = self.facade, self.clock()
        pins = f.universe.membership()
        default_ledger = (getattr(f.universe.ledger, '__module__', None) == 'oc_seal_ledger'
                          and getattr(f.universe.ledger, '__name__', None) == 'read')
        if (default_ledger and self._ledger_cache is not None
                and not force and not room_full_fill and now - self._ledger_at < 10.0):
            ledger = self._ledger_cache
        else:
            ledger = f.universe.ledger()
            if default_ledger:
                self._ledger_cache = ledger
                self._ledger_at = now
        with f.universe.lock:
            other = f.universe._rows['opencode']
            idle_cc, idle_oc = f.universe._idle['claude'], f.universe._idle['opencode']
        settings = f.universe.settings
        running_cores = set(self._running_program_cores) | {
            core for item in self._room_items.values()
            if isinstance(item, dict) and item.get('turn_live') is True
            and (core := _program_core(item.get('program')))}
        other_input = (id(other), int(now // 60))
        if self.other_input != other_input:
            # Activity timestamps moving inside the same window do not change
            # membership. An OpenCode publication must not make us walk the week
            # merely because a running session emitted another event.
            by_key = {r['key']: (r.get('program'), r.get('parent_key'), bool(r.get('manager')), bool(r.get('live')),
                      r.get('last_at', 0) >= (now - settings.view_window_days * 86400) * 1000,
                      r.get('last_at', 0) >= (now - settings.view_wide_window_days * 86400) * 1000) for r in other}
            self.other_signature = tuple(sorted(by_key.items()))
            self.other_input = other_input
        inputs = (frozenset(pins), frozenset(ledger), self.other_signature, id(idle_cc), id(idle_oc),
                  frozenset(views), int(now // 60), self.health.get('list_window_days'),
                  frozenset(running_cores))
        changed = force or inputs != self.inputs
        new_signatures = {}
        for execution in touched:
            r = self.evidence.get(execution)
            if r is None:
                changed = True
                continue
            signature = (r['program'], r['parent_key'], r['manager'], r['live'],
                         r['last_at'] >= (now - settings.view_window_days * 86400) * 1000,
                         r['last_at'] >= (now - settings.view_wide_window_days * 86400) * 1000,
                          self._manager(self.rows[execution]), f._terminal(self._project_record(self.rows[execution])),
                          r['program'] in running_cores)
            changed |= signature != self.signatures.get(execution)
            new_signatures[execution] = signature
        if not changed:
            if touched:
                f.universe.publish('claude', self.evidence.values())
            return self.members
        pinned_ids = {key[len('session:claude:'):].split('/agent-', 1)[0] for key in pins
                      if key.startswith('session:claude:')} | {
                      key[len('session:antigravity:'):] for key in pins
                      if key.startswith('session:antigravity:')}
        window_views = views & {'week', 'month'}
        candidates = {view: {k for k, row in self.rows.items() if host_in_window(row, now - (
            settings.view_wide_window_days if view == 'month' else settings.view_window_days) * 86400)}
                      for view in window_views}
        wanted_ids = {view: set(pinned_ids) for view in window_views}
        wanted_cores = {view: {key[len('program:'):] for key in pins if key.startswith('program:')}
                        for view in window_views}
        if 'week' in wanted_cores:
            wanted_cores['week'].update(running_cores)
        requested_ids = set(self.ids)
        requested_programs = set(self.programs)
        from universe import universe, unit_keys
        while True:
            selected, assignments = {}, {}
            for view in window_views:
                ids = candidates[view]
                ids.update(k for k in wanted_ids[view] if k in self.rows)
                ids.update(k for k, row in self.rows.items() if list_program(row) in wanted_cores[view])
                evidence = tuple(self.evidence[k] for k in sorted(ids))
                cc, oc = (*evidence, *idle_cc), (*other, *idle_oc)
                assignments[view] = unit_keys((*cc, *oc))
                selected[view] = universe(view, now * 1000, cc, oc, ledger, pins, settings=settings)
                if view == 'week' and running_cores:
                    selected[view] = selected[view] | {f'program:{core}' for core in running_cores}
                wanted_cores[view].update(unit[len('program:'):] for unit in selected[view]
                                          if unit.startswith('program:'))
                wanted_ids[view].update(r['parent_key'].split(':', 1)[1] for r in evidence
                    if (r.get('parent_key') or '').startswith(('claude:', 'antigravity:')) and
                    assignments[view].get(r['key']) in selected[view])
            cores = set().union(*wanted_cores.values()) if wanted_cores else set()
            ids = set().union(*wanted_ids.values()) if wanted_ids else set()
            missing_cores, missing_ids = cores - requested_programs, ids - requested_ids
            if room_full_fill and (missing_cores or missing_ids):
                # Room _fill just drained every claude and antigravity row uncapped, so all
                # indexed program members and parents for those backends are already in self.rows.
                requested_programs.update(missing_cores)
                requested_ids.update(missing_ids)
                missing_cores, missing_ids = set(), set()
            if not missing_cores and not missing_ids:
                # New edges can name rows already held for a different view. Close
                # them before stopping, but never let that wider view seed this one.
                pending = any((wanted_ids[v] & self.rows.keys()) - candidates[v] or
                              any(k not in candidates[v] and list_program(r) in wanted_cores[v]
                                  for k, r in self.rows.items()) for v in window_views)
                if not pending:
                    break
                continue
            room = None
            try:
                room = pane_room.open_room()
                if room is not None:
                    fetched, covered_cores, covered_ids = [], set(), set()
                    for core in sorted(missing_cores):
                        try:
                            _, p_items, p_ans = pane_room.drain_program_sessions(
                                room, f'[ap:{core}]', page_size=pane_room.DRAIN_PAGE, index_only=True)
                        except pane_room.ROOM_READ_ERRORS as error:
                            raise ReaderError(502, 'read-failure',
                                              f'Room program membership drain failed for {core}') from error
                        if pane_room.drain_ok(p_ans):
                            fetched.extend(item for item in p_items
                                           if isinstance(item, dict) and isinstance(item.get('id'), str)
                                           and item['id'].startswith(('cc-', 'agy-')))
                            covered_cores.add(core)
                        elif isinstance(p_ans, dict) and (p_ans.get('error') or {}).get('code') == 'not_found':
                            covered_cores.add(core)
                        else:
                            raise ReaderError(502, 'read-failure',
                                              f'Room program membership drain failed for {core}')
                    for sid in sorted(missing_ids):
                        if not sid.startswith(('cc-', 'agy-')):
                            covered_ids.add(sid)
                            continue
                        try:
                            res = room.session(sid, index_only=True)
                        except pane_room.ROOM_READ_ERRORS as error:
                            raise ReaderError(502, 'read-failure',
                                              f'Room session membership lookup failed for {sid}') from error
                        if (isinstance(res, dict) and res.get('ok')
                                and (res.get('coverage') or {}).get('store') != 'silent'
                                and isinstance(res.get('data'), dict) and isinstance(res['data'].get('id'), str)):
                            fetched.append(res['data'])
                            covered_ids.add(sid)
                        elif isinstance(res, dict) and (res.get('error') or {}).get('code') == 'not_found':
                            covered_ids.add(sid)
                        else:
                            raise ReaderError(502, 'read-failure',
                                              f'Room session membership lookup failed for {sid}')
                    requested_programs.update(covered_cores)
                    requested_ids.update(covered_ids)
                    for item in fetched:
                        sid = item['id']
                        self._apply_room_place(sid, item)
                        self._hold([self._merge_room_host(item, self.rows.get(sid))], touched)
                else:
                    if self.room_store_id is not None:
                        raise ReaderError(502, 'read-failure',
                                          'established Room store unavailable during membership closure')
                    cc_missing = sorted(k for k in missing_ids if not is_agy_execution(k))
                    agy_missing = sorted(k for k in missing_ids if is_agy_execution(k))
                    params = {}
                    if missing_cores:
                        params['programs'] = sorted(missing_cores)
                        requested_programs.update(missing_cores)
                    if cc_missing:
                        params['execution_ids'] = cc_missing
                    if missing_ids:
                        requested_ids.update(missing_ids)
                    if params:
                        self._hold(self._read('list', summary=True, **params), touched)
                    for execution in agy_missing:
                        self._hold(self._agy_select_one(execution), touched)
            finally:
                pane_room.close_room(room)
        self.inputs = inputs
        self.signatures.update(new_signatures)
        self.programs = requested_programs
        self.ids = requested_ids
        members = {}
        for view in views:
            if view == 'Manager':
                members[view] = frozenset(k for k in self.manager_ids if self._manager(self.rows[k]))
            elif view == 'live':
                members[view] = frozenset(k for k, r in self.rows.items()
                                          if self.evidence[k].get('process_kept') is True
                                          and r.get('_room_state') != 'unknown'
                                          and not f._terminal(self._project_record(r)))
            elif view == 'all':
                members[view] = frozenset(self.rows)
            else:
                members[view] = frozenset(k for k in candidates[view]
                                          if assignments[view].get(self.evidence[k]['key']) in selected[view])
        self.members = members
        f.universe.publish('claude', self.evidence.values())
        # Drop rows retained solely by a view no longer asked for. Manager rows remain
        # available to successors; full-list cursors still own their old immutable root.
        kept = set().union(*members.values(), self.one_rows)
        if 'all' not in views:
            for execution in set(self.rows) - kept:
                self.rows.pop(execution, None)
                self.evidence.pop(execution, None)
                self.observed.pop(execution, None)
                self.signatures.pop(execution, None)
                self.manager_ids.discard(execution)
        self.loaded.intersection_update(views)
        self.programs.intersection_update(cores)
        self.ids.intersection_update(ids)
        return members

    @staticmethod
    def _bytes(row):
        def factual(value):
            if isinstance(value, dict):
                return {k: factual(v) for k, v in value.items() if k not in (
                    'observedAt', 'settled_age_seconds', 'collected_settled_age_seconds',
                    'duration', 'age_seconds', 'ageSeconds')}
            if isinstance(value, list):
                return [factual(v) for v in value]
            return value
        return json.dumps(factual(row), sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()

    def _build(self, touched, members, *, complete):
        f, now, old = self.facade, self.clock(), self.snapshot
        root = old.rows if old is not None and old.instance == self.instance else _ListRows()
        records = old.records if old is not None and old.instance == self.instance else _ListRows()
        previous_members = old.members if old is not None and old.instance == self.instance else {}
        same_members = (old is not None and old.instance == self.instance and
                        members.keys() == old.members.keys() and
                        all(ids is old.members[view] for view, ids in members.items()) and
                        self.one_rows.keys() == self.published_one_rows)
        previous_admitted = self.admitted if old is not None and old.instance == self.instance else frozenset()
        admitted = (previous_admitted if same_members and not self.one_rows else
                    frozenset().union(*members.values(), self.one_rows))
        todo = (set(touched) if same_members else set(touched) | (admitted - previous_admitted)) & admitted
        managers = [self._project_record(self.rows[k]) for k in self.manager_ids]
        for record in managers:
            if self.names.get(record.get('native_uuid')) and not record.get('label'):
                record['label'] = self.names[record['native_uuid']]
        successors = f._successors(managers)
        todo.update(k for k in set(successors) | set(self.successors)
                    if successors.get(k) != self.successors.get(k) and k in admitted)
        self.successors = successors
        if not self._places_complete and todo:
            legacy_todo = [k for k in todo if k in self.rows and not self._is_room_provenance(k)]
            if legacy_todo:
                placed = f._placed([self.rows[k] for k in legacy_todo])
                for execution in legacy_todo:
                    self.places.pop(execution, None)
                self.places.update(placed)
        built, failed = self._display_rows([self.rows[k] for k in todo if k in self.rows], successors,
                                           self.places, self.observed, now)
        for execution in failed:
            self.mark_dirty(execution)
        changed = set()
        for row in built:
            execution = row['executionId']
            records = records.put(execution, self._project_record(self.rows[execution]))
            data = self._bytes(row)
            if self.encoded.get(execution) != data or root.get(execution) is None:
                root = root.put(execution, row)
                self.encoded[execution] = data
                changed.add(execution)
        removed = frozenset() if same_members else previous_admitted - admitted
        for execution in removed:
            if execution not in self.one_rows:
                root = root.put(execution, None)
                records = records.put(execution, None)
                self.encoded.pop(execution, None)
        membership_changes = set()
        if not same_members:
            for view in set(members) | set(previous_members):
                membership_changes.update(members.get(view, frozenset()) ^ previous_members.get(view, frozenset()))
        entries = []
        for execution in sorted(changed | removed | membership_changes):
            before = frozenset(v for v, ids in previous_members.items() if execution in ids)
            after = frozenset(v for v, ids in members.items() if execution in ids and root.get(execution) is not None)
            self.seq += 1
            entries.append((self.seq, now, execution, before, after))
        log = self.log + tuple(entries)
        expired = 0
        while expired < len(log) and log[expired][1] < now - LIST_LOG_SECONDS:
            self.floor = log[expired][0]
            expired += 1
        self.log = log[expired:]
        cards = old.cards if old is not None and old.instance == self.instance else _ListRows()
        card_revs = old.card_revs if old is not None and old.instance == self.instance else _ListRows()
        cards_todo = set(self.cards) if (old is None or old.instance != self.instance) else set(self._cards_dirty)
        self._cards_dirty.clear()
        for sid in sorted(cards_todo):
            current_card = self.cards.get(sid)
            if current_card is None:
                if cards.get(sid) is not None:
                    cards = cards.put(sid, None)
                    card_revs = card_revs.put(sid, None)
                    self.card_rev += 1
            else:
                cards = cards.put(sid, current_card)
                self.card_rev += 1
                card_revs = card_revs.put(sid, self.card_rev)
        if complete:
            self.host = {**self.host, 'state': 'ok', 'since': now if self.host['state'] != 'ok' else self.host['since'],
                         'rowsAsOf': now}
        self.snapshot = _ListSnapshot(self.instance, self.seq, root, records, dict(members), self.log,
                                      self.floor, dict(self.host), dict(self.health),
                                      cards, self.card_rev, card_revs)
        if old is None or old.version != self.snapshot.version:
            with self.condition:
                self.orders = {k: v for k, v in self.orders.items() if k[0] == self.snapshot.version}
        self.admitted = admitted
        self.published_one_rows = frozenset(self.one_rows)
        with self.lookup_lock:  # a lookup row leaves once a published snapshot holds its id at its version or later
            for execution in [k for k, entry in self.lookup_rows.items()
                              if (entry.row is None or root.get(k) is not None)
                              and cards.get(k) is not None
                              and not _row_newer(entry, cards.get(k), records.get(k))]:
                del self.lookup_rows[execution]
        for row in built:
            self.pin(row)
        with self.condition:
            self.condition.notify_all()

    def _display_rows(self, records, successors, places, observed, now):
        """The display rows of held records, shared by the follower's build and the lookup lane: names, the row
        projection (no host or transcript read), observedAt, display labels and launch rows. Returns (rows, the ids
        whose build failed); one damaged build never discards another row."""
        f, built, failed = self.facade, [], []
        for record in records:
            execution = record.get('execution_id')
            try:
                record = self._project_record(record)
                if self.names.get(record.get('native_uuid')) and not record.get('label'):
                    record['label'] = self.names[record['native_uuid']]
                row = f._list_row(record, successors.get(execution), places.get(execution))
                row['observedAt'] = observed.get(execution, now)
                built.append(row)
            except Exception as error:
                failed.append(execution)
                print(f'Claude list row build failed for {execution}: {error}', file=sys.stderr, flush=True)
        try:
            if f.names is not None:
                from claude_launch import apply_names
                apply_names(built, self.names)
            f.history.label_sessions(built)
            if f.list_launch_rows is not None:
                built = f.list_launch_rows.attach(built, 'executionId')
        except Exception as error:
            print(f'Claude list display labels unavailable: {error}', file=sys.stderr, flush=True)
        for row in built:
            attach_display_projection(row)
        return built, failed

    @staticmethod
    def _card_signature(card):
        """Canonical bytes of one card/1 ignoring benign tick_age_ms jitter while keeping writer.stalled/behind."""
        if not isinstance(card, dict):
            return b''
        copy_card = dict(card)
        writer = copy_card.get('writer')
        if isinstance(writer, dict):
            copy_card['writer'] = {k: v for k, v in writer.items() if k != 'tick_age_ms'}
        return json.dumps(copy_card, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()

    def _store_card(self, sid, card, *, force=False):
        if not isinstance(card, dict):
            return False
        card = self._room_card(sid, card)
        if (self.rows.get(sid) or {}).get('_room_state') == 'unknown':
            force = True
        old = self.cards.get(sid)
        if old is not None and not force:
            old_store = (old.get('store') or {}).get('identity')
            new_store = (card.get('store') or {}).get('identity')
            old_ver, new_ver = _card_version(old), _card_version(card)
            if old_store == new_store and old_ver is not None and new_ver is not None and new_ver < old_ver:
                return False
        changed = old is None or self._card_signature(old) != self._card_signature(card)
        self.cards[sid] = deepcopy(card)
        if changed:
            self._cards_dirty.add(sid)
        return changed

    def _overlay_unknown_cards(self, wanted_cards):
        """Publish unknown cards even when native sync has no group or no matching host card."""
        for sid in sorted(wanted_cards):
            if (self.rows.get(sid) or {}).get('_room_state') == 'unknown':
                self._store_card(sid, self._room_card(sid, self.cards.get(sid)), force=True)

    # @beacon[
    #   id=opc-programs@ClaudeList._sync_cards,
    #   slice_labels=opc-programs,opc-host-callers,opc-pane,opc-room-api,
    #   kind=ast,
    #   comment=Maintain watched card/1 sessions through native changes and exact reads; retry recovered Room overlays across transient read failures or disabled Neon reads at unchanged native versions, settle confirmed native absence without hot polling, and overlay every current Room-unknown lifecycle.,
    # ]
    def _sync_cards(self, wanted_cards, lap_feed):
        """Retry watched recovery until native facts or confirmed absence arrive; preserve current Room unknown."""
        recovering = self._card_recovery
        recovering.intersection_update(wanted_cards)
        for sid in list(self.cards):
            if sid not in wanted_cards:
                self.cards.pop(sid, None)
                self._cards_dirty.add(sid)
            elif ('room_unknown' in (self.cards[sid].get('unknown') or ())
                  and (self.rows.get(sid) or {}).get('_room_state') != 'unknown'):
                recovering.add(sid)
                self.cards.pop(sid, None)
                self._cards_dirty.add(sid)
                # Native reads can be absent or fail. Clear the obsolete Room overlay either way,
                # then replace this honest Room-only card with the exact native card on this lap.
                self._store_card(sid, self._room_card(sid, None), force=True)
        if lap_feed.get('refill_claude_reset'):
            self.card_cursor.pop('claude', None)
            for sid in [k for k in self.cards if seat_turn._store_of(k) == 'claude']:
                self.cards.pop(sid, None)
                self._cards_dirty.add(sid)
        if lap_feed.get('refill_agy_reset'):
            self.card_cursor.pop('antigravity', None)
            for sid in [k for k in self.cards if seat_turn._store_of(k) == 'antigravity']:
                self.cards.pop(sid, None)
                self._cards_dirty.add(sid)
        if not wanted_cards:
            return
        groups = {}
        for sid in sorted(wanted_cards):
            store_name = seat_turn._store_of(sid)
            if store_name == 'antigravity' and self.health and not self._agy_enabled():
                continue
            groups.setdefault(store_name, []).append(sid)
        if not groups:
            self._overlay_unknown_cards(wanted_cards)
            return

        # Seed missing host cursors from this lap's drain start so we never scan from version 0.
        if 'claude' in groups and 'claude' not in self.card_cursor:
            cc_feed = lap_feed.get('claude')
            if cc_feed is not None:
                self.card_cursor['claude'] = {'store': cc_feed['from_store'], 'version': cc_feed['from_version']}
            elif self.host_store is not None and self.host_version is not None:
                self.card_cursor['claude'] = {'store': self.host_store, 'version': self.host_version}
        if 'antigravity' in groups and 'antigravity' not in self.card_cursor:
            agy_feed = lap_feed.get('agy')
            if agy_feed is not None:
                self.card_cursor['antigravity'] = {'store': agy_feed['from_store'], 'version': agy_feed['from_version']}
            elif self.agy_store is not None and self.agy_version is not None:
                self.card_cursor['antigravity'] = {'store': self.agy_store, 'version': self.agy_version}

        # Only attach a lap feed when the card cursor matches its store identity.
        usable_feed = {}
        cc_feed = lap_feed.get('claude')
        if (cc_feed is not None and (self.card_cursor.get('claude') or {}).get('store') == cc_feed['from_store']):
            usable_feed['claude'] = cc_feed
        agy_feed = lap_feed.get('agy')
        if (agy_feed is not None and (self.card_cursor.get('antigravity') or {}).get('store') == agy_feed['from_store']):
            usable_feed['agy'] = agy_feed

        client = _LapCardClient(self._read, lap_feed=usable_feed)
        token = seat_turn._reader_client.set(client)
        try:
            for store_name, store_ids in groups.items():
                if store_name == 'engine' and 'engine' not in self.card_cursor:
                    # Newly entering OpenCode ids read once via seat_turn.card before establishing the head cursor.
                    seed_identity, seed_version = None, 0
                    for sid in store_ids:
                        if sid not in self.cards:
                            card = seat_turn.card(sid, fresh_if_stale=False)
                            if 'not_found' not in (card.get('unknown') or ()):
                                self._store_card(sid, card, force=True)
                            st = (card.get('store') or {}).get('identity')
                            ver = _card_version(card)
                            if st is not None:
                                seed_identity = st
                            if ver is not None and ver > seed_version:
                                seed_version = ver
                    if seed_identity is not None:
                        self.card_cursor['engine'] = {'identity': seed_identity, 'version': seed_version}
                if store_name == 'antigravity':
                    # W1-F3 P7: no Neon host-summary changes poll; each watched card is read exactly.
                    for sid in store_ids:
                        card = seat_turn.card(sid, fresh_if_stale=False)
                        if 'not_found' not in (card.get('unknown') or ()):
                            self._store_card(sid, card, force=True)
                            version = _card_version(card)
                            if version is not None:
                                store = card.get('store')
                                self.card_cursor['antigravity'] = {
                                    'store': store.get('identity') if isinstance(store, dict) else store,
                                    'version': version}
                        recovering.discard(sid)
                    continue
                client.last_error = None
                sub_cursor = {store_name: dict(self.card_cursor[store_name])} if store_name in self.card_cursor else {}
                # Call seat_turn.changes per store so it runs synchronously on this thread (ContextVar preserved).
                answer = seat_turn.changes(sub_cursor, ids=store_ids, hold_s=0)
                if client.last_error is not None and client.last_error is self._host_error:
                    raise client.last_error
                new_cursor = (answer.get('cursor') or {}).get(store_name)
                if new_cursor:
                    self.card_cursor[store_name] = new_cursor
                store_reset = bool((answer.get('reset') or {}).get(store_name))
                writer = (answer.get('writers') or {}).get(store_name)
                returned_ids = set()
                for card in answer.get('cards') or ():
                    cid = card.get('id')
                    if not isinstance(cid, str) or cid not in wanted_cards:
                        continue
                    returned_ids.add(cid)
                    self._store_card(cid, card, force=store_reset)
                    recovering.discard(cid)
                if store_reset:
                    for sid in store_ids:
                        if sid not in returned_ids and sid in self.cards:
                            self.cards.pop(sid, None)
                            self._cards_dirty.add(sid)
                if isinstance(writer, dict):
                    for sid in store_ids:
                        if sid not in returned_ids and sid in self.cards:
                            refreshed = seat_turn._writer(self.cards[sid], writer)
                            self._store_card(sid, refreshed, force=True)
                with self.lookup_lock:
                    in_flight = set(self.lookup_reads)
                for sid in store_ids:
                    if ((sid in recovering and sid not in returned_ids)
                            or (sid not in self.cards and sid not in in_flight)):
                        client.last_error = None
                        card = seat_turn.card(sid, fresh_if_stale=False)
                        if client.last_error is not None and client.last_error is self._host_error:
                            raise client.last_error
                        recovering.discard(sid)
                        if 'not_found' in (card.get('unknown') or ()):
                            continue
                        self._store_card(sid, card, force=True)
        finally:
            seat_turn._reader_client.reset(token)
        self._overlay_unknown_cards(wanted_cards)

    # @beacon[
    #   id=opc-pane@ClaudeList.follow,
    #   slice_labels=opc-pane,opc-host-callers,opc-programs,opc-room-api,
    #   kind=ast,
    #   comment=Single list and card-map writer following paged Room changes narrowed by the canonical SESSION_EVENT_KINDS (filtered to EVENT_KINDS) plus O(1) backend coverage via Room.sessions(running=True, state='ended', limit=1) (zero tenure scans); per-session events reconcile only their named session, program.changed refreshes running-program status via Room.programs(handles=...) without draining program sessions, structural program events (leg/tenure/conductor) apply drained p_items directly without per-session re-queries, persistently-unknown rows on healthy coverage throttle redundant re-probes to 30 s while outages and coverage transitions probe immediately, and large session batches read via Room.sessions_by_id. Canonical projections reconcile from the follower's own Room inventory on every path that updates it, so a steady healthy lap runs zero per-session Room scans and no host fallback, while an injected reader keeps its unconditional projection refresh. A cold lap or a reset=True answer runs exactly ONE clean _fill, with no temporary revision side channel. Preserve unknown lifecycle recovery degraded native enrichment lookup health and idle evidence; publish projected rows membership and watched cards together.,
    # ]
    def follow(self):
        """Follow Room changes and coverage; recover held unknown lifecycle without events or a coverage transition."""
        with self.follow_lock:
            started, now, cpu = time.monotonic(), self.clock(), time.thread_time()
            self._host_error = None
            self._places_complete = False
            with self.condition:
                views = {v for v, at in self.asked.items() if now - at <= HELD_IDLE_SECONDS}
                views.add('Manager')
                self.card_wanted = {k: at for k, at in self.card_wanted.items() if now - at <= HELD_IDLE_SECONDS}
                wanted_cards = set(self.card_wanted)
                touched, self.dirty = self.dirty, set()
            try:
                room = None
                try:
                    room = pane_room.open_room()
                    if room is None:
                        if self.room_store_id is not None:
                            self._room_error = 'established Room store unavailable'
                            raise ReaderError(502, 'read-failure', 'established Room store unavailable')
                        is_room = False
                    else:
                        is_room = True
                        self._places_complete = True
                        drained_lookups = self._drain_lookups(touched)
                        wanted_cards.update(drained_lookups)
                        current_store_id = pane_room.store_identity()
                        reset_store = (self.room_store_id is not None and current_store_id != self.room_store_id)
                        refill = (self.snapshot is None or self.room_cursor is None or reset_store)
                        if not refill and (views - self.loaded):
                            refill = True
                        if (not refill and self._enrichment_error is not None
                                and now - self._enrichment_retry_at >= 60):
                            # One bounded retry a minute while native enrichment is down: a recovered host
                            # re-enriches and clears the observation; a still-down one cannot fill-storm.
                            refill = True
                            self._enrichment_retry_at = now
                        force = refill
                        lap_feed = {}
                        changed_sessions, changed_programs, changed_program_status, removed_sessions = (
                            set(), set(), set(), set())
                        pending_cursor = self.room_cursor
                        reconcile_ok = True
                        reconcile_error = None
                        if not refill:
                            since = self.room_cursor
                            while True:
                                try:
                                    ans = room.changes(since=since, limit=100, kinds=_session_event_kinds())
                                except pane_room.ROOM_READ_ERRORS as error:
                                    self._room_error = 'Room changes drain failed'
                                    raise ReaderError(502, 'read-failure', 'Room changes drain failed') from error
                                if (not pane_room.drain_ok(ans)
                                        or (ans.get('coverage') or {}).get('store') == 'silent'
                                        or not isinstance(ans.get('data'), dict)):
                                    self._room_error = 'Room changes drain failed'
                                    raise ReaderError(502, 'read-failure', 'Room changes drain failed')
                                data = ans['data']
                                head = data.get('head')
                                if type(head) is not int:
                                    self._room_error = 'Room changes returned invalid head'
                                    raise ReaderError(502, 'read-failure', 'Room changes returned invalid head')
                                if data.get('reset') is True or head < since:
                                    refill = True
                                    reset_store = True
                                    break
                                for ev in ans['items']:
                                    if not isinstance(ev, dict):
                                        continue
                                    ev_kind = ev.get('kind')
                                    ev_sid = ev.get('session')
                                    if isinstance(ev_sid, str) and ev_sid.startswith(('cc-', 'agy-')):
                                        changed_sessions.add(ev_sid)
                                    ev_prog = ev.get('program')
                                    if isinstance(ev_prog, str) and ev_prog:
                                        if ev_kind == 'program.changed':
                                            changed_program_status.add(ev_prog)
                                        elif (ev_kind in ('leg.changed', 'conductor.seated', 'conductor.gone',
                                                          'tenure.changed')
                                              or not (isinstance(ev_sid, str) and ev_sid)):
                                            changed_programs.add(ev_prog)
                                next_cur = ans.get('next_cursor')
                                next_int = None
                                if next_cur is not None:
                                    if isinstance(next_cur, bool):
                                        self._room_error = 'Room changes returned invalid cursor'
                                        raise ReaderError(502, 'read-failure', 'Room changes returned invalid cursor')
                                    try:
                                        next_int = int(next_cur)
                                    except (TypeError, ValueError) as error:
                                        self._room_error = 'Room changes returned invalid cursor'
                                        raise ReaderError(
                                            502, 'read-failure', 'Room changes returned invalid cursor') from error
                                if ans.get('has_more'):
                                    if next_int is None or next_int <= since:
                                        self._room_error = 'Room changes cursor did not advance'
                                        raise ReaderError(
                                            502, 'read-failure', 'Room changes cursor did not advance')
                                    since = pending_cursor = next_int
                                else:
                                    pending_cursor = next_int if next_int is not None else head
                                    break
                            if not refill:
                                # Changes reports event-store coverage only. Feed silence has no per-session
                                # event, so ask Room.sessions(running=True, state='ended', limit=1): it returns
                                # exact backend coverage immediately without scanning sessions or tenures.
                                prev_room_error = self._room_error
                                try:
                                    coverage_answer = room.sessions(running=True, state='ended', limit=1)
                                except pane_room.ROOM_READ_ERRORS:
                                    coverage_answer = None
                                coverage = (coverage_answer.get('coverage') or {}
                                            if pane_room.drain_ok(coverage_answer) else {})
                                if coverage.get('store') == 'silent':
                                    coverage = {}  # a failed coverage read is unknown, not a failed event drain
                                if (pane_room.drain_ok(coverage_answer)
                                        and (coverage_answer.get('coverage') or {}).get('store') != 'silent'):
                                    self._room_observed_at = float(self.clock())
                                    self._room_error = None  # this lap's Room reads are clean: recover at once
                                else:
                                    self._room_error = 'Room coverage read failed'
                                    self._unknown_checked_at.clear()
                                if changed_program_status:
                                    self._ledger_at = -math.inf
                                if self.minute != int(now // 60):
                                    # Once a minute, not every one-second lap. Refill laps skip this: _fill
                                    # has just drained the running programs, and this lap never does a second fill.
                                    try:
                                        prog_items, prog_ans = pane_room.drain_programs(
                                            room, running=True, page_size=200)
                                    except pane_room.ROOM_READ_ERRORS as error:
                                        self._programs_error = _drain_reason(None, error, 'Room programs drain failed')
                                    else:
                                        if (pane_room.drain_ok(prog_ans)
                                                and not (prog_ans.get('has_more') and prog_ans.get('next_cursor'))):
                                            self._running_program_cores = {
                                                core for item in prog_items if isinstance(item, dict)
                                                and (core := _program_core(item.get('program')))}
                                            self._programs_error = None
                                        else:
                                            self._programs_error = _drain_reason(
                                                prog_ans, None, 'Room programs drain failed')
                                elif changed_program_status:
                                    # program.changed updates materialized summary status (running vs idle/sealed)
                                    # without altering indexed sessions; update running-program cores directly via
                                    # indexed Room.programs(handles=...) instead of draining program sessions.
                                    status_handles = sorted(changed_program_status)
                                    for start in range(0, len(status_handles), 200):
                                        chunk = status_handles[start:start + 200]
                                        try:
                                            prog_ans = room.programs(
                                                handles=chunk, include_sealed=True, limit=max(len(chunk), 20))
                                        except pane_room.ROOM_READ_ERRORS as error:
                                            self._programs_error = _drain_reason(
                                                None, error, 'Room programs read failed')
                                            break
                                        if pane_room.drain_ok(prog_ans):
                                            found_progs = {
                                                it.get('program'): it for it in (prog_ans.get('items') or ())
                                                if isinstance(it, dict) and isinstance(it.get('program'), str)
                                            }
                                            for handle in chunk:
                                                core = _program_core(handle)
                                                if not core:
                                                    continue
                                                item = found_progs.get(handle)
                                                if isinstance(item, dict) and item.get('status') == 'running':
                                                    self._running_program_cores.add(core)
                                                else:
                                                    self._running_program_cores.discard(core)
                                            self._programs_error = None
                                        else:
                                            self._programs_error = _drain_reason(
                                                prog_ans, None, 'Room programs read failed')
                                            break
                                if prev_room_error is not None:
                                    self._unknown_checked_at.clear()
                                for sid, held in tuple(self.rows.items()):
                                    backend = 'antigravity' if is_agy_execution(sid) else 'claude'
                                    current = coverage.get(backend, 'unknown')
                                    unread = current not in ('ok', 'stale')
                                    if unread or current != self.room_coverage.get(backend):
                                        self._unknown_checked_at.pop(sid, None)
                                        changed_sessions.add(sid)
                                    elif held.get('_room_state') == 'unknown':
                                        checked_at = self._unknown_checked_at.get(sid)
                                        if checked_at is None or now - checked_at >= 30.0:
                                            changed_sessions.add(sid)
                                    if unread:
                                        item = {**self._room_items.get(sid, {}), 'id': sid,
                                                'state': 'unknown', 'phase': 'unknown'}
                                        for stale_key in ('assessment', 'turn_live', 'settled', 'process_kept'):
                                            item.pop(stale_key, None)
                                        self._apply_room_place(sid, item)
                                        self._hold([self._merge_room_host(item, held)], touched)

                                def _apply_room_item(sid, item):
                                    backend = 'antigravity' if is_agy_execution(sid) else 'claude'
                                    if coverage.get(backend, 'unknown') not in ('ok', 'stale'):
                                        item = {**item, 'state': 'unknown', 'phase': 'unknown'}
                                        for stale_key in ('assessment', 'turn_live', 'settled',
                                                          'process_kept'):
                                            item.pop(stale_key, None)
                                        self._unknown_checked_at.pop(sid, None)
                                    elif (item.get('state') or 'unknown') == 'unknown':
                                        self._unknown_checked_at[sid] = now
                                    else:
                                        self._unknown_checked_at.pop(sid, None)
                                    self._apply_room_place(sid, item)
                                    merged = self._merge_room_host(item, self.rows.get(sid))
                                    self._hold([merged], touched)
                                    if merged.get('role') == 'Manager':
                                        self.manager_selection.add(sid)
                                    else:
                                        self.manager_selection.discard(sid)

                                def _drop_room_item(sid):
                                    self._unknown_checked_at.pop(sid, None)
                                    self.rows.pop(sid, None)
                                    self._room_items.pop(sid, None)
                                    self.evidence.pop(sid, None)
                                    self.observed.pop(sid, None)
                                    self.signatures.pop(sid, None)
                                    self.manager_ids.discard(sid)
                                    self.manager_selection.discard(sid)
                                    self.places.pop(sid, None)
                                    self.one_rows.pop(sid, None)
                                    with self.lookup_lock:
                                        self.lookup_rows.pop(sid, None)
                                    wanted_cards.discard(sid)
                                    removed_sessions.add(sid)
                                    if self.cards.pop(sid, None) is not None:
                                        self._cards_dirty.add(sid)
                                    touched.add(sid)

                                prefetched_sessions: dict[str, dict] = {}
                                for prog in sorted(changed_programs):
                                    try:
                                        p_data, p_items, p_ans = pane_room.drain_program_sessions(
                                            room, prog, page_size=pane_room.DRAIN_PAGE, index_only=True)
                                    except pane_room.ROOM_READ_ERRORS as error:
                                        reconcile_ok = False
                                        reconcile_error = reconcile_error or (
                                            f'Room program sessions read failed for {prog}: {error}')
                                        continue
                                    if (pane_room.drain_ok(p_ans)
                                            and (p_ans.get('coverage') or {}).get('store') != 'silent'):
                                        canon_prog = (p_data or {}).get('program') or prog
                                        seen_in_prog = set()
                                        for it in p_items:
                                            if (isinstance(it, dict) and isinstance(it.get('id'), str)
                                                    and it['id'].startswith(('cc-', 'agy-'))):
                                                sid_in_prog = it['id']
                                                seen_in_prog.add(sid_in_prog)
                                                prefetched_sessions[sid_in_prog] = it
                                        changed_sessions.update(
                                            k for k, r in self.rows.items()
                                            if r.get('program') == canon_prog and k not in seen_in_prog
                                        )
                                    elif not (isinstance(p_ans, dict)
                                              and (p_ans.get('error') or {}).get('code') == 'not_found'):
                                        reconcile_ok = False
                                        reconcile_error = reconcile_error or (
                                            f'Room program sessions read failed for {prog}')
                                # Apply full Room session items already returned by drain_program_sessions directly
                                # instead of re-querying each member one by one via Room.session().
                                for sid in sorted(prefetched_sessions):
                                    _apply_room_item(sid, prefetched_sessions[sid])
                                changed_sessions.difference_update(prefetched_sessions)

                                remaining_sids = sorted(changed_sessions)
                                if (len(remaining_sids) > 8 and bool(coverage)
                                        and callable(getattr(room, 'sessions_by_id', None))):
                                    try:
                                        batch_found = room.sessions_by_id(remaining_sids)
                                    except pane_room.ROOM_READ_ERRORS as error:
                                        reconcile_ok = False
                                        reconcile_error = reconcile_error or (
                                            f'Room sessions batch read failed: {error}')
                                    else:
                                        if not isinstance(batch_found, dict):
                                            reconcile_ok = False
                                            reconcile_error = reconcile_error or 'Room sessions batch read failed'
                                        else:
                                            for sid in remaining_sids:
                                                item = batch_found.get(sid)
                                                if isinstance(item, dict) and isinstance(item.get('id'), str):
                                                    _apply_room_item(sid, item)
                                                else:
                                                    _drop_room_item(sid)
                                else:
                                    for sid in remaining_sids:
                                        try:
                                            res = room.session(sid, index_only=True)
                                        except pane_room.ROOM_READ_ERRORS as error:
                                            reconcile_ok = False
                                            reconcile_error = reconcile_error or (
                                                f'Room session read failed for {sid}: {error}')
                                            continue
                                        cov = (res.get('coverage')
                                               if isinstance(res, dict) and isinstance(res.get('coverage'), dict) else {})
                                        if isinstance(res, dict) and (
                                                (res.get('error') or {}).get('code') == 'not_found'
                                                or (cov.get('store') != 'silent' and cov.get('index') == 'not_indexed')):
                                            _drop_room_item(sid)
                                        elif (isinstance(res, dict) and res.get('ok')
                                              and cov.get('store') != 'silent'
                                              and isinstance(res.get('data'), dict)
                                              and isinstance(res['data'].get('id'), str)):
                                            _apply_room_item(sid, res['data'])
                                        else:
                                            reconcile_ok = False
                                            reconcile_error = reconcile_error or (f'Room session read failed for {sid}')
                                if not reconcile_ok and reconcile_error:
                                    # A failed changed-session reconcile holds the cursor back and names its concrete
                                    # reason for this lap's observation; the next clean lap clears it at the coverage read.
                                    parts = [p for p in (self._room_error, reconcile_error) if p]
                                    self._room_error = '; '.join(dict.fromkeys(parts))
                finally:
                    pane_room.close_room(room)
                    room = None

                if is_room:
                    if now - self.health_at >= 10:
                        try:
                            self.health = self._read('health')
                            self.process = json.dumps(
                                self.health.get('process_witness') or self.health.get('host_pid'),
                                sort_keys=True)
                        except ReaderError:
                            self._host_error = None
                        self.health_at = now
                    try:
                        names = self.facade.names.all() if self.facade.names is not None else {}
                    except Exception:
                        names = self.names
                    if names != self.names:
                        uuids = {k for k in set(names) | set(self.names) if names.get(k) != self.names.get(k)}
                        touched.update(k for k, r in self.rows.items() if r.get('native_uuid') in uuids)
                        self.names = dict(names)
                    if refill:
                        self._unknown_checked_at.clear()
                        self._ledger_at = -math.inf
                        if reset_store:
                            lap_feed['refill_claude_reset'] = True
                            lap_feed['refill_agy_reset'] = True
                        self._fill(touched, views, reset=reset_store)
                        force = True
                    else:
                        with self.lookup_lock:
                            in_flight = set(self.lookup_reads)
                        if in_flight:
                            wanted_cards.update(in_flight & (changed_sessions - removed_sessions))
                    try:
                        self._sync_cards(wanted_cards, lap_feed)
                    except ReaderError:
                        self._host_error = None
                        self._overlay_unknown_cards(wanted_cards)
                    if self.facade.room is not room_sessions:
                        self._refresh_projections(self.rows.values(), touched)
                    if now - self.activity_at >= self.facade.universe.settings.universe_idle_scan_minutes * 60:
                        if 'program_activity' in self.health.get('implemented', ()):
                            try:
                                answer = self._read('program_activity', since=(
                                    now - self.facade.universe.settings.idle_unsealed_days * 86400) * 1000)
                                self.facade.universe.publish_idle('claude',
                                    {p['core']: p['last_at'] for p in answer['programs']}, answer['as_of'])
                            except ReaderError:
                                self._host_error = None  # optional evidence keeps its last good value; no legacy window walk
                        self.activity_at = now
                    minute = int(now // 60)
                    periodic = self.minute != minute
                    if periodic:
                        self._places_complete = True
                        if self.facade.list_launch_rows is not None and self.snapshot is not None:
                            missing = [k for k in self.admitted if self.snapshot.rows.get(k) is not None and
                                       'launchRow' not in self.snapshot.rows.get(k)]
                            found = self.facade.list_launch_rows.rows(missing)
                            touched.update(found)
                        self.minute = minute
                        self.one_rows = {k: at for k, at in self.one_rows.items() if now - at <= HELD_IDLE_SECONDS}
                    members = self._membership(views, touched, force, room_full_fill=refill)
                    self._build(touched, members, complete=True)
                    if not refill and reconcile_ok:
                        self.room_cursor = pending_cursor
                        self.room_coverage = dict(coverage)
                        self._room_observed_at = float(now)
                    self.last_error = None
                    if periodic:
                        self._prune_refs()
                else:
                    old_process = self.process
                    if now - self.health_at >= 10 or not self.health:
                        try:
                            self.health = self._read('health')
                        except ReaderError:
                            if self.snapshot is not None:
                                raise
                            self.health = {}  # older hosts can still answer their list
                        self.health_at = now
                        self.process = json.dumps(self.health.get('process_witness') or self.health.get('host_pid'),
                                                  sort_keys=True)
                    try:
                        names = self.facade.names.all() if self.facade.names is not None else {}
                    except Exception:
                        names = self.names
                    if names != self.names:
                        uuids = {k for k in set(names) | set(self.names) if names.get(k) != self.names.get(k)}
                        touched.update(k for k, r in self.rows.items() if r.get('native_uuid') in uuids)
                        self.names = dict(names)
                    drained_lookups = self._drain_lookups(touched)
                    wanted_cards.update(drained_lookups)
                    refill = (self.snapshot is None or self.process != old_process or
                              self.health.get('questions') == 1 and self.host_version is None)
                    reset_store = False
                    force = refill
                    lap_feed = {}
                    old_cc_store, old_cc_ver = self.host_store, self.host_version
                    old_agy_store, old_agy_ver = self.agy_store, self.agy_version
                    if not refill and self.health.get('questions') == 1:
                        since = self.host_version
                        cc_from = since
                        cc_changed, cc_writer = set(), None
                        while True:
                            answer = self._read('changes', since=since, fields='summary', limit=100)
                            version = answer.get('version')
                            if answer.get('store') != self.host_store or type(version) is not int or version < since:
                                reset_store = answer.get('store') != self.host_store or (
                                    type(version) is int and version < since)
                                lap_feed['refill_claude_reset'] = True
                                refill = True
                                break
                            rows_page = answer.get('rows') or ()
                            for row in rows_page:
                                if isinstance(row, dict) and isinstance(row.get('execution_id'), str):
                                    cc_changed.add(row['execution_id'])
                            if 'writer' in answer:
                                cc_writer = answer.get('writer')
                            self._hold(rows_page, touched)
                            self.host_version = since = version
                            if not answer.get('has_more'):
                                break
                        if not refill:
                            lap_feed['claude'] = {
                                'from_store': self.host_store, 'from_version': cc_from,
                                'to_store': self.host_store, 'to_version': self.host_version,
                                'changed_ids': cc_changed, 'writer': cc_writer,
                            }
                        if not refill and self._agy_enabled():
                            if self.agy_version is None:
                                refill = True
                            else:
                                agy_since = self.agy_version
                                agy_from = agy_since
                                agy_raw_rows, agy_writer = [], None
                                while True:
                                    agy_answer = self._read('antigravity', operation='changes', since=agy_since, limit=200)
                                    agy_version = agy_answer.get('version')
                                    if (agy_answer.get('store') != self.agy_store
                                            or type(agy_version) is not int or agy_version < agy_since):
                                        reset_store = reset_store or agy_answer.get('store') != self.agy_store or (
                                            type(agy_version) is int and agy_version < agy_since)
                                        lap_feed['refill_agy_reset'] = True
                                        refill = True
                                        break
                                    raw_page = agy_answer.get('rows') or ()
                                    agy_raw_rows.extend(r for r in raw_page if isinstance(r, dict))
                                    if 'writer' in agy_answer:
                                        agy_writer = agy_answer.get('writer')
                                    agy_rows = [normalize_agy_record(r) for r in raw_page
                                                if isinstance(r, dict) and (r.get('role') == 'Manager'
                                                                            or r.get('execution_id') in self.rows
                                                                            or r.get('execution_id') in self.one_rows)]
                                    self._hold(agy_rows, touched)
                                    self.agy_version = agy_since = agy_version
                                    if not agy_answer.get('has_more'):
                                        break
                                if not refill:
                                    lap_feed['agy'] = {
                                        'from_store': self.agy_store, 'from_version': agy_from,
                                        'to_store': self.agy_store, 'to_version': self.agy_version,
                                        'rows': agy_raw_rows, 'writer': agy_writer,
                                    }
                    elif not refill and now - (self.host.get('rowsAsOf') or -math.inf) >= 10:
                        refill = True
                    if refill:
                        lap_feed.pop('claude', None)
                        lap_feed.pop('agy', None)
                        self._fill(touched, views, reset=reset_store)
                        if old_cc_store is not None and (self.host_store != old_cc_store
                                                         or (old_cc_ver is not None and self.host_version is not None
                                                             and self.host_version < old_cc_ver)):
                            lap_feed['refill_claude_reset'] = True
                        if old_agy_store is not None and (self.agy_store != old_agy_store
                                                          or (old_agy_ver is not None and self.agy_version is not None
                                                              and self.agy_version < old_agy_ver)):
                            lap_feed['refill_agy_reset'] = True
                        force = True
                    else:
                        for view in sorted(views - self.loaded,
                                           key=lambda v: ('all', 'month', 'week', 'live', 'Manager').index(v)):
                            self._load_view(view, touched)
                            force = True
                    # If a lookup for an id is currently in flight while this lap just observed that id change,
                    # pull its newer card/1 into the snapshot so the in-flight lookup never beats a newer change.
                    with self.lookup_lock:
                        in_flight = set(self.lookup_reads)
                    if in_flight:
                        if 'claude' in lap_feed:
                            wanted_cards.update(in_flight & lap_feed['claude']['changed_ids'])
                        if 'agy' in lap_feed:
                            agy_changed = {r.get('execution_id') for r in lap_feed['agy']['rows'] if isinstance(r, dict)}
                            wanted_cards.update(in_flight & agy_changed)
                    if self.room_store_id is not None:
                        try:
                            self._sync_cards(wanted_cards, lap_feed)
                        except ReaderError:
                            self._host_error = None
                            self._overlay_unknown_cards(wanted_cards)
                    else:
                        self._sync_cards(wanted_cards, lap_feed)
                    self._refresh_projections(self.rows.values(), touched)
                    if now - self.activity_at >= self.facade.universe.settings.universe_idle_scan_minutes * 60:
                        if 'program_activity' in self.health.get('implemented', ()):
                            try:
                                answer = self._read('program_activity', since=(
                                    now - self.facade.universe.settings.idle_unsealed_days * 86400) * 1000)
                                self.facade.universe.publish_idle('claude',
                                    {p['core']: p['last_at'] for p in answer['programs']}, answer['as_of'])
                            except ReaderError:
                                pass  # optional evidence keeps its last good value; no legacy window walk
                        self.activity_at = now
                    minute = int(now // 60)
                    periodic = self.minute != minute
                    if periodic:
                        if not refill:
                            if self.room_store_id is None:
                                current = self.facade._placed(list(self.rows.values()))
                                touched.update(k for k in set(current) | set(self.places)
                                               if current.get(k) != self.places.get(k))
                                self.places = current
                            self._places_complete = True
                        if self.facade.list_launch_rows is not None:
                            missing = [k for k in self.admitted if self.snapshot.rows.get(k) is not None and
                                       'launchRow' not in self.snapshot.rows.get(k)]
                            found = self.facade.list_launch_rows.rows(missing)
                            touched.update(found)
                        self.minute = minute
                        self.one_rows = {k: at for k, at in self.one_rows.items() if now - at <= HELD_IDLE_SECONDS}
                    members = self._membership(views, touched, force)
                    self._build(touched, members, complete=True)
                    self.last_error = None
                    if periodic:
                        self._prune_refs()
            except Exception as error:
                with self.condition:
                    self.dirty.update(touched)
                if error is self._host_error:
                    self.last_error = error
                    self._state('not-answering')
                else:
                    self.last_error = ReaderError(502, 'read-failure', 'the App could not finish its Claude list follow')
                print(f'Claude list follow failed: {error}', file=sys.stderr, flush=True)
            finally:
                with self.condition:
                    self.completed += 1
                    self.condition.notify_all()
                wall = time.monotonic() - started
                if wall >= SLOW_LAP_SECONDS:
                    # Own CPU near wall: the lap's own work; far below it: waiting (GIL, host, a lock).
                    print(f'Claude list follow lap took {wall:.1f} s (its own CPU {time.thread_time() - cpu:.1f} s; '
                          f'{threading.active_count()} threads in the App)', file=sys.stderr, flush=True)

    def host_status(self, snapshot):
        host = dict(snapshot.host)
        as_of, now = host.get('rowsAsOf'), self.clock()
        reader_behind = host['state'] == 'ok' or (host['state'] == 'filling' and
                                                self.last_error is not None and self.last_error is not self._host_error)
        if (reader_behind and as_of is not None and now - self.last_asked <= 60 and now - as_of > 10):
            host.update(state='stalled', since=as_of + 10)
        return host

    def _lookup_entry(self, execution):
        """Read Room ownership and optional native facts, retaining retry intent only for transient native gaps."""
        self.watch_card(execution)
        with self.lookup_lock:
            read = self.lookup_reads.get(execution)
            first = read is None
            if first:
                read = self.lookup_reads[execution] = _LookupRead()
        if not first:
            read.done.wait()
            if read.error is not None:
                raise read.error
            return read.row, read.card
        try:
            with self.lookup_slots:
                store_name = seat_turn._store_of(execution)
                room_item, room_sid_store = None, None
                if store_name != 'engine':
                    room = None
                    try:
                        room = pane_room.open_room()
                        if room is None:
                            if self.room_store_id is not None:
                                raise ReaderError(502, 'read-failure', 'established Room store unavailable')
                        else:
                            try:
                                res = room.session(execution)
                            except pane_room.ROOM_READ_ERRORS as error:
                                raise ReaderError(502, 'read-failure',
                                                  f'Room session lookup failed for {execution}') from error
                            if (isinstance(res, dict) and res.get('ok')
                                    and (res.get('coverage') or {}).get('store') != 'silent'
                                    and isinstance(res.get('data'), dict) and isinstance(res['data'].get('id'), str)):
                                room_item = res['data']
                                room_sid_store = pane_room.store_identity()
                            elif isinstance(res, dict) and (res.get('error') or {}).get('code') == 'not_found':
                                room_item = None
                            else:
                                raise ReaderError(502, 'read-failure',
                                                  f'Room session lookup failed for {execution}')
                    finally:
                        pane_room.close_room(room)
                retry_native = False
                if store_name == 'antigravity' and self.health and not self._agy_enabled():
                    if room_item is None:
                        return None, None
                    card = None
                    retry_native = True
                else:
                    client = _LapCardClient(self._host_read)
                    token = seat_turn._reader_client.set(client)
                    try:
                        card = seat_turn.card(execution, fresh_if_stale=False)
                    finally:
                        seat_turn._reader_client.reset(token)
                    if client.last_error is not None:
                        if room_item is None:
                            raise client.last_error
                        card = None
                        retry_native = True
                host_missing = not isinstance(card, dict) or 'not_found' in (card.get('unknown') or ())
                if host_missing and room_item is None:
                    return None, None
                now = self.clock()
                version = _card_version(card)
                version = version if version is not None else 0
                if store_name == 'engine':
                    entry = _LookupRow(card, None, None, now, version)
                else:
                    snap = self.snapshot
                    base = snap.records.get(execution) if snap is not None else None
                    if host_missing:
                        record = self._merge_room_host(room_item, base)
                        codes = ('room_only', 'room_unknown') if record.get('_room_state') == 'unknown' else ('room_only',)
                        card = session_card.unknown_card(
                            id=execution, runtime='neon' if is_agy_execution(execution) else 'claude',
                            native_id=record['native_uuid'], generation=record['generation'],
                            identity={k: record.get(k) for k in ('role', 'program', 'socket', 'parent', 'agent')
                                      if record.get(k) is not None},
                            labels=record['labels'],
                            store={'kind': 'engine', 'identity': room_sid_store[0] if room_sid_store else None},
                            version=0, updated_at=record.get('last_activity_at'), codes=codes)
                        version = 0
                    else:
                        record = _card_to_record(card, base=base, now=now)
                        if record is None:
                            return None, None
                        if room_item is not None:
                            record = self._merge_room_host(room_item, record)
                            card = self._room_card(execution, card, record=record)
                    place = self._room_place(room_item) if room_item is not None else self.places.get(execution)
                    local_places = {execution: place} if place else {}
                    built, _ = self._display_rows([record], self.successors, local_places, {execution: now}, now)
                    if not built:
                        raise ReaderError(502, 'read-failure', 'the App could not build the Claude row')
                    entry = _LookupRow(card, record, built[0], now, version, retry_native=retry_native)
                with self.lookup_lock:
                    old = self.lookup_rows.get(execution)
                    if old is None or not _row_newer(old, entry.card, entry.record):
                        self.lookup_rows[execution] = entry
                read.row, read.card = entry.row, entry.card
        except Exception as error:
            read.error = error
            raise
        finally:
            with self.lookup_lock:
                self.lookup_reads.pop(execution, None)
            read.done.set()
        return read.row, read.card

    def _lookup_card(self, execution):
        """Read one exact card/1 on the asking request through the bounded lookup lane; returns card or None."""
        _, card = self._lookup_entry(execution)
        return card

    # @beacon[
    #   id=opc-programs@ClaudeList.lookup,
    #   slice_labels=opc-programs,opc-host-callers,opc-room-api,
    #   kind=ast,
    #   comment=Request-thread exact lookup through Room.session and optional native card enrichment; Room-only workers stay readable, transient native gaps carry follower retry intent and confirmed absence does not hot poll. Room unknown overlays card/1. Uses local placement and the bounded lookup table without writing follower rows or waiting on its lap.,
    # ]
    def lookup(self, execution):
        """Read one Room-owned row with optional native enrichment and transient retry intent, without a lap wait."""
        row, _ = self._lookup_entry(execution)
        return row

    def _exact(self, snapshot, execution):
        """Prefer active Room-unknown snapshot rows; otherwise compare native card versions for one exact row."""
        row = snapshot.rows.get(execution)
        if row is not None and (snapshot.records.get(execution) or {}).get('_room_state') == 'unknown':
            return row
        with self.lookup_lock:
            entry = self.lookup_rows.get(execution)
        if (entry is None or entry.row is None
                or (row is not None and not _row_newer(entry, snapshot.cards.get(execution), snapshot.records.get(execution)))):
            return row
        return entry.row

    def _observation(self, snapshot):
        """Honest endpoint observation: this App's backends only, with every degraded state named, never hidden."""
        host_st = self.host_status(snapshot)
        coverage = {}
        for backend in ('claude', 'antigravity'):
            entry = self.room_coverage.get(backend)
            state = entry.get('state') if isinstance(entry, dict) else entry
            coverage[backend] = str(state) if state else 'unknown'
        observed = self._room_observed_at
        if observed is None:
            rows_as_of = snapshot.host.get('rowsAsOf') if isinstance(snapshot.host, dict) else None
            observed = rows_as_of if rows_as_of is not None else self.clock()
        reasons = [f'{backend}: {coverage[backend]}'
                   for backend in ('claude', 'antigravity') if coverage[backend] != 'ok']
        room_errors = [e for e in (self._room_error, self._programs_error, self._enrichment_error)
                       if isinstance(e, str) and e.strip()]
        reasons.extend(room_errors)
        if host_st.get('state') in ('stalled', 'not-answering', 'error'):
            reasons.append(f"host: {host_st['state']}")
        reasons = list(dict.fromkeys(r for r in reasons if isinstance(r, str) and r.strip()))
        has_rows = next(iter(snapshot.records.items()), None) is not None
        if (coverage['claude'] == 'ok' and coverage['antigravity'] == 'ok'
                and not room_errors
                and host_st.get('state') not in ('stalled', 'not-answering', 'error')):
            status = 'current'
        elif not has_rows and (room_errors or (
                coverage['claude'] in ('silent', 'unknown')
                and coverage['antigravity'] in ('silent', 'unknown'))):
            status = 'unknown'
        else:
            status = 'stale'
        return {'status': status, 'asOf': float(observed), 'coverage': coverage, 'reasons': reasons}

    def _envelope(self, snapshot, view, **fields):
        settings = self.facade.universe.settings
        window = (settings.view_window_days if view == 'week' else settings.view_wide_window_days
                  if view == 'month' else snapshot.health.get('list_window_days') if view == 'Manager' else None)
        load = snapshot.health.get('load')
        return envelope(diagnostics=[], listWindowDays=window,
                        hostLoad={k: load.get(k) for k in ('rows_behind_sets', 'loop_lag_ms_max_60s')}
                        if isinstance(load, dict) else None,
                        host=self.host_status(snapshot), observation=self._observation(snapshot), **fields)

    def _full(self, snapshot, view, workspace, cursor=None):
        observation = snapshot  # current host facts remain independent of a pinned row version
        now = self.clock()
        with self.condition:
            self.cursors = {k: v for k, v in self.cursors.items() if now - v[0] <= LIST_CURSOR_SECONDS}
            if cursor is not None:
                held = self.cursors.get(cursor)
                if held is None:
                    raise ReaderError(409, 'stale', 'the App list cursor expired; reload at the next poll')
                _, snapshot, ordered, position, filters = held
                if filters != (view, workspace):
                    raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
                self.cursors[cursor] = (now, snapshot, ordered, position, filters)
            else:
                position = 0
                key = (snapshot.version, view, workspace)
                order = self.orders.get(key)
                leader = order is None
                if leader:
                    order = Future()
                    self.orders[key] = order
                self.orders = {k: v for k, v in self.orders.items() if k[0] == snapshot.version}
        if cursor is None:
            if leader:
                try:
                    rows = [snapshot.rows.get(k) for k in snapshot.members.get(view, ())]
                    rows = [r for r in rows if r is not None and (workspace is None or r.get('cwd') == workspace)]
                    if view == 'Manager':
                        ordered = tuple(sorted(rows, key=lambda r: r.get('createdAt') or 0, reverse=True))
                    else:
                        # Only full walks share this order computation. Deltas and
                        # other views never wait on it or take the sorting thread's lane.
                        raw = [dict(snapshot.records.get(r['executionId'])) for r in rows]
                        raw.sort(key=lambda r: r['execution_id'])
                        ordered = tuple(snapshot.rows.get(r['execution_id']) for r in self.facade._order_records(raw))
                    order.set_result(ordered)
                except BaseException as error:
                    order.set_exception(error)
                    raise
            else:
                ordered = order.result()
        page, size = [], 2  # the encoded row array's brackets
        while position < len(ordered) and len(page) < HOST_INVENTORY_PAGE:
            row = ordered[position]
            length = len(json.dumps(row, ensure_ascii=False, separators=(',', ':')).encode())
            length += bool(page)  # the separator between encoded rows
            if page and size + length > LIST_PAGE_BYTES:
                break
            page.append(row)
            size += length
            position += 1
        more, next_cursor = position < len(ordered), None
        if more:
            next_cursor = secrets.token_urlsafe(24)
            with self.condition:
                self.cursors[next_cursor] = (now, snapshot, ordered, position, (view, workspace))
        self.facade._operation.list_snapshot = snapshot
        return self._envelope(observation, view, sessions=deepcopy(page), delta=False,
                              hasMore=more, nextCursor=next_cursor,
                              status='discovering' if more else 'complete',
                              **({} if more else {'version': snapshot.version}))

    # @beacon[
    #   id=opc-pane@ClaudeList.answer,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=Snapshot-only list answers: since tokens directly address the ten-minute log and coalesce each changed id once into rows or removed. Full lists lazily order one version and pin 200-row or 4 MiB pages for 120 seconds; foreign expired or oversized deltas become full lists. A list answer never calls the host, builds a row or takes history_lock. An exact row watches its card and serves the newer of the snapshot's row and the versioned lookup table's; one missing from the snapshot is read by the lookup lane on this request via seat_turn.card, never waiting on the follower's lap.,
    # ]
    def answer(self, view, *, since=None, cursor=None, workspace=None, execution=None):
        if since is not None:
            match = re.fullmatch(r'([A-Za-z0-9_-]+)\.([0-9]+)', since)
            if match is None:
                raise ReaderError(400, 'schema', 'invalid App list version')
            instance, seq = match[1], int(match[2])
        if since is not None and (cursor is not None or view == 'live'):
            raise ReaderError(400, 'schema', 'since is not a paged or live-list parameter')
        if cursor is not None:
            # Cursors bind their original filter, even when this view has since slept.
            with self.condition:
                held = self.cursors.get(cursor)
                if held is not None and held[4] != (view, workspace):
                    raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
        if execution is None:
            self._wake(view)
        else:  # a row the snapshot lacks is the lookup lane's: no wait for a lap after a sleep
            self.watch_card(execution)
            held = self.snapshot
            self._wake('Manager', wait=held is None or held.rows.get(execution) is not None)
        snapshot = self.snapshot  # one immutable reference read; never wait for a refill
        if (snapshot is None or (execution is None and view not in snapshot.members)) and self.last_error is not None:
            raise self.last_error
        if snapshot is None or (execution is None and cursor is None and view not in snapshot.members):
            raise ReaderError(503, 'discovering', 'the App is still reading the Claude list')
        if execution is not None:
            if snapshot.rows.get(execution) is None:
                found = self.lookup(execution)
                snapshot = self.snapshot
                row = self._exact(snapshot, execution) if found is not None else snapshot.rows.get(execution)
            else:
                row = self._exact(snapshot, execution)
            return self._envelope(snapshot, view, sessions=deepcopy([row] if row else []), delta=False,
                                  version=snapshot.version, hasMore=False, nextCursor=None, status='complete')
        if cursor is not None:
            return self._full(snapshot, view, workspace, cursor)
        if since is not None and instance == snapshot.instance and snapshot.floor <= seq <= snapshot.seq:
            # App seqs are contiguous, including membership events. The retained
            # prefix's last seq is the floor: direct addressing, not a week-sized scan.
            start = seq - snapshot.floor
            changed = {}
            for _, _, execution, before, after in snapshot.log[start:]:
                if view in before or view in after:
                    changed[execution] = view in after
            rows, removed = [], []
            for execution, present in changed.items():
                row = snapshot.rows.get(execution) if present else None
                if row is not None and (workspace is None or row.get('cwd') == workspace):
                    rows.append(row)
                else:
                    removed.append(execution)
            if len(rows) <= 500 and len(json.dumps(
                    [rows, removed], ensure_ascii=False, separators=(',', ':')).encode()) <= LIST_PAGE_BYTES:
                return self._envelope(snapshot, view, sessions=deepcopy(rows), removed=removed,
                                      delta=True, version=snapshot.version,
                                      hasMore=False, nextCursor=None, status='complete')
        return self._full(snapshot, view, workspace)


# Replay diagnostic that is a receipt observation, not a damaged row.
RESULT_RECEIPT_DIAGNOSTIC = 'result-receipt; task acceptance unjudged'

# Refine context reads whose sent prose is remembered (per frozen leaf) so the desktop's pinned
# re-check after inference can tell a message that grew from one that was rewritten.
CONTEXT_WITNESS_LIMIT = 64


def canonical_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def is_agy_execution(execution):
    """True for an exact canonical Antigravity host execution id (`agy-<UUID>`)."""
    return isinstance(execution, str) and execution.startswith('agy-') and canonical_uuid(execution[4:])


def execution_uuid(execution):
    """Canonical host UUID from `cc-<UUID>` or `agy-<UUID>`, else None."""
    if not isinstance(execution, str):
        return None
    if execution.startswith('cc-') and canonical_uuid(execution[3:]):
        return execution[3:]
    if execution.startswith('agy-') and canonical_uuid(execution[4:]):
        return execution[4:]
    return None


def execution_backend(execution, record=None):
    """Actual backend (`antigravity` or `claude`) for one host execution/record."""
    if is_agy_execution(execution):
        return 'antigravity'
    if isinstance(record, dict) and record.get('backend') == 'antigravity':
        return 'antigravity'
    return 'claude'


def normalize_agy_record(record):
    """Project an Antigravity host card/state into the shared host record shape without losing native fields."""
    if not isinstance(record, dict):
        return record
    execution = record.get('execution_id')
    if record.get('backend') != 'antigravity' and not is_agy_execution(execution):
        return record
    out = dict(record)
    out['backend'] = 'antigravity'
    host_uid = out.get('host_uuid') or out.get('native_uuid') or execution_uuid(execution)
    if host_uid:
        out['host_uuid'] = host_uid
        out['native_uuid'] = host_uid
    if 'first_launched_at' not in out and out.get('created') is not None:
        out['first_launched_at'] = out['created']
    if 'last_activity_at' not in out:
        recency = out.get('recency') or out.get('last_input_at') or out.get('updated_at') or out.get('first_launched_at')
        if recency is not None:
            out['last_activity_at'] = recency
    if 'pending_message_uuids' not in out and isinstance(out.get('pending_inputs'), list):
        out['pending_message_uuids'] = list(out['pending_inputs'])
    work = out.get('work') if isinstance(out.get('work'), dict) else {}
    for key in ('own_turn', 'wake_pending', 'fully_idle', 'active_response'):
        if key not in out and key in work:
            out[key] = work[key]
    choices = out.get('choices') if isinstance(out.get('choices'), dict) else {}
    if choices.get('verified') is True:
        out.setdefault('controls_effective', True)
        if choices.get('model'):
            out.setdefault('actual_model', choices['model'])
        if choices.get('effort'):
            out.setdefault('actual_effort', choices['effort'])
    return out


def _agy_url_epoch(raw_epoch):
    """Deterministic URL/validator-safe fileEpoch derived from Host's `agy-rows/2:...` epoch."""
    if not isinstance(raw_epoch, str) or not raw_epoch:
        return 'agy1_empty'
    return 'agy1_' + hashlib.sha256(raw_epoch.encode('utf-8')).hexdigest()[:32]


# @beacon[
#   id=opc-pane@host_row_fields,
#   slice_labels=opc-pane,opc-manager,
#   kind=ast,
#   comment=Pure host-summary display fields shared by live inventory (Claude and Antigravity) and History including the generation's actual public account label/email/epoch and the manager_session handle in either numeric Manager-Session or [ap:...] form; never selector guesses login paths hashes or credentials.,
# ]
def host_row_fields(record, placed=None) -> dict:
    """Project record-derived sidebar fields and the generation's actual public login from a host summary.

    Live augmentation belongs to ClaudeFacade. The follower's display-head and
    name attachments supply sessionLabel; this pure projection never reads files.
    ``placed``: Meta's answer for the lineage's program, Conductor number and parent (``ClaudeFacade._lineage``).
    """
    record = normalize_agy_record(record)
    execution = record.get('execution_id')
    uid = record.get('native_uuid') or record.get('host_uuid') or execution_uuid(execution) or (
        execution[3:] if isinstance(execution, str) and execution.startswith('cc-') else None)
    fields = {'uuid': uid,
              'title': ClaudeFacade._label(record), 'cwd': record.get('cwd'),
              'role': record.get('role', 'unknown'), 'executionId': execution,
              'generation': record.get('generation')}
    if execution_backend(execution, record) == 'antigravity':
        fields['backend'] = 'antigravity'
    labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
    account = record.get('account')
    if isinstance(account, dict):
        from claude_accounts import _label_of, _public_identity, _epoch_of
        if _label_of(account):
            fields['account'] = {'label': _label_of(account), 'epoch': _epoch_of(account.get('epoch')),
                                 'identity': _public_identity(account.get('identity')) or _public_identity(account)}
    fields['displayRole'], fields['roleSource'] = ClaudeFacade._display_role(record), 'host'
    lineage = ClaudeFacade._lineage(record, placed)
    if lineage:
        fields['lineage'] = lineage
    if isinstance(record.get('socket'), str) and len(record['socket']) <= 128:
        fields['socket'] = record['socket']
    if isinstance(labels.get('manager_session'), str) and re.fullmatch(
            r'(?:[0-9]{1,6}(?:-[a-z])?|\[ap:[A-Za-z0-9]{4,16}\])', labels['manager_session']):
        fields['managerSession'] = labels['manager_session']
    from engine.meta.rules import fork_boundary_epoch
    fork_at = fork_boundary_epoch(record)
    if fork_at is not None:
        fields['forkAt'] = fork_at
    if isinstance(record.get('label'), str) and record['label'].strip():
        fields['sessionLabel'] = fields['title']
    elif (fields['title'] == uid and isinstance(labels.get('title'), str)
            and labels['title'].strip() and len(labels['title'].encode()) <= 4096):
        fields['title'] = labels['title'].strip()
    if not isinstance(fields['cwd'], str) or len(fields['cwd'].encode()) > 4096:
        fields['cwd'] = 'unknown/label-limit'
    return fields


# @beacon[
#   id=opc-pane@PaneHostClient,
#   slice_labels=opc-pane,opc-host-callers,opc-programs,
#   kind=ast,
#   comment=Send one method and params packet on a fresh local socket with a per-call 12 s observer budget, labelled caller app in the host's counters (P1 §5.1) with no browser-tab attribution; ReaderUnavailable is a host gap not an empty answer. Required controls keep their own connect wait and observer disconnect never changes native work.,
# ]
class PaneHostClient:
    """Read-only IPC on fresh sockets with per-call budgets; disconnect never changes native work."""
    METHODS = frozenset(('list', 'session', 'state', 'replay', 'raw', 'raw_frames', 'receipt', 'control_receipt',
                         'incident', 'health', 'program_activity', 'rows', 'rows_changed', 'row_witnesses',
                         'row_diagnostics', 'changes', 'antigravity'))

    def __init__(self, socket_path=None):
        self.socket_path = socket_path

    def _path(self):
        return self.socket_path or '/tmp/opencode/cc-' + str(os.getuid()) + '/host.sock'

    def wait_for_host(self, *, deadline=None):
        """Wait until the host accepts a connect; no byte is sent and no budget is spent.

        Quiet: this is a pane thread, and the browser's own journal shows the pending intent.
        Raises HostNotSent for a connect failure no wait can outlast, or past ``deadline``."""
        connection, _ = connect_host_socket(self._path(), wait=True, deadline=deadline,
                                            on_wait=lambda path, waited: None)
        connection.close()

    def call(self, method, *, reader_deadline=None, **params):
        started = time.monotonic()
        if method not in self.METHODS:
            raise ValueError('read-only pane host client')
        data = json.dumps({'method': method, 'params': params, 'caller': 'app'}).encode()  # P1 §5.1's label
        # A call owns its budget, not this shared transport. It never reaches the host
        # as a parameter and disconnects only this observer, never the CLI.
        deadline = reader_deadline if reader_deadline is not None else time.monotonic() + 12
        connection, _ = connect_host_socket(self._path(), timeout=12)
        with connection:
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
                    # The host is up but its Reader is gone or full, and nothing ran (contract §6): the
                    # gap a failed connect is (ClaudeFacade._call). Required callers wait it out in
                    # _through_gap and run again receipt first; observers report it unavailable.
                    raise HostGap(502, 'read-failure',
                                  f'Claude host reader not answering; the host answered in {(time.monotonic() - started) * 1000:.0f} ms',
                                  error=err_obj) from RuntimeError('ReaderUnavailable: ' + message)
                if err_obj['code'] == EVENT_NOT_RETAINED:
                    raise ReaderError(409, 'stale-epoch', message, error=err_obj)
                if err_obj['code'] == RAW_UNAVAILABLE:
                    raise ReaderError(502, 'read-failure', message, error=err_obj)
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
#   comment=Local send/begin-control transport: a failed connect is HostNotSent and may wait; once connected, caller IDs reconcile a lost observer reply without semantic retry or native cancellation.,
# ]
class PaneManagerClient(PaneHostClient):
    METHODS = frozenset(('send', 'steer', 'begin_control', 'reconnect', 'get_settings', 'resolve_incident', 'antigravity'))


class HostGap(ReaderError):
    """Nothing of this step reached the host: a required operation waits and runs again.

    To every other caller it is the ordinary ReaderError it was before the gap had a name."""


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
    projector: RowProjector | None = None
    source_revision: int | None = None
    source_complete: bool = True


class _SourceRevisionChanged(Exception):
    """Internal signal: own-sid working-store revision advanced on a cached LiveIndex."""


# @beacon[
#   id=opc-pane@PaneReplaySource,
#   slice_labels=opc-pane,opc-rows,
#   kind=ast,
#   comment=Read-only replay/raw IPC in the Store-shaped interface used by the shared row driver and frame reader; enforces schema-1 domain replay coverage and own-sid retention revision observation while keeping 500-event paging and typed read failures.,
# ]
class PaneReplaySource:
    def __init__(self, facade, *, domain='rows', on_page=None):
        self.facade, self.domain, self.on_page = facade, domain, on_page

    def replay(self, cursor=None, sid=None, limit=100):
        page = self.facade._call('replay', execution_id='cc-' + sid, cursor=cursor, limit=limit)
        if not replay_complete(page, self.domain):
            raise ReaderError(409, 'gap', 'durable replay gap; reselect')
        if self.on_page is not None:
            self.on_page(page)
        if isinstance(page, dict) and page.get('gap') and not _PROJECT_THROUGH_HAS_DOMAIN:
            return {**page, 'gap': False}
        return page

    def raw(self, **params):
        return self.facade._call('raw', **params)


class RowsUnavailable(Exception):
    """One execution's rows failed; its reader chooses the unchanged non-rows path."""
    def __init__(self, execution, message):
        super().__init__(message)
        self.execution = execution


class HistoryRequestGone(Exception):
    """The HTTP viewer disappeared before observation started; no native work is involved."""


@dataclass
class _SharedHistoryRead:
    future: Future = field(default_factory=Future)
    checks: list = field(default_factory=list)


@dataclass
class RowsIndex:
    execution: str
    epoch: str
    revision: int
    counts: dict
    head: dict
    status: str = 'complete'
    summary_bytes: int = 0
    activity: dict = field(default_factory=dict)
    permission_requests: dict = field(default_factory=dict)
    facts_pending: OrderedDict = field(default_factory=OrderedDict)
    source_revision: int = 0
    source_complete: bool = True


class StoredScope:
    """Request-local positional view; only addressed pages are read, never retained across reads."""
    def __init__(self, facade, idx, scope, count=None):
        self.facade, self.idx, self.scope = facade, idx, scope
        self.count = idx.counts.get(scope, 0) if count is None else count
        self.known = {r['seq']: r for r in idx.head['rows'] if r['scope'] == scope}

    def __len__(self):
        return self.count

    def __getitem__(self, key):
        if isinstance(key, slice):
            start, end, step = key.indices(self.count)
            if start == 0 and step == 1:
                view = StoredScope(self.facade, self.idx, self.scope, end)
                view.known = self.known
                return view
            return [self[n] for n in range(start, end, step)]
        number = key + self.count if key < 0 else key
        if not 0 <= number < self.count:
            raise IndexError(number)
        if number not in self.known:
            start = number // PAGE_EVENTS * PAGE_EVENTS
            page = self.facade._row_reply(self.idx, 'rows', scope=self.scope,
                from_seq=start, limit=min(PAGE_EVENTS, self.count - start))
            self.known.update((r['seq'], r) for r in page['rows'])
        if number not in self.known:
            raise RowsUnavailable(self.idx.execution, 'missing stored row position')
        return self.known[number]


class _OperationState(threading.local):
    """One thread's nested operation; no observer can reset another's state."""
    def __init__(self):
        self.deadline, self.read_depth = None, 0
        self.row_reads, self.rows_failed, self.row_origins = {}, set(), {}
        self.rows_unreadable = set()
        self.frames, self.host_methods = {}, None
        self.start_check = None
        self.last_host_ms = None
        self.list_timing = None


def _operation_field(name):
    # Preserve the existing offline inspection/deadline seams, backed only by TLS.
    return property(lambda self: getattr(self._operation, name),
                    lambda self, value: setattr(self._operation, name, value))


# @beacon[
#   id=opc-pane@reader_operation,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Nested reads share their thread-local transport budget and staging; completed answers return even when late, and a deadline names the App with an already observed host answer time. Only real rows failures retry; unfinished reads never publish or discard retained indexes.,
# ]
def reader_operation(fn=None, *, lane='history'):
    """Own one transport budget on the chosen lane; never discard a completed answer for lateness."""
    if fn is None:
        return lambda operation: reader_operation(operation, lane=lane)
    @wraps(fn)
    def bounded(self, *args, **kwargs):
        lock = self.history_lock if lane == 'history' else self.control_lock if lane == 'control' else nullcontext()
        with lock:
            previous = getattr(self, '_deadline', None)
            depth = self._read_depth
            if depth == 0 and lane != 'control':
                check = self._operation.start_check
                if check is not None and not check():
                    raise HistoryRequestGone()
            self._read_depth = depth + 1
            if depth == 0:
                self._operation.last_host_ms = None
                self._row_reads, self._rows_failed = {}, set()
                self._row_origins = {}
                self._rows_unreadable = set()
                self._frames, self._host_methods = {}, None
            if previous is None:
                self._deadline = time.monotonic() + 12
            try:
                try:
                    value = fn(self, *args, **kwargs)
                except (RowsUnavailable, TimeoutError, ReaderError) as error:
                    if depth != 0:
                        raise
                    cause = error
                    while cause is not None:
                        if (isinstance(cause, TimeoutError) or
                                (isinstance(cause, ReaderError) and cause.code == 502 and
                                 cause.status == 'read-failure' and
                                 str(cause) == 'pane host read deadline; native execution untouched')):
                            # _row_set/_row_reply may wrap _call's chained TimeoutError in
                            # RowsUnavailable. Time says nothing about projection integrity:
                            # publish nothing, keep every retained index and try rows next poll.
                            raise ReaderError(502, 'read-failure',
                                 'the App did not answer in 12 s' +
                                 (f'; the host answered in {self._operation.last_host_ms:.0f} ms'
                                  if self._operation.last_host_ms is not None else '')) from error
                        cause = cause.__cause__
                    if not isinstance(error, RowsUnavailable):
                        raise
                    self._discard_rows(error.execution)
                    # Re-arm the existing observer budget for replay, never shorten an
                    # outer budget (the offline comparison tool supplies infinity).
                    self._deadline = max(self._deadline, time.monotonic() + 12)
                    value = fn(self, *args, **kwargs)
                if depth == 0:
                    self._publish_rows(value, fn.__name__)
                return value
            finally:
                if depth == 0:
                    self._row_reads.clear()
                    self._rows_failed.clear()
                    self._row_origins.clear()
                    self._rows_unreadable.clear()
                    self._frames.clear()
                    self._host_methods = None
                self._deadline = previous
                self._read_depth = depth
    return bounded


# @beacon[
#   id=opc-pane@control_operation,
#   slice_labels=opc-pane,
#   kind=ast,
#   comment=Manager authority and commands serialize on their own reentrant control lane; the one operation wrapper supplies thread-local budgets without ever waiting for the history lane.,
# ]
def control_operation(fn):
    """Use the existing operation owner, but never a history reader's lock or deadline."""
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
            # A departed leader must not discard the same page a live waiter still
            # requested. These are only nonblocking socket peeks, outside maps.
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


# @beacon[
#   id=opc-pane@ClaudeFacade,
#   slice_labels=opc-pane,opc-manager,
#   kind=ast,
#   comment=History and Manager controls retain their independent lanes and operation-local observers. ClaudeList owns list reads and row builds outside both lanes; published list authorities survive the ordinary handle LRU. Exact-generation Send receipts conversation locking and archived Refine authority stay unchanged.,
# ]
class ClaudeFacade:
    _deadline = _operation_field('deadline')
    _read_depth = _operation_field('read_depth')
    _row_reads = _operation_field('row_reads')
    _rows_failed = _operation_field('rows_failed')
    _row_origins = _operation_field('row_origins')
    _rows_unreadable = _operation_field('rows_unreadable')
    _frames = _operation_field('frames')
    _host_methods = _operation_field('host_methods')

    def __init__(self, history, host_client=None, *, command_client=None,
                 summary_limit=INDEX_SUMMARY_BYTES, names=None, universe_state=None, spawn=None, clock=time.time,
                 places=None, room=None):
        self.history = history
        self._operation = _OperationState()
        # Meta's answers for the tree (ids → {id: {program, conductor_n, parent}}: oc_meta.places, wired by
        # server.main); None: the launch labels' own reading only.
        self.places = places
        # Room's session envelopes (ids → Room.session's canonical data). The default reads Room itself, so
        # the App projects canonical truth with no server wiring; a test may inject a focused reader.
        self.room = room if room is not None else room_sessions
        # Display-only names chosen at New Manager launch (claude_launch.SessionNames), or None.
        self.names = names
        self.client = host_client or PaneHostClient()
        self.command_client = command_client or host_client or PaneManagerClient()
        # Inventory uses an independent transport, never another
        # reader's deadline or the facade lock that Send/target validation uses.
        self._source_owner = self.client
        self.inventory_client = PaneHostClient() if host_client is None else self.client
        self.universe = universe_state if universe_state is not None else UniverseEvidence()
        self.clock = clock
        # Lock order: control -> history (native validate_target only) -> maps.
        # History never takes control; maps never covers IPC or a ClaudeReader call.
        self.history_lock = history.lock
        self.control_lock, self.maps_lock = threading.RLock(), threading.RLock()
        self.lock = self.control_lock  # compatibility seam: the Send/target lane, not history
        self.handles, self.reverse, self.indexes = OrderedDict(), {}, OrderedDict()
        self.evictable_handles = OrderedDict()
        self.store_ref = secrets.token_urlsafe(24)
        self.summary_limit = summary_limit
        # Inventory snapshots by token: a cursor names its snapshot, never hashes every record.
        self.native_inventories = OrderedDict()
        # Open incident bodies by (execution, incident id) for the Manager panel; bounded.
        self.incident_cache = OrderedDict()
        # Refine's sent prose per frozen leaf identity: {row origin: {(chars, sha256 of the prose read)}}.
        self.context_witness = OrderedDict()
        self._shared_reads = {}
        self.list_launch_rows = None
        self.claude_list = ClaudeList(self)

    def __getattr__(self, name):
        # Compatibility for callers/tests using the original history inspection seams.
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

    def _ref(self, kind, identity):
        with self.maps_lock:
            key = (kind, identity)
            ref = self.reverse.get(key)
            if ref not in self.handles:
                ref = secrets.token_urlsafe(24)
                self.reverse[key] = ref
                self.handles[ref] = key
            self.handles.move_to_end(ref)
            if ref not in self.claude_list.pinned_refs:
                self.evictable_handles[ref] = None
                self.evictable_handles.move_to_end(ref)
            self._trim_handles()
            return ref

    def _trim_handles(self):
        """Trim only unpinned handles, under maps_lock; list-owned refs stay live."""
        while len(self.evictable_handles) > HANDLE_LIMIT:
            old, _ = self.evictable_handles.popitem(last=False)
            key = self.handles.pop(old, None)
            if key is not None and self.reverse.get(key) == old:
                self.reverse.pop(key)

    def _has_live(self, ref):
        with self.maps_lock:
            return ref in self.handles

    def _cached_index(self, execution):
        with self.maps_lock:
            return self.indexes.get(execution)

    def _get_live(self, ref, kind):
        with self.maps_lock:
            value = self.handles.get(ref)
            if value is None:
                raise ReaderError(409, 'stale', 'host handle expired; reselect')
            if value[0] != kind:
                raise ReaderError(400, 'schema', 'wrong host handle kind')
            self.handles.move_to_end(ref)  # Actively observed targets remain live in the bounded LRU.
            if ref in self.evictable_handles:
                self.evictable_handles.move_to_end(ref)
            return value[1]

    def _call(self, method, **params):
        try:
            deadline = getattr(self, '_deadline', None)
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError('pane observer deadline')
            started = time.monotonic()
            value = self._client_call(self.client, method, deadline=deadline, **params)
            self._operation.last_host_ms = (time.monotonic() - started) * 1000
            if deadline is not None and time.monotonic() > deadline:
                raise TimeoutError('pane observer deadline')
            if method in ('state', 'list') and self.names is not None:
                self._attach_names(value)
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
        except TimeoutError as error:
            raise ReaderError(502, 'read-failure', 'the App did not answer in 12 s' +
                (f'; the host answered in {self._operation.last_host_ms:.0f} ms'
                 if self._operation.last_host_ms is not None else '')) from error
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

    # @beacon[
    #   id=opc-pane@ClaudeFacade._through_gap,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Required Send, steer, control and reconnect wait out a host gap on no lane and under no deadline, then run again whole with the same IDs and a fresh 12 s or 60 s observer, receipt first; only a step that sent nothing gets here, and a connect failure no wait can outlast answers not-sent.,
    # ]
    def _through_gap(self, operation):
        """Run one required operation, waiting outside its lane and budget while nothing was sent.

        ``operation`` opens its own control lane each lap: receipts, state and every other
        Manager stay answerable during the wait, and its observer budget starts after it."""
        while True:
            try:
                return operation()
            except HostGap:
                wait = getattr(self.command_client, 'wait_for_host', None)
                if wait is None:
                    raise
            try:
                wait()
            except HostNotSent as error:
                raise ReaderError(409, 'not-sent', 'the Claude host cannot be reached; nothing was sent') from error
            time.sleep(HOST_GAP_PAUSE_SECONDS)

    @staticmethod
    def _client_call(client, method, *, deadline=None, **params):
        """Pass the observer budget only to our transport, never into an injected host's params."""
        if getattr(client.call, '__func__', None) is PaneHostClient.call:
            return client.call(method, reader_deadline=deadline, **params)
        return client.call(method, **params)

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
        if record and execution_backend(record.get('execution_id'), record) == 'antigravity':
            ready_manager = bool(record.get('role') == 'Manager' and record.get('ready') is True
                                 and record.get('owner') == 'owned' and record.get('state') == 'ready')
            # Antigravity (Neon) decouples nativeInput and reconnect from runtime controls:
            # controls stay false without revoking idle Send or explicit reconnect.
            return {'history': True, 'live': True, 'context': True, 'inspect': False,
                    'nativeInput': ready_manager, 'controls': False, 'subagents': False,
                    'reconnect': bool(ready_manager or cls._reconnectable(record))}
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
        # Observations, not guessed busy/idle. Reserve the activity evidence first; task
        # summaries keep bounded background tool inputs/start times, never expose prompts or
        # turn a dict registry into a detail-limit stub.
        # Never requested settings as applied; unknown value shapes keep their handling.
        record = normalize_agy_record(record)
        keys = ('backend', 'state', 'primary_turn_open', 'pending_message_uuids', 'background_tasks',
                'owner', 'initialized', 'ready', 'durability', 'native_session_id', 'own_turn', 'phase',
                'turn_live', 'settled', 'process_kept', 'projected',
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
        execution = record.get('execution_id')
        idx = self._row_reads.get(execution) or self._cached_index(execution)
        result['activity'] = self._activity(record, idx)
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
        if execution_backend(record.get('execution_id'), record) == 'antigravity':
            if record.get('owner') == 'owned' and record.get('state') == 'ready':
                if (record.get('own_turn') == 'running' or record.get('active_response')
                        or record.get('phase') == 'running'):
                    activity['state'] = 'writing'
                elif (record.get('own_turn') == 'idle' and not record.get('pending_message_uuids')
                        and not record.get('pending_inputs') and not record.get('wake_pending')):
                    activity['state'] = 'idle'
            stamp = record.get('last_activity_at') or record.get('recency') or record.get('updated_at')
            if type(stamp) in (int, float) and math.isfinite(stamp):
                activity['lastEventAt'] = stamp
            return activity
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
                not (idx and any(g == record.get('generation') for g, _ in idx.permission_requests.copy()))):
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
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=Observe arrival-order activity for both fallback replay and stored-rows activity tail, marking the list row dirty: consumes system/thinking_tokens estimated_tokens, stream_event lifecycle, status/retry/result frames and permission transitions; silence reports never update lastEventAt or drive execution.,
    # ]
    def _observe_activity(self, idx, event, fields=None, text=None):
        """Arrival-order observations only; neither silence nor this viewer drives work."""
        self.claude_list.mark_dirty(idx.execution)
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
        if scope_for(fields) != 'main':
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
    #   comment=Sidebar role badge and grouping from Room's Conductor identity first, then the host registry role refined by the oc_* seat labels (Conductor fork, quick worker, helper); a name mentioning a Manager Session never makes a session a Manager. Display only.,
    # ]
    @staticmethod
    def _display_role(record):
        """The session's real role for the sidebar badge and grouping (display only, never authority).

        The host registry's role, refined by the labels the oc_* scripts stamp on a seat: a Conductor's
        fork of itself (fork_source conductor, host role worker) is a Conductor fork, never a Manager,
        a Conductor or a worker; a quick seat is a quick worker, a helper is a helper. A name or first
        message that mentions a Manager Session never makes a session a Manager."""
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        role = str(record.get('role') or '').lower()
        if labels.get('fork_source') == 'conductor':
            return 'conductor-fork'
        if record.get('_room_is_conductor') is True:
            return 'conductor'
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
    #   comment=The sidebar tree's edge data for one host record: each of the tree's three facts (program core, Conductor number, parent) is Meta's answer where it has a value (placed: oc_meta.places, spec VXED27 §5 M13), else the immutable launch labels' reading (the parent by Meta's rule, rules.started_by over Meta's Claude adapter: a Conductor's launcher, a helper's lead, then the Conductor its start named), field by field, so a session Meta indexes but cannot place keeps its labels' place and never leaves the tree; the rest from the labels (Conductor id, helper's lead, seat role, quick/full, Manager Session, a Conductor's launched_by). A Room Conductor (placed.is_conductor or _room_is_conductor, never a fork) keeps kind conductor and its Room registry number over a stale launch label. A freestanding quick worker or helper (labels quick, no program) gets the same edges without a program. A Conductor fork (fork_source conductor) is marked conductorFork, never a Conductor slot. Malformed values drop out; a number is Meta's or the typed launch labels', never parsed from a title. Display only.,
    # ]
    @staticmethod
    def _lineage(record, placed=None):
        """Where a host session sits in the sidebar's trees (display only): its program's tree, the freestanding
        quick-worker forest (a quick worker or helper started with no program: no `program` key), or None for any
        other session.

        ``placed`` ({program, conductor_n, parent}: Meta's answer, ``oc_meta.places``) gives each of the three facts
        where it has a well-formed value; every other field, and each of the three Meta leaves empty, comes from labels
        the oc_* scripts stamp at launch (immutable), the parent by Meta's own rule (``rules.started_by``), so a
        session Meta indexes but cannot place stays where its labels put it. A value of the wrong shape is dropped,
        never guessed. A number is Meta's or the typed launch labels', never parsed from a title; a Conductor fork
        sits beneath its base by its stamped conductor_n and conductor_id."""
        from engine.meta.rules import session_of, started_by  # Meta's Claude adapter and its "who started it" rule
        labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
        placed = placed if isinstance(placed, dict) else {}
        ident = r'(?:(?:cc|agy)-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|ses_[A-Za-z0-9]{8,64})'
        program = record.get('program') if isinstance(record.get('program'), str) else ''
        meta_core = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', placed['program'].strip()) \
            if isinstance(placed.get('program'), str) else None
        found = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', program.strip())
        core = meta_core.group(1) if meta_core else found.group(1) if found else labels.get('program_core')
        role = str(record.get('role') or '').lower()
        if not isinstance(core, str) or not re.fullmatch(r'[A-Z0-9]{6}', core):
            # Freestanding only when no program was given at all: a malformed one still drops out.
            if program.strip() or labels.get('program_core') is not None or labels.get('quick') is not True \
                    or role not in ('worker', 'helper'):
                return None
            core = None
        fork = labels.get('fork_source') == 'conductor'   # a Conductor's fork of itself: the Conductor at work
        is_conductor = (not fork) and (placed.get('is_conductor') is True
                                       or record.get('_room_is_conductor') is True or role == 'conductor')
        kind = labels.get('kind') if labels.get('kind') in ('conductor', 'seat', 'worker', 'helper') else None
        kind = 'seat' if fork else 'conductor' if is_conductor else 'helper' if role == 'helper' else kind or 'seat'
        lineage = {'program': core, 'kind': kind} if core else {'kind': kind}
        if fork:
            lineage['conductorFork'] = True

        def number(value):
            return value if type(value) is int and 1 <= value <= 999 else None

        title = labels.get('title') if isinstance(labels.get('title'), str) and len(labels['title']) <= 4096 else None
        # Field by field: Meta's or Room's number where it has one, else the typed launch labels (never parsed from
        # title); a Room Conductor's own number wins over a stale launch label.
        n = number(placed.get('conductor_n'))
        if n is None:
            n = number(record.get('_room_conductor_n'))
        if n is None:
            n = number(labels.get('registry_n') if kind == 'conductor' else labels.get('conductor_n'))
        if n is None and kind == 'conductor':
            n = number(labels.get('conductor_n'))
        if n is not None:
            lineage['conductorN'] = n
        parent = placed.get('parent')            # Meta's parent where it has one, else the labels' by Meta's rule
        if not (isinstance(parent, str) and re.fullmatch(ident, parent)):
            parent = started_by(session_of(record), labels.get('launched_by'))
        if isinstance(parent, str) and re.fullmatch(ident, parent):
            lineage['parent'] = parent       # the tree's edge: who started it (§4), Meta's or by Meta's rule
        for key, values in (('conductorId', (labels.get('conductor_id'), record.get('owning_conductor'))),
                            ('parentSeat', (labels.get('parent_seat'), record.get('parent')))):
            value = next((v for v in values if isinstance(v, str) and re.fullmatch(ident, v)), None)
            if value and kind != 'conductor':
                lineage[key] = value
        launcher = labels.get('launched_by')
        if kind == 'conductor' and isinstance(launcher, str) and re.fullmatch(ident, launcher):
            lineage['launchedBy'] = launcher   # the session that launched it: a fork that did shows as a forklift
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

    def _placed(self, records):
        """Meta's answers for these records, one batch ask an inventory (spec VXED27 §5 M13); {} without Meta or when
        it cannot be read, so every lineage keeps its labels' reading."""
        if self.places is None:
            return {}
        try:
            return self.places([r.get('execution_id') for r in records if isinstance(r.get('execution_id'), str)]) or {}
        except Exception:  # noqa: BLE001 — Meta unreadable: the labels' reading, never an empty tree
            return {}

    def _room_envelopes(self, ids):
        """Room's canonical envelopes for these ids; {} when Room cannot answer (never a record substitute)."""
        try:
            return self.room(ids) or {}
        except Exception:  # noqa: BLE001 — Room unreadable: every row keeps an honest unknown
            return {}

    def _inventory_record(self, record, successor=None, fields=None):
        """Snapshot the shared display fields plus the facade's existing live augmentation."""
        record = normalize_agy_record(record)
        summary = {k: record[k] for k in (
            'execution_id', 'native_uuid', 'host_uuid', 'backend', 'generation', 'role', 'cwd',
            'createdAt', 'ready', 'durability', 'native_session_id', 'own_turn', 'phase',
            'turn_live', 'settled', 'process_kept', 'projected',
            'wake_pending', 'fully_idle', 'choices', 'context') if k in record}
        summary.update(host_row_fields(record) if fields is None else fields)
        summary.update(self._live_state(record))
        summary['lifecycle'] = self._lifecycle_word(record)
        last_context = self._row_context(record)
        if last_context:
            summary['lastContext'] = last_context  # the Manager gauges' figure (display only)
        if record.get('archived'):
            summary['trimmed'] = True  # a host tombstone: History's trim forgot it; its conversation is in 📦 History
        if record.get('role') == 'Manager' and self._terminal(record):
            summary['successor'] = successor
            blocked = self._reconnect_blockers(record)
            summary['reconnectBlocked'] = blocked[0] if blocked else None
            summary['reconnectBlockers'] = blocked  # decided on the full record, not this summary
        return summary

    def _source_client(self):
        """Preserve an injected/replaced adapter; only default IPC owns separate transports."""
        if self.client is not self._source_owner:
            return self.client
        return self.inventory_client

    # @beacon[
    #   id=opc-pane@ClaudeFacade._inventory_call,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Exact host selectors for non-list consumers; the App list follower uses the same paged read transport. No history or control lane is held across these reads.,
    # ]
    def _inventory_call(self, method, *, all_records=False, **params):
        """Exhaust the exact list selection without the facade lock; each page owns its existing 12 s budget.

        Used by exact binding consumers, never by a list request."""
        if all_records:
            params['all'] = True
        client = self._source_client()
        return self._inventory_read(client, method, params)

    def _inventory_read(self, client, method, params, *, names=True):
        """One host read, with list pages exhausted and an existing 12 s deadline per page.

        The follower keeps raw rows with names=False and attaches display names only
        when it builds an admitted row. Exact non-list consumers retain names=True."""
        try:
            def call(method, **request):
                started = time.monotonic()
                try:
                    value = self._client_call(client, method, deadline=started + 12, **request)
                    self._operation.last_host_ms = (time.monotonic() - started) * 1000
                    return value
                finally:
                    timing = self._operation.list_timing
                    if timing is not None:
                        timing['host_ms'] += (time.monotonic() - started) * 1000
            value = list_all(call, **params) if method == 'list' else call(method, **params)
            if method == 'list':
                if not isinstance(value, list):
                    raise ReaderError(502, 'read-failure', 'host inventory has an unexpected shape')
                if names and self.names is not None:
                    self._attach_names(value)
            return value
        except ReaderError:
            raise
        except (HostNotSent, ConnectionError) as error:
            raise HostGap(502, 'read-failure', 'Claude host not answering; retained history is independent') from error
        except TimeoutError as error:
            raise ReaderError(502, 'read-failure', 'the App did not answer in 12 s') from error
        except (OSError, RuntimeError, ValueError, AttributeError) as error:
            raise ReaderError(502, 'read-failure', 'the App could not read the Claude host response') from error

    def _universe_rows(self, records, *, envelopes=None):
        """Project Room's five canonical facts onto universe-evidence rows.

        ``envelopes`` are Room's session envelopes for these ids. ``live`` is list membership: the
        canonical ``process_kept`` keeps a resident done row available (a process that is gone does
        not), never the working verdict; ``turn_live`` is that verdict and is never inferred from a
        host record when Room cannot answer. An unprojected row keeps the host's own kept rule for
        membership only, so the list does not collapse while Room is unavailable.
        """
        rows = []
        envelopes = envelopes or {}
        for raw in records:
            record = normalize_agy_record(raw)
            eid = record.get('execution_id')
            key = session_key(eid)
            if key is None:
                continue
            labels = record.get('labels') if isinstance(record.get('labels'), dict) else {}
            parent = record.get('parent') or labels.get('parent_seat')
            parent_key = item_keys.antigravity_session(parent) if is_agy_execution(parent) else session_key(parent)
            projection = session_projection(envelopes.get(eid))
            kept = projection['process_kept']
            rows.append({'key': key, 'program': list_program(record),
                         'parent_key': parent_key,
                         'manager': record.get('role') == 'Manager',
                         'last_at': (list_recency(record) or 0) * 1000,
                         'live': kept if isinstance(kept, bool) else None,
                         'phase': projection['phase'], 'turn_live': projection['turn_live'],
                         'settled': projection['settled'], 'process_kept': kept,
                         'lifecycle': projection['lifecycle'], 'projected': True,
                         'activity': projected_activity(record, projection)})
        return rows

    def live_address(self, uuid_value, agent=None, backend='claude'):
        """(sessionRef, scopeRef) for a live conversation: Antigravity via host select, Claude via native transcript."""
        if backend == 'antigravity':
            if agent is not None or not canonical_uuid(uuid_value):
                return None
            execution = 'agy-' + uuid_value
            snap = getattr(self.claude_list, 'snapshot', None)
            record = snap.records.get(execution) if snap is not None else None
            if record is None:
                try:
                    answer = self._inventory_call('antigravity', operation='select', by='execution_id', value=execution)
                    rows = answer.get('rows') if isinstance(answer, dict) else ()
                    record = next((normalize_agy_record(r) for r in (rows or ())
                                   if isinstance(r, dict) and r.get('execution_id') == execution), None)
                except ReaderError:
                    return None
            if not isinstance(record, dict) or type(record.get('generation')) is not int:
                return None
            generation = record['generation']
            return [self._ref('session', (execution, generation)),
                    self._ref('scope', (execution, generation, 'main'))]
        return self.history.live_address(uuid_value, agent)

    # @beacon[
    #   id=opc-pane@ClaudeFacade.sessions,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=Answer Claude and Antigravity host lists from the single follower's immutable snapshot and change log; no host list read row build or history lock occurs here. Exact one-row lookups support both cc- and agy- executions; the explicit native-history continuation retains its independent provenance and history lane.,
    # ]
    def sessions(self, cursor=None, storeRef=None, workspace=None, role=None, live=False, view='week',
                 since=None, executionId=None, uuid=None):
        """Snapshot lists and deltas; native history is an explicit separate continuation."""
        if type(live) is not bool:
            raise ReaderError(400, 'schema', 'live must be Boolean')
        if live and storeRef not in (None, self.store_ref):
            raise ReaderError(400, 'schema', 'live inventory requires the host store')
        if role not in (None, 'Manager'):
            raise ReaderError(400, 'schema', 'unsupported inventory role')
        if not live and role is None and view not in ('week', 'month', 'all'):
            raise ReaderError(400, 'schema', 'view must be week, month or all')
        if since is not None and cursor is not None:
            raise ReaderError(400, 'schema', 'since is not a full-list cursor parameter')
        if executionId is not None and uuid is not None:
            raise ReaderError(400, 'schema', 'one row needs executionId or uuid, not both')
        execution = executionId
        if uuid is not None:
            if not canonical_uuid(uuid):
                raise ReaderError(400, 'schema', 'one row needs an exact host execution or UUID')
            snap = self.claude_list.snapshot
            execution = ('agy-' + uuid if snap is not None and snap.rows.get('agy-' + uuid) is not None
                         and snap.rows.get('cc-' + uuid) is None else 'cc-' + uuid)
        elif execution is not None and execution_uuid(execution) is None:
            raise ReaderError(400, 'schema', 'one row needs an exact host execution or UUID')
        if cursor and self._has_live(cursor):
            return self._native_sessions(cursor, storeRef, workspace, view)
        if storeRef not in (None, self.store_ref) and execution is None:
            if role == 'Manager':
                reply = self.claude_list.answer('Manager', since=since)
                return {**reply, 'sessions': [], 'hasMore': False, 'nextCursor': None,
                        'version': self.claude_list.snapshot.version}
            self.claude_list._wake(view)
            snapshot = self.claude_list.snapshot
            records = self._native_owners(snapshot, view) if snapshot is not None else []
            native_cursor = self._native_inventory_cursor(('native', cursor, 0), secrets.token_urlsafe(12),
                                                          records, (storeRef, workspace, 'view', view))
            return self._native_sessions(native_cursor, storeRef, workspace, view)
        selected = 'Manager' if role == 'Manager' else 'live' if live else view
        reply = self.claude_list.answer(selected, since=since, cursor=cursor, workspace=workspace, execution=execution)
        if (uuid is not None and execution == 'cc-' + uuid and not reply.get('sessions')
                and self.claude_list._agy_enabled()):
            agy_reply = self.claude_list.answer(selected, since=since, cursor=cursor, workspace=workspace,
                                                execution='agy-' + uuid)
            if agy_reply.get('sessions'):
                reply = agy_reply
        if (not reply['hasMore'] and not reply['delta'] and since is None and execution is None and
                role is None and not live and storeRef is None):
            snapshot = self._operation.list_snapshot
            records = self._native_owners(snapshot, selected)
            reply.update(hasMore=True, status='discovering',
                         nextCursor=self._native_inventory_cursor(('native', None, 0), secrets.token_urlsafe(12),
                                                                  records, (storeRef, workspace, 'view', view)))
        return reply

    @staticmethod
    def _native_owners(snapshot, view):
        """Only this view's host owners participate in the unchanged native seam."""
        owners = []
        for execution in snapshot.members.get(view, ()):
            record, row = snapshot.records.get(execution), snapshot.rows.get(execution)
            if record is not None and row is not None:
                owners.append({**record, **{key: row[key] for key in ('title', 'displayRole', 'roleSource')
                                            if key in row}})
        return owners

    # @beacon[
    #   id=opc-pane@ClaudeFacade._list_row,
    #   slice_labels=opc-pane,opc-programs,
    #   kind=ast,
    #   comment=Build one host display row (Claude or Antigravity) for the follower from the existing projection and App memory: stable session target and scope refs, actual backend on Antigravity rows, file epoch, activity, context and successor metadata. No host or transcript read; the follower batches display labels names and launch rows after this build.,
    # ]
    def _list_row(self, record, successor, placed):
        """Build today's host row once, on the follower, including its stable observation refs."""
        record = normalize_agy_record(record)
        record['createdAt'] = next((float(record[k]) for k in (
            'first_launched_at', 'context_generation_started_at', 'last_activity_at')
            if type(record.get(k)) in (int, float) and math.isfinite(record[k]) and record[k] > 0), 0.0)
        summary = self._inventory_record(record, successor, host_row_fields(record, placed))
        execution, generation = record.get('execution_id'), record.get('generation')
        if (not isinstance(execution, str)
                or not (execution.startswith('cc-') or execution.startswith('agy-'))
                or type(generation) is not int):
            raise ValueError('host summary has no execution or generation')
        is_agy = is_agy_execution(execution)
        idx = None if is_agy else self._cached_index(execution)
        live_state = self._live_state(summary)
        row = {'storeRef': self.store_ref,
            'sessionRef': self._ref('session', (execution, generation)),
            'targetRef': self._ref('archive' if self._terminal(summary) else 'target', (execution, generation)),
            'uuid': summary['uuid'], 'title': summary['title'],
            'cwd': summary['cwd'], 'status': summary.get('state', 'unknown'),
            'fileEpoch': idx.epoch if idx else None,
            'scopes': [{'label': 'main', 'scopeRef': self._ref('scope', (execution, generation, 'main'))}],
            'source': 'host', 'role': summary['role'],
            'executionId': execution, 'generation': generation,
            'createdAt': summary.get('createdAt') or None,
            'state': summary.get('state', 'unknown'), 'liveState': live_state,
            'capabilities': self._capabilities(summary),
            'lifecycle': summary['lifecycle'] if isinstance(summary.get('lifecycle'), str) else self._lifecycle_word(summary),
            'historySeam': {'policy': 'independent-provenance',
                'message': 'Prior native history is an explicit separate source boundary; only UUID+scope+exact content witnessed mirrors are hidden.'}}
        if is_agy:
            row['backend'] = 'antigravity'
        if 'wait' in live_state:
            row['wait'] = live_state['wait']
        if 'wake' in live_state:
            row['wake'] = live_state['wake']
        for key in ('displayRole', 'roleSource', 'managerSession', 'lineage', 'socket', 'account', 'trimmed', 'successor', 'forkAt'):
            if key in summary:
                row[key] = summary[key]
        for key in ('reconnectBlocked', 'lastContext'):
            if summary.get(key):
                row[key] = summary[key]
        attach_display_projection(row)
        self.claude_list.pin(row)
        return row

    @reader_operation(lane=None)
    def _native_sessions(self, cursor, storeRef, workspace, view):
        """Only the native-history stage; host lists never enter this history lane."""
        filters = (storeRef, workspace, 'view', view)
        with self.maps_lock:
            _, native_cursor, _, snapshot, cursor_filters = self._get_live(cursor, 'inventory')
            if cursor_filters != filters:
                raise ReaderError(400, 'schema', 'inventory cursor filter mismatch')
            records = self.native_inventories.get(snapshot)
            if records is None:
                raise ReaderError(409, 'stale', 'the native history list expired; reload it')
        list_window_days = (self.universe.settings.view_window_days if view == 'week' else
                            self.universe.settings.view_wide_window_days if view == 'month' else None)
        native = self.history.sessions(cursor=native_cursor, storeRef=storeRef, workspace=workspace)
        visible = []
        owners = {r.get('native_uuid'): r for r in records}
        for row in native['sessions']:
            owner = owners.get(row['uuid'])
            row.update(role=row.get('role', 'history'), executionId=None, generation=None,
                       state='unmanaged-history', capabilities={**row['capabilities'], 'controls': False})
            if row.get('parentUuid'):
                if owner:
                    with self.history_lock:
                        _, child_path = self.history._get(row['sessionRef'], 'session')
                        row.update(self.history._agent_labels(self.history._get(row['sessionRef'], 'session')[0],
                            child_path, owner.get('title') or row['parentUuid']))
                visible.append(row)
                continue  # A child is neither its parent's native mirror nor its Send target.
            if owner:
                execution = owner['execution_id']
                try:
                    stored = self._rows_available(execution)
                    idx = self._row_set(execution) if stored else self._cached_index(execution)
                    if stored:
                        witnesses = {tuple(w) for w in self._row_reply(idx, 'row_witnesses')['witnesses']}
                except RowsUnavailable:
                    self._discard_rows(execution)
                    stored, idx = False, self._cached_index(execution)
                with self.history_lock:
                    if not stored:
                        witnesses = idx.content_witnesses if isinstance(idx, LiveIndex) else set()
                    index = self.history._session(row['sessionRef'])
                    conversations = [r for r in index.records if r.scope == 'main' and r.kind in ('user', 'assistant')]
                    exact_mirror = bool(idx and idx.status == 'complete' and idx.source_complete and index.status == 'complete' and conversations and
                        all(not r.reason and (r.kind, r.scope, r.uuid, r.content_hash) in witnesses
                            for r in conversations))
                    if exact_mirror:
                        # Same-size writes can share a filesystem timestamp tick. Verify
                        # the bounded current prefix, not cached witnesses alone.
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
                if owner.get('displayRole'):
                    row['displayRole'], row['roleSource'] = owner['displayRole'], 'host-twin'
                row['hostTwin'] = True
                row['historySeam'] = {'executionId': owner['execution_id'],
                    'policy': 'independent-provenance', 'overlap': 'unmerged',
                    'message': 'Separate native history of this host UUID; not the live target.'}
            visible.append(row)
        native['sessions'] = visible
        if not cursor:
            native['listWindowDays'] = list_window_days
        if native['hasMore']:
            native['nextCursor'] = self._native_inventory_cursor(('native', native['nextCursor'], 0), snapshot,
                                                          records, filters)
        return native

    def _native_inventory_cursor(self, position, snapshot, records, filters):
        """The retained native-history continuation, independent of host snapshot cursors."""
        with self.maps_lock:
            self.native_inventories[snapshot] = records
            self.native_inventories.move_to_end(snapshot)
            while len(self.native_inventories) > 8:
                self.native_inventories.popitem(last=False)
            return self._ref('inventory', (*position, snapshot, filters))

    @reader_operation
    def subagents(self, sessionRef, cursor=None):
        with self.history_lock:
            if not self._has_live(sessionRef):
                return self.history.subagents(sessionRef, cursor)
            execution, generation = self._get_live(sessionRef, 'session')
            if is_agy_execution(execution):
                return envelope(backend='antigravity', sessions=[], diagnostics=[],
                                hasMore=False, nextCursor=None, status='complete')
            record = self._state(execution, generation)
            sid, path = self.history.transcript_path(record.get('native_uuid'), record.get('cwd'))
            if sid is None:
                return envelope(sessions=[], diagnostics=[], hasMore=False, nextCursor=None, status='no-transcript-yet')
            parent = self.history._ref('session', (sid, path))
            return self.history.subagents(parent, cursor, parent_title=record.get('title') or record.get('native_uuid'))

    def _index_live(self, execution, epoch=None):
        with self.maps_lock:
            idx = self.indexes.get(execution)
            if idx is None or isinstance(idx, RowsIndex):
                if epoch:
                    raise ReaderError(409, 'stale-epoch', 'host index evicted; reselect')
                idx = LiveIndex(execution)
                self.indexes[execution] = idx
                self.claude_list.mark_dirty(execution)
            if epoch and epoch != idx.epoch:
                raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
            self.indexes.move_to_end(execution)
            while len(self.indexes) > INDEX_FILES:
                evicted, _ = self.indexes.popitem(last=False)
                self.claude_list.mark_dirty(evicted)
            return idx

    def _evict_index(self, execution, idx=None):
        with self.maps_lock:
            current = self.indexes.get(execution)
            if current is not None and (idx is None or current is idx):
                self.indexes.pop(execution, None)
        self.claude_list.mark_dirty(execution)

    @contextmanager
    def _evict_on_not_retained(self, idx):
        try:
            yield
        except ReaderError as error:
            if error_code(error) == EVENT_NOT_RETAINED and isinstance(idx, LiveIndex):
                self._evict_index(idx.execution, idx)
            raise

    def _discard_rows(self, execution):
        self._rows_failed.add(execution)
        self._row_reads.pop(execution, None)
        for key in [key for key in self._row_origins if key[0] == execution]:
            self._row_origins.pop(key)

    # @beacon[
    #   id=opc-pane@ClaudeFacade._publish_rows,
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=Publishes the successful outer read's own rows metadata under the short maps lock and marks changed or evicted list rows dirty. Only events may replace retained replay; no IPC or history lane is introduced here.,
    # ]
    def _publish_rows(self, result, operation):
        if not isinstance(result, dict) or result.get('rowSource') != 'host':
            return
        with self.maps_lock:
            execution = result.get('executionId')
            if execution is None:
                call = self.handles.get(result.get('callRef'))
                execution = call[1][0] if call and call[0] == 'call' else None
            idx = self._row_reads.get(execution)
            if idx is None or idx.epoch != result.get('fileEpoch'):
                return
            if operation != 'events' and isinstance(self.indexes.get(execution), LiveIndex):
                return
            self.indexes[execution] = idx
            self.claude_list.mark_dirty(execution)
            self.indexes.move_to_end(execution)
            while len(self.indexes) > INDEX_FILES:
                evicted, _ = self.indexes.popitem(last=False)
                self.claude_list.mark_dirty(evicted)

    # @beacon[
    #   id=opc-pane@ClaudeFacade._rows_available,
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=Per-execution per-read capability and complete-row-set gate; failed rows leave retained replay untouched and other executions enabled, never a TTL decision.,
    # ]
    def _rows_available(self, execution):
        return self._row_set(execution) is not None

    # @beacon[
    #   id=opc-pane@ClaudeFacade._row_set,
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=One operation-local health capability read stages fresh complete metadata per execution; an explicit unreadable status records only that conversation's quiet notice and keeps the raw path, while failed/unfinished probes never publish over replay progress.,
    # ]
    def _row_set(self, execution):
        """Stage complete rows or the explicit per-execution damage fact; fallback stays unchanged."""
        if execution in self._rows_failed:
            return None
        reads = self._row_reads
        if execution not in reads:
            reads[execution] = None
            try:
                if self._host_methods is None:
                    self._host_methods = frozenset(self._call('health').get('implemented', []))
                methods = ('rows', 'rows_changed', 'row_witnesses', 'row_diagnostics')
                if not all(m in self._host_methods for m in methods):
                    return None
                head = self._call('rows', execution_id=execution, limit=PAGE_EVENTS)
                if head.get('status') == 'unreadable':
                    self._rows_unreadable.add(execution)
                if head.get('status') != 'complete' or not head.get('epoch') or 'agent_info' not in head:
                    return None
                self._row_maps(head)
                source_rev = head.get('source_revision')
                source_rev = source_rev if type(source_rev) is int and source_rev >= 0 else 0
                source_complete = head.get('source_complete') is not False
                idx = RowsIndex(execution, head['epoch'], head['as_of'], dict(head['counts']), head,
                                source_revision=source_rev, source_complete=source_complete)
                old = self._cached_index(execution)
                if isinstance(old, RowsIndex) and old.epoch == idx.epoch:
                    idx.facts_pending = old.facts_pending.copy()
                    if old.source_revision == idx.source_revision:
                        idx.activity, idx.permission_requests = old.activity.copy(), old.permission_requests.copy()
                reads[execution] = idx
                self._row_origins.update(((execution, r['origin']), r) for r in head['rows'])
            except ReaderError as error:
                raise RowsUnavailable(execution, str(error)) from error
        return reads[execution]

    def _row_reply(self, idx, method, **params):
        try:
            page = self._call(method, execution_id=idx.execution, **params)
        except ReaderError as error:
            raise RowsUnavailable(idx.execution, str(error)) from error
        if page.get('status') == 'unreadable':
            self._rows_unreadable.add(idx.execution)
        if (page.get('status') != 'complete' or page.get('epoch') != idx.epoch or
                (method == 'rows' and 'agent_info' not in page)):
            raise RowsUnavailable(idx.execution, 'stored rows changed availability')
        idx.revision = min(idx.revision, page['as_of'])
        if page.get('source_complete') is False:
            idx.source_complete = False
        rev = page.get('source_revision')
        if type(rev) is int and rev >= 0:
            idx.source_revision = max(idx.source_revision, rev)
        self._row_maps(page)
        self._row_origins.update(((idx.execution, r['origin']), r) for r in page.get('rows', []))
        return page

    @staticmethod
    def _row_maps(page):
        # JSON transports integer block keys as strings (not a stream interpretation).
        for row in page.get('rows', []):
            for key in ('stream_types', 'final_blocks', 'thinking', 'text_bytes'):
                row[key] = {int(n): value for n, value in row[key].items()}

    def _row_origin(self, idx, origin, *, reuse=False):
        key = (idx.execution, origin)
        # Activity can reuse all rows this read already holds. Explicit inspection
        # keeps its addressed by-origin witness read, as before.
        if not reuse or key not in self._row_origins:
            page = self._row_reply(idx, 'rows', by_origin=origin, limit=1)
            self._row_origins[key] = page['rows'][0] if page['rows'] else None
        return self._row_origins[key]

    def _rows_changes(self, idx, scope, revision):
        changed, after = revision, -1
        while True:
            page = self._row_reply(idx, 'rows_changed', scope=scope,
                since_changed=changed, after_seq=after, limit=500)
            yield from (r for r in page['rows'] if r['changed'] > revision)
            if not page['has_more']:
                break
            point = tuple(page['next'])
            if point <= (changed, after):
                raise RowsUnavailable(idx.execution, 'stored changes made no progress')
            changed, after = point

    # @beacon[
    #   id=opc-pane@ClaudeFacade._rows_page,
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=Selects a lazy stored scope and one diagnostic/incident page for the ONE events renderer; positional new rows and fully paged changed rows share its budgets and minimum as_of watermark.,
    # ]
    def _rows_page(self, idx, scope, diagnostic_start, incident_start):
        rows = StoredScope(self, idx, scope)
        diagnostics = self._row_reply(idx, 'row_diagnostics', offset=diagnostic_start, limit=100)
        incidents = idx.head if incident_start == 0 else self._row_reply(idx, 'rows',
            scope=scope, from_seq=idx.counts.get(scope, 0), limit=1, incident_offset=incident_start)
        return rows, diagnostics, incidents

    def _rows_diagnostics(self, idx):
        values, offset = [], 0
        while True:
            page = self._row_reply(idx, 'row_diagnostics', offset=offset, limit=500)
            values.extend(page['diagnostics'])
            if not page['has_more']:
                return values
            next_offset = page['next_offset']
            if next_offset is None or next_offset <= offset:
                raise RowsUnavailable(idx.execution, 'stored diagnostics made no progress')
            offset = next_offset

    # @beacon[
    #   id=opc-pane@ClaudeFacade._rows_activity_tail,
    #   slice_labels=opc-rows,
    #   kind=ast,
    #   comment=On the complete stored-rows path, parse newest main row origin and replay events from origin_seq - 1 through a throwaway MemoryRows into _observe_activity within the drain budget using schema-1 activity replay coverage and own-sid revision consistency (no content-delta representatives); no tail cursor is retained and incomplete, uncovered, or failed replay clears current-generation observations.,
    # ]
    def _rows_activity_tail(self, idx, state):
        """Observe only the newest main row's generation, with the existing drain budget.

        The shared projector writes a throwaway MemoryRows; none of its rows are served.
        There is deliberately no retained tail cursor (CF-01).
        """
        newest = idx.head['rows'][-1] if idx.head['rows'] else None
        generation = state.get('generation')
        idx.activity.pop(generation, None)
        idx.permission_requests = {k: v for k, v in idx.permission_requests.items() if k[0] != generation}
        if newest is None or newest['generation'] != generation:
            return
        identity, seq = newest['origin'].rsplit(':', 1)
        tail = LiveIndex(idx.execution, cursor=identity + ':' + str(int(seq) - 1))
        backend = MemoryRows(tail,
            receipt=lambda mid: self._call('receipt', execution_id=idx.execution, message_uuid=mid),
            observe=lambda event, fields=None, text=None: self._observe_activity(idx, event, fields, text))
        end = time.monotonic() + DRAIN_BUDGET_SECONDS
        seen_rev = [None]

        def on_page(page):
            rev = _retention_revision(page)
            if rev is None:
                raise ReaderError(409, 'gap', 'unknown replay retention metadata')
            if seen_rev[0] is None:
                seen_rev[0] = rev
            elif rev != seen_rev[0]:
                raise ReaderError(409, 'stale-epoch', 'source revision changed during activity tail')

        def stop(event):
            return time.monotonic() >= end or (event is not None and event['generation'] != generation)
        try:
            complete = _run_project_through(
                PaneReplaySource(self, domain='activity', on_page=on_page),
                idx.execution[3:], RowProjector(backend), stop=stop, domain='activity',
            )
        except ReaderError:
            complete = False  # activity is auxiliary; it never forces a history drain
        if not complete:
            idx.activity.pop(generation, None)
            idx.permission_requests = {k: v for k, v in idx.permission_requests.items() if k[0] != generation}

    def _card_state(self, execution):
        """Current session state projected from the follower's card map (P3 W2.2: no host state poll)."""
        card, base = self.claude_list.card_for(execution)
        if card is None:
            return None
        state = _card_to_record(card, base=base, now=self.clock())
        if state is not None and self.names is not None:
            self._attach_names(state)
        return state

    def _state(self, execution, generation):
        state = self._card_state(execution)
        if not isinstance(state, dict) or state.get('execution_id') != execution:
            raise ReaderError(409, 'stale', 'registered host identity unavailable')
        if state.get('generation') != generation:
            raise ReaderError(409, 'stale-generation', 'host generation changed; reselect')
        return state

    @staticmethod
    def _terminal(record):
        """Terminal, read from Room's canonical lifecycle (or process_kept when only that is carried).

        A display/target helper (archive instead of target, the successor note), never a liveness
        or lifecycle verdict of its own: a missing projection is not terminal."""
        if not isinstance(record, dict):
            return False
        lifecycle = record.get('lifecycle')
        lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
        if lifecycle.get('state') in ('closed', 'ended'):
            return True
        return record.get('process_kept') is False

        # @beacon[
    #   id=opc-pane@ClaudeFacade._reconnect_blockers,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The pane offers reconnect exactly when the host that answered would accept it: a tombstone (trimmed into 📦 History) first, as the host's refuse_archived refuses it, then the host's own reconnect_blockers under that host's stamped policy; plain-words reasons with the way out.,
    # ]
    @classmethod
    def _reconnect_blockers(cls, record):
        """Plain-words reasons Send cannot reconnect this ended Manager ([] = it can).

        The very function the host's ``reconnect`` enforces, under the policy stamped on the
        record by the host that produced it, so the pane never offers what that host refuses."""
        if record.get('role') != 'Manager' or not cls._terminal(record):
            return ['only an ended registered Manager conversation is reconnected by Send.']
        if record.get('archived'):
            # The host's reconnect refuses a tombstone (refuse_archived); never offer it.
            return ['it was trimmed into 📦 History, where its conversation is kept; start a fresh '
                    'conversation with ＋ New Manager.']
        if isinstance(record.get('reconnectBlockers'), list):
            return list(record['reconnectBlockers'])  # an inventory summary carries the full record's verdict
        if execution_backend(record.get('execution_id'), record) == 'antigravity':
            execution = record.get('execution_id')
            host_uid = record.get('host_uuid') or record.get('native_uuid')
            if not (isinstance(execution, str) and isinstance(host_uid, str)
                    and execution == 'agy-' + host_uid and canonical_uuid(host_uid)):
                return ['its host identity is incomplete.']
            if record.get('owner') != 'gone':
                return ['native ownership is not proved gone; reconnect withheld.']
            if not isinstance(record.get('native_session_id'), str) or not record['native_session_id'].strip():
                return ['this Neon Manager has no recorded native conversation ID to resume.']
            return []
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
        uid = record.get('native_uuid') or record.get('host_uuid')
        if not isinstance(uid, str) or not uid:
            uid = execution_uuid(execution) or execution
        return uid if isinstance(uid, str) and uid else 'unknown'

    @classmethod
    def _lifecycle_word(cls, record):
        """The display word beside Room's canonical facts: live / pending / sleeping / ended.

        A pure mapping of the projected lifecycle state and the row's capabilities; it decides no
        busy, waiting or working verdict (W1-F2 A2, Lead correction)."""
        lifecycle = record.get('lifecycle') if isinstance(record.get('lifecycle'), dict) else {}
        state = lifecycle.get('state')
        if state in ('closed', 'ended') or record.get('process_kept') is False:
            collected = (lifecycle.get('end_reason') == 'collected'
                         or lifecycle.get('close_reason') == 'collected'
                         or record.get('close_reason') == 'collected')
            return 'sleeping' if collected and record.get('role') == 'Manager' and not record.get('archived') else 'ended'
        if state == 'starting':
            return 'pending'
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

    # @beacon[
    #   id=opc-pane@ClaudeFacade._row_context,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The list row's slim lastContext (the /m strip's and the sidebar's Manager gauges): the ONE card/1.context / Room._session_data context payload for both Claude and Neon, measured occupancy over its reported window, or nothing at all when the state is unknown, pruned or unmeasured; never a host call, a learned window, a raw stream or a transcript read.,
    # ]
    def _row_context(self, record):
        """{tokens, window, at} from single-carrier card/1.context / Room._session_data['context'], else None."""
        ctx = record.get('context') if isinstance(record, dict) else None
        if not isinstance(ctx, dict) or ctx.get('state') != 'measured':
            return None
        used = ctx.get('occupancy_tokens')
        if type(used) is not int or isinstance(used, bool) or used < 0:
            return None
        window = ctx.get('window_tokens')
        return {'tokens': used,
                'window': window if type(window) is int and not isinstance(window, bool) and window > 0 else None,
                'at': timestamp_seconds(ctx.get('measured_at'))}

    # @beacon[
    #   id=opc-pane@ClaudeFacade._order_records,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Order projected snapshot records lazily: writable Managers then canonical live turns and their launch ancestors before history. Raw native busy fields cannot revive ended or unknown work; no transcript scan or order pass on a delta.,
    # ]
    def _order_records(self, records):
        """Current work and its launch ancestors before history; Managers keep their first-page place.

        Each record gains `createdAt` (epoch seconds, display order only) for the pane."""
        for record in records:
            if isinstance(record, dict):
                record['createdAt'] = next((float(record[k]) for k in (
                    'first_launched_at', 'context_generation_started_at', 'last_activity_at')
                    if type(record.get(k)) in (int, float) and math.isfinite(record[k]) and record[k] > 0), 0.0)
        by_id = {r.get('execution_id'): r for r in records}
        active, ancestors = set(), set()
        for r in records:
            if not self._terminal(r) and r.get('projected') is True and r.get('turn_live') is True:
                active.add(r.get('execution_id'))
        for execution in active:
            seen, current = set(), by_id.get(execution)
            while current and current.get('execution_id') not in seen:
                seen.add(current.get('execution_id'))
                lineage = self._lineage(current) or {}
                parent = lineage.get('parentSeat') or lineage.get('conductorId')
                if parent not in by_id:
                    # Older launches stamp the program/Conductor number but not its id.
                    parent = next((r.get('execution_id') for r in records
                        if str(r.get('role')).lower() == 'conductor' and lineage.get('program') and
                        (self._lineage(r) or {}).get('program') == lineage['program'] and
                        (self._lineage(r) or {}).get('conductorN') == lineage.get('conductorN')), None)
                if parent not in by_id or parent in seen:
                    break
                ancestors.add(parent)
                current = by_id[parent]
        def order(r):
            execution = r.get('execution_id')
            priority = 0 if self._capabilities(r)['nativeInput'] else 1 if execution in active else 2 if execution in ancestors else 3
            recent = r.get('last_activity_at') if priority in (1, 2) else None
            if type(recent) not in (int, float) or not math.isfinite(recent):
                recent = r.get('createdAt') or 0.0
            return priority, -recent
        return sorted(records, key=order)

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
            if record.get('role') != 'Manager' or not self._terminal(record):
                continue
            best = None
            record_backend = execution_backend(record.get('execution_id'), record)
            for candidate in managers:
                if (candidate.get('native_uuid') == record.get('native_uuid')
                        or execution_backend(candidate.get('execution_id'), candidate) != record_backend):
                    continue
                if record_backend != 'antigravity' and candidate.get('cwd') != record.get('cwd'):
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
                if record_backend == 'antigravity':
                    successor['backend'] = 'antigravity'
                self.claude_list.pin(successor)
            found[record.get('execution_id')] = successor
        return found

    def _successor_for(self, state):
        """(successor, known) from the filled Manager snapshot, never another host list.

        The last good snapshot remains known through a host gap. Only a Manager view
        that has never filled cannot say yet (Conductor ruling [ap:XQDG8S]).
        Conversation authority and the caller's generation checks are unchanged."""
        if state.get('role') != 'Manager':
            return None, True
        snapshot = self.claude_list.snapshot
        if snapshot is None or 'Manager' not in snapshot.members:
            return None, False
        execution = state.get('execution_id')
        row = snapshot.rows.get(execution) if execution in snapshot.members['Manager'] else None
        return deepcopy(row.get('successor')) if row is not None else None, True

    def _ended_message(self, state):
        if self._lifecycle_word(state) not in ('ended', 'sleeping') or state.get('role') != 'Manager':
            return 'host session exited or ownership is unknown; reselect'
        successor, known = self._successor_for(state)
        replacement = ('The live Manager is ' + successor['title'] + '.' if successor else
                       'No live Manager in this workspace is ready yet; the list refreshes automatically.' if known else
                        'The App is still reading its Manager list, so the live Manager cannot be named yet; '
                        'the list refreshes automatically.')
        if state.get('archived'):
            return 'This Manager was trimmed into 📦 History; Send cannot reconnect it. ' + replacement
        if self._lifecycle_word(state) == 'sleeping':
            return 'This Manager is sleeping (reconnects on Send). ' + replacement
        return 'This Manager has ended. ' + replacement + ' Send to it reconnects the conversation.'

    def _get_target(self, ref):
        """Resolve a session-authority ref: a live Send/observation target or an ended
        session's archived (read-only Refine/revalidation) authority."""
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
        if not archived and self._terminal(state):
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
    def _settle(self, idx, *, _raise_revision=False):
        """Catch a strict context read's durable index up inside this reader's observer
        budget. Target/Send authority never depends on this: a stored host target is
        echoed at any honest index status, while a Refine context read must be complete
        to freeze a whole-history path. A too-deep backlog refuses specifically."""
        deadline = getattr(self, '_deadline', None) or (time.monotonic() + 12)
        self._refresh(idx, deadline, _raise_revision=_raise_revision)
        while idx.status == 'indexing' and time.monotonic() < deadline - 0.5:
            self._refresh(idx, deadline, _raise_revision=_raise_revision)
        if idx.status == 'indexing':
            raise ReaderError(409, 'indexing', 'host durable index is still catching up; retry in a moment')

    # @beacon[
    #   id=opc-pane@ClaudeFacade._prefetch,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Optional operation-local whole-frame prefetch under its thread's deadline: health opts in once per outer read, remaining drains without a history cutoff, and skips/refusals/incomplete bytes use the same witnessed per-frame reader.,
    # ]
    def _prefetch(self, cursors, cache):
        """Hint this operation's renderer with whole frames; exact raw/hash witnesses still decide every body."""
        if 'raw_frames' not in (self._host_methods or ()):
            return
        frames = self._frames
        pending = list(dict.fromkeys(c for c in cursors if c not in cache and c not in frames))
        while pending:
            try:
                page = self._call('raw_frames', cursors=pending, budget=4*1024*1024)
            except ReaderError as error:
                if isinstance(error.__cause__, TimeoutError) or error_code(error) in (EVENT_NOT_RETAINED, RAW_UNAVAILABLE):
                    raise  # not a capability refusal: observer budget spent or typed unavailable
                self._host_methods = self._host_methods - {'raw_frames'}
                return  # an older/refusing host uses exactly the ordinary raw path
            if not isinstance(page, dict) or not isinstance(page.get('frames'), dict):
                return
            for cursor in pending:
                frame = page['frames'].get(cursor)
                if not isinstance(frame, dict) or type(frame.get('total')) is not int or not 0 <= frame['total'] <= SOURCE_LIMIT:
                    continue
                try:
                    raw = base64.b64decode(frame['base64'], validate=True)
                except (KeyError, TypeError, ValueError):
                    continue
                if len(raw) == frame['total']:
                    frames[cursor] = raw
            remaining = page.get('remaining')
            if not isinstance(remaining, list):
                return
            remaining = {c for c in remaining if isinstance(c, str)}
            rest = [c for c in pending if c in remaining and c not in frames]
            if len(rest) >= len(pending):
                return  # a non-progressing hint cannot replace raw's existing gap/error checks
            pending = rest

    def _prefetched(self, rows, cache, *, thinking=False, eligible=None, row_key=None):
        """Incremental lookahead for body hints, not another renderer or a limit on rows returned.

        A window is at most the existing page's row count; whole context/changed-row walks
        keep taking windows. Eligibility affects only the hint, never the yielded rows.
        """
        source = iter(rows)
        while True:
            if 'raw_frames' not in (self._host_methods or ()):
                yield from source
                return
            batch = list(islice(source, PAGE_EVENTS))
            if not batch:
                return
            selected = map(row_key, batch) if row_key else batch
            self._prefetch((cursor for row in selected if eligible is None or eligible(row)
                            for cursor in self._row_frames(row, ownership=False, thinking=thinking)), cache)
            yield from batch

    def _raw(self, cursor, cache):
        """Parse through read_frame's existing in-hand/raw paths; release hinted bytes after this parse."""
        if cursor in cache:
            return cache[cursor]
        frames = self._frames
        try:
            value = read_frame(cursor, PaneReplaySource(self), frames)
        finally:
            if frames is not None:
                frames.pop(cursor, None)
        # Request-local only, bounded combined bodies. Repeated 40 blocks reuse one frame.
        total = len(value[0].encode())
        if sum(len(v[0].encode()) for v in cache.values()) + total <= SOURCE_LIMIT:
            cache[cursor] = value
        return value

    def _validated_raw(self, cursor, expected_hash, cache):
        value = self._raw(cursor, cache)
        if expected_hash is None or digest(value[0].encode()) != expected_hash:
            raise ReaderError(409, 'stale-epoch', 'indexed durable raw witness changed; no substitute body')
        return value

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

    def _index_limit(self, idx):
        """Host indexes never refuse a conversation for its event or retained-row count."""
        return None

    # @beacon[
    #   id=opc-pane@ClaudeFacade._refresh,
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=History-lane durable replay drains 500-event continuations within its own budget under schema-1 rows coverage, tracks own-sid source_revision (invalidating the cached LiveIndex at the same head/epoch if it changes) and source_complete from source-loss diagnostics, and marks its list row dirty. The retained cursor survives partial reads; short maps sections evict other indexes and invalidate their list epochs without making the follower take history_lock.,
    # ]
    def _refresh(self, idx, until=None, *, _raise_revision=False):
        """History-lane durable replay: consume continuations (500-event pages)
        until the indexed tail is reached ('complete'), the time budget is spent
        ('indexing', resumable from the retained cursor). `until` is _settle's absolute observer
        deadline; without one, a request drains for at most DRAIN_BUDGET_SECONDS."""
        deadline = until if until is not None else time.monotonic() + DRAIN_BUDGET_SECONDS
        if idx.projector is None:
            backend = MemoryRows(idx,
                receipt=lambda uuid: self._call('receipt', execution_id=idx.execution, message_uuid=uuid),
                observe=lambda event, fields=None, text=None: self._observe_activity(idx, event, fields, text))
            idx.projector = RowProjector(backend)

        def on_page(page):
            rev = _retention_revision(page)
            if rev is None:
                raise ReaderError(409, 'gap', 'unknown replay retention metadata; reselect')
            if idx.source_revision is None:
                idx.source_revision = rev
            elif rev != idx.source_revision:
                self._evict_index(idx.execution, idx)
                raise _SourceRevisionChanged(rev)

        def stop(event):
            now = time.monotonic()
            if (now >= deadline if event is None else now > deadline):
                idx.status = 'indexing'
                return True
            return False

        try:
            complete = _run_project_through(
                PaneReplaySource(self, domain='rows', on_page=on_page),
                idx.execution[3:], idx.projector, stop=stop, domain='rows',
            )
        except _SourceRevisionChanged:
            if _raise_revision:
                raise
            raise ReaderError(409, 'stale-epoch', 'host source revision changed; reselect') from None
        finally:
            if idx.source_complete and not _source_complete_from_diagnostics(idx.diagnostics):
                idx.source_complete = False
        self.claude_list.mark_dirty(idx.execution)
        if not complete:
            idx.status = 'indexing'
            return
        idx.status = 'complete'
        with self.maps_lock:
            while len(self.indexes) > 1 and sum(i.summary_bytes for i in self.indexes.values()) > self.summary_limit:
                old = next(iter(self.indexes))
                if old == idx.execution:
                    break
                self.indexes.pop(old)
                self.claude_list.mark_dirty(old)

    def _refresh_live(self, idx, *, pinned=False, settle=False):
        """Refresh a fallback LiveIndex; an unpinned read rebuilds once if own-sid revision moved."""
        had_prior = idx.source_revision is not None
        try:
            if settle:
                self._settle(idx, _raise_revision=not pinned and had_prior)
            else:
                self._refresh(idx, _raise_revision=not pinned and had_prior)
            return idx
        except _SourceRevisionChanged:
            fresh = self._index_live(idx.execution)
            if settle:
                self._settle(fresh)
            else:
                self._refresh(fresh)
            return fresh

    @staticmethod
    def _row_frames(row, *, ownership=True, thinking=False, call=None):
        """The one frame lister: ownership witnesses (default), rendered prose/thinking, or one snapshot's call.

        Body hints exclude tool input/result witnesses the event renderer never opens;
        snapshot hints include only the selected input's final/partial frames and its joined output.
        """
        if call is not None:
            frames = set(call['partial']) if call['input_path'] == 'stream' else {call.get('frame')}
            _, output = join_status(call)
            if output:
                frames.add(output['frame'])
        elif ownership:
            frames = {row['origin'], row.get('frame')}
            frames.update(b.get('frame') for b in row['final_blocks'].values())
            frames.update(part[0] for part in row['text_parts'])
            frames.update(c.get('frame') for c in row['calls'])
        else:
            frames = set()
            if row['kind'] in ('task', 'result') or (0 < row['prose_bytes'] <= BODY_LIMIT and row['frame'] and not row['stream_types']):
                frames.add(row.get('frame'))
            elif 0 < row['prose_bytes'] <= BODY_LIMIT:
                frames.update(b['frame'] for b in row['final_blocks'].values() if b['type'] == 'text')
                frames.update(part[0] for part in row['text_parts'])
        if thinking:
            prose_bytes = row['prose_bytes'] if row['prose_bytes'] <= BODY_LIMIT else 0
            remaining = max(0, BODY_LIMIT - prose_bytes)
            for number, summary in sorted(row['thinking'].items()):
                if summary['type'] == 'redacted_thinking' or not 0 < summary['bytes'] <= remaining:
                    continue
                final = row['final_blocks'].get(number)
                frames.update([final['frame']] if final else (part[0] for part in summary['parts']))
                remaining -= summary['bytes']
        frames.discard(None)
        return frames

    def _prose(self, row, cache):
        if row['prose_bytes'] == 0:
            return ''
        if row['prose_bytes'] > BODY_LIMIT:
            raise ReaderError(413, 'body-limit', 'prose exceeds 8 MiB')
        if row['frame'] and not row['stream_types']:
            _, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
            fields = root.members()
            return frame_prose(fields, fields['message'].members()['content'], row)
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
            if permitted(value):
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
        value = '\n\n'.join(v for n in sorted(pieces) if permitted(v := ''.join(pieces[n])))
        if len(value.encode()) > BODY_LIMIT:
            raise ReaderError(413, 'body-limit', 'combined prose exceeds 8 MiB')
        return value if permitted(value) else ''

    # @beacon[
    #   id=opc-pane@ClaudeFacade._frozen_changes,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Refine's off-by-N tolerance for a live Manager: growth after the freeze never refuses (new rows past the boundary, rows that sent nothing because they were in flight/tools/excluded, a sent message gaining blocks); only a sent message whose prose no longer begins with what Refine read refuses changed-context. With no witness (a pin not minted by a context read) any change inside the boundary refuses as before.,
    # ]
    def _frozen_changes(self, changed, stored, boundary, revision, sent, cache):
        """Check rows changed since a frozen Refine read: refuse only an earlier message rewritten.

        `sent` maps a row origin to the (chars, sha256) of the prose that read took from it;
        None means no witness, so any body change inside the boundary still refuses."""
        for row in changed:
            if row['body_changed'] <= revision or (stored and row['seq'] >= boundary):
                continue  # unchanged, or appended after the read
            if sent is None:
                raise ReaderError(409, 'changed-context', 'frozen host prose changed; reselect')
            witnesses = sent.get(row['origin'])
            if not witnesses:
                continue  # it contributed nothing: in flight at the read, a tool/internal row or outside the budget
            now = self._prose(row, cache)
            for chars, expected in witnesses:
                if len(now) < chars or hashlib.sha256(now[:chars].encode()).hexdigest() != expected:
                    raise ReaderError(409, 'changed-context',
                                      'an earlier message Refine read was rewritten, not appended; Refine again')

    def _remember_context(self, key, sent):
        with self.maps_lock:
            previous = self.context_witness.get(key, {})
        # Proportional prose bookkeeping stays on the history lane, never under maps.
        merged = {origin: set(witnesses) for origin, witnesses in previous.items()}
        for origin, witnesses in sent.items():
            merged.setdefault(origin, set()).update(witnesses)
        with self.maps_lock:
            self.context_witness[key] = merged
            self.context_witness.move_to_end(key)
            while len(self.context_witness) > CONTEXT_WITNESS_LIMIT:
                self.context_witness.popitem(last=False)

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

    def _calls(self, idx, row, times=False):
        calls = []
        for call in row['calls']:
            status_call, output = join_status(call)
            cref = self._ref('call', (idx.execution, idx.epoch, row['origin'], row['generation'],
                                    row['scope'], call['block'], call['id'], call['name']))
            calls.append({key: call[key] for key in ('block', 'id', 'name', 'inputBytes', 'previewData')})
            calls[-1].update(callRef=cref, outputBytes=output['outputBytes'] if output else None,
                             status=status_call)
            if times:
                # As the call's snapshot states them (display only: how long it took, on its row); the result's row
                # comes from the rows this read already holds when it can.
                calls[-1].update(time=row.get('time'), resultTime=self._result_time(idx, output, reuse=True) if output else None)
        return calls

    # @beacon[
    #   id=opc-pane@ClaudeFacade._event,
    #   slice_labels=opc-pane,opc-rounds,
    #   kind=ast,
    #   comment=One host row as conversation prose, thinking, calls and turn facts with fixed result telemetry and labelled task run ids. Synthetic auth diagnostics display a plain recovery explanation rather than a raw assistant error; raw inspection stays exact. Preserve semantic rows and permanent star keys.,
    # ]
    def _event(self, idx, row, cache, turns=None):
        receipt = run_id = None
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
            run_id = scalar(fields, 'run_id', 'string')
            run_id = run_id if run_id and len(run_id) <= 256 else None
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
            if row['kind'] == 'assistant' and row['scope'] == 'main' and row.get('frame'):
                _, root = self._validated_raw(row['frame'], row['frame_hash'], cache)
                fields = root.members()
                message = fields.get('message')
                if (scalar(fields, 'error', 'string') == 'authentication_failed' and message
                        and message.kind == 'object'
                        and scalar(message.members(), 'model', 'string') == '<synthetic>'):
                    prose = ('Sign-in recovery: Claude could not authenticate this request. The host reports '
                             'recovery status with this session; an automatically re-sent message is answered below.')
            size = len(prose.encode())
            status = 'body-limit' if size > BODY_LIMIT else row['status']
          except ReaderError as error:
            if error.code != 413:
                raise
            prose, size, status = None, None, error.status
        thinking = self._thinking(row, cache, max(0, BODY_LIMIT - (size or 0)))
        facts = self._turn_facts(idx, row, turns) if row['kind'] == 'assistant' else {}
        event = {**facts, 'recordRef': self._record_ref(idx, row), 'uuid': row['uuid'],
                 'kind': row['kind'], 'scope': row['scope'], 'status': status,
                 'text': prose if size is None or size <= BODY_LIMIT else None,
                 'textBytes': size, 'calls': self._calls(idx, row, times=True), 'orphanResults': [],
                 'thinking': thinking, 'partial': row['status'] == 'partial',
                 'replays': row.get('replays', 0), 'source': 'host', 'time': row.get('time'),
                 'generation': row['generation'], 'provenance': 'host-durable-feed',
                 'replayGenerations': row.get('replay_generations', []),
                 **({'receipt': receipt} if receipt is not None else {}),
                 **({'runId': run_id} if run_id is not None else {})}
        # ☆ keys: only the main scope's session is a canonical session key (a host agent scope is its Agent call's id).
        session = item_keys.claude_session(idx.execution) if row['scope'] == 'main' else None
        message_id = row.get('message_id')
        item_keys.stamp_row(event, session, message_id if row['kind'] == 'assistant' else row['uuid'],
                            call_message=message_id)
        event.update(conversation_rows.make_row_record(event))
        return event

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

    # @beacon[
    #   id=opc-pane@ClaudeFacade.host_context_readout,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=The pane's contextReadout from the ONE card/1.context / Room._session_data context payload for both Claude and Neon: a measured call for the current generation, or an honest unknown carrying the recorded window, reason and source; never a host call, a learned window, a raw stream or a transcript read; rides the first events page.,
    # ]
    def _host_context_readout(self, state, generation):
        """Single-carrier contextReadout from card/1.context / Room._session_data['context'] (Claude & Neon)."""
        is_agy = execution_backend(state.get('execution_id'), state) == 'antigravity'
        default_source = 'neon_host' if is_agy else 'claude_host'
        ctx = state.get('context') if isinstance(state, dict) and isinstance(state.get('context'), dict) else None
        raw_win = ctx.get('window_tokens') if ctx else None
        window_tokens = raw_win if type(raw_win) is int and not isinstance(raw_win, bool) and raw_win > 0 else None
        if (ctx is not None and ctx.get('state') == 'measured'
                and type(ctx.get('occupancy_tokens')) is int and not isinstance(ctx.get('occupancy_tokens'), bool)
                and (ctx.get('generation') is None or generation is None or ctx.get('generation') == generation)):
            out = {
                'state': 'measured',
                'occupancy_tokens': ctx['occupancy_tokens'],
                'window_tokens': window_tokens,
                'measured_at': timestamp_seconds(ctx.get('measured_at')),
                'model': ctx.get('model'),
                'message_id': ctx.get('message_id'),
                'source': ctx.get('source') or default_source,
            }
            if isinstance(ctx.get('planning_reference'), dict):
                out['planning_reference'] = deepcopy(ctx['planning_reference'])
            if isinstance(ctx.get('advisory'), dict):
                out['advisory'] = deepcopy(ctx['advisory'])
            return out
        out = {
            'state': 'unknown',
            'occupancy_tokens': None,
            'window_tokens': window_tokens,
            'reason': (ctx.get('reason') if ctx and isinstance(ctx.get('reason'), str) and ctx.get('reason')
                       else 'no measured model call in current generation'),
            'source': (ctx.get('source') if ctx and isinstance(ctx.get('source'), str) and ctx.get('source')
                       else default_source),
        }
        if ctx and isinstance(ctx.get('planning_reference'), dict):
            out['planning_reference'] = deepcopy(ctx['planning_reference'])
        if ctx and isinstance(ctx.get('advisory'), dict):
            out['advisory'] = deepcopy(ctx['advisory'])
        return out

    # @beacon[
    #   id=opc-pane@ClaudeFacade.events,
    #   slice_labels=opc-pane,opc-rows,opc-host-callers,
    #   kind=ast,
    #   comment=Render one addressed conversation page under schema-1 rows coverage and own-sid revision invalidation with validated raw witnesses, intact partials and finals, typed event_not_retained/raw_unavailable, honest sourceComplete and activity coverage. Neon delegates to _agy_events with state plus stored events; the non-lean HTTP route separately rechecks target state after rendering. Shared in-flight reads retain scoped cursors and permanent star references.,
    # ]
    @shared_history_read
    @reader_operation
    def events(self, *, sessionRef=None, scopeRef=None, leafRef=None, fileEpoch=None,
               targetRef=None, cursor=None, fromSeq=None):
        """Render one shared addressed history page/delta, carrying explicit row damage on the raw fallback."""
        ref = targetRef or sessionRef
        if not self._has_live(ref):
            return self.history.events(sessionRef=sessionRef, scopeRef=scopeRef, leafRef=leafRef,
                                       fileEpoch=fileEpoch, targetRef=targetRef, cursor=cursor, fromSeq=fromSeq)
        check_from_seq(fromSeq, targetRef, leafRef, cursor)
        with self.history_lock:
            if targetRef:
                if any((sessionRef, scopeRef)):
                    raise ReaderError(400, 'schema', 'mixed addressing forms')
                probe_kind, (probe_exec, probe_gen) = self._get_target(targetRef)
                if is_agy_execution(probe_exec):
                    return self._agy_events(
                        execution=probe_exec, generation=probe_gen, scope='main',
                        targetRef=targetRef, archived=(probe_kind == 'archive'),
                        leafRef=leafRef, fileEpoch=fileEpoch, cursor=cursor, fromSeq=fromSeq,
                    )
            else:
                probe_exec, probe_gen = self._get_live(sessionRef, 'session')
                ex, gen, scope = self._get_live(scopeRef, 'scope')
                if (ex, gen) != (probe_exec, probe_gen):
                    raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
                if is_agy_execution(probe_exec):
                    return self._agy_events(
                        execution=probe_exec, generation=probe_gen, scope=scope,
                        targetRef=None, archived=False,
                        leafRef=leafRef, fileEpoch=fileEpoch, cursor=cursor, fromSeq=fromSeq,
                    )
            stale_epoch = False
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
                stored = self._rows_available(execution)
                idx = self._row_set(execution) if stored else self._index_live(execution)
                # Drain within the normal refresh budget; a still-cold
                # index is honest metadata, never a loss of session Send authority.
                if stored:
                    pass
                elif leafRef:
                    # A context pin is different: unprocessed final replacements can
                    # change its old prefix. Catch up before claiming it unchanged.
                    idx = self._refresh_live(idx, pinned=True, settle=True)
                else:
                    idx = self._refresh_live(idx, pinned=bool(fileEpoch is not None or cursor is not None))
                epoch = idx.epoch
                boundary, revision = None, None
                if fileEpoch is not None and fileEpoch != epoch:
                    if not stored:
                        raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
                    stale_epoch = True
                if leafRef:
                    # Frozen-context pin: the path witness is validated against the durable
                    # complete index; unlike session authority it must observe every
                    # pending replacement before claiming the frozen read unchanged.
                    ex, ep, sc, count, pinned = self._get_live(leafRef, 'leaf')
                    if (ex, sc) != (execution, scope) or (ep != epoch and not stored):
                        raise ReaderError(409, 'stale-epoch', 'host frozen path identity changed; reselect')
                    if ep != epoch:
                        stale_epoch = True
                    else:
                        boundary, revision = count, pinned
            else:
                execution, generation = self._get_live(sessionRef, 'session')
                ex, gen, scope = self._get_live(scopeRef, 'scope')
                if (ex, gen) != (execution, generation):
                    raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
                epoch, boundary, revision = fileEpoch, None, None
                state = self._state(execution, generation)
                stored = self._rows_available(execution)
                idx = self._row_set(execution) if stored else self._index_live(execution, epoch)
                if stored:
                    if epoch is not None and epoch != idx.epoch:
                        stale_epoch = True
                else:
                    idx = self._refresh_live(idx, pinned=bool(epoch is not None or cursor is not None or leafRef is not None))
            rows = StoredScope(self, idx, scope) if stored else [r for r in idx.rows if r['scope'] == scope]
            # fromSeq: a first page that starts at that row position (seq) with fresh cursors; the
            # viewer resyncs the rows already on screen after a pane-server restart voided its handles.
            mode, old_revision = 'forward', idx.revision
            diagnostic_start, incident_start = 0, 0
            if cursor:
                value = self._get_live(cursor, 'events')
                ex, ep, sc, gen, start, mode, old_revision = value[:7]
                diagnostic_start, incident_start = value[7:9] if len(value) >= 9 else (0, 0)
                if (ex, sc, gen) != (execution, scope, generation) or (ep != idx.epoch and not stored):
                    raise ReaderError(409, 'stale-epoch', 'host cursor identity changed')
                if ep != idx.epoch:
                    # Establish that rows can serve this read before refusing a mode
                    # switch. Never compare a fallback revision with a rows revision;
                    # a downstream failure must still get to try the original cursor
                    # against the retained fallback index.
                    stale_epoch = True
                    start, old_revision = min(start, len(rows)), idx.revision
                    diagnostic_start, incident_start = 0, 0
            if leafRef:
                ex, ep, sc, count, rev = self._get_live(leafRef, 'leaf')
                if (ex, sc) != (execution, scope) or (ep != idx.epoch and not stored):
                    raise ReaderError(409, 'stale-epoch', 'host leaf identity changed')
                if ep != idx.epoch:
                    stale_epoch = True
                elif mode != 'delta':
                    rows = rows[:count]
            with self._evict_on_not_retained(idx):
                if boundary is not None and mode != 'delta':
                    rows = rows[:boundary]
                    changed = self._rows_changes(idx, scope, revision) if stored else rows
                    # The live turn may have moved on since Refine read this path; only a message
                    # that read sent being rewritten refuses (its witness, kept by the context read).
                    frozen = (execution, epoch, scope, boundary, revision)
                    with self.maps_lock:
                        sent = self.context_witness.get(frozen)
                    frozen_cache = {}
                    changed = self._prefetched(changed, frozen_cache, eligible=lambda r:
                        r['body_changed'] > revision and (not stored or r['seq'] < boundary) and bool(sent and sent.get(r['origin'])))
                    self._frozen_changes(changed, stored, boundary, revision, sent, frozen_cache)
                tail_open = stored and fromSeq is None and not cursor and not leafRef
                if not cursor:
                    start = max(0, len(rows) - PAGE_EVENTS) if tail_open else min(fromSeq or 0, len(rows))
                if stored:
                    selected_count = len(rows)
                    rows, diagnostic_page, incident_page = self._rows_page(idx, scope, diagnostic_start, incident_start)
                    rows = rows[:selected_count]
                    self._rows_activity_tail(idx, state)
                cache, events, used, end = {}, [], 0, start
                # Thinking levels come from the session's own native transcript records; an
                # unreadable or missing transcript only leaves the levels out (display only).
                try:
                    from engine.meta.rules import fork_boundary_epoch
                    turns = (self.history.host_turn_ledger(
                        state.get('native_uuid'), state.get('cwd'), fork_at=fork_boundary_epoch(state))
                        if scope == 'main' else None)
                except (ReaderError, OSError):
                    turns = None
                numbers = range(len(rows) - 1, start - 1, -1) if tail_open else range(start, len(rows))
                self._prefetch((c for n in numbers[:PAGE_EVENTS]
                                for c in self._row_frames(rows[n], ownership=False, thinking=True)), cache)
                for number in numbers:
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
                if tail_open:
                    events.reverse()
                    start, end = (events[0]['seq'] if events else len(rows)), len(rows)
                updates, summaries = [], []
                # A forward continuation also refreshes the durable index. Its earlier
                # rows may still be streaming (even when opening completed history).
                # Advancing the cursor revision without their replacements permanently
                # strands the browser on that first partial body.
                if cursor:
                    changed = ((r['seq'], r) for r in self._rows_changes(idx, scope, old_revision)
                               if r['seq'] < min(start, len(rows))) if stored else enumerate(rows[:start])
                    changed = sorted(changed, key=lambda pair: pair[0]) if stored else changed
                    changed = self._prefetched(changed, cache, thinking=True, row_key=lambda pair: pair[1],
                        eligible=lambda r: r['changed'] > old_revision and r['body_changed'] > old_revision)
                    for number, row in changed:
                        if row['changed'] <= old_revision:
                            continue
                        value = self._event(idx, row, cache, turns) if row['body_changed'] > old_revision else None
                        if value is not None:
                            body_size = len(json.dumps(value, ensure_ascii=False).encode())
                            if body_size > PAGE_LIMIT - 64 * 1024:
                                value = self._limit_event(value, body_size)
                            value['seq'] = number
                        summary = [{'recordRef': self._record_ref(idx, row), **call} for call in self._calls(idx, row, times=True)]
                        size = len(json.dumps([value, summary], ensure_ascii=False).encode())
                        if len(updates) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024:
                            # Do not publish a cursor which silently loses earlier replacements.
                            raise ReaderError(409, 'reload-required', 'changed live rows exceed one page; reload')
                        if value is not None:
                            updates.append(value)
                        used += size
                        summaries.extend(summary)
                    used = self._late_facts(idx, rows, start, scope, turns, cache, updates, used)
                activity, agents = self._subagent_activity(idx, rows, start, end, mode, old_revision, bool(cursor), cache,
                    max(0, min(1024 * 1024, PAGE_LIMIT - 128 * 1024 - used))) if scope == 'main' else ([], [])
            pinned_revision = revision if (targetRef and boundary is not None and mode != 'delta') else idx.revision
            identity = (execution, idx.epoch, scope, len(rows), pinned_revision)
            if stored:
                diagnostics, incidents = diagnostic_page['diagnostics'], incident_page['incidents']
                diagnostic_end, incident_end = diagnostic_start + len(diagnostics), incident_start + len(incidents)
                metadata_more = diagnostic_page['has_more'] or incident_end < incident_page['incident_count']
            else:
                diagnostic_end = min(diagnostic_start + 100, len(idx.diagnostics))
                incident_end = min(incident_start + 100, len(idx.incidents))
                diagnostics, incidents = idx.diagnostics[diagnostic_start:diagnostic_end], idx.incidents[incident_start:incident_end]
                metadata_more = diagnostic_end < len(idx.diagnostics) or incident_end < len(idx.incidents)
            more = end < len(rows) or idx.status == 'indexing' or metadata_more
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
                target = self._ref('archive' if self._terminal(state) else 'target', (execution, generation))
            else:
                target = None
            result = envelope(sessionRef=self._ref('session', (execution, generation)),
                scopeRef=self._ref('scope', (execution, generation, scope)), leafRef=leaf,
                fileEpoch=idx.epoch, targetRef=target, events=events, branches=[],
                traces=sorted(s for s in idx.counts if s != 'main') if stored else sorted({r['scope'] for r in idx.rows if r['scope'] != 'main'}),
                diagnostics=[{k: v for k, v in d.items() if k != 'revision'} for d in diagnostics],
                incidents=incidents, liveState=self._live_state(state),
                source='host', role=state.get('role', 'unknown'), executionId=execution, generation=generation,
                indexRevision=idx.revision, snapshotRevision=pinned_revision, status=idx.status,
                sourceComplete=idx.source_complete,
                indexLimit=None if stored else self._index_limit(idx), hasMore=more, rowSource='host' if stored else 'fallback',
                rowsUnreadable=execution in self._rows_unreadable,
                rowsAhead=end < len(rows) or idx.status == 'indexing',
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
            result['sourceProgress'] = {'indexedBytes': self._host_raw_bytes(state) if stored else idx.indexed_bytes,
                'indexedRecords': sum(idx.counts.values()) if stored else len(idx.rows),
                'sourceBytes': self._host_raw_bytes(state), 'status': idx.status,
                'sourceComplete': idx.source_complete, 'kind': 'host-raw'}
            if target:
                result['targetInfo'] = self.target_info(result, state)
            if stale_epoch:
                raise ReaderError(409, 'stale-epoch', 'host mode/epoch changed; reselect')
            return item_keys.stamp_refs(result, 'claude', [result['sessionRef'], result['scopeRef']])

    def _late_facts(self, idx, rows, start, scope, turns, cache, updates, used):
        """Re-send earlier rows whose transcript record (their thinking level) landed after they were sent.

        A display-only replacement with optional body prefetch: no row revision moves,
        so frozen Refine paths are untouched."""
        if turns is None or not idx.facts_pending:
            return used
        sent = {u['recordRef'] for u in updates}
        def candidates():
            positions = None
            for origin in list(idx.facts_pending):
                row = self._row_origin(idx, origin) if isinstance(idx, RowsIndex) else idx.by_origin.get(origin)
                if row is None or row['scope'] != scope or row['uuid'] not in turns.entries:
                    if row is None or row['scope'] != scope:
                        idx.facts_pending.pop(origin, None)
                    continue
                if isinstance(idx, RowsIndex):
                    number = row['seq'] if row['seq'] < len(rows) else None
                else:
                    if positions is None:
                        positions = {id(r): n for n, r in enumerate(rows)}
                    number = positions.get(id(row))
                if number is None or number >= start or self._record_ref(idx, row) in sent:
                    idx.facts_pending.pop(origin, None)
                    continue
                yield origin, number, row
        for origin, number, row in self._prefetched(candidates(), cache, thinking=True, row_key=lambda item: item[2]):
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
    #   slice_labels=opc-pane,opc-rows,
    #   kind=ast,
    #   comment=Display-only child calls/text/tasks through the same renderer and optional raw-body batches, anchored within the selected main path; anchors reuse fetched rows and each missing origin is looked up at most once, including truncated views.,
    # ]
    def _subagent_activity(self, idx, rows, start, end, mode, old_revision, continued, cache, budget=1024 * 1024):
        """Child rows interleaved with this page's main rows, as compact display entries.

        The window is the stretch of arrival order this page covers (after main row
        start-1, before main row end, or to the tail); a delta page sends only entries
        changed since its cursor, wherever they sit, so a running call's status updates
        in place. ``after`` names the preceding primary turn (Dan's message or an
        assistant row) so the browser groups per subagent between primary turns.
        Its stored origin is clamped to the latest anchor in this selected main
        path at or before it; a truncated path never names an anchor outside it.
        Eligible child body frames use the same optional prefetch as main rows."""
        stored = isinstance(idx, RowsIndex)
        has_agents = not stored or any(s.startswith('agent:') for s in idx.counts)
        def boundary(number):
            if not stored or number in rows.known:
                return rows[number]
            page = self._row_reply(idx, 'rows', scope=rows.scope, from_seq=number, limit=1)
            if not page['rows']:
                raise RowsUnavailable(idx.execution, 'stored activity boundary unavailable')
            return page['rows'][0]
        low = boundary(start - 1)['ordinal'] if has_agents and 0 < start <= len(rows) else -1
        high = boundary(end)['ordinal'] if has_agents and end < len(rows) else None
        # Index only the supplied response path, not the full index's anchors.
        # The stored after_origin, not the child's arrival, remains the witness.
        anchors = [] if stored else [r for r in rows if r['kind'] == 'assistant' or (r['kind'] == 'user' and r.get('genuine'))]
        anchor_ordinals = [r['ordinal'] for r in anchors]
        entries = []
        children = self._rows_activity(idx, low, high, mode, old_revision, continued) if stored else idx.rows
        children = self._prefetched(children, cache, eligible=lambda r:
            r['scope'].startswith('agent:') and r['kind'] in ('task', 'assistant') and
            (high is None or r['ordinal'] < high) and
            (r['changed'] > old_revision if mode == 'delta' or (continued and r['ordinal'] <= low) else r['ordinal'] > low))
        for row in children:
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
            if stored:
                stored_anchor = self._row_origin(idx, row['after_origin'], reuse=True) if row.get('after_origin') else None
                after_origin = None
                # The same Q1 clamp as the bisect below, including a frozen prefix.
                if stored_anchor:
                    for number in range(min(stored_anchor['seq'], len(rows) - 1), -1, -1):
                        anchor = stored_anchor if number == stored_anchor['seq'] else rows[number]
                        if anchor['kind'] == 'assistant' or (anchor['kind'] == 'user' and anchor.get('genuine')):
                            after_origin = anchor['origin']
                            break
            else:
                stored_anchor = idx.by_origin.get(row.get('after_origin'))
                at = bisect_right(anchor_ordinals, stored_anchor['ordinal']) - 1 if stored_anchor else -1
                after_origin = anchors[at]['origin'] if at >= 0 else None
            for entry in self._activity_entries(idx, row, cache):
                entry['after'] = self._ref('record', (idx.execution, idx.epoch, after_origin)) if after_origin else None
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
        registry = [((a['generation'], a['call']), a) for a in idx.head['agent_info']] if stored else idx.agent_info.items()
        for (gen, call), info in registry:
            agents.append({'agent': call, 'generation': gen, **{k: info.get(k) for k in (
                'index', 'agentId', 'description', 'subagentType', 'state', 'started', 'finished')}})
        return entries, agents

    def _rows_activity(self, idx, low, high, mode, revision, continued):
        found = {}
        if not any(s.startswith('agent:') for s in idx.counts):
            return []
        if mode != 'delta':
            after = low
            while True:
                page = self._row_reply(idx, 'rows', agent_window=[after, high], limit=500)
                found.update((r['origin'], r) for r in page['rows'])
                if not page['has_more']:
                    break
                next_after = page['next_after_ordinal']
                if next_after <= after:
                    raise RowsUnavailable(idx.execution, 'stored agent window made no progress')
                after = next_after
        if mode == 'delta' or continued:
            for scope in idx.counts:
                if scope.startswith('agent:'):
                    for row in self._rows_changes(idx, scope, revision):
                        if (high is None or row['ordinal'] < high) and (mode == 'delta' or row['ordinal'] <= low):
                            found[row['origin']] = row
        return sorted(found.values(), key=lambda r: r['ordinal'])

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
            except ReaderError as error:
                if error_code(error) in (EVENT_NOT_RETAINED, RAW_UNAVAILABLE):
                    raise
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
        # The one substitution is conversation_rows.limit_row: identity, scope/time/model, star,
        # receipt, runId and turnEnd all stay; only the bodies go. A row still over the page
        # reserve without any body (a pathological diagnostic list, say) sheds repeated call and
        # diagnostic identity here -- the page bound outranks it -- but keeps the row's own facts.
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
        # Host summaries are projected atomically with the page. Native server seam remains.
        return result.get('source') == 'host'

    # @beacon[
    #   id=opc-manager@ClaudeFacade._agy_event,
    #   slice_labels=opc-manager,opc-pane,opc-conversation,
    #   kind=ast,
    #   comment=Adapt one stored native Host row to the shared grammar: Host calls become shared calls with agy-call refs and permanent keys through stamp_row; a positively identified injected BEGIN TOOL RESULT DATA frame gets empty text and toolResults=1 so desktop folds it cleanly like Claude tool-result records and phone hides it; thinking and orphanResults stay empty. Never reclassifies native types.,
    # ]
    def _agy_event(self, execution, generation, epoch, row):
        """Adapt stored Host calls and exact injected frames, preserving row identity and permanent keys.

        The Host owns kind and status. Only a whole codec frame in a SYSTEM_SDK meta row loses its
        App text and sets toolResults=1 (folding away silently on desktop because its verified original
        body rides on its originating tool call); unrelated metadata, thinking and orphan-result shapes
        retain their existing rules.
        """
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
            and result_frame(text, row.get('native_session_id')) is not None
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
    #   comment=Page stored native Host events with a separate state lookup that never wakes. One Host row is one App event; Host seq and UUID are kept; tail-open walks Host 1 MiB page cuts to the true newest tail; cursors are epoch-bound and continuations byte-limited. eventUpdates stay empty: resident rows are not refreshed and later reads may show changed call enrichment.,
    # ]
    def _agy_events(self, *, execution, generation, scope, targetRef, archived, leafRef, fileEpoch, cursor, fromSeq):
        """Page stored rows one for one; separate state lookup never wakes or resumes execution.

        Host seq, UUID and epoch-bound continuation rules are preserved. Tail-open follows Host
        1 MiB page continuations to reach the newest tail without skipping rows. Resident rows
        receive no updates; a later page read can show different retained-evidence call enrichment.
        """
        if scope != 'main':
            raise ReaderError(400, 'schema', 'Antigravity conversations expose only the main scope')
        state = (self._authority_state(execution, generation, archived)
                 if targetRef else self._state(execution, generation))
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
        tail_open = fromSeq is None and not cursor and not leafRef
        if tail_open:
            page = self._call('antigravity', operation='events', execution_id=execution, offset=0, limit=PAGE_EVENTS)
            if not isinstance(page, dict):
                raise ReaderError(404, 'missing', 'registered Antigravity conversation unavailable')
            total = int(page.get('total') or 0)
            if total > PAGE_EVENTS:
                start = max(0, total - PAGE_EVENTS)
                page = self._call('antigravity', operation='events', execution_id=execution,
                                  offset=start, limit=PAGE_EVENTS)
                if not isinstance(page, dict):
                    raise ReaderError(404, 'missing', 'registered Antigravity conversation unavailable')
            else:
                start = 0
            # Host events pages cap at 1 MiB (e.g. a burst of large injected frames): follow
            # same-epoch continuations so tail_open reaches the true newest rows (total - 1).
            tail_rows = list(page.get('rows') or ())
            tail_epoch = page.get('epoch')
            last_off = start
            while (page.get('has_more') and type(page.get('next_offset')) is int
                   and last_off < page['next_offset'] < total):
                last_off = page['next_offset']
                more_page = self._call('antigravity', operation='events', execution_id=execution,
                                       offset=last_off, limit=PAGE_EVENTS)
                if not isinstance(more_page, dict) or more_page.get('epoch') != tail_epoch:
                    break
                batch = list(more_page.get('rows') or ())
                if not batch:
                    break
                tail_rows.extend(batch)
                page = more_page
            page = {**page, 'rows': tail_rows}
        else:
            req_offset = start if cursor else (fromSeq or 0)
            page = self._call('antigravity', operation='events', execution_id=execution,
                              offset=req_offset, limit=PAGE_EVENTS)
            if not isinstance(page, dict):
                raise ReaderError(404, 'missing', 'registered Antigravity conversation unavailable')
            total = int(page.get('total') or 0)
            start = min(req_offset, total)
        epoch = _agy_url_epoch(page.get('epoch'))
        if fileEpoch is not None and fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host epoch changed; reselect')
        if cursor_epoch is not None and cursor_epoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host cursor epoch changed')
        if leaf_epoch is not None and (leaf_epoch != epoch or leaf_boundary > total):
            raise ReaderError(409, 'stale-epoch', 'host frozen path identity changed; reselect')
        limit_total = leaf_boundary if (leaf_boundary is not None and mode != 'delta') else total
        raw_rows = [r for r in (page.get('rows') or ()) if isinstance(r, dict) and type(r.get('seq')) is int
                    and r['seq'] < limit_total]
        events, used, end = [], 0, start
        ordered_rows = reversed(raw_rows) if tail_open else raw_rows
        for raw in ordered_rows:
            row = self._agy_event(execution, generation, epoch, raw)
            size = len(json.dumps(row, ensure_ascii=False).encode())
            if size > PAGE_LIMIT - 64 * 1024:
                row = self._limit_event(row, size)
                size = len(json.dumps(row).encode())
            if events and (len(events) >= PAGE_EVENTS or used + size > PAGE_LIMIT - 64 * 1024):
                break
            events.append(row)
            used += size
            end = row['seq'] + 1
        if tail_open:
            events.reverse()
            end = (events[-1]['seq'] + 1) if events else start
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
        result['contextReadout'] = self._host_context_readout(state, generation)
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
        ref = result['targetRef']
        if not self._has_live(ref):
            return None
        kind, (execution, generation) = self._get_target(ref)
        archived = kind == 'archive'
        state = state if state is not None else self._authority_state(execution, generation, archived)
        captured = result.get('targetInfo')
        if (result.get('rowSource') == 'host' and isinstance(captured, dict) and
                captured.get('targetRef') == ref and captured.get('fileEpoch') == result.get('fileEpoch')):
            # Handler's authority recheck consumes this page's frozen row witness. Re-reading
            # the row set here would read the cold page twice and mix two envelope watermarks.
            return {**captured, 'liveState': self._live_state(state), 'capabilities': self._capabilities(state)}
        if is_agy_execution(execution):
            fields = self._target_fields(ref, execution, generation, state, archived)
            epoch = result.get('fileEpoch')
            total = result.get('indexRevision') if type(result.get('indexRevision')) is int else 0
            return envelope(**{
                **fields,
                'backend': 'antigravity',
                'sessionRef': result['sessionRef'], 'scopeRef': result['scopeRef'], 'leafRef': result.get('leafRef'),
                'fileEpoch': epoch, 'leafUuid': canonical_leaf(result.get('events') or []), 'status': 'complete',
                'contextIdentity': self._ref('context', (execution, generation, epoch, total, total)),
            })
        stored = result.get('rowSource') == 'host' and self._rows_available(execution)
        idx = self._row_set(execution) if stored else None
        fields = self._target_fields(ref, execution, generation, state, archived)
        with self.maps_lock:
            leaf = self.handles.get(result.get('leafRef'))
        # StoredScope is operation-local and may fetch its last row. The retained raw
        # index instead needs the history lane, only AFTER every host metadata read.
        with nullcontext() if stored else self.history_lock:
            idx = idx if stored else self._index_live(execution)
            if result.get('fileEpoch') != idx.epoch:
                raise ReaderError(409, 'stale-epoch', 'host target epoch changed; reselect')
            rows = StoredScope(self, idx, 'main') if stored else [r for r in idx.rows if r['scope'] == 'main']
            boundary, revision = len(rows), idx.revision
            if leaf and leaf[0] == 'leaf' and leaf[1][:3] == (execution, idx.epoch, 'main') and leaf[1][3] <= len(rows):
                boundary, revision = leaf[1][3], leaf[1][4]
            leaf_uuid, status, epoch = canonical_leaf(rows[:boundary]), idx.status, idx.epoch
        return envelope(**{**fields,
            'sessionRef': result['sessionRef'], 'scopeRef': result['scopeRef'], 'leafRef': result['leafRef'],
            'fileEpoch': epoch, 'leafUuid': leaf_uuid, 'status': status,
            'sourceComplete': idx.source_complete,
            'contextIdentity': self._ref('context', (execution, generation, idx.epoch, boundary, revision))})

    def _target_fields(self, ref, execution, generation, state, archived):
        """A host target's session authority, from its registry state alone (no history field).

        An archived target names its live successor; ``successorUnknown: true`` is added only when the host could not
        say ([ap:BQKQDF] 116(a), _successor_for), so the browser never reads that as "no live Manager"."""
        state = normalize_agy_record(state)
        cwd = state.get('cwd')
        cwd = cwd if isinstance(cwd, str) and len(cwd.encode()) <= 4096 else 'unknown'
        successor, known = self._successor_for(state) if archived else (None, True)
        uid = execution_uuid(execution) or (execution[3:] if isinstance(execution, str) else None)
        backend = execution_backend(execution, state)
        fields = dict(targetRef=ref, storeRef=self.store_ref,
            sessionRef=self._ref('session', (execution, generation)),
            scopeRef=self._ref('scope', (execution, generation, 'main')), scope='main',
            uuid=uid, title=self._label(state, execution), cwd=cwd,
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
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=Control-lane selection authority from the follower's card map (Claude or Antigravity) with zero host state calls, independent of the history lock; a targetRef keeps its kind, sessionRef+scopeRef mints the freshly proved kind, and Refine's separate history pin stays untouched.,
    # ]
    @control_operation
    def target_authority(self, targetRef=None, sessionRef=None, scopeRef=None):
        """Control-lane host authority, without taking the history lock or rendering a page.

        The same exact execution, generation, role, capabilities and lifecycle that a history
        read's targetInfo carries, from the follower's card map with zero host state polls;
        leafRef, fileEpoch, leafUuid and contextIdentity are null. Send and selection therefore
        never wait on a page of history, while Refine's frozen pin is still minted and checked
        by the history reads (context, and events with leafRef+fileEpoch). A handle the facade
        does not own is a native history target: its own history read validates it, as before."""
        if targetRef is not None and (sessionRef is not None or scopeRef is not None):
            raise ReaderError(400, 'schema', 'mixed addressing forms')
        if targetRef is None and (sessionRef is None or scopeRef is None):
            raise ReaderError(400, 'schema', 'targetRef, or sessionRef with scopeRef, required')
        if not self._has_live(targetRef if targetRef is not None else sessionRef):
            raise ReaderError(409, 'history-target', 'not a host session handle; its history read validates it')
        with self.control_lock:
            if targetRef is not None:
                kind, (execution, generation) = self._get_target(targetRef)
                archived = kind == 'archive'
                state = self._authority_state(execution, generation, archived)
            else:
                execution, generation = self._get_live(sessionRef, 'session')
                ex, gen, scope = self._get_live(scopeRef, 'scope')
                if (ex, gen) != (execution, generation):
                    raise ReaderError(409, 'ambiguous', 'host scope/session mismatch')
                if scope != 'main':
                    raise ReaderError(400, 'schema', 'only the main conversation can be targeted')
                state = self._state(execution, generation)
                archived = self._terminal(state)
                targetRef = self._ref('archive' if archived else 'target', (execution, generation))
            backend = execution_backend(execution, state)
            info = envelope(**{**self._target_fields(targetRef, execution, generation, state, archived),
                               'backend': backend,
                               'leafRef': None, 'fileEpoch': None, 'leafUuid': None,
                               'contextIdentity': None, 'status': 'authority'})
            return envelope(backend=backend, targetRef=targetRef, sessionRef=info['sessionRef'], scopeRef=info['scopeRef'],
                            status='authority', source='host', role=info['role'], executionId=execution,
                            generation=generation, liveState=info['liveState'], targetInfo=info)

    def _manager_identity(self, targetRef, executionId, generation, *, recovery=False, mutation=False, action=None):
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if recovery and not self._has_live(targetRef):
            # A pane restart invalidates opaque view refs, not the independent host's receipts.
            # Read-only reconciliation may use exact registry identity; it never adopts a writer.
            if execution_uuid(executionId) is None:
                raise ReaderError(409, 'target-mismatch', 'exact registered execution required')
            execution, gen, archived = executionId, generation, False
        elif self._has_live(targetRef):
            kind, (execution, gen) = self._get_target(targetRef)
            archived = kind == 'archive'
        else:
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if execution != executionId or type(generation) is not int or generation < 1:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and generation required')
        uid = execution_uuid(execution)
        is_agy = is_agy_execution(execution)
        if uid is None:
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions permit this operation')
        state = self._card_state(execution)
        state_uid = (state.get('host_uuid') or state.get('native_uuid')) if isinstance(state, dict) else None
        if (not isinstance(state, dict) or state.get('execution_id') != execution
                or state_uid != uid or state.get('role') != 'Manager'):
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
            # and unexited, and mutations need the matching independent capability.
            if self._terminal(state):
                raise ReaderError(409, 'exit', self._ended_message(state))
            if mutation:
                if action == 'control':
                    if not capabilities['controls']:
                        raise ReaderError(409, 'refused', 'native runtime controls are unavailable for this Manager; Send remains independent')
                elif not capabilities['nativeInput']:
                    raise ReaderError(409, 'authority', 'Manager native input authority is unavailable; reselect')
        backend = 'antigravity' if is_agy else 'claude'
        return state, envelope(backend=backend, targetRef=targetRef, source='host', role='Manager',
            executionId=execution, generation=generation, currentGeneration=current,
            uuid=uid, capabilities=capabilities,
            authority=self._authority(archived), archived=archived, lifecycle=self._lifecycle_word(state))

    def _command(self, method, **params):
        try:
            return self._client_call(self.command_client, method, deadline=self._deadline, **params)
        except ReaderError:
            raise
        except HostNotSent as error:
            raise HostGap(409, 'not-sent', 'the Claude host cannot be reached; nothing was sent') from error
        except (RuntimeError, ValueError) as error:
            raise ReaderError(409, 'refused', str(error), error=error_dict(error)) from error
        except (OSError, AttributeError) as error:
            raise ReaderError(502, 'uncertain', 'host reply unavailable; query the same receipt, never resend') from error

    INCIDENTS_SHOWN = 20

    def _open_incidents(self, state):
        """The open escalations of this Manager, summarized for the panel (category, time, what happened)."""
        shown = []
        for incident in (state.get('pending_escalations') or [])[-self.INCIDENTS_SHOWN:]:
            if not isinstance(incident, str):
                continue
            key = (state.get('execution_id'), incident)
            with self.maps_lock:
                body = self.incident_cache.get(key)
            if body is None:
                try:
                    body = self._call('incident', execution_id=state.get('execution_id'), incident_id=incident)
                except ReaderError:
                    body = None  # a host that cannot answer still lists the id
                if isinstance(body, dict):
                    with self.maps_lock:
                        self.incident_cache[key] = body
                        while len(self.incident_cache) > 256:
                            self.incident_cache.popitem(last=False)
            body = body if isinstance(body, dict) else {}
            detail = body.get('detail') if isinstance(body.get('detail'), dict) else {}
            if body.get('category') == 'execution_model_mismatch' and detail.get('execution_model') == '<synthetic>':
                continue  # A local diagnostic was never a positive execution-model witness.
            what = next((detail[k] for k in ('disclosure', 'terminal_error', 'message', 'reason', 'error')
                         if isinstance(detail.get(k), str) and detail[k].strip()), None)
            if what is None and detail:
                what = json.dumps(detail, ensure_ascii=False)
            shown.append({'incidentId': incident, 'category': body.get('category') or 'unknown',
                          'time': body.get('time') if type(body.get('time')) in (int, float) else None,
                          'summary': what[:300] if isinstance(what, str) else None})
        return shown

    # @beacon[
    #   id=opc-pane@ClaudeFacade.manager_operation,
    #   slice_labels=opc-pane,opc-host-callers,
    #   kind=ast,
    #   comment=Own Manager state Send controls and receipts on the control lane without waiting for history; identity and state answers come from ClaudeList's card map with zero host state polls, while unresolved receipt/control-receipt queries remain exact Reader reads. Exact execution generation and UUID/text bind one intent; required commands wait out a host gap outside lane and budget while final refusal codes (account_mismatch, account_unknown, neon_gate_closed) never retry.,
    # ]
    def manager_operation(self, action, targetRef, executionId, generation, **fields):
        """One Manager operation; a required one waits out a host gap with its same IDs."""
        def operation():
            return self._manager_operation(action, targetRef, executionId, generation, **fields)
        return self._through_gap(operation) if action in self.REQUIRED_ACTIONS else operation()

    REQUIRED_ACTIONS = frozenset(('send', 'control', 'resolve-incident'))

    @control_operation
    def _manager_operation(self, action, targetRef, executionId, generation, **fields):
        """Keep identity, receipt reconciliation and one intent together on the control lane.

        A Send's receipt carries the host's answer as distinct facts: ``accepted``, ``withheld``,
        and ``uncertain`` (and for Antigravity, ``consumed``, ``responded``, ``completed``,
        with ``acknowledged`` proved only by exact native user-input consumption, never an
        assistant row). The browsers show each as it is; none is ever resent."""
        recovery = action in ('receipt', 'control-receipt')
        state, result = self._manager_identity(targetRef, executionId, generation, recovery=recovery,
                                               mutation=action in ('send', 'control'), action=action)
        is_agy = is_agy_execution(executionId)
        if action == 'state':
            return {**result, 'liveState': self._live_state(state),
                    'openIncidents': [] if is_agy else self._open_incidents(state)}
        if action == 'resolve-incident':
            if is_agy:
                raise ReaderError(409, 'refused', 'incident disposition is not supported for Neon Managers')
            # Dan's disposition of one open incident (an escalation addressed to him) through the
            # host's own resolve verb: recorded on the incident, never a Send or a native control.
            incident, disposition = fields['incidentId'], fields['disposition']
            if incident not in (state.get('pending_escalations') or []):
                raise ReaderError(409, 'refused', 'that incident is no longer open for this Manager')
            if not disposition.strip() or len(disposition) > 2000:
                raise ReaderError(400, 'schema', 'a nonempty disposition of at most 2000 characters is required')
            body = self._command('resolve_incident', execution_id=executionId, incident_id=incident,
                                 disposition=disposition.strip())
            with self.maps_lock:
                self.incident_cache.pop((executionId, incident), None)
            return {**result, 'status': 'resolved', 'incidentId': incident,
                    'disposition': body.get('disposition') if isinstance(body, dict) else None}
        if action == 'send':
            mid = fields['messageUuid']
            if not canonical_uuid(mid) or not isinstance(fields['original'], str) or not isinstance(fields['submitted'], str) or not fields['submitted']:
                raise ReaderError(400, 'schema', 'canonical message UUID and exact original/nonempty submitted text required')
            if is_agy:
                if fields.get('steer') is True:
                    raise ReaderError(409, 'refused', 'Neon Managers accept idle Send only; mid-turn steering is not supported, so your words stay in the draft')
                value = self._call('antigravity', operation='receipt', execution_id=executionId, message_uuid=mid)
                if value is not None:
                    if value.get('original') != fields['original'] or value.get('submitted') != fields['submitted']:
                        raise ReaderError(409, 'refused', 'message UUID already bound to different original/submission')
                else:
                    self.validate_target(targetRef)
                    value = self._command('antigravity', operation='send', execution_id=executionId,
                                          generation=generation, message_uuid=mid,
                                          original=fields['original'], submitted=fields['submitted'],
                                          only_if_idle=True)
            else:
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
                        if method == 'steer' and error_code(error) == UNKNOWN_METHOD:
                            raise ReaderError(409, 'refused', 'this Claude host predates Send while the Manager '
                                'is busy (its guarded restart enables it); nothing was sent') from error
                        raise
        elif action == 'receipt':
            mid = fields['messageUuid']
            if not canonical_uuid(mid):
                raise ReaderError(400, 'schema', 'canonical message UUID required')
            value = (self._call('antigravity', operation='receipt', execution_id=executionId, message_uuid=mid)
                     if is_agy else self._call('receipt', execution_id=executionId, message_uuid=mid))
        elif action == 'control':
            if is_agy:
                raise ReaderError(409, 'refused', 'native runtime controls are not supported for Neon Managers; idle Send remains available')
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
            if is_agy:
                raise ReaderError(409, 'refused', 'native runtime controls are not supported for Neon Managers')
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
                if is_agy:
                    withheld = value.get('status') == 'not admitted' or value.get('withheld') is True
                    consumed = value.get('consumed') is True
                    completed = value.get('completed') is True
                    consumption_unknown = (bool(value.get('consumption_unknown'))
                                           or value.get('status') == 'consumption_unknown')
                    # Distinct facts: durable admission is accepted, never consumption;
                    # only exact native USER_INPUT consumption acknowledges input (never an assistant row).
                    uncertain = not withheld and (
                        consumption_unknown or value.get('status') == 'uncertain'
                        or (not consumed and not completed and (
                            state.get('owner') != 'owned' or value.get('responded') is True))
                    )
                    value = {
                        **value,
                        'accepted': value.get('durable') is True and value.get('accepted') is True and not withheld,
                        'withheld': withheld,
                        'uncertain': uncertain,
                        'acknowledged': bool(consumed and not uncertain and not withheld),
                    }
                else:
                    # Item 108: a withheld input never reached the agent (the host wrote nothing to it and never sends
                    # it later), so it is neither accepted nor uncertain; an uncertain one may have reached it.
                    withheld = value.get('status') == 'withheld' or value.get('withheld') is True
                    value = {**value, 'accepted': value.get('durable') is True and not withheld, 'withheld': withheld,
                             'uncertain': not withheld and (value.get('status') == 'uncertain' or
                             (not value.get('completed') and bool(state.get('infrastructure_error') or
                              state.get('state') == 'ownership_unknown')))}
            return {**result, 'status': 'accepted' if action == 'send' else 'receipt', 'receipt': value}
        return {**result, 'controlReceipt': value}

    # @beacon[
    #   id=opc-pane@ClaudeFacade.reconnect,
    #   slice_labels=opc-pane,
    #   kind=ast,
    #   comment=One control intent reconnects an ended registered Manager (Claude reconnect or Antigravity resume) by exact execution and expected old generation; a host gap is waited out first, outside lane and budget; only its own per-call observer budget is extended, ownership stays proved settled and at most one replacement precedes the pane's new Send.,
    # ]
    def reconnect(self, targetRef, executionId, generation):
        """Reconnect with only this operation's extended observer budget, after any host gap.

        The pane's Send path calls this first, then rebinds to the returned generation
        and delivers one new journaled Send. Identity is exact (execution + expected old
        generation, passed through to the host unchanged); the host reuses a live
        generation for that expectation and launches at most one replacement, only when
        the old owner is proved gone and its lock is free — a stale expectation whose
        transport is already ended refuses instead of resuming behind the pane's back.
        Ownership uncertainty, other roles and unregistered history all refuse;
        reconnect is never a Send and never repeats an uncertain one."""
        return self._through_gap(lambda: self._reconnect(targetRef, executionId, generation))

    @control_operation
    def _reconnect(self, targetRef, executionId, generation):
        """One reconnect attempt on the control lane."""
        if (not isinstance(targetRef, str) or not 24 <= len(targetRef) <= 64 or
                any(not (c.isascii() and (c.isalnum() or c in '_-')) for c in targetRef)):
            raise ReaderError(409, 'view-only', 'registered host Manager target required; history is view-only')
        if not self._has_live(targetRef):
            raise ReaderError(409, 'stale', 'host handle expired; reselect before reconnect')
        kind, (execution, expected) = self._get_target(targetRef)
        if execution != executionId or type(generation) is not int or generation < 1 or expected != generation:
            raise ReaderError(409, 'target-mismatch', 'exact registered execution and expected generation required')
        uid = execution_uuid(execution)
        is_agy = is_agy_execution(execution)
        if uid is None:
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions reconnect')
        # One reconnect may run the host's launch preflight before it answers: lengthen
        # only this reader's observation window, never a host deadline.
        deadline = getattr(self, '_deadline', None)
        if deadline is not None:
            self._deadline = deadline = max(deadline, time.monotonic() + RECONNECT_OBSERVER_BUDGET)
        state = self._card_state(execution)
        state_uid = (state.get('host_uuid') or state.get('native_uuid')) if isinstance(state, dict) else None
        if (not isinstance(state, dict) or state.get('execution_id') != execution
                or state_uid != uid or state.get('role') != 'Manager'):
            raise ReaderError(409, 'view-only', 'only explicitly host-registered Manager sessions reconnect')
        current = state.get('generation')
        if type(current) is not int or current < generation:
            raise ReaderError(409, 'generation', 'generation changed; reselect before reconnect')
        if self._terminal(state):
            if is_agy and current != generation:
                raise ReaderError(409, 'generation', 'generation changed; reselect before reconnect')
            blocked = self._reconnect_blockers(state)
            if blocked:
                unproved = (state.get('state') == 'ownership_unknown'
                            or state.get('owner') in ('unknown', 'draining')
                            or (is_agy and state.get('owner') != 'gone'))
                raise ReaderError(409, 'ownership' if unproved else 'refused', blocked[0])
        elif not self._ownership_settled(state):
            raise ReaderError(409, 'ownership', 'ownership is not proved settled; reconnect withheld')
        try:
            if is_agy:
                # Reuse an already-live generation idempotently; resume only when ended and proved gone.
                if not self._terminal(state):
                    record = state
                else:
                    record = normalize_agy_record(
                        self._client_call(self.command_client, 'antigravity', deadline=deadline,
                                          operation='resume', execution_id=execution)
                    )
            else:
                # The pane's ORIGINAL expected generation is what the host decides on: a live
                # newer owner may be reused for it, while a stale generation whose transport is
                # ended refuses rather than resuming a conversation the pane no longer knows.
                record = self._client_call(self.command_client, 'reconnect', deadline=deadline,
                                           execution_id=execution, generation=generation)
        except ReaderError:
            raise
        except HostNotSent as error:
            raise HostGap(409, 'not-sent', 'the Claude host cannot be reached; nothing was sent') from error
        except (RuntimeError, ValueError) as error:
            raise ReaderError(409, 'refused', str(error), error=error_dict(error)) from error
        except (OSError, AttributeError) as error:
            # A lost reconnect reply is not an uncertain Send: reconnect is idempotent.
            raise ReaderError(502, 'reply-lost',
                'host reconnect reply unavailable; reconnect is idempotent — re-read state or Send again') from error
        record_uid = (record.get('host_uuid') or record.get('native_uuid')) if isinstance(record, dict) else None
        if (not isinstance(record, dict) or record.get('execution_id') != execution
                or record_uid != uid or record.get('role') != 'Manager'):
            raise ReaderError(502, 'reply-mismatch', 'host reconnect answered a different session; re-read state')
        current = record.get('generation')
        if type(current) is not int or current < generation:
            raise ReaderError(502, 'reply-mismatch', 'host reconnect answered an impossible generation; re-read state')
        backend = 'antigravity' if is_agy else 'claude'
        extra = ({'sessionRef': self._ref('session', (execution, current)),
                  'scopeRef': self._ref('scope', (execution, current, 'main'))} if is_agy else {})
        return envelope(backend=backend,
            targetRef=self._ref('archive' if self._terminal(record) else 'target', (execution, current)),
            executionId=execution, previousGeneration=generation, generation=current,
            uuid=uid, role='Manager', state=record.get('state', 'unknown'),
            liveState=self._live_state(record), lifecycle=self._lifecycle_word(record),
            capabilities=self._capabilities(record), **extra)

    @classmethod
    def _ownership_settled(cls, record):
        """The old owner question is answered and no storage/protocol incident withholds it."""
        return (record.get('state') != 'ownership_unknown' and record.get('owner') not in ('unknown', 'draining')
                and not record.get('infrastructure_error') and not record.get('incident_unpersisted'))

    @control_operation
    def validate_target(self, targetRef):
        if not self._has_live(targetRef):
            return self.history.validate_target(targetRef)
        with self.control_lock:
            # Authority only: exact execution/generation, live owner (or the ended session's
            # archived read-only authority), no leaf/path freeze. Refine's frozen history is
            # validated by its own context read and pinned path.
            kind, (execution, generation) = self._get_target(targetRef)
            archived = kind == 'archive'
            state = self._authority_state(execution, generation, archived)
            if is_agy_execution(execution):
                page = self._call('antigravity', operation='events', execution_id=execution, offset=0, limit=1)
                if not isinstance(page, dict):
                    raise ReaderError(404, 'missing', 'registered Antigravity conversation unavailable')
                epoch = _agy_url_epoch(page.get('epoch'))
                total = int(page.get('total') or 0)
                return envelope(backend='antigravity', targetRef=targetRef, fileEpoch=epoch, indexRevision=total,
                                executionId=execution, generation=generation, status='valid',
                                authority=self._authority(archived), archived=archived,
                                lifecycle=self._lifecycle_word(state),
                                capabilities=self._capabilities(state))
            # This is session authority, not a path read: use the observed epoch without
            # probing rows (or draining history) on a Send/control validation path.
            idx = self._cached_index(execution) or self._index_live(execution)
            return envelope(targetRef=targetRef, fileEpoch=idx.epoch, indexRevision=idx.revision,
                            executionId=execution, generation=generation, status='valid',
                            authority=self._authority(archived), archived=archived,
                            lifecycle=self._lifecycle_word(state),
                            capabilities=self._capabilities(state))

    # @beacon[
    #   id=opc-host-callers@ClaudeFacade._agy_context,
    #   slice_labels=opc-host-callers,
    #   kind=ast,
    #   comment=Acquire every stored Neon events page of 200 rows between two exact-generation checks against ClaudeList's card map (zero antigravity state calls) before selecting whole or budgeted Refine prose; no native wake and no conversation-length page cap.,
    # ]
    def _agy_context(self, targetRef, targetRevision, execution, generation, archived, mode, budgetBytes, before):
        """Exact-generation Antigravity Refine context from stored Host events; admits only genuine prose."""
        self._authority_state(execution, generation, archived)
        raw_rows, offset, epoch, total = [], 0, None, 0
        while True:
            page = self._call('antigravity', operation='events', execution_id=execution, offset=offset, limit=200)
            if not isinstance(page, dict):
                raise ReaderError(404, 'missing', 'registered Antigravity conversation unavailable')
            page_epoch = _agy_url_epoch(page.get('epoch'))
            if epoch is None:
                epoch = page_epoch
                total = int(page.get('total') or 0)
            elif page_epoch != epoch:
                raise ReaderError(409, 'stale-epoch', 'host epoch changed during context read; retry')
            batch = [r for r in (page.get('rows') or ()) if isinstance(r, dict)]
            raw_rows.extend(batch)
            if not page.get('has_more') or not batch:
                break
            offset = page.get('next_offset') if type(page.get('next_offset')) is int else (offset + len(batch))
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
    #   comment=History-lane exact-generation Refine (Claude and Antigravity) admits through conversation_rows.context_prose using projected row facts: genuine user/assistant prose only, never metadata, tool observations or unknown native records. Replay diagnostics and BODY_LIMIT stay first; each exclusion carries a typed kind (replay_diagnostic, body_limit, filtered) beside its human reason; whole/budgeted HistoryBlocks, Read Aloud's before cut and append-tolerant frozen witnesses stay unchanged.,
    # ]
    @reader_operation
    def context(self, targetRef, targetRevision, budgetBytes=50 * 1024, historyMode='budgeted', before=None):
        """Freeze context_prose after diagnostics and Read Aloud's cut, without reading unsettled bodies."""
        mode = check_history_mode(historyMode)
        if not self._has_live(targetRef):
            return self.history.context(targetRef, targetRevision, budgetBytes, mode, before=before)
        if ((mode == 'budgeted' and (type(budgetBytes) is not int or not 5 * 1024 <= budgetBytes <= 400 * 1024))
                or type(targetRevision) is not int or not 0 <= targetRevision <= 2**53 - 1):
            raise ReaderError(400, 'schema', 'invalid context revision/budget')
        with self.history_lock:
            kind, (execution, generation) = self._get_target(targetRef)
            archived = kind == 'archive'
            if is_agy_execution(execution):
                return self._agy_context(targetRef, targetRevision, execution, generation, archived,
                                         mode, budgetBytes, before)
            self._authority_state(execution, generation, archived)
            stored = self._rows_available(execution)
            idx = self._row_set(execution) if stored else self._index_live(execution)
            if not stored:
                idx = self._refresh_live(idx, pinned=False, settle=True)
            if idx.status != 'complete':
                raise ReaderError(409, 'incomplete-context', 'host context requires a complete replay')
            # Freeze this read's own main path. The provider sees exactly this history:
            # growth beyond it stays out, a live turn moving on while it is read is fine
            # (_frozen_changes), and only a message it read being rewritten refuses.
            rows = StoredScope(self, idx, 'main') if stored else [r for r in idx.rows if r['scope'] == 'main']
            diagnostics = self._rows_diagnostics(idx) if stored else idx.diagnostics
            boundary, revision = len(rows), idx.revision
            history, exclusions, cache, sent = HistoryBlocks(mode, budgetBytes), [], {}, {}
            # A replay diagnostic (an unknown block, an overlapping stream, a skipped event)
            # excludes the rows its frame touched and is listed, never the whole conversation.
            damaged = {d['cursor']: d['status'] for d in diagnostics if d['status'] != RESULT_RECEIPT_DIAGNOSTIC}
            touched = set()
            found = before is None
            def earlier():
                nonlocal found
                for row in reversed(rows):
                    if not found:  # Read Aloud: cut before any raw-body prefetch
                        found = row['uuid'] == before
                        continue
                    yield row
            eligible = lambda r: r['genuine'] and r['status'] == 'stored' and r['prose_bytes'] <= BODY_LIMIT and not (
                damaged and any(c in damaged for c in self._row_frames(r)))
            with self._evict_on_not_retained(idx):
                for row in self._prefetched(earlier(), cache, eligible=eligible):
                    hit = next((damaged[c] for c in self._row_frames(row) if c in damaged), None) if damaged else None
                    if hit is not None:
                        touched.update(c for c in self._row_frames(row) if c in damaged)
                        exclusions.append({'uuid': row['uuid'], 'kind': 'replay_diagnostic', 'reason': 'replay diagnostic: ' + str(hit)[:160]})
                        continue
                    if row['prose_bytes'] > BODY_LIMIT:
                        exclusions.append({'uuid': row['uuid'], 'kind': 'body_limit', 'reason': 'body-limit'})
                        continue
                    # A streaming row has no settled context body. Keep its frames unread, as the
                    # batch hint does, and still let the shared rule see its original partial fact.
                    prose = '' if row['status'] == 'partial' else self._prose(row, cache)
                    if not prose and row['genuine'] and row['status'] == 'stored':
                        continue
                    if len(prose.encode()) > BODY_LIMIT:
                        continue
                    admitted = conversation_rows.context_prose({
                        'kind': row['kind'], 'isMeta': False, 'text': prose,
                        'textBytes': len(prose.encode()), 'partial': row['status'] == 'partial'})
                    if admitted is None:
                        exclusions.append({'uuid': row['uuid'], 'kind': 'filtered', 'reason': 'partial/internal/recovery/tool/unknown'})
                        continue
                    label, prose = admitted
                    status = history.add(row['uuid'] or row['origin'], label, prose)
                    if status in ('fits', 'truncated'):
                        sent[row['origin']] = {(len(prose), hashlib.sha256(prose.encode()).hexdigest())}
                    if status != 'fits':
                        if status == 'truncated':
                            history.users += row['kind'] == 'user'
                        break
                    history.users += row['kind'] == 'user'
                if not found:
                    raise ReaderError(409, 'missing', "that message is not on this conversation's main path")
                # Diagnostics no context row carries (an event skipped whole) are listed first.
                exclusions[:0] = [{'uuid': None, 'kind': 'replay_diagnostic', 'reason': 'replay diagnostic, not in context: ' + str(status)[:160]}
                                  for cursor, status in damaged.items() if cursor not in touched][:20]
                self._authority_state(execution, generation, archived)
                changed = self._rows_changes(idx, 'main', revision) if stored else rows
                changed = self._prefetched(changed, cache, eligible=lambda r:
                    r['body_changed'] > revision and (not stored or r['seq'] < boundary) and bool(sent.get(r['origin'])))
                self._frozen_changes(changed, stored, boundary, revision, sent, cache)
            result, boundaries = history.finish()
            frozen = (execution, idx.epoch, 'main', boundary, revision)
            self._remember_context(frozen, sent)
            leaf = self._ref('leaf', frozen)
            return envelope(targetRef=targetRef, targetRevision=targetRevision, storeRef=self.store_ref,
                sessionRef=self._ref('session', (execution, generation)), scopeRef=self._ref('scope', (execution, generation, 'main')),
                leafRef=leaf, fileEpoch=idx.epoch, leafUuid=canonical_leaf(rows),
                indexRevision=idx.revision, executionId=execution, generation=generation, source='host',
                rowSource='host' if stored else 'fallback', sourceComplete=idx.source_complete,
                authority=self._authority(archived), archived=archived,
                contextIdentity=self._ref('context', (execution, generation, idx.epoch, boundary, revision)),
                text=result, bytes=len(result.encode()), turns=len(boundaries), users=history.users,
                historyMode=mode, historyBoundaries=boundaries,
                readAt=int(time.time() * 1000), exclusions=exclusions[:100], status='stored')

    def _call_row(self, callRef, fileEpoch):
        """Try the rows origin before a mode refusal, so failed inspection can retain replay's call."""
        execution, epoch, origin, generation, scope, number, callid, name = self._get_live(callRef, 'call')
        if fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch mismatch')
        stored = self._rows_available(execution)
        idx = self._row_set(execution) if stored else self._index_live(execution, epoch)
        row = self._row_origin(idx, origin) if stored else None
        if idx.epoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call mode/epoch changed; reselect')
        if not stored:
            row = idx.by_origin.get(origin)
        matches = [(row, c) for c in row['calls'] if (c['block'], c['id'], c['name']) == (number, callid, name)] if row and row['generation'] == generation and row['scope'] == scope else []
        if len(matches) != 1:
            raise ReaderError(409, 'ambiguous', 'host call witness unavailable')
        return idx, matches[0][0], matches[0][1]

    def _agy_call(self, callRef, fileEpoch):
        """Resolve one native call's fixed handle identity through the stored Host tool_step owner."""
        identity = self._get_live(callRef, 'agy-call')
        execution, generation, epoch, native, step, uid, block, callid = identity
        if fileEpoch != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch mismatch')
        response = self._call('antigravity', operation='tool_step', execution_id=execution,
                              native_session_id=native, step_index=step, block=block)
        if response is None:
            raise ReaderError(404, 'missing', 'registered Antigravity tool step unavailable')
        if _agy_url_epoch(response['epoch']) != epoch:
            raise ReaderError(409, 'stale-epoch', 'host call epoch changed; reselect')
        if response['uuid'] != uid or response['call']['id'] != callid:
            raise ReaderError(409, 'ambiguous', 'host call witness unavailable')
        return identity, response

    @reader_operation
    # @beacon[
    #   id=opc-pane@ClaudeFacade.witness,
    #   slice_labels=opc-rows,opc-manager,
    #   kind=ast,
    #   comment=Build call witness identity: Claude calls by directly reading and validating the retained raw creating frame at row['origin'] (with row['origin_hash']) via _validated_raw, even after every block of a streamed row is finalized and deltas are collected (missing raw surfaces coded raw_unavailable); Antigravity agy-call refs from the stored Host tool_step read with the committed line digest as recordHash.,
    # ]
    def witness(self, callRef, fileEpoch):
        """Read the existing Claude raw-frame witness or a native tool step's stored Host witness."""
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
                'sessionUuid': execution[4:], 'scope': 'main', 'recordHash': response['recordSha256'],
                'blockIndex': block, 'callId': callid, 'callRef': callRef, 'fileEpoch': epoch,
            }
            return envelope(identity=identity, callRef=callRef, fileEpoch=epoch, rowSource='host',
                            toolName=call['name'], source='host', sessionTitle=execution,
                            workspaceName='host-owned', provenance='host-agy-stored')
        idx, row, call = self._call_row(callRef, fileEpoch)
        # Reopen immutable origin, not a mutable final hash in mailbox identity.
        with self._evict_on_not_retained(idx):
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
                        rowSource='host' if isinstance(idx, RowsIndex) else 'fallback',
                        toolName=call['name'], source='host', sessionTitle=idx.execution,
                        workspaceName='host-owned', provenance='host-durable-feed')

    @reader_operation
    # @beacon[
    #   id=opc-pane@ClaudeFacade.snapshot,
    #   slice_labels=opc-rows,opc-manager,
    #   kind=ast,
    #   comment=Read one selected call's exact raw input and joined model-facing output for Inspect, phone tool bars, call stars and note context: Claude through stored or replayed raw witnesses (retired partial cursors raise event_not_retained, missing raw raises raw_unavailable); Antigravity through stored Host tool_step with backend='antigravity', provenance='host-agy-stored', canonical original input, committed or SHA-256-verified retained original output, and liveState from stored state.,
    # ]
    def snapshot(self, callRef, fileEpoch):
        """Read a selected Claude call or native tool step through the one shared snapshot seam.

        Native input is canonical original callback arguments when proved; output is committed or a
        verified retained original, never a model-receipt claim. Emits backend='antigravity' so phone
        /m tool-record reads and the desktop Tool Inspector share the exact snapshot without mismatch.
        """
        if not self._has_live(callRef):
            return self.history.snapshot(callRef, fileEpoch)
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
        with self.history_lock:
            idx, row, call = self._call_row(callRef, fileEpoch)
            if not isinstance(idx, RowsIndex):
                self._refresh_live(idx, pinned=True)
                idx, row, call = self._call_row(callRef, fileEpoch)
            cache = {}
            with self._evict_on_not_retained(idx):
                self._prefetch(self._row_frames(row, call=call), cache)
                input_value = None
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
                    input_value = recorded_value(text, block.get('input'))
                status, output = join_status(call)
                out, result_time, diff_metadata = None, None, None
                if output:
                    text, root = self._validated_raw(output['frame'], output['frame_hash'], cache)
                    diff_metadata = recorded_value(text, root.members().get('tool_use_result'))
                    block = root.members()['message'].members()['content'].children[output['block']].members()
                    out = result_projection(text, block.get('content'))
                    result_time = self._result_time(idx, output)
            counts = [len(v.encode()) if v is not None else None for v in (inp, out)]
            if sum(v or 0 for v in counts) > BODY_LIMIT:
                raise ReaderError(413, 'body-limit', 'combined stored host snapshot exceeds 8 MiB; not cropped')
            state = self._card_state(idx.execution) or {}
            blocked = (state.get('generation') != row['generation'] or state.get('owner') in ('gone', 'unknown') or
                       state.get('state') in ('ownership_unknown', 'infrastructure_error') or
                       bool(state.get('infrastructure_error')))
            return envelope(callRef=callRef, fileEpoch=fileEpoch, input=inp, output=out,
                diff=claude_diff(call['name'], input_value, diff_metadata, status),
                rowSource='host' if isinstance(idx, RowsIndex) else 'fallback',
                inputBytes=counts[0], outputBytes=counts[1], status=status,
                inputAvailability='stored' if inp is not None else 'missing',
                outputAvailability='stored' if out is not None else status, caption='stored', artifactRef=None,
                inputFinal=call['input_path'] == 'final', live=True,
                terminal=status in ('stored', 'error', 'ambiguous') or blocked,
                liveState=self._live_state(state), time=row.get('time'), resultTime=result_time,
                provenance='host-durable-feed', outputProvenance='native model-facing tool_result; diagnostic payload is not output')

    def _result_time(self, idx, output, reuse=False):
        """The time of the row a tool result arrived in (display only: how long the call took); unknown → None."""
        try:
            row = self._row_origin(idx, output['frame'], reuse=reuse) if isinstance(idx, RowsIndex) else idx.by_origin.get(output['frame'])
        except (ReaderError, RowsUnavailable, KeyError, TypeError):
            return None
        stamp = row.get('time') if isinstance(row, dict) else None
        return stamp if type(stamp) in (int, float) else None

    @reader_operation
    def artifact(self, artifactRef, callRef, fileEpoch):
        if self._has_live(callRef):
            raise ReaderError(404, 'missing', 'host offload stub is the recorded result; no verified artifact reference')
        return self.history.artifact(artifactRef, callRef, fileEpoch)


def canonical_leaf(rows):
    from claude_reader import UUID
    uid = rows[-1]['uuid'] if rows else None
    return uid if isinstance(uid, str) and UUID.fullmatch(uid) else None
