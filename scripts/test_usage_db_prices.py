"""Usage-database prices: OpenCode Go's DeepSeek list price, doubled in DeepSeek's peak hours by call time."""
from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import usage_db_prices as prices  # noqa: E402
import usage_db_store  # noqa: E402

MON_PEAK = datetime(2026, 11, 16, 7, 30, tzinfo=timezone.utc).timestamp()      # Monday 07:30 UTC: peak
MON_OFF = datetime(2026, 11, 16, 12, 0, tzinfo=timezone.utc).timestamp()       # Monday noon UTC: off-peak
SAT_PEAK_HOUR = datetime(2026, 11, 14, 7, 30, tzinfo=timezone.utc).timestamp()  # Saturday: off-peak all day
# OpenCode 2.3's v2 catalog shape: the price lives under cost.text, the package and endpoint on the model's API.
V2_CATALOG = {"example": {"id": "example", "models": {"m1": {
    "id": "m1",
    "cost": {"text": {"input": {"price": 2, "cache": {"read": 0.2, "write": 2.5}}, "output": {"price": 8}}},
    "limit": {"context": 1000000},
    "api": {"chat-completions": {"base_url": "https://api.example.com/v1",
                                 "sdk": {"aisdk": "@ai-sdk/openai-compatible"}}}}}}}


@pytest.mark.parametrize("stamp,peak", [(MON_PEAK, True), (MON_OFF, False), (SAT_PEAK_HOUR, False),
                                        (datetime(2026, 11, 17, 1, 0, tzinfo=timezone.utc).timestamp(), True),
                                        (datetime(2026, 11, 17, 4, 0, tzinfo=timezone.utc).timestamp(), False),
                                        (datetime(2026, 11, 17, 9, 59, tzinfo=timezone.utc).timestamp(), True)])
def test_go_peak_schedule(stamp, peak):
    assert prices.is_go_peak(stamp) is peak


def test_go_deepseek_is_priced_at_list_and_doubled_at_peak(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    for index, stamp in enumerate((MON_PEAK, MON_OFF)):
        db.execute("INSERT INTO calls (id, session_id, timestamp, provider, model, usage_known, input_uncached, "
                   "cache_read, output) VALUES (?, 's', ?, 'opencode-go', 'deepseek-v4.1-flash', 1, ?, ?, ?)",
                   (f"c{index}", stamp, 1_000_000, 100_000_000, 1_000_000))
    prices.seed_prices(db, catalog=tmp_path / "no-catalog.json")      # the LIST_PRICES row alone prices it
    prices.price_calls(db)
    usd = dict(db.execute("SELECT id, api_proxy_usd FROM calls").fetchall())
    assert usd["c1"] == pytest.approx(0.15 + 0.3 + 0.6)                  # off-peak list price
    assert usd["c0"] == pytest.approx(2 * usd["c1"])


def test_fable_52_is_priced_at_its_own_list_price_never_as_fable_5(tmp_path):
    catalog = tmp_path / "models.json"                                     # the catalog knows 5 and 5.1, not 5.2
    catalog.write_text('{"anthropic": {"models": {'
                       '"claude-fable-5": {"cost": {"input": 10, "output": 50, "cache_read": 1, "cache_write": 12.5}},'
                       '"claude-fable-5-1": {"cost": {"input": 10, "output": 50, "cache_read": 0.25, "cache_write": 12.5}}}}}',
                       encoding="utf-8")
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    for index, model in enumerate(("claude-fable-5-2", "claude-fable-5-1")):
        db.execute("INSERT INTO calls (id, session_id, timestamp, provider, model, usage_known, input_uncached, "
                   "cache_read, output) VALUES (?, 's', ?, 'anthropic', ?, 1, ?, ?, ?)",
                   (f"c{index}", MON_OFF, model, 1_000_000, 10_000_000, 1_000_000))
    prices.seed_prices(db, catalog=catalog)
    prices.price_calls(db)
    usd = dict(db.execute("SELECT id, api_proxy_usd FROM calls").fetchall())
    assert usd["c0"] == pytest.approx(8 + 10 * 0.2 + 40)                  # Fable 5.2: $8 / $0.20 / $40 per M
    assert usd["c1"] == pytest.approx(10 + 10 * 0.25 + 50)                # Fable 5.1 unchanged, from the catalog


def test_peak_multipliers_are_data_for_actual_calls(tmp_path, monkeypatch):
    monkeypatch.setitem(prices.PEAK_CLOCKS["opencode-go"], "multiplier", 3)
    monkeypatch.setitem(prices.PEAK_CLOCKS["zai"], "multiplier", 3)
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    for cid, provider, model, stamp in (
        ("go_peak", "opencode-go", "deepseek-v4.1-flash", MON_PEAK),
        ("go_off", "opencode-go", "deepseek-v4.1-flash", MON_OFF),
        ("glm_peak", "zai-coding-plan", "glm-5.3", MON_PEAK),
        ("glm_off", "zai-coding-plan", "glm-5.3", MON_OFF),
    ):
        db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
                   "cache_read,cache_write,output) VALUES (?,'s',?,?,?,1,1000000,0,0,0)",
                   (cid, stamp, provider, model))
    prices.seed_prices(db, catalog=tmp_path / "no-catalog")
    prices.price_calls(db)
    rows = {r["id"]: dict(r) for r in db.execute("SELECT * FROM calls")}
    assert rows["go_peak"]["api_proxy_usd"] == pytest.approx(3 * rows["go_off"]["api_proxy_usd"])
    assert rows["glm_off"]["glm_credits"] == pytest.approx(rows["glm_peak"]["glm_credits"] / 3)


@pytest.mark.parametrize("provider,model,expected", [
    ("openrouter", "deepseek/deepseek-v4.1-flash-1017", 0.036 + 0.010 + 0.036 + 0.50),
    ("openrouter", "deepseek/deepseek-v4.1-flash-1214", 0.036 + 0.010 + 0.036 + 0.50),
    ("ollama-cloud", "deepseek-v4.1-flash:1214", 0.30 + 0.006 + 0.30 + 1.20),
    ("opendesign", "deepseek-v4.1-flash-1214", 0.15 + 0.003 + 0.15 + 0.60),
    ("anthropic", "claude-haiku-5-5", 0.10 + 0.01 + 0.125 + 0.50),
    ("anthropic", "claude-sonnet-5-5", 2 + 0.10 + 2.5 + 10),
])
def test_reviewed_exact_model_prices_override_missing_or_stale_catalog_entries(tmp_path, provider, model, expected):
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({provider: {"models": {model: {"cost": {
        "input": 100, "cache_read": 100, "cache_write": 100, "output": 100}}}}}))
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
               "cache_read,cache_write,output,source_cost_usd) VALUES ('c','s',?,?,?,1,1000000,1000000,1000000,1000000,7)",
               (MON_OFF, provider, model))
    prices.seed_prices(db, catalog)
    prices.price_calls(db)
    row = db.execute("SELECT api_proxy_usd,source_cost_usd FROM calls").fetchone()
    assert row["api_proxy_usd"] == pytest.approx(expected)
    assert row["source_cost_usd"] == 7  # Correcting a proxy never rewrites the provider's recorded charge.


def test_go_cache_writes_use_the_miss_price_instead_of_leaving_the_whole_call_unpriced(tmp_path):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
               "cache_read,cache_write,output) VALUES ('c','s',?,'opencode-go','deepseek-v4.1-flash',1,0,0,1000000,0)",
               (MON_OFF,))
    prices.seed_prices(db, tmp_path / "missing-catalog")
    prices.price_calls(db)
    assert db.execute("SELECT api_proxy_usd FROM calls").fetchone()[0] == pytest.approx(0.15)


@pytest.mark.parametrize("cid,provider,model,expected", [
    ("ollama", "ollama-cloud", "deepseek-v4.1-flash", 0.30 + 0.006 + 1.20),
    ("ollama1017", "ollama-cloud", "deepseek-v4.1-flash:1017", 0.30 + 0.006 + 1.20),
    ("cmdcode", "commandcode", "deepseek/deepseek-v4.1-flash", 0.30 + 0.006 + 1.20),
    ("cmdcodefast", "commandcode", "deepseek/deepseek-v4.1-flash-fast", 0.32 + 0.016 + 1.16),
    ("opendesign", "opendesign", "deepseek-v4.1-flash", 0.15 + 0.003 + 0.60),
])
def test_the_deepseek_subscription_plans_are_stored_at_their_full_rate(tmp_path, cid, provider, model, expected):
    """No peak clock doubles these pools yet, so the stored row is what a call costs at any hour."""
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
               "cache_read,output) VALUES (?,'s',?,?,?,1,1000000,1000000,1000000)",
               (cid, MON_PEAK, provider, model))
    prices.seed_prices(db, tmp_path / "no-catalog.json")
    prices.price_calls(db)
    assert db.execute("SELECT api_proxy_usd FROM calls").fetchone()[0] == pytest.approx(expected)


def test_a_v2_catalog_entry_prices_a_model_no_list_row_covers(tmp_path):
    catalog = tmp_path / "api.json"
    catalog.write_text(json.dumps(V2_CATALOG), encoding="utf-8")
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
               "cache_read,cache_write,output) VALUES ('c','s',?,'example','m1',1,1000000,1000000,1000000,1000000)",
               (MON_OFF,))
    prices.seed_prices(db, catalog)
    prices.price_calls(db)
    assert db.execute("SELECT api_proxy_usd FROM calls").fetchone()[0] == pytest.approx(2 + 0.2 + 2.5 + 8)


def test_a_cache_write_priced_per_cache_lifetime_stores_its_shortest_lifetime(tmp_path):
    """The v2 catalog prices GPT-6.1 Sol's cache writes as {'30m': 2.5, '12h': 5}; a dict must never reach the rate column."""
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({"example": {"models": {"m1": {"cost": {
        "input": 2, "cache_read": 0.2, "cache_write": {"30m": 2.5, "12h": 5}, "output": 8}}}}}))
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known,input_uncached,"
               "cache_read,cache_write,output) VALUES ('c','s',?,'example','m1',1,1000000,1000000,1000000,1000000)",
               (MON_OFF,))
    prices.seed_prices(db, catalog)
    prices.price_calls(db)
    assert db.execute("SELECT rate FROM prices WHERE model='m1' AND token_class='cache_write'").fetchone()[0] == 2.5
    assert db.execute("SELECT api_proxy_usd FROM calls").fetchone()[0] == pytest.approx(2 + 0.2 + 2.5 + 8)


def test_the_live_v2_catalog_is_normalized_and_snapshotted(tmp_path):
    live = tmp_path / "api.json"
    live.write_text(json.dumps(V2_CATALOG), encoding="utf-8")
    snapshot = tmp_path / "cache" / "models-v2.json"
    catalog = prices.load_catalog(snapshot=snapshot, legacy=tmp_path / "no-legacy.json", url=live.as_uri())
    assert not catalog.degraded and "v2 catalog" in catalog.source
    assert catalog["example"]["models"]["m1"]["cost"] == {"input": 2, "cache_read": 0.2, "cache_write": 2.5,
                                                         "output": 8}
    assert json.loads(snapshot.read_text(encoding="utf-8"))["catalog"]["example"]["models"]["m1"]["cost"]["output"] == 8
    again = prices.load_catalog(snapshot=snapshot, legacy=tmp_path / "no-legacy.json",
                                url=(tmp_path / "gone.json").as_uri())
    assert not again.degraded and "snapshot" in again.source       # the snapshot spares the download
    assert again["example"]["api"] == "https://api.example.com/v1"  # the derived endpoint survives the round trip
    assert again["example"]["api_derived"] is True


def test_a_stale_snapshot_is_used_but_marked(tmp_path):
    snapshot = tmp_path / "models-v2.json"
    snapshot.write_text(json.dumps({"version": prices.CATALOG_SNAPSHOT_VERSION, "url": "…", "catalog": V2_CATALOG}),
                        encoding="utf-8")
    os.utime(snapshot, (0, 0))
    catalog = prices.load_catalog(snapshot=snapshot, legacy=tmp_path / "no-legacy.json",
                                  url=(tmp_path / "unreachable.json").as_uri())
    assert catalog.degraded and "stale v2" in catalog.source
    assert catalog["example"]["models"]["m1"]["cost"]["output"] == 8


def test_the_legacy_v1_file_is_only_a_warned_fallback(tmp_path):
    legacy = tmp_path / "models.json"
    legacy.write_text(json.dumps({"anthropic": {"models": {"claude-haiku-5-5": {"cost": {
        "input": 0.1, "cache_read": 0.01, "cache_write": 0.125, "output": 0.5}}}}}), encoding="utf-8")
    catalog = prices.load_catalog(snapshot=tmp_path / "no-snapshot.json", legacy=legacy,
                                  url=(tmp_path / "unreachable.json").as_uri())
    assert catalog.degraded and "legacy v1 catalog" in catalog.source
    assert catalog["anthropic"]["models"]["claude-haiku-5-5"]["cost"]["input"] == 0.1


def test_seed_prices_says_out_loud_when_only_a_fallback_answered(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(prices, "load_catalog", lambda path=None: prices.Catalog(
        {}, source="legacy v1 catalog ~/.cache/opencode/models.json (written 2026-10-07)", degraded=True))
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    prices.seed_prices(db)
    assert "legacy v1 catalog" in capsys.readouterr().err


@pytest.mark.parametrize("provider,model,cache", [
    ("openai", "gpt-6.2-sol", .1), ("openai", "gpt-6.2-sol-fast", .1),
    ("openai", "gpt-6.2-astra", .4), ("openrouter", "openai/gpt-6.2-sol", .1),
    ("openrouter", "openai/gpt-6.2-astra", .4),
])
def test_gpt62_cached_input_is_seeded_at_short_and_long_primary_rates(tmp_path, provider, model, cache):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO calls (id,session_id,timestamp,provider,model,usage_known) VALUES ('c','s',0,?,?,1)",
               (provider, model))
    prices.seed_prices(db, catalog={})
    rows = {r["context_min"]: r["rate"] for r in db.execute(
        "SELECT * FROM prices WHERE provider=? AND model=? AND token_class='cache_read'", (provider, model))}
    # Stored rows are Standard API prices; Fast is applied once at actual-call pricing.
    assert rows == {0: cache, 272000: cache * 2}
