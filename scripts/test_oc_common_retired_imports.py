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
