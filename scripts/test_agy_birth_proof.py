"""P1 rev 13.2 §5.6 & §6 R7 item 1B: never-turned generation birth-proof rule B,
shared ``antigravity.never_turned_record``, minimal ``turned_generation`` stamps,
checked ``nothing`` CAS + live birth guard, ``Runtime.observer_note`` supersession,
and production-path negative controls NC-1..NC-4 (without any H2 close-task imports).
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import agy_observer_worker
from claude_headless.agy_delivery import sha
from claude_headless.antigravity import HOOK_EVENTS, Native, Runtime, _Watch
from claude_headless.store import Store, private_dir


def _birth_record(tmp_path: Path, **overrides):
    """A proved ready, never-turned Neon execution record with no transcript reference."""
    sid = str(uuid.uuid4())
    run = private_dir(tmp_path / 'runs' / sid)
    record = {
        'host_uuid': sid,
        'execution_id': 'agy-' + sid,
        'backend': 'antigravity',
        'generation': 1,
        'native_session_id': str(uuid.uuid4()),
        'run_dir': str(run),
        'model': 'gemini-4-neon',
        'effort': 'xhigh',
        'owner': 'owned',
        'durability': 'verified',
        'state': 'ready',
        'setup_complete': True,
        'context_epoch': 0,
        'choices': {'verified': True, 'native_model_id': 'gemini-4-neon-xhigh'},
        'own_turn': 'idle',
        'tasks': {'coverage': 'unknown', 'items': []},
        'wake_pending': None,
        'fully_idle': None,
        'pending_inputs': [],
        'active_response': None,
        'final_response': None,
        'turned_generation': None,
        'last_hook_reference': None,
        'hook_coverage': {'state': 'unknown', 'counts': {event: 0 for event in HOOK_EVENTS}},
        'labels': {'kind': 'seat'},
        'role': 'worker',
        'account': {'identity': 'a' * 16, 'label': 'neon:fixture'},
    }
    record.update(overrides)
    return record


def _run_birth_worker_job(store: Store, record: dict):
    """Run ``agy_observer_worker.run_job`` directly against the snapshot and collect decoded messages."""
    messages = []

    def send(message, payload=b'', raw=False):
        if raw:
            prefix = agy_observer_worker._PREFIX
            header_size, payload_size = prefix.unpack(message[:prefix.size])
            header_start = prefix.size
            header = json.loads(message[header_start:header_start + header_size])
            body = message[header_start + header_size:header_start + header_size + payload_size]
            messages.append((header, body))
        else:
            messages.append((message, payload))

    request = {
        'type': 'job',
        'sid': record['host_uuid'],
        'generation': record['generation'],
        'attempt': 1,
        'db': str(Path(store.root) / 'host.sqlite3'),
        'reference': None,
        'baseline': None,
        'dues': ['adoption'],
        'quiet': True,
        'owner': None,
    }
    agy_observer_worker.run_job(request, send)
    return messages


def test_a_fresh_never_turned_generation_establishes_known_work_without_transcript(tmp_path):
    """P1 rev 13.2 §5.6 & §6 R7 item 1B: a live fresh never-turned generation establishes
    ``tasks.coverage == 'complete'`` and ``wake_pending is False`` and clears ``watch.unobserved``
    and backoff while keeping ``watch.baseline is None``, with no transcript file or first input."""
    from test_agy_lifecycle import LifecycleHarness
    from test_agy_runtime import until

    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            rig.host.antigravity.OBSERVER_QUIET_S = 0
            _, session = await rig.launch()
            assert session.record['state'] == 'ready'
            assert session.record['setup_complete'] is True
            assert session.last_hook_reference is None
            assert session.record.get('last_hook_reference') is None
            assert session.record.get('turned_generation') is None

            await until(lambda: (
                (watch := rig.host.antigravity.watches.get(session.sid)) is not None
                and watch.generation == 1
                and watch.unobserved is False
                and session.record['tasks']['coverage'] == 'complete'
                and session.record['wake_pending'] is False
            ))
            watch = rig.host.antigravity.watches[session.sid]
            assert session.record['tasks'] == {'coverage': 'complete', 'items': []}
            assert session.record['wake_pending'] is False
            assert watch.baseline is None
            assert watch.failures == 0
            assert watch.retry_at is None
            assert watch.void is False
            assert rig.host.antigravity._observer_candidate(session, watch) is False
            assert rig.host.antigravity.observer.outcomes.get('applied', 0) >= 1

            stored = rig.host.store.agy_get('execution', session.sid)
            assert stored['tasks'] == {'coverage': 'complete', 'items': []}
            assert stored['wake_pending'] is False
            assert rig.host.store.agy_get('source', session.sid, 1) is None
        finally:
            await rig.finish()
            link = rig.host.antigravity.observer.link
            if link is not None:
                rig.host.antigravity.observer.link = None
                await link.stop()

    asyncio.run(scenario())


def test_never_turned_record_predicate_and_turned_generation_stamps(tmp_path):
    """Shared ``antigravity.never_turned_record`` enforces P1 rev 13.2 §5.6 condition (1), and
    ``turned_generation`` is stamped on admitted ``Native.prompt`` and ``PreInvocation``."""
    from claude_headless.antigravity import birth_proof_record, never_turned_record

    base = _birth_record(tmp_path)
    assert never_turned_record(base) is True
    assert birth_proof_record(base) is True

    # Inherited prior-gen last_input_uuid + SessionStart only still satisfies never_turned_record.
    inherited = _birth_record(
        tmp_path,
        generation=2,
        turned_generation=1,
        generation_history=[{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000101'}],
        last_input_uuid='00000000-0000-4000-8000-000000000101',
        hook_coverage={'state': 'observed', 'counts': {**{e: 0 for e in HOOK_EVENTS}, 'SessionStart': 1}},
    )
    assert never_turned_record(inherited) is True
    assert birth_proof_record(inherited) is True

    # Each condition (1) violation flips never_turned_record to False.
    for bad in (
        {'turned_generation': 1},
        {'fully_idle': True},
        {'fully_idle': False},
        {'final_response': {'stopReason': 'end_turn'}},
        {'active_response': 'rpc-1'},
        {'pending_inputs': ['m1']},
        {'pending_message_uuids': ['m1']},
        {'last_input_uuid': '00000000-0000-4000-8000-000000000102'},
        {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PostInvocation': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PreToolUse': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'PostToolUse': 1}}},
        {'hook_coverage': {'state': 'observed', 'counts': {'Stop': 1}}},
    ):
        assert never_turned_record({**base, **bad}) is False, bad

    # Verify Native.prompt stamps turned_generation on admission (not when unadmitted) and PreInvocation stamps it.
    async def scenario():
        store = Store(tmp_path / 'host')
        try:
            binding = 'stamp-binding'
            record = _birth_record(tmp_path, context_binding_hash=sha(binding.encode()), setup_complete=False)
            store.agy_put('execution', record['host_uuid'], record)
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), binding, None)
            session.ready.set()
            runtime.sessions[session.sid] = session

            # Unadmitted prompt (setup_complete=False) must NOT stamp turned_generation.
            mid_bad = '00000000-0000-4000-8000-000000000110'
            store.agy_put('receipt', session.sid, {
                'message_uuid': mid_bad, 'generation': 1, 'rpc_id': 'rpc-bad', 'submitted': 'hi', 'status': 'accepted',
            }, mid_bad)
            await session.prompt(mid_bad)
            assert session.record.get('turned_generation') is None
            assert store.agy_get('execution', session.sid).get('turned_generation') is None

            # Admitted prompt stamps turned_generation before rpc returns.
            session.record['setup_complete'] = True
            session.save()
            seen_during_rpc = []

            async def fake_rpc(method, params, rpc_id=None, message_uuid=None):
                seen_during_rpc.append((
                    method,
                    session.record.get('turned_generation'),
                    store.agy_get('execution', session.sid).get('turned_generation'),
                ))
                return {}

            session.rpc = fake_rpc
            mid_ok = '00000000-0000-4000-8000-000000000111'
            store.agy_put('receipt', session.sid, {
                'message_uuid': mid_ok, 'generation': 1, 'rpc_id': 'rpc-ok', 'submitted': 'go', 'status': 'accepted',
            }, mid_ok)
            await session.prompt(mid_ok)
            assert seen_during_rpc == [('session/prompt', 1, 1)]
            assert never_turned_record(session.record) is False

            # Runtime.hook PreInvocation stamps turned_generation=generation on a fresh gen 2 without Native.prompt.
            native_root = tmp_path / 'native-pre'
            transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
            transcript.parent.mkdir(parents=True)
            transcript.write_text('', encoding='utf-8')
            session.record.update(
                generation=2,
                own_turn='idle',
                active_response=None,
                final_response=None,
                fully_idle=None,
                pending_inputs=[],
                hook_coverage={'state': 'unknown', 'counts': {e: 0 for e in HOOK_EVENTS}},
            )
            session.save()
            payload = {
                'hookEventName': 'PreInvocation',
                'conversationId': session.record['native_session_id'],
                'transcriptPath': str(transcript),
                'artifactDirectoryPath': str(native_root),
                'invocationNum': 1,
                'initialNumSteps': 0,
            }
            await runtime.hook(
                execution_id=session.record['execution_id'],
                generation=2,
                binding=binding,
                raw=json.dumps(payload),
                instance_id='inst-pre-stamp',
            )
            assert session.record['turned_generation'] == 2
            assert store.agy_get('execution', session.sid)['turned_generation'] == 2
            assert never_turned_record(session.record) is False
        finally:
            store.db.close()

    asyncio.run(scenario())


def test_reconcile_background_tasks_uses_never_turned_record_excludes_receipts_and_keeps_replayed_history(tmp_path):
    """P1 rev 13.2 §5.6 & P2 rev 2.6 §6 H2.2: ``Native.reconcile_background_tasks`` consumes
    ``never_turned_record``, enforces ``own_turn == 'idle'``, ``not current_progress``, and zero
    current-generation receipt rows while preserving C's ``replayed_history`` rows."""
    from claude_headless.antigravity import never_turned_record

    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(
            tmp_path,
            generation=2,
            turned_generation=1,
            last_input_uuid='00000000-0000-4000-8000-000000000501',
            generation_history=[{
                'generation': 1,
                'last_input_uuid': '00000000-0000-4000-8000-000000000501',
                'owner_evidence': {'generation': 1, 'process_absent': True, 'lock_held': False},
            }],
            hook_coverage={'state': 'observed', 'counts': {event: 0 for event in HOOK_EVENTS}},
            tasks={'coverage': 'unknown', 'items': []},
            wake_pending=None,
        )
        store.agy_put('execution', record['host_uuid'], record)
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
        session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)

        # 1. A resumed generation's inherited history is not new current-generation progress.
        assert never_turned_record(session.record) is True
        session.reconcile_background_tasks()
        assert session.record['tasks'] == {'coverage': 'complete', 'items': []}
        assert session.record['wake_pending'] is False

        # 2. A current-generation receipt row blocks never_turned completion even if record fields look quiet.
        session.record.update(tasks={'coverage': 'unknown', 'items': []}, wake_pending=None)
        session.save()
        mid = '00000000-0000-4000-8000-000000000502'
        store.agy_put('receipt', session.sid, {
            'message_uuid': mid, 'generation': 2, 'status': 'accepted',
        }, mid)
        session.reconcile_background_tasks()
        assert session.record['tasks']['coverage'] == 'unknown'
        assert session.record['wake_pending'] is None

        # 3. Genuine current-generation transcript progress blocks never_turned completion even without receipts.
        store.db.execute("DELETE FROM agy_records WHERE kind='receipt' AND host_uuid=?", (session.sid,))
        store.db.commit()
        from test_agy_context import source_at
        payload = source_at(tmp_path, session.record, [
            {'step_index': step, 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'status': 'DONE',
             'content': f'Current generation input {step}'} for step in range(2)])
        session.transcript.observe(payload)
        session.reconcile_background_tasks()
        assert session.record['tasks']['coverage'] == 'unknown'
        assert session.record['wake_pending'] is None
    finally:
        store.db.close()


@pytest.mark.parametrize('case,overrides,extra_kind', [
    ('active_response', {'active_response': 'rpc-first-input'}, None),
    ('pending_inputs', {'pending_inputs': ['00000000-0000-4000-8000-000000000201']}, None),
    ('pending_message_uuids', {'pending_message_uuids': ['00000000-0000-4000-8000-000000000202']}, None),
    ('current_gen_last_input_uuid_gen1', {'last_input_uuid': '00000000-0000-4000-8000-000000000203'}, None),
    ('current_gen_last_input_uuid_gen2', {
        'generation': 2,
        'generation_history': [{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000203'}],
        'last_input_uuid': '00000000-0000-4000-8000-000000000204',
    }, None),
    ('turned_generation_equals_generation', {'turned_generation': 1}, None),
    ('pre_invocation_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 1, 'Stop': 0}}}, None),
    ('post_invocation_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PostInvocation': 1}}}, None),
    ('pre_tool_use_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreToolUse': 1}}}, None),
    ('post_tool_use_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PostToolUse': 1}}}, None),
    ('stop_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 0, 'Stop': 1}}}, None),
    ('final_response_set', {'final_response': {'stopReason': 'end_turn'}}, None),
    ('fully_idle_true', {'fully_idle': True}, None),
    ('fully_idle_false', {'fully_idle': False}, None),
    ('setup_incomplete', {'setup_complete': False}, None),
    ('choices_unverified', {'choices': {'verified': False}}, None),
    ('state_initializing', {'state': 'initializing'}, None),
    ('own_turn_running', {'own_turn': 'running'}, None),
    ('close_closing', {'close': {'state': 'closing', 'generation': 1}}, None),
    ('close_pending', {'close_pending': True}, None),
    ('observation_unavailable_current_gen', {'observation_unavailable': {'generation': 1, 'reason': 'gone'}}, None),
    ('last_hook_reference_set', {'last_hook_reference': {'conversationId': 'c', 'transcriptPath': '/tmp/t'}}, None),
    ('source_last_step', {}, 'source_last_step'),
    ('source_attached_prior_offset', {}, 'source_attached_prior_offset'),
    ('source_attached_prior_last_step', {}, 'source_attached_prior_last_step'),
    ('current_gen_receipt', {}, 'receipt'),
    ('source_offset_gt_zero', {}, 'source_offset'),
    ('source_pending_true', {}, 'source_pending'),
    ('source_reconciled_false', {}, 'source_unreconciled'),
    ('source_prefix_ok_false', {}, 'source_prefix_bad'),
])
def test_birth_proof_strictly_excludes_every_first_input_turn_readiness_and_store_fact(
        tmp_path, case, overrides, extra_kind):
    """P1 rev 13.2 §5.6 conditions (1)–(4): every excluded fact prevents birth-proof reconciliation."""
    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path, **overrides)
        store.agy_put('execution', record['host_uuid'], record)
        if extra_kind == 'source_last_step':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'last_step': 0,
                'prefix_ok': True, 'pending': False, 'reconciled': True,
            }, record['generation'])
        elif extra_kind == 'source_attached_prior_offset':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'last_step': -1,
                'attached_prior_offset': 12, 'attached_prior_last_step': 0,
                'prefix_ok': True, 'pending': False, 'reconciled': True,
            }, record['generation'])
        elif extra_kind == 'source_attached_prior_last_step':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'last_step': -1,
                'attached_prior_offset': 0, 'attached_prior_last_step': 0,
                'prefix_ok': True, 'pending': False, 'reconciled': True,
            }, record['generation'])
        elif extra_kind == 'receipt':
            mid = '00000000-0000-4000-8000-000000000299'
            store.agy_put('receipt', record['host_uuid'], {
                'message_uuid': mid, 'generation': record['generation'], 'status': 'accepted',
            }, mid)
        elif extra_kind == 'source_offset':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 12, 'prefix_ok': True, 'pending': False, 'reconciled': True,
            }, record['generation'])
        elif extra_kind == 'source_pending':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'prefix_ok': True, 'pending': True, 'reconciled': True,
            }, record['generation'])
        elif extra_kind == 'source_unreconciled':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'prefix_ok': True, 'pending': False, 'reconciled': False,
            }, record['generation'])
        elif extra_kind == 'source_prefix_bad':
            store.agy_put('source', record['host_uuid'], {
                'generation': record['generation'], 'offset': 0, 'prefix_ok': False, 'pending': False, 'reconciled': True,
            }, record['generation'])
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, _ = messages[0]
        assert header['type'] == 'error', (case, header)
        assert header['reason'] == 'no native transcript reference is known yet'
        assert not header.get('birth_proof')
        stored = store.agy_get('execution', record['host_uuid'])
        assert stored['tasks']['coverage'] == 'unknown'
        assert stored['wake_pending'] is None
    finally:
        store.db.close()


def test_birth_proved_never_turned_uses_source_evidence_without_native_body_rows(tmp_path, monkeypatch):
    """Checkpoint 2 (Phase 4b): the birth proof is decided from source offset/last_step plus attached prior
    offset/step evidence and current-generation receipts; it never scans ``agy_records(kind='native')`` and
    never reads the transcript. A committed native body copy alone is not evidence."""
    from claude_headless import agy_observer_worker

    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path)
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('native', record['host_uuid'], {
            'generation': 1, 'status': 'DONE',
            'normalized': {'step_index': 0, 'cursor': '1:0:10:aa', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT'},
        }, '1:0:10:aa')
        scanned = []
        original = store.agy_records

        def read(kind, host_uuid=None):
            scanned.append(kind)
            return original(kind, host_uuid)

        monkeypatch.setattr(store, 'agy_records', read)
        assert agy_observer_worker._birth_proved_never_turned(store, record) is True
        assert 'native' not in scanned
    finally:
        store.db.close()


def test_birth_proved_never_turned_source_last_step_blocks_without_reading_receipts(tmp_path, monkeypatch):
    """A source's committed ``last_step`` is turn evidence: the proof fails before any receipt scan."""
    from claude_headless import agy_observer_worker

    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path)
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], {
            'generation': 1, 'offset': 0, 'last_step': 0,
            'prefix_ok': True, 'pending': False, 'reconciled': True,
        }, 1)
        scanned = []
        original = store.agy_records

        def read(kind, host_uuid=None):
            scanned.append(kind)
            return original(kind, host_uuid)

        monkeypatch.setattr(store, 'agy_records', read)
        assert agy_observer_worker._birth_proved_never_turned(store, record) is False
        assert scanned == []
    finally:
        store.db.close()


def test_birth_proved_never_turned_allows_clean_pathless_source_with_no_step(tmp_path):
    """The source sentinel ``last_step=-1`` with offset 0 is a clean never-turned source, not turn evidence."""
    from claude_headless import agy_observer_worker

    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path)
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], {
            'generation': 1, 'offset': 0, 'last_step': -1,
            'prefix_ok': True, 'pending': False, 'reconciled': True,
        }, 1)
        assert agy_observer_worker._birth_proved_never_turned(store, record) is True
    finally:
        store.db.close()


def test_birth_proof_accepts_inherited_last_input_and_preserves_unproved_earlier_tasks(tmp_path):
    """Rule B allows inherited prior-generation ``last_input_uuid`` and ``SessionStart``, and never fabricates
    empty work over an unproved earlier running task."""
    store = Store(tmp_path / 'host')
    try:
        # Unused resumed gen 2 with inherited last_input_uuid and SessionStart hook count only.
        record = _birth_record(
            tmp_path,
            generation=2,
            turned_generation=1,
            generation_history=[{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000301'}],
            last_input_uuid='00000000-0000-4000-8000-000000000301',
            hook_coverage={'state': 'observed', 'counts': {'SessionStart': 1, 'PreInvocation': 0, 'Stop': 0}},
        )
        store.agy_put('execution', record['host_uuid'], record)
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, payload = messages[0]
        assert header['type'] == 'frame'
        assert header['birth_proof'] is True
        assert header['complete'] is True
        assert header['stat'] is None
        decoded = agy_observer_worker.decode_frame(header, payload)
        assigned = {key: json.loads(val) for key, _, val in decoded['keys']}
        assert assigned['tasks'] == {'coverage': 'complete', 'items': []}
        assert assigned['wake_pending'] is False

        # An unproved earlier-generation running task must stay unknown (never fabricated empty).
        unproved = _birth_record(
            tmp_path,
            generation=2,
            turned_generation=1,
            generation_history=[{'generation': 1, 'owner_evidence': {'generation': 1, 'process_absent': False, 'lock_held': True}}],
            tasks={'coverage': 'unknown', 'items': [{'id': 'prior/task-1', 'generation': 1, 'state': 'running', 'end_reason': None}]},
        )
        store.agy_put('execution', unproved['host_uuid'], unproved)
        messages2 = _run_birth_worker_job(store, unproved)
        assert len(messages2) == 1
        header2, _ = messages2[0]
        assert header2['type'] == 'nothing'
        assert header2['birth_proof'] is True
        assert header2['complete'] is False
        assert header2['stat'] is None
        assert header2['records_version'] == store.agy_records_version(unproved['host_uuid'])
        stored2 = store.agy_get('execution', unproved['host_uuid'])
        assert stored2['tasks']['coverage'] == 'unknown'
        assert stored2['wake_pending'] is None
        assert stored2['tasks']['items'][0]['state'] == 'running'
    finally:
        store.db.close()


def test_nc1_live_native_send_refuses_birth_proof_and_keeps_work_unknown(tmp_path):
    """NC-1 (P1 rev 13.2 §6 R7 / P2 §6 H2.3): real ``Native.send`` (first input pending + current-gen receipt,
    no transcript reference yet) causes ``run_job`` to return ``type='error'``, never a ``birth_proof`` frame
    or ``nothing``, leaving ``tasks.coverage == 'unknown'``."""
    async def scenario():
        store = Store(tmp_path / 'host')
        try:
            record = _birth_record(tmp_path)
            store.agy_put('execution', record['host_uuid'], record)
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
            runtime.login_account_reader = lambda: dict(record['account'])
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)
            session.save()
            runtime.sessions[session.sid] = session

            async def noop_prompt(mid):
                return None

            session.prompt = noop_prompt
            await session.send(1, '00000000-0000-4000-8000-000000000601', 'Real first input.', 'Real first input.')
            messages = _run_birth_worker_job(store, session.record)
            assert len(messages) == 1
            header, _ = messages[0]
            assert header['type'] == 'error'
            assert not header.get('birth_proof')
            assert store.agy_get('execution', session.sid)['tasks']['coverage'] == 'unknown'
        finally:
            store.db.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('race', [
    'send_first_input',
    'real_session_start_hook',
    'in_memory_first_input',
    'in_memory_transcript_reference',
    'stored_source_reference',
])
def test_nc2_birth_proof_frame_rejects_when_first_input_or_reference_lands_before_commit(tmp_path, race):
    """NC-2 (P1 rev 13.2 §5.6 & §6 R7): a paused ``birth_proof=True`` frame raced by real ``Native.send``,
    real ``SessionStart``, pure in-memory first input, uncommitted ``last_hook_reference``, or stored ``source``
    reference is voided fail-closed in ``Runtime.apply_frame``."""
    async def scenario():
        store = Store(tmp_path / 'host')
        runtime = None
        try:
            binding = 'fixture-binding-nc2'
            record = _birth_record(tmp_path, context_binding_hash=sha(binding.encode()))
            store.agy_put('execution', record['host_uuid'], record)
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
            runtime.login_account_reader = lambda: dict(record['account'])
            runtime.OBSERVER_QUIET_S = 0
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), binding, None)
            session.save()
            runtime.sessions[session.sid] = session
            runtime._watch(session).unobserved = True

            held, original_schedule = [], runtime._observer_schedule

            def hold_schedule():
                job = runtime.observer.job
                if job is not None and job.frames:
                    held.append((job, job.frames[0][0], job.frames[0][1]))

            runtime._observer_schedule = hold_schedule
            await runtime._observer_spawn()
            await runtime.observer_tick()
            deadline = time.monotonic() + 10
            while not held and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert held and held[0][1]['birth_proof'] is True
            held_job, held_header, held_payload = held[0]

            if race == 'send_first_input':
                async def noop_prompt(mid):
                    return None
                session.prompt = noop_prompt
                await session.send(1, '00000000-0000-4000-8000-000000000401', 'First input.', 'First input.')
            elif race == 'real_session_start_hook':
                native_root = tmp_path / 'native-nc2'
                transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
                transcript.parent.mkdir(parents=True)
                transcript.write_bytes(b'{bad-json\n')
                payload = {
                    'hookEventName': 'SessionStart',
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(transcript),
                    'artifactDirectoryPath': str(native_root),
                }
                await runtime.hook(
                    execution_id=session.record['execution_id'],
                    generation=1,
                    binding=binding,
                    raw=json.dumps(payload),
                    instance_id='inst-nc2',
                )
            elif race == 'in_memory_first_input':
                # Pure in-memory mutation (records_version unchanged) must STILL reject on birth_proof_record.
                session.record['active_response'] = 'rpc-in-memory-race'
            elif race == 'in_memory_transcript_reference':
                # Pure in-memory transcript reference (records_version unchanged) must STILL reject.
                session.last_hook_reference = {
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(tmp_path / 'transcript.jsonl'),
                    'artifactDirectoryPath': str(tmp_path),
                }
            elif race == 'stored_source_reference':
                store.agy_put('source', session.sid, {
                    'generation': 1,
                    'path': str(tmp_path / 'transcript.jsonl'),
                    'artifact_root': str(tmp_path),
                    'ok': True,
                    'prefix_ok': True,
                    'pending': False,
                }, 1)

            runtime._observer_schedule = original_schedule
            original_schedule()
            deadline = time.monotonic() + 5
            while runtime.observer.job is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.005)

            assert runtime.observer.outcomes.get('void') == 1
            assert not runtime.observer.outcomes.get('applied')
            if race == 'real_session_start_hook':
                from claude_headless.antigravity import birth_proof_record
                from claude_headless.card_writer import neon_card
                assert session.last_hook_reference is not None
                assert birth_proof_record(session.record) is False
                # Directly confirm apply_frame itself rejects the paused birth-proof frame fail-closed.
                runtime.observer.job = held_job
                assert runtime.apply_frame(held_header, held_payload) is False
                assert not runtime.observer.outcomes.get('applied')
                assert neon_card(session.record, source=session.transcript.source())['work']['coverage'] == 'unknown'
            else:
                assert session.record['tasks']['coverage'] == 'unknown'
                assert session.record['wake_pending'] is None
                stored = store.agy_get('execution', session.sid)
                assert stored['tasks']['coverage'] == 'unknown'
                assert stored['wake_pending'] is None

            if race == 'send_first_input':
                runtime.observer.next_step_at = 0.0
                await runtime.observer_tick()
                deadline = time.monotonic() + 10
                while runtime.observer.job is not None and time.monotonic() < deadline:
                    await asyncio.sleep(0.005)
                assert runtime.observer.outcomes.get('error') == 1
                assert not runtime.observer.outcomes.get('applied')
                assert session.record['tasks']['coverage'] == 'unknown'
                assert session.record['wake_pending'] is None
        finally:
            if runtime is not None:
                await runtime.stop()
            store.db.close()

    asyncio.run(scenario())


@pytest.mark.parametrize('race', [
    'native_send_without_observer_note',
    'in_memory_first_input_without_observer_note',
    'session_start_with_observer_note',
])
def test_nc3_paused_birth_proof_nothing_voided_by_send_and_by_session_start_observer_note(tmp_path, race):
    """NC-3 (P1 rev 13.2 §5.6 & §6 R7): paused birth-proof ``type='nothing'`` is voided fail-closed in
    ``Runtime._observer_message`` (a) independently via real ``Native.send`` or pure in-memory mutation (where
    ``observer_note`` does not run) and (b) via real ``SessionStart`` leaving an unfinished ``source`` and
    calling ``Runtime.observer_note``, preserving newer ``watch.facts``/backoff/candidate."""
    async def scenario():
        store = Store(tmp_path / 'host')
        runtime = None
        try:
            binding = 'fixture-binding-nc3'
            record = _birth_record(
                tmp_path,
                generation=2,
                turned_generation=1,
                context_binding_hash=sha(binding.encode()),
                generation_history=[{
                    'generation': 1,
                    'owner_evidence': {'generation': 1, 'process_absent': False, 'lock_held': True},
                }],
                tasks={'coverage': 'unknown', 'items': [{
                    'id': 'prior/task-nc3', 'generation': 1, 'state': 'running', 'end_reason': None,
                }]},
            )
            store.agy_put('execution', record['host_uuid'], record)
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
            runtime.login_account_reader = lambda: dict(record['account'])
            runtime.OBSERVER_QUIET_S = 0
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), binding, None)
            session.save()
            runtime.sessions[session.sid] = session
            watch = runtime._watch(session)
            watch.unobserved = True
            watch.facts = {
                'pending': True, 'prefix_ok': True, 'reconciled': False,
                'reason': 'pre-race', 'continuity_lost': False, 'observation_pending': True,
            }
            runtime._observer_backoff(watch)
            prior_facts = dict(watch.facts)
            prior_failures = watch.failures

            captured_nothing = []
            orig_message = runtime._observer_message

            def intercept_message(link, header, payload):
                if header.get('type') == 'nothing':
                    captured_nothing.append((link, header, payload))
                    return
                orig_message(link, header, payload)

            runtime._observer_message = intercept_message
            await runtime._observer_spawn()
            await runtime.observer_tick()
            deadline = time.monotonic() + 10
            while not captured_nothing and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert len(captured_nothing) == 1
            link, nothing_header, nothing_payload = captured_nothing[0]
            assert nothing_header['type'] == 'nothing'
            assert nothing_header['birth_proof'] is True
            assert nothing_header['complete'] is False
            assert nothing_header['records_version'] == store.agy_records_version(session.sid)

            runtime._observer_message = orig_message
            if race == 'native_send_without_observer_note':
                async def noop_prompt(mid):
                    return None
                session.prompt = noop_prompt
                await session.send(2, '00000000-0000-4000-8000-000000000701', 'Race input.', 'Race input.')
                # Native.send does NOT call observer_note; observer.job stays active until _observer_message checks.
                assert runtime.observer.job is not None
                orig_message(link, nothing_header, nothing_payload)
                assert runtime.observer.outcomes.get('void') == 1
                assert not runtime.observer.outcomes.get('nothing')
                assert watch.facts == prior_facts
                assert watch.failures == prior_failures
                assert runtime._observer_candidate(session, watch) is True
            elif race == 'in_memory_first_input_without_observer_note':
                # Pure in-memory mutation (records_version unchanged) still fails closed on live birth_proof_record.
                session.record['active_response'] = 'rpc-in-memory-nothing-race'
                assert runtime.observer.job is not None
                orig_message(link, nothing_header, nothing_payload)
                assert runtime.observer.outcomes.get('void') == 1
                assert not runtime.observer.outcomes.get('nothing')
                assert watch.facts == prior_facts
                assert watch.failures == prior_failures
                assert runtime._observer_candidate(session, watch) is True
            else:
                native_root = tmp_path / 'native-nc3'
                transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
                transcript.parent.mkdir(parents=True)
                transcript.write_bytes(b'{malformed-unfinished-line\n')
                payload = {
                    'hookEventName': 'SessionStart',
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(transcript),
                    'artifactDirectoryPath': str(native_root),
                }
                await runtime.hook(
                    execution_id=session.record['execution_id'],
                    generation=2,
                    binding=binding,
                    raw=json.dumps(payload),
                    instance_id='inst-nc3',
                )
                assert runtime.observer.job is None
                assert runtime.observer.counts.get('void') == 1
                newer_facts = dict(watch.facts)
                newer_failures = watch.failures
                newer_retry = watch.retry_at
                assert newer_facts['prefix_ok'] is False
                assert newer_failures >= 1 and newer_retry is not None
                assert runtime._observer_candidate(session, watch) is True
                orig_message(link, nothing_header, nothing_payload)
                assert not runtime.observer.outcomes.get('nothing')
                assert watch.facts == newer_facts
                assert watch.failures == newer_failures
                assert watch.retry_at == newer_retry
                assert runtime._observer_candidate(session, watch) is True
        finally:
            if runtime is not None:
                await runtime.stop()
            store.db.close()

    asyncio.run(scenario())


def test_checked_nothing_rejects_stale_or_missing_records_version_without_birth_proof(tmp_path):
    """P1 rev 13.2 §5.6: checked ``type='nothing'`` CAS rejects stale or missing ``records_version``
    even on non-birth-proof jobs without overwriting ``watch.facts`` or clearing backoff."""
    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path)
        store.agy_put('execution', record['host_uuid'], record)
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={}))
        session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)
        runtime.sessions[session.sid] = session
        watch = runtime._watch(session)
        watch.facts = {'pending': True, 'prefix_ok': True, 'reconciled': False, 'reason': 'prior'}
        runtime._observer_backoff(watch)
        prior_facts = dict(watch.facts)
        prior_failures = watch.failures

        fake_link = SimpleNamespace(send=lambda msg: None)
        runtime.observer.link = fake_link
        from claude_headless.antigravity import _Job
        job = _Job(session.sid, 1, 7, time.monotonic())
        runtime.observer.job = job
        watch.attempt = 7

        stale_version = store.agy_records_version(session.sid) - 1
        runtime._observer_message(fake_link, {
            'type': 'nothing', 'sid': session.sid, 'generation': 1, 'attempt': 7,
            'records_version': stale_version, 'stat': None, 'complete': True, 'facts': {'pending': False},
        }, b'')
        assert runtime.observer.job is None
        assert runtime.observer.outcomes.get('void') == 1
        assert not runtime.observer.outcomes.get('nothing')
        assert watch.facts == prior_facts
        assert watch.failures == prior_failures
        assert watch.void is True
    finally:
        store.db.close()


def test_nc4_resumed_generation_with_continuity_lost_source_returns_error(tmp_path):
    """NC-4 (P1 rev 13.2 §5.6 & §6 R7): resumed generation with ``continuity_lost`` ``source`` and no
    reference returns ``type='error'``, never ``birth_proof``, keeping ``tasks.coverage == 'unknown'``."""
    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(
            tmp_path,
            generation=2,
            turned_generation=1,
            generation_history=[{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000801'}],
            last_input_uuid='00000000-0000-4000-8000-000000000801',
        )
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], {
            'generation': 2,
            'ok': False,
            'prefix_ok': False,
            'continuity_lost': True,
            'pending': False,
            'reconciled': True,
            'reason': 'prior transcript continuity lost',
        }, 2)
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, _ = messages[0]
        assert header['type'] == 'error'
        assert not header.get('birth_proof')
        assert store.agy_get('execution', record['host_uuid'])['tasks']['coverage'] == 'unknown'
    finally:
        store.db.close()
