"""Opus 5.6 uses the existing subscription and emergency OpenRouter catalog routes."""
from pathlib import Path
import json

import pytest

import agent_catalog
import allocator_providers
import model_catalog
import oc_backend
import oc_claude
import oc_seat_posture
import usage_db_report
from oc_allocator_compile import SeatCatalog


REPO = Path(__file__).resolve().parents[1]
DIRECT = "anthropic/claude-opus-5-6"
ROUTED = "openrouter/anthropic/claude-opus-5.6"


@pytest.mark.parametrize("name,level", [
    ("opus56", "high"), ("opus56-xhigh", "xhigh"), ("opus56-max", "max"),
    ("quick-opus56-medium", "medium"), ("quick-opus56-high", "high"),
    ("quick-opus56-xhigh", "xhigh"), ("quick-opus56-max", "max"),
])
def test_subscription_agents_use_native_claude_and_existing_prompt_profiles(name, level):
    spec = agent_catalog.get_agent(name)
    assert (spec.model, spec.effort, spec.backend, spec.install_in_opencode) == (
        DIRECT, level, "claude-code", False,
    )
    assert spec.permission_profile == "worker"
    assert spec.status == "active"
    assert oc_backend.backend_for(name) == "claude"
    assert oc_backend.claude_launch_choice(agent=name) == {
        "model": "claude-opus-5-6", "canonical_model": DIRECT,
        "effort": level, "model_ref": f"{DIRECT}#{level}",
    }
    assert oc_seat_posture.model_of_agent(name) == f"{DIRECT}#{level}"
    assert SeatCatalog().route(name)["model"] == DIRECT
    with pytest.raises(ValueError):
        agent_catalog.render_opencode_agent_md(name)


@pytest.mark.parametrize("name,level", [
    ("opus56-or", "high"), ("opus56-xhigh-or", "xhigh"), ("opus56-max-or", "max"),
])
def test_openrouter_agents_render_as_emergency_backup_without_native_routing(name, level):
    spec = agent_catalog.get_agent(name)
    assert (spec.model, spec.effort, spec.backend, spec.install_in_opencode) == (
        ROUTED, level, "opencode", True,
    )
    assert oc_backend.backend_for(name) == "opencode"
    assert oc_seat_posture.model_of_agent(name) == f"{ROUTED}#{level}"
    assert SeatCatalog().route(name)["pool"] == "openrouter"
    rendered = agent_catalog.render_opencode_agent_md(name)
    assert f"model: {ROUTED}#{level}\n".encode() in rendered
    assert b"Emergency backup" in rendered


def test_launch_selectors_refine_output_and_prices_use_the_shared_catalog():
    launch = model_catalog.claude_launch_descriptor()
    assert launch["launch_default"] == {"model": "claude-opus-5-6", "effort": "xhigh"}
    assert [row["id"] for row in launch["launch_suggestions"]][:2] == [
        "claude-opus-5-6", "claude-opus-5-5",
    ]
    models = model_catalog.app_metadata_projection()
    writer = models["claude_max"]["note_writer"]
    assert writer["default"] == {"model": "claude-opus-5-6", "effort": "medium"}
    assert {row["id"] for row in writer["options"]} >= {"claude-opus-5-6", "claude-opus-5-5"}
    for provider, model in (("anthropic", "claude-opus-5-6"),
                            ("openrouter", "anthropic/claude-opus-5.6")):
        entry = models["refine"]["providers"][provider]
        assert entry["default_model"] == model
        assert model in entry["models"]
        policy = next(row for row in models["refine"]["output_policies"]["overrides"]
                      if (row["provider"], row["model"]) == (provider, model))
        assert (policy["default_tokens"], policy["max_tokens"]) == (128000, 128000)
    assert models["refine"]["anthropic_display_pricing"]["exact"]["claude-opus-5-6"] == [4.0, 20.0, 0.20]


@pytest.mark.parametrize("model", [DIRECT, ROUTED])
def test_allocator_context_and_opencode_limits_resolve_exactly(model):
    assert allocator_providers.model_entry(model) == {"family": "claude", "window": 1000000}
    profile = oc_claude.load_strict_context_profile(model)
    assert profile["name"] == "Claude Opus 5.6"
    assert profile["window"] == 1000000
    assert [profile[key] for key in ("conductor", "handoff", "land_by", "refuse")] == [
        0.7, 0.6, 0.65, 0.65,
    ]
    config = json.loads((REPO / "config/opencode.json").read_text())
    provider, bare = model.split("/", 1)
    assert config["providers"][provider]["models"][bare]["limit"] == {
        "context": 1000000, "output": 128000,
    }
    assert allocator_providers.pool_for_model(f"{ROUTED}#max") == "openrouter"


@pytest.mark.parametrize("provider,model,level,expected", [
    ("anthropic", "claude-opus-5-6", "high", "opus56"),
    ("anthropic", "claude-opus-5-6", "xhigh", "opus56-xhigh"),
    ("anthropic", "claude-opus-5-6", "max", "opus56-max"),
    ("openrouter", "anthropic/claude-opus-5.6", "high", "opus56-or"),
    ("openrouter", "anthropic/claude-opus-5.6", "xhigh", "opus56-xhigh-or"),
    ("openrouter", "anthropic/claude-opus-5.6", "max", "opus56-max-or"),
    ("anthropic", "claude-opus-5-5", "high", "opus55"),
    ("openai", "gpt-6.1-sol-fast", "high", "sol61-fast-high"),
    ("xai", "grok-4.7", "xhigh", "grok47"),
])
def test_conductor_usage_identity_comes_from_the_agent_catalog(provider, model, level, expected):
    row = {"agent": "conductor", "provider": provider, "model": model, "thinking_level": level}
    assert usage_db_report._rate_agent(row, [row]) == expected
