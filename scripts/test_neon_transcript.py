"""Disjoint unit tests for scripts/agy_records.py using tmp_path fixtures only.

Verifies packet-u3u9-seam ([ap:I2S0OX] + veto note 2): live retained tool bodies are read
exclusively through Unit 3's agy_result_codec.retained_body(run_dir, tool_call_id) keyed
strictly by the row's typed tool_call_id (never a regex on [result-...]).

Note: usage_db_neon ledger tests (::test_usage_db_neon_counts_from_planner_and_checkpoint_rows
and ::test_no_host_db_or_scalar_cache) belong to checkpoint 9d once usage_db_neon rewires
onto agy_records.
"""
from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
import sys
import uuid

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import agy_records as ar  # noqa: E402

HOST_UUID = "11111111-2222-3333-4444-555555555555"
HOST_SID = f"agy-{HOST_UUID}"
NATIVE_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
STAMP = "2026-12-15T04:00:00Z"


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _expect_error(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f"Expected {exc_type.__name__} to be raised")


def _make_btrd_v2_frames(
    *,
    native: str,
    call_id: str,
    result_id: str,
    tool_name: str,
    chunks: list[str],
    error_state: str = "not_error",
) -> list[str]:
    encoded = [c.encode("utf-8") for c in chunks]
    total = sum(len(b) for b in encoded)
    frames: list[str] = []
    pos = 0
    for idx, (text_piece, raw_piece) in enumerate(zip(chunks, encoded)):
        end = pos + len(raw_piece)
        header = json.dumps(
            {
                "s": native,
                "c": call_id,
                "r": result_id,
                "t": tool_name,
                "e": {"state": error_state, "native_error": None},
                "i": idx,
                "n": len(chunks),
                "b": [pos, end, total],
                "h": hashlib.sha256(raw_piece).hexdigest()[:16],
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        frame = (
            f"BEGIN TOOL RESULT DATA v2\n{header}\n{text_piece}\n"
            f"END TOOL RESULT DATA · {result_id} · {idx}"
        )
        frames.append(frame)
        pos = end
    return frames


def _make_btrd_v1_frames(
    *,
    native: str,
    call_id: str,
    result_id: str,
    tool_name: str,
    chunks: list[str],
) -> list[str]:
    encoded = [c.encode("utf-8") for c in chunks]
    full_raw = b"".join(encoded)
    full_sha = hashlib.sha256(full_raw).hexdigest()
    total = len(full_raw)
    frames: list[str] = []
    pos = 0
    for idx, (text_piece, raw_piece) in enumerate(zip(chunks, encoded)):
        end = pos + len(raw_piece)
        frame = "\n".join(
            [
                "BEGIN TOOL RESULT DATA",
                f"native_session_id: {native}",
                f"tool_call_id: {call_id}",
                f"result_id: {result_id}",
                f"tool_name: {tool_name}",
                'original_error: {"state":"not_error","native_error":null}',
                f"chunk: {idx} of {len(chunks)}",
                f"UTF-8 byte range: [{pos}, {end})",
                f"source bytes: {total}; source SHA-256: {full_sha}",
                f"chunk SHA-256: {hashlib.sha256(raw_piece).hexdigest()}",
                ar._BTRD_AUTHORITY,
                f"{text_piece}\nEND TOOL RESULT DATA · {result_id} · {idx}",
            ]
        )
        frames.append(frame)
        pos = end
    return frames


def _stub_retained_body(monkeypatch, mapping: dict[tuple[Path, str], bytes | Exception | None]):
    """Bind a test double onto the real claude_headless.agy_result_codec module (no fake sys.modules)."""
    from claude_headless import agy_result_codec

    calls: list[tuple[Path, str]] = []

    def _retained_body(run_dir: Path | str, tool_call_id: str) -> bytes | None:
        key = (Path(run_dir), tool_call_id)
        calls.append(key)
        val = mapping.get(key)
        if isinstance(val, Exception):
            raise val
        return val

    monkeypatch.setattr(agy_result_codec, "retained_body", _retained_body, raising=False)
    return calls


def test_neon_conversation_from_reported_transcript_full(tmp_path: Path) -> None:
    missing = tmp_path / "missing_transcript_full.jsonl"
    err = _expect_error(
        ar.CopyUnavailableError,
        ar.read_conversation,
        missing,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err.code == "copy_unavailable"

    err_none = _expect_error(
        ar.CopyUnavailableError,
        ar.read_conversation,
        None,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_none.code == "copy_unavailable"

    folder = tmp_path / "dir_not_file"
    folder.mkdir()
    err_dir = _expect_error(
        ar.CopyUnavailableError,
        ar.read_conversation,
        folder,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_dir.code == "copy_unavailable"

    path = _write_jsonl(
        tmp_path / "transcript_full.jsonl",
        [
            {
                "step_index": 0,
                "type": "USER_INPUT",
                "source": "USER_EXPLICIT",
                "status": "DONE",
                "content": "<USER_REQUEST>\nHello Neon\n</USER_REQUEST>\n<META>ignore</META>",
                "created_at": STAMP,
            },
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
                "thinking": "Planning tool call.",
                "content": "Running tool.",
                "tool_calls": [{"id": "call-1", "name": "read_file", "args": {"path": "/a"}}],
                "input_tokens": 120,
                "cache_read_tokens": 880,
                "output_tokens": 35,
                "created_at": STAMP,
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-1",
                "content": "inline output ok",
                "created_at": STAMP,
            },
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "ERROR",
                "model": "gemini-4-neon-xhigh",
                "content": "partial before error",
                "input_tokens": 200,
                "cache_read_tokens": 900,
                "output_tokens": 14,
                "created_at": STAMP,
            },
            {
                "step_index": 4,
                "type": "SYSTEM_MESSAGE",
                "source": "SYSTEM",
                "status": "DONE",
                "content": "system notice",
                "created_at": STAMP,
            },
        ],
    )

    conv = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert conv["engine_session_id"] == NATIVE_UUID
    assert conv["host_session_id"] == HOST_SID
    assert conv["position"] == 4
    assert conv["total_rows"] == 5

    rows = conv["rows"]
    assert rows[0]["kind"] == "user"
    assert rows[0]["sender"] == "not recorded"
    assert rows[0]["text"] == "Hello Neon"

    assert rows[1]["kind"] == "assistant"
    assert rows[1]["thinking"] == "Planning tool call."
    assert rows[1]["text"] == "Running tool."
    assert rows[1]["model"] == "gemini-4-neon-xhigh"
    assert rows[1]["tool_calls"] == [{"id": "call-1", "name": "read_file", "args": {"path": "/a"}}]
    assert rows[1]["usage"] == {"input_tokens": 120, "cache_read_tokens": 880, "output_tokens": 35}

    assert rows[2]["kind"] == "assistant"
    assert rows[2]["calls"][0]["name"] == "read_file"
    assert rows[2]["calls"][0]["outputSource"] == "committed-step"
    assert rows[2]["_tool_bodies"][0]["output"] == "inline output ok"
    assert rows[2]["_tool_bodies"][0]["input"] == '{"path":"/a"}'

    assert rows[3]["kind"] == "assistant"
    assert rows[3]["native_status"] == "ERROR"
    assert rows[3]["usage"] == {"input_tokens": 200, "cache_read_tokens": 900, "output_tokens": 14}

    assert rows[4]["kind"] == "meta"
    assert rows[4]["isMeta"] is True

    # Exact UUIDv5 parity with marks_bridge.agy_row_uuid formula.
    for row in rows:
        expected_uuid = str(
            uuid.uuid5(
                uuid.UUID(HOST_UUID),
                json.dumps([NATIVE_UUID, row["step_index"]], ensure_ascii=False, sort_keys=True, separators=(",", ":")),
            )
        )
        assert row["uuid"] == expected_uuid
        assert row["subject"] == f"turn:{HOST_SID}@{expected_uuid}"
        assert ar.agy_row_uuid(HOST_UUID, NATIVE_UUID, row["step_index"]) == expected_uuid


def test_agy_records_exact_path_no_glob_no_env_no_room(tmp_path: Path) -> None:
    source_path = SCRIPTS_DIR / "agy_records.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(source_path))

    stdlib = sys.stdlib_module_names
    imported_roots: set[str] = set()
    imported_from: list[tuple[str, tuple[str, ...]]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module
            imported_roots.add(node.module.split(".")[0])
            imported_from.append((node.module, tuple(alias.name for alias in node.names)))
        elif isinstance(node, ast.ExceptHandler):
            assert node.type is not None, "bare except is forbidden"
            if isinstance(node.type, ast.Name):
                assert node.type.id != "ImportError"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in {"glob", "rglob", "scandir", "environ", "getenv", "st_mtime", "st_mtime_ns", "sleep"}
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                assert kw.arg != "timeout"

    assert imported_roots <= (stdlib | {"claude_headless"})
    non_stdlib_from = [(mod, names) for mod, names in imported_from if mod.split(".")[0] not in stdlib]
    assert non_stdlib_from == [("claude_headless", ("agy_result_codec",))]
    assert "sqlite3" not in imported_roots
    for forbidden in (
        "Room",
        "host.sqlite3",
        "OC_CLAUDE_STATE_ROOT",
        "OC_AGY_BRAIN_ROOT",
        "hooks.bin",
        "generation-",
        "brains",
        "native-acp",
        "read_synthetic_steps",
        "record" + "_kind",
        "manifest.json",
        "original.bin",
        "queue.json",
        "_parse_manifest",
        "_read_retained_manifest",
    ):
        assert forbidden not in source

    # Runtime proof: another valid transcript sitting in the same directory is never scanned or discovered.
    sibling = tmp_path / "transcript_full.jsonl"
    _write_jsonl(
        sibling,
        [{"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "hi"}],
    )
    err = _expect_error(
        ar.CopyUnavailableError,
        ar.read_conversation,
        tmp_path / "nonexistent.jsonl",
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=tmp_path,
    )
    assert err.code == "copy_unavailable"


def test_running_row_shown_as_written_never_superseded(tmp_path: Path) -> None:
    path = _write_jsonl(
        tmp_path / "running.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "go"},
            {"step_index": 1, "type": "GENERIC", "source": "MODEL", "status": "RUNNING", "content": "started bg"},
            {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "CANCELED", "content": "canceled"},
            {"step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "INVALID", "content": "invalid"},
            {"step_index": 4, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "next"},
        ],
    )
    full = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert full["position"] == 4
    running_row = full["rows"][1]
    assert running_row["status"] == "RUNNING"
    assert running_row["native_status"] == "RUNNING"
    assert running_row["partial"] is True
    assert running_row["calls"][0]["status"] == "running"
    assert [r["native_status"] for r in full["rows"]] == ["DONE", "RUNNING", "CANCELED", "INVALID", "DONE"]

    # Cursor moves past the RUNNING row; it never holds position.
    delta = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        after_step=1,
    )
    assert [r["step_index"] for r in delta["rows"]] == [2, 3, 4]
    assert delta["position"] == 4


def test_checkpoint_keeps_its_kind(tmp_path: Path) -> None:
    path = _write_jsonl(
        tmp_path / "checkpoint.jsonl",
        [
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
                "content": "answer",
                "input_tokens": 100,
                "cache_read_tokens": 400,
                "output_tokens": 25,
                "created_at": STAMP,
            },
            {
                "step_index": 2,
                "type": "CHECKPOINT",
                "source": "SYSTEM",
                "status": "DONE",
                "model": "should-never-surface-as-billed-model",
                "content": "compacted summary",
                "input_tokens": 15,
                "cache_read_tokens": 500,
                "output_tokens": 4,
                "created_at": STAMP,
            },
        ],
    )
    conv = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    planner, checkpoint = conv["rows"]
    assert planner["kind"] == "assistant"
    assert planner["model"] == "gemini-4-neon-xhigh"
    assert checkpoint["kind"] == "checkpoint"
    assert checkpoint["model"] is None
    assert checkpoint["usage"] == {"input_tokens": 15, "cache_read_tokens": 500, "output_tokens": 4}
    assert checkpoint["text"] == "compacted summary"


def test_neon_precutover_chunked_result_completes_earlier_item(tmp_path: Path) -> None:
    rid_v2 = "result-11111111-2222-3333-4444-555555555555"
    pieces_v2 = ["First chunk αβγ\n", "Second chunk δεζ\n"]
    frames_v2 = _make_btrd_v2_frames(
        native=NATIVE_UUID,
        call_id="call-chunk-v2",
        result_id=rid_v2,
        tool_name="mcp_workflowy_node",
        chunks=pieces_v2,
    )

    rid_v1 = "result-99999999-8888-7777-6666-555555555555"
    pieces_v1 = ["Legacy v1 part 1\n", "Legacy v1 part 2\n"]
    frames_v1 = _make_btrd_v1_frames(
        native=NATIVE_UUID,
        call_id="call-chunk-v1",
        result_id=rid_v1,
        tool_name="mcp_workflowy_anchor",
        chunks=pieces_v1,
    )

    path = _write_jsonl(
        tmp_path / "chunked.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "read"},
            {
                "step_index": 1,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-chunk-v2",
                "content": f"[{rid_v2}] retained, not yet delivered",
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-chunk-v1",
                "content": f"[{rid_v1}] retained, not yet delivered",
            },
            {
                "step_index": 3,
                "type": "USER_INPUT",
                "source": "SYSTEM_SDK",
                "status": "DONE",
                "content": f"<USER_REQUEST>\n{frames_v2[0]}\n</USER_REQUEST>",
            },
            {
                "step_index": 4,
                "type": "USER_INPUT",
                "source": "SYSTEM_SDK",
                "status": "DONE",
                "content": f"<USER_REQUEST>\n{frames_v2[1]}\n</USER_REQUEST>",
            },
            {
                "step_index": 5,
                "type": "USER_INPUT",
                "source": "SYSTEM_SDK",
                "status": "DONE",
                "content": f"<USER_REQUEST>\n{frames_v1[0]}\n</USER_REQUEST>",
            },
            {
                "step_index": 6,
                "type": "USER_INPUT",
                "source": "SYSTEM_SDK",
                "status": "DONE",
                "content": f"<USER_REQUEST>\n{frames_v1[1]}\n</USER_REQUEST>",
            },
        ],
    )

    # Reading after step 2 must re-emit steps 1 and 2 whole (completed by chunks at steps 3..6) plus steps 3..6.
    delta = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        after_step=2,
    )
    assert [r["step_index"] for r in delta["rows"]] == [1, 2, 3, 4, 5, 6]
    assert delta["rows"][0]["_tool_bodies"][0]["output"] == "".join(pieces_v2)
    assert delta["rows"][0]["calls"][0]["outputSource"] == "transcript-chunks"
    assert delta["rows"][1]["_tool_bodies"][0]["output"] == "".join(pieces_v1)
    assert delta["rows"][1]["calls"][0]["outputSource"] == "transcript-chunks"
    assert delta["rows"][2]["result_frame"] is True

    # Corrupt/duplicated chunks fail loudly with AgyIntegrityError.
    dup_chunks = [ar.result_chunk(frames_v2[0], NATIVE_UUID), ar.result_chunk(frames_v2[0], NATIVE_UUID)]
    err_dup = _expect_error(ar.AgyIntegrityError, ar._reconstruct, dup_chunks)
    assert err_dup.code == "integrity_mismatch"


def test_retained_original_through_unit3_interface(tmp_path: Path, monkeypatch) -> None:
    """Verify seam LOCK [ap:I2S0OX] + veto note 2: Unit 3's agy_result_codec.retained_body(run_dir, tool_call_id)."""
    rid = "result-aaaaaaaa-1111-2222-3333-444444444444"
    original_text = "Full retained tool output with unicode ✓\nLine 2.\n"
    original_bytes = original_text.encode("utf-8")
    run_ok = tmp_path / "run_ok"
    run_bad_utf8 = tmp_path / "run_bad_utf8"
    run_err = tmp_path / "run_err"

    calls = _stub_retained_body(
        monkeypatch,
        {
            (run_ok, "call-ret"): original_bytes,
            (run_bad_utf8, "call-ret"): b"\xff\xfe\xfd",
            (run_err, "call-ret"): PermissionError("denied"),
        },
    )

    path = _write_jsonl(
        tmp_path / "retained_only.jsonl",
        [
            {
                "step_index": 0,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-ret",
                "content": f"[{rid}] retained preview text",
            }
        ],
    )

    conv = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=run_ok,
    )
    body = conv["rows"][0]["_tool_bodies"][0]
    assert body["output"] == original_text
    assert body["outputSource"] == "retained-original"
    assert conv["rows"][0]["calls"][0]["outputBytes"] == len(original_bytes)
    assert body["preview"] is None
    assert calls == [(run_ok, "call-ret")]

    # Pure u3i row (no [result-...] pointer text at all): still resolved by typed tool_call_id.
    no_ptr_path = _write_jsonl(
        tmp_path / "retained_no_ptr.jsonl",
        [
            {
                "step_index": 0,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-ret",
                "content": "trimmed preview without pointer",
            }
        ],
    )
    conv_no_ptr = ar.read_conversation(
        no_ptr_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=run_ok,
    )
    assert conv_no_ptr["rows"][0]["_tool_bodies"][0]["output"] == original_text
    assert conv_no_ptr["rows"][0]["_tool_bodies"][0]["outputSource"] == "retained-original"

    # Invalid UTF-8 bytes returned by retained_body -> AgyIntegrityError.
    err_utf8 = _expect_error(
        ar.AgyIntegrityError,
        ar.read_conversation,
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=run_bad_utf8,
    )
    assert err_utf8.code == "integrity_mismatch"

    # Any non-missing error from retained_body propagates visibly by name (never swallowed).
    _expect_error(
        PermissionError,
        ar.read_conversation,
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=run_err,
    )

    # Veto note 2: a row with [result-...] text and NO typed tool_call_id NEVER calls retained_body.
    calls.clear()
    untyped_path = _write_jsonl(
        tmp_path / "untyped_pointer.jsonl",
        [
            {
                "step_index": 0,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "content": f"[{rid}] retained preview without typed call id",
            }
        ],
    )
    conv_untyped = ar.read_conversation(
        untyped_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=run_ok,
    )
    assert calls == []
    assert conv_untyped["rows"][0]["_tool_bodies"][0]["output"] == "tool output not known"
    assert conv_untyped["rows"][0]["_tool_bodies"][0]["previewLabel"] == "preview"


def test_tool_output_not_known_only_when_absent_everywhere(tmp_path: Path, monkeypatch) -> None:
    rid = "result-bbbbbbbb-1111-2222-3333-444444444444"
    preview_text = f"[{rid}] truncated preview from native step"

    absent_path = _write_jsonl(
        tmp_path / "absent.jsonl",
        [
            {
                "step_index": 0,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-abs",
                "content": preview_text,
            }
        ],
    )
    conv_none = ar.read_conversation(
        absent_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    row = conv_none["rows"][0]
    body = row["_tool_bodies"][0]
    assert body["output"] == "tool output not known"
    assert body["outputSource"] == "not_known"
    assert body["preview"] == preview_text
    assert body["previewLabel"] == "preview"
    assert row["calls"][0]["outputSource"] == "not_known"
    assert row["calls"][0]["preview"] == preview_text
    assert row["calls"][0]["previewLabel"] == "preview"

    frames = _make_btrd_v2_frames(
        native=NATIVE_UUID,
        call_id="call-abs",
        result_id=rid,
        tool_name="mcp_workflowy_node",
        chunks=["part-1", "part-2"],
    )
    partial_path = _write_jsonl(
        tmp_path / "partial_chunks.jsonl",
        [
            {
                "step_index": 0,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-abs",
                "content": preview_text,
            },
            {"step_index": 1, "type": "USER_INPUT", "source": "SYSTEM_SDK", "status": "DONE", "content": frames[0]},
        ],
    )
    empty_retained = tmp_path / "empty_retained"
    has_retained = tmp_path / "has_retained"
    _stub_retained_body(
        monkeypatch,
        {
            (empty_retained, "call-abs"): None,
            (has_retained, "call-abs"): b"part-1part-2",
        },
    )

    conv_partial = ar.read_conversation(
        partial_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=empty_retained,
    )
    assert conv_partial["rows"][0]["_tool_bodies"][0]["output"] == "tool output not known"
    assert conv_partial["rows"][0]["_tool_bodies"][0]["preview"] == preview_text
    assert conv_partial["rows"][0]["_tool_bodies"][0]["previewLabel"] == "preview"

    conv_present = ar.read_conversation(
        partial_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=has_retained,
    )
    assert conv_present["rows"][0]["_tool_bodies"][0]["output"] == "part-1part-2"
    assert conv_present["rows"][0]["_tool_bodies"][0]["outputSource"] == "retained-original"


def test_neon_step_order_corrupt_jsonl_and_position_unknown(tmp_path: Path) -> None:
    # Duplicate step_index -> step_order_invalid.
    dup = _write_jsonl(
        tmp_path / "dup.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "a"},
            {"step_index": 0, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "b"},
        ],
    )
    err_dup = _expect_error(
        ar.AgyReadError,
        ar.read_conversation,
        dup,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_dup.code == "step_order_invalid"

    # Decreasing step_index -> step_order_invalid.
    dec = _write_jsonl(
        tmp_path / "dec.jsonl",
        [
            {"step_index": 2, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "a"},
            {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "b"},
        ],
    )
    err_dec = _expect_error(
        ar.AgyReadError,
        ar.read_conversation,
        dec,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_dec.code == "step_order_invalid"

    # Boolean/missing step_index -> step_order_invalid.
    bad_step = _write_jsonl(
        tmp_path / "bad_step.jsonl",
        [{"step_index": True, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "a"}],
    )
    err_bool = _expect_error(
        ar.AgyReadError,
        ar.read_conversation,
        bad_step,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_bool.code == "step_order_invalid"

    # Corrupt JSONL -> read_failed naming exact path and 1-based line.
    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text('{"step_index":0,"type":"USER_INPUT"}\n{broken\n', encoding="utf-8")
    err_corrupt = _expect_error(
        ar.AgyReadError,
        ar.read_conversation,
        corrupt,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
    )
    assert err_corrupt.code == "read_failed"
    assert err_corrupt.path == str(corrupt)
    assert err_corrupt.line == 2
    assert f"{corrupt}:2" in str(err_corrupt)

    # Unknown after_step -> position_unknown (never silently re-reads from step 0).
    valid = _write_jsonl(
        tmp_path / "valid.jsonl",
        [
            {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE", "content": "a"},
            {"step_index": 2, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "b"},
        ],
    )
    err_pos = _expect_error(
        ar.PositionUnknownError,
        ar.read_conversation,
        valid,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        after_step=1,
    )
    assert err_pos.code == "position_unknown"


def _step_user(step: int, text: str = "prompt", *, source: str = "USER_EXPLICIT") -> dict:
    return {
        "step_index": step,
        "type": "USER_INPUT",
        "source": source,
        "status": "DONE",
        "content": text,
        "created_at": STAMP,
    }


def _step_planner(step: int, text: str = "plan", *, tc: int = 0) -> dict:
    row: dict = {
        "step_index": step,
        "type": "PLANNER_RESPONSE",
        "source": "MODEL",
        "status": "DONE",
        "model": "gemini-4-neon-xhigh",
        "content": text,
        "input_tokens": 100,
        "cache_read_tokens": 900,
        "output_tokens": 20,
        "created_at": STAMP,
    }
    if tc > 0:
        row["tool_calls"] = [
            {"id": f"call-{step}-{i}", "name": "read_file", "args": {"i": i}}
            for i in range(tc)
        ]
    return row


def _step_generic(
    step: int,
    status: str = "DONE",
    *,
    source: str = "MODEL",
    content: str = "tool out",
    tool_call_id: str | None = None,
) -> dict:
    row: dict = {
        "step_index": step,
        "type": "GENERIC",
        "source": source,
        "status": status,
        "content": content,
        "created_at": STAMP,
    }
    if tool_call_id is not None:
        row["tool_call_id"] = tool_call_id
    return row


def test_parallel_generic_batches_all_six_observed_shapes_and_stable_uuids(tmp_path: Path) -> None:
    """T1: All six observed OP1 completion-order GENERIC/MODEL shapes plus multi-sub-run batch decode cleanly."""
    cases: dict[str, list[dict]] = {
        "case1_59c381cc": [
            _step_planner(304, "p304", tc=10),
            *[_step_generic(s, "INVALID") for s in range(306, 314)],
            _step_generic(305, "ERROR"),
            _step_generic(314, "DONE"),
        ],
        "case2_901190af": [
            _step_planner(253, "p253", tc=5),
            *[_step_generic(s, "INVALID") for s in range(255, 259)],
            _step_generic(254, "ERROR"),
            _step_planner(259, "p259"),
        ],
        "case3_931a570f": [
            _step_planner(87, "p87", tc=2),
            _step_generic(89, "INVALID"),
            _step_generic(88, "ERROR"),
            _step_user(90, "btrd frame", source="SYSTEM_SDK"),
        ],
        "case4_a89dcf72_zero_error": [
            _step_planner(92, "p92", tc=7),
            _step_generic(98, "INVALID"),
            *[_step_generic(s, "DONE") for s in range(93, 98)],
            _step_generic(99, "DONE"),
        ],
        "case5_b0ba0f35": [
            _step_planner(221, "p221", tc=4),
            _step_generic(224, "INVALID"),
            _step_generic(225, "INVALID"),
            _step_generic(222, "ERROR"),
            _step_generic(223, "DONE"),
            _step_planner(353, "final turn 353"),
        ],
        "case6_b1abfaf7": [
            _step_planner(218, "p218", tc=14),
            _step_generic(220, "INVALID"),
            _step_generic(221, "INVALID"),
            _step_generic(219, "ERROR"),
            *[_step_generic(s, "DONE") for s in range(222, 233)],
            _step_planner(454, "later turn 454"),
            _step_planner(464, "final turn 464"),
        ],
        "two_separate_subruns": [
            _step_planner(10, "p10", tc=5),
            _step_generic(11, "DONE"),
            _step_generic(13, "INVALID"),
            _step_generic(12, "DONE"),
            _step_generic(15, "CANCELED"),
            _step_generic(14, "DONE"),
        ],
    }

    for name, raw_rows in cases.items():
        path = _write_jsonl(tmp_path / f"{name}.jsonl", raw_rows)
        raw_entries = ar.read_transcript(path)
        # Raw physical order is preserved untouched.
        assert [obj["step_index"] for _, _, _, obj in raw_entries] == [r["step_index"] for r in raw_rows], name
        phys_by_step = {obj["step_index"]: (off, end, sha) for off, end, sha, obj in raw_entries}

        conv = ar.read_conversation(
            path,
            engine_session_id=NATIVE_UUID,
            host_session_id=HOST_SID,
            retained=None,
        )
        assert conv["incomplete_tail"] is False, name
        assert conv["committed_end"] == path.stat().st_size, name
        rows = conv["rows"]
        steps = [r["step_index"] for r in rows]
        assert steps == sorted(r["step_index"] for r in raw_rows), name
        assert [r["seq"] for r in rows] == list(range(len(rows))), name
        assert conv["position"] == steps[-1], name
        assert conv["total_rows"] == len(rows), name
        for r in rows:
            assert (r["offset"], r["end"], r["recordSha256"]) == phys_by_step[r["step_index"]], name
            assert r["uuid"] == ar.agy_row_uuid(HOST_UUID, NATIVE_UUID, r["step_index"]), name


def test_incomplete_mid_batch_eof_holds_frontier_then_completes_without_dropping(tmp_path: Path) -> None:
    """T2: Mid-batch EOF holds frontier safely, rejects strict mode, then delivers closed batch + BTRD re-emission."""
    rid = "result-22222222-3333-4444-5555-666666666666"
    pieces = ["Chunk one ", "Chunk two"]
    frames = _make_btrd_v2_frames(
        native=NATIVE_UUID,
        call_id="call-1-2",
        result_id=rid,
        tool_name="read_file",
        chunks=pieces,
    )

    path = tmp_path / "live.jsonl"
    row0 = _step_user(0, "start")
    row1 = _step_planner(1, "calling 3 tools", tc=3)
    row4 = _step_generic(4, "INVALID", tool_call_id="call-1-3")
    _write_jsonl(path, [row0, row1, row4])
    end_of_step_1 = ar.read_transcript(path)[1][1]

    # Step A: default allow_incomplete_tail=True holds at step 1.
    conv_a = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None
    )
    assert [r["step_index"] for r in conv_a["rows"]] == [0, 1]
    assert conv_a["position"] == 1
    assert conv_a["total_rows"] == 2
    assert conv_a["committed_end"] == end_of_step_1
    assert conv_a["incomplete_tail"] is True

    poll_a = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, after_step=1
    )
    assert poll_a["rows"] == []
    assert poll_a["position"] == 1
    assert poll_a["incomplete_tail"] is True

    err_unk = _expect_error(
        ar.PositionUnknownError,
        ar.read_conversation,
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        after_step=4,
    )
    assert err_unk.code == "position_unknown"

    # Step B: allow_incomplete_tail=False raises step_order_invalid.
    err_strict = _expect_error(
        ar.AgyReadError,
        ar.read_conversation,
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        allow_incomplete_tail=False,
    )
    assert err_strict.code == "step_order_invalid"

    # Step C: append step 2 (still missing step 3) -> still held at 1.
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_step_generic(2, "ERROR", tool_call_id="call-1-1")) + "\n")
    poll_c = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, after_step=1
    )
    assert poll_c["rows"] == []
    assert poll_c["position"] == 1
    assert poll_c["committed_end"] == end_of_step_1
    assert poll_c["incomplete_tail"] is True

    # Step D: append step 3 (closes [2, 3, 4]!) with BTRD pointer.
    with path.open("a", encoding="utf-8") as fh:
        fh.write(
            json.dumps(
                _step_generic(
                    3,
                    "DONE",
                    tool_call_id="call-1-2",
                    content=f"[{rid}] retained preview",
                )
            )
            + "\n"
        )
    poll_d = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, after_step=1
    )
    assert [r["step_index"] for r in poll_d["rows"]] == [2, 3, 4]
    assert [r["seq"] for r in poll_d["rows"]] == [2, 3, 4]
    assert poll_d["position"] == 4
    assert poll_d["total_rows"] == 5
    assert poll_d["committed_end"] == path.stat().st_size
    assert poll_d["incomplete_tail"] is False

    poll_d2 = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, after_step=4
    )
    assert poll_d2["rows"] == []
    assert poll_d2["position"] == 4

    # Step E: append planner 5 + BTRD chunks at 6, 7 completing step 3 -> re-emits step 3 reconstructed + 5, 6, 7.
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(_step_planner(5, "after tools")) + "\n")
        fh.write(json.dumps(_step_user(6, f"<USER_REQUEST>\n{frames[0]}\n</USER_REQUEST>", source="SYSTEM_SDK")) + "\n")
        fh.write(json.dumps(_step_user(7, f"<USER_REQUEST>\n{frames[1]}\n</USER_REQUEST>", source="SYSTEM_SDK")) + "\n")
    poll_e = ar.read_conversation(
        path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, after_step=4
    )
    assert [r["step_index"] for r in poll_e["rows"]] == [3, 5, 6, 7]
    assert poll_e["position"] == 7
    assert poll_e["rows"][0]["_tool_bodies"][0]["output"] == "".join(pieces)
    assert poll_e["rows"][0]["calls"][0]["outputSource"] == "transcript-chunks"


def test_parallel_batch_corruption_regressions_still_raise_step_order_invalid(tmp_path: Path) -> None:
    """T3: Every corruption shape still fails closed even with allow_incomplete_tail=True, while sparse non-tool works."""
    corrupt_cases: dict[str, list[dict]] = {
        "dup_in_incomplete": [_step_user(0), _step_planner(1), _step_generic(3), _step_generic(3)],
        "dup_after_closed": [_step_user(0), _step_planner(1), _step_generic(3), _step_generic(2), _step_generic(2)],
        "regress_behind_frontier": [_step_user(0), _step_planner(1), _step_generic(3), _step_generic(1)],
        "gap_interrupted_by_planner": [_step_user(0), _step_planner(1), _step_generic(3), _step_planner(4)],
        "planner_ooo": [_step_user(0), _step_planner(2), _step_planner(1)],
        "user_sdk_ooo": [_step_user(0), _step_planner(1), _step_user(3, source="SYSTEM_SDK"), _step_generic(2)],
        "checkpoint_ooo": [
            _step_user(0),
            _step_planner(1),
            {"step_index": 3, "type": "CHECKPOINT", "source": "SYSTEM", "status": "DONE", "content": "c"},
            _step_generic(2),
        ],
        "wrong_generic_source": [_step_user(0), _step_planner(1), _step_generic(3, source="SYSTEM"), _step_generic(2)],
        "bool_in_batch": [_step_user(0), _step_planner(1), _step_generic(3), {**_step_generic(2), "step_index": True}],
        "neg_in_batch": [_step_user(0), _step_planner(1), _step_generic(3), {**_step_generic(2), "step_index": -1}],
        "none_in_batch": [_step_user(0), _step_planner(1), _step_generic(3), {**_step_generic(2), "step_index": None}],
        "str_in_batch": [_step_user(0), _step_planner(1), _step_generic(3), {**_step_generic(2), "step_index": "2"}],
    }
    for name, rows in corrupt_cases.items():
        path = _write_jsonl(tmp_path / f"corrupt_{name}.jsonl", rows)
        err = _expect_error(
            ar.AgyReadError,
            ar.read_conversation,
            path,
            engine_session_id=NATIVE_UUID,
            host_session_id=HOST_SID,
            retained=None,
            allow_incomplete_tail=True,
        )
        assert err.code == "step_order_invalid", f"{name}: got {err.code}"

    # Preserved valid behaviors: sparse strictly-increasing non-GENERIC and 1-based start.
    sparse_path = _write_jsonl(tmp_path / "sparse.jsonl", [_step_user(0), _step_planner(2)])
    sparse_conv = ar.read_conversation(
        sparse_path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None
    )
    assert [r["step_index"] for r in sparse_conv["rows"]] == [0, 2]
    assert sparse_conv["incomplete_tail"] is False

    one_based_path = _write_jsonl(
        tmp_path / "one_based.jsonl",
        [
            _step_planner(1),
            {"step_index": 2, "type": "CHECKPOINT", "source": "SYSTEM", "status": "DONE", "content": "c"},
        ],
    )
    one_conv = ar.read_conversation(
        one_based_path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None
    )
    assert [r["step_index"] for r in one_conv["rows"]] == [1, 2]
    assert one_conv["incomplete_tail"] is False


def test_native_planner_slot_pairing_single_parallel_ooo_and_mixed_statuses(tmp_path: Path) -> None:
    """Native PLANNER_RESPONSE tool_calls (strictly name+args, no id) pair 1-to-1 with contiguous GENERIC/MODEL steps."""
    # Single call + multi-tool out-of-order completion batch with mixed statuses.
    path = _write_jsonl(
        tmp_path / "native_slot_pairing.jsonl",
        [
            _step_user(0, "inspect everything"),
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
                "content": "reading one node",
                "tool_calls": [
                    {"name": "mcp_workflowy_node", "args": {"verb": "read", "params": {"node_handle": "adee3c89"}}},
                ],
                "created_at": STAMP,
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "content": "Created At: 2026-12-19T18:00:00Z\nCompleted At: 2026-12-19T18:00:01Z\n{\"ok\":true}",
                "created_at": STAMP,
            },
            {
                "step_index": 3,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "model": "gemini-4-neon-xhigh",
                "content": "running five tools in parallel",
                "tool_calls": [
                    {"name": "read_file", "args": {"Path": "/a.py"}},
                    {"name": "run_command", "args": {"CommandLine": "git status"}},
                    {"name": "mcp_context_context_status", "args": {"toolSummary": "Check"}},
                    {"name": "mcp_workflowy_anchor", "args": {"verb": "dock.peek", "params": {"dock_handle": "74bd1a7a"}}},
                    {"name": "search_web", "args": {"query": "test"}},
                ],
                "created_at": STAMP,
            },
            # Written in completion order (6, 8, 4, 7, 5) with mixed statuses!
            {"step_index": 6, "type": "GENERIC", "source": "MODEL", "status": "ERROR", "content": "err 6", "created_at": STAMP},
            {"step_index": 8, "type": "GENERIC", "source": "MODEL", "status": "CANCELED", "content": "can 8", "created_at": STAMP},
            {"step_index": 4, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "done 4", "created_at": STAMP},
            {"step_index": 7, "type": "GENERIC", "source": "MODEL", "status": "INVALID", "content": "inv 7", "created_at": STAMP},
            {"step_index": 5, "type": "GENERIC", "source": "MODEL", "status": "RUNNING", "content": "run 5", "created_at": STAMP},
        ],
    )

    conv = ar.read_conversation(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None)
    by_step = {r["step_index"]: r for r in conv["rows"]}

    assert by_step[2]["calls"][0]["name"] == "mcp_workflowy_node"
    assert by_step[2]["calls"][0]["nativeCallId"] is None
    assert by_step[2]["_tool_bodies"][0]["input"] == ar.canonical(
        {"params": {"node_handle": "adee3c89"}, "verb": "read"}
    )

    expected = [
        (4, "read_file", {"Path": "/a.py"}, "stored", "DONE"),
        (5, "run_command", {"CommandLine": "git status"}, "running", "RUNNING"),
        (6, "mcp_context_context_status", {"toolSummary": "Check"}, "error", "ERROR"),
        (7, "mcp_workflowy_anchor", {"params": {"dock_handle": "74bd1a7a"}, "verb": "dock.peek"}, "error", "INVALID"),
        (8, "search_web", {"query": "test"}, "error", "CANCELED"),
    ]
    for step, name, args, status, native_status in expected:
        row = by_step[step]
        call = row["calls"][0]
        assert call["id"] == f"agy-step-{step}"
        assert call["name"] == name
        assert call["nativeCallId"] is None
        assert call["status"] == status
        assert call["nativeStatus"] == native_status
        assert call["previewData"] == args
        assert row["_tool_bodies"][0]["input"] == ar.canonical(args)


def test_explicit_precedence_wo6_fail_honest_bounds_and_veto_note_2(tmp_path: Path, monkeypatch) -> None:
    """Priority 1 & 2 win over slot pairing, WO-6 reads strictly args, bounds fail honestly, Veto Note 2 holds."""
    run_dir = tmp_path / "run_dir"
    rid = "result-12345678-1111-2222-3333-444444444444"
    retained_calls = _stub_retained_body(
        monkeypatch,
        {
            (run_dir, "plan-id-0"): b"MUST NEVER BE READ FOR UNTYPED ROW",
            (run_dir, "explicit-id"): b"retained explicit output",
        },
    )

    path = _write_jsonl(
        tmp_path / "precedence_bounds.jsonl",
        [
            {
                "step_index": 0,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "plan",
                "tool_calls": [
                    # Carries an "id" in planner, while step 1 is UNTYPED with [result-...] -> Veto Note 2!
                    {"id": "plan-id-0", "name": "slot_tool_0", "args": {"k": 0}},
                    # Carries "input" instead of "args" -> WO-6 ignores "input" on native PLANNER_RESPONSE!
                    {"name": "slot_wo6", "input": {"forbidden": True}},
                    # Explicit inline tool_calls on step 3 must take precedence over slot 2.
                    {"name": "slot_shadowed_inline", "args": {"slot": 2}},
                    # Explicit tool_call_id on step 4 must take precedence over slot 3.
                    {"id": "explicit-id", "name": "explicit_planned_tool", "args": {"from": "planned_by_id"}},
                ],
                "created_at": STAMP,
            },
            {
                "step_index": 1,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "content": f"[{rid}] preview on untyped step",
                "created_at": STAMP,
            },
            {
                "step_index": 2,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "content": "wo6 out",
                "created_at": STAMP,
            },
            {
                "step_index": 3,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_calls": [{"name": "inline_winner", "args": {"win": 1}}],
                "content": "inline out",
                "created_at": STAMP,
            },
            {
                "step_index": 4,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "explicit-id",
                "content": "explicit out",
                "created_at": STAMP,
            },
            # Slot 4 >= len(tool_calls) (4) -> fail-honest unknown tool.
            {
                "step_index": 5,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "content": "out of range slot",
                "created_at": STAMP,
            },
            # Non-GENERIC steps reset active_planner!
            _step_user(6, "interrupt user"),
            {"step_index": 7, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "after user", "created_at": STAMP},
            {
                "step_index": 8,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "plan 2",
                "tool_calls": [{"name": "should_be_cleared", "args": {"a": 1}}],
                "created_at": STAMP,
            },
            {"step_index": 9, "type": "SYSTEM_MESSAGE", "source": "SYSTEM", "status": "DONE", "content": "sys", "created_at": STAMP},
            {"step_index": 10, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "after sys", "created_at": STAMP},
            {
                "step_index": 11,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "plan 3",
                "tool_calls": [{"name": "cleared_by_checkpoint", "args": {"b": 2}}],
                "created_at": STAMP,
            },
            {"step_index": 12, "type": "CHECKPOINT", "source": "SYSTEM", "status": "DONE", "content": "cp", "created_at": STAMP},
            {"step_index": 13, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "after cp", "created_at": STAMP},
        ],
    )

    conv = ar.read_conversation(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=run_dir)
    by_step = {r["step_index"]: r for r in conv["rows"]}

    # Step 1: slot 0 resolves name+args, NEVER borrows "id" into nativeCallId, NEVER calls retained_body!
    assert by_step[1]["calls"][0]["name"] == "slot_tool_0"
    assert by_step[1]["calls"][0]["nativeCallId"] is None
    assert by_step[1]["_tool_bodies"][0]["input"] == '{"k":0}'
    assert by_step[1]["_tool_bodies"][0]["outputSource"] == "not_known"
    assert retained_calls == [(run_dir, "explicit-id")]

    # Step 2: WO-6 strictly ignores "input" on native PLANNER_RESPONSE.
    assert by_step[2]["calls"][0]["name"] == "slot_wo6"
    assert by_step[2]["calls"][0]["inputBytes"] is None
    assert by_step[2]["calls"][0]["inputPreview"] is None
    assert by_step[2]["_tool_bodies"][0]["input"] is None

    # Step 3: Priority 1 inline wins.
    assert by_step[3]["calls"][0]["name"] == "inline_winner"
    assert by_step[3]["_tool_bodies"][0]["input"] == '{"win":1}'

    # Step 4: Priority 2 explicit tool_call_id wins and uses retained_body.
    assert by_step[4]["calls"][0]["name"] == "explicit_planned_tool"
    assert by_step[4]["calls"][0]["nativeCallId"] == "explicit-id"
    assert by_step[4]["_tool_bodies"][0]["output"] == "retained explicit output"

    # Steps 5, 7, 10, 13: fail-honest unknown tool with input=None, inputBytes=None.
    for orphan_step in (5, 7, 10, 13):
        call = by_step[orphan_step]["calls"][0]
        body = by_step[orphan_step]["_tool_bodies"][0]
        assert call["name"] == "unknown tool", orphan_step
        assert call["inputBytes"] is None, orphan_step
        assert call["inputPreview"] is None, orphan_step
        assert body["input"] is None, orphan_step


def test_include_tool_bodies_false_previews_and_after_step_unselected_row_skip(tmp_path: Path, monkeypatch) -> None:
    """include_tool_bodies=False returns bounded previews without _tool_bodies and skips unselected rows on after_step."""
    rid = "result-33333333-4444-5555-6666-777777777777"
    long_arg = "A" * 250
    long_out = "B" * 250
    frames = _make_btrd_v2_frames(
        native=NATIVE_UUID,
        call_id="call-btrd",
        result_id=rid,
        tool_name="mcp_workflowy_node",
        chunks=["C" * 160, "D" * 160],
    )
    path = _write_jsonl(
        tmp_path / "lightweight.jsonl",
        [
            _step_user(0, "start"),
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "first batch",
                "tool_calls": [
                    {"name": "big_tool", "args": {"payload": long_arg}},
                    {"id": "call-btrd", "name": "mcp_workflowy_node", "args": {"h": "12345678"}},
                ],
                "created_at": STAMP,
            },
            {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": long_out, "created_at": STAMP},
            {
                "step_index": 3,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_call_id": "call-btrd",
                "content": f"[{rid}] preview",
                "created_at": STAMP,
            },
            {
                "step_index": 4,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "second batch",
                "tool_calls": [{"name": "after_cursor_tool", "args": {"x": 42}}],
                "created_at": STAMP,
            },
            {"step_index": 5, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "after out", "created_at": STAMP},
            _step_user(6, f"<USER_REQUEST>\n{frames[0]}\n</USER_REQUEST>", source="SYSTEM_SDK"),
            _step_user(7, f"<USER_REQUEST>\n{frames[1]}\n</USER_REQUEST>", source="SYSTEM_SDK"),
        ],
    )

    # Full lightweight read: bounded previews <= 120 chars, previewData preserved, _tool_bodies omitted.
    full = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        include_tool_bodies=False,
    )
    assert full["total_rows"] == 8
    for row in full["rows"]:
        assert "_tool_bodies" not in row
    step2_call = full["rows"][2]["calls"][0]
    assert step2_call["name"] == "big_tool"
    assert len(step2_call["inputPreview"]) == 120
    assert step2_call["inputBytes"] == len(ar.canonical({"payload": long_arg}).encode("utf-8"))
    assert step2_call["previewData"] == {"payload": long_arg}
    assert len(step2_call["outputPreview"]) == 120
    assert step2_call["outputBytes"] == 250

    step3_call = full["rows"][3]["calls"][0]
    assert step3_call["name"] == "mcp_workflowy_node"
    assert step3_call["outputSource"] == "transcript-chunks"
    assert step3_call["outputBytes"] == 320
    assert step3_call["outputPreview"] == "C" * 120

    # Incremental read with after_step=4:
    # - skips _tool_body and _event_row for unselected rows (0, 1, 2, 4)
    # - STILL resolves step 5's tool name/args from PLANNER_RESPONSE at step 4 (<= after_step)
    # - STILL re-emits step 3 because its BTRD chunks arrived at steps 6 & 7 (> after_step)
    body_steps: list[int] = []
    event_steps: list[int] = []
    orig_tool_body = ar._tool_body
    orig_event_row = ar._event_row

    def spy_tool_body(native_row, *args, **kwargs):
        body_steps.append(native_row["step_index"])
        return orig_tool_body(native_row, *args, **kwargs)

    def spy_event_row(host_uuid, canonical_host_sid, native_uuid, seq, raw, tools):
        event_steps.append(raw["step_index"])
        return orig_event_row(host_uuid, canonical_host_sid, native_uuid, seq, raw, tools)

    monkeypatch.setattr(ar, "_tool_body", spy_tool_body)
    monkeypatch.setattr(ar, "_event_row", spy_event_row)

    delta = ar.read_conversation(
        path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        after_step=4,
        include_tool_bodies=False,
    )
    assert delta["total_rows"] == 8
    assert [r["step_index"] for r in delta["rows"]] == [3, 5, 6, 7]
    assert [r["seq"] for r in delta["rows"]] == [3, 5, 6, 7]
    assert body_steps == [3, 5], "unselected step 2 must never invoke _tool_body"
    assert event_steps == [3, 5, 6, 7], "unselected steps 0, 1, 2, 4 must never invoke _event_row"
    by_step = {r["step_index"]: r for r in delta["rows"]}
    assert by_step[5]["calls"][0]["name"] == "after_cursor_tool"
    assert by_step[5]["calls"][0]["inputPreview"] == '{"x":42}'
    assert by_step[3]["calls"][0]["outputSource"] == "transcript-chunks"
    assert by_step[3]["calls"][0]["outputBytes"] == 320


def test_read_tool_call_single_target_retained_btrd_validation_and_body_limit(tmp_path: Path, monkeypatch) -> None:
    """read_tool_call decodes only one requested (step, block), skips sibling retained reads, validates call_id, and keeps >8 MiB bodies when enforce_body_limit=False."""
    run_dir = tmp_path / "run_dir"
    rid = "result-44444444-5555-6666-7777-888888888888"
    frames = _make_btrd_v2_frames(
        native=NATIVE_UUID,
        call_id="call-btrd",
        result_id=rid,
        tool_name="btrd_tool",
        chunks=["alpha-", "omega"],
    )
    retained_calls = _stub_retained_body(
        monkeypatch,
        {
            (run_dir, "call-ret-target"): b"retained target payload",
            (run_dir, "call-ret-sibling"): b"SIBLING MUST NOT BE READ",
        },
    )

    path = _write_jsonl(
        tmp_path / "single_call.jsonl",
        [
            _step_user(0, "go"),
            {
                "step_index": 1,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "calls",
                "tool_calls": [
                    {"name": "native_tool", "args": {"path": "/x.py"}},
                    {"id": "call-ret-sibling", "name": "sibling_tool", "args": {"s": 1}},
                    {"id": "call-ret-target", "name": "retained_tool", "args": {"t": 2}},
                    {"id": "call-btrd", "name": "btrd_tool", "args": {"b": 3}},
                ],
                "created_at": STAMP,
            },
            {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": "native body", "created_at": STAMP},
            {"step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE", "tool_call_id": "call-ret-sibling", "content": "sib preview", "created_at": STAMP},
            {"step_index": 4, "type": "GENERIC", "source": "MODEL", "status": "DONE", "tool_call_id": "call-ret-target", "content": "tgt preview", "created_at": STAMP},
            {"step_index": 5, "type": "GENERIC", "source": "MODEL", "status": "DONE", "tool_call_id": "call-btrd", "content": f"[{rid}] preview", "created_at": STAMP},
            {
                "step_index": 6,
                "type": "GENERIC",
                "source": "MODEL",
                "status": "DONE",
                "tool_calls": [
                    {"name": "multi_0", "args": {"idx": 0}},
                    {"name": "multi_1", "args": {"idx": 1}},
                ],
                "content": "multi output",
                "created_at": STAMP,
            },
            _step_user(7, f"<USER_REQUEST>\n{frames[0]}\n</USER_REQUEST>", source="SYSTEM_SDK"),
            _step_user(8, f"<USER_REQUEST>\n{frames[1]}\n</USER_REQUEST>", source="SYSTEM_SDK"),
        ],
    )

    # 1. Malformed call_ids return None immediately without opening disk (even on nonexistent path).
    for bad_id in ("bad", "agy-step-2-0", "agy-step-01", "agy-step-2-01", "agy-step-2\n", "", None):
        assert (
            ar.read_tool_call(
                tmp_path / "does_not_exist.jsonl",
                engine_session_id=NATIVE_UUID,
                host_session_id=HOST_SID,
                retained=run_dir,
                call_id=bad_id,  # type: ignore[arg-type]
            )
            is None
        ), repr(bad_id)

    # 2. Non-GENERIC step, missing step, and out-of-range block return None.
    for missing_id in ("agy-step-0", "agy-step-1", "agy-step-99", "agy-step-2-1", "agy-step-6-2"):
        assert (
            ar.read_tool_call(
                path,
                engine_session_id=NATIVE_UUID,
                host_session_id=HOST_SID,
                retained=run_dir,
                call_id=missing_id,
            )
            is None
        ), missing_id
    assert retained_calls == []

    # 3. Native slot-paired committed call (step 2) never calls retained_body for sibling step 3/4.
    rec2 = ar.read_tool_call(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=run_dir, call_id="agy-step-2")
    assert rec2 is not None
    assert rec2["step_index"] == 2
    assert rec2["call"]["name"] == "native_tool"
    assert rec2["input"] == '{"path":"/x.py"}'
    assert rec2["output"] == "native body"
    assert rec2["created_at"] == STAMP
    assert retained_calls == []

    # 4. Retained target (step 4) reads ONLY target retained_body, never sibling step 3!
    rec4 = ar.read_tool_call(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=run_dir, call_id="agy-step-4")
    assert rec4 is not None
    assert rec4["call"]["name"] == "retained_tool"
    assert rec4["output"] == "retained target payload"
    assert rec4["outputSource"] == "retained-original"
    assert retained_calls == [(run_dir, "call-ret-target")]

    # 5. BTRD chunked call (step 5) reconstructs chunks without reading sibling retained bodies.
    retained_calls.clear()
    rec5 = ar.read_tool_call(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=run_dir, call_id="agy-step-5")
    assert rec5 is not None
    assert rec5["call"]["name"] == "btrd_tool"
    assert rec5["output"] == "alpha-omega"
    assert rec5["outputSource"] == "transcript-chunks"
    assert retained_calls == []

    # 6. Multi-block inline call selects exact block 1.
    rec6_1 = ar.read_tool_call(path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=run_dir, call_id="agy-step-6-1")
    assert rec6_1 is not None
    assert rec6_1["call"]["name"] == "multi_1"
    assert rec6_1["input"] == '{"idx":1}'

    # 7. Over-8 MiB body is NOT dropped when enforce_body_limit=False (default), and IS dropped when True.
    huge_out = "Z" * (ar.BODY_LIMIT + 1024)
    huge_path = _write_jsonl(
        tmp_path / "huge.jsonl",
        [
            {
                "step_index": 0,
                "type": "PLANNER_RESPONSE",
                "source": "MODEL",
                "status": "DONE",
                "content": "big",
                "tool_calls": [{"name": "huge_tool", "args": {"k": 1}}],
                "created_at": STAMP,
            },
            {"step_index": 1, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": huge_out, "created_at": STAMP},
        ],
    )
    unbounded = ar.read_tool_call(
        huge_path, engine_session_id=NATIVE_UUID, host_session_id=HOST_SID, retained=None, call_id="agy-step-1"
    )
    assert unbounded is not None
    assert unbounded["bodyLimit"] is True
    assert unbounded["input"] == '{"k":1}'
    assert unbounded["output"] == huge_out

    bounded = ar.read_tool_call(
        huge_path,
        engine_session_id=NATIVE_UUID,
        host_session_id=HOST_SID,
        retained=None,
        call_id="agy-step-1",
        enforce_body_limit=True,
    )
    assert bounded is not None
    assert bounded["bodyLimit"] is True
    assert bounded["input"] is None
    assert bounded["output"] is None
