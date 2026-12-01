"""P1 controlled forms and routing checks. No live native or engine effects."""
from copy import deepcopy

import pytest
import yaml

from conductor_fork_policy import (
    ACTS, ForkPolicyError, parse_on_return, select_fork, select_fork_level,
)


def episode(**changes):
    return {"adopted": True, "provider_installed": True, "context": {
        "used": 449, "window": 1000, "basis": "true model window", "at": "2026-12-01T15:00Z"},
        "job": "main", "current": {"outcome": "done"},
        "output_size": {"metric": "subtree_utf8_bytes", "bytes": 29_999,
                        "basis": "node and descendants, titles and notes", "at": "2026-12-01T15:00Z"},
        **changes}


def test_off_heavy_all_and_legacy_default():
    class OffContext(dict):
        def get(self, key, default=None):
            if key not in ("policy_selection",):
                raise AssertionError("Off must bypass hint, size, context, proof and selection reads.")
            return super().get(key, default)

    for scalar in ("off", False, yaml.safe_load("conductor_fork: off")["conductor_fork"]):
        result = select_fork(OffContext(), {"conductor_fork": scalar})
        assert not result["eligible"] and result["mode"] == "off" and result["context"] is None
    hint = {"schema_version": 1, "route": "fork"}
    for policy in ({}, {"conductor_fork": "heavy"}, {"conductor_fork": "on"},
                   {"conductor_fork": True}, yaml.safe_load("conductor_fork: on")):
        old = deepcopy(policy)
        result = select_fork(episode(on_return=hint), policy)
        assert result["eligible"] and result["mode"] == "heavy"
        assert policy == old
    all_result = select_fork(episode(context=None), {"conductor_fork": "all"})
    assert all_result["eligible"] and all_result["context"]["unavailable"]
    assert not select_fork(episode(adopted=False), {})["eligible"]
    assert not select_fork(episode(provider_installed=False), {})["eligible"]
    scoped = {"conductor_fork": {"on": ["relay"], "off": ["ordinary"]}}
    assert not select_fork(episode(), scoped)["eligible"]
    assert not select_fork(episode(policy_selection={"established":True, "applies":True}), scoped)["eligible"]
    outside = episode(policy_selection={"established": True, "applies": False, "scope": ["relay"], "value": "on"})
    assert not select_fork(outside, scoped)["eligible"]
    inside = episode(on_return=hint, policy_selection={"established": True, "applies": True,
                                                      "scope": ["relay"], "value": "on"})
    result = select_fork(inside, scoped)
    assert result["eligible"] and result["scope"] == ["relay"] and scoped == {
        "conductor_fork": {"on": ["relay"], "off": ["ordinary"]}}
    assert not select_fork(episode(), {"conductor_fork": "perhaps"})["eligible"]


def test_three_signals_and_45_percent_boundary():
    for count, eligible in ((29_999, False), (30_000, True)):
        context = episode()
        context["output_size"]["bytes"] = count
        result = select_fork(context, {})
        assert result["eligible"] is eligible
        if eligible:
            assert result["signals"][0]["basis"] == context["output_size"]
    for fraction, eligible in ((0.449, True), (0.45, False), (None, False)):
        result = select_fork(episode(context={"fraction": fraction},
                                    on_return={"schema_version": 1, "route": "fork"}), {})
        assert result["eligible"] is eligible
    for current in ({"outcome": "blocked"}, {"outcome": "contract"}, {"outcome": "PARTIAL"},
                    {"verdict": "AMEND", "findings": [{"id": "F1"}]}):
        context = episode(current=current, output_size=None)
        result = select_fork(context, {})
        assert result["eligible"] and result["signals"][0]["signal"] == "current_outcome"
        assert not select_fork({**context, "context": {"fraction": 0.45}}, {})["eligible"]
    stale = episode(prompt="blocked", title="PARTIAL", quoted_findings=["F1"], findings=["old"])
    assert not select_fork(stale, {})["eligible"]
    assert not select_fork(episode(current={"verdict": "GO", "findings": []}), {})["eligible"]
    assert not select_fork(episode(output_size={"metric": "note_characters", "bytes": 90_000}), {})["eligible"]
    assert not select_fork(episode(context=None, current={"outcome": "blocked"}), {})["eligible"]
    assert select_fork(episode(context=None, output_size=None), {"conductor_fork": "all"})["eligible"]
    assert not select_fork(episode(context=None, otherwise_eligible=False), {"conductor_fork": "all"})["eligible"]


def test_hard_changes_level_not_lane():
    ladder = {"model": "same/model", "variant": "high", "variants": ["low", "medium", "high", "xhigh", "max"]}
    for current in ({"outcome": "blocked"}, {"outcome": "contract"}):
        context = episode(context={"fraction": 0.45}, current=current)
        assert not select_fork(context, {})["eligible"]
        assert select_fork_level(context, ladder)["variant"] == "xhigh"
        assert select_fork_level(context, {**ladder, "variant": "xhigh"})["variant"] == "max"
        highest = select_fork_level(context, {**ladder, "variant": "max"})
        assert highest["variant"] == "max" and highest["model"] == ladder["model"]
        assert "No higher" in highest["reason"]
    stopped = episode(on_return={"schema_version": 1, "thread": "exact-thread", "stops": 1})
    assert select_fork_level(stopped, ladder)["variant"] == "xhigh"
    assert not select_fork(stopped, {})["eligible"]
    assert select_fork_level(episode(current={"outcome": "PARTIAL"}), ladder)["variant"] == "high"
    assert select_fork_level(episode(), ladder)["variant"] == "high"
    other = {"model": "other/model", "variant": "medium", "variants": ["low", "medium", "high"]}
    assert select_fork_level(stopped, other)["variant"] == "high"
    assert select_fork_level(stopped, {**other, "variant": "high"})["variant"] == "high"
    assert select_fork_level(stopped, {**ladder, "variant": "low"})["variant"] == "xhigh"


def test_hint_fanout_and_missing_metadata():
    hints = {"schema_version": 1, "jobs": {
        "left": {"route": "fork", "act": "RULE", "seat": "IMPLEMENTER"},
        "right": {"schema_version": 1, "route": "auto", "act": "CONSOLIDATE", "stops": 0}}}
    before = deepcopy(hints)
    assert parse_on_return(hints, job="left") == hints["jobs"]["left"]
    assert parse_on_return(hints, job="missing") == {}
    assert parse_on_return({"schema_version":1,"jobs":{"left":None}}, job="left") == {}
    assert parse_on_return({"schema_version":1,"jobs":{"left":{"route":"fork"}, "other":{"schema_version":2}}},
                           job="left") == {"route":"fork"}
    assert parse_on_return(None, job="main") == {}
    assert hints == before
    for act in ACTS:
        assert parse_on_return({"schema_version": 1, "act": act}, job="main")["act"] == act
    bad_values = ({}, {"schema_version": 2, "route": "fork"}, {"schema_version": 1, "route": "maybe"},
                  {"schema_version": 1, "act": "INFER-NEXT"}, {"schema_version": 1, "stops": -1},
                  {"schema_version": 1, "stops": True}, {"schema_version": 1, "next_job": "guessed"},
                  {"schema_version": 1, "jobs": [], "route": "fork"}, {"schema_version":1.0})
    for value in bad_values:
        with pytest.raises(ForkPolicyError) as caught:
            parse_on_return(value, job="main")
        assert caught.value.code == "invalid_on_return" and caught.value.field
        result = select_fork(episode(on_return=value), {"conductor_fork": "all"})
        assert not result["eligible"] and result["error"]["code"] == "invalid_on_return"
        assert result["hint"] == value
    assert not select_fork(episode(on_return={"schema_version": 1, "act": "HANDOVER"}),
                           {"conductor_fork": "all"})["eligible"]
    assert not select_fork(episode(on_return=hints, job="missing"), {})["eligible"]
