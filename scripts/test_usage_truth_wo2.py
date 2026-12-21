"""Locked usage truth revision 5, proofs 6–10. All owners have inert fixture inputs."""
import copy
import json
import sqlite3
from types import SimpleNamespace

import pytest

import oc_subscriptions as subscriptions
import oc_usage
import oc_usage_db
import usage_db_quota as quota
import usage_db_store as store

T = 1_800_000_000.0


def reading(ref="neon:third", *, ok=True, observed=T, percent=73):
    provider, label = ref.split(":", 1)
    return {
        "id": ref, "provider": provider, "account": {"label": label, "active": True, "plan": "fixture"},
        "ok": ok, "status": "ok" if ok else "auth_needed", "observed_at": observed,
        "provider_data": {"signed_in": ok}, "windows": [{
            "id": "weekly", "label": "weekly", "kind": "weekly", "seconds": 604800,
            "scope": "account", "unit": "percent", "used": percent, "limit": 100,
            "remaining": 100 - percent, "percent_used": percent, "resets_at": T + 604800,
        }], "balances": [],
    }


def snapshot(*items):
    return {"schemaVersion": 1, "generated_at": T, "registry": {"source": "file"},
            "engines": {"unused": True}, "providers": [
                {"provider": p, "active": next((r["id"] for r in items if r["provider"] == p and r["account"]["active"]), None),
                 "accounts": [r["id"] for r in items if r["provider"] == p]}
                for p in dict.fromkeys(r["provider"] for r in items)], "accounts": list(items)}


def persist(db, r, sampled, key=None):
    quota._persist(db, quota._rows_from_reading(r, "fixture", sampled, account_override=key or r["id"]), sampled)
    db.commit()


@pytest.fixture
def db(tmp_path):
    conn = store.connect(tmp_path / "usage.sqlite")
    yield conn
    conn.close()


def test_proof6_build_default_and_sample_command_use_full_snapshot(db, tmp_path, monkeypatch):
    import usage_db_claude
    import usage_db_horizon
    import usage_db_lines
    import usage_db_phases
    import usage_db_prices
    payload = snapshot(reading(), reading("neon:signed-out", ok=False))
    calls = []
    monkeypatch.setattr(subscriptions, "snapshot", lambda: calls.append("snapshot") or copy.deepcopy(payload))
    # Any subprocess is a regression, not a way to read real accounts.
    import subprocess
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("The sampler ran a subprocess"))
    for name in ("discover_sessions", "classify_sessions", "ingest_opencode", "ingest_neon",
                 "ingest_tap", "ingest_proxy_login_observations", "ingest_refusals"):
        monkeypatch.setattr(oc_usage_db, name, lambda *a, **k: {})
    monkeypatch.setattr(usage_db_claude, "ingest_claude", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_phases, "stamp_phases", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_lines, "label_lines", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "load_catalog", lambda *a, **k: usage_db_prices.Catalog({}))
    monkeypatch.setattr(oc_usage_db, "seed_prices", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "price_calls", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "settle_sessions", lambda *a, **k: {"reached": True})
    monkeypatch.setattr(oc_usage_db, "retire_tap_files", lambda *a, **k: [])
    monkeypatch.setattr(usage_db_horizon, "run_daily", lambda *a, **k: {})
    registry = tmp_path / "subscriptions.json"
    registry.write_text('{"schemaVersion": 1, "accounts": []}')
    result = oc_usage_db.build(db, SimpleNamespace(program=None, tap=tmp_path / "tap"), T-10, T+10,
                               room=object(), registry_path=registry)
    assert calls == ["snapshot"]
    assert result["settlement"] == {"reached": True}
    assert [tuple(r) for r in db.execute("SELECT account, observed_at FROM quota_readings")] == [("neon:third", T)]
    path = tmp_path / "command.sqlite"
    store.connect(path).close()
    assert oc_usage_db.main(["sample", "--db", str(path), "--json"]) == 0
    assert calls == ["snapshot", "snapshot"]
    result = quota.sample(db, snapshot=subscriptions.snapshot)
    assert result["repeated"] == 1
    assert db.execute("SELECT count(*) FROM quota_readings").fetchone()[0] == 1


def test_proof7_saved_selection_raw_clocks_ownership_and_error(db, tmp_path):
    legacy = reading(observed=None, percent=81)
    legacy["windows"][0].update(scope="model", model="fable", label="Fable weekly")
    legacy["balances"] = [{"id": "cash", "kind": "prepaid", "currency": "USD", "total": 20, "remaining": 13}]
    for at in (T-300, T-200, T-100):
        persist(db, legacy, at)
    persist(db, reading(percent=11), T)
    persist(db, reading(percent=99), T+100, key="third")
    early = quota.saved_readings(db, until=T-50)["neon:third"]
    w = early["windows"][0]
    assert w["observed_at"] is None and w["last_sampled_at"] == T-100
    assert w["percent_used"] == 81 and w["raw"]["window"] == legacy["windows"][0]
    assert early["balances"][0]["raw"]["balance"] == legacy["balances"][0]
    assert list(quota.saved_readings(db)) == ["neon:third"]
    assert quota.saved_readings(db)["neon:third"]["windows"][0]["percent_used"] == 11
    assert quota.saved_readings(db, ["neon:absent"]) == {}
    assert db.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(quota.SavedReadingsError):
        quota.saved_readings(tmp_path / "missing" / "store.sqlite")
    wrong = tmp_path / "wrong-schema.sqlite"
    sqlite3.connect(wrong).close()
    with pytest.raises(quota.SavedReadingsError):
        quota.saved_readings(wrong)
    empty = store.connect(tmp_path / "empty.sqlite")
    assert quota.saved_readings(empty) == {}
    empty.close()


def test_proof6_sqlite_failure_rolls_back_the_whole_sample(db):
    db.execute("CREATE TRIGGER refuse_sample BEFORE INSERT ON quota_samples BEGIN SELECT RAISE(ABORT, 'fixture failure'); END")
    db.commit()
    with pytest.raises(sqlite3.Error, match="fixture failure"):
        quota.sample(db, snapshot=lambda: snapshot(reading()))
    assert db.execute("SELECT count(*) FROM quota_readings").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM quota_samples").fetchone()[0] == 0


def test_proof8_reply_live_saved_active_and_unreadable(db, tmp_path, monkeypatch):
    persist(db, reading(), T)
    items = [reading(ok=False), reading("claude:work")]
    monkeypatch.setattr(subscriptions, "snapshot", lambda provider=None, *, include_engines=True: {
        key: value for key, value in snapshot(*copy.deepcopy(items)).items()
        if include_engines or key != "engines"
    })
    result = subscriptions.readings(db=db)
    assert result["backend"] == "usage" and "engines" not in result
    assert "saved" in result["accounts"][0] and "saved" not in result["accounts"][1]
    assert result["providers"][0]["active"] == "neon:third"
    result = subscriptions.readings(db=tmp_path / "missing" / "ledger")
    assert len(result["accounts"]) == 2 and result["saved_error"]
    assert all("saved" not in r for r in result["accounts"])
    with pytest.raises(subscriptions.RegistryError):
        subscriptions.readings(account="third", db=db)


def test_proof9_main_reply_exit_and_saved_tables(db, monkeypatch, capsys):
    persist(db, reading(), T)
    persist(db, reading("kimi:night"), T)
    items = [reading(ok=False), reading("kimi:night", ok=False)]
    monkeypatch.setattr(subscriptions, "snapshot", lambda provider=None, *, include_engines=True: {
        key: value for key, value in snapshot(*copy.deepcopy(items)).items()
        if include_engines or key != "engines"
    })
    expected = subscriptions.readings(db=db)
    original = subscriptions.readings
    monkeypatch.setattr(subscriptions, "readings", lambda **kw: original(db=db, **kw))
    assert oc_usage.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert oc_usage.main([]) == 0
    table = capsys.readouterr().out
    assert all(word in table for word in ("third", "night", "saved", "73", "2027"))
    def selected(ref, **kw):
        if ref == "neon:nobody":
            raise subscriptions.RegistryError("unknown enrollment: neon:nobody")
        return reading(ref, ok=False)
    monkeypatch.setattr(subscriptions, "read_usage", selected)
    monkeypatch.setattr(subscriptions, "_current_registry", lambda *a: subscriptions.Registry([], "file", "fixture", None, []))
    assert oc_usage.main(["--json", "--account", "neon:third"]) == 0
    assert json.loads(capsys.readouterr().out)["accounts"][0]["saved"]["windows"][0]["percent_used"] == 73
    assert oc_usage.main(["--json", "--account", "neon:nobody"]) == 1
    assert json.loads(capsys.readouterr().out)["status"] == "registry_error"
    monkeypatch.setattr(subscriptions, "readings", lambda **kw: original(db="/missing/fixture/ledger", **kw))
    assert oc_usage.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["saved_error"]


def test_proof9_main_signed_out_endpoint_renders_the_owner_reply(monkeypatch, capsys):
    """The red leg reaches main itself, with the former native path inert for baseline isolation."""
    item = reading(ok=False)
    item["saved"] = {"id": item["id"], "provider": "neon", "windows": [
        {**item["windows"][0], "observed_at": T-100, "last_sampled_at": T-50}], "balances": []}
    item["windows"] = []
    expected = snapshot(item)
    expected.pop("engines")
    expected.update(backend="usage", saved_error=None)
    calls = []
    monkeypatch.setattr(subscriptions, "readings",
                        lambda **kw: calls.append(kw) or copy.deepcopy(expected), raising=False)
    monkeypatch.setattr(oc_usage, "_neon_single_account_usage",
                        lambda label, **kw: copy.deepcopy(item), raising=False)
    assert oc_usage.main(["--json", "--account", "neon:third"]) == 0
    assert json.loads(capsys.readouterr().out) == expected
    assert calls == [{"provider": None, "account": "neon:third"}]


def test_proof10_pace_delegates_and_uses_selected_description(db, monkeypatch):
    persist(db, reading(percent=10), T)
    legacy = reading(observed=None, percent=86)
    legacy["windows"][0].update(scope="model", model="fable", kind="weekly", seconds=604800)
    persist(db, legacy, T+10)
    persist(db, reading(percent=99), T+20, key="third")
    persist(db, reading("claude:old", observed=None, percent=12), T)
    rows = quota.display_pace(db, now=T+30)
    row = next(r for r in rows if r["account"] == "neon:third")
    assert row["used_percent"] == 86
    assert {r["account"] for r in rows} == {"neon:third", "claude:old"}
    identity = quota.normalize_window_identity("neon", legacy["windows"][0])
    assert (row["window_scope"], row["window_kind"], row["window_seconds"]) == (
        identity["scope"], identity["kind"], identity["seconds"])
    monkeypatch.setattr(quota, "saved_readings", lambda *a, **k: {})
    assert quota.display_pace(db, now=T+30) == []


def test_ruling_m25797_build_never_fills_billing_evidence(db, tmp_path, monkeypatch):
    """The full build must not undo C2 after the ingest writers omit billing keys."""
    import usage_db_claude
    import usage_db_horizon
    import usage_db_lines
    import usage_db_phases
    import usage_db_prices
    db.execute("INSERT INTO sessions(id, backend) VALUES('fixture-session', 'opencode')")
    for cid, evidence in (("new", None), ("history", "recorded payer evidence")):
        db.execute("INSERT INTO calls(id, session_id, source, timestamp, provider, model, billing_evidence) VALUES(?,?,?,?,?,?,?)",
                   (cid, "fixture-session", "opencode", T, "openai", "fixture", evidence))
    db.commit()
    for name in ("discover_sessions", "classify_sessions", "ingest_opencode", "ingest_neon", "ingest_tap",
                 "ingest_proxy_login_observations", "ingest_refusals", "settle_sessions"):
        monkeypatch.setattr(oc_usage_db, name, lambda *a, **k: {})
    monkeypatch.setattr(usage_db_claude, "ingest_claude", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_phases, "stamp_phases", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_lines, "label_lines", lambda *a, **k: {})
    monkeypatch.setattr(oc_usage_db, "load_catalog", lambda *a, **k: usage_db_prices.Catalog({}))
    monkeypatch.setattr(oc_usage_db, "seed_prices", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "price_calls", lambda *a, **k: None)
    monkeypatch.setattr(oc_usage_db, "retire_tap_files", lambda *a, **k: [])
    monkeypatch.setattr(usage_db_horizon, "run_daily", lambda *a, **k: {})
    registry = tmp_path / "subscriptions.json"
    registry.write_text('{"schemaVersion": 1, "accounts": []}')
    oc_usage_db.build(db, SimpleNamespace(program=None, tap=tmp_path / "tap"), T-10, T+10,
                      room=object(), sampler=lambda conn: {"ok": True}, registry_path=registry)
    assert db.execute("SELECT billing_evidence FROM calls WHERE id='new'").fetchone()[0] is None
    assert db.execute("SELECT billing_evidence FROM calls WHERE id='history'").fetchone()[0] == "recorded payer evidence"


def test_round1_compact_registry_rows_ignore_raw_account_shape(db):
    compact = {"id": "neon:third", "provider": "neon", "status": "ok",
               "windows": [{"id": "weekly", "percent_used": 95.8, "remaining": 4.2,
                            "resets_at": T + 604800}]}
    persist(db, compact, T - 100)
    persist(db, compact, T - 50, key="third")
    raw = json.loads(db.execute("SELECT raw FROM quota_readings WHERE account='neon:third'").fetchone()[0])
    assert raw["account"] == {"label": "neon:third"}
    before = list(db.iterdump())
    for ids in (None, ["neon:third", "third"]):
        saved = quota.saved_readings(db, ids)
        assert list(saved) == ["neon:third"]
        window = saved["neon:third"]["windows"][0]
        assert window["percent_used"] == 95.8
        assert window["observed_at"] is None and window["last_sampled_at"] == T - 100
        assert window["raw"]["window"] == compact["windows"][0]
    assert [row["account"] for row in quota.display_pace(db, now=T)] == ["neon:third"]
    assert list(db.iterdump()) == before


@pytest.mark.parametrize("verbose", [False, True])
def test_round1_saved_error_is_printed_once_for_the_reply(verbose):
    payload = snapshot(reading("claude:work"), reading("neon:third", ok=False))
    payload["saved_error"] = "fixture ledger unavailable"
    text = "\n".join(oc_usage._render_readings(payload, verbose=verbose))
    assert text.count("saved readings unavailable: fixture ledger unavailable") == 1
    assert "claude / work" in text and "neon / third" in text
