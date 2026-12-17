"""Immutable acceptance tests for Tail Packet 1 PB-P1 (AT-PB01, AT-PB02).

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 (Provider & Billing Family: H06-H10).
- AT-PB01: Single-edit propagation witness for one synthetic provider ("synth-pool")
  across allocator_providers, transport_routes, parse_account_filter, oc_running_accounts,
  and proxy route matching (PB-P4).
- AT-PB02: allocator-providers/2 v2 _REQUIRED shape guard (A2), fail-closed validation,
  oc_subscriptions.ADAPTERS 1:1 parity, config/subscriptions.schema.json parity, exact live
  RETRY_DEFAULTS in transport_routes.retry_defaults_dict(), and proxy_wire_contract/1.
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

AP_PATH = REPO / "config" / "allocator-providers.json"
TR_PATH = REPO / "config" / "transport_routes.json"
PWC_PATH = REPO / "config" / "proxy_wire_contract.json"
SUBS_SCHEMA_PATH = REPO / "config" / "subscriptions.schema.json"

REQUIRED_V1_KEYS = (
    "schema",
    "rules",
    "families",
    "models",
    "background_work",
    "family_display",
    "model_variants",
    "model_twins",
    "claude_subscription",
    "peak_clocks",
    "go_peak_models",
    "refusals",
)

EXPECTED_MAKER_FAMILIES = [
    "claude",
    "gpt",
    "deepseek",
    "glm",
    "kimi",
    "qwen",
    "grok",
    "gemini",
    "mimo",
    "minimax",
    "stepfun",
    "hunyuan",
]

EXPECTED_SUBSCRIPTION_FAMILIES = {
    "claude",
    "chatgpt",
    "grok",
    "kimi",
    "glm",
    "go",
    "ollama",
    "cmdcode",
    "opendesign",
    "openrouter",
    "neon",
}

EXPECTED_PROVIDERS_TABLE = {
    "claude": ("anthropic", "claude", "multi_login", "anthropic"),
    "chatgpt": ("openai", "chatgpt", "multi_login", "openai"),
    "grok": ("xai", "grok", "single_or_cred", "xai"),
    "kimi": ("kimi-code-plan-global", "kimi", "single_account", "kimi"),
    "zai": ("zai-coding-plan", "glm", "single_account", "zai"),
    "opencode-go": ("opencode-go", "go", "single_or_cred", "go"),
    "ollama": ("ollama-cloud", "ollama", "single_account", "ollama"),
    "commandcode": ("commandcode", "cmdcode", "single_account", "cmdcode"),
    "opendesign": ("opendesign", "opendesign", "single_account", "opendesign"),
    "openrouter": ("openrouter", "openrouter", "credential_key", "openrouter"),
    "neon": ("antigravity", "neon", "multi_login", None),
    "ledger": (None, None, "ledger_estimate", None),
}

EXPECTED_LIVE_RETRY_DEFAULTS = {
    "enabled": True,
    "max_retries": 10,
    "initial_s": 5.0,
    "factor": 2.0,
    "max_wait_s": 300.0,
    "max_retry_after_s": 900.0,
    "statuses": [408, 429, 502, 503, 504, 529],
    "route_max_retries": {
        "kimi": 5,
        "zai": 5,
        "go": 6,
        "ollama": 6,
        "cmdcode": 6,
        "opendesign": 6,
    },
    "route_retry_budget_s": {
        "go": 150.0,
        "ollama": 150.0,
        "cmdcode": 150.0,
        "opendesign": 150.0,
    },
}


def _make_synthetic_configs(tmp_path: Path) -> tuple[Path, Path]:
    """Build temp allocator-providers.json + transport_routes.json adding one synthetic provider."""
    assert AP_PATH.is_file(), f"missing {AP_PATH}"
    assert TR_PATH.is_file(), f"missing {TR_PATH}"
    ap_data = json.loads(AP_PATH.read_text(encoding="utf-8"))
    tr_data = json.loads(TR_PATH.read_text(encoding="utf-8"))

    assert ap_data.get("schema") == "allocator-providers/2", (
        f"expected allocator-providers/2 before synthetic edit, got {ap_data.get('schema')!r}"
    )
    assert tr_data.get("schema") == "transport-routes/1", (
        f"expected transport-routes/1 before synthetic edit, got {tr_data.get('schema')!r}"
    )

    ap_mod = copy.deepcopy(ap_data)
    ap_mod["subscription_families"]["synth"] = {
        "display_name": "Synth Pool",
        "short_name": "Synth",
        "display_order": 99,
        "primary_window": "monthly",
        "peak_band_bump": False,
        "deepseek_pool": True,
        "aliases": ["synth pool"],
        "rate_meter": None,
    }
    template_provider = copy.deepcopy(ap_mod["providers"]["opencode-go"])
    template_provider.update(
        {
            "call_provider": "synth-pool",
            "subscription_family": "synth",
            "account_mode": "single_or_cred",
            "transport_route": "synth",
            "source_label": "synthetic/v1/usage",
        }
    )
    if isinstance(template_provider.get("capabilities"), dict):
        template_provider["capabilities"]["model_families"] = ["synth-pool/"]
    ap_mod["providers"]["synth-pool"] = template_provider

    tr_mod = copy.deepcopy(tr_data)
    tr_mod["routes"].append(
        {
            "route_id": "synth",
            "provider_id": "synth-pool",
            "upstream_base": "https://api.synth.invalid",
            "direct_on_purpose": False,
            "direct_reason": None,
            "max_retries": 6,
            "retry_budget_s": 150.0,
            "proxy_refusal_mode": "all_errors",
        }
    )

    ap_out = tmp_path / "allocator-providers.json"
    tr_out = tmp_path / "transport_routes.json"
    ap_out.write_text(json.dumps(ap_mod, indent=2), encoding="utf-8")
    tr_out.write_text(json.dumps(tr_mod, indent=2), encoding="utf-8")
    return ap_out, tr_out


def test_at_pb01_single_edit_python_registries_and_running_accounts(tmp_path, monkeypatch):
    """AT-PB01 (PB-P1 half): ONE synthetic provider added in temp JSON propagates through
    allocator_providers, transport_routes, parse_account_filter, and oc_running_accounts
    with zero Python code edits."""
    import allocator_providers as ap
    import oc_running_accounts as run_acc
    import transport_routes as tr

    ap_out, tr_out = _make_synthetic_configs(tmp_path)

    try:
        assert "synth-pool" in ap.subscription_providers(path=ap_out)
        spec = ap.provider_spec("synth-pool", path=ap_out)
        assert spec["call_provider"] == "synth-pool"
        assert spec["subscription_family"] == "synth"
        assert "synth" in ap.deepseek_pools(path=ap_out)
        assert ap.meter_families(path=ap_out)["synth-pool"] == "synth"
        assert ap.call_families(path=ap_out)["synth-pool"] == "synth"
        assert ap.parse_account_filter("synth-pool:main", path=ap_out) == [
            ("billing_provider", "synth-pool"),
            ("billing_account_label", "main"),
        ]

        # transport_routes picks up the synthetic route with zero Python edits.
        monkeypatch.setattr(tr, "DATA_PATH", tr_out)
        tr.load_routes.cache_clear()
        assert tr.route_for_path("/synth/v1/chat/completions") == (
            "synth",
            "https://api.synth.invalid",
            "/v1/chat/completions",
        )
        assert tr.route_providers()["synth"] == "synth-pool"

        # oc_running_accounts resolves the synthetic provider with zero Python edits.
        monkeypatch.setattr(ap, "DATA_PATH", ap_out)
        ap.load_provider_data.cache_clear()
        pool, follows_active = run_acc.session_pool(
            {"id": "ses_synth001", "model": "synth-pool/deepseek-v4.1-flash"},
            plan_labels={"synth-pool": "main"},
        )
        assert pool is not None and ("synth" in pool), (
            f"expected synthetic pool to resolve via allocator_providers, got {(pool, follows_active)!r}"
        )
        assert follows_active is False
    finally:
        ap.load_provider_data.cache_clear()
        tr.load_routes.cache_clear()


def test_at_pb01_single_edit_proxy_route_propagation(tmp_path):
    """AT-PB01 (PB-P4 seam): synthetic route in transport_routes.json propagates through
    proxy/oc_payload_proxy.py route() with zero Python edits (green once PB-P4 joins)."""
    ap_out, tr_out = _make_synthetic_configs(tmp_path)
    assert PWC_PATH.is_file(), f"missing {PWC_PATH}"

    staged = tmp_path / "repo"
    (staged / "config").mkdir(parents=True)
    shutil.copy2(ap_out, staged / "config" / "allocator-providers.json")
    shutil.copy2(tr_out, staged / "config" / "transport_routes.json")
    shutil.copy2(PWC_PATH, staged / "config" / "proxy_wire_contract.json")
    for cfg_name in ("session_metadata.schema.json",):
        src_cfg = REPO / "config" / cfg_name
        if src_cfg.is_file():
            shutil.copy2(src_cfg, staged / "config" / cfg_name)
    os.symlink(REPO / "scripts", staged / "scripts")
    shutil.copytree(REPO / "proxy", staged / "proxy", ignore=shutil.ignore_patterns("__pycache__"))

    probe = (
        "import importlib.util, json, sys\n"
        "from pathlib import Path\n"
        "staged = Path(sys.argv[1])\n"
        "sys.path.insert(0, str(staged / 'scripts'))\n"
        "sys.path.insert(0, str(staged / 'proxy'))\n"
        "import transport_routes as tr\n"
        "tr.DATA_PATH = staged / 'config' / 'transport_routes.json'\n"
        "tr.load_routes.cache_clear()\n"
        "import allocator_providers as ap\n"
        "ap.DATA_PATH = staged / 'config' / 'allocator-providers.json'\n"
        "ap.load_provider_data.cache_clear()\n"
        "spec = importlib.util.spec_from_file_location('oc_payload_proxy', staged / 'proxy' / 'oc_payload_proxy.py')\n"
        "proxy = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(proxy)\n"
        "print(json.dumps(list(proxy.route('/synth/v1/chat/completions'))))\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", probe, str(staged)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"proxy probe failed: {proc.stderr}\n{proc.stdout}"
    assert json.loads(proc.stdout.strip()) == ["synth", "https://api.synth.invalid", "/v1/chat/completions"]


def test_at_pb02_v2_required_keys_shape_guard_and_fail_closed(tmp_path):
    """AT-PB02 (A2): all 13 _REQUIRED v1 keys intact, 12-row maker families list intact,
    no rules.cash_routes, additive v2 subscription_families/providers/account_display_order,
    and fail-closed ProviderDataError / InvalidTransportRoutesConfig."""
    import allocator_providers as ap
    import transport_routes as tr

    ap.load_provider_data.cache_clear()
    tr.load_routes.cache_clear()

    data = ap.load_provider_data()
    assert data["schema"] == "allocator-providers/2"

    # All 13 live _REQUIRED keys present.
    for key in REQUIRED_V1_KEYS:
        assert key in data, f"missing required v1 key {key!r}"

    # families stays the 12-row list of {family, keys} maker objects (never replaced with subscription families).
    assert isinstance(data["families"], list) and len(data["families"]) >= 12
    for row in data["families"]:
        assert isinstance(row, dict) and isinstance(row.get("family"), str) and row["family"]
        assert isinstance(row.get("keys"), list) and row["keys"]
    assert [row["family"] for row in data["families"]] == EXPECTED_MAKER_FAMILIES

    # family_display preserves existing maker display keys.
    for fam in ("deepseek", "gemini", "claude", "grok", "kimi", "glm", "gpt"):
        assert isinstance(data["family_display"].get(fam), str) and data["family_display"][fam]

    # rules.no_chinese intact; rules.cash_routes must NOT appear in allocator-providers.json.
    assert data["rules"]["no_chinese"] == [
        "deepseek",
        "glm",
        "kimi",
        "qwen",
        "mimo",
        "minimax",
        "stepfun",
        "hunyuan",
    ]
    assert "cash_routes" not in data["rules"], "rules.cash_routes must not be added to allocator-providers.json"

    # refusals.route_providers retired onto transport_routes.json.
    assert "route_providers" not in data["refusals"], (
        "refusals.route_providers must retire onto config/transport_routes.json"
    )
    assert ap.route_providers() == tr.route_providers()

    # Additive v2 structures: subscription_families, account_display_order, providers.
    assert set(data["subscription_families"]) == EXPECTED_SUBSCRIPTION_FAMILIES
    assert data["account_display_order"] == ["personal", "work", "third", "main", "default"]
    assert set(data["providers"]) == set(EXPECTED_PROVIDERS_TABLE)
    for meter_id, (call_prov, sub_fam, mode, route_id) in EXPECTED_PROVIDERS_TABLE.items():
        row = data["providers"][meter_id]
        assert row["call_provider"] == call_prov, meter_id
        assert row["subscription_family"] == sub_fam, meter_id
        assert row["account_mode"] == mode, meter_id
        assert "billing_identity" not in row, meter_id
        assert "default_account" not in row, meter_id
        assert "refusal_default_account" not in row, meter_id
        assert row["transport_route"] == route_id, meter_id

    # Public typed API checks.
    assert set(ap.subscription_providers()) == set(EXPECTED_PROVIDERS_TABLE)
    assert not hasattr(ap, "billed_providers")
    assert not hasattr(ap, "single_account_map")
    assert not hasattr(ap, "defaults")
    assert not hasattr(ap, "conversion")
    assert not hasattr(ap, "window_conversion_spec")
    assert ap.peak_families() == frozenset({"glm", "go"})
    assert ap.deepseek_pools() == frozenset({"go", "ollama", "cmdcode", "opendesign"})
    assert ap.account_display_order() == ("personal", "work", "third", "main", "default")
    assert ap.primary_windows() == {
        "claude": "weekly",
        "chatgpt": "weekly",
        "grok": "weekly",
        "kimi": "monthly",
        "glm": "weekly",
        "ollama": "monthly",
        "go": "monthly",
        "cmdcode": "monthly",
        "opendesign": "weekly",
        "neon": "5h",
    }
    desc = ap.descriptor_dict()
    json.dumps(desc)
    assert set(desc["subscription_families"]) == EXPECTED_SUBSCRIPTION_FAMILIES
    assert set(desc["providers"]) == set(EXPECTED_PROVIDERS_TABLE)
    assert list(desc["account_display_order"]) == ["personal", "work", "third", "main", "default"]

    # normalize_billing_account preserves bare labels and credential ids.
    bp, lbl, kind = ap.normalize_billing_account("opencode-go", "go")
    assert bp == "opencode-go" and lbl == "go"
    bp, lbl, kind = ap.normalize_billing_account("opencode-go", "cred_abc123")
    assert bp == "opencode-go" and lbl == "cred_abc123" and kind == "credential_key"
    bp, lbl, kind = ap.normalize_billing_account("opencode-go", "opencode-go:go")
    assert bp == "opencode-go" and lbl == "go"
    bp, lbl, kind = ap.normalize_billing_account("opencode-go", None)
    assert bp == "opencode-go" and lbl is None and kind == "not_recorded"
    bp, lbl, kind = ap.normalize_billing_account("zai-coding-plan", None)
    assert bp == "zai-coding-plan" and lbl is None and kind == "not_recorded"

    # Fail-closed: deleting ANY of the 13 _REQUIRED keys raises ProviderDataError.
    for key in REQUIRED_V1_KEYS:
        broken = copy.deepcopy(data)
        broken.pop(key)
        p = tmp_path / f"missing_{key}.json"
        p.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(ap.ProviderDataError):
            ap.load_provider_data(p)

    # Fail-closed: families not a non-empty list of {family, keys} raises ProviderDataError.
    for bad_families in ([], {}, {"claude": ["claude"]}, [{"family": "claude"}]):
        broken = copy.deepcopy(data)
        broken["families"] = bad_families
        p = tmp_path / f"bad_families_{abs(hash(json.dumps(bad_families)))}.json"
        p.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(ap.ProviderDataError):
            ap.load_provider_data(p)

    # Fail-closed: corrupt JSON in allocator-providers.json raises ProviderDataError.
    bad_json = tmp_path / "corrupt_ap.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    with pytest.raises(ap.ProviderDataError):
        ap.load_provider_data(bad_json)

    # Fail-closed transport_routes.json checks: corrupt JSON, duplicate route_id, unknown provider_id.
    bad_tr = tmp_path / "corrupt_tr.json"
    bad_tr.write_text("{not-json", encoding="utf-8")
    with pytest.raises(tr.InvalidTransportRoutesConfig):
        tr.load_routes(bad_tr)

    tr_data = json.loads(TR_PATH.read_text(encoding="utf-8"))
    dup_tr = copy.deepcopy(tr_data)
    dup_tr["routes"].append(copy.deepcopy(dup_tr["routes"][0]))
    dup_path = tmp_path / "dup_tr.json"
    dup_path.write_text(json.dumps(dup_tr), encoding="utf-8")
    with pytest.raises(tr.InvalidTransportRoutesConfig):
        tr.load_routes(dup_path)

    unk_tr = copy.deepcopy(tr_data)
    unk_tr["routes"].append(
        {
            "route_id": "ghost",
            "provider_id": "nonexistent-provider-xyz",
            "upstream_base": "https://ghost.invalid",
            "direct_on_purpose": False,
            "direct_reason": None,
            "max_retries": None,
            "retry_budget_s": None,
            "proxy_refusal_mode": None,
        }
    )
    unk_path = tmp_path / "unk_tr.json"
    unk_path.write_text(json.dumps(unk_tr), encoding="utf-8")
    with pytest.raises(tr.InvalidTransportRoutesConfig):
        tr.load_routes(unk_path)


def test_at_pb02_subscriptions_adapters_schema_parity_and_live_retry_defaults():
    """AT-PB02: oc_subscriptions.ADAPTERS == subscription_providers(), 1:1 subscriptions.schema.json
    parity, exact live RETRY_DEFAULTS, running_accounts all 11 plans."""
    import allocator_providers as ap
    import oc_running_accounts as run_acc
    import oc_subscriptions as subs
    import transport_routes as tr

    expected_subs = set(ap.subscription_providers())
    assert set(subs.ADAPTERS) == expected_subs

    # subscriptions.schema.json 1:1 parity with allocator-providers/2.
    schema = json.loads(SUBS_SCHEMA_PATH.read_text(encoding="utf-8"))
    schema_providers = set(schema["$defs"]["account"]["properties"]["provider"]["enum"])
    assert schema_providers == expected_subs

    # billing_identity boolean removed from static capabilities (Unit 6 6e, DECISION [ap:PXPIVR] Q3).
    for meter_id in expected_subs:
        caps = subs._static_capabilities(meter_id, None)
        assert "billing_identity" not in caps, f"{meter_id} must not expose billing_identity"

    # Exact live @6a25bb7b RETRY_DEFAULTS from transport_routes.retry_defaults_dict().
    assert tr.retry_defaults_dict() == EXPECTED_LIVE_RETRY_DEFAULTS

    # proxy_wire_contract.json exists at schema proxy-wire-contract/1.
    assert PWC_PATH.is_file(), f"missing {PWC_PATH}"
    pwc = json.loads(PWC_PATH.read_text(encoding="utf-8"))
    assert pwc.get("schema") == "proxy-wire-contract/1"

    # oc_running_accounts covers previously missing ollama-cloud, commandcode, opendesign too.
    labels = {
        "kimi": "main",
        "zai": "main",
        "grok": "main",
        "ollama": "main",
        "commandcode": "main",
        "opendesign": "main",
        "neon": "personal",
    }
    for call_prov in ("ollama-cloud", "commandcode", "opendesign", "kimi-code-plan-global", "zai-coding-plan", "xai", "opencode-go", "openrouter"):
        pool, follows = run_acc.session_pool(
            {"id": f"ses_{call_prov}", "model": f"{call_prov}/some-model"},
            plan_labels=labels,
        )
        assert pool is not None, f"oc_running_accounts failed to map {call_prov!r}"
        assert follows is False


def test_check_opencode_config_parity_live_and_drift_detection(tmp_path):
    """A6 Proposal 1: direct coverage of transport_routes.check_opencode_config_parity on live config and drift cases."""
    import transport_routes as tr

    tr.load_routes.cache_clear()
    live_cfg = REPO / "config" / "opencode.json"
    assert live_cfg.is_file(), f"missing {live_cfg}"
    assert tr.check_opencode_config_parity(live_cfg) == []

    # Unreadable and malformed OpenCode configs report explicit human-readable errors.
    assert any("cannot read" in e for e in tr.check_opencode_config_parity(tmp_path / "missing.json"))
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not-json", encoding="utf-8")
    assert any("not JSON" in e for e in tr.check_opencode_config_parity(bad_json))

    # Timeout drift, omitted baseURL on non-direct provider, and mismatched proxy prefix are all reported.
    cfg = json.loads(live_cfg.read_text(encoding="utf-8"))
    drifted = copy.deepcopy(cfg)
    openai_settings = drifted["providers"]["openai"]["settings"]
    openai_settings["headerTimeout"] = 1234
    openai_settings["chunkTimeout"] = 5678
    openai_settings["baseURL"] = "http://127.0.0.1:4097/wrongroute/v1"
    drifted["providers"]["zai-coding-plan"]["settings"].pop("baseURL", None)
    drift_path = tmp_path / "opencode_drifted.json"
    drift_path.write_text(json.dumps(drifted), encoding="utf-8")
    errors = tr.check_opencode_config_parity(drift_path)
    assert any("providers.openai.settings.headerTimeout" in e for e in errors), errors
    assert any("providers.openai.settings.chunkTimeout" in e for e in errors), errors
    assert any("providers.openai.settings.baseURL prefix 'wrongroute'" in e for e in errors), errors
    assert any("providers.zai-coding-plan.settings.baseURL is omitted" in e for e in errors), errors


def test_gpt62_models_preserved_in_opencode_config_and_backend_routing():
    """Surviving non-price GPT-6.2 model config and backend-routing checks (folded from deleted test_gpt62_integration)."""
    import oc_backend
    import oc_common

    models = json.loads((REPO / "config" / "opencode.json").read_text(encoding="utf-8"))["providers"]["openai"]["models"]
    assert "gpt-6.1-sol" in models and "gpt-6-astra" in models
    for mid in ("gpt-6.2-sol", "gpt-6.2-sol-fast", "gpt-6.2-astra"):
        assert models[mid]["limit"] == {"context": 872000, "input": 872000, "output": 128000}
        assert models[mid]["cost"] == []
        assert models[mid]["capabilities"]["reasoning"]["effort"] == ["low", "medium", "high", "xhigh", "max"]
    assert models["gpt-6.2-sol-fast"]["modelID"] == "gpt-6.2-sol"
    assert models["gpt-6.2-sol-fast"]["body"] == {"service_tier": "priority"}
    assert oc_common.context_profile("gpt-6.2-sol-fast")["window"] == 872000
    for agent in ("sol62-xhigh", "quick-sol62-fast-max", "astra62-max", "sol61-xhigh", "astra-max"):
        assert oc_backend.backend_for(agent, announce=False) == "opencode"
