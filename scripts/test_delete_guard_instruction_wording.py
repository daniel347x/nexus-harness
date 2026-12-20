"""Read delete-guard teaching as source data without executing any guard or delete."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_check_help_distinguishes_plain_judgment_from_live_mode_admission():
    tree = ast.parse((ROOT / "scripts/oc_delete_guard.py").read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    call = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_parser"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "check"
    )
    help_text = next(ast.literal_eval(item.value) for item in call.keywords if item.arg == "help")
    assert "--with-decisions uses live mode" in help_text
    assert "without execution" in help_text
    assert "ignores the mode" not in help_text


def test_refusal_docstring_names_fixed_precedence_without_a_stale_step_count():
    tree = ast.parse((ROOT / "scripts/claude_headless/delete_guard.py").read_text(encoding="utf-8"))
    refusal = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Refusal")
    doc = ast.get_docstring(refusal)
    assert "fixed precedence" in doc
    assert "6-step" not in doc
    assert "managed" in doc and "unresolved" in doc and "guard_error" in doc


def test_check_guide_separates_non_execution_from_admission_metadata_effects():
    guide = " ".join((ROOT / "docs/delete-guard.md").read_text(encoding="utf-8").split())
    assert "may stamp `admitted_at` and write admission receipts" in guide
    assert "does not supply a hook notice sender" in guide
    assert "Without `--with-decisions`" in guide
