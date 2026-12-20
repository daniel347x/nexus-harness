"""Unit 9 real-ClaudeReader contract tests for ClaudeFacade.{live_address,events,target_info,context,snapshot}.

Uses ONLY a real 0-arg ClaudeReader(), real ClaudeFacade, private JSONL transcripts under tmp_path,
and private Room-shaped row dicts; never opens live engine.sqlite3, live transcripts, or host sockets.
"""
from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "transcription-pane"))

import claude_live  # noqa: E402
from claude_reader import ClaudeReader, ReaderError  # noqa: E402

NATIVE_UUID = "22222222-2222-4222-8222-222222222222"
EXECUTION_ID = "cc-" + NATIVE_UUID


def _uid(n: int) -> str:
    return str(uuid.UUID(int=n))


def _write_transcript(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _user_record(n: int, text: str, parent: int | None = None, *, ts: str = "2026-12-16T10:00:00Z") -> dict:
    return {
        "sessionId": NATIVE_UUID,
        "uuid": _uid(n),
        "parentUuid": _uid(parent) if parent is not None else None,
        "type": "user",
        "timestamp": ts,
        "version": "synthetic-v1",
        "isSidechain": False,
        "cwd": "/private-fixture",
        "origin": {"kind": "human"},
        "message": {"role": "user", "content": text},
    }


def _assistant_record(
    n: int,
    text: str,
    parent: int,
    *,
    msg_id: str | None = None,
    ts: str = "2026-12-16T10:00:05Z",
    tool_use: dict | None = None,
) -> dict:
    blocks: list[dict] = [{"type": "text", "text": text}]
    if tool_use is not None:
        blocks.append(tool_use)
    return {
        "sessionId": NATIVE_UUID,
        "uuid": _uid(n),
        "parentUuid": _uid(parent),
        "type": "assistant",
        "timestamp": ts,
        "version": "synthetic-v1",
        "isSidechain": False,
        "cwd": "/private-fixture",
        "message": {
            "id": msg_id or f"msg_{n:04d}",
            "role": "assistant",
            "model": "claude-opus-4-6",
            "content": blocks,
        },
    }


def _tool_result_record(n: int, parent: int, tool_use_id: str, output: str, *, ts: str = "2026-12-16T10:00:06Z") -> dict:
    return {
        "sessionId": NATIVE_UUID,
        "uuid": _uid(n),
        "parentUuid": _uid(parent),
        "type": "user",
        "timestamp": ts,
        "version": "synthetic-v1",
        "isSidechain": False,
        "cwd": "/private-fixture",
        "message": {
            "role": "user",
            "content": [{"type": "tool_result", "tool_use_id": tool_use_id, "content": output}],
        },
    }


class _Rooms:
    def __init__(self, rows: dict[str, dict]):
        self.rows = rows

    def __call__(self, session_id: str) -> dict:
        row = self.rows.get(session_id)
        if row is None:
            return {"ok": False, "code": "not_found", "message": f"no row for {session_id}"}
        return {"ok": True, "data": dict(row)}


def _claude_row(transcript_path: str | None, **overrides) -> dict:
    row = {
        "id": EXECUTION_ID,
        "engine": "claude",
        "generation": 2,
        "role": "Manager",
        "process": "alive",
        "close_requested_at": None,
        "parked_reason": None,
        "engine_session_id": NATIVE_UUID,
        "transcript_path": transcript_path,
        "cwd": "/private-fixture",
        "started_at": 1796000000.0,
        "label": "Manager-Session-Test",
    }
    row.update(overrides)
    return row


def _facade(rows: dict[str, dict]) -> tuple[ClaudeReader, claude_live.ClaudeFacade]:
    reader = ClaudeReader()
    assert not hasattr(reader, "live_address"), "9g ClaudeReader must remain stateless without live_address"
    facade = claude_live.ClaudeFacade(reader, room=_Rooms(rows), open_managers=lambda: [])
    return reader, facade


def test_live_address_for_claude_uses_recorded_facts_without_reader_live_address(tmp_path):
    transcript = _write_transcript(tmp_path / "t.jsonl", [_user_record(1, "Hello")])
    _, facade = _facade({EXECUTION_ID: _claude_row(str(transcript))})

    refs = facade.live_address(EXECUTION_ID)
    assert isinstance(refs, list) and len(refs) == 2
    assert facade._get_live(refs[0], "session") == (EXECUTION_ID, 2)
    assert facade._get_live(refs[1], "scope") == (EXECUTION_ID, 2, "main")

    # Subagent addressing, missing/blank transcript_path, or missing native id return None cleanly.
    assert facade.live_address(EXECUTION_ID, agent="sub-1") is None

    _, no_path = _facade({EXECUTION_ID: _claude_row(None)})
    assert no_path.live_address(EXECUTION_ID) is None

    _, blank_path = _facade({EXECUTION_ID: _claude_row("   ")})
    assert blank_path.live_address(EXECUTION_ID) is None

    _, no_native = _facade({EXECUTION_ID: _claude_row(str(transcript), engine_session_id=None)})
    assert no_native.live_address(EXECUTION_ID) is None


def test_events_target_info_and_context_work_end_to_end_against_real_claude_reader(tmp_path):
    transcript = _write_transcript(
        tmp_path / "conv.jsonl",
        [
            _user_record(1, "First user question for Refine."),
            _assistant_record(
                2,
                "First assistant answer.",
                parent=1,
                tool_use={"type": "tool_use", "id": "toolu_01", "name": "Read", "input": {"path": "/a"}},
            ),
            _tool_result_record(3, parent=2, tool_use_id="toolu_01", output="file contents"),
            _user_record(4, "Second user follow-up.", parent=3, ts="2026-12-16T10:01:00Z"),
            _assistant_record(5, "Second assistant reply.", parent=4, ts="2026-12-16T10:01:05Z"),
        ],
    )
    reader, facade = _facade({EXECUTION_ID: _claude_row(str(transcript))})

    session_ref, scope_ref = facade.live_address(EXECUTION_ID)
    page = facade.events(sessionRef=session_ref, scopeRef=scope_ref)

    assert page["status"] == "complete"
    assert page["rowSource"] == "native-transcript"
    assert page["sourceComplete"] is True
    assert len(page["events"]) == 4  # 2 user + 2 assistant (tool_result merges onto assistant call)
    assert page["events"][0]["text"] == "First user question for Refine."
    assert page["events"][-1]["text"] == "Second assistant reply."
    last_uuid = page["events"][-1]["uuid"]

    # target_info unpacks ClaudeReader's 2-tuple leafRef (identity, last_uuid) without IndexError.
    assert page["targetInfo"]["leafUuid"] == last_uuid
    assert facade.target_info(page)["leafUuid"] == last_uuid
    assert facade.target_info({**page, "leafRef": None})["leafUuid"] is None

    # Addressing by targetRef, fromSeq, and leafRef all route cleanly through 9g ClaudeReader.events.
    by_target = facade.events(targetRef=page["targetRef"])
    assert by_target["events"][-1]["uuid"] == last_uuid
    assert by_target["targetInfo"]["leafUuid"] == last_uuid

    from_seq = facade.events(sessionRef=session_ref, scopeRef=scope_ref, fromSeq=2)
    assert [e["seq"] for e in from_seq["events"]] == [2, 3]

    by_leaf = facade.events(sessionRef=session_ref, scopeRef=scope_ref, leafRef=page["leafRef"])
    assert by_leaf["events"][-1]["uuid"] == last_uuid

    # Matching fileEpoch succeeds; mismatched fileEpoch refuses stale-epoch cleanly.
    same_epoch = facade.events(sessionRef=session_ref, scopeRef=scope_ref, fileEpoch=page["fileEpoch"])
    assert same_epoch["fileEpoch"] == page["fileEpoch"]
    with pytest.raises(ReaderError) as stale_epoch:
        facade.events(sessionRef=session_ref, scopeRef=scope_ref, fileEpoch="wrong-epoch")
    assert stale_epoch.value.code == 409 and stale_epoch.value.status == "stale-epoch"

    # ClaudeFacade.context succeeds end-to-end over the live Claude targetRef.
    ctx = facade.context(page["targetRef"], 1)
    assert ctx["status"] == "stored"
    assert ctx["rowSource"] == "native-transcript"
    assert ctx["leafUuid"] == last_uuid
    assert "First user question for Refine." in ctx["text"]
    assert "Second assistant reply." in ctx["text"]

    # ClaudeFacade.snapshot delegates Claude callRef cleanly to 9g ClaudeReader.snapshot.
    call_ref = page["events"][1]["calls"][0]["callRef"]
    snap = facade.snapshot(call_ref, page["fileEpoch"])
    assert snap["output"] == "file contents"
    assert snap["provenance"] == "recorded-jsonl"
    assert reader.snapshot(call_ref, page["fileEpoch"])["output"] == "file contents"


def test_events_cursor_pagination_walks_past_100_rows(tmp_path):
    records = []
    for i in range(1, 106):
        if i % 2 == 1:
            records.append(_user_record(i, f"User turn {i}", parent=i - 1 if i > 1 else None))
        else:
            records.append(_assistant_record(i, f"Assistant turn {i}", parent=i - 1))
    transcript = _write_transcript(tmp_path / "paged.jsonl", records)
    _, facade = _facade({EXECUTION_ID: _claude_row(str(transcript))})

    session_ref, scope_ref = facade.live_address(EXECUTION_ID)
    page1 = facade.events(sessionRef=session_ref, scopeRef=scope_ref)
    assert len(page1["events"]) == 100
    assert page1["hasMore"] is True
    assert isinstance(page1["nextCursor"], str)

    page2 = facade.events(sessionRef=session_ref, scopeRef=scope_ref, cursor=page1["nextCursor"])
    assert len(page2["events"]) == 5
    assert page2["hasMore"] is False
    assert page2["events"][0]["seq"] == 100
    assert page2["events"][-1]["seq"] == 104


def test_events_returns_no_transcript_yet_when_path_absent_and_refuses_unknown_refs(tmp_path):
    _, facade = _facade({EXECUTION_ID: _claude_row(None)})
    authority = facade.target_authority(executionId=EXECUTION_ID)
    page = facade.events(targetRef=authority["targetRef"])
    assert page["status"] == "no-transcript-yet"
    assert page["events"] == []
    assert page["leafRef"] is None
    assert page["sourceComplete"] is False

    # Unrecognized non-live refs are refused cleanly (never delegated to retired ClaudeReader.events kwargs).
    with pytest.raises(ReaderError) as bad_target:
        facade.events(targetRef="not_a_live_facade_handle_000000")
    assert bad_target.value.code == 409 and bad_target.value.status == "stale"

    with pytest.raises(ReaderError) as bad_session:
        facade.events(sessionRef="not_a_live_session_handle_00000", scopeRef="not_a_live_scope_handle_000000")
    assert bad_session.value.code == 409 and bad_session.value.status == "stale"

    with pytest.raises(ReaderError) as missing_refs:
        facade.events()
    assert missing_refs.value.code == 400 and missing_refs.value.status == "schema"
