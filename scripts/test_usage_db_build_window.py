"""A timer gap must reach call ingestion and account/phase enrichment on the same bounds."""
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_db as command
import oc_claude_usage
import usage_db_claude
import usage_db_phases
import usage_db_quota
import usage_db_turns
import usage_db_store


@pytest.mark.parametrize("requested,expected", [(10_000, 1000), (500, 500)])
def test_build_uses_one_gap_complete_interval_for_calls_and_enrichment(tmp_path, monkeypatch, requested, expected):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO builds (since,until,completed_at) VALUES (0,1000,1001)")
    seen = {}

    def capture(name):
        def run(*args, **kwargs):
            since, until = (args[-3:-1] if name == "claude" else args[-2:])
            seen[name] = (since, until)
            return {}
        return run

    monkeypatch.setattr(command, "open_source", lambda path: nullcontext(None))
    monkeypatch.setattr(command, "classify_sessions", lambda *a: {})
    monkeypatch.setattr(command, "ingest_neon", lambda db, host, since, until:
                        (seen.setdefault("neon", (since, until)) and {}, []))
    monkeypatch.setattr(oc_claude_usage, "read_host",
                        lambda path, *, since: seen.setdefault("host_evidence_since", since) and {})
    for name in ("opencode", "tap", "billing", "refusals"):
        monkeypatch.setattr(command, "ingest_" + name, capture(name))
    monkeypatch.setattr(usage_db_claude, "ingest_claude", capture("claude"))
    monkeypatch.setattr(usage_db_turns, "ingest_turns", capture("turns"))
    monkeypatch.setattr(usage_db_turns, "reclass", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_phases, "stamp_phases",
                        lambda db, since, until, *a: seen.setdefault("phases", (since, until)) and {})
    monkeypatch.setattr(usage_db_quota, "import_history", lambda db: {})
    monkeypatch.setattr(usage_db_quota, "sample", lambda db: {})
    monkeypatch.setattr(command, "seed_prices", lambda db: None)
    monkeypatch.setattr(command, "price_calls", lambda db: None)
    args = SimpleNamespace(program=None, host_db=tmp_path / "host.sqlite", opencode_db=None,
                           projects_root=tmp_path, tap=None, billing=None, proxy_log=None, guard_journal=None)
    receipt = command.build(db, args, requested, 20_000)
    assert seen.pop("host_evidence_since") == expected
    assert set(seen) == {"opencode", "claude", "neon", "turns", "tap", "billing", "refusals", "phases"}
    assert all(bounds == (expected, 20_000) for bounds in seen.values())
    assert receipt["since"] == expected
    assert receipt.get("requested_since", requested) == requested
