"""Offline stateless tests for oc_usage_neon over Unit 3 host quota_read."""
import json
import pytest

import oc_usage_neon as neon
from claude_headless import census
from claude_headless.errors import coded

NOW = 1_796_250_000.0
ALICE_ID = neon.identity_hash("alice@example.com")
BOB_ID = neon.identity_hash("bob@example.com")


@pytest.fixture(autouse=True)
def _private_neon_login_path(tmp_path, monkeypatch):
    """Ensure zero test in this file ever reads live ~/.gemini/antigravity-cli/antigravity-oauth-token."""
    monkeypatch.setattr(census, "NEON_LOGIN_PATH", tmp_path / "neon-oauth-token.json")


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


def _login(email="alice@example.com"):
    """Match real claude_headless.antigravity.login_account() return shape (no synthetic 'label' key)."""
    ident = neon.identity_hash(email)
    return lambda: {"identity": ident, "status": "known", "reason": None}


def test_neon_usage_direct_live_host_quota_read_and_render(tmp_path):
    """Real antigravity.login_account() file read (no 'label' key) attributes matching login as native_verified."""
    census.NEON_LOGIN_PATH.write_text(json.dumps({"id_token_email": "alice@example.com"}), encoding="utf-8")
    reading = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: LIVE_PAYLOAD,
    )
    assert reading["ok"] is True and reading["status"] == "ok" and reading["stale"] is False
    assert reading["id"] == "neon:alice"
    assert reading["account"]["active"] is True and reading["account"]["identity"] == ALICE_ID
    assert reading["account"]["plan"] == "Ultra"
    assert reading["provider_data"]["signed_in"] is True
    assert reading["provider_data"]["attribution"] == {
        "kind": "native_verified",
        "identity": ALICE_ID,
        "label": "alice",
    }
    assert [(w["id"], w["percent_used"], w["remaining"]) for w in reading["windows"]] == [
        ("5h", 25.0, 75.0),
        ("weekly", 50.0, 50.0),
    ]
    rendered = "\n".join(neon.render_neon(reading))
    assert "Neon · alice · native · active" in rendered
    assert "75% left" in rendered and "50% left" in rendered
    assert "projected" not in rendered.lower()


def test_neon_usage_signed_out_account_returns_not_known_without_calling_host():
    """With Alice signed in via real antigravity.login_account() file, requesting Bob refuses without calling host."""
    census.NEON_LOGIN_PATH.write_text(json.dumps({"id_token_email": "alice@example.com"}), encoding="utf-8")
    reading = neon.neon_usage(
        account="bob",
        identity=BOB_ID,
        now=NOW,
        run=lambda: pytest.fail("signed-out account must not invoke host quota_read"),
    )
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert reading["account"]["active"] is False
    assert reading["account"]["identity"] == BOB_ID
    assert reading["provider_data"]["signed_in"] is False
    assert reading["windows"] == []
    assert "signed out" in reading["error"]
    assert ALICE_ID in reading["error"]
    rendered = "\n".join(neon.render_neon(reading))
    assert "signed out · not known" in rendered and "projected" not in rendered.lower()


def test_neon_usage_unknown_active_login_refuses_attribution_for_requested_identity():
    """When active Neon login is unknown (missing private login file) and a specific identity is requested, refuse attribution."""
    assert not census.NEON_LOGIN_PATH.exists()
    reading = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: pytest.fail("unknown active login must not stamp live quota onto requested identity"),
    )
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert reading["account"]["active"] is None
    assert reading["account"]["identity"] == ALICE_ID
    assert reading["provider_data"]["signed_in"] is None
    assert reading["windows"] == []
    assert "not known" in reading["error"]

    # Non-empty invalid identity string is also refused without calling host.
    bad = neon.neon_usage(
        account="alice",
        identity="not-a-valid-hex-or-email",
        now=NOW,
        run=lambda: pytest.fail("invalid identity must not invoke host quota_read"),
        login_account=_login("alice@example.com"),
    )
    assert bad["ok"] is False and bad["status"] == "not_known"
    assert bad["windows"] == []


def test_login_account_parts_accepts_real_shape_and_rejects_not_known_status():
    assert neon._login_account_parts({"identity": ALICE_ID, "status": "known", "reason": None}) == (
        ALICE_ID, None, f"neon:{ALICE_ID}"
    )
    assert neon._login_account_parts({"identity": None, "status": "not known", "reason": "missing"}) == (
        None, None, "neon:unknown"
    )
    assert neon._login_account_parts({"identity": ALICE_ID, "status": "not known", "reason": "stale"}) == (
        None, None, "neon:unknown"
    )
    assert neon._login_account_parts({"identity": "alice@example.com", "label": "neon:alice"}) == (
        ALICE_ID, "alice", "neon:alice"
    )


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

    # Login changing mid-read (real antigravity.login_account() dict shape, no 'label' key) discards the reading.
    seq = iter([
        {"identity": ALICE_ID, "status": "known", "reason": None},
        {"identity": BOB_ID, "status": "known", "reason": None},
    ])
    switched = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: LIVE_PAYLOAD,
        login_account=lambda: next(seq),
    )
    assert switched["ok"] is False and switched["status"] == "not_known"
    assert switched["windows"] == []
    assert switched["account"]["active"] is None
    assert switched["provider_data"]["signed_in"] is None
    assert "changed during quota_read" in switched["error"]

    # Signing out mid-read (known -> not known) also discards the reading.
    seq_logout = iter([
        {"identity": ALICE_ID, "status": "known", "reason": None},
        {"identity": None, "status": "not known", "reason": "login_file_missing"},
    ])
    signed_out_mid = neon.neon_usage(
        account="alice",
        identity=ALICE_ID,
        now=NOW,
        run=lambda: LIVE_PAYLOAD,
        login_account=lambda: next(seq_logout),
    )
    assert signed_out_mid["ok"] is False and signed_out_mid["status"] == "not_known"
    assert signed_out_mid["windows"] == []
    assert "changed during quota_read" in signed_out_mid["error"]
