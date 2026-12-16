"""Offline tests for Neon quota payload parsing, typed ErrorInfo decoding, and host verb seam."""
import pytest

import oc_agy
import oc_usage_api as api
import oc_usage_neon as neon
from claude_headless.errors import coded

_REAL_NATIVE_COMMAND = neon._native_command

NOW = 1_796_250_000.0

VALID_PAYLOAD = {
    "command": {
        "data": {
            "plan_tier": "Ultra",
            "groups": [
                {
                    "name": "Gemini Models",
                    "buckets": [
                        {"window": "5h", "remaining_fraction": 0.6, "reset_time": "2026-12-16T05:00:00Z"},
                        {"window": "weekly", "remaining_fraction": 0.8, "reset_time": "2026-12-22T00:00:00Z"},
                    ],
                }
            ],
        }
    }
}


def test_parse_native_quota_decodes_windows_and_rejects_bad_fractions_or_missing_resets():
    parsed = neon.parse_native_quota(VALID_PAYLOAD, NOW, require_reset_time=True)
    assert parsed["plan"] == "Ultra"
    assert [(w["id"], w["percent_used"], w["remaining"]) for w in parsed["windows"]] == [
        ("5h", pytest.approx(40.0), pytest.approx(60.0)),
        ("weekly", pytest.approx(20.0), pytest.approx(80.0)),
    ]

    # Reject boolean and out-of-range remaining_fraction.
    for bad in (True, False, -0.1, 1.1, float("nan"), None, "0.5"):
        payload = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
            {"window": "5h", "remaining_fraction": bad, "reset_time": "2026-12-16T05:00:00Z"},
            {"window": "weekly", "remaining_fraction": 0.8, "reset_time": "2026-12-22T00:00:00Z"},
        ]}]}}}
        with pytest.raises(api.ProviderError):
            neon.parse_native_quota(payload, NOW)

    # require_reset_time=True refuses missing reset_time.
    no_reset = {"command": {"data": {"groups": [{"name": "Gemini Models", "buckets": [
        {"window": "5h", "remaining_fraction": 0.5},
        {"window": "weekly", "remaining_fraction": 0.8, "reset_time": "2026-12-22T00:00:00Z"},
    ]}]}}}
    with pytest.raises(api.ProviderError, match="reset_time"):
        neon.parse_native_quota(no_reset, NOW, require_reset_time=True)


def test_decode_error_info_requires_typed_invocation_owned_object():
    typed = {
        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
        "reason": "VALIDATION_REQUIRED",
        "domain": "cloudcode-pa.googleapis.com",
        "metadata": {"validation_url": "https://example.test/v"},
    }
    found = neon.decode_error_info(typed, invocation_owned=True)
    assert found is not None and found["validation_url"] == "https://example.test/v"
    assert neon.decode_error_info(typed, invocation_owned=False) is None
    assert neon.decode_error_info({**typed, "shared_log": True}) is None
    assert neon.decode_error_info("plain VALIDATION_REQUIRED prose without JSON object") is None
    assert neon.decode_error_info({**typed, "pid": 100}, expected_pid=200) is None
    assert neon.decode_error_info({**typed, "pid": 100}, expected_pid=100) is not None


def test_quota_projection_strips_secret_and_email_fields():
    raw = {
        "email": "secret@example.com",
        "access_token": "tok_secret",
        "command": {
            "id_token_email": "secret@example.com",
            "data": {"plan_tier": "Ultra", "token": "tok2", "groups": []},
        },
    }
    projected = neon._quota_projection(raw)
    assert "email" not in projected and "access_token" not in projected
    assert "id_token_email" not in projected["command"]
    assert "token" not in projected["command"]["data"]
    assert projected["command"]["data"]["plan_tier"] == "Ultra"


def test_native_command_translates_host_codes(monkeypatch):
    stub_host = object()

    monkeypatch.setattr(oc_agy, "call", lambda conn, op, **kw: VALID_PAYLOAD)
    assert _REAL_NATIVE_COMMAND(host=stub_host)["command"]["data"]["plan_tier"] == "Ultra"

    monkeypatch.setattr(oc_agy, "call", lambda conn, op, **kw: (_ for _ in ()).throw(
        coded(RuntimeError("gate"), "neon_gate_closed", {})))
    with pytest.raises(neon.QuotaGateClosedError):
        _REAL_NATIVE_COMMAND(host=stub_host)

    monkeypatch.setattr(oc_agy, "call", lambda conn, op, **kw: (_ for _ in ()).throw(
        coded(RuntimeError("unknown"), "unknown_method", {})))
    with pytest.raises(neon.HostUnavailableError):
        _REAL_NATIVE_COMMAND(host=stub_host)
