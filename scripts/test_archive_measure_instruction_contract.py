"""Source-data checks for the archive measure command's caller-facing teaching."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _main():
    tree = ast.parse((ROOT / "scripts/oc_archive.py").read_text(encoding="utf-8"))
    return next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main")


def test_archive_measure_help_names_local_result_publication():
    call = next(
        node
        for node in ast.walk(_main())
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_parser"
    )
    help_text = next(ast.literal_eval(item.value) for item in call.keywords if item.arg == "help")
    assert "publish a local JSON result" in help_text


def test_archive_measure_failure_does_not_promise_zero_effects():
    literals = "\n".join(
        node.value for node in ast.walk(_main()) if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    assert "no verified result" in literals
    assert "nothing else was changed" not in literals
    assert "no result written" not in literals


def test_reference_archive_measure_names_current_watch_and_retention():
    text = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    section = text.split("## Archive measure", 1)[1].split("## Usage database", 1)[0]
    assert "23 locations/subsets" in section
    assert "archive_daily, archive_carry, archive_cuts_ledger and measure_results" in section
    assert "Count-only cleanup attempts" in section
    assert "temporaries older than one hour remains required" in section
    assert "not the current cleanup_results operation" in section
