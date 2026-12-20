"""Source-data checks for size-reader teaching, without running measurement or Mail."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _help(option):
    tree = ast.parse((ROOT / "scripts/oc_wfsize.py").read_text(encoding="utf-8"))
    main = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    call = next(
        node
        for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == option
    )
    return next(ast.literal_eval(item.value) for item in call.keywords if item.arg == "help")


def test_wfsize_json_help_names_the_bounded_summary():
    assert "JSON summary" in _help("--json")
    assert "top 10" in _help("--json")
    assert "no full node map" in _help("--json")
    assert "JSON summary" in _help("--output")


def test_wfsize_all_help_separates_text_from_json():
    assert "text lists only" in _help("--all")
    assert "JSON" in _help("--all")
    assert "top 10" in _help("--all")


def test_reference_distinguishes_dry_json_and_independent_baseline_notices():
    text = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    section = text.split("**Workflowy text size.**", 1)[1].split("**Is archiving working?**", 1)[0]
    assert "JSON summary" in section
    assert "no full node map" in section
    assert "`--all` changes only text lists" in section
    assert "without existing-size alerts" in section
    assert "retained-root findings or read failures can still send a notice" in section
    assert "silently establishes a baseline" not in section
