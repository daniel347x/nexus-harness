"""Line R1 (contract [ap:8QQOSQ] R1.4, R1.6, R1.7): the Projector as a real child of a served scratch host in file
mode. Forget deletes the rows file's set first and waits for it; a killed Projector is restarted; a deleted rows file is
made again; a frozen Projector fails a forget as today (the marker stays). Events are committed straight to the store
here; the streaming versions of these runs are the rig's."""
import asyncio
import json
import os
import signal
import sqlite3
import time

from claude_headless import projector
from claude_headless.host import Host
from claude_headless.store import private_dir
from test_claude_headless_host import auth, builder, until

SID = '33333333-3333-4333-8333-333333333333'
EID = 'cc-' + SID
ROW_TABLES = ('row_sets', 'rows', 'row_parts', 'row_keys', 'row_diagnostics', 'row_incidents')


def frame(host, n):
    store = host.store
    value = {'type': 'assistant', 'uuid': f'a-{n}', 'session_id': SID,
             'message': {'role': 'assistant', 'id': f'm-{n}', 'content': [{'type': 'text', 'text': f'n {n}'}]}}
    raw = (json.dumps(value) + '\n').encode()
    with store.batch():
        private_dir(store.path(SID, 1, 'stdout').parent)
        offset = store.append_bytes(SID, 1, 'stdout', raw)
        store.event(SID, 1, 'native_frame', {'type': 'assistant'}, 'stdout', offset, len(raw), time.time(), _frame=raw)


def rows_file_count(host, sid=SID):
    path = host.root / 'rows.sqlite3'
    if not path.exists():
        return None
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    try:
        return sum(db.execute(f'SELECT COUNT(*) FROM {table} WHERE sid=?', (sid,)).fetchone()[0] for table in ROW_TABLES)
    finally:
        db.close()


async def served(tmp_path):
    previous = projector.start_override('file')
    try:
        host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
    finally:
        projector.start_override(previous)
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.projector.state == 'serving')
    return host, serving


async def stop(host, serving):
    serving.cancel()
    await asyncio.gather(serving, return_exceptions=True)
    host.store.db.close()
    os.close(host.host_lock)


def tombstone(host):
    host.store.put('sessions', SID, {'native_uuid': SID, 'execution_id': EID, 'generation': 1, 'state': 'exited',
        'owner': 'gone', 'archived': {'at': 1, 'key': 'claude:' + EID, 'by': 'forget'}, 'forget_pending': True})


def test_forget_deletes_the_rows_file_set_first_and_a_killed_projector_comes_back(tmp_path):
    async def run():
        host, serving = await served(tmp_path)
        try:
            for n in range(5):
                frame(host, n)
            await until(lambda: host.rows(EID)['status'] == 'complete' and host.rows(EID)['as_of'] == 5)
            first = host.projector.pid
            os.kill(first, signal.SIGKILL)  # the child this host started, by its own pid
            await until(lambda: host.projector.state == 'serving' and host.projector.pid != first)
            assert host.projector.restarts == 1
            frame(host, 5)
            await until(lambda: host.rows(EID)['as_of'] == 6)
            assert host.store.db.execute('SELECT COUNT(*) FROM row_sets WHERE sid=?', (SID,)).fetchone()[0] == 0
            tombstone(host)
            host.queue_forget(SID)
            await until(lambda: host.forget_status in ('complete', 'failed'))
            assert host.forget_failed == [] and host.forget_done == 1
            assert rows_file_count(host) == 0
            assert host.store.get('sessions', SID).get('forget_pending') is None
            assert host.rows(EID)['rows'] == []
        finally:
            await stop(host, serving)
    asyncio.run(run())


def test_a_deleted_rows_file_is_made_again_and_answers_return_to_complete(tmp_path):
    async def run():
        host, serving = await served(tmp_path)
        try:
            for n in range(4):
                frame(host, n)
            await until(lambda: host.rows(EID)['as_of'] == 4)
            for suffix in ('', '-wal', '-shm'):
                path = host.root / f'rows.sqlite3{suffix}'
                if path.exists():
                    path.unlink()
            head = host.rows(EID)
            # No set anywhere yet, or the one the Projector has already made again: never a row past as_of.
            assert all(row['changed'] <= head['as_of'] for row in head['rows'])
            # Made again with no event of its own, the host running (Audit 2's F2, WorkOrder [ap:P6XFH2] W2 a).
            await until(lambda: host.rows(EID)['status'] == 'complete' and host.rows(EID)['as_of'] == 4)
            assert len(host.rows(EID)['rows']) == 4
            frame(host, 4)
            await until(lambda: host.rows(EID)['status'] == 'complete' and host.rows(EID)['as_of'] == 5)
            assert len(host.rows(EID)['rows']) == 5
        finally:
            await stop(host, serving)
    asyncio.run(run())


def test_a_frozen_projector_fails_a_forget_as_today_and_the_marker_stays(tmp_path, monkeypatch):
    monkeypatch.setattr(projector, 'FORGET_WAIT', 1.0)

    async def run():
        host, serving = await served(tmp_path)
        pid = host.projector.pid
        try:
            frame(host, 0)
            await until(lambda: host.rows(EID)['as_of'] == 1)
            os.kill(pid, signal.SIGSTOP)
            tombstone(host)
            started = time.monotonic()
            host.queue_forget(SID)
            await until(lambda: host.forget_status in ('complete', 'failed'))
            assert host.forget_status == 'failed' and host.forget_failed[0]['error'] == 'TimeoutError'
            assert time.monotonic() - started < 5
            assert host.store.get('sessions', SID)['forget_pending'] is True  # the next start retries
            assert host.store.db.execute('SELECT COUNT(*) FROM events WHERE sid=?', (SID,)).fetchone()[0] == 1
        finally:
            os.kill(pid, signal.SIGCONT)
            await stop(host, serving)
    asyncio.run(run())
