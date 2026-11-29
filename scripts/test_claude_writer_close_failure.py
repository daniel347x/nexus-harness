"""P1, a close's evidence error ends the writer (clarification 146 in [ap:BQKQDF]; Audit 3 check 5, Report [ap:JHJULO]
§P1): a storage error while the writer journals a queued close (its revocation, its stdin_closed evidence or any other
write of the close branch), or an uncertain write's evidence, enters the writer's established failure handling instead
of ending its task: the session storage-failed as today, input not ended unless the close's stdin_closed was journaled,
the close never re-attempted, and the writer serving again once storage is released. A close the writer took and did
not journal as ended is resolved as its revocation is, and as adoption would restore it, never to an input_closing that
nothing would finish. Every close that does not end input (revoked with storage working, revoked while storage has
failed, or failed before its stdin_closed committed) returns the session to the readiness its facts warrant by
adoption's rule (clarification 147; Audit 3 check 6, F1 and H4): a launch-blocked session stays blocked, and a ready
one returns to ready with today's record update. The success path is unchanged. Both sync modes on channels with the R2
stand-in, and the pipe lane with a fake process, where the auditor's reproduction ran; every budget is the fixture's
own."""
import asyncio
from contextlib import asynccontextmanager
import json
import sqlite3
import uuid

import pytest

from claude_headless import adoption, syncer
from test_claude_callback_rollback import writes_naming
from test_claude_headless_host import until
from test_claude_storage import _fed_session, _line, _read
from test_claude_syncer_group import hosted, launch, seen, send

RELEASE = 'Fixture: storage works again.'
STOOD = ('the collection proof record', 'process_collected')  # writes after stdin_closed: the close stands
CLOSE_KINDS = ('input_close_authorized', 'stdin_intent', 'stdin_closed', 'stdin_written')
BLOCKED = ('stdin_closed fails', 'revoked while storage failed', 'revocation write fails', 'revoked with storage working')
REVOCATION = [('state', 'ready'), ('close_reason', None), ('collected_settled_age_seconds', None),
              ('collection_proof', None)]  # the ordinary revocation's record update on 95318504, in its order


@pytest.fixture(params=['inline', 'group'])
def sync_mode(request):
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


def count(store, sid, kind):
    return store.db.execute('SELECT COUNT(*) FROM events WHERE sid=? AND kind=?', (sid, kind)).fetchone()[0]


def end_sessions(session):
    """The end_session controls the stand-in received: the channel lane's EOF."""
    return [frame for frame in seen(session) if frame.get('type') == 'control_request'
            and frame['request'].get('subtype') == 'end_session']


def fail_once(session, monkeypatch, kind):
    """The session's next journal write of ``kind`` raises, as a storage error would; every other write goes on."""
    real, failed = session.event, []

    def event(name, detail=None, **raw):
        if name == kind and not failed:
            failed.append(name)
            raise sqlite3.OperationalError(f'Fixture: the {name} write fails.')
        return real(name, detail, **raw)
    monkeypatch.setattr(session, 'event', event)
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
    await until(lambda: writer.done() or writes_naming(host.store, body['intent_cursor']) == 1)
    assert not writer.done(), 'the writer task ended'
    assert any(frame.get('request_id') == body['request_id'] for frame in stdin_frames(process))


async def refused(host, session):
    """A Send to a session that is not ready is refused before anything is written: no accepted receipt, no input
    intent and no native user line."""
    mid = str(uuid.uuid4())
    with pytest.raises(RuntimeError, match='not initialized'):
        await session.send(mid, 'Fixture: must stay blocked.', 'Fixture: must stay blocked.')
    assert host.store.get('receipts', session.sid, mid) is None
    assert host.store.db.execute("SELECT COUNT(*) FROM events WHERE kind='stdin_intent' "
                                 "AND json_extract(detail,'$.message_uuid')=?", (mid,)).fetchone()[0] == 0
    await asyncio.sleep(.3)  # a line the writer had written would have reached the stand-in by now
    assert not [frame for frame in seen(session) if frame.get('uuid') == mid]


@pytest.mark.parametrize('outage', ['revocation-is-journaled', 'revocation-write-fails', 'every-write-fails'])
def test_a_close_revoked_for_a_storage_failure_keeps_the_writer_and_releases_to_ready(tmp_path, monkeypatch, outage):
    """The auditor's reproduction (Audit 3 check 5, P1), ported: a close admitted, storage failing before the writer
    takes it, and the real shared close predicate revoking it. Whether the revocation's journal write then works, fails
    alone, or fails with every write until the release, input is not ended, the writer stays alive, the session stays
    storage-failed through the existing handler (its state is not overwritten with ready), and the release returns it
    to ready (not to an input_closing nothing would finish), where the writer serves again."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            ended, down = [], []
            monkeypatch.setattr(process, 'end_input', lambda: ended.append(True))
            if outage == 'revocation-write-fails':
                fail_once(session, monkeypatch, 'input_close_revoked')
            elif outage == 'every-write-fails':
                for name in ('event', 'put', 'append_bytes'):
                    def broken(*args, _real=getattr(host.store, name), **kwargs):
                        if down:
                            raise sqlite3.OperationalError('Fixture: storage cannot be written.')
                        return _real(*args, **kwargs)
                    monkeypatch.setattr(host.store, name, broken)
            session.close_input()
            down.append(True)
            session.failed_storage(sqlite3.OperationalError('Fixture: storage fails after the close was admitted.'))
            await idle(session, writer)
            assert not writer.done(), 'the writer task ended'
            assert not ended and count(host.store, session.sid, 'stdin_closed') == 0
            assert count(host.store, session.sid, 'input_close_revoked') == (outage == 'revocation-is-journaled')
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
    stdin_closed is journaled (a collected close's evidence after it fails): its input was ended, and the release
    returns it to input_closing. Before that (the predicate's store read, the revocation's record write, stdin_closed
    itself) the close is resolved as its revocation, never re-attempted: the release returns to ready and the writer
    serves. On a pipe a failed stdin_closed comes after the EOF itself, and the CLI exits on that EOF."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            ended, stood = [], write in STOOD
            monkeypatch.setattr(process, 'end_input', lambda: ended.append(True))
            if write in ('stdin_closed', 'process_collected'):
                failed = fail_once(session, monkeypatch, write)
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
            assert count(host.store, session.sid, 'stdin_closed') == stood
            assert count(host.store, session.sid, 'input_close_revoked') == (write == 'the revocation record')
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
    """Item 2: the writer's handler for a write that met a closed pipe journals stdin_uncertain outside its try. That
    journal write failing enters the same failure handling: the writer stays alive, the session is storage-failed, and
    after the release the writer serves again."""
    async def scenario():
        async with piped(tmp_path) as (host, session, process, writer):
            write, broke = process.stdin.write, []

            def closed_pipe(data):
                if not broke:
                    broke.append(data)
                    raise BrokenPipeError('Fixture: the CLI closed its stdin.')
                return write(data)
            monkeypatch.setattr(process.stdin, 'write', closed_pipe)
            failed = fail_once(session, monkeypatch, 'stdin_uncertain')
            body = session.control('get_settings')
            await idle(session, writer)
            assert broke and failed and not writer.done(), 'the writer task ended'
            assert session.infrastructure_error == 'OperationalError'
            assert writes_naming(host.store, body['intent_cursor']) == 0
            session.clear_infrastructure_error(RELEASE)
            await serves(host, session, process, writer)
    asyncio.run(scenario())


@pytest.mark.parametrize('write', ['input_close_revoked', 'stdin_closed', 'the end_session intent'])
def test_a_channel_close_whose_write_fails_keeps_the_writer_and_a_later_close_ends_input_once(
        tmp_path, sync_mode, monkeypatch, write):
    """P1 on the live lane, in either sync mode, with the R2 stand-in: the revocation's journal write failing (storage
    failed after the close's admission), the stdin_closed evidence failing after the end_session was journaled and
    queued, or the end_session's own journaling failing. Each time the writer stays alive, no EOF reaches the CLI (an
    end_session queued before the failure is withheld by the storage guard and never resent), the session is
    storage-failed, and the release returns it to ready: a Send is answered, and a later close admitted the ordinary way
    ends input with exactly one end_session (the failed close's end request is not left standing in its way)."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer = session.tasks[0]
            failed = fail_once(session, monkeypatch, 'stdin_intent' if write == 'the end_session intent' else write)
            session.close_input()
            if write == 'input_close_revoked':
                session.failed_storage(sqlite3.OperationalError('Fixture: storage fails after the close was admitted.'))
            await idle(session, writer)
            await asyncio.sleep(.3)  # an EOF the writer had written would have reached the stand-in by now
            assert failed and not writer.done(), 'the writer task ended'
            assert not end_sessions(session) and session.process.returncode is None
            assert session.infrastructure_error and session.record['state'] == 'infrastructure_error'
            assert session.record['state_before_infrastructure_error'] == 'ready'
            assert count(host.store, session.sid, 'stdin_closed') == 0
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


def test_a_stdin_closed_whose_commit_counts_but_its_sync_fails_stands_as_the_close(tmp_path, monkeypatch):
    """Group sync, the one mode whose commits have a sync hook: stdin_closed commits, then that commit's own sync fails.
    The close is journaled as ended, so it stands, as adoption keeps it (closing only if stdin_closed is journaled,
    never reissued): not revoked and not re-attempted, the writer alive, the session storage-failed, and the release
    returns it to input_closing. Its end_session, queued just before, is withheld by the storage guard, as every input
    queued before a failure is (a channel-lane limit that predates fix ε and is reported with it), so no EOF is ever
    sent twice."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer, hook, real, inside, fired = session.tasks[0], host.store.sync_hook, session.event, [], []

            def event(kind, detail=None, **raw):
                inside.append(kind)
                try:
                    return real(kind, detail, **raw)
                finally:
                    inside.pop()

            def failing_hook(deferred):
                hook(deferred)
                if inside == ['stdin_closed'] and not fired:
                    fired.append(host.store.commit_seq)
                    raise OSError('Fixture: the sync of the stdin_closed commit fails.')
            monkeypatch.setattr(session, 'event', event)
            monkeypatch.setattr(host.store, 'sync_hook', failing_hook)
            session.close_input()
            await idle(session, writer)
            assert fired and not writer.done(), 'the writer task ended'
            assert count(host.store, session.sid, 'stdin_closed') == 1
            assert count(host.store, session.sid, 'input_close_revoked') == 0
            assert session.infrastructure_error == 'OSError'
            assert session.record['state_before_infrastructure_error'] == 'input_closing'
            assert session.record['close_reason'] == 'manual'
            session.clear_infrastructure_error(RELEASE)
            assert session.record['state'] == 'input_closing' and session.writes.empty()
            await asyncio.sleep(.3)
            assert not end_sessions(session)

    previous = syncer.start_override('group')
    try:
        asyncio.run(scenario())
    finally:
        syncer.start_override(previous)


def test_an_ordinary_revocation_and_an_ordinary_close_journal_as_before(tmp_path, sync_mode, monkeypatch):
    """Item 3, green before fix ε and after it: with storage working, a close of a ready session revoked by native work
    after its admission journals input_close_revoked and returns the session to ready with no EOF, through the same
    record update as on 95318504 (the same call, fields and order: clarification 147's ready case); the next close
    journals its authorization, its end_session intent, stdin_closed and the end_session's write in that order, and
    ends input once."""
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
            assert count(host.store, session.sid, 'input_close_revoked') == 1 and not end_sessions(session)
            await send(session, 'hello')
            mark = host.store.db.execute('SELECT MAX(seq) FROM events WHERE sid=?', (session.sid,)).fetchone()[0]
            session.close_input()
            await until(lambda: session.process.returncode is not None)
            kinds = [kind for (kind,) in host.store.db.execute(
                'SELECT kind FROM events WHERE sid=? AND seq>? ORDER BY seq', (session.sid, mark))]
            assert [kind for kind in kinds if kind in CLOSE_KINDS] == list(CLOSE_KINDS)
            assert len(end_sessions(session)) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('case', BLOCKED)
def test_a_close_that_does_not_end_input_leaves_a_launch_blocked_session_blocked(tmp_path, sync_mode, monkeypatch, case):
    """F1 and H4 (Audit 3 check 6, [ap:H9KDJU] and its Report's H4; clarification 147): the auditor's readiness probe,
    ported and turned to the required outcome. An operator close is admitted from a settled launch_blocked session (its
    route unconfirmed: initialize_max_confirmed False, financial_route_attention True), and then does not end input: its
    stdin_closed write fails, it is revoked while storage has failed (its journal working, or failing too), or it is
    revoked by native work with storage working (H4, the ordinary path). The session returns to the readiness its facts
    warrant by adoption's rule, launch_blocked, never ready: the writer stays alive, no close is replayed, and a Send
    creates no accepted receipt, input intent or native user line."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            writer = session.tasks[0]
            session.update(state='launch_blocked', initialize_max_confirmed=False, financial_route_attention=True)
            await refused(host, session)  # blocked before the close, as the host keeps it
            if case == 'stdin_closed fails':
                fail_once(session, monkeypatch, 'stdin_closed')
            elif case == 'revocation write fails':
                fail_once(session, monkeypatch, 'input_close_revoked')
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
            assert count(host.store, session.sid, 'input_close_authorized') == 1  # no close replayed
            assert count(host.store, session.sid, 'stdin_closed') == 0 and session.writes.empty()
            await refused(host, session)
            assert not end_sessions(session) and session.process.returncode is None
    asyncio.run(scenario())
