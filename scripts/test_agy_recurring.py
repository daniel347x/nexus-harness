"""Piece C tests: recurring send (only_if_idle/SendBusy), turn-bounded immutable receipts,
per-turn delivery scoping, per-input Result attribution, read-only turn_reply, bounded close,
and CF-06 adopted-mid-turn settlement (step gap + missing PostToolUse + live-turn wait).
"""
import asyncio
import copy
import json
import os
from pathlib import Path
import sys
import uuid

import pytest

from claude_headless import agy_reads, channels
from claude_headless.agy_context import Transcript, context_report
from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.antigravity import Native, Runtime, work_status
from claude_headless.client import Client, HostError
from claude_headless.host import Host, SendBusy, witness
from claude_headless.store import Store
import oc_agy
import oc_landing
import oc_backend
import oc_socket_wait
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post
from test_agy_runtime import publish_cards, Harness, PEER, observe_then_read, settled_state, until
from test_agy_warm_adoption import WarmHarness


MULTI_TURN_PEER = PEER.replace(
    'import json, os, pathlib, subprocess, sys, uuid',
    'import json, os, pathlib, subprocess, sys, time, uuid\nturn_counter = 0',
).replace(
    '        if text != "no hooks":\n'
    '            hook("SessionStart")\n'
    '            hook("PreInvocation", initialNumSteps=step, invocationNum=0)',
    '''        if text != "no hooks":
            if turn_counter == 0:
                hook("SessionStart")
            hook("PreInvocation", initialNumSteps=step, invocationNum=turn_counter)''',
).replace(
    '        row("PLANNER_RESPONSE", "MODEL", "fixture answer", model="gemini-4-neon-xhigh",\n'
    '            input_tokens=100, cache_read_tokens=20, output_tokens=7,\n'
    '            created_at="2026-12-05T06:00:00Z")',
    '''        turn_no = step
        gate = os.environ.get("AGY_TEST_TURN_GATE")
        if gate and text == "hold turn":
            pathlib.Path(gate + ".holding").write_text("holding")
            while not pathlib.Path(gate).exists():
                time.sleep(.01)
        if text == "checkpoint turn":
            row("CHECKPOINT", "SYSTEM", "native checkpoint summary")
        row("PLANNER_RESPONSE", "MODEL", f"reply for [{text}] at step {turn_no}", model="gemini-4-neon-xhigh",
            input_tokens=100, cache_read_tokens=20, output_tokens=7,
            created_at="2026-12-05T06:00:00Z")''',
).replace(
    '        if text != "no hooks":\n'
    '            hook("PostInvocation", initialNumSteps=step - 1, invocationNum=0)',
    '''        if text != "no hooks":
            hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_counter)''',
).replace(
    '        if text != "no hooks":\n'
    '            hook("Stop", executionNum=0, fullyIdle=text != "background", terminationReason="NO_TOOL_CALL", error="")',
    '''        if text != "no hooks":
            hook("Stop", executionNum=turn_counter, fullyIdle=text != "background", terminationReason="NO_TOOL_CALL", error="")
        turn_counter += 1''',
).replace(
    '    elif method == "session/close":\n        answer = {}',
    '''    elif method == "session/close":
        if os.environ.get("AGY_TEST_HANG_CLOSE"):
            while True:
                time.sleep(.05)
        answer = {}''',
)


class MultiTurnHarness(Harness):
    def __init__(self, tmp_path, *, transport='pipes', hang_close=False):
        super().__init__(tmp_path)
        self.transport = transport
        self.hang_close = hang_close
        self.peer.write_text(MULTI_TURN_PEER)
        self.turn_gate = tmp_path / 'turn-gate'

    def builder(self, record, binding):
        config = super().builder(record, binding)
        config['safe']['transport'] = self.transport
        if self.transport == 'channels':
            config['safe'].pop('channels_off_reason', None)
        config['env']['AGY_TEST_TURN_GATE'] = str(self.turn_gate)
        if self.hang_close:
            config['env']['AGY_TEST_HANG_CLOSE'] = '1'
        return config

    async def start(self):
        await super().start()
        await until(lambda: self.host.server is not None and self.host.server.is_serving())

    async def finish(self):
        from claude_headless import close_task
        self.turn_gate.touch()
        for session in list(self.host.antigravity.sessions.values()):
            if session.process is not None and session.process.returncode is None:
                if self.hang_close:
                    try:
                        session.process.terminate()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(session.process.wait(), 5)
                    except TimeoutError:
                        session.process.kill()
                        await session.process.wait()
                    if session.tasks:
                        session.tasks[0].cancel()
                        await asyncio.gather(*session.tasks, return_exceptions=True)
                    if session.on_channels:
                        session.process.close_readers()
                        session.process.stdin.close()
                elif session.record.get('native_session_id'):
                    await close_task.start(self.host.antigravity, session)
                else:
                    session.process.stdin.close()
                    await session.process.wait()
        self.serving.cancel()
        await asyncio.gather(self.serving, return_exceptions=True)
        self.host.store.db.close()
        os.close(self.host.host_lock)


# --------------------------------------------------------------------------- C1


def test_c1_only_if_idle_send_busy_reasons_and_duplicate_idempotency(tmp_path):
    """C1 (a)-(d): duplicate before gate, typed SendBusy with zero writes, distinct receipt states, health cap."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            health = await rig.client.acall('health')
            assert health['send_only_if_idle'] == 1
            assert health['antigravity_send_only_if_idle'] == 1
            assert 'turn_reply' in health['antigravity_operations']
            assert 'close' in health['antigravity_operations']

            # oc_agy capability surface
            host_conn = oc_backend.HostConnection(rig.host.socket_path, wait=False)
            host_conn.health = health
            assert oc_agy.supports_only_if_idle(host_conn) is True
            assert oc_agy.supports_operation(host_conn, 'turn_reply') is True
            assert oc_agy.supports_operation(host_conn, 'close') is True

            _, session = await rig.launch()
            eid = session.record['execution_id']
            stdin_path = Path(session.record['run_dir']) / 'stdin.bin'

            # 1. Start a held turn with default only_if_idle=False (byte-for-byte unchanged behavior)
            mid1 = str(uuid.uuid4())
            r1 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid1, original='hold turn', submitted='hold turn')
            assert 'only_if_idle' not in r1
            await until(lambda: (tmp_path / 'turn-gate.holding').exists())

            # (a) Duplicate message_uuid is answered BEFORE busy gate even with only_if_idle=True!
            stdin_before = stdin_path.read_bytes()
            dup = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                         message_uuid=mid1, original='hold turn', submitted='hold turn',
                                         only_if_idle=True)
            assert dup['message_uuid'] == mid1 and dup['rpc_id'] == r1['rpc_id']
            assert stdin_path.read_bytes() == stdin_before

            # (b) While turn is running, only_if_idle=True refuses with typed SendBusy(own_turn) and writes NOTHING
            mid_refused = str(uuid.uuid4())
            with pytest.raises(HostError) as exc:
                await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                       message_uuid=mid_refused, original='blocked', submitted='blocked',
                                       only_if_idle=True)
            assert str(exc.value).startswith('SendBusy: busy: own_turn: ')
            assert rig.host.store.agy_get('receipt', session.sid, mid_refused) is None
            assert stdin_path.read_bytes() == stdin_before
            assert session.record['last_input_uuid'] == mid1

            # Verify oc_backend.HostConnection parses Antigravity SendBusy into SeatBusy(reason='own_turn')!
            def sync_deliver():
                hc = oc_backend.connect(rig.host.socket_path, require_seats=False, wait=False)
                return oc_agy.deliver(hc, eid, 1, 'blocked', mid_refused, only_if_idle=True)
            with pytest.raises(oc_backend.SeatBusy) as seat_busy:
                await asyncio.to_thread(sync_deliver)
            assert seat_busy.value.reason == 'own_turn'
            assert rig.host.store.agy_get('receipt', session.sid, mid_refused) is None

            # P6 admits a prepared message during a running turn once the earlier input is consumed.
            # only_if_idle=True above still refuses it without a receipt or stdin write.
            prepared = await rig.client.acall(
                'antigravity', operation='send', execution_id=eid, generation=1,
                message_uuid=mid_refused, original='prepared input', submitted='prepared input')
            assert prepared['accepted'] and prepared['write_intent']
            assert prepared['original'] == prepared['submitted'] == 'prepared input'

            # Release turn 1 and let it complete cleanly
            rig.turn_gate.touch()
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid1).get('completed'))
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid_refused).get('completed'))
            done1 = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid1)
            assert done1['completed'] is True and done1['consumed'] is True and done1['status'] == 'completed'
            assert oc_agy.receipt_state(done1) == 'completed'

            # Test every other SendBusy reason: not_ready, pending_input, episode_open, wake_due, retry
            unc_mid = str(uuid.uuid4())
            cases = [
                ('not_ready', {'state': 'starting', 'setup_complete': False}),
                ('pending_input', {'pending_inputs': [unc_mid], 'unconsumed_inputs': [unc_mid]}),
                ('episode_open', {'active_response': 'rpc-wedged', 'pending_inputs': [], 'unconsumed_inputs': []}),
                ('wake_due', {'wake_pending': True}),
                ('retry', {'native_retry_active': True}),
            ]
            saved = copy.deepcopy(session.record)
            stdin_before = stdin_path.read_bytes()
            for expected_reason, patch in cases:
                session.record.clear()
                session.record.update(copy.deepcopy(saved))
                session.record.update(patch)
                probe_mid = str(uuid.uuid4())
                with pytest.raises(HostError) as err:
                    await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                           message_uuid=probe_mid, original='probe', submitted='probe',
                                           only_if_idle=True)
                assert str(err.value).startswith(f'SendBusy: busy: {expected_reason}: '), str(err.value)
                assert rig.host.store.agy_get('receipt', session.sid, probe_mid) is None
                assert stdin_path.read_bytes() == stdin_before

            # Restore idle state and prove only_if_idle=True now succeeds cleanly!
            session.record.clear()
            session.record.update(copy.deepcopy(saved))
            mid2 = str(uuid.uuid4())
            r2 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid2, original='second turn', submitted='second turn',
                                        only_if_idle=True)
            assert r2['only_if_idle'] is True and r2['accepted'] is True
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid2).get('completed'))
            done2 = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid2)
            assert done2['completed'] is True and done2['status'] == 'completed'
        finally:
            await rig.finish()
    asyncio.run(scenario())


# --------------------------------------------------------------------------- C2 & C4


def test_c2_c4_three_turns_identical_wake_immutability_and_read_only_turn_reply(tmp_path, monkeypatch):
    """C2 + C4: 3 live turns (identical text on turns 2 & 3), immutable consumed/completed receipts,
    and read-only turn_reply for old and new turns strictly from committed Store rows (never ~/.gemini)."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            mids = [str(uuid.uuid4()) for _ in range(3)]
            texts = ['turn one distinct', 'identical wake text', 'identical wake text']
            snapshots = []

            for idx, (mid, text) in enumerate(zip(mids, texts)):
                await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                       message_uuid=mid, original=text, submitted=text, only_if_idle=True)
                await until(lambda m=mid: rig.host.store.agy_get('receipt', session.sid, m).get('completed'))
                rec = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid)
                assert rec['consumed'] is True and rec['responded'] is True and rec['completed'] is True
                assert rec['status'] == 'completed'
                assert not rec.get('consumption_unknown')
                snapshots.append(copy.deepcopy(rec))

            # Every earlier receipt stayed byte-for-byte identical after identical wake text on turn 3!
            for idx, (mid, snap) in enumerate(zip(mids, snapshots)):
                after = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid)
                assert after == snap, f'Turn {idx + 1} receipt mutated after later turns'
                assert not after.get('consumption_unknown')

            # Distinct consumption steps in strict order
            assert snapshots[0]['consumption_step'] < snapshots[1]['consumption_step'] < snapshots[2]['consumption_step']

            # Reconciling again must NOT bump store version for already-completed receipts
            ver_before = rig.host.store.agy_version()
            receipt_before = rig.host.store.agy_get('receipt', session.sid, mids[0])
            session.reconcile_receipts()
            assert rig.host.store.agy_get('receipt', session.sid, mids[0]) == receipt_before
            # Neither are the receipts rewritten, nor does session.save() of an unchanged record advance the version
            # (part 1 R1, N6: Store.agy_put writes only on change).
            assert rig.host.store.agy_version() == ver_before

            # C4: turn_reply works purely from committed Store rows (PRAGMA query_only + Path.open blocked)
            rig.host.store.db.execute('PRAGMA query_only=ON')
            try:
                def forbidden(*args, **kwargs):
                    raise AssertionError('turn_reply must never read ~/.gemini or filesystem')
                with monkeypatch.context() as blocked:
                    blocked.setattr(Path, 'open', forbidden)
                    blocked.setattr(Path, 'stat', forbidden)
                    blocked.setattr(Path, 'read_bytes', forbidden)
                    blocked.setattr(Path, 'read_text', forbidden)
                    reply1 = agy_reads.answer(rig.host.store.db, 'turn_reply', execution_id=eid, message_uuid=mids[0])
                    reply2 = agy_reads.answer(rig.host.store.db, 'turn_reply', execution_id=eid, message_uuid=mids[1])
                    reply3 = agy_reads.answer(rig.host.store.db, 'turn_reply', execution_id=eid, message_uuid=mids[2])
                    reply_default = agy_reads.answer(rig.host.store.db, 'turn_reply', execution_id=eid)
            finally:
                rig.host.store.db.execute('PRAGMA query_only=OFF')

            assert reply1['completed'] is True and 'reply for [turn one distinct]' in reply1['text']
            assert reply2['completed'] is True and 'reply for [identical wake text]' in reply2['text']
            assert reply3['completed'] is True and 'reply for [identical wake text]' in reply3['text']
            assert reply1['end_step'] < reply2['end_step'] < reply3['end_step']
            assert reply1['text'] != reply2['text'] and reply2['text'] != reply3['text']
            assert reply_default == reply3
            assert reply1['source'] == 'committed native PLANNER_RESPONSE rows'

            # Verify oc_agy.turn_reply IPC wrapper works too
            def sync_reply():
                hc = oc_backend.connect(rig.host.socket_path, require_seats=False, wait=False)
                return oc_agy.turn_reply(hc, eid, mids[0])
            assert await asyncio.to_thread(sync_reply) == reply1

            # Verify an incomplete receipt returns completed=False without mutating anything
            pending_mid = str(uuid.uuid4())
            rig.host.store.agy_put('receipt', session.sid, {
                'message_uuid': pending_mid, 'generation': 1, 'status': 'admitted',
                'consumed': True, 'consumption_step': 99, 'responded': False, 'completed': False,
            }, pending_mid)
            incomplete_reply = agy_reads.answer(rig.host.store.db, 'turn_reply', execution_id=eid, message_uuid=pending_mid)
            assert incomplete_reply['completed'] is False and incomplete_reply['text'] is None
            assert incomplete_reply['texts'] == []
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_c2_consumed_receipt_still_updates_responded_and_completed_only(tmp_path):
    """Verify what is immutable vs what legitimately updates after consumed=True."""
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        mid1, mid2 = str(uuid.uuid4()), str(uuid.uuid4())
        payload = source_at(tmp_path, record, [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'wake'},
            model_row(1),
            {'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'wake'},
            model_row(3),
        ])
        from types import SimpleNamespace
        host_stub = SimpleNamespace(store=store, changed=asyncio.Event())
        runtime = Runtime(host_stub)
        native = Native(runtime, record, None, None)
        native.transcript.observe(payload)

        # Receipt 1 was consumed at step 0, not yet responded
        store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mid1, 'generation': 1, 'rpc_id': 'rpc-1', 'submitted': 'wake', 'original': 'wake',
            'native_before_step': -1, 'accepted_at': 10, 'status': 'admitted',
            'consumed': False, 'responded': False, 'completed': False,
        }, mid1)
        store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mid2, 'generation': 1, 'rpc_id': 'rpc-2', 'submitted': 'wake', 'original': 'wake',
            'native_before_step': 1, 'accepted_at': 20, 'status': 'accepted',
            'consumed': False, 'responded': False, 'completed': False,
        }, mid2)

        # Turn-bounded reconcile matches step 0 for mid1 and step 2 for mid2 with zero consumption_unknown!
        native.reconcile_receipts()
        r1 = store.agy_get('receipt', record['host_uuid'], mid1)
        r2 = store.agy_get('receipt', record['host_uuid'], mid2)
        assert r1['consumed'] is True and r1['consumption_step'] == 0 and not r1.get('consumption_unknown')
        assert r1['status'] == 'consumed' and r1['completed'] is False
        assert r2['consumed'] is True and r2['consumption_step'] == 2 and not r2.get('consumption_unknown')
        assert oc_agy.receipt_state(r1) == 'consumed'

        # Now prompt_response legitimately updates responded/response/response_at -> reconcile flips completed!
        native.prompt_response('rpc-1', {'id': 'rpc-1', 'result': {'stopReason': 'end_turn'}}, 42)
        r1_done = store.agy_get('receipt', record['host_uuid'], mid1)
        assert r1_done['consumed'] is True and r1_done['consumption_step'] == 0
        assert r1_done['responded'] is True and r1_done['response'] == {'stopReason': 'end_turn'}
        assert r1_done['response_at'] is not None and r1_done['completed'] is True
        assert r1_done['status'] == 'completed'
        assert oc_agy.receipt_state(r1_done) == 'completed'

        # Ambiguous unconsumed receipt produces distinct consumption_unknown state
        mid3 = str(uuid.uuid4())
        store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mid3, 'generation': 1, 'rpc_id': 'rpc-3', 'submitted': 'wake', 'original': 'wake',
            'native_before_step': -1, 'accepted_at': 30, 'status': 'accepted',
            'consumed': False, 'responded': False, 'completed': False,
        }, mid3)
        native.reconcile_receipts()
        r3 = store.agy_get('receipt', record['host_uuid'], mid3)
        assert r3['consumption_unknown'] and r3['status'] == 'consumption_unknown'
        assert oc_agy.receipt_state(r3) == 'consumption_unknown'
        assert r3['completed'] is False
    finally:
        store.db.close()


def test_c2_per_turn_delivery_compaction_does_not_latch_next_turn(tmp_path):
    """C2: a checkpoint compacts Turn 1's delivered read as visible history without latching attention on Turn 2."""
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        mid1, mid2 = str(uuid.uuid4()), str(uuid.uuid4())
        record.update(state='ready', setup_complete=True, own_turn='idle', active_response=None,
                      fully_idle=True, wake_pending=False, pending_inputs=[],
                      final_response={'stopReason': 'end_turn'},
                      tasks={'coverage': 'complete', 'items': []},
                      last_input_uuid=mid1, current_turn_before_step=-1)
        delivery = Delivery(store, record)
        payload = post(tmp_path, record, b'turn one large read', step=2)
        payload['result'] = 'turn one inline read'
        delivery.retain(payload, 1)
        rows = [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'turn 1'},
            model_row(1),
            {'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'turn one inline read'},
            model_row(3),
        ]
        t_payload = source_at(tmp_path, record, rows)
        transcript = Transcript(store, record)
        source = transcript.observe(t_payload)
        delivery.reconcile(transcript.rows(), source)
        assert delivery.report()['complete'] is True
        assert work_status(record, delivery.report())['phase'] == 'done'

        # Turn 2 begins and native CHECKPOINT fires; Turn 1's delivered read becomes summary-only history.
        record.update(last_input_uuid=mid2, current_turn_before_step=3)
        rows.extend([
            {'step_index': 4, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'turn 2'},
            {'step_index': 5, 'status': 'DONE', 'type': 'CHECKPOINT', 'source': 'SYSTEM', 'content': 'summary'},
            model_row(6),
        ])
        source_at(tmp_path, record, rows)
        source = transcript.observe(t_payload)
        delivery.reconcile(transcript.rows(), source)
        report = delivery.report()
        # Residency changes, but the proved delivery state and consuming receipt stay visible.
        assert report['results'][0]['state'] == 'delivered'
        assert report['results'][0]['residency'] == 'summary only'
        assert report['results'][0]['input_uuid'] == mid1
        assert report['results'][0]['delivered_at_invocation']['step_index'] == 3
        # Turn 2 delivery is NOT latched by Turn 1's compaction!
        assert report['required_incomplete'] is False
        assert report['complete'] is True
        assert work_status(record, report)['phase'] == 'done'
    finally:
        store.db.close()


# --------------------------------------------------------------------------- C3


def test_c3_per_input_result_attribution_and_result_required_false(tmp_path):
    """C3: per-input boundaries on receipts let turn 1 collect after turn 2; result_required=false refuses explicitly."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            eid_uuid = str(uuid.uuid4())
            eid = 'agy-' + eid_uuid
            mid1 = str(uuid.uuid4())
            b1 = oc_landing.result_boundary(eid, '[ap:SOCK1]', mid1)
            _, session = await rig.launch(
                host_uuid=eid_uuid, socket='[ap:SOCK1]',
                labels={'kind': 'seat', 'quick': True, 'result_boundary': json.dumps(b1)})

            # Turn 1: auto-mirrors launch result_boundary onto receipt 1
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid1, original='first task', submitted='first task')
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid1).get('completed'))
            rec1 = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid1)
            assert rec1['result_boundary'] == b1

            # Turn 2: explicit per-input boundary stored on receipt 2
            mid2 = str(uuid.uuid4())
            b2 = oc_landing.result_boundary(eid, '[ap:SOCK2]', mid2)
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid2, original='second task', submitted='second task',
                                   only_if_idle=True, result_boundary=b2)
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid2).get('completed'))
            rec2 = await rig.client.acall('antigravity', operation='receipt', execution_id=eid, message_uuid=mid2)
            assert rec2['result_boundary'] == b2

            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            st = await rig.client.acall('antigravity', operation='state', execution_id=eid)
            assert st['phase'] == 'done'
            assert st['last_input_uuid'] == mid2
            assert st['last_input_result_boundary'] == b2

            # Turn 1 can STILL be collected by its own receipt after Turn 2 ran!
            note1 = f"Prompt\n\n## Result\n{b1['marker']}\nTurn 1 landed.\n"
            code1, text1 = oc_agy.collection(st, receipt=rec1, read=lambda s: note1)
            assert code1 == 0 and 'Turn 1 landed.' in text1

            # Turn 2 collects through the ordinary state() path using its per-input boundary!
            note2 = f"Prompt\n\n## Result\n{b2['marker']}\nTurn 2 landed.\n"
            code2, text2 = oc_agy.collection(st, read=lambda s: note2)
            assert code2 == 0 and 'Turn 2 landed.' in text2

            # Recurring/standing/Conductor session with result_required=false refuses explicitly (never UNKNOWN)
            for flag in (False, 'false', 'FALSE'):
                standing = copy.deepcopy(st)
                standing['labels'] = {'kind': 'seat', 'standing_role': 'conductor', 'result_required': flag}
                code_s, msg_s = oc_agy.collection(standing, read=lambda s: (_ for _ in ()).throw(AssertionError('no read')))
                assert code_s == oc_backend.EXIT_ERROR
                assert 'result_required=false' in msg_s
        finally:
            await rig.finish()
    asyncio.run(scenario())


# --------------------------------------------------------------------------- C5


@pytest.mark.parametrize('transport', ['pipes', 'channels'])
def test_c5_bounded_close_guards_and_clean_exit(tmp_path, transport):
    """C5 (Q6): idle-guarded by default (SendBusy when busy), operator authority for force, clean close on both transports."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path, transport=transport)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']
            assert session.record['transport'] == transport

            # Start a held turn so the seat is busy mid-turn
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid, original='hold turn', submitted='hold turn')
            await until(lambda: (tmp_path / 'turn-gate.holding').exists())

            # Default only_if_idle=True refuses while mid-turn with SendBusy(own_turn) and keeps process alive!
            with pytest.raises(HostError) as busy_err:
                await rig.client.acall('antigravity', operation='close', execution_id=eid)
            assert str(busy_err.value).startswith('SendBusy: busy: own_turn: ')
            assert session.process.returncode is None
            assert session.record['owner'] == 'owned'

            # only_if_idle=False without an operator decider is refused
            with pytest.raises(HostError, match='operator decider'):
                await rig.client.acall('antigravity', operation='close', execution_id=eid, only_if_idle=False)
            assert session.process.returncode is None

            # Finish turn so seat is genuinely idle
            rig.turn_gate.touch()
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))

            # Bounded close now succeeds cleanly and leaves no ghost!
            res = await rig.client.acall('antigravity', operation='close', execution_id=eid, timeout=10.0)
            assert res['closed'] is True and res['timed_out'] is False
            assert res['card']['process']['state'] == 'absent'
            assert res['card']['process']['absence_proved'] is True
            assert res['close']['state'] == 'closed'
            assert res['close']['decider'] == {'kind': 'unknown', 'ref': None, 'attested': False}
            from session_card import phase as card_phase, socket_occupied as card_occupied
            assert card_phase(res['card']) == 'done'
            assert card_occupied(res['card']) is False
            assert session.sid not in rig.host.antigravity.sessions
            assert witness(session.record['pid']) != session.record['process_witness']

            # Idempotent second close reports closed=True with no second admission
            again = await rig.client.acall('antigravity', operation='close', execution_id=eid)
            assert again['closed'] is True and again['close']['state'] == 'closed'
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_c5_close_force_with_authority_timeout_and_unknown_owner(tmp_path):
    """C5: force close with operator authority closes a busy seat; timeout stays honest; unknown owner refused."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path, transport='channels')
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid, original='hold turn', submitted='hold turn')
            await until(lambda: (tmp_path / 'turn-gate.holding').exists())

            # Force close with explicit operator decider works cleanly on channels
            rig.turn_gate.touch()
            res = await rig.client.acall(
                'antigravity', operation='close', execution_id=eid, force=True,
                decider={'kind': 'dan', 'ref': 'operator test close', 'attested': False}, timeout=10.0)
            assert res['closed'] is True and res['card']['process']['state'] == 'absent'
            assert res['close']['decider'] == {'kind': 'dan', 'ref': 'operator test close', 'attested': False}

            # Unknown owner (no observer) is refused without force, never called gone!
            ghost_sid = str(uuid.uuid4())
            ghost_eid = 'agy-' + ghost_sid
            rig.host.store.agy_put('execution', ghost_sid, {
                'host_uuid': ghost_sid, 'execution_id': ghost_eid, 'generation': 1,
                'owner': 'unknown', 'durability': 'verified', 'state': 'observer gap',
                'run_dir': str(tmp_path / 'ghost'),
            })
            with pytest.raises(HostError, match='owner_uncertain'):
                await rig.client.acall('antigravity', operation='close', execution_id=ghost_eid)
            assert rig.host.store.agy_get('execution', ghost_sid)['owner'] == 'unknown'
        finally:
            await rig.finish()
    asyncio.run(scenario())

    # Bounded timeout when peer hangs session/close
    async def scenario_timeout():
        (tmp_path / 'hang').mkdir()
        rig = MultiTurnHarness(tmp_path / 'hang', transport='channels', hang_close=True)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']
            res = await rig.client.acall(
                'antigravity', operation='close', execution_id=eid, force=True,
                decider={'kind': 'dan', 'ref': 'timeout test', 'attested': False}, timeout=0.3)
            assert res['closed'] is False and res['timed_out'] is True
            assert res['close']['state'] == 'closing'
            assert res['close']['timed_out'] is True
        finally:
            await rig.finish()
    asyncio.run(scenario_timeout())


# --------------------------------------------------------------------------- C6 (CF-06)


def test_c6_adopted_mid_turn_step_gap_and_missing_post_hook_settles_exit_0(tmp_path, monkeypatch):
    """C6 / CF-06: reproduces adopted mid-turn seat with:
    (1) parallel GENERIC/INVALID out-of-order flush + failed Workflowy call without PostToolUse (b8a74c7a),
    (2) completed inline Workflowy call whose PostToolUse hook was lost during the restart blank,
    (3) true native step gap AFTER earlier proven deliveries (preserving intact-prefix proofs), and
    (4) oc_agy.wait keeping the doorbell alive while own_turn runs, then settling exit 0 once done.
    """
    store = Store(tmp_path / 'cf06-store')
    try:
        record = record_at(tmp_path)
        mid = str(uuid.uuid4())
        socket = '[ap:CF06OK]'
        boundary = oc_landing.result_boundary(record['execution_id'], socket, mid)
        record.update(
            state='ready', setup_complete=True, own_turn='running', active_response='rpc-cf06',
            pending_inputs=[mid], last_input_uuid=mid, fully_idle=None, wake_pending=None,
            final_response=None, tasks={'coverage': 'unknown', 'items': []},
            socket=socket, labels={'kind': 'seat', 'quick': True, 'result_boundary': json.dumps(boundary)},
            hook_coverage={'state': 'observed', 'counts': {
                'SessionStart': 1, 'PreToolUse': 3, 'PostToolUse': 2,
                'PreInvocation': 2, 'PostInvocation': 2, 'Stop': 0}},
            prompt_hook_baseline={'SessionStart': 0, 'PreToolUse': 0, 'PostToolUse': 0,
                                  'PreInvocation': 0, 'PostInvocation': 0, 'Stop': 0},
        )
        # Step 0..3: Turn 1 input + injected Workflowy read (proven delivered at step 3!)
        prefix = [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'job prompt'},
            {'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': 'retained pointer'},
        ]
        t_payload = source_at(tmp_path, record, prefix)
        transcript, delivery = Transcript(store, record), Delivery(store, record)
        source = transcript.observe(t_payload)
        delivery.retain(post(tmp_path, record, b'large required read before restart', step=1), 1)
        planned = delivery.prepare({'initialNumSteps': 2, 'invocationNum': 1}, 'batch-before-restart',
                                   continuity=source, watermark=1)
        delivery.emitted('batch-before-restart', sha(canonical(planned).encode()), 1)
        prefix += [
            {'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
             'content': planned['injectSteps'][0]['userMessage']},
            model_row(3),
        ]
        source_at(tmp_path, record, prefix)
        source = transcript.observe(t_payload)
        delivery.reconcile(transcript.rows(), source)
        assert delivery.results()[0]['state'] == 'delivered'

        # Simulate adoption mid-turn:
        # (a) Failed Workflowy schema-error call (step 5 GENERIC/INVALID flushed BEFORE step 4 GENERIC/ERROR, no PostToolUse!)
        store.agy_put('call', record['host_uuid'], {
            'tool_call_id': 'call_invalid_schema', 'tool_name': 'mcp_workflowy_node',
            'tool_args': {'params': {}}, 'native_status': 'failed', 'native_step_index': 5,
                    }, 'call_invalid_schema')
        # (b) Completed inline Workflowy call whose PostToolUse hook was lost in the warm-restart blank!
        store.agy_put('call', record['host_uuid'], {
            'tool_call_id': 'call_lost_post_hook', 'tool_name': 'mcp_workflowy_node',
            'tool_args': {'verb': 'read', 'params': {'node_handle': '[ap:NOTE]'}},
            'native_status': 'completed', 'native_step_index': 6,
                    }, 'call_lost_post_hook')

        # Commit receipt for the in-flight input
        store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mid, 'generation': 1, 'rpc_id': 'rpc-cf06',
            'original': 'job prompt', 'submitted': 'job prompt',
            'native_before_step': -1, 'accepted_at': 10, 'status': 'admitted',
            'consumed': False, 'responded': False, 'completed': False,
            'result_boundary': boundary,
        }, mid)

        from types import SimpleNamespace
        host_stub = SimpleNamespace(store=store, changed=asyncio.Event())
        runtime = Runtime(host_stub)
        session = Native(runtime, record, None, None)
        session.adopted = True
        session.last_hook_reference = t_payload
        runtime.sessions[record['host_uuid']] = session
        session.save()

        # First: missing_hooks fires mid-turn BEFORE step 6's consuming invocation lands -> records unresolved failure
        runtime.missing_hooks(session, 10)
        mid_turn_state = observe_then_read(runtime, session)
        assert mid_turn_state['phase'] == 'running'
        assert mid_turn_state['delivery_attention'] is True
        assert mid_turn_state['own_turn'] == 'running'

        # Wait must NOT exit 4 prematurely while own_turn is running (max_s > 0)!
        laps = []
        note = f"Task\n\n## Result\n{boundary['marker']}\nAdopted turn finished cleanly.\n"
        monkeypatch.setattr(oc_socket_wait, 'read_socket', lambda s: note)

        class LiveHost:
            def call(self, method, **params):
                assert method == 'antigravity'
                operation = params.pop('operation')
                if operation == 'changes':
                    # The current waiter holds card versions, not the removed sleep/poll loop.
                    # Advance the fixture at that public feed boundary without touching a live host.
                    now[0] += 1
                    advance(1)
                publish_cards(runtime)
                answer = agy_reads.answer(store.db, operation, **params)
                return {**answer, 'writer': {'tick_age_ms': 0}} if isinstance(answer, dict) else answer

        def advance(_):
            laps.append(1)
            if len(laps) == 1:
                # Parallel out-of-order batch (step 5 INVALID before step 4 ERROR) + step 6 inline result + step 7 model
                prefix.extend([
                    {'step_index': 5, 'status': 'INVALID', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': "invalid arguments: missing property 'verb'"},
                    {'step_index': 4, 'status': 'ERROR', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': 'sibling tool error'},
                    {'step_index': 6, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                     'content': 'Small inline Workflowy note read during restart blank.'},
                    model_row(7),
                ])
                source_at(tmp_path, record, prefix)
                # Observe & verify both deliveries before the later true step gap
                st_mid = observe_then_read(runtime, session)
                assert st_mid['context']['source']['ok'] is True, st_mid['context']['source']
                assert st_mid['context']['source']['last_step'] == 7
                assert st_mid['delivery']['required_incomplete'] is False
            elif len(laps) == 2:
                # Now inject a TRUE native step gap at step 9 (skipping step 8) AFTER both proven deliveries!
                prefix.append(model_row(9))
                source_at(tmp_path, record, prefix)
                # And finish the turn cleanly (Stop + prompt_response)
                record['hook_coverage']['counts']['Stop'] = 1
                record.update(own_turn='idle', fully_idle=True, wake_pending=False,
                              tasks={'coverage': 'complete', 'items': []})
                session.prompt_response('rpc-cf06', {'id': 'rpc-cf06', 'result': {'stopReason': 'end_turn'}}, 99)

        now = [0.0]
        def fake_clock():
            return now[0]
        out = []
        exit_code = oc_agy.wait(record['execution_id'], max_s=30, host=LiveHost(),
                                out=out.append, clock=fake_clock)
        # P2 §3.5 & §3.7 row 7: the injected step gap sets source.prefix_ok=False -> unknown phase (blocking),
        # so wait polls to max_s and exits 5, while earlier proven deliveries inside intact prefix [0..7] stay intact.
        assert exit_code == 5, '\n'.join(out)
        assert len(laps) == 30
        final_state = settled_state(runtime, record['execution_id'])
        assert final_state['phase'] == 'unknown'
        # Earlier proven deliveries inside intact prefix [0..7] were NOT discarded to unknown!
        assert final_state['delivery']['required_incomplete'] is False
        assert final_state['delivery']['complete'] is True
        # While context honestly reports the later suffix step gap
        assert final_state['context']['source']['continuity_lost'] is True
        assert final_state['context']['source']['committed_prefix_intact'] is True
        assert final_state['context']['source']['committed_last_step'] == 7
        assert final_state['context']['ok'] is False
    finally:
        store.db.close()


def test_c6_honesty_guards_truncated_unhooked_and_post_gap_results_stay_attention(tmp_path):
    """C6 negative guard: never turn a truncated unhooked read or unproved post-gap read into exit 0."""
    store = Store(tmp_path / 'cf06-honest')
    try:
        record = record_at(tmp_path)
        mid = str(uuid.uuid4())
        socket = '[ap:CF06BAD]'
        boundary = oc_landing.result_boundary(record['execution_id'], socket, mid)
        record.update(
            state='ready', setup_complete=True, own_turn='idle', active_response=None,
            pending_inputs=[], last_input_uuid=mid, fully_idle=True, wake_pending=False,
            final_response={'stopReason': 'end_turn'},
            tasks={'coverage': 'complete', 'items': []}, socket=socket,
            labels={'kind': 'seat', 'quick': True, 'result_boundary': json.dumps(boundary)},
            hook_coverage={'state': 'observed', 'counts': {'SessionStart': 1, 'Stop': 1}},
        )
        root = tmp_path / 'native' / record['native_session_id']
        out_file = root / '.system_generated' / 'steps' / '1' / 'output.txt'
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_bytes(b'large body never injected')
        banner = (
            f"The tool's output was truncated due to being too long. You can find the full output "
            f"in a file at {out_file.as_uri()}.\n\nHere is a preview with the middle of the output truncated:\npreview"
        )
        t_payload = source_at(tmp_path, record, [
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'content': 'job'},
            {'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL', 'content': banner},
            model_row(2),
        ])
        from types import SimpleNamespace
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event()))
        session = Native(runtime, record, None, None)
        session.last_hook_reference = t_payload
        runtime.sessions[record['host_uuid']] = session
        session.transcript.observe(t_payload)

        # Truncated Workflowy call whose PostToolUse hook was lost MUST remain incomplete/attention!
        store.agy_put('call', record['host_uuid'], {
            'tool_call_id': 'call_truncated_lost', 'tool_name': 'mcp_workflowy_node',
            'tool_args': {'verb': 'read', 'params': {'node_handle': '[ap:BIG]'}},
            'native_status': 'completed', 'native_step_index': 4,
        }, 'call_truncated_lost')
        runtime.missing_hooks(session, 5)
        st = observe_then_read(runtime, session)
        assert st['phase'] == 'attention'
        assert st['delivery']['required_incomplete'] is True

        class FixedHost:
            def call(self, method, **params):
                assert method == 'antigravity'
                answer = agy_reads.answer(store.db, params.pop('operation'), **params)
                return {**answer, 'writer': {'tick_age_ms': 0}} if isinstance(answer, dict) else answer

        assert oc_agy.wait(record['execution_id'], max_s=5, host=FixedHost(), out=lambda _: None) == oc_backend.EXIT_ATTENTION
    finally:
        store.db.close()


def test_reconcile_receipts_typed_ids_and_payload_texts_beat_wrapper_drift(tmp_path):
    """Typed receipt ids, echo cursors, and payload_texts reconcile receipts without <USER_REQUEST> wrapper text."""
    store = Store(tmp_path / 'reconcile-typed')
    try:
        record = record_at(tmp_path)
        mid1, mid2, mid3 = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
        payload = source_at(tmp_path, record, [
            # Step 0: typed message_uuid with completely reworded wrapper text
            {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'message_uuid': mid1, 'content': '<REWORDED_WRAPPER>\nwake\n</REWORDED_WRAPPER>'},
            # Step 1: identical text in same window, distinct typed rpc_id -> must not collide with mid1!
            {'step_index': 1, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'rpc_id': 'rpc-2', 'content': '<REWORDED_WRAPPER>\nwake\n</REWORDED_WRAPPER>'},
            model_row(2),
            # Step 3: typed payload_texts (no typed receipt id) with reworded content wrapper
            {'step_index': 3, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
             'payload_texts': ['unwrapped payload'], 'content': '<OTHER_WRAPPER>ignored</OTHER_WRAPPER>'},
            model_row(4),
        ])
        from types import SimpleNamespace
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event()))
        native = Native(runtime, record, None, None)
        assert native.transcript.observe(payload)['ok']

        for mid, rpc_id, submitted, before, accepted in (
            (mid1, 'rpc-1', 'wake', -1, 10),
            (mid2, 'rpc-2', 'wake', -1, 20),
            (mid3, 'rpc-3', 'unwrapped payload', 2, 30),
        ):
            store.agy_put('receipt', record['host_uuid'], {
                'message_uuid': mid, 'generation': 1, 'rpc_id': rpc_id,
                'submitted': submitted, 'original': submitted,
                'native_before_step': before, 'accepted_at': accepted,
                'status': 'admitted', 'consumed': False, 'responded': False, 'completed': False,
            }, mid)

        native.reconcile_receipts()
        r1 = store.agy_get('receipt', record['host_uuid'], mid1)
        r2 = store.agy_get('receipt', record['host_uuid'], mid2)
        r3 = store.agy_get('receipt', record['host_uuid'], mid3)
        assert r1['consumed'] is True and r1['consumption_step'] == 0 and not r1.get('consumption_unknown')
        assert r2['consumed'] is True and r2['consumption_step'] == 1 and not r2.get('consumption_unknown')
        assert r3['consumed'] is True and r3['consumption_step'] == 3 and not r3.get('consumption_unknown')

        # An unrelated receipt with identical text does NOT match rows already tagged with other receipt ids.
        mid4 = str(uuid.uuid4())
        store.agy_put('receipt', record['host_uuid'], {
            'message_uuid': mid4, 'generation': 1, 'rpc_id': 'rpc-4',
            'submitted': 'wake', 'original': 'wake',
            'native_before_step': -1, 'accepted_at': 40,
            'status': 'accepted', 'consumed': False, 'responded': False, 'completed': False,
        }, mid4)
        native.reconcile_receipts()
        r4 = store.agy_get('receipt', record['host_uuid'], mid4)
        assert r4['consumed'] is False and not r4.get('consumption_unknown')

        # missing_hooks with failed status and empty rawOutput marks typed error without fabricating 'failed'.
        store.agy_put('call', record['host_uuid'], {
            'tool_call_id': 'call_empty_fail', 'tool_name': 'mcp_workflowy_node',
            'tool_args': {'verb': 'read', 'params': {}}, 'native_status': 'failed',
                    }, 'call_empty_fail')
        runtime.missing_hooks(native, 50)
        res = next(r for r in native.delivery.results() if r['tool_call_id'] == 'call_empty_fail')
        assert res['original_error'] == {'state': 'error', 'native_error': None}
        assert res['required'] is False
    finally:
        store.db.close()


def test_pre_tool_overwrite_fact_passes_typed_arguments_modified_to_post_hook(tmp_path):
    """When PreToolUse overwrites args, PostToolUse recognizes a reworded leading notice via host-recorded fact."""
    async def scenario():
        rig = MultiTurnHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            session.capability = {'protocol': 1, 'instance_id': 'fixture daemon'}
            bound = {'execution_id': session.record['execution_id'], 'generation': 1, 'binding': session.binding}
            native = session.record['native_session_id']
            pre_raw = json.dumps({
                'hookEventName': 'PreToolUse', 'conversationId': native, 'stepIdx': 2,
                'toolCall': {'id': 'call-overwritten', 'name': 'mcp_workflowy_node',
                             'args': {'verb': 'read', 'params': {'node_handle': '[ap:TEST]'}}},
            })
            pre_resp = await rig.client.acall('antigravity', operation='_hook', **bound,
                                              raw=pre_raw, instance_id='pre-overwrite')
            assert 'overwrite' in json.loads(pre_resp['response_text'])
            call_row = rig.host.store.agy_get('call', session.sid, 'call-overwritten')
            assert call_row['pre_hook_overwrote_args'] is True

            base_post = post(tmp_path, session.record, b'overwritten body', call='call-overwritten', step=2)
            base_post['result'] = 'Hook updated payload before execution.\n\n' + base_post['result']
            post_resp = await rig.client.acall('antigravity', operation='_hook', **bound,
                                               raw=json.dumps(base_post), instance_id='post-overwrite')
            assert 'retained, not yet delivered' in json.loads(post_resp['response_text'])['overwriteResult']
        finally:
            await rig.finish()
    asyncio.run(scenario())
