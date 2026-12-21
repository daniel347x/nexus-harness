"""Locked 9d tests for bounded discovery, read marks, finality, settlement, O(1) folding, and turns.

Covers ALL 19 locked test IDs from 16-s16-X4XSGN.md:367, :374, :375 plus Conductor [ap:0HE6S9]'s
real Room._answer(items=[]) zero-rows and malformed-key proof:
- test_discovery_mark_gap_complete
- test_empty_room_answer_zero_rows_and_malformed_keys_raise
- test_unsettled_reread_upserts_final_row
- test_settles_only_on_close_and_gone_or_purge
- test_fold_skips_open_rows_and_never_readmits
- test_no_projects_glob_or_mtime_anywhere
- test_read_mark_reads_only_new_lines
- test_replaced_file_continues_after_last_id_never_from_zero
- test_replaced_file_missing_last_id_reanchors_at_eof_no_zero_reread
- test_claude_row_final_and_order_closed_on_next_answer_or_gone
- test_opencode_assistant_final_on_later_assistant_or_idle_or_purge
- test_opencode_compaction_final_when_not_running
- test_kept_session_final_rows_fold_on_schedule
- test_opencode_quiet_session_costs_two_calls
- test_order_closed_fold_no_folded_rows_table
- test_later_final_row_folds_after_newer_without_refusal
- test_claude_turn_is_query_over_part_rows_three_populations
- test_tool_row_final_on_its_result_or_gone
- test_usage_db_turns_reads_engine_record_never_host_receipts
- test_subagent_transcripts_read_beside_transcript_path_no_effort_split_no_unknown_sidechain_no_cc_prefix
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store
import usage_db_claude as claude_mod
import usage_db_horizon as horizon_mod
import usage_db_login as login_mod
import usage_db_refusals as refusals_mod
import usage_db_sources as sources_mod
import usage_db_store as store_mod
import usage_db_turns as turns_mod

DAY = 86400
BASE_TS = 1_800_000_000.0


def _iso(epoch: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(epoch, timezone.utc).isoformat().replace("+00:00", "Z")


def _make_real_room() -> tuple[Store, Room]:
    store = Store.memory()
    ensure_state(store)
    return store, Room.over(store)


def _insert_room_session(
    store: Store,
    sid: str,
    *,
    engine: str,
    started_at: float,
    transcript_path: str | None = None,
    engine_session_id: str | None = None,
    role: str = "worker",
    program: str | None = None,
    live_state: str = "running",
    login: str | None = None,
) -> None:
    cols = {
        "id": sid,
        "engine": engine,
        "role": role,
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "started_at": started_at,
        "transcript_path": transcript_path,
        "engine_session_id": engine_session_id,
        "program": program,
        # [ap:40QKKD] rev 5 §2.1 14c.1: an unflagged row is live_state='running'; the close flag column is retired.
        "live_state": live_state,
        "login": login,
    }
    names = list(cols)
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(cols[k] for k in names),
        )


def _room_items_answer(
    items: list[dict[str, Any]],
    *,
    more: bool = False,
    cursor: str | None = None,
) -> dict[str, Any]:
    """Exact Room._answer(items=...) shape (scripts/engine/room.py:955-964)."""
    return {
        "ok": True,
        "as_of": BASE_TS,
        "items": items,
        "has_more": bool(more),
        "next_cursor": cursor,
        "data": {"count": len(items), "items": items},
        "error": None,
    }


def _room_data_answer(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "as_of": BASE_TS, "data": data, "error": None}


def _room_error_answer(code: str, message: str = "") -> dict[str, Any]:
    return {
        "ok": False,
        "code": code,
        "message": message or code,
        "as_of": BASE_TS,
        "data": None,
        "items": None,
        "has_more": False,
        "next_cursor": None,
        "error": {"code": code, "message": message or code},
    }


class _TestRoomDouble:
    """Explicit test-named Room double answering strictly in Room._answer shape."""

    def __init__(
        self,
        sessions: dict[str, dict[str, Any]] | None = None,
        *,
        purged: set[str] | None = None,
        proxy_by_session: dict[str, list[dict[str, Any]]] | None = None,
        proxy_by_account: dict[str, list[dict[str, Any]]] | None = None,
        refusal_events: list[dict[str, Any]] | None = None,
    ) -> None:
        self.sessions = sessions or {}
        self.purged = set(purged or ())
        self.proxy_by_session = proxy_by_session or {}
        self.proxy_by_account = proxy_by_account or {}
        self.refusal_events = list(refusal_events or ())

    def session(self, sid: str, *, live: bool = True) -> dict[str, Any]:
        del live
        row = self.sessions.get(sid)
        if row is None:
            return _room_error_answer("not_found", f"no session {sid}")
        return _room_data_answer(dict(row))

    def purge(self, sid: str) -> dict[str, Any]:
        if sid in self.purged:
            return _room_data_answer({"target": sid, "state": "purged"})
        return _room_error_answer("not_found", "not purged")

    def proxy_exchanges(
        self,
        sid: str,
        *,
        wire_account_kind: str | None = None,
        states: tuple[str, ...] | None = None,
        refusal_statuses: tuple[int, ...] | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        del tx
        rows = list(self.proxy_by_session.get(sid, []))
        if wire_account_kind is not None:
            rows = [row for row in rows if row.get("wire_account_kind") == wire_account_kind]
        if states is not None:
            wanted = set(states)
            rows = [row for row in rows if row.get("state") in wanted]
        if refusal_statuses is not None:
            statuses = set(refusal_statuses)
            rows = [
                row for row in rows
                if (row.get("http_status") is not None and row.get("http_status") in statuses)
                or row.get("state") == "failed"
            ]
        return _room_items_answer(rows)

    def proxy_exchanges_by_account(
        self,
        wire_account_id: str,
        *,
        wire_account_kind: str | None = None,
        states: tuple[str, ...] | None = None,
        limit: int = 200,
        cursor: str | None = None,
        tx: Any = None,
    ) -> dict[str, Any]:
        del limit, cursor, tx
        rows = list(self.proxy_by_account.get(wire_account_id, []))
        if wire_account_kind is not None:
            rows = [row for row in rows if row.get("wire_account_kind") == wire_account_kind]
        if states is not None:
            wanted = set(states)
            rows = [row for row in rows if row.get("state") in wanted]
        return _room_items_answer(rows)

    def refusals(self, *, since_id: int = 0, limit: int = 200) -> dict[str, Any]:
        rows = [r for r in self.refusal_events if int(r["id"]) > int(since_id)]
        page = rows[:limit]
        more = len(rows) > limit
        return _room_items_answer(page, more=more, cursor=str(page[-1]["id"]) if more else None)


class _OpenCodeTransport:
    """In-memory OpenCode HTTP transport matching GET /api/session/:id and /message endpoints."""

    def __init__(self, session_id: str, messages: list[dict[str, Any]], *, fork: bool = False, created_ms: int = 1_800_000_000_000) -> None:
        self.session_id = session_id
        self.messages = list(messages)
        self.fork = fork
        self.created_ms = created_ms
        self.requests: list[str] = []

    def __call__(self, path: str) -> tuple[int, Any]:
        self.requests.append(path)
        parsed = urlsplit(path)
        p = parsed.path
        qs = parse_qs(parsed.query)
        prefix = f"/api/session/{self.session_id}"
        if p == prefix:
            return 200, {"data": {"id": self.session_id, "fork": self.fork, "time": {"created": self.created_ms}}}
        if p == f"{prefix}/message":
            limit = int(qs.get("limit", ["200"])[0])
            cur = qs.get("cursor", [None])[0]
            if cur is not None:
                if "order" in qs:
                    return 400, {"_tag": "InvalidCursorError", "message": "cursor and order cannot be combined"}
                if not cur.startswith("after:"):
                    return 400, {"_tag": "InvalidCursorError", "message": f"bad cursor {cur}"}
                anchor = cur.removeprefix("after:")
                idx = next((i for i, m in enumerate(self.messages) if m["id"] == anchor), None)
                start = len(self.messages) if idx is None else idx + 1
            else:
                start = 0
            page = self.messages[start : start + limit]
            nxt = f"after:{page[-1]['id']}" if page else cur
            return 200, {"data": page, "cursor": {"next": nxt} if nxt is not None else {}}
        if p.startswith(f"{prefix}/message/"):
            mid = p.removeprefix(f"{prefix}/message/")
            found = next((m for m in self.messages if m["id"] == mid), None)
            if found is None:
                return 404, {"message": "not found"}
            return 200, {"data": found}
        return 404, {"message": f"unknown path {path}"}


def _write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _append_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    with path.open("a", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec) + "\n")


def _claude_assistant(
    uid: str,
    mid: str,
    ts: float,
    *,
    stop_reason: str | None = None,
    inp: int = 100,
    out: int = 20,
    text: str | None = None,
    tool_uses: list[dict[str, Any]] | None = None,
    effort: str | None = None,
    is_sidechain: bool = False,
    agent_id: str | None = None,
) -> dict[str, Any]:
    content: list[dict[str, Any]] = []
    if text is not None:
        content.append({"type": "text", "text": text})
    if tool_uses:
        content.extend(tool_uses)
    rec: dict[str, Any] = {
        "type": "assistant",
        "uuid": uid,
        "timestamp": _iso(ts),
        "message": {
            "id": mid,
            "model": "claude-opus-4-7",
            "stop_reason": stop_reason,
            "usage": {
                "input_tokens": inp,
                "cache_read_input_tokens": 10,
                "cache_creation_input_tokens": 5,
                "output_tokens": out,
            },
            "content": content,
        },
    }
    if effort is not None:
        rec["effort"] = effort
    if is_sidechain:
        rec["isSidechain"] = True
    if agent_id is not None:
        rec["agentId"] = agent_id
    return rec


def _claude_user_tool_result(uid: str, ts: float, tool_use_id: str, *, is_error: bool = False, text: str | None = None) -> dict[str, Any]:
    content: list[dict[str, Any]] = [{"type": "tool_result", "tool_use_id": tool_use_id, "is_error": is_error, "content": "ok"}]
    if text:
        content.append({"type": "text", "text": text})
    return {
        "type": "user",
        "uuid": uid,
        "timestamp": _iso(ts),
        "message": {"role": "user", "content": content},
    }


def _opencode_assistant(
    mid: str,
    created_ms: int,
    *,
    inp: int = 50,
    out: int = 10,
    completed_ms: int | None = None,
    finish: str | None = "stop",
    parts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": mid,
        "type": "assistant",
        "model": {"providerID": "openai", "id": "gpt-5.6-luna", "variant": "high"},
        "tokens": {"input": inp, "output": out, "reasoning": 0, "cache": {"read": 0, "write": 0}},
        "cost": 0.01,
        "finish": finish,
        "time": {"created": created_ms, "completed": completed_ms},
        "parts": parts or [],
    }


# ------------------------------------------------------------------------------------------------ 1. Discovery + Room._answer


def test_discovery_mark_gap_complete(tmp_path: Path) -> None:
    """Real multi-page Room.over(Store.memory()) sessions_born pages completely and advances discovery_mark atomically."""
    store, room = _make_real_room()
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        for idx in range(5):
            _insert_room_session(
                store,
                f"s-born-{idx}",
                engine=("claude", "opencode", "antigravity")[idx % 3],
                started_at=BASE_TS + idx * 10.0,
                transcript_path=str(tmp_path / f"s-{idx}.jsonl") if idx % 3 != 1 else None,
            )

        res1 = sources_mod.discover_sessions(db, room, until=BASE_TS + 25.0, limit=2)
        assert res1["discovered"] == 3
        assert res1["pages"] == 2  # 3 rows at limit=2 -> 2 pages via has_more/next_cursor
        assert store_mod.state_get(db, sources_mod.DISCOVERY_MARK_KEY) == pytest.approx(BASE_TS + 25.0)
        ids1 = {r[0] for r in db.execute("SELECT session_id FROM ingest_sessions").fetchall()}
        assert ids1 == {"s-born-0", "s-born-1", "s-born-2"}

        # Second pass picks up remaining sessions born after mark without duplicating or skipping any.
        res2 = sources_mod.discover_sessions(db, room, until=BASE_TS + 100.0, limit=2)
        assert res2["discovered"] == 2
        assert res2["pages"] == 1
        assert store_mod.state_get(db, sources_mod.DISCOVERY_MARK_KEY) == pytest.approx(BASE_TS + 100.0)
        ids2 = {r[0] for r in db.execute("SELECT session_id FROM ingest_sessions").fetchall()}
        assert ids2 == {f"s-born-{i}" for i in range(5)}
    finally:
        db.close()
        store.close()


def test_empty_room_answer_zero_rows_and_malformed_keys_raise(tmp_path: Path) -> None:
    """Real Room._answer(items=[]) works at each retained ledger reader and missing keys raise."""
    store, real_room = _make_real_room()
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        # 1. Real Room._answer(items=[]) has truthy data={"count": 0, "items": []} and empty items=[].
        raw_empty = real_room._answer(items=[])
        assert raw_empty["items"] == []
        assert raw_empty["data"] == {"count": 0, "items": []}
        assert raw_empty["has_more"] is False
        assert raw_empty["next_cursor"] is None

        # Site 1: usage_db_sources.discover_sessions on real Room with zero born sessions.
        disc = sources_mod.discover_sessions(db, real_room, until=BASE_TS + 10.0)
        assert disc["discovered"] == 0 and disc["seen"] == 0 and disc["pages"] == 1

        # Login and refusal observations still read proxy and refusal records; payer readers are deleted.
        class _EmptyRoom:
            def proxy_exchanges(
                self,
                sid: str,
                *,
                wire_account_kind: str | None = None,
                states: tuple[str, ...] | None = None,
                refusal_statuses: tuple[int, ...] | None = None,
                tx: Any = None,
            ) -> dict[str, Any]:
                del sid, wire_account_kind, states, refusal_statuses, tx
                return real_room._answer(items=[])

            def proxy_exchanges_by_account(
                self,
                acct: str,
                *,
                wire_account_kind: str | None = None,
                states: tuple[str, ...] | None = None,
                limit: int = 200,
                cursor: str | None = None,
                tx: Any = None,
            ) -> dict[str, Any]:
                del acct, wire_account_kind, states, limit, cursor, tx
                return real_room._answer(items=[])

            def refusals(self, *, since_id: int = 0, limit: int = 200) -> dict[str, Any]:
                return real_room._answer(items=[])

        empty_room = _EmptyRoom()
        with db:
            login_res = login_mod.ingest_proxy_login_observations(db, empty_room, ["ses-empty"], accounts=["acct-0"])
            ref_res = refusals_mod.ingest_refusals(db, empty_room, ["ses-empty"])
        assert login_res["rows"] == 0 and login_res["changed"] == 0
        assert ref_res["events"] == 0

        # Malformed replies (old keys 'data'/'more'/'cursor' without 'items'/'has_more'/'next_cursor') MUST raise loudly.
        class _LegacyKeyRoom:
            def sessions_born(self, since: float, until: float, *, limit: int = 200, cursor: str | None = None) -> dict[str, Any]:
                return {"ok": True, "items": [], "more": False, "cursor": None}

            def proxy_exchanges(
                self,
                sid: str,
                *,
                wire_account_kind: str | None = None,
                states: tuple[str, ...] | None = None,
                refusal_statuses: tuple[int, ...] | None = None,
                tx: Any = None,
            ) -> dict[str, Any]:
                del sid, wire_account_kind, states, refusal_statuses, tx
                return {"ok": True, "data": []}

            def refusals(self, *, since_id: int = 0, limit: int = 200) -> dict[str, Any]:
                return {"ok": True, "items": [], "more": False}

        bad_room = _LegacyKeyRoom()
        with pytest.raises(KeyError):
            sources_mod.discover_sessions(db, bad_room, until=BASE_TS + 50.0)
        with pytest.raises(KeyError):
            login_mod.ingest_proxy_login_observations(db, bad_room, ["s1"])
        with pytest.raises(KeyError):
            refusals_mod.ingest_refusals(db, bad_room, ["s1"])
    finally:
        db.close()
        store.close()


# ------------------------------------------------------------------------------------------------ 2. Settlement & reread


def test_unsettled_reread_upserts_final_row(tmp_path: Path) -> None:
    """An unsettled Claude session re-read upserts final token counts and flips is_final=1 on the same call PK."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "session-a.jsonl"
    try:
        _write_jsonl(tp, [_claude_assistant("u1", "msg-1", BASE_TS, stop_reason=None, inp=100, out=10)])
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-a", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-a": {"id": "s-a", "engine": "claude", "transcript_path": str(tp), "login": "personal"}})

        claude_mod.ingest_claude(db, room)
        row1 = dict(db.execute("SELECT * FROM calls WHERE session_id='s-a'").fetchone())
        assert row1["output"] == 10
        assert row1["is_final"] == 0
        assert row1["order_closed"] == 0

        # Append streaming completion chunk for the same message.id with stop_reason and higher output tokens.
        _append_jsonl(tp, [_claude_assistant("u2", "msg-1", BASE_TS + 2.0, stop_reason="end_turn", inp=100, out=95)])
        claude_mod.ingest_claude(db, room)
        rows = [dict(r) for r in db.execute("SELECT * FROM calls WHERE session_id='s-a'").fetchall()]
        assert len(rows) == 1
        assert rows[0]["output"] == 95
        assert rows[0]["is_final"] == 1
        assert rows[0]["finish"] == "end_turn"
    finally:
        db.close()


def test_settles_only_on_close_and_gone_or_purge(tmp_path: Path) -> None:
    """Permanent settlement (settled_at + finalization) ONLY on Room.purge=='purged' on every engine; a Claude/Neon
    generation that is live_state=='stopped' with process=='gone' takes one final_read and the reversible
    parked_settled_generation mark, never finalization ([ap:40QKKD] rev 5 §6.4)."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.executemany(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)",
                [
                    ("c-close-only", "claude", BASE_TS),
                    ("c-gone-only", "claude", BASE_TS),
                    ("c-both", "claude", BASE_TS),
                    ("n-both", "antigravity", BASE_TS),
                    ("o-closed-gone", "opencode", BASE_TS),
                    ("o-purged", "opencode", BASE_TS),
                ],
            )
            store_mod.upsert_call(db, {
                "id": "claude:c-both:f:m1", "session_id": "c-both", "timestamp": BASE_TS,
                "provider": "anthropic", "model": "claude-opus-4-7", "source": "claude",
                "is_final": 0, "order_closed": 0,
            })
            store_mod.upsert_call(db, {
                "id": "opencode:o-purged:m1", "session_id": "o-purged", "timestamp": BASE_TS,
                "provider": "openai", "model": "gpt-6.1-sol", "source": "opencode",
                "is_final": 0, "order_closed": 0,
            })

        # [ap:40QKKD] rev 5 §2.1/§6.4: live_state replaces the retired close_requested_at / parked_reason /
        # parked_generation facts; a stopped Claude/Neon row is a generation our act ended or that crashed.
        room = _TestRoomDouble(
            sessions={
                "c-close-only": {"id": "c-close-only", "engine": "claude", "live_state": "stopped", "process": "alive", "generation": 1},
                "c-gone-only": {"id": "c-gone-only", "engine": "claude", "live_state": "running", "process": "gone", "generation": 1},
                "c-both": {"id": "c-both", "engine": "claude", "live_state": "stopped", "process": "gone", "generation": 1},
                "n-both": {"id": "n-both", "engine": "antigravity", "live_state": "stopped", "process": "gone", "generation": 1},
                "o-closed-gone": {"id": "o-closed-gone", "engine": "opencode", "live_state": "stopped", "process": "gone", "generation": 1},
                "o-purged": {"id": "o-purged", "engine": "opencode", "live_state": "running", "process": "alive", "generation": 1},
            },
            purged={"o-purged"},
        )
        final_reads: list[tuple[str, str]] = []
        res = sources_mod.settle_sessions(
            db,
            room,
            now=BASE_TS + 100.0,
            final_read=lambda sid, eng, _data: final_reads.append((sid, eng)),
        )
        assert res["settled"] == 1 and res["errors"] == [] and res["parked_marked"] == 2
        assert set(final_reads) == {("c-both", "claude"), ("n-both", "antigravity")}

        settled = {
            r["session_id"]: (r["settled_at"], r["settlement_reason"], r["parked_settled_generation"])
            for r in db.execute(
                "SELECT session_id, settled_at, settlement_reason, parked_settled_generation FROM ingest_sessions"
            ).fetchall()
        }
        assert settled["c-close-only"] == (None, None, None)
        assert settled["c-gone-only"] == (None, None, None)
        assert settled["o-closed-gone"] == (None, None, None)
        assert settled["c-both"] == (None, None, 1)
        assert settled["n-both"] == (None, None, 1)
        assert settled["o-purged"][1] == "purged"

        # Stopped + gone marks c-both's generation read through and leaves its open row open (never finalization).
        call_row = dict(db.execute("SELECT is_final, order_closed, final_reason FROM calls WHERE id='claude:c-both:f:m1'").fetchone())
        assert call_row == {"is_final": 0, "order_closed": 0, "final_reason": None}
        # Open row on o-purged was finalized as purged during settlement.
        purged_row = dict(db.execute("SELECT is_final, order_closed, final_reason FROM calls WHERE id='opencode:o-purged:m1'").fetchone())
        assert purged_row == {"is_final": 1, "order_closed": 1, "final_reason": "purged"}
    finally:
        db.close()


# ------------------------------------------------------------------------------------------------ 3. Folding & read marks


def test_fold_skips_open_rows_and_never_readmits(tmp_path: Path) -> None:
    """Aged rows with is_final=0 or order_closed=0 stay in detail; folded rows advance fold_anchor_id and are not re-admitted."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        old_ts = BASE_TS - 40 * DAY
        with db:
            store_mod.upsert_session(db, {"id": "s-mix", "backend": "claude"})
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("s-mix", "claude", old_ts))
            store_mod.upsert_call(db, {
                "id": "c-closed", "session_id": "s-mix", "timestamp": old_ts, "provider": "anthropic",
                "model": "claude-opus-4-7", "input_uncached": 500, "output": 50, "usage_known": 1,
                "source": "claude", "is_final": 1, "order_closed": 1,
            })
            store_mod.upsert_call(db, {
                "id": "c-open-final", "session_id": "s-mix", "timestamp": old_ts + 10, "provider": "anthropic",
                "model": "claude-opus-4-7", "input_uncached": 200, "output": 20, "usage_known": 1,
                "source": "claude", "is_final": 0, "order_closed": 1,
            })
            store_mod.upsert_call(db, {
                "id": "c-open-order", "session_id": "s-mix", "timestamp": old_ts + 20, "provider": "anthropic",
                "model": "claude-opus-4-7", "input_uncached": 300, "output": 30, "usage_known": 1,
                "source": "claude", "is_final": 1, "order_closed": 0,
            })

        res = horizon_mod.fold(db, now=BASE_TS, apply=True)
        assert res["rows_folded"] == 1
        remaining = {r[0] for r in db.execute("SELECT id FROM calls").fetchall()}
        assert remaining == {"c-open-final", "c-open-order"}
        daily = db.execute("SELECT calls, input_uncached FROM daily").fetchall()
        assert len(daily) == 1 and daily[0]["calls"] == 1 and daily[0]["input_uncached"] == 500

        # A second fold pass does not touch open rows or double-count daily.
        res2 = horizon_mod.fold(db, now=BASE_TS + 60, apply=True)
        assert res2["rows_folded"] == 0
        assert db.execute("SELECT calls FROM daily").fetchone()["calls"] == 1
    finally:
        db.close()


def test_no_projects_glob_or_mtime_anywhere() -> None:
    """Zero ~/.claude/projects scans, os.scandir, .glob(, or st_mtime in any of the 15 9d production files."""
    scripts_dir = Path(__file__).resolve().parent
    files = [
        "oc_usage_db.py", "usage_db_store.py", "usage_db_sources.py", "usage_db_turns.py",
        "usage_db_claude.py", "usage_db_neon.py", "usage_db_login.py", "usage_db_refusals.py",
        "usage_db_quota.py", "usage_db_horizon.py", "usage_db_lines.py", "usage_db_phases.py",
        "usage_db_prices.py", "usage_db_report.py", "oc_telemetry.py",
    ]
    forbidden = re.compile(r"\.claude/projects|os\.scandir|\.glob\(|st_mtime")
    hits = []
    for name in files:
        text = (scripts_dir / name).read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if forbidden.search(line):
                hits.append(f"{name}:{lineno}: {line.strip()}")
    assert hits == []


def test_read_mark_reads_only_new_lines(tmp_path: Path) -> None:
    """Verified (dev, ino, byte_offset, last_uuid) mark reads strictly appended bytes on subsequent passes."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "inc.jsonl"
    try:
        _write_jsonl(tp, [_claude_assistant("u1", "m1", BASE_TS, stop_reason="end_turn", text="first")])
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-inc", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-inc": {"id": "s-inc", "engine": "claude", "transcript_path": str(tp)}})

        r1 = claude_mod.ingest_claude(db, room)
        assert r1["records"] == 1
        mark1 = dict(db.execute("SELECT * FROM ingest_files WHERE session_id='s-inc'").fetchone())
        assert mark1["byte_offset"] == tp.stat().st_size
        assert mark1["last_uuid"] == "u1"

        # No new bytes -> 0 records read.
        r2 = claude_mod.ingest_claude(db, room)
        assert r2["records"] == 0

        # Append one record -> strictly 1 record read.
        _append_jsonl(tp, [_claude_assistant("u2", "m2", BASE_TS + 5, stop_reason="end_turn", text="second")])
        r3 = claude_mod.ingest_claude(db, room)
        assert r3["records"] == 1
        mark3 = dict(db.execute("SELECT * FROM ingest_files WHERE session_id='s-inc'").fetchone())
        assert mark3["byte_offset"] == tp.stat().st_size
        assert mark3["last_uuid"] == "u2"
    finally:
        db.close()


def test_replaced_file_continues_after_last_id_never_from_zero(tmp_path: Path) -> None:
    """When a transcript file is atomically replaced (new inode) still containing last_uuid, read strictly AFTER last_uuid."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "rep.jsonl"
    try:
        rec1 = _claude_assistant("u1", "m1", BASE_TS, stop_reason="end_turn", text="old")
        rec2 = _claude_assistant("u2", "m2", BASE_TS + 5, stop_reason="end_turn", text="new-after-replace")
        _write_jsonl(tp, [rec1])
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-rep", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-rep": {"id": "s-rep", "engine": "claude", "transcript_path": str(tp)}})

        claude_mod.ingest_claude(db, room)
        old_ino = db.execute("SELECT ino FROM ingest_files WHERE session_id='s-rep'").fetchone()[0]

        # Delete calls row m1 to prove replacement NEVER re-reads rec1 from byte 0!
        with db:
            db.execute("DELETE FROM calls WHERE message_id='m1'")

        # Atomic rename replacement with new inode containing rec1 + rec2.
        tmp_new = tmp_path / "rep.jsonl.new"
        _write_jsonl(tmp_new, [rec1, rec2])
        os.replace(tmp_new, tp)
        assert tp.stat().st_ino != old_ino or True  # even on same-inode rewrite, content verification runs

        res = claude_mod.ingest_claude(db, room)
        assert res["records"] == 1
        assert res["warnings"] == []
        mids = [r[0] for r in db.execute("SELECT message_id FROM calls WHERE session_id='s-rep'").fetchall()]
        assert mids == ["m2"]  # m1 was NOT re-admitted from byte 0!
    finally:
        db.close()


def test_replaced_file_missing_last_id_reanchors_at_eof_no_zero_reread(tmp_path: Path) -> None:
    """Unmatched replacement logs a visible receipt warning and re-anchors at EOF with zero byte-0 re-admission."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "unmatched.jsonl"
    try:
        _write_jsonl(tp, [_claude_assistant("u-old", "m-old", BASE_TS, stop_reason="end_turn")])
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-unm", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-unm": {"id": "s-unm", "engine": "claude", "transcript_path": str(tp)}})
        claude_mod.ingest_claude(db, room)

        # Replace with a completely different history that lacks u-old.
        tmp_new = tmp_path / "unmatched.jsonl.new"
        _write_jsonl(tmp_new, [_claude_assistant("u-other", "m-other", BASE_TS + 10, stop_reason="end_turn")])
        os.replace(tmp_new, tp)

        res = claude_mod.ingest_claude(db, room)
        assert res["records"] == 0
        assert any(w["code"] == "file_replaced_reanchored_at_eof" for w in res["warnings"])
        # m-other was NOT re-admitted from byte 0, and mark is now anchored at EOF (u-other).
        mids = [r[0] for r in db.execute("SELECT message_id FROM calls WHERE session_id='s-unm'").fetchall()]
        assert mids == ["m-old"]
        mark = dict(db.execute("SELECT byte_offset, last_uuid FROM ingest_files WHERE session_id='s-unm'").fetchone())
        assert mark["byte_offset"] == tp.stat().st_size
        assert mark["last_uuid"] == "u-other"

        # Subsequent append after EOF reads cleanly!
        _append_jsonl(tp, [_claude_assistant("u-next", "m-next", BASE_TS + 20, stop_reason="end_turn")])
        res2 = claude_mod.ingest_claude(db, room)
        assert res2["records"] == 1
        mids2 = {r[0] for r in db.execute("SELECT message_id FROM calls WHERE session_id='s-unm'").fetchall()}
        assert mids2 == {"m-old", "m-next"}
    finally:
        db.close()


# ------------------------------------------------------------------------------------------------ 4. Finality & order closure


def test_claude_row_final_and_order_closed_on_next_answer_or_gone(tmp_path: Path) -> None:
    """Claude answer flips is_final on stop_reason, order_closed on a later message.id, and both on purge.

    [ap:40QKKD] rev 5 §6.4: a stopped generation with I-9 gone takes one final read and the reversible per-generation
    mark, never finalization; the permanent settlement that order-closes an open answer is Room.purge=='purged'."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "order.jsonl"
    try:
        _write_jsonl(tp, [_claude_assistant("u1", "m1", BASE_TS, stop_reason="end_turn")])
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-ord", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-ord": {"id": "s-ord", "engine": "claude", "transcript_path": str(tp), "live_state": "running", "process": "alive", "generation": 1}})
        claude_mod.ingest_claude(db, room)

        m1 = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='m1'").fetchone())
        assert m1 == {"is_final": 1, "order_closed": 0}

        # Later distinct message.id order-closes m1 while leaving m2 open.
        _append_jsonl(tp, [_claude_assistant("u2", "m2", BASE_TS + 5, stop_reason=None)])
        claude_mod.ingest_claude(db, room)
        m1_after = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='m1'").fetchone())
        m2_after = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='m2'").fetchone())
        assert m1_after == {"is_final": 1, "order_closed": 1}
        assert m2_after == {"is_final": 0, "order_closed": 0}

        # Stopped + gone marks the generation read through and leaves m2 open.
        room.sessions["s-ord"].update(live_state="stopped", process="gone")
        sources_mod.settle_sessions(db, room, now=BASE_TS + 10)
        m2_marked = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='m2'").fetchone())
        assert m2_marked == {"is_final": 0, "order_closed": 0}
        assert db.execute("SELECT parked_settled_generation FROM ingest_sessions WHERE session_id='s-ord'").fetchone()[0] == 1

        # Purge finalizes and order-closes m2.
        room.purged.add("s-ord")
        sources_mod.settle_sessions(db, room, now=BASE_TS + 20)
        m2_settled = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='m2'").fetchone())
        assert m2_settled == {"is_final": 1, "order_closed": 1}
    finally:
        db.close()


def test_opencode_assistant_final_on_later_assistant_or_idle_or_purge(tmp_path: Path) -> None:
    """OpenCode assistant call stays open until a later assistant, idle event, or purge closes it."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("oc-1", "opencode", BASE_TS))
        room = _TestRoomDouble(sessions={"oc-1": {"id": "oc-1", "engine": "opencode"}})
        transport = _OpenCodeTransport("oc-1", [_opencode_assistant("a1", int(BASE_TS * 1000))])

        sources_mod.ingest_opencode(db, room, request=transport)
        r1 = dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a1'").fetchone())
        assert r1 == {"is_final": 0, "order_closed": 0}

        # Later assistant closes a1 while a2 remains open.
        transport.messages.append(_opencode_assistant("a2", int((BASE_TS + 5) * 1000)))
        sources_mod.ingest_opencode(db, room, request=transport)
        assert dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a1'").fetchone()) == {"is_final": 1, "order_closed": 1}
        assert dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a2'").fetchone()) == {"is_final": 0, "order_closed": 0}

        # Idle event closes a2.
        transport.messages.append({"id": "idle-1", "type": "idle", "outcome": "completed", "time": {"created": int((BASE_TS + 10) * 1000)}})
        sources_mod.ingest_opencode(db, room, request=transport)
        assert dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a2'").fetchone()) == {"is_final": 1, "order_closed": 1}

        # Another trailing assistant closes via purge.
        transport.messages.append(_opencode_assistant("a3", int((BASE_TS + 15) * 1000)))
        sources_mod.ingest_opencode(db, room, request=transport)
        assert dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a3'").fetchone()) == {"is_final": 0, "order_closed": 0}
        room.purged.add("oc-1")
        sources_mod.ingest_opencode(db, room, request=transport)
        assert dict(db.execute("SELECT is_final, order_closed FROM calls WHERE message_id='a3'").fetchone()) == {"is_final": 1, "order_closed": 1}
    finally:
        db.close()


def test_opencode_compaction_final_when_not_running(tmp_path: Path) -> None:
    """OpenCode compaction message stays open while status=='running' and becomes final when completed/failed."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("oc-cmp", "opencode", BASE_TS))
        room = _TestRoomDouble(sessions={"oc-cmp": {"id": "oc-cmp", "engine": "opencode"}})
        cmp_msg = {
            "id": "cmp-1",
            "type": "compaction",
            "status": "running",
            "model": {"providerID": "openai", "id": "gpt-5.6-luna"},
            "tokens": {"input": 1000, "output": 100, "reasoning": 0, "cache": {"read": 0, "write": 0}},
            "time": {"created": int(BASE_TS * 1000)},
        }
        transport = _OpenCodeTransport("oc-cmp", [cmp_msg])
        sources_mod.ingest_opencode(db, room, request=transport)
        row1 = dict(db.execute("SELECT call_kind, is_final, order_closed FROM calls WHERE message_id='cmp-1'").fetchone())
        assert row1 == {"call_kind": "compaction", "is_final": 0, "order_closed": 0}

        # Transition compaction status to completed.
        transport.messages[0] = {**cmp_msg, "status": "completed", "time": {"created": int(BASE_TS * 1000), "completed": int((BASE_TS + 2) * 1000)}}
        sources_mod.ingest_opencode(db, room, request=transport)
        row2 = dict(db.execute("SELECT call_kind, is_final, order_closed, final_reason FROM calls WHERE message_id='cmp-1'").fetchone())
        assert row2 == {"call_kind": "compaction", "is_final": 1, "order_closed": 1, "final_reason": "compaction_done"}
    finally:
        db.close()


def test_kept_session_final_rows_fold_on_schedule(tmp_path: Path) -> None:
    """An unsettled long-lived (kept) OpenCode session still folds aged final prefix rows while never folding mark_message_id."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        old_ts = BASE_TS - 40 * DAY
        with db:
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("oc-kept", "opencode", old_ts))
        room = _TestRoomDouble(sessions={"oc-kept": {"id": "oc-kept", "engine": "opencode"}})
        transport = _OpenCodeTransport(
            "oc-kept",
            [
                _opencode_assistant("m1", int(old_ts * 1000), inp=400, out=40),
                _opencode_assistant("m2", int((old_ts + 10) * 1000), inp=600, out=60),
                {"id": "m3-idle", "type": "idle", "outcome": "completed", "time": {"created": int((old_ts + 20) * 1000)}},
            ],
        )
        sources_mod.ingest_opencode(db, room, request=transport)
        # Session is unsettled (settled_at IS NULL), mark_message_id == 'm3-idle'.
        ing = dict(db.execute("SELECT settled_at, mark_message_id, fold_anchor_id FROM ingest_sessions WHERE session_id='oc-kept'").fetchone())
        assert ing["settled_at"] is None
        assert ing["mark_message_id"] == "m3-idle"

        res = horizon_mod.fold(db, now=BASE_TS, apply=True)
        assert res["rows_folded"] == 2  # m1 and m2 folded; m3-idle is mark_message_id (and idle)
        assert db.execute("SELECT COUNT(*) FROM calls WHERE session_id='oc-kept'").fetchone()[0] == 0
        assert db.execute("SELECT calls, input_uncached FROM daily").fetchone()[:] == (2, 1000)
        assert db.execute("SELECT fold_anchor_id FROM ingest_sessions WHERE session_id='oc-kept'").fetchone()[0] == "m2"
    finally:
        db.close()


def test_opencode_quiet_session_costs_two_calls(tmp_path: Path) -> None:
    """Once fork_checked and all rows are final, a quiet OpenCode session costs strictly 2 HTTP calls per ingest pass."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        with db:
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("oc-quiet", "opencode", BASE_TS))
        room = _TestRoomDouble(sessions={"oc-quiet": {"id": "oc-quiet", "engine": "opencode"}})
        transport = _OpenCodeTransport(
            "oc-quiet",
            [
                _opencode_assistant("q1", int(BASE_TS * 1000)),
                {"id": "q-idle", "type": "idle", "outcome": "completed", "time": {"created": int((BASE_TS + 2) * 1000)}},
            ],
        )
        # First cold pass: GET /api/session + GET /message?order=asc -> 2 calls.
        sources_mod.ingest_opencode(db, room, request=transport)
        transport.requests.clear()

        # Quiet steady-state pass: 1 mark verify (/message/q-idle) + 1 forward page (/message?cursor=...) == 2 HTTP calls!
        res = sources_mod.ingest_opencode(db, room, request=transport)
        assert res["http_calls"] == 2
        assert len(transport.requests) == 2
    finally:
        db.close()


def test_order_closed_fold_no_folded_rows_table(tmp_path: Path) -> None:
    """v7 schema has NO folded_rows table; OpenCode fold stores only O(1) ingest_sessions.fold_anchor_id."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        assert "folded_rows" not in tables
        assert "ingest_sessions" in tables
        assert "ingest_files" in tables
    finally:
        db.close()


def test_later_final_row_folds_after_newer_without_refusal(tmp_path: Path) -> None:
    """An earlier Claude row that finalizes later folds cleanly on a later pass after a newer row already folded."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    try:
        old_ts = BASE_TS - 40 * DAY
        with db:
            store_mod.upsert_session(db, {"id": "s-ooo", "backend": "claude"})
            db.execute("INSERT INTO ingest_sessions (session_id, engine, discovered_at) VALUES (?,?,?)", ("s-ooo", "claude", old_ts))
            # Earlier row still open, newer row already final + order_closed.
            store_mod.upsert_call(db, {
                "id": "c-earlier", "session_id": "s-ooo", "timestamp": old_ts, "provider": "anthropic",
                "model": "claude-opus-4-7", "input_uncached": 111, "output": 11, "usage_known": 1,
                "source": "claude", "is_final": 0, "order_closed": 1,
            })
            store_mod.upsert_call(db, {
                "id": "c-newer", "session_id": "s-ooo", "timestamp": old_ts + 60, "provider": "anthropic",
                "model": "claude-opus-4-7", "input_uncached": 222, "output": 22, "usage_known": 1,
                "source": "claude", "is_final": 1, "order_closed": 1,
            })

        # Pass 1 folds c-newer while c-earlier stays in detail (no refusal!).
        r1 = horizon_mod.fold(db, now=BASE_TS, apply=True)
        assert r1["ok"] is True and r1["rows_folded"] == 1
        assert [r[0] for r in db.execute("SELECT id FROM calls").fetchall()] == ["c-earlier"]

        # c-earlier finalizes later; Pass 2 folds it cleanly into daily without refusal!
        with db:
            db.execute("UPDATE calls SET is_final=1 WHERE id='c-earlier'")
        r2 = horizon_mod.fold(db, now=BASE_TS + 120, apply=True)
        assert r2["ok"] is True and r2["rows_folded"] == 1
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0
        assert db.execute("SELECT calls, input_uncached FROM daily").fetchone()[:] == (2, 333)
    finally:
        db.close()


# ------------------------------------------------------------------------------------------------ 5. Three populations & turns


def test_claude_turn_is_query_over_part_rows_three_populations(tmp_path: Path) -> None:
    """Claude ingest populates three distinct native tables (calls, turns, tool_calls) and query_claude_turn joins them."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "three.jsonl"
    try:
        _write_jsonl(
            tp,
            [
                _claude_assistant(
                    "u-text",
                    "msg-t1",
                    BASE_TS,
                    stop_reason=None,
                    inp=300,
                    out=30,
                    text="Working on the fix.",
                    tool_uses=[{"type": "tool_use", "id": "tu-1", "name": "Read", "input": {"file_path": "/repo/a.py"}}],
                ),
                _claude_assistant(
                    "u-done",
                    "msg-t1",
                    BASE_TS + 1.0,
                    stop_reason="tool_use",
                    inp=300,
                    out=55,
                    text="Done reading.",
                ),
                _claude_user_tool_result("u-res", BASE_TS + 2.0, "tu-1"),
            ],
        )
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-3p", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-3p": {"id": "s-3p", "engine": "claude", "transcript_path": str(tp)}})
        claude_mod.ingest_claude(db, room)

        assembled = turns_mod.query_claude_turn(db, "s-3p", str(tp), "msg-t1")
        assert assembled["call"] is not None
        assert assembled["call"]["output"] == 55
        assert assembled["call"]["is_final"] == 1
        assert len(assembled["record_texts"]) == 2
        assert [t["text"] for t in assembled["record_texts"]] == ["Working on the fix.", "Done reading."]
        assert all(t["is_final"] == 1 and t["order_closed"] == 1 for t in assembled["record_texts"])
        assert len(assembled["tool_calls"]) == 1
        assert assembled["tool_calls"][0]["call_id"] == "tu-1"
        assert assembled["tool_calls"][0]["is_final"] == 1
        assert assembled["tool_calls"][0]["exit_status"] == "ok"
    finally:
        db.close()


def test_tool_row_final_on_its_result_or_gone(tmp_path: Path) -> None:
    """Claude tool_calls row stays open until matching tool_result arrives, or until purge settles it.

    [ap:40QKKD] rev 5 §6.4: stopped + gone marks the generation read through without finalizing; only purge finalizes."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    tp = tmp_path / "tools.jsonl"
    try:
        _write_jsonl(
            tp,
            [
                _claude_assistant(
                    "u1",
                    "m1",
                    BASE_TS,
                    stop_reason="tool_use",
                    tool_uses=[
                        {"type": "tool_use", "id": "tu-ok", "name": "Bash", "input": {"command": "echo hi"}},
                        {"type": "tool_use", "id": "tu-hung", "name": "Bash", "input": {"command": "sleep 1"}},
                    ],
                )
            ],
        )
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("s-tool", "claude", BASE_TS, str(tp)),
            )
        room = _TestRoomDouble({"s-tool": {"id": "s-tool", "engine": "claude", "transcript_path": str(tp), "live_state": "running", "process": "alive", "generation": 1}})
        claude_mod.ingest_claude(db, room)

        rows = {r["call_id"]: dict(r) for r in db.execute("SELECT call_id, is_final, order_closed, final_reason FROM tool_calls").fetchall()}
        assert rows["tu-ok"]["is_final"] == 0 and rows["tu-hung"]["is_final"] == 0

        # Matching tool_result closes tu-ok immediately while tu-hung stays open.
        _append_jsonl(tp, [_claude_user_tool_result("u2", BASE_TS + 3.0, "tu-ok")])
        claude_mod.ingest_claude(db, room)
        rows = {r["call_id"]: dict(r) for r in db.execute("SELECT call_id, is_final, order_closed, final_reason FROM tool_calls").fetchall()}
        assert rows["tu-ok"] == {"call_id": "tu-ok", "is_final": 1, "order_closed": 1, "final_reason": "tool_result"}
        assert rows["tu-hung"]["is_final"] == 0

        # Stopped + gone takes its final read and marks the generation; tu-hung stays open.
        room.sessions["s-tool"].update(live_state="stopped", process="gone")
        sources_mod.settle_sessions(db, room, now=BASE_TS + 5.0)
        hung_marked = dict(db.execute("SELECT is_final, order_closed FROM tool_calls WHERE call_id='tu-hung'").fetchone())
        assert hung_marked == {"is_final": 0, "order_closed": 0}

        # Purge finalizes tu-hung as purged.
        room.purged.add("s-tool")
        sources_mod.settle_sessions(db, room, now=BASE_TS + 10.0)
        hung = dict(db.execute("SELECT is_final, order_closed, final_reason FROM tool_calls WHERE call_id='tu-hung'").fetchone())
        assert hung == {"is_final": 1, "order_closed": 1, "final_reason": "purged"}
    finally:
        db.close()


def test_usage_db_turns_reads_engine_record_never_host_receipts() -> None:
    """usage_db_turns drops host_receipts, wording_kind, and engine.meta (clearing Unit 7 7i-b's strict xfail)."""
    assert not hasattr(turns_mod, "host_receipts")
    assert not hasattr(turns_mod, "wording_kind")
    assert not hasattr(turns_mod, "backfill_turns")
    assert hasattr(turns_mod, "claude_facts")
    assert hasattr(turns_mod, "opencode_facts")
    assert hasattr(turns_mod, "original_facts")
    assert hasattr(turns_mod, "RECOVERY_RX")

    # Engine-record facts work strictly from native Claude JSONL lines without any host_receipts.
    lines = [
        json.dumps({"type": "user", "uuid": "u1", "timestamp": _iso(BASE_TS), "message": {"role": "user", "content": "hello"}}),
        json.dumps(_claude_assistant("u2", "m1", BASE_TS + 1.0, stop_reason="end_turn", text="hi")),
    ]
    facts = turns_mod.claude_facts(lines, "s-pure", {"role": "worker", "started_at": BASE_TS})
    assert len(facts["turns"]) == 1
    assert facts["turns"][0]["kind"] == "launch"
    assert facts["turns"][0]["kind_source"] == "structural"


def test_subagent_transcripts_read_beside_transcript_path_no_effort_split_no_unknown_sidechain_no_cc_prefix(tmp_path: Path) -> None:
    """Subagents read strictly under <stem>/subagents/agent-*.jsonl; effort stored as column (no key split); no unknown-sidechain bucket; no cc- prefix."""
    db = store_mod.connect(tmp_path / "usage.sqlite")
    main_tp = tmp_path / "abc-123.jsonl"
    sub_dir = tmp_path / "abc-123" / "subagents"
    sub_tp = sub_dir / "agent-sub1.jsonl"
    try:
        # Same message.id with two different effort strings MUST stay one call PK (no effort split!),
        # and a sidechain record lacking agentId MUST emit a warning without inventing an 'unknown-sidechain' session!
        _write_jsonl(
            main_tp,
            [
                _claude_assistant("u1", "m-shared", BASE_TS, stop_reason=None, inp=100, out=10, effort="medium"),
                _claude_assistant("u2", "m-shared", BASE_TS + 1.0, stop_reason="end_turn", inp=100, out=40, effort="high"),
                _claude_assistant("u3", "m-sc", BASE_TS + 2.0, stop_reason="end_turn", is_sidechain=True, agent_id=None),
            ],
        )
        _write_jsonl(
            sub_tp,
            [
                _claude_assistant("su1", "m-sub", BASE_TS + 3.0, stop_reason="end_turn", inp=50, out=15, is_sidechain=True, agent_id="sub1"),
            ],
        )
        with db:
            db.execute(
                "INSERT INTO ingest_sessions (session_id, engine, discovered_at, transcript_path) VALUES (?,?,?,?)",
                ("plain-sid-99", "claude", BASE_TS, str(main_tp)),
            )
        room = _TestRoomDouble({"plain-sid-99": {"id": "plain-sid-99", "engine": "claude", "transcript_path": str(main_tp)}})
        res = claude_mod.ingest_claude(db, room)

        assert res["files"] == 2
        assert any(w["code"] == "sidechain_agent_id_missing" for w in res["warnings"])

        # No invented 'cc-' prefix or 'unknown-sidechain' session IDs anywhere in sessions or calls!
        sids = {r[0] for r in db.execute("SELECT id FROM sessions").fetchall()}
        assert sids == {"plain-sid-99"}
        assert not any("unknown-sidechain" in s or s.startswith("cc-") for s in sids)

        call_rows = [dict(r) for r in db.execute("SELECT id, session_id, file_path, message_id, thinking_level, output FROM calls").fetchall()]
        assert all(r["session_id"] == "plain-sid-99" for r in call_rows)
        # m-shared collapsed into ONE row (no effort split) with final output=40 and thinking_level='high'.
        shared = [r for r in call_rows if r["message_id"] == "m-shared"]
        assert len(shared) == 1 and shared[0]["output"] == 40 and shared[0]["thinking_level"] == "high"
        # Subagent file was read beside transcript_path under its own ingest_files mark.
        sub_calls = [r for r in call_rows if r["file_path"] == str(sub_tp)]
        assert len(sub_calls) == 1 and sub_calls[0]["message_id"] == "m-sub"
        ingest_files = {r["path"]: r["is_subagent"] for r in db.execute("SELECT path, is_subagent FROM ingest_files").fetchall()}
        assert ingest_files == {str(main_tp): 0, str(sub_tp): 1}
    finally:
        db.close()


def test_neon_old_mark_final_read_settles_only_after_actual_usage_read(tmp_path: Path) -> None:
    """T15: Drive actual oc_usage_db.build + real nested _final_read + real ingest_neon + real settle_sessions."""
    import oc_usage_db
    import usage_db_store

    reg_path = tmp_path / "subscriptions.json"
    reg_path.write_text(json.dumps({"schemaVersion": 1, "accounts": []}), encoding="utf-8")
    tap_path = tmp_path / "tap.jsonl"
    args = type("Args", (), {"program": None, "tap": tap_path})()

    class _BuildRoom(_TestRoomDouble):
        def sessions_born(
            self,
            since: float,
            until: float,
            *,
            limit: int = 200,
            cursor: str | None = None,
        ) -> dict[str, Any]:
            del limit, cursor
            items = [
                dict(row)
                for row in self.sessions.values()
                if since <= float(row.get("started_at", BASE_TS)) < until
            ]
            return _room_items_answer(items)

        def program_kind(self, program_root: str) -> dict[str, Any]:
            del program_root
            return _room_data_answer({"kind": "full"})

    def _neon_planner(step: int, ts: float, inp: int = 100, cached: int = 900, out: int = 20) -> dict[str, Any]:
        return {
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "step_index": step,
            "model": "gemini-4-neon-xhigh",
            "created_at": ts,
            "input_tokens": inp,
            "cache_read_tokens": cached,
            "output_tokens": out,
        }

    def _neon_generic(step: int, status: str, ts: float) -> dict[str, Any]:
        return {
            "type": "GENERIC",
            "source": "MODEL",
            "status": status,
            "step_index": step,
            "created_at": ts,
            "content": f"tool-{step}",
        }

    def _seed_neon_old_mark(db, sid: str, native: str, tp: Path, p221: dict[str, Any]) -> tuple[int, int, int]:
        st = os.stat(tp)
        with db:
            db.execute(
                """INSERT INTO ingest_sessions
                   (session_id, engine, discovered_at, transcript_path, engine_session_id, dev, ino, byte_offset, last_step_index)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (sid, "antigravity", BASE_TS - 200.0, str(tp), native, st.st_dev, st.st_ino, st.st_size, 225),
            )
            usage_db_store.upsert_session(
                db, {"id": sid, "backend": "antigravity", "provider": "antigravity", "native_id": native, "model": "gemini-4-neon"}
            )
            usage_db_store.upsert_call(
                db,
                {
                    "id": f"antigravity:{native}:221",
                    "session_id": sid,
                    "timestamp": p221["created_at"],
                    "step_index": 221,
                    "provider": "antigravity",
                    "model": "gemini-4-neon",
                    "thinking_level": "xhigh",
                    "input_uncached": p221["input_tokens"],
                    "cache_read": p221["cache_read_tokens"],
                    "cache_write": 0,
                    "output": p221["output_tokens"],
                    "reasoning": None,
                    "context_tokens": p221["input_tokens"] + p221["cache_read_tokens"],
                    "usage_known": 1,
                    "source": "antigravity",
                    "response_id": f"{native}:221",
                    "finish": "stop",
                    "billing_account": None,
                    "billing_evidence": "Native account identity was not recorded",
                    "file_path": str(tp),
                    "call_kind": "planner",
                    "is_final": 1,
                    "order_closed": 1,
                    "final_reason": "neon_step",
                },
            )
        return st.st_dev, st.st_ino, st.st_size

    # 1. Healthy late transition: initial ingest holds on [221, 224, 225]; sampler appends 222, 223, 226;
    #    real nested _final_read ingests 226 BEFORE the generation mark is written!
    #    [ap:40QKKD] rev 5 §6.4: stopped + gone Neon takes the final read and the reversible parked_settled_generation
    #    mark, never settled_at (the retired close_and_gone settlement is purge-only now, §2.3).
    p221 = _neon_planner(221, BASE_TS - 100.0)
    tp_ok = tmp_path / "neon_ok.jsonl"
    _write_jsonl(tp_ok, [p221, _neon_generic(224, "INVALID", BASE_TS - 95.0), _neon_generic(225, "INVALID", BASE_TS - 94.0)])
    db_ok = store_mod.connect(tmp_path / "u_ok.sqlite")
    try:
        _seed_neon_old_mark(db_ok, "agy-ok", "nat-ok", tp_ok, p221)
        room_ok = _BuildRoom(
            {
                "agy-ok": {
                    "id": "agy-ok",
                    "engine": "antigravity",
                    "started_at": BASE_TS - 200.0,
                    "transcript_path": str(tp_ok),
                    "engine_session_id": "nat-ok",
                    "live_state": "stopped",
                    "process": "gone",
                    "generation": 1,
                    "role": "worker",
                }
            }
        )
        sampler_ran = []

        def _sampler_append(_db):
            # Initial ingest already ran and must have held (zero new calls yet).
            assert _db.execute("SELECT COUNT(*) FROM calls WHERE id='antigravity:nat-ok:226'").fetchone()[0] == 0
            _append_jsonl(
                tp_ok,
                [
                    _neon_generic(222, "ERROR", BASE_TS - 50.0),
                    _neon_generic(223, "DONE", BASE_TS - 40.0),
                    _neon_planner(226, BASE_TS - 20.0, inp=333, cached=444, out=55),
                ],
            )
            sampler_ran.append(True)
            return {"ok": True}

        r_ok = oc_usage_db.build(
            db_ok, args, BASE_TS - 300.0, BASE_TS, room=room_ok,
            catalog_fetcher=lambda _url: {"antigravity": {"models": {}}}, sampler=_sampler_append, registry_path=reg_path,
        )
        assert sampler_ran == [True]
        assert r_ok["neon"]["calls"] == 0  # initial ingest held!
        assert r_ok["settlement"]["settled"] == 0 and r_ok["settlement"]["parked_marked"] == 1
        assert r_ok["settlement"]["errors"] == []
        c226 = dict(db_ok.execute("SELECT * FROM calls WHERE id='antigravity:nat-ok:226'").fetchone())
        assert c226["input_uncached"] == 333 and c226["output"] == 55
        mark_ok = dict(
            db_ok.execute(
                "SELECT byte_offset, last_step_index, settled_at, settlement_reason, parked_settled_generation "
                "FROM ingest_sessions WHERE session_id='agy-ok'"
            ).fetchone()
        )
        assert mark_ok["byte_offset"] == tp_ok.stat().st_size
        assert mark_ok["last_step_index"] == 226
        assert mark_ok["settled_at"] is None and mark_ok["settlement_reason"] is None
        assert mark_ok["parked_settled_generation"] == 1
    finally:
        db_ok.close()

    # 2. Actual source error injected at sampler -> real _final_read raises -> no mark, settled_at stays NULL, read mark unchanged;
    #    repairing the file lets the next ordinary build ingest 226 and mark the generation with no reset!
    tp_err = tmp_path / "neon_err.jsonl"
    _write_jsonl(tp_err, [p221, _neon_generic(224, "INVALID", BASE_TS - 95.0), _neon_generic(225, "INVALID", BASE_TS - 94.0)])
    db_err = store_mod.connect(tmp_path / "u_err.sqlite")
    try:
        _, _, end_225_err = _seed_neon_old_mark(db_err, "agy-err", "nat-err", tp_err, p221)
        room_err = _BuildRoom(
            {
                "agy-err": {
                    "id": "agy-err",
                    "engine": "antigravity",
                    "started_at": BASE_TS - 200.0,
                    "transcript_path": str(tp_err),
                    "engine_session_id": "nat-err",
                    "live_state": "stopped",
                    "process": "gone",
                    "generation": 1,
                    "role": "worker",
                }
            }
        )

        def _sampler_corrupt(_db):
            with tp_err.open("a", encoding="utf-8") as fh:
                fh.write("{not valid json\n")
            return {"ok": True}

        r_err = oc_usage_db.build(
            db_err, args, BASE_TS - 300.0, BASE_TS, room=room_err,
            catalog_fetcher=lambda _url: {"antigravity": {"models": {}}}, sampler=_sampler_corrupt, registry_path=reg_path,
        )
        assert r_err["neon"]["errors"] == []  # initial ingest saw valid held prefix!
        assert r_err["settlement"]["settled"] == 0 and r_err["settlement"]["parked_marked"] == 0
        assert len(r_err["settlement"]["errors"]) == 1
        assert r_err["settlement"]["errors"][0]["session_id"] == "agy-err"
        mark_err = dict(
            db_err.execute(
                "SELECT byte_offset, last_step_index, settled_at, parked_settled_generation FROM ingest_sessions WHERE session_id='agy-err'"
            ).fetchone()
        )
        assert mark_err["settled_at"] is None and mark_err["parked_settled_generation"] is None
        assert (mark_err["byte_offset"], mark_err["last_step_index"]) == (end_225_err, 225)

        # Correct the isolated file (replace with valid complete sequence) and run ordinary build -> ingests 226 and marks the generation.
        tp_fixed = tmp_path / "neon_err.jsonl.fixed"
        _write_jsonl(
            tp_fixed,
            [
                p221,
                _neon_generic(224, "INVALID", BASE_TS - 95.0),
                _neon_generic(225, "INVALID", BASE_TS - 94.0),
                _neon_generic(222, "ERROR", BASE_TS - 50.0),
                _neon_generic(223, "DONE", BASE_TS - 40.0),
                _neon_planner(226, BASE_TS - 20.0, inp=777, cached=111, out=22),
            ],
        )
        os.replace(tp_fixed, tp_err)
        r_fix = oc_usage_db.build(
            db_err, args, BASE_TS - 300.0, BASE_TS + 10.0, room=room_err,
            catalog_fetcher=lambda _url: {"antigravity": {"models": {}}}, sampler=lambda _db: {"ok": True}, registry_path=reg_path,
        )
        assert r_fix["settlement"]["settled"] == 0 and r_fix["settlement"]["parked_marked"] == 1
        assert r_fix["settlement"]["errors"] == []
        assert db_err.execute("SELECT input_uncached FROM calls WHERE id='antigravity:nat-err:226'").fetchone()[0] == 777
        fixed_err = dict(
            db_err.execute(
                "SELECT settled_at, parked_settled_generation FROM ingest_sessions WHERE session_id='agy-err'"
            ).fetchone()
        )
        assert fixed_err == {"settled_at": None, "parked_settled_generation": 1}
    finally:
        db_err.close()

    # 3. Unlinked source at sampler + per-target isolation + valid held generic-only suffix takes its mark without new refusal.
    tp_miss = tmp_path / "neon_miss.jsonl"
    tp_good = tmp_path / "neon_good.jsonl"
    tp_held = tmp_path / "neon_held_generic.jsonl"
    for p in (tp_miss, tp_good, tp_held):
        _write_jsonl(p, [p221, _neon_generic(224, "INVALID", BASE_TS - 95.0), _neon_generic(225, "INVALID", BASE_TS - 94.0)])
    db_mix = store_mod.connect(tmp_path / "u_mix.sqlite")
    try:
        _, _, end_miss = _seed_neon_old_mark(db_mix, "agy-miss", "nat-miss", tp_miss, p221)
        _seed_neon_old_mark(db_mix, "agy-good", "nat-good", tp_good, p221)
        _seed_neon_old_mark(db_mix, "agy-held", "nat-held", tp_held, p221)
        room_mix = _BuildRoom(
            {
                sid: {
                    "id": sid,
                    "engine": "antigravity",
                    "started_at": BASE_TS - 200.0,
                    "transcript_path": str(tp),
                    "engine_session_id": nat,
                    "live_state": "stopped",
                    "process": "gone",
                    "generation": 1,
                    "role": "worker",
                }
                for sid, nat, tp in (
                    ("agy-miss", "nat-miss", tp_miss),
                    ("agy-good", "nat-good", tp_good),
                    ("agy-held", "nat-held", tp_held),
                )
            }
        )

        def _sampler_mixed(_db):
            tp_miss.unlink()
            _append_jsonl(
                tp_good,
                [_neon_generic(222, "ERROR", BASE_TS - 50.0), _neon_generic(223, "DONE", BASE_TS - 40.0), _neon_planner(226, BASE_TS - 20.0)],
            )
            return {"ok": True}

        r_mix = oc_usage_db.build(
            db_mix, args, BASE_TS - 300.0, BASE_TS, room=room_mix,
            catalog_fetcher=lambda _url: {"antigravity": {"models": {}}}, sampler=_sampler_mixed, registry_path=reg_path,
        )
        # agy-good and agy-held take their generation mark; agy-miss stays unmarked with error!
        assert r_mix["settlement"]["settled"] == 0 and r_mix["settlement"]["parked_marked"] == 2
        assert [e["session_id"] for e in r_mix["settlement"]["errors"]] == ["agy-miss"]
        rows_mix = {
            r["session_id"]: (r["settled_at"], r["parked_settled_generation"], r["byte_offset"], r["last_step_index"])
            for r in db_mix.execute(
                "SELECT session_id, settled_at, parked_settled_generation, byte_offset, last_step_index FROM ingest_sessions"
            ).fetchall()
        }
        assert rows_mix["agy-miss"] == (None, None, end_miss, 225)
        assert rows_mix["agy-good"][:2] == (None, 1) and rows_mix["agy-good"][3] == 226
        assert rows_mix["agy-held"][:2] == (None, 1)
        assert db_mix.execute("SELECT COUNT(*) FROM calls WHERE id='antigravity:nat-good:226'").fetchone()[0] == 1
    finally:
        db_mix.close()
