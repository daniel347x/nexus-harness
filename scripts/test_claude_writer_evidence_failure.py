"""Fix zeta legs 4 and 5 (Audit 3 checks 9 and 10, F1; WorkOrders [ap:7QPH7V] and [ap:N3C6H2]): ``withheld`` is proof of
non-delivery, never an inference.

A storage failure in a write's evidence lets the writer go on past an input the CLI may already have: the steer's bytes
reach the CLI, the disk write recording its ``stdin_written`` fails, the writer survives the failure (P1), and once
storage is released through the real ``clear_infrastructure_error`` verb the same writer writes the next input. The
release marks the unrecorded one ``uncertain`` before the writer writes again (leg 4). A later steer then reaches the
CLI and the host is killed before its evidence commits. Item 108's first rule inferred, from the order of the unwritten
inputs, that only the first could have reached the CLI; the release (check 9) and then the earlier steer's own late
echo (check 10) each broke that order and made the later steer read withheld, "nothing reached the agent; send it
again", for a steer the CLI already had. So adoption no longer infers anything from the order (leg 5): each input
queued and never journaled as written is ``uncertain`` unless its arrival is already known, and only one never queued
is ``withheld``. Both steers stay uncertain until native evidence resolves them, and a late exact echo and result
complete the later one with no replay, each UUID on the CLI's stdin once. The release's own edges (its mark failing, a
failure in ``stdin_uncertain``'s own evidence, a host killed before any release) keep the same truth, and so does an
inline admission whose last receipt put, the one carrying its intent cursor, fails after the input was queued (check
11): its journaled ``stdin_intent``, not the receipt's copy of the cursor, says it was queued (leg 6). Real scratch host
processes (test_claude_adoption's Scratch and stand-in), killed with SIGKILL, in both sync modes; the stand-in holds
back both steers' echoes, as a running turn can until the model takes them. These are the auditors' reproducers, kept
as maintained tests."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys
import uuid

import pytest

import test_claude_adoption
from claude_headless.client import HostError
from claude_headless.store import Store, private_file
from test_claude_adoption import Scratch, caught_up, emit, line, result_frame, rows_of, serving
from test_claude_adoption_unwritten_send import acknowledged, delivered, stored, sync_mode  # noqa: F401 (a fixture)
from test_claude_headless_host import until

A = 'hold Fixture A: its bytes reach the CLI, then the disk write recording them fails'
B = 'hold Fixture B: the host is killed right after this write'
RELEASE = 'Fixture: the disk works again.'
GATED = 'Fixture: a release already waiting at the host when the admission begins.'


def running_turn(scratch, role='Manager'):
    """A launched session (a Manager gets no automatic continue: the receipts are all there is) with a turn held open,
    so steers go into it: its row and the turn's own Send."""
    row = scratch.launch(role=role)
    turn = scratch.send(row, 'hold the turn open')
    scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
    return row, turn


def unrecorded_steer(scratch, row):
    """Steer A, acknowledged; its evidence fails in the scratch host (evidence_host): its session is storage-failed."""
    mid = acknowledged(scratch, row, A, method='steer')
    scratch.wait(lambda: scratch.state(row).get('infrastructure_error') == 'OperationalError')
    return mid


def echo(mid, text):
    """A steer's exact native echo, as a running turn delivers it."""
    return line({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': {'role': 'user', 'content': text}})


def test_a_write_whose_evidence_failed_then_a_storage_release_never_makes_a_later_input_withheld(
        tmp_path, sync_mode, monkeypatch):
    """Check 9's case. Steer A reaches the CLI and its stdin_written fails; storage is released and the writer goes on;
    steer B reaches the CLI and the host is killed before its stdin_written. Before leg 4 the release left A accepted,
    and the successor's order rule put A first and called B withheld: "nothing reached the agent; send it again", for a
    steer the CLI already had. Now the release resolves A as uncertain (it may have reached the CLI; the release
    withholds only what the writer never wrote), and B, queued and never journaled as written, is uncertain too, still
    held while its turn runs; its late echo and result complete it."""
    monkeypatch.setenv('FIXTURE_KILL_AFTER_WRITE', B)
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs evidence_host
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row = scratch.launch(role='Manager')  # a Manager gets no automatic continue: the receipts are all there is
        sid, eid = row['native_uuid'], row['execution_id']
        turn = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        a = acknowledged(scratch, row, A, method='steer')
        scratch.wait(lambda: scratch.state(row).get('infrastructure_error') == 'OperationalError')  # its evidence failed
        scratch.wait(lambda: delivered(row, a) == 1)  # but its bytes reached the CLI
        assert client.call('receipt', execution_id=eid, message_uuid=a)['written'] is False
        client.call('clear_infrastructure_error', execution_id=eid, disposition=RELEASE)  # the real release
        scratch.wait(lambda: scratch.state(row)['state'] == 'ready')
        released = client.call('receipt', execution_id=eid, message_uuid=a)
        b = acknowledged(scratch, row, B, method='steer')  # the same writer admits and writes the next input
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # right after B's write, before its stdin_written
        scratch.wait(lambda: delivered(row, b) == 1)
        left = stored(scratch, sid)
        monkeypatch.delenv('FIXTURE_KILL_AFTER_WRITE')

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                after = {mid: host.store.get('receipts', sid, mid) for mid in (a, b)}
                assert not [mid for mid in (a, b) if after[mid].get('withheld') or after[mid]['status'] == 'withheld'], (
                    'both reached the CLI once: neither may be called withheld, nor safe to send again')
                assert [(after[mid]['status'], after[mid]['written']) for mid in (a, b)] == [('uncertain', False)] * 2
                assert {a, b} <= session.pending  # pending membership unchanged: release_input as before
                assert host.input_hold(sid, after[b])  # its turn still runs, so it may still be answered: held
                # The release resolved A before the writer wrote B, so the store already said so before the kill.
                assert (released['status'], bool(released.get('withheld')), released['written']) == (
                    'uncertain', False, False)
                assert [(left[mid]['status'], left[mid]['written']) for mid in (a, b)] == [
                    ('uncertain', False), ('accepted', False)]
                assert left[turn]['written'] is True
                cleared, = [json.loads(event['detail']) for event in rows_of(host, sid, 'infrastructure_error_cleared')]
                assert cleared['withheld_message_uuids'] == []  # A was written, never withheld
                emit(row, line({'type': 'user', 'uuid': b, 'isReplay': True, 'message': {'role': 'user', 'content': B}})
                     + line(result_frame(b)))  # the native echo and result a running turn delayed
                await until(lambda: host.store.get('receipts', sid, b).get('completed'))
                done = host.store.get('receipts', sid, b)
                assert done['status'] == 'completed' and done['acknowledged'] and not done.get('withheld')
                assert host.store.get('receipts', sid, a)['status'] == 'uncertain'  # no evidence for A yet: as it was
                assert delivered(row, a) == delivered(row, b) == delivered(row, turn) == 1  # no replay, no duplicate
        asyncio.run(scenario())


def test_an_exact_echo_after_the_release_keeps_its_arrival_and_never_makes_a_later_input_withheld(
        tmp_path, sync_mode, monkeypatch):
    """Check 10's case (WorkOrder [ap:N3C6H2]'s required proof). After the release marks A uncertain, A's exact delayed
    echo arrives before its result, as a running turn takes a steer: A reads delivered, still unwritten and unfinished.
    The same writer then writes B, and the host is killed before B's stdin_written. Under the order rule A's echo put it
    back first among the unwritten inputs, so the successor called B withheld. Now nothing is inferred from the order:
    A keeps its native arrival facts, and B, queued and never journaled as written, is uncertain, still held while its
    turn runs; pending is as the dead host left it. B's own exact echo and result complete it with no withheld flag,
    and the turn's Send, A and B each reached the CLI's stdin once."""
    monkeypatch.setenv('FIXTURE_KILL_AFTER_WRITE', B)
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs evidence_host
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row, turn = running_turn(scratch)
        sid, eid = row['native_uuid'], row['execution_id']
        a = unrecorded_steer(scratch, row)
        scratch.wait(lambda: delivered(row, a) == 1)
        client.call('clear_infrastructure_error', execution_id=eid, disposition=RELEASE)
        assert client.call('receipt', execution_id=eid, message_uuid=a)['status'] == 'uncertain'  # leg 4's release mark
        # A's exact echo, in one write with a running-state frame: the stand-in holds back only its own one-frame echo.
        emit(row, echo(a, A) + line({'type': 'system', 'subtype': 'session_state_changed', 'state': 'running'}))
        scratch.wait(lambda: client.call('receipt', execution_id=eid, message_uuid=a).get('acknowledged'))
        echoed = client.call('receipt', execution_id=eid, message_uuid=a)
        assert (echoed['status'], echoed['written'], echoed['completed']) == ('delivered', False, False)
        b = acknowledged(scratch, row, B, method='steer')  # the same writer admits and writes the next input
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # right after B's write, before its stdin_written
        scratch.wait(lambda: delivered(row, b) == 1)
        store = Store(scratch.root)
        try:
            pending = set(store.get('sessions', sid).get('pending_message_uuids') or [])  # as the dead host left it
        finally:
            store.db.close()
        monkeypatch.delenv('FIXTURE_KILL_AFTER_WRITE')

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                after = {mid: host.store.get('receipts', sid, mid) for mid in (a, b)}
                assert not after[b].get('withheld') and after[b]['status'] != 'withheld', (
                    "B reached the CLI once: A's exact echo after the release must not make B withheld")
                assert (after[b]['status'], after[b]['written']) == ('uncertain', False)
                assert (after[a]['status'], after[a]['acknowledged'], after[a]['written']) == ('delivered', True, False)
                assert session.pending == pending and b in pending  # pending membership as the existing rule left it
                assert host.input_hold(sid, after[b])  # its turn still runs, so it may still be answered: held
                emit(row, echo(b, B) + line(result_frame(b)))  # the native echo and result a running turn delayed
                await until(lambda: host.store.get('receipts', sid, b).get('completed'))
                done = host.store.get('receipts', sid, b)
                assert done['status'] == 'completed' and done['acknowledged'] and not done.get('withheld')
                assert delivered(row, turn) == delivered(row, a) == delivered(row, b) == 1  # no replay, no duplicate
        asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['the release mark', "stdin_uncertain's evidence"])
def test_a_second_storage_failure_at_the_release_edge_never_opens_input_or_makes_an_input_withheld(
        tmp_path, sync_mode, monkeypatch, failure):
    """Leg 4's release edges (check 10's probes). The release's own uncertain mark for A fails: the release fails as a
    whole, A stays accepted, storage stays failed and a new steer is refused, until a retry marks A uncertain. Or A's
    write breaks the pipe and stdin_uncertain's own evidence then fails: the writer hands A to the release like an
    evidence failure, and it is uncertain (here nothing reached the CLI, but nothing the host kept proves that). Either
    way B, written after the release and killed before its evidence, is uncertain too; neither is withheld or resent."""
    monkeypatch.setenv('FIXTURE_KILL_AFTER_WRITE', B)
    knob = 'FIXTURE_FAIL_RELEASE_MARK' if failure == 'the release mark' else 'FIXTURE_FAIL_UNCERTAIN_EVIDENCE'
    monkeypatch.setenv(knob, '1')
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs evidence_host
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row, turn = running_turn(scratch)
        sid, eid = row['native_uuid'], row['execution_id']
        a = unrecorded_steer(scratch, row)
        if failure == 'the release mark':
            with pytest.raises(HostError, match='OperationalError'):
                client.call('clear_infrastructure_error', execution_id=eid, disposition=RELEASE)
            failed = client.call('receipt', execution_id=eid, message_uuid=a)
            assert (failed['status'], failed['written']) == ('accepted', False)
            assert scratch.state(row)['infrastructure_error'] == 'OperationalError'  # the guard still holds input back
            with pytest.raises(HostError):
                acknowledged(scratch, row, 'Fixture: a steer while storage is still failed', method='steer')
        client.call('clear_infrastructure_error', execution_id=eid, disposition=RELEASE)
        released = client.call('receipt', execution_id=eid, message_uuid=a)
        assert released['status'] == 'uncertain' and not released.get('withheld')
        b = acknowledged(scratch, row, B, method='steer')
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL
        scratch.wait(lambda: delivered(row, b) == 1)
        monkeypatch.delenv('FIXTURE_KILL_AFTER_WRITE')

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                after = {mid: host.store.get('receipts', sid, mid) for mid in (a, b)}
                assert [(after[mid]['status'], bool(after[mid].get('withheld'))) for mid in (a, b)] == [
                    ('uncertain', False)] * 2
                assert {a, b} <= session.pending
                assert delivered(row, b) == delivered(row, turn) == 1
                assert delivered(row, a) == (1 if failure == 'the release mark' else 0)  # a broken pipe wrote nothing
        asyncio.run(scenario())


def test_a_host_killed_before_any_release_adopts_the_unrecorded_input_as_uncertain(tmp_path, sync_mode, monkeypatch):
    """Leg 4's last release edge (check 10's probe): A's stdin_written fails and the host is killed before any release,
    so the writer's handoff dies with it. The successor adopts the session storage-failed with A uncertain (queued and
    never journaled as written), never withheld; its release leaves A uncertain, and A is never resent."""
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs evidence_host
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row, _ = running_turn(scratch)
        sid = row['native_uuid']
        a = unrecorded_steer(scratch, row)
        scratch.wait(lambda: delivered(row, a) == 1)
        scratch.stop_host()
        assert stored(scratch, sid)[a]['status'] == 'accepted'

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                receipt = host.store.get('receipts', sid, a)
                assert receipt['status'] == 'uncertain' and not receipt.get('withheld')
                assert session.infrastructure_error and a in session.pending
                host.clear_infrastructure_error(row['execution_id'], RELEASE)
                await caught_up(host, session)
                assert host.store.get('receipts', sid, a)['status'] == 'uncertain'
                assert delivered(row, a) == 1
        asyncio.run(scenario())


def journaled_intents(scratch, sid, mid):
    """How many stdin_intent events the store journals for this message, while no host runs."""
    store = Store(scratch.root)
    try:
        return store.db.execute("SELECT COUNT(*) FROM events WHERE sid=? AND kind='stdin_intent' "
                                "AND json_extract(detail, '$.message_uuid')=?", (sid, mid)).fetchone()[0]
    finally:
        store.db.close()


def test_an_inline_send_whose_cursor_put_failed_written_after_a_concurrent_release_is_uncertain(
        tmp_path, sync_mode, monkeypatch):
    """Check 11's case (WorkOrder [ap:GJYP67]'s required proof). An inline admission commits its receipt, its pending
    update and its stdin_intent (so its input is queued), and then the receipt put that carries the intent cursor
    fails. A release request already waiting at the host runs before the writer that enqueue woke, so storage is
    released first and the writer writes the input; the host is killed right after that write, before its evidence.
    The receipt has no cursor, but this generation's journal holds the input's stdin_intent, so the successor makes it
    uncertain (it may have reached the CLI), never withheld, and sends nothing; its own late echo and result complete
    it, and it reached the CLI's stdin once. Under group sync the failed put rolls back the whole admission: no
    receipt, no pending input, no intent and nothing written (the negative control)."""
    monkeypatch.setenv('FIXTURE_FAIL_ADMISSION_CURSOR', '1')
    monkeypatch.setenv('FIXTURE_KILL_AFTER_WRITE', A)
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs evidence_host
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row = scratch.launch(role='Manager')  # a Manager gets no automatic continue: the receipts are all there is
        sid, eid, mid = row['native_uuid'], row['execution_id'], str(uuid.uuid4())
        with ThreadPoolExecutor(max_workers=1) as requests:
            clearing = requests.submit(client.call, 'clear_infrastructure_error', execution_id=eid, disposition=GATED)
            scratch.wait(lambda: (tmp_path / 'release-primed').exists())  # the release request waits at the host
            with pytest.raises(HostError, match='OperationalError'):
                client.call('send', execution_id=eid, generation=row['generation'], mid=mid, submitted=A, original=A)
            assert not clearing.result(timeout=20).get('infrastructure_error')  # released before the writer woke
        if sync_mode == 'group':
            assert scratch.host.poll() is None  # nothing was queued, so nothing was written and no kill came
            assert client.call('receipt', execution_id=eid, message_uuid=mid) is None
            assert mid not in (scratch.state(row).get('pending_message_uuids') or [])
            scratch.stop_host()
            assert journaled_intents(scratch, sid, mid) == 0 and delivered(row, mid) == 0
            return
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # right after the input's write, before its evidence
        scratch.wait(lambda: delivered(row, mid) == 1)
        left = stored(scratch, sid)[mid]
        assert (left['status'], left['written'], left.get('intent_cursor')) == ('accepted', False, None)
        assert journaled_intents(scratch, sid, mid) == 1  # the admission evidence the receipt's copy lacks
        monkeypatch.delenv('FIXTURE_KILL_AFTER_WRITE')

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                after = host.store.get('receipts', sid, mid)
                assert not after.get('withheld') and after['status'] != 'withheld', (
                    'its stdin_intent is journaled and the CLI received it: a missing receipt cursor is no proof '
                    'that it was never queued')
                assert (after['status'], after['written']) == ('uncertain', False)
                assert mid in session.pending and host.input_hold(sid, after)  # pending as before; its turn runs: held
                emit(row, echo(mid, A) + line(result_frame(mid)))  # the native echo and result its running turn delayed
                await until(lambda: host.store.get('receipts', sid, mid).get('completed'))
                done = host.store.get('receipts', sid, mid)
                assert done['status'] == 'completed' and done['acknowledged'] and not done.get('withheld')
                assert delivered(row, mid) == 1  # no replay, no duplicate
        asyncio.run(scenario())


def evidence_host(root, sock):
    """The scratch host process: test_claude_adoption's own, with this file's stand-in as its CLI. Steer A's
    stdin_written fails once (the disk write recording it, after A's bytes reached the CLI). With
    FIXTURE_FAIL_UNCERTAIN_EVIDENCE A's write breaks the pipe instead, and its stdin_uncertain evidence fails once; with
    FIXTURE_FAIL_RELEASE_MARK the release's first uncertain mark for A fails too. With FIXTURE_FAIL_ADMISSION_CURSOR
    A's own write and evidence work; instead its inline admission's last receipt put, the one carrying its intent
    cursor, fails once, and a release request with the GATED disposition waits at the host until A's first receipt
    put, so the event loop runs it before the writer the admission wakes (check 11's legal order)."""
    from claude_headless import channels
    from claude_headless.host import Host, NativeSession
    test_claude_adoption.HERE = Path(__file__).resolve()  # the launch builder starts this file's delayed_cli
    real, failed = NativeSession.event, []
    if os.environ.get('FIXTURE_FAIL_ADMISSION_CURSOR'):
        gate, real_dispatch, real_put = asyncio.Event(), Host.dispatch, Store.put

        async def dispatch(self, packet, reply=None):
            if (packet.get('method') == 'clear_infrastructure_error'
                    and packet.get('params', {}).get('disposition') == GATED):
                private_file(root.parent / 'release-primed', b'waiting')
                await gate.wait()
            return await real_dispatch(self, packet, reply=reply)

        def put(self, table, sid, body, key=None):
            if table == 'receipts' and body.get('submitted') == A and not failed:
                if body.get('intent_cursor'):
                    failed.append(key)
                    raise sqlite3.OperationalError('Fixture: the admission put carrying the intent cursor fails.')
                gate.set()  # the waiting release becomes ready before the enqueue that follows wakes the writer
            return real_put(self, table, sid, body, key)
        Host.dispatch, Store.put = dispatch, put
        test_claude_adoption.host_main(root, sock)
        return
    if os.environ.get('FIXTURE_FAIL_UNCERTAIN_EVIDENCE'):
        real_write = channels.Input.write

        def write(self, data):
            if not failed and json.loads(data).get('message', {}).get('content') == A:
                failed.append('write')
                raise BrokenPipeError('Fixture: this write cannot be confirmed.')
            return real_write(self, data)

        def event(self, kind, detail=None, **raw):
            if kind == 'stdin_uncertain' and failed == ['write']:
                failed.append(kind)
                raise sqlite3.OperationalError("Fixture: stdin_uncertain's own evidence cannot be written.")
            return real(self, kind, detail, **raw)
        channels.Input.write = write
    else:
        def event(self, kind, detail=None, **raw):
            if kind == 'stdin_written' and not failed and (detail or {}).get('intent_kind') == 'user':
                if (self.store.get('receipts', self.sid, detail['message_uuid']) or {}).get('submitted') == A:
                    failed.append(detail['message_uuid'])
                    raise sqlite3.OperationalError('Fixture: the disk write recording its stdin_written fails.')
            return real(self, kind, detail, **raw)
    NativeSession.event = event
    if os.environ.get('FIXTURE_FAIL_RELEASE_MARK'):
        real_put, marked = Store.put, []

        def put(self, table, sid, body, key=None):
            if table == 'receipts' and not marked and body.get('submitted') == A and body.get('status') == 'uncertain':
                marked.append(key)
                raise sqlite3.OperationalError("Fixture: the release's uncertain mark fails.")
            return real_put(self, table, sid, body, key)
        Store.put = put
    test_claude_adoption.host_main(root, sock)


def delayed_cli(run):
    """test_claude_adoption's stand-in, holding back its own echo and lifecycle frames for A and B, as a running turn
    delays a steer's echo until the model takes it. Each of its frames is one write of one line; the test's emit of
    two frames in one write is not one frame, so it passes."""
    real, held = os.write, set()

    def write(fd, data):
        if fd == 1:
            try:
                frame = json.loads(data)
            except (ValueError, UnicodeDecodeError):
                frame = {}
            if frame.get('type') == 'user' and frame.get('message', {}).get('content') in (A, B):
                held.add(frame['uuid'])
                return len(data)
            if frame.get('type') == 'command_lifecycle' and frame.get('command_uuid') in held:
                return len(data)
        return real(fd, data)
    os.write = write
    test_claude_adoption.cli(run)


if __name__ == '__main__':
    if sys.argv[1] == '--host':
        evidence_host(Path(sys.argv[2]), Path(sys.argv[3]))  # as Scratch.start runs a host: --host ROOT SOCKET
    else:
        delayed_cli(Path(sys.argv[2]))  # as the launch builder runs a CLI: --cli RUN_DIR
