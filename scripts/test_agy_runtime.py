"""Existing-host ACP integration with a private local peer; no real model or Workflowy call."""
import asyncio
import copy
import hashlib
import inspect
import json
import os
from pathlib import Path
import sys
import uuid
import oc_landing

import pytest

from claude_headless.antigravity import (
    HOOK_EVENTS, NATIVE_RUNTIME, OVERRIDES, PREAMBLE, QUICK_SOURCE, Native, Runtime,
    compose_quick_worker_prompt)
from claude_headless.client import Client, HostError
from claude_headless.host import Host
from claude_headless.seat_prompt import SEPARATOR
from claude_headless.store import Store
from test_agy_context import background_rows, model_row, record_at, source_at
from test_agy_delivery import post, recording_pure
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery, canonical, sha
from types import SimpleNamespace


PEER = r'''
import json, os, pathlib, subprocess, sys, uuid
native = str(uuid.uuid4())
root = pathlib.Path(os.environ["AGY_TEST_BRAIN"]) / native
transcript = root / ".system_generated/logs/transcript_full.jsonl"
transcript.parent.mkdir(parents=True)
step = 0
values = {"model": "gemini-4-neon", "thought_level": "high"}
def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)
def options():
    return [{"id": key, "currentValue": value, "options": [
        {"value": item} for item in (["gemini-4-neon"] if key == "model" else ["high", "xhigh"])]}
        for key, value in values.items()]
def row(kind, source, content, **fields):
    global step
    item = dict(step_index=step, status="DONE", type=kind, source=source, content=content, **fields)
    with transcript.open("ab") as out:
        out.write((json.dumps(item, ensure_ascii=False) + "\n").encode())
    step += 1
def hook(event, **fields):
    payload = dict(hookEventName=event, conversationId=native,
                   artifactDirectoryPath=str(root), transcriptPath=str(transcript),
                   modelName="gemini-4-neon-xhigh", **fields)
    result = subprocess.run([sys.executable, "-B", os.environ["AGY_TEST_HOOK"]],
                            input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        sys.stderr.write(result.stderr.decode())
        sys.stderr.flush()
    return json.loads(result.stdout or b"{}")
for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method == "initialize":
        answer = {"protocolVersion": 1, "agentInfo": {"version": "local peer"},
                  "agentCapabilities": {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}}
    elif method == "session/new":
        answer = {"sessionId": native, "configOptions": options()}
    elif method == "session/set_config_option":
        values[params["configId"]] = params["value"]
        answer = {"configOptions": options()} if not os.environ.get("AGY_TEST_ACK_ONLY") else {}
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "config_option_update", "configOptions": options()}}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        if text != "lost reply":
            row("USER_INPUT", "SYSTEM_SDK" if text == "SDK only" else "USER_EXPLICIT",
                "<USER_REQUEST>\n" + text + "\n</USER_REQUEST>")
        if text != "no hooks":
            hook("SessionStart")
            hook("PreInvocation", initialNumSteps=step, invocationNum=0)
        row("PLANNER_RESPONSE", "MODEL", "fixture answer", model="gemini-4-neon-xhigh",
            input_tokens=100, cache_read_tokens=20, output_tokens=7,
            created_at="2026-12-05T06:00:00Z")
        if text != "no hooks":
            hook("PostInvocation", initialNumSteps=step - 1, invocationNum=0)
        else:
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": native, "update": {"sessionUpdate": "tool_call_update", "toolCallId": "missing hook call",
                "name": "mcp_workflowy_node", "args": {"verb": "read", "params": {}},
                "status": "completed", "rawOutput": "native preview without a hook"}}})
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "usage_update", "used": 127, "size": 1048576}}})
        if text != "no hooks":
            hook("Stop", executionNum=0, fullyIdle=text != "background", terminationReason="NO_TOOL_CALL", error="")
        if text == "lost reply":
            continue
        answer = {"stopReason": "end_turn"}
    elif method == "session/close":
        answer = {}
    else:
        answer = {}
    emit({"jsonrpc": "2.0", "id": frame["id"], "result": answer})
'''

# Exact bytes of the actual prepared manifest supplied under [ap:QLSWKP].
# Only file-effect and evidence paths are remapped by the offline test below.
PREPARED_SMOKE_MANIFEST = b'''{
  "schema_version": 1,
  "operation": "MOU3W0-phase1-smoke-001",
  "program": "[ap:MOU3W0]",
  "socket": "[ap:81VSJI]",
  "worker_agent": "quick-neon-xhigh",
  "agent": "quick-neon-xhigh",
  "specification": "[ap:YZLENT] rev 1",
  "build_authority": "[ap:KS22J0]",
  "large_source": "[ap:PXLF5W]",
  "read_pair_once": true,
  "read_pair": [
    {
      "label": "Real Workflowy source window",
      "server": "workflowy",
      "tool": "node",
      "verb": "read",
      "params": {
        "node_handle": "[ap:PXLF5W]",
        "offset": 1,
        "limit": 627,
        "max_lines": 0,
        "with_line_numbers": false
      }
    },
    {
      "label": "Synthetic returned tool data",
      "server": "workflowy",
      "tool": "node",
      "verb": "read",
      "params": {
        "node_handle": "[ap:4DSKJ1]",
        "max_lines": 0,
        "with_line_numbers": false
      }
    }
  ],
  "synthetic_source_state": "Prepared; P1 must fill and pin the exact corpus before native release.",
  "fixture_parent": "[ap:LFCJ3Q]",
  "fixture_child_name": "neon-phase1-smoke-proof",
  "fixture_child_limit": 1,
  "scratch_root": "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/mou3w0-phase1-build/smoke",
  "file": "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/mou3w0-phase1-build/smoke/task.txt",
  "file_effect": {
    "path": "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/mou3w0-phase1-build/smoke/task.txt",
    "expected_prefix": "Neon Phase 1 smoke completed.",
    "required_operation": "MOU3W0-phase1-smoke-001"
  },
  "evidence_root": "/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/mou3w0-phase1-build/evidence/integration",
  "native_account": "Existing Google AI Ultra login, one account and low concurrency",
  "release_state": "Prepared, not launched",
  "release_owner": "Conductor after integration, affected checks and guarded host activation",
  "notes": "This manifest records the approved effects. It starts nothing and grants no shared host restart to a worker."
}
'''


async def until(predicate):
    # This is an offline fixture observer budget, never a native worker deadline.
    async with asyncio.timeout(15):
        while not predicate():
            await asyncio.sleep(.01)


def publish_cards(runtime, *, extra_fields=()):
    """Publish every owed Neon card now, on this thread, with the production card function and compare-and-set write
    (what the card publisher and the backfill do off the loop, [ap:NQ6Z23] §5.7).
    ``extra_fields`` copies explicitly named synthetic payload fields into the outer test card only. Transport
    fixtures can then be large without pretending that immutable launch labels, or card1, hold megabytes."""
    from claude_headless import agy_reads
    db = runtime.store.db
    for sid in agy_reads.marked(db, 1_000_000):
        version, _ = agy_reads.version_of(db, sid)
        record = agy_reads.get(db, 'execution', sid)
        body = None if record is None else agy_reads.card_body(agy_reads.StoredRecords(db), record)
        if body is not None:
            body.update({key: record[key] for key in extra_fields if key in record})
        runtime.store_card(sid, version, body)


def stored(runtime, operation, **params):
    """A stored Neon read once publication has caught up: the answer a caller gets after the publisher ran."""
    from claude_headless import agy_reads
    publish_cards(runtime)
    return agy_reads.answer(runtime.store.db, operation, **params)


def settled_state(runtime, execution_id):
    """The stored ``state`` once every owed card is published (Runtime.state no longer exists, N2)."""
    return stored(runtime, 'state', execution_id=execution_id)


def observe_then_read(runtime, session):
    """What a native boundary or the owner-side observer's job runs (``Runtime.reconcile_owned`` over the session's
    view), then the stored ``state`` a read answers: a read itself never observes ([ap:NQ6Z23] N1, N2). Stands in
    for the old observing ``state`` where a fixture appends transcript evidence with no boundary after it."""
    from claude_headless.antigravity import ReconcileView
    runtime.reconcile_owned(ReconcileView(
        sid=session.sid, record=session.record, store=session.store, transcript=session.transcript,
        delivery=session.delivery, hook_reference=session.last_hook_reference, save=session.save))
    return settled_state(runtime, session.record['execution_id'])


class Harness:
    def __init__(self, tmp_path, *, ack_only=False):
        self.tmp_path, self.ack_only = tmp_path, ack_only
        self.peer = tmp_path / 'peer.py'
        self.peer.write_text(PEER)
        self.host = Host(tmp_path / 'host', tmp_path / 'host.sock',
                         launch_builder=lambda **kwargs: None, auth_check=lambda: {},
                         agy_launch_builder=self.builder)
        _acct = {'identity': 'a' * 16, 'label': 'neon:fixture'}
        self.host.antigravity.login_account_reader = lambda: dict(_acct)
        if self.host.store.meta_get('lifecycle.neon_gate') is None:
            self.host.store.meta_put('lifecycle.neon_gate', {
                'state': 'open', 'epoch': 1, 'account': dict(_acct),
                'at': 1.0, 'decider': {'kind': 'dan', 'ref': 'fixture'}, 'reason': 'fixture',
            })
        self.serving = None
        self.client = Client(self.host.socket_path)

    def builder(self, record, binding):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE='1',
                   AGY_CONTEXT_EXECUTION_ID=record['execution_id'], AGY_CONTEXT_GENERATION=str(record['generation']),
                   AGY_CONTEXT_BINDING=binding, AGY_CONTEXT_HOST_SOCKET=str(self.host.socket_path),
                   AGY_SCRIPTS=str(Path(__file__).resolve().parent),
                   AGY_TEST_BRAIN=str(self.tmp_path / 'brain'),
                   AGY_TEST_HOOK=str(Path(record['run_dir']) / 'hook.py'))
        if self.ack_only:
            env['AGY_TEST_ACK_ONLY'] = '1'
        return {'argv': [sys.executable, '-u', str(self.peer)], 'env': env, 'mcp_servers': [],
                'safe': {'binary_path': str(self.peer), 'binary_sha256': hashlib.sha256(self.peer.read_bytes()).hexdigest(),
                         'transport': 'pipes', 'channels_off_reason': 'private fake peer ordinary pipes'}}

    async def start(self):
        self.serving = asyncio.create_task(self.host.serve())
        await until(lambda: self.host.socket_path.exists())

    async def launch(self, **changes):
        facts = {'host_uuid': str(uuid.uuid4()), 'model': 'gemini-4-neon', 'effort': 'xhigh',
                 'system_prompt': 'complete fixture append', 'doctrine_source': str(QUICK_SOURCE),
                 'agent': 'quick-neon-xhigh', 'program': '[ap:PROG]', 'socket': '[ap:SOCKET]',
                 'parent': None, 'labels': {'kind': 'seat', 'quick': True}, 'context_target': .90, **changes}
        record = await self.client.acall('antigravity', operation='launch', **facts)
        session = self.host.antigravity.sessions[record['host_uuid']]
        await session.ready.wait()
        return facts, session

    async def finish(self):
        from claude_headless import close_task
        for session in list(self.host.antigravity.sessions.values()):
            if session.process is not None and session.process.returncode is None:
                if session.record.get('native_session_id'):
                    await close_task.start(self.host.antigravity, session)
                else:
                    session.process.stdin.close()
                    await session.process.wait()
        self.serving.cancel()
        await asyncio.gather(self.serving, return_exceptions=True)
        self.host.store.db.close()
        os.close(self.host.host_lock)


@pytest.fixture
def observation_owner(tmp_path):
    """Real native projection and delivery proofs, with no process or input writer."""
    store = Store(tmp_path / 'observation-store')
    record = record_at(tmp_path)
    mid = str(uuid.uuid4())
    record.update(state='ready', setup_complete=True, own_turn='running',
                  active_response='synthetic response RPC', pending_inputs=[mid],
                  last_input_uuid=mid, fully_idle=None, wake_pending=None, final_response=None,
                  tasks={'coverage': 'unknown', 'items': []}, socket='[ap:OFFLINE]')
    import oc_agy
    boundary = oc_landing.result_boundary(record['execution_id'], record['socket'], mid)
    record['labels'] = {'result_boundary': json.dumps(boundary)}
    prefix = [
        {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
         'content': 'synthetic exact input'},
        {'step_index': 1, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
         'content': 'synthetic retained pointer'},
    ]
    payload = source_at(tmp_path, record, prefix)
    transcript, delivery = Transcript(store, record), Delivery(store, record)
    source = transcript.observe(payload)
    delivery.retain(post(tmp_path, record, b'synthetic required source', step=1), 1)
    response = delivery.prepare({'initialNumSteps': 2, 'invocationNum': 1},
                                'synthetic insertion boundary', continuity=source, watermark=1)
    delivery.emitted('synthetic insertion boundary', sha(canonical(response).encode()), 1)
    prefix += [{'step_index': 2, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                'content': response['injectSteps'][0]['userMessage']}, model_row(3)]
    source_at(tmp_path, record, prefix)
    receipt = {'generation': 1, 'message_uuid': mid, 'submitted': 'synthetic exact input',
               'native_before_step': -1, 'responded': False}
    store.agy_put('receipt', record['host_uuid'], receipt, mid)
    session = SimpleNamespace(sid=record['host_uuid'], record=record, transcript=transcript,
                              delivery=delivery, last_hook_reference=payload, store=store)
    session.save = lambda: store.agy_put('execution', record['host_uuid'], record)
    session.reconcile_receipts = lambda: Native.reconcile_receipts(session)
    session.reconcile_background_tasks = lambda save=True: Native.reconcile_background_tasks(session, save=save)
    runtime = Runtime(SimpleNamespace(store=store))
    runtime.sessions[record['host_uuid']] = session
    session.save()
    before = observe_then_read(runtime, session)
    assert before['phase'] == 'running'
    assert delivery.results()[0]['proof']['delivered']  # proofs stay in the stored result records (§5.5)
    try:
        yield SimpleNamespace(runtime=runtime, session=session, record=record, prefix=prefix,
                              path=Path(payload['transcriptPath']), mid=mid, boundary=boundary)
    finally:
        store.db.close()


def observation_wait(owner, monkeypatch, tmp_path):
    """Ordinary CLI wait with the repository's real private engine/caller fixtures."""
    import oc_agy
    import oc_doorbell
    import oc_seat
    import oc_socket_wait
    assert Path(os.environ['OC_ENGINE_DIR']) == tmp_path / 'engine'
    assert os.environ['OC_ENGINE_SENDS'] == 'off'
    assert not any(os.environ.get(key) for key in (
        'OPENCODE_SESSION_ID', 'CC_CONTEXT_EXECUTION_ID', 'CLAUDE_PID'))
    assert oc_doorbell.identify_caller('offline observation') == (None, None)

    class OfflineHost:
        def call(self, method, **params):
            assert method == 'antigravity' and params.pop('operation') == 'state'
            # Between two polls the owner-side observer completes the evidence; the read answers the stored state.
            assert params == {'execution_id': owner.record['execution_id']}
            return observe_then_read(owner.runtime, owner.session)

    monkeypatch.setattr(oc_agy, 'connect', lambda **kwargs: OfflineHost())
    note = '## Result\n' + owner.boundary['marker'] + '\nSynthetic current result.\n'
    monkeypatch.setattr(oc_socket_wait, 'read_socket', lambda socket: note)
    return lambda: oc_seat.main(['wait', owner.record['execution_id'], '--max', '0'])


@pytest.mark.parametrize('condition', ['ERROR', 'RUNNING', 'partial JSON'])
def test_observation_frontier_keeps_ordinary_wait_and_later_settlement(
        observation_owner, monkeypatch, tmp_path, condition):
    owner = observation_owner
    wait = observation_wait(owner, monkeypatch, tmp_path)
    tool = {'step_index': 4, 'type': 'GENERIC', 'source': 'MODEL',
            'status': condition, 'content': 'synthetic tool activity'}
    with owner.path.open('ab') as file:
        file.write(b'{"step_index":4' if condition == 'partial JSON' else (
            json.dumps(tool) + '\n' + json.dumps(model_row(5, input_tokens=300)) + '\n').encode())
    assert wait() == 2
    state = observe_then_read(owner.runtime, owner.session)
    result = owner.session.delivery.results()[0]
    assert state['own_turn'] == 'running' and state['active_response']
    assert state['pending_message_uuids'] == [owner.mid] and not state.get('terminal_error')
    assert result['state'] == 'delivered' and result['proof']['delivered']
    assert result['proof']['range_occurrences'][0]['count'] == 1
    historical = copy.deepcopy(result['delivered_at_invocation'])
    if condition == 'ERROR':
        assert state['context']['source']['ok'] and state['context']['source']['last_step'] == 5
        assert not state['delivery']['observation_pending'] and state['usage']['qualified']
        assert owner.session.transcript.rows()[-2]['status'] == 'ERROR'
    else:
        assert state['context']['source']['pending'] and state['context']['source']['last_step'] == 3
        assert [row['step_index'] for row in owner.session.transcript.rows()] == [0, 1, 2, 3]
        assert state['delivery']['observation_pending'] and state['delivery']['required_incomplete']
        assert not state['delivery']['complete'] and not state['usage']['qualified']
        assert result['observation_pending'] and result['residency'] != 'full original observed'
        # Native completion changes only the uncommitted mutable suffix.
        stable = owner.path.read_bytes()[:state['context']['source']['offset']]
        owner.path.write_bytes(stable + (json.dumps({**tool, 'status': 'DONE'}) + '\n' +
                                        json.dumps(model_row(5, input_tokens=300)) + '\n').encode())
    progressed = observe_then_read(owner.runtime, owner.session)
    assert progressed['context']['source']['ok'] and progressed['context']['source']['last_step'] == 5
    assert progressed['usage']['input_tokens'] == 300 and progressed['usage']['qualified']
    assert owner.session.delivery.results()[0]['delivered_at_invocation'] == historical
    assert not progressed['delivery']['observation_pending']
    owner.record.update(own_turn='idle', active_response=None, fully_idle=False, wake_pending=True,
                        final_response={'stopReason': 'end_turn'},
                        tasks={'coverage': 'complete', 'items': [{'id': 'synthetic task', 'state': 'running'}]})
    receipt = owner.runtime.store.agy_get('receipt', owner.record['host_uuid'], owner.mid)
    receipt['responded'] = True
    owner.runtime.store.agy_put('receipt', owner.record['host_uuid'], receipt, owner.mid)
    owner.session.save()
    assert wait() == 2  # Positive response does not settle native task/wake work.
    owner.record['tasks']['items'] = []
    assert wait() == 2  # The remaining completion wake still matters.
    owner.record.update(wake_pending=False, fully_idle=True)
    settled = observe_then_read(owner.runtime, owner.session)
    assert settled['pending_message_uuids'] == [] and settled['phase'] == 'done'
    assert wait() == 0
    import oc_socket_wait
    monkeypatch.setattr(oc_socket_wait, 'read_socket', lambda socket: 'No current output.')
    assert wait() == 4  # Missing current output never becomes success.


@pytest.mark.parametrize('failure', ['terminal native error', 'required delivery', 'lost prefix',
                                    'unknown owner', 'transport', 'malformed row', 'model ERROR'])
def test_pending_observation_never_hides_real_failure_or_unknown(
        observation_owner, monkeypatch, tmp_path, failure):
    owner = observation_owner
    wait = observation_wait(owner, monkeypatch, tmp_path)
    with owner.path.open('ab') as file:
        file.write(b'{"step_index":4')
    assert observe_then_read(owner.runtime, owner.session)['delivery']['observation_pending']
    expected = 4
    if failure == 'terminal native error':
        owner.record['terminal_error'] = 'synthetic terminal native failure'
    elif failure == 'required delivery':
        result = owner.session.delivery.results()[0]
        result.update(state='incomplete', reason='synthetic required delivery failed')
        owner.session.delivery.put(result)
    elif failure == 'lost prefix':
        owner.path.write_bytes(owner.path.read_bytes().replace(b'synthetic exact input', b'changed exact input'))
    elif failure == 'unknown owner':
        owner.record['owner'] = 'unknown'
        expected = 5
    elif failure == 'transport':
        import oc_agy

        def unavailable(**kwargs):
            raise OSError('synthetic transport unavailable')
        monkeypatch.setattr(oc_agy, 'connect', unavailable)
        expected = 5
    else:
        source = owner.session.transcript.source()
        stable = owner.path.read_bytes()[:source['offset']]
        suffix = (b'{"step_index":4,broken}\n' if failure == 'malformed row' else
                  (json.dumps(model_row(4, status='ERROR')) + '\n').encode())
        owner.path.write_bytes(stable + suffix)
    if failure in ('required delivery', 'lost prefix', 'malformed row', 'model ERROR'):
        # P22 live-work precedence: while own_turn is still running, phase stays 'running' (exit 2)
        # with delivery_attention=True rather than masking live work as stopped 'attention'.
        state = observe_then_read(owner.runtime, owner.session)
        assert state['phase'] == 'running' and state['delivery_attention'] is True
        assert wait() == 2
        # P2 rev 2.6 row 16 (§3.3 rule 9 before rule 10): while observation is unfinished (pending or false
        # prefix_ok), idle phase stays 'unknown' (exit 5), never 'done', while delivery_incomplete stays on faults.
        owner.record.update(own_turn='idle', active_response=None, fully_idle=True, wake_pending=False,
                            final_response={'stopReason': 'end_turn'}, tasks={'coverage': 'complete', 'items': []})
        receipt = owner.runtime.store.agy_get('receipt', owner.record['host_uuid'], owner.mid)
        receipt['responded'] = True
        owner.runtime.store.agy_put('receipt', owner.record['host_uuid'], receipt, owner.mid)
        owner.session.save()
        assert wait() == 5
    elif failure == 'terminal native error':
        # P2 §3.3 rule 4 (running turn) precedes rule 10 (faults) while own_turn is still running.
        assert wait() == 2
    else:
        assert wait() == expected


def test_settled_pending_frontier_is_unknown_not_done(observation_owner, monkeypatch, tmp_path):
    owner = observation_owner
    wait = observation_wait(owner, monkeypatch, tmp_path)
    with owner.path.open('ab') as file:
        file.write(b'{"step_index":4')
    owner.record.update(own_turn='idle', active_response=None, fully_idle=True, wake_pending=False,
                        final_response={'stopReason': 'end_turn'}, tasks={'coverage': 'complete', 'items': []})
    receipt = owner.runtime.store.agy_get('receipt', owner.record['host_uuid'], owner.mid)
    receipt['responded'] = True
    owner.runtime.store.agy_put('receipt', owner.record['host_uuid'], receipt, owner.mid)
    assert wait() == 5


def test_background_completion_restores_delivery_context_and_ordinary_wait(
        observation_owner, monkeypatch, tmp_path):
    owner = observation_owner
    wait = observation_wait(owner, monkeypatch, tmp_path)
    rows = background_rows()[17:]
    native = owner.record['native_session_id']
    for row in rows:
        row['step_index'] -= 13
        if 'content' in row:
            row['content'] = row['content'].replace(
                '00000000-0000-4000-8000-000000000001', native).replace('/task-17', '/task-4')
    with owner.path.open('ab') as file:
        file.write(b''.join((json.dumps(row) + '\n').encode() for row in rows[:3]))
    # Native async-start framing and later complete progress qualify the prefix
    # while the background command still has no completion SYSTEM_MESSAGE.
    delivery = owner.session.delivery
    delivery.retain(post(tmp_path, owner.record, b'neutral later required source\n' * 400,
                         call='neutral later call', step=5), 10)
    progressed = observe_then_read(owner.runtime, owner.session)
    assert progressed['context']['ok'] and progressed['context']['occupancy'] == 120
    assert progressed['context']['source']['last_step'] == 6
    assert not progressed['delivery']['observation_pending']
    later = next(result for result in delivery.results() if result['tool_call_id'] == 'neutral later call')
    assert later['state'] == 'retained' and later['source_bytes'] > 8000
    assert wait() == 2
    response = delivery.prepare({'initialNumSteps': 7}, 'before completion',
                                continuity=progressed['context']['source'], watermark=10)
    assert len(response['injectSteps']) > 1
    delivery.emitted('before completion', sha(canonical(response).encode()), 10)
    with owner.path.open('ab') as file:
        for step, message in enumerate(response['injectSteps'], 7):
            file.write((json.dumps({'step_index': step, 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                                    'status': 'DONE', 'content': message['userMessage']}) + '\n').encode())
        file.write((json.dumps(model_row(7 + len(response['injectSteps']), input_tokens=300)) + '\n').encode())
    delivered = observe_then_read(owner.runtime, owner.session)
    assert delivered['context']['occupancy'] == 320 and delivered['delivery']['complete']
    assert all(result['state'] == 'delivered' for result in delivery.results())
    assert owner.session.transcript.rows()[4]['status'] == 'RUNNING'
    # Frontier settlement is not native task, wake, input or turn settlement.
    owner.record.update(own_turn='idle', active_response=None, fully_idle=False, wake_pending=True,
                        final_response={'stopReason': 'end_turn'},
                        tasks={'coverage': 'complete', 'items': [{'id': 'neutral task', 'state': 'running'}]})
    receipt = owner.runtime.store.agy_get('receipt', owner.record['host_uuid'], owner.mid)
    receipt['responded'] = True
    owner.runtime.store.agy_put('receipt', owner.record['host_uuid'], receipt, owner.mid)
    assert wait() == 2
    owner.record['tasks']['items'] = []
    assert wait() == 2
    # The later native completion does not clear a pending wake or settle the turn.
    rows[3]['step_index'] = 8 + len(response['injectSteps'])
    with owner.path.open('ab') as file:
        file.write((json.dumps(rows[3]) + '\n').encode())
    assert wait() == 2
    owner.record.update(wake_pending=False, fully_idle=True, fully_idle_step=rows[3]['step_index'],
                        tasks={'coverage': 'complete', 'items': []})
    assert wait() == 0
    assert len(owner.runtime.store.agy_records('batch', owner.record['host_uuid'])) == 2


def test_complete_append_and_private_hooks(tmp_path):
    composed = compose_quick_worker_prompt('quick-neon-xhigh', strict=True)
    raw = QUICK_SOURCE.read_bytes()
    expected = raw.decode()
    for name, anchor, replacement in OVERRIDES:
        assert expected.count(anchor) == 1
        expected = expected.replace(anchor, replacement, 1)
    assert composed['text'] == SEPARATOR.join((PREAMBLE.strip(), expected.strip(), NATIVE_RUNTIME.strip())) + '\n'
    assert composed['sources'] == [{'path': str(QUICK_SOURCE), 'sha256': hashlib.sha256(raw).hexdigest()}]
    assert composed['prompt_sha256'] == hashlib.sha256(composed['text'].encode()).hexdigest()
    assert not composed['warnings'] and not composed['drifted']
    assert 'Claude Code never compacts' not in composed['text']
    assert 'mcp_context_context_status' in composed['text'] and 'tool data' in composed['text']
    assert 'WaitMsBeforeAsync: 500' in composed['text'] and 'IsDaemon: false' in composed['text']
    assert 'Never poll `manage_task` `Action: "status"`' in composed['text']
    drifted = tmp_path / 'doctrine.md'
    drifted.write_bytes(raw.replace(OVERRIDES[0][1].encode(), b'Changed native mechanics anchor.'))
    warning = compose_quick_worker_prompt('quick-neon-xhigh', source=drifted)
    assert warning['drifted'] == ['native-workdir'] and warning['warnings']
    with pytest.raises(ValueError, match='DOCTRINE DRIFT'):
        compose_quick_worker_prompt('quick-neon-xhigh', source=drifted, strict=True)

    async def scenario():
        rig = Harness(tmp_path / 'runtime')
        await rig.start()
        try:
            _, a = await rig.launch(system_prompt=composed['text'])
            _, b = await rig.launch(system_prompt=composed['text'])
            assert a.record['cwd'] != b.record['cwd'] and a.record['cwd'] != str(QUICK_SOURCE.parent)
            for session in (a, b):
                path = Path(session.record['cwd']) / '.agents/hooks.json'
                hooks = json.loads(path.read_text())['engine-room']
                assert set(hooks) == set(HOOK_EVENTS)
                assert all(len(handlers) == 1 for handlers in hooks.values())
                assert session.binding not in path.read_text()
                assert Path(session.record['run_dir'], 'system-prompt.txt').read_text() == composed['text']
                control = next(row for row in rig.host.store.agy_records('control', session.sid)
                               if row.get('method') == 'session/new')
                assert control['request']['params']['_meta']['antigravity']['systemPrompt']['append'] == composed['text']
                assert control['request']['params']['cwd'] == session.record['cwd']
        finally:
            await rig.finish()
    (tmp_path / 'runtime').mkdir()
    asyncio.run(scenario())


def test_choices_and_first_use_scope(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            facts, session = await rig.launch()
            choices = session.record['choices']
            assert choices['verified'] and choices['applied_effort'] == 'xhigh'
            before = len(rig.host.store.agy_records('control', session.sid))
            await session.ensure_choices(choices['readback'])
            assert len(rig.host.store.agy_records('control', session.sid)) == before + 2
            again = await rig.client.acall('antigravity', operation='launch', **facts)
            assert again['host_uuid'] == session.sid and len(rig.host.antigravity.sessions) == 1
            with pytest.raises(HostError, match='changed launch facts'):
                await rig.client.acall('antigravity', operation='launch', **{**facts, 'effort': 'high'})
            # Piece F: fork/resume/load are implemented and refuse loudly when preconditions fail
            # (e.g. missing host_uuid on fork, or live owned execution on resume/load).
            with pytest.raises(HostError, match='previous owner is'):
                await rig.client.acall('antigravity', operation='resume',
                                       execution_id=session.record['execution_id'])
            with pytest.raises(HostError, match='previous owner is'):
                await rig.client.acall('antigravity', operation='load',
                                       execution_id=session.record['execution_id'])
            assert len(rig.host.antigravity.sessions) == 1
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_setter_ack_is_not_applied_readback(tmp_path):
    async def scenario():
        rig = Harness(tmp_path, ack_only=True)
        await rig.start()
        try:
            _, session = await rig.launch()
            assert not session.record['choices']['verified']
            assert session.record['terminal_error']['category'] == 'runtime'
            assert 'readback' in session.record['terminal_error']['message']
            # P2 rev 2.6 row 12 / §3.3 rule 6: failed setup keeps own_turn='starting' (turn unknown) -> unknown.
            assert settled_state(rig.host.antigravity, session.record['execution_id'])['phase'] == 'unknown'
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_input_receipts_tasks_and_injected_data(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            execution = session.record['execution_id']
            mid = str(uuid.uuid4())
            facts = {'execution_id': execution, 'generation': 1, 'message_uuid': mid,
                     'original': 'original background', 'submitted': 'background', 'stamp': {'v': 1, 'kind': 'fixture'}}
            receipt = await rig.client.acall('antigravity', operation='send', **facts)
            assert receipt['accepted'] and receipt['write_intent'] and receipt['original'] == 'original background'
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
            done = await rig.client.acall('antigravity', operation='receipt', execution_id=execution, message_uuid=mid)
            assert done['written'] and done['consumed'] and done['responded']
            assert session.record['own_turn'] == 'idle'
            assert settled_state(rig.host.antigravity, execution)['phase'] == 'waiting'
            before = Path(session.record['run_dir'], 'stdin.bin').read_bytes()
            duplicate = await rig.client.acall('antigravity', operation='send', **facts)
            assert duplicate == done
            assert Path(session.record['run_dir'], 'stdin.bin').read_bytes() == before
            with pytest.raises(HostError, match='different exact input'):
                await rig.client.acall('antigravity', operation='send', **{**facts, 'submitted': 'changed'})
            report = await rig.client.acall('antigravity', operation='context', execution_id=execution, generation=1)
            assert report['occupancy'] == 120 and report['output_tokens'] == 7
            assert report['native_session_id'] != session.sid
            bound = {'execution_id': execution, 'generation': 1, 'binding': session.binding}
            with pytest.raises(HostError, match='binding'):
                await rig.client.acall('antigravity', operation='context', **{**bound, 'binding': 'x' * 48})
            with pytest.raises(HostError, match='generation'):
                await rig.client.acall('antigravity', operation='context', **{**bound, 'generation': 2})
            # An actual native Stop supplies the later empty task/wake evidence.
            payload = {**session.last_hook_reference, 'hookEventName': 'Stop', 'executionNum': 1,
                       'fullyIdle': True, 'terminationReason': 'NO_TOOL_CALL', 'error': ''}
            answer = await rig.client.acall('antigravity', operation='_hook', **bound,
                                           raw=json.dumps(payload), instance_id='completion fixture callback')
            assert json.loads(answer['response_text']) == {}
            assert settled_state(rig.host.antigravity, execution)['phase'] == 'done'
            # A second fresh worker accepts only SDK data, never an explicit-input witness.
            _, injected = await rig.launch()
            second_mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=injected.record['execution_id'],
                                  generation=1, message_uuid=second_mid, original='SDK only', submitted='SDK only')
            await until(lambda: rig.host.store.agy_get('receipt', injected.sid, second_mid).get('responded'))
            unacknowledged = rig.host.store.agy_get('receipt', injected.sid, second_mid)
            assert not unacknowledged['consumed'] and not unacknowledged['completed']
            # P2 §3.3 rule 8 (U5): accepted unresolved pending input reads waiting, never done.
            assert settled_state(rig.host.antigravity, injected.record['execution_id'])['phase'] == 'waiting'
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_lost_native_reply_is_never_replayed(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            facts = {'execution_id': session.record['execution_id'], 'generation': 1,
                     'message_uuid': str(uuid.uuid4()), 'original': 'lost reply', 'submitted': 'lost reply'}
            await rig.client.acall('antigravity', operation='send', **facts)
            await until(lambda: session.record.get('fully_idle') is True)
            before = Path(session.record['run_dir'], 'stdin.bin').read_bytes()
            again = await rig.client.acall('antigravity', operation='send', **facts)
            assert not again['completed'] and not again['responded']
            assert Path(session.record['run_dir'], 'stdin.bin').read_bytes() == before
            # P2 rev 2.6 row 10 / RECON class 5: idle own_turn + active_response reads waiting (QUIET stalled bound).
            assert settled_state(rig.host.antigravity, session.record['execution_id'])['phase'] == 'waiting'
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_existing_host_and_backend_isolation(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            health = await rig.client.acall('health')
            assert health['antigravity']['backfill']['failures'] == 0 and health['seat_interface'] == 1
            assert health['antigravity']['observer']['worker'] in ('running', 'starting')
            assert health['antigravity_interface'] == 1 and 'antigravity' in health['implemented']
            assert rig.host.store.sessions() == [] and rig.host.store.cached_sessions() == []
            assert list(rig.host.store.records_by_key()) == []
            assert session.sid not in rig.host.sessions
            assert not any(key in session.record for key in ('native_uuid', 'opencode_session_id'))
            assert session.record['account']['label'].startswith('neon:')
            assert await rig.client.acall('list', all=True) == []
            rows = (await rig.client.acall('antigravity', operation='list', socket='[ap:SOCKET]'))['rows']
            assert [row['execution_id'] for row in rows] == [session.record['execution_id']]
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            assert await rig.client.acall('antigravity', operation='state',
                                          execution_id='agy-' + str(uuid.uuid4())) is None
            with pytest.raises(HostError):
                publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
                await rig.client.acall('antigravity', operation='state', execution_id=session.record['native_session_id'])
            # Any accidental shared reconstruct call is backend-routed, never Claude-shaped.
            snapshot = copy.deepcopy(session.record)
            rig.host.reconstruct(snapshot)
            assert rig.host.store.agy_get('execution', session.sid)['owner'] == 'unknown'
            assert rig.host.store.sessions() == []
            session.save()
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_no_extra_operating_policy(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch(context_target=.01)
            assert session.record['setup_complete']  # An advisory target never refuses useful work.
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=session.record['execution_id'],
                                  generation=1, message_uuid=mid, original='ordinary work', submitted='ordinary work')
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('completed'))
            state = settled_state(rig.host.antigravity, session.record['execution_id'])
            assert state['phase'] == 'done'
            assert state['delivery']['required_incomplete'] is False
            assert state['delivery']['incomplete_result_ids'] == []
            assert state['work']['own_turn'] == 'idle' and state['work']['tasks']['items'] == []
            assert state['usage']['input_tokens'] == 100 and state['usage']['cache_read_tokens'] == 20
            assert state['usage']['output_tokens'] == 7 and state['usage']['qualified']
            assert session.record['context_target'] == .01
            assert not hasattr(session, 'turn_deadline')
            assert not hasattr(session, 'quota_reserve')
            assert {'fork', 'resume', 'load'} <= set(health_operations(rig.host))
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_absent_hooks_are_visible_without_a_hook_reporting_its_failure(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=session.record['execution_id'],
                                  generation=1, message_uuid=mid, original='no hooks', submitted='no hooks')
            await until(lambda: rig.host.store.agy_get('receipt', session.sid, mid).get('responded'))
            state = settled_state(rig.host.antigravity, session.record['execution_id'])
            # P2 §3.7 row 5 & rev 2.6 row 16: absent Stop leaves work coverage unknown (rule 9 before rule 10 faults).
            assert state['phase'] == 'unknown'
            assert state['hook_coverage']['state'] == 'incomplete'
            assert 'Stop' in state['hook_coverage']['missing']
            assert state['delivery']['required_incomplete']
            assert rig.host.store.agy_records('result', session.sid)[0]['state'] == 'incomplete'  # proofs stay in the result records
            # No hook ever arrived, so the card's context report (part 1 R2, §5.5) has no observed transcript: no occupancy.
            assert state['context'].get('occupancy') is None and not state['context']['ok']
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_callback_response_ownership_and_emission_are_not_acceptance(tmp_path, recording_pure):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            bound = {'execution_id': session.record['execution_id'], 'generation': 1, 'binding': session.binding}
            payload = post(tmp_path, session.record)
            prefix = [{'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                       'content': 'fixture input'}, model_row(1)]
            source_at(tmp_path, session.record, prefix)
            first = await rig.client.acall('antigravity', operation='_hook', **bound,
                                          raw=json.dumps(payload), instance_id='post callback')
            assert 'retained, not yet delivered' in json.loads(first['response_text'])['overwriteResult']
            with Path(payload['transcriptPath']).open('ab') as file:
                file.write((json.dumps({'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                                        'content': 'fixture native pointer'}) + '\n').encode())
            pre = {key: value for key, value in payload.items() if key not in ('toolCall', 'result', 'error', 'stepIdx')}
            pre.update(hookEventName='PreInvocation', initialNumSteps=3, invocationNum=1)
            raw = json.dumps(pre)
            planned = await rig.client.acall('antigravity', operation='_hook', **bound,
                                            raw=raw, instance_id='first response owner')
            assert json.loads(planned['response_text'])['injectSteps']
            again = await rig.client.acall('antigravity', operation='_hook', **bound,
                                          raw=raw, instance_id='first response owner')
            assert again == planned
            duplicate = await rig.client.acall('antigravity', operation='_hook', **bound,
                                              raw=raw, instance_id='another callback process')
            assert duplicate['duplicate_response_owner'] and duplicate['response_text'] == '{}'
            assert len(rig.host.store.agy_records('batch', session.sid)) == 1
            emitted = await rig.client.acall('antigravity', operation='_hook_emitted', **bound,
                callback_id=planned['callback_id'], instance_id='first response owner',
                response_sha256=hashlib.sha256(planned['response_text'].encode()).hexdigest())
            assert emitted == {'emitted': True, 'native_acceptance': False}
            assert session.delivery.results()[0]['state'] == 'emitted'
            assert not session.delivery.results()[0].get('delivered_at_invocation')
        finally:
            await rig.finish()
    asyncio.run(scenario())


@pytest.mark.parametrize('fault', ['missing manifest', 'malformed chunks', 'missing origin'])
@pytest.mark.parametrize('phase', ['preparation', 'reconciliation'])
def test_missing_or_malformed_manifest_is_reported_per_result(tmp_path, fault, phase):
    """Production hook's pre-event reconciliation and prepare both preserve valid neighbors."""
    async def scenario():
        store = Store(tmp_path / 'metadata-store')
        try:
            record = record_at(tmp_path)
            record.update(state='ready', own_turn='running', tasks={'coverage': 'complete', 'items': []})
            runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
            session = Native(runtime, record, None, None)
            session.binding = 'private metadata test binding'
            record['context_binding_hash'] = sha(session.binding.encode())
            runtime.sessions[record['host_uuid']] = session
            prefix = [
                {'step_index': 0, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'USER_EXPLICIT',
                 'content': 'synthetic task'}, model_row(1),
                {'step_index': 2, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                 'content': 'first retained pointer'},
                {'step_index': 3, 'status': 'DONE', 'type': 'GENERIC', 'source': 'MODEL',
                 'content': 'second retained pointer'},
            ]
            reference = source_at(tmp_path, record, prefix)
            session.last_hook_reference = reference
            session.delivery.retain(post(tmp_path, record, b'a' * 14000, call='bad call', step=2), 0)
            session.delivery.retain(post(tmp_path, record, b'b' * 14000, call='good call', step=3), 0)
            bad, good = session.delivery.results()
            session.save()

            def corrupt():
                current = store.agy_get('result', session.sid, bad['result_id'])
                if fault == 'missing manifest':
                    current.pop('manifest')
                elif fault == 'malformed chunks':
                    current['manifest']['chunks'] = {'not': 'a chunk list'}
                else:
                    current.pop('tool_name')
                session.delivery.put(current)

            if phase == 'preparation':
                corrupt()
            pre = {**reference, 'hookEventName': 'PreInvocation', 'initialNumSteps': 4, 'invocationNum': 1}
            planned = await runtime.hook(execution_id=record['execution_id'], generation=1,
                                         binding=session.binding, raw=json.dumps(pre), instance_id='prepare metadata')
            response = json.loads(planned['response_text'])
            assert response.get('injectSteps'), {
                'response': planned, 'results': session.delivery.results(),
                'source': session.transcript.source(), 'hooks': store.agy_records('hook', session.sid)}
            planned_ids = [json.loads(item['userMessage'].split('\n', 2)[1])['r']
                           for item in response['injectSteps']]
            expected_ids = {good['result_id']} if phase == 'preparation' else {bad['result_id'], good['result_id']}
            assert set(planned_ids) == expected_ids
            if phase == 'reconciliation':
                corrupt()
            suffix = [
                {'step_index': i, 'status': 'DONE', 'type': 'USER_INPUT', 'source': 'SYSTEM_SDK',
                 'content': item['userMessage']} for i, item in enumerate(response['injectSteps'], 4)]
            invocation = 4 + len(suffix)
            # Preserve the committed prefix and append actual fixture input frames, not new plans.
            with Path(reference['transcriptPath']).open('ab') as file:
                file.write(b''.join((json.dumps(row) + '\n').encode() for row in [*suffix, model_row(invocation)]))
            after = {**reference, 'hookEventName': 'PostInvocation', 'initialNumSteps': invocation, 'invocationNum': 1}
            await runtime.hook(execution_id=record['execution_id'], generation=1, binding=session.binding,
                               raw=json.dumps(after), instance_id='reconcile metadata')
            bad_now = store.agy_get('result', session.sid, bad['result_id'])
            good_now = store.agy_get('result', session.sid, good['result_id'])
            assert bad_now['state'] == 'incomplete' and bad_now['residency'] == 'unknown'
            assert bad_now['reason'].startswith('delivery metadata unavailable: ')
            assert ('committed chunk manifest is missing' if fault == 'missing manifest' else
                    'invalid committed chunk manifest') in bad_now['reason']
            assert good_now['state'] == 'delivered' and good_now['proof']['delivered']
            assert good_now['proof']['reconstructed_sha256'] == sha(b'b' * 14000)
            compact = session.delivery.report(compact=True)
            assert compact['required_incomplete'] and not compact['complete']
            assert compact['incomplete_result_ids'] == [bad['result_id']]
            assert compact['results'][0]['reason'] == bad_now['reason'] and 'proof' not in compact['results'][0]
            hooks = store.agy_records('hook', session.sid)
            assert all(hook['state'] == 'observed' for hook in hooks), hooks
        finally:
            store.db.close()
    asyncio.run(scenario())


def test_one_workflowy_injector_preserves_eager_and_lazy_lexical_arguments(tmp_path):
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            session.capability = {'protocol': 1, 'instance_id': 'fixture daemon'}
            bound = {'execution_id': session.record['execution_id'], 'generation': 1, 'binding': session.binding}
            native = session.record['native_session_id']
            input_raw = '{"verb":"read","params":{"wide":123456789012345678901234567890,"fraction":2.30e-9}}'
            for index, lazy in enumerate((False, True)):
                arguments = ('{"ServerName":"workflowy","ToolName":"node","Arguments":' + input_raw + '}') if lazy else input_raw
                raw = ('{"hookEventName":"PreToolUse","conversationId":' + json.dumps(native) +
                       ',"toolCall":{"id":"call' + str(index) + '","name":' +
                       json.dumps('call_mcp_tool' if lazy else 'mcp_workflowy_node') +
                       ',"args":' + arguments + '},"stepIdx":2}')
                response = await rig.client.acall('antigravity', operation='_hook', **bound,
                                                  raw=raw, instance_id='lexical callback ' + str(index))
                text = response['response_text']
                assert '"wide":123456789012345678901234567890' in text and '"fraction":2.30e-9' in text
                parsed = json.loads(text)
                params = parsed['overwrite']['Arguments']['params'] if lazy else parsed['overwrite']['params']
                assert params['_nexus']['protocol'] == 1 and params['_nexus']['intent'] == 'invoke'
                same = await rig.client.acall('antigravity', operation='_hook', **bound,
                                             raw=raw, instance_id='lexical callback ' + str(index))
                assert same == response
            rows = rig.host.store.agy_records('call', session.sid)
            assert len({row['invocation']['invocation_id'] for row in rows}) == 2
            post_payload = {'hookEventName': 'PostToolUse', 'conversationId': native, 'stepIdx': 2,
                            'toolCall': {'id': rows[0]['tool_call_id'], 'name': rows[0]['tool_name'],
                                         'args': rows[0]['tool_args']},
                            'result': '{"success":true,"operation":"node.read","data":"small fixture"}', 'error': ''}
            await rig.client.acall('antigravity', operation='_hook', **bound,
                                  raw=json.dumps(post_payload), instance_id='completed lexical call')
            persisted = rig.host.store.agy_get('call', session.sid, rows[0]['tool_call_id'])
            assert persisted['invocation']['state'] == 'resolved'
            assert persisted['invocation']['invocation_id'] == rows[0]['invocation']['invocation_id']
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_smoke_driver_uses_only_ordinary_commands_and_never_repeats_quick(tmp_path):
    import oc_agy_worker_smoke
    from types import SimpleNamespace
    execution = 'agy-' + str(uuid.uuid4())
    evidence = tmp_path / 'evidence'
    manifest = tmp_path / 'manifest.json'
    assert hashlib.sha256(PREPARED_SMOKE_MANIFEST).hexdigest() == (
        'ec64629cef390fc7df4f83b3e808fe607793a59a8292b2f007d5151eddd46bd1')
    prepared = json.loads(PREPARED_SMOKE_MANIFEST)
    private = copy.deepcopy(prepared)
    private['scratch_root'] = str(tmp_path)
    private['file'] = str(tmp_path / 'task.txt')
    private['file_effect']['path'] = private['file']
    private['evidence_root'] = str(evidence)
    assert private['read_pair_once'] and private['read_pair'] == prepared['read_pair']
    assert private['file_effect']['expected_prefix'] == prepared['file_effect']['expected_prefix']
    manifest.write_text(json.dumps(private))
    commands = []

    import oc_receipt
    def invoke(argv, **kwargs):
        commands.append(argv)
        if 'quick' in argv:
            assert '--json' in argv
            out = execution + '\n' + oc_receipt.format_receipt(oc_receipt.build_receipt(
                'ok', session=execution, socket=private['socket'], agent=private['agent'],
                allocation='created', ignited=True)) + '\n'
        else:
            out = execution + '\n'
        return SimpleNamespace(returncode=2 if 'wait' in argv else 0,
                               stdout=out.encode(), stderr=b'')

    assert oc_agy_worker_smoke.run(manifest, invoke=invoke) == 2
    assert oc_agy_worker_smoke.run(manifest, invoke=invoke) == 2
    assert [command[3] for command in commands].count('quick') == 1
    assert all(command[:3] == ['bash', str(oc_agy_worker_smoke.SCRIPTS / 'oc.sh'), 'seat'] for command in commands)
    assert [command[3] for command in commands] == ['quick', 'info', 'socket', 'wait', 'info', 'socket', 'wait']
    state = json.loads((evidence / 'MOU3W0-phase1-smoke-001-driver.json').read_text())
    assert state['execution_id'] == execution and state['last_wait_exit'] == 2
    assert all(Path(command['stdout']).is_file() for command in state['commands'])


def test_bootstrap_snapshot_excludes_bearer_and_generation_capability():
    from claude_headless.antigravity import _redacted
    secret, binding = 'fixture broker bearer', 'fixture private generation capability'
    frame = {'params': {'mcpServers': [
        {'name': 'workflowy', 'headers': [{'name': 'Authorization', 'value': secret}]},
        {'name': 'context', 'env': [{'name': 'AGY_CONTEXT_BINDING', 'value': binding}]}],
        '_meta': {'antigravity': {'systemPrompt': {'append': 'whole unchanged fixture doctrine'}}}}}
    redacted = _redacted(frame)
    assert secret not in json.dumps(redacted) and binding not in json.dumps(redacted)
    assert redacted['params']['_meta'] == frame['params']['_meta']
    assert frame['params']['mcpServers'][0]['headers'][0]['value'] == secret


def test_native_launch_reuses_broker_binding_without_parent_or_api_identity(tmp_path, monkeypatch):
    from claude_headless import antigravity, launch
    binary = tmp_path / 'official-cli-fixture'
    binary.write_bytes(b'official binary identity fixture')
    monkeypatch.setattr(antigravity, 'CLI', str(binary))
    monkeypatch.setattr(launch, 'resolve_workflowy_endpoint', lambda: {
        'url': 'http://127.0.0.1:8766/mcp', 'source': 'fixture gateway'})
    monkeypatch.setattr(launch, '_resolve_bearer', lambda env: 'fixture broker token')
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'another runtime caller')
    monkeypatch.setenv('CC_CONTEXT_BINDING', 'another runtime binding')
    monkeypatch.setenv('GEMINI_API_KEY', 'an API fallback that must not propagate')
    monkeypatch.setenv('GOOGLE_GENAI_USE_VERTEXAI', 'true')
    record = record_at(tmp_path)
    record['host_socket'] = str(tmp_path / 'host.sock')
    config = antigravity.build_launch(record, 'this generation binding')
    assert config['argv'] == [str(binary), 'acp', '--process-per-session', '--dangerously-skip-permissions',
                              '--log-file', str(Path(record['run_dir']) / 'native-acp.log')]
    assert config['safe']['native_log_path'] == config['argv'][-1]
    assert config['env']['AGY_CONTEXT_EXECUTION_ID'] == record['execution_id']
    assert config['env']['AGY_CONTEXT_BINDING'] == 'this generation binding'
    for name in ('OPENCODE_SESSION_ID', 'CC_CONTEXT_BINDING', 'GEMINI_API_KEY', 'GOOGLE_GENAI_USE_VERTEXAI'):
        assert name not in config['env'] and name in config['safe']['removed_env_names']
    assert 'fixture broker token' not in json.dumps(config['safe'])
    assert config['mcp_servers'][0]['headers'][0]['value'] == 'Bearer fixture broker token'
    assert config['mcp_servers'][1]['name'] == 'context'
    assert config['env']['AGY_CLI_AUTO_COMPACT_OVERRIDE'] == '100%'


def health_operations(host):
    return host.antigravity.health()['antigravity_operations']


def test_p22_2th7e9_three_window_regression(tmp_path, monkeypatch, capsys):
    """Mandatory P22 [ap:2TH7E9] 3-window regression:
    Window 1: GENERIC/MODEL/RUNNING tail + compacted delivery -> running + delivery_attention=True.
    Window 2: PLANNER_RESPONSE + Stop(fullyIdle=False) + compacted delivery (NO manage_task(list)) ->
      Runtime.hook('Stop') runs reconcile_background_tasks AFTER handler -> record.tasks has task-110 ->
      phase, seat_turn.turn_end, oc.sh seat state --json (exit 0, 1 JSON line, ZERO Contract C receipt),
      oc.sh seat info (Line 1 waiting), and Meta._reading ALL report waiting.
    Window 3: SYSTEM_MESSAGE finished -> Runtime.state() clears task-110, sets wake_pending=True -> waiting
      (Runtime.card() also waiting) -> PreInvocation -> running -> Stop(fullyIdle=True) + end_turn ->
      attention on compacted delivery or done when clean; oc_agy.wait operates without _live_work."""
    import oc_agy
    import oc_seat
    import seat_turn
    from claude_headless.antigravity import Native, Runtime, work_status as agy_status, sha
    from engine.meta import _antigravity_row, _reading

    store = Store(tmp_path / 'store')
    try:
        native_id = '11111111-2222-4333-8444-555555555555'
        record = record_at(tmp_path, native=native_id)
        mid = str(uuid.uuid4())
        boundary = oc_landing.result_boundary(record['execution_id'], '[ap:SOCK22]', mid)
        record.update(
            state='ready', setup_complete=True, own_turn='running', active_response='rpc-1',
            tasks={'coverage': 'unknown', 'items': []}, wake_pending=False, fully_idle=None,
            pending_inputs=[mid], pending_message_uuids=[mid], last_input_uuid=mid,
            context_binding_hash=sha(b'bind-2th7e9'),
            socket='[ap:SOCK22]', labels={'result_boundary': json.dumps(boundary)},
            hook_coverage={'state': 'observed', 'counts': {'PreInvocation': 1}},
        )
        prefix = [
            {'step_index': 0, 'status': 'DONE', 'source': 'USER_EXPLICIT', 'type': 'USER_INPUT', 'content': 'start'},
            model_row(1),
        ]
        payload = source_at(tmp_path, record, prefix)
        transcript, delivery = Transcript(store, record), Delivery(store, record)
        source = transcript.observe(payload)
        # Retain + mark a current-turn required delivery compacted (the 2TH7E9 condition)
        delivery.retain(post(tmp_path, record, b'large workflowy note', step=1), 1)
        res = delivery.results()[0]
        res.update(state='compacted', reason='native checkpoint changed residency')
        delivery.put(res)
        receipt = {'generation': 1, 'message_uuid': mid, 'submitted': 'start',
                   'native_before_step': -1, 'responded': False}
        store.agy_put('receipt', record['host_uuid'], receipt, mid)

        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
        session = Native(runtime, record, None, None)
        session.binding = 'bind-2th7e9'
        session.last_hook_reference = payload
        runtime.sessions[record['host_uuid']] = session
        session.save()

        # Window 1: GENERIC/MODEL/RUNNING tail (task-2) before PLANNER_RESPONSE at step 3
        bg_rows = background_rows()
        task_id = f'{native_id}/task-2'
        start_row = {
            **bg_rows[17], 'step_index': 2,
            'content': bg_rows[17]['content']
            .replace('00000000-0000-4000-8000-000000000001/task-17', task_id),
        }
        source_at(tmp_path, record, [*prefix, start_row])
        w1 = observe_then_read(runtime, session)
        assert w1['phase'] == 'running' and w1['delivery_attention'] is True

        # Window 2: PLANNER_RESPONSE at step 3 + Stop(fullyIdle=False); agent NEVER called manage_task(list)
        planner_row = model_row(3, content='waiting on background task')
        source_at(tmp_path, record, [*prefix, start_row, planner_row])
        stop_payload = {
            **payload, 'hookEventName': 'Stop', 'fullyIdle': False,
        }
        asyncio.run(runtime.hook(
            execution_id=record['execution_id'], generation=1, binding='bind-2th7e9',
            raw=json.dumps(stop_payload), instance_id='stop-w2',
        ))
        assert any(it.get('id') == task_id for it in record['tasks']['items'])
        # P2 rev 2.6 row 10: active_response opens episode, never turn.state; idle own_turn with background work waits.
        assert record.get('active_response')
        assert agy_status(record, delivery.report())['phase'] == 'waiting'

        class OfflineHost:
            health = {'antigravity_interface': 1}
            def call(self, method, **params):
                assert method == 'antigravity'
                op = params.pop('operation')
                if op == 'state':
                    return observe_then_read(runtime, session)
                if op == 'context':
                    return {'ok': False, 'reason': 'fixture'}
                raise AssertionError(op)

        monkeypatch.setattr(oc_agy, 'connect', lambda **kw: OfflineHost())
        turn_w2 = seat_turn.turn_end(record['execution_id'], host=OfflineHost())
        assert (turn_w2.phase, turn_w2.live, turn_w2.owner, turn_w2.delivery_attention) == (
            'waiting', True, 'owned', True)

        capsys.readouterr()
        assert oc_seat.main(['state', record['execution_id'], '--json']) == 0
        out_lines = [l for l in capsys.readouterr().out.splitlines() if l.strip()]
        assert len(out_lines) == 1
        doc = json.loads(out_lines[0])
        assert (doc['schema'], doc['phase'], doc['live'], doc['owner'], doc['delivery_attention']) == (
            'seat-state/1', 'waiting', True, 'owned', True)

        assert oc_seat.main(['info', record['execution_id']]) == 0
        info_out = capsys.readouterr().out
        assert info_out.splitlines()[0].startswith(f"⏳ {record['execution_id']} · waiting · live")

        card_w2 = stored(runtime, 'select', by='execution_id', value=record['execution_id'])['rows'][0]
        assert card_w2['phase'] == 'waiting' and card_w2['delivery_attention'] is True
        meta_row_w2 = _antigravity_row(card_w2)
        assert _reading(meta_row_w2).value == 'waiting'

        # Window 3: SYSTEM_MESSAGE completion arrives before wake-up PreInvocation
        comp_row = {
            **bg_rows[20], 'step_index': 4,
            'content': bg_rows[20]['content']
            .replace('00000000-0000-4000-8000-000000000001/task-17', task_id),
        }
        source_at(tmp_path, record, [*prefix, start_row, planner_row, comp_row])
        w3 = observe_then_read(runtime, session)
        assert w3['phase'] == 'waiting' and w3['wake_pending'] is True
        assert not any(it.get('id') == task_id for it in w3['tasks']['items'])
        # Stored card also returns waiting (reconcile persisted wake_pending; active_response stays open episode).
        session.save()
        assert stored(runtime, 'select', by='execution_id', value=record['execution_id'])['rows'][0]['phase'] == 'waiting'

        # Wake-up PreInvocation flips to running
        pre_payload = {**payload, 'hookEventName': 'PreInvocation', 'invocationNum': 2}
        asyncio.run(runtime.hook(
            execution_id=record['execution_id'], generation=1, binding='bind-2th7e9',
            raw=json.dumps(pre_payload), instance_id='pre-w3',
        ))
        assert settled_state(runtime, record['execution_id'])['phase'] == 'running'

        # Wake-up finishes: Stop(fullyIdle=True) + end_turn -> attention while delivery compacted
        wake_planner = model_row(5, content='final after wake')
        source_at(tmp_path, record, [*prefix, start_row, planner_row, comp_row, wake_planner])
        stop_final = {**payload, 'hookEventName': 'Stop', 'fullyIdle': True}
        asyncio.run(runtime.hook(
            execution_id=record['execution_id'], generation=1, binding='bind-2th7e9',
            raw=json.dumps(stop_final), instance_id='stop-final',
        ))
        record.update(active_response=None, final_response={'stopReason': 'end_turn'},
                      pending_inputs=[], pending_message_uuids=[])
        rec_rcpt = store.agy_get('receipt', record['host_uuid'], mid)
        rec_rcpt['responded'] = True
        store.agy_put('receipt', record['host_uuid'], rec_rcpt, mid)
        session.save()
        assert observe_then_read(runtime, session)['phase'] == 'attention'
        assert oc_agy.wait(record['execution_id'], host=OfflineHost(), max_s=0, out=lambda _: None) == 4

        # With clean delivery -> done
        res = delivery.results()[0]
        res.update(state='delivered', reason='clean')
        delivery.put(res)
        assert settled_state(runtime, record['execution_id'])['phase'] == 'done'
    finally:
        store.db.close()


def test_p22_manage_task_terminal_and_protocol_unknown_precedence(tmp_path):
    """manage_task kill/status/list terminal handling + protocol_unknown_reason/unverified choices precedence."""
    from claude_headless.antigravity import Native, Runtime, work_status as agy_status
    store = Store(tmp_path / 'store')
    try:
        record = record_at(tmp_path)
        record.update(
            state='ready', setup_complete=True, own_turn='idle', active_response=None,
            tasks={'coverage': 'complete', 'items': [
                {'id': 't1', 'state': 'running'}, {'id': 't2', 'state': 'running'},
            ]},
            wake_pending=False, fully_idle=True, pending_inputs=[],
            final_response={'stopReason': 'end_turn'},
        )
        runtime = Runtime(SimpleNamespace(store=store, changed=asyncio.Event(), syncer=None))
        session = Native(runtime, record, None, None)

        # kill removes t1
        session.observe_other_boundary({
            'hookEventName': 'PostToolUse',
            'toolCall': {'name': 'manage_task', 'args': {'Action': 'kill', 'TaskId': 't1'}},
            'result': json.dumps({'taskId': 't1', 'status': 'KILLED'}),
        }, 'cursor-1')
        assert [it['id'] for it in record['tasks']['items']] == ['t2']

        # status with non-terminal RUNNING stays fail-closed coverage='unknown'
        session.observe_other_boundary({
            'hookEventName': 'PostToolUse',
            'toolCall': {'name': 'manage_task', 'args': {'Action': 'status', 'TaskId': 't2'}},
            'result': json.dumps({'taskId': 't2', 'status': 'RUNNING'}),
        }, 'cursor-2')
        assert record['tasks']['coverage'] == 'unknown' and [it['id'] for it in record['tasks']['items']] == ['t2']

        # status with terminal COMPLETED clears t2
        session.observe_other_boundary({
            'hookEventName': 'PostToolUse',
            'toolCall': {'name': 'manage_task', 'args': {'Action': 'status', 'TaskId': 't2'}},
            'result': json.dumps({'taskId': 't2', 'status': 'COMPLETED'}),
        }, 'cursor-3')
        assert record['tasks']['items'] == []

        # list filters terminal rows and keeps only active ones
        session.observe_other_boundary({
            'hookEventName': 'PostToolUse',
            'toolCall': {'name': 'manage_task', 'args': {'Action': 'list'}},
            'result': json.dumps({'tasks': [
                {'id': 't3', 'status': 'FINISHED'},
                {'id': 't4', 'status': 'RUNNING'},
            ]}),
        }, 'cursor-4')
        assert record['tasks']['coverage'] == 'complete'
        assert [it['id'] for it in record['tasks']['items']] == ['t4']

        # P2 rev 2.6 (rows 11-14): protocol_unknown_reason is excluded from process.state='starting' and maps to
        # uncertain_input (attention when idle, unknown when own_turn='starting'); explicit fully_idle=False is never
        # overridden to idle (waiting); post-setup unverified choices map to choices_unverified (attention).
        clean_delivery = {'results': [], 'complete': True, 'required_incomplete': False, 'observation_pending': False}
        rec_proto = {**record, 'protocol_unknown_reason': 'transient frame', 'tasks': {'coverage': 'complete', 'items': []}}
        assert agy_status({**rec_proto, 'own_turn': 'running'}, clean_delivery)['phase'] == 'running'
        assert agy_status({**rec_proto, 'own_turn': 'idle', 'wake_pending': True}, clean_delivery)['phase'] == 'waiting'
        assert agy_status({**rec_proto, 'own_turn': 'idle', 'wake_pending': False}, clean_delivery)['phase'] == 'attention'
        assert agy_status({**rec_proto, 'state': 'starting', 'own_turn': 'idle'}, clean_delivery)['phase'] == 'attention'
        assert agy_status({**rec_proto, 'state': 'starting', 'own_turn': 'starting'}, clean_delivery)['phase'] == 'unknown'

        rec_unv = {**record, 'choices': {'verified': False}, 'tasks': {'coverage': 'complete', 'items': []}}
        assert agy_status({**rec_unv, 'own_turn': 'running'}, clean_delivery)['phase'] == 'running'
        assert agy_status({**rec_unv, 'own_turn': 'idle', 'fully_idle': False}, clean_delivery)['phase'] == 'waiting'
        assert agy_status({**rec_unv, 'own_turn': 'idle', 'fully_idle': True}, clean_delivery)['phase'] == 'attention'
    finally:
        store.db.close()
