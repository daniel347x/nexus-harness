"""P3 W1.2: one card verdict, stored evidence and removal of the old phase readers."""
import ast
from pathlib import Path

import pytest

import oc_agy
import oc_claude
import oc_seat
import seat_turn as st
import session_card as sc
from engine.meta import rules
from test_seat_turn_card import AGY, CC, OC, fixture_card


def phase_card(phase, runtime="opencode", sid=OC):
    card = fixture_card(sid, runtime)
    if phase == "starting":
        card["process"]["state"] = "starting"
    elif phase == "running":
        card["turn"]["state"] = "in_progress"
    elif phase == "waiting":
        card["work"]["running"] = 1
    elif phase == "recovering":
        card["work"]["recovery"] = True
    elif phase == "attention":
        card["episode"]["outcome"] = "failed"
    elif phase == "gone":
        card["forgotten"] = {"at": 1, "decider": sc.decider("history", "fixture")}
    elif phase == "unknown":
        card["writer"] = {"tick_age_ms": 40000, "stalled": True}
    return card


@pytest.mark.parametrize("runtime,sid", [("opencode", OC), ("claude", CC), ("neon", AGY)])
@pytest.mark.parametrize("phase", sc.PHASES)
def test_turn_end_matches_the_pure_card_functions(runtime, sid, phase):
    card = phase_card(phase, runtime, sid)
    got = st._card_turn(card)
    assert got.phase == sc.phase(card)
    assert got.reasons == tuple(sc.phase_reasons(card))
    assert got.resumable == bool(sc.may_send(card).get("resume"))
    assert got.evidence["card"] == card


def test_all_census_keys_remain_present():
    got = st._card_turn(fixture_card())
    assert set(got.evidence) >= {"card", "session", "messages", "idle", "record", "receipt", "recovery",
                                 "result", "busy_kinds", "input_id"}


@pytest.mark.parametrize("outcome", ["failed", "interrupted"])
def test_episode_error_is_not_lost_when_only_its_outcome_is_on_the_card(outcome):
    card = fixture_card(CC, "claude")
    card["episode"]["outcome"] = outcome
    turn = st._card_turn(card)
    assert turn.phase == "attention" and turn.error["category"] == outcome


def test_open_watches_use_the_engine_rule_once(monkeypatch):
    calls = []
    def reading(card, *, watched=0):
        calls.append((card, watched))
        return "waiting"
    monkeypatch.setattr(rules, "reading", reading, raising=False)
    card = fixture_card(CC, "claude")
    got = st._card_turn(card, watched=2)
    assert got.phase == "waiting" and calls == [(card, 2)]


def test_existing_receipt_only_question_still_judges_its_exact_input():
    receipt = {"completed": True, "message_uuid": "question", "results": [
        {"result": "The exact answer.", "is_error": False}]}
    got = st.turn_end(CC, receipt=receipt)
    assert got.phase == "done" and got.evidence["result"]["result"] == "The exact answer."


def test_supplied_card_is_not_read_again(monkeypatch):
    card = fixture_card()
    monkeypatch.setattr(st, "card", lambda *_: pytest.fail("A supplied card must not be read again"))
    monkeypatch.setattr(st, "_stored_evidence", lambda *_args, **_kw: {}, raising=False)
    monkeypatch.setattr(st, "_watched", lambda *_: 0, raising=False)
    assert st.turn_end(OC, record=card).phase == "done"


def test_np1_and_no_claude_phase_read_calls_remain():
    for module, names in [(oc_agy, ("_turn_end",)), (oc_claude, ("_turn_end",)),
                          (oc_seat, ("_turn_end", "wait_phase"))]:
        assert all(not hasattr(module, name) for name in names)
    tree = ast.parse(Path(oc_claude.__file__).read_text())
    assert not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_seat_phase_typed"
                   for n in ast.walk(tree))
