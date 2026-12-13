"""Whole-seat targets yield without changing native limits, buckets or feasible answers."""
import copy
import time
from types import SimpleNamespace

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_plan import GLM, kernel_check, problem, program, seat, solver, window


FEASIBLE_BASE_SHA256 = "083bb8ed0f45806c529009721d8d31ffa32c54e2aafa3b228e0f42e0503836a1"
FEASIBLE_WO1_METADATA = {
    "authorization": "[ap:9MKQ98]",
    "original_sha256": "7812b7491b5a172755cc8cf7ff6a3308bc8c0e5da5622087625569853ddfa3ee",
    "field_diffs": "oc-scratch/opencode-companion/seat-allocator-MDQ6N8/chain2/wo1/rounding/diff.json",
    "diff_sha256": "4952b79fcff705af236a884aa69baef620fcaff4790fd6fcbeaf908a9d23dccf",
    "changed_paths": [
        "/solver/criteria/7/bound", "/solver/criteria/7/incumbent", "/solver/criteria/7/name",
        "/solver/criteria/7/optimum", "/solver/criteria/7/protection_tolerance",
        "/solver/criteria/8", "/solver/criteria/9", "/solver/criteria/10", "/solver/criteria/11",
        "/solver/criteria/12", "/solver/criteria/13", "/solver/shape/one_look/rows"],
    "reason": "Only explicit one-look tie proof metadata and row counts change; all protected "
              "criteria, final values and non-solver fields are identical."
}


def rounding_problem(personal=.6, work=1.4):
    """A continuous Conductor splits .6 / .4 while only work holds a whole seat."""
    first = program("[ap:WHOLE]", work=None, choices=[seat(GLM, "zai")])
    first.update(state="running", share=1, max_lines=1, hard=True)
    first["rule"]["lines"] = first["current"]["lines"] = 1
    first["ladders"]["conductor"] = {
        "roles": ["conductor"], "seats": [
            seat("claude-opus-5-5@xhigh", "claude:personal"),
            seat("claude-fable-5-2@max", "claude:work", tier="acceptable")],
        "exposure": 1, "strict": False, "care": "flexible"}
    first["overhead_seat_hours_per_hour"]["conductor"] = 1
    second = program("[ap:OTHER]", work=None, choices=[seat(GLM, "zai")])
    second.update(state="running", share=1, max_lines=1, queue_place=2, hard=True)
    second["rule"]["lines"] = second["current"]["lines"] = 1
    result = problem(
        [first, second], [window("claude:personal", reset=1, limit=personal / .95),
                          window("claude:work", reset=1, limit=work / .95),
                          window("zai:main", reset=1, limit=100)], horizon=1)
    for key, account in [("claude-opus-5-5@xhigh", "claude:personal"),
                         ("claude-fable-5-2@max", "claude:work")]:
        result["programs"][0]["prices"][(key, "conductor")] = {
            account + "/weekly": {"mean": 1, "p90": 1, "label": "measured"}}
    return result


def native_answer(pr):
    answer = plan.solve(pr, time_limit=10)
    assert answer.get("schema") == "seat-allocation/2", answer
    assert answer["solver"]["required_criteria_accepted"]
    kernel_check(pr, answer)
    return answer


@solver
def test_whole_conductor_rounds_the_plan_split_without_greedy():
    pr = rounding_problem()
    answer = native_answer(pr)
    first, other = answer["programs"]
    assert answer["decider"] == "solver"
    assert first["lines"] == other["lines"] == 1
    assert first["logins"]["claude"] == "work"
    assert first["seats"]["conductor"]["seat"] == "claude-fable-5-2@max"
    rounding = answer["solver"]["plan_room_rounding"]["rows"]
    row = next(item for item in rounding if item["window"] == "claude:work/weekly")
    assert row["target"] == pytest.approx(.4)
    assert row["spend"] == pytest.approx(1)
    assert row["used"] == pytest.approx(.6)
    phases = [item for item in answer["solver"]["criteria"] if item["stage"] == "one look"]
    assert phases[0]["name"] == "plan room rounding" and phases[0]["required"]
    assert phases[0]["proved"]
    assert "forced_activity_yields" not in answer["solver"]
    assert loop.digest(native_answer(pr)) == loop.digest(answer)


@solver
def test_unfundable_whole_conductor_waits_alone_on_named_windows():
    pr = rounding_problem(work=.6)
    answer = loop.decide(pr, None)
    assert answer["decider"] == "solver"
    first, other = answer["programs"]
    assert first["lines"] == 0 and first["state"] == "paused"
    assert other["lines"] == 1 and other["state"] == "running"
    assert "waits by rank" in first["why"]
    assert "claude:personal/weekly" in first["why"] and "claude:work/weekly" in first["why"]
    assert "solver: infeasible" not in first["why"]
    assert first["wait"]["window"] in {"claude:personal/weekly", "claude:work/weekly"}
    assert answer["solver"]["forced_activity_yields"]["[ap:WHOLE]"]["one look"]["to"] == 0
    kernel_check(pr, answer)


@solver
def test_already_feasible_whole_seat_keeps_exact_answer_and_zero_rounding():
    answer = native_answer(rounding_problem(personal=1.2))
    assert loop.digest(answer) == FEASIBLE_BASE_SHA256
    assert "plan_room_rounding" not in answer["solver"]
    assert "forced_activity_yields" not in answer["solver"]


@solver
def test_zero_plan_room_is_a_target_not_a_closed_route():
    pr = rounding_problem()
    deadline = time.perf_counter() + 10
    forecast, run, _timing = plan._stage(pr, deadline, relaxed=True)
    assert run.required_proved
    room = {(i, w["id"]): max(0, plan._dot(forecast.spend.get((i, w["id"], 0), {}), run.values))
            for i in range(len(pr["programs"])) for w in pr["windows"]}
    room[0, "claude:work/weekly"] = 0
    look, result, _timing = plan._stage(pr, deadline, relaxed=False, first_room=room)
    assert result.required_accepted
    chosen = [(account, result.values[col]) for (i, block, _key, account), (col, _seat, _route)
              in look.selections.items() if i == 0 and block == "conductor"]
    assert ("claude:work", 1) in chosen
    assert plan._feasible(look, result.values)
    item = look.room_slacks[0, "claude:work/weekly"]
    assert result.values[item["column"]] == pytest.approx(1)


@solver
def test_rounding_penalty_is_unchanged_when_native_units_are_rescaled():
    original = rounding_problem()
    changed = copy.deepcopy(original)
    for w in changed["windows"]:
        if w["pool"] != "claude":
            continue
        for name in ("limit", "used", "reserve_per_day", "in_flight_p90", "committed_p90"):
            w[name] *= 1000
        w["paced_room"] = [value * 1000 for value in w["paced_room"]]
        w["unit"] = "milli points"
        for p in changed["programs"]:
            for cells in p["prices"].values():
                if w["id"] in cells:
                    cells[w["id"]]["mean"] *= 1000
                    cells[w["id"]]["p90"] *= 1000
    answers = [native_answer(pr) for pr in (original, changed)]
    phases = [next(row for row in answer["solver"]["criteria"] if row["name"] == "plan room rounding")
              for answer in answers]
    assert phases[0]["incumbent"] == pytest.approx(phases[1]["incumbent"], abs=1e-6)
    fields = ("lines", "seats", "role_seats", "audit_level", "logins")
    assert [[{field: row[field] for field in fields} for row in answer["programs"]]
            for answer in answers][0] == [
                {field: row[field] for field in fields} for row in answers[1]["programs"]]


def bucket_problem():
    """A pinned Conductor has physical room but its program's own bucket is empty."""
    result = rounding_problem(personal=2.4)
    first = result["programs"][0]
    first["ladders"]["conductor"]["seats"] = first["ladders"]["conductor"]["seats"][:1]
    first["credit_hours"]["claude:personal/weekly"] = -24
    return result


@solver
def test_unfundable_continuous_floor_waits_alone_on_its_bucket():
    pr = bucket_problem()
    answer = loop.decide(pr, None)
    assert answer["decider"] == "solver"
    first, other = answer["programs"]
    assert first["state"] == "paused" and first["lines"] == 0
    assert other["state"] == "running" and other["lines"] == 1
    assert first["wait"]["reason"] == "bucket"
    assert first["wait"]["window"] == "claude:personal/weekly"
    assert "its bucket on claude:personal/weekly" in first["why"]
    assert "waits by rank" in first["why"]
    assert "solver: infeasible" not in first["why"]
    stages = answer["solver"]["forced_activity_yields"]["[ap:WHOLE]"]
    assert stages["plan"]["from"] == 1 and stages["plan"]["to"] == 0
    assert all(not probe["funded"] and probe["termination"] == "Infeasible"
               for probe in stages["plan"]["proofs"])
    kernel_check(pr, answer)


@solver
def test_fundable_continuous_floor_never_yields_voluntarily():
    pr = bucket_problem()
    pr["programs"][0]["credit_hours"]["claude:personal/weekly"] = 0
    answer = native_answer(pr)
    assert [row["lines"] for row in answer["programs"]] == [1, 1]
    assert "forced_activity_yields" not in answer["solver"]
    assert "plan_room_rounding" not in answer["solver"]


@solver
def test_shared_physical_room_keeps_the_earlier_rank_running():
    pr = rounding_problem(personal=1.4)
    conductor = copy.deepcopy(pr["programs"][0]["ladders"]["conductor"])
    conductor["seats"] = conductor["seats"][:1]
    for p in pr["programs"]:
        p["ladders"]["conductor"] = copy.deepcopy(conductor)
        p["overhead_seat_hours_per_hour"]["conductor"] = 1
        p["prices"][("claude-opus-5-5@xhigh", "conductor")] = {
            "claude:personal/weekly": {"mean": 1, "p90": 1, "label": "measured"}}
    answer = native_answer(pr)
    first, other = answer["programs"]
    assert first["lines"] == 1 and first["state"] == "running"
    assert other["lines"] == 0 and other["state"] == "waiting"
    assert "claude:personal/weekly" in other["why"]
    assert "waits by rank" in other["why"]
    assert "[ap:WHOLE]" not in answer["solver"]["forced_activity_yields"]
    assert answer["solver"]["forced_activity_yields"]["[ap:OTHER]"]["plan"]["to"] == 0


@solver
@pytest.mark.parametrize("later_phase", ["expiry", "ties (folded)"])
def test_later_criterion_failure_is_not_a_plan_room_failure(monkeypatch, later_phase):
    """A failed optional tie must not reopen an already accepted native answer."""
    calls = []
    result = SimpleNamespace(
        termination="Infeasible", required_accepted=later_phase == "ties (folded)",
        phases=[{"name": "buckets", "termination": "Optimal"},
                {"name": later_phase, "termination": "Infeasible"}],
        seconds={}, cuts=0)

    def ordered(model, _deadline, **_kwargs):
        calls.append(model)
        return result

    monkeypatch.setattr(plan, "_ordered_solve", ordered)
    model, returned, _timing = plan._stage(
        rounding_problem(), time.perf_counter() + 10, relaxed=False, first_room={})
    assert returned is result
    assert len(calls) == 1
    assert not hasattr(model, "room_rounding")
