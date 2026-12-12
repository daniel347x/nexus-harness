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
from session_card import decider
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
    fixture_acct = {'identity': 'a' * 16, 'label': 'neon:fixture'}
    feed.login_account_reader = lambda: dict(fixture_acct)
    feed.store.meta_put('lifecycle.neon_gate', {
        'state': 'open', 'epoch': 1, 'account': dict(fixture_acct),
        'at': 1.0, 'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture',
    })
    record = execution(process_witness=copy.deepcopy(PROOF), pid=PROOF['pid'], run_dir=str(tmp_path),
                       labels={'kind': 'seat'}, schedule_scan={'requests': {}, 'prefix_through': -1},
                       schedule_denied=[],
                       account={**fixture_acct, 'read_at': 1.0},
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
            if task.done() or any((i.get('reason') or {}).get('code') == 'close_stuck'
                                  for i in session.record.get('items', [])):
                break
        assert signals == [signal.SIGTERM, signal.SIGKILL]
        assert waits[:2] == [10, 10]
        if survives_kill:
            assert session.record['close']['state'] == 'closing'
            assert len([i for i in session.record['items']
                        if (i.get('reason') or {}).get('code') == 'close_stuck']) == 1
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
        answer = await feed.close(session.record['execution_id'], force=True, decider=decider('dan', 'fixture:operator'))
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
            await feed.close(session.record['execution_id'], force=True, decider=decider('dan', 'fixture:operator'))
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
            task = feed.close_tasks[session.sid]
            assert not task.done() and process.returncode is None  # both paths wait for serve, not a private collector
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
        opened = [row for row in session.record['items']
                  if (row.get('reason') or {}).get('code') == 'release_stuck']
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
        answer = await feed.close(session.record['execution_id'], force=True, decider=decider('dan', 'fixture:operator'))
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
        assert any((row.get('reason') or {}).get('code') == 'work_cut_by_close' for row in stored['items'])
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


def _birth_record(tmp_path, **overrides):
    """A proved ready, never-turned Neon execution record with no transcript reference."""
    import uuid
    from claude_headless.antigravity import HOOK_EVENTS
    from claude_headless.store import private_dir
    sid = str(uuid.uuid4())
    run = private_dir(tmp_path / 'runs' / sid)
    record = {
        'host_uuid': sid, 'execution_id': 'agy-' + sid, 'backend': 'antigravity',
        'generation': 1, 'native_session_id': str(uuid.uuid4()), 'run_dir': str(run),
        'model': 'gemini-4-neon', 'effort': 'xhigh', 'owner': 'owned', 'durability': 'verified',
        'state': 'ready', 'setup_complete': True, 'context_epoch': 0,
        'choices': {'verified': True, 'native_model_id': 'gemini-4-neon-xhigh'},
        'own_turn': 'idle', 'tasks': {'coverage': 'unknown', 'items': []},
        'wake_pending': None, 'fully_idle': None, 'pending_inputs': [],
        'active_response': None, 'final_response': None, 'turned_generation': None,
        'last_hook_reference': None, 'schedule_denied': [],
        'schedule_scan': {'requests': {}, 'prefix_through': -1, 'live_from': None},
        'hook_coverage': {'state': 'unknown', 'counts': {event: 0 for event in HOOK_EVENTS}},
        'account': {'identity': 'a' * 16, 'label': 'neon:fixture', 'read_at': 1.0},
        'labels': {'kind': 'seat'}, 'role': 'worker',
    }
    record.update(overrides)
    return record


def _run_birth_worker_job(store, record):
    """Run agy_observer_worker.run_job directly against the snapshot and collect decoded messages."""
    import json
    from claude_headless import agy_observer_worker
    messages = []

    def send(message, payload=b'', raw=False):
        if raw:
            header_size, payload_size = agy_observer_worker._PREFIX.unpack(message[:agy_observer_worker._PREFIX.size])
            header_start = agy_observer_worker._PREFIX.size
            header = json.loads(message[header_start:header_start + header_size])
            body = message[header_start + header_size:header_start + header_size + payload_size]
            messages.append((header, body))
        else:
            messages.append((message, payload))

    request = {
        'type': 'job', 'sid': record['host_uuid'], 'generation': record['generation'], 'attempt': 1,
        'db': str(Path(store.root) / 'host.sqlite3'),
        'reference': None, 'baseline': None, 'dues': ['adoption'], 'quiet': True, 'owner': None,
    }
    agy_observer_worker.run_job(request, send)
    return messages


@pytest.mark.parametrize('case,overrides,extra_kind', [
    ('active_response', {'active_response': 'rpc-first-input'}, None),
    ('pending_inputs', {'pending_inputs': ['00000000-0000-4000-8000-000000000201']}, None),
    ('pending_message_uuids', {'pending_message_uuids': ['00000000-0000-4000-8000-000000000202']}, None),
    ('current_gen_last_input_uuid_gen1', {'last_input_uuid': '00000000-0000-4000-8000-000000000203'}, None),
    ('current_gen_last_input_uuid_gen2', {
        'generation': 2,
        'generation_history': [{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000203'}],
        'last_input_uuid': '00000000-0000-4000-8000-000000000204',
    }, None),
    ('turned_generation_equals_generation', {'turned_generation': 1}, None),
    ('pre_invocation_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 1, 'Stop': 0}}}, None),
    ('post_invocation_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PostInvocation': 1}}}, None),
    ('pre_tool_use_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreToolUse': 1}}}, None),
    ('post_tool_use_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PostToolUse': 1}}}, None),
    ('stop_gt_zero', {'hook_coverage': {'state': 'observed', 'counts': {'PreInvocation': 0, 'Stop': 1}}}, None),
    ('final_response_set', {'final_response': {'stopReason': 'end_turn'}}, None),
    ('fully_idle_true', {'fully_idle': True}, None),
    ('fully_idle_false', {'fully_idle': False}, None),
    ('setup_incomplete', {'setup_complete': False}, None),
    ('choices_unverified', {'choices': {'verified': False}}, None),
    ('state_initializing', {'state': 'initializing'}, None),
    ('own_turn_running', {'own_turn': 'running'}, None),
    ('last_hook_reference_set', {'last_hook_reference': {'conversationId': 'c', 'transcriptPath': '/tmp/t'}}, None),
    ('committed_native_row', {}, 'native'),
    ('current_gen_receipt', {}, 'receipt'),
])
def test_birth_proof_strictly_excludes_every_first_input_and_turn_fact(tmp_path, case, overrides, extra_kind):
    """Rule B negative controls: every excluded fact prevents birth-proof reconciliation."""
    from claude_headless.store import Store
    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(tmp_path, **overrides)
        store.agy_put('execution', record['host_uuid'], record)
        if extra_kind == 'native':
            store.agy_put('native', record['host_uuid'], {
                'generation': record['generation'], 'status': 'DONE',
                'normalized': {'step_index': 0, 'cursor': '1:0:10:aa', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT'},
            }, '1:0:10:aa')
        elif extra_kind == 'receipt':
            mid = '00000000-0000-4000-8000-000000000299'
            store.agy_put('receipt', record['host_uuid'], {
                'message_uuid': mid, 'generation': record['generation'], 'status': 'accepted'}, mid)
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, _ = messages[0]
        assert header['type'] == 'error', (case, header)
        assert header['reason'] == 'no native transcript reference is known yet'
        stored = store.agy_get('execution', record['host_uuid'])
        assert stored['tasks']['coverage'] == 'unknown'
        assert stored['wake_pending'] is None
    finally:
        store.db.close()


def test_birth_proof_accepts_inherited_last_input_and_preserves_unproved_earlier_tasks(tmp_path):
    """Rule B allows inherited prior-generation last_input_uuid and SessionStart, and never fabricates empty work."""
    import json
    from claude_headless import agy_observer_worker
    from claude_headless.store import Store
    store = Store(tmp_path / 'host')
    try:
        # Unused resumed gen 2 with inherited last_input_uuid and SessionStart hook count (no PreInvocation/Stop).
        record = _birth_record(
            tmp_path, generation=2, turned_generation=1,
            generation_history=[{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000301'}],
            last_input_uuid='00000000-0000-4000-8000-000000000301',
            hook_coverage={'state': 'observed', 'counts': {'SessionStart': 1, 'PreInvocation': 0, 'Stop': 0}},
        )
        store.agy_put('execution', record['host_uuid'], record)
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, payload = messages[0]
        assert header['type'] == 'frame' and header['birth_proof'] is True and header['complete'] is True
        decoded = agy_observer_worker.decode_frame(header, payload)
        assigned = {key: json.loads(val) for key, _, val in decoded['keys']}
        assert assigned['tasks'] == {'coverage': 'complete', 'items': []}
        assert assigned['wake_pending'] is False
        assert assigned['settled_since'] is not None

        # An unproved earlier-generation running task must stay unknown (never fabricated empty).
        unproved = _birth_record(
            tmp_path, generation=2, turned_generation=1,
            generation_history=[{'generation': 1, 'owner_evidence': {'generation': 1, 'process_absent': False, 'lock_held': True}}],
            tasks={'coverage': 'unknown', 'items': [{'id': 'prior/task-1', 'generation': 1, 'state': 'running', 'end_reason': None}]},
        )
        store.agy_put('execution', unproved['host_uuid'], unproved)
        messages2 = _run_birth_worker_job(store, unproved)
        assert len(messages2) == 1
        header2, _ = messages2[0]
        assert header2['type'] == 'nothing'
        assert header2['birth_proof'] is True
        assert header2['complete'] is False
        assert header2['records_version'] == store.agy_records_version(unproved['host_uuid'])
        stored2 = store.agy_get('execution', unproved['host_uuid'])
        assert stored2['tasks']['coverage'] == 'unknown' and stored2['wake_pending'] is None
        assert stored2['tasks']['items'][0]['state'] == 'running'
    finally:
        store.db.close()


@pytest.mark.parametrize('race', [
    'send_first_input',
    'real_session_start_hook',
    'in_memory_first_input',
    'in_memory_transcript_reference',
    'stored_source_reference',
])
def test_birth_proof_frame_rejects_when_first_input_or_reference_lands_before_commit(tmp_path, race):
    """NC-2 / Rule B race guard: a first input, SessionStart hook, or reference landing before commit voids the frame."""
    import json
    from claude_headless.agy_delivery import sha
    from claude_headless.antigravity import Runtime
    from claude_headless.store import Store

    async def scenario():
        store = Store(tmp_path / 'host')
        runtime = None
        try:
            binding = 'fixture-binding-nc2'
            record = _birth_record(tmp_path, context_binding_hash=sha(binding.encode()))
            store.agy_put('execution', record['host_uuid'], record)
            fake_host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={})
            runtime = Runtime(fake_host)
            runtime.login_account_reader = lambda: {'identity': 'a' * 16, 'label': 'neon:fixture'}
            runtime.OBSERVER_QUIET_S = 0
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)
            session.save()
            runtime.sessions[session.sid] = session
            runtime._watch(session).unobserved = True

            # Hold queued frames between worker emission and apply_frame so we can inject the race deterministically.
            held, original_schedule = [], runtime._observer_schedule

            def hold_schedule():
                job = runtime.observer.job
                if job is not None and job.frames:
                    held.append((job, job.frames[0][0], job.frames[0][1]))

            runtime._observer_schedule = hold_schedule
            await runtime._observer_spawn()
            await runtime.observer_tick()
            deadline = time.monotonic() + 10
            while not held and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert held and held[0][1]['birth_proof'] is True
            held_job, held_header, held_payload = held[0]

            # Inject the concurrent race BEFORE apply_frame commits.
            if race == 'send_first_input':
                async def noop_prompt(mid):
                    return None
                session.prompt = noop_prompt
                await session.send(1, '00000000-0000-4000-8000-000000000401', 'First input.', 'First input.')
            elif race == 'real_session_start_hook':
                native_root = tmp_path / 'native-nc2'
                transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
                transcript.parent.mkdir(parents=True)
                transcript.write_bytes(b'{bad-json\n')
                payload = {
                    'hookEventName': 'SessionStart',
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(transcript),
                    'artifactDirectoryPath': str(native_root),
                }
                await runtime.hook(execution_id=session.record['execution_id'], generation=1,
                                   binding=binding, raw=json.dumps(payload), instance_id='inst-nc2')
            elif race == 'in_memory_first_input':
                # Pure in-memory mutation (records_version unchanged) must STILL reject on birth_proof_record.
                session.record['active_response'] = 'rpc-in-memory-race'
            elif race == 'in_memory_transcript_reference':
                # Pure in-memory transcript reference (records_version unchanged) must STILL reject.
                session.last_hook_reference = {
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(tmp_path / 'transcript.jsonl'),
                    'artifactDirectoryPath': str(tmp_path),
                }
            elif race == 'stored_source_reference':
                store.agy_put('source', session.sid, {
                    'generation': 1, 'path': str(tmp_path / 'transcript.jsonl'),
                    'artifact_root': str(tmp_path), 'ok': True, 'prefix_ok': True, 'pending': False,
                }, 1)

            runtime._observer_schedule = original_schedule
            original_schedule()
            deadline = time.monotonic() + 5
            while runtime.observer.job is not None and time.monotonic() < deadline:
                await asyncio.sleep(0.005)

            assert runtime.observer.outcomes.get('void') == 1
            assert not runtime.observer.outcomes.get('applied')
            if race == 'real_session_start_hook':
                from claude_headless.antigravity import birth_proof_record
                from claude_headless.card_writer import neon_card
                assert session.last_hook_reference is not None
                assert birth_proof_record(session.record) is False
                # Directly confirm apply_frame itself rejects the paused birth-proof frame fail-closed.
                runtime.observer.job = held_job
                assert runtime.apply_frame(held_header, held_payload) is False
                assert not runtime.observer.outcomes.get('applied')
                assert neon_card(session.record, source=session.transcript.source())['work']['coverage'] == 'unknown'
            else:
                assert session.record['tasks']['coverage'] == 'unknown'
                assert session.record['wake_pending'] is None
                assert session.record.get('settled_since') is None
                stored = store.agy_get('execution', session.sid)
                assert stored['tasks']['coverage'] == 'unknown'
                assert stored['wake_pending'] is None

            # On a sent first input, the follow-up observer job must refuse birth proof (error, never applied).
            if race == 'send_first_input':
                runtime.observer.next_step_at = 0.0
                await runtime.observer_tick()
                deadline = time.monotonic() + 10
                while runtime.observer.job is not None and time.monotonic() < deadline:
                    await asyncio.sleep(0.005)
                assert runtime.observer.outcomes.get('error') == 1
                assert not runtime.observer.outcomes.get('applied')
                assert session.record['tasks']['coverage'] == 'unknown'
                assert session.record['wake_pending'] is None
        finally:
            if runtime is not None:
                await runtime.stop()
            store.db.close()
    asyncio.run(scenario())


def test_reconcile_background_tasks_uses_never_turned_record_excludes_receipts_and_keeps_replayed_history(
        feed, monkeypatch, tmp_path):
    """P2 rev 2.6 §3.5 & §6 H2.2: Native.reconcile_background_tasks consumes never_turned_record, excludes
    current-generation receipt rows, and preserves C's replayed_history rows."""
    from claude_headless.antigravity import HOOK_EVENTS, never_turned_record

    session, _ = native(feed, monkeypatch, tmp_path)
    # 1. Resumed gen 2 carrying replayed_history native row from gen 1 (proved absent): still proves complete.
    session.record.update(
        generation=2,
        turned_generation=1,
        own_turn='idle',
        fully_idle=None,
        final_response=None,
        active_response=None,
        pending_inputs=[],
        pending_message_uuids=[],
        last_input_uuid='00000000-0000-4000-8000-000000000501',
        generation_history=[{
            'generation': 1,
            'last_input_uuid': '00000000-0000-4000-8000-000000000501',
            'close': {'state': 'closed'},
            'owner_evidence': {'generation': 1, 'process_absent': True, 'lock_held': False},
        }],
        hook_coverage={'state': 'observed', 'counts': {event: 0 for event in HOOK_EVENTS}},
        tasks={'coverage': 'unknown', 'items': []},
        wake_pending=None,
    )
    session.save()
    feed.store.agy_put('native', session.sid, {
        'generation': 2, 'origin_generation': 1, 'replayed_history': True, 'status': 'DONE',
        'normalized': {'step_index': 0, 'cursor': '1:0:10:aa', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT'},
    }, '2:0:10:aa')
    assert never_turned_record(session.record) is True
    session.reconcile_background_tasks()
    assert session.record['tasks']['coverage'] == 'complete'
    assert session.record['wake_pending'] is False

    # 2. A current-generation receipt row prevents never_turned completion even if record fields look quiet.
    session.record.update(tasks={'coverage': 'unknown', 'items': []}, wake_pending=None)
    session.save()
    mid = '00000000-0000-4000-8000-000000000502'
    feed.store.agy_put('receipt', session.sid, {
        'message_uuid': mid, 'generation': 2, 'status': 'accepted'}, mid)
    session.reconcile_background_tasks()
    assert session.record['tasks']['coverage'] == 'unknown'
    assert session.record['wake_pending'] is None


def test_nc1_live_native_send_refuses_birth_proof_and_keeps_work_unknown(tmp_path):
    """NC-1 (P2 rev 2.6 §6 H2.3): real Native.send (first input pending + current-gen receipt, no reference yet)
    causes run_job to return type='error', never a birth_proof frame or nothing, leaving tasks.coverage unknown."""
    from claude_headless.antigravity import Runtime
    from claude_headless.store import Store

    async def scenario():
        store = Store(tmp_path / 'host')
        try:
            record = _birth_record(tmp_path)
            store.agy_put('execution', record['host_uuid'], record)
            fake_host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={})
            runtime = Runtime(fake_host)
            runtime.login_account_reader = lambda: {'identity': 'a' * 16, 'label': 'neon:fixture'}
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)
            session.save()
            runtime.sessions[session.sid] = session

            async def noop_prompt(mid):
                return None

            session.prompt = noop_prompt
            await session.send(1, '00000000-0000-4000-8000-000000000601', 'Real first input.', 'Real first input.')
            messages = _run_birth_worker_job(store, session.record)
            assert len(messages) == 1
            header, _ = messages[0]
            assert header['type'] == 'error'
            assert not header.get('birth_proof')
            assert store.agy_get('execution', session.sid)['tasks']['coverage'] == 'unknown'
        finally:
            store.db.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('race', ['native_send_without_observer_note', 'session_start_with_observer_note'])
def test_nc3_paused_birth_proof_nothing_voided_by_send_and_by_session_start_observer_note(tmp_path, race):
    """NC-3 (P2 rev 2.6 §6 H2.3, P1 §5.6): paused birth-proof type='nothing' is voided fail-closed in
    _observer_message (a) independently via real Native.send (no observer_note) and (b) via real SessionStart
    leaving an unfinished source and calling observer_note, preserving newer watch.facts/backoff/candidate."""
    import json
    from claude_headless.agy_delivery import sha
    from claude_headless.antigravity import Runtime
    from claude_headless.store import Store

    async def scenario():
        store = Store(tmp_path / 'host')
        runtime = None
        try:
            binding = 'fixture-binding-nc3'
            # Unproved earlier-gen running task causes birth-proof worker run to emit type='nothing' with
            # birth_proof=True and records_version (no record fields change).
            record = _birth_record(
                tmp_path,
                generation=2,
                turned_generation=1,
                context_binding_hash=sha(binding.encode()),
                generation_history=[{
                    'generation': 1,
                    'owner_evidence': {'generation': 1, 'process_absent': False, 'lock_held': True},
                }],
                tasks={'coverage': 'unknown', 'items': [{
                    'id': 'prior/task-nc3', 'generation': 1, 'state': 'running', 'end_reason': None,
                }]},
            )
            store.agy_put('execution', record['host_uuid'], record)
            fake_host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, warm={})
            runtime = Runtime(fake_host)
            runtime.login_account_reader = lambda: {'identity': 'a' * 16, 'label': 'neon:fixture'}
            runtime.OBSERVER_QUIET_S = 0
            session = Native(runtime, store.agy_get('execution', record['host_uuid']), None, None)
            session.save()
            runtime.sessions[session.sid] = session
            watch = runtime._watch(session)
            watch.unobserved = True
            watch.facts = {'pending': True, 'prefix_ok': True, 'reconciled': False,
                           'reason': 'pre-race', 'continuity_lost': False, 'observation_pending': True}
            runtime._observer_backoff(watch)
            prior_facts = dict(watch.facts)
            prior_failures = watch.failures

            # Intercept worker's real type='nothing' message before _observer_message processes it.
            captured_nothing = []
            orig_message = runtime._observer_message

            def intercept_message(link, header, payload):
                if header.get('type') == 'nothing':
                    captured_nothing.append((link, header, payload))
                    return
                orig_message(link, header, payload)

            runtime._observer_message = intercept_message
            await runtime._observer_spawn()
            await runtime.observer_tick()
            deadline = time.monotonic() + 10
            while not captured_nothing and time.monotonic() < deadline:
                await asyncio.sleep(0.005)
            assert len(captured_nothing) == 1
            link, nothing_header, nothing_payload = captured_nothing[0]
            assert nothing_header['type'] == 'nothing'
            assert nothing_header['birth_proof'] is True
            assert nothing_header['records_version'] == store.agy_records_version(session.sid)

            runtime._observer_message = orig_message
            if race == 'native_send_without_observer_note':
                async def noop_prompt(mid):
                    return None
                session.prompt = noop_prompt
                await session.send(2, '00000000-0000-4000-8000-000000000701', 'Race input.', 'Race input.')
                # Native.send does NOT call observer_note; observer.job is still active until _observer_message checks.
                assert runtime.observer.job is not None
                orig_message(link, nothing_header, nothing_payload)
                assert runtime.observer.outcomes.get('void') == 1
                assert not runtime.observer.outcomes.get('nothing')
                assert watch.facts == prior_facts
                assert watch.failures == prior_failures
                assert runtime._observer_candidate(session, watch) is True
            else:
                # Real SessionStart hook on a malformed/unfinished transcript calls observer_note, voiding the
                # superseded in-flight job and recording newer unfinished watch.facts + backoff.
                native_root = tmp_path / 'native-nc3'
                transcript = native_root / '.system_generated' / 'logs' / 'transcript_full.jsonl'
                transcript.parent.mkdir(parents=True)
                transcript.write_bytes(b'{malformed-unfinished-line\n')
                payload = {
                    'hookEventName': 'SessionStart',
                    'conversationId': session.record['native_session_id'],
                    'transcriptPath': str(transcript),
                    'artifactDirectoryPath': str(native_root),
                }
                await runtime.hook(execution_id=session.record['execution_id'], generation=2,
                                   binding=binding, raw=json.dumps(payload), instance_id='inst-nc3')
                # observer_note already voided the superseded job.
                assert runtime.observer.job is None
                assert runtime.observer.counts.get('void') == 1
                newer_facts = dict(watch.facts)
                newer_failures = watch.failures
                newer_retry = watch.retry_at
                assert newer_facts['prefix_ok'] is False
                assert newer_failures >= 1 and newer_retry is not None
                assert runtime._observer_candidate(session, watch) is True
                # Late delivery of the paused type='nothing' is ignored; newer facts & backoff survive intact.
                orig_message(link, nothing_header, nothing_payload)
                assert not runtime.observer.outcomes.get('nothing')
                assert watch.facts == newer_facts
                assert watch.failures == newer_failures
                assert watch.retry_at == newer_retry
                assert runtime._observer_candidate(session, watch) is True
        finally:
            if runtime is not None:
                await runtime.stop()
            store.db.close()
    asyncio.run(scenario())


def test_nc4_resumed_generation_with_continuity_lost_source_returns_error(tmp_path):
    """NC-4 (P2 rev 2.6 §6 H2.3): resumed generation with continuity_lost source and no reference returns error."""
    from claude_headless.store import Store

    store = Store(tmp_path / 'host')
    try:
        record = _birth_record(
            tmp_path,
            generation=2,
            turned_generation=1,
            generation_history=[{'generation': 1, 'last_input_uuid': '00000000-0000-4000-8000-000000000801'}],
            last_input_uuid='00000000-0000-4000-8000-000000000801',
        )
        store.agy_put('execution', record['host_uuid'], record)
        store.agy_put('source', record['host_uuid'], {
            'generation': 2, 'ok': False, 'prefix_ok': False, 'continuity_lost': True,
            'pending': False, 'reconciled': True, 'reason': 'prior transcript continuity lost',
        }, 2)
        messages = _run_birth_worker_job(store, record)
        assert len(messages) == 1
        header, _ = messages[0]
        assert header['type'] == 'error'
        assert not header.get('birth_proof')
        assert store.agy_get('execution', record['host_uuid'])['tasks']['coverage'] == 'unknown'
    finally:
        store.db.close()


def test_census_by_binding_offloads_to_serialized_child_process_and_detects_host_zombie(monkeypatch):
    """H2 census fix-forward: on real /proc, by_binding runs in a serialized ephemeral child process,
    strips session-binding env vars so the child never matches itself, and attributes the host's zombies."""
    binding = f'census-child-fixture-{secrets.token_hex(12)}'
    binding_hash = hashlib.sha256(binding.encode()).hexdigest()
    monkeypatch.setenv('AGY_CONTEXT_BINDING', binding)

    child_calls = []
    real_run_in_child = census._run_in_child

    def spy_run_in_child(op, payload):
        child_calls.append((op, payload))
        return real_run_in_child(op, payload)

    monkeypatch.setattr(census, '_run_in_child', spy_run_in_child)

    # Spawn a real bound helper child plus a short-lived child left unreaped as a real host zombie.
    bound_child = subprocess.Popen(
        [sys.executable, '-B', '-S', '-c', 'import time; time.sleep(30)'],
        env={**os.environ, 'AGY_CONTEXT_BINDING': binding},
    )
    zombie = subprocess.Popen([sys.executable, '-B', '-S', '-c', 'pass'])
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            row = census._stat(zombie.pid)
            if row and row['state'] == 'Z':
                break
            time.sleep(0.01)
        assert (census._stat(zombie.pid) or {}).get('state') == 'Z'

        result = census.by_binding(binding_hash, env_name='AGY_CONTEXT_BINDING')
        assert len(child_calls) == 1
        op, payload = child_calls[0]
        assert op == 'by_binding'
        assert payload['host_pid'] == os.getpid()
        # Only bound_child matches; the census child stripped AGY_CONTEXT_* despite os.environ carrying it.
        matched_pids = [row['pid'] for row in result['processes']]
        assert matched_pids == [bound_child.pid]
        # The host's own zombie child is attributed to host_pid across the child-process boundary.
        zombie_rows = [row for row in result['defunct_children'] if row['pid'] == zombie.pid]
        assert len(zombie_rows) == 1 and zombie_rows[0]['ppid'] == os.getpid()
    finally:
        if bound_child.poll() is None:
            bound_child.terminate()
        bound_child.wait(timeout=5)
        zombie.wait(timeout=5)


def test_census_off_process_serializes_concurrent_scans_and_avoids_core_gil_stretch(tmp_path, monkeypatch):
    """H2 census fix-forward: 4 concurrent snapshot calls serialize through 1 child process at a time
    without stretching a core-loop 18-put SQLite step via GIL contention."""
    import sqlite3
    import threading

    active = 0
    peak = 0
    seen_child_calls = 0
    counter_lock = threading.Lock()
    real_subprocess_run = census.subprocess.run

    def tracked_run(*args, **kwargs):
        nonlocal active, peak, seen_child_calls
        with counter_lock:
            active += 1
            seen_child_calls += 1
            if active > peak:
                peak = active
        try:
            return real_subprocess_run(*args, **kwargs)
        finally:
            with counter_lock:
                active -= 1

    monkeypatch.setattr(census.subprocess, 'run', tracked_run)
    record = {
        'host_uuid': 'fixture-gil',
        'context_binding_hash': hashlib.sha256(b'nonexistent-gil-binding').hexdigest(),
    }

    async def scenario():
        db = sqlite3.connect(str(tmp_path / 'step.db'))
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA synchronous=NORMAL')
        db.execute('CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT)')
        db.commit()
        payload = 'x' * 2048
        try:
            tasks = [asyncio.create_task(asyncio.to_thread(census.snapshot, record)) for _ in range(4)]
            step_ms = []
            while not all(t.done() for t in tasks):
                t0 = time.perf_counter()
                with db:
                    for i in range(18):
                        db.execute('INSERT OR REPLACE INTO kv VALUES (?, ?)', (f'k{i}', payload))
                step_ms.append((time.perf_counter() - t0) * 1000.0)
                await asyncio.sleep(0.002)
            results = await asyncio.gather(*tasks)
            assert len(results) == 4
            assert all(r['processes'] == [] for r in results)
            assert seen_child_calls == 4
            assert peak == 1
            assert step_ms and sorted(step_ms)[len(step_ms) // 2] < 50.0
        finally:
            db.close()

    asyncio.run(scenario())


def test_close_task_census_skips_redundant_scans_when_clean_and_rescans_when_needed(feed, monkeypatch, tmp_path):
    """close_task._census runs 1 snapshot when clean (even while host itself holds owner.lock),
    and runs end_orphans + post-action snapshot when a bound orphan, foreign lock holder, or reaped zombie exists."""
    async def scenario():
        # 1. Clean close with host's own pid in lock_holders -> exactly 1 snapshot, 0 end_orphans.
        session, _ = native(feed, monkeypatch, tmp_path)
        snap_calls, orphan_calls = [], []

        def clean_by_binding(*a, **k):
            snap_calls.append(1)
            return {
                'processes': [],
                'defunct_children': [],
                'lock_holders': [{'pid': os.getpid(), 'binding': False}],
            }

        monkeypatch.setattr(census, 'by_binding', clean_by_binding)
        monkeypatch.setattr(census, 'end_orphans', lambda r: orphan_calls.append(r) or [])
        await close_task._census(feed, session)
        assert len(snap_calls) == 1
        assert orphan_calls == []

        # 2. Bound orphan present -> runs end_orphans and re-snapshots so orphan_descendant clears.
        session2, _ = native(feed, monkeypatch, tmp_path)
        snap_calls.clear()
        orphan_calls.clear()
        orphan_present = [True]

        def orphan_by_binding(*a, **k):
            snap_calls.append(1)
            procs = [{'pid': 919191, 'start_ticks': '77', 'state': 'S'}] if orphan_present[0] else []
            return {'processes': procs, 'defunct_children': [], 'lock_holders': []}

        def clear_orphans(r, *, exclude_pids=()):
            assert os.getpid() in exclude_pids
            orphan_calls.append(r)
            orphan_present[0] = False
            return [{'pid': 919191, 'start_ticks': '77', 'outcome': 'ended'}]

        monkeypatch.setattr(census, 'by_binding', orphan_by_binding)
        monkeypatch.setattr(census, 'end_orphans', clear_orphans)
        found = await close_task._census(feed, session2)
        assert len(snap_calls) == 2
        assert len(orphan_calls) == 1
        assert found['processes'] == []
        assert all(i['disposed'] is not None for i in session2.record.get('items', [])
                   if (i.get('reason') or {}).get('code') == 'orphan_descendant')

        # 3. Reaped zombie without orphans -> skips end_orphans, re-snapshots once after reap.
        session3, _ = native(feed, monkeypatch, tmp_path)
        snap_calls.clear()
        orphan_calls.clear()
        zombie_present = [True]

        def zombie_by_binding(*a, **k):
            snap_calls.append(1)
            z = ([{'pid': 818181, 'start_ticks': '88', 'state': 'Z', 'ppid': os.getpid(), 'age_s': 4000}]
                 if zombie_present[0] else [])
            return {'processes': [], 'defunct_children': z, 'lock_holders': []}

        def fake_reap(rows, *, live_pids=()):
            if rows:
                zombie_present[0] = False
                return [rows[0]['pid']]
            return []

        monkeypatch.setattr(census, 'by_binding', zombie_by_binding)
        monkeypatch.setattr(census, 'end_orphans', lambda r: orphan_calls.append(r) or [])
        monkeypatch.setattr(census, 'reap_defunct', fake_reap)
        found3 = await close_task._census(feed, session3)
        assert len(snap_calls) == 2
        assert orphan_calls == []
        assert found3['defunct_children'] == []
    asyncio.run(scenario())


@pytest.mark.parametrize('exc_kind', ['timeout', 'nonzero', 'oserror', 'bad_json'])
def test_close_task_census_child_failure_finishes_release_without_fabricating_clean_census(
        feed, monkeypatch, tmp_path, capsys, exc_kind):
    """P2 F1: a timed-out, non-zero, OSError or corrupt-JSON census child must not raise out of
    close_task._census or strand release in release_stuck; it records the failure transparently
    without fabricating census_checked=True."""
    import json

    if exc_kind == 'timeout':
        boom = subprocess.TimeoutExpired(cmd=[sys.executable, '-B', '-S', 'census.py'], timeout=30.0)
    elif exc_kind == 'nonzero':
        boom = subprocess.CalledProcessError(returncode=1, cmd=[sys.executable, '-B', '-S', 'census.py'],
                                             stderr='simulated child exit 1')
    elif exc_kind == 'oserror':
        boom = OSError('simulated spawn EAGAIN')
    else:
        boom = json.JSONDecodeError('Expecting value', '', 0)

    async def scenario():
        real_by_binding = census.by_binding
        session, _ = native(feed, monkeypatch, tmp_path)
        # Restore real by_binding -> _run_in_child path and inject the child failure at _run_in_child.
        monkeypatch.setattr(census, 'by_binding', real_by_binding)
        monkeypatch.setattr(census, '_run_in_child', lambda op, payload: (_ for _ in ()).throw(boom))
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))

        task = close_task.start(feed, session)
        await asyncio.wait_for(asyncio.shield(task), 5)

        assert session.record['close']['state'] == 'closed'
        assert session.record['state'] == 'closed'
        assert session.record['release']['outstanding'] == []
        assert session.record['release']['released_at'] is not None
        assert session.sid not in feed.sessions
        assert not feed.releasing
        assert session.process.readers_closed

        # Even if release_tick runs again, zero release_stuck items exist.
        close_task.release_tick(feed)
        assert not any((row.get('reason') or {}).get('code') == 'release_stuck'
                       for row in session.record.get('items') or ())

        # Census failure is recorded transparently; clean census is NOT fabricated.
        evidence = session.record.get('owner_evidence') or {}
        assert evidence.get('census_checked') is False
        assert evidence.get('binding_processes') is None
        err = evidence.get('census_error') or {}
        assert err.get('step') == 'snapshot'
        assert err.get('error') == type(boom).__name__
        if exc_kind == 'timeout':
            assert err.get('timeout') == 30.0
        elif exc_kind == 'nonzero':
            assert err.get('returncode') == 1
            assert 'simulated child exit 1' in err.get('stderr', '')

        events = [
            (kind, json.loads(body))
            for kind, body in feed.store.db.execute(
                'SELECT kind, body FROM agy_events WHERE host_uuid=? ORDER BY seq', (session.sid,)
            ).fetchall()
        ]
        failed_events = [body for kind, body in events if kind == 'census_failed']
        assert len(failed_events) == 1
        assert failed_events[0]['step'] == 'snapshot'
        assert failed_events[0]['error'] == type(boom).__name__
        assert not any(kind == 'close_task_failed' for kind, _ in events)

        stderr = capsys.readouterr().err
        assert 'close_task._census failed' in stderr
        assert type(boom).__name__ in stderr

    asyncio.run(scenario())


@pytest.mark.parametrize('fail_step', ['end_orphans', 'resnapshot'])
def test_close_task_census_followup_failure_keeps_orphan_item_open_and_finishes_release(
        feed, monkeypatch, tmp_path, fail_step):
    """If scan #1 finds an orphan and end_orphans or post-action resnapshot fails in the child,
    close still completes its release checklist while leaving orphan_descendant open and census_checked=False."""
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        calls = [0]

        def fake_by_binding(*a, **k):
            calls[0] += 1
            if fail_step == 'resnapshot' and calls[0] >= 2:
                raise subprocess.TimeoutExpired(cmd=['census.py'], timeout=30.0)
            return {
                'processes': [{'pid': 919192, 'start_ticks': '55', 'state': 'S'}],
                'defunct_children': [],
                'lock_holders': [],
            }

        def fake_end_orphans(record, *, exclude_pids=()):
            assert os.getpid() in exclude_pids
            if fail_step == 'end_orphans':
                raise subprocess.CalledProcessError(returncode=2, cmd=['census.py'], stderr='orphan scan failed')
            return [{'pid': 919192, 'start_ticks': '55', 'outcome': 'ended'}]

        monkeypatch.setattr(census, 'by_binding', fake_by_binding)
        monkeypatch.setattr(census, 'end_orphans', fake_end_orphans)
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: (session.process.exit() or True))

        task = close_task.start(feed, session)
        await asyncio.wait_for(asyncio.shield(task), 5)

        assert session.record['close']['state'] == 'closed'
        assert session.record['release']['outstanding'] == []
        assert session.record['release']['released_at'] is not None
        assert not any((row.get('reason') or {}).get('code') == 'release_stuck'
                       for row in session.record.get('items') or ())
        # Orphan item was raised by scan #1 and stays open (not falsely disposed after child failure).
        orphan_items = [row for row in session.record.get('items') or ()
                        if (row.get('reason') or {}).get('code') == 'orphan_descendant']
        assert len(orphan_items) == 1 and orphan_items[0]['disposed'] is None
        evidence = session.record.get('owner_evidence') or {}
        assert evidence.get('census_checked') is False
        assert evidence.get('binding_processes') is None
        assert (evidence.get('census_error') or {}).get('step') == fail_step

    asyncio.run(scenario())


def test_close_task_census_does_not_swallow_unrelated_fatal_errors(feed, monkeypatch, tmp_path):
    """Only expected child/proc/JSON errors are caught; unrelated runtime bugs still propagate."""
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        monkeypatch.setattr(census, 'snapshot', lambda record: (_ for _ in ()).throw(RuntimeError('unrelated bug')))
        with pytest.raises(RuntimeError, match='unrelated bug'):
            await close_task._census(feed, session)

    asyncio.run(scenario())


def test_native_exited_and_terminal_lock_snapshot_failure_preserve_census_error_and_finish_release(
        feed, monkeypatch, tmp_path):
    """Natural exit via Native.exited() + close_task.terminal() keeps census_checked=False and finishes
    release cleanly even when census._run_in_child raises TimeoutExpired (including terminal's lock_held rescan)."""
    async def scenario():
        real_by_binding = census.by_binding
        session, _ = native(feed, monkeypatch, tmp_path)
        session.tasks = [asyncio.create_task(asyncio.sleep(0)) for _ in range(3)]
        monkeypatch.setattr(census, 'by_binding', real_by_binding)
        monkeypatch.setattr(
            census, '_run_in_child',
            lambda op, payload: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd=['census.py'], timeout=30.0)),
        )
        exited = asyncio.create_task(session.exited())
        await asyncio.sleep(0)
        session.process.exit()
        await asyncio.wait_for(exited, 5)

        assert session.record['close']['state'] == 'closed'
        assert session.record['state'] == 'closed'
        assert session.record['release']['outstanding'] == []
        assert session.record['release']['released_at'] is not None
        assert session.sid not in feed.sessions
        assert not feed.releasing
        evidence = session.record.get('owner_evidence') or {}
        assert evidence.get('census_checked') is False
        assert evidence.get('binding_processes') is None
        assert (evidence.get('census_error') or {}).get('error') == 'TimeoutExpired'
        assert not any((row.get('reason') or {}).get('code') == 'release_stuck'
                       for row in session.record.get('items') or ())

    asyncio.run(scenario())
