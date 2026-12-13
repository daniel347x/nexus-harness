"""Automatic channel qualification on scratch binaries/hosts only; never the live host or a real login."""
import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import time
from types import SimpleNamespace
import uuid

import pytest

import oc_claude
import oc_seat
from claude_headless import channels, host as host_module, launch as launch_module, stdio_probe
from claude_headless.host import Host, witness
from claude_headless.store import private_file
from test_claude_headless_host import until
from test_oc_claude import FakeHost, live


FAKE = r'''
import fcntl, json, os, stat, sys, time, uuid
from pathlib import Path
MODE, RECEIPTS = MODE_VALUE, Path(RECEIPTS_VALUE)
if '--strict-mcp-config' not in sys.argv:
    MODE = 'ok'  # a failed channel check must still leave the pipe launch usable
if '--version' in sys.argv:
    print('same-version')
    raise SystemExit(0)
given = {'pid': os.getpid(), 'env': dict(os.environ), 'argv': sys.argv, 'cwd': os.getcwd(), 'frames': [],
         'session': os.getsid(0), 'fd_modes': [os.fstat(fd).st_mode for fd in range(3)],
         'output_flags': [fcntl.fcntl(fd, fcntl.F_GETFL) for fd in (1, 2)]}
RECEIPTS.mkdir(exist_ok=True)
path = RECEIPTS / (str(os.getpid()) + '.json')
def save():
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(given))
    os.replace(temp, path)
def emit(frame):
    print(json.dumps(frame), flush=True)
def reply(frame, body=None):
    subtype = frame['request']['subtype']
    error = MODE == subtype + '_error'
    emit({'type': 'control_response', 'response': {'subtype': 'error' if error else 'success',
          'request_id': ('wrong-' if MODE == 'wrong_id' else '') + frame['request_id'],
          'response': body or {}}})
save()
if MODE == 'exit':
    raise SystemExit(3)
for raw in sys.stdin:
    frame = json.loads(raw)
    given['frames'].append(frame)
    save()
    if MODE == 'hang':
        time.sleep(3600)
    if frame.get('type') == 'control_request':
        subtype = frame['request']['subtype']
        if subtype == 'initialize':
            reply(frame, {'pid': os.getpid(), 'session_state': 'idle', 'claude_code_version': 'same-version',
                          'account': {'subscriptionType': 'Claude Max'}})
            emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
        elif subtype == 'get_settings':
            reply(frame, {'applied': {'model': 'claude-haiku-5-5', 'effort': 'low'},
                          'effective': {'effortLevel': 'low'}})
        elif subtype == 'end_session':
            reply(frame)
            if MODE != 'no_exit':
                break
        else:
            reply(frame)
    elif frame.get('type') == 'user':
        mid = frame['uuid']
        emit({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': frame['message']})
        emit({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
              'result': 'fixture', 'terminal_reason': 'completed', 'user_message_uuid': mid,
              'user_message_uuids': [mid], 'result_index': 0})
        emit({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
'''


def fake_cli(tmp_path, mode='ok'):
    path, receipts = tmp_path / 'fake-claude', tmp_path / 'given'
    receipts.mkdir(exist_ok=True)
    path.write_text('#!' + sys.executable + '\n' + FAKE.replace('MODE_VALUE', repr(mode)).replace(
        'RECEIPTS_VALUE', repr(str(receipts))))
    path.chmod(0o700)
    return str(path), receipts


def given(receipts):
    return [json.loads(path.read_text()) for path in sorted(receipts.glob('*.json'))]


@pytest.fixture(autouse=True)
def probe_scratch(tmp_path, monkeypatch):
    folder = tmp_path / 'tmp'
    folder.mkdir()
    monkeypatch.setattr(stdio_probe.tempfile, 'tempdir', str(folder))


def assert_reaped(rows):
    for row in rows:
        assert witness(row['pid']) is None
        with pytest.raises(ChildProcessError):
            os.waitpid(row['pid'], os.WNOHANG)


def test_probe_is_credential_free_uses_real_channels_and_leaves_no_process(tmp_path, monkeypatch):
    import stat
    for name in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'WORKFLOWY_MCP_BEARER'):
        monkeypatch.setenv(name, 'must-not-reach-the-check')
    monkeypatch.setenv('CLAUDE_CONFIG_DIR', '/a/real/login')
    cli, receipts = fake_cli(tmp_path)
    assert asyncio.run(stdio_probe.probe(cli)) == {'ok': True, 'reason': None}
    row, = given(receipts)
    env, argv = row['env'], row['argv']
    assert env['CLAUDE_CONFIG_DIR'].startswith(env['HOME']) and env['CLAUDE_CONFIG_DIR'] != '/a/real/login'
    assert not any(name in env for name in ('CLAUDE_CODE_OAUTH_TOKEN', 'ANTHROPIC_API_KEY',
                                          'ANTHROPIC_AUTH_TOKEN', 'WORKFLOWY_MCP_BEARER'))
    assert row['cwd'].startswith(env['HOME']) and not Path(env['HOME']).exists()
    assert argv[argv.index('--tools') + 1] == '' and argv[argv.index('--setting-sources') + 1] == ''
    assert argv[argv.index('--mcp-config') + 1] == '{"mcpServers":{}}'
    assert argv[argv.index('--model') + 1] == 'haiku' and '--version' not in argv
    assert [frame['request']['subtype'] for frame in row['frames']] == ['initialize', 'get_settings', 'end_session']
    assert len({frame['request_id'] for frame in row['frames']}) == 3
    assert all(frame['type'] == 'control_request' for frame in row['frames'])
    assert stat.S_ISFIFO(row['fd_modes'][0]) and all(stat.S_ISREG(mode) for mode in row['fd_modes'][1:])
    assert all(flags & os.O_APPEND for flags in row['output_flags']) and row['session'] == row['pid']
    assert_reaped([row])


@pytest.mark.parametrize('mode', ['initialize_error', 'get_settings_error', 'end_session_error', 'exit'])
def test_bad_protocol_or_crash_is_not_a_proof_and_is_cleaned(tmp_path, mode):
    cli, receipts = fake_cli(tmp_path, mode)
    verdict = asyncio.run(stdio_probe.probe(cli, budget=.8))
    assert verdict['ok'] is False and verdict['reason']
    assert_reaped(given(receipts))
    assert not list((tmp_path / 'tmp').iterdir())


@pytest.mark.parametrize('mode', ['hang', 'wrong_id', 'no_exit'])
def test_timeout_requires_matching_replies_and_exit_kills_only_its_pid(tmp_path, monkeypatch, mode):
    cli, receipts = fake_cli(tmp_path, mode)
    kill, killed = os.kill, []
    def exact(pid, sig):
        killed.append((pid, sig))
        return kill(pid, sig)
    monkeypatch.setattr(stdio_probe.os, 'kill', exact)
    before = time.monotonic()
    verdict = asyncio.run(stdio_probe.probe(cli, budget=.25))
    assert not verdict['ok'] and 'did not finish' in verdict['reason'] and time.monotonic() - before < 2
    rows = given(receipts)
    assert rows and killed == [(rows[0]['pid'], signal.SIGKILL)]
    assert_reaped(rows)
    assert not list((tmp_path / 'tmp').iterdir())


def test_unavailable_binary_and_broken_pidfd_setup_never_raise_or_leave_a_child(tmp_path, monkeypatch):
    assert not asyncio.run(stdio_probe.probe(str(tmp_path / 'absent')))['ok']
    cli, receipts = fake_cli(tmp_path)
    spawned, real_spawn = [], channels.spawn
    def capture(*args, **kwargs):
        process = real_spawn(*args, **kwargs)
        spawned.append(process)
        return process
    monkeypatch.setattr(channels, 'spawn', capture)
    def unavailable(self):
        raise OSError('fixture pidfd unavailable')
    monkeypatch.setattr(channels.Process, 'start', unavailable)
    verdict = asyncio.run(stdio_probe.probe(cli))
    assert not verdict['ok'] and 'OSError' in verdict['reason']
    assert len(spawned) == 1 and spawned[0].popen.returncode == -signal.SIGKILL
    with pytest.raises(ChildProcessError):
        os.waitpid(spawned[0].pid, os.WNOHANG)
    assert_reaped(given(receipts))
    assert not list((tmp_path / 'tmp').iterdir())


def test_cleanup_failure_returns_a_negative_verdict_and_cancellation_reaps_its_child(tmp_path, monkeypatch):
    cli, receipts = fake_cli(tmp_path)
    dispose = stdio_probe._dispose
    async def failed_cleanup(process):
        await dispose(process)
        raise OSError('fixture late cleanup error')
    monkeypatch.setattr(stdio_probe, '_dispose', failed_cleanup)
    verdict = asyncio.run(stdio_probe.probe(cli))
    assert not verdict['ok'] and 'cleanup' in verdict['reason']
    assert_reaped(given(receipts))
    monkeypatch.setattr(stdio_probe, '_dispose', dispose)
    fake_cli(tmp_path, 'hang')
    async def interrupted():
        task = asyncio.create_task(stdio_probe.probe(cli))
        await until(lambda: len(given(receipts)) == 2)
        task.cancel()
        return await task
    verdict = asyncio.run(interrupted())
    assert not verdict['ok'] and 'interrupted' in verdict['reason']
    assert_reaped(given(receipts))
    assert not list((tmp_path / 'tmp').iterdir())


def production_shape(monkeypatch, cli, tmp_path, callback=None):
    """No builder/auth/proof constructor injections: replace external binary/auth/config I/O at their owners."""
    monkeypatch.setattr(launch_module, 'CLI', cli)
    async def auth(account=None):
        return {'loggedIn': True, 'apiProvider': 'firstParty', 'subscriptionType': 'max', 'cli_version': 'same-version'}
    monkeypatch.setattr(host_module, 'subscription_preflight', auth)
    async def fork_probe(cli):
        return {'ok': True, 'reason': None}
    monkeypatch.setattr(host_module, 'fork_notice_probe', fork_probe)
    import claude_headless.accounts as accounts
    monkeypatch.setattr(accounts, 'capture_selection', lambda **kwargs: {
        'label': 'test', 'config_dir': None, 'identity': 'test', 'epoch': 0})
    def build(run_dir, **kwargs):
        for name, data in (('settings.json', b'{}'), ('mcp.json', b'{}'),
                           ('prompt.md', kwargs['system_prompt'].encode())):
            private_file(run_dir / name, data)
        safe = {'settings_sha256': hashlib.sha256(b'{}').hexdigest(),
                'mcp_sha256': hashlib.sha256(b'{}').hexdigest(), 'fixture': True}
        return {'argv': [cli], 'env': {'PATH': '/usr/bin:/bin', 'HOME': str(tmp_path / 'native-home')},
                'safe': safe, 'profile': {}}
    monkeypatch.setattr(launch_module, 'build_launch', build)
    if callback is not None:
        monkeypatch.setattr(host_module, 'stdio_probe_check', callback)


@asynccontextmanager
async def running_host(tmp_path):
    host = Host(tmp_path / 'state', tmp_path / 'h.sock')
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    try:
        yield host
    finally:
        host.supervisor_task.cancel()
        await asyncio.gather(host.supervisor_task, return_exceptions=True)
        for task in host.supervisor.actions.values():
            task.cancel()
        for session in list(host.sessions.values()):
            session.update(close_reason='manual')
            if session.process.returncode is None:
                session.process.terminate()
            await until(lambda: session.record.get('owner') == 'gone')
            await asyncio.gather(*session.tasks, return_exceptions=True)
            for task in session.control_tasks:
                task.cancel()
            await asyncio.gather(*session.control_tasks, return_exceptions=True)
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        host.store.db.close()
        os.close(host.host_lock)


async def launched(host, tmp_path, **kwargs):
    row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model='haiku', effort='low',
                            system_prompt='fixture', **kwargs)
    await until(lambda: row.get('state') == 'ready' and not row.get('setting_control_pending'))
    return host.sessions[row['native_uuid']]


async def turn(session):
    mid = str(uuid.uuid4())
    await session.send(mid, 'fixture', 'fixture')
    await until(lambda: session.store.get('receipts', session.sid, mid).get('completed'))


def test_production_default_proves_fresh_fork_and_resume_without_a_version_rule(tmp_path, monkeypatch):
    cli, receipts = fake_cli(tmp_path)
    production_shape(monkeypatch, cli, tmp_path)
    async def scenario():
        async with running_host(tmp_path) as host:
            assert host.stdio_proof is None and host.launch_builder is None and host.auth_check is None
            base = await launched(host, tmp_path)
            assert base.on_channels and base.record['channels'] == 1 and not base.record.get('channels_off_reason')
            await turn(base)
            fork = await launched(host, tmp_path, fork_from=base.record['execution_id'])
            assert fork.on_channels and fork.record['channels'] == 1
            await turn(fork)
            base.update(close_reason='manual')
            base.process.terminate()
            await until(lambda: base.record.get('owner') == 'gone')
            resumed = await host.resume_snapshot(base.record['execution_id'])
            assert resumed['channels'] == 1 and resumed['generation'] == 2
            health = await host.dispatch({'method': 'health', 'params': {}})
            assert health['stdio_proof']['ok'] is True
            probes = [row for row in given(receipts) if '--strict-mcp-config' in row['argv']]
            assert len(probes) == 1  # fresh, fork and resume share the same in-memory binary proof
            assert probes[0]['frames'][0]['request']['subtype'] == 'initialize'
    asyncio.run(scenario())


def test_identity_change_with_same_version_reproves_and_does_not_relabel_a_live_generation(tmp_path, monkeypatch):
    cli, receipts = fake_cli(tmp_path)
    production_shape(monkeypatch, cli, tmp_path)
    async def scenario():
        async with running_host(tmp_path) as host:
            first = await launched(host, tmp_path)
            original_pid = first.process.pid
            identity = host.stdio_proof['identity']
            with Path(cli).open('a') as file:
                file.write('\n# a new binary identity, not a new version\n')
            second = await launched(host, tmp_path)
            assert second.on_channels and host.stdio_proof['identity'] != identity
            assert first.record['auth']['cli_version'] == second.record['auth']['cli_version'] == 'same-version'
            fake_cli(tmp_path, 'initialize_error')
            third = await launched(host, tmp_path)
            assert not third.on_channels and third.record['channels_off_reason']
            assert host.stdio_proof['ok'] is False
            assert first.on_channels and first.record['channels'] == 1 and first.process.pid == original_pid
            assert not first.record.get('channels_off_reason')
            assert len([row for row in given(receipts) if '--strict-mcp-config' in row['argv']]) == 3
    asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['bad', 'timeout', 'cannot_run', 'unavailable_identity'])
def test_failed_slow_or_unavailable_proof_launches_on_pipes_and_warns_dan_once(tmp_path, monkeypatch, failure):
    cli, _ = fake_cli(tmp_path)
    calls = []
    async def check(cli):
        calls.append(cli)
        if failure == 'timeout':
            await asyncio.sleep(1)
        if failure == 'cannot_run':
            raise OSError('fixture check unavailable')
        return {'ok': failure == 'unavailable_identity', 'reason': 'fixture negative proof'}
    production_shape(monkeypatch, cli, tmp_path, check)
    monkeypatch.setattr(host_module, 'STDIO_PROBE_BUDGET_SECONDS', .05)
    if failure == 'unavailable_identity':
        monkeypatch.setattr(host_module, 'binary_identity', lambda cli: None)
    async def scenario():
        async with running_host(tmp_path) as host:
            before = time.monotonic()
            first, second = await launched(host, tmp_path), await launched(host, tmp_path)
            assert time.monotonic() - before < (.75 if failure == 'timeout' else 3)
            assert len(calls) == (0 if failure == 'unavailable_identity' else 1)
            assert not first.on_channels and not second.on_channels
            assert first.record['channels_off_reason'] and second.record['channels_off_reason']
            await turn(first)  # fallback is usable work, not a qualification refusal
            incidents = [body for body in (json.loads(row[0]) for row in host.store.db.execute(
                'SELECT detail_json FROM escalations ORDER BY rowid'))
                if body['category'] == 'stdio_probe_failed']
            assert len(incidents) == 1 and incidents[0]['escalation']['target'] == 'Dan'
            assert incidents[0]['detail']['execution_action'] == 'none; launch continues on pipes'
            health = await host.dispatch({'method': 'health', 'params': {}})
            assert not health['stdio_proof']['ok']
            assert oc_claude.channels_warning_line(first.record).startswith('⚠️')
    asyncio.run(scenario())


def test_concurrent_launches_pay_for_one_bounded_check_not_one_each(tmp_path, monkeypatch):
    cli, _ = fake_cli(tmp_path)
    calls = []
    async def check(cli):
        calls.append(cli)
        await asyncio.sleep(.08)
        return {'ok': True, 'reason': None}
    production_shape(monkeypatch, cli, tmp_path, check)
    async def scenario():
        async with running_host(tmp_path) as host:
            sessions = await asyncio.gather(*(launched(host, tmp_path) for _ in range(5)))
            assert len(calls) == 1 and all(session.on_channels for session in sessions)
    asyncio.run(scenario())


def test_memory_only_verdict_is_reproved_by_a_new_host_without_another_alert(tmp_path, monkeypatch):
    cli, _ = fake_cli(tmp_path)
    calls = []
    async def check(cli):
        calls.append(cli)
        return {'ok': False, 'reason': 'fixture negative proof'}
    production_shape(monkeypatch, cli, tmp_path, check)
    async def scenario():
        async with running_host(tmp_path) as host:
            before = list(host.store.db.execute('SELECT * FROM meta'))
            await host.prove_stdio()
            assert [tuple(row) for row in host.store.db.execute('SELECT * FROM meta')] == [tuple(row) for row in before]
            assert host.store.sessions() == []
            await launched(host, tmp_path)
        async with running_host(tmp_path) as successor:
            assert successor.stdio_proof is None  # no Store proof or cross-host launch authority
            await launched(successor, tmp_path)
            assert len(calls) == 2
            assert len([body for body in (json.loads(row[0]) for row in successor.store.db.execute(
                'SELECT detail_json FROM escalations ORDER BY rowid'))
                if body['category'] == 'stdio_probe_failed']) == 1
    asyncio.run(scenario())


def test_synthetic_hosts_keep_pipes_or_the_existing_explicit_proof(tmp_path):
    from test_claude_headless_host import auth, builder
    host = Host(tmp_path / 'state', tmp_path / 'h.sock', launch_builder=builder, auth_check=auth)
    try:
        assert host.stdio_probe is None and asyncio.run(host.prove_stdio()) is None
        host.stdio_proof = {'ok': True}
        assert asyncio.run(host.prove_stdio()) == {'ok': True}
    finally:
        host.store.db.close()
        os.close(host.host_lock)


def test_one_warning_owner_reaches_claude_and_seat_info_and_wait(tmp_path, monkeypatch, capsys):
    record = live(channels_off_reason='fixture failure\nnot a second line')
    host = FakeHost(tmp_path, record)
    monkeypatch.setattr(oc_claude, 'connect', lambda **kwargs: host)
    import seat_turn
    from engine.meta import Meta, index
    from engine.meta.feeds import HostClaude, MemoryHistory, MemoryRecords
    from engine.room import Room
    from engine.store import Store

    def private_room(cls, path=None):
        """Canonical info and seat readers see only this fixture's native host and private in-memory index."""
        store = Store.memory()
        index.ensure(store)
        source = HostClaude()
        source._call = host.call
        meta = Meta(store, feeds={'claude': source, 'records': MemoryRecords(), 'history': MemoryHistory()})
        return cls.over(store, meta=meta)
    monkeypatch.setattr(Room, 'open', classmethod(private_room))
    monkeypatch.setattr(seat_turn, '_host_client', lambda: host)
    eid = record['execution_id']
    for call in (lambda: oc_claude.info(eid, host=host),
                 lambda: oc_claude.wait(eid, host=host, max_s=0),
                 lambda: oc_seat.cmd_info(SimpleNamespace(sid=eid, tail=20)),
                 lambda: oc_seat.wait_any(eid, max_s=0)):
        call()
        text = capsys.readouterr().out
        assert text.count('warm reboot unavailable for this generation') == 1
        assert 'pipe transport (fixture failure not a second line)' in text
    assert oc_claude.channels_warning_line({'channels': 1, 'channels_off_reason': 'old'}) is None
    assert oc_claude.channels_warning_line({}) is None


def test_a_long_wait_prints_the_pipe_warning_once_not_each_lap(tmp_path):
    from test_oc_claude import Clock, nosleep
    record = live(channels_off_reason='fixture failed proof', primary_turn_open=True,
                  native_session_state='running')
    host, output = FakeHost(tmp_path, record), []
    assert oc_claude.wait(record['execution_id'], host=host, max_s=5, poll=.1,
                         clock=Clock(), sleep=nosleep, out=output.append) == oc_claude.EXIT_RUNNING
    assert sum('warm reboot unavailable for this generation' in text for text in output) == 1


def test_two_real_hosts_adopt_old_channels_despite_a_failed_new_binary_and_launch_fresh_pipes(tmp_path):
    """A successor's bad binary proof never changes the older process's channels: 1 adoption contract."""
    from test_claude_adoption import Scratch
    cli, probe_receipts = fake_cli(tmp_path, 'initialize_error')
    with Scratch(tmp_path) as scratch:
        scratch.start()
        first_host = scratch.host.pid
        old = scratch.launch()
        assert old['channels'] == 1
        scratch.stop_host(signal.SIGKILL)
        assert witness(old['pid']) == old['process_witness']

        client = scratch.start(probe_binary=cli)
        assert scratch.host.pid != first_host and client.call('health')['host_pid'] == scratch.host.pid
        fresh = scratch.launch()  # the successor automatically runs the new binary's sealed check here
        health = client.call('health')
        assert health['stdio_proof']['ok'] is False
        assert health['stdio_proof']['identity'][0] == cli and given(probe_receipts)
        assert fresh.get('channels') is None and fresh['channels_off_reason']
        assert oc_claude.channels_warning_line(fresh).startswith('⚠️')

        now = scratch.state(old)
        assert (now['pid'], now['native_uuid'], now['generation']) == (old['pid'], old['native_uuid'], old['generation'])
        assert now['channels'] == 1 and now['owner'] == 'host' and not now.get('channels_off_reason')
        assert now['process_witness'] == old['process_witness'] and now['account'] == old['account']
        assert now['context_binding_sha256'] == old['context_binding_sha256']
        assert health['warm'] == {'adopted': [old['execution_id']], 'ended': [], 'pipe': [], 'uncertain': []}
        scratch.wait(lambda: scratch.ready(old))
        mid = scratch.send(old, 'work continues on the adopted generation')
        scratch.wait(lambda: client.call('receipt', execution_id=old['execution_id'], message_uuid=mid).get('completed'))
        assert witness(old['pid']) == old['process_witness']
        assert not client.call('recoveries', execution_id=old['execution_id'])
