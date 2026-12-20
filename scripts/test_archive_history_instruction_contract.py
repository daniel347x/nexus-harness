"""Source-data checks for archive command shapes and History transaction teaching."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def _text(relative):
    return (ROOT / relative).read_text(encoding="utf-8")


def test_archive_diagram_cut_calls_name_supported_commands():
    diagram = _text("docs/architecture/opc-archive.md")
    caller = next(line for line in diagram.splitlines() if 'Caller["' in line)
    assert "ledger-repair" not in caller
    source = ast.parse(_text("scripts/oc_archive_cut.py"))
    main = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "main")
    literals = {node.value for node in ast.walk(main) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert {"target", "export"} <= literals
    assert "ledger-repair" not in literals


def test_archive_diagram_module_index_names_the_retained_attestation_owner():
    diagram = _text("docs/architecture/opc-archive.md")
    modules = next(line for line in diagram.splitlines() if line.startswith("- **Kept/rebuilt modules:"))
    assert "`ledger_repair`" not in modules
    assert "`run_attestation`" in modules
    assert "`set_cut_target`" in modules
    assert "`export_cut_dock`" in modules
    source = ast.parse(_text("scripts/oc_archive_cut.py"))
    definitions = {node.name for node in source.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "run_attestation" in definitions
    assert "ledger_repair" not in definitions


def test_archive_diagram_target_synopsis_keeps_both_required_operands():
    diagram = _text("docs/architecture/opc-archive.md")
    caller = next(line for line in diagram.splitlines() if 'Caller["' in line)
    assert "archive_cut target [ap:P] DOCK" in caller
    source = ast.parse(_text("scripts/oc_archive_cut.py"))
    parser = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "_build_target_parser")
    arguments = [
        node for node in ast.walk(parser)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "add_argument"
    ]
    assert [ast.literal_eval(node.args[0]) for node in arguments] == ["program", "dock"]
    assert all(not any(item.arg in ("nargs", "default") for item in node.keywords) for node in arguments)


def test_archive_diagram_carry_retry_keeps_the_explicit_empty_set_choice():
    diagram = _text("docs/architecture/opc-archive.md")
    caller = next(line for line in diagram.splitlines() if 'Caller["' in line)
    assert "--handles or --handles-none on --container retry" in caller
    source = ast.parse(_text("scripts/oc_carry_forward.py"))
    carry = next(node for node in source.body if isinstance(node, ast.AsyncFunctionDef) and node.name == "carry")
    refusal = next(
        node for node in ast.walk(carry) if isinstance(node, ast.If)
        and any(isinstance(item, ast.Constant) and item.value == "retry_requires_explicit_handles"
                for item in ast.walk(node))
    )
    assert ast.unparse(refusal.test) == "container is not None and (not explicit_handles) and (not handles_none)"


def test_history_guide_keeps_archive_and_engine_capture_transactions_separate():
    guide = _text("docs/session-history.md")
    paragraph = next(line for line in guide.splitlines() if line.startswith("- Neon uses"))
    assert "same archive transaction" not in paragraph
    assert "separate short `engine.sqlite3` transaction" in paragraph
    source = ast.parse(_text("scripts/oc_history.py"))
    capture = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "capture_neon")
    calls = {node.func.id: node.lineno for node in ast.walk(capture) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert calls["write_session"] < calls["stored_turns"] < calls["_upsert_history_capture"]
    fact_writer = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "_upsert_history_capture")
    assert any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name) and node.func.value.id == "engine_store"
        and node.func.attr == "write" and ast.literal_eval(node.args[0]) == "purge"
        for node in ast.walk(fact_writer)
    )


def test_history_guide_distinguishes_native_purge_locks_from_capture_locks():
    guide = _text("docs/session-history.md")
    paragraph = next(line for line in guide.splitlines() if line.startswith("Neon's final purge capture"))
    assert "cohort and closure session locks" not in paragraph
    assert "`history_lock`, then the closure's native conversation database locks" in paragraph
    assert "does not take per-key `history_session_locks`" in paragraph
    source = ast.parse(_text("scripts/history_trim.py"))
    execute = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == "_execute_rowed_purge")
    locks = next(
        node for node in ast.walk(execute) if isinstance(node, ast.With)
        and any(isinstance(item.context_expr, ast.Call) and isinstance(item.context_expr.func, ast.Name)
                and item.context_expr.func.id == "_neon_ofd_locks" for item in node.items)
    )
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
               and node.func.id == "_neon_reduced_history_gate" for node in ast.walk(locks))
    assert not any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                   and node.func.attr == "history_session_locks" for node in ast.walk(execute))
