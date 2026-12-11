"""Host line A working-store lifetime proofs (contract [ap:DFA71G] rev 2 §9.2):
1. Closed-stream collection (100 vs 10,000 deltas, inline + file), unsafe-message preservation,
   untagged historical transient classification (zero UPDATE on doomed deltas), kill-point idempotency,
   and group durability fence.
2. Thinking-token coalescing matching real App _observe_activity completed endpoint (zero content-delta
   representatives), multi-block rebuild + inline return, and real SQLite online backup restore without
   rows.sqlite3 (sufficient, missing, and short raw).
3. Mixed row_parts collection, complete idle legacy-only seeding + commit holds + rows-file loss +
   interrupted legacy deletion + inline return, real SOCK_SEQPACKET <= 61,440-byte candidate paging,
   candidate_oversize / candidate_key_unavailable, and MSG_TRUNC / malformed packet receive failures on
   both _Link._from_projector and reader._Child._from_child.
4. event_head non-retreat, per-sid local revision isolation, held Reader subscribe wake on own revision/loss
   only, coded event_not_retained / raw_unavailable (core/Reader envelope & RowsSource 502), ENODATA 410
   short-read with source_complete=False, and generic non-public OSError.
5. Combined R4 post-collection collect -> History capture -> forget -> History-only/restore preservation
   of program hierarchy and permanent message, tool, session, and program favorite keys.

All fixtures are isolated temporary stores and raw files; never reads live state.
"""
from __future__ import annotations

import asyncio
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import sys
from types import SimpleNamespace
import uuid

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PANE_DIR = REPO_ROOT / 'transcription-pane'
if str(PANE_DIR) not in sys.path:
    sys.path.insert(0, str(PANE_DIR))

import item_keys
import history_trim as t
import oc_history as h
from oc_pins import SessionPins
from claude_headless import projector, reader, syncer
from claude_headless.errors import (EVENT_NOT_RETAINED, RAW_UNAVAILABLE,
                                    error_code, failure_envelope)
from claude_headless.host import Host
from claude_headless.lexical import ReaderError, parse_record
from claude_headless.rows import (MemoryRows, RowProjector, RowsSource, SqliteRows,
                                  backfill_rows_page, project_through, replay_complete,
                                  retirement_plan, stream_header)
from claude_headless.store import FORGET_TABLES, Store, _stream_retired, private_dir
from test_claude_headless_host import auth, builder, until
from test_claude_projector_identity import close as close_host, host_in, project as run_projector
from test_oc_history import FakeSources, archive_and_export, fake_oc_delete, jsonl, record as tx_record


# --------------------------------------------------------------------------------------------- helpers

def seed_mark_store(when=0.0):
    """This test's own migrated engine mark store (W5-A): the session and program stars the favorite checks
    below now answer from. Fixture admission records migrated_at through the engine's own test hook;
    production still admits only the one-time import."""
    from engine.mark import MarkStore, schema
    from engine.store import Store
    with Store.open() as store:
        schema.ensure(store)
        return MarkStore(store, clock=lambda: when).mark_migrated_for_test(ts=when)


def _write_frame(store: Store, sid: str, gen: int, frame: dict, *,
                 tagged: bool = True, stamp: float | None = None,
                 file_handle=None, offset_box: list[int] | None = None) -> str:
    text = json.dumps(frame, ensure_ascii=False, separators=(',', ':'))
    raw = (text + '\n').encode('utf-8')
    detail = {k: frame.get(k) for k in ('type', 'subtype', 'uuid', 'session_id', 'parent_tool_use_id')}
    if tagged:
        detail['source_index'] = stream_header(text, frame)
    if file_handle is not None and offset_box is not None:
        offset = offset_box[0]
        file_handle.write(raw)
        offset_box[0] += len(raw)
        return store.event(sid, gen, 'native_frame', detail, 'stdout', offset, len(raw), stamp, _frame=raw)
    private_dir(store.path(sid, gen, 'stdout').parent)
    with store.batch():
        offset = store.append_bytes(sid, gen, 'stdout', raw)
        return store.event(sid, gen, 'native_frame', detail, 'stdout', offset, len(raw), stamp, _frame=raw)


def _emit_closed_stream(store: Store, sid: str, gen: int, msg_id: str, delta_count: int, *,
                        tagged: bool = True, scope_parent: str | None = None,
                        stop_before_final: bool = False, base_time: float = 1800000000.0) -> dict:
    """Emit one complete multi-block streamed assistant turn (thinking + text + tool_use)."""
    t = base_time
    stdout_path = store.path(sid, gen, 'stdout')
    private_dir(stdout_path.parent)
    offset_box = [stdout_path.stat().st_size if stdout_path.exists() else 0]
    cursors = {}

    def wrap_stream(inner: dict) -> dict:
        ev = {'type': 'stream_event', 'event': inner}
        if scope_parent is not None:
            ev['parent_tool_use_id'] = scope_parent
        return ev

    with stdout_path.open('ab') as fh, store.batch():
        def emit(frame: dict) -> str:
            nonlocal t
            t += 0.01
            return _write_frame(store, sid, gen, frame, tagged=tagged, stamp=t,
                                file_handle=fh, offset_box=offset_box)

        cursors['start'] = emit(wrap_stream({'type': 'message_start', 'message': {'id': msg_id, 'role': 'assistant'}}))
        # Block 0: thinking
        emit(wrap_stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}}))
        in_n = min(30, max(3, delta_count // 3))
        rem = max(2, delta_count - in_n)
        th_n = rem // 2
        tx_n = rem - th_n
        for i in range(th_n):
            c = emit(wrap_stream({'type': 'content_block_delta', 'index': 0,
                                  'delta': {'type': 'thinking_delta', 'thinking': f't{i} '}}))
            if i == 0:
                cursors['first_delta'] = c
            if i % max(1, th_n // 3) == 0:
                nt = {'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 10 + i}
                if scope_parent is not None:
                    nt['parent_tool_use_id'] = scope_parent
                emit(nt)
        emit(wrap_stream({'type': 'content_block_delta', 'index': 0,
                          'delta': {'type': 'signature_delta', 'signature': 'sig-abc'}}))
        cursors['stop_thinking'] = emit(wrap_stream({'type': 'content_block_stop', 'index': 0}))

        # Block 1: text
        emit(wrap_stream({'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}}))
        for i in range(tx_n):
            emit(wrap_stream({'type': 'content_block_delta', 'index': 1,
                              'delta': {'type': 'text_delta', 'text': f'w{i} '}}))
        cursors['stop_text'] = emit(wrap_stream({'type': 'content_block_stop', 'index': 1}))

        # Block 2: tool_use with input_json_delta
        call_id = f'toolu_{msg_id}'
        emit(wrap_stream({'type': 'content_block_start', 'index': 2,
                          'content_block': {'type': 'tool_use', 'id': call_id, 'name': 'Read', 'input': {}}}))
        emit(wrap_stream({'type': 'content_block_delta', 'index': 2,
                          'delta': {'type': 'input_json_delta', 'partial_json': '{"file_path":"'}}))
        for i in range(max(0, in_n - 2)):
            emit(wrap_stream({'type': 'content_block_delta', 'index': 2,
                              'delta': {'type': 'input_json_delta', 'partial_json': 'a'}}))
        emit(wrap_stream({'type': 'content_block_delta', 'index': 2,
                          'delta': {'type': 'input_json_delta', 'partial_json': '"}}'[0:2]}}))
        cursors['stop_tool'] = emit(wrap_stream({'type': 'content_block_stop', 'index': 2}))

        emit(wrap_stream({'type': 'message_delta', 'delta': {'stop_reason': 'tool_use'}, 'usage': {'output_tokens': 42}}))

        finals = [
            {'type': 'assistant', 'uuid': f'{msg_id}-b0', 'session_id': sid,
             **({'parent_tool_use_id': scope_parent} if scope_parent else {}),
             'message': {'id': msg_id, 'role': 'assistant',
                         'content': [{'type': 'thinking', 'thinking': 'full thought', 'signature': 'sig-abc'}]}},
            {'type': 'assistant', 'uuid': f'{msg_id}-b1', 'session_id': sid,
             **({'parent_tool_use_id': scope_parent} if scope_parent else {}),
             'message': {'id': msg_id, 'role': 'assistant',
                         'content': [{'type': 'text', 'text': 'final answer prose'}]}},
            {'type': 'assistant', 'uuid': f'{msg_id}-b2', 'session_id': sid,
             **({'parent_tool_use_id': scope_parent} if scope_parent else {}),
             'message': {'id': msg_id, 'role': 'assistant',
                         'content': [{'type': 'tool_use', 'id': call_id, 'name': 'Read',
                                      'input': {'file_path': '/fixture/path'}}]}},
        ]
        if stop_before_final:
            cursors['message_stop'] = emit(wrap_stream({'type': 'message_stop'}))
            for idx_f, fr in enumerate(finals):
                cursors[f'final_{idx_f}'] = emit(fr)
        else:
            for idx_f, fr in enumerate(finals):
                cursors[f'final_{idx_f}'] = emit(fr)
            cursors['message_stop'] = emit(wrap_stream({'type': 'message_stop'}))
        fh.flush()
    return cursors


def _run_inline_project(store: Store, sid: str) -> None:
    backend = SqliteRows(store, sid)
    with store.batch():
        if backend.state() is None:
            backend.data['status'] = 'queued'
            backend.save()
    while True:
        backend = backfill_rows_page(store, sid, backend)
        if backend.data['status'] in ('complete', 'unreadable'):
            break


def _drain_inline_maintenance(host: Host, sid: str | None = None) -> dict:
    total_removed = 0
    for _ in range(300):
        res = asyncio.run(host.maintain_working_store(limit=250))
        total_removed += res.get('events_removed', 0)
        st = host.store.working_store_status(sid)
        in_prog = st['backlog'].get('in_progress') if sid is not None else st['backlog'].get('in_progress_sessions')
        if res.get('events_removed', 0) == 0 and host._ws_after is None and not in_prog:
            break
    return {'events_removed': total_removed}


# --------------------------------------------------------------------------------------------- Test 1

def test_closed_stream_collection_and_untagged_history_safety(tmp_path, monkeypatch):
    """Contract §6.4 & §9.2: equal retained count for 100 vs 10,000 deltas in inline & file modes;
    unsafe/unfinalized streams untouched; untagged historical transient classification with zero UPDATE
    on doomed deltas and raw reads only for untagged walks; kill-point idempotency & group durability fence."""
    # 1. Equal-boundary 100 vs 10,000 deltas in BOTH inline and file modes.
    for mode in ('inline', 'file'):
        retained_counts = {}
        for delta_n in (100, 10_000):
            root = tmp_path / f'{mode}-{delta_n}'
            host = host_in(root, mode)
            try:
                sid = str(uuid.uuid4())
                host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                                 'generation': 1, 'state': 'ready', 'owner': 'host'})
                with host.store.batch():
                    host.store.event(sid, 1, 'stdin_intent', {'message_uuid': 'u-1'})
                cursors = _emit_closed_stream(host.store, sid, 1, 'msg-1', delta_n, tagged=True)
                with host.store.batch():
                    host.store.event(sid, 1, 'stdin_written', {'intent_kind': 'user', 'message_uuid': 'u-1'})
                if mode == 'inline':
                    _run_inline_project(host.store, sid)
                    # Spy on Store.path / Store.raw: tagged ingress retirement opens ZERO raw frames!
                    raw_reads = []
                    orig_path = host.store.path
                    monkeypatch.setattr(host.store, 'path', lambda *a, **kw: (raw_reads.append((a, kw)), orig_path(*a, **kw))[1])
                    _drain_inline_maintenance(host, sid)
                    assert raw_reads == [], f'tagged ingress must not read raw: {len(raw_reads)}'
                else:
                    run_projector(host, events_from=0)
                    # Build candidates from Projector directly and retire via Store.retire_stream_batch
                    proj = projector._Projector(host.root, {'events_from': 0})
                    proj.open()
                    try:
                        page = proj.working_store_candidates(after=None, limit=250)
                        assert len(page['candidates']) == 1
                        cand = page['candidates'][0]
                    finally:
                        proj.close()
                    raw_reads = []
                    orig_path = host.store.path
                    monkeypatch.setattr(host.store, 'path', lambda *a, **kw: (raw_reads.append((a, kw)), orig_path(*a, **kw))[1])
                    while True:
                        r = host.store.retire_stream_batch(cand, limit=250)
                        if r['status'] == 'complete':
                            break
                    assert raw_reads == []

                retained = host.store.db.execute(
                    'SELECT seq, kind, detail FROM events WHERE sid=? ORDER BY seq', (sid,)).fetchall()
                retained_counts[delta_n] = len(retained)
                # All operating events survive.
                kinds = [r['kind'] for r in retained]
                assert 'stdin_intent' in kinds and 'stdin_written' in kinds
                # Only the tool_use block_stop (whose input_json_deltas left) has deltas_collected=True!
                stop_tool_seq = int(cursors['stop_tool'].rsplit(':', 1)[1])
                stop_text_seq = int(cursors['stop_text'].rsplit(':', 1)[1])
                stop_th_seq = int(cursors['stop_thinking'].rsplit(':', 1)[1])
                by_seq = {r['seq']: json.loads(r['detail']) for r in retained}
                assert by_seq[stop_tool_seq].get('working_store') == {'schema': 1, 'deltas_collected': True}
                assert 'working_store' not in by_seq[stop_text_seq]
                assert 'working_store' not in by_seq[stop_th_seq]
                status = host.store.working_store_status(sid)
                assert status['counters']['deltas_removed'] >= delta_n
                assert status['revision'] >= 1
            finally:
                close_host(host)
        assert retained_counts[100] == retained_counts[10_000], (mode, retained_counts)

    # 2. Unsafe / unfinalized messages stay completely untouched with exact active fragments.
    unsafe_host = host_in(tmp_path / 'unsafe', 'inline')
    try:
        sid = str(uuid.uuid4())
        unsafe_host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                                'generation': 1, 'state': 'ready', 'owner': 'host'})
        # (a) unfinished stream (no stop, no final)
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': 'm-unfin', 'role': 'assistant'}}})
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}})
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'alive'}}})
        # (b) overlapping message_start before m-unfin ended (triggers conflict) + (c) unmatched final
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': 'm-overlap', 'role': 'assistant'}}})
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}})
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'text_delta', 'text': 'partial'}}})
        _write_frame(unsafe_host.store, sid, 1, {'type': 'assistant', 'uuid': 'u-unmatched', 'session_id': sid,
            'message': {'id': 'm-different', 'role': 'assistant', 'content': [{'type': 'text', 'text': 'other'}]}})
        # (d) stop-only stream (message_stop without matching final)
        _write_frame(unsafe_host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'message_stop'}})
        # (e) final-only assistant (no stream_event)
        _write_frame(unsafe_host.store, sid, 1, {'type': 'assistant', 'uuid': 'u-final-only', 'session_id': sid,
            'message': {'id': 'm-final-only', 'role': 'assistant', 'content': [{'type': 'text', 'text': 'plain'}]}})
        # (f) interrupted stream (new gen, block_stop without final)
        _write_frame(unsafe_host.store, sid, 2, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': 'm-interrupted', 'role': 'assistant'}}})
        _write_frame(unsafe_host.store, sid, 2, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}}})
        _write_frame(unsafe_host.store, sid, 2, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'cut off'}}})
        _write_frame(unsafe_host.store, sid, 2, {'type': 'stream_event', 'event': {
            'type': 'content_block_stop', 'index': 0}})

        _run_inline_project(unsafe_host.store, sid)
        before_count = unsafe_host.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        res = _drain_inline_maintenance(unsafe_host)
        after_count = unsafe_host.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid,)).fetchone()[0]
        assert res['events_removed'] == 0 and after_count == before_count
        # Active partial fragments remain intact and decodable.
        rows = [SqliteRows.decode(r[0], unsafe_host.store, sid) for r in
                unsafe_host.store.db.execute('SELECT body FROM rows WHERE sid=? ORDER BY ordinal', (sid,))]
        assert any(r.get('text_parts') for r in rows)
        assert any(any(t.get('parts') for t in (r.get('thinking') or {}).values()) for r in rows)
    finally:
        close_host(unsafe_host)

    # 3. Untagged historical recording: transient classification, ZERO UPDATE on doomed deltas, raw reads ONLY
    #    for untagged historical walks, plus multi-slice kill-point idempotency & stream_ends non-retreat.
    hist_root = tmp_path / 'historical'
    hist_host = host_in(hist_root, 'inline')
    try:
        sid = str(uuid.uuid4())
        hist_host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                              'generation': 1, 'state': 'exited', 'owner': 'gone'})
        cursors = _emit_closed_stream(hist_host.store, sid, 1, 'msg-hist', 24, tagged=False)
        _run_inline_project(hist_host.store, sid)
        # Simulate pre-U01 committed row lacking stream_stop_cursor/closed_through.
        with hist_host.store.batch():
            rrow = hist_host.store.db.execute(
                'SELECT origin, body FROM rows WHERE sid=? AND origin=?', (sid, cursors['start'])).fetchone()
            body = json.loads(rrow['body'])
            body.pop('stream_stop_cursor', None)
            body.pop('closed_through', None)
            hist_host.store.db.execute('UPDATE rows SET body=? WHERE sid=? AND origin=?',
                                       (json.dumps(body, ensure_ascii=False), sid, cursors['start']))
        state = SqliteRows(hist_host.store, sid).state()
        plan = retirement_plan(body, state, {'store': hist_host.store.identity, 'store_epoch': '0', 'sid': sid})
        assert plan is not None and plan['closed_through'] is None and plan['scan_bound'] == state['built_through']

        ends_before = dict(hist_host.store.db.execute(
            'SELECT stream, end FROM stream_ends WHERE sid=?', (sid,)).fetchall())

        # Trace SQLite statements & Store.raw calls during bounded multi-slice retirement + simulated crash/reopen.
        sql_updates = []
        raw_hits = []
        stop_tool_seq = int(cursors['stop_tool'].rsplit(':', 1)[1])

        def trace_cb(sql):
            if sql.lstrip().upper().startswith('UPDATE EVENTS'):
                sql_updates.append(sql)

        hist_host.store.db.set_trace_callback(trace_cb)
        orig_path = hist_host.store.path
        monkeypatch.setattr(hist_host.store, 'path', lambda *a, **kw: (raw_hits.append(a), orig_path(*a, **kw))[1])

        # Slice 1 (limit=5) -> simulates bounded progress before crash.
        r1 = hist_host.store.retire_stream_batch(plan, limit=5)
        assert r1['status'] == 'in_progress' and r1['events_removed'] > 0
        # Simulate process crash/restart by closing & reopening Store, then finishing with limit=5.
        hist_host.store.db.set_trace_callback(None)
        close_host(hist_host)

        hist_host = host_in(hist_root, 'inline')
        hist_host.store.db.set_trace_callback(trace_cb)
        orig_path2 = hist_host.store.path
        monkeypatch.setattr(hist_host.store, 'path', lambda *a, **kw: (raw_hits.append(a), orig_path2(*a, **kw))[1])
        total_removed = r1['events_removed']
        for _ in range(20):
            rk = hist_host.store.retire_stream_batch(plan, limit=5)
            total_removed += rk['events_removed']
            if rk['status'] == 'complete':
                break
        assert rk['status'] == 'complete'
        # Re-running retire_stream_batch after completion is an exact idempotent no-op!
        r_dup = hist_host.store.retire_stream_batch(plan, limit=250)
        assert r_dup['status'] == 'complete' and r_dup['events_removed'] == 0
        hist_host.store.db.set_trace_callback(None)

        # Negative SQLite trace check: zero UPDATE events on doomed deltas (at most 1 UPDATE on stop_tool_seq!).
        assert len(sql_updates) <= 1, sql_updates
        assert len(raw_hits) > 0  # Untagged historical events classified transiently from raw.
        # Counters counted once (no double counting across restart).
        ws_stat = hist_host.store.working_store_status(sid)
        assert ws_stat['counters']['events_removed'] == total_removed
        assert dict(hist_host.store.db.execute(
            'SELECT stream, end FROM stream_ends WHERE sid=?', (sid,)).fetchall()) == ends_before
        assert json.loads(hist_host.store.db.execute(
            'SELECT detail FROM events WHERE seq=?', (stop_tool_seq,)).fetchone()[0])['working_store'] == {
                'schema': 1, 'deltas_collected': True}

        # Repeat passes after completion must NOT re-open historical raw files (both direct & maintain_working_store).
        raw_after = []
        orig_path3 = hist_host.store.path
        monkeypatch.setattr(hist_host.store, 'path', lambda *a, **kw: (raw_after.append(a), orig_path3(*a, **kw))[1])
        r_again = hist_host.store.retire_stream_batch(plan, limit=250)
        assert r_again['status'] == 'complete' and r_again['events_removed'] == 0 and r_again['reason'] == 'already_retired'
        for _ in range(3):
            m_idle = asyncio.run(hist_host.maintain_working_store(limit=250))
            assert m_idle['status'] == 'ok' and m_idle['events_removed'] == 0
        assert raw_after == [], f'completed historical stream must not reopen raw files: {raw_after}'
    finally:
        close_host(hist_host)

    # 3b. Outcome 2a/2b/2c: short fetched page with early stop(), two closed streams on one sid (no in_progress clobber),
    #     and deadline midway through a candidate page / deferred legacy deletion (never advance past unprocessed entries).
    edge_root = tmp_path / 'retire-edges'
    edge_host = host_in(edge_root, 'inline')
    try:
        sid_e = str(uuid.uuid4())
        edge_host.store.put('sessions', sid_e, {'native_uuid': sid_e, 'execution_id': 'cc-' + sid_e,
                                                'generation': 1, 'state': 'ready', 'owner': 'host'})
        # (a) Short fetched page (< limit=250) interrupted mid-stream by stop() callback on BOTH closed_through!=None
        #     and untagged closed_through=None: must preserve in_progress, input_delta_blocks, and last_thinking_seq!
        for idx_case, (tagged_flag, strip_closed) in enumerate(((True, False), (False, True))):
            c_short = _emit_closed_stream(edge_host.store, sid_e, 1, f'msg-short-{idx_case}', 18,
                                          tagged=tagged_flag, base_time=1800000100.0 + idx_case * 10)
            _run_inline_project(edge_host.store, sid_e)
            rbody = json.loads(edge_host.store.db.execute(
                'SELECT body FROM rows WHERE sid=? AND origin=?', (sid_e, c_short['start'])).fetchone()[0])
            if strip_closed:
                rbody.pop('stream_stop_cursor', None)
                rbody.pop('closed_through', None)
                with edge_host.store.batch():
                    edge_host.store.db.execute('UPDATE rows SET body=? WHERE sid=? AND origin=?',
                                               (json.dumps(rbody, ensure_ascii=False), sid_e, c_short['start']))
            plan_s = retirement_plan(rbody, SqliteRows(edge_host.store, sid_e).state(),
                                     {'store': edge_host.store.identity, 'store_epoch': '0', 'sid': sid_e})
            assert plan_s is not None
            stop_tool_seq_s = int(c_short['stop_tool'].rsplit(':', 1)[1])
            # Break RIGHT BEFORE stop_tool_seq_s (after input_json_deltas were deleted!) on a short page (< 250).
            rs1 = edge_host.store.retire_stream_batch(
                plan_s, limit=250, stop=lambda ev_row, target=stop_tool_seq_s: ev_row['seq'] >= target)
            assert rs1['status'] == 'in_progress' and rs1['next'] is not None
            prog_s = edge_host.store._working_store_row(sid_e)['in_progress']
            assert prog_s is not None and prog_s['origin'] == c_short['start']
            assert 2 in prog_s['input_delta_blocks']
            # Resume to completion: stop_tool_seq_s MUST receive deltas_collected=True!
            rs2 = edge_host.store.retire_stream_batch(plan_s, limit=250)
            assert rs2['status'] == 'complete'
            assert edge_host.store._working_store_row(sid_e)['in_progress'] is None
            stop_detail = json.loads(edge_host.store.db.execute(
                'SELECT detail FROM events WHERE seq=?', (stop_tool_seq_s,)).fetchone()[0])
            assert stop_detail.get('working_store') == {'schema': 1, 'deltas_collected': True}

        # (b) Two closed streams on ONE sid (large A + small B): direct call on B defers without clobbering A's
        #     in_progress, and Host.maintain_working_store with a mid-page deadline finishes A then B without losing
        #     either stream's deltas_collected marker or skipping B.
        sid_two = str(uuid.uuid4())
        edge_host.store.put('sessions', sid_two, {'native_uuid': sid_two, 'execution_id': 'cc-' + sid_two,
                                                  'generation': 1, 'state': 'ready', 'owner': 'host'})
        c_big = _emit_closed_stream(edge_host.store, sid_two, 1, 'msg-two-a', 320, tagged=True, base_time=1800000200.0)
        c_sml = _emit_closed_stream(edge_host.store, sid_two, 1, 'msg-two-b', 18, tagged=True, base_time=1800000300.0)
        c_trd = _emit_closed_stream(edge_host.store, sid_two, 1, 'msg-two-c', 18, tagged=True, base_time=1800000400.0)
        _run_inline_project(edge_host.store, sid_two)
        st_two = SqliteRows(edge_host.store, sid_two).state()
        plan_big = retirement_plan(
            json.loads(edge_host.store.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?',
                                                  (sid_two, c_big['start'])).fetchone()[0]),
            st_two, {'store': edge_host.store.identity, 'store_epoch': '0', 'sid': sid_two})
        plan_sml = retirement_plan(
            json.loads(edge_host.store.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?',
                                                  (sid_two, c_sml['start'])).fetchone()[0]),
            st_two, {'store': edge_host.store.identity, 'store_epoch': '0', 'sid': sid_two})
        # Direct Store guard: start A past block 2's first input_json_delta, then try B directly -> deferred!
        stop_big_seq = int(c_big['stop_tool'].rsplit(':', 1)[1])
        r_a1 = edge_host.store.retire_stream_batch(
            plan_big, limit=250, stop=lambda ev, target=stop_big_seq: ev['seq'] >= target)
        assert r_a1['status'] == 'in_progress'
        prog_before_b = dict(edge_host.store._working_store_row(sid_two)['in_progress'])
        assert prog_before_b['origin'] == c_big['start']
        r_b_def = edge_host.store.retire_stream_batch(plan_sml, limit=250)
        assert r_b_def['status'] == 'deferred' and r_b_def['reason'] == 'other_stream_in_progress'
        assert edge_host.store._working_store_row(sid_two)['in_progress'] == prog_before_b

        # Now run maintain_working_store with a controlled clock that expires midway through the 3-candidate page:
        # Pass 1 cuts after 1 retire_stream_batch call on A (still in_progress -> _ws_after stays None, before A).
        # Pass 2 finishes A and cuts right before B starts (_ws_after == key(A), NEVER skipping B/C!).
        # Pass 3 (normal clock) finishes B and C cleanly, with deltas_collected preserved on all 3 streams!
        retire_calls = []
        orig_retire = edge_host.store.retire_stream_batch
        orig_mono = edge_host.monotonic

        def spy_retire(cand, **kw):
            res = orig_retire(cand, **kw)
            retire_calls.append((cand['origin'], res['status']))
            return res

        monkeypatch.setattr(edge_host.store, 'retire_stream_batch', spy_retire)
        # Pass 1: expire after 1 retire_stream_batch call (A finishes slice 2 or stays in_progress).
        # First make sure A has >250 events remaining? Wait: A had 320 deltas + ~20 events, r_a1 stopped at stop_tool_seq
        # (past delta 320!), so A has <20 events left and finishes in 1 call -> then deadline expires BEFORE B starts!
        monkeypatch.setattr(edge_host, 'monotonic', lambda: 10.0 if len(retire_calls) >= 1 else 0.0)
        m1 = asyncio.run(edge_host.maintain_working_store(limit=250))
        assert m1['status'] == 'ok'
        assert len(retire_calls) == 1 and retire_calls[0] == (c_big['start'], 'complete')
        # Page was cut by deadline right after A completed: _ws_after MUST equal A's key (NOT None and NOT skipping B/C)!
        assert edge_host._ws_after is not None and edge_host._ws_after[0] == sid_two and edge_host._ws_after[3] == c_big['start']
        # Restore normal clock: next pass starts at B (skipping A via _ws_after) and finishes BOTH B and C!
        monkeypatch.setattr(edge_host, 'monotonic', orig_mono)
        m2 = asyncio.run(edge_host.maintain_working_store(limit=250))
        assert m2['status'] == 'ok' and m2['events_removed'] > 0
        assert edge_host._ws_after is None
        monkeypatch.setattr(edge_host.store, 'retire_stream_batch', orig_retire)
        cands_final, _, _, _, _ = edge_host._inline_working_store_candidates(after=None, limit=250)
        assert cands_final == []
        for cur_map in (c_big, c_sml, c_trd):
            st_seq = int(cur_map['stop_tool'].rsplit(':', 1)[1])
            det = json.loads(edge_host.store.db.execute('SELECT detail FROM events WHERE seq=?', (st_seq,)).fetchone()[0])
            assert det.get('working_store') == {'schema': 1, 'deltas_collected': True}
    finally:
        close_host(edge_host)

    # 3c. Outcome 3: missing/short/unclassifiable/out-of-closure historical raw must NOT delete events lacking proof
    #     and must not stall other sids; repeat passes must not hammer broken raw.
    unavail_root = tmp_path / 'hist-unavail'
    uh = host_in(unavail_root, 'inline')
    try:
        sid_ok = str(uuid.uuid4())
        uh.store.put('sessions', sid_ok, {'native_uuid': sid_ok, 'execution_id': 'cc-' + sid_ok,
                                          'generation': 1, 'state': 'exited', 'owner': 'gone'})
        _emit_closed_stream(uh.store, sid_ok, 1, 'msg-ok', 12, tagged=True)
        _run_inline_project(uh.store, sid_ok)

        for fault_mode in ('missing_raw', 'short_raw', 'corrupt_raw', 'unexpected_delta_after_final'):
            sid_bad = str(uuid.uuid4())
            uh.store.put('sessions', sid_bad, {'native_uuid': sid_bad, 'execution_id': 'cc-' + sid_bad,
                                               'generation': 1, 'state': 'exited', 'owner': 'gone'})
            cb = _emit_closed_stream(uh.store, sid_bad, 1, f'msg-{fault_mode}', 12, tagged=False)
            _run_inline_project(uh.store, sid_bad)
            rbody = json.loads(uh.store.db.execute(
                'SELECT body FROM rows WHERE sid=? AND origin=?', (sid_bad, cb['start'])).fetchone()[0])
            rbody.pop('stream_stop_cursor', None)
            rbody.pop('closed_through', None)
            with uh.store.batch():
                uh.store.db.execute('UPDATE rows SET body=? WHERE sid=? AND origin=?',
                                    (json.dumps(rbody, ensure_ascii=False), sid_bad, cb['start']))
            stdout_p = uh.store.path(sid_bad, 1, 'stdout')
            if fault_mode == 'missing_raw':
                stdout_p.unlink()
            elif fault_mode == 'short_raw':
                stdout_p.write_bytes(stdout_p.read_bytes()[:120])
            elif fault_mode == 'corrupt_raw':
                raw_b = bytearray(stdout_p.read_bytes())
                # Corrupt the exact start of a later stream_event record so earlier deltas are read before invalid JSON.
                ev_off, ev_len = uh.store.db.execute(
                    "SELECT offset, length FROM events WHERE sid=? AND json_extract(detail,'$.type')='stream_event' "
                    'ORDER BY seq DESC LIMIT 1', (sid_bad,)).fetchone()
                corrupt_bytes = b'NOT-JSON!!'[:ev_len]
                raw_b[ev_off:ev_off + len(corrupt_bytes)] = corrupt_bytes
                stdout_p.write_bytes(bytes(raw_b))
            elif fault_mode == 'unexpected_delta_after_final':
                # Strip message_stop and insert a stray delta after final_through (no closure proof past final!).
                mstop_seq = int(cb['message_stop'].rsplit(':', 1)[1])
                with uh.store.batch():
                    uh.store.db.execute('DELETE FROM events WHERE seq=?', (mstop_seq,))
                _write_frame(uh.store, sid_bad, 1, {'type': 'stream_event', 'event': {
                    'type': 'content_block_delta', 'index': 0,
                    'delta': {'type': 'text_delta', 'text': 'stray'}}}, tagged=False)
                # Raise built_through so scan_bound covers the stray delta past final_through.
                st_b = SqliteRows(uh.store, sid_bad).state()
                st_b['built_through'] = uh.store.event_head()
                with uh.store.batch():
                    uh.store.db.execute('UPDATE row_sets SET body=? WHERE sid=?',
                                        (json.dumps(st_b, ensure_ascii=False), sid_bad))
            cnt_before = uh.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid_bad,)).fetchone()[0]
            plan_b = retirement_plan(rbody, SqliteRows(uh.store, sid_bad).state(),
                                     {'store': uh.store.identity, 'store_epoch': '0', 'sid': sid_bad})
            assert plan_b is not None
            rb = uh.store.retire_stream_batch(plan_b, limit=250)
            assert rb['status'] == 'unavailable' and rb['events_removed'] == 0
            cnt_after = uh.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid_bad,)).fetchone()[0]
            assert cnt_after == cnt_before, (fault_mode, cnt_before, cnt_after)
            assert cb['start'] in uh.store.working_store_status(sid_bad)['limitations']

        # Healthy sibling sid_ok still collects cleanly and repeat maintenance does not reopen broken raw!
        m_ok = _drain_inline_maintenance(uh, sid_ok)
        assert m_ok['events_removed'] > 0
        raw_reopens = []
        orig_u_path = uh.store.path
        monkeypatch.setattr(uh.store, 'path', lambda *a, **kw: (raw_reopens.append(a), orig_u_path(*a, **kw))[1])
        m_repeat = asyncio.run(uh.maintain_working_store(limit=250))
        assert m_repeat['status'] == 'ok' and m_repeat['events_removed'] == 0
        assert raw_reopens == []
    finally:
        close_host(uh)

    # 4. Group mode durability fence & file-mode selection-order / deferred-legacy advancement:
    #    maintain_working_store awaits syncer.durable(), uses deferred durability (zero core inline fsyncs),
    #    does not advance past unfinished legacy deletion or deadline-cut candidates, and skips retired streams.
    async def group_fence():
        g_root = tmp_path / 'group-fence'
        prev_s = syncer.start_override('group')
        prev_p = projector.start_override('file')
        try:
            ghost = Host(g_root / 'state', g_root / 'host.sock', builder, auth)
        finally:
            syncer.start_override(prev_s)
            projector.start_override(prev_p)
        assert ghost.syncer is not None and ghost.projector is not None
        await ghost.syncer.start()
        try:
            sid = str(uuid.uuid4())
            ghost.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                              'generation': 1, 'state': 'ready', 'owner': 'host'})
            _emit_closed_stream(ghost.store, sid, 1, 'msg-grp', 12, tagged=True)
            await ghost.syncer.durable()
            run_projector(ghost, events_from=0)
            proj = projector._Projector(ghost.root, {'events_from': 0})
            proj.open()
            try:
                page = proj.working_store_candidates(after=None, limit=250)
            finally:
                proj.close()
            assert len(page['candidates']) == 1 and len(page['candidate_keys']) == 1
            fenced_calls = []
            orig_durable = ghost.syncer.durable

            async def spy_durable(*a, **kw):
                fenced_calls.append(True)
                return await orig_durable(*a, **kw)

            monkeypatch.setattr(ghost.syncer, 'durable', spy_durable)
            ghost.projector.state = 'serving'

            async def fake_candidates(*a, **kw):
                return page

            monkeypatch.setattr(ghost.projector, 'working_store_candidates', fake_candidates)
            core_syncs_before = ghost.syncer.core_sync_count
            mres = await ghost.maintain_working_store(limit=250)
            assert mres['events_removed'] > 0 and fenced_calls, 'group maintenance must fence through Syncer.durable'
            assert ghost.syncer.core_sync_count == core_syncs_before, (
                f'group maintenance must use deferred durability, not inline core fsync: {ghost.syncer.core_sites}')
            # After completion, real Projector working_store_candidates omits the already-retired stream.
            proj2 = projector._Projector(ghost.root, {'events_from': 0})
            proj2.open()
            try:
                page_after = proj2.working_store_candidates(after=None, limit=250)
                assert page_after['candidates'] == []
            finally:
                proj2.close()

            # Deferred legacy deletion (done=False) and mid-page deadline in file mode MUST NOT advance _ws_after past
            # unprocessed entries!
            sid_leg1, sid_leg2 = '00000001-' + str(uuid.uuid4())[9:], '00000002-' + str(uuid.uuid4())[9:]
            for s in (sid_leg1, sid_leg2):
                ghost.store.put('sessions', s, {'native_uuid': s, 'execution_id': 'cc-' + s,
                                                'generation': 1, 'state': 'exited', 'owner': 'gone'})
            _emit_closed_stream(ghost.store, sid_leg1, 1, 'msg-lg1', 6, tagged=True)
            _emit_closed_stream(ghost.store, sid_leg2, 1, 'msg-lg2', 6, tagged=True)
            # Create legacy row_sets for sid_leg1 (with >1 child row so a limit=1 slice returns done=False).
            _run_inline_project(ghost.store, sid_leg1)
            await ghost.syncer.durable()
            run_projector(ghost, events_from=0)
            proj3 = projector._Projector(ghost.root, {'events_from': 0})
            proj3.open()
            try:
                page_leg = proj3.working_store_candidates(after=None, limit=250)
            finally:
                proj3.close()
            assert any(p['sid'] == sid_leg1 for p in page_leg['legacy_ready'])
            assert any(c['sid'] == sid_leg1 for c in page_leg['candidates'])
            assert any(c['sid'] == sid_leg2 for c in page_leg['candidates'])

            orig_del_leg = ghost._delete_legacy_set_slice
            # Force slice 1 of legacy deletion to return done=False (partial slice).
            monkeypatch.setattr(ghost, '_delete_legacy_set_slice',
                                lambda s, limit=500: orig_del_leg(s, limit=1))

            async def live_page(*a, **kw):
                pr = projector._Projector(ghost.root, {'events_from': 0})
                pr.open()
                try:
                    return pr.working_store_candidates(after=kw.get('after'), limit=kw.get('limit', 250))
                finally:
                    pr.close()

            monkeypatch.setattr(ghost.projector, 'working_store_candidates', live_page)
            ghost._ws_after = None
            await ghost.maintain_working_store(limit=250)
            # Legacy for sid_leg1 did NOT finish -> _ws_after must stay None (before sid_leg1 legacy & candidate)!
            assert ghost._ws_after is None
            assert ghost.store.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid_leg1,)).fetchone() is not None
            # Restore normal legacy slice limit: next pass finishes sid_leg1 legacy AND retires sid_leg1!
            monkeypatch.setattr(ghost, '_delete_legacy_set_slice', orig_del_leg)
            await ghost.maintain_working_store(limit=250)
            assert ghost.store.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid_leg1,)).fetchone() is None
            assert (await live_page(after=None, limit=250))['candidates'] == []
        finally:
            await ghost.syncer.stop()
            close_host(ghost)

    asyncio.run(group_fence())


# --------------------------------------------------------------------------------------------- Test 2

def test_activity_endpoint_and_multiblock_rebuild_with_backup(tmp_path):
    """Contract §6.4, §6.7 & §9.2: thinking-token coalescing across text/tool deltas, permissions,
    status/retry, stop-before-final, multiple blocks, and child scopes matches real App _observe_activity
    completed endpoint with zero content-delta representatives; multi-block rebuild + inline return
    preserve grouping/positions/origins/keys/subagent anchors; real SQLite online backup restore without
    rows.sqlite3 succeeds with covering raw and answers explicitly on missing/short raw."""
    import claude_live

    def observe_stream(store: Store, sid: str):
        """Drive the real App ClaudeFacade._observe_activity over every replayed event."""
        facade = object.__new__(claude_live.ClaudeFacade)
        facade.claude_list = SimpleNamespace(mark_dirty=lambda _ex: None)
        idx = SimpleNamespace(execution='cc-' + sid, activity={}, permission_requests={})
        cursor = None
        while True:
            page = store.replay(cursor=cursor, sid=sid, limit=200)
            for ev in page['events']:
                fields, text = None, None
                if ev['kind'] == 'native_frame' and ev.get('stream') == 'stdout':
                    raw_page = store.raw(ev['cursor'])
                    import base64
                    raw_bytes = base64.b64decode(raw_page['base64'])
                    text, root = parse_record(raw_bytes)
                    fields = root.members()
                facade._observe_activity(idx, ev, fields, text)
            if not page['has_more']:
                break
            cursor = page['cursor']
        return idx.activity, idx.permission_requests

    root = tmp_path / 'activity'
    host = host_in(root, 'file')
    try:
        sid = str(uuid.uuid4())
        host.store.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid,
                                         'generation': 1, 'state': 'ready', 'owner': 'host'})
        # Emit rich turn: stop-before-final, multiple thinking_tokens runs across deltas, permission
        # transitions, status/retry, and a subagent task + child scope with its own thinking_tokens.
        t = 1800001000.0
        _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'task_started', 'task_type': 'local_agent',
            'task_id': 'agent-1', 'tool_use_id': 'agent-call-1', 'description': 'Subagent'}, stamp=t)
        # Main turn 1: stop-before-final with thinking_tokens runs + permission + retry interleaved.
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': 'msg-act', 'role': 'assistant'}}}, stamp=t + 1)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}}}, stamp=t + 2)
        for n in range(1, 6):
            _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
                'type': 'content_block_delta', 'index': 0,
                'delta': {'type': 'thinking_delta', 'thinking': f'step-{n} '}}}, stamp=t + 2 + n * 0.1)
            _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'thinking_tokens',
                                              'estimated_tokens': n * 100}, stamp=t + 2 + n * 0.15)
        # Unscoped status/retry splits thinking_tokens run -> run 1 keeps 500, run 2 keeps 900.
        _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'status', 'status': 'thinking'}, stamp=t + 4)
        _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'api_retry', 'attempt': 2}, stamp=t + 4.5)
        _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 700}, stamp=t + 5)
        _write_frame(host.store, sid, 1, {'type': 'system', 'subtype': 'thinking_tokens', 'estimated_tokens': 900}, stamp=t + 5.5)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {'type': 'content_block_stop', 'index': 0}}, stamp=t + 6)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}}}, stamp=t + 6.5)
        for n in range(5):
            _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
                'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': f't{n} '}}}, stamp=t + 7 + n * 0.1)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {'type': 'content_block_stop', 'index': 1}}, stamp=t + 8)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 2, 'content_block': {
                'type': 'tool_use', 'id': 'toolu_act', 'name': 'Read', 'input': {}}}}, stamp=t + 8.5)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 2,
            'delta': {'type': 'input_json_delta', 'partial_json': '{"file_path":"/a"}'}}}, stamp=t + 9)
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {'type': 'content_block_stop', 'index': 2}}, stamp=t + 9.5)
        # Permission request + decision inside the stream before finalization.
        _write_frame(host.store, sid, 1, {'type': 'control_request', 'request_id': 'perm-act',
            'request': {'subtype': 'can_use_tool', 'tool_name': 'Read', 'tool_use_id': 'toolu_act',
                        'input': {'file_path': '/a'}}}, stamp=t + 10)
        with host.store.batch():
            host.store.event(sid, 1, 'stdin_written', {'intent_kind': 'permission', 'request_id': 'perm-act'},
                             arrival_time=t + 10.5)
        # message_stop BEFORE finals (stop-before-final!).
        _write_frame(host.store, sid, 1, {'type': 'stream_event', 'event': {'type': 'message_stop'}}, stamp=t + 11)
        _write_frame(host.store, sid, 1, {'type': 'assistant', 'uuid': 'a-b0', 'session_id': sid,
            'message': {'id': 'msg-act', 'role': 'assistant',
                        'content': [{'type': 'thinking', 'thinking': 'full'}]}}, stamp=t + 11.5)
        _write_frame(host.store, sid, 1, {'type': 'assistant', 'uuid': 'a-b1', 'session_id': sid,
            'message': {'id': 'msg-act', 'role': 'assistant',
                        'content': [{'type': 'text', 'text': 'final text'}]}}, stamp=t + 12)
        _write_frame(host.store, sid, 1, {'type': 'assistant', 'uuid': 'a-b2', 'session_id': sid,
            'message': {'id': 'msg-act', 'role': 'assistant',
                        'content': [{'type': 'tool_use', 'id': 'toolu_act', 'name': 'Read',
                                     'input': {'file_path': '/a'}}]}}, stamp=t + 12.5)
        # Child scope closed stream anchored after main message.
        _emit_closed_stream(host.store, sid, 1, 'msg-child', 9, tagged=True,
                            scope_parent='agent-call-1', base_time=t + 15)
        # Also leave one pending permission request after completion to prove pending permissions survive.
        _write_frame(host.store, sid, 1, {'type': 'control_request', 'request_id': 'perm-pending',
            'request': {'subtype': 'can_use_tool', 'tool_name': 'Bash', 'tool_use_id': 'toolu_pend',
                        'input': {'command': 'ls'}}}, stamp=t + 20)

        before_activity, before_perms = observe_stream(host.store, sid)
        assert before_activity[1]['thinkingTokens'] == 900
        assert (1, 'perm-pending') in before_perms

        run_projector(host, events_from=0)
        before_rows = {scope: host.rows('cc-' + sid, scope=scope, limit=100)['rows']
                       for scope in ('main', 'agent:agent-call-1')}
        assert len(before_rows['main']) == 1 and len(before_rows['agent:agent-call-1']) == 2

        # Retire all closed streams from Projector candidates.
        proj = projector._Projector(host.root, {'events_from': 0})
        proj.open()
        try:
            page = proj.working_store_candidates(after=None, limit=250)
            assert len(page['candidates']) == 2
        finally:
            proj.close()
        for cand in page['candidates']:
            r = host.store.retire_stream_batch(cand, limit=250)
            assert r['status'] == 'complete' and r['events_removed'] > 0

        # Zero content_block_delta representatives remain!
        remaining_deltas = host.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE sid=? AND json_extract(detail, '$.source_index.stream_type')='content_block_delta'",
            (sid,)).fetchone()[0]
        assert remaining_deltas == 0
        # thinking_tokens coalesced (7 main notices coalesced to 2 run-tails: 500 and 900).
        remaining_thinking = host.store.db.execute(
            "SELECT COUNT(*) FROM events WHERE sid=? AND json_extract(detail, '$.subtype')='thinking_tokens'",
            (sid,)).fetchone()[0]
        assert remaining_thinking < 7

        after_activity, after_perms = observe_stream(host.store, sid)
        assert after_activity == before_activity
        assert after_perms == before_perms

        # Multi-block rebuild + inline return after dropping rows.sqlite3.
        for suffix in ('', '-wal', '-shm'):
            (host.root / f'rows.sqlite3{suffix}').unlink(missing_ok=True)
        # Take a real SQLite online backup of collected host.sqlite3 BEFORE closing.
        backup_dir = tmp_path / 'backup-restore'
        backup_state = private_dir(backup_dir / 'state')
        dst_db = sqlite3.connect(str(backup_state / 'host.sqlite3'))
        try:
            host.store.db.backup(dst_db)
        finally:
            dst_db.close()
        # Copy covering group C raw files (NO rows.sqlite3!).
        shutil.copytree(host.root / sid, backup_state / sid)
    finally:
        close_host(host)

    # Inline return on original root rebuilds identical multi-block grouping, origins, keys & subagent anchor.
    inline_back = host_in(root, 'inline')
    try:
        _run_inline_project(inline_back.store, sid)
        for scope in ('main', 'agent:agent-call-1'):
            rebuilt = inline_back.rows('cc-' + sid, scope=scope, limit=100)
            assert rebuilt['status'] == 'complete' and rebuilt['source_complete'] is True
            assert len(rebuilt['rows']) == len(before_rows[scope])
            for got_r, exp_r in zip(rebuilt['rows'], before_rows[scope]):
                for key in ('origin', 'origin_hash', 'seq', 'ordinal', 'uuid', 'message_id', 'kind', 'scope', 'after_origin'):
                    assert got_r.get(key) == exp_r.get(key), (scope, key)
                assert [(c['block'], c['id'], c['name'], c['frame']) for c in got_r['calls']] == [
                    (c['block'], c['id'], c['name'], c['frame']) for c in exp_r['calls']]
    finally:
        close_host(inline_back)

    # Online backup restore without rows.sqlite3 + covering raw rebuilds identically.
    restored = host_in(tmp_path / 'backup-restore', 'file')
    try:
        assert not (restored.root / 'rows.sqlite3').exists()
        run_projector(restored, events_from=0)
        for scope in ('main', 'agent:agent-call-1'):
            ans = restored.rows('cc-' + sid, scope=scope, limit=100)
            assert ans['status'] == 'complete' and ans['source_complete'] is True
            assert [r['origin'] for r in ans['rows']] == [r['origin'] for r in before_rows[scope]]
    finally:
        close_host(restored)

    # Backup restore with MISSING raw file -> explicit unreadable / raw_unavailable (502).
    miss_dir = tmp_path / 'backup-missing'
    shutil.copytree(tmp_path / 'backup-restore' / 'state', miss_dir / 'state')
    for suffix in ('', '-wal', '-shm'):
        (miss_dir / 'state' / f'rows.sqlite3{suffix}').unlink(missing_ok=True)
    (miss_dir / 'state' / sid / 'g000001' / 'stdout.bin').unlink()
    miss_host = host_in(miss_dir, 'inline')
    try:
        _run_inline_project(miss_host.store, sid)
        _, ans = miss_host.row_state('cc-' + sid)
        assert ans['status'] == 'unreadable'
    finally:
        close_host(miss_host)

    # Backup restore with SHORT raw file -> R2 410 short-read diagnostic + source_complete=False even if complete.
    short_dir = tmp_path / 'backup-short'
    shutil.copytree(tmp_path / 'backup-restore' / 'state', short_dir / 'state')
    for suffix in ('', '-wal', '-shm'):
        (short_dir / 'state' / f'rows.sqlite3{suffix}').unlink(missing_ok=True)
    stdout_file = short_dir / 'state' / sid / 'g000001' / 'stdout.bin'
    stdout_file.write_bytes(stdout_file.read_bytes()[:40])  # truncate mid-stream
    short_host = host_in(short_dir, 'inline')
    try:
        _run_inline_project(short_host.store, sid)
        _, ans = short_host.row_state('cc-' + sid)
        assert ans['status'] == 'complete' and ans['source_complete'] is False
        diags = short_host.row_diagnostics('cc-' + sid)['diagnostics']
        assert any(d.get('status') == 'short-read' for d in diags)
    finally:
        close_host(short_host)


# --------------------------------------------------------------------------------------------- Test 3

def test_parts_legacy_retirement_and_link_packet_bounds(tmp_path, monkeypatch):
    """Contract §6.5 & §9.2: mixed row_parts collection (idempotent across reopen); complete idle
    legacy-only sid seeding via revised _Projector.legacy_debt (incl. legacy_debt_version reset),
    commit holds, rows-file loss, interrupted legacy deletions, held reads, inline return; real
    SOCK_SEQPACKET <= 61,440-byte candidate paging, candidate_oversize, candidate_key_unavailable,
    and MSG_TRUNC / malformed receive failures on both _Link._from_projector and reader._Child._from_child."""

    # 1. Mixed row_parts collection: preserves active interrupted lists/counts while deleting obsolete entries.
    parts_root = tmp_path / 'parts'
    st = Store(parts_root)
    try:
        sid = str(uuid.uuid4())
        st.put('sessions', sid, {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1})
        # Emit message with block 0 finalized (obsolete parts) and blocks 1/2/3 STILL active (text, thinking, tool input).
        c_start = _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'message_start', 'message': {'id': 'msg-mix', 'role': 'assistant'}}})
        # Block 0: thinking (will be finalized!)
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'old th'}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {'type': 'content_block_stop', 'index': 0}})
        _write_frame(st, sid, 1, {'type': 'assistant', 'uuid': 'mix-b0', 'session_id': sid,
            'message': {'id': 'msg-mix', 'role': 'assistant',
                        'content': [{'type': 'thinking', 'thinking': 'final th'}]}})
        # Block 1: active text (unfinalized)
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': 'live text'}}})
        # Block 2: stopped thinking without final (MUST stay active!)
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 2, 'content_block': {'type': 'thinking', 'thinking': ''}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 2, 'delta': {'type': 'thinking_delta', 'thinking': 'stopped active'}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {'type': 'content_block_stop', 'index': 2}})
        # Block 3: active stream tool input
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_start', 'index': 3, 'content_block': {
                'type': 'tool_use', 'id': 'toolu_mix', 'name': 'Bash', 'input': {}}}})
        _write_frame(st, sid, 1, {'type': 'stream_event', 'event': {
            'type': 'content_block_delta', 'index': 3, 'delta': {'type': 'input_json_delta', 'partial_json': '{"c":1}'}}})

        _run_inline_project(st, sid)
        # Also inject one mixed row_parts record (obsolete thinking block 0 + active text block 1)
        # AND one purely obsolete row_parts record (thinking block 0 only).
        before_row = SqliteRows.decode(
            st.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?', (sid, c_start)).fetchone()[0], st, sid)
        before_state = SqliteRows(st, sid).state()
        with st.batch():
            max_p = st.db.execute('SELECT COALESCE(MAX(part),0) FROM row_parts WHERE sid=? AND origin=?',
                                  (sid, c_start)).fetchone()[0]
            # Append a purely obsolete part row
            st.db.execute('INSERT INTO row_parts VALUES (?,?,?,?)',
                          (sid, c_start, max_p + 1, json.dumps([['thinking', 0, 'stale:1']])))
            # Rewrite an existing active part row to contain an obsolete entry alongside its active entry
            active_row = st.db.execute(
                'SELECT part, body FROM row_parts WHERE sid=? AND origin=? AND part<=? ORDER BY part DESC LIMIT 1',
                (sid, c_start, max_p)).fetchone()
            mixed_entries = [['thinking', 0, 'stale:2'], *json.loads(active_row['body'])]
            st.db.execute('UPDATE row_parts SET body=? WHERE sid=? AND origin=? AND part=?',
                          (json.dumps(mixed_entries), sid, c_start, active_row['part']))

        with st.batch():
            res = SqliteRows(st, sid).collect_parts(c_start, limit=250)
        assert res['done'] is True and res['deleted'] >= 2 and res['rewritten'] >= 1
        # Decode succeeds with unchanged active lists/counts and unchanged row metadata/epoch!
        after_row = SqliteRows.decode(
            st.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?', (sid, c_start)).fetchone()[0], st, sid)
        assert after_row == before_row
        assert SqliteRows(st, sid).state()['epoch'] == before_state['epoch']
    finally:
        st.db.close()

    # Reopen Store -> collect_parts is strictly idempotent.
    st2 = Store(parts_root)
    try:
        with st2.batch():
            res2 = SqliteRows(st2, sid).collect_parts(c_start, limit=250)
        assert res2['done'] is True and res2['deleted'] == 0 and res2['rewritten'] == 0
    finally:
        st2.db.close()

    # 1b. Outcome 1: > 250 active/interrupted parts + later origin + mixed entry past index 250 in BOTH
    #     file mode (_Projector._collect_file_parts) and inline mode (Host.maintain_working_store).
    #     Proves persisted within-origin after cursor, exact active entries/counts, zero starvation, and zero spin.
    for pmode in ('file', 'inline'):
        pm_root = tmp_path / f'parts-gt250-{pmode}'
        pm_h = host_in(pm_root, pmode)
        try:
            sid_p1, sid_p2 = '00000001-' + str(uuid.uuid4())[9:], '00000002-' + str(uuid.uuid4())[9:]
            for s in (sid_p1, sid_p2):
                pm_h.store.put('sessions', s, {'native_uuid': s, 'execution_id': 'cc-' + s,
                                               'generation': 1, 'state': 'ready', 'owner': 'host'})
            # sid_p1: active/interrupted stream with 310 text_delta parts (> 250!) on block 1 + finalized block 0.
            stdout_p1 = pm_h.store.path(sid_p1, 1, 'stdout')
            private_dir(stdout_p1.parent)
            off1 = [0]
            with stdout_p1.open('ab') as fh1, pm_h.store.batch():
                c_p1 = _write_frame(pm_h.store, sid_p1, 1, {'type': 'stream_event', 'event': {
                    'type': 'message_start', 'message': {'id': 'msg-active-310', 'role': 'assistant'}}},
                    file_handle=fh1, offset_box=off1)
                _write_frame(pm_h.store, sid_p1, 1, {'type': 'stream_event', 'event': {
                    'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'thinking', 'thinking': ''}}},
                    file_handle=fh1, offset_box=off1)
                _write_frame(pm_h.store, sid_p1, 1, {'type': 'stream_event', 'event': {
                    'type': 'content_block_delta', 'index': 0, 'delta': {'type': 'thinking_delta', 'thinking': 'obs'}}},
                    file_handle=fh1, offset_box=off1)
                _write_frame(pm_h.store, sid_p1, 1, {'type': 'assistant', 'uuid': 'u-fin0', 'session_id': sid_p1,
                    'message': {'id': 'msg-active-310', 'role': 'assistant',
                                'content': [{'type': 'thinking', 'thinking': 'final'}]}},
                    file_handle=fh1, offset_box=off1)
                _write_frame(pm_h.store, sid_p1, 1, {'type': 'stream_event', 'event': {
                    'type': 'content_block_start', 'index': 1, 'content_block': {'type': 'text', 'text': ''}}},
                    file_handle=fh1, offset_box=off1)
                for i in range(310):
                    _write_frame(pm_h.store, sid_p1, 1, {'type': 'stream_event', 'event': {
                        'type': 'content_block_delta', 'index': 1, 'delta': {'type': 'text_delta', 'text': f'x{i} '}}},
                        file_handle=fh1, offset_box=off1)
                fh1.flush()
            # sid_p2 (later origin!): finalized stream whose row_parts are all obsolete.
            c_p2 = _emit_closed_stream(pm_h.store, sid_p2, 1, 'msg-later-obs', 12, tagged=True)['start']

            if pmode == 'file':
                run_projector(pm_h, events_from=0)
                # Inject a mixed active+obsolete part entry PAST index 250 on sid_p1, plus ensure sid_p2 has obsolete parts.
                rdb_p = sqlite3.connect(str(pm_h.root / 'rows.sqlite3'), isolation_level=None)
                try:
                    p_rows = rdb_p.execute(
                        'SELECT part, body FROM row_parts WHERE sid=? AND origin=? ORDER BY part',
                        (sid_p1, c_p1)).fetchall()
                    assert len(p_rows) >= 300
                    late_part, late_body = p_rows[275]
                    rdb_p.execute('UPDATE row_parts SET body=? WHERE sid=? AND origin=? AND part=?',
                                  (json.dumps([['thinking', 0, 'late-obsolete'], *json.loads(late_body)]),
                                   sid_p1, c_p1, late_part))
                    rdb_p.execute('INSERT OR REPLACE INTO row_parts VALUES (?,?,?,?)',
                                  (sid_p2, c_p2, 999999, json.dumps([['thinking', 0, 'later-origin-obsolete']])))
                    before_p1 = SqliteRows.decode(
                        rdb_p.execute('SELECT body FROM rows WHERE sid=? AND origin=?', (sid_p1, c_p1)).fetchone()[0],
                        SimpleNamespace(db=rdb_p), sid_p1)
                finally:
                    rdb_p.close()

                # Pass 1 with stepping clock that stops right after 1 collect_parts slice (limit=250).
                after_calls = []
                orig_cp = SqliteRows.collect_parts

                def spy_cp(self_r, orig, *, after=-1, limit=250):
                    after_calls.append((self_r.sid, orig, after))
                    return orig_cp(self_r, orig, after=after, limit=limit)

                monkeypatch.setattr(SqliteRows, 'collect_parts', spy_cp)
                proj_p = projector._Projector(pm_h.root, {'events_from': 0})
                proj_p.open()
                try:
                    proj_p.parts_dirty = True
                    t_box = [0.0]

                    def one_slice_now():
                        # Allow entering _collect_file_parts, then expire after first collect_parts call.
                        if len(after_calls) >= 1:
                            t_box[0] = 10.0
                        return t_box[0]

                    _, more1 = proj_p.run_pass(now=one_slice_now)
                    assert more1 is True and proj_p.parts_cursor is not None
                    assert proj_p.parts_cursor[0] == sid_p1 and proj_p.parts_cursor[1] == c_p1
                    persisted_after = proj_p.parts_cursor[2]
                    assert type(persisted_after) is int and persisted_after > 0
                    meta_pc = json.loads(proj_p.db.execute(
                        "SELECT value FROM main.rows_meta WHERE key='parts_cursor'").fetchone()[0])
                    assert meta_pc == [sid_p1, c_p1, persisted_after]
                finally:
                    proj_p.close()

                # Reopen _Projector: MUST resume from persisted_after, rewrite mixed entry >250, clean sid_p2, and go idle!
                proj_p2 = projector._Projector(pm_h.root, {'events_from': 0})
                proj_p2.open()
                try:
                    assert proj_p2.parts_cursor == (sid_p1, c_p1, persisted_after)
                    more_final = True
                    for _ in range(10):
                        _, more_final = proj_p2.run_pass()
                        if not more_final:
                            break
                    assert more_final is False, 'Projector must reach idle (more=False), never zero-timeout spin!'
                    assert proj_p2.parts_cursor is None and proj_p2.parts_dirty is False
                    # Repeat pass stays idle with zero spin.
                    _, more_repeat = proj_p2.run_pass()
                    assert more_repeat is False
                    assert (sid_p1, c_p1, persisted_after) in after_calls
                    assert proj_p2.db.execute('SELECT COUNT(*) FROM main.row_parts WHERE sid=?', (sid_p2,)).fetchone()[0] == 0
                    after_p1 = SqliteRows.decode(
                        proj_p2.db.execute('SELECT body FROM main.rows WHERE sid=? AND origin=?', (sid_p1, c_p1)).fetchone()[0],
                        SimpleNamespace(db=proj_p2.db), sid_p1)
                    assert after_p1 == before_p1 and len(after_p1['text_parts']) == 310
                finally:
                    proj_p2.close()
                monkeypatch.setattr(SqliteRows, 'collect_parts', orig_cp)
            else:
                _run_inline_project(pm_h.store, sid_p1)
                _run_inline_project(pm_h.store, sid_p2)
                # Inject mixed entry past index 250 on sid_p1, and obsolete entry on sid_p2.
                p_rows = pm_h.store.db.execute(
                    'SELECT part, body FROM row_parts WHERE sid=? AND origin=? ORDER BY part',
                    (sid_p1, c_p1)).fetchall()
                assert len(p_rows) >= 300
                late_part, late_body = p_rows[275]
                with pm_h.store.batch():
                    pm_h.store.db.execute('UPDATE row_parts SET body=? WHERE sid=? AND origin=? AND part=?',
                                          (json.dumps([['thinking', 0, 'late-obsolete'], *json.loads(late_body)]),
                                           sid_p1, c_p1, late_part))
                    pm_h.store.db.execute('INSERT OR REPLACE INTO row_parts VALUES (?,?,?,?)',
                                          (sid_p2, c_p2, 999999, json.dumps([['thinking', 0, 'later-origin-obsolete']])))
                before_p1 = SqliteRows.decode(
                    pm_h.store.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?', (sid_p1, c_p1)).fetchone()[0],
                    pm_h.store, sid_p1)
                # Drain stream retirement on sid_p2 first so parts pass isolates inline row_parts persistence cleanly.
                _drain_inline_maintenance(pm_h, sid_p2)
                with pm_h.store.batch():
                    pm_h.store.db.execute('INSERT OR REPLACE INTO row_parts VALUES (?,?,?,?)',
                                          (sid_p2, c_p2, 999999, json.dumps([['thinking', 0, 'later-origin-obsolete']])))
                    pm_h.store.db.execute('UPDATE row_parts SET body=? WHERE sid=? AND origin=? AND part=?',
                                          (json.dumps([['thinking', 0, 'late-obsolete'], *json.loads(late_body)]),
                                           sid_p1, c_p1, late_part))
                pm_h._ws_parts_cursor = None
                pm_h._ws_parts_persisted = None

                after_calls = []
                orig_cp = SqliteRows.collect_parts

                def spy_cp_in(self_r, orig, *, after=-1, limit=250):
                    after_calls.append((self_r.sid, orig, after))
                    return orig_cp(self_r, orig, after=after, limit=limit)

                monkeypatch.setattr(SqliteRows, 'collect_parts', spy_cp_in)
                # Expire deadline right after 1 inline collect_parts slice (limit=250).
                monkeypatch.setattr(pm_h, 'monotonic', lambda: 10.0 if len(after_calls) >= 1 else 0.0)
                asyncio.run(pm_h.maintain_working_store(limit=250))
                assert pm_h._ws_parts_cursor is not None
                persisted_in_after = pm_h._ws_parts_cursor[2]
                assert type(persisted_in_after) is int and persisted_in_after > 0
                assert pm_h.store._global_working_store().get('parts_cursor') == [sid_p1, c_p1, persisted_in_after]
                assert pm_h.store._working_store_row(sid_p1)['continuations']['parts'] == {
                    'origin': c_p1, 'after': persisted_in_after}
                close_host(pm_h)
                pm_h = None

                # Reopen fresh inline Host: MUST resume from persisted_in_after, rewrite mixed >250, clean sid_p2!
                pm_h2 = host_in(pm_root, 'inline')
                try:
                    m_res = asyncio.run(pm_h2.maintain_working_store(limit=250))
                    assert m_res['status'] == 'ok' and m_res['parts_rewritten'] >= 1 and m_res['parts_removed'] >= 1
                    assert (sid_p1, c_p1, persisted_in_after) in after_calls
                    assert pm_h2._ws_parts_cursor is None
                    assert pm_h2.store._global_working_store().get('parts_cursor') is None
                    assert pm_h2.store._working_store_row(sid_p1)['continuations']['parts'] is None
                    assert pm_h2.store.db.execute('SELECT COUNT(*) FROM row_parts WHERE sid=?', (sid_p2,)).fetchone()[0] == 0
                    # Repeated pass is clean no-op preserving exact active entries & counts!
                    m_rep = asyncio.run(pm_h2.maintain_working_store(limit=250))
                    assert m_rep['status'] == 'ok' and m_rep['parts_removed'] == 0 and m_rep['parts_rewritten'] == 0
                    after_p1 = SqliteRows.decode(
                        pm_h2.store.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?', (sid_p1, c_p1)).fetchone()[0],
                        pm_h2.store, sid_p1)
                    assert after_p1 == before_p1 and len(after_p1['text_parts']) == 310
                finally:
                    monkeypatch.setattr(SqliteRows, 'collect_parts', orig_cp)
                    close_host(pm_h2)
        finally:
            if pm_h is not None:
                close_host(pm_h)

    # 2. Complete idle legacy-only sid seeding via revised _Projector.legacy_debt + legacy_debt_version reset,
    #    commit hold, interrupted legacy deletion (half-set never served), rows-file loss, and inline return.
    leg_root = tmp_path / 'legacy'
    inline_h = host_in(leg_root, 'inline')
    try:
        sid_idle = str(uuid.uuid4())
        inline_h.store.put('sessions', sid_idle, {'native_uuid': sid_idle, 'execution_id': 'cc-' + sid_idle,
                                                  'generation': 1, 'state': 'exited', 'owner': 'gone'})
        _emit_closed_stream(inline_h.store, sid_idle, 1, 'msg-idle', 12, tagged=True)
        _run_inline_project(inline_h.store, sid_idle)
        assert SqliteRows(inline_h.store, sid_idle).state()['status'] == 'complete'
    finally:
        close_host(inline_h)

    # Pre-seed an old rows.sqlite3 whose rows_meta has legacy_seen=999999 WITHOUT legacy_debt_version='2'
    # to verify the versioned one-time migration resets legacy_seen and reaches historical complete idle sets!
    file_h = host_in(leg_root, 'file')
    try:
        # First open to create rows.sqlite3, then simulate old version marker + high legacy_seen + empty row_sets.
        run_projector(file_h, events_from=file_h.projector.events_from)
        rdb = sqlite3.connect(str(file_h.root / 'rows.sqlite3'), isolation_level=None)
        try:
            for tbl in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
                rdb.execute(f'DELETE FROM {tbl}')
            rdb.execute("DELETE FROM rows_meta WHERE key='legacy_debt_version'")
            rdb.execute("INSERT OR REPLACE INTO rows_meta VALUES ('legacy_seen', '999999')")
        finally:
            rdb.close()
        # Re-run projector: legacy_debt_version migration resets legacy_seen and seeds the complete idle sid!
        run_projector(file_h, events_from=file_h.projector.events_from)
        rdb = sqlite3.connect(str(file_h.root / 'rows.sqlite3'), isolation_level=None)
        try:
            assert rdb.execute("SELECT value FROM rows_meta WHERE key='legacy_debt_version'").fetchone()[0] == '2'
            assert rdb.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid_idle,)).fetchone() is not None
        finally:
            rdb.close()

        # Verify legacy_collectible returns proof once committed in rows.sqlite3, and None while seeding/behind.
        proj = projector._Projector(file_h.root, {'events_from': 0})
        proj.open()
        try:
            proof = projector.legacy_collectible(proj.db, sid_idle)
            assert proof is not None and proof['sid'] == sid_idle
            proj.seeding[sid_idle] = {}
            assert not any(p['sid'] == sid_idle for p in proj.working_store_candidates(after=None, limit=250)['legacy_ready'])
            proj.seeding.pop(sid_idle, None)
            page = proj.working_store_candidates(after=None, limit=250)
            assert any(p['sid'] == sid_idle for p in page['legacy_ready'])
        finally:
            proj.close()

        # Simulate interrupted legacy deletion (slice limit=1): sets legacy_deleting=True before child deletion,
        # leaving row_sets intact until children finish; verify half-deleted legacy set is NEVER served on fallback!
        done, _ = file_h._delete_legacy_set_slice(sid_idle, limit=1)
        assert not done
        assert json.loads(file_h.store.db.execute(
            'SELECT body FROM row_sets WHERE sid=?', (sid_idle,)).fetchone()[0]).get('legacy_deleting') is True
        # Drop rows.sqlite3 while legacy set is half-deleted: fallback read must refuse half-deleted legacy set!
        for suffix in ('', '-wal', '-shm'):
            (file_h.root / f'rows.sqlite3{suffix}').unlink(missing_ok=True)
        cached = getattr(file_h.store, '_rows_file_reader', None)
        if cached is not None:
            cached[1].db.close()
            file_h.store._rows_file_reader = None
        fallback = file_h.rows('cc-' + sid_idle, limit=10)
        assert fallback['epoch'] is None and fallback['rows'] == []
        # Rebuild after rows-file loss ignores legacy_deleting and rebuilds cleanly from events!
        run_projector(file_h, events_from=0)
        rebuilt_file = file_h.rows('cc-' + sid_idle, limit=10)
        assert rebuilt_file['status'] == 'complete' and len(rebuilt_file['rows']) == 1

        # Finish deleting the obsolete legacy copy while a separate read snapshot is held on host.sqlite3.
        held = sqlite3.connect(f'file:{file_h.root / "host.sqlite3"}?mode=ro', uri=True, isolation_level=None)
        try:
            held.execute('BEGIN')
            held.execute('SELECT COUNT(*) FROM row_sets').fetchone()
            for _ in range(20):
                done, _ = file_h._delete_legacy_set_slice(sid_idle, limit=500)
                if done:
                    break
            assert done
            assert file_h.store.db.execute('SELECT COUNT(*) FROM row_sets WHERE sid=?', (sid_idle,)).fetchone()[0] == 0
            assert file_h.store.db.execute('SELECT COUNT(*) FROM rows WHERE sid=?', (sid_idle,)).fetchone()[0] == 0
        finally:
            held.rollback()
            held.close()
    finally:
        close_host(file_h)

    # Inline return after half-deleted legacy set finishes deletion & backfills fresh epoch cleanly.
    half_root = tmp_path / 'half-inline'
    hh = host_in(half_root, 'inline')
    try:
        sid_h = str(uuid.uuid4())
        hh.store.put('sessions', sid_h, {'native_uuid': sid_h, 'execution_id': 'cc-' + sid_h, 'generation': 1})
        _emit_closed_stream(hh.store, sid_h, 1, 'msg-half', 6, tagged=True)
        _run_inline_project(hh.store, sid_h)
        old_epoch = SqliteRows(hh.store, sid_h).state()['epoch']
        hh._delete_legacy_set_slice(sid_h, limit=1)
    finally:
        close_host(hh)
    hh2 = host_in(half_root, 'inline')
    try:
        _run_inline_project(hh2.store, sid_h)
        st_after = SqliteRows(hh2.store, sid_h).state()
        assert st_after['status'] == 'complete' and st_after['epoch'] != old_epoch
        assert not st_after.get('legacy_deleting')
    finally:
        close_host(hh2)

    # 3. Real SOCK_SEQPACKET <= 61,440-byte candidate pagination, candidate_oversize,
    #    candidate_key_unavailable, and MSG_TRUNC / malformed receive failures on BOTH _Link and reader._Child.
    pkt_root = tmp_path / 'pkt'
    pkt_h = host_in(pkt_root, 'file')
    try:
        sids = []
        # Create 350 closed candidate rows across several sids so paging is forced (> 250 items and > 61,440 B).
        for s_i in range(4):
            sid_p = str(uuid.uuid4())
            sids.append(sid_p)
            pkt_h.store.put('sessions', sid_p, {'native_uuid': sid_p, 'execution_id': 'cc-' + sid_p, 'generation': 1})
        run_projector(pkt_h, events_from=0)
        # Insert 320 synthetic valid closed assistant rows directly into rows.sqlite3 to exercise paging & byte budget.
        rdb = sqlite3.connect(str(pkt_h.root / 'rows.sqlite3'), isolation_level=None)
        try:
            expected_origins = set()
            for s_i, sid_p in enumerate(sids):
                st_body = SqliteRows.empty('complete')
                st_body['built_through'] = 1_000_000
                rdb.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)', (sid_p, json.dumps(st_body)))
                for r_i in range(80):
                    seq_n = s_i * 200 + r_i + 1
                    orig = f'store:{seq_n}'
                    expected_origins.add((sid_p, orig))
                    row_body = {
                        'origin': orig, 'generation': 1, 'scope': 'main', 'seq': r_i, 'ordinal': r_i,
                        'kind': 'assistant', 'status': 'stored', 'stream_stopped': True,
                        'stream_stop_cursor': f'store:{seq_n + 1}', 'closed_through': seq_n + 1,
                        'stream_types': {'0': 'text'}, 'final_blocks': {'0': {'type': 'text', 'frame': f'store:{seq_n + 1}'}},
                        'calls': [], 'text_parts': [], '_text_part_count': 0, 'thinking': {}, 'text_bytes': {},
                    }
                    rdb.execute(
                        'INSERT INTO rows(sid,scope,seq,ordinal,origin,generation,kind,uuid,changed,body_changed,body) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                        (sid_p, 'main', r_i, r_i, orig, 1, 'assistant', f'u-{seq_n}', seq_n, seq_n, json.dumps(row_body)))
            # Add one oversize item (scope > 61,440 bytes) to trigger candidate_oversize while advancing past it!
            big_sid = sids[-1]
            big_scope = 'agent:' + ('X' * 65_000)
            big_orig = 'store:999001'
            big_body = {
                'origin': big_orig, 'generation': 1, 'scope': big_scope, 'seq': 999, 'ordinal': 999,
                'kind': 'assistant', 'status': 'stored', 'stream_stopped': True,
                'stream_stop_cursor': 'store:999002', 'closed_through': 999002,
                'stream_types': {'0': 'text'}, 'final_blocks': {'0': {'type': 'text', 'frame': 'store:999002'}},
                'calls': [], 'text_parts': [], '_text_part_count': 0, 'thinking': {}, 'text_bytes': {},
            }
            rdb.execute(
                'INSERT INTO rows(sid,scope,seq,ordinal,origin,generation,kind,uuid,changed,body_changed,body) '
                'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                (big_sid, big_scope, 999, 999, big_orig, 1, 'assistant', 'u-big', 999001, 999001, json.dumps(big_body)))
        finally:
            rdb.close()

        proj = projector._Projector(pkt_h.root, {'events_from': 0})
        proj.open()
        try:
            # Verify every candidate page fits <= 61,440 bytes as compact ASCII JSON over real SOCK_SEQPACKET!
            a_sock, b_sock = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            try:
                seen_origins = set()
                oversize_errors = []
                after = None
                pages = 0
                while True:
                    page = proj.working_store_candidates(after=after, limit=250)
                    env = {'op': 'working_store_candidates', 'token': f't-{pages}', **page}
                    raw_pkt = json.dumps(env, separators=(',', ':'), ensure_ascii=True).encode('ascii')
                    assert len(raw_pkt) <= projector.LINK_PACKET_BUDGET
                    a_sock.send(raw_pkt)
                    got_raw, _anc, flags, _addr = b_sock.recvmsg(65536)
                    assert not (flags & socket.MSG_TRUNC)
                    decoded = json.loads(got_raw.decode('ascii'))
                    for c in decoded['candidates']:
                        seen_origins.add((c['sid'], c['origin']))
                    oversize_errors.extend(decoded.get('errors') or [])
                    pages += 1
                    if not decoded['has_more']:
                        break
                    after = decoded['next']
                assert pages >= 2
                assert seen_origins == expected_origins
                assert any(e.get('code') == 'candidate_oversize' for e in oversize_errors)

                # Test candidate_key_unavailable: an unbounded selection key (huge sid > budget) returns
                # fixed-size hash error with no advanced continuation!
                huge_sid = '0' * 65_000
                st_huge = SqliteRows.empty('complete')
                st_huge['built_through'] = 100
                with proj.store.batch():
                    proj.db.execute('DELETE FROM rows')
                    proj.db.execute('DELETE FROM row_sets')
                    proj.db.execute('INSERT INTO row_sets VALUES (?,?)', (huge_sid, json.dumps(st_huge)))
                    proj.db.execute(
                        'INSERT INTO rows(sid,scope,seq,ordinal,origin,generation,kind,uuid,changed,body_changed,body) '
                        'VALUES (?,?,?,?,?,?,?,?,?,?,?)', (
                        huge_sid, 'main', 0, 0, 'store:1', 1, 'assistant', 'u-huge', 1, 1, json.dumps({
                            'origin': 'store:1', 'generation': 1, 'scope': 'main', 'seq': 0, 'ordinal': 0,
                            'kind': 'assistant', 'status': 'stored', 'stream_stopped': True,
                            'stream_stop_cursor': 'store:2', 'closed_through': 2,
                            'stream_types': {'0': 'text'}, 'final_blocks': {'0': {'type': 'text', 'frame': 'store:2'}},
                            'calls': [], 'text_parts': [], '_text_part_count': 0, 'thinking': {}, 'text_bytes': {},
                        })))
                bad_page = proj.working_store_candidates(after=None, limit=250)
                bad_raw = json.dumps({'op': 'working_store_candidates', 'token': 'tok', **bad_page},
                                     separators=(',', ':'), ensure_ascii=True).encode('ascii')
                assert len(bad_raw) <= projector.LINK_PACKET_BUDGET
                assert any(e.get('code') == 'candidate_key_unavailable' and e.get('key_sha256')
                           for e in bad_page['errors'])
                assert bad_page['next'] is None and bad_page['has_more'] is False
            finally:
                a_sock.close()
                b_sock.close()
        finally:
            proj.close()

        # Verify MSG_TRUNC and malformed packets fail visibly on BOTH _Link._from_projector AND reader._Child._from_child.
        async def test_receive_failures():
            loop = asyncio.get_running_loop()

            # (a) _Link._from_projector: MSG_TRUNC fails pending candidate future visibly!
            for fault in ('trunc', 'malformed'):
                link = projector._Link(pkt_h, 'file')
                s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                try:
                    s1.setblocking(False)
                    link.sock = s1
                    link.loop = loop
                    fut = loop.create_future()
                    link.waiting[1] = fut
                    if fault == 'trunc':
                        class _TruncSock:
                            def recvmsg(self, n):
                                return (b'{"op":"working_store_candidates"', [], socket.MSG_TRUNC, None)
                            def fileno(self):
                                return s1.fileno()
                            def close(self):
                                s1.close()
                        link.sock = _TruncSock()
                        link._from_projector()
                    else:
                        s2.send(b'{not-valid-json')
                        link._from_projector()
                    assert fut.done()
                    with pytest.raises(RuntimeError):
                        fut.result()
                    assert link.sock is None
                finally:
                    s1.close()
                    s2.close()

            # (b) reader.ChildLink._from_child: MSG_TRUNC and malformed packets invoke on_message({'op':'failed',...}) & _gone!
            for fault in ('trunc', 'malformed'):
                messages = []
                stub_fork = SimpleNamespace(children=set(), alive=False)
                child = reader.ChildLink(pkt_h, stub_fork, 'projector', 'claude_headless.projector:main',
                                         'claude-projector', on_message=messages.append, wanted=lambda: False)
                s1, s2 = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                try:
                    s1.setblocking(False)
                    child.sock = s1
                    child.loop = loop
                    if fault == 'trunc':
                        class _TruncSock:
                            def recvmsg(self, n):
                                return (b'{"op":"status"', [], socket.MSG_TRUNC, None)
                            def fileno(self):
                                return s1.fileno()
                            def close(self):
                                s1.close()
                        child.sock = _TruncSock()
                        child._from_child()
                    else:
                        s2.send(b'not-json')
                        child._from_child()
                    assert any(m.get('op') == 'failed' for m in messages), (fault, messages)
                    assert child.sock is None
                finally:
                    s1.close()
                    s2.close()

        asyncio.run(test_receive_failures())
    finally:
        close_host(pkt_h)

    # 4. Bounded resumable candidate discovery in BOTH inline and file modes ([ap:LK0DQU]):
    #    - Many retired & ineligible rows across enough row_sets to require multiple bounded slices
    #    - Repeated empty eligible pages that still advance resumable selection keys safely
    #    - Finite per-pass SQLite LIMIT / inspection proof (no full-history fetchall + Python slicing)
    #    - Cooperative 20 ms deadline respected DURING discovery (not only after discovery returns)
    #    - Legacy-before-source ordering preserved across multi-slice walks in file mode
    #    - Old active origin & stopped-before-final origin NEVER marked retired or swallowed by stream_floors
    #      across a multi-page sid, then discovered & retired once they later finalize, followed by
    #      sound multi-page stream_floors compaction.
    import re as _re
    limit_re = _re.compile(r'\bLIMIT\s+(\d+)\b', _re.IGNORECASE)

    def _emit_open_stream(store: Store, sid: str, gen: int, msg_id: str, *,
                          scope_parent: str | None = None, stop_before_final: bool = False,
                          base_time: float = 1800010000.0) -> dict:
        """Emit an active (or stopped-before-final) streamed assistant turn without its final assistant frames."""
        t = base_time
        stdout_path = store.path(sid, gen, 'stdout')
        private_dir(stdout_path.parent)
        offset_box = [stdout_path.stat().st_size if stdout_path.exists() else 0]
        cursors = {}

        def wrap_stream(inner: dict) -> dict:
            ev = {'type': 'stream_event', 'event': inner}
            if scope_parent is not None:
                ev['parent_tool_use_id'] = scope_parent
            return ev

        with stdout_path.open('ab') as fh, store.batch():
            def emit(frame: dict) -> str:
                nonlocal t
                t += 0.01
                return _write_frame(store, sid, gen, frame, tagged=True, stamp=t,
                                    file_handle=fh, offset_box=offset_box)

            cursors['start'] = emit(wrap_stream({'type': 'message_start', 'message': {'id': msg_id, 'role': 'assistant'}}))
            emit(wrap_stream({'type': 'content_block_start', 'index': 0, 'content_block': {'type': 'text', 'text': ''}}))
            cursors['text_deltas'] = [
                emit(wrap_stream({'type': 'content_block_delta', 'index': 0,
                                  'delta': {'type': 'text_delta', 'text': f'open-{i} '}}))
                for i in range(6)
            ]
            emit(wrap_stream({'type': 'content_block_stop', 'index': 0}))
            call_id = f'toolu_{msg_id}'
            emit(wrap_stream({'type': 'content_block_start', 'index': 1,
                              'content_block': {'type': 'tool_use', 'id': call_id, 'name': 'Read', 'input': {}}}))
            cursors['input_deltas'] = [
                emit(wrap_stream({'type': 'content_block_delta', 'index': 1,
                                  'delta': {'type': 'input_json_delta', 'partial_json': '{"file_path":"'}})),
                emit(wrap_stream({'type': 'content_block_delta', 'index': 1,
                                  'delta': {'type': 'input_json_delta', 'partial_json': '/late/path"}'}})),
            ]
            cursors['stop_tool'] = emit(wrap_stream({'type': 'content_block_stop', 'index': 1}))
            if stop_before_final:
                cursors['message_stop'] = emit(wrap_stream({'type': 'message_stop'}))
            fh.flush()
        cursors['call_id'] = call_id
        cursors['msg_id'] = msg_id
        cursors['scope_parent'] = scope_parent
        return cursors

    def _finalize_open_stream(store: Store, sid: str, gen: int, cursors: dict, *,
                              need_message_stop: bool = True, base_time: float = 1800020000.0) -> None:
        """Emit the final assistant frames (and message_stop when needed) for an earlier open stream."""
        t = base_time
        stdout_path = store.path(sid, gen, 'stdout')
        offset_box = [stdout_path.stat().st_size if stdout_path.exists() else 0]
        scope_parent = cursors['scope_parent']
        msg_id = cursors['msg_id']
        call_id = cursors['call_id']
        with stdout_path.open('ab') as fh, store.batch():
            def emit(frame: dict) -> str:
                nonlocal t
                t += 0.01
                return _write_frame(store, sid, gen, frame, tagged=True, stamp=t,
                                    file_handle=fh, offset_box=offset_box)

            for idx_b, content in (
                (0, [{'type': 'text', 'text': 'late finalized text'}]),
                (1, [{'type': 'tool_use', 'id': call_id, 'name': 'Read', 'input': {'file_path': '/late/path'}}]),
            ):
                emit({'type': 'assistant', 'uuid': f'{msg_id}-fin-{idx_b}', 'session_id': sid,
                      **({'parent_tool_use_id': scope_parent} if scope_parent else {}),
                      'message': {'id': msg_id, 'role': 'assistant', 'content': content}})
            if need_message_stop:
                ev = {'type': 'stream_event', 'event': {'type': 'message_stop'}}
                if scope_parent is not None:
                    ev['parent_tool_use_id'] = scope_parent
                emit(ev)
            fh.flush()

    def _assert_bounded_sql(sql_log: list[str], max_limit: int, label: str) -> None:
        set_queries = [s for s in sql_log if 'FROM main.row_sets' in s or 'FROM row_sets' in s]
        row_queries = [s for s in sql_log if 'FROM main.rows' in s or 'FROM rows' in s]
        # Every discovery scan over row_sets/rows with ORDER BY must carry an explicit bounded LIMIT.
        for q in set_queries:
            if 'ORDER BY sid' in q:
                m = limit_re.search(q)
                assert m is not None, f'{label}: unbounded row_sets query: {q}'
                assert int(m.group(1)) <= max_limit + 1, f'{label}: row_sets LIMIT {m.group(1)} > {max_limit + 1}: {q}'
        for q in row_queries:
            if 'ORDER BY changed, ordinal, origin' in q:
                m = limit_re.search(q)
                assert m is not None, f'{label}: unbounded rows query: {q}'
                assert int(m.group(1)) <= max_limit + 1, f'{label}: rows LIMIT {m.group(1)} > {max_limit + 1}: {q}'
        # Total rows/row_sets SELECT queries per pass must stay bounded, never walking all 90+ row_sets at once.
        ordered_row_q = [q for q in row_queries if 'ORDER BY changed, ordinal, origin' in q]
        assert len(ordered_row_q) <= max_limit, f'{label}: too many rows scans in one pass ({len(ordered_row_q)})'

    for mode in ('inline', 'file'):
        bd_root = tmp_path / f'bounded-disc-{mode}'
        bd_h = host_in(bd_root, mode)
        try:
            page_limit = 25
            sid_main = '100-main-' + str(uuid.uuid4())
            sid_tail = '200-tail-' + str(uuid.uuid4())

            # Create sid_main and sid_tail as real sessions first.
            for s in (sid_main, sid_tail):
                bd_h.store.put('sessions', s, {'native_uuid': s, 'execution_id': 'cc-' + s,
                                               'generation': 1, 'state': 'ready', 'owner': 'host'})

            # In sid_main:
            # 1) Old active open stream R_old (gen=1, main) — stays unfinished during Walk 1!
            r_old = _emit_open_stream(bd_h.store, sid_main, 1, 'msg-old-active', stop_before_final=False)
            # 2) Stopped-before-final stream R_sbf (gen=1, agent:sbf) — stream_stopped=True but missing finals!
            r_sbf = _emit_open_stream(bd_h.store, sid_main, 1, 'msg-sbf-open',
                                      scope_parent='sbf', stop_before_final=True)
            # 3) 40 real closed streams in gen=2 that are already retired BEFORE Walk 1 (so >32 origins in
            #    ws['continuations']['stream']['origins'] sit ABOVE R_old and R_sbf, spanning >1 page of limit=25!).
            retired_origins_main = []
            for k in range(40):
                ck = _emit_closed_stream(bd_h.store, sid_main, 2, f'msg-ret-{k}', 3, tagged=True,
                                         base_time=1800011000.0 + k * 5.0)
                retired_origins_main.append(int(ck['start'].rsplit(':', 1)[1]))
            # 4) 1 real later eligible closed stream R_late (gen=3, main) AFTER all 40 retired streams!
            r_late = _emit_closed_stream(bd_h.store, sid_main, 3, 'msg-late-elig', 12, tagged=True,
                                         base_time=1800015000.0)
            # In sid_tail: 1 real closed stream R_tail (with legacy copy kept in file mode for legacy-before-source).
            r_tail = _emit_closed_stream(bd_h.store, sid_tail, 1, 'msg-tail-elig', 12, tagged=True,
                                         base_time=1800016000.0)

            # Project sid_main and sid_tail through real RowProjector!
            if mode == 'inline':
                _run_inline_project(bd_h.store, sid_main)
                _run_inline_project(bd_h.store, sid_tail)
            else:
                # Project sid_tail inline first so host.sqlite3 keeps a legacy copy that file mode must delete first!
                _run_inline_project(bd_h.store, sid_tail)
                run_projector(bd_h, events_from=0)

            # Pre-retire the 40 gen=2 streams in sid_main's working_store (leaving R_old, R_sbf, R_late unretired).
            with bd_h.store.batch():
                ws_m = bd_h.store._working_store_row(sid_main)
                ws_m.setdefault('continuations', {})['stream'] = {
                    'through': 0,
                    'origins': sorted(retired_origins_main),
                }
                bd_h.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                      (sid_main, json.dumps(ws_m, ensure_ascii=False, separators=(',', ':'))))

            # Populate 90 prior row_sets (000-..089-) BEFORE sid_main so discovery requires multiple bounded slices
            # and repeated empty eligible pages before ever reaching sid_main or sid_tail:
            # - 30 skipped row_sets (unreadable, source_complete=False, tombstoned, 0-row complete)
            # - 40 retired row_sets (2 retired assistant rows each = 80 retired rows)
            # - 20 ineligible row_sets (2 unfinished partial assistant rows each = 40 ineligible rows)
            target_db = (sqlite3.connect(str(bd_h.root / 'rows.sqlite3'), isolation_level=None)
                         if mode == 'file' else bd_h.store.db)
            try:
                with bd_h.store.batch():
                    for idx_s in range(90):
                        psid = f'000-prior-{idx_s:03d}'
                        if idx_s < 10:
                            # Unreadable set
                            st_p = SqliteRows.empty('unreadable')
                            st_p['built_through'] = 100
                            target_db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                              (psid, json.dumps(st_p)))
                        elif idx_s < 20:
                            # source_complete=False set
                            st_p = SqliteRows.empty('complete')
                            st_p['built_through'] = 100
                            st_p['source_complete'] = False
                            target_db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                              (psid, json.dumps(st_p)))
                        elif idx_s < 30:
                            # Empty complete set (0 assistant rows)
                            st_p = SqliteRows.empty('complete')
                            st_p['built_through'] = 100
                            target_db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                              (psid, json.dumps(st_p)))
                        elif idx_s < 70:
                            # Complete set with 2 already-retired assistant rows
                            st_p = SqliteRows.empty('complete')
                            st_p['built_through'] = 500
                            target_db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                              (psid, json.dumps(st_p)))
                            ret_seqs = []
                            for r_i in range(2):
                                seq_n = 10 + r_i * 5
                                ret_seqs.append(seq_n)
                                orig = f'{bd_h.store.identity}:{seq_n}'
                                rbody = {
                                    'origin': orig, 'generation': 1, 'scope': 'main', 'seq': r_i, 'ordinal': r_i,
                                    'kind': 'assistant', 'status': 'stored', 'stream_stopped': True,
                                    'stream_stop_cursor': f'{bd_h.store.identity}:{seq_n + 1}',
                                    'closed_through': seq_n + 1,
                                    'stream_types': {'0': 'text'},
                                    'final_blocks': {'0': {'type': 'text', 'frame': f'{bd_h.store.identity}:{seq_n + 1}'}},
                                    'calls': [], 'text_parts': [], '_text_part_count': 0, 'thinking': {}, 'text_bytes': {},
                                }
                                target_db.execute(
                                    'INSERT INTO rows(sid,scope,seq,ordinal,origin,generation,kind,uuid,changed,body_changed,body) '
                                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                                    (psid, 'main', r_i, r_i, orig, 1, 'assistant', f'u-{psid}-{r_i}',
                                     seq_n, seq_n, json.dumps(rbody)))
                            ws_p = bd_h.store._working_store_row(psid)
                            ws_p.setdefault('continuations', {})['stream'] = {'through': max(ret_seqs), 'origins': []}
                            bd_h.store.db.execute('INSERT OR REPLACE INTO working_store VALUES (?,?)',
                                                  (psid, json.dumps(ws_p, ensure_ascii=False, separators=(',', ':'))))
                        else:
                            # Complete set with 2 permanently ineligible (partial/unstopped) assistant rows
                            st_p = SqliteRows.empty('complete')
                            st_p['built_through'] = 500
                            target_db.execute('INSERT OR REPLACE INTO row_sets VALUES (?,?)',
                                              (psid, json.dumps(st_p)))
                            for r_i in range(2):
                                seq_n = 10 + r_i * 5
                                orig = f'{bd_h.store.identity}:{seq_n}'
                                rbody = {
                                    'origin': orig, 'generation': 1, 'scope': 'main', 'seq': r_i, 'ordinal': r_i,
                                    'kind': 'assistant', 'status': 'partial', 'stream_stopped': False,
                                    'stream_types': {'0': 'text'}, 'final_blocks': {},
                                    'calls': [], 'text_parts': [], '_text_part_count': 0, 'thinking': {}, 'text_bytes': {},
                                }
                                target_db.execute(
                                    'INSERT INTO rows(sid,scope,seq,ordinal,origin,generation,kind,uuid,changed,body_changed,body) '
                                    'VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                                    (psid, 'main', r_i, r_i, orig, 1, 'assistant', f'u-{psid}-{r_i}',
                                     seq_n, seq_n, json.dumps(rbody)))
            finally:
                if mode == 'file':
                    target_db.close()

            # --- Walk 1: drive real Host.maintain_working_store(limit=25) across all bounded passes ---
            # Keep one live _Projector instance across passes in file mode (matching real Projector process
            # behavior, including its in-memory floor_scan accumulator across multi-page sids).
            file_proj = None
            per_pass_sql = []
            per_pass_pages = []
            tail_events_order = []

            if mode == 'file':
                file_proj = projector._Projector(bd_h.root, {'events_from': 0})
                file_proj.open()
                bd_h.projector.state = 'serving'

                async def bounded_file_candidates(after=None, limit=250, timeout=10.0):
                    sql_log = []
                    file_proj.db.set_trace_callback(sql_log.append)
                    try:
                        page = file_proj.working_store_candidates(after=after, limit=limit)
                    finally:
                        file_proj.db.set_trace_callback(None)
                    raw_pkt = json.dumps({**page, 'token': 't-bd'}, separators=(',', ':'),
                                         ensure_ascii=True).encode('ascii')
                    assert len(raw_pkt) <= projector.LINK_PACKET_BUDGET
                    per_pass_sql.append(sql_log)
                    per_pass_pages.append(page)
                    return page

                monkeypatch.setattr(bd_h.projector, 'working_store_candidates', bounded_file_candidates)
                orig_del_leg = bd_h._delete_legacy_set_slice
                orig_retire = bd_h.store.retire_stream_batch

                def spy_del_leg(sid_arg, limit=500):
                    if sid_arg == sid_tail:
                        tail_events_order.append('legacy_delete')
                    return orig_del_leg(sid_arg, limit=limit)

                def spy_retire(cand, **kw):
                    if cand.get('sid') == sid_tail:
                        tail_events_order.append('source_retire')
                    return orig_retire(cand, **kw)

                monkeypatch.setattr(bd_h, '_delete_legacy_set_slice', spy_del_leg)
                monkeypatch.setattr(bd_h.store, 'retire_stream_batch', spy_retire)
            else:
                orig_inline_cands = bd_h._inline_working_store_candidates

                def traced_inline_cands(after=None, limit=250, *, deadline=None):
                    sql_log = []
                    bd_h.store.db.set_trace_callback(sql_log.append)
                    try:
                        res = orig_inline_cands(after=after, limit=limit, deadline=deadline)
                    finally:
                        bd_h.store.db.set_trace_callback(None)
                    per_pass_sql.append(sql_log)
                    per_pass_pages.append({
                        'candidates': res[0], 'legacy_ready': [], 'next': res[2], 'has_more': res[3],
                    })
                    return res

                monkeypatch.setattr(bd_h, '_inline_working_store_candidates', traced_inline_cands)

            try:
                old_delta_seqs = [int(c.rsplit(':', 1)[1]) for c in r_old['text_deltas'] + r_old['input_deltas']]
                sbf_delta_seqs = [int(c.rsplit(':', 1)[1]) for c in r_sbf['text_deltas'] + r_sbf['input_deltas']]
                old_origin_seq = int(r_old['start'].rsplit(':', 1)[1])
                sbf_origin_seq = int(r_sbf['start'].rsplit(':', 1)[1])
                late_origin_seq = int(r_late['start'].rsplit(':', 1)[1])
                tail_origin_seq = int(r_tail['start'].rsplit(':', 1)[1])

                empty_advancing_pages = 0
                prev_after = None
                passes = 0
                for _ in range(40):
                    passes += 1
                    mres = asyncio.run(bd_h.maintain_working_store(limit=page_limit))
                    assert mres['status'] == 'ok', mres
                    _assert_bounded_sql(per_pass_sql[-1], page_limit, f'{mode}-walk1-pass{passes}')
                    last_page = per_pass_pages[-1]
                    if (not last_page['candidates'] and not last_page['legacy_ready']
                            and last_page['has_more']):
                        empty_advancing_pages += 1
                        assert bd_h._ws_after is not None
                        if prev_after is not None:
                            assert tuple(bd_h._ws_after) > tuple(prev_after), (prev_after, bd_h._ws_after)
                    prev_after = bd_h._ws_after
                    if bd_h._ws_after is None:
                        break
                assert bd_h._ws_after is None, f'{mode}: bounded traversal did not finish in 40 passes'
                assert passes >= 7, f'{mode}: expected >=7 bounded passes across 92 row_sets + 160+ rows, got {passes}'
                assert empty_advancing_pages >= 4, f'{mode}: expected >=4 empty advancing pages, got {empty_advancing_pages}'

                # Later eligible streams R_late and R_tail MUST be reached and retired!
                ws_main_1 = bd_h.store._working_store_row(sid_main)
                ws_tail_1 = bd_h.store._working_store_row(sid_tail)
                assert _stream_retired(ws_main_1, late_origin_seq), f'{mode}: R_late not retired'
                assert _stream_retired(ws_tail_1, tail_origin_seq), f'{mode}: R_tail not retired'
                for stop_cur in (r_late['stop_tool'], r_tail['stop_tool']):
                    sseq = int(stop_cur.rsplit(':', 1)[1])
                    det = json.loads(bd_h.store.db.execute('SELECT detail FROM events WHERE seq=?', (sseq,)).fetchone()[0])
                    assert det.get('working_store') == {'schema': 1, 'deltas_collected': True}
                if mode == 'file':
                    assert bd_h.store.db.execute('SELECT 1 FROM row_sets WHERE sid=?', (sid_tail,)).fetchone() is None
                    assert tail_events_order[0] == 'legacy_delete' and 'source_retire' in tail_events_order

                # Old active R_old and stopped-before-final R_sbf MUST stay unretired, intact, and BELOW floor!
                assert not _stream_retired(ws_main_1, old_origin_seq), f'{mode}: R_old prematurely retired!'
                assert not _stream_retired(ws_main_1, sbf_origin_seq), f'{mode}: R_sbf prematurely retired!'
                st_cont_1 = (ws_main_1.get('continuations') or {}).get('stream') or {}
                assert int(st_cont_1.get('through', 0) or 0) < min(old_origin_seq, sbf_origin_seq), (
                    f'{mode}: retirement floor swallowed active/unfinalized origin: {st_cont_1}')
                for seq_keep in old_delta_seqs + sbf_delta_seqs:
                    assert bd_h.store.db.execute('SELECT 1 FROM events WHERE seq=?', (seq_keep,)).fetchone() is not None

                # Permanently ineligible prior rows were NOT marked retired merely to advance a watermark!
                for idx_s in range(70, 90):
                    ws_inel = bd_h.store._working_store_row(f'000-prior-{idx_s:03d}')
                    assert not _stream_retired(ws_inel, 10) and not _stream_retired(ws_inel, 15)

                # --- Cooperative 20 ms deadline DURING discovery proof ---
                if mode == 'inline':
                    ticks = [0]
                    orig_m = bd_h.monotonic

                    def fast_expire():
                        ticks[0] += 1
                        # First call sets deadline=0.020; next 3 calls stay <0.020; 5th call expires!
                        return 0.0 if ticks[0] <= 4 else 10.0

                    monkeypatch.setattr(bd_h, 'monotonic', fast_expire)
                    try:
                        c_dl, _, n_dl, hm_dl, _ = bd_h._inline_working_store_candidates(after=None, limit=250)
                    finally:
                        monkeypatch.setattr(bd_h, 'monotonic', orig_m)
                    assert hm_dl is True and n_dl is not None and n_dl[0] < '000-prior-010', (
                        f'inline discovery did not respect 20 ms deadline mid-scan: next={n_dl}')
                else:
                    ticks = [0]

                    def fast_expire_proj():
                        ticks[0] += 1
                        return 0.0 if ticks[0] <= 4 else 10.0

                    p_dl = file_proj.working_store_candidates(after=None, limit=250, now=fast_expire_proj)
                    assert p_dl['has_more'] is True and p_dl['next'] is not None and p_dl['next'][0] < '000-prior-010', (
                        f'file discovery did not respect 20 ms deadline mid-scan: next={p_dl["next"]}')

                # --- Now finalize R_old BEFORE Walk 2, then finalize R_sbf MID-WALK after _ws_after passes it! ---
                _finalize_open_stream(bd_h.store, sid_main, 1, r_old, need_message_stop=True, base_time=1800020000.0)
                if mode == 'inline':
                    _run_inline_project(bd_h.store, sid_main)
                else:
                    file_proj.close()
                    file_proj = None
                    run_projector(bd_h, events_from=0)
                    file_proj = projector._Projector(bd_h.root, {'events_from': 0})
                    file_proj.open()

                # Walk 2: bounded passes traverse all 90+ prior row_sets and multi-page sid_main; once _ws_after
                # steps into sid_main past R_sbf's initial position, finalize R_sbf mid-walk WITHOUT resetting
                # _ws_after and prove BOTH R_old and R_sbf are discovered and retired without skipping either!
                bd_h._ws_after = None
                sbf_finalized_mid_walk = False
                for w2 in range(40):
                    mres2 = asyncio.run(bd_h.maintain_working_store(limit=page_limit))
                    assert mres2['status'] == 'ok', mres2
                    _assert_bounded_sql(per_pass_sql[-1], page_limit, f'{mode}-walk2-pass{w2 + 1}')
                    if (not sbf_finalized_mid_walk and bd_h._ws_after is not None
                            and bd_h._ws_after[0] == sid_main
                            and bd_h._ws_after[1] < (1 << 63) - 1):
                        # _ws_after is mid-sid_main (past R_sbf's original early changed): finalize R_sbf now!
                        _finalize_open_stream(bd_h.store, sid_main, 1, r_sbf,
                                              need_message_stop=False, base_time=1800021000.0)
                        if mode == 'inline':
                            _run_inline_project(bd_h.store, sid_main)
                        else:
                            file_proj.close()
                            file_proj = None
                            run_projector(bd_h, events_from=0)
                            file_proj = projector._Projector(bd_h.root, {'events_from': 0})
                            file_proj.open()
                        sbf_finalized_mid_walk = True
                    if bd_h._ws_after is None:
                        break
                assert sbf_finalized_mid_walk, f'{mode}: Walk 2 never paused mid-sid_main as expected'
                assert bd_h._ws_after is None
                ws_main_2 = bd_h.store._working_store_row(sid_main)
                assert _stream_retired(ws_main_2, old_origin_seq), f'{mode}: later-finalized R_old was skipped!'
                assert _stream_retired(ws_main_2, sbf_origin_seq), f'{mode}: mid-walk finalized R_sbf was skipped!'
                for seq_gone in old_delta_seqs + sbf_delta_seqs:
                    assert bd_h.store.db.execute('SELECT 1 FROM events WHERE seq=?', (seq_gone,)).fetchone() is None
                for stop_cur in (r_old['stop_tool'], r_sbf['stop_tool']):
                    sseq = int(stop_cur.rsplit(':', 1)[1])
                    det = json.loads(bd_h.store.db.execute('SELECT detail FROM events WHERE seq=?', (sseq,)).fetchone()[0])
                    assert det.get('working_store') == {'schema': 1, 'deltas_collected': True}

                # Walk 3: now that sid_main has ZERO active/unfinalized origins left, a full multi-page bounded
                # walk compacts all 43 retired origins into stream.through cleanly!
                for w3 in range(40):
                    mres3 = asyncio.run(bd_h.maintain_working_store(limit=page_limit))
                    assert mres3['status'] == 'ok', mres3
                    _assert_bounded_sql(per_pass_sql[-1], page_limit, f'{mode}-walk3-pass{w3 + 1}')
                    if bd_h._ws_after is None:
                        break
                assert bd_h._ws_after is None
                ws_main_3 = bd_h.store._working_store_row(sid_main)
                st_cont_3 = (ws_main_3.get('continuations') or {}).get('stream') or {}
                assert int(st_cont_3.get('through', 0) or 0) >= late_origin_seq, (
                    f'{mode}: multi-page stream_floors did not compact after all origins finalized: {st_cont_3}')
                assert st_cont_3.get('origins') == [], f'{mode}: uncompacted origins remain: {st_cont_3}'
            finally:
                if file_proj is not None:
                    file_proj.close()
        finally:
            close_host(bd_h)


# --------------------------------------------------------------------------------------------- Test 4

def test_cursors_local_revisions_completeness_and_raw_errors(tmp_path, monkeypatch):
    """Contract §6.3 & §9.2: event_head non-retreat + zero seq reuse; per-sid local revision isolation;
    held Reader subscribe wake on own revision/loss only (ignoring other sids' allocation heads);
    coded raw_unavailable through core/Reader envelopes & RowsSource 502; typed event_not_retained;
    ENODATA keeping R2 410 short-read + source_complete=False; generic non-public OSError."""
    root = tmp_path / 'cursors'
    host = host_in(root, 'inline')
    try:
        st = host.store
        sid_a, sid_b = str(uuid.uuid4()), str(uuid.uuid4())
        for s in (sid_a, sid_b):
            st.put('sessions', s, {'native_uuid': s, 'execution_id': 'cc-' + s,
                                   'generation': 1, 'state': 'exited', 'owner': 'gone'})

        # 1. event_head never retreats across prefix, middle, tail, and whole-session deletions (zero seq reuse).
        seqs = []
        with st.batch():
            for i in range(10):
                c = st.event(sid_a if i < 6 else sid_b, 1, 'fixture', {'i': i})
                seqs.append(int(c.rsplit(':', 1)[1]))
        assert st.event_head() == seqs[-1] == 10
        with st.batch():
            st.db.execute('DELETE FROM events WHERE seq IN (1, 5, 10)')  # prefix, middle, tail
        assert st.event_head() == 10
        with st.batch():
            st.db.execute('DELETE FROM events WHERE sid=?', (sid_b,))  # whole-session
        assert st.event_head() == 10
        next_cur = st.event(sid_a, 1, 'fixture', {'i': 11})
        assert int(next_cur.rsplit(':', 1)[1]) == 11 and st.event_head() == 11

        # 2. Per-sid local revisions isolate unrelated session collection & replay coverage.
        cur_a = _emit_closed_stream(st, sid_a, 1, 'msg-a', 9, tagged=True)
        cur_b = _emit_closed_stream(st, sid_b, 1, 'msg-b', 9, tagged=True)
        _run_inline_project(st, sid_a)
        _run_inline_project(st, sid_b)

        # Retire ONLY sid_a.
        plan_a = retirement_plan(
            json.loads(st.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?',
                                     (sid_a, cur_a['start'])).fetchone()[0]),
            SqliteRows(st, sid_a).state(),
            {'store': st.identity, 'store_epoch': '0', 'sid': sid_a})
        assert plan_a is not None
        r_a = st.retire_stream_batch(plan_a, limit=250)
        assert r_a['status'] == 'complete' and r_a['events_removed'] > 0
        rev_a = st.source_revision(sid_a)
        assert rev_a >= 1 and st.source_revision(sid_b) == 0

        # Replay coverage & replay_complete predicate.
        page_a = st.replay(cursor=None, sid=sid_a, limit=200)
        assert page_a['gap'] is True
        assert page_a['retention']['schema'] == 1
        assert page_a['retention']['revision'] == rev_a
        assert page_a['retention']['reason'] == 'finalized_stream_compaction'
        for dom in ('rows', 'activity', 'inputs', 'incidents'):
            assert replay_complete(page_a, dom) is True
        assert replay_complete(page_a, 'raw_events') is False
        # Unrelated session sid_b is completely untouched.
        page_b = st.replay(cursor=None, sid=sid_b, limit=200)
        assert page_b['gap'] is False and page_b['retention']['revision'] == 0
        assert replay_complete(page_b, 'rows') is True
        # Unknown schema or unclassified gap returns False.
        assert replay_complete({'gap': True, 'retention': {'schema': 99, 'complete': {'rows': True}}}, 'rows') is False
        assert replay_complete({'gap': True}, 'rows') is False

        # 3. Held Reader subscribe wakes ONLY on own-sid revision/forget advance (never on other sids' allocation
        #    heads) AND the actual re-ask after _Wake replies immediately (even at tail cursor with gap=False)
        #    instead of re-holding with a new baseline!
        reads = reader._Reads(host.root, {})
        try:
            after_b = st.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid_b,)).fetchone()[0]
            rev_b0 = st.source_revision(sid_b)
            sub_pkt_b = {'method': 'subscribe', 'params': {
                'execution_id': 'cc-' + sid_b, 'cursor': f'{st.identity}:{after_b}'}}
            sub_text_b = json.dumps({'packet': sub_pkt_b}).encode('utf-8')
            kind_sub, hold_b = reader._Job(reader._Request(sub_text_b, None, False)).run(reads)
            assert kind_sub == 'hold' and hold_b == ('subscribe', sid_b, after_b, rev_b0)
            # Exercise real _Reader._hold -> _Wake.run -> _Reader._woke -> _Job.run (+ _Request subscribe_rev)!
            async def run_hold_wake_reask(pkt_bytes, hold_val, *, expect_reply, after_mutation):
                import collections
                s_a, s_b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
                s_a.setblocking(False)
                front = object.__new__(reader._Reader)
                front.loop = asyncio.get_running_loop()
                front.closing = False
                front.held = {}
                front.counts = collections.Counter()
                front.status_dirty = False
                front.watching = True  # avoid spawning background watcher callback
                front.data_version = None
                front.pending = 0
                front.query_jobs = collections.deque()
                front.bulk_jobs = collections.deque()
                front.workers = {}
                try:
                    conn = reader._Conn(s_a, pkt_bytes, 'subscribe')
                    front._hold(conn, hold_val)
                    assert conn.subscribe_rev == hold_val[3]
                    after_mutation()
                    op_w, woke_keys = reader._Wake([(conn.key, conn.hold)]).run(reads)
                    assert op_w == 'woke'
                    if not expect_reply:
                        assert woke_keys == []
                        re_k, _ = reader._Job(reader._Request(pkt_bytes, None, False, conn.subscribe_rev)).run(reads)
                        assert re_k == 'hold'
                        return None
                    assert woke_keys == [conn.key]
                    front._woke(woke_keys)
                    assert len(front.query_jobs) == 1
                    woken_job = front.query_jobs.popleft()
                    # Exercise both direct _Job(conn).run(reads) and serialized _Request(..., subscribe_rev) path!
                    re_k1, re_raw1 = woken_job.run(reads)
                    re_k2, re_raw2 = reader._Job(
                        reader._Request(pkt_bytes, None, False, woken_job.conn.subscribe_rev)).run(reads)
                    assert re_k1 == 'reply' and re_k2 == 'reply'
                    return json.loads(re_raw1[8:].decode('utf-8')), json.loads(re_raw2[8:].decode('utf-8'))
                finally:
                    front._unhold(conn)
                    s_a.close()
                    s_b.close()

            # Advance global allocation head via sid_a (new event): sid_b MUST NOT wake and still holds!
            asyncio.run(run_hold_wake_reask(
                sub_text_b, hold_b, expect_reply=False,
                after_mutation=lambda: st.event(sid_a, 1, 'fixture', {'unrelated': True})))

            # Retire sid_b (NO new retained events for sid_b, tail cursor > retired_through so gap=False!):
            # held Reader subscribe on sid_b MUST wake AND the actual re-ask MUST reply (not re-hold!).
            plan_b = retirement_plan(
                json.loads(st.db.execute('SELECT body FROM rows WHERE sid=? AND origin=?',
                                         (sid_b, cur_b['start'])).fetchone()[0]),
                SqliteRows(st, sid_b).state(),
                {'store': st.identity, 'store_epoch': '0', 'sid': sid_b})
            re_env_rev, re_env_rev2 = asyncio.run(run_hold_wake_reask(
                sub_text_b, hold_b, expect_reply=True,
                after_mutation=lambda: st.retire_stream_batch(plan_b, limit=250)))
            newest_b2 = st.db.execute('SELECT COALESCE(MAX(seq),0) FROM events WHERE sid=?', (sid_b,)).fetchone()[0]
            assert newest_b2 <= after_b and st.source_revision(sid_b) > rev_b0
            for env_r in (re_env_rev, re_env_rev2):
                assert env_r['ok'] is True
                assert env_r['result']['events'] == []
                assert env_r['result']['gap'] is False
                assert env_r['result']['retention']['revision'] > rev_b0

            # Park a second subscriber at sid_b's tail cursor after compaction, then run whole forget on sid_b:
            # _Wake wakes it AND the actual re-ask replies with conversation_forgotten + gap=True + replay_complete=False!
            kind_sub2, hold_b2 = reader._Job(reader._Request(sub_text_b, None, False)).run(reads)
            assert kind_sub2 == 'hold'

            def forget_sid_b():
                rec_b = st.get('sessions', sid_b)
                rec_b['archived'] = {'at': 1800009998.0, 'key': 'claude:cc-' + sid_b, 'by': 'forget'}
                with st.batch():
                    st.record_forget_tombstone(sid_b, rec_b)
                    st.put('sessions', sid_b, rec_b)
                for tbl in FORGET_TABLES:
                    st.forget_batch(tbl, sid_b)

            re_env_f, re_env_f2 = asyncio.run(run_hold_wake_reask(
                sub_text_b, hold_b2, expect_reply=True, after_mutation=forget_sid_b))
            for env_f in (re_env_f, re_env_f2):
                assert env_f['ok'] is True
                f_res_b = env_f['result']
                assert f_res_b['gap'] is True
                assert f_res_b['retention']['reason'] == 'conversation_forgotten'
                for dom in ('rows', 'activity', 'inputs', 'incidents', 'raw_events'):
                    assert replay_complete(f_res_b, dom) is False
        finally:
            reads.db.close()

        # 4. Typed raw errors: EVENT_NOT_RETAINED, RAW_UNAVAILABLE, ENODATA (410 + source_complete=False), generic OSError.
        retired_delta_cursor = cur_a['first_delta']
        with pytest.raises(ValueError) as exc_nr:
            st.raw(retired_delta_cursor)
        assert error_code(exc_nr.value) == EVENT_NOT_RETAINED
        env_nr = failure_envelope(exc_nr.value)
        assert env_nr['ok'] is False and env_nr['code'] == EVENT_NOT_RETAINED and env_nr['extra']['retained'] is False
        rf = st.raw_frames([retired_delta_cursor])
        assert rf['skipped'] == [{'cursor': retired_delta_cursor, 'reason': 'event-not-retained'}]

        # Missing required raw file -> coded ValueError(RAW_UNAVAILABLE), no path leak, RowsSource numeric 502!
        stdout_a = st.path(sid_a, 1, 'stdout')
        saved_bytes = stdout_a.read_bytes()
        stdout_a.unlink()
        with pytest.raises(ValueError) as exc_ru:
            st.raw(cur_a['final_0'])
        assert error_code(exc_ru.value) == RAW_UNAVAILABLE
        env_ru = failure_envelope(exc_ru.value)
        assert env_ru['ok'] is False and env_ru['error'] == 'ValueError' and env_ru['code'] == RAW_UNAVAILABLE
        assert env_ru['extra'] == {'cursor': cur_a['final_0'], 'reason': 'missing_file'}
        assert str(stdout_a) not in env_ru['message']
        with pytest.raises(ReaderError) as exc_502:
            RowsSource(st).raw(cursor=cur_a['final_0'])
        assert exc_502.value.code == 502 and exc_502.value.status == 'read-failure'
        assert exc_502.value.error['code'] == RAW_UNAVAILABLE

        # Short required raw file -> OSError(ENODATA) -> RowsSource 410 short-read -> source_complete=False!
        stdout_a.write_bytes(saved_bytes[:20])
        with pytest.raises(OSError) as exc_ed:
            st.raw(cur_a['final_0'])
        assert exc_ed.value.errno == errno.ENODATA
        with pytest.raises(ReaderError) as exc_410:
            RowsSource(st).raw(cursor=cur_a['final_0'])
        assert exc_410.value.code == 410 and exc_410.value.status == 'short-read'
        # Rebuilding with short raw preserves R2 410 diagnostic, reaches status='complete', and sets source_complete=False.
        with st.batch():
            for tbl in ('rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents', 'row_sets'):
                st.db.execute(f'DELETE FROM {tbl} WHERE sid=?', (sid_a,))
        _run_inline_project(st, sid_a)
        _, rs_a = host.row_state('cc-' + sid_a)
        assert rs_a['status'] == 'complete' and rs_a['source_complete'] is False
        # Collector refuses further retirement on a non-source-complete set.
        assert retirement_plan(
            {'kind': 'assistant', 'stream_stopped': True, 'stream_types': {'0': 'text'},
             'final_blocks': {'0': {'type': 'text', 'frame': cur_a['final_0']}}, 'origin': cur_a['start'],
             'generation': 1, 'scope': 'main'},
            SqliteRows(st, sid_a).state(),
            {'store': st.identity, 'store_epoch': '0', 'sid': sid_a}) is None

        # Non-public OSError (e.g. EIO) stays generic OSError without RAW_UNAVAILABLE code!
        stdout_a.write_bytes(saved_bytes)

        def fail_eio(*a, **kw):
            raise OSError(errno.EIO, 'input/output error')

        monkeypatch.setattr(Path, 'open', fail_eio)
        with pytest.raises(OSError) as exc_io:
            st.raw(cur_a['final_0'])
        assert error_code(exc_io.value) is None and exc_io.value.errno == errno.EIO

        # Whole forget on sid_a records conversation_forgotten tombstone with all domain flags False.
        monkeypatch.undo()
        rec_a = st.get('sessions', sid_a)
        rec_a['archived'] = {'at': 1800009999.0, 'key': 'claude:cc-' + sid_a, 'by': 'forget'}
        with st.batch():
            st.record_forget_tombstone(sid_a, rec_a)
            st.put('sessions', sid_a, rec_a)
        for tbl in FORGET_TABLES:
            st.forget_batch(tbl, sid_a)
        assert st.db.execute('SELECT 1 FROM working_store WHERE sid=?', (sid_a,)).fetchone() is None
        f_page = st.replay(cursor=None, sid=sid_a, limit=10)
        assert f_page['gap'] is True
        assert f_page['retention']['reason'] == 'conversation_forgotten'
        assert all(v is False for v in f_page['retention']['complete'].values())
        for dom in ('rows', 'activity', 'inputs', 'incidents'):
            assert replay_complete(f_page, dom) is False
        # Tail cursor on forgotten session must ALSO fail replay_complete (gap=True, not masked by seq >= through!).
        tail_through = f_page['retention']['through']
        f_tail = st.replay(cursor=f'{st.identity}:{tail_through}', sid=sid_a, limit=10)
        assert f_tail['gap'] is True
        for dom in ('rows', 'activity', 'inputs', 'incidents'):
            assert replay_complete(f_tail, dom) is False

        # Pre-upgrade forgotten tombstone (no working_store metadata -> through=0) MUST NOT pass replay_complete!
        sid_pre = str(uuid.uuid4())
        st.put('sessions', sid_pre, {
            'native_uuid': sid_pre, 'execution_id': 'cc-' + sid_pre, 'generation': 1,
            'state': 'exited', 'owner': 'gone',
            'archived': {'at': 1790000000.0, 'key': 'claude:cc-' + sid_pre, 'by': 'forget'},
        })
        for cur_arg in (None, f'{st.identity}:{st.event_head()}'):
            pre_page = st.replay(cursor=cur_arg, sid=sid_pre, limit=10)
            assert pre_page['gap'] is True
            assert pre_page['retention']['through'] == 0
            assert pre_page['retention']['reason'] == 'conversation_forgotten'
            for dom in ('rows', 'activity', 'inputs', 'incidents', 'raw_events'):
                assert replay_complete(pre_page, dom) is False
    finally:
        close_host(host)


# --------------------------------------------------------------------------------------------- Test 5

def test_collected_session_preserves_history_hierarchy_and_favorites(tmp_path, monkeypatch):
    """Contract R4 & §9.2: combined collect -> History capture -> forget -> History-only/restore check
    proving program hierarchy and permanent message, tool, session, and program favorite keys survive intact."""
    # Isolate oc_history settings completely inside tmp_path (never touch live history config).
    config = tmp_path / 'history-config.json'
    config.write_text(json.dumps({key: str(tmp_path / name) for key, name in (
        ('archive_path', 'archive/archive.sqlite3'), ('export_dir', 'exports'),
        ('originals_dir', 'exports/full-originals'), ('library_dir', 'library'),
        ('lock_dir', 'locks'), ('measure_dir', 'measure'))}), encoding='utf-8')
    monkeypatch.setenv('OC_SESSION_HISTORY_CONFIG', str(config))
    monkeypatch.setenv('OC_TELEMETRY_DIR', str(tmp_path / 'telemetry'))
    monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(tmp_path / 'host/host.sock'))
    monkeypatch.setenv('OPENCODE_BASE', 'http://127.0.0.1:1')
    monkeypatch.setenv('OPENCODE_PASSWORD', 'working-store-test')
    monkeypatch.setattr(h.oc_client, 'oc_request', lambda *a, **kw: (503, 'isolated'))
    monkeypatch.setattr(h.oc_client, 'oc_raw', lambda *a, **kw: (503, 'isolated'))
    monkeypatch.setattr(t, '_freestanding_keeps', lambda: {'conversations': {}, 'targets': [], 'error': None})
    monkeypatch.setattr(t, '_relay_named', lambda cache=None: set())

    settings = h.oc_history_settings.load()
    sid = str(uuid.uuid4())
    eid = 'cc-' + sid
    cc_key = 'claude:' + eid
    sub_key = cc_key + '/agent-child'
    prog_id = 'ABC123'

    # 1. Create isolated Host + finished program session + raw transcripts, project & COLLECT stream deltas!
    host_root = tmp_path / 'host'
    host = host_in(host_root, 'inline')
    try:
        run_dir = private_dir(host.root / sid / 'g000001')
        (run_dir / 'prompt.md').write_text('program worker prompt', encoding='utf-8')
        tx_path = tmp_path / 'projects' / 'slug' / (sid + '.jsonl')
        sub_tx = tx_path.with_suffix('') / 'subagents' / 'agent-child.jsonl'
        msg_id = 'msg_01WorkingStoreFav'
        tool_id = 'toolu_01WorkingStoreFav'
        jsonl(tx_path, [
            tx_record('user', 'build the working store', uuid='u-fav-1'),
            {'type': 'assistant', 'uuid': 'a-fav-1', 'timestamp': '2026-10-01T12:34:56.789Z',
             'message': {'id': msg_id, 'role': 'assistant', 'content': [
                 {'type': 'text', 'text': 'final answer preserved'},
                 {'type': 'tool_use', 'id': tool_id, 'name': 'Read', 'input': {'file_path': '/fixture'}}]}},
        ])
        jsonl(sub_tx, [tx_record('user', 'subagent work')])

        rec = {
            'native_uuid': sid, 'execution_id': eid, 'generation': 1, 'role': 'worker',
            'state': 'exited', 'owner': 'gone', 'first_launched_at': 1790858000, 'last_activity_at': 1790858096,
            'cwd': '/synthetic', 'run_dir': str(run_dir), 'program': f'[ap:{prog_id}]',
            'socket': '[ap:SOCK01]', 'labels': {'title': 'Worker seat', 'program': f'[ap:{prog_id}]'},
            'native_transcript_path_expected': str(tx_path), 'pending_message_uuids': [],
            'pending_escalations': [], 'requested_model': 'haiku', 'requested_effort': 'low',
            'prompt_sha256': hashlib.sha256(b'program worker prompt').hexdigest(),
        }
        host.store.put('sessions', sid, rec)
        _emit_closed_stream(host.store, sid, 1, msg_id, 18, tagged=True)
        _run_inline_project(host.store, sid)
        collected = _drain_inline_maintenance(host)
        assert collected['events_removed'] > 0
        assert host.store.source_revision(sid) >= 1

        # 2. Establish permanent favorite keys across ALL FOUR kinds (message, tool, session, program).
        msg_fav_key = item_keys.message_key(cc_key, msg_id)
        tool_fav_key = item_keys.call_key(cc_key, msg_id, tool_id)
        sess_fav_key = 'session:' + cc_key
        prog_fav_key = 'program:' + prog_id
        assert msg_fav_key == f'item:{cc_key}@{msg_id}'
        assert tool_fav_key == f'item:{cc_key}@{msg_id}/{tool_id}'

        seed_mark_store()      # the pins now live in the engine mark store (W5-A); this test's store is migrated
        pins = SessionPins()
        pins.restore({
            sess_fav_key: {'pinned_at': 100.0, 'mark': 'keep'},
            prog_fav_key: {'pinned_at': 101.0, 'mark': 'keep'},
        })
        item_fav_index = Path(settings.item_favorites_dir) / 'index.json'
        item_fav_index.parent.mkdir(parents=True, exist_ok=True)
        fav_payload = json.dumps({
            'schemaVersion': 1,
            'stars': {
                msg_fav_key: {'key': msg_fav_key, 'kind': 'message', 'starredAt': 102.0},
                tool_fav_key: {'key': tool_fav_key, 'kind': 'tool', 'starredAt': 103.0},
            },
            'retained': {},
        }, indent=2).encode('utf-8')
        item_fav_index.write_bytes(fav_payload)

        # 3. History capture of the collected session + subagent preserving program hierarchy.
        con = h.open_archive(settings.archive_path)
        try:
            sources = FakeSources(tmp_path / 'projects', records=[dict(rec)])
            h.archive(con, h.Selection(all=True), sources=sources, settings=settings)

            # Verify program hierarchy recorded in History DB before forget.
            rows_hist = {r['key']: dict(r) for r in con.execute('SELECT * FROM sessions')}
            assert cc_key in rows_hist and sub_key in rows_hist
            assert rows_hist[cc_key]['program_core'] == prog_id
            assert rows_hist[sub_key]['parent_key'] == cc_key

            # 4. Run real Host.forget on the collected session (after creating verified full-original).
            orig_files = {
                'host-record.json': json.dumps(rec).encode('utf-8'),
                f'projects/slug/{sid}.jsonl': tx_path.read_bytes(),
                f'projects/slug/{sid}/subagents/agent-child.jsonl': sub_tx.read_bytes(),
                f'run/{sid}/g000001/prompt.md': (run_dir / 'prompt.md').read_bytes(),
            }
            manifest = {
                'format': 'session-history-original', 'format_version': 1, 'key': cc_key,
                'backend': 'claude', 'id': eid,
                'witnesses': {
                    cc_key: {'kind': 'claude-transcript', 'mtime_ns': tx_path.stat().st_mtime_ns},
                    sub_key: {'kind': 'claude-transcript', 'mtime_ns': sub_tx.stat().st_mtime_ns},
                },
                'files': [{'name': n, 'bytes': len(d), 'sha256': hashlib.sha256(d).hexdigest()}
                          for n, d in orig_files.items()],
            }
            orig_path = Path(settings.originals_dir) / '2026-10' / (cc_key.replace(':', '-') + '.tar.gz')
            t._publish_original(orig_path, [('manifest.json', json.dumps(manifest).encode('utf-8'), 1)]
                                + [(n, d, 1) for n, d in orig_files.items()])
            assert h.read_original(orig_path)['manifest']['key'] == cc_key

            # Forget via real Host.dispatch('forget').
            async def do_forget():
                ans = await host.dispatch({'method': 'forget', 'params': {'execution_ids': [eid]}})
                assert ans['accepted'] == [eid]
                await host.forget_task

            asyncio.run(do_forget())
            assert host.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (sid,)).fetchone()[0] == 0
            assert host.store.db.execute('SELECT COUNT(*) FROM working_store WHERE sid=?', (sid,)).fetchone()[0] == 0
            assert not tx_path.exists() and not run_dir.exists()
            assert host.store.replay(sid=sid)['retention']['reason'] == 'conversation_forgotten'

            # 5. History-only read & restore preserve program hierarchy and ALL FOUR favorite keys byte-for-byte!
            con.execute('UPDATE sessions SET pruned_at=? WHERE key IN (?,?)', (1790900000, cc_key, sub_key))
            con.commit()
            hist_only = {r['key']: dict(r) for r in con.execute('SELECT * FROM sessions')}
            assert hist_only[cc_key]['program_core'] == prog_id and hist_only[sub_key]['parent_key'] == cc_key
            assert hist_only[cc_key]['pruned_at'] is not None

            # Restore via real t.restore calling real host.reinstate!
            class _HostBridge:
                def call(self, method, **params):
                    params.pop('wait', None)
                    return asyncio.run(host.dispatch({'method': method, 'params': params}))

            restored_res = t.restore(cc_key, con=con, settings=settings, sources=sources, host=_HostBridge())
            assert restored_res['conversations'][0]['original'] == str(orig_path)
            assert tx_path.exists() and sub_tx.exists() and (run_dir / 'prompt.md').exists()
            reinstated = host.store.get('sessions', sid)
            assert reinstated['program'] == f'[ap:{prog_id}]' and not reinstated.get('archived')

            # All four permanent favorite keys survive intact!
            assert pins.get(sess_fav_key) == {'pinned_at': 100.0, 'mark': 'keep'}
            assert pins.get(prog_fav_key) == {'pinned_at': 101.0, 'mark': 'keep'}
            assert item_fav_index.read_bytes() == fav_payload
            parsed_favs = json.loads(item_fav_index.read_text(encoding='utf-8'))['stars']
            assert msg_fav_key in parsed_favs and tool_fav_key in parsed_favs
            assert item_keys.valid(msg_fav_key) and item_keys.valid(tool_fav_key)
        finally:
            con.close()
    finally:
        close_host(host)
