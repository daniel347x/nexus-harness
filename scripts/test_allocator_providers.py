"""Provider policy is one data file: config/allocator-providers.json, read by scripts/allocator_providers.py.

These tests hold the migration's promises: the file carries the contract's shape, the allocator and the usage database
read their rules, families, caps and peak clocks *from it* (not from literals in their own source), every agent model
in the repository resolves to a maker family in it, and a malformed file fails loudly at load.
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import allocator_providers as providers  # noqa: E402
import oc_allocator as al  # noqa: E402
import usage_db_prices as prices  # noqa: E402

DATA = HERE.parent / "config" / "allocator-providers.json"
MON_0730 = datetime(2026, 11, 16, 7, 30, tzinfo=timezone.utc).timestamp()   # a Monday


def test_the_file_carries_the_contract_shape():
    data = providers.load_provider_data()
    assert data["schema"] == "allocator-providers/2"
    assert "seat_caps" not in data
    assert "defaults" not in data
    assert "conversions" not in data
    assert isinstance(data["rules"]["no_chinese"], list)
    assert data["families"] and all(set(row) == {"family", "keys"} and row["keys"] for row in data["families"])
    assert isinstance(data["models"], dict) and data["models"]
    assert set(data["background_work"]) == {"standing_roles", "rows", "launchers"}
    assert data["background_work"]["standing_roles"] == {
        "role:primary": False,
        "role:inbox": True,
        "role:desk": False,
        "role:allocator": True,
    }
    assert data["background_work"]["rows"]["MGR_TOOL.desk"] is False
    assert data["background_work"]["rows"]["MGR_TOOL.desk_report"] is False
    assert data["background_work"]["rows"]["MGR_TOOL"] is True
    assert data["background_work"]["launchers"]["memory.desk"] is False
    assert data["background_work"]["launchers"]["oc_desk.run"] is False
    assert data["background_work"]["launchers"]["oc_standing.start"] is False
    assert data["background_work"]["launchers"]["oc_standing.adopt"] is False
    assert data["background_work"]["launchers"]["memory.desk_report"] is False
    assert data["background_work"]["launchers"]["memory.proxy"] is False
    assert data["background_work"]["launchers"]["oc_desk.explain"] is False
    assert data["background_work"]["launchers"]["oc_desk.grill"] is False
    assert data["background_work"]["launchers"]["memory.claim-writer"] is True
    assert data["background_work"]["launchers"]["memory.engine-daily"] is True
    assert data["background_work"]["launchers"]["oc_engine.daily"] is True
    assert data["background_work"]["launchers"]["oc_standing.watch"] is True
    assert set(data["peak_clocks"]) == {"zai", "opencode-go"}
    assert data["go_peak_models"] == ["deepseek-v4.1-flash", "deepseek-v4-pro"]
    assert data["providers"]["kimi"]["capabilities"]["start_gate"] == "unclosed_sessions"
    assert data["providers"]["kimi"]["capabilities"]["concurrency_limit"] == 4
    for meter_id, row in data["providers"].items():
        assert "default_account" not in row, meter_id
        assert "refusal_default_account" not in row, meter_id
        assert "billing_identity" not in row, meter_id
    # the load is plain JSON, exactly as the file says (the loader adds nothing and converts nothing)
    assert data == json.loads(DATA.read_text(encoding="utf-8"))
    assert providers.load_provider_data() is providers.load_provider_data()


def test_the_allocator_reads_its_policy_from_the_file():
    data = providers.load_provider_data()
    assert al.RULES == {name: frozenset(families) for name, families in data["rules"].items()}


def test_no_defaults_or_conversions_block():
    """6i (U6-P15): defaults, conversions, seat_caps, single_account_map, and window_conversion_spec are gone."""
    raw = json.loads(DATA.read_text(encoding="utf-8"))
    for removed in ("defaults", "conversions", "seat_caps"):
        assert removed not in raw
    for meter_id, row in raw["providers"].items():
        assert "default_account" not in row, meter_id
        assert "refusal_default_account" not in row, meter_id
    for removed_fn in ("defaults", "conversion", "window_conversion_spec", "single_account_map"):
        assert not hasattr(providers, removed_fn), removed_fn


def test_absent_account_not_recorded_no_main_default():
    """6i (U6-P15): absent raw account returns (billing_provider, None, 'not_recorded'), never synthesizing 'main'."""
    for prov, expected_bp in (
        ("zai-coding-plan", "zai-coding-plan"),
        ("kimi-code-plan-global", "kimi-code-plan-global"),
        ("ollama-cloud", "ollama-cloud"),
        ("commandcode", "commandcode"),
        ("opendesign", "opendesign"),
        ("opencode-go", "opencode-go"),
        ("claude", "anthropic"),
        ("chatgpt", "openai"),
    ):
        assert providers.normalize_billing_account(prov, None) == (expected_bp, None, "not_recorded")
        assert providers.normalize_billing_account(prov, "   ") == (expected_bp, None, "not_recorded")
    # Explicit labels still preserve their own kind.
    assert providers.normalize_billing_account("zai-coding-plan", "zai-coding-plan:work") == (
        "zai-coding-plan", "work", "single_account"
    )
    assert providers.normalize_billing_account("opencode-go", "cred_abc123") == (
        "opencode-go", "cred_abc123", "credential_key"
    )


def test_the_usage_database_reads_the_same_peak_table():
    data = providers.load_provider_data()
    assert set(prices.PEAK_CLOCKS) == set(data["peak_clocks"])
    for name, row in data["peak_clocks"].items():
        clock = prices.PEAK_CLOCKS[name]
        assert clock["windows"] == tuple(tuple(pair) for pair in row["windows"])
        assert clock["multiplier"] == row["multiplier"] == 2
        assert clock["label"] == row["label"]
        assert prices._clock_local(clock, MON_0730) is not None      # the zone the file names resolves
    assert prices.GO_PEAK_MODELS == frozenset(data["go_peak_models"])
    assert prices.is_go_peak(MON_0730) is True and prices.peak_clock("opencode-go", MON_0730)["now"] is True


def test_every_agent_model_resolves_to_a_maker_family_in_the_file():
    import agent_catalog
    import oc_backend
    families = {row["family"] for row in providers.load_provider_data()["families"]}
    specs = agent_catalog.load_catalog()
    assert specs, "no agents were read from config/agents.toml"
    unknown = {
        name: spec.model
        for name, spec in specs.items()
        if spec.model is not None and (providers.model_entry(spec.model) or {}).get("family") not in families
    }
    assert unknown == {}
    native_unknown = {
        alias: f"{row['backend']}/{row['model']}"
        for alias, row in oc_backend.native_quick_workers().items()
        if (providers.model_entry(f"{row['backend']}/{row['model']}") or {}).get("family") not in families
    }
    assert native_unknown == {}


@pytest.mark.parametrize("model,expected", [
    ("kimi-code-plan-global/k3.1-pro", {"family": "kimi", "window": 1048576}),
    ("openrouter/moonshotai/kimi-k3", {"family": "kimi", "window": 1048576}),
    ("openrouter/anthropic/claude-opus-5.5", {"family": "claude", "window": 1000000}),
    ("anthropic/claude-opus-5-5", {"family": "claude", "window": 1000000}),
    ("openai/gpt-6.1-sol", {"family": "gpt", "window": 872000}),
    ("opencode-go/deepseek-v4.1-flash", {"family": "deepseek", "window": 1000000, "pool_model": "deepseek-v4.1-flash"}),
    ("commandcode/deepseek/deepseek-v4.1-flash", {"family": "deepseek", "window": 1000000, "pool_model": "deepseek-v4.1-flash"}),
    ("zai-coding-plan/glm-5.3-flash", {"family": "glm", "window": 1000000}),
    ("openrouter/qwen/qwen3.8-max-0902", {"family": "qwen", "window": 1000000}),
    ("xai/grok-4.7", {"family": "grok", "window": 500000}),
    ("google/gemini-3.8-flash", {"family": "gemini", "window": 1048576}),
    ("antigravity/gemini-4-neon", {"family": "gemini", "window": 1048576}),
])
def test_real_model_spellings_map_to_their_maker(model, expected):
    assert providers.model_entry(model) == expected


def test_deepseek_1214_catalog_entries_and_declared_pool_model():
    """packet-r7-pool: exact 6 DeepSeek Flash subscription-pool entries declare pool_model; non-pooled entries omit it."""
    expected_pooled = {
        "commandcode/deepseek/deepseek-v4.1-flash": 1000000,
        "ollama-cloud/deepseek-v4.1-flash": 1048576,
        "ollama-cloud/deepseek-v4.1-flash:1214": 1048576,
        "opencode-go/deepseek-v4.1-flash": 1000000,
        "opendesign/deepseek-v4.1-flash": 1048000,
        "opendesign/deepseek-v4.1-flash-1214": 1048000,
    }
    for model_id, window in expected_pooled.items():
        assert providers.model_entry(model_id) == {
            "family": "deepseek",
            "window": window,
            "pool_model": "deepseek-v4.1-flash",
        }, model_id

    assert providers.model_entry("openrouter/deepseek/deepseek-v4.1-flash-1214") == {
        "family": "deepseek",
        "window": 1048576,
    }
    assert "pool_model" not in (providers.model_entry("openrouter/deepseek/deepseek-v4.1-flash-1214") or {})
    assert "pool_model" not in (providers.model_entry("opencode-go/deepseek-v4-pro") or {})

    data = providers.load_provider_data()
    declared_pooled = {mid for mid, entry in data["models"].items() if "pool_model" in entry}
    assert declared_pooled == set(expected_pooled)


def test_no_chinese_is_complete_over_the_makers_now_in_the_table():
    """The Sample Swarm exclusion (no Chinese model on any provider) names every Chinese maker."""
    chinese = {"deepseek", "glm", "kimi", "qwen", "mimo", "minimax", "stepfun", "hunyuan"}
    assert al.RULES["no_chinese"] == chinese
    assert providers.model_entry("opencode-go/deepseek-v4.1-flash")["family"] in al.RULES["no_chinese"]
    assert providers.model_entry("anthropic/claude-opus-5-5")["family"] not in al.RULES["no_chinese"]


def test_model_entry_returns_declared_window_and_never_synthesizes_when_absent(tmp_path):
    """CQ-9b-1: every declared integer window is returned as-is; an entry omitting window keeps window absent."""
    data = json.loads(DATA.read_text(encoding="utf-8"))
    for mid, entry in data["models"].items():
        assert type(entry["window"]) is int and entry["window"] > 0, mid
        assert providers.model_entry(mid) == entry

    custom = json.loads(DATA.read_text(encoding="utf-8"))
    custom["models"]["openai/gpt-unsourced"] = {"family": "gpt"}
    p = tmp_path / "unsourced.json"
    p.write_text(json.dumps(custom), encoding="utf-8")
    assert providers.model_entry("openai/gpt-unsourced", path=p) == {"family": "gpt"}
    assert "window" not in providers.model_entry("openai/gpt-unsourced", path=p)


def test_background_work_returns_defensive_copy():
    bw = providers.background_work()
    assert bw["standing_roles"]["role:allocator"] is True
    assert bw["standing_roles"]["role:primary"] is False
    bw["standing_roles"]["role:allocator"] = False
    assert providers.background_work()["standing_roles"]["role:allocator"] is True


def test_policy_values_live_only_in_the_data_file():
    """No script keeps a second copy: the makers added by this migration appear only in the data."""
    for name in ("oc_allocator.py", "usage_db_prices.py"):
        text = (HERE / name).read_text(encoding="utf-8")
        assert [word for word in ("mimo", "minimax", "stepfun", "hunyuan", "16.3", "no_chinese") if word in text] == []


@pytest.mark.parametrize("mutation,where", [
    (lambda data: data.pop("families"), "families"),
    (lambda data: data.pop("models"), "models"),
    (lambda data: data.pop("background_work"), "background_work"),
    (lambda data: data["models"].update({"bare-no-slash": {"family": "claude"}}), "models.bare-no-slash"),
    (lambda data: data["models"].update({"openai/gpt-6.1-sol#high": {"family": "gpt"}}), "models.openai/gpt-6.1-sol#high"),
    (lambda data: data["models"].update({"openai/gpt-6.1-sol": {"family": "nonesuch"}}), "models.openai/gpt-6.1-sol.family"),
    (lambda data: data["models"]["openai/gpt-6.1-sol"].update(window=0), "models.openai/gpt-6.1-sol.window"),
    (lambda data: data["models"]["openai/gpt-6.1-sol"].update(window=True), "models.openai/gpt-6.1-sol.window"),
    (lambda data: data["models"]["openai/gpt-6.1-sol"].update(window=872000.5), "models.openai/gpt-6.1-sol.window"),
    (lambda data: data["models"]["openai/gpt-6.1-sol"].update(window="872000"), "models.openai/gpt-6.1-sol.window"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model=""), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model="   "), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model=" deepseek-v4.1-flash"), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model=123), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model=True), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["models"]["opencode-go/deepseek-v4.1-flash"].update(pool_model=None), "models.opencode-go/deepseek-v4.1-flash.pool_model"),
    (lambda data: data["background_work"].pop("launchers"), "background_work"),
    (lambda data: data["background_work"]["standing_roles"].update({"inbox": True}), "background_work.standing_roles"),
    (lambda data: data["background_work"]["standing_roles"].pop("role:desk"), "background_work.standing_roles"),
    (lambda data: data["background_work"]["rows"].update({"MGR_TOOL.finder": "yes"}), "background_work.rows.MGR_TOOL.finder"),
    (lambda data: data.update(schema="allocator-providers/99"), "schema"),
    (lambda data: data["families"][0].update(keys=[]), "families[0].keys"),
    (lambda data: data["rules"].update(no_chinese=["nonesuch"]), "rules.no_chinese"),
    (lambda data: data["peak_clocks"]["zai"].update(tz="Mars/Olympus"), "peak_clocks.zai.tz"),
    (lambda data: data["providers"]["kimi"]["capabilities"].update(start_gate="invalid"), "providers.kimi.capabilities.start_gate"),
    (lambda data: data["providers"]["kimi"]["capabilities"].update(concurrency_limit=None), "providers.kimi.capabilities.concurrency_limit"),
])
def test_a_malformed_file_fails_loudly_and_names_the_field(tmp_path, mutation, where):
    data = json.loads(DATA.read_text(encoding="utf-8"))
    mutation(data)
    path = tmp_path / "allocator-providers.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(providers.ProviderDataError) as caught:
        providers.load_provider_data(path)
    assert str(path) in str(caught.value) and where in str(caught.value)


def test_a_missing_or_unreadable_file_fails_loudly(tmp_path):
    with pytest.raises(providers.ProviderDataError, match="no provider data file"):
        providers.load_provider_data(tmp_path / "absent.json")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(providers.ProviderDataError, match="not JSON"):
        providers.load_provider_data(bad)


def test_peak_days_come_from_the_same_data_row(monkeypatch):
    monkeypatch.setitem(prices.PEAK_CLOCKS["opencode-go"], "days", [5])
    assert prices.is_go_peak(MON_0730) is False
    assert prices.peak_clock("opencode-go", MON_0730)["now"] is False


def test_unified_refusal_table_covers_every_provider_kind_and_xai_spending_limit():
    xai_body = (
        '{"error":{"message":"gRPC error: You have run out of credits or need a Grok subscription.",'
        '"type":"api_error","code":"personal-team-blocked:spending-limit"}}'
    )
    assert providers.extract_provider_code(xai_body, provider="xai") == "personal-team-blocked:spending-limit"
    assert providers.is_refusal_error("provider.internal", None, xai_body, provider="xai") is True
    assert providers.classify_refusal("xai", None, "personal-team-blocked:spending-limit", xai_body) == "window_used_up"
    assert providers.classify_refusal("xai", 429, None, "spending limit reached") == "window_used_up"
    # Provider codes win across proxy and refusal log; every refusal table provider is exercised.
    assert providers.proxy_refusal_kind("zai", 429, '{"error":{"code":"1313","message":"x"}}') == "fair_use"
    assert providers.proxy_refusal_kind("kimi", 429, '{"error":{"type":"exceeded_current_quota_error"}}') == "account_limit"
    assert providers.proxy_refusal_kind("go", 400, '[prefill_cap_refused] busy') == "capacity"
    assert providers.proxy_refusal_kind("ollama", 429, '{"error":"monthly usage limit"}') == "account_limit"
    assert providers.proxy_refusal_kind("cmdcode", 403, '{"error":{"code":"upgrade_required"}}') == "account_limit"
    assert providers.proxy_refusal_kind("opendesign", 400, '{"code":"tier_limit_exceeded"}') == "capacity"
    assert providers.classify_refusal("anthropic", 529, "overloaded_error", "") == "capacity"
    assert providers.is_auth_error_code("openai", "invalid_grant") is True
    assert providers.is_auth_error_code("openai", "server_is_overloaded") is False
    assert providers.body_retry_after_seconds("retry shortly (after 12 s)", route="go") == 12.0
    assert providers.error_code_of({"type": "provider.internal", "response": {"body": xai_body}}, provider="xai") == (
        "personal-team-blocked:spending-limit"
    )
    assert providers.login_failure_category({
        "type": "provider.auth", "status": 400,
        "response": {"body": '{"error":{"code":"invalid_grant"}}'},
    }) == "grant_rejected"


def test_unified_model_window_and_subscription_readers():
    assert providers.model_entry("anthropic/claude-opus-5-5") == {"family": "claude", "window": 1000000}
    assert providers.model_entry("<synthetic>") is None
    assert not hasattr(providers, "model_family_known")
    assert not hasattr(providers, "model_family")
    assert not hasattr(providers, "agent_model")
    assert not hasattr(providers, "agent_model_family")
    assert not hasattr(providers, "ignition_family")
    assert providers.model_service_tier("gpt-6.1-sol-fast") == "priority"
    assert providers.model_service_tier("gpt-6.1-sol", service_tier="priority") == "priority"
    assert providers.model_twin({"providerID": "openai", "id": "gpt-6.2-astra", "variant": "max"}) == {
        "providerID": "openai", "id": "gpt-6-astra", "variant": "max",
    }
    assert providers.normalize_window_identity("claude", {"kind": "weekly_scoped", "model": "Fable"})["id"] == "weekly:fable"
    assert providers.normalize_window_identity("chatgpt", {"seconds": 18000, "scope": "model", "model": "Codex"})["id"] == "5h:codex"
    assert providers.window_period_hours({"window_seconds": 18000}) == 5.0
    assert providers.window_period_hours("weekly") == 168.0
    assert providers.window_period_hours("five-things") is None
    assert providers.is_model_scoped_window({"window": "weekly:fable"}) is True
    assert providers.is_model_scoped_window({"window": "weekly"}) is False
    assert providers.is_opus_scoped_window({"kind": "weekly_scoped", "model": "Opus", "label": "Model A"}) is True
    assert providers.is_opus_scoped_window({"kind": "weekly_all", "label": "opus"}) is False
    # Claude subscription reader rejects substring traps.
    assert providers.is_claude_max_plan("Max_20x") is True
    assert providers.is_claude_max_plan("Claude Ultra") is True
    assert providers.is_claude_max_plan("maximum_trial") is False
    assert providers.is_claude_api_key_auth({"authMethod": "api_key"}) is True
    assert providers.is_claude_api_key_auth({"authMethod": "my_api_hotkey"}) is False


def test_resolve_catalog_cost_exact_id_only_fast_variant_unpriced():
    """resolve_catalog_cost never strips -fast to price against the base model; only exact model_id matches."""
    catalog = {
        "openai": {
            "models": {
                "gpt-6.1-sol": {"cost": {"input": 2.0, "output": 8.0}},
            }
        }
    }
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol", catalog) == (
        {"input": 2.0, "output": 8.0},
        None,
    )
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-fast", catalog) == ({}, None)
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-20260901", catalog) == ({}, None)

    # An explicit -fast entry in the catalog IS matched by exact id (proxy_note is None).
    catalog_with_fast = {
        "openai": {
            "models": {
                "gpt-6.1-sol": {"cost": {"input": 2.0, "output": 8.0}},
                "gpt-6.1-sol-fast": {"cost": {"input": 4.0, "output": 16.0}},
            }
        }
    }
    assert providers.resolve_catalog_cost("openai", "gpt-6.1-sol-fast", catalog_with_fast) == (
        {"input": 4.0, "output": 16.0},
        None,
    )


def test_pool_start_gate_exact_lookup_no_default(tmp_path):
    """pool_start_gate returns declared concurrency_limit by exact subscription_family, None when ungated, and raises ProviderDataError on bad tables."""
    assert providers.pool_start_gate("kimi") == 4
    assert providers.pool_start_gate("go") is None
    assert providers.pool_start_gate("claude") is None
    assert providers.pool_start_gate("unknown-pool") is None
    # No provider/call-id aliasing: only exact subscription_family matches.
    assert providers.pool_start_gate("kimi-code-plan-global") is None

    # Unreadable table refuses by ProviderDataError, never returning a default.
    with pytest.raises(providers.ProviderDataError):
        providers.pool_start_gate("kimi", path=tmp_path / "missing.json")
    with pytest.raises(providers.ProviderDataError):
        providers.pool_start_gate("kimi", path=tmp_path)

    # Non-positive or missing concurrency_limit on a start_gate='unclosed_sessions' entry refuses by ProviderDataError.
    for bad_limit in (None, 0, -1, True):
        broken = json.loads(DATA.read_text(encoding="utf-8"))
        broken["providers"]["kimi"]["capabilities"]["concurrency_limit"] = bad_limit
        p = tmp_path / f"bad_limit_{bad_limit}.json"
        p.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(providers.ProviderDataError):
            providers.pool_start_gate("kimi", path=p)

    # Entry without start_gate returns None even if concurrency_limit is present.
    ungated = json.loads(DATA.read_text(encoding="utf-8"))
    ungated["providers"]["kimi"]["capabilities"].pop("start_gate", None)
    p_ungated = tmp_path / "ungated.json"
    p_ungated.write_text(json.dumps(ungated), encoding="utf-8")
    assert providers.pool_start_gate("kimi", path=p_ungated) is None


@pytest.mark.parametrize("window,expected", [
    ("weekly", False),
    ({"window": "weekly", "window_scope": "model", "window_kind": "weekly"}, False),
    ({"id": "5h", "scope": "model", "model": "deepseek-v4.1-flash"}, False),
    ({"window": "window-7200", "window_scope": "model", "window_kind": "period"}, False),
    ({"window": "weekly:fable", "window_scope": "model"}, True),
    ({"id": "5h:codex", "scope": "model"}, True),
    ({"id": "weekly", "kind": "weekly_scoped", "model": "Fable"}, True),
    ({"id": "period", "scope": "model", "model": "Codex"}, True),
    ({"scope": "model", "model": "Fable"}, True),
])
def test_primary_window_identity_is_not_supplemental_model_coverage(window, expected):
    assert providers.is_model_scoped_window(window) is expected


def test_extract_structured_refusal_code_accepts_json_error_code_and_type_in_provider_codes():
    """Design §3.10.2: accepts strict parsed JSON error.code/error.type/code/type declared for call_provider."""
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"GoUsageLimitError","message":"limit"}}',
            call_provider="opencode-go",
        )
        == "GoUsageLimitError"
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"creditlimitexceeded"}}',
            call_provider="opencode-go",
        )
        == "GoUsageLimitError"
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"type":"exceeded_current_quota_error"}}',
            call_provider="kimi-code-plan-global",
        )
        == "exceeded_current_quota_error"
    )
    # Declared alias resolves strictly to its owning provider spec.
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"type":"exceeded_current_quota_error"}}',
            call_provider="moonshotai",
        )
        == "exceeded_current_quota_error"
    )
    # Top-level integer code and top-level type in provider codes.
    assert (
        providers.extract_structured_refusal_code(
            '{"code":1313,"message":"fair use"}',
            call_provider="zai-coding-plan",
        )
        == "1313"
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"type":"tier_limit_exceeded"}',
            call_provider="opendesign",
        )
        == "tier_limit_exceeded"
    )
    # Boolean values in JSON code/type are ignored.
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":true,"type":false}}',
            call_provider="opencode-go",
        )
        is None
    )


def test_extract_structured_refusal_code_accepts_leading_declared_bracket_code_only():
    """Design §3.10.2: leading [<token>] admitted only when declared in BOTH bracket_codes and codes for call_provider."""
    assert (
        providers.extract_structured_refusal_code(
            "[prefill_cap_refused] cluster busy",
            call_provider="opencode-go",
        )
        == "prefill_cap_refused"
    )
    assert (
        providers.extract_structured_refusal_code(
            "   [TTFT_ADMISSION_REFUSED] retry shortly",
            call_provider="opencode-go",
        )
        == "ttft_admission_refused"
    )
    # Mid-prose bracket token is rejected (must be leading).
    assert (
        providers.extract_structured_refusal_code(
            "Upstream refused: [prefill_cap_refused] cluster busy",
            call_provider="opencode-go",
        )
        is None
    )
    # Code present in codes but NOT in bracket_codes is rejected as a bracket token.
    assert (
        providers.extract_structured_refusal_code(
            "[cell_at_capacity] busy",
            call_provider="opencode-go",
        )
        is None
    )
    # Bracket token declared on opencode-go is NOT accepted for another call_provider.
    assert (
        providers.extract_structured_refusal_code(
            "[prefill_cap_refused] cluster busy",
            call_provider="commandcode",
        )
        is None
    )
    assert (
        providers.extract_structured_refusal_code(
            "[prefill_cap_refused] cluster busy",
            call_provider="ollama-cloud",
        )
        is None
    )


def test_extract_structured_refusal_code_rejects_prose_substrings_like_usage_limit_and_at_capacity():
    """Design §3.10.2: never matches spec['text'] prose substrings."""
    for body in (
        "usage limit reached for this account",
        "cluster is at capacity right now",
        '{"error":{"message":"You hit your usage limit; cluster at capacity"}}',
        '{"error":{"message":"GoUsageLimitError in prose only"}}',
        '{"error":{"message":"[prefill_cap_refused] embedded inside JSON message"}}',
    ):
        assert (
            providers.extract_structured_refusal_code(body, call_provider="opencode-go")
            is None
        ), body
    assert (
        providers.extract_structured_refusal_code(
            '{"error":"monthly usage limit"}',
            call_provider="ollama-cloud",
        )
        is None
    )


def test_extract_structured_refusal_code_rejects_non_json_raw_regex_and_other_provider_codes():
    """Design §3.10.2: rejects raw-text code/type regex traps and codes owned by another provider."""
    # Non-JSON raw text carrying "code": "..." must NOT be extracted by regex.
    assert (
        providers.extract_structured_refusal_code(
            'upstream failure: "code": "GoUsageLimitError", "type": "BudgetLimitError"',
            call_provider="opencode-go",
        )
        is None
    )
    assert (
        providers.extract_structured_refusal_code(
            'truncated {"error":{"code":"1313"',
            call_provider="zai-coding-plan",
        )
        is None
    )
    # Another provider's structured code is rejected on this call_provider.
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"upgrade_required"}}',
            call_provider="opencode-go",
        )
        is None
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"GoUsageLimitError"}}',
            call_provider="commandcode",
        )
        is None
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"GoUsageLimitError"}}',
            call_provider=None,
        )
        is None
    )
    assert (
        providers.extract_structured_refusal_code(
            '{"error":{"code":"GoUsageLimitError"}}',
            call_provider="unknown-provider",
        )
        is None
    )


def test_extract_structured_refusal_code_rejects_malformed_400_payload():
    """Design §3.10.2: malformed JSON, non-dict JSON, schema errors, and empty bodies return None."""
    for body in (
        None,
        "",
        "   ",
        "{malformed json",
        '["GoUsageLimitError"]',
        '"GoUsageLimitError"',
        "400 Bad Request: invalid schema for parameter messages",
        '{"error":{"code":"invalid_request_error","message":"context length exceeded"}}',
        '{"error":"GoUsageLimitError"}',
        "[] empty bracket",
        "[unterminated_bracket",
    ):
        assert (
            providers.extract_structured_refusal_code(body, call_provider="opencode-go")
            is None
        ), repr(body)


def test_pool_for_model_and_is_openrouter_cash_model():
    """Exact OpenCode provider->pool lookup (stripping #variant) with zero substring heuristics."""
    assert providers.pool_for_model("kimi-code-plan-global/k3.1-pro") == "kimi"
    assert providers.pool_for_model("kimi-code-plan-global/k3.1-pro#high") == "kimi"
    assert providers.pool_for_model("openrouter/moonshotai/kimi-k3") == "openrouter"
    assert providers.pool_for_model("openrouter/anthropic/claude-opus-5.5#xhigh") == "openrouter"
    assert providers.pool_for_model("opencode-go/deepseek-v4.1-flash") == "go"
    assert providers.pool_for_model("ollama-cloud/deepseek-v4.1-flash") == "ollama"
    assert providers.pool_for_model("commandcode/deepseek/deepseek-v4.1-flash") == "cmdcode"
    assert providers.pool_for_model("opendesign/deepseek-v4.1-flash") == "opendesign"
    assert providers.pool_for_model("openai/gpt-6.1-sol") == "chatgpt"
    assert providers.pool_for_model("zai-coding-plan/glm-5.3-flash") == "glm"
    assert providers.pool_for_model("xai/grok-4.7") == "grok"
    assert providers.pool_for_model("google/gemini-3.8-flash") is None
    assert providers.pool_for_model("bare-model-no-slash") is None
    assert providers.pool_for_model("openrouter/") is None
    assert providers.pool_for_model("") is None
    assert providers.pool_for_model(None) is None
    # Zero substring heuristics: provider containing "openrouter" as substring is NOT openrouter.
    assert providers.pool_for_model("my-openrouter-proxy/foo") is None

    assert providers.is_openrouter_cash_model("openrouter/moonshotai/kimi-k3") is True
    assert providers.is_openrouter_cash_model("openrouter/anthropic/claude-opus-5.5#max") is True
    assert providers.is_openrouter_cash_model("kimi-code-plan-global/k3.1-pro") is False
    assert providers.is_openrouter_cash_model("my-openrouter-proxy/foo") is False
    assert providers.is_openrouter_cash_model(None) is False


def test_validate_rejects_undeclared_or_malformed_bracket_codes(tmp_path):
    """_validate requires bracket_codes to be non-empty strings each declared case-insensitively in codes."""
    for bad_bc, expected_where in (
        ("prefill_cap_refused", "refusals.providers.opencode-go.bracket_codes"),
        ([""], "refusals.providers.opencode-go.bracket_codes"),
        ([123], "refusals.providers.opencode-go.bracket_codes"),
        (["undeclared_bracket_token"], "refusals.providers.opencode-go.bracket_codes[0]"),
    ):
        broken = json.loads(DATA.read_text(encoding="utf-8"))
        broken["refusals"]["providers"]["opencode-go"]["bracket_codes"] = bad_bc
        p = tmp_path / f"bad_bc_{abs(hash(str(bad_bc)))}.json"
        p.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(providers.ProviderDataError) as caught:
            providers.load_provider_data(p)
        assert expected_where in str(caught.value)


def test_provider_capabilities_reconciled_single_truth():
    """WO-2: config/allocator-providers.json holds zero read-time renewals, zero Neon selected_at/record, zero deleted ledger settings."""
    data = providers.load_provider_data()
    for meter_id, row in data["providers"].items():
        renew = row["capabilities"]["renew"]
        assert renew not in ("automatic", "background"), f"{meter_id} still has read-time renew={renew!r}"
        expected_renew = "explicit" if meter_id == "grok" else "none"
        assert renew == expected_renew, f"{meter_id}: expected renew={expected_renew!r}, got {renew!r}"

    neon = data["providers"]["neon"]
    assert neon["settings_keys"] == []
    assert neon["capabilities"]["switch_modes"] == ["manual"]

    ledger = data["providers"]["ledger"]
    assert ledger["settings_keys"] == ["providers"]
    for deleted_key in ("concurrency", "limits", "windows"):
        assert deleted_key not in ledger["settings_keys"]
