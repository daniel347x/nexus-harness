"""Piece F tests: native Antigravity fork, resume and load under [ap:YZLENT] §3.5.5,
truthful host capabilities, oc_agy helpers, and oc_seat CLI wiring (fork --base,
fork --self, wait --fork, forks, resume, and BACKEND_CAPABILITIES.antigravity.resume).
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import os
from pathlib import Path
import signal
import sys
import uuid

import pytest

from claude_headless.agy_delivery import Delivery, canonical, sha
from claude_headless.antigravity import QUICK_SOURCE
from claude_headless.client import Client, HostError
from claude_headless.host import Host
import oc_agy
import oc_backend
import oc_common
import oc_landing
import oc_seat
import oc_socket_wait
from test_agy_runtime import publish_cards, until


LIFECYCLE_PEER = r'''
import json, os, pathlib, subprocess, sys, time, uuid

brain_root = pathlib.Path(os.environ["AGY_TEST_BRAIN"])
hook_script = os.environ["AGY_TEST_HOOK"]
native = None
root = None
transcript = None
step = 0
turn_counter = 0
origin_op = "new"
values = {"model": "gemini-4-neon", "thought_level": "high"}
recorded_append = None


def emit(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def options():
    return [
        {"id": key, "currentValue": value, "options": [
            {"value": item} for item in (["gemini-4-neon"] if key == "model" else ["high", "xhigh"])
        ]}
        for key, value in values.items()
    ]


def bind_native(nid, *, start_step=0):
    global native, root, transcript, step
    native = nid
    root = brain_root / native
    transcript = root / ".system_generated/logs/transcript_full.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    if transcript.exists():
        lines = [ln for ln in transcript.read_text().splitlines() if ln.strip()]
        if lines:
            step = json.loads(lines[-1])["step_index"] + 1
            return
    step = start_step


def row(kind, source, content, **fields):
    global step
    item = dict(step_index=step, status="DONE", type=kind, source=source, content=content, **fields)
    with transcript.open("ab") as out:
        out.write((json.dumps(item, ensure_ascii=False) + "\n").encode())
    step += 1


def hook(event, **fields):
    payload = dict(hookEventName=event, conversationId=native,
                   artifactDirectoryPath=str(root), transcriptPath=str(transcript),
                   modelName=values["model"] + "-" + values["thought_level"], **fields)
    result = subprocess.run([sys.executable, "-B", hook_script],
                            input=json.dumps(payload).encode(), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode:
        sys.stderr.write(result.stderr.decode())
        sys.stderr.flush()
    return json.loads(result.stdout or b"{}")


for line in sys.stdin:
    frame = json.loads(line)
    method, params = frame.get("method"), frame.get("params", {})
    if method == "initialize":
        caps = {"_meta": {"antigravity": {"systemPrompt": {"append": True}}}}
        if not os.environ.get("AGY_TEST_NO_SESSION_CAPS"):
            caps["sessionCapabilities"] = {"fork": {}, "resume": {}, "load": {}, "close": {}, "list": {}}
        answer = {"protocolVersion": 1, "agentInfo": {"version": "lifecycle peer"}, "agentCapabilities": caps}
    elif method == "session/new":
        origin_op = "new"
        recorded_append = ((params.get("_meta") or {}).get("antigravity") or {}).get("systemPrompt", {}).get("append")
        bind_native(str(uuid.uuid4()), start_step=0)
        answer = {"sessionId": native, "configOptions": options(), "_meta": {"antigravity": {"tier": {"id": "ultra"}}}}
    elif method == "session/fork":
        origin_op = "fork"
        recorded_append = ((params.get("_meta") or {}).get("antigravity") or {}).get("systemPrompt", {}).get("append")
        src_id = params["sessionId"]
        # Mirror F1 finding: forked child transcript starts after source's steps (never 0 when source ran),
        # and thought_level resets to 'high' until ensure_choices sets 'xhigh'.
        values["thought_level"] = "high"
        src_t = brain_root / src_id / ".system_generated/logs/transcript_full.jsonl"
        next_step = 0
        if src_t.exists():
            lines = [ln for ln in src_t.read_text().splitlines() if ln.strip()]
            if lines:
                next_step = json.loads(lines[-1])["step_index"] + 1
        if os.environ.get("AGY_TEST_FORK_REGRESSION_STEP"):
            next_step = 0
        if os.environ.get("AGY_TEST_FORK_SAME_ID"):
            child_id = src_id
        else:
            child_id = str(uuid.uuid4())
        bind_native(child_id, start_step=next_step)
        answer = {"sessionId": child_id, "configOptions": options(), "_meta": {"antigravity": {"tier": {"id": "ultra"}}}}
    elif method in ("session/resume", "session/load"):
        origin_op = "load" if method == "session/load" else "resume"
        recorded_append = ((params.get("_meta") or {}).get("antigravity") or {}).get("systemPrompt", {}).get("append")
        values["thought_level"] = "high"
        target_id = params["sessionId"]
        bind_native(target_id)
        if method == "session/load":
            # Emit replayed history updates (including a historical tool_call_update and usage_update)
            # BEFORE responding, mirroring real agy session/load replay behavior.
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": target_id, "update": {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "replayed user"}}}})
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": target_id, "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "replayed agent"}}}})
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": target_id, "update": {"sessionUpdate": "tool_call_update", "toolCallId": "replayed-call-1",
                                                   "name": "mcp_workflowy_node", "status": "completed", "rawOutput": "old tool"}}})
            emit({"jsonrpc": "2.0", "method": "session/update", "params": {
                "sessionId": target_id, "update": {"sessionUpdate": "usage_update", "used": 999999, "size": 1048576}}})
        answer = {"sessionId": target_id, "configOptions": options(), "_meta": {"antigravity": {"tier": {"id": "ultra"}}}}
    elif method == "session/set_config_option":
        values[params["configId"]] = params["value"]
        answer = {"configOptions": options()} if not os.environ.get("AGY_TEST_ACK_ONLY") else {}
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "config_option_update", "configOptions": options()}}})
    elif method == "session/prompt":
        text = params["prompt"][0]["text"]
        row("USER_INPUT", "USER_EXPLICIT", "<USER_REQUEST>\n" + text + "\n</USER_REQUEST>")
        if origin_op in ("resume", "load") and turn_counter == 0:
            row("SYSTEM_MESSAGE", "SYSTEM", "[Notice] All your subagents and background tasks have been stopped.")
        # Mirror F1 finding: SessionStart ONLY fires on session/new, never on fork/resume/load!
        if origin_op == "new" and turn_counter == 0:
            hook("SessionStart")
        hook("PreInvocation", initialNumSteps=step, invocationNum=turn_counter)
        gate = os.environ.get("AGY_TEST_TURN_GATE")
        if gate and text == "hold midturn":
            pathlib.Path(gate + ".holding").write_text("holding")
            while not pathlib.Path(gate).exists():
                time.sleep(0.01)
        cache_read = 115 if origin_op == "fork" and turn_counter == 0 else 20
        in_tok = 25 if origin_op == "fork" and turn_counter == 0 else 100
        reply = f"account for [{origin_op}:{text[:40]}] on {native[:8]}"
        row("PLANNER_RESPONSE", "MODEL", reply, model=values["model"] + "-" + values["thought_level"],
            input_tokens=in_tok, cache_read_tokens=cache_read, output_tokens=11,
            created_at="2026-12-06T00:00:00Z")
        hook("PostInvocation", initialNumSteps=step - 1, invocationNum=turn_counter)
        emit({"jsonrpc": "2.0", "method": "session/update", "params": {
            "sessionId": native, "update": {"sessionUpdate": "usage_update", "used": in_tok + cache_read, "size": 1048576}}})
        hook("Stop", executionNum=turn_counter, fullyIdle=True, terminationReason="NO_TOOL_CALL", error="")
        turn_counter += 1
        answer = {"stopReason": "end_turn"}
    elif method == "session/close":
        answer = {}
    else:
        answer = {}
    emit({"jsonrpc": "2.0", "id": frame["id"], "result": answer})
'''


class LifecycleHarness:
    def __init__(self, tmp_path: Path, *, extra_env: dict | None = None, seed_open_gate: bool = True):
        self.tmp_path = tmp_path
        self.extra_env = dict(extra_env or {})
        self.peer = tmp_path / "lifecycle_peer.py"
        self.peer.write_text(LIFECYCLE_PEER)
        self.turn_gate = tmp_path / "turn-gate"
        self.host = Host(
            tmp_path / "host",
            tmp_path / "host.sock",
            launch_builder=lambda **kw: None,
            auth_check=lambda: {},
            agy_launch_builder=self.builder,
        )
        if seed_open_gate:
            _acct = {"identity": "a" * 16, "label": "neon:fixture"}
            self.host.antigravity.login_account_reader = lambda: dict(_acct)
            if self.host.store.meta_get("lifecycle.neon_gate") is None:
                self.host.store.meta_put("lifecycle.neon_gate", {
                    "state": "open", "epoch": 1, "account": dict(_acct),
                    "at": 1.0, "decider": {"kind": "dan", "ref": "fixture"}, "reason": "fixture",
                })
        self.serving = None
        self.client = Client(self.host.socket_path)
        self.bindings: dict[str, str] = {}

    def builder(self, record, binding):
        if binding:
            self.bindings[record["execution_id"]] = binding
        env = dict(
            os.environ,
            PYTHONDONTWRITEBYTECODE="1",
            AGY_CONTEXT_EXECUTION_ID=record["execution_id"],
            AGY_CONTEXT_GENERATION=str(record["generation"]),
            AGY_CONTEXT_BINDING=binding or "",
            AGY_CONTEXT_HOST_SOCKET=str(self.host.socket_path),
            AGY_SCRIPTS=str(Path(__file__).resolve().parent),
            AGY_TEST_BRAIN=str(self.tmp_path / "brain"),
            AGY_TEST_HOOK=str(Path(record["run_dir"]) / "hook.py"),
            AGY_TEST_TURN_GATE=str(self.turn_gate),
            **self.extra_env,
        )
        return {
            "argv": [sys.executable, "-u", str(self.peer)],
            "env": env,
            "mcp_servers": [],
            "safe": {
                "binary_path": str(self.peer),
                "binary_sha256": hashlib.sha256(self.peer.read_bytes()).hexdigest(),
                "transport": "pipes",
                "channels_off_reason": "private fake peer ordinary pipes",
            },
        }

    async def start(self):
        self.serving = asyncio.create_task(self.host.serve())
        await until(lambda: self.host.server is not None and self.host.server.is_serving())

    async def launch(self, **changes):
        facts = {
            "host_uuid": str(uuid.uuid4()),
            "model": "gemini-4-neon",
            "effort": "xhigh",
            "system_prompt": "Conductor doctrine append",
            "doctrine_source": str(QUICK_SOURCE),
            "agent": "quick-neon-xhigh",
            "program": "[ap:PROG01]",
            "socket": "[ap:SOCK01]",
            "parent": None,
            "labels": {"kind": "seat", "quick": True},
            "context_target": 0.90,
            **changes,
        }
        record = await self.client.acall("antigravity", operation="launch", **facts)
        session = self.host.antigravity.sessions[record["host_uuid"]]
        await session.ready.wait()
        return facts, session

    async def finish(self):
        self.turn_gate.touch()
        for session in list(self.host.antigravity.sessions.values()):
            if session.process is not None and session.process.returncode is None:
                try:
                    await session.close()
                except Exception:
                    pass
        if self.serving is not None:
            self.serving.cancel()
            await asyncio.gather(self.serving, return_exceptions=True)
        self.host.store.db.close()
        os.close(self.host.host_lock)


# --------------------------------------------------------------------------- F2 + F3 Host Tests


def test_f2_f3_fork_distinct_ownership_verified_choices_and_nonzero_step_boundary(tmp_path):
    """F2/F3: native fork creates distinct child id/native_id/cwd/lock/binding/gen=1, reasserts choices,
    handles F1's non-zero child starting step_index, keeps delivered parent results provenance-only,
    and advertises truthful host capabilities."""
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            health = await rig.client.acall("health")
            assert health["antigravity_native_fork"] == 1
            assert health["antigravity_native_resume"] == 1
            assert health["antigravity_native_load"] == 1
            assert {"fork", "resume", "load"} <= set(health["antigravity_operations"])
            assert "not implemented" not in health["antigravity_native_lifecycle"]

            _, parent = await rig.launch()
            peid = parent.record["execution_id"]

            # Seed parent with one completed turn + one delivered result (should stay provenance-only on child)
            mid1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=peid, generation=1,
                                   message_uuid=mid1, original="seed turn", submitted="seed turn")
            await until(lambda: rig.host.store.agy_get("receipt", parent.sid, mid1).get("completed"))
            rig.host.store.agy_put("result", parent.sid, {
                "result_id": "result-parent-delivered", "tool_call_id": "call-p1", "tool_name": "mcp_workflowy_node",
                "source_bytes": 42, "source_sha256": "a" * 64, "state": "delivered", "required": True,
                "completion_cursor": 1, "delivered_at_invocation": {"step_index": 1, "cursor": "1:0:1:x", "model": "gemini-4-neon-xhigh"},
            }, "result-parent-delivered")

            # Fork parent while idle
            child_uuid = str(uuid.uuid4())
            child_eid = "agy-" + child_uuid
            forked = await rig.client.acall(
                "antigravity", operation="fork", execution_id=peid, host_uuid=child_uuid,
                socket="[ap:CHILD01]", labels={"kind": "fork", "seat_base": peid},
            )
            assert forked["execution_id"] == child_eid
            child = rig.host.antigravity.sessions[child_uuid]
            await child.ready.wait()

            # Distinct ownership invariants (§3.5.5)
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            cstate = await rig.client.acall("antigravity", operation="state", execution_id=child_eid)
            assert cstate["ready"] is True
            assert cstate["generation"] == 1
            assert cstate["native_session_id"] != parent.record["native_session_id"]
            assert cstate["cwd"] != parent.record["cwd"]
            assert cstate["run_dir"] != parent.record["run_dir"]
            assert cstate["context_binding_hash"] != parent.record["context_binding_hash"]
            assert cstate["choices"]["verified"] is True
            assert cstate["choices"]["applied_effort"] == "xhigh"
            assert cstate["pending_inputs"] == []
            assert cstate["active_response"] is None
            assert cstate["wake_pending"] is None
            assert cstate["own_turn"] == "idle"
            assert cstate["forked_from"] == peid
            assert cstate["fork_provenance"]["inherited_delivered_count"] == 1
            assert cstate["fork_provenance"]["inherited_unresolved_count"] == 0
            # Delivered parent result is provenance-only, never copied into child's delivery table
            assert rig.host.store.agy_records("result", child_uuid) == []

            # Idempotent replay of exact same fork returns same child without creating another
            again = await rig.client.acall(
                "antigravity", operation="fork", execution_id=peid, host_uuid=child_uuid,
                socket="[ap:CHILD01]", labels={"kind": "fork", "seat_base": peid},
            )
            assert again["execution_id"] == child_eid and again["native_session_id"] == cstate["native_session_id"]

            # Run a turn on the forked child — child transcript starts at step_index == 2 (> parent's last_step 1)
            cmid = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=child_eid, generation=1,
                                   message_uuid=cmid, original="child job", submitted="child job")
            await until(lambda: rig.host.store.agy_get("receipt", child_uuid, cmid).get("completed"))

            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            cstate2 = await rig.client.acall("antigravity", operation="state", execution_id=child_eid)
            assert cstate2["phase"] == "done"
            assert cstate2["fork_boundary"]["established"] is True
            assert cstate2["fork_boundary"]["child_start_step"] == 2
            assert cstate2["fork_first_call"]["cache_read_tokens"] == 115
            assert cstate2["hook_coverage"]["state"] == "observed"
            assert not cstate2["hook_coverage"].get("missing")
            reply = await rig.client.acall("antigravity", operation="turn_reply", execution_id=child_eid, message_uuid=cmid)
            assert reply["completed"] is True and "fork:child job" in reply["text"]
            cache = oc_agy.fork_cache(cstate2)
            assert cache is not None and cache["hit"] is True
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_f2_midturn_conductor_self_fork_has_no_copied_pending_flags_and_preserves_unresolved_delivery(tmp_path):
    """F2 (§3.5.5): mid-turn Conductor self-fork with fork_self_binding succeeds while parent holds a live turn,
    copies ZERO pending flags to the child, and surfaces parent unresolved/compacted delivery honestly on the child."""
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            _, cond = await rig.launch(
                socket=None,
                labels={"standing_role": "conductor", "result_required": "false",
                        "program_core": "PROG01", "registry_n": 1},
            )
            peid = cond.record["execution_id"]
            # Hold parent mid-turn
            mid1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=peid, generation=1,
                                   message_uuid=mid1, original="hold midturn", submitted="hold midturn")
            await until(lambda: (tmp_path / "turn-gate.holding").exists())

            # Inject one unresolved and one compacted required result on parent
            rig.host.store.agy_put("result", cond.sid, {
                "result_id": "result-parent-uncertain", "source_key": ["n", "c2", "d2"],
                "tool_call_id": "c2", "tool_name": "mcp_workflowy_node", "source_bytes": 100,
                "source_sha256": "b" * 64, "state": "incomplete", "required": True, "completion_cursor": 2,
                "route": "injected", "reason": "parent delivery still incomplete",
            }, "result-parent-uncertain")
            rig.host.store.agy_put("result", cond.sid, {
                "result_id": "result-parent-compacted", "source_key": ["n", "c3", "d3"],
                "tool_call_id": "c3", "tool_name": "mcp_workflowy_node", "source_bytes": 200,
                "source_sha256": "c" * 64, "state": "compacted", "required": True, "completion_cursor": 3,
                "route": "injected", "reason": "parent delivery compacted before fork",
            }, "result-parent-compacted")

            # Ordinary fork without fork_self_binding MUST refuse while parent is mid-turn
            with pytest.raises(HostError, match="cannot be forked now"):
                await rig.client.acall("antigravity", operation="fork", execution_id=peid,
                                       host_uuid=str(uuid.uuid4()))

            # Self-fork with wrong binding MUST refuse
            with pytest.raises(HostError, match="binding does not match"):
                await rig.client.acall("antigravity", operation="fork", execution_id=peid,
                                       host_uuid=str(uuid.uuid4()), fork_self_binding="wrong-secret")

            # Self-fork with real binding SUCCEEDS mid-turn!
            child_uuid = str(uuid.uuid4())
            child_eid = "agy-" + child_uuid
            await rig.client.acall(
                "antigravity", operation="fork", execution_id=peid, host_uuid=child_uuid,
                labels={"kind": "fork", "fork_source": "conductor", "result_required": "false"},
                fork_self_binding=rig.bindings[peid],
            )
            child = rig.host.antigravity.sessions[child_uuid]
            await child.ready.wait()
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            cstate = await rig.client.acall("antigravity", operation="state", execution_id=child_eid)
            assert cstate["ready"] is True
            # No copied pending flags from mid-turn parent!
            assert cstate["pending_inputs"] == []
            assert cstate["active_response"] is None
            assert cstate["own_turn"] == "idle"
            # Unresolved & compacted parent deliveries stay visible as child-local records (never promoted!)
            assert cstate["delivery"]["required_incomplete"] is True
            states_by_call = {r["tool_call_id"]: r["state"] for r in rig.host.store.agy_records("result", child_uuid)}
            assert states_by_call == {"c2": "unknown", "c3": "compacted"}

            # Release parent turn and confirm both parent and child are completely independent
            rig.turn_gate.touch()
            await until(lambda: rig.host.store.agy_get("receipt", cond.sid, mid1).get("completed"))
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            pstate = await rig.client.acall("antigravity", operation="state", execution_id=peid)
            assert pstate["native_session_id"] != cstate["native_session_id"]
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_f2_fork_shared_identity_and_ack_only_choices_are_hard_failures(tmp_path):
    """F2 (§3.5.5): if ACP session/fork returns parent's native_session_id (doubled-writer hazard)
    or lacks applied choice readback, setup fails loudly and never becomes ready."""
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            _, parent = await rig.launch()
            peid = parent.record["execution_id"]
            mid1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=peid, generation=1,
                                   message_uuid=mid1, original="seed", submitted="seed")
            await until(lambda: rig.host.store.agy_get("receipt", parent.sid, mid1).get("completed"))

            # 1. Shared native_session_id -> hard failure; parent stays live and untouched!
            rig.extra_env["AGY_TEST_FORK_SAME_ID"] = "1"
            bad_uuid = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="fork", execution_id=peid, host_uuid=bad_uuid)
            bad_child = rig.host.antigravity.sessions[bad_uuid]
            await bad_child.ready.wait()
            await until(lambda: (
                (rec := rig.host.store.agy_get("execution", bad_uuid)) is not None
                and rec.get("owner") == "gone"
                and (rec.get("close") or {}).get("state") == "closed"
                and bad_uuid not in rig.host.antigravity.sessions
            ))
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            bad_state = await rig.client.acall("antigravity", operation="state", execution_id="agy-" + bad_uuid)
            assert bad_state["ready"] is False
            assert bad_state["state"] == "closed"
            assert bad_state["start_failure"]["code"] == "setup_failed"
            assert bad_state["start_failure"]["closed"] is True
            assert bad_state["owner"] == "gone"
            assert "distinct child conversation identity" in bad_state["terminal_error"]["message"]
            # Parent is still alive and owned!
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            assert (await rig.client.acall("antigravity", operation="state", execution_id=peid))["owner"] == "owned"

            # 2. ACK-only setter on fork -> choices unverified, setup failed and closed by host
            rig.extra_env.pop("AGY_TEST_FORK_SAME_ID")
            rig.extra_env["AGY_TEST_ACK_ONLY"] = "1"
            ack_uuid = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="fork", execution_id=peid, host_uuid=ack_uuid)
            ack_child = rig.host.antigravity.sessions[ack_uuid]
            await ack_child.ready.wait()
            await until(lambda: (
                (rec := rig.host.store.agy_get("execution", ack_uuid)) is not None
                and rec.get("owner") == "gone"
                and (rec.get("close") or {}).get("state") == "closed"
                and ack_uuid not in rig.host.antigravity.sessions
            ))
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            ack_state = await rig.client.acall("antigravity", operation="state", execution_id="agy-" + ack_uuid)
            assert ack_state["ready"] is False
            assert ack_state["choices"]["verified"] is False
            assert ack_state["start_failure"]["code"] == "setup_failed"
            assert "readback" in ack_state["terminal_error"]["message"]
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_f2_resume_and_load_new_generation_history_verification_and_replay_suppression(tmp_path):
    """F2 (§3.5.5): resume and load refuse while owner is live, attach generation N+1 once gone,
    verify disk transcript continuity, suppress session/load replay from fabricating spend/calls,
    reassert choices with readback, and preserve old receipts and uncertain deliveries."""
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            _, s = await rig.launch()
            eid = s.record["execution_id"]
            orig_native = s.record["native_session_id"]
            orig_binding_hash = s.record["context_binding_hash"]

            mid1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                   message_uuid=mid1, original="gen1 turn", submitted="gen1 turn")
            await until(lambda: rig.host.store.agy_get("receipt", s.sid, mid1).get("completed"))

            # Cannot resume while owner is still live
            with pytest.raises(HostError, match="previous owner is 'owned'"):
                await rig.client.acall("antigravity", operation="resume", execution_id=eid)

            # Close gen 1 cleanly
            closed = await rig.client.acall("antigravity", operation="close", execution_id=eid, only_if_idle=True)
            assert closed["closed"] is True

            # Add a prior-gen incomplete delivery record to verify attachment never promotes it to delivered
            rig.host.store.agy_put("result", s.sid, {
                "result_id": "result-gen1-incomplete", "source_key": [orig_native, "c-old", "h-old"],
                "tool_call_id": "c-old", "tool_name": "mcp_workflowy_node", "source_bytes": 50,
                "source_sha256": "d" * 64, "state": "incomplete", "required": True,
                "generation": 1, "input_uuid": mid1, "completion_cursor": 1,
                "reason": "gen1 incomplete delivery",
            }, "result-gen1-incomplete")

            # Attach generation 2 via session/load (which emits replayed updates + phantom tool_call_update)
            loaded = await rig.client.acall("antigravity", operation="load", execution_id=eid)
            assert loaded["generation"] == 2
            s2 = rig.host.antigravity.sessions[s.sid]
            await s2.ready.wait()
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            st2 = await rig.client.acall("antigravity", operation="state", execution_id=eid)
            assert st2["ready"] is True
            assert st2["generation"] == 2
            assert st2["native_session_id"] == orig_native
            assert st2["context_binding_hash"] != orig_binding_hash
            assert st2["choices"]["verified"] is True and st2["choices"]["applied_effort"] == "xhigh"
            assert st2["attach_reconciliation"]["continuity_ok"] is True
            assert st2["load_replay_updates"] == 4
            # Replay MUST NOT have created a phantom tool call or reported_window spend from replay
            assert rig.host.store.agy_get("call", s.sid, "replayed-call-1") is None
            # Prior incomplete delivery stays incomplete (never promoted by attach!)
            assert rig.host.store.agy_get("result", s.sid, "result-gen1-incomplete")["state"] == "incomplete"
            assert st2["delivery"]["required_incomplete"] is True

            # Send a turn on gen 2
            mid2 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=2,
                                   message_uuid=mid2, original="gen2 follow-up", submitted="gen2 follow-up",
                                   only_if_idle=True)
            await until(lambda: rig.host.store.agy_get("receipt", s.sid, mid2).get("completed"))
            rep1 = await rig.client.acall("antigravity", operation="turn_reply", execution_id=eid, message_uuid=mid1)
            rep2 = await rig.client.acall("antigravity", operation="turn_reply", execution_id=eid, message_uuid=mid2)
            assert rep1["completed"] is True and "new:gen1 turn" in rep1["text"]
            assert rep2["completed"] is True and "load:gen2 follow-up" in rep2["text"]

            # Close gen 2, then attach gen 3 via session/resume
            closed2 = await rig.client.acall("antigravity", operation="close", execution_id=eid, only_if_idle=True)
            assert closed2["closed"] is True
            resumed = await rig.client.acall("antigravity", operation="resume", execution_id=eid)
            assert resumed["generation"] == 3
            s3 = rig.host.antigravity.sessions[s.sid]
            await s3.ready.wait()
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            st3 = await rig.client.acall("antigravity", operation="state", execution_id=eid)
            assert st3["ready"] is True and st3["generation"] == 3 and st3["attached_via"] == "resume"
            mid3 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=3,
                                   message_uuid=mid3, original="gen3 resumed", submitted="gen3 resumed",
                                   only_if_idle=True)
            await until(lambda: rig.host.store.agy_get("receipt", s.sid, mid3).get("completed"))
            rep3 = await rig.client.acall("antigravity", operation="turn_reply", execution_id=eid, message_uuid=mid3)
            assert rep3["completed"] is True and "resume:gen3 resumed" in rep3["text"]
        finally:
            await rig.finish()
    asyncio.run(scenario())


def test_a_force_close_mid_tool_then_resume_keeps_context_wait_and_inputs(tmp_path, monkeypatch):
    """A session force-closed in the middle of a tool call, then resumed ([ap:UMNHM5], Desk-385): Antigravity records
    the cut call as a GENERIC step with status CANCELED. The resumed generation reads it as a completed tool fact
    (agy_context.GENERIC_ENDS), so it keeps its context report, `seat wait` exits 0 and its input settles."""
    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            _, s = await rig.launch()
            eid = s.record["execution_id"]
            mid1 = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=1,
                                   message_uuid=mid1, original="hold midturn", submitted="hold midturn")
            await until(lambda: (tmp_path / "turn-gate.holding").exists())
            # Mid-turn, a tool call runs: its step is RUNNING.
            transcript = tmp_path / "brain" / s.record["native_session_id"] / ".system_generated/logs/transcript_full.jsonl"
            step = json.loads(transcript.read_bytes().splitlines()[-1])["step_index"] + 1
            running = json.dumps({"step_index": step, "status": "RUNNING", "type": "GENERIC", "source": "MODEL",
                                  "content": "run_command: sleep 90"})
            with transcript.open("ab") as out:
                out.write((running + "\n").encode())
            # The force close ends the witnessed frontend mid-call (on channels it SIGTERMs it; this pipes peer, held
            # inside the call, cannot answer session/close first).
            os.kill(s.process.pid, signal.SIGTERM)
            await until(lambda: (
                (rec := rig.host.store.agy_get("execution", s.sid)) is not None
                and rec.get("owner") == "gone"
                and (rec.get("release") or {}).get("released_at") is not None
                and s.sid not in rig.host.antigravity.sessions
            ))
            # Antigravity records the cut call in place: the same step, CANCELED.
            canceled = json.dumps({**json.loads(running), "status": "CANCELED", "error": "Tool execution was canceled"})
            transcript.write_bytes(transcript.read_bytes().replace(running.encode(), canceled.encode()))

            resumed = await rig.client.acall("antigravity", operation="resume", execution_id=eid)
            assert resumed["generation"] == 2
            s2 = rig.host.antigravity.sessions[s.sid]
            await s2.ready.wait()
            mid2 = str(uuid.uuid4())
            boundary = oc_landing.result_boundary(eid, s2.record["socket"], mid2)
            await rig.client.acall("antigravity", operation="send", execution_id=eid, generation=2,
                                   message_uuid=mid2, original="after the cut", submitted="after the cut",
                                   result_boundary=boundary, only_if_idle=True)
            # Its input settles: the resumed turn's rows are committed and its receipt is matched in them.
            await until(lambda: rig.host.store.agy_get("receipt", s.sid, mid2).get("completed"))
            source = rig.host.store.agy_get("source", s.sid, 2)
            assert source["ok"] and source["prefix_ok"], source
            assert [row["status"] for row in s2.transcript.rows() if row["step_index"] == step] == ["CANCELED"]
            publish_cards(rig.host.antigravity)  # the card publisher has run (part 1 R2)
            state = await rig.client.acall("antigravity", operation="state", execution_id=eid)
            assert state["attach_reconciliation"]["continuity_ok"] is True
            assert state["pending_inputs"] == [] and state["phase"] == "done", state
            assert state["delivery"]["required_incomplete"] is False
            # context_status: the generation's own helper asks with its binding.
            context = await rig.client.acall("antigravity", operation="context", execution_id=eid, generation=2,
                                             binding=rig.bindings[eid])
            assert context["ok"] is True and context["occupancy"], context
            # seat wait: done, with this input's attributed Result on the socket.
            note = "## Result\n" + boundary["marker"] + "\nResumed after the cut.\n"
            monkeypatch.setattr(oc_socket_wait, "read_socket", lambda socket: note)
            monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(rig.host.socket_path))
            code = await asyncio.to_thread(oc_seat.main, ["wait", eid, "--max", "10"])
            assert code == 0
        finally:
            await rig.finish()
    asyncio.run(scenario())


# --------------------------------------------------------------------------- F4 CLI Tests (against real local host)


def test_f4_cli_fork_base_conductor_self_fork_wait_forks_and_resume(tmp_path, monkeypatch, capsys):
    """F4 end-to-end against real local Host:
    - BACKEND_CAPABILITIES['antigravity']['resume'] is True
    - oc_seat fork --base agy-…
    - oc_seat fork --self from a Neon Conductor + conductor_fork_wait + wait --fork agy-…
    - oc_seat forks '[ap:PROG01]' (and --live)
    - oc_seat resume agy-… (check-only, ended re-attach via session/resume, live-idle follow-up)
    """
    assert oc_seat.BACKEND_CAPABILITIES["antigravity"]["resume"] is True
    assert oc_seat.backend_supports_resume("agy-00000000-1111-2222-3333-444444444444") is True

    async def scenario():
        rig = LifecycleHarness(tmp_path)
        await rig.start()
        try:
            monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(rig.host.socket_path))
            monkeypatch.setenv("OC_FIRST_INPUT_DIR", str(tmp_path / "first-inputs"))
            monkeypatch.setattr(oc_seat, "guard_socket", lambda *a, **k: None)
            monkeypatch.setattr(oc_seat, "conductor_of", lambda *a, **k: None)
            monkeypatch.setattr(oc_seat, "socket_title", lambda s, t, **k: f"{s} · {t or 'task'}")
            monkeypatch.setattr(oc_seat, "seal_warning", lambda *a, **k: None)
            monkeypatch.setattr(oc_seat, "manager_session", lambda: 362)
            monkeypatch.setattr(oc_seat, "root_is_quick", lambda p: True)
            monkeypatch.setattr(oc_seat, "fork_claude_prompt",
                                lambda *, sid, base, base_socket, socket, program: f"Fork {sid} of {base} on {socket}")

            # 1. Seed a plain worker seat and fork it via `oc_seat fork --base agy-… --no-wait`
            _, base_seat = await rig.launch(socket="[ap:BASE01]", program="[ap:PROG01]")
            base_eid = base_seat.record["execution_id"]
            mid_base = str(uuid.uuid4())
            await rig.client.acall("antigravity", operation="send", execution_id=base_eid, generation=1,
                                   message_uuid=mid_base, original="base work", submitted="base work")
            await until(lambda: rig.host.store.agy_get("receipt", base_seat.sid, mid_base).get("completed"))

            code = await asyncio.to_thread(
                oc_seat.main,
                ["fork", "--base", base_eid, "--socket", "[ap:JOB001]", "--no-wait"],
            )
            assert code == 0
            out = capsys.readouterr().out
            assert "🍴 FORK agy-" in out and f"fork of {base_eid}" in out
            child_records = [r for r in rig.host.store.agy_records("execution") if r.get("forked_from") == base_eid]
            assert len(child_records) == 1
            child_eid = child_records[0]["execution_id"]
            await until(lambda: rig.host.store.agy_get("receipt", child_eid[4:],
                                                       rig.host.store.agy_get("execution", child_eid[4:])["last_input_uuid"]).get("completed"))

            # 2. Test `oc_seat resume agy-… --check-only` while live (owned -> planning ref),
            # then close child_eid and verify ended check-only reports honest unknown, then real `resume --no-wait`
            live_check = await asyncio.to_thread(
                oc_seat.main, ["resume", child_eid, "--socket", "[ap:JOB002]", "--check-only"],
            )
            assert live_check == 0
            assert "planning ref" in capsys.readouterr().out

            closed = await rig.client.acall("antigravity", operation="close", execution_id=child_eid, only_if_idle=True)
            assert closed["closed"] is True

            check_code = await asyncio.to_thread(
                oc_seat.main, ["resume", child_eid, "--socket", "[ap:JOB002]", "--check-only"],
            )
            assert check_code == 0
            assert "context unknown" in capsys.readouterr().out

            res_code = await asyncio.to_thread(
                oc_seat.main, ["resume", child_eid, "--socket", "[ap:JOB002]", "--no-wait"],
            )
            assert res_code == 0
            res_out = capsys.readouterr().out
            assert f"📨 FOLLOW-UP sent to {child_eid} · generation 2" in res_out
            child_after = rig.host.store.agy_get("execution", child_eid[4:])
            assert child_after["generation"] == 2 and child_after["attached_via"] == "resume"
            await until(lambda: rig.host.store.agy_get("receipt", child_eid[4:], child_after["last_input_uuid"]).get("completed"))

            # 3. Seed a Neon Conductor, bind registry mock, and run `oc_seat fork --self` + `wait --fork` + `forks`!
            _, cond = await rig.launch(
                socket=None,
                program="[ap:PROG01]",
                labels={"standing_role": "conductor", "result_required": "false",
                        "program_core": "PROG01", "registry_n": 1},
            )
            cond_eid = cond.record["execution_id"]

            async def fake_current_conductor(program):
                return (cond_eid, 1) if program == "[ap:PROG01]" else None

            monkeypatch.setattr(oc_common, "current_conductor", fake_current_conductor)
            monkeypatch.setenv("AGY_CONTEXT_EXECUTION_ID", cond_eid)
            monkeypatch.setenv("AGY_CONTEXT_BINDING", rig.bindings[cond_eid])
            monkeypatch.setenv("AGY_CONTEXT_HOST_SOCKET", str(rig.host.socket_path))
            monkeypatch.delenv("CC_CONTEXT_EXECUTION_ID", raising=False)
            monkeypatch.delenv("OPENCODE_SESSION_ID", raising=False)

            fork_self_code = await asyncio.to_thread(
                oc_seat.main, ["fork", "--self", "--return", "[ap:RET001]", "--note", "check return"],
            )
            assert fork_self_code == 0
            fs_out = capsys.readouterr().out
            assert "🍴 CONDUCTOR FORK agy-" in fs_out
            assert "── account ──" in fs_out
            assert "account for [fork:" in fs_out
            assert "🍴 fork exit 0" in fs_out

            cforks = [r for r in rig.host.store.agy_records("execution") if r.get("forked_from") == cond_eid]
            assert len(cforks) == 1
            cfork_eid = cforks[0]["execution_id"]

            # 4. `wait --fork agy-…` recognizes the Conductor fork and replays its account cleanly
            wait_fork_code = await asyncio.to_thread(
                oc_seat.main, ["wait", "--fork", cfork_eid, "--max", "30"],
            )
            assert wait_fork_code == 0
            wf_out = capsys.readouterr().out
            assert "── account ──" in wf_out and "🍴 fork exit 0" in wf_out

            # 5. `oc_seat forks "[ap:PROG01]"` lists the Antigravity Conductor fork!
            monkeypatch.setattr(oc_seat, "oc_claude", oc_seat.oc_claude)
            forks_code = await asyncio.to_thread(oc_seat.main, ["forks", "[ap:PROG01]"])
            assert forks_code == 0
            forks_out = capsys.readouterr().out
            assert cfork_eid in forks_out and f"base {cond_eid}" in forks_out and "[ap:RET001]" in forks_out
        finally:
            await rig.finish()
    asyncio.run(scenario())
