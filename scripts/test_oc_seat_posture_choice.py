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
    store = Store.open(tmp_path / "engine.sqlite3")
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
        assert choice.model == "ollama-cloud/deepseek-v4.1-flash"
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


def test_openrouter_cash_rung_passed_over(tmp_path: Path):
    """OpenRouter cash rungs on a ladder are passed over by exact transport_route equality."""
    store, room, alloc, actor = _make_store(tmp_path)
    try:
        _seed_program(store, "[ap:P00009]", excluded_families=[])
        _seed_ladder(
            alloc,
            actor,
            ladder_name="helpers",
            roles=["helper"],
            rungs=[
                ("preferred", "quick-ds41-flash"),
                ("acceptable", "quick-haiku55-high"),
            ],
        )
        choice = posture.choose_seat("helper", "[ap:P00009]", None, None, None, True, room=room)
        assert choice.agent == "quick-haiku55-high"
        assert choice.passed_over[0]["reason"] == "cash_route_closed"
        assert choice.passed_over[0]["model"] == "openrouter/deepseek/deepseek-v4.1-flash-1017"
    finally:
        store.close()


def test_explicit_openrouter_cash_refused(tmp_path: Path):
    """Both explicit OpenRouter cash --model and explicit OpenRouter cash --agent refuse cash_route_closed."""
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
        with pytest.raises(posture.SeatChoiceError) as model_exc:
            posture.choose_seat(
                "helper",
                "[ap:P00010]",
                None,
                "openrouter/openai/gpt-6.1-sol",
                "xhigh",
                True,
                room=room,
            )
        assert model_exc.value.code == "cash_route_closed"

        with pytest.raises(posture.SeatChoiceError) as agent_exc:
            posture.choose_seat("helper", "[ap:P00010]", "quick-ds41-flash", None, None, True, room=room)
        assert agent_exc.value.code == "cash_route_closed"

        # Programless direct explicit cash also refuses.
        with pytest.raises(posture.SeatChoiceError) as bare_exc:
            posture.choose_seat("helper", None, None, "openrouter/x-ai/grok-4.7", "high", True, room=room)
        assert bare_exc.value.code == "cash_route_closed"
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
