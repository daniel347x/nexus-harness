"""Source-data checks for inbox log teaching; no inbox, Mail or native operation."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_inbox_log_window_help_names_the_exact_recorded_wake():
    tree = ast.parse((ROOT / "scripts/oc_inbox_agent.py").read_text(encoding="utf-8"))
    parser = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "build_parser")
    option = next(
        node for node in ast.walk(parser)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "--window"
    )
    help_text = ast.literal_eval(next(item.value for item in option.keywords if item.arg == "help"))
    assert "exact recorded at:T wake" in help_text
    assert "epoch seconds or ISO-8601" in help_text
    assert "optional at: prefix" in help_text
    assert "PENDING" not in help_text
    assert "five recorded message states" in ast.get_docstring(tree)


def test_reference_inbox_log_explains_window_bounds_and_state_vocabulary():
    guide = (ROOT / "docs/REFERENCE.md").read_text(encoding="utf-8")
    inbox = guide.split("## The inbox agent\n", 1)[1].split("## Standing agent seats and recovery\n", 1)[0]
    text = " ".join(inbox.split())
    assert "all five recorded message states" in text
    assert "exact recorded `at:T` wake" in text
    assert "does not expand a time range or schedule a batch" in text
    assert "`--since SPEC` filters `created_at` strictly after its parsed cutoff" in text
    assert "`--limit N` returns at most N rows, default 50 and maximum 500" in text
    assert "textually different timestamps are not normalized to one wake" in text
