"""Stored native feed and gone-owner truth; no real native seat or live service."""
import copy
import fcntl
import os
import uuid

import pytest

import oc_agy
from claude_headless.antigravity import Runtime, owner_evidence, phase
from claude_headless.store import Store
from types import SimpleNamespace


def execution(**values):
    sid = str(uuid.uuid4())
    return {
        'host_uuid': sid, 'execution_id': 'agy-' + sid, 'backend': 'antigravity',
        'generation': 1, 'owner': 'owned', 'durability': 'verified', 'state': 'ready',
        'setup_complete': True, 'choices': {'verified': True}, 'own_turn': 'idle',
        'tasks': {'coverage': 'complete', 'items': []}, 'wake_pending': False,
        'fully_idle': True, 'pending_inputs': [], 'active_response': None,
        'final_response': {'stopReason': 'end_turn'},
        'hook_coverage': {'state': 'observed', 'counts': {}}, **values,
    }


def delivery(**values):
    return {'results': [], 'complete': True, 'required_incomplete': False,
            'observation_pending': False, **values}


def test_gone_owner_running_history_is_attention_not_running():
    record = execution(owner='gone', own_turn='running', fully_idle=None,
                       final_response=None, active_response='old RPC', pending_inputs=['old input'])
    before = copy.deepcopy(record)
    assert phase(record, delivery()) == 'attention'
    assert record == before


@pytest.mark.parametrize('change', [
    {'own_turn': 'running'}, {'pending_inputs': ['unresolved input']},
    {'active_response': 'old RPC'}, {'final_response': None}, {'fully_idle': None},
    {'wake_pending': True}, {'tasks': {'coverage': 'unknown', 'items': []}},
    {'protocol_unknown_reason': 'unresolved native setup'},
    {'terminal_error': 'legacy terminal error'}, {'choices': {'verified': False}},
])
def test_gone_without_all_settled_facts_is_attention(change):
    assert phase(execution(owner='gone', **change), delivery()) == 'attention'


def test_gone_done_and_unknown_ownership_keep_the_six_value_oracle():
    assert phase(execution(owner='gone'), delivery()) == 'done'
    assert phase(execution(owner='unknown', own_turn='running'), delivery()) == 'unknown'
    for report in (delivery(complete=False), delivery(observation_pending=True),
                   delivery(required_incomplete=True)):
        assert phase(execution(owner='gone'), report) == 'attention'


def test_gone_occupancy_requires_stored_positive_absence(tmp_path, monkeypatch):
    from claude_headless import host
    run = tmp_path / 'native run'
    run.mkdir()
    (run / 'owner.lock').touch()
    expected = {'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'}
    record = execution(owner='gone', own_turn='running', run_dir=str(run),
                       pid=expected['pid'], process_witness=expected)
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    record['owner_evidence'] = owner_evidence(record)
    assert not oc_agy.socket_occupied(record)
    for key in ('process_witness', 'run_dir', 'owner_evidence'):
        changed = copy.deepcopy(record)
        changed.pop(key)
        assert oc_agy.socket_occupied(changed)
    for key, value in (('process_checked', False), ('process_absent', False),
                       ('lock_held', True), ('lock_held', None), ('generation', 2)):
        changed = copy.deepcopy(record)
        changed['owner_evidence'][key] = value
        assert oc_agy.socket_occupied(changed)
    record['owner'] = 'unknown'
    assert oc_agy.socket_occupied(record)
    record['owner'] = 'gone'
    monkeypatch.setattr(host, 'witness', lambda pid: expected)
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    fd = os.open(run / 'owner.lock', os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        record['owner_evidence'] = owner_evidence(record)
        assert oc_agy.socket_occupied(record)
    finally:
        os.close(fd)
    (run / 'owner.lock').unlink()
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)
    assert not (run / 'owner.lock').exists()  # Checking never recreates missing evidence.
    run.rmdir()
    record['owner_evidence'] = owner_evidence(record)
    assert oc_agy.socket_occupied(record)


def test_reconstruct_stores_absence_and_preserves_the_historical_turn(tmp_path, monkeypatch):
    from claude_headless import host
    run = tmp_path / 'native run'
    run.mkdir()
    (run / 'owner.lock').touch()
    record = execution(owner='owned', own_turn='running', run_dir=str(run), pid=123456,
                       process_witness={'pid': 123456, 'start_ticks': '123', 'boot_id': 'fixture boot'})
    monkeypatch.setattr(host, 'witness', lambda pid: None)
    store = Store(tmp_path / 'store')
    try:
        runtime = Runtime(SimpleNamespace(store=store))
        runtime.reconstruct(record)
        state = runtime.state(record['execution_id'])
        assert state['owner'] == 'gone' and state['own_turn'] == 'running'
        assert state['phase'] == 'attention'
        assert 'native frontend exited without settled completion' in state['reasons']
        assert not oc_agy.socket_occupied(state)
        assert store.agy_get('execution', record['host_uuid'])['owner_evidence'] == state['owner_evidence']
    finally:
        store.db.close()
