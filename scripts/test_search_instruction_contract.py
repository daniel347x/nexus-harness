"""Source-data checks for search operands and recorded-copy guide wording."""

import ast
from pathlib import Path


def _help(flag: str) -> str:
    module = ast.parse(Path(__file__).with_name("oc_search.py").read_text(encoding="utf-8"))
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    call = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == flag
    )
    return next(keyword.value.value for keyword in call.keywords if keyword.arg == "help")


def test_search_since_help_separates_room_overlap_from_history_activity():
    assert _help("--since") == "Room overlap window; History last-activity cutoff (e.g. 30m / 6h / 7d)"


def test_search_all_help_preserves_an_explicit_per_session_cap():
    assert _help("--all") == "remove total hit cap and default per-session cap; explicit --per-session still applies"


def test_reference_names_recorded_copy_branches_instead_of_fallbacks():
    text = (Path(__file__).resolve().parents[1] / "docs" / "REFERENCE.md").read_text(encoding="utf-8")
    section = " ".join(text.split("`oc.sh peek --sid cc-…`", 1)[1].split("Running mode cannot", 1)[0].split())
    assert "does not fall back to History after a live read error" in section
    assert "not a reduced-copy fallback" in section
    assert "unclosed Room sessions by default" in section
    assert "History time filter uses last activity" in section
    assert "explicit `--per-session N` still applies" in section
    assert "read the same copies in the same order" not in section


def test_peek_worker_help_uses_open_non_lead_membership():
    module = ast.parse(Path(__file__).with_name("oc_peek.py").read_text(encoding="utf-8"))
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    call = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "--worker"
    )
    help_text = next(keyword.value.value for keyword in call.keywords if keyword.arg == "help")
    assert help_text == (
        "open program sessions except the lead: all or newest N; current prefers running, "
        "prompt open or waiting (requires action), otherwise newest"
    )


def test_peek_original_help_does_not_promise_a_reduced_copy_fallback():
    module = ast.parse(Path(__file__).with_name("oc_peek.py").read_text(encoding="utf-8"))
    main = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    call = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_argument"
        and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value == "--original"
    )
    help_text = next(keyword.value.value for keyword in call.keywords if keyword.arg == "help")
    assert help_text == "for recorded historical copies, request verified full original; no reduced-copy fallback"
