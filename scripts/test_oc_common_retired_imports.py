"""Retired common imports stay absent under the ordinary test isolation fixtures."""
import ast
from pathlib import Path


def test_confirm_prompt_import_and_export_are_gone():
    tree = ast.parse(Path(__file__).with_name("oc_common.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            assert node.name != "confirm_prompt"
            assert node.asname != "confirm_prompt"
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name != "confirm_prompt"
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assert node.id != "confirm_prompt"

    import oc_common

    assert "confirm_prompt" not in oc_common.__all__
    assert not hasattr(oc_common, "confirm_prompt")


def test_current_conductor_delegate_and_meta_import_are_gone():
    tree = ast.parse(Path(__file__).with_name("oc_common.py").read_text(encoding="utf-8"))
    retired = {"current_conductor", "_meta_current_conductor"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not any(
                alias.name == "engine.meta" or alias.name.startswith("engine.meta.")
                for alias in node.names
            )
        elif isinstance(node, ast.ImportFrom):
            assert node.module != "engine.meta"
            assert not (node.module or "").startswith("engine.meta.")
            if node.module == "engine":
                assert not any(alias.name == "meta" for alias in node.names)
        elif isinstance(node, ast.alias):
            assert node.name not in retired
            assert node.asname not in retired
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name not in retired
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assert node.id not in retired

    import oc_common

    assert "current_conductor" not in oc_common.__all__
    assert not hasattr(oc_common, "current_conductor")
    assert not hasattr(oc_common, "_meta_current_conductor")


def test_common_imports_with_ordinary_conftest():
    import oc_client
    import oc_common
    import oc_view
    import transport_routes

    assert oc_common.Workflowy is oc_view.Workflowy
    assert not hasattr(oc_client, "OPENCODE_BASE")
    assert not hasattr(oc_common, "OPENCODE_BASE")
    assert "OPENCODE_BASE" not in oc_common.__all__
    assert transport_routes.opencode_base().startswith("http")
    assert oc_common.AP_RE is oc_view.AP_RE
    assert not hasattr(oc_common, "confirm_prompt")
    assert not hasattr(oc_common, "current_conductor")
    assert not hasattr(oc_common, "_mcp_url")
    assert not hasattr(oc_common, "CANCEL_GRACE")


def test_mcp_url_and_cancel_grace_are_gone_from_oc_common():
    tree = ast.parse(Path(__file__).with_name("oc_common.py").read_text(encoding="utf-8"))
    retired = {"_mcp_url", "CANCEL_GRACE", "_shut", "_abandon", "_deadline"}
    for node in ast.walk(tree):
        if isinstance(node, ast.alias):
            assert node.name not in retired
            assert node.asname not in retired
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name not in retired
        elif isinstance(node, ast.Name):
            assert node.id not in retired
        elif isinstance(node, ast.Attribute):
            assert node.attr not in retired

    import oc_common

    for name in ("_mcp_url", "_token", "_dial_host", "_token_candidates", "CANCEL_GRACE", "_shut"):
        assert not hasattr(oc_common, name)
    assert not hasattr(oc_common.WorkflowyHTTP, "_shut")
    assert not hasattr(oc_common.WorkflowyHTTP, "_abandon")


def test_workflowy_http_fails_closed_under_conftest_and_reads_declared_endpoint(tmp_path):
    import asyncio
    import json
    import pytest
    import oc_common
    import workflowy_endpoint

    # Under ordinary conftest.py, workflowy_endpoint.DEFAULT_OPENCODE_CONFIG points at a non-existent tmp_path.
    with pytest.raises(workflowy_endpoint.WorkflowyEndpointError) as exc_info:
        asyncio.run(oc_common.WorkflowyHTTP()._open_once())
    assert exc_info.value.code == "workflowy_endpoint_not_declared"

    # Pointing config_path at an explicit tmp_path opencode.json + token file resolves strictly via workflowy_endpoint.
    tok_file = tmp_path / "broker_token"
    tok_file.write_text("tok-c3-proof\n", encoding="utf-8")
    cfg_file = tmp_path / "opencode.json"
    cfg_file.write_text(
        json.dumps(
            {
                "mcp": {
                    "servers": {
                        "workflowy": {
                            "url": "http://127.0.0.1:19876/mcp",
                            "headers": {"Authorization": f"Bearer {{file:{tok_file}}}"},
                        }
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    client = oc_common.WorkflowyHTTP(config_path=cfg_file)
    assert client._config_path == cfg_file
    assert workflowy_endpoint.endpoint(client._config_path) == ("http://127.0.0.1:19876/mcp", "tok-c3-proof")


def test_u2_p8_retired_symbols_and_dead_imports_are_gone():
    tree = ast.parse(Path(__file__).with_name("oc_common.py").read_text(encoding="utf-8"))
    retired_symbols = {
        "sessions_by_id",
        "children_of",
        "resolve_sid_prefix",
        "_shared_prefix",
        "match_session_id",
        "resolve_session_id",
        "resolve_sid",
        "pick_workers",
        "all_tenures",
        "primary_manager_session",
        "claude_live_checker",
        "quick_policy",
        "policy_maps",
        "newest_session_row",
        "judge_manager_session",
        "newest_manager_session",
        "verify_manager_session",
        "sub_session_pages",
        "live_page_ids",
        "live_sub_sessions",
        "sub_session_refusal",
        "caller_is_manager",
        "guard_sub_sessions",
        "MANAGER_SESSIONS_DOCK",
        "CONFIG_SOURCE",
        "STAMP_CHECK_TIMEOUT_S",
        "SUB_SESSIONS_CONTAINER",
        "_SUB_PAGE_LABEL",
    }
    dead_modules = {
        "oc_managers",
        "oc_doorbell",
        "oc_claude_view",
        "transport_routes",
        "engine.meta",
        "engine.room",
    }

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not any(alias.name == m or alias.name.startswith(f"{m}.") for m in dead_modules), alias.name
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not any(mod == m or mod.startswith(f"{m}.") for m in dead_modules), mod
            if mod == "engine":
                assert not any(alias.name in {"meta", "room"} for alias in node.names)
        elif isinstance(node, ast.alias):
            assert node.name not in retired_symbols
            assert node.asname not in retired_symbols
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            assert node.name not in retired_symbols
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            assert node.id not in retired_symbols

    import oc_common

    for name in sorted(retired_symbols):
        assert name not in oc_common.__all__, f"{name} remained in oc_common.__all__"
        assert not hasattr(oc_common, name), f"{name} remained on oc_common"


def test_surviving_oc_common_helpers_work_under_ordinary_conftest(tmp_path):
    import argparse
    import re
    import oc_common

    client = oc_common.WorkflowyHTTP(config_path=tmp_path / "opencode.json")
    assert isinstance(client, oc_common.Workflowy)

    text_file = tmp_path / "note.txt"
    text_file.write_text("  hello world  \n", encoding="utf-8")
    assert oc_common.read_text_source(str(text_file)) == "hello world"

    parser = argparse.ArgumentParser(prog="probe")
    oc_common.prose_flag(parser, "--note", help="body")
    assert parser.parse_args(["--note", "inline"]).note == "inline"
    assert parser.parse_args(["--note-file", str(text_file)]).note == "hello world"

    session = {"time": {"created": 1000}}
    messages = [
        {"type": "assistant", "time": {"created": 900}},
        {"type": "user", "time": {"created": 1100}},
        {"type": "assistant", "time": {"created": 1200}},
    ]
    own, inherited = oc_common.split_session_turns(session, messages)
    assert len(own) == 1 and own[0]["time"]["created"] == 1200
    assert len(inherited) == 1 and inherited[0]["time"]["created"] == 900

    assert oc_common.ap_core("[ap:k8fsev]") == "K8FSEV"
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", oc_common.today())
    assert oc_common.cap_line(3) == "+3 more · --all"
    assert oc_common.cap_list([1, 2, 3, 4], 2) == ([1, 2], "+2 more · --all")
    assert oc_common.extract_yaml_block("```yaml\npolicy:\n  mode: full\n```\n", "policy") == {
        "policy": {"mode": "full"}
    }
    profile = oc_common.context_profile("gpt-6")
    assert isinstance(profile, dict) and ("land_by" in profile or "handoff" in profile)
