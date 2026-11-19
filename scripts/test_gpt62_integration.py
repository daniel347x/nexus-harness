"""The additive GPT-6.2 model surface and its published cache-price calibration."""
import json
from pathlib import Path

import pytest

import allocator_telemetry
import oc_allocator_compile
import oc_allocator_price
import oc_backend
import oc_common
import oc_measure
import oc_seat
import usage_db_prices as prices
import usage_db_report
import usage_db_store

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("base,fresh,cache,output", [
    ("gpt-6.2-sol", 2, 0.1, 10), ("gpt-6.2-astra", 8, 0.4, 40),
])
@pytest.mark.parametrize("provider", ["openai", "openrouter"])
def test_reviewed_prices_include_both_context_schedules(tmp_path, base, fresh, cache, output, provider):
    model = base if provider == "openai" else "openai/" + base
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,provider,model,usage_known,timestamp) VALUES ('c','s',?,?,1,0)",
               (provider, model))
    prices.seed_prices(db, catalog={})
    rows = {(r["token_class"], r["context_min"]): r["rate"] for r in db.execute("SELECT * FROM prices")}
    assert rows[("input_uncached", 0)] == fresh
    assert rows[("cache_read", 0)] == cache
    assert rows[("output", 0)] == output
    assert rows[("cache_read", 272000)] == cache * 2
    assert rows[("cache_write", 272000)] == fresh * 2.5
    assert rows[("output", 272000)] == output * 1.5


@pytest.mark.parametrize("tokens,long", [(272000, False), (272001, True)])
@pytest.mark.parametrize("fast", [False, True])
def test_actual_calls_use_cached_input_threshold_and_published_fast_price(tmp_path, tokens, long, fast):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    model = "gpt-6.2-sol" + ("-fast" if fast else "")
    db.execute("INSERT INTO calls (id,session_id,provider,model,usage_known,input_uncached,cache_read,"
               "output,reasoning,service_tier,source_cost_usd,timestamp) VALUES ('c','s','openai',?,1,1,?,100,50,?,0,0)",
               (model, tokens - 1, "priority" if fast else "default"))
    prices.seed_prices(db, catalog={})
    prices.price_calls(db)
    expected = (2 + (tokens - 1) * .1) * (2 if long else 1) + 150 * 10 * (1.5 if long else 1)
    row = db.execute("SELECT * FROM calls").fetchone()
    assert row["api_proxy_usd"] == pytest.approx(expected * (2 if fast else 1) / 1e6)
    assert row["source_cost_usd"] == 0
    assert prices.gpt62_cost("other", model, {"cache_read": tokens}) is None


def test_allocator_bootstrap_carries_long_cache_rates_before_the_first_model_call(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    bootstrap = allocator_telemetry.pricing_bootstrap(db, [], {}, 0, catalog=tmp_path / "missing.json")
    sol = bootstrap["list_prices"]["openai"]["gpt-6.2-sol"]
    fast = bootstrap["list_prices"]["openai"]["gpt-6.2-sol-fast"]
    assert sol["usd"]["cache_read"] == pytest.approx(.1e-6)
    assert sol["usd_tiers"][0]["rates"]["cache_read"] == pytest.approx(.2e-6)
    assert fast["usd"]["cache_read"] == pytest.approx(.2e-6)
    assert fast["usd_tiers"][0]["rates"]["cache_read"] == pytest.approx(.4e-6)
    bootstrap["tokens_per_hour"] = {"implementer": {"cache_read": 500000, "output": 20000}}
    bootstrap["tokens_per_hour_by_context"] = {"implementer": [
        {"context_min": 0, "tokens": {"cache_read": 100000, "output": 10000}},
        {"context_min": 272000, "tokens": {"cache_read": 400000, "output": 10000}},
    ]}
    bootstrap["usd_to_native"] = {"chatgpt:work": {"factor": .1}}
    rate, notes = oc_allocator_price._list_rate(
        "gpt-6.2-sol@xhigh", "implementer", "implementers",
        {"account": "chatgpt:work", "pool": "chatgpt", "unit": "points"}, {"rates": {"bootstrap": bootstrap}})
    assert rate == pytest.approx((.01 + .08 + .1 + .15) * .1)
    assert "unmeasured" in bootstrap["label"]
    assert any("subscription-point conversion is a prior" in note for note in notes)
    # An explicitly supplied native schedule still wins over an API conversion.
    native_rate, _ = oc_allocator_price._list_rate(
        "gpt-6.2-sol@xhigh", "implementer", "implementers",
        {"account": "chatgpt:work", "pool": "chatgpt", "unit": "points"},
        {"rates": {"bootstrap": bootstrap}, "list_prices": {
            "gpt-6.2-sol@xhigh": {**sol, "points": {"cache_read": 2, "output": 3}}}})
    assert native_rate == 500000 * 2 + 20000 * 3
    # A caller's explicit token profile does not silently borrow another context mix.
    short_rate, short_notes = oc_allocator_price._list_rate(
        "gpt-6.2-sol@xhigh", "implementer", "implementers",
        {"account": "chatgpt:work", "pool": "chatgpt", "unit": "points"},
        {"rates": {"bootstrap": bootstrap}, "tokens_per_hour": {"implementer": {"cache_read": 100000}}})
    assert short_rate == pytest.approx(.001)
    assert any("context mix unavailable" in note for note in short_notes)


@pytest.mark.parametrize("agent", ["sol62-xhigh", "quick-sol62-fast-max", "astra62-max", "sol61-xhigh", "astra-max"])
def test_seats_resolve_on_existing_backend_and_family(agent):
    catalog = oc_allocator_compile.SeatCatalog(ROOT / "agents" / "agent")
    route = catalog.resolve(agent)[0]
    assert route["pool"] == "chatgpt"
    assert oc_backend.backend_for(agent, settings={}) == "opencode"
    assert oc_seat.agent_model(agent).startswith("openai/gpt-6")


def test_config_keeps_old_models_and_defines_exact_new_fast_alias():
    models = json.loads((ROOT / "config" / "opencode.json").read_text())["providers"]["openai"]["models"]
    assert "gpt-6.1-sol" in models and "gpt-6-astra" in models
    for mid in ("gpt-6.2-sol", "gpt-6.2-sol-fast", "gpt-6.2-astra"):
        assert models[mid]["limit"] == {"context": 872000, "input": 872000, "output": 128000}
        assert models[mid]["cost"] == []
        assert models[mid]["capabilities"]["reasoning"]["effort"] == ["low", "medium", "high", "xhigh", "max"]
    assert models["gpt-6.2-sol-fast"]["modelID"] == "gpt-6.2-sol"
    assert models["gpt-6.2-sol-fast"]["body"] == {"service_tier": "priority"}
    assert oc_common.context_profile("gpt-6.2-sol-fast")["window"] == 872000


def test_measure_and_conductor_rate_identity_use_new_names():
    assert "0.010" in oc_measure.cost_line(100000, "sol62")
    assert "0.320" in oc_measure.cost_line(400000, "astra62-max")
    for model, agent in (("gpt-6.2-sol", "sol62"), ("gpt-6.2-sol-fast", "sol62-fast-high"),
                         ("gpt-6.2-astra", "astra62")):
        assert usage_db_report._rate_agent(
            {"agent": "conductor", "provider": "openai", "model": model, "thinking_level": "high"}, [{}]) == agent
