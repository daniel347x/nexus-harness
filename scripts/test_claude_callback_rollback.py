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
                    cursor = host.store.cursor(1)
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
            assert session._permission_decision(rid) is None
            assert rid not in answers(session), (
                'The callback answer reached stdin with no committed decision or input intent.')
            assert session.infrastructure_error is None
    asyncio.run(scenario())


@pytest.mark.parametrize('order', [BEFORE, AFTER])
def test_a_read_whose_commit_fails_after_its_hook_answer_was_queued_answers_the_request_once_from_a_commit(
        tmp_path, sync_mode, order, monkeypatch):
    """Retain the real channel rewind and callback exactly-once proof using direct enqueue and commit seams."""
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            hook = str(uuid.uuid5(NS, f'{session.sid}-1-0'))
            enqueue, record_hook = session.enqueue, host.store.record_hook
            armed, failed, released, queued = [], [], [], []

            def recording(data, kind, detail=None, **options):
                cursor = enqueue(data, kind, detail, **options)
                if kind == 'permission' and (detail or {}).get('request_id') == hook:
                    queued.append((cursor, host.store.depth))
                    if not armed:
                        armed.append((cursor, host.store.commit_seq))
                return cursor

            def failing_commit(sid, record, text):
                if armed and not failed and host.store.depth and host.store.commit_seq == armed[0][1]:
                    failed.append(sid)
                    raise sqlite3.OperationalError('Fixture: the callback read commit failed.')
                if record_hook is not None:
                    record_hook(sid, record, text)

            real_failed_storage = session.failed_storage
            def failed_storage(error):
                real_failed_storage(error)
                if failed and not released and order == BEFORE:
                    released.append(True)
                    session.clear_infrastructure_error('Fixture: storage recovers before the writer resumes.')

            monkeypatch.setattr(session, 'enqueue', recording)
            monkeypatch.setattr(host.store, 'record_hook', failing_commit)
            monkeypatch.setattr(session, 'failed_storage', failed_storage)
            mid, _ = await send(session, 'script 1', done=False)
            await until(lambda: failed and session.infrastructure_error is None if order == BEFORE else
                        failed and session.infrastructure_error and session.writes.empty() and not session.writer_busy)
            if order == AFTER:
                session.clear_infrastructure_error('Fixture: storage recovers after the writer withheld the answer.')
            await until(lambda: (host.store.get('receipts', session.sid, mid) or {}).get('completed'))
            assert failed == [session.sid] and hook in [row['request_id'] for row in asked(session)]
            assert answers(session).get(hook) == 1
            assert len(queued) == 2 and queued[0][0] != queued[1][0]
            assert all(depth > 0 for _, depth in queued)
            decision = session._permission_decision(hook)
            written = [frame for frame in seen(session) if frame.get('type') == 'control_response'
                       and frame['response']['request_id'] == hook]
            assert written == [json.loads(decision['response_raw'])]
            assert hook not in session.record.get('pending_native_requests', {})
    asyncio.run(scenario())


@pytest.mark.parametrize('batch', ['read', 'end-of-file'])
@pytest.mark.parametrize('order', [BEFORE, AFTER])
def test_either_stdout_transaction_retires_the_answer_it_queued_when_it_rolls_back(tmp_path, monkeypatch, batch, order):
    """Both pipe read boundaries retire an answer queued by a rolled-back control projection."""
    async def scenario():
        host, session, process, task = await _fed_session(tmp_path)
        writer = None
        rid, armed, failed = str(uuid.uuid4()), [], []
        enqueue, frame, update = session.enqueue, session.frame, session.update

        def recording(data, kind, detail=None, **options):
            cursor = enqueue(data, kind, detail, **options)
            if kind == 'permission' and (detail or {}).get('request_id') == rid:
                armed.append(cursor)
            return cursor

        def failing_frame(*args, **kwargs):
            if batch == 'read' and armed and not failed:
                failed.append(batch)
                raise sqlite3.OperationalError('Fixture: the read failed after queuing its answer.')
            return frame(*args, **kwargs)

        def failing_update(**values):
            if batch == 'end-of-file' and values.get('stdout_eof') and armed and not failed:
                failed.append(batch)
                raise sqlite3.OperationalError('Fixture: the EOF control write failed.')
            return update(**values)

        monkeypatch.setattr(session, 'enqueue', recording)
        monkeypatch.setattr(session, 'frame', failing_frame)
        monkeypatch.setattr(session, 'update', failing_update)
        try:
            if order == AFTER:
                writer = asyncio.create_task(session.writer())
                await asyncio.sleep(0)
            request = _line(read_request(rid, tmp_path))
            if batch == 'read':
                await _read(process, request + _line({'type': 'system', 'subtype': 'status', 'status': 'fixture'}))
            else:
                await _read(process, request[:-1])
                process.stdout.feed_eof()
            await until(lambda: failed and session.infrastructure_error)
            assert armed and failed == [batch]
            if order == AFTER:
                await until(lambda: session.writes.empty() and not session.writer_busy)
            session.clear_infrastructure_error('Fixture: storage works again.')
            if writer is None:
                writer = asyncio.create_task(session.writer())
            await until(lambda: session.writes.empty() and not session.writer_busy)
            await asyncio.sleep(.05)
            assert rid.encode() not in getattr(process.stdin, 'data', b'')
            assert session._permission_decision(rid) is None
            assert rid not in session.record.get('pending_native_requests', {})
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
            assert responses == [json.loads(session._permission_decision(rid)['response_raw'])
                                 for rid in requests]
            for _, (data, cursor, _, detail) in queued:
                assert data == session._permission_decision(detail['request_id'])['response_raw'].encode() + b'\n'
                assert detail['request_id'] not in session.record.get('pending_native_requests', {})
    asyncio.run(scenario())
