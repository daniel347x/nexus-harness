"""The ordinal compiler, with names and page data rather than coded ladders."""
import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest


def test_integration4_solver_budget_is_five_minutes():
    import oc_allocator_compile
    assert oc_allocator_compile.LANGUAGE["defaults"]["solve_seconds"] == 600
import yaml

import oc_allocator_compile as compile


@pytest.fixture
def agents(tmp_path, monkeypatch):
    directory = tmp_path / "agents"
    directory.mkdir()
    for name, ref in {
        "sol": "openai/gpt-test@max", "opus": "anthropic/claude-test@max",
        "quick-ds": "opencode-go/deepseek-test@max", "glm": "zai-coding-plan/glm-test@max",
        "grok": "xai/grok-test@high", "sol-cash": "openrouter/gpt-test@max",
    }.items():
        (directory / f"{name}.md").write_text(f"---\nmodel: {ref.replace('@', '#')}\n---\n", encoding="utf-8")
    monkeypatch.setattr(compile, "_ledger_settings", lambda: {"ledger:go": {"providers": ["opencode-go"]}})
    return directory


@pytest.fixture
def statements():
    return {
        "schema": "allocator-statements/1", "read_at": 1234,
        "ladders": {"block": {
            "seat_ladders": {
                "builders": {"preferred": ["sol"], "acceptable": ["glm"], "last_resort": ["grok"]},
                "judges": {"preferred": ["opus"]},
            },
            "roles": {"implementer": "builders", "repair leg": "builders", "adjudicator": "judges"},
            "groups": {"audits": ["judges"]},
            "rules": {"deciding_ladders": ["judges"], "implementers": "This is text, not a fourth rule."},
            "audit_levels": {"preferred": "thorough", "acceptable": "standard", "last_resort": "light"},
        }},
        "queue": {"entries": [{"program": "[ap:P]", "words": "fixture"}]},
        "programs": {"[ap:P]": {
            "policy": {"care": "flexible"}, "company_facing": False,
            "cast": [{"role": "implementer", "agent": "sol"}, {"role": "adjudicator", "agent": "opus"}],
        }},
    }


def run(statements, agents):
    return compile.compile_programs(statements, {}, str(agents))


def seats(program, ladder="builders"):
    return [row["seat"] for row in program["ladders"][ladder]["seats"]]


@pytest.mark.parametrize("effort", ["xhigh", "high"])
def test_native_levels_resolve_independently_in_both_launch_modes(agents, effort):
    catalog = compile.SeatCatalog(agents)
    alias = f"quick-neon-{effort}"
    declared = {"agent": alias, "seat": f"gemini-4-neon@{effort}",
                "model": "antigravity/gemini-4-neon", "pool": "neon", "launch": ["quick", "conductor"]}
    for name in (alias, f"neon-{effort}", f"gemini-4-neon@{effort}"):
        assert catalog.resolve(name) == [declared]
        for mode in ("quick", "conductor"):
            assert catalog.resolve(name, launch=mode) == [{**declared, "launch": mode}]


def test_provider_families_name_each_native_model_once_however_many_aliases_it_has(agents, monkeypatch):
    """Unit 2 Neon `high`: quick-neon-xhigh and quick-neon-high are two aliases of one model. Its family prefix is
    listed once in provider_families and in the catalog table (it was appended once per alias)."""
    import oc_allocator
    import oc_backend

    def neon(*efforts):
        return {f"quick-neon-{effort}": {"backend": "antigravity", "model": "gemini-4-neon", "effort": effort,
                                         "family": "neon"} for effort in efforts}

    monkeypatch.setattr(oc_backend, "native_quick_workers", lambda: neon("xhigh"))
    one_alias = oc_allocator.provider_families()
    monkeypatch.setattr(oc_backend, "native_quick_workers", lambda: neon("xhigh", "high"))
    two_aliases = oc_allocator.provider_families()
    assert two_aliases == one_alias                      # a second alias of one model adds nothing
    assert two_aliases["neon"].count("antigravity/gemini-4-neon") == 1
    assert all(len(prefixes) == len(set(prefixes)) for prefixes in two_aliases.values())
    table = compile.SeatCatalog(agents).table
    assert table.count(("antigravity/gemini-4-neon", "neon")) == 1 and len(table) == len(set(table))


def test_native_alias_compiles_conductor_and_quick_launch_modes(statements, agents):
    import oc_backend

    catalog = compile.SeatCatalog(agents)
    assert catalog.agents.model("quick-neon-xhigh", "test") == "antigravity/gemini-4-neon"
    assert ("antigravity/gemini-4-neon", "neon") in catalog.table
    declared = {"agent": "quick-neon-xhigh", "seat": "gemini-4-neon@xhigh",
                "model": "antigravity/gemini-4-neon", "pool": "neon", "launch": ["quick", "conductor"]}
    assert catalog.resolve("neon-xhigh") == [declared]
    assert catalog.resolve("quick-neon-xhigh") == [declared]
    assert catalog.resolve("gemini-4-neon@xhigh") == [declared]
    # Mutating a returned launch list must not corrupt the catalog cache.
    catalog.resolve("neon-xhigh")[0]["launch"].append("mutated")
    assert catalog.resolve("neon-xhigh") == [declared]

    conductor_route = {**declared, "launch": "conductor"}
    quick_route = {**declared, "launch": "quick"}
    assert catalog.resolve("neon-xhigh", launch="conductor") == [conductor_route]
    assert catalog.resolve("quick-neon-xhigh", launch="conductor") == [conductor_route]
    assert catalog.resolve("gemini-4-neon@xhigh", launch="conductor") == [conductor_route]
    assert catalog.resolve("neon-xhigh", launch="quick") == [quick_route]
    assert catalog.resolve("quick-neon-xhigh", launch="quick") == [quick_route]
    # The Conductor route's model and effort match oc_backend's Antigravity Conductor path.
    model_id, effort = conductor_route["seat"].split("@", 1)
    assert oc_backend.backend_for(conductor_route["model"]) == "antigravity"
    assert oc_backend.agy_launch_choice(conductor_route["model"], effort) == {
        "model": model_id, "effort": effort, "variant": effort,
        "agent": conductor_route["agent"], "model_ref": f"{conductor_route['model']}#{effort}",
    }

    # Quick/non-Conductor ladders and strict implementer casts stay launch: quick (unchanged).
    statements["ladders"]["block"]["seat_ladders"]["builders"]["acceptable"] = ["neon-xhigh", "glm"]
    statements["ladders"]["block"]["seat_ladders"]["conductor"] = {
        "preferred": ["opus"], "acceptable": ["sol"], "last_resort": ["grok", "neon-xhigh"],
    }
    statements["ladders"]["block"]["roles"]["Conductor"] = "conductor"
    statements["programs"]["[ap:P]"]["company_facing"] = True
    statements["programs"]["[ap:P]"]["policy"]["care"] = "open"
    result = run(statements, agents)
    assert not result["unresolved"]
    prog = result["programs"][0]
    neon_quick = next(r for r in prog["ladders"]["builders"]["seats"] if r["seat"] == "gemini-4-neon@xhigh")
    assert neon_quick["family"] == "gemini"
    assert neon_quick["routes"] == [{"agent": "quick-neon-xhigh", "pool": "neon", "launch": "quick"}]
    # Conductor ladder compiles neon-xhigh to launch: conductor (including under company_facing).
    neon_conductor = next(r for r in prog["ladders"]["conductor"]["seats"] if r["seat"] == "gemini-4-neon@xhigh")
    assert neon_conductor["family"] == "gemini"
    assert neon_conductor["routes"] == [{"agent": "quick-neon-xhigh", "pool": "neon", "launch": "conductor"}]
    # File-backed seats on the conductor ladder remain unaffected (no launch key added).
    opus_conductor = next(r for r in prog["ladders"]["conductor"]["seats"] if r["seat"] == "claude-test@max")
    assert opus_conductor["routes"] == [{"agent": "opus", "pool": "claude"}]

    # Ratings overrides and exceptions preserve the role-appropriate launch mode without duplicating routes.
    statements["ladders"]["block"]["seat_ladders"]["conductor"]["ratings"] = {"neon-xhigh": 8}
    statements["programs"]["[ap:P]"]["policy"]["exceptions"] = {
        "Conductor": {"only": ["neon-xhigh"]},
        "implementer": {"only": ["quick-neon-xhigh"]},
    }
    prog_exc = run(statements, agents)["programs"][0]
    assert prog_exc["ladders"]["conductor"]["seats"][-1]["routes"] == [
        {"agent": "quick-neon-xhigh", "pool": "neon", "launch": "conductor"}]
    assert prog_exc["role_overrides"]["Conductor"]["seats"][0]["routes"] == [
        {"agent": "quick-neon-xhigh", "pool": "neon", "launch": "conductor"}]
    assert prog_exc["role_overrides"]["implementer"]["seats"][0]["routes"] == [
        {"agent": "quick-neon-xhigh", "pool": "neon", "launch": "quick"}]

    # Strict casts: implementer stays launch: quick; Conductor compiles to launch: conductor.
    statements["programs"]["[ap:P]"].update(
        policy={"care": "strict"},
        cast=[{"role": "implementer", "agent": "quick-neon-xhigh"}, {"role": "Conductor", "agent": "neon-xhigh"}])
    strict_prog = run(statements, agents)["programs"][0]
    assert strict_prog["ladders"]["builders"]["seats"][0]["routes"] == [
        {"agent": "quick-neon-xhigh", "pool": "neon", "launch": "quick"}]
    assert strict_prog["ladders"]["conductor"]["seats"][0]["routes"] == [
        {"agent": "quick-neon-xhigh", "pool": "neon", "launch": "conductor"}]
    cast_by_role = {row["role"]: row["routes"] for row in strict_prog["cast"]}
    assert cast_by_role["implementer"] == [{"agent": "quick-neon-xhigh", "pool": "neon", "launch": "quick"}]
    assert cast_by_role["Conductor"] == [{"agent": "quick-neon-xhigh", "pool": "neon", "launch": "conductor"}]


@pytest.mark.parametrize("declared", [None, "quick", ["quick"]])
def test_quick_only_native_entry_stays_quick_even_on_conductor_ladder(statements, agents, monkeypatch, declared):
    import oc_backend

    entry = {"backend": "antigravity", "model": "gemini-4-quickonly", "effort": "high", "family": "neon"}
    if declared is not None:
        entry["launch"] = declared
    registry = {"quick-only-seat": entry}
    monkeypatch.setattr(oc_backend, "native_quick_workers", lambda: copy.deepcopy(registry))
    monkeypatch.setattr(oc_backend, "native_quick_worker", lambda name: dict(registry[name]) if name in registry else None)

    catalog = compile.SeatCatalog(agents)
    expected = {"agent": "quick-only-seat", "seat": "gemini-4-quickonly@high",
                "model": "antigravity/gemini-4-quickonly", "pool": "neon", "launch": "quick"}
    assert catalog.resolve("quick-only-seat") == [expected]
    assert catalog.resolve("quick-only-seat", launch="conductor") == [expected]

    statements["ladders"]["block"]["seat_ladders"]["conductor"] = {"preferred": ["quick-only-seat"]}
    statements["ladders"]["block"]["roles"]["Conductor"] = "conductor"
    statements["programs"]["[ap:P]"]["policy"]["care"] = "open"
    prog = run(statements, agents)["programs"][0]
    assert prog["ladders"]["conductor"]["seats"][0]["routes"] == [
        {"agent": "quick-only-seat", "pool": "neon", "launch": "quick"}]


@pytest.mark.parametrize("bad_launch", [[], "", ["quick", ""], 42])
def test_invalid_native_launch_declaration_is_rejected(agents, monkeypatch, bad_launch):
    import oc_backend

    entry = {"backend": "antigravity", "model": "gemini-4-bad", "effort": "high", "family": "neon", "launch": bad_launch}
    monkeypatch.setattr(oc_backend, "native_quick_worker", lambda name: dict(entry) if name == "quick-bad" else None)
    catalog = compile.SeatCatalog(agents)
    with pytest.raises(ValueError, match="native launch"):
        catalog.route("quick-bad")
    assert catalog.resolve("quick-bad") == []


@pytest.mark.parametrize(("word", "number", "count"), [("careful", 8, 1), ("flexible", 5, 2), ("open", 2, 3)])
def test_words_and_numbers_agree(statements, agents, word, number, count):
    policy = statements["programs"]["[ap:P]"]["policy"]
    policy["care"] = word
    words = run(statements, agents)["programs"][0]
    policy["care"] = number
    numbers = run(statements, agents)["programs"][0]
    assert seats(words) == seats(numbers)
    assert len(seats(words)) == count


def test_ratings_win_over_tiers_and_ten_is_never(statements, agents):
    block = statements["ladders"]["block"]
    block["seat_ladders"]["builders"]["ratings"] = {"sol": 10, "glm": 2, "grok": 6}
    statements["programs"]["[ap:P]"]["policy"]["care"] = 5
    assert seats(run(statements, agents)["programs"][0]) == ["glm-test@max", "grok-test@high"]
    statements["programs"]["[ap:P]"]["policy"]["care"] = 9
    assert seats(run(statements, agents)["programs"][0]) == ["glm-test@max"]


def test_only_never_add_care_and_role_resolution(statements, agents):
    policy = statements["programs"]["[ap:P]"]["policy"]
    policy["exceptions"] = {
        "builders": {"care": "open", "only": ["sol", "glm"], "never": ["sol"], "add": ["grok"]},
        "implementer": {"only": ["sol"], "never": [], "care": "careful"},
    }
    p = run(statements, agents)["programs"][0]
    assert seats(p) == ["glm-test@max"]
    assert [r["seat"] for r in p["role_overrides"]["implementer"]["seats"]] == ["gpt-test@max"]
    assert "repair leg" not in p["role_overrides"]
    policy["exceptions"] = {"builders": {"add": ["ds"], "care": "flexible"}}
    p = run(statements, agents)["programs"][0]
    assert seats(p) == ["gpt-test@max", "glm-test@max", "deepseek-test@max"]
    assert p["ladders"]["builders"]["seats"][-1]["rating"] == 4


def test_sensitive_wins_over_role_exception(statements, agents):
    policy = statements["programs"]["[ap:P]"]["policy"]
    policy.update(sensitive=["U07"], care="open",
                  exceptions={"implementer": {"only": ["grok"], "care": "open"}})
    p = run(statements, agents)["programs"][0]
    assert [r["seat"] for r in p["role_overrides"]["implementer"]["seats"]] == ["grok-test@high"]
    assert [r["seat"] for r in p["sensitive_ladders"]["builders"]["seats"]] == ["gpt-test@max"]
    assert p["sensitive_audit_level"] == "thorough"


def test_company_facing_removes_all_chinese_seats_even_when_listed(statements, agents):
    block = statements["ladders"]["block"]
    block["seat_ladders"]["builders"] = {"preferred": ["ds", "glm", "sol"]}
    data = statements["programs"]["[ap:P]"]
    data["company_facing"] = True
    data["policy"]["care"] = "open"
    p = run(statements, agents)["programs"][0]
    assert seats(p) == ["gpt-test@max"]
    assert {r["rule"] for r in p["ladders"]["builders"]["removed"]} == {"rule:company_facing"}
    # The same rule filters a cast kept strict, not just flexible ladders.
    data["policy"]["care"] = "strict"
    data["cast"][0]["agent"] = "ds"
    assert not seats(run(statements, agents)["programs"][0])


def test_deciding_only_page_can_admit_another_family(statements, agents):
    policy = statements["programs"]["[ap:P]"]["policy"]
    policy["exceptions"] = {"audits": {"add": ["sol"], "care": "open"}}
    assert seats(run(statements, agents)["programs"][0], "judges") == ["claude-test@max"]
    statements["ladders"]["block"]["seat_ladders"]["judges"]["acceptable"] = ["sol"]
    assert seats(run(statements, agents)["programs"][0], "judges") == ["claude-test@max", "gpt-test@max"]


def test_strict_is_cast_and_missing_roles_is_strict(statements, agents):
    data = statements["programs"]["[ap:P]"]
    data["policy"]["care"] = "strict"
    data["cast"][0]["agent"] = "grok"
    p = run(statements, agents)["programs"][0]
    assert seats(p) == ["grok-test@high"]
    assert p["ladders"]["builders"]["strict"] and p["audit_strict"]
    del statements["ladders"]["block"]["roles"]
    data["policy"]["care"] = "open"
    p = run(statements, agents)["programs"][0]
    assert p["care"] == "strict"
    assert all(row["strict"] for row in p["ladders"].values())
    assert any("No roles mapping" in note for note in p["notes"])


def test_strict_uses_the_cast_model_and_variant_over_the_wrapper(statements, agents):
    data = statements["programs"]["[ap:P]"]
    data["policy"]["care"] = "strict"
    data["cast"][0].update(agent="sol", model="xai/grok-test", variant="high")
    assert seats(run(statements, agents)["programs"][0]) == ["grok-test@high"]


def test_exact_then_quick_then_all_seat_routes(statements, agents):
    catalog = compile.SeatCatalog(agents)
    assert catalog.resolve("ds")[0]["agent"] == "quick-ds"
    assert {r["agent"] for r in catalog.resolve("gpt-test@max")} == {"sol", "sol-cash"}
    (agents / "ds.md").write_text("---\nmodel: xai/grok-test#high\n---\n")
    assert compile.SeatCatalog(agents).resolve("ds")[0]["agent"] == "ds"
    block = statements["ladders"]["block"]
    block["seat_ladders"]["builders"]["preferred"] += ["missing-seat", "gpt-test@max"]
    block["rules"]["cash_routes"] = []
    result = run(statements, agents)
    assert result["unresolved"] == [{"entry": "missing-seat", "where": "seat_ladders.builders"}]
    assert {route["pool"] for route in result["programs"][0]["ladders"]["builders"]["seats"][0]["routes"]} == {"chatgpt"}


def test_seat_key_preserves_the_model_id_after_the_provider(agents):
    (agents / "cash.md").write_text("---\nmodel: openrouter/vendor/opaque-model#max\n---\n")
    catalog = compile.SeatCatalog(agents)
    assert catalog.resolve("cash")[0]["seat"] == "vendor/opaque-model@max"
    assert catalog.resolve("opaque-model@max") == []


def test_groups_before_ladder_before_role_and_unknown_text(statements, agents):
    statements["ladders"]["block"]["groups"]["workers"] = ["builders"]
    statements["programs"]["[ap:P]"]["policy"]["exceptions"] = {
        "workers": {"care": "open"}, "builders": {"care": "flexible"}, "repair leg": {"care": "careful"},
    }
    statements["ladders"]["block"]["other_key"] = "Dan's extra text"
    result = run(statements, agents)
    p = result["programs"][0]
    assert len(seats(p)) == 2
    assert len(p["role_overrides"]["repair leg"]["seats"]) == 1
    assert result["text"]["other_key"] == "Dan's extra text"
    assert result["rules"]["implementers"] == "This is text, not a fourth rule."


def test_five_author_ladders_compile_independently(statements, agents):
    block = statements["ladders"]["block"]
    names = ["prompt_authors", "consolidators", "spec_authors", "planners", "prose_writers"]
    for name in names:
        block["seat_ladders"][name] = {"preferred": ["opus"]}
        block["roles"][name.replace("_", " ")] = name
    block["seat_ladders"]["planners"] = {"preferred": ["sol"]}
    p = run(statements, agents)["programs"][0]
    assert seats(p, "planners") == ["gpt-test@max"]
    assert all(seats(p, name) == ["claude-test@max"] for name in names if name != "planners")
    assert not p["role_overrides"]


def test_missing_designation_is_reported_not_inferred(statements, agents):
    del statements["ladders"]["block"]["rules"]["deciding_ladders"]
    p = run(statements, agents)["programs"][0]
    assert p["rules"]["deciding_ladders"] == []
    assert any("No rules.deciding_ladders" in note for note in p["notes"])


def test_empty_policy_block_inherits_each_queue_label(statements, agents):
    statements["queue"]["entries"][0].update(care="open", **{"class": "background"})
    statements["programs"]["[ap:P]"].update(policy={}, policy_present=True)
    p = run(statements, agents)["programs"][0]
    assert p["care"] == "open" and p["class"] == "background"


@pytest.mark.parametrize(("policy", "labels", "expected"), [
    ({"hold_lines": 2}, {"class": "important", "care": "flexible"}, ("important", "flexible")),
    ({"class": "critical"}, {"class": "background", "care": "open"}, ("critical", "open")),
    ({"care": "careful"}, {"class": "background", "care": "open"}, ("background", "careful")),
    ({"exceptions": {"judges": {"care": "strict"}}}, {}, ("ordinary", "strict")),
    ({}, {"class": "important"}, ("important", "strict")),
    ({}, {"care": "open"}, ("ordinary", "open")),
    ({"class": "critical", "care": "careful"}, {"class": "background", "care": "open"}, ("critical", "careful")),
])
def test_policy_labels_inherit_per_key(statements, agents, policy, labels, expected):
    statements["queue"]["entries"][0].update(labels)
    statements["programs"]["[ap:P]"].update(policy=policy, policy_present=True)
    before = copy.deepcopy(statements)
    p = run(statements, agents)["programs"][0]
    assert (p["class"], p["care"]) == expected
    assert p["share"] == compile.LANGUAGE["classes"][expected[0]]["share"]
    assert p["patience_hours"] == compile.LANGUAGE["classes"][expected[0]]["patience_hours"]
    assert statements == before


@pytest.mark.parametrize("key", ["class", "care"])
def test_explicit_invalid_root_label_is_not_hidden_by_queue_fallback(statements, agents, key):
    statements["queue"]["entries"][0].update({"class": "background", "care": "open"})
    statements["programs"]["[ap:P]"].update(policy={key: None}, policy_present=True)
    with pytest.raises(ValueError, match=rf"policy\.{key}"):
        run(statements, agents)


@pytest.mark.parametrize(("exception", "company", "expected"), [
    ({"only": ["grok"]}, False, ["grok-test@high"]),
    ({"only": ["grok"], "care": 8}, False, ["grok-test@high"]),
    ({"only": ["grok"], "care": "open"}, False, ["grok-test@high"]),
    ({"only": ["sol", "grok"]}, False, ["gpt-test@max", "grok-test@high"]),
    ({"only": []}, False, []),
    ({"only": ["missing-seat"]}, False, []),
    ({"only": ["sol"], "never": ["sol"]}, False, []),
    ({"only": ["glm"]}, True, []),
    ({"only": ["grok"], "care": "strict"}, False, ["grok-test@high"]),
])
def test_walkthrough23_named_list_binds_without_a_care_empty_note(statements, agents, exception, company, expected):
    data = statements["programs"]["[ap:P]"]
    data.update(company_facing=company)
    data["policy"]["exceptions"] = {"builders": exception}
    p = run(statements, agents)["programs"][0]
    assert p["notes"] == []
    assert seats(p) == expected
    assert not p["ladders"]["builders"]["strict"]


def test_walkthrough23_named_role_list_binds_without_widening_its_ladder(statements, agents):
    statements["programs"]["[ap:P]"]["policy"].update(
        care="open", exceptions={"implementer": {"only": ["grok"], "care": "careful"}})
    p = run(statements, agents)["programs"][0]
    assert p["notes"] == []
    assert [r["seat"] for r in p["role_overrides"]["implementer"]["seats"]] == ["grok-test@high"]
    assert len(seats(p)) == 3


@pytest.mark.parametrize("care", ["strict", "careful", "flexible", "open", *range(1, 11)])
def test_walkthrough23_named_list_overrides_every_care_word_and_number(statements, agents, care):
    statements["programs"]["[ap:P]"]["policy"].update(
        care=care, exceptions={"builders": {"only": ["grok"], "add": ["glm"]}})
    before = copy.deepcopy(statements)
    p = run(statements, agents)["programs"][0]
    assert seats(p) == ["grok-test@high"]
    assert not p["ladders"]["builders"]["strict"]
    assert p["ladders"]["builders"]["seats"][0]["tier"] == "last_resort"
    assert p["ladders"]["builders"]["seats"][0]["q"] == .5
    assert statements == before


@pytest.mark.parametrize("listed_on_page", [False, True])
def test_walkthrough23_named_deciding_list_still_requires_page_permission(statements, agents, listed_on_page):
    if listed_on_page:
        statements["ladders"]["block"]["seat_ladders"]["judges"]["last_resort"] = ["sol"]
    statements["programs"]["[ap:P]"]["policy"].update(
        care="careful", exceptions={"judges": {"only": ["sol"]}})
    p = run(statements, agents)["programs"][0]
    assert seats(p, "judges") == (["gpt-test@max"] if listed_on_page else [])
    assert p["ladders"]["judges"]["removed"] == (
        [] if listed_on_page else [{"seat": "gpt-test@max", "rule": "rule:deciding"}])


@pytest.mark.parametrize("care", ["careful", "flexible", "strict"])
def test_walkthrough23_named_list_reaches_the_shared_fit_check(statements, agents, care):
    import oc_allocator_price
    statements["programs"]["[ap:P]"]["policy"].update(
        care=care, exceptions={"builders": {"only": ["grok"]}})
    p = run(statements, agents)["programs"][0]
    chosen = p["ladders"]["builders"]["seats"][0]
    plan = {"lines": 1, "audit_level": "standard", "seats": {"builders": chosen}}
    assert oc_allocator_price._seat_rules(plan, p) is None
    outside = copy.deepcopy(plan)
    outside["seats"]["builders"] = {"seat": "gpt-test@max"}
    assert oc_allocator_price._seat_rules(outside, p)["rule"] == "care"


@pytest.mark.parametrize("care_empty", [False, True])
def test_walkthrough23_named_lists_compile_price_and_fill_with_the_opus_conductor_exception(
        statements, agents, monkeypatch, care_empty):
    import oc_allocator_loop as loop
    import oc_allocator_price as price
    f = json.loads((Path(__file__).parent / "fixtures" / "allocator" / "compile" /
                    "named-list23.json").read_text())
    for name, model in f["agents"].items():
        (agents / f"{name}.md").write_text(f"---\nmodel: {model}\n---\n")
    block = statements["ladders"]["block"]
    block["seat_ladders"]["implementers"] = block["seat_ladders"].pop("builders")
    block["seat_ladders"]["conductor"] = f["conductor_ladder"]
    block["roles"] = {role: "implementers" if ladder == "builders" else ladder
                      for role, ladder in block["roles"].items()}
    block["roles"]["Conductor"] = "conductor"
    statements["read_at"] = f["now"]
    statements["queue"]["entries"] = [
        {"program": f["program"], "words": "seat allocator", "class": "critical", "care": "flexible"}]
    data = statements["programs"].pop("[ap:P]")
    data["policy"] = {"exceptions": {"conductor": f["conductor_exception"]},
                      "audit_level": "standard", "hold_lines": 1}
    if care_empty:
        data["policy"]["exceptions"]["implementers"] = f["care_empty_exception"]
    statements["programs"] = {f["program"]: data}
    compiled = run(statements, agents)
    p = compiled["programs"][0]
    assert (p["class"], p["care"]) == ("critical", "flexible")
    assert [s["seat"] for s in p["ladders"]["conductor"]["seats"]] == ["claude-opus-5-5@xhigh"]
    if care_empty:
        assert [s["seat"] for s in p["ladders"]["implementers"]["seats"]] == ["grok-test@high"]
    windows = [
        {"id": pool + ":main/weekly", "account": pool + ":main", "pool": pool,
         "kind": "weekly", "scope": "account", "unit": "points", "limit": 10000,
         "used": 0, "resets_at": f["now"] + 604800, "seconds": 604800, "basis": "measured",
         "reserve_per_day": 0, "pace": {"projected_percent_at_reset": {"h6": 50}}}
        for pool in ("chatgpt", "claude", "grok", "kimi")]
    cells = {seat["seat"] + "|" + name: {
        w["id"]: {"mean": .01, "p90": .01, "label": "measured"} for w in windows
        if w["pool"] in {route["pool"] for route in seat["routes"]}}
        for name, ladder in p["ladders"].items() for seat in ladder["seats"]}
    prices = {"programs": {p["key"]: {
        "prices": cells, "backlog_line_hours": 1,
        "options": [{"audit_level": "standard", "q": 1, "accepted_per_line_hour": 1, "eta": {}}],
    }}}
    state = loop.initial_state()
    state["programs"][p["key"]] = {
        "state": "running", "lines": 1, "since": f["now"] - 86400,
        "credit_hours": {w["id"]: 24 for w in windows}}
    def forbidden(*args, **kwargs):
        pytest.fail("the compiler, price and fill regression called an external command")
    monkeypatch.setattr(loop, "_launch", forbidden)
    problem = loop.build_problem(windows, compiled, prices, state, f["now"])
    loop.apply_rules(problem, state)
    selected = {name: ladder["seats"][0] for name, ladder in p["ladders"].items()}
    tag = price.price({"lines": 1, "audit_level": "standard", "seats": selected},
                      {"now": f["now"], "program": p, "windows": [], "runs": 1, "seed": 1})
    assert tag["fits_now"]["fits"], tag["fits_now"]
    allocation = loop.greedy_fill(problem)
    row = allocation["programs"][0]
    assert row["lines"] == 1
    assert row["seats"]["conductor"]["seat"] == "claude-opus-5-5@xhigh"
    expected = "grok-test@high" if care_empty else "gpt-test@max"
    assert [s["seat"] for s in row["seats"]["implementers"]] == [expected]


def test_walkthrough23_named_list_keeps_a_never_rating(statements, agents):
    statements["ladders"]["block"]["seat_ladders"]["builders"]["ratings"] = {"grok": 10}
    statements["programs"]["[ap:P]"]["policy"]["exceptions"] = {"builders": {"only": ["grok"]}}
    p = run(statements, agents)["programs"][0]
    assert seats(p) == [] and p["notes"] == []


def test_unknown_ladder_key_is_recorded_as_text(statements, agents):
    statements["ladders"]["block"]["seat_ladders"]["builders"]["Dan's note"] = "Try this after lunch."
    assert run(statements, agents)["programs"][0]["ladders"]["builders"]["text"] == {"Dan's note": "Try this after lunch."}


def test_extra_yaml_dates_and_sets_remain_json_data(statements, agents):
    statements["ladders"]["block"]["rules"].update(yaml.safe_load("reviewed: 2026-11-16\nnotes: !!set {one: null, two: null}\n"))
    result = run(statements, agents)
    assert result["rules"]["reviewed"] == "2026-11-16"
    assert result["rules"]["notes"] == ["one", "two"]
    json.dumps(result, sort_keys=True, allow_nan=False)


@pytest.mark.parametrize("strict", ["strict", 10])
def test_explicit_audits_exception_pins_the_level(statements, agents, strict):
    statements["programs"]["[ap:P]"]["policy"]["exceptions"] = {"audits": {"care": strict}}
    p = run(statements, agents)["programs"][0]
    assert p["care"] == "flexible" and p["audit_strict"]
    assert p["ladders"]["judges"]["strict"]


def test_a_strict_ladder_does_not_infer_a_strict_audit_level(statements, agents):
    statements["programs"]["[ap:P]"]["policy"]["exceptions"] = {"judges": {"care": "strict"}}
    p = run(statements, agents)["programs"][0]
    assert p["ladders"]["judges"]["strict"]
    assert not p["audit_strict"]


def test_rootless_entry_identity_survives_queue_reordering(statements, agents):
    first = {"words": "first job", "start": ["quick", "first"], "care": "open"}
    second = {"words": "second job", "start": ["quick", "second"], "care": "open"}
    statements["queue"]["entries"] = [first, second]
    before = run(statements, agents)["programs"][0]
    statements["queue"]["entries"] = [second, first]
    after = run(statements, agents)["programs"][1]
    assert before["key"] == after["key"]
    assert before["queue_weight"] == 1 and after["queue_weight"] == 0.9


def test_same_inputs_same_bytes_and_no_input_mutation(statements, agents):
    before = copy.deepcopy(statements)
    first = json.dumps(run(statements, agents), sort_keys=True)
    assert first == json.dumps(run(statements, agents), sort_keys=True)
    assert statements == before


def test_main_and_fast_imports(statements, agents, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    path = tmp_path / "statements.json"
    path.write_text(json.dumps(statements), encoding="utf-8")
    assert compile.main(["--statements", str(path), "--agents-dir", str(agents)]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "allocator-programs/1"
    # With no --statements the default input is the typed engine itself, compiled without a Workflowy client.
    from engine.alloc import Allocator
    from engine.store import Store
    store = Store.open()
    try:
        Allocator(store).create_queue_entry(row={"queue_key": "[ap:PROG01]", "program": "[ap:PROG01]",
                                                 "words": "fixture", "class": "important", "care": "flexible",
                                                 "source": "dan"}, updated_by="fixture")
    finally:
        store.close()
    assert compile.main(["--agents-dir", str(agents)]) == 0
    typed = json.loads(capsys.readouterr().out)
    assert typed["schema"] == "allocator-programs/1" and typed["programs"][0]["program"] == "[ap:PROG01]"
    probe = subprocess.run(
        [sys.executable, "-c", "import oc_allocator_compile, sys; "
         "assert not any(n in sys.modules for n in ['oc_common', 'oc_view', 'fastmcp']); "
         "print(oc_allocator_compile.__file__)"],
        cwd=Path(compile.__file__).parent, capture_output=True, text=True, check=True,
    )
    assert str(Path(compile.__file__).resolve()) == probe.stdout.strip()


def test_programs_main_answers_help():
    with pytest.raises(SystemExit) as result:
        compile.main(["--help"])
    assert result.value.code == 0


def test_real_draft_fixture_and_each_author_ladder(statements):
    path = Path(__file__).parent / "fixtures/allocator/compile/draft-ladders.yaml"
    block = yaml.safe_load(path.read_text(encoding="utf-8"))
    statements["ladders"]["block"] = block
    statements["programs"]["[ap:P]"]["policy"]["care"] = "open"
    result = compile.compile_programs(statements, {}, str(compile.AGENTS_DIR))
    assert result["unresolved"] == []
    p = result["programs"][0]
    authors = ["prompt_authors", "consolidators", "spec_authors", "planners", "prose_writers"]
    for name in authors:
        assert [r["seat"] for r in p["ladders"][name]["seats"]] == [
            "claude-opus-5-5@max", "claude-opus-5-5@xhigh", "claude-fable-5-2@max", "claude-fable-5-2@xhigh",
        ]
    block["rules"]["deciding_ladders"] = ["deciding"]
    assert compile.compile_programs(statements, {}, str(compile.AGENTS_DIR))["programs"][0]["rules"]["deciding_ladders"] == ["deciding"]
    assert all(row["family"] not in compile.RULES["no_chinese"]
               for ladder in compile.compile_programs(
                   {**statements, "programs": {"[ap:P]": {**statements["programs"]["[ap:P]"], "company_facing": True}}},
                   {}, str(compile.AGENTS_DIR))["programs"][0]["ladders"].values()
                for row in ladder["seats"])


def test_standing_role_ladders_compile_without_changing_the_old_ladders(statements):
    path = Path(__file__).parent / "fixtures/allocator/compile/draft-ladders.yaml"
    block = yaml.safe_load(path.read_text(encoding="utf-8"))
    statements["ladders"]["block"] = block
    statements["programs"]["[ap:P]"]["policy"]["care"] = "open"
    before = compile.compile_programs(statements, {}, str(compile.AGENTS_DIR))["programs"][0]["ladders"]
    block["seat_ladders"].update(
        inbox_agent={"preferred": ["grok47sub-high"], "acceptable": ["glm53sub-max", "ds41go-flash"],
                     "last_resort": ["sol62-high"]},
        allocator_agent={"preferred": ["opus55-max", "fable52-max"], "acceptable": ["kimi31-max"],
                         "last_resort": ["sol62-high"]},
    )
    block["roles"].update({"inbox agent": "inbox_agent", "allocator agent": "allocator_agent"})
    result = compile.compile_programs(statements, {}, str(compile.AGENTS_DIR))
    after = result["programs"][0]["ladders"]
    assert result["unresolved"] == []
    assert {name: after[name] for name in before} == before
    assert result["roles"]["inbox agent"] == "inbox_agent"
    assert result["roles"]["allocator agent"] == "allocator_agent"
    assert [s["seat"] for s in after["inbox_agent"]["seats"]] == [
        "grok-4.7@high", "glm-5.3@max", "deepseek-v4.1-flash@max", "gpt-6.2-sol@high",
    ]
    assert [s["family"] for s in after["allocator_agent"]["seats"]] == ["claude", "claude", "kimi", "gpt"]


def _demand_home(statements, source, section):
    """Install a section in one contract home, without touching other fields."""
    if source == "policy":
        statements["programs"]["[ap:P]"]["policy"]["demand"] = section
    else:
        statements["queue"]["entries"][0].pop("program", None)
        statements["queue"]["entries"][0]["demand"] = section


@pytest.mark.parametrize("source", ["policy", "queue_entry"])
def test_demand_each_home_resolves_exact_block(statements, agents, source):
    section = {"shape": "full", "cadence": "daily", "lines": {"possible_now": 2}, "work_left": {"pieces": 14}}
    _demand_home(statements, source, section)
    before = copy.deepcopy(statements)
    p = run(statements, agents)["programs"][0]
    word = compile.DEMAND_LANGUAGE["words"]["daily"]
    assert p["demand"] == {
        "schema": "program-demand/1", "source": source, "shape": "full", "cadence": "daily",
        "lines_possible": 2, "work_left": {"pieces": 14},
        "prior": {"d": word["d"], "d90": word["d90"], "conductor": 1.0, "label": word["label"]},
        "constants": compile.DEMAND_LANGUAGE["constants"],
    }
    assert "demand_error" not in p
    assert statements == before
    p["demand"]["work_left"]["pieces"] = 99
    p["demand"]["constants"]["duty_min"] = 99
    assert statements == before
    assert compile.DEMAND_LANGUAGE["constants"]["duty_min"] == 0.01


@pytest.mark.parametrize("shape,lines,label", [
    ("quick", 1, "prior"), ("full", None, "prior"),
    ("relay_series", None, "prior (no relay population yet)"),
])
def test_demand_shape_defaults(statements, agents, shape, lines, label):
    _demand_home(statements, "policy", {"shape": shape})
    demand = run(statements, agents)["programs"][0]["demand"]
    assert demand["shape"] == shape and demand["cadence"] is None
    assert demand["lines_possible"] == lines and demand["work_left"] is None
    assert demand["prior"] == {
        "d": 1, "d90": 1, "conductor": compile.DEMAND_LANGUAGE["shapes"][shape]["conductor"], "label": label,
    }


@pytest.mark.parametrize("cadence", ["flat_out", "working", "daily", "occasional"])
def test_demand_word_overrides_shape_prior_but_not_conductor(statements, agents, cadence):
    _demand_home(statements, "policy", {"shape": "relay_series", "cadence": cadence})
    demand = run(statements, agents)["programs"][0]["demand"]
    word = compile.DEMAND_LANGUAGE["words"][cadence]
    assert demand["prior"] == {"d": word["d"], "d90": word["d90"], "conductor": 1.0, "label": word["label"]}


@pytest.mark.parametrize("source", ["policy", "queue_entry"])
def test_demand_f20_unreadable_is_today_plus_one_named_note(statements, agents, source):
    # Another valid program must still compile; unreadable demand is not a
    # whole-statements failure and must not alter existing compile rules.
    statements["queue"]["entries"].append({"program": "[ap:Q]", "words": "another program"})
    statements["programs"]["[ap:Q]"] = copy.deepcopy(statements["programs"]["[ap:P]"])
    if source == "queue_entry":
        statements["queue"]["entries"][0].pop("program")
    baseline = run(statements, agents)
    _demand_home(statements, source, {"shape": "full", "cadence": "weekly"})
    result = run(statements, agents)
    p = result["programs"][0]
    message = p.pop("demand_error")
    assert p["notes"].pop() == message
    assert p == baseline["programs"][0]
    assert result == baseline
    assert "fixture" in message and "cadence 'weekly'" in message and "planned as today" in message
    assert {"policy": "program policy", "queue_entry": "queue entry"}[source] in message


def test_demand_policy_home_governs_without_fallback(statements, agents):
    statements["queue"]["entries"][0]["demand"] = {"shape": "quick"}
    _demand_home(statements, "policy", None)
    p = run(statements, agents)["programs"][0]
    assert "demand" not in p and p["notes"] == [p["demand_error"]]
    assert "program policy" in p["demand_error"]
    _demand_home(statements, "policy", {"shape": "full"})
    assert run(statements, agents)["programs"][0]["demand"]["source"] == "policy"


@pytest.mark.parametrize("policy_present", [False, True])
@pytest.mark.parametrize("section", [None, {"shape": "quick"}, {"shape": "wrong"}])
def test_demand_rooted_queue_entry_is_not_a_home(statements, agents, policy_present, section):
    statements["programs"]["[ap:P]"].update(policy={}, policy_present=policy_present)
    baseline = run(statements, agents)
    statements["queue"]["entries"][0]["demand"] = section
    assert run(statements, agents) == baseline


BAD_DEMAND_SECTIONS = [
    None, True, 2, 2.0, "full", [], {},
    {"shape": None}, {"shape": True}, {"shape": []}, {"shape": "FULL"}, {"shape": "relay"},
    {"shape": "full", "cadence": None}, {"shape": "full", "cadence": True},
    {"shape": "full", "cadence": []}, {"shape": "full", "cadence": "Daily"},
    {"shape": "full", "cadence": "weekly"}, {"shape": "full", "extra": 1},
    *({"shape": "full", "lines": value} for value in [
        None, True, 1, [], {}, {"possible_now": 0}, {"possible_now": -1},
        {"possible_now": True}, {"possible_now": 2.0}, {"possible_now": "2"},
        {"possible_now": None}, {"possible_now": 1, "extra": 1},
    ]),
    *({"shape": "full", "work_left": value} for value in [
        None, True, 1, [], {}, {"pieces": -1}, {"pieces": True}, {"pieces": 2.0},
        {"pieces": "2"}, {"pieces": None}, {"pieces": 1, "extra": 1},
    ]),
]


@pytest.mark.parametrize("section", BAD_DEMAND_SECTIONS)
def test_demand_exact_grammar_never_raises(statements, agents, section):
    baseline = run(statements, agents)["programs"][0]
    _demand_home(statements, "policy", section)
    p = run(statements, agents)["programs"][0]
    assert "demand" not in p
    message = p.pop("demand_error")
    assert p["notes"].pop() == message
    assert p == baseline


def test_demand_whole_numbers_allow_zero_pieces_and_no_forecast_ceiling(statements, agents):
    _demand_home(statements, "policy", {"shape": "full", "lines": {"possible_now": 1000}, "work_left": {"pieces": 0}})
    p = run(statements, agents)["programs"][0]
    assert p["demand"]["lines_possible"] == 1000 and p["demand"]["work_left"] == {"pieces": 0}
    assert p["max_lines"] == compile.LANGUAGE["defaults"]["max_lines"]


def test_demand_f4_absent_has_no_keys_and_only_described_program_changes(statements, agents):
    statements["queue"]["entries"].append({"program": "[ap:Q]", "words": "another program"})
    statements["programs"]["[ap:Q]"] = copy.deepcopy(statements["programs"]["[ap:P]"])
    baseline = run(statements, agents)
    assert not any("demand" in p or "demand_error" in p for p in baseline["programs"])
    language_before = copy.deepcopy(compile.LANGUAGE)
    _demand_home(statements, "policy", {"shape": "full", "cadence": "daily"})
    result = run(statements, agents)
    demand = result["programs"][0].pop("demand", None)
    # On the base compiler the second assertion is deliberately inert, while
    # the absent-key assertions still catch accidental activation of everyone.
    if demand is not None:
        assert demand["source"] == "policy"
    assert result == baseline
    assert result["language"] == compile.LANGUAGE == language_before


def test_demand_language_pins_committed_derivation_values():
    path = Path(__file__).parent / "fixtures/allocator/demand/derivation-2026-11-03-2026-11-17.json"
    derivation = json.loads(path.read_text(encoding="utf-8"))
    assert (derivation["since"], derivation["until"]) == ("2026-11-03T00:00:00Z", "2026-11-17T00:00:00Z")
    assert compile.DEMAND_LANGUAGE["words"].keys() == derivation["words"].keys()
    for word, row in compile.DEMAND_LANGUAGE["words"].items():
        assert {field: row[field] for field in ("d", "d90", "label")} == {
            field: derivation["words"][word][field] for field in ("d", "d90", "label")
        }
    assert compile.DEMAND_LANGUAGE["shapes"]["quick"]["conductor"] == derivation["quick_conductor"]["prior"]
    values = derivation["definition"]["values_used"]
    for field in ("burst_window_hours", "idle_split_hours"):
        assert compile.DEMAND_LANGUAGE["constants"][field] == values[field]
    assert compile.DEMAND_LANGUAGE["constants"]["conductor_min"] == values["quick_conductor_min"]


def test_followup_ladder_policy_reads_roles_no_chinese_and_cash_routes(agents):
    (agents / "quick-glm53-openrouter-prime.md").write_text("---\nmodel: openrouter/z-ai/glm-5.3-prime\n---\n",
                                                            encoding="utf-8")
    block = {
        "seat_ladders": {
            "implementers": {"preferred": ["sol"], "acceptable": ["glm", "glm53-openrouter-prime"]},
            "spec_authors": {"preferred": ["opus"]},
            "deciding": {"preferred": ["opus"]},
            "wallclock_optimizers": {"preferred": ["sol", "opus"]},
        },
        "roles": {
            "implementer": "implementers",
            "RECON": "spec_authors",
            "adjudicator": "deciding",
            "wall-clock optimizer": "wallclock_optimizers",
        },
        "rules": {"cash_routes": ["glm53-openrouter-prime"]},
        "pools": {"openrouter_dollars_a_day": 0},
    }
    # Live shape: openrouter_dollars_a_day == 0 means no standing OpenRouter cash even when rules.cash_routes lists routes.
    zero = compile.ladder_policy(block, agents_dir=agents)
    assert zero["ladders"] == block["seat_ladders"]
    assert zero["no_chinese"] == compile.RULES["no_chinese"]
    assert zero["cash_routes"] == frozenset()
    assert compile.role_ladder("IMPLEMENTER", zero["roles"], zero["ladders"]) == "implementers"
    assert compile.role_ladder("RECON", zero["roles"], zero["ladders"]) == "spec_authors"
    assert compile.role_ladder("ADJUDICATOR", zero["roles"], zero["ladders"]) == "deciding"
    assert compile.role_ladder("WALL CLOCK OPTIMIZER", zero["roles"], zero["ladders"]) == "wallclock_optimizers"
    assert compile.role_ladder("wall-clock optimizer", zero["roles"], zero["ladders"]) == "wallclock_optimizers"
    assert compile.role_ladder("MYSTERY_ROLE", zero["roles"], zero["ladders"]) is None
    assert compile.is_chinese_model("zai-coding-plan/glm-5.4#max") is True
    assert compile.is_chinese_model("openrouter/qwen/qwen3.8-max-0902#xhigh") is True
    assert compile.is_chinese_model("anthropic/claude-opus-5-5#max") is False
    assert compile.is_chinese_model("antigravity/gemini-4-neon#xhigh") is False

    # Standing cash open (> 0) or no zero cap: rules.cash_routes resolves via SeatCatalog.
    block_open = {**block, "pools": {"openrouter_dollars_a_day": 20}}
    opened = compile.ladder_policy(block_open, agents_dir=agents)
    assert "glm53-openrouter-prime" in opened["cash_routes"]
    assert "quick-glm53-openrouter-prime" in opened["cash_routes"]
    assert "sol-cash" not in opened["cash_routes"]

    # No rules.cash_routes or empty rules.cash_routes: no standing OpenRouter cash.
    block_empty = {**block_open, "rules": {"cash_routes": []}}
    assert compile.ladder_policy(block_empty, agents_dir=agents)["cash_routes"] == frozenset()
