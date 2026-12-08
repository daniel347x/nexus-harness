"""An operator force-close of a Neon execution sticks: the latch, its interrupted prompt reply, and reopen.

Manager 378-a force-closed Neon 378 generation 2 (``decider={'kind': 'dan', ...}``, ``force=True``). The interrupted
prompt was answered with JSON-RPC ``-32603`` and recorded as a protocol crash; twenty seconds later the Engine
keeper's delivery called ``resume`` and started generation 3, resetting ``close.state`` to ``'none'``. These tests pin
the latch, the interrupted classification and the explicit ``reopen`` that alone lifts it.
"""
import asyncio
import copy
import os
import time
import uuid

import pytest

import session_card
import claude_headless.collector  # noqa: F401 — bind collector.may_close before monkeypatching session_card.may_close
from claude_headless import antigravity, close_task
from claude_headless.agy_lifecycle import agy_attach_blockers
from claude_headless.antigravity import Native, Runtime
from claude_headless.errors import OPERATOR_FORCE_CLOSED, error_code
from claude_headless.store import Store, private_dir
from test_agy_context import record_at

ACCOUNT = {'identity': 'a' * 16, 'label': 'neon:fixture'}
DAN = {'kind': 'dan', 'ref': 'dan --force', 'attested': False}
MANAGER = {'kind': 'manager', 'ref': 'Manager 378-a', 'attested': False}
COLLECTOR = {'kind': 'collector', 'ref': 'close:final', 'attested': True}


def _runtime(store, root):
    host = type('HostStub', (), {
        'store': store, 'root': root, 'socket_path': root / 'host.sock',
        'changed': asyncio.Event(), 'syncer': None, 'collector': None,
        'launch_lock': asyncio.Lock(), 'warm': {}, 'sessions': {},
    })()
    return Runtime(host)


def _live_record(root, **extra):
    record = record_at(root, native=str(uuid.uuid4()))
    record.update(owner='owned', state='ready', setup_complete=True, own_turn='idle',
                  final_response={'stopReason': 'end_turn'}, fully_idle=True,
                  tasks={'coverage': 'complete', 'items': []}, pending_inputs=[], wake_pending=False,
                  cwd=str(private_dir(root / 'cwd')), system_prompt='fixture prompt',
                  account=copy.deepcopy(ACCOUNT))
    record.update(extra)
    return record


def _gone_record(root, *, force_closed=False):
    record = _live_record(root)
    record.update(owner='gone', state='exited', process_witness=None, pid=None)
    record['close'] = {'state': 'closed', 'step': None, 'generation': record['generation'], 'timed_out': False,
                       'finished_by': 'sigterm', 'decider': copy.deepcopy(DAN),
                       'requested_at': 1.0, 'closed_at': 2.0}
    if force_closed:
        record['operator_force_closed'] = {'decider': copy.deepcopy(DAN), 'generation': record['generation'],
                                           'mode': 'forced', 'at': 1.0}
    return record


def _open_gate(store, runtime):
    acct = dict(ACCOUNT)
    runtime.login_account_reader = lambda: dict(acct)
    store.meta_put('lifecycle.neon_gate', {'state': 'open', 'epoch': 1, 'account': dict(acct), 'at': 1.0,
                                           'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture'})


def _stub_attach(monkeypatch):
    """No agy spawn and no real order/prefix work: the admission and its record are what this test reads."""
    async def no_op(*args, **kwargs):
        return None

    def reconciled(store, record, prior_gen, new_gen, *, mode, prefix_verification=None):
        return {'continuity_ok': True, 'prior_unsettled_inputs': [], 'source': {}}

    monkeypatch.setattr(Native, 'setup', no_op)
    monkeypatch.setattr(Runtime, 'scan_schedule_prefix', no_op)
    monkeypatch.setattr(Runtime, '_ensure_order_ready', no_op)
    monkeypatch.setattr(antigravity, 'reconcile_history_on_attach', reconciled)


def _admit_without_the_close_act(monkeypatch):
    """Keep Runtime.close's admission and its durable latch; run no host-owned close, no process, no census."""
    monkeypatch.setattr(session_card, 'may_close',
                        lambda card, *, mode, **kw: {'ok': True, 'code': None, 'eligible_at': None})
    monkeypatch.setattr(close_task, 'start',
                        lambda owner, session, *, first_step='rpc': asyncio.ensure_future(asyncio.sleep(0)))


def _close(store, runtime, record, monkeypatch, **kwargs):
    session = Native(runtime, record, None, None)
    runtime.sessions[record['host_uuid']] = session
    _admit_without_the_close_act(monkeypatch)
    answer = asyncio.run(runtime.close(record['execution_id'], timeout=5, **kwargs))
    return session, answer


# ---------------------------------------------------------------------------------------------------------
# The latch
# ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('kwargs,latched', [
    ({'force': True, 'decider': DAN}, True),
    ({'force': True, 'decider': MANAGER}, True),
    ({'_internal_mode': 'final', 'decider': COLLECTOR}, False),
    ({'only_if_idle': True, 'decider': DAN}, False),
])
def test_only_an_operator_forced_close_latches_operator_force_closed(tmp_path, monkeypatch, kwargs, latched):
    store = Store(tmp_path / 'store')
    record = _live_record(tmp_path)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    _close(store, runtime, record, monkeypatch, **kwargs)
    latch = record.get('operator_force_closed')
    assert bool(latch) is latched
    assert record['close']['state'] == 'closing'
    # card/1 reads record['close'] strictly: the latch never lives there.
    assert 'operator_force_closed' not in record['close']
    if latched:
        assert latch['decider']['kind'] == kwargs['decider']['kind']
        assert latch['generation'] == record['generation'] == 1
        assert latch['mode'] == 'forced'
        assert latch['at'] == record['close']['requested_at']
        assert store.agy_get('execution', record['host_uuid'])['operator_force_closed'] == latch


# ---------------------------------------------------------------------------------------------------------
# The interrupted prompt reply
# ---------------------------------------------------------------------------------------------------------

def _prompt_session(tmp_path):
    store = Store(tmp_path / 'store')
    record = _live_record(tmp_path)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    session = Native(runtime, record, None, None)
    runtime.sessions[record['host_uuid']] = session
    mid = str(uuid.uuid4())
    store.agy_put('receipt', session.sid, {
        'message_uuid': mid, 'generation': 1, 'rpc_id': 'rpc-1', 'accepted_at': 1.0,
        'original': 'work', 'submitted': 'work', 'status': 'admitted'}, mid)
    record['pending_inputs'] = [mid]
    return store, runtime, session, record


def _native_exit_frame():
    return {'jsonrpc': '2.0', 'id': 'rpc-1',
            'error': {'code': -32603,
                      'message': 'The Antigravity process serving this session exited unexpectedly'}}


@pytest.mark.parametrize('closing', [True, False])
def test_a_prompt_error_during_an_admitted_close_is_interrupted_not_a_protocol_crash(tmp_path, closing):
    store, runtime, session, record = _prompt_session(tmp_path)
    if closing:
        record.update(state='closing', close={'state': 'closing', 'step': 'rpc', 'generation': 1})
    session.prompt_response('rpc-1', _native_exit_frame(), 7)
    if closing:
        assert record['terminal_error']['category'] == 'interrupted'
        assert 'protocol_unknown_reason' not in record
    else:
        assert record['terminal_error']['category'] == 'protocol'
        assert record['protocol_unknown_reason'] == 'native prompt response has no current Stop hook witness'


# ---------------------------------------------------------------------------------------------------------
# The refusal, and the one explicit reopen
# ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('operation', ['resume', 'load'])
def test_a_force_closed_execution_refuses_resume_and_load_with_force_closed(tmp_path, monkeypatch, operation):
    store = Store(tmp_path / 'store')
    record = _gone_record(tmp_path, force_closed=True)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    _open_gate(store, runtime)
    _stub_attach(monkeypatch)  # a bug that proceeded would create a generation, never spawn agy here
    with pytest.raises(RuntimeError) as raised:
        asyncio.run(getattr(runtime, operation)(execution_id=record['execution_id']))
    assert error_code(raised.value) == OPERATOR_FORCE_CLOSED
    assert 'force-closed' in str(raised.value) and 'reopen' in str(raised.value)
    assert raised.value.extra['execution_id'] == record['execution_id']
    assert raised.value.extra['operator_force_closed']['decider']['kind'] == 'dan'
    current = store.agy_get('execution', record['host_uuid'])
    assert current['owner'] == 'gone' and current['close']['state'] == 'closed'
    assert current['generation'] == 1
    assert current['operator_force_closed'] == record['operator_force_closed']
    assert record['host_uuid'] not in runtime.sessions


def test_agy_attach_blockers_names_the_operator_force_close_unless_reopen(tmp_path):
    record = _gone_record(tmp_path, force_closed=True)
    evidence = {'process_checked': False, 'process_absent': False, 'lock_held': None}
    blockers = agy_attach_blockers(record, None, evidence)
    assert any('force-closed by the operator (dan)' in row and 'reopen' in row for row in blockers), blockers
    assert agy_attach_blockers(record, None, evidence, reopen=True) == []


def test_an_explicit_reopen_archives_the_latch_and_attaches_the_next_generation(tmp_path, monkeypatch):
    store = Store(tmp_path / 'store')
    record = _gone_record(tmp_path, force_closed=True)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    _open_gate(store, runtime)
    _stub_attach(monkeypatch)
    answer = asyncio.run(runtime.resume(execution_id=record['execution_id'], reopen=True,
                                        decider={'kind': 'manager', 'ref': 'Manager 378-a'}))
    current = store.agy_get('execution', record['host_uuid'])
    assert answer['generation'] == current['generation'] == 2
    assert 'operator_force_closed' not in current
    assert current['owner'] == 'owned'
    entry = current['generation_history'][-1]
    assert entry['operator_force_closed']['decider']['kind'] == 'dan'
    assert entry['reopened_by']['kind'] == 'manager'


def test_reopen_must_be_a_boolean(tmp_path):
    store = Store(tmp_path / 'store')
    record = _gone_record(tmp_path, force_closed=True)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    with pytest.raises(ValueError, match='reopen must be a boolean'):
        asyncio.run(runtime.resume(execution_id=record['execution_id'], reopen='yes'))


@pytest.mark.parametrize('decider,message', [
    (None, 'decider is required'),
    ({'kind': 'collector', 'ref': 'rule:5'}, "not 'collector'"),
    ({'kind': 'session', 'ref': 'agy-00000000'}, "not 'session'"),
    ({'kind': 'keeper', 'ref': 'delivery'}, "not 'keeper'"),
    ({'kind': 'watch_seat', 'ref': 'seat'}, "not 'watch_seat'"),
])
def test_reopen_without_a_dan_or_manager_decider_is_refused_and_writes_nothing(tmp_path, monkeypatch, decider, message):
    """TE5SN4 condition (b): reopen is the operator's own escape hatch, never an automatic caller's. A rejected
    reopen writes nothing at all: no generation, no gate read, no latch change."""
    store = Store(tmp_path / 'store')
    record = _gone_record(tmp_path, force_closed=True)
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    _open_gate(store, runtime)
    _stub_attach(monkeypatch)

    def forbidden(*args, **kwargs):
        pytest.fail('a refused reopen must not reach admission')
    monkeypatch.setattr(Runtime, 'admit_generation', forbidden)
    with pytest.raises(ValueError, match=message):
        asyncio.run(runtime.resume(execution_id=record['execution_id'], reopen=True, decider=decider))
    current = store.agy_get('execution', record['host_uuid'])
    assert current['generation'] == 1 and current['owner'] == 'gone'
    assert current['close']['state'] == 'closed'
    assert current['operator_force_closed'] == record['operator_force_closed']
    assert record['host_uuid'] not in runtime.sessions


def test_the_latch_survives_native_save_the_close_task_save_and_reconstruct(tmp_path):
    """TE5SN4 condition (a): nothing but an explicit reopen clears the latch, and the three writers that persist a
    record during or after a close keep it."""
    store = Store(tmp_path / 'store')
    record = _gone_record(tmp_path, force_closed=True)
    record.update(owner='owned', state='closing', channels=None,
                  close={**record['close'], 'state': 'closing', 'closed_at': None})
    store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    session = Native(runtime, record, None, None)
    runtime.sessions[record['host_uuid']] = session
    latch = copy.deepcopy(record['operator_force_closed'])

    session.save()  # Native.save: the writer's own persist
    assert store.agy_get('execution', record['host_uuid'])['operator_force_closed'] == latch

    close_task._save(session)  # the close task's persist of the closing generation
    assert store.agy_get('execution', record['host_uuid'])['operator_force_closed'] == latch

    runtime.sessions.clear()  # reconstruction loads the stored record and writes it back
    runtime.reconstruct(store.agy_get('execution', record['host_uuid']))
    assert store.agy_get('execution', record['host_uuid'])['operator_force_closed'] == latch


def test_oc_agy_sends_reopen_and_its_decider_only_when_reopen_is_explicit(monkeypatch):
    """Every automatic caller (the Door's AgyAdapter, oc_steer, the Manager App) keeps oc_agy's old exact request."""
    import background_seat_policy
    import oc_agy
    calls = []
    host = object()
    monkeypatch.setattr(background_seat_policy, 'check_record', lambda record: None)
    monkeypatch.setattr(oc_agy, 'supports_resume', lambda h: True)
    monkeypatch.setattr(oc_agy, 'supports_load', lambda h: True)
    monkeypatch.setattr(oc_agy, 'state', lambda h, eid: {'execution_id': eid})
    monkeypatch.setattr(oc_agy, 'call',
                        lambda h, method, **kw: calls.append((method, kw)) or {'execution_id': 'agy-1'})
    assert oc_agy.resume(host, 'agy-1')['execution_id'] == 'agy-1'
    assert calls[-1] == ('resume', {'execution_id': 'agy-1'})
    assert oc_agy.load(host, 'agy-1')['execution_id'] == 'agy-1'
    assert calls[-1] == ('load', {'execution_id': 'agy-1'})
    oc_agy.resume(host, 'agy-1', reopen=True, decider={'kind': 'dan', 'ref': 'dan'})
    assert calls[-1][1]['reopen'] is True and calls[-1][1]['decider']['kind'] == 'dan'
    with pytest.raises(oc_agy.SeatError, match='manual escape hatch'):
        oc_agy.resume(host, 'agy-1', reopen=True)
    assert len(calls) == 3


# ---------------------------------------------------------------------------------------------------------
# Closes that are not an operator force-close still resume with no reopen
# ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('origin,kwargs', [
    ('real_crash', None),
    ('collector_close', {'_internal_mode': 'final', 'decider': COLLECTOR}),
    ('idle_operator_close', {'only_if_idle': True, 'decider': DAN}),
])
def test_a_real_crash_a_collector_close_and_an_idle_operator_close_still_resume(tmp_path, monkeypatch, origin, kwargs):
    store = Store(tmp_path / 'store')
    if kwargs is None:
        record = _gone_record(tmp_path, force_closed=False)
        store.agy_put('execution', record['host_uuid'], record)
    else:
        record = _live_record(tmp_path)
        store.agy_put('execution', record['host_uuid'], record)
        runtime = _runtime(store, tmp_path)
        _close(store, runtime, record, monkeypatch, **kwargs)
        assert 'operator_force_closed' not in record
        # the host-owned close ends the frontend: this generation is now absent
        record.update(owner='gone', state='exited', process_witness=None,
                      close={**record['close'], 'state': 'closed', 'closed_at': time.time()})
        store.agy_put('execution', record['host_uuid'], record)
    runtime = _runtime(store, tmp_path)
    _open_gate(store, runtime)
    _stub_attach(monkeypatch)
    answer = asyncio.run(runtime.resume(execution_id=record['execution_id']))
    assert answer['generation'] == 2
    session = runtime.sessions[record['host_uuid']]
    if session.lock_fd is not None:
        os.close(session.lock_fd)
