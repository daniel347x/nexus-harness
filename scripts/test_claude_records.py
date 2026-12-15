"""Disjoint unit tests for scripts/claude_records.py using tmp_path fixtures only.

Note: caller-wide integration check ::test_one_parser_for_every_caller belongs to
later Unit 9 caller-rewrite checkpoints (9b, 9d, 9e, 9g) once callers rewire onto
claude_records.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sys

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import claude_records as cr  # noqa: E402


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _expect_error(exc_type, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except exc_type as exc:
        return exc
    raise AssertionError(f"Expected {exc_type.__name__} to be raised")


def test_read_records_exact_path_order_and_failures(tmp_path: Path) -> None:
    err_none = _expect_error(cr.CopyUnavailableError, cr.read_records, None)
    assert err_none.code == "copy_unavailable"

    err_blank = _expect_error(cr.CopyUnavailableError, cr.read_records, "   ")
    assert err_blank.code == "copy_unavailable"

    missing = tmp_path / "missing.jsonl"
    err_missing = _expect_error(cr.CopyUnavailableError, cr.read_records, missing)
    assert err_missing.code == "copy_unavailable"
    assert str(missing) in str(err_missing)

    folder = tmp_path / "not_a_file"
    folder.mkdir()
    err_dir = _expect_error(cr.CopyUnavailableError, cr.read_records, folder)
    assert err_dir.code == "copy_unavailable"

    ordered = tmp_path / "ordered.jsonl"
    ordered.write_text(
        json.dumps({"uuid": "u-1", "type": "user", "message": {"content": "first"}})
        + "\n\n"
        + json.dumps({"uuid": "u-2", "type": "assistant", "message": {"id": "m-1", "content": []}})
        + "\n"
        + json.dumps({"uuid": "u-3", "type": "user", "message": {"content": "third"}})
        + "\n",
        encoding="utf-8",
    )
    rows = cr.read_records(ordered)
    assert [r["uuid"] for r in rows] == ["u-1", "u-2", "u-3"]

    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text('{"uuid":"u-1"}\n{not valid json\n', encoding="utf-8")
    err_json = _expect_error(cr.ClaudeReadError, cr.read_records, corrupt)
    assert err_json.code == "read_failed"
    assert err_json.path == str(corrupt)
    assert err_json.line == 2
    assert f"{corrupt}:2" in str(err_json)

    non_obj = tmp_path / "non_obj.jsonl"
    non_obj.write_text('{"uuid":"u-1"}\n\n[1, 2, 3]\n', encoding="utf-8")
    err_non_obj = _expect_error(cr.ClaudeReadError, cr.read_records, non_obj)
    assert err_non_obj.code == "read_failed"
    assert err_non_obj.line == 3
    assert f"{non_obj}:3" in str(err_non_obj)

    bad_utf8 = tmp_path / "bad_utf8.jsonl"
    bad_utf8.write_bytes(b'{"uuid":"u-1"}\n\xff\xfe\n')
    err_utf8 = _expect_error(cr.ClaudeReadError, cr.read_records, bad_utf8)
    assert err_utf8.code == "read_failed"
    assert err_utf8.line == 2
    assert f"{bad_utf8}:2" in str(err_utf8)


def test_read_records_after_uuid_and_position_unknown(tmp_path: Path) -> None:
    path = _write_jsonl(
        tmp_path / "session.jsonl",
        [
            {"uuid": "u-1", "type": "user", "message": {"content": "one"}},
            {"uuid": "u-2", "type": "assistant", "message": {"id": "m-1", "content": [{"type": "text", "text": "two"}]}},
            {"uuid": "u-3", "type": "user", "message": {"content": "three"}},
        ],
    )
    tail = cr.read_records(path, after_uuid="u-1")
    assert [r["uuid"] for r in tail] == ["u-2", "u-3"]
    assert cr.read_records(path, after_uuid="u-3") == []

    err = _expect_error(cr.PositionUnknownError, cr.read_records, path, after_uuid="u-gone")
    assert err.code == "position_unknown"
    assert "u-gone" in str(err)

    err_conv = _expect_error(cr.PositionUnknownError, cr.read_conversation, path, after_uuid="u-gone")
    assert err_conv.code == "position_unknown"

    full = cr.read_conversation(path)
    assert full["position"] == "u-3"
    assert full["total_records"] == 3
    assert len(full["items"]) == 3


def test_merge_answer_by_message_id_and_tool_use_id_preserves_three_populations() -> None:
    records = [
        {"uuid": "meta-1", "type": "user", "isMeta": True, "message": {"content": "hidden meta"}},
        {"uuid": "u-1", "type": "user", "timestamp": "2026-12-15T01:00:00Z", "message": {"content": "Check file"}},
        {
            "uuid": "a-1",
            "type": "assistant",
            "timestamp": "2026-12-15T01:00:01Z",
            "message": {
                "id": "msg_1",
                "model": "claude-opus-4-6",
                "stop_reason": None,
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 20,
                    "cache_read_input_tokens": 500,
                    "cache_creation_input_tokens": 10,
                },
                "content": [
                    {"type": "thinking", "thinking": "Inspecting first."},
                    {"type": "text", "text": "Part one."},
                    {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {"path": "/a"}},
                ],
            },
        },
        {
            "uuid": "tr-1",
            "type": "user",
            "timestamp": "2026-12-15T01:00:02Z",
            "toolUseResult": {"bytes": 12},
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "file body", "is_error": False}
                ]
            },
        },
        {
            "uuid": "a-2",
            "type": "assistant",
            "timestamp": "2026-12-15T01:00:03Z",
            "effort": "high",
            "message": {
                "id": "msg_1",
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 100,
                    "output_tokens": 45,
                    "cache_read_input_tokens": 500,
                    "cache_creation_input_tokens": 10,
                },
                "content": [{"type": "text", "text": "Part two."}],
            },
        },
        {
            "uuid": "orphan-1",
            "type": "user",
            "timestamp": "2026-12-15T01:00:04Z",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_missing", "content": "boom", "is_error": True}
                ]
            },
        },
        {
            "uuid": "notice-1",
            "type": "user",
            "timestamp": "2026-12-15T01:00:05Z",
            "origin": {"kind": "task-notification"},
            "message": {"content": "<task-notification>done</task-notification>"},
        },
        {
            "uuid": "sc-1",
            "type": "assistant",
            "isSidechain": True,
            "timestamp": "2026-12-15T01:00:06Z",
            "message": {"id": "msg_sc", "content": [{"type": "text", "text": "unlabelled sidechain"}]},
        },
        {
            "uuid": "sc-2",
            "type": "assistant",
            "isSidechain": True,
            "agentId": "ag-7",
            "timestamp": "2026-12-15T01:00:07Z",
            "message": {"id": "msg_sc2", "content": [{"type": "text", "text": "labelled sidechain"}]},
        },
    ]

    main_items = cr.merge_answer(records)
    assert [it["id"] for it in main_items] == ["u-1", "msg_1", "orphan-1", "notice-1"]

    answer = main_items[1]
    assert answer["kind"] == "assistant"
    assert answer["message_id"] == "msg_1"
    assert answer["model"] == "claude-opus-4-6"
    assert answer["effort"] == "high"
    assert answer["stop_reason"] == "end_turn"
    assert answer["usage"]["output_tokens"] == 45
    assert answer["record_uuids"] == ["a-1", "tr-1", "a-2"]
    assert [(b["record_uuid"], b["text"]) for b in answer["text_blocks"]] == [
        ("a-1", "Part one."),
        ("a-2", "Part two."),
    ]
    assert len(answer["thinking_blocks"]) == 1
    assert answer["thinking_blocks"][0]["thinking"] == "Inspecting first."
    assert len(answer["tool_calls"]) == 1
    tc = answer["tool_calls"][0]
    assert tc["tool_use_id"] == "toolu_1"
    assert tc["status"] == "completed"
    assert tc["result"] == "file body"
    assert tc["is_error"] is False
    assert tc["result_record_uuid"] == "tr-1"
    assert tc["tool_use_result"] == {"bytes": 12}
    # Ordered content stays synchronized with tool_calls.
    assert [b["type"] for b in answer["content"]] == ["thinking", "text", "tool_use", "text"]
    assert answer["content"][2]["status"] == "completed"
    assert answer["content"][2]["result"] == "file body"

    orphan = main_items[2]
    assert orphan["kind"] == "orphan_tool_result"
    assert orphan["tool_use_id"] == "toolu_missing"
    assert orphan["status"] == "error"
    assert orphan["is_error"] is True
    assert orphan["result"] == "boom"

    assert main_items[3]["kind"] == "task-notification"

    with_sc = cr.merge_answer(records, include_sidechain=True)
    sc_missing = next(it for it in with_sc if it["id"] == "msg_sc")
    assert sc_missing["agent_id"] is None
    assert sc_missing["model"] is None
    assert sc_missing["effort"] is None
    assert sc_missing["sidechain_error"] == "sidechain_agent_id_missing"

    sc_ok = next(it for it in with_sc if it["id"] == "msg_sc2")
    assert sc_ok["agent_id"] == "ag-7"
    assert "sidechain_error" not in sc_ok


def test_claude_late_fragment_and_tool_result_reach_their_answer(tmp_path: Path) -> None:
    rows = [
        {"uuid": "u-1", "type": "user", "message": {"content": "Run tool"}},
        {
            "uuid": "a-1",
            "type": "assistant",
            "message": {
                "id": "msg_ans",
                "model": "claude-opus-4-6",
                "content": [
                    {"type": "text", "text": "Calling tool."},
                    {"type": "tool_use", "id": "toolu_9", "name": "bash", "input": {"cmd": "echo ok"}},
                ],
            },
        },
        {
            "uuid": "tr-1",
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_9", "content": "ok\n", "is_error": False}
                ]
            },
        },
        {
            "uuid": "a-2",
            "type": "assistant",
            "message": {
                "id": "msg_ans",
                "stop_reason": "end_turn",
                "content": [{"type": "text", "text": "Finished."}],
            },
        },
    ]
    path = _write_jsonl(tmp_path / "late.jsonl", rows)

    # Reading right after fragment 1 (before tool_result and fragment 2) re-emits the whole answer.
    delta_after_frag1 = cr.read_conversation(path, after_uuid="a-1")
    assert delta_after_frag1["position"] == "a-2"
    assert len(delta_after_frag1["items"]) == 1
    whole = delta_after_frag1["items"][0]
    assert whole["id"] == "msg_ans"
    assert [b["text"] for b in whole["text_blocks"]] == ["Calling tool.", "Finished."]
    assert whole["tool_calls"][0]["status"] == "completed"
    assert whole["tool_calls"][0]["result"] == "ok\n"

    # Reading right after tool_result (before fragment 2) still re-emits the whole answer.
    delta_after_tr = cr.merge_answer(rows, after_uuid="tr-1")
    assert len(delta_after_tr) == 1
    assert delta_after_tr[0]["id"] == "msg_ans"
    assert [b["text"] for b in delta_after_tr[0]["text_blocks"]] == ["Calling tool.", "Finished."]

    # Tool result alone after cursor also re-emits the whole earlier answer.
    delta_only_tr = cr.merge_answer(rows[:3], after_uuid="a-1")
    assert len(delta_only_tr) == 1
    assert delta_only_tr[0]["id"] == "msg_ans"
    assert delta_only_tr[0]["text_blocks"][0]["text"] == "Calling tool."
    assert delta_only_tr[0]["tool_calls"][0]["status"] == "completed"


def test_queued_delivery_typed_origin_only_and_delivery_id() -> None:
    assert cr.queued_delivery({"type": "user", "message": {"content": "hi"}}) is None
    assert cr.queued_delivery({"type": "attachment", "attachment": {"type": "other", "prompt": "hi"}}) is None
    assert cr.queued_delivery({"type": "attachment", "attachment": {"type": "queued_command", "prompt": ""}}) is None

    tn = cr.queued_delivery(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "commandMode": "task-notification",
                "prompt": [{"type": "text", "text": "bg task finished"}],
                "source_uuid": "src-tn",
                "delivery_id": "del-tn",
            },
        }
    )
    assert tn == {
        "text": "bg task finished",
        "source_uuid": "src-tn",
        "delivery_id": "del-tn",
        "origin": "task-notification",
    }

    tn_origin = cr.queued_delivery(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "origin": {"kind": "task-notification"},
                "prompt": "done",
                "source_uuid": "src-tn2",
            },
        }
    )
    assert tn_origin is not None and tn_origin["origin"] == "task-notification"

    relay = cr.queued_delivery(
        {
            "type": "attachment",
            "attachment": {
                "type": "queued_command",
                "origin": {"kind": "conductor"},
                "prompt": "relay text",
                "source_uuid": "src-r",
                "delivery_id": "del-r",
            },
        }
    )
    assert relay == {
        "text": "relay text",
        "source_uuid": "src-r",
        "delivery_id": "del-r",
        "origin": "relay",
    }

    # Untyped queued_command stays 'queued' even with prose that previously triggered text classification.
    dan_prose = {
        "uuid": "att-1",
        "type": "attachment",
        "timestamp": "2026-12-15T02:00:00Z",
        "attachment": {
            "type": "queued_command",
            "prompt": "Dan rules: keep it simple",
            "source_uuid": "src-dan",
            "delivery_id": "del-dan",
        },
    }
    conductor_prose = {
        "uuid": "att-2",
        "type": "attachment",
        "timestamp": "2026-12-15T02:00:01Z",
        "attachment": {
            "type": "queued_command",
            "prompt": "Conductor -001 of [ap:ABC123] writes: status update",
            "source_uuid": "src-cond",
            "delivery_id": "del-cond",
        },
    }
    assert cr.queued_delivery(dan_prose)["origin"] == "queued"
    assert cr.queued_delivery(conductor_prose)["origin"] == "queued"

    merged = cr.merge_answer(
        [
            {"uuid": "u-0", "type": "user", "message": {"content": "start"}},
            dan_prose,
            conductor_prose,
            {
                "uuid": "att-3",
                "type": "attachment",
                "attachment": {
                    "type": "queued_command",
                    "commandMode": "task-notification",
                    "prompt": "worker finished",
                    "source_uuid": "src-w",
                    "delivery_id": "del-w",
                },
            },
        ]
    )
    assert [m["id"] for m in merged] == ["u-0", "src-dan", "src-cond", "src-w"]
    assert merged[1]["kind"] == "user"
    assert merged[1]["origin"] == "queued"
    assert merged[1]["alias"] == "del-dan"
    assert merged[1]["queued"] is True
    assert merged[1]["is_meta"] is False
    assert merged[3]["kind"] == "synthetic"
    assert merged[3]["origin"] == "task-notification"


def test_subagent_listing_and_unreadable_meta_label_not_known(tmp_path: Path) -> None:
    transcript = tmp_path / "sess-1234.jsonl"
    transcript.write_text("", encoding="utf-8")
    assert cr.list_subagents(transcript) == []

    sub_dir = tmp_path / "sess-1234" / "subagents"
    sub_dir.mkdir(parents=True)

    good = sub_dir / "agent-a1.jsonl"
    good.write_text("", encoding="utf-8")
    (sub_dir / "agent-a1.meta.json").write_text(
        json.dumps({"agentType": "research", "description": "Explore logs"}),
        encoding="utf-8",
    )

    missing_meta = sub_dir / "agent-a2.jsonl"
    missing_meta.write_text("", encoding="utf-8")

    corrupt_meta = sub_dir / "agent-a3.jsonl"
    corrupt_meta.write_text("", encoding="utf-8")
    (sub_dir / "agent-a3.meta.json").write_text("{broken json", encoding="utf-8")

    # Non-matching files and directories in subagents/ are ignored.
    (sub_dir / "notes.txt").write_text("ignore", encoding="utf-8")
    (sub_dir / "agent-dir.jsonl").mkdir()

    found = cr.list_subagents(transcript)
    assert [row["agent_file_id"] for row in found] == ["a1", "a2", "a3"]

    assert found[0]["status"] == "ok"
    assert found[0]["agent_type"] == "research"
    assert found[0]["description"] == "Explore logs"
    assert found[0]["label"] == "research · Explore logs"
    assert found[0]["error"] is None

    assert found[1]["status"] == "label not known"
    assert found[1]["label"] == "label not known"
    assert "agent-a2.meta.json" in (found[1]["error"] or "")

    assert found[2]["status"] == "label not known"
    assert found[2]["label"] == "label not known"
    assert "agent-a3.meta.json" in (found[2]["error"] or "")


def test_claude_records_purity_ast() -> None:
    source_path = SCRIPTS_DIR / "claude_records.py"
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(source_path))

    stdlib = sys.stdlib_module_names
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported_roots.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module
            imported_roots.add(node.module.split(".")[0])
        elif isinstance(node, ast.ExceptHandler):
            assert node.type is not None, "bare except is forbidden"
            if isinstance(node.type, ast.Name):
                assert node.type.id != "ImportError"
        elif isinstance(node, ast.Attribute):
            assert node.attr not in {"scandir", "glob", "rglob", "st_mtime", "st_mtime_ns", "sleep"}
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                assert kw.arg != "timeout"

    assert imported_roots <= stdlib
    assert "sqlite3" not in imported_roots
    assert "Room" not in source
    assert "host.sqlite3" not in source
    assert "STEER_PREFIXES" not in source
    assert "STEER_HEAD" not in source
    assert ("record" + "_kind") not in source
