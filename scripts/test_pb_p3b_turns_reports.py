"""Acceptance tests for Tail Packet 1 PB-P3b (AT-PB06 pane_tokens, AT-PB08) on the declared v7 schema.

Contract: LOCKED UnitBrief [ap:98DI74] rev 4 §2 & §5, as v7 states it:
- AT-PB06 (PB-P3b): pane_tokens uses typed quota_readings columns + allocator_providers order.
- AT-PB08 (PB-Q3 dropped): config/tool_taxonomy.toml (tt0.6, zero cli_event_classes, zero PyYAML,
  tt04/tt05 YAML deleted) & config/repo_path_kinds.toml driving oc_telemetry.path_kind.
- The v6 receipt/wording-cutover acceptance (AT-PB07) retired with `host_receipts`, `wording_kind`,
  `ingest_turns` and `backfill_turns`: v7 reads facts only through `usage_db_turns`' native decoders.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from types import SimpleNamespace
import sys
import tomllib

import pytest

SCRIPTS = Path(__file__).resolve().parent
REPO = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def test_at_pb06_pane_tokens_typed_quota_and_allocator_order(tmp_path):
    """AT-PB06 (PB-P3b): pane_tokens deletes FAMILY_ORDER/ACCOUNT_ORDER/BURN_NAMES and reads
    typed quota_readings columns (meter_kind, rollup_kind, parent_window) without window slicing."""
    pane_dir = REPO / "transcription-pane"
    if str(pane_dir) not in sys.path:
        sys.path.insert(0, str(pane_dir))

    import pane_tokens
    import usage_db_store as store

    # Verify hardcoded module constants are deleted from pane_tokens.py.
    tree = ast.parse((pane_dir / "pane_tokens.py").read_text(encoding="utf-8"))
    top_names = {
        tgt.id
        for node in tree.body
        if isinstance(node, ast.Assign)
        for tgt in node.targets
        if isinstance(tgt, ast.Name)
    }
    assert not ({"FAMILY_ORDER", "ACCOUNT_ORDER", "BURN_NAMES"} & top_names), (
        "pane_tokens.py must delete FAMILY_ORDER, ACCOUNT_ORDER, and BURN_NAMES"
    )

    db_path = tmp_path / "pane_tokens.sqlite"
    t0 = 1_797_000_000.0
    # The burn layer asks its lib for a window's period in hours. NOTE: pane_tokens.py:1136 still calls
    # `lib.posture.period_hours`, an attribute the rebuilt oc_posture no longer has; this lib double supplies the
    # window grammar so the typed-column behaviour under test is exercised (reported to the unit lead).
    with store.connect(db_path) as db:
        # Note: window names deliberately do NOT rely on string slicing — typed columns are authoritative!
        db.executemany(
            "INSERT INTO quota_readings("
            "id, sampled_at, observed_at, provider, account, window, unit, used, limit_value, "
            "remaining, used_percent, resets_at, age_seconds, status, source, raw, "
            "meter_kind, window_kind, parent_window, rollup_kind, window_scope_model, budget_period_kind"
            ") VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                ("pt_w1", t0, t0, "kimi", "main", "monthly", "percent", 10.0, 100.0, 90.0, 10.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "monthly", "seconds": 2592000}}),
                 "window", "monthly", None, "general", None, "monthly"),
                ("pt_w2", t0 + 60, t0 + 60, "kimi", "main", "monthly", "percent", 12.0, 100.0, 88.0, 12.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "monthly", "seconds": 2592000}}),
                 "window", "monthly", None, "general", None, "monthly"),
                # product_alias window whose parent_window is 'monthly' — must be skipped as duplicate of parent.
                ("pt_prod", t0 + 60, t0 + 60, "kimi", "main", "monthly:code", "percent", 12.0, 100.0, 88.0, 12.0,
                 t0 + 864000, 0.0, "ok", "oc.sh usage --json", json.dumps({"window": {"label": "code", "scope": "product"}}),
                 "window", "monthly", "monthly", "product_alias", None, "monthly"),
                # Balance meter identified via meter_kind='balance'.
                ("pt_bal", t0, t0, "openrouter", "main", "balance:prepaid", "usd", 5.0, 100.0, 95.0, 5.0,
                 None, 0.0, "ok", "oc.sh usage --json", json.dumps({"balance": {"id": "prepaid", "kind": "prepaid"}}),
                 "balance", "prepaid", None, "balance", None, "lifetime"),
            ],
        )
        db.commit()

        class _Lib:
            posture = SimpleNamespace(period_hours=lambda window: {"monthly": 720.0, "weekly": 168.0}.get(window))

        meters = pane_tokens._burn_meters(db, _Lib(), t0 - 3600, t0 + 3600)
        accounts, _merged, skipped = pane_tokens._burn_accounts(_Lib(), meters)
        by_prov = {a["provider"]: a for a in accounts}
        assert "kimi" in by_prov and "monthly" in by_prov["kimi"]["windows"]
        assert "monthly:code" not in by_prov["kimi"]["windows"], "product_alias window must be deduplicated"
        assert any(s.get("window") == "monthly:code" for s in skipped)
        assert "openrouter" in by_prov and by_prov["openrouter"]["balance"] is not None


def test_at_pb08_toml_taxonomies_tt06_and_repo_path_kinds(monkeypatch):
    """AT-PB08 (PB-Q3 dropped): config/tool_taxonomy.toml (tt0.6, zero cli_event_classes,
    zero PyYAML, tt04/tt05 YAML deleted) & config/repo_path_kinds.toml driving oc_telemetry."""
    import oc_telemetry as tel
    import usage_db_turns as T

    tt_path = REPO / "config" / "tool_taxonomy.toml"
    rpk_path = REPO / "config" / "repo_path_kinds.toml"

    # 1. Deleted legacy YAML files & zero PyYAML in usage_db_turns.py.
    assert not (SCRIPTS / "usage_db_tooltime_tt04.yaml").exists(), "usage_db_tooltime_tt04.yaml must be deleted"
    assert not (SCRIPTS / "usage_db_tooltime_tt05.yaml").exists(), "usage_db_tooltime_tt05.yaml must be deleted"
    turns_src = (SCRIPTS / "usage_db_turns.py").read_text(encoding="utf-8")
    tree = ast.parse(turns_src)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(a.name != "yaml" for a in node.names), "usage_db_turns.py must not import yaml"
        if isinstance(node, ast.ImportFrom):
            assert node.module != "yaml", "usage_db_turns.py must not import from yaml"

    # 2. config/tool_taxonomy.toml schema & PB-Q3 (zero cli_event_classes).
    assert tt_path.is_file(), f"missing {tt_path}"
    tt_data = tomllib.loads(tt_path.read_text(encoding="utf-8"))
    assert tt_data.get("schema_version") == 1
    assert tt_data.get("rules_version") == "tt0.6"
    assert "cli_event_classes" not in tt_data, "PB-Q3 dropped cli_event_classes from tool_taxonomy.toml"
    assert "shell_tools" in tt_data and tt_data["shell_tools"]

    # ToolClasses works with PyYAML blocked in sys.modules.
    assert T.TT_VERSION == "tt0.6"
    monkeypatch.setitem(sys.modules, "yaml", None)
    tc = T.ToolClasses()
    assert tc.version == "tt0.6"
    assert tc.classify("bash", "pytest scripts/test_foo.py") == "tests"
    assert tc.classify("bash", "oc_seat.sh wait ses_abc12345678901234567") == "waiting_agent"
    assert tc.classify("bash", "wait $!") == "waiting_process"
    assert tc.classify("bash", "git status") == "git"
    assert tc.classify("Edit", "") == "code_edit"
    assert tc.classify("Read", "") == "code_read"
    assert tc.classify("mcp__workflowy__node", "") == "workflowy"

    # 3. config/repo_path_kinds.toml schema & oc_telemetry.path_kind / test_side_of parity.
    assert rpk_path.is_file(), f"missing {rpk_path}"
    rpk_data = tomllib.loads(rpk_path.read_text(encoding="utf-8"))
    assert rpk_data.get("schema_version") == 1
    for required_key in (
        "scratch_prefixes",
        "test_dir_names",
        "test_file_suffixes",
        "doc_extensions",
        "source_extensions",
        "code_extensions",
    ):
        assert required_key in rpk_data and rpk_data[required_key], f"repo_path_kinds.toml missing {required_key!r}"

    # Retired path regexes removed from oc_telemetry.py.
    tel_tree = ast.parse((SCRIPTS / "oc_telemetry.py").read_text(encoding="utf-8"))
    tel_assigns = {
        tgt.id
        for node in tel_tree.body
        if isinstance(node, ast.Assign)
        for tgt in node.targets
        if isinstance(tgt, ast.Name)
    }
    assert not ({"TEST_PATH_RX", "SCRATCH_PATH_RX", "PRODUCT_EXT_RX", "SHELL_PATH_TOKEN_RX"} & tel_assigns)

    # Functional parity of path_kind & test_side_of.
    assert tel.path_kind(str(REPO / "scripts" / "oc_telemetry.py")) == "repo-src"
    assert tel.path_kind(str(REPO / "docs" / "REFERENCE.md")) == "repo-doc"
    assert tel.path_kind("/mnt/c/tmp/scratch/probe.py") == "scratch"
    assert tel.path_kind("relative/file.py") == "other"
    assert tel.test_side_of([{"tool": "edit", "path": str(REPO / "scripts" / "test_sample.py")}]) == "test"
    assert tel.test_side_of([{"tool": "edit", "path": str(REPO / "scripts" / "oc_seat.py")}]) == "product"
    assert tel.test_side_of(
        [
            {"tool": "edit", "path": str(REPO / "scripts" / "test_sample.py")},
            {"tool": "edit", "path": str(REPO / "scripts" / "oc_seat.py")},
        ]
    ) == "mixed"
