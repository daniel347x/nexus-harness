"""P2 H2.3: the host owns an admitted close, its census and its generation's release."""
import asyncio
import copy
import hashlib
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from claude_headless import census, close_task, host
from claude_headless.antigravity import Native
from test_agy_feed import execution, feed, put  # noqa: F401


PROOF = {'pid': 424242, 'start_ticks': '12345', 'boot_id': 'fixture boot'}


class Process:
    def __init__(self):
        self.pid, self.returncode = PROOF['pid'], None
        self.gone = asyncio.Event()
        self.stdin = SimpleNamespace(close=lambda: None)
        self.readers_closed = False

    async def wait(self):
        await self.gone.wait()
        return self.returncode

    def exit(self):
        self.returncode = 0
        self.gone.set()

    def close_readers(self):
        self.readers_closed = True


def native(feed, monkeypatch, tmp_path):
    record = execution(process_witness=copy.deepcopy(PROOF), pid=PROOF['pid'], run_dir=str(tmp_path),
                       labels={'kind': 'seat'}, schedule_scan={'requests': {}, 'prefix_through': -1},
                       schedule_denied=[],
                       turned_generation=1)
    put(feed, record)
    feed.host.changed, feed.host.syncer = asyncio.Event(), None
    session = Native(feed, record, None, None)
    session.process = Process()
    feed.sessions[session.sid] = session
    calls = []

    async def rpc(method, params):
        calls.append(method)
        return {}

    session.rpc = rpc
    monkeypatch.setattr(host, 'witness', lambda pid: PROOF if session.process.returncode is None else None)
    monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
        'processes': [], 'defunct_children': [], 'lock_holders': []})
    monkeypatch.setattr(census, 'end_orphans', lambda record: [])
    return session, calls


def test_a_caller_timeout_does_not_cancel_the_host_close(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        entered, leave = asyncio.Event(), asyncio.Event()

        async def rpc(method, params):
            calls.append(method)
            entered.set()
            await leave.wait()
            return {}

        session.rpc = rpc
        signals = []

        def send_signal(proof, sig):
            signals.append(sig)
            session.process.exit()
            return True

        monkeypatch.setattr(close_task, '_signal', send_signal)
        answer = await feed.close(session.record['execution_id'], timeout=.001)
        assert entered.is_set()
        assert answer['timed_out'] and not answer['closed']
        assert answer['close']['state'] == 'closing' and 'state' not in answer
        with pytest.raises(host.SendBusy, match='closing'):
            await session.send(1, '00000000-0000-4000-8000-000000000003', 'Input.', 'Input.')
        task = feed.close_tasks[session.sid]
        assert not task.cancelled()
        second = await feed.close(session.record['execution_id'], timeout=.001)
        assert second['close']['state'] == 'closing' and calls == ['session/close']
        leave.set()
        await task
        assert session.record['close']['state'] == 'closed'
        assert session.record['close']['decider']['kind'] == 'unknown'
        assert session.record['close']['finished_by'] == 'sigterm'
        assert signals == [signal.SIGTERM]
        assert session.sid not in feed.sessions
        assert session.record['release']['outstanding'] == []
        assert session.process.readers_closed
    asyncio.run(scenario())


@pytest.mark.parametrize('survives_kill', [False, True])
def test_the_host_escalates_once_then_waits_without_more_signals(feed, monkeypatch, tmp_path, survives_kill):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        waits, signals = [], []
        original = close_task._wait_exit

        async def wait_exit(owner, session, seconds):
            waits.append(seconds)
            return session.process.returncode is not None

        def send_signal(proof, sig):
            signals.append(sig)
            if sig == signal.SIGKILL and not survives_kill:
                session.process.exit()
            return True

        monkeypatch.setattr(close_task, '_wait_exit', wait_exit)
        monkeypatch.setattr(close_task, '_signal', send_signal)
        task = close_task.start(feed, session)
        for _ in range(1000):
            await asyncio.sleep(.001)
            if task.done() or any(i['reason'] == 'close_stuck' for i in session.record.get('items', [])):
                break
        assert signals == [signal.SIGTERM, signal.SIGKILL]
        assert waits[:2] == [10, 10]
        if survives_kill:
            assert session.record['close']['state'] == 'closing'
            assert len([i for i in session.record['items'] if i['reason'] == 'close_stuck']) == 1
            assert not task.done()
            session.process.exit()
        await task
        assert session.record['close']['state'] == 'closed'
        assert session.sid not in feed.sessions
        monkeypatch.setattr(close_task, '_wait_exit', original)
    asyncio.run(scenario())


def test_a_reentered_close_never_reissues_the_rpc(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))
        await close_task.start(feed, session, first_step='terminate')
        assert calls == []
        assert session.record['close']['state'] == 'closed'
    asyncio.run(scenario())


def test_a_changed_start_witness_receives_no_signal(monkeypatch):
    monkeypatch.setattr(host, 'witness', lambda pid: {**PROOF, 'start_ticks': '999'})
    monkeypatch.setattr(close_task.os, 'kill', lambda *a: pytest.fail('A reused pid was signalled.'))
    assert close_task._signal(PROOF, signal.SIGTERM) is False


def test_census_matches_the_hash_not_a_pid_tree(tmp_path, monkeypatch):
    proc = tmp_path / 'proc'
    proc.mkdir()
    binding = 'A private fixture binding'
    for pid, value in ((101, binding), (102, 'another binding')):
        folder = proc / str(pid)
        folder.mkdir()
        (folder / 'environ').write_bytes(b'AGY_CONTEXT_BINDING=' + value.encode() + b'\0OTHER=value\0')
        (folder / 'stat').write_text(f'{pid} (fixture command) S 1 ' + '0 ' * 17 + '12345 0')
    monkeypatch.setattr(census, 'PROC', proc)
    result = census.by_binding(hashlib.sha256(binding.encode()).hexdigest(), env_name='AGY_CONTEXT_BINDING')
    assert [row['pid'] for row in result['processes']] == [101]
    assert binding not in repr(result)


def test_cancelling_the_caller_during_durability_still_starts_the_close(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        in_fence, durable = asyncio.Event(), asyncio.Event()

        async def fence():
            in_fence.set()
            await durable.wait()

        session.durable = fence
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))
        caller = asyncio.create_task(feed.close(session.record['execution_id']))
        await in_fence.wait()
        assert session.command_lock.locked() and calls == []
        caller.cancel()
        durable.set()
        with pytest.raises(asyncio.CancelledError):
            await caller
        task = feed.close_tasks.get(session.sid)
        if task:
            await asyncio.wait_for(asyncio.shield(task), 2)
        assert calls == ['session/close'] and session.record['close']['state'] == 'closed'
    asyncio.run(scenario())


def test_natural_exit_during_the_fence_skips_rpc_and_signals(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)

        async def fence():
            session.process.exit()

        session.durable = fence
        monkeypatch.setattr(close_task, '_signal', lambda *a: pytest.fail('An exited frontend was signalled.'))
        answer = await feed.close(session.record['execution_id'])
        assert answer['closed'] and calls == []
        assert answer['close']['finished_by'] == 'natural_exit'
    asyncio.run(scenario())


def test_a_forced_unknown_owner_uses_witnesses_and_not_the_rpc(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        session.record['owner'] = 'unknown'
        session.save()
        feed.sessions.pop(session.sid)
        with pytest.raises(host.SendBusy, match='owner'):
            await feed.close(session.record['execution_id'])
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))
        answer = await feed.close(session.record['execution_id'], force=True, authority='Fixture operator')
        assert answer['closed'] and calls == []
        assert answer['card']['process']['absence_proved']
    asyncio.run(scenario())


def test_an_absent_unknown_frontend_is_never_force_closed(feed, monkeypatch, tmp_path):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        session.record['owner'] = 'unknown'
        session.save()
        feed.sessions.pop(session.sid)
        session.process.exit()
        monkeypatch.setattr(close_task, '_signal', lambda *a: pytest.fail('An absent frontend was forced.'))
        with pytest.raises(host.SendBusy, match='absent'):
            await feed.close(session.record['execution_id'], force=True, authority='Fixture operator')
        assert not feed.close_tasks
    asyncio.run(scenario())


def test_census_ends_only_confirmed_binding_orphans(monkeypatch):
    rows = [{'pid': 101, 'start_ticks': '123', 'state': 'S'}]
    record = {'host_uuid': 'fixture', 'context_binding_hash': 'hash', 'pid': PROOF['pid'],
              'process_witness': PROOF}
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    monkeypatch.setattr(census, 'snapshot', lambda record: {'processes': rows, 'lock_holders': [
        {'pid': 101, 'binding': True}, {'pid': 102, 'binding': False}], 'defunct_children': []})
    alive = {101: dict(rows[0])}
    monkeypatch.setattr(census, '_stat', lambda pid: alive.get(pid))
    monkeypatch.setattr(census, '_bound', lambda pid, *a: pid == 101)
    signals = []

    def kill(pid, sig):
        signals.append((pid, sig))
        alive.pop(pid, None)

    monkeypatch.setattr(census.os, 'kill', kill)
    assert census.end_orphans(record) == [{'pid': 101, 'start_ticks': '123', 'outcome': 'ended'}]
    assert signals == [(101, signal.SIGTERM)]
    alive[101] = {**rows[0], 'start_ticks': '999'}
    assert census.end_orphans(record) == []
    assert signals == [(101, signal.SIGTERM)]  # no signal to a reused pid or an unbound lock holder


def test_a_defunct_child_is_reaped_only_after_an_hour_and_without_a_live_transport(monkeypatch):
    row = {'pid': 101, 'start_ticks': '123', 'state': 'Z', 'ppid': census.os.getpid(), 'age_s': 3601}
    monkeypatch.setattr(census, '_stat', lambda pid: row)
    reaped = []
    monkeypatch.setattr(census.os, 'waitpid', lambda pid, flags: (reaped.append(pid) or (pid, 0)))
    assert census.reap_defunct([row], live_pids=[101]) == []
    assert census.reap_defunct([{**row, 'age_s': 3599}]) == []
    assert census.reap_defunct([row]) == [101] and reaped == [101]


@pytest.mark.parametrize('branch', ['preload', 'other'])
def test_every_spawned_setup_failure_hands_off_at_terminate(feed, monkeypatch, tmp_path, branch):
    async def scenario():
        from claude_headless import antigravity
        session, calls = native(feed, monkeypatch, tmp_path)
        process = session.process
        session.process = None
        session.record.update(cwd=str(tmp_path), snapshots=[], prompt_sha256='fixture', setup_complete=False)
        feed.builder = lambda record, binding: {'argv': ['fixture'], 'env': {}, 'safe': {'transport': 'pipes'}}

        async def spawn(*args, **kwargs):
            return process

        async def no_io():
            return None

        async def rpc(method, params, **kwargs):
            calls.append(method)
            if method == 'initialize':
                return {'agentCapabilities': {'_meta': {'antigravity': {'systemPrompt': {
                    'append': branch == 'preload'}}}}}
            if method == 'session/new':
                return {'sessionId': session.record['native_session_id']}
            pytest.fail('A failed setup sent a close RPC instead of entering terminate.')

        monkeypatch.setattr(antigravity.channels, 'spawn_pipes', spawn)
        monkeypatch.setattr(antigravity, 'mcp_preload_outcome', lambda record: {
            'state': 'failed', 'reason': 'Fixture MCP preload failed.'})
        session.start_io, session.rpc = no_io, rpc
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (process.exit() or True))
        await session.setup()
        task = feed.close_tasks.get(session.sid)
        if task:
            await asyncio.wait_for(asyncio.shield(task), 2)
        assert process.returncode == 0 and session.sid not in feed.sessions
        assert session.record['close']['state'] == 'closed'
        assert session.record['close']['decider']['ref'] == 'setup_failed'
        assert session.record['start_failure']['closed']
        assert 'session/close' not in calls
    asyncio.run(scenario())


@pytest.mark.parametrize('reason', ['setup_failed', 'reconstruct'])
def test_reconstruct_only_marks_the_close_until_the_post_serve_act(feed, monkeypatch, tmp_path, reason):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        process = session.process
        record = session.record
        record['state'] = 'setup failed' if reason == 'setup_failed' else 'closing'
        if reason == 'setup_failed':
            record['start_failure'] = {'closed': False}
        else:
            record['close'] = {'state': 'closing', 'generation': 1}
        session.save()
        feed.sessions.pop(session.sid)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (process.exit() or True))
        feed.reconstruct(record)
        adopted = feed.sessions[session.sid]
        assert record['close_pending'] == reason and not adopted.ready.is_set()
        assert not feed.close_tasks and process.returncode is None
        with pytest.raises(host.SendBusy, match='closing'):
            await adopted.send(1, '00000000-0000-4000-8000-000000000004', 'Input.', 'Input.')
        feed.host.server = None

        async def idle_publisher():
            await asyncio.Event().wait()

        async def no_background_work(*args):
            return None

        feed.card_publisher = idle_publisher
        feed._observer_spawn = no_background_work
        feed.scan_schedule_prefix = no_background_work
        await feed.start()
        try:
            if reason == 'reconstruct':
                task = feed.close_tasks[session.sid]
                assert not task.done() and process.returncode is None
            else:
                assert not feed.close_tasks  # failed setup is handed to the paced collector after serve
                task = None
            feed.host.server = SimpleNamespace()
            close_task.served(feed.host)
            task = task or close_task.start(feed, adopted, first_step='terminate')
            await asyncio.wait_for(asyncio.shield(task), 2)
            assert record['close']['state'] == 'closed' and session.sid not in feed.sessions
            assert calls == []
        finally:
            await feed.stop()
    asyncio.run(scenario())


def test_release_stuck_is_one_item_and_ends_when_the_entry_releases(feed, monkeypatch, tmp_path):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        session.process.exit()
        session.record.update(owner='gone', exited_at=0)
        close_task.begin_release(feed, session)
        session._release_drained = True

        def stuck():
            raise OSError('A fixture reader has not released.')

        session.process.close_readers = stuck
        close_task.release_tick(feed)
        close_task.release_tick(feed)
        opened = [row for row in session.record['items'] if row['reason'] == 'release_stuck']
        assert len(opened) == 1 and opened[0]['detail']['outstanding'] == ['readers']
        session.process.close_readers = lambda: None
        close_task.release_tick(feed)
        assert session.record['release']['released_at'] is not None
        assert session.record['items'][0]['disposed']['how'] == 'cause_gone'
    asyncio.run(scenario())


def test_terminate_by_witness_includes_a_bound_lock_holder(feed, monkeypatch, tmp_path):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        session.record.update(owner='unknown', context_binding_hash='fixture hash')
        session.save()
        feed.sessions.pop(session.sid)
        child = {'pid': 101, 'start_ticks': '888', 'state': 'S', 'command': 'bound helper'}
        live, signals = {101: child}, []
        monkeypatch.setattr(census, 'by_binding', lambda *a, **k: {
            'processes': list(live.values()), 'defunct_children': [],
            'lock_holders': [{'pid': 101, 'binding': True}] if live else []})
        monkeypatch.setattr(census, '_stat', lambda pid: live.get(pid))

        def frontend(proof, sig):
            signals.append((proof['pid'], sig))
            session.process.exit()
            return True

        def bound(row, binding_hash, env_name, sig):
            assert (binding_hash, env_name) == ('fixture hash', 'AGY_CONTEXT_BINDING')
            signals.append((row['pid'], sig))
            live.pop(row['pid'])
            return True

        monkeypatch.setattr(close_task, '_signal', frontend)
        monkeypatch.setattr(census, '_signal_bound', bound)
        answer = await feed.close(session.record['execution_id'], force=True, authority='Fixture operator')
        assert answer['closed'] and answer['card']['process']['absence_proved']
        assert signals == [(PROOF['pid'], signal.SIGTERM), (101, signal.SIGTERM)]
    asyncio.run(scenario())


def test_the_census_ends_an_orphan_holding_an_absent_frontends_lock(tmp_path):
    """The agy-b4b70b5c shape, with an owned Python child rather than a real Neon seat."""
    from claude_headless.antigravity import owner_evidence
    lock, marker = tmp_path / 'owner.lock', tmp_path / 'locked'
    binding = secrets.token_urlsafe(32)
    child_code = (
        'import fcntl, os, pathlib, sys, time\n'
        'fd = os.open(sys.argv[1], os.O_CREAT | os.O_RDWR, 0o600)\n'
        'fcntl.flock(fd, fcntl.LOCK_EX)\n'
        'pathlib.Path(sys.argv[2]).touch()\n'
        'time.sleep(60)\n')
    process = subprocess.Popen([sys.executable, '-c', child_code, str(lock), str(marker)],
        env={**os.environ, 'AGY_CONTEXT_BINDING': binding})
    record = {'host_uuid': 'fixture', 'generation': 1, 'run_dir': str(tmp_path), 'pid': 2 ** 30,
              'process_witness': {**PROOF, 'pid': 2 ** 30},
              'context_binding_hash': hashlib.sha256(binding.encode()).hexdigest()}
    try:
        until = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < until:
            time.sleep(.01)
        assert marker.exists()
        before = census.snapshot(record)
        assert any(row['pid'] == process.pid for row in before['processes'])
        assert any(row['pid'] == process.pid and row['binding'] for row in before['lock_holders'])
        assert owner_evidence(record)['lock_held'] is True
        outcomes = census.end_orphans(record)
        process.wait(timeout=3)
        assert outcomes == [{'pid': process.pid, 'start_ticks': before['processes'][0]['start_ticks'],
                             'outcome': 'ended'}]
        evidence = owner_evidence(record)
        assert evidence['process_absent'] and evidence['lock_held'] is False
        assert census.snapshot(record)['processes'] == []
    finally:
        if process.poll() is None:
            process.terminate()
        process.wait(timeout=3)


def test_an_unwitnessed_abandoned_generation_signals_nothing(feed, monkeypatch, tmp_path):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        session.process = None
        session.record.update(process_witness=None, pid=None, close_pending='abandoned')
        monkeypatch.setattr(close_task, '_alive', lambda record: False)
        monkeypatch.setattr(close_task, '_signal', lambda *a: pytest.fail('An unwitnessed process was signalled.'))
        await close_task.start(feed, session, first_step='terminate')
        assert session.record['close']['state'] == 'closed'
        assert session.record['close']['finished_by'] == 'abandoned'
        assert session.record['close']['decider']['ref'] == 'abandoned' and calls == []
    asyncio.run(scenario())


def test_a_prior_generation_finishes_release_without_overwriting_the_resume(feed, monkeypatch, tmp_path):
    async def scenario():
        from claude_headless.card_writer import neon_card
        from session_card import item
        old, _ = native(feed, monkeypatch, tmp_path)
        old.process.exit()
        old.record.update(owner='gone', exited_at=0)
        close_task.begin_release(feed, old)
        old._release_drained = True

        def stuck():
            raise OSError('A fixture reader is still held.')

        old.process.close_readers = stuck
        close_task.release_tick(feed)
        record = copy.deepcopy(old.record)
        record.update(generation=2, owner='owned', state='ready',
                      close={'state': 'none', 'generation': 2}, last_input_uuid='new input')
        record['items'].append(item(record['execution_id'], 2, 'work_cut_by_close', raised_at=10))
        put(feed, record)
        resumed = Native(feed, record, None, None)
        feed.sessions[resumed.sid] = resumed
        close_task.release_tick(feed)
        assert neon_card(record, source={})['process']['unreleased_generations'] == 1
        old.process.close_readers = lambda: None
        close_task.release_tick(feed)
        stored = feed.store.agy_get('execution', old.sid)
        assert (stored['generation'], stored['owner'], stored['state'], stored['last_input_uuid']) == (
            2, 'owned', 'ready', 'new input')
        assert stored['close']['state'] == 'none'
        assert neon_card(record, source={})['process']['unreleased_generations'] == 0
        assert any(row['reason'] == 'work_cut_by_close' for row in stored['items'])
        assert feed.sessions[resumed.sid] is resumed
    asyncio.run(scenario())


@pytest.mark.parametrize('protection', [True, False], ids=['after serve', 'negative control'])
def test_an_exited_adopted_frontend_waits_for_serve_before_the_census(feed, monkeypatch, tmp_path, protection):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        session.adopted = True
        feed.host.server = None
        session.process.exit()
        checked = []

        def snapshot(*args, **kwargs):
            checked.append('census')
            return {'processes': [], 'defunct_children': [], 'lock_holders': []}

        monkeypatch.setattr(census, 'by_binding', snapshot)
        if not protection:
            async def removed(owner, session):
                return None
            monkeypatch.setattr(close_task, '_after_serve', removed)
        task = asyncio.create_task(session.exited())
        for _ in range(1000):
            if getattr(feed.host, '_lifecycle_served', None) is not None or checked:
                break
            await asyncio.sleep(.001)
        if protection:
            assert not checked, 'The census ran before the host bound its listener.'
            assert not task.done()
            assert session.record['state'] == 'closing' and session.record['close']['state'] == 'closing'
        else:
            with pytest.raises(AssertionError, match='before the host bound'):
                assert not checked, 'The census ran before the host bound its listener.'
        feed.host.server = SimpleNamespace()
        close_task.served(feed.host)
        await asyncio.wait_for(asyncio.shield(task), 2)
        assert checked and session.sid not in feed.sessions
    asyncio.run(scenario())


def test_a_fresh_generation_without_first_input_gets_known_work_and_closes_idle(tmp_path):
    """A successful setup must not need a user turn or a state read to establish its initial work facts."""
    from test_agy_runtime import Harness, until

    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            await until(lambda: session.record['tasks']['coverage'] == 'complete'
                        and session.record.get('wake_pending') is False)
            assert not session.record.get('last_input_uuid')
            answer = await rig.host.antigravity.close(session.record['execution_id'])
            assert answer['closed'] and session.sid not in rig.host.antigravity.sessions
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_native_prompt_stamps_turned_generation_when_admitted(feed, monkeypatch, tmp_path):
    """P2 rev 2.6 §6 H2.2: Native.prompt stamps turned_generation at admission before ACP prompt RPC, never when unadmitted."""
    async def scenario():
        # Unadmitted prompt (setup not complete) must not stamp turned_generation.
        session, _ = native(feed, monkeypatch, tmp_path)
        session.record.update(setup_complete=False, turned_generation=None,
                              hook_coverage={'state': 'unknown', 'counts': {}})
        session.save()
        session.ready.set()
        mid_unadmitted = '00000000-0000-4000-8000-000000000101'
        feed.store.agy_put('receipt', session.sid, {
            'message_uuid': mid_unadmitted, 'generation': 1, 'rpc_id': 'rpc-unadmitted',
            'submitted': 'Unadmitted.', 'admitted': False, 'status': 'accepted'}, mid_unadmitted)
        await session.prompt(mid_unadmitted)
        assert session.record['turned_generation'] is None
        assert feed.store.agy_get('execution', session.sid)['turned_generation'] is None

        # Admitted prompt on generation 1 stamps turned_generation=1 before the RPC even returns, with zero hooks.
        seen_at_rpc = []

        async def rpc(method, params, **kwargs):
            if method == 'session/prompt':
                seen_at_rpc.append((
                    session.record['turned_generation'],
                    feed.store.agy_get('execution', session.sid)['turned_generation'],
                ))
            return {}

        session.rpc = rpc
        session.record.update(setup_complete=True, owner='owned', turned_generation=None)
        session.save()
        mid1 = '00000000-0000-4000-8000-000000000102'
        feed.store.agy_put('receipt', session.sid, {
            'message_uuid': mid1, 'generation': 1, 'rpc_id': 'rpc-gen1',
            'submitted': 'First input.', 'admitted': False, 'status': 'accepted'}, mid1)
        await session.prompt(mid1)
        assert seen_at_rpc == [(1, 1)]
        assert session.record['turned_generation'] == 1
        assert feed.store.agy_get('execution', session.sid)['turned_generation'] == 1

        # Resumed generation 2 advances turned_generation from 1 to 2 at Native.prompt.
        session.record.update(generation=2, turned_generation=1, active_response=None)
        session.save()
        mid2 = '00000000-0000-4000-8000-000000000103'
        feed.store.agy_put('receipt', session.sid, {
            'message_uuid': mid2, 'generation': 2, 'rpc_id': 'rpc-gen2',
            'submitted': 'Second generation input.', 'admitted': False, 'status': 'accepted'}, mid2)
        await session.prompt(mid2)
        assert seen_at_rpc[-1] == (2, 2)
        assert session.record['turned_generation'] == 2
        assert feed.store.agy_get('execution', session.sid)['turned_generation'] == 2
    asyncio.run(scenario())


def test_pre_invocation_stamps_turned_generation_without_prompt(feed, monkeypatch, tmp_path):
    """P2 rev 2.6 §6 H2.2: PreInvocation stamps turned_generation to the current generation even on a runtime-started turn."""
    import json
    from claude_headless.agy_delivery import sha

    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        binding = 'fixture-binding-turned-gen'
        native_root = tmp_path / 'native-turned'
        transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.write_bytes(b'')
        session.record.update(
            context_binding_hash=sha(binding.encode()),
            turned_generation=None,
            active_response=None,
            final_response=None,
            fully_idle=None,
            hook_coverage={'state': 'unknown', 'counts': {}},
        )
        session.save()
        payload = {
            'hookEventName': 'PreInvocation',
            'conversationId': session.record['native_session_id'],
            'transcriptPath': str(transcript),
            'artifactDirectoryPath': str(native_root),
            'modelName': 'gemini-4-neon-xhigh',
            'initialNumSteps': 0,
            'invocationNum': 0,
        }
        await feed.hook(execution_id=session.record['execution_id'], generation=1,
                        binding=binding, raw=json.dumps(payload), instance_id='inst-gen1')
        assert session.record['turned_generation'] == 1
        assert session.record['turn_started_by'] == 'runtime'
        assert feed.store.agy_get('execution', session.sid)['turned_generation'] == 1

        # Resumed generation 2: PreInvocation advances turned_generation from 1 to 2 without Native.prompt.
        session.record.update(generation=2, turned_generation=1, active_response=None,
                              hook_coverage={'state': 'unknown', 'counts': {}})
        session.save()
        payload2 = {**payload, 'invocationNum': 1}
        await feed.hook(execution_id=session.record['execution_id'], generation=2,
                        binding=binding, raw=json.dumps(payload2), instance_id='inst-gen2')
        assert session.record['turned_generation'] == 2
        assert session.record['turn_started_by'] == 'runtime'
        assert feed.store.agy_get('execution', session.sid)['turned_generation'] == 2
    asyncio.run(scenario())
