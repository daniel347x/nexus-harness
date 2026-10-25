"""Offline only: a temporary registry, stubbed public integration reads; no OpenCode call, credential or token."""
import json
from pathlib import Path

import pytest

import chatgpt_accounts as ca


def _write(tmp_path, data):
    path = tmp_path / "chatgpt-accounts.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _homes(tmp_path):
    a, b = tmp_path / ".codex", tmp_path / ".codex-work"
    return str(a), str(b)


def _registry(tmp_path):
    a, b = _homes(tmp_path)
    return _write(tmp_path, {
        "personal": {"codex_home": a, "opencode_credential_id": "cred_a"},
        "work": {"codex_home": b, "opencode_credential_id": "cred_b"},
    })


def _active(credential_id="cred_b", label="work"):
    return {"known": True, "credential_id": credential_id, "credential_label": label, "detail": "stub"}


def _public(items):
    return [{"id": "openai", "name": "OpenAI", "methods": [], "connections": items}]


def test_registry_reads_absolute_homes_and_the_exact_credential_ids(tmp_path):
    path = _registry(tmp_path)
    accounts = ca.load_registry(path)
    assert list(accounts) == ["personal", "work"]
    a, b = _homes(tmp_path)
    assert str(accounts["personal"].codex_home) == a
    assert accounts["personal"].credential_id == "cred_a"
    assert str(accounts["work"].auth_path) == str(Path(b) / "auth.json")
    assert ca.account_for_label("work", path) == accounts["work"]


def test_missing_registry_is_none_not_an_error(tmp_path):
    assert ca.load_registry(tmp_path / "missing.json") is None


@pytest.mark.parametrize("data, why", [
    ({"personal": {"codex_home": "relative/.codex"}}, "relative"),
    ({"personal": {"codex_home": "{home}", "extra": 1}}, "unknown field"),
    ({"personal": {"opencode_credential_id": "cred_a"}}, "no codex_home"),
    ({"personal": {"codex_home": "{home}", "opencode_credential_id": ""}}, "empty"),
    ({"personal": {"codex_home": "{home}", "opencode_credential_id": 7}}, "empty"),
    ({"personal": "not-an-object"}, "JSON object"),
    ({" ": {"codex_home": "{home}"}}, "label"),
    ({"personal": {"codex_home": "{home}", "opencode_credential_id": "cred_a"},
      "work": {"codex_home": "{home}", "opencode_credential_id": "cred_b"}}, "share codex_home"),
    ({"personal": {"codex_home": "{home}", "opencode_credential_id": "cred_a"},
      "work": {"codex_home": "{other}", "opencode_credential_id": "cred_a"}}, "share OpenCode credential"),
])
def test_registry_rejects_unsafe_or_ambiguous_bindings(tmp_path, data, why):
    raw = json.dumps(data).replace("{home}", str(tmp_path / "home")).replace("{other}", str(tmp_path / "other"))
    path = tmp_path / "chatgpt-accounts.json"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ca.RegistryError) as caught:
        ca.load_registry(path)
    assert why in str(caught.value)


def test_malformed_json_is_loud(tmp_path):
    path = tmp_path / "chatgpt-accounts.json"
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ca.RegistryError) as caught:
        ca.load_registry(path)
    assert "not valid JSON" in str(caught.value)


def test_display_labels_have_no_artificial_length_or_filename_restriction(tmp_path):
    label = "../Work account · " + "long name " * 20
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({label: {"codex_home": str(tmp_path / "home")}}))
    [account] = ca.load_registry(path).values()
    assert account.label == label
    assert account.cache_path.parent == ca.state_dir() and "/" not in account.cache_path.name
    assert len(account.cache_path.name) < 64


def test_an_entry_without_a_credential_binding_has_unknown_active_match(tmp_path):
    account = ca.Account("quota only", tmp_path / "home")
    stamp = ca.account_stamp(account, _active())
    assert stamp["active"] is None and "UNKNOWN" in stamp["detail"]
    assert stamp["active_credential_id"] == "cred_b"
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"quota only": {"codex_home": str(account.codex_home)}}))
    listed = ca.list_accounts(path, get=lambda *a, **k: _public([
        {"type": "credential", "id": "cred_b", "label": "work"}]))
    assert listed["accounts"][0]["active"] is None


def test_env_override_names_the_registry(monkeypatch, tmp_path):
    path = _registry(tmp_path)
    monkeypatch.setenv(ca.REGISTRY_ENV, str(path))
    assert ca.registry_path() == path


def test_active_is_the_first_credential_in_the_public_integration_list():
    calls = []
    payload = [{"id": "other", "name": "Other", "connections": [
                   {"type": "credential", "id": "cred_other", "label": "other"}]},
               {"id": "openai", "name": "OpenAI", "connections": [
                   {"type": "credential", "id": "cred_b", "label": "work", "method": "oauth", "value": "SECRET"},
                   {"type": "credential", "id": "cred_a", "label": "personal", "method": "oauth"},
                   {"type": "env", "name": "OPENAI_API_KEY"}]}]

    def get(path, timeout=10):
        calls.append((path, timeout))
        return payload

    active = ca.opencode_active(get)
    assert calls == [(ca.INTEGRATION_ROUTE, 10)] and ca.INTEGRATION_ROUTE == "/api/integration"
    assert active["known"] is True and active["credential_id"] == "cred_b" and active["credential_label"] == "work"
    assert "SECRET" not in json.dumps(active)
    assert "credential.ts" in active["detail"]  # the source order that makes index 0 active


@pytest.mark.parametrize("answer, why", [
    (lambda *a, **k: (_ for _ in ()).throw(TimeoutError()), "TimeoutError"),
    (lambda *a, **k: [], "no openai integration"),
    (lambda *a, **k: [{"id": "openai", "connections": []}], "no OpenAI connection"),
    (lambda *a, **k: [{"id": "openai", "connections": [{"type": "env", "name": "OPENAI_API_KEY"}]}],
     "environment key"),
    (lambda *a, **k: [{"id": "openai", "connections": [{"type": "credential", "id": "", "label": "x"}]}],
     "unusable"),
    (lambda *a, **k: {"not": "a list"}, "unexpected integration list"),
])
def test_an_unreadable_or_missing_active_account_is_unknown_never_a_guess(answer, why):
    active = ca.opencode_active(answer)
    assert active["known"] is False and active["credential_id"] is None
    assert why in active["detail"] and "UNKNOWN" not in active["detail"]


def test_a_public_http_failure_names_its_status_not_a_secret():
    class HttpError(Exception):
        status = 401

    active = ca.opencode_active(lambda *a, **k: (_ for _ in ()).throw(HttpError("token=secret")))
    assert active["known"] is False and "HTTP 401" in active["detail"] and "secret" not in active["detail"]


def test_stamp_keeps_configured_binding_and_live_active_id_apart(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    active = _active()
    work = ca.account_stamp(registry["work"], active, registry)
    personal = ca.account_stamp(registry["personal"], active, registry)
    assert work["label"] == "work" and work["active"] is True
    assert personal["active"] is False and personal["active_label"] == "work"
    assert "configured label" in personal["binding"] and "not a cryptographic" in personal["binding"]
    assert "configured" in work["binding"] and "verified" not in work["binding"]


def test_stamp_says_unknown_when_the_active_state_cannot_be_read(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    unknown = ca.opencode_active(lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    stamp = ca.account_stamp(registry["work"], unknown, registry)
    assert stamp["active"] is None and "UNKNOWN" in stamp["detail"] and "TimeoutError" in stamp["detail"]


def test_stamp_reports_an_unmapped_active_credential_without_guessing(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    stamp = ca.account_stamp(registry["work"], _active("cred_unknown", "something"), registry)
    assert stamp["active"] is False and stamp["active_label"] is None
    assert "not a configured label" in stamp["detail"] and "cred_unknown" in stamp["detail"]


def test_a_cached_reading_is_bound_to_its_account_by_path_and_tag(tmp_path, monkeypatch):
    registry = ca.load_registry(_registry(tmp_path))
    personal, work = registry["personal"], registry["work"]
    assert personal.cache_path != work.cache_path
    assert personal.cache_path.name.startswith("chatgpt-usage-")
    assert personal.cache_tag != work.cache_tag
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    assert personal.cache_path.parent == tmp_path / "state/opencode-companion"
    rebound = ca.Account("personal", tmp_path / ".another", "cred_a")
    assert rebound.cache_tag != personal.cache_tag


def test_list_accounts_shows_entries_presence_and_live_active_without_secret_values(tmp_path):
    path = _registry(tmp_path)
    (tmp_path / ".codex" / "auth.json").parent.mkdir()
    (tmp_path / ".codex" / "auth.json").write_text("{}", encoding="utf-8")  # only existence is inspected
    payload = _public(items=[{"type": "credential", "id": "cred_b", "label": "work", "value": "SECRET"}])
    data = ca.list_accounts(path, get=lambda *a, **k: payload)
    assert data["configured"] is True and [row["label"] for row in data["accounts"]] == ["personal", "work"]
    assert [row["active"] for row in data["accounts"]] == [False, True]
    assert [row["auth_present"] for row in data["accounts"]] == [True, False]
    assert data["active"]["known"] is True and data["active"]["label"] == "work"
    assert "SECRET" not in json.dumps(data)


def test_list_accounts_is_explicitly_unknown_without_a_readable_active_account(tmp_path):
    data = ca.list_accounts(_registry(tmp_path), get=lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    assert data["active"]["known"] is False and data["active"]["credential_id"] is None
    assert all(row["active"] is None for row in data["accounts"])
    assert "TimeoutError" in data["active"]["detail"]


def test_list_accounts_without_a_registry_still_reports_the_live_account(tmp_path):
    data = ca.list_accounts(tmp_path / "missing.json", get=lambda *a, **k: _public(items=[
        {"type": "credential", "id": "cred_live", "label": "live"}]))
    assert data["configured"] is False and data["accounts"] == []
    assert data["active"]["credential_id"] == "cred_live" and data["active"]["label"] is None
