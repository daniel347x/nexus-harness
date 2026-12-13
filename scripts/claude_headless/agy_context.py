"""Continuous native transcript observation and bound previous-invocation context."""
from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import NamedTuple
from zoneinfo import ZoneInfo

import native_surface
import model_catalog
from adapters import agy_transcript as _agy_transcript


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def content_texts(value):
    """Retain exact strings from the native content field, never from assistant metadata."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [text for child in value for text in content_texts(child)]
    if isinstance(value, dict):
        return [text for child in value.values() for text in content_texts(child)]
    return []


def positive_count(value, *, zero=True):
    return type(value) is int and value >= (0 if zero else 1)


MORE_TO_OBSERVE = 'more to observe'  # a page bound stopped the observation; the rest is the next page
TAIL_WINDOW = 65536  # committed prefix tail window hashed by Transcript.observe (P2 H3.2, Q2 [ap:3F8T9W])
# Every known status that terminates a step: DONE is success, CANCELED is what Antigravity writes for a tool call cut
# by a close in the middle of the call ([ap:UMNHM5]), and ERROR/INVALID are native failures. P2a admits all four for
# every row type while DONE alone may move occupancy, epochs, model evidence or consumption.
KNOWN_STEP_TYPES = native_surface.names('antigravity', 'step_type')
"""The transcript's step types this reader knows: a view of the inventory."""
KNOWN_STEP_STATUSES = native_surface.names('antigravity', 'step_status')
"""The transcript's step statuses this reader knows: a view of the inventory."""
KNOWN_TERMINAL_STATUSES = tuple(sorted(KNOWN_STEP_STATUSES - {'RUNNING'}))
"""The terminal statuses a native row may carry: DONE, CANCELED, ERROR and INVALID, for every step type."""
GENERIC_ENDS = tuple(sorted(KNOWN_STEP_STATUSES - {'DONE', 'RUNNING'}))
"""Compatibility constant only: no production path gates a status by step type any more (P2a)."""
_ORDER_FALLBACKS = {'count': 0}  # P2 H3.3: health.antigravity.order_fallbacks


def note_order_fallback():
    """Count one kept-order range fallback to full decode (health.antigravity.order_fallbacks)."""
    _ORDER_FALLBACKS['count'] += 1


def order_fallbacks():
    """Cumulative kept-order range fallbacks in this process."""
    return _ORDER_FALLBACKS['count']


def _continuity(source):
    """A source's continuity facts: everything but its observation stamp, reconcile watermarks and derived cache."""
    return {key: value for key, value in source.items()
            if key not in ('observed_at', 'reconciled', 'reconciled_through_step',
                           'inline_awaiting_invocation', 'last_model_invocation_json')}


class SourceStatus(NamedTuple):
    cohort: str
    reason: str
    path: str | None
    generation: int | None
    continuity_lost: bool


# @beacon[
#   id=agy-context@classify_source,
#   slice_labels=opc-session-lifecycle,opc-neon-host,
#   kind=ast,
#   comment=Classify one typed agy_sources control dictionary into corrupt, unavailable, observed or awaiting_hook under P2 §5.3a; cross-generation usage readers retain the same completeness and continuity qualification without a body-store dependency.,
# ]
def classify_source(row, *, execution_native) -> SourceStatus:
    """Classify one typed source dictionary totally under P2 [ap:DSXMTG] §5.3a.

    Five-step total order (first match wins, zero holes):
      1. corrupt
      2. unavailable (checked BEFORE observed so pathful prefix_ok=False / continuity_lost=True never read observed)
      3. observed
      4. awaiting_hook
      5. corrupt (catch-all)
    """
    if not isinstance(row, dict):
        return SourceStatus('corrupt', 'source row is not a mapping', None, None, False)
    raw_gen = row.get('generation')
    gen = raw_gen if type(raw_gen) is int and raw_gen >= 1 else None
    continuity_lost = bool(row.get('continuity_lost'))
    if not (isinstance(execution_native, str) and execution_native):
        return SourceStatus('corrupt', 'execution native_session_id is missing or invalid', None, gen, continuity_lost)
    if gen is None:
        return SourceStatus('corrupt', 'source row generation is missing or invalid', None, None, continuity_lost)
    native = row.get('native_session_id')
    if native is not None and native != '' and native != execution_native:
        return SourceStatus('corrupt', 'source row native_session_id disagrees with execution', None, gen, continuity_lost)
    if 'offset' in row:
        raw_offset = row['offset']
        if type(raw_offset) is not int or raw_offset < 0:
            return SourceStatus('corrupt', 'source row offset must be a non-negative int', None, gen, continuity_lost)
    if 'last_step' in row:
        raw_last_step = row['last_step']
        if type(raw_last_step) is not int or raw_last_step < -1:
            return SourceStatus('corrupt', 'source row last_step must be an int >= -1', None, gen, continuity_lost)
    raw_path = row.get('path')
    has_path = raw_path is not None and raw_path != ''
    if has_path:
        if (not isinstance(raw_path, str) or '\x00' in raw_path
                or not Path(raw_path).is_absolute() or native != execution_native):
            return SourceStatus(
                'corrupt',
                'source row path is invalid or lacks matching native_session_id',
                None, gen, continuity_lost,
            )
    else:
        offset = row.get('offset', 0)
        last_step = row.get('last_step', -1)
        if offset > 0 or last_step >= 0:
            return SourceStatus(
                'corrupt',
                'pathless source row claims committed bytes or steps',
                None, gen, continuity_lost,
            )

    raw_reason = row.get('reason')
    reason_text = raw_reason if isinstance(raw_reason, str) and raw_reason else ''

    # Step 2: unavailable (checked BEFORE observed)
    if continuity_lost or row.get('prefix_ok') is False:
        reason = reason_text or (
            'native transcript continuity lost' if continuity_lost else 'native transcript prefix unavailable'
        )
        return SourceStatus('unavailable', reason, raw_path if has_path else None, gen, continuity_lost)

    # Step 3: observed
    if has_path and native == execution_native:
        return SourceStatus('observed', reason_text or 'observed', raw_path, gen, False)

    # Step 4: awaiting_hook
    if (not has_path and row.get('offset') == 0 and row.get('last_step') == -1
            and row.get('ok') is False and row.get('prefix_ok') is not False):
        return SourceStatus('awaiting_hook', reason_text or 'awaiting first hook', None, gen, False)

    # Step 5: corrupt (catch-all)
    return SourceStatus('corrupt', 'source row does not match any legal schema state', None, gen, False)


def capture_chain_for(sources, generation, target_offset, *, run_dir=None):
    """Return ordered ``[(capture_path, base, end), ...]`` covering ``[0, target_offset)``, or None on a gap."""
    if not target_offset:
        return []
    segments = []
    need = target_offset
    gen = generation
    seen = set()
    while need > 0:
        if type(gen) is not int or gen in seen:
            return None
        seen.add(gen)
        src = sources.get(gen)
        if not isinstance(src, dict):
            return None
        base = src.get('capture_base_offset', 0)
        if type(base) is not int or base < 0:
            base = 0
        src_off = src.get('offset', 0)
        if type(src_off) is not int or src_off < need:
            return None
        if need > base:
            capture = src.get('capture_path')
            if not capture and run_dir:
                capture = str(Path(run_dir).parent / f'generation-{gen}' / f'transcript-{gen}.bin')
            if not capture:
                return None
            segments.append((capture, base, need))
        if base == 0:
            need = 0
            break
        need = base
        gen = src.get('attached_from_generation')
    if need != 0:
        return None
    segments.reverse()
    return segments


def verify_full_prefix(path, expected_offset, *, expected_sha256=None, expected_tail_sha256=None,
                       expected_file_id=None, capture_segments=None):
    """Stream-verify ``[0, expected_offset)`` of ``path`` off the event loop (P2 H3.3, Q2 [ap:3F8T9W]).

    Checks file identity, size >= expected_offset, full SHA-256 (when known), tail SHA-256 (when known),
    and byte-for-byte equality against ``capture_segments`` whenever ``expected_sha256`` is absent past the
    64 KiB tail window. Returns freshly computed ``prefix_sha256`` and ``tail_sha256``.
    """
    p = Path(path)
    try:
        with p.open('rb') as handle:
            st = os.fstat(handle.fileno())
            current_id = [st.st_dev, st.st_ino]
            if expected_file_id is not None and current_id != expected_file_id:
                return {'ok': False, 'reason': 'replaced', 'continuity_lost': True,
                        'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
            if expected_offset <= 0:
                empty = digest(b'')
                return {'ok': True, 'reason': None, 'continuity_lost': False,
                        'file_identity': current_id, 'prefix_sha256': empty, 'tail_sha256': empty}
            if st.st_size < expected_offset:
                return {'ok': False, 'reason': 'truncated', 'continuity_lost': True,
                        'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
            verify_captures = expected_sha256 is None
            if verify_captures and not capture_segments:
                return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                        'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
            full_hasher = hashlib.sha256()
            tail_buf = bytearray()
            pos = 0
            if verify_captures:
                for cap_path, base, end in capture_segments:
                    if base != pos or end <= base:
                        return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                                'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
                    try:
                        with Path(cap_path).open('rb') as cap_handle:
                            remaining = end - base
                            while remaining > 0:
                                n = min(TAIL_WINDOW, remaining)
                                live_chunk = handle.read(n)
                                cap_chunk = cap_handle.read(n)
                                if len(live_chunk) != n or live_chunk != cap_chunk:
                                    return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                                            'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
                                full_hasher.update(live_chunk)
                                tail_buf.extend(live_chunk)
                                if len(tail_buf) > TAIL_WINDOW:
                                    del tail_buf[:-TAIL_WINDOW]
                                remaining -= n
                                pos += n
                    except OSError:
                        return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                                'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
                if pos != expected_offset:
                    return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                            'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
            else:
                remaining = expected_offset
                while remaining > 0:
                    n = min(TAIL_WINDOW, remaining)
                    live_chunk = handle.read(n)
                    if len(live_chunk) != n:
                        return {'ok': False, 'reason': 'truncated', 'continuity_lost': True,
                                'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
                    full_hasher.update(live_chunk)
                    tail_buf.extend(live_chunk)
                    if len(tail_buf) > TAIL_WINDOW:
                        del tail_buf[:-TAIL_WINDOW]
                    remaining -= n
                    pos += n
            after = os.fstat(handle.fileno())
            if (after.st_dev, after.st_ino) != (st.st_dev, st.st_ino):
                return {'ok': False, 'reason': 'replaced', 'continuity_lost': True,
                        'file_identity': [after.st_dev, after.st_ino],
                        'prefix_sha256': None, 'tail_sha256': None}
    except OSError as error:
        return {'ok': False, 'reason': 'oserror:' + type(error).__name__, 'error_type': type(error).__name__,
                'continuity_lost': bool(expected_offset > 0),
                'file_identity': None, 'prefix_sha256': None, 'tail_sha256': None}
    full_sha = full_hasher.hexdigest()
    tail_sha = digest(bytes(tail_buf))
    if expected_sha256 is not None and full_sha != expected_sha256:
        return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
    if expected_tail_sha256 is not None and tail_sha != expected_tail_sha256:
        return {'ok': False, 'reason': 'prefix_mismatch', 'continuity_lost': True,
                'file_identity': current_id, 'prefix_sha256': None, 'tail_sha256': None}
    return {'ok': True, 'reason': None, 'continuity_lost': False,
            'file_identity': current_id, 'prefix_sha256': full_sha, 'tail_sha256': tail_sha}


# --- Phase 4b: host proofs read the verified on-disk native transcript ---------

_RANGE_SNAPSHOTS = OrderedDict()  # source witnesses + actual file identity/size/mtime -> verified read
_RANGE_SNAPSHOTS_MAX = 4
_PREFIX_HASHERS = OrderedDict()  # path/identity/offset/prefix SHA -> resumable full-prefix SHA-256 state
_PREFIX_HASHERS_MAX = 8
_FILES_LOCK = threading.Lock()


def _file_identity(value):
    """A ``[dev, ino]`` source identity; a JSON text form from a typed codec is accepted too."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    if (isinstance(value, (list, tuple)) and len(value) == 2
            and all(type(item) is int for item in value)):
        return [value[0], value[1]]
    return None


def _forget_snapshots(path):
    """Drop every verified read of one path: a mismatch never reuses an earlier body."""
    path = str(path)
    with _FILES_LOCK:
        for key in [key for key in _RANGE_SNAPSHOTS if key[0] == path]:
            _RANGE_SNAPSHOTS.pop(key, None)


def _forget_prefix_states(path):
    """Drop the resumable prefix hashers of one path after a witnessed mismatch."""
    path = str(path)
    with _FILES_LOCK:
        for key in [key for key in _PREFIX_HASHERS if key[0] == path]:
            _PREFIX_HASHERS.pop(key, None)


def _prefix_state(path, identity, offset, prefix_sha256, size, mtime_ns):
    """The full-prefix hasher for exactly this verified file state, if one is held.

    A state is reusable only at a byte-for-byte unchanged file: same path, ``[dev, ino]``, committed
    offset, prefix SHA and the actual size and ``mtime_ns`` of the verified snapshot. Any append or
    rewrite therefore forces a fresh full-prefix proof before new bytes are extended onto it.
    """
    if identity is None or not isinstance(prefix_sha256, str):
        return None
    key = (str(path), identity[0], identity[1], offset, prefix_sha256, size, mtime_ns)
    with _FILES_LOCK:
        state = _PREFIX_HASHERS.get(key)
        if state is not None:
            _PREFIX_HASHERS.move_to_end(key)
    return state


def _remember_prefix_state(path, identity, offset, prefix_sha256, size, mtime_ns, state):
    key = (str(path), identity[0], identity[1], offset, prefix_sha256, size, mtime_ns)
    with _FILES_LOCK:
        _PREFIX_HASHERS[key] = state
        _PREFIX_HASHERS.move_to_end(key)
        while len(_PREFIX_HASHERS) > _PREFIX_HASHERS_MAX:
            _PREFIX_HASHERS.popitem(last=False)


def _attach_sources(store, sid, source, generation):
    """This generation and every attached prior generation, following the recorded attach chain."""
    sources = {generation: source}
    seen = {generation}
    prior = source.get('attached_from_generation')
    while type(prior) is int and prior not in seen:
        seen.add(prior)
        source_row = store.agy_get('source', sid, prior)
        if not isinstance(source_row, dict):
            break
        sources[prior] = source_row
        prior = source_row.get('attached_from_generation')
    return sources


def _verified_source_read(store, record, source, generation):
    """One complete-line verified read of a source's committed prefix, or None (fail closed).

    ``transcript_full.jsonl`` is read through the source's committed offset and accepted only when
    its file identity and its exact full-prefix and tail SHA-256 witnesses match. A legacy source
    without a prefix SHA is proved byte-for-byte against its retained capture chain first. A changed
    byte anywhere in the prefix therefore fails the read; no stored native body stands in for it.
    """
    path = source.get('path')
    offset = source.get('offset', 0)
    identity = _file_identity(source.get('file_identity'))
    prefix_sha256 = source.get('prefix_sha256')
    if not isinstance(prefix_sha256, str):
        prefix_sha256 = None
    tail_sha256 = source.get('tail_sha256')
    if not isinstance(tail_sha256, str):
        tail_sha256 = None
    if (not isinstance(path, str) or not path or not Path(path).is_absolute()
            or not positive_count(offset) or identity is None):
        return None
    if offset == 0:
        prefix_sha256 = prefix_sha256 or digest(b'')
    elif prefix_sha256 is None:
        segments = capture_chain_for(_attach_sources(store, record.get('host_uuid'), source, generation),
                                     generation, offset, run_dir=record.get('run_dir'))
        proved = verify_full_prefix(path, offset, expected_sha256=None,
                                    expected_tail_sha256=tail_sha256,
                                    expected_file_id=identity, capture_segments=segments)
        if not proved.get('ok') or not isinstance(proved.get('prefix_sha256'), str):
            _forget_snapshots(path)
            return None
        prefix_sha256 = proved['prefix_sha256']
    try:
        stat = os.stat(path)
    except OSError:
        _forget_snapshots(path)
        return None
    if [stat.st_dev, stat.st_ino] != identity or stat.st_size < offset:
        _forget_snapshots(path)
        return None
    key = (str(path), identity[0], identity[1], stat.st_size, stat.st_mtime_ns, offset,
           prefix_sha256, tail_sha256)
    with _FILES_LOCK:
        snapshot = _RANGE_SNAPSHOTS.get(key)
        if snapshot is not None:
            _RANGE_SNAPSHOTS.move_to_end(key)
            return snapshot
    try:
        snapshot = _agy_transcript.read_transcript(path, through=offset, strict=True, with_witness=True)
    except (OSError, ValueError, UnicodeError):
        _forget_snapshots(path)
        return None
    identity_now = snapshot.get('source_identity')
    computed_prefix, computed_tail = snapshot.get('prefix_sha256'), snapshot.get('tail_sha256')
    actual = snapshot.get('file_identity') or []
    if (identity_now != identity or computed_prefix != prefix_sha256
            or (tail_sha256 is not None and computed_tail != tail_sha256)
            or len(actual) != 3 or not all(type(item) is int for item in actual)):
        _forget_snapshots(path)
        return None
    key = (str(path), identity[0], identity[1], actual[1], actual[2], offset,
           prefix_sha256, tail_sha256)
    with _FILES_LOCK:
        _RANGE_SNAPSHOTS[key] = snapshot
        _RANGE_SNAPSHOTS.move_to_end(key)
        while len(_RANGE_SNAPSHOTS) > _RANGE_SNAPSHOTS_MAX:
            _RANGE_SNAPSHOTS.popitem(last=False)
    return snapshot


def _background_task_for(native_session_id, row):
    """Recognize only a task-matched native async start for this exact conversation and step."""
    if (row.get('type') != 'GENERIC' or row.get('source') != 'MODEL'
            or row.get('status') != 'RUNNING'):
        return None
    return _read_background_task(row, native_session_id + '/task-' + str(row['step_index']))


def _task_completion_for(row, native_session_id, step, cursor):
    """The optional typed task-completion fact on one committed SYSTEM_MESSAGE row."""
    if not (row.get('type') == 'SYSTEM_MESSAGE' and row.get('source') == 'SYSTEM'
            and row.get('status') == 'DONE'):
        return None
    matched = _read_any_task_completion(row, native_session_id)
    if matched is None:
        return None
    return {'task_id': matched['task_id'], 'outcome': matched['outcome'],
            'step_index': step, 'cursor': cursor}


def _entry_from_row(generation, native_session_id, row, position, end, line_sha, epoch, arrival):
    """The one entry shape shared by live observation and verified on-disk range reads."""
    step = row['step_index']
    kind, origin, status = row['type'], row['source'], row['status']
    cursor = f'{generation}:{position}:{end}:{line_sha}'
    normalized = {'cursor': cursor, 'step_index': step, 'type': kind, 'source': origin,
                  'status': status, 'content_texts': content_texts(row.get('content')),
                  'model': row.get('model'),
                  'tool_names': [call['name'] for call in row['tool_calls']
                                 if isinstance(call, dict) and isinstance(call.get('name'), str)]
                                if isinstance(row.get('tool_calls'), list) else None}
    receipt_ids = _row_receipt_ids(row)
    if receipt_ids:
        normalized['receipt_ids'] = receipt_ids
    payload_texts = _row_payload_texts(row)
    if payload_texts is not None:
        normalized['payload_texts'] = payload_texts
    entry = {'generation': generation, 'native_session_id': native_session_id,
             'context_epoch': epoch, 'normalized': normalized,
             'status': status, 'created_at': row.get('created_at'),
             'arrival_at': arrival, 'offset': position, 'end': end,
             'input_tokens': row.get('input_tokens'),
             'cache_read_tokens': row.get('cache_read_tokens'),
             'output_tokens': row.get('output_tokens')}
    completion = _task_completion_for(row, native_session_id, step, cursor)
    if completion is not None:
        entry['task_completion'] = completion
    return entry, cursor


def _settlement_from_units(native_session_id, generation, row, units):
    """Seal one RUNNING async start from contiguous following complete rows; proof, never settlement."""
    task = _background_task_for(native_session_id, row)
    if task is None:
        return None
    step, async_prefix = row['step_index'], True
    for position, end, line_sha, candidate in units:
        if (not isinstance(candidate, dict) or type(candidate.get('step_index')) is not int or
                candidate['step_index'] != step + 1 or
                not isinstance(candidate.get('type'), str) or
                not isinstance(candidate.get('source'), str) or
                (not isinstance(candidate.get('status'), str) or
                 candidate.get('status') not in KNOWN_STEP_STATUSES) or
                any(candidate.get(key) is True for key in
                    ('truncated', 'content_truncated', 'is_truncated', 'partial'))):
            return None
        if (candidate['type'] == 'SYSTEM_MESSAGE' and candidate['source'] == 'SYSTEM' and
                candidate['status'] == 'DONE'):
            outcome = _read_task_completion(candidate, task)
            if outcome is not None:
                return {'kind': 'matching task completion', 'task_id': task,
                        'step_index': candidate['step_index'],
                        'cursor': f'{generation}:{position}:{end}:{line_sha}',
                        'outcome': outcome}
        if candidate['status'] == 'RUNNING':
            async_prefix = async_prefix and _background_task_for(native_session_id, candidate) is not None
        elif async_prefix:
            return {'kind': 'native async start', 'task_id': task,
                    'step_index': candidate['step_index'],
                    'cursor': f'{generation}:{position}:{end}:{line_sha}'}
        step = candidate['step_index']
    return None


def _generation_rows(store, record, source, generation, native_session_id, *,
                     start_step=None, end_step=None, attach_prior_last_step=None):
    """Verified entries of one generation's own committed bytes, or None when its source is unverifiable."""
    offset = source.get('offset', 0)
    base = source.get('capture_base_offset', 0)
    if not positive_count(base) or base > offset:
        base = 0
    if not positive_count(offset) or offset <= base:
        return []
    snapshot = _verified_source_read(store, record, source, generation)
    if snapshot is None:
        return None
    units = [(position, end, snapshot['line_sha256'].get(position), row)
             for position, end, row in snapshot['entries']]
    checkpoints = sum(1 for _position, _end, _line_sha, row in units
                      if isinstance(row, dict) and row.get('type') == 'CHECKPOINT'
                      and row.get('status') == 'DONE')
    end_epoch = source.get('context_epoch')
    if type(end_epoch) is not int:
        end_epoch = checkpoints
    epoch = end_epoch - checkpoints
    if epoch < 0:
        return None
    entries, seen = [], set()
    for index, (position, end, line_sha, row) in enumerate(units):
        if (not isinstance(row, dict) or type(row.get('step_index')) is not int
                or not isinstance(row.get('type'), str) or not isinstance(row.get('source'), str)
                or not isinstance(line_sha, str)):
            return None
        if row['type'] == 'CHECKPOINT' and row.get('status') == 'DONE':
            epoch += 1
        if position < base or position >= offset:
            continue
        step = row['step_index']
        if step in seen:
            return None  # a committed prefix never repeats a step identity
        seen.add(step)
        if start_step is not None and step < start_step:
            continue
        if end_step is not None and step > end_step:
            continue
        if attach_prior_last_step is not None and step > attach_prior_last_step:
            continue
        entry, _cursor = _entry_from_row(generation, native_session_id, row, position, end,
                                         line_sha, epoch, source.get('observed_at'))
        if row.get('status') == 'RUNNING':
            settlement = _settlement_from_units(native_session_id, generation, row, units[index + 1:])
            if settlement is not None:
                entry['background_settlement'] = settlement
        entries.append(entry)
    return entries


# @beacon[
#   id=opc-neon-host@native_entries_range,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=Read one generation's committed native entries from transcript_full.jsonl at the selected source row's exact identity, offset, full-prefix and tail witnesses (retained captures proving a legacy prefix-SHA-less source), preserving cursors, epochs, receipt/payload and background-settlement facts plus attached prior-generation history; any mismatch answers nothing and never falls back to stored native bodies.,
# ]
def native_entries_range(store, record, *, start_step=None, end_step=None,
                         include_prior_generations=False, attach_prior_last_step=None):
    """Read a generation's committed native entries from its verified on-disk transcript.

    Every returned entry is decoded from ``transcript_full.jsonl`` through the selected generation's
    source row: the committed offset, the file's ``[dev, ino]`` identity and its exact full-prefix
    and tail SHA-256 must all match (a retained capture chain proves a legacy source with no prefix
    SHA). A changed prefix outside the 64 KiB tail therefore fails closed with an empty answer; no
    stored native body is substituted. Entry and normalized-row shapes, the exact
    ``generation:offset:end:line_sha`` cursor, optional receipt/payload and background-task fields,
    attached prior-generation semantics and the step range filters are preserved. Observation
    history values (``arrival_at``) come from the committing source row, not from stored bodies.
    """
    if not isinstance(record, dict):
        return []
    sid, generation = record.get('host_uuid'), record.get('generation')
    native_session_id = record.get('native_session_id')
    if (not isinstance(sid, str) or not sid or type(generation) is not int
            or not isinstance(native_session_id, str) or not native_session_id):
        return []
    source = store.agy_get('source', sid, generation)
    if not isinstance(source, dict):
        return []
    source_native = source.get('native_session_id')
    if isinstance(source_native, str) and source_native and source_native != native_session_id:
        return []
    chain = [(generation, source)]
    if include_prior_generations:
        attached = _attach_sources(store, sid, source, generation)
        chain = [(gen, attached[gen]) for gen in sorted(attached, reverse=True)]
    entries = []
    for gen, source_row in chain:
        if gen != generation:
            prior_native = source_row.get('native_session_id')
            if isinstance(prior_native, str) and prior_native and prior_native != native_session_id:
                continue
        rows = _generation_rows(
            store, record, source_row, gen, native_session_id,
            start_step=start_step, end_step=end_step,
            attach_prior_last_step=(attach_prior_last_step if gen != generation else None))
        if rows is None:
            if gen == generation:
                return []
            continue
        entries.extend(rows)
    entries.sort(key=lambda entry: (entry['generation'], entry['normalized']['step_index'],
                                    entry['normalized']['cursor']))
    winners = {}
    for entry in entries:
        winners.setdefault(entry['normalized']['step_index'], entry)
    return [winners[step] for step in sorted(winners)]


def native_rows_range(store, record, *, start_step=None, end_step=None, include_prior_generations=False,
                      attach_prior_last_step=None):
    """Normalized rows for ``record`` in ``[start_step, end_step]`` via the verified on-disk range."""
    return [entry['normalized'] for entry in native_entries_range(
        store, record, start_step=start_step, end_step=end_step,
        include_prior_generations=include_prior_generations,
        attach_prior_last_step=attach_prior_last_step)]


# @beacon[
#   id=opc-neon-host@invocation_scalar,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=Project one completed native model invocation to the small durable scalar cache kept on its source row: invocation metadata, token scalars and normalized cursor/step/type/source/status/model only, with empty content_texts and no tool names or arguments.,
# ]
def invocation_scalar(entry):
    """The one durable scalar projection of a completed native model invocation.

    Phase 4b stores the returned dict on the generation's source row and Phase 4c's typed codec
    writes it to ``agy_sources.last_model_invocation_json``; :func:`latest_model_invocation` reads
    it back without a file or body scan. Keep only invocation metadata, token scalars and normalized
    cursor/step/type/source/status/model: content texts are empty and no tool names or arguments are
    kept.
    """
    normalized = entry.get('normalized') if isinstance(entry.get('normalized'), dict) else {}
    return {
        'generation': entry.get('generation'),
        'native_session_id': entry.get('native_session_id'),
        'context_epoch': entry.get('context_epoch'),
        'status': entry.get('status'),
        'created_at': entry.get('created_at'),
        'arrival_at': entry.get('arrival_at'),
        'offset': entry.get('offset'),
        'end': entry.get('end'),
        'input_tokens': entry.get('input_tokens'),
        'cache_read_tokens': entry.get('cache_read_tokens'),
        'output_tokens': entry.get('output_tokens'),
        'normalized': {
            'cursor': normalized.get('cursor'),
            'step_index': normalized.get('step_index'),
            'type': normalized.get('type'),
            'source': normalized.get('source'),
            'status': normalized.get('status'),
            'model': normalized.get('model'),
            'content_texts': [],
        },
    }


# @beacon[
#   id=opc-neon-host@latest_model_invocation,
#   slice_labels=opc-neon-host,opc-host-store,
#   kind=ast,
#   comment=O(1) read of the durable scalar last-model-invocation cache on the generation's selected source row; never scans transcript bodies, files or native rows and answers None when the cache is absent or invalid.,
# ]
def latest_model_invocation(store, sid, generation, *, native_session_id=None):
    """The newest completed model invocation from its source row's scalar cache, never a scan."""
    source = store.agy_get('source', sid, generation)
    if not isinstance(source, dict):
        return None
    cached = source.get('last_model_invocation_json')
    if isinstance(cached, str):
        try:
            cached = json.loads(cached)
        except ValueError:
            return None
    if not isinstance(cached, dict):
        return None
    normalized = cached.get('normalized')
    if not (isinstance(normalized, dict) and type(normalized.get('step_index')) is int
            and isinstance(normalized.get('cursor'), str)
            and normalized.get('type') == 'PLANNER_RESPONSE'
            and normalized.get('source') == 'MODEL' and cached.get('status') == 'DONE'):
        return None
    if cached.get('generation') != generation:
        return None
    if native_session_id is not None and cached.get('native_session_id') not in (None, native_session_id):
        return None
    cached['normalized'] = {**normalized, 'content_texts': []}
    return cached


class _TranscriptFailure(ValueError):
    """Typed transcript observation failure carrying continuity and step-gap facts."""
    def __init__(self, message, *, continuity_lost=False, step_gap=False):
        super().__init__(message)
        self.continuity_lost = continuity_lost
        self.step_gap = step_gap


_BG_TASK_KEYS = ('background_task_id', 'backgroundTaskId', 'task_id', 'taskId')
_BG_TASK_DICT_KEYS = ('background_task', 'backgroundTask', 'task')
_TASK_COMPLETION_DICT_KEYS = ('task_completion', 'taskCompletion', 'task')
_TASK_OUTCOME_KEYS = ('outcome', 'task_outcome', 'taskOutcome', 'task_status', 'taskStatus')
_TASK_OUTCOMES = {
    'finished': 'finished',
    'completed': 'finished',
    'done': 'finished',
    'canceled': 'was canceled',
    'cancelled': 'was canceled',
    'was canceled': 'was canceled',
    'was cancelled': 'was canceled',
}
_SYSTEM_MESSAGE_HEADER = (
    'The following is a <SYSTEM_MESSAGE> not actually sent by the user. '
    'It is provided by the system as important information to pay attention to.\n\n'
    '<SYSTEM_MESSAGE>\n')
_RECEIPT_ID_KEYS = (
    'message_uuid', 'messageUuid',
    'rpc_id', 'rpcId',
    'request_id', 'requestId',
    'input_id', 'inputId',
    'prompt_id', 'promptId',
    'receipt_id', 'receiptId',
)


def _read_background_task(row, expected_task):
    """Typed-first async-start task id reader with one flagged text fallback for agy 1.5.25."""
    has_typed = False
    typed_id = None
    for key in _BG_TASK_KEYS:
        if key in row:
            has_typed = True
            if isinstance(row[key], str) and row[key]:
                typed_id = row[key]
                break
    if not has_typed:
        for key in _BG_TASK_DICT_KEYS:
            if key in row:
                has_typed = True
                value = row[key]
                if isinstance(value, dict):
                    for subkey in ('id', 'task_id', 'taskId'):
                        if isinstance(value.get(subkey), str) and value[subkey]:
                            typed_id = value[subkey]
                            break
                elif isinstance(value, str) and value:
                    typed_id = value
                break
    if has_typed:
        return expected_task if typed_id == expected_task else None
    # Flagged external-runtime fallback: native agy 1.5.25 emits no typed task marker on GENERIC RUNNING rows.
    content = row.get('content')
    if isinstance(content, str) and re.match(
            r'\ACreated At: [^\r\n]+\nTool is running as a background task with task id: ' +
            re.escape(expected_task) + r'(?:\n|\Z)', content):
        return expected_task
    return None


def _read_any_task_completion(candidate, native_session_id=None):
    """Typed-first task completion reader with one flagged SYSTEM_MESSAGE fallback for agy 1.5.25.

    Returns ``{'task_id': str, 'outcome': 'finished' | 'was canceled'}`` or ``None``.
    """
    has_typed = False
    task_id = None
    sender = None
    outcome = None
    for key in ('task_id', 'taskId'):
        if key in candidate:
            has_typed = True
            if isinstance(candidate[key], str) and candidate[key]:
                task_id = candidate[key]
    if 'sender' in candidate:
        has_typed = True
        if isinstance(candidate['sender'], str) and candidate['sender']:
            sender = candidate['sender']
    for key in _TASK_OUTCOME_KEYS:
        if key in candidate:
            has_typed = True
            if isinstance(candidate[key], str):
                outcome = _TASK_OUTCOMES.get(candidate[key].strip().lower())
    for key in _TASK_COMPLETION_DICT_KEYS:
        if key in candidate:
            has_typed = True
            value = candidate[key]
            if isinstance(value, dict):
                if task_id is None:
                    for subkey in ('id', 'task_id', 'taskId'):
                        if isinstance(value.get(subkey), str) and value[subkey]:
                            task_id = value[subkey]
                            break
                if sender is None and isinstance(value.get('sender'), str) and value['sender']:
                    sender = value['sender']
                if outcome is None:
                    for subkey in ('outcome', 'status', 'task_outcome', 'taskOutcome'):
                        if isinstance(value.get(subkey), str):
                            outcome = _TASK_OUTCOMES.get(value[subkey].strip().lower())
                            if outcome is not None:
                                break
    if has_typed:
        matched_id = task_id if task_id is not None else sender
        if not matched_id or outcome is None:
            return None
        if task_id is not None and sender is not None and sender != task_id:
            return None
        if native_session_id and not matched_id.startswith(native_session_id + '/task-'):
            return None
        return {'task_id': matched_id, 'outcome': outcome}
    # Flagged external-runtime fallback: native agy 1.5.25 emits no typed task_id/outcome fields on SYSTEM_MESSAGE rows.
    text = candidate.get('content')
    if not isinstance(text, str) or not text.endswith('\n</SYSTEM_MESSAGE>'):
        return None
    if not isinstance(native_session_id, str) or not native_session_id:
        return None
    tid_pat = re.escape(native_session_id) + r'/task-\d+'
    pattern = (re.escape(_SYSTEM_MESSAGE_HEADER) + r'\[Message\] timestamp=\S+ sender=(?P<tid>' + tid_pat +
               r') priority=MESSAGE_PRIORITY_(?:HIGH|LOW) content=Task id "(?P=tid)" '
               r'(?P<outcome>finished|was canceled) with result:\n')
    match = re.match(pattern, text)
    if not match:
        return None
    return {'task_id': match['tid'], 'outcome': match['outcome']}


def _read_task_completion(candidate, expected_task):
    """Typed-first task completion outcome reader with one flagged SYSTEM_MESSAGE fallback for agy 1.5.25."""
    native_id = (expected_task.rsplit('/task-', 1)[0]
                 if isinstance(expected_task, str) and '/task-' in expected_task else None)
    matched = _read_any_task_completion(candidate, native_id)
    if matched is None or matched['task_id'] != expected_task:
        return None
    return matched['outcome']


def _row_receipt_ids(row):
    """Extract optional additive typed receipt/echo identifiers from a native transcript row."""
    ids = []
    for container in (row, row.get('echo'), row.get('receipt')):
        if not isinstance(container, dict):
            continue
        for key in _RECEIPT_ID_KEYS:
            value = container.get(key)
            if isinstance(value, str) and value and value not in ids:
                ids.append(value)
    return ids


def _row_payload_texts(row):
    """Extract optional additive typed unwrapped payload texts from a native transcript row."""
    typed = row.get('payload_texts')
    if isinstance(typed, list) and all(isinstance(item, str) for item in typed):
        return list(typed)
    for key in ('user_request', 'userRequest'):
        value = row.get(key)
        if isinstance(value, str):
            return [value]
    return None


# @beacon[
#   id=opc@AgyTranscript,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Retain exact native bytes for every known terminal status (DONE, CANCELED, ERROR, INVALID) across all five step types, parallel tool batches flushed in completion order, and positively sealed async starts; pass typed continuity_lost and step-gap facts to unavailable without matching reason text, register an out-of-inventory status once as observation_blocked while keeping the committed prefix intact, preserve optional typed row receipt/payload fields, keep strict prefix hashes, and qualify only completed model usage without settling background work.,
# ]
class Transcript:
    """One source identity and committed prefix per frontend generation.

    A mutable row or partial tail stays beyond the committed frontier. A native
    background RUNNING row can instead be a permanent async start record: only
    its exact task's system completion or native async marker with later
    contiguous complete progress can settle it here, without changing the
    recorded status or claiming native turn/task/wake settlement. A known
    terminal status (DONE, CANCELED, ERROR, INVALID) is admitted for every row
    type: CANCELED is a tool call cut by a close mid-call, and a failed row is
    evidence, never successful model usage or a turn error. A status outside
    the inventory is unavailable evidence registered once as
    ``observation_blocked``; its committed prefix is preserved and the marker
    heals on the next clean commit.
    Replacement, changed prefixes and malformed records are unavailable facts;
    they are never silently treated as a new empty trajectory.
    """
    def __init__(self, store, record):
        self.store, self.record = store, record
        self.sid, self.generation = record['host_uuid'], record['generation']
        # None on every read-only view (the observer's shadow, a context report): a live Native wires the host's
        # register in its own __init__, and only there does an unknown step reach it (P5 §5.2 site 10).
        self.native_register = None

    def source(self):
        return self.store.agy_get('source', self.sid, self.generation) or {
            'ok': False, 'reason': 'no hook-supplied native transcript has been observed',
            'generation': self.generation, 'offset': 0, 'prefix_sha256': digest(b''),
            'tail_sha256': digest(b''), 'last_step': -1,
            'native_session_id': self.record.get('native_session_id')}

    def _source_chain(self, source):
        """The stored attach chain for capture verification, current generation first."""
        sources = {self.generation: source}
        seen = {self.generation}
        prior = source.get('attached_from_generation')
        while type(prior) is int and prior not in seen:
            seen.add(prior)
            row = self.store.agy_get('source', self.sid, prior)
            if not isinstance(row, dict):
                break
            sources[prior] = row
            prior = row.get('attached_from_generation')
        return sources

    def _initial_last_step(self, source):
        last = source.get('last_step')
        if type(last) is int:
            return last
        if source.get('offset', 0) > 0:
            old = self.rows()
            return old[-1]['step_index'] if old else -1
        return -1

    def unavailable(self, reason, source=None, *, continuity_lost=False,
                    committed_prefix_intact=False, committed_last_step=None, unrecognized_step=None):
        stored = source or self.source()
        current = dict(stored, ok=False, pending=False, prefix_ok=False, reason=reason)
        if continuity_lost:
            current['continuity_lost'] = True
        if committed_prefix_intact and type(committed_last_step) is int:
            current['committed_prefix_intact'] = True
            current['committed_last_step'] = committed_last_step
        else:
            current.pop('committed_prefix_intact', None)
            current.pop('committed_last_step', None)
        if isinstance(unrecognized_step, dict):
            current['unrecognized_step'] = dict(unrecognized_step)
        else:
            current.pop('unrecognized_step', None)
        if _continuity(current) != _continuity(stored):
            current['reconciled'] = False  # a changed continuity is unfinished until reconcile_owned completes
        self.store.agy_put('source', self.sid, current, self.generation)
        return current

    def rows(self, *, start_step=None, end_step=None):
        """Normalized rows of this generation (and attached prior history, if any) from verified disk bytes."""
        source = self.store.agy_get('source', self.sid, self.generation) or {}
        attached = type(source.get('attached_from_generation')) is int
        attach_step = source.get('attached_prior_last_step') if type(source.get('attached_prior_last_step')) is int else None
        return native_rows_range(
            self.store, self.record, start_step=start_step, end_step=end_step,
            include_prior_generations=attached, attach_prior_last_step=attach_step)

    def background_task(self, row):
        """Recognize only a task-matched native async start for this exact conversation and step."""
        return _background_task_for(self.record['native_session_id'], row)

    # @beacon[
    #   id=opc@agy_background_settlement,
    #   slice_labels=opc-claude-seats,opc-seat-lifecycle,opc-neon-host,
    #   kind=ast,
    #   comment=Seal task-matched native async start bytes through contiguous transcript lookahead, one pure settlement fold shared by live observation and verified on-disk range reads; task completion extraction feeds background reconciliation, with typed fields preferred and explicit native text fallbacks where fields are absent.,
    # ]
    def background_settlement(self, row, lines, position):
        """Prove immutable async start bytes, not background work settlement.

        Lookahead supplies evidence, never rows across a mutable gap. Every
        intervening record must have contiguous identity and complete framing.
        The main observe loop still owns admission, exact capture and hashing.
        The native async marker plus later complete progress seals the start;
        neither is proof that the background task itself finished.
        """
        def units():
            at = position
            for line in lines:
                end = at + len(line)
                try:
                    candidate = json.loads(line.decode('utf-8'))
                except (UnicodeError, ValueError):
                    return
                yield at, end, digest(line), candidate
                at = end

        return _settlement_from_units(self.record['native_session_id'], self.generation, row, units())

    # @beacon[
    #   id=opc-neon-host@Transcript.observe,
    #   slice_labels=opc-neon-host,
    #   kind=ast,
    #   comment=Verify committed native identity, full-prefix and tail witnesses, retain exact suffix bytes and append only body-free byte facts beside typed source and execution controls; preserve scalar invocation caching, observer page bounds, writer clocks and unknown-status healing without writing a native-body row.,
    # ]
    def observe(self, payload, *, arrival=None, max_rows=None, max_bytes=None):
        """Commit the exact settled suffix and typed tool names; seal async starts without settling their work.

        ``max_rows`` and ``max_bytes`` bound one page for the observer ([ap:NQ6Z23] §5.6): a page always takes at least
        one unit (an ordinary row or a whole parallel batch), never splits a batch, and what is left stays pending
        with the reason ``more to observe``. A boundary passes neither and observes everything, as before."""
        source = self.source()
        self.last_stat = None
        last_step = self._initial_last_step(source)
        self._last_observed_entries = []
        self._last_observed_before_step = last_step
        if source.get('continuity_lost'):
            return source  # No automatic new parse origin after a lost native trajectory.
        arrival = time.time() if arrival is None else arrival
        native = self.record.get('native_session_id')
        if payload.get('conversationId') != native or not native:
            return self.unavailable('hook transcript belongs to another native conversation', source)
        value, root_value = payload.get('transcriptPath'), payload.get('artifactDirectoryPath')
        if not isinstance(value, str) or not isinstance(root_value, str):
            return self.unavailable('native hook did not supply its transcript and artifact references', source)
        path, root = Path(value), Path(root_value)
        if (not path.is_absolute() or not root.is_absolute() or root.name != native or
                not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()):
            return self.unavailable('native transcript reference does not match this supplied artifact root', source)
        # The regular native transcript is explicitly cropped. It cannot attest
        # full SDK input. Consume the actual full reference, never guess a sibling.
        if path.name != 'transcript_full.jsonl':
            return self.unavailable('hook transcript reference is not the complete native representation', source)
        offset = source.get('offset', 0)
        if not positive_count(offset):
            return self.unavailable('native transcript source offset is invalid', source, continuity_lost=True)
        tail_start = max(0, offset - TAIL_WINDOW)
        expected_prefix = source.get('prefix_sha256') if isinstance(source.get('prefix_sha256'), str) else None
        expected_tail = source.get('tail_sha256') if isinstance(source.get('tail_sha256'), str) else None
        raw_identity = source.get('file_identity')
        expected_identity = _file_identity(raw_identity)
        if raw_identity is not None and expected_identity is None:
            return self.unavailable('native transcript file was replaced', source, continuity_lost=True)
        # Reuse a verified full-prefix hasher only while the file is byte-for-byte unchanged: the
        # source witnesses alone cannot detect a same-length rewrite outside the tail. Any size or
        # mtime change re-reads and proves the whole committed prefix before extending it.
        state_hint = expected_tail is not None and expected_prefix is not None
        prefix_state = None
        try:
            with path.open('rb') as file:
                stat = os.fstat(file.fileno())
                identity = [stat.st_dev, stat.st_ino]
                file_size = stat.st_size
                if state_hint:
                    prefix_state = _prefix_state(path, expected_identity, offset, expected_prefix,
                                                 stat.st_size, stat.st_mtime_ns)
                read_start = 0 if prefix_state is None else tail_start
                if read_start > 0 and file_size >= read_start:
                    file.seek(read_start)
                chunk = file.read() if file_size >= read_start else b''
                after_stat = os.fstat(file.fileno())
            actual_size = read_start + len(chunk) if file_size >= read_start else file_size
            # The observer's baseline for this transcript: what this observation read ([ap:NQ6Z23] §5.6, trigger).
            self.last_stat = [after_stat.st_dev, after_stat.st_ino, actual_size, after_stat.st_mtime_ns]
            if (source.get('path') not in (None, str(path))
                    or (expected_identity is not None and expected_identity != identity)):
                return self.unavailable('native transcript file was replaced', source, continuity_lost=True)
            if actual_size < offset:
                _forget_prefix_states(path)
                return self.unavailable('native transcript prefix continuity was lost', source, continuity_lost=True)
            if prefix_state is not None:
                tail_len = offset - tail_start
                tail = chunk[:tail_len]
                tail_raw = chunk[tail_len:]
                if offset > 0 and digest(tail) != expected_tail:
                    _forget_prefix_states(path)
                    return self.unavailable('native transcript prefix continuity was lost', source, continuity_lost=True)
                hasher = prefix_state.copy()
            else:
                prefix_bytes = chunk[:offset]
                tail = prefix_bytes[-TAIL_WINDOW:] if offset else b''
                tail_raw = chunk[offset:]
                if offset > 0:
                    if expected_tail is not None and digest(tail) != expected_tail:
                        _forget_prefix_states(path)
                        return self.unavailable('native transcript prefix continuity was lost', source, continuity_lost=True)
                    if expected_prefix is not None:
                        if digest(prefix_bytes) != expected_prefix:
                            _forget_prefix_states(path)
                            return self.unavailable('native transcript prefix continuity was lost', source, continuity_lost=True)
                    else:
                        proved = verify_full_prefix(
                            path, offset, expected_sha256=None, expected_tail_sha256=expected_tail,
                            expected_file_id=expected_identity if expected_identity is not None else identity,
                            capture_segments=capture_chain_for(
                                self._source_chain(source), self.generation, offset,
                                run_dir=self.record.get('run_dir')))
                        if not proved.get('ok'):
                            _forget_prefix_states(path)
                            reason = str(proved.get('reason') or '')
                            if reason == 'replaced':
                                message = 'native transcript file was replaced'
                            elif reason.startswith('oserror:'):
                                message = 'native transcript unavailable: ' + str(proved.get('error_type'))
                            else:
                                message = 'native transcript prefix continuity was lost'
                            return self.unavailable(message, source, continuity_lost=True)
                hasher = hashlib.sha256()
                hasher.update(prefix_bytes)
            if (after_stat.st_dev, after_stat.st_ino) != (stat.st_dev, stat.st_ino):
                return self.unavailable('native transcript source changed during observation', source)
        except OSError as error:
            return self.unavailable('native transcript unavailable: ' + type(error).__name__, source)
        last_newline = tail_raw.rfind(b'\n')
        suffix = tail_raw[:last_newline + 1] if last_newline >= 0 else b''
        parsed, position, pending_reason = [], offset, None
        committed_last_step = last_step
        epoch = self.record.get('context_epoch', 0)

        def build_entry(row, line, row_pos, row_end, current_epoch, settlement=None):
            step = row['step_index']
            kind, origin, status = row['type'], row['source'], row['status']
            register = self.native_register
            if register is not None:
                if kind is not None and not (isinstance(kind, str) and kind in KNOWN_STEP_TYPES):
                    register.observe('antigravity', 'step_type', kind, effect='recorded',
                                     session=self.record.get('id'), version=self.record.get('binary_version'))
                if status is not None and not (isinstance(status, str) and status in KNOWN_STEP_STATUSES):
                    register.observe('antigravity', 'step_status', status, effect='recorded',
                                     session=self.record.get('id'), version=self.record.get('binary_version'))
            if kind == 'CHECKPOINT' and status == 'DONE':
                current_epoch += 1
            entry, cursor = _entry_from_row(self.generation, native, row, row_pos, row_end,
                                            digest(line), current_epoch, arrival)
            if settlement is not None:
                entry['background_settlement'] = settlement
            if kind == 'PLANNER_RESPONSE' and origin == 'MODEL' and status == 'DONE' and self.record.get('choices', {}).get('verified'):
                expected = self.record['choices'].get('native_model_id')
                if expected and row.get('model') != expected:
                    self.record['native_model_mismatch'] = {
                        'expected': expected, 'actual': row.get('model'), 'cursor': cursor,
                        'reason': 'native invocation model differs from this generation applied readback'}
                else:
                    self.record.pop('native_model_mismatch', None)
            return entry, current_epoch

        def _handle_unrecognized(bad_step, bad_kind, bad_status):
            """One out-of-inventory status: durable evidence on the live path, never a fabricated DONE."""
            if self.native_register is not None:
                self.native_register.observe('antigravity', 'step_status', bad_status,
                                             effect='observation_blocked',
                                             session=self.record.get('execution_id') or self.record.get('id'),
                                             version=self.record.get('binary_version'))
            return self.unavailable(
                f'native record has an unrecognized completion status: {bad_status}', source,
                continuity_lost=False, committed_prefix_intact=True, committed_last_step=committed_last_step,
                unrecognized_step={'step_index': bad_step, 'type': bad_kind, 'status': bad_status})

        def page_full(rows, unit_end):
            """True when a page already holds a unit and this next unit would pass its bound."""
            return bool(parsed) and (max_rows is not None and len(parsed) + rows > max_rows or
                                     max_bytes is not None and unit_end - offset > max_bytes)

        try:
            lines = suffix.splitlines(keepends=True)
            index = 0
            while index < len(lines):
                line = lines[index]
                next_position = position + len(line)
                row = json.loads(line.decode('utf-8'))
                if not isinstance(row, dict) or type(row.get('step_index')) is not int:
                    raise ValueError('native record lacks an integer step identity')
                step = row['step_index']
                kind, origin = row.get('type'), row.get('source')
                if not isinstance(kind, str) or not isinstance(origin, str):
                    raise ValueError('native record lacks type or source provenance')
                if step <= last_step:
                    raise _TranscriptFailure('native complete records repeat or reorder a step', continuity_lost=True)
                if step != last_step + 1:
                    if kind != 'GENERIC':
                        raise _TranscriptFailure('native complete prefix has a step gap',
                                                 continuity_lost=True, step_gap=True)
                    # Parallel tool batches flush completed GENERIC steps in completion order
                    # (e.g. an immediate INVALID schema rejection before a sibling tool finishes).
                    # Accept a complete, duplicate-free permutation of [last_step+1..last_step+k];
                    # pause pending if still mid-batch at EOF; fail on a true gap before non-GENERIC.
                    batch, seen_steps = [], set()
                    scan_idx, scan_pos = index, position
                    batch_complete, batch_pending = False, None
                    while scan_idx < len(lines):
                        scan_line = lines[scan_idx]
                        scan_end = scan_pos + len(scan_line)
                        cand = json.loads(scan_line.decode('utf-8'))
                        if not isinstance(cand, dict) or type(cand.get('step_index')) is not int:
                            raise ValueError('native record lacks an integer step identity')
                        cand_kind, cand_origin = cand.get('type'), cand.get('source')
                        if not isinstance(cand_kind, str) or not isinstance(cand_origin, str):
                            raise ValueError('native record lacks type or source provenance')
                        if cand_kind != 'GENERIC':
                            raise _TranscriptFailure('native complete prefix has a step gap',
                                                     continuity_lost=True, step_gap=True)
                        cand_step = cand['step_index']
                        if cand_step <= last_step or cand_step in seen_steps:
                            raise _TranscriptFailure('native complete records repeat or reorder a step',
                                                     continuity_lost=True)
                        if any(cand.get(key) is True for key in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                            raise ValueError('native record explicitly marks incomplete or cropped content')
                        cand_status = cand.get('status')
                        if cand_status == 'RUNNING':
                            batch_pending = 'native parallel step pending: RUNNING at step ' + str(cand_step)
                            break
                        if not (isinstance(cand_status, str) and cand_status in KNOWN_TERMINAL_STATUSES):
                            return _handle_unrecognized(cand_step, cand_kind, cand_status)
                        seen_steps.add(cand_step)
                        batch.append((cand, scan_line, scan_pos, scan_end))
                        scan_pos, scan_idx = scan_end, scan_idx + 1
                        if seen_steps == set(range(last_step + 1, last_step + 1 + len(batch))):
                            batch_complete = True
                            break
                    if batch_pending is not None:
                        pending_reason = batch_pending
                        break
                    if not batch_complete:
                        pending_reason = 'native parallel step pending before step ' + str(step)
                        break
                    if page_full(len(batch), scan_pos):
                        pending_reason = MORE_TO_OBSERVE  # the whole batch is the next page's first unit
                        break
                    for row_cand, row_line, row_pos, row_end in sorted(batch, key=lambda item: item[0]['step_index']):
                        entry, epoch = build_entry(row_cand, row_line, row_pos, row_end, epoch)
                        parsed.append(entry)
                    last_step += len(batch)
                    position = scan_pos
                    index = scan_idx
                    continue
                if page_full(1, next_position):
                    pending_reason = MORE_TO_OBSERVE
                    break
                status = row.get('status')
                settlement = None
                if status == 'RUNNING':
                    settlement = self.background_settlement(row, lines[index + 1:], next_position)
                    if settlement is None:
                        pending_reason = 'native record is pending: RUNNING at step ' + str(step)
                        break  # Later ordinary rows cannot bridge a mutable gap.
                elif not (isinstance(status, str) and status in KNOWN_TERMINAL_STATUSES):
                    return _handle_unrecognized(step, kind, status)
                if any(row.get(key) is True for key in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                    raise ValueError('native record explicitly marks incomplete or cropped content')
                entry, epoch = build_entry(row, line, position, next_position, epoch, settlement=settlement)
                parsed.append(entry)
                last_step, position = step, next_position
                index += 1
        except (UnicodeError, ValueError, KeyError, TypeError) as error:
            lost = isinstance(error, _TranscriptFailure) and error.continuity_lost
            intact = isinstance(error, _TranscriptFailure) and error.step_gap and (committed_last_step >= 0 or offset == 0)
            return self.unavailable(str(error), source, continuity_lost=lost,
                                    committed_prefix_intact=intact,
                                    committed_last_step=committed_last_step if intact else None)
        # Only the contiguous settled prefix becomes immutable evidence. An
        # ordinary RUNNING row can still change in place, including its length.
        # A positively sealed async start admits the original RUNNING bytes,
        # never a fabricated DONE row; any later change still loses continuity.
        end = position
        committed_suffix = tail_raw[:end - offset]
        if pending_reason is None and end < actual_size:
            pending_reason = 'native transcript has a partial trailing record'
        capture_base = source.get('capture_base_offset', 0)
        local_offset = offset - capture_base
        capture = Path(self.record['run_dir']) / f'transcript-{self.generation}.bin'
        try:
            if not capture.exists():
                if local_offset > 0:
                    _forget_prefix_states(path)
                    return self.unavailable(
                        'retained native transcript capture differs from its committed prefix',
                        source, continuity_lost=True)
                if committed_suffix or capture_base == 0:
                    self.store.agy_raw_append(capture, 0, committed_suffix)
            else:
                # Compared over the committed tail window only: a tail beyond local_offset is an uncommitted append,
                # which the store's append cuts before it writes ([ap:NQ6Z23] §5.6, convergence).
                with capture.open('rb') as file:
                    captured = os.fstat(file.fileno()).st_size
                    if captured < local_offset:
                        _forget_prefix_states(path)
                        return self.unavailable(
                            'retained native transcript capture differs from its committed prefix',
                            source, continuity_lost=True)
                    compare_start = max(0, local_offset - TAIL_WINDOW)
                    compare_len = local_offset - compare_start
                    if compare_start > 0:
                        file.seek(compare_start)
                    existing = file.read(compare_len) if compare_len else b''
                expected_capture_tail = tail[len(tail) - compare_len:] if compare_len else b''
                if existing != expected_capture_tail:
                    _forget_prefix_states(path)
                    return self.unavailable(
                        'retained native transcript capture differs from its committed prefix',
                        source, continuity_lost=True)
                if committed_suffix or captured > local_offset:
                    self.store.agy_raw_append(capture, local_offset, committed_suffix)
        except OSError as error:
            return self.unavailable('cannot retain native transcript: ' + type(error).__name__, source)
        if len(committed_suffix) >= TAIL_WINDOW:
            new_tail = committed_suffix[-TAIL_WINDOW:]
        else:
            need = TAIL_WINDOW - len(committed_suffix)
            new_tail = (tail[-need:] if need > 0 else b'') + committed_suffix
        new_tail_sha256 = digest(new_tail)
        full_hasher = hasher.copy()
        full_hasher.update(committed_suffix)
        new_prefix_sha256 = full_hasher.hexdigest()
        previous = dict(source)
        source.update(path=str(path), artifact_root=str(root), file_identity=identity,
                      offset=end, prefix_sha256=new_prefix_sha256, tail_sha256=new_tail_sha256,
                      last_step=last_step,
                      observed_at=arrival, capture_path=str(capture), context_epoch=epoch,
                      ok=pending_reason is None, prefix_ok=True, pending=pending_reason is not None,
                      reason=pending_reason or 'continuous complete native prefix')
        # This commit is a complete contiguous read again: an earlier out-of-inventory status heals, and the prefix
        # facts the failed observation carried are no longer evidence.
        source.pop('unrecognized_step', None)
        source.pop('committed_prefix_intact', None)
        source.pop('committed_last_step', None)
        latest = None
        for entry in parsed:
            normalized = entry.get('normalized') or {}
            if (normalized.get('type') == 'PLANNER_RESPONSE'
                    and normalized.get('source') == 'MODEL' and entry.get('status') == 'DONE'):
                if latest is None or normalized['step_index'] > latest['normalized']['step_index']:
                    latest = entry
        if latest is not None:
            cached = source.get('last_model_invocation_json')
            cached_step = None
            if isinstance(cached, dict):
                cached_normalized = cached.get('normalized')
                if isinstance(cached_normalized, dict) and type(cached_normalized.get('step_index')) is int:
                    cached_step = cached_normalized['step_index']
            if cached_step is None or latest['normalized']['step_index'] > cached_step:
                source['last_model_invocation_json'] = invocation_scalar(latest)
        if parsed or _continuity(source) != _continuity(previous):
            # New rows or a changed continuity are unfinished until reconcile_owned's last write sets it true.
            source['reconciled'] = False
        with self.store.batch(defer_sync=True):
            self.store.agy_put('source', self.sid, source, self.generation)
            self.record['context_epoch'] = epoch
            # The observation unit's execution and source share this clock transition on live and shadow stores.
            from .antigravity import _settled_clock
            _settled_clock(self.record, source, monotonic=getattr(self, 'monotonic', None))
            self.store.agy_put('execution', self.sid, self.record)
            self.store.agy_index_entries(self.sid, parsed)
        _remember_prefix_state(path, identity, end, new_prefix_sha256,
                               actual_size, after_stat.st_mtime_ns, full_hasher)
        self._last_observed_entries = parsed
        return source


def clock(now):
    utc = datetime.fromtimestamp(now, timezone.utc)
    return {'utc': utc.isoformat(), 'new_york': utc.astimezone(ZoneInfo('America/New_York')).isoformat()}


# @beacon[
#   id=opc@agy_context_report,
#   slice_labels=opc-claude-seats,opc-neon-host,opc-agents-prompts,
#   kind=ast,
#   comment=Read the durable source-row scalar cache for the newest completed current-generation invocation; preserve native_context_reference launch provenance with model_catalog defaults, and keep reported window, planning reference, advisory target, source age and delivery evidence separate without a launch or Send cutoff.,
# ]
def context_report(store, record, delivery, *, now=None):
    """The bound tool and operator share one qualified report and the actual advisory preparation target."""
    now = time.time() if now is None else now
    transcript = Transcript(store, record)
    source = transcript.source()
    generation = record['generation']
    latest = latest_model_invocation(
        store, record['host_uuid'], generation, native_session_id=record.get('native_session_id'))
    # The alias owns its measured reference. P2 carries that immutable launch
    # provenance in an ordinary scalar label, not another context_target type.
    try:
        reference_config = json.loads((record.get('labels') or {}).get('native_context_reference', '{}'))
    except (TypeError, ValueError):
        reference_config = {}
    if not isinstance(reference_config, dict):
        reference_config = {}
    reference_model = record.get('model') or 'gemini-4-neon'
    if reference_model not in model_catalog.antigravity_models():
        reference_model = 'gemini-4-neon'  # Legacy records may carry an unlisted model string.
    default_ref = model_catalog.neon_context_reference(reference_model)
    reference = reference_config.get('planning_reference', default_ref['planning_reference'])
    edge = reference_config.get('first_checkpoint', default_ref['first_checkpoint'])
    reference_source = reference_config.get('source', default_ref['source'])
    target = record.get('context_target') or reference_config.get('preparation_fraction', default_ref['preparation_fraction'])
    strong_landing = reference_config.get('strong_landing_fraction', default_ref['strong_landing_fraction'])
    if not positive_count(reference, zero=False):
        reference = default_ref['planning_reference']
    if not positive_count(edge, zero=False):
        edge = default_ref['first_checkpoint']
    if type(target) not in (int, float) or not math.isfinite(target) or not 0 < target <= 1:
        target = default_ref['preparation_fraction']
    if (type(strong_landing) not in (int, float) or not math.isfinite(strong_landing)
            or not 0 < strong_landing <= 1):
        strong_landing = default_ref['strong_landing_fraction']
    reason = None
    if record.get('owner') not in ('owned',):
        reason = 'native input ownership is not currently verified'
    elif not source.get('ok'):
        reason = source.get('reason', 'native source unavailable')
    elif latest is None:
        reason = 'no complete current-generation native model invocation is available'
    elif not all(positive_count(latest.get(key)) for key in ('input_tokens', 'cache_read_tokens', 'output_tokens')):
        reason = 'native invocation has missing or invalid token fields'
    elif not record.get('choices', {}).get('verified'):
        reason = 'native model and thought-level readback is not verified'
    else:
        expected = record['choices'].get('native_model_id') or (
            record['model'] + '-' + record['effort'])
        if latest['normalized']['model'] != expected:
            reason = 'native invocation model does not match this generation applied readback'
        elif latest['context_epoch'] != record.get('context_epoch', 0):
            reason = 'latest complete invocation precedes the current native context epoch'
    occupancy = None if reason else latest['input_tokens'] + latest['cache_read_tokens']
    window = record.get('reported_window')
    if not positive_count(window, zero=False):
        window = None
    source_time = latest.get('created_at') if latest else None
    as_of = latest.get('arrival_at') if latest else None
    report = {
        'ok': reason is None, 'backend': 'antigravity', 'execution_id': record['execution_id'],
        'host_uuid': record['host_uuid'], 'generation': generation,
        'native_session_id': record.get('native_session_id'), 'model': record.get('model'),
        'effort': record.get('effort'), 'clock': clock(now), 'reason': reason,
        'occupancy': occupancy, 'input_tokens': latest.get('input_tokens') if occupancy is not None else None,
        'cache_read_tokens': latest.get('cache_read_tokens') if occupancy is not None else None,
        'output_tokens': latest.get('output_tokens') if occupancy is not None else None,
        'measurement': 'input plus cache read of one previous completed native invocation; output is separate',
        'invocation': latest['normalized'] | {'content_texts': []} if latest else None,
        'source_timestamp': source_time, 'arrival_at': as_of, 'as_of': as_of,
        'age_seconds': max(0, now - as_of) if as_of is not None else None,
        'context_epoch': record.get('context_epoch', 0), 'source': source,
        'reported_window': window, 'reported_window_source': record.get('reported_window_cursor'),
        'reported_window_room': window - occupancy if window is not None and occupancy is not None else None,
        'planning_reference': {'tokens': reference, 'model': 'gemini-4-neon-xhigh',
                               'clean_recall': reference, 'first_checkpoint': edge,
                               'source': reference_source, 'scope': 'measured planning evidence, not a capacity promise'},
        'advisory': {'target_fraction': target, 'target_tokens': int(reference * target),
                      'preparation_fraction': target, 'strong_landing_fraction': strong_landing,
                     'basis': 'measured planning reference, not the reported native window',
                     'fraction_used': occupancy / reference if occupancy is not None else None,
                     'advice': 'Unknown until a qualified invocation is available' if occupancy is None else
                     'Finish the current piece and land; strong landing concern' if occupancy >= reference * strong_landing else
                     'Prepare to land after the piece in hand' if occupancy >= reference * target else
                     'Room remains against the advisory planning reference',
                     'enforcement': 'advisory only; no launch or Send refusal'},
        'auto_compact_request': '100%', 'effective_compaction_threshold': None,
        'hook_coverage': record.get('hook_coverage', {'state': 'unknown', 'reason': 'no native hook observed'}),
        'delivery': delivery.report(compact=True)}
    return report
