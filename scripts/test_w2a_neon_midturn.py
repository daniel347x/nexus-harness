"""Immutable T6: P0 Branch A, real native admission and exact retained chunk proof.

The positive turn path uses a scripted offline ACP peer with real Native,
writer, host, adapter, transcript, codec and verifier behavior. A separate
source-gap fixture supplies an explicitly incomplete prefix.
"""
from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
import uuid

import pytest

import session_card
from claude_headless.agy_context import Transcript
from claude_headless.agy_delivery import Delivery
from claude_headless.store import Store as HostStore
from engine.door import AgyAdapter, SEND_BUSY
from test_agy_context import model_row, record_at, source_at
from test_agy_delivery import post
from test_session_card import neon_card


P0_VERDICT = "BRANCH_A_ADMITS_OPTION_3"
def _large_read(tmp_path, *, interleaved=True):
    """Drive an actual continuous source prefix, not a fake codec or a fabricated delivery proof."""
    store = HostStore(tmp_path / "host-store")
    record = record_at(tmp_path)
    raw = ("A retained large Workflowy read with Unicode é.\r\n" * 400).encode("utf-8")
    owner, observer = Delivery(store, record), Transcript(store, record)
    rows = [
        {"step_index": 0, "status": "DONE", "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "content": "The first exact user input"},
        model_row(1),
        {"step_index": 2, "status": "DONE", "type": "GENERIC", "source": "MODEL",
         "content": "A completed tool step"},
    ]
    source = source_at(tmp_path, record, rows)
    prefix = observer.observe(source)
    assert prefix["ok"] and prefix["last_step"] == 2
    owner.retain(post(tmp_path, record, raw, step=2, call="large retained read"), 1)
    if interleaved:
        rows.append({
            "step_index": 3, "status": "DONE", "type": "USER_INPUT", "source": "USER_EXPLICIT",
            "content": "A concurrent mid-turn user message",
        })
        source = source_at(tmp_path, record, rows)
    payload = {**source, "hookEventName": "PreInvocation", "initialNumSteps": 4, "invocationNum": 2}
    return store, record, owner, observer, rows, raw, prefix, payload


async def _native_large_read(tmp_path, monkeypatch=None, *, first_only=False):
    """Use real Native-produced turn evidence and ordinary existing MCP hooks, not invented record fields."""
    from test_neon_bg_send import RollingHandoffHarness, ROLLING_HANDOFF_PEER
    from test_agy_runtime import until
    import oc_backend

    raw = ("A retained large Workflowy read with Unicode é.\r\n" * 400).encode("utf-8")
    rig = RollingHandoffHarness(tmp_path)
    # The offline peer performs a real PostToolUse hook and emits the SDK
    # response as native rows. Only peer protocol behavior is synthetic.
    anchor = '''            row("PLANNER_RESPONSE", "MODEL", f"MID_{tag}", model="gemini-4-neon-xhigh",
                input_tokens=100, cache_read_tokens=20, output_tokens=7, created_at="2026-12-08T12:00:01Z")'''
    retained = r'''
            if tag == "m1":
                call = {"id": "T6 retained read", "name": "mcp_workflowy_node",
                        "args": {"verb": "read", "params": {"node_handle": "[ap:FIXTUR]"}}}
                hook("PreToolUse", toolCall=call)
                tool_step = row("GENERIC", "MODEL", "A completed Workflowy read")
                output = root / ".system_generated" / "steps" / str(tool_step) / "output.txt"
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(("A retained large Workflowy read with Unicode é.\r\n" * 400).encode("utf-8"))
                banner = ("The tool's output was truncated due to being too long. You can find the full output "
                          f"in a file at {output.as_uri()}.\n\nHere is a preview with the middle of the output truncated:\n"
                          "preview only")
                hook("PostToolUse", toolCall=call, stepIdx=tool_step, error="", result=banner)
'''
    before_invoke = '        hook("PreInvocation", initialNumSteps=step, invocationNum=turn_no)'
    inject = r'''        injection = hook("PreInvocation", initialNumSteps=step, invocationNum=turn_no)
        for chunk_no, chunk in enumerate(injection.get("injectSteps") or []):
            row("USER_INPUT", "SYSTEM_SDK", "<USER_REQUEST>\n" + chunk["userMessage"] + "\n</USER_REQUEST>")
            if chunk_no == 0:
                row("GENERIC", "MODEL", "An accounted interleaved tool step")
'''
    assert ROLLING_HANDOFF_PEER.count(anchor) == 1
    assert ROLLING_HANDOFF_PEER.count(before_invoke) == 1
    peer = ROLLING_HANDOFF_PEER.replace(anchor, anchor + retained).replace(before_invoke, inject)
    rig.peer.write_text(peer)
    await rig.start()
    try:
        _, native = await rig.launch()
        eid = native.record["execution_id"]
        first_id, second_id = str(uuid.uuid4()), str(uuid.uuid4())
        await rig.client.acall(
            "antigravity", operation="send", execution_id=eid, generation=1, message_uuid=first_id,
            original="m1:nostop_then_park", submitted="m1:nostop_then_park", only_if_idle=True,
        )
        await until(lambda: (rig.gate_dir / "parked_m1").exists()
                    and (rig.host.store.agy_get("receipt", native.sid, first_id) or {}).get("consumed") is True)
        owner = Delivery(rig.host.store, native.record)
        results = owner.results()
        assert len(results) == 1 and results[0]["source_sha256"] == hashlib.sha256(raw).hexdigest()
        assert owner.report()["complete"] is False
        if first_only:
            return
        assert monkeypatch is not None
        rig.client.health = await rig.client.acall("health")
        monkeypatch.setattr(oc_backend, "connect", lambda *args, **kwargs: rig.client)
        admitted = await asyncio.to_thread(
            AgyAdapter().send_prepared, eid, "m2:early_before_consume",
            message_id=second_id, when="now",
        )
        assert admitted.state in ("pending", "delivered") and admitted.code != SEND_BUSY
        await until(lambda: (rig.gate_dir / "released_early_m2").exists())
        assert native.record["own_turn"] == "running"
        assert owner.report()["complete"] is False, (
            "A newer input cannot hide an incomplete read from the same actual continuous Native turn"
        )
        (rig.gate_dir / "run_m2.go").write_text("Run the second input")
        await until(lambda: (rig.gate_dir / "parked_m2").exists()
                    and (rig.host.store.agy_get("receipt", native.sid, second_id) or {}).get("consumed") is True)
        # Native's own hooks observe the real transcript and reconcile the
        # existing codec proof; the test supplies no proof or turn fields.
        results = owner.results()
        assert len(results) == 1 and results[0]["proof"]["delivered"] is True
        assert results[0]["proof"]["reconstructed_bytes"] == len(raw)
        assert results[0]["proof"]["reconstructed_sha256"] == hashlib.sha256(raw).hexdigest()
        assert owner.report()["complete"] is True
    finally:
        (rig.gate_dir / "run_m2.go").write_text("Release the private peer")
        (rig.gate_dir / "wake_m2.go").write_text("Finish the private peer")
        await rig.finish()


@pytest.mark.exclusive
def test_neon_midturn_admission_and_chunk_residency(tmp_path, monkeypatch):
    """Section 9.1's named Branch A test uses actual turn and exact native range evidence."""
    assert P0_VERDICT == "BRANCH_A_ADMITS_OPTION_3"
    assert session_card.NEON_BG_PROMPT_SUPPORTED is True
    active = neon_card(
        turn={"state": "in_progress"}, episode={"state": "open", "consumed": True},
        work={"pending_inputs": 0, "unconsumed_inputs": 0, "running": 0, "native_idle": False, "wake": "none"},
    )
    assert session_card.may_send(active, only_if_idle=False)["ok"] is True
    assert session_card.may_send(active, only_if_idle=True)["code"] == "own_turn"
    asyncio.run(_native_large_read(tmp_path, monkeypatch))


@pytest.mark.exclusive
def test_large_read_fixture_uses_the_real_native_posttool_hook_and_codec(tmp_path):
    """A preservation check proves the native fixture before unbuilt P6 behavior is reached."""
    asyncio.run(_native_large_read(tmp_path, first_only=True))


def test_an_unaccounted_step_gap_is_not_permission_to_inject_chunks(tmp_path):
    store, record, owner, observer, rows, raw, prefix, payload = _large_read(tmp_path, interleaved=False)
    try:
        response = owner.prepare(payload, "T6 missing native step", continuity=prefix, watermark=1)
        assert not response.get("injectSteps")
        assert not any(row.get("proof", {}).get("delivered") for row in owner.results())
    finally:
        store.db.close()


@pytest.mark.parametrize("groups,code", [
    ({"turn": {"state": "unknown"}}, "unknown"),
    ({"work": {"pending_inputs": 1, "unconsumed_inputs": 1}}, "pending_input"),
    ({"work": {"wake": "pending"}}, "wake_due"),
    ({"work": {"retry": True}}, "retry"),
    ({"work": {"wake": "unknown"}}, "unknown"),
    ({"process": {"state": "starting", "ready": False}}, "not_ready"),
    ({"close": {"state": "closing"}}, "closing"),
], ids=["unknown turn", "pending input", "wake due", "native retry", "unknown wake",
        "not ready", "closing"])
def test_now_waives_only_the_active_own_turn_gate(groups, code):
    card = neon_card(turn={"state": "in_progress"})
    for key, value in groups.items():
        card[key] = {**card.get(key, {}), **value}
    assert session_card.may_send(card, only_if_idle=False)["code"] == code


def test_parked_wait_and_explicit_unsupported_background_refusal_are_preserved():
    card = neon_card(
        turn={"state": "idle"}, episode={"state": "open", "consumed": True},
        work={"pending_inputs": 1, "unconsumed_inputs": 0, "running": 1, "native_idle": False, "wake": "none"},
    )
    assert session_card.may_send(card, only_if_idle=True)["ok"] is True
    assert session_card.may_send(card, only_if_idle=False, bg_prompt_supported=False)["code"] == "bg_rpc_open"


@pytest.mark.exclusive
def test_real_neon_adapter_admits_active_input_and_early_reply_does_not_end_the_turn(tmp_path, monkeypatch):
    from test_neon_bg_send import RollingHandoffHarness
    from test_agy_runtime import until
    import oc_backend

    async def run():
        rig = RollingHandoffHarness(tmp_path)
        await rig.start()
        try:
            _, native = await rig.launch()
            eid = native.record["execution_id"]
            mid1, mid2, idle_mid = str(uuid.uuid4()), str(uuid.uuid4()), str(uuid.uuid4())
            first = await rig.client.acall(
                "antigravity", operation="send", execution_id=eid, generation=1, message_uuid=mid1,
                original="m1:nostop_then_park", submitted="m1:nostop_then_park", only_if_idle=True,
            )
            await until(lambda: (rig.gate_dir / "parked_m1").exists()
                        and (rig.host.store.agy_get("receipt", native.sid, mid1) or {}).get("consumed") is True)
            assert native.record["own_turn"] == "running"
            assert native.record["unconsumed_inputs"] == []
            rig.client.health = await rig.client.acall("health")
            monkeypatch.setattr(oc_backend, "connect", lambda *args, **kwargs: rig.client)
            adapter = AgyAdapter()
            refused = await asyncio.to_thread(
                adapter.send_prepared, eid, "An idle input must wait", message_id=idle_mid, when="idle",
            )
            assert refused.state == "refused" and refused.code == SEND_BUSY
            metadata = {
                "mail_id": 6, "mail_kind": "steer", "author_kind": "agent_steer", "sender_addr": "manager",
            }
            admitted = await asyncio.to_thread(
                adapter.send_prepared, eid, "m2:early_before_consume", message_id=mid2, when="now",
                mail_meta=metadata,
            )
            assert admitted.state in ("pending", "delivered") and admitted.code != SEND_BUSY
            await until(lambda: (rig.gate_dir / "released_early_m2").exists()
                        and (rig.host.store.agy_get("receipt", native.sid, mid1) or {}).get("completed") is True)
            second = rig.host.store.agy_get("receipt", native.sid, mid2)
            assert second["mail"] == metadata and second["author_kind"] == "agent_steer"
            assert set(native.record["active_responses"]) == {second["rpc_id"]}
            assert first["rpc_id"] not in native.record["active_responses"]
            assert native.record["own_turn"] == "running" and not native.record.get("protocol_unknown_reason")
            assert native.record["hook_coverage"]["state"] == "observed"
            (rig.gate_dir / "run_m2.go").write_text("Run the second input")
            (rig.gate_dir / "wake_m2.go").write_text("Finish the second input")
            await until(lambda: (rig.host.store.agy_get("receipt", native.sid, mid2) or {}).get("completed") is True)
            assert native.record["own_turn"] == "idle"
        finally:
            (rig.gate_dir / "run_m2.go").write_text("Release the private peer")
            (rig.gate_dir / "wake_m2.go").write_text("Finish the private peer")
            await rig.finish()
    asyncio.run(run())


def test_cf32_reply_bounding_and_secondary_end_of_turn_grace_remain_intact(tmp_path):
    from test_neon_bg_send import test_cf32_rolling_handoff_oc_ask_returns_at_stop_fully_idle_false_without_wake_concat
    from claude_headless import antigravity
    assert antigravity.STOP_OMISSION_GRACE_S == 5.0
    test_cf32_rolling_handoff_oc_ask_returns_at_stop_fully_idle_false_without_wake_concat(tmp_path)


def test_the_brittle_whole_stream_equality_check_is_removed():
    import re
    path = Path(__file__).resolve().parent / "claude_headless" / "agy_delivery.py"
    assert not re.search(r"last_step.*!=.*after", path.read_text())


@pytest.mark.parametrize("case,code", [
    ("forgotten", "forgotten"),
    ("operator closed", "operator_force_closed"),
    ("unknown resume account", "account_unknown"),
    ("idle open episode", "episode_open"),
])
def test_active_turn_waiver_preserves_the_other_named_admission_boundaries(case, code):
    card = neon_card(turn={"state": "in_progress"})
    if case == "forgotten":
        card["forgotten"] = True
    elif case == "operator closed":
        card["operator_force_closed"] = True
    elif case == "unknown resume account":
        card["process"] = {**card["process"], "state": "absent"}
        card["account"] = None
    else:
        card["turn"] = {**card["turn"], "state": "idle"}
        card["episode"] = {**card["episode"], "state": "open", "consumed": True}
        card["work"] = {
            **card["work"], "pending_inputs": 0, "unconsumed_inputs": 0,
            "running": 0, "native_idle": True, "wake": "none",
        }
    assert session_card.may_send(card, only_if_idle=False)["code"] == code
