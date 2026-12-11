"""The launch-time posture check for quick seats (oc_seat_posture): a stamp line always, a loud line with the next open
ladder seat when a seat's family reads hot or wall, and never a refusal or a raise (to-do [ap:43O459])."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_seat_posture as sp  # noqa: E402

FAMILIES = {"anthropic": "claude", "openai": "chatgpt", "kimi-code-plan-global": "kimi", "zai-coding-plan": "glm",
            "xai": "grok", "opencode-go": "go"}
LADDERS = {
    "conductor": {"preferred": ["kimi31-max"], "acceptable": ["opus55-xhigh", "sol61-xhigh"], "last_resort": ["grok47"]},
    "implementers": {"preferred": ["sol61-xhigh", "sol61-fast-xhigh"],
                     "acceptable": ["opus55-xhigh", "ghost-seat", "glm53sub-max"], "last_resort": ["grok47sub-high"]},
}
OPEN = {"claude": "on line", "chatgpt": "cold", "kimi": "on line", "glm": "cold", "grok": "cold"}
OPUS, SOL_FAST = "anthropic/claude-opus-5-5#xhigh", "openai/gpt-6.1-sol-fast#xhigh"


@pytest.fixture
def agents(tmp_path):
    d = tmp_path / "agents"
    d.mkdir()
    for name, model in {
        "kimi31-max": "kimi-code-plan-global/k3.1-pro#max", "opus55-xhigh": OPUS, "sol61-xhigh": "openai/gpt-6.1-sol#xhigh",
        "quick-sol61-xhigh": "openai/gpt-6.1-sol#xhigh", "quick-sol61-fast-xhigh": SOL_FAST,
        "grok47": "xai/grok-4.7#xhigh", "glm53sub-max": "zai-coding-plan/glm-5.3#max",
        "quick-glm53sub-max": "zai-coding-plan/glm-5.3#max", "grok47sub-high": "xai/grok-4.7#high",
        "quick-ds41go-flash": "opencode-go/deepseek-v4.1-flash#max",
    }.items():
        (d / f"{name}.md").write_text(f"---\ndescription: x\nmode: subagent\nmodel: {model}\n---\nbody\n", encoding="utf-8")
    return d


def lines(seats, agents, *, bands, ladders=LADDERS, flag="--agent"):
    return sp.posture_lines(seats, flag=flag, bands=bands, at="20:10 UTC", ladders=ladders, families=FAMILIES,
                            agents=agents)


def test_open_families_print_one_stamp_line_and_nothing_else(agents):
    out = lines([("conductor", "Conductor", OPUS), ("implementers", "worker", SOL_FAST)], agents, bands=OPEN)
    assert out == ["🎛️ posture 20:10 UTC · Conductor claude on line · worker chatgpt cold"]


def test_a_wall_conductor_names_the_next_open_conductor_seat_by_model_and_level(agents):
    out = lines([("conductor", "Conductor", OPUS)], agents, bands={**OPEN, "claude": "wall"}, flag="--worker")
    assert out[0] == "🎛️ posture 20:10 UTC · Conductor claude wall"
    assert len(out) == 2 and out[1].startswith("⚠️🎛️ the Conductor's subscription family claude reads WALL")
    assert "sol61-xhigh (--model openai/gpt-6.1-sol --variant xhigh)" in out[1]
    assert "kimi31-max" not in out[1]
    assert "never refuses" in out[1]


def test_quick_conductor_skips_kimi_even_when_it_is_the_only_open_family(agents):
    bands = {**OPEN, "claude": "hot", "chatgpt": "wall", "grok": "wall"}
    out = lines([("conductor", "Conductor", OPUS)], agents, bands=bands)
    assert "no open seat found" in out[1] and "kimi31-max" not in out[1]


def test_explicit_kimi_conductor_is_not_replaced_or_refused_by_posture(agents):
    out = lines([("conductor", "Conductor", "kimi-code-plan-global/k3.1-pro#max")], agents,
                bands={**OPEN, "kimi": "hot"})
    assert out[0] == "🎛️ posture 20:10 UTC · Conductor kimi hot"
    assert "opus55-xhigh" in out[1] and "Starting as asked" in out[1]


def test_a_hot_worker_skips_its_own_family_and_any_other_short_family(agents):
    bands = {**OPEN, "chatgpt": "hot", "claude": "wall"}
    out = lines([("implementers", "worker", SOL_FAST)], agents, bands=bands, flag="--worker")
    # sol61-* (chatgpt, hot) and opus55 (claude, wall) are skipped; ghost-seat has no agent file; GLM is open.
    assert "glm53sub-max (--worker quick-glm53sub-max)" in out[1]
    assert "HOT" in out[1]


def test_a_seat_with_only_a_quick_twin_still_resolves(agents):
    assert sp.seat_model("sol61-fast-xhigh", agents) == SOL_FAST
    assert sp.seat_model("ghost-seat", agents) is None


def test_neon_native_registry_resolves_without_an_installed_agent_and_is_unmetered(agents):
    model = "antigravity/gemini-4-neon#xhigh"
    assert sp.model_of_agent("quick-neon-xhigh", agents) == model
    assert sp.seat_model("neon-xhigh", agents) == model
    families = sp.call_families()
    assert sp.family_of(model, families) == "neon"
    ladders = {"implementers": {"preferred": ["sol61-xhigh", "opus55-xhigh", "neon-xhigh", "glm53sub-max"]}}
    bands = {**OPEN, "claude": "hot", "chatgpt": "wall", "neon": None}
    out = sp.posture_lines([("implementers", "worker", SOL_FAST)], bands=bands, ladders=ladders,
                           families=families, agents=agents)
    assert "neon-xhigh (--agent quick-neon-xhigh)" in out[1]
    assert sp.posture_lines([("implementers", "worker", model)], bands=bands, families=families,
                            agents=agents) == ["🎛️ posture now · worker neon unmetered"]


def test_native_quick_alias_is_never_suggested_as_a_conductor(agents):
    ladders = {"conductor": {"preferred": ["neon-xhigh", "sol61-xhigh"]}}
    assert sp.next_open("conductor", ladders, {"chatgpt": "cold"}, sp.call_families(),
                        short_family="claude", agents=agents) == ("sol61-xhigh", "openai/gpt-6.1-sol#xhigh")


def test_native_helper_fallback_respects_the_program_closed_family(agents):
    ladders = {"helpers": {"preferred": ["neon-xhigh", "sol61-xhigh"]}}
    rung = sp.step_down("quick-missing", {"neon"}, ladders, sp.call_families(), agents=agents)
    assert rung.agent == "quick-sol61-xhigh"
    assert "neon-xhigh (neon closed)" in rung.passed


def test_no_open_seat_and_unreadable_ladders_are_said_plainly(agents):
    shut = {f: "wall" for f in ("claude", "chatgpt", "kimi", "glm", "grok")}
    out = lines([("conductor", "Conductor", OPUS)], agents, bands=shut)
    assert "no open seat found on the conductor ladder" in out[1]
    out = sp.posture_lines([("conductor", "Conductor", OPUS)], bands=shut, at="t", ladders={}, families=FAMILIES,
                           agents=agents)
    assert "is unreadable" in out[1]


# ---------------------------------------------------------------------------------------------- the program's closures
# [ap:9DRRZU]: the warning never recommends a family closed for the program, and names the seat's own closed family.

def closure(*families, where="ConductorState [ap:ST]"):
    return sp.Closure({family: [where] for family in families})


def test_next_open_skips_a_family_closed_for_the_program(agents):
    bands = {**OPEN, "chatgpt": "hot"}
    pick = sp.next_open("implementers", LADDERS, bands, FAMILIES, short_family="chatgpt", agents=agents,
                        closed={"claude"})
    assert pick[0] == "glm53sub-max"
    assert sp.next_open("implementers", LADDERS, bands, FAMILIES, short_family="chatgpt", agents=agents,
                        closed={"claude", "glm", "grok"}) is None


def test_a_hot_worker_names_the_next_rung_that_is_not_closed_or_says_none_was_found(agents):
    seat, bands = [("implementers", "worker", SOL_FAST)], {**OPEN, "chatgpt": "hot"}
    out = sp.posture_lines(seat, bands=bands, at="20:10 UTC", ladders=LADDERS, families=FAMILIES, agents=agents,
                           closure=closure("claude"))
    assert "reads HOT" in out[1] and "is glm53sub-max (--agent quick-glm53sub-max)" in out[1]
    assert "opus55" not in out[1]
    out = sp.posture_lines(seat, bands=bands, at="20:10 UTC", ladders=LADDERS, families=FAMILIES, agents=agents,
                           closure=closure("claude", "glm", "grok"))
    assert ("no open seat found on the implementers ladder [ap:UM3CSW] (closed for this program: claude, glm, grok)"
            in out[1])


def test_the_incident_go_and_neon_closed_never_names_quick_neon_xhigh(agents):
    """[ap:DP6Z2M] item 3: a Go worker read WALL, and its warning named quick-neon-xhigh during Dan's Neon hold."""
    families = sp.call_families()
    ladders = {"implementers": {"preferred": ["sol61-xhigh"],
                                "acceptable": ["opus55-xhigh", "neon-xhigh", "glm53sub-max"]}}
    bands = {**OPEN, "go": "wall", "claude": "hot", "chatgpt": "hot", "neon": None}
    seat = [("implementers", "worker", "opencode-go/deepseek-v4.1-flash#max")]
    unbound = sp.posture_lines(seat, bands=bands, at="14:58 UTC", ladders=ladders, families=families, agents=agents)
    assert "is neon-xhigh (--agent quick-neon-xhigh)" in unbound[1]          # the hazard, given no closures
    out = sp.posture_lines(seat, bands=bands, at="14:58 UTC", ladders=ladders, families=families, agents=agents,
                           closure=closure("go", "neon"))
    assert "neon" not in " ".join(out)
    assert out[1].startswith("⚠️🎛️ the worker's subscription family go is CLOSED for this program "
                             "(ConductorState [ap:ST]) and reads WALL: ")
    assert "is glm53sub-max (--agent quick-glm53sub-max)" in out[1]


@pytest.mark.parametrize("band", ["cold", "on line", "hot", None])
def test_a_closed_seat_family_is_named_with_where_it_was_read_whatever_its_band(agents, band):
    out = sp.posture_lines([("implementers", "worker", OPUS)], bands={**OPEN, "claude": band}, at="20:10 UTC",
                           ladders=LADDERS, families=FAMILIES, agents=agents,
                           closure=closure("claude", where="the allocator's look"))
    assert len(out) == 2
    assert out[1].startswith("⚠️🎛️ the worker's subscription family claude is CLOSED for this program "
                             "(the allocator's look)")
    assert ("and reads HOT" in out[1]) == (band == "hot")
    assert "the next open seat on the implementers ladder [ap:UM3CSW] is sol61-xhigh (--agent quick-sol61-xhigh)" in out[1]
    assert "Starting as asked" in out[1]


def test_an_unreadable_posture_still_names_a_closed_seat_family(agents, monkeypatch):
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(sp, "read_bands", lambda: (None, None, "no reading within 25 s"))
    out = sp.posture_lines([("implementers", "worker", OPUS)], ladders=LADDERS, families=FAMILIES, agents=agents,
                           closure=closure("claude"))
    assert out[0].startswith("🎛️ posture unreadable (no reading within 25 s)") and len(out) == 2
    assert out[1].startswith("⚠️🎛️ the worker's subscription family claude is CLOSED for this program "
                             "(ConductorState [ap:ST]): the next open seat on the implementers ladder")


def test_an_unmetered_or_unknown_family_never_warns(agents):
    out = lines([("implementers", "worker", "opencode-go/deepseek-v4.1-flash#max"),
                 ("implementers", "helper", "mystery/model")], agents, bands=OPEN)
    assert out == ["🎛️ posture 20:10 UTC · worker go unmetered · helper family unknown"]


def test_an_unreadable_posture_is_one_line_and_the_launch_goes_on(agents, monkeypatch):
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    monkeypatch.setattr(sp, "read_bands", lambda: (None, None, "no reading within 25 s"))
    out = sp.posture_lines([("conductor", "Conductor", OPUS)], families=FAMILIES, agents=agents)
    assert out == ["🎛️ posture unreadable (no reading within 25 s): seats not checked against the allocator's bands. "
                   "Read `oc.sh posture` yourself if Claude or ChatGPT may be short."]


def test_a_failure_inside_the_check_never_raises(agents, monkeypatch):
    def boom(*_a, **_k):
        raise RuntimeError("bad ladder")
    monkeypatch.setattr(sp, "next_open", boom)
    out = lines([("conductor", "Conductor", OPUS)], agents, bands={**OPEN, "claude": "hot"})
    assert out == ["🎛️ posture check failed (bad ladder): seats not checked."]


def test_the_suite_switch_skips_the_live_check(agents):
    # conftest sets OC_SEAT_POSTURE=off: no quick launch under test reads the live usage database.
    assert sp.disabled()
    assert sp.posture_lines([("conductor", "Conductor", OPUS)], families=FAMILIES, agents=agents) == []


def test_read_bands_takes_each_familys_band_from_the_posture_json(tmp_path, monkeypatch):
    fake = tmp_path / "posture.py"
    report = {"at": "2026-11-18T20:10:00Z", "families": [{"family": "claude", "band": "hot"},
                                                         {"family": "chatgpt", "band": "cold"}]}
    fake.write_text(f"import json, sys\nassert '--no-view' in sys.argv and '--json' in sys.argv\n"
                    f"print(json.dumps({json.dumps(report)!s}))\n", encoding="utf-8")
    monkeypatch.setattr(sp, "POSTURE", fake)
    bands, at, why = sp.read_bands()
    assert (bands, at, why) == ({"claude": "hot", "chatgpt": "cold"}, "20:10 UTC", None)
    fake.write_text("import sys\nsys.stderr.write('database is locked\\n')\nsys.exit(3)\n", encoding="utf-8")
    assert sp.read_bands() == (None, None, "database is locked")


def seed_ladders(ladders, *, roles=(), no_chinese=0, scope_kind="global", scope_key="*"):
    """Write one typed ladder generation into this test's own engine store (conftest's OC_ENGINE_DIR).

    `roles` is one list for every ladder, or a mapping from a ladder's name to its own roles."""
    from engine.alloc import Allocator
    from engine.store import Store

    store = Store.open()
    try:
        writer = Allocator(store)
        for name, tiers in ladders.items():
            ladder_id = f"{scope_kind}:{scope_key}:{name}"
            own_roles = list(roles.get(name) or ()) if isinstance(roles, dict) else list(roles)
            rows = []
            for tier, seats in tiers.items():
                if tier == "company_facing":
                    continue
                listed = [seats] if isinstance(seats, str) else list(seats)
                rows += [{"ladder_id": ladder_id, "tier": tier, "ordinal": ordinal, "agent": seat}
                         for ordinal, seat in enumerate(listed)]
            for ordinal, seat in enumerate(tiers.get("company_facing") or ()):
                rows.append({"ladder_id": ladder_id, "tier": "company_facing", "ordinal": ordinal, "agent": seat})
            writer.create_ladder(row={"ladder_id": ladder_id, "scope_kind": scope_kind, "scope_key": scope_key,
                                      "ladder_name": name, "roles_json": own_roles, "enabled": 1,
                                      "no_chinese": no_chinese, "source": "dan", "updated_by": "fixture"},
                                 rungs=rows)
    finally:
        store.close()


def test_the_typed_ladders_are_the_only_source_and_a_cached_copy_is_never_read(tmp_path, monkeypatch):
    state = tmp_path / "allocator"
    state.mkdir()
    (state / "statements.json").write_text(json.dumps({"ladders": {"handle": "[ap:UM3CSW]",
                                                                   "block": {"seat_ladders": LADDERS}}}), encoding="utf-8")
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(state))
    assert sp.read_ladders() == (None, "engine.sqlite3")     # an absent engine store, and no cached copy
    assert sp.read_ladder_policy() == (None, "engine.sqlite3")
    seed_ladders(LADDERS)
    ladders, source = sp.read_ladders()
    assert source == "engine.sqlite3" and ladders == {
        name: {"ladder_name": name, "roles": [], "no_chinese": 0,
               "preferred": tiers.get("preferred") or [], "acceptable": tiers.get("acceptable") or [],
               "last_resort": tiers.get("last_resort") or [], "company_facing": []}
        for name, tiers in LADDERS.items()}


def test_closure_reads_real_room_policy_and_ignores_malformed_legacy(tmp_path, monkeypatch):
    from engine.alloc import Allocator
    from engine.room import Room
    from engine.store import Store
    store = Store.memory()
    writer = Allocator(store)
    writer.set_policy("[ap:PROG01]", source="seed", updated_by="fixture", closed_families=["go"],
                      role_seats={"worker": "sol61-xhigh"}, lines_cap=2)
    path = store.backup(tmp_path / "allocator.db")
    monkeypatch.setattr(Room, "open", classmethod(lambda cls: cls(Store.reader(path))))
    monkeypatch.setattr(sp, "neon_validation_closed", lambda: None)
    # A legacy look may be malformed and cannot affect this SQLite-only reader.
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    (tmp_path / "state.json").write_text("not JSON")
    answer = sp.closed_families("[ap:PROG01]")
    assert answer.families == frozenset({"go"}) and answer.where == {"go": ["policy"]}
    assert answer.seats == {"worker": "sol61-xhigh"} and answer.lines_cap == 2
    assert answer.warning is None


def test_closure_unreadable_engine_refuses_instead_of_empty_fallback(monkeypatch):
    from engine.room import Room
    monkeypatch.setattr(Room, "open", classmethod(
        lambda cls: (_ for _ in ()).throw(OSError("fixture unreadable"))))
    with pytest.raises(RuntimeError, match="allocator authority unreadable"):
        sp.closed_families("[ap:PROG01]")


STANDING = {"allocator_agent": {"preferred": ["opus55-max", "fable52-max"],
                                "acceptable": "kimi31-max", "last_resort": ["sol62-high"]}}


@pytest.fixture
def standing_agents(tmp_path):
    for name, model in {
        "opus55-max": "anthropic/claude-opus-5-5#max",
        "fable52-max": "anthropic/claude-fable-5-2#max",
        "kimi31-max": "kimi-code-plan-global/k3.1-pro#max",
        "sol62-high": "openai/gpt-6.2-sol#high",
        "unmetered": "unknown/model",
    }.items():
        (tmp_path / f"quick-{name}.md").write_text(f"model: {model}\n", encoding="utf-8")
    return tmp_path


@pytest.mark.parametrize("claude,kimi,gpt,expected,detail", [
    ("on line", "cold", "cold", "opus55-max", "claude on line"),
    ("hot", "on line", "cold", "kimi31-max", "fable52-max (claude hot)"),
    ("wall", "hot", "cold", "sol62-high", "kimi31-max (kimi hot)"),
    ("wall", "hot", "hot", "kimi31-max", "no cooler rung"),
    ("wall", "wall", "wall", "opus55-max", "every usable rung is at its wall"),
    (None, "cold", "cold", "opus55-max", "no band reading"),
])
def test_standing_tiers_and_fallbacks(standing_agents, claude, kimi, gpt, expected, detail):
    pick = sp.pick_standing("allocator_agent", STANDING, {"claude": claude, "kimi": kimi, "chatgpt": gpt},
                            FAMILIES, agents=standing_agents)
    assert pick.agent == f"quick-{expected}"
    assert detail in pick.detail


def test_standing_skips_unlaunchable_rungs_and_uses_the_quick_wrappers_provider(standing_agents):
    (standing_agents / "cast-only.md").write_text("model: anthropic/cast-only#high\n", encoding="utf-8")
    (standing_agents / "sol62-high.md").write_text("model: unknown/other#high\n", encoding="utf-8")
    ladders = {"inbox_agent": {"preferred": ["missing", "cast-only", "unmetered", "quick-sol62-high"]}}
    pick = sp.pick_standing("inbox_agent", ladders, {"chatgpt": "cold"}, FAMILIES, agents=standing_agents)
    assert pick.agent == "quick-sol62-high"
    assert pick.detail == ("chatgpt cold · skipped: missing (no readable quick agent file), "
                            "cast-only (no readable quick agent file), unmetered (family unknown)")


@pytest.mark.parametrize("role", ["inbox_agent", "inbox"])
def test_standing_inbox_skips_the_neon_rung_whatever_the_host_capability(standing_agents, role):
    ladders = {role: {"preferred": ["neon-xhigh", "sol62-high"]}}
    pick = sp.pick_standing(role, ladders, {"chatgpt": "cold"}, sp.call_families(),
                            agents=standing_agents, native_standing=lambda: (True, ""))
    assert pick.agent == "quick-sol62-high"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in pick.detail


@pytest.mark.parametrize("role", ["allocator_agent", "allocator"])
@pytest.mark.parametrize("native_standing", [
    lambda: (True, ""),
    lambda: (False, "Antigravity host does not advertise antigravity_send_only_if_idle"),
    None,   # the real probe: conftest's nonexistent OC_CLAUDE_HOST_SOCKET is unreachable
])
def test_standing_roles_never_pick_neon_whatever_the_host_capability(standing_agents, role, native_standing):
    """Dan's 12-07 instruction replaces the capability gate: Neon is never a standing seat."""
    ladders = {role: {"preferred": ["neon-xhigh", "sol62-high"]}}
    pick = sp.pick_standing(role, ladders, {"chatgpt": "cold"}, sp.call_families(),
                            agents=standing_agents, native_standing=native_standing)
    assert pick.agent == "quick-sol62-high"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in pick.detail


@pytest.mark.parametrize("role", ["allocator_agent", "allocator", "inbox_agent"])
def test_standing_keeps_kimi_alive(standing_agents, role):
    """Kimi and every other non-Neon route remain allowed on every standing role."""
    ladders = {role: {"preferred": ["neon-xhigh", "kimi31-max"]}}
    pick = sp.pick_standing(role, ladders, {"kimi": "cold"}, sp.call_families(), agents=standing_agents)
    assert pick.agent == "quick-kimi31-max"
    assert "kimi cold" in pick.detail
    assert "neon-xhigh (Neon forbidden for standing or background work)" in pick.detail


@pytest.mark.parametrize("reading,ladder_read,warning", [
    ((None, None, "database is locked"), None, "posture unreadable"),
    (({"grok": "hot"}, "14:19 UTC", None), (None, sp.LADDERS_PAGE), "no usable rungs"),
    (({"grok": "hot"}, "14:19 UTC", None), ({"inbox_agent": {"preferred": {"wrong": "shape"}}}, sp.LADDERS_PAGE),
     "not a seat list"),
])
def test_standing_read_failure_warns_and_keeps_the_old_default(monkeypatch, reading, ladder_read, warning):
    monkeypatch.delenv("OC_SEAT_POSTURE", raising=False)
    pick = sp.standing_seat("inbox_agent", "quick-grok47sub-high", reading=reading, ladder_read=ladder_read)
    assert pick.agent == "quick-grok47sub-high" and warning in pick.detail
    assert len(pick.detail.splitlines()) == 1 and "⚠️" in pick.detail


def test_read_ladder_policy_reads_the_typed_rows_with_their_roles_and_company_order():
    seed_ladders({"implementers": {"preferred": ["sol62-high"]},
                  "inbox_agent": {"preferred": ["grok47sub-high"],
                                  "acceptable": ["glm53sub-max", "ds41go-flash"],
                                  "last_resort": ["sol62-high"]},
                  "allocator_agent": {"preferred": ["opus55-max", "fable52-max"],
                                      "acceptable": ["kimi31-max"], "last_resort": ["sol62-high"]}},
                 roles={"implementers": ["implementer"],
                        "inbox_agent": ["inbox agent"],
                        "allocator_agent": ["allocator agent"]})
    policy, source = sp.read_ladder_policy()
    assert source == "engine.sqlite3"
    assert policy["ladders"]["implementers"]["preferred"] == ["sol62-high"]
    assert policy["ladders"]["allocator_agent"]["preferred"] == ["opus55-max", "fable52-max"]
    assert policy["ladders"]["inbox_agent"]["acceptable"] == ["glm53sub-max", "ds41go-flash"]
    assert policy["roles"]["implementer"] == "implementers"
    assert policy["roles"]["inbox agent"] == "inbox_agent"
    assert policy["no_chinese"] and not policy["cash_routes"]


# ---------------------------------------------------------------------------------------------- OpenRouter cash skip
# [ap:RV65GY] (b): OpenRouter has no posture band and is NOT open unless named in rules.cash_routes (with standing cash
# not zeroed) or named on the program's line in force.

def test_followup_openrouter_warning_says_no_open_seat_when_no_cash_named(agents):
    (agents / "quick-glm53-openrouter-prime.md").write_text(
        "---\nmodel: openrouter/z-ai/glm-5.3-prime\n---\n", encoding="utf-8")
    (agents / "quick-qwen3-max.md").write_text(
        "---\nmodel: openrouter/qwen/qwen3.8-max-0902#xhigh\n---\n", encoding="utf-8")
    families = sp.call_families()
    ladders = {"implementers": {
        "preferred": ["sol61-xhigh"],
        "acceptable": ["opus55-xhigh", "neon-xhigh", "glm53sub-max", "glm53-openrouter-prime", "qwen3-max"],
    }}
    bands = {**OPEN, "claude": "hot", "chatgpt": "hot", "glm": "wall", "neon": None}
    seat = [("implementers", "worker", OPUS)]
    # Every banded rung above OpenRouter is short or closed, and no cash is named: never suggest glm53-openrouter-prime.
    out = sp.posture_lines(seat, bands=bands, at="16:35 UTC", ladders=ladders, families=families, agents=agents,
                           closure=closure("neon"))
    assert "no open seat found on the implementers ladder" in out[1]
    assert "glm53-openrouter-prime" not in out[1] and "qwen3-max" not in out[1]

    # Live [ap:UM3CSW] shape: rules.cash_routes lists the seats, but pools.openrouter_dollars_a_day is 0 -> still not open.
    live_block = {
        "seat_ladders": ladders,
        "rules": {"cash_routes": ["glm53-openrouter-prime", "qwen3-max"]},
        "pools": {"openrouter_dollars_a_day": 0},
    }
    out_zero = sp.posture_lines(seat, bands=bands, at="16:35 UTC", ladders=live_block, families=families, agents=agents,
                                closure=closure("neon"))
    assert "no open seat found on the implementers ladder" in out_zero[1]
    assert "glm53-openrouter-prime" not in out_zero[1]


def test_followup_openrouter_allowed_when_named_in_cash_routes_or_program_line(agents):
    (agents / "quick-glm53-openrouter-prime.md").write_text(
        "---\nmodel: openrouter/z-ai/glm-5.3-prime\n---\n", encoding="utf-8")
    (agents / "quick-qwen3-max.md").write_text(
        "---\nmodel: openrouter/qwen/qwen3.8-max-0902#xhigh\n---\n", encoding="utf-8")
    families = sp.call_families()
    ladders = {"implementers": {
        "preferred": ["sol61-xhigh"],
        "acceptable": ["opus55-xhigh", "neon-xhigh", "glm53sub-max", "glm53-openrouter-prime", "qwen3-max"],
    }}
    bands = {**OPEN, "claude": "hot", "chatgpt": "hot", "glm": "wall", "neon": None}
    seat = [("implementers", "worker", OPUS)]

    # 1. Named in allocator rules.cash_routes (with standing cash open): glm53-openrouter-prime is open.
    out_rule = sp.posture_lines(seat, bands=bands, at="16:35 UTC", ladders=ladders, families=families, agents=agents,
                                closure=closure("neon"), cash_routes={"glm53-openrouter-prime"})
    assert "is glm53-openrouter-prime (--agent quick-glm53-openrouter-prime)" in out_rule[1]

    # 2. Named in the program's line in force (even when standing cash is 0): glm53-openrouter-prime is open.
    program_cash = sp.Closure({"neon": ["ConductorState [ap:ST]"]}, seats={"implementer": "glm53-openrouter-prime"})
    out_line = sp.posture_lines(seat, bands=bands, at="16:35 UTC", ladders=ladders, families=families, agents=agents,
                                closure=program_cash)
    assert "is glm53-openrouter-prime (--agent quick-glm53-openrouter-prime)" in out_line[1]

    # 3. step_down skips OpenRouter by default and lands there only when cash_routes allows it.
    assert sp.step_down("quick-glm53sub-max", {"glm", "claude", "chatgpt", "neon"}, ladders, families,
                        agents=agents, ladder_name="implementers") is None
    rung = sp.step_down("quick-glm53sub-max", {"glm", "claude", "chatgpt", "neon"}, ladders, families,
                        agents=agents, ladder_name="implementers", cash_routes={"glm53-openrouter-prime"})
    assert rung is not None and rung.agent == "quick-glm53-openrouter-prime"


def test_followup_step_down_company_facing_enforces_no_chinese_without_subblock(agents):
    """Contract line 3: company-facing ladders without a company_facing: sub-block still exclude RULES['no_chinese']."""
    families = sp.call_families()
    ladders = {"implementers": {
        "preferred": ["sol61-xhigh"],
        "acceptable": ["opus55-xhigh", "glm53sub-max"],
        "last_resort": ["grok47sub-high"],
    }}
    (agents / "quick-grok47sub-high.md").write_text("---\nmodel: xai/grok-4.7#high\n---\n", encoding="utf-8")
    rung = sp.step_down("quick-opus55-xhigh", {"claude", "chatgpt"}, ladders, families,
                        company_facing=True, agents=agents, ladder_name="implementers")
    assert rung is not None and rung.agent == "quick-grok47sub-high"
    assert any("glm53sub-max" in p and "company-facing" in p for p in rung.passed)


@pytest.mark.parametrize("ladder", [
    "wallclock_optimizers", "inbox_agent", "allocator_agent", "boom_gatherers", "boom_answerers",
])
def test_step_down_skips_neon_for_standing_and_background_ladders_even_when_named_first(agents, ladder):
    """Desk-399: a cached or edited ladder naming Neon first still yields the open non-Neon rung for refused roles,
    and returns None when no non-Neon rung is open."""
    (agents / "quick-opus55-xhigh.md").write_text(f"---\nmodel: {OPUS}\n---\n", encoding="utf-8")
    families = sp.call_families()
    ladders = {ladder: {"preferred": ["neon-xhigh", "opus55-xhigh"]}}
    rung = sp.step_down("quick-sol61-xhigh", {"chatgpt"}, ladders, families,
                        agents=agents, ladder_name=ladder)
    assert rung is not None and rung.agent == "quick-opus55-xhigh"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in rung.passed
    assert sp.step_down("quick-sol61-xhigh", {"chatgpt", "claude"}, ladders, families,
                        agents=agents, ladder_name=ladder) is None


@pytest.mark.parametrize("ladder", [
    "wallclock_optimizers", "inbox_agent", "allocator_agent", "boom_gatherers", "boom_answerers",
])
def test_next_open_and_posture_lines_skip_neon_for_standing_and_background_ladders(agents, ladder):
    (agents / "quick-opus55-xhigh.md").write_text(f"---\nmodel: {OPUS}\n---\n", encoding="utf-8")
    families = sp.call_families()
    ladders = {ladder: {"preferred": ["neon-xhigh", "opus55-xhigh"]}}
    bands = {**OPEN, "chatgpt": "hot", "claude": "cold", "neon": None}
    assert sp.next_open(ladder, ladders, bands, families, short_family="chatgpt",
                        agents=agents) == ("opus55-xhigh", OPUS)
    out = sp.posture_lines([(ladder, "worker", SOL_FAST)], bands=bands, at="20:10 UTC",
                           ladders=ladders, families=families, agents=agents)
    assert "is opus55-xhigh (--agent quick-opus55-xhigh)" in out[1] and "neon-xhigh" not in out[1]
    shut = {**bands, "claude": "hot"}
    assert sp.next_open(ladder, ladders, shut, families, short_family="chatgpt", agents=agents) is None
    out_shut = sp.posture_lines([(ladder, "worker", SOL_FAST)], bands=shut, at="20:10 UTC",
                                ladders=ladders, families=families, agents=agents)
    assert f"no open seat found on the {ladder} ladder" in out_shut[1] and "neon-xhigh" not in out_shut[1]


@pytest.mark.parametrize("ladder", ["implementers", "spec_authors", "deciding", "helpers"])
def test_ordinary_worker_ladders_keep_neon_in_step_down_and_next_open(agents, ladder):
    (agents / "quick-opus55-xhigh.md").write_text(f"---\nmodel: {OPUS}\n---\n", encoding="utf-8")
    families = sp.call_families()
    ladders = {ladder: {"preferred": ["neon-xhigh", "opus55-xhigh"]}}
    rung = sp.step_down("quick-sol61-xhigh", {"chatgpt"}, ladders, families,
                        agents=agents, ladder_name=ladder)
    assert rung is not None and rung.agent == "quick-neon-xhigh"
    pick = sp.next_open(ladder, ladders, {**OPEN, "chatgpt": "hot", "neon": None}, families,
                        short_family="chatgpt", agents=agents)
    assert pick is not None and pick[0] == "neon-xhigh"


def test_step_down_forbid_neon_flag_skips_neon_on_helpers_ladder(agents):
    """Desk-399 follow-up: forbid_neon=True lets a background parent's helper skip Neon on the shared helpers ladder."""
    families = sp.call_families()
    ladders = {"helpers": {"preferred": ["ds41go-flash", "neon-xhigh", "sol61-xhigh"]}}
    rung = sp.step_down("quick-ds41go-flash", {"go"}, ladders, families, agents=agents, forbid_neon=True)
    assert rung is not None and rung.agent == "quick-sol61-xhigh"
    assert "neon-xhigh (Neon forbidden for standing or background work)" in rung.passed
    assert sp.step_down("quick-ds41go-flash", {"go", "chatgpt"}, ladders, families,
                        agents=agents, forbid_neon=True) is None
    ordinary = sp.step_down("quick-ds41go-flash", {"go"}, ladders, families, agents=agents)
    assert ordinary is not None and ordinary.agent == "quick-neon-xhigh"
