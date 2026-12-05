"""The locked record vocabulary and its one historical classifier."""
from pathlib import Path
import tomllib

import pytest

from engine.meta.kinds import classify, evidence, load_kinds


LIST = Path(__file__).resolve().parents[1] / "config/record_kinds.toml"


def test_record_and_docket_words_are_disjoint():
    data = tomllib.loads(LIST.read_text(encoding="utf-8"))
    assert not set(data["records"]) & set(data["entries"])
    assert set(data["entries"]) == {"question", "notice", "act", "wait"}
    assert "qa" in data["records"] and "question" not in data["records"]


def test_design_has_nineteen_program_kinds_in_seven_families():
    data = tomllib.loads(LIST.read_text(encoding="utf-8"))
    records = data["records"]
    assert data["list_version"] == 1
    assert set(records) == {
        "program", "skyview", "spec", "brief", "card", "conductor_state", "ledger",
        "scope", "socket", "decision", "consolidation", "audit", "verdict",
        "report", "human", "steer", "qa", "log", "note", "page", "unknown",
    }
    program = {key: value for key, value in records.items() if key not in ("page", "unknown")}
    assert len(program) == 19
    assert {value["family"] for value in program.values()} == {
        "program", "plan", "state", "work", "account", "message", "support",
    }
    for value in (*records.values(), *data["entries"].values()):
        assert value["test"] and "\n" not in value["test"]


def test_loader_refuses_shared_words(tmp_path):
    path = tmp_path / "kinds.toml"
    path.write_text(LIST.read_text().replace("[entries.question]", "[entries.qa]"))
    with pytest.raises(ValueError, match="overlap.*qa"):
        load_kinds(path)


ROOT = {"id": "root", "name": "[ap:PROGRAM] Program #prog-root"}
WORKING = {"id": "working", "name": "📁 Working notes"}


@pytest.mark.parametrize("title,kind", [
    ("⚖️ RESULT · U4 relay records · Leg 1 · done", "socket"),
    ("⚖️ GO · U4 · conf: high", "verdict"),
    ("⚖️ CONSOLIDATION · accepted · FINAL", "consolidation"),
    ("⚖️ DECISION · U4 · proceed", "decision"),
    ("⚖️ Ruling · current owner", "decision"),
    ("Ruling receipt · Desk 177 · stay halted", "steer"),
    ("📨 Steer · from the Manager", "steer"),
    ("↪ Follow-up · one more fact", "steer"),
    ("💬 Q&amp;A · what is the current state?", "qa"),
    ("⚡ HELPER · inventory", "socket"),
    ("✍️ Prompt · the next worker", "socket"),
    ("📇 Card · this program", "card"),
    ("⚙️ ConductorState · v2", "conductor_state"),
    ("🗄️ ConductorState archive · v1", "log"),
    ("⚙️ ConductorState history · v1", "log"),
    ("🗃 ConductorState history · Conductor -002 · v4–v17", "log"),
    ("🗃️ Conductor sessions · 001–010", "log"),
    ("📜 State history · previous", "log"),
    ("Conductor log · run 3", "log"),
    ("Conductor return · step 3", "log"),
    ("Conductor Report · 003", "report"),
    ("📨 Brief · standing words", "brief"),
    ("🔭 SkyView · the purpose", "skyview"),
    ("📋 Job · the build", "spec"),
    ("📐 UnitSpec · the contract", "spec"),
    ("WorkOrder · U4", "spec"),
    ("⚙️ StageConfiguration · v2", "spec"),
    ("📜 Standing prompt · relay", "spec"),
    ("📁 Unit 4 · records", "scope"),
    ("📁 Implementation · records", "scope"),
    ("📁 Consensus · review", "audit"),
    ("📁 Findings Audit · review", "audit"),
    ("📁 Spec-set audit 1 · Wave 3 · FOUNDATION · split", "audit"),
    ("🗣️ For the human · piece A", "human"),
    ("🖼️ HTML report · the result", "human"),
    ("📒 Ledger", "ledger"),
    ("📎 Evidence · the comparison", "note"),
    ("SymbolRegister · the symbols", "note"),
    # These are the actual long-tail shapes in piece A's census, not guesses.
    ("Report · U4 relay records @ae1ccd19 · GO · ↑0 ↓4", "unknown"),
    ("✅ Job 1 · done · publish the structured fixture Result gate", "unknown"),
    ("P5 evidence · code, symbols and targeted checks", "unknown"),
    ("Working note · conductor-001-handoff-20261204 · 1", "unknown"),
    ("🧪 Per-file comparison · 2eeda23b", "unknown"),
    ("StageConfiguration history · rev41 verbatim", "unknown"),
])
def test_census_title_shapes(title, kind):
    answer = classify({"name": f"[ap:RECORD] {title}"}, [ROOT])
    assert answer["kind"] == kind
    assert answer["program"] == "[ap:PROGRAM]"
    assert answer["rule"] == ("title" if kind != "unknown" else None)


def test_tag_precedes_title_and_drift_is_evidence():
    node = {"name": "[ap:REC] 📊 Instrument · Table 1 #prog-spec--expand #frozen"}
    assert classify(node, [ROOT]) == {
        "kind": "spec", "family": "plan", "program": "[ap:PROGRAM]", "rule": "tag",
    }
    assert evidence(node) == {"tag": "spec", "title": "note"}
    assert classify({"name": "[ap:REC] 🔎 Recon #prog-recon--expand"}, [ROOT])["kind"] == "socket"


def test_message_tag_does_not_misfile_qa_as_steer():
    node = {"name": "[ap:REC] 💬 Q&A · current state #prog-steer--expand"}
    assert classify(node, [ROOT])["kind"] == "qa"
    assert evidence(node)["tag"] == "qa"


@pytest.mark.parametrize("note,kind,rule", [
    ("```yaml\ngate_record:\n  artifact: consolidation\n```", "consolidation", "gate"),
    ("```yaml\nartifact: Result\ntarget: '[ap:SPEC]'\n```", "socket", "gate"),
    ("```yaml\ndispatch:\n  role: WORKER\n```", "socket", "note_key"),
    ("```yaml\nconductor_return:\n  schema_version: 1\n```", "log", "note_key"),
    ("```yaml\nconductor_report:\n  summary: words\n```", "report", "note_key"),
    ("artifact: Verdict\nverdict: GO", "verdict", "gate"),
    ("The example says artifact: Result, not an actual gate.", "unknown", None),
    ("```python\nartifact: Result\n```", "unknown", None),
    ("```yaml\nunrelated: true\ndispatch: {}\n```", "unknown", None),
    ("```yaml\ndispatch: [broken\n```", "unknown", None),
])
def test_note_facts_are_typed_mappings_not_arbitrary_text(note, kind, rule):
    answer = classify({"name": "[ap:REC] Unusual artifact", "note": note}, [ROOT])
    assert (answer["kind"], answer["rule"]) == (kind, rule)


def test_position_and_nearest_program_boundary():
    node = {"name": "[ap:REC] Unusual artifact"}
    assert classify(node, [WORKING, ROOT])["kind"] == "note"
    assert classify(node, [ROOT, WORKING])["kind"] == "unknown"
    other = {"name": "[ap:INNER] Nested #prog-root"}
    assert classify(node, [other, WORKING, ROOT])["program"] == "[ap:INNER]"
    assert classify(ROOT)["program"] == "[ap:PROGRAM]"
    assert classify(node) == {"kind": "page", "family": "outside", "program": None, "rule": "position"}


def test_explicit_record_evidence_survives_outside_live_roots():
    assert classify({"name": "[ap:REC] ⚖️ RESULT · cut record"}) == {
        "kind": "socket", "family": "work", "program": None, "rule": "title",
    }
    assert classify({"name": "[ap:REC] Unusual artifact #prog-spec"})["kind"] == "spec"
    assert classify({"name": "[ap:REC] Unusual artifact", "note": "dispatch: {}"})["kind"] == "socket"


def test_a_saved_baton_is_not_the_current_conductor_state_from_its_yaml_key():
    saved = {"name": "[ap:D88U9N] Prior live baton · v2401 · before Conductor 305 reconciliation #frozen",
             "note": "```yaml\nconductor_state:\n  version: 2401\n```"}
    current = {"name": "[ap:CURRENT] ⚙️ ConductorState · v2530"}
    # The list defines conductor_state as the current leading edge, not every
    # verbatim snapshot carrying that YAML key.
    assert classify(saved, [current, ROOT]) == {
        "kind": "unknown", "family": "unknown", "program": "[ap:PROGRAM]", "rule": None,
    }


@pytest.mark.parametrize("note,kind", [
    ("```yaml\ngate_record:\n  artifact: Verdict\n  target_version: ‹each handle: the rev you read›\n```", "verdict"),
    ("For the human → [ap:HUMAN]\n\ngate_record:\n  artifact: Result\n  target_version: ‹bad: YAML›\n", "socket"),
    ("A preamble.\n\ngate_record: {artifact: Verdict, verdict: GO}\n", "verdict"),
    ("```yaml\ngate_record:\n  artifact: 'Audit verdict' # a typed field\n  other: [broken\n```", "verdict"),
    ("```yaml\ngate_record:\n  detail:\n    artifact: Verdict\n```", "unknown"),
    ("```python\ngate_record:\n  artifact: Verdict\n```", "unknown"),
    ("unrelated: true\n\n```python\ngate_record:\n  artifact: Verdict\n```", "unknown"),
    ("The words artifact: Verdict are only prose.", "unknown"),
    ("```yaml\ngate_record:\n  artifact: Result (prompt author)\n```", "unknown"),
    ("gate_record:\n  artifact: Decision\n\n```yaml\ngate_record:\n  artifact: Consolidation\n```", "consolidation"),
])
def test_gate_artifact_is_scoped_but_independent_of_unrelated_yaml(note, kind):
    answer = classify({"name": "[ap:FACT] Unusual artifact", "note": note}, [ROOT])
    assert answer["kind"] == kind
    assert answer["rule"] == ("gate" if kind != "unknown" else None)


def test_an_audit_dock_is_not_its_prompt_example_of_a_verdict():
    node = {"name": "[ap:4ASKNJ] 📁 Spec-set audit 1 · Wave 3 · FOUNDATION · split",
            "note": "Write one verdict child, with this note:\n```yaml\ngate_record:\n"
                    "  artifact: Verdict\n  target_version: ‹each handle: the rev you read›\n```"}
    assert classify(node, [ROOT]) == {
        "kind": "audit", "family": "work", "program": "[ap:PROGRAM]", "rule": "title",
    }
