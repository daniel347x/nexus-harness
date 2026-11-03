"""Partition accounting and entrypoints through inert transports/snapshots."""
import asyncio
import contextlib
import io
import json
from unittest.mock import patch

import oc_archive_cut as A
from test_oc_archive_scopes import ROOT, final, node, plan


def test_nonoverlap_byte_partition_reason_totals_every_kept_id_and_extent():
    rows = [node("wave"), node("done", parent="wave"), final("f", "done"),
            node("opened", parent="wave", note="## Result\ndone but kept"), node("child", parent="opened")]
    output = plan(rows, active_scopes=["[ap:WAVE]", "[ap:OPENED]"])
    summaries = output["summary"]
    assert summaries["eligible"]["nodes"] + summaries["kept"]["nodes"] == 6
    expected_bytes = sum(A.inventory_row(r)["self_bytes"] for r in [ROOT, *rows])
    assert summaries["eligible"]["bytes"] + summaries["kept"]["bytes"] == expected_bytes
    for summary in summaries.values():
        assert sum(b["bytes"] for b in summary["by_reason"].values()) == summary["bytes"]
        assert sum(b["nodes"] for b in summary["by_reason"].values()) == summary["nodes"]
    assert summaries["eligible"]["by_reason"]["accepted_final"]["nodes"] == 2
    assert summaries["kept"]["by_reason"]["active_scope_terminal"]["nodes"] == 2
    assert all(e["keeps"] and e["extent"] in ("subtree", "connective") for e in output["stays"])
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        A.print_plan(output)
    text = out.getvalue()
    assert "MB)" in text and "accepted_final:" in text and "active_scope_terminal:" in text
    assert "source opened" in text and "[ap:CHILD]" in text


def test_offline_snapshot_entrypoint_does_not_construct_live_client(tmp_path):
    state = "```yaml\nconductor_state:\n  version: 1084\n  active_scopes: []\n  keep_writable: {written: '2026-10-28T09:20Z', nodes: []}\n```"
    rows = [{**ROOT, "priority": 0}, {**node("s", name="[ap:STATE] ⚙️ ConductorState", note=state), "priority": 0},
            {**node("done"), "priority": 1}, {**final("f", "done"), "priority": 0}]
    snapshot = {"snapshot_timestamp": "2026-11-03T08:41:24Z", "nodes_export": {"nodes": rows}}
    path = tmp_path / "snapshot.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    with patch.object(A, "Workflowy", side_effect=AssertionError("no live connection")), contextlib.redirect_stdout(io.StringIO()) as out:
        assert A.main(["[ap:ROOT]", "--snapshot", str(path), "--plan-out", str(tmp_path/"plan.json")]) == 0
    assert "OFFLINE DRY RUN" in out.getvalue()
    assert json.loads((tmp_path/"plan.json").read_text())["summary"]["eligible"]["nodes"] == 2
    assert A.plan_from_snapshot(snapshot, "[ap:ROOT]", ["#wfy-ns"])["state_records"][0]["id"] == "s"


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
    root, parent, rows, interface, state = asyncio.run(A.read_program(WF(), "root",read_route="inband"))
    assert rows[1]["is_dock"] and rows[1]["note"] == ""
    output = A.plan_cut(root, rows, interface, state)
    assert output["program"] == []
    assert "conductor_state_missing_or_malformed" in output["warnings"]
    assert root["completed"] is None and root["modified_at"] is None
