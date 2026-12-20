"""Check the provider checker's emitted remedy without importing its callers."""

import ast
from pathlib import Path


def test_context_profile_remedy_names_the_authoritative_json_table():
    source = (Path(__file__).resolve().parent / "oc_provider_check.py").read_text(encoding="utf-8")
    function = next(
        node for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef) and node.name == "check_provider"
    )
    values = [
        node.value for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert any("add a matching entry in config/context_profiles.json" in value for value in values)
    assert not any("add a CONTEXT_PROFILES row" in value for value in values)
    assert "context_profiles.json" in ast.get_docstring(function)
    prefix = "\n".join(source.splitlines()[function.lineno - 8:function.lineno - 1])
    assert "config/context_profiles.json" in prefix
