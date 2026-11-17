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


@pytest.mark.parametrize(("exception", "company", "expected_notes"), [
    ({"only": ["grok"]}, False, 1),
    ({"only": ["grok"], "care": 8}, False, 1),
    ({"only": ["grok"], "care": "open"}, False, 0),
    ({"only": ["sol", "grok"]}, False, 0),
    ({"only": []}, False, 0),
    ({"only": ["missing-seat"]}, False, 0),
    ({"only": ["sol"], "never": ["sol"]}, False, 0),
    ({"only": ["glm"]}, True, 0),
    ({"only": ["grok"], "care": "strict"}, False, 0),
])
def test_care_empty_list_note_is_specific_to_its_cause(statements, agents, exception, company, expected_notes):
    data = statements["programs"]["[ap:P]"]
    data.update(company_facing=company)
    data["policy"]["exceptions"] = {"builders": exception}
    p = run(statements, agents)["programs"][0]
    notes = [note for note in p["notes"] if "empties the named only list" in note]
    assert len(notes) == expected_notes
    if expected_notes:
        assert notes == [
            f"fixture ([ap:P].builders): care {p['ladders']['builders']['care']} "
            f"(importance {p['ladders']['builders']['importance']}) empties the named only list [\"grok\"]."
        ]
        assert seats(p) == []


def test_care_empty_role_list_note_names_the_role_and_effective_care(statements, agents):
    statements["programs"]["[ap:P]"]["policy"].update(
        care="open", exceptions={"implementer": {"only": ["grok"], "care": "careful"}})
    p = run(statements, agents)["programs"][0]
    assert p["notes"] == [
        'fixture ([ap:P].implementer): care careful (importance 8) empties the named only list ["grok"].'
    ]
    assert p["role_overrides"]["implementer"]["seats"] == []
    assert len(seats(p)) == 3


def test_care_empty_note_does_not_blame_care_for_a_never_rating(statements, agents):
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
    (tmp_path / "statements.json").write_text(json.dumps(statements), encoding="utf-8")
    assert compile.main(["--agents-dir", str(agents)]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "allocator-programs/1"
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
