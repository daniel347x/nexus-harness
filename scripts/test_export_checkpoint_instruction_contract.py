"""Source-data checks for checkpoint selection teaching, not an export execution."""
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _tree():
    return ast.parse((ROOT / "scripts" / "oc_export.py").read_text(encoding="utf-8"))


def _function(tree, name):
    return next(
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def test_export_now_help_names_innermost_selection_and_descendant_case():
    tree = _tree()
    main = _function(tree, "main")
    call = next(
        node for node in ast.walk(main)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "add_parser"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and node.args[0].value == "now"
    )
    help_text = next(ast.literal_eval(k.value) for k in call.keywords if k.arg == "help")
    assert "innermost" in help_text
    assert "otherwise" in help_text
    assert "beneath" in help_text
    module_doc = ast.get_docstring(tree)
    assert "opted-out innermost program selects nothing" in module_doc
    now_doc = ast.get_docstring(_function(tree, "now"))
    assert "innermost" in now_doc
    assert "earlier-record" in now_doc


def test_export_now_empty_result_message_names_selection_not_coverage():
    node = _function(_tree(), "cmd_now")
    messages = [
        value.value for value in ast.walk(node)
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    ]
    assert any("no eligible export unit selected for " in value for value in messages)
    assert not any("nothing exported at, above or beneath " in value for value in messages)


def test_export_guide_explains_opt_out_and_unenclosed_checkpoint():
    guide = (ROOT / "docs" / "nexus-data.md").read_text(encoding="utf-8")
    paragraph = next(line for line in guide.splitlines() if line.startswith("`run` visits"))
    assert "innermost" in paragraph
    assert "opted-out innermost program selects nothing" in paragraph
    assert "no enclosing unit" in paragraph
    assert "cut-ledger earlier-record Docks" in paragraph
