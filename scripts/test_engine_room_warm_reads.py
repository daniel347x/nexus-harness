"""Unit 2 checkpoint 2b tests for Room.seat_holders and pending U3-P12 Room.warm_bases."""
from __future__ import annotations

from typing import Any

from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "conductor",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def test_seat_holders_carry_seat():
    store = Store.memory()
    try:
        ensure_state(store)
        _insert_session(
            store, "old-holder", seat="program:[ap:WRM001]", seat_number=1, holds_seat=0,
            program="[ap:WRM001]",
        )
        _insert_session(
            store, "lead-1", engine="claude", seat="program:[ap:WRM001]", seat_number=2,
            holds_seat=1, program="[ap:WRM001]", seat_input=10,
        )
        _insert_session(
            store, "lead-2", engine="antigravity", seat="program:[ap:WRM002]", seat_number=1,
            holds_seat=1, program="[ap:WRM002]", seat_input=20,
        )
        _insert_session(
            store, "mgr-prim", engine="claude", role="manager", seat="role:primary",
            seat_number=5, holds_seat=1, seat_input=30,
        )
        _insert_session(
            store, "inbox-1", engine="opencode", role="inbox", seat="role:inbox",
            seat_number=3, holds_seat=1,
        )
        _insert_session(store, "unseated-worker", role="worker", holds_seat=0)

        room = Room.over(store)

        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            all_res = room.seat_holders()
            prog_res = room.seat_holders(prefix="program:")
            role_res = room.seat_holders(prefix="role:")
        finally:
            store.db.set_trace_callback(None)

        assert all_res["ok"] is True
        assert [item["seat"] for item in all_res["items"]] == [
            "program:[ap:WRM001]",
            "program:[ap:WRM002]",
            "role:inbox",
            "role:primary",
        ]
        for item in all_res["items"]:
            assert set(item.keys()) == {
                "seat", "holder", "seat_number", "engine", "program", "close_requested_at", "seat_input",
            }
            assert item["seat"] and item["holder"]

        assert [item["holder"] for item in prog_res["items"]] == ["lead-1", "lead-2"]
        assert [item["holder"] for item in role_res["items"]] == ["inbox-1", "mgr-prim"]

        # Verify every seat_holders query used idx_sessions_seat_held with zero table scans.
        sess_selects = [
            s for s in traced
            if s.lstrip().upper().startswith("SELECT") and "sessions" in s
        ]
        assert len(sess_selects) == 3
        for sql in sess_selects:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            assert any("idx_sessions_seat_held" in p for p in plans), plans
            assert not any("SCAN sessions" in p for p in plans), plans
    finally:
        store.close()


def test_warm_bases():
    """Honestly pending Unit 3 U3-P12 (warm_bases schema and Room.warm_bases)."""
    store = Store.memory()
    try:
        ensure_state(store)
        room = Room.over(store)
        res = room.warm_bases()  # type: ignore[attr-defined]
        assert res["ok"] is True
    finally:
        store.close()
