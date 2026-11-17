"""Leg 22: closed logins overflow through the existing deciders, never live commands."""
import copy

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import fixture, isolated, seeded, problem, free_preferred


def overflow_fixture(f, *, reason="turn", alternative="login"):
    """One running GPT seat, a closed personal account and an admitted escape."""
    free_preferred(f)
    p = f["programs"]["programs"][0]
    p.update(hard=True, patience_hours=0, max_lines=1)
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
