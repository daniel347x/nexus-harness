"""Manager-requested account-switch wakes: synthetic stores/CLI only, never a live login or host."""
import asyncio
import json
import uuid

import pytest

from claude_headless import accounts, restart
from claude_headless.quota_wake import record_account_switch_notice
from claude_headless.store import Store
from test_claude_headless_restart import CANONICAL, HOST_PID, Harness, install, rec, stored_manager_record
from test_claude_headless_supervision import cleanup, setup
from test_claude_quota_halt import input_lines, launch_fixture, notice_sent, quota_tick


ACCOUNT = {'label': 'work', 'identity': 'work-id', 'epoch': 2, 'config_dir': None}
QUOTA = {'ok': True, 'windows': [{'label': 'weekly', 'percent': 12, 'resets_at': '2026-11-01'},
                                {'label': 'five-hour', 'percent': 3, 'resets_at': '2026-10-25T12:00Z'}]}
ARGS = ['--account', 'work', '--close-idle', '--resume', CANONICAL, '--notify-manager']


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    import claude_manager_headless as launcher
    import oc_usage
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setattr(accounts, 'resolve_account', lambda label: dict(ACCOUNT))
    monkeypatch.setattr(accounts, 'selected_account', lambda: dict(ACCOUNT))
    monkeypatch.setattr(accounts, 'commit_selection', lambda account: dict(account))
    monkeypatch.setattr(oc_usage, 'claude_usage', lambda **kw: QUOTA)
    monkeypatch.setattr(launcher, 'run_prepare', lambda args: {'status': 'prepared'})


def read_notice(root):
    store = Store(root)
    try:
        [notice] = store.records('quota_checks')
        return notice
    finally:
        store.db.close()


def test_notify_option_requires_account_and_exact_resume_before_host_contact(monkeypatch):
    monkeypatch.setattr(restart, 'open_client', lambda args: pytest.fail('no host contact'))
    for args in (['--notify-manager'], ['--account', 'work', '--notify-manager'],
                 ['--resume', CANONICAL, '--notify-manager'],
                 ['--account', 'work', '--resume', 'short', '--notify-manager']):
        with pytest.raises(SystemExit) as error:
            restart.main(args)
        assert error.value.code == 2


def test_restart_stages_before_signal_finalizes_after_resume(isolated, tmp_path, monkeypatch, capsys):
    root = tmp_path / 'state'
    h = Harness([rec(9001)], state_root=str(root), state_record=stored_manager_record(tmp_path))
    install(monkeypatch, h)
    kill = h.kill
    def staged_before_signal(pid):
        episode = read_notice(root)
        assert episode['status'] == 'pending_switch' and episode['due_at'] is None
        kill(pid)
    monkeypatch.setattr(restart, '_sigterm', staged_before_signal)
    assert restart.main(ARGS) == 0
    report = json.loads(capsys.readouterr().out)
    episode = read_notice(root)
    assert report['followup']['sent'] is False
    assert episode['outcome'] == 'complete' and episode['status'] == 'scheduled'
    assert episode['account']['label'] == 'work' and episode['quota'] == QUOTA
    assert episode['requested_recipient'] == 'cc-' + CANONICAL
    assert episode['host_started'] and episode['host_exit_observed']
    assert report['manager_notice']['message_uuid'] == episode['message_uuid']
    assert 'send' not in h.client.methods and 'steer' not in h.client.methods


@pytest.mark.parametrize('failure', ['start', 'followup', 'commit'])
def test_post_stop_failure_is_durable_even_with_no_host(isolated, tmp_path, monkeypatch, capsys, failure):
    root = tmp_path / 'state'
    h = Harness([rec(9001)], state_root=str(root), state_record=stored_manager_record(tmp_path))
    install(monkeypatch, h)
    def broken(*args, **kwargs):
        raise RuntimeError('synthetic ' + failure + ' failure')
    if failure == 'start':
        monkeypatch.setattr(restart, 'start_host_fresh', broken)
    elif failure == 'commit':
        monkeypatch.setattr(accounts, 'commit_selection', broken)
    else:
        monkeypatch.setattr(restart, 'run_followup', broken)
    assert restart.main(ARGS) == 1
    report = json.loads(capsys.readouterr().out)
    episode = read_notice(root)
    assert h.kills == [HOST_PID]
    assert episode['outcome'] == 'failed' and episode['due_at'] is not None
    assert 'synthetic ' + failure + ' failure' in episode['switch_failure']
    assert report['manager_notice']['status'] == 'scheduled'


def test_pre_stop_refusal_queues_nothing(isolated, tmp_path, monkeypatch, capsys):
    root = tmp_path / 'state'
    h = Harness([rec(9001, state='ready', owner='host', pending_message_uuids=['work'])], state_root=str(root))
    install(monkeypatch, h)
    assert restart.main(ARGS) == 3
    assert h.kills == []
    assert not (root / 'host.sqlite3').exists()


def test_non_manager_notify_target_refuses_without_signal(isolated, tmp_path, monkeypatch, capsys):
    other = str(uuid.uuid4())
    h = Harness([rec(9001, role='worker'),
                 rec(9002, execution_id='cc-' + other, native_uuid=other, state='ready', owner='host')],
                state_root=str(tmp_path / 'state'))
    install(monkeypatch, h)
    assert restart.main(ARGS) == 3
    assert not h.kills and 'close_input' not in h.client.methods and 'settle_for_restart' not in h.client.methods


def test_lost_resume_reply_is_reconciled_without_second_launch(isolated, tmp_path, monkeypatch, capsys):
    root = tmp_path / 'state'
    h = Harness([rec(9001)], state_root=str(root), state_record=stored_manager_record(tmp_path))
    install(monkeypatch, h)
    calls = []
    def lost(*args, **kwargs):
        calls.append('launch')
        h.state_record.update(generation=3, owner='host', state='launching')
        raise RuntimeError('IPC response lost after accepted launch')
    monkeypatch.setattr(restart, 'run_followup', lost)
    assert restart.main(ARGS) == 0
    report = json.loads(capsys.readouterr().out)
    assert calls == ['launch'] and report['followup']['status'] == 'resume_observed_after_lost_reply'
    assert 'IPC response lost' in report['followup_warning']
    assert read_notice(root)['outcome'] == 'complete'


@pytest.mark.parametrize('outcome', ['complete', 'failed'])
def test_switch_notice_reconnects_same_uuid_after_host_restart_once(tmp_path, outcome):
    async def scenario():
        from claude_headless.host import Host
        from test_claude_headless_host import auth, builder
        host, manager, clock = await setup(tmp_path, role='Manager')
        root, sid, eid = host.root, manager.sid, manager.record['execution_id']
        store = host.store
        key = str(uuid.uuid4())
        pending = record_account_switch_notice(store, notice_id=key, recipient=eid,
                                               requested_account='work', clock=lambda: clock[0])
        await quota_tick(host)
        assert input_lines(host, sid) == []  # replacement startup cannot race an unfinished outcome
        await cleanup(host)
        # Restart finalizes in the same durable store while NO host exists.
        store = Store(root)
        final = record_account_switch_notice(store, notice_id=key, outcome=outcome, account=ACCOUNT, quota=QUOTA,
            failure='synthetic start failure' if outcome == 'failed' else None,
            report={'phases': {'closed_idle': ['cc-worker (generation 1, role worker)'],
                              'stopped_on_process_tree_proof': ['cc-helper'],
                              'host_exit_observed': True, 'host_started': {'pid': 123} if outcome == 'complete' else None}},
            clock=lambda: clock[0])
        assert final['message_uuid'] == pending['message_uuid']
        store.db.close()
        host = Host(root, tmp_path / 'restored.sock', builder, auth, clock=lambda: clock[0])
        try:
            # A newer unrelated Manager must not steal the explicitly resumed Manager's switch result.
            newer = await launch_fixture(host, tmp_path)
            newer.update(last_input_at=clock[0] + 100)
            [sent] = await notice_sent(host)
            assert sent['recipient'] == eid and host.state(sid)['generation'] == 2
            [notice] = input_lines(host, sid, 2)
            text = notice['message']['content']
            assert text.startswith('AUTOMATED ACCOUNT SWITCH ' + outcome.upper())
            assert 'Active account: work' in text and 'weekly 12%' in text and 'five-hour 3%' in text
            assert 'cc-worker' in text and 'cc-helper' in text
            assert '[ap:XLM018]' in text and '[ap:4Y02WI]' in text
            assert ('synthetic start failure' in text) == (outcome == 'failed')
            assert input_lines(host, newer.sid) == []
            for _ in range(3):
                await quota_tick(host)
            assert len(input_lines(host, sid, 2)) == 1
        finally:
            await cleanup(host)
        host = Host(root, tmp_path / 'again.sock', builder, auth, clock=lambda: clock[0] + 60)
        try:
            await quota_tick(host)
            assert not host.sessions and len(input_lines(host, sid, 2)) == 1
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_failed_quota_read_does_not_lose_notice(isolated, tmp_path, monkeypatch):
    import oc_usage
    root = tmp_path / 'state'
    report = {'manager_notice': {'notice_id': 'one', 'state_root': str(root),
                                'recipient': 'cc-' + CANONICAL, 'requested_account': 'work'}}
    restart.switch_notice(report, outcome='pending')
    monkeypatch.setattr(oc_usage, 'claude_usage', lambda **kw: (_ for _ in ()).throw(ConnectionError()))
    restart.switch_notice(report, outcome='complete')
    episode = read_notice(root)
    assert episode['outcome'] == 'complete' and episode['quota']['ok'] is False
    assert 'ConnectionError' in episode['quota']['error']


def test_uncertain_switch_notice_is_never_replayed_or_retargeted(tmp_path):
    async def scenario():
        host, manager, clock = await setup(tmp_path, role='Manager')
        try:
            key = str(uuid.uuid4())
            record_account_switch_notice(host.store, notice_id=key, recipient=manager.record['execution_id'],
                                         requested_account='work', clock=lambda: clock[0])
            episode = record_account_switch_notice(host.store, notice_id=key, outcome='complete',
                                                   account=ACCOUNT, quota=QUOTA, clock=lambda: clock[0])
            host.store.put('receipts', manager.sid, {'message_uuid': episode['message_uuid'],
                'generation': 1, 'submitted': 'uncertain original switch notice', 'status': 'uncertain',
                'written': True, 'acknowledged': False}, episode['message_uuid'])
            newer = await launch_fixture(host, tmp_path)
            newer.update(last_input_at=clock[0] + 100)
            for _ in range(3):
                await quota_tick(host)
            [problem] = host.store.records('quota_checks')
            assert problem['status'] == 'delivery_problem' and 'never resent' in problem['failure']
            assert problem['recipient'] == manager.record['execution_id']
            assert input_lines(host, manager.sid) == [] and input_lines(host, newer.sid) == []
            # A duplicate finalizer cannot change an admitted success into a new failure/input.
            repeated = record_account_switch_notice(host.store, notice_id=key, outcome='failed', failure='late retry')
            assert repeated['outcome'] == 'complete' and repeated['message_uuid'] == episode['message_uuid']
        finally:
            await cleanup(host)
    asyncio.run(scenario())


def test_queued_restart_preserves_notify_flag_and_retries_only_pre_stop_refusals(monkeypatch):
    import subprocess
    import oc_claude_restart as queue
    commands, popups = [], []
    codes = iter([3, 0])
    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, next(codes), stdout='synthetic result', stderr='')
    monkeypatch.setattr(queue.subprocess, 'run', run)
    monkeypatch.setattr(queue.time, 'sleep', lambda seconds: None)
    monkeypatch.setattr(queue, 'popup', lambda *args: popups.append(args))
    assert queue.worker('/synthetic/claude_restart.sh', ARGS, timeout=3600, interval=15) == 0
    assert len(commands) == 2 and all(command[2:-2] == ARGS for command in commands)
    assert commands[0][-2] == '--_operation-id'
    assert commands[0][-1] == commands[1][-1]  # one durable recovery identity across retry attempts
    assert popups and popups[0][0] == 'Claude host restart: DONE'
