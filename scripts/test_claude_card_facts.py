"""P2 rev 2.4 B1: the writer records outcomes once and maps attention facts without holding a process."""
import asyncio
import copy
import uuid

import pytest

from claude_headless.card_writer import claude_card
from session_card import may_close, may_send, settled
from test_card_writer import BASE, MID
from test_claude_headless_supervision import cleanup, frame, held, setup


def build(**facts):
    return claude_card({**copy.deepcopy(BASE), **facts}, live=(1, 1.0, 0, None))


@pytest.mark.parametrize('outcome', ['succeeded', 'failed', 'interrupted'])
def test_the_card_reads_the_recorded_outcome(outcome):
    result = build(last_outcome={'input': MID, 'outcome': outcome, 'at': 1})
    assert result['episode']['outcome'] == outcome


def test_an_old_or_different_input_outcome_is_unknown():
    assert build()['episode']['outcome'] == 'unknown'
    assert build(last_outcome={'input': 'another input', 'outcome': 'failed', 'at': 1})['episode']['outcome'] == 'unknown'


@pytest.mark.parametrize('facts,code', [
    ({'quota_halt': {'generation': BASE['generation']}}, 'quota_halt'),
    ({'state': 'launch_blocked'}, 'launch_blocked'),
    ({'state': 'launch_failed'}, 'launch_failed'),
    ({'settings_mismatch': True, 'last_input_uuid': None}, 'settings_mismatch'),
    ({'pending_escalations': ['fixture escalation']}, 'escalations_pending'),
    ({'recovery_attempt_failed': True}, 'recovery_failed'),
    ({'input_undelivered': [MID]}, 'input_undelivered'),
])
def test_record_only_attention_is_a_fault_and_not_a_new_hold(facts, code):
    result = build(**facts)
    assert code in {fault['code'] for fault in result['faults']}
    without = {**result, 'faults': []}
    assert settled(result) == settled(without)
    assert may_close(result, mode='operator') == may_close(without, mode='operator')


def test_attention_facts_are_scoped_to_the_generation_and_input():
    result = build(quota_halt={'generation': BASE['generation'] - 1}, settings_mismatch=True)
    assert not {'quota_halt', 'settings_mismatch'} & {fault['code'] for fault in result['faults']}


@pytest.mark.parametrize('state', ['launch_blocked', 'launch_failed'])
def test_a_failed_launch_refuses_send_but_stays_operator_closable(state):
    # Use an operator-closable record: a failed initialize need not require a native state level.
    result = build(state=state, native_state_required=False)
    assert result['process']['ready'] is True
    assert may_send(result)['code'] == 'not_ready'
    assert may_close(result, mode='operator')['ok']


@pytest.mark.parametrize('outcome', ['succeeded', 'failed', 'interrupted'])
def test_primary_receipt_completion_records_the_outcome_in_the_same_batch(tmp_path, outcome):
    async def run():
        host, session, _clock = await setup(tmp_path)
        try:
            mid = await held(session)
            if outcome == 'interrupted':
                session.update(interrupt_authorized=True)
            event = {'type': 'result', 'uuid': str(uuid.uuid4()), 'result_index': 0,
                     'user_message_uuid': mid, 'subtype': 'success',
                     'is_error': outcome != 'succeeded', 'result': 'Fixture result.'}
            if outcome == 'interrupted':
                event['terminal_reason'] = 'interrupted'
            writes, original = [], host.store.put

            def put(kind, sid, body, key=''):
                if sid == session.sid and kind in ('receipts', 'sessions'):
                    writes.append((kind, host.store.depth, copy.deepcopy(body)))
                return original(kind, sid, body, key)

            host.store.put = put
            frame(session, event)
            assert host.store.get('receipts', session.sid, mid)['completed']
            assert session.record['last_outcome']['input'] == mid
            assert session.record['last_outcome']['outcome'] == outcome
            assert session.record['last_outcome']['at'] > 0
            completed = [row for row in writes if row[0] == 'receipts' and row[2].get('completed')]
            stored = [row for row in writes if row[0] == 'sessions' and row[2].get('last_outcome')]
            assert completed and stored and all(row[1] > 0 for row in [*completed, *stored])
            assert host.store.get('sessions', session.sid)['last_outcome'] == session.record['last_outcome']
            saved = copy.deepcopy(session.record['last_outcome'])
            frame(session, event)
            assert session.record['last_outcome'] == saved  # A duplicate is not a later outcome.
        finally:
            await cleanup(host)
    asyncio.run(run())


def test_the_writer_publishes_stuck_input_facts_and_clears_them_when_work_resumes(tmp_path):
    async def run():
        host, session, _clock = await setup(tmp_path)
        try:
            mid = await held(session)
            receipt = host.store.get('receipts', session.sid, mid)
            receipt.update(status='uncertain', completed=False)
            host.store.put('receipts', session.sid, receipt, mid)
            session.update(native_session_state='idle')
            assert session.record['input_undelivered'] == [mid]
            result = claude_card(session.record, live=(1, None, 0, None))
            assert 'input_undelivered' in {fault['code'] for fault in result['faults']}
            session.update(native_session_state='running')
            assert session.record['input_undelivered'] == []
        finally:
            await cleanup(host)
    asyncio.run(run())
