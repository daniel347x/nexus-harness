"""The general helper order stays in sync across doctrine and first-message copies."""
from pathlib import Path

import pytest

import build_manager_quick_agent as generator
import oc_seat
from claude_headless import manager, quick_agent

QUICK_ORDER = (
    "quick-ds41go-flash", "quick-ds41ollama-flash", "quick-ds41cmdcode-flash",
    "quick-ds41opendesign-flash", "quick-ds41-flash",
)
TAIL = ("quick-glm53sub-flash-high", "quick-haiku55-high", "quick-luna6-high", "quick-sol62-low")


def assert_order(text, names=QUICK_ORDER):
    positions = [text.index(name) for name in names]
    assert positions == sorted(positions)


def test_shared_doctrine_and_generated_manager_keep_the_full_outage_order():
    source = generator.SOURCE.read_text(encoding="utf-8")
    section = source.split("## 6 · Helpers:", 1)[1].split("## 7 · Context:", 1)[0]
    assert_order(section)
    assert_order(section[section.index("After Go:"):], QUICK_ORDER[1:] + TAIL)
    assert "The fallbacks are for outages only" in section
    assert "later ends in a provider error" in section and "same socket" in section
    assert "In a company-facing program: `quick-haiku55-high`, then `quick-sol62-medium`, then yourself." in section
    assert generator.TARGET.read_text(encoding="utf-8") == generator.HEADER + generator.PREAMBLE + source


@pytest.mark.parametrize("runtime", ["claude", "opencode"])
@pytest.mark.parametrize("forklift", [False, True])
def test_manager_fork_openings_try_subscription_pools_before_cash(runtime, forklift):
    text = oc_seat.manager_fork_prompt(
        sid="ses_child", manager="ses_parent", session="305", model="openai/gpt-6.1-sol",
        effort="max", cwd="/fixture", title="Helper order fixture", tool_use_id="call_fixture",
        forklift=forklift, bell="auto", runtime=runtime)
    assert_order(text.split("the helper default is", 1)[1])
    assert "Each step is for an outage or provider refusal only" in text
    assert "including a later provider error, on the same socket" in text
    assert "exception for company-facing programs" in text and "Sample Swarm" in text


def test_quick_program_fork_opening_uses_the_same_order(monkeypatch):
    def unavailable():
        raise OSError("Socket unavailable")
    monkeypatch.setattr(oc_seat, "Workflowy", unavailable)
    text = oc_seat.fork_prompt(sid="ses_child", socket="[ap:SOCKET]", program="[ap:PROG]", map_handles=[])
    assert_order(text.split("the helper default is", 1)[1])
    assert "Each step is for an outage or provider refusal only" in text
    assert "Sample Swarm" in text


@pytest.mark.parametrize("text", [manager.NATIVE_RUNTIME, quick_agent.PREAMBLE])
def test_native_manager_prompts_keep_pool_order_and_company_exception(text):
    assert_order(" ".join(text.split()).split("the helper default is", 1)[1])
    assert "same socket" in text
    assert "--no-chinese" in text and "no" in text and "Chinese model" in text


def test_deepseek_agent_descriptions_no_longer_skip_subscription_fallbacks():
    root = Path(oc_seat.REPO) / "agents/agent"
    for prefix in ("", "quick-"):
        for pool in ("ollama", "cmdcode", "opendesign"):
            text = (root / f"{prefix}ds41{pool}-flash.md").read_text(encoding="utf-8")
            assert "outage fallback after Go" in text
            assert "not a new helper default or fallback" not in text
            assert "never in restricted/company-facing programs (rule:no_chinese)" in text
    for name in ("quick-ds41go-flash", "quick-ds41-flash"):
        text = (root / f"{name}.md").read_text(encoding="utf-8")
        assert_order(text, QUICK_ORDER[1:] if name == "quick-ds41go-flash" else QUICK_ORDER[:-1])
        assert "first fallback of the default helper" not in text
