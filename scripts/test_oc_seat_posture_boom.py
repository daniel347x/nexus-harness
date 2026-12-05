"""Named boom ladders reuse the helper selector; no live readings."""
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import oc_seat_posture as posture
import oc_view_research as research
import pytest


@pytest.fixture
def reading(monkeypatch):
    ladders = {
        "boom_gatherers": {"preferred": ["grok47sub-xhigh"], "acceptable": ["glm54sub-max"],
                           "company_facing": {"preferred": ["grok47sub-xhigh"], "acceptable": ["haiku55-xhigh"]}},
        "boom_answerers": {"preferred": ["opus55-xhigh"]},
        "helpers": {"preferred": ["ds41go-flash", "ds41ollama-flash", "ds41cmdcode-flash", "ds41opendesign-flash"],
                    "acceptable": ["haiku55-max"], "company_facing": {"preferred": ["haiku55-max"]}},
    }
    monkeypatch.setattr(posture, "disabled", lambda: False)
    monkeypatch.setattr(posture, "read_ladders", lambda: (ladders, posture.LADDERS_PAGE))
    monkeypatch.setattr(posture, "read_bands", lambda: ({"grok": "wall", "glm": "cold", "claude": "cold"}, "now", None))
    for _, _, env, _ in research.BOOM_ROLES.values():
        monkeypatch.delenv(env, raising=False)
    return ladders


def test_named_ladder_and_company_order(reading):
    assert posture.helper_rungs(reading, ladder_name="boom_gatherers") == ["grok47sub-xhigh", "glm54sub-max"]
    assert posture.helper_rungs(reading, ladder_name="boom_gatherers", company_facing=True) == [
        "grok47sub-xhigh", "haiku55-xhigh"]
    picked = posture.step_down("", (), reading, posture.call_families(), ladder_name="boom_gatherers",
                               bands={"grok": "wall"})
    assert picked.agent == "quick-glm54sub-max"


def test_walls_are_skipped_up_front_for_both_gatherer_modes(reading):
    assert research.research_agent_choice() == "quick-glm54sub-max"
    assert research.research_agent_choice(tools=True) == "quick-glm54sub-max"
    assert research.seat_choices("gatherer", no_chinese=True) == ["quick-haiku55-xhigh"]


def test_explicit_agent_is_rung_zero_even_at_a_wall(reading, capsys):
    assert research.seat_choices("gatherer", "quick-grok47sub-xhigh") == [
        "quick-grok47sub-xhigh", "quick-glm54sub-max"]
    assert "reads wall; starting as asked" in capsys.readouterr().err


def test_finder_uses_coldest_subscription_pool_and_then_next_pool(reading, monkeypatch):
    monkeypatch.setattr(posture, "read_bands", lambda: (
        {"go": "wall", "ollama": "hot", "cmdcode": "cold", "opendesign": "on line"}, "now", None))
    assert research.seat_choices("finder") == ["quick-ds41cmdcode-flash", "quick-ds41opendesign-flash"]
    assert research.seat_choices("finder", no_chinese=True) == ["quick-haiku55-max"]


def test_unreadable_readings_warn_and_keep_ladder_order_or_one_default(reading, monkeypatch, capsys):
    monkeypatch.setattr(posture, "read_bands", lambda: (None, None, "No meter reading."))
    assert research.seat_choices("gatherer") == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]
    monkeypatch.setattr(posture, "read_ladders", lambda: (None, posture.LADDERS_PAGE))
    assert research.seat_choices("gatherer") == [research.DEFAULT_RESEARCH_AGENT]
    assert "No meter reading." in capsys.readouterr().err


def test_no_open_answerer_does_not_spend_a_gatherer(reading, monkeypatch):
    monkeypatch.setattr(posture, "read_bands", lambda: ({"claude": "wall"}, "now", None))
    with pytest.raises(research.ResearchError, match="No open rung"):
        import asyncio
        asyncio.run(research.prepare_seats({}, ["answerer", "gatherer"]))


def test_a_legacy_claim_stays_rung_zero_even_if_the_family_is_now_at_a_wall(reading):
    import asyncio
    run = {"seats": {"gatherer": [{"agent": "quick-grok47sub-xhigh", "session": "ses_existing"}]}}
    asyncio.run(research.prepare_seats(run, ["gatherer"]))
    assert run["seatChoices"]["gatherer"] == ["quick-grok47sub-xhigh", "quick-glm54sub-max"]


def test_deepseek_by_room_triggers_on_boom_gatherers_after_walled_rungs():
    ladders = {
        "boom_gatherers": {
            "preferred": ["grok47sub-xhigh"],
            "acceptable": ["glm54sub-max", "ds41opendesign-flash", "ds41ollama-flash",
                           "ds41cmdcode-flash", "ds41go-flash"],
        }
    }
    # Both Grok and GLM walled: open DeepSeek pools choose coldest band (cold < on line < hot), skipping walled go.
    bands = {"grok": "wall", "glm": "wall", "opendesign": "hot", "ollama": "on line", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(bands, ladders)) == [
        "quick-ds41cmdcode-flash", "quick-ds41ollama-flash"]
    # Equal coldest bands break ties by ladder order (ollama precedes cmdcode).
    tie_bands = {"grok": "wall", "glm": "wall", "opendesign": "hot", "ollama": "cold", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(tie_bands, ladders)) == [
        "quick-ds41ollama-flash", "quick-ds41cmdcode-flash"]
    # Grok open, GLM walled: rung 0 is Grok, rung 1 triggers by-room among open DeepSeek pools.
    mixed = {"grok": "cold", "glm": "wall", "opendesign": "hot", "ollama": "on line", "cmdcode": "cold", "go": "wall"}
    assert research.seat_choices("gatherer", reading=(mixed, ladders)) == [
        "quick-grok47sub-xhigh", "quick-ds41cmdcode-flash"]


def test_antigravity_neon_allowed_under_no_chinese_rule(monkeypatch):
    import oc_view_find
    assert "antigravity" in research.NON_CHINESE_PROVIDERS
    assert research.non_chinese_model("antigravity/gemini-4-neon#xhigh")
    assert research.non_chinese_model({"providerID": "antigravity", "id": "gemini-4-neon"})
    assert research.non_chinese_agent("quick-neon-xhigh")
    started = []
    monkeypatch.setattr(research, "_start_one", lambda launch, **kw: started.append(launch) or "agy-00000000-1111-2222-3333-444444444444")
    sid, launch = oc_view_find.launch_finder("quick-neon-xhigh", socket="[ap:FIND01]", title="Find",
                                             log_path="/tmp/find.log", no_chinese=True)
    assert sid == "agy-00000000-1111-2222-3333-444444444444"
    assert launch["agent"] == "quick-neon-xhigh" and started[0]["model"].startswith("antigravity/")
