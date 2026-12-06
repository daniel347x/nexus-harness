"""P1 canonical inventory fixtures; exact text is selected, not model summarized."""
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess

import pytest

from conductor_fork_policy import ForkPolicyError
from conductor_loads import (
    decision_inventory, load_manifest, profile_selectors, resident_set,
    resolve_selector, select_chunk, summary_card,
)


def doc(text, identity=None, revision="rev 1"):
    return {"text": text, "identity": identity, "revision_or_modified": revision}


def source_index(manifest):
    return {row["id"]: row for row in manifest["sources"]}


def selected(context, manifest):
    return select_chunk(context, manifest, [])["selectors"]


def handles(rows):
    return {row.get("handle", row.get("file")) for row in rows}


def exact_headings(rows):
    return {row["select"]["heading"] for row in rows if row["select"]["kind"] == "section"}


def test_replay_inventory_and_exact_selectors():
    manifest = load_manifest()
    sources = source_index(manifest)
    assert manifest["schema_version"] == 1
    # An independent transcription oracle, not expectations generated from the
    # manifest being checked. These are selectors, never another doctrine body.
    notes = {
        "init":"QE4RXD", "authority":"RDT0YE", "template":"93GK36", "state_schema":"U0PDIS",
        "context_regime":"EZ6JGQ", "history":"IABDLR", "starting_workers":"X87LXF", "returns":"IFLO88",
        "core_o2qnof":"O2QNOF", "core_zlke2h":"ZLKE2H", "no_extra_safeties":"XY27PH",
        "reporting":"QJ37XO", "index":"93TLNH", "model_p7g3ha":"P7G3HA", "model_lbftum":"LBFTUM",
        "fork_guidance":"KBE3LV", "decision_note":"6CKACG", "audit":"72KKU5", "split_audit":"N4EQ7F",
        "implementation":"OM45NJ", "result":"XJNC7N", "quick_worker":"9SMN82", "audit_bar":"POY55E",
        "audit_guidance":"QC2M3Z", "ledger_note":"4676H2", "unit":"OQZPRN",
        "consolidation_note":"VL689Q", "spec_lineage_note":"J6Q9QZ", "chain_note":"TRNPMZ",
        "series":"PNMOTT", "artifacts_note":"KP29P7", "relay_front_note":"45ZM0P",
        "relay_guidance":"24ZVP5", "relay_leg":"J2F2IV", "relay_31zmeb":"31ZMEB", "relay_fhhtzb":"FHHTZB",
        "followup_clause":"BQP053", "followup_guidance":"4OHHH0", "seats_note":"H7FOFB",
        "prompt_author_guidance":"24DKOF", "prepare_note":"NPXTVF", "dispatch_schema":"Y4DHSH",
        "manifest_miuip4":"MIUIP4", "manifest_qbmheq":"QBMHEQ", "tests_note":"JTD9I2",
        "map_guidance":"P4AH5X", "map_refresh":"J01J2M", "tethers":"063AMF",
        "allocator_note":"1Z061L", "messages_note":"RIXJ62", "handoff":"Q7LJJB",
        "report_note":"USCX03", "transient_failure":"BCT1EE", "toolkit_upkeep":"OK3DLZ",
    }
    for name, core_id in notes.items():
        assert (sources[name]["handle"], sources[name]["select"]) == (f"[ap:{core_id}]", {"kind":"note"})
    for name, handle in {"core_shelf":"5f9031b7", "toolkit":"f382b87e", "seat_shelf":"2570856e",
                         "helper_shelf":"00db5a85"}.items():
        assert (sources[name]["handle"], sources[name]["select"]) == (handle, {"kind":"note"})
    sections = {
        "GPD1Z1": {
            "page_one":"6.1 The one return page", "page_run":"6.2 Run grammar",
            "page_commands":"6.3 The short command list",
            "page_variant":"6.11 Fork variant and U2's binding inheritance",
            "handoff_file":"6.9 The small hand-over file",
            "handoff_execution":"6.10 Hand-over execution and dry run",
            "handoff_size":"6.13 Size observations, measuring only"},
        "YTGG90": {"page_u2":"6.3 U1 integration: prepared jobs and the wait hand-off"},
        "DWWCW8": {
            "phase":"1.8 THE PHASE DECLARATION — posture changes, the bar does not",
            "doctrine_bar":"1 · ⚖️ THE BAR — what counts as a work-order-eligible finding",
            "doctrine_severity":"2 · 🏛️ SEVERITY — the declared envelope and the tier contract",
            "doctrine_findings":"3 · ⚠️⚠️ GUARDRAIL 4 — how EVERY finding and EVERY hardening candidate is written",
            "doctrine_ledger":"5 · 🫙 CARRY-FORWARD DISCIPLINE — exclusive routing, and why an item may live in exactly one place"},
        "24ZVP5": {
            "relay_safeties":"The safeties", "relay_wait":"Start once, then one background wait",
            "relay_exits":"When the relay exits: one action per reason", "relay_piece":"The piece check",
            "relay_rearm":"Re-arming and seats", "relay_confidence":"Low confidence: one menu, two deciders",
            "relay_report":"The series report", "relay_calibration":"Calibration",
            "relay_repair":"Repair rounds and leg-launch mode", "relay_traps":"Traps",
            "relay_allocator":"Allocator lines while a relay runs"},
        "9SMN82": {"quick_socket":"The socket, the start and the return"},
        "IULRU4": {"prompt_author_series":"5 · Series mode: the standing prompt (only when the Brief cites RELAY SERIES)"},
    }
    for core_id, rows in sections.items():
        for name, heading in rows.items():
            assert (sources[name]["handle"], sources[name]["select"]) == (
                f"[ap:{core_id}]", {"kind":"section", "heading":heading})
    provided = {"policy", "standing_inputs", "test_protocol", "hot_list", "project_maps",
                "project_procedures", "role_rows", "named_clause_rows"}
    binding_names = {"program_root", "policy", "briefs", "purpose", "standing_inputs",
                     "required_clauses", "required_guidance", "state", "decisions", "effective_bar",
                     "test_protocol", "hot_list", "project_maps", "project_procedures", "target_recipe",
                     "target_guidance", "role_rows", "named_clause_rows", "scope_recipe", "spec_recipe"}
    assert {row["bind"] for row in manifest["sources"] if "bind" in row} == binding_names
    for name in binding_names:
        assert sources[name]["select"] == {"kind":"provided" if name in provided else "note"}
    assert len(sources) == len(notes) + 4 + sum(len(rows) for rows in sections.values()) + len(binding_names) + 4
    for name, keys in {"audit_setup_rows":["FINDINGS_AUDITOR","ADJUDICATOR"],
                       "consolidation_rows":["CONSOLIDATOR","CONSOLIDATION_AUDITOR"],
                       "author_rows":["PROMPT_AUTHOR"]}.items():
        assert (sources[name]["handle"], sources[name]["select"]) == ("[ap:TDWESX]", {
            "kind":"table_rows", "header":manifest["card"]["role_header"], "keys":keys})
    expected_groups = {
        "page_form":["page_one","page_run","page_commands","page_variant","page_u2"],
        "decision":["decision_note"],
        "audit_setup":["audit","split_audit","implementation","result","quick_worker","audit_bar","phase","audit_guidance","audit_setup_rows","role_rows"],
        "audit_judgment":["audit","decision_note","ledger_note","doctrine_bar","doctrine_severity","doctrine_findings","doctrine_ledger","audit_bar","effective_bar","audit_guidance"],
        "ledger":["ledger_note","doctrine_ledger"], "unit_exit":["implementation","unit","consolidation_note","decision_note"],
        "consolidation":["consolidation_note","spec_lineage_note","consolidation_rows"],
        "chain":["chain_note","result","audit"], "spec_lineage":["spec_lineage_note","spec_recipe"],
        "relay_running":["relay_safeties","relay_wait","relay_exits","relay_piece","relay_rearm","quick_socket"],
        "relay_supplement":["series","relay_confidence","relay_report","relay_calibration","relay_repair","relay_traps","artifacts_note"],
        "relay_front":["relay_front_note","series","relay_guidance","relay_leg","relay_31zmeb","relay_fhhtzb","prompt_author_series"],
        "recovery":["followup_clause","followup_guidance","seats_note","split_audit","series"],
        "relay_completion":["relay_parser"],
        "worker_prompt":["quick_worker","result","role_rows","named_clause_rows","target_guidance"],
        "author_prompt":["prompt_author_guidance","seats_note","prepare_note","author_rows","worker_prompt"],
        "dispatch_new_kind":["dispatch_schema"], "seats":["seats_note","seat_shelf"],
        "tests":["tests_note","test_protocol","hot_list","project_maps","project_procedures"],
        "publication":[], "artifacts":["artifacts_note"], "allocator":["allocator_note"],
        "messages":["messages_note"], "handover":["handoff","report_note","artifacts_note","ledger","handoff_file","handoff_execution","handoff_size"],
        "provider_failure":["transient_failure","recovery"],
    }
    assert {name: manifest["groups"][name] for name in expected_groups} == expected_groups
    assert set(manifest["profiles"]) == {"non_relay", "running_relay"}
    nonrelay = profile_selectors({"init_model_page": "[ap:P7G3HA]"}, manifest)
    relay = profile_selectors({"init_model_page": "[ap:P7G3HA]", "live_relay": True}, manifest)
    assert nonrelay["profile"] == "non_relay" and relay["profile"] == "running_relay"
    core = {"[ap:QE4RXD]", "[ap:RDT0YE]", "[ap:93GK36]", "[ap:U0PDIS]", "[ap:EZ6JGQ]",
            "[ap:IABDLR]", "[ap:X87LXF]", "[ap:IFLO88]", "[ap:O2QNOF]", "[ap:ZLKE2H]",
            "[ap:XY27PH]", "[ap:QJ37XO]", "[ap:93TLNH]", "5f9031b7", "f382b87e",
            "[ap:P7G3HA]", "[ap:KBE3LV]"}
    assert handles(nonrelay["selectors"]) == core
    assert exact_headings(nonrelay["selectors"]) == set()
    running = {"The safeties", "Start once, then one background wait",
               "When the relay exits: one action per reason", "The piece check",
               "Re-arming and seats", "The socket, the start and the return"}
    assert exact_headings(relay["selectors"]) == running
    assert len(relay["selectors"]) == len(nonrelay["selectors"]) + 6
    assert profile_selectors({"completed_relay_history": True}, manifest)["profile"] == "non_relay"
    assert profile_selectors({"unresolved_stopped_series": True}, manifest)["profile"] == "running_relay"
    assert "[ap:LBFTUM]" in handles(profile_selectors({"init_model_page": "[ap:LBFTUM]"}, manifest)["selectors"])
    assert profile_selectors({}, manifest)["unavailable"]  # No invented INIT model choice.
    assert manifest["profile_peeks"] == [
        {"handle": "f382b87e", "titles_only": True, "recursive": True, "descend_policy": "stop_at_child_anchors"},
        {"handle": "5f9031b7", "titles_only": True, "recursive": True, "descend_policy": "stop_at_child_anchors"}]
    assert all(len([key for key in ("handle", "file", "bind") if key in row]) == 1 and row["evidence"]
               for row in manifest["sources"])
    expected_groups = {
        "page_form", "decision", "audit_setup", "audit_judgment", "ledger", "unit_exit",
        "consolidation", "chain", "spec_lineage", "relay_running", "relay_supplement",
        "relay_front", "recovery", "relay_completion", "worker_prompt", "author_prompt",
        "dispatch_new_kind", "seats", "tests", "publication", "artifacts", "allocator",
        "messages", "handover", "provider_failure"}
    assert expected_groups <= set(manifest["groups"])
    for check in ("A07", "A29"):
        rows = selected({"act": "RULE", "wake": "check_due", "seats": ["PIECE_CHECKER"],
                         "target_kind": "relay"}, manifest)
        assert {"[ap:PNMOTT]", "[ap:KP29P7]", "[ap:6CKACG]"} <= handles(rows), check
        assert {"Calibration", "Repair rounds and leg-launch mode", "Traps"} <= exact_headings(rows)
    a37 = selected({"wake": "check_failed: audit_partial", "target_kind": "relay"}, manifest)
    assert {"[ap:BQP053]", "[ap:4OHHH0]", "[ap:H7FOFB]", "[ap:N4EQ7F]", "[ap:PNMOTT]",
            "scripts/oc_relay.py"} <= handles(a37)
    assert sources["relay_parser"]["select"]["symbols"] == ["heading_rows", "findings_complete", "run_audit_pair"]
    root = Path(__file__).resolve().parents[1]
    parser_bytes = (root / "scripts" / "oc_relay.py").read_bytes()
    consumed_commit = subprocess.check_output(["git","rev-parse","HEAD"], cwd=root, text=True).strip()
    actual_symbols = resolve_selector(sources["relay_parser"], {
        "text":parser_bytes.decode("utf-8"), "identity":"scripts/oc_relay.py",
        "revision_or_modified":consumed_commit, "commit":consumed_commit})
    assert len(actual_symbols) == 3
    assert all(span["commit"] == consumed_commit and span["blob"] and span["source_digest"]
               for span in actual_symbols)
    assert all(name in span["text"] for name, span in zip(
        ["heading_rows","findings_complete","run_audit_pair"], actual_symbols))
    actual_delivery = select_chunk({"wake":"check_failed: audit_partial", "sources":{
        "scripts/oc_relay.py":{"text":parser_bytes.decode("utf-8"), "identity":"scripts/oc_relay.py",
                              "revision_or_modified":consumed_commit, "commit":consumed_commit}}}, manifest, [])["delivery"]
    assert all(span.get("blob") == actual_symbols[0]["blob"] for span in actual_delivery
               if span["source"] == "scripts/oc_relay.py")
    b11 = selected({"wake": "return", "act": "RULE", "seats": ["IMPLEMENTER"], "tests_present": True}, manifest)
    assert {"[ap:72KKU5]", "[ap:N4EQ7F]", "[ap:OM45NJ]", "[ap:XJNC7N]", "[ap:9SMN82]",
            "[ap:POY55E]", "[ap:QC2M3Z]"} <= handles(b11)
    b17 = selected({"wake": "return", "act": "CONSOLIDATE", "seats": ["ADJUDICATOR", "WHOLE_UNIT_AUDITOR"],
                    "scope_kind": "UNIT", "mapped_boundary": True, "tethers_present": True}, manifest)
    assert {"[ap:VL689Q]", "[ap:6CKACG]", "[ap:OM45NJ]", "[ap:OQZPRN]", "[ap:4676H2]",
            "[ap:J01J2M]", "[ap:063AMF]", "[ap:QC2M3Z]"} <= handles(b17)
    assert "[ap:9SMN82]" not in handles(b17)  # An unused fetched guide is not a requirement.
    assert not any(row.get("handle") == "[ap:QZHOPS]" for row in manifest["sources"])
    assert "audit_guidance" in manifest["groups"]["audit_setup"]
    assert "audit_guidance" in manifest["groups"]["audit_judgment"]
    for number in (4, 15):
        rows = selected({"act": "START-SEAT", "outcome": "preflight_failed",
                         "failed_preflight_check": number}, manifest)
        schema = next(row for row in rows if row.get("handle") == "[ap:Y4DHSH]")
        assert schema["select"] == {"kind": "note"}
    assert manifest["provenance"]["opening_decision"] == "[ap:PMDZD7]"
    named = manifest["resident_sets"]["decision_pmdzd7"]
    assert named["evidence"][:2] == ["[ap:PMDZD7]", "[ap:8VCTTT]"]
    assert named["fixed_pages"] == {"relay_return": ["relay_guidance", "series"],
                                   "audit_return": ["audit", "implementation"]}
    assert named["instance_bodies"] == ["previous_job", "decision_or_audit_body"]
    assert handles(resident_set({"return_family": "relay_return"}, manifest)["selectors"]) == {
        "[ap:24ZVP5]", "[ap:PNMOTT]"}
    assert handles(resident_set({"return_family": "audit_return"}, manifest)["selectors"]) == {
        "[ap:72KKU5]", "[ap:OM45NJ]"}
    assert resident_set({}, manifest)["instances"] == []
    previous = doc("The actual previous instruction.\n", "previous-job-node")
    previous_witness = resolve_selector({"handle":"[ap:PREVIOUS]", "select":{"kind":"note"}}, previous)[0]["witness"]
    resident_context = {"sources":{"[ap:PREVIOUS]":previous}, "instance_sources":{"previous_job":"[ap:PREVIOUS]"},
                        "resident_instances":{"previous_job":[previous_witness]}}
    assert resident_set(resident_context, manifest)["instances"][0]["kind"] == "previous_job"
    stale_residency = {**resident_context, "sources":{"[ap:PREVIOUS]":{**previous,"revision_or_modified":"rev 2"}}}
    assert "previous_job" in resident_set(stale_residency, manifest)["packet_required"]
    assert resident_set({"resident_instances":{"previous_job":[previous_witness]}}, manifest)["instances"] == []
    assert "[ap:PNMOTT]" not in handles(nonrelay["selectors"])
    assert not any(row["select"]["kind"] == "note" and row.get("handle") == "[ap:24ZVP5]"
                   for row in relay["selectors"])
    decisions = decision_inventory({"decision_inputs": {
        "policy": ["[ap:D1]"], "contract_locks": ["[ap:D2]"], "last_decision": ["[ap:D1]"],
        "unabsorbed": ["[ap:D3]"], "live_sources": [{"handle": "[ap:D2]", "select": {
            "kind": "section", "heading": "An exact source"}}]},
        "absorbed_history": ["[ap:OLD]"]})
    assert [row["handle"] for row in decisions] == ["[ap:D1]", "[ap:D2]", "[ap:D3]"]
    assert all(row["select"] == {"kind": "note"} for row in decisions)
    fixture_context = {
        "init_model_page":"[ap:P7G3HA]", "program_root":"[ap:ROOT]", "policy_source":"[ap:ROOT]",
        "registry_row":{"briefs":["[ap:BRIEF1]","[ap:BRIEF2]"]}, "purpose_sources":["[ap:PURPOSE]"],
        "state_source":"[ap:BATON]", "decision_inputs":{"policy":["[ap:ACCEPT]"]},
        "policy":{"required_conductor_worker_clauses":[{"handle":"[ap:CLAUSE]", "guidance":"[ap:GUIDANCE]"}],
                  "audit_bar":{"bar":"[ap:BAR]"}, "standing_inputs":[{"handle":"[ap:INPUT]", "select":{
                      "kind":"section", "heading":"Exact input"}}]},
    }
    fixture_rows = profile_selectors(fixture_context, manifest)["selectors"]
    assert [r["handle"] for r in fixture_rows if r["handle"] not in core] == [
        "[ap:ROOT]","[ap:BRIEF1]","[ap:BRIEF2]","[ap:PURPOSE]","[ap:INPUT]",
        "[ap:CLAUSE]","[ap:GUIDANCE]","[ap:BAR]","[ap:BATON]","[ap:ACCEPT]"]
    assert next(r for r in fixture_rows if r["handle"] == "[ap:INPUT]")["select"]["heading"] == "Exact input"
    paired_context = deepcopy(fixture_context)
    paired_context["policy"]["required_conductor_worker_clauses"].append({
        "handle":"[ap:CLAUSE2]", "guidance":"[ap:GUIDANCE2]"})
    paired_rows = profile_selectors(paired_context, manifest)["selectors"]
    assert [r["handle"] for r in paired_rows if r["handle"] in {
        "[ap:CLAUSE]","[ap:GUIDANCE]","[ap:CLAUSE2]","[ap:GUIDANCE2]"}] == [
            "[ap:CLAUSE]","[ap:GUIDANCE]","[ap:CLAUSE2]","[ap:GUIDANCE2]"]
    pinned_context = {**fixture_context, "pinned_effective_bar":"[ap:PINNED]"}
    assert "[ap:BAR]" in handles(profile_selectors(pinned_context, manifest)["selectors"])
    assert "[ap:PINNED]" not in handles(profile_selectors(pinned_context, manifest)["selectors"])
    assert "[ap:PINNED]" in handles(selected({**pinned_context, "seats":["ADJUDICATOR"]}, manifest))
    custom_bar = {**fixture_context, "policy":{"audit_bar":{"criterion":"Use [ap:EXACTBAR] whole."}}}
    assert "[ap:EXACTBAR]" in handles(profile_selectors(custom_bar, manifest)["selectors"])
    custom_bar["policy"]["audit_bar"]["criterion"] = "The actual custom criterion, with no bar page."
    assert not any(row["id"] == "effective_bar" for row in profile_selectors(custom_bar, manifest)["selectors"])
    for kind, handle in {"UnitSpec":"CITJB7", "MasterSpec":"L3W9O5", "WaveSpec":"YF2AK5",
                         "Instrument":"JKO28K", "spec-set":"UE3F18"}.items():
        assert f"[ap:{handle}]" in handles(selected({"seats":["SPEC_AUDITOR"], "spec_kind":kind}, manifest))
    unknown_kind = select_chunk({"seats":["SPEC_AUDITOR"]}, manifest, [])
    assert any(gap["source"] == "spec_recipe" for gap in unknown_kind["unavailable"] if "source" in gap)
    assert "[ap:CITJB7]" not in handles(unknown_kind["selectors"])
    section = {"id": "piece", "handle": "[ap:24ZVP5]",
               "select": {"kind": "section", "heading": "The piece check"}, "evidence": ["A07"]}
    text = "# Root\n## The piece check extended\nWrong.\n```md\n## The piece check\n```\n## The piece check\nRight.\n### Nested\nKeep.\n## Next\nStop.\n"
    spans = resolve_selector(section, doc(text, "same-node"))
    assert spans[0]["text"] == "## The piece check\nRight.\n### Nested\nKeep.\n"
    assert (spans[0]["start_line"], spans[0]["end_line"]) == (7, 10)
    assert spans[0]["source_digest"] == hashlib.sha256(text.encode()).hexdigest()
    assert spans[0]["revision_or_modified"] == "rev 1" and spans[0]["source"] == "same-node"
    for bad in (text.replace("## The piece check\nRight.", "## the piece check\nRight."),
                text + "\n## The piece check\nDuplicate.\n"):
        with pytest.raises(ForkPolicyError, match="heading"):
            resolve_selector(section, doc(bad))
    symbols = {"id": "parser", "file": "scripts/example.py",
               "select": {"kind": "python_symbols", "symbols": ["heading_rows"]}, "evidence": ["A37"]}
    excerpt = "# @beacon[\n#   id=fixture@heading_rows,\n# ]\n@decorator\ndef heading_rows():\n    return 1\n\ndef other():\n    pass\n"
    assert resolve_selector(symbols, {**doc(excerpt), "commit": "actual-commit"})[0]["text"] == excerpt.split("\n\ndef other")[0] + "\n"
    with pytest.raises(ForkPolicyError):
        resolve_selector(symbols, {**doc("class Nested:\n    def heading_rows(self): pass\n"), "commit":"actual-commit"})


def test_chunk_dependencies_and_whole_note_duties():
    manifest = load_manifest()
    nullable = select_chunk({"bindings":None, "sources":None, "facts":None, "registry_row":None}, manifest, [])
    assert nullable["missing_specialization"] and nullable["selectors"]
    nested_job = selected({"act":"CONSOLIDATE", "original_job":{"scope_kind":"UNIT"}}, manifest)
    assert "[ap:OQZPRN]" in handles(nested_job)
    assert any(row["id"] == "scope_recipe" and row.get("handle") == "[ap:OQZPRN]" for row in nested_job)
    header = manifest["card"]["role_header"]
    table = "| " + " | ".join(header) + " |\n|" + "---|" * len(header) + "\n"
    table += "| IMPLEMENTER (stage 0) | [ap:MANUAL] | [ap:XJNC7N] | Locked. | Socket. | Notes. | [ap:GUIDE] |\n"
    table += "| IMPLEMENTER_EXTRA | [ap:OTHER] | Other. | Other. | Other. | Other. | Other. |\n"
    row = {"id": "role", "handle": "[ap:TDWESX]", "select": {
        "kind": "table_rows", "header": header, "keys": ["IMPLEMENTER"]}, "evidence": ["B11"]}
    assert "IMPLEMENTER_EXTRA" not in resolve_selector(row, doc(table))[0]["text"]
    with pytest.raises(ForkPolicyError):
        resolve_selector({**row, "select": {**row["select"], "keys": ["IMPLEMENT"]}}, doc(table))
    with pytest.raises(ForkPolicyError):
        resolve_selector(row, doc(table + "\n" + table))
    fence = "```md\n| Not | A table |\n|---|---|\n| Keep | Whole |\n```\n"
    outside = resolve_selector({**row, "select": {"kind": "non_table"}}, doc(fence + table))
    assert "".join(span["text"] for span in outside) == fence
    fixture_row = {"id":"provided", "handle":"[ap:TREE]", "provided":True, "select":{"kind":"subtree"}}
    subtree = {"nodes":[doc("First.\n","node-one"), doc("Second.\n","node-two")]}
    assert [span["text"] for span in resolve_selector(fixture_row, subtree)] == ["First.\n","Second.\n"]
    with pytest.raises(ForkPolicyError):
        resolve_selector(row, {**doc(table), "complete":False})
    bindings = {"test_protocol": [{"handle": "[ap:PROTOCOL]", "select": {"kind": "section", "heading": "Tests"}}],
                "project_procedures": [{"handle": "[ap:FENCE]", "select": {"kind": "section", "heading": "Re-pin"}}]}
    b11 = select_chunk({"act": "RULE", "wake": "return", "seats": ["IMPLEMENTER"],
                       "tests_present": True, "bindings": bindings}, manifest, [])
    assert {"[ap:PROTOCOL]", "[ap:FENCE]"} <= handles(b11["selectors"])
    assert next(r for r in b11["selectors"] if r.get("handle") == "[ap:FENCE]")["select"]["heading"] == "Re-pin"
    text = "Preamble.\n## SELECT\nEvery field.\n## Rationale\nKeep all of it.\n"
    source = {"identity": "consolidation-node", "text": text, "revision_or_modified": "rev 1"}
    context = {"act": "CONSOLIDATE", "sources": {"[ap:VL689Q]": source}}
    first = select_chunk(context, manifest, [])
    note = next(span for span in first["delivery"] if span["source"] == "consolidation-node")
    assert note["text"] == text and note["selector"] == {"kind": "note"}
    partial = resolve_selector({"handle": "[ap:VL689Q]", "select": {"kind": "section", "heading": "SELECT"}}, source)[0]
    still_whole = select_chunk(context, manifest, [partial["witness"]])
    assert next(s for s in still_whole["delivery"] if s["source"] == "consolidation-node")["text"] == text
    inherited = select_chunk(context, manifest, [note["witness"]])
    assert not any(s["source"] == "consolidation-node" for s in inherited["delivery"])
    assert inherited["requirements"]  # Whole logical duties remain even when inherited.
    stale = select_chunk({**context, "sources": {"[ap:VL689Q]": {**source, "revision_or_modified": "rev 2"}}},
                         manifest, [note["witness"]])
    assert any(s["source"] == "consolidation-node" for s in stale["delivery"])
    relay_text = "Preamble.\n## The safeties\nKeep.\n## Other\nAlso keep.\n"
    relay_doc = doc(relay_text, "relay-node")
    retained = resolve_selector({"handle": "[ap:24ZVP5]", "select": {
        "kind": "section", "heading": "The safeties"}}, relay_doc)[0]["witness"]
    union = select_chunk({"act": "RELAY-START", "sources": {"[ap:24ZVP5]": relay_doc}}, manifest, [retained])
    assert "".join(s["text"] for s in union["delivery"] if s["source"] == "relay-node") == "Preamble.\n## Other\nAlso keep.\n"
    for act, expected in (
        ("CONSOLIDATE", {"[ap:VL689Q]", "[ap:J6Q9QZ]", "[ap:4676H2]"}),
        ("RELAY-START", {"[ap:PNMOTT]", "[ap:24ZVP5]", "[ap:H7FOFB]"}),
        ("HANDOVER", {"[ap:Q7LJJB]", "[ap:USCX03]", "[ap:KP29P7]", "[ap:4676H2]"}),
        ("RUN+REPORT", {"[ap:JTD9I2]", "[ap:KP29P7]", "[ap:USCX03]"})):
        rows = selected({"act": act}, manifest)
        assert expected <= handles(rows)
        assert all(any(r["select"]["kind"] == "note" and r.get("handle") == handle for r in rows)
                   for handle in expected)
    recovery = selected({"act": "START-SEAT", "command": "seat.resume"}, manifest)
    assert {"[ap:BQP053]", "[ap:4OHHH0]", "[ap:N4EQ7F]"} <= handles(recovery)
    unknown = select_chunk({"wake": "return", "seats": ["ADJUDICATOR", "CLOSURE_AUDITOR"],
                            "mapped_boundary": True}, manifest, [])
    assert {"[ap:6CKACG]", "[ap:72KKU5]", "[ap:VL689Q]", "[ap:J01J2M]"} <= handles(unknown["selectors"])
    assert unknown["missing_specialization"] and unknown["focused_backstop"]
    assert unknown["matched_rules"].index("unknown_act") < unknown["matched_rules"].index("audit_return")
    assert "[ap:1Z061L]" in handles(selected({"act": "ABSORB", "wake": "allocator"}, manifest))
    assert "[ap:1Z061L]" in handles(selected({"act": "HANDOVER", "allocator_present": True}, manifest))
    assert "Allocator lines while a relay runs" in exact_headings(selected({
        "act":"HANDOVER", "allocator_present":True, "live_relay":True}, manifest))
    assert "Allocator lines while a relay runs" not in exact_headings(selected({
        "act":"HANDOVER", "allocator_present":True}, manifest))
    assert "[ap:OK3DLZ]" in handles(selected({"act":"DOC-UPKEEP", "toolkit_change":True}, manifest))
    assert "[ap:OK3DLZ]" not in handles(selected({"act":"DOC-UPKEEP"}, manifest))
    assert "[ap:BCT1EE]" not in handles(selected({"act": "DIAGNOSE"}, manifest))
    assert "[ap:BCT1EE]" in handles(selected({"act": "DIAGNOSE", "outcome": "provider_failure"}, manifest))
    strict = deepcopy(manifest)
    strict["rules"][0]["when"] = {"prose_relevance": [True]}
    with pytest.raises(ForkPolicyError):
        select_chunk({}, strict, [])
    typed = deepcopy(manifest)
    typed["rules"] = [{"id": "typed", "wake": ["*"], "acts": ["*"], "seats": ["*"],
                       "when": {"tests_present": [1]}, "add": ["tests"], "evidence": ["fixture"]}]
    assert not select_chunk({"tests_present": True}, typed, [])["matched_rules"]
    derived = selected({"wake":"return", "seats":["IMPLEMENTER"], "policy":{"tests":{"protocol":"[ap:PROTOCOL]"}},
                        "current":{"outcome":"PARTIAL"}}, manifest)
    assert "[ap:PROTOCOL]" in handles(derived)
    assert next(r for r in selected({"failed_preflight_check":4}, manifest)
                if r.get("handle") == "[ap:Y4DHSH]")["select"] == {"kind":"note"}
    assert "[ap:GUIDE]" in handles(selected({"act":"WRITE-PROMPT", "seats":["IMPLEMENTER"],
                                           "sources":{"[ap:TDWESX]":doc(table)}}, manifest))
    clause_table = "| " + " | ".join(manifest["card"]["clause_header"]) + " |\n|" + "---|" * 9 + "\n"
    clause_table += "| Clause [ap:EXPLICIT] | Actual text. | optional | REQUIRED when named | optional | Only on its condition. | Today. | [ap:PAIRED] | — |\n"
    clauses = selected({"act":"WRITE-PROMPT", "named_clauses":["[ap:EXPLICIT]"],
                        "sources":{"00db5a85":doc(clause_table)}}, manifest)
    assert next(r for r in clauses if r.get("handle") == "[ap:PAIRED]")["select"] == {"kind":"note"}
    assert any(r.get("handle") == "00db5a85" and r["select"].get("keys") == ["[ap:EXPLICIT]"] for r in clauses)
    for act, command, extra in (
        ("WRITE-PROMPT", None, {"[ap:NPXTVF]", "[ap:H7FOFB]", "[ap:9SMN82]"}),
        ("START-SEAT", "seat.quick", {"[ap:H7FOFB]", "[ap:9SMN82]"}),
        ("START-SEAT", "seat.resume", {"[ap:BQP053]", "[ap:4OHHH0]"}),
        ("PREPARE", None, {"[ap:H7FOFB]", "[ap:NPXTVF]"}),
        ("ASK", None, {"[ap:RIXJ62]"}), ("ANSWER", None, {"[ap:RIXJ62]"})):
        assert extra <= handles(selected({"act":act, "command":command}, manifest))
    author = selected({"act":"WRITE-PROMPT", "prompt_author_requested":True, "has_helpers":True,
                       "job_form":"manifest_base"}, manifest)
    assert {"[ap:24DKOF]","[ap:MIUIP4]","[ap:QBMHEQ]","00db5a85"} <= handles(author)


def test_summary_card_is_generated_not_parallel_doctrine():
    manifest = load_manifest()
    card = manifest["card"]
    def table(header, rows):
        return "| " + " | ".join(header) + " |\n|" + "---|" * len(header) + "\n" + "".join(
            "| " + " | ".join(row) + " |\n" for row in rows)
    role_table = table(card["role_header"], [
        ["IMPLEMENTER (stage 0)", "[ap:MANUAL1]", "[ap:XJNC7N]", "Whole contract.", "Socket.", "Full notes.", "[ap:GUIDE]"]])
    clauses = table(card["clause_header"], [
        ["METERED SEAT — [ap:CLAUSE1]", "Real description.", "optional", "optional", "REQUIRED · lead seat",
         "Lead seats only.", "Today.", "[ap:GUIDE]", "—"],
        ["UNMETERED SEAT — [ap:CLAUSE2]", "Another description.", "optional", "optional", "REQUIRED · lead seat",
         "as METERED SEAT, for every party", "Today.", "—", "—"]])
    docs = {"[ap:TDWESX]": doc("Role rules.\n" + role_table),
            "[ap:47K1C8]": doc("Clause rules.\n" + clauses + table(card["subshelves_header"], [
                ["HELPER CLAUSES — `00db5a85`", "Only for a lead with helpers.", "Today."]])),
            "00db5a85": doc("A helper shelf rule.\n" + table(card["clause_header"], [])),
            "2570856e": doc("Seat rule.\n" + table(card["seats_header"], [
                ["a lead seat", "[ap:CLAUSE1]", "Conserve turns."]]) + table(card["clause_header"], [])),
            "6e82be1b": doc(table(card["clause_header"], [])),
            "e8750e24": doc(table(card["clause_header"], [])),
            "8e0847bf": doc(table(card["facet_header"], [])),
            "[ap:93TLNH]": doc("INDEX rule.\n" + table(card["index_header"], [
                ["UNIT [ap:OQZPRN]", "An actual unit.", "Program.", "Conductor.", "At unit close."]])),
            "[ap:24ZVP5]": {"identity": "relay", "headings": [
                {"heading": "The piece check", "level": 2, "start_line": 8, "end_line": 19}],
                "source_digest": "observed-digest", "revision_or_modified": "rev 1"}}
    first = summary_card(docs, manifest)
    assert "REQUIRED · lead seat" in first["text"] and "Lead seats only." in first["text"]
    assert "[ap:MANUAL1]" in first["text"]
    assert not any(entry.get("source") == "[ap:MANUAL1]" for entry in first["sources"])
    assert "Role rules." in first["text"] and "Clause rules." in first["text"]
    assert "Full notes." not in first["text"]  # Full row remains a selector, not another mandatory body.
    role = next(entry for entry in first["entries"] if entry["kind"] == "role")
    assert role["selector"]["keys"] == ["IMPLEMENTER"] and "contract" not in role["fields"]
    assert all(field in role for field in ("source", "selector", "source_digest", "revision_or_modified", "start_line", "end_line"))
    clause = next(entry for entry in first["entries"] if entry["key"] == "[ap:CLAUSE2]")
    assert clause["condition_references"][0]["condition"] == "Lead seats only."
    changed = deepcopy(docs)
    changed["[ap:TDWESX]"] = doc(role_table.replace("[ap:MANUAL1]", "[ap:MANUAL2]"), revision="rev 2")
    changed["[ap:47K1C8]"] = doc(docs["[ap:47K1C8]"]["text"].replace("Lead seats only.", "Only with helpers."),
                                revision="rev 2")
    second = summary_card(changed, manifest)
    assert "[ap:MANUAL2]" in second["text"] and "Only with helpers." in second["text"]
    assert first["source_digest"] != second["source_digest"]
    assert not any(e.get("source") == card["human_source"] for e in first["entries"])
    human = table(card["human_header"], [
        ["Named — [ap:HUMAN1]", "Keep this.", "optional", "optional", "optional", "When named.", "Today.", "—", "—"],
        ["Unrelated — [ap:HUMAN2]", "Never browse this.", "optional", "optional", "optional", "Unrelated.", "Today.", "—", "—"]])
    explicit = summary_card({**docs, "named_human_clauses": ["[ap:HUMAN1]"],
                             card["human_source"]: doc("Optional-only rule.\n" + human)}, manifest)
    assert "Keep this." in explicit["text"] and "Optional-only rule." in explicit["text"]
    assert "Never browse this." not in explicit["text"]
    guarded = summary_card({**docs, "[ap:TDWESX]":{**docs["[ap:TDWESX]"],"complete":False}}, manifest)
    assert not any(entry["kind"] == "role" for entry in guarded["entries"])
    assert any(gap["source"] == "[ap:TDWESX]" for gap in guarded["unavailable"])


# ---------------------------------------------------------------- U3 P3's half of the packet row ([ap:1AJIEE] §6.4)

from test_switchboard_conductor_forks import env, fork_rows, land, qualify, run_child  # noqa: E402,F401


def test_packet_has_current_semantics_and_previous_job(env):
    """P3's half: two sequential fork pages while the base sleeps, the second on another thread. The second
    packet carries the whole current baton (its timed steer and measurement dependency as semantic witnesses, by
    its version witness), the first fork's pending decision, the return and the actual previous instruction; the
    packet read takes nothing from the base's queue. P4 adds residency (unchanged standing bodies not re-sent)."""
    from engine.switchboard import digest
    _, first_return = qualify(env, "ses_t1")
    first, = fork_rows(env)
    run_child(env, first["id"])
    land(env, first["id"], "[ap:THREADA]", decided="Thread A: accept the parser leg and keep the audit owed.")
    run_child(env, first["id"])
    env.notes["[ap:STATE]"] = ("```yaml\nconductor_state:\n  next_step: Collect thread B.\n"
                               "  memory: {timed_steer: 'Manager: run the audit after 14:30 UTC',"
                               " measurement: 'T2 depends on the leg-3 receipt'}\n```\n")
    _, second_return = qualify(env, "ses_t2", at=1_900_000_000.0 + 300)
    second = fork_rows(env)[-1]
    run_child(env, second["id"])
    packet = env.native.launched[-1]["packet"]
    assert "Collect thread B." in packet and "run the audit after 14:30 UTC" in packet
    assert "T2 depends on the leg-3 receipt" in packet
    assert "Thread A: accept the parser leg" in packet and "[ap:THREADA]" in packet   # another thread's decision
    assert "Build the parser, then stop." in packet                                   # the actual previous job
    assert "The leg of ses_t2 landed." in packet and second_return in packet
    witness = __import__("hashlib").sha256(env.notes["[ap:STATE]"].encode()).hexdigest()
    assert witness in packet                                                          # the baton's version witness
    assert [q["source_key"] for q in digest.queued(env.store, "[ap:PROG]")] == [f"fork:{first['id']}:delta"]
    assert env.adapter.sent == []                                                     # the base slept throughout
