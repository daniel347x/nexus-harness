"""Locked usage truth revision 5: route and Tokens production interfaces with fixture data only."""
import scratch_settings  # noqa: F401
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import server
import pane_tokens
import oc_subscriptions
import usage_db_quota
from usage_db_store import connect

T = 1_800_000_000.0


@pytest.mark.parametrize("query, flags", [("", []), ("provider=neon", ["--provider", "neon"]),
                                         ("account=claude:x", ["--account", "claude:x"])])
@pytest.mark.parametrize("exit_code, status", [(0, 200), (1, 503)])
def test_proof11_route(query, flags, exit_code, status, monkeypatch):
    payload = {"schemaVersion": 1, "backend": "usage", "accounts": [
        {"id": "neon:x", "status": "auth_needed", "saved": {"windows": [{"percent_used": 81}]}}]}
    calls = []
    monkeypatch.setattr(server.subprocess, "run", lambda cmd, **kw: calls.append(cmd) or
                        SimpleNamespace(returncode=exit_code, stdout=json.dumps(payload), stderr="fixture"))
    handler = object.__new__(server.Handler)
    handler.command, handler.server = "GET", SimpleNamespace()
    handler._json = lambda code, body: (code, body)
    assert handler._usage_route(query) == (status, payload)
    assert calls[0][2:] == ["usage", "--json", *flags]
    for bad in ("refresh=1", "provider=neon&account=neon:x", "account=x", "provider=neon&provider=claude", "other=x"):
        with pytest.raises(server.ReaderError) as error:
            handler._usage_route(bad)
        assert error.value.code == 400


def test_proof11_retired_route_and_unparsed_failure(monkeypatch):
    assert 'path == "/api/chatgpt/usage"' not in Path(server.__file__).read_text()
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **k: SimpleNamespace(returncode=1, stdout="not JSON", stderr="fixture"))
    handler = object.__new__(server.Handler)
    handler.command, handler.server = "GET", SimpleNamespace()
    handler._json = lambda code, body: (code, body)
    code, body = handler._usage_route("")
    assert code == 503 and body["status"] == "request_failed"


def test_proof13_tokens_saved_inventory_series_aliases_and_weeks(tmp_path, monkeypatch):
    registry = [
        SimpleNamespace(id="neon:third", provider="neon", label="third"),
        SimpleNamespace(id="claude:work", provider="claude", label="work"),
    ]
    monkeypatch.setattr(oc_subscriptions, "accounts", lambda *a, **k: registry if not a else [registry[1]])
    conn = connect(tmp_path / "ledger")
    def persist(ref, observed, sampled, percent=81, key=None):
        provider, label = ref.split(":", 1)
        reading = {"id": ref, "provider": provider, "account": {"label": label, "origin": "enrolled"},
                   "status": "ok", "observed_at": observed, "windows": [
                       {"id": "weekly", "label": "weekly", "kind": "weekly", "seconds": 604800,
                        "unit": "percent", "percent_used": percent, "resets_at": T+604800},
                       {"id": "fable", "label": "Fable weekly", "scope": "model", "model": "fable", "kind": "weekly",
                        "seconds": 604800, "unit": "percent", "percent_used": 22, "resets_at": T+604800}]}
        rows = usage_db_quota._rows_from_reading(reading, "fixture", sampled, account_override=key or ref)
        usage_db_quota._persist(conn, rows, sampled)
        conn.commit()
    persist("neon:third", None, T-100)
    persist("claude:work", None, T-100)
    lib = pane_tokens._Lib()
    burn = pane_tokens._burn(conn, lib, pane_tokens.RequestWork(), (T-3600, 900, 4), T, T)
    pills = [p for p in burn["pills"] if p["account"] == "neon:third"]
    assert pills and any(p["now"].get("windows") for p in pills)
    assert all(not w["periods"] for p in pills for w in p["windows"])
    persist("neon:third", T-10, T-5)
    # Native legacy bare-label series keys join the registry id, without a guessed identity.
    persist("neon:third", T-9, T-4, key="third")
    burn = pane_tokens._burn(conn, lib, pane_tokens.RequestWork(), (T-3600, 900, 4), T, T)
    assert len([p for p in burn["pills"] if p["account"] == "neon:third" and not p["model"]]) == 1
    assert not any(p["account"] == "third" for p in burn["pills"])
    # In-interval registry-id and bare-label rows remain the same identity even after enrollment is disabled.
    monkeypatch.setattr(oc_subscriptions, "accounts", lambda *a, **k: [])
    disabled = pane_tokens._burn(conn, lib, pane_tokens.RequestWork(), (T-3600, 900, 4), T, T)
    assert len([p for p in disabled["pills"] if p["account"] == "neon:third" and not p["model"]]) == 1
    assert not any(p["account"] == "third" for p in disabled["pills"])
    monkeypatch.setattr(oc_subscriptions, "accounts", lambda *a, **k: registry if not a else [registry[1]])
    marks = pane_tokens.Directory._marks(conn)
    assert marks["claudeWeeks"] == [{"account": "work", "from": T, "resetsAt": T+604800}]
    conn.close()


@pytest.mark.parametrize("compact_account", [False, True])
def test_round1_single_subscription_keeps_unlabelled_calls_and_family_name(tmp_path, monkeypatch, compact_account):
    registry = [SimpleNamespace(id="kimi:main", provider="kimi", label="main", origin="file")]
    monkeypatch.setattr(oc_subscriptions, "accounts", lambda *a, **k: registry)
    conn = connect(tmp_path / "single-subscription.sqlite")
    try:
        reading = {"id": "kimi:main", "provider": "kimi", "status": "ok",
                   "windows": [{"id": "weekly", "percent_used": 70, "resets_at": T + 604800}]}
        if not compact_account:
            reading["account"] = {"label": "main", "origin": "file"}
        usage_db_quota._persist(conn, usage_db_quota._rows_from_reading(
            reading, "fixture", T - 50, account_override="kimi:main"), T - 50)
        conn.execute("INSERT INTO sessions(id, backend) VALUES('fixture-session', 'opencode')")
        conn.execute("INSERT INTO calls(id, session_id, source, timestamp, provider, model, api_proxy_usd) "
                     "VALUES('single-call', 'fixture-session', 'fixture', ?, 'kimi-code-plan-global', 'kimi-fixture', 1)", (T - 100,))
        conn.commit()
        result = pane_tokens._burn(conn, pane_tokens._Lib(), pane_tokens.RequestWork(),
                                   (T - 3600, 900, 4), T, T)
        pill = next(p for p in result["pills"] if p["account"] == "kimi:main")
        assert pill["trips"] == 1 and result["unmatched"] == []
        assert pill["name"] == "Kimi"
    finally:
        conn.close()


def test_round1_sparse_edge_keeps_the_richer_meter_description():
    typed = ("window", "weekly", None, "general", None, "weekly")
    rich = pane_tokens._meter_description("kimi", "kimi:main", "weekly", {
        "window": {"label": "Weekly allowance", "kind": "weekly", "scope": "account",
                   "seconds": 604800, "percent_resolution": 0.1},
        "account": {"origin": "file"},
    }, "percent", 100, typed, (True, T - 100), [(T - 200, 40, T + 604800)])
    sparse = pane_tokens._meter_description("kimi", "kimi:main", "weekly", {
        "window": {"id": "weekly", "percent_used": 70},
    }, "percent", 100, typed, (True, T - 50), [])
    sparse["edge"] = {"percent_used": 70}
    accounts, _, _ = pane_tokens._burn_accounts(pane_tokens._Lib(), [rich, sparse])
    meter = accounts[0]["windows"]["weekly"]
    assert (meter["label"], meter["kind"], meter["scope"], meter["resolution"]) == (
        "Weekly allowance", "weekly", "account", 0.1)
    assert meter["edge"] == {"percent_used": 70}
    assert meter["points"] == [(T - 200, 40, T + 604800)]
