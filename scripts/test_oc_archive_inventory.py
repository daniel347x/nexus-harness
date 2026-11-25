"""Offline row contract and cycle cases; no scratch fixture dependency."""
import oc_archive_inventory as I


def record(identifier, name, parent=None, **kw):
    return {"id": identifier, "parent_id": parent, "name": name, "note": "",
            "priority": 0, "createdAt": 1, "modifiedAt": 2, "completed": False, **kw}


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


def test_snapshot_order_completed_and_cycles_with_no_out_of_program_rows():
    state = "```yaml\nconductor_state:\n  pruned_934: '[ap:HISTORY] pruned state'\n```"
    history = "```yaml\nconductor_state:\n  keep_writable_077: {written: '2026-10-28T09:20Z', nodes: []}\n```"
    records = [record("root", "[ap:ROOT] Program"), record("b", "b", "root", priority=2, completed=True),
               record("s", "ConductorState", "root", priority=1, note=state),
               record("h", "[ap:HISTORY] not a title role test", "elsewhere", note=history),
               record("c1", "cycle1", "c2"), record("c2", "cycle2", "c1")]
    snapshot = {"snapshot_timestamp": "2026-11-03T08:41:24Z", "nodes_export": {"nodes": records}}
    output = I.inventory_from_snapshot(snapshot, "[ap:ROOT]", ["#wfy-ns"])
    # The snapshot adapter is the program's own subtree: a record outside it is never a row, whatever its note.
    assert [r["id"] for r in output["rows"]] == ["root", "s", "b"]
    assert all(r["in_program"] for r in output["rows"])
    assert output["rows"][2]["completed"]
    assert output["warnings"] == ["parent_pointer_cycle: c1 -> c2"]
    assert list(I.subtree_ids("c1", {"c1": ["c2"], "c2": ["c1"]})) == ["c1", "c2"]
    assert records[1]["priority"] == 2  # pure: no edits or list reordering

