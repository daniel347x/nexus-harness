"""The pools cockpit is local and read-only unless a named publish was requested."""
from __future__ import annotations

import asyncio
import importlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from test_allocator_windows import NOW, DAY, account, window, usage, ledger  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent))


def module():
    return importlib.import_module("allocator_status")


def running():
    return {"status": "ok", "sessions": [
        {"sid": "s1", "program": "[ap:PROG]", "owner_kind": "program", "role": "implementer",
         "agent": "quick-sol61-fast-xhigh", "pool": "chatgpt:work",
         "model": {"providerID": "openai", "id": "gpt-6.1-sol-fast", "variant": "xhigh"}},
        {"sid": "s2", "program": "[ap:PROG]", "owner_kind": "program", "role": "helper", "pool": "go",
         "model": {"providerID": "opencode-go", "id": "deepseek-v4.1-flash", "variant": "max"}}],
        "notes": [], "claude_default_for_new_work": "third"}


@pytest.fixture
def db_path(tmp_path):
    path = tmp_path / "usage.sqlite"
    db = sqlite3.connect(path)
    db.executescript("""
      CREATE TABLE calls (id TEXT, session_id TEXT, timestamp REAL, provider TEXT, billing_account TEXT,
        model TEXT, thinking_level TEXT, api_proxy_usd REAL, glm_credits REAL, source_cost_usd REAL);
      CREATE TABLE sessions (id TEXT, program_root TEXT, seat_role TEXT, agent TEXT);
      CREATE TABLE programs (id TEXT, name TEXT);
      INSERT INTO programs VALUES ('[ap:PROG]', 'The running program');
      INSERT INTO sessions VALUES ('s1', '[ap:PROG]', 'implementer', 'quick-sol61-fast-xhigh');
      INSERT INTO sessions VALUES ('s2', '[ap:PROG]', 'helper', 'quick-ds41go-flash');
      INSERT INTO sessions VALUES ('s3', NULL, 'Manager', 'manager');
      INSERT INTO sessions VALUES ('s4', '[ap:PROG]', 'findings auditor', 'glm');
      INSERT INTO sessions VALUES ('s5', '[ap:PROG]', 'helper', 'openrouter');
    """)
    rows = [("1", "s1", NOW - 1800, "openai", "personal", "gpt-6.1-sol-fast", "xhigh", 2, None, None),
            ("2", "s1", NOW - 7200, "openai", "personal", "gpt-6.1-sol-fast", "xhigh", 3, None, None),
            ("3", "s1", NOW - 25200, "openai", "personal", "gpt-6.1-sol-fast", "xhigh", 4, None, None),
            ("4", "s2", NOW - 600, "opencode-go", "go", "deepseek-v4.1-flash", "max", .5, None, None),
            ("5", "s3", NOW - 100, "anthropic", "work", "claude-opus-5-5", "xhigh", 6, None, None),
            ("6", "s4", NOW - 50, "zai-coding-plan", "main", "glm-5.3", "max", .3, 1000, None),
            ("7", "s5", NOW - 40, "openrouter", "main", "deepseek-v4.1-flash", "max", .4, None, .25)]
    db.executemany("INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?)", rows)
    db.commit()
    db.close()
    return path


def test_report_and_render_show_every_window_and_binding(usage, ledger, db_path):
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    assert report["schema"] == "allocator-status/1"
    assert len(report["accounts"]) == 10
    text = module().render_status(report)
    assert "95% line" in text
    assert "binding" in text and "Fable" in text and "five-hour" in text
    assert "your 10 points a day held back" in text
    assert "$20 a day" in text and "wallet" in text and "off" in text
    assert "stale" in text and "estimate" in text
    assert all(a["id"] in text for a in report["accounts"])


def test_dated_ninety_percent_does_not_advertise_a_watch(usage, ledger, db_path):
    usage["subscriptions"]["accounts"][0]["windows"][0]["used"] = 90
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    text = module().render_status(report)
    weekly = next(w for w in report["windows"] if w["id"] == "claude:personal/weekly")
    assert not weekly["would_hold_new_launches"]
    assert "would hold new launches" not in text
    assert "read-only" in text
    assert report["actions"] == []


def test_pace_range_is_passed_through_not_recomputed(usage, ledger, db_path):
    raw = usage["subscriptions"]["accounts"][0]["windows"][0]
    raw["pace"] = {"burn_per_hour": {"h1": {"rate": 5}}, "state": "hot",
                   "projected_percent_at_reset": {"h1": 94, "h6": 96, "h24": 95}}
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    row = next(w for w in report["windows"] if w["id"] == "claude:personal/weekly")
    assert row["pace"] == raw["pace"]
    assert row["lands"] == [94, 96]
    assert row["state"] == "on line"
    assert "94–96%" in module().render_status(report)


def test_burn_is_by_historical_pool_role_model_and_level(usage, ledger, db_path):
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    burns = report["programs"][0]["burn"]
    gpt = next(b for b in burns if b["seat"] == "gpt-6.1-sol-fast@xhigh")
    assert gpt["pool"] == "chatgpt:personal"  # not today's active work login
    assert gpt["role"] == "implementer"
    assert gpt["amounts"] == {"h1": 2, "h6": 5, "h24": 9}
    assert gpt["unit"] == "api_proxy_usd" and gpt["basis"] == "estimate"
    glm = next(b for b in burns if b["pool"] == "zai:main")
    assert glm["amounts"]["h1"] == 1000 and glm["unit"] == "credits"
    router = next(b for b in burns if b["pool"] == "openrouter:main")
    assert router["amounts"]["h1"] == .25 and router["unit"] == "usd"
    assert not any(b["pool"].startswith("claude:") for b in burns)


def test_ledger_is_opened_read_only_and_not_rebuilt(usage, ledger, db_path, monkeypatch):
    original = sqlite3.connect
    seen = []
    def connect(target, *args, **kwargs):
        seen.append((str(target), kwargs.get("uri")))
        assert "mode=ro" in str(target) and kwargs.get("uri")
        return original(target, *args, **kwargs)
    monkeypatch.setattr(sqlite3, "connect", connect)
    module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    assert seen


def test_missing_ledger_and_missing_meters_do_not_block_the_screen(usage, ledger, tmp_path):
    usage["subscriptions"]["accounts"][0].update(windows=[], balances=[], ok=False, status="unavailable")
    report = module().build_status(usage, running(), now=NOW, ledger_path=tmp_path / "missing",
                                   ledger_settings=ledger)
    text = module().render_status(report)
    assert "claude:personal" in text and "unavailable" in text
    assert "ledger" in text.lower() and report["actions"] == []
    assert not (tmp_path / "missing").exists()


def test_expiring_room_says_what_is_known_without_inventing_permissions(usage, ledger, db_path):
    raw = usage["subscriptions"]["accounts"][6]["windows"][1]  # z.ai weekly
    assert raw["unit"] == "credits"
    raw["resets_at"] = NOW + 10
    raw["pace"] = {"projected_percent_at_reset": {"h24": 10}}
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    text = module().render_status(report)
    assert "credits expire" in text
    assert "permissions not read" in text
    assert "no program may use it" not in text


def test_state_files_are_always_written_and_json_matches_render(usage, ledger, db_path, tmp_path):
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    out = tmp_path / "output"
    module().write_status(report, out)
    saved = json.loads((out / "status.json").read_text())
    assert saved == report
    assert (out / "cockpit.txt").read_text() == module().render_status(saved)
    assert sorted(p.name for p in out.iterdir()) == ["cockpit.txt", "status.json"]


def test_workflowy_uses_only_the_named_node_and_a_fake_client():
    calls = []
    class Fake:
        def __init__(self, **kwargs):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass
        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            return "ok"
    asyncio.run(module().publish_status("[ap:NAMED]", "The read-only cockpit.\n", client_factory=Fake))
    assert [(f, v, p["node_handle"]) for f, v, p in calls] == [
        ("node", "read", "[ap:NAMED]"), ("node", "edit", "[ap:NAMED]")]
    assert calls[-1][2]["note"] == "The read-only cockpit.\n"


def test_cli_wiring_files_and_json_without_any_live_call(usage, ledger, db_path, tmp_path, monkeypatch, capsys):
    import oc_allocator
    u, r = tmp_path / "usage.json", tmp_path / "running.json"
    u.write_text(json.dumps(usage))
    r.write_text(json.dumps(running()))
    monkeypatch.setattr(oc_allocator, "_ledger_settings", lambda: ledger)
    def forbidden(*args, **kwargs):
        raise AssertionError("No live command belongs in this fixture test.")
    monkeypatch.setattr(oc_allocator, "_launch", forbidden)
    monkeypatch.setenv("OC_USAGE_DB", str(db_path))
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "allocator"))
    rc = oc_allocator.main(["status", "--usage", str(u), "--running", str(r), "--out", str(tmp_path / "out"),
                            "--json", "--now", str(NOW)])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["pools"]["schema"] == "allocator-status/1"
    assert doc["allocation"] is None and doc["state"]["last_allocation"] is None
    assert (tmp_path / "out" / "cockpit.txt").exists()


def test_default_levels_are_resolved_without_renaming_fast_models(usage, ledger, db_path, tmp_path):
    db = sqlite3.connect(db_path)
    db.execute("UPDATE calls SET thinking_level='default' WHERE session_id='s1'")
    db.commit()
    db.close()
    (tmp_path / "quick-sol61-fast-xhigh.md").write_text("---\nmodel: openai/gpt-6.1-sol-fast#xhigh\n---\n")
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger,
                                   agents_dir=tmp_path)
    assert any(b["seat"] == "gpt-6.1-sol-fast@xhigh" for b in report["programs"][0]["burn"])


def test_same_inputs_produce_the_same_report_bytes(usage, ledger, db_path):
    one = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    two = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    assert json.dumps(one, sort_keys=True) == json.dumps(two, sort_keys=True)


def test_cash_day_lands_against_twenty_dollars_not_lifetime_purchases(usage, ledger, db_path):
    report = module().build_status(usage, running(), now=NOW, ledger_path=db_path, ledger_settings=ledger)
    daily = next(w for w in report["windows"] if w["source_id"] == "cash_day")
    expected = (.25 + 12 * (daily["reset"] - NOW) / DAY) / 20 * 100
    assert daily["lands"] == pytest.approx([expected, expected])
