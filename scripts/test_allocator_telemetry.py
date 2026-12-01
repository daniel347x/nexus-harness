"""Targeted telemetry contract fixtures; never open the live ledger."""
from __future__ import annotations

from datetime import datetime, timezone
import importlib
import json
import math
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from usage_db_store import connect, upsert_call, upsert_session

DAY = 86400
NOW = datetime(2026, 11, 16, 12, tzinfo=timezone.utc).timestamp()


def telemetry():
    # Keep each baseline test separately runnable, rather than one collection
    # error hiding all the fails-without-the-change evidence.
    try:
        return importlib.import_module("allocator_telemetry")
    except ModuleNotFoundError:
        pytest.fail("The new allocator telemetry module is absent")


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "usage.sqlite")
    yield connection
    connection.close()


def session(db, sid, role="implementer", program="[ap:P]", model="m", level="xhigh", **extra):
    upsert_session(db, {"id": sid, "seat_role": role, "program_root": program,
                        "model": model, "thinking_level": level, "attribution": "fixture", **extra})


def call(db, sid, at, *, index=0, model="m", level="xhigh", provider="opencode-go", account="go",
         api=1, cost=None, duration=3600000, streamed=20000, first=1000,
         output=100, reasoning=20, context=100000, known=1, error=None, source="opencode"):
    upsert_call(db, {"id": f"{sid}:{index}", "session_id": sid, "timestamp": at,
                     "model": model, "thinking_level": level, "provider": provider,
                     "billing_account": account, "api_proxy_usd": api, "source_cost_usd": cost,
                     "glm_credits": cost, "duration_ms": duration, "streamed_duration_ms": streamed,
                     "first_output_ms": first, "output": output, "reasoning": reasoning,
                     "input_uncached": 100, "cache_read": 0, "cache_write": 0,
                     "context_tokens": context, "usage_known": known, "error_code": error, "source": source})


def fit(slope=0.05):
    return {("anthropic", "personal"): {
        "provider": "claude", "account": "personal", "window": "weekly",
        "points_per_api_proxy_usd": slope, "intervals": [{}], "rmse_points": 0.1}}


def mock_fits(monkeypatch, module, values=None):
    monkeypatch.setattr(module, "quota_fits", lambda *_: list((values or {}).values()))


def weight(at, until=NOW):
    return 0.5 ** ((until - at) / (7 * DAY))


def hours(start, end, until=NOW):
    decay = math.log(2) / (7 * DAY)
    return (weight(end, until) - weight(start, until)) / decay / 3600


def test_seat_key_round_trip_and_fast_is_distinct():
    t = telemetry()
    for model, level in (("gpt-6.1-sol-fast", "xhigh"), ("gpt-6.1-sol", "max"), ("k3.1-pro", "high")):
        assert t.seat_key(t.seat_key(model, level)) == (model, level)
    assert t.seat_key("gpt-6.1-sol-fast", "xhigh") != t.seat_key("gpt-6.1-sol", "xhigh")
    with pytest.raises(ValueError):
        t.seat_key("not a model", "high")
    with pytest.raises(ValueError):
        t.seat_key("no level")


def test_inputs24_registry_ledger_providers_keep_accounts_and_dollars(db, tmp_path, monkeypatch):
    """Future subscriptions use their registry identities, not a provider-name table."""
    registry = tmp_path / "subscriptions.json"
    entries = [
        {"provider": "ledger", "label": label, "credentials": [{"kind": "ledger"}],
         "settings": {"providers": providers, "limits": {"*": 200},
                      "windows": [{"id": "weekly", "seconds": 604800, "share": 1}]}}
        for label, providers in (("goat", ["commandcode", "shared"]),
                                 ("max", ["ollama-cloud", "shared"]),
                                 ("go", ["opencode-go"]))]
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": entries}))
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(registry))
    t = telemetry()
    mock_fits(monkeypatch, t)
    samples = [("commandcode", "goat", 2), ("ollama-cloud", "max", 3),
               ("shared", "goat", 4), ("shared", "max", 5),
               ("commandcode", None, 6), ("opencode-go", "go", 7)]
    for i, (provider, account, api) in enumerate(samples):
        session(db, f"ledger-{i}")
        call(db, f"ledger-{i}", NOW - 7200, provider=provider, account=account, api=api, cost=.01)
    rows = t._priced(t._rows(db, NOW - DAY, NOW), {})
    for row, (provider, account, api) in zip(rows, samples):
        assert row["pool"] == f"ledger:{account or 'unknown'}"
        assert row["unit"] == "usd"
        assert row["cost"] == api  # Ledger allowance is list dollars, not cash-source cost or a fitted point.
    rates = t.seat_rates(db, NOW - DAY, NOW)["rows"]
    assert {r["pool"] for r in rates} == {"ledger:goat", "ledger:max", "ledger:go", "ledger:unknown"}
    assert all(r["unit"] == "usd" and r["pool_units"]["pooled_mean"]["value"] > 0 for r in rates)
    assert db.execute("SELECT billing_account FROM calls WHERE id='ledger-4:0'").fetchone()[0] is None
    # An explicit full account id is also exact; shared providers never pick an arbitrary account.
    assert t._pool("shared", "ledger:max") == ("ledger:max", "usd")
    assert t._pool("shared", None) == ("ledger:unknown", "usd")


def test_pooled_mean_beside_session_median_counts_waiting_hours(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    for sid, duration, cost in (("short", 3600000, 10), ("long", 36000000, 10), ("tiny", 3600000, 10)):
        session(db, sid)
        call(db, sid, NOW - 12 * 3600, duration=duration, api=cost)
    row = t.seat_rates(db, NOW - DAY, NOW)["rows"][0]
    expected = 30 * weight(NOW - 12 * 3600) / (
        2 * hours(NOW - 12 * 3600, NOW - 11 * 3600) + hours(NOW - 12 * 3600, NOW - 2 * 3600))
    assert row["api_usd"]["pooled_mean"]["value"] == pytest.approx(expected)
    assert row["api_usd"]["session_median"]["value"] == 10
    assert row["seat_hours"] == 12
    assert row["sessions"] == 3 and row["calls"] == 3
    assert row["label"] == "measured"


def test_prime27_bootstrap_prices_unused_catalog_seat_and_preserves_rate_rows(db, tmp_path, monkeypatch):
    """No calls or seeded rows for Prime are needed; the ledger is read-only."""
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "profile")
    call(db, "profile", NOW - 7200, provider="openrouter", account="main", api=1, cost=1)
    catalog = tmp_path / "models.json"
    catalog.write_text(json.dumps({"openrouter": {"models": {
        "z-ai/glm-5.3-prime": {"cost": {"input": 2.8, "cache_read": .56, "output": 8.8}}}}}))
    original = t.pricing_bootstrap
    monkeypatch.setattr(t, "pricing_bootstrap",
                        lambda db, runs, fits, until: original(db, runs, fits, until, catalog=catalog))
    rows = t._priced(t._rows(db, NOW - DAY, NOW), {})
    baseline, _ = t._rates(db, rows, NOW - DAY, NOW, {})
    changes = db.total_changes
    db.execute("PRAGMA query_only=ON")
    report = t.seat_rates(db, NOW - DAY, NOW)
    assert json.dumps(report["rows"], sort_keys=True) == json.dumps(baseline, sort_keys=True)
    bootstrap = report["bootstrap"]
    assert bootstrap["list_prices"]["openrouter"]["z-ai/glm-5.3-prime"]["usd"]["output"] == 8.8e-6
    assert bootstrap["tokens_per_hour"]["implementer"]["input_uncached"] > 0
    assert bootstrap["tokens_per_hour"]["block:implementers"] == bootstrap["tokens_per_hour"]["implementer"]
    assert not any(r["model"] == "z-ai/glm-5.3-prime" for r in report["rows"])
    assert db.total_changes == changes


def test_recency_half_life_weights_cost_and_exact_hour_exposure(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    for sid, at, cost in (("old", NOW - 8 * DAY, 10), ("new", NOW - DAY, 2)):
        session(db, sid)
        call(db, sid, at, api=cost)
    row = t.seat_rates(db, NOW - 14 * DAY, NOW)["rows"][0]
    assert weight(NOW - 8 * DAY) / weight(NOW - DAY) == pytest.approx(0.5)
    assert row["api_usd"]["pooled_mean"]["value"] == pytest.approx(
        (10 * weight(NOW - 8 * DAY) + 2 * weight(NOW - DAY)) /
        (hours(NOW - 8 * DAY, NOW - 8 * DAY + 3600) + hours(NOW - DAY, NOW - DAY + 3600)))
    assert row["api_usd"]["recency_weighted_session_median"]["value"] == 2


def test_conductor_rate_uses_post_rewrite_rows_only_without_a_sample_gate(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    cutoff = t.PRELOAD_REWRITE_AT
    session(db, "c", role="Conductor")
    call(db, "c", cutoff - 3600, index=0, api=999)
    call(db, "c", cutoff, index=1, api=2)
    row = t.seat_rates(db, cutoff - DAY, cutoff + 3600)["rows"][0]
    assert row["calls"] == 1 and row["seat_hours"] == 1
    assert row["api_usd"]["session_median"]["value"] == 2
    assert row["label"] == "measured"


def test_call_level_wins_and_default_resolves_only_from_recorded_evidence(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "explicit", level="max")
    call(db, "explicit", NOW - 7200, level="high")
    session(db, "default", level="xhigh")
    call(db, "default", NOW - 7200, level="default")
    session(db, "tap", level="default")
    call(db, "tap", NOW - 7200, level="default")
    db.execute("INSERT INTO tap_observations(id,matched_call,payload) VALUES (?,?,?)",
               ("tap", "tap:0", json.dumps({"reasoning": {"effort": "max"}})))
    session(db, "unknown", level="default")
    call(db, "unknown", NOW - 7200, level="default")
    rows = t.seat_rates(db, NOW - DAY, NOW)
    assert {r["level"] for r in rows["rows"]} == {"high", "xhigh", "max", "default"}
    assert rows["unresolved_level_calls"] == 1
    assert next(r for r in rows["rows"] if r["level"] == "max")["level_basis"] == ["exact tap request"]


def test_role_registry_uses_design_blocks_and_reports_unknowns(db):
    t = telemetry()
    fixtures = {"implementer": "implementers", "prose worker": "implementers",
                "prompt author": "authors", "spec author": "authors", "planner": "authors",
                "findings auditor": "findings", "focused auditor": "findings",
                "adjudicator": "deciding", "verdict": "deciding", "Conductor": "conductor",
                "consolidator": "support", "RECON": "support", "navigator": "support",
                "test analyst": "support", "sidecar": "support", "helper": "helpers",
                "not a known role": "unknown", "Manager": "unknown"}
    for i, (role, block) in enumerate(fixtures.items()):
        session(db, str(i), role=role)
        call(db, str(i), NOW - 7200)
    session(db, "no calls", role="future role")
    rows = t.role_blocks(db, NOW - DAY, NOW)["rows"]
    assert {r["role"]: r["block"] for r in rows} == {**fixtures, "future role": "unknown"}
    assert set(t.BLOCKS) == set(fixtures.values()) - {"unknown"}


def test_a_calls_block_is_its_sessions_row_through_metas_one_table(db):
    """The seven blocks keyed by row (ruling [ap:72T3YU] item 3, rules.ROLE_BLOCKS): a stamped row decides over the
    ledger's word ("quick worker" hid an audit and a boom summary; "helper" an experiment trial; "Conductor fork" had no
    block); a session with no row takes Meta's derived reading of its word ("step down implementer"). The blocks report,
    the rate rows, the bootstrap's block profiles and the Conductor's share of a program's day all read it."""
    t = telemetry()
    cases = {"audit": ("quick worker", "AUDIT_IMPL.findings", "findings"),
             "boom": ("quick worker", "MGR_TOOL.boom", "unknown"),
             "trial": ("helper", "EXPERIMENT_SUBJECT.trial", "unknown"),
             "fork": ("Conductor fork", "CONDUCTOR.fork", "conductor"),
             "step": ("step down implementer", None, "implementers")}
    for sid, (role, row, _) in cases.items():
        session(db, sid, role=role, **({"stamp_row": row} if row else {}))
        call(db, sid, NOW - 7200, api=2)
    report = t.role_blocks(db, NOW - DAY, NOW)["rows"]
    assert {(r["role"], r["row"], r["derived"]): r["block"] for r in report} == {
        (role, row or "IMPL.primary", row is None): block for role, row, block in cases.values()}
    rates = t.seat_rates(db, NOW - DAY, NOW)
    blocks = {r["role"]: r["block"] for r in rates["rows"]}
    assert blocks["Conductor fork"] == "conductor" and blocks["step down implementer"] == "implementers"
    assert {"block:findings", "block:conductor", "block:implementers"} <= set(rates["bootstrap"]["tokens_per_hour"])
    assert "block:helpers" not in rates["bootstrap"]["tokens_per_hour"]
    day = t.program_daily_costs(db, NOW - DAY, NOW)["rows"][0]
    assert day["conductor_api_usd"]["value"] == 2 and day["api_usd"]["value"] == 10


def timed_hour(db, sid, model, at, *, duration, count=10, role="implementer", source="opencode"):
    session(db, sid, role=role, model=model)
    for i in range(count):
        call(db, sid, at + i, index=i, model=model, duration=0,
             streamed=duration, first=0, output=100, reasoning=0, source=source)


def test_speed_pairs_dated_clock_hours_not_pooled_days(db):
    t = telemetry()
    start = NOW - 3 * DAY
    timed_hour(db, "a common", "a", start, duration=10000)
    timed_hour(db, "b common", "b", start, duration=5000)
    # Both happen at noon, but on DIFFERENT dates: never pair these.
    timed_hour(db, "a old", "a", start + DAY, duration=1000, count=100)
    timed_hour(db, "b late", "b", start + 2 * DAY, duration=100000, count=100)
    result = t.seat_speed(db, NOW - 4 * DAY, NOW)
    pair = result["pairs"][0]
    assert pair["matched_hours"] == 1
    assert pair["right_over_left_stream_ratio"] == 2
    assert pair["left"]["calls"] == pair["right"]["calls"] == 10
    pooled_ratio = (11000 / 10050) / (11000 / 200)
    assert pooled_ratio != pair["right_over_left_stream_ratio"]


def test_speed_requires_ten_timed_calls_for_each_seat_and_same_role(db):
    t = telemetry()
    timed_hour(db, "a", "a", NOW - DAY, duration=10000)
    timed_hour(db, "b", "b", NOW - DAY, duration=5000, count=9)
    timed_hour(db, "c", "c", NOW - DAY, duration=5000, role="helper")
    assert t.seat_speed(db, NOW - 2 * DAY, NOW)["pairs"] == []


def test_speed_leg_wall_keeps_idle_and_native_output_is_not_doubled(db):
    t = telemetry()
    session(db, "claude", role="implementer", program=None)
    call(db, "claude", NOW - 7200, provider="anthropic", output=100, reasoning=None,
         duration=None, streamed=None, source="claude")
    call(db, "claude", NOW - 3600, index=1, provider="anthropic", output=50, reasoning=None,
         duration=1000, streamed=1000, first=None, source="claude")
    result = t.seat_speed(db, NOW - DAY, NOW)
    assert result["legs"][0]["wall_seconds"] == 3600
    assert result["legs"][0]["generated_tokens"] == 150
    assert result["coverage"][0]["untimed_calls"] == 1
    assert result["coverage"][0]["timed_calls"] == 1
    assert result["coverage"][0]["first_output_unknown_calls"] == 1


def test_rate_pool_currency_uses_fits_credits_and_source_dollars(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t, fit())
    for sid, provider, account in (("claude", "anthropic", "personal"),
                                   ("glm", "zai-coding-plan", "main"), ("or", "openrouter", "main")):
        session(db, sid)
        call(db, sid, NOW - 7200, provider=provider, account=account, api=10, cost=2)
    rows = {r["pool"]: r for r in t.seat_rates(db, NOW - DAY, NOW)["rows"]}
    assert rows["claude:personal"]["pool_units"]["session_median"]["value"] == 0.5
    assert rows["zai:main"]["unit"] == "credits"
    assert rows["zai:main"]["pool_units"]["session_median"]["value"] == 2
    assert rows["openrouter:main"]["pool_units"]["session_median"]["value"] == 2
    assert rows["openrouter:main"]["api_usd"]["session_median"]["value"] == 10


def test_missing_cell_uses_same_seat_times_fleet_role_ratio(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    for sid, role, model, cost in (("donor", "helper", "m", 2),
                                   ("target fleet", "implementer", "other", 8),
                                   ("source fleet", "helper", "other", 2)):
        session(db, sid, role=role, model=model)
        call(db, sid, NOW - 7200, model=model, api=cost)
    cell = {"role": "implementer", "model": "m", "level": "xhigh",
            "provider": "opencode-go", "account": "go", "band": "under 150K"}
    rows = t.seat_rates(db, NOW - DAY, NOW, cells=[cell])["rows"]
    prior = next(r for r in rows if r["role"] == "implementer" and r["model"] == "m")
    donor = next(r for r in rows if r["role"] == "helper" and r["model"] == "m")
    assert prior["label"] == "unmeasured" and prior["seat_hours"] == 0
    assert prior["fallback"]["role_ratio"] == pytest.approx(4)
    assert prior["api_usd"]["pooled_mean"]["value"] == pytest.approx(
        4 * donor["api_usd"]["pooled_mean"]["value"])


def test_missing_cell_uses_list_price_times_observed_token_class_mix(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "role")
    call(db, "role", NOW - 7200)
    for token in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"):
        db.execute("INSERT INTO prices(provider,model,token_class,period,context_min,unit,per_tokens,rate) "
                   "VALUES ('opencode-go','new',?,'standard',0,'USD',1,1)", (token,))
    cell = {"role": "implementer", "model": "new", "level": "high",
            "provider": "opencode-go", "account": "go", "band": "under 150K"}
    row = next(r for r in t.seat_rates(db, NOW - DAY, NOW, cells=[cell])["rows"] if r["model"] == "new")
    assert row["label"] == "unmeasured"
    assert row["api_usd"]["pooled_mean"]["value"] == pytest.approx(220 * weight(NOW - 7200) /
                                                                  hours(NOW - 7200, NOW - 3600))
    assert row["fallback"]["role_seat_hours"] == 1


@pytest.mark.parametrize("donor_provider,donor_account", [("opencode-go", "go"), ("openrouter", "main")])
def test_same_seat_fallback_can_use_another_band_or_pool(db, monkeypatch, donor_provider, donor_account):
    t = telemetry()
    mock_fits(monkeypatch, t)
    for sid, role, model, cost in (("donor", "helper", "m", 2),
                                   ("target fleet", "implementer", "other", 8),
                                   ("source fleet", "helper", "other", 2)):
        session(db, sid, role=role, model=model)
        call(db, sid, NOW - 7200, model=model, api=cost, cost=cost,
             provider=donor_provider if sid == "donor" else "opencode-go",
             account=donor_account if sid == "donor" else "go")
    cell = {"role": "implementer", "model": "m", "level": "xhigh",
            "provider": "opencode-go", "account": "go", "band": "over 300K"}
    row = next(r for r in t.seat_rates(db, NOW - DAY, NOW, cells=[cell])["rows"]
               if r["role"] == "implementer" and r["model"] == "m")
    assert row["fallback"]["source_role"] == "helper"
    assert row["fallback"]["source_band"] == "under 150K"
    assert row["label"] == "unmeasured"
    assert row["api_usd"]["pooled_mean"]["value"] > 7.9
    assert row["pool_units"]["pooled_mean"]["value"] == row["api_usd"]["pooled_mean"]["value"]


def test_absent_history_and_list_price_stay_visible_as_unmeasured(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    row = t.seat_rates(db, NOW - DAY, NOW, cells=[{
        "role": "implementer", "model": "new", "level": "high",
        "provider": "opencode-go", "account": "go", "band": "under 150K"}])["rows"][0]
    assert row["label"] == "unmeasured"
    assert row["api_usd"]["pooled_mean"]["value"] is None
    assert row["calls"] == row["seat_hours"] == 0


def fixed_fleet(monkeypatch, t, value=1):
    original = t._rates

    def rates(*args, **kwargs):
        rows, runs = original(*args, **kwargs)
        for row in rows:
            row["pool_units"]["pooled_mean"]["value"] = value
        return rows, runs

    monkeypatch.setattr(t, "_rates", rates)


def test_multiplier_no_evidence_is_one_and_one_week_overwhelms_one_prior_day(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    fixed_fleet(monkeypatch, t)
    empty = t.program_multipliers(db, NOW - 7 * DAY, NOW, programs=["[ap:NEW]"], pools=["ledger:go"])["rows"][0]
    assert empty["m"] == 1 and empty["label"] == "prior"
    for i in range(7):
        session(db, str(i))
        call(db, str(i), NOW - (7 - i) * DAY, api=48, duration=DAY * 1000)
    row = t.program_multipliers(db, NOW - 7 * DAY, NOW)["rows"][0]
    assert row["forecast"] == pytest.approx(sum(hours(NOW - (7 - i) * DAY,
                                                         NOW - (6 - i) * DAY) for i in range(7)))
    assert row["actual"] == pytest.approx(sum(48 * weight(NOW - (7 - i) * DAY) for i in range(7)))
    assert row["k"] == pytest.approx(row["forecast"] / row["weighted_evidence_days"])
    assert row["m"] == pytest.approx((row["actual"] + row["k"]) / (row["forecast"] + row["k"]))
    # The program's 5 effective days exceed its one prior day.
    assert row["weighted_window_days"] > 5
    assert row["m"] > 1.7


@pytest.mark.parametrize("api,bound", [(100000, 4), (0, 0.25)])
def test_multiplier_bounds_and_unadjusted_forecast_are_preserved(db, monkeypatch, api, bound):
    t = telemetry()
    mock_fits(monkeypatch, t)
    fixed_fleet(monkeypatch, t)
    session(db, "p")
    call(db, "p", NOW - 7 * DAY, api=api, duration=7 * DAY * 1000)
    row = t.program_multipliers(db, NOW - 14 * DAY, NOW)["rows"][0]
    assert row["m"] == bound
    assert row["forecast"] == pytest.approx(hours(NOW - 7 * DAY, NOW))
    assert row["forecast"] != row["forecast"] * row["m"]


def test_multiplier_snapshot_storage_is_explicit_additive_and_idempotent(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    result = t.program_multipliers(db, NOW - DAY, NOW, programs=["[ap:NEW]"], pools=["ledger:go"])
    assert db.execute("SELECT count(*) FROM sqlite_master WHERE name='allocator_multiplier_snapshots'").fetchone()[0] == 0
    assert t.store_multiplier_snapshot(db, result)["stored_rows"] == 1
    assert t.store_multiplier_snapshot(db, result)["stored_rows"] == 0
    row = db.execute("SELECT * FROM allocator_multiplier_snapshots").fetchone()
    assert row["actual"] == row["forecast"] == 0
    assert row["m"] == 1
    assert db.execute("SELECT count(*) FROM allocator_multiplier_snapshots").fetchone()[0] == 1


def test_an_hour_of_multiplier_evidence_stays_near_the_fleet(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    fixed_fleet(monkeypatch, t)
    session(db, "hour")
    call(db, "hour", NOW - 3600, api=2)
    row = t.program_multipliers(db, NOW - 14 * DAY, NOW)["rows"][0]
    assert 1 < row["m"] < 1.05
    assert row["weighted_evidence_days"] < 1 / 24


def test_multiplier_keeps_forecast_visible_when_actual_prices_are_incomplete(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "fleet", program="[ap:F]")
    call(db, "fleet", NOW - 7200, api=1)
    session(db, "partial")
    call(db, "partial", NOW - 7200, api=2)
    call(db, "partial", NOW - 3600, index=1, api=None)
    row = next(r for r in t.program_multipliers(db, NOW - DAY, NOW)["rows"] if r["program"] == "[ap:P]")
    assert row["actual"] is None and row["known_actual"] > 0
    assert row["forecast"] > 0 and row["missing_forecast_calls"] == 0
    assert row["missing_actual_calls"] == 1
    assert row["calibration_actual"] == row["calibration_forecast"] == 0
    assert row["label"] == "unmeasured"


def test_repeated_seat_runs_in_one_session_have_one_session_median(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "switch")
    call(db, "switch", NOW - 10800, level="xhigh", api=1)
    call(db, "switch", NOW - 7200, index=1, level="high", api=1)
    call(db, "switch", NOW - 3600, index=2, level="xhigh", api=5)
    row = next(r for r in t.seat_rates(db, NOW - DAY, NOW)["rows"] if r["level"] == "xhigh")
    assert row["sessions"] == 1 and row["runs"] == 2
    assert row["api_usd"]["session_median"]["value"] == 3
    assert row["api_usd"]["session_median"]["sessions"] == 1


def test_pure_figure_readers_make_no_sql_writes(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "one")
    call(db, "one", NOW - 7200)
    db.commit()
    writes = {sqlite3.SQLITE_INSERT, sqlite3.SQLITE_UPDATE, sqlite3.SQLITE_DELETE,
              sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_DROP_TABLE,
              sqlite3.SQLITE_CREATE_VIEW, sqlite3.SQLITE_DROP_VIEW, sqlite3.SQLITE_ALTER_TABLE}
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK)
    for reader in (t.seat_rates, t.seat_speed, t.role_blocks, t.program_multipliers,
                   t.program_daily_costs, t.daily_reserve):
        assert reader(db, NOW - DAY, NOW)["schema"].startswith("allocator-telemetry-")
    db.set_authorizer(None)


def test_daily_program_cost_includes_conductor_share_and_old_costs(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    for sid, role, api in (("conductor", "Conductor", 3), ("worker", "implementer", 7)):
        session(db, sid, role=role)
        call(db, sid, NOW - DAY, api=api)
    row = t.program_daily_costs(db, NOW - 2 * DAY, NOW)["rows"][0]
    assert row["api_usd"]["value"] == row["pool_units"]["value"] == 10
    assert row["conductor_api_usd"]["value"] == 3
    assert row["conductor_share_api_usd"]["value"] == 0.3


def test_reserve_counts_all_outside_program_claude_calls_but_not_quick_programs(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t, fit(0.5))
    for sid, role, program, stamp in (("manager", "Manager", "manager:cc-fixture", None),
                                     ("child", "helper", "job:manager:fixture", None),
                                     ("fork", "fork / forklift", "session:fixture", None),
                                     ("quick", "quick worker", "[ap:Q]", None),
                                     ("stamped quick", "quick worker", None, "[ap:Q]")):
        session(db, sid, role=role, program=program, stamp_program=stamp)
        call(db, sid, NOW - DAY, provider="anthropic", account="personal", api=2)
    session(db, "not Claude", program=None)
    call(db, "not Claude", NOW - DAY, api=100)
    result = t.daily_reserve(db, NOW - 2 * DAY, NOW)
    row = next(r for r in result["rows"] if r["calls"])
    assert row["calls"] == 3 and row["api_usd"]["value"] == 6
    assert row["points"]["value"] == 3 and row["points_against_reserve"]["value"] == -7
    assert row["reserve_points"] == 10
    assert len(result["rows"]) == 3  # Two partial days, one complete UTC day.


def test_reserve_uses_real_quota_fit_and_labels_unknown_account_points(db):
    t = telemetry()
    session(db, "manager", role="Manager", program=None)
    call(db, "manager", NOW - 7200, provider="anthropic", account="personal", api=10)
    for i, (at, used) in enumerate(((NOW - 7500, 0), (NOW - 3500, 2))):
        db.execute("INSERT INTO quota_readings(id,observed_at,provider,account,window,used_percent,status) "
                   "VALUES (?,?,'claude','personal','weekly',?,'ok')", (str(i), at, used))
    row = next(r for r in t.daily_reserve(db, NOW - DAY, NOW)["rows"] if r["calls"])
    assert row["points"]["value"] == pytest.approx(2)
    session(db, "unbound", role="Manager", program=None)
    call(db, "unbound", NOW - 3000, provider="anthropic", account=None, api=5)
    row = next(r for r in t.daily_reserve(db, NOW - DAY, NOW)["rows"] if r["calls"])
    assert row["points"]["value"] is None and row["label"] == "unmeasured"
    assert row["points"]["known_subtotal"] == 2
    assert row["api_usd"]["value"] == 15


def test_missing_price_does_not_turn_into_zero_and_thin_rate_is_visible(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t)
    session(db, "thin")
    call(db, "thin", NOW - 7200, duration=100, api=1)
    session(db, "missing")
    call(db, "missing", NOW - 7200, api=None)
    report = t.seat_rates(db, NOW - DAY, NOW)
    row = report["rows"][0]
    assert row["pool_units"]["pooled_mean"]["value"] > 10000
    assert row["pool_units"]["pooled_mean"]["calls"] == 1
    assert row["calls"] == 2
    daily = t.program_daily_costs(db, NOW - DAY, NOW)["rows"][0]
    assert daily["api_usd"]["value"] is None and daily["api_usd"]["known_subtotal"] == 1


def test_text_keeps_known_spend_visible_when_some_calls_are_unpriced(db, monkeypatch):
    t = telemetry()
    mock_fits(monkeypatch, t, fit())
    for sid, api in (("priced", 2), ("missing", None)):
        session(db, sid, program=None)
        call(db, sid, NOW - 7200, provider="anthropic", account="personal", api=api)
    text = t._render(t.daily_reserve(db, NOW - DAY, NOW), "reserve")
    assert "known API USD 2" in text
    assert "known points 0.1" in text
    assert "1 calls without dollar prices" in text


@pytest.mark.parametrize("figure", ["rates", "speed", "multipliers", "costs", "reserve", "blocks"])
def test_cli_wiring_is_read_only_and_additive(db, monkeypatch, capsys, tmp_path, figure):
    t = telemetry()
    mock_fits(monkeypatch, t)
    import oc_allocator
    import usage_db_store
    session(db, "one")
    call(db, "one", NOW - 7200)
    db.commit()
    path = db.execute("PRAGMA database_list").fetchone()[2]
    before = list(db.iterdump())
    monkeypatch.setattr(usage_db_store, "connect", lambda *_: pytest.fail("Telemetry must not migrate the ledger"))
    assert oc_allocator.main(["telemetry", figure, "--json", "--db", path,
                              "--since", "14d", "--until", "2026-11-16T12:00:00Z"]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["schema"] == f"allocator-telemetry-{figure}/1"
    assert list(db.iterdump()) == before
    assert oc_allocator.main(["telemetry", figure, "--db", path,
                              "--since", "14d", "--until", "2026-11-16T12:00:00Z"]) == 0
    assert "ALLOCATOR TELEMETRY" in capsys.readouterr().out


def test_cli_missing_database_never_creates_it_and_bad_window_is_reported(tmp_path, capsys):
    telemetry()
    import oc_allocator
    path = tmp_path / "missing.sqlite"
    assert oc_allocator.main(["telemetry", "rates", "--db", str(path)]) == 2
    assert not path.exists()
    assert oc_allocator.main(["telemetry", "rates", "--db", str(path), "--until", "bad"]) == 2
    assert "telemetry:" in capsys.readouterr().err
