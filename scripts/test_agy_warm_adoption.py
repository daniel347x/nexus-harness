"""Same live ACP frontend across disposable observer gaps; no real native runtime."""
import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import uuid

import pytest

from claude_headless import channels
from claude_headless.antigravity import Native
from claude_headless.host import Host, witness
from claude_headless.client import Client
from test_agy_runtime import Harness, PEER, observe_then_read, publish_cards, settled_state, until
from test_agy_delivery import post
from test_agy_context import model_row, source_at


class WarmHarness(Harness):
    def __init__(self, tmp_path, *, redirect_output=False, output_fault=None):
        super().__init__(tmp_path)
        # This peer alone exits on an explicit fixture disposal request. Official
        # session/close closes a conversation, not an O_RDWR ACP frontend.
        peer = PEER.replace('    frame = json.loads(line)', '''
    frame = json.loads(line)
    if frame.get("method") == "fixture/exit":
        break
''').replace('        text = params["prompt"][0]["text"]', '''
        text = params["prompt"][0]["text"]
        gate = pathlib.Path(os.environ["AGY_TEST_GATE"])
        gate.with_suffix(".waiting").write_text("The peer is waiting.")
        import time
        while not gate.exists():
            time.sleep(.01)
''')
        if redirect_output:
            # Real agy preserves ACP output on duplicate descriptors, then sends
            # fd 1 and fd 2 to its frontend log. Never assume alias numbers.
            peer = peer.replace('native = str(uuid.uuid4())', '''
import fcntl
acp_out = fcntl.fcntl(1, fcntl.F_DUPFD_CLOEXEC, 30)
acp_err = fcntl.fcntl(2, fcntl.F_DUPFD_CLOEXEC, 40)
log = os.open(pathlib.Path(__file__).with_suffix(".log"), os.O_WRONLY | os.O_CREAT, 0o600)
os.dup2(log, 1)
os.dup2(log, 2)
os.close(log)
sys.stdout = os.fdopen(acp_out, "w", buffering=1)
sys.stderr = os.fdopen(acp_err, "w", buffering=1)
native = str(uuid.uuid4())
''')
            # Applied only after setup has really answered over the saved ACP
            # channel, so failures test adoption rather than a dead bootstrap.
            peer = peer.replace('        gate = pathlib.Path(os.environ["AGY_TEST_GATE"])', '''
        fault = os.environ.get("AGY_TEST_OUTPUT_FAULT")
        if fault == "duplicate":
            extra_output = os.dup(acp_out)
        elif fault == "missing":
            os.close(acp_err)
        elif fault == "flags":
            fcntl.fcntl(acp_err, fcntl.F_SETFL, fcntl.fcntl(acp_err, fcntl.F_GETFL) & ~os.O_APPEND)
        gate = pathlib.Path(os.environ["AGY_TEST_GATE"])''')
        self.output_fault = output_fault
        self.peer.write_text(peer)

    def builder(self, record, binding):
        config = super().builder(record, binding)
        config['safe']['transport'] = 'channels'
        config['env']['AGY_TEST_GATE'] = str(self.tmp_path / 'continue')
        if self.output_fault:
            config['env']['AGY_TEST_OUTPUT_FAULT'] = self.output_fault
        return config

    async def start(self):
        await super().start()
        # A departed observer leaves a stale socket path until its successor
        # binds; existence alone is not readiness in this fixture.
        await until(lambda: self.host.server is not None and self.host.server.is_serving())

    async def depart(self):
        """Close only the first observer; the native peer and its lock stay live."""
        self.serving.cancel()
        await asyncio.gather(self.serving, return_exceptions=True)
        self.host.store.db.close()
        os.close(self.host.host_lock)

    async def replace(self):
        self.host = Host(self.tmp_path / 'host', self.tmp_path / 'host.sock',
                         launch_builder=lambda **kwargs: None, auth_check=lambda: {},
                         agy_launch_builder=self.builder)
        self.host.antigravity.login_account_reader = lambda: {'identity': 'a' * 16, 'label': 'neon:fixture'}
        await self.start()

    async def finish(self):
        for session in self.host.antigravity.sessions.values():
            if session.process is not None and session.process.returncode is None:
                if not isinstance(session.process, channels.Process):
                    await session.close()
                    continue
                if not session.process.stdin.writer:
                    await session.process.connect()
                session.process.stdin.write(b'{"jsonrpc":"2.0","method":"fixture/exit"}\n')
                await session.process.stdin.drain()
                await asyncio.wait_for(session.process.wait(), 10)
        await self.depart()


def controls(store, sid, method):
    return [row for row in store.agy_records('control', sid) if row.get('method') == method]


@pytest.mark.parametrize('sync_mode', ['inline', 'group'])
def test_redirected_stdio_keeps_the_same_live_acp_owner(tmp_path, monkeypatch, sync_mode):
    """Reproduce the real agy fd relocation, not just an unchanged Python stdio peer."""
    monkeypatch.setenv('CLAUDE_HOST_SYNC', sync_mode)
    async def scenario():
        rig = WarmHarness(tmp_path, redirect_output=True)
        await rig.start()
        _, first = await rig.launch()
        real = first.process
        run = Path(first.record['run_dir'])
        mid = str(uuid.uuid4())
        try:
            assert first.record.get('setup_complete'), first.record
            assert os.stat(f'/proc/{real.pid}/fd/1').st_ino != (run / 'stdout.bin').stat().st_ino
            assert os.stat(f'/proc/{real.pid}/fd/30').st_ino == (run / 'stdout.bin').stat().st_ino
            assert os.stat(f'/proc/{real.pid}/fd/40').st_ino == (run / 'stderr.bin').stat().st_ino
            identity = {key: copy.deepcopy(first.record[key]) for key in (
                'native_session_id', 'generation', 'pid', 'process_witness', 'context_binding_hash', 'choices')}
            await rig.client.acall('antigravity', operation='send', execution_id=first.record['execution_id'],
                                  generation=1, message_uuid=mid, original='ordinary work', submitted='ordinary work')
            await until(lambda: (tmp_path / 'continue.waiting').exists())
            before = (run / 'stdin.bin').read_bytes()
            committed = copy.deepcopy(first.record['acp_offsets'])
            await rig.depart()
            await rig.replace()
            state = settled_state(rig.host.antigravity, first.record['execution_id'])
            assert state['owner'] == 'owned', state['reasons']
            second = rig.host.antigravity.sessions[first.sid]
            assert {key: second.record[key] for key in identity} == identity
            assert second.record['channel_identity'] == first.record['channel_identity']
            assert second.record['channel_identity']['stdout']['inode'] == (run / 'stdout.bin').stat().st_ino
            assert second.record['acp_offsets'] == committed
            assert second.writes.empty() and not second.prompt_tasks
            assert (run / 'stdin.bin').read_bytes() == before
            assert len(controls(rig.host.store, first.sid, 'session/new')) == 1
            assert len(controls(rig.host.store, first.sid, 'session/prompt')) == 1
            assert len(controls(rig.host.store, first.sid, 'session/set_config_option')) == 2
            (tmp_path / 'continue').write_text('Continue the original fixture.')
            await until(lambda: rig.host.store.agy_get('receipt', first.sid, mid).get('completed'))
            assert settled_state(rig.host.antigravity, first.record['execution_id'])['phase'] == 'done'
        finally:
            # Also collect the peer when the fail-first baseline cannot adopt it.
            (tmp_path / 'continue').touch()
            if first.sid not in rig.host.antigravity.sessions:
                fd = os.open(run / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
                os.write(fd, b'{"method":"fixture/exit"}\n')
                os.close(fd)
                await asyncio.to_thread(os.waitpid, real.pid, 0)
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('fault', ['duplicate', 'missing', 'flags', 'replaced path', 'recorded inode',
                                  'unknown identity', 'legacy redirected'])
def test_redirected_channel_mismatch_installs_no_writer(tmp_path, fault):
    async def scenario():
        rig = WarmHarness(tmp_path, redirect_output=True, output_fault=fault)
        await rig.start()
        _, first = await rig.launch()
        real, run = first.process, Path(first.record['run_dir'])
        try:
            await rig.client.acall('antigravity', operation='send', execution_id=first.record['execution_id'],
                                  generation=1, message_uuid=str(uuid.uuid4()),
                                  original='ordinary work', submitted='ordinary work')
            await until(lambda: (tmp_path / 'continue.waiting').exists())
            if fault == 'replaced path':
                (run / 'stdout.bin').rename(run / 'original.stdout')
                (run / 'stdout.bin').write_bytes(b'x' * first.record['acp_offsets']['stdout'])
            elif fault == 'recorded inode':
                first.record['channel_identity']['stdout']['inode'] += 1
            elif fault == 'unknown identity':
                first.record['channel_identity'] = None
            elif fault == 'legacy redirected':
                first.record.pop('channel_identity')
            first.save()
            before = (run / 'stdin.bin').read_bytes()
            await rig.depart()
            await rig.replace()
            state = settled_state(rig.host.antigravity, first.record['execution_id'])
            assert state['owner'] == 'unknown' and state['phase'] == 'unknown'
            assert first.sid not in rig.host.antigravity.sessions
            assert rig.host.antigravity.warm['uncertain'] == [first.record['execution_id']]
            assert (run / 'stdin.bin').read_bytes() == before
            assert witness(real.pid) == first.record['process_witness']
        finally:
            # Only this offline fixture's original input is used for disposal.
            (tmp_path / 'continue').touch()
            fd = os.open(run / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
            os.write(fd, b'{"method":"fixture/exit"}\n')
            os.close(fd)
            await asyncio.to_thread(os.waitpid, real.pid, 0)
            await rig.depart()
    asyncio.run(scenario())


def test_legacy_channel_record_keeps_its_original_stdio_rule(tmp_path):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            first.record.pop('channel_identity')
            first.save()
            await rig.depart()
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            assert second.record['owner'] == 'owned'
            assert 'channel_identity' not in second.record
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('sync_mode', ['inline', 'group'])
def test_same_live_owner_pending_prompt_and_raw_offsets(tmp_path, monkeypatch, sync_mode):
    monkeypatch.setenv('CLAUDE_HOST_SYNC', sync_mode)
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            facts, first = await rig.launch()
            assert first.on_channels and isinstance(first.process, channels.Process)
            identity = {key: copy.deepcopy(first.record[key]) for key in
                        ('execution_id', 'native_session_id', 'generation', 'pid', 'process_witness',
                         'context_binding_hash', 'choices', 'snapshots')}
            mid = str(uuid.uuid4())
            send = dict(execution_id=first.record['execution_id'], generation=1, message_uuid=mid,
                        original='original useful work', submitted='ordinary work')
            await rig.client.acall('antigravity', operation='send', **send)
            await until(lambda: (tmp_path / 'continue.waiting').exists())
            await until(lambda: rig.host.store.agy_get('receipt', first.sid, mid).get('written'))
            committed = copy.deepcopy(first.record['acp_offsets'])
            run = Path(first.record['run_dir'])
            # Split UTF-8 inside a complete future update, leaving no new frame
            # checkpoint. Attachment must reread the partial suffix exactly once.
            update = json.dumps({'jsonrpc': '2.0', 'method': 'session/update', 'params': {
                'sessionId': first.record['native_session_id'], 'update': {
                    'sessionUpdate': 'agent_message_chunk', 'content': {'text': 'gap 🧭 fact'}}}},
                ensure_ascii=False).encode() + b'\n'
            split = update.index('🧭'.encode()) + 2
            with (run / 'stdout.bin').open('ab') as file:
                file.write(update[:split])
            await until(lambda: first.process.stdout.at_size())
            assert first.record['acp_offsets'] == committed
            before = (run / 'stdin.bin').read_bytes()
            old_pid = first.process.pid
            binding = first.binding
            await rig.depart()
            assert witness(old_pid) == identity['process_witness']
            with (run / 'stdout.bin').open('ab') as file:
                file.write(update[split:])
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            assert {key: second.record[key] for key in identity} == identity
            assert second.binding is None  # The observer does not recover a private token from /proc.
            assert second.record['owner'] == 'owned'
            await until(lambda: second.record.get('last_words') == 'gap 🧭 fact')
            assert second.record['acp_offsets']['stdout'] == committed['stdout'] + len(update)
            assert (run / 'stdin.bin').read_bytes() == before
            assert len(controls(rig.host.store, first.sid, 'session/new')) == 1
            assert len(controls(rig.host.store, first.sid, 'session/prompt')) == 1
            assert len(controls(rig.host.store, first.sid, 'session/set_config_option')) == 2
            assert second.record['active_response'] == rig.host.store.agy_get('receipt', first.sid, mid)['rpc_id']
            again = await rig.client.acall('antigravity', operation='send', **send)
            assert again['written'] and not again['responded']
            assert (run / 'stdin.bin').read_bytes() == before
            # The still-running original peer finishes its original prompt.
            (tmp_path / 'continue').write_text('Continue the fixture.')
            await until(lambda: rig.host.store.agy_get('receipt', first.sid, mid).get('completed'))
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            state = await rig.client.acall('antigravity', operation='state', execution_id=identity['execution_id'])
            assert state['phase'] == 'done' and state['native_session_id'] == identity['native_session_id']
            assert state['work']['pending_message_uuids'] == []
            report = await rig.client.acall('antigravity', operation='context',
                                          execution_id=identity['execution_id'], generation=1, binding=binding)
            assert report['occupancy'] == 120 and report['native_session_id'] == identity['native_session_id']
            health = await rig.client.acall('health')
            assert health['antigravity_warm_adoption']
            assert health['antigravity_warm']['adopted'] == [identity['execution_id']]
            assert health['warm']['adopted'] == [identity['execution_id']]
            assert rig.host.store.sessions() == [] and rig.host.sessions == {}
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('status', ['retained', 'prepared', 'emitted', 'accepted', 'delivered', 'partial'])
def test_delivery_and_callback_provenance_survive_attachment(tmp_path, status):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            body = 'Exact tool data with CRLF\r\nand Unicode 🧭'.encode()
            payload = post(tmp_path, first.record, body * 200 if status == 'partial' else body)
            # Use the production codec, proof and hook owners.
            prefix = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT',
                       'source': 'USER_EXPLICIT', 'content': 'unrelated explicit input'}, model_row(1)]
            source_at(tmp_path, first.record, prefix)
            bound = dict(execution_id=first.record['execution_id'], generation=1, binding=first.binding)
            await rig.client.acall('antigravity', operation='_hook', **bound,
                                  raw=json.dumps(payload), instance_id='post fixture')
            prefix.append({'step_index': 2, 'status': 'DONE', 'type': 'GENERIC',
                           'source': 'MODEL', 'content': 'native pointer'})
            source_at(tmp_path, first.record, prefix)
            pre = {key: value for key, value in payload.items()
                   if key not in ('toolCall', 'result', 'error', 'stepIdx')}
            pre.update(hookEventName='PreInvocation', initialNumSteps=3, invocationNum=1)
            planned = None
            if status != 'retained':
                planned = await rig.client.acall('antigravity', operation='_hook', **bound,
                    raw=json.dumps(pre), instance_id='one response owner')
                if status == 'emitted':
                    await rig.client.acall('antigravity', operation='_hook_emitted', **bound,
                        callback_id=planned['callback_id'], instance_id='one response owner',
                        response_sha256=hashlib.sha256(planned['response_text'].encode()).hexdigest())
                if status in ('accepted', 'delivered', 'partial'):
                    text = json.loads(planned['response_text'])['injectSteps'][0]['userMessage']
                    prefix.append({'step_index': 3, 'status': 'DONE', 'type': 'USER_INPUT',
                                   'source': 'SYSTEM_SDK', 'content': text})
                    if status == 'delivered':
                        prefix.append(model_row(4))
                    source_at(tmp_path, first.record, prefix)
                    observe_then_read(rig.host.antigravity, first)  # the observer completes it; reads never do
            # Compare equivalent observations of the same native prefix on each
            # side, not a pre-observation record against its later reconciliation.
            observe_then_read(rig.host.antigravity, first)
            results = copy.deepcopy(first.delivery.results())
            batches = copy.deepcopy(rig.host.store.agy_records('batch', first.sid))
            sources = [(row['artifact_path'], Path(row['artifact_path']).read_bytes()) for row in results]
            before = Path(first.record['run_dir'], 'stdin.bin').read_bytes()
            await rig.depart()
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            state = await rig.client.acall('antigravity', operation='state', execution_id=bound['execution_id'])
            assert second.delivery.results() == results
            assert rig.host.store.agy_records('batch', first.sid) == batches
            assert all(Path(path).read_bytes() == raw for path, raw in sources)
            assert Path(second.record['run_dir'], 'stdin.bin').read_bytes() == before
            assert rig.host.store.agy_records('result', first.sid)[0]['state'] == (
                'incomplete' if status == 'partial' else status)  # proofs stay in the result records (§5.5)
            assert not rig.host.store.agy_records('receipt', first.sid)  # SDK data is not a Send.
            if planned:
                same = await rig.client.acall('antigravity', operation='_hook', **bound,
                    raw=json.dumps(pre), instance_id='one response owner')
                assert same == planned
                duplicate = await rig.client.acall('antigravity', operation='_hook', **bound,
                    raw=json.dumps(pre), instance_id='another response owner')
                assert duplicate['response_text'] == '{}' and duplicate['duplicate_response_owner']
                assert rig.host.store.agy_records('batch', first.sid) == batches
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('fault', ['wrong witness', 'wrong channel', 'short raw', 'unknown protocol'])
def test_uncertain_attachment_never_installs_another_writer(tmp_path, fault):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        _, first = await rig.launch()
        record = copy.deepcopy(first.record)
        if fault == 'wrong witness':
            record['process_witness'] = {**record['process_witness'], 'start_ticks': -1}
        elif fault == 'wrong channel':
            record['run_dir'] = str(tmp_path / 'foreign')
            Path(record['run_dir']).mkdir()
            for name in ('stdout.bin', 'stderr.bin', 'owner.lock'):
                Path(record['run_dir'], name).touch()
            os.mkfifo(Path(record['run_dir'], 'stdin.fifo'))
        elif fault == 'short raw':
            record['acp_offsets']['stdout'] += 1000000
        else:
            record['channels'] = 999
        await rig.depart()
        # Retain the real peer separately for fixture-only disposal.
        real = first.process
        try:
            from claude_headless.store import Store
            store = Store(tmp_path / 'host')
            store.agy_put('execution', first.sid, record)
            store.db.close()
            await rig.replace()
            assert first.sid not in rig.host.antigravity.sessions
            state = settled_state(rig.host.antigravity, record['execution_id'])
            assert state['owner'] == 'unknown' and state['phase'] == 'unknown'
            assert rig.host.antigravity.warm['uncertain'] == [record['execution_id']]
            health = await rig.client.acall('health')
            assert record['execution_id'] in health['warm']['uncertain']
            assert witness(real.pid) is not None
        finally:
            # The deliberately unverifiable owner was not installed by the host.
            # Test cleanup alone opens its original exact FIFO.
            fd = os.open(Path(first.record['run_dir']) / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
            os.write(fd, b'{"method":"fixture/exit"}\n')
            os.close(fd)
            await rig.depart()
            await asyncio.to_thread(os.waitpid, real.pid, 0)
    asyncio.run(scenario())


@pytest.mark.parametrize('possible', [False, True])
def test_unwritten_input_is_qualified_and_never_requeued(tmp_path, possible):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            mid, rpc_id = str(uuid.uuid4()), str(uuid.uuid4())
            receipt = {'message_uuid': mid, 'generation': 1, 'rpc_id': rpc_id, 'original': 'exact input',
                       'submitted': 'exact input', 'written': False, 'responded': False, 'consumed': False,
                       'completed': False, 'native_before_step': -1, 'accepted': True}
            rig.host.store.agy_put('receipt', first.sid, receipt, mid)
            rig.host.store.agy_put('control', first.sid, {
                'method': 'session/prompt', 'generation': 1, 'rpc_id': rpc_id, 'possible_write': possible,
                'status': 'write intent'}, rpc_id)
            first.record.update(pending_inputs=[mid], active_response=rpc_id, own_turn='running')
            first.save()
            before = Path(first.record['run_dir'], 'stdin.bin').read_bytes()
            await rig.depart()
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            stored = rig.host.store.agy_get('receipt', first.sid, mid)
            assert stored['status'] == ('uncertain' if possible else 'not written')
            assert not stored['written'] and not stored['consumed'] and not stored['completed']
            assert settled_state(rig.host.antigravity, first.record['execution_id'])['phase'] == 'unknown'
            assert second.writes.empty() and not second.prompt_tasks
            assert Path(first.record['run_dir'], 'stdin.bin').read_bytes() == before
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_workflowy_association_restores_without_new_effect_or_writer(tmp_path):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            first.capability = {'protocol': 1, 'instance_id': 'same fixture daemon'}
            first.record['workflowy_invocation_probe'] = first.capability
            first.save()
            bound = dict(execution_id=first.record['execution_id'], generation=1, binding=first.binding)
            payload = {'hookEventName': 'PreToolUse', 'conversationId': first.record['native_session_id'],
                       'toolCall': {'id': 'one native call', 'name': 'mcp_workflowy_node',
                                    'args': {'verb': 'read', 'params': {'node_handle': '[ap:FIXTURE]'}}},
                       'stepIdx': 1}
            answer = await rig.client.acall('antigravity', operation='_hook', **bound,
                                            raw=json.dumps(payload), instance_id='one hook process')
            calls = copy.deepcopy(rig.host.store.agy_records('call', first.sid))
            before = Path(first.record['run_dir'], 'stdin.bin').read_bytes()
            await rig.depart()
            await rig.replace()
            second = rig.host.antigravity.sessions[first.sid]
            invocation = calls[0]['invocation']
            restored = second.invocations.calls[(None, 'one native call')]
            assert restored['invocation_id'] == invocation['invocation_id']
            assert restored['signature'] == tuple(invocation['signature'])
            assert second.capability == first.capability
            again = await rig.client.acall('antigravity', operation='_hook', **bound,
                                          raw=json.dumps(payload), instance_id='one hook process')
            assert again == answer
            assert rig.host.store.agy_records('call', first.sid) == calls
            rig.host.reconstruct(copy.deepcopy(second.record))
            assert rig.host.antigravity.sessions[first.sid] is second
            assert len(second.tasks) == 4 and second.writes.empty()
            assert Path(first.record['run_dir'], 'stdin.bin').read_bytes() == before
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_channel_projection_failure_keeps_the_committed_offset(tmp_path, monkeypatch):
    async def scenario():
        rig = WarmHarness(tmp_path)
        await rig.start()
        try:
            _, first = await rig.launch()
            committed = copy.deepcopy(first.record['acp_offsets'])
            original = rig.host.store.agy_put

            def fail(kind, sid, body, key=''):
                if kind == 'call':
                    raise OSError('A synthetic projection failure.')
                return original(kind, sid, body, key)
            monkeypatch.setattr(rig.host.store, 'agy_put', fail)
            update = {'method': 'session/update', 'params': {
                'sessionId': first.record['native_session_id'],
                'update': {'sessionUpdate': 'tool_call_update', 'toolCallId': 'failed projection',
                           'name': 'fixture tool', 'status': 'completed'}}}
            with Path(first.record['run_dir'], 'stdout.bin').open('ab') as file:
                file.write((json.dumps(update) + '\n').encode())
            await until(lambda: first.record.get('durability') == 'unknown')
            stored = rig.host.store.agy_get('execution', first.sid)
            assert stored['acp_offsets'] == committed and first.process.paused
            assert not rig.host.store.agy_get('call', first.sid, 'failed projection')
            assert settled_state(rig.host.antigravity, first.record['execution_id'])['phase'] == 'unknown'
            monkeypatch.setattr(rig.host.store, 'agy_put', original)
        finally:
            await rig.finish()
    asyncio.run(scenario())


def wait_sync(predicate):
    deadline = time.monotonic() + 20
    while not predicate():
        assert time.monotonic() < deadline, 'The disposable peer did not reach its fixture boundary.'
        time.sleep(.01)


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGKILL], ids=['warm departure', 'observer crash'])
def test_actual_host_process_departure_and_successor_keep_same_native(tmp_path, sig):
    """Exercise real Host.begin_shutdown/os._exit and unrelated successor adoption."""
    processes = []
    native = None

    def start():
        log = (tmp_path / ('host-' + str(len(processes)) + '.log')).open('wb')
        process = subprocess.Popen([sys.executable, '-B', __file__, '--host', str(tmp_path)],
                                   stdout=log, stderr=log)
        log.close()
        processes.append(process)
        client = Client(tmp_path / 'host.sock')

        def ready():
            assert process.poll() is None, (tmp_path / ('host-' + str(len(processes) - 1) + '.log')).read_text()
            try:
                return client.call('health')['host_pid'] == process.pid
            except OSError:
                return False
        wait_sync(ready)
        return client

    try:
        client = start()
        record = client.call('antigravity', operation='launch', host_uuid=str(uuid.uuid4()),
                             model='gemini-4-neon', effort='xhigh', system_prompt='whole fixture append',
                             doctrine_source=__file__, agent='quick-neon-xhigh', program='[ap:OFFLINE]',
                             socket='[ap:OFFLINE]', parent=None, labels={})
        eid = record['execution_id']
        wait_sync(lambda: client.call('antigravity', operation='state', execution_id=eid)['ready'])
        record = client.call('antigravity', operation='state', execution_id=eid)
        native = record['pid']
        assert record['channels'] == 1
        mid = str(uuid.uuid4())
        client.call('antigravity', operation='send', execution_id=eid, generation=1, message_uuid=mid,
                    original='ordinary work', submitted='ordinary work')
        wait_sync(lambda: (tmp_path / 'continue.waiting').exists())
        processes[-1].send_signal(sig)  # Only this disposable host, never the native peer.
        assert processes[-1].wait(timeout=15) == (0 if sig == signal.SIGTERM else -signal.SIGKILL)
        assert witness(native) == record['process_witness']
        before = Path(record['run_dir'], 'stdin.bin').read_bytes()
        # Let the original prompt reach a hook while the host is absent. Its
        # original hook snapshot must wait for the same bound endpoint.
        (tmp_path / 'continue').write_text('Continue the original prompt through the gap.')
        wait_sync(lambda: any((tmp_path / 'brain').glob('*/.system_generated/logs/transcript_full.jsonl')))
        client = start()
        adopted = client.call('antigravity', operation='state', execution_id=eid)
        assert (adopted['pid'], adopted['native_session_id'], adopted['generation']) == (
            record['pid'], record['native_session_id'], record['generation'])
        assert adopted['owner'] == 'owned'
        assert Path(record['run_dir'], 'stdin.bin').read_bytes() == before
        wait_sync(lambda: client.call('antigravity', operation='receipt',
                                      execution_id=eid, message_uuid=mid).get('completed'))
        # The stored state reads done once the successor's card publisher has published it (part 1 R2).
        wait_sync(lambda: client.call('antigravity', operation='state', execution_id=eid)['phase'] == 'done')
        # Fixture-only protocol disposal, through the same original FIFO.
        fd = os.open(Path(record['run_dir'], 'stdin.fifo'), os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, b'{"method":"fixture/exit"}\n')
        os.close(fd)
        wait_sync(lambda: client.call('antigravity', operation='state', execution_id=eid)['owner'] == 'gone')
        final = client.call('antigravity', operation='state', execution_id=eid)
        assert final['exit_code'] is None and final['exit_code_unknown']
        native = None
    finally:
        if native and witness(native):
            (tmp_path / 'continue').touch()
            # Exact fixture FIFO only, not a signal or a production session.
            run = Path(record['run_dir'])
            fd = os.open(run / 'stdin.fifo', os.O_WRONLY | os.O_NONBLOCK)
            os.write(fd, b'{"method":"fixture/exit"}\n')
            os.close(fd)
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=15)


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--host':
    fixture = WarmHarness(Path(sys.argv[2]))
    asyncio.run(fixture.host.serve())
