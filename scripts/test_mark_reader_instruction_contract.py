"""Source wording checks for current mark readers; no App or native imports."""

import ast
from pathlib import Path
import subprocess

import pytest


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


def test_mark_migration_exception_docstring_does_not_claim_a_universal_live_gate():
    tree = ast.parse((ROOT / "scripts/engine/mark/addresses.py").read_text(encoding="utf-8"))
    error = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MarkMigrationPendingError")
    words = " ".join(ast.get_docstring(error).split())
    assert "every live path" not in words
    assert "Domain exception for callers" in words
    assert "one-time mark migration" in words


@pytest.mark.parametrize("sentence", [
    "Save this view: keep this root and your note in Saved; inner history stays on this device",
    "A saved view keeps its root and note until you unstar it; inner history stays on this device.",
    "The root and note are shared; inner history stays on this device.",
])
def test_view_history_teaching_separates_saved_roots_from_device_trails(sentence):
    source = (ROOT / "transcription-pane/static/view-history.js").read_text(encoding="utf-8")
    assert sentence in source
    assert "a frozen copy of its inner history and where it stands" not in source
    assert "A saved view keeps its whole inner history until you unstar it." not in source


def test_view_history_javascript_parses_without_running_the_client():
    checked = subprocess.run(
        ["node", "--check", str(ROOT / "transcription-pane/static/view-history.js")],
        capture_output=True, text=True, check=False,
    )
    assert checked.returncode == 0, checked.stderr
