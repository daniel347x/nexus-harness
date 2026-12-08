"""P2 §6 H3.3: incremental attach (zero replayed native copies), kept-order Transcript.rows,
worker-thread order_pending rebuild before input, and counted order_fallbacks."""
import asyncio
import copy
import json
from pathlib import Path
import threading
import uuid

import pytest

from claude_headless import agy_context, agy_reads
from claude_headless.agy_context import TAIL_WINDOW, Transcript, context_report, digest
from claude_headless.agy_delivery import Delivery
from claude_headless.agy_lifecycle import LifecycleTranscript, reconcile_history_on_attach
from claude_headless.antigravity import Native, Runtime
from claude_headless.card_writer import neon_card
from claude_headless.store import Store
from session_card import may_close
from test_agy_context import background_rows, model_row, record_at, source_at


# --------------------------------------------------------------------------- Frozen pre-H3.3 attach reference

def _frozen_reconcile_history_on_attach(store, record, prior_gen, new_gen, *, mode):
    """Frozen copy of pre-H3.3 reconcile_history_on_attach (re-reads byte 0 and writes replayed_history rows)."""
    sid = record['host_uuid']
    prior_source = store.agy_get('source', sid, prior_gen) or {}
    prior_offset = prior_source.get('offset', 0) if type(prior_source.get('offset')) is int else 0
    prior_last_step = prior_source.get('last_step', -1) if type(prior_source.get('last_step')) is int else -1
    prior_unsettled = []
    for receipt in store.agy_records('receipt', sid):
        if receipt.get('generation') != prior_gen or receipt.get('completed'):
            continue
        prior_unsettled.append(receipt['message_uuid'])
        if receipt.get('status') not in ('uncertain', 'never written', 'not written'):
            receipt.update(
                status='uncertain',
                reason=f'generation {prior_gen} ended before input settled; retained on {mode}, never replayed',
            )
            store.agy_put('receipt', sid, receipt, receipt['message_uuid'])
    prior_non_delivered = {
        r['result_id']: (r.get('state'), r.get('reason'), r.get('residency'))
        for r in store.agy_records('result', sid)
        if r.get('required') and r.get('state') in ('incomplete', 'unknown', 'compacted')
    }
    tpath = prior_source.get('path') or (record.get('last_hook_reference') or {}).get('transcriptPath')
    aroot = prior_source.get('artifact_root') or (record.get('last_hook_reference') or {}).get('artifactDirectoryPath')
    transcript = LifecycleTranscript(store, record)
    attach_payload = {'conversationId': record['native_session_id'], 'transcriptPath': tpath, 'artifactDirectoryPath': aroot}
    source = transcript.observe(attach_payload)
    source.update(
        attached_from_generation=prior_gen, attached_via=mode,
        attached_prior_offset=prior_offset, attached_prior_last_step=prior_last_step,
    )
    with store.batch(defer_sync=True):
        for entry in store.agy_records('native', sid):
            if entry.get('generation') != new_gen:
                continue
            step = (entry.get('normalized') or {}).get('step_index')
            if type(step) is int and step <= prior_last_step:
                entry['replayed_history'] = True
                entry['origin_generation'] = prior_gen
            else:
                entry['observed_at_attach'] = True
            store.agy_put('native', sid, entry, entry['normalized']['cursor'])
        store.agy_put('source', sid, source, new_gen)
    delivery = Delivery(store, record, create=True)
    rows = sorted(
        (entry['normalized'] for entry in store.agy_records('native', sid) if entry['generation'] == new_gen),
        key=lambda row: row['step_index'],
    )
    delivery.reconcile(rows, source, incremental=False)
    for rid, (old_state, old_reason, old_residency) in prior_non_delivered.items():
        current = store.agy_get('result', sid, rid)
        if current is not None and current.get('state') == 'delivered':
            current.update(
                state=old_state, residency=old_residency or 'unknown',
                reason=old_reason or f'prior {old_state} delivery cannot be promoted to delivered by {mode} attach',
            )
            store.agy_put('result', sid, current, rid)
    for res in store.agy_records('result', sid):
        if res.get('generation') == prior_gen and res.get('state') in ('prepared', 'emitted'):
            res.update(
                state='unknown', residency='unknown',
                reason=f'prior generation {prior_gen} ended with unaccepted {res["state"]} insertion; '
                       f'visible at {mode} attach, never promoted to delivered or re-emitted',
            )
            store.agy_put('result', sid, res, res['result_id'])
    return {
        'source': source,
        'prior_unsettled_inputs': prior_unsettled,
        'continuity_ok': bool(source.get('ok') and not source.get('continuity_lost')),
    }


# --------------------------------------------------------------------------- Helpers

def _build_history_rows(turns, *, pad_bytes=1200, include_bg_task=False, native=None):
    rows = []
    step = 0
    for i in range(turns):
        rows.append({'step_index': step, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                     'content': f'turn-{i} ' + ('u' * pad_bytes)})
        step += 1
        rows.append(model_row(step, input_tokens=100 + i * 5, cache_read_tokens=20, output_tokens=10))
        step += 1
        rows.append({'step_index': step, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': f'inline-tool-{i} ' + ('g' * pad_bytes)})
        step += 1
        rows.append(model_row(step, input_tokens=150 + i * 5, cache_read_tokens=25, output_tokens=12))
        step += 1
    if include_bg_task:
        assert native is not None
        task_step = step
        rows.append({'step_index': task_step, 'status': 'RUNNING', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': f'Created At: 2026-12-06T00:00:00Z\nTool is running as a background task with task id: {native}/task-{task_step}\n'})
        step += 1
        rows.append(model_row(step, input_tokens=300, cache_read_tokens=50, output_tokens=15))
        step += 1
    return rows


def _make_runtime(store, root):
    host = type('HostStub', (), {
        'store': store,
        'root': root,
        'socket_path': root / 'host.sock',
        'changed': asyncio.Event(),
        'syncer': None,
        'launch_lock': asyncio.Lock(),
        'warm': {},
    })()
    return Runtime(host)


def _setup_gen1_session(root, *, turns, native, pad_bytes=1200, include_bg_task=True):
    root.mkdir(parents=True, exist_ok=True)
    store = Store(root / 'store')
    record = record_at(root, native=native)
    record.update(
        own_turn='idle', state='ready', setup_complete=True, turned_generation=1,
        fully_idle=None, tasks={'coverage': 'complete', 'items': []}, wake_pending=False,
        pending_inputs=[], schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': None},
        cwd=str(root / 'cwd'), system_prompt='fixture',
    )
    Path(record['cwd']).mkdir(parents=True, exist_ok=True)
    store.agy_put('execution', record['host_uuid'], record)
    rows = _build_history_rows(turns, pad_bytes=pad_bytes, include_bg_task=include_bg_task, native=native)
    payload = source_at(root, record, rows)
    runtime = _make_runtime(store, root)
    session = Native(runtime, record, None, None)
    session.last_hook_reference = payload
    runtime.sessions[session.sid] = session

    # Seed settled receipts + delivered inline results + 1 incomplete + 1 prepared + 1 unsettled receipt
    for i in range(turns):
        mid = f'settled-{i}'
        store.agy_put('receipt', session.sid, {
            'message_uuid': mid, 'generation': 1, 'accepted_at': float(i + 1),
            'original': f'turn-{i}', 'submitted': f'turn-{i}',
            'consumed': True, 'responded': True, 'completed': True, 'status': 'completed',
        }, mid)
        session.delivery.retain({
            **payload, 'hookEventName': 'PostToolUse', 'stepIdx': i * 4 + 2,
            'toolCall': {'id': f'call-inline-{i}', 'name': 'mcp_workflowy_node', 'args': {}},
            'result': f'inline-tool-{i} ' + ('g' * pad_bytes), 'error': '',
        }, i + 1)

    runtime.reconcile_owned(session.view(payload))

    # Add prior-gen incomplete required result, prior-gen prepared unaccepted result, and unsettled receipt
    store.agy_put('result', session.sid, {
        'result_id': 'result-gen1-incomplete', 'source_key': [native, 'c-inc', 'h-inc'],
        'tool_call_id': 'c-inc', 'tool_name': 'mcp_workflowy_node', 'source_bytes': 10,
        'source_sha256': 'a' * 64, 'state': 'incomplete', 'required': True, 'residency': 'unknown',
        'generation': 1, 'completion_cursor': 999, 'reason': 'prior incomplete',
    }, 'result-gen1-incomplete')
    store.agy_put('result', session.sid, {
        'result_id': 'result-gen1-prepared', 'source_key': [native, 'c-prep', 'h-prep'],
        'tool_call_id': 'c-prep', 'tool_name': 'mcp_workflowy_node', 'source_bytes': 10,
        'source_sha256': 'b' * 64, 'state': 'prepared', 'required': True, 'residency': 'not yet observed',
        'generation': 1, 'completion_cursor': 1000, 'reason': 'never accepted',
    }, 'result-gen1-prepared')
    store.agy_put('receipt', session.sid, {
        'message_uuid': 'unsettled-gen1', 'generation': 1, 'accepted_at': 10000.0,
        'original': 'lost mid-exit', 'submitted': 'lost mid-exit',
        'consumed': False, 'responded': False, 'completed': False, 'status': 'accepted',
    }, 'unsettled-gen1')
    return store, runtime, session, payload, rows


# --------------------------------------------------------------------------- Tests

def test_attach_writes_o1_native_rows_at_n_and_10n_and_checks_full_prefix_chain(tmp_path):
    """Resume at N and 10 N history (> 64 KiB) writes 0 replayed_history rows and O(1) native puts,
    and full-prefix verification catches byte-0 tampering across multi-generation captures."""
    counts = {}
    for label, turns in (('N', 10), ('10N', 100)):
        native = str(uuid.uuid4())
        root = tmp_path / label
        store, runtime, session, payload, rows = _setup_gen1_session(
            root, turns=turns, native=native, pad_bytes=900, include_bg_task=True)
        try:
            src1 = store.agy_get('source', session.sid, 1)
            if label == '10N':
                assert src1['offset'] > TAIL_WINDOW
                assert src1['prefix_sha256'] is None  # H3.2 dropped full hash past 64 KiB

            # Transition to generation 2
            gen2_dir = Path(session.record['run_dir']).parent / 'generation-2'
            gen2_dir.mkdir()
            prior_hist = {'generation': 1, 'owner_evidence': {
                'generation': 1, 'process_absent': True, 'lock_held': False}}
            session.record.update(generation=2, run_dir=str(gen2_dir), generation_history=[prior_hist])
            store.agy_put('execution', session.sid, session.record)

            # Instrument agy_put and agy_get during reconcile_history_on_attach
            put_kinds = {}
            decoded_kinds = {}
            orig_put = store.agy_put
            orig_get = store.agy_get
            orig_records = store.agy_records

            def counted_put(kind, host_uuid, body, key=''):
                put_kinds[kind] = put_kinds.get(kind, 0) + 1
                return orig_put(kind, host_uuid, body, key)

            def counted_get(kind, host_uuid, key=''):
                decoded_kinds[kind] = decoded_kinds.get(kind, 0) + 1
                return orig_get(kind, host_uuid, key)

            def counted_records(kind, host_uuid=None):
                res = orig_records(kind, host_uuid)
                decoded_kinds[kind] = decoded_kinds.get(kind, 0) + len(res)
                return res

            store.agy_put = counted_put
            store.agy_get = counted_get
            store.agy_records = counted_records
            try:
                out = reconcile_history_on_attach(store, session.record, 1, 2, mode='resume')
            finally:
                store.agy_put = orig_put
                store.agy_get = orig_get
                store.agy_records = orig_records

            assert out['continuity_ok'] is True
            assert out['prior_unsettled_inputs'] == ['unsettled-gen1']
            src2 = store.agy_get('source', session.sid, 2)
            assert src2['offset'] == src1['offset']
            assert src2['capture_base_offset'] == src1['offset']
            assert src2['attached_from_generation'] == 1
            assert src2['attached_prior_last_step'] == src1['last_step']
            assert isinstance(src2['prefix_sha256'], str) and len(src2['prefix_sha256']) == 64

            # ZERO replayed_history rows written in generation 2!
            gen2_native = [e for e in store.agy_records('native', session.sid) if e['generation'] == 2]
            assert gen2_native == []
            assert not any(e.get('replayed_history') for e in store.agy_records('native', session.sid))
            assert put_kinds.get('native', 0) == 0
            counts[label] = {'puts': put_kinds, 'decoded': decoded_kinds}

            # Verify Transcript.rows() reads all earlier steps via agy_event_order and supports bounded step range
            t2 = LifecycleTranscript(store, session.record)
            all_rows = t2.rows()
            assert len(all_rows) == len(rows)
            assert [r['step_index'] for r in all_rows] == list(range(len(rows)))
            mid_lo, mid_hi = len(rows) // 2, len(rows) // 2 + 4
            sliced = t2.rows(start_step=mid_lo, end_step=mid_hi)
            assert [r['step_index'] for r in sliced] == list(range(mid_lo, mid_hi + 1))

            # Append 2 new turns in gen 2, verify transcript-2.bin captures ONLY gen 2 bytes (no prior copy)
            next_step = len(rows)
            rows.append({'step_index': next_step, 'status': 'DONE', 'type': 'USER_INPUT',
                         'source': 'USER_EXPLICIT', 'content': 'gen2 turn'})
            rows.append(model_row(next_step + 1, input_tokens=400, cache_read_tokens=60, output_tokens=20))
            tpath = Path(payload['transcriptPath'])
            tpath.write_bytes(b''.join((json.dumps(r) + '\n').encode() for r in rows))
            s2 = Native(runtime, session.record, None, None)
            s2.last_hook_reference = payload
            runtime.sessions[s2.sid] = s2
            runtime.reconcile_owned(s2.view(payload))
            cap2 = gen2_dir / 'transcript-2.bin'
            assert cap2.exists()
            assert cap2.stat().st_size == tpath.stat().st_size - src1['offset']

            # Attach gen 3 across the 2-segment capture chain; then tamper with byte 0 (outside 64 KiB tail)
            # and verify full-prefix check catches it even when gen 2's prefix_sha256 is None!
            src2_after = store.agy_get('source', session.sid, 2)
            assert src2_after['last_step'] == next_step + 1
            if label == '10N':
                assert src2_after['prefix_sha256'] is None
                # First: clean gen 3 attach succeeds across transcript-1.bin + transcript-2.bin
                gen3_dir = gen2_dir.parent / 'generation-3'
                gen3_dir.mkdir()
                session.record.update(generation=3, run_dir=str(gen3_dir))
                store.agy_put('execution', session.sid, session.record)
                out3 = reconcile_history_on_attach(store, session.record, 2, 3, mode='resume')
                assert out3['continuity_ok'] is True
                assert len(LifecycleTranscript(store, session.record).rows()) == len(rows)

                # Now tamper byte 0 (way outside 64 KiB tail!) and attempt gen 4 attach from gen 2 (prefix_sha256=None)
                raw = bytearray(tpath.read_bytes())
                raw[2] = ord('X') if raw[2] != ord('X') else ord('Y')
                tpath.write_bytes(bytes(raw))
                gen4_dir = gen2_dir.parent / 'generation-4'
                gen4_dir.mkdir()
                session.record.update(generation=4, run_dir=str(gen4_dir))
                store.agy_put('execution', session.sid, session.record)
                out4 = reconcile_history_on_attach(store, session.record, 2, 4, mode='resume')
                assert out4['continuity_ok'] is False
                assert out4['source']['continuity_lost'] is True
        finally:
            store.db.close()

    # Exact O(1) parity between N and 10 N attach!
    assert counts['10N']['puts'].get('native', 0) == counts['N']['puts'].get('native', 0) == 0
    assert counts['10N']['decoded'].get('native', 0) == counts['N']['decoded'].get('native', 0) == 0
    assert counts['10N']['decoded'].get('receipt', 0) == counts['N']['decoded'].get('receipt', 0)
    assert counts['10N']['decoded'].get('result', 0) == counts['N']['decoded'].get('result', 0)


@pytest.mark.parametrize('absence', ['proved', 'unproved'])
def test_attach_matches_frozen_legacy_verdicts_for_delivery_and_tasks(tmp_path, absence):
    """Incremental attach produces identical delivery, receipt, and background task verdicts to frozen attach."""
    native = str(uuid.uuid4())
    stores = {}
    for leg in ('frozen', 'live'):
        store, runtime, session, payload, rows = _setup_gen1_session(
            tmp_path / leg, turns=8, native=native, pad_bytes=200, include_bg_task=True)
        # Append one post-exit CANCELED tool step before attach so both legs observe a post-exit row!
        post_step = len(rows)
        rows.append({'step_index': post_step, 'status': 'CANCELED', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': 'cut tool'})
        Path(payload['transcriptPath']).write_bytes(b''.join((json.dumps(r) + '\n').encode() for r in rows))

        gen2_dir = Path(session.record['run_dir']).parent / 'generation-2'
        gen2_dir.mkdir()
        prior_hist = {'generation': 1, 'owner_evidence': {
            'generation': 1, 'process_absent': absence == 'proved', 'lock_held': absence != 'proved'}}
        session.record.update(generation=2, run_dir=str(gen2_dir), generation_history=[prior_hist])
        store.agy_put('execution', session.sid, session.record)

        if leg == 'frozen':
            out = _frozen_reconcile_history_on_attach(store, session.record, 1, 2, mode='resume')
            # Force full task reconciliation on frozen leg (no H3.3 task_scan carryover)
            session.record.pop('task_scan', None)
        else:
            out = reconcile_history_on_attach(store, session.record, 1, 2, mode='resume')

        s2 = Native(runtime, session.record, None, None)
        s2.last_hook_reference = payload
        runtime.sessions[s2.sid] = s2
        runtime.reconcile_owned(s2.view(payload))
        asyncio.run(runtime.scan_schedule_prefix(s2))
        stores[leg] = (store, s2, out)

    try:
        f_store, f_s2, f_out = stores['frozen']
        l_store, l_s2, l_out = stores['live']
        assert l_out['continuity_ok'] == f_out['continuity_ok'] is True
        assert l_out['prior_unsettled_inputs'] == f_out['prior_unsettled_inputs'] == ['unsettled-gen1']

        # Delivery verdicts match on every single result
        def norm_results(st, sid):
            out = {}
            for r in st.agy_records('result', sid):
                d = copy.deepcopy(r)
                d.pop('artifact_path', None)
                d.pop('artifact_root', None)
                d.pop('transcript_reference', None)
                if isinstance(d.get('delivered_at_invocation'), dict) and 'cursor' in d['delivered_at_invocation']:
                    d['delivered_at_invocation']['cursor'] = d['delivered_at_invocation']['cursor'].partition(':')[2]
                out[r['result_id']] = d
            return out

        assert norm_results(l_store, l_s2.sid) == norm_results(f_store, f_s2.sid)
        assert l_store.agy_get('result', l_s2.sid, 'result-gen1-incomplete')['state'] == 'incomplete'
        assert l_store.agy_get('result', l_s2.sid, 'result-gen1-prepared')['state'] == 'unknown'

        # Receipt verdicts match
        f_rcpts = {r['message_uuid']: (r['status'], r.get('completed')) for r in f_store.agy_records('receipt', f_s2.sid)}
        l_rcpts = {r['message_uuid']: (r['status'], r.get('completed')) for r in l_store.agy_records('receipt', l_s2.sid)}
        assert l_rcpts == f_rcpts
        assert l_rcpts['unsettled-gen1'][0] == 'uncertain'

        # Task verdicts, neon_card work, and may_close match
        assert l_s2.record['tasks'] == f_s2.record['tasks']
        assert l_s2.record['wake_pending'] == f_s2.record['wake_pending']
        f_card = neon_card(f_s2.record, source=f_s2.transcript.source())
        l_card = neon_card(l_s2.record, source=l_s2.transcript.source())
        assert l_card['work'] == f_card['work']
        assert may_close(l_card, mode='operator') == may_close(f_card, mode='operator')

        # Post-exit CANCELED step is visible in Transcript.rows(), and live wrote ONLY that 1 row in gen 2
        assert [r['status'] for r in l_s2.transcript.rows() if r['step_index'] == post_step] == ['CANCELED']
        gen2_live = [e for e in l_store.agy_records('native', l_s2.sid) if e['generation'] == 2]
        assert len(gen2_live) == 1 and gen2_live[0].get('observed_at_attach') is True
    finally:
        for st, _, _ in stores.values():
            st.db.close()


def test_attach_rebuilds_order_pending_in_worker_thread_before_input(tmp_path, monkeypatch):
    """When agy_backfill.ordered == 0 at attach, Runtime._attach runs Store.agy_order_rebuild off the loop
    before starting generation N+1 setup or admitting any new input."""
    native = str(uuid.uuid4())
    store, runtime, session, payload, rows = _setup_gen1_session(
        tmp_path / 'order', turns=5, native=native, pad_bytes=100, include_bg_task=False)
    try:
        sid = session.sid
        # Mark execution gone and make its kept order order_pending (ordered=0, order_epoch=0)
        acct = {'identity': 'a' * 16, 'label': 'neon:fixture'}
        runtime.login_account_reader = lambda: dict(acct)
        store.meta_put('lifecycle.neon_gate', {
            'state': 'open', 'epoch': 1, 'account': dict(acct),
            'at': 1.0, 'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture',
        })
        session.record.update(owner='gone', process_witness=None, account=dict(acct))
        store.agy_put('execution', sid, session.record)
        store.db.execute('DELETE FROM agy_event_order WHERE host_uuid=?', (sid,))
        store.db.execute('UPDATE agy_backfill SET ordered=0, order_epoch=0 WHERE host_uuid=?', (sid,))
        store.db.commit()
        runtime.sessions.pop(sid, None)

        main_tid = threading.get_ident()
        worker_threads = []
        orig_compute = runtime.compute_order

        def spy_compute(host_uuid, kind, mark):
            worker_threads.append(threading.get_ident())
            return orig_compute(host_uuid, kind, mark)

        monkeypatch.setattr(runtime, 'compute_order', spy_compute)

        order_at_setup = []

        async def stub_setup(self):
            order_at_setup.append(agy_reads.order_state(self.store.db, self.sid))

        monkeypatch.setattr(Native, 'setup', stub_setup)

        async def run_attach():
            await runtime._attach(mode='resume', execution_id=session.record['execution_id'])
            task = runtime.setup_tasks.get(sid)
            if task is not None:
                await task
            for t in list(runtime.schedule_tasks):
                await t

        asyncio.run(run_attach())
        assert worker_threads, 'compute_order was not called'
        assert all(tid != main_tid for tid in worker_threads), 'order plan must compute off the event loop'
        assert order_at_setup and order_at_setup[0][0] == 1 and order_at_setup[0][1] > 0
        # All earlier rows are readable through the newly rebuilt kept order with zero fallbacks
        before_fb = runtime.health()['antigravity']['order_fallbacks']
        t2 = LifecycleTranscript(store, store.agy_get('execution', sid))
        assert len(t2.rows()) == len(rows)
        assert runtime.health()['antigravity']['order_fallbacks'] == before_fb
    finally:
        store.db.close()


def test_out_of_order_fallback_counted_in_health_until_backfill_reorders(tmp_path):
    """An out-of-order row (ordered == 0) makes range reads fall back to full decode without refusal and
    increments health.antigravity.order_fallbacks until backfill_tick reorders it."""
    native = str(uuid.uuid4())
    store, runtime, session, payload, rows = _setup_gen1_session(
        tmp_path / 'fallback', turns=4, native=native, pad_bytes=100, include_bg_task=False)
    try:
        sid = session.sid
        # Mark ordered=0 (as happens when a later out-of-order native row arrives)
        store.db.execute('UPDATE agy_backfill SET ordered=0 WHERE host_uuid=?', (sid,))
        store.db.commit()

        before = runtime.health()['antigravity']['order_fallbacks']
        got = session.transcript.rows(start_step=2, end_step=5)
        assert [r['step_index'] for r in got] == [2, 3, 4, 5]
        after_rows = runtime.health()['antigravity']['order_fallbacks']
        assert after_rows == before + 1

        report = context_report(store, session.record, session.delivery)
        assert report['ok'] is True and report['occupancy'] is not None
        after_ctx = runtime.health()['antigravity']['order_fallbacks']
        assert after_ctx == after_rows + 1

        # Backfill reorders the execution; subsequent range reads stay on kept order (no fallback increment)
        async def drive_backfill():
            from concurrent.futures import ThreadPoolExecutor
            runtime.card_pool = ThreadPoolExecutor(max_workers=1)
            try:
                for _ in range(20):
                    runtime.backfill_tick()
                    if runtime.order.task is not None:
                        await runtime.order.task
                    if agy_reads.order_state(store.db, sid)[0] == 1:
                        break
                    await asyncio.sleep(0)
            finally:
                runtime.card_pool.shutdown(wait=True)
                runtime.card_pool = None

        asyncio.run(drive_backfill())
        assert agy_reads.order_state(store.db, sid)[0] == 1
        stable_before = runtime.health()['antigravity']['order_fallbacks']
        got2 = session.transcript.rows(start_step=2, end_step=5)
        assert [r['step_index'] for r in got2] == [2, 3, 4, 5]
        assert runtime.health()['antigravity']['order_fallbacks'] == stable_before
    finally:
        store.db.close()
