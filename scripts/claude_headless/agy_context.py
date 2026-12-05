"""Continuous native transcript observation and bound previous-invocation context."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import time
from zoneinfo import ZoneInfo

from .store import private_file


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


# @beacon[
#   id=opc@AgyTranscript,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Retain exact native bytes including generic errors/invalids, parallel tool batches flushed in completion order, and positively sealed async starts; keep ordinary RUNNING rows pending, preserve strict prefix hashes, record committed prefix intactness on suffix step gaps, and qualify only completed model usage without settling background work.,
# ]
class Transcript:
    """One source identity and committed prefix per frontend generation.

    A mutable row or partial tail stays beyond the committed frontier. A native
    background RUNNING row can instead be a permanent async start record: only
    its exact task's system completion or native async marker with later
    contiguous complete progress can settle it here, without changing the
    recorded status or claiming native turn/task/wake settlement. Completed
    generic ERROR rows are tool facts, not successful model usage or turn errors.
    Replacement, changed prefixes and malformed records are unavailable facts;
    they are never silently treated as a new empty trajectory.
    """
    def __init__(self, store, record):
        self.store, self.record = store, record
        self.sid, self.generation = record['host_uuid'], record['generation']

    def source(self):
        return self.store.agy_get('source', self.sid, self.generation) or {
            'ok': False, 'reason': 'no hook-supplied native transcript has been observed',
            'generation': self.generation, 'offset': 0, 'prefix_sha256': digest(b''),
            'native_session_id': self.record.get('native_session_id')}

    def unavailable(self, reason, source=None, *, committed_prefix_intact=False, committed_last_step=None):
        current = dict(source or self.source(), ok=False, pending=False, prefix_ok=False, reason=reason)
        if any(fragment in reason for fragment in (
                'prefix continuity', 'file was replaced', 'repeat or reorder', 'capture differs', 'step gap')):
            current['continuity_lost'] = True
        if committed_prefix_intact and type(committed_last_step) is int:
            current['committed_prefix_intact'] = True
            current['committed_last_step'] = committed_last_step
        else:
            current.pop('committed_prefix_intact', None)
            current.pop('committed_last_step', None)
        self.store.agy_put('source', self.sid, current, self.generation)
        return current

    def rows(self):
        return sorted((entry['normalized'] for entry in self.store.agy_records('native', self.sid)
                       if entry['generation'] == self.generation), key=lambda row: row['step_index'])

    def background_task(self, row):
        """Recognize only the native async-start header for this exact conversation and step."""
        native, step = self.record['native_session_id'], row['step_index']
        task = native + '/task-' + str(step)
        content = row.get('content')
        if (row.get('type') == 'GENERIC' and row.get('source') == 'MODEL' and
                row.get('status') == 'RUNNING' and isinstance(content, str) and re.match(
                    r'\ACreated At: [^\r\n]+\nTool is running as a background task with task id: ' +
                    re.escape(task) + r'(?:\n|\Z)', content)):
            return task
        return None

    # @beacon[
    #   id=opc@agy_background_settlement,
    #   slice_labels=opc-claude-seats,
    #   kind=ast,
    #   comment=Settle only task-matched native async starts using later contiguous complete progress or an exact system completion; retain the evidence cursor without treating sealed start bytes as finished background work.,
    # ]
    def background_settlement(self, row, lines, position):
        """Prove immutable async start bytes, not background work settlement.

        Lookahead supplies evidence, never rows across a mutable gap. Every
        intervening record must have contiguous identity and complete framing.
        The main observe loop still owns admission, exact capture and hashing.
        The native async marker plus later complete progress seals the start;
        neither is proof that the background task itself finished.
        """
        task = self.background_task(row)
        if task is None:
            return None
        step, async_prefix = row['step_index'], True
        header = (
            'The following is a <SYSTEM_MESSAGE> not actually sent by the user. '
            'It is provided by the system as important information to pay attention to.\n\n'
            '<SYSTEM_MESSAGE>\n')
        pattern = (re.escape(header) + r'\[Message\] timestamp=\S+ sender=' + re.escape(task) +
                   r' priority=MESSAGE_PRIORITY_(?:HIGH|LOW) content=Task id "' + re.escape(task) +
                   r'" (?P<outcome>finished|was canceled) with result:\n')
        for line in lines:
            end = position + len(line)
            try:
                candidate = json.loads(line.decode('utf-8'))
            except (UnicodeError, ValueError):
                return None
            if (not isinstance(candidate, dict) or type(candidate.get('step_index')) is not int or
                    candidate['step_index'] != step + 1 or
                    not isinstance(candidate.get('type'), str) or
                    not isinstance(candidate.get('source'), str) or
                    (candidate.get('status') not in ('DONE', 'RUNNING') and not (
                        candidate.get('status') in ('ERROR', 'INVALID') and candidate['type'] == 'GENERIC')) or
                    any(candidate.get(key) is True for key in
                        ('truncated', 'content_truncated', 'is_truncated', 'partial'))):
                return None
            text = candidate.get('content')
            if (candidate['type'] == 'SYSTEM_MESSAGE' and candidate['source'] == 'SYSTEM' and
                    candidate['status'] == 'DONE' and isinstance(text, str) and
                    text.endswith('\n</SYSTEM_MESSAGE>')):
                match = re.match(pattern, text)
                if match:
                    return {'kind': 'matching task completion', 'task_id': task,
                            'step_index': candidate['step_index'],
                            'cursor': f'{self.generation}:{position}:{end}:{digest(line)}',
                            'outcome': match['outcome']}
            if candidate['status'] == 'RUNNING':
                async_prefix = async_prefix and self.background_task(candidate) is not None
            elif async_prefix:
                return {'kind': 'native async start', 'task_id': task,
                        'step_index': candidate['step_index'],
                        'cursor': f'{self.generation}:{position}:{end}:{digest(line)}'}
            step, position = candidate['step_index'], end
        return None

    def observe(self, payload, *, arrival=None):
        """Commit the exact settled prefix; seal async starts without settling their work."""
        source = self.source()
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
        try:
            with path.open('rb') as file:
                stat = os.fstat(file.fileno())
                identity = [stat.st_dev, stat.st_ino]
                raw = file.read()
                after_stat = os.fstat(file.fileno())
            if source.get('path') not in (None, str(path)) or source.get('file_identity') not in (None, identity):
                return self.unavailable('native transcript file was replaced', source)
            offset = source.get('offset', 0)
            if len(raw) < offset or digest(raw[:offset]) != source['prefix_sha256']:
                return self.unavailable('native transcript prefix continuity was lost', source)
            if (after_stat.st_dev, after_stat.st_ino) != (stat.st_dev, stat.st_ino):
                return self.unavailable('native transcript source changed during observation', source)
        except OSError as error:
            return self.unavailable('native transcript unavailable: ' + type(error).__name__, source)
        last_newline = raw.rfind(b'\n')
        end = last_newline + 1
        suffix = raw[offset:end]
        parsed, position, pending_reason = [], offset, None
        old_rows = self.rows()
        last_step = old_rows[-1]['step_index'] if old_rows else -1
        committed_last_step = last_step
        epoch = self.record.get('context_epoch', 0)

        def build_entry(row, line, row_pos, row_end, current_epoch, settlement=None):
            step = row['step_index']
            kind, origin, status = row['type'], row['source'], row['status']
            cursor = f'{self.generation}:{row_pos}:{row_end}:{digest(line)}'
            normalized = {'cursor': cursor, 'step_index': step, 'type': kind, 'source': origin,
                          'status': status, 'content_texts': content_texts(row.get('content')),
                          'model': row.get('model')}
            if kind == 'CHECKPOINT':
                current_epoch += 1
            entry = {'generation': self.generation, 'native_session_id': native,
                     'context_epoch': current_epoch, 'normalized': normalized,
                     'status': status, 'created_at': row.get('created_at'),
                     'arrival_at': arrival, 'offset': row_pos, 'end': row_end,
                     'input_tokens': row.get('input_tokens'),
                     'cache_read_tokens': row.get('cache_read_tokens'),
                     'output_tokens': row.get('output_tokens')}
            if settlement is not None:
                entry['background_settlement'] = settlement
            if kind == 'PLANNER_RESPONSE' and origin == 'MODEL' and self.record.get('choices', {}).get('verified'):
                expected = self.record['choices'].get('native_model_id')
                if expected and row.get('model') != expected:
                    self.record['native_model_mismatch'] = {
                        'expected': expected, 'actual': row.get('model'), 'cursor': cursor,
                        'reason': 'native invocation model differs from this generation applied readback'}
                else:
                    self.record.pop('native_model_mismatch', None)
            return entry, current_epoch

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
                    raise ValueError('native complete records repeat or reorder a step')
                if step != last_step + 1:
                    if kind != 'GENERIC':
                        raise ValueError('native complete prefix has a step gap')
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
                            raise ValueError('native complete prefix has a step gap')
                        cand_step = cand['step_index']
                        if cand_step <= last_step or cand_step in seen_steps:
                            raise ValueError('native complete records repeat or reorder a step')
                        if any(cand.get(key) is True for key in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                            raise ValueError('native record explicitly marks incomplete or cropped content')
                        cand_status = cand.get('status')
                        if cand_status == 'RUNNING':
                            batch_pending = 'native parallel step pending: RUNNING at step ' + str(cand_step)
                            break
                        if cand_status not in ('DONE', 'ERROR', 'INVALID'):
                            raise ValueError('native record has an unsupported completion status')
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
                    for row_cand, row_line, row_pos, row_end in sorted(batch, key=lambda item: item[0]['step_index']):
                        entry, epoch = build_entry(row_cand, row_line, row_pos, row_end, epoch)
                        parsed.append(entry)
                    last_step += len(batch)
                    position = scan_pos
                    index = scan_idx
                    continue
                status = row.get('status')
                settlement = None
                if status == 'RUNNING':
                    settlement = self.background_settlement(row, lines[index + 1:], next_position)
                    if settlement is None:
                        pending_reason = 'native record is pending: RUNNING at step ' + str(step)
                        break  # Later ordinary rows cannot bridge a mutable gap.
                elif status != 'DONE' and not (status in ('ERROR', 'INVALID') and kind == 'GENERIC'):
                    raise ValueError('native record has an unsupported completion status')
                if any(row.get(key) is True for key in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                    raise ValueError('native record explicitly marks incomplete or cropped content')
                entry, epoch = build_entry(row, line, position, next_position, epoch, settlement=settlement)
                parsed.append(entry)
                last_step, position = step, next_position
                index += 1
        except (UnicodeError, ValueError, KeyError, TypeError) as error:
            intact = 'step gap' in str(error) and (bool(old_rows) or offset == 0)
            return self.unavailable(str(error), source, committed_prefix_intact=intact,
                                    committed_last_step=committed_last_step if intact else None)
        # Only the contiguous settled prefix becomes immutable evidence. An
        # ordinary RUNNING row can still change in place, including its length.
        # A positively sealed async start admits the original RUNNING bytes,
        # never a fabricated DONE row; any later change still loses continuity.
        end, suffix = position, raw[offset:position]
        if pending_reason is None and end < len(raw):
            pending_reason = 'native transcript has a partial trailing record'
        capture = Path(self.record['run_dir']) / f'transcript-{self.generation}.bin'
        try:
            if not capture.exists():
                private_file(capture, raw[:end])
            elif suffix:
                with capture.open('r+b') as file:
                    existing = file.read()
                    if existing != raw[:offset]:
                        return self.unavailable('retained native transcript capture differs from its committed prefix', source)
                    file.write(suffix)
                    file.flush()
                    os.fsync(file.fileno())
        except OSError as error:
            return self.unavailable('cannot retain native transcript: ' + type(error).__name__, source)
        source.update(path=str(path), artifact_root=str(root), file_identity=identity,
                      offset=end, prefix_sha256=digest(raw[:end]), last_step=last_step,
                      observed_at=arrival, capture_path=str(capture), context_epoch=epoch,
                      ok=pending_reason is None, prefix_ok=True, pending=pending_reason is not None,
                      reason=pending_reason or 'continuous complete native prefix')
        with self.store.batch():
            for entry in parsed:
                self.store.agy_put('native', self.sid, entry, entry['normalized']['cursor'])
            self.store.agy_put('source', self.sid, source, self.generation)
            self.record['context_epoch'] = epoch
            self.store.agy_put('execution', self.sid, self.record)
        return source


def clock(now):
    utc = datetime.fromtimestamp(now, timezone.utc)
    return {'utc': utc.isoformat(), 'new_york': utc.astimezone(ZoneInfo('America/New_York')).isoformat()}


# @beacon[
#   id=opc@agy_context_report,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Report one DONE model invocation with separate window and advisory references, pending native frontier or actual source failures and qualified delivery residency; no context policy blocks a launch or Send.,
# ]
def context_report(store, record, delivery, *, now=None):
    """The private bound tool and operator use this exact same qualified report."""
    now = time.time() if now is None else now
    transcript = Transcript(store, record)
    source = transcript.source()
    generation = record['generation']
    entries = [entry for entry in store.agy_records('native', record['host_uuid'])
               if entry['generation'] == generation and entry['normalized']['type'] == 'PLANNER_RESPONSE'
                and entry['normalized']['source'] == 'MODEL' and entry.get('status') == 'DONE']
    latest = entries[-1] if entries else None
    # The alias owns its measured reference. P2 carries that immutable launch
    # provenance in an ordinary scalar label, not another context_target type.
    try:
        reference_config = json.loads((record.get('labels') or {}).get('native_context_reference', '{}'))
    except (TypeError, ValueError):
        reference_config = {}
    if not isinstance(reference_config, dict):
        reference_config = {}
    reference = reference_config.get('planning_reference', 498303)
    edge = reference_config.get('first_checkpoint', 544628)
    reference_source = reference_config.get('source', '[ap:DDJT7J] section 4')
    target = record.get('context_target') or reference_config.get('preparation_fraction', .90)
    if not positive_count(reference, zero=False):
        reference = 498303
    if type(target) not in (int, float) or not math.isfinite(target) or not 0 < target <= 1:
        target = .90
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
                               'clean_recall': 498303, 'first_checkpoint': edge,
                               'source': reference_source, 'scope': 'measured planning evidence, not a capacity promise'},
        'advisory': {'target_fraction': target, 'target_tokens': int(reference * target),
                     'preparation_fraction': .90, 'strong_landing_fraction': .95,
                     'basis': 'measured planning reference, not the reported native window',
                     'fraction_used': occupancy / reference if occupancy is not None else None,
                     'advice': 'Unknown until a qualified invocation is available' if occupancy is None else
                     'Finish the current piece and land; strong landing concern' if occupancy >= reference * .95 else
                     'Prepare to land after the piece in hand' if occupancy >= reference * target else
                     'Room remains against the advisory planning reference',
                     'enforcement': 'advisory only; no launch or Send refusal'},
        'auto_compact_request': '100%', 'effective_compaction_threshold': None,
        'hook_coverage': record.get('hook_coverage', {'state': 'unknown', 'reason': 'no native hook observed'}),
        'delivery': delivery.report(compact=True)}
    return report
