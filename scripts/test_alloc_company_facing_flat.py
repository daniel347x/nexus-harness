"""The live page's nested company_facing sub-ladder imports as one ordered company_facing tier."""
from __future__ import annotations

from engine.alloc import migrate


def test_a_nested_company_facing_flattens_in_walk_order():
    body = {"roles": ["helper"], "preferred": ["ds41go-flash"],
            "company_facing": {"preferred": ["grok47sub-xhigh"], "acceptable": ["haiku55-xhigh", "neon-xhigh"],
                               "last_resort": ["sol61-xhigh", "neon-xhigh"]}}
    errors: list = []
    out = migrate._ladder_rows("boom_gatherers", body, "global", "*", errors)
    assert errors == []
    facing = [r["agent"] for r in out["rungs"] if r["tier"] == "company_facing"]
    assert facing == ["grok47sub-xhigh", "haiku55-xhigh", "neon-xhigh", "sol61-xhigh"]
    assert [r["ordinal"] for r in out["rungs"] if r["tier"] == "company_facing"] == [0, 1, 2, 3]


def test_a_flat_company_facing_list_still_imports():
    errors: list = []
    out = migrate._ladder_rows("helpers", {"roles": [], "company_facing": ["haiku55-max"]}, "global", "*", errors)
    assert errors == [] and [r["agent"] for r in out["rungs"]] == ["haiku55-max"]
