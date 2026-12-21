"""Antigravity (Neon) telemetry rebuilt on Room + agy_records transcript_full.jsonl.

Proves:
- Room Inventory lists a program's Antigravity sessions (members and parent-linked helpers), reads program_kind and
  resolves a unique session-id prefix.
- load_steps decodes a private transcript_full.jsonl through agy_records: native tool calls are normalized to compact
  telemetry calls, test runners and red shell exits are recognized, and GENERIC output facts land on the calls.
- phase_run / phase_report / agy_phase_step report the Antigravity method note, agy_model_unsplit, and honest
  incomplete/missing-usage flags without guessing clocks; a missing transcript is explicitly unavailable.
- oc_optimizer.build_digest still counts the Neon leg as a primary implementer session.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

import oc_optimizer as O
import oc_telemetry as T
from engine.purge.schema import ensure as ensure_purge
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store

HOST = "6c50ccaa-ed05-4d9c-a81c-c4bb22493693"
SID = "agy-" + HOST
NATIVE = "7ab29230-d1b4-43d0-b016-2fd0cc434618"
HELPER_HOST = "5e27f3bb-fd96-41c6-9f30-a5b7db27927f"
HELPER = "agy-" + HELPER_HOST
T0 = 1_796_469_285.0          # seconds; the transcript rows carry ISO creation timestamps
SOCKET_HEAD = ("[name: not editable] [ap:SOCKAA] ⚖️ DISPATCHED · RESULT · Build the core · Leg 4 · quick-neon-xhigh "
               "#prog-result\n\nsession_role: IMPLEMENTER")
LAUNCH = f"You are a QUICK WORKER (session {SID}) in program [ap:PROGAA]. Your socket is [ap:SOCKAA]: its note is your prompt."


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _transcript_rows():
    planner_calls = [
        {"id": "c1", "name": "mcp_workflowy_node",
         "args": {"verb": "read", "params": {"node_handle": "[ap:SOCKAA]"}}},
        {"id": "c2", "name": "run_command",
         "args": {"CommandLine": "cd /repo && bash scripts/run_tests.sh scripts/test_core.py", "Cwd": "/repo"}},
    ]
    return [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\n" + LAUNCH + "\n</USER_REQUEST>", "created_at": _iso(T0)},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "input_tokens": 100, "cache_read_tokens": 900, "output_tokens": 10, "created_at": _iso(T0 + 0.5),
         "tool_calls": planner_calls},
        {"step_index": 2, "type": "GENERIC", "source": "MODEL", "status": "DONE", "content": SOCKET_HEAD,
         "created_at": _iso(T0 + 1.0), "tool_calls": [planner_calls[0]]},
        {"step_index": 3, "type": "GENERIC", "source": "MODEL", "status": "DONE",
         "content": "Duration: 2m0s\nCommand exited with code 1.\n\nCommand output:\n1 failed",
         "created_at": _iso(T0 + 2.0), "tool_calls": [planner_calls[1]]},
    ]


def _write_transcript(tmp_path: Path, rows=None) -> Path:
    path = tmp_path / "transcript_full.jsonl"
    path.write_text("".join(json.dumps(row) + "\n" for row in (rows or _transcript_rows())), encoding="utf-8")
    return path


def _room(transcript: Path) -> Store:
    store = Store.memory()
    ensure_state(store)
    # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state (one PK read on purges),
    # so the real purge schema belongs beside the state schema in this private store.
    ensure_purge(store)
    with store.write("state") as tx:
        tx.execute("INSERT INTO programs (id, kind) VALUES ('[ap:PROGAA]', 'quick')")
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at, stopped_at, "
            "label, model, program, socket, row, transcript_path, engine_session_id) "
            "VALUES (?, 'antigravity', 'implementer', 0, 0, 0, ?, ?, '⚡ quick worker', 'gemini-4-neon', "
            "'[ap:PROGAA]', '[ap:SOCKAA]', 'IMPL.primary', ?, ?)",
            (SID, T0, T0 + 211, str(transcript), NATIVE),
        )
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at, label, "
            "program, socket, parent) VALUES (?, 'antigravity', 'helper', 0, 0, 0, ?, 'helper', '[ap:PROGAA]', "
            "'[ap:SOCKAA]', ?)",
            (HELPER, T0 + 1, SID),
        )
    return store


@pytest.fixture
def neon(tmp_path):
    transcript = _write_transcript(tmp_path)
    store = _room(transcript)
    inv = T.Inventory(room=Room.over(store))
    try:
        yield inv, transcript
    finally:
        inv.close()
        store.close()


def test_room_inventory_reads_antigravity_sessions_through_room(neon):
    inv, transcript = neon
    s = inv.get(SID, live=False)
    assert (s["engine"], s["backend"], s["role"], s["row"], s["program"], s["socket"]) == (
        "antigravity", "antigravity", "implementer", "IMPL.primary", "[ap:PROGAA]", "[ap:SOCKAA]")
    assert s["title"] == "⚡ quick worker" and s["parent"] is None
    assert s["created"] == int(T0 * 1000) and s["updated"] == int((T0 + 211) * 1000)
    assert s["program_kind"] == "quick" and s["transcript_path"] == str(transcript)
    assert s["engine_session_id"] == NATIVE and s["live"] is False
    assert [x["sid"] for x in inv.program("[ap:PROGAA]")] == [SID, HELPER]
    assert [x["sid"] for x in inv.by_socket({"[ap:SOCKAA]"})] == [SID, HELPER]
    assert {r["sid"]: r["parent"] for r in T.phase_program_targets(inv, "[ap:PROGAA]")} == {SID: None, HELPER: SID}
    assert inv.get("agy-" + "0" * 8 + "-0000-0000-0000-000000000000") is None
    assert inv.resolve("agy-6c50ccaa")["sid"] == SID


def test_transcript_becomes_steps_with_the_calls_the_rules_read(neon):
    inv, _transcript = neon
    steps, how = T.load_steps(inv, inv.get(SID, live=False))
    assert how == "read"
    assert [st["k"] for st in steps] == ["user", "assistant"]
    user, assistant = steps
    assert user["text"].startswith("You are a QUICK WORKER")
    assert assistant["occ"] == 1000
    first, run = assistant["calls"]
    assert first["tool"] == "wf.node" and first["verb"] == "read"
    assert first["head"].startswith("[name:") and first["srole"] == "IMPLEMENTER"
    assert (run["tool"], run["test_work"], run["shell_exit"]) == ("bash", "pure", 1)
    assert assistant["clock"]["backend"] == "antigravity"
    assert assistant["clock"]["created"] == int(T0 * 1000)
    assert assistant["clock"]["completed"] is None
    assert assistant["clock"]["checkpoints"] == 0
    assert assistant["clock"]["parts"][0] == {"type": "tool", "ran": int(T0 * 1000), "completed": None}
    assert assistant["clock"]["parts"][1]["test_work"] == "pure"


def test_phase_run_measures_a_neon_session_and_report_names_method_and_flags(neon):
    inv, _transcript = neon
    s = inv.get(SID, live=False)
    res = T.phase_run(inv, [s], calls=True)
    r = res["sessions"][0]
    assert (r["backend"], r["role"], r["row"], r["socket"]) == ("antigravity", "IMPLEMENTER", "IMPL.primary", "[ap:SOCKAA]")
    assert r["method"] == T.AGY_PHASE_NOTE
    assert r["steps"] == 1 and r["completed"] == 0 and r["wall_ms"] == 0
    assert r["counts"]["agy_model_unsplit"] == 1 and r["counts"]["incomplete"] == 1
    detail = r["step_details"][0]
    assert detail["flags"] == ["agy_model_unsplit", "incomplete"]
    assert detail["ms"]["wait"] is None and detail["ms"]["thinking"] is None and detail["ms"]["writing"] is None
    assert [len(c) for c in r["step_calls"]] == [2]
    report = "\n".join(T.phase_report(res))
    assert T.AGY_PHASE_NOTE in report
    assert "agy_model_unsplit (1 steps)" in report


def test_agy_phase_step_reports_unsplit_model_time_and_incomplete_step(neon):
    inv, _transcript = neon
    steps, _how = T.load_steps(inv, inv.get(SID, live=False))
    assistant = steps[1]
    rec = T.phase_step(assistant)
    assert rec["backend"] == "antigravity" and rec["wall_ms"] is None
    assert rec["flags"] == ["agy_model_unsplit", "incomplete"]
    assert rec["start"] == int(T0 * 1000) and rec["end"] is None
    assert all(value is None for value in rec["ms"].values())


def test_a_neon_session_with_no_transcript_is_unavailable_never_empty(neon):
    inv, _transcript = neon
    res = T.phase_run(inv, [inv.get(HELPER, live=False)])
    assert res["sessions"] == []
    assert res["unsupported"] == [
        {"sid": HELPER, "reason": f"copy unavailable: {HELPER} has no transcript_path"}]
    assert res["problems"] == []


def test_missing_usage_keeps_occ_unknown_and_flags_usage_unavailable(tmp_path):
    rows = [
        {"step_index": 0, "type": "USER_INPUT", "source": "USER_EXPLICIT", "status": "DONE",
         "content": "<USER_REQUEST>\n" + LAUNCH + "\n</USER_REQUEST>", "created_at": _iso(T0)},
        {"step_index": 1, "type": "PLANNER_RESPONSE", "source": "MODEL", "status": "DONE", "content": "",
         "output_tokens": 10, "created_at": _iso(T0 + 0.5)},
    ]
    transcript = _write_transcript(tmp_path, rows)
    store = _room(transcript)
    inv = T.Inventory(room=Room.over(store))
    try:
        steps, _how = T.load_steps(inv, inv.get(SID, live=False))
        assistant = steps[1]
        assert assistant.get("occ") is None
        assert assistant["clock"]["flags"] == ["agy_usage_unavailable"]
        res = T.phase_run(inv, [inv.get(SID, live=False)])
        r = res["sessions"][0]
        assert r["counts"]["agy_model_unsplit"] == 1 and r["counts"]["agy_usage_unavailable"] == 1
        assert r["step_details"][0]["flags"] == ["agy_model_unsplit", "agy_usage_unavailable", "incomplete"]
        report = "\n".join(T.phase_report(res))
        assert "agy_usage_unavailable (1 steps)" in report
    finally:
        inv.close()
        store.close()


def test_the_digest_counts_the_neon_leg_as_a_primary(neon):
    inv, _transcript = neon
    res = T.phase_run(inv, T.phase_program_targets(inv, "[ap:PROGAA]"), calls=True)
    d = O.build_digest(res, "[ap:PROGAA]", None, None, {SID: None}, "")
    row = next(r for r in d["sessions"] if r["sid"] == SID)
    assert (row["primary"], row["primary_by"], row["backend"]) == (True, "row IMPL.primary", "antigravity")
    assert d["critical_path"]["primary_sessions"] == [SID]


@pytest.mark.parametrize("missing_engine_sid", [None, "", "   "])
def test_missing_neon_engine_session_id_raises_copy_unavailable_never_substitutes_sid(tmp_path, missing_engine_sid):
    """WO-2: load_steps refuses absent/blank Neon engine_session_id with CopyUnavailableError, never s['sid']."""
    import agy_records

    transcript = _write_transcript(tmp_path)
    store = Store.memory()
    ensure_state(store)
    ensure_purge(store)  # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.session projects purge_state.
    with store.write("state") as tx:
        tx.execute("INSERT INTO programs (id, kind) VALUES ('[ap:PROGAA]', 'quick')")
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, started_at, stopped_at, "
            "label, model, program, socket, row, transcript_path, engine_session_id) "
            "VALUES (?, 'antigravity', 'implementer', 0, 0, 0, ?, ?, '⚡ quick worker', 'gemini-4-neon', "
            "'[ap:PROGAA]', '[ap:SOCKAA]', 'IMPL.primary', ?, ?)",
            (SID, T0, T0 + 211, str(transcript), missing_engine_sid),
        )
    inv = T.Inventory(room=Room.over(store))
    try:
        row = inv.get(SID, live=False)
        assert row["transcript_path"] == str(transcript)
        with pytest.raises(agy_records.CopyUnavailableError, match="engine_session_id"):
            T.load_steps(inv, row)
        res = T.phase_run(inv, [row])
        assert res["sessions"] == []
        assert res["problems"] == []
        assert len(res["unsupported"]) == 1
        assert res["unsupported"][0]["sid"] == SID
        assert "engine_session_id" in res["unsupported"][0]["reason"]
    finally:
        inv.close()
        store.close()
