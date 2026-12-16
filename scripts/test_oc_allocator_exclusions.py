"""Unit 6 6e (U6-P8, U6-P10, Q3): declared exact model catalog, family exclusions, exact catalog costs."""
from __future__ import annotations

import copy
import json
import sqlite3
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import agent_catalog  # noqa: E402
import allocator_providers as providers  # noqa: E402
from engine.state import sessions as state_sessions  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_backend  # noqa: E402


def test_family_by_exact_catalog_entry():
    """Model maker family and declared window come from exact <provider>/<model> catalog lookup with zero substring fallback."""
    assert providers.model_entry("anthropic/claude-opus-5-5") == {"family": "claude", "window": 1000000}
    assert providers.model_entry("openai/gpt-6.1-sol") == {"family": "gpt", "window": 872000}
    assert providers.model_entry("opencode-go/deepseek-v4.1-flash") == {
        "family": "deepseek",
        "window": 1000000,
        "pool_model": "deepseek-v4.1-flash",
    }
    assert providers.model_entry("antigravity/gemini-4-neon") == {"family": "gemini", "window": 1048576}
    assert providers.model_entry("kimi-code-plan-global/k3.1-pro") == {"family": "kimi", "window": 1048576}
    assert providers.model_entry("zai-coding-plan/glm-5.3-flash") == {"family": "glm", "window": 1000000}
    assert providers.model_entry("xai/grok-4.7") == {"family": "grok", "window": 500000}
    assert providers.model_entry("commandcode/deepseek/deepseek-v4.1-flash") == {
        "family": "deepseek",
        "window": 1000000,
        "pool_model": "deepseek-v4.1-flash",
    }

    # Returned dict is a defensive copy, never a live reference into the cached table.
    entry = providers.model_entry("anthropic/claude-opus-5-5")
    assert entry is not None
    entry["family"] = "mutated"
    assert providers.model_entry("anthropic/claude-opus-5-5") == {"family": "claude", "window": 1000000}

    # Bare ids, #variant-suffixed refs, unknown providers, and prefix/substring cousins do not match.
    for non_exact in (
        None,
        "",
        "claude-opus-5-5",
        "anthropic/claude-opus-5-5#high",
        "unknown-provider/claude-opus-5-5",
        "anthropic/claude-opus-5-5-20260901",
        "gpt-6.1-sol",
        "gemini-4-neon",
    ):
        assert providers.model_entry(non_exact) is None, non_exact

    # Substring family guessers and .md agent-model scraper are deleted.
    for deleted in (
        "model_family_known",
        "model_family",
        "agent_model",
        "agent_model_family",
        "ignition_family",
        "billed_providers",
    ):
        assert not hasattr(providers, deleted), deleted


def test_unknown_family_refused():
    """While exclusions are non-empty, any model absent from the catalog refuses; when [], it is admitted."""
    catalog = providers.load_provider_data()

    # Unknown model whose name contains a non-Chinese maker substring still fails closed under exclusions.
    for unknown in (
        "unknown-provider/claude-opus-5-5",
        "openai/gpt-unregistered-9",
        "claude-opus-5-5",
    ):
        res = state_sessions.x11_admit_request(
            ["rule:no_chinese"],
            requested_model=unknown,
            catalog=catalog,
        )
        assert res["proved"] is False, unknown
        assert res["code"] == "not_proved", unknown

        res_family = state_sessions.x11_admit_request(
            ["deepseek"],
            requested_model=unknown,
            catalog=catalog,
        )
        assert res_family["proved"] is False, unknown

        # Empty exclusion set [] admits without requiring a catalog family.
        res_empty = state_sessions.x11_admit_request(
            [],
            requested_model=unknown,
            catalog=catalog,
        )
        assert res_empty["proved"] is True, unknown

    # Unrecorded exclusions (None) always fail closed.
    res_null = state_sessions.x11_admit_request(
        None,
        requested_model="anthropic/claude-opus-5-5",
        catalog=catalog,
    )
    assert res_null["proved"] is False

    # Declared non-Chinese models pass under rule:no_chinese across Claude, OpenCode, and Neon.
    for allowed in (
        "anthropic/claude-opus-5-5",
        "openai/gpt-6.1-sol",
        "antigravity/gemini-4-neon",
        "xai/grok-4.7",
    ):
        res = state_sessions.x11_admit_request(
            ["rule:no_chinese"],
            requested_model=allowed,
            catalog=catalog,
        )
        assert res["proved"] is True, allowed

    # Declared Chinese models are refused under rule:no_chinese regardless of hosting provider.
    for blocked in (
        "opencode-go/deepseek-v4.1-flash",
        "openrouter/deepseek/deepseek-v4.1-flash-1017",
        "kimi-code-plan-global/k3.1-pro",
        "zai-coding-plan/glm-5.3-flash",
        "openrouter/qwen/qwen3.8-max-0902",
    ):
        res = state_sessions.x11_admit_request(
            ["rule:no_chinese"],
            requested_model=blocked,
            catalog=catalog,
        )
        assert res["proved"] is False, blocked


def test_rule_expanded_at_each_read(tmp_path):
    """Exclusion rules (rule:<name>) stay unexpanded in storage and expand from the current catalog on each read."""
    base = providers.load_provider_data()
    assert state_sessions.x11_admit_request(
        ["rule:no_chinese"],
        requested_model="xai/grok-4.7",
        catalog=base,
    )["proved"] is True

    # Mutate the provider table on disk so rule:no_chinese includes grok, then re-read.
    modified_data = copy.deepcopy(base)
    modified_data["rules"]["no_chinese"] = [*modified_data["rules"]["no_chinese"], "grok"]
    alt_path = tmp_path / "allocator-providers.json"
    alt_path.write_text(json.dumps(modified_data), encoding="utf-8")
    reloaded = providers.load_provider_data(alt_path)

    res = state_sessions.x11_admit_request(
        ["rule:no_chinese"],
        requested_model="xai/grok-4.7",
        catalog=reloaded,
    )
    assert res["proved"] is False
    assert res["code"] == "not_proved"
    assert "grok" in (res.get("reason") or "")

    # Unknown rule name fails closed.
    bad_rule = state_sessions.x11_admit_request(
        ["rule:no_such_rule"],
        requested_model="anthropic/claude-opus-5-5",
        catalog=base,
    )
    assert bad_rule["proved"] is False
    assert bad_rule["code"] == "not_proved"


def test_company_facing_tier_gone():
    """The company_facing tier, alloc_ladders.no_chinese, and alloc_ladder_rungs.cash_route_ok are gone."""
    from engine.alloc import schema as alloc_schema

    store = Store.memory()
    try:
        alloc_schema.ensure(store)
        with store.write("alloc") as tx:
            ladders_cols = {
                row["name"]
                for row in tx.execute("PRAGMA table_info(alloc_ladders)").fetchall()
            }
            rungs_cols = {
                row["name"]
                for row in tx.execute("PRAGMA table_info(alloc_ladder_rungs)").fetchall()
            }
            assert "no_chinese" not in ladders_cols
            assert "cash_route_ok" not in rungs_cols

            tx.execute(
                """
                INSERT INTO alloc_ladders
                    (ladder_id, scope_kind, scope_key, ladder_name, roles_json,
                     enabled, pinned, version, updated_at, updated_by)
                VALUES ('test-ladder', 'global', 'global', 'worker', '["worker"]',
                        1, 0, 1, 100.0, 'ses_test')
                """
            )
            with pytest.raises(sqlite3.IntegrityError):
                tx.execute(
                    """
                    INSERT INTO alloc_ladder_rungs
                        (ladder_id, tier, ordinal, agent, model, effort, account, route_pool, banned)
                    VALUES ('test-ladder', 'company_facing', 0, 'quick-opus55-high',
                            'anthropic/claude-opus-5-5', 'high', '', 'claude', 0)
                    """
                )
            tx.execute(
                """
                INSERT INTO alloc_ladder_rungs
                    (ladder_id, tier, ordinal, agent, model, effort, account, route_pool, banned)
                VALUES ('test-ladder', 'preferred', 0, 'quick-opus55-high',
                        'anthropic/claude-opus-5-5', 'high', '', 'claude', 0)
                """
            )
    finally:
        store.close()


def test_resolve_catalog_cost_exact_match_only_no_proxy_or_prefix():
    """resolve_catalog_cost matches exact catalog[provider]['models'][model_id]['cost'] only."""
    catalog = {
        "openai": {
            "models": {
                "gpt-6.1-sol": {"cost": {"input": 2.5, "output": 10.0}},
                "gpt-6.1-sol-fast": {"cost": {"input": 5.0, "output": 20.0}},
            }
        },
        "anthropic": {
            "models": {
                "claude-opus-5-5": {"cost": {"input": 15.0, "output": 75.0}},
            }
        },
    }

    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol", catalog) == (
        {"input": 2.5, "output": 10.0},
        None,
    )
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-fast", catalog) == (
        {"input": 5.0, "output": 20.0},
        None,
    )
    assert providers.resolve_catalog_cost("anthropic", "claude-opus-5-5", catalog) == (
        {"input": 15.0, "output": 75.0},
        None,
    )

    # Dated suffix must NOT proxy to undated base model.
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-2026-09-01", catalog) == ({}, None)
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-20260901", catalog) == ({}, None)

    # Claude prefix must NOT match shorter catalog key.
    assert providers.resolve_catalog_cost("anthropic", "claude-opus-5-5-20260901", catalog) == ({}, None)
    assert providers.resolve_catalog_cost("anthropic", "claude-opus-5-5-preview", catalog) == ({}, None)

    # Priority -fast variant absent from catalog must NOT fall back to base model.
    assert providers.resolve_catalog_cost("anthropic", "claude-opus-5-5-fast", catalog) == ({}, None)


def test_every_agent_and_native_quick_worker_model_resolves_to_catalog_key():
    """Every model in config/agents.toml and every native quick worker has an exact key in models."""
    data = providers.load_provider_data()
    families = {row["family"] for row in data["families"]}
    models_table = data["models"]

    catalog_agents = agent_catalog.load_catalog()
    assert catalog_agents, "agent catalog must not be empty"
    missing_agents: dict[str, str] = {}
    for name, spec in catalog_agents.items():
        if spec.model is None:
            continue
        entry = providers.model_entry(spec.model)
        if entry is None or entry.get("family") not in families:
            missing_agents[name] = spec.model
    assert missing_agents == {}

    native = oc_backend.native_quick_workers()
    assert native, "native quick workers projection must not be empty"
    missing_native: dict[str, str] = {}
    for alias, row in native.items():
        key = f"{row['backend']}/{row['model']}"
        entry = providers.model_entry(key)
        if entry is None or entry.get("family") not in families:
            missing_native[alias] = key
    assert missing_native == {}

    # No billing_identity booleans remain on any provider row or capabilities table.
    for meter_id, row in data["providers"].items():
        assert "billing_identity" not in row, meter_id
        assert "billing_identity" not in (row.get("capabilities") or {}), meter_id
    assert models_table
