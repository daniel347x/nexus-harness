"""Targeted contract tests for read-only v7 allocator_telemetry (Unit 6 A2).

Uses real v7 usage_db_store SQLite schemas under tmp_path and isolated registry
paths only: zero live stores, zero OC_USAGE_DB overrides, zero fake sys.modules.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import allocator_telemetry as t
import oc_allocator
import oc_subscriptions
from usage_db_store import DEFAULT_DB, connect, upsert_call, upsert_session

DAY = 86400
NOW = datetime(2026, 11, 16, 12, tzinfo=timezone.utc).timestamp()


@pytest.fixture(autouse=True)
def _isolated_registry(tmp_path, monkeypatch):
    """Never read live ~/.config/opencode-companion/subscriptions.json in tests."""
    monkeypatch.setattr(
        oc_subscriptions,
        "DEFAULT_REGISTRY",
        str(tmp_path / "absent-subscriptions.json"),
    )


@pytest.fixture
def db(tmp_path):
    connection = connect(tmp_path / "usage.sqlite")
    yield connection
    connection.close()


def session(
    db,
    sid,
    role="implementer",
    program="[ap:P]",
    model="m",
    level="xhigh",
    attribution_kind="program",
    **extra,
):
    row = {
        "id": sid,
        "seat_role": role,
        "program_root": program,
        "model": model,
        "thinking_level": level,
        "attribution": "Room session record" if program else "not recorded",
        "attribution_kind": attribution_kind if program is not None else "unattributed",
        **extra,
    }
    upsert_session(db, row)


def call(
    db,
    sid,
    at,
    *,
    index=0,
    model="m",
    level="xhigh",
    provider="opencode-go",
    account="go",
    api=1,
    cost=None,
    duration=3600000,
    streamed=20000,
    first=1000,
    output=100,
    reasoning=20,
    context=100000,
    known=1,
    error=None,
    source="opencode",
):
    upsert_call(
        db,
        {
            "id": f"{sid}:{index}",
            "session_id": sid,
            "timestamp": at,
            "model": model,
            "thinking_level": level,
            "provider": provider,
            "billing_account": account,
            "api_proxy_usd": api,
            "source_cost_usd": cost,
            "glm_credits": cost,
            "duration_ms": duration,
            "streamed_duration_ms": streamed,
            "first_output_ms": first,
            "output": output,
            "reasoning": reasoning,
            "input_uncached": 100,
            "cache_read": 0,
            "cache_write": 0,
            "context_tokens": context,
            "usage_known": known,
            "error_code": error,
            "source": source,
        },
    )


def fit(provider="claude", native="anthropic", account="personal", window="weekly", slope=0.05):
    return {
        (native, account): {
            "provider": provider,
            "account": account,
            "window": window,
            "points_per_api_proxy_usd": slope,
            "intervals": [{}],
            "rmse_points": 0.1,
        }
    }


def mock_fits(monkeypatch, values=None):
    monkeypatch.setattr(t, "quota_fits", lambda *_: list((values or {}).values()))


def weight(at, until=NOW):
    return 0.5 ** ((until - at) / (7 * DAY))


def hours(start, end, until=NOW):
    decay = math.log(2) / (7 * DAY)
    return (weight(end, until) - weight(start, until)) / decay / 3600


def fixed_fleet(monkeypatch, value=1):
    original = t._rates

    def rates(*args, **kwargs):
        rows, runs = original(*args, **kwargs)
        for row in rows:
            row["pool_units"]["pooled_mean"]["value"] = value
        return rows, runs

    monkeypatch.setattr(t, "_rates", rates)


# ---------------------------------------------------------------------------
# Required contract red tests (13-s13-QFVTLP.md:156)
# ---------------------------------------------------------------------------


def test_missing_rate_not_known_no_donor_fallback(db, monkeypatch):
    """Missing seat rates report label='not known' and value=None; zero donor-role or list-price synthesis."""
    assert not hasattr(t, "_fallback")
    mock_fits(monkeypatch)
    for sid, role, model, cost in (
        ("donor", "helper", "m", 2),
        ("target-fleet", "implementer", "other", 8),
        ("source-fleet", "helper", "other", 2),
    ):
        session(db, sid, role=role, model=model)
        call(db, sid, NOW - 7200, model=model, api=cost)
    for token in ("input_uncached", "cache_read", "cache_write", "output", "reasoning"):
        db.execute(
            "INSERT INTO prices(provider,model,token_class,period,context_min,unit,per_tokens,rate) "
            "VALUES ('opencode-go','new',?,'standard',0,'USD',1,1)",
            (token,),
        )
    cells = [
        {
            "role": "implementer",
            "model": "m",
            "level": "xhigh",
            "provider": "opencode-go",
            "account": "go",
            "band": "under 150K",
        },
        {
            "role": "implementer",
            "model": "new",
            "level": "high",
            "provider": "opencode-go",
            "account": "go",
            "band": "under 150K",
        },
    ]
    report = t.seat_rates(db, NOW - DAY, NOW, cells=cells)
    rows = report["rows"]
    for model in ("m", "new"):
        missing = next(r for r in rows if r["role"] == "implementer" and r["model"] == model)
        assert missing["label"] == "not known"
        assert missing["api_usd"]["pooled_mean"]["value"] is None
        assert missing["api_usd"]["pooled_mean"]["label"] == "not known"
        assert missing["pool_units"]["pooled_mean"]["value"] is None
        assert missing["pool_units"]["pooled_mean"]["label"] == "not known"
        assert "fallback" not in missing
        assert missing["calls"] == 0 and missing["seat_hours"] == 0


def test_no_ledger_kind_or_stamp_fallback(db, monkeypatch):
    """Reads v7 sessions/session_rows directly without programs.kind and raises loudly if session_rows is absent."""
    mock_fits(monkeypatch)
    prog_cols = {row[1] for row in db.execute("PRAGMA table_info(programs)").fetchall()}
    assert "kind" not in prog_cols

    db.execute(
        "INSERT INTO programs(id, name, attribution, unit_kind, owner_ref) VALUES (?,?,?,?,?)",
        ("[ap:P1]", "Program 1", "Room program record", "program", "[ap:P1]"),
    )
    session(db, "s-prog", role="implementer", program="[ap:P1]", attribution_kind="program", stamp_row="IMPL.primary")
    call(db, "s-prog", NOW - 7200)
    session(db, "s-mgr", role="Manager", program="manager:cc-1", attribution_kind="manager")
    call(db, "s-mgr", NOW - 7200)
    session(db, "s-unattr", role=None, program=None, attribution_kind=None)
    call(db, "s-unattr", NOW - 7200)

    rows = {r["session_id"]: r for r in t._rows(db, NOW - DAY, NOW)}
    assert rows["s-prog"]["program"] == "[ap:P1]"
    assert rows["s-prog"]["row_code"] == "IMPL.primary"
    assert rows["s-mgr"]["program"] == "not recorded"
    assert rows["s-unattr"]["program"] == "not recorded"
    assert rows["s-unattr"]["role"] == "not recorded"
    assert rows["s-unattr"]["row_code"] == "not recorded"

    # Drop declared v7 view: both _rows and role_blocks must fail loudly with OperationalError (zero stamp_row fallback).
    db.execute("DROP VIEW session_rows")
    with pytest.raises(sqlite3.OperationalError):
        t._rows(db, NOW - DAY, NOW)
    with pytest.raises(sqlite3.OperationalError):
        t.role_blocks(db, NOW - DAY, NOW)


def test_no_pricing_bootstrap_program_demand_or_private_snapshot_table(db, monkeypatch, capsys):
    """Deleted demand/bootstrap/snapshot surfaces stay absent, no private table is created, and OC_USAGE_DB is ignored."""
    mock_fits(monkeypatch)
    for deleted in (
        "pricing_bootstrap",
        "program_demand",
        "derive_demand_language",
        "_demand_state_inputs",
        "store_multiplier_snapshot",
        "prepare_snapshot",
        "BLOCKS",
        "role_block",
        "role_reading",
        "program_of_row",
    ):
        assert not hasattr(t, deleted), f"deleted symbol still present: {deleted}"

    session(db, "one")
    call(db, "one", NOW - 7200)
    rates = t.seat_rates(db, NOW - DAY, NOW)
    assert "bootstrap" not in rates
    t.program_multipliers(db, NOW - DAY, NOW)
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert "allocator_multiplier_snapshots" not in tables

    # Removed CLI figures are rejected cleanly.
    for removed_figure in ("demand", "reserve"):
        with pytest.raises(SystemExit) as exc_info:
            oc_allocator.main(["telemetry", removed_figure])
        assert exc_info.value.code == 2
        capsys.readouterr()

    # OC_USAGE_DB env override is gone: --db defaults strictly to usage_db_store.DEFAULT_DB.
    monkeypatch.setenv("OC_USAGE_DB", "/tmp/should-be-ignored.sqlite")
    import argparse

    parser = argparse.ArgumentParser()
    verbs = parser.add_subparsers(dest="verb", required=True)
    t.add_verb(verbs, lambda _p: None)
    parsed = parser.parse_args(["telemetry", "rates"])
    assert parsed.db == str(DEFAULT_DB)


def test_no_tap_effort_inference_main_account_default_or_daily_reserve(db, monkeypatch):
    """Zero tap_observations/session effort inference, zero 'main' account default, and daily_reserve deleted."""
    assert not hasattr(t, "daily_reserve")

    # Effort inference check: calls.thinking_level=None stays 'not recorded' and 'default' stays 'default',
    # ignoring both tap_observations and sessions.thinking_level.
    session(db, "null-level", level="xhigh")
    call(db, "null-level", NOW - 7200, level=None)
    db.execute(
        "INSERT INTO tap_observations(id,matched_call,payload) VALUES (?,?,?)",
        ("tap-null", "null-level:0", json.dumps({"reasoning": {"effort": "max"}})),
    )
    session(db, "default-level", level="xhigh")
    call(db, "default-level", NOW - 7200, level="default")
    db.execute(
        "INSERT INTO tap_observations(id,matched_call,payload) VALUES (?,?,?)",
        ("tap-default", "default-level:0", json.dumps({"reasoning": {"effort": "max"}})),
    )
    session(db, "explicit-level", level="max")
    call(db, "explicit-level", NOW - 7200, level="high")

    # Null billing_account check for zai-coding-plan and kimi-code-plan-global: never defaulted to 'main'.
    mock_fits(
        monkeypatch,
        fit(provider="kimi", native="kimi-code-plan-global", account="main", window="monthly", slope=2.0),
    )
    session(db, "zai-null")
    call(db, "zai-null", NOW - 7200, provider="zai-coding-plan", account=None, api=5, cost=3)
    session(db, "kimi-null")
    call(db, "kimi-null", NOW - 7200, provider="kimi-code-plan-global", account=None, api=5)
    session(db, "kimi-main")
    call(db, "kimi-main", NOW - 7200, provider="kimi-code-plan-global", account="main", api=5)

    rows = {r["session_id"]: r for r in t._priced(t._rows(db, NOW - DAY, NOW), t._pool_fits(t.quota_fits(db, NOW - DAY, NOW)))}
    assert rows["null-level"]["level"] == "not recorded"
    assert rows["null-level"]["level_basis"] == "not recorded"
    assert rows["default-level"]["level"] == "default"
    assert rows["default-level"]["level_basis"] == "call"
    assert rows["explicit-level"]["level"] == "high"
    assert rows["explicit-level"]["level_basis"] == "call"

    assert rows["zai-null"]["pool"] == "zai:not recorded"
    assert rows["zai-null"]["unit"] == "credits"
    assert rows["kimi-null"]["pool"] == "kimi:not recorded"
    assert rows["kimi-null"]["cost"] is None
    assert rows["kimi-main"]["pool"] == "kimi:main"
    assert rows["kimi-main"]["cost"] == pytest.approx(10.0)

    rates = t.seat_rates(db, NOW - DAY, NOW)
    assert rates["unresolved_level_calls"] == 1
    assert "max" not in {r["level"] for r in rates["rows"]}
    assert "xhigh" not in {r["level"] for r in rates["rows"] if r["provider"] == "opencode-go"}


# ---------------------------------------------------------------------------
# Surviving figure & registry contract tests
# ---------------------------------------------------------------------------


def test_seat_key_round_trip_and_fast_is_distinct():
    for model, level in (("gpt-6.1-sol-fast", "xhigh"), ("gpt-6.1-sol", "max"), ("k3.1-pro", "high")):
        assert t.seat_key(t.seat_key(model, level)) == (model, level)
    assert t.seat_key("gpt-6.1-sol-fast", "xhigh") != t.seat_key("gpt-6.1-sol", "xhigh")
    with pytest.raises(ValueError):
        t.seat_key("not a model", "high")
    with pytest.raises(ValueError):
        t.seat_key("no level")


def test_ledger_accounts_absent_returns_no_registry_and_malformed_raises(db, tmp_path, monkeypatch, capsys):
    """Absent subscriptions.json returns ({}, 'no_registry'); valid registry resolves exact ledger ids; bad registry raises."""
    mock_fits(monkeypatch)
    assert t._ledger_accounts() == ({}, "no_registry")
    assert t.seat_rates(db, NOW - DAY, NOW)["registry_status"] == "no_registry"

    # Valid v7 subscriptions.json (only settings.providers allowed for ledger accounts).
    registry = tmp_path / "subscriptions.json"
    entries = [
        {
            "provider": "ledger",
            "label": label,
            "credentials": [{"kind": "ledger"}],
            "settings": {"providers": providers},
        }
        for label, providers in (
            ("goat", ["commandcode", "shared"]),
            ("max", ["ollama-cloud", "shared"]),
            ("go", ["opencode-go"]),
        )
    ]
    registry.write_text(json.dumps({"schemaVersion": 1, "accounts": entries}), encoding="utf-8")
    monkeypatch.setattr(oc_subscriptions, "DEFAULT_REGISTRY", str(registry))

    providers_map, status = t._ledger_accounts()
    assert status == "ok"
    assert providers_map["commandcode"] == {"goat": "ledger:goat"}
    assert providers_map["shared"] == {"goat": "ledger:goat", "max": "ledger:max"}

    samples = [
        ("commandcode", "goat", 2),
        ("ollama-cloud", "max", 3),
        ("shared", "goat", 4),
        ("shared", "max", 5),
        ("commandcode", None, 6),
        ("opencode-go", "go", 7),
    ]
    for i, (provider, account, api) in enumerate(samples):
        session(db, f"ledger-{i}")
        call(db, f"ledger-{i}", NOW - 7200, provider=provider, account=account, api=api, cost=0.01)
    rows = t._priced(t._rows(db, NOW - DAY, NOW), {})
    for row, (provider, account, api) in zip(rows, samples):
        expected_pool = f"ledger:{account or 'not recorded'}"
        assert row["pool"] == expected_pool
        assert row["unit"] == "usd"
        assert row["cost"] == api
    rates = t.seat_rates(db, NOW - DAY, NOW)
    assert rates["registry_status"] == "ok"
    assert {r["pool"] for r in rates["rows"]} == {
        "ledger:goat",
        "ledger:max",
        "ledger:go",
        "ledger:not recorded",
    }
    assert db.execute("SELECT billing_account FROM calls WHERE id='ledger-4:0'").fetchone()[0] is None
    assert t._pool("shared", "ledger:max") == ("ledger:max", "usd")
    assert t._pool("shared", None) == ("ledger:not recorded", "usd")

    # Malformed or unreadable registry must raise loudly (never swallowed into {}) and fail CLI with exit 2.
    registry.write_text("{bad json", encoding="utf-8")
    with pytest.raises(oc_subscriptions.RegistryError):
        t._ledger_accounts()
    unreadable_dir = tmp_path / "dir-not-file"
    unreadable_dir.mkdir()
    monkeypatch.setattr(oc_subscriptions, "DEFAULT_REGISTRY", str(unreadable_dir))
    with pytest.raises((oc_subscriptions.RegistryError, OSError)):
        t._ledger_accounts()
    monkeypatch.setattr(oc_subscriptions, "DEFAULT_REGISTRY", str(registry))
    db.commit()
    db_path = db.execute("PRAGMA database_list").fetchone()[2]
    assert oc_allocator.main(["telemetry", "rates", "--db", db_path, "--since", "14d", "--until", "2026-11-16T12:00:00Z"]) == 2
    assert "telemetry:" in capsys.readouterr().err


def test_role_blocks_reports_raw_recorded_pairs_without_meta_inference(db):
    """role_blocks reports raw (seat_role, row_code) counts with absent values as 'not recorded' and zero inference."""
    session(db, "s1", role="implementer", stamp_row="IMPL.primary")
    call(db, "s1", NOW - 7200)
    call(db, "s1", NOW - 3600, index=1)
    session(db, "s2", role="quick worker", stamp_row="AUDIT_IMPL.findings", title="Conductor lookalike")
    call(db, "s2", NOW - 7200)
    session(db, "s3", role="step down implementer", stamp_row=None)
    call(db, "s3", NOW - 7200)
    session(db, "s4", role=None, stamp_row=None)
    call(db, "s4", NOW - 7200)
    session(db, "s5-idle", role="future role", stamp_row="CUSTOM.row")

    report = t.role_blocks(db, NOW - DAY, NOW)
    assert report["schema"] == "allocator-telemetry-blocks/1"
    assert "blocks" not in report
    by_pair = {(r["role"], r["row_code"]): r for r in report["rows"]}
    assert set(by_pair) == {
        ("implementer", "IMPL.primary"),
        ("quick worker", "AUDIT_IMPL.findings"),
        ("step down implementer", "not recorded"),
        ("not recorded", "not recorded"),
        ("future role", "CUSTOM.row"),
    }
    assert by_pair[("implementer", "IMPL.primary")]["calls"] == 2
    assert by_pair[("implementer", "IMPL.primary")]["sessions"] == 1
    assert by_pair[("future role", "CUSTOM.row")]["calls"] == 0
    assert by_pair[("future role", "CUSTOM.row")]["sessions"] == 0
    for row in report["rows"]:
        assert "derived" not in row
        assert "block" not in row
        assert "mapping" not in row


def test_pooled_mean_beside_session_median_counts_waiting_hours(db, monkeypatch):
    mock_fits(monkeypatch)
    for sid, duration, cost in (("short", 3600000, 10), ("long", 36000000, 10), ("tiny", 3600000, 10)):
        session(db, sid)
        call(db, sid, NOW - 12 * 3600, duration=duration, api=cost)
    row = t.seat_rates(db, NOW - DAY, NOW)["rows"][0]
    expected = 30 * weight(NOW - 12 * 3600) / (
        2 * hours(NOW - 12 * 3600, NOW - 11 * 3600) + hours(NOW - 12 * 3600, NOW - 2 * 3600)
    )
    assert row["api_usd"]["pooled_mean"]["value"] == pytest.approx(expected)
    assert row["api_usd"]["session_median"]["value"] == 10
    assert row["seat_hours"] == 12
    assert row["sessions"] == 3 and row["calls"] == 3
    assert row["label"] == "measured"


def test_recency_half_life_weights_cost_and_exact_hour_exposure(db, monkeypatch):
    mock_fits(monkeypatch)
    for sid, at, cost in (("old", NOW - 8 * DAY, 10), ("new", NOW - DAY, 2)):
        session(db, sid)
        call(db, sid, at, api=cost)
    row = t.seat_rates(db, NOW - 14 * DAY, NOW)["rows"][0]
    assert weight(NOW - 8 * DAY) / weight(NOW - DAY) == pytest.approx(0.5)
    assert row["api_usd"]["pooled_mean"]["value"] == pytest.approx(
        (10 * weight(NOW - 8 * DAY) + 2 * weight(NOW - DAY))
        / (hours(NOW - 8 * DAY, NOW - 8 * DAY + 3600) + hours(NOW - DAY, NOW - DAY + 3600))
    )
    assert row["api_usd"]["recency_weighted_session_median"]["value"] == 2


def test_conductor_rate_uses_post_rewrite_rows_only_without_a_sample_gate(db, monkeypatch):
    mock_fits(monkeypatch)
    cutoff = t.PRELOAD_REWRITE_AT
    session(db, "c", role="Conductor")
    call(db, "c", cutoff - 3600, index=0, api=999)
    call(db, "c", cutoff, index=1, api=2)
    row = t.seat_rates(db, cutoff - DAY, cutoff + 3600)["rows"][0]
    assert row["calls"] == 1 and row["seat_hours"] == 1
    assert row["api_usd"]["session_median"]["value"] == 2
    assert row["label"] == "measured"


def test_repeated_seat_runs_in_one_session_have_one_session_median(db, monkeypatch):
    mock_fits(monkeypatch)
    session(db, "switch")
    call(db, "switch", NOW - 10800, level="xhigh", api=1)
    call(db, "switch", NOW - 7200, index=1, level="high", api=1)
    call(db, "switch", NOW - 3600, index=2, level="xhigh", api=5)
    row = next(r for r in t.seat_rates(db, NOW - DAY, NOW)["rows"] if r["level"] == "xhigh")
    assert row["sessions"] == 1 and row["runs"] == 2
    assert row["api_usd"]["session_median"]["value"] == 3
    assert row["api_usd"]["session_median"]["sessions"] == 1


def test_rate_pool_currency_uses_fits_credits_and_source_dollars(db, monkeypatch):
    mock_fits(monkeypatch, fit())
    for sid, provider, account in (
        ("claude", "anthropic", "personal"),
        ("glm", "zai-coding-plan", "main"),
        ("or", "openrouter", "main"),
    ):
        session(db, sid)
        call(db, sid, NOW - 7200, provider=provider, account=account, api=10, cost=2)
    rows = {r["pool"]: r for r in t.seat_rates(db, NOW - DAY, NOW)["rows"]}
    assert rows["claude:personal"]["pool_units"]["session_median"]["value"] == 0.5
    assert rows["zai:main"]["unit"] == "credits"
    assert rows["zai:main"]["pool_units"]["session_median"]["value"] == 2
    assert rows["openrouter:main"]["pool_units"]["session_median"]["value"] == 2
    assert rows["openrouter:main"]["api_usd"]["session_median"]["value"] == 10


def timed_hour(db, sid, model, at, *, duration, count=10, role="implementer", source="opencode"):
    session(db, sid, role=role, model=model)
    for i in range(count):
        call(
            db,
            sid,
            at + i,
            index=i,
            model=model,
            duration=0,
            streamed=duration,
            first=0,
            output=100,
            reasoning=0,
            source=source,
        )


def test_speed_pairs_dated_clock_hours_not_pooled_days(db):
    start = NOW - 3 * DAY
    timed_hour(db, "a common", "a", start, duration=10000)
    timed_hour(db, "b common", "b", start, duration=5000)
    timed_hour(db, "a old", "a", start + DAY, duration=1000, count=100)
    timed_hour(db, "b late", "b", start + 2 * DAY, duration=100000, count=100)
    result = t.seat_speed(db, NOW - 4 * DAY, NOW)
    pair = result["pairs"][0]
    assert pair["matched_hours"] == 1
    assert pair["right_over_left_stream_ratio"] == 2
    assert pair["left"]["calls"] == pair["right"]["calls"] == 10


def test_speed_requires_ten_timed_calls_for_each_seat_and_same_role(db):
    timed_hour(db, "a", "a", NOW - DAY, duration=10000)
    timed_hour(db, "b", "b", NOW - DAY, duration=5000, count=9)
    timed_hour(db, "c", "c", NOW - DAY, duration=5000, role="helper")
    assert t.seat_speed(db, NOW - 2 * DAY, NOW)["pairs"] == []


def test_speed_leg_wall_keeps_idle_and_native_output_is_not_doubled(db):
    session(db, "claude", role="implementer", program=None)
    call(
        db,
        "claude",
        NOW - 7200,
        provider="anthropic",
        output=100,
        reasoning=None,
        duration=None,
        streamed=None,
        source="claude",
    )
    call(
        db,
        "claude",
        NOW - 3600,
        index=1,
        provider="anthropic",
        output=50,
        reasoning=None,
        duration=1000,
        streamed=1000,
        first=None,
        source="claude",
    )
    result = t.seat_speed(db, NOW - DAY, NOW)
    assert result["legs"][0]["wall_seconds"] == 3600
    assert result["legs"][0]["generated_tokens"] == 150
    assert result["coverage"][0]["untimed_calls"] == 1
    assert result["coverage"][0]["timed_calls"] == 1
    assert result["coverage"][0]["first_output_unknown_calls"] == 1


def test_multiplier_no_evidence_is_one_and_one_week_overwhelms_one_prior_day(db, monkeypatch):
    mock_fits(monkeypatch)
    fixed_fleet(monkeypatch)
    empty = t.program_multipliers(db, NOW - 7 * DAY, NOW, programs=["[ap:NEW]"], pools=["ledger:go"])["rows"][0]
    assert empty["m"] == 1 and empty["label"] == "prior"
    for i in range(7):
        session(db, str(i))
        call(db, str(i), NOW - (7 - i) * DAY, api=48, duration=DAY * 1000)
    row = t.program_multipliers(db, NOW - 7 * DAY, NOW)["rows"][0]
    assert row["forecast"] == pytest.approx(
        sum(hours(NOW - (7 - i) * DAY, NOW - (6 - i) * DAY) for i in range(7))
    )
    assert row["actual"] == pytest.approx(sum(48 * weight(NOW - (7 - i) * DAY) for i in range(7)))
    assert row["k"] == pytest.approx(row["forecast"] / row["weighted_evidence_days"])
    assert row["m"] == pytest.approx((row["actual"] + row["k"]) / (row["forecast"] + row["k"]))
    assert row["weighted_window_days"] > 5
    assert row["m"] > 1.7


@pytest.mark.parametrize("api,bound", [(100000, 4), (0, 0.25)])
def test_multiplier_bounds_and_unadjusted_forecast_are_preserved(db, monkeypatch, api, bound):
    mock_fits(monkeypatch)
    fixed_fleet(monkeypatch)
    session(db, "p")
    call(db, "p", NOW - 7 * DAY, api=api, duration=7 * DAY * 1000)
    row = t.program_multipliers(db, NOW - 14 * DAY, NOW)["rows"][0]
    assert row["m"] == bound
    assert row["forecast"] == pytest.approx(hours(NOW - 7 * DAY, NOW))
    assert row["forecast"] != row["forecast"] * row["m"]


def test_multiplier_keeps_forecast_visible_when_actual_prices_are_incomplete(db, monkeypatch):
    mock_fits(monkeypatch)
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
    assert row["label"] == "not known"


def test_daily_program_cost_includes_conductor_share_and_excludes_non_programs(db, monkeypatch):
    mock_fits(monkeypatch)
    for sid, role, api in (("conductor", "Conductor", 3), ("worker", "implementer", 7)):
        session(db, sid, role=role)
        call(db, sid, NOW - DAY, api=api)
    session(db, "mgr", role="Manager", program="manager:cc-1", attribution_kind="manager")
    call(db, "mgr", NOW - DAY, api=50)
    session(db, "unattr", role="helper", program=None)
    call(db, "unattr", NOW - DAY, api=50)

    rows = t.program_daily_costs(db, NOW - 2 * DAY, NOW)["rows"]
    assert len(rows) == 1
    row = rows[0]
    assert row["program"] == "[ap:P]"
    assert row["api_usd"]["value"] == row["pool_units"]["value"] == 10
    assert row["conductor_api_usd"]["value"] == 3
    assert row["conductor_share_api_usd"]["value"] == 0.3


def test_missing_price_does_not_turn_into_zero_and_text_reports_known_subtotal(db, monkeypatch):
    mock_fits(monkeypatch)
    session(db, "thin")
    call(db, "thin", NOW - 7200, duration=100, api=1)
    session(db, "missing")
    call(db, "missing", NOW - 7200, api=None)
    report = t.seat_rates(db, NOW - DAY, NOW)
    row = report["rows"][0]
    assert row["pool_units"]["pooled_mean"]["value"] > 10000
    assert row["pool_units"]["pooled_mean"]["calls"] == 1
    assert row["calls"] == 2
    costs = t.program_daily_costs(db, NOW - DAY, NOW)
    daily = costs["rows"][0]
    assert daily["api_usd"]["value"] is None
    assert daily["api_usd"]["label"] == "not known"
    assert daily["api_usd"]["known_subtotal"] == 1
    text = t._render(costs, "costs")
    assert "known API USD 1" in text
    assert "1 calls without dollar prices" in text


def test_pure_figure_readers_make_no_sql_writes(db, monkeypatch):
    mock_fits(monkeypatch)
    session(db, "one")
    call(db, "one", NOW - 7200)
    db.commit()
    writes = {
        sqlite3.SQLITE_INSERT,
        sqlite3.SQLITE_UPDATE,
        sqlite3.SQLITE_DELETE,
        sqlite3.SQLITE_CREATE_TABLE,
        sqlite3.SQLITE_DROP_TABLE,
        sqlite3.SQLITE_CREATE_VIEW,
        sqlite3.SQLITE_DROP_VIEW,
        sqlite3.SQLITE_ALTER_TABLE,
    }
    db.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action in writes else sqlite3.SQLITE_OK)
    try:
        for reader in (
            t.seat_rates,
            t.seat_speed,
            t.role_blocks,
            t.program_multipliers,
            t.program_daily_costs,
        ):
            assert reader(db, NOW - DAY, NOW)["schema"].startswith("allocator-telemetry-")
    finally:
        db.set_authorizer(None)


@pytest.mark.parametrize("figure", ["rates", "speed", "multipliers", "costs", "blocks"])
def test_cli_wiring_is_read_only_for_all_five_figures(db, monkeypatch, capsys, figure):
    mock_fits(monkeypatch)
    import usage_db_store

    session(db, "one")
    call(db, "one", NOW - 7200)
    db.commit()
    path = db.execute("PRAGMA database_list").fetchone()[2]
    before = list(db.iterdump())
    monkeypatch.setattr(usage_db_store, "connect", lambda *_: pytest.fail("Telemetry must not migrate the ledger"))
    assert oc_allocator.main(
        ["telemetry", figure, "--json", "--db", path, "--since", "14d", "--until", "2026-11-16T12:00:00Z"]
    ) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["schema"] == f"allocator-telemetry-{figure}/1"
    assert list(db.iterdump()) == before
    assert oc_allocator.main(
        ["telemetry", figure, "--db", path, "--since", "14d", "--until", "2026-11-16T12:00:00Z"]
    ) == 0
    assert "ALLOCATOR TELEMETRY" in capsys.readouterr().out


def test_cli_missing_database_never_creates_it_and_bad_window_is_reported(tmp_path, capsys):
    path = tmp_path / "missing.sqlite"
    assert oc_allocator.main(["telemetry", "rates", "--db", str(path)]) == 2
    assert not path.exists()
    assert oc_allocator.main(["telemetry", "rates", "--db", str(path), "--until", "bad"]) == 2
    assert "telemetry:" in capsys.readouterr().err
