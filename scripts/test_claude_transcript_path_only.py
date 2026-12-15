"""A Claude conversation opens at the one path Room recorded, and the copy is chosen once from recorded facts.

No reader here scans a history folder, encodes a cwd, or falls back from a failed live read to History. The one source
decision is ``history_archive.select_copy``; a missing recorded path is the decoder's own ``copy_unavailable``; and a
live read error fails by name with the path and line it refused.

``oc_claude_view``'s own half of this rule (::test_oc_claude_view_uses_room_transcript_path_no_scan) belongs to that
script's owner: scripts/oc_claude_view.py is outside this checkpoint's write grant.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PANE = REPO / "transcription-pane"
for _path in (str(PANE), str(REPO / "scripts")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import claude_records  # noqa: E402
import claude_reader  # noqa: E402
import history_archive  # noqa: E402
import note_context  # noqa: E402

UUID = "5d4e3f20-aaaa-4bbb-8ccc-9ddd0eeeff00"
KEY = "claude:cc-" + UUID


def _write(tmp_path: Path, rows: list[dict], name: str = UUID + ".jsonl") -> Path:
    folder = tmp_path / "projects" / "-some-cwd"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text("\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8")
    return path


def _rows(text: str = "the recorded words") -> list[dict]:
    return [
        {"type": "user", "uuid": "u-1", "parentUuid": None, "sessionId": UUID,
         "timestamp": "2026-12-15T12:00:00Z", "version": "2.1.300",
         "message": {"role": "user", "content": text}},
    ]


def _facts(path) -> dict:
    return {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": str(path), "copy": "live"}


def test_claude_reader_uses_room_transcript_path_no_cwd_guess(tmp_path: Path) -> None:
    """Two same-named transcripts: the recorded path decides, and a cwd hint is never used to find one."""
    recorded = _write(tmp_path / "recorded", _rows("from the recorded path"))
    _write(tmp_path / "other", _rows("from some other folder"))
    facts = {**_facts(recorded), "cwd": str(tmp_path / "other")}
    page = claude_reader.ClaudeReader().events(facts)
    assert [row["text"] for row in page["events"]] == ["from the recorded path"]
    source = (PANE / "claude_reader.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    assert not [node for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "scandir"]
    for banned in (".claude/projects", "st_mtime", ".glob("):
        assert banned not in source, banned
    assert "cwd" not in claude_reader.recorded_session({"id": "cc-x", "engine_session_id": UUID,
                                                       "transcript_path": str(recorded), "copy": "live"})


def test_missing_transcript_path_returns_copy_unavailable(tmp_path: Path) -> None:
    facts = {"id": "cc-" + UUID, "engine_session_id": UUID, "transcript_path": None, "copy": "live"}
    try:
        claude_reader.ClaudeReader().events(facts)
    except claude_records.CopyUnavailableError as error:
        assert error.code == "copy_unavailable"
    else:
        raise AssertionError("a session with no recorded transcript answers copy_unavailable, never History")


def test_closed_precutover_session_reads_labelled_historical_copy(tmp_path: Path) -> None:
    decision = history_archive.select_copy(KEY, {"transcript_path": None, "close_requested_at": 100.0})
    assert decision["copy"] == "historical"
    assert "close requested" in decision["reason"]
    # Every History answer is the closed, labelled copy field; no live-shaped page carries it.
    assert history_archive._answer("complete")["copy"] == "historical"
    live = claude_reader.ClaudeReader().events(_facts(_write(tmp_path, _rows())))
    assert live["copy"] == "live"


def test_live_read_error_fails_by_name_not_history(tmp_path: Path) -> None:
    broken = _write(tmp_path, _rows())
    broken.write_text('{"type": "user", "uuid": "u-1"}\nnot json at all\n', encoding="utf-8")
    try:
        claude_reader.ClaudeReader().events(_facts(broken))
    except claude_records.ClaudeReadError as error:
        assert error.code == "read_failed"
        assert str(broken) in str(error) and "line 2" in str(error)
    else:
        raise AssertionError("a malformed live transcript must fail by name, never fall back to History")
    # The recorded facts still say live: the failure was not allowed to change the source.
    assert history_archive.select_copy(KEY, {"transcript_path": str(broken), "close_requested_at": None})["copy"] == "live"


def test_unrowed_id_with_history_record_reads_labelled_copy() -> None:
    decision = history_archive.select_copy(KEY, None, exists=lambda key: key == KEY)
    assert decision["copy"] == "historical" and "History record" in decision["reason"]
    try:
        history_archive.select_copy(KEY, None, exists=lambda key: False)
    except claude_reader.ReaderError as error:
        assert error.code == 404 and error.status == "no_session_row"
    else:
        raise AssertionError("an id with neither a Room row nor an archived copy answers no_session_row")


def test_note_context_one_source_no_candidate_loop(tmp_path: Path) -> None:
    import inspect
    assert "candidates" not in inspect.signature(note_context.build).parameters
    assert "candidates" not in inspect.signature(note_context.session).parameters
    facts = _facts(_write(tmp_path, _rows("a note's own conversation")))
    reader = claude_reader.ClaudeReader()

    def read_page(backend, address, start, cursor=None, file_epoch=None):
        return reader.events(facts, cursor=cursor, from_seq=start) if cursor is None else reader.events(facts, cursor=cursor)

    reply = note_context.session(("claude", ["cc-" + UUID]), read_page, "whole", 50 * 1024)
    assert reply["copy"] == "live" and reply["unavailable"] is None
    assert reply["history"] == "[USER]\na note's own conversation"

    def failing(backend, address, start, cursor=None, file_epoch=None):
        raise claude_reader.ReaderError(502, "read-failure", "this copy could not be read")

    try:
        note_context.session(("claude", ["cc-" + UUID]), failing, "whole", 50 * 1024)
    except claude_reader.ReaderError as error:
        assert error.status == "read-failure"
    else:
        raise AssertionError("a failed read of the one source must propagate, never try a second copy")
