"""Immutable H19 P4 acceptance tests for section 3.6 of locked Brief [ap:WQO4VR] rev 2.

This is the Stage 2 structured-reason track. It has no dependency on a sibling
H19 test module, and missing future exports are ordinary test failures.
"""
from __future__ import annotations

import copy
import json
from types import SimpleNamespace as NS

import pytest


SID = "cc-264034ef-5869-4883-96a3-67129eb9dfbe"
SEND = ("forgotten", "operator_force_closed", "closing", "unknown", "account_unknown", "not_ready",
        "own_turn", "pending_input", "wake_due", "retry", "bg_rpc_open", "episode_open")
CLOSE = ("card_behind", "gone", "closing", "owner_uncertain", "not_ready", "own_turn", "pending_input",
         "wake_due", "retry", "work_unknown", "schedule", "schedule_unknown", "advisory", "class_unknown",
         "never_started", "held", "not_settled", "grace")
BLOCK = ("observation_unknown", "forgotten", "closing", "process_not_alive", "process_not_ready",
         "turn_in_progress", "turn_unknown", "episode_open", "episode_unknown", "work_unknown", "work_running",
         "wake_pending", "wake_unknown", "pending_inputs", "retry", "recovery", "not_native_idle",
         "advisory", "held", "watched")
DIAG = (
    "not_card1", "writer_stalled", "writer_behind", "card_stale", "card_pending", "card1_missing", "card_unreadable",
    "coverage_unavailable", "forgotten", "process_starting", "turn_in_progress", "self_started_turn",
    "recovery_pending", "process_unknown", "turn_unknown", "closed_turn_unsettled", "closed_input_unsettled",
    "closed_episode_incomplete", "closed_pending_inputs", "closed_work_unfinished", "closed_work_unproved",
    "background_tasks_running", "wake_pending", "not_native_idle", "pending_inputs", "episode_open",
    "work_coverage_unknown", "wake_unknown", "episode_failed", "episode_interrupted", "watched_open",
    "collection_blocked", "collection_refused", "stalled", "close_stuck", "release_stuck",
    "host_durability_unhealthy", "incident_unpersisted", "work_unknown", "never_started", "socket_unresolved", "hold_orphaned",
    "work_cut_by_close", "orphan_descendant", "defunct_child", "class_unknown", "schedule", "schedule_unknown",
    "owner_uncertain", "envelope_unreviewed", "census", "infrastructure_error", "quota_halt", "launch_failed",
    "launch_blocked", "settings_mismatch", "escalations_pending", "recovery_failed", "input_undelivered",
    "turn_interrupted_by_exit", "terminal_error", "model_mismatch", "choices_unverified", "uncertain_input",
    "delivery_incomplete", "mcp_preload_failed", "setup_failed", "setup_refused",
)


def reason_api():
    import session_card
    assert hasattr(session_card, "reason_obj"), "H19 requires structured session-card reasons"
    return session_card


def current_card(**overrides):
    import session_card
    values = {
        "id": SID, "runtime": "claude", "generation": 1, "lifetime_class": "job",
        "process": {"state": "alive", "ready": True},
        "turn": {"state": "idle"},
        "episode": {"state": "closed", "outcome": "succeeded"},
        "work": {"coverage": "complete", "running": 0, "wake": "none", "native_idle": True},
        "schedule": {"coverage": "complete"},
        "settled_since": {"mono": 0, "at": 100, "boot_id": "fixture boot"},
    }
    values.update(overrides)
    return session_card.card(**values)


def structured(value, allowed):
    assert isinstance(value, dict), f"A live reason must be an object, not {value!r}"
    assert set(value) == {"code", "subtype", "detail"}
    assert value["code"] in allowed and ":" not in value["code"]
    assert value["subtype"] is None or ":" not in value["subtype"]
    json.dumps(value)


def test_reason_vocabularies_are_the_exact_closed_exports():
    sc = reason_api()
    assert sc.SEND_CODES == SEND
    assert sc.CLOSE_CODES == CLOSE
    assert sc.CLOSE_ELIGIBILITY_CODES == CLOSE + ("watched", "clock_not_supplied")
    assert sc.BLOCK_CODES == BLOCK
    assert sc.DIAG_CODES == DIAG


@pytest.mark.parametrize("name,codes", [
    ("SEND_CODES", SEND), ("CLOSE_CODES", CLOSE), ("CLOSE_ELIGIBILITY_CODES", CLOSE + ("watched", "clock_not_supplied")),
    ("BLOCK_CODES", BLOCK), ("DIAG_CODES", DIAG),
])
def test_reason_constructor_accepts_every_registered_code(name, codes):
    sc = reason_api()
    for code in codes:
        value = sc.reason_obj(code, allowed=getattr(sc, name))
        assert value == {"code": code, "subtype": None, "detail": None}


def test_reason_constructor_keeps_json_detail_separate_from_machine_identity():
    sc = reason_api()
    detail = {"message": "等待背景任务", "path": "name:with:colons", "count": 4}
    reason = sc.reason_obj("collection_blocked", subtype="own_turn", detail=detail, allowed=sc.DIAG_CODES)
    assert reason == {"code": "collection_blocked", "subtype": "own_turn", "detail": detail}
    structured(reason, DIAG)
    with pytest.raises((ValueError, TypeError)):
        sc.reason_obj("collection_blocked", detail=object(), allowed=sc.DIAG_CODES)
    with pytest.raises((ValueError, TypeError)):
        sc.reason_obj("collection_blocked", detail="x" * (sc.DETAIL_MAX_BYTES + 1), allowed=sc.DIAG_CODES)


@pytest.mark.parametrize("code,subtype", [
    ("collection_blocked:own_turn", None), ("collection_blocked", "own:turn"),
    ("collection_blocked", "has space"), ("collection_blocked", "9starts_with_a_number"),
    ("collection_blocked", "x" * 65), ("unregistered_code", None),
])
def test_reason_constructor_refuses_only_the_locked_closed_code_and_subtype_violations(code, subtype):
    sc = reason_api()
    with pytest.raises(ValueError):
        sc.reason_obj(code, subtype=subtype, allowed=sc.DIAG_CODES)


def test_item_rejects_a_colon_packed_live_reason():
    import session_card
    with pytest.raises(ValueError):
        session_card.item(SID, 1, "collection_blocked:own_turn", raised_at=100.0)


def test_item_has_a_structured_reason_and_a_three_slot_detail_free_key():
    import session_card
    detail = {"message": "A display detail may contain: punctuation"}
    entry = session_card.item(SID, 1, "collection_blocked", subtype="own_turn", raised_at=100.0, detail=detail)
    assert entry["reason"] == {"code": "collection_blocked", "subtype": "own_turn", "detail": None}
    assert entry["key"] == [SID, 1, {"code": "collection_blocked", "subtype": "own_turn"}]
    assert len(entry["key"]) == 3
    assert entry["detail"] == detail
    assert entry["disposed"] is None
    with pytest.raises(ValueError):
        session_card.item(SID, 1, "collection_blocked", subtype="own:turn", raised_at=100.0)


def test_item_accepts_a_validated_reason_object_without_packing_detail_into_identity():
    sc = reason_api()
    reason = sc.reason_obj("collection_blocked", subtype="own_turn", allowed=sc.DIAG_CODES)
    entry = sc.item(SID, 2, reason, raised_at=100.0, detail={"witness": "native"})
    assert entry["reason"] == reason
    assert entry["key"] == [SID, 2, {"code": "collection_blocked", "subtype": "own_turn"}]


def test_historical_normalizers_convert_the_old_reason_and_three_slot_item():
    sc = reason_api()
    expected = {"code": "collection_blocked", "subtype": "own_turn", "detail": None}
    assert sc.normalize_legacy_reason("collection_blocked:own_turn") == expected
    old = {"key": [SID, 1, "collection_blocked:own_turn"], "reason": "collection_blocked:own_turn",
           "raised_at": 100.0, "detail": {"old": True}, "disposed": None}
    normalized = sc.normalize_legacy_item(old)
    assert normalized["reason"] == expected
    assert normalized["key"] == [SID, 1, {"code": "collection_blocked", "subtype": "own_turn"}]
    assert normalized["detail"] == old["detail"]


@pytest.mark.parametrize("state,expected_code", [
    ("admitted", None), ("busy", "own_turn"), ("not_ready", "not_ready"),
    ("unknown", "unknown"), ("closing", "closing"),
])
def test_assessment_send_status_is_never_a_colon_string_and_carries_a_reason_object(state, expected_code):
    import session_card as sc
    card = None if state == "unknown" else current_card()
    if state == "busy":
        card["turn"]["state"] = "in_progress"
    elif state == "not_ready":
        card["process"]["ready"] = False
    elif state == "closing":
        card["close"]["state"] = "closing"
    answer = sc.assess(card)
    send = answer["work"]["can_receive_now"]
    assert send["status"] == ("admitted" if state == "admitted" else "busy" if state == "busy" else "refused")
    assert send["code"] == expected_code
    assert "reason" in send
    if expected_code is None:
        assert send["reason"] is None
    else:
        structured(send["reason"], SEND)
        assert send["reason"]["code"] == expected_code


@pytest.mark.parametrize("case,wanted_code,wanted_subtype", [
    ("unknown_observation", "observation_unknown", None),
    ("running_turn", "turn_in_progress", None),
    ("unknown_work", "work_unknown", None),
    ("background_advisory", "advisory", "background_level_unknown"),
    ("watched", "watched", None),
])
def test_settlement_blockers_are_structured_block_reasons(case, wanted_code, wanted_subtype):
    import session_card as sc
    card, context = current_card(), {}
    if case == "unknown_observation":
        card = None
    elif case == "running_turn":
        card["turn"]["state"] = "in_progress"
    elif case == "unknown_work":
        card["work"]["coverage"] = "unknown"
    elif case == "background_advisory":
        card["work"]["advisories"] = ["background_level_unknown"]
    else:
        context["watched_count"] = 1
    blockers = sc.assess(card, context=context)["work"]["settlement_blockers"]
    assert blockers
    for blocker in blockers:
        structured(blocker, BLOCK)
    assert any((value["code"], value["subtype"]) == (wanted_code, wanted_subtype) for value in blockers)


def test_assessment_diagnostics_preserve_collection_subtype_as_a_structured_code():
    import session_card as sc
    card = current_card()
    card["turn"]["state"] = "in_progress"
    before = copy.deepcopy(card)
    answer = sc.assess(card, context={"now_mono": 20000, "boot_id": "fixture boot"})
    codes = answer["diagnostics"]["codes"]
    assert codes
    for value in codes:
        structured(value, DIAG)
    assert any(value["code"] == "collection_blocked" and value["subtype"] == "own_turn" for value in codes)
    assert card == before


@pytest.mark.parametrize("case,wanted", [
    ("missing", "not_card1"), ("starting", "process_starting"), ("running", "turn_in_progress"),
    ("runtime_turn", "self_started_turn"), ("recovering", "recovery_pending"),
    ("background", "background_tasks_running"), ("failed", "episode_failed"),
])
def test_phase_reason_codes_are_closed_objects_not_english(case, wanted):
    sc = reason_api()
    card = current_card()
    if case == "missing":
        card = None
    elif case == "starting":
        card["process"]["state"] = "starting"
    elif case in ("running", "runtime_turn"):
        card["turn"].update(state="in_progress", started_by="runtime" if case == "runtime_turn" else "input")
    elif case == "recovering":
        card["work"]["recovery"] = True
    elif case == "background":
        card["work"]["running"] = 2
    else:
        card["episode"]["outcome"] = "failed"
    reasons = sc.phase_reason_codes(card)
    assert reasons
    for value in reasons:
        structured(value, DIAG)
    assert wanted in {value["code"] for value in reasons}
    assert all(isinstance(line, str) for line in sc.phase_reasons(card))


def test_phase_display_is_rendered_from_the_structured_producer_only(monkeypatch):
    sc = reason_api()
    calls = []

    def codes(card):
        calls.append(card)
        return [sc.reason_obj("process_starting", allowed=sc.DIAG_CODES)]

    def no_second_phase_read(*args, **kwargs):
        raise AssertionError("The display renderer must consume the structured reasons")

    monkeypatch.setattr(sc, "phase_reason_codes", codes)
    monkeypatch.setattr(sc, "_phase", no_second_phase_read, raising=False)
    shown = sc.phase_reasons(None)
    assert calls == [None]
    assert shown and all(isinstance(line, str) and line.strip() for line in shown)


def test_live_assessment_and_items_never_invoke_the_historical_normalizers(monkeypatch):
    sc = reason_api()

    def archive_only(*args, **kwargs):
        raise AssertionError("A live path called a historical normalizer")

    monkeypatch.setattr(sc, "normalize_legacy_reason", archive_only)
    monkeypatch.setattr(sc, "normalize_legacy_item", archive_only)
    card = current_card()
    card["work"]["advisories"] = ["background_level_unknown"]
    for reason in sc.assess(card)["work"]["settlement_blockers"]:
        structured(reason, BLOCK)
    structured(sc.item(SID, 1, "close_stuck", raised_at=100.0)["reason"], DIAG)


def test_host_collector_and_close_task_emit_structured_items(monkeypatch):
    from claude_headless import close_task, collector
    record = {"execution_id": SID, "generation": 1, "items": []}
    changed, entry = collector.write_item(record, "close_stuck", raised_at=100.0, detail={"step": "kill"})
    assert changed is True
    structured(entry["reason"], DIAG)
    assert entry["key"][2] == {"code": "close_stuck", "subtype": None}
    monkeypatch.setattr(close_task, "_save", lambda session: None)
    session = NS(record={"execution_id": SID, "generation": 2, "items": []})
    close_task.raise_item(session, "orphan_descendant", {"count": 1})
    emitted = session.record["items"][0]
    structured(emitted["reason"], DIAG)
    assert emitted["key"] == [SID, 2, {"code": "orphan_descendant", "subtype": None}]
