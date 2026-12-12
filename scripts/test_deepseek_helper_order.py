"""The general helper order stays in sync across doctrine and first-message copies."""
from pathlib import Path

import pytest

import agent_catalog
import oc_seat
import prompt_composer

DOCTRINE = agent_catalog.REPO_ROOT / "agents" / "prompts" / "quick_worker_doctrine.md"
MANAGER_QUICK_PREAMBLE = (agent_catalog.REPO_ROOT / "agents" / "prompts" / "overlays"
                          / "opencode_manager_quick_preamble.md")
QUICK_ORDER = (
    "quick-ds41go-flash", "quick-ds41ollama-flash", "quick-ds41cmdcode-flash",
    "quick-ds41opendesign-flash", "quick-ds41-flash",
)
TAIL = ("quick-glm53sub-flash-high", "quick-haiku55-high", "quick-luna6-high", "quick-sol61-low")


def assert_order(text, names=QUICK_ORDER):
    positions = [text.index(name) for name in names]
    assert positions == sorted(positions)


def test_shared_doctrine_and_catalog_manager_choose_subscription_pools_by_room():
    source = DOCTRINE.read_text(encoding="utf-8")
    section = source.split("## 6 · Helpers:", 1)[1].split("## 7 · Context:", 1)[0]
    assert_order(section)
    assert_order(section[section.index("OpenRouter and everything after it"):], QUICK_ORDER[-1:] + TAIL)
    assert "by room left, chosen at start" in section
    assert "ladder order breaks ties" in section
    assert "The fallbacks are for outages only" not in section
    assert "live proof or test" in section and "`--model`" in section
    assert "later ends in a provider error" in section and "same socket" in section
    assert "In a company-facing program: `quick-haiku55-high`, then `quick-sol61-medium`, then yourself." in section
    body, _, _ = agent_catalog.agent_body_text("manager-quick")
    assert body == (MANAGER_QUICK_PREAMBLE.read_text(encoding="utf-8")
                    + prompt_composer.compose("opencode_quick_doctrine", strict=True)["text"])


@pytest.mark.parametrize("runtime", ["claude", "opencode"])
@pytest.mark.parametrize("forklift", [False, True])
def test_manager_fork_openings_try_subscription_pools_before_cash(runtime, forklift):
    text = oc_seat.manager_fork_prompt(
        sid="ses_child", manager="ses_parent", session="305", model="openai/gpt-6.1-sol",
        effort="max", cwd="/fixture", title="Helper order fixture", tool_use_id="call_fixture",
        forklift=forklift, bell="auto", runtime=runtime)
    assert_order(text.split("helpers use the four DeepSeek pools", 1)[1])
    assert "by room left, chosen at start" in text
    assert "stay outage and refusal fallbacks" in text
    assert "Each step is for an outage or provider refusal only" not in text
    assert "live proofs and tests" in text and "`--model`" in text
    assert "including a later provider error, on the same socket" in text
    assert "exception for company-facing programs" in text and "Sample Swarm" in text


def test_quick_program_fork_opening_uses_the_same_order(monkeypatch):
    def unavailable():
        raise OSError("Socket unavailable")
    monkeypatch.setattr(oc_seat, "Workflowy", unavailable)
    text = oc_seat.fork_prompt(sid="ses_child", socket="[ap:SOCKET]", program="[ap:PROG]", map_handles=[])
    assert_order(text.split("helpers use the four DeepSeek pools", 1)[1])
    assert "by room left, chosen at start" in text
    assert "stay outage and refusal fallbacks" in text
    assert "Each step is for an outage or provider refusal only" not in text
    assert "live proof or test" in text and "`--model`" in text
    assert "Sample Swarm" in text


@pytest.mark.parametrize("overlay", ["claude_manager_runtime.md", "claude_manager_quick_preamble.md"])
def test_native_manager_prompts_keep_pool_order_and_company_exception(overlay):
    text = (agent_catalog.REPO_ROOT / "agents" / "prompts" / "overlays" / overlay).read_text(encoding="utf-8")
    assert_order(" ".join(text.split()).split("helpers use the four DeepSeek pools", 1)[1])
    assert "by room left, chosen at start" in " ".join(text.split())
    assert "same socket" in text
    assert "live proofs and tests" in text and "`--model`" in text
    assert "--no-chinese" in text and "no" in text and "Chinese model" in text


def test_deepseek_agent_descriptions_teach_room_not_outage_only_for_subscriptions():
    catalog = agent_catalog.load_catalog()
    for prefix in ("", "quick-"):
        for pool in ("ollama", "cmdcode", "opendesign"):
            text = catalog[f"{prefix}ds41{pool}-flash"].description
            assert "by room left at start" in text
            assert "outage fallback after Go" not in text
            assert "Not yet proved live" not in text
            assert "not a new helper default or fallback" not in text
            assert "never in restricted/company-facing programs (rule:no_chinese)" in text
    for name in ("quick-ds41go-flash", "quick-ds41-flash"):
        text = catalog[name].description
        assert_order(text, QUICK_ORDER[1:] if name == "quick-ds41go-flash" else QUICK_ORDER[:-1])
        assert "first fallback of the default helper" not in text


def test_maintained_prompts_and_docs_do_not_restore_the_old_subscription_rule():
    root = Path(oc_seat.REPO)
    for name in ("docs/subscription-providers.md", "docs/claude-headless-host.md",
                 "docs/claude-headless-manager.md", "agents/prompts/overlays/claude_conductor_runtime.md"):
        text = (root / name).read_text(encoding="utf-8")
        assert "by room left" in text
        assert "Each step is outage-only" not in text
        assert "it does not balance work while Go has room" not in text
