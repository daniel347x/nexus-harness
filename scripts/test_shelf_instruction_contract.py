"""Source-data checks for shelf console teaching; no live shelf or snapshot calls."""

import ast
from pathlib import Path


def _module(name: str) -> ast.Module:
    return ast.parse(Path(__file__).with_name(name).read_text(encoding="utf-8"))


def _function(module: ast.Module, name: str) -> ast.FunctionDef:
    return next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == name)


def test_sessions_shelf_selection_remedy_uses_the_launcher():
    function = _function(_module("oc_sessions.py"), "_shelf_selection")
    strings = [node.value for node in ast.walk(function) if isinstance(node, ast.Constant) and isinstance(node.value, str)]
    assert "--shelf matched no shelf; run `oc.sh shelves --list` for the table" in strings
    assert not any("run `oc_shelves.py" in value for value in strings)


def test_shelves_console_overview_names_direct_children_and_clipping():
    doc = ast.get_docstring(_module("oc_shelves.py"))
    assert "direct children" in doc
    assert "150 characters" in doc
    assert "170 characters" in doc
    assert "not recursive" in doc
    assert "AP-ID or UUID" in doc
    assert "recursive names" not in doc
    assert "full notes instead of 2-line previews" not in doc


def test_shelves_full_help_describes_the_existing_console_projection():
    function = _function(_module("oc_shelves.py"), "main")
    full_call = next(
        node for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "--full"
    )
    help_text = next(keyword.value.value for keyword in full_call.keywords if keyword.arg == "help")
    assert help_text == "print every direct child's note, with each line clipped at 170 characters"


def test_shelves_fuzzy_selection_help_allows_multiple_matches():
    module = _module("oc_shelves.py")
    assert "matching shelves" in ast.get_docstring(module)
    assert "--shelf overrides to one" not in ast.get_docstring(module)
    function = _function(module, "main")
    shelf_call = next(
        node for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "--shelf"
    )
    help_text = next(keyword.value.value for keyword in shelf_call.keywords if keyword.arg == "help")
    assert help_text == "matching shelves by key or label fragment (same as positional KEY)"
