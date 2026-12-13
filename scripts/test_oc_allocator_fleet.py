"""Leg 26: one ChatGPT login, reset-local funding, and no live actions."""
import copy
import json

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
import oc_allocator_price as price
from test_oc_allocator_plan import NOW, SOL, GLM, window, seat, program, problem


def fleet_problem(*, used=43, second=True):
    """Personal is ahead of its own line; the fleet is behind its combined line."""
    windows = [window("chatgpt:personal", reset=120, used=used)]
    if second:
        windows.append(window("chatgpt:work", reset=122))
    windows.append(window("zai:main", unit="credits"))
    programs = []
    for index in range(2):
        p = program(f"program {index}", work=12, choices=[seat(SOL, "chatgpt")])
        p.update(state="running", max_lines=1, queue_place=index + 1, share=.5)
        p["rule"].update(lines=1)
        p["current"].update(lines=1, logins={"chatgpt": "personal"},
                            seats={"implementers": [{"agent": SOL, "seat": SOL, "lines": 1}]})
        p["running_accounts"] = ["chatgpt:personal"]
        programs.append(p)
    result = problem(programs, windows, horizon=12)
    for p in result["programs"]:
        p["prices"][(SOL, "implementers")] = {
            w["id"]: {"mean": .24, "p90": .24, "label": "measured"}
            for w in result["windows"] if w["pool"] == "chatgpt"}
    return result


def rule_state(pr):
    state = loop.initial_state()
    for p in pr["programs"]:
        state["programs"][p["key"]] = {
            **copy.deepcopy(p["current"]), "state": "running",
            "credit_hours": {}, "credit_at_last_change": {}, "credit_rates": {}}
    state["login_stands"] = {"chatgpt": {"selected": "personal", "since": NOW - 60}}
    state["pools"] = {w["account"]: {"ahead_hours_last": 1000} for w in pr["windows"]}
    return state


def prepare(pr):
    state = rule_state(pr)
    loop.apply_rules(pr, state)
    loop.apply_login_stands(pr, state, {"chatgpt_active": "personal"})
    return state


def test_fleet_f1_manager_case_has_no_account_pace_switch():
    pr = fleet_problem()
    assert loop.window_ahead(pr["windows"][0], NOW, .95) > 3
    prepare(pr)
    for p in pr["programs"]:
        assert not p["rule"].get("closed_routes", {}).get("chatgpt:personal")
    answer = loop.greedy_fill(pr)
    assert all(r["lines"] == 1 and r["logins"]["chatgpt"] == "personal"
               for r in answer["programs"])
    native = plan.solve(pr, time_limit=20)
    assert native.get("schema") == "seat-allocation/2", native
    assert all(r["lines"] == 1 and r["logins"]["chatgpt"] == "personal"
               for r in native["programs"])


def test_fleet_f2_threshold_moves_all_standing_work_once(monkeypatch):
    pr = fleet_problem(used=95)
    prepare(pr)
    monkeypatch.setattr(loop.importlib, "import_module", lambda name: plan if name == "oc_allocator_plan"
                        else __import__(name))
    answer = loop.decide(pr, None)
    assert {r["logins"]["chatgpt"] for r in answer["programs"]} == {"work"}
    room = loop.FillRoom(pr)
    assert room.used.get("chatgpt:personal/weekly", 0) == 0
    assert room.used["chatgpt:work/weekly"] == pytest.approx(2.88)
    assert sum(room.used.get(w["id"], 0) for w in pr["windows"] if w["pool"] == "chatgpt") == pytest.approx(2.88)
    # In-flight calls do not move with the next call's login.
    pr["windows"][0]["in_flight_p90"] = .3
    assert pr["windows"][0]["in_flight_p90"] == .3


def test_fleet_f2_preview_standing_calls_follow_the_same_selector():
    pr = fleet_problem(used=95)
    preview = pr["programs"][1]
    preview["preview_only"] = True
    prepare(pr)
    answer = loop.decide(pr, None)
    assert answer["decider"] == "solver"
    profiles = answer["solver"]["standing_profiles"][preview["key"]]
    assert sum(r["mean"] for r in profiles.get("chatgpt:personal/weekly", [])) == 0
    assert sum(r["mean"] for r in profiles["chatgpt:work/weekly"]) == pytest.approx(1.44)


def test_fleet_preview_residue_adds_to_standing_in_the_physical_row():
    pr = fleet_problem()
    pr["programs"][1]["preview_only"] = True
    pr["windows"][0]["committed_p90"] = 3.08
    pr["chatgpt_fleet"] = {"account": "chatgpt:work"}
    model = plan._build_model(pr, relaxed=True)
    selector = model.names.index("ChatGPT selector|chatgpt:work")
    row = next(r for r in model.rows if r.name.startswith(
        "ChatGPT physical p90|chatgpt:work/weekly|") and r.name.endswith("mean relaxation"))
    assert row.terms[selector] == pytest.approx(1.64)


def test_fleet_selector_holds_a_roomy_observed_account_even_after_six_hours(monkeypatch):
    pr = fleet_problem()
    state = rule_state(pr)
    state["login_stands"]["chatgpt"] = {"selected": "work", "since": NOW - 24 * 3600}
    loop.apply_rules(pr, state)
    loop.apply_login_stands(pr, state, {"chatgpt_active": "work"})
    actual = loop._decide_once
    budgets = []
    def counted(*args, **kwargs):
        budgets.append(kwargs["time_limit"])
        return actual(*args, **kwargs)
    monkeypatch.setattr(loop, "_decide_once", counted)
    answer = loop.decide(pr, None)
    assert {r["logins"]["chatgpt"] for r in answer["programs"]} == {"work"}
    assert pr["chatgpt_fleet"]["account"] == "chatgpt:work"
    assert not pr["login_stability"]["chatgpt"]["forced"]
    assert len(budgets) == 2 and 0 <= budgets[1] <= budgets[0]
    assert "a switch moves every running GPT session" in answer["notes"][-1]


def test_fleet_f3_solver_fill_and_kernel_share_the_combined_bucket():
    pr = fleet_problem()
    p = pr["programs"][0]
    # 1.44 points needs more than personal's own half-share, but fits the fleet's.
    personal = pr["windows"][0]
    assert personal["paced_room"][0] * p["share"] < 1.44
    room = loop.FillRoom(pr)
    room.release(p)
    route = next(r for r in loop.routes_for(p, "implementers", pr["windows"])
                 if r["account"] == "chatgpt:personal")
    assert room.take(p, "implementers", route, 6)[0]
    profiles = {personal["id"]: [{"start": NOW, "end": NOW + 6 * 3600, "mean": 1.44, "p90": 1.44}]}
    check = price.fits_now({**p["current"], "program": p["key"]},
                          {"now": NOW, "windows": pr["windows"], "periods": pr["periods"], "program": p},
                          profiles)
    assert check["fits"], check
    rates = {w["id"]: {"mean": .24 if w["id"] == personal["id"] else 0,
                      "p90": .24 if w["id"] == personal["id"] else 0} for w in pr["windows"]}
    envelope = price._capacity(p["current"], p,
        {"now": NOW, "windows": pr["windows"], "horizon_hours": 12, "periods": pr["periods"]},
        rates, 1, 6)
    assert envelope[3] == pytest.approx(NOW + 6 * 3600, rel=0, abs=1e-4)
    assert envelope[4][personal["id"]][0]["mean"] == pytest.approx(1.44)
    answer = plan.solve(pr, time_limit=20)
    assert answer.get("schema") == "seat-allocation/2", answer
    first = answer["solver"]["forecasts"][p["key"]][0]
    assert first["primary_hours"] == pytest.approx(6)
    assert answer["programs"][0]["logins"]["chatgpt"] == "personal"


@pytest.mark.parametrize("engine", ["solver", "fill", "kernel", "price"])
def test_fleet_f3_each_engine_rejects_the_old_account_bucket(engine):
    pr = fleet_problem()
    p, personal = pr["programs"][0], pr["windows"][0]
    context = {"now": NOW, "windows": pr["windows"], "periods": pr["periods"],
               "horizon_hours": 12, "program": p}
    profile = {personal["id"]: [{"start": NOW, "end": NOW + 6 * 3600, "mean": 1.44, "p90": 1.44}]}
    if engine == "kernel":
        assert price.fits_now(p["current"], context, profile)["fits"]
    elif engine == "price":
        rates = {w["id"]: {"mean": .24 if w["id"] == personal["id"] else 0,
                          "p90": .24 if w["id"] == personal["id"] else 0} for w in pr["windows"]}
        result = price._capacity(p["current"], p, context, rates, 1, 6)
        assert result[3] == pytest.approx(NOW + 6 * 3600, rel=0, abs=1e-4)
        assert result[4][personal["id"]][0]["mean"] == pytest.approx(1.44)
    elif engine == "fill":
        room = loop.FillRoom(pr)
        room.release(p)
        route = next(r for r in loop.routes_for(p, "implementers", pr["windows"])
                     if r["account"] == personal["account"])
        assert room.take(p, "implementers", route, 6)[0]
    else:
        result = plan.solve(pr, time_limit=20)
        assert result.get("schema") == "seat-allocation/2", result
        assert result["solver"]["forecasts"][p["key"]][0]["primary_hours"] == pytest.approx(6)


def test_fleet_f4_reset_local_components_expire_without_refund():
    pr = fleet_problem()
    personal, work = pr["windows"][:2]
    personal.update(resets_at=NOW + 3600, seconds=168 * 3600, used=94)
    work.update(resets_at=NOW + 10 * 3600, used=95)
    for w in (personal, work):
        w["paced_room"] = []
    p = pr["programs"][0]
    p["share"] = 1
    p["credit_hours"] = {personal["id"]: 24}
    owner = loop.ChatGPTFleet(pr)
    components = owner.components(NOW + 2 * 3600, p)
    old = next(c for c in components if c["window"] == personal["id"] and c["initial"])
    assert old["reset"] == NOW + 3600 and old["account"] == "chatgpt:personal"
    # A physical work route may draw on combined funding before personal resets.
    before = {work["id"]: [{"start": NOW, "end": NOW + 3600, "mean": 1, "p90": 1}]}
    assert owner.check(before, p)["fits"]
    # That same expiring funding cannot pay a later call after the reset.
    after = {work["id"]: [{"start": NOW + 3600, "end": NOW + 2 * 3600, "mean": 1, "p90": 1}]}
    assert not owner.check(after, p)["fits"]
    # Spending before the reset does not create a second copy after it.
    assert not owner.check({work["id"]: before[work["id"]] + after[work["id"]]}, p)["fits"]
    assert p["credit_hours"][personal["id"]] == 24


def test_fleet_kernel_moves_other_standing_calls_without_counting_its_own_twice():
    pr = fleet_problem()
    personal, work = pr["windows"][:2]
    personal.update(used=0, resets_at=NOW + 6 * 3600, paced_room=[])
    work.update(used=0, resets_at=NOW + 24 * 3600, paced_room=[])
    p = pr["programs"][0]
    p.update(share=1, credit_hours={personal["id"]: 24, work["id"]: 24})
    context = {**pr, "program": p}
    requested = {work["id"]: [{"start": NOW, "end": NOW + 6 * 3600, "mean": 94, "p90": 94}]}
    before = copy.deepcopy(context)
    check = price.fits_now({**p["current"], "logins": {"chatgpt": "work"}}, context, requested)
    assert not check["fits"] and check["refused_by"] == work["id"]
    assert check["short_by"]["amount"] == pytest.approx(.44)
    assert context == before
    # Its own old calls are replaced, not added to its new 94-point plan.
    context = {**context, "programs": [p]}
    assert price.fits_now({**p["current"], "logins": {"chatgpt": "work"}}, context, requested)["fits"]


def test_fleet_kernel_keeps_hard_cap_priority_when_funding_is_also_empty():
    pr = fleet_problem()
    for w in pr["windows"][:2]:
        w.update(used=100, paced_room=[])
    p = pr["programs"][0]
    profile = {"chatgpt:personal/weekly": [
        {"start": NOW, "end": NOW + 6 * 3600, "mean": 1, "p90": 1}]}
    check = price.fits_now(p["current"], {"now": NOW, "windows": pr["windows"], "program": p}, profile)
    assert not check["fits"] and check["rule"] == "hard_cap"


def test_fleet_f5_non_chatgpt_kernel_is_byte_identical():
    pr = fleet_problem()
    other = pr["windows"][-1]
    p = pr["programs"][0]
    profile = [{"start": NOW, "end": NOW + 6 * 3600, "mean": 1, "p90": 1.2}]
    cuts = [NOW, NOW + 6 * 3600, NOW + 12 * 3600]
    before = price._window_refusal(other, profile, p, NOW, cuts)
    # Fleet annotations must not change another provider's exact refusal.
    marked = {**copy.deepcopy(other), "chatgpt_fleet": {"selected": "chatgpt:work"}}
    assert json.dumps(price._window_refusal(marked, profile, p, NOW, cuts), sort_keys=True) == json.dumps(
        before, sort_keys=True)


def test_fleet_throttle_why_names_the_combined_credit():
    pr = fleet_problem()
    p = pr["programs"][0]
    p["max_lines"] = p["current"]["lines"] = 3
    state = rule_state(pr)
    saved = state["programs"][p["key"]]
    saved["credit_hours"] = {"chatgpt:personal/weekly": -24, "chatgpt:work/weekly": 0}
    saved["credit_rates"] = {w["id"]: max(0, loop.line_rate(w, NOW, .95) or 0) * p["share"]
                             for w in pr["windows"]}
    loop.apply_rules(pr, state)
    assert p["rule"]["lines"] == 2
    assert "ChatGPT fleet line-scaling credit" in p["rule"]["why"]


def test_fleet_f5_single_account_keeps_original_solver_rows():
    pr = fleet_problem(second=False)
    model = plan._build_model(pr, relaxed=True)
    names = [r.name for r in model.rows]
    assert any(n.startswith("bucket mean|") and "chatgpt:personal/weekly" in n for n in names)
    assert not any(n.startswith("ChatGPT fleet") for n in names)


def test_fleet_any_number_of_accounts_keeps_one_physical_route():
    pr = fleet_problem()
    third = {**copy.deepcopy(pr["windows"][1]), "id": "chatgpt:third/weekly",
             "account": "chatgpt:third", "resets_at": NOW + 124 * 3600}
    pr["windows"].append(third)
    for p in pr["programs"]:
        p["prices"][(SOL, "implementers")][third["id"]] = {"mean": .24, "p90": .24, "label": "measured"}
    prepare(pr)
    answer = loop.decide(pr, None)
    assert {r["logins"]["chatgpt"] for r in answer["programs"]} == {"personal"}
    assert len(loop.ChatGPTFleet(pr).accounts) == 3
