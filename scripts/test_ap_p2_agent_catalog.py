"""Upfront immutable acceptance tests for Tail Packet 2 · AP-P2 (AT-AP03, AT-AP04).

LOCKED contract: [ap:TYHEJP] rev 5 (§0 AP-Q2, §2.1–§2.3, §4 AP-P2, §5 AT-AP03/AT-AP04).
- AT-AP03: 146-agent completeness (144 legacy agents + 2 Antigravity agents), exact
  mode/backend/install_in_opencode/model/effort/permission_profile/body_template/status/twin_agent
  parity, MANAGED_AGENT_HEADER serialization, and fail-closed `InvalidAgentCatalogError(ValueError)`
  on D6 or schema violations.
- AT-AP04: Single-edit agent propagation witness — adding ONE synthetic agent `quick-synth-high`
  in a temp `agents.toml` propagates with ZERO code edits through `agent_catalog` (AP-P2 core),
  `oc_backend.backend_for`, `oc_seat_posture.model_of_agent`, `oc_allocator.Agents.model`,
  `oc_allocator_compile.SeatCatalog.route` (AP-P3 seams), and `oc_seat.agent_model`/`agent_variant`,
  `oc_preflight`, `boom_bridge`, and `opencode_server.rendered_agent_bytes()` (AP-P5 seams).
"""
from __future__ import annotations

import importlib
from pathlib import Path
import sys
import tomllib

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
PANE = REPO / "transcription-pane"
AGENTS_TOML = REPO / "config" / "agents.toml"

# Exact frozen ground truth of the 144 legacy agents/agent/*.md files at erd/ap-base @e4d5e7f4:
# (name, mode, backend, model, effort, permission_profile, body_template, status, expected_twin_if_nfu)
LEGACY_144_AGENTS: tuple[tuple[str, str, str, str | None, str | None, str, str, str, str | None], ...] = (
    ("astra-high", "subagent", "opencode", "openai/gpt-6-astra", "high", "worker", "cast_worker", "active", None),
    ("astra-low", "subagent", "opencode", "openai/gpt-6-astra", "low", "worker", "cast_worker", "active", None),
    ("astra-max-or", "subagent", "opencode", "openrouter/openai/gpt-6-astra", "max", "worker", "cast_worker", "active", None),
    ("astra-max", "subagent", "opencode", "openai/gpt-6-astra", "max", "worker", "cast_worker", "active", None),
    ("astra-medium", "subagent", "opencode", "openai/gpt-6-astra", "medium", "worker", "cast_worker", "active", None),
    ("astra-or", "subagent", "opencode", "openrouter/openai/gpt-6-astra", "high", "worker", "cast_worker", "active", None),
    ("astra-xhigh", "subagent", "opencode", "openai/gpt-6-astra", "xhigh", "worker", "cast_worker", "active", None),
    ("astra", "subagent", "opencode", "openai/gpt-6-astra", "high", "worker", "cast_worker", "active", None),
    ("astra62-high", "subagent", "opencode", "openai/gpt-6.2-astra", "high", "worker", "cast_worker", "not_for_use", "astra-high"),
    ("astra62-low", "subagent", "opencode", "openai/gpt-6.2-astra", "low", "worker", "cast_worker", "not_for_use", "astra-low"),
    ("astra62-max-or", "subagent", "opencode", "openrouter/openai/gpt-6.2-astra", "max", "worker", "cast_worker", "not_for_use", "astra-max-or"),
    ("astra62-max", "subagent", "opencode", "openai/gpt-6.2-astra", "max", "worker", "cast_worker", "not_for_use", "astra-max"),
    ("astra62-medium", "subagent", "opencode", "openai/gpt-6.2-astra", "medium", "worker", "cast_worker", "not_for_use", "astra-medium"),
    ("astra62-or", "subagent", "opencode", "openrouter/openai/gpt-6.2-astra", "high", "worker", "cast_worker", "not_for_use", "astra-or"),
    ("astra62-xhigh", "subagent", "opencode", "openai/gpt-6.2-astra", "xhigh", "worker", "cast_worker", "not_for_use", "astra-xhigh"),
    ("astra62", "subagent", "opencode", "openai/gpt-6.2-astra", "high", "worker", "cast_worker", "not_for_use", "astra"),
    ("conductor", "primary", "opencode", None, None, "worker", "conductor", "active", None),
    ("ds41-flash", "subagent", "opencode", "openrouter/deepseek/deepseek-v4.1-flash-1017", "max", "worker", "cast_worker", "active", None),
    ("ds41cmdcode-flash", "subagent", "opencode", "commandcode/deepseek/deepseek-v4.1-flash", "max", "worker", "cast_worker", "active", None),
    ("ds41go-flash", "subagent", "opencode", "opencode-go/deepseek/deepseek-v4.1-flash", "max", "worker", "cast_worker", "active", None),
    ("ds41ollama-flash", "subagent", "opencode", "ollama-cloud/deepseek/deepseek-v4.1-flash", "max", "worker", "cast_worker", "active", None),
    ("ds41opendesign-flash", "subagent", "opencode", "opendesign/deepseek/deepseek-v4.1-flash", "max", "worker", "cast_worker", "active", None),
    ("fable51-max", "subagent", "claude-code", "anthropic/claude-fable-5-1", "max", "worker", "cast_worker", "active", None),
    ("fable51-or", "subagent", "opencode", "openrouter/anthropic/claude-fable-5.1", "high", "worker", "cast_worker", "active", None),
    ("fable51-xhigh", "subagent", "claude-code", "anthropic/claude-fable-5-1", "xhigh", "worker", "cast_worker", "active", None),
    ("fable51", "subagent", "claude-code", "anthropic/claude-fable-5-1", "high", "worker", "cast_worker", "active", None),
    ("fable52-max", "subagent", "claude-code", "anthropic/claude-fable-5-2", "max", "worker", "cast_worker", "active", None),
    ("fable52-xhigh", "subagent", "claude-code", "anthropic/claude-fable-5-2", "xhigh", "worker", "cast_worker", "active", None),
    ("fable52", "subagent", "claude-code", "anthropic/claude-fable-5-2", "high", "worker", "cast_worker", "active", None),
    ("gemini-flash-or", "subagent", "opencode", "openrouter/google/gemini-3.8-flash", "high", "worker", "cast_worker", "active", None),
    ("gemini-flash", "subagent", "opencode", "google/gemini-3.8-flash", "high", "worker", "cast_worker", "active", None),
    ("glm53-flashx", "subagent", "opencode", "openrouter/z-ai/glm-5.3-flashx", None, "worker", "cast_worker", "retired", None),
    ("glm53-openrouter-flashx", "subagent", "opencode", "openrouter/z-ai/glm-5.3-flashx", None, "worker", "cast_worker", "active", None),
    ("glm53-openrouter-prime", "subagent", "opencode", "openrouter/z-ai/glm-5.3-prime", None, "worker", "cast_worker", "active", None),
    ("glm53sub-flash-high", "subagent", "opencode", "zai-coding-plan/glm-5.3-flash", "high", "worker", "cast_worker", "active", None),
    ("glm53sub-flash-max", "subagent", "opencode", "zai-coding-plan/glm-5.3-flash", "max", "worker", "cast_worker", "active", None),
    ("glm53sub-high", "subagent", "opencode", "zai-coding-plan/glm-5.3", "high", "worker", "cast_worker", "active", None),
    ("glm53sub-max", "subagent", "opencode", "zai-coding-plan/glm-5.3", "max", "worker", "cast_worker", "active", None),
    ("glm54sub-high", "subagent", "opencode", "zai-coding-plan/glm-5.4", "high", "worker", "cast_worker", "active", None),
    ("glm54sub-max", "subagent", "opencode", "zai-coding-plan/glm-5.4", "max", "worker", "cast_worker", "active", None),
    ("grok46-or", "subagent", "opencode", "openrouter/x-ai/grok-4.6", "xhigh", "worker", "cast_worker", "active", None),
    ("grok46", "subagent", "opencode", "xai/grok-4.6", "xhigh", "worker", "cast_worker", "active", None),
    ("grok47-or", "subagent", "opencode", "openrouter/x-ai/grok-4.7", "xhigh", "worker", "cast_worker", "active", None),
    ("grok47", "subagent", "opencode", "xai/grok-4.7", "xhigh", "worker", "cast_worker", "active", None),
    ("grok47sub-high", "subagent", "opencode", "xai/grok-4.7", "high", "worker", "cast_worker", "active", None),
    ("kimi-k3-or", "subagent", "opencode", "openrouter/moonshotai/kimi-k3", "max", "worker", "cast_worker", "active", None),
    ("kimi-k3", "subagent", "opencode", "moonshotai/kimi-k3", "max", "worker", "cast_worker", "active", None),
    ("kimi31-high", "subagent", "opencode", "kimi-code-plan-global/k3.1-pro", "high", "worker", "cast_worker", "active", None),
    ("kimi31-max", "subagent", "opencode", "kimi-code-plan-global/k3.1-pro", "max", "worker", "cast_worker", "active", None),
    ("manager-gpt", "primary", "opencode", "openai/gpt-6.1-sol-fast", "medium", "manager", "manager_gpt", "active", None),
    ("manager-quick", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "xhigh", "worker", "manager_quick", "active", None),
    ("manager", "primary", "opencode", "openai/gpt-6.1-sol-fast", "medium", "manager", "manager", "active", None),
    ("opus5-or", "subagent", "opencode", "openrouter/anthropic/claude-opus-5", "high", "worker", "cast_worker", "active", None),
    ("opus5", "subagent", "claude-code", "anthropic/claude-opus-5", "high", "worker", "cast_worker", "active", None),
    ("opus55-max-or", "subagent", "opencode", "openrouter/anthropic/claude-opus-5.5", "max", "worker", "cast_worker", "active", None),
    ("opus55-max", "subagent", "claude-code", "anthropic/claude-opus-5-5", "max", "worker", "cast_worker", "active", None),
    ("opus55-or", "subagent", "opencode", "openrouter/anthropic/claude-opus-5.5", "high", "worker", "cast_worker", "active", None),
    ("opus55-xhigh-or", "subagent", "opencode", "openrouter/anthropic/claude-opus-5.5", "xhigh", "worker", "cast_worker", "active", None),
    ("opus55-xhigh", "subagent", "claude-code", "anthropic/claude-opus-5-5", "xhigh", "worker", "cast_worker", "active", None),
    ("opus55", "subagent", "claude-code", "anthropic/claude-opus-5-5", "high", "worker", "cast_worker", "active", None),
    ("quick-astra-high", "subagent", "opencode", "openai/gpt-6-astra", "high", "worker", "quick_worker", "active", None),
    ("quick-astra-low", "subagent", "opencode", "openai/gpt-6-astra", "low", "worker", "quick_worker", "active", None),
    ("quick-astra-max", "subagent", "opencode", "openai/gpt-6-astra", "max", "worker", "quick_worker", "active", None),
    ("quick-astra-medium", "subagent", "opencode", "openai/gpt-6-astra", "medium", "worker", "quick_worker", "active", None),
    ("quick-astra-xhigh", "subagent", "opencode", "openai/gpt-6-astra", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-astra62-high", "subagent", "opencode", "openai/gpt-6.2-astra", "high", "worker", "quick_worker", "not_for_use", "quick-astra-high"),
    ("quick-astra62-low", "subagent", "opencode", "openai/gpt-6.2-astra", "low", "worker", "quick_worker", "not_for_use", "quick-astra-low"),
    ("quick-astra62-max", "subagent", "opencode", "openai/gpt-6.2-astra", "max", "worker", "quick_worker", "not_for_use", "quick-astra-max"),
    ("quick-astra62-medium", "subagent", "opencode", "openai/gpt-6.2-astra", "medium", "worker", "quick_worker", "not_for_use", "quick-astra-medium"),
    ("quick-astra62-xhigh", "subagent", "opencode", "openai/gpt-6.2-astra", "xhigh", "worker", "quick_worker", "not_for_use", "quick-astra-xhigh"),
    ("quick-ds41-flash", "subagent", "opencode", "openrouter/deepseek/deepseek-v4.1-flash-1017", "max", "worker", "quick_worker", "active", None),
    ("quick-ds41cmdcode-flash", "subagent", "opencode", "commandcode/deepseek/deepseek-v4.1-flash", "max", "worker", "quick_worker", "active", None),
    ("quick-ds41go-flash", "subagent", "opencode", "opencode-go/deepseek/deepseek-v4.1-flash", "max", "worker", "quick_worker", "active", None),
    ("quick-ds41ollama-flash", "subagent", "opencode", "ollama-cloud/deepseek/deepseek-v4.1-flash", "max", "worker", "quick_worker", "active", None),
    ("quick-ds41opendesign-flash", "subagent", "opencode", "opendesign/deepseek/deepseek-v4.1-flash", "max", "worker", "quick_worker", "active", None),
    ("quick-fable51-high", "subagent", "claude-code", "anthropic/claude-fable-5-1", "high", "worker", "quick_worker", "active", None),
    ("quick-fable51-max", "subagent", "claude-code", "anthropic/claude-fable-5-1", "max", "worker", "quick_worker", "active", None),
    ("quick-fable51-medium", "subagent", "claude-code", "anthropic/claude-fable-5-1", "medium", "worker", "quick_worker", "active", None),
    ("quick-fable51-xhigh", "subagent", "claude-code", "anthropic/claude-fable-5-1", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-fable52-high", "subagent", "claude-code", "anthropic/claude-fable-5-2", "high", "worker", "quick_worker", "active", None),
    ("quick-fable52-max", "subagent", "claude-code", "anthropic/claude-fable-5-2", "max", "worker", "quick_worker", "active", None),
    ("quick-fable52-medium", "subagent", "claude-code", "anthropic/claude-fable-5-2", "medium", "worker", "quick_worker", "active", None),
    ("quick-fable52-xhigh", "subagent", "claude-code", "anthropic/claude-fable-5-2", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-glm53-flashx", "subagent", "opencode", "openrouter/z-ai/glm-5.3-flashx", None, "worker", "quick_worker", "retired", None),
    ("quick-glm53-openrouter-flashx", "subagent", "opencode", "openrouter/z-ai/glm-5.3-flashx", None, "worker", "quick_worker", "active", None),
    ("quick-glm53-openrouter-prime", "subagent", "opencode", "openrouter/z-ai/glm-5.3-prime", None, "worker", "quick_worker", "active", None),
    ("quick-glm53sub-flash-high", "subagent", "opencode", "zai-coding-plan/glm-5.3-flash", "high", "worker", "quick_worker", "active", None),
    ("quick-glm53sub-flash-max", "subagent", "opencode", "zai-coding-plan/glm-5.3-flash", "max", "worker", "quick_worker", "active", None),
    ("quick-glm53sub-high", "subagent", "opencode", "zai-coding-plan/glm-5.3", "high", "worker", "quick_worker", "active", None),
    ("quick-glm53sub-max", "subagent", "opencode", "zai-coding-plan/glm-5.3", "max", "worker", "quick_worker", "active", None),
    ("quick-glm54sub-high", "subagent", "opencode", "zai-coding-plan/glm-5.4", "high", "worker", "quick_worker", "active", None),
    ("quick-glm54sub-max", "subagent", "opencode", "zai-coding-plan/glm-5.4", "max", "worker", "quick_worker", "active", None),
    ("quick-grok47sub-high", "subagent", "opencode", "xai/grok-4.7", "high", "worker", "quick_worker", "active", None),
    ("quick-grok47sub-xhigh", "subagent", "opencode", "xai/grok-4.7", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-haiku55-high", "subagent", "claude-code", "anthropic/claude-haiku-5-5", "high", "worker", "quick_worker", "active", None),
    ("quick-haiku55-low", "subagent", "claude-code", "anthropic/claude-haiku-5-5", "low", "worker", "quick_worker", "active", None),
    ("quick-haiku55-max", "subagent", "claude-code", "anthropic/claude-haiku-5-5", "max", "worker", "quick_worker", "active", None),
    ("quick-haiku55-medium", "subagent", "claude-code", "anthropic/claude-haiku-5-5", "medium", "worker", "quick_worker", "active", None),
    ("quick-haiku55-xhigh", "subagent", "claude-code", "anthropic/claude-haiku-5-5", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-kimi-k3-or", "subagent", "opencode", "openrouter/moonshotai/kimi-k3", "max", "worker", "quick_worker", "active", None),
    ("quick-kimi31-high", "subagent", "opencode", "kimi-code-plan-global/k3.1-pro", "high", "worker", "quick_worker", "active", None),
    ("quick-kimi31-max", "subagent", "opencode", "kimi-code-plan-global/k3.1-pro", "max", "worker", "quick_worker", "active", None),
    ("quick-luna6-high", "subagent", "opencode", "openai/gpt-6-luna", "high", "worker", "quick_worker", "active", None),
    ("quick-opus55-high", "subagent", "claude-code", "anthropic/claude-opus-5-5", "high", "worker", "quick_worker", "active", None),
    ("quick-opus55-max", "subagent", "claude-code", "anthropic/claude-opus-5-5", "max", "worker", "quick_worker", "active", None),
    ("quick-opus55-medium", "subagent", "claude-code", "anthropic/claude-opus-5-5", "medium", "worker", "quick_worker", "active", None),
    ("quick-opus55-xhigh", "subagent", "claude-code", "anthropic/claude-opus-5-5", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-sol61-fast-high", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "high", "worker", "quick_worker", "active", None),
    ("quick-sol61-fast-low", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "low", "worker", "quick_worker", "active", None),
    ("quick-sol61-fast-max", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "max", "worker", "quick_worker", "active", None),
    ("quick-sol61-fast-medium", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "medium", "worker", "quick_worker", "active", None),
    ("quick-sol61-fast-xhigh", "subagent", "opencode", "openai/gpt-6.1-sol-fast", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-sol61-high", "subagent", "opencode", "openai/gpt-6.1-sol", "high", "worker", "quick_worker", "active", None),
    ("quick-sol61-low", "subagent", "opencode", "openai/gpt-6.1-sol", "low", "worker", "quick_worker", "active", None),
    ("quick-sol61-max", "subagent", "opencode", "openai/gpt-6.1-sol", "max", "worker", "quick_worker", "active", None),
    ("quick-sol61-medium", "subagent", "opencode", "openai/gpt-6.1-sol", "medium", "worker", "quick_worker", "active", None),
    ("quick-sol61-xhigh", "subagent", "opencode", "openai/gpt-6.1-sol", "xhigh", "worker", "quick_worker", "active", None),
    ("quick-sol62-fast-high", "subagent", "opencode", "openai/gpt-6.2-sol-fast", "high", "worker", "quick_worker", "not_for_use", "quick-sol61-fast-high"),
    ("quick-sol62-fast-low", "subagent", "opencode", "openai/gpt-6.2-sol-fast", "low", "worker", "quick_worker", "not_for_use", "quick-sol61-fast-low"),
    ("quick-sol62-fast-max", "subagent", "opencode", "openai/gpt-6.2-sol-fast", "max", "worker", "quick_worker", "not_for_use", "quick-sol61-fast-max"),
    ("quick-sol62-fast-medium", "subagent", "opencode", "openai/gpt-6.2-sol-fast", "medium", "worker", "quick_worker", "not_for_use", "quick-sol61-fast-medium"),
    ("quick-sol62-fast-xhigh", "subagent", "opencode", "openai/gpt-6.2-sol-fast", "xhigh", "worker", "quick_worker", "not_for_use", "quick-sol61-fast-xhigh"),
    ("quick-sol62-high", "subagent", "opencode", "openai/gpt-6.2-sol", "high", "worker", "quick_worker", "not_for_use", "quick-sol61-high"),
    ("quick-sol62-low", "subagent", "opencode", "openai/gpt-6.2-sol", "low", "worker", "quick_worker", "not_for_use", "quick-sol61-low"),
    ("quick-sol62-max", "subagent", "opencode", "openai/gpt-6.2-sol", "max", "worker", "quick_worker", "not_for_use", "quick-sol61-max"),
    ("quick-sol62-medium", "subagent", "opencode", "openai/gpt-6.2-sol", "medium", "worker", "quick_worker", "not_for_use", "quick-sol61-medium"),
    ("quick-sol62-xhigh", "subagent", "opencode", "openai/gpt-6.2-sol", "xhigh", "worker", "quick_worker", "not_for_use", "quick-sol61-xhigh"),
    ("qwen3-max", "subagent", "opencode", "openrouter/qwen/qwen3.8-max-0902", "xhigh", "worker", "cast_worker", "active", None),
    ("sol61-high", "subagent", "opencode", "openai/gpt-6.1-sol", "high", "worker", "cast_worker", "active", None),
    ("sol61-max-or", "subagent", "opencode", "openrouter/openai/gpt-6.1-sol", "max", "worker", "cast_worker", "active", None),
    ("sol61-max", "subagent", "opencode", "openai/gpt-6.1-sol", "max", "worker", "cast_worker", "active", None),
    ("sol61-medium", "subagent", "opencode", "openai/gpt-6.1-sol", "medium", "worker", "cast_worker", "active", None),
    ("sol61-or", "subagent", "opencode", "openrouter/openai/gpt-6.1-sol", "high", "worker", "cast_worker", "active", None),
    ("sol61-xhigh-or", "subagent", "opencode", "openrouter/openai/gpt-6.1-sol", "xhigh", "worker", "cast_worker", "active", None),
    ("sol61-xhigh", "subagent", "opencode", "openai/gpt-6.1-sol", "xhigh", "worker", "cast_worker", "active", None),
    ("sol61", "subagent", "opencode", "openai/gpt-6.1-sol", "high", "worker", "cast_worker", "active", None),
    ("sol62-high", "subagent", "opencode", "openai/gpt-6.2-sol", "high", "worker", "cast_worker", "not_for_use", "sol61-high"),
    ("sol62-max-or", "subagent", "opencode", "openrouter/openai/gpt-6.2-sol", "max", "worker", "cast_worker", "not_for_use", "sol61-max-or"),
    ("sol62-max", "subagent", "opencode", "openai/gpt-6.2-sol", "max", "worker", "cast_worker", "not_for_use", "sol61-max"),
    ("sol62-medium", "subagent", "opencode", "openai/gpt-6.2-sol", "medium", "worker", "cast_worker", "not_for_use", "sol61-medium"),
    ("sol62-or", "subagent", "opencode", "openrouter/openai/gpt-6.2-sol", "high", "worker", "cast_worker", "not_for_use", "sol61-or"),
    ("sol62-xhigh-or", "subagent", "opencode", "openrouter/openai/gpt-6.2-sol", "xhigh", "worker", "cast_worker", "not_for_use", "sol61-xhigh-or"),
    ("sol62-xhigh", "subagent", "opencode", "openai/gpt-6.2-sol", "xhigh", "worker", "cast_worker", "not_for_use", "sol61-xhigh"),
    ("sol62", "subagent", "opencode", "openai/gpt-6.2-sol", "high", "worker", "cast_worker", "not_for_use", "sol61"),
)

AGY_2_AGENTS = {
    "quick-neon-xhigh": ("subagent", "antigravity", "antigravity/gemini-4-neon", "xhigh", "neon", ("quick", "conductor")),
    "quick-neon-high": ("subagent", "antigravity", "antigravity/gemini-4-neon", "high", "neon", ("quick", "conductor")),
}


def _ensure_paths(*paths: Path) -> None:
    for p in paths:
        s = str(p)
        if s not in sys.path:
            sys.path.insert(0, s)


def _import_agent_catalog():
    _ensure_paths(SCRIPTS)
    try:
        return importlib.import_module("agent_catalog")
    except ImportError as exc:
        pytest.fail(f"AP-P2 missing scripts/agent_catalog.py: {exc}")


def _write_temp_catalog_with_synth(tmp_path: Path) -> Path:
    assert AGENTS_TOML.is_file(), f"missing {AGENTS_TOML} (AP-P2)"
    raw = AGENTS_TOML.read_text(encoding="utf-8")
    addition = (
        '\n[agents.quick-synth-high]\n'
        'mode = "subagent"\n'
        'backend = "opencode"\n'
        'install_in_opencode = true\n'
        'model = "openai/gpt-6.1-sol"\n'
        'effort = "high"\n'
        'permission_profile = "worker"\n'
        'body_template = "quick_worker"\n'
        'status = "active"\n'
        'description = "Synthetic single-edit propagation witness agent."\n'
    )
    out = tmp_path / "agents.toml"
    out.write_text(raw + addition, encoding="utf-8")
    return out


def _redirect_agent_catalog(monkeypatch, ac, target: Path) -> None:
    """Redirect agent_catalog's default path to `target` regardless of private constant names."""
    orig_load = ac.load_catalog

    def _patched_load(*, path=None):
        return orig_load(path=target if path is None else path)

    monkeypatch.setattr(ac, "load_catalog", _patched_load)
    for attr in dir(ac):
        val = getattr(ac, attr, None)
        if isinstance(val, Path) and val.name == "agents.toml":
            monkeypatch.setattr(ac, attr, target)


# ---------------------------------------------------------------------------
# AT-AP03 · 146-agent completeness, D6 invariants & fail-closed validation
# ---------------------------------------------------------------------------

def test_at_ap03_146_agent_completeness_and_parity():
    """AT-AP03: config/agents.toml declares all 144 legacy agents + 2 Antigravity agents (146 total)
    with exact mode, backend, install_in_opencode, model, effort, permission_profile, body_template,
    status (31 not_for_use, 2 retired, 113 active), twin_agent, and MANAGED_AGENT_HEADER rendering."""
    ac = _import_agent_catalog()
    assert AGENTS_TOML.is_file(), f"missing {AGENTS_TOML}"
    assert ac.MANAGED_AGENT_HEADER == "---\n# managed-by: opencode-companion/agent-catalog\n"

    catalog = ac.load_catalog()
    assert len(catalog) == 146, f"expected 146 agents (144 legacy + 2 antigravity), got {len(catalog)}"

    expected_names = {r[0] for r in LEGACY_144_AGENTS} | set(AGY_2_AGENTS)
    assert set(catalog.keys()) == expected_names, (
        f"agent set mismatch: missing={sorted(expected_names - set(catalog))}, "
        f"extra={sorted(set(catalog) - expected_names)}"
    )

    assert len(ac.opencode_agents()) == 117
    assert len(ac.claude_only_agents()) == 27
    assert len(ac.antigravity_agents()) == 2
    assert sum(1 for s in catalog.values() if s.mode == "primary") == 3
    assert sum(1 for s in catalog.values() if s.mode == "subagent") == 143
    assert sum(1 for s in catalog.values() if s.status == "not_for_use") == 31
    assert sum(1 for s in catalog.values() if s.status == "retired") == 2
    assert sum(1 for s in catalog.values() if s.status == "active") == 113

    for name, mode, backend, model, effort, perm, bt, status, expected_twin in LEGACY_144_AGENTS:
        spec = catalog[name]
        assert spec.name == name
        assert spec.mode == mode, f"{name}: mode {spec.mode!r} != {mode!r}"
        assert spec.backend == backend, f"{name}: backend {spec.backend!r} != {backend!r}"
        assert spec.install_in_opencode is (backend == "opencode"), f"{name}: D6 install_in_opencode mismatch"
        assert spec.model == model, f"{name}: model {spec.model!r} != {model!r}"
        assert spec.effort == effort, f"{name}: effort {spec.effort!r} != {effort!r}"
        expected_ref = f"{model}#{effort}" if (model and effort) else model
        assert spec.model_ref == expected_ref, f"{name}: model_ref {spec.model_ref!r} != {expected_ref!r}"
        assert spec.permission_profile == perm, f"{name}: permission_profile {spec.permission_profile!r} != {perm!r}"
        assert spec.body_template == bt, f"{name}: body_template {spec.body_template!r} != {bt!r}"
        assert spec.status == status, f"{name}: status {spec.status!r} != {status!r}"
        assert isinstance(spec.description, str) and spec.description.strip(), f"{name}: empty description"
        if status != "active":
            assert spec.status_reason and spec.status_reason.strip(), f"{name}: missing status_reason"
            assert spec.twin_agent in catalog and catalog[spec.twin_agent].status == "active", (
                f"{name}: twin_agent {spec.twin_agent!r} must be an active agent"
            )
        if expected_twin is not None:
            assert spec.twin_agent == expected_twin, f"{name}: twin_agent {spec.twin_agent!r} != {expected_twin!r}"
            assert ac.twin_agent(name) == expected_twin

    for name, (mode, backend, model, effort, family, launch_modes) in AGY_2_AGENTS.items():
        spec = catalog[name]
        assert spec.mode == mode
        assert spec.backend == backend
        assert spec.install_in_opencode is False
        assert spec.model == model
        assert spec.effort == effort
        assert spec.model_ref == f"{model}#{effort}"
        assert spec.family == family
        assert tuple(spec.launch_modes) == launch_modes
        assert spec.status == "active"

    # D6 render refusal for non-OpenCode agents; valid YAML + MANAGED_AGENT_HEADER for OpenCode agents
    for blocked in ("quick-opus55-max", "opus55", "quick-neon-xhigh"):
        with pytest.raises((ValueError, ac.InvalidAgentCatalogError)):
            ac.render_opencode_agent_md(blocked)

    rendered = ac.render_opencode_agent_md("quick-sol61-high")
    assert isinstance(rendered, bytes)
    assert rendered.startswith(ac.MANAGED_AGENT_HEADER.encode("utf-8"))
    assert b"mode: subagent\n" in rendered
    assert b"model: openai/gpt-6.1-sol#high\n" in rendered


def test_at_ap03_fail_closed_d6_and_schema_validation(tmp_path):
    """AT-AP03: load_catalog raises InvalidAgentCatalogError(ValueError) on D6 install_in_opencode
    violations, wrong provider prefix, missing/inactive twin_agent, invalid effort/model, missing
    status_reason, or empty description."""
    ac = _import_agent_catalog()
    assert issubclass(ac.InvalidAgentCatalogError, ValueError)
    assert AGENTS_TOML.is_file(), f"missing {AGENTS_TOML}"
    base = AGENTS_TOML.read_text(encoding="utf-8")

    # Sanity: valid base parses with tomllib
    parsed = tomllib.loads(base)
    assert parsed.get("schema_version") == 1

    def _expect_fail(name: str, extra_toml: str, *, replace: tuple[str, str] | None = None):
        content = base.replace(replace[0], replace[1], 1) if replace else (base + "\n" + extra_toml)
        p = tmp_path / f"bad_{name}.toml"
        p.write_text(content, encoding="utf-8")
        with pytest.raises(ac.InvalidAgentCatalogError):
            ac.load_catalog(path=p)

    # Corrupt TOML
    bad_syntax = tmp_path / "corrupt.toml"
    bad_syntax.write_text("[agents.broken\nmode = 123\n", encoding="utf-8")
    with pytest.raises(ac.InvalidAgentCatalogError):
        ac.load_catalog(path=bad_syntax)

    # Wrong schema_version
    _expect_fail("wrong_schema", "", replace=("schema_version = 1", "schema_version = 99"))

    # D6 violation: claude-code with install_in_opencode = true
    _expect_fail(
        "d6_claude_install",
        '[agents.bad-d6-claude]\nmode = "subagent"\nbackend = "claude-code"\ninstall_in_opencode = true\n'
        'model = "anthropic/claude-opus-5-5"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "bad"\n',
    )

    # D6 violation: antigravity with install_in_opencode = true
    _expect_fail(
        "d6_agy_install",
        '[agents.bad-d6-agy]\nmode = "subagent"\nbackend = "antigravity"\ninstall_in_opencode = true\n'
        'model = "antigravity/gemini-4-neon"\neffort = "xhigh"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "bad"\n',
    )

    # Wrong provider prefix for claude-code
    _expect_fail(
        "claude_wrong_prefix",
        '[agents.bad-claude-prefix]\nmode = "subagent"\nbackend = "claude-code"\ninstall_in_opencode = false\n'
        'model = "openai/gpt-6.1-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "bad"\n',
    )

    # Undeclared antigravity model or effort
    _expect_fail(
        "agy_bad_effort",
        '[agents.bad-agy-effort]\nmode = "subagent"\nbackend = "antigravity"\ninstall_in_opencode = false\n'
        'model = "antigravity/gemini-4-neon"\neffort = "max"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "bad"\n',
    )

    # Undeclared effort
    _expect_fail(
        "bad_effort",
        '[agents.bad-effort]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.1-sol"\neffort = "ultracode"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "bad"\n',
    )

    # Missing twin_agent target
    _expect_fail(
        "missing_twin",
        '[agents.bad-twin]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.2-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "not_for_use"\nstatus_reason = "banned"\n'
        'twin_agent = "does-not-exist"\ndescription = "bad"\n',
    )

    # Non-active twin_agent target
    _expect_fail(
        "inactive_twin",
        '[agents.bad-twin-inactive]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.2-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "not_for_use"\nstatus_reason = "banned"\n'
        'twin_agent = "quick-sol62-high"\ndescription = "bad"\n',
    )

    # Missing status_reason on non-active agent
    _expect_fail(
        "missing_reason",
        '[agents.bad-no-reason]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.1-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "retired"\ndescription = "bad"\n',
    )

    # Empty description
    _expect_fail(
        "empty_desc",
        '[agents.bad-empty-desc]\nmode = "subagent"\nbackend = "opencode"\ninstall_in_opencode = true\n'
        'model = "openai/gpt-6.1-sol"\neffort = "high"\npermission_profile = "worker"\n'
        'body_template = "quick_worker"\nstatus = "active"\ndescription = "   "\n',
    )


# ---------------------------------------------------------------------------
# AT-AP04 · Single-edit agent propagation witness
# ---------------------------------------------------------------------------

def test_at_ap04_single_edit_agent_catalog_and_render(tmp_path):
    """AT-AP04 (AP-P2 core): adding quick-synth-high in temp agents.toml propagates through
    agent_catalog lookup and in-memory OpenCode Markdown rendering."""
    ac = _import_agent_catalog()
    synth_path = _write_temp_catalog_with_synth(tmp_path)

    spec = ac.require_agent("quick-synth-high", path=synth_path)
    assert spec.model == "openai/gpt-6.1-sol"
    assert spec.effort == "high"
    assert spec.model_ref == "openai/gpt-6.1-sol#high"
    assert spec.install_in_opencode is True
    assert any(a.name == "quick-synth-high" for a in ac.opencode_agents(path=synth_path))

    md = ac.render_opencode_agent_md("quick-synth-high", path=synth_path)
    assert md.startswith(ac.MANAGED_AGENT_HEADER.encode("utf-8"))
    assert b"model: openai/gpt-6.1-sol#high\n" in md


def test_at_ap04_single_edit_backend_and_allocator_propagation(tmp_path, monkeypatch):
    """AT-AP04 (AP-P3 seam): synthetic quick-synth-high propagates through oc_backend.backend_for,
    oc_seat_posture.model_of_agent, oc_allocator.Agents.model, and oc_allocator_compile.SeatCatalog.route
    with zero code edits (green once AP-P3 joins)."""
    ac = _import_agent_catalog()
    synth_path = _write_temp_catalog_with_synth(tmp_path)
    _redirect_agent_catalog(monkeypatch, ac, synth_path)

    _ensure_paths(SCRIPTS)
    import oc_backend
    import oc_seat_posture
    import oc_allocator
    import oc_allocator_compile

    assert oc_backend.backend_for("quick-synth-high") == "opencode"
    assert oc_seat_posture.model_of_agent("quick-synth-high") == "openai/gpt-6.1-sol#high"

    agents = oc_allocator.Agents()
    assert agents.model("quick-synth-high", "at-ap04") == "openai/gpt-6.1-sol"

    seat_cat = oc_allocator_compile.SeatCatalog()
    route = seat_cat.route("quick-synth-high")
    assert route["agent"] == "quick-synth-high"
    assert route["model"] == "openai/gpt-6.1-sol"


def test_at_ap04_single_edit_cli_boom_and_staging_propagation(tmp_path, monkeypatch):
    """AT-AP04 (AP-P5 seam): synthetic quick-synth-high propagates through oc_seat.agent_model/variant,
    oc_preflight.agent_file_variant, boom_bridge._cast_problem, and opencode_server.rendered_agent_bytes()
    with zero code edits (green once AP-P5 joins)."""
    ac = _import_agent_catalog()
    synth_path = _write_temp_catalog_with_synth(tmp_path)
    _redirect_agent_catalog(monkeypatch, ac, synth_path)

    _ensure_paths(SCRIPTS, PANE)
    import oc_seat
    import oc_preflight
    import opencode_server
    import boom_bridge

    model_info = oc_seat.agent_model("quick-synth-high")
    if isinstance(model_info, dict):
        assert model_info.get("providerID") == "openai" and model_info.get("id") == "gpt-6.1-sol"
    else:
        assert "openai/gpt-6.1-sol" in str(model_info)
    assert oc_seat.agent_variant("quick-synth-high") == "high"

    exists, variant = oc_preflight.agent_file_variant("quick-synth-high")
    assert (exists, variant) == (True, "high")

    assert boom_bridge._cast_problem("quick-synth-high") is None

    rendered = opencode_server.rendered_agent_bytes()
    assert "quick-synth-high.md" in rendered
    assert rendered["quick-synth-high.md"].startswith(ac.MANAGED_AGENT_HEADER.encode("utf-8"))
