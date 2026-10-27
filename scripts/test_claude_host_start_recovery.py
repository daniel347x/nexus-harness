"""Start ownership/readiness with inert child programs and injected endpoint observations."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import claude_host
from claude_headless import accounts, restart
from claude_headless.host import owner_lock
from claude_headless.restart_state import lock_free, journal
from test_claude_restart_recovery import recovery, invoke, row, crash_after_stop, CoordinatorGone
from test_claude_headless_restart import HOST_PID, NEW_PID, wit


@pytest.mark.parametrize('seam', ['before_spawn', 'before_receipt', 'after_receipt'])
def test_start_handoff_holds_existing_host_lock_across_spawn_and_lost_reply(recovery, monkeypatch, seam):
    """Run the REAL launcher but replace only Popen's argv with a non-Claude FD holder."""
    h = recovery
    root = Path(h.state_root)
    root.mkdir()
    spawned = []
    popen = subprocess.Popen
    release_r, release_w = os.pipe()
    ready_r, ready_w = os.pipe()
    script = ("import os,sys,pathlib; "
              "fd,release,ready=map(int,sys.argv[1:4]); "
              "pathlib.Path(sys.argv[4]).write_text('inert initializing') if sys.argv[5]=='yes' else None; "
              "os.write(ready,b'R'); os.read(release,1)")
    def spawn(argv, **kw):
        fd, = kw['pass_fds']
        assert not lock_free(root / 'host.lock')  # ownership already held BEFORE Popen
        if seam == 'before_spawn':
            raise OSError('injected failure before Popen')
        process = popen([sys.executable, '-c', script, str(fd), str(release_r), str(ready_w),
            str(root / 'inert-receipt'), 'yes' if seam == 'after_receipt' else 'no'],
            pass_fds=(fd, release_r, ready_w), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        spawned.append(process)
        assert os.read(ready_r, 1) == b'R'
        raise OSError('Popen succeeded before launcher acknowledgement')
    monkeypatch.setattr(claude_host.subprocess, 'Popen', spawn)
    monkeypatch.setattr(sys, 'argv', ['claude_host.py', '--state-root', str(root), '--socket-path',
        str(root / 'unused.sock'), '--operation-id', h.operation_id, '--start-token', 'stable-token', 'start'])
    try:
        assert claude_host.main() == 1
        if seam == 'before_spawn':
            assert lock_free(root / 'host.lock') and spawned == []
        else:
            assert not lock_free(root / 'host.lock') and len(spawned) == 1
            with pytest.raises(RuntimeError, match='lock held'):
                owner_lock(root / 'host.lock')
            assert (root / 'inert-receipt').exists() == (seam == 'after_receipt')
    finally:
        os.write(release_w, b'X')
        for process in spawned:
            assert process.wait(timeout=5) == 0
        for fd in (release_r, release_w, ready_r, ready_w):
            os.close(fd)
    assert lock_free(root / 'host.lock')


def test_committed_destination_start_failure_is_recoverable_not_old_fallback(recovery):
    h = recovery
    original = h.starter
    h.starter = lambda: (_ for _ in ()).throw(OSError('inert launch obstacle'))
    with pytest.raises(restart.RestartError):
        invoke(h)
    snapshot = accounts.selector_snapshot()
    assert snapshot['account']['label'] == 'work' and snapshot['account']['epoch'] == 8
    episode_id = row(h)['transition']['recipe']['episode_id']
    h.starter = original
    result = invoke(h, recover=True)
    again = invoke(h, recover=True)
    assert result['service']['state'] == 'ready' and result['service']['account']['label'] == 'work'
    assert again['replayed_completed_operation'] and h.starts == 1 and h.kills == [HOST_PID]
    assert accounts.selector_snapshot() == snapshot and row(h)['transition']['recipe']['episode_id'] == episode_id
    assert row(h)['transition']['errors']  # original start failure is not erased by later recovery


def test_viable_unbound_start_survives_old_timeout_and_queue_budget(recovery):
    h = recovery
    h.implemented = ['prepare_observer_switch']
    dispatch = h.client.handler
    def observer_path(method, params):
        if method == 'observer_switch_inventory':
            return {'blockers': [], 'candidates': []}
        if method == 'prepare_observer_switch':
            with journal(h.state_root) as owner:
                owner.stage(h.operation_id, [], requested_account='work')
            return {'outcome': 'prepared', 'candidates': []}
        if method == 'finish_observer_switch':
            return {}
        return dispatch(method, params)
    h.client.handler = observer_path
    h.new_health_refusals = 4
    phases = []
    def elapsed(seconds):
        h.clock_now += 1800  # beyond BOTH old120s and queue3600, without any real sleep
        phases.append(row(h)['transition']['phase'])
        assert h.starts == 1 and h.kills == [HOST_PID]
        assert accounts.selected_account()['epoch'] == 8
    h.sleep = elapsed
    result = invoke(h)
    assert h.clock_now > 3600 and phases and set(phases) == {'starting'}
    assert result['service']['state'] == 'ready' and h.starts == 1
    with journal(h.state_root) as owner:
        [episode] = owner.store.records('quota_checks')
        assert episode['status'] == 'scheduled'  # retained write uncertainty/outcome or observer notice only


@pytest.mark.parametrize('evidence', ['dead', 'pid_reused', 'missing_receipt_held', 'witness_unreadable', 'wrong_root', 'wrong_pid'])
def test_dead_reused_and_unknown_start_witnesses_do_not_compete(recovery, monkeypatch, evidence):
    h = recovery
    original = h.starter
    if evidence in ('dead', 'pid_reused'):
        def failed_start():
            answer = original()
            h.witnesses[NEW_PID] = None if evidence == 'dead' else wit(NEW_PID, 'reused')
            h.new_health_refusals = 999
            return {**answer, 'process_witness': wit(NEW_PID)}
        h.starter = failed_start
        with pytest.raises(restart.RestartError, match='proved absent'):
            invoke(h)
        assert h.starts == 1 and h.kills == [HOST_PID]
        h.new_host_pid = 6262
        h.recorded[6262] = wit(6262, 'next-start')
        def repaired():
            h.witnesses[6262] = h.recorded[6262]
            h.new_health_refusals = 0
            return original()
        h.starter = repaired
        # A definitively failed candidate can be replaced on explicit recover, after
        # absence/free-lock proof. The reused unrelated PID is never signalled.
        assert invoke(h, recover=True)['service']['state'] == 'ready'
        assert h.starts == 2
    elif evidence == 'missing_receipt_held':
        crash_after_stop(h)
        fd = owner_lock(Path(h.state_root) / 'host.lock')
        h.sleep = lambda seconds: (_ for _ in ()).throw(CoordinatorGone('observer stops, owner remains'))
        try:
            with pytest.raises(CoordinatorGone):
                invoke(h, recover=True)
            assert row(h)['transition']['phase'] == 'starting'
            assert h.starts == 0 and h.kills == [HOST_PID]
        finally:
            os.close(fd)
    elif evidence == 'witness_unreadable':
        crash_after_stop(h)
        old = h.witness
        def unavailable(pid):
            if pid == HOST_PID:
                raise OSError('witness unavailable, not absent')
            return old(pid)
        h.witness = unavailable
        with pytest.raises(restart.RestartError):
            invoke(h, recover=True)
        assert h.starts == 0
    else:
        dispatch = h.client.handler
        def wrong(method, params):
            value = dispatch(method, params)
            if method == 'health' and h.starts:
                value = {**value, **({'state_root': '/wrong-root'} if evidence == 'wrong_root' else
                                     {'host_pid': 9090, 'process_witness': wit(9090)})}
            return value
        h.client.handler = wrong
        with pytest.raises(restart.RestartError, match='unconfirmed/wrong'):
            invoke(h)
        assert h.starts == 1 and h.kills == [HOST_PID]


@pytest.mark.parametrize('problem', ['lost_ready_reply', 'advisory', 'required_service'])
def test_health_reply_loss_and_advisory_errors_preserve_usable_service(recovery, monkeypatch, problem):
    h = recovery
    if problem == 'advisory':
        h.new_supervision_error = 'inert supervisor error'
    if problem == 'required_service':
        dispatch = h.client.handler
        def unusable(method, params):
            if method == 'list' and h.starts:
                raise OSError('core service cannot answer')
            return dispatch(method, params)
        h.client.handler = unusable
        with pytest.raises(restart.RestartError):
            invoke(h)
        assert row(h)['transition']['service']['state'] == 'unconfirmed'
    else:
        if problem == 'lost_ready_reply':
            from claude_headless import restart_state
            original = restart_state.finalize_service
            def lost(*a, **kw):
                original(*a, **kw)
                raise ConnectionError('ready commit succeeded before reply lost')
            monkeypatch.setattr(restart_state, 'finalize_service', lost)
        result = invoke(h)
        assert result['service']['state'] == 'ready'
        assert invoke(h, recover=True)['replayed_completed_operation']
    assert h.starts == 1 and h.kills == [HOST_PID]
