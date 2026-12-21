"""Unit 2 checkpoint 2d tests for `conductor_fence.py` (I-3 + Room.seat, fail-closed, zero swallow)."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

import conductor_fence
from engine.purge import schema as purge_schema
from engine.room import Room
from engine.state import programs as state_programs, schema as state_schema
from engine.store import Store


def _make_store_and_room(tmp_path: Path) -> tuple[Store, Room]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    # Lifecycle [ap:40QKKD] rev 5 §2.2: Room.seat projects purge_state (one PK read on purges),
    # so the real purge schema belongs beside the state schema in this private store.
    purge_schema.ensure(store)
    return store, Room.over(store)


def _seed_conductor(
    store: Store,
    *,
    sid: str,
    program: str,
    holds_seat: int = 1,
    role: str = "conductor",
) -> None:
    # Lifecycle [ap:40QKKD] rev 5 §2.1 14d: no code after step 14 writes or reads the retired close
    # columns, so this row is born without them.
    with store.write("state") as tx:
        tx.execute(
            """
            INSERT INTO sessions (
                id, engine, program, program_kind, socket, parent, role,
                model, seat, holds_seat, generation,
                covered_seq, close_on_done, started_at
            ) VALUES (?, 'claude', ?, 'program', NULL, NULL, ?, 'anthropic/claude-opus-5-5', ?, ?, 1, 0, 0, 1000.0)
            """,
            (sid, program, role, f"program:{program}" if holds_seat else None, holds_seat),
        )


def test_fence_uses_i3_and_room_seat_no_swallow(tmp_path):
    # Verify conductor_fence does not call Room.me or swallow exceptions into None.
    src = inspect.getsource(conductor_fence)
    assert "Room.me" not in src
    assert ".me(" not in src

    store, room = _make_store_and_room(tmp_path)
    try:
        with store.write("state") as tx:
            tx.execute(
                """
                INSERT INTO sessions (
                    id, engine, program, program_kind, role, seat, holds_seat, generation,
                    covered_seq, close_on_done, started_at
                ) VALUES ('ses_birth_mgr', 'opencode', NULL, 'freestanding', 'manager', 'role:primary', 1, NULL, 0, 0, 900.0)
                """
            )
            state_programs.birth(
                tx,
                id="[ap:PRG401]",
                kind="full",
                title="Fence program",
                started_by="ses_birth_mgr",
                excluded_families=[],
                env={},
            )
        _seed_conductor(store, sid="cc-cond-active", program="[ap:PRG401]", holds_seat=1)
        _seed_conductor(store, sid="cc-cond-retired", program="[ap:PRG401]", holds_seat=0)

        # Active holder passes fence via I-3 env
        assert (
            conductor_fence.conductor_hold_refusal(
                environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-active"},
                room=room,
            )
            is None
        )
        # require_conductor_hold returns cleanly
        conductor_fence.require_conductor_hold(
            environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-active"},
            room=room,
        )

        # Retired Conductor is refused loudly and require_conductor_hold exits 5
        refusal = conductor_fence.conductor_hold_refusal(
            environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-retired"},
            room=room,
        )
        assert refusal is not None
        assert "no longer holds" in refusal
        with pytest.raises(SystemExit) as exc_info:
            conductor_fence.require_conductor_hold(
                environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-retired"},
                room=room,
            )
        assert exc_info.value.code == 5

        # Multiple session identities in env refuse loudly (never swallowed to None)
        multi_refusal = conductor_fence.conductor_hold_refusal(
            environ={
                "CC_CONTEXT_EXECUTION_ID": "cc-cond-active",
                "OPENCODE_SESSION_ID": "ses_other",
            },
            room=room,
        )
        assert multi_refusal is not None
        assert "several_identities" in multi_refusal

        # Non-session operator call (no identity env vars) passes cleanly
        assert conductor_fence.conductor_hold_refusal(environ={}, room=room) is None

        # Active holder stopped by our own act is refused. Lifecycle [ap:40QKKD] rev 5 §2.1 14c/§5.3:
        # the retired close flag's replacement is the one cause fact (live_state='stopped' with
        # stop_act_generation = generation, read as ended_by_act); Room.seat projects it (§2.2).
        with store.write("state") as tx:
            tx.execute(
                "UPDATE sessions SET live_state = 'stopped', stop_act_generation = generation WHERE id = 'cc-cond-active'"
            )
        stopped_refusal = conductor_fence.conductor_hold_refusal(
            environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-active"},
            room=room,
        )
        assert stopped_refusal is not None
        assert "stopped by an act or deleted" in stopped_refusal
    finally:
        store.close()


def test_room_error_refuses_by_name():
    class _BrokenRoom:
        def seat(self, _seat: str):
            raise RuntimeError("sqlite busy / unreadable store")

        def session(self, _sid: str, *, live: bool = False):
            raise RuntimeError("sqlite busy / unreadable store")

    class _ErrorAnswerRoom:
        def seat(self, _seat: str):
            return {"ok": False, "error": {"code": "stale_build", "message": "engine schema too new"}}

        def session(self, _sid: str, *, live: bool = False):
            return {"ok": False, "error": {"code": "stale_build", "message": "engine schema too new"}}

    # Unreadable Room exception MUST refuse by name (NEVER return None).
    ref1 = conductor_fence.room_hold_refusal("[ap:PRG402]", "cc-cond-1", room=_BrokenRoom())
    assert ref1 is not None
    assert "RuntimeError" in ref1
    assert "unreadable store" in ref1

    ref2 = conductor_fence.conductor_hold_refusal(
        environ={"CC_CONTEXT_EXECUTION_ID": "cc-cond-1"},
        room=_BrokenRoom(),
    )
    assert ref2 is not None
    assert "RuntimeError" in ref2

    # Structured ok=False Room error MUST refuse by code/name (NEVER return None).
    ref3 = conductor_fence.room_hold_refusal("[ap:PRG402]", "cc-cond-1", room=_ErrorAnswerRoom())
    assert ref3 is not None
    assert "stale_build" in ref3

    # conductor_wait_superseded MUST raise ConductorHoldUnknown on Room error.
    sup = conductor_fence.conductor_wait_superseded("[ap:PRG402]", "cc-cond-1", room=_BrokenRoom())
    with pytest.raises(conductor_fence.ConductorHoldUnknown, match="unreadable store"):
        sup()
