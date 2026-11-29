"""C1, the rolled-back callback answer (clarification 145 in [ap:BQKQDF]; Audit 3 check 4, Report [ap:7EJDVN]): a hook or
permission answer a read's transaction queued for the writer never reaches the CLI once that transaction rolls back, in
both sync modes and in both orders of the storage release and the writer's next turn, and nothing resends it; the
request is left for its existing recovery. On commit nothing changes: the answer is queued inside its read's own
transaction, as before. Scratch hosts with the R2 stand-in on channels, and a fake pipe process where a test must choose
every read; every budget is the fixture's own."""
import asyncio
import json
import sqlite3
import uuid

import pytest

from claude_headless import syncer
from test_claude_headless_host import until
from test_claude_storage import _fed_session, _line, _read
from test_claude_syncer_group import NS, answers, asked, hosted, launch, seen, send

BEFORE, AFTER = 'released-before-the-writer-resumes', 'released-after-the-writer-withheld-it'


@pytest.fixture(params=['inline', 'group'])
def sync_mode(request):
    previous = syncer.start_override(request.param)
    yield request.param
    syncer.start_override(previous)


def read_request(rid, where):
    """A native can_use_tool request for the Read tool: one the host answers on its own (allow)."""
    return {'type': 'control_request', 'request_id': rid, 'request': {
        'subtype': 'can_use_tool', 'tool_name': 'Read', 'tool_use_id': 'toolu_fixture',
        'input': {'file_path': str(where / 'fixture')}}}


def intents(store, rid):
    return store.db.execute("SELECT COUNT(*) FROM events WHERE kind='stdin_intent' "
                            "AND json_extract(detail,'$.request_id')=?", (rid,)).fetchone()[0]


def writes_naming(store, cursor):
    """The writer's evidence (written or uncertain) naming one intent cursor."""
    return store.db.execute("SELECT COUNT(*) FROM events WHERE kind IN ('stdin_written','stdin_uncertain') "
                            "AND json_extract(detail,'$.intent_cursor')=?", (cursor,)).fetchone()[0]


@pytest.mark.parametrize('order', [BEFORE, AFTER])
def test_a_rolled_back_read_batch_never_forwards_the_callback_answer_it_queued(tmp_path, sync_mode, order):
    """The auditor's reproduction (Audit 3 check 4, C1), ported: the real permission handler inside a real Store.batch
    that rolls back after queuing its answer, then the read's own rollback handling (restore_committed, failed_storage),
    the storage released before the writer's next turn (the reproduction's order) or after the writer has already
    withheld the answer, and the actual writer and stand-in. In either order the answer, whose decision and input intent
    rolled back, never reaches the CLI, and nothing resends it once storage works again."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            if host.syncer is not None:
                await host.syncer.durable(session=session)  # an idle session whose channel bytes are already durable
            rid = str(uuid.uuid4())
            packet = read_request(rid, tmp_path)
            try:
                with host.store.batch(defer_sync=sync_mode == 'group'):
                    cursor = session.event('fixture_callback_frame', {'request_id': rid})
                    session.permission(packet, json.dumps(packet), cursor)
                    raise sqlite3.OperationalError('Fixture: the read batch fails after queuing its callback answer.')
            except sqlite3.Error as error:
                session.restore_committed()
                session.failed_storage(error)
                if order == BEFORE:
                    session.clear_infrastructure_error('Fixture: storage recovers before the writer resumes.')
            await until(lambda: session.writes.empty() and not session.writer_busy)
            if order == AFTER:
                session.clear_infrastructure_error('Fixture: storage recovers after the writer withheld the answer.')
            await asyncio.sleep(.3)  # bytes the writer had written would have reached the stand-in by now
            assert intents(host.store, rid) == 0
            assert host.store.permission(session.sid, session.generation, rid) is None
            assert rid not in answers(session), (
                'The callback answer reached stdin with no committed decision or input intent.')
            assert session.infrastructure_error is None
    asyncio.run(scenario())


@pytest.mark.parametrize('order', [BEFORE, AFTER])
def test_a_read_whose_commit_fails_after_its_hook_answer_was_queued_answers_the_request_once_from_a_commit(
        tmp_path, sync_mode, order, monkeypatch):
    """The same defect through the real read path: the stand-in's hook request is read, decided and its answer queued
    inside that read's transaction, whose commit then fails, so the read rolls back through the reader's own handler.
    Whatever the order of the storage release and the writer's next turn, the CLI gets exactly one answer for the
    request, and that from a committed decision and intent: the rolled-back answer is never written, and the channel
    reader's rewind re-reads the request for its existing recovery (a fresh decision, journaled before it is written)."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            hook = str(uuid.uuid5(NS, f'{session.sid}-1-0'))  # script 1's first request: the hook callback
            event, record_hook = host.store.event, host.store.record_hook
            armed, failed, released = [], [], []

            def arming(sid, generation, kind, detail=None, **raw):
                cursor = event(sid, generation, kind, detail, **raw)
                if kind == 'stdin_intent' and (detail or {}).get('request_id') == hook and not armed:
                    armed.append((cursor, host.store.commit_seq))  # the answer's intent, inside its read's batch
                return cursor

            def failing_commit(sid, record, text):
                # The read's own commit: still inside the transaction the answer's intent was written in.
                if armed and not failed and host.store.depth and host.store.commit_seq == armed[0][1]:
                    failed.append(sid)
                    raise sqlite3.OperationalError("Fixture: the read's commit fails after its hook answer was queued.")
                if record_hook is not None:
                    record_hook(sid, record, text)

            real_failed_storage = session.failed_storage

            def failed_storage(error):
                real_failed_storage(error)
                if failed and not released and order == BEFORE:
                    released.append(True)  # in the reader's own handler: before the writer's next turn
                    session.clear_infrastructure_error('Fixture: storage recovers before the writer resumes.')
            monkeypatch.setattr(host.store, 'event', arming)
            monkeypatch.setattr(host.store, 'record_hook', failing_commit)
            monkeypatch.setattr(session, 'failed_storage', failed_storage)
            mid, _ = await send(session, 'script 1', done=False)
            await until(lambda: failed and session.infrastructure_error is None if order == BEFORE else
                        failed and session.infrastructure_error and session.writes.empty() and not session.writer_busy)
            if order == AFTER:
                session.clear_infrastructure_error('Fixture: storage recovers after the writer withheld the answer.')
            await until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
            assert failed == [session.sid] and hook in [row['request_id'] for row in asked(session)]
            assert answers(session).get(hook) == 1, (
                'The CLI received the answer of a rolled-back read beside the answer its recovery decided.')
            decision = host.store.permission(session.sid, session.generation, hook)
            written = [frame for frame in seen(session) if frame.get('type') == 'control_response'
                       and frame['response']['request_id'] == hook]
            assert written == [json.loads(decision['response_raw'])]
            rolled_back = armed[0][0]
            assert not host.store.db.execute('SELECT COUNT(*) FROM events WHERE seq=?',
                                             (int(rolled_back.rsplit(':', 1)[1]),)).fetchone()[0]
            assert writes_naming(host.store, rolled_back) == 0, 'The writer wrote an input whose intent rolled back.'
            committed = [row[0] for row in host.store.db.execute(
                "SELECT seq FROM events WHERE kind='stdin_intent' AND json_extract(detail,'$.request_id')=?", (hook,))]
            assert len(committed) == 1 and writes_naming(host.store, host.store.cursor(committed[0])) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('batch', ['read', 'end-of-file'])
@pytest.mark.parametrize('order', [BEFORE, AFTER])
def test_either_stdout_transaction_retires_the_answer_it_queued_when_it_rolls_back(tmp_path, monkeypatch, batch, order):
    """Both of the stdout reader's transactions, on the pipe lane with a fake process (the test chooses every read): a
    read's batch, and the end-of-file batch that parses an unterminated last frame. Each decides the request and queues
    its answer, then its next write fails, so it rolls back through the reader's own handler (restore_committed,
    failed_storage). With the storage released before the writer's first turn, or after the writer withheld the
    answer, the answer is never written to stdin."""
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        writer = None
        try:
            rid, event, armed, failed = str(uuid.uuid4()), host.store.event, [], []
            next_kind = 'native_frame' if batch == 'read' else 'stdout_eof'

            def failing(sid, generation, kind, detail=None, **raw):
                if armed and not failed and kind == next_kind:
                    failed.append(kind)
                    raise sqlite3.OperationalError(f'Fixture: the {batch} batch fails after queuing its answer.')
                cursor = event(sid, generation, kind, detail, **raw)
                if kind == 'stdin_intent' and (detail or {}).get('request_id') == rid:
                    armed.append(cursor)
                return cursor
            monkeypatch.setattr(host.store, 'event', failing)
            if order == AFTER:
                writer = asyncio.create_task(session.writer())  # waiting: it takes the answer at its next turn
                await asyncio.sleep(0)
            request = _line(read_request(rid, tmp_path))
            if batch == 'read':
                await _read(process, request + _line({'type': 'system', 'subtype': 'status', 'status': 'fixture'}))
            else:
                await _read(process, request[:-1])  # the last frame, unterminated
                process.stdout.feed_eof()
            await until(lambda: failed and session.infrastructure_error)
            assert armed and failed == [next_kind]
            if order == AFTER:
                await until(lambda: session.writes.empty() and not session.writer_busy)  # withheld at its turn
            session.clear_infrastructure_error('Fixture: storage works again.')
            if writer is None:
                writer = asyncio.create_task(session.writer())  # its first turn comes after the release
            await until(lambda: session.writes.empty() and not session.writer_busy)
            await asyncio.sleep(.05)
            assert rid.encode() not in getattr(process.stdin, 'data', b''), (
                'The answer queued by a rolled-back stdout transaction reached stdin.')
            assert intents(host.store, rid) == 0 and writes_naming(host.store, armed[0]) == 0
            assert host.store.permission(session.sid, session.generation, rid) is None
        finally:
            if writer is not None:
                session.writes.put_nowait(None)
                await asyncio.wait_for(writer, 10)
            process.stdout.feed_eof()
            await task
            host.store.db.close()
    asyncio.run(scenario())


def test_a_committed_callback_answer_is_queued_inside_its_read_and_written_once_as_before(tmp_path, sync_mode,
                                                                                         monkeypatch):
    """Clarification 145's other half, the success path unchanged in either mode: a hook and a permission answer are put
    on the writer's queue inside their read's own open transaction, before its commit, as before; each is written once,
    byte for byte its committed decision, in the order the stand-in asked."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            puts, put = [], session.writes.put_nowait

            def recording(item):
                puts.append((host.store.depth, item))
                return put(item)
            monkeypatch.setattr(session.writes, 'put_nowait', recording)
            await send(session, 'script 1')
            requests = [str(uuid.uuid5(NS, f'{session.sid}-1-{n}')) for n in (0, 1)]  # the hook, then the permission
            queued = [(depth, item) for depth, item in puts if isinstance(item, tuple) and item[2] == 'permission']
            assert [item[3]['request_id'] for _, item in queued] == requests
            assert all(depth > 0 for depth, _ in queued), "an answer was queued outside its read's transaction"
            assert answers(session) == {rid: 1 for rid in requests}
            responses = [frame for frame in seen(session) if frame.get('type') == 'control_response']
            assert responses == [json.loads(host.store.permission(session.sid, session.generation, rid)['response_raw'])
                                 for rid in requests]
            for _, (data, cursor, _, detail) in queued:
                assert data == host.store.permission(session.sid, session.generation,
                                                     detail['request_id'])['response_raw'].encode() + b'\n'
                assert writes_naming(host.store, cursor) == 1
    asyncio.run(scenario())
