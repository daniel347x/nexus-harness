"""Targeted tests for the in-process Manager App v2 backend (manager-v2/).

Every test builds a private engine store under its own tmp_path (`OC_ENGINE_DIR`), a private
transcript under tmp_path, and a test-named handler double; nothing opens a live store, a live
transcript root, a live History archive or the live Manager Library. There is no V2 service to start:
the dispatcher is called directly, exactly as transcription-pane/server.py calls it.
"""
from __future__ import annotations

import importlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs

import pytest

V2_DIR = Path(__file__).resolve().parents[1]
REPO = V2_DIR.parent
for _path in (str(REPO), str(REPO / "scripts"), str(REPO / "transcription-pane")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

marks_bridge = importlib.import_module("manager-v2.marks_bridge")
reader = importlib.import_module("manager-v2.reader")

v2server = importlib.import_module("manager-v2.server")


# --------------------------------------------------------------------------- private stores


@pytest.fixture(autouse=True)
def private_engine(tmp_path, monkeypatch):
    """No test may open the live engine store or the live Manager Library."""
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    import engine.room
    monkeypatch.setattr(engine.room, "_read_opencode_active", lambda: None)
    monkeypatch.setattr(
        engine.room,
        "_read_opencode_live_state",
        lambda _sid, **_kw: {
            "idle_since": None,
            "tokens": None,
            "live_context": None,
            "last_turn_outcome": None,
        },
    )
    yield


def _engine_path():
    from engine.store import default_path

    return default_path()


def _ensure_store(*, cards: bool = False, marks: bool = True, desk: bool = False) -> None:
    from engine.mark import schema as mark_schema
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        if marks:
            mark_schema.ensure(store)
        if cards:
            from engine import prog as prog_schema

            prog_schema.ensure(store)
        if desk:
            from engine.desk import schema as desk_schema

            desk_schema.ensure(store)


def _write_state(sql: str, args: tuple = ()) -> None:
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        with store.write("state") as tx:
            tx.execute(sql, args)


def _write_prog(sql: str, args: tuple = ()) -> None:
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        with store.write("prog") as tx:
            tx.execute(sql, args)


from contextlib import contextmanager


@contextmanager
def _room():
    """One request-scoped Room the test closes itself, exactly as a route does."""
    room = marks_bridge.open_room()
    try:
        yield room
    finally:
        room.store.close()


CLAUDE_SID = "cc-11111111-1111-1111-1111-111111111111"
NEON_SID = "agy-22222222-2222-2222-2222-222222222222"
NEON_ENGINE_SID = "33333333-3333-3333-3333-333333333333"


def _claude_session(transcript: Path) -> None:
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, transcript_path, "
        "engine_session_id, started_at, live_state, last_activity_at) VALUES (?, 'claude', 'manager', 0, 0, 0, ?, ?, ?, 'running', ?)",
        (CLAUDE_SID, str(transcript), CLAUDE_SID[3:], 1_800_000_000.0, 1_800_000_000.0),
    )


def _neon_session(transcript: Path) -> None:
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, transcript_path, "
        "engine_session_id, started_at, live_state, last_activity_at) VALUES (?, 'antigravity', 'worker', 0, 0, 0, ?, ?, ?, 'running', ?)",
        (NEON_SID, str(transcript), NEON_ENGINE_SID, 1_800_000_000.0, 1_800_000_000.0),
    )


def _transcript(path: Path, records: list[dict]) -> Path:
    path.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    return path


def _claude_records() -> list[dict]:
    return [
        {"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
         "message": {"id": "msg_1", "model": "claude-test", "stop_reason": None,
                     "usage": {"input_tokens": 11, "output_tokens": 2},
                     "content": [{"type": "text", "text": "part one"},
                                 {"type": "tool_use", "id": "toolu_1", "name": "Bash", "input": {"cmd": "ls"}}]}},
        {"type": "user", "uuid": "u-2", "timestamp": "2026-12-15T10:00:02.000Z",
         "message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "toolu_1", "content": "file-a"}]}},
        {"type": "assistant", "uuid": "a-2", "timestamp": "2026-12-15T10:00:03.000Z",
         "message": {"id": "msg_2", "model": "claude-test",
                     "content": [{"type": "text", "text": "done"}]}},
        {"type": "assistant", "uuid": "a-3", "timestamp": "2026-12-15T10:00:04.000Z",
         "message": {"id": "msg_1", "model": "claude-test", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "part two"}]}},
    ]


# --------------------------------------------------------------------------- handler double


class FakeHandler:
    """A test-named stand-in for the main App handler: records what the dispatcher answered."""

    def __init__(self, command: str = "GET", body: dict | None = None):
        self.command = command
        self.body = body
        self.server = SimpleNamespace()
        self.sent: list[tuple] = []

    def _json(self, code, payload, cors=False, headers=None):
        self.sent.append(("json", code, payload))

    def _send(self, code, body, ctype, cache_control="no-store", headers=None):
        self.sent.append(("bytes", code, body, ctype, cache_control))

    def _bounded_json(self, limit):
        assert isinstance(self.body, dict), "a test POST sets body"
        return self.body

    def _query(self, text):
        values = parse_qs(text, strict_parsing=True, keep_blank_values=True) if text else {}
        return {key: value[0] for key, value in values.items()}

    def send_response(self, code):
        self.sent.append(("status", code))

    def send_header(self, key, value):
        self.sent.append(("header", key, value))

    def end_headers(self):
        self.sent.append(("end",))

    @property
    def answer(self):
        return self.sent[-1]


# --------------------------------------------------------------------------- identity


def test_turn_subject_identity_is_v1_and_neon_uuid5_is_delegated():
    from engine.mark import addresses
    import agy_records

    claude_subject = marks_bridge.turn_subject(CLAUDE_SID, "claude", None, "msg_1")
    assert claude_subject == f"turn:{CLAUDE_SID}@msg_1"
    assert addresses.to_wire(claude_subject, engine="claude") == f"item:claude:{CLAUDE_SID}@msg_1"

    opencode_sid = "ses_abcdefghijklmnop"
    assert marks_bridge.turn_subject(opencode_sid, "opencode", None, "msg_9") == f"turn:{opencode_sid}@msg_9"

    native = "44444444-4444-4444-4444-444444444444"
    expected = agy_records.agy_row_uuid(NEON_SID, native, 7)
    assert marks_bridge.agy_row_uuid(NEON_SID, native, 7) == expected
    assert marks_bridge.turn_subject(NEON_SID, "antigravity", native, "step-7") == f"turn:{NEON_SID}@{expected}"
    assert marks_bridge.turn_subject(NEON_SID, "antigravity", native, "step-7") == (
        f"turn:{NEON_SID}@" + agy_records.agy_row_uuid(NEON_SID, native, 7))
    assert marks_bridge.turn_subject("bare-uuid", "claude", None, "msg_1") is None
    assert marks_bridge.turn_subject(CLAUDE_SID, "claude", None, "synthetic-1") == f"turn:{CLAUDE_SID}@synthetic-1"


# --------------------------------------------------------------------------- dispatcher


def test_dispatch_owns_only_the_v2_namespace(tmp_path):
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/status", "") is False
    assert v2server.dispatch(handler, "/v2/nowhere", "") is True
    assert handler.answer == ("json", 404, {"ok": False, "status": "not_found",
                                            "error": "asset not found: nowhere"})


def test_v2_route_answers_the_redirect_and_serves_package_static(tmp_path):
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/v2", "x=1") is True
    assert handler.sent[0] == ("status", 302)
    assert ("header", "Location", "/v2/?x=1") in handler.sent

    page = FakeHandler()
    assert v2server.dispatch(page, "/v2/", "") is True
    kind, code, body, ctype, cache = page.answer
    assert kind == "bytes" and code == 200 and body
    assert ctype.startswith("text/html") and cache == "no-cache"


def test_v2_tag_filter_is_the_one_shared_transcription_pane_core(tmp_path, monkeypatch):
    assert v2server.TAG_FILTER_CORE == REPO / "transcription-pane" / "static" / "tag-filter.js"
    core = tmp_path / "tag-filter.js"
    core.write_text("export function match(){return true}\n", encoding="utf-8")
    monkeypatch.setattr(v2server, "TAG_FILTER_CORE", core)
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/v2/tag-filter.js", "") is True
    kind, code, body, ctype, _cache = handler.answer
    assert kind == "bytes" and code == 200 and b"export function match" in body
    assert ctype in ("text/javascript; charset=utf-8", "application/javascript; charset=utf-8")


def test_v2_asset_never_escapes_the_static_folder():
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/v2/../server.py", "") is True
    assert handler.answer[1] == 404


# --------------------------------------------------------------------------- marks


def test_marks_read_room_and_write_markstore(tmp_path):
    _ensure_store()
    _write_state("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                 "VALUES (?, 'claude', 'manager', 0, 0, 0, 'running')", (CLAUDE_SID,))

    handler = FakeHandler("POST", {"subject": f"session:{CLAUDE_SID}", "kind": "star", "action": "set"})
    assert v2server.dispatch(handler, "/api/v2/marks", "") is True
    kind, code, payload = handler.answer
    assert kind == "json" and code == 200 and payload["active"] is True
    assert payload["marks"]["sessions"][CLAUDE_SID]["starred"] is True
    assert "session_marks" not in payload

    turn_handler = FakeHandler("POST", {"subject": f"turn:{CLAUDE_SID}@msg_1", "kind": "read", "action": "set", "value": True})
    assert v2server.dispatch(turn_handler, "/api/v2/marks", "") is True
    kind, code, payload = turn_handler.answer
    assert kind == "json" and code == 200 and payload["value"] is True
    assert payload["session_marks"]["session_id"] == CLAUDE_SID
    assert payload["session_marks"]["turns"][f"turn:{CLAUDE_SID}@msg_1"]["read"] is True

    read = FakeHandler()
    assert v2server.dispatch(read, "/api/v2/marks", f"session={CLAUDE_SID}") is True
    _kind, code, payload = read.answer
    assert code == 200 and payload["available"] is True
    assert payload["session"]["starred"] is True
    assert payload["turns"][f"turn:{CLAUDE_SID}@msg_1"]["read"] is True

    global_read = FakeHandler()
    assert v2server.dispatch(global_read, "/api/v2/marks", "") is True
    _kind, code, payload = global_read.answer
    assert code == 200 and payload["sessions"][CLAUDE_SID]["starred"] is True
    assert "witness" not in payload


def test_marks_post_turn_note_uses_the_reader_capture(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)
    subject = f"turn:{CLAUDE_SID}@msg_1"
    handler = FakeHandler("POST", {"subject": subject, "kind": "note", "action": "set", "value": "remember"})
    assert v2server.dispatch(handler, "/api/v2/marks", "") is True
    _kind, code, payload = handler.answer
    assert code == 200 and payload["active"] is True and payload["version"] == 1
    assert payload.get("snapshot_error") is None

    note = FakeHandler()
    assert v2server.dispatch(note, f"/api/v2/notes/turn/{CLAUDE_SID}@msg_1", "") is True
    kind, code, body = note.answer
    assert kind == "json" and code == 200
    assert body["note"]["text"] == "remember"
    assert body["note"]["captured_body"]["key"] == f"item:claude:{CLAUDE_SID}@msg_1"
    assert body["note"]["captured_body"]["text"]


# --------------------------------------------------------------------------- programs and rounds


def test_programs_payload_lists_open_sessions_and_program_marks(tmp_path):
    _ensure_store(cards=True)
    _write_state("INSERT INTO programs (id, title, lifecycle) VALUES ('[ap:ABC123]', 'Alpha', 'open')")
    _write_state("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, program, "
                 "started_at, live_state, last_activity_at) VALUES (?, 'claude', 'worker', 0, 0, 0, '[ap:ABC123]', ?, 'running', ?)",
                 (CLAUDE_SID, 1_800_000_000.0, 1_800_000_000.0))
    _write_prog("INSERT INTO prog_cards (program, purpose_text, updated_at, version) "
                "VALUES ('[ap:ABC123]', 'the purpose', 1800000000.0, 1)")

    store = marks_bridge._open_mark_store(marks_bridge.USE_DEFAULT_ENGINE_DB)
    try:
        store.set_mark("program:[ap:ABC123]", "star")
    finally:
        store.close()

    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/programs", "") is True
    _kind, code, payload = handler.answer
    assert code == 200
    entry = payload["programs"][0]
    assert entry["handle"] == "[ap:ABC123]"
    assert entry["marks"]["starred"] is True
    assert [session["id"] for session in entry["sessions"]] == [CLAUDE_SID]
    assert entry["seat_cards"][0]["id"] == CLAUDE_SID
    assert payload["capabilities"]["card"] is True
    assert isinstance(payload["rev"], int)

    card = FakeHandler()
    assert v2server.dispatch(card, "/api/v2/programs/[ap:ABC123]/card", "") is True
    _kind, code, payload = card.answer
    assert code == 200 and payload["found"] is True
    assert payload["card"]["purpose_text"] == "the purpose"


def test_rounds_scope_all_lists_one_session_per_item(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)
    store = marks_bridge._open_mark_store(marks_bridge.USE_DEFAULT_ENGINE_DB)
    try:
        store.set_mark(f"turn:{CLAUDE_SID}@msg_1", "star", meta={"role": "assistant", "time": 1800000001.0,
                                                                "excerpt": "part one", "seq": 1,
                                                                "backend": "claude", "label": {}})
    finally:
        store.close()
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/rounds", "scope=all") is True
    _kind, code, payload = handler.answer
    assert code == 200 and payload["scope"] == "all"
    assert [row["subject"] for row in payload["items"]] == [f"turn:{CLAUDE_SID}@msg_1"]
    assert payload["items"][0]["session_id"] == CLAUDE_SID


def test_rounds_scope_all_projects_meta_backend_when_session_row_gone():
    _ensure_store()
    gone_neon = "agy-99999999-8888-4777-8666-555555555555"
    gone_unknown = "cc-88888888-7777-4666-8555-444444444444"
    store = marks_bridge._open_mark_store(marks_bridge.USE_DEFAULT_ENGINE_DB)
    try:
        store.set_mark(
            f"turn:{gone_neon}@step_1",
            "star",
            meta={
                "role": "assistant",
                "time": 1800000100.0,
                "excerpt": "archived neon turn",
                "seq": 1,
                "backend": "antigravity",
                "label": {"title": "Archived Neon"},
            },
        )
        store.set_mark(
            f"turn:{gone_unknown}@msg_1",
            "star",
            meta={
                "role": "assistant",
                "time": 1800000050.0,
                "excerpt": "turn without backend metadata",
                "seq": 1,
                "label": {"title": "No Backend"},
            },
        )
    finally:
        store.close()
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/rounds", "scope=all") is True
    _kind, code, payload = handler.answer
    assert code == 200 and payload["scope"] == "all"
    by_subject = {row["subject"]: row for row in payload["items"]}
    assert by_subject[f"turn:{gone_neon}@step_1"]["runtime"] == "antigravity"
    assert by_subject[f"turn:{gone_unknown}@msg_1"]["runtime"] is None


# --------------------------------------------------------------------------- sessions, turns and tools


def test_claude_turns_identity_tools_and_delta(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)
    with _room() as room:
        whole = reader.turns_payload(room, CLAUDE_SID)
    assert whole["changed"] is True and whole["copy"] == "live"
    subjects = [turn["subject"] for turn in whole["turns"]]
    assert subjects == [f"turn:{CLAUDE_SID}@u-1", f"turn:{CLAUDE_SID}@msg_1", f"turn:{CLAUDE_SID}@msg_2"]
    assistant = whole["turns"][1]
    assert assistant["text"] == "part one\n\npart two"
    assert assistant["tools"][0]["status"] == "ok"
    assert assistant["tools"][0]["out_preview"] == "file-a"
    assert assistant["item_key"] == f"item:claude:{CLAUDE_SID}@msg_1"
    assert whole["position"] == "a-3"

    with _room() as room:
        delta = reader.turns_payload(room, CLAUDE_SID, position="a-1")
    delta_subjects = [turn["subject"] for turn in delta["turns"]]
    assert delta_subjects == [f"turn:{CLAUDE_SID}@msg_1", f"turn:{CLAUDE_SID}@msg_2"]
    assert delta["turns"][0]["text"] == "part one\n\npart two"
    assert delta["position"] == "a-3"


def test_unknown_claude_position_answers_409(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as failure:
            reader.turns_payload(room, CLAUDE_SID, position="missing-record")
    assert failure.value.code == 409 and failure.value.status == "position_unknown"


def test_tool_route_reads_the_native_body(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)
    with _room() as room:
        payload = reader.tool_payload(room, CLAUDE_SID, "toolu_1")
    assert payload["tool"]["available"] is True
    assert json.loads(payload["tool"]["input"]) == {"cmd": "ls"}
    assert payload["tool"]["output"] == "file-a"
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as failure:
            reader.tool_payload(room, CLAUDE_SID, "toolu_nope")
    assert failure.value.code == 404 and failure.value.status == "tool_call_not_found"


def test_neon_turns_show_every_status_as_written_and_hold_the_step(tmp_path):
    _ensure_store()
    records = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "created_at": "2026-12-15T10:00:00Z", "content": [{"text": "hi"}]},
        {"step_index": 1, "type": "GENERIC", "source": "MODEL", "status": "RUNNING",
         "created_at": "2026-12-15T10:00:01Z", "content": [{"text": "working"}],
         "tool_calls": [{"id": "call_1", "name": "run", "args": {"x": 1}}]},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "created_at": "2026-12-15T10:00:02Z", "content": [{"text": "done"}]},
    ]
    transcript = _transcript(tmp_path / "neon.jsonl", records)
    _neon_session(transcript)
    with _room() as room:
        payload = reader.turns_payload(room, NEON_SID)
    assert [turn["role"] for turn in payload["turns"]] == ["user", "assistant", "assistant"]
    assert payload["turns"][1]["native_status"] == "RUNNING"
    assert payload["turns"][1]["partial"] is True
    assert payload["turns"][1]["tools"][0]["status"] == "running"
    assert payload["turns"][2]["native_status"] == "DONE"
    assert payload["position"] == 2
    assert payload["turns"][2]["subject"] == f"turn:{NEON_SID}@" + marks_bridge.agy_row_uuid(
        NEON_SID, NEON_ENGINE_SID, 2)

    with _room() as room:
        delta = reader.turns_payload(room, NEON_SID, position="1")
    assert [turn["seq"] for turn in delta["turns"]] == [2]


def test_opencode_turns_are_the_whole_message_route_list_with_no_position(tmp_path, monkeypatch):
    _ensure_store()
    _write_state("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                 "VALUES ('ses_abcdefghijklmnop', 'opencode', 'worker', 0, 0, 0, 'running')")

    def test_named_reader(session_id, **_kwargs):
        return {"messages": [
            {"id": "msg_u", "type": "user", "time": {"created": 1_800_000_000_000},
             "text": "question"},
            {"id": "msg_a", "type": "assistant", "time": {"created": 1_800_000_001_000,
                                                          "completed": 1_800_000_002_000},
             "model": {"id": "vendor/model", "variant": None},
             "tokens": {"input": 3, "output": 4, "cache": {"read": 1}},
             "content": [{"type": "text", "text": "answer"},
                         {"type": "tool", "id": "prt_1", "name": "bash",
                          "state": {"status": "completed", "input": {"cmd": "ls"}, "output": "ok"}}]},
        ]}

    monkeypatch.setattr(reader.opencode_records, "read_conversation", test_named_reader)
    with _room() as room:
        first = reader.turns_payload(room, "ses_abcdefghijklmnop")
        second = reader.turns_payload(room, "ses_abcdefghijklmnop", position="999")
    assert [turn["native_turn_id"] for turn in first["turns"]] == ["msg_u", "msg_a"]
    assert first["turns"][1]["tools"][0]["status"] == "ok"
    assert first["position"] is None
    assert second["turns"] == first["turns"], "OpenCode keeps no position: every read is the whole list"


def test_unrowed_session_without_history_answers_no_session_row(tmp_path, monkeypatch):
    _ensure_store()

    class NoArchive:
        def record_for_id(self, sid):
            return None

    monkeypatch.setattr(reader, "_history", lambda: NoArchive())
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/sessions/cc-99999999-9999-9999-9999-999999999999", "") is True
    _kind, code, payload = handler.answer
    assert code == 404 and payload["status"] == "no_session_row"


# --------------------------------------------------------------------------- decisions and health


def test_docket_decision_reads_the_c7_archive_labelled_historical(tmp_path):
    _ensure_store()
    library = tmp_path / "library" / "retired" / "docket"
    library.mkdir(parents=True)
    import gzip

    (library / "decisions.2026-12-15.json.gz").write_bytes(gzip.compress(
        json.dumps([{"id": "D-7", "text": "retired row"}]).encode("utf-8")))
    settings = tmp_path / "history.json"
    settings.write_text(json.dumps({"library_dir": str(tmp_path / "library")}), encoding="utf-8")
    with _room() as room:
        payload = reader.decision_payload(room, "D-7", settings_path=settings)
    assert payload["copy"] == "historical" and payload["decision"]["text"] == "retired row"
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as failure:
            reader.decision_payload(room, "D-8", settings_path=settings)
    assert failure.value.code == 404


def test_desk_ruling_missing_answers_not_found(tmp_path):
    _ensure_store(desk=False)
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as missing_schema:
            reader.decision_payload(room, "DR-20261215-149")
    assert missing_schema.value.code == 503

    _ensure_store(desk=True)
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as failure:
            reader.decision_payload(room, "DR-20261215-149")
    assert failure.value.code == 404 and failure.value.status == "not_found"


def test_health_reports_a_live_room_probe_and_the_engine_reading(tmp_path, monkeypatch):
    _ensure_store()
    import standing_agents
    monkeypatch.setattr(standing_agents, "engine_reading", lambda: {
        "ok": True, "activeState": "active", "subState": "running", "result": "success",
        "nRestarts": 0, "invocationId": "private fixture"})
    monkeypatch.setattr(v2server, "_source_info", lambda handler: {"commit": "a" * 40, "root": "/repo"})
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/health", "") is True
    _kind, code, payload = handler.answer
    assert code == 200 and payload["ok"] is True
    assert payload["source"]["commit"] == "a" * 40
    assert "engine" in payload and "room" in payload


def test_health_answers_503_unknown_coverage_when_room_cannot_read(tmp_path, monkeypatch):
    _ensure_store()

    class BrokenRoom:
        def programs(self, **_kwargs):
            return {"ok": False, "error": {"code": "unknown_coverage", "message": "no programs table"}}

    handler = FakeHandler()
    handler.server.room = BrokenRoom()
    assert v2server.dispatch(handler, "/api/v2/health", "") is True
    _kind, code, payload = handler.answer
    assert code == 503 and payload["status"] == "unknown_coverage"


# --------------------------------------------------------------------------- architecture guards


def test_manager_v2_has_no_private_store_follower_or_wall_clock():
    sources = [path for path in V2_DIR.glob("*.py")]
    assert sources, "manager-v2 must keep its four modules"
    forbidden = (
        "sqlite3", "ThreadingHTTPServer", "BaseHTTPRequestHandler", "threading.Thread",
        "time.sleep(", "inspect_process_fds", "v2.sqlite3", "get_hub(", "SnapshotBuilder",
        "st_mtime", "except Exception:\n            pass", "wait_s", "_cond.wait", "lru_cache",
    )
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for needle in forbidden:
            assert needle not in text, f"{path.name} still carries {needle!r}"
    assert not (V2_DIR / "db.py").exists()
    assert not (V2_DIR / "updater.py").exists()
    assert not (V2_DIR / "parsers.py").exists()
    assert not (V2_DIR / "tool_fetch.py").exists()
    assert not (V2_DIR / "start.sh").exists()


def test_closed_session_without_transcript_reads_the_labelled_historical_copy(tmp_path, monkeypatch):
    _ensure_store()
    # §2.1 / §8.2: stopped session without transcript_path reads History.
    _write_state("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
                 "live_state, last_activity_at, stop_act_generation, generation) "
                 "VALUES (?, 'claude', 'worker', 0, 0, 0, 'stopped', ?, 1, 1)",
                 (CLAUDE_SID, 1_800_000_100.0))

    pane_tests = str(REPO / "transcription-pane" / "tests")
    if pane_tests not in sys.path:
        sys.path.insert(0, pane_tests)
    import history_archive
    import history_fixture as hf

    archive_path = tmp_path / "archive.sqlite3"
    arch = hf.Archive(archive_path)
    arch.add(
        f"claude:{CLAUDE_SID}",
        turns=[{**hf.assistant(0, 1_800_000_050_000, "archived answer", model="claude-test"), "id": "msg_arch"}],
        title="Archived one",
        role="worker",
        source=hf.host_record(CLAUDE_SID[3:], role="worker"),
    )
    arch.close()

    real_archive = history_archive.HistoryArchive(
        settings=lambda: SimpleNamespace(archive_path=str(archive_path))
    )
    monkeypatch.setattr(reader, "_history", lambda: real_archive)
    try:
        handler = FakeHandler()
        assert v2server.dispatch(handler, f"/api/v2/sessions/{CLAUDE_SID}/turns", "") is True
        _kind, code, payload = handler.answer
        assert code == 200 and payload["source"] == "history" and payload["copy"] == "historical"
        assert payload["turns"][0]["subject"] == f"turn:{CLAUDE_SID}@msg_arch"
        assert payload["turns"][0]["item_key"] == f"item:claude:{CLAUDE_SID}@msg_arch"
        assert payload["turns"][0]["text"] == "archived answer"

        session = FakeHandler()
        assert v2server.dispatch(session, f"/api/v2/sessions/{CLAUDE_SID}", "") is True
        _kind, code, payload = session.answer
        assert code == 200 and payload["copy"] == "historical"
        assert payload["session"]["copy"] == "historical"
        assert payload["session"]["state"] == "closed"
    finally:
        real_archive._close()


def test_unrowed_archived_meta_invents_no_runtime_native_id_or_state(tmp_path, monkeypatch):
    _ensure_store()

    class TestArchive:
        def record_for_id(self, sid):
            return {"id": sid, "key": f"claude:{sid}", "title": "Archived one"}

    monkeypatch.setattr(reader, "_history", lambda: TestArchive())
    meta = reader.history_session(CLAUDE_SID)
    assert meta is not None
    assert meta["runtime"] is None, "the runtime is the archive's recorded backend or not known, never a prefix"
    assert meta["native_id"] is None
    assert meta["process"] == "not known"
    assert meta["turn_live"] is None
    assert meta["state"] is None
    assert meta["is_manager"] is None
    assert meta["copy"] == "historical"


# --------------------------------------------------------------------------- WO-15 read-position protocol


def test_claude_route_position_param_unchanged_and_409_reset(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_records())
    _claude_session(transcript)

    initial = FakeHandler()
    assert v2server.dispatch(initial, f"/api/v2/sessions/{CLAUDE_SID}/turns", "limit=500&after_seq=-1&rev=0") is True
    _kind, code, body = initial.answer
    assert code == 200 and body["changed"] is True and body["reset"] is True
    assert body["position"] == "a-3" and body["turn_count"] == 3

    # Unchanged incremental poll with canonical position + rev returns changed: False.
    unchanged = FakeHandler()
    assert v2server.dispatch(
        unchanged, f"/api/v2/sessions/{CLAUDE_SID}/turns", f"limit=500&position=a-3&rev={body['rev']}"
    ) is True
    _kind, code, same = unchanged.answer
    assert code == 200 and same["changed"] is False
    assert same["turns"] == [] and same["position"] == "a-3" and same["turn_count"] == 3

    # Incremental poll from an earlier record returns only affected/newer turns with reset: False.
    delta = FakeHandler()
    assert v2server.dispatch(
        delta, f"/api/v2/sessions/{CLAUDE_SID}/turns", f"limit=500&position=a-1&rev={body['rev']}"
    ) is True
    _kind, code, delta_body = delta.answer
    assert code == 200 and delta_body["changed"] is True and delta_body["reset"] is False
    assert [t["subject"] for t in delta_body["turns"]] == [
        f"turn:{CLAUDE_SID}@msg_1", f"turn:{CLAUDE_SID}@msg_2"
    ]

    # Vanished position answers 409 position_unknown; positionless recovery answers reset: True.
    missing = FakeHandler()
    assert v2server.dispatch(
        missing, f"/api/v2/sessions/{CLAUDE_SID}/turns", f"limit=500&position=vanished-uuid&rev={body['rev']}"
    ) is True
    _kind, code, err_body = missing.answer
    assert code == 409 and err_body["status"] == "position_unknown"

    recovery = FakeHandler()
    assert v2server.dispatch(recovery, f"/api/v2/sessions/{CLAUDE_SID}/turns", "limit=500&after_seq=-1&rev=0") is True
    _kind, code, rec_body = recovery.answer
    assert code == 200 and rec_body["changed"] is True and rec_body["reset"] is True
    assert len(rec_body["turns"]) == 3


def test_neon_and_opencode_route_position_and_rev_protocol(tmp_path, monkeypatch):
    _ensure_store()
    records = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "created_at": "2026-12-15T10:00:00Z", "content": [{"text": "hi"}]},
        {"step_index": 1, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "created_at": "2026-12-15T10:00:01Z", "content": [{"text": "first"}]},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "created_at": "2026-12-15T10:00:02Z", "content": [{"text": "second"}]},
    ]
    transcript = _transcript(tmp_path / "neon.jsonl", records)
    _neon_session(transcript)

    # position=0 is valid (must not be treated as falsy/None) and returns steps 1 and 2.
    after_zero = FakeHandler()
    assert v2server.dispatch(after_zero, f"/api/v2/sessions/{NEON_SID}/turns", "limit=500&position=0&rev=1") is True
    _kind, code, body = after_zero.answer
    assert code == 200 and body["changed"] is True and body["reset"] is False
    assert [t["seq"] for t in body["turns"]] == [1, 2] and body["position"] == 2

    # Unchanged Neon poll at position=2 answers changed: False.
    unchanged = FakeHandler()
    assert v2server.dispatch(
        unchanged, f"/api/v2/sessions/{NEON_SID}/turns", f"limit=500&position=2&rev={body['rev']}"
    ) is True
    _kind, code, same = unchanged.answer
    assert code == 200 and same["changed"] is False and same["turns"] == [] and same["position"] == 2

    # OpenCode whole-read poll with matching rev returns changed: False.
    oc_sid = "ses_positiontest01"
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
        "VALUES (?, 'opencode', 'worker', 0, 0, 0, 'running')",
        (oc_sid,),
    )
    monkeypatch.setattr(reader.opencode_records, "read_conversation", lambda _sid, **_kw: {
        "messages": [
            {"id": "msg_u", "type": "user", "time": {"created": 1_800_000_000_000}, "text": "q"},
            {"id": "msg_a", "type": "assistant", "time": {"created": 1_800_000_001_000, "completed": 1_800_000_002_000},
             "content": [{"type": "text", "text": "a"}]},
        ]
    })
    first_oc = FakeHandler()
    assert v2server.dispatch(first_oc, f"/api/v2/sessions/{oc_sid}/turns", "limit=500&rev=0") is True
    _kind, code, oc1 = first_oc.answer
    assert code == 200 and oc1["changed"] is True and oc1["reset"] is True and oc1["position"] is None

    second_oc = FakeHandler()
    assert v2server.dispatch(second_oc, f"/api/v2/sessions/{oc_sid}/turns", f"limit=500&rev={oc1['rev']}") is True
    _kind, code, oc2 = second_oc.answer
    assert code == 200 and oc2["changed"] is False and oc2["turns"] == []


def test_opencode_rev_detects_token_partial_and_tool_preview_changes(monkeypatch):
    """WO-3 forcing check: OpenCode rev covers every projected turn & tool field (tokens, partial,
    tool previews/bytes) while truly identical turn lists still return changed: False."""
    _ensure_store()
    oc_sid = "ses_revfields0001"
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
        "VALUES (?, 'opencode', 'worker', 0, 0, 0, 'running')",
        (oc_sid,),
    )
    state = {
        "completed": None,
        "tokens": {"input": 100, "output": 10, "cache": {"read": 20}},
        "tool_input": {"cmd": "echo first"},
        "tool_output": "first output",
    }

    def read_conv(_sid, **_kw):
        clock = {"created": 1_800_000_001_000}
        if state["completed"] is not None:
            clock["completed"] = state["completed"]
        return {
            "messages": [
                {"id": "msg_u", "type": "user", "time": {"created": 1_800_000_000_000}, "text": "q"},
                {
                    "id": "msg_a",
                    "type": "assistant",
                    "time": clock,
                    "model": {"id": "gpt-6"},
                    "tokens": dict(state["tokens"]),
                    "content": [
                        {"type": "text", "text": "steady prose"},
                        {
                            "type": "tool",
                            "id": "call_1",
                            "name": "bash",
                            "state": {
                                "status": "running",
                                "input": dict(state["tool_input"]),
                                "output": state["tool_output"],
                            },
                        },
                    ],
                },
            ]
        }

    monkeypatch.setattr(reader.opencode_records, "read_conversation", read_conv)

    def poll(rev: int):
        h = FakeHandler()
        assert v2server.dispatch(h, f"/api/v2/sessions/{oc_sid}/turns", f"limit=500&rev={rev}") is True
        _kind, code, body = h.answer
        assert code == 200
        return body

    initial = poll(0)
    assert initial["changed"] is True and initial["turns"][1]["partial"] is True
    assert initial["turns"][1]["input_tokens"] == 100
    assert initial["turns"][1]["tools"][0]["out_preview"] == "first output"
    rev1 = initial["rev"]

    # Truly identical turns still answer changed: False.
    same1 = poll(rev1)
    assert same1["changed"] is False and same1["turns"] == [] and same1["rev"] == rev1

    # (a) Token counts & partial change while prose and tool (id, status) stay identical -> changed: True.
    state["tokens"] = {"input": 250, "output": 45, "cache": {"read": 80}}
    state["completed"] = 1_800_000_005_000
    after_usage = poll(rev1)
    assert after_usage["changed"] is True and after_usage["rev"] != rev1
    assert after_usage["turns"][1]["partial"] is False
    assert after_usage["turns"][1]["input_tokens"] == 250
    assert after_usage["turns"][1]["output_tokens"] == 45
    assert after_usage["turns"][1]["cache_read_tokens"] == 80
    rev2 = after_usage["rev"]

    same2 = poll(rev2)
    assert same2["changed"] is False and same2["turns"] == [] and same2["rev"] == rev2

    # (b) Tool input/output preview & byte counts change while tool (id, status) and prose stay identical -> changed: True.
    state["tool_input"] = {"cmd": "echo second longer command"}
    state["tool_output"] = "first output\nsecond chunk appended"
    after_tool = poll(rev2)
    assert after_tool["changed"] is True and after_tool["rev"] != rev2
    tool = after_tool["turns"][1]["tools"][0]
    assert tool["id"] == "call_1" and tool["status"] == "running"
    assert "second longer command" in tool["in_preview"]
    assert "second chunk appended" in tool["out_preview"]
    assert tool["in_bytes"] > initial["turns"][1]["tools"][0]["in_bytes"]
    assert tool["out_bytes"] > initial["turns"][1]["tools"][0]["out_bytes"]
    rev3 = after_tool["rev"]

    same3 = poll(rev3)
    assert same3["changed"] is False and same3["turns"] == [] and same3["rev"] == rev3


def test_programs_and_session_meta_carry_production_born_row_and_null_preserving_names_and_marks(tmp_path):
    """Stage 2: real sessions.start + F1 X1 births flow verbatim row & None through session_meta and /api/v2/programs preserving marks/names."""
    import hashlib
    from engine.alloc import schema as alloc_schema
    from engine.login import schema as login_schema
    from engine.neon_gate import schema as neon_gate_schema, set_gate as set_neon_gate
    from engine.operations import schema as operations_schema
    from engine.state import sessions as state_sessions, start_write_modules
    from engine.store import Store
    from engine.supervision import schema as supervision_schema

    _ensure_store(cards=True, marks=True)
    with Store.open(_engine_path(), create=True) as store:
        login_schema.ensure(store)
        alloc_schema.ensure(store)
        neon_gate_schema.ensure(store)
        operations_schema.ensure(store)
        supervision_schema.ensure(store)
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, title, lifecycle, excluded_families) "
                "VALUES ('[ap:ROW123]', 'Row Program', 'open', '[]')"
            )
        # Birth every target session strictly via sessions.start + production F1 X1 (zero SQL seeding of sessions.row).
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_row_mgr_01",
                    "engine": "opencode",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "manager",
                    "seat": "role:primary",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "close_on_done": 0,
                },
                now=1_800_000_005.0,
            )
            tx.execute("UPDATE sessions SET holds_seat = 1 WHERE id = 'ses_row_mgr_01'")
        oc_caller = {"caller": "ses_row_mgr_01", "env": {"OPENCODE_SESSION_ID": "ses_row_mgr_01"}}
        set_neon_gate(store, state="open", expected_version=0, caller="ses_row_mgr_01", env=oc_caller["env"])
        with store.write(start_write_modules()) as tx:
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_row_impl_01",
                    "engine": "opencode",
                    "program": "[ap:ROW123]",
                    "program_kind": "program",
                    "role": "worker",
                    "label": "impl-lbl",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "close_on_done": 1,
                },
                caller_check=oc_caller,
                start_args={"row": "IMPL.primary"},
                now=1_800_000_010.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "agy-row-audit-01",
                    "engine": "antigravity",
                    "program": "[ap:ROW123]",
                    "program_kind": "program",
                    "role": "worker",
                    "generation": 1,
                    "boot_id": "boot-v2",
                    "binding_sha256": hashlib.sha256(b"agy-row-audit-01").hexdigest(),
                    "run_dir": str(tmp_path / "run-audit"),
                    "cwd": str(tmp_path),
                    "effort": "xhigh",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "close_on_done": 1,
                },
                start_args={"row": "AUDIT.findings"},
                now=1_800_000_020.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_row_cond_01",
                    "engine": "opencode",
                    "program": "[ap:ROW123]",
                    "program_kind": "program",
                    "role": "conductor",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "close_on_done": 0,
                },
                caller_check=oc_caller,
                start_args={},
                now=1_800_000_030.0,
            )
            state_sessions.start(
                tx,
                core_row={
                    "id": "ses_row_recent_01",
                    "engine": "opencode",
                    "program": None,
                    "program_kind": "freestanding",
                    "role": "helper",
                    "holds_seat": 0,
                    "covered_seq": 0,
                    "close_on_done": 1,
                },
                caller_check=oc_caller,
                start_args={"row": "HELPER.legwork"},
                now=1_800_000_040.0,
            )

    mark_store = marks_bridge._open_mark_store(marks_bridge.USE_DEFAULT_ENGINE_DB)
    try:
        mark_store.set_mark("session:ses_row_impl_01", "name", value="Named Implementer")
        mark_store.set_mark("session:ses_row_impl_01", "star")
    finally:
        mark_store.close()

    # 1. /api/v2/programs carries populated row and None across sessions[], seat_cards[], and recent[] while preserving marks/names/label.
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/programs", "") is True
    _kind, code, payload = handler.answer
    assert code == 200
    entry = payload["programs"][0]
    assert entry["handle"] == "[ap:ROW123]"

    by_id = {s["id"]: s for s in entry["sessions"]}
    assert by_id["ses_row_impl_01"]["role"] == "worker"
    assert by_id["ses_row_impl_01"]["row"] == "IMPL.primary"
    assert by_id["ses_row_impl_01"]["label"] == "impl-lbl"
    assert by_id["ses_row_impl_01"]["title"] == "impl-lbl"
    assert by_id["ses_row_impl_01"]["marks"]["name"] == "Named Implementer"
    assert by_id["ses_row_impl_01"]["marks"]["starred"] is True
    assert by_id["ses_row_impl_01"]["display_name"] == "Named Implementer"

    assert by_id["agy-row-audit-01"]["role"] == "worker"
    assert by_id["agy-row-audit-01"]["row"] == "AUDIT.findings"
    assert by_id["agy-row-audit-01"]["display_name"] == "agy-row-audit-01"

    assert by_id["ses_row_cond_01"]["role"] == "conductor"
    assert by_id["ses_row_cond_01"]["row"] is None
    assert by_id["ses_row_cond_01"]["display_name"] == "ses_row_cond_01"

    cards_by_id = {s["id"]: s for s in entry["seat_cards"]}
    assert cards_by_id["ses_row_impl_01"]["row"] == "IMPL.primary"
    assert cards_by_id["agy-row-audit-01"]["row"] == "AUDIT.findings"
    assert cards_by_id["ses_row_cond_01"]["row"] is None
    assert [s["row"] for s in payload["seat_cards"]["[ap:ROW123]"]] == [s["row"] for s in entry["seat_cards"]]

    recent_by_id = {s["id"]: s for s in payload["recent"]}
    assert recent_by_id["ses_row_recent_01"]["role"] == "helper"
    assert recent_by_id["ses_row_recent_01"]["row"] == "HELPER.legwork"

    # 2. /api/v2/sessions/<sid> also carries session_meta row and honest None.
    for sid, expected_row in (("ses_row_impl_01", "IMPL.primary"), ("ses_row_cond_01", None)):
        sh = FakeHandler()
        assert v2server.dispatch(sh, f"/api/v2/sessions/{sid}", "") is True
        _sk, scode, sbody = sh.answer
        assert scode == 200
        assert sbody["session"]["row"] == expected_row


# --------------------------------------------------------------------------- Send rev 3 Test 1: Room holds_seat & is_primary projection


def test_send_r3_imports_resolve_to_this_worktree():
    """Guardrail: verify manager-v2 reader/server and engine.room resolve inside this checkout."""
    import engine.room as engine_room_mod

    repo_root = str(REPO.resolve())
    for mod in (reader, v2server, engine_room_mod):
        resolved = str(Path(mod.__file__).resolve())
        assert resolved.startswith(repo_root), f"{mod.__name__} imported outside worktree: {resolved}"


def test_send_r3_control_session_meta_projects_recorded_seat_and_seat_number():
    """Positive control (passes pre- and post-fix): Room seat and seat_number already project through session_meta."""
    _ensure_store()
    ctrl_sid = "cc-44500000-0000-4000-8000-000000000001"
    _write_state(
        "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
        "covered_seq, close_on_done, started_at, live_state, last_activity_at) "
        "VALUES (?, 'claude', 'manager', 'role:primary', 445, 1, 1, 0, 0, 1800000100.0, 'running', 1800000100.0)",
        (ctrl_sid,),
    )
    h = FakeHandler()
    assert v2server.dispatch(h, f"/api/v2/sessions/{ctrl_sid}", "") is True
    _k, code, body = h.answer
    assert code == 200
    assert body["ok"] is True
    assert body["session"]["seat"] == "role:primary"
    assert body["session"]["seat_number"] == 445
    assert "target" not in body
    assert "witness" not in body


def test_send_r3_room_holds_seat_and_is_primary_projection_on_sessions_and_managers():
    """Test 1 ([ap:40FSLF]): real Store + Room projection of holds_seat and is_primary across
    open current primary, open former primary, open sub-session, OpenCode/Neon Managers,
    non-primary seat holder, and parity on /api/v2/managers; zero retired target/witness keys.
    """
    _ensure_store()
    pri_sid = "cc-44500000-1111-4111-8111-111111111111"
    former_sid = "cc-44400000-2222-4222-8222-222222222222"
    sub_sid = "cc-445a0000-3333-4333-8333-333333333333"
    oc_sid = "ses_ocmgr445000001"
    neon_sid = "agy-445b0000-4444-4444-8444-444444444444"
    inbox_sid = "cc-10b00000-5555-4555-8555-555555555555"
    rows = [
        (pri_sid, "claude", "manager", "role:primary", 445, 1, 1800000500.0, "Manager-Session-445"),
        (former_sid, "claude", "manager", "role:primary", 444, 0, 1800000400.0, "Manager-Session-444"),
        (sub_sid, "claude", "manager_sub", None, None, 0, 1800000450.0, "Manager-Session-445-a"),
        (oc_sid, "opencode", "manager", None, None, 0, 1800000420.0, "OpenCode Manager 445"),
        (neon_sid, "antigravity", "manager_sub", None, None, 0, 1800000410.0, "Manager-Session-445-b"),
        (inbox_sid, "claude", "inbox", "role:inbox", 1, 1, 1800000300.0, "Inbox-1"),
    ]
    for sid, eng, role, seat, snum, holds, started, label in rows:
        _write_state(
            "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
            "covered_seq, close_on_done, started_at, label, live_state, last_activity_at) "
            "VALUES (?, ?, ?, ?, ?, ?, 1, 0, 0, ?, ?, 'running', ?)",
            (sid, eng, role, seat, snum, holds, started, label, started),
        )

    expected_sessions = {
        pri_sid: ("role:primary", True, True, "open"),
        former_sid: ("role:primary", False, False, "open"),
        sub_sid: (None, False, False, "open"),
        oc_sid: (None, False, False, "open"),
        neon_sid: (None, False, False, "open"),
        inbox_sid: ("role:inbox", True, False, "open"),
    }
    for sid, (exp_seat, exp_holds, exp_pri, exp_state) in expected_sessions.items():
        h = FakeHandler()
        assert v2server.dispatch(h, f"/api/v2/sessions/{sid}", "") is True
        _k, code, body = h.answer
        assert code == 200, f"unexpected status for {sid}: {code} {body}"
        assert body["ok"] is True
        assert "target" not in body and "witness" not in body
        meta = body["session"]
        assert meta["id"] == sid
        assert meta["seat"] == exp_seat
        assert meta["holds_seat"] is exp_holds, f"{sid}: expected holds_seat={exp_holds!r}, got {meta.get('holds_seat')!r}"
        assert meta["is_primary"] is exp_pri, f"{sid}: expected is_primary={exp_pri!r}, got {meta.get('is_primary')!r}"
        assert meta["state"] == exp_state

    # /api/v2/managers parity for all open Managers (primary + former primary + sub-sessions across runtimes)
    mh = FakeHandler()
    assert v2server.dispatch(mh, "/api/v2/managers", "") is True
    _mk, mcode, mbody = mh.answer
    assert mcode == 200
    assert mbody["ok"] is True
    by_id = {m["id"]: m for m in mbody["managers"]}
    assert set(by_id) == {pri_sid, former_sid, sub_sid, oc_sid, neon_sid}
    for sid in by_id:
        exp_seat, exp_holds, exp_pri, _ = expected_sessions[sid]
        assert by_id[sid]["seat"] == exp_seat
        assert by_id[sid]["holds_seat"] is exp_holds
        assert by_id[sid]["is_primary"] is exp_pri


@pytest.mark.parametrize("engine,prefix", [
    ("claude", "cc-"),
    ("opencode", "ses_"),
    ("antigravity", "agy-"),
])
@pytest.mark.parametrize("role", ["manager", "manager_sub"])
def test_managers_list_keeps_non_purged_stopped_manager_roles(engine, prefix, role, monkeypatch):
    """L4 veto [ap:28DH0S]: stopped Managers remain selectable; only purged ones disappear."""
    from engine.store import Store

    _ensure_store()
    monkeypatch.setattr(reader, "PAGE_SIZE", 2)
    running = f"{prefix}l4-running"
    stopped = f"{prefix}l4-stopped"
    planned = f"{prefix}l4-planned"
    purged = f"{prefix}l4-purged"
    rows = [
        (running, role, "running", 1800000500.0),
        (f"{prefix}l4-worker-1", "worker", "stopped", 1800000100.0),
        (f"{prefix}l4-worker-2", "worker", "stopped", 1800000200.0),
        (purged, role, "stopped", 1800000300.0),
        (stopped, role, "stopped", 1800000400.0),
        (planned, role, "stopped", 1800000600.0),
    ]
    for sid, row_role, live_state, started in rows:
        _write_state(
            "INSERT INTO sessions (id, engine, role, holds_seat, generation, covered_seq, "
            "close_on_done, started_at, live_state, last_activity_at) "
            "VALUES (?, ?, ?, 0, 1, 0, 0, ?, ?, ?)",
            (sid, engine, row_role, started, live_state, started),
        )
    with Store.open(_engine_path()) as store:
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges (target, engine, state, members_json) VALUES (?, ?, 'purged', '[]')",
                (purged, engine),
            )
            tx.execute(
                "INSERT INTO purges (target, engine, state, plan_notice_key) VALUES (?, ?, 'planned', ?)",
                (planned, engine, f"purge-plan:{planned}"),
            )

    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/managers", "") is True
    _kind, code, payload = handler.answer
    assert code == 200 and payload["ok"] is True
    managers = payload["managers"]
    by_id = {row["id"]: row for row in managers}
    assert set(by_id) == {running, stopped, planned}
    assert [row["id"] for row in managers] == [planned, running, stopped]
    assert by_id[running]["live_state"] == "running"
    assert by_id[stopped]["live_state"] == "stopped"
    assert by_id[stopped]["purge_state"] is None
    assert by_id[planned]["live_state"] == "stopped"
    assert by_id[planned]["purge_state"] == "planned"
    assert len(managers) == len(by_id), "each Manager is listed exactly once"


def test_managers_read_projects_only_matching_stopped_roles_with_thousands_of_workers(monkeypatch):
    """KO9J95 / Part B: preserve every sub-session, but select only five historical primaries."""
    from engine.room import Room
    from engine.store import Store
    import seat_roles

    _ensure_store()
    monkeypatch.setattr(reader, "PAGE_SIZE", 2)
    roles = seat_roles.manager_conversation_roles()
    engines = ("claude", "opencode", "antigravity")
    matching = {}
    with Store.open(_engine_path()) as store:
        with store.write("state") as tx:
            for number in range(5000):
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, live_state, last_activity_at, started_at, "
                    "holds_seat, covered_seq, close_on_done, generation, label) "
                    "VALUES (?, ?, ?, 'stopped', ?, ?, 0, 0, 0, 1, 'Manager-like worker')",
                    (f"unrelated-{number:05}", engines[number % 3],
                     "worker" if number % 2 else "helper", float(number), float(number)),
                )
            for number in range(39):
                sid, engine, role = f"matching-{number:03}", engines[number % 3], roles[number % len(roles)]
                matching[sid] = engine
                tx.execute(
                    "INSERT INTO sessions(id, engine, role, live_state, last_activity_at, started_at, "
                    "holds_seat, covered_seq, close_on_done, generation, label) "
                    "VALUES (?, ?, ?, 'stopped', ?, ?, 0, 0, 0, 1, ?)",
                    (sid, engine, role, None if number == 2 else float(number),
                     1000.0 + number, f"Manager {number}"),
                )
            tx.execute(
                "INSERT INTO sessions(id, engine, role, live_state, started_at, last_activity_at, "
                "holds_seat, seat, seat_number, covered_seq, close_on_done) "
                "VALUES ('primary-running', 'opencode', ?, 'running', 2000.0, 2000.0, "
                "1, 'role:primary', 700, 0, 0)", (roles[0],),
            )
        with store.write("purge") as tx:
            tx.execute(
                "INSERT INTO purges(target, engine, state, members_json) "
                "VALUES ('matching-000', ?, 'purged', '[]')", (matching["matching-000"],),
            )
            tx.execute(
                "INSERT INTO purges(target, engine, state, plan_notice_key) "
                "VALUES ('matching-001', ?, 'planned', 'purge-plan:matching-001')",
                (matching["matching-001"],),
            )

    projected = []
    original = Room._project_session_view

    def project(self, row, **kwargs):
        if row["live_state"] == "stopped":
            projected.append(row["id"])
        return original(self, row, **kwargs)

    monkeypatch.setattr(Room, "_project_session_view", project)
    handler = FakeHandler()
    assert v2server.dispatch(handler, "/api/v2/managers", "")
    _kind, status, payload = handler.answer
    assert status == 200, payload
    selected = {f"matching-{n:03}" for n in range(1, 39) if roles[n % len(roles)] == "manager_sub"}
    selected.update(f"matching-{n:03}" for n in (38, 36, 34, 32, 30))
    assert len(projected) == len(selected)
    assert set(projected) == selected
    by_id = {row["id"]: row for row in payload["managers"]}
    assert set(by_id) == {"primary-running", *selected}
    assert payload["primary_seat_number"] == 700
    assert by_id["primary-running"]["is_primary"] is True
    assert by_id["matching-001"]["purge_state"] == "planned"
    assert [row["id"] for row in payload["managers"]] == [
        "primary-running", *sorted(selected, reverse=True),
    ]
    for sid, engine in matching.items():
        if sid in by_id:
            assert by_id[sid]["runtime"] == engine
            assert by_id[sid]["live_state"] == "stopped"
            assert by_id[sid]["is_primary"] is False
    assert len(payload["managers"]) == len(by_id)


def test_send_r3_closed_primary_and_archived_history_meta_honest_absence():
    """Test 1 ([ap:40FSLF] / [ap:40QKKD] §2.2): stopped primary retains holds_seat=True, is_primary=True with state='closed',
    live_state='stopped' (orthogonal to sendability); unrowed history_meta keeps honest None for holds_seat and is_primary.
    """
    _ensure_store()
    closed_pri = "cc-44300000-6666-4666-8666-666666666666"
    _write_state(
        "INSERT INTO sessions (id, engine, role, seat, seat_number, holds_seat, generation, "
        "covered_seq, close_on_done, started_at, live_state, last_activity_at, stop_act_generation, label) "
        "VALUES (?, 'claude', 'manager', 'role:primary', 443, 1, 1, 0, 0, "
        "1800000100.0, 'stopped', 1800000200.0, 1, 'Manager-Session-443')",
        (closed_pri,),
    )
    h = FakeHandler()
    assert v2server.dispatch(h, f"/api/v2/sessions/{closed_pri}", "") is True
    _k, code, body = h.answer
    assert code == 200
    meta = body["session"]
    assert meta["seat"] == "role:primary"
    assert meta["holds_seat"] is True
    assert meta["is_primary"] is True
    assert meta["state"] == "closed"
    assert meta["live_state"] == "stopped"  # §2.2
    assert meta["ended_by_act"] is True  # §2.2
    assert meta["last_activity_at"] == 1800000200.0  # §2.2
    assert "close_requested_at" not in meta  # §2.1 retired column

    # Archived unrowed history_meta must project honest None (never False)
    hist_sid = "cc-40000000-7777-4777-8777-777777777777"
    hist = reader.history_meta(hist_sid, {"id": hist_sid, "backend": "claude", "role": "manager", "title": "Archived"})
    assert hist["seat"] is None
    assert hist["holds_seat"] is None
    assert hist["is_primary"] is None
    assert hist["archived"] is True
    assert hist["copy"] == "historical"


def test_manager_v2_live_poll_across_incomplete_and_completed_parallel_batch(tmp_path):
    """T4: Real manager-v2/reader.py::turns_payload holds mid-batch without 503, then delivers closed batch + next turn."""
    _ensure_store()
    stamp = "2026-12-15T10:00:00.000Z"
    base_records = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "go", "created_at": stamp},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
         "model": "gemini-4-neon-xhigh", "content": "calling tools", "created_at": stamp,
         "tool_calls": [
             {"id": "c-2", "name": "read_file", "args": {"p": "2"}},
             {"id": "c-3", "name": "read_file", "args": {"p": "3"}},
             {"id": "c-4", "name": "read_file", "args": {"p": "4"}},
         ]},
    ]
    tpath = _transcript(tmp_path / "neon_parallel.jsonl", base_records)
    _neon_session(tpath)

    def _subj(step: int) -> str:
        return f"turn:{NEON_SID}@{marks_bridge.agy_row_uuid(NEON_SID, NEON_ENGINE_SID, step)}"

    def _ikey(step: int) -> str:
        return f"item:antigravity:{NEON_SID}@{marks_bridge.agy_row_uuid(NEON_SID, NEON_ENGINE_SID, step)}"

    # Initial whole read: steps 0, 1.
    with _room() as room:
        p0 = reader.turns_payload(room, NEON_SID)
    assert p0["changed"] is True and p0["position"] == 1
    assert [t["subject"] for t in p0["turns"]] == [_subj(0), _subj(1)]

    # Append out-of-order step 4 (incomplete batch): poll at position=1 stays quiet with zero 503!
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_index": 4, "type": "GENERIC", "source": "MODEL", "status": "INVALID",
            "tool_call_id": "c-4", "content": "inv 4", "created_at": stamp,
        }) + "\n")
    with _room() as room:
        p1 = reader.turns_payload(room, NEON_SID, position="1")
    assert p1["changed"] is False and p1["position"] == 1

    # Append steps 2 and 3 (batch closes!): poll delivers [2, 3, 4] with stable subject/item_key!
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "ERROR",
            "tool_call_id": "c-2", "content": "err 2", "created_at": stamp,
        }) + "\n")
        fh.write(json.dumps({
            "step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE",
            "tool_call_id": "c-3", "content": "ok 3", "created_at": stamp,
        }) + "\n")
    with _room() as room:
        p2 = reader.turns_payload(room, NEON_SID, position="1")
    assert p2["changed"] is True and p2["position"] == 4
    assert [t["subject"] for t in p2["turns"]] == [_subj(2), _subj(3), _subj(4)]
    assert [t["item_key"] for t in p2["turns"]] == [_ikey(2), _ikey(3), _ikey(4)]

    # Append planner 5: poll at position=4 delivers [5] cleanly.
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_index": 5, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
            "model": "gemini-4-neon-xhigh", "content": "final answer", "created_at": stamp,
        }) + "\n")
    with _room() as room:
        p3 = reader.turns_payload(room, NEON_SID, position="4")
    assert p3["changed"] is True and p3["position"] == 5
    assert [t["subject"] for t in p3["turns"]] == [_subj(5)]
    assert [t["item_key"] for t in p3["turns"]] == [_ikey(5)]


def test_neon_turns_lightweight_no_preload_and_incremental_pairing(tmp_path, monkeypatch):
    """Neon turns_payload calls read_conversation(include_tool_bodies=False, retained=None), never reads retained/, and pairs names incrementally."""
    _ensure_store()
    from claude_headless import agy_result_codec

    retained_calls: list[tuple] = []
    monkeypatch.setattr(
        agy_result_codec,
        "retained_body",
        lambda run_dir, cid: retained_calls.append((run_dir, cid)) or b"never",
        raising=False,
    )

    conv_kwargs: list[dict] = []
    orig_read_conv = reader.agy_records.read_conversation

    def spy_read_conv(*args, **kwargs):
        conv_kwargs.append(dict(kwargs))
        return orig_read_conv(*args, **kwargs)

    monkeypatch.setattr(reader.agy_records, "read_conversation", spy_read_conv)

    long_arg = "X" * 300
    long_out = "Created At: 2026-12-19T18:23:00Z\nCompleted At: 2026-12-19T18:23:01Z\n" + ("Y" * 300)
    stamp = "2026-12-19T18:23:00Z"
    tpath = _transcript(
        tmp_path / "neon_452.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
             "content": "check state", "created_at": stamp},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
             "model": "gemini-4-neon-xhigh", "content": "calling tools", "created_at": stamp,
             "tool_calls": [
                 {"name": "mcp_workflowy_node", "args": {"params": {"node_handle": "adee3c89"}, "pad": long_arg}},
                 {"name": "mcp_context_context_status", "args": {"toolSummary": "Check"}},
             ]},
        ],
    )
    run_dir = tmp_path / "neon_run_dir"
    run_dir.mkdir()
    _write_state(
        "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, transcript_path, "
        "engine_session_id, run_dir, started_at, live_state, last_activity_at) "
        "VALUES (?, 'antigravity', 'worker', 0, 0, 0, ?, ?, ?, ?, 'running', ?)",
        (NEON_SID, str(tpath), NEON_ENGINE_SID, str(run_dir), 1800000000.0, 1800000000.0),
    )

    with _room() as room:
        p0 = reader.turns_payload(room, NEON_SID)
    assert p0["position"] == 1
    assert conv_kwargs[-1]["include_tool_bodies"] is False
    assert conv_kwargs[-1]["retained"] is None
    assert retained_calls == []

    # Append Manager-Session-452 shaped GENERIC steps (no id/tool_call_id, Created At/Completed At + JSON).
    status_out = (
        "Created At: 2026-12-19T18:23:02.100Z\n"
        "Completed At: 2026-12-19T18:23:02.450Z\n"
        '{"context_tokens":42000,"ok":true}'
    )
    with tpath.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({
            "step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
            "content": long_out, "created_at": stamp,
        }) + "\n")
        fh.write(json.dumps({
            "step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE",
            "content": status_out, "created_at": stamp,
        }) + "\n")

    with _room() as room:
        p1 = reader.turns_payload(room, NEON_SID, position="1")
    assert conv_kwargs[-1]["include_tool_bodies"] is False
    assert conv_kwargs[-1]["retained"] is None
    assert retained_calls == []
    assert [t["seq"] for t in p1["turns"]] == [2, 3]

    tool2 = p1["turns"][0]["tools"][0]
    assert tool2["id"] == "agy-step-2"
    assert tool2["name"] == "mcp_workflowy_node"
    assert tool2["has_ref"] is True
    assert len(tool2["in_preview"]) == 120
    assert tool2["in_bytes"] > 300
    assert len(tool2["out_preview"]) == 120
    assert tool2["out_bytes"] == len(long_out.encode("utf-8"))
    assert "input" not in tool2 and "output" not in tool2

    tool3 = p1["turns"][1]["tools"][0]
    assert tool3["id"] == "agy-step-3"
    assert tool3["name"] == "mcp_context_context_status"
    assert tool3["in_preview"] == '{"toolSummary":"Check"}'
    assert tool3["in_bytes"] == len('{"toolSummary":"Check"}'.encode("utf-8"))


def test_neon_tool_payload_single_call_truncation_and_404s(tmp_path, monkeypatch):
    """Neon tool_payload calls read_tool_call directly, returns full name/input/output, caps at 2 MiB, and 404s invalid/archived calls."""
    _ensure_store()
    stamp = "2026-12-19T18:23:00Z"
    huge_out = (
        "Created At: 2026-12-19T18:23:00Z\n"
        "Completed At: 2026-12-19T18:23:01Z\n"
        + ("Q" * (reader.DETAIL_BYTES + 4096))
    )
    json_out = (
        "Created At: 2026-12-19T18:23:02Z\n"
        "Completed At: 2026-12-19T18:23:03Z\n"
        '{"ok":true,"nested":{"k":"v"}}'
    )
    tpath = _transcript(
        tmp_path / "neon_tool_click.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
             "content": "go", "created_at": stamp},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
             "model": "gemini-4-neon-xhigh", "content": "parallel", "created_at": stamp,
             "tool_calls": [
                 {"name": "mcp_workflowy_anchor", "args": {"verb": "dock.peek", "params": {"dock_handle": "74bd1a7a"}}},
                 {"name": "huge_dump", "args": {"size": "big"}},
             ]},
            # Completion-ordered parallel batch (step 3 written before step 2).
            {"step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE",
             "content": huge_out, "created_at": stamp},
            {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE",
             "content": json_out, "created_at": stamp},
        ],
    )
    _neon_session(tpath)

    # Prove tool_payload uses read_tool_call and NEVER calls read_conversation!
    monkeypatch.setattr(
        reader.agy_records,
        "read_conversation",
        lambda *a, **kw: (_ for _ in ()).throw(AssertionError("tool_payload must not call read_conversation")),
    )
    read_tool_calls: list[str] = []
    orig_read_tool_call = reader.agy_records.read_tool_call

    def spy_read_tool_call(*args, **kwargs):
        read_tool_calls.append(kwargs["call_id"])
        return orig_read_tool_call(*args, **kwargs)

    monkeypatch.setattr(reader.agy_records, "read_tool_call", spy_read_tool_call)

    with _room() as room:
        detail2 = reader.tool_payload(room, NEON_SID, "agy-step-2")
    assert read_tool_calls == ["agy-step-2"]
    assert detail2["ok"] is True
    assert detail2["tool"]["available"] is True
    assert detail2["tool"]["name"] == "mcp_workflowy_anchor"
    assert json.loads(detail2["tool"]["input"]) == {"params": {"dock_handle": "74bd1a7a"}, "verb": "dock.peek"}
    assert detail2["tool"]["output"] == json_out
    assert detail2["tool"]["input_truncated"] is False
    assert detail2["tool"]["output_truncated"] is False

    # Step 3 exceeds DETAIL_BYTES -> truncated at 2 MiB with full byte count preserved.
    with _room() as room:
        detail3 = reader.tool_payload(room, NEON_SID, "agy-step-3")
    assert detail3["tool"]["name"] == "huge_dump"
    assert detail3["tool"]["output_truncated"] is True
    assert detail3["tool"]["output_bytes"] == len(huge_out.encode("utf-8"))
    assert len(detail3["tool"]["output"].encode("utf-8")) <= reader.DETAIL_BYTES

    # Invalid / missing call_id -> 404 tool_call_not_found.
    for missing in ("bad-id", "agy-step-2-0", "agy-step-01", "agy-step-1", "agy-step-99"):
        with _room() as room:
            with pytest.raises(marks_bridge.MarkBridgeError) as exc:
                reader.tool_payload(room, NEON_SID, missing)
        assert exc.value.code == 404 and exc.value.status == "tool_call_not_found", missing

    # Archived/stopped Neon session with no transcript_path -> 404 tool_call_not_found (§2.1 / §8.2).
    _write_state("UPDATE sessions SET live_state = 'stopped', last_activity_at = 1800000100.0, transcript_path = NULL WHERE id = ?", (NEON_SID,))
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as archived_exc:
            reader.tool_payload(room, NEON_SID, "agy-step-2")
    assert archived_exc.value.code == 404 and archived_exc.value.status == "tool_call_not_found"


def test_proof7_v2_reports_and_card_project_landed_address_and_include_also(tmp_path, monkeypatch):
    """Proof 7 ([ap:Z1UFJ7] rev 1.2 §2.2): /api/v2/reports honors include_also (rejecting invalid booleans 400 schema)
    and both /api/v2/reports and /api/v2/programs/<P>/card project address via phone_links_server.address for landed only."""
    import phone_links_server

    _ensure_store(cards=True)
    remote_cfg = tmp_path / "pane-remote.json"
    remote_cfg.write_text(json.dumps({"origin": "https://host1-test.tailnet.ts.net"}), encoding="utf-8")
    monkeypatch.setattr(phone_links_server, "LIVE_REMOTE_CONFIG", remote_cfg)
    monkeypatch.setattr(phone_links_server, "REMOTE_CONFIG", remote_cfg)

    _write_state("INSERT INTO programs (id, kind, title, lifecycle) VALUES ('[ap:PROG01]', 'quick', 'Home prog', 'open')")
    _write_state("INSERT INTO programs (id, kind, title, lifecycle) VALUES ('[ap:PROG02]', 'full', 'Also prog', 'open')")
    _write_prog(
        "INSERT INTO prog_cards (program, purpose_text, updated_at, version) "
        "VALUES ('[ap:PROG01]', 'Home purpose', 1800000010.0, 1)"
    )
    _write_prog(
        "INSERT INTO prog_cards (program, purpose_text, updated_at, version) "
        "VALUES ('[ap:PROG02]', 'Also purpose', 1800000010.0, 1)"
    )
    _write_prog(
        "INSERT INTO prog_reports (report_ap, title, home_program, about_ref, trigger_kind, state, "
        "artifact_path, html_sha256, created_at, landed_at, updated_at, version) "
        "VALUES ('[ap:RPT001]', 'Landed report', '[ap:PROG01]', '[ap:PROG01]', 'stop', 'landed', "
        "'programs/2026/12/quick/18--PROG01--home-prog/artifacts/RPT001/index.html', ?, 1800000100.0, 1800000200.0, 1800000200.0, 2)",
        ("a" * 64,),
    )
    _write_prog(
        "INSERT INTO prog_report_links (report_ap, target_ap, link_kind) "
        "VALUES ('[ap:RPT001]', '[ap:PROG02]', 'also_program')"
    )
    _write_prog(
        "INSERT INTO prog_reports (report_ap, title, home_program, about_ref, trigger_kind, state, "
        "created_at, version) "
        "VALUES ('[ap:RPT002]', 'Writing report', '[ap:PROG01]', '[ap:PROG01]', 'wave', 'writing', 1800000300.0, 1)"
    )

    # 1. GET /api/v2/reports?program=[ap:PROG02]&include_also=1 includes RPT001 with canonical address.
    h_also = FakeHandler()
    assert v2server.dispatch(h_also, "/api/v2/reports", "program=[ap:PROG02]&include_also=1") is True
    _k, code, body = h_also.answer
    assert code == 200 and body["ok"] is True
    assert [item["report_ap"] for item in body["items"]] == ["[ap:RPT001]"]
    assert body["items"][0]["address"] == "https://host1-test.tailnet.ts.net:8505/r/RPT001/"
    assert "address_error" not in body["items"][0]

    # 2. Default include_also=False excludes also_program reports on PROG02.
    h_default = FakeHandler()
    assert v2server.dispatch(h_default, "/api/v2/reports", "program=[ap:PROG02]") is True
    _k, code, body = h_default.answer
    assert code == 200 and body["items"] == []

    # 3. Invalid include_also refuses 400 schema.
    h_bad = FakeHandler()
    assert v2server.dispatch(h_bad, "/api/v2/reports", "program=[ap:PROG02]&include_also=bogus") is True
    _k, code, err_body = h_bad.answer
    assert code == 400 and err_body["status"] == "schema"

    # 4. Home program reports list sets address for landed and None for writing.
    h_home = FakeHandler()
    assert v2server.dispatch(h_home, "/api/v2/reports", "program=[ap:PROG01]&include_also=1") is True
    _k, code, body = h_home.answer
    assert code == 200
    by_ap = {item["report_ap"]: item for item in body["items"]}
    assert by_ap["[ap:RPT001]"]["address"] == "https://host1-test.tailnet.ts.net:8505/r/RPT001/"
    assert by_ap["[ap:RPT002]"]["address"] is None
    assert "address_error" not in by_ap["[ap:RPT002]"]

    # 5. /api/v2/programs/<P>/card applies the exact same address rule.
    h_card1 = FakeHandler()
    assert v2server.dispatch(h_card1, "/api/v2/programs/[ap:PROG01]/card", "") is True
    _k, code, card1 = h_card1.answer
    assert code == 200
    card1_by_ap = {item["report_ap"]: item for item in card1["reports"]}
    assert card1_by_ap["[ap:RPT001]"]["address"] == "https://host1-test.tailnet.ts.net:8505/r/RPT001/"
    assert card1_by_ap["[ap:RPT002]"]["address"] is None

    h_card2 = FakeHandler()
    assert v2server.dispatch(h_card2, "/api/v2/programs/[ap:PROG02]/card", "") is True
    _k, code, card2 = h_card2.answer
    assert code == 200
    assert [item["report_ap"] for item in card2["reports"]] == ["[ap:RPT001]"]
    assert card2["reports"][0]["address"] == "https://host1-test.tailnet.ts.net:8505/r/RPT001/"


def test_turn_payload_route_serves_live_claude_neon_opencode_and_archived_full_text(tmp_path, monkeypatch):
    """Piece (a): GET /api/v2/sessions/<sid>/turns/<msg_id> serves full turn text (live + archived) for all 3 engines."""
    _ensure_store()
    long_claude = "Full Claude reply: " + ("exact sentence " * 120)
    claude_records = [
        {"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
         "message": {"id": "msg_full", "model": "claude-test", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": long_claude}]}},
    ]
    _claude_session(_transcript(tmp_path / "claude-turn.jsonl", claude_records))

    # 1. Live Claude turn
    h_claude = FakeHandler()
    assert v2server.dispatch(h_claude, f"/api/v2/sessions/{CLAUDE_SID}/turns/msg_full", "") is True
    _k, code, body = h_claude.answer
    assert code == 200 and body["ok"] is True and body["copy"] == "live"
    assert body["turn"]["text"] == long_claude
    assert body["turn"]["subject"] == f"turn:{CLAUDE_SID}@msg_full"

    # 2. Missing turn returns 404 turn_not_found
    h_missing = FakeHandler()
    assert v2server.dispatch(h_missing, f"/api/v2/sessions/{CLAUDE_SID}/turns/msg_nope", "") is True
    _k, code, err = h_missing.answer
    assert code == 404 and err["status"] == "turn_not_found"

    # 3. Live Neon turn (canonical UUID5 msg_id)
    long_neon = "Full Neon reply: " + ("neon paragraph " * 100)
    neon_records = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "created_at": "2026-12-15T10:00:00Z", "content": "hi neon"},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE",
         "model": "gemini-4-neon-xhigh", "created_at": "2026-12-15T10:00:01Z", "content": long_neon},
    ]
    _neon_session(_transcript(tmp_path / "neon-turn.jsonl", neon_records))
    neon_msg_id = marks_bridge.agy_row_uuid(NEON_SID, NEON_ENGINE_SID, 1)
    h_neon = FakeHandler()
    assert v2server.dispatch(h_neon, f"/api/v2/sessions/{NEON_SID}/turns/{neon_msg_id}", "") is True
    _k, code, body = h_neon.answer
    assert code == 200 and body["copy"] == "live"
    assert body["turn"]["text"] == long_neon

    # 4. Live OpenCode turn
    oc_sid = "ses_turnpayload001"
    long_oc = "Full OpenCode reply: " + ("opencode clause " * 100)
    _write_state("INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, live_state) "
                 "VALUES (?, 'opencode', 'worker', 0, 0, 0, 'running')", (oc_sid,))
    monkeypatch.setattr(reader.opencode_records, "read_conversation", lambda session_id, **_kw: {
        "messages": [
            {"id": "msg_oc_1", "type": "assistant", "time": {"created": 1_800_000_000_000},
             "content": [{"type": "text", "text": long_oc}]},
        ]
    })
    h_oc = FakeHandler()
    assert v2server.dispatch(h_oc, f"/api/v2/sessions/{oc_sid}/turns/msg_oc_1", "") is True
    _k, code, body = h_oc.answer
    assert code == 200 and body["copy"] == "live"
    assert body["turn"]["text"] == long_oc

    # 5. Archived / historical session turn via real HistoryArchive
    arch_sid = "cc-99999999-1111-4222-8333-444455556666"
    long_arch = "Full archived reply: " + ("history line " * 100)
    pane_tests = str(REPO / "transcription-pane" / "tests")
    if pane_tests not in sys.path:
        sys.path.insert(0, pane_tests)
    import history_archive
    import history_fixture as hf

    archive_path = tmp_path / "turn-archive.sqlite3"
    arch = hf.Archive(archive_path)
    arch.add(
        f"claude:{arch_sid}",
        turns=[{**hf.assistant(0, 1_800_000_050_000, long_arch, model="claude-test"), "id": "msg_arch_full"}],
        title="Archived turn session",
        role="worker",
        source=hf.host_record(arch_sid[3:], role="worker"),
    )
    arch.close()
    real_archive = history_archive.HistoryArchive(
        settings=lambda: SimpleNamespace(archive_path=str(archive_path))
    )
    monkeypatch.setattr(reader, "_history", lambda: real_archive)
    try:
        h_arch = FakeHandler()
        assert v2server.dispatch(h_arch, f"/api/v2/sessions/{arch_sid}/turns/msg_arch_full", "") is True
        _k, code, body = h_arch.answer
        assert code == 200 and body["source"] == "history" and body["copy"] == "historical"
        assert body["turn"]["text"] == long_arch

        h_no_sess = FakeHandler()
        assert v2server.dispatch(h_no_sess, "/api/v2/sessions/cc-00000000-0000-0000-0000-000000000000/turns/m1", "") is True
        _k, code, err = h_no_sess.answer
        assert code == 404 and err["status"] == "no_session_row"
    finally:
        real_archive._close()


