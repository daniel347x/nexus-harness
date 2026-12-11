"""P1 canonical inventory fixtures; exact text is selected, not model summarized."""
import asyncio
from copy import deepcopy
import hashlib
from pathlib import Path
import subprocess

import pytest

import conductor_loads
from conductor_fork_policy import ForkPolicyError
from conductor_loads import (
    decision_inventory, load_manifest, packet_material, profile_selectors, resident_set,
    resolve_selector, select_chunk, startup_material, summary_card,
)


def doc(text, identity=None, revision="rev 1"):
    return {"text": text, "identity": identity, "revision_or_modified": revision}


# ---------------------------------------------------------------- P4 fixtures: one program's actual sources

CORE = ["[ap:QE4RXD]", "[ap:RDT0YE]", "[ap:93GK36]", "[ap:U0PDIS]", "[ap:EZ6JGQ]", "[ap:IABDLR]", "[ap:X87LXF]",
        "[ap:IFLO88]", "[ap:O2QNOF]", "[ap:ZLKE2H]", "[ap:XY27PH]", "[ap:QJ37XO]", "[ap:93TLNH]", "5f9031b7",
        "f382b87e", "[ap:P7G3HA]", "[ap:KBE3LV]"]                  # §6.7 row 1, INIT's model page chosen as P7G3HA
FIXTURES = ["[ap:ROOT]", "[ap:POLICY]", "[ap:BRIEF1]", "[ap:PURPOSE]", "[ap:INPUT]", "[ap:CLAUSE]", "[ap:GUIDANCE]",
            "[ap:BAR]", "[ap:STATE]", "[ap:ACCEPT]", "[ap:LASTDEC]"]   # rows 2–6, in profile order
RUNNING = ["The safeties", "Start once, then one background wait", "When the relay exits: one action per reason",
           "The piece check", "Re-arming and seats"]
POINTERS = {
    "init_model_page": "[ap:P7G3HA]", "program_root": "[ap:ROOT]", "policy_source": "[ap:POLICY]",
    "registry_row": {"briefs": ["[ap:BRIEF1]"]}, "purpose_sources": ["[ap:PURPOSE]"], "state_source": "[ap:STATE]",
    "decision_inputs": {"policy": ["[ap:ACCEPT]"], "last_decision": ["[ap:LASTDEC]"]},
    "policy": {"required_conductor_worker_clauses": [{"handle": "[ap:CLAUSE]", "guidance": "[ap:GUIDANCE]"}],
               "audit_bar": {"bar": "[ap:BAR]"}, "conductor_fork": "off",
               "standing_inputs": [{"handle": "[ap:INPUT]", "select": {"kind": "section", "heading": "Exact input"}}]},
}


def _table(header, rows):
    return "| " + " | ".join(header) + " |\n|" + "---|" * len(header) + "\n" + "".join(
        "| " + " | ".join(row) + " |\n" for row in rows)


def card_docs(manifest, *, manual="[ap:MANUAL1]", revision=100):
    card = manifest["card"]
    clause = ["METERED SEAT — [ap:CLAUSE1]", "Real description.", "optional", "optional", "REQUIRED · lead seat",
              "Lead seats only.", "Today.", "[ap:GUIDE]", "—"]
    return {
        "[ap:TDWESX]": doc("Role rules.\n" + _table(card["role_header"], [
            ["IMPLEMENTER (stage 0)", manual, "[ap:XJNC7N]", "Whole contract.", "Socket.", "Full notes.", "[ap:GUIDE]"]]),
            "[ap:TDWESX]", revision),
        "[ap:47K1C8]": doc("Clause rules.\n" + _table(card["clause_header"], [clause]), "[ap:47K1C8]", revision),
        **{shelf: doc(_table(card["facet_header"] if shelf == "8e0847bf" else card["clause_header"], []), shelf, revision)
           for shelf in ("00db5a85", "2570856e", "6e82be1b", "e8750e24", "8e0847bf")},
    }


def relay_note():
    return "Preamble of relay guidance.\n" + "".join(
        f"## {heading}\nRelay body for {heading}.\n" for heading in RUNNING + [
            "Low confidence: one menu, two deciders", "The series report", "Calibration",
            "Repair rounds and leg-launch mode", "Traps", "Allocator lines while a relay runs"])


def program_sources(manifest, **changed):
    """Every standing, card and act source this program's startup and packets read, as live-read records."""
    docs = {h: doc(f"# {h}\nCore body {h} · core-marker-{h}.\n", h, 100) for h in CORE}
    docs["[ap:93TLNH]"] = doc("INDEX rule.\n" + _table(manifest["card"]["index_header"], [
        ["UNIT [ap:OQZPRN]", "An actual unit.", "Program.", "Conductor.", "At unit close."]]) +
        "core-marker-[ap:93TLNH].\n", "[ap:93TLNH]", 100)
    for h in FIXTURES:
        docs[h] = doc(f"Fixture body {h} · fixture-marker-{h}.\n", h, 100)
    docs["[ap:INPUT]"] = doc("Preamble.\n## Exact input\nThe standing input.\n## Other\nNot standing.\n", "[ap:INPUT]", 100)
    docs["[ap:STATE]"] = doc("```yaml\nconductor_state:\n  next_step: Collect the leg.\n```\n", "[ap:STATE]", 100)
    docs["[ap:24ZVP5]"] = doc(relay_note(), "[ap:24ZVP5]", 100)
    docs["[ap:9SMN82]"] = doc("Quick worker preamble.\n## The socket, the start and the return\nSocket rules.\n"
                              "## Later\nLater rules.\n", "[ap:9SMN82]", 100)
    for h in ("[ap:VL689Q]", "[ap:J6Q9QZ]", "[ap:4676H2]", "[ap:6CKACG]", "[ap:GPD1Z1]", "[ap:YTGG90]",
              "[ap:PNMOTT]", "[ap:KP29P7]", "[ap:45ZM0P]", "[ap:Y4DHSH]", "[ap:H7FOFB]", "2570856e"):
        docs.setdefault(h, doc(f"# {h}\nAct body {h} · act-marker-{h}.\n", h, 100))
    docs.update(card_docs(manifest))
    docs.update(changed)
    return docs


def delivered_handles(result):
    return list(dict.fromkeys(span["source"] for span in result["delivery"]))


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

    # P4's half: a fork packet's chunk against its base's recorded inventory (§§6.7–6.8, the whole-note ledger)
    select_text = "Preamble.\n## SELECT\nEvery field.\n## Rationale\nKeep all of it.\n"
    docs = program_sources(manifest, **{"[ap:VL689Q]": doc(select_text, "[ap:VL689Q]", 100)})
    start = startup_material({**POINTERS, "live_relay": True, "sources": docs}, manifest)
    select_section = resolve_selector({"handle": "[ap:VL689Q]", "select": {"kind": "section", "heading": "SELECT"}},
                                      docs["[ap:VL689Q]"])[0]["witness"]
    held = {**start["inventory"], "witnesses": start["inventory"]["witnesses"] + [select_section]}
    consolidate = packet_material({**POINTERS, "live_relay": True, "act": "CONSOLIDATE", "sources": docs}, manifest,
                                  base_inventory=held)
    whole = next(s for s in consolidate["chunk"]["delivery"] if s["source"] == "[ap:VL689Q]")
    assert whole["text"] == select_text and whole["selector"] == {"kind": "note"}   # whole before SELECT, not the extract
    assert {"[ap:VL689Q]", "[ap:J6Q9QZ]", "[ap:4676H2]"} <= set(delivered_handles(consolidate["chunk"]))
    assert "core-marker" not in consolidate["text"] and "fixture-marker" not in consolidate["text"]
    # the two named pages: the exact current-version union of the resident running sections and the remaining body
    relay = packet_material({**POINTERS, "live_relay": True, "act": "RELAY-START", "sources": docs}, manifest,
                            base_inventory=start["inventory"])
    relay_spans = [s for s in relay["chunk"]["delivery"] if s["source"] == "[ap:24ZVP5]"]
    sent = "".join(s["text"] for s in relay_spans)
    assert "Preamble of relay guidance." in sent and "Relay body for Calibration." in sent
    assert not any(f"Relay body for {heading}." in sent for heading in RUNNING)       # resident: identified only
    assert "the exact current-version union of your retained spans" in relay["text"]
    # a stale running section is no proof: the changed page travels as identified replacements, and the union
    # discharges against those in-packet spans, never the stale inherited ones
    moved = program_sources(manifest, **{"[ap:VL689Q]": doc(select_text, "[ap:VL689Q]", 100),
                                         "[ap:24ZVP5]": doc(relay_note().replace("Relay body for The piece check.",
                                                                                 "Relay body for The piece check, v2."),
                                                            "[ap:24ZVP5]", 101)})
    stale = packet_material({**POINTERS, "live_relay": True, "act": "RELAY-START", "sources": moved}, manifest,
                            base_inventory=start["inventory"])
    standing = stale["sections"]["Standing sources since your base's recorded inventory"]
    assert standing.count("changed: [ap:24ZVP5]") == len(RUNNING) and "The piece check, v2." in standing
    chunk_spans = "".join(s["text"] for s in stale["chunk"]["delivery"] if s["source"] == "[ap:24ZVP5]")
    assert "Preamble of relay guidance." in chunk_spans and "v2." not in chunk_spans
    # a card witness or a stale extract never discharges another page's whole-note duty
    card_only = {**start["inventory"], "witnesses": [start["inventory"]["card"]["witness"]]}
    assert any(s["source"] == "[ap:VL689Q]" for s in packet_material(
        {**POINTERS, "act": "CONSOLIDATE", "sources": docs}, manifest, base_inventory=card_only)["chunk"]["delivery"])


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

    # P4's half: the startup card is this one projection; a changed row travels as the card's standing delta
    sources = program_sources(manifest)
    start = startup_material({**POINTERS, "sources": sources}, manifest)
    assert start["card"]["text"] == summary_card(sources, manifest)["text"]
    assert "## Generated mechanical card\n" + start["card"]["text"] in start["text"]
    assert "[ap:MANUAL1]" in start["text"] and "Full notes." not in start["text"]   # a manual stays a handle
    assert "[ap:TDWESX]" not in delivered_handles(start) and "[ap:47K1C8]" not in delivered_handles(start)
    same = packet_material({**POINTERS, "sources": sources}, manifest, base_inventory=start["inventory"])
    assert same["card"] == "inherited" and start["card"]["text"] not in same["text"]
    drifted = program_sources(manifest, **card_docs(manifest, manual="[ap:MANUAL2]", revision=101))
    moved = packet_material({**POINTERS, "sources": drifted}, manifest, base_inventory=start["inventory"])
    assert moved["card"] == "replaced" and "changed: the generated card" in moved["text"]
    assert "[ap:MANUAL2]" in moved["text"] and start["card"]["source_digest"] in moved["text"]   # drift is visible


class _PointRead:
    """The Workflowy boundary of ``oc.sh conductor_loads`` as a test plays it: ``anchor point.read`` answers with the
    daemon's header (created/modified) and the whole note; a missing handle is the daemon's error."""

    def __init__(self, docs):
        self.docs, self.reads = docs, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def call(self, family, verb, params):
        handle = params["node_handle"]
        self.reads.append((family, verb, handle, params.get("max_lines")))
        d = self.docs.get(handle)
        if d is None:
            return '{"success": false, "error": {"code": "not_found"}}'
        return f"{handle} title\ncreated 1 · modified {d['revision_or_modified']} · abcd1234\npath: fixture\n\n{d['text']}"


def test_minimal_startup_and_lane2_backstop(monkeypatch, tmp_path, capsys):
    manifest = load_manifest()
    called = []
    monkeypatch.setattr(conductor_loads, "resident_set", lambda *a, **k: called.append(a) or pytest.fail(
        "the reopened resident-set addition is never called by startup, packet or the lane-2 command"))
    docs = program_sources(manifest)
    plain = startup_material({**POINTERS, "sources": docs}, manifest)
    assert plain["profile"] == "non_relay" and plain["resolution"] == "supplied_sources"
    assert delivered_handles(plain) == CORE + FIXTURES                 # §6.7's exact order, each source read once
    standing_input = next(s for s in plain["delivery"] if s["source"] == "[ap:INPUT]")
    assert standing_input["text"] == "## Exact input\nThe standing input.\n"   # its declared section, not the note
    assert next(s for s in plain["delivery"] if s["source"] == "[ap:STATE]")["text"] == docs["[ap:STATE]"]["text"]
    assert plain["inventory"]["baton"]["source"] == "[ap:STATE]"       # the full baton, witnessed
    assert plain["decisions"] == ["[ap:ACCEPT]", "[ap:LASTDEC]"]        # the decision set whole, by its recorded union
    # INIT's substitution: its duties stay, the loading batches are this profile, the peeks unchanged
    assert manifest["profile_selection"]["fresh_startup"] in plain["text"]
    assert "f382b87e (recursive, child Dock descent stopped)" in plain["text"]
    assert "5f9031b7 (recursive, child Dock descent stopped)" in plain["text"]
    assert "## Generated mechanical card" in plain["text"]
    for awareness_only in ("[ap:TDWESX]", "[ap:47K1C8]", "00db5a85", "2570856e", "[ap:Y4DHSH]", "[ap:VL689Q]",
                           "[ap:45ZM0P]", "[ap:24ZVP5]", "[ap:PNMOTT]"):
        assert awareness_only not in delivered_handles(plain), awareness_only
    witnesses = plain["inventory"]["witnesses"]
    assert len(witnesses) == len(plain["inventory"]["entries"]) + 1 and plain["inventory"]["card"]["witness"] in witnesses
    relay = startup_material({**POINTERS, "live_relay": True, "sources": docs}, manifest)
    assert relay["profile"] == "running_relay"
    sections = [(e["source"], e["selector"].get("heading")) for e in relay["inventory"]["entries"]
                if e["selector"]["kind"] == "section"]
    assert sections == [("[ap:INPUT]", "Exact input")] + [("[ap:24ZVP5]", h) for h in RUNNING] + [
        ("[ap:9SMN82]", "The socket, the start and the return")]       # the six exact running-core sections
    assert all(f"Relay body for {heading}." in relay["text"] for heading in RUNNING) and "Socket rules." in relay["text"]
    assert "Relay body for Calibration." not in relay["text"]          # act supplements stay act reads
    assert "Preamble of relay guidance." not in relay["text"] and "Later rules." not in relay["text"]
    gaps = startup_material({**POINTERS, "init_model_page": None, "sources": docs}, manifest)
    assert any("model" in gap["reason"] for gap in gaps["unavailable"])   # no invented INIT model choice
    # a source-complete act read still discharges its real duty: CONSOLIDATION is no startup body, so it arrives whole
    consolidate = select_chunk({**POINTERS, "act": "CONSOLIDATE", "sources": docs}, manifest, witnesses)
    assert next(s for s in consolidate["delivery"] if s["source"] == "[ap:VL689Q]")["text"] == docs["[ap:VL689Q]"]["text"]
    # unknown metadata: the generic page form, decision mechanics, typed seat dependencies, focused self-fetch
    unknown = select_chunk({**POINTERS, "wake": "return", "seats": ["ADJUDICATOR"], "sources": docs}, manifest, witnesses)
    assert unknown["missing_specialization"] and unknown["focused_backstop"]
    assert {"every_act", "unknown_act", "audit_return"} <= set(unknown["matched_rules"])
    assert {"[ap:GPD1Z1]", "[ap:6CKACG]", "[ap:72KKU5]"} <= handles(unknown["selectors"])

    # off and an unknown act use the same lane-2 command; it reads Workflowy and the checkout and writes nothing
    import oc_conductor_loads as cli
    wf = _PointRead(docs)
    monkeypatch.setattr(cli, "CLIENT", lambda: wf)
    monkeypatch.setattr(cli, "CACHE_DIR", tmp_path / "startup-cache")

    async def pointers(program, client, *, base=None):
        assert program == "[ap:PROG]" and client is wf
        return deepcopy(POINTERS)
    monkeypatch.setattr(conductor_loads, "program_pointers", pointers)
    context_file = tmp_path / "act.json"
    context_file.write_text('{"wake": "return", "retained": []}', encoding="utf-8")
    assert cli.main(["chunk", "[ap:PROG]", "--context-file", str(context_file)]) == 0
    off_text = capsys.readouterr().out
    assert "Missing specialization: the act is unknown" in off_text and "Focused backstop:" in off_text
    assert "act-marker-[ap:6CKACG]" in off_text and "Matched rules: every_act, unknown_act" in off_text
    assert all(read[:2] == ("anchor", "point.read") and read[3] == 0 for read in wf.reads)   # whole-note reads only
    context_file.write_text('{"act": "CONSOLIDATE"}', encoding="utf-8")
    assert cli.main(["chunk", "[ap:PROG]", "--context-file", str(context_file), "--json"]) == 0
    known = __import__("json").loads(capsys.readouterr().out)
    assert not known["missing_specialization"] and "consolidate" in known["matched_rules"]
    assert any(s["source"] == "[ap:VL689Q]" and s["selector"] == {"kind": "note"} for s in known["delivery"])
    assert cli.main(["summary", "[ap:PROG]", "--json"]) == 0
    summary = __import__("json").loads(capsys.readouterr().out)
    assert summary["profile"] == "non_relay" and summary["inventory"]["witnesses"]
    assert [e["source"] for e in summary["inventory"]["entries"]] == CORE + FIXTURES
    with pytest.raises(SystemExit) as bad:
        cli.main(["chunk", "[ap:PROG]", "--context-file", "relative.json"])
    assert bad.value.code == 2
    capsys.readouterr()
    assert called == []


# ---------------------------------------------------------------- W4-D P5: the live pointer adapter reads O(1)

def test_program_pointers_use_the_light_context(monkeypatch):
    """The startup pointer adapter reads U1's O(1) ``_light_context``; the retired whole-tree ``_context`` is never
    called, and the returned pointer dict keeps every key ``startup_material`` binds."""
    from types import SimpleNamespace

    async def light(program, runtime):
        assert program == "[ap:PROG]" and runtime.engine_authority is True
        return {"program": program, "root": {"name": "A program root", "note": ""},
                "state": {"handle": "[ap:STATE]",
                          "value": {"stage_configuration": "[ap:POLICY]", "last_decision": ["[ap:DECIDED]"]}},
                "policy": {"decision": ["[ap:ACCEPTED]"], "purpose": ["[ap:PURPOSE]"]},
                "registry": [{"briefs": ["[ap:BRIEF1]"]}], "tree": {}, "root_children": []}

    async def retired(*_args, **_kwargs):
        raise AssertionError("program_pointers used the retired whole-tree context")

    import conductor_bookkeeping
    monkeypatch.setattr(conductor_bookkeeping, "_light_context", light)
    monkeypatch.setattr(conductor_bookkeeping, "_context", retired)
    monkeypatch.setattr(conductor_bookkeeping, "BookkeepingRuntime", lambda wf: SimpleNamespace(wf=wf))

    pointers = asyncio.run(conductor_loads.program_pointers("[ap:PROG]", object()))
    assert pointers == {
        "program": "[ap:PROG]", "program_root": "[ap:PROG]",
        "policy_source": "[ap:POLICY]", "state_source": "[ap:STATE]",
        "policy": {"decision": ["[ap:ACCEPTED]"], "purpose": ["[ap:PURPOSE]"]},
        "semantic_state": {"stage_configuration": "[ap:POLICY]", "last_decision": ["[ap:DECIDED]"]},
        "registry_row": {"briefs": ["[ap:BRIEF1]"]},
        "purpose_sources": ["[ap:PURPOSE]"],
        "decision_inputs": {"last_decision": ["[ap:DECIDED]"], "policy": ["[ap:ACCEPTED]"]},
    }


# ---------------------------------------------------------------- U3 P3's half of the packet row ([ap:1AJIEE] §6.4)

from test_switchboard_conductor_forks import env, fork_rows, land, qualify, run_child  # noqa: E402,F401


def test_packet_has_current_semantics_and_previous_job(env, monkeypatch):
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

    # P4's half: two more fork pages on a base whose startup inventory is recorded (§6.7 residency, the
    # whole-current-baton rule); between them the baton and one standing page change while the base sleeps
    from engine.switchboard import return_actions
    run_child(env, second["id"])
    land(env, second["id"], "[ap:THREADB]", decided="Thread B: hold the audit until 14:30 UTC.")
    run_child(env, second["id"])
    env.policy["fork_batch"] = 9                          # the base keeps sleeping: no fork_batch wake in this half
    manifest = load_manifest()
    docs = program_sources(manifest)

    def material(program, act):
        current = {**docs, "[ap:STATE]": doc(env.notes["[ap:STATE]"], "[ap:STATE]", 100 + len(env.notes["[ap:STATE]"]))}
        recorded = {k: v for k, v in deepcopy(POINTERS).items() if k != "init_model_page"}   # U1 records no model page
        return {**recorded, **act, "sources": current}
    monkeypatch.setattr(env.F, "MATERIAL", material)
    startup = startup_material(material("[ap:PROG]", {"init_model_page": "[ap:P7G3HA]"}), manifest)["inventory"]
    monkeypatch.setattr(env.F, "BASE_INVENTORY", lambda program, base: startup if base == "cc-conductor" else None)
    qualify(env, "ses_t3", at=1_900_000_000.0 + 600)
    third = fork_rows(env)[-1]
    run_child(env, third["id"])
    packet = env.native.launched[-1]["packet"]
    assert "Unchanged since your inherited whole copy" in packet and startup["baton"]["source_digest"] in packet
    assert "Collect thread B." not in packet                                           # identified, not duplicated
    assert "core-marker" not in packet and "fixture-marker" not in packet             # standing bodies stay inherited
    assert "The generated card is inherited unchanged" in packet
    assert "withdrawn:" not in packet and "new: " not in packet   # the base's own INIT model page, reused
    assert "Thread B: hold the audit" in packet and "Build the parser, then stop." in packet
    land(env, third["id"], "[ap:THREADC]", decided="Thread C: accept.")
    run_child(env, third["id"])

    # the base sleeps on; the baton and the policy page change; the next fork's base still lacks both
    env.notes["[ap:STATE]"] = "```yaml\nconductor_state:\n  next_step: Collect thread D.\n```\n"
    docs["[ap:POLICY]"] = doc("Policy, second version: tests are owed before the audit.\n", "[ap:POLICY]", 101)
    monkeypatch.setattr(env.F, "BASE_INVENTORY", None)    # production's default: carried from this base's actions
    qualify(env, "ses_t4", at=1_900_000_000.0 + 900)
    fourth = fork_rows(env)[-1]
    run_child(env, fourth["id"])
    packet = env.native.launched[-1]["packet"]
    assert "One complete current replacement" in packet and "Collect thread D." in packet
    assert startup["baton"]["source_digest"] in packet                                # the prior witness, named
    assert "changed: [ap:POLICY]" in packet and "Policy, second version" in packet     # its complete replacement
    assert "core-marker" not in packet and "fixture-marker" not in packet
    assert "Thread C: accept." in packet                                               # every pending decision
    evidence = [return_actions._row(env.store, r["id"], by_id=True)["evidence"] for r in (third, fourth)]
    assert evidence[0]["base_inventory"] == evidence[1]["base_inventory"] == startup   # a fork's reads never update it
    assert evidence[1]["packet_witness"]["baton"] == "replaced"
    assert evidence[1]["packet_witness"]["standing"]["changed"]
    keys = [q["source_key"] for q in digest.queued(env.store, "[ap:PROG]")]
    assert keys == [f"fork:{r['id']}:delta" for r in (first, second, third)]          # read, never taken
    assert env.adapter.sent == []
