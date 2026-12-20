"""Provider percentage-point regressions through the real parser and admission owner."""
from __future__ import annotations

import pytest

from claude_headless import accounts


def _preflight(usage):
    return {
        "label": "fixture",
        "login": "fixture-identity",
        "login_dir": "/private/fixture",
        "login_scope": "fixture-account/fixture-org",
        "observed_scope": "fixture-account/fixture-org",
        "profile_ok": True,
        "usage": usage,
    }


def _admission(usage):
    return accounts.evaluate_admission_result(
        _preflight(usage), seven_day_limit=0.97, role="worker",
    )


@pytest.mark.parametrize("shape", ["a", "mixed", "b"])
@pytest.mark.parametrize("percent, fraction, admitted", [
    (1.0, 0.01, True),
    (0.6, 0.006, True),
    (0.5, 0.005, True),
    (96.0, 0.96, True),
    (97.0, 0.97, False),
    (0.0, 0.0, True),
    (100.0, 1.0, False),
])
def test_provider_percentage_points_at_parser_and_admission(shape, percent, fraction, admitted):
    usage = {"extra_usage": {"is_enabled": False}}
    if shape in ("a", "mixed"):
        usage.update(seven_day={"utilization": percent}, five_hour=None)
    if shape in ("b", "mixed"):
        usage["limits"] = [{"kind": "weekly_all", "percent": percent}]
    metrics = accounts.parse_usage_metrics(usage)
    assert metrics["seven_day_utilization"] == pytest.approx(fraction)
    assert metrics["max_window_utilization"] == pytest.approx(fraction)
    policy = accounts.subscription_eligibility(metrics, seven_day_limit=0.97, role="worker")
    assert policy["subscription_room"] is admitted
    result = _admission(usage)
    assert result["subscription_room"] is admitted
    assert result["admitted"] is admitted
    assert result["code"] == ("ok" if admitted else "quota_exhausted")


def test_exact_live_one_percent_replay_ignores_precise_field():
    usage = {
        "seven_day": {
            "utilization": 1.0,
            "utilization_precise": 0.6,
            "resets_at": "2026-12-27T07:00:00+00:00",
        },
        "five_hour": None,
        "limits": [
            {"kind": "weekly_all", "percent": 1, "percent_precise": 0.6},
            {"kind": "weekly_scoped", "percent": 0, "percent_precise": 0.0},
        ],
        "extra_usage": {"is_enabled": False},
    }
    metrics = accounts.parse_usage_metrics(usage)
    assert metrics["seven_day_utilization"] == 0.01
    assert metrics["max_window_utilization"] == 0.01
    assert metrics["extra_usage_room"] is False
    result = _admission(usage)
    assert result["admitted"] is True
    assert result["subscription_room"] is True
    assert result["seven_day_utilization"] == 0.01


@pytest.mark.parametrize("other", [
    {"five_hour": {"utilization": 0.6}},
    {"seven_day_scoped": {"utilization": 0.6}},
    {"limits": [
        {"kind": "weekly_all", "percent": 0.5},
        {"kind": "weekly_scoped", "percent": 0.6},
    ]},
])
def test_low_other_windows_are_normalized_before_maximum(other):
    usage = {"seven_day": {"utilization": 0.5}, **other}
    metrics = accounts.parse_usage_metrics(usage)
    assert metrics["seven_day_utilization"] == 0.005
    assert metrics["max_window_utilization"] == 0.006
    assert _admission(usage)["admitted"] is True


@pytest.mark.parametrize("other", [
    {"five_hour": {"utilization": 100.0}},
    {"seven_day_scoped": {"utilization": 100.0}},
    {"limits": [
        {"kind": "weekly_all", "percent": 1.0},
        {"kind": "weekly_scoped", "percent": 100.0},
    ]},
])
def test_genuine_other_window_exhaustion_is_preserved_and_explained(other):
    usage = {"seven_day": {"utilization": 1.0}, "extra_usage": {"is_enabled": False}, **other}
    metrics = accounts.parse_usage_metrics(usage)
    assert metrics["seven_day_utilization"] == 0.01
    assert metrics["max_window_utilization"] == 1.0
    result = _admission(usage)
    assert result["admitted"] is False
    assert result["code"] == "quota_exhausted"
    assert "seven_day=1.0%" in result["reason"]
    assert "max_window=100.0%" in result["reason"]
    assert "and extra usage unavailable" in result["reason"]


@pytest.mark.parametrize("shape", ["a", "other_a", "b"])
@pytest.mark.parametrize("invalid", [True, False, "1", None, -1.0, float("nan"), float("inf")])
def test_invalid_provider_values_retain_existing_handling(shape, invalid):
    usage = {"seven_day": {"utilization": 20.0}}
    if shape == "a":
        usage["seven_day"]["utilization"] = invalid
    elif shape == "other_a":
        usage["five_hour"] = {"utilization": invalid}
    else:
        usage["limits"] = [{"kind": "weekly_all", "percent": invalid}]
    # A null weekly utilization is invalid. Null optional windows/limits are ignored.
    if invalid is None and shape != "a":
        assert accounts.parse_usage_metrics(usage)["seven_day_utilization"] == 0.2
        assert _admission(usage)["admitted"] is True
    else:
        assert accounts.parse_usage_metrics(usage) is None
        assert _admission(usage)["code"] == "quota_not_known"


@pytest.mark.parametrize("usage", [None, [], {}, {"five_hour": {"utilization": 10.0}}])
def test_missing_weekly_metrics_remain_unknown(usage):
    assert accounts.parse_usage_metrics(usage) is None
    assert _admission(usage)["code"] == "quota_not_known"


@pytest.mark.parametrize("shape", ["a", "b"])
def test_no_new_clamping_or_upper_range_policy(shape):
    usage = ({"seven_day": {"utilization": 120.0}} if shape == "a" else
             {"limits": [{"kind": "weekly_all", "percent": 120.0}]})
    metrics = accounts.parse_usage_metrics(usage)
    assert metrics["seven_day_utilization"] == 1.2
    assert metrics["max_window_utilization"] == 1.2
    assert _admission(usage)["code"] == "quota_exhausted"
