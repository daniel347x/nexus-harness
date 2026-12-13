"""Leg 22: closed logins overflow through the existing deciders, never live commands."""
import copy

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import fixture, isolated, seeded, problem, free_preferred
from test_oc_allocator_loop import login_fixture, duplicate_program, run_fixture, manager_result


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
        native["prices"][("gpt-6.1-sol@xhigh", "implementers")][other["id"]] = {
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
    if reason == "turn" and alternative == "login":
        # An individual account ahead of its share cannot move the fleet.
        assert "chatgpt:personal" not in p["rule"]["hard"]
        assert loop.fill_program(pr, p, loop.FillRoom(pr))["logins"]["chatgpt"] == "personal"
        return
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
    if reason == "turn":
        assert "chatgpt:personal" not in pr["programs"][0]["rule"]["hard"]
        assert loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))["logins"]["chatgpt"] == "personal"
        return
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    assert loop.fill_program(pr, pr["programs"][0], loop.FillRoom(pr))["logins"]["chatgpt"] == "work"


def test_overflow_turn_closure_survives_a_flat_look_and_clears_on_line(fixture):
    state = overflow_fixture(fixture)
    other = fixture["windows"][-1]
    elapsed = other["seconds"] - (other["resets_at"] - fixture["now"])
    other["used"] = .95 * other["limit"] * (elapsed + 4 * 3600) / other["seconds"]
    pr, _ = problem(fixture, state)
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    pr, _ = problem(fixture, state)
    assert "chatgpt:personal" in pr["programs"][0]["rule"]["hard"]
    w = fixture["windows"][0]
    w["used"] = 0
    other["used"] = 0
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
    state = overflow_fixture(fixture, reason="hard_cap")
    fixture["programs"]["programs"][0]["max_lines"] = 3
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved["lines"] = 3
    saved["seats"]["implementers"][0]["lines"] = 3
    native = fixture["prices"]["programs"]["[ap:EXAMPLE]"]
    native["prices"][("gpt-6.1-sol@xhigh", "implementers")]["chatgpt:work/weekly"].update(mean=.25, p90=.25)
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
    state = overflow_fixture(fixture, reason="hard_cap")
    pr, _ = problem(fixture, state)
    old = {"programs": [{**pr["programs"][0]["current"], "key": "[ap:EXAMPLE]", "state": "running"}]}
    fresh = {}
    answer = loop.decide(pr, old, fresh_logins=fresh)
    assert answer["decider"] == "greedy"
    assert answer["programs"][0]["logins"]["chatgpt"] == "work"
    assert fresh["[ap:EXAMPLE]"]["chatgpt"] == "work"


def plan_login_record(fixture, pool, choices):
    state, _ = login_fixture(fixture, pool)
    pr, _ = problem(fixture, state)
    p = pr["programs"][0]
    other = {**pr["windows"][0], "id": f"{pool}:work/weekly",
             "account": f"{pool}:work", "used": 0, "resets_at": pr["now"] + 72 * 3600}
    pr["windows"] = [w for w in pr["windows"] if w["id"] != other["id"]] + [other]
    rows, fresh, forecasts = [], {}, {}
    for index, (label, hours) in enumerate(choices):
        key = f"planned program {index}"
        row = {**loop.row_template(p), "key": key, "state": "running", "lines": 1,
               "seats": copy.deepcopy(p["current"]["seats"]), "logins": {pool: label}}
        rows.append(row)
        fresh[key] = {pool: label}
        forecasts[key] = [{"seat_hours": {"implementers": {(f"seat", f"{pool}:{label}"): hours}}}]
    record = {"look": pr["now"], "actions": [], "allocation": {
        "mode": "dry_run", "decider": "solver", "programs": rows, "notes": [], "needs_you": [],
        "solver": {"forecasts": forecasts}}}
    return pr, record, fresh


@pytest.mark.parametrize("pool", ["claude", "chatgpt"])
def test_overflow_selected_login_follows_plan_not_earliest_room(fixture, tmp_path, pool):
    pr, record, fresh = plan_login_record(fixture, pool, [("work", 3)])
    running = {"claude_default_for_new_work": "personal", "chatgpt_active": "personal"}
    loop.perform_login_switches(record, tmp_path / "look.json", pr, running, loop.initial_state(),
                                [], {}, fresh, set())
    assert record["login_comparisons"][pool]["target"] == "work"
    assert record["actions"][0]["target"] == "work"
    if pool == "claude":
        assert "period-0 plan" in record["actions"][0]["why"]
        assert f"{pool}:work" in record["actions"][0]["why"]
    else:
        assert "a switch moves every running GPT session" in record["actions"][0]["why"]


@pytest.mark.parametrize("hours", [(2, 8), (5, 5)])
def test_overflow_claude_most_new_work_then_earliest_reset(fixture, tmp_path, hours):
    pr, record, fresh = plan_login_record(fixture, "claude", list(zip(("personal", "work"), hours)))
    loop.perform_login_switches(record, tmp_path / "look.json", pr,
                                {"claude_default_for_new_work": "third"}, loop.initial_state(),
                                [], {}, fresh, set())
    assert record["login_comparisons"]["claude"]["target"] == "work"
    assert record["login_comparisons"]["claude"]["planned_seat_hours"] == {
        "personal": hours[0], "work": hours[1]}
    assert "most new Claude work" in record["actions"][0]["why"]
    if hours[0] == hours[1]:
        assert "earliest reset" in record["actions"][0]["why"]


def test_overflow_no_fresh_work_never_invents_a_pool_target(fixture, tmp_path):
    pr, record, _ = plan_login_record(fixture, "claude", [])
    loop.perform_login_switches(record, tmp_path / "look.json", pr,
                                {"claude_default_for_new_work": "personal"}, loop.initial_state(),
                                [], {}, {}, set())
    assert not record["actions"]
    assert record["login_comparisons"]["claude"]["target"] is None
    assert "no fresh period-0" in " ".join(record["allocation"]["notes"])


def test_overflow_reserve_line_names_current_login_and_next_look_move(fixture, tmp_path):
    pr, record, fresh = plan_login_record(fixture, "claude", [("work", 3)])
    for w in pr["windows"]:
        w["reserve_per_day"] = 10 if w["account"] == "claude:personal" else 0
    loop.perform_login_switches(record, tmp_path / "look.json", pr,
                                {"claude_default_for_new_work": "personal"}, loop.initial_state(),
                                [], {}, fresh, set())
    notes = "\n".join(record["allocation"]["notes"])
    assert "Your Claude reserve: 10 points a day on claude:personal" in notes
    assert "claude:work from the next look" in notes


@pytest.mark.parametrize("source_label", ["measured", "prior", "unmeasured"])
def test_overflow_work_has_nonzero_same_plan_prior_not_a_free_null(fixture, source_label):
    state = overflow_fixture(fixture)
    cells = fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][("gpt-6.1-sol@xhigh", "implementers")]
    cells["chatgpt:personal/weekly"].update(mean=.3, p90=.6, label=source_label)
    cells["chatgpt:work/weekly"] = {"mean": None, "p90": None, "label": "unmeasured"}
    before = copy.deepcopy(fixture["prices"])
    pr, _ = problem(fixture, state)
    cell = pr["programs"][0]["prices"][("gpt-6.1-sol@xhigh", "implementers")]["chatgpt:work/weekly"]
    assert (cell["mean"], cell["p90"]) == (.3, .6)
    assert cell["label"] == ("unmeasured" if source_label == "unmeasured" else "prior")
    assert cell["prior_from"] == "chatgpt:personal/weekly"
    assert "same-plan prior" in cell["basis"]
    assert fixture["prices"] == before
    room = loop.FillRoom(pr)
    room.release(pr["programs"][0])
    seat = next(s for s in loop.routes_for(pr["programs"][0], "implementers", pr["windows"])
                if s["account"] == "chatgpt:work")
    assert not room.take(pr["programs"][0], "implementers", seat, 1000)[0]
    route = next(r for s in plan._routes(pr, pr["programs"][0], {
        **pr["programs"][0]["ladders"]["implementers"], "ladder": "implementers"})
        for r in s["routes"] if r["account"] == "chatgpt:work")
    assert route["prices"]["chatgpt:work/weekly"] == (.3, .6)
    assert route["unknown"] == []


def test_overflow_own_work_measurement_wins_over_a_prior(fixture):
    state = overflow_fixture(fixture)
    cells = fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][("gpt-6.1-sol@xhigh", "implementers")]
    cells["chatgpt:work/weekly"] = {"mean": .7, "p90": .9, "label": "measured"}
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["prices"][("gpt-6.1-sol@xhigh", "implementers")][
        "chatgpt:work/weekly"] == cells["chatgpt:work/weekly"]


def test_overflow_rate_context_prior_keeps_the_source_account_honest(fixture):
    state = overflow_fixture(fixture)
    rates = {"rows": [{"seat": "gpt-6.1-sol@xhigh", "role": "implementer",
                       "pool": "chatgpt:personal", "unit": "points",
                       "seat_hours": 4, "weighted_seat_hours": 3, "calls": 20, "sessions": 2,
                       "pool_units": {"pooled_mean": {"value": .4, "label": "measured"}}}]}
    prices = {**fixture["prices"], "rates": rates}
    changed = loop.chatgpt_same_plan_priors(prices, fixture["windows"])
    own, prior = changed["rates"]["rows"]
    assert own == rates["rows"][0]
    assert prior["pool"] == "chatgpt:work" and prior["prior_from"] == "chatgpt:personal"
    assert prior["pool_units"]["pooled_mean"] == {"value": .4, "label": "prior"}
    assert prior["calls"] == prior["sessions"] == prior["seat_hours"] == 0
    assert prices["rates"] == rates and len(rates["rows"]) == 1


@pytest.mark.parametrize("available,expected", [
    (["low", "medium", "xhigh", "max"], "xhigh"),
    (["low", "medium"], "medium")])
def test_overflow_missing_level_uses_nearest_above_then_below_unmeasured(fixture, available, expected):
    state = overflow_fixture(fixture)
    native = fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"]
    native.pop(("gpt-6.1-sol@xhigh", "implementers"))
    native[("gpt-6.1-sol@high", "implementers")] = {
        "chatgpt:work/weekly": {"mean": None, "p90": None, "label": "unmeasured"}}
    for level in available:
        native[(f"gpt-6.1-sol@{level}", "implementers")] = {
            "chatgpt:personal/weekly": {"mean": .2, "p90": .4, "label": "measured"}}
    pr, _ = problem(fixture, state)
    cell = pr["programs"][0]["prices"][("gpt-6.1-sol@high", "implementers")]["chatgpt:work/weekly"]
    assert cell["mean"] == .2 and cell["label"] == "unmeasured"
    assert cell["prior_source_seat"] == f"gpt-6.1-sol@{expected}"


def test_overflow_no_same_model_source_stays_null_not_measured_zero(fixture):
    state = overflow_fixture(fixture)
    target = {"mean": None, "p90": None, "label": "unmeasured"}
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][("gpt-6-astra@xhigh", "findings")] = {
        "chatgpt:work/weekly": copy.deepcopy(target)}
    pr, _ = problem(fixture, state)
    assert pr["programs"][0]["prices"][("gpt-6-astra@xhigh", "findings")]["chatgpt:work/weekly"] == target
    assert "no same-model rate" in " ".join(pr["programs"][0]["notes"])


def test_overflow_two_standing_gpt_programs_move_with_the_fleet(fixture):
    state = overflow_fixture(fixture, reason="hard_cap")
    second = duplicate_program(fixture)
    state["programs"][second["key"]] = copy.deepcopy(state["programs"]["[ap:EXAMPLE]"])
    pr, _ = problem(fixture, state)
    loop.apply_login_stands(pr, state, {"chatgpt_active": "personal"})
    fresh = {}
    answer = loop.decide(pr, None, fresh_logins=fresh)
    assert all(row["state"] == "running" and row["lines"] > 0 for row in answer["programs"])
    assert {row["logins"]["chatgpt"] for row in answer["programs"]} == {"work"}
    assert {logins["chatgpt"] for logins in fresh.values()} == {"work"}
    # Every later GPT call follows the selected fleet route, not the old login.
    standing = loop.FillRoom(pr)
    assert standing.used.get("chatgpt:personal/weekly", 0) == 0
    assert standing.used["chatgpt:work/weekly"] > 0
    assert standing.logins == {} and standing.account_choices == {}


def test_overflow_retained_cast_cannot_split_the_fleet_account(fixture):
    state = overflow_fixture(fixture, reason="hard_cap")
    second = duplicate_program(fixture)
    state["programs"][second["key"]] = copy.deepcopy(state["programs"]["[ap:EXAMPLE]"])
    pr, _ = problem(fixture, state)
    first, second = pr["programs"]
    # First has to move; the second has only a full bucket on work, not another model.
    first["rule"].update(hard=["chatgpt:personal"], closed_routes={
        "chatgpt:personal": {"reason": "hard_cap", "until": pr["now"] + 3600,
                              "binding_windows": ["chatgpt:personal/weekly"], "why": "personal reached its hard cap"}})
    second["rule"].pop("closed_routes", None)
    second["rule"]["hard"] = []
    second["credit_hours"]["chatgpt:work/weekly"] = -24
    old = {"programs": [{**p["current"], "key": p["key"], "state": "running"} for p in pr["programs"]]}
    answer = loop.decide(pr, old)
    assert answer["programs"][0]["logins"]["chatgpt"] == "work"
    assert all(row["logins"].get("chatgpt") == "work" for row in answer["programs"] if row["lines"] > 0)
    assert answer["programs"][1]["lines"] == 0


def test_overflow_saved_pause_action_retains_its_binding_account(fixture, tmp_path):
    state = overflow_fixture(fixture, alternative=None)
    record, _, _ = run_fixture(fixture, tmp_path, state=state)
    action = next(a for a in record["actions"] if a["kind"] == "steer")
    assert action["wait"]["account"] == "chatgpt:personal"


def test_login_stand_switch_then_roomy_old_login_does_not_bounce(fixture, tmp_path, monkeypatch):
    state, _ = login_fixture(fixture, "claude")
    state.update(mode="dry_run", acting_on=[])
    fixture["running"]["claude_default_for_new_work"] = "third"
    old = fixture["windows"][0]
    old["used"] = 99
    fixture["prices"]["committed_p90"][old["id"]] = 2
    monkeypatch.setattr(loop, "_launch", lambda *a, **kw: manager_result())
    first, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert first["login_comparisons"]["claude"]["target"] == "personal"
    fixture["now"] += 900
    fixture["running"]["claude_default_for_new_work"] = "personal"
    old["used"] = 0
    fixture["prices"]["committed_p90"][old["id"]] = 0
    second, state, text = run_fixture(fixture, tmp_path, state=state)
    assert loop.pool_login_targets(second["problem"])[0]["claude"] == "third"
    # The last-allocation fallback already retains personal, so there is no
    # fresh login advice to repeat; it must not bounce back to third.
    assert second["login_comparisons"]["claude"]["target"] is None
    assert second["allocation"]["programs"][0]["logins"]["claude"] == "personal"
    assert "six-hour login stand" in text
    assert state["login_stands"]["claude"]["selected"] == "personal"
    assert state["login_stands"]["claude"]["since"] == fixture["now"]
    # The input hold expires without imposing a zero-gain seat-value veto.
    fixture["now"] += 6 * 3600
    third, _, _ = run_fixture(fixture, tmp_path, state=state)
    assert not third["problem"]["login_stability"]["claude"]["held"]


def test_login_stand_paced_bucket_forces_overflow_and_names_it(fixture):
    state, _ = login_fixture(fixture, "claude")
    saved = state["programs"]["[ap:EXAMPLE]"]
    saved.update(state="paused", lines=0, logins={"claude": "personal"}, running_accounts=["claude:personal"],
                 credit_hours={"claude:personal/weekly": -24})
    state["login_stands"] = {"claude": {"selected": "personal", "since": fixture["now"] - 60}}
    pr, _ = problem(fixture, state)
    loop.apply_login_stands(pr, state, {"claude_default_for_new_work": "personal"})
    row = loop.decide(pr, None)["programs"][0]
    assert row["state"] == "running" and row["logins"]["claude"] == "third"
    assert "would wait (0 instead of 1 lines)" in row["why"]
    assert pr["login_stability"]["claude"]["forced"]


def test_login_room_counts_p90_standing_and_inflight_not_mean(fixture):
    state, _ = login_fixture(fixture, "claude")
    pr, _ = problem(fixture, state)
    w = pr["windows"][0]
    w.update(used=90, in_flight_p90=2)
    room = loop.FillRoom(pr)
    room.own = {("[ap:EXAMPLE]", w["id"]): [(1, 4)]}
    room.used = {w["id"]: 1}
    room.external_committed = {}
    reading = loop.pool_login_room(pr, room, w["account"])
    assert not reading["available"]  # 90 + 2 + 4 exceeds 95, despite a mean of only 1.
    assert reading["readings"][0]["standing_p90"] == 4
    assert reading["readings"][0]["in_flight_p90"] == 2


@pytest.mark.parametrize("current_state", ["running", "paused"])
def test_overflow_an_open_route_keeps_the_positive_standing_floor(fixture, monkeypatch, current_state):
    state = overflow_fixture(fixture, reason="hard_cap")
    state["programs"]["[ap:EXAMPLE]"]["seats"] = {}
    if current_state == "paused":
        state["programs"]["[ap:EXAMPLE]"].update(
            state="paused", lines=0, wait={"reason": "hard_cap", "account": "chatgpt:personal",
                                         "until": fixture["now"] + 4 * 3600})
    p = fixture["programs"]["programs"][0]
    for name in ("findings", "support"):
        p["ladders"][name] = {**copy.deepcopy(p["ladders"]["implementers"]), "roles": [name], "exposure": 0}
        fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][(f"gpt-6.1-sol@xhigh", name)] = {
            w["id"]: {"mean": 0, "p90": 0, "label": "measured"} for w in fixture["windows"]}
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][
        ("gpt-6.1-sol@xhigh", "implementers")]["chatgpt:work/weekly"].update(mean=10, p90=10)
    pr, _ = problem(fixture, state)
    actual = loop.importlib.import_module
    monkeypatch.setattr(loop.importlib, "import_module",
                        lambda name: plan if name == "oc_allocator_plan" else actual(name))
    answer = loop.decide(pr, None)
    assert answer["decider"] == "solver"
    row = answer["programs"][0]
    assert row["state"] == "running" and row["lines"] > 0
    assert row["logins"]["chatgpt"] == "work"


def test_overflow_prior_adapter_leaves_other_accounts_for_native_join(fixture):
    state = overflow_fixture(fixture, alternative="model")
    cell = {"mean": None, "p90": None, "label": "unmeasured"}
    fixture["prices"]["programs"]["[ap:EXAMPLE]"]["prices"][("glm-5.3@max", "implementers")][
        "zai:main/weekly"] = copy.deepcopy(cell)
    fixture["prices"]["rates"] = {"rows": [{
        "seat": "glm-5.3@max", "role": "implementer", "pool": "zai:main", "unit": "credits",
        "weighted_seat_hours": 1, "pool_units": {"pooled_mean": {"value": .1, "label": "measured"}}}]}
    adapted = loop.chatgpt_same_plan_priors(fixture["prices"], fixture["windows"], fixture["programs"])
    assert adapted["programs"]["[ap:EXAMPLE]"]["prices"][("glm-5.3@max", "implementers")]["zai:main/weekly"] == cell
    # Leg 27's general native join may fill this cell, but only from Z.ai's own
    # measured credits, never from another pool's same-plan prior.
    pr, _ = problem(fixture, state)
    native = pr["programs"][0]["prices"][("glm-5.3@max", "implementers")]["zai:main/weekly"]
    assert native["mean"] == .1 and native["p90"] > native["mean"]
    assert native["label"] == "prior" and "prior_from" not in native
