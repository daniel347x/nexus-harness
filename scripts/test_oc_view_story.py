"""Offline story, source-cut and native-hour cases; no live Workflowy/model calls."""
import asyncio
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import sqlite3
from types import SimpleNamespace
from uuid import UUID

import pytest
import yaml

import oc_view_story as S


NOW = 1_794_000_000


def uid(number):
    return str(UUID(int=number))


def node(number, core, title, note="", *, parent=1, tags=(), created=None, modified=None, **extra):
    return {"id": uid(number), "name": f"[ap:{core}] {title}" + "".join(" #" + tag for tag in tags),
            "parent_id": uid(parent) if parent is not None else None, "note": note,
            "created_at": NOW - 5000 if created is None else created,
            "modified_at": NOW - 1000 if modified is None else modified, "completed": False, **extra}


def root(interface=None, *, policy=None, quick=None):
    data = {"program_interface": interface or {"sessions": []}}
    if policy is not None:
        data["policy"] = policy
    if quick is not None:
        data["quick_state"] = quick
    note = "```yaml\n" + yaml.safe_dump(data, sort_keys=False, allow_unicode=True) + "```\n"
    return node(1, "PROG01", "Program: understand the whole journey", note, parent=None)


def program(count=3):
    registry = [{"number": number, "opencode_session_id": f"ses_{number}", "state": "handed_off",
                 "report": f"[ap:RP{number:04d}]", "briefs": "[ap:BRIEF1]" if number < count else ["[ap:BRIEF1]", "[ap:BRIEF2]"]}
                for number in reversed(range(1, count + 1))]
    interface = {"seed": {"skyview": {"handle": "[ap:SKY001]"}}, "sessions": registry}
    rows = [root(interface), node(2, "SKY001", "SkyView", "Dan wants perspective before the tip."),
            node(3, "BRIEF1", "First Brief", "The actual assignment."),
            node(4, "BRIEF2", "Current Brief", "Explain what remains.")]
    rows.extend(node(100 + number, f"RP{number:04d}", f"Report {number}",
                     f"REPORT BODY {number}\n\n## Dated continuation\nCONTINUATION BODY {number}\n",
                     tags=["prog-report--expand"], created=NOW - 10000 + number, modified=NOW - 100 + number)
                for number in range(1, count + 1))
    return rows, interface


def native(mid, at, text, kind="assistant"):
    return {"id": mid, "type": kind, "time": {"created": at * 1000},
            "content": [{"type": "text", "text": text}] if kind == "assistant" else [], "text": text}


def step(mid, at, text=""):
    """An assistant message beside a tool call: a step inside its round, never its end."""
    message = native(mid, at, text)
    message["content"].append({"type": "tool", "name": "bash", "state": {"status": "completed", "input": {"command": "ls"}}})
    message["finish"] = "tool-calls"
    return message


def scry(rows):
    children = {}
    for source in rows:
        if source.get("parent_id") is not None:
            children.setdefault(source["parent_id"], []).append(source)

    def branch(source):
        return {**source, "children_status": "complete", "children": [branch(child) for child in children.get(source["id"], [])]}

    first = rows[0]
    return {"root": first, "children": [branch(child) for child in children.get(first["id"], [])],
            "node_count": len(rows), "export_root_children_status": "complete"}


LIVE_SCRY = {"size_limit": 0, "allow_anchor_dock": True, "include_archives": False}
ARCHIVE_PEEK = {"recursive": True, "descend_policy": "all", "include_completed": True, "include_archives": True,
                "detail": "full"}


def peek(rows, archived=()):
    """The root's metadata-only, archive-inclusive peek: every node below the root, no notes, plus `archived` rows."""
    return {"success": True, "rows": [{"uuid": row["id"], "parent_id": row.get("parent_id"), "name": row["name"],
                                       "title": row["name"].split(" #")[0], "descendant_count": row.get("descendant_count", 0),
                                       "subtree_bytes": row.get("subtree_bytes", len(row["name"]) + len(row.get("note") or ""))}
                                      for row in [*rows[1:], *archived]]}


class FakeWF:
    def __init__(self, rows, external=(), *, reply=None, failures=None, archived=()):
        self.rows = rows
        self.reply = scry(rows) if reply is None else reply
        self.external = {row["ap_id"] if row.get("ap_id") else row["name"].split()[0]: row for row in external}
        self.external.update({rows[0]["name"].split()[0]: rows[0]})
        self.calls = []
        self.failures = failures or {}
        self.archived = list(archived)

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if family == "node" and verb == "scry":
            return json.dumps(self.reply)
        if family == "anchor" and verb == "dock.peek" and params.get("recursive"):
            return json.dumps(peek(self.rows, self.archived))
        if family == "node" and verb == "ancestors":
            row = self.external[params["node_handle"]]
            return json.dumps({"rows": [{key: value for key, value in row.items() if key != "note"}]})
        raise AssertionError((family, verb, params))

    async def read_note_text(self, handle):
        self.calls.append(("node", "read", {"node_handle": handle, "max_lines": 0}))
        if handle in self.failures:
            raise RuntimeError(self.failures[handle])
        row = self.external[handle]
        banner = "⚠️⚠️⚠️ ARCHIVED NODE · fixture archive\n" if row.get("archived") else ""
        return banner + row["name"] + "\n" + row["note"]


def _registry_rows(rows):
    """The root note's raw ``program_interface.sessions`` rows (W4-A: this is what Room.tenures answers with)."""
    from oc_view import extract_yaml_block
    note = (rows[0] if rows else {}).get("note") or ""
    block = extract_yaml_block(note, "program_interface") or {}
    interface = block.get("program_interface") if isinstance(block, dict) else {}
    return list((interface or {}).get("sessions") or [])


def gather(rows, *, interface=None, **kwargs):
    wf = kwargs.pop("wf", None) or FakeWF(rows)
    # W4-A: the registry is seats_tenures via Room; these cases describe it in the root note they already build.
    original = S._all_room_tenures
    S._all_room_tenures = lambda program: _registry_rows(rows)
    try:
        return asyncio.run(S.gather_program("[ap:PROG01]", wf=wf,
                                            current={"text": "", "messages": [], "errors": []}, **kwargs)), wf
    finally:
        S._all_room_tenures = original


def test_complete_numeric_registry_does_not_depend_on_native_survival_and_reports_are_whole():
    rows, interface = program(12)
    result = S.select_sources(rows, interface, sessions=[{"id": "ses_12"}])
    assert [entry["number"] for entry in result["registry"]] == list(range(1, 13))
    reports = [item for item in result["items"] if item["class"] == "report"]
    assert [item["conductor"] for item in reports] == list(range(1, 13))
    assert all(item["full"] for item in reports)
    for number in range(1, 13):
        assert result["text"].count(f"REPORT BODY {number}\n") == 1
        assert result["text"].count(f"CONTINUATION BODY {number}\n") == 1
    assert result["watermark"] == {"conductor": 12, "report": "[ap:RP0012]", "modifiedAt": NOW - 88}
    assert len(result["reportVersions"]) == 12
    assert len([item for item in result["items"] if item["id"] == uid(3)]) == 1
    assert result["text"].index("SkyView") < result["text"].index("REPORT BODY 1\n")
    assert "Now:" not in result["text"]


def test_shared_parser_normalizes_scalar_list_briefs_both_bindings_and_reservations():
    cc = "cc-12345678-1234-1234-1234-123456789012"
    interface = {"sessions": [{"number": "10", "execution": {"backend": "claude", "id": cc}, "briefs": "[ap:BRIEF1]"},
                              {"number": "2", "opencode_session_id": "ses_old", "briefs": ["ap:BRIEF1"]},
                              {"number": 11, "opencode_session_id": None, "state": "registered"}]}
    result = S.select_sources([root(interface), node(3, "BRIEF1", "Brief", "read this")], interface)
    assert [entry["number"] for entry in result["registry"]] == [2, 10, 11]
    assert result["registry"][1]["backend"] == "claude"
    assert result["registry"][1]["sessionId"] == cc
    assert result["registry"][2]["reservation"]
    assert result["watermark"]["conductor"] is None
    assert len([item for item in result["items"] if item["id"] == uid(3)]) == 1


def test_recursive_completed_and_child_dock_decisions_retain_attribution_and_modification_time():
    rows, interface = program(3)
    rows += [node(20, "SCOPE1", "Unit 2, the gapless proxy handoff", tags=["prog-unit", "wfy-ns--local"], completed=True),
             node(21, "DEC001", "DECISION: redesign the proxy", "Conductor -002 ruled: keep the original proof.",
                  parent=20, tags=["prog-decision--expand"], completed=True, created=NOW - 3000, modified=NOW - 20),
             node(22, "DEC002", "DECISION: later repair", "Evidence: [ap:RP0003]", parent=20,
                  tags=["prog-decision"], created=NOW - 2500),
             node(23, "DEC003", "DECISION: interval attribution", "No uniform author field.", parent=20,
                  tags=["prog-decision"], created=NOW - 3500),
             node(24, "DEC004", "DECISION: legacy uncertainty", "An older unassigned ruling.", parent=20,
                  tags=["prog-decision"], created=NOW - 20000)]
    sessions = [{"id": f"ses_{number}", "time": {"created": (NOW - 5000 + number * 1000) * 1000}} for number in range(1, 4)]
    result = S.select_sources(rows, interface, sessions=sessions)
    decisions = {item["id"]: item for item in result["items"] if item["class"] == "decision"}
    assert decisions[uid(21)]["conductor"] == 2
    assert decisions[uid(21)]["modifiedAt"] == NOW - 20
    assert decisions[uid(21)]["createdAt"] == NOW - 3000
    assert decisions[uid(22)]["conductor"] == 3
    assert decisions[uid(23)]["conductor"] == 1
    assert "uncertain" in decisions[uid(23)]["attribution"]
    assert decisions[uid(24)]["conductor"] is None
    assert "unassigned" in decisions[uid(24)]["attribution"]
    assert all(item["full"] for item in decisions.values())
    assert "Unit 2, the gapless proxy handoff" in result["text"]


def test_decisions_can_be_attributed_by_a_report_pointer_to_the_decision():
    rows, interface = program(2)
    rows[-1]["note"] += "\nRuling and reason: [ap:DEC001]\n"
    rows += [node(21, "DEC001", "A ruling", "A decision with no author field.", tags=["prog-decision"])]
    decision = next(item for item in S.select_sources(rows, interface)["items"] if item["class"] == "decision")
    assert decision["conductor"] == 2
    assert decision["attribution"] == "report evidence reference"


def test_reference_normalization_preserves_the_ap_prefix_and_deduplicates_identity():
    assert S._references("[AP:human1], [ap:HUMAN1] and [ap:NAV001]") == ["[ap:HUMAN1]", "[ap:NAV001]"]


def test_whole_ledger_including_curation_and_conflicting_stale_overlays_is_carried_without_adjudication():
    rows, interface = program(1)
    ledger = "# Ledger\n| item | state |\n| L1 | open |\n\n## Curation\nL1 discharged after certification.\n"
    rows += [node(30, "LEDGER", "Ledger", ledger),
             node(31, "STATE1", "ConductorState", "```yaml\nconductor_state:\n  pending_halt: provider recovery\n```\n")]
    rows[-3]["note"] += "\nProvider recovered; the unit is certified.\n"
    result = S.select_sources(rows, interface, card={"result": {"text": "HALT on provider recovery", "at": NOW - 10000}})
    assert next(item for item in result["items"] if item["class"] == "ledger")["text"] == ledger
    assert "L1 discharged after certification." in result["text"]
    assert "HALT on provider recovery" in result["text"]
    assert "newer evidence and later Ledger dispositions" in result["text"]


def test_long_master_spec_selects_actual_plan_windows_and_preserves_scope_chain_names():
    rows, interface = program(2)
    spec = ("# MasterSpec\n\n## Original prompt\n" + "obsolete copied prompt " * 6000 +
            "\n## Purpose\nThe useful purpose.\n\n## Waves and units\n"
            "### Wave 1, reliable visibility\nUnit 2, the gapless proxy handoff; depends on Unit 1.\n"
            "### Important chain\nThe repair chain prevents a gap and ended with a proved handoff.\n")
    rows += [node(40, "MASTER", "MasterSpec", spec, tags=["prog-spec--expand"]),
             node(41, "CHAIN1", "Chain 3, repair the gap", "Reason: retain the original proof. Outcome: certified.", tags=["prog-chain"])]
    result = S.select_sources(rows, interface)
    selected = next(item for item in result["items"] if item["id"] == uid(40))
    assert not selected["full"]
    assert "obsolete copied prompt" not in selected["text"]
    assert "Wave 1, reliable visibility" in selected["text"]
    assert "depends on Unit 1" in selected["text"]
    assert "Outcome: certified." in result["text"]
    assert result["coverage"]["trimmed"]
    assert result["cut"]["nodes"][uid(40)]["omissions"]
    assert "Selected windows:" in result["text"]


def test_quick_assignment_and_actual_result_order_keep_partial_as_one_piece():
    rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"},
                 quick={"state": "done", "result": "[ap:LEG003]", "history_summary": "Three actual pieces, not waves."}),
            node(2, "JOB001", "Original job", "# Task\nThe original assignment.\n\n## Purpose\nMake the journey visible.\n\n## Result\nFirst piece landed.\n", tags=["prog-result"], created=NOW - 100),
            node(3, "LEG002", "Second piece", "Second assignment.\n\n## PARTIAL\nSame piece interrupted.\n\n## Result\nSame piece finished.\n", tags=["prog-result"], created=NOW - 300),
            node(4, "LEG003", "Third piece", "Third assignment.\n\n## Result\nLast piece landed.\n", tags=["prog-result"], created=NOW - 500)]
    result = S.select_sources(rows, {})
    assert [item["id"] for item in result["items"] if item["class"] == "quick_leg"] == [uid(2), uid(3), uid(4)]
    assert result["text"].count("The original assignment.") == 1
    assert result["text"].count("First piece landed.") == 1
    assert len([item for item in result["items"] if item["id"] == uid(3)]) == 1
    assert result["quick"]["state"] == "done"
    assert result["watermark"]["conductor"] is None
    assert not any(item["class"] in {"report", "ledger", "scope"} for item in result["items"])
    ranges = [window for item in result["items"] if item["id"] == uid(2) for window in item["ranges"]]
    assert ranges[0][1] < ranges[1][0]


def test_full_program_worker_results_are_guaranteed_leg_results_not_invented_quick_legs_or_ledgers():
    rows, interface = program(2)
    note = "A large unreferenced worker prompt. " * 15000 + "\n\n## Result\nTHE LEG'S OWN RESULT.\n\n## Proposals: none\n"
    rows += [node(20, "WORK01", "IMPLEMENTER · Ledger repair worker", note, tags=["prog-result"]),
             node(21, "WORK02", "Audit of MasterSpec", "This is an audit socket, not the current plan."),
             node(22, "WORK03", "IMPLEMENTER · still running", "Only the prompt so far.", tags=["prog-result"])]
    result = S.select_sources(rows, interface)
    assert not any(item["class"] in {"quick_leg", "ledger"} for item in result["items"])
    leg = next(item for item in result["items"] if item["id"] == uid(20))
    assert leg["class"] == "leg" and leg["priority"] == 0 and leg["section"] == "history"
    assert leg["text"].startswith("## Result\nTHE LEG'S OWN RESULT.") and leg["text"].endswith("## Proposals: none\n")
    assert "A large unreferenced worker prompt." not in result["text"]  # only the Result is guaranteed
    classes = {(item["id"], item["class"], item["selected"]) for item in result["inventory"] if item["id"] in (uid(20), uid(21), uid(22))}
    assert classes == {(uid(20), "leg", True), (uid(20), "working", False), (uid(21), "working", True), (uid(22), "working", True)}
    assert [(leg["handle"], leg["status"], leg["inPacket"]) for leg in result["legs"]] == [
        ("[ap:WORK01]", "result", True), ("[ap:WORK03]", "no Result yet", False)]


def test_full_program_leg_results_past_the_old_soft_target_are_all_whole_in_history_order():
    rows, interface = program(3)
    for number in range(9):
        conductor = number // 3 + 1
        rows.append(node(300 + number, f"LEG{number:03d}", f"RESULT · U{number:02d} · Leg {number % 3 + 1} · done · conductor -{conductor:03d}",
                         f"WORKER PROMPT {number}\n" + "p" * 5000 + f"\n\n## Result\nLEG RESULT {number} " + "r" * 60_000 + f" END {number}\n",
                         parent=40 + conductor, tags=["prog-result"], created=NOW - 4000 + number))
    rows += [node(40 + conductor, f"UNIT{conductor:02d}", f"📁 Unit U{conductor} · the unit's work", parent=1) for conductor in (1, 2, 3)]
    rows.append(node(50, "SCRTCH", "Unreferenced scratch", "Scratch prose " * 10_000))
    result = S.select_sources(rows, interface)
    # 540K characters of leg Results: the old soft target dropped legs past about 400K (priority 2/3 working notes).
    assert result["selectionTargetTokens"] * 4 < sum(len(row["note"]) for row in rows if "#prog-result" in row["name"])
    text = result["text"]
    for number in range(9):
        assert text.count(f"LEG RESULT {number} " + "r" * 60_000 + f" END {number}\n") == 1
        assert f"WORKER PROMPT {number}" not in text  # the prompt above stays a soft working note
    positions = [text.index(marker) for marker in ("REPORT BODY 1", "LEG RESULT 0", "LEG RESULT 2", "REPORT BODY 2",
                                                    "LEG RESULT 3", "LEG RESULT 5", "REPORT BODY 3", "LEG RESULT 6", "LEG RESULT 8")]
    assert positions == sorted(positions)  # history order: each leg beside its Conductor's report
    assert "Scratch prose" not in text  # the soft target still drops what it always dropped
    assert {item["class"] for item in result["coverage"]["omissions"] if "soft input target" in item["reason"]} == {"working"}
    legs = result["legs"]
    assert [leg["handle"] for leg in legs] == [f"[ap:LEG{number:03d}]" for number in range(9)]
    assert all(leg["status"] == "result" and leg["inPacket"] for leg in legs)
    assert legs[4]["unit"] == {"handle": "[ap:UNIT02]", "title": "📁 Unit U2 · the unit's work"}
    assert (legs[4]["leg"], legs[4]["conductor"], legs[4]["lines"][0]) == ("Leg 2", 2, 4)


def test_every_final_is_whole_and_guaranteed_in_history_order_and_an_open_scope_s_current_prefix_stands_in():
    rows, interface = program(3)
    rows[4]["note"] += "\nAccepted: [ap:FINAL1]\n"
    rows[5]["note"] += "\nAccepted: [ap:CHAINF] and [ap:FINAL2]\n"
    rows[6]["note"] += "\nStanding history: [ap:FINAL1]\n"  # cited again later: the first citing report places it
    rows += [node(40 + c, f"UNIT{c:02d}", f"📁 Unit U0{c} · the unit's work", parent=1) for c in (1, 2, 3)]
    rows += [node(50 + c, f"IMPL{c:02d}", f"📁 Implementation · U0{c}", parent=40 + c) for c in (1, 2, 3)]
    gate = "```yaml\ngate_record:\n  artifact: Consolidation\n  form: {form}\n  kind: FINAL\n  covers: {{scope: \"{scope}\"}}\n  status: accepted\n```\n\n"
    rows += [
        # Unit 1: a SYNTHESIZE FINAL whose title names no "Unit N", and the PREFIX it supersedes.
        node(60, "FINAL1", "⚖️ CONSOLIDATION · accepted · FINAL · covers U01 · rev 1 · SYNTHESIZE",
             "```yaml\ndispatch:\n  role: CONSOLIDATOR\n  kind: FINAL\n  covers: {scope: \"[ap:UNIT01]\"}\n```\n\nFINAL ONE "
             + "f" * 250_000 + " END ONE\n", parent=41, created=NOW - 9000),
        node(61, "PRE1A", "⚖️ CONSOLIDATION · accepted · PREFIX through Leg 1 · covers U01 · rev 1 · SYNTHESIZE",
             "OLD UNIT ONE PREFIX", parent=51, created=NOW - 9500),
        # Unit 2: a chain's SELECT FINAL (once a scope overlay) and a FINAL known only by its own gate record.
        node(70, "CHAIN2", "📁 Chain 1 · U02 · charter X", parent=52),
        node(71, "CHAINF", "⚖️ CONSOLIDATION · accepted · FINAL · covers U02 Chain 1 · rev 1 · SELECT [ap:LEG201]",
             gate.format(form="SELECT", scope="[ap:CHAIN2]") + "CHAIN FINAL BODY\n", parent=70, created=NOW - 8000),
        node(72, "FINAL2", "Handoff record · the closing account", gate.format(form="SYNTHESIZE", scope="[ap:UNIT02]")
             + "FINAL TWO " + "g" * 250_000 + " END TWO\n", parent=42, created=NOW - 7000),
        # Unit 3 is still open: its newest PREFIX is current, the earlier one superseded; an unfilled socket is a prompt.
        node(80, "PRE3A", "⚖️ CONSOLIDATION · accepted · PREFIX through Leg 1 · covers U03 · rev 1 · SYNTHESIZE",
             "OLD UNIT THREE PREFIX", parent=53, created=NOW - 3000),
        node(81, "PRE3B", "⚖️ CONSOLIDATION · DRAFT · PREFIX through Leg 2 · covers U03 · rev 1 · SYNTHESIZE",
             "CURRENT UNIT THREE PREFIX", parent=53, created=NOW - 2000),
        node(82, "DISP3", "⚖️ DISPATCHED · CONSOLIDATION · FINAL · covers U03 · sol61-xhigh", "Only the prompt.",
             parent=43, created=NOW - 1000),
        # An archived unit read by reference: its parent lies outside the inventory, so its scope is unknown (never
        # the program's, which would close the open unit 3) and its title's "covers U09" matches its own PREFIX.
        node(85, "ARCHF9", "📦 ⚖️ CONSOLIDATION · accepted · FINAL · covers U09 · rev 1 · SYNTHESIZE", "ARCHIVED UNIT NINE FINAL",
             parent=999, created=NOW - 9900, in_program=False),
        node(86, "ARCHP9", "📦 ⚖️ CONSOLIDATION · accepted · PREFIX through Leg 1 · covers U09 · rev 1 · SYNTHESIZE",
             "ARCHIVED UNIT NINE PREFIX", parent=998, created=NOW - 9950, in_program=False),
        node(90, "SCRTCH", "Unreferenced scratch", "Scratch prose " * 30_000)]
    result = S.select_sources(rows, interface)
    # 500K characters of FINALs: the old soft target kept the first and dropped the second (priority 2 working notes).
    assert result["selectionTargetTokens"] * 4 < 500_000
    text = result["text"]
    for body in ("FINAL ONE " + "f" * 250_000 + " END ONE\n", "FINAL TWO " + "g" * 250_000 + " END TWO\n",
                 "CHAIN FINAL BODY\n", "CURRENT UNIT THREE PREFIX"):
        assert text.count(body) == 1
    items = {item["handle"]: item for item in result["items"] if item["class"] == "consolidation"}
    assert set(items) == {"[ap:FINAL1]", "[ap:CHAINF]", "[ap:FINAL2]", "[ap:ARCHF9]", "[ap:PRE3B]"}
    assert all(item["priority"] == 0 and item["section"] == "history" and item["full"] for item in items.values())
    positions = [text.index(marker) for marker in ("REPORT BODY 1", "FINAL ONE", "REPORT BODY 2", "CHAIN FINAL BODY",
                                                    "FINAL TWO", "REPORT BODY 3", "CURRENT UNIT THREE PREFIX")]
    assert positions == sorted(positions)  # history order, each beside its scope's Conductor
    assert items["[ap:FINAL1]"]["attribution"] == ("the consolidator's FINAL · scope: 📁 Unit U01 · the unit's work "
                                                   "[ap:UNIT01] · the first report citing it")
    assert "the consolidator's FINAL · scope: as its title names it" in items["[ap:ARCHF9]"]["attribution"]
    for absent in ("OLD UNIT ONE PREFIX", "OLD UNIT THREE PREFIX", "ARCHIVED UNIT NINE PREFIX", "Scratch prose"):
        assert absent not in text
    reasons = {item["handle"]: item["reason"] for item in result["coverage"]["omissions"]}
    assert reasons["[ap:PRE1A]"] == reasons["[ap:ARCHP9]"] == "A PREFIX whose scope has its FINAL: the FINAL carries it forward"
    assert reasons["[ap:PRE3A]"] == "An earlier PREFIX: a later PREFIX at its scope carries it forward"
    assert "soft input target" in reasons["[ap:SCRTCH]"]  # the soft target still drops what it always dropped
    assert not any(item["class"] == "consolidation" for item in result["coverage"]["omissions"])
    assert next(item for item in result["inventory"] if item["handle"] == "[ap:DISP3]")["class"] == "working"
    assert result["measurements"]["consolidation"]["selected"]["items"] == 5  # in the one measured total
    assert result["measurements"]["consolidation"]["selected"]["characters"] > 500_000
    listed = [(entry["handle"], entry["kind"], entry["form"], entry["state"], (entry["scope"] or {}).get("handle"),
               entry["scopeKnown"], entry["conductor"], entry["inPacket"]) for entry in result["consolidations"]]
    assert listed == [("[ap:FINAL1]", "FINAL", "SYNTHESIZE", "accepted", "[ap:UNIT01]", True, 1, True),
                      ("[ap:CHAINF]", "FINAL", "SELECT", "accepted", "[ap:CHAIN2]", True, 2, True),
                      ("[ap:FINAL2]", "FINAL", "SYNTHESIZE", "accepted", "[ap:UNIT02]", True, 2, True),
                      ("[ap:ARCHF9]", "FINAL", "SYNTHESIZE", "accepted", None, False, None, True),
                      ("[ap:PRE3B]", "PREFIX", "SYNTHESIZE", "DRAFT", "[ap:UNIT03]", True, None, True)]


def test_legacy_fallback_is_qualified_and_self_bodies_are_not_duplicated_by_ancestors():
    rows = [root(), node(2, "WORK01", "Working notes", "A container's own explanation."),
            node(3, "WORK02", "Nested observation", "Unique nested self body.", parent=2)]
    result = S.select_sources(rows, {})
    assert result["text"].count("Unique nested self body.") == 1
    assert result["text"].count("A container's own explanation.") == 1
    assert "No numeric Conductor registry" in result["text"]
    assert result["coverage"]["status"] == "complete"


def test_human_selection_keeps_report_decision_and_navigator_explanations_not_every_worker_child():
    rows, interface = program(1)
    rows[-1]["note"] += "\nFor the human: [ap:HUMAN1]\nNavigator account: [ap:NAV001]\n"
    rows += [node(20, "HUMAN1", "For the human", "Why the plan changed.", parent=101, tags=["prog-human"]),
             node(21, "NAV001", "Navigator account", "The gap's reason and outcome.", tags=["prog-human"]),
             node(22, "WORKER", "Unrelated worker", "An unrelated prompt."),
             node(23, "HUMAN2", "For the human", "Every worker child must not enter.", parent=22, tags=["prog-human"])]
    result = S.select_sources(rows, interface)
    human = [item["id"] for item in result["items"] if item["class"] == "human"]
    assert human == [uid(20), uid(21)]
    assert any(item["id"] == uid(23) for item in result["coverage"]["omissions"])
    assert "Every worker child must not enter." not in result["text"]


def test_exact_unicode_rendered_measurements_and_identities_only_inventory():
    rows, interface = program(1)
    rows[-1]["note"] += "\né 🧭 e\u0301 中文\u2028Unicode separators are source text.\n"
    result = S.select_sources(rows, interface, card={"purpose": {"text": "Read é and 🧭.", "at": NOW}})
    assert result["coverage"]["characters"] == len(result["text"])
    assert result["coverage"]["bytes"] == len(result["text"].encode("utf-8"))
    assert result["coverage"]["estimatedTokens"] == math.ceil(len(result["text"]) / 4)
    assert result["coverage"]["bytes"] > result["coverage"]["characters"]
    for metric in ("characters", "bytes"):
        assert (sum(value["selected"][metric] for key, value in result["measurements"].items() if key != "framing")
                + result["measurements"]["framing"][metric]) == result["coverage"][metric]
    assert all("text" not in item and "note" not in item for item in result["inventory"])
    assert rows[-1]["note"] not in json.dumps(result["inventory"], ensure_ascii=False)
    report = next(item for item in result["items"] if item["class"] == "report")
    assert result["measurements"]["report"]["selected"]["bytes"] == len(S._render(report).encode("utf-8"))


def test_soft_selection_drops_working_fallback_before_any_original_report_or_current_overlay():
    rows, interface = program(2)
    rows[4]["note"] = "Original trajectory.\n" + "primary evidence " * 30000
    rows += [node(40, "WORK01", "Unreferenced scratch", "Repeated prompt " * 30000),
             node(41, "STATE1", "ConductorState", "Current tip is intact.")]
    result = S.select_sources(rows, interface)
    assert [item["conductor"] for item in result["items"] if item["class"] == "report"] == [1, 2]
    assert "Original trajectory." in result["text"]
    assert "Current tip is intact." in result["text"]
    assert "Repeated prompt " not in result["text"]
    assert result["estimatedTokens"] > result["selectionTargetTokens"]
    assert any(item["id"] == uid(40) and "soft input target" in item["reason"] for item in result["coverage"]["omissions"])


def test_delta_sees_an_old_continuation_even_at_a_coarse_clock_tie_and_leaves_unchanged_overlays_to_the_base():
    rows, interface = program(3)
    rows += [node(30, "LEDGER", "Ledger", "Old cell.\n\n## Curation\nThe later fate settles it.\n")]
    before = S.select_sources(rows, interface)
    changed = deepcopy(rows)
    changed[4]["note"] += "\nA newly appended continuation of old Conductor -001.\n"
    delta = S.select_sources(changed, interface, previous_cut=before["cut"], delta=True)
    assert delta["changed"] is True
    assert [item["conductor"] for item in delta["items"] if item["class"] == "report"] == [1]
    assert "CONTINUATION BODY 1" in delta["text"]
    assert "A newly appended continuation" in delta["text"]
    # Overlays (plans, scopes, the Ledger, state, the root) travel only when they changed.
    assert "The later fate settles it." not in delta["text"]
    assert not [item for item in delta["items"] if item["section"] in ("overlays", "orientation")]
    assert any(item["id"] == uid(30) and "Unchanged since the base" in item["reason"] for item in delta["coverage"]["omissions"])
    assert delta["purposeFingerprint"] == before["purposeFingerprint"]
    assert delta["cut"]["nodes"][uid(30)]["incorporated"]  # the base still holds the Ledger
    ledger = deepcopy(changed)
    ledger[-1]["note"] += "Curation: a newer disposition.\n"
    revised = S.select_sources(ledger, interface, previous_cut=before["cut"], delta=True)
    assert "Curation: a newer disposition." in revised["text"] and "The later fate settles it." in revised["text"]
    assert delta["cut"]["nodes"][uid(102)]["incorporated"]
    assert before["cut"]["nodes"][uid(101)]["modifiedAt"] == delta["cut"]["nodes"][uid(101)]["modifiedAt"]
    assert before["cut"]["nodes"][uid(101)]["fingerprint"] != delta["cut"]["nodes"][uid(101)]["fingerprint"]


def test_cut_ignores_movement_only_and_tracks_completion_without_invented_clocks():
    rows, interface = program(1)
    before = S.select_sources(rows, interface)
    moved = deepcopy(rows)
    moved[-1].update(parent_id=uid(999), modified_at=NOW)
    result = S.select_sources(moved, interface, previous_cut=before["cut"])
    assert result["changed"] is False
    moved[-1]["completed"] = True
    assert S.select_sources(moved, interface, previous_cut=before["cut"])["changed"] is True
    moved[-1].update(created_at=None, modified_at=None)
    version = S.select_sources(moved, interface)["cut"]["nodes"][uid(101)]
    assert version["createdAt"] is None and version["modifiedAt"] is None
    assert version["fingerprint"]


def test_unread_pending_is_distinct_from_deliberately_omitted_sources():
    rows, interface = program(1)
    rows += [node(40, "UNREAD", "Working note not read", None),
             node(41, "HUMAN1", "Unreferenced worker account", "This was deliberately not selected.", tags=["prog-human"])]
    result = S.select_sources(rows, interface)
    assert result["coverage"]["status"] == "partial"
    assert result["cut"]["nodes"][uid(40)]["pending"] is True
    assert result["cut"]["nodes"][uid(40)]["incorporated"] is False
    assert result["cut"]["nodes"][uid(41)]["pending"] is False
    assert result["cut"]["nodes"][uid(41)]["deliberatelyOmitted"]
    assert any(item["id"] == uid(40) for item in result["coverage"]["missing"])
    assert any(item["id"] == uid(41) for item in result["coverage"]["omissions"])


def test_purpose_fingerprint_ignores_card_stamps_and_appended_quick_result_not_assignment_edits():
    rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"}),
            node(2, "JOB001", "Job", "Assignment contract.\n\n## Result\nFirst result.\n", tags=["prog-result"])]
    first = S.select_sources(rows, {}, card={"purpose": {"text": "Perspective.", "at": NOW - 1000}})
    rows[1]["note"] += "\n## PARTIAL\nLater work on the same piece.\n"
    second = S.select_sources(rows, {}, card={"purpose": {"text": "Perspective.", "at": NOW}})
    assert first["purposeFingerprint"] == second["purposeFingerprint"]
    rows[1]["note"] = rows[1]["note"].replace("Assignment contract.", "Changed assignment contract.")
    assert first["purposeFingerprint"] != S.select_sources(rows, {}, card={"purpose": {"text": "Perspective."}})["purposeFingerprint"]


CARD = {"purpose": {"text": "Keep the proxy's handoff gapless.", "at": NOW - 9000, "by": "Manager-Session-290", "rev": 1},
        "result": {"text": "Unit 2 landed; the soak is still open.", "at": NOW - 3000, "by": "Conductor -003",
                   "state": "running"},
        "owed": {"items": ["Dan: choose the soak length", "Manager: send the restart message"], "at": NOW - 3000,
                 "by": "Conductor -003"}}
CARD_PARTS = ("Keep the proxy's handoff gapless.", "Unit 2 landed; the soak is still open.",
              "- Dan: choose the soak length", "- Manager: send the restart message")

# Room's policy envelope for a full program whose live StageConfiguration is [ap:STAGE1] (P6: Room's
# stage_config_handle is the one live authority; the root's program_interface seed is history, never re-promoted).
STAGE_POLICY = {"kind": "full", "stage_config_handle": {"handle": "[ap:STAGE1]"}}


def test_the_whole_card_heads_the_frame_in_the_packet_and_on_the_direct_prompt():
    """The 📇 card's Purpose, Result and both Owed items reach the packet (its orientation: the frame every gatherer
    reads inline; and its file) and the direct writer's prompt whole, once each, the Result and Owed under the dated
    snapshot label, ahead of the SkyView and the current Briefs. (On 429a0ad Owed was lost on both.)"""
    import oc_view_summary as W
    rows, interface = program(3)
    packet = S.select_sources(rows, interface, card=CARD)
    prompt = W.build_prompt(packet, card=CARD, current="Current tip", now=NOW)
    snapshot = (f"### Card Result/Owed (dated snapshot)\n\nResult · {S._clock(NOW - 3000)} · Conductor -003:\n"
                f"Unit 2 landed; the soak is still open.\n\nOwed · {S._clock(NOW - 3000)} · Conductor -003:\n"
                "- Dan: choose the soak length\n- Manager: send the restart message")
    assert packet["orientation"].startswith(f"### Card Purpose\n\nPurpose · {S._clock(NOW - 9000)} · "
                                            f"Manager-Session-290:\nKeep the proxy's handoff gapless.\n\n{snapshot}\n\n")
    assert "Card Result/Owed" not in packet["overlays"]
    for text in (packet["orientation"], packet["text"], prompt):
        for part in CARD_PARTS:
            assert text.count(part) == 1, part
    for text in (packet["text"], prompt):
        order = [text.index(marker) for marker in ("Keep the proxy's handoff", "- Manager: send the restart", "Dan wants "
                                                   "perspective", "Explain what remains", "REPORT BODY 1")]
        assert order == sorted(order)
    assert packet["measurements"]["card"]["selected"]["items"] == 1
    # The two other shapes the card takes: Owed none (a Result with nothing owed), and Owed without a Result.
    none = S.select_sources(rows, interface, card={**CARD, "owed": {"items": [], "at": NOW, "by": "Conductor -003"}})
    assert f"Owed · {S._clock(NOW)} · Conductor -003:\nnone" in none["orientation"]
    owed_only = {key: value for key, value in CARD.items() if key != "result"}
    alone = S.select_sources(rows, interface, card=owed_only)
    assert "### Card Result/Owed (dated snapshot)\n\nOwed · " in alone["orientation"] and "Unit 2 landed" not in alone["text"]
    assert W.build_prompt(alone, card=owed_only, now=NOW).count("- Dan: choose the soak length") == 1


def test_build_prompt_renders_a_card_part_the_bundle_lacks_with_the_same_renderer_at_the_frame():
    """A bundle that carries no card (a gatherer's selection whose packet frame was not attached) gets the missing
    parts from the one card renderer, in the frame's place; a part the bundle already carries is never repeated."""
    import oc_view_summary as W
    bare = {"handle": "[ap:PROG01]", "title": "Program", "orientation": "### skyview · [ap:SKY001] · SkyView\nBody.",
            "history": "History.", "overlays": "Ledger."}
    prompt = W.build_prompt(bare, card=CARD, now=NOW)
    assert S.card_frame(CARD) in prompt and prompt.index(S.card_frame(CARD)) < prompt.index("### skyview")
    for part in CARD_PARTS:
        assert prompt.count(part) == 1, part
    carried = {**bare, "orientation": S.frame_text(CARD, []) + "\n\n" + bare["orientation"]}
    assert W.build_prompt(carried, card=CARD, now=NOW).count("- Dan: choose the soak length") == 1
    gathered = {**bare, "orientation": "", "history": "", "overlays": "", "text": "## Orientation\n\n" + S.frame_text(CARD, [])}
    assert W.build_prompt(gathered, card=CARD, now=NOW).count("Keep the proxy's handoff gapless.") == 1


def test_an_extraordinarily_long_frame_sends_older_briefs_by_reference_then_crops_the_newest_brief_then_the_skyview():
    """Specification [ap:GMOCN3] §4 (fit_frame): within its limit the frame is untouched; over it, every current Brief
    but the newest becomes one reference line (handle, for -NNN, rev, size), then the newest Brief and then the
    SkyView are cropped head and tail around one line naming the whole text; the card stays whole, and the packet's
    items (its file) keep every text whole."""
    rows, interface = program(3)
    rows[1]["note"] = "S" * 30_000
    rows[2].update(name="[ap:BRIEF1] First Brief · rev 2", note="A" * 40_000, created_at=NOW - 6000)
    rows[3].update(note="B" * 20_000 + "MIDDLE" + "C" * 30_000, created_at=NOW - 3000)
    packet = S.select_sources(rows, interface, card=CARD)
    whole = packet["orientation"]
    assert S.fit_frame(packet, CARD, len(whole)) == (whole, None)
    # 1 · the older current Brief by reference is enough.
    text, record = S.fit_frame(packet, CARD, 90_000)
    assert record["byReference"] == ["[ap:BRIEF1]"] and record["cropped"] == [] and len(text) <= 90_000
    assert ("### B0002 · brief · [ap:BRIEF1] · First Brief · rev 2 · by reference here\n- [ap:BRIEF1] · for -003 · rev 2 · "
            "40,000 characters: a current Brief, not inline because the frame was over its limit; read it with "
            "node.read offset/limit.") in text
    assert "A" * 100 not in text and "S" * 30_000 in text and "MIDDLE" in text
    # 2 · then the newest Brief, head and tail around the handle line; the SkyView stays whole.
    text, record = S.fit_frame(packet, CARD, 60_000)
    assert [row["handle"] for row in record["cropped"]] == ["[ap:BRIEF2]"] and len(text) <= 60_000
    assert "characters elided: the whole text is [ap:BRIEF2]; read it with node.read offset/limit] …" in text
    assert "MIDDLE" not in text and "B" * 1000 in text and "C" * 1000 in text and "S" * 30_000 in text
    assert "its head and tail here, the middle elided" in text
    # 3 · then the SkyView too; the card stays whole and first.
    text, record = S.fit_frame(packet, CARD, 20_000)
    assert [row["handle"] for row in record["cropped"]] == ["[ap:BRIEF2]", "[ap:SKY001]"] and len(text) <= 20_000
    assert text.startswith(S.card_frame(CARD)) and all(text.count(part) == 1 for part in CARD_PARTS)
    assert "the whole text is [ap:SKY001]" in text and record["beforeCharacters"] == len(whole) > record["afterCharacters"]
    assert packet["orientation"] == whole
    assert [len(item["text"]) for item in packet["items"] if item["section"] == "orientation"] == [30_000, 40_000, 50_006]


def test_background_gather_is_one_complete_cached_program_read_with_no_unchanged_report_gets():
    rows, interface = program(12)
    result, wf = gather(rows)
    assert result["program"] == uid(1)
    assert result["gatheringAction"] == "regather"
    assert wf.calls == [("node", "scry", {"root_handle": "[ap:PROG01]", **LIVE_SCRY}),
                        ("anchor", "dock.peek", {"dock_handle": "[ap:PROG01]", **ARCHIVE_PEEK})]
    assert len([item for item in result["items"] if item["class"] == "report"]) == 12
    assert result["watermark"]["modifiedAt"] is not None


def test_outside_context_a_record_names_is_never_read_into_the_packet():
    rows, _ = program(2)
    rows[-1]["note"] += "\nWorking notes: [ap:OTHER1]\n"
    outside = node(80, "OTHER1", "Another program's report", "Context that remains available.\nFor the human: [ap:OTHER2]\n",
                   tags=["prog-report"])
    other_human = node(81, "OTHER2", "Other human", "Not this program's explanatory chain.", tags=["prog-human"])
    result, wf = gather(rows, wf=FakeWF(rows, external=[outside, other_human]))
    assert "Context that remains available." not in result["text"]
    assert uid(80) not in result["cut"]["nodes"]
    assert not any(params.get("node_handle") in ("[ap:OTHER1]", "[ap:OTHER2]")
                   or params.get("root_handle") in ("[ap:OTHER1]", "[ap:OTHER2]") for _, _, params in wf.calls)
    assert result["coverage"]["status"] == "complete"


def test_exact_report_human_body_duplicate_is_omitted_before_the_primary_report():
    rows, interface = program(1)
    body = rows[-1]["note"]
    rows[-1]["note"] += "\nFor the human: [ap:HUMAN1]\n"
    rows += [node(20, "HUMAN1", "For the human", body, parent=101, tags=["prog-human"])]
    result = S.select_sources(rows, interface)
    assert result["text"].count("REPORT BODY 1\n") == 1
    assert not any(item["id"] == uid(20) for item in result["items"])
    assert any(item["id"] == uid(20) and "Exact explanatory body" in item["reason"] for item in result["coverage"]["omissions"])


def test_guarded_incomplete_scry_is_not_parsed_as_complete_and_qualified_root_survives():
    rows, interface = program(1)
    incomplete = scry(rows)
    incomplete["export_root_children_status"] = "truncated"
    result, wf = gather(rows, wf=FakeWF(rows, reply=incomplete))
    assert result["coverage"]["status"] == "partial"
    assert "Complete cached program inventory unavailable" in result["text"]
    assert result["program"] == uid(1)
    assert len([call for call in wf.calls if call[:2] == ("node", "scry") and call[2].get("depth") is None]) == 1
    assert not any(verb in {"cache.refresh", "map.refresh"} for _, verb, _ in wf.calls)


def test_direct_guard_stub_is_pending_but_normal_output_file_prose_is_not_a_guard():
    rows, interface = program(1)
    external = rows.pop()
    external["note"] = "1 | first\n… [420 lines elided; read offset 20 limit 400]\n500 | last"
    result, _ = gather(rows, wf=FakeWF(rows, external=[external]))
    assert result["coverage"]["status"] == "partial"
    assert "420 lines elided" not in result["text"]
    assert not S._guarded("Use [output_file] for a saved artifact, not an evidence body.")
    with pytest.raises(RuntimeError, match="Artifact acknowledgement"):
        S._json_reply_if_object('{"mode":"file","output_file":"fixture.txt"}')


def test_packet_reuse_and_mechanical_supplement_require_exact_identity_version_and_windows():
    rows, interface = program(2)
    first, _ = gather(rows)
    reused, _ = gather(rows, packet=first)
    assert reused["gatheringAction"] == "reuse"
    partial = deepcopy(first)
    partial["items"] = [item for item in partial["items"] if item["id"] != uid(101)]
    supplemented, _ = gather(rows, packet=partial)
    assert supplemented["gatheringAction"] == "supplement"
    assert any(item["id"] == uid(101) and item["full"] for item in supplemented["items"])
    changed = deepcopy(rows)
    changed[4]["note"] += "New continuation.\n"
    updated, _ = gather(changed, packet=first)
    assert updated["gatheringAction"] == "supplement"
    assert "New continuation." in updated["text"]
    regathered, _ = gather(rows, packet=first, regather=True)
    assert regathered["gatheringAction"] == "regather"


def test_delta_gather_reuses_complete_cached_inventory_not_live_gets_for_old_reports():
    rows, interface = program(4)
    first, _ = gather(rows)
    rows[4]["note"] += "New old-report continuation.\n"
    delta, wf = gather(rows, previous_cut=first["cut"], delta=True)
    assert [item["conductor"] for item in delta["items"] if item["class"] == "report"] == [1]
    assert wf.calls == [("node", "scry", {"root_handle": "[ap:PROG01]", **LIVE_SCRY}),
                        ("anchor", "dock.peek", {"dock_handle": "[ap:PROG01]", **ARCHIVE_PEEK})]


def archived_unit(number=900, *, parent=1, descendants=155, size=22_826_942):
    """An archived subtree's root as the archive-inclusive peek lists it (its 📦 mark), under a live parent."""
    return {**node(number, "UNIT23", "📦 📁 Unit U23 · Selection, descriptor and view intent", parent=parent,
                   tags=["frozen"]), "descendant_count": descendants, "subtree_bytes": size}


def test_an_archived_subtree_under_a_live_root_is_named_never_read_back():
    """Conversation view's units archived for size made the archive-inclusive root read 161M characters: the root is
    read live-only, and each archived subtree under it is one deliberate omission the gatherer can read by handle."""
    rows, _ = program(3)
    unit = archived_unit()
    inner = {**archived_unit(901, parent=900, descendants=0, size=1_200_000), "name": "[ap:INSIDE] 📦 ⚖️ RESULT · inside"}
    bare = {**archived_unit(903, size=3_367_262, descendants=140), "name": "📦 📁 Unit U31 · One context service"}
    fresh = node(902, "FRESH1", "Created between the scry and the peek")  # not archived: never named
    wf = FakeWF(rows, archived=[unit, inner, bare, fresh])
    result, _ = gather(rows, wf=wf)
    assert [call[:2] for call in wf.calls] == [("node", "scry"), ("anchor", "dock.peek")]
    assert wf.calls[0][2]["include_archives"] is False
    omissions = [item for item in result["coverage"]["omissions"] if item["class"] == "archived subtree"]
    assert [item["handle"] for item in omissions] == ["[ap:UNIT23]", uid(903)]  # an AP-ID, else the UUID
    assert "156 nodes, 22.83M bytes" in omissions[0]["reason"] and "read it by handle" in omissions[0]["reason"]
    assert result["coverage"]["trimmed"] is True
    assert "Deliberate omission: [ap:UNIT23] · archived subtree · 📦 📁 Unit U23" in result["text"]
    assert f"Deliberate omission: {uid(903)} · archived subtree · 📦 📁 Unit U31 · One context service: archived " \
           "under the program (141 nodes, 3.37M bytes)" in result["text"]
    assert "RESULT · inside" not in result["text"] and "Created between" not in result["text"]


def test_a_program_with_nothing_archived_under_it_keeps_its_packet_and_an_unread_peek_is_said():
    rows, _ = program(3)
    plain, _ = gather(rows)
    assert not plain["coverage"]["omissions"] and "Source qualifications" not in plain["text"]
    assert "archived" not in plain["text"].lower()

    class Unpeekable(FakeWF):
        async def call(self, family, verb, params):
            if family == "anchor" and verb == "dock.peek":
                self.calls.append((family, verb, params))
                raise RuntimeError("daemon restarting")
            return await super().call(family, verb, params)

    unread, _ = gather(rows, wf=Unpeekable(rows))
    assert unread["coverage"]["status"] == "complete" and not unread["coverage"]["omissions"]
    assert ("Archived subtrees under the program: not checked (daemon restarting); any there are left out of this "
            "packet unnamed.") in unread["text"]
    assert unread["items"] == plain["items"]


def test_full_estimate_remains_large_when_a_due_delta_is_small():
    rows, interface = program(4)
    rows[4]["note"] += "Whole historical report " * 10000
    first = S.select_sources(rows, interface)
    rows[7]["note"] += "A small new continuation.\n"
    result = S.select_sources(rows, interface, previous_cut=first["cut"], delta=True)
    assert result["estimatedTokens"] < S.SMALL_TOKENS
    assert result["fullEstimatedTokens"] > S.SMALL_TOKENS
    assert result["fullEstimatedTokens"] == S.select_sources(rows, interface)["estimatedTokens"]
    assert result["fullSelection"]["characters"] > result["coverage"]["characters"]


class MetadataWF:
    def __init__(self, rows, *, incomplete=False):
        self.rows, self.calls, self.incomplete = rows, [], incomplete

    async def call(self, family, verb, params):
        self.calls.append((family, verb, params))
        if (family, verb) == ("anchor", "dock.peek"):
            metadata = []
            for source in self.rows[1:]:
                normalized = S.inventory_row(source)
                metadata.append({key: value for key, value in normalized.items() if key != "note"})
            first = S.inventory_row(self.rows[0])
            return json.dumps({"success": True, "rows": metadata, "count": len(metadata), "recursive": True,
                               "descend_policy": "all", "selection": {"completed_excluded": int(self.incomplete)},
                               "description": "INCIDENTAL ROOT DESCRIPTION MUST NOT BE RETURNED",
                               "root_metrics": {"self_bytes": first["self_bytes"]}})
        if (family, verb) == ("node", "ancestors"):
            first = self.rows[0]
            return json.dumps({"rows": [{key: value for key, value in first.items() if key != "note"}]})
        raise AssertionError("The metadata probe must not collect an AP body")


def test_metadata_probe_returns_fresh_identities_including_completed_archive_docks_without_bodies():
    rows, interface = program(2)
    rows += [node(20, "SCOPE1", "Unit 2, a named scope", "SECRET SCOPE BODY", tags=["prog-unit", "wfy-ns--local"], completed=True),
             node(21, "DEC001", "Archived ruling", "SECRET ARCHIVED BODY", parent=20, tags=["prog-decision"], archived=True)]
    first = S.select_sources(rows, interface)
    wf = MetadataWF(rows)
    result = asyncio.run(S.probe_program("[ap:PROG01]", wf=wf, previous_cut=first["cut"], purpose_sources=first["purposeSources"]))
    assert result["program"] == uid(1)
    assert result["changed"] is False and result["purposeChanged"] is False
    assert {item["id"] for item in result["inventory"]} == {row["id"] for row in rows}
    assert any(item["id"] == uid(20) and item["completed"] for item in result["inventory"])
    assert any(item["id"] == uid(21) and item["provenance"]["kind"] == "archive" for item in result["inventory"])
    serialized = json.dumps(result)
    assert "SECRET" not in serialized and "INCIDENTAL ROOT DESCRIPTION" not in serialized
    assert all("text" not in item and "note" not in item for item in result["inventory"])
    assert wf.calls[0] == ("anchor", "dock.peek", {"dock_handle": "[ap:PROG01]", "recursive": True,
                                                   "descend_policy": "all", "include_completed": True,
                                                   "include_archives": True, "detail": "full"})
    assert not any(verb in {"read", "scry", "cache.refresh", "map.refresh"} for _, verb, _ in wf.calls)


def test_metadata_probe_flags_brief_content_candidates_but_quick_assignment_changes_are_uncertain():
    rows, interface = program(1)
    first = S.select_sources(rows, interface)
    rows[3]["note"] += "Changed Brief contract."
    result = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows), previous_cut=first["cut"], purpose_sources=first))
    assert result["changed"] is True and result["purposeChanged"] is True
    assert uid(4) in result["purposeChangedSources"]
    quick_rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"}),
                  node(2, "JOB001", "Job", "Original assignment.\n\n## Result\nOne result.\n", tags=["prog-result"])]
    before = S.select_sources(quick_rows, {})
    quick_rows[1]["note"] += "Appended Result is not a new assignment.\n"
    probe = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(quick_rows), previous_cut=before["cut"], purpose_sources=before))
    assert probe["changed"] is True
    assert probe["purposeChanged"] is None
    assert probe["purposeUncertainSources"] == [uid(2)]


def test_metadata_probe_clock_only_move_is_unknown_not_certified_progress_and_gaps_stay_visible():
    rows, interface = program(2)
    first = S.select_sources(rows, interface)
    rows[-1].update(modified_at=NOW, parent_id=uid(999))
    result = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows), previous_cut=first["cut"], purpose_sources=first))
    assert result["changed"] is None
    assert uid(102) in result["uncertainSources"]
    rows.pop()
    gap = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows), previous_cut=first["cut"], purpose_sources=first))
    absent = next(item for item in gap["inventory"] if item["id"] == uid(102))
    assert not absent["observed"] and absent["pending"]
    assert absent["handle"] == "[ap:RP0002]"
    assert gap["coverage"]["status"] == "partial"
    assert gap["changed"] is None


def test_metadata_probe_incomplete_traversal_is_qualified_not_a_fresh_complete_inventory():
    rows, interface = program(1)
    result = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows, incomplete=True)))
    assert result["changed"] is None and result["purposeChanged"] is None
    assert result["coverage"]["status"] == "partial"
    assert result["errors"]


def test_outside_source_changes_remain_delta_context_not_program_triggers():
    rows, interface = program(1)
    rows[-1]["note"] += "\nNavigator account: [ap:EXTERN]\n"
    outside = node(90, "EXTERN", "Shared explanation", "Earlier outside context.",
                   parent=999, tags=["prog-human"], in_program=False)
    before = S.select_sources([*rows, outside], interface)
    outside.update(note="Revised outside context, not program progress.", modified_at=NOW)
    after = S.select_sources([*rows, outside], interface, previous_cut=before["cut"], delta=True)
    assert after["changed"] is False
    assert after["purposeFingerprint"] == before["purposeFingerprint"]
    version = after["cut"]["nodes"][uid(90)]
    assert not version["inProgram"] and version["incorporated"]
    assert version["fingerprint"] != before["cut"]["nodes"][uid(90)]["fingerprint"]
    assert outside["note"] in after["text"]
    rows[-1]["note"] += "\nA genuine program report continuation.\n"
    due = S.select_sources([*rows, outside], interface, previous_cut=before["cut"], delta=True)
    assert due["changed"] is True and outside["note"] in due["text"]
    assert "A genuine program report continuation." in due["text"]


def test_metadata_keeps_outside_domain_without_claiming_its_body_was_incorporated():
    rows, interface = program(1)
    rows[-1]["note"] += "\nNavigator account: [ap:EXTERN]\n"
    outside = node(90, "EXTERN", "Shared explanation", "Earlier outside context.",
                   parent=999, tags=["prog-human"], in_program=False)
    before = S.select_sources([*rows, outside], interface)
    outside.update(note="Revised outside context, not program progress.", modified_at=NOW)
    observed = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF([*rows, outside]),
                                          previous_cut=before["cut"], purpose_sources=before))
    assert observed["changed"] is False and not observed["changedSources"]
    version = observed["cut"]["nodes"][uid(90)]
    assert version["inProgram"] is False and version["pending"] and not version["incorporated"]
    item = next(item for item in observed["inventory"] if item["id"] == uid(90))
    assert item["inProgram"] is False and item["change"] is True
    missing = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows),
                                         previous_cut=before["cut"], purpose_sources=before))
    locator = next(item for item in missing["inventory"] if item["id"] == uid(90))
    assert locator["inProgram"] is False and not locator["observed"] and locator["pending"]
    assert uid(90) not in missing["cut"]["nodes"]
    assert uid(90) in missing["uncertainSources"] and missing["changed"] is None


@pytest.mark.parametrize("kind", ["registry-report", "actual-job"])
def test_primary_record_ownership_is_distinct_from_discovery_and_metadata_incorporation(kind):
    if kind == "registry-report":
        rows, interface = program(1)
        record = rows.pop()
    else:
        rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"})]
        interface = {}
        record = node(90, "JOB001", "Actual external job", "Assignment.\n\n## Result\nWork.\n", parent=999)
    record.update(parent_id=uid(999), in_program=False)
    before = S.select_sources([*rows, record], interface)
    assert before["cut"]["nodes"][record["id"]]["inProgram"] is False
    assert before["cut"]["nodes"][record["id"]]["programRecord"] is True
    record["note"] += "A program continuation, not a new assignment.\n"
    record["modified_at"] = NOW
    observed = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF([*rows, record]),
                                          previous_cut=before["cut"], purpose_sources=before))
    assert observed["changed"] is True and record["id"] in observed["changedSources"]
    version = observed["cut"]["nodes"][record["id"]]
    assert version["programRecord"] is True and version["inProgram"] is False
    assert version["pending"] and not version["incorporated"] and version["fingerprint"] is None
    missing = asyncio.run(S.probe_program("[ap:PROG01]", wf=MetadataWF(rows),
                                         previous_cut=before["cut"], purpose_sources=before))
    locator = next(item for item in missing["inventory"] if item["id"] == record["id"])
    assert locator["programRecord"] is True and locator["inProgram"] is False
    assert locator["pending"] and not locator["observed"] and record["id"] not in missing["cut"]["nodes"]


def test_gather_injects_current_unreported_material_and_cut_message_ids():
    rows, interface = program(1)
    wf = FakeWF(rows)
    current = {"text": "The current Conductor is working beyond the last report.",
               "messages": [{"id": "msg_current", "sessionId": "ses_2", "at": NOW, "text": "Unreported work."}], "errors": []}
    result = None
    original = S._all_room_tenures
    S._all_room_tenures = lambda program: _registry_rows(rows)   # W4-A: the registry is Room's tenures
    try:
        result = asyncio.run(S.gather_program("[ap:PROG01]", wf=wf, current=current))
    finally:
        S._all_room_tenures = original
    assert result["text"].endswith(current["text"])
    assert result["cut"]["messages"]["msg_current"]["at"] == NOW
    assert result["cut"]["messages"]["msg_current"]["incorporated"]


def test_recent_reads_the_whole_hour_not_newest_five_or_400_and_converts_native_clocks():
    registry = [{"number": 1, "opencode_session_id": "ses_old"}, {"number": 2, "opencode_session_id": "ses_current"}]
    sources = {"ses_old": [native(f"old_{number}", NOW - 3000 + number, f"old text {number}") for number in range(50)],
               "ses_current": [native(f"current_{number}", NOW - 2000 + number, f"current text {number}") for number in range(550)]}
    sources["ses_current"] += [native("too_old", NOW - 3601, "not in the hour"), native("future", NOW + 1, "future"),
                               native("user", NOW - 10, "user text", "user")]
    calls = []

    def read(sid, *, since):
        calls.append((sid, since))
        return sources[sid]

    result = S.recent_messages({}, registry=registry, now=NOW, read_messages=read, budget=200000)
    assert calls == [("ses_old", NOW - 3600), ("ses_current", NOW - 3600)]
    assert len(result["messages"]) == 600
    assert result["messages"][0]["at"] == NOW - 3000
    assert result["messages"][-1]["at"] == NOW - 1451
    assert result["messages"][-1]["conductor"] == 2
    assert result["omittedMessages"] == result["omittedBytes"] == 0
    assert result["asOf"] == NOW and result["since"] == NOW - 3600


def test_recent_deduplicates_ids_and_includes_quick_primary_not_helpers():
    members = [{"id": "ses_primary", "metadata": {"kind": "seat", "socket": "[ap:SOCKET]"}, "time": {"updated": NOW * 1000}},
               {"id": "ses_helper", "metadata": {"kind": "helper"}, "time": {"updated": (NOW + 1) * 1000}}]
    row = {"entry": SimpleNamespace(members=members, conductors=[], numbers={}),
           "quick": {"worker_sessions": ["ses_primary"], "active_socket": "[ap:SOCKET]"}}
    registry = [{"number": 1, "opencode_session_id": "ses_old"}, {"number": 2, "opencode_session_id": "ses_new"}]
    calls = []

    def read(sid):
        calls.append(sid)
        return [native("shared", NOW - 200, "A copied message."), native(sid, NOW - 100, f"Own words from {sid}.")]

    result = S.recent_messages(row, registry=registry, now=NOW, read_messages=read)
    assert calls == ["ses_old", "ses_new", "ses_primary"]
    assert [message["id"] for message in result["messages"]].count("shared") == 1
    assert any(message["sessionId"] == "ses_primary" and message["conductor"] is None for message in result["messages"])
    assert not any("ses_helper" in message["sessionId"] for message in result["messages"])


def test_recent_total_utf8_budget_includes_frames_and_retains_newest_chronological_suffix():
    messages = [native(f"m_{number:03d}", NOW - 1000 + number, f"HEAD {number} " + "é🧭" * 500 + f" TAIL {number}") for number in range(40)]
    result = S.recent_messages({}, registry=[{"number": 7, "opencode_session_id": "ses_current"}], now=NOW,
                               read_messages=lambda sid: messages)
    assert len(result["text"].encode("utf-8")) <= S.RECENT_BYTES
    assert result["messages"][-1]["id"] == "m_039"
    assert [message["at"] for message in result["messages"]] == sorted(message["at"] for message in result["messages"])
    ids = [int(message["id"].split("_")[1]) for message in result["messages"]]
    assert ids == list(range(ids[0], 40))
    assert result["omittedMessages"] == 40 - len(result["messages"])
    assert result["omittedBytes"] > 0
    assert "UTF-8 source bytes" in result["text"]


def test_large_individual_recent_message_keeps_head_and_tail_with_exact_omitted_source_bytes():
    text = "KEEP THE HEAD 🧭 " + "é" * 10000 + " KEEP THE TAIL 中文"
    result = S.recent_messages({}, registry=[{"number": 1, "opencode_session_id": "ses_current"}], now=NOW,
                               read_messages=lambda sid: [native("giant", NOW - 10, text)], budget=2000)
    assert len(result["text"].encode("utf-8")) <= 2000
    assert len(result["messages"]) == 1 and result["messages"][0]["cropped"]
    shown = result["messages"][0]["text"]
    assert shown.startswith("KEEP THE HEAD 🧭 ")
    assert shown.endswith(" KEEP THE TAIL 中文")
    match = S.re.search(r"\n… \[omitted (\d+) UTF-8 bytes from the middle\] …\n", shown)
    head, tail = shown[:match.start()], shown[match.end():]
    expected = len(text.encode("utf-8")) - len((head + tail).encode("utf-8"))
    assert result["omittedBytes"] == int(match[1]) == expected
    assert result["omittedMessages"] == 0


def test_recent_missing_native_sources_are_errors_not_old_messages_or_ap_reads():
    def read(sid):
        if sid == "ses_missing":
            raise OSError("native history unavailable")
        return [native("old", NOW - 7200, "Do not relabel an old message.")]

    result = S.recent_messages({}, registry=[{"number": 1, "opencode_session_id": "ses_missing"},
                                             {"number": 2, "opencode_session_id": "ses_old"}], now=NOW, read_messages=read)
    assert not result["messages"]
    assert result["errors"] and "ses_missing" in result["text"]
    assert "Do not relabel an old message." not in result["text"]
    assert result["omittedMessages"] == 0


def test_recent_unknown_clock_is_a_named_gap_not_an_old_message_relabelled_now():
    message = {"id": "missing_clock", "type": "assistant", "content": [{"type": "text", "text": "Unknown clock text."}]}
    result = S.recent_messages({}, registry=[{"number": 1, "opencode_session_id": "ses_one"}], now=NOW,
                               read_messages=lambda sid: [message])
    assert not result["messages"]
    assert "missing_clock" in result["errors"][0]
    assert "Unknown clock text." not in result["text"]


def test_recent_since_account_does_not_hide_existence_of_hour_messages():
    source = [native("before", NOW - 1000, "Before account."), native("after", NOW - 100, "After account.")]
    result = S.recent_messages({}, registry=[{"number": 1, "opencode_session_id": "ses_one"}], now=NOW,
                               since_account=NOW - 500, read_messages=lambda sid: source)
    assert [message["id"] for message in result["messages"]] == ["before", "after"]
    assert "1 hour message(s) predate" in result["text"]


def test_current_generation_material_is_uncropped_and_keeps_current_turn_even_when_old():
    text = "CURRENT HEAD " + "🧭" * 30000 + " CURRENT TAIL"
    source = [native("older_history", NOW - 10000, "Unneeded old transcript."),
              native("incoming", NOW - 9000, "Current turn starts", "user"),
              step("old_current", NOW - 8000, "The current turn began before the live hour."),
              native("new_current", NOW - 100, text)]
    row = {"registry": [{"number": 1, "opencode_session_id": "ses_one"}], "now": NOW,
           "read_messages": lambda sid: source}
    result = S.current_material(row)
    assert [message["id"] for message in result["messages"]] == ["old_current", "new_current"]
    assert text in result["text"]
    assert len(result["text"].encode("utf-8")) > S.RECENT_BYTES
    assert "Unneeded old transcript." not in result["text"]
    assert all(not message["cropped"] for message in result["messages"])


def test_current_and_recent_exclude_known_copied_fork_history_before_native_birth():
    source = [native("copied", NOW - 1000, "Copied Manager discussion, not the worker's own update."),
              native("own", NOW - 100, "The worker's own current update.")]
    row = {"quick": {"worker_sessions": ["ses_primary"]}, "now": NOW,
           "sessions": [{"id": "ses_primary", "time": {"created": (NOW - 500) * 1000}, "metadata": {"kind": "seat"}}],
           "read_messages": lambda sid: source}
    current = S.current_material(row)
    recent = S.recent_messages(row, now=NOW, read_messages=lambda sid: source)
    assert [message["id"] for message in current["messages"]] == ["own"]
    assert [message["id"] for message in recent["messages"]] == ["own"]
    assert "Copied Manager discussion" not in current["text"] + recent["text"]


def test_a_round_s_substance_written_beside_a_tool_call_reaches_current_material_whole():
    substance = "THE SUBSTANCE: U57 is blocked on the CV-38 browser check."
    # The substance beside a tool call, a background shell completing mid-round, then a one-line final reply.
    midround = [native("ask", NOW - 9000, "Assess U57.", "user"), step("substance", NOW - 8000, substance),
                native("shell", NOW - 7500, "<shell state=completed>", "synthetic"), step("tool_only", NOW - 7400),
                native("final", NOW - 7000, "Done; see above.")]
    # An unanswered steer after it: the newest round with text is still carried whole.
    waiting = midround + [native("steer", NOW - 6000, "Next, U53.", "user")]
    # The hour begins inside an older round, and a newer round follows it.
    hour = [native("ask", NOW - 9000, "Assess U57.", "user"), step("substance", NOW - 4000, substance),
            native("final", NOW - 3000, "Done; see above."),
            native("steer", NOW - 200, "Thanks.", "user"), native("ack", NOW - 100, "Noted.")]
    for source, expected in ((midround, ["substance", "final"]), (waiting, ["substance", "final"]),
                             (hour, ["substance", "final", "ack"])):
        row = {"registry": [{"number": 4, "opencode_session_id": "ses_one"}], "now": NOW,
               "read_messages": lambda sid, source=source: source}
        result = S.current_material(row)
        assert [message["id"] for message in result["messages"]] == expected
        assert [message["turn"] for message in result["messages"]][:2] == ["along", "final"]
        assert substance in result["text"] and "message substance · written along the way]" in result["text"]
        assert "message final · its round's final reply]\nDone; see above." in result["text"]
        assert "Assess U57." not in result["text"]  # assistant text only: no prompts, thinking or tool output


def test_the_hour_appendix_shows_a_round_that_began_before_the_hour_whole():
    source = [native("older", NOW - 20000, "An earlier round's reply."),
              native("ask", NOW - 9000, "Assess U57.", "user"),
              step("substance", NOW - 5000, "THE SUBSTANCE, written beside a tool call."),
              native("shell", NOW - 4000, "<shell state=completed>", "synthetic"),
              native("final", NOW - 100, "Done; see above.")]
    result = S.recent_messages({}, registry=[{"number": 2, "opencode_session_id": "ses_one"}], now=NOW,
                               read_messages=lambda sid: source)
    assert [(message["id"], message["turn"]) for message in result["messages"]] == [("substance", "along"), ("final", "final")]
    assert "1 of them came before the hour" in result["text"] and "An earlier round's reply." not in result["text"]


def test_the_hour_appendix_reads_a_round_s_opening_from_the_database_before_the_hour(monkeypatch):
    database = sqlite3.connect(":memory:")
    database.execute("create table session_message (session_id text, type text, time_created integer, data text, seq integer, id text)")
    history = [native("older", NOW - 20000, "An earlier round's reply."), native("ask", NOW - 9000, "Assess U57.", "user"),
               step("substance", NOW - 5000, "THE SUBSTANCE, written beside a tool call."),
               native("shell", NOW - 4000, "<shell state=completed>", "synthetic"), native("final", NOW - 100, "Done; see above.")]
    for seq, message in enumerate(history):
        database.execute("insert into session_message values (?, ?, ?, ?, ?, ?)",
                         ("ses_one", message["type"], message["time"]["created"], json.dumps(message), seq, message["id"]))
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "_connect", lambda: database)
    result = S.recent_messages({}, registry=[{"number": 2, "opencode_session_id": "ses_one"}], now=NOW)
    assert [message["id"] for message in result["messages"]] == ["substance", "final"] and not result["errors"]
    assert "An earlier round's reply." not in result["text"]
    monkeypatch.setattr(S, "LEAD_ROWS", 1)  # a round longer than the read-back bound says so
    short = S.recent_messages({}, registry=[{"number": 2, "opencode_session_id": "ses_one"}], now=NOW)
    assert [message["id"] for message in short["messages"]] == ["final"]
    assert "began more than 1 native messages before the hour" in short["text"]
    database.close()


def test_native_hour_reader_uses_database_time_filter_without_a_limit(monkeypatch):
    database = sqlite3.connect(":memory:")
    database.execute("create table session_message (session_id text, type text, time_created integer, data text, seq integer, id text)")
    for number in range(550):
        message = native(f"m_{number}", NOW - 2000 + number, str(number))
        database.execute("insert into session_message values (?, ?, ?, ?, ?, ?)",
                         ("ses_one", "assistant", message["time"]["created"], json.dumps(message), number, message["id"]))
    old = native("old", NOW - 7200, "not recent")
    database.execute("insert into session_message values (?, ?, ?, ?, ?, ?)",
                     ("ses_one", "assistant", old["time"]["created"], json.dumps(old), -1, old["id"]))
    statements = []
    database.set_trace_callback(statements.append)
    import oc_view_now
    monkeypatch.setattr(oc_view_now, "_connect", lambda: database)
    messages = S._native_messages("ses_one", since=NOW - 3600)
    assert len(messages) == 550
    assert messages[0]["id"] == "m_0" and messages[-1]["id"] == "m_549"
    select = next(statement for statement in statements if statement.lower().startswith("select"))
    assert "time_created >=" in select
    assert "limit" not in select.lower()
    database.close()


def test_native_api_fallback_pages_full_history_instead_of_newest_message_scan(monkeypatch):
    import oc_client
    import oc_view_now

    def unavailable():
        raise OSError("database unavailable")

    source = [native(f"m_{number}", NOW - 2000 + number, str(number)) for number in range(550)]
    calls = []
    monkeypatch.setattr(oc_view_now, "_connect", unavailable)
    monkeypatch.setattr(oc_client, "oc_messages", lambda sid: calls.append(sid) or source)
    monkeypatch.setattr(oc_client, "oc_recent_messages", lambda *args, **kwargs: pytest.fail("newest-N API must not run"))
    assert len(S._native_messages("ses_one", since=NOW - 3600)) == 550
    assert calls == ["ses_one"]


def test_successful_collection_prints_nothing(capsys):
    rows, interface = program(1)
    gather(rows)
    assert capsys.readouterr().out == ""


def test_a_change_a_delta_skipped_is_offered_again_until_incorporated():
    rows, interface = program(2)
    before = S.select_sources(rows, interface)
    changed = deepcopy(rows)
    changed[-1]["note"] += "\nA continuation the gatherer skipped.\n"
    first = S.select_sources(changed, interface, previous_cut=before["cut"], delta=True)
    assert "A continuation the gatherer skipped." in first["text"]
    # The gathered delta did not render it: its cut marks the change pending.
    cut = deepcopy(first["cut"])
    cut["nodes"][changed[-1]["id"]].update(incorporated=False, pendingChange=True)
    again = S.select_sources(changed, interface, previous_cut=cut, delta=True)
    assert again["changed"] is False  # a pending change alone never makes an update due
    assert "A continuation the gatherer skipped." in again["text"]
    assert again["cut"]["nodes"][changed[-1]["id"]]["incorporated"]
    assert "pendingChange" not in again["cut"]["nodes"][changed[-1]["id"]]
    cut["nodes"][changed[-1]["id"]].update(incorporated=True, pendingChange=False)
    quiet = S.select_sources(changed, interface, previous_cut=cut, delta=True)
    assert "A continuation the gatherer skipped." not in quiet["text"]


def test_a_quick_socket_s_first_result_is_not_a_changed_assignment():
    contract = "Build the thing.\n\n## Bring back\n`## Result` in this note."
    rows = [root(policy={"profile": "quick", "job": "[ap:JOB001]"}, quick={"state": "working"}),
            node(90, "JOB001", "Actual quick job", contract, parent=1, tags=["prog-result"])]
    before = S.select_sources(rows, {})
    rows[1]["note"] = contract + "\n\n## Result\n\nThe first leg landed.\n"
    after = S.select_sources(rows, {})
    assert after["purposeFingerprint"] == before["purposeFingerprint"]
    source = next(item for item in before["purposeSources"] if item["class"] == "assignment")
    note = rows[1]["note"]
    prefix = note[:S.RESULT.search(note).start()].rstrip()  # what the owner's purpose probe hashes
    assert S._hash(prefix) == source["contractFingerprint"]
    rows[1]["note"] = "Build a different thing.\n\n## Result\n\nThe first leg landed.\n"
    assert S.select_sources(rows, {})["purposeFingerprint"] != before["purposeFingerprint"]


# ---------------------------------------------------------------------------------------------- earlier records


SESSION_DOCK = uid(500)
EARLIER_NOTE = ("Moved out of [ap:PROG01] at the close of no recorded list (Conductor -003, 2026-11-09), from "
                "Manager-Session-253: this program's earlier record, part of its history ([ap:IABDLR]).")


def earlier_dock(number, core, cut, note=EARLIER_NOTE):
    """An exported earlier-record Dock as the archives serve it: every node marked 📦 and `_nexus_archive`, a
    note-less folder's note None."""
    dock = {**node(number, core, f"📦 Program: understand the whole journey · earlier record, cut at -{cut}", note,
                   parent=500), "_nexus_archive": True}
    decision = {**node(number + 1, f"OLD{number:03d}", "📦 ⚖️ DECISION · the old route",
                       "We chose the old route; evidence [ap:OUTSDE].", parent=number, tags=["prog-decision--expand"],
                       created=NOW - 90_000), "_nexus_archive": True}
    folder = {**node(number + 2, f"WRK{number:03d}", "📦 📁 Working notes · earlier", parent=number), "note": None}
    return [dock, decision, folder]


class EarlierWF(FakeWF):
    """The program's own scry, plus archive-served Dock scries and the session Dock's archive-inclusive peek."""
    def __init__(self, rows, docks=(), siblings=()):
        super().__init__(rows)
        self.docks = {key: dock for dock in docks for key in (dock[0]["id"], dock[0]["name"].split()[0])}
        self.siblings = list(siblings)

    async def call(self, family, verb, params):
        if family == "node" and verb == "scry" and params["root_handle"] in self.docks:
            self.calls.append((family, verb, params))
            reply = scry(self.docks[params["root_handle"]])
            return json.dumps({**reply, "archive_warning": "⚠️⚠️⚠️ ARCHIVED NODE: NOT IN WORKFLOWY.", "archived": []})
        if family == "node" and verb == "scry" and params["root_handle"] != "[ap:PROG01]":
            self.calls.append((family, verb, params))
            return json.dumps({"success": False, "error": {"code": "root_not_in_cache", "message": "no such node"}})
        if family == "anchor" and verb == "dock.peek":
            self.calls.append((family, verb, params))
            assert params["dock_handle"] == SESSION_DOCK and params["include_archives"] and params["include_completed"]
            return json.dumps({"success": True, "rows": [{"uuid": row["id"], "title": row["name"].split(" #")[0],
                                                          "name": row["name"]} for row in self.siblings]})
        return await super().call(family, verb, params)


def earlier_program():
    rows, interface = program(2)
    rows[0]["parent_id"] = SESSION_DOCK
    return rows, interface


def write_ledger(*events):
    import oc_archive_cut
    path = oc_archive_cut.ledger_path()   # the conftest's private ledger
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(event) + "\n" for event in events), encoding="utf-8")


def test_earlier_records_false_keeps_the_packet_byte_for_byte_and_reads_nothing_more():
    rows, _ = earlier_program()
    old = earlier_dock(900, "DOCK01", "003")
    write_ledger({"event": "cut", "program": "[ap:PROG01]", "root": uid(1), "dock": uid(900)})
    plain, plain_wf = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old], old[:1]))
    explicit, explicit_wf = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old], old[:1]), earlier_records=False)
    assert explicit["text"] == plain["text"] and explicit["items"] == plain["items"]
    assert explicit["cut"] == plain["cut"] and "earlierRecords" not in explicit and "earlierRecords" not in plain
    assert explicit_wf.calls == plain_wf.calls == [("node", "scry", explicit_wf.calls[0][2]),
                                                   ("anchor", "dock.peek", explicit_wf.calls[1][2])]
    assert explicit_wf.calls[0][2]["include_archives"] is False and explicit_wf.calls[1][2]["include_archives"]


def test_earlier_records_by_the_cut_ledger_join_the_packet_as_the_program_s_own_archived_history():
    rows, _ = earlier_program()
    old = earlier_dock(900, "DOCK01", "003")
    write_ledger({"event": "cut", "program": "[ap:OTHER1]", "root": uid(77), "dock": uid(950)},
                 {"event": "exported", "dock": uid(900)},
                 {"event": "cut", "program": "[ap:PROG01]", "root": "", "dock": uid(900), "stopped": True})
    result, wf = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old]), earlier_records=True)
    assert result["earlierRecords"] == [{"dock": uid(900), "handle": "[ap:DOCK01]", "nodes": 3, "archived": True,
                                         "title": "Program: understand the whole journey · earlier record, cut at -003",
                                         "source": "the cut ledger"}]
    assert result["program"] == uid(1)  # the live root stays the packet's root
    decision = next(item for item in result["items"] if item["id"] == uid(901))
    assert decision["class"] == "decision" and decision["section"] == "history"
    assert decision["provenance"]["kind"] == "archive" and decision["programRecord"]
    assert result["cut"]["nodes"][uid(902)]["inProgram"]  # the note-less folder is read, as an empty note
    assert "We chose the old route; evidence [ap:OUTSDE]." in result["text"]
    assert ("Earlier records read into this packet as the program's own history (its earlier-record Docks, "
            "archive-inclusive): [ap:DOCK01] cut at -003 (3 nodes, archived, from the cut ledger).") in result["text"]
    assert [params["root_handle"] for family, verb, params in wf.calls if verb == "scry"] == ["[ap:PROG01]", uid(900)]


def test_earlier_records_by_the_sibling_rule_need_the_title_and_a_note_that_names_the_root():
    rows, _ = earlier_program()
    old = earlier_dock(900, "DOCK02", "005 · 2026-11-12")
    decoy = earlier_dock(910, "DOCK03", "006", note="Moved out of [ap:ELSE99]: another program's record.")
    other = node(920, "OTHERX", "Another program · earlier record, cut at -001", EARLIER_NOTE, parent=500)
    result, wf = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old, decoy], [old[0], decoy[0], other]),
                        earlier_records=True)
    assert [(record["handle"], record["source"]) for record in result["earlierRecords"]] == [("[ap:DOCK02]", "a sibling of the root")]
    assert uid(901) in result["cut"]["nodes"] and uid(911) not in result["cut"]["nodes"]
    assert [params["root_handle"] for family, verb, params in wf.calls if verb == "scry"] == ["[ap:PROG01]", uid(900), uid(910)]


def test_a_ledger_dock_that_cannot_be_read_is_a_pending_gap_and_the_packet_still_builds():
    rows, _ = earlier_program()
    write_ledger({"event": "cut", "program": "[ap:PROG01]", "root": uid(1), "dock": uid(990)})
    result, _ = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows)), earlier_records=True)
    assert result["earlierRecords"] == []
    gap = next(item for item in result["coverage"]["missing"] if item.get("class") == "earlier record")
    assert gap["handle"] == uid(990) and gap["pending"] and result["coverage"]["status"] == "partial"


def test_earlier_records_named_by_the_root_note_s_own_line_are_read_when_their_title_says_so():
    rows, _ = earlier_program()
    rows[0]["note"] = ("Earlier record, cut at -036 (everything before it): [ap:DOCK04], left beside this root's old "
                       "home in Manager-Session-104.\nEarlier record, misnamed: [ap:NOTDCK].\n\n" + rows[0]["note"])
    old = earlier_dock(930, "DOCK04", "036", note="A hand-made earlier record.")
    stray = [{**node(940, "NOTDCK", "📦 A plain node", "Not an earlier record.", parent=500), "_nexus_archive": True}]
    result, wf = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old, stray]), earlier_records=True)
    assert [(record["handle"], record["source"]) for record in result["earlierRecords"]] == [("[ap:DOCK04]", "the root note")]
    assert uid(931) in result["cut"]["nodes"] and uid(940) not in result["cut"]["nodes"]


# ------------------------------------------------- the boom input changes: three packet fixes, block ids, the table


def test_block_ids_head_every_block_in_packet_order_and_the_changes_file_has_its_own_prefix():
    rows, interface = program(3)
    packet = S.select_sources(rows, interface, card=CARD)
    assert [item["block"] for item in packet["items"]] == [f"B{n:04d}" for n in range(1, len(packet["items"]) + 1)]
    assert all(S._render(item).startswith(f"### {item['block']} · {item['class']} · ") for item in packet["items"])
    headings = [line for line in packet["text"].splitlines() if S.BLOCK_HEADING.match(line + "\n")]
    assert [line.split(" · ")[0][4:] for line in headings] == [item["block"] for item in packet["items"]]
    changed = deepcopy(rows)
    changed[-1]["note"] += "A new line.\n"
    delta = S.select_sources(changed, interface, card=CARD, previous_cut=packet["cut"], delta=True, block_prefix="C")
    assert delta["items"] and all(item["block"].startswith("C") for item in delta["items"])


def test_earlier_archived_outside_and_completed_plans_and_scopes_are_history_labelled_not_current():
    rows, interface = program(2)
    rows += [node(30, "WAVE01", "Wave 1 · the live scope", "The scope now.", tags=["prog-scope"]),
             node(31, "WAVE02", "Wave 2 · archived", "An archived scope.", tags=["prog-scope"], archived=True),
             node(32, "WAVE03", "Wave 3 · closed", "A finished scope.", tags=["prog-scope"], completed=True),
             {**node(33, "WAVE04", "Wave 4 · cut", "An earlier record's scope.", tags=["prog-scope"]),
              "earlier_record": {"dock": uid(900), "handle": "[ap:DOCK01]", "archived": True}}]
    packet = S.select_sources(rows, interface, card=CARD)
    by = {item["id"]: item for item in packet["items"]}
    assert by[uid(30)]["section"] == "overlays" and by[uid(30)]["attribution"] == "current plan/scope overlay"
    for number, label in ((31, "earlier scope (not current)"), (32, "completed scope (not current)"),
                          (33, "earlier scope (not current)")):
        assert by[uid(number)]["section"] == "history" and by[uid(number)]["attribution"].startswith(label)
        assert by[uid(number)]["priority"] == 0  # still guaranteed, only no longer called current
    assert by[uid(33)]["origin"] == {"kind": "earlier", "handle": "[ap:DOCK01]", "archived": True}


def test_only_the_root_s_direct_child_conductor_state_is_live_and_every_copy_is_soft_history():
    rows, interface = program(2)
    state = "```yaml\nconductor_state:\n  active_socket: '[ap:RP0002]'\n```\n"
    rows += [node(40, "STATE1", "⚙️ ConductorState", state),
             node(41, "STATE2", "ConductorState v12 verbatim", state, parent=40),
             node(42, "STATE3", "📁 history · lines pruned from v9", state, parent=40)]
    packet = S.select_sources(rows, interface, card=CARD)
    by = {item["id"]: item for item in packet["items"]}
    assert by[uid(40)]["section"] == "overlays" and by[uid(40)]["class"] == "state"
    for number in (41, 42):
        assert by[uid(number)]["section"] == "history" and by[uid(number)]["priority"] >= 2
        assert by[uid(number)]["attribution"].startswith("ConductorState copy (not current)")


def test_the_room_stage_configuration_is_a_guaranteed_overlay_and_dans_authorization_guaranteed_history():
    rows, interface = program(2)
    interface["seed"]["stage_configuration"] = {"handle": "[ap:STAGE1]"}
    rows[0] = root(interface)
    filler = [node(200 + n, f"WK{n:04d}", f"Working note {n}", "w" * 30_000) for n in range(20)]
    rows += [node(50, "STAGE1", "🧭 StageConfiguration", "```yaml\nstage_configuration:\n  deliverables: '[ap:OUT001]'\n```\n"),
             node(51, "AUTH01", "✅ Authorization · Dan approves the program", "Go."),
             node(52, "AUTH02", "🔏 AUTHORIZATION — the second wave", "Go again."), *filler]
    packet = S.select_sources(rows, interface, card=CARD, policy_data=STAGE_POLICY)
    by = {item["id"]: item for item in packet["items"]}
    assert by[uid(50)]["class"] == "stage" and by[uid(50)]["section"] == "overlays" and by[uid(50)]["priority"] == 0
    for number in (51, 52):
        assert by[uid(number)]["class"] == "authorization" and by[uid(number)]["section"] == "history"
        assert by[uid(number)]["priority"] == 0
    assert any(row["class"] == "working" for row in packet["coverage"]["omissions"])  # the soft target did bite


def toc_program():
    rows, interface = program(3)
    interface["seed"]["stage_configuration"] = {"handle": "[ap:STAGE1]"}
    rows[0] = root(interface)
    rows += [node(50, "STAGE1", "🧭 StageConfiguration", "```yaml\nstage_configuration:\n  deliverables: '[ap:OUT001]'\n```\n"),
             node(60, "DEC001", "⚖️ DECISION · " + "a long reason " * 20, "We chose [ap:OUT002].",
                  tags=["prog-decision"], created=NOW - 9500),
             *(node(300 + n, f"HU{n:04d}", f"🗣️ For the human · {n}", "h" * 200, parent=101, tags=["prog-human"])
               for n in range(40))]
    return rows, interface


def test_packet_toc_lists_each_block_once_at_its_heading_line_and_names_the_sections():
    rows, interface = toc_program()
    packet = S.select_sources(rows, interface, card=CARD, policy_data=STAGE_POLICY)
    toc = S.packet_toc(packet, listed={uid(60)})
    lines = S._lf(packet["text"]).split("\n")
    assert [entry["block"] for entry in toc["entries"]] == [item["block"] for item in packet["items"]]
    for entry in toc["entries"]:
        assert lines[entry["first"] - 1].startswith(f"### {entry['block']} · ")
        assert entry["line"].startswith(f"{entry['block']} L{entry['first']}-{entry['last']} ")
        assert toc["text"].count(entry["line"] + "\n") == 1
    assert toc["measure"]["missing"] == [] and toc["measure"]["strays"] == []
    assert "\n## Registry spine · L" in toc["text"]
    assert ("\n## Source qualifications · L" in toc["text"]) == ("\n## Source qualifications\n" in packet["text"])
    stage = next(entry["line"] for entry in toc["entries"] if entry["handle"] == "[ap:STAGE1]")
    assert " StageConfiguration [ap:STAGE1] " in stage and stage.endswith(
        " · the program's configuration and the references it names")
    decision = next(entry["line"] for entry in toc["entries"] if entry["handle"] == "[ap:DEC001]")
    assert " DECISION+ [ap:DEC001] " in decision and len(decision.split("[ap:DEC001] ", 1)[1]) == S.TOC_DECISION_TITLE
    assert toc["inline"] == toc["text"]


def test_packet_toc_walk_back_folds_soft_lines_then_collapses_groups_within_budget_never_the_orientation():
    rows, interface = toc_program()
    packet = S.select_sources(rows, interface, card=CARD)
    toc = S.packet_toc(packet, toc_path="/x/packet-toc.md")
    folded = S.packet_toc(packet, budget=len(toc["text"]) - 2_000, toc_path="/x/packet-toc.md")
    assert len(folded["inline"]) <= len(toc["text"]) - 2_000 and "(folded: " in folded["inline"]
    assert folded["text"] == toc["text"] and folded["measure"]["collapsed"] == 0
    tight = S.packet_toc(packet, budget=1_500, toc_path="/x/packet-toc.md")
    assert len(tight["inline"]) <= 1_500 or tight["measure"]["foldedLast"] == sum(
        1 for entry in tight["entries"] if entry["group"][0] not in ("orientation", "overlays")
        and entry["kind"] in S.TOC_LAST)
    # The table file is named once, in the head; the collapse lines no longer repeat it (Leg 2).
    assert "(collapsed: its " in tight["inline"] and tight["inline"].count("/x/packet-toc.md") == 1
    for entry in tight["entries"]:
        if entry["group"][0] in ("orientation", "overlays"):  # the overlays too since Leg 3
            assert entry["line"] in tight["inline"]


def walk_program():
    """Three Conductors, each with a report and three DECISIONs; FINALs for the first and the third; ten soft human
    accounts; and the oldest DECISION of all owned by no Conductor, so it sits last in packet order."""
    rows, interface = program(3)
    rows[4]["note"] += "\nAccepted: [ap:FINAL1]\n"
    rows[6]["note"] += "\nAccepted: [ap:FINAL3]\n"
    rows += [node(40 + n, f"UNIT{n:02d}", f"📁 Unit U0{n} · the unit's work", parent=1) for n in (1, 3)]
    rows += [node(45 + n, f"FINAL{n}", f"⚖️ CONSOLIDATION · accepted · FINAL · covers U0{n} · rev 1 · SYNTHESIZE",
                  f"FINAL BODY {n}", parent=40 + n, created=NOW - 9000 + 1000 * n + 10) for n in (1, 3)]
    for n in (1, 2, 3):
        rows += [node(500 + 10 * n + k, f"D{n}{k:04d}", f"⚖️ DECISION · Conductor {n}, choice {k}: " + "a reason " * 12,
                      f"Conductor -{n:03d} chose option {k}.", tags=["prog-decision"],
                      created=NOW - 200_000 if (n, k) == (1, 0) else NOW - 9000 + 1000 * n + k) for k in range(3)]
    rows.append(node(600, "DOLD01", "⚖️ DECISION · the earliest choice, its owner unknown", "We chose early.",
                     tags=["prog-decision"], created=NOW - 400_000))
    rows += [node(700 + n, f"HU{n:04d}", f"🗣️ For the human · {n}", "h" * 200, parent=101, tags=["prog-human"])
             for n in range(10)]
    return rows, interface


def _walk_fixture():
    rows, interface = walk_program()
    packet = S.select_sources(rows, interface, card=CARD)
    created = {item["block"]: item["createdAt"] for item in packet["items"] if item.get("block")}
    whole = S.packet_toc(packet, toc_path="/x/packet-toc.md")
    last = sorted((entry for entry in whole["entries"] if entry["kind"] in S.TOC_LAST),
                  key=lambda entry: (created[entry["block"]], entry["block"]))
    return packet, created, whole, last


def test_packet_toc_walk_back_folds_decision_and_final_lines_last_and_the_oldest_first_within_budget():
    packet, created, whole, last = _walk_fixture()
    assert [entry["kind"] for entry in last].count("FINAL") == 2 and len(last) == 12
    assert last[0]["handle"] == "[ap:DOLD01]" and last[0]["group"][:2] == ("history", None)
    assert last[0]["block"] > max(entry["block"] for entry in last[1:])  # the oldest, though last in packet order
    folding = 0
    for budget in range(len(whole["text"]), 0, -40):
        toc = S.packet_toc(packet, toc_path="/x/packet-toc.md", budget=budget)
        assert toc["text"] == whole["text"]  # packet-toc.md still lists everything
        shown = set(toc["inline"].split("\n"))
        gone = [entry for entry in last if entry["line"] not in shown]
        assert gone == last[:len(gone)] and len(gone) == toc["measure"]["foldedLast"]  # the oldest first
        if gone:  # only once every other line outside the orientation and the overlays is folded or collapsed
            folding += 1
            assert not [entry for entry in toc["entries"] if entry["line"] in shown and
                        entry["group"][0] not in ("orientation", "overlays") and entry["kind"] not in S.TOC_LAST]
        if len(gone) < len(last):
            assert len(toc["inline"]) <= budget
        assert all(entry["line"] in shown for entry in toc["entries"]
                   if entry["group"][0] in ("orientation", "overlays"))
    assert folding > 1


def test_packet_toc_walk_back_never_folds_or_collapses_the_current_overlays_even_past_the_budget():
    rows, interface = walk_program()
    interface["seed"]["stage_configuration"] = {"handle": "[ap:STAGE1]"}
    rows[0] = root(interface)
    rows += [node(50, "STAGE1", "🧭 StageConfiguration", "```yaml\nstage_configuration:\n  deliverables: '[ap:OUT001]'\n```\n"),
             node(30, "WAVE01", "Wave 1 · the live scope", "The scope now.", tags=["prog-scope"]),
             node(31, "LEDG01", "📒 Ledger · what is owed", "Owed: the soak.", tags=["prog-ledger"])]
    packet = S.select_sources(rows, interface, card=CARD, policy_data=STAGE_POLICY)
    whole = S.packet_toc(packet, toc_path="/x/packet-toc.md")
    overlays = [entry for entry in whole["entries"] if entry["group"] == ("overlays",)]
    assert {"program root", "StageConfiguration", "scope", "Ledger"} <= {entry["kind"] for entry in overlays}
    heading = next(line for line in whole["text"].split("\n") if line.startswith("## Current plan and record overlays"))
    walked = 0
    for budget in range(len(whole["text"]), 0, -40):
        toc = S.packet_toc(packet, toc_path="/x/packet-toc.md", budget=budget)
        lines = toc["inline"].split("\n")
        at = lines.index(heading)  # whole, right under its heading: never a fold or collapse line there
        assert lines[at + 1:at + 1 + len(overlays)] == [entry["line"] for entry in overlays]
        walked += toc["inline"] != toc["text"]
    assert walked > 1
    # Past the budget: everything else folds and collapses as far as it can, then the walk-back stops; the
    # orientation and the overlays stay whole and the inline table runs over.
    tight = S.packet_toc(packet, toc_path="/x/packet-toc.md", budget=1)
    assert len(tight["inline"]) > 1 and tight["measure"]["foldedLast"] == sum(
        1 for entry in whole["entries"] if entry["kind"] in S.TOC_LAST)
    assert all(entry["line"] in tight["inline"].split("\n") for entry in whole["entries"]
               if entry["group"][0] in ("orientation", "overlays"))
    assert not [entry for entry in whole["entries"] if entry["group"][0] not in ("orientation", "overlays")
                and entry["line"] in tight["inline"].split("\n")]


def test_packet_toc_fold_line_names_each_group_s_count_ids_and_creation_dates():
    packet, created, whole, last = _walk_fixture()
    toc = S.packet_toc(packet, toc_path="/x/packet-toc.md", budget=1)  # everything that may fold has folded
    assert toc["measure"]["foldedLast"] == len(last)
    lines = toc["inline"].split("\n")
    day = lambda seconds: datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%d")
    for key in {entry["group"] for entry in last}:
        rows = [entry for entry in whole["entries"] if entry["group"] == key and entry["kind"] in S.TOC_LAST]
        kinds = sorted({entry["kind"] for entry in rows}, key=lambda kind: (-sum(e["kind"] == kind for e in rows), kind))
        days = sorted({day(created[entry["block"]]) for entry in rows})
        expected = ("(folded: " + ", ".join(f"{sum(e['kind'] == kind for e in rows)} {kind}" for kind in kinds)
                    + f", {rows[0]['block']}" + (f"–{rows[-1]['block']}" if len(rows) > 1 else "")
                    + f", created {days[0]}" + (f" – {days[-1]}" if len(days) > 1 else "")
                    + (": their lines are" if len(rows) > 1 else ": its line is") + " in the table file)")
        assert lines.count(expected) == 1
    first = next(entry for entry in whole["entries"] if entry["handle"] == "[ap:D10000]")
    one = next(line for line in lines if f", {first['block']}–" in line)
    assert one.startswith("(folded: 3 DECISION, 1 FINAL, ")
    assert f", created {day(NOW - 200_000)} – {day(NOW - 7990)}: their lines are in the table file)" in one
    oldest = f"(folded: 1 DECISION, {last[0]['block']}, created {day(NOW - 400_000)}: its line is in the table file)"
    assert oldest in lines
    collapsed = [line for line in lines if line.startswith("(collapsed: ")]
    assert collapsed and all(line.endswith(" in the table file)") for line in collapsed)
    assert "(collapsed: its 1 other line is in the table file)" in lines  # Conductor -002: its report


def test_packet_toc_within_budget_goes_inline_whole_byte_for_byte():
    packet, created, whole, last = _walk_fixture()
    exact = S.packet_toc(packet, toc_path="/x/packet-toc.md", budget=len(whole["text"]))
    assert exact["inline"] == exact["text"] == whole["inline"] == whole["text"]
    assert exact["measure"]["folded"] == exact["measure"]["collapsed"] == exact["measure"]["foldedLast"] == 0
    assert "(folded: " not in exact["inline"] and "(collapsed: " not in exact["inline"]
    assert all(exact["text"].count(entry["line"] + "\n") == 1 for entry in exact["entries"])


def test_packet_toc_names_the_quick_root_note_s_configuration_blocks():
    policy = {"profile": "quick", "job": "[ap:JOB001]"}
    quick = {"result": "[ap:JOB001]"}
    rows = [root({"sessions": [], "seed": {"stage_configuration": "[ap:PROG01]"}}, policy=policy, quick=quick),
            node(2, "JOB001", "⚡ QUICK · the job", "Do it.\n\n## Result\nDone.\n", tags=["prog-result"])]
    packet = S.select_sources(rows, {}, card=CARD)
    assert not any(item["class"] == "stage" for item in packet["items"])  # the seed names the root itself
    toc = S.packet_toc(packet)
    line = next(entry["line"] for entry in toc["entries"] if entry["handle"] == "[ap:PROG01]")
    assert line.endswith(" · the quick program's configuration and its references: program_interface, policy, "
                         "quick_state")


def test_packet_toc_groups_the_no_conductor_history_by_origin_even_when_its_blocks_interleave():
    rows, interface = program(1)
    mark = {"dock": uid(900), "handle": "[ap:DOCK01]", "archived": True}
    for n in range(6):
        note = node(400 + n, f"NT{n:04d}", f"Note {n}", "Some working detail.", created=NOW - 8000 + n)
        rows.append({**note, "earlier_record": mark} if n % 2 == 0 else note)
    packet = S.select_sources(rows, interface, card=CARD)
    toc = S.packet_toc(packet)
    headings = [line for line in toc["text"].splitlines() if line.startswith("## History · no Conductor named")]
    assert len(headings) == 2 and all("(interleaved with the other origins' blocks)" in line for line in headings)
    assert headings[0].endswith("from [ap:DOCK01] 📦") and headings[1].endswith("from live")


def test_earlier_records_accepts_typed_program_interface_list_without_title_wording():
    rows, _ = earlier_program()
    rows[0]["note"] = (
        "```yaml\nprogram_interface:\n  earlier_records:\n    - '[ap:DOCK09]'\n  sessions: []\n```\n"
    )
    old = [{**node(960, "DOCK09", "📦 Renamed archive container", "Moved history.", parent=500), "_nexus_archive": True},
           {**node(961, "OLD009", "⚖️ DECISION · typed earlier", "Kept.", parent=960, tags=["prog-decision"]), "_nexus_archive": True}]
    result, _ = gather(deepcopy(rows), wf=EarlierWF(deepcopy(rows), [old]), earlier_records=True)
    assert [(r["handle"], r["source"]) for r in result["earlierRecords"]] == [("[ap:DOCK09]", "program_interface")]
    assert uid(961) in result["cut"]["nodes"]


def test_u06_l5_story_native_messages_and_recent_messages_for_agy(monkeypatch):
    """U06-L5 Surface 3: _native_messages routes agy- through oc_claude_view.agy_messages (preserving full rounds
    when since is given), and recent_messages guards _round_lead_in strictly to opencode."""
    import oc_claude_view as cv
    import oc_view_story as S

    EID = "agy-66666666-6666-4666-8666-666666666666"
    t0 = 1_796_700_000
    fake_msgs = [
        {"id": "u0", "type": "user", "time": {"created": (t0 - 7200) * 1000}, "text": "Old round"},
        {"id": "a0", "type": "assistant", "finish": "stop", "time": {"created": (t0 - 7100) * 1000},
         "content": [{"type": "text", "text": "Old reply"}]},
        {"id": "u1", "type": "user", "time": {"created": (t0 - 4000) * 1000}, "text": "Spanning round"},
        {"id": "a1", "type": "assistant", "time": {"created": (t0 - 3800) * 1000},
         "content": [{"type": "text", "text": "Earlier in spanning round"}, {"type": "tool", "name": "read", "state": {"status": "completed"}}]},
        {"id": "a2", "type": "assistant", "finish": "stop", "time": {"created": (t0 - 100) * 1000},
         "content": [{"type": "text", "text": "Final in hour"}]},
    ]
    monkeypatch.setattr(cv, "agy_messages", lambda sid, **kw: list(fake_msgs))
    monkeypatch.setattr(S, "_round_lead_in", lambda *a, **kw: pytest.fail("_round_lead_in must not run for agy-"))

    # _native_messages with since drops wholly older rounds but preserves the full spanning round
    sliced = S._native_messages(EID, since=t0 - 3600)
    assert [m["id"] for m in sliced] == ["u1", "a1", "a2"]

    row = {"sessions": [{"id": EID, "time": {"created": (t0 - 8000) * 1000, "updated": t0 * 1000}}],
           "lead": {"id": EID, "time": {"created": (t0 - 8000) * 1000, "updated": t0 * 1000}}, "number": 1}
    rec = S.recent_messages(row, now=t0)
    assert rec["errors"] == []
    assert [m["id"] for m in rec["messages"]] == ["a1", "a2"]


# ------------------------------------------------------------------ Unit 8: Room-backed Brief discovery (XR1NKI)


def _memory_room():
    from engine.prog.reports import ensure as ensure_reports
    from engine.room import Room
    from engine.state.schema import ensure as ensure_state
    from engine.store import Store

    store = Store.memory()
    ensure_state(store)
    ensure_reports(store)
    return store, Room.over(store)


def _seed_program(store, prog_id="[ap:PROG01]", *, kind="full", title="Story Briefs Test",
                  skyview="[ap:SKY001]", brief=None):
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs(id, kind, title, started_at, lifecycle, skyview, brief, excluded_families) "
            "VALUES (?, ?, ?, ?, 'open', ?, ?, '[]')",
            (prog_id, kind, title, float(NOW - 10_000), skyview, brief),
        )


def _seed_message(store, *, key, to, body, kind="steer", sender="cc-mgr-001", state="passed",
                  passed_to=None, ref=None, record=None, passed_seq=None, created_at=None):
    created = float(NOW - 2000 if created_at is None else created_at)
    with store.write("state") as tx:
        cur = tx.execute(
            'INSERT INTO messages(key, kind, sender, "to", body, record, ref, wake, delivery, '
            "created_at, state, passed_to, claims, passed_at, passed_seq) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'now', 'steer', ?, ?, ?, ?, ?, ?)",
            (
                key, kind, sender, to, body, record, ref, created, state, passed_to,
                1 if state in ("passing", "passed") else 0,
                created + 1.0 if state == "passed" else None,
                passed_seq,
            ),
        )
        return int(cur.lastrowid)


def _seed_conductor(store, sid, *, prog_id="[ap:PROG01]", seat_number=1, holds_seat=1,
                    seat_input=None, close_requested_at=None, engine="claude", model="claude-opus-5-5"):
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions(id, engine, program, role, model, seat, seat_number, holds_seat, "
            "seat_input, covered_seq, started_at, close_requested_at, close_requested_by, close_on_done) "
            "VALUES (?, ?, ?, 'conductor', ?, ?, ?, ?, ?, 0, ?, ?, ?, 0)",
            (
                sid, engine, prog_id, model, f"program:{prog_id}", seat_number, holds_seat,
                seat_input, float(NOW - 5000 + seat_number * 100),
                close_requested_at, sid if close_requested_at is not None else None,
            ),
        )


def test_room_briefs_from_seat_input_compose_ignition_single_and_multi_ignoring_stale_program_brief():
    """Scenario 1: Bind Briefs come from sessions.seat_input (compose_ignition), ignoring null or stale programs.brief."""
    import oc_launch

    # 1a · single bind Brief with programs.brief=None
    store, room = _memory_room()
    try:
        _seed_program(store, brief=None)
        body1 = oc_launch.compose_ignition("[ap:PROG01]", False, 1, True, ["[ap:BRIEF1]"])
        m1 = _seed_message(store, key="init:cc-c1", to="cc-c1", body=body1, passed_to="cc-c1", passed_seq=1)
        _seed_conductor(store, "cc-c1", seat_number=1, holds_seat=1, seat_input=m1)

        rows = [
            root({"sessions": []}),
            node(2, "SKY001", "SkyView", "Core architecture."),
            node(3, "BRIEF1", "Primary Brief", "Single bind brief body.", tags=["prog-brief"]),
        ]
        result = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF(rows), room=room, current={"text": "", "messages": [], "errors": []},
        ))
        assert result["registry"][-1]["briefs_source"] == "room"
        assert result["registry"][-1]["briefs_known"] is True
        assert result["registry"][-1]["briefs"] == ["[ap:BRIEF1]"]
        assert "Single bind brief body." in result["orientation"]
        assert "Briefs: [ap:BRIEF1]" in result["text"]
        assert "not known" not in result["text"]
    finally:
        store.close()

    # 1b · multi-Brief (including an external Brief outside the program root) with stale programs.brief=[ap:STALE0]
    store2, room2 = _memory_room()
    try:
        _seed_program(store2, brief="[ap:STALE0]")
        body2 = oc_launch.compose_ignition("[ap:PROG01]", False, 1, False, ["[ap:BRIEF1]", "[ap:EXTBR2]"])
        m2 = _seed_message(store2, key="init:cc-c2", to="cc-c2", body=body2, passed_to="cc-c2", passed_seq=1)
        _seed_conductor(store2, "cc-c2", seat_number=1, holds_seat=1, seat_input=m2)

        rows2 = [
            root({"sessions": []}),
            node(2, "SKY001", "SkyView", "Core architecture."),
            node(3, "BRIEF1", "First Brief", "Bind brief one.", tags=["prog-brief"]),
            node(5, "STALE0", "Stale Program Brief", "Must not enter current briefs.", tags=["prog-brief"]),
        ]
        ext_brief = node(4, "EXTBR2", "External Second Brief", "External bind brief two.", parent=999, tags=["prog-brief"])
        wf2 = FakeWF(rows2, external=[ext_brief])
        result2 = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=wf2, room=room2, current={"text": "", "messages": [], "errors": []},
        ))
        assert result2["registry"][-1]["briefs"] == ["[ap:BRIEF1]", "[ap:EXTBR2]"]
        assert result2["registry"][-1]["briefs_known"] is True
        assert "Bind brief one." in result2["orientation"]
        assert "External bind brief two." in result2["orientation"]
        assert "Must not enter current briefs." not in result2["orientation"]
        assert "Briefs: [ap:BRIEF1], [ap:EXTBR2]" in result2["text"]
        assert "not known" not in result2["text"]
    finally:
        store2.close()


def test_room_briefs_from_later_seat_messages_desk_977_filters_non_briefs_and_rings():
    """Scenario 2 (Desk-977 [ap:39A54E]): later steers citing #prog-brief (body or waiting --about ref) join current Briefs;
    non-Brief APs, rings/notices, and untagged prose APs are never promoted or fetched."""
    import oc_launch

    store, room = _memory_room()
    try:
        _seed_program(store, brief="[ap:BRIEF1]")
        init_body = oc_launch.compose_ignition("[ap:PROG01]", False, 1, True, ["[ap:BRIEF1]"])
        m_init = _seed_message(store, key="init:cc-322", to="cc-322", body=init_body, passed_to="cc-322", passed_seq=1,
                               created_at=NOW - 4000)
        _seed_conductor(store, "cc-322", seat_number=322, holds_seat=1, seat_input=m_init)

        # Passed steer naming in-program #prog-brief [ap:BRIEF2] plus non-Brief decision/worker APs & external prose AP
        _seed_message(
            store, key="steer:line2", to="program:[ap:PROG01]", passed_to="cc-322", state="passed", kind="steer",
            body="Start line 2 under [ap:BRIEF2]. See ruling [ap:DEC001], worker [ap:WORK01], and external [ap:UNSEEN].",
            passed_seq=2, created_at=NOW - 3000,
        )
        # Waiting steer to the active seat with --about ref pointing to an external #prog-brief [ap:EXTBR3]
        _seed_message(
            store, key="steer:line3", to="program:[ap:PROG01]", state="waiting", kind="steer",
            body="Line 3 follows.", ref="[ap:EXTBR3]", created_at=NOW - 2000,
        )
        # Ring and notice mentioning another #prog-brief [ap:BRIEF9]: must be excluded by Home 2
        _seed_message(
            store, key="ring:r1", to="program:[ap:PROG01]", passed_to="cc-322", state="passed", kind="ring",
            body="Ring mentioning [ap:BRIEF9]", passed_seq=3, created_at=NOW - 1500,
        )
        _seed_message(
            store, key="notice:n1", to="program:[ap:PROG01]", passed_to="cc-322", state="passed", kind="notice",
            body="Notice mentioning [ap:BRIEF9]", passed_seq=4, created_at=NOW - 1400,
        )

        rows = [
            root({"sessions": []}),
            node(2, "SKY001", "SkyView", "Architecture rule."),
            node(3, "BRIEF1", "Line 1 Brief", "Line 1 scope.", tags=["prog-brief"]),
            node(4, "BRIEF2", "Line 2 Brief", "Line 2 scope (Desk-977).", tags=["prog-brief"]),
            node(5, "BRIEF9", "Ring-Only Brief", "Should not be promoted from ring/notice.", tags=["prog-brief"]),
            node(6, "DEC001", "Decision One", "Not a brief.", tags=["prog-decision"]),
            node(7, "WORK01", "Worker Socket", "Prompt.\n\n## Result\nDone.", tags=["prog-result"]),
        ]
        ext_brief = node(8, "EXTBR3", "Line 3 External Brief", "Line 3 external scope.", parent=999, tags=["prog-brief"])
        unseen_ext = node(9, "UNSEEN", "Unrelated External", "Never fetched from steer prose.", parent=999)
        wf = FakeWF(rows, external=[ext_brief, unseen_ext])

        result = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=wf, room=room, current={"text": "", "messages": [], "errors": []},
        ))
        assert result["registry"][-1]["briefs"] == ["[ap:BRIEF1]", "[ap:BRIEF2]", "[ap:EXTBR3]"]
        assert result["registry"][-1]["briefs_known"] is True
        orient_briefs = [item["handle"] for item in result["items"] if item["section"] == "orientation" and item["class"] == "brief"]
        assert orient_briefs == ["[ap:BRIEF1]", "[ap:BRIEF2]", "[ap:EXTBR3]"]
        for expected in ("Line 1 scope.", "Line 2 scope (Desk-977).", "Line 3 external scope."):
            assert expected in result["orientation"]
        assert "Not a brief." not in result["orientation"]
        assert "Should not be promoted from ring/notice." not in result["orientation"]
        assert not any(
            params.get("node_handle") == "[ap:UNSEEN]" or params.get("root_handle") == "[ap:UNSEEN]"
            for _, _, params in wf.calls
        )
    finally:
        store.close()


def test_room_briefs_handoff_succession_moves_prior_brief_to_history_ignoring_stale_program_brief():
    """Scenario 3: Handoff succession moves -001's [ap:OLD001] to history and keeps only -002's [ap:NEW002] current."""
    import oc_launch

    store, room = _memory_room()
    try:
        # Stale programs.brief still points to [ap:OLD001]
        _seed_program(store, brief="[ap:OLD001]")

        m1_body = oc_launch.compose_ignition("[ap:PROG01]", False, 1, True, ["[ap:OLD001]"])
        m1 = _seed_message(store, key="init:cc-001", to="cc-001", body=m1_body, passed_to="cc-001", passed_seq=1,
                           created_at=NOW - 4000)
        _seed_conductor(store, "cc-001", seat_number=1, holds_seat=0, seat_input=m1, close_requested_at=float(NOW - 2000))

        m2_body = (
            "You are Conductor -002 of [ap:PROG01]. Your program keeps your continuation in its own record.\n"
            "Continue work under the new brief [ap:NEW002]."
        )
        m2 = _seed_message(store, key="handoff:cc-002", to="cc-002", sender="cc-001", body=m2_body,
                           passed_to="cc-002", passed_seq=1, created_at=NOW - 1900)
        _seed_conductor(store, "cc-002", seat_number=2, holds_seat=1, seat_input=m2)

        rows = [
            root({"sessions": []}),
            node(2, "SKY001", "SkyView", "Architecture rule."),
            node(3, "OLD001", "Old Brief", "Superseded wave 1 brief.", tags=["prog-brief"]),
            node(4, "NEW002", "New Brief", "Active wave 2 brief.", tags=["prog-brief"]),
        ]
        result = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF(rows), room=room, current={"text": "", "messages": [], "errors": []},
        ))
        assert [entry["number"] for entry in result["registry"]] == [1, 2]
        assert result["registry"][0]["briefs"] == ["[ap:OLD001]"]
        assert result["registry"][1]["briefs"] == ["[ap:NEW002]"]
        assert "Active wave 2 brief." in result["orientation"]
        assert "Superseded wave 1 brief." not in result["orientation"]
        old_item = next(item for item in result["items"] if item["handle"] == "[ap:OLD001]")
        new_item = next(item for item in result["items"] if item["handle"] == "[ap:NEW002]")
        assert new_item["section"] == "orientation" and new_item["attribution"] == "current Brief"
        assert old_item["section"] == "history" and old_item["conductor"] == 1
        assert old_item["attribution"] == "historical Brief, not current instructions"
        assert "Conductor -001 · cc-001 · report: none · Briefs: [ap:OLD001]" in result["text"]
        assert "Conductor -002 · cc-002 · report: none · Briefs: [ap:NEW002]" in result["text"]
    finally:
        store.close()


@pytest.mark.parametrize(
    ("stopped_at", "stop_kind", "expected_stop"),
    [
        (None, None, "stopped at: not known · stop kind: not known"),
        (float(NOW - 2000), "handoff", f"stopped at: {float(NOW - 2000)} · stop kind: handoff"),
    ],
    ids=["close request without stop", "close request with recorded stop"],
)
def test_room_backfilled_state_preserves_separate_session_facts(tmp_path, stopped_at, stop_kind, expected_stop):
    """A historical close request is not a close or a stop; show only the real Room answer's facts."""
    from engine.prog.reports import ensure as ensure_reports
    from engine.room import Room
    from engine.state.schema import ensure as ensure_state
    from engine.store import Store

    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    try:
        ensure_state(store)
        ensure_reports(store)
        room = Room.over(store)
        _seed_program(store)
        close_requested_at = float(NOW - 1000)
        _seed_conductor(store, "cc-history", holds_seat=0, close_requested_at=close_requested_at)
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET stopped_at = ?, stop_kind = ? WHERE id = ?",
                (stopped_at, stop_kind, "cc-history"),
            )

        answer = room.seat_by_number("program:[ap:PROG01]", 1)
        assert answer["ok"] is True
        assert answer["data"]["holds_seat"] is False
        assert answer["data"]["stopped_at"] == stopped_at
        assert answer["data"]["stop_kind"] == stop_kind
        assert answer["data"]["close_requested_at"] == close_requested_at
        # No current holder or report supplies this row: exercise the historical backfill.
        assert S._all_room_tenures("[ap:PROG01]", room=room) == []
        result = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF([root({"sessions": []})]), room=room,
            current={"text": "", "messages": [], "errors": []},
        ))
        assert len(result["registry"]) == 1
        entry = result["registry"][0]
        assert entry["sessionId"] == "cc-history"
        assert entry["state"] == (
            f"holds seat: no · {expected_stop} · close requested at: {close_requested_at}"
        )
        assert entry["state"] not in ("closed", "running", "stopped")
    finally:
        store.close()


def test_room_briefs_honest_not_known_when_neither_home_answers_and_quiet_on_quick_program():
    """Scenario 4: Full program with neither seat_input nor seat messages naming a Brief discloses honest `not known`
    (never guessing from ConductorState, unsent #prog-brief nodes, or stale programs.brief); quick programs do not."""
    import oc_launch

    # 4a · full program, seat_input=None, zero Brief messages, with tempting ConductorState + unsent #prog-brief + stale programs.brief
    store, room = _memory_room()
    try:
        _seed_program(store, kind="full", skyview=None, brief="[ap:STALE9]")
        _seed_conductor(store, "cc-none", seat_number=1, holds_seat=1, seat_input=None)
        rows = [
            root({"sessions": []}),
            node(3, "UNSENT", "Unsent Brief", "Never sent to holder.", tags=["prog-brief"]),
            node(4, "STATE1", "⚙️ ConductorState", "```yaml\nconductor_state:\n  briefs: ['[ap:UNSENT]']\n```\n"),
        ]
        result = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF(rows), room=room, current={"text": "", "messages": [], "errors": []},
        ))
        assert result["registry"][-1]["briefs"] == []
        assert result["registry"][-1]["briefs_known"] is False
        assert "Conductor -001 · cc-none · report: none · Briefs: not known" in result["text"]
        assert "Current Briefs: not known" in result["orientation"]
        assert any("Current Briefs: not known" in q for q in result["qualifications"])
        assert "Never sent to holder." not in result["orientation"]
        assert "STALE9" not in result["text"]
    finally:
        store.close()

    # 4b · full program, non-null seat_input notice with no Brief and zero Brief messages
    store_b, room_b = _memory_room()
    try:
        _seed_program(store_b, kind="full", skyview=None, brief=None)
        m_notice = _seed_message(
            store_b, key="bind:program:[ap:PROG01]:1", to="cc-bind",
            body="You hold program:[ap:PROG01] as Conductor -001 from now; messages to the seat reach you after this one.",
            passed_to="cc-bind", passed_seq=1,
        )
        _seed_conductor(store_b, "cc-bind", seat_number=1, holds_seat=1, seat_input=m_notice)
        result_b = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF([root({"sessions": []})]), room=room_b,
            current={"text": "", "messages": [], "errors": []},
        ))
        assert result_b["registry"][-1]["briefs_known"] is False
        assert "Briefs: not known" in result_b["text"]
        assert "Current Briefs: not known" in result_b["orientation"]
    finally:
        store_b.close()

    # 4c · quick program: assignment is orientation; never emit a false full-program Brief `not known` notice
    store_q, room_q = _memory_room()
    try:
        _seed_program(store_q, kind="quick", skyview=None, brief=None)
        q_body = oc_launch.compose_quick_ignition("[ap:PROG01]", "[ap:JOB001]", False, 1, True)
        m_q = _seed_message(store_q, key="init:cc-q1", to="cc-q1", body=q_body, passed_to="cc-q1", passed_seq=1)
        _seed_conductor(store_q, "cc-q1", seat_number=1, holds_seat=1, seat_input=m_q)
        q_rows = [
            root({"sessions": []}, policy={"profile": "quick", "job": "[ap:JOB001]"}),
            node(2, "JOB001", "Quick Job", "Fix the bug.\n\n## Result\nFixed.\n", tags=["prog-result"]),
        ]
        result_q = asyncio.run(S.gather_program(
            "[ap:PROG01]", wf=FakeWF(q_rows), room=room_q, current={"text": "", "messages": [], "errors": []},
        ))
        assert "Fix the bug." in result_q["orientation"]
        assert "Current Briefs: not known" not in result_q["orientation"]
        assert not any("Current Briefs: not known" in q for q in result_q["qualifications"])
    finally:
        store_q.close()


@pytest.mark.parametrize("failing_method", ["session", "message", "messages", "seat_latest_number"])
def test_room_briefs_propagates_room_errors_loudly(failing_method):
    """Scenario 5: Failing Room.session / Room.message / Room.messages raises loudly (never swallowed into `not known`)."""
    import oc_launch

    store, real_room = _memory_room()
    try:
        _seed_program(store, kind="full")
        m1 = _seed_message(
            store, key="init:cc-err", to="cc-err",
            body=oc_launch.compose_ignition("[ap:PROG01]", False, 1, True, ["[ap:BRIEF1]"]),
            passed_to="cc-err", passed_seq=1,
        )
        _seed_conductor(store, "cc-err", seat_number=1, holds_seat=1, seat_input=m1)

        class _FailingRoom:
            def __getattr__(self, name):
                if name == failing_method:
                    return lambda *a, **kw: {
                        "ok": False,
                        "error": {"code": "unknown_coverage", "message": f"injected {failing_method} error"},
                    }
                return getattr(real_room, name)

        rows = [root({"sessions": []}), node(3, "BRIEF1", "Brief", "Body.", tags=["prog-brief"])]
        with pytest.raises(RuntimeError, match=f"injected {failing_method} error"):
            asyncio.run(S.gather_program(
                "[ap:PROG01]", wf=FakeWF(rows), room=_FailingRoom(),
                current={"text": "", "messages": [], "errors": []},
            ))
    finally:
        store.close()
