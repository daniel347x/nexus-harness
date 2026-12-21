"""Supplementary real-consumer bounds for allocator work found behind the named selectors."""
import pytest

from engine.room import Room
from engine.store import ReadSnapshot, Store
import oc_allocator_queue
import oc_room
from test_room_allocator_selection_bounds import allocator_world, TARGET_KEY, TARGET_HOLD, QUEUE_NOISE


@pytest.mark.parametrize("consumer", ["hold_blockers", "spike_family", "directive_seats"])
def test_allocator_auxiliary_rows_follow_the_selected_parent_population(allocator_world, monkeypatch, consumer):
    with Store.open(allocator_world) as store:
        with store.write("alloc") as tx:
            if consumer == "hold_blockers":
                for number in range(QUEUE_NOISE):
                    tx.execute("INSERT INTO alloc_hold_blockers VALUES (?, '[ap:OTHER1]')",
                               (f"hold-noise-{number:05d}",))
                tx.execute("INSERT INTO alloc_hold_blockers VALUES (?, '[ap:BLOCK1]')", (TARGET_HOLD,))
            elif consumer == "spike_family":
                for number in range(5201):
                    sid = f"spike-{number:05}"
                    tx.execute("INSERT INTO alloc_spikes(spike_id, label, starts_at, release_by, pace, "
                               "state, note, version, updated_at, updated_by) VALUES (?, 'Fixture spike', 1, 2, 0.5, "
                               "'pending', '', 1, 1, 'fixture')", (sid,))
                    if number != 5200:
                        tx.execute("INSERT INTO alloc_spike_families VALUES (?, ?)",
                                   (sid, "openai" if number >= 5000 else "other"))
                    tx.execute("INSERT INTO alloc_spike_programs VALUES (?, '[ap:PROG01]')", (sid,))
    reads, plans, hydrated = [], [], []
    original_read = ReadSnapshot.read

    def read(snapshot, statement, args=()):
        rows = original_read(snapshot, statement, args)
        if any("FROM " + table in statement for table in (
            "alloc_hold_blockers", "alloc_spikes", "alloc_spike_programs",
            "alloc_spike_families", "alloc_directive_seats",
        )):
            reads.append((statement, [dict(row) for row in rows]))
            plans.extend(row["detail"] for row in original_read(snapshot, "EXPLAIN QUERY PLAN " + statement, args))
        return rows

    monkeypatch.setattr(ReadSnapshot, "read", read)
    room = Room.open(allocator_world)
    original_project = room._alloc_json

    def project(row):
        if "spike_id" in row.keys():
            hydrated.append(row["spike_id"])
        return original_project(row)

    monkeypatch.setattr(room, "_alloc_json", project)
    try:
        if consumer == "hold_blockers":
            _, hold = oc_allocator_queue._entry_and_hold(room, TARGET_KEY)
            assert hold["blockers"] == ["[ap:BLOCK1]"]
            blockers = [row for sql, rows in reads if "FROM alloc_hold_blockers" in sql for row in rows]
            assert [row["hold_id"] for row in blockers] == [TARGET_HOLD]
        elif consumer == "spike_family":
            answer = oc_room._allocator_sub(room, {"program": "list", "sub": "openai"}, "spikes")
            assert answer["ok"], answer
            wanted = {f"spike-{n:05}" for n in range(5000, 5201)}
            assert {row["spike_id"] for row in answer["items"]} == wanted
            assert set(hydrated) == wanted and len(hydrated) == 201
            assert all(row["spike_id"] in wanted for sql, rows in reads
                       if "FROM alloc_spike_" in sql for row in rows)
        else:
            answer = oc_room._allocator_sub(room, {"program": "list", "limit": 3}, "directive")
            assert answer["ok"] and len(answer["items"]) == 3
            wanted = {row["directive_id"] for row in answer["items"]}
            seats = [row for sql, rows in reads if "FROM alloc_directive_seats" in sql for row in rows]
            assert seats and {row["directive_id"] for row in seats} <= wanted
        assert plans
        assert any("USING INDEX" in plan or "USING COVERING INDEX" in plan for plan in plans)
    finally:
        room.store.close()
