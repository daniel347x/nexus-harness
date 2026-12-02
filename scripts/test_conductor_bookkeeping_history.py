"""U1 P1: tree-derived frontiers and the existing owed/pending/invalid classifier."""
import copy
import importlib

import pytest
import yaml


def engine():
    return importlib.import_module("conductor_bookkeeping")


def block(value):
    return "```yaml\n" + yaml.safe_dump(value, sort_keys=False) + "```\n"


def node(handle, name, parent=None, record=None, **extras):
    return {"id": handle, "ap_id": handle, "parent": parent, "name": f"{handle} {name}",
            "note": block({"gate_record": record}) if record is not None else "",
            "completed": False, **extras}


def result(handle, scope, *, children=False):
    return node(handle, "⚖️ RESULT · done · @25c090b2", scope, report_details=children)


def consolidation(handle, scope, rows, *, kind="PREFIX", absorbs=(), form="SYNTHESIZE",
                  reads=None, sources=(), status="accepted", grandfathered=False, running=False):
    record = {"artifact": "CONSOLIDATION", "form": form, "kind": kind, "rev": 2,
              "status": status, "covers": {"scope": scope, "rows": rows, "absorbs": list(absorbs)},
              "sources": list(sources), "evidence": ["[ap:EXIT]"] if kind == "FINAL" else rows[:1],
              "accepted": {"by": "C", "decision": "[ap:A" + handle[4:-1] + "]", "cites": "none"},
              "grandfathered": grandfathered, "running_prefix": running}
    if reads is not None:
        record["reads"] = reads
    return node(handle, f"⚖️ CONSOLIDATION · {status} · {kind} · rev 2 · {form}", scope, record)


def accept(handle, scope, *, version="rev 2"):
    return node("[ap:A" + handle[4:-1] + "]", f"⚖️ DECISION · CONSOLIDATION accepted @{version}", scope,
                {"on": handle, "target": {"ap": handle, "version": version}})


def assignment(**changes):
    return {"scope": "[ap:OWN]", "inputs": [], **changes}


def test_frontier_by_handles_and_transitive_absorption():
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:WAVE]", "📁 Wave 1", "[ap:PROG]"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:WAVE]"),
        result("[ap:R1]", "[ap:UNIT]"),
        result("[ap:R2]", "[ap:UNIT]"),
        # The next uncovered leaf is ABOVE both PREFIX nodes.
        result("[ap:R3]", "[ap:UNIT]", children=True),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]"]),
        accept("[ap:P1]", "[ap:UNIT]"),
        consolidation("[ap:P2]", "[ap:UNIT]", ["[ap:R2]"], absorbs=["[ap:P1]"]),
        accept("[ap:P2]", "[ap:UNIT]"),
        node("[ap:OWN]", "📁 Chain 1", "[ap:UNIT]"),
        node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
        node("[ap:SKY]", "SkyView", "[ap:UNIT]"),
        node("[ap:SPEC]", "UnitSpec · LOCKED · rev 3", "[ap:UNIT]"),
    ]
    # This is an open fixture: its exit witness is only referenced by later fixtures.
    nodes = [n for n in nodes if n["id"] != "[ap:EXIT]"]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:WAVE]", "[ap:UNIT]", "[ap:OWN]"],
            "nodes": nodes}
    policy = {"standing_inputs": ["[ap:MASTER]"]}
    got = B.derive_inputs(tree, assignment(step_inputs=["[ap:EXTRA]"]), policy)
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:MASTER]", "[ap:SKY]", "[ap:SPEC]",
                                                 "[ap:P2]", "[ap:R3]", "[ap:EXTRA]"]
    assert got["inputs"][3]["version"] == "rev 2"
    assert got["inputs"][4]["how"] == "subtree"
    assert got["frontier"][0]["prefix"] == "[ap:P2]"
    assert set(got["frontier"][0]["covered"]) == {"[ap:R1]", "[ap:R2]", "[ap:P1]"}

    # An archived closed sibling contributes its accepted FINAL, never its internals.
    earlier = [
        node("[ap:PAST]", "📁 Unit 0", "[ap:WAVE]", archived=True),
        result("[ap:LEAF]", "[ap:PAST]", children=True),
        consolidation("[ap:FINAL]", "[ap:PAST]", ["[ap:LEAF]", "[ap:EXIT]"], kind="FINAL", form="SELECT",
                      reads=[{"ap": "[ap:LEAF]", "how": "subtree", "version": "rev 1"}]),
        node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PAST]"),
    ]
    earlier[-1], earlier[-2] = earlier[-2], earlier[-1]
    # Put certification before FINAL.
    earlier = [earlier[0], earlier[1], earlier[2], earlier[3]]
    at = next(i for i, n in enumerate(nodes) if n["id"] == "[ap:UNIT]")
    tree["nodes"] = nodes[:at] + earlier + nodes[at:]
    got = B.derive_inputs(tree, assignment(), policy)
    assert got["history_status"] == "valid", got["diagnostics"]
    assert "[ap:LEAF]" in [i["ap"] for i in got["inputs"]]
    assert "[ap:FINAL]" not in [i["ap"] for i in got["inputs"]]

    # The grandfathered SELECT-PREFIX transmits its auxiliary register explicitly.
    legacy = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"], "nodes": [
        node("[ap:PROG]", "PROGRAM"), result("[ap:OLD]", "[ap:PROG]"),
        node("[ap:REGISTER]", "Cumulative register", "[ap:PROG]"),
        consolidation("[ap:GRAND]", "[ap:PROG]", ["[ap:OLD]"], form="SELECT",
                      reads=[{"ap": "[ap:OLD]", "how": "note"}], sources=["[ap:REGISTER]"],
                      grandfathered=True),
        node("[ap:OWN]", "📁 Unit 1", "[ap:PROG]"),
    ]}
    got = B.derive_inputs(legacy, assignment(), {})
    assert got["history_status"] == "valid"
    assert [i["ap"] for i in got["inputs"]] == ["[ap:OLD]", "[ap:REGISTER]"]


def barrier_tree(*, pending=False, running=False, advanced=False):
    rows = [node("[ap:PROG]", "PROGRAM"), node("[ap:PAST]", "📁 Unit 0", "[ap:PROG]"),
            result("[ap:R1]", "[ap:PAST]")]
    if pending:
        rows += [consolidation("[ap:PENDING]", "[ap:PAST]", ["[ap:R1]"], status="DRAFT", running=running)]
    else:
        rows += [node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PAST]")]
    if advanced:
        rows += [node("[ap:LATER]", "📁 Unit 1", "[ap:PROG]"),
                 result("[ap:LATERRESULT]", "[ap:LATER]")]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:PAST]"], "nodes": rows}


def test_history_classifier_preserves_existing_barriers():
    B = engine()
    owed = B.derive_inputs(barrier_tree(), {"scope": "[ap:PAST]"}, {})
    assert owed["history_status"] == "owed"
    own_lineage = B.derive_inputs(barrier_tree(), {"scope": "[ap:PAST]", "role": "CONSOLIDATOR"}, {})
    assert own_lineage["history_status"] == "owed" and own_lineage["permitted"]
    invalid = B.derive_inputs(barrier_tree(advanced=True), {"scope": "[ap:LATER]"}, {})
    assert invalid["history_status"] == "history_invalid"
    pending = B.derive_inputs(barrier_tree(pending=True), {"scope": "[ap:PAST]"}, {})
    assert pending["history_status"] == "pending PREFIX" and not pending["permitted"]
    running = B.derive_inputs(barrier_tree(pending=True, running=True),
                              {"scope": "[ap:PAST]", "role": "IMPLEMENTER"}, {"running_prefix": "on"})
    assert running["history_status"] == "pending PREFIX" and running["permitted"]
    blocked_final = B.derive_inputs(barrier_tree(pending=True, running=True), {
        "scope": "[ap:PAST]", "role": "CONSOLIDATOR", "kind": "FINAL"}, {"running_prefix": "on"})
    assert not blocked_final["permitted"]
    # Independence changes delivery, never an already-invalid chronology.
    independent = B.derive_inputs(barrier_tree(advanced=True), {"scope": "[ap:LATER]"}, {
        "independence": {"source": "[ap:BRIEF]", "predecessors": [], "symbol_note": "[ap:SYMBOLS]"}})
    assert independent["history_status"] == "history_invalid"


@pytest.mark.parametrize("mutation", [
    "skipped row", "duplicate finals", "wrong acceptance rev", "unhanded child", "row after final",
])
def test_invalid_coverage_and_acceptance_have_specific_diagnostics(mutation):
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             result("[ap:R2]", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PROG]"),
             consolidation("[ap:FINAL]", "[ap:PROG]", ["[ap:R1]", "[ap:R2]", "[ap:EXIT]"], kind="FINAL"),
             accept("[ap:FINAL]", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    assert B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})["history_status"] == "valid"
    if mutation == "skipped row":
        nodes[-2] = consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R2]"])
        nodes[-1] = accept("[ap:P1]", "[ap:PROG]")
        nodes = [n for n in nodes if n["id"] != "[ap:EXIT]"]
    elif mutation == "duplicate finals":
        nodes += [consolidation("[ap:FINAL2]", "[ap:PROG]", ["[ap:R1]", "[ap:R2]"], kind="FINAL")]
    elif mutation == "wrong acceptance rev":
        nodes[-1] = accept("[ap:FINAL]", "[ap:PROG]", version="rev 1")
    elif mutation == "unhanded child":
        nodes.insert(3, node("[ap:CHILD]", "📁 Unit 2", "[ap:PROG]"))
        nodes[-2] = consolidation("[ap:FINAL]", "[ap:PROG]",
                                  ["[ap:R1]", "[ap:R2]", "[ap:CHILD]", "[ap:EXIT]"], kind="FINAL")
    elif mutation == "row after final":
        nodes += [result("[ap:R3]", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid" and got["diagnostics"]


def test_typed_administrative_records_and_working_notes_are_not_leaves():
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:REAL]", "[ap:PROG]"),
             node("[ap:WORK]", "📁 Working notes", "[ap:PROG]"),
             result("[ap:NOTLEAF]", "[ap:WORK]"),
             node("[ap:OWN]", "📁 Unit 1", "[ap:PROG]")]
    for key in ("conductor_log", "conductor_run", "conductor_return"):
        nodes.insert(-1, node(f"[ap:{key.upper().replace('_', '')}]", "An administrative record", "[ap:PROG]",
                              None, note=block({key: {"schema_version": 1, "program": "[ap:PROG]"}})))
    got = B.derive_inputs({"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"],
                           "nodes": nodes}, assignment(), {})
    assert [i["ap"] for i in got["inputs"]] == ["[ap:REAL]"]


def test_acceptance_uses_string_targets_and_revision_fields():
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PROG]"),
             consolidation("[ap:FINAL]", "[ap:PROG]", ["[ap:R1]", "[ap:EXIT]"], kind="FINAL"),
             node("[ap:FIDELITY]", "📁 Fidelity audit 1", "[ap:PROG]", None,
                  note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR",
                                          "target": {"ap": "[ap:FINAL]", "version": "rev 2"}}})),
             node("[ap:AFINAL]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2", "[ap:PROG]",
                  {"artifact": "Decision", "target": "[ap:FINAL]", "target_version": "rev 2", "on": "[ap:FIDELITY]"})]
    tree = {"root": "[ap:PROG]", "nodes": nodes}
    got = B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    nodes[-1]["note"] = block({"artifact": "Decision", "target": "[ap:FINAL]", "target_version": "rev 1"})
    got = B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid"


def test_coverage_preserves_row_order_and_does_not_launder_results():
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             result("[ap:R2]", "[ap:PROG]"),
             consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R1]", "[ap:R2]"]),
             accept("[ap:P1]", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "nodes": nodes}
    assert B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})["history_status"] == "valid"
    nodes[3] = consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R2]", "[ap:R1]"])
    assert B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})["history_status"] == "history_invalid"
    # A RESULT with a target pointing at the PREFIX is activity, not its review lineage.
    nodes[3] = consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R1]"])
    nodes[2]["note"] = block({"gate_record": {"artifact": "Result", "target": "[ap:P1]"},
                             "conductor_run": {"schema_version": 1, "program": "[ap:PROG]"}})
    got = B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert next(f for f in got["frontier"] if f["prefix"])["leaves"][1]["ap"] == "[ap:R2]"


def test_blindness_never_reads_the_mixed_page(tmp_path):
    import asyncio
    from test_conductor_bookkeeping_forms import dispatch, fenced, page, run_block
    from test_oc_step import StepRuntime, execute, full_job, install, memory_entry, start_for
    B = engine()
    runtime = StepRuntime(tmp_path)
    job = full_job(blinded=True, carry={"threads": ["neutral"]})
    run = run_block(next=job, start=start_for())
    run["state"]["memory"]["threads"] = {"neutral": memory_entry("Use the public interface.")}
    install(runtime, run, briefing="Inspect the public interface independently.")
    result = execute(runtime)
    socket = result["produce"]["sockets"]["main"]
    note = runtime.notes[socket][1]
    assert "Inspect the public interface independently." in note and "neutral ·" in note
    assert "[ap:PAGE]" not in note and "[ap:OLD]" not in note and "What came back" not in note
    assert all("[ap:PAGE]" not in runtime.notes[row["id"]][1] for row in asyncio.run(runtime.children(socket)))
    receipt = result["produce"]["receipt"]
    assert runtime.parents[receipt] == "[ap:PAGE]"
    # The ordinary reader gets the source reference and exactly its explicit carry.
    ordinary = StepRuntime(tmp_path / "ordinary")
    job["dispatch"] = dispatch(inputs=[{"ap": "[ap:SPEC]", "how": "note", "version": "rev 3"}])
    install(ordinary, run_block(next=job, start=start_for(), state=run["state"]))
    other = execute(ordinary)
    assert "Assignment source: [ap:PAGE]" in ordinary.notes[other["produce"]["sockets"]["main"]][1]
    # A blinded routine self page is malformed before any effect.
    bad = StepRuntime(tmp_path / "self")
    bad.notes["[ap:PAGE]"] = "[ap:PAGE] Next instruction", page(
        run_block(next={"mode": "self", "form": "full"}),
        header=fenced({"dispatch": full_job(blinded=True)["dispatch"]}) + B.REMINDER + "\n")
    with pytest.raises(B.BookkeepingError, match="6.1"):
        asyncio.run(B.plan_step("[ap:PAGE]", runtime=bad))
    assert not bad.calls


SPEC_LIKE_NOTE = (
    "Prose.\n\n"
    "```python\n"
    "class Example:\n"
    "    pass\n"
    "```\n"
    "```text\n"
    "oc.sh step PAGE --dry-run\n"
    "```\n"
    "```text\n"
    "~/.local/state/OPERATION_KEY/\n"
    "```\n"
    "`OPERATION_KEY` is a filesystem-safe digest.\n\n"
    "```yaml\n"
    "conductor_run:\n"
    "  schema_version: 1\n"
    "```\n"
)


def test_spec_like_mixed_fences_keep_the_history_walk_readable():
    # plan_step derives every full job's core through derive_inputs; a unit child
    # whose note mixes python/text examples with YAML illustrations must not make
    # that walk parse intervening prose as YAML.
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        result("[ap:R1]", "[ap:UNIT]"),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]"]),
        accept("[ap:P1]", "[ap:UNIT]"),
        node("[ap:OWN]", "📁 Chain 1", "[ap:UNIT]"),
        node("[ap:SKY]", "SkyView", "[ap:UNIT]"),
        node("[ap:SPEC]", "UnitSpec · LOCKED · rev 3", "[ap:UNIT]", note=SPEC_LIKE_NOTE),
    ]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]", "[ap:OWN]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(), {"standing_inputs": []})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert "[ap:SPEC]" in [i["ap"] for i in got["inputs"]]
    assert got["frontier"][0]["prefix"] == "[ap:P1]"
