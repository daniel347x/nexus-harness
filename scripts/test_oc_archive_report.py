"""Partition accounting and entrypoints through inert transports/snapshots."""
import asyncio
import contextlib
import io
import json
from unittest.mock import patch

import oc_archive_cut as A
from test_oc_archive_frozen import ROOT, ROOT_ID, node, ripe_facts, uid


def test_nonoverlap_byte_partition_reason_totals_every_node_and_byte():
    rows = [node(1, "⚡ done #frozen"), node(2, "📁 waiting #frozen"),
            node(3, "plain record"), node(4, "📁 open wave")]
    facts = ripe_facts([uid(1), uid(2)], verified={uid(1): "equal", uid(2): "changed"})
    output = A.plan_cut(ROOT, rows, facts)
    summaries = output["summary"]
    assert summaries["eligible"]["nodes"] + summaries["kept"]["nodes"] == 5
    expected_bytes = sum(A.inventory_row(r)["self_bytes"] for r in [ROOT, *rows])
    assert summaries["eligible"]["bytes"] + summaries["kept"]["bytes"] == expected_bytes
    for summary in summaries.values():
        assert sum(b["bytes"] for b in summary["by_reason"].values()) == summary["bytes"]
        assert sum(b["nodes"] for b in summary["by_reason"].values()) == summary["nodes"]
    # Only frozen roots are candidates, and every kept byte is the moving roots, the waiting ones, or nothing.
    assert output["candidates"] == [uid(1), uid(2)]
    assert {e["row"]["id"] for e in output["stays"]} == {uid(2)}
    assert summaries["eligible"]["by_reason"]["window"]["nodes"] == 1
    assert summaries["kept"]["by_reason"]["frozen, waiting"]["nodes"] == 1
    assert summaries["kept"]["by_reason"]["not frozen"]["nodes"] == 3  # the root and the two unfrozen records
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        A.print_plan(output)
    text = out.getvalue()
    assert "MB)" in text and "window:" in text and "frozen, waiting:" in text


def test_offline_snapshot_entrypoint_does_not_construct_live_client(tmp_path):
    rows = [dict(ROOT, priority=0),
            {"id": uid(1), "parent_id": ROOT_ID, "name": "⚡ done #frozen", "note": "", "priority": 1},
            {"id": uid(2), "parent_id": ROOT_ID, "name": "📁 open", "note": "", "priority": 2}]
    snapshot = {"snapshot_timestamp": "2026-11-03T08:41:24Z", "nodes_export": {"nodes": rows}}
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    with patch.object(A, "Workflowy", side_effect=AssertionError("no live connection")), contextlib.redirect_stdout(io.StringIO()) as out:
        assert A.main(["[ap:PROGRM]", "--snapshot", str(path), "--plan-out", str(tmp_path/"plan.json")]) == 0
    assert "OFFLINE DRY RUN" in out.getvalue()
    plan = json.loads((tmp_path/"plan.json").read_text())
    # A snapshot holds no register, journal or live session, so even a marked page stays (A-3).
    assert plan["summary"]["eligible"]["nodes"] == 0
    assert plan["candidates"] == [uid(1)]
    assert any("offline snapshot" in hold for hold in plan["holds"])
    assert [e["row"]["id"] for e in plan["stays"]] == [uid(1)]


def test_tab_free_live_inventory_and_malformed_state_report_without_refusal():
    class WF:
        async def read_note(self, handle):
            raise AssertionError("notes are already in the complete scry")

        async def call(self, family, verb, params):
            if verb == "ancestors":
                assert params["markers"] is False
                return json.dumps({"success": True, "rows": [{"id": "parent"}, {"id": "root", "name": "Program"}]})
            assert (family,verb) == ("node","scry")
            assert params == {"root_handle":"root","size_limit":0,"allow_anchor_dock":True}
            child = {"id":"dock","parent_id":"root","name":"Workbench #mealplan-docks--local","note":"", "children":[],"children_status":"complete"}
            return json.dumps({"success":True,"root":{"id":"root","name":"Program","note":"conductor_state:\n  broken: [","parent_id":"parent"},
                               "children":[child],"node_count":2,"export_root_children_status":"complete"})
    root, parent, rows, interface = asyncio.run(A.read_program(WF(), "root",read_route="inband"))
    assert rows[1]["is_dock"] and rows[1]["note"] == ""
    # The malformed state note is never decoded: no reader claims it, so the plan neither refuses nor moves.
    output = A.plan_cut(root, rows, ripe_facts([]), interface=interface)
    assert output["program"] == [] and output["holds"] == []
    assert root["completed"] is None and root["modified_at"] is None
