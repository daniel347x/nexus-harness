"""CQ-U9-1 / packet-so-r20 item 2: state step 8 idx_messages_sender_id, Room.messages(sender=...), and L1 watermark.

Proves on private tmp_path stores (zero live stores, zero fake sys.modules):
- state step 7 -> step 8 migration and fresh step 8 install idx_messages_sender_id ON messages(sender, id)
  with no WHERE clause, no column change, and no data change
- EXPLAIN QUERY PLAN for Room.messages(sender=...) uses idx_messages_sender_id with zero SCAN and zero TEMP B-TREE
- keyset paging (cursor / after_id / limit / newest) works across multiple pages in strict id order,
  admits all states including historical ('passed', 'returned') and 'not known', and keeps sender as a filter
  when combined with another primary selector
- WO-3 forcing function: one l1_history.ingest() indexes committed Dan-door app:oc-manager-app sends addressed to
  (a) an OpenCode Manager, (b) a Claude Manager closed before ingest, (c) a worker/fork session:<sid>, and
  (d) a 'not known' row, even when a higher-id message from another sender commits in the same window;
  the next ingest reads only ids above the watermark and resolves session metadata solely via keyed Room.session()
"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from engine import store as engine_store
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store
from memory import l1_history, store as mem_store

NOW_S = 1797400000.0
NOW_MS = int(NOW_S * 1000)


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "manager",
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


def _insert_message(store: Store, **cols: Any) -> int:
    row: dict[str, Any] = {
        "key": f"k-{cols.get('to', 'x')}-{cols.get('created_at', 1.0)}",
        "kind": "steer",
        "sender": l1_history.APP_SENDER,
        "to": "role:primary",
        "body": "body",
        "wake": "now",
        "delivery": "queue",
        "created_at": NOW_S,
        "state": "passed",
        "claims": 1,
        **cols,
    }
    names = [f'"{k}"' if k == "to" else k for k in row.keys()]
    with store.write("state") as tx:
        cur = tx.execute(
            f"INSERT INTO messages ({', '.join(names)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )
        return int(cur.lastrowid)


def test_state_step7_to_step8_migration_and_fresh_step8(tmp_path: Path) -> None:
    """Both step 7 -> 8 migration and fresh step 8 install idx_messages_sender_id with no column or data change."""
    assert len(state_schema.STATE_SCHEMA) == 9
    assert engine_store.SCHEMA_CODE_VERSIONS["state"] == (9, "kept")

    # 1. Step 7 -> step 8 migration preserves existing rows and columns, and installs idx_messages_sender_id.
    mig_store = Store.open(tmp_path / "mig.sqlite3", create=True)
    try:
        mig_store.schema("state", state_schema.STATE_SCHEMA[:7], min_writer_version=7, min_reader_version=7)
        pre_idx = mig_store.read(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_sender_id'"
        )
        assert pre_idx == []
        cols_v7 = [r["name"] for r in mig_store.read("PRAGMA table_info(messages)")]
        assert len(cols_v7) == 36

        mid = _insert_message(
            mig_store,
            key="pre-step8",
            sender="app:oc-manager-app",
            to="role:primary",
            state="passed",
            created_at=NOW_S - 10.0,
        )

        ver = state_schema.ensure(mig_store)
        assert ver == 9
        assert state_schema.ensure(mig_store) == 9  # idempotent

        schema_row = mig_store.read(
            "SELECT name, version, min_writer_version, min_reader_version "
            "FROM engine_schema WHERE name = 'state'"
        )[0]
        assert (
            schema_row["name"],
            schema_row["version"],
            schema_row["min_writer_version"],
            schema_row["min_reader_version"],
        ) == ("state", 9, 9, 9)

        cols_v8 = [r["name"] for r in mig_store.read("PRAGMA table_info(messages)")]
        assert cols_v8 == cols_v7

        idx_sql = mig_store.read(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_sender_id'"
        )[0]["sql"]
        assert "ON messages(sender, id)" in idx_sql
        assert "WHERE" not in idx_sql.upper()

        kept = mig_store.read("SELECT id, key, sender, state FROM messages WHERE id = ?", (mid,))[0]
        assert (kept["key"], kept["sender"], kept["state"]) == ("pre-step8", "app:oc-manager-app", "passed")
    finally:
        mig_store.close()

    # 2. Fresh step 8 install produces the same index and version.
    fresh_store = Store.open(tmp_path / "fresh.sqlite3", create=True)
    try:
        assert state_schema.ensure(fresh_store) == 9
        idx_sql = fresh_store.read(
            "SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_messages_sender_id'"
        )[0]["sql"]
        assert "ON messages(sender, id)" in idx_sql
        assert "WHERE" not in idx_sql.upper()
    finally:
        fresh_store.close()


def test_room_messages_sender_path_explain_query_plan_no_scan(tmp_path: Path) -> None:
    """EXPLAIN QUERY PLAN for Room.messages(sender=...) uses idx_messages_sender_id with no scan or temp B-tree."""
    store = Store.open(tmp_path / "plan.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        for i in range(6):
            _insert_message(
                store,
                key=f"k-app-{i}",
                sender=l1_history.APP_SENDER if i % 2 == 0 else "cc-other",
                state="passed" if i % 2 == 0 else "waiting",
                created_at=NOW_S + i,
            )

        room = Room.over(store)
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            p1 = room.messages(sender=l1_history.APP_SENDER, limit=2)
            assert p1["ok"] is True and p1["has_more"] is True
            p2 = room.messages(sender=l1_history.APP_SENDER, cursor=p1["next_cursor"], limit=2)
            assert p2["ok"] is True
            p3 = room.messages(sender=l1_history.APP_SENDER, after_id=p1["items"][0]["id"], limit=2)
            assert p3["ok"] is True
            p4 = room.messages(sender=l1_history.APP_SENDER, state="passed", newest=True, limit=2)
            assert p4["ok"] is True
        finally:
            store.db.set_trace_callback(None)

        sender_sqls = [sql for sql in traced if "idx_messages_sender_id" in sql]
        assert len(sender_sqls) == 4

        for sql, params in (
            (
                "SELECT * FROM messages INDEXED BY idx_messages_sender_id WHERE sender = ? ORDER BY id ASC LIMIT ?",
                (l1_history.APP_SENDER, 3),
            ),
            (
                "SELECT * FROM messages INDEXED BY idx_messages_sender_id "
                "WHERE sender = ? AND id > ? ORDER BY id ASC LIMIT ?",
                (l1_history.APP_SENDER, 1, 3),
            ),
            (
                "SELECT * FROM messages INDEXED BY idx_messages_sender_id "
                "WHERE sender = ? AND state = ? ORDER BY id DESC LIMIT ?",
                (l1_history.APP_SENDER, "passed", 3),
            ),
            (
                "SELECT * FROM messages INDEXED BY idx_messages_sender_id "
                "WHERE sender = ? AND id < ? ORDER BY id DESC LIMIT ?",
                (l1_history.APP_SENDER, 10, 3),
            ),
        ):
            plan = store.read("EXPLAIN QUERY PLAN " + sql, params)
            details = " | ".join(str(r["detail"]) for r in plan)
            assert "USING INDEX idx_messages_sender_id" in details, details
            assert "SCAN" not in details.upper(), details
            assert "TEMP B-TREE" not in details.upper(), details
    finally:
        store.close()


def test_room_messages_sender_keyset_paging_states_and_filter_mode(tmp_path: Path) -> None:
    """Sender path pages across multiple pages in strict id order, admits all states, and stays a filter with other primaries."""
    store = Store.open(tmp_path / "paging.sqlite3", create=True)
    try:
        state_schema.ensure(store)
        room = Room.over(store)

        app_ids: list[int] = []
        states = ("waiting", "passing", "passed", "not known", "returned", "passed", "not known")
        for idx, st in enumerate(states):
            # Interleave an unrelated sender message before each app send.
            _insert_message(
                store,
                key=f"k-other-{idx}",
                sender="cc-worker-noise",
                to="role:primary",
                state=st,
                created_at=NOW_S + idx * 2,
            )
            mid = _insert_message(
                store,
                key=f"k-app-{idx}",
                sender=l1_history.APP_SENDER,
                to="role:primary" if idx % 2 == 0 else f"session:s-{idx}",
                state=st,
                created_at=NOW_S + idx * 2 + 1,
            )
            app_ids.append(mid)

        # 1. Ascending keyset paging across 4 pages (limit=2 for 7 rows).
        seen_asc: list[int] = []
        cursor = None
        pages = 0
        while True:
            ans = room.messages(sender=l1_history.APP_SENDER, limit=2, cursor=cursor)
            assert ans["ok"] is True
            pages += 1
            seen_asc.extend(item["id"] for item in ans["items"])
            if not ans["has_more"]:
                assert ans["next_cursor"] is None
                break
            cursor = ans["next_cursor"]
        assert pages == 4
        assert seen_asc == app_ids

        # 2. Descending keyset paging (newest=True) across 4 pages.
        seen_desc: list[int] = []
        cursor = None
        while True:
            ans = room.messages(sender=l1_history.APP_SENDER, newest=True, limit=2, cursor=cursor)
            assert ans["ok"] is True
            seen_desc.extend(item["id"] for item in ans["items"])
            if not ans["has_more"]:
                break
            cursor = ans["next_cursor"]
        assert seen_desc == list(reversed(app_ids))

        # 3. Historical states and 'not known' admitted on sender= (with or without limit).
        passed_rows = room.messages(sender=l1_history.APP_SENDER, state="passed")
        assert passed_rows["ok"] is True
        assert [r["id"] for r in passed_rows["items"]] == [app_ids[2], app_ids[5]]
        returned_rows = room.messages(sender=l1_history.APP_SENDER, state="returned")
        assert returned_rows["ok"] is True
        assert [r["id"] for r in returned_rows["items"]] == [app_ids[4]]
        nk_rows = room.messages(sender=l1_history.APP_SENDER, state="not known")
        assert nk_rows["ok"] is True
        assert [r["id"] for r in nk_rows["items"]] == [app_ids[3], app_ids[6]]

        # 4. _page_room_messages handles after_id > 0 across multiple pages cleanly (no after_id+cursor conflict).
        paged_after = l1_history._page_room_messages(
            room, sender=l1_history.APP_SENDER, after_id=app_ids[1], limit=2
        )
        assert [r["id"] for r in paged_after] == app_ids[2:]

        # 5. Combining sender with another primary keeps sender as a filter (not a primary-count error).
        filtered = room.messages(to="role:primary", state="waiting", sender=l1_history.APP_SENDER)
        assert filtered["ok"] is True
        assert [r["id"] for r in filtered["items"]] == [app_ids[0]]

        # 6. Error texts reflect sender as a primary path / filter.
        multi_primary = room.messages(to="role:primary", passed_to="s-1", state="waiting")
        assert multi_primary["ok"] is False and multi_primary["code"] == "invalid_argument"
        assert "sender" in multi_primary["message"]
        unbounded = room.messages()
        assert unbounded["ok"] is False and unbounded["code"] == "invalid_argument"
        assert "sender" in unbounded["message"]
        hist_no_primary = room.messages(state="passed", limit=5)
        assert hist_no_primary["ok"] is False and hist_no_primary["code"] == "invalid_argument"
        assert "sender" in hist_no_primary["message"]
    finally:
        store.close()


class _NoSweepRoomSpy:
    """Delegates Room.messages and Room.session to real Room while forbidding session-sweep calls."""

    def __init__(self, real_room: Room) -> None:
        self._room = real_room
        self.message_calls: list[dict[str, Any]] = []
        self.session_calls: list[tuple[str, bool]] = []

    def messages(self, **params: Any) -> dict[str, Any]:
        self.message_calls.append(dict(params))
        return self._room.messages(**params)

    def session(self, session_id: str, *, live: bool = True) -> dict[str, Any]:
        self.session_calls.append((session_id, live))
        return self._room.session(session_id, live=live)

    # Lifecycle [ap:40QKKD] rev 5 §2.2: running_sessions replaces the deleted open_sessions and
    # stopped_sessions is the stopped inventory; L1 must sweep neither.
    def running_sessions(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("L1 must not call Room.running_sessions")

    def stopped_sessions(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("L1 must not call Room.stopped_sessions")

    def sessions_overlapping(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        raise AssertionError("L1 must not call Room.sessions_overlapping")


def test_wo3_forcing_function_l1_ingest_and_watermark_advancement(tmp_path: Path) -> None:
    """WO-3 forcing function: one ingest indexes all 4 target classes by watermark with zero session sweep."""
    assert not hasattr(l1_history, "_room_manager_sessions")
    assert "not known" in l1_history.MESSAGE_STATES

    eng = Store.open(tmp_path / "engine.sqlite3", create=True)
    idx = mem_store.open_index(tmp_path / "memory.sqlite3")
    try:
        state_schema.ensure(eng)
        # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state (one PK read on purges),
        # so the real purge schema belongs beside the state schema in this private store.
        purge_schema.ensure(eng)

        transcript = tmp_path / "closed-mgr.jsonl"
        transcript.write_text(
            json.dumps(
                {
                    "type": "user",
                    "uuid": "nat-closed-b",
                    "timestamp": "2026-12-16T13:00:00Z",
                    "message": {"role": "user", "content": "Closed Claude Manager Dan directive."},
                }
            )
            + "\n",
            encoding="utf-8",
        )

        # (a) OpenCode Manager
        _insert_session(eng, "ses_oc_mgr", engine="opencode", role="manager", label="Manager-Session-451")
        # (b) Claude Manager stopped by an act before ingest. Lifecycle [ap:40QKKD] rev 5 §2.1 14c:
        # the retired close flag backfills to live_state='stopped' with stop_act_generation = generation.
        _insert_session(
            eng,
            "cc-closed-mgr",
            engine="claude",
            role="manager",
            label="Manager-Session-450",
            generation=1,
            live_state="stopped",
            stop_act_generation=1,
            transcript_path=str(transcript),
        )
        # (c) Worker / fork session
        _insert_session(eng, "cc-worker-fork", engine="claude", role="worker", label="Worker-Fork-1")
        # (d) Claude Manager for 'not known' row
        _insert_session(eng, "cc-nk-mgr", engine="claude", role="manager", label="Manager-Session-452")

        common_dan = {
            "sender": l1_history.APP_SENDER,
            "kind": "steer",
            "door": "cloudflare_access:dan@example.com",
            "author_kind": "dan_app",
            "carry_of": None,
        }
        id_a = _insert_message(
            eng,
            **common_dan,
            key="wo3-a",
            to="session:ses_oc_mgr",
            passed_to="ses_oc_mgr",
            state="passed",
            original_text="OpenCode Manager Dan directive.",
            created_at=NOW_S - 40.0,
        )
        id_b = _insert_message(
            eng,
            **common_dan,
            key="wo3-b",
            to="role:primary",
            passed_to="cc-closed-mgr",
            state="passed",
            native_id="nat-closed-b",
            original_text="Closed Claude Manager Dan directive.",
            created_at=NOW_S - 30.0,
        )
        id_c = _insert_message(
            eng,
            **common_dan,
            key="wo3-c",
            to="session:cc-worker-fork",
            passed_to="cc-worker-fork",
            state="waiting",
            original_text="Direct worker fork Dan directive.",
            created_at=NOW_S - 20.0,
        )
        id_d = _insert_message(
            eng,
            **common_dan,
            key="wo3-d",
            to="role:primary",
            passed_to="cc-nk-mgr",
            state="not known",
            original_text="Uncertain delivery Dan directive.",
            created_at=NOW_S - 10.0,
        )
        # Higher-id message from another sender committed in the same window.
        id_other = _insert_message(
            eng,
            key="wo3-other-sender",
            sender="cc-other-worker",
            kind="steer",
            to="role:primary",
            passed_to="cc-closed-mgr",
            state="passed",
            door=None,
            author_kind="agent",
            original_text="Another sender higher id message.",
            created_at=NOW_S - 5.0,
        )
        assert id_other > id_d > id_c > id_b > id_a

        spy = _NoSweepRoomSpy(Room.over(eng))

        # live_turns also resolves passed_to via keyed Room.session(live=False) with zero sweep.
        live_docs = l1_history.live_turns(idx, hours=1, room=spy, now_ms=NOW_MS)
        assert {d["key"] for d in live_docs} == {
            f"h:room:ses_oc_mgr#M-{id_a}",
            f"h:room:cc-closed-mgr#M-{id_b}",
            f"h:room:cc-worker-fork#M-{id_c}",
            f"h:room:cc-nk-mgr#M-{id_d}",
        }
        live_by_key = {d["key"]: d for d in live_docs}
        assert live_by_key[f"h:room:cc-closed-mgr#M-{id_b}"]["meta_json"]["conversation_link"]["turn_id"] == "nat-closed-b"
        assert spy.session_calls == [
            ("ses_oc_mgr", False),
            ("cc-closed-mgr", False),
            ("cc-worker-fork", False),
            ("cc-nk-mgr", False),
        ]

        # First ingest indexes all 4 Dan-door messages and advances cursor_text to id_d (not id_other).
        spy.message_calls.clear()
        spy.session_calls.clear()
        first = l1_history.ingest(
            SimpleNamespace(store=idx, full=False, now_ms=NOW_MS),
            {},
            sessions=[],
            room=spy,
        )
        assert first["messages_seen"] == 4
        assert first["messages_promoted"] == 4
        assert mem_store.get_watermark(idx, "l1_history")["cursor_text"] == str(id_d)
        assert spy.message_calls == [{"sender": l1_history.APP_SENDER, "limit": 200}]
        assert spy.session_calls == [
            ("ses_oc_mgr", False),
            ("cc-closed-mgr", False),
            ("cc-worker-fork", False),
            ("cc-nk-mgr", False),
        ]

        docs = {
            r["key"]: r["session"]
            for r in idx.execute("SELECT key, session FROM docs WHERE level = 1").fetchall()
        }
        assert docs == {
            f"h:room:ses_oc_mgr#M-{id_a}": "Manager-Session-451",
            f"h:room:cc-closed-mgr#M-{id_b}": "Manager-Session-450",
            f"h:room:cc-worker-fork#M-{id_c}": "Worker-Fork-1",
            f"h:room:cc-nk-mgr#M-{id_d}": "Manager-Session-452",
        }

        # Second ingest after a new Dan-door send reads ONLY ids above the watermark.
        id_e = _insert_message(
            eng,
            **common_dan,
            key="wo3-e",
            to="session:ses_oc_mgr",
            passed_to="ses_oc_mgr",
            state="passed",
            original_text="Second window Dan directive.",
            created_at=NOW_S,
        )
        assert id_e > id_other

        spy.message_calls.clear()
        spy.session_calls.clear()
        second = l1_history.ingest(
            SimpleNamespace(store=idx, full=False, now_ms=NOW_MS),
            {},
            sessions=[],
            room=spy,
        )
        assert second["messages_seen"] == 1
        assert second["messages_promoted"] == 1
        assert spy.message_calls == [{"sender": l1_history.APP_SENDER, "limit": 200, "after_id": id_d}]
        assert spy.session_calls == [("ses_oc_mgr", False)]
        assert mem_store.get_watermark(idx, "l1_history")["cursor_text"] == str(id_e)
        assert idx.chunk_by_ref(f"h:room:ses_oc_mgr#M-{id_e}") is not None
    finally:
        idx.close()
        eng.close()
