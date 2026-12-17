"""Paid subscription credits (Claude extra_usage): pure parsing, rendering, and F1 metrics room."""
from __future__ import annotations

import copy
import json

import pytest

from claude_headless import accounts as claude_accounts
import oc_usage as U
from test_oc_usage import (
    CLAUDE_PAYLOAD,
    NOW,
    _auth_runner_for,
    _bound_fetch,
    _profile,
    _write_claude_folder,
    _write_claude_registry,
)
from engine.login import schema as login_schema
from engine.store import Store

RAW_EXTRA = {
    "is_enabled": True,
    "monthly_limit": 4000,
    "used_credits": 0.0,
    "utilization": None,
    "currency": "USD",
    "decimal_places": 2,
    "disabled_reason": None,
    "user_disabled": False,
    "spend_limit_reached": False,
    "credits_ever_enabled": True,
    "daily": None,
    "weekly": None,
}


def test_primary_reader_keeps_spend_cap_separate_from_missing_prepaid_balance(tmp_path):
    folder = _write_claude_folder(tmp_path / ".claude-third", "tok-third")
    reg_path = _write_claude_registry(tmp_path, {"third": ("third@example.test", folder, "acct-3/org-3")})
    payload = copy.deepcopy(CLAUDE_PAYLOAD)
    payload["extra_usage"] = RAW_EXTRA
    payload["spend"] = {"balance": None, "limit": {"amount_minor": 4000, "currency": "USD", "exponent": 2}}
    payload["limits"][0]["percent"] = 101

    fetch = _bound_fetch(
        {"tok-third": _profile("third@example.test", "acct-3", "org-3")},
        {"tok-third": (200, payload)},
    )
    runner = _auth_runner_for({str(folder): "third@example.test"})
    store = Store.memory()
    login_schema.ensure(store)

    result = U.account_usage("third", fetch=fetch, now=NOW, registry_path=reg_path, store=store, auth_runner=runner)
    assert result["ok"] is True and result["extra_usage_enabled"] is True
    extra = result["extra_usage"]
    assert extra["monthly_limit"] == 4000 and extra["used_credits"] == 0
    assert extra["monthly_remaining"] == 4000 and extra["prepaid_balance"] is None
    assert extra["utilization"] is None and result["windows"][0]["percent"] == 101
    text = "\n".join(U.render(result, None))
    assert "extra usage: on" in text and "headroom USD 40.00" in text
    assert "used USD 0.00 of USD 40.00" in text and "prepaid balance unknown" in text
    assert "tok-third" not in text and "tok-third" not in json.dumps(result)
    store.close()


def test_extra_usage_rejects_booleans_and_preserves_prepaid_balance_when_reported():
    parsed_bool = U._claude_extra_usage({
        "extra_usage": {"is_enabled": True, "monthly_limit": True, "used_credits": False},
        "spend": {"balance": {"amount_minor": True, "currency": "USD", "exponent": 2}},
    })
    assert parsed_bool["monthly_limit"] is None
    assert parsed_bool["used_credits"] is None
    assert parsed_bool["monthly_remaining"] is None
    assert parsed_bool["prepaid_balance"] is None
    assert "headroom unknown" in U._extra_usage_line(parsed_bool)

    parsed_bal = U._claude_extra_usage({
        "extra_usage": {**RAW_EXTRA, "used_credits": 1250},
        "spend": {"balance": {"amount_minor": 950, "currency": "USD", "exponent": 2}},
    })
    assert parsed_bal["monthly_remaining"] == 2750
    assert parsed_bal["prepaid_balance"] == {"amount_minor": 950, "currency": "USD", "exponent": 2}
    line = U._extra_usage_line(parsed_bal)
    assert "used USD 12.50 of USD 40.00" in line
    assert "headroom USD 27.50" in line
    assert "prepaid balance USD 9.50" in line


@pytest.mark.parametrize("overrides, expected_room", [
    ({}, True),
    ({"monthly_limit": None}, True),
    ({"used_credits": 3999.99}, True),
    ({"is_enabled": False}, False),
    ({"user_disabled": True}, False),
    ({"spend_limit_reached": True}, False),
    ({"used_credits": 4000}, False),
    ({"used_credits": 4500}, False),
    ({"disabled_reason": "out_of_credits"}, False),
])
def test_f1_parse_usage_metrics_extra_usage_room(overrides, expected_room):
    payload = copy.deepcopy(CLAUDE_PAYLOAD)
    payload["extra_usage"] = {**RAW_EXTRA, **overrides}
    metrics = claude_accounts.parse_usage_metrics(payload)
    assert metrics is not None
    assert metrics["extra_usage_room"] is expected_room
