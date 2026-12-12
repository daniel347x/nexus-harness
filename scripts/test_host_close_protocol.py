"""R2 actuator evidence on real host handlers and writers, with no live service or substitute close policy."""
import asyncio
import copy
import json
import signal
import time

import pytest

from claude_headless import close_task
from session_card import hold
from claude_headless.collector import BOOT_ID
from test_neon_close_task import native, feed  # noqa: F401
from test_claude_syncer_group import hosted, launch, send, seen, mode  # noqa: F401
from test_claude_headless_host import until


@pytest.fixture
def engine_wire():
    """The joined suite requires the real Engine boundary; no absent-module substitute remains."""
    from engine.meta import closes
    assert closes.card_close_mode('force') == 'forced'
    return closes


def request(record, mode='operator'):
    eid, gen = record['execution_id'], record['generation']
    return {'execution_id': eid, 'generation': gen, 'close_id': f'close:{eid}:{gen}', 'mode': mode,
            'decider': {'kind': 'keeper', 'ref': 'R2 protocol fixture', 'attested': True}}


def stdin_closed_generation(store, sid):
    """The surviving EOF proof: the generation whose stdin the writer closed, never a retired event row."""
    row = store.db.execute('SELECT stdin_closed_generation FROM sessions WHERE sid=?', (sid,)).fetchone()
    return row[0] if row is not None else None


@pytest.mark.parametrize('blocker', ['input', 'hold'])
def test_neon_fresh_work_after_engine_admission_preempts_before_any_effect(feed, monkeypatch, tmp_path,
                                                                        engine_wire, blocker):
    async def scenario():
        session, calls = native(feed, monkeypatch, tmp_path)
        monkeypatch.setattr(close_task, '_signal', lambda *args: pytest.fail('preempted work received a signal'))
        session.record['settled_since'] = {'mono': 0, 'boot_id': BOOT_ID}
        assert close_task.close_gate(session, 'automatic')['ok']
        await session.command_lock.acquire()
        task = asyncio.create_task(feed.close(**request(session.record, 'automatic')))
        await asyncio.sleep(0)
        if blocker == 'input':
            session.record['pending_inputs'] = ['fresh input']
        else:
            session.record['holds'] = [hold('stays', 'fresh hold', admitted_at=1,
                admitted_by={'kind': 'dan', 'ref': 'fixture', 'attested': False})]
        before = copy.deepcopy(session.record)
        session.command_lock.release()
        answer = await task
        assert answer['status'] == 'preempted'
        assert answer['code'].startswith('close_preempted:')
        if blocker == 'input':
            assert answer['code'] in ('close_preempted:pending_input', 'close_preempted:own_turn')
        else:
            assert answer['code'] == 'close_preempted:held'
        assert session.record == before and calls == []
        assert session.sid not in getattr(feed, 'close_tasks', {})
    asyncio.run(scenario())


def test_neon_actual_writer_rechecks_after_its_final_durability_wait(feed, monkeypatch, tmp_path, engine_wire):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        writes, signals = [], []
        entered, leave = asyncio.Event(), asyncio.Event()
        n = 0
        async def durable():
            nonlocal n
            n += 1
            if n == 4:  # admit, run, RPC intent, actual writer fence
                entered.set()
                await leave.wait()
        async def drain():
            pass
        session.durable = durable
        session.process.stdin.write = writes.append
        session.process.stdin.drain = drain
        writer = asyncio.create_task(session.writer())
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: signals.append(sig))
        asked = asyncio.create_task(feed.close(**request(session.record)))
        await asyncio.wait_for(entered.wait(), 2)
        # A native boundary can change turn/input evidence while the writer owns command_lock.
        session.record['pending_inputs'] = ['native fresh input']
        leave.set()
        answer = await asyncio.wait_for(asked, 2)
        assert answer['status'] == 'preempted' and answer['code'] in (
            'close_preempted:pending_input', 'close_preempted:own_turn')
        assert writes == signals == []
        await asyncio.gather(*list(getattr(feed, 'close_tasks', {}).values()))
        writer.cancel()
        await asyncio.gather(writer, return_exceptions=True)
    asyncio.run(scenario())


def test_claude_protocol_is_nonblocking_and_idempotent(tmp_path, engine_wire):
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'hello')
            health = await host.dispatch({'method': 'health'})
            assert {'close_session', 'seed_readback'}.issubset(health['implemented'])
            params = request(session.record)
            first = await asyncio.wait_for(host.dispatch({'method': 'close_session', 'params': params}), 5)
            assert first['status'] == 'admitted' and first['absence_proved'] is False
            second = await host.dispatch({'method': 'close_session', 'params': params})
            assert second['status'] in ('already_closing', 'already_absent')
            tasks = list(host.close_tasks.values())
            await asyncio.wait_for(asyncio.gather(*tasks), 5)
            last = await host.dispatch({'method': 'close_session', 'params': params})
            assert last['status'] == 'already_absent' and last['absence_proved']
            assert last['release']['outstanding'] == [] and last['release']['released_at'] is not None
            assert last['close_id'] == params['close_id']
    asyncio.run(scenario())


def test_a_released_old_generation_receipt_cannot_close_its_successor():
    record = {'generation': 2, 'generation_history': [
        {'generation': 1, 'exited_at': 10, 'close': {'close_id': 'close:cc-fixture:1', 'state': 'closed'},
         'release': {'generation': 1, 'outstanding': [], 'released_at': 11}}]}
    before = copy.deepcopy(record)
    answer = close_task.receipt(record, 1, 'close:cc-fixture:1')
    assert answer['status'] == 'already_absent' and answer['release']['released_at'] == 11
    assert record == before
    with pytest.raises(ValueError):
        close_task.receipt(record, 0, 'close:cc-fixture:0')


def test_close_identity_validation_has_no_engine_policy_dependency():
    args = {'execution_id': 'cc-fixture', 'generation': 1, 'close_id': 'close:cc-fixture:1',
            'mode': 'operator', 'decided': {'kind': 'keeper', 'ref': 'fixture', 'attested': True}}
    assert close_task.validate_request(**args)['kind'] == 'keeper'
    for changes in ({'generation': True}, {'close_id': 'different'}, {'mode': 'forced'}):
        with pytest.raises(ValueError):
            close_task.validate_request(**{**args, **changes})


def test_seed_readback_is_zero_slot_and_does_not_run_private_collection(tmp_path, monkeypatch):
    from claude_headless import collection
    from claude_headless.collection import UNKNOWN_LEVEL
    from claude_headless.settlement import settlement_blockers
    from test_claude_headless_host import until
    # This stand-in answers initialize but offers no task-level snapshot. Keep that evidence unknown.
    monkeypatch.setattr(collection, 'READBACK_FRESH_SECONDS', .05)
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            session.record['background_level_known'] = False
            session.update()
            assert settlement_blockers(session.record, require_native=True) == [UNKNOWN_LEVEL]
            slots = {('fixture', n): asyncio.get_running_loop().create_future() for n in range(4)}
            host.close_tasks = dict(slots)
            args = {'execution_id': session.record['execution_id'], 'generation': session.generation}
            await session.command_lock.acquire()
            assert (await host.seed_readback(**args))['status'] == 'busy'
            session.command_lock.release()
            queued = await host.dispatch({'method': 'seed_readback', 'params': args})
            assert queued == {'ok': True, 'status': 'queued'}
            assert host.close_tasks == slots
            await until(lambda: not session.collection_in_progress)
            assert session.record.get('background_level_known') is False
            session.record['background_level_known'] = True  # local fixture for the separate already-known route
            assert (await host.seed_readback(**args))['status'] == 'already_known'
            assert not [row for row in session.record.get('items') or () if row['reason'].startswith('stalled:')]
            for future in slots.values():
                future.cancel()
            host.close_tasks.clear()
    asyncio.run(scenario())


def test_signal_boundary_rechecks_a_hold_after_delayed_durability(feed, monkeypatch, tmp_path, engine_wire):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        record = session.record
        record['settled_since'] = {'mono': 0, 'boot_id': BOOT_ID}
        assert close_task.close_gate(session, 'automatic')['ok']
        record['close'] = {'state': 'closing', 'generation': 1, 'close_id': request(record)['close_id'],
                           'mode': 'automatic', 'prior_state': 'ready', 'boundary_at': None,
                           'settled_since': copy.deepcopy(record['settled_since'])}
        record['state'] = 'closing'
        session._close_effect = asyncio.get_running_loop().create_future()
        entered, leave, signals = asyncio.Event(), asyncio.Event(), []
        calls = 0
        async def durable():
            nonlocal calls
            calls += 1
            if calls == 2:
                entered.set()
                await leave.wait()
        session.durable = durable
        monkeypatch.setattr(close_task, '_signal', lambda proof, sig: signals.append(sig))
        task = asyncio.create_task(close_task.run(feed, session, first_step='terminate'))
        await asyncio.wait_for(entered.wait(), 2)
        record['holds'] = [hold('stays', 'late hold', admitted_at=1,
                                admitted_by={'kind': 'dan', 'ref': 'fixture', 'attested': False})]
        leave.set()
        await asyncio.wait_for(task, 2)
        assert signals == [] and record['close']['preempted'] == 'close_preempted:held'
        assert session._close_effect.result() == 'preempted'
    asyncio.run(scenario())


def test_retained_signal_identity_is_not_reissued_after_host_restart(feed, monkeypatch, tmp_path, engine_wire):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        record = session.record
        record['close'] = {'state': 'closing', 'generation': 1, 'close_id': request(record)['close_id'],
                           'mode': 'operator', 'prior_state': 'ready', 'boundary_at': None,
                           'signal_intents': ['terminate']}
        record['state'] = 'closing'
        signals = []
        def send_signal(proof, sig):
            signals.append(sig)
            session.process.exit()
            return True
        async def wait_exit(owner, value, seconds):
            return value.process.returncode is not None
        monkeypatch.setattr(close_task, '_signal', send_signal)
        monkeypatch.setattr(close_task, '_wait_exit', wait_exit)
        await asyncio.wait_for(close_task.run(feed, session, first_step='terminate'), 2)
        assert signals == [signal.SIGKILL]
        assert record['close']['signal_intents'] == ['terminate', 'kill']
        assert record['release']['outstanding'] == []
    asyncio.run(scenario())


@pytest.mark.parametrize('witness', ['effect_started', 'signal_intents', 'claude_eof'])
@pytest.mark.parametrize('blocker', ['hold', 'activity'])
def test_preflight_never_preempts_an_irreversible_close(feed, monkeypatch, tmp_path, witness, blocker):
    async def scenario():
        session, _ = native(feed, monkeypatch, tmp_path)
        closing = {'state': 'closing', 'generation': 1, 'close_id': request(session.record)['close_id'],
                   'mode': 'automatic', 'prior_state': 'ready', 'boundary_at': None,
                   'settled_since': {'mono': 0, 'boot_id': BOOT_ID}}
        session.record.update(close=closing, state='closing', settled_since=None)
        if witness == 'claude_eof':
            session.record.pop('host_uuid')
            session.input_ended = asyncio.Event()
            session.input_ended.set()
        else:
            closing[witness] = True if witness == 'effect_started' else ['terminate']
        if blocker == 'hold':
            session.record['holds'] = [hold('stays', 'post-effect hold', admitted_at=1,
                admitted_by={'kind': 'dan', 'ref': 'fixture', 'attested': False})]
        else:
            session.record['boundary_at'] = {'mono': time.monotonic(), 'boot_id': BOOT_ID}
        before = copy.deepcopy(session.record)
        assert close_task.preflight(session) is True
        assert session.record == before and 'preempted' not in closing
    asyncio.run(scenario())


@pytest.mark.parametrize('close_mode', ['force', 'final', 'setup_cleanup', 'operator'])
@pytest.mark.parametrize('fault', ['infrastructure', 'close_fence', 'end_fence'])
def test_claude_writer_failure_resolves_engine_close_boundedly(tmp_path, monkeypatch, mode, close_mode, fault):
    """Actual channel writer and process: a storage failure never leaves the close effect future pending."""
    mode('group')
    monkeypatch.setattr(close_task, 'TERM_S', .1)
    monkeypatch.setattr(close_task, 'KILL_S', .1)
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'writer failure boundary')
            original = host.syncer.durable
            failures = []
            async def failed_fence(*args, **kwargs):
                if kwargs.get('session') is session and session.record.get('close', {}).get('close_id'):
                    is_end = kwargs.get('intent') is not None
                    if (fault == 'close_fence' and not is_end) or (fault == 'end_fence' and is_end):
                        failures.append(fault)
                        raise OSError('host_durability_unhealthy: injected writer fence failure')
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, 'durable', failed_fence)
            if fault == 'infrastructure':
                session.failed_storage(OSError('injected existing storage error'))
            answer = await asyncio.wait_for(host.close_session(**request(session.record, close_mode)), 2)
            forced = close_mode in ('force', 'final', 'setup_cleanup')
            if not forced:
                assert answer['status'] == 'preempted' and answer['code'].startswith('close_preempted:')
                assert session.record['close']['state'] == 'none'
                assert session.process.returncode is None and not session.input_ended.is_set()
            else:
                assert answer['status'] == 'admitted'
            effect = getattr(session, '_close_effect', None)
            if fault != 'infrastructure' or forced:
                assert effect is not None and effect.done()
                assert effect.result() == ('fallback_terminate' if forced else 'preempted')
            assert failures or fault == 'infrastructure'
            assert not [frame for frame in seen(session)
                        if (frame.get('request') or {}).get('subtype') == 'end_session']
            monkeypatch.setattr(host.syncer, 'durable', original)
            if forced:
                await until(lambda: session.process.returncode is not None)
            if session.infrastructure_error:
                session.clear_infrastructure_error('isolated writer fault repaired')
            if forced:
                await until(lambda: session.record.get('release', {}).get('released_at') is not None)
            await until(lambda: not getattr(host, 'close_tasks', {}))
    asyncio.run(scenario())


def test_claude_post_write_failure_resolves_without_fabricating_journaled_eof(tmp_path, monkeypatch, mode):
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'post-write failure boundary')
            original = session.process.stdin.drain
            async def failed_drain():
                if (session.record.get('close') or {}).get('effect_started'):
                    raise OSError('injected post-effect drain failure')
                await original()
            monkeypatch.setattr(session.process.stdin, 'drain', failed_drain)
            answer = await asyncio.wait_for(host.close_session(**request(session.record)), 2)
            assert answer['status'] == 'admitted'
            assert session._close_effect.done() and session._close_effect.result() == 'fallback_terminate'
            assert session.record['close']['effect_started']
            assert not session.record['close'].get('preempted') and not session.input_ended.is_set()
            assert stdin_closed_generation(host.store, session.sid) != session.generation
            monkeypatch.setattr(session.process.stdin, 'drain', original)
            await until(lambda: session.process.returncode is not None)
            session.clear_infrastructure_error('isolated drain repaired')
            await until(lambda: session.record.get('release', {}).get('released_at') is not None)
            await until(lambda: not host.close_tasks)
    asyncio.run(scenario())


def assert_unwritten_close_rolled_back(session, code, request_id=None):
    """Check live and persisted rollback, not just the caller's preempted receipt."""
    assert session.process.end_request is None
    assert getattr(session, '_close_control_id', None) is None
    assert session.record['pending_control_requests'] == []
    stored = session.store.get('sessions', session.sid)
    assert stored['pending_control_requests'] == []
    for record in (session.record, stored):
        assert record['close']['state'] == 'none' and record['close']['step'] is None
        assert record['close']['preempted'] == code
        assert not record['close'].get('effect_started')
    if request_id is not None:
        control = session.store.get('controls', session.sid, request_id)
        assert control['subtype'] == 'end_session' and control['status'] == 'withheld'
    assert not session.input_ended.is_set() and session.process.returncode is None
    assert stdin_closed_generation(session.store, session.sid) != session.generation
    assert not [frame for frame in seen(session)
                if (frame.get('request') or {}).get('subtype') == 'end_session']


@pytest.mark.parametrize('retry_mode', ['automatic', 'operator', 'handover', 'force'])
@pytest.mark.parametrize('boundary', ['close_fence', 'end_fence'])
def test_claude_pre_effect_preemption_rolls_back_control_and_allows_same_generation_retry(
        tmp_path, monkeypatch, mode, retry_mode, boundary):
    """Real channels: even preemption inside the durable write callback leaves a fresh close possible."""
    from test_engine_closes import mature
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'preempt the unwritten close')
            mature(session)
            generation = session.generation
            original = host.syncer.durable
            entered, leave = asyncio.Event(), asyncio.Event()
            request_ids = []
            async def fence(*args, **kwargs):
                if (kwargs.get('session') is session and session.record.get('close', {}).get('close_id')
                        and (kwargs.get('intent') is not None) == (boundary == 'end_fence')):
                    if session.process.end_request is not None:
                        request_ids.append(session.process.end_request['request_id'])
                    entered.set()
                    await leave.wait()
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, 'durable', fence)
            asked = asyncio.create_task(host.close_session(**request(session.record, 'automatic')))
            await asyncio.wait_for(entered.wait(), 3)
            session.record['holds'] = [hold('stays', 'late pre-effect hold', admitted_at=time.time(),
                admitted_by={'kind': 'dan', 'ref': 'fixture', 'attested': False})]
            session.update()
            leave.set()
            answer = await asyncio.wait_for(asked, 3)
            assert answer['status'] == 'preempted' and answer['code'] == 'close_preempted:held'
            await until(lambda: not host.close_tasks and not session.writer_busy)
            assert_unwritten_close_rolled_back(session, answer['code'], request_ids[0] if request_ids else None)
            assert len(request_ids) == int(boundary == 'end_fence')
            monkeypatch.setattr(host.syncer, 'durable', original)
            session.record['holds'] = []
            mature(session)
            session.settled_since = session.record['settled_since']
            session.update()
            gate = close_task.close_gate(session, 'automatic')
            assert gate['ok'] is True, gate
            retry = await asyncio.wait_for(host.close_session(**request(session.record, retry_mode)), 3)
            assert retry['status'] == 'admitted' and session._close_effect.done()
            await until(lambda: session.record.get('release', {}).get('released_at') is not None)
            ends = [frame for frame in seen(session) if (frame.get('request') or {}).get('subtype') == 'end_session']
            assert len(ends) == 1 and ends[0]['request_id'] not in request_ids
            assert session.generation == generation and session.process.returncode is not None
            assert session.record['release']['outstanding'] == []
    asyncio.run(scenario())


@pytest.mark.parametrize('retry_mode', ['automatic', 'operator', 'handover', 'force'])
def test_claude_end_fence_storage_failure_retires_unwritten_control_before_retry(
        tmp_path, monkeypatch, mode, retry_mode):
    """The real non-force writer failure is recoverable on the same live channel generation."""
    from test_engine_closes import mature
    mode('group')
    async def scenario():
        async with hosted(tmp_path) as host:
            session = await launch(host, tmp_path)
            await send(session, 'fail the unwritten close fence')
            mature(session)
            generation = session.generation
            original, request_ids = host.syncer.durable, []
            async def failed_fence(*args, **kwargs):
                if (kwargs.get('session') is session and kwargs.get('intent') is not None
                        and session.record.get('close', {}).get('close_id')):
                    request_ids.append(session.process.end_request['request_id'])
                    raise OSError('host_durability_unhealthy: injected end fence failure')
                return await original(*args, **kwargs)
            monkeypatch.setattr(host.syncer, 'durable', failed_fence)
            answer = await asyncio.wait_for(host.close_session(**request(session.record, 'operator')), 3)
            assert answer['status'] == 'preempted' and answer['code'] == 'close_preempted:durability_unavailable'
            await until(lambda: not host.close_tasks and not session.writer_busy)
            assert len(request_ids) == 1 and session.infrastructure_error == 'OSError'
            assert_unwritten_close_rolled_back(session, answer['code'], request_ids[0])
            monkeypatch.setattr(host.syncer, 'durable', original)
            session.clear_infrastructure_error('isolated end fence repaired')
            await until(lambda: not session.collection_in_progress and not session.control_tasks
                        and not session.record.get('pending_control_requests') and not session.writer_busy)
            mature(session)
            session.settled_since = session.record['settled_since']
            session.update()
            gate = close_task.close_gate(session, 'automatic')
            assert gate['ok'] is True, gate
            retry = await asyncio.wait_for(host.close_session(**request(session.record, retry_mode)), 3)
            assert retry['status'] == 'admitted' and session._close_effect.done()
            await until(lambda: session.record.get('release', {}).get('released_at') is not None)
            ends = [frame for frame in seen(session) if (frame.get('request') or {}).get('subtype') == 'end_session']
            assert len(ends) == 1 and ends[0]['request_id'] != request_ids[0]
            assert session.generation == generation and session.process.returncode is not None
            assert session.record['release']['outstanding'] == []
    asyncio.run(scenario())
