"""Offline stateless tests for oc_usage_neon over Unit 3 host quota_read."""
import pytest

import oc_usage_neon as neon
from claude_headless.errors import coded

NOW = 1_796_250_000.0
ALICE_ID = neon.identity_hash("alice@example.com")
BOB_ID = neon.identity_hash("bob@example.com")

LIVE_PAYLOAD = {
    "command": {
        "data": {
            "plan_tier": "Ultra",
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.75, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.5, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }
            ],
        }
    }
}


def _login(email="alice@example.com", label="alice"):
    return lambda: {"identity": email, "label": f"neon:{label}"}


def test_neon_usage_direct_live_host_quota_read_and_render():
    reading = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: LIVE_PAYLOAD,
        login_account=_login("alice@example.com", "alice"),
    )
    assert reading["ok"] is True and reading["status"] == "ok" and reading["stale"] is False
    assert reading["id"] == "neon:alice"
    assert reading["account"]["active"] is True and reading["account"]["identity"] == ALICE_ID
    assert reading["account"]["plan"] == "Ultra"
    assert [(w["id"], w["percent_used"], w["remaining"]) for w in reading["windows"]] == [
        ("5h", 25.0, 75.0),
        ("weekly", 50.0, 50.0),
    ]
    rendered = "\n".join(neon.render_neon(reading))
    assert "Neon · alice · native · active" in rendered
    assert "75% left" in rendered and "50% left" in rendered
    assert "projected" not in rendered.lower()


def test_neon_usage_signed_out_account_returns_not_known_without_calling_host():
    reading = neon.neon_usage(
        account="bob",
        identity=BOB_ID,
        now=NOW,
        run=lambda: pytest.fail("signed-out account must not invoke host quota_read"),
        login_account=_login("alice@example.com", "alice"),
    )
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert reading["account"]["active"] is False
    assert reading["provider_data"]["signed_in"] is False
    assert "signed out" in reading["error"]
    rendered = "\n".join(neon.render_neon(reading))
    assert "signed out · not known" in rendered and "projected" not in rendered.lower()


def test_neon_usage_validation_required_surfaces_typed_status_and_url():
    err = coded(
        RuntimeError("verify"),
        "validation_required",
        {
            "error_info": {
                "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                "reason": "VALIDATION_REQUIRED",
                "domain": "cloudcode-pa.googleapis.com",
                "metadata": {"validation_url": "https://accounts.google.com/verify/123"},
            },
            "validation_url": "https://accounts.google.com/verify/123",
        },
    )
    reading = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: (_ for _ in ()).throw(err),
        login_account=_login(),
    )
    assert reading["ok"] is False and reading["status"] == "validation_required"
    assert reading["provider_data"]["validation_required"] is True
    assert reading["provider_data"]["validation_url"] == "https://accounts.google.com/verify/123"
    rendered = "\n".join(neon.render_neon(reading))
    assert "BLOCKED · validation_required" in rendered
    assert "https://accounts.google.com/verify/123" in rendered


def test_neon_usage_gate_closed_host_offline_and_login_change_return_not_known():
    gate_err = coded(RuntimeError("closed"), "neon_gate_closed", {})
    gate_reading = neon.neon_usage(account="alice", now=NOW, run=lambda: (_ for _ in ()).throw(gate_err), login_account=_login())
    assert gate_reading["ok"] is False and gate_reading["status"] == "not_known"
    assert "gate is closed" in gate_reading["error"]

    # Default conftest offline guard raises RuntimeError("Native quota is offline in tests").
    offline = neon.neon_usage(account="alice", now=NOW, login_account=_login())
    assert offline["ok"] is False and offline["status"] == "not_known"

    # Login changing mid-read discards the reading.
    seq = iter([{"identity": "alice@example.com", "label": "neon:alice"},
                {"identity": "bob@example.com", "label": "neon:bob"}])
    switched = neon.neon_usage(account="alice", now=NOW, run=lambda: LIVE_PAYLOAD, login_account=lambda: next(seq))
    assert switched["ok"] is False and switched["status"] == "not_known"
    assert "changed during quota_read" in switched["error"]
