"""The App keeps no copy of session context: it shows the stored fields, and its own reads carry none (9f's plugin check
belongs to the plugin; this file checks the App's side).

The deleted App copies are `claude_live._host_context_readout`/`_row_context`, `claude_reader.{context_report,
transcript_context,context_readout_for_uuid}` and `opencode_managers.occupancy`; the App projects a conversation's own
rows, and its Refine history is prose only. The live-versus-historical decision is one recorded-facts rule,
`history_archive.select_copy`, never a candidate loop.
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

import claude_reader  # noqa: E402
import history_archive  # noqa: E402
import note_context  # noqa: E402

UUID = "9b8c7d60-1111-4222-8333-444455556666"
DELETED = ("context_report", "transcript_context", "context_readout_for_uuid", "_compose_context",
           "_shared_context", "_context_unavailable")


def _write(tmp_path: Path, rows: list[dict]) -> Path:
    folder = tmp_path / "t"
    folder.mkdir(parents=True)
    path = folder / (UUID + ".jsonl")
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _rows() -> list[dict]:
    return [
        {"type": "user", "uuid": "u-1", "parentUuid": None, "sessionId": UUID,
         "timestamp": "2026-12-15T09:00:00Z", "version": "2.1.300",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a-1", "parentUuid": "u-1", "sessionId": UUID,
         "timestamp": "2026-12-15T09:00:01Z", "version": "2.1.300",
         "message": {"id": "msg_1", "role": "assistant", "model": "claude-x",
                     "content": [{"type": "text", "text": "hi"}]}},
    ]


def _facts(path) -> dict:
    return {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": str(path), "copy": "live"}


def test_refine_before_cut_uses_the_recorded_conversation(tmp_path):
    rows = _rows() + [
        {"type": "user", "uuid": "u-2", "message": {"role": "user", "content": "later question"}},
        {"type": "assistant", "uuid": "a-2", "message": {
            "id": "msg_2", "role": "assistant", "content": [{"type": "text", "text": "later answer"}]}},
    ]
    reader = claude_reader.ClaudeReader()
    page = reader.events(_facts(_write(tmp_path, rows)))
    reply = reader.context(page["targetRef"], 0, history_mode="whole", before="u-2")
    assert "[USER]\nhello" in reply["text"] and "[ASSISTANT]\nhi" in reply["text"]
    assert "later question" not in reply["text"] and "later answer" not in reply["text"]


def test_refine_before_the_first_record_is_empty(tmp_path):
    reader = claude_reader.ClaudeReader()
    page = reader.events(_facts(_write(tmp_path, _rows())))
    reply = reader.context(page["targetRef"], 0, history_mode="whole", before="u-1")
    assert reply["text"] == "" and reply["historyBoundaries"] == []


def test_conversation_page_carries_no_context_readout(tmp_path: Path) -> None:
    page = claude_reader.ClaudeReader().events(_facts(_write(tmp_path, _rows())))
    assert "contextReadout" not in page and "contextIdentity" not in page
    source = (PANE / "claude_reader.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert not set(DELETED) & names, sorted(set(DELETED) & names)


def test_refine_history_is_prose_only_from_rows(tmp_path: Path) -> None:
    path = _write(tmp_path, _rows())
    reader = claude_reader.ClaudeReader()
    page = reader.events(_facts(path))
    context = reader.context(page["targetRef"], 0, budget_bytes=50 * 1024, history_mode="whole")
    assert context["text"] == "[USER]\nhello\n\n---\n\n[ASSISTANT]\nhi"
    assert context["turns"] == 2 and context["users"] == 1
    for absent in ("occupancy_tokens", "window_tokens", "fraction_used", "context_tokens"):
        assert absent not in context
    glance_source = (PANE / "claude_glance.py").read_text(encoding="utf-8")
    assert "_host_context_readout" not in glance_source and "_row_context" not in glance_source


def test_note_context_takes_one_source_and_never_falls_back() -> None:
    import inspect
    build = inspect.signature(note_context.build)
    session = inspect.signature(note_context.session)
    assert "candidates" not in build.parameters and "source" in build.parameters
    assert "candidates" not in session.parameters and "source" in session.parameters
    assert note_context.source_copy(("claude", ["cc-x"])) == "live"
    assert note_context.source_copy(("history", ["claude:cc-x"])) == "historical"

    def failing_read_page(backend, address, start, cursor=None, file_epoch=None):
        raise claude_reader.ReaderError(502, "read-failure", "the copy could not be read")

    try:
        note_context.build(f"item:claude:cc-{UUID}@m/1", {"availability": "full"}, {"kind": "call"},
                           ("claude", ["cc-" + UUID]), failing_read_page, "whole", 50 * 1024)
    except claude_reader.ReaderError as error:
        assert error.status == "read-failure"
    else:
        raise AssertionError("a read error on the one source must propagate, never become an unavailable reply")


def test_select_copy_decides_from_recorded_facts_only() -> None:
    # Recorded live_state and purge decide live vs historical ([ap:40QKKD] rev 4 §§2.1, 6.2).
    key = "claude:cc-" + UUID
    live = history_archive.select_copy(key, {"transcript_path": "/t/x.jsonl", "live_state": "running"})
    assert live["copy"] == "live" and live["reason"] == "recorded transcript_path"
    pre_c7 = history_archive.select_copy(key, {"transcript_path": None, "live_state": "stopped"})
    assert pre_c7["copy"] == "historical" and "stopped" in pre_c7["reason"]
    purged = history_archive.select_copy(key, {"transcript_path": "/t/x.jsonl", "purge": {"state": "purged"}})
    assert purged["copy"] == "historical" and purged["reason"] == "purged"
    # A running session whose process is gone stays live: its reader answers copy_unavailable, never History.
    gone = history_archive.select_copy(key, {"transcript_path": None, "stopped_at": 5.0, "stop_kind": "done",
                                             "live_state": "running"})
    assert gone["copy"] == "live", "a gone running session must never silently fall back to History"
    fresh = history_archive.select_copy(key, {"transcript_path": None, "live_state": "running"})
    assert fresh["copy"] == "live", "a running session with no input yet is live; its reader answers copy_unavailable"
    unrowed = history_archive.select_copy(key, None, exists=lambda candidate: candidate == key)
    assert unrowed["copy"] == "historical"
    assert history_archive._answer("complete")["copy"] == "historical"
    try:
        history_archive.select_copy(key, None, exists=lambda candidate: False)
    except claude_reader.ReaderError as error:
        assert error.code == 404 and error.status == "no_session_row"
    else:
        raise AssertionError("an id with neither a session nor an archived copy answers 404")
