"""Account-aware quota integration: offline native commands and private state only."""
import json
from concurrent.futures import ThreadPoolExecutor
import sys

import pytest

import oc_usage_neon as neon

NOW = 1_800_000_000.0
NATIVE_COMMAND = neon._native_command
ENGINE_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/snap/bin"


@pytest.fixture(autouse=True)
def private_registry(tmp_path, monkeypatch):
    import oc_subscriptions as subs
    from dataclasses import replace
    monkeypatch.setenv("OC_SUBSCRIPTIONS", str(tmp_path / "subscriptions.json"))
    monkeypatch.setattr(subs.Context, "integrations", lambda self: [])
    for name in ("claude", "chatgpt"):
        monkeypatch.setitem(subs.ADAPTERS, name, replace(subs.ADAPTERS[name], discover=lambda ctx: []))


def payload(identity="one@example.invalid", fraction=.7):
    return {"status": "success", "command": {"data": {
        "email": identity, "plan_tier": "Ultra", "access_token": "NEVER RETAIN",
        "groups": [{"name": "Gemini Models", "buckets": [
            {"window": key, "remaining_fraction": fraction, "reset_time": NOW + seconds}
            for key, seconds in (("5h", 3600), ("weekly", 6 * 86400))]}]}}}


def test_one_durable_hour_shared_by_accounts_callers_and_force_like_rechecks(tmp_path):
    seen = []
    def run():
        seen.append(1)
        return payload()
    first = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=run)
    assert first["last_attempt_at"] == NOW and first["next_read_at"] == NOW + 3600
    for clock in (NOW, NOW + 1800, NOW + 3599, NOW - 100):
        assert neon.refresh_native_quota(now=clock, cache_dir=tmp_path, run=run)["last_success_at"] == NOW
    assert len(seen) == 1
    second = neon.refresh_native_quota(now=NOW + 3600, cache_dir=tmp_path,
                                      run=lambda: payload("two@example.invalid", .9))
    assert set(second["accounts"]) == {"one@example.invalid", "two@example.invalid"}
    assert second["accounts"]["one@example.invalid"]["observed_at"] == NOW
    text = (tmp_path / neon.NATIVE_STATE.name).read_text()
    assert "NEVER RETAIN" not in text and "access_token" not in text


def test_concurrent_callers_invoke_native_only_once(tmp_path):
    seen = []
    def read(_):
        return neon.refresh_native_quota(now=NOW, cache_dir=tmp_path,
                                         run=lambda: seen.append(1) or payload())
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(read, range(4)))
    assert len(seen) == 1
    assert all(row["last_attempt_at"] == NOW for row in rows)


def test_failed_attempt_keeps_previous_accounts_and_consumes_the_hour(tmp_path):
    neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=payload)
    def fail():
        raise TimeoutError("PRIVATE DIAGNOSTIC")
    failed = neon.refresh_native_quota(now=NOW + 3600, cache_dir=tmp_path, run=fail)
    assert failed["accounts"]["one@example.invalid"]["observed_at"] == NOW
    assert "PRIVATE DIAGNOSTIC" not in json.dumps(failed)
    neon.refresh_native_quota(now=NOW + 3601, cache_dir=tmp_path,
                              run=lambda: pytest.fail("No second attempt"))


def test_reservation_survives_interrupted_native_process(tmp_path):
    def interrupt():
        raise KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=interrupt)
    state = neon.refresh_native_quota(now=NOW + 1, cache_dir=tmp_path,
                                      run=lambda: pytest.fail("The reserved hour survives"))
    assert state["next_read_at"] == NOW + 3600
    assert not state["accounts"]


def test_unknown_native_identity_is_not_assigned_to_a_guessed_account(tmp_path):
    state = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=lambda: payload(None))
    assert state["last_observed_account"] is None and set(state["accounts"]) == {"unattributed"}


def test_decoder_recovery_does_not_spend_another_quota_read(tmp_path, monkeypatch):
    parser = neon.parse_native_quota
    monkeypatch.setattr(neon, "parse_native_quota", lambda *a: (_ for _ in ()).throw(ValueError()))
    assert neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=payload)["error"]
    monkeypatch.setattr(neon, "parse_native_quota", parser)
    restored = neon.refresh_native_quota(now=NOW + 10, cache_dir=tmp_path,
                                         run=lambda: pytest.fail("No re-read"))
    assert restored["accounts"]["one@example.invalid"]["observed_at"] == NOW
    assert restored["error"] is None


def test_observation_projection_keeps_its_clock_and_does_not_invent_a_refill():
    reading = {"observed_at": NOW, "provider_data": {"measurement": "native"}, "windows": [
        {"id": "5h", "percent_used": 30, "used": 30, "remaining": 70, "resets_at": NOW + 100},
        {"id": "weekly", "percent_used": 10, "used": 10, "remaining": 90, "resets_at": NOW + 86400}]}
    result = neon.project_neon_reading(reading, NOW + 200)
    assert result["observed_at"] == NOW and result["age_seconds"] == 200
    assert result["windows"][0]["remaining"] is None
    assert result["windows"][1]["remaining"] == 90
    assert reading["windows"][0]["remaining"] == 70
    old = neon.project_neon_reading(reading, NOW + 3601)
    assert old["stale"] and old["provider_data"]["observation_state"] == "historical"


def test_native_command_is_only_the_official_current_login_usage_read(monkeypatch):
    from claude_headless import antigravity
    from types import SimpleNamespace
    seen = []
    monkeypatch.setenv("GEMINI_API_KEY", "never forward")
    monkeypatch.setattr(neon.subprocess, "run", lambda command, **kwargs:
                        seen.append((command, kwargs)) or SimpleNamespace(returncode=0, stdout=json.dumps(payload())))
    result = NATIVE_COMMAND()
    assert seen[0][0] == [antigravity.CLI, "usage", "--json"]
    assert "GEMINI_API_KEY" not in seen[0][1]["env"]
    assert "NEVER RETAIN" not in json.dumps(result)


@pytest.mark.parametrize("caller", ["read_all", "read_usage"])
def test_native_callers_resolve_shared_executable_under_engine_path(tmp_path, monkeypatch, caller):
    """Run the actual native command through each registry caller, outside the service PATH."""
    from claude_headless import antigravity
    import oc_subscriptions as subs
    binary = tmp_path / "local-bin" / "agy"
    binary.parent.mkdir()
    receipt = tmp_path / "native-invocations.jsonl"
    binary.write_text(
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        f"with pathlib.Path({str(receipt)!r}).open('a') as output:\n"
        "    output.write(json.dumps({'argv': sys.argv[1:], 'path': os.environ['PATH'],\n"
        "                             'api_key_present': 'GEMINI_API_KEY' in os.environ}) + '\\n')\n"
        f"print({json.dumps(payload())!r})\n"
    )
    binary.chmod(0o700)
    monkeypatch.setattr(antigravity, "CLI", str(binary))
    monkeypatch.setattr(neon, "_native_command", NATIVE_COMMAND)
    monkeypatch.setenv("PATH", ENGINE_PATH)
    monkeypatch.setenv("GEMINI_API_KEY", "never forward")
    subs.enroll_neon("neon:personal", "one@example.invalid")
    def read():
        if caller == "read_all":
            return next(row for row in subs.read_all("neon") if row["id"] == "neon:personal")
        return subs.read_usage("neon:personal")
    first, cached = read(), read()
    assert first["provider_data"]["measurement"] == "native", first
    assert first["windows"][0]["remaining"] == 70
    assert cached["observed_at"] == first["observed_at"]
    assert [json.loads(line) for line in receipt.read_text().splitlines()] == [
        {"argv": ["usage", "--json"], "path": ENGINE_PATH, "api_key_present": False}]
    state = neon.native_state()
    assert state["next_read_at"] - state["last_attempt_at"] == 3600
    assert state["error"] is None
    assert "NEVER RETAIN" not in json.dumps(state)


def test_missing_native_executable_names_path_and_retains_prior_observations(tmp_path, monkeypatch):
    """An actual failed exec names its canonical path and consumes only the private reserved hour."""
    from claude_headless import antigravity
    first = neon.refresh_native_quota(now=NOW, cache_dir=tmp_path, run=payload)
    binary = tmp_path / "missing-local-bin" / "agy"
    monkeypatch.setattr(antigravity, "CLI", str(binary))
    monkeypatch.setattr(neon, "_native_command", NATIVE_COMMAND)
    monkeypatch.setenv("PATH", ENGINE_PATH)
    failed = neon.refresh_native_quota(now=NOW + 3600, cache_dir=tmp_path)
    assert str(binary) in failed["error"]
    assert "FileNotFoundError" in failed["error"] and "previous observations are retained" in failed["error"]
    assert failed["accounts"] == first["accounts"]
    assert failed["last_success_at"] == NOW
    assert failed["last_attempt_at"] == NOW + 3600
    assert failed["next_read_at"] == NOW + 7200
    assert neon.refresh_native_quota(now=NOW + 3601, cache_dir=tmp_path) == failed


def test_operator_declaration_binds_only_future_observations_and_never_switches_auth(tmp_path):
    import oc_subscriptions as subs
    subs.enroll_neon("neon:personal")
    subs.enroll_neon("neon:work")
    original = neon.refresh_native_quota(now=NOW, run=lambda: payload(None))
    assert set(original["accounts"]) == {"unattributed"}
    declared = subs.declare_neon("neon:personal", now=NOW + 5)
    assert declared["kind"] == "operator_declared"
    cached = neon.refresh_native_quota(now=NOW + 6, run=lambda: pytest.fail("No extra quota read"))
    assert set(cached["accounts"]) == {"unattributed"}
    first = neon.refresh_native_quota(now=NOW + 3600, run=lambda: payload(None))
    assert first["accounts"]["declared:personal"]["attribution"]["declared_at"] == NOW + 5
    subs.declare_neon("neon:work", now=NOW + 3605)
    second = neon.refresh_native_quota(now=NOW + 7200, run=lambda: payload(None, .8))
    assert second["accounts"]["declared:personal"]["observed_at"] == NOW + 3600
    assert second["accounts"]["declared:work"]["observed_at"] == NOW + 7200
    assert subs.neon_declaration()["label"] == "work"
    assert subs.switch_account("neon:personal")["command"] == "agy acp --login"
    assert subs.neon_declaration()["label"] == "work"


def test_enrollment_and_observation_discovery_share_one_registry_identity(tmp_path):
    import oc_subscriptions as subs
    neon.refresh_native_quota(now=NOW, run=payload)
    subs.enroll_neon("neon:personal", "one@example.invalid")
    accounts = [row for row in subs.load().accounts if row.provider == "neon"]
    assert [row.label for row in accounts] == ["personal", "host"]
    assert accounts[0].credentials[0]["id"] == "one@example.invalid"
    assert subs.status("neon:personal")[0]["active"] is None


def test_named_hand_import_is_independent_from_pooled_history_and_keeps_its_clock(tmp_path, monkeypatch):
    monkeypatch.setattr(neon, "read_history", lambda **kwargs: pytest.fail("No pooled fit for a named account"))
    hand = {"bucket": "Gemini Models", "taken_at": NOW, "taken_by": "Operator by hand",
            "windows": {key: {"remaining_fraction": 1, "resets_at": NOW + seconds}
                        for key, seconds in (("5h", 3600), ("weekly", 6 * 86400))}}
    neon.import_manual_reading(hand, account="personal", cache_dir=tmp_path)
    reading = neon.neon_usage(account="personal", now=NOW + 20, cache_dir=tmp_path)
    assert reading["provider_data"]["measurement"] == "manual"
    assert reading["observed_at"] == NOW and reading["windows"][0]["remaining"] == 100
    old = neon.project_neon_reading(reading, NOW + 901)
    assert old["stale"] and old["observed_at"] == NOW
    assert old["provider_data"]["manual_reading"]["taken_by"] == "Operator by hand"


def test_neon_quota_serialization_preserves_observation_and_attribution():
    import usage_db_quota as quota
    reading = {"id": "neon:personal", "provider": "neon", "account": {"label": "personal"},
               "ok": True, "observed_at": NOW, "age_seconds": 20, "windows": [
                   {"id": "weekly", "unit": "percent", "used": 20, "remaining": 80, "percent_used": 20}],
               "provider_data": {"measurement": "native", "estimated": False,
                                 "attribution": {"kind": "operator_declared", "declared_at": NOW - 10}}}
    rows = quota._rows_from_reading(reading, "test", sampled_at=NOW + 20)
    assert rows[0]["observed_at"] == NOW
    raw = rows[0]["raw"]
    raw = json.loads(raw) if isinstance(raw, str) else raw
    assert raw["provider_data"]["attribution"]["kind"] == "operator_declared"
    assert raw["estimated"] is False


def test_named_accounts_do_not_multiply_pooled_capacity_or_invent_zero_burn(tmp_path, monkeypatch):
    import oc_posture as posture
    import usage_db_store
    import usage_db_quota as quota
    known = {"id": "neon:home", "provider": "neon", "ok": True, "stale": False,
             "observed_at": NOW - 30, "age_seconds": 30, "source": "native quota fixture",
             "account": {"label": "home", "origin": "file", "active": True},
             "provider_data": {"measurement": "native", "estimated": False,
                               "attribution": {"kind": "operator_declared", "label": "home"}},
             "windows": [{"id": "weekly", "kind": "weekly", "seconds": 604800,
                          "unit": "percent", "percent_used": 20, "resets_at": NOW + 5 * 86400}]}
    unknown = [{"id": "neon:" + label, "ok": False, "source": "no observation", "windows": [],
                "account": {"label": label, "origin": "file"},
                "provider_data": {"measurement": "unknown"}} for label in ("office", "third")]
    pool = {**known, "id": "neon:host", "account": {"label": "host", "origin": "discovered"},
            "provider_data": {"measurement": "pooled_estimate", "estimated": True},
            "windows": [{**known["windows"][0], "percent_used": 95}]}
    monkeypatch.setattr(posture, "subscription_readings", lambda *a, **kw: [known, *unknown, pool])
    db = usage_db_store.connect(tmp_path / "ledger.sqlite3")
    quota.ensure_schema(db)
    quota.import_reading(db, known, source="fixture", sampled_at=NOW - 10)
    report = posture.build_posture(db, now=NOW, replay=False, queue=None, queue_source="fixture",
                                   queue_error=None, view={}, view_error=None, cards={})
    family = next(row for row in report["families"] if row["family"] == "neon")
    weekly = next(row for row in family["windows"] if row["window"] == "weekly")
    assert family["enrolled_account_count"] == 3
    assert family["active_account"] == "home"
    assert family["band"] is None and weekly["burn_h6"] is None
    assert weekly["line"] == pytest.approx((95 - 20) / (5 * 24))
    assert not any(row["account"] == "host" for row in weekly["logins"])
    assert len(family["accounts"]) == 4
    db.close()


def test_ordinary_usage_and_focused_usage_publish_the_same_neon_accounts(monkeypatch, capsys):
    import oc_usage
    neon.refresh_native_quota(now=NOW, run=lambda: payload(None))
    monkeypatch.setattr(oc_usage, "account_usage", lambda *a, **kw: ({"ok": False}, None))
    monkeypatch.setattr(oc_usage, "chatgpt_account_usage", lambda *a, **kw: {"ok": False})
    monkeypatch.setattr(oc_usage, "claude_account_census", lambda *a, **kw: [])
    monkeypatch.setattr(oc_usage.oc_usage_api, "read_all", lambda: {"neon": neon.neon_usage(now=NOW)})
    oc_usage.main(["--json"])
    ordinary = json.loads(capsys.readouterr().out)
    assert {row["id"] for row in ordinary["subscriptions"]["accounts"]} == {"neon:host", "neon:unattributed"}
    assert oc_usage.main(["--provider", "neon", "--json"]) == 0
    focused = json.loads(capsys.readouterr().out)
    native = next(row for row in focused["subscriptions"]["accounts"] if row["id"] == "neon:unattributed")
    assert native["provider_data"]["measurement"] == "native"
    assert native["windows"][0]["remaining"] == 70
    assert native["account"]["identity"] is None


def test_cli_enrollment_and_declaration_are_metadata_only(capsys):
    import oc_subscriptions as subs
    assert subs.main(["enroll", "neon:home", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["native_authentication_changed"] is False
    assert subs.main(["use", "neon:home", "--mode", "record", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["proof"]["kind"] == "operator_declared" and result["attempted"] is False
    assert neon.native_state().get("last_attempt_at") is None


def test_unattributed_native_quota_is_not_described_as_a_named_account(tmp_path, monkeypatch):
    import oc_posture as posture
    import usage_db_store
    import usage_db_quota as quota
    reading = {"id": "neon:unattributed", "provider": "neon", "ok": True, "source": "native fixture",
               "account": {"label": "unattributed", "origin": "discovered"},
               "provider_data": {"measurement": "native"}, "windows": [
                   {"id": "weekly", "kind": "weekly", "percent_used": 10, "resets_at": NOW + 86400}]}
    monkeypatch.setattr(posture, "subscription_readings", lambda *a, **kw: [reading])
    db = usage_db_store.connect(tmp_path / "unattributed.sqlite3")
    quota.ensure_schema(db)
    report = posture.build_posture(db, now=NOW, replay=False, queue=None, queue_source="fixture",
                                   queue_error=None, view={}, view_error=None, cards={})
    family = next(row for row in report["families"] if row["family"] == "neon")
    assert family["enrolled_account_count"] == 0 and family["active_account"] is None
    assert family["band_scope"] == "current native observation; account identity unknown"
    assert family["band"] is None
    db.close()
