"""Warm operator lifecycle: fake host/witnesses only; real existing operation journal."""
from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from claude_headless import accounts, restart, restart_state
from claude_headless.host_start import start_admission
from test_claude_accounts import native
from test_claude_headless_restart import Harness, HOST_PID, NEW_PID, SERVER, CANONICAL, rec, wit, install
import oc_claude_restart as queue


class CoordinatorGone(BaseException):
    pass


@pytest.fixture
def warm(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    native(home)
    h = Harness([
        rec(9001, owner='host', state='ready', channels=1,
            pending_message_uuids=['busy-Manager'], primary_turn_open=True),
        rec(9002, execution_id='cc-background', native_uuid='background', role='conductor',
            owner='host', state='ready', channels=1, background_unsettled=True,
            background_tasks={'job': {'run_id': 'run', 'description': 'side-effecting work'}}),
    ], state_root=str(tmp_path / 'host'))
    h.operation_id = 'warm-R'
    h.warm = {'adopted': [SERVER, 'cc-background'], 'ended': [], 'pipe': [], 'uncertain': []}
    original = h.client.handler
    def health(method, params):
        answer = original(method, params)
        if method == 'health' and h.phase != 'old':
            answer['warm'] = deepcopy(h.warm)
        return answer
    h.client.handler = health
    with restart_state.journal(h.state_root) as owner:
        for record in h.rows:
            owner.store.put('sessions', record['native_uuid'], record)
    return h


def invoke(h, *, recover=False, mode='warm', control=None):
    return restart.guarded_restart(h.client, mode=mode, recover=recover, operation_id=h.operation_id,
        state_root=h.state_root, witness_fn=h.witness, kill_fn=h.kill, starter=h.starter,
        clock=h.clock, sleep=h.sleep, interval=1, timeout=2, control=control)


def row(h):
    return restart_state.read_operations(h.state_root, h.operation_id)


def test_busy_manager_background_and_live_native_locks_never_hold_warm(warm, monkeypatch):
    h = warm
    before = deepcopy(h.rows), accounts.selector_snapshot()
    def forbidden(*a, **kw):
        pytest.fail('warm must not inspect fleet settlement or native absence')
    for name in ('native_absence', 'prove_native_absence'):
        monkeypatch.setattr(restart.RestartLifecycle, name, forbidden)
    monkeypatch.setattr(restart, 'partition_unsettled', forbidden)
    monkeypatch.setattr(restart, 'list_all', forbidden)
    monkeypatch.setattr(accounts, 'commit_selection', forbidden)
    from claude_headless.host import owner_lock
    (Path(h.state_root) / CANONICAL).mkdir(parents=True, exist_ok=True)
    fd = owner_lock(Path(h.state_root) / CANONICAL / 'owner.lock')
    try:
        result = invoke(h)
    finally:
        import os
        os.close(fd)
    assert result['mode'] == result['request']['mode'] == 'warm'
    assert row(h)['transition']['request']['mode'] == 'warm'
    assert result['service']['state'] == 'ready' and result['requested_transition'] == 'succeeded'
    assert result['warm'] == h.warm and result['warm_counts'] == {
        'adopted': 2, 'ended': 0, 'pipe': 0, 'uncertain': 0}
    assert h.kills == [HOST_PID] and h.starts == 1 and h.sleeps == 0
    assert set(h.client.methods) == {'health', 'list'}
    assert h.client.params_for('list') == [{'all': True, 'summary': True, 'paged': True, 'limit': 1}]
    assert (h.rows, accounts.selector_snapshot()) == before
    assert {e['kind'] for e in result['effects']} == {'host_signal', 'start_host'}
    assert h.events.index(('kill', HOST_PID)) < h.events.index(('start',))


def test_mode_and_exact_signal_intent_are_durable_before_effect(warm):
    h = warm
    kill = h.kill
    def stop(pid):
        transition = row(h)['transition']
        assert transition['request']['mode'] == 'warm' and transition['host_stop_intended']
        [action] = transition['effects'].values()
        assert action['kind'] == 'host_signal'
        assert action['target'] == {'host_pid': HOST_PID, 'process_witness': wit(HOST_PID)}
        assert action['events'][-1]['status'] == 'intended'
        kill(pid)
    h.kill = stop
    invoke(h)
    assert not restart_state.physical_pending(row(h), witness_fn=h.witness)


@pytest.mark.parametrize('seam', ['reused_pid', 'changed_health', 'no_exit'])
def test_warm_keeps_exact_old_host_exit_proof(warm, seam):
    h = warm
    if seam == 'reused_pid':
        h.witnesses[HOST_PID] = wit(HOST_PID, 'reused')
    elif seam == 'changed_health':
        h.old_health_pids = [HOST_PID, 7777]
    else:
        h.kill = lambda pid: h.kills.append(pid)  # socket darkness alone cannot authorize a start
    with pytest.raises((restart.RestartRefused, restart.RestartError)):
        invoke(h)
    assert h.kills == ([HOST_PID] if seam == 'no_exit' else []) and h.starts == 0


def test_slow_viable_replacement_has_no_startup_death_deadline(warm):
    h = warm
    h.new_health_refusals = 75  # beyond START_TIMEOUT_SECONDS and the injected 2 s operator budget
    result = invoke(h)
    assert h.clock_now >= 75 and h.starts == 1 and h.kills == [HOST_PID]
    assert result['service']['state'] == 'ready'


def test_dead_start_reports_plainly_and_same_id_recover_does_not_touch_natives(warm):
    h = warm
    handler, starter, sleep = h.client.handler, h.starter, h.sleep
    def health(method, params):
        if method == 'health' and h.phase != 'old' and h.starts == 1:
            raise ConnectionRefusedError('first replacement never binds')
        return handler(method, params)
    def start():
        h.witnesses[NEW_PID] = wit(NEW_PID, str(h.starts + 1))
        h.recorded[NEW_PID] = h.witnesses[NEW_PID]
        return starter()
    def dies(seconds):
        sleep(seconds)
        if h.starts == 1:
            h.witnesses.pop(NEW_PID, None)
    h.client.handler, h.starter, h.sleep = health, start, dies
    with pytest.raises(restart.RestartError) as error:
        invoke(h)
    result = error.value.report
    text = queue.outcome_text(result, h.operation_id)
    assert 'host not ready; sessions wait at their next tool call' in text
    assert str(Path(h.state_root) / 'service.log') in text
    assert '--recover warm-R' in text
    assert result['service']['state'] == 'failed' and h.starts == 1
    assert restart_state.physical_pending(row(h), witness_fn=h.witness)
    # Ordinary starts still honor this same unfinished physical owner, including warm.
    with pytest.raises(RuntimeError, match='unfinished physical transition'):
        with start_admission(h.state_root):
            pytest.fail('must recover the recorded operation')
    result = invoke(h, recover=True, mode='guarded')  # mode comes ONLY from stored request
    assert result['request']['mode'] == 'warm' and result['service']['state'] == 'ready'
    assert h.starts == 2 and h.kills == [HOST_PID]
    with restart_state.journal(h.state_root) as owner:
        [episode] = owner.store.records('quota_checks')
        assert episode['status'] == 'pending_switch' and episode['due_at'] is None
    assert result['notice']['status'] == 'not_requested'
    assert not set(h.client.methods) - {'health', 'list'}


@pytest.mark.parametrize('seam', ['signal_reply', 'starter_reply'])
def test_recover_observes_successor_and_never_stops_another_pid(warm, seam, monkeypatch):
    h = warm
    kill, starter = h.kill, h.starter
    def stop(pid):
        kill(pid)
        if seam == 'signal_reply':
            raise CoordinatorGone('old host exited, acknowledgement lost')
    def start():
        answer = starter()
        transition = row(h)['transition']
        accounts._write(Path(h.state_root) / 'host-start-receipt.json', {
            **answer, 'state_root': h.state_root, 'socket_path': h.client.socket_path,
            'phase': 'bound', 'operation_id': h.operation_id, 'start_token': transition['start_token']})
        if seam == 'starter_reply':
            raise CoordinatorGone('replacement bound before reply')
        return answer
    h.kill, h.starter = stop, start
    with pytest.raises(CoordinatorGone):
        invoke(h)
    h.kill, h.starter = kill, starter
    # A live PID with the old number is not the recorded host.
    h.witnesses[HOST_PID] = wit(HOST_PID, 'reused')
    result = invoke(h, recover=True, mode='guarded')
    assert result['service']['state'] == 'ready' and h.starts == 1 and h.kills == [HOST_PID]
    assert invoke(h, recover=True)['replayed_completed_operation']
    assert h.starts == 1 and h.kills == [HOST_PID]
    before = row(h)
    with pytest.raises(restart.RestartRefused, match='different restart request'):
        invoke(h, mode='guarded')
    assert row(h) == before


def test_cli_warm_skips_composition_followup_and_status_is_read_only(warm, monkeypatch, capsys):
    h = warm
    install(monkeypatch, h)
    def forbidden(*a, **kw):
        pytest.fail('warm must not compose or follow up a Manager')
    monkeypatch.setattr(__import__('claude_manager_headless'), 'run_prepare', forbidden)
    monkeypatch.setattr(restart, 'complete_followup', forbidden)
    assert restart.main(['--warm', '--state-root', h.state_root, '--operation-id', h.operation_id]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert '2 adopted · 0 ended · 0 pipe, interrupted · 0 uncertain' in captured.err
    assert result['mode'] == 'warm' and 'followup' not in result
    before = row(h)
    assert restart.main(['--state-root', h.state_root, '--status', h.operation_id]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status['mode'] == 'warm' and status['warm'] == h.warm
    assert status['current_observation']['service']['warm'] == h.warm
    assert row(h) == before
    assert restart.main(['--state-root', h.state_root, '--recover', h.operation_id]) == 0
    assert json.loads(capsys.readouterr().out)['mode'] == 'warm'
    assert h.starts == 1 and h.kills == [HOST_PID]


@pytest.mark.parametrize('option', [
    ['--account', 'work'], ['--account=work'], ['--close-idle'], ['--resume', CANONICAL],
    ['--launch-manager', '--model', 'opus', '--effort', 'high'], ['--notify-manager'],
])
@pytest.mark.parametrize('entry', ['engine', 'queue'])
def test_moving_options_are_argument_errors_before_any_effect(tmp_path, monkeypatch, option, entry):
    monkeypatch.setattr(restart, 'open_client', lambda *a: pytest.fail('host contacted'))
    monkeypatch.setattr(queue.subprocess, 'Popen', lambda *a, **kw: pytest.fail('detached'))
    monkeypatch.setattr(queue, 'LOG', tmp_path / 'queue.log')
    argv = ['--warm', *option]
    with pytest.raises(SystemExit) as error:
        if entry == 'engine':
            restart.main(argv)
        else:
            monkeypatch.setattr(sys, 'argv', ['oc_claude_restart.py', *argv])
            queue.main()
    assert error.value.code == 2 and not queue.LOG.exists()


def test_queue_ack_has_mode_id_and_recover_without_end_turn(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(queue, 'LOG', tmp_path / 'queue.log')
    monkeypatch.setattr(queue.subprocess, 'Popen', lambda cmd, **kw: seen.append(cmd) or SimpleNamespace(pid=123))
    monkeypatch.setattr(sys, 'argv', ['oc_claude_restart.py', '--warm', '--operation-id=queued-R',
                                   '--socket-path', '/tmp/wrb-c4-r/host.sock', '--state-root', '/tmp/wrb-c4-r/state'])
    assert queue.main() == 0
    out = capsys.readouterr().out
    ack = json.loads(out.splitlines()[0])
    assert ack['status'] == 'QUEUED' and ack['mode'] == 'warm'
    assert 'QUEUED, not restarted' in out and 'END YOUR TURN NOW' not in out
    assert 'queued-R' in out and '--status queued-R' in out and '--recover queued-R' in out
    assert '--socket-path /tmp/wrb-c4-r/host.sock' in out
    assert queue.bind_operation(seen[0])[1] == 'queued-R'


def test_read_only_flags_run_in_the_foreground_and_never_queue(tmp_path, monkeypatch, capsys):
    ran, queued = [], []
    monkeypatch.setattr(queue, 'LOG', tmp_path / 'queue.log')
    monkeypatch.setattr(queue.subprocess, 'Popen', lambda cmd, **kw: queued.append(cmd))
    monkeypatch.setattr(queue.subprocess, 'run', lambda cmd, **kw: ran.append(cmd) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(queue, 'popup', lambda *a, **kw: queued.append(('popup', a)))
    for args in (['--operations'], ['--operations', '--all'], ['--operations', '--json'],
                 ['--operations', '--all', '--json'], ['--status', 'op-R'],
                 ['--status=op-R', '--state-root', '/tmp/wrb-ro/state']):
        monkeypatch.setattr(sys, 'argv', ['oc_claude_restart.py', *args])
        assert queue.main() == 0
        assert ran[-1][-len(args):] == args and '--operation-id' not in ran[-1]
    assert queued == [] and not queue.LOG.exists() and 'QUEUED' not in capsys.readouterr().out
    assert queue.read_only(['--recover', 'op-R']) is False and queue.read_only(['--warm']) is False


def test_warm_queue_worker_immediate_popups_use_each_health_category(warm, monkeypatch):
    h = warm
    h.warm = {'adopted': [SERVER], 'ended': ['cc-ended'], 'pipe': ['cc-pipe'], 'uncertain': ['cc-unknown']}
    result = invoke(h)
    popups = []
    monkeypatch.setattr(queue.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, 0,
        stdout=json.dumps(result), stderr=''))
    monkeypatch.setattr(queue.time, 'sleep', lambda *a: pytest.fail('no warm end-turn delay'))
    monkeypatch.setattr(queue, 'popup', lambda *args: popups.append(args))
    assert queue.worker('fake-only.sh', ['--warm', '--operation-id', h.operation_id], 1, 1) == 0
    text = popups[0][1]
    assert '1 adopted · 1 ended · 1 pipe, interrupted · 1 uncertain' in text
    for sid in [SERVER, 'cc-ended', 'cc-pipe', 'cc-unknown']:
        assert sid in text
    assert 'WARNING: partial continuity' in text and 'left untouched' in text
    assert 'Manager pending' not in text and 'END YOUR TURN NOW' not in text
    # Recover's stored mode also bypasses the guarded end-turn delay.
    assert queue.worker('fake-only.sh', ['--recover', h.operation_id, '--state-root', h.state_root], 1, 1) == 0


@pytest.mark.parametrize('receipt', ['failed', 'malformed', 'unverified_zero'])
def test_warm_worker_failure_is_nonzero_with_log_and_recover(warm, monkeypatch, receipt):
    h = warm
    result = invoke(h)
    result['service']['state'] = 'failed'
    result['requested_transition'] = 'failed'
    popups = []
    code = 1 if receipt == 'failed' else 0
    monkeypatch.setattr(queue.subprocess, 'run', lambda *a, **kw: subprocess.CompletedProcess(a, code,
        stdout='malformed' if receipt == 'malformed' else json.dumps(result), stderr=''))
    monkeypatch.setattr(queue.time, 'sleep', lambda *a: pytest.fail('no warm delay'))
    monkeypatch.setattr(queue, 'popup', lambda *args: popups.append(args))
    assert queue.worker('fake-only.sh', ['--warm', '--operation-id', h.operation_id,
                        '--state-root', h.state_root], 1, 1) != 0
    assert popups[0][0].endswith('FAILED')
    assert 'host not ready; sessions wait at their next tool call' in popups[0][1]
    assert 'service.log' in popups[0][1] and '--recover warm-R' in popups[0][1]


def test_cancelled_warm_gate_has_no_effects(warm):
    h = warm
    control = restart.RestartControl(Path(h.state_root) / 'cancel.json')
    control.initialize()
    control.cancel()
    with pytest.raises(restart.RestartRefused) as error:
        invoke(h, control=control)
    assert error.value.report['requested_transition'] == 'cancelled'
    assert h.starts == 0 and h.kills == []
    text = queue.outcome_text(error.value.report, h.operation_id)
    assert 'before any host signal' in text and 'sessions wait at their next tool call' not in text


def test_missing_health_continuity_is_unknown_not_a_gate_or_zero(warm):
    h = warm
    h.warm = {'malformed': []}
    result = invoke(h)
    assert result['service']['state'] == 'ready' and result['warm'] is None
    assert 'warm_counts' not in result
    text = queue.outcome_text(result, h.operation_id)
    assert 'WARNING: session continuity not reported' in text and '0 adopted' not in text


def test_restart_record_keeps_only_the_backfill_counters(warm):
    """The host's per-session built_through map never reaches the envelope or the journal row."""
    h = warm
    sessions = {f'cc-{n:05d}': n for n in range(3000)}
    handler = h.client.handler
    def health(method, params):
        answer = handler(method, params)
        if method == 'health' and h.phase != 'old':
            answer['rows_backfill'] = {'status': 'running', 'error': None, 'remaining_sessions': 4,
                                       'built_through': dict(sessions), 'unreadable': ['cc-1', 'cc-2']}
        return answer
    h.client.handler = health
    result = invoke(h)
    counters = {'status': 'running', 'error': None, 'remaining_sessions': 4, 'unreadable': 2}
    assert result['service']['evidence']['rows_backfill'] == counters
    assert row(h)['transition']['service']['evidence']['rows_backfill'] == counters
    assert 'built_through' not in json.dumps(row(h))
    assert restart_state.backfill_counters(None) is None
    assert restart_state.backfill_counters('malformed') is None
