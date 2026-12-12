"""P2 [ap:DSXMTG] rev 2.6, §6 H3.2: incremental reconcile_owned and context_report equivalence.

Every boundary sequence runs on three stores from identical snapshots:
  1. A frozen copy of the pre-H3.2 full-recompute sequence (whole-file prefix hash,
     full native/result/batch/receipt/task scans, full context_report).
  2. Live incremental Runtime.reconcile_owned (session view).
  3. Shadow incremental Runtime.reconcile_owned (agy_shadow.ShadowStore + frames + apply_frame).

After every boundary, the live incremental record and every stored Neon record must equal
the frozen full recompute (modulo wall-clock stamps and additive H3.2 incremental state),
and the shadow view must equal the live view byte for byte (including incremental state).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_control, agy_context, agy_reads, agy_shadow
from claude_headless.agy_context import GENERIC_ENDS, TAIL_WINDOW, Transcript, context_report, digest
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.antigravity import Native, ReconcileView, Runtime, _origin_generation, _settled_clock
from claude_headless.store import Store, private_dir
from test_agy_context import background_rows, model_row, record_at, source_at
from test_agy_delivery import post
from test_neon_settled_clock import mask_clock_times

MODEL = 'gemini-4-neon-xhigh'
FIXED_NOW = 1796650000.0


# --------------------------------------------------------------------------- Frozen pre-H3.2 full recompute

def _frozen_observe(store, record, payload, *, arrival=FIXED_NOW):
    """Frozen pre-H3.2 Transcript.observe: whole-file read, full prefix SHA-256, rows() scan."""
    sid, generation = record['host_uuid'], record['generation']
    # The frozen leg writes no native bodies; the parsed page stays in memory for its one reconcile pass.
    store._frozen_last_entries = []
    source = store.agy_get('source', sid, generation) or {
        'ok': False, 'reason': 'no hook-supplied native transcript has been observed',
        'generation': generation, 'offset': 0, 'prefix_sha256': digest(b''),
        'native_session_id': record.get('native_session_id'),
    }
    if source.get('continuity_lost'):
        return source

    def unavailable(reason, *, continuity_lost=False, committed_prefix_intact=False, committed_last_step=None):
        current = dict(source, ok=False, pending=False, prefix_ok=False, reason=reason)
        if continuity_lost:
            current['continuity_lost'] = True
        if committed_prefix_intact and type(committed_last_step) is int:
            current['committed_prefix_intact'] = True
            current['committed_last_step'] = committed_last_step
        else:
            current.pop('committed_prefix_intact', None)
            current.pop('committed_last_step', None)
        if {k: v for k, v in current.items() if k not in ('observed_at', 'reconciled')} != {
                k: v for k, v in source.items() if k not in ('observed_at', 'reconciled')}:
            current['reconciled'] = False
        store.agy_put('source', sid, current, generation)
        return current

    native = record.get('native_session_id')
    if payload.get('conversationId') != native or not native:
        return unavailable('hook transcript belongs to another native conversation')
    value, root_value = payload.get('transcriptPath'), payload.get('artifactDirectoryPath')
    if not isinstance(value, str) or not isinstance(root_value, str):
        return unavailable('native hook did not supply its transcript and artifact references')
    path, root = Path(value), Path(root_value)
    if (not path.is_absolute() or not root.is_absolute() or root.name != native
            or not path.resolve().is_relative_to(root.resolve()) or path.is_symlink()):
        return unavailable('native transcript reference does not match this supplied artifact root')
    if path.name != 'transcript_full.jsonl':
        return unavailable('hook transcript reference is not the complete native representation')
    try:
        with path.open('rb') as handle:
            stat = os.fstat(handle.fileno())
            identity = [stat.st_dev, stat.st_ino]
            raw = handle.read()
            after_stat = os.fstat(handle.fileno())
        if source.get('path') not in (None, str(path)) or source.get('file_identity') not in (None, identity):
            return unavailable('native transcript file was replaced', continuity_lost=True)
        offset = source.get('offset', 0)
        if len(raw) < offset or digest(raw[:offset]) != source['prefix_sha256']:
            return unavailable('native transcript prefix continuity was lost', continuity_lost=True)
        if (after_stat.st_dev, after_stat.st_ino) != (stat.st_dev, stat.st_ino):
            return unavailable('native transcript source changed during observation')
    except OSError as error:
        return unavailable('native transcript unavailable: ' + type(error).__name__)

    old_rows = sorted(
        (entry['normalized'] for entry in agy_context.native_entries_range(store, record)
         if entry['generation'] == generation),
        key=lambda row: row['step_index'],
    )
    last_step = old_rows[-1]['step_index'] if old_rows else -1
    committed_last_step = last_step
    epoch = record.get('context_epoch', 0)
    transcript_helper = Transcript(store, record)
    last_newline = raw.rfind(b'\n')
    suffix = raw[offset:last_newline + 1]
    parsed, position, pending_reason = [], offset, None

    def build_entry(row, line, row_pos, row_end, current_epoch, settlement=None):
        step = row['step_index']
        kind, origin, status = row['type'], row['source'], row['status']
        cursor = f'{generation}:{row_pos}:{row_end}:{digest(line)}'
        normalized = {
            'cursor': cursor, 'step_index': step, 'type': kind, 'source': origin,
            'status': status, 'content_texts': agy_context.content_texts(row.get('content')),
            'model': row.get('model'),
            'tool_names': [call['name'] for call in row['tool_calls']
                           if isinstance(call, dict) and isinstance(call.get('name'), str)]
                          if isinstance(row.get('tool_calls'), list) else None,
        }
        receipt_ids = agy_context._row_receipt_ids(row)
        if receipt_ids:
            normalized['receipt_ids'] = receipt_ids
        payload_texts = agy_context._row_payload_texts(row)
        if payload_texts is not None:
            normalized['payload_texts'] = payload_texts
        if kind == 'CHECKPOINT':
            current_epoch += 1
        entry = {
            'generation': generation, 'native_session_id': native,
            'context_epoch': current_epoch, 'normalized': normalized,
            'status': status, 'created_at': row.get('created_at'),
            'arrival_at': arrival, 'offset': row_pos, 'end': row_end,
            'input_tokens': row.get('input_tokens'),
            'cache_read_tokens': row.get('cache_read_tokens'),
            'output_tokens': row.get('output_tokens'),
        }
        if settlement is not None:
            entry['background_settlement'] = settlement
        if kind == 'SYSTEM_MESSAGE' and origin == 'SYSTEM' and status == 'DONE':
            matched = agy_context._read_any_task_completion(row, native)
            if matched is not None:
                entry['task_completion'] = {
                    'task_id': matched['task_id'], 'outcome': matched['outcome'],
                    'step_index': step, 'cursor': cursor,
                }
        if kind == 'PLANNER_RESPONSE' and origin == 'MODEL' and record.get('choices', {}).get('verified'):
            expected = record['choices'].get('native_model_id')
            if expected and row.get('model') != expected:
                record['native_model_mismatch'] = {
                    'expected': expected, 'actual': row.get('model'), 'cursor': cursor,
                    'reason': 'native invocation model differs from this generation applied readback',
                }
            else:
                record.pop('native_model_mismatch', None)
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
                raise agy_context._TranscriptFailure('native complete records repeat or reorder a step', continuity_lost=True)
            if step != last_step + 1:
                if kind != 'GENERIC':
                    raise agy_context._TranscriptFailure('native complete prefix has a step gap',
                                                         continuity_lost=True, step_gap=True)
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
                        raise agy_context._TranscriptFailure('native complete prefix has a step gap',
                                                             continuity_lost=True, step_gap=True)
                    cand_step = cand['step_index']
                    if cand_step <= last_step or cand_step in seen_steps:
                        raise agy_context._TranscriptFailure('native complete records repeat or reorder a step',
                                                             continuity_lost=True)
                    if any(cand.get(k) is True for k in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                        raise ValueError('native record explicitly marks incomplete or cropped content')
                    cand_status = cand.get('status')
                    if cand_status == 'RUNNING':
                        batch_pending = 'native parallel step pending: RUNNING at step ' + str(cand_step)
                        break
                    if cand_status != 'DONE' and cand_status not in GENERIC_ENDS:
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
                settlement = transcript_helper.background_settlement(row, lines[index + 1:], next_position)
                if settlement is None:
                    pending_reason = 'native record is pending: RUNNING at step ' + str(step)
                    break
            elif status != 'DONE' and not (status in GENERIC_ENDS and kind == 'GENERIC'):
                raise ValueError('native record has an unsupported completion status')
            if any(row.get(k) is True for k in ('truncated', 'content_truncated', 'is_truncated', 'partial')):
                raise ValueError('native record explicitly marks incomplete or cropped content')
            entry, epoch = build_entry(row, line, position, next_position, epoch, settlement=settlement)
            parsed.append(entry)
            last_step, position = step, next_position
            index += 1
    except (UnicodeError, ValueError, KeyError, TypeError) as error:
        lost = isinstance(error, agy_context._TranscriptFailure) and error.continuity_lost
        intact = isinstance(error, agy_context._TranscriptFailure) and error.step_gap and (bool(old_rows) or offset == 0)
        return unavailable(str(error), continuity_lost=lost,
                           committed_prefix_intact=intact,
                           committed_last_step=committed_last_step if intact else None)

    end, suffix = position, raw[offset:position]
    if pending_reason is None and end < len(raw):
        pending_reason = 'native transcript has a partial trailing record'
    capture = Path(record['run_dir']) / f'transcript-{generation}.bin'
    if not capture.exists():
        store.agy_raw_append(capture, 0, raw[:end])
    else:
        with capture.open('rb') as handle:
            captured = os.fstat(handle.fileno()).st_size
            existing = handle.read(offset)
        if existing != raw[:offset]:
            return unavailable('retained native transcript capture differs from its committed prefix',
                               continuity_lost=True)
        if suffix or captured > offset:
            store.agy_raw_append(capture, offset, suffix)
    previous = dict(source)
    source.update(
        path=str(path), artifact_root=str(root), file_identity=identity,
        offset=end, prefix_sha256=digest(raw[:end]), last_step=last_step,
        observed_at=arrival, capture_path=str(capture), context_epoch=epoch,
        ok=pending_reason is None, prefix_ok=True, pending=pending_reason is not None,
        reason=pending_reason or 'continuous complete native prefix',
    )
    if parsed or {k: v for k, v in source.items() if k not in ('observed_at', 'reconciled')} != {
            k: v for k, v in previous.items() if k not in ('observed_at', 'reconciled')}:
        source['reconciled'] = False
    with store.batch(defer_sync=True):
        # Native bytes live in the verified transcript prefix only; this leg writes no body rows.
        store.agy_put('source', sid, source, generation)
        record['context_epoch'] = epoch
        _settled_clock(record, source)
        store.agy_put('execution', sid, record)
    store._frozen_last_entries = parsed
    return source


def _frozen_reconcile_receipts(store, record):
    from claude_headless.antigravity import _match_receipt_rows
    sid, generation = record['host_uuid'], record['generation']
    rows = sorted(
        (entry['normalized'] for entry in agy_context.native_entries_range(store, record)
         if entry['generation'] == generation),
        key=lambda row: row['step_index'],
    )
    receipts = sorted(
        (r for r in store.agy_records('receipt', sid) if r['generation'] == generation),
        key=lambda r: (r.get('accepted_at', 0), r['message_uuid']),
    )
    pending = []
    for idx, receipt in enumerate(receipts):
        if receipt.get('completed'):
            continue
        snapshot = copy.deepcopy(receipt)
        if not receipt.get('consumed'):
            lower = receipt.get('native_before_step', -1)
            upper = None
            if idx + 1 < len(receipts):
                nxt = receipts[idx + 1]
                if type(nxt.get('consumption_step')) is int:
                    upper = nxt['consumption_step'] - 1
                if type(nxt.get('native_before_step')) is int and nxt['native_before_step'] > lower:
                    upper = nxt['native_before_step'] if upper is None else min(upper, nxt['native_before_step'])
            candidates = [row for row in rows if row['type'] == 'USER_INPUT' and row['source'] == 'USER_EXPLICIT'
                          and row['step_index'] > lower and (upper is None or row['step_index'] <= upper)]
            matches = _match_receipt_rows(receipt, candidates)
            if len(matches) == 1:
                receipt.update(consumed=True, consumption_cursor=matches[0]['cursor'],
                               consumption_step=matches[0]['step_index'])
                receipt.pop('consumption_unknown', None)
            elif len(matches) > 1:
                receipt.update(consumption_unknown='multiple native explicit inputs match this receipt')
        receipt['completed'] = bool(receipt.get('consumed') and receipt.get('responded'))
        if receipt['completed']:
            receipt['status'] = 'completed'
        elif receipt.get('consumption_unknown'):
            receipt['status'] = 'consumption_unknown'
        elif receipt.get('consumed') and receipt.get('status') in ('accepted', 'admitted'):
            receipt['status'] = 'consumed'
        if not receipt['completed']:
            pending.append(receipt['message_uuid'])
        if receipt != snapshot:
            store.agy_put('receipt', sid, receipt, receipt['message_uuid'])
    record['pending_inputs'] = pending
    store.agy_put('execution', sid, record)


def _frozen_reconcile_background_tasks(store, record):
    from claude_headless.antigravity import _TERMINAL_TASK_STATES, never_turned_record
    sid, generation = record['host_uuid'], record.get('generation')
    sources = {entry['generation']: entry for entry in store.agy_records('source', sid)
               if type(entry.get('generation')) is int}
    history = {item['generation']: item for item in record.get('generation_history') or []
               if type(item.get('generation')) is int}

    def absent(origin):
        prior = history.get(origin) or {}
        close = prior.get('close') or {}
        evidence = prior.get('owner_evidence') or {}
        return (close.get('state') == 'closed'
                or evidence.get('process_absent') is True and evidence.get('lock_held') is False)

    by_step = {}
    for entry in agy_context.native_entries_range(store, record):
        step = (entry.get('normalized') or {}).get('step_index')
        if entry.get('generation') == generation and type(step) is int:
            by_step[step] = entry
    # The boundary's just-parsed page carries settlements proved by rows beyond the committed prefix.
    for entry in getattr(store, '_frozen_last_entries', ()):
        step = (entry.get('normalized') or {}).get('step_index')
        if entry.get('generation') == generation and type(step) is int:
            by_step[step] = entry
    entries = sorted(by_step.values(), key=lambda e: e['normalized']['step_index'])
    started, completed = {}, {}
    latest_model_step, max_entry_step, current_progress = -1, -1, False
    for entry in entries:
        norm = entry.get('normalized') or {}
        step = norm.get('step_index')
        if type(step) is not int:
            continue
        origin = _origin_generation(entry.get('origin_generation', entry['generation']), step, sources)
        if (not entry.get('replayed_history') and origin == generation
                and norm.get('type') in ('USER_INPUT', 'PLANNER_RESPONSE')):
            current_progress = True
        max_entry_step = max(max_entry_step, step)
        if (norm.get('type') == 'PLANNER_RESPONSE' and norm.get('source') == 'MODEL'
                and entry.get('status') == 'DONE'):
            latest_model_step = max(latest_model_step, step)
        settlement = entry.get('background_settlement')
        if isinstance(settlement, dict) and isinstance(settlement.get('task_id'), str):
            tid, kind = settlement['task_id'], settlement.get('kind')
            if kind in ('native async start', 'matching task completion'):
                prev = started.get(tid)
                if prev is None or step >= prev['step']:
                    started[tid] = {'step': step, 'cursor': norm.get('cursor'), 'generation': origin}
            if kind == 'matching task completion':
                cstep = settlement.get('step_index')
                if type(cstep) is int:
                    cprev = completed.get(tid)
                    if cprev is None or cstep >= cprev['step']:
                        completed[tid] = {'step': cstep, 'outcome': settlement.get('outcome') or 'finished',
                                          'cursor': settlement.get('cursor'), 'generation': origin}
        comp = entry.get('task_completion')
        if isinstance(comp, dict) and isinstance(comp.get('task_id'), str):
            tid = comp['task_id']
            cstep = comp.get('step_index', step)
            if type(cstep) is int:
                cprev = completed.get(tid)
                if cprev is None or cstep >= cprev['step']:
                    completed[tid] = {'step': cstep, 'outcome': comp.get('outcome') or 'finished',
                                      'cursor': comp.get('cursor', norm.get('cursor')), 'generation': origin}
    if record.get('fully_idle') is True:
        raw_idle = record.get('fully_idle_step')
        idle_step = raw_idle if type(raw_idle) is int else max_entry_step
    else:
        idle_step = None
    cleared = record.get('tasks_cleared') or {}
    active_transcript, earlier_unknown = {}, False
    for tid, info in started.items():
        comp = completed.get(tid)
        if comp is not None and comp['step'] >= info['step']:
            continue
        origin = info['generation']
        earlier = type(origin) is int and origin < generation
        died = earlier and absent(origin)
        if earlier and not died:
            earlier_unknown = True
        cleared_step = cleared.get(tid)
        if not earlier and type(cleared_step) is int and cleared_step >= info['step']:
            continue
        if not earlier and idle_step is not None and info['step'] <= idle_step:
            continue
        active_transcript[tid] = {
            'id': tid, 'generation': origin, 'state': 'ended' if died else 'running',
            'end_reason': 'died_with_generation' if died else None, 'source': 'transcript',
            'start_step': info['step'], 'cursor': info['cursor'],
        }
    old_tasks = record.get('tasks') or {'coverage': 'unknown', 'items': []}
    old_items = old_tasks.get('items') if isinstance(old_tasks.get('items'), list) else []
    merged = dict(active_transcript)
    for item in old_items:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            continue
        tid = item['id']
        if item.get('source') == 'transcript' and tid in started:
            continue
        item = dict(item, generation=item.get('generation', generation), end_reason=item.get('end_reason'))
        if item.get('state') in _TERMINAL_TASK_STATES:
            state = item['state']
            item.update(state='ended', end_reason=(
                'failed' if state in ('failed', 'error') else
                'cancelled' if state in ('canceled', 'cancelled', 'killed') else 'finished'))
        origin = item['generation']
        if type(origin) is int and origin < generation:
            if item.get('state') == 'ended' or absent(origin):
                item.update(state='ended', end_reason=item.get('end_reason') or 'died_with_generation')
            else:
                earlier_unknown = True
            merged.setdefault(tid, item)
            continue
        if item.get('source') == 'transcript':
            continue
        item_step = item.get('step_index')
        item_step_int = item_step if type(item_step) is int else -1
        comp = completed.get(tid)
        if comp is not None and comp['step'] >= item_step_int:
            continue
        if idle_step is not None and idle_step >= item_step_int:
            continue
        merged.setdefault(tid, item)
    coverage = old_tasks.get('coverage', 'unknown')
    running_transcript = {tid: item for tid, item in active_transcript.items() if item['state'] == 'running'}
    if coverage == 'complete' and running_transcript:
        old_ids = {i.get('id') for i in old_items if isinstance(i, dict)}
        if any(tid not in old_ids for tid in running_transcript):
            coverage = 'unknown'
    has_current_receipt = any(
        receipt.get('generation') == generation
        for receipt in store.agy_records('receipt', sid)
    )
    never_turned = (
        never_turned_record(record)
        and record.get('own_turn') == 'idle'
        and not current_progress
        and not has_current_receipt
    )
    running_any = any(item.get('state', 'running') == 'running' for item in merged.values())
    if earlier_unknown:
        coverage = 'unknown'
    elif never_turned and not running_any:
        coverage = 'complete'
    new_tasks = {'coverage': coverage, 'items': list(merged.values())}
    old_wake, own_turn = record.get('wake_pending'), record.get('own_turn')
    live_completions = {tid: info for tid, info in completed.items() if info.get('generation') == generation}
    if own_turn == 'running':
        new_wake = None
    elif never_turned and not earlier_unknown and not running_any:
        new_wake = False
    elif idle_step is not None and not any(info['step'] > idle_step for info in live_completions.values()):
        new_wake = False
    elif any(info['outcome'] == 'finished' and info['step'] > latest_model_step
             and (idle_step is None or info['step'] > idle_step) for info in live_completions.values()):
        new_wake = True
    elif old_wake is True:
        new_wake = None
    else:
        new_wake = old_wake
    if new_tasks != old_tasks or new_wake != old_wake:
        record['tasks'] = new_tasks
        record['wake_pending'] = new_wake
        store.agy_put('execution', sid, record)


def _frozen_reconcile_owned(runtime, session, payload):
    store, record, sid, generation = session.store, session.record, session.sid, session.record['generation']
    source = _frozen_observe(store, record, payload)
    scan = record.setdefault('schedule_scan', {'requests': {}, 'prefix_through': None, 'live_from': None})
    sources = {entry['generation']: entry for entry in store.agy_records('source', sid)
               if type(entry.get('generation')) is int}
    for entry in agy_context.native_entries_range(store, record):
        if entry.get('generation') != generation:
            continue
        row = entry.get('normalized') or {}
        step = row.get('step_index')
        if type(step) is not int or 'tool_names' not in row:
            continue
        live_from = scan.get('live_from')
        scan['live_from'] = step if live_from is None else min(live_from, step)
        if row.get('type') == 'PLANNER_RESPONSE' and 'schedule' in (row.get('tool_names') or []):
            origin = _origin_generation(entry.get('origin_generation', entry['generation']), step, sources)
            scan['requests'].setdefault(str(step), origin)
    rows = sorted(
        (entry['normalized'] for entry in agy_context.native_entries_range(store, record)
         if entry['generation'] == generation),
        key=lambda row: row['step_index'],
    )
    session.delivery.reconcile(rows, source, incremental=False)
    _frozen_reconcile_receipts(store, record)
    _frozen_reconcile_background_tasks(store, record)
    stored = store.agy_get('source', sid, generation)
    if stored is not None and stored.get('reconciled') is not True:
        store.agy_put('source', sid, {**stored, 'reconciled': True}, generation)
    session.save()
    return source


def _frozen_context_report(store, record, delivery):
    """Frozen pre-H3.2 context_report lookup (full verified on-disk native scan)."""
    original = agy_context.latest_model_invocation
    entries = [entry for entry in agy_context.native_entries_range(store, record)
               if entry['generation'] == record['generation']
               and entry['normalized']['type'] == 'PLANNER_RESPONSE'
               and entry['normalized']['source'] == 'MODEL'
               and entry.get('status') == 'DONE']
    latest = entries[-1] if entries else None
    try:
        agy_context.latest_model_invocation = lambda *a, **k: latest
        return context_report(store, record, delivery, now=FIXED_NOW)
    finally:
        agy_context.latest_model_invocation = original


# --------------------------------------------------------------------------- Three-way twin harness

def _normalize_paths(value, root_str):
    if isinstance(value, str):
        return value.replace(root_str, '<ROOT>')
    if isinstance(value, list):
        return [_normalize_paths(item, root_str) for item in value]
    if isinstance(value, dict):
        return {k: _normalize_paths(v, root_str) for k, v in value.items()}
    return value


def _mask_for_frozen(contents, root, *, ignore_prefix_over_window=True):
    root_str = str(root)
    out = {}
    for (kind, key), body in contents.items():
        b = _normalize_paths(copy.deepcopy(body), root_str)
        if kind == 'native':
            b.pop('arrival_at', None)
        elif kind == 'source':
            b.pop('observed_at', None)
            b.pop('tail_sha256', None)
            b.pop('reconciled_through_step', None)
            b.pop('inline_awaiting_invocation', None)
            b.pop('last_model_invocation_json', None)
            if ignore_prefix_over_window and (b.get('offset') or 0) > TAIL_WINDOW:
                b.pop('prefix_sha256', None)
        elif kind == 'batch' and isinstance(b.get('native_prefix'), dict):
            np = b['native_prefix']
            np.pop('observed_at', None)
            np.pop('tail_sha256', None)
            np.pop('reconciled_through_step', None)
            np.pop('inline_awaiting_invocation', None)
            np.pop('last_model_invocation_json', None)
            if ignore_prefix_over_window and (np.get('offset') or 0) > TAIL_WINDOW:
                np.pop('prefix_sha256', None)
        elif kind == 'execution':
            mask_clock_times(b)
            b.pop('task_scan', None)
            # The frozen pre-H3.2 reference predates the unconsumed-input proof; the live leg adds it.
            b.pop('unconsumed_inputs', None)
        out[(kind, key)] = b
    return out


def _mask_for_shadow_parity(contents, root):
    root_str = str(root)
    out = {}
    for (kind, key), body in contents.items():
        b = _normalize_paths(copy.deepcopy(body), root_str)
        if kind == 'native':
            b.pop('arrival_at', None)
        elif kind == 'source':
            b.pop('observed_at', None)
            scalar = b.get('last_model_invocation_json')
            if isinstance(scalar, dict):
                scalar.pop('arrival_at', None)  # the two legs observe at different wall-clock instants
        elif kind == 'batch' and isinstance(b.get('native_prefix'), dict):
            b['native_prefix'].pop('observed_at', None)
            scalar = b['native_prefix'].get('last_model_invocation_json')
            if isinstance(scalar, dict):
                scalar.pop('arrival_at', None)  # the two legs observe at different wall-clock instants
        elif kind == 'execution':
            mask_clock_times(b)
        out[(kind, key)] = b
    return out


class Trio:
    """Three identical stores sharing one transcript file: frozen full recompute, live incremental, shadow incremental."""

    def __init__(self, tmp_path, *, native=None):
        self.tmp = tmp_path
        self.native = native or str(uuid.uuid4())
        self.sid = str(uuid.uuid4())
        self.legs = {}
        for name in ('frozen', 'live', 'shadow'):
            root = tmp_path / name
            root.mkdir()
            store = Store(root / 'store')
            rec = record_at(root, native=self.native)
            run_dir = private_dir(root / 'runs' / self.sid)
            rec.update(
                host_uuid=self.sid, execution_id='agy-' + self.sid,
                run_dir=str(run_dir), open_calls=[],
                state='ready', setup_complete=True, own_turn='idle',
                choices={'verified': True, 'native_model_id': MODEL},
                hook_coverage={'state': 'observed', 'counts': {'Stop': 1}},
                tasks={'coverage': 'unknown', 'items': []}, wake_pending=None,
                pending_inputs=[], reported_window=1048576, context_target=0.9,
                schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': None},
            )
            host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={})
            runtime = Runtime(host)
            session = Native(runtime, rec, None, None)
            runtime.sessions[self.sid] = session
            session.save()
            self.legs[name] = (root, store, runtime, session)
        self.transcript_root = tmp_path / 'native' / self.native
        self.transcript_path = self.transcript_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
        self.transcript_path.parent.mkdir(parents=True)
        self.payload = {
            'conversationId': self.native,
            'transcriptPath': str(self.transcript_path),
            'artifactDirectoryPath': str(self.transcript_root),
            'modelName': MODEL,
        }

    def close(self):
        for _, store, _, _ in self.legs.values():
            store.db.close()

    def write_rows(self, rows, tail=b''):
        self.transcript_path.write_bytes(
            b''.join((json.dumps(row, ensure_ascii=False) + '\n').encode() for row in rows) + tail)

    def apply_all(self, fn):
        """Apply an identical boundary pre-mutation (retain, prepare, receipt put, Stop) to all three stores."""
        results = {}
        for name, (root, store, runtime, session) in self.legs.items():
            results[name] = fn(name, root, store, runtime, session)
            session.save()
        return results

    def _run_shadow_reconcile(self):
        _, store, runtime, session = self.legs['shadow']
        # Run reconcile_owned on a ShadowStore over the committed SQLite snapshot and apply frames via Runtime.apply_frame
        store.db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        for _ in range(20):
            shadow = agy_shadow.ShadowStore(store.root / 'host.sqlite3')
            try:
                rec = shadow.agy_get('execution', self.sid)
                rv = shadow.records_version(self.sid)
                snapshot = copy.deepcopy(rec)
                view = agy_shadow.shadow_view(shadow, rec, self.payload)
                owner = Runtime.__new__(Runtime)
                owner.host = owner.store = owner.builder = None
                owner.sessions = {}
                owner.reconcile_owned(view)
                planned = agy_shadow.frames(shadow, view, snapshot)
                pending = bool((shadow.agy_get('source', self.sid, rec['generation']) or {}).get('pending'))
            finally:
                shadow.close()
            if not planned:
                break
            from claude_headless.antigravity import _Job
            from claude_headless.agy_observer_worker import decode_frame, encode_frame
            runtime.observer.attempts += 1
            attempt = runtime.observer.attempts
            runtime.observer.job = _Job(self.sid, session.record['generation'], attempt, 0.0)
            watch = runtime._watch(session)
            watch.attempt = attempt
            for idx, frame in enumerate(planned):
                base = {'sid': self.sid, 'generation': session.record['generation'], 'attempt': attempt,
                        'index': idx, 'last': idx == len(planned) - 1, 'records_version': rv,
                        'stat': None, 'complete': not pending, 'facts': {}}
                raw_msg = encode_frame(base, frame)
                hdr_len = int.from_bytes(raw_msg[:4], 'big')
                header = json.loads(raw_msg[8:8 + hdr_len])
                payload_bytes = raw_msg[8 + hdr_len:]
                assert runtime.apply_frame(header, payload_bytes), f'shadow frame {idx} voided'
            if not pending:
                break

    def contents(self, name):
        _, store, _, _ = self.legs[name]
        return {(kind, key): body
                for kind in agy_control.KINDS
                for _rowid, _owner, key, body in agy_reads.record_rows(store.db, kind, self.sid)}

    def step_and_assert(self):
        f_root, f_store, f_rt, f_sess = self.legs['frozen']
        _frozen_reconcile_owned(f_rt, f_sess, self.payload)
        # 2. Live incremental
        l_root, l_store, l_rt, l_sess = self.legs['live']
        l_rt.reconcile_owned(l_sess.view(self.payload))
        # 3. Shadow incremental
        self._run_shadow_reconcile()
        s_root, s_store, _, s_sess = self.legs['shadow']

        f_all = self.contents('frozen')
        l_all = self.contents('live')
        s_all = self.contents('shadow')
        lm, fm = _mask_for_frozen(l_all, l_root), _mask_for_frozen(f_all, f_root)
        assert set(lm) == set(fm), (set(lm) ^ set(fm))
        for k in sorted(lm):
            if lm[k] != fm[k]:
                lo = {k2: lm[k][k2] for k2 in lm[k] if lm[k].get(k2) != fm[k].get(k2)}
                fo = {k2: fm[k][k2] for k2 in fm[k] if fm[k].get(k2) != lm[k].get(k2)}
                raise AssertionError(f'live vs frozen diff at {k}: live={lo} frozen={fo}')
        sm, lm_exact = _mask_for_shadow_parity(s_all, s_root), _mask_for_shadow_parity(l_all, l_root)
        assert set(sm) == set(lm_exact), (set(sm) ^ set(lm_exact))
        for k in sorted(sm):
            if sm[k] != lm_exact[k]:
                so = {k2: sm[k][k2] for k2 in sm[k] if sm[k].get(k2) != lm_exact[k].get(k2)}
                lo = {k2: lm_exact[k][k2] for k2 in lm_exact[k] if lm_exact[k].get(k2) != sm[k].get(k2)}
                raise AssertionError(f'shadow vs live diff at {k}: shadow={so} live={lo}')

        # context_report equivalence (comparing semantic fields, masking source observed_at and H3.2 incremental fields)
        f_ctx = _normalize_paths(_frozen_context_report(f_store, f_sess.record, f_sess.delivery), str(f_root))
        l_ctx = _normalize_paths(context_report(l_store, l_sess.record, l_sess.delivery, now=FIXED_NOW), str(l_root))
        s_ctx = _normalize_paths(context_report(s_store, s_sess.record, s_sess.delivery, now=FIXED_NOW), str(s_root))
        for rep in (f_ctx, l_ctx, s_ctx):
            for stamp_key in ('arrival_at', 'as_of', 'age_seconds'):
                rep.pop(stamp_key, None)
            src = dict(rep['source'])
            src.pop('observed_at', None)
            src.pop('tail_sha256', None)
            src.pop('reconciled_through_step', None)
            src.pop('inline_awaiting_invocation', None)
            src.pop('last_model_invocation_json', None)
            if (src.get('offset') or 0) > TAIL_WINDOW:
                src.pop('prefix_sha256', None)
            rep['source'] = src
            # The frozen full scan keeps the raw entry's normalized row; both projections share its identity,
            # status and model, while content_texts is empty in the durable scalar.
            inv = dict(rep.get('invocation') or {})
            rep['invocation'] = {key: inv.get(key) for key in (
                'cursor', 'step_index', 'type', 'source', 'status', 'model', 'content_texts')}
        assert l_ctx == f_ctx, 'live context_report diverged from frozen full scan'
        assert s_ctx == l_ctx, 'shadow context_report diverged from live context_report'


# --------------------------------------------------------------------------- Equivalence sequences

def test_incremental_reconcile_turns_parallel_batches_and_receipts(tmp_path):
    """Multi-turn sequence with parallel tool batches, identical-text receipts, and schedule requests."""
    trio = Trio(tmp_path)
    try:
        mid1, mid2 = str(uuid.uuid4()), str(uuid.uuid4())
        trio.apply_all(lambda name, root, store, rt, sess: store.agy_put('receipt', trio.sid, {
            'message_uuid': mid1, 'generation': 1, 'rpc_id': 'rpc-1', 'submitted': 'wake', 'original': 'wake',
            'native_before_step': -1, 'accepted_at': 10, 'status': 'admitted',
            'consumed': False, 'responded': False, 'completed': False,
        }, mid1))
        rows = [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'wake'},
            model_row(1, tool_calls=[{'name': 'schedule', 'args': {'DurationSeconds': 60}}]),
            # Parallel tool batch flushing step 3 before step 2
            {'step_index': 3, 'status': 'INVALID', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'bad args'},
        ]
        trio.write_rows(rows)
        trio.step_and_assert()  # pending mid-batch; receipt 1 consumed

        # Complete parallel batch + model answer + respond to rpc-1
        rows.append({'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'ok tool'})
        rows.append(model_row(4, input_tokens=200, cache_read_tokens=50, output_tokens=15))
        trio.write_rows(rows)

        def respond_and_second(name, root, store, rt, sess):
            r1 = store.agy_get('receipt', trio.sid, mid1)
            r1.update(responded=True, response={'stopReason': 'end_turn'}, status='responded')
            store.agy_put('receipt', trio.sid, r1, mid1)
            store.agy_put('receipt', trio.sid, {
                'message_uuid': mid2, 'generation': 1, 'rpc_id': 'rpc-2', 'submitted': 'wake', 'original': 'wake',
                'native_before_step': 4, 'accepted_at': 20, 'status': 'admitted',
                'consumed': False, 'responded': False, 'completed': False,
            }, mid2)
        trio.apply_all(respond_and_second)
        trio.step_and_assert()

        # Second turn with same text 'wake' and completed receipt 1 untouched
        rows.extend([
            {'step_index': 5, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'wake'},
            model_row(6, input_tokens=320, cache_read_tokens=80, output_tokens=22),
        ])
        trio.write_rows(rows)
        trio.apply_all(lambda name, root, store, rt, sess: (
            store.agy_put('receipt', trio.sid, {
                **store.agy_get('receipt', trio.sid, mid2),
                'responded': True, 'response': {'stopReason': 'end_turn'}, 'status': 'responded',
            }, mid2),
        ))
        trio.step_and_assert()
        assert trio.legs['live'][1].agy_get('receipt', trio.sid, mid1)['completed'] is True
        assert trio.legs['live'][1].agy_get('receipt', trio.sid, mid2)['completed'] is True
        assert trio.legs['live'][3].record['schedule_scan']['requests'] == {'1': 1}
    finally:
        trio.close()


def test_incremental_reconcile_delivery_pending_inline_batch_and_checkpoint(tmp_path):
    """Inline results (before and after commit), injected batch, partial-tail pending recovery, and CHECKPOINT."""
    trio = Trio(tmp_path)
    try:
        rows = [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'go'},
            model_row(1),
            {'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'inline-A payload'},
        ]
        trio.write_rows(rows)
        # Retain inline-A BEFORE its invocation exists (will await invocation), plus a native preview result
        def seed_inline_a(name, root, store, rt, sess):
            sess.delivery.retain({
                **trio.payload, 'hookEventName': 'PostToolUse', 'stepIdx': 2,
                'toolCall': {'id': 'call-inline-a', 'name': 'mcp_workflowy_node', 'args': {}},
                'result': 'inline-A payload', 'error': '',
            }, 1)
            sess.delivery.retain({
                **trio.payload, 'hookEventName': 'PostToolUse', 'stepIdx': 2,
                'toolCall': {'id': 'call-other', 'name': 'run_command', 'args': {}},
                'result': "The tool's output was truncated due to being too long. You can find the full output "
                          f"in a file at {(trio.transcript_root / '.system_generated/steps/2/output.txt').as_uri()}.\n\n"
                          "Here is a preview with the middle of the output truncated:\npreview",
                'error': '',
            }, 2)
        out2 = trio.transcript_root / '.system_generated/steps/2/output.txt'
        out2.parent.mkdir(parents=True, exist_ok=True)
        out2.write_text('large non-workflowy preview body')
        trio.apply_all(seed_inline_a)
        trio.step_and_assert()  # inline-A awaits invocation

        # Retain inline-B AFTER step 2 is already committed, plus a large injected Workflowy result at step 3
        big_body = ('Workflowy injected payload ' + '🧭' * 10 + '\n').encode() * 30
        out3 = trio.transcript_root / '.system_generated/steps/3/output.txt'
        out3.parent.mkdir(parents=True, exist_ok=True)
        out3.write_bytes(big_body)
        rows.append({'step_index': 3, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': 'inline-B already committed'})
        trio.write_rows(rows)
        trio.step_and_assert()  # commits step 3 BEFORE inline-B is retained!

        def retain_b_and_injected(name, root, store, rt, sess):
            sess.delivery.retain({
                **trio.payload, 'hookEventName': 'PostToolUse', 'stepIdx': 3,
                'toolCall': {'id': 'call-inline-b', 'name': 'mcp_workflowy_node', 'args': {}},
                'result': 'inline-B already committed', 'error': '',
            }, 3)
            sess.delivery.retain({
                **trio.payload, 'hookEventName': 'PostToolUse', 'stepIdx': 3,
                'toolCall': {'id': 'call-injected', 'name': 'mcp_workflowy_node', 'args': {}},
                'result': "The tool's output was truncated due to being too long. You can find the full output "
                          f"in a file at {out3.as_uri()}.\n\n"
                          "Here is a preview with the middle of the output truncated:\npreview",
                'error': '',
            }, 4)
            src = sess.transcript.source()
            return sess.delivery.prepare({**trio.payload, 'hookEventName': 'PreInvocation', 'initialNumSteps': 4},
                                         'cb-1', continuity=src, watermark=10)
        prepared = trio.apply_all(retain_b_and_injected)
        inject_steps = prepared['live']['injectSteps']
        assert inject_steps

        # Partial trailing line -> pending=True on all results
        sdk_row = {'step_index': 4, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                   'content': inject_steps[0]['userMessage']}
        partial_tail = (json.dumps(sdk_row) + '\n').encode()[:-3]
        trio.write_rows(rows, tail=partial_tail)
        trio.step_and_assert()  # pending=True

        # Complete injected chunks + consuming model invocation -> delivered (pending clears!)
        for idx, msg in enumerate(inject_steps):
            rows.append({'step_index': 4 + idx, 'status': 'DONE', 'type': 'USER_INPUT',
                         'source': 'SYSTEM_SDK', 'content': msg['userMessage']})
        rows.append(model_row(len(rows), input_tokens=500, cache_read_tokens=100, output_tokens=30))
        trio.write_rows(rows)
        trio.step_and_assert()  # both inline-A, inline-B and injected batch are delivered!

        live_store = trio.legs['live'][1]
        states = {r['tool_call_id']: r['state'] for r in live_store.agy_records('result', trio.sid)}
        assert states['call-inline-a'] == 'delivered'
        assert states['call-inline-b'] == 'delivered'
        assert states['call-injected'] == 'delivered'

        # CHECKPOINT after proved consumption preserves delivered state and updates residency to summary only!
        rows.append({'step_index': len(rows), 'status': 'DONE', 'type': 'CHECKPOINT', 'source': 'SYSTEM', 'content': 'cp'})
        rows.append(model_row(len(rows), input_tokens=90, cache_read_tokens=10, output_tokens=5))
        trio.write_rows(rows)
        trio.step_and_assert()
        results_after = {r['tool_call_id']: r for r in live_store.agy_records('result', trio.sid)}
        for call_id in ('call-inline-a', 'call-inline-b', 'call-injected'):
            assert results_after[call_id]['state'] == 'delivered'
            assert results_after[call_id]['residency'] == 'summary only'

        # Pre-consumption CHECKPOINT (between inline boundary and consuming invocation) still marks compacted!
        inline_c_step = len(rows)
        rows.append({'step_index': inline_c_step, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': 'inline-C pre-checkpoint'})
        trio.write_rows(rows)
        trio.apply_all(lambda name, root, store, rt, sess: sess.delivery.retain({
            **trio.payload, 'hookEventName': 'PostToolUse', 'stepIdx': inline_c_step,
            'toolCall': {'id': 'call-inline-c', 'name': 'mcp_workflowy_node', 'args': {}},
            'result': 'inline-C pre-checkpoint', 'error': '',
        }, 5))
        trio.step_and_assert()  # inline-C enters awaiting_set
        rows.append({'step_index': len(rows), 'status': 'DONE', 'type': 'CHECKPOINT', 'source': 'SYSTEM', 'content': 'cp2'})
        trio.write_rows(rows)
        trio.step_and_assert()  # checkpoint lands in separate increment before invocation
        rows.append(model_row(len(rows), input_tokens=95, cache_read_tokens=10, output_tokens=5))
        trio.write_rows(rows)
        trio.step_and_assert()  # consuming invocation arrives after intervening checkpoint -> compacted
        results_c = {r['tool_call_id']: r for r in live_store.agy_records('result', trio.sid)}
        assert results_c['call-inline-c']['state'] == 'compacted'
        assert results_c['call-inline-c']['residency'] == 'summary only'
        assert 'delivered_at_invocation' not in results_c['call-inline-c']
    finally:
        trio.close()


def test_incremental_reconcile_background_tasks_and_wakes(tmp_path):
    """Async start sealing, task completion, wake_pending transitions, and Stop(fullyIdle=True)."""
    trio = Trio(tmp_path, native='00000000-0000-4000-8000-000000000001')
    try:
        all_rows = background_rows()
        # Step 1: up through task-17 running (step 19)
        trio.write_rows(all_rows[:20])
        trio.step_and_assert()
        assert any(t['id'].endswith('/task-17') and t['state'] == 'running'
                   for t in trio.legs['live'][3].record['tasks']['items'])

        # Step 2: task completion lands -> wake_pending=True
        trio.write_rows(all_rows)
        trio.step_and_assert()
        assert trio.legs['live'][3].record['tasks']['items'] == []

        # Step 3: Stop(fullyIdle=True)
        trio.apply_all(lambda name, root, store, rt, sess: sess.record.update(
            own_turn='idle', fully_idle=True, fully_idle_step=sess.transcript.source().get('last_step', -1),
            tasks={'coverage': 'complete', 'items': []}, tasks_cleared={}, wake_pending=False))
        trio.step_and_assert()
        assert trio.legs['live'][3].record['wake_pending'] is False
    finally:
        trio.close()


def test_tail_window_over_64kib_and_bounded_context_and_receipt_reads(tmp_path, monkeypatch):
    """Over 64 KiB: observe re-proves the whole committed prefix before extending it, detects tail tampering,
    and context_report reads no transcript bytes and decodes no historical native entry or receipt."""
    trio = Trio(tmp_path)
    try:
        # 20 rows * ~6 KiB = ~120 KiB (> TAIL_WINDOW = 65536)
        rows = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'start'}]
        for step in range(1, 20):
            rows.append(model_row(step, content=f'step-{step:03d}-' + ('A' * 6000),
                                  input_tokens=100 + step, cache_read_tokens=10, output_tokens=5))
        trio.write_rows(rows)
        trio.step_and_assert()

        # Append 1 new row and measure bytes read + native/receipt records decoded on live store
        live_store = trio.legs['live'][1]
        live_rt = trio.legs['live'][2]
        live_sess = trio.legs['live'][3]
        # Seed 50 completed historical receipts so receipt scan would stand out if full
        with live_store.batch():
            for i in range(50):
                mid = str(uuid.uuid4())
                live_store.agy_put('receipt', trio.sid, {
                    'message_uuid': mid, 'generation': 1, 'rpc_id': f'old-rpc-{i}',
                    'submitted': f'old {i}', 'original': f'old {i}', 'native_before_step': -1,
                    'accepted_at': i, 'status': 'completed', 'consumed': True, 'responded': True, 'completed': True,
                }, mid)

        rows.append(model_row(20, content='new-step-20', input_tokens=999, cache_read_tokens=1, output_tokens=7))
        trio.write_rows(rows)
        total_size = trio.transcript_path.stat().st_size
        assert total_size > TAIL_WINDOW + 40000

        reads, decoded = [], {'native_entries': 0, 'receipt': 0}
        orig_open, orig_records, orig_get = Path.open, live_store.agy_records, live_store.agy_get
        orig_entries = agy_context.native_entries_range

        class SpyFile:
            def __init__(self, f):
                self._f = f
            def __enter__(self):
                self._f.__enter__()
                return self
            def __exit__(self, *a):
                return self._f.__exit__(*a)
            def __getattr__(self, n):
                return getattr(self._f, n)
            def read(self, *a):
                data = self._f.read(*a)
                reads.append(len(data))
                return data

        def spy_open(p, mode='r', *a, **k):
            f = orig_open(p, mode, *a, **k)
            return SpyFile(f) if p == trio.transcript_path and mode == 'rb' else f

        def spy_records(kind, sid=None):
            res = orig_records(kind, sid)
            if kind == 'receipt':
                decoded[kind] += len(res)
            return res

        def spy_get(kind, sid, key=''):
            res = orig_get(kind, sid, key)
            if kind == 'receipt' and res is not None:
                decoded[kind] += 1
            return res

        def spy_entries(store, record, **kwargs):
            decoded['native_entries'] += 1
            return orig_entries(store, record, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(Path, 'open', spy_open)
            mp.setattr(live_store, 'agy_records', spy_records)
            mp.setattr(live_store, 'agy_get', spy_get)
            mp.setattr(agy_context, 'native_entries_range', spy_entries)
            live_rt.reconcile_owned(live_sess.view(trio.payload))
            observe_reads = sum(reads)
            reads.clear()
            rep = context_report(live_store, live_sess.record, live_sess.delivery, now=FIXED_NOW)
            report_reads = list(reads)

        # Any append forces a fresh full-prefix proof (the witnesses alone cannot see a same-length rewrite).
        assert observe_reads >= total_size - 1024, (observe_reads, total_size)
        assert report_reads == [], report_reads  # context_report reads no transcript bytes
        assert decoded['native_entries'] == 0, decoded  # no stored-body/committed-prefix re-read
        assert decoded['receipt'] == 0, decoded  # 0 of the 50 completed receipts decoded!
        assert rep['ok'] is True and rep['occupancy'] == 1000

        # Tamper inside the last 64 KiB tail window -> continuity_lost=True!
        raw = bytearray(trio.transcript_path.read_bytes())
        raw[-200] ^= 0x01
        trio.transcript_path.write_bytes(bytes(raw))
        lost = live_rt.reconcile_owned(live_sess.view(trio.payload))
        assert lost['continuity_lost'] is True and lost['prefix_ok'] is False
    finally:
        trio.close()
