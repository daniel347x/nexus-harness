"""Isolated Unit 9 Chain 1 Chunk B tests: WO-6 real native decoders, WO-8 boom_seat_caller, and WO-5 cut-flag cleanup.

All tests run strictly against private tmp_path fixtures and real private Room stores under conftest.py:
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
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import schema as state_schema
from engine.store import Store

NEON_HOST_UUID = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
NEON_SID = "agy-" + NEON_HOST_UUID
NEON_NATIVE_UUID = "7ab29230-d1b4-43d0-b016-2fd0cc434618"
CLAUDE_SID = "cc-11111111-2222-4333-8444-555555555555"
T0 = 1_796_469_285.0


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_PRIVATE_STORES = []


@pytest.fixture(autouse=True)
def _close_private_rooms():
    yield
    while _PRIVATE_STORES:
        _PRIVATE_STORES.pop().close()


class _MemRoom(Room):
    """Real in-memory Store and Room over explicitly seeded native observation rows."""

    def __init__(self, sessions: dict[str, dict[str, Any]], *, broken: bool = False) -> None:
        store = Store.memory()
        _PRIVATE_STORES.append(store)
        if not broken:
            state_schema.ensure(store)
            # [ap:40QKKD] rev 5 §2.2: Room.session reads purges by PK.
            purge_schema.ensure(store)
        else:
            super().__init__(store)
            return
        columns = {row["name"] for row in store.read("PRAGMA table_info(sessions)")}
        with store.write("state") as tx:
            for sid, observed in sessions.items():
                row = {
                    "engine": "opencode", "role": "worker", "program_kind": "freestanding",
                    "close_on_done": 1, "holds_seat": 0, "covered_seq": 0, "started_at": T0,
                    "stop_kind": "done", "stopped_at": T0 + 30,
                    **observed, "id": sid,
                }
                assert set(row) <= columns
                names = list(row)
                tx.execute(
                    f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
                    tuple(row[name] for name in names),
                )
        super().__init__(store)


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

    run = {
        "runId": "run-u9-c1b-1",
        "program": "[ap:PROG01]",
        "target": "[ap:PROG01]",
        "title": "Chunk B Program",
        "scratch": str(tmp_path / "run"),
        "result": "[ap:RES001]",
        "exclusions": [],
    }
    folder = research.attempt_folder(run["scratch"], "answerer", 1)
    answer_path = folder / "answer.md"
    answer_path.write_text(answer_text, encoding="utf-8")
    observed = room.session(sid, live=False)["data"]
    run["seats"] = {"answerer": [{
        "rung": None, "ladder": None, "pool": None, "pool_read": None,
        "attempt": 1, "attemptKey": research.attempt_key(run["runId"], "answerer", 1),
        "attemptDir": str(folder), "agent": agent, "model": model.partition("#")[0],
        "variant": "xhigh", "session": sid, "socket": "[ap:ANS001]",
        "end": research._seat_terminal_end(observed),
        "deliverable": str(answer_path), "unchecked": str(folder / "unchecked.md"), "reasons": [],
    }]}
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
                "effort": "xhigh",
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
                "effort": "xhigh",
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
                "effort": "xhigh",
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
                "effort": "xhigh",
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


def test_wo6_neon_idless_planner_calls_fold_generic_clock_without_double_counting(tmp_path: Path) -> None:
    """WO-6: real Neon transcripts whose PLANNER_RESPONSE tool_calls omit id never double-count GENERIC rows."""
    oc_sh = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    transcript = tmp_path / "transcript_full.jsonl"
    rows = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "content": "<USER_REQUEST>\nCheck status.\n</USER_REQUEST>",
            "created_at": _iso(T0),
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "content": "",
            "input_tokens": 100,
            "cache_read_tokens": 200,
            "output_tokens": 20,
            "created_at": _iso(T0 + 3),
            "tool_calls": [
                {"name": "read_file", "args": {"Path": "/tmp/a"}},
                {"name": "run_command", "args": {"CommandLine": f"bash {oc_sh} ask \"[ap:PROG01]\" --wait --max 540"}},
            ],
        },
        {
            "step_index": 2,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "content": "file body",
            "created_at": _iso(T0 + 7),
        },
        {
            "step_index": 3,
            "type": "GENERIC",
            "source": "MODEL",
            "status": "DONE",
            "content": "ask reply",
            "created_at": _iso(T0 + 11),
        },
    ]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    room = _MemRoom(
        {
            NEON_SID: {
                "id": NEON_SID,
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "effort": "xhigh",
                "transcript_path": str(transcript),
                "engine_session_id": NEON_NATIVE_UUID,
                "run_dir": str(tmp_path),
            }
        }
    )

    msgs = answering.read_conversation(NEON_SID, room=room)
    assert len(msgs) == 2
    spend = answering.seat_usage(msgs)
    assert spend["modelCalls"] == 1
    assert spend["toolCalls"] == 2  # never 4 from GENERIC placeholder calls
    assert spend["asks"] == 1
    assert answering._seconds(msgs, msgs[0]["id"], 99.0) == 11.0


@pytest.mark.parametrize(
    ("bad_timestamp", "bad_tool_input"),
    [
        (int(T0), None),
        (int(T0 * 1000), None),
        ("2026-12-15T01:00:00", None),
        ("not-a-timestamp", None),
        (None, '{"command": "echo hi"}'),
    ],
)
def test_wo6_claude_outside_declared_shape_raises_decoder_error_and_preserves_answer_md(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_timestamp: Any,
    bad_tool_input: Any,
) -> None:
    """WO-6: Claude timestamps outside timezone-aware ISO-8601 or non-dict tool_use.input raise ClaudeReadError."""
    import claude_records

    transcript = tmp_path / "bad_claude.jsonl"
    records = [
        {
            "type": "user",
            "uuid": "u-1",
            "timestamp": bad_timestamp if bad_timestamp is not None else _iso(T0),
            "message": {"role": "user", "content": "Question"},
        },
        {
            "type": "assistant",
            "uuid": "a-1",
            "timestamp": _iso(T0 + 5),
            "message": {
                "id": "msg_01",
                "role": "assistant",
                "stop_reason": "end_turn",
                "usage": {"input_tokens": 10, "output_tokens": 5, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0},
                "content": [
                    {
                        "type": "tool_use",
                        "id": "toolu_1",
                        "name": "Bash",
                        "input": bad_tool_input if bad_tool_input is not None else {"command": "echo ok"},
                    }
                ],
            },
        },
    ]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    room = _MemRoom(
        {
            CLAUDE_SID: {
                "id": CLAUDE_SID,
                "engine": "claude",
                "model": "claude-opus-5-5",
                "effort": "xhigh",
                "login": "personal",
                "context_window": 1_000_000,
                "transcript_path": str(transcript),
            }
        }
    )

    with pytest.raises(claude_records.ClaudeReadError):
        answering.read_conversation(CLAUDE_SID, room=room)

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=CLAUDE_SID,
        agent="quick-opus55-xhigh",
        model="anthropic/claude-opus-5-5#xhigh",
        answer_text="Preserved Claude answer.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Preserved Claude answer."
    assert res["timing"] == "not known"
    assert res["message_count"] == "not known"
    assert res["tool_count"] == "not known"
    assert res["answerer"]["usageUnavailable"]


@pytest.mark.parametrize(
    ("bad_created_at", "bad_args"),
    [
        ("not-a-timestamp", None),
        (None, '{"CommandLine": "echo hi"}'),
    ],
)
def test_wo6_neon_outside_declared_shape_raises_decoder_error_and_preserves_answer_md(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_created_at: Any,
    bad_args: Any,
) -> None:
    """WO-6: Neon unparseable created_at or non-dict PLANNER_RESPONSE tool_calls[].args raise AgyReadError."""
    import agy_records

    transcript = tmp_path / "bad_neon.jsonl"
    rows = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "content": "<USER_REQUEST>\nQuestion\n</USER_REQUEST>",
            "created_at": bad_created_at if bad_created_at is not None else _iso(T0),
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "content": "",
            "input_tokens": 10,
            "cache_read_tokens": 20,
            "output_tokens": 5,
            "created_at": _iso(T0 + 4),
            "tool_calls": [
                {
                    "id": "call-1",
                    "name": "run_command",
                    "args": bad_args if bad_args is not None else {"CommandLine": "echo ok"},
                }
            ],
        },
    ]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    room = _MemRoom(
        {
            NEON_SID: {
                "id": NEON_SID,
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "effort": "xhigh",
                "login": "dan@personal",
                "context_window": 1_048_576,
                "transcript_path": str(transcript),
                "engine_session_id": NEON_NATIVE_UUID,
                "run_dir": str(tmp_path),
            }
        }
    )

    with pytest.raises(agy_records.AgyReadError):
        answering.read_conversation(NEON_SID, room=room)

    res = _run_answer_with_seat(
        monkeypatch,
        tmp_path,
        room=room,
        sid=NEON_SID,
        agent="quick-neon-xhigh",
        model="antigravity/gemini-4-neon#xhigh",
        answer_text="Preserved Neon answer.",
    )
    assert res["status"] == "ready"
    assert res["text"] == "Preserved Neon answer."
    assert res["timing"] == "not known"
    assert res["message_count"] == "not known"
    assert res["tool_count"] == "not known"
    assert res["answerer"]["usageUnavailable"]


def test_wo6_zero_key_fallback_on_neon_tool_input_and_shell_ask_keys(tmp_path: Path) -> None:
    """WO-6: Neon never falls back from args to input, and _is_ask reads only each tool's declared command key."""
    oc_sh = "/mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
    ask_cmd = f"bash {oc_sh} ask \"[ap:PROG01]\" --wait --max 540"
    transcript = tmp_path / "neon_no_fallback.jsonl"
    rows = [
        {
            "step_index": 0,
            "type": "USER_INPUT",
            "source": "USER_EXPLICIT",
            "status": "DONE",
            "content": "<USER_REQUEST>\nQuestion\n</USER_REQUEST>",
            "created_at": _iso(T0),
        },
        {
            "step_index": 1,
            "type": "PLANNER_RESPONSE",
            "source": "MODEL",
            "status": "DONE",
            "content": "",
            "input_tokens": 10,
            "cache_read_tokens": 20,
            "output_tokens": 5,
            "created_at": _iso(T0 + 2),
            "tool_calls": [
                {"id": "c-wrong-key", "name": "run_command", "input": {"CommandLine": ask_cmd}},
                {"id": "c-wrong-cmd-key", "name": "run_command", "args": {"command": ask_cmd}},
            ],
        },
    ]
    transcript.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    room = _MemRoom(
        {
            NEON_SID: {
                "id": NEON_SID,
                "engine": "antigravity",
                "model": "gemini-4-neon",
                "effort": "xhigh",
                "transcript_path": str(transcript),
                "engine_session_id": NEON_NATIVE_UUID,
                "run_dir": str(tmp_path),
            }
        }
    )

    msgs = answering.read_conversation(NEON_SID, room=room)
    spend = answering.seat_usage(msgs)
    assert spend["toolCalls"] == 2
    assert spend["asks"] == 0
    assert msgs[1]["content"][0]["state"]["input"] is None
    assert answering._is_ask({"name": "Bash", "input": {"CommandLine": ask_cmd}}) is False
    assert answering._is_ask({"name": "run_command", "input": {"command": ask_cmd}}) is False


# --------------------------------------------------------------------------- WO-8: boom_seat_caller I-3 signature


def test_wo8_boom_seat_caller_uses_i3_session_identity_and_room() -> None:
    """WO-8: boom_seat_caller(env={}) returns None (no TypeError) and valid I-3 env resolves Room.session(sid)."""
    room = _MemRoom(
        {
            "cc-ans-1": {"id": "cc-ans-1", "row": "MGR_TOOL.boom", "role": "worker"},
            "ses-res-1": {"id": "ses-res-1", "started_by_job": "job:oc-boom", "role": "worker"},
            "agy-find-1": {"id": "agy-find-1", "row": "MGR_TOOL.finder", "role": "worker"},
            "cc-cond-1": {"id": "cc-cond-1", "row": "CONDUCTOR.primary", "role": "conductor"},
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
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-ans-1"}, room=room) == "MGR_TOOL.boom"
    assert oc_view.boom_seat_caller(env={"OPENCODE_SESSION_ID": "ses-res-1"}, room=room) == "job:oc-boom"
    assert oc_view.boom_seat_caller(env={"AGY_CONTEXT_EXECUTION_ID": "agy-find-1"}, room=room) == "MGR_TOOL.finder"
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1"}, room=room) is None
    assert oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-missing"}, room=room) is None

    # Non-not_found Room errors propagate visibly (zero swallow).
    with pytest.raises(RuntimeError, match="unknown_coverage"):
        oc_view.boom_seat_caller(env={"CC_CONTEXT_EXECUTION_ID": "cc-ans-1"}, room=_MemRoom({}, broken=True))


# --------------------------------------------------------------------------- WO-5: Dan Cut 1 & retired flags


def _extract_oc_commands(text: str) -> list[tuple[str, list[str]]]:
    """Extract every `oc.sh <cmd> <args...>` invocation from generated prose/commands and tokenize argv."""
    import re
    import shlex

    normalized = (
        text.replace("‹id or \"[ap:PROG01]\"›", "\"[ap:PROG01]\"")
        .replace("‹a worker's id from workers:›", "cc-worker-1")
        .replace("‹id›", "cc-worker-1")
        .replace("M-‹n›", "M-42")
        .replace("M-‹current›", "M-42")
    )
    found: list[tuple[str, list[str]]] = []
    # Match `oc.sh <subcmd> ...` up to newline, backtick, semicolon, or heredoc/shell terminator.
    pattern = re.compile(r"oc\.sh[\"']?\s+(ask|steer|ring|card)\b([^\n`';]*)")
    for match in pattern.finditer(normalized):
        subcmd = match.group(1)
        tail = match.group(2)
        # Strip trailing heredoc / prose punctuation outside command tokens.
        tail = re.split(r"<<|\s+saying\b|\s+with\b|\s+on\b|\s+\(", tail, maxsplit=1)[0].rstrip(".,:)")
        tokens = shlex.split(tail)
        if tokens:
            found.append((subcmd, tokens))
    return found


def _assert_all_commands_parse(text: str, *, require_subcmds: set[str]) -> list[tuple[str, list[str]]]:
    import oc_ask
    import oc_card
    import oc_ring
    import oc_steer

    parsers = {
        "ask": oc_ask.build_parser(),
        "steer": oc_steer.build_parser(),
        "ring": oc_ring.build_parser(),
    }
    card_stop = oc_card.stop_parser()
    card_prog = oc_card.parser()
    commands = _extract_oc_commands(text)
    seen = {sub for sub, _ in commands}
    assert require_subcmds <= seen, f"missing expected subcommands {require_subcmds - seen} in {commands!r}"
    for subcmd, argv in commands:
        if subcmd == "card":
            parser = card_stop if "--covers" in argv or any(tok.startswith("--") for tok in argv[:1]) else card_prog
            parsed = parser.parse_args(argv)
        else:
            parsed = parsers[subcmd].parse_args(argv)
        assert parsed is not None
    return commands


def test_wo5_view_answer_and_research_briefs_parse_cleanly_with_zero_cut_or_retired_flags(tmp_path: Path) -> None:
    """The retained answering brief emits direct correlated asks + card stops and zero cut/foreground-wait flags."""
    import oc_ask
    import oc_card
    from oc_view_cache import tool_numbers

    run = {
        "runId": "boom-run-wo5",
        "target": "[ap:PROG01]",
        "program": "[ap:PROG01]",
        "title": "Cut 1 Test Program",
        "hint": "What changed?",
        "scratch": str(tmp_path / "ans"),
        "route": "direct",
        "job": "outside",
        "tools": tool_numbers("large"),
        # Even if a legacy receipt dict carries stale checkModel, generated briefs must ignore it.
        "checkModel": "claude-haiku-5-5:xhigh",
        "exclusions": [],
    }
    prepared_ans = answering.prepare_answer(run, "# Material\n## Dan's summary focus (JSON string)\n\"What changed?\"", clauses=[])
    brief_ans = prepared_ans["brief"]

    # Foreground --wait/--wait-on teaching is gone; negative explanatory guidance may still name --wait/--wait-on
    # in prohibitions, so executable ask flags are verified via extracted parsed commands rather than whole-brief absence.
    for forbidden in (
        "--check-model",
        "--check-answer",
        "--when-idle",
        "seat wait",
        "--force ",
        "--wait --max",
        "on exit 2",
        "in the foreground",
    ):
        assert forbidden not in brief_ans, f"forbidden {forbidden!r} found in answer brief"

    commands = _assert_all_commands_parse(brief_ans, require_subcmds={"ask", "steer", "ring", "card"})

    ask_parser = oc_ask.build_parser()
    ask_commands = [argv for subcmd, argv in commands if subcmd == "ask"]
    assert len(ask_commands) >= 2
    for argv in ask_commands:
        assert "--wait" not in argv and "--wait-on" not in argv and "--max" not in argv, (
            f"executable ask command still carries foreground wait flag: {argv!r}"
        )
        parsed = ask_parser.parse_args(argv)
        assert parsed.wait is False
        assert parsed.wait_on is None
        assert parsed.file == "-"

    card_parser = oc_card.stop_parser()
    card_parsed = [card_parser.parse_args(argv) for subcmd, argv in commands if subcmd == "card"]
    assert any(c.stop_kind == "waiting" and c.covers == "M-42" and not c.close for c in card_parsed), (
        f"missing card --waiting --covers in {commands!r}"
    )
    assert any(c.stop_kind == "done" and c.covers == "M-42" for c in card_parsed), (
        f"missing card --done --covers in {commands!r}"
    )


def test_wo5_engage_moves_emit_valid_ask_and_steer_commands_and_keep_force_context() -> None:
    """The engage ask and offer commands use direct Mail, preserving current parsers and --force-context."""
    import oc_engage

    card_mid_turn = {
        "handle": "[ap:PROG01]",
        "kind": "full",
        "lifecycle": "open",
        "excluded_families": [],
        "state": {"word": "running", "text": "running"},
        "conductor": {
            "live": True,
            "status": "mid-turn",
            "number": 7,
            "session": "cc-cond-7",
            "model": "claude-opus-5-5",
            "room": {"past": False, "land_by": 0.9, "refusal_line": 0.9},
            "why": "mid-turn",
        },
        "workers": [{"session": "cc-wk-1", "askable": True, "status": "idle", "why": "idle"}],
    }
    moves = oc_engage.moves_of(card_mid_turn)
    all_text = "\n".join(f"{m.get('command', '')}\n{m.get('note', '')}\n{m.get('why', '')}" for m in moves)
    commands_only = "\n".join(m["command"] for m in moves if m.get("command"))
    assert "--when-idle" not in all_text
    assert "--check-answer" not in all_text
    assert "--check-model" not in all_text
    _assert_all_commands_parse(commands_only, require_subcmds={"ask", "steer"})

    # Past land-by conductor with askable worker: keeps --force-context guidance intact and parses cleanly.
    card_past = {
        **card_mid_turn,
        "conductor": {
            **card_mid_turn["conductor"],
            "status": "idle",
            "room": {"past": True, "land_by": 0.9, "refusal_line": 0.9},
        },
    }
    moves_past = oc_engage.moves_of(card_past)
    ask_move = next(m for m in moves_past if m["move"] == "ask")
    assert ask_move["open"] is True
    assert "--when-idle" not in ask_move["command"]
    assert "--force-context" in ask_move["note"]
    _assert_all_commands_parse(ask_move["command"], require_subcmds={"ask"})


def test_wo5_oc_view_drops_check_model_and_result_page_hint_parses_cleanly(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """WO-5: oc_view drops --check-model / helpers, signatures drop check_model, and fork-result ask parses cleanly."""
    import inspect
    from types import SimpleNamespace
    import oc_view_run
    import oc_view_summary

    assert not hasattr(oc_view, "_default_check_model")
    assert not hasattr(oc_view, "_check_model")
    assert "check_model" not in inspect.signature(oc_view_run.request).parameters
    assert "check_model" not in inspect.signature(oc_view_run.observe).parameters
    assert "check_model" not in inspect.signature(oc_view_summary.summarize_rows).parameters

    # CLI refuses cut --check-model flag cleanly with exit 2.
    with pytest.raises(SystemExit) as raised:
        oc_view.main(["[ap:PROG01]", "--tools", "--hint", "Q", "--check-model", "claude-haiku-5-5"])
    assert raised.value.code == 2
    assert "unrecognized arguments: --check-model" in capsys.readouterr().err

    # Fork result page question advice emits an accepted direct ask with an explicit question file.
    import oc_view_find

    class _FakeResultWF:
        def __init__(self, *, lightweight: bool = False) -> None:
            del lightweight

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def read_note(self, handle: str) -> tuple[str, str]:
            return (
                f"[name: not editable] {handle} 🍴 RESULT · Fork check",
                "Worker: cc-fork-1 · of Manager-Session-425\n## Result\nDone.",
            )

    monkeypatch.setattr(oc_view, "Workflowy", _FakeResultWF)
    monkeypatch.setattr(oc_view, "last_words", lambda fork, room=None: (None, None))
    monkeypatch.setattr(oc_view_find, "read_fork_dates", lambda forks: {})
    rc = asyncio.run(
        oc_view.run_result_pages(
            SimpleNamespace(json=False, hint="Why did the fork stop?", no_workflowy=False),
            ["[ap:FORK01]"],
        )
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "--when-idle" not in out
    assert "--file QUESTION_FILE" in out
    _assert_all_commands_parse(out, require_subcmds={"ask"})


def test_wo5_zero_cut_or_retired_flag_hits_across_all_seven_production_modules() -> None:
    """WO-5 forcing-function grep across all 7 owned Boom and engage production files (including oc_view.py)."""
    import re

    forbidden = re.compile(r"checkModel|check_model|check-model|check-answer|when-idle|seat wait|--force(?!-context)")
    targets = (
        "oc_view.py",
        "oc_view_answer.py",
        "oc_view_research.py",
        "oc_engage.py",
        "oc_view_now.py",
        "oc_view_run.py",
        "oc_view_summary.py",
    )
    for name in targets:
        src = (SCRIPTS / name).read_text(encoding="utf-8")
        hit = forbidden.search(src)
        assert hit is None, f"{name} still matches forbidden WO-5 token: {hit.group(0)!r}"
