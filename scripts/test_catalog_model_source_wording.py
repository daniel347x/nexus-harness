"""Catalog-authority wording checks without launching a seat or reading live usage."""
import ast
from pathlib import Path
import tomllib

import pytest

import oc_backend
import prompt_composer


ROOT = Path(__file__).resolve().parents[1]


def test_seat_chooser_module_notes_keep_declared_openrouter_routes():
    source = (ROOT / "scripts/oc_seat_posture.py").read_text(encoding="utf-8")
    text = ast.get_docstring(ast.parse(source))
    assert "no cash routes" not in text
    assert "Declared OpenRouter routes retain their pool identity" in text
    assert "downstream launch admission" in text
    assert "No bands, no posture switch, no environment overrides" in text


@pytest.mark.parametrize("expected", [
    "provider cache reuse is a separate observed outcome",
    "The canonical stable seat-script path",
])
def test_native_prompt_source_notes_do_not_promise_cache_or_teach_seat_wait(expected):
    source = (ROOT / "scripts/claude_headless/seat_prompt.py").read_text(encoding="utf-8")
    assert expected in source
    assert "helpers and waits" not in source
    assert "(and its prompt cache)" not in ast.get_docstring(ast.parse(source))


def test_conductor_description_scopes_agent_launch_and_instruction_sources():
    catalog = tomllib.loads((ROOT / "config/agents.toml").read_text(encoding="utf-8"))
    entry = catalog["agents"]["conductor"]
    text = entry["description"]
    assert "OpenCode CONDUCTOR primary agent" in text
    for required in (
        "oc.sh launch", "--model", "--variant", "claude_conductor", "agy_conductor",
        "agents/prompts/conductor.md", "opencode_conductor",
        "loaded nonempty agent system body", "discovered/configured instructions",
        "Source composition, generated files and effective instruction loading are separate",
    ):
        assert required in text
    assert "self-resume" not in text
    assert "every conductor session" not in text
    assert "~/AGENTS.md still follows it" not in text
    assert entry["backend"] == "opencode"
    assert entry["mode"] == "primary"
    assert entry["body_template"] == "conductor"
    assert "model" not in entry


@pytest.mark.parametrize("symbol,profile", [
    ("compose_cast_worker_prompt", "claude_cast_worker"),
    ("compose_conductor_prompt", "claude_conductor"),
])
def test_native_seat_docstrings_qualify_opencode_instruction_sources(symbol, profile):
    source = (ROOT / "scripts/claude_headless/seat_prompt.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef)
                    and node.name == symbol)
    text = ast.get_docstring(function)
    assert "discovered/configured instructions" in text
    assert "loaded nonempty agent system body" in text
    assert "effective instruction loading" in text
    assert "followed by" not in text
    assert "``~/AGENTS.md``" not in text
    assert profile in text


@pytest.mark.parametrize("name,twin", [
    ("glm53-flashx", "glm53-openrouter-flashx"),
    ("quick-glm53-flashx", "quick-glm53-openrouter-flashx"),
])
def test_retired_glm_descriptions_do_not_promise_old_name_launch_compatibility(name, twin):
    catalog = tomllib.loads((ROOT / "config/agents.toml").read_text(encoding="utf-8"))
    entry = catalog["agents"][name]
    assert "Kept so existing prompts that name this file still launch." not in entry["description"]
    assert entry["description"].startswith(f"retired: use {twin}.")
    assert entry["status"] == "retired"
    assert entry["status_reason"] == f"retired: use {twin}"
    assert entry["twin_agent"] == twin
    assert catalog["agents"][twin]["status"] == "active"


@pytest.mark.parametrize("name", [
    "quick-astra-high", "quick-astra-low", "quick-astra-max",
    "quick-astra-medium", "quick-astra-xhigh",
    "quick-astra62-high", "quick-astra62-low", "quick-astra62-max",
    "quick-astra62-medium", "quick-astra62-xhigh",
    "quick-ds41-flash", "quick-ds41cmdcode-flash", "quick-ds41go-flash",
    "quick-ds41ollama-flash", "quick-ds41opendesign-flash",
    "quick-glm53-flashx", "quick-glm53-openrouter-flashx", "quick-glm53-openrouter-prime",
    "quick-glm53sub-flash-high", "quick-glm53sub-flash-max",
    "quick-glm53sub-high", "quick-glm53sub-max", "quick-glm54sub-high", "quick-glm54sub-max",
    "quick-grok47sub-high", "quick-grok47sub-xhigh",
    "quick-kimi-k3-or", "quick-kimi31-high", "quick-kimi31-max", "quick-luna6-high",
    "quick-sol61-fast-high", "quick-sol61-fast-low", "quick-sol61-fast-max",
    "quick-sol61-fast-medium", "quick-sol61-fast-xhigh",
    "quick-sol61-high", "quick-sol61-low", "quick-sol61-max",
    "quick-sol61-medium", "quick-sol61-xhigh",
    "quick-sol62-fast-high", "quick-sol62-fast-low", "quick-sol62-fast-max",
    "quick-sol62-fast-medium", "quick-sol62-fast-xhigh",
    "quick-sol62-high", "quick-sol62-low", "quick-sol62-max",
    "quick-sol62-medium", "quick-sol62-xhigh",
])
def test_opencode_quick_descriptions_separate_catalog_body_and_launch_doctrine(name):
    catalog = tomllib.loads((ROOT / "config/agents.toml").read_text(encoding="utf-8"))
    entry = catalog["agents"][name]
    text = entry["description"]
    assert "agents/prompts/quick_worker.md" in text
    for required in (
        "oc.sh seat quick", "agents/prompts/quick_worker_doctrine.md",
        "opencode_quick_doctrine",
        "composed at launch and delivered through the native launch-doctrine entry",
        "independent of cwd", "an explicit --cwd is forwarded unchanged",
        "default Location QUICK_WORKER_DIR",
        "actual native Location and effective loading are separate",
    ):
        assert required in text
    assert "QUICK_WORKER_DIR/AGENTS.md" not in text
    assert "installed at QUICK_WORKER_DIR" not in text
    assert "whole doctrine" not in text
    assert "never ~/AGENTS.md" not in text
    assert entry["backend"] == "opencode"
    assert entry["install_in_opencode"] is True
    assert entry["body_template"] == "quick_worker"


@pytest.mark.parametrize("name", [
    "quick-fable51-high", "quick-fable51-max", "quick-fable51-medium", "quick-fable51-xhigh",
    "quick-fable52-high", "quick-fable52-max", "quick-fable52-medium", "quick-fable52-xhigh",
    "quick-haiku55-high", "quick-haiku55-low", "quick-haiku55-max",
    "quick-haiku55-medium", "quick-haiku55-xhigh",
    "quick-opus55-high", "quick-opus55-max", "quick-opus55-medium", "quick-opus55-xhigh",
    "quick-opus56-high", "quick-opus56-max", "quick-opus56-medium", "quick-opus56-xhigh",
])
def test_claude_quick_descriptions_name_declared_doctrine_not_legacy_input(name):
    catalog = tomllib.loads((ROOT / "config/agents.toml").read_text(encoding="utf-8"))
    entry = catalog["agents"][name]
    text = entry["description"]
    assert "agents/prompts/quick_worker_doctrine.md" in text
    assert "claude_quick_worker" in text
    assert "Source composition, native delivery and effective instruction loading are separate" in text
    assert "quick-worker/AGENTS.md" not in text
    assert "quick-worker folder's AGENTS.md" not in text
    assert entry["backend"] == "claude-code"
    assert entry["install_in_opencode"] is False
    assert entry["body_template"] == "quick_worker"


def test_quick_doctrine_names_the_catalog_model_source():
    text = (ROOT / "agents/prompts/quick_worker_doctrine.md").read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith("**A subscription agent name"))
    assert "from its agent file" not in line
    for required in ("catalog entry", "config/agents.toml", "agent_catalog", "--model"):
        assert required in line


@pytest.mark.parametrize("profile", [
    "opencode_quick_doctrine", "claude_quick_worker", "agy_quick_worker",
])
def test_fresh_quick_profiles_keep_catalog_authority_without_rewriting_helper_policy(profile):
    text = prompt_composer.compose(profile, strict=True)["text"]
    assert "from its agent file" not in text
    assert "catalog entry" in text
    assert "config/agents.toml" in text
    assert "Known program closures still bind an explicit model" in text
    assert "CAST [ap:DDXU5A] owns the helper models and their order" in text


def test_missing_claude_model_hint_names_a_registered_catalog_entry():
    with pytest.raises(oc_backend.SeatError) as refused:
        oc_backend.claude_launch_choice()
    assert "catalog entry supplies a model" in str(refused.value)
    assert "whose file" not in str(refused.value)
    assert refused.value.exit_code == oc_backend.EXIT_ERROR
