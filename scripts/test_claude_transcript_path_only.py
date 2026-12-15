"""CLI tests for Unit 9 9b C1: Room-only transcript path, explicit historical selection,
Claude usage + subagents, running/accounts, starred, peek, and session_display.

All fixtures use tmp_path / in-memory Room doubles; zero live stores or home directories touched.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import zlib

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import claude_records
import oc_claude_usage
import oc_claude_view
import oc_peek
import oc_running
import oc_running_accounts
import oc_starred
import session_display


class _FakeRoom:
    def __init__(self, *, sessions: dict[str, dict] | None = None, programs: dict[str, dict] | None = None, marks: list[dict] | None = None):
        self._sessions = dict(sessions or {})
        self._programs = dict(programs or {})
        self._marks = list(marks or [])

    def session(self, sid: str, *, live: bool = True) -> dict:
        del live
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": f"session not found: {sid}"}}
        return {"ok": True, "data": dict(row)}

    def session_by_prefix(self, prefix: str) -> dict:
        hits = [row for sid, row in sorted(self._sessions.items()) if sid.startswith(prefix)]
        if not hits:
            return {"ok": False, "error": {"code": "not_found", "message": "not found"}}
        if len(hits) > 1:
            return {"ok": False, "data": {"matches": [h["id"] for h in hits]}, "error": {"code": "ambiguous_prefix", "message": "ambiguous"}}
        return {"ok": True, "data": dict(hits[0])}

    def open_sessions(self, *, engine=None, role=None, parent=None, socket=None, program=None, live: bool = True) -> dict:
        del live
        items = []
        for sid, row in sorted(self._sessions.items()):
            if row.get("close_requested_at") is not None:
                continue
            if engine and row.get("engine") != engine:
                continue
            if role and row.get("role") != role:
                continue
            if parent and row.get("parent") != parent:
                continue
            if socket and row.get("socket") != socket:
                continue
            if program and row.get("program") != program:
                continue
            items.append(dict(row))
        return {"ok": True, "items": items}

    def sessions_born(self, since, until, *, limit=200, cursor=None) -> dict:
        del limit, cursor
        items = [
            dict(row)
            for _, row in sorted(self._sessions.items())
            if since <= (row.get("started_at") or 0) <= until
        ]
        return {"ok": True, "items": items, "has_more": False, "next_cursor": None}

    def program(self, handle: str, *, live: bool = True) -> dict:
        del live
        row = self._programs.get(handle)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": f"program not found: {handle}"}}
        return {"ok": True, "data": dict(row)}

    def programs(self, *, running: bool = False, limit: int = 100, cursor=None) -> dict:
        del limit, cursor
        items = [dict(r) for _, r in sorted(self._programs.items()) if (not running or r.get("shows") == "running")]
        return {"ok": True, "items": items, "has_more": False, "next_cursor": None}

    def marks(self, *, kind=None, subject_prefix=None, limit=200, cursor=None) -> dict:
        del limit, cursor
        items = [
            dict(m)
            for m in self._marks
            if (kind is None or m.get("kind") == kind)
            and (subject_prefix is None or str(m.get("subject") or "").startswith(subject_prefix))
        ]
        return {"ok": True, "items": items, "has_more": False, "next_cursor": None}


def _make_history_db(tmp_path: Path, rows: list[tuple[str, str, str, list[dict]]]) -> tuple[sqlite3.Connection, object]:
    import hashlib
    import oc_history as history

    db_path = tmp_path / "archive.sqlite3"
    con = history.open_archive(db_path, readonly=False)
    assert con is not None
    for key, backend, sid, turns in rows:
        payload = json.dumps(turns, separators=(",", ":")).encode("utf-8")
        body_sha = hashlib.sha256(payload).hexdigest()
        compressed = zlib.compress(payload)
        con.execute(
            "INSERT INTO sessions(key, unit_key, backend, id, native_uuid, kind, role, title, "
            "created_at, last_at, models_json, levels_json, turns, turn_facts_json, source_json, "
            "notes_json, raw_bytes, witness, body_sha256, body_bytes, archived_at, pruned_at, archive_version) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                "unit:test",
                backend,
                sid,
                sid.removeprefix("cc-").removeprefix("agy-"),
                "standalone",
                "manager",
                f"Title {sid}",
                1700000000000,
                1700000010000,
                "[]",
                "[]",
                len(turns),
                "{}",
                "{}",
                "{}",
                len(payload),
                "w-test",
                body_sha,
                len(compressed),
                1700000020000,
                1700000030000,
                history.ARCHIVE_VERSION,
            ),
        )
        con.execute(
            "INSERT INTO bodies(key, codec, body) VALUES (?, ?, ?)",
            (key, "zlib-json", compressed),
        )
    con.commit()
    con.close()
    ro = history.open_archive(db_path, readonly=True)

    class _Settings:
        archive_path = db_path
        originals_dir = tmp_path / "originals"

    return ro, _Settings()


def _write_claude_jsonl(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    return path


def test_oc_claude_view_uses_room_transcript_path_no_scan(tmp_path: Path) -> None:
    tp = _write_claude_jsonl(
        tmp_path / "recorded" / "exact.jsonl",
        [
            {"type": "user", "uuid": "u1", "timestamp": "2026-12-15T10:00:00Z", "message": {"content": "hello room"}},
            {
                "type": "assistant",
                "uuid": "a1",
                "timestamp": "2026-12-15T10:00:02Z",
                "message": {
                    "id": "msg_1",
                    "model": "claude-opus-5-5",
                    "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "answered from exact path"}],
                },
            },
        ],
    )
    room = _FakeRoom(
        sessions={
            "cc-11111111-2222-3333-4444-555555555555": {
                "id": "cc-11111111-2222-3333-4444-555555555555",
                "engine": "claude",
                "role": "worker",
                "transcript_path": str(tp),
                "close_requested_at": None,
            }
        }
    )
    res = oc_claude_view.conversation("cc-11111111-2222-3333-4444-555555555555", room=room)
    assert res["copy"] == "live"
    assert len(res["messages"]) == 2
    assert res["messages"][1]["content"][0]["text"] == "answered from exact path"
    assert not hasattr(oc_claude_view, "transcript_path")
    assert not hasattr(oc_claude_view, "_record")
    assert not hasattr(oc_claude_view, "queued_message")


def test_missing_transcript_path_returns_copy_unavailable() -> None:
    room = _FakeRoom(
        sessions={
            "cc-22222222-2222-3333-4444-555555555555": {
                "id": "cc-22222222-2222-3333-4444-555555555555",
                "engine": "claude",
                "role": "worker",
                "transcript_path": None,
                "close_requested_at": None,
            }
        }
    )
    with pytest.raises(claude_records.CopyUnavailableError) as exc:
        oc_claude_view.conversation("cc-22222222-2222-3333-4444-555555555555", room=room)
    assert exc.value.code == "copy_unavailable"


def test_closed_precutover_session_reads_labelled_historical_copy(tmp_path: Path) -> None:
    sid = "cc-33333333-2222-3333-4444-555555555555"
    con, settings = _make_history_db(
        tmp_path,
        [(f"claude:{sid}", "claude", sid, [{"seq": 0, "role": "user", "ts": 1700000001000, "text": "archived hello"}])],
    )
    try:
        room = _FakeRoom(
            sessions={
                sid: {
                    "id": sid,
                    "engine": "claude",
                    "role": "manager",
                    "transcript_path": None,
                    "close_requested_at": 1700000005.0,
                }
            }
        )
        res = oc_claude_view.conversation(sid, room=room, _history=con, _settings=settings)
        assert res["copy"] == "historical"
        assert "historical copy" in res["label"]
        assert res["messages"][0]["text"] == "archived hello"
    finally:
        con.close()


def test_live_read_error_fails_by_name_not_history(tmp_path: Path) -> None:
    sid = "cc-44444444-2222-3333-4444-555555555555"
    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text("{not valid json\n", encoding="utf-8")
    con, settings = _make_history_db(
        tmp_path,
        [(f"claude:{sid}", "claude", sid, [{"seq": 0, "role": "user", "ts": 1700000001000, "text": "must not fall back"}])],
    )
    try:
        room = _FakeRoom(
            sessions={
                sid: {
                    "id": sid,
                    "engine": "claude",
                    "role": "worker",
                    "transcript_path": str(corrupt),
                    "close_requested_at": None,
                }
            }
        )
        with pytest.raises(claude_records.ClaudeReadError) as exc:
            oc_claude_view.conversation(sid, room=room, _history=con, _settings=settings)
        assert exc.value.code == "read_failed"
    finally:
        con.close()


def test_unrowed_id_with_history_record_reads_labelled_copy(tmp_path: Path) -> None:
    sid = "cc-55555555-2222-3333-4444-555555555555"
    con, settings = _make_history_db(
        tmp_path,
        [(f"claude:{sid}", "claude", sid, [{"seq": 0, "role": "assistant", "ts": 1700000002000, "text": "old manager reply"}])],
    )
    try:
        room = _FakeRoom(sessions={})
        res = oc_claude_view.conversation(sid, room=room, _history=con, _settings=settings)
        assert res["copy"] == "historical"
        assert "historical copy" in res["label"]
        assert res["messages"][0]["content"][0]["text"] == "old manager reply"

        with pytest.raises(oc_claude_view.NoSessionRowError):
            oc_claude_view.conversation("cc-99999999-2222-3333-4444-555555555555", room=room, _history=con, _settings=settings)
    finally:
        con.close()


def test_claude_usage_room_transcript_and_sibling_subagents(tmp_path: Path) -> None:
    main_tp = _write_claude_jsonl(
        tmp_path / "sess.jsonl",
        [
            {
                "type": "assistant",
                "uuid": "a1",
                "timestamp": "2026-12-15T12:00:00Z",
                "message": {
                    "id": "m1",
                    "model": "claude-opus-5-5",
                    "content": [{"type": "text", "text": "ok"}],
                    "usage": {
                        "cache_read_input_tokens": 100,
                        "cache_creation_input_tokens": 20,
                        "input_tokens": 10,
                        "output_tokens": 5,
                    },
                },
            }
        ],
    )
    sub_dir = tmp_path / "sess" / "subagents"
    _write_claude_jsonl(
        sub_dir / "agent-sub1.jsonl",
        [
            {
                "type": "assistant",
                "uuid": "sa1",
                "isSidechain": True,
                "agentId": "sub1",
                "timestamp": "2026-12-15T12:01:00Z",
                "message": {
                    "id": "m2",
                    "model": "claude-haiku-5-5",
                    "content": [{"type": "text", "text": "sub ok"}],
                    "usage": {
                        "cache_read_input_tokens": 50,
                        "cache_creation_input_tokens": 0,
                        "input_tokens": 10,
                        "output_tokens": 10,
                    },
                },
            }
        ],
    )
    # Deliberately omit .meta.json so it reports "label not known".
    report = oc_claude_usage.analyze(
        [
            {
                "id": "cc-mgr-1",
                "engine": "claude",
                "role": "manager",
                "login": None,
                "label": "Manager-Session-999",
                "transcript_path": str(main_tp),
            }
        ],
        datetime(2026, 12, 15, 11, 0, tzinfo=timezone.utc),
        datetime(2026, 12, 15, 13, 0, tzinfo=timezone.utc),
    )
    by_cat = {c["category"]: c for c in report["categories"]}
    assert by_cat["Manager sessions"]["total_tokens"] == 135
    assert by_cat["Manager native subagents"]["total_tokens"] == 70
    assert "not recorded" in report["by_login"]
    assert report["diagnostics"]["unreadable_agent_metadata"] == 1


def test_running_accounts_starred_peek_and_session_display() -> None:
    room = _FakeRoom(
        sessions={
            "cc-aaaa": {
                "id": "cc-aaaa",
                "engine": "claude",
                "role": "conductor",
                "program": "[ap:ABCDEF]",
                "shows": "running",
                "process": "alive",
                "login": "acct-a",
                "model": "anthropic/claude-opus-5-5",
                "label": "Conductor -001",
                "close_requested_at": None,
            },
            "agy-bbbb": {
                "id": "agy-bbbb",
                "engine": "antigravity",
                "role": "worker",
                "program": "[ap:ABCDEF]",
                "parent": "cc-aaaa",
                "shows": "prompt open",
                "process": "alive",
                "login": None,
                "model": "antigravity/gemini-4-neon",
                "label": "Worker B",
                "close_requested_at": None,
            },
        },
        programs={
            "[ap:ABCDEF]": {
                "id": "[ap:ABCDEF]",
                "title": "Demo Program",
                "kind": "full",
                "lifecycle": "open",
                "shows": "running",
                "paused_until": None,
                "stance": None,
                "lead": "cc-aaaa",
            }
        },
        marks=[{"subject": "program:[ap:ABCDEF]", "kind": "star", "set_at": 100.0}],
    )

    # oc_running + oc_running_accounts
    collected = asyncio.run(oc_running.collect_running(room=room))
    assert len(collected["sessions"]) == 2
    rendered = oc_running.render_running(collected["sessions"])
    assert "1 running · 1 prompt-open/waiting" in rendered
    env = oc_running_accounts.build_running_json(
        collected["sessions"],
        context={"chatgpt_active": None, "chatgpt_error": None, "plan_labels": {}, "labels_error": None},
    )
    by_sid = {r["sid"]: r for r in env["sessions"]}
    assert by_sid["cc-aaaa"]["pool"] == "claude:acct-a"
    assert by_sid["cc-aaaa"]["login"] == "acct-a"
    assert by_sid["agy-bbbb"]["pool"] is None
    assert by_sid["agy-bbbb"]["login"] == "not recorded"

    # oc_starred
    starred = oc_starred.collect_starred(room=room)
    active_group = next(g for g in starred["groups"] if g["key"] == "active")
    assert [p["core"] for p in active_group["programs"]] == ["ABCDEF"]

    # oc_peek Room.session_by_prefix
    targets = oc_peek._room_targets("agy-bb", room=room)
    assert [t["id"] for t in targets] == ["agy-bbbb"]

    # session_display pure Room formatting
    fmt = session_display.format_room_session(room._sessions["agy-bbbb"])
    assert fmt["engine"] == "antigravity"
    assert fmt["login"] == "not recorded"
    assert fmt["role"] == "worker"
