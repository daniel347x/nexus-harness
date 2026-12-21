"""Offline regressions for retired native Claude phases: both call sites report the exact prose `phases unavailable`.

The native host-stream decoder (claude_phase_steps / claude_phase_step / ClaudePhaseParser) is gone. A Claude session
must never be measured from host events or invented from its transcript: the CLI's phase report marks the session
unsupported with `phases unavailable`, and every pane run segment says the same, carrying its CLI command. Neither
path reads the transcript or any host database: the session comes from Room Inventory and the transcript is a
private claude_records JSONL file.
"""
from __future__ import annotations

import json
from pathlib import Path

import claude_records
import oc_telemetry as T
from engine.purge.schema import ensure as ensure_purge
from engine.room import Room
from engine.state.schema import ensure as ensure_state
from engine.store import Store

NATIVE = "9c1f2a3b-4d5e-6f70-8192-a3b4c5d6e7f8"
SID = "cc-" + NATIVE
T0 = 1_792_700_000.0


def _transcript(path: Path) -> Path:
    records = [
        {"type": "user", "uuid": "u1", "timestamp": "2026-10-19T10:00:00Z",
         "message": {"content": f"You are a QUICK WORKER (session {SID}) in program [ap:ABCDEF]. "
                                 "Your socket is [ap:XYZ123]: its note is your prompt."}},
        {"type": "assistant", "uuid": "a1", "timestamp": "2026-10-19T10:00:05Z",
         "message": {"id": "m1", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "working"}],
                     "usage": {"input_tokens": 10, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0, "output_tokens": 2}}},
        {"type": "assistant", "uuid": "a2", "timestamp": "2026-10-19T10:00:08Z",
         "message": {"id": "m2", "model": "claude-opus-5-5", "content": [{"type": "text", "text": "done"}],
                     "usage": {"input_tokens": 20, "cache_read_input_tokens": 0,
                               "cache_creation_input_tokens": 0, "output_tokens": 1}}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    return path


def _room_inventory(tmp_path: Path) -> tuple[T.Inventory, Store, Path]:
    transcript = _transcript(tmp_path / "claude.jsonl")
    store = Store.memory()
    ensure_state(store)
    # [ap:40QKKD] rev 5 §2.2: Room.session reads purges by PK.
    ensure_purge(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions (id, engine, role, holds_seat, covered_seq, close_on_done, "
            "started_at, label, model, row, transcript_path) "
            "VALUES (?, 'claude', 'implementer', 0, 0, 0, ?, '⚡ quick worker · PROBE', "
            "'claude-opus-5-5', 'IMPL.primary', ?)",
            (SID, T0, str(transcript)),
        )
    return T.Inventory(room=Room.over(store)), store, transcript


def test_phase_run_reports_phases_unavailable_without_reading_a_host_recording(tmp_path, monkeypatch):
    inv, store, _transcript_path = _room_inventory(tmp_path)
    try:
        def forbidden(*_args, **_kwargs):
            raise AssertionError("Claude phase reporting must not read transcripts or host streams")

        monkeypatch.setattr(T, "load_steps", forbidden)
        monkeypatch.setattr(claude_records, "read_conversation", forbidden)
        s = inv.get(SID, live=False)
        assert s is not None and s["engine"] == "claude"
        res = T.phase_run(inv, [s])
        assert res["sessions"] == [] and res["total"]["steps"] == 0
        assert res["unsupported"] == [{"sid": SID, "reason": "phases unavailable"}]
        assert res["problems"] == []
        report = "\n".join(T.phase_report(res, full=True))
        assert "Unavailable:" in report
        assert f"unavailable · {SID} · phases unavailable" in report
    finally:
        inv.close()
        store.close()


def test_claude_pane_reports_every_run_with_the_exact_prose_and_never_reads_the_host(tmp_path, monkeypatch):
    inv, store, _transcript_path = _room_inventory(tmp_path)
    try:
        s = inv.get(SID, live=False)
        steps, how = T.load_steps(inv, s)
        assert how == "read" and [st["k"] for st in steps] == ["user", "assistant", "assistant"]

        def forbidden(*_args, **_kwargs):
            raise AssertionError("Claude pane phases must not read host streams")

        monkeypatch.setattr(claude_records, "read_conversation", forbidden)
        out = T.claude_pane_phases(s, steps)
        assert sorted(out) == [0]
        assert out[0] == {"available": False, "backend": "claude", "line": "phases unavailable",
                          "full": "phases unavailable",
                          "cli": f"oc.sh telemetry --sid {SID} --phases"}
        recs = T.basic_records(s, steps)
        entry = T.pane_entry(s, "IMPLEMENTER", "room", recs, True, steps)
        assert entry["streamPhases"] is True
        assert [seg["stream"]["line"] for seg in entry["segments"]] == ["phases unavailable"]
        assert all(seg["stream"]["available"] is False for seg in entry["segments"])
    finally:
        inv.close()
        store.close()
