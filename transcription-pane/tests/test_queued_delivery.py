"""Dan's mid-turn messages render where they arrived, through the one recognition (D-417 point 2).

The one recognition is ``scripts/claude_records.queued_delivery``; the App's Claude reader projects its items and
never classifies text. A delivered ``queued_command`` is a ``user`` row keyed by its own ``source_uuid`` (so its star
and Refine context resolve on both the live and the historical copy), aliased by its ``delivery_id``, with its typed
origin shown or ``queued`` when the record states none, and a sender read from the recorded lookup or ``not recorded``.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

PANE = Path(__file__).resolve().parents[1]
for _path in (str(PANE), str(PANE.parent / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import claude_records  # noqa: E402
import claude_reader  # noqa: E402
import item_keys  # noqa: E402

UUID = "7a1c2f30-9b4d-4e51-8a10-2f7c9d3b5e61"
MIDTURN = 28


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    folder = tmp_path / "projects" / "-home-dan"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (UUID + ".jsonl")
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _facts(path) -> dict:
    return {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": str(path), "copy": "live"}


def _record(kind: str, uuid: str, parent: str | None, **extra) -> dict:
    return {"type": kind, "uuid": uuid, "parentUuid": parent, "sessionId": UUID,
            "timestamp": "2026-12-15T10:00:00Z", "version": "2.1.300", **extra}


def _turn_rows(count: int = MIDTURN) -> list[dict]:
    """A prompt, then `count` assistant turns each followed by the input that arrived during it."""
    rows = [_record("user", "u-start", None, message={"role": "user", "content": "begin"})]
    parent = "u-start"
    for index in range(count):
        answer = f"a-{index}"
        rows.append(_record("assistant", answer, parent, message={
            "id": f"msg_{index}", "role": "assistant", "model": "claude-x",
            "content": [{"type": "text", "text": f"working {index}"}]}))
        rows.append(_record("attachment", f"at-{index}", answer, attachment={
            "type": "queued_command", "prompt": f"mid-turn message {index}",
            "source_uuid": f"src-{index}", "delivery_id": f"delivery-{index}",
            "commandMode": "relay", "origin": {"kind": "relay"}}))
        parent = f"at-{index}"
    return rows


def _page(path, **facts):
    reader = claude_reader.ClaudeReader()
    return reader.events({**_facts(path), **facts})


def test_manager_session_415_all_28_midturn_messages_render(tmp_path: Path) -> None:
    """All 28 mid-turn inputs of that Manager session render, each in its own place in transcript order."""
    page = _page(_write(tmp_path, _turn_rows()))
    queued = [row for row in page["events"] if row.get("queued")]
    assert len(queued) == MIDTURN
    assert [row["text"] for row in queued] == [f"mid-turn message {index}" for index in range(MIDTURN)]
    assert all(row["kind"] == "user" and row["isMeta"] is False for row in queued)
    # Each one sits between its own assistant turn and the next: transcript order, never appended at the end.
    order = [(row["kind"], row["text"]) for row in page["events"]]
    for index in range(MIDTURN):
        assert order.index(("user", f"mid-turn message {index}")) == order.index(("assistant", f"working {index}")) + 1


def test_no_text_prefix_classification(tmp_path: Path) -> None:
    """A prompt that reads like an interrupt is still Dan's words: the typed fields decide, never the text."""
    rows = [_record("user", "u-1", None, message={"role": "user", "content": "begin"}),
            _record("assistant", "a-1", "u-1", message={
                "id": "msg_1", "role": "assistant", "model": "claude-x",
                "content": [{"type": "text", "text": "answer"}]}),
            _record("attachment", "at-1", "a-1", attachment={
                "type": "queued_command", "prompt": "INTERRUPT: stop and STEER: do this instead",
                "source_uuid": "src-loud", "delivery_id": "delivery-loud"}),
            _record("user", "u-2", "at-1", message={"role": "user", "content": "STEER: a typed prompt"})]
    page = _page(_write(tmp_path, rows))
    queued = next(row for row in page["events"] if row.get("queued"))
    assert queued["text"] == "INTERRUPT: stop and STEER: do this instead"
    assert queued["originKind"] == "queued"          # no typed origin: `queued`, never a text classification
    typed = next(row for row in page["events"] if row["uuid"] == "u-2")
    assert typed["text"] == "STEER: a typed prompt" and typed.get("queued") is not True
    source = (PANE / "claude_reader.py").read_text(encoding="utf-8")
    assert "STEER_PREFIXES" not in source and "STEER_HEAD" not in source
    names = {node.id for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Name)}
    assert not {"STEER_PREFIXES", "STEER_HEAD"} & names


def test_delivery_id_alias_and_source_uuid_identity(tmp_path: Path) -> None:
    """The row's own identity is the source uuid; the delivery id is an alias and never a second id."""
    page = _page(_write(tmp_path, _turn_rows(1)))
    row = next(row for row in page["events"] if row.get("queued"))
    assert row["uuid"] == "src-0" and row["rowId"] == "src-0"
    assert row["aliases"] == ["delivery-0"]
    assert row["deliveryId"] == "delivery-0"
    # The star key is the message key of the source uuid, so the live and historical copies agree on it.
    assert row["star"]["key"] == item_keys.message_key(item_keys.claude_session(UUID), "src-0")
    assert item_keys.parse(row["star"]["key"])[:2] == (f"claude:cc-{UUID}", "src-0")


def test_one_recognition_all_callers(tmp_path: Path, monkeypatch) -> None:
    """The reader renders a queued row only through claude_records.queued_delivery's answer."""
    calls = []
    original = claude_records.queued_delivery

    def counted(record):
        result = original(record)
        calls.append(result)
        return result

    monkeypatch.setattr(claude_records, "queued_delivery", counted)
    page = _page(_write(tmp_path, _turn_rows(2)))
    assert len([result for result in calls if result]) == 2
    assert len([row for row in page["events"] if row.get("queued")]) == 2

    monkeypatch.setattr(claude_records, "queued_delivery", lambda record: None)
    blind = _page(_write(tmp_path, _turn_rows(2)))
    assert not [row for row in blind["events"] if row.get("queued")]
    # One recognition, one owner: neither App reader recognises an attachment itself.
    for name in ("claude_reader.py", "claude_glance.py"):
        source = (PANE / name).read_text(encoding="utf-8")
        assert "queued_command" not in source, name
