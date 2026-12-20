"""The one live Claude quota read is shared through a 60 s memo per exact stored token (C7 fix-forward:
per-caller live reads of /api/oauth/usage drew HTTP 429 and left every quota guard "not known")."""
from __future__ import annotations

import json

import pytest

from claude_headless import accounts


def _folder(tmp_path, name, token):
    folder = tmp_path / name
    folder.mkdir()
    (folder / ".credentials.json").write_text(json.dumps({"claudeAiOauth": {"accessToken": token}}))
    return str(folder)


@pytest.fixture
def network(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    calls: list[str] = []
    state = {"usage_status": 200}

    def fake_get(url, headers):
        calls.append(url)
        if url == accounts.CLAUDE_PROFILE_URL:
            return 200, {"account": {"email": "dan@example.com"}, "organization": {"uuid": "org-1"}}
        status = state["usage_status"]
        return status, ({"seven_day": {"utilization": 42}} if status == 200 else None)

    # The memo applies on the genuine network path only: stand the fake in for it there.
    monkeypatch.setattr(accounts, "_http_get_json", fake_get)
    monkeypatch.setattr(accounts, "_REAL_HTTP_GET_JSON", fake_get)
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(accounts.time, "time", lambda: clock["now"])
    return calls, state, clock


def test_second_read_within_60s_reuses_the_bound_answer(tmp_path, network):
    calls, _state, clock = network
    folder = _folder(tmp_path, "work", "tok-A")
    first = accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    clock["now"] += 30
    second = accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    assert len(calls) == 2  # one profile + one usage, for both reads
    assert first["usage_ok"] and second["usage_ok"]
    assert first["memo_age_seconds"] == 0.0 and second["memo_age_seconds"] == 30.0
    assert second["usage"] == first["usage"]


def test_read_after_60s_goes_live_again(tmp_path, network):
    calls, _state, clock = network
    folder = _folder(tmp_path, "work", "tok-A")
    accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    clock["now"] += 61
    again = accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    assert len(calls) == 4 and again["memo_age_seconds"] == 0.0


def test_a_different_token_never_reuses_another_tokens_answer(tmp_path, network):
    calls, _state, _clock = network
    accounts.read_bound_usage_and_profile(_folder(tmp_path, "work", "tok-A"), login_expires_at=None)
    accounts.read_bound_usage_and_profile(_folder(tmp_path, "third", "tok-B"), login_expires_at=None)
    assert len(calls) == 4


def test_a_429_is_remembered_for_its_minute_too(tmp_path, network):
    calls, state, clock = network
    state["usage_status"] = 429
    folder = _folder(tmp_path, "work", "tok-A")
    first = accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    clock["now"] += 10
    second = accounts.read_bound_usage_and_profile(folder, login_expires_at=None)
    assert first["usage_error"] == "usage HTTP 429" and second["usage_error"] == "usage HTTP 429"
    assert len(calls) == 2


def test_an_injected_fetch_reads_live_and_writes_no_memo(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    seen: list[str] = []

    def fetch(url, headers):
        seen.append(url)
        return 200, ({"account": {"email": "dan@example.com"}} if url == accounts.CLAUDE_PROFILE_URL else {})

    folder = _folder(tmp_path, "work", "tok-A")
    accounts.read_bound_usage_and_profile(folder, login_expires_at=None, fetch=fetch)
    accounts.read_bound_usage_and_profile(folder, login_expires_at=None, fetch=fetch)
    assert len(seen) == 4
    assert not (tmp_path / "home" / ".local/state/opencode-companion/claude-usage-memo").exists()
