"""Per-engine V2 view positions and the one conversation read (packet U9D-1, Tower U9D-F2-1).

Each engine is read the way it actually writes and amends: Claude append-only by record uuid, Neon
append-only by step index with every status shown as written, OpenCode whole through its message route
with no saved position. A read after a position returns that position's later records **and the whole
current form of every item a returned record belongs to or completes**, keyed by its canonical subject.
A position the source no longer holds answers 409 position_unknown.

Every test builds its own private engine store (`OC_ENGINE_DIR`), transcript and Settings file; nothing
opens a live store, live transcript root, live History archive or the live Manager Library.
"""
from __future__ import annotations

import hashlib
import json
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
V2_DIR = REPO / "manager-v2"
for _path in (str(REPO), str(REPO / "scripts"), str(REPO / "transcription-pane")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import importlib
marks_bridge = importlib.import_module("manager-v2.marks_bridge")
reader = importlib.import_module("manager-v2.reader")

CLAUDE_SID = "cc-aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
NEON_SID = "agy-bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
NEON_ENGINE_SID = "cccccccc-cccc-cccc-cccc-cccccccccccc"
OPENCODE_SID = "ses_positionengine01"


@pytest.fixture(autouse=True)
def private_engine(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.delenv("OC_STANDING_ROLES", raising=False)
    monkeypatch.setenv("OC_ENGINE_SENDS", "off")
    yield


def _engine_path():
    from engine.store import default_path

    return default_path()


def _ensure_store() -> None:
    from engine.mark import schema as mark_schema
    from engine.purge import schema as purge_schema
    from engine.state import schema as state_schema
    from engine.store import Store

    with Store.open(_engine_path(), create=True) as store:
        state_schema.ensure(store)
        purge_schema.ensure(store)
        mark_schema.ensure(store)


def _insert_session(sid: str, engine: str, *, role: str = "worker", **columns) -> None:
    from engine.store import Store

    names = ["id", "engine", "role", "holds_seat", "covered_seq", "close_on_done", *columns]
    values = [sid, engine, role, 0, 0, 0, *columns.values()]
    with Store.open(_engine_path()) as store:
        with store.write("state") as tx:
            tx.execute(
                f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})", values)


def _transcript(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return path


@contextmanager
def _room():
    room = marks_bridge.open_room()
    try:
        yield room
    finally:
        room.store.close()


def _claude_rows() -> list[dict]:
    return [
        {"type": "user", "uuid": "u-1", "timestamp": "2026-12-15T10:00:00.000Z",
         "message": {"role": "user", "content": "run it"}},
        {"type": "assistant", "uuid": "a-1", "timestamp": "2026-12-15T10:00:01.000Z",
         "message": {"id": "msg_answer", "model": "claude-test",
                     "content": [{"type": "text", "text": "first fragment"},
                                 {"type": "tool_use", "id": "toolu_9", "name": "Bash",
                                  "input": {"cmd": "cat a"}}]}},
        {"type": "user", "uuid": "u-2", "timestamp": "2026-12-15T10:00:02.000Z",
         "message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "toolu_9", "content": "a-content"}]}},
        {"type": "assistant", "uuid": "a-2", "timestamp": "2026-12-15T10:00:03.000Z",
         "message": {"id": "msg_answer", "model": "claude-test", "stop_reason": "end_turn",
                     "content": [{"type": "text", "text": "last fragment"}]}},
    ]


def test_claude_late_fragment_and_tool_result_reach_their_answer(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_rows())
    _insert_session(CLAUDE_SID, "claude", transcript_path=str(transcript),
                    engine_session_id=CLAUDE_SID[3:])
    with _room() as room:
        whole = reader.turns_payload(room, CLAUDE_SID)
    answer = [turn for turn in whole["turns"] if turn["subject"].endswith("@msg_answer")]
    assert len(answer) == 1, "one provider message is one item, however many records it spans"
    assert answer[0]["text"] == "first fragment\n\nlast fragment"
    assert answer[0]["tools"][0]["status"] == "ok"
    assert answer[0]["tools"][0]["out_preview"] == "a-content"

    with _room() as room:
        delta = reader.turns_payload(room, CLAUDE_SID, position="a-1")
    resent = [turn for turn in delta["turns"] if turn["subject"].endswith("@msg_answer")]
    assert len(resent) == 1
    assert resent[0]["text"] == "first fragment\n\nlast fragment"
    assert resent[0]["tools"][0]["status"] == "ok"
    assert delta["turns"] == [resent[0]], "the late fragment and tool result belong to the answer, not a new turn"


def test_unknown_position_answers_409(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "claude.jsonl", _claude_rows())
    _insert_session(CLAUDE_SID, "claude", transcript_path=str(transcript),
                    engine_session_id=CLAUDE_SID[3:])
    with _room() as room:
        with pytest.raises(marks_bridge.MarkBridgeError) as failure:
            reader.turns_payload(room, CLAUDE_SID, position="not-a-record")
    assert failure.value.code == 409 and failure.value.status == "position_unknown"


def _neon_rows(status: str = "DONE") -> list[dict]:
    return [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "created_at": "2026-12-15T10:00:00Z", "content": [{"text": "go"}]},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "RUNNING",
         "created_at": "2026-12-15T10:00:01Z", "content": [{"text": "working"}]},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": status,
         "created_at": "2026-12-15T10:00:02Z", "content": [{"text": "settled"}]},
    ]


def test_neon_running_row_shown_as_written_position_moves_on(tmp_path):
    _ensure_store()
    transcript = _transcript(tmp_path / "neon.jsonl", _neon_rows())
    _insert_session(NEON_SID, "antigravity", transcript_path=str(transcript),
                    engine_session_id=NEON_ENGINE_SID)
    with _room() as room:
        first = reader.turns_payload(room, NEON_SID)
    running = [turn for turn in first["turns"] if turn["seq"] == 1][0]
    assert running["native_status"] == "RUNNING" and running["partial"] is True
    assert running["text"] == "working"
    assert first["position"] == 2

    with _room() as room:
        after = reader.turns_payload(room, NEON_SID, position="1")
    assert [turn["seq"] for turn in after["turns"]] == [2], "the RUNNING row is not re-sent: it holds nothing"
    assert after["position"] == 2


@pytest.mark.parametrize("status", ["DONE", "ERROR", "CANCELED", "INVALID", "RUNNING"])
def test_neon_every_status_shown_none_holds_position(tmp_path, status):
    _ensure_store()
    transcript = _transcript(tmp_path / "neon.jsonl", _neon_rows(status))
    _insert_session(NEON_SID, "antigravity", transcript_path=str(transcript),
                    engine_session_id=NEON_ENGINE_SID)
    with _room() as room:
        payload = reader.turns_payload(room, NEON_SID)
    rows = {turn["seq"]: turn for turn in payload["turns"]}
    assert rows[2]["native_status"] == status
    assert payload["position"] == 2, "no status holds the position"
    assert rows[1]["native_status"] == "RUNNING"


def test_opencode_view_reads_message_route_whole_no_position(tmp_path, monkeypatch):
    _ensure_store()
    _insert_session(OPENCODE_SID, "opencode")

    def test_named_read_conversation(session_id, **_kwargs):
        assert session_id == OPENCODE_SID
        return {"messages": [
            {"id": "msg_user", "type": "user", "time": {"created": 1_800_000_000_000}, "text": "ask"},
            {"id": "msg_reply", "type": "assistant",
             "time": {"created": 1_800_000_001_000, "completed": 1_800_000_002_000},
             "model": {"id": "vendor/model"},
             "content": [{"type": "text", "text": "answered"}]},
        ]}

    monkeypatch.setattr(reader.opencode_records, "read_conversation", test_named_read_conversation)
    with _room() as room:
        first = reader.turns_payload(room, OPENCODE_SID)
        second = reader.turns_payload(room, OPENCODE_SID, position="12345")
    assert [turn["native_turn_id"] for turn in first["turns"]] == ["msg_user", "msg_reply"]
    assert first["position"] is None and second["position"] is None
    assert second["turns"] == first["turns"]
    assert first["turns"][1]["subject"] == f"turn:{OPENCODE_SID}@msg_reply"


def _chunk_row(native: str, call: str, result: str, name: str, payload: bytes, index: int, count: int,
               start: int, end: int) -> str:
    body = payload[start:end].decode("utf-8")
    meta = {
        "s": native, "c": call, "r": result, "t": name,
        "e": {"state": "not_error", "native_error": None},
        "i": index, "n": count, "b": [start, end, len(payload)],
        "h": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16],
    }
    header = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    return f"BEGIN TOOL RESULT DATA v2\n{header}\n{body}\nEND TOOL RESULT DATA · {result} · {index}"


def test_neon_precutover_chunked_result_completes_earlier_item(tmp_path):
    _ensure_store()
    payload = b"the whole tool output, rebuilt from pre-cutover chunks"
    half = len(payload) // 2
    chunks = [
        _chunk_row(NEON_ENGINE_SID, "call_1", "result-1", "run", payload, 0, 2, 0, half),
        _chunk_row(NEON_ENGINE_SID, "call_1", "result-1", "run", payload, 1, 2, half, len(payload)),
    ]
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT",
         "created_at": "2026-12-15T10:00:00Z", "content": [{"text": "go"}]},
        {"step_index": 1, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "created_at": "2026-12-15T10:00:01Z", "content": [{"text": "committed summary"}],
         "tool_calls": [{"id": "call_1", "name": "run", "args": {"x": 1}}]},
        {"step_index": 2, "type": "USER_INPUT", "source": "MODEL",
         "created_at": "2026-12-15T10:00:02Z", "content": [{"text": chunks[0]}]},
        {"step_index": 3, "type": "USER_INPUT", "source": "MODEL",
         "created_at": "2026-12-15T10:00:03Z", "content": [{"text": chunks[1]}]},
    ]
    transcript = _transcript(tmp_path / "neon.jsonl", rows)
    _insert_session(NEON_SID, "antigravity", transcript_path=str(transcript),
                    engine_session_id=NEON_ENGINE_SID)
    with _room() as room:
        whole = reader.turns_payload(room, NEON_SID)
        after = reader.turns_payload(room, NEON_SID, position="1")
        tool = reader.tool_payload(room, NEON_SID, "agy-step-1")
    item = [turn for turn in whole["turns"] if turn["seq"] == 1][0]
    assert item["tools"][0]["out_preview"] == payload.decode("utf-8")
    resent = [turn for turn in after["turns"] if turn["seq"] == 1]
    assert len(resent) == 1, "the chunk rows complete step 1's item, so it is re-sent whole"
    assert resent[0]["tools"][0]["out_preview"] == payload.decode("utf-8")
    assert tool["tool"]["output"] == payload.decode("utf-8")
