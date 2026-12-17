"""Unit tests for kept declared helpers in oc_seat_posture (catalog/Room-only, zero bands, zero .md fallback)."""
from __future__ import annotations

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from engine.alloc.store import Allocator  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_seat_posture as sp  # noqa: E402


def _seed_store(tmp_path: Path) -> tuple[Store, Room, Allocator, dict[str, str]]:
    store = Store.open(tmp_path / "engine.sqlite3", create=True)
    state_schema.ensure(store)
    alloc = Allocator(store)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO sessions "
            "(id, engine, program, role, seat, holds_seat, covered_seq, close_requested_at, close_on_done) "
            "VALUES ('ses_primary', 'opencode', NULL, 'manager', 'role:primary', 1, 0, NULL, 0)"
        )
    return store, Room.over(store), alloc, {"caller": "ses_primary", "env": {}}


def test_catalog_and_native_agent_resolution():
    assert sp.model_of_agent("quick-sol61-xhigh") == "openai/gpt-6.1-sol#xhigh"
    assert sp.seat_model("sol61-xhigh") == "openai/gpt-6.1-sol#xhigh"
    assert sp.model_of_agent("quick-neon-xhigh") == "antigravity/gemini-4-neon#xhigh"
    assert sp.seat_model("neon-xhigh") == "antigravity/gemini-4-neon#xhigh"
    assert sp.seat_model("ghost-seat") is None

    families = sp.call_families()
    assert sp.family_of("antigravity/gemini-4-neon#xhigh", families) == "neon"
    assert sp.family_of("opencode-go/deepseek-v4.1-flash#max", families) == "go"
    assert sp.family_of("mystery/model", families) is None


def test_role_ladder_moved_into_oc_seat_posture():
    import oc_allocator_compile as compile_mod

    assert not hasattr(compile_mod, "role_ladder")
    roles = {
        "implementer": "implementers",
        "recon": "spec_authors",
        "adjudicator": "deciding",
        "wall clock optimizer": "wallclock_optimizers",
    }
    ladders = {"implementers": {}, "spec_authors": {}, "deciding": {}, "wallclock_optimizers": {}}
    assert sp.role_ladder("IMPLEMENTER", roles, ladders) == "implementers"
    assert sp.role_ladder("RECON", roles, ladders) == "spec_authors"
    assert sp.role_ladder("ADJUDICATOR", roles, ladders) == "deciding"
    assert sp.role_ladder("WALL CLOCK OPTIMIZER", roles, ladders) == "wallclock_optimizers"
    assert sp.role_ladder("wall-clock optimizer", roles, ladders) == "wallclock_optimizers"
    assert sp.role_ladder("MYSTERY_ROLE", roles, ladders) is None


def test_read_ladders_and_policy_read_typed_room_and_refuse_on_failure(tmp_path: Path):
    store, room, alloc, actor = _seed_store(tmp_path)
    try:
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:implementers",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "implementers",
                "roles_json": ["implementer"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"ladder_id": "global:*:implementers", "tier": "preferred", "ordinal": 0, "agent": "sol61-xhigh"},
                {"ladder_id": "global:*:implementers", "tier": "acceptable", "ordinal": 0, "agent": "opus55-xhigh"},
            ],
            **actor,
        )
        ladders, source = sp.read_ladders(room=room)
        assert source == "engine.sqlite3"
        assert ladders["implementers"]["preferred"] == ["sol61-xhigh"]
        assert ladders["implementers"]["acceptable"] == ["opus55-xhigh"]

        policy, pol_source = sp.read_ladder_policy(room=room)
        assert pol_source == "engine.sqlite3"
        assert policy["roles"]["implementer"] == "implementers"
        assert "no_chinese" not in policy
        assert set(policy) == {"ladders", "roles"}
    finally:
        store.close()

    # Absent alloc tables refuse loudly (never return None).
    empty = Store.open(tmp_path / "empty.sqlite3", create=True)
    try:
        empty_room = Room.over(empty)
        with pytest.raises(sp.SeatChoiceError) as exc:
            sp.read_ladders(room=empty_room)
        assert exc.value.code == "ladder_unreadable"
    finally:
        empty.close()


def test_closed_families_reads_room_policy_and_refuses_errors(tmp_path: Path, monkeypatch):
    store, room, _alloc, _actor = _seed_store(tmp_path)
    try:
        assert sp.closed_families(None, room=room) == sp.Closure()
        assert sp.closed_families("[ap:PROG01]", room=room) == sp.Closure()

        with store.write("alloc") as tx:
            tx.execute(
                "INSERT INTO alloc_program_policy "
                "(program, state, closed_families, role_seats, line_summary, lines_cap, updated_by, updated_at, version) "
                "VALUES ('[ap:PROG01]', 'active', ?, ?, '2 lines', 2, 'ses_alloc', 100.0, 1)",
                (json.dumps(["go"]), json.dumps({"worker": "sol61-xhigh"})),
            )
        answer = sp.closed_families("[ap:PROG01]", room=room)
        assert answer.families == frozenset({"go"})
        assert answer.where == {"go": ["policy"]}
        assert answer.seats == {"worker": "sol61-xhigh"}
        assert answer.lines_cap == 2
        assert not hasattr(answer, "extra_seats")
        assert not hasattr(answer, "cash_seats")

        monkeypatch.setattr(
            room, "allocator", lambda _p: {"ok": False, "error": {"code": "unknown_coverage", "message": "boom"}}
        )
        with pytest.raises(sp.SeatChoiceError, match="allocator authority unreadable"):
            sp.closed_families("[ap:PROG01]", room=room)
    finally:
        store.close()


def test_helper_rungs_and_step_down_respect_closed_pools_and_forbid_neon():
    ladders = {
        "helpers": {
            "preferred": ["ds41go-flash", "neon-xhigh"],
            "acceptable": ["ds41-flash", "sol61-xhigh"],
        }
    }
    assert sp.helper_rungs(ladders) == ["ds41go-flash", "neon-xhigh", "ds41-flash", "sol61-xhigh"]

    # With cash_route_closed retired (WO-9), openrouter rung is admitted when openrouter is not closed.
    rung = sp.step_down("quick-ds41go-flash", {"go"}, ladders, forbid_neon=True)
    assert rung is not None
    assert rung.agent == "quick-ds41-flash"
    assert rung.family == "openrouter"
    assert any("neon_forbidden_for_background" in p for p in rung.passed)
    assert all("cash_route_closed" not in p for p in rung.passed)

    # Closing the openrouter pool still skips ds41-flash cleanly onto sol61-xhigh.
    rung_closed = sp.step_down("quick-ds41go-flash", {"go", "openrouter"}, ladders, forbid_neon=True)
    assert rung_closed is not None
    assert rung_closed.agent == "quick-sol61-xhigh"
    assert any("neon_forbidden_for_background" in p for p in rung_closed.passed)
    assert any("openrouter closed" in p for p in rung_closed.passed)

    ordinary = sp.step_down("quick-ds41go-flash", {"go"}, ladders, forbid_neon=False)
    assert ordinary is not None
    assert ordinary.agent == "quick-neon-xhigh"


def test_retired_symbols_are_deleted():
    for retired in (
        "disabled",
        "read_bands",
        "pick_standing",
        "next_open",
        "posture_lines",
        "neon_gate_closed",
        "neon_validation_closed",
        "_neon_forbidden_ladder",
    ):
        assert not hasattr(sp, retired), f"retired symbol {retired!r} still present"
