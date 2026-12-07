"""P2 §4.4, H2.2: the writer owns a monotonic span; activity and holds restart it."""
import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import antigravity
from claude_headless.antigravity import Native, Runtime
from claude_headless.host import NativeSession
from claude_headless.store import Store
from test_agy_context import model_row, record_at, source_at

REAL_MONOTONIC = antigravity.time.monotonic


def mask_clock_times(record):
    """Mask only actual sampling times for independent twins; retain nullability, boot and all frontier facts."""
    def stamp(value):
        if isinstance(value, dict):
            assert type(value.get('mono')) in (int, float)
            assert type(value.get('at')) in (int, float)
            value['mono'] = value['at'] = 0
    stamp(record.get('settled_since'))
    stamp(record.get('boundary_at'))
    stamp((record.get('settled_observation') or {}).get('boundary'))
    restored = record.get('settled_restore') or {}
    stamp(restored.get('span'))
    stamp((restored.get('snapshot') or {}).get('boundary'))
    card = record.get('card1') or {}
    stamp(card.get('settled_since'))
    stamp((card.get('turn') or {}).get('boundary_at'))
    return record


@pytest.fixture
def seat(tmp_path, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(antigravity, 'BOOT_ID', 'fixture boot', raising=False)
    monkeypatch.setattr(antigravity.time, 'monotonic', lambda: now[0])
    store = Store(tmp_path / 'host')
    host = SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None, monotonic=lambda: now[0])
    runtime = Runtime(host)
    _acct = {'identity': 'a' * 16, 'label': 'neon:fixture'}
    runtime.login_account_reader = lambda: dict(_acct)
    record = record_at(tmp_path)
    record.update(state='ready', setup_complete=True, own_turn='idle', fully_idle=True, turned_generation=1,
                  tasks={'coverage': 'complete', 'items': []}, wake_pending=False, pending_inputs=[],
                  account={**_acct, 'read_at': 1.0},
                  process_witness={'pid': 12345, 'start_ticks': 42, 'boot_id': antigravity.BOOT_ID},
                  pid=12345, acp_offsets={'stdout': 0, 'stderr': 0},
                  context_binding_hash=antigravity.sha(b'fixture binding'))
    session = Native(runtime, record, 'fixture binding', None)
    reference = source_at(tmp_path, record, [model_row(0)])
    session.transcript.observe(reference)
    source = session.transcript.source()
    source['reconciled'] = True
    store.agy_put('source', session.sid, source, 1)
    session.last_hook_reference = reference
    runtime.sessions[session.sid] = session
    session.save()
    yield runtime, session, now, reference
    store.db.close()


def test_the_settling_write_sets_the_span_and_an_unrelated_write_preserves_it(seat):
    _runtime, session, now, _reference = seat
    span = copy.deepcopy(session.record['settled_since'])
    assert span['mono'] == 100 and span['boot_id'] == antigravity.BOOT_ID and span['at'] > 0
    now[0] = 200
    session.record['last_words'] = 'An unrelated stored display fact.'
    session.save()
    assert session.record['settled_since'] == span


def test_a_hold_clears_the_span_and_release_starts_a_new_one(seat):
    _runtime, session, now, _reference = seat
    from session_card import decider, hold
    session.record['holds'] = [hold('tenure', 'fixture', admitted_at=1,
                                    admitted_by=decider('session', 'fixture'))]
    session.save()
    assert session.record['settled_since'] is None
    now[0] = 250
    session.record['holds'][0]['released'] = {'at': 1, 'decider': {'kind': 'collector', 'ref': 'fixture'}}
    session.save()
    assert session.record['settled_since']['mono'] == 250


def test_a_hook_clears_the_span_and_records_who_started_the_turn(seat):
    runtime, session, now, reference = seat
    now[0] = 200
    raw = json.dumps({**reference, 'hookEventName': 'PreInvocation', 'initialNumSteps': 1, 'invocationNum': 1})
    asyncio.run(runtime.hook(execution_id=session.record['execution_id'], generation=1,
                             binding='fixture binding', raw=raw, instance_id='fixture invocation'))
    assert session.record['settled_since'] is None
    assert session.record['boundary_at']['mono'] == 200
    assert session.record['turn_started_by'] == 'runtime'
    assert session.record['turned_generation'] == 1


@pytest.mark.parametrize('input_fact', ['receipt', 'active response'])
def test_a_pre_invocation_attributes_an_input_turn(seat, input_fact):
    runtime, session, _now, reference = seat
    if input_fact == 'receipt':
        session.store.agy_put('receipt', session.sid, {
            'message_uuid': str(uuid.uuid4()), 'generation': 1, 'admitted': True, 'responded': False,
            'submitted': 'fixture', 'native_before_step': -1}, 'fixture receipt')
    else:
        session.record['active_response'] = 'fixture response'
    raw = json.dumps({**reference, 'hookEventName': 'PreInvocation', 'initialNumSteps': 1})
    asyncio.run(runtime.hook(execution_id=session.record['execution_id'], generation=1,
                             binding='fixture binding', raw=raw, instance_id='fixture input invocation'))
    assert session.record['turn_started_by'] == 'input'


def test_an_admitted_input_clears_the_span_and_stamps_the_boundary(seat):
    _runtime, session, now, _reference = seat
    now[0] = 200

    async def run():
        await session.send(1, str(uuid.uuid4()), 'fixture', 'fixture')
        assert session.record['settled_since'] is None
        assert session.record['boundary_at']['mono'] == 200
        for task in session.prompt_tasks.values():
            task.cancel()
        await asyncio.gather(*session.prompt_tasks.values(), return_exceptions=True)

    asyncio.run(run())


def test_a_frame_restarts_a_still_settled_span(seat):
    _runtime, session, now, _reference = seat
    now[0] = 200
    session.project({'method': 'session/update', 'params': {'update': {
        'sessionUpdate': 'usage_update', 'size': 1048576}}}, 'fixture frame')
    assert session.record['settled_since']['mono'] == 200
    assert session.record['boundary_at']['mono'] == 200


@pytest.mark.parametrize('bytes_restart', [True, False])
def test_output_bytes_stamp_at_most_once_a_minute_and_follow_m7(seat, monkeypatch, bytes_restart):
    _runtime, session, now, _reference = seat
    monkeypatch.setattr(antigravity, 'OUTPUT_BYTES_RESTART_SETTLEMENT', bytes_restart, raising=False)
    before = copy.deepcopy(session.record['settled_since'])
    now[0] = 200
    assert session.native_boundary(output_bytes=True)
    session.save()
    first = copy.deepcopy(session.record['boundary_at'])
    assert session.record['settled_since']['mono'] == (200 if bytes_restart else before['mono'])
    now[0] = 259
    assert not session.native_boundary(output_bytes=True)
    assert session.record['boundary_at'] == first
    now[0] = 260
    assert session.native_boundary(output_bytes=True)
    session.save()
    assert session.record['boundary_at']['mono'] == 260


def test_the_stored_containers_exist_on_both_records(seat):
    _runtime, session, _now, _reference = seat
    assert all(name in session.record for name in ('holds', 'items', 'close', 'release'))
    assert session.record['close']['generation'] == 1
    cc = NativeSession.__new__(NativeSession)
    cc.record = {'native_uuid': str(uuid.uuid4()), 'execution_id': 'cc-fixture', 'generation': 1,
                 'owner': 'host', 'state': 'ready', 'native_session_state': 'idle', 'native_state_required': True,
                 'background_level_known': True, 'primary_turn_open': False}
    cc.sid, cc.store, cc.host = cc.record['native_uuid'], session.store, session.host
    cc.settled_since, cc.settlement_probe = None, None
    cc.update()
    assert all(name in cc.record for name in ('holds', 'items', 'close', 'release'))
    from session_card import decider, hold
    cc.record['holds'] = [hold('tenure', 'fixture', admitted_at=1, admitted_by=decider('session', 'fixture'))]
    cc.update()
    assert cc.record['settled_since'] is None


@pytest.mark.parametrize('change', ['none', 'boot', 'offset', 'committed byte', 'hook', 'witness'])
def test_reconstruct_preserves_only_an_unchanged_same_boot_span(seat, monkeypatch, change):
    runtime, session, now, _reference = seat
    if change == 'committed byte':
        session.native_boundary(output_bytes=True)
        session.save()
        now[0] = 101
        assert not session.native_boundary(output_bytes=True)  # Coalesced bytes still change the restore proof.
        session.record['acp_offsets']['stdout'] = 1
        session.save()
    record = copy.deepcopy(session.record)
    record['channels'] = 1
    run = Path(record['run_dir'])
    for name in ('stdout', 'stderr'):
        (run / f'{name}.bin').write_bytes(b'')
    if change == 'boot':
        record['settled_since']['boot_id'] = 'another boot'
    elif change == 'offset':
        (run / 'stdout.bin').write_bytes(b'\n')
    elif change == 'committed byte':
        (run / 'stdout.bin').write_bytes(b'x')
    elif change == 'hook':
        (run / 'hooks.bin').write_bytes(b'new hook\n')
    elif change == 'witness':
        record['process_witness']['start_ticks'] += 1
    process = SimpleNamespace(returncode=None, close_readers=lambda: None)
    monkeypatch.setattr(antigravity, 'owner_evidence', lambda _record: {
        'observed_process': record['process_witness'], 'lock_held': True})
    monkeypatch.setattr(antigravity.channels, 'attach', lambda *args, **kwargs: process)
    runtime.sessions.clear()
    now[0] = 300
    runtime.reconstruct(record)
    adopted = runtime.sessions[session.sid]
    adopted.save()  # The activation prefix scan may save while R2 still marks the source unfinished.
    assert adopted.record['settled_since'] is None
    # Reconstruction marks observation unfinished. Its first complete observation must not invent elapsed grace.
    source = adopted.transcript.source()
    source['reconciled'] = True
    adopted.store.agy_put('source', adopted.sid, source, 1)
    adopted.save()
    assert adopted.record['settled_since']['mono'] == (100 if change == 'none' else 300)


@pytest.mark.parametrize('stream', ['stdout', 'stderr'])
def test_unframed_output_reaches_the_byte_boundary(seat, stream):
    _runtime, session, now, _reference = seat
    now[0] = 200

    class Reader:
        def __init__(self):
            self.chunks = iter([b'partial native output', b''])

        async def read(self, size):
            return next(self.chunks)

    session.process = SimpleNamespace(**{stream: Reader()})
    asyncio.run(getattr(session, stream)())
    assert session.record['boundary_at']['mono'] == 200
    assert session.record['settled_since']['mono'] == 200


def test_bound_context_is_a_native_boundary_but_a_stored_read_is_not(seat):
    runtime, session, now, _reference = seat
    now[0] = 200
    asyncio.run(runtime.dispatch('context', execution_id=session.record['execution_id'],
                                 generation=1, binding='fixture binding'))
    assert session.record['boundary_at']['mono'] == 200
    before = copy.deepcopy(session.record['settled_since'])
    now[0] = 300
    from test_agy_runtime import stored
    stored(runtime, 'state', execution_id=session.record['execution_id'])
    assert session.record['settled_since'] == before
    assert session.record['boundary_at']['mono'] == 200


def test_the_settling_frame_records_its_final_committed_offset(seat):
    _runtime, session, now, _reference = seat
    now[0] = 200
    raw = (json.dumps({'method': 'session/update', 'params': {'update': {
        'sessionUpdate': 'usage_update', 'size': 1048576}}}) + '\n').encode()
    path = Path(session.record['run_dir']) / 'stdout.bin'
    path.write_bytes(raw)

    class Reader:
        def __init__(self, fd):
            self.fd, self.path, self.offset, self.checkpoint = fd, path, 0, 0
            self.chunks = iter([raw, b''])

        async def read(self, size):
            data = next(self.chunks)
            self.offset += len(data)
            return data

    with path.open('rb') as source:
        session.on_channels = True
        session.backlog = {'stdout': 0}
        session.process = SimpleNamespace(stdout=Reader(source.fileno()), pause=lambda: None)
        asyncio.run(session.stdout())
    assert session.record['settled_since']['mono'] == 200
    assert session.record['settled_observation']['offsets']['stdout'] == len(raw)


def test_a_coalesced_byte_ends_a_warm_restore_candidate(seat, monkeypatch):
    runtime, session, now, _reference = seat
    now[0] = 200
    session.native_boundary()
    session.save()
    record = copy.deepcopy(session.record)
    record['channels'] = 1
    for name in ('stdout', 'stderr'):
        (Path(record['run_dir']) / f'{name}.bin').write_bytes(b'')
    monkeypatch.setattr(antigravity, 'owner_evidence', lambda _record: {
        'observed_process': record['process_witness'], 'lock_held': True})
    monkeypatch.setattr(antigravity.channels, 'attach', lambda *args, **kwargs: SimpleNamespace(
        returncode=None, close_readers=lambda: None))
    runtime.sessions.clear()
    now[0] = 210
    runtime.reconstruct(record)
    adopted = runtime.sessions[session.sid]
    assert adopted.record.get('settled_restore')
    assert adopted.native_boundary(output_bytes=True)  # Save the lost proof, without a second minute stamp.
    assert adopted.record['boundary_at']['mono'] == 200
    adopted.save()
    source = adopted.transcript.source()
    adopted.store.agy_put('source', adopted.sid, {**source, 'reconciled': True}, 1)
    adopted.save()
    assert adopted.record['settled_since']['mono'] == 210


def test_the_live_view_uses_its_hosts_monotonic_clock(seat, monkeypatch):
    runtime, session, now, reference = seat
    monkeypatch.setattr(antigravity.time, 'monotonic', REAL_MONOTONIC)
    now[0] = 200
    source = session.transcript.source()
    session.store.agy_put('source', session.sid, {**source, 'reconciled': False}, 1)
    runtime.reconcile_owned(session.view(reference))
    assert session.record['settled_since']['mono'] == 200
