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
    """Unit 3 U3-P12 (CQ-1 Option A): Room.warm_bases refuses absent table, then serves exact PK and ordered reads."""
    from engine.warm.schema import ensure as ensure_warm

    store = Store.memory()
    try:
        ensure_state(store)
        room = Room.over(store)

        # Absent warm_bases table must refuse unknown_coverage naming warm_bases (zero _has_table fallback).
        absent = room.warm_bases()
        assert absent["ok"] is False
        assert absent["code"] == "unknown_coverage"
        assert "warm_bases" in (absent["message"] or "")

        assert ensure_warm(store) == 1

        empty = room.warm_bases()
        assert empty["ok"] is True
        assert empty["items"] == []

        with store.write("warm") as tx:
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-b", 28800.0, 30000.0, "cc-caller-1"),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, NULL, NULL, NULL, ?, ?)",
                ("cc-a", 1200.0, "cc-caller-2"),
            )

        all_res = room.warm_bases()
        assert all_res["ok"] is True
        assert [row["session"] for row in all_res["items"]] == ["cc-a", "cc-b"]
        assert all_res["items"][0] == {
            "session": "cc-a",
            "max_age": None,
            "until": None,
            "set_by": None,
            "released_at": 1200.0,
            "released_by": "cc-caller-2",
        }
        assert all_res["items"][1] == {
            "session": "cc-b",
            "max_age": 28800.0,
            "until": 30000.0,
            "set_by": "cc-caller-1",
            "released_at": None,
            "released_by": None,
        }

        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            one_res = room.warm_bases(session="cc-b")
            missing_res = room.warm_bases(session="cc-missing")
        finally:
            store.db.set_trace_callback(None)

        assert one_res["ok"] is True
        assert len(one_res["items"]) == 1
        assert one_res["items"][0]["session"] == "cc-b"
        assert missing_res["ok"] is True
        assert missing_res["items"] == []

        # Filtered lookup uses the primary key index (no table scan).
        pk_selects = [
            s for s in traced
            if s.lstrip().upper().startswith("SELECT")
            and "warm_bases" in s
            and "WHERE session =" in s
        ]
        assert len(pk_selects) == 2
        for sql in pk_selects:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            assert any("SEARCH warm_bases USING INDEX" in p for p in plans), plans
            assert not any("SCAN warm_bases" in p for p in plans), plans

        # Blank session refuses invalid_argument loudly.
        bad_res = room.warm_bases(session="   ")
        assert bad_res["ok"] is False
        assert bad_res["code"] == "invalid_argument"
    finally:
        store.close()
