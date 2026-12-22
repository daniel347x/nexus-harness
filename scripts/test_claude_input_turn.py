"""Targeted tests for Room.claude_input_turn (rev 12, contract [ap:BIVE2U])."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys

import pytest

_SCRIPTS = str(Path(__file__).resolve().parent)
if _SCRIPTS not in sys.path:
    sys.path.insert(0, _SCRIPTS)

import _test_u3_host_fixture as fixture
import claude_records
from engine import room as room_mod
from engine.room import Room
from engine.state import messages, sessions
from test_claude_host_neon_one_prompt import _open_engine, _seed_passing, _seed_sender

_KEYS = {
    "message_id", "session_id", "native_id", "generation", "message_state",
    "state", "source", "outcome", "replied_at", "error", "reason",
}


def _data(answer):
    assert answer["ok"], answer
    data = answer["data"]
    assert set(data) == _KEYS
    assert (data["outcome"] is not None) == (data["state"] == "turn_ended")
    return data


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
    return path


def _passed(eng, sid, *, generation=1, seq=1, native_id="u-input-1"):
    mid = _seed_passing(
        eng, session_id=sid, generation=generation, native_id=native_id,
        witness={"pid": os.getpid(), "pid_start": 1, "boot_id": "claude-claim"},
        key=f"claude-reader:{sid}:{seq}",
    )
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET state='passed', passed_seq=? WHERE id=?", (seq, mid))
    return mid


def _no_process(*args, **kwargs):
    raise AssertionError("read_process must not run for this classification")


def _no_transcript(*args, **kwargs):
    raise AssertionError("claude_records.read_conversation must not run for this classification")


@pytest.fixture
def claude_store(tmp_path, monkeypatch):
    from claude_headless import accounts as claude_accounts
    from engine.login import fillers as login_fillers

    cfg = tmp_path / ".oc_config.json"
    cfg.write_text(json.dumps({"claude_max_seats": 10, "claude_quota_seven_day": 0.9}), encoding="utf-8")
    monkeypatch.setattr(login_fillers, "DEFAULT_OC_CONFIG_PATH", cfg)
    monkeypatch.setattr(claude_accounts, "evaluate_admission_result", lambda *a, **k: {"admitted": True})
    eng = _open_engine(tmp_path)
    with eng.write(fixture.start_write_modules()) as tx:
        _seed_sender(tx)
        sessions.start(
            tx,
            core_row={
                "id": "cc_reader", "engine": "claude", "role": "worker",
                "program": None, "program_kind": "freestanding",
                "generation": 1, "boot_id": "claude-boot",
                "binding_sha256": "claude-binding-hash",
                "run_dir": str(tmp_path / "run"), "cwd": str(tmp_path),
                "effort": "xhigh", "requested_model": "anthropic/claude-opus-5-6",
                "model": None, "close_on_done": 0,
            },
            preflight={"login": "acct-test", "login_dir": str(tmp_path / "acct"), "login_scope": "acct/org"},
        )
    with eng.write("state") as tx:
        assert sessions.record_process(
            tx, session="cc_reader", generation=1,
            pid=2345678, pid_start=42, spool=str(tmp_path / "stdout.bin"),
        )["updated"]
    try:
        yield eng, Room.over(eng), tmp_path
    finally:
        eng.close()


def _set_transcript(eng, path: Path | str | None, sid: str = "cc_reader") -> None:
    with eng.write("state") as tx:
        tx.execute("UPDATE sessions SET transcript_path=? WHERE id=?", (None if path is None else str(path), sid))


def test_ended_turn_reads_first_terminal_assistant_after_native_id_off_snapshot(claude_store, monkeypatch):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "session.jsonl", [
        {"uuid": "u-prior", "type": "user", "timestamp": "2026-12-22T01:00:00Z", "message": {"content": "earlier"}},
        {
            "uuid": "a-prior", "type": "assistant", "timestamp": "2026-12-22T01:00:05Z",
            "message": {"id": "msg-0", "stop_reason": "end_turn", "content": [{"type": "text", "text": "prior end"}]},
        },
        {"uuid": "u-input-1", "type": "user", "timestamp": "2026-12-22T01:01:00Z", "message": {"content": "write report"}},
        {
            "uuid": "a-tool", "type": "assistant", "timestamp": "2026-12-22T01:01:02Z",
            "message": {
                "id": "msg-1", "stop_reason": "tool_use",
                "content": [{"type": "tool_use", "id": "tu-1", "name": "Read", "input": {}}],
            },
        },
        {
            "uuid": "u-tr", "type": "user", "timestamp": "2026-12-22T01:01:03Z",
            "message": {"content": [{"type": "tool_result", "tool_use_id": "tu-1", "content": "ok"}]},
        },
        {
            "uuid": "a-side", "type": "assistant", "isSidechain": True, "agentId": "sub-1",
            "timestamp": "2026-12-22T01:01:04Z",
            "message": {"id": "msg-side", "stop_reason": "end_turn", "content": [{"type": "text", "text": "sidechain"}]},
        },
        {
            "uuid": "a-done", "type": "assistant", "timestamp": "2026-12-22T01:01:10Z",
            "message": {"id": "msg-2", "stop_reason": "end_turn", "content": [{"type": "text", "text": "all done"}]},
        },
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", native_id="u-input-1")

    real_read = claude_records.read_conversation
    seen_paths = []

    def checked_read(path, **kw):
        assert eng._tx is None and eng._read_tx is None
        seen_paths.append(str(path))
        return real_read(path, **kw)

    monkeypatch.setattr(claude_records, "read_conversation", checked_read)
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(f"M-{mid}"))
    assert seen_paths == [str(transcript)]
    assert result["state"] == "turn_ended"
    assert result["source"] == "claude_transcript"
    assert result["outcome"] == "end_turn"
    assert result["replied_at"] == pytest.approx(1797901270.0)
    assert result["error"] is None and result["reason"] is None


@pytest.mark.parametrize("non_terminal", ["tool_use", "pause_turn", None])
@pytest.mark.parametrize("proc_state", ["alive", "gone"])
def test_turn_still_in_tool_calls_or_pause_uses_shared_live_branch(
    claude_store, monkeypatch, non_terminal, proc_state,
):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "open.jsonl", [
        {"uuid": "u-input-1", "type": "user", "timestamp": "2026-12-22T01:01:00Z", "message": {"content": "working"}},
        {
            "uuid": "a-work", "type": "assistant", "timestamp": "2026-12-22T01:01:05Z",
            "message": {"id": "msg-1", "stop_reason": non_terminal, "content": [{"type": "text", "text": "calling tool"}]},
        },
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", native_id="u-input-1")

    calls = []

    def read_process(*witness):
        assert eng._tx is None and eng._read_tx is None
        calls.append(witness)
        return proc_state

    monkeypatch.setattr(room_mod, "read_process", read_process)
    result = _data(room.claude_input_turn(mid))
    assert calls == [(2345678, 42, "claude-boot")]
    assert result["source"] == "claude_live"
    if proc_state == "alive":
        assert result["state"] == "turn_open" and result["reason"] is None
    else:
        assert result["state"] == "not_known"
        assert result["reason"] == "generation 1 process is gone without a recorded drain"


def test_mid_turn_queued_attachment_ends_with_later_assistant(claude_store, monkeypatch):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "midturn.jsonl", [
        {"uuid": "u-first", "type": "user", "timestamp": "2026-12-22T01:00:00Z", "message": {"content": "first"}},
        {
            "uuid": "a-tool", "type": "assistant", "timestamp": "2026-12-22T01:00:02Z",
            "message": {"id": "msg-1", "stop_reason": "tool_use", "content": [{"type": "text", "text": "step"}]},
        },
        {
            "uuid": "att-rec-1", "type": "attachment", "timestamp": "2026-12-22T01:00:03Z",
            "attachment": {
                "type": "queued_command",
                "source_uuid": "u-mid-turn",
                "delivery_id": "del-1",
                "prompt": "follow up mid-turn",
            },
        },
        {
            "uuid": "a-end", "type": "assistant", "timestamp": "2026-12-22T01:00:20Z",
            "message": {"id": "msg-2", "stop_reason": "end_turn", "content": [{"type": "text", "text": "finished both"}]},
        },
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", native_id="u-mid-turn")
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert result["state"] == "turn_ended"
    assert result["source"] == "claude_transcript"
    assert result["outcome"] == "end_turn"
    assert result["replied_at"] == pytest.approx(1797901220.0)


def test_api_error_stop_sequence_is_ended_verbatim(claude_store, monkeypatch):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "apierr.jsonl", [
        {"uuid": "u-err", "type": "user", "timestamp": "2026-12-22T01:02:00Z", "message": {"content": "run"}},
        {
            "uuid": "a-err", "type": "assistant", "timestamp": "2026-12-22T01:02:04Z",
            "isApiErrorMessage": True,
            "message": {"id": "msg-err", "stop_reason": "stop_sequence", "content": [{"type": "text", "text": "Usage limit"}]},
        },
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", native_id="u-err")
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert result["state"] == "turn_ended"
    assert result["source"] == "claude_transcript"
    assert result["outcome"] == "stop_sequence"
    assert result["replied_at"] == pytest.approx(1797901324.0)


@pytest.mark.parametrize("proc_state", ["alive", "gone"])
def test_missing_native_id_falls_through_to_live_branch_with_reason(claude_store, monkeypatch, proc_state):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "other.jsonl", [
        {"uuid": "u-other", "type": "user", "timestamp": "2026-12-22T01:00:00Z", "message": {"content": "other"}},
        {
            "uuid": "a-other", "type": "assistant", "timestamp": "2026-12-22T01:00:05Z",
            "message": {"id": "msg-o", "stop_reason": "end_turn", "content": [{"type": "text", "text": "done"}]},
        },
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", native_id="u-not-flushed-yet")
    monkeypatch.setattr(room_mod, "read_process", lambda *w: proc_state)

    result = _data(room.claude_input_turn(mid))
    assert result["source"] == "claude_live"
    assert "u-not-flushed-yet" in (result["reason"] or "")
    if proc_state == "alive":
        assert result["state"] == "turn_open"
    else:
        assert result["state"] == "not_known"
        assert "process is gone without a recorded drain" in result["reason"]


@pytest.mark.parametrize("path_value", [None, "", "   "])
@pytest.mark.parametrize("proc_state", ["alive", "gone"])
def test_no_recorded_transcript_path_preserves_reason_on_live_branch(claude_store, monkeypatch, path_value, proc_state):
    eng, room, _ = claude_store
    _set_transcript(eng, path_value)
    mid = _passed(eng, "cc_reader", native_id="u-nopath")
    monkeypatch.setattr(room_mod, "read_process", lambda *w: proc_state)

    result = _data(room.claude_input_turn(mid))
    assert result["source"] == "claude_live"
    assert "transcript_path" in (result["reason"] or "")
    if proc_state == "alive":
        assert result["state"] == "turn_open"
    else:
        assert result["state"] == "not_known"
        assert "process is gone without a recorded drain" in result["reason"]


@pytest.mark.parametrize("bad_kind", ["missing_file", "corrupt_jsonl"])
@pytest.mark.parametrize("proc_state", ["alive", "gone"])
def test_unreadable_transcript_with_process_alive_and_gone(claude_store, monkeypatch, bad_kind, proc_state):
    eng, room, tmp_path = claude_store
    if bad_kind == "missing_file":
        bad_path = tmp_path / "does-not-exist.jsonl"
    else:
        bad_path = tmp_path / "corrupt.jsonl"
        bad_path.write_text('{"uuid":"u-1"}\n{broken json\n', encoding="utf-8")
    _set_transcript(eng, bad_path)
    mid = _passed(eng, "cc_reader", native_id="u-bad")
    monkeypatch.setattr(room_mod, "read_process", lambda *w: proc_state)

    result = _data(room.claude_input_turn(mid))
    assert result["source"] == "claude_live"
    assert result["reason"] and str(bad_path) in result["reason"]
    if proc_state == "alive":
        assert result["state"] == "turn_open"
    else:
        assert result["state"] == "not_known"
        assert "process is gone without a recorded drain" in result["reason"]


def test_recorded_drain_precedes_transcript_and_process(claude_store, monkeypatch):
    eng, room, tmp_path = claude_store
    _set_transcript(eng, tmp_path / "missing-after-drain.jsonl")
    mid = _passed(eng, "cc_reader", native_id="u-drained")
    with eng.write(fixture.drain_write_modules()) as tx:
        assert sessions.record_drained(tx, session="cc_reader", generation=1)
    monkeypatch.setattr(claude_records, "read_conversation", _no_transcript)
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert result == {
        "message_id": mid, "session_id": "cc_reader", "native_id": "u-drained",
        "generation": 1, "message_state": "passed",
        "state": "turn_ended", "source": "generation_drained",
        "outcome": "ended_without_reply", "replied_at": None,
        "error": None, "reason": None,
    }


def test_another_generation_without_drain_is_not_known_without_process_read(claude_store, monkeypatch):
    eng, room, tmp_path = claude_store
    transcript = _write_jsonl(tmp_path / "open2.jsonl", [
        {"uuid": "u-gen1", "type": "user", "timestamp": "2026-12-22T01:00:00Z", "message": {"content": "gen 1"}},
    ])
    _set_transcript(eng, transcript)
    mid = _passed(eng, "cc_reader", generation=1, native_id="u-gen1")
    with eng.write("state") as tx:
        tx.execute("UPDATE sessions SET generation=2, pid=NULL, pid_start=NULL WHERE id='cc_reader'")
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "claude_live")
    assert result["reason"] == "generation 1 does not match current session generation 2 without a recorded drain"


@pytest.mark.parametrize("state", ["waiting", "passing", "not known", "returned"])
def test_non_passed_message_states_skip_transcript_and_process(claude_store, monkeypatch, state):
    eng, room, _ = claude_store
    mid = _passed(eng, "cc_reader")
    with eng.write("state") as tx:
        tx.execute("UPDATE messages SET state=? WHERE id=?", (state, mid))
    monkeypatch.setattr(claude_records, "read_conversation", _no_transcript)
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert (result["state"], result["source"]) == ("not_known", "message_state")
    assert result["reason"] == f"message state is {state!r}, not 'passed'"


@pytest.mark.parametrize(
    ("column", "value", "reason"),
    [
        ("passed_to", None, "message has no passed_to session"),
        ("passed_to", "cc_missing", "passed_to session 'cc_missing' has no session row"),
        ("generation", None, "message has no generation"),
        ("native_id", None, "message has no native_id"),
        ("native_id", "", "message has no native_id"),
    ],
)
def test_missing_identity_prechecks_match_neon(claude_store, monkeypatch, column, value, reason):
    eng, room, _ = claude_store
    mid = _passed(eng, "cc_reader")
    with eng.write("state") as tx:
        tx.execute(f"UPDATE messages SET {column}=? WHERE id=?", (value, mid))
    monkeypatch.setattr(claude_records, "read_conversation", _no_transcript)
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    result = _data(room.claude_input_turn(mid))
    assert (result["state"], result["source"], result["reason"]) == ("not_known", "message_state", reason)


@pytest.mark.parametrize("engine", ["opencode", "antigravity"])
def test_wrong_engine_refuses_invalid_argument(claude_store, monkeypatch, engine):
    eng, room, _ = claude_store
    if engine == "opencode":
        target = "ses_sender"
    else:
        with eng.write("state") as tx:
            tx.execute("UPDATE sessions SET engine='antigravity' WHERE id='cc_reader'")
        target = "cc_reader"
    with eng.write("state") as tx:
        msg, _ = messages.insert_message(
            tx, key=f"wrong-claude-engine:{engine}", kind="steer",
            sender="ses_sender", to=target, body="work", delivery="steer",
        )
        tx.execute("UPDATE messages SET passed_to=? WHERE id=?", (target, msg["id"]))
    monkeypatch.setattr(claude_records, "read_conversation", _no_transcript)
    monkeypatch.setattr(room_mod, "read_process", _no_process)

    answer = room.claude_input_turn(msg["id"])
    assert not answer["ok"] and answer["code"] == "invalid_argument"
    assert answer["message"] == f"message M-{msg['id']} targets engine {engine!r}, not 'claude'"


def test_missing_message_returns_not_found(claude_store):
    _, room, _ = claude_store
    answer = room.claude_input_turn(999999)
    assert not answer["ok"] and answer["code"] == "not_found"
