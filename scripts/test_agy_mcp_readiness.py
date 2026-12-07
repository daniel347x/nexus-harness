"""The native preload deadline precedes session/new success, never permission to write a prompt."""
import asyncio
import json
import os
from pathlib import Path
import signal
import uuid

import pytest

from test_agy_runtime import Harness, PEER, until
from claude_headless import agy_reads, channels
from claude_headless.antigravity import QUICK_SOURCE, mcp_preload_outcome
from claude_headless.host import witness
import oc_agy
import oc_backend


FAILURE = "Failed to preload the session's MCP servers: context deadline exceeded"
DEADLINE_PEER = PEER.replace(
    'import json, os, pathlib, subprocess, sys, uuid',
    'import json, os, pathlib, subprocess, sys, time, uuid',
).replace(
    'answer = {"sessionId": native, "configOptions": options()}',
    '''while not pathlib.Path(os.environ["AGY_TEST_ALLOW_NEW"]).exists():
            time.sleep(.01)
        log = pathlib.Path(os.environ["AGY_TEST_NATIVE_LOG"])
        worker = os.getpid() + 1000000
        log.write_text(
            f"I1205 11:08:52.000000 1 options.go:474] Starting ACP front (pid {os.getpid()}, isJetski=false)\\n"
            f"I1205 11:08:52.100000 2 router.go:1059] front: started worker 1 (pid {worker})\\n"
            f"I1205 11:09:03.990000 2 router.go:947] front: session {native} served by worker 1\\n")
        pathlib.Path(str(log) + "." + str(worker)).write_text(
            "I1205 11:08:53.967869 232 session_handlers.go:547] Preloading 2 MCP servers of the session\\n"
            "W1205 11:09:03.968965 232 session_handlers.go:551] Failed to preload the session's MCP servers: context deadline exceeded\\n")
        answer = {"sessionId": native, "configOptions": options()}''',
).replace(
    'text = params["prompt"][0]["text"]',
    '''pathlib.Path(os.environ["AGY_TEST_PROMPT"]).touch()
        text = params["prompt"][0]["text"]''',
).replace(
    '    elif method == "session/close":\n        answer = {}',
    '''    elif method == "session/close":
        holder = os.environ.get("AGY_TEST_LOCK_HOLDER_RELEASE")
        if holder:
            pid_file = os.environ["AGY_TEST_LOCK_HOLDER_PID"]
            child = subprocess.Popen(
                [sys.executable, "-c",
                 "import pathlib, sys, time; end = time.monotonic() + 10.0; "
                 "p = pathlib.Path(sys.argv[1]); "
                 "\\nwhile not p.exists() and time.monotonic() < end: time.sleep(.02)",
                 holder],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=False, start_new_session=True)
            pathlib.Path(pid_file).write_text(str(child.pid))
        answer = {}''',
)


class DeadlineHarness(Harness):
    def __init__(self, tmp_path, *, transport='pipes'):
        super().__init__(tmp_path)
        self.transport = transport
        self.peer.write_text(DEADLINE_PEER)
        self.allow = tmp_path / 'allow-new'
        self.prompt = tmp_path / 'prompt-written'

    def builder(self, record, binding):
        config = super().builder(record, binding)
        log = Path(record['run_dir']) / 'native-acp.log'
        config['env'].update(
            AGY_TEST_ALLOW_NEW=str(self.allow), AGY_TEST_NATIVE_LOG=str(log),
            AGY_TEST_PROMPT=str(self.prompt))
        config['safe']['native_log_path'] = str(log)
        config['safe']['transport'] = self.transport
        if self.transport == 'channels':
            config['safe'].pop('channels_off_reason', None)
        config['mcp_servers'] = [
            {'type': 'http', 'name': 'workflowy', 'url': 'http://fixture.invalid/mcp'},
            {'name': 'context', 'command': '/fixture/context', 'args': [], 'env': []}]
        return config

    async def start(self):
        await super().start()
        await until(lambda: self.host.server is not None and self.host.server.is_serving())

    async def finish(self):
        for session in self.host.antigravity.sessions.values():
            if session.process is not None and session.process.returncode is None:
                if isinstance(session.process, channels.Process):
                    # Teardown-only disposal when a fail-first run times out before close finishes.
                    try:
                        session.process.terminate()
                    except ProcessLookupError:
                        pass
                    await asyncio.wait_for(session.process.wait(), 5)
                    if session.tasks:
                        session.tasks[0].cancel()
                        await asyncio.gather(*session.tasks, return_exceptions=True)
                    session.process.close_readers()
                    session.process.stdin.close()
        await super().finish()


@pytest.mark.parametrize('transport', ['pipes', 'channels'])
def test_preload_deadline_never_writes_first_prompt(tmp_path, transport):
    """The exact real warning is flushed before session/new replies, with a queued exact input."""
    async def run():
        harness = DeadlineHarness(tmp_path, transport=transport)
        await harness.start()
        try:
            facts = dict(
                host_uuid=str(uuid.uuid4()), model='gemini-4-neon', effort='xhigh',
                system_prompt='complete fixture append', doctrine_source=str(QUICK_SOURCE),
                agent='quick-neon-xhigh', program='[ap:PROG]', socket='[ap:SOCKET]',
                parent=None, labels={'kind': 'seat', 'quick': True})
            record = await harness.client.acall('antigravity', operation='launch', **facts)
            session = harness.host.antigravity.sessions[record['host_uuid']]
            mid = str(uuid.uuid4())
            await harness.client.acall(
                'antigravity', operation='send', execution_id=record['execution_id'],
                generation=1, message_uuid=mid, original='exact fixture input',
                submitted='exact fixture input')
            harness.allow.touch()
            await asyncio.wait_for(session.ready.wait(), timeout=5)
            await asyncio.wait_for(session.prompt_tasks[mid], timeout=5)
            receipt = harness.host.store.agy_get('receipt', record['host_uuid'], mid)
            assert session.record['transport'] == transport
            assert session.on_channels is (transport == 'channels')
            assert session.process.returncode is not None
            assert session.tasks and session.tasks[0].done()
            assert not receipt['written'], 'A logged preload failure still wrote the first prompt'
            assert receipt['status'] == 'never written'
            assert receipt['admitted'] is False and receipt['possible_write'] is False
            assert receipt['start_failure']['code'] == 'mcp_preload_failed'
            assert not harness.prompt.exists()
            assert session.record['start_failure']['closed'] is True
            assert session.record['owner'] == 'gone'
            assert session.record['state'] == 'setup failed'
            evidence = session.record['owner_evidence']
            assert evidence['process_checked'] is True
            assert evidence['process_absent'] is True
            assert evidence['lock_held'] is False
            assert witness(session.record['pid']) != session.record['process_witness']
            assert not oc_agy.socket_occupied(session.record)
            assert not any(c['method'] == 'session/prompt' for c in
                           harness.host.store.agy_records('control', record['host_uuid']))
        finally:
            harness.allow.touch()
            await harness.finish()
    asyncio.run(run())


def test_preload_deadline_keeps_closed_false_when_owner_lock_still_held(tmp_path):
    """If a descendant still holds owner.lock after frontend exit, never fake closed=True."""
    async def run():
        release = tmp_path / 'release-lock-holder'
        pid_file = tmp_path / 'lock-holder.pid'
        harness = DeadlineHarness(tmp_path, transport='channels')
        orig_builder = harness.builder

        def builder(record, binding):
            config = orig_builder(record, binding)
            config['env'].update(
                AGY_TEST_LOCK_HOLDER_RELEASE=str(release),
                AGY_TEST_LOCK_HOLDER_PID=str(pid_file))
            return config

        harness.builder = builder
        harness.host.antigravity.builder = builder
        await harness.start()
        try:
            facts = dict(
                host_uuid=str(uuid.uuid4()), model='gemini-4-neon', effort='xhigh',
                system_prompt='complete fixture append', doctrine_source=str(QUICK_SOURCE),
                agent='quick-neon-xhigh', program='[ap:PROG]', socket='[ap:SOCKET]',
                parent=None, labels={'kind': 'seat', 'quick': True})
            record = await harness.client.acall('antigravity', operation='launch', **facts)
            session = harness.host.antigravity.sessions[record['host_uuid']]
            harness.allow.touch()
            await asyncio.wait_for(session.ready.wait(), timeout=5)
            assert session.record['transport'] == 'channels'
            assert session.record['owner'] == 'gone'
            assert session.record['state'] == 'setup failed'
            evidence = session.record['owner_evidence']
            assert evidence['process_checked'] is True
            assert evidence['process_absent'] is True
            assert evidence['lock_held'] is True
            assert session.record['start_failure']['closed'] is False
            assert oc_agy.socket_occupied(session.record) is True
            # Part 1 R2 ([ap:NQ6Z23] §5.7): until the failed start's card is published a read answers card_stale,
            # which wait_ready polls through; once it is, the interrupted failed start stops the poll with no sleep.
            await until(lambda: not agy_reads.card_owed(harness.host.store.db, record['host_uuid']))
            sleeps = []
            with pytest.raises(oc_backend.SeatError) as caught:
                await asyncio.to_thread(
                    oc_agy.wait_ready, harness.client, record['execution_id'],
                    sleep=lambda _: sleeps.append(1))
            assert not isinstance(caught.value, oc_agy.McpPreloadFailed)
            assert sleeps == []
        finally:
            harness.allow.touch()
            release.touch()
            if pid_file.exists():
                holder_pid = int(pid_file.read_text().strip())
                try:
                    await until(lambda: witness(holder_pid) is None)
                except TimeoutError:
                    try:
                        os.kill(holder_pid, signal.SIGTERM)
                    except ProcessLookupError:
                        pass
            await harness.finish()
    asyncio.run(run())


@pytest.mark.parametrize('change', ['none', 'front PID', 'native session', 'worker PID', 'missing log', 'healthy'])
def test_preload_log_is_private_and_session_bound(tmp_path, change):
    native = str(uuid.uuid4())
    log = tmp_path / 'native-acp.log'
    record = {'pid': 123, 'native_session_id': native, 'run_dir': str(tmp_path),
              'launch': {'native_log_path': str(log)}}
    log.write_text(
        f"I1205 11:08:52.000000 1 options.go:474] Starting ACP front (pid {124 if change == 'front PID' else 123}, isJetski=false)\n"
        "I1205 11:08:52.100000 2 router.go:1059] front: started worker 1 (pid 456)\n"
        f"I1205 11:09:03.990000 2 router.go:947] front: session {'another native id' if change == 'native session' else native} served by worker 1\n")
    worker = Path(str(log) + ('.457' if change == 'worker PID' else '.456'))
    worker.write_text(
        'I1205 11:08:53.967869 232 session_handlers.go:547] Preloading 2 MCP servers of the session\n'
        + ('' if change == 'healthy' else 'W1205 11:09:03.968965 232 session_handlers.go:551] ' + FAILURE + '\n'))
    if change == 'missing log':
        record['launch'] = {}
    outcome = mcp_preload_outcome(record)
    assert (outcome['state'] == 'failed') is (change == 'none')
    assert outcome['catalog_verified'] is False
    if change == 'none':
        assert outcome['front_pid'] == 123 and outcome['worker_pid'] == 456
        assert outcome['native_session_id'] == native and outcome['failure_offset'] > 0
    if change == 'healthy':
        assert outcome['state'] == 'no failure observed'
