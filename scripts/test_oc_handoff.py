"""P4 exercises the shared hand-over engine with real journals and controlled owners."""
import asyncio
import copy
import importlib
import json
from pathlib import Path

import pytest
import yaml

import conductor_bookkeeping as B
from test_conductor_bookkeeping_effects import EffectRuntime, Interrupted, LegacyInventoryRuntime
from test_conductor_bookkeeping_forms import fenced, handoff_request
from test_oc_step import episode


class HandoffRuntime(EffectRuntime):
    """The offline hand-over owner: a legacy, non-engine double.

    A seeded store may supply tenure facts, but does not give this double the
    SQLite saga's authority. The explicit fixture boundary below keeps these
    authored-state tests legacy; test_engine_bookkeeping.py and the caller tests
    exercise the real SQLite saga without that override.
    """
    engine_authority = False
    # The fixture whose injected Room answers a legacy path that opens none itself.
    current = None
    instances = []

    def __init__(self, directory, *, quick=False):
        super().__init__(quick=quick)
        HandoffRuntime.current = self
        HandoffRuntime.instances.append(self)
        self.journal_directory = directory
        self.events, self.launched, self.cards = [], [], []
        self.launch_result = {"status": "bound", "phase": "bound", "target": "cc-successor",
                              "number": 4, "seated_at": self.now(), "predecessor_archived": True,
                              "first_send": {"accepted": True}, "binding": {"verified": True}, "raw_exit": 0}
        self.recovery = None
        root_name, note = self.notes["[ap:PROG]"]
        note = note.replace("  - n: 3", "  - number: 3").replace(
            "    opencode_session_id: cc-conductor", "    opencode_session_id: cc-conductor\n    state: running\n    report: null")
        self.notes["[ap:PROG]"] = root_name, note
        self.notes["[ap:WORK]"] = "[ap:WORK] 📁 Working notes", ""
        self.notes["[ap:TETHER]"] = "[ap:TETHER] An external to-do", "Keep this original text."
        self.notes["[ap:HTML01]"] = "[ap:HTML01] HTML report", "The already-written HTML report."
        from program_cards import render_note, replace_parts
        self.notes["[ap:CARD01]"] = "[ap:CARD01] 📇 Card #prog-card", render_note(replace_parts(
            {}, purpose="The existing program's purpose.", by="Conductor -003", at=0,
            report_add={"id": "HTML01", "name": "The existing report", "address": "https://example.test/report"}))
        self.notes["[ap:ARTIFACTS]"] = "[ap:ARTIFACTS] 🧹 Development artifacts", "Another worker's retained root.\n"
        self.parents.update({"[ap:WORK]": "[ap:PROG]", "[ap:ARTIFACTS]": "[ap:PROG]"})

    async def inventory(self, program):
        value = await super().inventory(program)
        for node in value["nodes"]:
            if node["id"] in self.parents:
                node["parent"] = self.parents[node["id"]]
        return value

    async def call(self, family, verb, params, **kwargs):
        self.events.append((verb, copy.deepcopy(params)))
        if verb == "unfreeze":
            self.frozen.difference_update(params["handles"])
            for handle in params["handles"]:
                name, note = self.notes[handle]
                self.notes[handle] = name.replace(" #frozen", ""), note
            return {"success": True, "detail": {"thawed": [{"root": h} for h in params["handles"]], "refused": []}}
        if verb == "pin":
            return {"success": True, "detail": {"pinned": [{"node": h} for h in params["handles"]], "refused": []}}
        reply = await super().call(family, verb, params, **kwargs)
        if verb == "freeze":
            for handle in params["handles"]:
                name, note = self.notes[handle]
                if " #frozen" not in name:
                    self.notes[handle] = name + " #frozen", note
        return reply

    async def plan_self_resume(self, program, successor=None):
        self.events.append(("launch dry run", copy.deepcopy(successor)))
        return {"raw_exit": 0, "output": "DRY RUN — existing launch owner; no session created."}

    async def check_records(self, plan, *, journal):
        from oc_records_check import check_note
        handles = [plan["program"], plan["state"]["handle"], journal.data["produce"]["log"],
                   journal.data["produce"]["receipt"]]
        errors = []
        for handle in dict.fromkeys(handles):
            for block in check_note(self.notes[handle][1]):
                errors.extend(block["errors"])
        return {"errors": errors}

    async def launch_handoff(self, *, journal, facts):
        self.events.append(("launch", {}))
        self.launched.append(copy.deepcopy(facts))
        return copy.deepcopy(self.launch_result)

    async def reconcile_handoff(self, *, journal, receipt):
        self.events.append(("reconcile launch", {}))
        return copy.deepcopy(self.recovery)

    async def close_handoff_row(self, program, number, report, *, journal):
        self.events.append(("registry close", {"number": number, "report": report}))
        return {"closed": number, "report": report}

    async def land_handoff_html(self, report, human, *, journal):
        self.events.append(("html land", {"report": report, "human": human}))
        assert human not in self.frozen
        name, note = self.notes[human]
        line = f"HTML report → The existing report · {report} · https://example.test/report"
        if line not in note:
            self.notes[human] = name, note.replace("Full record →", line + "\n\nFull record →", 1)
        return {"linked": True, "human": human, "report": report, "line": line}

    async def write_card(self, program, card, *, journal):
        self.events.append(("card", copy.deepcopy(card)))
        self.cards.append(copy.deepcopy(card))
        return {"written": True}


@pytest.fixture(autouse=True)
def _legacy_room_seam(monkeypatch):
    """Keep this named legacy double out of the SQLite saga and use its injected
    Room for quick-state measurement. Retain and close any real tenure reader;
    production parsing, measurement and the unrelated real-saga fixtures stay intact."""
    program_is_quick = B._program_is_quick
    engine_backed = B._engine_backed
    HandoffRuntime.current = None
    HandoffRuntime.instances = []

    def quick(program, *, room=None):
        if room is None and HandoffRuntime.current is not None:
            room = HandoffRuntime.current.room
        return program_is_quick(program, room=room)

    monkeypatch.setattr(B, "_program_is_quick", quick)
    monkeypatch.setattr(B, "_engine_backed", lambda runtime: (
        False if isinstance(runtime, HandoffRuntime) else engine_backed(runtime)))
    yield
    stores = {id(store): store for runtime in HandoffRuntime.instances
              if (store := getattr(runtime, "store", None)) is not None}
    for store in stores.values():
        store.close()
    HandoffRuntime.current = None
    HandoffRuntime.instances = []


def request_for(runtime, **changes):
    value = handoff_request(**changes)
    context = asyncio.run(B._context("[ap:PROG]", runtime))
    inventory = B.tidy_inventory(context["state"])["inventory"]
    value["tidy"] = {"inventory": inventory, "keep": list(inventory), "retire": []}
    return value


def execute(runtime, request):
    return asyncio.run(B.execute_handoff("[ap:PROG]", request, runtime=runtime))


def state(runtime):
    key = "quick_state" if "quick_state:" in runtime.notes["[ap:PROG]"][1] else "conductor_state"
    handle = "[ap:PROG]" if key == "quick_state" else "[ap:STATE]"
    return B._record(runtime.notes[handle][1], key)


@pytest.mark.parametrize("quick", [False, True])
def test_dry_run_prints_full_plan_without_effects(tmp_path, quick):
    H = importlib.import_module("oc_handoff")
    runtime = HandoffRuntime(tmp_path / "journal", quick=quick)
    request = request_for(runtime)
    path = tmp_path / "request.yaml"
    source = "# Exact authored input.\n" + yaml.safe_dump({"handoff_request": request}, sort_keys=False)
    path.write_text(source)
    args = H.parser().parse_args(["[ap:PROG]", "--file", str(path), "--dry-run"])
    original = copy.deepcopy(runtime.notes)
    result = asyncio.run(H.run(args, runtime=runtime))
    rendered = H.render(result)
    for label in ("Dry run: no effects.", "Program: [ap:PROG]", "State: ", "Tidy: ", "Pages: ", "Links/card: ",
                  "Self-resume: ", "Effects ("):
        assert label in rendered
    assert "```yaml" not in rendered and "conductor_report:" not in rendered
    assert len(rendered.encode("utf-8")) < 1200
    assert result["sizes"]["state"]["after_basis"] == "projected"
    assert result["submitted_text"] == source
    assert runtime.notes == original and not runtime.calls and not runtime.launched
    assert not (tmp_path / "journal").exists()


@pytest.mark.parametrize("command", ["handoff", "step"])
@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("json_output", [False, True])
@pytest.mark.parametrize("message,wire_text", [
    ("SCRY size (336) exceeds limit (0)", False),
    ("TypeError: '<' not supported between instances of 'NoneType' and 'int'", True),
])
def test_scry_refusal_reaches_both_command_errors(
        tmp_path, monkeypatch, capsys, command, dry_run, json_output, message, wire_text):
    """Use the real runtime inventory and CLI error path, not a mocked planner.

    The fake is installed at oc_seal.SealClient, the concrete client both adapters
    build in run(); the retired oc_view.Workflowy seam is a loud tripwire, so
    reverting either adapter import fails here instead of reaching a real daemon.
    """
    from contextlib import nullcontext
    import oc_seal
    import oc_view
    from test_conductor_bookkeeping_forms import ReadRuntime

    adapter = importlib.import_module("oc_" + command)
    wf = ReadRuntime()
    before = copy.deepcopy(wf.notes)
    calls = []
    refusal = {"success": False, "operation": "node.scry",
               "error": {"code": "operation_failed", "message": message}}

    async def scry_only(family, verb, params, **kwargs):
        assert (family, verb) == ("node", "scry")
        calls.append(copy.deepcopy(params))
        return json.dumps(refusal) if wire_text else copy.deepcopy(refusal)

    monkeypatch.setattr(wf, "call", scry_only)
    monkeypatch.setattr(oc_seal, "SealClient", lambda: nullcontext(wf))

    def retired_client():
        raise AssertionError("the adapter built oc_view.Workflowy; it must construct oc_seal.SealClient")

    monkeypatch.setattr(oc_view, "Workflowy", retired_client)
    runtime_type = LegacyInventoryRuntime
    directory = tmp_path / "journal"
    monkeypatch.setattr(adapter, "BookkeepingRuntime",
                        lambda client: runtime_type(client, journal_directory=directory))
    if command == "handoff":
        path = tmp_path / "request.yaml"
        path.write_text(yaml.safe_dump({"handoff_request": handoff_request()}), encoding="utf-8")
        argv = ["[ap:PROG]", "--file", str(path)]
    else:
        argv = ["[ap:PAGE]"]
    argv += ["--dry-run"] if dry_run else []
    argv += ["--json"] if json_output else []

    assert adapter.main(argv) == (75 if not dry_run else 2)
    captured = capsys.readouterr()
    assert not captured.out
    if not dry_run:
        rendered = captured.err
        assert "bookkeeping_migration_pending" in rendered
        assert len(calls) == 0 and wf.notes == before and not wf.writes
        assert not directory.exists()
        return
    if json_output:
        error = json.loads(captured.err)
        assert error["code"] == "operation_failed"
        assert error["step"] == "check" and error["outcome"] == "failed"
        rendered = error["message"]
    else:
        assert captured.err.startswith(f"{command}: check: ")
        rendered = captured.err
    assert message in rendered and "operation_failed" in rendered
    assert "node.scry" in rendered and "[ap:PROG]" in rendered
    assert "missing scry root" not in rendered and "Traceback" not in captured.err
    assert len(calls) == 1 and wf.notes == before and not wf.writes
    assert not directory.exists()


@pytest.mark.parametrize("root_note", ["The root note.", None])
def test_runtime_inventory_requests_complete_archive_inclusive_scry(root_note):
    from types import SimpleNamespace
    calls = []
    reply = {"root": {"id": "root", "name": "Program", "note": root_note},
             "children": [{"id": "folder", "parent_id": "root", "name": "📁 Group", "note": None,
                           "children": [{"id": "child", "parent_id": "folder", "name": "Record",
                                         "note": "The whole record.", "children": [], "children_status": "complete"}],
                           "children_status": "complete"}],
             "node_count": 3, "export_root_children_status": "complete"}

    async def scry(family, verb, params):
        calls.append((family, verb, copy.deepcopy(params)))
        return json.dumps(reply)

    runtime = LegacyInventoryRuntime(SimpleNamespace(call=scry))
    inventory = asyncio.run(runtime.inventory("[ap:PROG]"))
    assert calls == [("node", "scry", {"root_handle": "[ap:PROG]", "allow_anchor_dock": True,
                                     "include_archives": True, "size_limit": 0})]
    assert inventory["root"] == "root"
    assert [row["id"] for row in inventory["nodes"]] == ["root", "folder", "child"]
    assert [row["note"] for row in inventory["nodes"]] == [root_note or "", "", "The whole record."]
    assert inventory["nodes"][2]["parent_id"] == "folder"
    assert reply["children"][0]["note"] is None


@pytest.mark.parametrize("quick", [False, True])
def test_handoff_dry_run_accepts_empty_note_group_through_real_inventory(tmp_path, monkeypatch, quick):
    from types import SimpleNamespace
    import oc_archive_cut
    import oc_handoff

    runtime = HandoffRuntime(tmp_path / "journal", quick=quick)
    runtime.notes["empty-note-group"] = "📁 Group", None
    runtime.parents["empty-note-group"] = "[ap:PROG]"
    runtime.parents["[ap:OLD]"] = "empty-note-group"
    monkeypatch.setattr(oc_archive_cut, "ledger_read", lambda: [])
    calls = []

    async def scry(family, verb, params):
        assert (family, verb) == ("node", "scry")
        calls.append(copy.deepcopy(params))
        nodes = {handle: {"id": handle, "name": name, "note": note,
                          "parent_id": runtime.parents.get(handle, "[ap:PROG]"),
                          "children": [], "children_status": "complete"}
                 for handle, (name, note) in runtime.notes.items()}
        root = nodes["[ap:PROG]"]
        root["parent_id"] = None
        for handle, node in nodes.items():
            if handle != root["id"]:
                nodes[node["parent_id"]]["children"].append(node)
        return json.dumps({"root": root, "children": root["children"], "node_count": len(nodes),
                           "export_root_children_status": "complete"})

    runtime.inventory = LegacyInventoryRuntime(SimpleNamespace(call=scry)).inventory
    request = request_for(runtime)
    path = tmp_path / "request.yaml"
    path.write_text(yaml.safe_dump({"handoff_request": request}), encoding="utf-8")
    args = oc_handoff.parser().parse_args(["[ap:PROG]", "--file", str(path), "--dry-run"])
    before = copy.deepcopy(runtime.notes)
    plan = asyncio.run(oc_handoff.run(args, runtime=runtime))
    assert "Dry run: no effects." in oc_handoff.render(plan)
    assert calls and all(p["size_limit"] == 0 and p["include_archives"] for p in calls)
    assert runtime.notes == before and not runtime.calls and not runtime.launched
    assert not runtime.journal_directory.exists()


def test_runtime_inventory_still_validates_successful_scry_completeness():
    from types import SimpleNamespace
    from oc_archive_inventory import InventoryIncomplete

    async def scry(family, verb, params):
        return {"success": True, "root": {"id": "root", "name": "Program", "note": ""},
                "children": [], "node_count": 2, "export_root_children_status": "complete"}

    with pytest.raises(InventoryIncomplete, match="node_count mismatch"):
        asyncio.run(LegacyInventoryRuntime(SimpleNamespace(call=scry)).inventory("[ap:PROG]"))


@pytest.mark.parametrize("quick", [False, True])
def test_long_next_step_survives_dry_run_and_execution(tmp_path, quick):
    import oc_handoff
    long_step = (
        "Read [ap:SPEC] and collect the existing worker without shortening the next assignment. " * 5
        + 'Then preserve café, 漢字 and the original "quoted" words.'
    )
    for index, next_step in enumerate((
        long_step, long_step + " Then report: keep every word.",
        long_step + "\nKeep this separate line and its full instruction.",
    )):
        runtime = HandoffRuntime(tmp_path / str(index) / "journal", quick=quick)
        if quick:
            name, note = runtime.notes["[ap:PROG]"]
            runtime.notes["[ap:PROG]"] = name, note.replace(
                "quick_state:\n", "quick_state:\n  next_step: Collect the worker.\n")
        request = request_for(runtime, next_step=next_step)
        path = tmp_path / f"request-{index}.yaml"
        path.write_text(yaml.safe_dump({"handoff_request": request}, sort_keys=False), encoding="utf-8")
        args = oc_handoff.parser().parse_args(["[ap:PROG]", "--file", str(path), "--dry-run"])
        before = copy.deepcopy(runtime.notes)
        plan = asyncio.run(oc_handoff.run(args, runtime=runtime))
        candidate = B._record(plan["candidate"]["note"], plan["state"]["key"])
        assert candidate["next_step"] == candidate["handoff"]["next_step"] == next_step
        assert plan["startup_facts"]["next_step"] == next_step
        assert "Dry run: no effects." in oc_handoff.render(plan)
        assert runtime.notes == before and not runtime.calls and not runtime.launched
        assert not runtime.journal_directory.exists()
        args.dry_run = False
        result = asyncio.run(oc_handoff.run(args, runtime=runtime))
        assert result["outcome"] == "completed" and len(runtime.launched) == 1
        assert state(runtime)["next_step"] == state(runtime)["handoff"]["next_step"] == next_step
        assert runtime.launched[0]["next_step"] == next_step


@pytest.mark.parametrize("quick", [False, True])
def test_handoff_with_empty_assignment_rows(tmp_path, quick):
    for empty in ("null", "list", "absent"):
        runtime = HandoffRuntime(tmp_path / empty, quick=quick)
        target, key = ("[ap:PROG]", "quick_state") if quick else ("[ap:STATE]", "conductor_state")
        name, note = runtime.notes[target]
        live = B._record(note, key)
        field = "support" if quick else "in_flight"
        if empty == "absent":
            live.pop(field, None)
        else:
            live[field] = None if empty == "null" else []
        if quick:
            live["active_socket"] = None
        note = name_and_quick(runtime, live) if quick else fenced({key: live})
        if empty == "null":
            note = note.replace(f"{field}: null", f"{field}:")
        runtime.notes[target] = name, note
        request = request_for(runtime)
        plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
        assert plan["startup_facts"]["unresolved"] == []
        result = execute(runtime, request)
        assert result["outcome"] == "completed", result.get("pending")
        assert len(runtime.launched) == 1
        assert result["startup_facts"]["unresolved"] == runtime.launched[0]["unresolved"] == []
        final = state(runtime)
        assert (field in final) == (field in live)
        if field in live:
            assert final[field] == live[field]
        assert final["handoff"]["successor"]["session_id"] == "cc-successor"


@pytest.mark.parametrize("quick", [False, True])
def test_handoff_preserves_rules_owed_and_unresolved_work(tmp_path, quick):
    runtime = HandoffRuntime(tmp_path, quick=quick)
    target, key = ("[ap:PROG]", "quick_state") if quick else ("[ap:STATE]", "conductor_state")
    name, note = runtime.notes[target]
    live = B._record(note, key)
    live.update(pending_halt={"flag": "human", "question": "The human has not answered."}, memory={
        "schema_version": 1, "threads": {},
        "rules": {"kept": {"scope": "[ap:PROG]", "fact": "Keep this standing human rule.", "next": "Apply it.",
                           "source": "[ap:OLD]", "leaves": "When withdrawn."}},
        "owed": {"later": {"scope": "[ap:PROG]", "fact": "An owed promise.", "next": "Return to it.",
                           "source": "[ap:OLD]", "leaves": "When fulfilled."}}})
    runtime.notes[target] = name, fenced({key: live}) if not quick else name_and_quick(runtime, live)
    request = request_for(runtime, waits=[{"kind": "seat", "target": "cc-worker", "socket": "[ap:OLD]",
                                           "expected": "The unresolved worker will return."}],
                          chat_only_notes=[{"text": "The human's exact chat-only words.", "speaker": "Dan",
                                            "time": "2026-12-01T05:00:00Z", "class": "rules"}],
                          tethers=[{"handle": "[ap:TETHER]", "line": "📍 STATUS ← [ap:PROG] · 2026-12-01 · Parser landed · record: [ap:STATE]"}],
                          development_artifacts=[{"root": "/literal/retained/root", "needs": "The continuing worker.",
                                                  "release": "After integration."}])
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    final = state(runtime)
    assert final["pending_halt"] == live["pending_halt"] and final["memory"] == live["memory"]
    assert final["handoff"]["next_reads"] == ["[ap:SPEC]"]
    assert final["handoff"]["successor"]["session_id"] == "cc-successor"
    assert final["handoff"]["chat_only_notes"][0]["handle"] in runtime.notes
    assert "The human's exact chat-only words." in "\n".join(n for _, n in runtime.notes.values())
    assert "Another worker's retained root." in runtime.notes["[ap:ARTIFACTS]"][1]
    assert "/literal/retained/root" in runtime.notes["[ap:ARTIFACTS]"][1]
    assert runtime.notes["[ap:TETHER]"][1].startswith("Keep this original text.")
    if not quick:
        assert final["in_flight"] == live["in_flight"]
    else:
        assert final["worker_sessions"] == live["worker_sessions"] and "in_flight" not in final
    before = len(runtime.launched)
    assert execute(runtime, request)["outcome"] == "completed"
    assert len(runtime.launched) == before == 1


def name_and_quick(runtime, live):
    note = runtime.notes["[ap:PROG]"][1]
    old = B._document(note, "quick_state")
    body, offset, key, value = old
    start, end = offset + key.start_mark.index, offset + value.end_mark.index
    return note[:start] + yaml.safe_dump({"quick_state": live}, sort_keys=False) + note[end:]


@pytest.mark.parametrize("backend", ["cc-", "ses_"])
@pytest.mark.parametrize("phase", ["created", "ignited", "bound", "predecessor archival incomplete"])
def test_successor_phase_failures_never_launch_again(tmp_path, backend, phase):
    runtime = HandoffRuntime(tmp_path)
    target = backend + "successor"
    runtime.launch_result = {"status": "bound" if phase in ("bound", "predecessor archival incomplete") else "unknown",
                             "phase": phase, "target": target, "number": 4, "raw_exit": 2,
                             "predecessor_archived": phase == "bound", "seated_at": runtime.now()}
    request = request_for(runtime)
    first = execute(runtime, request)
    assert first["successor"]["target"] == target
    assert len(runtime.launched) == 1
    if phase in ("created", "ignited"):
        assert first["outcome"] == "unknown" and not first.get("manual_resume")
        runtime.recovery = {**runtime.launch_result, "status": "bound", "phase": "bound",
                            "predecessor_archived": True, "binding": {"verified": True}}
    second = execute(runtime, request)
    assert second["outcome"] == "completed" and len(runtime.launched) == 1
    assert state(runtime)["handoff"]["successor"]["session_id"] == target
    assert not second.get("manual_resume")


def test_report_freeze_and_continuation_pointer(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    result = execute(runtime, request)
    report, human = result["produce"]["report"], result["produce"]["human"]
    assert report in runtime.frozen and human in runtime.frozen
    body = runtime.notes[report][1]
    old_human_note = runtime.notes[human][1]
    assert "[ap:STATE]" in body and "cc-successor" not in body
    assert B._record(body, "conductor_report")["session_number"] == 3
    assert "prog-human" in next(p["tags"] for _, verb, p, _ in runtime.calls
                               if verb == "point.capture" and p["parent_handle"] == report)
    assert result["registry_link"]["report"] == report
    continued = request_for(runtime, id="handoff-003-continuation")
    # This fixture represents the same session's later terminal continuation.
    continued["occasion"] = "halt"
    continued["card"] = {"result": "Waiting for the human.", "owed": "Dan: answer the question."}
    second = execute(runtime, continued)
    assert second["produce"]["report"] == report and second["produce"]["human"] != human
    assert body in runtime.notes[report][1]
    assert "Continuation · 2026-12-01" in runtime.notes[report][1]
    assert runtime.notes[human][1] == old_human_note


def _dry_run_capture(runtime):
    """A hand-captured dry-run plan under Working notes: no effects, frozen.

    Its printed plan carries this session's sample ``conductor_report`` fence,
    exactly like the P6 dry-run page the live hand-over once continued.
    """
    note = ("Dry run: no effects.\n\nreport\n" + fenced({"conductor_report": {
        "schema_version": 1, "program": "[ap:PROG]", "session_number": 3,
        "opencode_session_id": "cc-conductor", "recorded_at": "2026-12-01T19:54:19Z",
        "author": "Conductor -003", "reconstructed": False, "occasion": "handoff",
        "observed_state": "in_progress", "conductor_state": "[ap:STATE]"}})
            + "\nDry-run sample. No acceptance is claimed.\n")
    add_node(runtime, "[ap:DRY]", "🧾 dry run · handoff-003-dry · no effects #frozen", note, "[ap:WORK]")
    runtime.frozen.add("[ap:DRY]")
    return note


def test_dry_run_capture_is_not_continued_as_the_report(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    dry = _dry_run_capture(runtime)
    request = request_for(runtime)
    result = execute(runtime, request)
    report, human = result["produce"]["report"], result["produce"]["human"]
    # A fresh Report is created at the program root, titled per the recipe.
    assert report != "[ap:DRY]" and "Conductor Report · 003" in runtime.notes[report][0]
    assert runtime.parents[report] == "[ap:PROG]"
    assert result["registry_link"]["report"] == report
    # The captured dry-run page stays byte-identical and frozen.
    assert runtime.notes["[ap:DRY]"] == ("[ap:DRY] 🧾 dry run · handoff-003-dry · no effects #frozen", dry)
    assert "[ap:DRY]" in runtime.frozen
    assert not any(verb == "unfreeze" and "[ap:DRY]" in p["handles"] for _, verb, p, _ in runtime.calls)
    # The Report the run created is still the report a later stop continues.
    continued = request_for(runtime, id="handoff-003-continuation")
    continued["occasion"] = "halt"
    continued["card"] = {"result": "Waiting for the human.", "owed": "Dan: answer the question."}
    second = execute(runtime, continued)
    assert second["produce"]["report"] == report
    assert "Continuation · 2026-12-01" in runtime.notes[report][1]
    assert runtime.notes["[ap:DRY]"][1] == dry and "[ap:DRY]" in runtime.frozen


def test_linked_dry_run_page_is_refused_before_effects(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    _dry_run_capture(runtime)
    name, note = runtime.notes["[ap:PROG]"]
    runtime.notes["[ap:PROG]"] = name, note.replace("report: null", 'report: "[ap:DRY]"')
    request = request_for(runtime)
    with pytest.raises(B.BookkeepingError, match="not this numbered session's Conductor Report"):
        execute(runtime, request)
    assert not runtime.calls and not runtime.launched
    assert "[ap:DRY]" in runtime.frozen


def test_unlinked_report_page_at_the_root_is_still_continued(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    add_node(runtime, "[ap:RPT]", "Conductor Report · 003 #frozen", fenced({"conductor_report": {
        "schema_version": 1, "program": "[ap:PROG]", "session_number": 3,
        "opencode_session_id": "cc-conductor", "recorded_at": "2026-12-01T06:00:00Z",
        "author": "Conductor -003", "reconstructed": False, "occasion": "handoff",
        "observed_state": "in_progress", "conductor_state": "[ap:STATE]"}})
             + "The earlier stop's account.\n", "[ap:PROG]")
    runtime.frozen.add("[ap:RPT]")
    request = request_for(runtime)
    result = execute(runtime, request)
    assert result["produce"]["report"] == "[ap:RPT]"
    assert result["registry_link"]["report"] == "[ap:RPT]"
    assert "The earlier stop's account." in runtime.notes["[ap:RPT]"][1]
    assert "Continuation · 2026-12-01" in runtime.notes["[ap:RPT]"][1]


@pytest.mark.parametrize("occasion", ["handoff", "halt", "work_complete", "seal"])
def test_terminal_card_keeps_html_report_rule(tmp_path, occasion):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime, occasion=occasion)
    if occasion != "handoff":
        request["card"] = {"result": "The authored stop.", "owed": "none"}
    if occasion in ("work_complete", "seal"):
        with pytest.raises(B.BookkeepingError, match="report"):
            execute(runtime, request)
        assert not runtime.calls and not runtime.launched
        request["card"]["no_report"] = "The Conductor explicitly chose no report for this fixture."
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    assert len(runtime.launched) == (1 if occasion == "handoff" else 0)
    if occasion == "handoff":
        assert "result" not in runtime.cards[0] and state(runtime)["stage"] != "done"
    assert not any(event == "html land" for event, _ in runtime.events)


def test_done_stop_links_html_before_human_freeze(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime, occasion="work_complete",
                          card={"result": "The work is complete.", "owed": "none", "report": "[ap:HTML01]"})
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    report, human = result["produce"]["report"], result["produce"]["human"]
    events = [name for name, _ in runtime.events]
    land = events.index("html land")
    human_freeze = next(i for i, (verb, p) in enumerate(runtime.events) if verb == "freeze" and human in p["handles"])
    assert land < human_freeze and report in runtime.frozen
    assert "HTML report → The existing report · [ap:HTML01]" in runtime.notes[human][1]
    execute(runtime, request)
    assert [name for name, _ in runtime.events].count("html land") == 1
    assert runtime.notes[human][1].count("HTML report →") == 1


def test_startup_facts_appendix_is_optional_and_factual():
    from conductor_handoff_facts import attach_handoff_facts
    ignition = "You are the CONDUCTOR. Read [ap:QE4RXD] and follow it. Resuming from [ap:PROG]."
    assert attach_handoff_facts(ignition, None) == ignition


def test_handoff_carries_without_recounting(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    one = episode()
    request = request_for(runtime, unhandled_returns=[{"socket": "[ap:OLD]", "session": "ses_old",
                                                       "observation": one, "expected": "Still unread."}])
    result = execute(runtime, request)
    path = Path(result["observations"]["path"])
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert {r["return_id"] for r in rows} == {one["return_id"]}
    assert not any("handled_at" in r for r in rows)
    assert result["startup_facts"]["return_observations"]["carried_ids"] == [one["return_id"]]
    B.observe_return({**one, "handled_at": "2026-12-01T08:00:00Z", "input_id": "successor-input"},
                     observation_file=str(path))
    latest = json.loads(path.read_text().splitlines()[-1])
    assert latest["returned_at"] == one["returned_at"] and latest["input_id"] == "successor-input"


def test_handoff_observation_failure_does_not_gate_the_launch(tmp_path, monkeypatch):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime, unhandled_returns=[{"observation": episode(), "socket": "[ap:OLD]"}])
    original = B.observe_return
    monkeypatch.setattr(B, "observe_return", lambda *a, **k: (_ for _ in ()).throw(OSError("Controlled publication failure.")))
    first = execute(runtime, request)
    assert first["outcome"] == "completed" and len(runtime.launched) == 1
    assert first["observations"]["pending"]
    monkeypatch.setattr(B, "observe_return", original)
    second = execute(runtime, request)
    assert not second["observations"]["pending"] and len(runtime.launched) == 1


@pytest.mark.parametrize("boundary", ["before intent", "after intent", "after call", "after acknowledgement",
                                     "after verification", "after completion"])
@pytest.mark.parametrize("effect", ["handoff log capture", "handoff log freeze", "report capture", "report human capture",
                                   "report freeze", "report human freeze"])
def test_handoff_resumes_each_workflowy_effect(tmp_path, boundary, effect):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    runtime.stop_at = boundary, effect
    with pytest.raises(Interrupted):
        execute(runtime, request)
    assert runtime.stopped
    result = execute(runtime, request)
    assert result["outcome"] == "completed" and len(runtime.launched) == 1
    reports = [h for h, (_, note) in runtime.notes.items() if "conductor_report:" in note]
    assert len(reports) == 1


def add_node(runtime, handle, title, note, parent):
    runtime.notes[handle] = handle + " " + title, note
    runtime.parents[handle] = parent


@pytest.mark.parametrize("quick", [False, True])
def test_handoff_state_and_open_prefix_size_tracking(tmp_path, quick, capsys):
    runtime = HandoffRuntime(tmp_path, quick=quick)
    if not quick:
        add_node(runtime, "[ap:UNIT01]", "📁 Unit 1", "The open unit.", "[ap:PROG]")
        add_node(runtime, "[ap:EMPTY1]", "📁 Unit 2", "An open unit without a PREFIX.", "[ap:PROG]")
        add_node(runtime, "[ap:CLOSED]", "📁 Unit 3", "The closed unit.", "[ap:PROG]")
        add_node(runtime, "[ap:EARLY1]", "⚖️ CONSOLIDATION · PREFIX · accepted", fenced({"gate_record": {
            "artifact": "CONSOLIDATION", "kind": "PREFIX", "status": "accepted", "form": "SYNTHESIZE",
            "covers": {"scope": "[ap:UNIT01]", "rows": []}, "rev": 1}}), "[ap:UNIT01]")
        accepted = fenced({"gate_record": {
            "artifact": "CONSOLIDATION", "kind": "PREFIX", "status": "accepted", "form": "SYNTHESIZE",
            "covers": {"scope": "[ap:UNIT01]", "rows": [], "absorbs": ["[ap:EARLY1]"]}, "rev": 2}})
        accepted += "\nThe current accepted PREFIX: café 🧭.\n" * 800
        add_node(runtime, "[ap:PREFIX]", "⚖️ CONSOLIDATION · PREFIX · accepted", accepted, "[ap:UNIT01]")
        detail = "Its report-detail child: 漢字 🧭.\n" * 700
        add_node(runtime, "[ap:DETAIL]", "Report details", detail, "[ap:PREFIX]")
        add_node(runtime, "[ap:DRAFT1]", "⚖️ CONSOLIDATION · PREFIX · DRAFT", fenced({"gate_record": {
            "artifact": "CONSOLIDATION", "kind": "PREFIX", "status": "draft", "running_prefix": True}}), "[ap:UNIT01]")
        add_node(runtime, "[ap:FINAL1]", "⚖️ CONSOLIDATION · FINAL · accepted", fenced({"gate_record": {
            "artifact": "CONSOLIDATION", "kind": "FINAL", "status": "accepted",
            "covers": {"scope": "[ap:CLOSED]", "rows": []}}}), "[ap:CLOSED]")
    target, key = ("[ap:PROG]", "quick_state") if quick else ("[ap:STATE]", "conductor_state")
    name, note = runtime.notes[target]
    value = B._record(note, key)
    value["legacy_large"] = "An exact multibyte sole-home record: café 漢字 🧭. " * 2000
    runtime.notes[target] = name, name_and_quick(runtime, value) if quick else fenced({key: value})
    request = request_for(runtime)
    request["tidy"]["keep"].remove("legacy:legacy_large")
    request["tidy"]["retire"] = [{"id": "legacy:legacy_large", "reason": "The Conductor retired this record.",
                                  "source": "[ap:OLD]"}]
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
    before = plan["state"]["bytes"]
    assert plan["state_plan"]["after"]["version"] == int(plan["state"]["value"].get("version", 0)) + 2
    assert before > 40000
    assert plan["sizes"]["state"]["bytes_before_tidy"] == before
    assert plan["sizes"]["state"]["after_basis"] == "projected"
    if quick:
        assert plan["sizes"]["open_unit_prefixes"] == []
    else:
        prefixes = plan["sizes"]["open_unit_prefixes"]
        assert [(r["unit"], r["prefix"]) for r in prefixes] == [
            ("[ap:UNIT01]", "[ap:PREFIX]"), ("[ap:EMPTY1]", None)]
        assert prefixes[0]["bytes"] == len((accepted + detail).encode("utf-8"))
        assert prefixes[1]["bytes"] is None
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    assert result["startup_facts"]["state"]["version"] == plan["state_plan"]["after"]["version"]
    sizes = result["sizes"]
    assert sizes["state"]["bytes_before_tidy"] == before
    assert sizes["state"]["after_basis"] == "actual"
    assert sizes["state"]["bytes_after_tidy"] < before
    report = runtime.notes[result["produce"]["report"]][1]
    assert B._record(report, "sizes") == sizes
    assert len(runtime.launched) == 1
    assert not capsys.readouterr().out
    import oc_handoff
    assert "warning" not in oc_handoff.render(result).lower()


def test_handoff_legacy_and_new_arrivals_are_preserved(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    name, note = runtime.notes["[ap:STATE]"]
    value = B._record(note, "conductor_state")
    value["memory"] = {"schema_version": 1, "threads": {}, "rules": {
        "arrival": {"scope": "[ap:PROG]", "fact": "A new standing rule after the file was written.",
                    "next": "Keep this rule.", "source": "[ap:OLD]", "leaves": "When withdrawn."}}, "owed": {}}
    runtime.notes["[ap:STATE]"] = name, fenced({"conductor_state": value})
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    assert state(runtime)["memory"] == value["memory"]
    assert "legacy_story" in state(runtime)
    assert result["startup_facts"]["unreviewed_arrivals"] == ["rules:arrival"]
    log = runtime.notes[result["produce"]["log"]][1]
    assert "legacy_story" not in log  # It was kept, not silently classified as record.


def test_handoff_requires_dispositions_only_for_the_reviewed_inventory(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    request["tidy"]["keep"] = []
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
    assert plan["inventory"]["items"] and not plan["state_plan"]["selection_complete"]
    with pytest.raises(B.BookkeepingError, match="keep or retire"):
        execute(runtime, request)
    assert not runtime.calls and not runtime.launched and not list(tmp_path.iterdir())


@pytest.mark.parametrize("boundary", ["after native intent", "after native acknowledgement"])
def test_handoff_native_interruption_does_not_repeat_the_owner(tmp_path, boundary):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    runtime.stop_at = boundary, "self-resume"
    with pytest.raises(Interrupted):
        execute(runtime, request)
    assert runtime.stopped
    if boundary == "after native intent":
        runtime.recovery = {"status": "not sent", "not_sent": True}
    result = execute(runtime, request)
    assert result["outcome"] == "completed" and len(runtime.launched) == 1


def test_handoff_duplicate_invocations_join(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    async def together():
        return await asyncio.gather(B.execute_handoff("[ap:PROG]", request, runtime=runtime),
                                    B.execute_handoff("[ap:PROG]", request, runtime=runtime))
    first, second = asyncio.run(together())
    assert first["outcome"] == second["outcome"] == "completed"
    assert len(runtime.launched) == 1
    assert first["produce"] == second["produce"]


def test_only_established_absence_prints_the_manual_sentence(tmp_path):
    import oc_handoff
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    runtime.launch_result = {"status": "absent", "absence_proven": True, "number": 4, "raw_exit": 2}
    result = execute(runtime, request)
    assert result["outcome"] == "failed"
    assert "Open a fresh session and paste:" in oc_handoff.render(result)
    assert result["manual_resume"].endswith("Resuming from [ap:PROG].")


@pytest.mark.parametrize("backend", ["claude", "opencode"])
@pytest.mark.parametrize("bound", [False, True])
def test_production_reconciliation_reads_native_identity_not_a_title(tmp_path, monkeypatch, backend, bound):
    from types import SimpleNamespace
    import oc_claude
    import oc_client
    fake = HandoffRuntime(tmp_path)
    target = "cc-00000000-0000-0000-0000-000000000004" if backend == "claude" else "ses_successor4"
    row = {"number": 4, "opencode_session_id": None if backend == "claude" else (target if bound else None),
           "state": "running" if bound else "registered"}
    if backend == "claude" and bound:
        row["execution"] = {"backend": "claude", "id": target}
    root_name, root_note = fake.notes["[ap:PROG]"]
    root = B._yaml(B._fence_blocks(root_note)[0][1])
    root["program_interface"]["sessions"].append(row)
    fake.notes["[ap:PROG]"] = root_name, fenced(root)
    runtime = LegacyInventoryRuntime(fake, journal_directory=tmp_path)
    producer = {"schema_version": 1, "id": "handoff-003", "session_number": 3}
    journal = SimpleNamespace(program="[ap:PROG]", plan={"input": producer, "session": {
        "number": 3, "opencode_session_id": "cc-conductor" if backend == "claude" else "ses_conductor"}})
    labels = {"registry_n": 4, "program_core": "PROG"}
    record = {"role": "conductor", "program": "[ap:PROG]", "labels": labels, "last_input_uuid": "native-input"}
    monkeypatch.setattr(oc_claude, "status", lambda target: {"record": record, "phase": "busy"})
    monkeypatch.setattr(oc_client, "oc_get", lambda path: {"metadata": {
        "kind": "conductor", "conductor_n": 4, "program": "[ap:PROG]"}})
    import oc_stamp
    monkeypatch.setattr(oc_client, "oc_messages", lambda target: [
        {"id": "native-input", "type": "user",
         "text": "Reworded ignition message.",
         "metadata": {"stamp": oc_stamp.send_stamp(kind="launch", leg=1)[0]}}])
    receipt = {"number": 4, "target": target, "output_path": str(tmp_path / "native.log"),
               "output": "CREATED " + target, "raw_exit": 2, "child_finished": True}
    value = asyncio.run(runtime.reconcile_handoff(journal=journal, receipt=receipt))
    assert value["target"] == target and value["status"] == ("bound" if bound else "unknown")
    if bound:
        assert value["first_send"] == "native-input" and not value["predecessor_archived"]
    else:
        assert value["phase"] == "ignited" and not value.get("absence_proven")


class DeadStartRuntime(HandoffRuntime):
    """The first self-resume starts a Conductor that dies before any input; the seat step must replace it once."""

    def __init__(self, directory, *, reconcile_result, quick=False):
        super().__init__(directory, quick=quick)
        self.reconcile_result = reconcile_result
        self.first_launch = {"status": "unknown", "phase": "created", "target": "cc-dead0001",
                             "number": 4, "raw_exit": 2, "child_finished": True,
                             "error": "The existing successor is not yet proved ignited and bound."}

    async def launch_handoff(self, *, journal, facts):
        self.events.append(("launch", {}))
        self.launched.append(copy.deepcopy(facts))
        return copy.deepcopy(self.first_launch if len(self.launched) == 1 else self.launch_result)

    async def reconcile_handoff(self, *, journal, receipt):
        self.events.append(("reconcile launch", {}))
        return copy.deepcopy(self.reconcile_result)


def dead_reconcile(**changes):
    """The production reconcile's own classification for a start its launch owner proves dead before any input."""
    return {**{"status": "dead", "phase": "dead before input", "dead_before_input": ["cc-dead0001"],
               "lifecycle": "replaceable", "target": "cc-dead0001", "number": 4,
               "evidence": {"basis": "The owner finished; the only native start it names died before any input."}},
            **changes}


def test_handoff_replaces_a_claude_start_proved_dead_before_input(tmp_path):
    """The complete retry boundary: an uncertain first self-resume whose only native start died before any input
    seats a fresh successor, and the dead id stays on the receipt as the evidence it is. Fails before the fix: the
    seat step stopped at `successor_incomplete` with nothing launched twice."""
    runtime = DeadStartRuntime(tmp_path, reconcile_result=dead_reconcile())
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "completed"
    assert len(runtime.launched) == 2                     # the dead start, then its replacement
    assert result["successor"]["status"] == "bound" and result["successor"]["target"] == "cc-successor"
    assert result["successor"]["replaced_dead"]["ids"] == ["cc-dead0001"]
    assert "died before any input" in result["successor"]["replaced_dead"]["basis"]
    assert state(runtime)["handoff"]["successor"]["session_id"] == "cc-successor"
    assert [name for name, _ in runtime.events].count("launch") == 2


def test_handoff_preserves_fresh_uncertainty_and_can_retry_a_later_proven_death(tmp_path):
    """An unproved replacement retains its own evidence; a later proven no-input death has no new retry cap."""
    class TwiceDead(DeadStartRuntime):
        async def launch_handoff(self, *, journal, facts):
            self.events.append(("launch", {}))
            self.launched.append(copy.deepcopy(facts))
            return {**copy.deepcopy(self.first_launch), "target": f"cc-dead-{len(self.launched)}"}

        async def reconcile_handoff(self, *, journal, receipt):
            return dead_reconcile(target=receipt["target"], dead_before_input=[receipt["target"]])

    runtime = TwiceDead(tmp_path, reconcile_result=dead_reconcile())
    request = request_for(runtime)
    result = execute(runtime, request)
    assert result["outcome"] == "unknown"
    assert len(runtime.launched) == 2
    assert result["successor"]["replaced_dead"]["ids"] == ["cc-dead-1"]
    assert result["successor"]["target"] == "cc-dead-2"
    assert "manual_resume" not in result or not result["manual_resume"]
    repeated = execute(runtime, request)
    assert repeated["outcome"] == "unknown" and len(runtime.launched) == 3
    assert repeated["successor"]["replaced_dead"]["ids"] == ["cc-dead-1", "cc-dead-2"]


def test_handoff_preserves_proved_absence_of_the_replacement(tmp_path):
    runtime = DeadStartRuntime(tmp_path, reconcile_result=dead_reconcile())
    runtime.launch_result = {"status": "absent", "absence_proven": True, "number": 4, "child_finished": True}
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "failed" and len(runtime.launched) == 2
    assert result["manual_resume"] and result["successor"]["replaced_dead"]["ids"] == ["cc-dead0001"]


@pytest.mark.parametrize("reconcile_result,why", [
    ({"status": "unknown", "number": 4, "error": "The existing successor is not yet proved ignited and bound."},
     "not yet proved ignited and bound"),
    ({"status": "absent", "absence_proven": True, "number": 4}, "no successor was created"),
])
def test_handoff_starts_no_replacement_for_a_doubtful_or_absent_successor(tmp_path, reconcile_result, why):
    """UNKNOWN and proved absence keep today's behaviour exactly: one self-resume, no replacement, and only proved
    absence prints the manual resume sentence."""
    runtime = DeadStartRuntime(tmp_path, reconcile_result=reconcile_result)
    result = execute(runtime, request_for(runtime))
    assert len(runtime.launched) == 1
    assert "replaced_dead" not in result["successor"]
    if reconcile_result["status"] == "absent":
        assert result["outcome"] == "failed"
        assert "Open a fresh session and paste:" in __import__("oc_handoff").render(result)
    else:
        assert result["outcome"] == "unknown"
        assert "manual_resume" not in result or not result["manual_resume"]
        assert why in result["successor"]["error"]


def claude_dead(**changes):
    """A Claude host record for row 4 that died before any input (the launch owner's own excuse, ff14711c)."""
    return {"execution_id": "cc-dead0001", "role": "conductor", "program": "[ap:PROG]",
            "labels": {"registry_n": 4, "program_core": "PROG", "title": "[ap:PROG]-004 · Program"},
            "state": "exited", "owner": "gone", "last_input_uuid": None, "last_input_at": None,
            "pending_message_uuids": [], "pending_recovery": None, "native_wake_pending": False, **changes}


def claude_reconcile(tmp_path, monkeypatch, record, *, bound=False, target=None):
    """Run the production reconcile against a registry holding no row-4 candidate and this one host record."""
    from types import SimpleNamespace
    import oc_claude
    import oc_launch
    fake = HandoffRuntime(tmp_path)
    if bound:
        async def registry(*args, **kwargs):
            return None, [{"number": 4, "opencode_session_id": record["execution_id"]}]
        monkeypatch.setattr("oc_registry.read_registry", registry)
    monkeypatch.setattr(oc_launch, "claude_records",
                        lambda *args, **kwargs: (None, {record["execution_id"]: record}, None))
    monkeypatch.setattr(oc_claude, "status",
                        lambda target: {"record": record, "phase": "gone", "labels": record.get("labels") or {}})
    runtime = LegacyInventoryRuntime(fake, journal_directory=tmp_path)
    journal = SimpleNamespace(program="[ap:PROG]", plan={
        "input": {"session_number": 3}, "session": {"number": 3, "opencode_session_id": "cc-conductor"}})
    receipt = {"number": 4, "argv": ["launch", "[ap:PROG]", "--self-resume"], "child_finished": True,
               "output": "CREATED cc-dead0001\nThe launch never got its first input.\n"}
    if target:
        receipt["target"] = target
    return asyncio.run(runtime.reconcile_handoff(journal=journal, receipt=receipt))


def test_reconcile_handoff_classifies_a_row_stamped_dead_start_as_replaceable_never_absent(tmp_path, monkeypatch):
    """The production classification the seat step relies on: the launch owner's dead_before_input rule decides,
    and the row-stamped dead start is neither a doubtful successor nor proved creation absence."""
    value = claude_reconcile(tmp_path, monkeypatch, claude_dead())
    assert value["status"] == "dead" and value["dead_before_input"] == ["cc-dead0001"]
    assert value["lifecycle"] == "replaceable" and not value.get("absence_proven")
    assert value["phase"] == "dead before input"


@pytest.mark.parametrize("bound", [False, True])
def test_reconcile_handoff_uses_the_same_dead_rule_for_a_stored_or_bound_target(tmp_path, monkeypatch, bound):
    record = claude_dead()
    value = claude_reconcile(tmp_path, monkeypatch, record, bound=bound, target=record["execution_id"])
    assert value["status"] == "dead" and value["dead_before_input"] == [record["execution_id"]]


def test_reconcile_handoff_does_not_excuse_a_stored_target_for_another_row(tmp_path, monkeypatch):
    record = claude_dead()
    record["labels"]["registry_n"] = 9
    value = claude_reconcile(tmp_path, monkeypatch, record, target=record["execution_id"])
    assert value["status"] == "unknown" and "dead_before_input" not in value


@pytest.mark.parametrize("change,why", [
    ({"owner": "host"}, "not proved dead"),
    ({"state": "ready", "owner": "host"}, "not proved dead"),
    ({"last_input_uuid": "msg-1"}, "not proved dead"),
    ({"last_input_at": 1796633769}, "not proved dead"),
    ({"pending_message_uuids": ["msg-9"]}, "not proved dead"),
    ({"pending_recovery": {"at": 1}}, "not proved dead"),
    ({"native_wake_pending": True}, "not proved dead"),
])
def test_reconcile_handoff_keeps_todays_doubt_for_a_start_the_rule_cannot_excuse(tmp_path, monkeypatch, change, why):
    """The exclusion is exactly the launch owner's: anything it cannot prove dead before input stays a doubtful
    successor — no absence, no replacement, the existing recovery instructions."""
    value = claude_reconcile(tmp_path, monkeypatch, claude_dead(**change))
    assert value["status"] == "unknown" and not value.get("absence_proven")
    assert "dead_before_input" not in value
    assert "recovery instructions" in value["error"] and why in "not proved dead"


def test_reconcile_handoff_leaves_a_dead_start_its_labels_do_not_claim_as_doubt(tmp_path, monkeypatch):
    """The launch owner applies its rule to the row's own labelled records; a dead Conductor-looking record this
    row's labels never claim stays an unverified native candidate, exactly as today."""
    record = claude_dead()
    record["labels"] = {"title": "[ap:PROG]-004 · Unlabelled"}
    value = claude_reconcile(tmp_path, monkeypatch, record)
    assert value["status"] == "unknown" and value["candidates"] == ["cc-dead0001"]
    assert "neither a successor binding nor its absence is established" in value["error"]


def test_native_launch_releases_the_program_mutation_section(tmp_path):
    import fcntl
    class Runtime(HandoffRuntime):
        async def launch_handoff(self, *, journal, facts):
            with (journal.program_directory / "mutation.lock").open("rb") as lock:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            return await super().launch_handoff(journal=journal, facts=facts)
    runtime = Runtime(tmp_path)
    assert execute(runtime, request_for(runtime))["outcome"] == "completed"


def test_citable_receipt_keeps_process_output_local(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    runtime.launch_result["output"] = "The existing launch owner's complete output.\n" * 500
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "completed" and result["successor"]["output"]
    published = B._record(runtime.notes[result["produce"]["receipt"]][1], "conductor_run")
    assert "output" not in published["successor"]
    assert published["successor"]["target"] == "cc-successor"
    assert json.loads(Path(result["journal"]).read_text())["successor"]["output"]


def test_startup_facts_preserve_lexical_numeric_scope_handles(tmp_path):
    from conductor_handoff_facts import parse_handoff_facts
    runtime = HandoffRuntime(tmp_path)
    name, note = runtime.notes["[ap:STATE]"]
    runtime.notes["[ap:STATE]"] = name, note.replace("  active_scopes:\n  - '[ap:PROG]'", "  active_scopes: [01234567]")
    assert "active_scopes: [01234567]" in runtime.notes["[ap:STATE]"][1]
    assert B._record(runtime.notes["[ap:STATE]"][1], "conductor_state")["active_scopes"] == [342391]
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "completed"
    assert result["startup_facts"]["active_scopes"] == ["01234567"]
    assert parse_handoff_facts(json.dumps(result["startup_facts"])).active_scopes == ("01234567",)
    assert "active_scopes: [01234567]" in runtime.notes["[ap:STATE]"][1]


def test_handoff_recovers_unpublished_prior_episode_without_a_new_return(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    row = episode()
    directory = tmp_path / "PROG" / "prior-operation"
    directory.mkdir(parents=True)
    (directory / "journal.json").write_text(json.dumps({
        "observation_records": {"pending": {"value": row, "published": False}}}))
    request = request_for(runtime)
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=runtime))
    assert plan["startup_facts"]["return_observations"]["carried_ids"] == [row["return_id"]]
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    records = [json.loads(line) for line in Path(result["observations"]["path"]).read_text().splitlines()]
    assert {r["return_id"] for r in records} == {row["return_id"]}
    assert all(r["returned_at"] == row["returned_at"] and "handled_at" not in r for r in records)


def test_registry_report_link_preserves_flow_rows_and_binding_comments(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    name, note = runtime.notes["[ap:PROG]"]
    runtime.notes["[ap:PROG]"] = name, (
        "Keep this root prose.\n```yaml\nprogram_interface:\n  state: '[ap:STATE]'\n  sessions:\n"
        "    - {number: 3, opencode_session_id: cc-conductor, state: running, report: null, "
        "unknown: 'Keep  two spaces.'} # Preserve this binding comment.\n"
        "policy:\n  profile: minimal\n```\nKeep the exact tail.\n")
    before = runtime.notes["[ap:PROG]"][1]
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "completed"
    after = runtime.notes["[ap:PROG]"][1]
    assert after == before.replace("report: null", 'report: "' + result["produce"]["report"] + '"')


def test_handoff_retirement_has_a_frozen_copy_before_removal(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    request["tidy"]["keep"].remove("legacy:legacy_story")
    request["tidy"]["retire"] = [{"id": "legacy:legacy_story", "source": "[ap:OLD]",
                                  "reason": "The Conductor filed this sole-home fact."}]
    before = runtime.notes["[ap:STATE]"][1]
    runtime.stop_at = "after completion", "handoff log freeze"
    with pytest.raises(Interrupted):
        execute(runtime, request)
    assert runtime.notes["[ap:STATE]"][1] == before
    logs = [h for h in runtime.frozen if "conductor_log:" in runtime.notes[h][1]]
    assert len(logs) == 1 and "An unclassified sole-home fact." in runtime.notes[logs[0]][1]
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    assert "legacy_story" not in state(runtime)
    assert not any(verb == "edit" and p.get("node_handle") == logs[0] for _, verb, p, _ in runtime.calls)


def test_successful_existing_owner_receipt_adds_no_native_availability_gate(tmp_path, monkeypatch):
    from types import SimpleNamespace
    runtime = HandoffRuntime(tmp_path)
    name, note = runtime.notes["[ap:PROG]"]
    root = B._yaml(B._fence_blocks(note)[0][1])
    root["program_interface"]["sessions"].append({"number": 4, "opencode_session_id": "ses_successor4", "state": "running"})
    runtime.notes["[ap:PROG]"] = name, fenced(root)
    owner = LegacyInventoryRuntime(runtime, journal_directory=tmp_path)
    async def unavailable(*args, **kwargs):
        raise AssertionError("A conclusive launch receipt must not commission another native availability check.")
    monkeypatch.setattr(owner, "_handoff_native_evidence", unavailable)
    journal = SimpleNamespace(program="[ap:PROG]", plan={
        "input": {"session_number": 3}, "session": {"number": 3, "opencode_session_id": "ses_conductor"}})
    import oc_receipt
    rec_line = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok", session="ses_successor4", agent="conductor", root="[ap:PROG]", row=4,
        allocation="created", ignited=True, bound=True))
    receipt = {"number": 4, "raw_exit": 2, "child_finished": True, "output_path": str(tmp_path / "owner.log"),
               "output": "CREATED ses_successor4\nIGNITION prompt → 200  msg_input\n"
                         "✅ bound: row -004.opencode_session_id = ses_successor4\n"
                         "⚠️ predecessor archival is incomplete\n" + rec_line + "\n"}
    result = asyncio.run(owner.reconcile_handoff(journal=journal, receipt=receipt))
    assert result["status"] == "bound" and not result["predecessor_archived"]
    assert result["native_evidence"]["owner_receipt"] is True


@pytest.mark.parametrize("raw_exit", [0, 2, 7])
def test_production_self_resume_adapter_keeps_its_exact_command_and_raw_result(tmp_path, raw_exit):
    fake = HandoffRuntime(tmp_path / "journal")
    request = request_for(fake)
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=fake))
    journal = B.OperationJournal(plan, directory=tmp_path / "journal")
    journal.initialize()
    journal.data["successor"] = {"status": "in progress", "phase": "intent", "number": 4}
    journal.save()
    import oc_receipt
    dry_rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "dry_run", agent="conductor", root="[ap:PROG]", row=4,
        predecessor={"row": 3, "session": "cc-conductor"}))
    launch_rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "ok" if raw_exit == 0 else "failed", session="ses_successor4", agent="conductor",
        root="[ap:PROG]", row=4, allocation="created", ignited=False, bound=False))
    script = tmp_path / "owner.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$@\" > \"" + str(tmp_path / "argv.txt") + "\"\n"
        "case \" $* \" in\n"
        "  *' --dry-run '*)\n"
        "    echo '  SELF-RESUME: predecessor row -003 (cc-conductor) is the caller; it will be marked stopped'\n"
        "    printf '%s\\n' '" + dry_rec + "'\n"
        "    exit 0;;\n"
        "esac\n"
        "echo 'CREATED ses_successor4'\n"
        "echo 'The existing owner reports an exact phase, not an inferred absence.'\n"
        "printf '%s\\n' '" + launch_rec + "'\n"
        "exit " + str(raw_exit) + "\n")
    runtime = LegacyInventoryRuntime(fake, journal_directory=tmp_path / "journal")
    runtime.launcher = str(script)
    async def reconcile(*, journal, receipt):
        return {**receipt, "status": "unknown", "target": "ses_successor4", "phase": "created"}
    runtime.reconcile_handoff = reconcile
    result = asyncio.run(runtime.launch_handoff(journal=journal, facts=plan["startup_facts"]))
    assert result["raw_exit"] == raw_exit and result["target"] == "ses_successor4"
    assert result["status"] == "unknown" and result["child_finished"] is True
    assert "CREATED ses_successor4" in result["output"]
    argv = (tmp_path / "argv.txt").read_text().splitlines()
    assert argv[:4] == ["launch", "[ap:PROG]", "--self-resume", "--handoff-facts-file"]
    assert json.loads(Path(argv[4]).read_text()) == plan["startup_facts"]
    assert "raw exit " + str(raw_exit) in journal.process_log.read_text()


SUCCESSOR_SEAT = {"model": "zai-coding-plan/glm-5.3-flash", "variant": "max"}


def seat_words(seat):
    return [word for key in ("model", "variant") if key in seat for word in ("--" + key, seat[key])]


def recorded_self_resume(tmp_path, successor=None):
    """Plan the stop, then run the production self-resume adapter against a launcher that logs every argv."""
    fake = HandoffRuntime(tmp_path / "journal")
    request = request_for(fake, **({"successor": dict(successor)} if successor else {}))
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request, runtime=fake))
    journal = B.OperationJournal(plan, directory=tmp_path / "journal")
    journal.initialize()
    journal.data["successor"] = {"status": "in progress", "phase": "intent", "number": 4}
    journal.save()
    import oc_receipt
    dry_rec = oc_receipt.format_receipt(oc_receipt.build_receipt(
        "dry_run", agent="conductor", root="[ap:PROG]", row=4,
        predecessor={"row": 3, "session": "cc-conductor"}))
    log, script = tmp_path / "argv.log", tmp_path / "owner.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        "printf '%s\\n' \"$@\" '---' >> \"" + str(log) + "\"\n"
        "case \" $* \" in\n"
        "  *' --dry-run '*) printf '%s\\n' '" + dry_rec + "'; exit 0;;\n"
        "esac\n"
        "echo 'CREATED ses_successor4'\n")
    runtime = LegacyInventoryRuntime(fake, journal_directory=tmp_path / "journal")
    runtime.launcher = str(script)

    async def reconcile(*, journal, receipt):
        return {**receipt, "status": "unknown", "target": "ses_successor4", "phase": "created"}
    runtime.reconcile_handoff = reconcile
    result = asyncio.run(runtime.launch_handoff(journal=journal, facts=plan["startup_facts"]))
    words = [block.splitlines() for block in log.read_text().split("---\n") if block]
    return fake, plan, words, result


@pytest.mark.parametrize("seat", [SUCCESSOR_SEAT, {"model": SUCCESSOR_SEAT["model"]}, {"variant": "xhigh"}])
def test_successor_seat_reaches_both_launch_words_and_the_preview(tmp_path, seat):
    fake, plan, words, result = recorded_self_resume(tmp_path, seat)
    assert [payload for name, payload in fake.events if name == "launch dry run"] == [seat]
    assert plan["self_resume"]["successor"] == seat
    assert len(words) == 2
    assert words[0] == ["launch", "[ap:PROG]", "--self-resume", "--dry-run", "--json", *seat_words(seat)]
    assert words[1] == ["launch", "[ap:PROG]", "--self-resume", "--handoff-facts-file", words[1][4], "--json",
                        *seat_words(seat)]
    assert json.loads(Path(words[1][4]).read_text()) == plan["startup_facts"]
    assert result["argv"] == words[1]


def test_absent_successor_seat_keeps_todays_exact_launch_words(tmp_path):
    fake, plan, words, result = recorded_self_resume(tmp_path)
    assert [payload for name, payload in fake.events if name == "launch dry run"] == [None]
    assert "successor" not in plan["self_resume"]
    assert words == [["launch", "[ap:PROG]", "--self-resume", "--dry-run", "--json"],
                     ["launch", "[ap:PROG]", "--self-resume", "--handoff-facts-file", words[1][4], "--json"]]
    assert result["argv"] == words[1]


def test_handoff_successor_record_carries_the_requested_seat(tmp_path):
    plain = HandoffRuntime(tmp_path / "plain")
    today = execute(plain, request_for(plain))["successor"]
    runtime = HandoffRuntime(tmp_path / "seat")
    result = execute(runtime, request_for(runtime, successor=dict(SUCCESSOR_SEAT)))
    assert result["outcome"] == "completed" and len(runtime.launched) == 1
    assert result["successor"].keys() == today.keys() | SUCCESSOR_SEAT.keys()
    assert {k: result["successor"][k] for k in ("model", "variant")} == SUCCESSOR_SEAT
    published = B._record(runtime.notes[result["produce"]["receipt"]][1], "conductor_run")
    assert {k: published["successor"][k] for k in ("model", "variant")} == SUCCESSOR_SEAT
    final = state(runtime)["handoff"]["successor"]
    assert list(final) == ["number", "session_id", "seated_at", "by", "backend", "model", "variant", "execution"]
    assert {k: final[k] for k in ("model", "variant")} == SUCCESSOR_SEAT


def test_handoff_without_a_successor_seat_writes_todays_record(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    result = execute(runtime, request_for(runtime))
    assert result["outcome"] == "completed"
    assert "model" not in result["successor"] and "variant" not in result["successor"]
    final = state(runtime)["handoff"]["successor"]
    assert list(final) == ["number", "session_id", "seated_at", "by", "backend", "execution"]
    published = B._record(runtime.notes[result["produce"]["receipt"]][1], "conductor_run")
    assert "model" not in published["successor"] and "variant" not in published["successor"]


def test_dry_run_can_render_existing_registry_yaml_clocks(tmp_path):
    from datetime import datetime, timezone
    import oc_handoff
    runtime = HandoffRuntime(tmp_path)
    plan = asyncio.run(B.plan_handoff("[ap:PROG]", request_for(runtime), runtime=runtime))
    plan["session"]["registered_at"] = datetime(2026, 12, 1, tzinfo=timezone.utc)
    rendered = oc_handoff.render(plan)
    assert "Dry run: no effects." in rendered and "session -003" in rendered
    as_json = json.dumps(B._journal_values(plan), ensure_ascii=False)
    assert "2026-12-01T00:00:00+00:00" in as_json


def test_handoff_render_concise_live_and_unreviewed_tidy(tmp_path):
    import oc_handoff
    runtime = HandoffRuntime(tmp_path / "j1")
    req = request_for(runtime)
    # Unreviewed tidy items show copy-pasteable digests in dry run; reviewed ones stay one count line.
    req_unrev = copy.deepcopy(req)
    req_unrev["tidy"] = {"inventory": {}, "keep": [], "retire": []}
    plan_unrev = asyncio.run(B.plan_handoff("[ap:PROG]", req_unrev, runtime=runtime))
    out_unrev = oc_handoff.render(plan_unrev)
    assert "2 unreviewed" in out_unrev and "Tidy unreviewed:" in out_unrev and "legacy:legacy_story" in out_unrev

    runtime2 = HandoffRuntime(tmp_path / "j2")
    runtime2.launch_result["output"] = "VERBOSE LAUNCH LOG " * 200
    live = execute(runtime2, request_for(runtime2))
    out_live = oc_handoff.render(live)
    assert "Conductor hand-over: completed" in out_live
    assert "Successor seated: -004 (cc-successor)" in out_live
    assert "Return observations:" in out_live
    assert "VERBOSE LAUNCH LOG" not in out_live
    assert "Tidy inventory:" not in out_live and "Size observations:" not in out_live
    assert len(out_live.encode("utf-8")) < 800

    # Non-bound successor keeps raw exit and owner output for recovery.
    live_fail = copy.deepcopy(live)
    live_fail["outcome"] = "unknown"
    live_fail["successor"] = {"status": "unknown", "target": "cc-doubt", "phase": "created",
                              "raw_exit": 2, "output": "NEEDED RECOVERY DETAILS"}
    out_fail = oc_handoff.render(live_fail)
    assert "Self-resume raw exit: 2" in out_fail and "NEEDED RECOVERY DETAILS" in out_fail


@pytest.mark.parametrize("occasion", ["handoff", "halt", "work_complete"])
def test_production_card_adapter_reuses_the_owner_and_adopts_a_lost_write(tmp_path, monkeypatch, occasion):
    from types import SimpleNamespace
    import program_cards as C
    runtime = HandoffRuntime(tmp_path)
    node = {"id": "[ap:CARD01]", "name": runtime.notes["[ap:CARD01]"][0],
            "note": runtime.notes["[ap:CARD01]"][1]}
    async def terrain(*args):
        return {"id": "[ap:PROG]"}, [node]
    monkeypatch.setattr(C, "_terrain", terrain)
    written = []
    async def write(self, wf, program, **kwargs):
        written.append(kwargs)
        parts = C.replace_parts(C.parse_note(node["note"]), at=123, **kwargs)
        node["note"] = C.render_note(parts)
        return {"written": True}
    monkeypatch.setattr(C.ProgramCards, "write", write)
    card = {"progress": "~40% · Continuing the current program."} if occasion == "handoff" else {
        "result": "The authored stop.", "owed": "none", "no_report": "The authored reason."}
    journal = SimpleNamespace(plan={"kind": "handoff", "input": {"session_number": 3, "occasion": occasion}})
    owner = LegacyInventoryRuntime(runtime, journal_directory=tmp_path)
    assert asyncio.run(owner.write_card("[ap:PROG]", card, journal=journal))["written"]
    before = node["note"]
    recovered = asyncio.run(owner.write_card("[ap:PROG]", card, journal=journal))
    assert recovered["reconciled"] and len(written) == 1 and node["note"] == before
    if occasion == "handoff":
        assert "state" not in written[0] and "result" not in written[0]
    else:
        assert written[0]["state"] == ("halted" if occasion == "halt" else "done")


def test_repeated_handoff_identity_is_independent_of_ap_case(tmp_path):
    runtime = HandoffRuntime(tmp_path)
    request = request_for(runtime)
    first = execute(runtime, request)
    second = asyncio.run(B.execute_handoff("[ap:prog]", request, runtime=runtime))
    assert first["produce"] == second["produce"] and len(runtime.launched) == 1


def test_handoff_unhandled_return_reaches_seat_evidence(tmp_path, monkeypatch):
    """WO2-1: the hand-over's unhandled-return path reaches the same production
    evidence through the same returned_observation method."""
    import oc_claude
    monkeypatch.setattr(oc_claude, "status", lambda target: {
        "phase": "done",
        "record": {"last_input_uuid": "native-input-7",
                   "last_activity_at": "2026-12-01T05:55:00Z"},
        "last_result": {"cursor": 70},
    })
    runtime = HandoffRuntime(tmp_path)
    runtime.returned_observation = B.BookkeepingRuntime.returned_observation.__get__(runtime)
    request = request_for(runtime, unhandled_returns=[{"socket": "[ap:OLD]", "expected": "Still unread."}])
    result = execute(runtime, request)
    assert result["outcome"] == "completed"
    path = Path(result["observations"]["path"])
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()] \
        if path.exists() else []
    seat = [r for r in rows if r.get("target_session") == "cc-worker"]
    assert seat, "no observation of the unhandled returned seat reached returns.jsonl"
    assert seat[-1]["program"] == "[ap:PROG]" and seat[-1]["kind"] == "seat"
    assert not any("Unhandled return 1 has no established completion episode" in str(line)
                   for line in result["observations"].get("limitations", []))
