"""Immutable W1-F3 rev 2 §9.1, P1: real cards and the host's durable close seam.

The fixtures contain synthetic public identities. No native process or live service
is started. Context and launch drift are facts, never lifecycle admission rules.
"""
from copy import deepcopy
import json
from types import SimpleNamespace
import uuid

import pytest

import session_card as sc
from claude_headless import card_writer, close_task
from claude_headless.store import Store
from fixtures.w1_fixtures import T0, make_card1


CC = "cc-00000000-0000-4000-8000-000000000001"
AGY = "agy-00000000-0000-4000-8000-000000000002"
P = "[ap:PROG01]"
SOURCE = {"prefix_ok": True, "reconciled": True, "last_step": 0}
DELIVERY = {"results": [], "complete": True, "required_incomplete": False,
            "observation_pending": False}


def neon_record(**changes):
    return {
        "host_uuid": AGY[4:], "execution_id": AGY, "generation": 1,
        "native_session_id": str(uuid.UUID(int=3)), "owner": "owned", "state": "ready",
        "durability": "verified", "setup_complete": True, "choices": {"verified": True},
        "own_turn": "idle", "fully_idle": True, "turned_generation": 1,
        "tasks": {"coverage": "complete", "items": []}, "wake_pending": False,
        "pending_inputs": [], "unconsumed_inputs": [], "context_epoch": 0,
        "active_response": None, "final_response": {"stopReason": "end_turn"},
        "hook_coverage": {"state": "observed", "counts": {}},
        "schedule_scan": {"requests": {}, "prefix_through": 0, "live_from": 0},
        "schedule_denied": [], "labels": {"kind": "conductor"}, "program": P,
        "role": "conductor", "model": "gemini-4-neon", **changes,
    }


def claude_record(**changes):
    return {
        "execution_id": CC, "native_uuid": CC[3:], "generation": 1,
        "owner": "host", "state": "ready", "role": "Manager",
        "labels": {"kind": "manager", "manager_session": "[ap:MGR001]"},
        "primary_turn_open": False, "native_session_state": "idle",
        "pending_message_uuids": [], "last_activity_at": T0, **changes,
    }


def measured(source="claude_host", **changes):
    return {
        "state": "measured", "generation": 1, "occupancy_tokens": 175,
        "window_tokens": 200000, "measured_at": T0, "model": "fixture model",
        "message_id": "message-1", "source": source, "reason": None, **changes,
    }


def test_lifecycle_state_orthogonal_open_when_alive_and_work_unknown():
    """§6.4.3: lifecycle ownership precedes unknown work, but not stale observation."""
    for sid in (CC, AGY):
        for process in ("alive", "draining"):
            card = make_card1(sid)
            card["process"]["state"] = process
            card["work"]["coverage"] = "unknown"
            assert sc.phase(card) == "unknown"
            before = deepcopy(card)
            assert sc.lifecycle_state(card) == ("open", None), (sid, process)
            assessment = sc.assess(card, observed_at=T0, now=T0)
            assert assessment["lifecycle"]["state"] == "open"
            assert assessment["work"]["phase"] == "unknown"
            assert card == before

    base = make_card1(AGY)
    assert sc.lifecycle_state(None, fresh_socket_gone=True) == ("ended", "fresh_socket_gone")
    for value in (None, {"format": "card/old"}, {**base, "writer": {"behind": True}},
                  {**base, "writer": {"stalled": True}}):
        assert sc.lifecycle_state(value) == (None, None)
    latch = {"generation": 1, "mode": "forced", "at": T0,
             "decider": sc.decider("dan", "fixture")}
    assert sc.lifecycle_state({**base, "operator_force_closed": latch}, archived=True) == (
        "ended", "force_closed")
    forgotten = make_card1(AGY, forgotten=True, decider=sc.decider("history", "fixture"))
    assert sc.lifecycle_state(forgotten, archived=True) == ("ended", "trimmed")
    assert sc.lifecycle_state(make_card1(AGY, forgotten=True)) == ("ended", "forgotten")
    assert sc.lifecycle_state(base, archived=True) == ("ended", "archived")
    assert sc.lifecycle_state(make_card1(AGY, phase="starting")) == ("starting", None)
    for sid in (CC, AGY, "ses_w1f3"):
        unknown = make_card1(sid, phase="unknown")
        assert sc.lifecycle_state(unknown) == (None, None)
        assert sc.lifecycle_state(make_card1(sid, phase="waiting")) == ("open", None)
    assert sc.lifecycle_state(make_card1(CC, owner_gone=True)) == ("closed", None)
    assert sc.lifecycle_state(make_card1(
        CC, owner_gone=True, generation=0,
        faults=[{"code": "launch_failed", "detail": {"has_run_dir": False}}])) == (
            "ended", "launch_failed")
    assert sc.lifecycle_state(make_card1(
        CC, owner_gone=True, generation=0,
        faults=[{"code": "launch_failed", "detail": {"has_run_dir": True}}])) == ("closed", None)
    assert sc.lifecycle_state(make_card1(AGY, owner_gone=True)) == ("closed", None)
    assert sc.lifecycle_state(make_card1(AGY, owner_gone=True, native_id=None)) == (
        "ended", "no_native_id")
    absent_unknown = make_card1(AGY, owner_gone=True)
    absent_unknown["work"]["coverage"] = "unknown"
    absent_unknown["unknown"] = ["observation_pending"]
    assert sc.phase(absent_unknown) == "unknown"
    assert sc.lifecycle_state(absent_unknown) == (None, None)
    assert sc.lifecycle_state(make_card1(AGY, owner_gone=True, occupied=True)) == ("open", None)
    assert sc.lifecycle_state(make_card1("ses_w1f3", close_state="closed")) == ("closed", None)


def test_may_close_handover_allows_retired_conductor_protects_active():
    """§6.3.3, clarified by the Conductor in [ap:9KN8F3]: existing parked-wait facts only."""
    base = make_card1(AGY, program=P, lifetime_class="conductor", role="conductor")
    for marker in ({"running": 1}, {"running": 2}, {"wake": "pending"}, {"native_idle": False}):
        parked = deepcopy(base)
        parked["episode"]["state"] = "open"
        parked["work"].update(marker)
        original = deepcopy(parked)
        assert sc.may_close(parked, mode="handover")["ok"] is True, marker
        assert sc.may_close(parked, mode="operator")["code"] == "own_turn"
        assert parked == original
        for turn in ("in_progress", "unknown"):
            active = deepcopy(parked)
            active["turn"]["state"] = turn
            assert sc.may_close(active, mode="handover")["code"] == "own_turn"
            assert sc.may_close(active, mode="forced")["ok"] is True
        occupied = deepcopy(parked)
        occupied["episode"]["state"] = "closed"
        occupied["work"]["pending_inputs"] = 1
        assert sc.may_close(occupied, mode="handover")["code"] == "pending_input"
        held = deepcopy(parked)
        held["holds"] = [sc.hold("tenure", "program", admitted_at=T0 - 20,
                                admitted_by=sc.decider("keeper", "fixture"))]
        assert sc.may_close(held, mode="handover")["code"] == "held"
    work_free = deepcopy(base)
    work_free["episode"]["state"] = "open"
    assert sc.may_close(work_free, mode="handover")["code"] == "own_turn"
    # Historical compacted inputs are excluded by P2 upstream. No fabricated
    # retirement flag or new pending-input exemption is added to this card.
    for group, patch, code in (
        ("writer", {"behind": True}, "card_behind"),
        ("process", {"state": "absent"}, "gone"),
        ("close", {"state": "closing"}, "closing"),
        ("process", {"state": "unknown"}, "owner_uncertain"),
        ("process", {"ready": False}, "not_ready"),
        ("work", {"coverage": "unknown"}, "work_unknown"),
        ("schedule", {"coverage": "unknown"}, "schedule_unknown"),
    ):
        card = deepcopy(base)
        card.setdefault(group, {}).update(patch)
        assert sc.may_close(card, mode="handover")["code"] == code


def test_neon_close_clears_own_turn_and_absent_card_guard(tmp_path):
    """§6.3.1–2: old absent records and the actual persisted close both clear the turn."""
    force = {"generation": 1, "mode": "forced", "at": T0, "decider": sc.decider("dan", "fixture")}
    for change in ({"operator_force_closed": force}, {"close": {"state": "closed", "generation": 1}}):
        card = card_writer.neon_card(
            neon_record(owner="gone", own_turn="running", **change), source=SOURCE, delivery=DELIVERY)
        assert card["process"]["state"] == "absent"
        assert card["turn"]["state"] == "idle"
        assert "turn_interrupted_by_exit" not in {f["code"] for f in card["faults"]}
    crash = card_writer.neon_card(
        neon_record(owner="gone", own_turn="running"), source=SOURCE, delivery=DELIVERY)
    assert crash["turn"]["state"] == "idle"
    assert "turn_interrupted_by_exit" in {f["code"] for f in crash["faults"]}
    assert sc.phase(crash) == "attention"

    store = Store(tmp_path / "host")
    try:
        record = neon_record(own_turn="running", stop_omission_due_at=T0 + 30)
        session = SimpleNamespace(
            sid=record["host_uuid"], record=record, runtime=SimpleNamespace(store=store))
        session.save = lambda: store.agy_put("execution", session.sid, record)
        session.save()
        close_task._close(session, state="closed", finished_by="operator", closed_at=T0)
        persisted = store.agy_get("execution", session.sid)
        assert persisted["own_turn"] == "idle"
        assert persisted["own_turn_end_source"] == "close_admitted"
        assert persisted["stop_omission_due_at"] is None
    finally:
        store.db.close()


def test_claude_and_neon_card_public_account_and_display_zero_secrets():
    """§6.6.1–2: the card is the public projection, not the host account record."""
    account = {"label": "work", "identity": "u@x", "epoch": 3,
               "config_dir": "/secret", "token": "fixture secret", "credentials": "fixture secret"}
    display = {"cwd": "/fixture/project", "actual_model": "fixture model",
               "actual_effort": "high", "workflowy_ready": True, "quota_halt": None}
    records = [claude_record(account=deepcopy(account), **display),
               neon_record(account=deepcopy(account), **display)]
    for record, card in zip(records, (
        card_writer.claude_card(records[0], live=(True, None, False, None)),
        card_writer.neon_card(records[1], source=SOURCE, delivery=DELIVERY),
    )):
        assert card["account"] == {"label": "work", "identity": "u@x", "epoch": 3}
        assert card["display"] == display
        assert "/secret" not in json.dumps(card)
        assert "fixture secret" not in json.dumps(card)
        assert record["account"] == account
    assert sc._account({**account, "epoch": True}) == {"label": "work", "identity": "u@x"}
    assert sc._display({**display, "other": "not public"}) == display
    assert sc._display({"workflowy_ready": "yes"})["workflowy_ready"] is None
    neon = card_writer.neon_card(
        neon_record(choices={"verified": True, "model": "chosen model", "effort": "xhigh"}),
        source=SOURCE, delivery=DELIVERY)
    assert neon["display"]["actual_model"] == "chosen model"
    assert neon["display"]["actual_effort"] == "xhigh"


def test_card_context_validation_cap_512b_one_formula_and_prompt_drift_of():
    """§6.6.1–2: bounded typed evidence, one input formula, no effect on admission."""
    assert callable(getattr(sc, "_context", None)), "W1-F3 requires the pure card/1 context normalizer"
    assert sc.CONTEXT_STATES == ("measured", "unknown")
    assert sc.CONTEXT_SOURCES == ("claude_host", "neon_host", "opencode")
    assert sc.CONTEXT_MAX_BYTES == 512
    assert sc._context(None) is None
    with pytest.raises(ValueError):
        sc._context([])
    for patch in (
        {"state": "estimated"}, {"source": "private reader"}, {"generation": True},
        {"occupancy_tokens": -1}, {"occupancy_tokens": True}, {"window_tokens": 0},
        {"window_tokens": True}, {"measured_at": float("nan")}, {"measured_at": True},
    ):
        with pytest.raises(ValueError):
            sc._context(measured(**patch))
    long = measured(
        model="界" * 300, message_id="界" * 300, reason="界" * 300,
        planning_reference={"tokens": 100000, "clean_recall": 90000, "first_checkpoint": 70000,
                            "source": "界" * 100, "private": "discard"},
        advisory={"target_fraction": .8, "target_tokens": 80000, "preparation_fraction": .7,
                  "strong_landing_fraction": .9, "fraction_used": .175,
                  "advice": "discard", "basis": "discard", "enforcement": "discard"})
    original = deepcopy(long)
    normalized = sc._context(long)
    assert normalized == sc._context(long) and long == original
    assert len(json.dumps(normalized, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False).encode("utf-8")) <= 512
    for key, cap in (("model", 64), ("message_id", 64), ("reason", 96)):
        assert normalized.get(key) is None or len(normalized[key]) <= cap
    assert len(normalized["planning_reference"].get("source") or "") <= 48
    assert "private" not in normalized["planning_reference"]
    assert not {"advice", "basis", "enforcement"} & normalized["advisory"].keys()
    unknown = sc._context(measured(
        state="unknown", advisory={"target_fraction": .8, "fraction_used": .9}))
    assert unknown["occupancy_tokens"] is unknown["measured_at"] is None
    assert unknown["advisory"].get("fraction_used") is None

    call = {"generation": 1, "usage": {"input_tokens": 100, "cache_read_input_tokens": 50,
                                     "cache_creation_input_tokens": 25, "output_tokens": 9999},
            "model": "fixture model", "message_id": "message-1", "measured_at": T0}
    record = claude_record(last_completed_model_call=call, context_windows={"fixture model": 200000})
    ctx = card_writer._claude_context(record)
    assert ctx["state"] == "measured" and ctx["occupancy_tokens"] == 175
    assert ctx["source"] == "claude_host" and ctx["window_tokens"] == 200000
    assert card_writer._claude_context({**record, "generation": 2})["state"] == "unknown"
    assert card_writer.claude_card(record, live=(True, None, False, None))["context"] == sc._context(ctx)
    fat = {"ok": True, "generation": 1, "occupancy": 150, "reported_window": 1048576,
           "as_of": T0, "invocation": {"model": "gemini-4-neon", "step_index": 3, "cursor": "step-3",
                                     "input_tokens": 100, "cache_read_tokens": 50, "output_tokens": 9999},
           "planning_reference": {"tokens": 100000, "source": "fixture"},
           "advisory": {"target_fraction": .8, "fraction_used": .0015}}
    neon = card_writer.neon_card(neon_record(), source=SOURCE, delivery=DELIVERY, context=fat)
    assert neon["context"]["state"] == "measured" and neon["context"]["occupancy_tokens"] == 150
    compacted = card_writer.neon_card(
        neon_record(context_epoch=1), source=SOURCE, delivery=DELIVERY,
        context={**fat, "ok": False, "occupancy": None, "reason": "context epoch advanced"})
    assert compacted["context"]["state"] == "unknown"
    assert compacted["context"]["occupancy_tokens"] is None
    assert compacted["context"]["advisory"].get("fraction_used") is None

    for raw in (" a, b, a, ", ["a", " b ", "a"], ("a", "b", "a")):
        base = make_card1(AGY)
        evidence = deepcopy(base)
        evidence["labels"]["prompt_drift"] = raw
        evidence["context"] = sc._context(ctx)
        assert sc.prompt_drift_of(evidence) == ["a", "b"]
        assert sc.assess(evidence)["identity"]["prompt_drift"] == ["a", "b"]
        assert evidence["faults"] == base["faults"] and evidence["unknown"] == base["unknown"]
        for read in (sc.phase, sc.lifecycle_state, sc.may_send):
            assert read(evidence) == read(base)
        assert sc.may_close(evidence, mode="operator") == sc.may_close(base, mode="operator")
    for value in (None, {}, {"labels": None}, {"labels": {"prompt_drift": " , "}}):
        assert sc.prompt_drift_of(value) is None
    old = sc.card(id=CC, runtime="claude")
    assert "context" not in old and "display" not in old
    constructed = sc.card(id=CC, runtime="claude", context=ctx, display={"cwd": "/fixture"})
    assert constructed["format"] == "card/1" and sc.CARD_MAX_BYTES == 16 * 1024
    assert constructed["context"] == sc._context(ctx)
