"""Unit 2 checkpoint 2b tests for Room.session_chain (I-15)."""
from __future__ import annotations

from typing import Any

from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store


def _make_store() -> Store:
    store = Store.memory()
    ensure_state(store)
    return store


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "worker",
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


def test_first_rowed_id_decides():
    store = _make_store()
    try:
        _insert_session(
            store, "s-parent", role="conductor", program="[ap:CHN001]",
            parent=None, socket="[ap:SOC001]",
        )
        _insert_session(
            store, "s-mid", role="worker", program="[ap:CHN001]",
            parent="s-parent", socket="[ap:SOC002]",
        )
        room = Room.over(store)

        res = room.session_chain(["s-unrowed-leaf", "s-mid", "s-parent"])
        assert res["ok"] is True
        assert res["data"] == {
            "found": True,
            "id": "s-mid",
            "role": "worker",
            "program": "[ap:CHN001]",
            "parent": "s-parent",
            "socket": "[ap:SOC002]",
        }

        rev = room.session_chain(["s-parent", "s-mid"])
        assert rev["ok"] is True
        assert rev["data"]["id"] == "s-parent"
        assert rev["data"]["role"] == "conductor"

        # Works inside an open write transaction without nesting snapshots.
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO sessions(id, engine, role, program, parent, socket, holds_seat, covered_seq, close_on_done) "
                "VALUES ('s-uncommitted', 'opencode', 'helper', '[ap:CHN001]', 's-mid', '[ap:SOC003]', 0, 0, 0)"
            )
            in_tx = room.session_chain(["s-uncommitted", "s-mid"], tx=tx)
            assert in_tx["ok"] is True
            assert in_tx["data"] == {
                "found": True,
                "id": "s-uncommitted",
                "role": "helper",
                "program": "[ap:CHN001]",
                "parent": "s-mid",
                "socket": "[ap:SOC003]",
            }
    finally:
        store.close()


def test_no_row_is_no_row():
    store = _make_store()
    try:
        _insert_session(store, "s-other", role="worker")
        room = Room.over(store)

        res = room.session_chain(["absent-1", "absent-2", "absent-3"])
        assert res["ok"] is True
        assert res["data"] == {"found": False}

        for bad in ([], "bare-string", b"bytes", [""], ["   "], ["s-other", ""], [None]):
            err = room.session_chain(bad)  # type: ignore[arg-type]
            assert err["ok"] is False and err["code"] == "invalid_argument"
    finally:
        store.close()


def test_bounded_by_the_chain():
    store = _make_store()
    try:
        for idx in range(50):
            _insert_session(store, f"bg-{idx:03d}", role="worker")
        _insert_session(
            store, "s-hit", role="helper", program="[ap:CHN002]",
            parent="bg-000", socket="[ap:SOC099]",
        )
        room = Room.over(store)

        traced_hit: list[str] = []
        store.db.set_trace_callback(traced_hit.append)
        try:
            hit = room.session_chain(["miss-0", "s-hit", "miss-2", "miss-3", "miss-4"])
        finally:
            store.db.set_trace_callback(None)

        assert hit["ok"] is True and hit["data"]["found"] is True and hit["data"]["id"] == "s-hit"
        hit_selects = [
            s for s in traced_hit
            if s.lstrip().upper().startswith("SELECT") and "sessions" in s
        ]
        # Stopped at index 1 ("s-hit"): strictly 2 PK probes, never touching miss-2..miss-4.
        assert len(hit_selects) == 2, hit_selects

        traced_miss: list[str] = []
        store.db.set_trace_callback(traced_miss.append)
        try:
            miss = room.session_chain(["m-0", "m-1", "m-2", "m-3"])
        finally:
            store.db.set_trace_callback(None)

        assert miss["ok"] is True and miss["data"] == {"found": False}
        miss_selects = [
            s for s in traced_miss
            if s.lstrip().upper().startswith("SELECT") and "sessions" in s
        ]
        assert len(miss_selects) == 4, miss_selects

        # Every probe uses PK index on sessions(id) with zero table scans.
        for sql in hit_selects + miss_selects:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            assert any("sqlite_autoindex_sessions_1" in p for p in plans), plans
            assert not any("SCAN sessions" in p for p in plans), plans
    finally:
        store.close()
