"""W1-G R1 pure close-policy proofs. Engine and actuator proofs are still owed at G5."""
from __future__ import annotations

import copy

import pytest

import session_card as sc


def handover_card(**changes):
    """A current native Conductor card, with no borrowed host fixture or live actuator."""
    result = {
        "format": "card/1", "id": "agy-handover-fixture", "runtime": "neon", "generation": 1,
        "class": "conductor", "forgotten": None, "writer": {"stalled": False, "behind": False},
        "process": {"state": "alive", "ready": True, "witness": {"pid": 123}},
        "close": {"state": "none"}, "turn": {"state": "idle"}, "episode": {"state": "closed"},
        "work": {"pending_inputs": 0, "recovery": False, "running": 0, "wake": "none",
                 "native_idle": True, "retry": False, "coverage": "complete", "advisories": []},
        "schedule": {"calls": [], "coverage": "complete"}, "holds": [], "settled_since": None,
    }
    for group, values in changes.items():
        if isinstance(values, dict) and isinstance(result.get(group), dict):
            result[group].update(values)
        else:
            result[group] = values
    return result


@pytest.mark.parametrize(("changes", "code"), [
    ({"writer": {"behind": True}}, "card_behind"),
    ({"writer": {"stalled": True}}, "card_behind"),
    ({"forgotten": {"at": 1}}, "gone"),
    ({"process": {"state": "absent"}}, "gone"),
    ({"process": {"state": "none"}}, "gone"),
    ({"close": {"state": "closing"}}, "closing"),
    ({"process": {"state": "unknown"}}, "owner_uncertain"),
    ({"process": {"state": "starting"}}, "not_ready"),
    ({"process": {"state": "draining"}}, "not_ready"),
    ({"process": {"ready": False}}, "not_ready"),
    ({"turn": {"state": "in_progress"}}, "own_turn"),
    ({"turn": {"state": "unknown"}}, "own_turn"),
    ({"episode": {"state": "open"}}, "own_turn"),
    ({"work": {"pending_inputs": 1, "recovery": True}}, "pending_input"),
    ({"work": {"retry": True}}, "retry"),
    ({"work": {"coverage": "unknown"}}, "work_unknown"),
    ({"schedule": {"calls": [{"id": "timer"}]}}, "schedule"),
    ({"schedule": {"coverage": "unknown"}}, "schedule_unknown"),
    ({"work": {"advisories": ["background_level_unknown"]}}, "advisory"),
    ({"class": "job", "episode": {"state": "none"}}, "never_started"),
    ({"holds": [{"class": "tenure", "ref": "program", "released": None}]}, "held"),
])
def test_w1_g_handover_preserves_each_locked_refusal(changes, code):
    card = handover_card(**changes)
    before = copy.deepcopy(card)
    assert sc.may_close(card, mode="handover") == {"ok": False, "code": code, "eligible_at": None}
    assert card == before


@pytest.mark.parametrize("work", [
    {"recovery": True},
    {"wake": "pending"},
    {"running": 2},
    {"native_idle": False},
    {"recovery": True, "wake": "pending", "running": 2, "native_idle": False},
])
def test_w1_g_handover_bypasses_only_recovery_and_background_waits(work):
    card = handover_card(work=work)
    assert sc.may_close(card, mode="handover")["ok"] is True
    assert sc.may_close(card, mode="operator")["ok"] is False


@pytest.mark.parametrize("since", [
    None,
    {"at": 100, "mono": 100, "boot_id": "old boot"},
    {"at": 100, "mono": 100, "boot_id": "current boot"},
])
def test_w1_g_handover_needs_no_settlement_clock_or_three_hour_grace(since):
    card = handover_card(settled_since=since)
    assert sc.may_close(card, mode="handover")["ok"] is True
    assert sc.may_close(card, mode="automatic", now_mono=101, boot_id="current boot")["ok"] is False


def test_w1_g_handover_does_not_change_historical_forced_mode():
    assert sc.CLOSE_MODES == ("automatic", "handover", "operator", "forced", "final")
    for mode in ("force", "setup_cleanup"):
        with pytest.raises(ValueError):
            sc.may_close(handover_card(), mode=mode)
    active = handover_card(turn={"state": "in_progress"}, work={"pending_inputs": 1})
    assert sc.may_close(active, mode="forced")["ok"] is True
    assert sc.may_close(active, mode="handover")["code"] == "own_turn"
    assert not hasattr(sc, "stalled_bound")
