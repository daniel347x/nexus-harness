"""Contract tests for Unit 6 checkpoint 6d · C2 (U6-P11): oc_usage_neon pooled history, caches, and wake retirement.

Verifies deletion of adapters.agy_transcript, HOST_DB, in-process scalar/prefix caches, neon-native-scalars.json,
_native_rows/read_calls/read_history/_call/_transcript, and wake_due/wake_run/_persist_wake_reading/'wake', while
confirming honest not known on account=='host' and intact 6h/6i live-quota helpers. Strictly offline.
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

import oc_usage_api
import oc_usage_neon

SCRIPTS_DIR = Path(__file__).resolve().parent
NEON_SRC = (SCRIPTS_DIR / "oc_usage_neon.py").read_text(encoding="utf-8")


def test_neon_history_host_db_caches_and_wakes_deleted():
    """Pooled host-DB/transcript history, in-process caches, and wake hooks are deleted whole from oc_usage_neon."""
    tree = ast.parse(NEON_SRC)
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                imported.add(f"{mod}.{alias.name}" if mod else alias.name)
            if mod:
                imported.add(mod)

    assert "adapters.agy_transcript" not in imported
    assert "sqlite3" not in imported
    assert "threading" not in imported

    deleted_attrs = (
        "HOST_DB",
        "_NATIVE_SCALARS",
        "_NATIVE_LOCK",
        "_TRANSCRIPT_PREFIXES",
        "_call",
        "_merge",
        "_transcript",
        "_verified_prefix",
        "_candidate_source",
        "_verify_source_snapshot",
        "_source_scalars",
        "_native_rows",
        "read_calls",
        "read_history",
        "wake_due",
        "_persist_wake_reading",
        "wake_run",
    )
    for attr in deleted_attrs:
        assert not hasattr(oc_usage_neon, attr), f"deleted symbol still present on oc_usage_neon: {attr}"

    for forbidden_token in ("neon-native-scalars.json", "OC_USAGE_DB", "agy_transcript"):
        assert forbidden_token not in NEON_SRC

    spec = oc_usage_api.PROVIDERS["neon"]
    assert "wake" not in spec


def test_neon_host_pooled_history_returns_not_known_and_keeps_live_quota_surface(tmp_path):
    """account=='host' returns honest not known without DB/transcript reads; live-quota helpers remain callable."""
    reading = oc_usage_neon._read_neon(account="host", cache_dir=tmp_path, now=1_797_300_000.0)
    assert reading["ok"] is False
    assert reading["estimated"] is False
    assert reading["windows"] == []
    assert reading["provider_data"]["measurement"] == "unknown"
    assert reading["provider_data"]["observation_state"] == "missing"
    assert "retired" in str(reading["error"]).lower()
    assert not (tmp_path / "neon-native-scalars.json").exists()

    with pytest.raises(oc_usage_api.ProviderError, match="retired"):
        oc_usage_neon.import_manual_reading(
            {
                "bucket": "Gemini Models",
                "taken_by": "test",
                "taken_at": "2026-12-15T00:00:00Z",
                "windows": {
                    "5h": {"remaining_fraction": 0.5, "resets_at": "2026-12-15T04:00:00Z"},
                    "weekly": {"remaining_fraction": 0.8, "resets_at": "2026-12-20T00:00:00Z"},
                },
            },
            account="host",
            cache_dir=tmp_path,
        )

    # 6h/6i live-quota and Unit 3/Unit 9 hook symbols remain intact until their checkpoints.
    for kept in (
        "NATIVE_STATE",
        "_native_command",
        "parse_native_quota",
        "render_neon",
        "refresh_native_quota",
        "save_for_drain",
        "first_read_for_open",
        "native_state",
        "signed_in_validation_required",
        "project_neon_reading",
        "calibrate_reading",
        "parse_neon",
        "_calibration",
        "neon_usage",
        "_moment",
    ):
        assert hasattr(oc_usage_neon, kept), f"6h/6i symbol missing from oc_usage_neon: {kept}"

    rendered = oc_usage_neon.render_neon(reading)
    assert isinstance(rendered, list) and rendered
    assert any("unknown" in line.lower() for line in rendered)

    parsed = oc_usage_neon.parse_native_quota(
        {
            "command": {
                "data": {
                    "plan_tier": "Ultra",
                    "groups": [
                        {
                            "name": "Gemini Models",
                            "buckets": [
                                {"window": "5h", "remaining_fraction": 0.75, "reset_time": "2026-12-15T05:00:00Z"},
                                {"window": "weekly", "remaining_fraction": 0.90, "reset_time": "2026-12-20T05:00:00Z"},
                            ],
                        }
                    ],
                }
            }
        },
        observed_at=1_797_300_000.0,
    )
    assert isinstance(parsed, dict)
    assert [w["id"] for w in parsed["windows"]] == ["5h", "weekly"]
    assert parsed["windows"][0]["percent_used"] == pytest.approx(25.0)
    assert parsed["windows"][1]["percent_used"] == pytest.approx(10.0)
