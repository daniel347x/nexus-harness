"""A timer gap must reach every v7 build seam on the same gap-complete bounds."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_usage_db as command
import usage_db_claude
import usage_db_lines
import usage_db_phases
import usage_db_prices
import usage_db_quota
import usage_db_store


@pytest.mark.parametrize("requested,expected", [(10_000, 1000), (500, 500)])
def test_build_uses_one_gap_complete_interval_for_every_seam(tmp_path, monkeypatch, requested, expected):
    db = usage_db_store.connect(tmp_path / "usage.sqlite")
    db.execute("INSERT INTO builds (since,until,completed_at) VALUES (0,1000,1001)")
    db.commit()
    seen = {}

    def capture_span(name):
        def run(*args, **kwargs):
            seen[name] = (args[-2], args[-1])
            return {}
        return run

    def capture_until(name):
        def run(*args, **kwargs):
            seen[name] = kwargs["until"] if "until" in kwargs else args[-1]
            return {}
        return run

    monkeypatch.setattr(command, "discover_sessions", capture_until("discovery"))
    monkeypatch.setattr(command, "classify_sessions", lambda *a, **k: {})
    monkeypatch.setattr(command, "ingest_opencode", lambda *a, **k: {})
    monkeypatch.setattr(command, "ingest_neon", lambda *a, **k: {})
    monkeypatch.setattr(usage_db_claude, "ingest_claude", lambda *a, **k: {})
    monkeypatch.setattr(command, "ingest_tap", capture_span("tap"))
    monkeypatch.setattr(command, "ingest_proxy_login_observations", capture_until("login"))
    monkeypatch.setattr(command, "ingest_refusals", capture_until("refusals"))
    monkeypatch.setattr(usage_db_phases, "stamp_phases", capture_span("phases"))
    monkeypatch.setattr(usage_db_lines, "label_lines", lambda *a, **k: {})
    monkeypatch.setattr(command, "load_catalog", lambda *a, **k: usage_db_prices.Catalog({}))
    monkeypatch.setattr(command, "seed_prices", lambda db, catalog=None: None)
    monkeypatch.setattr(command, "price_calls", lambda db: None)
    monkeypatch.setattr(command, "settle_sessions", lambda *a, **k: {})
    monkeypatch.setattr(command, "retire_tap_files", lambda *a, **k: [])

    # One inert sampler proves the quota seam receives no interval of its own.
    sampled = []
    args = type("Args", (), {"program": None, "tap": tmp_path / "tap.jsonl"})()
    receipt = command.build(db, args, requested, 20_000, room=object(),
                             sampler=lambda conn: sampled.append(True) or {"ok": True})

    assert sampled == [True]
    assert seen["tap"] == (expected, 20_000)
    assert seen["phases"] == (expected, 20_000)
    assert seen["login"] == 20_000
    assert seen["refusals"] == 20_000
    assert seen["discovery"] == 20_000
    assert receipt["since"] == expected
    assert receipt.get("requested_since", requested) == requested
