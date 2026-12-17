"""Offline tests for rebuilt chatgpt_accounts and oc_chatgpt_accounts (fixed path, no legacy default, R18 3-step)."""
import json
from pathlib import Path
import urllib.error

import pytest

import chatgpt_accounts as ca
import oc_chatgpt_accounts as cli


@pytest.fixture(autouse=True)
def isolated_accounts(monkeypatch, tmp_path):
    """Even an accidental uninjected inventory read cannot reach the real service or real home."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    unexpected = []

    def forbidden(*args, **kwargs):
        unexpected.append((args, kwargs))
        raise AssertionError("offline tests must inject the public integration reader")

    monkeypatch.setattr(ca, "_public_integrations", forbidden)
    monkeypatch.setattr(cli, "_activate_post", forbidden)
    yield
    assert unexpected == []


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
    return {"known": True, "status": "ok", "credential_id": credential_id, "credential_label": label, "detail": "stub"}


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
    assert not hasattr(accounts["personal"], "cache_path")
    assert not hasattr(accounts["personal"], "cache_tag")
    assert not hasattr(ca, "state_dir")


def test_missing_registry_raises_registry_error_no_legacy_default(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(ca.RegistryError) as caught:
        ca.load_registry(missing)
    assert caught.value.code == "missing_registry"
    assert "no ChatGPT account registry" in str(caught.value)
    with pytest.raises(ca.RegistryError):
        ca.list_accounts(missing, get=lambda *a, **k: _public([]))


def test_registry_path_is_fixed_and_ignores_env(monkeypatch, tmp_path):
    monkeypatch.setenv("OC_CHATGPT_ACCOUNTS", str(tmp_path / "ignored.json"))
    expected = Path.home() / ".config/opencode-companion/chatgpt-accounts.json"
    assert ca.registry_path() == expected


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
    ({"personal": {"codex_home": "{home}", "chatgpt_account_id": ""}}, "empty chatgpt_account_id"),
    ({"personal": {"codex_home": "{home}", "chatgpt_account_id": "   "}}, "empty chatgpt_account_id"),
    ({"personal": {"codex_home": "{home}", "chatgpt_account_id": 42}}, "empty chatgpt_account_id"),
    ({"personal": {"codex_home": "{home}", "chatgpt_account_id": "acct_dup"},
      "work": {"codex_home": "{other}", "chatgpt_account_id": "acct_dup"}}, "share chatgpt_account_id"),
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


def test_an_entry_without_a_credential_binding_has_not_known_active_match(tmp_path):
    account = ca.Account("quota only", tmp_path / "home")
    stamp = ca.account_stamp(account, _active())
    assert stamp["active"] is None and "not_known" in stamp["detail"]
    assert stamp["active_credential_id"] == "cred_b"
    path = tmp_path / "accounts.json"
    path.write_text(json.dumps({"quota only": {"codex_home": str(account.codex_home)}}))
    listed = ca.list_accounts(path, get=lambda *a, **k: _public([
        {"type": "credential", "id": "cred_b", "label": "work"}]))
    assert listed["accounts"][0]["active"] is None


def test_active_is_the_first_credential_in_the_public_integration_list():
    calls = []
    payload = [
        {"id": "other", "name": "Other", "connections": [
            {"type": "credential", "id": "cred_other", "label": "other"}]},
        {"id": "openai", "name": "OpenAI", "connections": [
            {"type": "credential", "id": "cred_b", "label": "work", "method": "oauth", "value": "SECRET"},
            {"type": "credential", "id": "cred_a", "label": "personal", "method": "oauth"},
            {"type": "env", "name": "OPENAI_API_KEY"}]},
    ]

    def get(path):
        calls.append(path)
        return payload

    active = ca.opencode_active(get)
    assert calls == [ca.INTEGRATION_ROUTE] and ca.INTEGRATION_ROUTE == "/api/integration"
    assert active["known"] is True and active["status"] == "ok"
    assert active["credential_id"] == "cred_b" and active["credential_label"] == "work"
    assert "SECRET" not in json.dumps(active)
    assert "credential.ts" in active["detail"]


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
def test_an_unreadable_or_missing_active_account_is_not_known_never_a_guess(answer, why):
    active = ca.opencode_active(answer)
    assert active["known"] is False and active["status"] == "not_known" and active["credential_id"] is None
    assert why in active["detail"] and "unavailable" not in active["detail"].lower()


def test_a_public_http_failure_names_its_status_not_a_secret():
    class HttpError(Exception):
        status = 401

    active = ca.opencode_active(lambda *a, **k: (_ for _ in ()).throw(HttpError("token=secret")))
    assert active["known"] is False and active["status"] == "not_known"
    assert "HTTP 401" in active["detail"] and "secret" not in active["detail"]


def test_stamp_keeps_configured_binding_and_live_active_id_apart(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    active = _active()
    work = ca.account_stamp(registry["work"], active, registry)
    personal = ca.account_stamp(registry["personal"], active, registry)
    assert work["label"] == "work" and work["active"] is True
    assert personal["active"] is False and personal["active_label"] == "work"
    assert "configured label" in personal["binding"] and "not a cryptographic" in personal["binding"]
    assert "configured" in work["binding"] and "verified" not in work["binding"]


def test_stamp_says_not_known_when_the_active_state_cannot_be_read(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    unknown = ca.opencode_active(lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    stamp = ca.account_stamp(registry["work"], unknown, registry)
    assert stamp["active"] is None and "not_known" in stamp["detail"] and "TimeoutError" in stamp["detail"]


def test_stamp_reports_an_unmapped_active_credential_without_guessing(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    stamp = ca.account_stamp(registry["work"], _active("cred_unknown", "something"), registry)
    assert stamp["active"] is False and stamp["active_label"] is None
    assert "not a configured label" in stamp["detail"] and "cred_unknown" in stamp["detail"]


def test_list_accounts_shows_entries_presence_and_live_active_without_secret_values(tmp_path):
    path = _registry(tmp_path)
    (tmp_path / ".codex" / "auth.json").parent.mkdir()
    (tmp_path / ".codex" / "auth.json").write_text("{}", encoding="utf-8")
    payload = _public(items=[{"type": "credential", "id": "cred_b", "label": "work", "value": "SECRET"}])
    data = ca.list_accounts(path, get=lambda *a, **k: payload)
    assert data["configured"] is True and [row["label"] for row in data["accounts"]] == ["personal", "work"]
    assert [row["active"] for row in data["accounts"]] == [False, True]
    assert [row["auth_present"] for row in data["accounts"]] == [True, False]
    assert data["active"]["known"] is True and data["active"]["label"] == "work"
    assert "SECRET" not in json.dumps(data)


def test_list_accounts_is_explicitly_not_known_without_a_readable_active_account(tmp_path):
    data = ca.list_accounts(_registry(tmp_path), get=lambda *a, **k: (_ for _ in ()).throw(TimeoutError()))
    assert data["active"]["known"] is False and data["active"]["status"] == "not_known"
    assert all(row["active"] is None for row in data["accounts"])
    assert "TimeoutError" in data["active"]["detail"]


def test_native_inventory_keeps_only_saved_openai_public_fields_and_native_order():
    calls = []
    payload = [
        {"id": "anthropic", "connections": [
            {"type": "credential", "id": "cred_claude", "label": "Other provider", "value": "SECRET"}]},
        {"id": "openai", "connections": [
            {"type": "credential", "id": "cred_z", "label": "Work · 雪", "method": "oauth",
             "value": {"accessToken": "SECRET"}, "active": False, "time": 0},
            {"type": "credential", "id": "cred_a", "label": "Personal", "method": "api", "active": True},
            {"type": "credential", "id": "cred_key", "label": "Key", "method": "key"},
            {"type": "credential", "id": "cred_future", "label": "Future", "method": "unknown"},
            {"type": "env", "name": "OPENAI_API_KEY", "value": "SECRET"},
            {"type": "credential", "id": "no-label"}, None,
        ]},
    ]
    original = json.dumps(payload)

    def get(path, timeout):
        calls.append((path, timeout))
        return payload

    data = ca.native_inventory(get=get)
    assert calls == [("/api/integration", None)]
    assert data["available"] is True and data["status"] == "ok" and data["error"] is None
    assert data["accounts"] == [
        {"id": "cred_z", "label": "Work · 雪", "method": "oauth"},
        {"id": "cred_a", "label": "Personal", "method": "api"},
        {"id": "cred_key", "label": "Key", "method": "key"},
        {"id": "cred_future", "label": "Future", "method": None},
    ]
    assert data["active"]["known"] is True and data["active"]["credential_id"] == "cred_z"
    assert "SECRET" not in json.dumps(data) and "cred_claude" not in json.dumps(data)
    assert json.dumps(payload) == original


@pytest.mark.parametrize("first", [
    {"type": "env", "name": "OPENAI_API_KEY", "value": "SECRET"},
    None,
    {"type": "credential", "id": "", "label": "Broken"},
    {"type": "credential", "id": None, "label": "Broken"},
    {"type": "credential", "id": [], "label": "Broken"},
    {"type": "credential", "id": {}, "label": "Broken"},
    {"type": "credential", "id": "cred_b", "label": ""},
])
def test_native_inventory_never_promotes_a_later_saved_row_to_active(first):
    data = ca.native_inventory(get=lambda *a, **k: _public([
        first, {"type": "credential", "id": "cred_a", "label": "Personal"}]))
    assert data["available"] is True and data["status"] == "not_known"
    assert data["accounts"] == [{"id": "cred_a", "label": "Personal", "method": None}]
    assert data["active"]["known"] is False and data["active"]["credential_id"] is None
    assert "SECRET" not in json.dumps(data)


def test_native_inventory_duplicate_saved_ids_is_explicitly_not_known():
    data = ca.native_inventory(get=lambda *a, **k: _public([
        {"type": "credential", "id": "cred_a", "label": "A", "value": "SECRET"},
        {"type": "credential", "id": "cred_a", "label": "B"}]))
    assert data["available"] is False and data["status"] == "not_known" and data["accounts"] == []
    assert data["active"]["known"] is False
    assert "duplicate" in data["error"] and "SECRET" not in json.dumps(data)


@pytest.mark.parametrize("mapping", ["missing", "invalid", "configured"])
def test_account_inventory_surfaces_registry_error_without_leaking_paths_or_secrets(tmp_path, mapping):
    path = tmp_path / "accounts.json"
    if mapping == "invalid":
        path.write_text('{"wrong":{"codex_home":"relative/SECRET"}}', encoding="utf-8")
    elif mapping == "configured":
        path.write_text("{}", encoding="utf-8")
    data = ca.account_inventory(path, get=lambda *a, **k: _public([
        {"type": "credential", "id": "cred_b", "label": "Work", "value": "SECRET"},
        {"type": "credential", "id": "cred_a", "label": "Personal"}]))
    assert data["available"] is True and data["mapping"] == mapping
    assert (data["registry_error"] is None) == (mapping == "configured")
    assert [row["id"] for row in data["accounts"]] == ["cred_b", "cred_a"]
    assert [row["active"] for row in data["accounts"]] == [True, False]
    assert "SECRET" not in json.dumps(data) and str(tmp_path) not in json.dumps(data)


def test_account_inventory_joins_exact_native_id_not_label_and_does_not_read_auth(tmp_path, monkeypatch):
    path = _registry(tmp_path)
    auth = tmp_path / ".codex-work/auth.json"
    auth.parent.mkdir()
    auth.write_text("not JSON; SECRET; quota enrollment existence only", encoding="utf-8")
    original_open = Path.open

    def no_auth_open(p, *args, **kwargs):
        assert p != auth, "account inventory may stat a quota login file, never open it"
        return original_open(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_auth_open)
    calls = []

    def get(route, timeout):
        calls.append((route, timeout))
        return _public([
            {"type": "credential", "id": "cred_a", "label": "work"},
            {"type": "credential", "id": "cred_b", "label": "renamed native login"},
            {"type": "credential", "id": "cred_unmapped", "label": "personal"},
        ])

    data = ca.account_inventory(path, get=get)
    assert calls == [("/api/integration", None)]
    assert data["mapping"] == "configured" and data["registry_error"] is None
    assert [row["quota"] for row in data["accounts"]] == [
        {"state": "mapped", "label": "personal", "authPresent": False},
        {"state": "mapped", "label": "work", "authPresent": True},
        {"state": "unmapped", "label": None, "authPresent": False},
    ]
    assert [row["active"] for row in data["accounts"]] == [True, False, False]
    assert str(tmp_path) not in json.dumps(data) and "SECRET" not in json.dumps(data)


def test_use_account_three_step_switch_no_verification_turn(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    active = ["cred_a"]
    calls = []

    def get(route):
        calls.append(("GET", route))
        order = [
            {"type": "credential", "id": active[0], "label": active[0], "method": "oauth"},
            {"type": "credential", "id": "cred_b" if active[0] == "cred_a" else "cred_a", "label": "other", "method": "oauth"},
        ]
        return _public(order)

    def post(route):
        calls.append(("POST", route))
        active[0] = "cred_b"
        return {"ok": True}

    res = cli.use_account(registry["work"], expected_active_id="cred_a", model="openai/gpt-6.2-sol", get=get, post=post)
    assert res["ok"] is True
    assert res["phase"] == "switched"
    assert res["attempted"] is True
    assert res["restored"] is False
    assert res["verification"] == "switched_not_verified"
    assert res["active_before"]["credential_id"] == "cred_a"
    assert res["active_after"]["credential_id"] == "cred_b"
    assert calls == [
        ("GET", "/api/integration"),
        ("POST", "/api/credential/cred_b/activate"),
        ("GET", "/api/integration"),
    ]


def test_use_account_http_refusal_and_lost_reply_no_retry_no_rollback(tmp_path):
    registry = ca.load_registry(_registry(tmp_path))
    posts = []

    def get(route):
        return _public([{"type": "credential", "id": "cred_a", "label": "personal", "method": "oauth"}])

    def refused_post(route):
        posts.append(route)
        raise urllib.error.HTTPError(route, 403, "Forbidden", {}, None)

    res = cli.use_account(registry["work"], get=get, post=refused_post)
    assert res["ok"] is False and res["phase"] == "failed" and res["restored"] is False
    assert res["nativeProblem"] == "HTTP 403" and len(posts) == 1

    posts.clear()

    def lost_post(route):
        posts.append(route)
        raise ConnectionResetError("connection reset by peer")

    lost = cli.use_account(registry["work"], get=get, post=lost_post)
    assert lost["ok"] is False and lost["phase"] == "not_known" and lost["restored"] is False
    assert lost["attempted"] is True and lost["active_after"] is None and len(posts) == 1


def test_registry_accepts_optional_chatgpt_account_id_without_inferring_from_auth_json(tmp_path, monkeypatch):
    """WO-7: optional non-secret chatgpt_account_id is loaded and listed; never inferred from codex_home/auth.json."""
    a, b = _homes(tmp_path)
    auth = Path(b) / "auth.json"
    auth.parent.mkdir(parents=True)
    auth.write_text(json.dumps({"chatgpt_account_id": "acct_secret_must_never_be_read"}), encoding="utf-8")

    original_open = Path.open

    def no_auth_open(p, *args, **kwargs):
        assert p != auth, "load_registry must never open codex_home/auth.json to infer chatgpt_account_id"
        return original_open(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_auth_open)
    reg_path = _write(tmp_path, {
        "personal": {"codex_home": a, "opencode_credential_id": "cred_a", "chatgpt_account_id": " acct_personal_1 "},
        "work": {"codex_home": b, "opencode_credential_id": "cred_b"},
    })
    loaded = ca.load_registry(reg_path)
    assert loaded["personal"].chatgpt_account_id == "acct_personal_1"
    assert loaded["work"].chatgpt_account_id is None

    listed = ca.list_accounts(reg_path, get=lambda *a, **k: _public([
        {"type": "credential", "id": "cred_a", "label": "Personal", "method": "oauth"},
    ]))
    by_label = {row["label"]: row for row in listed["accounts"]}
    assert by_label["personal"]["chatgpt_account_id"] == "acct_personal_1"
    assert by_label["work"]["chatgpt_account_id"] is None
