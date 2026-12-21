"""Unit 2/3 tests for Room.seat_holders and F7 Room.warm_bases (incl. active_after indexed seek)."""
from __future__ import annotations

import math
from typing import Any

from engine.room import Room
from engine.purge.schema import ensure as ensure_purge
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
        ensure_purge(store)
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
                "seat", "holder", "seat_number", "engine", "program", "live_state", "ended_by_act", "purge_state", "seat_input",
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
    """F7 [ap:1GR8BN] rev 38d: Room.warm_bases refuses absent table/index, serves PK, active_after, and all-rows modes."""
    from engine.warm.schema import WARM_SCHEMA, ensure as ensure_warm

    store = Store.memory()
    try:
        ensure_state(store)
        room = Room.over(store)

        # Absent warm_bases table must refuse unknown_coverage naming warm_bases (zero _has_table fallback).
        absent = room.warm_bases()
        assert absent["ok"] is False
        assert absent["code"] == "unknown_coverage"
        assert "warm_bases" in (absent["message"] or "")

        absent_active = room.warm_bases(active_after=100.0)
        assert absent_active["ok"] is False
        assert absent_active["code"] == "unknown_coverage"

        # v1-only table (step 1 without step 2 partial index): active_after MUST refuse unknown_coverage (no fallback scan).
        assert store.schema("warm", WARM_SCHEMA[:1]) == 1
        with store.write("warm") as tx:
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-v1", 28800.0, 30000.0, "cc-caller-0"),
            )
        no_idx = room.warm_bases(active_after=100.0)
        assert no_idx["ok"] is False
        assert no_idx["code"] == "unknown_coverage"
        assert "idx_warm_bases_active_until" in (no_idx["message"] or "")
        # Unfiltered and PK reads still work on v1.
        assert [r["session"] for r in room.warm_bases()["items"]] == ["cc-v1"]
        assert [r["session"] for r in room.warm_bases(session="cc-v1")["items"]] == ["cc-v1"]

        # Upgrade to v2 (adds idx_warm_bases_active_until) and clear seed row for deterministic assertions.
        assert ensure_warm(store) == 2
        with store.write("warm") as tx:
            tx.execute("DELETE FROM warm_bases")

        empty = room.warm_bases()
        assert empty["ok"] is True
        assert empty["items"] == []
        assert empty["has_more"] is False
        assert empty["next_cursor"] is None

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
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-expired", 28800.0, 10000.0, "cc-caller-1"),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-boundary", 28800.0, 20000.0, "cc-caller-1"),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                ("cc-released-active", 28800.0, 40000.0, "cc-caller-1", 15000.0, "cc-caller-2"),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-soon-b", 28800.0, 25000.0, "cc-caller-1"),
            )
            tx.execute(
                "INSERT INTO warm_bases (session, max_age, until, set_by, released_at, released_by) "
                "VALUES (?, ?, ?, ?, NULL, NULL)",
                ("cc-soon-a", 28800.0, 25000.0, "cc-caller-1"),
            )

        all_res = room.warm_bases()
        assert all_res["ok"] is True
        assert all_res["has_more"] is False
        assert all_res["next_cursor"] is None
        assert [row["session"] for row in all_res["items"]] == [
            "cc-a", "cc-b", "cc-boundary", "cc-expired",
            "cc-released-active", "cc-soon-a", "cc-soon-b",
        ]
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
            active_res = room.warm_bases(active_after=20000.0)
        finally:
            store.db.set_trace_callback(None)

        assert one_res["ok"] is True
        assert len(one_res["items"]) == 1
        assert one_res["items"][0]["session"] == "cc-b"
        assert missing_res["ok"] is True
        assert missing_res["items"] == []

        # active_after returns strictly unreleased rows with until > active_after ordered by (until ASC, session ASC).
        assert active_res["ok"] is True
        assert active_res["has_more"] is False
        assert active_res["next_cursor"] is None
        assert [row["session"] for row in active_res["items"]] == [
            "cc-soon-a", "cc-soon-b", "cc-b",
        ]

        # Filtered PK lookup uses the primary key index (no table scan).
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

        # active_after lookup uses idx_warm_bases_active_until with zero table scan.
        active_selects = [
            s for s in traced
            if s.lstrip().upper().startswith("SELECT")
            and "idx_warm_bases_active_until" in s
        ]
        assert len(active_selects) == 1
        active_plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + active_selects[0])]
        assert any("idx_warm_bases_active_until" in p for p in active_plans), active_plans
        assert not any("SCAN warm_bases" in p for p in active_plans), active_plans

        # Invalid arguments refuse invalid_argument loudly.
        bad_res = room.warm_bases(session="   ")
        assert bad_res["ok"] is False
        assert bad_res["code"] == "invalid_argument"

        both_res = room.warm_bases(session="cc-b", active_after=20000.0)
        assert both_res["ok"] is False
        assert both_res["code"] == "invalid_argument"

        for bad_after in (True, False, math.nan, math.inf, -math.inf, "20000"):
            res = room.warm_bases(active_after=bad_after)  # type: ignore[arg-type]
            assert res["ok"] is False, f"expected refusal for active_after={bad_after!r}"
            assert res["code"] == "invalid_argument"
    finally:
        store.close()
