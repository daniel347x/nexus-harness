"""Offline stateless tests for OpenCode Go's direct fail-closed usage meter."""
import copy
import json

import pytest

import oc_seat_posture as posture
import oc_usage_api as api
import oc_usage_go as go

NOW = 1_796_250_000.0
GO_KEY = "sk-go-fixture-secret"

GO_BODY = {
    "usage": {
        "rolling": {"percent": 25, "resetsAt": "2026-12-03T05:00:00Z", "status": "ok"},
        "weekly": {"percent": 40, "resetsAt": "2026-12-07T00:00:00Z", "status": "ok"},
        "monthly": {"percent": 10, "resetsAt": "2027-01-01T00:00:00Z", "status": "ok"},
    }
}


def _cred_get(route, timeout):
    assert route in {"/api/integration", "/api/credential"} and timeout is None
    if route == "/api/integration":
        return [{"id": "opencode-go", "connections": [
            {"id": "cred_go_1", "type": "credential", "label": "Go Sub", "method": "key"},
        ]}]
    return [{"id": "cred_go_1", "integrationID": "opencode-go", "active": True,
             "value": {"type": "key", "key": GO_KEY}}]


def test_parse_go_valid_all_three_windows_and_eligible_in_posture():
    reading = go.go_usage(fetch=lambda u, h: GO_BODY, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True and reading["status"] == "ok"
    assert reading["id"] == "opencode-go:cred_go_1"
    assert reading["account"]["label"] is None and reading["account"]["identity"] == "cred_go_1"
    assert [w["id"] for w in reading["windows"]] == ["5h", "weekly", "monthly"]
    assert reading["provider_data"]["window_statuses"] == {"5h": "ok", "weekly": "ok", "monthly": "ok"}
    standing = posture._evaluate_pool_reading("go", reading)
    assert standing["standing"] == "eligible"
    assert standing["min_remaining_fraction"] == pytest.approx(0.6)
    rendered = "\n".join(go.render_go(reading))
    assert "cred_go_1" in rendered and "main" not in rendered and GO_KEY not in rendered


@pytest.mark.parametrize("missing_window", ["rolling", "weekly", "monthly"])
def test_parse_go_rejects_missing_window(missing_window):
    body = copy.deepcopy(GO_BODY)
    body["usage"].pop(missing_window)
    with pytest.raises(api.ProviderError, match="missing required window"):
        go.parse_go(body)


@pytest.mark.parametrize("bad_percent", [None, True, False, -1, 101, "25", float("nan"), float("inf")])
def test_parse_go_rejects_invalid_percent(bad_percent):
    body = copy.deepcopy(GO_BODY)
    body["usage"]["rolling"]["percent"] = bad_percent
    with pytest.raises(api.ProviderError, match="percent"):
        go.parse_go(body)


@pytest.mark.parametrize("bad_status", [None, "", "degraded", "unknown", 1, True])
def test_parse_go_rejects_absent_null_or_unrecognized_status(bad_status):
    body = copy.deepcopy(GO_BODY)
    if bad_status == "":
        body["usage"]["weekly"].pop("status")
    else:
        body["usage"]["weekly"]["status"] = bad_status
    with pytest.raises(api.ProviderError, match="status"):
        go.parse_go(body)
    reading = go.go_usage(fetch=lambda u, h: body, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert posture._evaluate_pool_reading("go", reading)["standing"] == "not known"


def test_parse_go_rate_limited_is_valid_reading_and_ineligible_in_posture():
    body = copy.deepcopy(GO_BODY)
    body["usage"]["rolling"]["status"] = "rate-limited"
    reading = go.go_usage(fetch=lambda u, h: body, credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    assert reading["provider_data"]["window_statuses"]["5h"] == "rate-limited"
    standing = posture._evaluate_pool_reading("go", reading)
    assert standing["standing"] == "ineligible" and standing["flag"] == "rate-limited"
    assert "limit reached" in "\n".join(go.render_go(reading))


def test_go_usage_direct_every_call_no_cache_or_secret_leak():
    calls = []

    def fetch(url, headers):
        calls.append((url, headers["Authorization"]))
        if len(calls) == 2:
            raise api.UsageHTTPError(503)
        return GO_BODY

    first = go.go_usage(fetch=fetch, credential_get=_cred_get, now=NOW)
    second = go.go_usage(fetch=fetch, credential_get=_cred_get, now=NOW + 5)
    assert len(calls) == 2 and calls[0] == (go.GO_USAGE_URL, f"Bearer {GO_KEY}")
    assert first["ok"] is True
    assert second["ok"] is False and second["status"] == "not_known" and second["stale"] is False
    assert GO_KEY not in json.dumps(first) and GO_KEY not in json.dumps(second)


def test_go_usage_default_fetch_passes_no_hardcoded_timeout(monkeypatch):
    seen_timeouts: list[object] = []

    class _Resp:
        def read(self, _n: int = -1) -> bytes:
            return json.dumps(GO_BODY).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    class _Opener:
        def open(self, _req, timeout=None):
            seen_timeouts.append(timeout)
            return _Resp()

    monkeypatch.setattr(api.urllib.request, "build_opener", lambda *a: _Opener())
    reading = go.go_usage(credential_get=_cred_get, now=NOW)
    assert reading["ok"] is True
    assert seen_timeouts == [None]
