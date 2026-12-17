"""Unit 6 6b part 2 (U6-P4, R10, R14): contract tests for the one seat chooser (`oc_seat_posture.choose_seat`)."""
from __future__ import annotations

import inspect
import json
from pathlib import Path
import sys

import pytest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import allocator_providers  # noqa: E402
from engine.alloc.store import Allocator  # noqa: E402
from engine.room import Room  # noqa: E402
from engine.state import schema as state_schema  # noqa: E402
from engine.store import Store  # noqa: E402
import oc_seat_posture as posture  # noqa: E402


def _make_store(tmp_path: Path) -> tuple[Store, Room, Allocator, dict[str, str]]:
    """Create a real tmp_path SQLite store with state + alloc schemas and an attested primary session."""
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


def _seed_program(store: Store, program: str, *, excluded_families: list[str] | None) -> None:
    raw_excl = None if excluded_families is None else json.dumps(excluded_families)
    with store.write("state") as tx:
        tx.execute(
            "INSERT INTO programs (id, kind, title, lifecycle, excluded_families) "
            "VALUES (?, 'full', ?, 'open', ?)",
            (program, f"Program {program}", raw_excl),
        )


def _seed_policy(
    store: Store,
    program: str,
    *,
    closed_families: list[str] | None,
    state: str = "active",
    version: int = 1,
) -> None:
    raw_closed = None if closed_families is None else json.dumps(closed_families)
    with store.write("alloc") as tx:
        tx.execute(
            "INSERT INTO alloc_program_policy "
            "(program, state, closed_families, role_seats, line_summary, lines_cap, updated_by, updated_at, version) "
            "VALUES (?, ?, ?, NULL, NULL, NULL, 'ses_alloc', 100.0, ?)",
            (program, state, raw_closed, version),
        )


def _seed_ladder(
    alloc: Allocator,
    actor: dict[str, str],
    *,
    ladder_name: str,
    rungs: list[tuple[str, str] | dict],
    roles: list[str] | None = None,
    scope_kind: str = "global",
    scope_key: str = "*",
) -> str:
    ladder_id = f"{scope_kind}:{scope_key}:{ladder_name}"
    ordinal_by_tier: dict[str, int] = {}
    rows: list[dict] = []
    for item in rungs:
        if isinstance(item, dict):
            tier = item.get("tier", "preferred")
            ordinal = item.get("ordinal", ordinal_by_tier.get(tier, 0))
            ordinal_by_tier[tier] = ordinal + 1
            rows.append({"ladder_id": ladder_id, **item, "tier": tier, "ordinal": ordinal})
        else:
            tier, agent = item
            ordinal = ordinal_by_tier.get(tier, 0)
            ordinal_by_tier[tier] = ordinal + 1
            rows.append({"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": agent})
    alloc.create_ladder(
        row={
            "ladder_id": ladder_id,
            "scope_kind": scope_kind,
            "scope_key": scope_key,
            "ladder_name": ladder_name,
            "roles_json": list(roles or ()),
            "enabled": 1,
            "pinned": 0,
        },
        rungs=rows,
        **actor,
    )
    return ladder_id


def test_passes_over_excluded_and_closed_rungs(tmp_path: Path):
    """Durable family exclusions and temporary pool closures are distinct exact comparisons."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00001]", excluded_families=["glm"])
        _seed_policy(store, "[ap:P00001]", closed_families=["go"])
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[
                ("preferred", "quick-glm53sub-flash-high"),
                ("preferred", "quick-ds41go-flash"),
                ("acceptable", "quick-ds41ollama-flash"),
            ],
        )
        # glm is excluded by maker family; go is closed by subscription pool; ollama (also DeepSeek!) is admitted.
        choice = posture.choose_seat("helper", "[ap:P00001]", None, None, None, True, room=room)
        assert choice.agent == "quick-ds41ollama-flash"
        assert choice.model == "ollama-cloud/deepseek-v4.1-flash:1214"
        assert choice.variant == "max"
        assert choice.pool == "ollama"
        assert choice.ladder == lid
        assert choice.rung == "acceptable:0"
        assert [p["reason"] for p in choice.passed_over] == ["excluded_family", "pool_closed"]
        assert [p["rung"] for p in choice.passed_over] == ["preferred:0", "preferred:1"]
    finally:
        store.close()


def test_explicit_model_excluded_refused_not_swapped(tmp_path: Path):
    """An explicit --model whose maker family is excluded refuses by name and is never swapped."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00002]", excluded_families=["rule:no_chinese"])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[("preferred", "quick-haiku55-high")],
        )
        with pytest.raises(posture.SeatChoiceError) as exc:
            posture.choose_seat(
                "helper",
                "[ap:P00002]",
                None,
                "opencode-go/deepseek-v4.1-flash",
                "max",
                True,
                room=room,
            )
        assert exc.value.code == "not_proved"
        assert "deepseek" in str(exc.value)
    finally:
        store.close()


def test_unknown_catalog_model_passed_over_while_exclusions_set(tmp_path: Path):
    """While exclusions != [], a rung whose model is absent from catalog['models'] is passed over."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00003]", excluded_families=["rule:no_chinese"])
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                {"tier": "preferred", "agent": "mystery-worker", "model": "mystery/unlisted-v1", "effort": "high"},
                ("acceptable", "quick-sol61-xhigh"),
            ],
        )
        choice = posture.choose_seat("implementer", "[ap:P00003]", None, None, None, True, room=room)
        assert choice.agent == "quick-sol61-xhigh"
        assert choice.model == "openai/gpt-6.1-sol"
        assert choice.ladder == lid
        assert choice.rung == "acceptable:0"
        assert len(choice.passed_over) == 1
        assert choice.passed_over[0]["reason"] == "unknown_catalog_model"
        assert choice.passed_over[0]["model"] == "mystery/unlisted-v1"
    finally:
        store.close()


def test_failed_ladder_read_refuses(tmp_path: Path, monkeypatch):
    """A Room ladder read failure refuses loudly in choose_seat, read_ladders, and read_ladder_policy."""
    store, room, _alloc, _actor = _make_store(tmp_path)
    try:
        monkeypatch.setattr(
            room,
            "allocator_ladders",
            lambda **kw: {"ok": False, "error": {"code": "unknown_coverage", "message": "alloc tables absent"}},
        )
        with pytest.raises(posture.SeatChoiceError) as exc:
            posture.choose_seat("implementer", None, None, None, None, True, room=room)
        assert exc.value.code == "ladder_unreadable"

        with pytest.raises(posture.SeatChoiceError) as exc2:
            posture.read_ladders(room=room)
        assert exc2.value.code == "ladder_unreadable"

        with pytest.raises(posture.SeatChoiceError) as exc3:
            posture.read_ladder_policy(room=room)
        assert exc3.value.code == "ladder_unreadable"
    finally:
        store.close()


def test_no_posture_switch(tmp_path: Path, monkeypatch):
    """OC_SEAT_POSTURE and disabled() are deleted; setting the env var never bypasses choose_seat."""
    assert not hasattr(posture, "disabled")
    monkeypatch.setenv("OC_SEAT_POSTURE", "off")
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00005]", excluded_families=["rule:no_chinese"])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[
                ("preferred", "quick-ds41go-flash"),
                ("acceptable", "quick-haiku55-high"),
            ],
        )
        choice = posture.choose_seat("helper", "[ap:P00005]", None, None, None, True, room=room)
        assert choice.agent == "quick-haiku55-high"
        assert choice.passed_over[0]["reason"] == "excluded_family"
    finally:
        store.close()


def test_standing_role_walks_its_ladder_with_no_band(tmp_path: Path):
    """standing_seat walks the declared ladder via choose_seat with no bands and no default fallback."""
    assert not hasattr(posture, "read_bands")
    assert not hasattr(posture, "pick_standing")
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="allocator_agent",
            roles=["allocator agent", "allocator_agent"],
            rungs=[
                ("preferred", "quick-neon-xhigh"),
                ("preferred", "quick-opus55-xhigh"),
                ("acceptable", "quick-sol61-xhigh"),
            ],
        )
        pick = posture.standing_seat("allocator_agent", room=room)
        assert pick.agent == "quick-opus55-xhigh"
        assert lid in pick.detail
        assert "neon_forbidden_for_background" in pick.detail
    finally:
        store.close()


def test_programless_start_reads_no_look_state_or_room_allocator_none(tmp_path: Path, monkeypatch):
    """A programless start (program=None) applies zero closures and never calls Room.allocator or Room.program."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        assert store.read("SELECT name FROM sqlite_master WHERE name='alloc_look_state'") == []
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[("preferred", "quick-ds41go-flash")],
        )
        monkeypatch.setattr(
            room,
            "allocator",
            lambda *a, **kw: pytest.fail("programless start must not read Room.allocator"),
        )
        monkeypatch.setattr(
            room,
            "program",
            lambda *a, **kw: pytest.fail("programless start must not read Room.program"),
        )
        choice = posture.choose_seat("helper", None, None, None, None, True, room=room)
        assert choice.agent == "quick-ds41go-flash"
        assert choice.pool == "go"
    finally:
        store.close()


def test_program_not_found_policy_applies_zero_closures(tmp_path: Path):
    """When Room.allocator(program) returns not_found, choose_seat applies zero temporary closures."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00008]", excluded_families=[])
        assert room.allocator("[ap:P00008]")["error"]["code"] == "not_found"
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[("preferred", "quick-ds41go-flash")],
        )
        choice = posture.choose_seat("helper", "[ap:P00008]", None, None, None, True, room=room)
        assert choice.agent == "quick-ds41go-flash"
        assert choice.passed_over == ()
    finally:
        store.close()


def test_openrouter_cash_rung_admitted_and_passed_over_when_refused(tmp_path: Path):
    """WO-9: OpenRouter cash rungs pass choose_seat with pool='openrouter' and move on when refused by F3 X1."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00009]", excluded_families=[])
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[
                ("preferred", "quick-ds41-flash"),
                ("acceptable", "quick-haiku55-high"),
            ],
        )
        # 1. Eligible OpenRouter rung is returned with pool="openrouter" for F3 X1 preflight.
        choice = posture.choose_seat("helper", "[ap:P00009]", None, None, None, True, room=room)
        assert choice.agent == "quick-ds41-flash"
        assert choice.model == "openrouter/deepseek/deepseek-v4.1-flash-1214"
        assert choice.pool == "openrouter"
        assert choice.ladder == lid
        assert choice.rung == "preferred:0"
        assert choice.passed_over == ()

        # 2. Passed over cleanly when refused after F3 X1 openrouter_below_minimum or openrouter_config_missing.
        for refusal_code in ("openrouter_below_minimum", "openrouter_config_missing"):
            moved = posture.choose_seat(
                "helper",
                "[ap:P00009]",
                None,
                None,
                None,
                True,
                refused=[{
                    "rung": "preferred:0",
                    "agent": "quick-ds41-flash",
                    "model": "openrouter/deepseek/deepseek-v4.1-flash-1214",
                    "pool": "openrouter",
                    "reason": refusal_code,
                    "detail": f"F3 X1 refused {refusal_code}",
                }],
                room=room,
            )
            assert moved.agent == "quick-haiku55-high"
            assert moved.rung == "acceptable:0"
            assert moved.passed_over[0]["reason"] == refusal_code
            assert moved.passed_over[0]["pool"] == "openrouter"

        # 3. Still respects excluded_families (rule:no_chinese passes over OpenRouter DeepSeek).
        _seed_program(store, "[ap:P00009B]", excluded_families=["rule:no_chinese"])
        protected = posture.choose_seat("helper", "[ap:P00009B]", None, None, None, True, room=room)
        assert protected.agent == "quick-haiku55-high"
        assert protected.passed_over[0]["reason"] == "excluded_family"

        # 4. Still respects closed_pools (closed_families=['openrouter']).
        _seed_policy(store, "[ap:P00009]", closed_families=["openrouter"])
        closed = posture.choose_seat("helper", "[ap:P00009]", None, None, None, True, room=room)
        assert closed.agent == "quick-haiku55-high"
        assert closed.passed_over[0]["reason"] == "pool_closed"
        assert closed.passed_over[0]["pool"] == "openrouter"
    finally:
        store.close()


def test_explicit_openrouter_cash_admitted_with_openrouter_pool_and_respects_rules(tmp_path: Path):
    """WO-9: Explicit OpenRouter cash --model and --agent return pool='openrouter' while enforcing exclusions/closures."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00010]", excluded_families=[])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[("preferred", "quick-haiku55-high")],
        )
        model_choice = posture.choose_seat(
            "helper",
            "[ap:P00010]",
            None,
            "openrouter/openai/gpt-6.1-sol",
            "xhigh",
            True,
            room=room,
        )
        assert model_choice.model == "openrouter/openai/gpt-6.1-sol"
        assert model_choice.variant == "xhigh"
        assert model_choice.pool == "openrouter"

        agent_choice = posture.choose_seat("helper", "[ap:P00010]", "quick-ds41-flash", None, None, True, room=room)
        assert agent_choice.agent == "quick-ds41-flash"
        assert agent_choice.model == "openrouter/deepseek/deepseek-v4.1-flash-1214"
        assert agent_choice.pool == "openrouter"

        # Programless direct explicit cash also passes choose_seat with pool='openrouter'.
        bare_choice = posture.choose_seat("helper", None, None, "openrouter/x-ai/grok-4.7", "high", True, room=room)
        assert bare_choice.model == "openrouter/x-ai/grok-4.7"
        assert bare_choice.variant == "high"
        assert bare_choice.pool == "openrouter"

        # Explicit OpenRouter cash still respects closed_pools and excluded_families.
        _seed_policy(store, "[ap:P00010]", closed_families=["openrouter"])
        with pytest.raises(posture.SeatChoiceError) as closed_exc:
            posture.choose_seat(
                "helper",
                "[ap:P00010]",
                None,
                "openrouter/openai/gpt-6.1-sol",
                "xhigh",
                True,
                room=room,
            )
        assert closed_exc.value.code == "pool_closed"

        _seed_program(store, "[ap:P00010B]", excluded_families=["rule:no_chinese"])
        for excluded_or in (
            "openrouter/deepseek/deepseek-v4.1-flash-1017",
            "openrouter/deepseek/deepseek-v4.1-flash-1214",
        ):
            with pytest.raises(posture.SeatChoiceError) as excl_exc:
                posture.choose_seat(
                    "helper",
                    "[ap:P00010B]",
                    None,
                    excluded_or,
                    None,
                    True,
                    room=room,
                )
            assert excl_exc.value.code == "not_proved"
    finally:
        store.close()


def test_no_band_ranking_by_room(tmp_path: Path):
    """choose_seat takes ladder order strictly without band ranking or posture subprocesses."""
    for retired in ("read_bands", "pick_standing", "next_open", "posture_lines"):
        assert not hasattr(posture, retired)
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00011]", excluded_families=[])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-opus55-xhigh"),
                ("preferred", "quick-sol61-xhigh"),
            ],
        )
        choice = posture.choose_seat("implementer", "[ap:P00011]", None, None, None, True, room=room)
        assert choice.agent == "quick-opus55-xhigh"
        assert choice.rung == "preferred:0"
    finally:
        store.close()


def test_model_of_agent_reads_catalog_only_no_md_fallback(tmp_path: Path):
    """model_of_agent and seat_model accept no directory override and never scrape .md frontmatter."""
    assert list(inspect.signature(posture.model_of_agent).parameters) == ["agent"]
    assert list(inspect.signature(posture.seat_model).parameters) == ["seat"]

    fake_md = tmp_path / "quick-ghost-md-only.md"
    fake_md.write_text("---\nmodel: openai/gpt-6.1-sol#xhigh\n---\n", encoding="utf-8")
    assert posture.model_of_agent("quick-ghost-md-only") is None
    assert posture.seat_model("ghost-md-only") is None

    assert posture.model_of_agent("quick-sol61-xhigh") == "openai/gpt-6.1-sol#xhigh"
    assert posture.seat_model("sol61-xhigh") == "openai/gpt-6.1-sol#xhigh"
    assert posture.model_of_agent("quick-neon-xhigh") == "antigravity/gemini-4-neon#xhigh"
    assert posture.seat_model("neon-xhigh") == "antigravity/gemini-4-neon#xhigh"


def test_protected_program_passes_over_only_excluded_family_rungs_on_every_engine(tmp_path: Path):
    """R10: On a protected program ([rule:no_chinese]), excluded Chinese models are passed over and requested agents swap."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00013]", excluded_families=["rule:no_chinese"])
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-ds41go-flash"),
                ("preferred", "quick-glm53sub-flash-high"),
                ("preferred", "quick-kimi31-max"),
                ("acceptable", "quick-sol61-xhigh"),
                ("last_resort", "quick-opus55-xhigh"),
            ],
        )
        choice = posture.choose_seat("implementer", "[ap:P00013]", None, None, None, True, room=room)
        assert choice.agent == "quick-sol61-xhigh"
        assert choice.model == "openai/gpt-6.1-sol"
        assert choice.ladder == lid
        assert choice.rung == "acceptable:0"
        assert [p["reason"] for p in choice.passed_over] == [
            "excluded_family",
            "excluded_family",
            "excluded_family",
        ]

        # Requested Chinese --agent is swapped to the first allowed rung (never refuses).
        swapped = posture.choose_seat(
            "implementer", "[ap:P00013]", "quick-ds41go-flash", None, None, True, room=room
        )
        assert swapped.agent == "quick-sol61-xhigh"
        assert swapped.passed_over[0]["agent"] == "quick-ds41go-flash"
        assert swapped.passed_over[0]["reason"] == "excluded_family"
    finally:
        store.close()


def test_explicit_excluded_family_model_on_protected_program_refused_not_swapped(tmp_path: Path):
    """R10: Explicit --model of an excluded family on a protected program refuses by name across any engine."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00014]", excluded_families=["rule:no_chinese"])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[("preferred", "quick-opus55-xhigh")],
        )
        for excluded_model in (
            "zai-coding-plan/glm-5.3",
            "kimi-code-plan-global/k3.1-pro",
            "ollama-cloud/deepseek-v4.1-flash",
        ):
            with pytest.raises(posture.SeatChoiceError) as exc:
                posture.choose_seat("implementer", "[ap:P00014]", None, excluded_model, "high", True, room=room)
            assert exc.value.code == "not_proved"
    finally:
        store.close()


def test_protected_program_admits_opencode_and_neon_rungs_on_permitted_families(tmp_path: Path):
    """R10: GPT on OpenCode and Neon on Antigravity stay choosable on protected [rule:no_chinese] programs."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00015]", excluded_families=["rule:no_chinese"])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-neon-xhigh"),
                ("acceptable", "quick-sol61-xhigh"),
                ("last_resort", "quick-opus55-xhigh"),
            ],
        )
        # Neon rung admitted when neon_allowed=True on protected program.
        neon_pick = posture.choose_seat("implementer", "[ap:P00015]", None, None, None, True, room=room)
        assert neon_pick.agent == "quick-neon-xhigh"
        assert neon_pick.model == "antigravity/gemini-4-neon"
        assert neon_pick.pool == "neon"

        # GPT on OpenCode rung admitted when Neon is disallowed (e.g. background).
        gpt_pick = posture.choose_seat("implementer", "[ap:P00015]", None, None, None, False, room=room)
        assert gpt_pick.agent == "quick-sol61-xhigh"
        assert gpt_pick.model == "openai/gpt-6.1-sol"
        assert gpt_pick.pool == "chatgpt"

        # Explicit GPT and explicit Neon models admitted on protected program.
        exp_gpt = posture.choose_seat(
            "implementer", "[ap:P00015]", None, "openai/gpt-6.1-sol", "xhigh", True, room=room
        )
        assert exp_gpt.model == "openai/gpt-6.1-sol" and exp_gpt.ladder is None and exp_gpt.rung is None
        exp_neon = posture.choose_seat(
            "implementer", "[ap:P00015]", None, "antigravity/gemini-4-neon", "xhigh", True, room=room
        )
        assert exp_neon.model == "antigravity/gemini-4-neon" and exp_neon.ladder is None and exp_neon.rung is None
    finally:
        store.close()


def test_existing_policy_null_closed_families_distinct_from_not_found(tmp_path: Path):
    """Room.allocator separates not_found from ok+closed_families=None; both apply zero closures in choose_seat."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PABS01]", excluded_families=[])
        _seed_program(store, "[ap:PNUL01]", excluded_families=[])
        _seed_policy(store, "[ap:PNUL01]", closed_families=None)
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[("preferred", "quick-ds41go-flash")],
        )

        absent_ans = room.allocator("[ap:PABS01]")
        null_ans = room.allocator("[ap:PNUL01]")
        assert absent_ans["ok"] is False and absent_ans["error"]["code"] == "not_found"
        assert null_ans["ok"] is True and null_ans["data"]["closed_families"] is None

        c_absent = posture.choose_seat("helper", "[ap:PABS01]", None, None, None, True, room=room)
        c_null = posture.choose_seat("helper", "[ap:PNUL01]", None, None, None, True, room=room)
        assert c_absent.agent == "quick-ds41go-flash"
        assert c_null.agent == "quick-ds41go-flash"
    finally:
        store.close()


def test_background_true_skips_neon_rungs_and_refuses_explicit_neon(tmp_path: Path):
    """When neon_allowed=False (background), Neon rungs are passed over via RB-3 and explicit Neon refuses."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00017]", excluded_families=[])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-neon-xhigh"),
                ("acceptable", "quick-sol61-xhigh"),
            ],
        )
        choice = posture.choose_seat("implementer", "[ap:P00017]", None, None, None, False, room=room)
        assert choice.agent == "quick-sol61-xhigh"
        assert choice.passed_over[0]["reason"] == "neon_forbidden_for_background"

        with pytest.raises(posture.SeatChoiceError) as exc:
            posture.choose_seat(
                "implementer", "[ap:P00017]", None, "antigravity/gemini-4-neon", "xhigh", False, room=room
            )
        assert exc.value.code == "neon_forbidden_for_background"
    finally:
        store.close()


def test_program_scoped_ladder_read_before_global(tmp_path: Path):
    """R14: A program-scoped ladder naming a role takes precedence over the global ladder for that role."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00018]", excluded_families=["rule:no_chinese"])
        _seed_program(store, "[ap:POTHER]", excluded_families=[])
        global_id = _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[("preferred", "quick-sol61-xhigh")],
        )
        prog_id = _seed_ladder(
            alloc,
            actor,
            ladder_name="custom_impl",
            roles=["implementer"],
            scope_kind="program",
            scope_key="[ap:P00018]",
            rungs=[
                ("preferred", "quick-ds41go-flash"),
                ("preferred", "quick-opus55-xhigh"),
            ],
        )
        # Program with its own ladder uses program-scoped ladder (still minus its exclusions).
        prog_choice = posture.choose_seat("implementer", "[ap:P00018]", None, None, None, True, room=room)
        assert prog_choice.ladder == prog_id
        assert prog_choice.agent == "quick-opus55-xhigh"
        assert prog_choice.rung == "preferred:1"
        assert prog_choice.passed_over[0]["reason"] == "excluded_family"

        # Another program falls back to the global ladder.
        other_choice = posture.choose_seat("implementer", "[ap:POTHER]", None, None, None, True, room=room)
        assert other_choice.ladder == global_id
        assert other_choice.agent == "quick-sol61-xhigh"
    finally:
        store.close()


def test_admission_refusal_walks_on_once_per_rung(tmp_path: Path):
    """Passing refused rungs walks to the next allowed rung once per rung until ladder_exhausted."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00019]", excluded_families=[])
        lid = _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-opus55-xhigh"),
                ("acceptable", "quick-sol61-xhigh"),
                ("last_resort", "quick-grok47sub-xhigh"),
            ],
        )
        step1 = posture.choose_seat("implementer", "[ap:P00019]", None, None, None, True, room=room)
        assert (step1.agent, step1.rung) == ("quick-opus55-xhigh", "preferred:0")

        refused_1 = ({"rung": step1.rung, "reason": "seat_cap"},)
        step2 = posture.choose_seat(
            "implementer", "[ap:P00019]", None, None, None, True, refused=refused_1, room=room
        )
        assert (step2.agent, step2.rung) == ("quick-sol61-xhigh", "acceptable:0")
        assert step2.passed_over[0]["reason"] == "seat_cap"

        refused_2 = (*refused_1, {"rung": step2.rung, "reason": "d5_quota"})
        step3 = posture.choose_seat(
            "implementer", "[ap:P00019]", None, None, None, True, refused=refused_2, room=room
        )
        assert (step3.agent, step3.rung) == ("quick-grok47sub-xhigh", "last_resort:0")
        assert [p["reason"] for p in step3.passed_over] == ["seat_cap", "d5_quota"]

        refused_3 = (*refused_2, {"rung": step3.rung, "reason": "provider_refusal"})
        with pytest.raises(posture.SeatChoiceError) as exhausted:
            posture.choose_seat(
                "implementer", "[ap:P00019]", None, None, None, True, refused=refused_3, room=room
            )
        assert exhausted.value.code == "ladder_exhausted"
        assert lid in str(exhausted.value)
        assert [p["rung"] for p in exhausted.value.passed_over] == ["preferred:0", "acceptable:0", "last_resort:0"]
    finally:
        store.close()


def test_kimi_pool_at_limit_refused_and_walked_on(tmp_path: Path):
    """R17 move-on via refused: pool_at_limit on Kimi passes over Kimi and lands on the next rung."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        assert allocator_providers.pool_start_gate("kimi") == 4
        _seed_program(store, "[ap:P00020]", excluded_families=[])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="implementers",
            roles=["implementer"],
            rungs=[
                ("preferred", "quick-kimi31-max"),
                ("acceptable", "quick-sol61-xhigh"),
            ],
        )
        choice = posture.choose_seat(
            "implementer",
            "[ap:P00020]",
            None,
            None,
            None,
            True,
            refused=({"pool": "kimi", "reason": "pool_at_limit"},),
            room=room,
        )
        assert choice.agent == "quick-sol61-xhigh"
        assert choice.pool == "chatgpt"
        assert choice.passed_over[0]["pool"] == "kimi"
        assert choice.passed_over[0]["reason"] == "pool_at_limit"
    finally:
        store.close()


# ------------------------------------------------------------------------------------ C4 · R5 pooled DeepSeek groups


def _ok_go(p5h: float = 20.0, pwk: float = 30.0, pmo: float = 40.0, *, statuses: dict | None = None) -> dict:
    st = {"5h": "ok", "weekly": "ok", "monthly": "ok"} if statuses is None else dict(statuses)
    return {
        "ok": True,
        "status": "ok",
        "stale": False,
        "error": None,
        "windows": [
            {"id": "5h", "unit": "percent", "limit": 100, "percent_used": p5h, "remaining": None if p5h is None else 100 - p5h},
            {"id": "weekly", "unit": "percent", "limit": 100, "percent_used": pwk, "remaining": None if pwk is None else 100 - pwk},
            {"id": "monthly", "unit": "percent", "limit": 100, "percent_used": pmo, "remaining": None if pmo is None else 100 - pmo},
        ],
        "provider_data": {"window_statuses": st},
    }


def _ok_ollama(allowance: float = 300.0, balance: float = 150.0, *, purchased: float | None = None) -> dict:
    return {
        "ok": True,
        "status": "ok",
        "stale": False,
        "error": None,
        "windows": [{"id": "monthly", "unit": "usd", "limit": allowance, "remaining": balance}],
        "balances": ([] if purchased is None else [{"id": "purchased", "currency": "USD", "remaining": purchased}]),
        "provider_data": {"allowance_usd": allowance, "purchased_usd": purchased},
    }


def _ok_cmdcode(
    used_5h: float = 20.0,
    cap_5h: float = 100.0,
    used_wk: float = 100.0,
    cap_wk: float = 500.0,
    used_mo: float = 400.0,
    rem_mo: float = 600.0,
    *,
    statuses: dict | None = None,
) -> dict:
    st = {"5h": "ok", "weekly": "ok"} if statuses is None else dict(statuses)
    return {
        "ok": True,
        "status": "ok",
        "stale": False,
        "error": None,
        "windows": [
            {"id": "5h", "unit": "credits", "used": used_5h, "limit": cap_5h, "remaining": max(0.0, cap_5h - used_5h)},
            {"id": "weekly", "unit": "credits", "used": used_wk, "limit": cap_wk, "remaining": max(0.0, cap_wk - used_wk)},
            {"id": "monthly", "unit": "credits", "used": used_mo, "limit": used_mo + rem_mo, "remaining": rem_mo},
        ],
        "provider_data": {"window_statuses": st},
    }


def _ok_opendesign(
    rem: float = 600_000,
    lim: float = 750_000,
    *,
    bound: bool = True,
    funding: str = "coding_plan",
    funding_check: str = "available",
    model_covered: bool | None = True,
    eligible: bool | None = True,
) -> dict:
    pdata: dict = {
        "funding": funding,
        "funding_check": funding_check,
        "model_covered": model_covered,
        "eligible": eligible,
    }
    if bound:
        pdata["bound_to_opencode_key"] = True
    return {
        "ok": True,
        "status": "ok",
        "stale": False,
        "error": None,
        "windows": [{"id": "weekly", "unit": "credits", "used": max(0.0, lim - rem), "limit": lim, "remaining": rem}],
        "provider_data": pdata,
    }


def _seed_deepseek_group(alloc: Allocator, actor: dict[str, str], *, extra_rungs: list[tuple[str, str]] = ()) -> str:
    rungs: list[tuple[str, str]] = [
        ("preferred", "quick-ds41go-flash"),
        ("preferred", "quick-ds41ollama-flash"),
        ("preferred", "quick-ds41cmdcode-flash"),
        ("preferred", "quick-ds41opendesign-flash"),
        *extra_rungs,
    ]
    return _seed_ladder(alloc, actor, ladder_name="helpers", roles=["helper"], rungs=rungs)


def test_pooled_group_takes_largest_remaining_fraction_ladder_ties(tmp_path: Path, monkeypatch):
    """R5 (iv): Pick pool with largest smallest-remaining-fraction across its compared windows; ladder breaks ties."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5001]", excluded_families=[])
        lid = _seed_deepseek_group(alloc, actor)

        # go min = 1 - 0.70 = 0.30; ollama = 0.80; cmdcode min = min(0.80, 0.80, 0.60) = 0.60; opendesign unbound -> not known
        readings = {
            "opencode-go": _ok_go(10.0, 20.0, 70.0),
            "ollama": _ok_ollama(300.0, 240.0, purchased=500.0),
            "commandcode": _ok_cmdcode(20.0, 100.0, 100.0, 500.0, 400.0, 600.0),
            "opendesign": _ok_opendesign(700_000, 750_000, bound=False),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])

        choice = posture.choose_seat("helper", "[ap:PR5001]", None, None, None, True, room=room)
        assert choice.agent == "quick-ds41ollama-flash"
        assert choice.pool == "ollama"
        assert choice.ladder == lid
        assert choice.rung == "preferred:1"
        assert choice.pool_read is not None
        assert choice.pool_read["chosen_pool"] == "ollama"
        assert choice.pool_read["pools"]["ollama"]["min_remaining_fraction"] == pytest.approx(0.80)
        assert choice.pool_read["pools"]["go"]["min_remaining_fraction"] == pytest.approx(0.30)
        assert choice.pool_read["pools"]["cmdcode"]["min_remaining_fraction"] == pytest.approx(0.60)
        assert choice.pool_read["pools"]["opendesign"]["standing"] == "not known"

        # Exact tie (0.75 vs 0.75): ladder order puts go (ordinal 0) before ollama (ordinal 1).
        tie_readings = {
            "opencode-go": _ok_go(25.0, 10.0, 10.0),
            "ollama": _ok_ollama(400.0, 300.0),
            "commandcode": _ok_cmdcode(50.0, 100.0, 100.0, 500.0, 500.0, 500.0),
            "opendesign": _ok_opendesign(bound=False),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: tie_readings[name])
        tied = posture.choose_seat("helper", "[ap:PR5001]", None, None, None, True, room=room)
        assert tied.agent == "quick-ds41go-flash"
        assert tied.pool == "go"
        assert tied.rung == "preferred:0"
    finally:
        store.close()


def test_unreadable_or_refused_pool_passed_over_by_name_never_cached(tmp_path: Path, monkeypatch):
    """R5 (ii)/(iii)/(ix): Refused/errored pool reads become not known by name and are NEVER cached across starts."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5002]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        calls: list[str] = []
        go_fails = [True]

        def live_read(name: str, **kwargs):
            calls.append(name)
            assert "force" not in kwargs and "wake" not in kwargs
            if name == "opencode-go":
                if go_fails[0]:
                    raise RuntimeError("HTTP 429 rate limited")
                return _ok_go(5.0, 5.0, 5.0)
            if name == "ollama":
                return {"ok": False, "status": "unavailable", "stale": False, "error": "timeout"}
            if name == "commandcode":
                return _ok_cmdcode(30.0, 100.0, 100.0, 500.0, 500.0, 500.0)
            return _ok_opendesign(bound=False)

        monkeypatch.setattr(oc_usage_api, "read_provider", live_read)

        first = posture.choose_seat("helper", "[ap:PR5002]", None, None, None, True, room=room)
        assert first.pool == "cmdcode"
        assert calls == ["opencode-go", "ollama", "commandcode", "opendesign"]
        assert first.pool_read["pools"]["go"]["standing"] == "not known"
        assert "429" in first.pool_read["pools"]["go"]["reason"]
        assert first.pool_read["pools"]["ollama"]["standing"] == "not known"

        # Second start must re-read every pool live (no cache): now Go succeeds with 0.95 and wins.
        go_fails[0] = False
        second = posture.choose_seat("helper", "[ap:PR5002]", None, None, None, True, room=room)
        assert second.pool == "go"
        assert calls == [
            "opencode-go",
            "ollama",
            "commandcode",
            "opendesign",
            "opencode-go",
            "ollama",
            "commandcode",
            "opendesign",
        ]
    finally:
        store.close()


def test_open_design_ranked_only_on_an_answer_bound_to_opencodes_key(tmp_path: Path, monkeypatch):
    """R5 (v): Control-login Open Design readings read not known; only an OpenCode-key-bound reading ranks."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5003]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        base = {
            "opencode-go": _ok_go(80.0, 80.0, 80.0),  # 0.20
            "ollama": _ok_ollama(100.0, 20.0),        # 0.20
            "commandcode": _ok_cmdcode(80.0, 100.0, 80.0, 100.0, 80.0, 20.0),  # 0.20
            "opendesign": _ok_opendesign(720_000, 750_000, bound=False),       # 0.96, but Vela control login!
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: base[name])
        unbound = posture.choose_seat("helper", "[ap:PR5003]", None, None, None, True, room=room)
        assert unbound.pool == "go"
        assert unbound.pool_read["pools"]["opendesign"] == {
            "standing": "not known",
            "reason": "no answer bound to OpenCode's key",
        }
        assert any(
            p["pool"] == "opendesign" and p["reason"] == "not_known" and "OpenCode's key" in p["detail"]
            for p in unbound.passed_over
        )

        # Once bound to OpenCode's own key, 0.96 wins over 0.20.
        bound_readings = {**base, "opendesign": _ok_opendesign(720_000, 750_000, bound=True)}
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: bound_readings[name])
        bound = posture.choose_seat("helper", "[ap:PR5003]", None, None, None, True, room=room)
        assert bound.pool == "opendesign"
        assert bound.agent == "quick-ds41opendesign-flash"
        assert bound.pool_read["pools"]["opendesign"]["min_remaining_fraction"] == pytest.approx(0.96)
    finally:
        store.close()


def test_group_all_not_known_walks_on_and_exhausted_ladder_refuses_listing(tmp_path: Path, monkeypatch):
    """R5 (vii): When every pool in a group is not known, the walk continues; exhaustion lists every rung and pool."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5004]", excluded_families=[])
        _seed_deepseek_group(alloc, actor, extra_rungs=[("acceptable", "quick-haiku55-high")])

        down = {"ok": False, "status": "unavailable", "stale": False, "error": "endpoint down"}
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: down)

        choice = posture.choose_seat("helper", "[ap:PR5004]", None, None, None, True, room=room)
        assert choice.agent == "quick-haiku55-high"
        assert choice.rung == "acceptable:0"
        assert [p["pool"] for p in choice.passed_over] == ["go", "ollama", "cmdcode", "opendesign"]
        assert all(p["reason"] == "not_known" for p in choice.passed_over)

        # When the fallback rung is also closed, ladder_exhausted lists every passed-over rung and pool.
        _seed_policy(store, "[ap:PR5004]", closed_families=["claude"])
        with pytest.raises(posture.SeatChoiceError) as exc:
            posture.choose_seat("helper", "[ap:PR5004]", None, None, None, True, room=room)
        assert exc.value.code == "ladder_exhausted"
        assert [p["pool"] for p in exc.value.passed_over] == ["go", "ollama", "cmdcode", "opendesign", "claude"]
        for expected_rung in ("preferred:0", "preferred:1", "preferred:2", "preferred:3", "acceptable:0"):
            assert expected_rung in str(exc.value)
    finally:
        store.close()


def test_requested_agent_joins_group_explicit_model_pins(tmp_path: Path, monkeypatch):
    """R5 (viii): Requested --agent in a pooled group joins the group choice; explicit --model pins with zero meter reads."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5005]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        read_calls: list[str] = []
        readings = {
            "opencode-go": _ok_go(85.0, 85.0, 85.0),  # 0.15
            "ollama": _ok_ollama(300.0, 270.0),       # 0.90
            "commandcode": _ok_cmdcode(50.0, 100.0, 100.0, 500.0, 500.0, 500.0),  # 0.50
            "opendesign": _ok_opendesign(bound=False),
        }

        def spy_read(name: str, **kw):
            read_calls.append(name)
            return readings[name]

        monkeypatch.setattr(oc_usage_api, "read_provider", spy_read)

        # Requesting quick-ds41go-flash joins the pooled group and selects ollama (0.90 > 0.15).
        joined = posture.choose_seat("helper", "[ap:PR5005]", "quick-ds41go-flash", None, None, True, room=room)
        assert joined.agent == "quick-ds41ollama-flash"
        assert joined.pool == "ollama"
        assert len(read_calls) == 4

        # Explicit --model pins opencode-go/deepseek-v4.1-flash with ZERO meter reads and no ladder/rung.
        read_calls.clear()
        pinned = posture.choose_seat(
            "helper", "[ap:PR5005]", None, "opencode-go/deepseek-v4.1-flash", "max", True, room=room
        )
        assert pinned.model == "opencode-go/deepseek-v4.1-flash"
        assert pinned.pool == "go"
        assert pinned.ladder is None and pinned.rung is None and pinned.pool_read is None
        assert read_calls == []
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_go",
    [
        # Missing percent on one window
        _ok_go(None, 10.0, 10.0),  # type: ignore[arg-type]
        # Boolean percent
        _ok_go(True, 10.0, 10.0),  # type: ignore[arg-type]
        # Absent status on 5h, weekly, monthly
        _ok_go(10.0, 10.0, 10.0, statuses={"weekly": "ok", "monthly": "ok"}),
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": "ok", "monthly": "ok"}),
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": "ok", "weekly": "ok"}),
        # Null status on each window
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": None, "weekly": "ok", "monthly": "ok"}),
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": "ok", "weekly": None, "monthly": "ok"}),
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": "ok", "weekly": "ok", "monthly": None}),
        # Unrecognized status string
        _ok_go(10.0, 10.0, 10.0, statuses={"5h": "degraded", "weekly": "ok", "monthly": "ok"}),
        # Missing monthly window altogether
        {
            "ok": True,
            "status": "ok",
            "stale": False,
            "windows": [
                {"id": "5h", "unit": "percent", "limit": 100, "percent_used": 10.0, "remaining": 90.0},
                {"id": "weekly", "unit": "percent", "limit": 100, "percent_used": 10.0, "remaining": 90.0},
            ],
            "provider_data": {"window_statuses": {"5h": "ok", "weekly": "ok", "monthly": "ok"}},
        },
    ],
)
def test_go_missing_percent_or_unrecognised_status_not_known(tmp_path: Path, monkeypatch, bad_go):
    """R5 (iii) Go: missing window, missing/bool percent, or absent/null/unrecognized status is not known."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5006]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)
        readings = {
            "opencode-go": bad_go,
            "ollama": _ok_ollama(300.0, 150.0),
            "commandcode": _ok_cmdcode(50.0, 100.0, 250.0, 500.0, 600.0, 400.0),
            "opendesign": _ok_opendesign(bound=False),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])
        choice = posture.choose_seat("helper", "[ap:PR5006]", None, None, None, True, room=room)
        assert choice.pool == "ollama"
        assert choice.pool_read["pools"]["go"]["standing"] == "not known"
    finally:
        store.close()


@pytest.mark.parametrize(
    "bad_ollama",
    [
        # Null session object in provider_data
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [{"id": "monthly", "unit": "usd", "limit": 300.0, "remaining": 200.0}],
            "provider_data": {"allowance_usd": 300.0, "session": None},
        },
        # Null weekly object in provider_data
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [{"id": "monthly", "unit": "usd", "limit": 300.0, "remaining": 200.0}],
            "provider_data": {"allowance_usd": 300.0, "weekly": None},
        },
        # Boolean where number belongs (True != 1.0)
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [{"id": "monthly", "unit": "usd", "limit": 300.0, "remaining": True}],
            "provider_data": {"allowance_usd": 300.0},
        },
        # Legacy answer reporting session without weekly
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [{"id": "5h", "unit": "percent", "limit": 100, "remaining": 70.0}],
            "provider_data": {},
        },
        # balance_usd above allowance_usd
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [{"id": "monthly", "unit": "usd", "limit": 300.0, "remaining": 350.0}],
            "provider_data": {"allowance_usd": 300.0},
        },
        # remaining_percent > 100
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [
                {"id": "5h", "unit": "percent", "limit": 100, "remaining": 105.0},
                {"id": "weekly", "unit": "percent", "limit": 100, "remaining": 80.0},
            ],
            "provider_data": {},
        },
        # remaining_percent < 0
        {
            "ok": True, "status": "ok", "stale": False,
            "windows": [
                {"id": "5h", "unit": "percent", "limit": 100, "remaining": -1.0},
                {"id": "weekly", "unit": "percent", "limit": 100, "remaining": 80.0},
            ],
            "provider_data": {},
        },
    ],
)
def test_ollama_null_boolean_or_out_of_range_window_not_known(tmp_path: Path, monkeypatch, bad_ollama):
    """R5 (iii) Ollama: null window key, boolean number, unpaired legacy window, or out-of-range values read not known."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5007]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)
        readings = {
            "opencode-go": _ok_go(50.0, 50.0, 50.0),
            "ollama": bad_ollama,
            "commandcode": _ok_cmdcode(70.0, 100.0, 350.0, 500.0, 700.0, 300.0),
            "opendesign": _ok_opendesign(bound=False),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])
        choice = posture.choose_seat("helper", "[ap:PR5007]", None, None, None, True, room=room)
        assert choice.pool == "go"
        assert choice.pool_read["pools"]["ollama"]["standing"] == "not known"
    finally:
        store.close()


@pytest.mark.parametrize("drop_id", ["5h", "weekly", "monthly"])
def test_cmdcode_missing_window_or_monthly_not_known_never_absent(tmp_path: Path, monkeypatch, drop_id):
    """R5 (iii) Command Code: missing 5h, weekly, or monthly (failed summary) is not known, never an absent window."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5008]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)
        bad_cc = _ok_cmdcode(1.0, 100.0, 1.0, 500.0, 1.0, 999.0)
        bad_cc["windows"] = [w for w in bad_cc["windows"] if w["id"] != drop_id]

        readings = {
            "opencode-go": _ok_go(60.0, 60.0, 60.0),
            "ollama": _ok_ollama(300.0, 90.0),
            "commandcode": bad_cc,
            "opendesign": _ok_opendesign(bound=False),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])
        choice = posture.choose_seat("helper", "[ap:PR5008]", None, None, None, True, room=room)
        assert choice.pool == "go"
        assert choice.pool_read["pools"]["cmdcode"]["standing"] == "not known"
        assert drop_id in choice.pool_read["pools"]["cmdcode"]["reason"]
    finally:
        store.close()


def test_opendesign_unknown_funding_or_null_coverage_not_known_wallet_ineligible(tmp_path: Path, monkeypatch):
    """R5 (iii) Open Design: unknown fundingCheck / null modelCovered -> not known; wallet / gateway / ineligible -> ineligible."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5009]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        for label, bad_od, expected_standing in (
            ("unknown_funding_check", _ok_opendesign(bound=True, funding_check="unknown"), "not known"),
            ("null_model_covered", _ok_opendesign(bound=True, model_covered=None), "not known"),
            ("wallet_funding", _ok_opendesign(bound=True, funding="wallet"), "ineligible"),
            ("gateway_funding", _ok_opendesign(bound=True, funding="gateway"), "ineligible"),
            ("not_eligible", _ok_opendesign(bound=True, eligible=False), "ineligible"),
            ("model_not_covered", _ok_opendesign(bound=True, model_covered=False), "ineligible"),
            ("insufficient", _ok_opendesign(bound=True, funding_check="insufficient"), "ineligible"),
        ):
            readings = {
                "opencode-go": _ok_go(50.0, 50.0, 50.0),
                "ollama": _ok_ollama(300.0, 100.0),
                "commandcode": _ok_cmdcode(70.0, 100.0, 350.0, 500.0, 700.0, 300.0),
                "opendesign": bad_od,
            }
            monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])
            choice = posture.choose_seat("helper", "[ap:PR5009]", None, None, None, True, room=room)
            assert choice.pool == "go", label
            assert choice.pool_read["pools"]["opendesign"]["standing"] == expected_standing, label
    finally:
        store.close()


def test_zero_limit_not_known_and_remaining_at_or_below_zero_ineligible(tmp_path: Path, monkeypatch):
    """R5 (iii): Zero/negative limits read not known; remaining <= 0 or rate-limited/exceeded read ineligible."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5010]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        readings = {
            "opencode-go": _ok_go(100.0, 10.0, 10.0),                    # remaining 0 -> ineligible
            "ollama": _ok_ollama(0.0, 0.0),                              # limit 0 -> not known
            "commandcode": _ok_cmdcode(0.0, 0.0, 10.0, 500.0, 10.0, 90.0),  # cap 0 -> not known
            "opendesign": _ok_opendesign(0, 750_000, bound=True),        # remaining 0 -> ineligible
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings[name])
        with pytest.raises(posture.SeatChoiceError) as exc:
            posture.choose_seat("helper", "[ap:PR5010]", None, None, None, True, room=room)
        assert exc.value.code == "ladder_exhausted"
        by_pool = {p["pool"]: p["reason"] for p in exc.value.passed_over}
        assert by_pool["go"] == "pool_exhausted"
        assert by_pool["ollama"] == "not_known"
        assert by_pool["cmdcode"] == "not_known"
        assert by_pool["opendesign"] == "pool_exhausted"

        # Also check Go rate-limited, Command Code exceeded, Ollama balance <= 0, Open Design limit 0.
        readings_2 = {
            "opencode-go": _ok_go(10.0, 10.0, 10.0, statuses={"5h": "rate-limited", "weekly": "ok", "monthly": "ok"}),
            "ollama": _ok_ollama(300.0, 0.0),
            "commandcode": _ok_cmdcode(10.0, 100.0, 10.0, 500.0, 10.0, 90.0, statuses={"5h": "rate-limited", "weekly": "ok"}),
            "opendesign": _ok_opendesign(0, 0, bound=True),
        }
        monkeypatch.setattr(oc_usage_api, "read_provider", lambda name, **kw: readings_2[name])
        with pytest.raises(posture.SeatChoiceError) as exc2:
            posture.choose_seat("helper", "[ap:PR5010]", None, None, None, True, room=room)
        by_pool_2 = {p["pool"]: p["reason"] for p in exc2.value.passed_over}
        assert by_pool_2["go"] == "rate-limited"
        assert by_pool_2["ollama"] == "pool_exhausted"
        assert by_pool_2["cmdcode"] == "exceeded"
        assert by_pool_2["opendesign"] == "not_known"
    finally:
        store.close()


def test_after_refusal_passes_refused_pool_over_and_records_it(tmp_path: Path, monkeypatch):
    """R5 (x): Passing --after-refusal session/pool in refused skips that pool without metering it and records it in pool_read."""
    import oc_usage_api

    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5011]", excluded_families=[])
        _seed_deepseek_group(alloc, actor)

        metered: list[str] = []
        readings = {
            "opencode-go": _ok_go(1.0, 1.0, 1.0),    # would win (0.99) if not refused!
            "ollama": _ok_ollama(300.0, 180.0),      # 0.60
            "commandcode": _ok_cmdcode(50.0, 100.0, 250.0, 500.0, 500.0, 500.0),  # 0.50
            "opendesign": _ok_opendesign(bound=False),
        }

        def spy(name: str, **kw):
            metered.append(name)
            return readings[name]

        monkeypatch.setattr(oc_usage_api, "read_provider", spy)

        choice = posture.choose_seat(
            "helper",
            "[ap:PR5011]",
            None,
            None,
            None,
            True,
            refused=({"pool": "go", "session": "ses_refused_1", "reason": "after_refusal", "error": "429 quota"},),
            room=room,
        )
        assert choice.pool == "ollama"
        assert choice.agent == "quick-ds41ollama-flash"
        assert "opencode-go" not in metered
        assert choice.pool_read["pools"]["go"] == {
            "standing": "refused",
            "reason": "after_refusal",
            "detail": "429 quota",
            "session": "ses_refused_1",
        }
        assert choice.pool_read["after_refusal"] == [
            {"session": "ses_refused_1", "pool": "go", "reason": "after_refusal", "detail": "429 quota"}
        ]
        assert any(
            p["pool"] == "go" and p["reason"] == "after_refusal" and p.get("session") == "ses_refused_1"
            for p in choice.passed_over
        )
    finally:
        store.close()


def test_explicit_ladder_argument_prefers_program_over_global_and_refuses_unknown(tmp_path: Path):
    """C5: explicit ladder= selects by ladder_id or ladder_name (R14 program scope before global) and refuses unknown_ladder."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5020]", excluded_families=[])
        glob_lid = _seed_ladder(
            alloc,
            actor,
            scope_kind="global",
            scope_key="*",
            ladder_name="custom_team",
            roles=["reviewer"],
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-sol61-high"}],
        )
        prog_lid = _seed_ladder(
            alloc,
            actor,
            scope_kind="program",
            scope_key="[ap:PR5020]",
            ladder_name="custom_team",
            roles=["reviewer"],
            rungs=[{"tier": "preferred", "ordinal": 0, "agent": "quick-haiku55-high"}],
        )

        # Named ladder prefers R14 program scope when program is passed, else global scope.
        prog_choice = posture.choose_seat("worker", "[ap:PR5020]", None, None, None, True, ladder="custom_team", room=room)
        assert prog_choice.ladder == prog_lid
        assert prog_choice.rung == "preferred:0"
        assert prog_choice.agent == "quick-haiku55-high"

        glob_choice = posture.choose_seat("worker", None, None, None, None, True, ladder=glob_lid, room=room)
        assert glob_choice.ladder == glob_lid
        assert glob_choice.agent == "quick-sol61-high"

        with pytest.raises(posture.SeatChoiceError) as err:
            posture.choose_seat("worker", None, "quick-haiku55-high", None, None, True, ladder="no_such_ladder", room=room)
        assert err.value.code == "unknown_ladder"
    finally:
        store.close()


def test_freestanding_exclusions_apply_without_program_and_refuse_with_program(tmp_path: Path):
    """C5 + R4: freestanding exclusions filter rungs when program is None and refuse invalid_argument if combined with program."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5021]", excluded_families=[])
        helpers_lid = _seed_ladder(
            alloc,
            actor,
            scope_kind="global",
            scope_key="*",
            ladder_name="helpers",
            roles=["helper"],
            rungs=[
                {"tier": "preferred", "ordinal": 0, "agent": "quick-ds41go-flash"},
                {"tier": "acceptable", "ordinal": 0, "agent": "quick-haiku55-high"},
            ],
        )

        # Combining program + exclusions refuses loudly.
        with pytest.raises(posture.SeatChoiceError) as err:
            posture.choose_seat(
                "helper",
                "[ap:PR5021]",
                None,
                None,
                None,
                True,
                exclusions=["rule:no_chinese"],
                room=room,
            )
        assert err.value.code == "invalid_argument"

        # Programless with freestanding exclusions skips Chinese rung and pins allowed rung.
        choice = posture.choose_seat(
            "helper",
            None,
            None,
            None,
            None,
            True,
            exclusions=["rule:no_chinese"],
            room=room,
        )
        assert choice.agent == "quick-haiku55-high"
        assert choice.model == "anthropic/claude-haiku-5-5"
        assert choice.ladder == helpers_lid
        assert choice.rung == "acceptable:0"
        assert any(p["agent"] == "quick-ds41go-flash" and p["reason"] == "excluded_family" for p in choice.passed_over)

        # Explicit excluded --model with freestanding exclusions refuses not_proved.
        with pytest.raises(posture.SeatChoiceError) as err2:
            posture.choose_seat(
                "helper",
                None,
                None,
                "opencode-go/deepseek-v4.1-flash",
                None,
                True,
                exclusions=["rule:no_chinese"],
                room=room,
            )
        assert err2.value.code == "not_proved"
    finally:
        store.close()


def test_explicit_agent_admitted_directly_when_no_ladder_maps_role(tmp_path: Path):
    """C5: explicit --agent on an unmapped role (e.g. role='base') evaluates directly with ladder=None, rung=None."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:PR5022]", excluded_families=["rule:no_chinese"])
        _seed_policy(store, "[ap:PR5022]", closed_families=["chatgpt"])

        # Allowed explicit agent succeeds with ladder=None, rung=None even with zero ladders seeded.
        ok_choice = posture.choose_seat("base", "[ap:PR5022]", "quick-haiku55-high", None, None, True, room=room)
        assert ok_choice.agent == "quick-haiku55-high"
        assert ok_choice.model == "anthropic/claude-haiku-5-5"
        assert ok_choice.ladder is None
        assert ok_choice.rung is None

        # Without agent (and without model), unmapped role still refuses unmapped_role.
        with pytest.raises(posture.SeatChoiceError) as err_unmapped:
            posture.choose_seat("base", "[ap:PR5022]", None, None, None, True, room=room)
        assert err_unmapped.value.code == "unmapped_role"

        # Disallowed explicit agents refuse by their real refusal code (not unmapped_role).
        with pytest.raises(posture.SeatChoiceError) as err_excl:
            posture.choose_seat("base", "[ap:PR5022]", "quick-ds41go-flash", None, None, True, room=room)
        assert err_excl.value.code == "not_proved"

        with pytest.raises(posture.SeatChoiceError) as err_closed:
            posture.choose_seat("base", "[ap:PR5022]", "quick-sol61-high", None, None, True, room=room)
        assert err_closed.value.code == "pool_closed"

        with pytest.raises(posture.SeatChoiceError) as err_neon:
            posture.choose_seat("base", "[ap:PR5022]", "quick-neon-xhigh", None, None, False, room=room)
        assert err_neon.value.code == "neon_forbidden_for_background"
    finally:
        store.close()


def test_pooled_model_key_reads_declared_pool_model_strictly_with_no_rsplit():
    """packet-r7-pool (Option 1A): strict declared (family, pool_model) grouping across pinned 1214/rolling IDs with zero rsplit fallback."""
    import copy

    catalog = allocator_providers.load_provider_data()
    expected_agents = [
        ("quick-ds41go-flash", "opencode-go/deepseek-v4.1-flash", "go"),
        ("quick-ds41ollama-flash", "ollama-cloud/deepseek-v4.1-flash:1214", "ollama"),
        ("quick-ds41cmdcode-flash", "commandcode/deepseek/deepseek-v4.1-flash", "cmdcode"),
        ("quick-ds41opendesign-flash", "opendesign/deepseek-v4.1-flash-1214", "opendesign"),
    ]
    candidates = []
    for idx, (agent, expected_model, expected_pool) in enumerate(expected_agents):
        ref = posture.model_of_agent(agent)
        assert ref == f"{expected_model}#max"
        assert posture._pooled_model_key(expected_model, catalog) == ("deepseek", "deepseek-v4.1-flash")
        candidates.append({
            "rung_id": f"preferred:{idx}",
            "tier": "preferred",
            "ordinal": idx,
            "agent": agent,
            "model": expected_model,
            "variant": "max",
            "pool": expected_pool,
        })

    # All 4 pinned DeepSeek Flash agents form ONE 4-pool group despite distinct provider suffixes (:1214 / -1214 / rolling).
    assert posture._group_candidates(candidates, catalog=catalog) == [[0, 1, 2, 3]]

    # Non-pooled catalog entries omit pool_model and return None.
    assert posture._pooled_model_key("openrouter/deepseek/deepseek-v4.1-flash-1214", catalog) is None
    assert posture._pooled_model_key("openrouter/deepseek/deepseek-v4.1-flash-1017", catalog) is None
    assert posture._pooled_model_key("opencode-go/deepseek-v4-pro", catalog) is None

    # Removing pool_model from an entry whose rsplit("/", 1)[-1] still matches another rung returns None (zero Option 1B fallback).
    no_pm_catalog = copy.deepcopy(catalog)
    no_pm_catalog["models"]["opencode-go/deepseek-v4.1-flash"].pop("pool_model")
    assert posture._pooled_model_key("opencode-go/deepseek-v4.1-flash", no_pm_catalog) is None
    assert posture._group_candidates(candidates, catalog=no_pm_catalog) == [[0], [1, 2, 3]]

    # Source check: zero rsplit heuristic remains anywhere in scripts/oc_seat_posture.py.
    src = (HERE / "oc_seat_posture.py").read_text(encoding="utf-8")
    assert "rsplit" not in src
