"""Agent/seat/context-band rates: session exposure, pool units, fits, speed and CLI shape."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_db  # noqa: E402
import usage_db_report as report  # noqa: E402
from usage_db_store import connect, upsert_call, upsert_session  # noqa: E402


def session(db, sid, agent, seat, provider, model, level="max"):
    upsert_session(db, {"id": sid, "agent": agent, "seat_role": seat, "provider": provider,
                        "model": model, "thinking_level": level})


def call(db, sid, stamp, provider, model, *, level="max", context=100_000, duration=3_600_000,
         output=600, reasoning=400, streamed=21_000, first=1_000, glm=None, api=None,
         source_cost=None, account=None, index=0):
    upsert_call(db, {"id": f"{sid}:{index}", "session_id": sid, "timestamp": stamp,
                     "step_index": index, "provider": provider, "model": model, "thinking_level": level,
                     "usage_known": 1, "context_tokens": context, "output": output, "reasoning": reasoning,
                     "duration_ms": duration, "streamed_duration_ms": streamed, "first_output_ms": first,
                     "glm_credits": glm, "api_proxy_usd": api, "source_cost_usd": source_cost,
                     "billing_account": account})


def fit(provider, account, window, slope, intervals=12, rmse=0.25):
    return {"provider": provider, "account": account, "window": window,
            "points_per_api_proxy_usd": slope, "rmse_points": rmse,
            "intervals": [{"from": index, "to": index + 1} for index in range(intervals)]}


def test_glm_session_quartiles_and_relative_speed(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: [])
    for index, cost in enumerate((1, 2, 3, 4)):
        sid = f"fast-{index}"
        session(db, sid, "quick-glm53sub-flash-max", "implementer", "zai-coding-plan", "glm-5.3-flash")
        call(db, sid, 10_000 + index * 4_000, "zai-coding-plan", "glm-5.3-flash", glm=cost)
    for index in range(2):
        sid = f"slow-{index}"
        session(db, sid, "quick-glm53sub-max", "implementer", "zai-coding-plan", "glm-5.3")
        call(db, sid, 30_000 + index * 4_000, "zai-coding-plan", "glm-5.3", glm=2,
             output=250, reasoning=250)

    result = report.make_rates(db, 0, 100_000)
    fast = next(row for row in result["rows"] if row["agent"] == "quick-glm53sub-flash-max")
    assert fast["band"] == "under 150K"
    assert fast["sessions"] == 4
    assert fast["seat_hours"] == pytest.approx(4)
    assert fast["busy_hours"] == pytest.approx(4)
    assert fast["cost_per_seat_hour"] == {"low": 1.75, "mid": 2.5, "high": 3.25, "n": 4}
    assert fast["cost_per_busy_hour"] == {"low": 1.75, "mid": 2.5, "high": 3.25, "n": 4}
    assert fast["tokens_per_seat_hour"] == 101_000
    assert fast["calls_per_seat_hour"] == 1
    assert fast["speed"] == pytest.approx(50 / 37.5)
    slow = next(row for row in result["rows"] if row["agent"] == "quick-glm53sub-max")
    assert slow["speed"] == pytest.approx(25 / 37.5)

    assert len(result["rates"]) == 2
    solver = next(row for row in result["rates"] if row["agent"] == fast["agent"])
    assert set(solver) == {"agent", "seat", "band", "per_hour", "speed"}
    assert solver["per_hour"] == {"low": 1.75, "mid": 2.5, "high": 3.25}
    assert set(solver["per_hour"]) == {"low", "mid", "high"}


def test_busy_hours_are_the_union_and_seat_hours_keep_idle(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: [])
    session(db, "go", "quick-ds41go-flash", "helper", "opencode-go", "deepseek-v4.1-flash")
    call(db, "go", 0, "opencode-go", "deepseek-v4.1-flash", duration=100_000, api=1, index=0)
    call(db, "go", 50, "opencode-go", "deepseek-v4.1-flash", duration=100_000, api=1, index=1)
    call(db, "go", 300, "opencode-go", "deepseek-v4.1-flash", duration=50_000, api=1, index=2)

    row = report.make_rates(db, 0, 1_000)["rows"][0]
    assert row["seat_hours"] == pytest.approx(350 / 3600)
    assert row["busy_hours"] == pytest.approx(200 / 3600)
    assert row["cost_per_seat_hour"]["mid"] == pytest.approx(3 * 3600 / 350)
    assert row["cost_per_busy_hour"]["mid"] == pytest.approx(3 * 3600 / 200)
    assert row["unit"] == "USD"


def test_meter_fit_and_no_fit_api_fallback(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    fits = [fit("claude", "personal", "weekly", 0.05),
            fit("claude", "work", "weekly", None, intervals=0, rmse=None),
            fit("chatgpt", "personal", "weekly", None, intervals=0, rmse=None)]
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: fits)
    session(db, "claude", "conductor", "Conductor", "anthropic", "claude-opus-5-5", "xhigh")
    call(db, "claude", 0, "anthropic", "claude-opus-5-5", level="xhigh", context=400_000,
         duration=None, streamed=None, first=None, api=10, account="personal", index=0)
    call(db, "claude", 3600, "anthropic", "claude-opus-5-5", level="xhigh", context=400_000,
         duration=None, streamed=None, first=None, api=20, account="personal", index=1)
    session(db, "claude-unfitted", "conductor", "Conductor", "anthropic", "claude-opus-5-5", "xhigh")
    call(db, "claude-unfitted", 0, "anthropic", "claude-opus-5-5", level="xhigh", context=400_000,
         duration=None, streamed=None, first=None, api=30, account="work", index=0)
    call(db, "claude-unfitted", 3600, "anthropic", "claude-opus-5-5", level="xhigh", context=400_000,
         duration=None, streamed=None, first=None, api=30, account="work", index=1)
    session(db, "sol", "quick-sol61-xhigh", "quick worker", "openai", "gpt-6.1-sol", "xhigh")
    call(db, "sol", 0, "openai", "gpt-6.1-sol", level="xhigh", api=100)

    result = report.make_rates(db, 0, 10_000)
    claude = next(row for row in result["rows"] if row["seat"] == "Conductor")
    assert claude["agent"] == "opus55-xhigh"
    assert claude["band"] == "over 300K"
    assert claude["unit"] == "points"
    assert claude["cost_per_seat_hour"]["mid"] == pytest.approx(1.5)
    assert claude["sessions"] == 2
    assert claude["fit_sessions"] == 1
    assert claude["busy_hours"] is None
    assert claude["cost_per_busy_hour"]["n"] == 0
    assert claude["fits"][0]["intervals"] == 12
    assert claude["fits"][0]["rmse_points"] == 0.25
    assert claude["speed"] == 1.0

    sol = next(row for row in result["rows"] if row["agent"] == "quick-sol61-xhigh")
    assert sol["unit"] == "api_proxy_usd"
    assert sol["cost_per_seat_hour"]["mid"] == 100
    assert sol["cost_per_busy_hour"]["mid"] == 100
    assert [row["agent"] for row in result["rates"]] == ["opus55-xhigh"]
    text = report.render_rates(result)
    assert "API-proxy USD (no fit)" in text
    assert "no usable fit; API dollars only" in text


def test_openrouter_dollars_are_the_source_charge(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: [])
    session(db, "or", "quick-ds41-flash", "helper", "openrouter", "deepseek-v4.1-flash")
    call(db, "or", 0, "openrouter", "deepseek-v4.1-flash", api=10, source_cost=1.25)
    row = report.make_rates(db, 0, 10_000)["rows"][0]
    assert row["unit"] == "USD"
    assert row["cost_per_seat_hour"]["mid"] == 1.25


def test_median_context_not_individual_calls_assigns_the_band(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: [])
    session(db, "bands", "quick-ds41go-flash", "helper", "opencode-go", "deepseek-v4.1-flash")
    for index, context in enumerate((100_000, 200_000, 400_000)):
        call(db, "bands", index * 3600, "opencode-go", "deepseek-v4.1-flash",
             context=context, api=1, index=index)
    row = report.make_rates(db, 0, 20_000)["rows"][0]
    assert row["band"] == "150–300K"
    assert row["sessions"] == 1
    assert row["seat_hours"] == 3


def test_post_preload_conductor_split_requires_three_sessions(tmp_path, monkeypatch):
    db = connect(tmp_path / "usage.sqlite")
    monkeypatch.setattr(report, "quota_fits", lambda db, since, until: [
        fit("claude", "personal", "weekly", 0.1)])
    cutoff = report.PRELOAD_REWRITE_AT
    for index, stamp in enumerate((cutoff - 3600, cutoff, cutoff + 3600, cutoff + 7200)):
        sid = f"conductor-{index}"
        session(db, sid, "conductor", "Conductor", "anthropic", "claude-opus-5-5", "xhigh")
        call(db, sid, stamp, "anthropic", "claude-opus-5-5", level="xhigh",
             duration=3_600_000, api=10, account="personal")
    result = report.make_rates(db, cutoff - 86400, cutoff + 86400)
    assert next(row for row in result["rows"] if row["seat"] == "Conductor")["sessions"] == 4
    post = result["conductor_since_preload"]["rows"]
    assert len(post) == 1
    assert post[0]["sessions"] == 3
    assert post[0]["agent"] == "opus55-xhigh"


def test_cli_rates_defaults_to_14_days_and_emits_the_solver_list(tmp_path, monkeypatch, capsys):
    seen = {}
    expected = [{"agent": "a", "seat": "implementer", "band": "under 150K",
                 "per_hour": {"low": 1, "mid": 2, "high": 3}, "speed": 1.0}]

    def fake_rates(db, since, until):
        seen["window"] = until - since
        return {"rates": expected}

    monkeypatch.setattr(oc_usage_db, "make_rates", fake_rates)
    assert oc_usage_db.main(["--db", str(tmp_path / "usage.sqlite"), "rates", "--json"]) == 0
    assert seen["window"] == 14 * 86400
    assert json.loads(capsys.readouterr().out) == expected
