"""Unit 2 checkpoint 2b tests for Room's 20 core state reads, live displays, indexes, and deletions."""
from __future__ import annotations

import json
import math
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from engine import room as room_mod
from engine.mark.schema import SCHEMA as MARK_SCHEMA, SCHEMA_NAME as MARK_SCHEMA_NAME
from engine.room import ROOM_ERROR_CODES, Room, _read_opencode_live_state
from engine.state import process as state_process
from engine.state.schema import ensure as ensure_state
from engine.store import StaleBuildError, Store, StoreError, WriteRefused

PROGRAMS_21 = frozenset({
    "id", "kind", "title", "started_at", "started_by", "excluded_families",
    "paused_until", "stance", "stance_note", "stance_until", "stance_at", "stance_by",
    "lifecycle", "sealed_at", "sealed_by", "pause_why", "pause_ref",
    "notes_ap", "skyview", "brief", "project_map", "export_opt_out",
})

SESSIONS_47 = frozenset({
    "id", "engine", "program", "socket", "parent", "role", "model",
    "requested_model", "requested_ladder", "requested_rung",
    "generation", "pid", "pid_start", "boot_id", "spool", "read_offset",
    "seat", "seat_number", "holds_seat", "seat_input",
    "covered_seq", "stop_kind", "stopped_at", "stop_note",
    "context_tokens", "context_window", "context_at",
    "started_at", "started_by_job", "live_state", "last_activity_at", "stop_act_generation", "ended_by_act",
    "explicit_closed",
    "engine_session_id", "program_kind", "transcript_path", "run_dir", "cwd", "effort", "run_scope",
    "drained_generation", "close_on_done", "label", "excluded_families", "prompt_source",
    "row", "context_target", "login", "login_dir", "login_scope", "pool", "pool_read", "app_act",
})

MESSAGES_36 = frozenset({
    "id", "key", "kind", "sender", "to", "body", "record", "reply_to",
    "supersedes", "carry_of", "wake", "delivery", "created_at", "state",
    "passed_to", "native_id", "generation", "claim_pid", "claim_start", "claim_boot",
    "claims", "rang_on", "marked_at", "passed_at", "passed_seq",
    "replied_at", "reply_error", "refused_at", "refused_why",
    "returned_why", "body_dropped_at",
    "door", "original_text", "reply_segments_json", "author_kind",
    "ref",
})


def _stat_line(pid: int, state: str, start_ticks: int, comm: str = "proc") -> str:
    after = [state] + ["0"] * 18 + [str(start_ticks)] + ["0"] * 10
    return f"{pid} ({comm}) " + " ".join(after) + "\n"


def _setup_fake_proc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, boot_id: str = "boot-test") -> tuple[Path, Path]:
    proc = tmp_path / "proc"
    boot_path = proc / "sys" / "kernel" / "random" / "boot_id"
    boot_path.parent.mkdir(parents=True, exist_ok=True)
    boot_path.write_text(boot_id + "\n", encoding="utf-8")
    monkeypatch.setattr(state_process, "PROC", proc)
    monkeypatch.setattr(state_process, "BOOT_ID_PATH", boot_path)
    return proc, boot_path


def _write_proc_stat(proc: Path, pid: int, text: str) -> None:
    p = proc / str(pid) / "stat"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _write_claude_status(sessions_dir: Path, pid: int, payload: dict[str, Any] | str) -> None:
    sessions_dir.mkdir(parents=True, exist_ok=True)
    text = payload if isinstance(payload, str) else json.dumps(payload)
    (sessions_dir / f"{pid}.json").write_text(text, encoding="utf-8")


def _make_state_store() -> Store:
    store = Store.memory()
    ensure_state(store)
    from engine.app import schema as app_schema
    from engine.login import schema as login_schema
    from engine.purge import schema as purge_schema
    from engine.supervision import schema as supervision_schema
    app_schema.ensure(store)
    purge_schema.ensure(store)
    supervision_schema.ensure(store)
    login_schema.ensure(store)
    return store


def test_notes_missing_capture_metadata_reports_unknown_coverage():
    """An older note table is not a successful current-schema note reading."""
    store = Store.memory()
    try:
        with store.write("mark") as tx:
            tx.execute(
                """CREATE TABLE mark_notes (
                    id INTEGER PRIMARY KEY, subject TEXT, subject_kind TEXT, subject_id TEXT,
                    text TEXT, captured_sha256 TEXT, created_at REAL, updated_at REAL,
                    noted_at REAL, state TEXT, version INTEGER
                )"""
            )
            tx.execute(
                """INSERT INTO mark_notes VALUES (
                    1, 'session:test', 'session', 'test', 'A retained note', NULL,
                    1.0, 1.0, NULL, 'live', 1
                )"""
            )
        answer = Room.over(store).notes()
        assert answer["ok"] is False
        assert answer["code"] == "unknown_coverage"
        assert "capture_meta_json" in answer["message"]
    finally:
        store.close()


def _insert_program(store: Store, pid: str, **cols: Any) -> None:
    row: dict[str, Any] = {"id": pid, **cols}
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO programs ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _insert_session(store: Store, sid: str, **cols: Any) -> None:
    row: dict[str, Any] = {
        "id": sid,
        "engine": "claude",
        "role": "worker",
        "holds_seat": 0,
        "covered_seq": 0,
        "close_on_done": 0,
        "live_state": "running",
        "last_activity_at": 100.0,
        **cols,
    }
    names = list(row.keys())
    with store.write("state") as tx:
        tx.execute(
            f"INSERT INTO sessions ({', '.join(names)}) VALUES ({', '.join('?' for _ in names)})",
            tuple(row[k] for k in names),
        )


def _insert_message(store: Store, **cols: Any) -> int:
    row: dict[str, Any] = {
        "key": f"k-{cols.get('id', 'auto')}-{cols.get('to', 'x')}-{cols.get('created_at', 1.0)}",
        "kind": "steer",
        "to": "s-default",
        "body": "hello",
        "wake": "now",
        "delivery": "queue",
        "created_at": 100.0,
        "state": "waiting",
        "claims": 0,
        **cols,
    }
    names = [f'"{k}"' if k == "to" else k for k in row.keys()]
    with store.write("state") as tx:
        cur = tx.execute(
            f"INSERT INTO messages ({', '.join(names)}) VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )
        return int(cur.lastrowid)


# ------------------------------------------------------------------ 1. Program shows & programs()


@pytest.mark.parametrize("engine", ["claude", "antigravity"])
@pytest.mark.parametrize("closed_by", ["everyday", "flag"])
def test_done_closed_gone_lead_shows_done_but_keeps_process_gone(tmp_path, monkeypatch, engine, closed_by):
    """The stored finish corrects the summary, not the independent I-9 process fact."""
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-1")
    _write_proc_stat(proc, 1003, _stat_line(1003, "Z", 33333))
    store = _make_state_store()
    try:
        _insert_program(
            store, "[ap:FIN001]", kind="full", lifecycle="open", stance="done", stance_by="lead-done",
        )
        _insert_session(
            store, "lead-done", engine=engine, role="conductor", program="[ap:FIN001]",
            seat="program:[ap:FIN001]", seat_number=1, holds_seat=1,
            pid=1003, pid_start=33333, boot_id="boot-1", generation=1,
            stop_kind="done", stopped_at=200.0,
            live_state="stopped", stop_act_generation=1,
        )
        room = Room.over(store)
        session = room.session("lead-done")["data"]
        program = room.program("[ap:FIN001]")["data"]
        assert session["shows"] == "done"
        assert session["process"] == "gone"
        assert program["shows"] == "done"
        assert program["lead_state"]["process"] == "gone"
        assert "lead-done" not in {row["id"] for row in room.running_sessions()["items"]}
    finally:
        store.close()


@pytest.mark.parametrize(
    "stop_kind, parked_reason",
    [(None, None), ("done", None), ("done", "idle"), ("failed", "everyday"),
     ("partial", "everyday"), ("halted", "everyday"), ("handoff", "everyday")],
)
def test_gone_lead_without_done_close_stays_gone(tmp_path, monkeypatch, stop_kind, parked_reason):
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-1")
    _write_proc_stat(proc, 1003, _stat_line(1003, "Z", 33333))
    store = _make_state_store()
    try:
        _insert_program(
            store, "[ap:FIN002]", kind="full", lifecycle="open",
            stance=stop_kind if stop_kind in ("done", "halted") else None, stance_by="lead-gone",
        )
        _insert_session(
            store, "lead-gone", engine="claude", role="conductor", program="[ap:FIN002]",
            seat="program:[ap:FIN002]", seat_number=1, holds_seat=1,
            pid=1003, pid_start=33333, boot_id="boot-1", generation=1, stop_kind=stop_kind,
            parked_reason=parked_reason, parked_generation=1 if parked_reason else None,
            parked_at=200.0 if parked_reason else None,
        )
        room = Room.over(store)
        assert room.session("lead-gone")["data"]["shows"] == "gone"
        assert room.program("[ap:FIN002]")["data"]["shows"] == "gone"
    finally:
        store.close()


def test_program_shows_first_match(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-1")
    claude_dir = tmp_path / "claude_sessions"
    monkeypatch.setattr(room_mod, "CLAUDE_SESSIONS_DIR", claude_dir)

    _write_proc_stat(proc, 1001, _stat_line(1001, "S", 11111))
    _write_proc_stat(proc, 1002, _stat_line(1002, "S", 22222))
    _write_proc_stat(proc, 1003, _stat_line(1003, "Z", 33333))
    _write_proc_stat(proc, 1004, _stat_line(1004, "S", 44444))
    _write_claude_status(claude_dir, 1001, {"pid": 1001, "procStart": "11111", "status": "busy"})
    _write_claude_status(claude_dir, 1002, {"pid": 1002, "procStart": "22222", "status": "idle"})
    _write_claude_status(claude_dir, 1004, {"pid": 1004, "procStart": "44444", "status": "waiting"})

    active_calls = []
    recent_calls = []

    def fake_active() -> set[str]:
        active_calls.append(1)
        return {"oc-run"}

    def fake_recent(sid: str, **_kw):
        recent_calls.append(sid)
        return {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None}

    monkeypatch.setattr(room_mod, "_read_opencode_active", fake_active)
    monkeypatch.setattr(room_mod, "_read_opencode_live_state", fake_recent)

    now = 1_700_000_000.0
    store = _make_state_store()
    try:
        # P1: sealed beats paused_until="forever" and running lead.
        _insert_program(
            store, "[ap:PRG001]", kind="full", title="Sealed Prog", started_at=10.0, started_by="mgr",
            excluded_families='["deepseek"]', paused_until="forever", stance="done", stance_note="ok",
            stance_until=999.0, stance_at=50.0, stance_by="lead-sealed", lifecycle="sealed",
            sealed_at=60.0, sealed_by="mgr", pause_why="hold", pause_ref="[ap:REF001]",
            notes_ap="[ap:NOT001]", skyview="[ap:SKY001]", brief="[ap:BRF001]", project_map="[ap:MAP001]",
        )
        _insert_session(
            store, "lead-sealed", engine="claude", role="conductor", program="[ap:PRG001]",
            seat="program:[ap:PRG001]", seat_number=1, holds_seat=1,
            pid=1001, pid_start=11111, boot_id="boot-1", binding_sha256="secret-hash",
        )

        # P2: paused (future ISO naive UTC) beats running lead.
        _insert_program(
            store, "[ap:PRG002]", kind="full", lifecycle="open",
            paused_until="2099-01-01T00:00:00",
        )
        _insert_session(
            store, "lead-paused", engine="claude", role="conductor", program="[ap:PRG002]",
            seat="program:[ap:PRG002]", seat_number=1, holds_seat=1,
            pid=1001, pid_start=11111, boot_id="boot-1",
        )

        # P3: no lead (expired numeric paused_until is NOT paused).
        _insert_program(
            store, "[ap:PRG003]", kind="quick", lifecycle="open",
            paused_until=str(now - 10.0),
        )

        # P4: running Claude lead.
        _insert_program(store, "[ap:PRG004]", kind="full", lifecycle="open")
        _insert_session(
            store, "lead-run", engine="claude", role="conductor", program="[ap:PRG004]",
            seat="program:[ap:PRG004]", seat_number=1, holds_seat=1,
            pid=1001, pid_start=11111, boot_id="boot-1",
        )

        # P5: idle lead with matching stance_by -> stance ("halted").
        _insert_program(
            store, "[ap:PRG005]", kind="full", lifecycle="open",
            stance="halted", stance_by="lead-idle-stance",
        )
        _insert_session(
            store, "lead-idle-stance", engine="claude", role="conductor", program="[ap:PRG005]",
            seat="program:[ap:PRG005]", seat_number=1, holds_seat=1,
            pid=1002, pid_start=22222, boot_id="boot-1",
        )

        # P6: idle lead with STALE stance_by (different session) -> "idle, no stance".
        _insert_program(
            store, "[ap:PRG006]", kind="quick", lifecycle="open",
            stance="done", stance_by="old-lead-gone",
        )
        _insert_session(
            store, "lead-idle-nostance", engine="claude", role="conductor", program="[ap:PRG006]",
            seat="program:[ap:PRG006]", seat_number=2, holds_seat=1,
            pid=1002, pid_start=22222, boot_id="boot-1",
        )

        # P7: Neon lead with prompt open (NOT included in running=True!).
        _insert_program(store, "[ap:PRG007]", kind="full", lifecycle="open")
        _insert_session(
            store, "lead-neon", engine="antigravity", role="conductor", program="[ap:PRG007]",
            seat="program:[ap:PRG007]", seat_number=1, holds_seat=1,
            generation=1, pid=1001, pid_start=11111, boot_id="boot-1",
        )
        _insert_message(
            store, key="neon-open-1", kind="steer", to="lead-neon", state="passed",
            passed_to="lead-neon", generation=1, passed_seq=1, replied_at=None,
        )

        # P8: gone lead -> "gone".
        _insert_program(store, "[ap:PRG008]", kind="full", lifecycle="open")
        _insert_session(
            store, "lead-gone", engine="claude", role="conductor", program="[ap:PRG008]",
            seat="program:[ap:PRG008]", seat_number=1, holds_seat=1,
            pid=1003, pid_start=33333, boot_id="boot-1",
        )

        # P9: waiting (requires action) lead + null lifecycle (lifecycle_not_recorded=True, never listed as open/running).
        _insert_program(store, "[ap:PRG009]", kind=None, lifecycle=None)
        _insert_session(
            store, "lead-wait-act", engine="claude", role="conductor", program="[ap:PRG009]",
            seat="program:[ap:PRG009]", seat_number=1, holds_seat=1,
            pid=1004, pid_start=44444, boot_id="boot-1",
        )

        # P10: OpenCode active lead (running=True) + P11: OpenCode idle lead with waiting ring ("waiting on ...").
        _insert_program(store, "[ap:PRG010]", kind="full", lifecycle="open")
        _insert_session(
            store, "oc-run", engine="opencode", role="conductor", program="[ap:PRG010]",
            seat="program:[ap:PRG010]", seat_number=1, holds_seat=1, engine_session_id=None,
        )
        _insert_program(store, "[ap:PRG011]", kind="quick", lifecycle="open")
        _insert_session(
            store, "oc-ring", engine="opencode", role="conductor", program="[ap:PRG011]",
            seat="program:[ap:PRG011]", seat_number=1, holds_seat=1, engine_session_id=None,
        )
        _insert_message(
            store, key="ring-oc-1", kind="ring", to="program:[ap:PRG011]",
            wake="covered:42", state="waiting",
        )

        room = Room.over(store, clock=lambda: now)

        # Single program projections and §2.3 first-match order.
        p1 = room.program("[ap:prg001]")  # lowercase canonicalized
        assert p1["ok"] is True
        d1 = p1["data"]
        assert PROGRAMS_21 <= set(d1.keys())
        assert d1["id"] == "[ap:PRG001]"
        assert d1["excluded_families"] == ["deepseek"]
        assert d1["shows"] == "sealed"
        assert d1["lead"] == "lead-sealed"
        assert d1["lifecycle_not_recorded"] is False
        assert "binding_sha256" not in d1["lead_state"]
        assert "owes_work" not in d1["lead_state"]

        assert room.program("[ap:PRG002]")["data"]["shows"] == "paused"
        assert room.program("[ap:PRG003]")["data"]["shows"] == "no lead"
        assert room.program("[ap:PRG004]")["data"]["shows"] == "running"
        assert room.program("[ap:PRG005]")["data"]["shows"] == "halted"
        assert room.program("[ap:PRG006]")["data"]["shows"] == "idle, no stance"
        assert room.program("[ap:PRG007]")["data"]["shows"] == "prompt open"
        assert room.program("[ap:PRG008]")["data"]["shows"] == "gone"
        p9 = room.program("[ap:PRG009]")["data"]
        assert p9["shows"] == "waiting (requires action)"
        assert p9["lifecycle_not_recorded"] is True
        assert room.program("[ap:PRG010]")["data"]["shows"] == "running"
        assert room.program("[ap:PRG011]")["data"]["shows"] == "waiting on covered:42"

        # Absent and malformed handles.
        assert room.program("[ap:NOPE99]")["code"] == "not_found"
        assert room.program("not-an-ap")["code"] == "invalid_argument"

        # Room.programs listing, filtering, pagination, and batched OpenCode active call.
        active_calls.clear()
        recent_calls.clear()
        running_res = room.programs(running=True)
        assert running_res["ok"] is True
        assert [p["id"] for p in running_res["items"]] == ["[ap:PRG004]", "[ap:PRG010]"]
        assert len(active_calls) == 1
        assert recent_calls == []

        # Default excludes sealed; lifecycle='open' excludes NULL lifecycle (PRG009).
        default_ids = [p["id"] for p in room.programs()["items"]]
        assert "[ap:PRG001]" not in default_ids
        assert "[ap:PRG009]" in default_ids
        open_ids = [p["id"] for p in room.programs(lifecycle="open")["items"]]
        assert "[ap:PRG009]" not in open_ids and "[ap:PRG001]" not in open_ids
        sealed_ids = [p["id"] for p in room.programs(lifecycle="sealed")["items"]]
        assert sealed_ids == ["[ap:PRG001]"]
        assert "[ap:PRG001]" in [p["id"] for p in room.programs(include_sealed=True)["items"]]
        assert [p["id"] for p in room.programs(kind="quick")["items"]] == [
            "[ap:PRG003]", "[ap:PRG006]", "[ap:PRG011]"
        ]

        # Keyset pagination across post-filtered batches.
        page1 = room.programs(kind="quick", limit=2)
        assert page1["ok"] is True and page1["has_more"] is True
        assert [p["id"] for p in page1["items"]] == ["[ap:PRG003]", "[ap:PRG006]"]
        page2 = room.programs(kind="quick", limit=2, cursor=page1["next_cursor"])
        assert page2["ok"] is True and page2["has_more"] is False
        assert [p["id"] for p in page2["items"]] == ["[ap:PRG011]"]

        # Corrupt excluded_families JSON -> unknown_coverage (never silent fallback).
        _insert_program(store, "[ap:BADJSN]", lifecycle="open", excluded_families="{not-json")
        bad = room.program("[ap:BADJSN]")
        assert bad["ok"] is False and bad["code"] == "unknown_coverage"

        # Invalid arguments.
        assert room.programs(lifecycle="bogus")["code"] == "invalid_argument"
        assert room.programs(kind="bogus")["code"] == "invalid_argument"
        assert room.programs(limit=0)["code"] == "invalid_argument"
        assert room.programs(cursor="bad-cursor")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 2. program_kind typed refusals


def test_program_kind_typed_refusals():
    store = _make_state_store()
    try:
        _insert_program(store, "[ap:KND001]", kind="full", lifecycle="open")
        _insert_program(store, "[ap:KND002]", kind="quick", lifecycle="open")
        _insert_program(store, "[ap:KND003]", kind=None, lifecycle="open")
        room = Room.over(store)

        res_full = room.program_kind("[ap:knd001]")
        assert res_full["ok"] is True and res_full["data"] == {"program": "[ap:KND001]", "kind": "full"}

        res_quick = room.program_kind("[ap:KND002]")
        assert res_quick["ok"] is True and res_quick["data"] == {"program": "[ap:KND002]", "kind": "quick"}

        res_null = room.program_kind("[ap:KND003]")
        assert res_null["ok"] is False
        assert res_null["code"] == "not_recorded"
        assert "oc.sh room program-meta set [ap:KND003] --kind quick|full" in res_null["message"]

        res_absent = room.program_kind("[ap:NOPE01]")
        assert res_absent["ok"] is False
        assert res_absent["code"] == "no_program"
        assert "no program row" in res_absent["message"]

        assert room.program_kind("3f3754e2")["code"] == "invalid_argument"

        # Works inside an open write transaction without opening a nested snapshot.
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:KND004]', 'quick', 'open')")
            in_tx = room.program_kind("[ap:KND004]", tx=tx)
            assert in_tx["ok"] is True and in_tx["data"] == {"program": "[ap:KND004]", "kind": "quick"}
    finally:
        store.close()


# ------------------------------------------------------------------ 3. Room.session full projection (pending 2c)


def test_session_shows_first_match_projects_40_core_fields_incl_requested_and_started_by_job_excludes_binding_sha256(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    """Full Room.session proof; honestly pending 2c's engine.state.sessions.owes_work on isolated 2b."""
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-s")
    claude_dir = tmp_path / "claude_sessions"
    monkeypatch.setattr(room_mod, "CLAUDE_SESSIONS_DIR", claude_dir)
    _write_proc_stat(proc, 2001, _stat_line(2001, "S", 90001))
    _write_claude_status(claude_dir, 2001, {"pid": 2001, "procStart": "90001", "status": "busy"})

    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    monkeypatch.setattr(
        room_mod,
        "_read_opencode_live_state",
        lambda sid, **_kw: {
            "idle_since": 1_700_000_500.0,
            "tokens": {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 30, "write": 10}},
            "live_context": None,
            "last_turn_outcome": None,
        },
    )

    store = _make_state_store()
    try:
        _insert_session(
            store,
            "s-full-claude",
            engine="claude",
            program="[ap:SES001]",
            socket="[ap:SOC001]",
            parent="s-parent",
            role="worker",
            model="claude-opus-4-6",
            requested_model="claude-opus-4-6",
            requested_ladder="frontier",
            requested_rung="rung-1",
            generation=2,
            pid=2001,
            pid_start=90001,
            boot_id="boot-s",
            binding_sha256="deadbeef" * 8,
            spool="/tmp/spool-1",
            read_offset=42,
            seat="program:[ap:SES001]",
            seat_number=3,
            holds_seat=1,
            seat_input=10,
            covered_seq=4,
            stop_kind="partial",
            stopped_at=1234.0,
            context_tokens=50000,
            context_window=200000,
            context_at=1235.0,
            started_at=1000.0,
            started_by_job="job:oc-engine-daily",
            close_requested_at=None,
            close_requested_by=None,
            engine_session_id="native-uuid-1",
            program_kind="program",
            transcript_path="/tmp/tr.jsonl",
            run_dir="/tmp/run-1",
            run_scope="scope-1",
            drained_generation=1,
            close_on_done=1,
            label="lbl-1",
            excluded_families='["deepseek"]',
            prompt_source="dispatch",
        )
        _insert_session(
            store, "s-full-oc", engine="opencode", role="worker",
            requested_model="gpt-6", requested_ladder="main", requested_rung="r2",
            started_by_job="job:oc-mem-claims", engine_session_id=None, binding_sha256="secret-oc",
        )
        _insert_message(
            store, key="m-pass-1", kind="steer", sender="mgr", to="s-full-claude",
            state="passing", passed_to="s-full-claude", marked_at=1240.0, created_at=1239.0,
        )
        _insert_message(
            store, key="m-ring-1", kind="ring", to="s-full-claude",
            wake="covered:99", state="waiting",
        )
        _insert_message(
            store, key="m-ref-1", kind="steer", to="program:[ap:SES001]",
            state="waiting", refused_at=1241.0, refused_why="no_login",
        )

        room = Room.over(store)
        res = room.session("s-full-claude")
        assert res["ok"] is True
        data = res["data"]
        assert SESSIONS_47 <= set(data.keys())
        assert "binding_sha256" not in data
        assert data["requested_model"] == "claude-opus-4-6"
        assert data["requested_ladder"] == "frontier"
        assert data["requested_rung"] == "rung-1"
        assert data["started_by_job"] == "job:oc-engine-daily"
        assert data["excluded_families"] == ["deepseek"]
        assert data["process"] == "alive"
        assert data["turn"] == "running"
        assert data["shows"] == "running"
        assert data["owes_work"] is True
        assert data["passing"]["key"] == "m-pass-1"
        assert data["passing_since"] == 1240.0
        assert len(data["waiting_rings"]) == 1
        assert data["oldest_refused"]["key"] == "m-ref-1"
        assert data["refused"]["why"] == "no_login"
        assert data["last_stop"] == {"stopped_at": 1234.0, "stop_kind": "partial", "covered_seq": 4, "stop_note": None}
        assert data["live_state"] == "running"  # Locked §2.2: no retired projection.

        oc_res = room.session("s-full-oc")
        assert oc_res["ok"] is True
        oc_data = oc_res["data"]
        assert "binding_sha256" not in oc_data
        assert oc_data["process"] == "not known"
        assert oc_data["turn"] == "idle"
        assert oc_data["shows"] == "idle"
        assert oc_data["idle_since"] == 1_700_000_500.0
        assert oc_data["tokens"] == {"input": 100, "output": 20, "reasoning": 5, "cache": {"read": 30, "write": 10}}
        assert oc_data["context_tokens"] is None
    finally:
        store.close()


# ------------------------------------------------------------------ 4. Standalone session projection & shows


def test_session_projection_and_shows_without_owes_work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-p")
    claude_dir = tmp_path / "claude_sessions"
    monkeypatch.setattr(room_mod, "CLAUDE_SESSIONS_DIR", claude_dir)

    _write_proc_stat(proc, 3001, _stat_line(3001, "S", 10101))
    _write_proc_stat(proc, 3002, _stat_line(3002, "S", 20202))
    _write_proc_stat(proc, 3003, _stat_line(3003, "Z", 30303))
    _write_proc_stat(proc, 3004, _stat_line(3004, "S", 40404))
    _write_proc_stat(proc, 3005, _stat_line(3005, "S", 50505))
    _write_proc_stat(proc, 3006, _stat_line(3006, "S", 60606))
    _write_proc_stat(proc, 3007, _stat_line(3007, "S", 70707))

    # Claude procStart stored as decimal string (real host shape); mismatch -> not known; bool rejected.
    _write_claude_status(claude_dir, 3001, {"pid": 3001, "procStart": "10101", "status": "busy"})
    _write_claude_status(claude_dir, 3002, {"pid": 3002, "procStart": "20202", "status": "idle"})
    _write_claude_status(claude_dir, 3004, {"pid": 3004, "procStart": "99999", "status": "busy"})  # mismatch
    _write_claude_status(claude_dir, 3005, {"pid": True, "procStart": "50505", "status": "busy"})  # bool rejected

    active_calls = []
    recent_calls = []
    active_result: list[set[str] | None] = [{"oc-active"}]

    def fake_active() -> set[str] | None:
        active_calls.append(1)
        return active_result[0]

    def fake_recent(sid: str, **_kw):
        recent_calls.append(sid)
        return {"idle_since": None, "tokens": None, "live_context": None, "last_turn_outcome": None}

    monkeypatch.setattr(room_mod, "_read_opencode_active", fake_active)
    monkeypatch.setattr(room_mod, "_read_opencode_live_state", fake_recent)

    store = _make_state_store()
    try:
        # 1. Running Claude session with all 41 cols populated (binding_sha256 must NOT project).
        _insert_session(
            store, "c-busy", engine="claude", program="[ap:SHW001]", socket="[ap:SOC101]",
            parent="root-p", role="worker", model="opus", requested_model="opus",
            requested_ladder="L1", requested_rung="R1", generation=1,
            pid=3001, pid_start=10101, boot_id="boot-p", binding_sha256="topsecret",
            spool="/tmp/sp", read_offset=7, seat="program:[ap:SHW001]", seat_number=1,
            holds_seat=1, seat_input=1, covered_seq=2, stop_kind="waiting", stopped_at=50.0,
            context_tokens=1000, context_window=100000, context_at=51.0, started_at=10.0,
            started_by_job="job:oc-engine-daily", engine_session_id="eng-1",
            program_kind="program", transcript_path="/tmp/t.jsonl", run_dir="/tmp/r",
            run_scope="sc", drained_generation=0, close_on_done=1, label="lbl-busy",
            excluded_families='["qwen"]', prompt_source="cli",
        )
        # 2. Idle Claude session with waiting rings on BOTH session id and held seat (merged by id ASC)
        #    plus refused messages on both (oldest wins).
        _insert_session(
            store, "c-ring", engine="claude", role="conductor", pid=3002, pid_start=20202,
            boot_id="boot-p", seat="role:inbox", seat_number=1, holds_seat=1,
        )
        r_seat = _insert_message(store, key="r-seat", kind="ring", to="role:inbox", wake="covered:10", state="waiting")
        r_self = _insert_message(store, key="r-self", kind="ring", to="c-ring", wake="gone:s-x", state="waiting")
        ref_seat = _insert_message(
            store, key="ref-seat", kind="steer", to="role:inbox", state="waiting",
            refused_at=200.0, refused_why="seat_refused",
        )
        _insert_message(
            store, key="ref-self", kind="steer", to="c-ring", state="waiting",
            refused_at=210.0, refused_why="self_refused",
        )
        _insert_message(
            store, key="pass-c-ring", kind="steer", to="c-ring", state="passing",
            passed_to="c-ring", created_at=150.0, marked_at=None,
        )

        # 3. Gone Claude session (beats waiting ring).
        _insert_session(store, "c-gone", engine="claude", role="worker", pid=3003, pid_start=30303, boot_id="boot-p")
        _insert_message(store, key="r-gone", kind="ring", to="c-gone", wake="covered:1", state="waiting")

        # 4. Live not-known Claude sessions (procStart mismatch & bool pid) -> beat waiting ring per §3.3.
        _insert_session(store, "c-nk-start", engine="claude", role="worker", pid=3004, pid_start=40404, boot_id="boot-p")
        _insert_message(store, key="r-nk", kind="ring", to="c-nk-start", wake="covered:2", state="waiting")
        _insert_session(store, "c-nk-bool", engine="claude", role="worker", pid=3005, pid_start=50505, boot_id="boot-p")

        # 5. OpenCode active & idle sessions (engine_session_id NULL; keyed by row["id"]).
        _insert_session(store, "oc-active", engine="opencode", role="worker", engine_session_id=None)
        _insert_session(store, "oc-idle", engine="opencode", role="worker", engine_session_id=None)

        # 6. Neon sessions: prompt open, no prompt open, and not known (marked passing).
        _insert_session(
            store, "n-open", engine="antigravity", role="worker", generation=1,
            pid=3006, pid_start=60606, boot_id="boot-p",
        )
        _insert_message(
            store, key="n-open-m", kind="steer", to="n-open", state="passed",
            passed_to="n-open", generation=1, passed_seq=1, replied_at=None,
        )
        _insert_session(
            store, "n-no-prompt", engine="antigravity", role="worker", generation=1,
            pid=3006, pid_start=60606, boot_id="boot-p",
        )
        _insert_message(
            store, key="n-replied-m", kind="steer", to="n-no-prompt", state="passed",
            passed_to="n-no-prompt", generation=1, passed_seq=1, replied_at=500.0,
        )
        _insert_session(
            store, "n-nk", engine="antigravity", role="worker", generation=1,
            pid=3007, pid_start=70707, boot_id="boot-p",
        )
        _insert_message(
            store, key="n-passing-marked", kind="steer", to="n-nk", state="passing",
            passed_to="n-nk", generation=1, marked_at=600.0,
        )

        room = Room.over(store)

        # Label lookup projects 40 cols without binding_sha256.
        lbl = room.session_by_label("lbl-busy")
        assert lbl["ok"] is True
        assert set(lbl["data"].keys()) == SESSIONS_47
        assert "binding_sha256" not in lbl["data"]
        assert lbl["data"]["requested_model"] == "opus"
        assert lbl["data"]["started_by_job"] == "job:oc-engine-daily"
        assert lbl["data"]["excluded_families"] == ["qwen"]

        # Open sessions batched live read (at most 1 _read_opencode_active, 0 _read_opencode_recent_messages).
        res = room.running_sessions()
        assert res["ok"] is True
        assert len(active_calls) == 1
        assert recent_calls == []
        by_id = {item["id"]: item for item in res["items"]}

        for item in by_id.values():
            assert SESSIONS_47 <= set(item.keys())
            assert "binding_sha256" not in item

        assert by_id["c-busy"]["shows"] == "running"
        assert by_id["c-ring"]["shows"] == "waiting on covered:10"
        assert [r["id"] for r in by_id["c-ring"]["waiting_rings"]] == [r_seat, r_self]
        assert by_id["c-ring"]["oldest_refused"]["id"] == ref_seat
        assert by_id["c-ring"]["refused"] == {"why": "seat_refused", "at": 200.0, "message_id": ref_seat}
        assert by_id["c-ring"]["passing_since"] == 150.0
        assert by_id["c-gone"]["shows"] == "gone"
        assert by_id["c-nk-start"]["turn"] == "not known"
        assert by_id["c-nk-start"]["shows"] == "not known"
        assert by_id["c-nk-bool"]["turn"] == "not known"
        assert by_id["oc-active"]["turn"] == "running" and by_id["oc-active"]["shows"] == "running"
        assert by_id["oc-idle"]["turn"] == "idle" and by_id["oc-idle"]["shows"] == "idle"
        assert by_id["n-open"]["turn"] == "prompt open" and by_id["n-open"]["shows"] == "prompt open"
        assert by_id["n-no-prompt"]["turn"] == "no prompt open" and by_id["n-no-prompt"]["shows"] == "no prompt open"
        assert by_id["n-nk"]["turn"] == "not known" and by_id["n-nk"]["shows"] == "not known"

        # When OpenCode active endpoint is unreachable (None) -> "not known".
        active_result[0] = None
        oc_down = {item["id"]: item for item in room.running_sessions(engine="opencode")["items"]}
        assert oc_down["oc-active"]["turn"] == "not known"
        assert oc_down["oc-idle"]["shows"] == "not known"

        # Direct verification of OpenCode live state helper (ms -> seconds + strict TokenUsage.Info).
        import oc_client

        monkeypatch.setattr(
            oc_client,
            "oc_recent_messages",
            lambda _sid, *, n=10, type=None: (
                [
                    {"type": "user", "time": {"completed": 9_999_999_999_999}},
                    {
                        "type": "assistant",
                        "time": {"completed": 1_700_000_100_000},
                        "tokens": {"input": 10, "output": 2, "reasoning": 0, "cache": {"read": 1, "write": 0}},
                    },
                    {
                        "role": "assistant",
                        "time": {"completed": 1_700_000_200_000},
                        "tokens": {"input": 50, "output": 12, "reasoning": 3, "cache": {"read": 4, "write": 5}},
                    },
                ]
                if type == "assistant"
                else []
            ),
        )
        oc_state = _read_opencode_live_state("ses_direct_check")
        assert oc_state["idle_since"] == 1_700_000_200.0
        assert oc_state["tokens"] == {"input": 50, "output": 12, "reasoning": 3, "cache": {"read": 4, "write": 5}}
    finally:
        store.close()


# ------------------------------------------------------------------ 5. Message 31-col projection


def test_message_projects_31_core_fields_incl_delivery_and_body_dropped_at():
    store = _make_state_store()
    try:
        mid1 = _insert_message(
            store, key="msg-steer-1", kind="ask", sender="s-1", to="s-2",
            body="", record="[ap:REC001]", reply_to=None, supersedes=None, carry_of=None,
            wake="now", delivery="steer", created_at=100.5, state="passed",
            passed_to="s-2", native_id="nat-1", generation=1, claim_pid=42,
            claim_start=999, claim_boot="b1", claims=1, rang_on=None,
            marked_at=101.0, passed_at=102.0, passed_seq=7, replied_at=103.0,
            reply_error=None, refused_at=None, refused_why=None,
            returned_why=None, body_dropped_at=None,
        )
        mid2 = _insert_message(
            store, key="msg-dropped-2", kind="steer", sender="s-1", to="s-2",
            body=None, wake="now", delivery="queue", created_at=200.0,
            state="returned", returned_why="dropped", body_dropped_at=250.5,
        )
        room = Room.over(store)

        m1 = room.message(mid1)
        assert m1["ok"] is True
        assert set(m1["data"].keys()) == MESSAGES_36
        assert m1["data"]["delivery"] == "steer"
        assert m1["data"]["body"] == ""
        assert m1["data"]["body_dropped_at"] is None

        # Accepts "M-<n>" and numeric strings, and message_by_key matches identically.
        assert room.message(f"M-{mid1}")["data"] == m1["data"]
        assert room.message(str(mid1))["data"] == m1["data"]
        assert room.message_by_key("msg-steer-1")["data"] == m1["data"]

        m2 = room.message(mid2)["data"]
        assert set(m2.keys()) == MESSAGES_36
        assert m2["delivery"] == "queue"
        assert m2["body"] is None
        assert m2["body_dropped_at"] == 250.5

        assert room.message(999999)["code"] == "not_found"
        assert room.message_by_key("no-such-key")["code"] == "not_found"
        for bad_id in (0, -5, True, "M-abc", ""):
            assert room.message(bad_id)["code"] == "invalid_argument"
        assert room.message_by_key("   ")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 6. Process from read_process (I-9)


def test_process_from_read_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-cur")
    _write_proc_stat(proc, 4001, _stat_line(4001, "S", 12345))
    _write_proc_stat(proc, 4002, _stat_line(4002, "Z", 22345))
    _write_proc_stat(proc, 4003, "4003 (corrupt) S 1 2\n")

    store = _make_state_store()
    try:
        _insert_session(store, "c-alive", engine="claude", pid=4001, pid_start=12345, boot_id="boot-cur")
        _insert_session(store, "c-zombie", engine="claude", pid=4002, pid_start=22345, boot_id="boot-cur")
        _insert_session(store, "c-absent", engine="claude", pid=4999, pid_start=99999, boot_id="boot-cur")
        _insert_session(store, "c-wrong-start", engine="claude", pid=4001, pid_start=55555, boot_id="boot-cur")
        _insert_session(store, "c-old-boot", engine="claude", pid=4001, pid_start=12345, boot_id="boot-old")
        _insert_session(store, "c-nopid", engine="claude", pid=None, pid_start=None, boot_id="boot-cur")
        _insert_session(store, "c-badstat", engine="claude", pid=4003, pid_start=32345, boot_id="boot-cur")
        _insert_session(store, "n-alive", engine="antigravity", pid=4001, pid_start=12345, boot_id="boot-cur")
        # OpenCode with a matching live pid MUST still report "not known" without calling read_process.
        _insert_session(store, "oc-livepid", engine="opencode", pid=4001, pid_start=12345, boot_id="boot-cur")

        room = Room.over(store)
        items = {item["id"]: item for item in room.running_sessions(live=False)["items"]}
        assert items["c-alive"]["process"] == "alive"
        assert items["c-zombie"]["process"] == "gone"
        assert items["c-absent"]["process"] == "gone"
        assert items["c-wrong-start"]["process"] == "gone"
        assert items["c-old-boot"]["process"] == "gone"
        assert items["c-nopid"]["process"] == "not known"
        assert items["c-badstat"]["process"] == "not known"
        assert items["n-alive"]["process"] == "alive"
        assert items["oc-livepid"]["process"] == "not known"

        # Prove OpenCode never touches read_process at all.
        def forbid_read_process(*args, **kwargs):
            raise AssertionError("OpenCode must never invoke read_process")

        monkeypatch.setattr(room_mod, "read_process", forbid_read_process)
        oc_only = room.running_sessions(engine="opencode", live=False)
        assert oc_only["ok"] is True
        assert oc_only["items"][0]["process"] == "not known"
    finally:
        store.close()


# ------------------------------------------------------------------ 7. tx= makes zero native/HTTP calls


def test_tx_read_makes_no_native_or_http_call(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-tx")
    _write_proc_stat(proc, 5001, _stat_line(5001, "S", 1111))
    _write_proc_stat(proc, 5002, _stat_line(5002, "Z", 2222))

    def fail_native(*args, **kwargs):
        raise AssertionError("tx= or live=False read must never make native/HTTP/Claude-file calls")

    monkeypatch.setattr(room_mod, "_read_opencode_active", fail_native)
    monkeypatch.setattr(room_mod, "_read_opencode_live_state", fail_native)
    monkeypatch.setattr(room_mod, "_read_claude_turn", fail_native)

    store = _make_state_store()
    try:
        _insert_program(store, "[ap:TXP001]", kind="full", lifecycle="open")
        _insert_session(
            store, "s-tx-alive", engine="claude", role="conductor", program="[ap:TXP001]",
            seat="program:[ap:TXP001]", seat_number=1, holds_seat=1,
            pid=5001, pid_start=1111, boot_id="boot-tx", label="tx-lbl",
            started_at=10.0, engine_session_id="eng-tx",
        )
        _insert_session(
            store, "s-tx-gone", engine="claude", role="worker", pid=5002, pid_start=2222,
            boot_id="boot-tx", started_at=11.0,
        )
        _insert_session(
            store, "s-tx-oc", engine="opencode", role="worker", started_at=12.0,
        )
        mid = _insert_message(
            store, key="tx-ring-1", kind="ring", to="s-tx-oc", wake="covered:7", state="waiting",
        )
        with store.write("state") as tx:
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-tx', 99.0)")

        room = Room.over(store)

        # Inside an active write transaction: reads uncommitted rows with zero native/HTTP/Claude calls.
        with store.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:TXP002]', 'quick', 'open')")
            assert room.program("[ap:TXP002]", tx=tx)["ok"] is True
            assert room.program_kind("[ap:TXP002]", tx=tx)["data"]["kind"] == "quick"
            p1 = room.program("[ap:TXP001]", tx=tx)["data"]
            assert p1["lead_state"]["turn"] is None
            assert p1["lead_state"]["idle_since"] is None
            assert p1["lead_state"]["tokens"] is None
            assert p1["lead_state"]["shows"] is None
            assert p1["shows"] is None

            assert room.programs(tx=tx)["ok"] is True
            assert room.seat("program:[ap:TXP001]", tx=tx)["data"]["holder"] == "s-tx-alive"
            assert room.seat_holders(tx=tx)["ok"] is True

            os_res = {item["id"]: item for item in room.running_sessions(tx=tx)["items"]}
            assert os_res["s-tx-alive"]["turn"] is None and os_res["s-tx-alive"]["shows"] is None
            assert os_res["s-tx-gone"]["turn"] is None and os_res["s-tx-gone"]["shows"] == "gone"
            assert os_res["s-tx-oc"]["turn"] is None and os_res["s-tx-oc"]["shows"] == "waiting on covered:7"

            assert room.session_by_prefix("s-tx-a", tx=tx)["data"]["id"] == "s-tx-alive"
            assert room.session_by_label("tx-lbl", tx=tx)["data"]["id"] == "s-tx-alive"
            assert len(room.sessions_born(0.0, 100.0, tx=tx)["items"]) == 3
            assert len(room.sessions_by_engine_session_id("eng-tx", tx=tx)["items"]) == 1
            assert room.session_chain(["missing", "s-tx-alive"], tx=tx)["data"]["found"] is True
            assert room.cutover(tx=tx)["data"]["boot_id"] == "boot-tx"
            assert room.message(mid, tx=tx)["ok"] is True
            assert room.message_by_key("tx-ring-1", tx=tx)["ok"] is True
            assert room.messages(state="waiting", tx=tx)["ok"] is True
            assert room.droppable_bodies(limit=5, tx=tx)["ok"] is True
            assert len(room.rings(waiter="s-tx-oc", tx=tx)["items"]) == 1

        # Also with live=False outside a transaction: zero native calls.
        non_live = {item["id"]: item for item in room.running_sessions(live=False)["items"]}
        assert non_live["s-tx-alive"]["turn"] is None and non_live["s-tx-alive"]["shows"] is None
        assert non_live["s-tx-gone"]["shows"] == "gone"
        assert non_live["s-tx-oc"]["shows"] == "waiting on covered:7"
    finally:
        store.close()


# ------------------------------------------------------------------ 8. seat and seat_holders


def test_seat_and_seat_holders():
    store = _make_state_store()
    try:
        # Historical unheld row + active held rows.
        _insert_session(
            store, "old-prim", engine="claude", role="manager", seat="role:primary",
            seat_number=1, holds_seat=0,
        )
        _insert_session(
            store, "cur-prim", engine="claude", role="manager", seat="role:primary",
            seat_number=2, holds_seat=1, seat_input=55,
        )
        _insert_session(
            store, "p-lead-b", engine="opencode", role="conductor", program="[ap:BBB002]",
            seat="program:[ap:BBB002]", seat_number=1, holds_seat=1,
        )
        _insert_session(
            store, "p-lead-a", engine="antigravity", role="conductor", program="[ap:AAA001]",
            seat="program:[ap:AAA001]", seat_number=4, holds_seat=1, close_requested_at=500.0,
        )
        _insert_session(
            store, "old-inbox", engine="claude", role="inbox", seat="role:inbox",
            seat_number=1, holds_seat=0,
        )
        room = Room.over(store)

        held = room.seat("role:primary")
        assert held["ok"] is True
        assert held["data"] == {
            "seat": "role:primary",
            "status": "held",
            "holder": "cur-prim",
            "seat_number": 2,
            "engine": "claude",
            "program": None,
            "live_state": "running",
            "ended_by_act": False,
            "purge_state": None,
            "seat_input": 55,
        }

        unheld = room.seat("role:inbox")
        assert unheld["ok"] is True
        assert unheld["data"] == {"seat": "role:inbox", "status": "no_holder", "holder": None}
        assert room.seat("   ")["code"] == "invalid_argument"

        all_holders = room.seat_holders()
        assert all_holders["ok"] is True
        assert [item["seat"] for item in all_holders["items"]] == [
            "program:[ap:AAA001]", "program:[ap:BBB002]", "role:primary",
        ]
        assert all_holders["items"][0]["live_state"] == "running"

        prog_holders = room.seat_holders(prefix="program:")
        assert [item["holder"] for item in prog_holders["items"]] == ["p-lead-a", "p-lead-b"]

        assert room.seat_holders(prefix="")["code"] == "invalid_argument"
        assert room.seat_holders(prefix="\U0010ffff")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 9. open_sessions all core filters


def test_open_sessions_all_core_filters(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: set())
    store = _make_state_store()
    try:
        _insert_session(
            store, "s1", engine="claude", role="worker", parent="p1",
            socket="[ap:SOC001]", program="[ap:PRG001]", prompt_source="dispatch",
            binding_sha256="secret-1",
        )
        _insert_session(
            store, "s2", engine="opencode", role="helper", parent="p1",
            socket="[ap:SOC002]", program="[ap:PRG001]", prompt_source="helper",
            binding_sha256="secret-2",
        )
        _insert_session(
            store, "s3", engine="antigravity", role="worker", parent="p2",
            socket="[ap:SOC001]", program="[ap:PRG002]", prompt_source="dispatch",
        )
        # Closed session must NEVER appear under any filter.
        _insert_session(
            store, "s4-closed", engine="claude", role="worker", parent="p1",
            socket="[ap:SOC001]", program="[ap:PRG001]", prompt_source="dispatch",
            live_state="stopped", stop_act_generation=1,
        )
        room = Room.over(store)

        assert [i["id"] for i in room.running_sessions(live=False)["items"]] == ["s1", "s2", "s3"]
        assert [i["id"] for i in room.running_sessions(engine="claude", live=False)["items"]] == ["s1"]
        assert [i["id"] for i in room.running_sessions(role="worker", live=False)["items"]] == ["s1", "s3"]
        assert [i["id"] for i in room.running_sessions(engine="antigravity", role="worker", live=False)["items"]] == ["s3"]
        assert [i["id"] for i in room.running_sessions(parent="p1", live=False)["items"]] == ["s1", "s2"]
        assert [i["id"] for i in room.running_sessions(parent="p1", role="helper", live=False)["items"]] == ["s2"]
        assert [i["id"] for i in room.running_sessions(socket="[ap:soc001]", live=False)["items"]] == ["s1", "s3"]
        assert [i["id"] for i in room.running_sessions(program="[ap:PRG001]", live=False)["items"]] == ["s1", "s2"]
        assert [i["id"] for i in room.running_sessions(prompt_source="dispatch", live=False)["items"]] == ["s1", "s3"]
        assert all("binding_sha256" not in i for i in room.running_sessions(live=False)["items"])

        assert room.running_sessions(engine="other")["code"] == "invalid_argument"
        assert room.running_sessions(socket="bad")["code"] == "invalid_argument"
        assert room.running_sessions(program="bad")["code"] == "invalid_argument"
        assert room.running_sessions(role=" ")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 10. session_by_prefix


def test_session_by_prefix_unique_and_ambiguous():
    store = _make_state_store()
    try:
        # Neutral non-engine-prefixed ids prove engine is never inferred from id syntax.
        _insert_session(store, "uniq-alpha-1", engine="antigravity", role="worker", binding_sha256="hide-me")
        for idx in range(25):
            _insert_session(store, f"many-{idx:02d}", engine="claude", role="worker")
        _insert_session(store, "pair-a", engine="opencode", role="worker")
        _insert_session(store, "pair-b", engine="claude", role="worker")

        room = Room.over(store)

        assert room.session_by_prefix("nope")["code"] == "not_found"

        one = room.session_by_prefix("uniq-")
        assert one["ok"] is True
        assert set(one["data"].keys()) == SESSIONS_47
        assert "binding_sha256" not in one["data"]
        assert one["data"]["id"] == "uniq-alpha-1"
        assert one["data"]["engine"] == "antigravity"

        two = room.session_by_prefix("pair-")
        assert two["ok"] is False and two["code"] == "ambiguous_prefix"
        assert two["data"] == {"matches": ["pair-a", "pair-b"], "truncated": False}

        many = room.session_by_prefix("many-")
        assert many["ok"] is False and many["code"] == "ambiguous_prefix"
        assert len(many["data"]["matches"]) == 20
        assert many["data"]["matches"] == [f"many-{idx:02d}" for idx in range(20)]
        assert many["data"]["truncated"] is True

        for bad in ("", "   ", None, 123, "abc\U0010ffff"):
            assert room.session_by_prefix(bad)["code"] == "invalid_argument"  # type: ignore[arg-type]
    finally:
        store.close()


# ------------------------------------------------------------------ 11. label, sessions_born, engine_session_id


def test_session_by_label_and_sessions_born_and_by_engine_session_id():
    store = _make_state_store()
    try:
        _insert_session(
            store, "s-l1", engine="claude", role="worker", label="my-label",
            started_at=100.0, engine_session_id="eng-shared", binding_sha256="secret-a",
        )
        _insert_session(
            store, "s-l2", engine="claude", role="worker", label="closed-label",
            live_state="stopped", last_activity_at=150.0, started_at=100.0, engine_session_id="eng-shared",
        )
        _insert_session(store, "s-l3", engine="opencode", role="worker", started_at=100.0)
        _insert_session(store, "s-l4", engine="antigravity", role="worker", started_at=200.0)
        _insert_session(store, "s-l5", engine="claude", role="worker", started_at=300.0)

        room = Room.over(store)

        # session_by_label: running row first, with stopped-label discovery when no running row matches.
        lbl = room.session_by_label("my-label")
        assert lbl["ok"] is True and lbl["data"]["id"] == "s-l1"
        assert set(lbl["data"].keys()) == SESSIONS_47 and "binding_sha256" not in lbl["data"]
        assert room.session_by_label("closed-label")["data"]["id"] == "s-l2"  # Locked §5.2: stopped label wakes.
        assert room.session_by_label("   ")["code"] == "invalid_argument"

        # sessions_born: inclusive [since, until] and composite (started_at, id) keyset paging.
        p1 = room.sessions_born(100.0, 200.0, limit=2)
        assert p1["ok"] is True and p1["has_more"] is True
        assert [i["id"] for i in p1["items"]] == ["s-l1", "s-l2"]
        p2 = room.sessions_born(100.0, 200.0, limit=2, cursor=p1["next_cursor"])
        assert p2["ok"] is True and p2["has_more"] is False
        assert [i["id"] for i in p2["items"]] == ["s-l3", "s-l4"]

        exact_point = room.sessions_born(200.0, 200.0)
        assert [i["id"] for i in exact_point["items"]] == ["s-l4"]

        for args in (
            (None, 200.0),
            (100.0, None),
            (True, 200.0),
            (100.0, False),
            (math.nan, 200.0),
            (100.0, math.inf),
            (300.0, 100.0),
        ):
            assert room.sessions_born(*args)["code"] == "invalid_argument"  # type: ignore[arg-type]

        # sessions_by_engine_session_id
        es = room.sessions_by_engine_session_id("eng-shared")
        assert es["ok"] is True
        assert [i["id"] for i in es["items"]] == ["s-l1", "s-l2"]
        assert all("binding_sha256" not in i for i in es["items"])
        assert room.sessions_by_engine_session_id("absent")["items"] == []
        assert room.sessions_by_engine_session_id(" ")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 12. cutover


def test_cutover_one_row_and_absent_not_found():
    store = _make_state_store()
    try:
        room = Room.over(store)
        absent = room.cutover()
        assert absent["ok"] is False and absent["code"] == "not_found"

        with store.write("state") as tx:
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-cut', 1700001234.5)")

        present = room.cutover()
        assert present["ok"] is True
        assert present["data"] == {"boot_id": "boot-cut", "recorded_at": 1700001234.5}
        assert "id" not in present["data"]
    finally:
        store.close()


# ------------------------------------------------------------------ 13. messages 5 bounded paths


def test_messages_bounded_paths_id_order_and_unbounded_refused():
    store = _make_state_store()
    try:
        # Seed higher id with LOWER created_at to prove ordering is strictly by id, never created_at.
        m1 = _insert_message(
            store, key="m1", kind="steer", sender="a", to="s-to",
            created_at=500.0, state="passed", passed_to="s-to", generation=1, passed_seq=1,
        )
        m2 = _insert_message(
            store, key="m2", kind="ask", sender="b", to="s-to",
            created_at=100.0, state="passed", passed_to="s-to", generation=1, passed_seq=2,
        )
        m3 = _insert_message(
            store, key="m3", kind="steer", sender="a", to="s-to",
            created_at=300.0, state="waiting",
        )
        m4 = _insert_message(
            store, key="m4", kind="notice", sender="a", to="s-to",
            created_at=400.0, state="passing", passed_to="s-to", generation=2,
        )
        m5 = _insert_message(
            store, key="m5", kind="carry", sender="a", to="s-to",
            carry_of=m1, created_at=600.0, state="not known",
        )
        m6 = _insert_message(
            store, key="m6", kind="carry", sender="a", to="s-to",
            carry_of=m1, created_at=650.0, state="returned", returned_why="dropped",
        )
        m7 = _insert_message(
            store, key="m7", kind="steer", sender="b", to="s-other",
            supersedes=m3, created_at=700.0, state="waiting",
        )

        room = Room.over(store)

        # Path 1 (to=): passed requires positive limit; ordered strictly by id ASC (m1 before m2).
        assert room.messages(to="s-to", state="passed")["code"] == "invalid_argument"
        p1 = room.messages(to="s-to", state="passed", limit=1)
        assert p1["ok"] is True and p1["has_more"] is True
        assert [i["id"] for i in p1["items"]] == [m1]
        p2 = room.messages(to="s-to", state="passed", limit=1, cursor=p1["next_cursor"])
        assert p2["ok"] is True and p2["has_more"] is False
        assert [i["id"] for i in p2["items"]] == [m2]

        # Path 1: to= with state=None, newest=True scans 5 closed states and picks max id (m6).
        newest_to = room.messages(to="s-to", newest=True)
        assert newest_to["ok"] is True and [i["id"] for i in newest_to["items"]] == [m6]
        assert room.messages(to="s-to", newest=False)["code"] == "invalid_argument"

        # Path 2 (passed_to=): passing uses unique partial index; passed supports generation + after_seq.
        assert room.messages(passed_to="s-to")["code"] == "invalid_argument"
        assert room.messages(passed_to="s-to", state="passed")["code"] == "invalid_argument"
        assert [i["id"] for i in room.messages(passed_to="s-to", state="passing")["items"]] == [m4]
        gen_seq = room.messages(passed_to="s-to", state="passed", generation=1, after_seq=1, limit=5)
        assert [i["id"] for i in gen_seq["items"]] == [m2]
        addressed = room.messages(to="s-to", passed_to="s-to", state="passed", limit=5)
        assert addressed["ok"] is True
        assert [i["id"] for i in addressed["items"]] == [m1, m2]
        assert room.messages(to="s-other", passed_to="s-to", state="passed", limit=5)["items"] == []

        # Path 3 (carry_of=): ASC carry rows; newest=True returns largest carry, or root fallback when none.
        assert [i["id"] for i in room.messages(carry_of=f"M-{m1}")["items"]] == [m5, m6]
        assert [i["id"] for i in room.messages(carry_of=m1, newest=True)["items"]] == [m6]
        assert [i["id"] for i in room.messages(carry_of=m2, newest=True)["items"]] == [m2]

        # Path 4 (supersedes=): accepts M-<n>.
        assert [i["id"] for i in room.messages(supersedes=f"M-{m3}")["items"]] == [m7]

        # Path 5 (active state alone): waiting, passing, not known succeed; passed/returned refuse.
        assert [i["id"] for i in room.messages(state="waiting")["items"]] == [m3, m7]
        assert [i["id"] for i in room.messages(state="passing")["items"]] == [m4]
        assert [i["id"] for i in room.messages(state="not known")["items"]] == [m5]
        assert room.messages(state="passed", limit=5)["code"] == "invalid_argument"
        assert room.messages(state="returned", limit=5)["code"] == "invalid_argument"

        # Unbounded & conflicting selector refusals.
        assert room.messages()["code"] == "invalid_argument"
        assert room.messages(to="s-to", carry_of=m1, state="waiting")["code"] == "invalid_argument"
        assert room.messages(carry_of=m1, supersedes=m3)["code"] == "invalid_argument"
        assert room.messages(state="waiting", after_id=1, cursor="abc")["code"] == "invalid_argument"
        assert room.messages(state="bogus")["code"] == "invalid_argument"
        assert room.messages(state="waiting", kind="bogus")["code"] == "invalid_argument"
    finally:
        store.close()


# ------------------------------------------------------------------ 14. droppable_bodies partial index


def test_droppable_bodies_partial_index():
    store = _make_state_store()
    try:
        _insert_message(store, key="db-wait", state="waiting", body="keep-wait")
        _insert_message(store, key="db-pass-null", state="passed", body=None, body_dropped_at=10.0)
        m_p1 = _insert_message(store, key="db-pass-1", state="passed", body="drop-me-1")
        m_r1 = _insert_message(store, key="db-ret-1", state="returned", returned_why="dropped", body="drop-me-2")
        _insert_message(store, key="db-ret-null", state="returned", returned_why="sealed", body=None, body_dropped_at=20.0)
        m_p2 = _insert_message(store, key="db-pass-2", state="passed", body="drop-me-3")
        _insert_message(store, key="db-nk", state="not known", body="keep-nk")

        room = Room.over(store)
        assert room.droppable_bodies(limit=0)["code"] == "invalid_argument"
        assert room.droppable_bodies(limit=2, after_id=-1)["code"] == "invalid_argument"
        assert room.droppable_bodies(limit=2, after_id=True)["code"] == "invalid_argument"  # type: ignore[arg-type]

        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            b1 = room.droppable_bodies(limit=2, after_id=0)
        finally:
            store.db.set_trace_callback(None)

        assert b1["ok"] is True and b1["has_more"] is True
        assert [i["id"] for i in b1["items"]] == [m_p1, m_r1]

        b2 = room.droppable_bodies(limit=2, after_id=m_r1)
        assert b2["ok"] is True and b2["has_more"] is False
        assert [i["id"] for i in b2["items"]] == [m_p2]

        msg_sqls = [s for s in traced if "messages" in s and s.lstrip().upper().startswith("SELECT")]
        assert msg_sqls
        plans = [r[3] for sql in msg_sqls for r in store.read("EXPLAIN QUERY PLAN " + sql)]
        assert any("USING INDEX idx_messages_drop_body" in p for p in plans), plans
        assert not any("SCAN messages" in p or "TEMP B-TREE" in p for p in plans), plans
    finally:
        store.close()


# ------------------------------------------------------------------ 15. rings


def test_rings_waiter_and_waiting_on():
    store = _make_state_store()
    try:
        m_to = _insert_message(store, key="m-to-s1", kind="steer", to="s-target", state="waiting")
        m_passed = _insert_message(
            store, key="m-pass-s1", kind="steer", to="role:primary",
            passed_to="s-target", state="passed", passed_seq=1,
        )
        m_other = _insert_message(store, key="m-other", kind="steer", to="s-other", state="waiting")

        r_gone = _insert_message(store, key="rg-1", kind="ring", to="w1", wake="gone:s-target", state="waiting")
        r_cov_to = _insert_message(store, key="rg-2", kind="ring", to="w1", wake=f"covered:{m_to}", state="waiting")
        r_cov_passed = _insert_message(
            store, key="rg-3", kind="ring", to="w2", wake=f"covered:M-{m_passed}", state="passing", passed_to="w2",
        )
        r_other = _insert_message(store, key="rg-4", kind="ring", to="w1", wake=f"covered:{m_other}", state="waiting")
        # Historical passed ring must NEVER be returned.
        _insert_message(store, key="rg-hist", kind="ring", to="w1", wake="gone:s-target", state="passed")
        # Non-ring waiting message to w1 must NEVER be returned.
        _insert_message(store, key="not-ring", kind="steer", to="w1", wake="now", state="waiting")

        room = Room.over(store)
        assert room.rings()["code"] == "invalid_argument"
        assert [i["id"] for i in room.rings(waiter="w1")["items"]] == [r_gone, r_cov_to, r_other]
        assert [i["id"] for i in room.rings(waiting_on="s-target")["items"]] == [r_gone, r_cov_to, r_cov_passed]
        assert [i["id"] for i in room.rings(waiter="w1", waiting_on="s-target")["items"]] == [r_gone, r_cov_to]
    finally:
        store.close()


# ------------------------------------------------------------------ 16. session_owes_work (pending 2c)


def test_session_owes_work_includes_null_sender_excludes_warm_prompts():
    """Honestly pending 2c's engine.state.sessions.owes_work on isolated 2b."""
    store = _make_state_store()
    try:
        _insert_session(store, "s-owes", engine="claude", role="worker", covered_seq=5)
        room = Room.over(store)

        # Absent session refuses not_found before calling owes_work.
        assert room.session_owes_work("s-absent")["code"] == "not_found"

        # Covered non-warm (seq <= 5) + uncovered warm prompt (sender='job:oc-base-warm') -> False.
        _insert_message(
            store, key="cov-5", kind="steer", sender="mgr", to="s-owes",
            state="passed", passed_to="s-owes", passed_seq=5,
        )
        _insert_message(
            store, key="warm-6", kind="steer", sender="job:oc-base-warm", to="s-owes",
            state="passed", passed_to="s-owes", passed_seq=6,
        )
        r0 = room.session_owes_work("s-owes")
        assert r0["ok"] is True and r0["data"] == {"session": "s-owes", "owes_work": False}

        # Carried row with sender IS NULL and passed_seq > covered_seq counts as owed work!
        _insert_message(
            store, key="carry-null-7", kind="carry", sender=None, to="s-owes",
            state="passed", passed_to="s-owes", passed_seq=7,
        )
        r1 = room.session_owes_work("s-owes")
        assert r1["ok"] is True and r1["data"] == {"session": "s-owes", "owes_work": True}

        # Passing row also counts as owed work even once covered_seq catches up to 7.
        with store.write("state") as tx:
            tx.execute("UPDATE sessions SET covered_seq = 7 WHERE id = 's-owes'")
        assert room.session_owes_work("s-owes")["data"]["owes_work"] is False
        _insert_message(
            store, key="passing-8", kind="steer", sender="mgr", to="s-owes",
            state="passing", passed_to="s-owes",
        )
        assert room.session_owes_work("s-owes")["data"]["owes_work"] is True
    finally:
        store.close()


# ------------------------------------------------------------------ 17. owes_work bounded VM steps (pending 2c; [ap:EIINHH] A2)


def test_session_owes_work_bounded_vm_steps_independent_of_history():
    """Proves [ap:EIINHH] A2: idx_messages_owes_work index plan, zero SCAN, constant VM steps across 10 vs 2,000 rows."""
    def measure(n: int) -> tuple[int, list[str]]:
        store = _make_state_store()
        try:
            _insert_session(store, "s-hist", engine="claude", role="worker", covered_seq=n)
            with store.write("state") as tx:
                for i in range(1, n + 1):
                    tx.execute(
                        'INSERT INTO messages(key, kind, sender, "to", body, wake, delivery, created_at, '
                        "state, passed_to, passed_seq, claims) VALUES (?, 'steer', 'worker-1', 's-hist', "
                        "'b', 'now', 'queue', 1.0, 'passed', 's-hist', ?, 1)",
                        (f"cov-{i}", i),
                    )
                    tx.execute(
                        'INSERT INTO messages(key, kind, sender, "to", body, wake, delivery, created_at, '
                        "state, passed_to, passed_seq, claims) VALUES (?, 'steer', 'job:oc-base-warm', 's-hist', "
                        "'b', 'now', 'queue', 1.0, 'passed', 's-hist', ?, 1)",
                        (f"warm-{i}", n + i),
                    )
            room = Room.over(store)
            # Warmup call (on isolated 2b, raises ModuleNotFoundError honestly here).
            warm = room.session_owes_work("s-hist")
            assert warm["ok"] is True and warm["data"] == {"session": "s-hist", "owes_work": False}

            traced: list[str] = []
            steps = [0]

            def on_step() -> int:
                steps[0] += 1
                return 0

            store.db.set_trace_callback(traced.append)
            store.db.set_progress_handler(on_step, 1)
            try:
                res = room.session_owes_work("s-hist")
            finally:
                store.db.set_progress_handler(None, 0)
                store.db.set_trace_callback(None)

            assert res["ok"] is True and res["data"]["owes_work"] is False
            msg_plans = [
                r[3]
                for sql in traced
                if "messages" in sql and sql.lstrip().upper().startswith("SELECT")
                for r in store.read("EXPLAIN QUERY PLAN " + sql)
            ]
            return steps[0], msg_plans
        finally:
            store.close()

    steps_10, plans_10 = measure(10)
    steps_2000, plans_2000 = measure(2000)
    for plans in (plans_10, plans_2000):
        assert any(
            "SEARCH messages USING INDEX idx_messages_owes_work (passed_to=? AND passed_seq>?)" in p
            for p in plans
        ), plans
        assert not any("SCAN messages" in p for p in plans), plans
    assert abs(steps_2000 - steps_10) <= 5, f"steps grew with history: 10->{steps_10}, 2000->{steps_2000}"


# ------------------------------------------------------------------ 18. trim_facts (pending 2c)


def test_trim_facts_three_way_program_scope_and_holds_on_absence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Honestly pending 2c's engine.state.sessions.owes_work on isolated 2b."""
    proc, _ = _setup_fake_proc(tmp_path, monkeypatch, boot_id="boot-trim")
    _write_proc_stat(proc, 6001, _stat_line(6001, "Z", 61111))

    store = _make_state_store()
    try:
        room = Room.over(store)
        assert room.trim_facts("no-such-session")["code"] == "not_found"

        _insert_program(store, "[ap:TRM001]", kind="full", lifecycle="sealed")
        _insert_program(store, "[ap:TRM002]", kind="full", lifecycle=None)

        _insert_session(
            store, "s-prog-sealed", engine="claude", role="worker",
            program="[ap:TRM001]", program_kind="program",
            pid=6001, pid_start=61111, boot_id="boot-trim",
            close_requested_at=100.0, transcript_path="/tmp/t1", run_dir="/tmp/d1",
            run_scope="sc1", drained_generation=1, generation=1,
        )
        _insert_session(
            store, "s-prog-null-lc", engine="claude", role="worker",
            program="[ap:TRM002]", program_kind="program",
        )
        _insert_session(
            store, "s-free", engine="opencode", role="worker",
            program=None, program_kind="freestanding",
        )
        # Bare NULL program_kind MUST read ("not_recorded", None), NEVER ("freestanding", None).
        _insert_session(
            store, "s-null-pk", engine="claude", role="worker",
            program=None, program_kind=None,
        )

        # Absent mark_marks table must propagate unknown_coverage (never empty marks).
        no_marks = room.trim_facts("s-prog-sealed")
        assert no_marks["ok"] is False and no_marks["code"] == "unknown_coverage"
        assert "mark_marks" in no_marks["message"]

        # Once mark_marks is installed, all three program_scope branches resolve accurately.
        store.schema(MARK_SCHEMA_NAME, MARK_SCHEMA)
        with store.write("mark") as tx:
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:s-prog-sealed', 'keep', '', '{}', 10.0)"
            )
            tx.execute(
                "INSERT INTO mark_marks(subject, kind, value, meta_json, set_at) "
                "VALUES ('session:s-prog-sealed', 'star', '', '{}', 11.0)"
            )
        _insert_message(store, key="ring-trm", kind="ring", to="w-wait", wake="gone:s-prog-sealed", state="waiting")

        f_sealed = room.trim_facts("s-prog-sealed")["data"]
        assert f_sealed["program_scope"] == ("program", "[ap:TRM001]")
        assert f_sealed["program_lifecycle"] == "sealed"
        assert f_sealed["process"] == "gone"
        assert f_sealed["has_waiting_ring"] is True
        assert f_sealed["has_active_messages"] is False
        assert f_sealed["owes_work"] is False
        assert {m["kind"] for m in f_sealed["marks"]} == {"keep", "star"}

        f_null_lc = room.trim_facts("s-prog-null-lc")["data"]
        assert f_null_lc["program_scope"] == ("program", "[ap:TRM002]")
        assert f_null_lc["program_lifecycle"] == "not_recorded"

        f_free = room.trim_facts("s-free")["data"]
        assert f_free["program_scope"] == ("freestanding", None)
        assert f_free["program_lifecycle"] is None

        f_null_pk = room.trim_facts("s-null-pk")["data"]
        assert f_null_pk["program_scope"] == ("not_recorded", None)
        assert f_null_pk["program_lifecycle"] == "not_recorded"
    finally:
        store.close()


# ------------------------------------------------------------------ 19. Zero table scans across all core reads


def test_every_core_read_uses_an_index_never_table_scan(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(room_mod, "_read_opencode_active", lambda: {"oc-1"})
    store = _make_state_store()
    try:
        _insert_program(store, "[ap:IDX001]", kind="full", lifecycle="open")
        _insert_program(store, "[ap:IDX002]", kind="quick", lifecycle="sealed")
        _insert_session(
            store, "c-1", engine="claude", role="conductor", program="[ap:IDX001]",
            socket="[ap:SOC901]", parent="p-root", seat="program:[ap:IDX001]",
            seat_number=1, holds_seat=1, label="lbl-idx", started_at=50.0,
            engine_session_id="eng-idx-1", prompt_source="dispatch",
        )
        _insert_session(
            store, "oc-1", engine="opencode", role="worker", program="[ap:IDX001]",
            started_at=60.0,
        )
        _insert_session(
            store, "oc-closed", engine="opencode", role="worker", program="[ap:IDX001]",
            started_at=65.0, close_requested_at=75.0, close_requested_by="c-1",
        )
        _insert_session(
            store, "n-1", engine="antigravity", role="worker", generation=1, started_at=70.0,
        )
        _insert_session(
            store, "mf-open", engine="claude", role="manager_fork", parent="mgr-1", started_at=72.0,
        )
        _insert_session(
            store, "mf-closed", engine="claude", role="manager_fork", parent="mgr-1",
            started_at=73.0, close_requested_at=79.0, close_requested_by="mgr-1",
        )
        _insert_message(
            store, key="idx-win-1", kind="steer", to="role:inbox", wake="at:1797370200", state="waiting",
        )
        with store.write("state") as tx:
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-i', 1.0)")
        from engine.neon_gate import schema as neon_gate_schema

        neon_gate_schema.ensure(store)
        with store.write("neon_gate") as tx:
            tx.execute(
                "INSERT INTO neon_gate(id, state, set_at, set_by, version) "
                "VALUES (1, 'open', '2026-12-15T00:00:00Z', 'c-1', 1)"
            )
        m1 = _insert_message(
            store, key="idx-m1", kind="steer", to="c-1", state="passed",
            passed_to="c-1", generation=1, passed_seq=1, body="b1",
        )
        _insert_message(
            store, key="idx-m2", kind="steer", to="c-1", state="passing",
            passed_to="c-1", generation=1,
        )
        _insert_message(
            store, key="idx-m3", kind="ring", to="c-1", wake="gone:oc-1", state="waiting",
            refused_at=10.0, refused_why="ref",
        )
        _insert_message(store, key="idx-m4", kind="carry", to="c-1", carry_of=m1, state="not known")
        _insert_message(store, key="idx-m5", kind="steer", to="oc-1", supersedes=m1, state="returned", returned_why="dropped")
        from engine.refusals import schema as refusals_schema
        from engine.refusals.store import record_refusal
        refusals_schema.ensure(store)
        record_refusal(store, act="dispatch", code="x11_refused", engine="claude", at=120.0)
        from engine.proxy import schema as proxy_schema
        from engine.proxy.store import ProxyStore
        proxy_schema.ensure(store)
        ProxyStore.record_forwarded(
            store,
            exchange_id="e-idx:1:1",
            session_id="oc-1",
            route="openai",
            requested_model="openai/gpt-5",
            wire_account_id="acct-idx",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=100.0,
        )
        ProxyStore.complete_exchange(
            store,
            exchange_id="e-idx:1:1",
            http_status=200,
            stream_outcome="normal_end",
            ended_at=105.0,
        )
        ProxyStore.record_forwarded(
            store,
            exchange_id="e-idx:2:1",
            session_id="oc-1",
            route="openai",
            requested_model="openai/gpt-5",
            wire_account_id="acct-idx",
            wire_account_kind="chatgpt_account_id",
            forwarded_at=110.0,
        )

        room = Room.over(store)
        traced: list[str] = []
        store.db.set_trace_callback(traced.append)
        try:
            # All 17 non-owes_work core methods (every path/filter variant).
            room.program("[ap:IDX001]", live=False)
            room.program_kind("[ap:IDX001]")
            p_res = room.programs(limit=1, live=False)
            room.programs(limit=1, cursor=p_res["next_cursor"], live=False)
            room.seat("program:[ap:IDX001]")
            room.seat_by_number("program:[ap:IDX001]", 1)
            room.seat_latest_number("program:[ap:IDX001]")
            room.seat_holders()
            room.seat_holders(prefix="program:")
            room.app_pairing("pair-idx-1")
            room.app_pairing_by_credential("cred-idx-1")
            room.app_pairings()
            room.refusals(since_id=0, limit=10)
            room.refusals(since_id=0, since_at=100.0, limit=10)
            room.proxy_exchanges("oc-1")
            px1 = room.proxy_exchanges_by_account("acct-idx", limit=1)
            room.proxy_exchanges_by_account("acct-idx", limit=1, cursor=px1["next_cursor"])
            room.running_sessions(live=False)
            room.running_sessions(engine="claude", live=False)
            room.running_sessions(role="worker", live=False)
            room.running_sessions(engine="claude", role="conductor", live=False)
            room.running_sessions(parent="p-root", live=False)
            room.running_sessions(socket="[ap:SOC901]", live=False)
            room.running_sessions(program="[ap:IDX001]", live=False)
            room.running_sessions(prompt_source="dispatch", live=False)
            room.sessions(program="[ap:IDX001]", live_state="stopped", live=False)
            room.sessions(program="[ap:IDX001]", live_state="running", live=False)
            room.sessions_by_parent("mgr-1", limit=10, live=False)
            room.sessions_by_parent("mgr-1", role="manager_fork", limit=10, live=False)
            room.session_by_prefix("c-")
            room.session_by_label("lbl-idx")
            sb1 = room.sessions_born(0.0, 100.0, limit=1)
            room.sessions_born(0.0, 100.0, limit=1, cursor=sb1["next_cursor"])
            so1 = room.sessions_overlapping(55.0, 80.0, limit=1)
            room.sessions_overlapping(55.0, 80.0, limit=1, cursor=so1["next_cursor"])
            room.sessions_overlapping(55.0, 80.0, engine="opencode", role="worker", program="[ap:IDX001]")
            room.sessions_by_engine_session_id("eng-idx-1")
            room.session_chain(["miss", "c-1"])
            room.cutover()
            room.neon_gate()
            room.message(m1)
            room.message_by_key("idx-m1")
            room.messages(to="c-1", state="waiting")
            room.messages(to="c-1", state="passed", limit=5)
            room.messages(to="c-1", newest=True)
            room.messages(to="role:inbox", wake="at:1797370200", newest=True, limit=10)
            room.messages(to="role:inbox", wake="at:1797370200", state="waiting", newest=False, limit=10)
            room.messages(passed_to="c-1", state="passing")
            room.messages(passed_to="c-1", state="passed", generation=1, after_seq=0, limit=5)
            room.messages(carry_of=m1)
            room.messages(carry_of=m1, newest=True)
            room.messages(supersedes=m1)
            room.messages(state="waiting")
            room.messages(state="passing")
            room.messages(state="not known")
            room.droppable_bodies(limit=5, after_id=0)
            room.rings(waiter="c-1")
            room.rings(waiting_on="oc-1")
            room.rings(waiter="c-1", waiting_on="oc-1")

            # Absent-row calls on the 3 owes_work methods (standalone safe on 2b).
            room.session("absent-s")
            room.session_owes_work("absent-s")
            room.trim_facts("absent-s")

            # Direct sub-queries used by Room.session and Room.trim_facts (leaving owes_work plan to test 17).
            with store.read_snapshot() as snap:
                room._session_passing("c-1", reader=snap)
                room._session_waiting_rings("c-1", "program:[ap:IDX001]", True, reader=snap)
                room._session_oldest_refused("c-1", "program:[ap:IDX001]", True, reader=snap)
                n_row = snap.read("SELECT * FROM sessions WHERE id = ?", ("n-1",))[0]
                room._neon_turn(n_row, "alive", reader=snap)
                snap.read(
                    'SELECT 1 FROM messages WHERE "to" = ? AND state IN (\'waiting\', \'passing\', \'not known\') LIMIT 1',
                    ("c-1",),
                )
        finally:
            store.db.set_trace_callback(None)

        core_selects = [
            s
            for s in traced
            if s.lstrip().upper().startswith("SELECT")
            and any(tbl in s for tbl in ("sessions", "messages", "programs", "cutover", "app_pairings", "refusals_events", "neon_gate"))
            and "engine_schema" not in s
        ]
        assert len(core_selects) >= 35
        for sql in core_selects:
            plans = [r[3] for r in store.read("EXPLAIN QUERY PLAN " + sql)]
            for plan in plans:
                assert "SCAN sessions" not in plan, f"table scan on sessions for: {sql} -> {plans}"
                assert "SCAN messages" not in plan, f"table scan on messages for: {sql} -> {plans}"
                assert "SCAN programs" not in plan, f"table scan on programs for: {sql} -> {plans}"
                assert "SCAN cutover" not in plan, f"table scan on cutover for: {sql} -> {plans}"
                assert "SCAN app_pairings" not in plan, f"table scan on app_pairings for: {sql} -> {plans}"
                assert "SCAN refusals_events" not in plan, f"table scan on refusals_events for: {sql} -> {plans}"
                assert "SCAN neon_gate" not in plan, f"table scan on neon_gate for: {sql} -> {plans}"
                if "idx_messages_to_wake_id" in sql or "idx_sessions_parent_id" in sql:
                    assert "TEMP B-TREE" not in plan, f"temp B-tree on Step 6 index query: {sql} -> {plans}"
    finally:
        store.close()


# ------------------------------------------------------------------ 20. No synthesized answers on absence


def test_no_answer_synthesized_for_an_absent_row():
    store = _make_state_store()
    try:
        room = Room.over(store)
        assert room.program("[ap:ABS001]")["code"] == "not_found"
        assert room.program_kind("[ap:ABS001]")["code"] == "no_program"
        assert room.session("absent")["code"] == "not_found"
        assert room.session_by_prefix("abs")["code"] == "not_found"
        assert room.session_by_label("abs")["code"] == "not_found"
        assert room.session_owes_work("absent")["code"] == "not_found"
        assert room.cutover()["code"] == "not_found"
        assert room.message(1)["code"] == "not_found"
        assert room.message_by_key("absent")["code"] == "not_found"
        assert room.trim_facts("absent")["code"] == "not_found"
        assert room.seat("role:primary")["data"] == {"seat": "role:primary", "status": "no_holder", "holder": None}
        assert room.session_chain(["absent"])["data"] == {"found": False}
    finally:
        store.close()

    # Fresh store WITHOUT STATE_SCHEMA -> every core read refuses unknown_coverage naming absent table.
    bare = Store.memory()
    try:
        bare_room = Room.over(bare)
        for call in (
            lambda: bare_room.program("[ap:ABS001]"),
            lambda: bare_room.program_kind("[ap:ABS001]"),
            lambda: bare_room.programs(),
            lambda: bare_room.session("s1"),
            lambda: bare_room.seat("role:primary"),
            lambda: bare_room.seat_holders(),
            lambda: bare_room.running_sessions(live=False),
            lambda: bare_room.session_by_prefix("s"),
            lambda: bare_room.session_by_label("lbl"),
            lambda: bare_room.sessions_born(0.0, 10.0),
            lambda: bare_room.sessions_by_engine_session_id("e1"),
            lambda: bare_room.session_chain(["s1"]),
            lambda: bare_room.session_owes_work("s1"),
            lambda: bare_room.cutover(),
            lambda: bare_room.message(1),
            lambda: bare_room.message_by_key("k1"),
            lambda: bare_room.messages(state="waiting"),
            lambda: bare_room.droppable_bodies(limit=5),
            lambda: bare_room.rings(waiter="s1"),
            lambda: bare_room.trim_facts("s1"),
        ):
            res = call()
            assert res["ok"] is False
            assert res["code"] == "unknown_coverage"
            assert "no such table:" in res["message"]
    finally:
        bare.close()


# ------------------------------------------------------------------ 21. Deleted Room methods & closed error codes


def test_deleted_room_methods_close_mail_health_turns_and_dropped_alloc_gone():
    deleted_attrs = (
        "close", "_decider", "open_commands",
        "mail_health", "mail_pending", "mail_get", "mail_by_record", "mail_asks", "mail_inherited",
        "turns",
        "allocator_report", "allocator_loop_state", "allocator_actuations",
        "allocator_notices", "allocator_price_runs", "allocator_artifacts", "_allocator_extended",
        "me", "resolve", "holder", "tenures", "tenure",
        "sessions_by_id", "program_reach", "socket",
        "session_evidence", "active_conductor_blocker",
        "holds", "hold", "release_hold", "closes",
        "policy", "program_sensitivity", "leg",
        "bookkeeping_journals", "bookkeeping_rows", "ledger_items",
        "seal", "seals", "seal_preview", "seal_queue", "active_session_references",
        "changes", "keeper", "health", "decisions", "decision", "desk_cards",
        "coverage", "_has_table", "_require_marks_migrated", "_sid",
    )
    for attr in deleted_attrs:
        assert not hasattr(Room, attr), f"retired Room.{attr} must be deleted"

    # Unit 5 B7 Room.sessions is strictly program-bounded (unbounded call must fail).
    store = _make_state_store()
    try:
        with pytest.raises(TypeError):
            Room.over(store).sessions()  # type: ignore[call-arg]
    finally:
        store.close()

    assert ROOM_ERROR_CODES == (
        "invalid_argument",
        "not_found",
        "no_program",
        "not_recorded",
        "ambiguous_prefix",
        "unknown_coverage",
        "not_known",
    )


# ------------------------------------------------------------------ 22. Read-only Room.open + B1 floor distinction


def test_room_open_read_only_never_writes_or_migrates(tmp_path: Path):
    db_path = tmp_path / "room_ro.sqlite3"
    with Store.open(db_path, create=True) as writer:
        ensure_state(writer)
        with writer.write("state") as tx:
            tx.execute("INSERT INTO programs(id, kind, lifecycle) VALUES ('[ap:RO0001]', 'full', 'open')")
            tx.execute(
                "INSERT INTO sessions(id, engine, role, holds_seat, covered_seq, close_on_done) "
                "VALUES ('s-ro-1', 'opencode', 'worker', 0, 0, 0)"
            )
            tx.execute("INSERT INTO cutover(id, boot_id, recorded_at) VALUES (1, 'boot-ro', 12.0)")

    statements: list[str] = []
    # Read concurrently while another Store holds a write transaction; Room.open must remain strictly read-only.
    with Store.open(db_path) as writer:
        with writer.write("state"):
            room = Room.open(db_path)
            try:
                assert room.store.read_only is True
                room.store.db.set_trace_callback(statements.append)
                assert room.program("[ap:RO0001]", live=False)["ok"] is True
                assert room.program_kind("[ap:RO0001]")["data"]["kind"] == "full"
                assert room.programs(live=False)["ok"] is True
                assert room.running_sessions(live=False)["ok"] is True
                assert room.seat_holders()["ok"] is True
                assert room.cutover()["data"]["boot_id"] == "boot-ro"
                assert room.messages(state="waiting")["ok"] is True
                assert room.droppable_bodies(limit=5)["ok"] is True
                with pytest.raises(WriteRefused):
                    with room.store.write("state"):
                        pass
            finally:
                room.store.close()

    forbidden_prefixes = (
        "BEGIN IMMEDIATE", "BEGIN EXCLUSIVE", "CREATE", "ALTER",
        "INSERT", "UPDATE", "DELETE", "DROP", "REPLACE",
    )
    assert not any(s.lstrip().upper().startswith(forbidden_prefixes) for s in statements), statements

    # Store without STATE_SCHEMA stays byte-identical on disk when queried via Room.open().
    old_path = tmp_path / "old_empty.sqlite3"
    with Store.open(old_path, create=True):
        pass
    before_bytes = old_path.read_bytes()
    old_room = Room.open(old_path)
    try:
        assert old_room.program("[ap:RO0001]")["code"] == "unknown_coverage"
        assert old_room.programs()["code"] == "unknown_coverage"
        assert old_room.cutover()["code"] == "unknown_coverage"
    finally:
        old_room.store.close()
    assert old_path.read_bytes() == before_bytes

    # B1 distinction ([ap:2ESIGD]): StaleBuildError -> unknown_coverage; unlisted schema -> propagates StoreError.
    b1_path = tmp_path / "b1_floors.sqlite3"
    with Store.open(b1_path, create=True) as st:
        ensure_state(st)
    b1_room = Room.open(b1_path)
    try:
        raw = sqlite3.connect(b1_path)
        try:
            raw.execute("UPDATE engine_schema SET min_reader_version = 99 WHERE name = 'state'")
            raw.commit()
        finally:
            raw.close()

        stale = b1_room.cutover()
        assert stale["ok"] is False
        assert stale["code"] == "unknown_coverage"
        assert "stale build" in stale["message"]

        raw = sqlite3.connect(b1_path)
        try:
            raw.execute(
                "INSERT INTO engine_schema(name, version, updated_at, min_writer_version, min_reader_version) "
                "VALUES ('unlisted_bogus_schema', 1, 1.0, 0, 0)"
            )
            raw.commit()
        finally:
            raw.close()

        with pytest.raises(StoreError) as exc_info:
            b1_room.cutover()
        assert not isinstance(exc_info.value, StaleBuildError)
    finally:
        b1_room.store.close()
