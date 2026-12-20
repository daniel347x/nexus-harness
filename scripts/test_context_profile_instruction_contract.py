"""Documentation checks only; no native model or context-status request runs."""

import ast
from pathlib import Path


SOURCE = Path(__file__).with_name("oc_common.py")


def test_context_profile_reader_names_shared_policy_not_a_private_tool_table():
    module = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "context_profiles")
    text = " ".join(ast.get_docstring(function).split())
    assert "shared declared policy" in text
    assert "readers apply their own matching and target rules" in text


def test_catalog_window_docstring_does_not_claim_the_room_tool_denominator():
    module = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "catalog_window")
    text = " ".join(ast.get_docstring(function).split())
    assert "Python catalog helper" in text
    assert "Room" in text and "not the context_status denominator" in text


def test_profile_target_docstring_separates_python_defaults_from_the_tool():
    module = ast.parse(SOURCE.read_text(encoding="utf-8"))
    function = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "profile_target")
    text = " ".join(ast.get_docstring(function).split())
    assert "Python caller's target" in text
    assert "not parity with the Room-backed context_status tool" in text
    assert "0.65" in text and "0.60" in text and "0.70" in text
