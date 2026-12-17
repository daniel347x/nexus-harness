"""Acceptance tests for U6-P11 + 6h stateless Neon deletions in scripts/oc_usage_neon.py."""
import ast
from pathlib import Path

import oc_usage_api
import oc_usage_neon

SCRIPTS_DIR = Path(__file__).resolve().parent
NEON_SRC = (SCRIPTS_DIR / "oc_usage_neon.py").read_text(encoding="utf-8")


def test_neon_legacy_state_projection_calibration_and_pooled_history_deleted_whole():
    tree = ast.parse(NEON_SRC)
    defined = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assigned = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        for target in node.targets
        if isinstance(target, ast.Name)
    }
    forbidden_funcs = {
        "read_calls", "read_history", "_native_rows", "wake_due", "wake_run", "_persist_wake_reading",
        "native_state", "refresh_native_quota", "save_for_drain", "first_read_for_open",
        "signed_in_validation_required", "_record_verified_reading", "_record_validation_required",
        "project_neon_reading", "import_manual_reading", "calibrate_reading", "_calibration", "parse_neon",
    }
    forbidden_consts = {
        "HOST_DB", "_NATIVE_SCALARS", "_TRANSCRIPT_PREFIXES", "NATIVE_STATE",
        "NATIVE_INTERVAL", "MIN_WAKE_INTERVAL", "MANUAL_STALE_AFTER", "CALIBRATION_FILE", "PRICES",
    }
    assert defined.isdisjoint(forbidden_funcs), f"forbidden defs remain: {defined & forbidden_funcs}"
    assert assigned.isdisjoint(forbidden_consts), f"forbidden consts remain: {assigned & forbidden_consts}"
    for token in ("neon-native-quota", "neon-manual-calibration", "--import-reading", "agy_transcript", "OC_USAGE_DB"):
        assert token not in NEON_SRC


def test_neon_provider_spec_has_no_cache_or_wake_and_host_account_is_not_known():
    spec = oc_usage_api.PROVIDERS["neon"]
    assert "cache" not in spec and "wake" not in spec
    reading = oc_usage_neon.neon_usage(account="host", now=1_797_300_000.0)
    assert reading["ok"] is False and reading["status"] == "not_known"
    assert reading["windows"] == []
    assert "retired" in (reading.get("error") or "").lower()
