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


def test_concurrent_neon_allowed_forwarded_across_all_candidate_paths_and_background_wins(tmp_path: Path):
    """R3: concurrent_neon_allowed is enforced separately from neon_allowed across explicit model, unmapped agent, ladder rung, non-ladder agent, and pooled group."""
    import allocator_providers

    catalog = allocator_providers.load_provider_data()
    store, room, alloc, actor = _seed_store(tmp_path)
    try:
        # 1. Explicit model path: background ban wins over concurrent opt-in; foreground opt-in distinct code.
        with pytest.raises(sp.SeatChoiceError) as exc_exp_bg:
            sp.choose_seat(
                "worker", None, None, "antigravity/gemini-4-neon", "xhigh",
                neon_allowed=False, concurrent_neon_allowed=False, room=room, catalog=catalog,
            )
        assert exc_exp_bg.value.code == "neon_forbidden_for_background"

        with pytest.raises(sp.SeatChoiceError) as exc_exp_fg:
            sp.choose_seat(
                "worker", None, None, "antigravity/gemini-4-neon", "xhigh",
                neon_allowed=True, concurrent_neon_allowed=False, room=room, catalog=catalog,
            )
        assert exc_exp_fg.value.code == "concurrent_neon_worker_requires_opt_in"

        ok_exp = sp.choose_seat(
            "worker", None, None, "antigravity/gemini-4-neon", "xhigh",
            neon_allowed=True, concurrent_neon_allowed=True, room=room, catalog=catalog,
        )
        assert ok_exp.model == "antigravity/gemini-4-neon"

        # 2. Unmapped-role explicit Neon agent path
        with pytest.raises(sp.SeatChoiceError) as exc_unmapped:
            sp.choose_seat(
                "unmapped_custom_role", None, "quick-neon-xhigh", None, None,
                neon_allowed=True, concurrent_neon_allowed=False, room=room, catalog=catalog,
            )
        assert exc_unmapped.value.code == "concurrent_neon_worker_requires_opt_in"

        with pytest.raises(sp.SeatChoiceError) as exc_unmapped_bg:
            sp.choose_seat(
                "unmapped_custom_role", None, "quick-neon-xhigh", None, None,
                neon_allowed=False, concurrent_neon_allowed=False, room=room, catalog=catalog,
            )
        assert exc_unmapped_bg.value.code == "neon_forbidden_for_background"

        # 3. Single-candidate ladder rung AND non-ladder explicit agent paths
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:workers",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "workers",
                "roles_json": ["worker"],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-sol61-xhigh"},
            ],
            **actor,
        )
        picked_fg = sp.choose_seat(
            "worker", None, "quick-neon-xhigh", None, None,
            neon_allowed=True, concurrent_neon_allowed=False, room=room, catalog=catalog,
        )
        assert picked_fg.agent == "quick-sol61-xhigh"
        assert any(
            e.get("agent") == "quick-neon-xhigh" and e.get("reason") == "concurrent_neon_worker_requires_opt_in"
            for e in picked_fg.passed_over
        )

        # Non-ladder explicit Neon agent (e.g. 'neon-high' not in ladder rungs) passes over with opt-in reason -> falls through to sol61.
        picked_nonladder = sp.choose_seat(
            "worker", None, "neon-high", None, None,
            neon_allowed=True, concurrent_neon_allowed=False, room=room, catalog=catalog,
        )
        assert picked_nonladder.agent == "quick-sol61-xhigh"
        assert any(
            e.get("agent") == "neon-high" and e.get("reason") == "concurrent_neon_worker_requires_opt_in"
            for e in picked_nonladder.passed_over
        )

        # Default concurrent_neon_allowed=True preserves ordinary Neon admission!
        picked_default = sp.choose_seat(
            "worker", None, "quick-neon-xhigh", None, None,
            neon_allowed=True, room=room, catalog=catalog,
        )
        assert picked_default.agent == "quick-neon-xhigh"

        # 4. Direct _evaluate_pooled_group forwarding check
        passed_over: list[dict] = []
        pool_read_pools: dict[str, dict] = {}
        after_refusal: list[dict] = []
        cands = [
            {"rung_id": "preferred:0", "agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon", "pool": "neon"},
            {"rung_id": "preferred:1", "agent": "quick-neon-xhigh", "model": "antigravity/gemini-4-neon", "pool": "neon"},
        ]
        winner, _pr = sp._evaluate_pooled_group(
            [0, 1],
            cands,
            exclusions=(),
            closed_pools=frozenset(),
            neon_allowed=True,
            concurrent_neon_allowed=False,
            refused_entries=(),
            catalog=catalog,
            passed_over=passed_over,
            pool_read_pools=pool_read_pools,
            after_refusal_records=after_refusal,
        )
        assert winner is None
        assert [e["reason"] for e in passed_over] == [
            "concurrent_neon_worker_requires_opt_in",
            "concurrent_neon_worker_requires_opt_in",
        ]
    finally:
        store.close()


def test_choose_seat_prefer_quick_resolves_bare_rungs_to_quick_twins_and_preserves_cast_default(tmp_path: Path):
    """prefer_quick=True (cmd_quick) resolves bare rungs to registered quick-* twins before bare fallback; default False preserves cast agents."""
    import allocator_providers

    catalog = allocator_providers.load_provider_data()
    store, room, alloc, actor = _seed_store(tmp_path)
    try:
        with store.write("state") as tx:
            tx.execute(
                "INSERT INTO programs (id, kind, title, started_at, started_by, excluded_families, lifecycle) "
                "VALUES ('[ap:PQTEST]', 'quick', 'Prefer quick test', 100.0, 'ses_primary', '[]', 'open')"
            )
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:prose_writers",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "prose_writers",
                "roles_json": [],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "opus55-max"},
                {"tier": "acceptable", "ordinal": 0, "agent": "kimi31-max"},
                {"tier": "acceptable", "ordinal": 1, "agent": "sol61-xhigh"},
                {"tier": "last_resort", "ordinal": 0, "agent": "grok47"},
            ],
            **actor,
        )
        alloc.create_ladder(
            row={
                "ladder_id": "global:*:prefixed_check",
                "scope_kind": "global",
                "scope_key": "*",
                "ladder_name": "prefixed_check",
                "roles_json": [],
                "enabled": 1,
                "pinned": 0,
            },
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-neon-xhigh"},
            ],
            **actor,
        )

        def _set_closed(closed: list[str], version: int) -> None:
            with store.write("alloc") as tx:
                tx.execute(
                    "INSERT INTO alloc_program_policy "
                    "(program, state, closed_families, role_seats, line_summary, lines_cap, updated_by, updated_at, version) "
                    "VALUES ('[ap:PQTEST]', 'active', ?, '{}', '', NULL, 'ses_primary', ?, ?) "
                    "ON CONFLICT(program) DO UPDATE SET closed_families = excluded.closed_families, version = excluded.version",
                    (json.dumps(closed), 100.0 + version, version),
                )

        # Every bare rung: cast default (prefer_quick omitted / False) stays bare; prefer_quick=True picks registered quick-* twin or bare fallback when no twin exists.
        cases = [
            ([], "opus55-max", "quick-opus55-max", "anthropic/claude-opus-5-5", "max"),
            (["claude"], "kimi31-max", "quick-kimi31-max", "kimi-code-plan-global/k3.1-pro", "max"),
            (["claude", "kimi"], "sol61-xhigh", "quick-sol61-xhigh", "openai/gpt-6.1-sol", "xhigh"),
            (["claude", "kimi", "chatgpt"], "grok47", "grok47", "xai/grok-4.7", "xhigh"),
        ]
        for idx, (closed, expected_cast, expected_quick, expected_model, expected_variant) in enumerate(cases, start=1):
            _set_closed(closed, idx)
            cast_default = sp.choose_seat(
                "worker",
                "[ap:PQTEST]",
                None,
                None,
                None,
                neon_allowed=True,
                ladder="prose_writers",
                room=room,
                catalog=catalog,
            )
            cast_explicit = sp.choose_seat(
                "worker",
                "[ap:PQTEST]",
                None,
                None,
                None,
                neon_allowed=True,
                ladder="prose_writers",
                room=room,
                catalog=catalog,
                prefer_quick=False,
            )
            quick_choice = sp.choose_seat(
                "worker",
                "[ap:PQTEST]",
                None,
                None,
                None,
                neon_allowed=True,
                ladder="prose_writers",
                room=room,
                catalog=catalog,
                prefer_quick=True,
            )
            assert cast_default.agent == expected_cast
            assert cast_explicit.agent == expected_cast
            assert quick_choice.agent == expected_quick
            assert cast_default.model == quick_choice.model == expected_model
            assert cast_default.variant == quick_choice.variant == expected_variant

        # Already quick-prefixed rung stays unchanged (never quick-quick-...).
        _set_closed([], 10)
        prefixed = sp.choose_seat(
            "worker",
            "[ap:PQTEST]",
            None,
            None,
            None,
            neon_allowed=True,
            ladder="prefixed_check",
            room=room,
            catalog=catalog,
            prefer_quick=True,
        )
        assert prefixed.agent == "quick-neon-xhigh"
        assert prefixed.model == "antigravity/gemini-4-neon"
        assert prefixed.variant == "xhigh"
    finally:
        store.close()

