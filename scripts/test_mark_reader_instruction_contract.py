"""Source wording checks for current mark readers; no App or native imports."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_read_marks_docstring_names_the_actual_open_error_boundary():
    tree = ast.parse((ROOT / "transcription-pane/mark_document.py").read_text(encoding="utf-8"))
    reader = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "read_marks")
    words = " ".join(ast.get_docstring(reader).split())
    assert "require_migrated" not in words
    assert "MarkMigrationPendingError" not in words
    assert "StoreError" in words and "while opening" in words
    assert "later row reads propagate" in words
    calls = [ast.unparse(node.func) for node in ast.walk(reader) if isinstance(node, ast.Call)]
    assert "MarkStore.reader" in calls
    assert "marks.close" in calls


def test_recent_root_query_docstring_names_a_descriptor_not_a_browser_trail():
    tree = ast.parse((ROOT / "transcription-pane/marks.py").read_text(encoding="utf-8"))
    kind = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ViewRootsKind")
    query = next(node for node in kind.body if isinstance(node, ast.FunctionDef) and node.name == "shard_of")
    words = " ".join(ast.get_docstring(query).split())
    assert "descriptor card" in words
    assert "browser keeps the inner-history trail" in words
    assert "whole inner history comes back" not in words
    assert "rev=" in words and "key=<root key>" in words
