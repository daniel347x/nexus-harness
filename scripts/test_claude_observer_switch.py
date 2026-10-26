"""Offline restart/report integration; native cancellation is qualified separately."""
import uuid

import pytest

from claude_headless import accounts, restart
from claude_headless.observer_recovery import ObserverRecovery
from claude_headless.store import Store
from test_claude_headless_restart import Harness, rec, HOST_PID


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: {'label': label, 'config_dir': None})
    monkeypatch.setattr(accounts, 'commit_selection', lambda account: {**account, 'epoch': 2})


class SwitchHarness(Harness):
    def __init__(self, root, *, outcome='ended', blockers=None):
        super().__init__([rec(8001, owner='host', state='ready', background_unsettled=True,
            background_tasks={'task': {'run_id': 'run', 'task_type': 'local_bash', 'description': 'quota timer'}})], state_root=str(root))
        self.implemented = ['prepare_observer_switch', 'observer_recoveries']
        self.outcome, self.blockers = outcome, blockers or []
        self.operation = None

    def dispatch(self, method, params):
        if method == 'health':
            return {**super().dispatch(method, params), 'implemented': self.implemented}
        if method == 'observer_recoveries':
            if not __import__('pathlib').Path(self.state_root, 'host.sqlite3').exists():
                return None
            store = Store(self.state_root)
            record = ObserverRecovery(store).read(params['operation_id'])
            store.db.close()
            return record
        if method == 'observer_switch_inventory':
            return {'blockers': self.blockers}
        if method == 'prepare_observer_switch':
            self.operation = params['operation_id']
            store = Store(self.state_root)
            ObserverRecovery(store).stage(self.operation, [], requested_account=params['requested_account'])
            store.db.close()
            return {'outcome': 'prepared', 'candidates': [{'execution_id': self.rows[0]['execution_id'], 'generation': 2}]}
        if method == 'retire_observer_owner':
            self.events.append(('retire', params))
            if self.outcome == 'ended':
                self.rows[0].update(owner='gone', state='exited', background_tasks={}, background_unsettled=False)
                self.witnesses.pop(8001)
            return {'outcome': 'retiring'}
        if method == 'observer_retirement':
            return {'outcome': self.outcome}
        if method == 'finish_observer_switch':
            return {}
        return super().dispatch(method, params)


def invoke(h, *, control=None, timeout=5):
    return restart.guarded_restart(h.client, account='work', close_idle=True, state_root=h.state_root,
        control=control, operation_id='switch-one', timeout=timeout, witness_fn=h.witness,
        kill_fn=h.kill, starter=h.starter, clock=h.clock, sleep=h.sleep, interval=1)


def test_observer_ends_before_host_stop_and_one_notice_queues_only_after_verified_switch(isolated, tmp_path):
    h = SwitchHarness(tmp_path / 'host')
    report = invoke(h)
    assert report['phases']['observer_retirements'] == [{'outcome': 'ended'}]
    assert h.kills == [HOST_PID] and h.starts == 1
    assert next(i for i, row in enumerate(h.events) if row[0] == 'retire') < next(i for i, row in enumerate(h.events) if row[0] == 'kill')
    store = Store(h.state_root)
    recovery = ObserverRecovery(store).read('switch-one')
    assert recovery['facts']['outcome'] == 'complete'
    [notice] = store.records('quota_checks')
    assert notice['kind'] == 'observer_recovery' and notice['status'] == 'scheduled'
    expected = str(uuid.uuid5(uuid.NAMESPACE_URL, 'observer-switch:switch-one'))
    assert notice['message_uuid'] == expected and notice['recipient'] is None
    assert 'send' not in h.client.methods and 'steer' not in h.client.methods
    store.db.close()


@pytest.mark.parametrize('outcome', ['uncertain', 'retiring'])
def test_partial_stop_or_observer_timeout_keeps_real_record_and_does_not_notify_old_account(isolated, tmp_path, outcome):
    h = SwitchHarness(tmp_path / 'host', outcome=outcome)
    with pytest.raises(restart.RestartRefused) as error:
        invoke(h)
    assert error.value.report['observer_recovery']['operation_id'] == 'switch-one'
    assert h.kills == [] and h.starts == 0
    store = Store(h.state_root)
    assert ObserverRecovery(store).read('switch-one')['facts']['outcome'] == 'refused'
    [notice] = store.records('quota_checks')
    assert notice['due_at'] is None and notice['status'] == 'pending_switch'
    original = notice['message_uuid']
    restart.finish_observer_recovery(error.value.report, outcome='cancelled')
    assert store.records('quota_checks')[0]['message_uuid'] == original
    assert store.records('quota_checks')[0]['due_at'] is None
    store.db.close()


def test_real_work_reports_exact_owner_task_reason_before_any_effect(isolated, tmp_path):
    h = SwitchHarness(tmp_path / 'host', blockers=[{'execution_id': 'cc-real', 'generation': 2,
        'title': 'test worker', 'reasons': ['registered background tasks'], 'observer_reason': 'mixed effects',
        'tasks': [{'task_id': 'writing', 'run_id': 'run-real', 'kind': 'unclassified', 'reason': 'sleep before write'}]}])
    with pytest.raises(restart.RestartRefused, match='writing run run-real.*sleep before write'):
        invoke(h)
    assert h.kills == [] and not (tmp_path / 'host' / 'host.sqlite3').exists()


def test_cancelled_operation_never_starts_observer_retirement(isolated, tmp_path):
    gate = restart.RestartControl(tmp_path / 'gate.json')
    gate.initialize()
    gate.cancel()
    h = SwitchHarness(tmp_path / 'host')
    with pytest.raises(restart.RestartRefused, match='cancelled'):
        invoke(h, control=gate)
    assert not any(row[0] == 'retire' for row in h.events) and not h.kills


def test_destination_start_failure_keeps_index_and_pending_notice_not_false_success(isolated, tmp_path):
    h = SwitchHarness(tmp_path / 'host')
    h.starter = lambda: (_ for _ in ()).throw(RuntimeError('replacement failed'))
    with pytest.raises(restart.RestartError):
        invoke(h)
    store = Store(h.state_root)
    record = ObserverRecovery(store).read('switch-one')
    assert record['facts']['outcome'] == 'failed'
    assert record['facts']['phases']['host_exit_observed'] is True
    assert store.records('quota_checks')[0]['due_at'] is None
    store.db.close()


def test_same_completed_operation_replays_receipt_not_account_transition(isolated, tmp_path):
    h = SwitchHarness(tmp_path / 'host')
    first = invoke(h)
    second = invoke(h)
    assert second['replayed_completed_operation']
    assert second['phases'] == first['phases']
    assert h.kills == [HOST_PID] and h.starts == 1
