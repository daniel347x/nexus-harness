"""Source-data checks for archive, History and active-pool instruction wording."""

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


def test_reference_daily_selection_names_logical_open_not_all_unclosed_rows():
    section = _text("docs/REFERENCE.md").split("## Archive daily", 1)[1].split("**Surfacing comes first**", 1)[0]
    assert "logical-open" in section
    assert "active and idle-parked" in section
    assert "everyday-parked rows are outside this inventory" in section
    assert "every unclosed Room session" not in section
    source = ast.parse(_text("scripts/engine/room.py"))
    method = next(node for node in ast.walk(source) if isinstance(node, ast.FunctionDef) and node.name == "open_sessions")
    assert any(isinstance(node, ast.Name) and node.id == "LOGICAL_OPEN_PREDICATE" for node in ast.walk(method))


def test_programs_current_opening_uses_the_declared_state_schema():
    diagram = _text("docs/architecture/opc-programs.md")
    opening = next(line for line in diagram.splitlines() if line.startswith("Managed program state has"))
    schema = ast.parse(_text("scripts/engine/state/schema.py"))
    steps = next(node.value for node in schema.body if isinstance(node, ast.AnnAssign) and node.target.id == "STATE_SCHEMA")
    assert f"core `state` v{len(steps.elts)}" in opening


def test_programs_store_label_keeps_park_columns_separate_from_history():
    diagram = _text("docs/architecture/opc-programs.md")
    label = next(line for line in diagram.splitlines() if 'ST[("state' in line)
    assert "state (v13" in label
    assert "parked_reason / parked_generation / parked_at / idle_at" in label
    assert "logical-open indexes" in label
    assert "**Status:** Replaced whole against merged `2a578068a` source" in diagram
    assert "## 3. Key invariants verified on `2a578068a`" in diagram


def test_history_archive_beacon_includes_the_parked_capture_inventory():
    source = _text("scripts/oc_history.py")
    beacon = source.split("id=opc-history@archive,", 1)[1].split("def archive(", 1)[0]
    assert "Room.parked_sessions" in beacon
    assert "idle and everyday" in beacon
    tree = ast.parse(source)
    inventory = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_neon_inventory_from_room")
    readers = {node.func.attr for node in ast.walk(inventory) if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
    assert {"open_sessions", "parked_sessions", "purges_active", "session"} <= readers


def test_subscription_guide_counts_active_pool_rows_not_every_unclosed_row():
    guide = _text("docs/subscription-providers.md")
    paragraph = next(line for line in guide.splitlines() if line.startswith("Kimi's R17 gate"))
    assert "counts active OpenCode rows" in paragraph
    assert "Both idle and everyday parks leave that count" in paragraph
    assert "not a count of busy model turns" in paragraph


def test_reference_pool_gate_preserves_the_active_inventory():
    section = _text("docs/REFERENCE.md").split("**Seat choice and posture display", 1)[1].split("Canonical procedure", 1)[0]
    assert "counts active OpenCode rows" in section
    assert "idle and everyday parks are excluded" in section


def test_f3_documentation_distinguishes_gate_identifier_from_its_reader():
    source = _text("scripts/engine/alloc/fillers.py")
    tree = ast.parse(source)
    assert "Room.active_sessions" in ast.get_docstring(tree)
    assert "unclosed_sessions" in ast.get_docstring(tree)
    beacon = source.split("id=engine.alloc.fillers@build_f3_fillers,", 1)[1].split("def _check_pool_start_gate(", 1)[0]
    assert "unclosed-session count" not in beacon
    helper = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_check_pool_start_gate")
    assert any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "active_sessions" for node in ast.walk(helper))


def test_pool_limit_message_names_the_rows_it_counted():
    tree = ast.parse(_text("scripts/engine/alloc/fillers.py"))
    helper = next(node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "_check_pool_start_gate")
    literals = " ".join(node.value for node in ast.walk(helper)
                        if isinstance(node, ast.Constant) and isinstance(node.value, str))
    assert "active session(s)" in literals
    assert "open session(s)" not in literals
