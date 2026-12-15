"""Pure offline inventory row, scry, snapshot, handle, and display-only decode tests."""
import pytest

import oc_archive_inventory as I


def record(identifier, name, parent=None, **kw):
    return {
        "id": identifier,
        "parent_id": parent,
        "name": name,
        "note": "",
        "priority": 0,
        "createdAt": 1,
        "modifiedAt": 2,
        "completed": False,
        **kw,
    }


def test_deleted_prose_mining_and_title_lane_symbols_are_absent():
    for name in (
        "handle_tokens",
        "TARGET_FIELDS",
        "target_field",
        "WORKING",
        "CONDUCTOR_HISTORY",
        "is_conductor_history",
    ):
        assert not hasattr(I, name), f"{name} must be deleted from oc_archive_inventory"


def test_row_identity_bytes_notes_completion_and_dock_vocabulary():
    source = record("a", "[ap:ABC123] 🐦 Dock #wfy-ns--local", note="é", completedAt=9)
    row = I.inventory_row(source, 4, ["#wfy-ns"])
    assert row["id"] == row["uuid"] == "a"
    assert row["ap_id"] == "[ap:ABC123]" and row["title"] == "🐦 Dock"
    assert row["tags"] == ["#wfy-ns--local"] and row["is_dock"]
    assert row["order"] == 4 and row["completed"]
    assert row["self_bytes"] == len((source["name"] + source["note"]).encode())
    assert I.inventory_row(record("x", "x", note=None))["note"] is None
    for suffix, expected in (("", True), ("--fav", True), ("--local", True), ("--deprecated", False), ("--other", False)):
        assert I.inventory_row(record("x", "Dock #custom" + suffix), dock_tags=["#custom"])["is_dock"] == expected


def test_leading_ap_title_unix_time_and_handle_index():
    assert I.leading_ap("  🧭 [ap:T9Z3NQ] Title").group(1) == "T9Z3NQ"
    assert I.leading_ap("1️⃣ [ap:ABC123] Keycap").group(1) == "ABC123"
    assert I.leading_ap("Prose citing [ap:MID123]") is None
    assert I.title({"name": "[ap:MS1] Manager-Session-001 #wfy-ns--local"}) == "Manager-Session-001"
    assert I.unix_time(None) is None
    assert I.unix_time(42) == 42.0
    assert I.unix_time("2026-11-03T08:41:24Z") > 0

    rows = [
        record("11111111-aaaa-bbbb-cccc-000000000001", "[ap:PROG01] First"),
        record("22222222-aaaa-bbbb-cccc-000000000002", "[ap:PROG02] Second"),
    ]
    index = I.HandleIndex(rows)
    assert index.resolve("[ap:PROG01]")["id"] == "11111111-aaaa-bbbb-cccc-000000000001"
    assert index.resolve("22222222")["id"] == "22222222-aaaa-bbbb-cccc-000000000002"
    warnings = []
    assert index.resolve("[ap:MISSING]", warnings=warnings, context="test") is None
    assert len(warnings) == 1 and "not found" in warnings[0]


def test_decode_record_display_only_without_target_field():
    note = (
        "Intro text\n"
        "```yaml\n"
        "conductor_state:\n"
        "  active_scopes:\n"
        "    - 00123456\n"
        "  keep_writable_001:\n"
        "    nodes:\n"
        "      - 01234567\n"
        "  in_flight:\n"
        "    - target: '[ap:SOCK01]'\n"
        "      status: running\n"
        "  step: 4\n"
        "```\n"
    )
    decoded = I.decode_record(note, "conductor_state")
    assert decoded["active_scopes"] == ["00123456"]
    assert decoded["keep_writable_001"]["nodes"] == ["01234567"]
    assert decoded["in_flight"] == [{"target": "[ap:SOCK01]", "status": "running"}]
    assert decoded["step"] == 4
    assert I.decode_record("no yaml here", "conductor_state") is None


def test_inventory_from_scry_complete_and_incomplete_refusal():
    reply = {
        "root": {"id": "r1", "name": "[ap:ROOT01] Root #wfy-ns", "note": None, "parent_id": None},
        "children": [
            {
                "id": "c1",
                "name": "Child 1",
                "note": "hello",
                "parent_id": "r1",
                "children_status": "complete",
                "children": [],
            }
        ],
        "export_root_children_status": "complete",
        "node_count": 2,
    }
    inv = I.inventory_from_scry(reply, dock_tags=["#wfy-ns"])
    assert inv["node_count"] == 2
    assert inv["root"]["id"] == "r1" and inv["root"]["note"] == "" and inv["root"]["is_dock"]
    assert inv["rows"][1]["id"] == "c1" and inv["rows"][1]["note"] == "hello"

    bad = {**reply, "node_count": 3}
    with pytest.raises(I.InventoryIncomplete):
        I.inventory_from_scry(bad, dock_tags=["#wfy-ns"])


def test_snapshot_order_completed_and_cycles_with_no_out_of_program_rows():
    state = "```yaml\nconductor_state:\n  pruned_934: '[ap:HISTORY] pruned state'\n```"
    history = "```yaml\nconductor_state:\n  keep_writable_077: {written: '2026-10-28T09:20Z', nodes: []}\n```"
    records = [
        record("root", "[ap:ROOT] Program"),
        record("b", "b", "root", priority=2, completed=True),
        record("s", "ConductorState", "root", priority=1, note=state),
        record("h", "[ap:HISTORY] not a title role test", "elsewhere", note=history),
        record("c1", "cycle1", "c2"),
        record("c2", "cycle2", "c1"),
    ]
    snapshot = {"snapshot_timestamp": "2026-11-03T08:41:24Z", "nodes_export": {"nodes": records}}
    output = I.inventory_from_snapshot(snapshot, "[ap:ROOT]", ["#wfy-ns"])
    # The snapshot adapter is the program's own subtree: a record outside it is never a row, whatever its note.
    assert [r["id"] for r in output["rows"]] == ["root", "s", "b"]
    assert all(r["in_program"] for r in output["rows"])
    assert output["rows"][2]["completed"]
    assert output["warnings"] == ["parent_pointer_cycle: c1 -> c2"]
    assert list(I.subtree_ids("c1", {"c1": ["c2"], "c2": ["c1"]})) == ["c1", "c2"]
    assert records[1]["priority"] == 2  # pure: no edits or list reordering
