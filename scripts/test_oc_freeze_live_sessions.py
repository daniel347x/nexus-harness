"""Unit 7 checkpoint 7b tests for U7-P1 D-211 oc_freeze.live_sessions over Room."""
from __future__ import annotations

import ast
import hashlib
import os
from pathlib import Path
from typing import Any

import pytest

from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import process as state_process
from engine.state import schema as state_schema
from engine.store import Store, StoreError
import oc_freeze as F


PROG = "[ap:PROG01]"


def _open_temp_store(tmp_path: Path) -> Store:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.seat projects purge_state (one PK read on purges),
    # so the real purge schema belongs beside the state schema in this private store.
    purge_schema.ensure(store)
    return store


def _seed_session(
    store: Store,
    sid: str,
    *,
    engine: str,
    program: str | None = PROG,
    socket: str | None = "[ap:SOCK01]",
    role: str = "conductor",
    seat: str | None = None,
    holds_seat: int = 0,
    pid: int | None = None,
    pid_start: int | None = None,
    boot_id: str | None = None,
    generation: int | None = None,
    binding_secret: str | None = None,
) -> None:
    binding_sha = hashlib.sha256(binding_secret.encode("utf-8")).hexdigest() if binding_secret else None
    # Lifecycle [ap:40QKKD] rev 5 §2.1 14d/§4.3: rows are born live_state='running' with no stop act;
    # the retired close columns have no writer after step 14.
    with store.write("state") as tx:
        tx.execute(
            """INSERT INTO sessions (
                id, engine, program, socket, parent, role,
                model, requested_model, requested_ladder, requested_rung,
                generation, pid, pid_start, boot_id, binding_sha256,
                spool, read_offset, seat, seat_number, holds_seat, seat_input,
                covered_seq, stop_kind, stopped_at,
                context_tokens, context_window, context_at,
                started_at, started_by_job, live_state, stop_act_generation,
                engine_session_id, program_kind, transcript_path, run_dir, run_scope,
                drained_generation, close_on_done, label, excluded_families, prompt_source
            ) VALUES (
                ?, ?, ?, ?, NULL, ?,
                NULL, NULL, NULL, NULL,
                ?, ?, ?, ?, ?,
                NULL, NULL, ?, NULL, ?, NULL,
                0, NULL, NULL,
                NULL, NULL, NULL,
                100.0, NULL, 'running', NULL,
                NULL, 'program', NULL, ?, NULL,
                NULL, 0, NULL, NULL, NULL
            )""",
            (
                sid,
                engine,
                program,
                socket,
                role,
                generation,
                pid,
                pid_start,
                boot_id,
                binding_sha,
                seat,
                holds_seat,
                "/tmp/run" if engine != "opencode" else None,
            ),
        )


def test_not_found_is_not_known(tmp_path):
    store = _open_temp_store(tmp_path)
    try:
        room = Room.over(store)
        res = F.live_sessions(PROG, session_ids=("cc-absent",), room=room)
    finally:
        store.close()

    assert res["program"] == PROG
    assert res["quiet"] is False
    assert res["unknown"] == ["cc-absent"]
    assert len(res["sessions"]) == 1
    row = res["sessions"][0]
    assert row["id"] == "cc-absent"
    assert row["engine"] is None
    assert row["process"] == "not known"
    assert row["live"] is None
    assert "ended" not in row["why"].lower()
    assert "gone" not in row["why"].lower()


def test_unreadable_room_refuses(monkeypatch):
    def broken_open(path=None):
        raise StoreError("engine store unreadable")

    monkeypatch.setattr(Room, "open", classmethod(lambda cls, path=None: broken_open(path)))
    with pytest.raises(F.LiveSessionsError):
        F.live_sessions(PROG)

    class BadSeatRoom:
        def seat(self, seat: str) -> dict[str, Any]:
            return {"ok": False, "code": "unknown_coverage", "message": "stale reader floor"}

        def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
            raise AssertionError("session should not run after seat error")

    with pytest.raises(F.LiveSessionsError, match="unknown_coverage"):
        F.live_sessions(PROG, room=BadSeatRoom())

    class BadSessionRoom:
        def seat(self, seat: str) -> dict[str, Any]:
            return {"ok": True, "data": {"seat": seat, "status": "no_holder", "holder": None}}

        def session(self, sid: str, *, live: bool = False) -> dict[str, Any]:
            return {"ok": False, "code": "unknown_coverage", "message": "corrupt store"}

    with pytest.raises(F.LiveSessionsError, match="unknown_coverage"):
        F.live_sessions(PROG, session_ids=("ses_x",), room=BadSessionRoom())


def test_opencode_process_is_not_known_and_holds(tmp_path):
    store = _open_temp_store(tmp_path)
    try:
        _seed_session(
            store,
            "ses_oc_holder",
            engine="opencode",
            seat=f"program:{PROG}",
            holds_seat=1,
        )
        room = Room.over(store)
        res = F.live_sessions(PROG, room=room)
    finally:
        store.close()

    assert res["program"] == PROG
    assert res["quiet"] is False
    assert res["unknown"] == ["ses_oc_holder"]
    assert len(res["sessions"]) == 1
    row = res["sessions"][0]
    assert row["id"] == "ses_oc_holder"
    assert row["engine"] == "opencode"
    assert row["seat"] == f"program:{PROG}"
    assert row["process"] == "not known"
    assert row["live"] is None


def test_no_id_prefix_engine_guess(tmp_path):
    store = _open_temp_store(tmp_path)
    try:
        room = Room.over(store)
        res = F.live_sessions(
            None,
            session_ids=("cc-1234", "agy-5678", "ses_9999"),
            room=room,
        )
    finally:
        store.close()

    assert res["program"] is None
    assert res["quiet"] is False
    assert res["unknown"] == ["cc-1234", "agy-5678", "ses_9999"]
    for row in res["sessions"]:
        assert row["engine"] is None
        assert row["process"] == "not known"
        assert row["live"] is None

    source_path = Path(F.__file__).resolve()
    source = source_path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(source_path))
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            assert node.name != "backend_of"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "startswith":
            literals = [
                c.value
                for arg in node.args
                for c in ast.walk(arg)
                if isinstance(c, ast.Constant) and isinstance(c.value, str)
            ]
            assert not any(val in ("cc-", "agy-", "ses_", "opencode:ses_") for val in literals)


def test_real_room_alive_gone_and_no_holder(tmp_path):
    witness = state_process.capture_witness(os.getpid())
    assert witness is not None, "expected /proc witness for current test process"

    store = _open_temp_store(tmp_path)
    try:
        _seed_session(
            store,
            "cc-alive",
            engine="claude",
            seat=f"program:{PROG}",
            holds_seat=1,
            pid=witness["pid"],
            pid_start=witness["pid_start"],
            boot_id=witness["boot_id"],
            generation=1,
            binding_secret="tok-alive",
        )
        _seed_session(
            store,
            "agy-gone",
            engine="antigravity",
            program="[ap:PROG02]",
            seat=None,
            holds_seat=0,
            pid=1,
            pid_start=1,
            boot_id="prior-boot-id-definitely-gone",
            generation=1,
            binding_secret="tok-gone",
        )
        room = Room.over(store)

        alive_res = F.live_sessions("prog01", room=room)
        assert alive_res["program"] == PROG
        assert alive_res["quiet"] is False
        assert alive_res["unknown"] == []
        assert len(alive_res["sessions"]) == 1
        assert alive_res["sessions"][0]["id"] == "cc-alive"
        assert alive_res["sessions"][0]["engine"] == "claude"
        assert alive_res["sessions"][0]["process"] == "alive"
        assert alive_res["sessions"][0]["live"] is True

        gone_res = F.live_sessions(None, session_ids=("agy-gone",), room=room)
        assert gone_res["quiet"] is True
        assert gone_res["unknown"] == []
        assert len(gone_res["sessions"]) == 1
        assert gone_res["sessions"][0]["id"] == "agy-gone"
        assert gone_res["sessions"][0]["engine"] == "antigravity"
        assert gone_res["sessions"][0]["process"] == "gone"
        assert gone_res["sessions"][0]["live"] is False

        empty_res = F.live_sessions("[ap:PROG02]", room=room)
        assert empty_res["program"] == "[ap:PROG02]"
        assert empty_res["sessions"] == []
        assert empty_res["quiet"] is True
        assert empty_res["unknown"] == []

        with pytest.raises(ValueError):
            F.live_sessions("not-a-valid-program", room=room)
    finally:
        store.close()
