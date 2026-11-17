"""Manager hysteresis observes looks, not delivery retries or allocation changes."""
import copy

import pytest

import oc_allocator_loop as loop


@pytest.fixture
def notices(monkeypatch, tmp_path):
    sent = []

    def record_action(record, path, action, *, execute=False):
        if execute:
            action["receipt"] = {"delivery_state": "delivered"}
            action["result"] = {}
            sent.append(copy.deepcopy(action))
        record["actions"].append(action)

    def forbidden(*args, **kwargs):
        raise AssertionError("a notice test attempted a real launcher call")

    monkeypatch.setattr(loop, "record_action", record_action)
    monkeypatch.setattr(loop, "_launch", forbidden)

    def observe(state, number, present, *, kind="overhead_notice", margins=None):
        record = {"look": 1000 + number * 900, "actions": [],
                  "allocation": {"mode": "dry_run", "needs_you": [], "notes": []},
                  "manager_notice_margins": margins or {}}
        for key in present:
            loop.manager_notice(record, tmp_path / "look.json", {
                "id": f"{key}-{number}", "key": key, "kind": kind, "at": record["look"],
                "pool": "claude", "decision_kind": "recommendation", "mode": "dry_run",
                "text": f"{key}: the Conductor overruns its bucket.",
                "signature": {"seat": "opus55-xhigh"}})
        loop.flush_manager_notices(record, tmp_path / "look.json", state)
        return record

    return observe, sent


def test_flapping_recommendation_sends_nothing(notices):
    observe, sent = notices
    state = loop.initial_state()
    for number, present in enumerate((["over"], [], ["over"], [])):
        observe(state, number, present)
    assert sent == []


def test_two_consecutive_looks_send_once_and_never_resend(notices):
    observe, sent = notices
    state = loop.initial_state()
    first = observe(state, 0, ["over"])
    assert sent == [] and first["allocation"]["needs_you"] == []
    observe(state, 1, ["over"])
    assert len(sent) == 1 and "New:" in sent[0]["text"]
    observe(state, 2, ["over"])
    assert len(sent) == 1


def test_overrun_and_clear_past_five_percent_send_immediately(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .051}})
    assert len(sent) == 1
    observe(state, 1, [], margins={"over": {"clear": .051}})
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 2, [])
    assert len(sent) == 2


def test_a_small_clear_must_hold_two_looks_and_a_flap_cancels_it(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .06}})
    observe(state, 1, [])
    assert len(sent) == 1
    observe(state, 2, ["over"])
    assert len(sent) == 1
    observe(state, 3, [])
    assert len(sent) == 1
    observe(state, 4, [])
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 5, [])
    assert len(sent) == 2


@pytest.mark.parametrize("kind", ["login_notice", "later_kind"])
def test_a_kind_without_a_bucket_margin_uses_two_looks(notices, kind):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["other"], kind=kind, margins={"other": {"new": 100}})
    assert sent == []
    observe(state, 1, ["other"], kind=kind)
    assert len(sent) == 1
    observe(state, 2, [], kind=kind, margins={"other": {"clear": 100}})
    assert len(sent) == 1
    observe(state, 3, [], kind=kind)
    assert len(sent) == 2


def test_the_same_look_does_not_count_as_two_observations(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"])
    observe(state, 0, ["over"])
    assert sent == []
    observe(state, 1, ["over"])
    assert len(sent) == 1
