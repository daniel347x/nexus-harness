"""U1 P1: tree-derived frontiers and the existing owed/pending/invalid classifier."""
import copy
import hashlib
import importlib
import json
from pathlib import Path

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


def policy_from_note(text):
    """Decode a policy block through the production record parser, as _context does."""
    B = engine()
    policy = B._record("```yaml\n" + text + "```", "policy")
    assert isinstance(policy, dict)
    return policy


def test_running_prefix_real_decode_matches_the_authored_string():
    # The real unquoted YAML line running_prefix: on decodes as Python True; the
    # decode and the authored string must select the same running-PREFIX meaning,
    # so an unstamped pending running DRAFT does not falsely forbid its reserved
    # next RESULT, while every actual forbidden advance still blocks. [ap:KC2WLP]
    B = engine()
    decoded_on = policy_from_note("policy:\n  running_prefix: on\n")
    assert decoded_on["running_prefix"] is True  # the real decode produced the boolean
    string_on = policy_from_note("policy:\n  running_prefix: 'on'\n")
    assert string_on["running_prefix"] == "on"
    tree = barrier_tree(pending=True, advanced=True)
    pending = next(n for n in tree["nodes"] if n["id"] == "[ap:PENDING]")
    assert "running_prefix: false" in pending["note"]
    pending["note"] = pending["note"].replace("  running_prefix: false\n", "")  # literally unstamped
    tree["nodes"].append(result("[ap:RESERVED]", "[ap:PAST]"))  # the reserved next RESULT socket
    got = B.derive_inputs(tree, {"scope": "[ap:PAST]", "role": "IMPLEMENTER"}, decoded_on)
    assert got["history_status"] == "pending PREFIX", got["diagnostics"]
    assert got["permitted"] and got["diagnostics"] == []
    same = B.derive_inputs(copy.deepcopy(tree), {"scope": "[ap:PAST]", "role": "IMPLEMENTER"}, string_on)
    assert same["history_status"] == got["history_status"] and same["permitted"] == got["permitted"]
    assert same["diagnostics"] == got["diagnostics"]
    decoded_off = policy_from_note("policy:\n  running_prefix: off\n")
    assert decoded_off["running_prefix"] is False  # YAML 1.1 decodes unquoted off as False
    string_off = policy_from_note("policy:\n  running_prefix: 'off'\n")
    assert string_off["running_prefix"] == "off"
    for policy in ({}, decoded_off, string_off):
        blocked = B.derive_inputs(copy.deepcopy(tree), {"scope": "[ap:PAST]", "role": "IMPLEMENTER"}, policy)
        assert blocked["history_status"] == "history_invalid" and not blocked["permitted"], blocked["diagnostics"]
        assert any("advanced past a pending PREFIX" in d["message"] for d in blocked["diagnostics"])
    # An actual forbidden advance stays forbidden under the running policy:
    # a later PREFIX after the pending running checkpoint is still illegal.
    advanced = barrier_tree(pending=True, advanced=True)
    next_pending = next(n for n in advanced["nodes"] if n["id"] == "[ap:PENDING]")
    next_pending["note"] = next_pending["note"].replace("  running_prefix: false\n", "")
    advanced["nodes"].append(consolidation("[ap:P2]", "[ap:PAST]", ["[ap:R1]"], status="DRAFT"))
    later = B.derive_inputs(advanced, {"scope": "[ap:PAST]", "role": "IMPLEMENTER"}, decoded_on)
    assert later["history_status"] == "history_invalid"
    assert any("advanced past a pending PREFIX" in d["message"] for d in later["diagnostics"])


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
    # The delivered dispatch now keeps the authored exclusion list (WO-1): the
    # forbidden handle is named as excluded, never delivered as an input or prose.
    delivered = B._record(note, "dispatch") or {}
    probe = note
    for entry in delivered.get("reads_forbidden") or []:
        probe = probe.replace(str(entry), "")
    assert "[ap:PAGE]" not in probe and "What came back" not in probe and "[ap:OLD]" not in probe
    assert all(item["ap"] != "[ap:OLD]" for item in delivered.get("inputs", []))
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


def authoring_decision(handle, name, scope, *, gate=None, dispatch=None):
    note = (block({"gate_record": gate}) if gate else "") + (block({"dispatch": dispatch}) if dispatch else "")
    return node(handle, name, scope, note=note)


def select_final(handle, scope, rows, leaf, go, leaf_details=False):
    return node(handle, f"⚖️ CONSOLIDATION · accepted · FINAL · covers {scope} · rev 1 · SELECT {leaf}", scope,
                {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 1,
                 "status": "accepted", "covers": {"scope": scope, "absorbs": [], "rows": rows},
                 "sources": [leaf], "reads": [{"ap": leaf, "how": "subtree" if leaf_details else "note"}],
                 "evidence": [go], "accepted": {"by": "C", "decision": "none (SELECT)", "cites": "none"}})


def go_node(handle, scope, target, *, nested=False, with_target=True,
            title="⚖️ GO · Chain 1 r1 · focused r1 · VERIFICATION"):
    record = {"artifact": "Verdict", "verdict": "GO"}
    if with_target:
        record["target"] = f"{target} the audited result"
    return node(handle, title, scope,
                note=block({"gate_record": record}) if nested else block(record))


def test_spec_authoring_lineage_is_not_activity():
    # The spec-class authoring lineage (a SPEC_AUTHOR revision decision, a
    # title-located spec deferral) is never execution activity; a decision that
    # merely cites the LOCK stays activity. [ap:VL689Q] §3, [ap:IABDLR] §5.
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:USP1]", "UnitSpec · U1 · rev 3 · LOCKED", "[ap:UNIT]"),
        authoring_decision("[ap:REV1]", "⚖️ DECISION · accept A1–A4 · → rev 2 · on [ap:VER1] · conductor", "[ap:UNIT]",
                           gate={"artifact": "Decision", "target": "[ap:USP1]", "target_version": "rev 1",
                                 "on": "[ap:VER1]"},
                           dispatch={"role": "SPEC_AUTHOR", "mode": "REVISE",
                                     "target": {"ap": "[ap:USP1]", "version": "rev 2"}}),
        authoring_decision("[ap:DEFER]", "⚖️ DECISION · defer RS-27 · on [ap:USP1] · Manager-Session-347", "[ap:UNIT]"),
        authoring_decision("[ap:OPEN]", "⚖️ DECISION · open the build · on [ap:SEAL3] · conductor", "[ap:UNIT]",
                           gate={"artifact": "Decision", "target": "[ap:USP1]", "target_version": "rev 3",
                                 "on": "[ap:SEAL3]"}),
        node("[ap:SEAL3]", "⚖️ DECISION · UnitSpec U1 rev 3 LOCK · on [ap:FAUD]", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:UNIT]"),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:OPEN]", "[ap:R1]"]),
        accept("[ap:P1]", "[ap:UNIT]"),
    ]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {"standing_inputs": []})
    assert got["history_status"] == "valid", got["diagnostics"]
    # The whole ordered core: the spec, and neither the LOCK DECISION nor any
    # other title-only signpost.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:USP1]"]


def test_title_mentions_do_not_make_child_scopes():
    # Opening decisions, focused audit docks and RESULT roots are rows, not
    # scopes; the real chains carry their own accepted SELECT FINALs and close
    # on their focused GOs. [ap:VL689Q] host/§3, [ap:IABDLR] §5.
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        authoring_decision("[ap:OPEN1]", "⚖️ DECISION · open Chain 1 · on [ap:VD1] · Manager-Session-350", "[ap:UNIT]",
                           gate={"artifact": "Decision", "on": "[ap:VD1]"}),
        node("[ap:VD1]", "⚖️ VERDICT · routing · GO", "[ap:UNIT]"),
        node("[ap:CH1]", "📁 Chain 1", "[ap:UNIT]"),
        result("[ap:R1C]", "[ap:CH1]", children=True),
        node("[ap:AD1]", "📁 Audit 1 · Chain 1 r1 · focused · @ce8bdffe", "[ap:CH1]"),
        go_node("[ap:GO1]", "[ap:AD1]", "[ap:R1C]"),
        select_final("[ap:F1]", "[ap:CH1]", ["[ap:R1C]", "[ap:AD1]"], "[ap:R1C]", "[ap:GO1]", leaf_details=True),
        authoring_decision("[ap:OPEN2]", "⚖️ DECISION · open Chain 2 · on [ap:VD2] · conductor L1", "[ap:UNIT]",
                           gate={"artifact": "Decision", "on": "[ap:VD2]"}),
        node("[ap:CH2]", "📁 Chain 2", "[ap:UNIT]"),
        result("[ap:R2C]", "[ap:CH2]", children=True),
        node("[ap:AD2]", "📁 Audit 1 · Chain 2 r1 · focused · @ae1ccd19", "[ap:CH2]"),
        go_node("[ap:GO2]", "[ap:AD2]", "[ap:R2C]", title="⚖️ GO · Chain 2 r1 · focused r1 · VERIFICATION"),
        select_final("[ap:F2]", "[ap:CH2]", ["[ap:R2C]", "[ap:AD2]"], "[ap:R2C]", "[ap:GO2]", leaf_details=True),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:GO1]", "[ap:UNIT]"),
        node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Unit 1 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 2, "status": "accepted",
              "covers": {"scope": "[ap:UNIT]", "absorbs": [],
                         "rows": ["[ap:OPEN1]", "[ap:CH1]", "[ap:OPEN2]", "[ap:CH2]", "[ap:CERT]"]},
              "sources": ["[ap:F1]", "[ap:F2]"], "evidence": ["[ap:CERT]"],
              "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
        accept("[ap:UF]", "[ap:UNIT]", version="rev 2"),
    ]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {"standing_inputs": []})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:UF]"]


# --- U1-SEL1 · a SELECT absorbing a running PREFIX reads as CONSOLIDATION §2's
# normalized leaf set: the accepted PREFIX's own leaves, then only the rows it
# does not already cover ([ap:SNRTD6]; Desk-187 DR-20261205-070). ---

def select_absorbing_final(handle, scope, rows, absorbs, leaves, go):
    return node(handle, f"⚖️ CONSOLIDATION · accepted · FINAL · covers {scope} · rev 1 · SELECT", scope,
                {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 1,
                 "status": "accepted", "covers": {"scope": scope, "absorbs": list(absorbs), "rows": list(rows)},
                 "sources": [i["ap"] for i in leaves], "reads": list(leaves),
                 "evidence": [go], "accepted": {"by": "C", "decision": "none (SELECT)", "cites": "none"}})


def chain3_select_tree(final):
    """Chain 3's real shape at [ap:SNRTD6]: round 1's RESULT, its audit dock, Leg 1's
    RESULT and the re-charter DECISION, all absorbed by the accepted running PREFIX;
    then Leg 2's RESULT; the round 2 audit dock with its GO; the SELECT FINAL."""
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:CHN3]", "📁 Chain 3", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:CHN3]"),
        node("[ap:AD1]", "📁 Audit 1 · Chain 3 r1 · focused · @eabe47f0", "[ap:CHN3]"),
        result("[ap:RL1]", "[ap:CHN3]"),
        node("[ap:RC]", "⚖️ DECISION · re-charter Chain 3 · on [ap:AD1] · Desk-170", "[ap:CHN3]"),
        result("[ap:RL2]", "[ap:CHN3]", children=True),
        node("[ap:AD2]", "📁 Audit 2 · Chain 3 r2 · focused · @8aba9a38", "[ap:CHN3]"),
        go_node("[ap:GO2]", "[ap:AD2]", "[ap:RL2]", title="⚖️ GO · Chain 3 r2 · focused · VERIFICATION"),
        consolidation("[ap:PF]", "[ap:CHN3]", ["[ap:R1]", "[ap:AD1]", "[ap:RL1]", "[ap:RC]"]),
        accept("[ap:PF]", "[ap:CHN3]"),
        final,
    ]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]", "[ap:CHN3]"], "nodes": nodes}


def chain3_select_final(reads, rows=("[ap:RL2]", "[ap:AD2]")):
    return select_absorbing_final("[ap:SF]", "[ap:CHN3]", rows, ["[ap:PF]"],
                                  [{"ap": ap, "how": "subtree"} for ap in reads], "[ap:GO2]")


def test_chain3sel_a_select_absorbing_a_running_prefix_reads_as_the_normalized_leaf_set():
    B = engine()
    got = B.derive_inputs(chain3_select_tree(chain3_select_final(["[ap:PF]", "[ap:RL2]"])),
                          assignment(scope="[ap:CHN3]"), {"standing_inputs": []})
    assert got["history_status"] == "valid", got["diagnostics"]
    chain = next(f for f in got["frontier"] if f["scope"] == "[ap:CHN3]")
    assert chain["prefix"] == "[ap:PF]"
    assert [i["ap"] for i in chain["leaves"]] == ["[ap:PF]", "[ap:RL2]"]


def test_chain3sel_a_unit_select_absorbing_a_running_prefix_reads_as_the_normalized_leaf_set():
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        result("[ap:R1]", "[ap:UNIT]"),
        result("[ap:R2]", "[ap:UNIT]"),
        consolidation("[ap:PU]", "[ap:UNIT]", ["[ap:R1]", "[ap:R2]"]),
        accept("[ap:PU]", "[ap:UNIT]"),
        result("[ap:R3]", "[ap:UNIT]"),
        node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
        consolidation("[ap:UF]", "[ap:UNIT]", ["[ap:R3]", "[ap:EXIT]"], kind="FINAL", form="SELECT",
                      absorbs=["[ap:PU]"],
                      reads=[{"ap": "[ap:PU]", "how": "note"}, {"ap": "[ap:R3]", "how": "note"}]),
    ]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {"standing_inputs": []})
    assert got["history_status"] == "valid", got["diagnostics"]
    unit = next(f for f in got["frontier"] if f["scope"] == "[ap:UNIT]")
    assert unit["prefix"] == "[ap:PU]"
    assert [i["ap"] for i in unit["leaves"]] == ["[ap:PU]", "[ap:R3]"]


@pytest.mark.parametrize("case", ["drop", "reorder", "relist_absorbed", "three_leaves"])
def test_chain3sel_a_select_absorbing_a_prefix_still_refuses(case):
    B = engine()
    if case == "drop":
        reads, message = ["[ap:PF]"], "A SELECT omits, chooses or reorders a normalized leaf."
    elif case == "reorder":
        reads, message = ["[ap:RL2]", "[ap:PF]"], "A SELECT omits, chooses or reorders a normalized leaf."
    elif case == "relist_absorbed":
        reads, message = ["[ap:PF]", "[ap:R1]"], "A SELECT omits, chooses or reorders a normalized leaf."
    else:
        reads, message = ["[ap:PF]", "[ap:RL2]", "[ap:R1]"], "A SELECT must transmit all of at most two leaves."
    got = B.derive_inputs(chain3_select_tree(chain3_select_final(reads)),
                          assignment(scope="[ap:CHN3]"), {"standing_inputs": []})
    assert got["history_status"] == "history_invalid", got["diagnostics"]
    assert any(d["message"] == message for d in got["diagnostics"]), got["diagnostics"]


# --- WorkOrder WO-2: spec-lineage signposts are neither rows nor required inputs. ---

def standard_unit(*, audit_dispatch=False, archived=False, real_titles=False):
    """The standard SPEC LINEAGE layout: the spec, its audit signposts (one with a
    SPEC_AUDITOR dispatch, one without) and its LOCK flat in the unit, then the
    Implementation dock holding RESULTs under an accepted PREFIX, and a Chain 1
    for an assignment inside the unit."""
    dispatch_note = {"note": block({"dispatch": {"role": "SPEC_AUDITOR",
                                                 "target": {"ap": "[ap:SPEC]", "version": "rev 1"}}})}
    audits_parent = "[ap:AUTH]" if archived else "[ap:UNIT]"

    def audit(handle, number, **extras):
        if real_titles:
            name = f"📁 Spec audit {number} · fresh-eye @rev 1 · UnitSpec U1 · split"
        else:
            name = f"📁 Audit {number} · UnitSpec U1 rev 1 · spec review"
        return node(handle, name, audits_parent, **extras)

    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1 · Specification 1", "[ap:PROG]"),
        node("[ap:SPEC]", "UnitSpec · U1 · rev 3 · LOCKED", "[ap:UNIT]"),
    ]
    if archived:
        nodes.append(node("[ap:AUTH]", "📁 Authoring history", "[ap:UNIT]"))
    nodes += [
        audit("[ap:SA1]", 1, **dispatch_note),
        audit("[ap:SA2]", 2),
        node("[ap:LOCK]", "⚖️ DECISION · UnitSpec U1 rev 3 LOCK · on [ap:SA2]", "[ap:UNIT]"),
        node("[ap:IMPL]", "📁 Implementation", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:IMPL]"),
        result("[ap:R2]", "[ap:IMPL]"),
        node("[ap:OWN]", "📁 Chain 1", "[ap:IMPL]"),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:R2]"]),
        accept("[ap:P1]", "[ap:IMPL]"),
    ]
    return {"root": "[ap:PROG]", "nodes": nodes}


def test_spec_audits_are_not_rows_standard_layout():
    B = engine()
    got = B.derive_inputs(standard_unit(), {"scope": "[ap:OWN]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:SPEC]", "[ap:P1]"]


def test_real_spec_audit_titles_are_not_core_inputs():
    B = engine()
    got = B.derive_inputs(standard_unit(real_titles=True), {"scope": "[ap:OWN]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:SPEC]", "[ap:P1]"]


def test_spec_audits_under_authoring_history():
    B = engine()
    got = B.derive_inputs(standard_unit(archived=True), {"scope": "[ap:OWN]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:SPEC]", "[ap:P1]"]


def test_unit_final_covers_execution_rows_only():
    """A unit FINAL covering the execution rows only is valid: the spec-audit
    dock beside them is never an uncovered activity row."""
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:SA1]", "📁 Audit 1 · UnitSpec U1 rev 1 · spec audit", "[ap:UNIT]"),
        authoring_decision("[ap:OPEN1]", "⚖️ DECISION · open Chain 1 · on [ap:VD1] · conductor", "[ap:UNIT]",
                           gate={"artifact": "Decision", "on": "[ap:VD1]"}),
        node("[ap:VD1]", "⚖️ VERDICT · routing · GO", "[ap:UNIT]"),
        node("[ap:CH1]", "📁 Chain 1", "[ap:UNIT]"),
        result("[ap:R1C]", "[ap:CH1]", children=True),
        node("[ap:AD1]", "📁 Audit 1 · Chain 1 r1 · focused · @ce8bdffe", "[ap:CH1]"),
        go_node("[ap:GO1]", "[ap:AD1]", "[ap:R1C]"),
        select_final("[ap:F1]", "[ap:CH1]", ["[ap:R1C]", "[ap:AD1]"], "[ap:R1C]", "[ap:GO1]", leaf_details=True),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:GO1]", "[ap:UNIT]"),
        node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Unit 1 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 2, "status": "accepted",
              "covers": {"scope": "[ap:UNIT]", "absorbs": [], "rows": ["[ap:OPEN1]", "[ap:CH1]", "[ap:CERT]"]},
              "sources": ["[ap:F1]"], "evidence": ["[ap:CERT]"],
              "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
        accept("[ap:UF]", "[ap:UNIT]", version="rev 2"),
    ]
    tree = {"root": "[ap:PROG]", "nodes": nodes}
    got = B.derive_inputs(tree, {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:UF]"]


def test_execution_audit_titles_stay_rows():
    # Control: execution audits keep today's treatment — audit-shaped docks
    # without a spec-class title, role or target stay activity rows.
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:CLOSURE]", "📁 Audit 1 · U1 build · clean-room closure · 8a7307d5 · split", "[ap:UNIT]"),
        node("[ap:FOCUSED]", "📁 Audit 1 · Chain 1 r1 · focused · @ce8bdffe", "[ap:UNIT]"),
    ]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    rows = [r["id"] for r in t.rows(t.resolve("[ap:UNIT]"))]
    assert rows == ["[ap:CLOSURE]", "[ap:FOCUSED]"]


# --- U1-ROWS1 (Desk-139 DR-20261204-133): a build audit at a build commit is activity. ---

def build_audit_dock(handle, number, *, title=None, role="ADJUDICATOR", version="ce8bdffe"):
    """One audit-shaped dock at unit level whose dispatch target names the
    UnitSpec; `version` is the target's version (a commit by default), `title`
    overrides the build-audit title (a spec-audit title exercises the title
    branch), `role` the dispatch role."""
    name = title or f"📁 Audit {number} · U1 build · @{version} · split"
    return node(handle, name, "[ap:UNIT]",
                note=block({"dispatch": {"role": role, "target": {"ap": "[ap:SPEC]", "version": version}}}))


def u4_build_unit(*, lineage_docks=(), build_commits=("527645fb", "ce8bdffe", "ae1ccd19")):
    """U4's real layout (Ledger U1-ROWS1): the UnitSpec, its spec-audit signpost
    and the LOCK flat in the unit; 📁 Implementation holding RESULT rows and a
    closed chain; the build-opening DECISION and the build audit docks at unit
    level whose adjudicator dispatch targets the UnitSpec at a build commit; the
    CERTIFIED DECISION; an accepted SYNTHESIZE FINAL covering them; then the
    FINAL's fidelity lineage. `lineage_docks` adds audit-shaped docks that stay
    spec lineage; the FINAL never covers them. `build_commits=()` builds the
    same unit without build audits (the WO-2 control shape)."""
    covers = ["[ap:R1]", "[ap:R2]", "[ap:CH1]", "[ap:OPEN]"]
    build_docks = []
    for number, version in enumerate(build_commits, start=1):
        handle = f"[ap:BA{number}]"
        build_docks.append(build_audit_dock(handle, number, version=version))
        covers.append(handle)
    covers.append("[ap:CERT]")
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1 · records", "[ap:PROG]"),
        node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
        node("[ap:DEFER]", "⚖️ DECISION · defer RS-27 · on [ap:SPEC] · Manager-Session-347", "[ap:UNIT]",
             {"artifact": "Decision", "on": "[ap:SPEC]"}),
        node("[ap:SA1]", "📁 Spec audit 1 · fresh-eye @rev 1 · UnitSpec U1 · split", "[ap:UNIT]"),
        node("[ap:LKD1]", "⚖️ DECISION · LOCK at rev 1 · on [ap:SPEC] · Inbox-050", "[ap:UNIT]"),
        node("[ap:IMPL]", "📁 Implementation", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:IMPL]"),
        result("[ap:R2]", "[ap:IMPL]"),
        node("[ap:CH1]", "📁 Chain 1", "[ap:IMPL]"),
        result("[ap:RC1]", "[ap:CH1]", children=True),
        node("[ap:AD1]", "📁 Audit 1 · Chain 1 r1 · focused · @ce8bdffe", "[ap:CH1]"),
        go_node("[ap:GO1]", "[ap:AD1]", "[ap:RC1]"),
        select_final("[ap:F1]", "[ap:CH1]", ["[ap:RC1]", "[ap:AD1]"], "[ap:RC1]", "[ap:GO1]", leaf_details=True),
        node("[ap:OPEN]", "⚖️ DECISION · open U1's build · on [ap:LKD1] · conductor", "[ap:UNIT]",
             {"artifact": "Decision", "on": "[ap:LKD1]"}),
        *build_docks,
        *lineage_docks,
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:GO1] · conductor L1", "[ap:UNIT]",
             {"artifact": "Decision", "on": "[ap:GO1]"}),
        node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Unit 1 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 2, "status": "accepted",
              "covers": {"scope": "[ap:UNIT]", "absorbs": [], "rows": covers},
              "sources": ["[ap:F1]"], "evidence": ["[ap:CERT]"],
              "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
        accept("[ap:UF]", "[ap:UNIT]", version="rev 2"),
        node("[ap:FA1]", "📁 Audit · fidelity · U1 FINAL @rev 1", "[ap:UNIT]",
             note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR",
                                      "target": {"ap": "[ap:UF]", "version": "rev 1"}}})),
        node("[ap:DPX]", "⚖️ DECISION · §9.1 discharged · on [ap:FA1] · Inbox-053", "[ap:UNIT]",
             {"artifact": "Decision", "on": "[ap:FA1]"}),
        node("[ap:FA2]", "📁 Audit 2 · fidelity · U1 FINAL @rev 2", "[ap:UNIT]",
             note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR",
                                      "target": {"ap": "[ap:UF]", "version": "rev 2"}}})),
    ]
    return {"root": "[ap:PROG]", "nodes": nodes}


def test_build_audit_rows_at_build_commits_u4_shape():
    # U4's build audit docks (e.g. Audit 2 [ap:T9YR5X] and Audit 3 [ap:9ZY2M5],
    # dispatch `target: {ap: "[ap:FPB305]", version: "ce8bdffe"}`) target the
    # LOCKED UnitSpec at a build commit: they reviewed built code, so they are
    # activity rows of the unit and its accepted FINAL covering them is valid.
    # At base they dropped out of the rows as spec lineage by target and check 4
    # refused every dispatch: "The covers span names a non-activity row or a row
    # outside its scope."
    B = engine()
    tree = u4_build_unit()
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree(tree)
    rows = [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    for handle in ("[ap:BA1]", "[ap:BA2]", "[ap:BA3]", "[ap:OPEN]", "[ap:CERT]"):
        assert handle in rows
    for handle in ("[ap:SA1]", "[ap:LKD1]", "[ap:DEFER]"):
        assert handle not in rows
    for handle in ("[ap:BA1]", "[ap:BA2]", "[ap:BA3]"):
        assert not t.spec_audit(t.resolve(handle))
    assert t.spec_audit(t.resolve("[ap:SA1]"))


def test_spec_audit_signposts_stay_lineage_at_commits_and_revs():
    # WO-2 regression control for U1-ROWS1: the same dock shape stays authoring
    # lineage — not rows — when the target names a rev (no commit), when the dock
    # is titled as a spec audit, and when the dispatch role is SPEC_AUDITOR,
    # even at a commit. Green at base and after the fix.
    B = engine()
    lineage = (
        build_audit_dock("[ap:LD1]", 1, version="rev 1"),
        build_audit_dock("[ap:LD2]", 2, title="📁 Audit 2 · Spec audit · UnitSpec U1 · @ce8bdffe · split"),
        build_audit_dock("[ap:LD3]", 3, role="SPEC_AUDITOR", version="ae1ccd19"),
    )
    tree = u4_build_unit(lineage_docks=lineage, build_commits=())
    t = B._Tree(tree)
    rows = [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    for handle in ("[ap:LD1]", "[ap:LD2]", "[ap:LD3]", "[ap:SA1]"):
        assert handle not in rows
        assert t.spec_audit(t.resolve(handle))
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]


# --- U1-ROWS2 (Desk-143 DR-20261204-142): every audit-titled dock is audit-shaped. ---

def focused_audit_dock(handle, lead, *, parent="[ap:IMPL]", target="[ap:R1]", version="56bd3dfe",
                       role="FOCUSED_AUDITOR"):
    """One `📁 ‹lead› · … · ‹commit›` audit dock whose dispatch targets an
    artifact at a version, as U1's two focused-audit docks do (c08c6a20
    dispatches FOCUSED_AUDITOR at [ap:VYLTTN] @56bd3dfe; 77666077 at
    [ap:SGTE0W] @c116a0f1)."""
    return node(handle, f"📁 {lead} · U1 maintenance · {version}", parent,
                note=block({"dispatch": {"role": role, "target": {"ap": target, "version": version}}}))


def maintenance_unit(lead_a, lead_b):
    """U1's real shape (Ledger U1-ROWS2): 📁 Implementation holding a RESULT
    row, two audit-titled docks outside any chain (each a FOCUSED_AUDITOR
    dispatch whose target is that RESULT at a commit), a DECISION row, and an
    accepted SYNTHESIZE running PREFIX whose covers.rows names them, with its
    acceptance DECISION."""
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1 · U1", "[ap:PROG]"),
        node("[ap:IMPL]", "📁 Implementation", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:IMPL]"),
        focused_audit_dock("[ap:FA1]", lead_a, version="56bd3dfe"),
        focused_audit_dock("[ap:FA2]", lead_b, version="c116a0f1"),
        node("[ap:DEC]", "⚖️ DECISION · route the merge · on [ap:R1] · conductor", "[ap:IMPL]",
             {"artifact": "Decision", "on": "[ap:R1]"}),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:FA1]", "[ap:FA2]", "[ap:DEC]"], running=True),
        accept("[ap:P1]", "[ap:UNIT]"),
    ]
    return {"root": "[ap:PROG]", "nodes": nodes}


@pytest.mark.parametrize("leads", [("Focused audit", "Focused audit"), ("General audit", "Build audit")],
                         ids=["focused", "general-build"])
def test_audit_dock_rows_focused_family_are_activity(leads):
    # U1-ROWS2: an audit-titled 📁 dock is audit-shaped whatever the qualifier,
    # so U1's two focused-audit docks covered by the accepted running PREFIX
    # [ap:R53WI6] are activity rows and a full-form step's check 4 no longer
    # refuses with "The covers span names a non-activity row or a row outside
    # its scope." An audit of implementation-side work is an activity row; a
    # build audit (its target at a commit) stays activity through spec_audit.
    B = engine()
    tree = maintenance_unit(*leads)
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree(tree)
    rows = [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    assert rows == ["[ap:R1]", "[ap:FA1]", "[ap:FA2]", "[ap:DEC]", "[ap:P1]", "[ap:AP1]"]
    for handle in ("[ap:FA1]", "[ap:FA2]"):
        assert not t.spec_audit(t.resolve(handle))


def test_audit_dock_rows_spec_lineage_stays_authoring():
    # U1-ROWS2 control (green at base and after): a newly audit-shaped focused
    # dock stays authoring lineage — never a row — when its dispatch role is
    # SPEC_AUDITOR, its target names a spec-class artifact at a rev, or its
    # title says spec, exactly as WO-2 and U1-ROWS1 made them.
    B = engine()
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1 · U1", "[ap:PROG]"),
        node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
        focused_audit_dock("[ap:FT1]", "Focused audit", parent="[ap:UNIT]", target="[ap:SPEC]",
                           version="ce8bdffe", role="SPEC_AUDITOR"),
        focused_audit_dock("[ap:FT2]", "Focused audit", parent="[ap:UNIT]", target="[ap:SPEC]", version="rev 1"),
        focused_audit_dock("[ap:FT3]", "Spec audit", parent="[ap:UNIT]", target="[ap:SPEC]", version="rev 2"),
    ]
    tree = {"root": "[ap:PROG]", "nodes": nodes}
    t = B._Tree(tree)
    rows = [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    for handle in ("[ap:FT1]", "[ap:FT2]", "[ap:FT3]"):
        assert handle not in rows
        assert t.spec_audit(t.resolve(handle))


def test_focused_go_exit_witnesses():
    B = engine()

    def chain(extra=(), final_evidence="[ap:GO1]"):
        nodes = [
            node("[ap:PROG]", "PROGRAM"),
            node("[ap:CH1]", "📁 Chain 1", "[ap:PROG]"),
            result("[ap:R1]", "[ap:CH1]"),
            node("[ap:F1]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Chain 1 · rev 1 · SYNTHESIZE", "[ap:CH1]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1, "status": "accepted",
                  "covers": {"scope": "[ap:CH1]", "absorbs": [], "rows": ["[ap:R1]"]},
                  "sources": ["[ap:R1]"], "evidence": [final_evidence],
                  "accepted": {"by": "C", "decision": "[ap:AF1]", "cites": "none"}}),
            accept("[ap:F1]", "[ap:CH1]", version="rev 1"),
            *extra,
        ]
        return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:CH1]"], "nodes": nodes}

    # The witnessed top-level focused GO, GO before focused in the title.
    got = B.derive_inputs(chain(extra=[go_node("[ap:GO1]", "[ap:CH1]", "[ap:R1]")]),
                          assignment(scope="[ap:CH1]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]

    # The nested form and the opposite canonical title order keep working.
    nested = go_node("[ap:GO1]", "[ap:CH1]", "[ap:R1]", nested=True,
                     title="⚖️ focused r1 · VERIFICATION · GO")
    got = B.derive_inputs(chain(extra=[nested]), assignment(scope="[ap:CH1]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]

    # A verdict record with no node target still closes on ancestry.
    bare = go_node("[ap:GO1]", "[ap:CH1]", "[ap:R1]", with_target=False)
    got = B.derive_inputs(chain(extra=[bare]), assignment(scope="[ap:CH1]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]

    # A plain RESULT names no exit witness; the refusal is preserved.
    got = B.derive_inputs(chain(final_evidence="[ap:R1]"), assignment(scope="[ap:CH1]"), {})
    assert got["history_status"] == "history_invalid"
    assert any("no exit witness" in d["message"] for d in got["diagnostics"])

    # A GO whose target is another scope's work does not close this chain.
    stray = chain(extra=[go_node("[ap:GO1]", "[ap:CH1]", "[ap:OTHER]"),
                         node("[ap:OTHER]", "⚖️ RESULT · another scope's work", "[ap:PROG]")])
    got = B.derive_inputs(stray, assignment(scope="[ap:CH1]"), {})
    assert got["history_status"] == "history_invalid"
    assert any("no exit witness" in d["message"] for d in got["diagnostics"])

    # Two accepted FINALs in one scope still compete.
    second = node("[ap:F2]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Chain 1 · rev 1 · SYNTHESIZE", "[ap:CH1]",
                  {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1, "status": "accepted",
                   "covers": {"scope": "[ap:CH1]", "absorbs": [], "rows": ["[ap:R1]"]},
                   "sources": ["[ap:R1]"], "evidence": ["[ap:GO1]"],
                   "accepted": {"by": "C", "decision": "[ap:AF2]", "cites": "none"}})
    got = B.derive_inputs(chain(extra=[second, accept("[ap:F2]", "[ap:CH1]", version="rev 1")]),
                          assignment(scope="[ap:CH1]"), {})
    assert any("Two accepted FINALs exist" in d["message"] for d in got["diagnostics"])


def test_scope_identity_is_anchored():
    B = engine()
    titles = {"[ap:CH1]": "📁 Chain 1", "[ap:UNIT1]": "Unit U1 · a scope", "[ap:SESS2]": "📁 Session S2",
              "[ap:WAYP1]": "📁 Waypoint 1", "[ap:WAVE1]": "📁 Wave 1",
              "[ap:DEC1]": "⚖️ DECISION · open Chain 1 · on [ap:X]", "[ap:RES1]": "⚖️ RESULT · U4 Chain 2 r1 · done",
              "[ap:AUD1]": "📁 Audit 1 · Chain 1 r1 · focused · @ce8bdffe",
              "[ap:LOCK1]": "⚖️ DECISION · UnitSpec U1 rev 3 LOCK"}
    rows = [node("[ap:PROG]", "PROGRAM")] + [node(h, title, "[ap:PROG]") for h, title in titles.items()]
    t = B._Tree({"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": rows})
    for handle, title in titles.items():
        expected = handle in ("[ap:CH1]", "[ap:UNIT1]", "[ap:SESS2]", "[ap:WAYP1]", "[ap:WAVE1]")
        assert t.is_scope(t.resolve(handle)) is expected, title


def test_skipped_rows_missing_and_competing_frontiers_still_fail():
    B = engine()
    # A FINAL whose span skips a real activity row still fails.
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        authoring_decision("[ap:OPEN]", "⚖️ DECISION · open the build · on [ap:LOCK] · conductor", "[ap:UNIT]",
                           gate={"artifact": "Decision", "on": "[ap:LOCK]"}),
        result("[ap:R1]", "[ap:UNIT]"),
        result("[ap:R2]", "[ap:UNIT]"),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R2]", "[ap:UNIT]"),
        node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Unit 1 · rev 1 · SYNTHESIZE", "[ap:UNIT]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1, "status": "accepted",
              "covers": {"scope": "[ap:UNIT]", "absorbs": [], "rows": ["[ap:R2]"]},
              "sources": ["[ap:R2]"], "evidence": ["[ap:CERT]"],
              "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
        accept("[ap:UF]", "[ap:UNIT]", version="rev 1"),
    ]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "history_invalid"
    assert any("skips an activity row" in d["message"] for d in got["diagnostics"])

    # A covered child scope without its own accepted FINAL still fails.
    orphan = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        node("[ap:CH1]", "📁 Chain 1", "[ap:UNIT]"),
        result("[ap:R1C]", "[ap:CH1]"),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1C]", "[ap:UNIT]"),
        node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Unit 1 · rev 1 · SYNTHESIZE", "[ap:UNIT]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1, "status": "accepted",
              "covers": {"scope": "[ap:UNIT]", "absorbs": [], "rows": ["[ap:CH1]", "[ap:CERT]"]},
              "sources": ["[ap:R1C]"], "evidence": ["[ap:CERT]"],
              "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
        accept("[ap:UF]", "[ap:UNIT]", version="rev 1"),
    ]
    got = B.derive_inputs({"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": orphan},
                          assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "history_invalid"
    assert any("child without its accepted FINAL" in d["message"] for d in got["diagnostics"])

    # Competing accepted PREFIXes at one scope still fail.
    competing = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
        result("[ap:R1]", "[ap:UNIT]"),
        result("[ap:R2]", "[ap:UNIT]"),
        consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]"]),
        accept("[ap:P1]", "[ap:UNIT]"),
        consolidation("[ap:P2]", "[ap:UNIT]", ["[ap:R2]"]),
        accept("[ap:P2]", "[ap:UNIT]"),
    ]
    got = B.derive_inputs({"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": competing},
                          assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "history_invalid"
    assert any("compete instead of absorbing" in d["message"] for d in got["diagnostics"])


def mixed_lineage_nodes(covers=None, pin=None):
    """The U2 Implementation-Dock span exactly as retained in the verified
    read-only diagnosis snapshot
    /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/cost-plan-027/
    conductor/history-inventory.json (file SHA-256 d926f4a4c395f742795c57af7625575b
    d9d72f537f69df17a9294f926db4e34d, nodes SHA-256 14f43a462545e218b8db2417eba37816
    40ad5b80ede2b1c0d0c873e457304c36, 1,242 nodes, exported 2026-12-03T08:37:25Z).
    Carried byte-exact: every edge the history walk reads — gate on/target,
    dispatch role/target, covers, absorption chains and acceptance pins — for
    [ap:WTC7GG], [ap:NS6563], [ap:JP4EBV], [ap:9LOMET], [ap:034D3A] and their
    acceptance decisions [ap:APR0RG], [ap:0661PH], [ap:OU823G], [ap:3UWHGC],
    [ap:M5PJM7]; the pure account revision [ap:CI97G5] and the mixed decisions
    [ap:ZZJPYO], [ap:ER24DT], [ap:KC2WLP]; the ruling edges of [ap:0ANBWJ],
    [ap:PH66AS], [ap:593XI7], [ap:PF9S5H] and [ap:49YDWV]. Not carried, and
    inert to this classification: the Leg RESULT rows' worker prose (notes are
    empty), the tail of titles captured truncated, the consolidation nodes' own
    dispatch blocks, the uncaptured field shapes of [ap:0ANBWJ] and [ap:PH66AS]
    (carried in their minimal walk-read form), and the U2 decisions after
    [ap:034D3A] (beyond the covered window). [ap:34MFQ0], [ap:ZTD2DB]."""
    program = node("[ap:PROG]", "PROGRAM")
    unit = node("[ap:27CKV3]",
                "Unit U2 · Specification 2a · the return loop: one owner for every wake, "
                "lanes 1 and 2, clock starts, quiet notes, cold wakes", "[ap:PROG]")

    def row(handle, title, gate=None, dispatch=None):
        note = ""
        if gate is not None:
            note += block({"gate_record": gate})
        if dispatch is not None:
            note += block({"dispatch": dispatch})
        return node(handle, title, "[ap:27CKV3]", None, note=note)

    return [
        program, unit,
        row("[ap:19ATVW]", "⚖️ RESULT · U2 stage 0 · Leg 1 · P1 · continues · @5cf6950 (base 2f80b1a0) · contract [ap:YTGG90]"),
        row("[ap:RIUOAI]", "⚖️ RESULT · U2 stage 0 · Leg 2 · P2 · continues · @671d0008 (base 509a27b9) · contract [ap:YTGG90]"),
        row("[ap:Q3OKLJ]", "⚖️ RESULT · U2 stage 0 · Leg 3 · P3 · continues · @23565cce (base 671d0008) · contract [ap:YTGG90]"),
        row("[ap:33Z1DE]", "⚖️ RESULT · U2 stage 0 · Leg 4 · piece-check window · continues · @28fca314 (base 9e8a063e) · contract [ap:YTG"),
        row("[ap:WTC7GG]", "⚖️ CONSOLIDATION · accepted · PREFIX through U2 Leg 4 · covers U2 · rev 2 · SYNTHESIZE",
            {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 2, "status": "accepted",
             "covers": {"scope": "[ap:27CKV3]", "absorbs": [],
                        "rows": ["[ap:19ATVW]", "[ap:RIUOAI]", "[ap:Q3OKLJ]", "[ap:33Z1DE]"]},
             "target": {"ap": "[ap:27CKV3]", "version": "rev 2"},
             "sources": ["[ap:19ATVW]", "[ap:RIUOAI]", "[ap:Q3OKLJ]", "[ap:33Z1DE]"],
             "accepted": {"by": "C", "decision": "[ap:APR0RG]", "cites": "none"}}),
        row("[ap:APR0RG]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:WTC7GG] · running_prefix: on",
            {"artifact": "Decision", "target": {"ap": "[ap:WTC7GG]", "version": "rev 2"}}),
        row("[ap:PI3OM0]", "⚖️ RESULT · U2 stage 0 · Leg 5 · P4 · continues · @d14ffd0e (base 20372f19) · contract [ap:YTGG90]"),
        row("[ap:NS6563]", "⚖️ CONSOLIDATION · accepted · PREFIX through U2 Leg 5 · covers U2 · rev 1 · SYNTHESIZE",
            {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 1, "status": "accepted",
             "covers": {"scope": "[ap:27CKV3]", "absorbs": ["[ap:WTC7GG]"], "rows": ["[ap:PI3OM0]"]},
             "target": {"ap": "[ap:27CKV3]", "version": "PREFIX through Leg 5, rev 1"},
             "sources": ["[ap:WTC7GG]", "[ap:PI3OM0]"],
             "accepted": {"by": "C", "decision": "[ap:0661PH]", "cites": "none"}}),
        row("[ap:0661PH]", "⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:NS6563] · running_prefix: on",
            {"artifact": "Decision", "target": {"ap": "[ap:NS6563]", "version": "rev 1"}}),
        row("[ap:4PWJLG]", "⚖️ RESULT · U2 fix-forward · relay first-input recovery · done · @89445248 (base 0f51634c) · contract [ap:E5HE"),
        row("[ap:SXS6MG]", "⚖️ RESULT · U2 stage 0 · Leg 6 · P4 completion · continues · @8dc4f1b3 (base f2000239) · contract [ap:YTGG90]"),
        row("[ap:0GC9VW]", "⚖️ RESULT · U2 stage 0 · Leg 7 · continues · @18b5d71c (base 8d578617) · contract [ap:YTGG90] · targeted passe"),
        row("[ap:49YDWV]", "⚖️ RESULT · U2 stage 0 · Leg 8 · P4 ownership and recovery correction · continues · @3eca449c (base 0737a4c2) · contract [ap:YTGG90]",
            {"artifact": "Result", "target": "[ap:49YDWV]",
             "target_version": "commit 3eca449cabd79b5ed5c4e10ac6b12bd75ed00656; tree 6d6d80caaeba33e8e5d89ee7223d5c14c6661555"}),
        row("[ap:JP4EBV]", "⚖️ CONSOLIDATION · accepted · PREFIX through U2 Leg 7 · covers U2 · rev 2 · SYNTHESIZE",
            {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 2, "status": "accepted",
             "covers": {"scope": "[ap:27CKV3]", "absorbs": ["[ap:NS6563]"],
                        "rows": ["[ap:4PWJLG]", "[ap:SXS6MG]", "[ap:0GC9VW]"]},
             "target": {"ap": "[ap:27CKV3]", "version": "PREFIX through Leg 7, rev 2"},
             "sources": ["[ap:NS6563]", "[ap:4PWJLG]", "[ap:SXS6MG]", "[ap:0GC9VW]"],
             "accepted": {"by": "C", "decision": "[ap:OU823G]", "cites": "none"}}),
        row("[ap:PH66AS]", "⚖️ DECISION · revise U2 PREFIX to rev 2 · on [ap:JP4EBV] · correct the current C2 success claims before accept",
            {"artifact": "Decision", "target": "[ap:JP4EBV]"}),
        row("[ap:OU823G]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:JP4EBV] · running_prefix: on",
            {"artifact": "Decision", "target": {"ap": "[ap:JP4EBV]", "version": "rev 2"}}),
        row("[ap:9LOMET]", "⚖️ CONSOLIDATION · accepted · PREFIX through U2 Leg 8 · covers U2 · rev 3 · SYNTHESIZE",
            {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 3, "status": "accepted",
             "covers": {"scope": "[ap:27CKV3]", "absorbs": ["[ap:JP4EBV]"], "rows": ["[ap:49YDWV]"]},
             "target": {"ap": "[ap:27CKV3]", "version": "PREFIX through Leg 8, rev 3"},
             "sources": ["[ap:JP4EBV]", "[ap:49YDWV]"],
             "accepted": {"by": "C", "decision": "[ap:3UWHGC]", "cites": "none"}}),
        row("[ap:PF9S5H]", "⚖️ RESULT · U2 stage 0 · Leg 9 · P4 same-correction follow-through · continues · @8b20d966 (base 52ba4755)",
            {"artifact": "Result", "target": "[ap:PF9S5H]",
             "target_version": "8b20d9661535330c5d03184151980ff414c644d9"}),
        row("[ap:ZZJPYO]", "⚖️ DECISION · finish the same P4 correction and revise its current account · on [ap:LDVZXC] and [ap:9LOMET] · conductor L1",
            {"artifact": "Decision", "target": "[ap:49YDWV]",
             "target_version": "3eca449cabd79b5ed5c4e10ac6b12bd75ed00656"},
            {"role": "CONSOLIDATOR", "target": {"ap": "[ap:9LOMET]", "version": "rev 1 DRAFT to rev 2 DRAFT"}}),
        row("[ap:ER24DT]", "⚖️ DECISION · hold starts for the pending-PREFIX diagnostic · on [ap:ZZJPYO] · conductor L1",
            {"artifact": "Decision", "target": "[ap:ZZJPYO]"}),
        row("[ap:KC2WLP]", "⚖️ DECISION · diagnose the pending-PREFIX refusal without changing records · Inbox-054 under [ap:9YT8P2]",
            {"artifact": "Decision", "target": "[ap:ER24DT]"}),
        row("[ap:CI97G5]", "⚖️ DECISION · finish four current-label corrections before account acceptance · on [ap:9LOMET] rev 2 · conductor",
            {"artifact": "Decision", "target": "[ap:9LOMET]", "target_version": "rev 2 DRAFT"},
            {"role": "CONSOLIDATOR", "target": {"ap": "[ap:9LOMET]", "version": "rev 2 DRAFT to rev 3 DRAFT"}}),
        row("[ap:3UWHGC]", "⚖️ DECISION · CONSOLIDATION accepted @rev 3 · on [ap:9LOMET] · running_prefix: on",
            {"artifact": "Decision", "target": "[ap:9LOMET]", "target_version": "rev 3"}),
        row("[ap:593XI7]", "⚖️ DECISION · the selected P4 correction condition is met · on [ap:PF9S5H] · conductor L1",
            {"artifact": "Decision", "target": "[ap:PF9S5H]",
             "target_version": "8b20d9661535330c5d03184151980ff414c644d9"}),
        row("[ap:HTAWA2]", "⚖️ DISPATCHED · RESULT · U2 stage 0 · Leg 10 · P4 observations and scheduled PAGE · contract [ap:YTGG90]"),
        row("[ap:034D3A]", "⚖️ CONSOLIDATION · accepted · PREFIX through U2 Leg 9 and its disposition · covers U2 · rev 1 · SYNTHESIZE",
            {**{"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX", "rev": 1, "status": "accepted",
                "target": {"ap": "[ap:27CKV3]", "version": "PREFIX through Leg 9 and [ap:593XI7], rev 1"},
                "covers": {"scope": "[ap:27CKV3]", "absorbs": ["[ap:9LOMET]"],
                           "rows": ["[ap:PF9S5H]", "[ap:ZZJPYO]", "[ap:ER24DT]", "[ap:KC2WLP]", "[ap:593XI7]"]},
                "sources": ["[ap:9LOMET]", "[ap:PF9S5H]", "[ap:ZZJPYO]", "[ap:ER24DT]", "[ap:KC2WLP]", "[ap:593XI7]"],
                "accepted": {"by": "C", "decision": "[ap:M5PJM7]", "cites": "none"}},
             **({"covers": covers} if covers else {})}),
        row("[ap:M5PJM7]", "⚖️ DECISION · CONSOLIDATION accepted at rev 1 · on [ap:034D3A] · running_prefix: on",
            {"artifact": "Decision", "target": "[ap:034D3A]", "target_version": pin or "rev 1"}),
    ]


def test_mixed_implementation_dispatch_stays_activity():
    """U1-LIN1 (Desk-039 DR-20261203-048): a decision whose gate names
    implementation work stays execution activity even though it also dispatches
    an account revision; the pure account revision and the acceptance keep
    their exemption; real coverage and acceptance errors still fail. The
    fixture is the retained snapshot span (see mixed_lineage_nodes)."""
    B = engine()

    def activity_and_lineage(nodes):
        t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
        unit = t.resolve("[ap:27CKV3]")
        rows = t.rows(unit)
        consolidations = [r for r in rows if t.consolidation(r)]
        activity = [t.ref(r) for r in rows if not t.consolidation(r)
                    and not any(t.lineage(r, c) for c in consolidations)]
        return t, {t.ref(c) for c in consolidations}, set(activity)

    nodes = mixed_lineage_nodes()
    t, consolidations, activity = activity_and_lineage(nodes)
    # The three mixed implementation decisions remain execution activity, and
    # no auxiliary dispatch launders them into the account's review lineage.
    three = {"[ap:ZZJPYO]", "[ap:ER24DT]", "[ap:KC2WLP]"}
    assert three <= activity, sorted(three - activity)
    assert not any(t.lineage(t.resolve(h), t.resolve("[ap:9LOMET]")) for h in three)
    # The pure account revision and the acceptance keep their exemption.
    assert t.lineage(t.resolve("[ap:CI97G5]"), t.resolve("[ap:9LOMET]"))
    assert t.lineage(t.resolve("[ap:3UWHGC]"), t.resolve("[ap:9LOMET]"))
    assert "[ap:CI97G5]" not in activity and "[ap:CI97G5]" not in consolidations
    # A valid accepted frontier through the actual derive_inputs path.
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:27CKV3]"], "nodes": nodes}
    got = B.derive_inputs(tree, {"scope": "[ap:27CKV3]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["diagnostics"] == [] and got["permitted"]
    assert got["frontier"][0]["prefix"] == "[ap:034D3A]"
    covered = set(got["frontier"][0]["covered"])
    assert {"[ap:PF9S5H]", "[ap:ZZJPYO]", "[ap:ER24DT]", "[ap:KC2WLP]", "[ap:593XI7]",
            "[ap:49YDWV]", "[ap:9LOMET]"} <= covered
    assert not covered & {"[ap:CI97G5]", "[ap:3UWHGC]"}
    # [ap:HTAWA2] is the RESULT recipe's canonical in-flight socket
    # (`⚖️ DISPATCHED · RESULT · …`), so it is dispatched work, not a frontier
    # leaf — an in-flight socket is neither a skipped row nor a leaf (C4-1 of
    # [ap:4KJOJA]; WorkOrder [ap:LWFDUA] WO-2; Conductor answer of 2026-12-05,
    # receipt d0da8a93). It still counts as dispatched work for the checks:
    assert [i["ap"] for i in got["frontier"][0]["leaves"]] == ["[ap:034D3A]"]
    assert t.row_in_flight(t.resolve("[ap:HTAWA2]")) and not t.result(t.resolve("[ap:HTAWA2]"))

    # Strict controls: the passes above cannot come from ignoring coverage or
    # acceptance errors. A span that omits a mixed row still skips activity;
    # naming pure review lineage still charges a non-activity row; a wrong
    # acceptance pin still fails.
    pruned = B.derive_inputs({"root": "[ap:PROG]", "nodes": mixed_lineage_nodes(
        covers={"scope": "[ap:27CKV3]", "absorbs": ["[ap:9LOMET]"],
                "rows": ["[ap:PF9S5H]", "[ap:ER24DT]", "[ap:KC2WLP]", "[ap:593XI7]"]})},
        {"scope": "[ap:27CKV3]"}, {})
    assert pruned["history_status"] == "history_invalid"
    assert any("skips an activity row" in d["message"] for d in pruned["diagnostics"])
    laundered = B.derive_inputs({"root": "[ap:PROG]", "nodes": mixed_lineage_nodes(
        covers={"scope": "[ap:27CKV3]", "absorbs": ["[ap:9LOMET]"],
                "rows": ["[ap:PF9S5H]", "[ap:ZZJPYO]", "[ap:ER24DT]", "[ap:KC2WLP]",
                         "[ap:593XI7]", "[ap:CI97G5]"]})},
        {"scope": "[ap:27CKV3]"}, {})
    assert laundered["history_status"] == "history_invalid"
    assert any("names a non-activity row" in d["message"] for d in laundered["diagnostics"])

    t2 = B._Tree({"root": "[ap:PROG]", "nodes": mixed_lineage_nodes()})
    mispinned = [n if n["id"] != "[ap:M5PJM7]" else
                 {**n, "note": block({"gate_record": {"artifact": "Decision",
                                                      "target": "[ap:034D3A]", "target_version": "rev 2"}})}
                 for n in t2.nodes]
    wrong = B.derive_inputs({"root": "[ap:PROG]", "nodes": mispinned}, {"scope": "[ap:27CKV3]"}, {})
    assert wrong["history_status"] == "history_invalid"
    assert any("cites a different rev" in d["message"] for d in wrong["diagnostics"])


# --- WO2-2 as amended: the virtual placement model's anchor cases, exact. ---

def placed_tree(nodes, placements, dock_order=None, earlier=("[ap:DOCK]",)):
    """A normalized tree with earlier-record Docks and hand-recorded placements, in exactly the
    shape oc_archive_cut.recorded_placements returns (each item's placement holds only
    original_parent, after and before)."""
    return {"root": "[ap:PROG]", "nodes": nodes, "earlier_records": list(earlier),
            "placements": placements, "dock_root_order": dock_order or {}}


def item(root, parent, after, before, source="cut", position=0):
    return {"placement": {"original_parent": parent, "after": after, "before": before},
            "source": source, "dock": "[ap:DOCK]", "position": position}


def dock_fixture(*moved):
    """The program root, one live child A, and the earlier-record Dock holding the given roots."""
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "kept live row", "[ap:PROG]"),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]")]
    nodes += [node(handle, f"moved {handle[4:]}", "[ap:DOCK]") for handle in moved]
    return nodes


def placement_cases():
    B = engine()
    # an only child (both anchors null) is placed first, ahead of the live row that followed it
    nodes = dock_fixture("[ap:M]") + []
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", None, None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:M]", "[ap:A]"]
    assert t.unplaced == []
    # a first child (after null) is placed before the live child that followed it
    nodes = dock_fixture("[ap:M]", "[ap:C]")[:-1] + [node("[ap:C]", "younger live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", None, "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:M]", "[ap:A]", "[ap:C]"]
    # after gone and before standing: placed immediately before before
    nodes = dock_fixture("[ap:M]", "[ap:C]")[:-1] + [node("[ap:C]", "live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:B]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M]", "[ap:C]"]
    # after gone and before null: unplaced, anchors unresolved — a last position is not stable
    nodes = dock_fixture("[ap:M]")
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:B]", None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["anchors unresolved"]
    assert "[ap:M]" not in [n["id"] for n in t.children["[ap:PROG]"]]
    assert t.vparent["[ap:M]"] == "[ap:DOCK]"  # it stays physically under its Dock
    # after displaced under another parent counts as gone
    nodes = dock_fixture("[ap:M]", "[ap:C]")[:-1] + [node("[ap:C]", "live row", "[ap:PROG]"),
                                                     node("[ap:Q]", "other dock", "[ap:OUT]"),
                                                     node("[ap:B]", "displaced row", "[ap:Q]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:B]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M]", "[ap:C]"]
    # both anchors standing in inverted order: unplaced, anchors contradict the current order
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:C]", "reordered live row", "[ap:PROG]"),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"), node("[ap:A]", "kept live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:A]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["anchors contradict the current order"]
    # a live row created between the anchors is a gap, not a contradiction: placed after after
    nodes = dock_fixture("[ap:M]") + [node("[ap:X]", "created later", "[ap:PROG]"),
                                      node("[ap:C]", "live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:A]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M]", "[ap:X]", "[ap:C]"]


def test_anchor_cases_place_or_refuse_exactly():
    placement_cases()


def test_fixpoint_shared_anchors_and_the_three_worked_cases():
    B = engine()
    # a same-cut chain whose receipt lists M2 (after M1) before M1 (after A): both are placed
    nodes = dock_fixture("[ap:M1]", "[ap:M2]")
    tree = placed_tree(nodes, {"[ap:M1]": [item("[ap:M1]", "[ap:PROG]", "[ap:A]", None)],
                               "[ap:M2]": [item("[ap:M2]", "[ap:PROG]", "[ap:M1]", None)]},
                       {"[ap:DOCK]": ["[ap:M2]", "[ap:M1]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M1]", "[ap:M2]"]
    # worked case 1: original [A, B, C, D]; cut 1 moves B (after A); cut 2 moves C (after A)
    nodes = dock_fixture("[ap:B]", "[ap:C]")[:-2] + [node("[ap:B]", "moved B", "[ap:DOCK]"),
                                                     node("[ap:C]", "moved C", "[ap:DOCK]"),
                                                     node("[ap:D]", "live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:B]": [item("[ap:B]", "[ap:PROG]", "[ap:A]", "[ap:C]")],
                               "[ap:C]": [item("[ap:C]", "[ap:PROG]", "[ap:A]", "[ap:D]")]},
                       {"[ap:DOCK]": ["[ap:B]", "[ap:C]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:B]", "[ap:C]", "[ap:D]"]
    # worked case 2: original [A, M1, M2, C]; cut 1 moves M1 (after A) and M2 (after M1); cut 2 moves C
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "kept live row", "[ap:PROG]"),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M1]", "moved M1", "[ap:DOCK]"), node("[ap:M2]", "moved M2", "[ap:DOCK]"),
             node("[ap:C]", "moved C", "[ap:DOCK]")]
    tree = placed_tree(nodes, {"[ap:M1]": [item("[ap:M1]", "[ap:PROG]", "[ap:A]", "[ap:M2]")],
                               "[ap:M2]": [item("[ap:M2]", "[ap:PROG]", "[ap:M1]", "[ap:C]")],
                               "[ap:C]": [item("[ap:C]", "[ap:PROG]", "[ap:A]", None)]},
                       {"[ap:DOCK]": ["[ap:M1]", "[ap:M2]", "[ap:C]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M1]", "[ap:M2]", "[ap:C]"]
    # worked case 3: original [B, C, D]; cut 1 moves B (after null); cut 2 moves C (after null)
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:D]", "live row", "[ap:PROG]"),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:B]", "moved B", "[ap:DOCK]"), node("[ap:C]", "moved C", "[ap:DOCK]")]
    tree = placed_tree(nodes, {"[ap:B]": [item("[ap:B]", "[ap:PROG]", None, "[ap:C]")],
                               "[ap:C]": [item("[ap:C]", "[ap:PROG]", None, "[ap:D]")]},
                       {"[ap:DOCK]": ["[ap:B]", "[ap:C]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:B]", "[ap:C]", "[ap:D]"]
    # three cuts sharing one anchor: original [A, B, C, D]; B, C and D move in turn, each after A
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:A]", "kept live row", "[ap:PROG]"),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:B]", "moved B", "[ap:DOCK]"), node("[ap:C]", "moved C", "[ap:DOCK]"),
             node("[ap:D]", "moved D", "[ap:DOCK]")]
    tree = placed_tree(nodes, {"[ap:B]": [item("[ap:B]", "[ap:PROG]", "[ap:A]", "[ap:C]")],
                               "[ap:C]": [item("[ap:C]", "[ap:PROG]", "[ap:A]", "[ap:D]")],
                               "[ap:D]": [item("[ap:D]", "[ap:PROG]", "[ap:A]", None)]},
                       {"[ap:DOCK]": ["[ap:B]", "[ap:C]", "[ap:D]"]})
    t = B._Tree(tree)
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:B]", "[ap:C]", "[ap:D]"]
    # two roots whose anchors name each other: both unplaced, anchor cycle, and the build returns
    nodes = dock_fixture("[ap:M1]", "[ap:M2]")
    tree = placed_tree(nodes, {"[ap:M1]": [item("[ap:M1]", "[ap:PROG]", "[ap:M2]", None)],
                               "[ap:M2]": [item("[ap:M2]", "[ap:PROG]", "[ap:M1]", None)]},
                       {"[ap:DOCK]": ["[ap:M1]", "[ap:M2]"]})
    t = B._Tree(tree)
    assert sorted(entry["why"] for entry in t.unplaced) == ["anchor cycle", "anchor cycle"]


def test_virtual_parent_cycles_and_bad_evidence():
    B = engine()
    from oc_archive_cut import EARLIER_WORKING
    # a moved root whose original_parent lies inside its own subtree
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved root", "[ap:DOCK]"), node("[ap:K]", "its child", "[ap:M]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:K]", None, None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    with pytest.raises(B.BookkeepingError) as raised:
        B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert raised.value.code == "history_unreadable" and "virtual-parent cycle" in str(raised.value)
    # two moved roots each recorded under a node in the other's subtree
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M1]", "moved one", "[ap:DOCK]"), node("[ap:K1]", "child of M1", "[ap:M1]"),
             node("[ap:M2]", "moved two", "[ap:DOCK]"), node("[ap:K2]", "child of M2", "[ap:M2]")]
    tree = placed_tree(nodes, {"[ap:M1]": [item("[ap:M1]", "[ap:K2]", None, None)],
                               "[ap:M2]": [item("[ap:M2]", "[ap:K1]", None, None)]},
                       {"[ap:DOCK]": ["[ap:M1]", "[ap:M2]"]})
    t = B._Tree(tree)
    assert any(entry["why"] == "virtual-parent cycle" for entry in t.unplaced)
    with pytest.raises(B.BookkeepingError) as raised:
        B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert raised.value.code == "history_unreadable" and "virtual-parent cycle" in str(raised.value)
    # a recorded original_parent that is a Dock row
    nodes = dock_fixture("[ap:M]")
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:DOCK]", None, None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["original parent is an archive container"]
    # a recorded original_parent that is the lane row
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:LANE]", EARLIER_WORKING, "[ap:DOCK]"),
             node("[ap:M]", "moved through the lane", "[ap:LANE]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:LANE]", None, None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["original parent is an archive container"]
    # a malformed item beside a well-formed one: the root is not placed
    nodes = dock_fixture("[ap:M]") + [node("[ap:C]", "live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:A]", "[ap:C]"),
                                          {"placement": {"original_parent": "[ap:PROG]", "after": "[ap:A]"},
                                           "source": "placement", "dock": "[ap:DOCK]", "position": 1}]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["malformed placement evidence (placement)"]
    assert "[ap:M]" not in [n["id"] for n in t.children["[ap:PROG]"]]


# --- Inherited YAML reader case (Desk-099, [ap:JNHGQI]): the real archived records. ---

# U16_FINAL_N162W2 — ported from the real archived record [ap:N162W2] (node 5a23c84a-5557-4859-b7fe-cfd231629542) (note SHA-256 7976c5f7057d99860e1938ff014a20ffab39d0bac334fc5728a6b01aad369e40;
# inventory SHA-256 8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20). Carried lines (1-based, byte-exact): 1-10 (block 1, the real dispatch: opener and role..target), a closing fence, a blank line, 93-104 (block 2 whole: the bare gate metadata with both fences), a blank line, then 271, 276, 278, 284, 288, 294, 296, 314 (block 3's opener, the pointer scalar line 276, the structural keys 278/284/294 that hold the malformed lines in their real parse context, the two \\' lines 288 and 296, the close)..
# Reductions: block 1 is cut after line 10 and re-closed; block 3 is reduced to eight lines; the earlier-record Dock and the placement model are omitted; every other real child of the root, of U16, of U17 and of both Implementation docks is omitted; all other notes are empty. This constant is the real record class: a consolidation's account-metadata block whose dispatch: is a quoted scalar pointing at the preserved dispatch (block 1), beside malformed \\' scalars that YAML rejects.
U16_FINAL_N162W2 = "\n".join([
    '```yaml',
    'dispatch:',
    '  role: CONSOLIDATOR',
    '  agent: glm53sub-max   # cast consolidator row; declared fallback sol61-max (on a quota 429 the Conductor restarts this socket on it)',
    '  model: zai-coding-plan/glm-5.3',
    '  variant: max',
    "  role_manual: '[ap:4IW562]'",
    "  recipe: '[ap:VL689Q]'",
    '  mode: CONSOLIDATE',
    "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}",
    '```',
    '',
    '```yaml',
    'form: SYNTHESIZE',
    'kind: FINAL',
    "covers: {scope: '[ap:O8EJRD] U16 · Server mark operations and full receipts (contract [ap:M5WR7Q] rev 2)', absorbs: [], rows: ['[ap:Z28XL5] Leg 1 RESULT', '[ap:X50WXM] Audit 1 dock', '[ap:LEX8CI] DECISION open Chain 1', '16f11dbe Chain 1 dock (FINAL SELECT [ap:UDNUTG])', '[ap:N7DV03] Audit 2 dock', '[ap:404O72] DECISION open Chain 2', '9b93e1bb Chain 2 dock (FINAL SELECT [ap:9NF853])', '[ap:2DPEXB] Audit 3 dock', '[ap:BSVG5C] DECISION unit CERTIFIED']}",
    'rev: 2',
    'status: accepted',
    "accepted: {by: C, decision: '[ap:N0P4U0]', cites: '[ap:DXCHLN]'}   # Conductor -185, 2026-11-17",
    "factual_pin: '06240263 (main after the U16 merge, pushed; tree 89e7cd04 — pane and U16-script bytes identical to the certified 9a6c31ba / tree 034dcbb8, verified read-only by this consolidator: ancestor check + empty diff over transcription-pane and the four U16 script files)'",
    "exit_evidence: '[ap:BSVG5C] ⚖️ DECISION · U16 CERTIFIED @9a6c31ba on Audit 3 GO [ap:CN9T7K]'",
    "register: '[ap:0NJ0BI]'",
    'sources_count: 17',
    '```',
    '',
    '```yaml',
    "dispatch: 'the dispatch: block, the consolidation_assignment: block and the conductor prose at the top of this note, untouched and verbatim'",
    'resolved_dispatch:',
    '  worker_clauses_read:',
    '    - {handle: \'[ap:XY27PH]\', title: \'🚧 NOTHING "FOR DAN\\\'S OWN GOOD" (GPT)\', rev: 3, read: full}',
    '  inputs_read:',
    "    - {handle: '[ap:2END53]', title: '✅ Authorization · Dan\\'s go', read: full}",
    '```',
]) + "\n"

# U16_ACCEPT_N0P4U0 — ported from the real archived record [ap:N0P4U0] (node be03b9f7-672e-48d5-b54d-42504e2066ba) (note SHA-256 aa7fdfb9cec069f122bd0d9d9a3d71153abe3671c8bf656c0b9040825cb68cbb;
# inventory SHA-256 8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20). Carried lines (1-based, byte-exact): 3-6 (the fence opener, gate_record:, artifact: Decision, the on: line), plus a closing fence..
# Reductions: the rest of the gate record and the whole note body are omitted. Add no gate_record anywhere else: the real [ap:N162W2] has none, and a readable gate would make it a consolidation, so the row loop and validate_consolidation would skip it before lineage is ever asked. The on: line is ported as it is; lineage(N162W2, N0P4U0) returns at N162W2's role check and never reads it.
U16_ACCEPT_N0P4U0 = "\n".join([
    '```yaml',
    'gate_record:',
    '  artifact: Decision',
    "  on: '[ap:N162W2] U16 unit FINAL, SYNTHESIZE, rev 2 (glm53sub-max; rev 2 applied A1-A5 and A6 of [ap:EM9URX] per adjudicating DECISION [ap:FUCU3Q], A6(c) as modified there; register 0NJ0BI, human FAR16Y)'",
    '```',
]) + "\n"

# U17_FINAL_2KS75K — ported from the real archived record [ap:2KS75K] (node d41b43ac-761a-4b3b-a204-00b38c90f10e) (note SHA-256 c79fdbcff3b570437b168ac6206411637f1c6009a2a6f2825e54810863c339b1;
# inventory SHA-256 8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20). Carried lines (1-based, byte-exact): 1-10 (block 1, the real dispatch: opener and role..target), a closing fence, a blank line, then 400, 406 and 410 (block opener, the pointer scalar line 406, the close)..
# Reductions: block 1 is cut after line 10 and re-closed; the rest of the account-metadata block and the note body are omitted. The same record class, well formed: line 406 is a parseable quoted scalar, so the base reader's failure here is 'There must be only one dispatch block.' (two records), not malformed YAML.
U17_FINAL_2KS75K = "\n".join([
    '```yaml',
    'dispatch:',
    '  role: CONSOLIDATOR',
    '  agent: sol62-max',
    '  model: openai/gpt-6.2-sol',
    '  variant: max',
    "  role_manual: '[ap:4IW562]'",
    "  recipe: '[ap:VL689Q]'",
    '  mode: CONSOLIDATE',
    "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}",
    '```',
    '',
    '```yaml',
    "dispatch: 'The original dispatch, consolidation assignment and instruction prose remain verbatim at the top of this socket.'",
    '```',
]) + "\n"

# MALFORMED_DISPATCH_CONTROL — ported from the real archived record constructed only from real lines of [ap:N162W2] (node 5a23c84a-5557-4859-b7fe-cfd231629542) (note SHA-256 7976c5f7057d99860e1938ff014a20ffab39d0bac334fc5728a6b01aad369e40;
# inventory SHA-256 8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20). Carried lines (1-based, byte-exact): 1-10 (the real dispatch mapping), 284 (  worker_clauses_read:) and 288 (the real malformed single-quoted scalar), then a closing fence..
# This is a constructed control made only of real lines, not a record: one fenced block whose column-0 dispatch: opens a real mapping that holds the real malformed scalar, so the skip rule must never exclude it and the strict loader must still raise.
MALFORMED_DISPATCH_CONTROL = "\n".join([
    '```yaml',
    'dispatch:',
    '  role: CONSOLIDATOR',
    '  agent: glm53sub-max   # cast consolidator row; declared fallback sol61-max (on a quota 429 the Conductor restarts this socket on it)',
    '  model: zai-coding-plan/glm-5.3',
    '  variant: max',
    "  role_manual: '[ap:4IW562]'",
    "  recipe: '[ap:VL689Q]'",
    '  mode: CONSOLIDATE',
    "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}",
    '  worker_clauses_read:',
    '    - {handle: \'[ap:XY27PH]\', title: \'🚧 NOTHING "FOR DAN\\\'S OWN GOOD" (GPT)\', rev: 3, read: full}',
    '```',
]) + "\n"
def u16_real_nodes():
    """The real U16/U17 arrangement at its journal-proved pre-cut parent, ported for the inherited
    YAML reader case ([ap:JNHGQI]). Every node and title is a captured record from the read-only
    inventory /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/cost-plan-031/
    legacy-journal-proof/inventory.json (SHA-256 8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20), via titles.json beside the
    extracted notes in cost-plan-032/yaml-reader/; titles are verbatim, including the archive's
    leading 📦. No gate, title or note content is made up. U16 [ap:O8EJRD] and U17 [ap:PWI0GY] sit
    under the program root [ap:6MU3WV], U16 first: both were moved at cut -301 from the root
    (2e98e700…), U16 first, move order equal to sibling order, zero inversions (Desk-099
    [ap:PWO9TY]; witnesses 11 and 21 in [ap:MGQ04A]'s extraction.json). The earlier-record Dock and
    the placement model are omitted; every other real child of the root, of U16, of U17 and of both
    Implementation docks is omitted; all notes are empty except the two named."""
    return [
        node("[ap:6MU3WV]", '🔬 PROGRAM · Conversation view: a deep audit and respecification, desktop and phone, UI to server (HALT before implementers)', None),
        node("[ap:O8EJRD]", '📦 📁 Unit U16 · Server mark operations and full receipts · started early (R2)', "[ap:6MU3WV]"),
        node("d77c86ea", '📦 📁 Implementation · U16', "[ap:O8EJRD]"),
        node("[ap:Z28XL5]", '📦 ⚖️ RESULT · U16 · Server mark receipts · Leg 1 · done · @13a9ad2b (base e698cc9) · quick-glm53sub-max · contract [ap:M5WR7Q] · targeted all green (7 pytest files · 2 browser suites · 1 node control)', "d77c86ea"),
        node("[ap:BSVG5C]", "📦 ⚖️ DECISION · U16 CERTIFIED @9a6c31ba (U16 6d1113f3 merged onto main 4fbd4517) · on [ap:CN9T7K] · conductor 184 L1 · late split GO carried across a disjoint main delta; full event green but main's five known reds · → unit FINAL (SYNTHESIZE)", "d77c86ea"),
        node("[ap:N162W2]", '📦 ⚖️ CONSOLIDATION · accepted · FINAL · covers U16 · rev 2 · SYNTHESIZE', "[ap:O8EJRD]",
             note=U16_FINAL_N162W2),
        node("[ap:N0P4U0]", '📦 ⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:N162W2] · cites [ap:DXCHLN] · conductor 185 · U16 FINAL faithful after the five sourced corrections and the wording rider; U16 closed', "[ap:O8EJRD]",
             note=U16_ACCEPT_N0P4U0),
        node("[ap:PWI0GY]", '📦 📁 Unit U17 · One ordered marks client · Phase 2', "[ap:6MU3WV]"),
        node("[ap:VADZJE]", '📦 📁 Implementation · U17', "[ap:PWI0GY]"),
        node("[ap:J9JXN6]", '📦 ⚖️ RESULT · U17 · Ordered marks client · stage 0 · Leg 1 · done · @e062d749 (base bed9288e) · contract [ap:OMIV6M] · targeted pass (CV-153 only, pre-existing)', "[ap:VADZJE]"),
    ]


def test_derive_on_the_real_archived_u16_record():
    """The real U16 arrangement (u16_real_nodes above) through derive_inputs. At the Chain 3
    base the reader saw no U16 FINAL at all — N162W2's accepted record is a bare fenced
    mapping carrying kind and covers, not a gate_record — so the certification read as an
    owed handoff and U17 read as an advance past it ("Execution advanced past the owed
    handoff of [ap:O8EJRD]"). Corrected (WO-3/A2): the FINAL is read in the forms its
    writer left (kind FINAL, rev 2, status accepted, its acceptance DECISION [ap:N0P4U0]
    named in accepted.decision), so no owed-handoff misread remains; the residual the
    corrected walk reports is the reduction's own — its covers name real rows the ported
    fixture omits, and those handles resolve to 0 nodes, leaving the span not fully
    covered on this fixture."""
    B = engine()
    tree = {"root": "[ap:6MU3WV]", "scope_path": ["[ap:6MU3WV]"], "nodes": u16_real_nodes()}
    t = B._Tree(tree)
    record = t.consolidation(t.resolve("[ap:N162W2]"))
    assert record.get("kind") == "FINAL" and record.get("rev") == 2
    assert record.get("status") == "accepted"
    assert (record.get("accepted") or {}).get("decision") == "[ap:N0P4U0]"
    got = B.derive_inputs(tree, assignment(scope="[ap:6MU3WV]"), {"standing_inputs": []})
    assert got["history_status"] == "history_invalid", got["diagnostics"]
    messages = [d["message"] for d in got["diagnostics"]]
    assert not any("owed handoff" in message for message in messages)
    assert any("resolves to 0 nodes" in message for message in messages)


def test_lineage_reads_the_real_dispatch_of_the_archived_finals():
    """The direct reads, in this order: first each lineage call — at the base the first raises the
    inherited 'Malformed YAML' failure and the twin raises 'There must be only one dispatch block.' —
    then the new dispatch read, so an AttributeError or TypeError could never stand as a red. The
    2KS75K twin goes through _Tree.lineage too: main's walk never reaches its error, and must not
    after the rule either."""
    B = engine()
    tree = {"root": "[ap:6MU3WV]", "nodes": u16_real_nodes()}
    t = B._Tree(tree)
    assert t.lineage(t.resolve("[ap:N162W2]"), t.resolve("[ap:N0P4U0]")) is False
    real = t.dispatch(t.resolve("[ap:N162W2]"))
    assert real.get("role") == "CONSOLIDATOR" and real.get("agent") == "glm53sub-max"
    twin = {"root": "[ap:6MU3WV]", "nodes": [
        node("[ap:6MU3WV]", '🔬 PROGRAM · Conversation view: a deep audit and respecification, desktop and phone, UI to server (HALT before implementers)', None),
        node("[ap:PWI0GY]", '📦 📁 Unit U17 · One ordered marks client · Phase 2', "[ap:6MU3WV]"),
        node("[ap:2KS75K]", '📦 ⚖️ CONSOLIDATION · accepted · FINAL · covers U17 · rev 1 · SYNTHESIZE', "[ap:PWI0GY]", note=U17_FINAL_2KS75K),
        node("[ap:3GSGA1]", '📦 ⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:2KS75K] · cites [ap:EGLEU0] · conductor 205 · U17 FINAL faithful; U17 closed', "[ap:PWI0GY]"),
    ]}
    t2 = B._Tree(twin)
    assert t2.lineage(t2.resolve("[ap:2KS75K]"), t2.resolve("[ap:3GSGA1]")) is False
    other = t2.dispatch(t2.resolve("[ap:2KS75K]"))
    assert other.get("role") == "CONSOLIDATOR" and other.get("agent") == "sol62-max"


def test_a_malformed_real_dispatch_mapping_still_raises():
    """Control (passes at the base and after the rule): the constructed control block opens a real
    column-0 dispatch: mapping holding the real malformed scalar, so the skip rule never excludes it
    and the strict loader raises exactly as today. (Chain 3 r1 adjusted the path, not the guarantee:
    at the base the walk reached this read through the acceptance DECISION's title-based
    consolidation miscount — WO-3's typed-first rule reads that DECISION's own artifact: Decision,
    so it is no longer a consolidation and the walk never enters lineage on the replaced node. The
    same fixture bytes now assert the guarantee on the dispatch read itself.)"""
    B = engine()
    nodes = u16_real_nodes()
    for row in nodes:
        if row["id"] == "[ap:N162W2]":
            row["note"] = MALFORMED_DISPATCH_CONTROL
    tree = {"root": "[ap:6MU3WV]", "nodes": nodes}
    t = B._Tree(tree)
    with pytest.raises(B.BookkeepingError) as error:
        t.dispatch(t.resolve("[ap:N162W2]"))
    assert error.value.code == "malformed_input"
    assert error.value.args[0].startswith("Malformed YAML: while parsing a flow mapping")


def test_two_well_formed_dispatch_blocks_still_fail():
    """Control (passes at the base and after the rule), the U25 shape: two well-formed dispatch:
    mappings on one note are a genuine ambiguity; neither block opens a quoted scalar, so the rule
    skips nothing and the one-record check still fails."""
    B = engine()
    note = ("```yaml\ndispatch:\n  role: CONSOLIDATOR\n```\n\n"
            "```yaml\ndispatch:\n  role: SPEC_AUTHOR\n```\n")
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:C1]", "⚖️ CONSOLIDATION · accepted · PREFIX · rev 2 · SYNTHESIZE", "[ap:UNIT]", note=note),
             node("[ap:C2]", "⚖️ CONSOLIDATION · accepted · FINAL · rev 2 · SYNTHESIZE", "[ap:UNIT]")]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    with pytest.raises(B.BookkeepingError) as error:
        t.lineage(t.resolve("[ap:C1]"), t.resolve("[ap:C2]"))
    assert "only one dispatch block" in error.value.args[0]


def test_yaml_on_the_account_metadata_block_still_raises():
    """Control (passes at the base and after the rule): the strict loader on block 3's carried body
    (the lines between U16_FINAL_N162W2's block-3 opener and its closing fence) still raises the
    malformed-input failure exactly as today."""
    B = engine()
    lines = U16_FINAL_N162W2.splitlines()
    body = "\n".join(lines[26:32])
    with pytest.raises(B.BookkeepingError) as error:
        B._yaml(body)
    assert error.value.code == "malformed_input"
    assert error.value.args[0].startswith("Malformed YAML")


# --- U1 maintenance: a retained archive root used as a placement anchor ([ap:XSJLZE]). ---

# Reduced real fixtures, ported byte for byte from the diagnosis folder
# /mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/cost-plan-033/
# retained-anchor-diagnosis/:
#   fixture-first.json   1278be7ae96d55fe51ad1d62967fa4f7a5cca4e1da5af99a5807cacb0ea0ac21
#   fixture-second.json  4e0f683b028915d5a110b47658a6a9b467ca73888194c800f950298ab74f4e4d
# Both reduce the same 3979-node physical capture
# (8e6f370c3ddc73012f17e248788174e000119b722dafcaeea8cdab913a0cee20) by keeping only the
# named rows in their original relative order — descendants and unrelated nodes omitted,
# every retained row unchanged — and copy the real placements and both order keys unchanged.
RETAINED_FIXTURE_DIR = Path(__file__).with_name("fixtures") / "retained_archive_anchors"


def retained_fixture(name):
    """One reduced real fixture, loaded byte for byte from the ported copy."""
    return json.loads((RETAINED_FIXTURE_DIR / name).read_text(encoding="utf-8"))


def test_retained_archive_anchor_first_real_gap_places_the_chain():
    """U23's witnessed gap (after Rows, before NOCN4K) puts it back among the live siblings, so
    the recorded IXQ4MK → TKLK9M placements stand instead of contradicting the display tail."""
    B = engine()
    tree = retained_fixture("fixture-first.json")["tree"]
    kept = copy.deepcopy(tree)
    t = B._Tree(tree)
    assert t.unplaced == [], t.unplaced
    assert [n["id"] for n in t.children[tree["root"]]] == [
        "5310d92a-4fbd-4fd2-ae23-3d081ec6af0d",   # Rows
        "ec63099d-27c5-46c4-bec5-2333888549ba",   # U23, the retained archive anchor
        "0202033b-c739-4db2-bf58-782d33c79b75",   # IXQ4MK
        "f3e5bad3-817e-46c2-8eb1-d1f040754206",   # TKLK9M
        "a7c9e21f-d208-4139-9ef8-6ed77ac23564",   # NOCN4K
    ]
    assert tree == kept  # building never mutates the caller's tree


def test_retained_archive_anchor_second_real_gap_places_the_chain():
    """U31's witnessed gap (after NOCN4K, before MXYW2B) lets the recorded six-root chain stand
    instead of contradicting the display tail at FXLBKN."""
    B = engine()
    tree = retained_fixture("fixture-second.json")["tree"]
    kept = copy.deepcopy(tree)
    t = B._Tree(tree)
    assert t.unplaced == [], t.unplaced
    assert [n["id"] for n in t.children[tree["root"]]] == [
        "a7c9e21f-d208-4139-9ef8-6ed77ac23564",   # NOCN4K
        "9bf1e7e6-e425-41d6-a970-cf90f980cef4",   # U31, the retained archive anchor
        "5f772310-8671-4852-ba99-0ec7007348b3",   # VI4YMQ
        "219a0697-fce5-48b8-9adc-61dc8d355be6",   # B254CX
        "ffb98c03-4f35-4a14-978d-861067b1dfad",   # XYTNQ9
        "9d4ec4ef-2b18-4574-9fa9-c90e0534483d",   # G5UMZP
        "166b5ad7-b49b-4add-8858-514d5320eece",   # O3OTYC
        "01d0ec4c-3a3d-42eb-840a-3f70948c1991",   # FXLBKN
        "69f74b36-61be-41b5-81fe-4c0e22e58081",   # MXYW2B
    ]
    assert tree == kept  # building never mutates the caller's tree


def test_retained_archive_anchor_without_evidence_keeps_todays_refusal():
    """Control (passes at the base and after): the same fixture without its
    retained_anchor_order key keeps today's outcome — without evidence, the served display
    tail stays the anchor order and TKLK9M still contradicts it."""
    B = engine()
    tree = retained_fixture("fixture-first.json")["tree"]
    del tree["retained_anchor_order"]
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["anchors contradict the current order"]
    assert t.unplaced[0]["root"] == "f3e5bad3-817e-46c2-8eb1-d1f040754206"


def retained_witness(parent, priority, siblings=None, position=0):
    """One witness in exactly the inventory's shape; the null snapshot fields are the forward
    case's priority-only witness, the listed siblings the snapshot-backed one."""
    return {"original_parent": parent, "priority": priority, "siblings": siblings,
            "snapshot": None, "snapshot_sha256": None, "snapshot_timestamp": None,
            "dock": "[ap:DOCK]", "position": position, "archive_file": "archive.json",
            "archive_sha256": "0" * 64, "archive_exported_at": None}


def retained_sibling(handle, priority):
    return {"id": handle, "priority": priority}


def retained_archive_root(handle, parent, priority):
    """An archived subtree root as the scry serves it: the marker, never the 📦 title, says so."""
    return node(handle, f"📦 📁 Unit {handle[4:]}", parent, priority=priority,
                _nexus_archive={"archive_root": handle, "archive_file": "archive.json",
                                "exported_at": "2026-12-03T02:28:53Z", "archive_name": "Unit",
                                "state": "active"})


def test_retained_archive_anchor_unavailable_evidence_refuses_the_dependent_root():
    """An unavailable reason marks the anchor invalid before any other anchor test: the dependent
    moved root is refused with the named reason even though its other anchor stands."""
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R]", "[ap:PROG]", 999)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200, [retained_sibling("[ap:A]", 100),
                                                           retained_sibling("[ap:R]", 200),
                                                           retained_sibling("[ap:C]", 300)])],
        "unavailable": ["the archive export named by the marker could not be read: gone"]}}
    kept = copy.deepcopy(tree)
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R] unusable: the archive export named by the marker could not be read: gone"]
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:C]", "[ap:R]"]
    assert tree == kept


def test_retained_archive_anchor_unwitnessed_live_sibling_refuses():
    """A live sibling between the witnesses that the snapshot does not list and whose priority is
    missing leaves no usable witness: the anchor never stands at the display tail."""
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:X]", "live row without a priority", "[ap:PROG]"),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R]", "[ap:PROG]", 200)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200, [retained_sibling("[ap:A]", 100),
                                                           retained_sibling("[ap:R]", 200),
                                                           retained_sibling("[ap:C]", 300)])],
        "unavailable": []}}
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R] unusable: no usable retained-anchor witness"]


def test_retained_archive_anchor_unwitnessed_archive_root_in_the_gap_is_ambiguous():
    """An unselected archive root sitting unwitnessed between the witnessed bounds refuses the
    selected root rather than choosing a side."""
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             retained_archive_root("[ap:U]", "[ap:PROG]", 66503),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R]", "[ap:PROG]", 66501)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200, [retained_sibling("[ap:A]", 100),
                                                           retained_sibling("[ap:R]", 200),
                                                           retained_sibling("[ap:C]", 300)])],
        "unavailable": []}}
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R] unusable: ambiguous gap: the unselected root [ap:U] "
        "inside it is not ordered against the selected roots by their witnesses"]


def test_retained_archive_anchor_contradictory_witnesses_refuse():
    """A snapshot leg and a priority leg that disagree about the same live sibling drive the
    bounds past each other: lo > hi refuses."""
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "reordered live row", "[ap:PROG]", priority=300),
             node("[ap:C]", "reordered live row", "[ap:PROG]", priority=100),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R]", "[ap:PROG]", 200)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200, [retained_sibling("[ap:A]", 100),
                                                           retained_sibling("[ap:R]", 200),
                                                           retained_sibling("[ap:C]", 300)])],
        "unavailable": []}}
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R] unusable: witnessed bounds contradict the current sibling order"]


def test_retained_archive_anchor_shared_gap_ordered_and_conflicting():
    """Two selected roots in one gap are placed in the one order their witnesses give; witnesses
    that contradict each other leave both unusable."""
    B = engine()
    order_siblings = [retained_sibling("[ap:A]", 100), retained_sibling("[ap:R1]", 200),
                      retained_sibling("[ap:R2]", 300), retained_sibling("[ap:D]", 400)]
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:D]", "live row", "[ap:PROG]", priority=400),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R1]", "[ap:PROG]", 66501),
             retained_archive_root("[ap:R2]", "[ap:PROG]", 66502)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R2]", "[ap:D]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {
        "[ap:R1]": {"witnesses": [retained_witness("[ap:PROG]", 200, order_siblings)], "unavailable": []},
        "[ap:R2]": {"witnesses": [retained_witness("[ap:PROG]", 300, order_siblings)], "unavailable": []}}
    kept = copy.deepcopy(tree)
    t = B._Tree(tree)
    assert t.unplaced == []
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:R1]", "[ap:R2]", "[ap:M]", "[ap:D]"]
    assert tree == kept
    # the same gap with witnesses that disagree about the two roots: both are unusable
    tree["retained_anchor_order"]["[ap:R2]"] = {
        "witnesses": [retained_witness("[ap:PROG]", 300, [retained_sibling("[ap:A]", 100),
                                                          retained_sibling("[ap:R2]", 300),
                                                          retained_sibling("[ap:R1]", 200),
                                                          retained_sibling("[ap:D]", 400)])],
        "unavailable": []}
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R2] unusable: conflicting retained-anchor witness order"]


def test_retained_archive_anchor_absent_or_empty_key_keeps_todays_outcome():
    """A live-served anchor (never in the mapping), an archive root no placement names, and an
    empty or absent key keep today's outcome exactly."""
    B = engine()
    # a live-served anchor with an empty key places as the existing case does
    nodes = dock_fixture("[ap:M]") + [node("[ap:C]", "live row", "[ap:PROG]")]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:A]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {}
    t = B._Tree(tree)
    assert t.unplaced == []
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M]", "[ap:C]"]
    # without the key at all, an after-gone anchor stays unresolved exactly as today
    tree = placed_tree(dock_fixture("[ap:M]"), {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:B]", None)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == ["anchors unresolved"]
    assert t.vparent["[ap:M]"] == "[ap:DOCK]"
    # a retained archive root that nothing anchors on is simply not in the mapping: untouched
    nodes = dock_fixture("[ap:M]") + [node("[ap:C]", "live row", "[ap:PROG]"),
                                      retained_archive_root("[ap:U]", "[ap:PROG]", 66503)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:A]", "[ap:C]")]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    t = B._Tree(tree)
    assert t.unplaced == []
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:M]", "[ap:C]", "[ap:U]"]


def test_retained_archive_anchor_forward_cut_placement_places_by_priority():
    """The forward case: a cut receipt's anchor on an archive root places from its retained
    priority against the live siblings' priorities alone; an equal priority refuses."""
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:A]", "live row", "[ap:PROG]", priority=100),
             node("[ap:C]", "live row", "[ap:PROG]", priority=300),
             node("[ap:DOCK]", "Cost plan · earlier record", "[ap:OUT]"),
             node("[ap:M]", "moved M", "[ap:DOCK]"),
             retained_archive_root("[ap:R]", "[ap:PROG]", 200)]
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]",
                                               source="cut", position=3)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200)], "unavailable": []}}
    t = B._Tree(tree)
    assert t.unplaced == []
    assert [n["id"] for n in t.children["[ap:PROG]"]] == ["[ap:A]", "[ap:R]", "[ap:M]", "[ap:C]"]
    # a live sibling whose priority equals the retained one makes the witness unusable
    nodes[2] = node("[ap:C]", "live row", "[ap:PROG]", priority=200)
    tree = placed_tree(nodes, {"[ap:M]": [item("[ap:M]", "[ap:PROG]", "[ap:R]", "[ap:C]",
                                               source="cut", position=3)]},
                       {"[ap:DOCK]": ["[ap:M]"]})
    tree["retained_anchor_order"] = {"[ap:R]": {
        "witnesses": [retained_witness("[ap:PROG]", 200)], "unavailable": []}}
    t = B._Tree(tree)
    assert [entry["why"] for entry in t.unplaced] == [
        "retained archive anchor [ap:R] unusable: no usable retained-anchor witness"]


def test_retained_archive_anchor_fixtures_place_on_priority_witnesses_alone():
    """The real fixtures still place when their witnesses' siblings are set to null: the retained
    priority alone agrees with the snapshot's witnessed order."""
    B = engine()
    for name, expected in (
            ("fixture-first.json", ["5310d92a-4fbd-4fd2-ae23-3d081ec6af0d",
                                    "ec63099d-27c5-46c4-bec5-2333888549ba",
                                    "0202033b-c739-4db2-bf58-782d33c79b75",
                                    "f3e5bad3-817e-46c2-8eb1-d1f040754206",
                                    "a7c9e21f-d208-4139-9ef8-6ed77ac23564"]),
            ("fixture-second.json", ["a7c9e21f-d208-4139-9ef8-6ed77ac23564",
                                     "9bf1e7e6-e425-41d6-a970-cf90f980cef4",
                                     "5f772310-8671-4852-ba99-0ec7007348b3",
                                     "219a0697-fce5-48b8-9adc-61dc8d355be6",
                                     "ffb98c03-4f35-4a14-978d-861067b1dfad",
                                     "9d4ec4ef-2b18-4574-9fa9-c90e0534483d",
                                     "166b5ad7-b49b-4add-8858-514d5320eece",
                                     "01d0ec4c-3a3d-42eb-840a-3f70948c1991",
                                     "69f74b36-61be-41b5-81fe-4c0e22e58081"])):
        tree = retained_fixture(name)["tree"]
        for entry in tree["retained_anchor_order"].values():
            for witness in entry["witnesses"]:
                witness["siblings"] = None
        t = B._Tree(tree)
        assert t.unplaced == [], (name, t.unplaced)
        assert [n["id"] for n in t.children[tree["root"]]] == expected


# --- Chain 3 r1 (WorkOrder [ap:RBM605], WO-1 to WO-3): the history reader reads
# the records Conductors actually write. Every new fixture copies a real record
# shape as hand-written YAML — never yaml.safe_dump, whose quoted 'on' key hides
# the unquoted shape the real notes carry. Defect cases are red at the base on
# the defect they name; the controls are green at the base and after. ---

def handwritten(lines):
    """A record's note as hand-written YAML text, byte for byte: unquoted keys
    stay unquoted, so an unquoted `on:` really decodes to the boolean True key."""
    return "```yaml\n" + "\n".join(lines) + "\n```\n"


def gate_row(handle, title, parent, lines):
    return {"id": handle, "ap_id": handle, "parent": parent, "name": f"{handle} {title}",
            "note": handwritten(lines), "completed": False}


def plain_row(handle, title, parent, note=""):
    return {"id": handle, "ap_id": handle, "parent": parent, "name": f"{handle} {title}",
            "note": note, "completed": False}


def note_row(handle, title, parent, note):
    return {"id": handle, "ap_id": handle, "parent": parent, "name": f"{handle} {title}",
            "note": note, "completed": False}


def chain3_final(handle, scope, rows, *, rev=1, kind="FINAL", evidence=(), acceptance_handle="[ap:ACC]"):
    record = {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": kind, "rev": rev,
              "status": "accepted", "covers": {"scope": scope, "absorbs": [], "rows": list(rows)},
              "sources": list(rows),
              "evidence": list(evidence) or list(rows)[:1],
              "accepted": {"by": "C", "decision": acceptance_handle, "cites": "none"}}
    title = f"⚖️ CONSOLIDATION · accepted · {kind} · covers the span · rev {rev} · SYNTHESIZE"
    return node(handle, title, scope, record)


# --- WO-1 · recognize the acceptances Conductors write ([ap:BMY1LE]/F3). ---

def chain3_accept_vyslzn(target_version="FINAL rev 1"):
    """The real [ap:VYSLZN] shape (Conductor 292): the link in an unquoted `on:`
    key beside a string target whose leading handle names the FINAL, and the
    revision as Conductors give it today, `target_version: 'FINAL rev N'`."""
    return gate_row("[ap:ACC]", "⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:FIN] · cites [ap:FID] · Conductor 292",
                    "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  target: '[ap:FIN] ⚖️ CONSOLIDATION · FINAL · covers the unit · SYNTHESIZE (register [ap:REG], human [ap:H])'",
        f"  target_version: '{target_version}'",
        "  baseline_version: 'bc684f88aeb4e8245a029fbb9a24e304d7a6d042, tree f95db0f8df5fedf30e744d0a7b98c33c48647f5e'",
        "  phase: VERIFICATION",
        "  model: 'Claude Opus 5.5 xhigh (Conductor 292)'",
        "  verdict: DECISION",
        "  authority: 'Conductor acceptance under StageConfiguration, contract.acceptance: conductor.'",
        "  on: '[ap:FIN]'",
        "  cites: '[ap:FID]'",
        "  evidence: ['[ap:FID] fidelity GO @rev 1', '[ap:CERT] unit CERTIFIED (exit witness)']",
        "  decision: 'Accept the unit FINAL rev 1 and its register as the unit''s handoff at the certified pin.'",
        "  halt_flags: []",
    ])


def chain3_accept_integer():
    """The real [ap:2OV952] shape (Conductor 212): a bare integer target_version."""
    return gate_row("[ap:ACC]", "⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:FIN] · running_prefix: on · conductor 212 · U open; exact one row/source",
                    "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  target: '[ap:FIN]'",
        "  target_version: 1",
        "  contract: 'running_prefix: on under the StageConfiguration'",
        "  model: 'Kimi K3.1 Pro max · Conductor -212'",
        "  verdict: DECISION",
        "  work_order: none",
        "  ledger_items: none",
        "  halt_flags: []",
    ])


def chain3_accept_unquoted_on():
    """The real [ap:5ONHNP] shape (Conductor 189): the acceptance's only edge to
    its FINAL is the unquoted `on:` key, which PyYAML decodes to the boolean
    True; no target key at all; the typed decision opens `CONSOLIDATION`."""
    return gate_row("[ap:ACC]", "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:FIN] · cites [ap:FID] · conductor 189 · U FINAL faithful; U closed",
                    "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  decision: 'CONSOLIDATION accepted @rev 2'",
        "  on: '[ap:FIN] U FINAL rev 2 (SYNTHESIZE)'",
        "  adjudicated_by: 'Conductor -189 (Kimi K3.1 Pro max), L1'",
        "  authority: 'StageConfiguration: contract.acceptance conductor; dial.Consolidation.unit one-shot.'",
        "  evidence:",
        "    fidelity_2: '[ap:FID] GO conf high: every adjudicated insertion matched exactly.'",
        "    closure: 'U is CERTIFIED and this FINAL is its accepted handoff.'",
        "  halt_flags: []",
    ])


def chain3_accept_prose():
    """An older prose-only acceptance: no typed gate at all, the canonical title
    locator `on [ap:…]` and `accepted at rev N` carry the whole witness."""
    return plain_row("[ap:ACC]", "⚖️ DECISION · CONSOLIDATION accepted at rev 1 · on [ap:FIN]", "[ap:PROG]",
                     "The Conductor accepts this FINAL at rev 1. The current account is now the frontier.")


def chain3_accept_verb_prefix():
    """The real [ap:KF3FBR] shape (Conductor 237): the verb in the title
    (`accept ‹label› rev N`), a running-PREFIX checkpoint at `running PREFIX rev 1`."""
    return gate_row("[ap:ACC]", "⚖️ DECISION · accept U21 running checkpoint rev 1 · on [ap:FIN] · Conductor 237",
                    "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  target: '[ap:FIN]'",
        "  target_version: 'running PREFIX rev 1'",
        "  verdict: CONSOLIDATION accepted",
        "  contract: 'the checkpoint dispatch and the locked UnitSpec rev 4'",
        "  authority: 'Conductor acceptance under running_prefix: on; no fidelity audit for this checkpoint.'",
        "  evidence: ['[ap:E1]', '[ap:E2]']",
        "  covers: {scope: '[ap:PROG]', absorbs: ['[ap:PRIOR]'], rows: ['[ap:R1]']}",
        "  register: '[ap:REG]'",
        "  ledger_items: []",
        "  halt_flags: []",
    ])


@pytest.mark.parametrize("case", ["vyslzn", "integer", "unquoted_on", "prose_title", "accept_verb_prefix"])
def test_chain3_acceptance_spellings_are_recognized(case):
    # WO-1: the DECISION named by an accepted SYNTHESIZE's accepted.decision is
    # linked through any of the gate's `on` (string key or the True key an
    # unquoted `on:` decodes to), its `target`, its dispatch target or the
    # canonical title locator; the cited revision is read as a number from the
    # typed spellings real records use, or from the title's one revision
    # mention; the DECISION must be an acceptance.
    B = engine()
    rev = 2 if case == "unquoted_on" else 1
    kind = "PREFIX" if case == "accept_verb_prefix" else "FINAL"
    acceptance = {"vyslzn": chain3_accept_vyslzn, "integer": chain3_accept_integer,
                  "unquoted_on": chain3_accept_unquoted_on, "prose_title": chain3_accept_prose,
                  "accept_verb_prefix": chain3_accept_verb_prefix}[case]()
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]")]
    if kind == "FINAL":
        nodes.append(node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1]", "[ap:PROG]"))
        nodes.append(chain3_final("[ap:FIN]", "[ap:PROG]", ["[ap:R1]", "[ap:CERT]"], rev=rev,
                                  evidence=["[ap:CERT]"]))
    else:
        nodes.append(chain3_final("[ap:FIN]", "[ap:PROG]", ["[ap:R1]"], rev=rev, kind=kind))
    nodes.append(acceptance)
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]


def test_chain3_a_revise_at_the_matching_rev_is_not_an_acceptance():
    # WO-1's other face: a lineage link plus a matching revision never stands
    # for an acceptance act. A REVISE DECISION at the same revision is refused.
    B = engine()
    revise = gate_row("[ap:REV]", "⚖️ DECISION · REVISE the FINAL at @rev 1 · on [ap:FIN]", "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  on: '[ap:FIN]'",
        "  target: {ap: '[ap:FIN]', version: 'rev 1'}",
        "  decision: 'REVISE the account; acceptance remains owed.'",
    ])
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PROG]"),
             chain3_final("[ap:FIN]", "[ap:PROG]", ["[ap:R1]", "[ap:EXIT]"], evidence=["[ap:EXIT]"],
                          acceptance_handle="[ap:REV]"),
             revise]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid", got
    assert any("not an acceptance" in d["message"] for d in got["diagnostics"])


def test_chain3_a_typed_revision_naming_another_number_still_fails():
    # Control (green at base and after): the typed value governs — a typed
    # revision naming another number fails and never falls through to the
    # title's @rev mention.
    B = engine()
    acceptance = chain3_accept_vyslzn(target_version="FINAL rev 2")
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1]", "[ap:PROG]"),
             chain3_final("[ap:FIN]", "[ap:PROG]", ["[ap:R1]", "[ap:CERT]"], rev=1, evidence=["[ap:CERT]"]),
             acceptance]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid", got
    assert any("cites a different rev" in d["message"] for d in got["diagnostics"])


# --- WO-2 · enforce the owed FINAL on the shapes Conductors write
# ([ap:BMY1LE]/F1 and the adjudicator's A1). ---

def chain3_owed_unit(closing, lead="Audit 2", *, later=True):
    """The real placement `PROGRAM › Unit › 📁 Implementation › 📁 Chain › 📁 Audit 1 ·
    focused › ⚖️ GO`: a chain closed on its focused GO or on an exit DECISION,
    and (when `later`) the next audit beside the Implementation dock."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "Unit U1 · the parser", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation", "[ap:UNIT]"),
             node("[ap:CHAIN]", "📁 Chain 1", "[ap:IMPL]"),
             result("[ap:R1]", "[ap:CHAIN]")]
    if closing == "focused GO":
        nodes += [
            node("[ap:FOCUSED]", "📁 Audit 1 · focused · Chain 1", "[ap:CHAIN]", None,
                 note=block({"dispatch": {"role": "FOCUSED_AUDITOR",
                                          "target": {"ap": "[ap:R1]", "version": "a6edf1dd"}}})),
            go_node("[ap:GO]", "[ap:FOCUSED]", "[ap:R1]"),
        ]
    else:
        nodes.append(node("[ap:EXIT]", "⚖️ DECISION · exit · bound reached", "[ap:CHAIN]",
                          {"artifact": "Decision", "decision": "Exit at the chain bound."}))
    if later:
        nodes.append(node("[ap:LATER]", f"📁 {lead} · unit build", "[ap:UNIT]", None,
                          note=block({"dispatch": {"role": "WHOLE_UNIT_AUDITOR",
                                                   "target": {"ap": "[ap:R1]", "version": "a6edf1dd"}}})))
    return {"root": "[ap:PROG]", "nodes": nodes}


@pytest.mark.parametrize("closing,lead", [("focused GO", "Audit 2"), ("focused GO", "Focused audit"),
                                          ("exit decision", "Audit 2"), ("exit decision", "Focused audit")],
                         ids=["go-audit2", "go-focused", "exit-audit2", "exit-focused"])
def test_chain3_owed_handoff_at_the_real_unit_implementation_placement(closing, lead):
    # WO-2: a GO verdict child inside the chain's focused audit dock is the
    # chain's exit witness, and the advanced-past test uses the same audit
    # family `rows` uses — so a later unit audit beside an owed chain is
    # history_invalid, not a permitted owed state.
    B = engine()
    got = B.derive_inputs(chain3_owed_unit(closing, lead),
                          {"scope": "[ap:UNIT]", "role": "WHOLE_UNIT_AUDITOR"}, {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got
    assert any("advanced past the owed handoff" in d["message"] for d in got["diagnostics"])


@pytest.mark.parametrize("closing", ["focused GO", "exit decision"])
def test_chain3_planned_unit_level_dispatch_past_an_owed_chain(closing):
    # WO-2 item 3 (A1): a planned dispatch past an owed handoff is not
    # permitted, whether its scope is the owed scope, a later sibling or an
    # enclosing scope — here the next whole-unit audit at the unit, in create
    # mode, so nothing past the chain exists yet. The status stays owed.
    B = engine()
    nodes = chain3_owed_unit(closing, later=False)["nodes"]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          {"scope": "[ap:UNIT]", "role": "WHOLE_UNIT_AUDITOR"}, {})
    assert got["history_status"] == "owed" and not got["permitted"], got
    assert got["diagnostics"] == []


def test_chain3_owed_chain_controls():
    # Controls (green at base and after): the owed handoff's own lineage stays
    # permitted; an accepted chain FINAL clears the barrier; a planned sibling
    # chain beside the owed one stays blocked.
    B = engine()
    consolidator = B.derive_inputs(chain3_owed_unit("exit decision", later=False),
                                   {"scope": "[ap:CHAIN]", "role": "CONSOLIDATOR"}, {})
    assert consolidator["history_status"] == "owed" and consolidator["permitted"]
    cleared = chain3_owed_unit("focused GO", later=False)["nodes"]
    cleared.append(select_final("[ap:F1]", "[ap:CHAIN]", ["[ap:R1]", "[ap:FOCUSED]"], "[ap:R1]", "[ap:GO]"))
    accepted = B.derive_inputs({"root": "[ap:PROG]", "nodes": cleared},
                               {"scope": "[ap:UNIT]", "role": "WHOLE_UNIT_AUDITOR"}, {})
    assert accepted["history_status"] == "valid", accepted["diagnostics"]
    sibling = chain3_owed_unit("exit decision", later=False)["nodes"]
    sibling.append(node("[ap:CHAIN2]", "📁 Chain 2", "[ap:IMPL]"))
    blocked = B.derive_inputs({"root": "[ap:PROG]", "nodes": sibling},
                              {"scope": "[ap:CHAIN2]", "role": "IMPLEMENTER"}, {})
    assert blocked["history_status"] == "owed" and not blocked["permitted"]


# --- WO-3 · a record's own typed role before incidental title words
# ([ap:BMY1LE]/F2 and F4, and the adjudicator's A2). ---

@pytest.mark.parametrize("which", ["u23", "u26"])
def test_chain3_incidental_spec_words_do_not_retype_implementation_decisions(which):
    # The real [ap:G8VQ8P] and [ap:BCN98N] shapes: implementation DECISIONs
    # whose titles say "no new spec audit", covered by an accepted
    # consolidation. Their typed facts name no spec-class ruling edge, so they
    # stay activity rows and the accepted cover is valid.
    B = engine()
    if which == "u23":
        decision = gate_row("[ap:D1]", "⚖️ DECISION · U23 runs as relay series, S1 first · front end: a new lean Opus pre-pass, a Working-note piece plan under the locked contract, no new spec audit, rtm off · on [ap:R1] · Conductor 295 · procedural",
                            "[ap:UNIT]", [
            "gate_record:",
            "  artifact: Decision",
            "  target: 'U23 Selection, descriptor and view intent ([ap:SPEC] rev 3 LOCKED by [ap:LOCK])'",
            "  baseline_version: cf700978b5cc40e942b71d6b56cdbe162cba1283",
            "  contract: ['[ap:SPEC] rev 3 LOCKED', 'the relay-series decision']",
            "  model: 'Claude Opus 5.5 xhigh · Conductor 295'",
            "  verdict: DECISION",
            "  halt_flags: []",
        ])
    else:
        decision = gate_row("[ap:D2]", "⚖️ DECISION · U26 P3 relay front end: a new lean Opus pre-pass, a Working-note piece plan under the locked contract, no new spec audit, rtm off · on [ap:R1] · Conductor 247 · procedural",
                            "[ap:UNIT]", [
            "gate_record:",
            "  artifact: Decision",
            "  target: 'U26 P3 relay series front end (F0–F9 of the relay guidance)'",
            "  baseline_version: 1b1d2dc3b1a0b973f69fb9189098fea468cbc0cf",
            "  contract: ['the locked contract rev 4', 'the relay-series decision']",
            "  model: 'Claude Opus 5.5 xhigh · Conductor 247'",
            "  verdict: DECISION",
            "  halt_flags: []",
        ])
    handle = decision["id"]
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 · U23", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec · U23 · rev 3 · LOCKED", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:UNIT]"),
             decision,
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", handle]),
             accept("[ap:P1]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert handle in [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]


def test_chain3_typed_spec_targets_and_revise_titles_are_lineage():
    # The reverse face: [ap:WLXSEC] (typed gate target naming the UnitSpec) and
    # [ap:EPZC58] (REVISE UnitSpec in the title, no typed spec target) are spec
    # lineage, so a FINAL that stops at the first activity row after them does
    # not "skip" them.
    B = engine()
    wlxs = gate_row("[ap:WLXS]", "⚖️ DECISION · REVISE UnitSpec U60 rev 1 → rev 2: accept the pre-pass's C1–C14 source corrections · on [ap:READS] · Conductor 285 L1 · reviser: the series author",
                    "[ap:UNIT]", [
        "gate_record:",
        "  artifact: Decision",
        "  target: '[ap:SPEC] UnitSpec U60 rev 1 LOCKED ([ap:PRIOR])'",
        "  on: '[ap:READS] ## Result · What the reads contradict in the UnitSpec, C1–C14 and the README'",
        "  adjudicated_by: 'Conductor 285 (Claude Opus 5.5 xhigh), L1'",
        "  authority: 'Commitment judgment: these correct source premises inside the already-authorized scope.'",
        "  halt_flags: []",
    ])
    epzc = gate_row("[ap:EPZC]", "⚖️ DECISION · REVISE UnitSpec U60 rev 2 → rev 3: the batched amendments A1–A4 and the readiness answers · on [ap:READS] · Conductor 288 L1 · reviser: the series author (seat 3)",
                    "[ap:UNIT]", [
        "gate_record:",
        "  artifact: Decision",
        "  on: '[ap:READS] U60 S1 readiness reading · READINESS · pieces 8 · yes 6 · unsure 1 · no 1'",
        "  adjudicated_by: 'Conductor 288 (Claude Opus 5.5 xhigh), L1'",
        "  decision: 'The U60 series author answers the reading and revises the UnitSpec in place from rev 2 LOCKED to rev 3 DRAFT.'",
        "  halt_flags: []",
    ])
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 · U60", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec U60 · rev 1 · LOCKED", "[ap:UNIT]"),
             result("[ap:READS]", "[ap:UNIT]"),
             wlxs, epzc,
             result("[ap:R1]", "[ap:UNIT]"),
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:READS]", "[ap:R1]"]),
             accept("[ap:P1]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    rows = [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    assert "[ap:WLXS]" not in rows and "[ap:EPZC]" not in rows


def test_chain3_a_decision_is_not_a_consolidation_by_its_title():
    # WO-3 item 2, F2's admit face: a DECISION whose own gate says
    # `artifact: Decision` is never a consolidation because its title mentions
    # CONSOLIDATION — after an accepted FINAL it stays an activity row, and the
    # history is invalid, not silently admitted.
    B = engine()
    after = gate_row("[ap:AFTER]", "⚖️ DECISION · correct the parser before CONSOLIDATION review · on [ap:R1]", "[ap:PROG]", [
        "gate_record:",
        "  artifact: Decision",
        "  target: '[ap:R1]'",
        "  decision: 'Resume implementation to correct the parser.'",
    ])
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:PROG]"),
             chain3_final("[ap:FIN]", "[ap:PROG]", ["[ap:R1]", "[ap:EXIT]"], evidence=["[ap:EXIT]"],
                          acceptance_handle="[ap:AFIN]"),
             accept("[ap:FIN]", "[ap:PROG]"),
             after]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid", got
    assert any("activity row follows" in d["message"] for d in got["diagnostics"])
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert not t.consolidation(t.resolve("[ap:AFTER]"))


def test_chain3_finals_recorded_without_a_gate_record_key_are_seen():
    # A2: a real accepted FINAL recorded as a bare fenced mapping carrying kind
    # and covers ([ap:N162W2], U16's FINAL), or under a `consolidation:` key
    # ([ap:V737AK], U32's FINAL), beside the preserved dispatch, is the scope's
    # accepted FINAL — and when a note carries its DRAFT assignment beside the
    # accepted record, the accepted record governs.
    B = engine()
    def acceptance(rev):
        return gate_row("[ap:ACC]", f"⚖️ DECISION · CONSOLIDATION accepted @rev {rev} · on [ap:UF] · cites [ap:FID] · conductor 185 · U FINAL faithful; U closed",
                        "[ap:UNIT]", [
            "gate_record:",
            "  artifact: Decision",
            f"  on: '[ap:UF] U unit FINAL, SYNTHESIZE, rev {rev} (the account after the sourced corrections)'",
            "  adjudicated_by: 'Conductor -185, L1'",
            "  halt_flags: []",
        ])
    bare = note_row("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers U16 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
        "```yaml\n"
        "dispatch:\n"
        "  role: CONSOLIDATOR\n"
        "  agent: glm53sub-max\n"
        "  mode: CONSOLIDATE\n"
        "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}\n"
        "```\n"
        "\n"
        "```yaml\n"
        "form: SYNTHESIZE\n"
        "kind: FINAL\n"
        "covers: {scope: '[ap:UNIT]', absorbs: [], rows: ['[ap:R1] the leg RESULT', '[ap:CERT] the certification DECISION']}\n"
        "rev: 2\n"
        "status: accepted\n"
        "accepted: {by: C, decision: '[ap:ACC]', cites: '[ap:FID]'}   # Conductor -185\n"
        "evidence: ['[ap:CERT]']\n"
        "factual_pin: '06240263 (main after the merge, pushed)'\n"
        "exit_evidence: '[ap:CERT] ⚖️ DECISION · U CERTIFIED on the audit GO'\n"
        "register: '[ap:REG]'\n"
        "```\n")
    consolidation_key = note_row("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers U32 · rev 3 · SYNTHESIZE", "[ap:UNIT]",
        "```yaml\n"
        "dispatch:\n"
        "  role: CONSOLIDATOR\n"
        "  agent: glm53sub-max\n"
        "  mode: CONSOLIDATE\n"
        "  target: {ap: 'this socket', version: 'rev 1 of this planned FINAL'}\n"
        "```\n"
        "\n"
        "```yaml\n"
        "consolidation:\n"
        "  form: SYNTHESIZE\n"
        "  kind: FINAL\n"
        "  covers:\n"
        "    scope: '[ap:UNIT]'\n"
        "    absorbs: []\n"
        "    rows: ['[ap:R1] the leg RESULT', '[ap:CERT] the certification DECISION']\n"
        "  rev: 3\n"
        "  status: accepted\n"
        "  sources: ['[ap:R1]', '[ap:CERT]']\n"
        "  evidence: ['[ap:CERT]']\n"
        "  accepted: {by: C, decision: '[ap:ACC]', cites: '[ap:FID]'}   # Conductor -187\n"
        "```\n")
    with_draft_assignment = note_row("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers U16 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
        "```yaml\n"
        "dispatch:\n"
        "  role: CONSOLIDATOR\n"
        "  mode: CONSOLIDATE\n"
        "```\n"
        "\n"
        "```yaml\n"
        "consolidation_assignment:\n"
        "  kind: FINAL\n"
        "  form: SYNTHESIZE\n"
        "  rev: 1\n"
        "  status: DRAFT\n"
        "  covers: {scope: '[ap:UNIT]', absorbs: [], rows: ['[ap:R1] the leg RESULT']}\n"
        "```\n"
        "\n"
        "```yaml\n"
        "form: SYNTHESIZE\n"
        "kind: FINAL\n"
        "covers: {scope: '[ap:UNIT]', absorbs: [], rows: ['[ap:R1] the leg RESULT', '[ap:CERT] the certification DECISION']}\n"
        "rev: 2\n"
        "status: accepted\n"
        "accepted: {by: C, decision: '[ap:ACC]', cites: '[ap:FID]'}\n"
        "evidence: ['[ap:CERT]']\n"
        "```\n")
    for shaped, rev in ((bare, 2), (consolidation_key, 3), (with_draft_assignment, 2)):
        nodes = [node("[ap:PROG]", "PROGRAM"),
                 node("[ap:UNIT]", "Unit U · the unit", "[ap:PROG]"),
                 result("[ap:R1]", "[ap:UNIT]"),
                 node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1]", "[ap:UNIT]"),
                 shaped, acceptance(rev)]
        got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:UNIT]"}, {})
        assert got["history_status"] == "valid", (shaped["name"], got["diagnostics"])
        t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
        record = t.consolidation(t.resolve("[ap:UF]"))
        assert record.get("kind") == "FINAL" and record.get("status") == "accepted", record


@pytest.mark.parametrize("lead", ["Lump-B audit", "Clean-room audit", "Whole unit audit"])
def test_chain3_qualified_audit_leads_are_activity_rows(lead):
    # F4: the audit family admits any qualifier before `audit` (hyphenated or
    # several words), so an implementation audit dock with such a lead, its
    # typed dispatch at a commit, is an activity row and its accepted cover is
    # valid.
    B = engine()
    audit = node("[ap:AUD]", f"📁 {lead} · parser build", "[ap:UNIT]", None,
                 note=block({"dispatch": {"role": "FOCUSED_AUDITOR",
                                          "target": {"ap": "[ap:R1]", "version": "a6edf1dd"}}}))
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 · the parser", "[ap:PROG]"),
             result("[ap:R1]", "[ap:UNIT]"),
             audit,
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:AUD]"]),
             accept("[ap:P1]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert "[ap:AUD]" in [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]
    assert not t.spec_audit(t.resolve("[ap:AUD]"))


def test_chain3_an_auditor_notes_dock_is_not_an_audit():
    # F4's boundary: the audit family ends at a word boundary after `audit`, so
    # `📁 Auditor notes` is not an audit row.
    B = engine()
    notes = node("[ap:NOTES]", "📁 Auditor notes · scratch references", "[ap:UNIT]", None,
                 note=block({"dispatch": {"role": "RECON"}}))
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"), notes]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert "[ap:NOTES]" not in [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]


def test_chain3_a_build_audit_titled_with_its_unitspec_is_activity():
    # F2's build-audit face: an audit dock whose typed dispatch target names
    # the spec-class artifact at a build commit is activity even when its
    # descriptive title names the UnitSpec contract.
    B = engine()
    audit = node("[ap:AUD]", "📁 Audit 1 · U1 build against UnitSpec · @a6edf1dd", "[ap:UNIT]", None,
                 note=block({"dispatch": {"role": "CLOSURE_AUDITOR",
                                          "target": {"ap": "[ap:SPEC]", "version": "a6edf1dd"}}}))
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec · U1 · rev 3 · LOCKED", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:UNIT]"),
             audit,
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:AUD]"]),
             accept("[ap:P1]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert "[ap:AUD]" in [n["id"] for n in t.rows(t.resolve("[ap:UNIT]"))]


# --- Chain 3 round 2 ([ap:QYUU9B]): R1, R2 and R3, red first at eabe47f0.
# Fixtures copy the real records the definition of done names, via the focused
# audit's probes P4 (R1), P1 (R2) and P2 (R3); hand-written YAML keeps the
# unquoted `on:` key real. Defect cases are red at eabe47f0 on their defect and
# green against a625ae39's production; controls are green throughout. ---

def chain3r2_final(handle, parent, scope, rows, *, rev=2, evidence=()):
    """An accepted SYNTHESIZE FINAL whose covers name `rows`, written beneath
    its Implementation dock with covers.scope the unit."""
    record = {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": rev,
              "status": "accepted", "covers": {"scope": scope, "absorbs": [], "rows": list(rows)},
              "sources": list(rows), "evidence": list(evidence) or list(rows)[:1],
              "accepted": {"by": "C", "decision": "[ap:ACC]", "cites": "none"}}
    return node(handle, f"⚖️ CONSOLIDATION · accepted · FINAL · covers the unit · rev {rev} · SYNTHESIZE",
                parent, record)


def chain3r2_adjudicated_unit(*, with_on=True, quoted=False):
    """The real [ap:ELPXTP]/[ap:4JRFP5]/[ap:FUCU3Q]/[ap:W532CZ] shape (the
    focused audit's P4): an accepted unit FINAL, its fidelity audit dock
    holding an AMEND verdict, the conductor's adjudication DECISION — typed
    `on:` the verdict, a REVISE dispatch targeting the FINAL — the revised
    FINAL passing a second fidelity dock's GO, and the acceptance."""
    on = "'on'" if quoted else "on"
    adjud = ["gate_record:", "  artifact: Decision"]
    if with_on:
        adjud.append(f"  {on}: '[ap:AMD] Fidelity audit 1 AMEND @rev 1 of the U6 FINAL [ap:FIN] (dock [ap:FA1])'")
    adjud += ["  decision: 'A1 and A2 are ACCEPTED exactly as written; the consolidator revises to rev 2.'",
              "  halt_flags: []"]
    return [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "Unit U6 · owned edit recovery", "[ap:PROG]"),
        result("[ap:R1]", "[ap:UNIT]"),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · U6 @25c090b2 · conductor", "[ap:UNIT]",
             {"artifact": "Decision", "decision": "U6 is certified.", "target": "[ap:UNIT] U6"}),
        chain3r2_final("[ap:FIN]", "[ap:UNIT]", "[ap:UNIT]", ["[ap:R1]", "[ap:CERT]"], rev=2,
                       evidence=["[ap:CERT]"]),
        node("[ap:FA1]", "📁 Audit · fidelity · U6 FINAL @rev 1", "[ap:UNIT]", None,
             note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR", "mode": "AUDIT",
                                      "target": {"ap": "[ap:FIN]", "version": "rev 1"}}})),
        gate_row("[ap:AMD]", "⚖️ AMEND · CONSOLIDATION FINAL U6 [ap:FIN] @rev 1 · fidelity · conf: high",
                 "[ap:FA1]",
                 ["gate_record:", "  artifact: Verdict", "  verdict: AMEND",
                  "  target: '[ap:FIN] the U6 FINAL rev 1'"]),
        note_row("[ap:ADJ]",
                 "⚖️ DECISION · adjudicate U6 FINAL fidelity AMEND: A1–A2 accepted → rev 2 · on [ap:AMD] · conductor",
                 "[ap:UNIT]",
                 handwritten(adjud) + "\n" + block({"dispatch": {
                     "role": "CONSOLIDATOR", "mode": "REVISE",
                     "target": {"ap": "[ap:FIN]", "version": "rev 1 → rev 2"}}})),
        node("[ap:FA2]", "📁 Audit 2 · fidelity · U6 FINAL @rev 2", "[ap:UNIT]", None,
             note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR", "mode": "AUDIT",
                                      "target": {"ap": "[ap:FIN]", "version": "rev 2"}}})),
        gate_row("[ap:GO2]", "⚖️ GO · CONSOLIDATION FINAL U6 [ap:FIN] @rev 2 · fidelity", "[ap:FA2]",
                 ["gate_record:", "  artifact: Verdict", "  verdict: GO",
                  "  target: '[ap:FIN] the U6 FINAL rev 2'"]),
        gate_row("[ap:ACC]",
                 "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:FIN] · cites [ap:GO2] · conductor",
                 "[ap:UNIT]",
                 ["gate_record:", "  artifact: Decision", f"  {on}: '[ap:GO2] fidelity GO @rev 2'",
                  "  target: '[ap:FIN] ⚖️ CONSOLIDATION · FINAL · covers U6 · rev 2'",
                  "  target_version: 'rev 2'",
                  "  decision: 'Accept U6 FINAL [ap:FIN] at rev 2; U6 is closed.'",
                  "  halt_flags: []"]),
    ]


@pytest.mark.parametrize("case", ["unquoted", "quoted"])
def test_chain3r2_adjudication_of_a_fidelity_amend_stays_lineage(case):
    # R1 ([ap:55N1NH]/F1): [ap:IABDLR] §1(a) names the DECISION whose `on` is a
    # fidelity verdict of the FINAL — here the adjudication — as the FINAL's
    # own review lineage. Read as an activity row, every later full-form step
    # in the program is refused; at eabe47f0 this history is invalid with
    # "A FINAL does not cover the whole scope." and "An activity row follows
    # the accepted FINAL."
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]",
                           "nodes": chain3r2_adjudicated_unit(quoted=case == "quoted")},
                          {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]


def test_chain3r2_an_adjudication_without_a_typed_on_stays_valid():
    # Control (green throughout): the [ap:DPXOP8] form — the same adjudication
    # with no typed `on` — was valid at a625ae39, at eabe47f0 and stays valid.
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]",
                           "nodes": chain3r2_adjudicated_unit(with_on=False)},
                          {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]


def test_chain3r2_the_adjudication_reads_as_lineage_through_the_verdict():
    # R1's mechanism, asserted directly: the adjudication DECISION is the
    # FINAL's review lineage through its typed `on` naming the fidelity
    # verdict (whose own typed target names the FINAL, or whose dock's
    # dispatch target does), and the dock and acceptance stay lineage.
    B = engine()
    t = B._Tree({"root": "[ap:PROG]", "nodes": chain3r2_adjudicated_unit()})
    fin = t.resolve("[ap:FIN]")
    assert t.lineage(t.resolve("[ap:ADJ]"), fin)
    assert t.lineage(t.resolve("[ap:FA1]"), fin)
    assert t.lineage(t.resolve("[ap:ACC]"), fin)


def chain3r2_reopened_unit(*, include_reopen=True, include_cert2=True):
    """The real P361UK/U13 shape (the focused audit's P1): a unit certified,
    its certification reopened at the leading edge (typed target the unit,
    unquoted `on:` the unaccepted FINAL DRAFT), a bounded repair, the
    re-certification (`on:` the reopen), and the accepted FINAL whose covers
    name the reopen and the re-certification as activity rows."""
    nodes = [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "📁 Unit U13 · page adapter", "[ap:PROG]"),
        node("[ap:IMPL]", "📁 Implementation · U13", "[ap:UNIT]"),
        result("[ap:R1]", "[ap:IMPL]"),
        gate_row("[ap:CERT1]", "⚖️ DECISION · unit CERTIFIED · U13 @6d6daf75 · conductor 196",
                 "[ap:IMPL]",
                 ["gate_record:", "  artifact: Decision",
                  "  decision: 'U13 is certified.'", "  target: '[ap:UNIT] U13'"]),
    ]
    if include_reopen:
        nodes.append(gate_row(
            "[ap:REOPEN]",
            "⚖️ DECISION · reopen U13 certification for bounded repair · on [ap:FIN] · Manager 310 · no chain",
            "[ap:IMPL]",
            ["gate_record:", "  artifact: Decision",
             "  decision: 'Reopen U13 certification at the leading edge for one bounded repair, "
             "then re-certify and resume the FINAL/fidelity path'",
             "  target: '[ap:UNIT] U13, with FINAL DRAFT [ap:FIN] kept unaccepted'",
             "  on: '[ap:FIN] rev 1 uncertainty at server.py:3853'"]))
        nodes.append(result("[ap:R2]", "[ap:IMPL]"))
    if include_cert2:
        nodes.append(gate_row(
            "[ap:CERT2]",
            "⚖️ DECISION · unit CERTIFIED · U13 re-certified @3a3b8250 · conductor 197 · → FINAL rev 2",
            "[ap:IMPL]",
            ["gate_record:", "  artifact: Decision",
             "  decision: 'U13 is re-certified at 3a3b8250 after the leading-edge repair; "
             "revise the existing FINAL to rev 2, then fidelity'",
             "  target: '[ap:UNIT] U13 · Page adapter and exact binding'",
             "  target_version: 3a3b825026a38e78d3afea9cdcdec8e96b28cd48",
             "  on: '[ap:REOPEN] leading-edge reopen and authorized repair/re-certification path'"]))
    rows = ["[ap:R1]", "[ap:CERT1]"]
    if include_reopen:
        rows += ["[ap:REOPEN]", "[ap:R2]"]
    evidence = "[ap:CERT2]" if include_cert2 else "[ap:CERT1]"
    if include_cert2:
        rows.append("[ap:CERT2]")
    nodes.append(chain3r2_final("[ap:FIN]", "[ap:IMPL]", "[ap:UNIT]", rows, rev=2, evidence=[evidence]))
    nodes.append(gate_row("[ap:ACC]",
                          "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:FIN] · conductor 197 · U13 closed",
                          "[ap:IMPL]",
                          ["gate_record:", "  artifact: Decision",
                           "  decision: 'Accept U13 FINAL [ap:FIN] at rev 2; U13 is closed'",
                           "  target: '[ap:FIN] ⚖️ CONSOLIDATION · FINAL · covers U13 · rev 2'",
                           "  target_version: 'rev 2'",
                           "  on: '[ap:FID] fidelity GO @rev 2'",
                           "  halt_flags: []"]))
    return nodes


def test_chain3r2_leading_edge_reopen_and_recertification_are_activity_rows():
    # R2 ([ap:55N1NH]/F2), parts (a) and (b): a certification and a reopen
    # whose typed target names the scope are implementation-side rows
    # ([ap:VL689Q] §3; [ap:IABDLR] §6) — never the FINAL's review lineage,
    # however their `on` chains run — while the acceptance stays lineage.
    B = engine()
    nodes = chain3r2_reopened_unit()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    fin = t.resolve("[ap:FIN]")
    assert not t.lineage(t.resolve("[ap:REOPEN]"), fin)
    assert not t.lineage(t.resolve("[ap:CERT2]"), fin)
    assert t.lineage(t.resolve("[ap:ACC]"), fin)


def test_chain3r2_a_reopen_targeting_the_scope_is_activity_even_on_the_final():
    # R2 part (b) alone: the reopen's typed target names the unit (not a
    # consolidation), so its unquoted `on:` naming the FINAL does not make it
    # review lineage; its covers row stays activity and the history is valid.
    B = engine()
    nodes = chain3r2_reopened_unit(include_cert2=False)
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid", got["diagnostics"]
    t = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    assert not t.lineage(t.resolve("[ap:REOPEN]"), t.resolve("[ap:FIN]"))


def chain3r2_account_rulings():
    """The account's own rulings stay review lineage (R2's unchanged list),
    on the real P361UK/U13 tree: the account revision after acceptance
    ([ap:OCKE91]: gate `on` the re-certification, a REVISE dispatch targeting
    the FINAL, no typed gate target), beside the acceptance (typed target the
    FINAL, the [ap:I3QS9U] form)."""
    nodes = chain3r2_reopened_unit()
    revision = note_row("[ap:REV]",
                        "⚖️ DECISION · revise U13 FINAL [ap:FIN] to rev 2 · on [ap:CERT2] · conductor 197",
                        "[ap:IMPL]",
                        handwritten(["gate_record:", "  artifact: Decision",
                                     "  decision: 'Revise U13 FINAL [ap:FIN] in place from rev 1 to rev 2.'",
                                     "  on: '[ap:CERT2] U13 re-certified'",
                                     "  halt_flags: []"]) + "\n" + block({"dispatch": {
                                         "role": "CONSOLIDATOR", "mode": "REVISE",
                                         "target": {"ap": "[ap:FIN]", "version": "rev 1 → rev 2"}}}))
    nodes.insert(len(nodes) - 1, revision)  # after the FINAL, before the acceptance
    return nodes


def test_chain3r2_account_rulings_stay_lineage():
    # Control (green at a625ae39, at eabe47f0 and after): decisions whose own
    # consequence is the account stay review lineage — here the account
    # revision whose gate `on` names the re-certification while its REVISE
    # dispatch targets the FINAL ([ap:OCKE91]), and the acceptance with its
    # typed target ([ap:I3QS9U]). A ruling edge naming an implementation-side
    # decision is an authority citation, never an outside consequence.
    B = engine()
    t = B._Tree({"root": "[ap:PROG]", "nodes": chain3r2_account_rulings()})
    fin = t.resolve("[ap:FIN]")
    assert not t.consolidation(t.resolve("[ap:REV]"))
    assert t.lineage(t.resolve("[ap:REV]"), fin)
    assert t.lineage(t.resolve("[ap:ACC]"), fin)


def chain3r2_owed_chain(*, closing="exit decision", wave=False, sibling=False, earlier=False,
                        root_result=False):
    """The focused audit's P2: a chain closed on its exit DECISION or its
    focused GO, still owing its FINAL, beneath its unit; optionally a wave
    above the unit, a planned sibling chain (later), an earlier sibling chain,
    or an existing program-scope RESULT row."""
    nodes = [node("[ap:PROG]", "PROGRAM")]
    unit_parent = "[ap:PROG]"
    if wave:
        nodes.append(node("[ap:WAVE]", "Wave 2 · the loops", "[ap:PROG]"))
        unit_parent = "[ap:WAVE]"
    nodes += [node("[ap:UNIT]", "Unit U1 · the parser", unit_parent),
              node("[ap:IMPL]", "📁 Implementation", "[ap:UNIT]"),
              node("[ap:CHAIN]", "📁 Chain 1", "[ap:IMPL]"),
              result("[ap:R1]", "[ap:CHAIN]")]
    if closing == "exit decision":
        nodes.append(node("[ap:EXIT]", "⚖️ DECISION · exit · bound reached", "[ap:CHAIN]",
                          {"artifact": "Decision", "decision": "Exit at the chain bound."}))
    else:
        nodes += [node("[ap:FOCUSED]", "📁 Audit 1 · focused · Chain 1", "[ap:CHAIN]", None,
                       note=block({"dispatch": {"role": "FOCUSED_AUDITOR",
                                                "target": {"ap": "[ap:R1]", "version": "a6edf1dd"}}})),
                  go_node("[ap:GO]", "[ap:FOCUSED]", "[ap:R1]")]
    if sibling:
        nodes.append(node("[ap:CHAIN2]", "📁 Chain 2", "[ap:IMPL]"))
    if root_result:
        nodes.append(result("[ap:PLEG]", "[ap:PROG]"))
    if earlier:
        # an earlier sibling chain, ahead of the owed one in the unit's own
        # chronology: a dispatch there is not past the owed handoff
        index = next(i for i, n in enumerate(nodes) if n["id"] == "[ap:CHAIN]")
        nodes.insert(index, node("[ap:CHAIN0]", "📁 Chain 0 · the reader", "[ap:IMPL]"))
    return {"root": "[ap:PROG]", "nodes": nodes}


@pytest.mark.parametrize("closing", ["exit decision", "focused GO"])
def test_chain3r2_owed_barrier_does_not_hold_a_program_scope_dispatch(closing):
    # R3 ([ap:55N1NH]/B1): while a chain owes its FINAL, a planned program-
    # scope leg is not held by the owed barrier — permitted, as at a625ae39
    # (probe P2) — and no diagnostic appears. Red at eabe47f0, where the
    # barrier reached every enclosing scope.
    B = engine()
    got = B.derive_inputs(chain3r2_owed_chain(closing=closing),
                          {"scope": "[ap:PROG]", "role": "IMPLEMENTER"}, {})
    assert got["permitted"] and got["diagnostics"] == [], got
    if closing == "exit decision":
        assert got["history_status"] == "owed", got


def test_chain3r2_owed_barrier_does_not_hold_a_wave_or_an_existing_program_row():
    # R3: the same for a planned dispatch at the wave above the unit, and for
    # the existing program-scope RESULT the classifier never called
    # advanced-past — the planned check stays no stricter than the
    # classifier's (UnitSpec §6.5).
    B = engine()
    wave = B.derive_inputs(chain3r2_owed_chain(wave=True),
                           {"scope": "[ap:WAVE]", "role": "IMPLEMENTER"}, {})
    assert wave["history_status"] == "owed" and wave["permitted"] and wave["diagnostics"] == [], wave
    existing = B.derive_inputs(chain3r2_owed_chain(root_result=True),
                               {"scope": "[ap:PROG]", "role": "IMPLEMENTER"}, {})
    assert existing["history_status"] == "owed" and existing["permitted"], existing


def test_chain3r2_owed_barrier_holds_the_chain_unit():
    # Control (refused at eabe47f0 and at the new commit, per the WorkOrder):
    # the next whole-unit audit at the unit, a planned row at the unit and the
    # next chain inside the unit stay blocked while the chain owes its FINAL,
    # and the chain's own CONSOLIDATOR stays permitted. (The whole-unit and
    # unit-row holds are round 1's WO-2 item 3, which R3 keeps; they did not
    # exist at a625ae39, so this control is the one expected red in the
    # a625ae39 evidence run — the Conductor's ruling on [ap:JO8FXA]. The
    # sibling-chain hold and the CONSOLIDATOR green predate round 1.)
    B = engine()
    whole = B.derive_inputs(chain3r2_owed_chain(),
                            {"scope": "[ap:UNIT]", "role": "WHOLE_UNIT_AUDITOR"}, {})
    assert whole["history_status"] == "owed" and not whole["permitted"] and whole["diagnostics"] == [], whole
    row = B.derive_inputs(chain3r2_owed_chain(),
                          {"scope": "[ap:UNIT]", "role": "IMPLEMENTER"}, {})
    assert row["history_status"] == "owed" and not row["permitted"], row
    sibling = B.derive_inputs(chain3r2_owed_chain(sibling=True),
                              {"scope": "[ap:CHAIN2]", "role": "IMPLEMENTER"}, {})
    assert sibling["history_status"] == "owed" and not sibling["permitted"], sibling
    consolidator = B.derive_inputs(chain3r2_owed_chain(),
                                   {"scope": "[ap:CHAIN]", "role": "CONSOLIDATOR"}, {})
    assert consolidator["history_status"] == "owed" and consolidator["permitted"], consolidator


def test_chain3r2_owed_barrier_holds_no_earlier_sibling_chain():
    # Control (green at a625ae39, at eabe47f0 and after): an earlier sibling
    # chain inside the same unit is not dispatched past the owed handoff —
    # the classifier's chronology — so its planned dispatch stays permitted.
    # The real walk showed FEJ9TL's earlier chains and this pins it.
    B = engine()
    got = B.derive_inputs(chain3r2_owed_chain(earlier=True),
                          {"scope": "[ap:CHAIN0]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "owed" and got["permitted"] and got["diagnostics"] == [], got


# --- Chain 3 round 2 Leg 2 ([ap:7F81NT]): O1 (prose fidelity-audit docks) and
# O2 (the cross-scope pending barrier), red first at 4e03e0eb. Fixtures copy
# the real records: O1 the Conversation-view prose prompt docks ([ap:3HEZJI],
# [ap:FQVUDN] — a column-0 `session_role:` header, no dispatch block, a
# verdict child carrying the typed gate), O2 the 02:58 sibling-unit shape the
# focused audit's §6 describes. Hand-written YAML keeps unquoted keys real. ---

def chain3r2leg2_prose_verdict(handle, title, parent, verdict, rev):
    """The real verdict-child shape under a prose audit dock ([ap:NLVMWT]):
    its note is the full gate record, typed target the FINAL at some rev."""
    return gate_row(handle, title, parent, [
        "gate_record:",
        "  artifact: Verdict",
        f"  verdict: {verdict}",
        "  role: CONSOLIDATION_AUDITOR",
        "  mode: fidelity",
        f"  target: '[ap:FIN] the U6 FINAL at rev {rev}'",
        f"  target_version: 'rev {rev}'",
        "  halt_flags: []",
    ])


def chain3r2leg2_prose_audited_unit():
    """The real Conversation-view closed-unit shape ([ap:3HEZJI], [ap:FQVUDN],
    with the U06 flow): an accepted unit FINAL followed by TWO fidelity-audit
    docks written as prose prompts — a column-0 `session_role:` header, no
    dispatch block — holding typed verdict children, with the adjudication
    between them and the acceptance last."""
    prose = ("session_role: CONSOLIDATION_AUDITOR\n\n"
             "Target: U6 FINAL [ap:FIN] DRAFT rev 1. Read SPEC AUDITOR [ap:6F5EW9] in fidelity "
             "mode and CONSOLIDATION [ap:VL689Q] review rules. Return one GO or AMEND verdict "
             "beneath this dock with the full gate record; never edit the target, its sources "
             "or the Ledger. Your verdict is not acceptance.\n")
    return [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UNIT]", "Unit U6 · owned edit recovery", "[ap:PROG]"),
        result("[ap:R1]", "[ap:UNIT]"),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · U6 @25c090b2 · conductor", "[ap:UNIT]",
             {"artifact": "Decision", "decision": "U6 is certified.", "target": "[ap:UNIT] U6"}),
        chain3r2_final("[ap:FIN]", "[ap:UNIT]", "[ap:UNIT]", ["[ap:R1]", "[ap:CERT]"], rev=2,
                       evidence=["[ap:CERT]"]),
        node("[ap:FA1]", "📁 Fidelity audit 1 · U6 FINAL rev 1 · one-shot", "[ap:UNIT]", None,
             note=prose),
        chain3r2leg2_prose_verdict("[ap:AMD]", "⚖️ AMEND · fidelity · U6 FINAL @rev 1", "[ap:FA1]",
                                   "AMEND", 1),
        note_row("[ap:ADJ]",
                 "⚖️ DECISION · adjudicate U6 FINAL fidelity AMEND: A1–A2 accepted → rev 2 · on [ap:AMD] · conductor",
                 "[ap:UNIT]",
                 handwritten(["gate_record:", "  artifact: Decision",
                              "  on: '[ap:AMD] Fidelity audit 1 AMEND @rev 1 of the U6 FINAL'",
                              "  decision: 'A1 and A2 are ACCEPTED exactly as written; the consolidator revises to rev 2.'",
                              "  halt_flags: []"]) + "\n" + block({"dispatch": {
                                  "role": "CONSOLIDATOR", "mode": "REVISE",
                                  "target": {"ap": "[ap:FIN]", "version": "rev 1 → rev 2"}}})),
        node("[ap:FA2]", "📁 Fidelity audit 2 · U6 FINAL rev 2 · one-shot · post-revision", "[ap:UNIT]", None,
             note=prose),
        chain3r2leg2_prose_verdict("[ap:GO2]", "⚖️ GO · fidelity · U6 FINAL @rev 2", "[ap:FA2]",
                                   "GO", 2),
        gate_row("[ap:ACC]",
                 "⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:FIN] · cites [ap:GO2] · conductor",
                 "[ap:UNIT]",
                 ["gate_record:", "  artifact: Decision", "  on: '[ap:GO2] fidelity GO @rev 2'",
                  "  target: '[ap:FIN] ⚖️ CONSOLIDATION · FINAL · covers U6 · rev 2'",
                  "  target_version: 'rev 2'",
                  "  decision: 'Accept U6 FINAL [ap:FIN] at rev 2; U6 is closed.'",
                  "  halt_flags: []"]),
    ]


def test_chain3r2leg2_a_prose_fidelity_audit_dock_is_the_finals_lineage():
    # O1 ([ap:7F81NT]; [ap:PWZP5L] §4, §11): a fidelity-audit dock written as a
    # prose prompt (a `session_role` header, no dispatch block) is the FINAL's
    # review lineage, as a dispatch-block fidelity dock already is — read
    # through its verdict child's own typed gate target, its role a typed fact
    # from the session_role header ahead of title words. At 4e03e0eb lineage
    # finds no target and the docks read as activity after the accepted FINAL:
    # all 20 closed-unit findings on Conversation view.
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": chain3r2leg2_prose_audited_unit()},
                          {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "valid" and got["diagnostics"] == [], got
    t = B._Tree({"root": "[ap:PROG]", "nodes": chain3r2leg2_prose_audited_unit()})
    fin = t.resolve("[ap:FIN]")
    assert t.record_role(t.resolve("[ap:FA1]")) == "CONSOLIDATION_AUDITOR"
    assert t.lineage(t.resolve("[ap:FA1]"), fin)
    assert t.lineage(t.resolve("[ap:FA2]"), fin)
    assert t.lineage(t.resolve("[ap:ADJ]"), fin)
    assert t.lineage(t.resolve("[ap:ACC]"), fin)


def test_chain3r2leg2_an_audit_of_something_else_after_the_final_stays_invalid():
    # Control (green at 4e03e0eb and after): the verdict-target route does not
    # launder an audit whose target is implementation-side — an audit of
    # something else after the accepted FINAL is still history_invalid
    # ([ap:IABDLR] §5's row-after-FINAL rule).
    nodes = chain3r2leg2_prose_audited_unit()
    for wrong in ("[ap:AMD]", "[ap:GO2]"):
        verdict = next(n for n in nodes if n["id"] == wrong)
        verdict["note"] = verdict["note"].replace("target: '[ap:FIN]", "target: '[ap:R1] a leg RESULT")
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:UNIT]"}, {})
    assert got["history_status"] == "history_invalid", got
    assert any("activity row follows" in d["message"] for d in got["diagnostics"]), got


def chain3r2leg2_sibling_units(*, pending="gate"):
    """The 02:58 shape ([ap:PWZP5L] §6): two sibling units under the program
    root. U1 carries a pending PREFIX checkpoint — running by its own
    `running_prefix: True` gate stamp (pending="gate"), running by the
    policy's `running_prefix: on` (pending="policy"), or a plain pending
    PREFIX (pending="plain"); U2 is where the next dispatch lands."""
    stamp = {"gate": True, "policy": False, "plain": False}[pending]
    policy = {} if pending != "policy" else {"running_prefix": "on"}
    checkpoint = consolidation("[ap:PK1]", "[ap:UN1]", ["[ap:LEG1]"], status="DRAFT", running=stamp)
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UN1]", "Unit U1 · the parser", "[ap:PROG]"),
             node("[ap:IM1]", "📁 Implementation", "[ap:UN1]"),
             result("[ap:LEG1]", "[ap:IM1]"),
             checkpoint,
             node("[ap:UN2]", "Unit U2 · the writer", "[ap:PROG]")]
    return {"root": "[ap:PROG]", "nodes": nodes}, policy


@pytest.mark.parametrize("pending", ["gate", "policy", "plain"])
def test_chain3r2leg2_a_pending_prefix_in_u1_does_not_hold_a_u2_dispatch(pending):
    # O2 ([ap:7F81NT]; [ap:PWZP5L] §6): a pending PREFIX barrier reaches only
    # its own scope and its children ([ap:IABDLR] §5; a pending running PREFIX
    # only its scope's next PREFIX and FINAL, UnitSpec §6.5). U1's pending
    # running PREFIX must not hold a dispatch in the sibling unit U2 — here
    # U2's own next running PREFIX, the shape the real 02:58 refusal stopped.
    # At 4e03e0eb the ancestor loop extends every barrier kind to later
    # siblings, so the dispatch is refused. The plain pending PREFIX is the
    # same hold on an IMPLEMENTER leg (§5's else face).
    B = engine()
    tree, policy = chain3r2leg2_sibling_units(pending=pending)
    if pending == "plain":
        step = {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}
    else:
        step = {"scope": "[ap:UN2]", "role": "CONSOLIDATOR", "kind": "PREFIX",
                "target": {"ap": "[ap:PK2] U2's next running PREFIX"}}
    got = B.derive_inputs(tree, step, policy)
    assert got["permitted"] and got["diagnostics"] == [], got
    assert got["history_status"] == "pending PREFIX", got


def chain3r2leg2_sibling_units_owed():
    """The same sibling shape with U1 closed instead: CERTIFIED, its FINAL
    still DRAFT — the unit's handoff is owed while U2 dispatches."""
    return {"root": "[ap:PROG]", "nodes": [
        node("[ap:PROG]", "PROGRAM"),
        node("[ap:UN1]", "Unit U1 · the parser", "[ap:PROG]"),
        node("[ap:IM1]", "📁 Implementation", "[ap:UN1]"),
        result("[ap:LEG1]", "[ap:IM1]"),
        node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · U1 @4e03e0eb · conductor", "[ap:UN1]",
             {"artifact": "Decision", "decision": "U1 is certified.", "target": "[ap:UN1] the unit"}),
        node("[ap:FIN]", "⚖️ CONSOLIDATION · DRAFT · FINAL · covers the unit · rev 1 · SYNTHESIZE",
             "[ap:UN1]",
             {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1,
              "status": "DRAFT", "covers": {"scope": "[ap:UN1]", "absorbs": [], "rows": ["[ap:LEG1]", "[ap:CERT]"]},
              "sources": ["[ap:LEG1]", "[ap:CERT]"], "evidence": ["[ap:CERT]"]}),
        node("[ap:UN2]", "Unit U2 · the writer", "[ap:PROG]"),
    ]}


def test_chain3r2leg2_an_owed_barrier_still_holds_a_later_sibling_unit():
    # O2's control (green at 4e03e0eb and after): the later-sibling reach is
    # the OWED barrier's alone — while U1's handoff is owed, a planned
    # dispatch in the sibling unit U2 stays blocked ([ap:IABDLR] §5's
    # advanced-past rule names a dependent unit's first dispatch).
    B = engine()
    got = B.derive_inputs(chain3r2leg2_sibling_units_owed(),
                          {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "owed" and not got["permitted"], got
    assert got["diagnostics"] == [], got
# --- E7PRVF item 2 (a): sealed accounts behind the leading edge -----------------
# An accepted account that another accepted account at the same scope absorbs is
# behind the leading edge: sealed history, never edited, an error there goes to the
# Ledger (CONSOLIDATION §3). Its own findings are reported as history_note, never a
# stop; its span is still checked, and refused, through the absorbing account's
# transitive coverage. The absorption chain's own integrity findings (coverage():
# a wrong covers scope, an unresolvable covers handle, an absorption cycle) are
# history_invalid for every account, wherever the account sits in its scope's
# order: they are part of judging the leading edge's transitive coverage. The
# leading-edge account's own findings keep refusing, and a closed scope's FINAL
# still has to cover its scope.
# [ap:PBK29N] Desk-160 DR-20261205-028 item 2 (a); [ap:FF76ZT] §Handover for item 2;
# WorkOrder [ap:7HAQOY] item 1.

def sealed_prefix_tree(p1_rows, p2_rows, p3_rows=None):
    """A leading-edge PREFIX chain over rows R1..R4, accounts and their acceptance
    DECISIONs appended after the rows (house style): P1, then P2 absorbing P1,
    then an optional P3 absorbing P2. covers.rows choose the shape per test."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             result("[ap:R1]", "[ap:PROG]"),
             result("[ap:R2]", "[ap:PROG]"),
             result("[ap:R3]", "[ap:PROG]"),
             result("[ap:R4]", "[ap:PROG]"),
             consolidation("[ap:P1]", "[ap:PROG]", list(p1_rows)),
             accept("[ap:P1]", "[ap:PROG]"),
             consolidation("[ap:P2]", "[ap:PROG]", list(p2_rows), absorbs=["[ap:P1]"]),
             accept("[ap:P2]", "[ap:PROG]")]
    if p3_rows is not None:
        nodes += [consolidation("[ap:P3]", "[ap:PROG]", list(p3_rows), absorbs=["[ap:P2]"]),
                  accept("[ap:P3]", "[ap:PROG]")]
    nodes += [node("[ap:OWN]", "📁 Chain 1", "[ap:PROG]")]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"], "nodes": nodes}


def test_sealed_absorbed_prefix_own_skip_reads_valid():
    # F5V4YD's shape ([ap:FF76ZT] §Handover for item 2): an absorbed PREFIX whose own
    # span skips R2 that the absorbing, leading-edge PREFIX covers. On main the reader
    # re-judges the absorbed account against today's rows and stops the program; with
    # part (a) the sealed account's finding is a history_note and only the leading
    # edge is validated. [ap:PBK29N] item 2 (a).
    B = engine()
    tree = sealed_prefix_tree(["[ap:R1]", "[ap:R3]"], ["[ap:R1]", "[ap:R2]", "[ap:R3]"])
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]
    notes = [d for d in got["diagnostics"] if d["code"] == "history_note"]
    assert any(d["message"] == "The covers span skips an activity row." and d["scope"] == "[ap:PROG]"
               for d in notes), got["diagnostics"]
    assert not any(d["code"] == "history_invalid" for d in got["diagnostics"]), got["diagnostics"]
    # Derived inputs are exactly the leading-edge account's plus the next uncovered
    # leaf (R4 lies beyond P2's named boundary); the sealed account adds nothing.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:P2]", "[ap:R4]"], got["inputs"]
    assert got["frontier"][0]["prefix"] == "[ap:P2]"
    assert set(got["frontier"][0]["covered"]) == {"[ap:R1]", "[ap:R2]", "[ap:R3]", "[ap:P1]"}


def test_sealed_two_absorbed_prefixes_read_valid():
    # F5V4YD's real shape: two absorbed PREFIXes each skipping the same row (G118XN,
    # via MQDMBT and HZGI5N), repaired only at the leading edge. Both sealed findings
    # come back as history_note; the program reads valid.
    B = engine()
    tree = sealed_prefix_tree(["[ap:R1]", "[ap:R3]"], ["[ap:R1]", "[ap:R3]", "[ap:R4]"],
                              p3_rows=["[ap:R1]", "[ap:R2]", "[ap:R3]", "[ap:R4]"])
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]
    notes = [d for d in got["diagnostics"] if d["code"] == "history_note"]
    assert len(notes) == 2 and all(d["message"] == "The covers span skips an activity row."
                                   for d in notes), got["diagnostics"]
    assert not any(d["code"] == "history_invalid" for d in got["diagnostics"]), got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:P3]"], got["inputs"]
    assert got["frontier"][0]["prefix"] == "[ap:P3]"


def test_sealed_leading_edge_and_absorbed_skip_still_refuse():
    # A row no account speaks for keeps refusing: R2 is skipped by the absorbed PREFIX
    # and by the leading-edge account too. Sealing changes nothing here.
    B = engine()
    tree = sealed_prefix_tree(["[ap:R1]", "[ap:R3]"], ["[ap:R1]", "[ap:R3]", "[ap:R4]"])
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["message"] == "The covers span skips an activity row."
               for d in got["diagnostics"]), got["diagnostics"]


def test_sealed_leading_edge_own_skip_still_refuses():
    # A clean absorbed PREFIX produces no findings at all; the leading-edge account's
    # own skip (R3) refuses, and is never turned into a note.
    B = engine()
    tree = sealed_prefix_tree(["[ap:R1]", "[ap:R2]"], ["[ap:R1]", "[ap:R4]"])
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["message"] == "The covers span skips an activity row."
               for d in got["diagnostics"]), got["diagnostics"]
    assert not any(d["code"] == "history_note" for d in got["diagnostics"]), got["diagnostics"]


def test_sealed_closed_scope_final_must_cover_its_scope():
    # A closed scope's FINAL that skips an activity row of its own scope refuses,
    # whatever later accounts may cover: the FINAL is its scope's leading edge.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             result("[ap:R1]", "[ap:UNIT]"),
             result("[ap:R2]", "[ap:UNIT]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             consolidation("[ap:FINAL]", "[ap:UNIT]", ["[ap:R1]"], kind="FINAL"),
             accept("[ap:FINAL]", "[ap:UNIT]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["message"] == "A FINAL does not cover the whole scope."
               for d in got["diagnostics"]), got["diagnostics"]


def sealed_patch_gate(consolidation_node, **changes):
    """Rewrite fields of one consolidation node's covers gate record. WorkOrder
    [ap:7HAQOY] item 1's fixtures need a covers.scope naming another scope and a
    covers.absorbs naming an unresolvable handle; the shared consolidation helper
    always writes the account's own scope and clean rows."""
    gate = yaml.safe_load(consolidation_node["note"].split("```yaml\n", 1)[1].split("```", 1)[0])
    gate["gate_record"].update(changes)
    consolidation_node["note"] = block(gate)
    return consolidation_node


def test_sealed_leading_edge_wrong_covers_scope_still_refuses():
    # WorkOrder [ap:7HAQOY] item 1 (a), the review's probe E7b: the leading edge,
    # third of three (P1 <- P2 <- P3), names another scope in covers.scope. The
    # absorption chain is what the edge's transitive coverage is built from, so the
    # fault is part of judging the edge wherever the account sits: it refuses, never
    # a note. At 32df0177 the flag leaked into coverage() from the previous account
    # and the tree read valid, the fault a note.
    B = engine()
    p3 = sealed_patch_gate(
        consolidation("[ap:P3]", "[ap:PROG]", ["[ap:R3]"], absorbs=["[ap:P2]"]),
        covers={"scope": "[ap:OWN]", "rows": ["[ap:R3]"], "absorbs": ["[ap:P2]"]})
    nodes = [node("[ap:PROG]", "PROGRAM"),
             result("[ap:R1]", "[ap:PROG]"),
             result("[ap:R2]", "[ap:PROG]"),
             result("[ap:R3]", "[ap:PROG]"),
             consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R1]"]),
             accept("[ap:P1]", "[ap:PROG]"),
             consolidation("[ap:P2]", "[ap:PROG]", ["[ap:R2]"], absorbs=["[ap:P1]"]),
             accept("[ap:P2]", "[ap:PROG]"),
             p3,
             accept("[ap:P3]", "[ap:PROG]"),
             node("[ap:OWN]", "📁 Chain 1", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["code"] == "history_invalid"
               and d["message"] == "The consolidation covers a different scope."
               for d in got["diagnostics"]), got["diagnostics"]


def test_sealed_leading_edge_unresolvable_absorbs_still_refuses():
    # WorkOrder [ap:7HAQOY] item 1 (b), the review's probe E8b: the leading edge,
    # third of three, whose covers.absorbs is [P2, a handle that resolves to no
    # node]. The unresolvable handle is a fault in the chain the edge stands for:
    # it refuses. At 32df0177 the tree read valid, the finding labelled with the
    # previous account's sealed flag.
    B = engine()
    tree = sealed_prefix_tree(["[ap:R1]"], ["[ap:R2]"], p3_rows=["[ap:R3]"])
    p3 = next(n for n in tree["nodes"] if n["id"] == "[ap:P3]")
    sealed_patch_gate(p3, covers={"scope": "[ap:PROG]", "rows": ["[ap:R3]"],
                                  "absorbs": ["[ap:P2]", "[ap:GONE]"]})
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["code"] == "history_invalid"
               and d["message"] == "History handle [ap:GONE] resolves to 0 nodes."
               for d in got["diagnostics"]), got["diagnostics"]


def test_sealed_leading_edge_absorption_cycle_still_refuses():
    # WorkOrder [ap:7HAQOY] item 1 (c), the review's probe E4b: an absorption cycle
    # at the tail of a chain — P0 <- P1, P2 absorbs [P1, P3], P3 absorbs [P2]. The
    # cycle closes inside the leading edge's transitive coverage: it refuses. At
    # 32df0177 every row was delivered as a leaf and the tree read valid, the cycle
    # finding a note.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             result("[ap:R1]", "[ap:PROG]"),
             result("[ap:R2]", "[ap:PROG]"),
             result("[ap:R3]", "[ap:PROG]"),
             result("[ap:R4]", "[ap:PROG]"),
             consolidation("[ap:P0]", "[ap:PROG]", ["[ap:R1]"]),
             accept("[ap:P0]", "[ap:PROG]"),
             consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R2]"], absorbs=["[ap:P0]"]),
             accept("[ap:P1]", "[ap:PROG]"),
             consolidation("[ap:P2]", "[ap:PROG]", ["[ap:R3]"], absorbs=["[ap:P1]", "[ap:P3]"]),
             accept("[ap:P2]", "[ap:PROG]"),
             consolidation("[ap:P3]", "[ap:PROG]", ["[ap:R4]"], absorbs=["[ap:P2]"]),
             accept("[ap:P3]", "[ap:PROG]"),
             node("[ap:OWN]", "📁 Chain 1", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert any(d["code"] == "history_invalid"
               and d["message"] == "A consolidation absorption cycle exists."
               for d in got["diagnostics"]), got["diagnostics"]


# ---------------------------------------------------------------------------
# Chain 4 round 1, Leg 1 · one row kind × status (C4-1 of [ap:4KJOJA]; WorkOrder
# [ap:LWFDUA] WO-2 and WO-5, with Ledger U1-A4-F7 and U1-C3-R2-H1). Everything in
# this block probes the shared status predicate and its consumers; the census
# table pins every canonical title head the four real snapshots carry. The WO-2
# and WO-5 probes were copied from general audit 4's probe files (u1-findings-4,
# u1-adjudication-4) as maintained tests; the H1 shapes are probes_r2's Q2i/Q2j.
# ---------------------------------------------------------------------------


def socket_note(**dispatch):
    """A note that is still only its dispatch — the block `oc.sh step` writes
    into a fresh socket (kind, covers and sources inside it)."""
    return block({"dispatch": dispatch})


def probe_derive(nodes, scope="[ap:OWN]", **assignment):
    B = engine()
    return B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                           {"scope": scope, **assignment}, {})


# Every distinct canonical ⚖️ title head (kind × status prefix) found in the four real
# step programs' snapshots (6MU3WV, FEJ9TL, F5V4YD, KAGHVA — the reconnaissance census
# [ap:5NEYEF] §4 and this leg's census run), plus the recipes' other canonical in-flight
# forms, plus the corpus's non-canonical heads — every shape in the corpus classified on
# purpose. Leg 2 extends this table for exits and authoring.
CENSUS_STATUS_ROWS = [
    # (title, expected kind, expected status, source)
    ("⚖️ DECISION · whole program accepted · Desk-190 acting as the Manager · no automatic seal",
     "DECISION", None, "F5V4YD real title"),
    ("📦 ⚖️ DECISION · enable U18 running PREFIX cadence · three RESULT legs now need one current account",
     "DECISION", None, "6MU3WV archived title: 📦 mark, RESULT only in the interior"),
    ("⚖️ RESULT · Desk card explanations · B1 report leads · Leg 1 · continues · @3acd9161 (base aaa05f95) · contract [ap:IXMNL0]",
     "RESULT", None, "F5V4YD real title"),
    ("⚖️ CONSOLIDATION · accepted · PREFIX through B1 report leads · covers Desk card explanations (design, promotion, B1)",
     "CONSOLIDATION", None, "F5V4YD real title"),
    ("⚖️ GO · R1 @eabe47f0 · focused r1 · VERIFICATION",
     "GO", None, "canonical focused-GO verdict title"),
    ("⚖️ AMEND · fidelity · U6 FINAL @rev 1",
     "AMEND", None, "canonical fidelity-AMEND verdict title"),
    ("⚖️ DISPATCHED · RESULT · stage 0 · contract [ap:SPEC] · a model",
     "RESULT", "DISPATCHED", "6MU3WV: the corpus's one in-flight socket"),
    ("⚖️ PARTIAL · RESULT · interrupted leg",
     "RESULT", "PARTIAL", "RESULT recipe's interrupted form"),
    ("⚖️ DRAFT · RESULT · held leg",
     "RESULT", "DRAFT", "the third canonical status prefix"),
    ("⚖️ DISPATCHED · CONSOLIDATION · PREFIX · covers U1 through Leg 1 · a model",
     "CONSOLIDATION", "DISPATCHED", "CONSOLIDATION §3 socket; audit 4 A3"),
    ("⚖️ PARTIAL · CONSOLIDATION · FINAL · rev 2",
     "CONSOLIDATION", "PARTIAL", "an interrupted consolidation"),
    ("⚖️ Adjudication · U60 · S1",
     None, None, "6MU3WV ×14: no canonical kind word — unplaced by the head"),
    ("🗣️ For the human · ⚖️ DECISION · CONSOLIDATION accepted @rev 2 · on [ap:LUMDJS] · conductor",
     None, None, "human copy: letters before ⚖️ — never an anchored head"),
]


@pytest.mark.parametrize("title, kind, status", [(t, k, s) for t, k, s, _src in CENSUS_STATUS_ROWS],
                         ids=[src for *_x, src in CENSUS_STATUS_ROWS])
def test_census_table_status_axis(title, kind, status):
    # The census guard (C4-1 acceptance): every canonical title head in the corpus,
    # and the recipes' in-flight forms, classified on purpose by the one status
    # predicate — a title head the predicate cannot place is named here, not matched
    # somewhere in a title.
    B = engine()
    tree = B._Tree({"root": "[ap:PROG]", "nodes": [node("[ap:PROG]", "PROGRAM"),
                                                   node("[ap:ROW]", title, "[ap:PROG]")]})
    row = tree.nodes[1]
    got_kind, got_status = tree.record_row(row)
    assert (got_kind, got_status) == (kind, status), (title, got_kind, got_status)
    assert tree.result(row) is (got_kind == "RESULT" and got_status is None)
    assert tree.row_in_flight(row) is (got_kind == "RESULT" and got_status is not None)


@pytest.mark.parametrize("title", [
    "⚖️ DECISION · accept the RESULT from the first leg",
    "⚖️ DECISION · RESULT classification and next assignment",
])
def test_a_decision_that_mentions_result_is_not_a_leaf(title):
    # WO-2 (F3): a DECISION is never a RESULT, whatever words its title carries;
    # an uncovered DECISION at the frontier is neither a leaf nor an input.
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:D1]", title, "[ap:PROG]",
                  {"artifact": "Decision", "decision": "Continue the existing job.",
                   "on": "[ap:R1]"}),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = probe_derive(nodes, "[ap:OWN]")
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"]


def test_result_in_a_decision_gate_only_does_not_retype_the_decision():
    # WO-2's gate-only contrast: the word RESULT in a DECISION's typed ruling
    # never retypes the decision either.
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             node("[ap:D1]", "⚖️ DECISION · continue the existing job", "[ap:PROG]",
                  {"artifact": "Decision", "decision": "The RESULT needs another leg.",
                   "on": "[ap:R1]"}),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = probe_derive(nodes, "[ap:OWN]")
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"]


def test_a_partial_result_is_not_a_completed_frontier_leaf():
    # WO-2 (F3): the RESULT recipe's interrupted form is dispatched work, not a
    # landed row — neither a leaf nor an input.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:INTERRUPTED]", "⚖️ PARTIAL · RESULT · interrupted leg", "[ap:PROG]",
                  {"artifact": "Result", "status": "PARTIAL"}),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = probe_derive(nodes, "[ap:OWN]")
    assert "[ap:INTERRUPTED]" not in [i["ap"] for i in got["inputs"]]


def test_an_in_flight_canonical_socket_above_a_covered_leg_is_not_skipped():
    # WO-2 (F3 (i)), the adjudicator's probe: the RESULT recipe's canonical socket
    # `⚖️ DISPATCHED · RESULT · …` is still in flight when the second leg lands and
    # its running PREFIX covers that completed leg — not a row the span skips.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             node("[ap:A]", "⚖️ DISPATCHED · RESULT · stage 0 · contract [ap:SPEC] · a model", "[ap:IMPL]"),
             result("[ap:B]", "[ap:IMPL]"),
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:B]"], running=True),
             accept("[ap:P1]", "[ap:UNIT]")]
    got = probe_derive(nodes, "[ap:UNIT]", role="IMPLEMENTER")
    assert got["history_status"] == "valid", got["diagnostics"]


def test_an_in_flight_result_socket_after_an_owed_child_is_still_invalid():
    # WO-2's control: an in-flight `⚖️ DISPATCHED · RESULT · …` socket is still
    # dispatched work for the advanced-past check, exactly as a landed RESULT. Since
    # the owed barrier holds only what reads the owed FINAL (DR-20261206-081,
    # [ap:Q0E8CY]), the socket advances past it as a dependent unit's first dispatch;
    # the same unit with no rows is not past it, and a plain leg at the parent beside
    # the owed handoff is not past it either.
    def tree(socket_parent):
        nodes = [node("[ap:PROG]", "PROGRAM"),
                 node("[ap:CHILD]", "📁 Chain 1", "[ap:PROG]"),
                 result("[ap:R1]", "[ap:CHILD]"),
                 node("[ap:EXIT]", "⚖️ DECISION · exit · bound reached", "[ap:CHILD]",
                      {"artifact": "Decision", "decision": "Exit at the chain bound.",
                       "target": "[ap:CHILD]"}),
                 node("[ap:OWN]", "📁 Unit 2 · the next unit", "[ap:PROG]")]
        if socket_parent:
            nodes.append(node("[ap:SOCKET]", "⚖️ DISPATCHED · RESULT · stage 2 · contract [ap:SPEC] · a model",
                              socket_parent))
        return nodes
    got = probe_derive(tree("[ap:OWN]"), "[ap:PROG]", role="IMPLEMENTER")
    assert got["history_status"] == "history_invalid", got
    assert any("advanced past the owed handoff" in d["message"] for d in got["diagnostics"]), got
    for beside in (None, "[ap:PROG]"):
        got = probe_derive(tree(beside), "[ap:PROG]", role="IMPLEMENTER")
        assert got["history_status"] == "owed" and got["diagnostics"] == [], (beside, got)


DISPATCH_SOCKET_NOTE = {
    "role": "CONSOLIDATOR", "kind": "PREFIX", "form": "SYNTHESIZE",
    "covers": {"scope": "[ap:UNIT]", "absorbs": [], "rows": ["[ap:R1]"]},
    "sources": ["[ap:R1]"]}


@pytest.mark.parametrize("policy, expect_permitted", [({}, False), ({"running_prefix": "on"}, True)],
                         ids=["non-running", "running"])
def test_a_dispatched_prefix_socket_is_a_pending_prefix(policy, expect_permitted):
    # WO-5 (A3): IABDLR §5 counts a mid-scope PREFIX as pending while it is
    # DISPATCHED, DRAFT or PARTIAL. CONSOLIDATION §3: the socket is
    # `⚖️ DISPATCHED · CONSOLIDATION · ‹kind› · covers …`, its note the dispatch
    # (kind, covers and sources inside it) until the consolidator fills it — the
    # barrier applies from the moment the socket exists, and a dispatch is never
    # read as an accepted account.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:PSOCK]", "⚖️ DISPATCHED · CONSOLIDATION · PREFIX · covers U1 through Leg 1 · a model",
                  "[ap:IMPL]", None, note=socket_note(**DISPATCH_SOCKET_NOTE))]
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          {"scope": "[ap:UNIT]", "role": "IMPLEMENTER"}, policy)
    assert got["history_status"] == "pending PREFIX", got
    assert got["permitted"] is expect_permitted


def test_a_second_prefix_consolidator_is_refused_while_the_running_prefix_socket_is_dispatched():
    # WO-5's control: with the running PREFIX socket still only its dispatch, a
    # second PREFIX consolidator at that scope is refused.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:PSOCK]", "⚖️ DISPATCHED · CONSOLIDATION · PREFIX · covers U1 through Leg 1 · a model",
                  "[ap:IMPL]", None, note=socket_note(**DISPATCH_SOCKET_NOTE))]
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          {"scope": "[ap:UNIT]", "role": "CONSOLIDATOR", "kind": "PREFIX",
                           "target": {"ap": "[ap:PSOCK2] a new PREFIX socket"}},
                          {"running_prefix": "on"})
    assert got["history_status"] == "pending PREFIX", got
    assert not got["permitted"], got


def running_prefix_units(running=True):
    # probes_r2 Q2d/Q2e/Q2i/Q2j's shape: U1's PREFIX is still a DRAFT checkpoint at
    # its Implementation dock; a child chain holds its own RESULT.
    return [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UN1]", "Unit U1 · the parser", "[ap:PROG]"),
            node("[ap:IM1]", "📁 Implementation", "[ap:UN1]"),
            result("[ap:LEG1]", "[ap:IM1]"),
            node("[ap:CH3]", "📁 Chain 3", "[ap:IM1]"),
            result("[ap:CR1]", "[ap:CH3]"),
            consolidation("[ap:PK1]", "[ap:IM1]", ["[ap:LEG1]"], status="DRAFT", running=running)]


def test_a_pending_running_prefix_holds_only_its_own_scopes_next_prefix_and_final():
    # Ledger U1-C3-R2-H1 (probes_r2 Q2i/Q2j, with the Q2d/Q2e controls): a pending
    # *running* PREFIX holds only its own scope's next PREFIX and FINAL — a child
    # chain's own consolidations are permitted, while the checkpoint's own scope
    # stays held for both.
    for kind in ("PREFIX", "FINAL"):
        child = probe_derive(running_prefix_units(), "[ap:CH3]", role="CONSOLIDATOR", kind=kind,
                             target={"ap": f"[ap:{kind}X] a new socket"})
        assert child["history_status"] == "pending PREFIX", (kind, child)
        assert child["permitted"], (kind, child)
        own = probe_derive(running_prefix_units(), "[ap:UN1]", role="CONSOLIDATOR", kind=kind,
                           target={"ap": f"[ap:{kind}X] a new socket"})
        assert own["history_status"] == "pending PREFIX", (kind, own)
        assert not own["permitted"], (kind, own)


def test_a_pending_plain_prefix_still_holds_a_child_scope():
    # The other half of Ledger U1-C3-R2-H1's exactness: a plain pending PREFIX keeps
    # its "scope or a child" reach — the child chain's consolidation stays held.
    got = probe_derive(running_prefix_units(running=False), "[ap:CH3]", role="CONSOLIDATOR",
                       kind="PREFIX", target={"ap": "[ap:PKX] a new PREFIX socket"})
    assert got["history_status"] == "pending PREFIX", got
    assert not got["permitted"], got


@pytest.mark.parametrize("next_row", ["audit", "decision"])
def test_a_dispatch_past_a_pending_nonrunning_prefix_is_invalid(next_row):
    # Ledger U1-A4-F7: the retrospective pending-PREFIX check counts later audit
    # docks and dispatching DECISIONs as dispatched work, not only landed RESULT
    # rows and scopes.
    nodes = [node("[ap:PROG]", "PROGRAM"), result("[ap:R1]", "[ap:PROG]"),
             consolidation("[ap:PENDING]", "[ap:PROG]", ["[ap:R1]"], status="DRAFT")]
    if next_row == "audit":
        nodes.append(node("[ap:AUDIT]", "📁 Build audit", "[ap:PROG]", None,
                          note=block({"dispatch": {"role": "CLOSURE_AUDITOR",
                                                   "target": {"ap": "[ap:R1]",
                                                              "version": "29210edd"}}})))
    else:
        nodes.append(node("[ap:DECISION]", "⚖️ DECISION · implementation calibration",
                          "[ap:PROG]", None, note=block({"dispatch": {
                              "role": "IMPLEMENTER",
                              "target": {"ap": "[ap:R1]", "version": "29210edd"}}})))
    got = probe_derive(nodes, "[ap:PROG]", role="CONSOLIDATOR", kind="PREFIX",
                       target={"ap": "[ap:PENDING]", "version": "rev 2"})
    assert got["history_status"] == "history_invalid", got
    assert not got["permitted"]
# --- piece 7: Dan's M4 "once frozen" --------------------------------------------
# Once a scope is frozen — its node, or an ancestor through the virtual placement
# model (a moved root's recorded original parent chain, so archived records count:
# the archive cut moves only frozen pages) — carries the #frozen tag, its account
# cannot change: the check reads it and never judges it again. Every finding raised
# while judging inside a frozen scope — its accounts, spans, exit witness, competing
# consolidations, unresolvable handles, at any scope kind (a frozen chain as well as
# a frozen unit) — is a history_note, never a stop; a problem found there goes to the
# Ledger. A frozen scope whose final account is owed lifts its own owed barrier once
# execution has already advanced past it (U17 [ap:PWI0GY]); while nothing has been
# dispatched past it, it stays a barrier. The advancement note names the frozen scope
# and its missing final account in words a Conductor can copy into a Ledger row
# (DR-20261205-111). What stays judged: the leading edge of every open scope exactly
# as before, a parent's "covers a child without its accepted FINAL" in the parent's
# frame, and the absorption chain's integrity for every account. Tags are read from
# the inventory's own name parse of the same snapshot: no kinds store, no new read.
# [ap:9I6ZUZ]; [ap:4KJOJA] §3; Ledger SHA-L1 [ap:SM7WLR].

ONCE_FROZEN_NOTE = "A FINAL does not cover the whole scope."


def once_frozen_fault_unit(frozen):
    """PROGRAM › Unit 1 whose accepted FINAL omits the unit's certification row from
    its covers span (a span fault): optionally the unit page itself is frozen (the
    tag in the name, the inventory's own parse)."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1" + (" #frozen" if frozen else ""), "[ap:PROG]"),
             result("[ap:R1]", "[ap:UNIT]"),
             result("[ap:R2]", "[ap:UNIT]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             consolidation("[ap:FINAL1]", "[ap:UNIT]", ["[ap:R1]", "[ap:R2]"], kind="FINAL"),
             accept("[ap:FINAL1]", "[ap:UNIT]")]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}


def test_once_frozen_unit_final_span_fault_is_a_note_and_reads_valid():
    # A frozen unit whose FINAL has a span fault: the account is read, and its fault
    # goes to the Ledger as a history_note; the program reads valid and permitted.
    B = engine()
    got = B.derive_inputs(once_frozen_fault_unit(frozen=True), assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_note", "[ap:UNIT]", ONCE_FROZEN_NOTE)], got["diagnostics"]


def test_once_frozen_the_same_unit_unfrozen_still_refuses():
    # The identical tree without the tag: the unit's leading edge (its own FINAL is
    # the leading edge of a closed scope) refuses exactly as before, never a note.
    B = engine()
    got = B.derive_inputs(once_frozen_fault_unit(frozen=False), assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_invalid", "[ap:UNIT]", ONCE_FROZEN_NOTE)], got["diagnostics"]


def test_once_frozen_chain_inside_an_open_unit_reports_notes():
    # Reading 1 at chain kind: a frozen chain's own span fault is a Ledger note; the
    # open unit around it stays valid. A frozen chain is judged like a frozen unit.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:CHAIN]", "📁 Chain 1 #frozen", "[ap:UNIT]"),
             result("[ap:CR1]", "[ap:CHAIN]"),
             result("[ap:CR2]", "[ap:CHAIN]"),
             node("[ap:EXIT]", "⚖️ DECISION · exit · bound reached", "[ap:CHAIN]"),
             consolidation("[ap:CFINAL]", "[ap:CHAIN]", ["[ap:CR1]"], kind="FINAL"),
             accept("[ap:CFINAL]", "[ap:CHAIN]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_note", "[ap:CHAIN]", ONCE_FROZEN_NOTE)], got["diagnostics"]


def test_once_frozen_owed_final_advanced_past_is_a_note_and_permitted():
    # Reading 2, U17's shape ([ap:PWI0GY]): a frozen unit owes its FINAL, later units
    # have already run past it. The advancement is a history_note judged in the frozen
    # child's frame, the unit's owed barrier lifts (its reach to the later sibling's
    # dispatch with it), and the program reads valid and permitted. Before this rule
    # the same tree refused with history_invalid at the open parent's frame.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 #frozen", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             node("[ap:UNIT2]", "📁 Unit 2", "[ap:PROG]"),
             result("[ap:R2]", "[ap:UNIT2]"),
             node("[ap:OWN]", "📁 Chain 1", "[ap:UNIT2]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:OWN]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_note", "[ap:PROG]",
          "Frozen scope [ap:UNIT] closed without its final account; execution has moved "
          "past it: record in the Ledger.")], got["diagnostics"]
    # DR-20261205-111: the note is a Ledger row in waiting — it names the frozen
    # scope and says its final account is missing, in copyable words.
    assert all("[ap:UNIT]" in d["message"] and "final account" in d["message"]
               and "record in the Ledger" in d["message"] for d in got["diagnostics"]), \
        got["diagnostics"]
    # The frozen unit contributes nothing to the reading set; the live frontier (U2's
    # leaf) is all that is derived.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R2]"], got["inputs"]


def test_once_frozen_owed_final_with_nothing_dispatched_past_stays_a_barrier():
    # Reading 2's other half: while nothing has been dispatched past a frozen scope's
    # owed FINAL, it stays a barrier — the classifier's owed state, not invalid.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 #frozen", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:UNIT]"), {})
    assert got["history_status"] == "owed" and not got["permitted"], got["diagnostics"]
    assert got["diagnostics"] == [], got["diagnostics"]


def test_once_frozen_open_leading_edge_skip_beside_a_frozen_sibling_still_refuses():
    # The frozen sibling (processed first, its own fault a note) neither launders the
    # open unit's real leading-edge skip nor catches its refusal: the open unit's
    # frame is restored exactly, and the skip refuses as before.
    B = engine()
    frozen_sibling = once_frozen_fault_unit(frozen=True)["nodes"][1:]
    nodes = [node("[ap:PROG]", "PROGRAM"), *frozen_sibling,
             node("[ap:UNIT2]", "📁 Unit 2", "[ap:PROG]"),
             result("[ap:R4]", "[ap:UNIT2]"),
             result("[ap:R5]", "[ap:UNIT2]"),
             result("[ap:R6]", "[ap:UNIT2]"),
             consolidation("[ap:P1]", "[ap:UNIT2]", ["[ap:R4]", "[ap:R6]"]),
             accept("[ap:P1]", "[ap:UNIT2]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert ("history_invalid", "[ap:UNIT2]", "The covers span skips an activity row.") \
        in [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]], got["diagnostics"]
    assert ("history_note", "[ap:UNIT]", ONCE_FROZEN_NOTE) \
        in [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]], got["diagnostics"]


def test_once_frozen_parent_covering_frozen_child_without_final_still_refuses():
    # What stays judged (B.4): a parent account whose covers span names a child
    # without its accepted FINAL refuses in the parent's own frame, even when the
    # child is frozen — with nothing dispatched past it, the child's owed barrier
    # stands too.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             result("[ap:R0]", "[ap:PROG]"),
             node("[ap:UNIT]", "📁 Unit 1 #frozen", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R0]", "[ap:UNIT]"]),
             accept("[ap:P1]", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_invalid", "[ap:PROG]",
          "The covers span contains a child without its accepted FINAL.")], got["diagnostics"]


def test_once_frozen_sha_l1_duplicate_two_finals_note_is_gone():
    # Ledger SHA-L1 ([ap:SM7WLR], probe E5b): an absorbed PREFIX covers a child scope
    # with two accepted FINALs. The child scope's own frame reports the duplicate
    # FINALs once, as history_invalid; the duplicate read from the sealed parent
    # frame adds no second, note-labelled line beside it.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             result("[ap:R0]", "[ap:PROG]"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:EXITP]", "⚖️ DECISION · exit · bound reached", "[ap:PROG]"),
             result("[ap:UR1]", "[ap:UNIT]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             consolidation("[ap:F1]", "[ap:UNIT]", ["[ap:UR1]", "[ap:EXIT]"], kind="FINAL"),
             accept("[ap:F1]", "[ap:UNIT]"),
             consolidation("[ap:F2]", "[ap:UNIT]", ["[ap:UR1]", "[ap:EXIT]"], kind="FINAL"),
             accept("[ap:F2]", "[ap:UNIT]"),
             consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R0]", "[ap:UNIT]"]),
             accept("[ap:P1]", "[ap:PROG]"),
             sealed_patch_gate(
                 consolidation("[ap:P2]", "[ap:PROG]", [], absorbs=["[ap:P1]"], kind="FINAL"),
                 covers={"scope": "[ap:PROG]", "rows": ["[ap:EXITP]"], "absorbs": ["[ap:P1]"]},
                 evidence=["[ap:EXITP]"]),
             accept("[ap:P2]", "[ap:PROG]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:PROG]"), {})
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_invalid", "[ap:UNIT]", "Two accepted FINALs exist in one scope.")], \
        got["diagnostics"]


def test_once_frozen_broken_absorption_chain_inside_a_frozen_scope_is_a_note():
    # The coverage() seam between B.2 and B.4: an unresolvable covers handle inside a
    # frozen scope's absorption chain is a Ledger note, like every finding there; the
    # identical chain at an open scope still refuses for every account ([ap:7HAQOY]
    # item 1 unchanged there). The reconnaissance's probe could not see this seam: it
    # ran on the pin's reader, before item 2 (a) gave coverage() its explicit codes.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             result("[ap:R1]", "[ap:UNIT]"),
             result("[ap:R2]", "[ap:UNIT]"),
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]"]),
             accept("[ap:P1]", "[ap:UNIT]"),
             sealed_patch_gate(
                 consolidation("[ap:P2]", "[ap:UNIT]", ["[ap:R2]"], absorbs=["[ap:P1]"]),
                 covers={"scope": "[ap:UNIT]", "rows": ["[ap:R2]"],
                         "absorbs": ["[ap:P1]", "[ap:GONE]"]}),
             accept("[ap:P2]", "[ap:UNIT]")]

    def tree_with(tag):
        rows = [n for n in nodes]
        rows[1] = node("[ap:UNIT]", "📁 Unit 1" + tag, "[ap:PROG]")
        return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": rows}

    frozen = B.derive_inputs(tree_with(" #frozen"), assignment(scope="[ap:PROG]"), {})
    assert frozen["history_status"] == "valid" and frozen["permitted"], frozen["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in frozen["diagnostics"]] == \
        [("history_note", "[ap:UNIT]", "History handle [ap:GONE] resolves to 0 nodes.")], \
        frozen["diagnostics"]
    unfrozen = B.derive_inputs(tree_with(""), assignment(scope="[ap:PROG]"), {})
    assert unfrozen["history_status"] == "history_invalid" and not unfrozen["permitted"], \
        unfrozen["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in unfrozen["diagnostics"]] == \
        [("history_invalid", "[ap:UNIT]", "History handle [ap:GONE] resolves to 0 nodes.")], \
        unfrozen["diagnostics"]


# ---------------------------------------------------------------------------
# Chain 4 round 1, Leg 2 · exits, authoring at the leading edge, and the
# leading-edge window (C4-2, C4-3 and C4-4 of [ap:4KJOJA]; WorkOrder
# [ap:LWFDUA] WO-4, WO-3 and WO-1, with Ledger U1-A4-F5 and U1-A4-F9).
# The WO-4 and WO-3 probes were copied from general audit 4's probe files
# (u1-adjudication-4, u1-findings-4) as maintained tests; the census table
# extends Leg 1's with every exit-bearing DECISION head and every
# pre-Implementation authoring shape the four real snapshots carry.
# ---------------------------------------------------------------------------


def authoring_unit(extra_pre_impl=(), *, closed=True):
    """A unit whose spec lineage (LOCK) and other authoring-phase records sit
    before its Implementation dock, then one RESULT leg; closed by a
    CERTIFIED DECISION and a SELECT FINAL over that RESULT, or left open (the
    frontier) when closed=False — general audit 4's probe fixture shape."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
             node("[ap:LOCK]", "⚖️ DECISION · tail cut + LOCK · UnitSpec U1 rev 1", "[ap:UNIT]",
                  {"artifact": "Decision", "on": "[ap:SPEC]"}),
             node("[ap:WN]", "📁 Working notes", "[ap:UNIT]"),
             node("[ap:JOB]", "↪ Job 2 · U1 F5: the file lines (series author seat 2)", "[ap:WN]")]
    nodes += list(extra_pre_impl)
    nodes += [node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
              result("[ap:R1]", "[ap:IMPL]"),
              node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]",
                   {"artifact": "Decision", "decision": "CERTIFIED"})]
    if closed:
        nodes.append(consolidation("[ap:FINAL]", "[ap:UNIT]", ["[ap:R1]", "[ap:EXIT]"],
                                   kind="FINAL", form="SELECT",
                                   reads=[{"ap": "[ap:R1]", "how": "note"}]))
    return nodes


AUTHORING_SHAPES = [
    # U60's WEFM9I shape: a test-author correction ruled between spec LOCKs.
    (node("[ap:TA]", "⚖️ DECISION · U1 test author corrects R26's write check as T′ · on [ap:JOB] · Conductor 287 L1",
          "[ap:UNIT]", {"artifact": "Decision", "on": "[ap:JOB] U1 F5 (series author seat 2)",
                        "decision": "The U1 test author makes exactly the four changes F5 lists."}),
     "test-author-correction"),
    # U60's NGYI8Y shape: the typed `on` names the LOCKED spec after a title word.
    (node("[ap:SA]", "⚖️ DECISION · U1 runs as one relay series; a lean new pre-pass seats its series author · Conductor 285 L1",
          "[ap:UNIT]", {"artifact": "Decision",
                        "on": "UnitSpec U1 [ap:SPEC] rev 1 LOCKED by [ap:LOCK]; its §8 relay note (no selection)",
                        "decision": "Run U1 as one relay series; seat its series author."}),
     "series-author-seating"),
    # U25's XA2QSU shape: contract readings confirmed, an acceptance pass granted.
    (node("[ap:CR]", "⚖️ DECISION · confirm the three U1 contract readings and grant acceptance tests pass 2 (T25 on S) · on [ap:JOB] · Conductor 242",
          "[ap:UNIT]", {"artifact": "Decision", "target": "[ap:JOB]",
                        "decision": "Confirm the readings; the test author runs pass 2."}),
     "contract-readings"),
]


@pytest.mark.parametrize("decision, shape", AUTHORING_SHAPES, ids=[s for _d, s in AUTHORING_SHAPES])
def test_pre_implementation_authoring_decisions_are_not_activity_rows(decision, shape):
    B = engine()
    # C4-3 (WO-3, A1), the adjudicator's probe: rulings placed at unit level
    # before the unit's Implementation dock are authoring lineage — placement
    # is the structural fact — never activity rows their accounts must cover.
    # The derivation reads the next unit, whose only predecessor handoff is
    # U1's FINAL; the authoring rows appear in no input and skip no span.
    nodes = authoring_unit([decision]) + [node("[ap:NEXT]", "📁 Unit U2 · next", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:NEXT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"], got["inputs"]


def test_an_open_units_running_prefix_does_not_cover_its_authoring_phase():
    B = engine()
    # C4-3's open-unit shape, copying U60: the spec-phase rulings sit before the
    # Implementation dock, the unit's running PREFIX covers only the landed leg,
    # and the derivation reads valid with the spec and the PREFIX as inputs —
    # the authoring rows are neither skipped rows nor inputs.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
             node("[ap:WN]", "📁 Working notes", "[ap:UNIT]"),
             node("[ap:JOB]", "↪ Job 2 · U1 F5: the file lines (series author seat 2)", "[ap:WN]")]
    nodes += [d for d, _s in AUTHORING_SHAPES]
    nodes += [node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
              result("[ap:R1]", "[ap:IMPL]"),
              consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]"], running=True),
              accept("[ap:P1]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"]
    # The spec is the path artifact; the running PREFIX is the unit frontier's
    # member (the reader's own-scope semantics) — the authoring rows are in
    # neither, and skip no span.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:SPEC]"], got["inputs"]
    unit_frontier = next(f for f in got["frontier"] if f["scope"] == "[ap:UNIT]")
    assert unit_frontier["prefix"] == "[ap:P1]", got["frontier"]


def test_the_authoring_lineage_control_survives_inside_implementation():
    B = engine()
    # WO-3's maintained control, with C4-3's route split made exact: inside the
    # Implementation dock a target citation is the contract (the DECISION stays
    # an activity row its account may cover), while an `on` naming the
    # spec-class artifact anywhere in its value is authoring lineage by the
    # typed route — placement never reaches inside the dock.
    contract_cited = node("[ap:IC]", "⚖️ DECISION · implement §6.5's classifier · conductor", "[ap:IMPL]",
                          {"artifact": "Decision", "target": "[ap:SPEC]",
                           "decision": "Build to the LOCKED spec."})
    on_named = node("[ap:IO]", "⚖️ DECISION · the classifier follows UnitSpec U1 §6.5 · on UnitSpec U1 [ap:SPEC] rev 1 · conductor",
                    "[ap:IMPL]", {"artifact": "Decision",
                                  "on": "UnitSpec U1 [ap:SPEC] rev 1 LOCKED by [ap:SEAL]"})
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
             node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             contract_cited, on_named,
             consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:IC]"], running=True),
             accept("[ap:P1]", "[ap:UNIT]")]
    tree = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    row_ids = [n["id"] for n in tree.rows(tree.resolve("[ap:UNIT]"))]
    assert "[ap:IC]" in row_ids, row_ids  # the contract citation stays activity
    assert "[ap:IO]" not in row_ids, row_ids  # the `on` naming the spec is authoring lineage
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]


INCIDENTAL_EXIT_TITLES = [
    # 6MU3WV [ap:A79G5U] and [ap:3MBBWY], with the unit numbers changed.
    "⚖️ DECISION · U1 S1 gains P5.5 (the 22 Node test files that load m.js, 13 base reds skipped by name, exit 0) and S10 names the Node lane's base reds",
    "⚖️ DECISION · U1 S1's second stop ruled: after the cancelled exit the relay re-ran leg 2's already-credited landing; nothing changed",
]


def test_an_accepted_account_names_a_lifted_authoring_ruling_and_reads_valid():
    # WO-r2-1 ([ap:DR2ULZ], the u04_probe shape; FEJ9TL's [ap:NAC4AJ] and the
    # one engine's [ap:B31ZYM]): the build-opening contract citation sits
    # before the Implementation dock like every other pre-dock ruling — it is
    # authoring lineage by placement, never a row an account's span must
    # cover, whatever its typed `target` names — and an accepted account that
    # names it in covers.rows is not refused for naming it, with the ruling
    # listed or not.
    B = engine()
    build_open = node("[ap:OPEN]", "⚖️ DECISION · open U1's build: four legs P1+P2 · P3 · P4 · P5, then P6 · on [ap:SEAL]",
                      "[ap:UNIT]", {"artifact": "Decision", "target": "[ap:SPEC]",
                                    "target_version": "rev 3 · LOCKED", "on": "[ap:SEAL]"})
    seating = node("[ap:SA]", "⚖️ DECISION · U1 runs as one relay series; a lean new pre-pass seats its series author",
                   "[ap:UNIT]", {"artifact": "Decision",
                                 "on": "UnitSpec U1 [ap:SPEC] rev 1 LOCKED by [ap:SEAL]"})
    base = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
            node("[ap:SPEC]", "UnitSpec · U1 · rev 3 · LOCKED", "[ap:UNIT]"),
            node("[ap:SEAL]", "⚖️ DECISION · tail cut + LOCK · UnitSpec U1 rev 3", "[ap:UNIT]",
                 {"artifact": "Decision", "on": "[ap:SPEC]"}),
            seating, build_open,
            node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
            result("[ap:R1]", "[ap:IMPL]")]
    tree = B._Tree({"root": "[ap:PROG]", "nodes": base})
    row_ids = [n["id"] for n in tree.rows(tree.resolve("[ap:UNIT]"))]
    assert "[ap:OPEN]" not in row_ids and "[ap:SA]" not in row_ids, row_ids
    # The accepted running PREFIX covers the landed leg; it names the lifted
    # ruling or not — both read valid.
    for listed in (["[ap:R1]"], ["[ap:OPEN]", "[ap:R1]"]):
        nodes = base + [consolidation("[ap:P1]", "[ap:UNIT]", listed, running=True),
                        accept("[ap:P1]", "[ap:UNIT]")]
        got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                              assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
        assert got["history_status"] == "valid", (listed, got["diagnostics"])
        assert got["permitted"], (listed, got["diagnostics"])
    # A unit FINAL over the same rows with a certification DECISION for its
    # evidence reads valid too (the probe's FINAL variant), and a successor
    # unit derives from it.
    nodes = base + [node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1]", "[ap:UNIT]",
                         {"artifact": "Decision", "decision": "CERTIFIED"}),
                    node("[ap:UF]", "⚖️ CONSOLIDATION · accepted · FINAL · covers U1 · rev 2 · SYNTHESIZE", "[ap:UNIT]",
                         {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 2,
                          "status": "accepted",
                          "covers": {"scope": "[ap:UNIT]", "absorbs": [],
                                     "rows": ["[ap:OPEN]", "[ap:R1]", "[ap:CERT]"]},
                          "sources": ["[ap:R1]"], "evidence": ["[ap:CERT]"],
                          "accepted": {"by": "C", "decision": "[ap:AUF]", "cites": "none"}}),
                    accept("[ap:UF]", "[ap:UNIT]", version="rev 2"),
                    node("[ap:NEXT]", "📁 Unit U2 · next", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:NEXT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    # A SYNTHESIZE FINAL transmits as its root: the successor reads the handoff,
    # never the closed unit's internals.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:UF]"], got["inputs"]


INCIDENTIAL_EXIT_TITLES = [
    # 6MU3WV [ap:A79G5U] and [ap:3MBBWY], with the unit numbers changed.
    "⚖️ DECISION · U1 S1 gains P5.5 (the 22 Node test files that load m.js, 13 base reds skipped by name, exit 0) and S10 names the Node lane's base reds",
    "⚖️ DECISION · U1 S1's second stop ruled: after the cancelled exit the relay re-ran leg 2's already-credited landing; nothing changed",
]


@pytest.mark.parametrize("title", INCIDENTIAL_EXIT_TITLES, ids=["exit-0", "cancelled-exit"])
def test_an_incidental_exit_word_does_not_close_an_open_unit(title):
    B = engine()
    # C4-2 (WO-4, A2), the adjudicator's probe: an incidental exit word in a
    # DECISION title never states the record's act — the open unit keeps its
    # frontier and stays dispatchable.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:D]", title, "[ap:IMPL]",
                  {"artifact": "Decision", "decision": "Add the piece to the running series."})]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got
    assert got["permitted"]


@pytest.mark.parametrize("title", INCIDENTIAL_EXIT_TITLES, ids=["exit-0-sibling", "cancelled-exit-sibling"])
def test_an_incidental_exit_word_does_not_invalidate_a_parallel_sibling(title):
    B = engine()
    # C4-2's sibling control: the owed barrier's reach never fires on an
    # incidental word — the next unit is dispatched normally.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNITA]", "📁 Unit U1 · open", "[ap:PROG]"),
             node("[ap:IMPLA]", "📁 Implementation · U1", "[ap:UNITA]"),
             result("[ap:R1A]", "[ap:IMPLA]"),
             node("[ap:DA]", title, "[ap:IMPLA]",
                  {"artifact": "Decision", "decision": "Add the piece to the running series."}),
             node("[ap:UNITB]", "📁 Unit U2 · parallel", "[ap:PROG]"),
             result("[ap:RB]", "[ap:UNITB]"),
             node("[ap:OWN]", "📁 Unit U3 · next", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:OWN]", role="IMPLEMENTER"), {})
    assert got["history_status"] != "history_invalid", got["diagnostics"]


@pytest.mark.parametrize("title", [
    "⚖️ DECISION · bound reached",
    "⚖️ DECISION · abandon this chain",
    "⚖️ DECISION · sizing · route the remaining work",
])
def test_a_select_cannot_close_on_an_exit_decision_without_the_word_exit(title):
    B = engine()
    # C4-2 (WO-4, F2), the finder's probe: the SELECT restriction reads the
    # shared exit predicate — an exit DECISION placed as the row before the
    # handoff forces a SYNTHESIZE so the ruling travels, whatever its words.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:CHAIN]", "📁 Chain 1", "[ap:PROG]"),
             result("[ap:R1]", "[ap:CHAIN]"),
             consolidation("[ap:P1]", "[ap:CHAIN]", ["[ap:R1]"], running=True),
             accept("[ap:P1]", "[ap:CHAIN]"),
             node("[ap:EXIT]", title, "[ap:CHAIN]",
                  {"artifact": "Decision", "decision": "Close this chain.",
                   "target": "[ap:CHAIN]"}),
             consolidation("[ap:FINAL]", "[ap:CHAIN]", ["[ap:EXIT]"], kind="FINAL",
                           absorbs=["[ap:P1]"], form="SELECT",
                           reads=[{"ap": "[ap:P1]", "how": "note"}]),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "history_invalid", got["diagnostics"]
    assert any("cannot use SELECT" in d["message"] for d in got["diagnostics"]), got["diagnostics"]


def test_an_in_place_recharter_does_not_close_the_continuing_chain():
    B = engine()
    # C4-2 (WO-4, F4), the finder's probe: an in-place re-charter followed by
    # more work is not an exit (R6 placement) — the chain keeps its frontier.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:CHAIN]", "📁 Chain 1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:CHAIN]"),
             node("[ap:D1]", "⚖️ DECISION · re-charter Chain 1 in place · continue",
                  "[ap:CHAIN]", {"artifact": "Decision",
                                 "decision": "Revise the charter and continue this chain.",
                                 "target": "[ap:CHAIN]"}),
             result("[ap:R2]", "[ap:CHAIN]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:CHAIN]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"]


REAL_CERT_TITLE = ("⚖️ DECISION · U17 CERTIFIED · program split-GO route satisfied "
                   "@c584bfd9 · FINAL owed · conductor 205")  # 6MU3WV [ap:U2PEDW]


def test_a_real_certified_unit_decision_still_exits():
    B = engine()
    # C4-2's positive control, the corpus's real certification head with no
    # typed record at all: the CERTIFIED DECISION witnesses the unit's SELECT
    # FINAL, and an open certified unit reads owed (legal, its handoff next).
    nodes = authoring_unit()
    exit_i = next(i for i, n in enumerate(nodes) if n["id"] == "[ap:EXIT]")
    nodes[exit_i] = node("[ap:EXIT]", REAL_CERT_TITLE, "[ap:UNIT]")
    nodes.append(node("[ap:NEXT]", "📁 Unit U2 · next", "[ap:PROG]"))
    closed = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                             assignment(scope="[ap:NEXT]", role="IMPLEMENTER"), {})
    assert closed["history_status"] == "valid", closed["diagnostics"]
    assert [i["ap"] for i in closed["inputs"]] == ["[ap:R1]"], closed["inputs"]
    open_nodes = authoring_unit(closed=False)
    open_i = next(i for i, n in enumerate(open_nodes) if n["id"] == "[ap:EXIT]")
    open_nodes[open_i] = node("[ap:EXIT]", REAL_CERT_TITLE, "[ap:UNIT]")
    open_nodes.append(node("[ap:NEXT]", "📁 Unit U2 · next", "[ap:PROG]"))
    opened = B.derive_inputs({"root": "[ap:PROG]", "nodes": open_nodes},
                             assignment(scope="[ap:NEXT]", role="IMPLEMENTER"), {})
    assert opened["history_status"] == "owed", opened["diagnostics"]
    assert not opened["permitted"], opened["diagnostics"]


def test_a_select_on_a_go_closed_chain_with_a_cancelled_exit_mention_stays_valid():
    B = engine()
    # C4-2's F2 control: the GO-closed chain's covered DECISION says "the
    # cancelled exit" — an incidental word, not an act — and the SELECT stands.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:CHAIN]", "📁 Chain 1", "[ap:PROG]"),
             result("[ap:R1]", "[ap:CHAIN]"),
             node("[ap:D]", "⚖️ DECISION · U1 S1's second stop ruled: after the cancelled exit the relay re-ran leg 2's landing",
                  "[ap:CHAIN]", {"artifact": "Decision"}),
             node("[ap:AD]", "📁 Audit 1 · focused · @ce8bdffe", "[ap:CHAIN]"),
             go_node("[ap:GO]", "[ap:AD]", "[ap:R1]"),
             select_final("[ap:F1]", "[ap:CHAIN]", ["[ap:R1]", "[ap:D]", "[ap:AD]"], "[ap:R1]", "[ap:GO]"),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"], got["inputs"]


def test_a_later_filled_reserved_socket_is_not_an_older_prefix_omission():
    B = engine()
    # C4-4 (WO-1, F1), the finder's probe: a held socket created before the
    # checkpoint and filled in place afterwards is judged by the activity rows
    # that existed when the PREFIX was accepted — not a skipped row; until a
    # later account covers it, it is an uncovered leaf of the frontier.
    placeholder = node("[ap:RESERVED]", "⚡ QUICK · held later job", "[ap:PROG]",
                       created_at=10, modified_at=10)
    checkpoint = consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R1]"])
    checkpoint.update(created_at=20, modified_at=21)
    nodes = [node("[ap:PROG]", "PROGRAM"), placeholder, result("[ap:R1]", "[ap:PROG]"),
             checkpoint, accept("[ap:P1]", "[ap:PROG]"), node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    before = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert before["history_status"] == "valid", before
    placeholder["name"] = "[ap:RESERVED] ⚖️ RESULT · later job completed"
    placeholder["note"] = block({"gate_record": {"artifact": "Result", "rev": 1}})
    placeholder["modified_at"] = 30
    after = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert after["history_status"] == "valid", after
    assert [i["ap"] for i in after["inputs"]] == ["[ap:P1]", "[ap:RESERVED]"], after["inputs"]


def test_a_prefix_span_skipping_a_row_completed_before_acceptance_is_still_refused():
    B = engine()
    # C4-4's control: the same held socket, completed BEFORE the checkpoint's
    # acceptance clock — the account omitted a completed activity row when it
    # was written, and the refusal stands.
    placeholder = node("[ap:RESERVED]", "[ap:RESERVED] ⚖️ RESULT · completed before the checkpoint",
                       "[ap:PROG]", {"artifact": "Result", "rev": 1},
                       created_at=10, modified_at=15)
    checkpoint = consolidation("[ap:P1]", "[ap:PROG]", ["[ap:R1]"])
    checkpoint.update(created_at=20, modified_at=21)
    nodes = [node("[ap:PROG]", "PROGRAM"), placeholder, result("[ap:R1]", "[ap:PROG]"),
             checkpoint, accept("[ap:P1]", "[ap:PROG]"), node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "history_invalid", got
    assert any("skips an activity row" in d["message"] for d in got["diagnostics"]), got["diagnostics"]


def test_a_final_omitting_a_row_completed_before_its_acceptance_is_still_refused():
    B = engine()
    # C4-4's whole-scope control: the FINAL's acceptance clock is the witness —
    # a row completed before it that the FINAL does not cover is still refused.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:R0]", "⚖️ RESULT · early row · @25c090b2", "[ap:UNIT]",
                  created_at=5, modified_at=5),
             result("[ap:R1]", "[ap:UNIT]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]")]
    final = consolidation("[ap:FINAL]", "[ap:UNIT]", ["[ap:R1]", "[ap:EXIT]"], kind="FINAL",
                          form="SELECT", reads=[{"ap": "[ap:R1]", "how": "note"}])
    final.update(created_at=20, modified_at=21)
    nodes.append(final)
    nodes.append(node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"))
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "history_invalid", got
    assert any("does not cover the whole scope" in d["message"] for d in got["diagnostics"]), \
        got["diagnostics"]


def test_a_final_whose_span_gained_a_row_after_acceptance_stays_valid():
    B = engine()
    # C4-4's FINAL shape: the span gained a completed row after the FINAL's
    # acceptance clock (a held socket filled in place) — not a whole-scope
    # fault; the row is the frontier's uncovered leaf until a later account
    # covers it.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             result("[ap:R1]", "[ap:UNIT]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]")]
    final = consolidation("[ap:FINAL]", "[ap:UNIT]", ["[ap:R1]", "[ap:EXIT]"], kind="FINAL",
                          form="SELECT", reads=[{"ap": "[ap:R1]", "how": "note"}])
    final.update(created_at=20, modified_at=21)
    nodes.append(node("[ap:R2]", "⚖️ RESULT · landed after the acceptance · @25c090b2",
                      "[ap:UNIT]", created_at=30, modified_at=30))
    nodes.append(final)  # the row precedes the FINAL; its landing postdates its clock
    nodes.append(node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]"))
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    # The row is the unit frontier's uncovered leaf until a later account covers
    # it; the closed unit hands its parent the FINAL's SELECT read alone.
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"], got["inputs"]
    unit_frontier = next(f for f in got["frontier"] if f["scope"] == "[ap:UNIT]")
    assert "[ap:R2]" in [leaf["ap"] for leaf in unit_frontier["leaves"]], got["frontier"]


@pytest.mark.parametrize("label", ["S1", "S02", "S120"])
def test_multi_digit_session_scopes_contribute_their_closed_handoff(label):
    B = engine()
    # Ledger U1-A4-F5: `Session S\d+` — two- and three-digit legacy session
    # numbers scope like S1, and their closed handoff reaches the derivation.
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:SESS]", f"📁 Session {label}", "[ap:PROG]"),
             result("[ap:R1]", "[ap:SESS]"),
             node("[ap:EXIT]", "⚖️ DECISION · session CERTIFIED", "[ap:SESS]"),
             consolidation("[ap:FINAL]", "[ap:SESS]", ["[ap:R1]", "[ap:EXIT]"], kind="FINAL",
                           form="SELECT", reads=[{"ap": "[ap:R1]", "how": "note"}]),
             node("[ap:OWN]", "📁 Unit 2", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, assignment(), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:R1]"], got["inputs"]



# The census table, exits: every distinct exit-bearing DECISION head in the four
# real snapshots (6MU3WV, FEJ9TL, F5V4YD, KAGHVA — this leg's census run) with
# its expected reading: the record's own act, and whether it witnesses its
# scope's exit. Exits are by scope kind (WO-r2-2 of [ap:DR2ULZ]): a chain on its
# R6-placed exit DECISION, a unit only on a certification act, a wave only on
# its certification, the program root never — an exit act at a unit, a wave or
# the root is an ordinary row there (the three unit/wave/root rows below). Future
# and negative certification titles (`→ … then CERTIFIED`, `not certified`, a
# CERTIFIED routed after an arrow) and incidental exit words (`exit 0` mid-title,
# `the cancelled exit`) are None on purpose; the in-place re-charter is an
# exit act whose witness R6 placement refuses because execution rows follow it.
CENSUS_EXIT_ROWS = [
    # (id, title, scope title, expected act, expected witness, an execution row follows it)
    ("cert-unit-name", "⚖️ DECISION · U60 Read Aloud upkeep and Starred listening CERTIFIED @bc684f88 · on [ap:HL5IL1] · conductor",
     "📁 Unit U1", "certified", True, False),
    ("cert-unit-first", "⚖️ DECISION · unit CERTIFIED · U07 @61f08508 · conductor 191 · Audit 3 + focused GO + final event",
     "📁 Unit U1", "certified", True, False),
    ("cert-final-owed", "⚖️ DECISION · U17 CERTIFIED · program split-GO route satisfied @c584bfd9 · FINAL owed · conductor 205",
     "📁 Unit U1", "certified", True, False),
    ("cert-on-target", "⚖️ DECISION · unit CERTIFIED · on [ap:C1PM7F] · conductor L1 · config D met @ae1ccd19",
     "📁 Unit U1", "certified", True, False),
    ("cert-bare-commit", "⚖️ DECISION · U09 CERTIFIED @d30a969b · on [ap:BRSTTJ] · conductor 180 · integration delta GO → unit FINAL owed",
     "📁 Unit U1", "certified", True, False),
    ("cert-session", "⚖️ DECISION · session CERTIFIED", "📁 Session S1", "certified", True, False),
    ("cert-wave", "⚖️ DECISION · wave certified · evidence per WAVE row 7", "📁 Wave 1", "certified", True, False),
    ("exit-bound", "⚖️ DECISION · bound reached · non-monotonic, read as a red flag → HALT · the human adjudicated",
     "📁 Chain 1", "exit", True, False),
    ("exit-abandon", "⚖️ DECISION · abandon this chain", "📁 Chain 1", "exit", True, False),
    ("exit-sizing", "⚖️ DECISION · sizing · route the remaining work", "📁 Chain 1", "exit", True, False),
    ("exit-exit-form", "⚖️ DECISION · exit · bound reached", "📁 Chain 1", "exit", True, False),
    ("exit-recharter-in-place", "⚖️ DECISION · re-charter Chain 3: O1 and O2 join round 2 as Leg 2, after Leg 1 · on [ap:55N1NH]",
     "📁 Chain 3", "exit", False, True),
    # WO-r2-2: exit acts at a unit, a wave and the root, and a certification at
    # the root, are ordinary rows — never their scope's exit (exit_probe.py
    # cases A, B and D, and the acceptance's certification case).
    ("unit-sizing-chain-opening", "⚖️ DECISION · sizing · on [ap:AMEND] · WO = 2 items → one CHAIN · bound 6 · conductor L1",
     "📁 Unit U1", "exit", False, False),
    ("wave-recharter", "⚖️ DECISION · re-charter U2 as two units · on [ap:R1] · conductor L1",
     "📁 Wave 1", "exit", False, False),
    ("root-sizing-desk-canonical", "⚖️ DECISION · sizing · post-U04 work → U05 and U06 as two units · on [ap:HKH07P] · Desk-196 under [ap:9CZAZP]",
     "PROGRAM", "exit", False, False),
    ("root-certification", "⚖️ DECISION · unit CERTIFIED · on [ap:C1PM7F] · conductor L1 · config D met",
     "PROGRAM", "certified", False, False),
    ("word-cancelled-exit", "⚖️ DECISION · U28 S1's second stop ruled: after the cancelled exit the relay re-ran leg 2's already-credited landing",
     "📁 Unit U28", None, False, False),
    ("word-exit-0", "⚖️ DECISION · U29 S1 gains P5.5 (the 22 Node test files that load m.js, 13 base reds skipped by name, exit 0)",
     "📁 Unit U29", None, False, False),
    ("word-not-certified", "⚖️ DECISION · U32 not certified on its full event: test fixtures and test pages that load the desktop or phone code",
     "📁 Unit U32", None, False, False),
    ("future-then-certified", "⚖️ DECISION · calibrate the Leg 2 focused GO: U27 certifiable · → publication catch-up Leg 3, then CERTIFIED at its head",
     "📁 Unit U27", None, False, False),
    ("future-arrow-certified", "⚖️ DECISION · U06 Audit 7 GO taken; no sixth chain → U06 integration onto current main fd254255, full event, CERTIFIED",
     "📁 Unit U06", None, False, False),
    ("root-sizing-desk", "⚖️ DECISION · accept Neon native-watch follow-up after U04 · on [ap:8J97Q7] · Desk-194 · sizing before any build",
     "PROGRAM", None, False, False),
    ("root-sizing-include", "⚖️ DECISION · include Neon standing-seat adoption in post-U04 sizing · on [ap:DZ4VWL] · Desk-195",
     "PROGRAM", None, False, False),
]


@pytest.mark.parametrize("title, scope_title, act, witness, followed",
                         [(t, s, a, w, f) for _i, t, s, a, w, f in CENSUS_EXIT_ROWS],
                         ids=[i for i, *_x in CENSUS_EXIT_ROWS])
def test_census_exit_acts(title, scope_title, act, witness, followed):
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM")]
    if scope_title == "PROGRAM":
        scope_id = "[ap:PROG]"
    else:
        scope_id = "[ap:SCOPE]"
        nodes.append(node("[ap:SCOPE]", scope_title, "[ap:PROG]"))
    nodes.append(node("[ap:D]", title, scope_id))
    if followed:  # an execution row after the DECISION: R6 placement refuses it
        nodes.append(result("[ap:R1]", scope_id))
    tree = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    row = tree.nodes[-2] if followed else tree.nodes[-1]
    assert tree.exit_decision(row) == act, (title, tree.exit_decision(row))
    history = B._History(tree, {}, {})
    scope = tree.root if scope_title == "PROGRAM" else tree.nodes[1]
    assert history.exit_witness(row, scope) is witness, (title, witness)


# The census table, authoring — rebuilt from the real records (WO-r2-1
# acceptance 3 of [ap:DR2ULZ]): every pre-Implementation unit-level DECISION in
# the four real snapshots (6MU3WV, FEJ9TL, F5V4YD, KAGHVA), each with its real
# title and the real typed `on` / `target` / `target_version` read from the
# indented `gate_record` fields (the census script `census_authoring.py` reads
# them through the reader's own gate parser), asserting the round's reading:
# never a row an account's span must cover, whatever its typed facts name —
# including the build-opening contract citations ([ap:NAC4AJ], [ap:PMDZD7])
# and the one engine's U04 spec revision ([ap:B31ZYM], the 39b34e24
# exception's own record). Backing nodes below carry the real spec titles the
# `target` values name, so the typed routes resolve as they do in the
# snapshots. The Implementation-dock controls stay activity: the contract
# citation in `target`, and a ruling whose edges name no spec at all.
CENSUS_SPEC_BACKING = [
    # (handle, the real title the record's typed target names in its snapshot)
    ("[ap:2UPBBM]", "Spec · Program Core paused state · rev 2 · LOCKED"),
    ("[ap:06TT8A]", "UnitSpec · Program Core waits, milestones and shape · rev 3 · LOCKED"),
    ("[ap:GPD1Z1]", "UnitSpec · U1 · the Conductor's bookkeeping by script · rev 3 · LOCKED"),
    ("[ap:1AJIEE]", "UnitSpec · U3 · forks and the minimal base · rev 3 · LOCKED"),
    ("[ap:7RTAGW]", "UnitSpec · U60 · Read Aloud upkeep and Starred listening · rev 3 · LOCKED"),
]

CENSUS_AUTHORING_ROWS = [
    # (id, real title, real typed gate facts, placed before the dock, never a row)
    # --- KAGHVA · U03 ---
    ("u03-pause-preconditions", "⚖️ DECISION · U03 pause preconditions · on [ap:2UPBBM] · conductor · done may pause; sealed, left, unreadable or working may not",
     {"target": "[ap:2UPBBM]", "target_version": "rev 0 precondition question"}, True, True),
    ("u03-tail-cut-lock", "⚖️ DECISION · tail cut + LOCK at rev 1 · cites [ap:2UPBBM] rev 1 (acceptor read; no audit, Dan [ap:P0HFP0]) · conductor · U03 Program Core paused state",
     {"target": "[ap:2UPBBM]", "target_version": "rev 1"}, True, True),
    # --- KAGHVA · U04 ---
    ("u04-seam-settled", "⚖️ DECISION · U04 seam settled for authoring · on [ap:HOVHQ1] · conductor · durable stop in the card, activity unchanged, canonical writer named",
     {"target": "[ap:HOVHQ1]"}, True, True),
    ("u04-revise-rev1", "⚖️ DECISION · revise U04 rev 1 · on [ap:06TT8A] · conductor · preserve full-program new-question and coverage endings",
     {"target": "[ap:06TT8A]", "target_version": "rev 1"}, True, True),
    ("u04-tail-cut-lock-rev2", "⚖️ DECISION · tail cut + LOCK at rev 2 · cites [ap:06TT8A] rev 2 (acceptor's applied-diff read; no audit, Dan [ap:P0HFP0]) · conductor · with U04's build plan",
     {"target": "[ap:06TT8A]", "target_version": "rev 2"}, True, True),
    ("u04-revise-rev2-rev3", "⚖️ DECISION · revise U04 rev 2 → rev 3 · on [ap:LH3KNH] · conductor L1 · anchors, milestone evidence identity and first reconciliation",
     {"target": "[ap:06TT8A]", "target_version": "rev 2"}, True, True),
    # --- FEJ9TL · U1 ---
    ("u1-accept-a1-a4", "⚖️ DECISION · accept A1–A4, fold in F4 as A5 · → rev 2 · on [ap:X4YS3E] · conductor · every change inside the plan's Program 1 row; adjudicator conf high",
     {"on": "[ap:X4YS3E]", "target": "[ap:GPD1Z1]", "target_version": "rev 1"}, True, True),
    ("u1-accept-a7", "⚖️ DECISION · accept A7, fold in O1(ii) as A8 · → rev 3, then a tail cut on a hand-checked diff · on [ap:F93W78] · conductor L1 · confidence judgment (conf: medium) · editorial, the plan's §3.2 item 7",
     {"on": "[ap:F93W78]", "target": "[ap:GPD1Z1]", "target_version": "rev 2"}, True, True),
    ("u1-tail-cut-lock-rev3", "⚖️ DECISION · tail cut · LOCK at rev 3 · on [ap:G6HWZV] · conductor L1 · the acceptor verified the applied diffs · editorial only · cites [ap:F93W78]",
     {"on": "[ap:G6HWZV]", "target": "[ap:GPD1Z1]", "target_version": "rev 3"}, True, True),
    ("u1-open-build", "⚖️ DECISION · open U1's build: four legs P1+P2 · P3 · P4 · P5, then P6 · on [ap:IVTF89] · conductor · one Sol xhigh line on prompts the Conductor writes (allocator advice); one worktree; each gate merged to main",
     {"on": "[ap:IVTF89]", "target": "[ap:GPD1Z1]", "target_version": "rev 3 · LOCKED"}, True, True),
    # --- FEJ9TL · U2 ---
    ("u2-accept-a1-a4", "⚖️ DECISION · accept A1–A4, F5 as a consistency edit · → rev 3 · on [ap:89GL85] · Inbox-050 under [ap:9YT8P2] · absent fork field is U3's",
     None, True, True),
    ("u2-lock-rev3", "⚖️ DECISION · LOCK at rev 3 · on [ap:YTGG90] · Inbox-050 under [ap:77Z2U6] · cites [ap:M3ZV3R]",
     None, True, True),
    # --- FEJ9TL · U4 ---
    ("u4-defer-rs-27", "⚖️ DECISION · defer RS-27 · on [ap:FPB305] · Manager-Session-347 under [ap:77Z2U6] · U4 does not change check_due",
     None, True, True),
    ("u4-lock-rev1", "⚖️ DECISION · LOCK at rev 1 · on [ap:FPB305] · Inbox-050 under [ap:DMAEQD] · cites [ap:UBBZJ2]",
     None, True, True),
    # --- FEJ9TL · U3 ---
    ("u3-accept-the-amend", "⚖️ DECISION · accept the amend · → rev 3 · on [ap:2XH77D] · conductor L1 · high-confidence exception (conf: high)",
     None, True, True),
    ("u3-lock-rev3", "⚖️ DECISION · LOCK at rev 3 · on [ap:1AJIEE] · Manager-Session-348 · cites [ap:E6N11M]",
     None, True, True),
    ("u3-open-build", "⚖️ DECISION · open U3's build · Leg 1 is P1 · on [ap:G43DN2] · conductor · leftovers and the resident-set choice ride P1",
     {"on": "[ap:G43DN2]", "target": "[ap:1AJIEE]", "target_version": "rev 3 · LOCKED"}, True, True),
    # --- 6MU3WV · U60 ---
    ("u60-tail-cut-lock-rev1", "⚖️ DECISION · tail cut + LOCK · UnitSpec U60 rev 1 · Conductor 285 L1 · acceptor's read of spec, rows and trace; no open fundamental cell",
     {"on": "[ap:7RTAGW] rev 1 DRAFT (fork cc-3df3038c of [ap:3TGH2K], RESUME of the cc-0d393480 PARTIAL), register [ap:BJWU92] rev 1, trace [ap:7YY540] rev 1",
      "target": "[ap:7RTAGW] UnitSpec U60 rev 1"}, True, True),
    ("u60-series-author-seating", "⚖️ DECISION · U60 runs as one relay series on DeepSeek legs; a lean new pre-pass seats its series author · Conductor 285 L1 · speed-up [ap:611CZL]",
     {"on": "UnitSpec U60 [ap:7RTAGW] rev 1 LOCKED by [ap:S1M6X3]; its §8 relay note (no selection)"}, True, True),
    ("u60-revise-rev1-rev2", "⚖️ DECISION · REVISE UnitSpec U60 rev 1 → rev 2: accept the pre-pass's C1–C14 source corrections · on [ap:Y1P3NX] · Conductor 285 L1 · reviser: the series author",
     {"on": "[ap:Y1P3NX] ## Result · What the reads contradict in the UnitSpec, C1–C14 and the README below/more note (read live at main 6557f8b7)",
      "target": "[ap:7RTAGW] UnitSpec U60 rev 1 LOCKED ([ap:S1M6X3])"}, True, True),
    ("u60-tail-cut-lock-rev2", "⚖️ DECISION · tail cut + LOCK · UnitSpec U60 rev 2 · Conductor 286 L1 · acceptor's read of the C1–C14 revision; rows and trace unchanged; no open fundamental cell",
     {"on": "[ap:7RTAGW] rev 2 DRAFT by series author fork cc-2df25f2e ([ap:KRA4OZ] Result turn 1), contract [ap:WLXSEC]; register [ap:BJWU92] rev 1 and trace [ap:7YY540] rev 1 unchanged",
      "target": "[ap:7RTAGW] UnitSpec U60 rev 2"}, True, True),
    ("u60-test-author-correction", "⚖️ DECISION · U60 test author corrects R26's own-Unstar write check as T′ · on [ap:NXE71H] · Conductor 287 L1 · the check expects a flat body the real marks client never posts",
     {"on": "[ap:NXE71H] U60 F5 (series author seat 2): file lines at T f3399fc6 — read-aloud.test.cjs matches, run_browser_checks.py matches, starred-listening.html differs in R26 only"}, True, True),
    ("u60-revise-rev2-rev3", "⚖️ DECISION · REVISE UnitSpec U60 rev 2 → rev 3: the batched amendments A1–A4 and the readiness answers · on [ap:US0NMO] · Conductor 288 L1 · reviser: the series author (seat 3)",
     {"on": "[ap:US0NMO] U60 S1 readiness reading: READINESS · pieces 8 · yes 6 · unsure 1 · no 1 · cannot paraphrase 0 · tests read 32 · tests differing 1"}, True, True),
    ("u60-tail-cut-lock-rev3", "⚖️ DECISION · tail cut + LOCK · UnitSpec U60 rev 3 · Conductor 288 L1 · acceptor's read of the A1–A4 + readiness revision; tests, rows and trace unchanged; no open fundamental cell",
     {"on": "[ap:7RTAGW] rev 3 DRAFT by series author seat 3 (Jobs [ap:L3DDGU] and [ap:KDRHQU] of [ap:KRA4OZ]), contract [ap:EPZC58]; readings [ap:US0NMO] and [ap:ZOREJH], both with the author's Dispositions; acceptance files at T f3399fc6 unchanged",
      "target": "[ap:7RTAGW] UnitSpec U60 rev 3"}, True, True),
    # --- 6MU3WV · U25 ---
    ("u25-contract-readings", "📦 ⚖️ DECISION · confirm the three U25 contract readings and grant acceptance tests pass 2 (T25 on S) · on [ap:SFTWMX] · Conductor 242",
     {"target": "[ap:UPD1P1]", "target_version": "pass 1 at T 5c2bd99d with Dispositions by [ap:SFTWMX]"}, True, True),
    # --- the Implementation-dock controls (kept rows) ---
    ("control-target-citation", "⚖️ DECISION · open the build · conductor · the spec is the contract",
     {"target": "[ap:SPEC]"}, False, False),
    ("control-plain-ruling", "⚖️ DECISION · implementation calibration · on [ap:JOB] · conductor",
     {"on": "[ap:JOB]"}, False, False),
]


@pytest.mark.parametrize("title, gate, pre_impl, lifted",
                         [(t, g, p, l) for _i, t, g, p, l in CENSUS_AUTHORING_ROWS],
                         ids=[i for i, *_x in CENSUS_AUTHORING_ROWS])
def test_census_authoring_shapes(title, gate, pre_impl, lifted):
    B = engine()
    decision = node("[ap:D]", title, "[ap:UNIT]", gate)
    backing = [node(h, spec_title, "[ap:UNIT]") for h, spec_title in CENSUS_SPEC_BACKING]
    nodes = authoring_unit([decision] + backing if pre_impl else backing)
    if not pre_impl:  # the control rows sit inside the Implementation dock
        impl_i = next(i for i, n in enumerate(nodes) if n["id"] == "[ap:IMPL]")
        decision["parent"] = "[ap:IMPL]"
        nodes.insert(impl_i + 2, decision)  # after the dock's RESULT leg
    tree = B._Tree({"root": "[ap:PROG]", "nodes": nodes})
    row_ids = [n["id"] for n in tree.rows(tree.resolve("[ap:UNIT]"))]
    assert ("[ap:D]" in row_ids) is not lifted, (title, lifted, row_ids)
    if not lifted:  # a kept control row may be covered: its account reads valid
        nodes = [node("[ap:PROG]", "PROGRAM"),
                 node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
                 node("[ap:SPEC]", "UnitSpec · U1 · rev 1 · LOCKED", "[ap:UNIT]"),
                 node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
                 result("[ap:R1]", "[ap:IMPL]")]
        decision["parent"] = "[ap:IMPL]"
        nodes.insert(5, decision)  # after the dock's RESULT leg
        nodes += [consolidation("[ap:P1]", "[ap:UNIT]", ["[ap:R1]", "[ap:D]"], running=True),
                  accept("[ap:P1]", "[ap:UNIT]")]
        got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                              assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
        assert got["history_status"] == "valid", got["diagnostics"]
# --- piece 7 round 2: a frozen scope's SELECT FINAL is never judged from an open frame ---
# WorkOrder [ap:PXZX3O] item 1, discharging the focused review's F1 ([ap:GWJB6N]): reads()
# labels its findings as if the frame were the account's own scope's frozen state —
# self.frozen or self.is_frozen(scope) — restored before it returns. The two re-read sites
# (scope()'s child loop, validate_consolidation's SELECT branch) pass the child scope as
# `scope`, so a frozen chain's accepted SELECT FINAL judged again from an open parent
# reports its read-level findings as history_note exactly as the chain's own frame did,
# never a second refusal over finished history ([ap:9I6ZUZ]); an unfrozen scope's account
# keeps today's label — history_invalid at an open scope, the sealed rule ([ap:7HAQOY])
# untouched. Reference shapes: the review's p7probes.py select_child (E5a–E5d) and
# p7probe_e5e.py (E5e), read only.

SELECT_READS_NOTE = "A SELECT must transmit all of at most two leaves."
REPORT_DETAIL_NOTE = "A SELECT loses a leaf's report-detail subtree."
DEAD_HANDLE_NOTE = "History handle [ap:GONE] resolves to 0 nodes."
NORMALIZED_NOTE = "A SELECT omits, chooses or reorders a normalized leaf."


def frozen_select_chain(reads, n_results=3, chain_tag=" #frozen"):
    """PROG › open Unit 1 › Chain 1 (#frozen by default) holding RESULT rows, a focused GO
    verdict node as its exit witness, and an accepted SELECT FINAL covering them whose
    `reads` is `reads` — the review's probe select_child shape (p7probes.py E5a–E5d)."""
    rows = [f"[ap:CR{i}]" for i in range(1, n_results + 1)]
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:CHAIN]", "📁 Chain 1" + chain_tag, "[ap:UNIT]"),
             *[result(r, "[ap:CHAIN]") for r in rows],
             node("[ap:EXIT]", "⚖️ GO · focused r1", "[ap:CHAIN]", {"artifact": "Verdict", "verdict": "GO"}),
             consolidation("[ap:CFINAL]", "[ap:CHAIN]", rows, kind="FINAL", form="SELECT", reads=reads)]
    return {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes}


def test_once_frozen_r2_frozen_chain_three_reads_read_from_open_unit_are_notes():
    # (a) The child-loop site: a frozen chain's accepted SELECT FINAL names three leaves.
    # Its own frame records the finding as a history_note; the open unit's re-read of the
    # same FINAL (scope()'s child loop) must not raise it again as history_invalid.
    B = engine()
    got = B.derive_inputs(frozen_select_chain(["[ap:CR1]", "[ap:CR2]", "[ap:CR3]"]),
                          assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_note", "[ap:CHAIN]", SELECT_READS_NOTE),
         ("history_note", "[ap:CHAIN]", SELECT_READS_NOTE)], got["diagnostics"]


def test_once_frozen_r2_frozen_chain_dead_read_handle_from_open_unit_is_a_note():
    # (b) The child-loop site with a read handle that resolves to nothing: the chain's own
    # frame notes the dead handle and the normalized-leaf mismatch it causes; the open
    # unit's re-read must note the dead handle too, never refuse over it.
    B = engine()
    got = B.derive_inputs(frozen_select_chain(["[ap:CR1]", "[ap:GONE]"], n_results=1),
                          assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_note", "[ap:CHAIN]", DEAD_HANDLE_NOTE),
         ("history_note", "[ap:CHAIN]", NORMALIZED_NOTE),
         ("history_note", "[ap:CHAIN]", DEAD_HANDLE_NOTE)], got["diagnostics"]


def test_once_frozen_r2_select_branch_site_reports_notes_for_the_frozen_chain():
    # (c) The SELECT-branch site (probe E5e): an open unit closed by its own accepted
    # SELECT FINAL whose covers names the frozen chain and the unit's CERTIFIED exit
    # witness; the chain's SELECT reads its leaf as how: note although the leaf has a
    # report-detail child. The chain's own frame notes the subtree loss; the unit's two
    # re-reads (the expected loop and scope()'s child loop) must be notes as well, so no
    # history_invalid names the frozen chain. The unit's own SELECT reads the same leaf
    # as how: subtree and stays clean.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:CHAIN]", "📁 Chain 1 #frozen", "[ap:UNIT]"),
             result("[ap:CR1]", "[ap:CHAIN]", children=True),
             node("[ap:CRD]", "register detail", "[ap:CR1]"),
             node("[ap:EXIT]", "⚖️ GO · focused r1", "[ap:CHAIN]", {"artifact": "Verdict", "verdict": "GO"}),
             consolidation("[ap:CFINAL]", "[ap:CHAIN]", ["[ap:CR1]"], kind="FINAL", form="SELECT",
                           reads=[{"ap": "[ap:CR1]", "how": "note"}]),
             accept("[ap:CFINAL]", "[ap:CHAIN]"),
             node("[ap:UEXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             sealed_patch_gate(
                 consolidation("[ap:UFINAL]", "[ap:UNIT]", ["[ap:CHAIN]", "[ap:UEXIT]"], kind="FINAL",
                               form="SELECT", reads=[{"ap": "[ap:CR1]", "how": "subtree"}]),
                 evidence=["[ap:UEXIT]"]),
             accept("[ap:UFINAL]", "[ap:UNIT]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "scope_path": ["[ap:PROG]"], "nodes": nodes},
                          assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    codes = [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]]
    assert not any(code == "history_invalid" and scope == "[ap:CHAIN]" for code, scope, _m in codes), codes
    assert codes == [("history_note", "[ap:CHAIN]", REPORT_DETAIL_NOTE),
                     ("history_note", "[ap:CHAIN]", REPORT_DETAIL_NOTE),
                     ("history_note", "[ap:CHAIN]", REPORT_DETAIL_NOTE)], codes


def test_once_frozen_r2_control_the_same_chain_unfrozen_still_refuses():
    # Control: the identical three-reads SELECT with no #frozen tag anywhere refuses
    # today, from both frames, and must keep refusing — the fix quieted nothing here.
    B = engine()
    got = B.derive_inputs(frozen_select_chain(["[ap:CR1]", "[ap:CR2]", "[ap:CR3]"], chain_tag=""),
                          assignment(scope="[ap:PROG]"), {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
    assert [(d["code"], d["scope"], d["message"]) for d in got["diagnostics"]] == \
        [("history_invalid", "[ap:CHAIN]", SELECT_READS_NOTE),
         ("history_invalid", "[ap:CHAIN]", SELECT_READS_NOTE)], got["diagnostics"]


def test_once_frozen_r2_control_clean_frozen_chain_contributes_its_two_leaves():
    # Control: a frozen chain whose SELECT is clean (exactly two reads) is read, not
    # judged: valid and permitted, no diagnostics anywhere, and its two leaves stand in
    # the derived inputs of the walk at the open parent's working chain unchanged (the
    # parent's scope cache carries them up; the owed-final test's tree shape).
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1", "[ap:PROG]"),
             node("[ap:CHAIN]", "📁 Chain 1 #frozen", "[ap:UNIT]"),
             result("[ap:CR1]", "[ap:CHAIN]"),
             result("[ap:CR2]", "[ap:CHAIN]"),
             node("[ap:EXIT]", "⚖️ GO · focused r1", "[ap:CHAIN]", {"artifact": "Verdict", "verdict": "GO"}),
             consolidation("[ap:CFINAL]", "[ap:CHAIN]", ["[ap:CR1]", "[ap:CR2]"], kind="FINAL", form="SELECT",
                           reads=["[ap:CR1]", "[ap:CR2]"]),
             accept("[ap:CFINAL]", "[ap:CHAIN]"),
             node("[ap:OWN]", "📁 Chain 2", "[ap:UNIT]")]
    tree = {"root": "[ap:PROG]", "scope_path": ["[ap:PROG]", "[ap:UNIT]", "[ap:OWN]"], "nodes": nodes}
    got = B.derive_inputs(tree, assignment(scope="[ap:OWN]"), {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert got["diagnostics"] == [], got["diagnostics"]
    assert [i["ap"] for i in got["inputs"]] == ["[ap:CR1]", "[ap:CR2]"], got["inputs"]
    assert [i["how"] for i in got["inputs"]] == ["note", "note"], got["inputs"]


# ---------------------------------------------------------------------------
# Chain 4 round 2 (WorkOrder [ap:DR2ULZ]): exits by scope kind, the authoring
# placement without the 39b34e24 exception, and consolidation sockets whose
# kind does not depend on where its dispatch writes it. The audit's probes
# (u04_probe.py, exit_probe.py, handoff_lineage_probe.py, light_prefix_probe.py,
# authoring_probe.py in cost-plan-043/chain4-r1-focused/) are the acceptance
# shapes; these maintained tests pin them.
# ---------------------------------------------------------------------------


def test_a_root_sizing_ruling_never_owes_the_program():
    # WO-r2-2 acceptance 1 (exit_probe.py case A, KAGHVA's real root): one Desk
    # ruling in the DECISION block's canonical sizing form at the program root
    # never makes the root owed — no title, act, typed ruling or GO closes the
    # root — and an implementer at its open unit stays permitted.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U04 · open", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U04", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:SIZE]", "⚖️ DECISION · sizing · post-U04 work → U05 and U06 as two units "
                               "· on [ap:HKH07P] · Desk-196 under [ap:9CZAZP]", "[ap:PROG]",
                  {"artifact": "Decision", "on": "[ap:HKH07P]", "verdict": "DECISION"})]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


def test_a_units_chain_opening_sizing_decision_does_not_close_the_unit():
    # WO-r2-2 acceptance 2 (exit_probe.py cases B and C): a unit whose
    # Implementation dock ends in the canonical chain-opening sizing DECISION,
    # before any chain dock exists, is not owed; with the chain dock after it,
    # the same. An exit act at a unit is an ordinary row there.
    B = engine()
    for label, chain_dock in (("before the chain dock", False), ("with the chain dock after", True)):
        nodes = [node("[ap:PROG]", "PROGRAM"),
                 node("[ap:UNIT]", "📁 Unit U1 · a unit", "[ap:PROG]"),
                 node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
                 result("[ap:R1]", "[ap:IMPL]"),
                 node("[ap:A1]", "📁 Audit 1 · whole-unit · early", "[ap:IMPL]"),
                 node("[ap:AM1]", "⚖️ AMEND · @25c090b2 · ↑2 ↓0 · conf: high", "[ap:A1]",
                      {"artifact": "Verdict", "verdict": "AMEND", "target": "[ap:R1]"}),
                 node("[ap:SZ]", "⚖️ DECISION · sizing · on [ap:AM1] · WO = 2 items → one CHAIN "
                                 "· bound 6 · conductor L1", "[ap:IMPL]",
                      {"artifact": "Decision", "on": "[ap:AM1]"})]
        if chain_dock:
            nodes.append(node("[ap:CH1]", "📁 Chain 1", "[ap:IMPL]"))
        got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                              assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
        assert got["history_status"] == "valid", (label, got["diagnostics"])
        assert got["permitted"], (label, got["diagnostics"])


def test_a_wave_recharter_ruling_does_not_close_the_wave():
    # WO-r2-2 acceptance 3 (exit_probe.py case D): a wave whose last row is a
    # `re-charter` ruling is not owed — an exit act at a wave is an ordinary
    # row; only its certification closes it.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:WAVE]", "📁 Wave 1", "[ap:PROG]"),
             node("[ap:U1]", "📁 Unit U1 · open", "[ap:WAVE]"),
             result("[ap:R1]", "[ap:U1]"),
             node("[ap:RECH]", "⚖️ DECISION · re-charter U2 as two units · on [ap:R1] · conductor L1",
                  "[ap:WAVE]", {"artifact": "Decision", "on": "[ap:R1]"})]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:U1]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


def test_a_certification_decision_at_the_root_owes_nothing():
    # WO-r2-2 acceptance 4: a unit's certification DECISION placed at the
    # program root is an ordinary row there; the root is never owed, and the
    # implementer at the open unit is permitted.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · on [ap:R1] · conductor L1", "[ap:PROG]",
                  {"artifact": "Decision", "on": "[ap:R1]"})]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


def test_an_exit_closed_chain_owes_its_final_and_refuses_a_select():
    # WO-r2-2 acceptance 5 controls: a chain closed by an R6-placed `bound
    # reached` DECISION still reads owed, and its accepted SELECT FINAL still
    # refuses — the kind rule narrows what exits, never the barriers the
    # Toolkit requires.
    B = engine()
    rows = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
            node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
            node("[ap:CH1]", "📁 Chain 1", "[ap:IMPL]"),
            result("[ap:R1]", "[ap:CH1]"),
            node("[ap:EXIT]", "⚖️ DECISION · bound reached · non-monotonic → HALT · the human adjudicated",
                 "[ap:CH1]", {"artifact": "Decision", "on": "[ap:R1]"})]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": rows},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "owed", got["diagnostics"]
    assert not got["permitted"], got["diagnostics"]
    nodes = rows + [consolidation("[ap:SEL]", "[ap:CH1]", ["[ap:R1]", "[ap:EXIT]"], kind="FINAL",
                                  form="SELECT", reads=[{"ap": "[ap:R1]", "how": "note"}]),
                    accept("[ap:SEL]", "[ap:CH1]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert any("cannot use SELECT" in d["message"] for d in got["diagnostics"]), got["diagnostics"]


def exit_lineage_chain(tail):
    return [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
            node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
            node("[ap:CH1]", "📁 Chain 1", "[ap:IMPL]"),
            result("[ap:R1]", "[ap:CH1]"),
            node("[ap:EXIT]", "⚖️ DECISION · bound reached · non-monotonic → HALT · the human adjudicated",
                 "[ap:CH1]", {"artifact": "Decision", "on": "[ap:R1]"})] + list(tail)


def test_an_exit_chains_owed_barrier_holds_until_its_final_is_accepted():
    # WO-r2-3 acceptance 1 (handoff_lineage_probe.py): the exit-closed chain's
    # owed FINAL barrier holds from the socket's creation — the typed socket,
    # the light prose socket with no typed dispatch, and the DRAFT with its
    # fidelity audit and adjudication all keep the chain owed — while an exit
    # DECISION followed by more work is not an exit.
    B = engine()
    typed_socket = node("[ap:FS]", "⚖️ DISPATCHED · CONSOLIDATION · FINAL · covers Chain 1 · a model", "[ap:CH1]",
                        note=block({"dispatch": {"role": "CONSOLIDATOR", "kind": "FINAL",
                                                 "covers": {"scope": "[ap:CH1]",
                                                            "rows": ["[ap:R1]", "[ap:EXIT]"]}}}))
    prose_socket = node("[ap:FS]", "⚖️ DISPATCHED · CONSOLIDATION · FINAL · covers Chain 1 · a model", "[ap:CH1]",
                        note="session_role: CONSOLIDATOR\n\n## Task\n\nWrite the chain's FINAL over "
                             "[ap:R1] and [ap:EXIT].\n")
    draft = node("[ap:FD]", "⚖️ CONSOLIDATION · DRAFT · FINAL · covers Chain 1 · rev 1 · SYNTHESIZE", "[ap:CH1]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1,
                  "status": "DRAFT",
                  "covers": {"scope": "[ap:CH1]", "rows": ["[ap:R1]", "[ap:EXIT]"], "absorbs": []},
                  "evidence": ["[ap:EXIT]"]})
    fidelity = node("[ap:FA]", "📁 Fidelity audit 1 · @rev 1", "[ap:CH1]",
                    note=block({"dispatch": {"role": "CONSOLIDATION_AUDITOR",
                                             "target": {"ap": "[ap:FD]", "version": "rev 1"}}}))
    adjudication = node("[ap:ADJ]", "⚖️ DECISION · adjudicate · on [ap:FD] · → rev 2", "[ap:CH1]",
                        {"artifact": "Decision", "on": "[ap:FD]", "target": "[ap:FD]"})
    for label, tail in (("the typed socket", [typed_socket]),
                        ("the prose socket, no typed dispatch", [prose_socket]),
                        ("the DRAFT, its fidelity audit and adjudication", [draft, fidelity, adjudication])):
        got = B.derive_inputs({"root": "[ap:PROG]", "nodes": exit_lineage_chain(tail)},
                              assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
        assert got["history_status"] == "owed", (label, got["diagnostics"])
        assert not got["permitted"], (label, got["diagnostics"])
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": exit_lineage_chain([result("[ap:R2]", "[ap:CH1]")])},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "valid", got["diagnostics"]  # more work: not an exit


def test_a_prefix_socket_after_an_exit_decision_means_the_scope_continues():
    # WO-r2-3 acceptance 3: an exit DECISION followed only by a PREFIX socket
    # is not its chain's exit (a PREFIX never closes a scope, [ap:IABDLR] §1);
    # the chain continues, the socket stays pending, nothing is owed.
    B = engine()
    prefix_socket = node("[ap:PS]", "⚖️ DISPATCHED · CONSOLIDATION · PREFIX through Leg 1 · covers Chain 1 · a model",
                         "[ap:CH1]",
                         note=block({"dispatch": {"role": "CONSOLIDATOR", "kind": "PREFIX",
                                                  "covers": {"scope": "[ap:CH1]", "rows": ["[ap:R1]"]}}}))
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": exit_lineage_chain([prefix_socket])},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {})
    assert got["history_status"] == "pending PREFIX", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


@pytest.mark.parametrize("note_form", ["typed", "light-prose", "consolidation-request"])
@pytest.mark.parametrize("policy", [{}, {"running_prefix": "on"}], ids=["plain", "running"])
def test_light_prefix_sockets_are_pending_prefixes(policy, note_form):
    # WO-r2-3 acceptance 2 (light_prefix_probe.py): a prose PREFIX socket and
    # an F5V4YD-form socket (consolidation_request: beside dispatch:) are
    # pending PREFIXes exactly as the typed form is — the barrier applies from
    # the socket's creation whatever form the dispatch takes, refusing an
    # implementer at its unit, while a running PREFIX admits the unit's next
    # leg.
    B = engine()
    notes = {
        "typed": block({"dispatch": {"role": "CONSOLIDATOR", "kind": "PREFIX",
                                     "covers": {"scope": "[ap:UNIT]", "rows": ["[ap:R1]"]}}}),
        "light-prose": "session_role: CONSOLIDATOR\n\n## Task\n\nWrite U1's PREFIX through Leg 1 over [ap:R1].\n",
        "consolidation-request": block({"dispatch": {"role": "CONSOLIDATOR"},
                                        "consolidation_request": {"kind": "PREFIX",
                                                                  "covers": {"scope": "[ap:UNIT]",
                                                                             "rows": ["[ap:R1]"]}}}),
    }
    nodes = [node("[ap:PROG]", "PROGRAM"), node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
             node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
             result("[ap:R1]", "[ap:IMPL]"),
             node("[ap:PSOCK]", "⚖️ DISPATCHED · CONSOLIDATION · PREFIX through Leg 1 · covers U1 · a model",
                  "[ap:UNIT]", None, note=notes[note_form])]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), policy)
    assert got["history_status"] == "pending PREFIX", (note_form, policy, got["diagnostics"])
    assert got["permitted"] is bool(policy.get("running_prefix") == "on"), (note_form, policy)


def test_the_consolidation_kind_title_route_reads_real_socket_titles():
    # WO-r2-3's kind resolution on real title shapes: the typed record first,
    # then the dispatch block, then the canonical socket title — the socket's
    # kind never depends on where it is written, and a bare CONSOLIDATION
    # head names no kind at all.
    B = engine()
    t = B._Tree({"root": "[ap:P]", "nodes": [node("[ap:P]", "PROGRAM"),
                                             node("[ap:S]", "⚖️ DISPATCHED · CONSOLIDATION · FINAL · covers Chain 1 · a model",
                                                  "[ap:P]", note="session_role: CONSOLIDATOR\n")]})
    got = t.consolidation(t.resolve("[ap:S]"))
    assert got and got.get("kind") == "FINAL", got  # the light socket's title names its kind
    t = B._Tree({"root": "[ap:P]", "nodes": [node("[ap:P]", "PROGRAM"),
                                             node("[ap:S]", "📦 ⚖️ DISPATCHED · CONSOLIDATION · PREFIX through Leg 1 · covers U1",
                                                  "[ap:P]", note="session_role: CONSOLIDATOR\n")]})
    got = t.consolidation(t.resolve("[ap:S]"))
    assert got and got.get("kind") == "PREFIX", got  # decorated, the same route
    t = B._Tree({"root": "[ap:P]", "nodes": [node("[ap:P]", "PROGRAM"),
                                             node("[ap:S]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Chain 1 · rev 2 · SYNTHESIZE",
                                                  "[ap:P]")]})
    got = t.consolidation(t.resolve("[ap:S]"))
    assert got and got.get("kind") == "FINAL", got  # the landed account's title form
    t = B._Tree({"root": "[ap:P]", "nodes": [node("[ap:P]", "PROGRAM"),
                                             node("[ap:S]", "⚖️ CONSOLIDATION · DRAFT · covers Chain 1 · rev 1",
                                                  "[ap:P]")]})
    assert not t.consolidation(t.resolve("[ap:S]"))  # no kind anywhere: not a consolidation record


def prefix_after_exit_rows(tail=(), acceptance_before_exit=False):
    # The probe's chain (prefix_lineage_after_exit_probe.py): a chain under
    # running_prefix: on whose last leg's running PREFIX was commissioned
    # before the focused audit (CONSOLIDATION §3a), closed by an exit DECISION
    # (`bound reached`, the DECISION block's canonical example) while that
    # PREFIX was still in flight, so the PREFIX's acceptance DECISION
    # (FEJ9TL's real form) lands after the exit DECISION.
    head = [node("[ap:PROG]", "PROGRAM"),
            node("[ap:UNIT]", "📁 Unit U1 · open", "[ap:PROG]"),
            node("[ap:IMPL]", "📁 Implementation · U1", "[ap:UNIT]"),
            node("[ap:CH1]", "📁 Chain 1", "[ap:IMPL]"),
            result("[ap:R1]", "[ap:CH1]"),
            node("[ap:P1]", "⚖️ CONSOLIDATION · accepted · PREFIX through r6 · covers Chain 1 · rev 1 · SYNTHESIZE",
                 "[ap:CH1]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "PREFIX",
                  "covers": {"scope": "[ap:CH1]", "absorbs": [], "rows": ["[ap:R1]"]},
                  "rev": 1, "status": "accepted",
                  "accepted": {"by": "C", "decision": "[ap:ACCP1]", "cites": "none"}}),
            node("[ap:AUD6]", "📁 Audit 6 · Chain 1 r6 · focused", "[ap:CH1]"),
            node("[ap:AMEND6]", "⚖️ AMEND · Chain 1 r6 @25c090b2 · focused · VERIFICATION · ↑3 ↓0 · conf: high",
                 "[ap:AUD6]", {"artifact": "Verdict", "verdict": "AMEND", "target": "[ap:R1]"})]
    exit_row = node("[ap:EXIT1]", "⚖️ DECISION · bound reached · non-monotonic, read as a red flag → HALT · the human adjudicated",
                    "[ap:CH1]", {"artifact": "Decision", "on": "[ap:AMEND6]"})
    acceptance = node("[ap:ACCP1]", "⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:P1] · running_prefix: on",
                      "[ap:CH1]", {"artifact": "Decision", "target": "[ap:P1]", "on": "[ap:P1]",
                                   "decision": "ACCEPT the running PREFIX [ap:P1] at rev 1"})
    middle = [acceptance, exit_row] if acceptance_before_exit else [exit_row, acceptance]
    return head + middle + list(tail)


def synthesize_final_tail():
    return [node("[ap:FIN1]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Chain 1 · rev 1 · SYNTHESIZE", "[ap:CH1]",
                 {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1, "status": "accepted",
                  "covers": {"scope": "[ap:CH1]", "absorbs": ["[ap:P1]"], "rows": ["[ap:AUD6]", "[ap:EXIT1]"]},
                  "evidence": ["[ap:EXIT1]"], "accepted": {"by": "C/H", "decision": "[ap:ACCF1]", "cites": "none"}}),
            node("[ap:ACCF1]", "⚖️ DECISION · CONSOLIDATION accepted @rev 1 · on [ap:FIN1] · the human ruled", "[ap:CH1]",
                 {"artifact": "Decision", "target": "[ap:FIN1]", "on": "[ap:FIN1]",
                  "decision": "ACCEPT the chain's FINAL at rev 1"})]


def test_the_running_prefix_accepted_after_an_exit_keeps_the_exit_witnessing():
    # WO-r3-1 acceptance 1, V1 (prefix_lineage_after_exit_probe.py): the
    # review lineage of a consolidation placed before the exit DECISION — in
    # practice a running PREFIX commissioned before the exit and accepted
    # after it ([ap:IABDLR] §5, CONSOLIDATION §3a: a pending running PREFIX
    # holds back its scope's FINAL, so its acceptance lands after the exit
    # ruling) — does not un-place the exit: the chain still owes its FINAL
    # (c9476bc5 read the chain valid, the F4 regression; 803b1c40 read owed).
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": prefix_after_exit_rows()},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "owed", got["diagnostics"]
    assert not got["permitted"], got["diagnostics"]


def test_the_final_socket_after_the_later_prefix_acceptance_keeps_the_owed_barrier():
    # WO-r3-1 acceptance 1, V2: V1 plus the typed FINAL socket — the owed
    # barrier holds from the socket's creation beside the later acceptance
    # DECISION (c9476bc5 read the chain valid).
    B = engine()
    socket = node("[ap:FSOCK]", "⚖️ DISPATCHED · CONSOLIDATION · FINAL · covers Chain 1 · a model", "[ap:CH1]",
                  note=block({"dispatch": {"role": "CONSOLIDATOR", "kind": "FINAL",
                                           "covers": {"scope": "[ap:CH1]", "absorbs": ["[ap:P1]"],
                                                      "rows": ["[ap:AUD6]", "[ap:EXIT1]"]}}}))
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": prefix_after_exit_rows([socket])},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "owed", got["diagnostics"]
    assert not got["permitted"], got["diagnostics"]


def test_a_chain_dispatched_past_the_exit_closed_chain_is_refused_as_advanced_past():
    # WO-r3-1 acceptance 1, V4: V1 plus Chain 2 holding a RESULT at the unit's
    # Implementation — the owed FINAL barrier refuses the later chain
    # (c9476bc5 admitted it, never flagging the advance).
    B = engine()
    nodes = prefix_after_exit_rows() + [node("[ap:CH2]", "📁 Chain 2", "[ap:IMPL]"),
                                        result("[ap:RES21]", "[ap:CH2]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "history_invalid", got["diagnostics"]
    assert any("advanced past the owed handoff of [ap:CH1]" in d["message"] for d in got["diagnostics"]), \
        got["diagnostics"]


def test_the_exit_closed_chain_accepts_its_synthesize_final_with_the_exit_as_evidence():
    # WO-r3-1 acceptance 1, V5: V1 plus the accepted SYNTHESIZE FINAL whose
    # evidence is the exit DECISION and its acceptance DECISION — the chain
    # closes valid (c9476bc5 refused this FINAL, "A FINAL has no exit witness
    # for its scope."; 803b1c40 accepted it).
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": prefix_after_exit_rows(synthesize_final_tail())},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


def test_the_prefix_accepted_before_the_exit_control_reads_owed():
    # WO-r3-1 acceptance 1, control V3: the PREFIX accepted before the exit
    # DECISION, nothing after it — the chain reads owed (green at both pins).
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": prefix_after_exit_rows(acceptance_before_exit=True)},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "owed", got["diagnostics"]
    assert not got["permitted"], got["diagnostics"]


def test_the_prefix_accepted_before_the_exit_with_final_control_reads_valid():
    # WO-r3-1 acceptance 1, control V6: V5 ordered as V3 — the chain closes
    # valid (green at both pins).
    B = engine()
    got = B.derive_inputs({"root": "[ap:PROG]",
                           "nodes": prefix_after_exit_rows(synthesize_final_tail(), acceptance_before_exit=True)},
                          assignment(scope="[ap:UNIT]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert got["history_status"] == "valid", got["diagnostics"]
    assert got["permitted"], got["diagnostics"]


def test_a_select_on_the_exit_closed_chain_with_the_later_acceptance_refuses_as_select():
    # WO-r3-1 acceptance 2, V8b (select_and_fidelity_go_probe.py): the same
    # chain closed by a SELECT FINAL, the PREFIX accepted after the exit —
    # refused as "A scope closed by an exit DECISION cannot use SELECT.",
    # never as "A FINAL has no exit witness for its scope." (the SELECT
    # restriction reads the same placement the owed barrier reads; at
    # c9476bc5 the refusal named the wrong reason).
    B = engine()
    select_final = node("[ap:SEL]", "⚖️ CONSOLIDATION · accepted · FINAL · covers Chain 1 · rev 1 · SELECT [ap:P1]",
                        "[ap:CH1]",
                        {"artifact": "CONSOLIDATION", "form": "SELECT", "kind": "FINAL", "rev": 1,
                         "status": "accepted",
                         "covers": {"scope": "[ap:CH1]", "absorbs": ["[ap:P1]"], "rows": ["[ap:AUD6]", "[ap:EXIT1]"]},
                         "reads": [{"ap": "[ap:P1]", "how": "note"}], "evidence": ["[ap:EXIT1]"],
                         "accepted": {"by": "C", "decision": "none (SELECT)", "cites": "none"}})
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": prefix_after_exit_rows([select_final])},
                          assignment(scope="[ap:CH1]", role="IMPLEMENTER"), {"running_prefix": "on"})
    assert any("cannot use SELECT" in d["message"] for d in got["diagnostics"]), got["diagnostics"]
    assert not any("no exit witness" in d["message"] for d in got["diagnostics"]), got["diagnostics"]


# --- The owed-FINAL barrier, narrowed (Desk-302 DR-20261206-081, [ap:Q0E8CY]; Ledger
# U1-OWED1, [ap:SM7WLR]). The barrier holds only dispatches that read the closing
# scope's FINAL: the next chain in that scope, a dependent unit's first dispatch, a
# later wave, and a whole-scope or closure audit that covers it. The legs of a sibling
# unit already open at the exit witness (it has a dispatched activity row created
# before the witness), that unit's integration onto main and its own audits go on
# beside it, reading the last accepted frontier, never the draft FINAL. A unit with no
# rows at the exit witness stays held, so the reader never judges independence. Rows
# dispatched while the scope was still open are never past it. Red first at b8ad04fd
# (the fail-first log is in the leg's Result, [ap:BYWNQU]). ---

OWED_WITNESS_AT = 200.0


def clocked(row, at):
    """A fixture row with its creation (and landing) clock, the clocks the history
    reader already reads (C4-4's leading-edge window)."""
    row["created_at"] = float(at)
    row["modified_at"] = float(at)
    return row


def owed_beside_program(*extra, u2_open=True):
    """PROGRAM › U1 certified at t=200, its FINAL still DRAFT (owed), and U2 beside it.
    A program-scope leg and its focused audit landed while U1 was open (t=60, 70); U2
    has a leg dispatched before the witness (t=150, unless u2_open=False) and two
    after it (a landed leg at t=300, a socket in flight at t=310)."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             clocked(node("[ap:UN1]", "Unit U1 · the bookkeeping", "[ap:PROG]"), 10),
             clocked(node("[ap:IM1]", "📁 Implementation", "[ap:UN1]"), 11),
             clocked(result("[ap:LEG1]", "[ap:IM1]"), 50),
             clocked(node("[ap:CERT]", "⚖️ DECISION · unit CERTIFIED · U1 @1c75d1a5 · conductor", "[ap:IM1]",
                          {"artifact": "Decision", "decision": "U1 is certified.",
                           "target": "[ap:UN1] the unit"}), OWED_WITNESS_AT),
             clocked(node("[ap:FIN]", "⚖️ CONSOLIDATION · DRAFT · FINAL · covers U1 · rev 1 · SYNTHESIZE",
                          "[ap:IM1]",
                          {"artifact": "CONSOLIDATION", "form": "SYNTHESIZE", "kind": "FINAL", "rev": 1,
                           "status": "DRAFT",
                           "covers": {"scope": "[ap:UN1]", "absorbs": [], "rows": ["[ap:LEG1]", "[ap:CERT]"]},
                           "sources": ["[ap:LEG1]", "[ap:CERT]"], "evidence": ["[ap:CERT]"]}), 210),
             clocked(result("[ap:PLEG]", "[ap:PROG]"), 60),
             clocked(node("[ap:PAUD]", "📁 Focused audit · program leg · 25c090b2", "[ap:PROG]"), 70),
             clocked(node("[ap:UN2]", "Unit U2 · the return loop", "[ap:PROG]"), 20),
             clocked(node("[ap:IM2]", "📁 Implementation", "[ap:UN2]"), 21)]
    if u2_open:
        nodes.append(clocked(result("[ap:U2L1]", "[ap:IM2]"), 150))
    nodes += [clocked(result("[ap:U2L2]", "[ap:IM2]"), 300),
              clocked(node("[ap:U2L3]", "⚖️ DISPATCHED · RESULT · U2 Leg 3 · contract [ap:U2SPEC]", "[ap:IM2]"), 310)]
    nodes += list(extra)
    return {"root": "[ap:PROG]", "nodes": nodes}


def owed_advanced(got):
    return [d for d in got["diagnostics"] if "advanced past the owed handoff" in d["message"]]


def test_owed_beside_a_sibling_unit_open_at_the_exit_witness_is_admitted():
    # The ruling's own case: U1 certified, its FINAL owed, U2 already open at the
    # witness. U2's next leg, its own audit (planned at U2) and its integration onto
    # main (an existing program-scope RESULT after the witness) go on beside the owed
    # FINAL; the program reads owed, with no diagnostic. Red at b8ad04fd: U2 with rows
    # was "past" whenever it was dispatched, and so were the program-scope leg and
    # its focused audit that landed while U1 was open.
    B = engine()
    tree = owed_beside_program(clocked(result("[ap:U2MAIN]", "[ap:PROG]"), 320))
    for step in ({"scope": "[ap:UN2]", "role": "IMPLEMENTER"},
                 {"scope": "[ap:UN2]", "role": "FOCUSED_AUDITOR"},
                 {"scope": "[ap:UN2]", "role": "CLOSURE_AUDITOR"},
                 {"scope": "[ap:PROG]", "role": "IMPLEMENTER"}):
        got = B.derive_inputs(tree, step, {})
        assert got["history_status"] == "owed" and got["permitted"], (step, got)
        assert got["diagnostics"] == [], (step, got["diagnostics"])
    # U1's own handoff lineage stays permitted beside it, exactly as before.
    lineage = B.derive_inputs(tree, {"scope": "[ap:UN1]", "role": "CONSOLIDATOR", "kind": "FINAL"}, {})
    assert lineage["history_status"] == "owed" and lineage["permitted"], lineage


def test_owed_beside_inputs_come_from_the_last_accepted_frontier():
    # A leg beside an owed FINAL reads the last accepted frontier, never the draft
    # FINAL: nothing under U1 reaches U2's leg while U1's FINAL is owed (an open or
    # closing sibling is read by placement, never exported as an invented handoff),
    # and U1's material arrives only through its accepted FINAL.
    B = engine()
    got = B.derive_inputs(owed_beside_program(), {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert [i["ap"] for i in got["inputs"]] == ["[ap:PLEG]"], got["inputs"]
    accepted = [n for n in owed_beside_program()["nodes"] if n["id"] != "[ap:FIN]"]
    accepted.insert(next(i for i, n in enumerate(accepted) if n["id"] == "[ap:CERT]") + 1,
                    clocked(select_final("[ap:FIN]", "[ap:UN1]", ["[ap:LEG1]", "[ap:CERT]"],
                                         "[ap:LEG1]", "[ap:CERT]"), 210))
    for n in accepted:
        if n["id"] == "[ap:FIN]":
            n["parent"] = "[ap:IM1]"
    closed = B.derive_inputs({"root": "[ap:PROG]", "nodes": accepted},
                             {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert closed["history_status"] == "valid" and closed["permitted"], closed["diagnostics"]
    assert [i["ap"] for i in closed["inputs"]] == ["[ap:LEG1]", "[ap:PLEG]"], closed["inputs"]


def test_owed_holds_a_unit_with_no_rows_at_the_exit_witness():
    # Held: a dependent unit's first dispatch. A unit with no dispatched row created
    # before the witness stays held whether it is a new node or an older empty one, so
    # the reader never judges independence; once it has a row after the witness, the
    # history is advanced past the owed handoff.
    B = engine()
    new_unit = clocked(node("[ap:UN5]", "Unit U5 · the forks", "[ap:PROG]"), 400)
    planned = B.derive_inputs(owed_beside_program(new_unit), {"scope": "[ap:UN5]", "role": "IMPLEMENTER"}, {})
    assert planned["history_status"] == "owed" and not planned["permitted"], planned
    assert planned["diagnostics"] == [], planned["diagnostics"]
    late = B.derive_inputs(owed_beside_program(u2_open=False), {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert late["history_status"] == "history_invalid" and not late["permitted"], late
    assert [d["message"] for d in owed_advanced(late)] == \
        ["Execution advanced past the owed handoff of [ap:UN1]."], late["diagnostics"]
    first = B.derive_inputs(owed_beside_program(new_unit, clocked(result("[ap:U5L1]", "[ap:UN5]"), 410)),
                            {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert first["history_status"] == "history_invalid" and owed_advanced(first), first["diagnostics"]


def test_owed_holds_the_next_chain_in_its_scope():
    # Held: the next chain. A planned chain inside the certified unit stays held; a
    # chain's owed FINAL still holds its unit's next chain, planned or existing, and
    # the open-at-the-witness exemption is a sibling unit's alone — a later chain with
    # a leg older than the GO is still past it.
    B = engine()
    chain6 = clocked(node("[ap:CH6]", "📁 Chain 6", "[ap:IM1]"), 400)
    planned = B.derive_inputs(owed_beside_program(chain6), {"scope": "[ap:CH6]", "role": "IMPLEMENTER"}, {})
    assert planned["history_status"] == "owed" and not planned["permitted"], planned
    tree = chain3r2_owed_chain(closing="focused GO", sibling=True)
    for n in tree["nodes"]:
        clocked(n, {"[ap:GO]": 200, "[ap:FOCUSED]": 190}.get(n["id"], 100))
    tree["nodes"].append(clocked(result("[ap:R2]", "[ap:CHAIN2]"), 150))
    got = B.derive_inputs(tree, {"scope": "[ap:CHAIN2]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got
    assert [d["message"] for d in owed_advanced(got)] == \
        ["Execution advanced past the owed handoff of [ap:CHAIN]."], got["diagnostics"]


def owed_wave_program(*, row_at=None):
    """PROGRAM › Wave 1 certified at t=200 (its FINAL owed) › Wave 2, empty, or
    holding Unit U3 with its first leg at `row_at`."""
    nodes = [node("[ap:PROG]", "PROGRAM"),
             clocked(node("[ap:WV1]", "Wave 1 · the bookkeeping", "[ap:PROG]"), 5),
             clocked(node("[ap:WU1]", "Unit U1 · the bookkeeping", "[ap:WV1]"), 6),
             clocked(result("[ap:WL1]", "[ap:WU1]"), 50),
             clocked(node("[ap:WCERT]", "⚖️ DECISION · wave certified · Wave 1 · conductor", "[ap:WV1]",
                          {"artifact": "Decision", "decision": "CERTIFIED: Wave 1."}), OWED_WITNESS_AT),
             clocked(node("[ap:WV2]", "Wave 2 · the loop", "[ap:PROG]"), 7)]
    if row_at is not None:
        nodes += [clocked(node("[ap:WU3]", "Unit U3 · the loop", "[ap:WV2]"), 8),
                  clocked(result("[ap:WL3]", "[ap:WU3]"), row_at)]
    return {"root": "[ap:PROG]", "nodes": nodes}


def test_owed_holds_a_later_wave():
    # Held: a later wave, planned or existing — even one with a leg older than the
    # witness (the exemption is a sibling unit's alone).
    B = engine()
    planned = B.derive_inputs(owed_wave_program(), {"scope": "[ap:WV2]", "role": "IMPLEMENTER"}, {})
    assert planned["history_status"] == "owed" and not planned["permitted"], planned
    for at in (300, 100):
        got = B.derive_inputs(owed_wave_program(row_at=at), {"scope": "[ap:WU3]", "role": "IMPLEMENTER"}, {})
        assert got["history_status"] == "history_invalid" and not got["permitted"], (at, got)
        assert [d["message"] for d in owed_advanced(got)] == \
            ["Execution advanced past the owed handoff of [ap:WV1]."], (at, got["diagnostics"])


@pytest.mark.parametrize("closure", [
    ("📁 Audit 1 · program build · clean-room closure · split", "ADJUDICATOR"),
    ("📁 General audit 1 · whole program · 9b1c9659", None),
    ("📁 Focused audit · whole program · 9b1c9659", "WHOLE_UNIT_AUDITOR"),
], ids=["typed-closure", "title-only-general", "typed-whole-scope-under-a-focused-title"])
def test_owed_holds_a_whole_scope_or_closure_audit(closure):
    # Held: a whole-scope or closure audit that covers the owed scope — planned in U1
    # itself, or existing at its parent after the witness. The audit's own typed role
    # decides before its title words.
    B = engine()
    planned = B.derive_inputs(owed_beside_program(), {"scope": "[ap:UN1]", "role": "CLOSURE_AUDITOR"}, {})
    assert planned["history_status"] == "owed" and not planned["permitted"], planned
    title, role = closure
    dock = node("[ap:PCLOS]", title, "[ap:PROG]", None,
                note=block({"dispatch": {"role": role, "mode": "AUDIT"}}) if role else "")
    got = B.derive_inputs(owed_beside_program(clocked(dock, 400)), {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got
    assert [d["message"] for d in owed_advanced(got)] == \
        ["Execution advanced past the owed handoff of [ap:UN1]."], got["diagnostics"]


@pytest.mark.parametrize("audit", [
    ("📁 Focused audit · U2 to main · b8ad04fd", None),
    ("📁 Audit 2 · program leg · focused · 22981ebe", None),
    ("📁 Audit 3 · program leg · 22981ebe", "FOCUSED_AUDITOR"),
    ("📁 Fidelity audit 1 · a program PREFIX @rev 1", None),
], ids=["focused-lead", "focused-field", "typed-focused", "fidelity-lead"])
def test_owed_does_not_hold_a_focused_or_fidelity_audit(audit):
    # A focused audit reviews one leg and a fidelity audit one account; neither is a
    # whole-scope or closure audit, so one dispatched at the parent after the witness
    # is not past the owed handoff (typed role first, then the canonical audit title).
    B = engine()
    title, role = audit
    dock = node("[ap:PAUD2]", title, "[ap:PROG]", None,
                note=block({"dispatch": {"role": role, "mode": "AUDIT"}}) if role else "")
    got = B.derive_inputs(owed_beside_program(clocked(dock, 340)), {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "owed" and got["permitted"], got
    assert got["diagnostics"] == [], got["diagnostics"]


def test_owed_without_a_usable_witness_clock_keeps_todays_reading():
    # A missing or unreadable clock never witnesses anything: with no creation clock
    # on the exit witness, no sibling unit can be shown open at it, so U2 still reads
    # as past the owed handoff, as before the change.
    B = engine()
    tree = owed_beside_program()
    for n in tree["nodes"]:
        if n["id"] == "[ap:CERT]":
            n.pop("created_at")
            n.pop("modified_at")
    got = B.derive_inputs(tree, {"scope": "[ap:UN2]", "role": "IMPLEMENTER"}, {})
    assert got["history_status"] == "history_invalid" and not got["permitted"], got
    assert owed_advanced(got), got["diagnostics"]


def test_owed_frozen_child_keeps_its_lift_on_any_later_work():
    # The frozen rule is unchanged: a frozen scope's owed FINAL that any later work
    # at its parent has run past (here only a program-scope leg) is a Ledger note and
    # its barrier lifts, exactly as before the change.
    B = engine()
    nodes = [node("[ap:PROG]", "PROGRAM"),
             node("[ap:UNIT]", "📁 Unit 1 #frozen", "[ap:PROG]"),
             node("[ap:EXIT]", "⚖️ DECISION · unit CERTIFIED", "[ap:UNIT]"),
             result("[ap:R2]", "[ap:PROG]")]
    got = B.derive_inputs({"root": "[ap:PROG]", "nodes": nodes}, {"scope": "[ap:PROG]"}, {})
    assert got["history_status"] == "valid" and got["permitted"], got["diagnostics"]
    assert [d["code"] for d in got["diagnostics"]] == ["history_note"], got["diagnostics"]


# The same on this program's real history ([ap:FEJ9TL] as it stood at 2026-12-06T11:58Z:
# U1 certified by [ap:7D8G5N] at 11:15:01Z, its FINAL [ap:IZC04T] DRAFT under fidelity
# review, U2 open with legs dispatched before and after that witness, and this leg's own
# socket at the root). The snapshot is the reader's own inventory path (BookkeepingRuntime
# through _context, the method of [ap:4KJOJA] §3's walk), pinned by its SHA-256; the
# tests skip where it is absent.
OWED_SNAPSHOT = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/"
                     "cost-plan-046/owed-barrier/snap-FEJ9TL.json")
OWED_SNAPSHOT_SHA256 = "ab14ecf954d5bba30e0f8ed216de8c7f41e1448c2f5d3c4c0b9bf65b37a07ca7"
FEJ9TL_ROOT = "cd1826b1-3788-435e-afb8-258496c7c7a8"
FEJ9TL_U1_IMPLEMENTATION = "ee50fbac-68fb-4987-9a17-1072587ad37d"
FEJ9TL_AFTER_WITNESS = 1796560000.0  # 2026-12-06T12:26:40Z, after [ap:7D8G5N]'s 11:15:01Z
FEJ9TL_U2_LEG_INPUTS = [
    "[ap:GU2ROC]", "[ap:UQACUV]", "[ap:YTGG90]", "[ap:NJAP9I]", "[ap:18QH65]", "[ap:BK5CUZ]",
    "[ap:OOILQQ]", "[ap:P7KIE9]", "[ap:TXXSIW]", "[ap:N7OKHK]", "[ap:CKV00X]", "[ap:7MDCHH]",
    "[ap:GPTPC0]", "[ap:IH7NRH]", "[ap:5I0S0D]", "[ap:QKOMQ5]", "[ap:WGESOK]", "[ap:O9D14Q]",
    "[ap:J22GHS]", "[ap:KVAY7M]", "[ap:BECJN7]", "[ap:85AAUC]", "[ap:ZUVHTH]", "[ap:9PCE8O]",
    "[ap:NWAXOL]", "[ap:DJQOUH]", "[ap:URSBU2]", "[ap:B2PPIE]"]


@pytest.fixture(scope="module")
def fej9tl_owed():
    if not OWED_SNAPSHOT.exists():
        pytest.skip(f"the FEJ9TL owed-barrier snapshot is not present at {OWED_SNAPSHOT}")
    raw = OWED_SNAPSHOT.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == OWED_SNAPSHOT_SHA256
    return json.loads(raw)


def fej9tl_node(handle, title, parent, note=""):
    """One row added to the real snapshot, created after U1's exit witness."""
    return {"id": "owed-barrier-" + handle[4:-1].lower(), "ap_id": handle, "parent_id": parent,
            "name": f"{handle} {title}", "note": note, "completed": False, "tags": [],
            "created_at": FEJ9TL_AFTER_WITNESS, "modified_at": FEJ9TL_AFTER_WITNESS}


def fej9tl_with(value, *extra):
    # The reader never mutates its input (inventory_row builds new rows), so a
    # shallow copy with the extra rows appended last under their parents suffices.
    return {**value["tree"], "nodes": list(value["tree"]["nodes"]) + list(extra)}


def test_owed_real_fej9tl_admits_a_u2_leg_while_u1s_final_is_owed(fej9tl_owed):
    # Red at b8ad04fd: "Execution advanced past the owed handoff of [ap:FZ89ON]."
    # refused every scripted step — U2's next leg, and the certification page's own
    # FINAL dispatch that Conductor -046 met (its run block's next.dispatch:
    # CONSOLIDATOR at U1, kind FINAL). After the change both are permitted and the
    # program reads owed; the only diagnostics left are the two frozen chains'
    # Ledger notes (U1-OWED2).
    B = engine()
    tree, policy = fej9tl_owed["tree"], fej9tl_owed["policy"]
    for step in ({"scope": "[ap:27CKV3]", "role": "IMPLEMENTER"},
                 {"scope": "[ap:FZ89ON]", "role": "CONSOLIDATOR", "kind": "FINAL",
                  "target": {"ap": "[ap:FZ89ON]", "version": "U1 FINAL, rev 1"}}):
        got = B.derive_inputs(tree, step, policy)
        assert not owed_advanced(got), (step, got["diagnostics"])
        assert got["history_status"] == "owed" and got["permitted"], (step, got["diagnostics"])
        assert {d["code"] for d in got["diagnostics"]} <= {"history_note"}, got["diagnostics"]


def test_owed_real_fej9tl_u2_leg_reads_the_last_accepted_frontier(fej9tl_owed):
    # A U2 leg beside U1's owed FINAL derives exactly the reading set it derived
    # before the change: nothing under U1 — never the DRAFT FINAL [ap:IZC04T] —
    # and the program's accepted frontier otherwise.
    B = engine()
    got = B.derive_inputs(fej9tl_owed["tree"], {"scope": "[ap:27CKV3]", "role": "IMPLEMENTER"},
                          fej9tl_owed["policy"])
    assert [i["ap"] for i in got["inputs"]] == FEJ9TL_U2_LEG_INPUTS, got["inputs"]
    t = B._Tree(fej9tl_owed["tree"])
    u1 = t.resolve("[ap:FZ89ON]")
    inside = []
    for item in got["inputs"]:
        try:
            found = t.resolve(item["ap"])
        except B.BookkeepingError:
            continue  # a standing input outside this program's tree
        if t.below(found, u1):
            inside.append(item["ap"])
    assert inside == [], got["inputs"]


def test_owed_real_fej9tl_still_holds_the_four_cases(fej9tl_owed):
    # The four held cases on the real history, each refused: the next chain in U1, a
    # new unit's first dispatch (and, once it has a row after the witness, history
    # advanced past U1's owed handoff), a later wave, and a closure or whole-scope
    # audit over U1 (planned in U1, or existing at the program root).
    B = engine()
    policy = fej9tl_owed["policy"]
    chain = fej9tl_node("[ap:OWBCH6]", "📁 Chain 6 · after the certification", FEJ9TL_U1_IMPLEMENTATION)
    got = B.derive_inputs(fej9tl_with(fej9tl_owed, chain), {"scope": "[ap:OWBCH6]", "role": "IMPLEMENTER"}, policy)
    assert got["history_status"] == "owed" and not got["permitted"], got["diagnostics"]
    unit = fej9tl_node("[ap:OWBU5]", "Unit U5 · a new unit after the certification", FEJ9TL_ROOT)
    got = B.derive_inputs(fej9tl_with(fej9tl_owed, unit), {"scope": "[ap:OWBU5]", "role": "IMPLEMENTER"}, policy)
    assert got["history_status"] == "owed" and not got["permitted"], got["diagnostics"]
    first = fej9tl_node("[ap:OWBU5L]", "⚖️ DISPATCHED · RESULT · U5 Leg 1 · contract [ap:OWBU5]", "owed-barrier-owbu5")
    wave = fej9tl_node("[ap:OWBW2]", "Wave 2 · a later wave", FEJ9TL_ROOT)
    wave_unit = fej9tl_node("[ap:OWBW2U]", "Unit U6 · in the later wave", "owed-barrier-owbw2")
    wave_leg = fej9tl_node("[ap:OWBW2L]", "⚖️ DISPATCHED · RESULT · U6 Leg 1 · contract [ap:OWBW2U]",
                           "owed-barrier-owbw2u")
    closure = fej9tl_node("[ap:OWBAUD]", "📁 Audit 1 · program build · clean-room closure · split", FEJ9TL_ROOT,
                          note=block({"dispatch": {"role": "ADJUDICATOR", "mode": "AUDIT"}}))
    for extra in ((unit, first), (wave, wave_unit, wave_leg), (closure,)):
        got = B.derive_inputs(fej9tl_with(fej9tl_owed, *extra), {"scope": "[ap:27CKV3]", "role": "IMPLEMENTER"},
                              policy)
        assert got["history_status"] == "history_invalid" and not got["permitted"], got["diagnostics"]
        assert [d["message"] for d in owed_advanced(got)] == \
            ["Execution advanced past the owed handoff of [ap:FZ89ON]."], got["diagnostics"]
    got = B.derive_inputs(fej9tl_owed["tree"], {"scope": "[ap:FZ89ON]", "role": "CLOSURE_AUDITOR"}, policy)
    assert got["history_status"] == "owed" and not got["permitted"], got["diagnostics"]
