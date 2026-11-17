"""Leg 22: closed logins overflow through the existing deciders, never live commands."""
import copy

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import fixture, isolated, seeded, problem, free_preferred
from test_oc_allocator_loop import login_fixture


def overflow_fixture(f, *, reason="turn", alternative="login"):
    """One running GPT seat, a closed personal account and an admitted escape."""
    free_preferred(f)
    p = f["programs"]["programs"][0]
    p.update(hard=True, patience_hours=1, max_lines=1)
    native = f["prices"]["programs"][p["key"]]
    native["backlog_line_hours"] = 12
    w = f["windows"][0]
    hours = w["seconds"] / 3600
    elapsed = hours - (w["resets_at"] - f["now"]) / 3600
    w["used"] = .95 * w["limit"] * (elapsed + 4) / hours
    if reason == "hard_cap":
        w["used"] = 99
        f["prices"]["committed_p90"][w["id"]] = 2
    if alternative == "login":
        other = {**w, "id": "chatgpt:work/weekly", "account": "chatgpt:work",
                 "used": 0, "committed_p90": 0, "resets_at": f["now"] + 96 * 3600}
        f["windows"].append(other)
        native["prices"]["gpt-6.1-sol@xhigh|implementers"][other["id"]] = {
            "mean": .1, "p90": .1, "label": "measured"}
        p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
    elif alternative is None:
        p["ladders"]["implementers"]["seats"] = p["ladders"]["implementers"]["seats"][:1]
    state = seeded(f, running=True)
    state["pools"][w["account"]]["ahead_hours_last"] = 0
    state["programs"][p["key"]].update(
        running_accounts=[w["account"]], logins={"chatgpt": "personal"},
        seats={"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}]},
        since=f["now"] - 60)
    return state


@pytest.mark.parametrize("reason", ["turn", "hard_cap"])
@pytest.mark.parametrize("alternative", ["login", "model"])
def test_overflow_closes_route_not_program_and_lifts_stand(fixture, reason, alternative):
    state = overflow_fixture(fixture, reason=reason, alternative=alternative)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    assert not p["rule"].get("pause")
    assert "chatgpt:personal" in p["rule"]["hard"]
    assert p["rule"]["closed_routes"]["chatgpt:personal"]["reason"] == reason
    row = loop.fill_program(pr, p, loop.FillRoom(pr))
    assert row["state"] == "running" and row["lines"] == 1
    if alternative == "login":
        assert row["logins"]["chatgpt"] == "work"
    else:
        assert row["seats"]["implementers"][0]["agent"] == "glm53sub-max"
    before = copy.deepcopy(row)
    assert loop.keep_stable(row, p, pr["language"]["defaults"], pr["now"],
                            windows=pr["windows"]) == before
    assert loop.forced_accounts(p, pr["windows"], row) == {"chatgpt:personal"}
    route = plan._routes(pr, p, {**p["ladders"]["implementers"], "ladder": "implementers"})[0]["routes"][0]
    assert not plan._route_allowed(pr, p, route, "gpt-6.1-sol@xhigh", pr["now"], 0)
    assert plan._route_allowed(pr, p, route, "gpt-6.1-sol@xhigh", pr["periods"][0]["end"], 1)


@pytest.mark.parametrize("reason", ["turn", "hard_cap"])
def test_overflow_saved_wait_closes_login_without_repausing(fixture, reason):
    state = overflow_fixture(fixture, reason=reason)
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved.update(state="paused", lines=0,
                 wait={"reason": reason, "until": fixture["windows"][0]["resets_at"],
                       "account": "chatgpt:personal", "window": "chatgpt:personal/weekly"})
    state["pools"]["chatgpt:personal"]["ahead_hours_last"] = 1000
    pr, _ = problem(fixture, state)
    assert not pr["programs"][0]["rule"].get("pause")
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    assert loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))["logins"]["chatgpt"] == "work"


def test_overflow_turn_closure_survives_a_flat_look_and_clears_on_line(fixture):
    state = overflow_fixture(fixture)
    pr, _ = problem(fixture, state)
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    pr, _ = problem(fixture, state)
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    w = fixture["windows"][0]
    w["used"] = 0
    pr, _ = problem(fixture, state)
    assert "chatgpt:personal" not in pr["programs"][0]["rule"]["hard"]


@pytest.mark.parametrize("reason", ["turn", "hard_cap"])
@pytest.mark.parametrize("decider", ["greedy", "solver"])
def test_overflow_waits_by_rank_only_after_all_routes_fail(fixture, monkeypatch, reason, decider):
    state = overflow_fixture(fixture, reason=reason, alternative=None)
    pr, _ = problem(fixture, state)
    if decider == "solver":
        actual = loop.importlib.import_module
        monkeypatch.setattr(loop.importlib, "import_module",
                            lambda name: plan if name == "oc_allocator_plan" else actual(name))
    old = {"programs": [{**pr["programs"][0]["current"], "key": "[ap:EXAMPLE]", "state": "running"}]}
    answer = loop.decide(pr, old)
    assert answer["decider"] == decider
    row = answer["programs"][0]
    assert row["state"] == "paused" and row["lines"] == 0
    assert not row["seats"] and not row["role_seats"]
    assert row["wait"]["reason"] == reason
    assert row["wait"]["account"] == "chatgpt:personal"
    assert row["wait"]["window"] == "chatgpt:personal/weekly"
    assert "waits by rank" in row["why"] and "chatgpt:personal" in row["why"]
    assert loop.change_for(row, pr["programs"][0], pr["now"])["verb"] == "pause"


@pytest.mark.parametrize("decider", ["greedy", "solver"])
def test_overflow_one_line_fits_before_any_pause(fixture, monkeypatch, decider):
    state = overflow_fixture(fixture)
    fixture["programs"]["programs"][0]["max_lines"] = 3
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved["lines"] = 3
    saved["seats"]["implementers"][0]["lines"] = 3
    native = fixture["prices"]["programs"]["[ap:EXAMPLE]"]
    native["prices"]["gpt-6.1-sol@xhigh|implementers"]["chatgpt:work/weekly"].update(mean=.25, p90=.25)
    pr, _ = problem(fixture, state)
    if decider == "solver":
        actual = loop.importlib.import_module
        monkeypatch.setattr(loop.importlib, "import_module",
                            lambda name: plan if name == "oc_allocator_plan" else actual(name))
    answer = loop.decide(pr, None)
    row = answer["programs"][0]
    assert row["state"] == "running" and row["lines"] > 0
    if decider == "greedy":
        assert row["lines"] == 1
    else:
        # A solver line is a cap, not six hours of mandatory continuous work.
        actual_hours = answer["solver"]["forecasts"]["[ap:EXAMPLE]"][0]["primary_hours"]
        assert 0 < actual_hours < 12
    assert row["logins"]["chatgpt"] == "work" and not row["wait"]


def test_overflow_fallback_never_restores_a_closed_historical_login(fixture):
    state = overflow_fixture(fixture)
    pr, _ = problem(fixture, state)
    old = {"programs": [{**pr["programs"][0]["current"], "key": "[ap:EXAMPLE]", "state": "running"}]}
    fresh = {}
    answer = loop.decide(pr, old, fresh_logins=fresh)
    assert answer["decider"] == "greedy"
    assert answer["programs"][0]["logins"]["chatgpt"] == "work"
    assert fresh["[ap:EXAMPLE]"]["chatgpt"] == "work"
