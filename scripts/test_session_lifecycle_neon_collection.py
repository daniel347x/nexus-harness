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

    asyncio.run(scenario())


def test_u3_explicit_close_releases_the_registered_owner(feed):
    async def scenario():
        record = execution()
        eid = put(feed, record)
        feed.host.changed = asyncio.Event()
        native = Native(feed, record, None, None)
        native.process = SimpleNamespace(returncode=None)
        feed.sessions[native.sid] = native
        called = []

        async def close():
            called.append('native close')
            record.update(owner='gone', owner_evidence={'process_absent': True, 'lock_held': False})
            native.save()

        native.close = close
        answer = await feed.close(eid)
        assert called == ['native close']
        assert answer['closed'] and not answer['already_gone'] and not answer['timed_out']
        assert native.sid not in feed.sessions
        assert feed.store.agy_get('execution', native.sid)['state'] == 'closed'

    asyncio.run(scenario())


def test_u3_timed_out_close_keeps_closing_and_refuses_send(feed):
    async def scenario():
        record = execution()
        eid = put(feed, record)
        feed.host.changed = asyncio.Event()
        native = Native(feed, record, None, None)
        native.process = SimpleNamespace(returncode=None)
        feed.sessions[native.sid] = native

        async def close():
            # Exercise the owner's TimeoutError branch without a clock budget,
            # a real process, or a sleeping test.
            raise TimeoutError('Synthetic native close did not finish.')

        native.close = close
        answer = await feed.close(eid)
        assert answer['timed_out'] and not answer['closed']
        assert record['state'] == 'closing' and record['close_timed_out']
        assert feed.sessions[native.sid] is native
        before = feed.store.agy_version()
        with pytest.raises(SendBusy, match='closing'):
            await native.send(1, str(uuid.uuid4()), 'Fixture input.', 'Fixture input.', only_if_idle=True)
        assert feed.store.agy_version() == before
        assert feed.store.agy_records('receipt', native.sid) == []

    asyncio.run(scenario())


def test_u3_failed_setup_without_a_spawn_keeps_the_registry_and_setup_task(feed):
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
        assert native.process is None and native.tasks == []
        assert native.ready.is_set() and task.done()
        assert record['state'] == 'setup failed' and record['owner'] == 'owned'
        assert record['terminal_error'] == {
            'category': 'runtime', 'message': 'RuntimeError: Synthetic setup failure before spawn.'}
        assert feed.sessions[native.sid] is native
        assert feed.setup_tasks[native.sid] is task
        assert feed.store.agy_get('execution', native.sid)['state'] == 'setup failed'

    asyncio.run(scenario())


def test_u3_natural_exit_keeps_native_registered_until_runtime_close(feed, tmp_path, monkeypatch):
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

        native.process = SimpleNamespace(wait=wait)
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
            assert feed.sessions[native.sid] is native
            retained = list(feed.store.db.execute(
                'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?',
                (native.sid,)))
            result = await feed.close(eid, generation=1)
            assert result['closed'] and result['already_gone'] and not result['timed_out']
            assert native.sid not in feed.sessions
            assert list(feed.store.db.execute(
                'SELECT kind, record_key, body FROM agy_records WHERE host_uuid=?',
                (native.sid,))) == retained
            assert (run / 'owner.lock').exists()
        finally:
            if native.lock_fd is not None:
                os.close(native.lock_fd)

    asyncio.run(scenario())
