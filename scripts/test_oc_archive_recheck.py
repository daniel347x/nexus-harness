"""Before-move rechecks use injected clients and reads only; never live --apply."""
import asyncio
import contextlib
import io
import json
from unittest.mock import patch

import pytest
import oc_archive_cut as A
import oc_archive_daily as D
from test_oc_archive_frozen import NOW


import oc_freeze as F
from oc_archive_inventory import inventory_row
from test_oc_archive_frozen import FROZEN_AT, DAYS, FreezeDaemon, ROOT, ROOT_ID, node, ripe_facts, uid


class Recheck(FreezeDaemon):
    """The facts asked again before each move: node.ancestors, freeze.status, activity, freeze.verify; then the move."""

    def __init__(self, parents, **kw):
        super().__init__(**kw)
        self.parents = parents

    async def call(self, family, verb, params=None):
        if verb == "ancestors":
            self.calls.append((family, verb, params))
            handle = params["node_handle"]
            return json.dumps({"success": True, "rows": [{"id": "vault", "name": "Workflowy"},
                                                         {"id": ROOT_ID, "name": ROOT["name"], "parent_id": "vault"},
                                                         {"id": handle, "name": "⚡ done #frozen",
                                                          "parent_id": self.parents.get(handle, ROOT_ID)}]})
        if verb in ("dock.peek", "move", "dock.create", "point.assign_id"):
            self.calls.append((family, verb, params))
            return json.dumps({"success": True, "rows": [], "detail": {"uuid": "dock"}, "ap_id": "[ap:DOCK]"})
        return await super().call(family, verb, params)


@pytest.mark.parametrize("change", ["unchanged", "contested", "thawed", "refrozen", "verify_changed", "pinned",
                                    "live_socket", "moved", "no_verbs"])
def test_each_move_asks_again_for_the_facts_of_6_2(change):
    """§6.3: before each move the cut asks again for §6.2's facts and re-runs no rule; the first root moves, the
    second meets the change."""
    rows = [inventory_row(r) for r in (ROOT, node(1, "⚡ one #frozen"), node(2, "⚡ two #frozen"))]
    root = {**inventory_row(ROOT), "_rows": rows}
    plan = A.plan_cut(ROOT, rows, ripe_facts([uid(1), uid(2)]), now=NOW)
    assert [e["row"]["id"] for e in plan["program"]] == [uid(1), uid(2)]
    entry = {"status": "frozen", "registered": True, "marked": True, "contested": False, "frozen_at": FROZEN_AT}
    roots = [{"root": uid(1), **entry}, {"root": uid(2), **entry}]
    lines = [{"t": f"{d}T15:00:00Z", "verb": "node.edit", "kind": "edit", "outcome": "accepted", "target": uid(9),
              "ancestors": ["vault", ROOT_ID, uid(9)], "tags": []} for d in DAYS]
    wf = Recheck({uid(2): "elsewhere"} if change == "moved" else {}, roots=roots, lines=lines, known=change != "no_verbs")
    if change == "contested":
        roots[1].update(contested=True, contest={"event": "refused", "at": "t", "verb": "node.edit"})
    if change == "thawed":
        roots[1].update(status="thawed", registered=False)
    if change == "refrozen":
        roots[1].update(frozen_at="2026-11-25T08:00:00Z")
    if change == "verify_changed":
        wf.answers[uid(2)] = "changed"
    if change == "pinned":
        wf.pins = [uid(2)]
    live = {"readable": True, "notes": [], "sessions": [
        {"id": "cc-live", "socket": uid(2)[:8], "live": change == "live_socket", "why": "input unanswered"}]}
    out = io.StringIO()
    with patch.object(F, "live_sessions", return_value=live), patch.object(A.time, "time", return_value=NOW), \
            contextlib.redirect_stdout(out):
        asyncio.run(A.apply_cut(wf, root, {"id": "parent", "name": "Session"}, plan))
    moved = [p["node_handle"] for _, v, p in wf.calls if v == "move"]
    assert moved == ([] if change == "no_verbs" else [uid(1)] if change != "unchanged" else [uid(1), uid(2)])
    if change != "unchanged":
        expected = {"contested": "contested (refused t, node.edit)", "thawed": "marked, but the register holds it thawed",
                    "refrozen": "window 0/2 work days", "verify_changed": "verify: changed",
                    "pinned": f"pinned: {uid(2)[:8]}", "live_socket": "live session cc-live (input unanswered)",
                    "moved": "moved since the plan", "no_verbs": "the daemon has no node.freeze.status yet"}[change]
        assert f"KEPT NOW (program): {uid(2)[:8]}" in out.getvalue() or "KEPT NOW (program)" in out.getvalue()
        assert expected in out.getvalue()
    assert not any(v in ("edit", "export", "delete", "cache.refresh", "freeze", "unfreeze") for _, v, _ in wf.calls)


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
    return {"eligible": eligible, "reasons": [] if eligible else ["verify: changed"], "read_seconds": 0}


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

    async def kept(wf, root, entry, plan):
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
    plan = {"number": 1, "program": [planned_entry("p")],
            "working": [planned_entry("w1", "Working notes"), planned_entry("w2", "Working notes")]}

    async def checked(wf, root, entry, plan):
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
    plan = {"number": 1, "program": [planned_entry("p1"), planned_entry("p2")], "working": []}

    async def checked(wf, root, entry, plan):
        if entry["row"]["uuid"] == "p2":
            raise RuntimeError("Fixture recheck interrupted")
        return proof(True)

    with patch.object(A, "read_move_evidence", checked), pytest.raises(RuntimeError, match="Fixture recheck interrupted"):
        asyncio.run(A.apply_cut(LazyDestinationWorkflowy(events), root, {"id": "parent", "name": "Session"}, plan))
    receipt, = A.ledger_read()
    assert receipt["stopped"] is True
    assert receipt["moved"] == receipt["nodes"] == 1
    assert receipt["bytes"] == 10


class _RecheckRoom:
    """In-memory Room for one_program: full unpaused program and no bound Conductor for owner_probe."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def policy(self, handle, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"program": handle, "kind": "full", "policy": {}, "policy_coverage": "ok",
                         "policy_last_error": None}}

    def program(self, handle, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"program": handle, "kind": "full", "pause": {}}}

    def holder(self, target, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None,
                "data": {"status": "no_row", "session": None}}

    def session(self, sid, **kwargs):
        return {"ok": True, "coverage": {"store": "ok"}, "error": None, "data": {}}


SWEPT = {"apply": False, "matches": [], "would_freeze": [], "applied": [], "problems": [], "live": {"sessions": [], "notes": []},
         "work": None, "title": "P", "program": "[ap:ROOT]", "settings": {}}


def test_daily_all_kept_rechecks_are_held_without_a_pending_export():
    root = {"uuid": "root", "name": "Sample Swarm", "_snapshot_records": []}
    row = {"uuid": "done", "name": "Finished socket #frozen", "parent_id": "root", "note": "## Result\ndone", "modified_at": 1}
    args = type("Args", (), {"min_mib": 0, "apply": True})()
    events = []
    wf = LazyDestinationWorkflowy(events)

    async def read_program(wf, program):
        return root, {"id": "parent"}, [row], {}

    async def read_facts(wf, program, root, rows, interface):
        return ripe_facts(["done"])

    async def kept(*args, **kwargs):
        return proof(False)

    async def sweep(*args, **kwargs):
        return SWEPT

    with patch.object(A, "read_program", read_program), patch.object(A, "read_facts", read_facts), \
            patch.object(A, "read_move_evidence", kept), patch.object(D.oc_freeze_sweep, "sweep", sweep), \
            patch.object(D.oc_meta, "open_room", lambda *a, **kw: _RecheckRoom()), \
            patch.object(A.time, "time", return_value=NOW):
        result = asyncio.run(D.one_program(wf, "[ap:ROOT]", args))
    assert result["outcome"] == "held"
    assert result["moved"] == result["moved_bytes"] == 0
    assert result["planned"] == 1
    assert "all planned frozen roots were kept by their recheck" in D.line_for(result)
    assert "dock" not in result
    assert not A.ledger_path().exists()
    assert asyncio.run(D.export_pending(wf, True)) == ([], {})
    assert [verb for verb, _ in events] == ["ancestors"]  # only the held program's size read: no write, no export


def test_daily_empty_plan_never_calls_apply_even_with_zero_minimum():
    args = type("Args", (), {"min_mib": 0, "apply": True})()

    async def read_program(wf, program):
        return {"uuid": "root", "name": "Program"}, {"id": "parent"}, [], {}

    async def read_facts(wf, program, root, rows, interface):
        return ripe_facts([])

    async def sweep(*args, **kwargs):
        return SWEPT

    with patch.object(A, "read_program", read_program), patch.object(A, "read_facts", read_facts), \
            patch.object(D.oc_freeze_sweep, "sweep", sweep), patch.object(D.oc_meta, "open_room", lambda *a, **kw: _RecheckRoom()), \
            patch.object(A, "apply_cut", side_effect=AssertionError("No cut")):
        result = asyncio.run(D.one_program(None, "[ap:ROOT]", args))
    assert result["outcome"] == "nothing_to_cut"
