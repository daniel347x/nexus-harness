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
    assert data["schema"] == "allocator-providers/1"
    assert data["seat_caps"] == {"kimi": 4}
    assert isinstance(data["rules"]["no_chinese"], list)
    assert data["families"] and all(set(row) == {"family", "keys"} and row["keys"] for row in data["families"])
    assert set(data["peak_clocks"]) == {"zai", "opencode-go"}
    assert data["go_peak_models"] == ["deepseek-v4.1-flash", "deepseek-v4-pro"]
    assert data["defaults"]["claude_reserve_points_a_day"] == 10
    assert data["defaults"]["openrouter_dollars_a_day"] == 20
    # the load is plain JSON, exactly as the file says (the loader adds nothing and converts nothing)
    assert data == json.loads(DATA.read_text(encoding="utf-8"))
    assert providers.load_provider_data() is providers.load_provider_data()


def test_the_allocator_reads_its_policy_from_the_file():
    data = providers.load_provider_data()
    assert al.RULES == {name: frozenset(families) for name, families in data["rules"].items()}
    assert al.FAMILY_KEYS == tuple((row["family"], tuple(row["keys"])) for row in data["families"])
    assert al.STANDING_SEAT_CAPS == data["seat_caps"]


def test_legacy_allocator_and_usage_defaults_follow_the_data_aim():
    import usage_db_quota
    data = providers.defaults()
    assert al.DEFAULT_AIM == {"low": 0.80, "target": data["landing_aim"],
                              "high": data["landing_aim"], "hard": data["hard_cap"]}
    assert al._validate_aim({}) == al.DEFAULT_AIM
    assert usage_db_quota.PACE_AIM_DEFAULT == 100 * data["landing_aim"]
    assert usage_db_quota.attach_pace.__kwdefaults__["aim"] == 100 * data["landing_aim"]
    assert usage_db_quota.pace_report.__defaults__[0] == 100 * data["landing_aim"]


def test_legacy_defaults_follow_changed_provider_data_without_an_import_cycle():
    code = f"""
import json
import sys
sys.path.insert(0, {str(HERE)!r})
import allocator_providers
data = allocator_providers.load_provider_data()
data["defaults"].update(landing_aim=0.91, hard_cap=0.99)
allocator_providers.load_provider_data = lambda: data
import oc_allocator
import usage_db_quota
assert oc_allocator._validate_aim({{}}) == {{"low": 0.80, "target": 0.91, "high": 0.91, "hard": 0.99}}
assert usage_db_quota.PACE_AIM_DEFAULT == 91.0
assert usage_db_quota.attach_pace.__kwdefaults__["aim"] == 91.0
assert usage_db_quota.pace_report.__defaults__[0] == 91.0
"""
    run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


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
    families = {row["family"] for row in providers.load_provider_data()["families"]}
    models = al._agent_models(al.Agents())
    assert models, "no agent files were read"
    unknown = {model: al.model_family(model) for model in models.values() if al.model_family(model) not in families}
    assert unknown == {}


@pytest.mark.parametrize("model,family", [
    ("k3.1-pro", "kimi"),                                    # Kimi's own route spelling, bare
    ("kimi-code-plan-global/k3.1-pro", "kimi"),
    ("openrouter/moonshotai/kimi-k3", "kimi"),
    ("mimo-v2.6-flash", "mimo"),                             # Xiaomi
    ("openrouter/minimax/minimax-m2", "minimax"),
    ("stepfun-ai-step-plan/step-3", "stepfun"),
    ("hunyuan-turbos", "hunyuan"),
    # the makers that were already here keep their spellings
    ("openrouter/anthropic/claude-opus-5.5", "claude"),
    ("openai/gpt-6.1-sol", "gpt"),
    ("opencode-go/deepseek-v4.1-flash", "deepseek"),
    ("zai-coding-plan/glm-5.3-flash", "glm"),
    ("openrouter/qwen/qwen3.8-max-0902", "qwen"),
    ("xai/grok-4.7", "grok"),
    ("google/gemini-3.8-flash", "gemini"),
])
def test_real_model_spellings_map_to_their_maker(model, family):
    assert al.model_family(model) == family


def test_no_chinese_is_complete_over_the_makers_now_in_the_table():
    """The company-facing exclusion (no Chinese model on any provider) names every Chinese maker."""
    chinese = {"deepseek", "glm", "kimi", "qwen", "mimo", "minimax", "stepfun", "hunyuan"}
    assert al.RULES["no_chinese"] == chinese
    assert al.model_family("mimo-v2.6-flash") in al.RULES["no_chinese"]
    assert al.model_family("anthropic/claude-opus-5-5") not in al.RULES["no_chinese"]


def test_defaults_and_conversions_carry_what_they_rest_on():
    assert providers.defaults() == {"claude_reserve_points_a_day": 10, "openrouter_dollars_a_day": 20,
                                    "landing_aim": 0.95, "hard_cap": 1.0}
    kimi = providers.conversion("kimi", "five_hour_to_monthly")
    assert kimi["value"] == 16.3 and kimi["basis"] == "estimate" and "[ap:Q5YBZZ]" in kimi["source"]
    fable = providers.conversion("claude", "fable_to_weekly")
    assert fable["value"] == 2 and fable["basis"] == "representation" and "[ap:4HG4VE]" in fable["source"]
    assert providers.conversion("kimi", "no_such_conversion") is None
    assert providers.conversion("no_such_maker", "five_hour_to_monthly") is None


def test_policy_values_live_only_in_the_data_file():
    """No script keeps a second copy: the makers added by this migration and the conversion appear only in the data."""
    for name in ("oc_allocator.py", "usage_db_prices.py"):
        text = (HERE / name).read_text(encoding="utf-8")
        assert [word for word in ("mimo", "minimax", "stepfun", "hunyuan", "16.3", "no_chinese") if word in text] == []


@pytest.mark.parametrize("mutation,where", [
    (lambda data: data.pop("families"), "families"),
    (lambda data: data.update(schema="allocator-providers/2"), "schema"),
    (lambda data: data["families"][0].update(keys=[]), "families[0].keys"),
    (lambda data: data["rules"].update(no_chinese=["nonesuch"]), "rules.no_chinese"),
    (lambda data: data["peak_clocks"]["zai"].update(tz="Mars/Olympus"), "peak_clocks.zai.tz"),
    (lambda data: data["seat_caps"].update(kimi=4.5), "seat_caps"),
    (lambda data: data["conversions"]["kimi"].pop("source"), "conversions.kimi"),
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


def test_an_unfitted_conversion_can_be_null_in_the_data_file(tmp_path):
    data = json.loads(DATA.read_text(encoding="utf-8"))
    data["conversions"]["kimi"]["five_hour_to_monthly"] = None
    path = tmp_path / "unfitted.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert providers.load_provider_data(path)["conversions"]["kimi"]["five_hour_to_monthly"] is None


def test_peak_days_come_from_the_same_data_row(monkeypatch):
    monkeypatch.setitem(prices.PEAK_CLOCKS["opencode-go"], "days", [5])
    assert prices.is_go_peak(MON_0730) is False
    assert prices.peak_clock("opencode-go", MON_0730)["now"] is False
