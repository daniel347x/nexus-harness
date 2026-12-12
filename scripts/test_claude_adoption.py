"""Adoption and proved loss on real scratch OS processes: a real host dies, a later host takes over or classifies.

An in-process Host recreated beside its own asyncio child proves nothing, so every first host here is a separate
interpreter. All signals are fixture-only, to exact owned scratch PIDs. No login, model or Workflowy.
"""
import asyncio
import base64
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import adoption, channels
from claude_headless.client import Client
import claude_headless.controls as controls
import claude_headless.host as host_module
from claude_headless.host import Host, INITIALIZE_HOOKS, NativeSession, owner_lock, witness
from claude_headless.store import private_file
from claude_headless.supervision import LOSS_RECOVERY_TEXT, RECOVERY_TEXT
from claude_headless.workflowy import WorkflowyInvocations
from test_claude_headless_host import auth, until

HERE = Path(__file__).resolve()


def builder(run_dir, **kwargs):
    for name in ('settings.json', 'mcp.json', 'prompt.md'):
        private_file(run_dir / name, b'fixture')
    mode = '--cli-stubborn' if os.environ.get('FIXTURE_STUBBORN') else '--cli'
    return {'argv': [sys.executable, '-u', str(HERE), mode, str(run_dir)], 'env': dict(os.environ),
            'safe': {'fixture': True}}


def line(frame):
    return (json.dumps(frame, ensure_ascii=False) + '\n').encode()


def result_frame(mid):
    return {'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
            'terminal_reason': 'completed', 'user_message_uuid': mid, 'user_message_uuids': [mid],
            'result_index': 0, 'result': 'done'}


IDLE = {'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'}
TASK = {'type': 'system', 'subtype': 'task_started', 'task_id': 'doorbell', 'run_id': 'run-1', 'is_backgrounded': True,
        'tool_use_id': 'tool-doorbell', 'task_type': 'local_bash'}
LEVEL = {'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': [{'task_id': 'doorbell', 'run_id': 'run-1'}]}


class Scratch:
    """One state root and socket, real host processes on it, exact-PID cleanup of everything they started."""
    def __init__(self, tmp_path, pipes=False, kill_on=None, stubborn=False):
        self.tmp, self.root, self.sock = tmp_path, tmp_path / 'state', tmp_path / 'host.sock'
        self.pipes, self.kill_on, self.stubborn = pipes, kill_on, stubborn
        self.host, self.client, self.children = None, None, {}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.host is not None and self.host.poll() is None:
            self.host.kill()  # exact owned scratch PID
            self.host.wait(timeout=5)
        for pid, proof in self.children.items():
            if witness(pid) == proof:
                os.kill(pid, signal.SIGCONT)
                os.kill(pid, signal.SIGKILL)

    def start(self, *, probe_binary=None):
        if self.sock.exists():
            self.sock.unlink()
        env = {**os.environ, **({'FIXTURE_PIPES': '1'} if self.pipes else {}),
               **({'FIXTURE_KILL_ON': self.kill_on} if self.kill_on else {}),
               **({'FIXTURE_STUBBORN': '1'} if self.stubborn else {}),
               **({'FIXTURE_STDIO_BINARY': probe_binary} if probe_binary else {})}
        with (self.tmp / 'host.log').open('ab') as log:
            self.host = subprocess.Popen([sys.executable, str(HERE), '--host', str(self.root), str(self.sock)],
                                         stdout=log, stderr=log, env=env)
        self.wait(self.sock.exists)
        self.client = Client(self.sock)
        return self.client

    def wait(self, predicate):
        deadline = time.monotonic() + 20
        while not predicate():
            assert self.host.poll() is None or self.host.returncode in (-signal.SIGKILL, 0), (
                self.tmp / 'host.log').read_text()
            assert time.monotonic() < deadline, 'scratch wait timed out'
            time.sleep(.01)

    def launch(self, role='worker', **extra):
        row = self.client.call('launch', native_uuid=str(uuid.uuid4()), cwd=str(self.tmp), model='haiku', effort='low',
                               system_prompt='fixture', role=role, **extra)
        self.children[row['pid']] = row['process_witness']
        self.wait(lambda: self.ready(row))
        return self.state(row)

    def ready(self, row):
        now = self.state(row)
        return now['state'] == 'ready' and not now.get('setting_control_pending') and not now.get('pending_control_requests')

    def state(self, row):
        return self.client.call('state', execution_id=row['execution_id'])

    def send(self, row, text, method='send'):
        mid = str(uuid.uuid4())
        self.client.call(method, execution_id=row['execution_id'], generation=row['generation'], mid=mid,
                         submitted=text, original=text)
        return mid

    def stop_host(self, sig=signal.SIGKILL):
        self.host.send_signal(sig)
        self.host.wait(timeout=35)


def emit(row, data, *, stderr=False):
    """The stand-in writes these bytes to its own stdout or stderr, host or no host."""
    fd = os.open(Path(row['run_dir']) / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, line({'type': 'control_request', 'request_id': str(uuid.uuid4()), 'request': {
            'subtype': 'fixture_emit', 'data': base64.b64encode(data).decode(), 'stderr': stderr}}))
    finally:
        os.close(fd)


def control_stand_in(row, subtype, **request):
    fd = os.open(Path(row['run_dir']) / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
    try:
        os.write(fd, line({'type': 'control_request', 'request_id': str(uuid.uuid4()),
                           'request': {'subtype': subtype, **request}}))
    finally:
        os.close(fd)


def seen(row):
    path = Path(row['run_dir']) / 'seen.jsonl'
    return [json.loads(raw) for raw in path.read_bytes().splitlines()] if path.exists() else []


def host_frames(row):
    """What a host wrote to the stand-in, without the test's own emit instructions."""
    return [frame for frame in seen(row) if not str(frame.get('request', {}).get('subtype')).startswith('fixture_')]


def users(row):
    return [frame for frame in seen(row) if frame.get('type') == 'user']


def rows_of(host, sid, kind=None):
    return [dict(row) for row in host.store.db.execute('SELECT * FROM events WHERE sid=? ORDER BY seq', (sid,))
            if kind is None or row['kind'] == kind]


def incidents(host, sid, category):
    return [json.loads(row['detail']) for row in host.store.db.execute(
        "SELECT detail FROM events WHERE sid=? AND kind='incident' ORDER BY seq", (sid,))
        if json.loads(row['detail']).get('category') == category]


def proof_stream(host, sid, generation=1):
    return channels.stream_end(host.store, sid, generation, 'stdout')


def touches(host, sid):
    """Everything a failed adoption must leave alone."""
    return ([row for row in rows_of(host, sid) if row['kind'] != 'incident'], host.store.receipts(sid),
            host.store.records('recoveries', sid))


@asynccontextmanager
async def serving(scratch, **kwargs):
    host = Host(scratch.root, scratch.sock, builder, auth, stdio_proof={'ok': True}, **kwargs)
    task = asyncio.create_task(host.serve())
    await until(lambda: host.supervisor_task is not None)  # a dead host's socket file proves nothing
    try:
        yield host
    finally:
        host.supervisor_task.cancel()
        await asyncio.gather(host.supervisor_task, return_exceptions=True)
        for action in host.supervisor.actions.values():
            action.cancel()
        for session in list(host.sessions.values()):
            for work in (*session.tasks, *session.control_tasks):
                work.cancel()
            await asyncio.gather(*session.tasks, *session.control_tasks, return_exceptions=True)
            if session.on_channels:
                session.process.close_readers()
                session.process.stdin.close()
            scratch.children[session.process.pid] = session.record.get('process_witness')
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        host.store.db.close()
        os.close(host.host_lock)


async def caught_up(host, session):
    await until(lambda: rows_of(host, session.sid, 'adoption_caught_up') and not session.writer_busy)


# ------------------------------------------------------------------------------- the two-process proof

@pytest.mark.parametrize('sig', [signal.SIGKILL, signal.SIGTERM], ids=['sigkill', 'sigterm'])
def test_two_processes_same_pid_uuid_generation_missed_output_once_then_it_carries_on(tmp_path, sig):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        binding = row['context_binding_sha256']
        scratch.stop_host(sig)
        assert witness(row['pid']) == row['process_witness']
        emit(row, line({'type': 'assistant', 'uuid': 'missed-assistant', 'parent_tool_use_id': None, 'message': {
            'id': 'm1', 'role': 'assistant', 'model': 'claude-haiku-5-5', 'content': [{'type': 'text', 'text': 'no host'}]}}))
        emit(row, line(result_frame(mid)) + line(IDLE))
        size = Path(row['run_dir'], 'stdout.bin')
        scratch.wait(lambda: b'missed-assistant' in size.read_bytes() and b'"result"' in size.read_bytes())

        client = scratch.start()  # a second real host process, same root and socket
        now = scratch.state(row)
        assert (now['pid'], now['native_uuid'], now['generation']) == (row['pid'], row['native_uuid'], row['generation'])
        assert now['process_witness'] == row['process_witness'] and now['owner'] == 'host'
        assert now['context_binding_sha256'] == binding and now['account'] == row['account']
        scratch.wait(lambda: client.call('receipt', execution_id=row['execution_id'], message_uuid=mid).get('completed'))
        replay = client.call('replay', execution_id=row['execution_id'], limit=500)['events']
        assert len([e for e in replay if e['detail'].get('uuid') == 'missed-assistant']) == 1
        assert len([e for e in replay if e['kind'] == 'native_frame' and e['detail'].get('type') == 'result']) == 1
        assert not [e for e in replay if e['kind'] == 'raw_reconciliation_gap' and e['stream'] != 'stdin']
        assert client.call('health')['warm'] == {'adopted': [row['execution_id']], 'ended': [], 'pipe': [], 'uncertain': []}
        scratch.wait(lambda: scratch.state(row)['native_session_state'] == 'idle')
        scratch.wait(lambda: any(e['kind'] == 'adoption_caught_up' for e in client.call(
            'replay', execution_id=row['execution_id'], limit=500)['events']))
        again = scratch.send(row, 'and it carries on')
        scratch.wait(lambda: client.call('receipt', execution_id=row['execution_id'], message_uuid=again).get('completed'))
        assert [frame['message']['content'] for frame in users(row)] == ['hold the turn open', 'and it carries on']
        assert not client.call('recoveries', execution_id=row['execution_id'])
        assert witness(row['pid']) == row['process_witness']  # adoption signalled nothing


def test_a_graceful_host_exit_during_a_catch_up_leaves_the_generation_adoptable(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        scratch.start()
        scratch.stop_host(signal.SIGTERM)
        assert witness(row['pid']) == row['process_witness']
        scratch.start()
        scratch.wait(lambda: scratch.state(row)['owner'] == 'host' and scratch.ready(row))
        mid = scratch.send(row, 'third host')
        scratch.wait(lambda: scratch.client.call('receipt', execution_id=row['execution_id'], message_uuid=mid).get('completed'))


# --------------------------------------------------------------------------------- catch-up, §7.4

def test_a_pending_permission_and_hook_are_answered_and_a_gap_request_is_decided(tmp_path):
    with Scratch(tmp_path, kill_on='killed-hook') as scratch:
        scratch.start()
        row = scratch.launch()
        emit(row, b'{"type":"control_request","request_id":"answered-then-unwritten","request":{"subtype":"can_use_tool",'
                  b'"tool_name":"inert","tool_use_id":"t1","input":{"n":1.50}}}\n')
        emit(row, line({'type': 'control_request', 'request_id': 'killed-hook', 'request': {
            'subtype': 'hook_callback', 'callback_id': 'root-search-guard', 'tool_use_id': 't2', 'input': {
                'cwd': str(tmp_path), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                'tool_input': {'command': 'true'}, 'tool_use_id': 't2'}}}))
        scratch.host.wait(timeout=20)  # the patched write kills the host before the frame reaches the FIFO
        emit(row, b'{"type":"control_request","request_id":"in-the-gap","request":{"subtype":"can_use_tool",'
                  b'"tool_name":"inert","tool_use_id":"t3","input":{"n":2.50}}}\n')
        scratch.wait(lambda: b'in-the-gap' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        scratch.kill_on = None
        scratch.start()
        scratch.wait(lambda: not scratch.state(row).get('pending_native_requests'))
        raw = [value for value in Path(row['run_dir'], 'seen.jsonl').read_bytes().splitlines()
               if b'control_response' in value]
        answered = [json.loads(value)['response']['request_id'] for value in raw]
        assert sorted(answered) == ['answered-then-unwritten', 'in-the-gap', 'killed-hook']
        assert not [frame for frame in users(row)]
        gap, = [json.loads(value) for value in raw if b'in-the-gap' in value]
        assert gap['response']['response']['updatedInput'] == {'n': 2.5}


def adopted_controls(tmp_path, operation, **params):
    """A Manager's control the stand-in swallowed when its host died; the second host runs in-process."""
    scratch = Scratch(tmp_path)
    scratch.start()
    row = scratch.launch(role='Manager')
    control_stand_in(row, 'fixture_mute', subtypes=['set_model', 'interrupt'])
    rid = str(uuid.uuid4())
    scratch.client.call('begin_control', execution_id=row['execution_id'], generation=1, request_id=rid,
                        operation=operation, **params)
    scratch.wait(lambda: any(frame.get('request_id') == rid for frame in seen(row)))
    scratch.stop_host()
    return scratch, row, rid


@pytest.mark.parametrize('operation,params,subtype', [('set_model', {'model': 'sonnet'}, 'set_model'),
                                                      ('interrupt', {'authority': 'fixture'}, 'interrupt')])
def test_a_pending_setter_or_interrupt_becomes_uncertain_and_is_never_reissued(tmp_path, operation, params, subtype):
    scratch, row, rid = adopted_controls(tmp_path, operation, **params)
    async def scenario():
        async with serving(scratch) as host:
            session = host.sessions[row['native_uuid']]
            await caught_up(host, session)
            control = host.store.get('controls', session.sid, rid)
            assert control['state'] == 'uncertain' and control['status'] == 'pending'
            assert rid not in session.record['pending_control_requests']
            assert len([frame for frame in seen(row) if frame.get('request', {}).get('subtype') == subtype]) == 1
            if operation == 'interrupt':
                assert session.record['interrupt_authorized'] == rid  # the turn's result still classifies it
            else:
                settings = [frame for frame in host_frames(row) if frame.get('request', {}).get('subtype') == 'get_settings']
                assert len(settings) == 2  # launch's own, and one to resolve the setter
                assert session.record['setting_control_pending']  # a setter nobody saw land stays gated, by readback
            emit(row, line({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': rid, 'response': {}}}))
            await until(lambda: host.store.get('controls', session.sid, rid)['status'] == 'success')
            assert not rows_of(host, session.sid, 'protocol_attention')
    try:
        asyncio.run(scenario())
    finally:
        scratch.__exit__()


def test_a_process_never_initialized_gets_the_launch_initialize_never_a_user_turn(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record.update(initialized=False, state='initializing', setting_control_pending=True)
        write_record(scratch, record)
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.record['state'] == 'initializing'
                await until(lambda: session.record.get('initialized') and session.record['state'] == 'ready'
                            and not session.record.get('setting_control_pending'))
                await caught_up(host, session)
                sent = [frame for frame in host_frames(row) if frame.get('request', {}).get('subtype') == 'initialize']
                assert sent[-1]['request']['hooks'] == INITIALIZE_HOOKS  # first initialize of this process, with hooks
                assert not rows_of(host, session.sid, 'gap_readback_requested')  # a readback would register none
                assert not users(row)
        asyncio.run(scenario())


def test_send_waits_behind_the_catch_up_gate_from_before_the_bind(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        raw = line({'type': 'assistant', 'uuid': 'still-to-read', 'message': {'role': 'assistant', 'content': []}})
        emit(row, raw)  # a suffix to read: the gate must already be held while step 1 waits, not only at the readback
        scratch.wait(lambda: raw in Path(row['run_dir'], 'stdout.bin').read_bytes())
        async def scenario():
            host = Host(scratch.root, scratch.sock, builder, auth, stdio_proof={'ok': True})
            session = host.sessions[row['native_uuid']]
            task = asyncio.create_task(host.serve())
            try:
                for _ in range(64):  # serve's own awaits vary; the invariant is the order, never a tick count
                    if session.command_lock.locked():
                        break
                    await asyncio.sleep(0)
                # Held while the socket has not bound yet: the supervisor starts only after start_unix_server.
                assert session.command_lock.locked() and host.supervisor_task is None
                await until(lambda: host.supervisor_task is not None)
            finally:
                if host.supervisor_task is not None:
                    host.supervisor_task.cancel()
                for work in (*session.tasks, *session.control_tasks):
                    work.cancel()
                await asyncio.gather(*([host.supervisor_task] if host.supervisor_task is not None else []),
                                     *session.tasks, *session.control_tasks, return_exceptions=True)
                session.process.close_readers()
                session.process.stdin.close()
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                host.store.db.close()
                os.close(host.host_lock)
        asyncio.run(scenario())


@pytest.mark.parametrize('failure', ['OperationalError', 'SpaceExhausted'])
def test_an_infrastructure_error_owner_is_restored_paused_and_released_without_losing_output(tmp_path, failure):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record.update(infrastructure_error=failure, state='infrastructure_error', state_before_infrastructure_error='ready')
        write_record(scratch, record)
        raw = line({'type': 'assistant', 'uuid': 'kept-through-the-failure', 'parent_tool_use_id': None, 'message': {
            'role': 'assistant', 'content': [{'type': 'text', 'text': 'kept'}]}})
        emit(row, raw)
        path = Path(row['run_dir'], 'stdout.bin')
        scratch.wait(lambda: raw in path.read_bytes())
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                if failure == 'OperationalError':  # stays until its release; a typed disk-full releases by itself
                    assert session.infrastructure_error == failure and session.process.paused
                    await asyncio.sleep(.1)
                    assert not rows_of(host, session.sid, 'adoption_caught_up') and session.process.stdout.offset < path.stat().st_size
                    with pytest.raises(RuntimeError, match='not initialized'):
                        await asyncio.wait_for(session.send(str(uuid.uuid4()), 'refused', 'refused'), 5)  # refused, not parked
                    host.clear_infrastructure_error(row['execution_id'], 'fixture storage works again')
                await until(lambda: not session.infrastructure_error and rows_of(host, session.sid, 'adoption_caught_up'))
                assert session.record['state'] == 'ready' and not session.process.paused
                assert len([r for r in rows_of(host, session.sid, 'native_frame')
                            if json.loads(r['detail']).get('uuid') == 'kept-through-the-failure']) == 1
                assert session.lost_bytes == {'stdout': 0, 'stderr': 0}
                assert not [r for r in rows_of(host, session.sid, 'raw_reconciliation_gap') if r['stream'] != 'stdin']
        asyncio.run(scenario())


@pytest.mark.parametrize('journaled', [True, False], ids=['stdin-closed', 'not-closed'])
def test_input_closing_stays_only_if_journaled_and_the_close_is_never_reissued(tmp_path, journaled):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record.update(state='input_closing', close_reason='manual')
        write_record(scratch, record)
        if journaled:
            from claude_headless.store import Store
            store = Store(scratch.root)
            # The writer journals the close as its typed column in the same batch as the event.
            store.db.execute('UPDATE sessions SET stdin_closed_generation=? WHERE sid=?',
                             (record['generation'], record['native_uuid']))
            store.db.commit()
            store.db.close()
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.record['state'] == ('input_closing' if journaled else 'ready')
                assert session.record['close_reason'] == ('manual' if journaled else None)
                await caught_up(host, session)
                assert not [frame for frame in host_frames(row)
                            if frame.get('request', {}).get('subtype') == 'end_session']
        asyncio.run(scenario())


@pytest.mark.parametrize('status,expected', [('accepted', 'accepted'), ('claimed', 'blocked')])
def test_an_accepted_recovery_stays_open_and_a_claimed_one_is_uncertain(tmp_path, status, expected):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        sid = row['native_uuid']
        from claude_headless.store import Store
        store = Store(scratch.root)
        store.put('recoveries', sid, {'recovery_id': 'r1', 'execution_id': row['execution_id'], 'status': status,
            'action_uuid': str(uuid.uuid4()), 'incident_cursor': None, 'source_message_uuids': [], 'generation': 1,
            'reason': 'crash'}, 'r1')
        store.db.close()
        async def scenario():
            async with serving(scratch) as host:
                assert host.store.get('recoveries', sid, 'r1')['status'] == expected
                assert bool(incidents(host, sid, 'recovery_uncertain')) == (status == 'claimed')
        asyncio.run(scenario())


def test_a_turn_adopted_mid_way_treats_the_folder_as_unknown_until_its_result(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        repo = tmp_path / 'repo'
        (repo / '.git').mkdir(parents=True)
        def hook(rid):
            return line({'type': 'control_request', 'request_id': rid, 'request': {
                'subtype': 'hook_callback', 'callback_id': 'root-search-guard', 'tool_use_id': 'tool-' + rid, 'input': {
                    'cwd': str(repo), 'hook_event_name': 'PreToolUse', 'tool_name': 'Bash',
                    'tool_input': {'command': 'grep -rn foo .'}, 'tool_use_id': 'tool-' + rid}}})
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.adopted_turn
                await caught_up(host, session)
                emit(row, hook('during'))
                await until(lambda: session._permission_decision('during'))
                during = session._permission_decision('during')
                assert (during['behavior'], during['cwd_known']) == ('no_opinion', False)
                mid = row.get('last_input_uuid') or session.record['last_input_uuid']
                emit(row, line(result_frame(mid)) + line(IDLE))
                await until(lambda: session.record.get('primary_turn_open') is False)
                assert not session.adopted_turn
                emit(row, hook('after'))
                await until(lambda: session._permission_decision('after'))
                assert session._permission_decision('after')['behavior'] == 'deny'
                assert not incidents(host, session.sid, 'root_search_hook')  # a result it never saw raised no flag
        asyncio.run(scenario())


def test_a_failed_adoption_cannot_launder_a_blocked_session_into_ready(tmp_path, monkeypatch):
    """State is restored from durable facts, because a failed adoption overwrites `state`."""
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        write_record(scratch, {**host_store_record(scratch, row), 'state': 'launch_blocked',
                               'financial_route_attention': True})
        build = adoption.build
        def raises(host, record, alive):
            raise RuntimeError('fixture')
        monkeypatch.setattr(adoption, 'build', raises)
        async def first():
            async with serving(scratch) as host:
                assert host.store.get('sessions', row['native_uuid'])['state'] == 'ownership_unknown'
        asyncio.run(first())
        monkeypatch.setattr(adoption, 'build', build)
        async def second():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.record['state'] == 'launch_blocked'
                await caught_up(host, session)
                assert session.record['state'] == 'launch_blocked'
        asyncio.run(second())


def test_workflowy_tools_are_rechecked_and_the_bearer_comes_from_the_launch_route(tmp_path, monkeypatch):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        write_record(scratch, {**host_store_record(scratch, row), 'workflowy_readiness_required': True,
                               'workflowy_ready': False})
        monkeypatch.setenv('WORKFLOWY_MCP_BEARER', 'fixture-bearer')
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.record['state'] == 'initializing'
                assert session.workflowy_bearer == 'fixture-bearer'
                await until(lambda: session.record.get('workflowy_ready'))
                await until(lambda: session.record['state'] == 'ready')
                await caught_up(host, session)
        asyncio.run(scenario())


def test_a_missing_bearer_does_not_stop_an_adoption(tmp_path, monkeypatch):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        write_record(scratch, {**host_store_record(scratch, row), 'workflowy_readiness_required': True,
                               'workflowy_ready': True})
        import claude_headless.launch as launch
        def none(environ):
            raise RuntimeError('no bearer')
        monkeypatch.setattr(launch, '_resolve_bearer', none)
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                assert session.workflowy_bearer is None and session.record['state'] == 'ready'
        asyncio.run(scenario())


def test_an_intent_journaled_only_in_raw_stays_a_visible_intent_never_a_replay(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        with Path(row['run_dir'], 'stdin.bin').open('ab') as raw:
            raw.write(b'{"type":"user","uuid":"never-indexed"}\n')
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                gap, = rows_of(host, session.sid, 'raw_reconciliation_gap')
                assert gap['stream'] == 'stdin'
                await caught_up(host, session)
                assert not users(row) and not session.record.get('protocol_attention')
        asyncio.run(scenario())


def test_a_quota_interrupt_lost_with_the_host_is_retried_by_the_next_retry_frame(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        record = host_store_record(scratch, row)
        record['quota_halt'] = {'status': 'interrupting', 'generation': 1, 'halt_id': 'h', 'interrupt_state': None,
                                'rate_limit_type': 'seven_day', 'resets_at': None, 'attempts': 1, 'incident_id': None}
        write_record(scratch, record)
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[row['native_uuid']]
                await caught_up(host, session)
                assert session.record['quota_halt']['interrupt_state'] == 'uncertain'
                assert session.record['quota_halt']['status'] == 'interrupting'
        asyncio.run(scenario())


def test_a_readback_holds_mcp_controls_back_rather_than_failing_them(tmp_path):
    async def scenario():
        issued = []
        session = SimpleNamespace(collection_in_progress=True, record={}, process=None,
                                  sid='s', store=SimpleNamespace())
        import claude_headless.controls as module
        real = (module._require_alive, module._issue_control, module.await_control, module._record_update, module.receipt)
        module._require_alive = lambda s: None
        module._issue_control = lambda s, **kw: issued.append(kw) or 'rid'
        async def reply(s, rid):
            return {}
        module.await_control = reply
        module._record_update = lambda *a, **kw: None
        module.receipt = lambda s, rid: {'request_id': rid}
        try:
            task = asyncio.create_task(controls.mcp_control(session, 'mcp_status'))
            await asyncio.sleep(.01)
            assert not issued and not task.done()
            session.collection_in_progress = False
            assert (await asyncio.wait_for(task, 2))['request_id'] == 'rid' and issued
        finally:
            (module._require_alive, module._issue_control, module.await_control, module._record_update,
             module.receipt) = real
    asyncio.run(scenario())


# ------------------------------------------------------------------------------------- C-H exactly-once

def invocation(tool_use_id, state='pending', intent='invoke', key='nxi1-fixed', keyed=True):
    return {'workflowy_invocation': {'invocation_id': key, 'intent': intent, 'state': state, 'keyed': keyed,
            'signature': [None, 'mcp__workflowy__node', '{"a":1.50}'], 'input_raw': '{"a":1.50}', 'tool_use_id': tool_use_id}}


REISSUE = {'tool_use_id': 'reissue', 'tool_name': 'mcp__workflowy__node', 'request_id': 'r2'}


def test_restore_gives_tuples_so_an_unresolved_reissue_recovers_the_same_key():
    calls = WorkflowyInvocations()
    calls.restore([invocation('first')], [{'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'ambiguous'}])
    restored = next(iter(calls.calls.values()))
    assert type(restored['signature']) is tuple and restored['state'] == 'ambiguous'
    row = calls.prepare(REISSUE, '{"a":1.50}')
    assert row['invocation_id'] == 'nxi1-fixed' and row['intent'] == 'recover' and restored['state'] == 'adopted'
    assert 'recover' in calls.input(row, {'protocol': 1})
    assert calls.input(row, {}) is None  # an unkeyed daemon still cannot turn recover into invoke


def test_restore_keeps_pending_recovery_adoptable_until_conclusive():
    calls = WorkflowyInvocations()
    calls.restore([invocation('first'), invocation('second', intent='recover')],
                  [{'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'ambiguous'}])
    states = {row['tool_use_id']: row['state'] for row in calls.calls.values()}
    assert states == {'first': 'adopted', 'second': 'pending'}
    row = calls.prepare(REISSUE, '{"a":1.50}')
    assert (row['invocation_id'], row['intent']) == ('nxi1-fixed', 'recover')
    calls.observe({'tool_use_id': 'second', 'content': 'completed'})
    calls.observe({'tool_use_id': 'reissue', 'is_error': True, 'content': 'Connection closed'})
    assert calls.prepare({**REISSUE, 'tool_use_id': 'fresh'}, '{"a":1.50}')['invocation_id'] != 'nxi1-fixed'


def test_restore_keeps_a_resolved_call_resolved_and_a_not_sent_delay():
    calls = WorkflowyInvocations()
    calls.restore([invocation('first')], [{'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'resolved'}])
    assert calls.prepare(REISSUE, '{"a":1.50}')['invocation_id'] != 'nxi1-fixed'
    delayed = WorkflowyInvocations()
    delayed.restore([invocation('first')], [{'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'not_sent',
                                             'retry_after': 3}])
    row = delayed.prepare(REISSUE, '{"a":1.50}')
    assert (row['invocation_id'], row['intent'], row['retry_after']) == ('nxi1-fixed', 'invoke', 3)
    completed = WorkflowyInvocations()
    completed.restore([invocation('first'), invocation('second', intent='recover')], [
        {'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'resolved'},
        {'tool_use_id': 'first', 'invocation_id': 'nxi1-fixed', 'state': 'ambiguous'}])
    assert {row['state'] for row in completed.calls.values()} == {'resolved'}
    assert completed.prepare(REISSUE, '{"a":1.50}')['invocation_id'] != 'nxi1-fixed'


# ---------------------------------------------------------------------------------- dead at reconstruct

def host_store_record(scratch, row):
    from claude_headless.store import Store
    store = Store(scratch.root)
    record = store.get('sessions', row['native_uuid'])
    store.db.close()
    return record


def write_record(scratch, record):
    from claude_headless.store import Store
    store = Store(scratch.root)
    store.put('sessions', record['native_uuid'], record)
    store.db.close()


def kill_child(scratch, row):
    os.kill(row['pid'], signal.SIGKILL)
    deadline = time.monotonic() + 10
    while witness(row['pid']) == row['process_witness']:
        assert time.monotonic() < deadline
        time.sleep(.01)


def test_a_generation_dead_at_reconstruct_is_parsed_then_recovered_once(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        emit(row, line({'type': 'assistant', 'uuid': 'its-last-words', 'parent_tool_use_id': None, 'message': {
            'role': 'assistant', 'content': [{'type': 'text', 'text': 'last'}]}}))
        scratch.wait(lambda: b'its-last-words' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        kill_child(scratch, row)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                assert host.warm['ended'] == [row['execution_id']] and not host.warm['adopted']
                await until(lambda: host.store.get('sessions', sid)['generation'] == 2
                            and host.store.records('recoveries', sid)[0]['status'] in ('accepted', 'completed'))
                recovery, = host.store.records('recoveries', sid)
                assert recovery['submitted'] == LOSS_RECOVERY_TEXT and recovery['source_message_uuids'] == [mid]
                assert len([r for r in rows_of(host, sid, 'native_frame')
                            if json.loads(r['detail']).get('uuid') == 'its-last-words']) == 1
                exit_row, = [r for r in rows_of(host, sid, 'process_exit') if r['generation'] == 1]
                detail = json.loads(exit_row['detail'])
                assert detail['exit_code'] is None and detail['exit_code_unknown'] is True
                crash, = incidents(host, sid, 'crash_missing_result')
                assert crash['detail']['exit_code'] is None and crash['detail']['exit_code_unknown'] is True
                session = host.sessions[sid]
                scratch.children[session.process.pid] = session.record['process_witness']
                await until(lambda: not session.pending and session.record.get('native_session_state') == 'idle')
        asyncio.run(scenario())
        second = dict(row, run_dir=str(Path(row['run_dir']).parent / 'g000002'))
        async def again():
            async with serving(scratch) as host:  # repeated reconstruction cannot make a second recovery
                await asyncio.sleep(.1)
                assert len(host.store.records('recoveries', sid)) == 1
        asyncio.run(again())
        assert len([frame for frame in users(second) if frame['message']['content'] == LOSS_RECOVERY_TEXT]) == 1


def test_a_dead_generation_whose_suffix_holds_the_result_needs_no_recovery(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        emit(row, line(result_frame(mid)))
        scratch.wait(lambda: b'"result"' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        kill_child(scratch, row)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                await until(lambda: host.store.get('sessions', sid)['owner'] == 'gone' and sid not in host.sessions)
                assert host.store.get('receipts', sid, mid)['completed']
                assert not host.store.records('recoveries', sid)
        asyncio.run(scenario())


def test_a_generation_already_ended_is_not_taken_over_again(tmp_path):
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row = scratch.launch()
        client.call('close_input', execution_id=row['execution_id'], generation=1)
        scratch.wait(lambda: scratch.state(row)['owner'] == 'gone')
        scratch.stop_host()
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                assert sid not in host.sessions and not any(host.warm.values())
                assert len(rows_of(host, sid, 'process_exit')) == 1
                assert not rows_of(host, sid, 'generation_adopted')
        asyncio.run(scenario())


def test_a_reused_pid_is_gone_and_is_never_touched(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        kill_child(scratch, row)
        record = host_store_record(scratch, row)
        record['pid'] = os.getpid()  # alive, and not the recorded process
        write_record(scratch, record)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                await until(lambda: host.store.get('sessions', sid)['owner'] == 'gone')
                assert host.warm['ended'] == [row['execution_id']]
                assert rows_of(host, sid, 'generation_adopted') and rows_of(host, sid, 'process_drains_settled')
                assert not host.store.get('sessions', sid).get('protocol_attention')  # gone, not unreadable
        asyncio.run(scenario())


@pytest.mark.parametrize('damage', ['missing', 'short'])
def test_raw_missing_or_short_at_a_dead_generation_is_attention_never_replay(tmp_path, damage):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        kill_child(scratch, row)
        path = Path(row['run_dir'], 'stdout.bin')
        if damage == 'missing':
            path.unlink()
        else:
            path.write_bytes(path.read_bytes()[:10])
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                record = host.store.get('sessions', sid)
                assert record['protocol_attention'] and (record['owner'], record['state']) == ('gone', 'exited')
                assert incidents(host, sid, 'reconciliation_uncertain')[0]['message_uuids'] == [mid]
                assert not host.store.records('recoveries', sid)
                assert not host.empty_conversation_proved(sid, record)
                assert not [r for r in rows_of(host, sid, 'raw_reconciliation_gap') if r['stream'] != 'stdin']
        asyncio.run(scenario())


def test_a_dead_generation_this_host_cannot_read_stays_unparsed_and_unreplayed(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        emit(row, line({'type': 'assistant', 'uuid': 'unread', 'message': {'role': 'assistant', 'content': []}}))
        path = Path(row['run_dir'], 'stdout.bin')
        scratch.wait(lambda: b'unread' in path.read_bytes())
        kill_child(scratch, row)
        write_record(scratch, {**host_store_record(scratch, row), 'channels': 0})
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                record = host.store.get('sessions', sid)
                assert record['protocol_attention'] and record['owner'] == 'gone'
                assert not [r for r in rows_of(host, sid) if json.loads(r['detail']).get('uuid') == 'unread']
                assert not [r for r in rows_of(host, sid, 'raw_reconciliation_gap') if r['stream'] != 'stdin']
                assert incidents(host, sid, 'reconciliation_uncertain')[0]['message_uuids'] == [mid]
                assert not host.store.records('recoveries', sid)
        asyncio.run(scenario())


def test_an_ended_failed_start_is_not_escalated_again_by_each_host(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        kill_child(scratch, row)
        write_record(scratch, {**host_store_record(scratch, row), 'owner': 'gone', 'state': 'exited', 'exit_code': 3,
                               'last_result_cursor': None})
        async def scenario():
            async with serving(scratch) as host:
                assert not incidents(host, row['native_uuid'], 'startup_failure')
        asyncio.run(scenario())


@pytest.mark.parametrize('evidence', ['queued-wake', 'wake-turn-open'])
def test_a_lost_wake_recovers_once_with_no_inputs(tmp_path, evidence):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.stop_host()
        kill_child(scratch, row)
        write_record(scratch, {**host_store_record(scratch, row), **({'native_wake_pending': True}
                     if evidence == 'queued-wake' else {'primary_turn_open': True})})
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                lost, = incidents(host, sid, 'background_lost') or [None]
                await until(lambda: incidents(host, sid, 'background_lost'))
                lost, = incidents(host, sid, 'background_lost')
                assert lost['detail']['native_wake_pending'] == (evidence == 'queued-wake')
                await until(lambda: (host.store.records('recoveries', sid) or [{}])[0].get('status') in ('accepted', 'completed'))
                recovery, = host.store.records('recoveries', sid)
                assert recovery['source_message_uuids'] == []
                session = host.sessions[sid]
                scratch.children[session.process.pid] = session.record['process_witness']
        asyncio.run(scenario())


# ------------------------------------------------------------------------------------------ §7.7 fallback

def damage_protocol(scratch, row):
    record = host_store_record(scratch, row)
    record['channels'] = 2
    write_record(scratch, record)
    return lambda: write_record(scratch, {**host_store_record(scratch, row), 'channels': 1})


def damage_path(scratch, row):
    path = Path(row['run_dir'], 'stdout.bin')
    aside = path.with_name('stdout.aside')
    path.rename(aside)
    path.write_bytes(aside.read_bytes())
    return lambda: aside.replace(path)


@pytest.mark.parametrize('damage,why', [(damage_protocol, 'unknown channels protocol 2'),
                                        (damage_path, 'adoption raised ValueError'), (None, 'adoption raised RuntimeError')],
                         ids=['unknown-protocol', 'identity-mismatch', 'adoption-raises'])
def test_a_bad_record_is_isolated_written_nothing_and_the_next_good_host_adopts_it(tmp_path, damage, why, monkeypatch):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        bad, good = scratch.launch(), scratch.launch()
        mid = scratch.send(bad, 'hold the turn open')
        scratch.wait(lambda: scratch.state(bad).get('primary_turn_open') is True)
        emit(bad, line(TASK) + line(LEVEL))
        scratch.wait(lambda: scratch.state(bad).get('background_tasks'))
        scratch.stop_host()
        repair = damage(scratch, bad) if damage else None
        sid = bad['native_uuid']
        build = adoption.build
        if damage is None:
            def raises(host, record, alive):
                if record['native_uuid'] == sid:
                    raise RuntimeError('fixture')
                return build(host, record, alive)
            monkeypatch.setattr(adoption, 'build', raises)
        async def first():
            from claude_headless.store import Store
            store = Store(scratch.root)
            before = ([dict(r) for r in store.db.execute('SELECT * FROM events WHERE sid=? ORDER BY seq', (sid,))],
                      store.receipts(sid), store.records('recoveries', sid))
            stored = store.get('sessions', sid)
            store.db.close()
            async with serving(scratch) as host:
                record = host.store.get('sessions', sid)
                assert sid not in host.sessions and (record['owner'], record['state']) == ('unknown', 'ownership_unknown')
                assert good['native_uuid'] in host.sessions and host.warm['uncertain'] == [bad['execution_id']]
                assert host.warm['adopted'] == [good['execution_id']]
                failed, = incidents(host, sid, 'adoption_failed')
                assert failed['detail']['reason'] == why and failed['detail']['pid'] == bad['pid']
                events, receipts, recoveries = touches(host, sid)
                assert events == [row for row in before[0] if row['kind'] != 'incident']
                assert (receipts, recoveries) == before[1:]
                assert record['background_tasks'] == stored['background_tasks'] and record['background_unsettled']
                assert witness(bad['pid']) == bad['process_witness']
                host.recheck_orphans()  # alive: nothing, however often it looks
                assert host.store.get('sessions', sid)['state'] == 'ownership_unknown'
        asyncio.run(first())
        assert not [frame for frame in host_frames(bad) if frame.get('request', {}).get('subtype') == 'end_session']
        async def second():
            async with serving(scratch) as host:  # one more bad start: still one escalation
                assert len(incidents(host, sid, 'adoption_failed')) == 1
                assert host.store.get('sessions', sid).get('pending_escalations') == [incidents(host, sid, 'adoption_failed')[0]['incident_id']]
        asyncio.run(second())
        if repair:
            repair()
        monkeypatch.setattr(adoption, 'build', build)
        async def third():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                assert session.process.pid == bad['pid'] and host.warm['adopted'].count(bad['execution_id']) == 1
                assert session.record['owner'] == 'host' and not session.record.get('pending_escalations')
                await caught_up(host, session)
                assert session.record['background_tasks'] and session.pending == {mid}
                assert session.record['state'] == 'ready'
        asyncio.run(third())


def test_witness_gone_with_the_lock_held_stays_unknown_until_the_lock_frees(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        kill_child(scratch, row)
        sid = row['native_uuid']
        holder = owner_lock(scratch.root / sid / 'owner.lock')
        async def scenario():
            async with serving(scratch) as host:
                record = host.store.get('sessions', sid)
                assert sid not in host.sessions and record['state'] == 'ownership_unknown'
                assert host.warm['uncertain'] == [row['execution_id']]
                host.recheck_orphans()
                assert not rows_of(host, sid, 'orphan_owner_proved_gone')  # the lock is the proof, not the PID
                os.close(holder)
                host.recheck_orphans()
                await until(lambda: host.store.records('recoveries', sid))
                assert host.warm == {'adopted': [], 'ended': [row['execution_id']], 'pipe': [], 'uncertain': []}
                assert host.store.records('recoveries', sid)[0]['source_message_uuids'] == [mid]
                assert rows_of(host, sid, 'orphan_owner_proved_gone')
        asyncio.run(scenario())


def test_a_failed_adoption_is_killed_by_hand_and_the_orphan_recheck_runs_the_ended_path(tmp_path, monkeypatch):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        emit(row, line({'type': 'assistant', 'uuid': 'read-at-last', 'parent_tool_use_id': None, 'message': {
            'role': 'assistant', 'content': [{'type': 'text', 'text': 'x'}]}}))
        scratch.wait(lambda: b'read-at-last' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        sid = row['native_uuid']
        build = adoption.build
        def raises(host, record, alive):
            raise RuntimeError('fixture')
        monkeypatch.setattr(adoption, 'build', raises)
        async def scenario():
            async with serving(scratch) as host:
                monkeypatch.setattr(adoption, 'build', build)
                kill_child(scratch, row)
                host.recheck_orphans()
                await until(lambda: host.store.get('sessions', sid)['generation'] == 2
                            or host.store.get('sessions', sid)['owner'] == 'gone')
                assert len([r for r in rows_of(host, sid, 'native_frame')
                            if json.loads(r['detail']).get('uuid') == 'read-at-last']) == 1
                await until(lambda: host.store.records('recoveries', sid))
                assert not host.store.get('sessions', sid).get('pending_escalations')  # answered by the takeover
                await until(lambda: host.store.records('recoveries', sid)[0]['status'] in ('accepted', 'completed'))
                session = host.sessions.get(sid)
                if session:
                    scratch.children[session.process.pid] = session.record['process_witness']
        asyncio.run(scenario())


def test_a_frozen_retirement_stays_out_and_a_set_but_unfrozen_one_is_adopted(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        frozen, thawed = scratch.launch(), scratch.launch()
        scratch.stop_host()
        for row in (frozen, thawed):
            write_record(scratch, {**host_store_record(scratch, row), 'observation_transition': {'phase': 'frozen'}})
        os.kill(frozen['pid'], signal.SIGSTOP)
        deadline = time.monotonic() + 5
        while Path(f"/proc/{frozen['pid']}/stat").read_text().rsplit(')', 1)[1].split()[0] != 'T':
            assert time.monotonic() < deadline
            time.sleep(.01)
        async def scenario():
            async with serving(scratch) as host:
                assert frozen['native_uuid'] not in host.sessions  # recover_frozen_retirements skips host.sessions
                assert host.store.get('sessions', frozen['native_uuid'])['state'] == 'ownership_unknown'
                assert host.warm['uncertain'] == [frozen['execution_id']]
                adopted = host.sessions[thawed['native_uuid']]
                assert adopted.record['observation_transition'] is None and adopted.record['state'] == 'ready'
                os.kill(frozen['pid'], signal.SIGCONT)  # what recover_frozen_retirements does to genuine work
                deadline = time.monotonic() + 5
                while Path(f"/proc/{frozen['pid']}/stat").read_text().rsplit(')', 1)[1].split()[0] == 'T':
                    assert time.monotonic() < deadline
                    await asyncio.sleep(.01)
                host.recheck_orphans()
                await until(lambda: frozen['native_uuid'] in host.sessions)
                assert host.warm['adopted'].count(frozen['execution_id']) == 1 and not host.warm['uncertain']
        asyncio.run(scenario())


# ----------------------------------------------------------------------------------- §11: three callers

def closed_turn_on_a_doorbell(scratch, role='worker'):
    row = scratch.launch(role=role)
    mid = scratch.send(row, 'background job, turn closes')
    scratch.wait(lambda: scratch.client.call('receipt', execution_id=row['execution_id'], message_uuid=mid).get('completed'))
    scratch.wait(lambda: scratch.state(row).get('background_tasks'))
    assert scratch.state(row)['primary_turn_open'] is False and not scratch.state(row)['pending_message_uuids']
    return row


def recovered(row, generation=2):
    """The one continue the classifier sends, as its new process saw it."""
    return [frame['message']['content'] for frame in users(dict(row, run_dir=str(
        Path(row['run_dir']).parent / f'g{generation:06d}')))]


def test_closed_turn_background_recovers_through_exited(tmp_path):
    with Scratch(tmp_path) as scratch:
        client = scratch.start()
        row = closed_turn_on_a_doorbell(scratch)
        kill_child(scratch, row)
        scratch.wait(lambda: client.call('recoveries', execution_id=row['execution_id'])
                     and client.call('recoveries', execution_id=row['execution_id'])[0]['status'] in ('accepted', 'completed'))
        recovery, = client.call('recoveries', execution_id=row['execution_id'])
        assert recovery['source_message_uuids'] == [] and recovery['submitted'] == LOSS_RECOVERY_TEXT
        now = scratch.state(row)
        scratch.children[now['pid']] = now['process_witness']
        assert recovered(row) == [LOSS_RECOVERY_TEXT]
        assert 'PARTIAL' in LOSS_RECOVERY_TEXT and 'not Dan' in LOSS_RECOVERY_TEXT and LOSS_RECOVERY_TEXT.startswith(RECOVERY_TEXT)


def test_closed_turn_background_recovers_once_through_reconstruct_on_pipes(tmp_path):
    with Scratch(tmp_path, pipes=True) as scratch:
        scratch.start()
        row = closed_turn_on_a_doorbell(scratch)
        scratch.stop_host()
        deadline = time.monotonic() + 10
        while witness(row['pid']) == row['process_witness']:  # EOF: a pipe child ends by itself
            assert time.monotonic() < deadline
            time.sleep(.01)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                assert host.warm['pipe'] == [row['execution_id']] and not host.warm['adopted']
                await until(lambda: (host.store.records('recoveries', sid) or [{}])[0].get('status') in ('accepted', 'completed'))
                session = host.sessions[sid]
                scratch.children[session.process.pid] = session.record['process_witness']
                await until(lambda: not session.pending)
        asyncio.run(scenario())
        async def again():
            async with serving(scratch) as host:
                assert len(host.store.records('recoveries', sid)) == 1
                assert len(incidents(host, sid, 'background_lost')) == 1
        asyncio.run(again())


def test_a_late_orphan_on_pipes_runs_the_classifier_once_and_is_not_held_by_its_own_escalation(tmp_path):
    with Scratch(tmp_path, pipes=True, stubborn=True) as scratch:
        scratch.start()
        row = scratch.launch()
        mid = scratch.send(row, 'hold the turn open')
        scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        assert witness(row['pid']) == row['process_witness']  # still winding down when the next host starts
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                record = host.store.get('sessions', sid)
                assert record['state'] == 'ownership_unknown' and host.warm['pipe'] == [row['execution_id']]
                assert incidents(host, sid, 'ownership_unknown') and not host.store.records('recoveries', sid)
                kill_child(scratch, row)
                host.recheck_orphans()
                recovery, = host.store.records('recoveries', sid)
                assert recovery['source_message_uuids'] == [mid]
                record = host.store.get('sessions', sid)
                assert (record['owner'], record['state']) == ('gone', 'exited') and record['orphan_exit_rechecked']
                assert not [i for i in record.get('pending_escalations') or []]  # or consider_recovery would never run it
                host.recheck_orphans()
                assert len(host.store.records('recoveries', sid)) == 1
                await until(lambda: host.store.get('recoveries', sid, recovery['recovery_id'])['status'] in ('accepted', 'completed'))
                session = host.sessions[sid]
                scratch.children[session.process.pid] = session.record['process_witness']
        asyncio.run(scenario())


def test_a_late_orphan_with_a_background_job_recovers_through_recheck(tmp_path):
    with Scratch(tmp_path, pipes=True, stubborn=True) as scratch:
        scratch.start()
        row = closed_turn_on_a_doorbell(scratch)
        scratch.stop_host()
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                assert host.store.get('sessions', sid)['background_tasks']  # never cleared while it may be alive
                kill_child(scratch, row)
                host.recheck_orphans()
                recovery, = host.store.records('recoveries', sid)
                assert recovery['source_message_uuids'] == [] and recovery['submitted'] == LOSS_RECOVERY_TEXT
                await until(lambda: host.store.get('recoveries', sid, recovery['recovery_id'])['status'] in ('accepted', 'completed'))
                session = host.sessions[sid]
                scratch.children[session.process.pid] = session.record['process_witness']
        asyncio.run(scenario())


def test_an_adopted_closed_turn_keeps_its_task_and_no_recovery_runs(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = closed_turn_on_a_doorbell(scratch)
        scratch.stop_host()
        emit(row, line({'type': 'system', 'subtype': 'task_notification', 'task_id': 'doorbell', 'run_id': 'run-1',
                        'status': 'completed'}))
        scratch.wait(lambda: b'task_notification' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                session = host.sessions[sid]
                await until(lambda: not session.record.get('background_tasks'))
                assert session.record['native_wake_pending']  # the suffix observed it; its native wake still comes
                await caught_up(host, session)
                assert not host.store.records('recoveries', sid) and not incidents(host, sid, 'background_lost')
        asyncio.run(scenario())


def test_an_intentional_close_owes_no_background_recovery(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = closed_turn_on_a_doorbell(scratch)
        scratch.stop_host()
        write_record(scratch, {**host_store_record(scratch, row), 'close_reason': 'manual', 'state': 'exited_draining'})
        kill_child(scratch, row)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                await until(lambda: host.store.get('sessions', sid)['owner'] == 'gone')
                await asyncio.sleep(.05)
                assert not host.store.records('recoveries', sid) and not incidents(host, sid, 'background_lost')
                assert incidents(host, sid, 'background_exit_unknown')
        asyncio.run(scenario())


def test_a_second_classification_of_one_lost_generation_makes_no_second_recovery(tmp_path):
    """Repeated operational notices retain their identity without a dead notice row; recovery remains singular."""
    host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
    sid = str(uuid.uuid4())
    record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1, 'role': 'worker', 'initialized': True,
              'process_witness': {'pid': 1}, 'owner': 'gone', 'state': 'exited'}
    host.store.put('sessions', sid, record)
    stale = {'background_unsettled': True, 'background_tasks': {'doorbell': {'run_id': 'run-1'}}}
    try:
        for cursor in (None, 'store:1'):  # reconstruction, then a later proof with its own cursor
            host.supervisor.proved_loss(record, cursor, [], stale, 'fixture')
        notices = incidents(host, sid, 'background_lost')
        assert notices and {notice['incident_id'] for notice in notices} == {'background-lost-1'}
        assert len(host.store.records('recoveries', sid)) == 1
    finally:
        host.store.db.close()
        os.close(host.host_lock)


# ------------------------------------------------------------------------------------- Managers, §12

def no_continue(host, row):
    sid = row['native_uuid']
    assert not [action for action in host.store.records('recoveries', sid) if action['status'] != 'cancelled']
    assert host.store.get('sessions', sid)['generation'] == 1
    assert not users(row) or all(frame['message']['content'] != LOSS_RECOVERY_TEXT for frame in users(row))


@pytest.mark.parametrize('path', ['adopted', 'dead', 'pipes', 'late-orphan', 'background'])
def test_a_manager_gets_no_continue_whichever_path_it_takes(tmp_path, path):
    pipes = path in ('pipes', 'late-orphan')
    with Scratch(tmp_path, pipes=pipes, stubborn=path == 'late-orphan') as scratch:
        scratch.start()
        if path == 'background':
            row = closed_turn_on_a_doorbell(scratch, role='Manager')
        else:
            row = scratch.launch(role='Manager')
            scratch.send(row, 'hold the turn open')
            scratch.wait(lambda: scratch.state(row).get('primary_turn_open') is True)
        scratch.stop_host()
        if path in ('dead', 'background'):
            kill_child(scratch, row)
        sid = row['native_uuid']
        async def scenario():
            async with serving(scratch) as host:
                if path == 'adopted':
                    session = host.sessions[sid]
                    await caught_up(host, session)
                    assert session.process.pid == row['pid'] and session.record['primary_turn_open']
                    assert [frame['message']['content'] for frame in users(row)] == ['hold the turn open']
                    assert not [frame for frame in host_frames(row) if frame.get('request', {}).get('subtype') in
                                ('interrupt', 'end_session')]
                elif path == 'late-orphan':
                    kill_child(scratch, row)
                    host.recheck_orphans()
                    assert incidents(host, sid, 'recovery_withheld')
                elif path == 'pipes':
                    deadline = time.monotonic() + 10
                    while witness(row['pid']) == row['process_witness']:
                        assert time.monotonic() < deadline
                        await asyncio.sleep(.01)
                    host.recheck_orphans()
                else:
                    await until(lambda: host.store.get('sessions', sid)['owner'] == 'gone')
                await asyncio.sleep(1.2)  # one supervisor pass, which would run anything scheduled
                no_continue(host, row)
                if path == 'dead':
                    assert incidents(host, sid, 'recovery_withheld')
                if path == 'background':
                    assert not incidents(host, sid, 'background_lost')
        asyncio.run(scenario())


# --------------------------------------------------------------------------------------- health.warm

def test_health_warm_names_each_generation_once_and_honestly(tmp_path):
    with Scratch(tmp_path) as scratch:
        scratch.start()
        adopted, ended, uncertain = scratch.launch(), scratch.launch(), scratch.launch()
        scratch.stop_host()
        kill_child(scratch, ended)
        write_record(scratch, {**host_store_record(scratch, uncertain), 'channels': 99})
        pipe = str(uuid.uuid4())
        write_record(scratch, {'native_uuid': pipe, 'execution_id': 'cc-' + pipe, 'generation': 1, 'owner': 'host',
                               'state': 'ready', 'role': 'worker', 'pid': 999999999,
                               'process_witness': {'pid': 999999999, 'start_ticks': '1', 'boot_id': 'gone'}})
        async def scenario():
            async with serving(scratch) as host:
                health = await host.dispatch({'method': 'health', 'params': {}})
                assert health['warm'] == {'adopted': [adopted['execution_id']], 'ended': [ended['execution_id']],
                                          'pipe': ['cc-' + pipe], 'uncertain': [uncertain['execution_id']]}
                assert health['warm'] is not host.warm
        asyncio.run(scenario())


def test_adopted_idle_session_keeps_settled_since_and_collects_after_remaining_time(tmp_path):
    """A warm restart preserves an idle session's monotonic settled_since on the same boot, does not persist
    stale settled_age_seconds, reports the cumulative settled age through state/Catalog, and lets the collector
    close the process after only the remaining span (with its live native readback)."""
    from claude_headless.collection import collect_session

    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        scratch.wait(lambda: scratch.state(row).get('settled_age_seconds') is not None)
        scratch.stop_host(signal.SIGTERM)
        assert witness(row['pid']) == row['process_witness']
        record = host_store_record(scratch, row)
        saved = record.get('settled_since')
        assert type(saved) in (int, float) and saved > 0
        assert 'settled_age_seconds' not in record
        # Qualify this fixture record for collection so the adopted host proves end-to-end collection too.
        record['launch'] = {**record.get('launch', {}), 'collector_envelope': {'eligible': True}}
        record['native_effective_settings'] = {
            'autoCompactEnabled': False, 'idleCompaction': False, 'autoMemoryEnabled': False, 'fastMode': False,
            'env': {'DISABLE_CRON': '1', 'CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS': '1'}}
        record['native_effective_settings_generation'] = record['generation']
        write_record(scratch, record)

        clock = [saved + 10790.0]

        async def scenario():
            async with serving(scratch, monotonic=lambda: clock[0]) as host:
                session = host.sessions[sid]
                assert session.settled_since == saved
                assert session.record['settled_since'] == saved
                assert 'settled_age_seconds' not in host.store.get('sessions', sid)
                await caught_up(host, session)
                assert session.settled_since == saved  # gap_readback preserves the adopted settled clock
                state = await host.dispatch({'method': 'state', 'params': {'execution_id': row['execution_id']}})
                assert state['settled_age_seconds'] == pytest.approx(10790.0)
                assert not await collect_session(host, session)  # 10 s short of the 3-hour span
                clock[0] = saved + 10805.0  # only 15 s elapsed on the replacement host
                assert await collect_session(host, session)
                await until(lambda: session.record.get('owner') == 'gone')
                assert session.record['close_reason'] == 'collected'
                assert session.record['settled_since'] is None
                assert session.record['collection_proof']['settled_age_seconds'] >= 10800
        asyncio.run(scenario())


def test_adopted_settled_since_resets_on_gap_work_rejects_invalid_and_persists_reset_clear(tmp_path):
    """reset_settlement persists settled_since=None on disk; gap work frames clear a restored settled_since during
    catch-up; invalid/out-of-range saved settled_since values fall back to a fresh countdown."""
    from claude_headless.collection import collect_session

    with Scratch(tmp_path) as scratch:
        scratch.start()
        row = scratch.launch()
        sid = row['native_uuid']
        scratch.wait(lambda: scratch.state(row).get('settled_age_seconds') is not None)
        scratch.stop_host(signal.SIGTERM)
        saved = host_store_record(scratch, row)['settled_since']
        assert type(saved) in (int, float) and saved > 0

        # 1. reset_settlement clears settled_since on disk, not only in memory.
        clock = [saved + 500.0]

        async def clear_check():
            async with serving(scratch, monotonic=lambda: clock[0]) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                assert session.settled_since == saved
                session.reset_settlement()
                assert session.settled_since is None
                assert session.record['settled_since'] is None
                assert host.store.get('sessions', sid)['settled_since'] is None
        asyncio.run(clear_check())

        # 2. Invalid saved values (future, negative, bool, non-numeric) are ignored safely.
        for bad in (clock[0] + 100.0, -1.0, True, 'not-a-number'):
            record = host_store_record(scratch, row)
            record['settled_since'] = bad
            write_record(scratch, record)

            async def invalid_check():
                async with serving(scratch, monotonic=lambda: clock[0]) as host:
                    session = host.sessions[sid]
                    assert session.settled_since == clock[0]
                    assert session.record['settled_since'] == clock[0]
            asyncio.run(invalid_check())

        # 3. Work emitted while no host was running resets the restored settled_since during catch-up.
        record = host_store_record(scratch, row)
        record['settled_since'] = saved
        write_record(scratch, record)
        gap_frame = line({'type': 'assistant', 'uuid': 'gap-work-assistant', 'parent_tool_use_id': None, 'message': {
            'id': 'm-gap', 'role': 'assistant', 'model': 'claude-haiku-5-5',
            'content': [{'type': 'text', 'text': 'worked in the gap'}]}})
        emit(row, gap_frame)
        scratch.wait(lambda: b'gap-work-assistant' in Path(row['run_dir'], 'stdout.bin').read_bytes())
        clock[0] = saved + 20000.0

        async def gap_work_check():
            async with serving(scratch, monotonic=lambda: clock[0]) as host:
                session = host.sessions[sid]
                await caught_up(host, session)
                assert session.settled_since != saved
                assert session.record['settled_since'] != saved
                assert not await collect_session(host, session)
        asyncio.run(gap_work_check())


def cli(run, stubborn=False):
    """Inert CLI on real stdio: answers controls, echoes input, holds a turn open on request."""
    mute, state, tasks = set(), 'idle', []
    def output(frame):
        os.write(1, line(frame))
    def reply(event, body=None):
        output({'type': 'control_response', 'response': {'subtype': 'success', 'request_id': event['request_id'],
                                                         'response': body or {}}})
    for raw in sys.stdin.buffer:
        with (run / 'seen.jsonl').open('ab', buffering=0) as log:
            log.write(raw)
        frame = json.loads(raw)
        if frame['type'] == 'control_request':
            request, subtype = frame['request'], frame['request']['subtype']
            if subtype in mute:
                continue
            if subtype == 'initialize':
                reply(frame, {'account': {'subscriptionType': 'Claude Max'}, 'session_state': state, 'pid': os.getpid(),
                              'claude_code_version': '2.1.300'})
                output({'type': 'system', 'subtype': 'background_tasks_changed', 'tasks': tasks})
            elif subtype == 'get_settings':
                reply(frame, {'applied': {'model': 'claude-haiku-5-5', 'effort': 'low'}, 'effective': {'effortLevel': 'low'}})
            elif subtype == 'mcp_status':
                reply(frame, {'mcpServers': [{'name': 'workflowy', 'status': 'connected',
                                              'tools': [{'name': 'mcp__workflowy__node'}]}]})
            elif subtype == 'end_session':
                reply(frame)
                return
            elif subtype == 'fixture_emit':
                data = base64.b64decode(request['data'])
                if b'task_started' in data:
                    tasks = [{'task_id': 'doorbell', 'run_id': 'run-1'}]
                # A later initialize must report the state the stand-in just emitted. Otherwise
                # adoption ordering makes this fake say running after its own idle frame.
                for raw_event in data.splitlines():
                    try:
                        event = json.loads(raw_event)
                    except (ValueError, UnicodeDecodeError):
                        continue  # tests also emit deliberately partial/malformed native bytes
                    if isinstance(event, dict) and event.get('type') == 'system' and event.get('subtype') == 'session_state_changed':
                        state = event['state']
                os.write(2 if request.get('stderr') else 1, data)
            elif subtype == 'fixture_mute':
                mute.update(request['subtypes'])
            else:
                reply(frame)
        elif frame['type'] == 'user':
            mid = frame['uuid']
            output({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': frame['message']})
            if frame['message']['content'].startswith('hold'):
                state = 'running'
                output({'type': 'system', 'subtype': 'init', 'uuid': str(uuid.uuid4()), 'apiKeySource': 'none',
                        'model': 'claude-haiku-5-5'})
                output({'type': 'command_lifecycle', 'command_uuid': mid, 'state': 'started', 'uuid': str(uuid.uuid4())})
                output({'type': 'system', 'subtype': 'session_state_changed', 'state': 'running'})
            else:
                state = 'idle'
                output(result_frame(mid))
                output(IDLE)
                if frame['message']['content'].startswith('background'):
                    tasks = [{'task_id': 'doorbell', 'run_id': 'run-1'}]
                    output(TASK)
                    output(LEVEL)
    while stubborn:
        time.sleep(60)  # an exiting process that outlives its pipes, until the test kills its exact PID


def host_main(root, sock):
    if os.environ.get('FIXTURE_KILL_ON'):
        marker, write = os.environ['FIXTURE_KILL_ON'].encode(), channels.Input.write
        def killed_before_write(self, data):
            if marker in data:
                os.kill(os.getpid(), signal.SIGKILL)  # decision committed, frame never reached the FIFO
            write(self, data)
        channels.Input.write = killed_before_write
    if os.environ.get('FIXTURE_KILL_AFTER_WRITE'):
        marker, write = os.environ['FIXTURE_KILL_AFTER_WRITE'].encode(), channels.Input.write
        def killed_after_write(self, data):
            write(self, data)
            if marker in data:
                os.kill(os.getpid(), signal.SIGKILL)  # the frame reached the FIFO; its stdin_written never committed
        channels.Input.write = killed_after_write
    if binary := os.environ.get('FIXTURE_STDIO_BINARY'):
        # A new binary's real sealed probe can fail while this scratch host adopts its older CLI child.
        from claude_headless import launch, stdio_probe
        launch.CLI = binary
        stdio_probe.tempfile.tempdir = str(root.parent)
        async def check(cli):
            return await stdio_probe.probe(cli, budget=1)
        proof = {'stdio_probe': check}
    else:
        proof = {'stdio_proof': None if os.environ.get('FIXTURE_PIPES') else {'ok': True}}
    host = Host(root, sock, builder, auth, **proof)
    asyncio.run(host.serve())


if __name__ == '__main__':
    if sys.argv[1] == '--host':
        host_main(Path(sys.argv[2]), Path(sys.argv[3]))
    else:
        cli(Path(sys.argv[2]), stubborn=sys.argv[1] == '--cli-stubborn')
