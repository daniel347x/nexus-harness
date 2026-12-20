"""Source-data checks for tripwire teaching; no watcher or service is executed."""

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def test_tripwire_description_names_halt_mode_and_existing_command_scopes():
    tree = ast.parse((ROOT / "scripts/oc_tripwire.py").read_text(encoding="utf-8"))
    description = ast.get_docstring(tree).split("\n\n", 1)[0]
    assert "halt mode freezes existing command scopes" in description
    assert "the instant a sentinel file goes" not in description
    assert "halt every agent" not in description


def test_halt_guide_records_incident_before_halt_lock_and_scope_freeze():
    guide = (ROOT / "docs/tripwire.md").read_text(encoding="utf-8")
    step = guide.split("## The halt path\n\n", 1)[1].split("\n2.", 1)[0]
    assert "incident WAL before halt.lock" in step
    assert "existing leaf `oc-mem-*.scope`" in step
    assert "parent tools slice unfrozen" in step


def test_halt_guide_distinguishes_ordinary_and_recovery_pass_units():
    guide = (ROOT / "docs/tripwire.md").read_text(encoding="utf-8")
    step = guide.split("\n3. Pause the units", 1)[1].split("\n4.", 1)[0]
    assert "`oc-pass-recovery-*`" in step
    assert "`oc-pass-[0-9]*`" in step
    assert "`run`-class observers" in step
    assert "pass/resume units" not in step


def test_tripwire_diagram_records_incident_before_halt_lock():
    diagram = (ROOT / "docs/architecture/opc-tripwire.md").read_text(encoding="utf-8")
    first_phase = diagram.split('H1["', 1)[1].split('"]', 1)[0]
    assert "incidents/<iid>.json WAL first" in first_phase
    assert "then /var/lib/oc-tripwire/halt.lock" in first_phase


def test_trip_popup_points_to_recorded_notice_outcome_without_claiming_receipt():
    tree = ast.parse((ROOT / "scripts/oc_tripwire.py").read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "compose_messages"
    )
    strings = {
        node.value for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "Manager notice: check the incident record for its outcome." in strings
    assert "The Manager on duty has been told." not in strings
    assert "recorded Manager notice outcome" in ast.get_docstring(function)


def test_interrupt_note_does_not_promise_a_future_neon_interrupt():
    tree = ast.parse((ROOT / "scripts/oc_tripwire.py").read_text(encoding="utf-8"))
    function = next(
        node for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "interrupt_turns"
    )
    strings = {
        node.value for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "Neon interrupt is not available." in strings
    assert "pending Unit 3 X-7 Neon interrupt verb" not in strings
    assert "not_available" in strings


def test_skipped_interrupt_note_does_not_promise_a_future_neon_interrupt():
    tree = ast.parse((ROOT / "scripts/oc_tripwire.py").read_text(encoding="utf-8"))
    watcher = next(
        node for node in tree.body
        if isinstance(node, ast.ClassDef) and node.name == "Watcher"
    )
    function = next(
        node for node in watcher.body
        if isinstance(node, ast.FunctionDef) and node.name == "_complete_halt_phases"
    )
    strings = {
        node.value for node in ast.walk(function)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "Neon interrupt is not available." in strings
    assert "pending Unit 3 X-7 Neon interrupt verb" not in strings
    assert "not_available" in strings


def test_sentinel_template_names_halt_mode_without_a_machine_wide_instant_promise():
    tree = ast.parse((ROOT / "scripts/oc_tripwire.py").read_text(encoding="utf-8"))
    assignment = next(
        node for node in tree.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "SENTINEL_TEXT"
                for target in node.targets)
    )
    text = ast.literal_eval(assignment.value)
    assert "In halt mode, sentinel loss freezes existing command scopes" in text
    assert "halts every agent on this machine at once" not in text
    assert text.startswith("OC SENTINEL: DO NOT DELETE, MOVE OR RENAME THIS FILE.\n\n")
    assert "oc.sh tripwire mode off" in text
