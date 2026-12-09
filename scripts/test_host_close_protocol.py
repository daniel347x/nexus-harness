"""R2 actuator evidence on real host handlers and writers, with no live service or substitute close policy."""
import asyncio
import copy
import importlib
import json
import signal
import sys
from types import ModuleType

import pytest

from claude_headless import close_task
from session_card import hold
from claude_headless.collector import BOOT_ID
from test_neon_close_task import native, feed  # noqa: F401
from test_claude_syncer_group import hosted, launch, send


@pytest.fixture
def engine_wire(monkeypatch):
    """The F1 base lacks R1's module. Inject only its frozen mode-mapping interface, never may_close policy."""
    try:
        importlib.import_module('engine.meta.closes')
    except ModuleNotFoundError:
        wire = ModuleType('engine.meta.closes')
        wire.card_close_mode = lambda mode: 'forced' if mode in ('force', 'setup_cleanup') else mode
        monkeypatch.setitem(sys.modules, 'engine.meta.closes', wire)


def request(record, mode='operator'):
    eid, gen = record['execution_id'], record['generation']
    return {'execution_id': eid, 'generation': gen, 'close_id': f'close:{eid}:{gen}', 'mode': mode,
            'decider': {'kind': 'keeper', 'ref': 'R2 protocol fixture', 'attested': True}}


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
