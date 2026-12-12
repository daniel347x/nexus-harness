"""P1, a close's evidence error ends the writer (clarification 146 in [ap:BQKQDF]; Audit 3 check 5, Report [ap:JHJULO]
§P1): a storage error while the writer records a queued close (its revocation's record update, its stdin_closed
session column or any other write of the close branch), or an uncertain write's receipt evidence, enters the writer's
established failure handling instead of ending its task: the session storage-failed as today, input not ended unless
the close's stdin_closed_generation column committed, the close never re-attempted, and the writer serving again once
storage is released. A close the writer took and did not record as ended is resolved as its revocation is, and as
adoption would restore it, never to an input_closing that nothing would finish. Every close that does not end input
(revoked with storage working, revoked while storage has failed, or failed before its stdin_closed committed) returns
the session to the readiness its facts warrant by adoption's rule (clarification 147; Audit 3 check 6, F1 and H4): a
launch-blocked session stays blocked, and a ready one returns to ready with today's record update. The success path is
unchanged.

H1 (fix ε's Proposal 1; Audit 3 check 6 §H1): on channels the EOF is the close's end_session control, so the close's
evidence (stdin_closed_generation, then a collected close's direct proof) is recorded once that control is written,
never before. An end_session the storage guard withholds (found before its write, or at the group barrier's release) is
a close not recorded as ended, resolved by the same rule; a failure after it is written finds input already ended,
once; and a generation adopted after a host restart in either state is restored by the same rule. Both sync modes on
channels with the R2 stand-in, the pipe lane with a fake process, where the auditor's reproduction ran, and real
scratch hosts for adoption; every budget is the fixture's own."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
from pathlib import Path
import signal
import sqlite3
import sys
import uuid

import pytest

from claude_headless import adoption, syncer
from claude_headless.client import HostReplyLost
from claude_headless.host import witness
import test_claude_adoption
from test_claude_adoption import (Scratch, caught_up, host_frames, host_store_record, serving, users,
                                  write_record)
from test_claude_headless_host import until
from test_claude_storage import _fed_session, _line, _read
from test_claude_syncer_group import hosted, launch, seen, send

RELEASE = 'Fixture: storage works again.'
STOOD = ('the collection proof record',)  # writes after stdin_closed: the close stands
# H1: a channel close's evidence follows the write of its end_session; stdin_closed is the session's own column.
BLOCKED = ('end_session withheld', 'revoked while storage failed', 'revocation write fails',
           'revoked with storage working')
AFTER = ('stdin_closed fails', *STOOD, 'the sync of stdin_closed')  # failures once the end_session is written
REVOCATION = [('state', 'ready'), ('close_reason', None), ('collected_settled_age_seconds', None),
              ('collection_proof', None), ('close', {'state': 'none', 'generation': 1})]  # P2 rev 2.6, in its order


@pytest.fixture(params=['inline', 'group'])
def sync_mode(request):
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


@contextmanager
def started_in(mode):
    """Every Host built inside starts in this sync mode (for a test whose cases pick their own modes)."""
    previous = syncer.start_override(mode)
    try:
        yield
    finally:
        syncer.start_override(previous)


async def soon(predicate, seconds=5):
    """A positive wait with a short fixture budget, so a fail-first red is quick rather than a 30-second timeout."""
    await asyncio.wait_for(until(predicate), seconds)


def withhold_end_session(session, monkeypatch, error=None):
    """Once: storage fails just after the close queued its end_session and before the writer writes it (as a read's
    failure while it is queued would): the storage guard withholds it, never written. A later close's is untouched."""
    real, failed = session.process.on_end_input, []

    def ending():
        body = real()
        if not failed:
            failed.append(body['request_id'])
            session.failed_storage(error or sqlite3.OperationalError('Fixture: storage fails before the end_session is written.'))
        return body
    monkeypatch.setattr(session.process, 'on_end_input', ending)
    return failed


def stdin_closed(store, sid):
    """The surviving EOF proof: the generation whose stdin the writer closed, never a retired event row."""
    row = store.db.execute('SELECT stdin_closed_generation FROM sessions WHERE sid=?', (sid,)).fetchone()
    return row[0] if row is not None else None


def ended_at(row):
    """The end_session controls a scratch host wrote to the adoption stand-in."""
    return [frame for frame in host_frames(row) if frame.get('request', {}).get('subtype') == 'end_session']


def end_sessions(session):
    """The end_session controls the stand-in received: the channel lane's EOF."""
    return [frame for frame in seen(session) if frame.get('type') == 'control_request'
            and frame['request'].get('subtype') == 'end_session']


def fail_stdin_closed_commit(session, monkeypatch):
    """The close's own stdin_closed write fails once, after its EOF: its evidence never commits.

    The surviving evidence is the sessions row's ``stdin_closed_generation`` column, so the injected failure is that
    direct write's own batch (armed when ``end_input`` has delivered the EOF), never a retired journal append."""
    real, failed, armed = session.store.batch, [], []

    @contextmanager
    def batch(defer_sync=False):
        if armed and not failed:
            failed.append(True)
            raise sqlite3.OperationalError('Fixture: the stdin_closed write fails.')
        with real(defer_sync=defer_sync):
            yield

    monkeypatch.setattr(session.store, 'batch', batch)
    real_end = session.process.end_input

    def ending():
        body = real_end()
        armed.append(True)
        return body
    monkeypatch.setattr(session.process, 'end_input', ending)
    return failed


def fail_update_once(session, monkeypatch, matches):
    """The session's next record write whose values ``matches`` fails at its store write, after the live record took
    the values (as NativeSession.update does)."""
    real, failed = session.update, []

    def update(**values):
        if matches(values) and not failed:
            failed.append(values)
            session.record.update(values)
            raise sqlite3.OperationalError('Fixture: the record write fails.')
        return real(**values)
    monkeypatch.setattr(session, 'update', update)
    return failed


def fail_control_put_once(session, monkeypatch, subtype):
    """The next control record of ``subtype`` fails at its direct control write: its intent never commits."""
    real, failed = session.store.put, []

    def put(table, sid, body, key=None):
        if table == 'controls' and body.get('subtype') == subtype and not failed:
            failed.append(subtype)
            raise sqlite3.OperationalError(f'Fixture: the {subtype} intent write fails.')
        return real(table, sid, body, key)
    monkeypatch.setattr(session.store, 'put', put)
    return failed


def fail_receipt_status_once(session, monkeypatch, status):
    """The next direct receipt write moving a receipt to ``status`` fails, as its evidence write would."""
    real, failed = session.store.put, []

    def put(table, sid, body, key=None):
        if table == 'receipts' and body.get('status') == status and not failed:
            failed.append(status)
            raise sqlite3.OperationalError(f'Fixture: the {status} receipt write fails.')
        return real(table, sid, body, key)
    monkeypatch.setattr(session.store, 'put', put)
    return failed


@asynccontextmanager
async def piped(tmp_path):
    """The auditor's pipe-lane session (a fake process: the test chooses every read and sees every stdin write), with
    its writer running, and with the facts a ready session has (initialized, its route confirmed): clarification 147
    restores a close's readiness from them."""
    host, session, process, reader = await _fed_session(tmp_path)
    session.update(initialized=True, initialize_max_confirmed=True)
    writer = asyncio.create_task(session.writer())
    try:
        yield host, session, process, writer
    finally:
        for control in tuple(session.control_tasks):
            control.cancel()
        await asyncio.gather(*session.control_tasks, return_exceptions=True)
        if not writer.done():
            session.writes.put_nowait(None)
            await asyncio.wait_for(writer, 5)
        elif not writer.cancelled():
            writer.exception()  # retrieved: a writer that ended is the failure its test already reported
        process.stdout.feed_eof()
        await reader
        host.store.db.close()


async def idle(session, writer):
    """The writer has taken every queued item and waits again, or it has ended (which every test here refuses)."""
    await until(lambda: writer.done() or (session.writes.empty() and not session.writer_busy))


def stdin_frames(process):
    return [json.loads(line) for line in getattr(process.stdin, 'data', b'').splitlines()]


async def answer_readback(session, process):
    """The release's one gap readback on an initialized pipe-lane session, answered as the CLI does: its initialize
    reply, then a fresh task snapshot."""
    await until(lambda: session.settlement_probe is not None and any(
        frame.get('request_id') == session.settlement_probe['request_id'] for frame in stdin_frames(process)))
    await _read(process, _line({'type': 'control_response', 'response': {
        'subtype': 'success', 'request_id': session.settlement_probe['request_id'],
        'response': {'pid': process.pid, 'session_state': 'idle', 'account': {'subscriptionType': 'Claude Max'}}}})
        + _line({'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': []}))
    await until(lambda: not session.collection_in_progress)


async def serves(host, session, process, writer):
    """The writer is alive and writes an ordinary input admitted after the release, with its evidence (after the
    release's one gap readback, answered)."""
    assert not writer.done(), 'the writer task ended'
    await answer_readback(session, process)
    body = session.control('get_settings')
    await until(lambda: writer.done() or any(frame.get('request_id') == body['request_id']
                                             for frame in stdin_frames(process)))
    assert not writer.done(), 'the writer task ended'
    assert any(frame.get('request_id') == body['request_id'] for frame in stdin_frames(process))


async def refused(host, session):
    """A Send to a session that is not ready is refused before anything is written: no receipt and no native user line."""
    mid = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match='not initialized'):
        await session.send(mid, 'Fixture: must stay blocked.', 'Fixture: must stay blocked.')
    assert host.store.get('receipts', session.sid, mid) is None
    path = host.store.path(session.sid, session.generation, 'stdin')
    assert mid.encode() not in (path.read_bytes() if path.exists() else b'')
    await asyncio.sleep(.3)  # a line the writer had written would have reached the stand-in by now
    assert not [frame for frame in seen(session) if frame.get('uuid') == mid]


def test_a_close_revoked_for_a_storage_failure_keeps_the_writer_and_releases_to_ready(tmp_path, monkeypatch):
    """The auditor's reproduction (Audit 3 check 5, P1), ported: a close admitted, storage failing before the writer
    takes it, and the real shared close predicate revoking it. Input is not ended, the writer stays alive, the session
    stays storage-failed through the existing handler (its state is not overwritten with ready), and the release returns
    it to ready (not to an input_closing nothing would finish), where the writer serves again. The close's own
    revocation is the direct record update now: no journal append exists to fail on its own."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            ended, down = [], []
            monkeypatch.setattr(process, 'end_input', lambda: ended.append(True))
            session.close_input()
            down.append(True)
            session.failed_storage(sqlite3.OperationalError('Fixture: storage fails after the close was admitted.'))
            await idle(session, writer)
            assert not writer.done(), 'the writer task ended'
            assert not ended and stdin_closed(host.store, session.sid) is None
            assert session.infrastructure_error == 'OperationalError'
            assert session.record['state'] == 'infrastructure_error'
            assert session.record['state_before_infrastructure_error'] == 'ready'
            assert session.record['close_reason'] is None
            down.clear()
            session.clear_infrastructure_error(RELEASE)
            assert session.record['state'] == 'ready' and session.record['close_reason'] is None
            await serves(host, session, process, writer)
            assert not ended and session.writes.empty()  # nothing re-attempted the close
    asyncio.run(scenario())


@pytest.mark.parametrize('write', ['the close predicate read', 'the revocation record', 'stdin_closed', *STOOD])
def test_every_other_close_write_that_fails_keeps_the_writer(tmp_path, monkeypatch, write):
    """Item 2: each other storage operation of the close branch, failing on its own. The close stands only once its
    stdin_closed column is written (a collected close's proof after it fails): its input was ended, and the release
    returns it to input_closing. Before that (the predicate's store read, the revocation's record write, stdin_closed
    itself) the close is resolved as its revocation, never re-attempted: the release returns to ready and the writer
    serves. On a pipe a failed stdin_closed comes after the EOF itself, and the CLI exits on that EOF."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            ended, stood = [], write in STOOD
            monkeypatch.setattr(process, 'end_input', lambda: ended.append(True))
            if write == 'stdin_closed':
                failed = fail_stdin_closed_commit(session, monkeypatch)
            elif write == 'the collection proof record':
                failed = fail_update_once(session, monkeypatch, lambda values: isinstance(values.get('collection_proof'), dict))
            elif write == 'the revocation record':
                failed = fail_update_once(session, monkeypatch,
                                          lambda values: values.get('state') == 'ready' and 'close_reason' in values)
            session.close_input(reason='collected' if stood else 'manual', settled_age=5.0 if stood else None)
            if write == 'the revocation record':
                session.reset_settlement()  # native work after the admission: the writer revokes the close
            elif write == 'the close predicate read':
                real, failed = session.close_blockers, []

                def blockers(record, reason):
                    if not failed:
                        failed.append(reason)
                        raise sqlite3.OperationalError('Fixture: the close predicate cannot read the store.')
                    return real(record, reason)
                monkeypatch.setattr(session, 'close_blockers', blockers)  # after the admission: the writer's check
            await idle(session, writer)
            assert failed and not writer.done(), 'the writer task ended'
            assert session.infrastructure_error == 'OperationalError'
            assert session.record['state'] == 'infrastructure_error'
            assert (stdin_closed(host.store, session.sid) == session.generation) == stood
            assert ended == ([True] if stood or write == 'stdin_closed' else [])
            assert session.record['state_before_infrastructure_error'] == ('input_closing' if stood else 'ready')
            assert session.record['close_reason'] == ('collected' if stood else None)
            session.clear_infrastructure_error(RELEASE)
            if stood:
                assert session.record['state'] == 'input_closing' and session.writes.empty()
                session.writes.put_nowait(None)  # the generation's end, as exited() sends it
                assert await asyncio.wait_for(writer, 5) is None
            else:
                assert session.record['state'] == 'ready' and session.record['close_reason'] is None
                await serves(host, session, process, writer)
            assert len(ended) == (stood or write == 'stdin_closed')  # never re-attempted
    asyncio.run(scenario())


def test_an_uncertain_writes_evidence_error_keeps_the_writer(tmp_path, monkeypatch):
    """Item 2: the writer's handler for a write that met a closed pipe marks its receipt uncertain outside its try. That
    direct receipt write failing enters the same failure handling: the writer stays alive, the session is
    storage-failed, and after the release the writer serves again."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            write, broke = process.stdin.write, []

            def closed_pipe(data):
                if not broke:
                    broke.append(data)
                    raise BrokenPipeError('Fixture: the CLI closed its stdin.')
                return write(data)
            monkeypatch.setattr(process.stdin, 'write', closed_pipe)
            failed = fail_receipt_status_once(session, monkeypatch, 'uncertain')
            mid = str(uuid.uuid4())
            await session.send(mid, 'Fixture: uncertain write.', 'Fixture: uncertain write.')
            await idle(session, writer)
            assert broke and failed and not writer.done(), 'the writer task ended'
            assert session.infrastructure_error == 'OperationalError'
            receipt = host.store.get('receipts', session.sid, mid)
            assert not receipt.get('written') and mid in session.unrecorded
            session.clear_infrastructure_error(RELEASE)
            await serves(host, session, process, writer)
    asyncio.run(scenario())


@pytest.mark.parametrize('write', ['input_close_revoked', 'the end_session intent'])
def test_a_channel_close_whose_write_fails_keeps_the_writer_and_a_later_close_ends_input_once(
        tmp_path, sync_mode, monkeypatch, write):
    """P1 on the live lane, in either sync mode, with the R2 stand-in: the revocation's direct record write failing
    (storage failed after the close's admission), or the end_session's own control intent failing. Each time the writer
    stays alive, no EOF reaches the CLI, the session is storage-failed, and the release returns it to ready: a Send is
    answered, and a later close admitted the ordinary way ends input with exactly one end_session (the failed close's
    end request is not left standing in its way)."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer = session.tasks[0]
            if write == 'the end_session intent':
                failed = fail_control_put_once(session, monkeypatch, 'end_session')
            else:
                failed = []  # its end_session is withheld by the storage guard itself, never written
            session.close_input()
            if write == 'input_close_revoked':
                session.failed_storage(sqlite3.OperationalError('Fixture: storage fails after the close was admitted.'))
            await idle(session, writer)
            await asyncio.sleep(.3)  # an EOF the writer had written would have reached the stand-in by now
            assert (failed or write == 'input_close_revoked') and not writer.done(), 'the writer task ended'
            assert not end_sessions(session) and session.process.returncode is None
            assert session.infrastructure_error and session.record['state'] == 'infrastructure_error'
            assert session.record['state_before_infrastructure_error'] == 'ready'
            assert stdin_closed(host.store, session.sid) is None
            session.clear_infrastructure_error(RELEASE)
            assert session.record['state'] == 'ready' and session.record['close_reason'] is None
            await until(lambda: not session.control_tasks and not session.collection_in_progress
                        and session.writes.empty() and not session.writer_busy)  # the release's one readback
            await send(session, 'hello')
            assert not end_sessions(session)
            session.close_input()
            await until(lambda: session.process.returncode is not None)
            assert len(end_sessions(session)) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('mode,way', [('inline', 'before its write'), ('group', 'before its write'),
                                      ('group', 'at its barrier')])
def test_a_close_whose_end_session_is_never_written_is_not_journaled_as_ended(tmp_path, monkeypatch, mode, way):
    """H1, the defect: storage fails after a channel close queued its end_session (its EOF) and before the writer
    writes it, found by the storage guard before the write or, under group sync, at the barrier's release while the
    end_session waited (a read's failed_storage meanwhile: H1's third trigger). The end_session is withheld, never
    written, so the close is not journaled as ended (no stdin_closed) and is resolved as a close that did not end input
    (clarification 147): the release target is the readiness its facts warrant, its close fields are cleared, its end
    request dropped, never re-attempted. After the release the session is ready, a Send is answered, and a later close
    admitted the ordinary way ends input with exactly one end_session, journaled then. Before this fix stdin_closed was
    already journaled, the release returned the session to input_closing with a live CLI, and nothing finished it."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer, sync = session.tasks[0], host.syncer
            failure = sqlite3.OperationalError('Fixture: a read fails while the end_session waits.')
            if way == 'at its barrier':
                with sync.lock:
                    sync.hold.set()
                await until(lambda: not sync.in_cycle)
            else:
                withhold_end_session(session, monkeypatch, failure)
            session.close_input()
            if way == 'at its barrier':
                await until(lambda: any(waiter[4] is not None for waiter in sync.waiters))  # its end_session waits
                session.failed_storage(failure)
                sync.hold.clear()
            await idle(session, writer)
            await asyncio.sleep(.3)  # an end_session the writer had written would have reached the stand-in by now
            assert not writer.done(), 'the writer task ended'
            assert not end_sessions(session) and session.process.returncode is None
            assert stdin_closed(host.store, session.sid) is None  # never journaled as ended
            assert session.infrastructure_error and session.record['state'] == 'infrastructure_error'
            assert session.record['state_before_infrastructure_error'] == 'ready'
            assert session.record['close_reason'] is None
            session.clear_infrastructure_error(RELEASE)
            assert session.record['state'] == 'ready' and session.record['close_reason'] is None
            await until(lambda: not session.control_tasks and not session.collection_in_progress
                        and session.writes.empty() and not session.writer_busy)  # the release's one readback
            await send(session, 'hello')
            assert not end_sessions(session) and stdin_closed(host.store, session.sid) is None
            session.close_input()
            await until(lambda: session.process.returncode is not None)
            assert len(end_sessions(session)) == 1 and stdin_closed(host.store, session.sid) == session.generation
    with started_in(mode):
        asyncio.run(scenario())


@pytest.mark.parametrize('mode,write', [*[('inline', write) for write in AFTER[:3]], *[('group', write) for write in AFTER]])
def test_a_failure_after_the_end_session_is_written_ends_input_once(tmp_path, monkeypatch, mode, write):
    """H1's first two triggers, now after the EOF: a channel close's evidence follows its end_session's write, so a
    storage failure in it finds input already ended: a collected close's proof record or process_collected failing
    after stdin_closed (trigger i), or under group sync stdin_closed's commit counting and its own sync then failing
    (trigger ii, which test_a_stdin_closed_whose_commit_counts_but_its_sync_fails_stands_as_the_close pinned as an
    end_session withheld and a session left input_closing: this test replaces it). Each time exactly one end_session
    reached the CLI, which exits on it; the writer stays alive; the session is storage-failed and its release finds the
    process gone (exited); nothing is re-attempted. Once stdin_closed is counted the close stands, as adoption keeps
    it (release target input_closing). A failing stdin_closed itself (before its commit) is resolved as a close not
    journaled as ended, as on the pipe lane since fix ε, though the CLI got its EOF and exits on it."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer, collected, failed = session.tasks[0], write in STOOD, []
            if write == 'the sync of stdin_closed':
                hook = host.store.sync_hook

                def failing_hook(deferred):
                    if hook is not None:
                        hook(deferred)
                    if not failed and stdin_closed(host.store, session.sid) == session.generation:
                        failed.append(host.store.commit_seq)
                        raise OSError('Fixture: the sync of the stdin_closed commit fails.')
                monkeypatch.setattr(host.store, 'sync_hook', failing_hook)
            elif write == 'the collection proof record':
                failed = fail_update_once(session, monkeypatch, lambda values: isinstance(values.get('collection_proof'), dict))
            else:
                failed = fail_stdin_closed_commit(session, monkeypatch)
            if collected:
                session.update(background_level_known=True)  # the facts a collectible session has
            session.close_input(reason='collected' if collected else 'manual', settled_age=5.0 if collected else None)
            await soon(lambda: end_sessions(session))  # the EOF reached the CLI before the failing evidence
            await until(lambda: failed and session.infrastructure_error and not session.writer_busy)
            assert not writer.done(), 'the writer task ended'
            stood = write != 'stdin_closed fails'
            assert (stdin_closed(host.store, session.sid) == session.generation) == stood
            assert session.record['state_before_infrastructure_error'] == ('input_closing' if stood else 'ready')
            assert session.record['close_reason'] == (('collected' if collected else 'manual') if stood else None)
            await until(lambda: session.process.returncode is not None)  # the CLI exits on its EOF
            session.clear_infrastructure_error(RELEASE)
            await until(lambda: session.record.get('owner') == 'gone')
            assert session.record['state'] == 'exited' and len(end_sessions(session)) == 1
            assert await asyncio.wait_for(writer, 5) is None  # ended at the generation's end, not by the failure
    with started_in(mode):
        asyncio.run(scenario())


@pytest.mark.parametrize('reason', ['manual', 'collected'])
def test_an_ordinary_revocation_and_an_ordinary_close_journal_as_before(tmp_path, sync_mode, monkeypatch, reason):
    """Item 3, green before fix ε and after it: with storage working, a close of a ready session revoked by native work
    after its admission returns the session to ready with no EOF, through the same record update as on 95318504 (the
    same call, fields and order: clarification 147's ready case), and that update is the revocation's only durable
    evidence now. The next close ends input once and records its authorization's effect: one end_session control whose
    persisted intent and written frame name the same request, then stdin_closed in the sessions row (and a collected
    close's direct collection proof) — H1's order, all in typed facts."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            calls, update = [], session.update

            def recorded(**values):
                calls.append(list(values.items()))
                return update(**values)
            monkeypatch.setattr(session, 'update', recorded)
            session.close_input()
            session.reset_settlement()  # native work after the admission: the writer revokes the close
            await until(lambda: session.writes.empty() and not session.writer_busy)
            assert session.record['state'] == 'ready' and session.record['close_reason'] is None
            assert calls.count(REVOCATION) == 1  # the ready case's record update, byte for byte today's
            assert not end_sessions(session)
            await send(session, 'hello')
            ends = []
            real_control = session.control

            def control(subtype, *args, **kwargs):
                body = real_control(subtype, *args, **kwargs)
                if subtype == 'end_session':
                    ends.append(body)
                return body
            monkeypatch.setattr(session, 'control', control)
            collected = reason == 'collected'
            if collected:
                session.update(background_level_known=True)  # the facts a collectible session has
            session.close_input(reason=reason, settled_age=5.0 if collected else None)
            await until(lambda: session.process.returncode is not None)
            [frame] = end_sessions(session)
            assert len(ends) == 1 and ends[0].get('intent_cursor')  # its persisted intent, then its write
            assert ends[0]['request_id'] == frame['request_id']
            assert stdin_closed(host.store, session.sid) == session.generation
            assert collected is bool(session.record.get('collection_proof'))
    asyncio.run(scenario())


@pytest.mark.parametrize('reason', ['manual', 'collected'])
def test_an_ordinary_pipe_close_journals_its_evidence_after_its_eof_as_before(tmp_path, monkeypatch, reason):
    """Item 3 on the pipe lane, green before this fix and after it: its EOF is the close itself (stdin.close, in the
    writer's close branch), so its evidence stays where it was: the EOF first, then stdin_closed in the sessions row and
    a collected close's direct collection proof, with no end_session and nothing else queued."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            ended = []
            monkeypatch.setattr(process, 'end_input',
                                lambda: ended.append(stdin_closed(host.store, session.sid)))
            collected = reason == 'collected'
            session.close_input(reason=reason, settled_age=5.0 if collected else None)
            await idle(session, writer)
            assert not writer.done(), 'the writer task ended'
            assert ended == [None]  # input ended once, before its stdin_closed
            assert stdin_closed(host.store, session.sid) == session.generation
            assert collected is bool(session.record.get('collection_proof'))
            assert session.record['state'] == 'input_closing' and session.writes.empty()
            assert not [frame for frame in stdin_frames(process) if frame.get('request', {}).get('subtype') == 'end_session']
    asyncio.run(scenario())


@pytest.mark.parametrize('case', BLOCKED)
def test_a_close_that_does_not_end_input_leaves_a_launch_blocked_session_blocked(tmp_path, sync_mode, monkeypatch, case):
    """F1 and H4 (Audit 3 check 6, [ap:H9KDJU] and its Report's H4; clarification 147): the auditor's readiness probe,
    ported and turned to the required outcome. An operator close is admitted from a settled launch_blocked session (its
    route unconfirmed: initialize_max_confirmed False, financial_route_attention True), and then does not end input: its
    end_session is withheld by a storage failure before its write (H1: on channels such a close is not journaled as
    ended; before H1 this case failed its stdin_closed write, which now follows the EOF), it is revoked while storage has
    failed (its journal working, or failing too), or it is revoked by native work with storage working (H4, the
    ordinary path). The session returns to the readiness its facts warrant by adoption's rule, launch_blocked, never
    ready: the writer stays alive, no close is replayed, and a Send creates no accepted receipt, input intent or native
    user line."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer = session.tasks[0]
            session.update(state='launch_blocked', initialize_max_confirmed=False, financial_route_attention=True)
            await refused(host, session)  # blocked before the close, as the host keeps it
            if case == 'end_session withheld':
                withhold_end_session(session, monkeypatch)
            elif case == 'revocation write fails':
                fail_update_once(session, monkeypatch,
                                 lambda values: values.get('state') == 'ready' and 'close_reason' in values)
            session.close_input()  # an operator close: admitted from launch_blocked, as today
            if case in ('revoked while storage failed', 'revocation write fails'):
                session.failed_storage(sqlite3.OperationalError('Fixture: storage fails after the close was admitted.'))
            elif case == 'revoked with storage working':
                session.reset_settlement()  # native work after the admission: the writer revokes the close
            await idle(session, writer)
            assert not writer.done(), 'the writer task ended'
            if case != 'revoked with storage working':
                assert session.infrastructure_error and session.record['state'] == 'infrastructure_error'
                assert session.record['state_before_infrastructure_error'] == 'launch_blocked'
                session.clear_infrastructure_error(RELEASE)
                await until(lambda: not session.control_tasks and not session.collection_in_progress
                            and session.writes.empty() and not session.writer_busy)  # the release's one readback
            assert session.record['state'] == 'launch_blocked' and session.record['close_reason'] is None
            assert adoption.restored_state(session.record, False) == 'launch_blocked'  # the rule it follows
            assert session.record['financial_route_attention'] and not session.record['initialize_max_confirmed']
            assert stdin_closed(host.store, session.sid) is None and session.writes.empty()
            await refused(host, session)
            assert not end_sessions(session) and session.process.returncode is None
    asyncio.run(scenario())


def test_a_host_killed_before_its_end_session_is_written_is_adopted_with_input_not_ended(tmp_path, sync_mode,
                                                                                        monkeypatch):
    """Item 2, after a host restart: a real scratch host is killed between a committed channel close and its
    end_session's write (just before those bytes reach the FIFO; under group sync after the barrier's wait), so the CLI
    never got its EOF. The next host adopts the generation by the same rule: the close is not journaled as ended, so
    the session gets the readiness its facts warrant (ready) with its close fields cleared, and its end_session is
    abandoned as uncertain, never reissued; the CLI is alive and has seen no end_session; a later close admitted the
    ordinary way ends input with exactly one. Before this fix stdin_closed was journaled before that write, and the
    adopted session stayed input_closing with a live CLI that nothing would finish."""
    monkeypatch.setenv('CLAUDE_HOST_SYNC', sync_mode)  # the scratch host process, as the override is this process's
    with Scratch(tmp_path, kill_on='end_session') as scratch:
        client = scratch.start()
        row = scratch.launch()
        try:
            client.call('close_input', execution_id=row['execution_id'], generation=1)
        except HostReplyLost:
            pass  # the host may die before its reply leaves: the kill is the fixture's own
        scratch.host.wait(timeout=20)  # killed between the committed close and its end_session's FIFO write
        scratch.kill_on = None
        sid = row['native_uuid']

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                assert session.record['state'] == 'ready' and session.record['close_reason'] is None
                assert stdin_closed(host.store, sid) is None
                end, = [control for control in host.store.records('controls', sid) if control.get('subtype') == 'end_session']
                await until(lambda: (host.store.get('controls', sid, end['request_id']) or {}).get('state') == 'uncertain')
                assert end['request_id'] not in session.record['pending_control_requests']
                assert not ended_at(row) and witness(row['pid']) == row['process_witness']
                session.close_input()
                await until(lambda: session.record.get('owner') == 'gone')
                assert len(ended_at(row)) == 1 and stdin_closed(host.store, sid) == 1
        asyncio.run(scenario())


def test_a_storage_failed_close_never_journaled_as_ended_is_released_to_its_readiness_after_adoption(
        tmp_path, sync_mode, monkeypatch):
    """Item 2, after a host restart, for a storage failure: the record as a failed_storage incident write leaves it
    when it persists the failure in the middle of a channel close whose end_session was never written (storage-failed,
    its release target the input_closing of that moment, its close fields set, no stdin_closed). The next host adopts
    it storage-failed and not closing, and its release returns it to the readiness its facts warrant (ready), by the
    same rule as the live writer's, never to an input_closing that nothing would finish: a Send is answered and a later
    close ends input with exactly one end_session."""
    monkeypatch.setenv('CLAUDE_HOST_SYNC', sync_mode)
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record.update(state='infrastructure_error', infrastructure_error='OperationalError',
                      state_before_infrastructure_error='input_closing', close_reason='manual')
        write_record(scratch, record)
        sid = row['native_uuid']

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                assert session.infrastructure_error == 'OperationalError' and session.record['close_reason'] is None
                host.clear_infrastructure_error(row['execution_id'], RELEASE)
                await caught_up(host, session)
                assert session.record['state'] == 'ready' and not session.infrastructure_error
                mid = str(uuid.uuid4())
                await session.send(mid, 'hello', 'hello')
                await until(lambda: (host.store.get('receipts', sid, mid) or {}).get('completed'))
                assert not ended_at(row) and stdin_closed(host.store, sid) is None
                session.close_input()
                await until(lambda: session.record.get('owner') == 'gone')
                assert len(ended_at(row)) == 1 and stdin_closed(host.store, sid) == 1
        asyncio.run(scenario())


CROSSING = 'Fixture: the crossing Send'  # the scratch host is killed at this Send's write, before it reaches the FIFO


def test_a_close_never_journaled_as_ended_then_a_send_killed_before_its_write_adopt_by_both_rules(
        tmp_path, sync_mode, monkeypatch):
    """H1 and item 108 at one adoption (small release 5). A Send can never be queued behind a close's end_session (a
    Send is admitted only while the session is ready, and a close only once no Send is pending), so the two meet in
    sequence within one generation, on real scratch host processes. The first close's end_session is withheld by a
    storage failure just after the close queued it (H1: not journaled as ended, resolved, released to ready, its end
    control left pending: H2). A Send is then acknowledged, and the host is killed at its write (item 108). The next
    host adopts the generation by both rules in its one batch: the session ready, with no stdin_closed and no close
    fields; the Send uncertain (queued, never journaled as written) and never sent; the old end_session abandoned
    as uncertain and never reissued. Once release_input dispositions the Send, a later close ends input with exactly
    one end_session. On fix zeta's branch alone the withheld close is journaled as ended and its release returns
    input_closing, which refuses the Send; on fix eta's alone the Send stays accepted."""
    monkeypatch.setattr(test_claude_adoption, 'HERE', Path(__file__).resolve())  # the scratch host runs crossing_host
    with Scratch(tmp_path, kill_on=CROSSING) as scratch:
        client = scratch.start()
        row = scratch.launch()
        sid, ids = row['native_uuid'], {'execution_id': row['execution_id'], 'generation': 1}
        client.call('close_input', **ids)
        scratch.wait(lambda: scratch.state(row)['state'] == 'infrastructure_error')  # its end_session withheld
        client.call('clear_infrastructure_error', execution_id=row['execution_id'], disposition=RELEASE)
        scratch.wait(lambda: scratch.state(row)['state'] == 'ready')  # released to its readiness, not input_closing
        assert scratch.state(row)['close_reason'] is None and not scratch.state(row).get('infrastructure_error')
        mid = str(uuid.uuid4())
        receipt = client.call('send', **ids, mid=mid, submitted=CROSSING, original=CROSSING)
        assert (receipt['message_uuid'], receipt['status'], receipt['durable']) == (mid, 'accepted', True)
        assert scratch.host.wait(timeout=20) == -signal.SIGKILL  # at the Send's write: nothing reached the FIFO
        scratch.kill_on = None

        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                assert host.store.get('receipts', sid, mid)['status'] == 'uncertain'  # item 108, in the same batch
                assert session.record['state'] == 'ready' and session.record['close_reason'] is None  # H1: not closing
                await caught_up(host, session)
                end, = [control for control in host.store.records('controls', sid) if control.get('subtype') == 'end_session']
                await until(lambda: (host.store.get('controls', sid, end['request_id']) or {}).get('state') == 'uncertain')
                assert end['request_id'] not in session.record['pending_control_requests']
                assert not ended_at(row) and not [frame for frame in users(row) if frame.get('uuid') == mid]
                assert stdin_closed(host.store, sid) is None and mid in session.pending
                host.supervisor.release_input(sid, RELEASE, message_uuids=[mid])
                assert mid not in session.pending
                session.close_input()
                await until(lambda: session.record.get('owner') == 'gone')
                assert len(ended_at(row)) == 1 and stdin_closed(host.store, sid) == 1
                assert not [frame for frame in users(row) if frame.get('uuid') == mid]  # never sent
        asyncio.run(scenario())


def crossing_host(root, sock):
    """The crossing test's scratch host process: test_claude_adoption's own, whose first end_session is withheld once,
    by a storage failure just after the close queued it (as a read's failure would)."""
    from claude_headless.host import NativeSession
    real, done = NativeSession.control, []

    def control(self, subtype, *args, **kwargs):
        body = real(self, subtype, *args, **kwargs)
        if subtype == 'end_session' and not done:
            done.append(body['request_id'])
            self.failed_storage(sqlite3.OperationalError('Fixture: storage fails before the end_session is written.'))
        return body
    NativeSession.control = control
    test_claude_adoption.host_main(root, sock)


if __name__ == '__main__' and sys.argv[1] == '--host':
    crossing_host(Path(sys.argv[2]), Path(sys.argv[3]))  # as Scratch.start runs a host: --host ROOT SOCKET
