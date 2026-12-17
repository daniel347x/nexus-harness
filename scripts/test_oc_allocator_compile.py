"""Unit tests for kept pure vocabularies, ladder_policy, and SeatCatalog in oc_allocator_compile."""
from __future__ import annotations

import copy
from datetime import date, datetime
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_allocator_compile as compile  # noqa: E402
import oc_backend  # noqa: E402


def test_language_vocabularies_have_no_defaults_or_ordinary():
    assert set(compile.LANGUAGE) == {"classes", "care"}
    assert set(compile.LANGUAGE["classes"]) == {"critical", "important", "background"}
    assert "ordinary" not in compile.LANGUAGE["classes"]
    assert "defaults" not in compile.LANGUAGE
    assert set(compile.LANGUAGE["care"]) == {"strict", "careful", "flexible", "open"}


@pytest.mark.parametrize("word,number", [("strict", 10), ("careful", 8), ("flexible", 5), ("open", 2)])
def test_care_value_words_and_numbers_agree(word, number):
    assert compile.care_value(word) == (word, number)
    assert compile.care_value(number) == (word, number)
    with pytest.raises(ValueError):
        compile.care_value("invalid")
    with pytest.raises(ValueError):
        compile.care_value(0)
    with pytest.raises(ValueError):
        compile.care_value(True)


def test_jsonable_normalizes_dates_sets_and_non_finite():
    payload = {"d": date(2026, 12, 15), "dt": datetime(2026, 12, 15, 12, 0), "s": {"b", "a"}, "inf": float("inf")}
    out = compile._jsonable(payload)
    assert out == {"d": "2026-12-15", "dt": "2026-12-15T12:00:00", "s": ["a", "b"], "inf": "inf"}


@pytest.mark.parametrize("effort", ["xhigh", "high"])
def test_native_levels_resolve_independently_in_both_launch_modes(effort):
    catalog = compile.SeatCatalog()
    alias = f"quick-neon-{effort}"
    declared = {
        "agent": alias,
        "seat": f"gemini-4-neon@{effort}",
        "model": "antigravity/gemini-4-neon",
        "pool": "neon",
        "launch": ["quick", "conductor"],
    }
    for name in (alias, f"neon-{effort}", f"gemini-4-neon@{effort}"):
        assert catalog.resolve(name) == [declared]
        for mode in ("quick", "conductor"):
            assert catalog.resolve(name, launch=mode) == [{**declared, "launch": mode}]


@pytest.mark.parametrize("declared", [None, "quick", ["quick"]])
def test_quick_only_native_entry_stays_quick_even_on_conductor_ladder(monkeypatch, declared):
    entry = {"backend": "antigravity", "model": "gemini-4-quickonly", "effort": "high", "family": "neon"}
    if declared is not None:
        entry["launch"] = declared
    registry = {"quick-only-seat": entry}
    monkeypatch.setattr(oc_backend, "native_quick_workers", lambda: copy.deepcopy(registry))
    catalog = compile.SeatCatalog()
    expected = {
        "agent": "quick-only-seat",
        "seat": "gemini-4-quickonly@high",
        "model": "antigravity/gemini-4-quickonly",
        "pool": "neon",
        "launch": "quick",
    }
    assert catalog.resolve("quick-only-seat") == [expected]
    assert catalog.resolve("quick-only-seat", launch="conductor") == [expected]


@pytest.mark.parametrize("bad_launch", [[], "sideways", ["quick", "bogus"], 42])
def test_invalid_native_launch_declaration_is_rejected(monkeypatch, bad_launch):
    registry = {
        "quick-bad": {
            "backend": "antigravity",
            "model": "gemini-4-bad",
            "effort": "high",
            "family": "neon",
            "launch": bad_launch,
        }
    }
    monkeypatch.setattr(oc_backend, "native_quick_workers", lambda: copy.deepcopy(registry))
    with pytest.raises(ValueError):
        compile.SeatCatalog().resolve("quick-bad")


def test_seat_catalog_rejects_md_directory_and_resolves_registered_agents(tmp_path: Path):
    with pytest.raises(ValueError, match="retired"):
        compile.SeatCatalog(tmp_path)

    catalog = compile.SeatCatalog()
    sol = catalog.resolve("sol61-xhigh")
    assert len(sol) == 1
    assert sol[0]["model"] == "openai/gpt-6.1-sol"
    assert sol[0]["pool"] == "chatgpt"
    assert catalog.resolve("nonexistent-seat-xyz") == []


def test_ladder_policy_exports_three_tiers_and_normalized_roles_only():
    block = {
        "seat_ladders": {
            "implementers": {
                "preferred": ["sol61-xhigh"],
                "acceptable": ["opus55-xhigh"],
                "last_resort": ["grok47sub-high"],
                "no_chinese": 1,
                "source": "dan",
            }
        },
        "roles": {
            "IMPLEMENTER": "implementers",
            "wall-clock optimizer": "implementers",
        },
    }
    policy = compile.ladder_policy(block)
    assert set(policy) == {"ladders", "roles"}
    assert set(policy["ladders"]["implementers"]) == {"preferred", "acceptable", "last_resort"}
    assert policy["roles"]["implementer"] == "implementers"
    assert policy["roles"]["wall-clock optimizer"] == "implementers"
    assert policy["roles"]["wall clock optimizer"] == "implementers"

    assert compile.ladder_policy({"seat_ladders": {}})["roles"] is None
    with pytest.raises(ValueError, match="mapping"):
        compile.ladder_policy({"seat_ladders": {}, "roles": ["bad"]})


def test_retired_compiler_symbols_are_gone():
    for retired in ("compile_programs", "resolve_demand", "compile_from_room", "main", "state_dir", "is_chinese_model", "role_ladder"):
        assert not hasattr(compile, retired), f"retired symbol {retired!r} still present"
