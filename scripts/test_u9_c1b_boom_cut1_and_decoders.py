"""Isolated Unit 9 Chain 1 Chunk B tests: WO-6 real native decoders, WO-8 boom_seat_caller, and WO-5 cut-flag cleanup.

All tests run strictly against private tmp_path fixtures and in-memory Room doubles under conftest.py:
zero live stores, zero live hosts/OpenCode/Workflowy calls, zero mock replacements of claude_records or
agy_records read_conversation, and zero mock replacements of oc_ask/oc_steer/oc_ring argument parsers.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import allocator_providers  # noqa: E402
import oc_view  # noqa: E402
import oc_view_answer as answering  # noqa: E402
import oc_view_research as research  # noqa: E402

NEON_HOST_UUID = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
NEON_SID = "agy-" + NEON_HOST_UUID
NEON_NATIVE_UUID = "7ab29230-d1b4-43d0-b016-2fd0cc434618"
CLAUDE_SID = "cc-11111111-2222-4333-8444-555555555555"
T0 = 1_796_469_285.0


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _MemRoom:
    """In-memory Room double for isolated oc_view / oc_view_answer tests (zero live store I/O)."""

    def __init__(self, sessions: dict[str, dict[str, Any]], *, broken: bool = False) -> None:
        self._sessions = {k: dict(v) for k, v in sessions.items()}
        self._broken = broken
        self.store = self

    def close(self) -> None:
        return None

    def session(self, sid: str, *, live: bool = True) -> dict[str, Any]:
        del live
        if self._broken:
            return {"ok": False, "error": {"code": "store_error", "message": "corrupt store"}}
        row = self._sessions.get(sid)
        if row is None:
            return {"ok": False, "error": {"code": "not_found", "message": f"missing {sid}"}}
        return {"ok": True, "data": dict(row)}


class _FakeWF:
    async def call(self, family: str, verb: str, params: dict[str, Any] | None = None) -> str:
        del params
        if (family, verb) == ("node", "read"):
            return "clause body"
        if (family, verb) == ("anchor", "point.capture"):
            return json.dumps({"success": True, "ap_id": "[ap:ANS001]"})
        return "{}"


def _write_claude_transcript(path: Path) -> Path:
    oc_sh = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    records = [
        {
            "type": "user",
            "uuid": "u-1",
            "timestamp": _iso(T0),
            "message": {"role": "user", "content": "Answer the Boom question."},
        },
        {
            "type": "assistant",
            "uuid": "a-1a",
            "timestamp": _iso(T0 + 5),
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_reason": None,
                "usage": {
                    "input_tokens": 120,
                    "cache_read_input_tokens": 4000,
                    "cache_creation_input_tokens": 300,
                    "output_tokens": 40,
                },
                "content": [
                    {"type": "text", "text": "Checking with the Conductor."},
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Bash",
                        "input": {"command": f"bash {oc_sh} ask \"[ap:PROG01]\" --wait --max 540 <<'EOF'\nStatus?\nEOF"},
                    },
                ],
            },
        },
        {
            "type": "assistant",
            "uuid": "a-1b",
            "timestamp": _iso(T0 + 7),
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_reason": "tool_use",
                "usage": {
                    "input_tokens": 120,
                    "cache_read_input_tokens": 4000,
                    "cache_creation_input_tokens": 300,
                    "output_tokens": 55,
                },
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_2",
                        "name": "Bash",
                        "input": {"command": f"bash {oc_sh} ask --wait-on M-12"},
                    },
                ],
            },
        },
        {
            "type": "user",
            "uuid": "u-tr-1",
            "timestamp": _iso(T0 + 12),
            "message": {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_1", "content": "Answer text"},
                    {"type": "tool_result", "tool_use_id": "toolu_2", "content": "Done"},
                ],
            },
        },
        {
            "type": "assistant",
            "uuid": "a-2",
            "timestamp": _iso(T0 + 25),
            "message": {
                "id": "msg_02",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "stop_reason": "end_turn",
                "usage": {
                    "input_tokens": 200,
                    "cache_read_input_tokens": 4500,
                    "cache_creation_input_tokens": 100,
                    "output_tokens": 180,
                },
                "content": [
                    {"type": "text", "text": "Wrote answer.md."},
                ],
            },
        },
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _write_neon_transcript(path: Path) -> Path:
    oc_sh = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    planner_calls = [
        {
            "id": "call-1",
            "name": "mcp_workflowy_node",
            "args": {"verb": "read", "params": {"node_handle": "[ap:PROG01]"}},
        },
        {
            "id": "call-2",
            "name": "run_command",
            "args": {"CommandLine": f"bash {oc_sh} ask \"[ap:PROG01]\" --wait --max 540 <<'EOF'\nWhy?\nEOF"},
        },
    ]
    rows = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "content": "<USER_REQUEST>\nAnswer the Boom question.\n</USER_REQUEST>",
            "created_at": _iso(T0),
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "content": "Checking records and asking.",
            "input_tokens": 150,
            "cache_read_tokens": 3000,
            "output_tokens": 45,
            "created_at": _iso(T0 + 4),
            "tool_calls": planner_calls,
        },
        {
            "step_index": 2,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "content": "node body",
            "created_at": _iso(T0 + 6),
            "tool_calls": [planner_calls[0]],
        },
        {
            "step_index": 3,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "content": "Conductor reply",
            "created_at": _iso(T0 + 10),
            "tool_calls": [planner_calls[1]],
        },
        {
            "step_index": 4,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "content": "Wrote answer.md.",
            "input_tokens": 250,
            "cache_read_tokens": 3500,
            "output_tokens": 90,
            "created_at": _iso(T0 + 18),
        },
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _run_answer_with_seat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    room: _MemRoom,
    sid: str,
    agent: str,
    model: str,
    answer_text: str,
) -> dict[str, Any]:
    monkeypatch.setattr(
        allocator_providers,
        "model_entry",
        lambda model_id, path=None: {"window": 1_000_000},
    )

    async def fake_run_stage_seat(run, role, *, prepare, start, check, wf, log, progress=None, room=None, start_only=False):
        del start, wf, log, progress, room, start_only
        a_dir = research.attempt_folder(run["scratch"], role, 1)
        row = {
            "rung": 0,
            "attempt": 1,
            "attemptKey": research.attempt_key(run["runId"], role, 1),
            "attemptDir": str(a_dir),
            "agent": agent,
            "model": model,
            "variant": "xhigh",
            "session": sid,
            "socket": "[ap:ANS001]",
            "end": {"phase": "done", "category": "done"},
            "nudged": False,
            "reasons": [],
        }
        await prepare(row, None)
        Path(row["deliverable"]).write_text(answer_text, encoding="utf-8")
        run.setdefault("seats", {})[role] = [row]
        val = await check(row)
        return row, val

    monkeypatch.setattr(research, "run_stage_seat", fake_run_stage_seat)
    run = {
        "runId": "run-u9-c1b-1",
        "program": "[ap:PROG01]",
        "target": "[ap:PROG01]",
        "title": "Chunk B Program",
        "scratch": str(tmp_path / "run"),
        "result": "[ap:RES001]",
        "exclusions": [],
    }
    return asyncio.run(answering.answer(run, "Question prompt", wf=_FakeWF(), room=room))


# --------------------------------------------------------------------------- WO-6: Real native decoder adapters


def test_wo6_claude_real_decoder_reports_counts_tokens_and_timing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """WO-6: real claude_records.read_conversation produces non-zero messages, model calls, tools, asks, and tokens."""
    transcript = _write_claude_transcript(tmp_path / "claude.jsonl")
    room = _MemRoom(
        {
            CLAUDE_SID: {
                "id": CLAUDE_SID,
                "engine": "claude",
                "model": "claude-opus-5-5",
                "variant": "xhigh",
                "login": "personal",
                "context_window": 1_000_000,
                "transcript_path": str(transcript),
            }
        }
    )

    msgs = answering.read_conversation(CLAUDE_SID, room=room)
    assert len(msgs) == 3  # 1 user + 2 merged provider assistant replies (tool_result-only user records merged)
    spend = answering.seat_usage(msgs)
    assert spend["modelCalls"] == 2
    assert spend["toolCalls"] == 2
    assert spend["asks"] == 1  # --wait-on does not count as a new ask
    assert spend["peakInputTokens"] == 4800  # max(120+4000+300=4420, 200+4500+100=4800)
    assert spend["usage"] == {"input": 320, "cacheRead": 8500, "cacheWrite": 400, "output": 235}

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=CLAUDE_SID,
        agent="quick-opus55-xhigh",
        model="anthropic/claude-opus-5-5#xhigh",
        answer_text="Real Claude answer body.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Real Claude answer body."
    assert res["message_count"] == 3
    assert res["tool_count"] == 2
    assert res["seconds"] == 25.0
    assert res["answerer"]["modelCalls"] == 2
    assert res["answerer"]["asks"] == 1
    assert res["answerer"]["usage"] == {"input": 320, "cacheRead": 8500, "cacheWrite": 400, "output": 235}
    assert "usageUnavailable" not in res["answerer"]


def test_wo6_neon_real_decoder_reports_counts_tokens_and_timing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """WO-6: real agy_records.read_conversation produces non-zero messages, model calls, tools, asks, and tokens."""
    transcript = _write_neon_transcript(tmp_path / "transcript_full.jsonl")
    room = _MemRoom(
        {
            NEON_SID: {
                "id": NEON_SID,
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "variant": "xhigh",
                "login": "dan@personal",
                "context_window": 1_048_576,
                "transcript_path": str(transcript),
                "engine_session_id": NEON_NATIVE_UUID,
                "run_dir": str(tmp_path),
            }
        }
    )

    msgs = answering.read_conversation(NEON_SID, room=room)
    assert len(msgs) == 3  # 1 user + 2 PLANNER_RESPONSE calls (GENERIC steps fold without inflating modelCalls)
    spend = answering.seat_usage(msgs)
    assert spend["modelCalls"] == 2
    assert spend["toolCalls"] == 2
    assert spend["asks"] == 1  # run_command CommandLine invoking oc.sh ask
    assert spend["peakInputTokens"] == 3750  # max(150+3000=3150, 250+3500=3750)
    assert spend["usage"] == {"input": 400, "cacheRead": 6500, "cacheWrite": 0, "output": 135}

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=NEON_SID,
        agent="quick-neon-xhigh",
        model="antigravity/gemini-4-neon#xhigh",
        answer_text="Real Neon answer body.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Real Neon answer body."
    assert res["message_count"] == 3
    assert res["tool_count"] == 2
    assert res["seconds"] == 18.0
    assert res["answerer"]["modelCalls"] == 2
    assert res["answerer"]["asks"] == 1
    assert res["answerer"]["usage"] == {"input": 400, "cacheRead": 6500, "cacheWrite": 0, "output": 135}
    assert "usageUnavailable" not in res["answerer"]


@pytest.mark.parametrize("missing_engine_sid", [None, "", "   "])
def test_wo6_neon_missing_engine_session_id_raises_copy_unavailable_and_preserves_answer_md(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    missing_engine_sid: str | None,
) -> None:
    """WO-6: absent Neon engine_session_id raises CopyUnavailableError (never substitutes sid) and keeps answer.md."""
    transcript = _write_neon_transcript(tmp_path / "transcript_full.jsonl")
    room = _MemRoom(
        {
            NEON_SID: {
                "id": NEON_SID,
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "variant": "xhigh",
                "login": "dan@personal",
                "context_window": 1_048_576,
                "transcript_path": str(transcript),
                "engine_session_id": missing_engine_sid,
                "run_dir": str(tmp_path),
            }
        }
    )

    with pytest.raises(answering.CopyUnavailableError, match="engine_session_id"):
        answering.read_conversation(NEON_SID, room=room)

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=NEON_SID,
        agent="quick-neon-xhigh",
        model="antigravity/gemini-4-neon#xhigh",
        answer_text="Preserved Neon answer despite missing engine_session_id.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Preserved Neon answer despite missing engine_session_id."
    assert res["timing"] == "not known"
    assert res["message_count"] == "not known"
    assert res["tool_count"] == "not known"
    assert "engine_session_id" in res["answerer"]["usageUnavailable"]


def test_wo6_decoder_parse_error_preserves_already_written_answer_md(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """WO-6: non-fatal decoder/parse error after reading answer.md records 'not known' and never discards answer.md."""
    corrupt = tmp_path / "corrupt.jsonl"
    corrupt.write_text("{not valid json\n", encoding="utf-8")
    room = _MemRoom(
        {
            CLAUDE_SID: {
                "id": CLAUDE_SID,
                "engine": "claude",
                "model": "claude-opus-5-5",
                "variant": "xhigh",
                "login": "personal",
                "context_window": 1_000_000,
                "transcript_path": str(corrupt),
            }
        }
    )

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=CLAUDE_SID,
        agent="quick-opus55-xhigh",
        model="anthropic/claude-opus-5-5#xhigh",
        answer_text="Preserved answer despite corrupt transcript.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Preserved answer despite corrupt transcript."
    assert res["timing"] == "not known"
    assert res["message_count"] == "not known"
    assert res["tool_count"] == "not known"
    assert res["answerer"]["usageUnavailable"]
    header = answering.answerer_line(res["answerer"])
    assert "native usage unavailable" in header


# --------------------------------------------------------------------------- WO-8: boom_seat_caller I-3 signature


def test_wo8_boom_seat_caller_uses_i3_session_identity_and_room() -> None:
    """WO-8: boom_seat_caller(env={}) returns None (no TypeError) and valid I-3 env resolves Room.session(sid)."""
    room = _MemRoom(
        {
            "cc-ans-1": {"id": "cc-ans-1", "launcher": "oc_view.answer", "role": "worker"},
            "ses-res-1": {"id": "ses-res-1", "launcher": "oc_view.research", "role": "worker"},
            "agy-find-1": {"id": "agy-find-1", "launcher": None, "role": "boom_finder"},
            "cc-cond-1": {"id": "cc-cond-1", "launcher": "oc_launch", "role": "conductor"},
        }
    )

    # Empty env -> IdentityRefused caught cleanly, returns None without touching Room.
    assert oc_view.boom_seat_caller(env={}, room=_MemRoom({}, broken=True)) is None

    # Multiple session identity vars -> IdentityRefused caught cleanly, returns None.
    assert (
        oc_view.boom_seat_caller(
            env={"CC_CONTEXT_EXECUTION_ID": "cc-ans-1", "OPENCODE_SESSION_ID": "ses-res-1"},
            room=room,
        )
        is None
    )

    # Valid I-3 env resolves Room.session(sid) without AttributeError.
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-ans-1"}, room=room) == "oc_view.answer"
    assert oc_view.boom_seat_caller(env={"OPENCODE_SESSION_ID": "ses-res-1"}, room=room) == "oc_view.research"
    assert oc_view.boom_seat_caller(env={"AGY_CONTEXT_EXECUTION_ID": "agy-find-1"}, room=room) == "boom_finder"
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1"}, room=room) is None
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-missing"}, room=room) is None

    # Non-not_found Room errors propagate visibly (zero swallow).
    with pytest.raises(RuntimeError, match="corrupt store"):
        oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-ans-1"}, room=_MemRoom({}, broken=True))
