"""CLI and App tests for Unit 9 (9b + 9g): Room-only transcript path, explicit historical selection,
note_context single-source read, Claude usage + subagents, running/accounts, starred, peek, and session_display.

All fixtures use tmp_path / in-memory Room doubles; zero live stores or home directories touched.
"""
from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timezone
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import sys
import zlib

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = REPO / "scripts"
PANE = REPO / "transcription-pane"
for _path in (str(PANE), str(SCRIPTS_DIR)):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import claude_reader  # noqa: E402
import claude_records  # noqa: E402
import history_archive  # noqa: E402
import note_context  # noqa: E402
import oc_claude_usage  # noqa: E402
import oc_claude_view  # noqa: E402
import oc_peek  # noqa: E402
import oc_running  # noqa: E402
import oc_running_accounts  # noqa: E402
import oc_starred  # noqa: E402
import session_display  # noqa: E402

UUID = "5d4e3f20-aaaa-4bbb-8ccc-9ddd0eeeff00"
KEY = "claude:cc-" + UUID


class _FakeRoom:
    def __init__(
        self,
        *,
        sessions: dict[str, dict] | None = None,
        programs: dict[str, dict] | None = None,
        marks: list[dict] | None = None,
    ):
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
            return {
                "ok": False,
                "data": {"matches": [h["id"] for h in hits]},
                "error": {"code": "ambiguous_prefix", "message": "ambiguous"},
            }
        return {"ok": True, "data": dict(hits[0])}

    # [ap:40QKKD] rev 5 §2.1/§2.2: Room.open_sessions deleted; Room.running_sessions filters live_state == 'running'.
    def running_sessions(
        self, *, engine=None, role=None, parent=None, socket=None, program=None, live: bool = True
    ) -> dict:
        del live
        items = []
        for sid, row in sorted(self._sessions.items()):
            if row.get("live_state") != "running":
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

    def sessions_born(self, since, until, *, role=None, engine=None, limit=200, cursor=None) -> dict:
        del limit, cursor
        items = [
            dict(row)
            for _, row in sorted(self._sessions.items())
            if since <= (row.get("started_at") or 0) <= until
            and (role is None or row.get("role") == role)
            and (engine is None or row.get("engine") == engine)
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


def _make_history_db(
    tmp_path: Path, rows: list[tuple[str, str, str, list[dict]]]
) -> tuple[sqlite3.Connection, object]:
    import oc_history as history

    tmp_path.mkdir(parents=True, exist_ok=True)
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


def _write_app_transcript(tmp_path: Path, rows: list[dict], name: str = UUID + ".jsonl") -> Path:
    folder = tmp_path / "projects" / "-some-cwd"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _app_rows(text: str = "the recorded words") -> list[dict]:
    return [
        {
            "type": "user",
            "uuid": "u-1",
            "parentUuid": None,
            "sessionId": UUID,
            "timestamp": "2026-12-15T12:00:00Z",
            "version": "2.1.300",
            "message": {"role": "user", "content": text},
        },
    ]


def _app_facts(path) -> dict:
    return {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": str(path), "copy": "live"}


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
                "live_state": "running",  # [ap:40QKKD] rev 5 §2.1/§2.2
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


def test_claude_reader_uses_room_transcript_path_no_cwd_guess(tmp_path: Path) -> None:
    """Two same-named transcripts: the recorded path decides, and a cwd hint is never used to find one."""
    recorded = _write_app_transcript(tmp_path / "recorded", _app_rows("from the recorded path"))
    _write_app_transcript(tmp_path / "other", _app_rows("from some other folder"))
    facts = {**_app_facts(recorded), "cwd": str(tmp_path / "other")}
    page = claude_reader.ClaudeReader().events(facts)
    assert [row["text"] for row in page["events"]] == ["from the recorded path"]
    source = (PANE / "claude_reader.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "scandir"]
    for banned in (".claude/projects", "st_mtime", ".glob("):
        assert banned not in source, banned
    assert "cwd" not in claude_reader.recorded_session(
        {"id": "cc-x", "engine_session_id": UUID, "transcript_path": str(recorded), "copy": "live"}
    )


def _assert_cli_missing_transcript_path() -> None:
    room = _FakeRoom(
        sessions={
            "cc-22222222-2222-3333-4444-555555555555": {
                "id": "cc-22222222-2222-3333-4444-555555555555",
                "engine": "claude",
                "role": "worker",
                "transcript_path": None,
                "live_state": "running",  # [ap:40QKKD] rev 5 §2.1/§2.2
            }
        }
    )
    with pytest.raises(claude_records.CopyUnavailableError) as exc:
        oc_claude_view.conversation("cc-22222222-2222-3333-4444-555555555555", room=room)
    assert exc.value.code == "copy_unavailable"


def _assert_app_missing_transcript_path() -> None:
    facts = {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": None, "copy": "live"}
    with pytest.raises(claude_records.CopyUnavailableError) as exc:
        claude_reader.ClaudeReader().events(facts)
    assert exc.value.code == "copy_unavailable"


def test_missing_transcript_path_returns_copy_unavailable() -> None:
    _assert_cli_missing_transcript_path()
    _assert_app_missing_transcript_path()


def _assert_cli_closed_precutover_session(tmp_path: Path) -> None:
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
                    # [ap:40QKKD] rev 5 §2.1/§2.2: _is_historical_room_row checks live_state=='stopped', not retired close_requested_at.
                    "live_state": "stopped",
                }
            }
        )
        res = oc_claude_view.conversation(sid, room=room, _history=con, _settings=settings)
        assert res["copy"] == "historical"
        assert "historical copy" in res["label"]
        assert res["messages"][0]["text"] == "archived hello"
    finally:
        con.close()


def _assert_app_closed_precutover_session(tmp_path: Path) -> None:
    # [ap:40QKKD] rev 5 §2.1/§2.2: select_copy checks live_state=='stopped' instead of retired close_requested_at.
    decision = history_archive.select_copy(KEY, {"transcript_path": None, "live_state": "stopped"})
    assert decision["copy"] == "historical"
    assert "stopped" in decision["reason"]
    # Every History answer is the closed, labelled copy field; no live-shaped page carries it.
    assert history_archive._answer("complete")["copy"] == "historical"
    live = claude_reader.ClaudeReader().events(_app_facts(_write_app_transcript(tmp_path, _app_rows())))
    assert live["copy"] == "live"


def test_closed_precutover_session_reads_labelled_historical_copy(tmp_path: Path) -> None:
    _assert_cli_closed_precutover_session(tmp_path / "cli")
    _assert_app_closed_precutover_session(tmp_path / "app")


def _assert_cli_live_read_error(tmp_path: Path) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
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
                    "live_state": "running",  # [ap:40QKKD] rev 5 §2.1/§2.2
                }
            }
        )
        with pytest.raises(claude_records.ClaudeReadError) as exc:
            oc_claude_view.conversation(sid, room=room, _history=con, _settings=settings)
        assert exc.value.code == "read_failed"
    finally:
        con.close()


def _assert_app_live_read_error(tmp_path: Path) -> None:
    broken = _write_app_transcript(tmp_path, _app_rows())
    broken.write_text('{"type": "user", "uuid": "u-1"}\nnot json at all\n', encoding="utf-8")
    with pytest.raises(claude_records.ClaudeReadError) as exc:
        claude_reader.ClaudeReader().events(_app_facts(broken))
    assert exc.value.code == "read_failed"
    assert str(broken) in str(exc.value) and exc.value.line == 2
    # The recorded facts still say live: the failure was not allowed to change the source ([ap:40QKKD] rev 5 §2.1/§2.2).
    assert history_archive.select_copy(KEY, {"transcript_path": str(broken), "live_state": "running"})["copy"] == "live"


def test_live_read_error_fails_by_name_not_history(tmp_path: Path) -> None:
    _assert_cli_live_read_error(tmp_path / "cli")
    _assert_app_live_read_error(tmp_path / "app")


def _assert_cli_unrowed_id_with_history_record(tmp_path: Path) -> None:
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
            oc_claude_view.conversation(
                "cc-99999999-2222-3333-4444-555555555555", room=room, _history=con, _settings=settings
            )
    finally:
        con.close()


def _assert_app_unrowed_id_with_history_record() -> None:
    decision = history_archive.select_copy(KEY, None, exists=lambda key: key == KEY)
    assert decision["copy"] == "historical" and "History record" in decision["reason"]
    with pytest.raises(claude_reader.ReaderError) as exc:
        history_archive.select_copy(KEY, None, exists=lambda key: False)
    assert exc.value.code == 404 and exc.value.status == "no_session_row"


def test_unrowed_id_with_history_record_reads_labelled_copy(tmp_path: Path) -> None:
    _assert_cli_unrowed_id_with_history_record(tmp_path / "cli")
    _assert_app_unrowed_id_with_history_record()


def test_note_context_one_source_no_candidate_loop(tmp_path: Path) -> None:
    assert "candidates" not in inspect.signature(note_context.build).parameters
    assert "candidates" not in inspect.signature(note_context.session).parameters
    facts = _app_facts(_write_app_transcript(tmp_path, _app_rows("a note's own conversation")))
    reader = claude_reader.ClaudeReader()

    def read_page(backend, address, start, cursor=None, file_epoch=None):
        return (
            reader.events(facts, cursor=cursor, from_seq=start)
            if cursor is None
            else reader.events(facts, cursor=cursor)
        )

    reply = note_context.session(("claude", ["cc-" + UUID]), read_page, "whole", 50 * 1024)
    assert reply["copy"] == "live" and reply["unavailable"] is None
    assert reply["history"] == "[USER]\na note's own conversation"

    def failing(backend, address, start, cursor=None, file_epoch=None):
        raise claude_reader.ReaderError(502, "read-failure", "this copy could not be read")

    with pytest.raises(claude_reader.ReaderError) as exc:
        note_context.session(("claude", ["cc-" + UUID]), failing, "whole", 50 * 1024)
    assert exc.value.status == "read-failure"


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
                "live_state": "running",  # [ap:40QKKD] rev 5 §2.1/§2.2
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
                "live_state": "running",  # [ap:40QKKD] rev 5 §2.1/§2.2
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
