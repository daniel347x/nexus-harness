"""The explicit Neon exclusion is independent of posture, ladders and program ownership."""
import pytest

import background_seat_policy as policy
import oc_backend
import oc_seat


@pytest.mark.parametrize("stamp", [
    {"standing_role": "inbox"}, {"standing_role": "allocator"}, {"standing_role": "watch"},
    {"row": "MGR_TOOL.boom"}, {"row": "MGR_TOOL.finder"}, {"row": "ANALYST.wallclock"},
    {"launcher": "oc_optimizer.fleet"}, {"launcher": "oc_view.answer"},
    {"launcher": "memory.claim-writer"}, {"role": "engine-daily"}, {"role": "background helper"},
])
@pytest.mark.parametrize("choice", [
    {"agent": "quick-neon-xhigh"}, {"model": "antigravity/gemini-4-neon#xhigh"},
    {"model": {"providerID": "antigravity", "id": "gemini-4-neon"}},
])
def test_all_background_stamps_refuse_native_alias_and_actual_model(stamp, choice, monkeypatch):
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")
    with pytest.raises(ValueError, match="Neon is forbidden"):
        policy.check_launch(**choice, **stamp)


@pytest.mark.parametrize("model", [
    "kimi-code-plan-global/k3.1-pro", "openai/gpt-6.1-sol", "anthropic/claude-opus-5-5",
    "xai/grok-4.7", "opendesign/deepseek-v4.1-flash", "google/gemini-3.8-flash",
])
def test_every_non_neon_provider_remains_allowed(model):
    policy.check_launch(model=model, standing_role="allocator")


def test_ordinary_neon_workers_conductors_and_human_managers_remain_allowed():
    for stamp in ({}, {"row": "IMPL.primary"}, {"standing_role": "conductor"}, {"standing_role": "primary"}):
        policy.check_launch(agent="quick-neon-xhigh", **stamp)


@pytest.mark.parametrize("start", [oc_seat.start_quick, oc_seat.start_quick_agy])
def test_shared_native_start_refuses_before_any_host_or_first_input(start, monkeypatch):
    monkeypatch.setattr(oc_seat.oc_agy, "connect", lambda **kw: pytest.fail("host contact"))
    monkeypatch.setattr(oc_seat, "record_first_input", lambda *a, **kw: pytest.fail("first-input write"))
    with pytest.raises(oc_backend.SeatError, match="Neon is forbidden"):
        start(agent="quick-neon-xhigh", socket="[ap:BG0001]", row="ANALYST.wallclock")


def test_memory_launcher_refuses_neon_before_any_effect(tmp_path):
    from memory.seats import start_seat
    with pytest.raises(ValueError, match="Neon is forbidden"):
        start_seat("desk", tmp_path, "A test prompt", model="antigravity/gemini-4-neon",
                   effort="xhigh", context_target=0.3)


def test_standing_adoption_and_explicit_override_refuse_before_page_or_commit():
    from engine.seats import Seats, load
    from engine.store import Store
    seats = Seats(Store.memory(), load())
    for role in ("allocator", "inbox", "watch"):
        with pytest.raises(ValueError, match="Neon is forbidden"):
            seats.hand_over(role, to="agy-11111111-2222-4333-8444-555555555555", title="Watch test")
        assert seats.holder(role) is None
    with pytest.raises(ValueError, match="Neon is forbidden"):
        seats.hand_over("allocator", agent="quick-neon-xhigh")
