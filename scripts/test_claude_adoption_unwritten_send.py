"""Item 108 (clarifications 106 and 108 in [ap:BQKQDF]; line F leg 5 [ap:4TPQTC]): a Send acknowledged and durable but
not yet written to the CLI's stdin when the host died is never left ``accepted`` on the adopted, live session, and it is
never sent: adoption sends no user input. Each input queued for the writer (it has an intent) and never journaled as
written may have reached the CLI, so it becomes ``uncertain``, unless its echo already shows it arrived. Only one whose
admission never journaled its intent, never queued, provably never reached the CLI and becomes ``withheld``. Nothing is
inferred from the inputs' order (fix zeta leg 5: a storage release or a late echo can re-label an earlier one). None is
delivered twice. One that reached the CLI before the kill is not delivered again: its echo and result complete it. A
session whose CLI died with the host keeps its existing rule (its pending inputs become ``uncertain`` through its exit),
and an ordinary warm restart writes no receipt. Real scratch host processes (test_claude_adoption's Scratch and
stand-in) are killed with SIGKILL at the write, then a second host adopts the live stand-in, in both sync modes."""
import asyncio
import hashlib
import json
from pathlib import Path
import signal
import uuid

import pytest

from claude_headless import syncer
from claude_headless.store import Store
from test_claude_adoption import Scratch, caught_up, kill_child, serving, users
from test_claude_headless_host import until

NEVER = 'Fixture: never written'
WRITTEN = 'Fixture: written, then the host died'


@pytest.fixture(params=['inline', 'group'])
def sync_mode(request, monkeypatch):
    """Both hosts of a test in one sync mode: the scratch host process by its environment, the adopting host in this
    process by the start override."""
    monkeypatch.setenv('CLAUDE_HOST_SYNC', request.param)
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


def stored(scratch, sid):
    """The session's receipts as the store holds them while no host runs."""
    store = Store(scratch.root)
    try:
        return {receipt['message_uuid']: receipt for receipt in store.receipts(sid)}
    finally:
        store.db.close()


def delivered(row, mid):
    """How many times the stand-in received this message UUID on its stdin."""
    return len([frame for frame in users(row) if frame.get('uuid') == mid])


def acknowledged(scratch, row, text, method='send'):
    """A Send or steer the host acknowledged to its caller (the receipt came back, accepted and durable)."""
    mid = str(uuid.uuid4())
    receipt = scratch.client.call(method, execution_id=row['execution_id'], generation=row['generation'], mid=mid,
                                  submitted=text, original=text)
    assert (receipt['message_uuid'], receipt['status'], receipt['durable']) == (mid, 'accepted', True)
    return mid


def admit(store, record, text, mid, *, steer=False, intent=True, pending=True, **fields):
    """What a Send's admission commits, as a host killed before its writer reached the input leaves it: the accepted
    receipt, the session's pending set and (unless ``intent`` is False: an inline admission killed between its
    commits) the stdin intent with its bytes. ``pending`` False is an inline admission killed even earlier, between
    its receipt's commit and the session's pending update. ``fields`` overrides the receipt: an input the writer or
    the CLI had already moved on."""
    sid, generation = record['native_uuid'], record['generation']
    receipt = {'execution_id': record['execution_id'], 'generation': generation, 'message_uuid': mid,
               'original': text, 'submitted': text, 'original_sha256': hashlib.sha256(text.encode()).hexdigest(),
               'submitted_sha256': hashlib.sha256(text.encode()).hexdigest(), 'status': 'accepted', 'durable': True,
               'written': False, 'acknowledged': False, 'started': False, 'completed': False, 'results': []}
    if steer:
        receipt.update(kind='steer', turn_open_at_send=True, queued=False, delivered=False)
    if intent:
        data = (json.dumps({'type': 'user', 'uuid': mid, 'session_id': sid, 'parent_tool_use_id': None,
                            'message': {'role': 'user', 'content': text}}, ensure_ascii=False) + '\n').encode()
        offset = store.append_bytes(sid, generation, 'stdin', data)
        receipt['intent_cursor'] = store.event(sid, generation, 'stdin_intent', {'intent_kind': 'user', 'message_uuid': mid},
                                               stream='stdin', offset=offset, length=len(data))
    receipt.update(fields)
    store.put('receipts', sid, receipt, mid)
    if pending:
        record['pending_message_uuids'] = sorted({*(record.get('pending_message_uuids') or []), mid})
        store.put('sessions', sid, record)
    return receipt


def test_a_send_acknowledged_then_killed_before_its_write_is_uncertain_and_never_sent(tmp_path, sync_mode):
    """The gap itself (line F's control: 10 of 50 acknowledged Sends): the caller holds "accepted" and nothing reached
    the CLI. Nothing the host keeps proves it unwritten (a kill can fall between a write and its evidence), so, queued
    and never journaled as written, it is uncertain: pending for release_input, never sent."""
    with Scratch(tmp_path, kill_on=NEVER) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        mid = acknowledged(scratch, row, NEVER + ': a Send')
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # at its writer's write: nothing reached the FIFO
        left = stored(scratch, sid)[mid]
        assert (left['status'], left['written']) == ('accepted', False)  # as line F found it
        scratch.kill_on = None

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                assert host.warm['adopted'] == [row['execution_id']]
                assert host.store.get('receipts', sid, mid)['status'] == 'uncertain'  # resolved by the adoption itself
                await caught_up(host, session)
                receipt = host.store.get('receipts', sid, mid)
                assert receipt['status'] == 'uncertain' and not receipt.get('withheld') and receipt['written'] is False
                assert mid in session.pending  # it waits for release_input, as before
                assert delivered(row, mid) == 0  # never sent
        asyncio.run(scenario())


def test_a_send_that_reached_the_cli_before_the_kill_completes_and_is_never_sent_again(tmp_path, sync_mode, monkeypatch):
    """Killed between its write and its stdin_written evidence: the stand-in has it, and echoes and answers it with no
    host reading. Adoption cannot tell it from the gap, so it is uncertain at first; the suffix's echo and result then
    complete it, and the new host never writes it."""
    monkeypatch.setenv('FIXTURE_KILL_AFTER_WRITE', WRITTEN)
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        mid = acknowledged(scratch, row, WRITTEN)
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # right after its writer's write
        answered = f'"user_message_uuids": ["{mid}"]'.encode()
        scratch.wait(lambda: answered in Path(row['run_dir'], 'stdout.bin').read_bytes())  # the stand-in's result
        left = stored(scratch, sid)[mid]
        assert (left['status'], left['written']) == ('accepted', False)
        monkeypatch.delenv('FIXTURE_KILL_AFTER_WRITE')

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await until(lambda: (host.store.get('receipts', sid, mid) or {}).get('completed'))
                await caught_up(host, session)
                receipt = host.store.get('receipts', sid, mid)
                assert receipt['status'] == 'completed' and receipt['acknowledged'] and not receipt.get('withheld')
                assert mid not in session.pending
                assert delivered(row, mid) == 1  # once, before the kill; never again
        asyncio.run(scenario())


def test_a_steer_acknowledged_then_killed_before_its_write_is_uncertain_and_never_sent(tmp_path, sync_mode):
    """A steer into a running turn, acknowledged, the host killed at its write: the same rule as a Send. The turn's own
    Send, written before the kill, is not an unwritten input and is left as it was."""
    with Scratch(tmp_path, kill_on=NEVER) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        turn = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        mid = acknowledged(scratch, row, NEVER + ': a steer', method='steer')
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL
        left = stored(scratch, sid)
        assert (left[mid]['kind'], left[mid]['status'], left[mid]['written']) == ('steer', 'accepted', False)
        assert left[turn]['written'] is True

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                steer = host.store.get('receipts', sid, mid)
                assert steer['status'] == 'uncertain' and not steer['delivered'] and steer['written'] is False
                kept = host.store.get('receipts', sid, turn)
                assert (kept['status'], kept['written']) == (left[turn]['status'], True)
                assert delivered(row, mid) == 0 and delivered(row, turn) == 1
        asyncio.run(scenario())


@pytest.mark.parametrize('first', ['accepted', 'arrived'])
def test_several_unwritten_inputs_each_queued_one_is_uncertain_and_only_the_never_queued_one_withheld(
        tmp_path, sync_mode, first):
    """Several inputs on one session when the host died (a Send and steers behind it, as a busy loop leaves them). Each
    one queued may have reached the CLI, whatever its place in the writer's order: that order proves nothing once a
    storage release or a late echo has re-labelled an earlier input (fix zeta leg 5; Audit 3 checks 9 and 10). So each
    becomes uncertain, or is left as it is when its echo already arrived, and one the writer already resolved (its
    stdin_uncertain) is passed over. Only the one whose admission never journaled its intent, never queued, is withheld.
    None is sent. release_input frees them all at once, and the next Send is delivered once."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        sid = row['native_uuid']
        passed, head, second, third, never = (str(uuid.UUID(digit * 32)) for digit in 'fe951')
        store = Store(scratch.root)
        try:
            record = store.get('sessions', sid)
            uncertain = admit(store, record, 'Fixture: its write broke the pipe', passed, status='uncertain')
            store.event(sid, record['generation'], 'stdin_uncertain', {'intent_cursor': uncertain['intent_cursor'],
                        'intent_kind': 'user', 'message_uuid': passed})
            arrived = ({'status': 'acknowledged', 'acknowledged': True} if first == 'arrived' else {})
            admit(store, record, 'Fixture: the head of the queue', head, **arrived)
            admit(store, record, 'Fixture: a steer behind it', second, steer=True)
            admit(store, record, 'Fixture: another steer', third, steer=True)
            admit(store, record, 'Fixture: killed mid-admission', never, intent=False)
        finally:
            store.db.close()
        expected = {passed: 'uncertain', head: 'uncertain' if first == 'accepted' else 'acknowledged',
                    second: 'uncertain', third: 'uncertain', never: 'withheld'}  # leg 5: queued, so maybe arrived

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]

                def states():
                    return {mid: host.store.get('receipts', sid, mid)['status'] for mid in expected}
                assert states() == expected
                assert [bool(host.store.get('receipts', sid, mid).get('withheld')) for mid in expected] == [
                    False, False, False, False, True]
                await caught_up(host, session)
                assert states() == expected
                assert not [frame for frame in users(row) if frame.get('uuid') in expected]  # none sent
                assert set(expected) <= session.pending
                released = host.supervisor.release_input(sid, 'Fixture: inspected after the host crash')
                assert sorted(released['released']) == sorted(expected) and not released['held']
                assert released['message_replayed'] is False and not session.pending
                assert [host.store.get('receipts', sid, mid)['status'] for mid in expected] == [
                    'uncertain', 'uncertain', 'uncertain', 'uncertain', 'withheld']
                mid = str(uuid.uuid4())
                await session.send(mid, 'Fixture: after the release', 'Fixture: after the release')
                await until(lambda: (host.store.get('receipts', sid, mid) or {}).get('completed'))
                assert delivered(row, mid) == 1
                assert not [frame for frame in users(row) if frame.get('uuid') in expected]
        asyncio.run(scenario())


def test_a_session_whose_cli_died_with_the_host_keeps_its_rule_uncertain_through_its_exit(tmp_path, sync_mode):
    """The neighbour that already worked: the CLI died with the host, so the dead generation is drained through the
    normal exit path, which makes every pending input uncertain. A Manager gets no automatic continue, so the receipt
    is all there is to read."""
    with Scratch(tmp_path, kill_on=NEVER) as scratch:
        scratch.start()
        row = scratch.launch(role='Manager')
        sid = row['native_uuid']
        mid = acknowledged(scratch, row, NEVER + ': its CLI dies too')
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL
        kill_child(scratch, row)

        async def scenario():
            async with serving(scratch) as host:
                assert host.warm['ended'] == [row['execution_id']]
                await until(lambda: host.store.get('receipts', sid, mid)['status'] == 'uncertain'
                            and host.store.get('sessions', sid)['owner'] == 'gone')
                receipt = host.store.get('receipts', sid, mid)
                assert not receipt.get('withheld') and receipt['written'] is False
                assert delivered(row, mid) == 0
        asyncio.run(scenario())


def test_a_dead_cli_leaves_no_input_accepted_its_pending_one_uncertain_and_a_half_admitted_one_withheld(
        tmp_path, sync_mode):
    """Leg 2 item 4 (leg 1's Proposal 3): the CLI died with the host. Its pending input becomes uncertain through the
    exit path, as before. An inline Send killed between its receipt's commit and the session's pending update is in no
    pending set, so that path never reached it and it stayed accepted. It was never queued, so it is withheld. Nothing
    is sent."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch(role='Manager')   # a Manager gets no automatic continue: the receipts are all there is
        scratch.stop_host()
        kill_child(scratch, row)
        sid = row['native_uuid']
        queued, half = (str(uuid.UUID(digit * 32)) for digit in '71')
        store = Store(scratch.root)
        try:
            record = store.get('sessions', sid)
            admit(store, record, 'Fixture: queued when the host and its CLI died', queued)
            admit(store, record, 'Fixture: killed before its pending update', half, intent=False, pending=False)
        finally:
            store.db.close()
        left = stored(scratch, sid)
        assert [left[mid]['status'] for mid in (queued, half)] == ['accepted', 'accepted']

        async def scenario():
            async with serving(scratch) as host:
                assert host.warm['ended'] == [row['execution_id']]
                await until(lambda: host.store.get('sessions', sid)['owner'] == 'gone'
                            and host.store.get('receipts', sid, queued)['status'] == 'uncertain')
                assert host.store.get('receipts', sid, half)['status'] == 'withheld'
                assert host.store.get('receipts', sid, half).get('withheld') is True
                assert not host.store.get('receipts', sid, queued).get('withheld')
                assert not [frame for frame in users(row) if frame.get('uuid') in (queued, half)]
        asyncio.run(scenario())


def test_an_ordinary_warm_restart_writes_no_receipt_and_the_next_send_is_delivered_once(tmp_path, sync_mode):
    """The success path: nothing unwritten at the kill, so the adoption leaves every receipt exactly as it was, and the
    session carries on."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        done = scratch.send(row, 'Fixture: answered before the restart')
        scratch.wait(lambda: scratch.client.call('receipt', execution_id=row['execution_id'], message_uuid=done)
                     .get('completed'))
        scratch.stop_host()
        before = stored(scratch, sid)
        assert list(before) == [done]

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                assert {mid: host.store.get('receipts', sid, mid) for mid in before} == before
                await caught_up(host, session)
                assert {mid: host.store.get('receipts', sid, mid) for mid in before} == before
                mid = str(uuid.uuid4())
                await session.send(mid, 'Fixture: after the restart', 'Fixture: after the restart')
                await until(lambda: (host.store.get('receipts', sid, mid) or {}).get('completed'))
                assert delivered(row, mid) == 1 and delivered(row, done) == 1
        asyncio.run(scenario())
