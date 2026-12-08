"""P2 H4.1 production-path tests: unified Claude/Neon may_send, linearized Native.writer() pre-write
admission, multi-RPC active_responses tracking, task preservation, rollback safety, and exit/attach races.

All tests run offline against local in-process Host/Native/NativeSession fixtures (no real models,
no live host, no Workflowy calls).
"""
import asyncio
import copy
import json
from pathlib import Path
import time
import uuid

import pytest

import session_card
from claude_headless import antigravity, card_writer
from claude_headless.agy_delivery import canonical
from claude_headless.host import SendBusy
from test_agy_runtime import Harness, PEER, until
from test_claude_headless_supervision import cleanup as claude_cleanup, setup as claude_setup


MULTI_RPC_PEER = r'''
import json, os, pathlib, subprocess, sys, threading, time, uuid

native = str(uuid.uuid4())
root = pathlib.Path(os.environ["AGY_TEST_BRAIN"]) / native
transcript = root / ".system_generated/logs/transcript_full.jsonl"
transcript.parent.mkdir(parents=True)
gate_dir = pathlib.Path(os.environ["AGY_TEST_MULTI_GATE"])
step = 0
turn_no = 0
lock = threading.Lock()
values = {"model": "gemini-4-neon", "thought_level": "high"}
started_session = False


def emit(value):
    with lock:
        print(json.dumps(value, ensure_ascii=False), flush=True)


def options():
    return [{"id": key, "currentValue": value, "options": [
        {"value": item} for item in (["gemini-4-neon"] if key == "model" else ["high", "xhigh"])]}
        for key, value in values.items()]


def row(kind, source, content, *, status="DONE", **fields):
    global step
    with lock:
        item = dict(step_index=step, status=status, type=kind, source=source, content=content, **fields)
        with transcript.open("ab") as out:
            out.write((json.dumps(item, ensure_ascii=False) + "\n").encode())
        step += 1
        return step - 1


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


def wait_and_reply(rpc_id, tag, mode):
    go = gate_dir / f"reply_{tag}.go"
    while not go.exists():
        time.sleep(0.01)
    if mode == "error":
        emit({"jsonrpc": "2.0", "id": rpc_id, "error": {"code": -32000, "message": f"synthetic error for {tag}"}})
    else:
        emit({"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": "end_turn", "tag": tag}})


for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method == "initialize":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {
            "protocolVersion": 1, "agentInfo": {"version": "local multi-rpc peer"},
            "agentCapabilities": {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}}})
    elif method == "session/new":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"sessionId": native, "configOptions": options()}})
    elif method == "session/set_config_option":
        values[params["configId"]] = params["value"]
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "config_option_update", "configOptions": options()}}})
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"configOptions": options()}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        parts = text.split(":")
        tag = parts[0]
        mode = parts[1] if len(parts) > 1 else "ok"
        no_stop = "nostop" in parts[2:]
        row("USER_INPUT", "USER_EXPLICIT", "<USER_REQUEST>\n" + text + "\n</USER_REQUEST>")
        if not started_session:
            hook("SessionStart")
            started_session = True
        hook("PreInvocation", initialNumSteps=step, invocationNum=turn_no)
        if tag == "m1":
            row("GENERIC", "MODEL",
                f"Created At: 2026-12-08T12:00:00Z\nTool is running as a background task with task id: {native}/task-1\n"
                f"Task Description: fixture bg.\nTask logs are available at: /tmp/fixture.log",
                status="RUNNING")
        row("PLANNER_RESPONSE", "MODEL", f"reply for {tag}", model="gemini-4-neon-xhigh",
            input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:00Z")
        hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_no)
        if not no_stop:
            hook("Stop", executionNum=turn_no, fullyIdle=False, terminationReason="NO_TOOL_CALL", error="")
        turn_no += 1
        (gate_dir / f"started_{tag}").write_text(str(frame["id"]))
        t = threading.Thread(target=wait_and_reply, args=(frame["id"], tag, mode), daemon=True)
        t.start()
    elif method == "session/close":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
    else:
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
'''


class MultiRpcHarness(Harness):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.peer.write_text(MULTI_RPC_PEER)
        self.gate_dir = tmp_path / 'multi-gates'
        self.gate_dir.mkdir(parents=True, exist_ok=True)

    def builder(self, record, binding):
        config = super().builder(record, binding)
        config['env']['AGY_TEST_MULTI_GATE'] = str(self.gate_dir)
        return config


def _fire_hook(host, session, event, **extra):
    payload = {
        'hookEventName': event,
        'conversationId': session.record['native_session_id'],
        'artifactDirectoryPath': str(Path(session.last_hook_reference['artifactDirectoryPath'])),
        'transcriptPath': str(Path(session.last_hook_reference['transcriptPath'])),
        'modelName': 'gemini-4-neon-xhigh',
        **extra,
    }
    return host.antigravity.hook(
        execution_id=session.record['execution_id'],
        generation=session.record['generation'],
        binding=session.binding,
        raw=json.dumps(payload),
        instance_id='test-hook-' + str(uuid.uuid4()),
    )


# ------------------------------------------------------------------ H4.1 Test 3: Claude NativeSession.send N1

def test_claude_native_session_send_delegates_only_if_idle_to_may_send(tmp_path, monkeypatch):
    """P2 H4.1 §3.3 / §4.13 N1: Claude NativeSession.send delegates only_if_idle=True exclusively to
    session_card.may_send(claude_card(...), only_if_idle=True), admits idle-turn background waits,
    and leaves Claude steer (only_if_idle=False) completely unchanged.

    Fails if NativeSession.send retains duplicate inline only_if_idle checks that bypass session_card.may_send,
    if claude_card misclassifies an idle primary turn with background tasks as in_progress, or if steer is blocked.
    """
    async def scenario():
        host, session, _clock = await claude_setup(tmp_path)
        try:
            # 1. Verify delegation: spy on session_card.may_send and confirm a monkeypatched refusal blocks send.
            seen_calls = []
            real_may_send = session_card.may_send

            def spy_may_send(card, *, only_if_idle=True, bg_prompt_supported=None):
                seen_calls.append((card.get('runtime'), only_if_idle))
                return real_may_send(card, only_if_idle=only_if_idle, bg_prompt_supported=bg_prompt_supported)

            monkeypatch.setattr(session_card, 'may_send', spy_may_send)

            # Busy own turn -> only_if_idle=True refuses SendBusy('own_turn'), writes nothing.
            session.update(primary_turn_open=True, native_session_state='running')
            stdin_before = (Path(session.record['run_dir']) / 'stdin.bin').read_bytes()
            mid_busy = str(uuid.uuid4())
            with pytest.raises(SendBusy) as busy_exc:
                await session.send(mid_busy, 'blocked', 'blocked', only_if_idle=True)
            assert busy_exc.value.reason == 'own_turn'
            assert ('claude', True) in seen_calls
            assert host.store.get('receipts', session.sid, mid_busy) is None
            assert (Path(session.record['run_dir']) / 'stdin.bin').read_bytes() == stdin_before

            # Claude steer (steer=True, only_if_idle=False) while primary_turn_open=True stays admitted (unchanged).
            mid_steer = str(uuid.uuid4())
            rec_steer = await session.send(mid_steer, 'steer text', 'steer text', steer=True, only_if_idle=False)
            assert rec_steer['status'] in ('accepted', 'written', 'acknowledged') and rec_steer['message_uuid'] == mid_steer
            session.pending.clear()
            session.update(pending_message_uuids=[])

            # 2. Prove delegation is the SOLE authority: override may_send to return 'retry' on an otherwise idle session.
            session.update(primary_turn_open=False, native_session_state='idle',
                           native_wake_pending=False, native_retry_active=False, background_tasks={})
            monkeypatch.setattr(session_card, 'may_send',
                                lambda card, *, only_if_idle=True, bg_prompt_supported=None: {
                                    'ok': False, 'code': 'retry', 'resume': False})
            mid_forced = str(uuid.uuid4())
            with pytest.raises(SendBusy) as forced_exc:
                await session.send(mid_forced, 'forced refuse', 'forced refuse', only_if_idle=True)
            assert forced_exc.value.reason == 'retry'
            assert host.store.get('receipts', session.sid, mid_forced) is None

            # Restore real may_send and verify idle-turn background wait ADMITS only_if_idle=True!
            monkeypatch.setattr(session_card, 'may_send', real_may_send)
            session.update(primary_turn_open=False, native_session_state='running',
                           background_tasks={'bg-task-1': {'status': 'running'}},
                           native_wake_pending=False, native_retry_active=False)
            mid_bg = str(uuid.uuid4())
            rec_bg = await session.send(mid_bg, 'during bg task', 'during bg task', only_if_idle=True)
            assert rec_bg['status'] in ('accepted', 'written', 'acknowledged') and rec_bg['message_uuid'] == mid_bg

            # Wake due & retry refuse via may_send with zero writes.
            session.pending.clear()
            session.update(pending_message_uuids=[], primary_turn_open=False, native_session_state='idle',
                           background_tasks={}, native_wake_pending=True, native_retry_active=False)
            with pytest.raises(SendBusy) as wake_exc:
                await session.send(str(uuid.uuid4()), 'w', 'w', only_if_idle=True)
            assert wake_exc.value.reason == 'wake_due'

            session.update(native_wake_pending=False, native_retry_active=True)
            with pytest.raises(SendBusy) as retry_exc:
                await session.send(str(uuid.uuid4()), 'r', 'r', only_if_idle=True)
            assert retry_exc.value.reason == 'retry'
        finally:
            await claude_cleanup(host)
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 4: multi-RPC both reply orders

@pytest.mark.parametrize('order', ['rpc1_then_rpc2', 'rpc2_then_rpc1'])
def test_multi_rpc_both_reply_orders_and_task_preservation(tmp_path, monkeypatch, order):
    """P2 H4.1 §5.3 rules 2 & 3 / §6: two consumed prompts M1 (seq=1) and M2 (seq=2) exercised in BOTH
    reply orders (rpc1 then rpc2, and rpc2 then rpc1).

    Fails if Native.send/on_commit wipes running tasks on M2 start, if prompt_response unconditionally sets
    active_response=None while a sibling RPC remains open, if the final_response_seq monotonic guard is removed,
    or if generation-wide prompt_hook_baseline is used instead of each RPC's own hook_baseline.
    """
    assert session_card.NEON_BG_PROMPT_SUPPORTED is True

    async def scenario():
        rig = MultiRpcHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            # M1 starts background task-1, finishes turn 1 with Stop(fullyIdle=False), holds rpc1 open.
            mid1 = str(uuid.uuid4())
            r1 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid1, original='m1:ok', submitted='m1:ok', only_if_idle=True)
            rpc1 = r1['rpc_id']
            await until(lambda: (rig.gate_dir / 'started_m1').exists()
                        and session.record.get('own_turn') == 'idle'
                        and session.record.get('fully_idle') is False
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('consumed') is True)
            assert rpc1 in session.record['active_responses']
            assert any(t.get('state') == 'running' for t in (session.record.get('tasks') or {}).get('items') or ())
            assert session.record['unconsumed_inputs'] == []

            # M2 admitted during bg wait via real Native.send(only_if_idle=True) -> Native.writer().
            mid2 = str(uuid.uuid4())
            r2 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid2, original='m2:ok', submitted='m2:ok', only_if_idle=True)
            rpc2 = r2['rpc_id']
            await until(lambda: (rig.gate_dir / 'started_m2').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('consumed') is True)

            # Running tasks survived M2 start; both RPCs tracked; C18 active_response mirror points to newest (rpc2).
            assert any(t.get('state') == 'running' for t in (session.record.get('tasks') or {}).get('items') or ())
            assert set(session.record['active_responses']) == {rpc1, rpc2}
            assert session.record['active_responses'][rpc1]['seq'] == 1
            assert session.record['active_responses'][rpc2]['seq'] == 2
            assert session.record['active_response'] == rpc2
            assert set(session.record['pending_inputs']) == {mid1, mid2}

            if order == 'rpc1_then_rpc2':
                (rig.gate_dir / 'reply_m1.go').write_text('go')
                await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('completed'))
                # Sibling rpc2 remains open and active_response stays non-None!
                assert set(session.record['active_responses']) == {rpc2}
                assert session.record['active_response'] == rpc2
                assert session.record['final_response'] == {'stopReason': 'end_turn', 'tag': 'm1'}
                assert session.record['final_response_seq'] == 1
                assert mid2 in session.record['pending_inputs']

                (rig.gate_dir / 'reply_m2.go').write_text('go')
                await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed'))
                assert session.record['active_responses'] == {}
                assert session.record['active_response'] is None
                assert session.record['final_response'] == {'stopReason': 'end_turn', 'tag': 'm2'}
                assert session.record['final_response_seq'] == 2
            else:
                (rig.gate_dir / 'reply_m2.go').write_text('go')
                await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed'))
                # Sibling rpc1 remains open, active_response stays non-None, final_response_seq == 2!
                assert set(session.record['active_responses']) == {rpc1}
                assert session.record['active_response'] == rpc1
                assert session.record['final_response'] == {'stopReason': 'end_turn', 'tag': 'm2'}
                assert session.record['final_response_seq'] == 2
                assert mid1 in session.record['pending_inputs']

                (rig.gate_dir / 'reply_m1.go').write_text('go')
                await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('completed'))
                assert session.record['active_responses'] == {}
                assert session.record['active_response'] is None
                # Late rpc1 reply MUST NOT overwrite rpc2's newer final_response!
                assert session.record['final_response'] == {'stopReason': 'end_turn', 'tag': 'm2'}
                assert session.record['final_response_seq'] == 2

            assert session.record['pending_inputs'] == []
            assert session.record['unconsumed_inputs'] == []
            assert session.record.get('terminal_error') is None

            # Verify per-RPC hook_baseline check: a subsequent prompt that receives NO Stop hook of its own
            # must flag missing=['Stop'] and own_turn='unknown' even though earlier prompts already had Stop hooks.
            mid3 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid3, original='m3:ok:nostop', submitted='m3:ok:nostop',
                                   only_if_idle=True)
            await until(lambda: (rig.gate_dir / 'started_m3').exists())
            (rig.gate_dir / 'reply_m3.go').write_text('go')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid3) or {}).get('responded'))
            assert 'Stop' in (session.record['hook_coverage'].get('missing') or [])
            assert session.record['own_turn'] == 'unknown'
        finally:
            await rig.finish()
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 5: one RPC fails, sibling succeeds

@pytest.mark.parametrize('failing', ['m1', 'm2'])
def test_multi_rpc_one_fails_sibling_succeeds(tmp_path, monkeypatch, failing):
    """P2 H4.1 §5.3 rule 3 / §6: when one concurrent RPC errors while its sibling succeeds (exercised for both
    rpc1 error + rpc2 end_turn and rpc2 error + rpc1 end_turn), terminal_error latches citing message_uuid/rpc_id
    without dropping the sibling from active_responses or wiping its running tasks.

    Fails if the error path clears active_responses wholesale, wipes tasks, skips latching terminal_error,
    or corrupts the sibling receipt's positive outcome.
    """
    assert session_card.NEON_BG_PROMPT_SUPPORTED is True

    async def scenario():
        rig = MultiRpcHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']
            mode1 = 'error' if failing == 'm1' else 'ok'
            mode2 = 'error' if failing == 'm2' else 'ok'

            mid1 = str(uuid.uuid4())
            r1 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid1, original=f'm1:{mode1}', submitted=f'm1:{mode1}',
                                        only_if_idle=True)
            rpc1 = r1['rpc_id']
            await until(lambda: (rig.gate_dir / 'started_m1').exists()
                        and session.record.get('own_turn') == 'idle'
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('consumed') is True)

            mid2 = str(uuid.uuid4())
            r2 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid2, original=f'm2:{mode2}', submitted=f'm2:{mode2}',
                                        only_if_idle=True)
            rpc2 = r2['rpc_id']
            await until(lambda: (rig.gate_dir / 'started_m2').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('consumed') is True)

            fail_tag, ok_tag = (failing, 'm2' if failing == 'm1' else 'm1')
            fail_mid, ok_mid = (mid1, mid2) if failing == 'm1' else (mid2, mid1)
            fail_rpc, ok_rpc = (rpc1, rpc2) if failing == 'm1' else (rpc2, rpc1)

            # Release failing RPC first: terminal_error latches, sibling stays active, running tasks intact!
            (rig.gate_dir / f'reply_{fail_tag}.go').write_text('go')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, fail_mid) or {}).get('responded'))
            err = session.record.get('terminal_error') or {}
            assert fail_mid in err.get('message', '') and fail_rpc in err.get('message', ''), err
            assert set(session.record['active_responses']) == {ok_rpc}
            assert session.record['active_response'] == ok_rpc
            assert any(t.get('state') == 'running' for t in (session.record.get('tasks') or {}).get('items') or ())
            fail_rec = rig.host.store.agy_get('receipt', session.sid, fail_mid)
            assert fail_rec.get('response_error') is not None and fail_rec.get('response') is None

            # Release succeeding sibling: sibling completes positively while terminal_error stays latched.
            (rig.gate_dir / f'reply_{ok_tag}.go').write_text('go')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, ok_mid) or {}).get('completed'))
            ok_rec = rig.host.store.agy_get('receipt', session.sid, ok_mid)
            assert ok_rec['response'] == {'stopReason': 'end_turn', 'tag': ok_tag}
            assert ok_rec.get('response_error') is None
            assert session.record['active_responses'] == {}
            assert session.record.get('terminal_error') is not None
        finally:
            await rig.finish()
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 6: wake race before deque & during durable

def test_wake_injected_before_writer_deque_and_during_writer_durable_refuses_pre_input(tmp_path, monkeypatch):
    """P2 H4.1 §5.3 rule 4 / §6: injecting Runtime.hook(PreInvocation) at BOTH (a) the self.writes scheduling
    interval before Native.writer() dequeues the item AND (b) inside Native.writer()'s final await self.durable()
    immediately before pre_write_gate() writes zero bytes to process.stdin, rolls back receipt and control to
    not admitted (write_intent=False, possible_write=False), leaves reconcile_receipts and last_input_uuid untouched,
    raises pre-input SendBusy('own_turn'), and allows exact-match retry once idle again.

    Fails if pre_write_gate runs before writer()'s final durable(), if an unguarded scheduling interval remains,
    or if reconcile_receipts omits the terminal non-admitted filter.
    """
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            # Seed one completed turn so last_hook_reference and last_input_uuid are populated.
            seed_mid = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=seed_mid, original='seed turn', submitted='seed turn',
                                   only_if_idle=True)
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, seed_mid) or {}).get('completed')
                        and session.record.get('own_turn') == 'idle')
            saved_last_input = session.record['last_input_uuid']
            assert saved_last_input == seed_mid

            # Spy on process.stdin.write to prove ZERO bytes of either refused prompt ever touch the pipe.
            written_frames = []
            orig_write = session.process.stdin.write

            def spy_write(data):
                written_frames.append(data)
                return orig_write(data)
            session.process.stdin.write = spy_write

            # --- Subcase (a): PreInvocation injected in the self.writes scheduling interval before deque ---
            mid_a = str(uuid.uuid4())
            orig_put_nowait = session.writes.put_nowait
            hook_a_fired = asyncio.Event()

            def intercept_put_nowait(item):
                # Schedule PreInvocation BEFORE Native.writer() resumes from writes.get().
                orig_put_nowait(item)
                if len(item) == 5:
                    session.record.update(own_turn='running', fully_idle=None,
                                          turn_started_by='runtime', turned_generation=1)
                    session.save()
                    hook_a_fired.set()

            session.writes.put_nowait = intercept_put_nowait
            written_before_a = len(written_frames)
            with pytest.raises(SendBusy) as exc_a:
                await session.send(1, mid_a, 'race A', 'race A', only_if_idle=True)
            session.writes.put_nowait = orig_put_nowait
            assert hook_a_fired.is_set()
            assert exc_a.value.reason == 'own_turn'
            assert len(written_frames) == written_before_a, 'refused prompt A wrote bytes to stdin!'
            rec_a = rig.host.store.agy_get('receipt', session.sid, mid_a)
            ctrl_a = rig.host.store.agy_get('control', session.sid, rec_a['rpc_id'])
            assert rec_a['status'] == 'not admitted' and rec_a['accepted'] is False and rec_a['admitted'] is False
            assert rec_a['write_intent'] is False and rec_a['written'] is False and rec_a['possible_write'] is False
            assert ctrl_a['status'] == 'not admitted' and ctrl_a['possible_write'] is False and ctrl_a['written'] is False
            assert session.record['last_input_uuid'] == saved_last_input
            assert mid_a not in session.record['pending_inputs'] and mid_a not in session.record['unconsumed_inputs']
            session.reconcile_receipts()
            assert mid_a not in session.record['pending_inputs'] and mid_a not in session.record['unconsumed_inputs']

            # Return to idle via real Stop(fullyIdle=True) hook.
            await _fire_hook(rig.host, session, 'Stop', executionNum=1, fullyIdle=True,
                             terminationReason='NO_TOOL_CALL', error='')
            assert session.record['own_turn'] == 'idle'

            # --- Subcase (b): Real Runtime.hook(PreInvocation) injected inside writer()'s final await durable() ---
            mid_b = str(uuid.uuid4())
            orig_durable = session.durable
            injected_b = False

            async def durable_with_wake():
                nonlocal injected_b
                await orig_durable()
                if not injected_b and session.writer_busy:
                    injected_b = True
                    await _fire_hook(rig.host, session, 'PreInvocation', initialNumSteps=99, invocationNum=2)

            session.durable = durable_with_wake
            written_before_b = len(written_frames)
            with pytest.raises(SendBusy) as exc_b:
                await session.send(1, mid_b, 'race B', 'race B', only_if_idle=True)
            session.durable = orig_durable
            assert injected_b is True
            assert exc_b.value.reason == 'own_turn'
            assert len(written_frames) == written_before_b, 'refused prompt B wrote bytes to stdin!'
            rec_b = rig.host.store.agy_get('receipt', session.sid, mid_b)
            ctrl_b = rig.host.store.agy_get('control', session.sid, rec_b['rpc_id'])
            assert rec_b['status'] == 'not admitted' and rec_b['accepted'] is False and rec_b['admitted'] is False
            assert rec_b['write_intent'] is False and rec_b['written'] is False and rec_b['possible_write'] is False
            assert ctrl_b['status'] == 'not admitted' and ctrl_b['possible_write'] is False and ctrl_b['written'] is False
            assert session.record['last_input_uuid'] == saved_last_input
            assert mid_b not in session.record['pending_inputs'] and mid_b not in session.record['unconsumed_inputs']
            session.reconcile_receipts()
            assert mid_b not in session.record['pending_inputs'] and mid_b not in session.record['unconsumed_inputs']

            # Exact-match retry of mid_b once idle again re-admits cleanly (C16)!
            await _fire_hook(rig.host, session, 'Stop', executionNum=2, fullyIdle=True,
                             terminationReason='NO_TOOL_CALL', error='')
            admitted_b = await session.send(1, mid_b, 'race B', 'race B', only_if_idle=True)
            assert admitted_b['admitted'] is True and admitted_b['message_uuid'] == mid_b
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid_b) or {}).get('completed'))
        finally:
            await rig.finish()
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 7: zero await between gate & stdin.write

def test_zero_await_between_pre_write_gate_and_stdin_write(tmp_path, monkeypatch):
    """P2 H4.1 §5.3 rule 4 / §6: pre_write_gate and process.stdin.write execute synchronously on the same
    event-loop turn with zero intervening callbacks.

    Fails if any await is introduced between pre_write_gate() and self.process.stdin.write(raw) in Native.writer().
    """
    async def scenario():
        rig = Harness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            loop = asyncio.get_running_loop()
            trace = []
            orig_blocker = antigravity.idle_blocker

            def instrumented_blocker(*args, **kwargs):
                if session.writer_busy:
                    trace.append('pre_write_gate')
                    loop.call_soon(trace.append, 'intervening_loop_tick')
                return orig_blocker(*args, **kwargs)

            orig_write = session.process.stdin.write

            def instrumented_write(data):
                if session.writer_busy and b'session/prompt' in data:
                    trace.append('stdin_write')
                return orig_write(data)

            monkeypatch.setattr(antigravity, 'idle_blocker', instrumented_blocker)
            session.process.stdin.write = instrumented_write

            mid = str(uuid.uuid4())
            await session.send(1, mid, 'same tick check', 'same tick check', only_if_idle=True)
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid) or {}).get('completed'))

            assert 'pre_write_gate' in trace and 'stdin_write' in trace, trace
            gate_idx = trace.index('pre_write_gate')
            assert trace[gate_idx:gate_idx + 2] == ['pre_write_gate', 'stdin_write'], (
                f'event-loop callback interleaved between pre_write_gate and stdin.write: {trace}'
            )
        finally:
            await rig.finish()
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 8: exit during durable & attach race

def test_exit_during_writer_durable_and_attach_between_commit_and_prompt_write(tmp_path):
    """P2 H4.1 §5.3 rules 4 & 5 / §6:
    (a) Native.exited firing during Native.writer()'s final await self.durable() for only_if_idle=True writes
        zero bytes, commits rollback (not admitted, write_intent=False, possible_write=False), raises pre-input
        SendBusy('gone'), and subsequent _attach to gen N+1 preserves that rollback (never turns it uncertain).
    (b) Native.exited + _attach to gen N+1 between commit and Native.prompt's self.rpc for only_if_idle=False
        marks gen N's receipt never written (write_intent=False), writes zero bytes, and never mutates gen N+1.

    Fails if pre_write_gate, Native.prompt's pre-rpc generation/owner guard, Native.exited's cancel, or
    Runtime._attach's terminal-refusal preservation is removed.
    """
    async def scenario():
        # --- Subcase (a): exit during writer's final durable() on only_if_idle=True ---
        (tmp_path / 'sub_a').mkdir()
        rig_a = Harness(tmp_path / 'sub_a')
        await rig_a.start()
        try:
            _, session = await rig_a.launch()
            mid_a = str(uuid.uuid4())
            written = []
            orig_write = session.process.stdin.write
            session.process.stdin.write = lambda data: (written.append(data), orig_write(data))[1]

            orig_durable = session.durable
            exited_fired = False

            async def durable_then_exit():
                nonlocal exited_fired
                await orig_durable()
                if not exited_fired and session.writer_busy:
                    exited_fired = True
                    # Kill the real peer process and close stdin during writer()'s final durable(),
                    # then let Native.exited release the owner lock cleanly!
                    session.process.terminate()
                    await session.process.wait()
                    session.process.stdin.close()
                    session.record.update(owner='gone', state='exited')
                    session.save()

            session.durable = durable_then_exit
            with pytest.raises(SendBusy) as exc:
                await session.send(1, mid_a, 'exit race A', 'exit race A', only_if_idle=True)
            assert exited_fired is True
            assert exc.value.reason == 'gone'
            assert written == [], f'expected zero bytes written on exit during durable(): {written}'
            rec_a = rig_a.host.store.agy_get('receipt', session.sid, mid_a)
            assert rec_a['status'] == 'not admitted' and rec_a['write_intent'] is False and rec_a['possible_write'] is False

            # Wait for real Native.exited to release the owner lock, then attach gen 2 via Runtime._attach
            # and verify gen 1's rolled-back receipt stays 'not admitted' (never overwritten to 'uncertain').
            await until(lambda: session.lock_fd is None and session.record.get('owner') == 'gone')
            await rig_a.host.antigravity._attach(mode='resume', execution_id=session.record['execution_id'])
            rec_a_after = rig_a.host.store.agy_get('receipt', session.sid, mid_a)
            assert rec_a_after['status'] == 'not admitted' and rec_a_after['write_intent'] is False
        finally:
            await rig_a.finish()

        # --- Subcase (b): exit + gen N+1 attach between commit and Native.prompt's self.rpc on only_if_idle=False ---
        (tmp_path / 'sub_b').mkdir()
        rig_b = Harness(tmp_path / 'sub_b')
        await rig_b.start()
        try:
            _, session = await rig_b.launch()
            # Hold ready cleared so Native.prompt pauses after Native.send commits and before self.rpc.
            session.ready.clear()
            written_b = []
            orig_write_b = session.process.stdin.write
            session.process.stdin.write = lambda data: (written_b.append(data), orig_write_b(data))[1]

            mid_b = str(uuid.uuid4())
            r_b = await session.send(1, mid_b, 'non-idle race B', 'non-idle race B', only_if_idle=False)
            assert r_b['accepted'] is True
            prompt_task = session.prompt_tasks[mid_b]
            await asyncio.sleep(0.02)  # let Native.prompt enter ready.wait()

            # Advance generation to N+1 (simulating exit + attach of gen 2) BEFORE releasing ready!
            session.record.update(
                generation=2, owner='owned', state='ready', own_turn='idle',
                active_responses={}, active_response=None, turned_generation=1,
            )
            session.save()
            session.ready.set()
            await asyncio.wait_for(prompt_task, timeout=5.0)

            # Gen 1's Native.prompt wrote ZERO bytes, marked receipt 'never written', and never mutated gen 2!
            assert written_b == [], f'stale gen-1 prompt wrote bytes after gen-2 attach: {written_b}'
            rec_b = rig_b.host.store.agy_get('receipt', session.sid, mid_b)
            assert rec_b['status'] == 'never written' and rec_b['write_intent'] is False and rec_b['written'] is False
            assert session.record['generation'] == 2
            assert session.record['own_turn'] == 'idle'
            assert session.record['active_responses'] == {}
            assert session.record['active_response'] is None
            assert session.record['turned_generation'] == 1
        finally:
            await rig_b.finish()
    asyncio.run(scenario())


# ------------------------------------------------------------------ H4.1 Test 9: rollback to scalar active_response

def test_rollback_to_scalar_active_response_with_two_open_rpcs():
    """P2 H4.1 §5.3 rule 2 / §6 (C18): simulates pre-H4 neon_card + prompt_response reading an H4.1 record
    that had two open RPCs (M1, M2 both in pending_inputs). After rpc1 replies and pre-H4 sets
    active_response=None while removing only M1, pending_inputs=[M2] keeps episode.state == 'open'
    (no false completed episode, no premature idle close, fail-closed may_send).

    Fails if pending_inputs drops M2 when M2 is admitted or when rpc1 completes.
    """
    from test_agy_feed import execution
    mid1, mid2 = str(uuid.uuid4()), str(uuid.uuid4())
    # Record left by H4.1 with two open RPCs (both M1 and M2 in pending_inputs).
    h41_record = execution(
        last_input_uuid=mid2,
        turned_generation=1,
        own_turn='idle',
        fully_idle=False,
        wake_pending=False,
        active_responses={
            'rpc-1': {'message_uuid': mid1, 'seq': 1, 'admitted_at': 10.0, 'hook_baseline': {}},
            'rpc-2': {'message_uuid': mid2, 'seq': 2, 'admitted_at': 11.0, 'hook_baseline': {}},
        },
        active_response='rpc-2',
        pending_inputs=[mid1, mid2],
        unconsumed_inputs=[],
        tasks={'coverage': 'complete', 'items': [{'id': 't1', 'generation': 1, 'state': 'running'}]},
        schedule_scan={'requests': {}, 'prefix_through': -1, 'live_from': 0},
        schedule_denied=[],
    )

    # Simulate rollback to pre-H4 code: ignores active_responses/unconsumed_inputs; rpc1 reply sets
    # active_response=None and drops ONLY M1 from pending_inputs.
    rolled_back = copy.deepcopy(h41_record)
    rolled_back.pop('active_responses', None)
    rolled_back.pop('unconsumed_inputs', None)
    rolled_back['active_response'] = None
    rolled_back['pending_inputs'] = [mid2]

    card = card_writer.neon_card(rolled_back, source={'prefix_ok': True, 'reconciled': True})
    assert card['episode']['state'] == 'open', card['episode']
    assert card['episode']['consumed'] is False
    assert card['work']['pending_inputs'] == 1
    assert card['work']['unconsumed_inputs'] == 1
    assert session_card.phase(card) == 'waiting'
    assert session_card.settled(card) is False
    assert session_card.may_close(card, mode='operator')['code'] == 'own_turn'
    assert session_card.may_send(card, only_if_idle=True, bg_prompt_supported=True)['code'] == 'pending_input'
    assert session_card.may_send(card, only_if_idle=True, bg_prompt_supported=False)['code'] == 'pending_input'


# ------------------------------------------------------------------ Item 4 H4.1 redesign & CF-32 scratch-host tests

ROLLING_HANDOFF_PEER = r'''
import json, os, pathlib, subprocess, sys, threading, time, uuid

native = str(uuid.uuid4())
root = pathlib.Path(os.environ["AGY_TEST_BRAIN"]) / native
transcript = root / ".system_generated/logs/transcript_full.jsonl"
transcript.parent.mkdir(parents=True)
gate_dir = pathlib.Path(os.environ["AGY_TEST_MULTI_GATE"])
step = 0
turn_no = 0
lock = threading.Lock()
values = {"model": "gemini-4-neon", "thought_level": "high"}
started_session = False
open_rpcs = []


def emit(value):
    with lock:
        print(json.dumps(value, ensure_ascii=False), flush=True)


def options():
    return [{"id": key, "currentValue": value, "options": [
        {"value": item} for item in (["gemini-4-neon"] if key == "model" else ["high", "xhigh"])]}
        for key, value in values.items()]


def row(kind, source, content, *, status="DONE", **fields):
    global step
    with lock:
        item = dict(step_index=step, status=status, type=kind, source=source, content=content, **fields)
        with transcript.open("ab") as out:
            out.write((json.dumps(item, ensure_ascii=False) + "\n").encode())
        step += 1
        return step - 1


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


def wait_for_wake(rpc_id, tag):
    go = gate_dir / f"wake_{tag}.go"
    while not go.exists():
        time.sleep(0.01)
    mode = go.read_text().strip()
    row("SYSTEM_MESSAGE", "SYSTEM", f"Task {native}/task-1 completed: exit 0 BG_DONE")
    hook("PreInvocation", initialNumSteps=step, invocationNum=turn_no)
    row("PLANNER_RESPONSE", "MODEL", "BG_DONE_WAKE_REPLY", model="gemini-4-neon-xhigh",
        input_tokens=120, cache_read_tokens=20, output_tokens=8, created_at="2026-12-08T12:00:25Z")
    hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_no)
    if mode == "second_stop_false":
        hook("Stop", executionNum=turn_no, fullyIdle=False, terminationReason="NO_TOOL_CALL", error="")
        (gate_dir / f"woke_false_{tag}").write_text("done")
        go2 = gate_dir / f"finish_{tag}.go"
        while not go2.exists():
            time.sleep(0.01)
    hook("Stop", executionNum=turn_no, fullyIdle=True, terminationReason="NO_TOOL_CALL", error="")
    emit({"jsonrpc": "2.0", "id": rpc_id, "result": {"stopReason": "end_turn", "tag": tag}})


for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method == "initialize":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {
            "protocolVersion": 1, "agentInfo": {"version": "local rolling-handoff peer"},
            "agentCapabilities": {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}}})
    elif method == "session/new":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"sessionId": native, "configOptions": options()}})
    elif method == "session/set_config_option":
        values[params["configId"]] = params["value"]
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "config_option_update", "configOptions": options()}}})
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {"configOptions": options()}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        parts = text.split(":")
        tag = parts[0]
        mode = parts[1] if len(parts) > 1 else "park"
        # Rolling outer-RPC hand-off: releasing superseded prior rpc immediately with end_turn (4-5 ms in agy 1.5.26).
        while open_rpcs:
            prev_rpc = open_rpcs.pop(0)
            emit({"jsonrpc": "2.0", "id": prev_rpc, "result": {"stopReason": "end_turn", "superseded": True}})
        if mode == "early_before_consume":
            # Hold before USER_INPUT/hooks so host observes rpc1 early end_turn while rpc2 is active & unconsumed.
            (gate_dir / f"released_early_{tag}").write_text(str(frame["id"]))
            go_run = gate_dir / f"run_{tag}.go"
            while not go_run.exists():
                time.sleep(0.01)
        row("USER_INPUT", "USER_EXPLICIT", "<USER_REQUEST>\n" + text + "\n</USER_REQUEST>")
        if not started_session:
            hook("SessionStart")
            started_session = True
        hook("PreInvocation", initialNumSteps=step, invocationNum=turn_no)
        if tag == "m1":
            row("GENERIC", "MODEL",
                f"Created At: 2026-12-08T12:00:00Z\nTool is running as a background task with task id: {native}/task-1\n"
                f"Task Description: fixture bg.\nTask logs are available at: /tmp/fixture.log",
                status="RUNNING")
        if mode == "late_reply":
            # Emit Stop(fullyIdle=False) BEFORE flushing PLANNER_RESPONSE (Condition 4a test).
            hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_no)
            hook("Stop", executionNum=turn_no, fullyIdle=False, terminationReason="NO_TOOL_CALL", error="")
            row("PLANNER_RESPONSE", "MODEL", f"ARMED_LATE_{tag}", model="gemini-4-neon-xhigh",
                input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:01Z")
        elif mode == "nostop_then_park":
            # No Stop hook at all; wait to be superseded mid-turn.
            row("PLANNER_RESPONSE", "MODEL", f"MID_{tag}", model="gemini-4-neon-xhigh",
                input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:01Z")
        else:
            reply_text = "ARMED" if tag == "m1" else ("M9_PONG" if tag == "m2" else f"REPLY_{tag}")
            row("PLANNER_RESPONSE", "MODEL", reply_text, model="gemini-4-neon-xhigh",
                input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:01Z")
            hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_no)
            hook("Stop", executionNum=turn_no, fullyIdle=False, terminationReason="NO_TOOL_CALL", error="")
        turn_no += 1
        open_rpcs.append(frame["id"])
        (gate_dir / f"parked_{tag}").write_text(str(frame["id"]))
        if mode in ("wakeable", "early_before_consume"):
            t = threading.Thread(target=wait_for_wake, args=(frame["id"], tag), daemon=True)
            t.start()
    elif method == "session/close":
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
    else:
        emit({"jsonrpc": "2.0", "id": frame["id"], "result": {}})
'''


class RollingHandoffHarness(MultiRpcHarness):
    def __init__(self, tmp_path):
        super().__init__(tmp_path)
        self.peer.write_text(ROLLING_HANDOFF_PEER)


def test_condition_4a_reconciles_transcript_before_before_step_capture(tmp_path):
    """Condition 4a ([ap:K1FFX4], [ap:OA9HAW] 2(iii)): when PLANNER_RESPONSE for mid1 lands in
    transcript_full.jsonl after Stop(fullyIdle=False) without another hook, Native.send reconciles the
    transcript before capturing native_before_step for mid2 so turn_reply(mid1) never reads empty even before
    mid2 is consumed.
    """
    from claude_headless import agy_reads

    async def scenario():
        rig = RollingHandoffHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            mid1 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid1, original='m1:late_reply', submitted='m1:late_reply',
                                   only_if_idle=True)
            await until(lambda: (rig.gate_dir / 'parked_m1').exists()
                        and session.record.get('own_turn') == 'idle'
                        and session.record.get('fully_idle') is False
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('consumed') is True)
            # Before mid2 send, source.last_step is still < 2 (step 0 DONE; step 1 RUNNING; step 2 unobserved).
            assert session.transcript.source()['last_step'] < 2

            # Send mid2 with early_before_consume so mid2 stays unconsumed while rpc1 resolves!
            mid2 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid2, original='m2:early_before_consume',
                                   submitted='m2:early_before_consume', only_if_idle=True)
            await until(lambda: (rig.gate_dir / 'released_early_m2').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('completed') is True)

            rec2 = rig.host.store.agy_get('receipt', session.sid, mid2)
            assert rec2['consumed'] is False
            # Condition 4a captured step 2 (not stale step 1), so turn_reply(mid1) reads ARMED_LATE_m1!
            assert rec2['native_before_step'] >= 2, rec2
            # Clear mid1's pre-flush own_turn_stop_step (which was step 1) to isolate Condition 4a's bound,
            # AND also verify with it untouched.
            r1 = rig.host.store.agy_get('receipt', session.sid, mid1)
            r1.pop('own_turn_stopped', None)
            r1.pop('own_turn_stop_step', None)
            rig.host.store.agy_put('receipt', session.sid, r1, mid1)
            reply1 = agy_reads.turn_reply_page(rig.host.store.db, eid, mid1)
            assert reply1['completed'] is True
            assert reply1['text'] == 'ARMED_LATE_m1', reply1

            (rig.gate_dir / 'run_m2.go').write_text('go')
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed') is True)
        finally:
            (rig.gate_dir / 'run_m2.go').write_text('go')
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await rig.finish()
    asyncio.run(scenario())


def test_early_rpc1_end_turn_never_ends_turn_or_poisons_hook_coverage(tmp_path):
    """[ap:SI7FSJ] caution 1 / [ap:OA9HAW] 2(iii): when prompt 2 supersedes prompt 1 and rpc1 returns
    end_turn immediately while rpc2 is still in active_responses (even if rpc1 never saw a Stop hook),
    only rpc1 is popped, own_turn never becomes 'unknown', hook_coverage stays 'observed', and the turn
    stays open/running until rpc2 finishes.
    """
    async def scenario():
        rig = RollingHandoffHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            # Start m1 without a Stop hook, then simulate active_responses carrying both rpc1 and rpc2
            # when rpc1's early end_turn arrives before any Stop hook.
            mid1 = str(uuid.uuid4())
            r1 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid1, original='m1:nostop_then_park',
                                        submitted='m1:nostop_then_park', only_if_idle=True)
            rpc1 = r1['rpc_id']
            await until(lambda: (rig.gate_dir / 'parked_m1').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('consumed') is True)
            assert session.record['hook_coverage']['counts'].get('Stop', 0) == 0

            # Force own_turn='idle' momentarily only to submit mid2 through real Native.send(only_if_idle=False)
            # — actually Native.send(only_if_idle=False) requires own_turn=='idle'; simulate parked with 0 Stops
            # to exercise superseded rpc1 lacking Stop when rpc2 is open.
            session.record.update(own_turn='idle', fully_idle=False, wake_pending=False)
            session.save()
            mid2 = str(uuid.uuid4())
            r2 = await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                        message_uuid=mid2, original='m2:early_before_consume',
                                        submitted='m2:early_before_consume', only_if_idle=True)
            rpc2 = r2['rpc_id']
            await until(lambda: (rig.gate_dir / 'released_early_m2').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('completed') is True)

            # Only rpc1 was popped; rpc2 stays active; own_turn stays running (never 'unknown');
            # hook_coverage stays 'observed' (superseded early end_turn never poisons coverage).
            assert set(session.record['active_responses']) == {rpc2}
            assert session.record['active_response'] == rpc2
            assert session.record['own_turn'] == 'running'
            assert not session.record.get('protocol_unknown_reason')
            assert session.record['hook_coverage']['state'] == 'observed'
            card = card_writer.neon_card(session.record, source=session.transcript.source())
            assert session_card.phase(card) == 'running'
            assert session_card.may_send(card, only_if_idle=True)['code'] == 'own_turn'
            assert session_card.may_close(card, mode='operator')['code'] == 'own_turn'

            (rig.gate_dir / 'run_m2.go').write_text('go')
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed') is True)
            assert session.record['active_responses'] == {}
            assert session.record['own_turn'] == 'idle'
        finally:
            (rig.gate_dir / 'run_m2.go').write_text('go')
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await rig.finish()
    asyncio.run(scenario())


def test_cf32_rolling_handoff_oc_ask_returns_at_stop_fully_idle_false_without_wake_concat(tmp_path):
    """CF-32 ([ap:NK72WF] CF-32, [ap:OA9HAW] 2(iv)) full scratch-host E2E:
    1. m1 starts background task-1 and stops at Stop(fullyIdle=False) with rpc1 open -> receipt1 gets
       own_turn_stopped=True + own_turn_stop_step while responded/completed stay False.
    2. Real oc_agy.state (carrying pending_message_uuids mirror) opens oc_steer.agy_gate and oc_ask.send_agy!
    3. m2 steers during bg wait: rpc1 releases end_turn immediately, m2 replies M9_PONG and stops at
       Stop(fullyIdle=False) while rpc2 stays open and task-1 keeps running -> oc_ask.agy_answer returns
       ('answered', 'M9_PONG') IMMEDIATELY at Stop(fullyIdle=False)!
    4. Later background task wakes with BG_DONE_WAKE_REPLY, hits another Stop(fullyIdle=False) and then
       Stop(fullyIdle=True) + rpc2 end_turn -> receipt2 keeps its original own_turn_stop_step, and both
       agy_reads.turn_reply_page and oc_ask.agy_answer STILL return strictly 'M9_PONG' (never BG_DONE_WAKE_REPLY).
    5. Negative guards: unconsumed receipt and ERROR Stop never stamp own_turn_stopped.
    """
    import oc_agy
    import oc_ask
    import oc_backend
    import oc_steer
    from claude_headless import agy_reads

    assert session_card.NEON_BG_PROMPT_SUPPORTED is True

    async def scenario():
        rig = RollingHandoffHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            # Step 1: m1 starts bg task-1 and parks at Stop(fullyIdle=False).
            mid1 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid1, original='m1:park', submitted='m1:park', only_if_idle=True)
            await until(lambda: (rig.gate_dir / 'parked_m1').exists()
                        and session.record.get('own_turn') == 'idle'
                        and session.record.get('fully_idle') is False
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('own_turn_stopped') is True)

            rec1_parked = rig.host.store.agy_get('receipt', session.sid, mid1)
            assert rec1_parked['own_turn_stopped'] is True
            assert type(rec1_parked['own_turn_stop_step']) is int
            assert rec1_parked['responded'] is False and rec1_parked['completed'] is False

            # Step 2: Real stored_state (carrying pending_message_uuids=[mid1]) opens agy_gate & send_agy!
            def sync_check_and_send():
                hc = oc_backend.connect(rig.host.socket_path, require_seats=False, wait=False)
                st = oc_agy.state(hc, eid)
                assert st['pending_inputs'] == [mid1]
                assert st['pending_message_uuids'] == [mid1]
                assert st['unconsumed_inputs'] == []
                verdict, why = oc_steer.agy_gate(st)
                assert verdict == 'open' and 'background' in why, (verdict, why)
                return oc_ask.send_agy(hc, eid, 'm2:wakeable', deadline=time.monotonic() + 15.0, when_idle=0.0)

            mid2, state_desc, _rec_at_send, _notes = await asyncio.to_thread(sync_check_and_send)
            assert 'waiting in background' in state_desc

            # Step 3: m2 runs during bg wait, rpc1 completes, m2 stops at Stop(fullyIdle=False) with rpc2 STILL open!
            await until(lambda: (rig.gate_dir / 'parked_m2').exists()
                        and session.record.get('own_turn') == 'idle'
                        and session.record.get('fully_idle') is False
                        and (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('own_turn_stopped') is True)

            rec1_done = rig.host.store.agy_get('receipt', session.sid, mid1)
            assert rec1_done['completed'] is True
            reply1 = agy_reads.turn_reply_page(rig.host.store.db, eid, mid1)
            assert reply1['completed'] is True and reply1['text'] == 'ARMED', reply1

            rec2_stopped = rig.host.store.agy_get('receipt', session.sid, mid2)
            assert rec2_stopped['own_turn_stopped'] is True
            stop_step_2 = rec2_stopped['own_turn_stop_step']
            assert type(stop_step_2) is int and stop_step_2 >= rec2_stopped['consumption_step']
            # Wire state stays truthful while rpc2 is still open!
            assert rec2_stopped['responded'] is False and rec2_stopped['completed'] is False
            assert rec2_stopped['status'] == 'consumed'
            assert len(session.record['active_responses']) == 1

            # turn_reply_page serves M9_PONG with completed=False, own_turn_stopped=True, AND oc_ask.agy_answer
            # returns ('answered', 'M9_PONG') IMMEDIATELY without waiting for bg task wake!
            tr2_before_wake = agy_reads.turn_reply_page(rig.host.store.db, eid, mid2)
            assert tr2_before_wake['completed'] is False
            assert tr2_before_wake['own_turn_stopped'] is True
            assert tr2_before_wake['own_turn_stop_step'] == stop_step_2
            assert tr2_before_wake['text'] == 'M9_PONG', tr2_before_wake

            def sync_ask_answer():
                hc = oc_backend.connect(rig.host.socket_path, require_seats=False, wait=False)
                r = oc_agy.call(hc, 'receipt', execution_id=eid, message_uuid=mid2)
                return oc_ask.agy_answer(hc, eid, r, mid2)

            assert await asyncio.to_thread(sync_ask_answer) == ('answered', 'M9_PONG')

            # Step 4: Background task finishes and triggers wake turn (first a second Stop(fullyIdle=False),
            # then final Stop(fullyIdle=True) + rpc2 end_turn).
            (rig.gate_dir / 'wake_m2.go').write_text('second_stop_false')
            await until(lambda: (rig.gate_dir / 'woke_false_m2').exists())
            # Second Stop(fullyIdle=False) MUST NOT overwrite own_turn_stop_step!
            rec2_mid_wake = rig.host.store.agy_get('receipt', session.sid, mid2)
            assert rec2_mid_wake['own_turn_stop_step'] == stop_step_2

            (rig.gate_dir / 'finish_m2.go').write_text('go')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed') is True)
            rec2_final = rig.host.store.agy_get('receipt', session.sid, mid2)
            assert rec2_final['responded'] is True and rec2_final['completed'] is True
            assert rec2_final['own_turn_stop_step'] == stop_step_2

            # After rpc2's final end_turn, turn_reply_page and agy_answer STILL bound at own_turn_stop_step + 1
            # and NEVER concatenate BG_DONE_WAKE_REPLY!
            tr2_after_wake = agy_reads.turn_reply_page(rig.host.store.db, eid, mid2)
            assert tr2_after_wake['completed'] is True
            assert tr2_after_wake['text'] == 'M9_PONG', tr2_after_wake
            assert tr2_after_wake['texts'] == ['M9_PONG'], tr2_after_wake
            assert 'BG_DONE_WAKE_REPLY' not in tr2_after_wake['text']
            assert await asyncio.to_thread(sync_ask_answer) == ('answered', 'M9_PONG')

            # Negative guards: ERROR Stop(fullyIdle=False) and unconsumed active receipt must NOT stamp.
            mid3 = str(uuid.uuid4())
            rig.host.store.agy_put('receipt', session.sid, {
                'backend': 'antigravity', 'execution_id': eid, 'message_uuid': mid3, 'generation': 1,
                'rpc_id': 'rpc-unconsumed', 'original': 'unconsumed-never-seen', 'submitted': 'unconsumed-never-seen',
                'native_before_step': 0, 'accepted_at': time.time(),
                'consumed': False, 'responded': False, 'completed': False, 'status': 'admitted',
            }, mid3)
            session.record['active_responses']['rpc-unconsumed'] = {
                'message_uuid': mid3, 'seq': 99, 'admitted_at': time.time(),
                'hook_baseline': dict(session.record['hook_coverage']['counts']),
            }
            session.save()
            await _fire_hook(rig.host, session, 'Stop', executionNum=99, fullyIdle=False,
                             terminationReason='NO_TOOL_CALL', error='')
            assert not (rig.host.store.agy_get('receipt', session.sid, mid3) or {}).get('own_turn_stopped')

            mid4 = str(uuid.uuid4())
            rig.host.store.agy_put('receipt', session.sid, {
                'backend': 'antigravity', 'execution_id': eid, 'message_uuid': mid4, 'generation': 1,
                'rpc_id': 'rpc-errstop', 'original': 'errstop-text', 'submitted': 'errstop-text',
                'native_before_step': 0, 'accepted_at': time.time(),
                'consumed': True, 'consumption_step': 0,
                'responded': False, 'completed': False, 'status': 'consumed',
            }, mid4)
            session.record['active_responses']['rpc-errstop'] = {
                'message_uuid': mid4, 'seq': 100, 'admitted_at': time.time(),
                'hook_baseline': dict(session.record['hook_coverage']['counts']),
            }
            session.save()
            await _fire_hook(rig.host, session, 'Stop', executionNum=100, fullyIdle=False,
                             terminationReason='ERROR', error='synthetic error')
            assert not (rig.host.store.agy_get('receipt', session.sid, mid4) or {}).get('own_turn_stopped')
        finally:
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            (rig.gate_dir / 'finish_m2.go').write_text('go')
            await rig.finish()
    asyncio.run(scenario())


def test_real_scratch_host_door_admits_parked_wait_via_stored_state(tmp_path, monkeypatch):
    """Real scratch Host + real agy_reads.stored_state -> engine.door.AgyAdapter.send during a parked
    Stop(fullyIdle=False) wait: proves stored_state's pending_message_uuids mirror no longer falsely blocks
    Door admission, prompt 2 lands with exact receipt while task-1 runs, and zero blind resends occur.
    """
    import oc_backend
    from engine.door import AgyAdapter

    async def scenario():
        rig = RollingHandoffHarness(tmp_path)
        await rig.start()
        try:
            _, session = await rig.launch()
            eid = session.record['execution_id']

            mid1 = str(uuid.uuid4())
            await rig.client.acall('antigravity', operation='send', execution_id=eid, generation=1,
                                   message_uuid=mid1, original='m1:park', submitted='m1:park', only_if_idle=True)
            await until(lambda: (rig.gate_dir / 'parked_m1').exists()
                        and session.record.get('own_turn') == 'idle'
                        and session.record.get('fully_idle') is False
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('consumed') is True)

            monkeypatch.setenv('OC_CLAUDE_HOST_SOCKET', str(rig.host.socket_path))
            mid2 = str(uuid.uuid4())

            def sync_door_send():
                return AgyAdapter().send(eid, 'm2:wakeable', message_id=mid2, stamp=None, when='idle')

            out = await asyncio.to_thread(sync_door_send)
            assert out.state == 'pending' and out.text == 'm2:wakeable', out
            await until(lambda: (rig.gate_dir / 'parked_m2').exists()
                        and (rig.host.store.agy_get('receipt', session.sid, mid1) or {}).get('completed') is True
                        and (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('own_turn_stopped') is True)
            assert any(t.get('state') == 'running' for t in (session.record.get('tasks') or {}).get('items') or ())
            receipts = rig.host.store.agy_records('receipt', session.sid)
            assert {r['message_uuid'] for r in receipts} == {mid1, mid2}

            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await until(lambda: (rig.host.store.agy_get('receipt', session.sid, mid2) or {}).get('completed') is True)
        finally:
            (rig.gate_dir / 'wake_m2.go').write_text('done')
            await rig.finish()
    asyncio.run(scenario())
