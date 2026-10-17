"""Offline only: canned payloads stand in for both usage endpoints; no network, no real credentials."""
import base64
import json

import oc_usage

NOW = 1_792_200_000.0

CLAUDE_PAYLOAD = {
    "five_hour": {"utilization": 23.0, "resets_at": "2026-10-17T07:40:00+00:00"},
    "seven_day": {"utilization": 53.0, "resets_at": "2026-10-18T21:00:00+00:00"},
    "seven_day_opus": None,
    "extra_usage": {"is_enabled": False},
    "limits": [
        {"kind": "session", "percent": 23, "resets_at": "2026-10-17T07:40:00+00:00", "scope": None},
        {"kind": "weekly_all", "percent": 53, "resets_at": "2026-10-18T21:00:00+00:00", "scope": None},
        {"kind": "weekly_scoped", "percent": 9, "resets_at": "2026-10-18T21:00:00+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}},
    ],
    "weekly_scoped_shares": [{"limit_index": 2, "used_percent_of_weekly": 5, "allowance_percent_of_weekly": 50}],
}

WHAM_PAYLOAD = {
    "plan_type": "promax",
    "rate_limit": {"allowed": True, "limit_reached": False, "secondary_window": None,
                   "primary_window": {"used_percent": 17, "limit_window_seconds": 604800, "reset_at": 1792682884}},
    "additional_rate_limits": None,
    "model_usage": {"gpt-6-astra": {"available": True, "available_at": None}},
}


def _jwt(exp: float) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"xx.{body}.yy"


def _files(tmp_path, codex_exp: float):
    claude = tmp_path / "creds.json"
    claude.write_text(json.dumps({"claudeAiOauth": {"accessToken": "c-tok", "expiresAt": (NOW + 3600) * 1000,
                                                    "rateLimitTier": "default_claude_max_5x"}}))
    codex = tmp_path / "auth.json"
    codex.write_text(json.dumps({"tokens": {"access_token": _jwt(codex_exp), "account_id": "acct"}}))
    return claude, codex


def test_both_providers_render_fable_opus_and_astra(tmp_path):
    claude_path, codex_path = _files(tmp_path, NOW + 3600)
    seen = []

    def fetch(url, headers):
        seen.append((url, headers))
        return CLAUDE_PAYLOAD if "anthropic" in url else WHAM_PAYLOAD

    claude = oc_usage.claude_usage(fetch, claude_path, now=NOW)
    chatgpt = oc_usage.chatgpt_usage(fetch, codex_path, now=NOW)
    assert [w["label"] for w in claude["windows"]] == ["five-hour", "weekly", "Fable weekly"]
    assert claude["windows"][2]["allowance_percent_of_weekly"] == 50 and not claude["opus_separate"]
    assert chatgpt["windows"] == [{"label": "weekly", "percent": 17, "resets_at": 1792682884}]
    assert seen[1][1]["ChatGPT-Account-Id"] == "acct"
    text = "\n".join(oc_usage.render(claude, chatgpt))
    assert "Fable weekly" in text and "9%" in text and "Opus: no separate limit" in text
    assert "weekly" in text and "17%" in text and "gpt-6-astra: available now" in text
    assert "c-tok" not in text and "xx." not in text  # tokens never printed


def test_expired_codex_token_is_one_line_and_never_fetched(tmp_path):
    claude_path, codex_path = _files(tmp_path, NOW - 60)
    calls = []

    def fetch(url, headers):
        calls.append(url)
        return CLAUDE_PAYLOAD

    chatgpt = oc_usage.chatgpt_usage(fetch, codex_path, now=NOW)
    assert not chatgpt["ok"] and "expired at" in chatgpt["error"] and calls == []
    claude = oc_usage.claude_usage(fetch, claude_path, now=NOW)
    lines = oc_usage.render(claude, chatgpt)
    assert lines[0].startswith("🔋 Claude Max") and lines[-1].startswith("🔋 ChatGPT plan: unavailable")
