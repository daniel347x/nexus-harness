"""Fix zeta leg 4 (Audit 3 check 9 F1, WorkOrder [ap:7QPH7V]): ``withheld`` is proof of non-delivery, never an inference.

Item 108's adoption rule says that of a generation's inputs still unwritten, only the first by intent cursor can have
reached the CLI, because the writer journals each written input before it takes the next. A storage failure in that
evidence breaks the premise: the steer's bytes reach the CLI, the disk write recording its ``stdin_written`` fails, the
writer survives the failure (P1), and once storage is released through the real ``clear_infrastructure_error`` verb
the same writer writes the next input. A later steer then reaches the CLI and the host is killed before its evidence
commits. The adopting host must call neither input withheld (nothing proves either never reached the CLI, and a resend
would duplicate the work): both stay uncertain until native evidence resolves them, and a late exact echo and result
complete the later one with no replay, each UUID on the CLI's stdin once. Real scratch host processes (test_claude_
adoption's Scratch and stand-in), killed with SIGKILL, in both sync modes; the stand-in holds back both steers' echoes,
as a running turn can until the model takes them. This is the auditor's reproducer, kept as a maintained test."""
import asyncio
import json
import os
from pathlib import Path
import signal
import sqlite3
import sys

import test_claude_adoption
from test_claude_adoption import Scratch, caught_up, emit, line, result_frame, rows_of, serving
from test_claude_adoption_unwritten_send import acknowledged, delivered, stored, sync_mode  # noqa: F401 (a fixture)
from test_claude_headless_host import until

A = 'hold Fixture A: its bytes reach the CLI, then the disk write recording them fails'
B = 'hold Fixture B: the host is killed right after this write'
RELEASE = 'Fixture: the disk works again.'


def test_a_write_whose_evidence_failed_then_a_storage_release_never_makes_a_later_input_withheld(
        tmp_path, sync_mode, monkeypatch):
    """Steer A reaches the CLI and its stdin_written fails; storage is released and the writer goes on; steer B reaches
    the CLI and the host is killed before its stdin_written. Before this fix the release left A accepted, so the
    successor marked A uncertain as the generation's first unwritten input and B withheld: "nothing reached the agent;
    send it again", for a steer the CLI already had. Now the release resolves A as uncertain (it may have reached the
    CLI; the release withholds only what the writer never wrote), so the first-unwritten frontier holds again: B, the
    first unresolved one, is uncertain too, still held while its turn runs, and its late echo and result complete it."""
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


def evidence_host(root, sock):
    """The scratch host process: test_claude_adoption's own, whose stdin_written for steer A fails once (the disk write
    recording it, after A's bytes reached the CLI), with this file's stand-in as its CLI."""
    from claude_headless.host import NativeSession
    test_claude_adoption.HERE = Path(__file__).resolve()  # the launch builder starts this file's delayed_cli
    real, failed = NativeSession.event, []

    def event(self, kind, detail=None, **raw):
        if kind == 'stdin_written' and not failed and (detail or {}).get('intent_kind') == 'user':
            if (self.store.get('receipts', self.sid, detail['message_uuid']) or {}).get('submitted') == A:
                failed.append(detail['message_uuid'])
                raise sqlite3.OperationalError('Fixture: the disk write recording its stdin_written fails.')
        return real(self, kind, detail, **raw)
    NativeSession.event = event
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
