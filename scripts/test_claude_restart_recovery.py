"""Reopened lifecycle fault tests: synthetic native state, no sockets/signals/inference.

All actions go through the changed production owners. Crash seams are BaseExceptions so
the coordinator cannot run a restoration catch; ordinary faults exercise that catch too.
"""
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from claude_headless import accounts, restart
from claude_headless.observer_recovery import ObserverRecovery
from claude_headless.restart_state import read_operations, journal
from test_claude_accounts import native
from test_claude_headless_restart import Harness, rec, wit, HOST_PID, NEW_PID, CANONICAL


class CoordinatorGone(BaseException):
    pass


@pytest.fixture
def recovery(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    native(home)
    destination = home / '.claude-work'
    native(home, destination, 'work@example.test')
    accounts._write(accounts.registry_path(), {'emails': {
        'personal': 'personal@example.test', 'work': 'work@example.test'}, 'directories': [str(destination)]})
    monkeypatch.setattr(accounts, 'auth_status', lambda directory=None: {
        'loggedIn': True, 'email': 'work@example.test' if directory else 'personal@example.test',
        'authMethod': 'claude.ai', 'subscriptionType': 'max'})
    old = accounts.selected_account()
    accounts._write(accounts.selector_path(), {**{k: old[k] for k in ('label', 'config_dir', 'identity')}, 'epoch': 7})
    h = Harness([], state_root=str(tmp_path / 'host'))
    h.destination, h.home, h.operation_id = destination, home, 'recovery-R'
    return h


def invoke(h, *, recover=False, account='work', control=None, manager_policy=None):
    return restart.guarded_restart(h.client, state_root=h.state_root, close_idle=True,
        operation_id=h.operation_id, account=None if recover else account,
        recover=recover, control=control, manager_policy=manager_policy,
        witness_fn=h.witness, kill_fn=h.kill, starter=h.starter,
        clock=h.clock, sleep=h.sleep, interval=1, timeout=3)


def row(h):
    # A NEW read-only connection every time, never the coordinator's in-memory report.
    return read_operations(h.state_root, h.operation_id)


def crash_after_stop(h):
    original = h.kill
    def stop(pid):
        original(pid)
        raise CoordinatorGone('stop succeeded; reply/phase write lost')
    h.kill = stop
    try:
        with pytest.raises(CoordinatorGone):
            invoke(h)
    finally:
        h.kill = original


@pytest.mark.parametrize('seam', ['before_commit', 'committed_reply_lost'])
def test_intent_failure_precedes_every_stopping_effect(recovery, monkeypatch, seam):
    h = recovery
    h.rows = [rec(9001, state='ready', owner='host')]
    h.witnesses[9001] = wit(9001)
    if seam == 'before_commit':
        target, name = ObserverRecovery, 'admit_transition'
        def fail(*a, **kw):
            raise OSError('intent storage unavailable')
    else:
        target, name = restart.RestartLifecycle, 'admit'
        original = target.admit
        def fail(self, *a, **kw):
            original(self, *a, **kw)
            raise OSError('intent committed; acknowledgement lost')
    with monkeypatch.context() as m:
        m.setattr(target, name, fail)
        with pytest.raises(restart.RestartRefused):
            invoke(h)
    assert not h.kills and h.starts == 0 and 'close_input' not in h.client.methods
    record = row(h)
    assert record is None if seam == 'before_commit' else record['transition']['request']['account'] == 'work'
    result = invoke(h)
    assert result['operation_id'] == h.operation_id and h.starts == 1 and len(h.kills) == 1


@pytest.mark.parametrize('winner', ['cancel', 'stop_then_crash'])
def test_cancel_and_stopping_gate_race_preserves_effect_truth(recovery, monkeypatch, winner):
    h = recovery
    h.rows = [rec(9001, state='ready', owner='host')]
    h.witnesses[9001] = wit(9001)
    control = restart.RestartControl(Path(h.state_root).parent / 'control.json')
    control.initialize()
    if winner == 'cancel':
        control.cancel()
        with pytest.raises(restart.RestartRefused) as error:
            invoke(h, control=control)
        assert error.value.report['requested_transition'] == 'cancelled'
        assert h.starts == 0 and not h.kills and 'close_input' not in h.client.methods
    else:
        original = restart.RestartLifecycle.before_effects
        def crash(self):
            original(self)
            raise CoordinatorGone('gate stopping committed, no close issued')
        with monkeypatch.context() as m:
            m.setattr(restart.RestartLifecycle, 'before_effects', crash)
            with pytest.raises(CoordinatorGone):
                invoke(h, control=control)
        assert control.phase() == 'stopping' and not control.cancel()
        assert row(h)['transition']['phase'] == 'settling'
        assert not h.kills and 'close_input' not in h.client.methods
        result = invoke(h, recover=True)
        assert result['requested_transition'] == 'succeeded'
        assert h.starts == 1 and len(h.client.params_for('close_input')) == 1


def test_partial_close_or_retirement_lost_reply_reconciles_exact_incarnation(recovery):
    h = recovery
    h.rows = [rec(9001, state='ready', owner='host')]
    h.witnesses[9001] = wit(9001)
    original = h.client.handler
    def lost(method, params):
        value = original(method, params)
        if method == 'close_input':
            raise ConnectionError('EOF admitted before reply lost')
        return value
    h.client.handler = lost
    with pytest.raises(restart.RestartRefused):
        invoke(h)
    h.client.handler = original
    h.rows.append(rec(9002, execution_id='cc-productive', owner='host', state='ready', pending_message_uuids=['work']))
    h.witnesses[9002] = wit(9002)
    with pytest.raises(restart.RestartRefused):
        invoke(h, recover=True)
    effects = row(h)['transition']['effects'].values()
    [close] = [effect for effect in effects if effect['kind'] == 'close_native']
    assert close['target']['generation'] == 2 and close['events'][-1]['status'] == 'uncertain'
    assert len(h.client.params_for('close_input')) == 1 and not h.kills and h.starts == 0
    assert accounts.selected_account()['epoch'] == 7


@pytest.mark.parametrize('seam', ['before_signal', 'after_signal', 'pid_reused', 'drain_held', 'uuid_lock_held'])
def test_recover_stop_intent_rechecks_old_witness_and_all_native_owners(recovery, seam):
    h = recovery
    original = h.kill
    if seam == 'before_signal':
        h.kill = lambda pid: (_ for _ in ()).throw(CoordinatorGone('before syscall'))
        with pytest.raises(CoordinatorGone):
            invoke(h)
        h.kill = original
    else:
        crash_after_stop(h)
    assert row(h)['transition']['host_stop_intended']
    held = None
    if seam == 'pid_reused':
        h.witnesses[HOST_PID] = wit(HOST_PID, 'reused')
    if seam in ('drain_held', 'uuid_lock_held'):
        session = rec(9001)
        if seam == 'drain_held':
            session.update(state='exited_draining', owner='draining')
        with journal(h.state_root) as owner:
            owner.store.put('sessions', session['native_uuid'], session)
        if seam == 'uuid_lock_held':
            from claude_headless.host import owner_lock
            folder = Path(h.state_root) / session['native_uuid']
            folder.mkdir()
            held = owner_lock(folder / 'owner.lock')
    try:
        if seam in ('drain_held', 'uuid_lock_held'):
            with pytest.raises(restart.RestartError):
                invoke(h, recover=True)
            assert h.starts == 0
        else:
            result = invoke(h, recover=True)
            assert result['service']['state'] == 'ready' and h.starts == 1
            assert h.kills == [HOST_PID]  # successful already-applied signal never repeated; reused PID untouched
    finally:
        if held is not None:
            os.close(held)


def test_plain_restart_recovers_absent_host_under_same_id(recovery, monkeypatch, capsys):
    h = recovery
    original = h.kill
    def gone(pid):
        original(pid)
        raise CoordinatorGone()
    h.kill = gone
    with pytest.raises(CoordinatorGone):
        invoke(h, account=None)
    h.kill = original
    before = accounts.selector_path().read_bytes()
    monkeypatch.setattr(restart, 'open_client', lambda args: pytest.fail('status must not contact or start a host'))
    assert restart.main(['--state-root', h.state_root, '--status', h.operation_id]) == 0
    assert json.loads(capsys.readouterr().out)['operation_id'] == h.operation_id
    assert restart.main(['--state-root', h.state_root, '--operations']) == 0
    assert json.loads(capsys.readouterr().out)['operations'][0]['operation_id'] == h.operation_id
    result = invoke(h, recover=True)
    again = invoke(h, recover=True)
    assert result['service']['state'] == 'ready' and again['replayed_completed_operation']
    assert accounts.selector_path().read_bytes() == before and h.starts == 1 and h.kills == [HOST_PID]
    assert row(h)['transition']['request']['kind'] == 'restart'


@pytest.mark.parametrize('partial', [False, True])
def test_apply_failure_restores_old_service_without_reapplying_target(recovery, monkeypatch, partial):
    h = recovery
    (h.home / '.claude/settings.json').write_text('{}')
    for path in (h.home / '.claude/settings.json.bak', h.destination / 'settings.json.bak'):
        path.write_text(str(path.parent.name))
    original, applied = accounts.prepare_shared_directory, []
    def prepare(directory, **kw):
        if kw.get('check_only'):
            return original(directory, **kw)
        applied.append('target')
        if partial:
            original(directory, **kw)
        raise OSError('target preparation failed after stop')
    monkeypatch.setattr(accounts, 'prepare_shared_directory', prepare)
    with pytest.raises(restart.RestartError) as failure:
        invoke(h)
    result = failure.value.report
    assert result['service']['state'] == 'ready' and result['service']['account']['label'] == 'personal'
    assert result['requested_transition'] == 'failed' and result['direction'] == 'restore_old'
    assert accounts.selected_account()['epoch'] == 7 and h.starts == 1
    with journal(h.state_root) as owner:
        [notice] = owner.store.records('quota_checks')
        assert notice['status'] == 'scheduled' and notice['due_at'] is not None
    replay = invoke(h, recover=True)
    assert replay['requested_transition'] == 'failed' and applied == ['target'] and h.starts == 1
    assert (h.home / '.claude/settings.json.bak').read_text() == '.claude'
    assert (h.destination / 'settings.json.bak').read_text() == '.claude-work'


def test_selector_exception_before_replace_restores_old(recovery, monkeypatch):
    h = recovery
    old = accounts.selector_path().read_bytes()
    original = accounts._write
    def write(path, value):
        if Path(path) == accounts.selector_path():
            raise OSError('before selector replacement')
        return original(path, value)
    monkeypatch.setattr(accounts, '_write', write)
    with pytest.raises(restart.RestartError) as error:
        invoke(h)
    assert error.value.report['direction'] == 'restore_old'
    assert error.value.report['service']['state'] == 'ready'
    assert accounts.selector_path().read_bytes() == old and h.starts == 1
    assert any(e['kind'] == 'selector_commit' and e['events'][-1]['status'] == 'uncertain'
               for e in row(h)['transition']['effects'].values())


@pytest.mark.parametrize('seam', ['reply', 'parent_sync'])
def test_selector_exception_after_replace_continues_destination_once(recovery, monkeypatch, seam):
    h = recovery
    replacements = []
    original = accounts.os.replace
    def replace(source, destination):
        result = original(source, destination)
        if Path(destination) == accounts.selector_path():
            replacements.append('replace')
            if seam == 'reply':
                raise OSError('selector replaced; syscall reply lost')
        return result
    monkeypatch.setattr(accounts.os, 'replace', replace)
    sync = accounts._sync_parent
    fail = [True]
    def parent_sync(path):
        if Path(path) == accounts.selector_path() and fail:
            fail.pop()
            raise OSError('parent fsync interrupted after replacement')
        return sync(path)
    if seam == 'parent_sync':
        monkeypatch.setattr(accounts, '_sync_parent', parent_sync)
    result = invoke(h)
    again = invoke(h, recover=True)
    assert result['requested_transition'] == 'succeeded' and result['direction'] == 'continue_destination'
    assert result['service']['account']['label'] == 'work' and again['replayed_completed_operation']
    assert accounts.selector_snapshot()['value']['operation_id'] == h.operation_id
    assert accounts.selected_account()['epoch'] == 8 and replacements == ['replace'] and h.starts == 1
    assert row(h)['transition']['errors']


@pytest.mark.parametrize('change', ['unreadable', 'malformed', 'same_label_new_epoch', 'superseded', 'native_changed', 'missing'])
def test_selector_unreadable_changed_or_superseded_is_not_old(recovery, monkeypatch, change):
    h = recovery
    crash_after_stop(h)
    original = accounts.selector_snapshot
    if change == 'unreadable':
        monkeypatch.setattr(accounts, 'selector_snapshot', lambda: (_ for _ in ()).throw(OSError('selector unreadable')))
    elif change == 'malformed':
        accounts.selector_path().write_text('[]')
    elif change == 'missing':
        accounts.selector_path().unlink()
    elif change == 'native_changed':
        native(h.home, email='someone-else@example.test')
    else:
        value = accounts._read(accounts.selector_path())
        value.update(epoch=9, operation_id='someone-else' if change == 'superseded' else h.operation_id)
        accounts._write(accounts.selector_path(), value)
    with pytest.raises(restart.RestartError):
        invoke(h, recover=True)
    assert h.kills == [HOST_PID] and h.starts == 0
    assert row(h)['transition']['requested_transition'] != 'succeeded'


def test_request_identity_conflict_and_other_unfinished_operation_are_not_new_stops(recovery):
    h = recovery
    crash_after_stop(h)
    with pytest.raises(restart.RestartRefused, match='different restart request'):
        invoke(h, account=None)
    h.operation_id = 'different-R'
    with pytest.raises(restart.RestartRefused, match='unfinished physical transition'):
        invoke(h)
    assert h.kills == [HOST_PID] and h.starts == 0
