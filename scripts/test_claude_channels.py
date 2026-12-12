"""Protocol-1 channels on real scratch OS processes. All budgets/signals here are fixture-only."""
import asyncio
import base64
from contextlib import asynccontextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
import uuid

import pytest

from claude_headless import channels
from claude_headless.client import Client
from claude_headless.host import Host, INITIALIZE_HOOKS, NativeSession, owner_lock, witness
from claude_headless.observations import _stdout_drained
from claude_headless.store import private_dir, private_file
from test_claude_headless_host import auth, until

HERE = Path(__file__).resolve()


def builder(run_dir, **kwargs):
    for name in ('settings.json', 'mcp.json', 'prompt.md'):
        private_file(run_dir / name, b'fixture')
    return {'argv': [sys.executable, '-u', str(HERE), '--cli', str(run_dir)],
            'env': dict(os.environ), 'safe': {'fixture': True}}


def line(frame):
    return (json.dumps(frame, ensure_ascii=False) + '\n').encode()


def seen(session):
    path = Path(session.record['run_dir']) / 'seen.jsonl'
    # This fixture file can be read while its child is appending a large frame.
    # Ignore only the unfinished tail, not malformed data on a complete line.
    complete = path.read_bytes().rpartition(b'\n')[0] if path.exists() else b''
    return [json.loads(value) for value in complete.splitlines()]


def events(session, kind=None):
    return [dict(row) for row in session.store.db.execute('SELECT * FROM events WHERE sid=? ORDER BY seq',
            (session.sid,)) if kind is None or row['kind'] == kind]


async def launch(host, cwd):
    row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(cwd), model='haiku', effort='low',
                            system_prompt='fixture')
    session = host.sessions[row['native_uuid']]
    await until(lambda: row.get('state') == 'ready' and not row.get('setting_control_pending')
                and not row.get('pending_control_requests') and not session.writer_busy)
    return session


@asynccontextmanager
async def running(tmp_path, proof=True):
    host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth,
                stdio_proof={'ok': True} if proof else None)
    serving = asyncio.create_task(host.serve())
    await until(lambda: host.socket_path.exists())
    try:
        yield host, await launch(host, tmp_path)
    finally:
        host.supervisor_task.cancel()
        await asyncio.gather(host.supervisor_task, return_exceptions=True)
        for task in host.supervisor.actions.values():
            task.cancel()
        for session in list(host.sessions.values()):
            # Exact, owned fixture PID only. Not a host departure or production policy.
            if session.process.returncode is None:
                os.kill(session.process.pid, signal.SIGCONT)
                session.process.terminate()
            if session.on_channels and session.infrastructure_error:
                # Tests which leave a short file or storage failure need no parser cleanup.
                for task in session.tasks:
                    task.cancel()
            else:
                await until(lambda: session.record.get('owner') == 'gone')
            await asyncio.gather(*session.tasks, return_exceptions=True)
            for task in session.control_tasks:
                task.cancel()
            await asyncio.gather(*session.control_tasks, return_exceptions=True)
            if session.on_channels:
                for reader in (session.process.stdout, session.process.stderr):
                    if reader.fd is not None:
                        os.close(reader.fd)
                        reader.fd = None
                session.process.stdin.close()
                await until(lambda: session.process.returncode is not None)
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        host.store.db.close()
        os.close(host.host_lock)


async def emit(session, data, *, reply=True, stderr=False):
    rid = session.control('fixture_emit', {'data': base64.b64encode(data).decode(),
                                         'reply': reply, 'stderr': stderr})['request_id']
    if reply:
        await until(lambda: (session.store.get('controls', session.sid, rid) or {}).get('status') == 'success')
    else:
        await until(lambda: any(frame.get('request_id') == rid for frame in seen(session)))
    return rid


def test_inert_default_and_channel_end_to_end_close(tmp_path):
    async def scenario():
        async with running(tmp_path) as (host, session):
            assert session.record['channels'] == 1 and not hasattr(session.process, '_transport')
            run = Path(session.record['run_dir'])
            assert (run / 'stdin.fifo').stat().st_mode & 0o777 == 0o600
            for fd, name in enumerate(('stdin.fifo', 'stdout.bin', 'stderr.bin')):
                actual, expected = os.stat(f'/proc/{session.process.pid}/fd/{fd}'), (run / name).stat()
                assert (actual.st_dev, actual.st_ino) == (expected.st_dev, expected.st_ino)
                if fd:
                    flags = int(next(value.split()[1] for value in Path(
                        f'/proc/{session.process.pid}/fdinfo/{fd}').read_text().splitlines()
                        if value.startswith('flags:')), 8)
                    assert flags & os.O_APPEND
                    assert expected.st_mode & 0o777 == 0o600
            assert INITIALIZE_HOOKS['PreToolUse'][0]['timeout'] == 3600
            mid = str(uuid.uuid4())
            await session.send(mid, 'hello 雪', 'original')
            await until(lambda: host.store.get('receipts', session.sid, mid).get('completed'))
            receipt = host.store.get('receipts', session.sid, mid)
            assert receipt['written'] and receipt['acknowledged'] and receipt['original'] == 'original'
            assert len([frame for frame in seen(session) if frame.get('uuid') == mid]) == 1
            assert _stdout_drained(session) and session.stdout_at_boundary
            before = (run / 'stdout.bin').read_bytes()
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == len(before)
            session.close_input()
            await until(lambda: session.record.get('owner') == 'gone')
            controls = [frame for frame in seen(session) if frame.get('request', {}).get('subtype') == 'end_session']
            assert len(controls) == 1
            # The terminal control leaves the journal at generation exit; the written frame is its durable proof.
            # The latch returns that same journaled ID, never a second control.
            assert (session.process.end_input() is session.process.end_input()
                    and session.process.end_request['request_id'] == controls[0]['request_id'])
            assert session.record['exit_code'] == 0 and not session.record.get('exit_code_unknown')
            host.stdio_proof = None
            pipe = await launch(host, tmp_path)
            assert not pipe.record.get('channels') and isinstance(pipe.process, asyncio.subprocess.Process)
    asyncio.run(scenario())


def test_setup_failure_before_spawn_falls_back_without_changing_launch(tmp_path, monkeypatch):
    def no_fifo(*args, **kwargs):
        raise PermissionError('fixture FIFO unavailable')
    monkeypatch.setattr(channels.os, 'mkfifo', no_fifo)
    async def scenario():
        async with running(tmp_path) as (host, session):
            assert not session.record.get('channels')
            assert 'setup failed' in session.record['channels_off_reason']
            assert session.record['launch'] == {'fixture': True}
            mid = str(uuid.uuid4())
            await session.send(mid, 'fallback', 'fallback')
            await until(lambda: host.store.get('receipts', session.sid, mid).get('completed'))
    asyncio.run(scenario())


def test_partial_utf8_checkpoint_fsync_and_stderr_extents(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, session):
            stream = session.process.stdout
            start = channels.stream_end(host.store, session.sid, 1, 'stdout')
            raw = line({'type': 'future', 'value': '雪'})
            cut = raw.index('雪'.encode()) + 1
            await emit(session, raw[:cut], reply=False)
            await until(lambda: stream.offset == start + cut)
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == start
            assert not session.record.get('protocol_attention')
            trace, order = [], []
            real_fsync = os.fsync
            def fsync(fd):
                if fd == stream.fd:
                    order.append(len(trace))
                return real_fsync(fd)
            monkeypatch.setattr(channels.os, 'fsync', fsync)
            host.store.db.set_trace_callback(trace.append)
            await emit(session, raw[cut:], reply=False)
            await until(lambda: channels.stream_end(host.store, session.sid, 1, 'stdout') == start + len(raw))
            host.store.db.set_trace_callback(None)
            indexed = [row for row in events(session, 'unknown_frame') if row['offset'] == start]
            assert len(indexed) == 1 and indexed[0]['length'] == len(raw)
            assert session.store.path(session.sid, 1, 'stdout').read_bytes()[start:] == raw
            assert order
            # Input-intent commits precede the output read in this trace; select the READ's writes/commit.
            first_output = next(i for i, sql in enumerate(trace) if 'INSERT INTO events(' in sql and
                                "'unknown_frame'" in sql)
            assert order[0] <= first_output
            assert next(i for i in range(first_output, len(trace)) if trace[i] == 'COMMIT') > first_output
            assert not events(session, 'malformed_frame')
            err = b'error\x00\xff\r\n' * 15000
            await emit(session, err, stderr=True)
            await until(lambda: channels.stream_end(host.store, session.sid, 1, 'stderr') == len(err))
            assert host.store.path(session.sid, 1, 'stderr').read_bytes() == err
            assert sum(row['length'] for row in events(session, 'stderr_bytes')) == len(err)
    asyncio.run(scenario())


def test_over_64_mib_frame_is_retained_not_parsed_or_duplicated(tmp_path):
    async def scenario():
        async with running(tmp_path) as (host, session):
            start = channels.stream_end(host.store, session.sid, 1, 'stdout')
            rid = session.control('fixture_oversize')['request_id']
            await until(lambda: (host.store.get('controls', session.sid, rid) or {}).get('status') == 'success')
            row, = events(session, 'unsupported_frame')
            size = len(b'{"type":"future","value":"') + 65 * 1024 * 1024 + len(b'"}\n')
            assert (row['offset'], row['length']) == (start, size)
            path = host.store.path(session.sid, 1, 'stdout')
            with path.open('rb') as raw:
                raw.seek(start)
                prefix = b'{"type":"future","value":"'
                assert raw.read(len(prefix)) == prefix
                for _ in range(65):
                    assert raw.read(1024 * 1024) == b'x' * 1024 * 1024
                assert raw.read(3) == b'"}\n'
            assert session.record['protocol_attention'] and session.stdout_at_boundary
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == path.stat().st_size
    asyncio.run(scenario())


def test_failed_read_rolls_back_decisions_stops_and_replays_from_checkpoint(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, session):
            before = channels.stream_end(host.store, session.sid, 1, 'stdout')
            original = session.frame
            failed = [False]
            def fail_after_decision(data, *args, **kwargs):
                original(data, *args, **kwargs)
                if b'permission-cut' in (data or b'') and not failed[0]:
                    failed[0] = True
                    raise sqlite3.OperationalError('fixture commit cut')
            monkeypatch.setattr(session, 'frame', fail_after_decision)
            raw = line({'type': 'control_request', 'request_id': 'permission-cut', 'request': {
                'subtype': 'can_use_tool', 'tool_name': 'inert', 'input': {'snow': '雪'}}})
            await emit(session, raw, reply=False)
            await until(lambda: bool(session.infrastructure_error) and not session.writer_busy)
            assert session.process.paused and channels.stream_end(host.store, session.sid, 1, 'stdout') == before
            assert session._permission_decision('permission-cut') is None  # the rolled-back read left no decision
            assert session.lost_bytes == {'stdout': 0, 'stderr': 0} and not session.stdout_broken
            assert not [frame for frame in seen(session) if frame.get('type') == 'control_response']
            monkeypatch.setattr(session, 'frame', original)
            gap = session.clear_infrastructure_error('fixture store works again')
            assert session.process.stdout.offset == before
            await until(lambda: any(frame.get('type') == 'control_response' for frame in seen(session)))
            responses = [frame for frame in seen(session) if frame.get('type') == 'control_response']
            assert len(responses) == 1 and responses[0]['response']['request_id'] == 'permission-cut'
            assert responses[0]['response']['response']['updatedInput'] == {'snow': '雪'}
            assert len([row for row in events(session, 'native_frame') if row['offset'] == before]) == 1
            assert not [row for row in gap['raw_gaps'] if row['stream'] in ('stdout', 'stderr')]
            assert not events(session, 'raw_resync_fragment')
            assert not [row for row in events(session, 'raw_reconciliation_gap')
                        if row['stream'] in ('stdout', 'stderr')]
    asyncio.run(scenario())


def test_short_file_is_attention_never_a_new_parse_origin(tmp_path):
    async def scenario():
        async with running(tmp_path) as (host, session):
            path = host.store.path(session.sid, 1, 'stdout')
            saved = path.read_bytes()
            path.write_bytes(b'')  # fixture damage, not host retention
            await until(lambda: bool(session.infrastructure_error))
            assert session.record['protocol_attention']
            with pytest.raises(channels.ShortFile):
                session.clear_infrastructure_error('cannot clear a truncated checkpoint')
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == len(saved)
            path.write_bytes(saved)
            session.clear_infrastructure_error('fixture repaired original file')
    asyncio.run(scenario())


def test_storage_failure_in_eof_batch_retries_unterminated_tail_before_settling(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, session):
            raw = b'{"type":"future","value":"final partial"}'
            start = channels.stream_end(host.store, session.sid, 1, 'stdout')
            await emit(session, raw, reply=False)
            await until(lambda: session.process.stdout.offset == start + len(raw))
            event, failed = session.event, [False]
            def fail_eof(kind, *args, **kwargs):
                if kind == 'stdout_eof' and not failed[0]:
                    failed[0] = True
                    raise sqlite3.OperationalError('fixture EOF commit cut')
                return event(kind, *args, **kwargs)
            monkeypatch.setattr(session, 'event', fail_eof)
            session.record['close_reason'] = 'manual'  # fixture cleanup is intentionally not crash recovery
            session.process.terminate()
            await until(lambda: bool(session.infrastructure_error))
            assert session.record['owner'] != 'gone' and not session.tasks[1].done()
            assert channels.stream_end(host.store, session.sid, 1, 'stdout') == start
            assert not [row for row in events(session, 'unknown_frame') if row['offset'] == start]
            monkeypatch.setattr(session, 'event', event)
            session.clear_infrastructure_error('EOF storage works again')
            await until(lambda: session.record.get('owner') == 'gone')
            suffix = [row for row in events(session, 'unknown_frame') if row['offset'] == start]
            assert len(suffix) == 1 and suffix[0]['length'] == len(raw)
            assert len(events(session, 'stdout_eof')) == 1
            assert not events(session, 'raw_resync_fragment')
    asyncio.run(scenario())


def test_full_fifo_and_over_capacity_frame_do_not_block_another_session(tmp_path):
    async def scenario():
        async with running(tmp_path) as (host, blocked):
            other = await launch(host, tmp_path)
            transport = blocked.process.stdin.writer.transport
            capacity = fcntl.fcntl(transport.get_extra_info('pipe').fileno(), fcntl.F_GETPIPE_SZ)
            _, high = transport.get_write_buffer_limits()
            pid = blocked.process.pid
            os.kill(pid, signal.SIGSTOP)
            try:
                await until(lambda: Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[0] == 'T')
                rid = str(uuid.uuid4())
                data = line({'type': 'control_request', 'request_id': rid, 'request': {
                    'subtype': 'fixture_echo', 'padding': 'x' * (capacity + high + 1)}})
                blocked.enqueue(data, 'fixture')
                await until(lambda: transport.get_write_buffer_size() > high)
                assert blocked.writer_busy  # drain must remain pending, not just queue the bytes
                mid = str(uuid.uuid4())
                await other.send(mid, 'permissions', 'permissions')
                await until(lambda: host.store.get('receipts', other.sid, mid).get('completed'))
                assert blocked.writer_busy and blocked.process.returncode is None
            finally:
                os.kill(pid, signal.SIGCONT)
            await until(lambda: any(frame.get('request_id') == rid for frame in seen(blocked)))
            await until(lambda: not blocked.writer_busy)
            exact, = [frame for frame in seen(blocked) if frame.get('request_id') == rid]
            assert line(exact) == data and len(data) > capacity
    asyncio.run(scenario())


def test_statvfs_zero_flip_and_automatic_release_only_its_sessions(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, session):
            host.stdio_proof = None
            pipe = await launch(host, tmp_path)
            available, calls = [0], []
            def statvfs(path):
                calls.append(path)
                return SimpleNamespace(f_bavail=available[0], f_frsize=4096)
            monkeypatch.setattr(channels.os, 'statvfs', statvfs)
            host.channel_storage_tick()
            assert calls == [host.root]  # one root check, not one per process
            assert session.infrastructure_error and session.process.paused
            assert not pipe.infrastructure_error and host.disk_full_sessions == {session.sid}
            host.channel_storage_tick()
            assert len(events(session, 'incident')) == 1  # no repeated flip while full
            available[0] = 1  # no threshold above zero
            host.channel_storage_tick()
            assert not session.infrastructure_error and not session.process.paused and not host.disk_full_sessions
            assert session.record['protocol_attention']
            assert session.record['retention_gap']['lost_bytes'] == {'stdout': None, 'stderr': None}
            await until(lambda: len([frame for frame in seen(session)
                if frame.get('request', {}).get('subtype') == 'initialize']) == 2)
            readback = [frame for frame in seen(session)
                        if frame.get('request', {}).get('subtype') == 'initialize'][-1]
            assert 'hooks' not in readback['request']
            assert not events(session, 'recovery_continue')
    asyncio.run(scenario())


@pytest.mark.parametrize('sig,queued', [(signal.SIGTERM, False), (signal.SIGKILL, False), (signal.SIGTERM, True)],
                         ids=['term', 'kill', 'term-queued'])
def test_real_host_departure_leaves_child_alive(tmp_path, sig, queued):
    root, sock = tmp_path / 'state', tmp_path / 'host.sock'
    # These are real separate interpreters using Host.launch and Host.serve, not in-process host recreation.
    with (tmp_path / 'host.log').open('wb') as log:
        host = subprocess.Popen([sys.executable, str(HERE), '--host', str(root), str(sock)], stdout=log, stderr=log)
    child_pid, proof = None, None
    try:
        deadline = time.monotonic() + 15
        while not sock.exists():
            assert host.poll() is None, (tmp_path / 'host.log').read_text()
            assert time.monotonic() < deadline
            time.sleep(.01)
        client = Client(sock)
        row = client.call('launch', native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model='haiku',
                          effort='low', system_prompt='fixture')
        eid = row['execution_id']
        child_pid, proof = row['pid'], row['process_witness']
        while True:
            row = client.call('state', execution_id=eid)
            if row.get('state') == 'ready' and not row.get('setting_control_pending'):
                break
            assert time.monotonic() < deadline
            time.sleep(.01)
        run = Path(row['run_dir'])
        text = None
        if queued:
            os.kill(child_pid, signal.SIGSTOP)
            text = 'x' * (3 * channels.FIFO_BYTES)
            client.call('send', execution_id=eid, generation=1, mid=str(uuid.uuid4()), submitted=text, original=text)
            # A separate exact-PID fixture thaw lets the production SIGTERM drain finish a >capacity frame.
            import threading
            thaw = threading.Thread(target=lambda: (time.sleep(.3), os.kill(child_pid, signal.SIGCONT)))
            thaw.start()
        host.send_signal(sig)
        assert host.wait(timeout=10) == (0 if sig == signal.SIGTERM else -signal.SIGKILL)
        if queued:
            thaw.join(timeout=2)
        assert witness(child_pid) == proof  # E1: neither asyncio teardown nor host departure killed it
        frames = [json.loads(value) for value in (run / 'seen.jsonl').read_bytes().splitlines()]
        assert not any(frame.get('request', {}).get('subtype') == 'end_session' for frame in frames)
        if queued:
            users = [frame for frame in frames if frame.get('type') == 'user']
            assert len(users) == 1 and users[0]['message']['content'] == text
        before = (run / 'stdout.bin').stat().st_size

        async def unrelated_attach():
            # This interpreter is not the CLI's parent. Attach checks live fds and pidfd gives ECHILD.
            process = channels.attach(child_pid, run_dir=run, proof=proof)
            process.start()
            await process.connect()
            process.stdin.write(line({'type': 'control_request', 'request_id': 'after-host',
                                      'request': {'subtype': 'get_settings'}}))
            await process.stdin.drain()
            await until(lambda: (run / 'stdout.bin').stat().st_size > before)
            process.stdin.write(line({'type': 'control_request', 'request_id': 'cleanup',
                                      'request': {'subtype': 'end_session'}}))
            await process.stdin.drain()
            await until(lambda: process.returncode is not None)
            assert not process.returncode and process.exit_code_unknown
            process.stdin.close()
            try:
                await process.stdin.wait_closed()
            except BrokenPipeError:
                pass
            for reader in (process.stdout, process.stderr):
                os.close(reader.fd)
        asyncio.run(unrelated_attach())
        child_pid = None
    finally:
        if host.poll() is None:
            host.kill()  # exact owned scratch PID
            host.wait(timeout=5)
        if child_pid and witness(child_pid) == proof:
            os.kill(child_pid, signal.SIGCONT)
            os.kill(child_pid, signal.SIGKILL)


def test_unknown_exit_is_null_in_records_and_drains_with_no_owned_lock(tmp_path):
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
        sid = str(uuid.uuid4())
        run = private_dir(host.root / sid / 'g000001')
        (run / 'stdout.bin').write_bytes(line({'type': 'future', 'value': 'kept'}))
        (run / 'stderr.bin').write_bytes(b'late diagnostic')
        process = channels.attach(999999999, run_dir=run, proof=None)
        record = {'native_uuid': sid, 'execution_id': 'cc-' + sid, 'generation': 1,
                  'state': 'ready', 'owner': 'host', 'role': 'worker', 'channels': 1,
                  'initialized': True, 'close_reason': 'manual'}
        host.store.put('sessions', sid, record)
        session = NativeSession(host, record, process, None)
        host.sessions[sid] = session
        session.start()
        try:
            await asyncio.wait_for(asyncio.gather(*session.tasks), 5)
            assert record['exit_code'] is None and record['exit_code_unknown'] is True
            assert record['owner'] == 'gone' and sid not in host.sessions
            row, = events(session, 'process_exit')
            assert json.loads(row['detail'])['exit_code_unknown'] is True
            assert json.loads(row['detail'])['exit_code'] is None
            assert len(events(session, 'unknown_frame')) == 1
            assert channels.stream_end(host.store, sid, 1, 'stderr') == len(b'late diagnostic')
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_reader_waits_for_bytes_and_true_exit_without_idle_wakes(tmp_path):
    async def scenario():
        path = tmp_path / 'raw.bin'
        path.write_bytes(b'')
        process = SimpleNamespace(paused=False, returncode=None)
        reader = channels.Reader(process, path, 0)
        try:
            reading = asyncio.create_task(reader.read(65536))
            await asyncio.sleep(0)
            reader.tick()
            await asyncio.sleep(0)
            assert not reading.done() and not reader.wake.is_set()
            path.write_bytes(b'partial')
            reader.tick()
            assert await asyncio.wait_for(reading, 1) == b'partial'
            reading = asyncio.create_task(reader.read(65536))
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert not reading.done()
            process.returncode = 0
            reader.tick()
            assert await asyncio.wait_for(reading, 1) == b''
        finally:
            os.close(reader.fd)
    asyncio.run(scenario())


def test_pipe_drained_without_transport_keeps_its_journaled_eof_proof():
    process = SimpleNamespace(_transport=SimpleNamespace(get_pipe_transport=lambda fd: None),
                              stdout=SimpleNamespace(at_eof=lambda: True))
    assert not _stdout_drained(SimpleNamespace(process=process, record={}))
    assert _stdout_drained(SimpleNamespace(process=process, record={'stdout_eof': True}))


def test_pidfd_reaps_a_fast_own_child_and_terminate_needs_a_real_witness(tmp_path, monkeypatch):
    async def scenario():
        lock = owner_lock(tmp_path / 'owner.lock')
        process = channels.spawn([sys.executable, '-c', 'raise SystemExit(7)'],
            run_dir=tmp_path, cwd=str(tmp_path), env=dict(os.environ), lock_fd=lock)
        try:
            await asyncio.sleep(.1)  # the child can already be a zombie when pidfd observation starts
            process.start()
            assert await asyncio.wait_for(process.wait(), 2) == 7
            assert not process.exit_code_unknown and process.popen.returncode == 7
            with pytest.raises(ChildProcessError):
                os.waitpid(process.pid, os.WNOHANG)
            process.proof, process.returncode = None, None
            monkeypatch.setattr(channels.os, 'kill', lambda *args: pytest.fail('no witness is not a signal proof'))
            process.terminate()
            process.returncode = 7
        finally:
            process.close_readers()
            os.close(lock)
    asyncio.run(scenario())


def test_shutdown_bounds_and_names_a_stuck_writer_without_native_action(tmp_path, monkeypatch):
    import claude_headless.host as module
    class Exited(BaseException):
        pass
    def exit_(code):
        assert code == 0
        raise Exited()
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
        notes = []
        host.sessions['stuck'] = SimpleNamespace(writer_busy=True, writes=asyncio.Queue(),
            process=SimpleNamespace(returncode=None, stdin=None), event=lambda *args: notes.append(args))
        monkeypatch.setattr(module, 'HOST_DRAIN_SECONDS', .01)
        monkeypatch.setattr(module.os, '_exit', exit_)
        try:
            with pytest.raises(Exited):
                await host.drain_and_exit()
            assert notes[0][0] == 'host_write_drain_cut' and notes[0][1]['writer_busy']
            host.stopping = True
            with pytest.raises(RuntimeError, match='stopping'):
                await host.dispatch({'method': 'launch', 'params': {}})
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_shutdown_waits_for_transport_empty_not_only_drain_low_watermark(tmp_path, monkeypatch):
    import claude_headless.host as module
    class Exited(BaseException):
        pass
    async def scenario():
        host = Host(tmp_path / 'state', tmp_path / 'host.sock', builder, auth)
        sizes = iter([10, 5, 0])
        checked = []
        def buffered():
            size = next(sizes)
            checked.append(size)
            return size
        async def below_low_water():
            pass  # exactly what StreamWriter.drain can do with bytes still buffered
        def exit_(code):
            assert checked == [10, 5, 0] and code == 0
            raise Exited()
        host.sessions['buffered'] = SimpleNamespace(writer_busy=False, writes=asyncio.Queue(),
            process=SimpleNamespace(returncode=None, stdin=SimpleNamespace(
                transport=SimpleNamespace(get_write_buffer_size=buffered), drain=below_low_water)))
        monkeypatch.setattr(module.os, '_exit', exit_)
        try:
            with pytest.raises(Exited):
                await host.drain_and_exit()
        finally:
            host.store.db.close()
            os.close(host.host_lock)
    asyncio.run(scenario())


def test_forty_idle_processes_have_one_tick_no_reader_wakes_and_bounded_permission_cost(tmp_path, monkeypatch):
    async def scenario():
        async with running(tmp_path) as (host, first):
            sessions = [first]
            for _ in range(39):
                row = await host.launch(native_uuid=str(uuid.uuid4()), cwd=str(tmp_path), model='haiku',
                                        effort='low', system_prompt='fixture')
                sessions.append(host.sessions[row['native_uuid']])
            await until(lambda: all(s.record.get('state') == 'ready' and not s.record.get('pending_control_requests')
                        and not s.record.get('setting_control_pending') for s in sessions))
            wakes, costs = [], []
            original_tick = channels.Reader.tick
            def timed(reader):
                before = time.perf_counter()
                original_tick(reader)
                costs.append(time.perf_counter() - before)
            monkeypatch.setattr(channels.Reader, 'tick', timed)
            exit_tasks = {session.tasks[3] for session in sessions}
            exit_polls = []
            sleep = asyncio.sleep
            async def observed_sleep(delay, *args, **kwargs):
                if asyncio.current_task() in exit_tasks:
                    exit_polls.append(delay)
                return await sleep(delay, *args, **kwargs)
            monkeypatch.setattr(asyncio, 'sleep', observed_sleep)
            for session in sessions:
                for reader in (session.process.stdout, session.process.stderr):
                    original = reader.wake.set
                    def set_(original=original):
                        wakes.append(1)
                        original()
                    monkeypatch.setattr(reader.wake, 'set', set_)
            await asyncio.sleep(.35)  # six/seven real shared idle scans, zero per-reader wakes
            assert len(costs) >= 80 * 5 and wakes == [] and exit_polls == []
            scan_ms = sum(costs) / (len(costs) / 80) * 1000
            lag = []
            async def measure_lag():
                for _ in range(20):
                    start = time.monotonic()
                    await asyncio.sleep(.01)
                    lag.append(max(0, time.monotonic() - start - .01))
            measuring = asyncio.create_task(measure_lag())
            for _ in range(5):
                mid = str(uuid.uuid4())
                await first.send(mid, 'permissions', 'permissions')
                await until(lambda: host.store.get('receipts', first.sid, mid).get('completed'))
            await measuring
            frames = [json.loads(value) for value in host.store.path(first.sid, 1, 'stdout').read_bytes().splitlines()]
            latencies = [frame['milliseconds'] for frame in frames if frame.get('type') == 'fixture_latency']
            assert len(latencies) == 5
            # Scheduling/storage jitter is measured separately; the only imposed delay is one 50 ms tick.
            assert max(latencies) < (channels.TAIL_SECONDS + max(lag) + .05) * 1000
            print('CHANNEL_METRICS ' + json.dumps({'processes': 40, 'idle_reader_wakes': 0,
                'idle_exit_polls': 0, 'mean_scan_ms': scan_ms, 'permission_ms': latencies,
                'loop_lag_ms_max': max(lag) * 1000}))
    asyncio.run(scenario())


def cli(run):
    """Inert CLI with real FIFO/file stdio, exact input witness and end_session. No login/model/MCP."""
    permission = None
    def output(frame):
        sys.stdout.buffer.write(line(frame))
        sys.stdout.buffer.flush()
    def reply(event, body=None):
        output({'type': 'control_response', 'response': {'subtype': 'success',
                'request_id': event['request_id'], 'response': body or {}}})
    def result(mid):
        output({'type': 'result', 'uuid': str(uuid.uuid4()), 'subtype': 'success', 'is_error': False,
                'terminal_reason': 'completed', 'user_message_uuid': mid, 'user_message_uuids': [mid],
                'result_index': 0, 'result': 'done'})
        output({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
    for raw in sys.stdin.buffer:
        frame = json.loads(raw)
        with (run / 'seen.jsonl').open('ab', buffering=0) as log:
            log.write(raw)
        if frame['type'] == 'control_request':
            request = frame['request']
            subtype = request['subtype']
            if subtype == 'initialize':
                reply(frame, {'account': {'subscriptionType': 'Claude Max'}, 'session_state': 'idle'})
                output({'type': 'system', 'subtype': 'session_state_changed', 'state': 'idle'})
            elif subtype == 'get_settings':
                reply(frame, {'applied': {'model': 'claude-haiku-5-5', 'effort': 'low'},
                              'effective': {'effortLevel': 'low'}})
            elif subtype == 'end_session':
                reply(frame)
                return
            elif subtype == 'fixture_emit':
                data = base64.b64decode(request['data'])
                fd = 2 if request.get('stderr') else 1
                while data:
                    data = data[os.write(fd, data):]
                if request.get('reply', True):
                    reply(frame)
            elif subtype == 'fixture_oversize':
                os.write(1, b'{"type":"future","value":"')
                for _ in range(65):
                    os.write(1, b'x' * 1024 * 1024)
                os.write(1, b'"}\n')
                reply(frame)
            else:
                reply(frame)
        elif frame['type'] == 'control_response':
            if permission:
                mid, start = permission
                output({'type': 'fixture_latency', 'milliseconds': (time.monotonic() - start) * 1000})
                result(mid)
                permission = None
        elif frame['type'] == 'user':
            mid = frame['uuid']
            output({'type': 'user', 'uuid': mid, 'isReplay': True, 'message': frame['message']})
            if frame['message']['content'] == 'permissions':
                permission = mid, time.monotonic()
                output({'type': 'control_request', 'request_id': str(uuid.uuid4()), 'request': {
                    'subtype': 'can_use_tool', 'tool_name': 'inert', 'input': {}}})
            else:
                result(mid)


if __name__ == '__main__':
    if sys.argv[1] == '--cli':
        cli(Path(sys.argv[2]))
    elif sys.argv[1] == '--host':
        host = Host(Path(sys.argv[2]), Path(sys.argv[3]), builder, auth, stdio_proof={'ok': True})
        asyncio.run(host.serve())
