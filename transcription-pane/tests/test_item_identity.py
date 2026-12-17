"""One stable item identity: exact provider ids, one message per provider message, one key on every copy.

A Claude assistant message's key is its provider ``message.id`` however many transcript records or blocks it spans; a
user message's is its record ``uuid``; a call's is that message's key plus its ``tool_use_id``; and a session key is
built from the engine's own bare session UUID, never by stripping or guessing an id prefix.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

PANE = Path(__file__).resolve().parents[1]
for _path in (str(PANE), str(PANE.parent / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import claude_reader  # noqa: E402
import item_keys  # noqa: E402

UUID = "4f6a7b80-1234-4c5d-9e01-23456789abcd"


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    folder = tmp_path / "t"
    folder.mkdir(parents=True)
    path = folder / (UUID + ".jsonl")
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _facts(path) -> dict:
    return {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": str(path), "copy": "live"}


def _fragments() -> list[dict]:
    """One assistant message written as two records (text, then a tool call) plus the tool's result record."""
    common = {"type": "assistant", "sessionId": UUID, "timestamp": "2026-12-15T11:00:00Z",
              "version": "2.1.300", "message": {"id": "msg_shared", "role": "assistant", "model": "claude-x"}}
    return [
        {"type": "user", "uuid": "u-1", "parentUuid": None, "sessionId": UUID,
         "timestamp": "2026-12-15T10:59:59Z", "version": "2.1.300",
         "message": {"role": "user", "content": "please look"}},
        {**common, "uuid": "a-text", "parentUuid": "u-1",
         "message": {**common["message"], "content": [{"type": "text", "text": "looking now"}]}},
        {**common, "uuid": "a-tool", "parentUuid": "a-text",
         "message": {**common["message"], "content": [
             {"type": "tool_use", "id": "toolu_42", "name": "Read", "input": {"file_path": "/x"}}]}},
        {"type": "user", "uuid": "u-result", "parentUuid": "a-tool", "sessionId": UUID,
         "timestamp": "2026-12-15T11:00:02Z", "version": "2.1.300",
         "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_42",
                                                   "content": "file body"}]}},
    ]


def test_one_assistant_message_one_key_across_records(tmp_path: Path) -> None:
    page = claude_reader.ClaudeReader().events(_facts(_write(tmp_path, _fragments())))
    session = item_keys.claude_session(UUID)
    assistant = [row for row in page["events"] if row["kind"] == "assistant"]
    assert len(assistant) == 1, "one provider message is one row, however many records carry it"
    row = assistant[0]
    assert row["uuid"] == "msg_shared" and row["rowId"] == "msg_shared"
    assert row["star"]["key"] == item_keys.message_key(session, "msg_shared")
    assert row["calls"][0]["star"]["key"] == item_keys.call_key(session, "msg_shared", "toolu_42")


def test_user_message_key_is_its_record_uuid(tmp_path: Path) -> None:
    page = claude_reader.ClaudeReader().events(_facts(_write(tmp_path, _fragments())))
    user = next(row for row in page["events"] if row["uuid"] == "u-1")
    assert user["star"]["key"] == item_keys.message_key(item_keys.claude_session(UUID), "u-1")


def test_session_id_is_the_exact_provider_uuid(tmp_path: Path) -> None:
    """An id prefix is never stripped or guessed: the caller passes the engine's own bare session UUID."""
    assert item_keys.claude_session(UUID) == f"claude:cc-{UUID}"
    assert item_keys.claude_session("cc-" + UUID) is None
    assert item_keys.claude_session(UUID, "a1b2") == f"claude:cc-{UUID}/agent-a1b2"
    assert item_keys.antigravity_session(UUID) == f"antigravity:agy-{UUID}"
    assert item_keys.antigravity_session("agy-" + UUID) is None
    # A facts bundle whose engine_session_id is not the exact UUID is refused, never reinterpreted.
    facts = {"id": "cc-" + UUID, "engine_session_id": "cc-" + UUID, "transcript_path": None, "copy": "live"}
    try:
        claude_reader.recorded_session(facts)
    except claude_reader.ReaderError as error:
        assert error.code == 400 and "engine_session_id" in str(error)
    else:
        raise AssertionError("a prefixed engine_session_id must be refused")


def test_keys_survive_a_second_read_and_a_historical_identity(tmp_path: Path) -> None:
    """The same transcript read twice yields the same keys, and History's stored native id names the same item."""
    path = _write(tmp_path, _fragments())
    first = claude_reader.ClaudeReader().events(_facts(path))
    second = claude_reader.ClaudeReader().events(_facts(path))
    assert [row["star"]["key"] for row in first["events"] if row.get("star")] == \
           [row["star"]["key"] for row in second["events"] if row.get("star")]
    # A historical copy stores the turn's own native id; the same message key is built from it.
    session = item_keys.claude_session(UUID)
    assert item_keys.message_key(session, "msg_shared") == "item:claude:cc-" + UUID + "@msg_shared"
