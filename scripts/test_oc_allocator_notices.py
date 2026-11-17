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

    def observe(state, number, present, *, kind="overhead_notice", margins=None, at=None):
        record = {"look": at if at is not None else 1000 + number * 900, "actions": [],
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


def test_overrun_past_five_percent_is_immediate_but_clear_holds_two_hours(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .051}})
    assert len(sent) == 1
    for number in range(1, 9):
        observe(state, number, [], margins={"over": {"clear": 114.9}})
        assert len(sent) == 1
    observe(state, 9, [], margins={"over": {"clear": 114.9}})
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 10, [])
    assert len(sent) == 2


def test_a_clear_must_hold_two_hours_and_a_flap_cancels_it(notices):
    observe, sent = notices
    state = loop.initial_state()
    observe(state, 0, ["over"], margins={"over": {"new": .06}})
    observe(state, 1, [])
    assert len(sent) == 1
    observe(state, 2, ["over"])
    assert len(sent) == 1
    observe(state, 3, [])
    assert len(sent) == 1
    for number in range(4, 11):
        observe(state, number, [])
        assert len(sent) == 1
    observe(state, 11, [])
    assert len(sent) == 2 and "Cleared:" in sent[-1]["text"]
    observe(state, 12, [])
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


def test_row46_lumpy_hover_sends_one_new_then_one_sustained_clear(notices):
    """Large reload debits must not bypass recovery hysteresis."""
    observe, sent = notices
    state = loop.initial_state()
    for number, (present, margin) in enumerate([
            (True, .19), (True, 6.10), (False, 2.0), (False, 8.0),
            (True, 114.9), (False, .20), (True, 6.10), (False, 15.0),
            (True, .19), (False, 6.10), (False, 114.9), (True, .20)]):
        observe(state, number, ["over"] if present else [],
                margins={"over": {"new" if present else "clear": margin}})
    assert len(sent) == 1 and sent[0]["changes"]["new"] == ["over"]
    for number in range(12, 25):
        observe(state, number, [], margins={"over": {"clear": 114.9}})
    assert len(sent) == 2 and sent[-1]["changes"]["cleared"] == ["over"]


# Saved MDQ6N8 / claude:third observations, 17 Nov 05:00Z through 12:45Z.
# Missing margins are real: earlier looks predate Leg 20 and absent causes
# often have no balance row. The live presence series is not a ±5% invention.
ROW46_LIVE = [
    (1794891640.2947268, False, None),
    (1794892518.8858647, True, None),
    (1794893440.2446244, True, None),
    (1794894300.776414, False, None),
    (1794895237.1746793, True, None),
    (1794896140.2370508, True, None),
    (1794897040.234205, False, None),
    (1794897917.2322454, True, None),
    (1794898840.239939, True, None),
    (1794899740.2387788, False, None),
    (1794900640.3279388, True, .9030429927562449),
    (1794901540.2215595, False, None),
    (1794902441.0641408, True, 1.1568125623802088),
    (1794903340.2305305, True, 1.5158615853531803),
    (1794904240.2429981, True, 1.9643821268778598),
    (1794905112.9744072, False, None),
    (1794906040.2504086, True, 3.3589807740458593),
    (1794906940.249473, False, None),
    (1794907840.222588, False, None),
    (1794908729.9554977, False, None),
    (1794909640.279361, True, 2.903276825927731),
    (1794910540.257859, True, 3.892570208522713),
    (1794911440.2143872, False, None),
    (1794912339.9404197, False, None),
    (1794913239.9226556, False, None),
    (1794914129.9419322, False, None),
    (1794915030.398041, False, None),
    (1794915926.54371, False, None),
    (1794916840.2085166, False, None),
    (1794917740.1989653, False, None),
    (1794918640.2323139, False, None),
    (1794919540.2397897, False, None),
]


def test_row46_saved_live_hover_sends_at_most_one_new_and_one_clear(notices):
    observe, sent = notices
    state = loop.initial_state()
    for number, (at, present, margin) in enumerate(ROW46_LIVE):
        observe(state, number, ["over"] if present else [], at=at,
                margins={"over": {"new": margin}} if margin is not None else {})
    assert [action["changes"] for action in sent] == [
        {"new": ["over"], "changed": [], "cleared": []},
        {"new": [], "changed": [], "cleared": ["over"]}]
