"""Source-data checks for backup lock teaching; no backup operation is imported."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_backup_lock_doc_names_the_actual_catch_up_invocation():
    tree = ast.parse((ROOT / "scripts/backup/vault.py").read_text(encoding="utf-8"))
    function = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "run_lock")
    doc = ast.get_docstring(function)
    assert "run --tier 1h --library-catch-up" in doc
    assert "library --catch-up" not in doc
    assert "no internal wait deadline" in doc
    assert "whole service" in doc
    assert "manual CLI" in doc


def test_backup_guide_separates_tier_lock_and_library_catch_up():
    guide = (ROOT / "docs/backup.md").read_text(encoding="utf-8")
    assert "oc.sh backup run --tier 1h --library-catch-up" in guide
    assert "releases the tier lock" in guide
    assert "non-blocking Library lock attempt" in guide
    assert "no internal wait deadline" in guide
    assert "whole service" in guide
    assert "manual CLI" in guide
