"""U3 of [ap:E7O4O0] rev 1.1, section 8.1: coverage and every terminal path.

Sections 4.2, 4.5, 4.6 and 7.2 propose changing these exact current behaviors.
All process and collector peers below are doubles; no session is launched.
"""
import asyncio
import fcntl
import os
import uuid
from types import SimpleNamespace

import pytest

from claude_headless import collection, host
from claude_headless.antigravity import Native
from claude_headless.host import Host, SendBusy
from test_agy_feed import execution, feed, put  # noqa: F401


def test_u3_lifecycle_tick_checks_only_the_claude_registry(feed, monkeypatch):
    async def scenario():
        checked = []
        claude = SimpleNamespace(sid='fixture Claude', process=SimpleNamespace(returncode=None))
        neon = SimpleNamespace(sid='fixture Neon', process=SimpleNamespace(returncode=None))
        feed.sessions[neon.sid] = neon

        async def collect(owner, session):
            checked.append(session)

        async def maintain():
            return None

        owner = SimpleNamespace(
            stopping=False, store=SimpleNamespace(inventory=None, keep_live=lambda: None),
            catalog=None, sessions={claude.sid: claude}, antigravity=feed,
            channel_storage_tick=lambda: None, maintain_working_store=maintain,
            monotonic=lambda: 10, next_observer_publish=20, next_orphan_check=20,
            next_collection=0, collection_cadence=180, collection_tasks={},
            collection_finished=lambda session, done: None,
        )
        monkeypatch.setattr(collection, 'collect_session', collect)
        await Host.lifecycle_tick(owner)
        await asyncio.gather(*owner.collection_tasks.values())
        assert checked == [claude]
        assert set(owner.collection_tasks) == {claude.sid}
        assert feed.sessions == {neon.sid: neon}
        assert owner.next_collection == 190
        feed.sessions.clear()  # the double has no I/O tasks; stop the real observer the tick may have started
        await feed.stop()

    asyncio.run(scenario())


def test_u3_explicit_close_releases_the_registered_owner(feed, tmp_path, monkeypatch):
    async def scenario():
        from claude_headless import close_task
        from test_neon_close_task import native as make_native
        session, calls = make_native(feed, monkeypatch, tmp_path)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))
        answer = await feed.close(session.record['execution_id'])
        assert calls == ['session/close']
        assert answer['closed'] and not answer['timed_out'] and 'state' not in answer
        assert session.sid not in feed.sessions
        assert feed.store.agy_get('execution', session.sid)['state'] == 'closed'

    asyncio.run(scenario())


def test_u3_timed_out_close_keeps_closing_and_refuses_send(feed, tmp_path, monkeypatch):
    """Flipped on purpose by P2 §4.3 / H2.3: only the caller times out; the host finishes the close."""
    async def scenario():
        from claude_headless import close_task
        from test_neon_close_task import native as make_native
        native, calls = make_native(feed, monkeypatch, tmp_path)
        record = native.record
        leave = asyncio.Event()

        async def rpc(method, params):
            calls.append(method)
            await leave.wait()
            return {}

        native.rpc = rpc
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (native.process.exit() or True))
        answer = await feed.close(record['execution_id'], timeout=.001)
        assert answer['timed_out'] and not answer['closed']
        assert record['state'] == 'closing' and record['close']['timed_out']
        assert feed.sessions[native.sid] is native
        before = feed.store.agy_version()
        with pytest.raises(SendBusy, match='closing'):
            await native.send(1, str(uuid.uuid4()), 'Fixture input.', 'Fixture input.', only_if_idle=True)
        assert feed.store.agy_version() == before
        assert feed.store.agy_records('receipt', native.sid) == []
        task = feed.close_tasks[native.sid]
        leave.set()
        await task
        assert record['close']['state'] == 'closed'
        assert native.sid not in feed.sessions and calls == ['session/close']

    asyncio.run(scenario())


def test_u3_failed_setup_without_a_spawn_releases_the_generation(feed):
    """P2 rev 2.4: failed setup owns its terminal act too, even before a frontend exists."""
    async def scenario():
        record = execution(state='registered', setup_complete=False, choices={'verified': False})
        put(feed, record)
        feed.host.changed = asyncio.Event()
        feed.host.syncer = None
        native = Native(feed, record, None, None)
        feed.sessions[native.sid] = native

        def fail_before_spawn(record, binding):
            raise RuntimeError('Synthetic setup failure before spawn.')

        feed.builder = fail_before_spawn
        task = asyncio.create_task(native.setup())
        feed.setup_tasks[native.sid] = task
        await task
        closing = feed.close_tasks.get(native.sid)
        if closing:
            await closing
        assert native.process is None and native.tasks == []
        assert native.ready.is_set() and task.done()
        assert record['state'] == 'closed' and record['owner'] == 'gone'
        assert record['terminal_error'] == {
            'category': 'runtime', 'message': 'RuntimeError: Synthetic setup failure before spawn.'}
        assert native.sid not in feed.sessions
        assert record['close']['finished_by'] == 'no_process'
        assert record['close']['decider']['ref'] == 'setup_failed'
        assert feed.store.agy_get('execution', native.sid)['state'] == 'closed'

    asyncio.run(scenario())


def test_u3_natural_exit_keeps_native_registered_until_runtime_close(feed, tmp_path, monkeypatch):
    """Flipped on purpose by P2 §4.9 / H2.3: natural exit releases without an operator close."""
    async def scenario():
        run = tmp_path / 'fixture generation'
        run.mkdir()
        fd = os.open(run / 'owner.lock', os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record = execution(
            run_dir=str(run), pid=123456,
            process_witness={'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'})
        eid = put(feed, record)
        feed.host.changed = asyncio.Event()
        native = Native(feed, record, None, fd)
        feed.sessions[native.sid] = native
        drained = []

        async def drain(label):
            drained.append(label)

        async def wait():
            return 0

        native.process = SimpleNamespace(wait=wait, returncode=0)
        native.tasks = [None, asyncio.create_task(drain('stdout')),
                        asyncio.create_task(drain('stderr'))]
        monkeypatch.setattr(host, 'witness', lambda pid: None)
        try:
            await native.exited()
            assert set(drained) == {'stdout', 'stderr'}
            assert native.lock_fd is None
            assert record['owner'] == 'gone' and record['exit_code'] == 0
            assert record['owner_evidence']['process_absent'] is True
            assert record['owner_evidence']['lock_held'] is False
            assert native.sid not in feed.sessions
            assert record['release']['outstanding'] == [] and record['release']['released_at'] is not None
            retained = list(feed.store.db.execute(
                'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?',
                (native.sid,)))
            result = await feed.close(eid, generation=1)
            assert result['closed'] and not result['timed_out']
            assert native.sid not in feed.sessions
            assert list(feed.store.db.execute(
                'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?',
                (native.sid,))) == retained
            assert (run / 'owner.lock').exists()
        finally:
            if native.lock_fd is not None:
                os.close(native.lock_fd)

    asyncio.run(scenario())
