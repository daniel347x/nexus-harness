"""Before-move rechecks use injected clients and reads only; never live --apply."""
import asyncio
import contextlib
import io
import json
from unittest.mock import patch

import pytest
import oc_archive_cut as A
import oc_archive_daily as D


@pytest.mark.parametrize("change", ["keep", "scope", "structured_scope", "in_flight", "already_moved", "resolved"])
def test_rechecks_each_move_new_keeps_writers_scopes_and_resume(change):
    root = {"uuid": "root", "name": "[ap:ROOT] Program"}
    parent = {"id": "parent", "name": "Session"}
    rows = [{"uuid": i, "name": f"[ap:{i.upper()}] completed socket", "parent_id": "root", "note": "## Result\ndone", "modified_at": 1} for i in ("one", "two")]
    state = {"active_scopes": [], "keep_writable": {"written": 1, "nodes": []}}
    original = {"number": 0, "closed": "previous wave", "program": [{"row": r} for r in rows], "working": []}
    calls, reads = [], []

    class WF:
        async def call(self, family, verb, params):
            calls.append((family, verb, params))
            assert family in ("anchor", "node") and verb in ("dock.peek", "move")
            return json.dumps({"success": True, "rows": [{"uuid": "dock", "name": "Program · earlier record, cut at -000", "ap_id": "[ap:DOCK]"}]})

    async def read_current(wf, handle):
        assert handle == "root"
        reads.append(handle)
        current_rows, current_state = rows, state
        if len(reads) == 2:
            if change == "keep":
                current_state = {**state, "keep_writable": {"written": 2, "nodes": ["[ap:TWO]"]}}
            elif change == "scope":
                current_state = {**state, "active_scopes": "[ap:TWO]"}
            elif change == "structured_scope":  # Conversation view's shape; its note's [ap:ONE] is prose
                current_state = {**state, "active_scopes": [{"primary": "[ap:TWO]", "label": "U2 open",
                                                              "note": "Accepted frontier [ap:ONE] rev 1"}]}
            elif change in ("in_flight", "resolved"):
                current_state = {**state, "in_flight": [{"socket": "[ap:TWO]", "status": "partial" if change == "in_flight" else "resolved (accepted)"}]}
            elif change == "already_moved":
                current_rows = [rows[0]]
        return root, parent, current_rows, {}, current_state

    out = io.StringIO()
    with patch.object(A, "read_program", read_current), contextlib.redirect_stdout(out):
        asyncio.run(A.apply_cut(WF(), root, parent, original))
    assert reads == ["root", "root"]
    moved = [p["node_handle"] for _, v, p in calls if v == "move"]
    assert moved == (["one", "two"] if change == "resolved" else ["one"])
    assert ("KEPT NOW" in out.getvalue()) == (change != "resolved")
    assert not any(v in ("edit", "export", "delete", "cache.refresh") for _, v, _ in calls)


class LazyDestinationWorkflowy:
    """Only fixture destinations and confirmed moves; no daemon connection."""

    def __init__(self, events):
        self.events, self.moved, self.lane = events, [], False

    async def call(self, family, verb, params):
        self.events.append((verb, params))
        if verb == "dock.peek":
            rows = ([{"uuid": identifier} for identifier in self.moved]
                    + ([{"uuid": "earlier"}] if self.lane else [])) if params.get("recursive") else []
            return json.dumps({"success": True, "rows": rows})
        if verb == "dock.create":
            return json.dumps({"success": True, "detail": {"uuid": "dock"}})
        if verb == "point.assign_id":
            return json.dumps({"success": True, "ap_id": "[ap:DOCK]"})
        if verb == "etch":
            self.lane = True
            return json.dumps({"success": True, "detail": {"root_node_ids": ["earlier"]}})
        if verb == "move":
            self.moved.append(params["node_handle"])
            return json.dumps({"success": True})
        raise AssertionError((family, verb, params))


def planned_entry(identifier, level="program"):
    return {"row": {"uuid": identifier, "name": identifier}, "nodes": 1, "bytes": 10, "level": level}


def proof(eligible):
    return {"eligible": eligible, "reasons": [] if eligible else ["active_scope_ancestor_not_proven_connective"],
            "read_seconds": 0, "artifact_bytes": 0}


def test_an_empty_plan_prepares_no_destination_or_export(capsys):
    async def no_calls(*args, **kwargs):
        raise AssertionError("An empty plan must not read or write Workflowy")

    with patch.object(A, "jcall", no_calls), patch.object(A, "archive_target", side_effect=AssertionError("No target")):
        assert asyncio.run(A.apply_cut(None, {}, {}, {"program": [], "working": []})) is None
    assert A.ledger_read() == []
    assert not A.ledger_path().exists()
    assert "Next calls" not in capsys.readouterr().out


@pytest.mark.parametrize("lanes", [("program",), ("working",), ("program", "working")])
def test_all_rechecks_kept_create_no_dock_lane_id_ledger_or_export(lanes, capsys):
    events = []
    root = {"uuid": "root", "_snapshot_records": []}
    plan = {"program": [], "working": []}
    for lane in lanes:
        plan[lane].append(planned_entry(lane))

    async def kept(wf, root, entry, **kwargs):
        events.append(("recheck", entry["row"]["uuid"]))
        return proof(False)

    wf = LazyDestinationWorkflowy(events)
    with patch.object(A, "read_move_evidence", kept), patch.object(A, "archive_target", side_effect=AssertionError("No target")):
        assert asyncio.run(A.apply_cut(wf, root, {"id": "parent"}, plan)) is None
    assert events == [("recheck", lane) for lane in lanes]
    assert not A.ledger_path().exists()
    assert asyncio.run(D.export_pending(wf, True)) == ([], {})
    output = capsys.readouterr().out
    assert "KEPT NOW" in output
    assert "Created earlier-record Dock" not in output
    assert "Cut complete" not in output
    assert "Next calls" not in output


@pytest.mark.parametrize("program_allowed,working_allowed", [(True, False), (False, True), (True, True)])
def test_destinations_follow_the_first_allowed_move_in_each_lane(program_allowed, working_allowed):
    events = []
    root = {"uuid": "root", "name": "Program", "_snapshot_records": []}
    plan = {"number": 1, "closed": "wave", "program": [planned_entry("p")],
            "working": [planned_entry("w1", "Working notes"), planned_entry("w2", "Working notes")]}

    async def checked(wf, root, entry, **kwargs):
        identifier = entry["row"]["uuid"]
        events.append(("recheck", identifier))
        return proof(program_allowed if identifier == "p" else working_allowed)

    wf = LazyDestinationWorkflowy(events)
    with patch.object(A, "read_move_evidence", checked):
        receipt = asyncio.run(A.apply_cut(wf, root, {"id": "parent", "name": "Session"}, plan, print_next=False))
    verbs = [verb for verb, _ in events]
    assert verbs.count("dock.create") == verbs.count("point.assign_id") == 1
    assert verbs.count("etch") == int(working_allowed)
    first_allowed = "p" if program_allowed else "w1"
    assert events.index(("recheck", first_allowed)) < verbs.index("dock.create") < verbs.index("move")
    if working_allowed:
        assert events.index(("recheck", "w1")) < verbs.index("etch")
    moves = [(params["node_handle"], params["parent_handle"]) for verb, params in events if verb == "move"]
    assert moves == ([("p", "dock")] if program_allowed else []) + (
        [("w1", "earlier"), ("w2", "earlier")] if working_allowed else [])
    assert receipt["moved"] == len(moves)
    assert receipt["dock_nodes"] == 1 + len(moves) + int(working_allowed)
    recorded, = A.ledger_read()
    assert {key: value for key, value in recorded.items() if key != "at"} == receipt
    assert len(D.pending_cuts(A.ledger_read())) == 1


def test_confirmed_moves_still_record_a_stopped_cut_on_a_later_recheck_error():
    events = []
    root = {"uuid": "root", "name": "Program", "_snapshot_records": []}
    plan = {"number": 1, "closed": "wave", "program": [planned_entry("p1"), planned_entry("p2")], "working": []}

    async def checked(wf, root, entry, **kwargs):
        if entry["row"]["uuid"] == "p2":
            raise RuntimeError("Fixture recheck interrupted")
        return proof(True)

    with patch.object(A, "read_move_evidence", checked), pytest.raises(RuntimeError, match="Fixture recheck interrupted"):
        asyncio.run(A.apply_cut(LazyDestinationWorkflowy(events), root, {"id": "parent", "name": "Session"}, plan))
    receipt, = A.ledger_read()
    assert receipt["stopped"] is True
    assert receipt["moved"] == receipt["nodes"] == 1
    assert receipt["bytes"] == 10


def test_daily_all_kept_rechecks_are_held_without_a_pending_export():
    root = {"uuid": "root", "name": "Sample Swarm", "_snapshot_records": []}
    row = {"uuid": "done", "name": "Finished socket", "parent_id": "root", "note": "## Result\ndone", "modified_at": 1}
    state = {"active_scopes": [], "keep_writable": {"written": 1, "nodes": []}}
    args = type("Args", (), {"min_mib": 0, "apply": True})()
    events = []
    wf = LazyDestinationWorkflowy(events)

    async def read_program(wf, program):
        return root, {"id": "parent"}, [row], {}, state

    async def kept(*args, **kwargs):
        return proof(False)

    with patch.object(A, "read_program", read_program), patch.object(A, "read_move_evidence", kept):
        result = asyncio.run(D.one_program(wf, "[ap:ROOT]", args))
    assert result["outcome"] == "held"
    assert result["moved"] == result["moved_bytes"] == 0
    assert result["planned"] == 1
    assert "all planned subtrees were kept by current evidence" in D.line_for(result)
    assert "dock" not in result
    assert not A.ledger_path().exists()
    assert asyncio.run(D.export_pending(wf, True)) == ([], {})
    assert [verb for verb, _ in events] == ["ancestors"]  # only the held program's size read: no write, no export


def test_daily_empty_plan_never_calls_apply_even_with_zero_minimum():
    args = type("Args", (), {"min_mib": 0, "apply": True})()

    async def read_program(wf, program):
        return {"uuid": "root", "name": "Program"}, {"id": "parent"}, [], {}, {
            "active_scopes": [], "keep_writable": {"written": 1, "nodes": []}}

    with patch.object(A, "read_program", read_program), patch.object(A, "apply_cut", side_effect=AssertionError("No cut")):
        result = asyncio.run(D.one_program(None, "[ap:ROOT]", args))
    assert result["outcome"] == "nothing_to_cut"
