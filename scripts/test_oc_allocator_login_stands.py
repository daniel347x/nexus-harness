"""Leg 25: a Claude stand yields only to actual period-zero consequences."""
import copy
import json
from pathlib import Path
import types

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan
from test_oc_allocator_loop import (
    fixture, isolated, login_fixture, problem, command_result,
    notice17_fixture, notice17_calls, run_fixture)


def stand_problem(f, *, debt=0, paused=False):
    state, _ = login_fixture(f, "claude")
    saved = state["programs"]["[ap:EXAMPL]"]
    saved.update(logins={"claude": "personal"}, running_accounts=["claude:personal"],
                 credit_hours={"claude:personal/weekly": debt})
    if paused:
        saved.update(state="paused", lines=0)
    state["login_stands"] = {"claude": {"selected": "personal", "since": f["now"] - 60}}
    pr, _ = problem(f, state)
    loop.apply_login_stands(pr, state, {"claude_default_for_new_work": "personal"})
    return pr, state


def solved(pr, label, lines=1):
    p = pr["programs"][0]
    row = loop.row_template(p)
    row.update(state="running" if lines else "waiting", lines=lines,
               seats=copy.deepcopy(p["current"]["seats"]), logins={"claude": label})
    if not lines:
        row["wait"] = {"reason": "patience", "until": pr["periods"][0]["end"], "for": "room"}
    return {"schema": "seat-allocation/2", "decider": "solver", "programs": [row],
            "notes": [], "waiting": [], "solver": {"forecasts": {
                p["key"]: [{"primary_hours": 1, "seat_hours": {
                    "implementers": {("seat", f"claude:{label}"): lines}}}]}}}


def install_solver(monkeypatch, solve):
    actual = loop.importlib.import_module
    monkeypatch.setattr(loop.importlib, "import_module",
                        lambda name: types.SimpleNamespace(solve=solve)
                        if name == "oc_allocator_plan" else actual(name))


@pytest.mark.parametrize("held_lines", [0, 1, 2])
def test_stand_compares_actual_lines_and_names_each_loss(fixture, monkeypatch, held_lines):
    pr, _ = stand_problem(fixture)
    pr["programs"][0]["max_lines"] = pr["programs"][0]["rule"]["lines"] = 2
    calls = []
    def solve(candidate, **kwargs):
        held = "claude:third" in candidate["programs"][0]["rule"]["hard"]
        calls.append(copy.deepcopy(candidate))
        return solved(candidate, "personal" if held else "third", held_lines if held else 2)
    install_solver(monkeypatch, solve)
    fresh = {}
    answer = loop.decide(pr, None, fresh_logins=fresh)
    stand = pr["login_stability"]["claude"]
    assert len(calls) == 2
    assert calls[0]["periods"] == calls[1]["periods"]
    assert calls[0]["horizon_hours"] == calls[1]["horizon_hours"]
    assert stand["forced"] == (held_lines < 2)
    assert stand["held"] == (held_lines == 2)
    assert answer["programs"][0]["logins"]["claude"] == ("third" if held_lines < 2 else "personal")
    assert fresh["[ap:EXAMPL]"] == answer["programs"][0]["logins"]
    if held_lines < 2:
        assert pr["programs"][0]["words"] in stand["why"]
        assert f"{held_lines} instead of 2 lines" in stand["why"]
        expected = "would wait" if held_lines == 0 else "would lose 1 line"
        assert expected in stand["why"]
        assert stand["why"] in answer["programs"][0]["why"]
    else:
        assert stand["comparison"]["losses"] == []
        assert "holding costs no program a wait or a line" in stand["why"]


@pytest.mark.parametrize("debt,paused,forced", [(0, False, False), (-24, False, False), (-24, True, True)])
def test_stand_uses_fill_placements_when_no_solver(fixture, debt, paused, forced):
    pr, _ = stand_problem(fixture, debt=debt, paused=paused)
    answer = loop.decide(pr, None)
    stand = pr["login_stability"]["claude"]
    assert stand["forced"] == forced
    assert stand["comparison"]["held_decider"] == "greedy"
    assert stand["comparison"]["unheld_decider"] == "greedy"
    assert answer["programs"][0]["logins"]["claude"] == ("third" if forced else "personal")
    assert answer["programs"][0]["lines"] == 1


@pytest.mark.parametrize("label", ["personal", None])
def test_stand_skips_second_solve_without_different_fresh_work(fixture, monkeypatch, label):
    pr, _ = stand_problem(fixture)
    calls = []
    def solve(candidate, **kwargs):
        calls.append(kwargs)
        answer = solved(candidate, "personal")
        if label is None:
            answer["programs"][0]["logins"] = {}
            answer["solver"]["forecasts"] = {}
        return answer
    install_solver(monkeypatch, solve)
    loop.decide(pr, None)
    assert len(calls) == 1
    assert not pr["login_stability"]["claude"]["comparison"]["held_evaluated"]
    assert "claude:third" in pr["programs"][0]["rule"]["hard"]


def test_stand_checks_native_account_cells_beyond_the_summary_login(fixture, monkeypatch):
    pr, _ = stand_problem(fixture)
    calls = []
    def solve(candidate, **kwargs):
        held = "claude:third" in candidate["programs"][0]["rule"]["hard"]
        calls.append(held)
        answer = solved(candidate, "personal")
        cells = answer["solver"]["forecasts"]["[ap:EXAMPL]"][0]["seat_hours"]["implementers"]
        if not held:
            cells[("seat", "claude:third")] = 1
        return answer
    install_solver(monkeypatch, solve)
    answer = loop.decide(pr, None)
    assert calls == [False, True]
    assert answer["programs"][0]["logins"]["claude"] == "personal"
    assert pr["login_stability"]["claude"]["comparison"]["held_evaluated"]
    assert not pr["login_stability"]["claude"]["forced"]


def test_stand_passes_share_one_deadline(fixture, monkeypatch):
    pr, _ = stand_problem(fixture)
    pr["language"]["defaults"]["solve_seconds"] = 600
    clock, limits = [0], []
    monkeypatch.setattr(loop.time, "perf_counter", lambda: clock[0])
    def solve(candidate, *, time_limit):
        limits.append(time_limit)
        clock[0] += 125
        held = "claude:third" in candidate["programs"][0]["rule"]["hard"]
        return solved(candidate, "personal" if held else "third")
    install_solver(monkeypatch, solve)
    loop.decide(pr, None)
    assert limits == [600, 475]


def test_stand_exhausted_budget_uses_fill_without_another_native_budget(fixture, monkeypatch):
    pr, _ = stand_problem(fixture, debt=-24, paused=True)
    pr["language"]["defaults"]["solve_seconds"] = 600
    clock, limits = [0], []
    monkeypatch.setattr(loop.time, "perf_counter", lambda: clock[0])
    def solve(candidate, *, time_limit):
        limits.append(time_limit)
        if time_limit <= 0:
            return {"status": "timeout"}
        clock[0] = 600
        return solved(candidate, "third")
    install_solver(monkeypatch, solve)
    answer = loop.decide(pr, None)
    assert limits == [600, 0]
    assert answer["decider"] == "solver"
    assert pr["login_stability"]["claude"]["forced"]
    assert pr["login_stability"]["claude"]["comparison"]["held_decider"] == "greedy"


def test_stand_expired_age_keeps_one_ordinary_decision(fixture, monkeypatch):
    pr, state = stand_problem(fixture)
    state["login_stands"]["claude"]["since"] = pr["now"] - 7 * 3600
    loop.apply_login_stands(pr, state, {"claude_default_for_new_work": "personal"})
    calls = []
    def solve(candidate, **kwargs):
        calls.append(candidate)
        return solved(candidate, "third")
    install_solver(monkeypatch, solve)
    answer = loop.decide(pr, None)
    assert len(calls) == 1
    assert not pr["login_stability"]["claude"]["held"]
    assert not pr["login_stability"]["claude"]["forced"]
    assert answer["programs"][0]["logins"]["claude"] == "third"


def test_stand_native_failure_uses_actual_held_fill(fixture, monkeypatch):
    pr, _ = stand_problem(fixture, debt=-24, paused=True)
    def solve(candidate, **kwargs):
        if "claude:third" in candidate["programs"][0]["rule"]["hard"]:
            return {"status": "infeasible"}
        return solved(candidate, "third")
    install_solver(monkeypatch, solve)
    answer = loop.decide(pr, None)
    stand = pr["login_stability"]["claude"]
    assert answer["decider"] == "solver"
    assert stand["forced"]
    assert stand["comparison"]["held_decider"] == "greedy"
    assert stand["comparison"]["unheld_decider"] == "solver"
    assert stand["comparison"]["losses"][0]["held_lines"] == 0


def test_stand_compares_each_program_not_the_total(fixture):
    pr, _ = stand_problem(fixture)
    second = {**pr["programs"][0], "key": "second", "words": "Second program"}
    pr["programs"].append(second)
    unheld = {"programs": [{"key": "[ap:EXAMPL]", "state": "running", "lines": 2},
                            {"key": "second", "state": "running", "lines": 1}]}
    held = {"programs": [{"key": "[ap:EXAMPL]", "state": "running", "lines": 1},
                          {"key": "second", "state": "running", "lines": 2}]}
    losses = loop._login_stand_losses(pr, held, unheld)
    assert [r["key"] for r in losses] == ["[ap:EXAMPL]"]
    assert losses[0]["lines_lost"] == 1


def test_stand_preview_never_forces_a_real_login(fixture):
    pr, _ = stand_problem(fixture)
    pr["programs"][0]["preview_only"] = True
    assert loop._login_stand_losses(pr, solved(pr, "personal", 0), solved(pr, "third")) == []


def test_stand_native_partial_period_counterexample_does_not_force(fixture, monkeypatch):
    data = json.loads((Path(__file__).parent / "fixtures/allocator/loop/stand-partial-period.json").read_text())
    state, _ = login_fixture(fixture, "claude")
    saved = state["programs"]["[ap:EXAMPL]"]
    saved.update(logins={"claude": "personal"}, running_accounts=["claude:personal"])
    state["login_stands"] = {"claude": {
        "selected": "personal", "since": fixture["now"] - data["stand_age_seconds"]}}
    cells = fixture["prices"]["programs"]["[ap:EXAMPL]"]["prices"][("claude-opus-5-5@xhigh", "implementers")]
    for label in ("personal", "third"):
        rate = data[f"{label}_points_per_seat_hour"]
        cells[f"claude:{label}/weekly"].update(mean=rate, p90=rate)
    pr, _ = problem(fixture, state)
    # Reproduce the rejected proxy: a full continuous line does not fit.
    probe = copy.deepcopy(pr["programs"][0])
    probe.update(state="paused", hold=False, pinned_until=None, pinned_allocation=None)
    probe["rule"]["hard"] = ["claude:third"]
    probe["rule"]["lines"] = data["line_cap"]
    assert loop.fill_program(pr, probe, loop.FillRoom(pr))["lines"] == 0
    calls = []
    def native(candidate, **kwargs):
        answer = plan.solve(candidate, **kwargs)
        calls.append(copy.deepcopy(answer))
        return answer
    install_solver(monkeypatch, native)
    loop.apply_login_stands(pr, state, {"claude_default_for_new_work": "personal"})
    fresh = {}
    answer = loop.decide(pr, None, fresh_logins=fresh)
    stand = pr["login_stability"]["claude"]
    assert not stand["forced"] and stand["held"]
    assert answer["decider"] == "solver" and len(calls) == 2
    unheld, held = calls
    for result, label in ((unheld, "third"), (held, "personal")):
        row = result["programs"][0]
        assert row["state"] == "running" and row["lines"] == data["line_cap"] and not row["wait"]
        assert row["logins"]["claude"] == label
    assert held["solver"]["forecasts"]["[ap:EXAMPL]"][0]["primary_hours"] == pytest.approx(
        data["held_primary_hours"])
    assert unheld["solver"]["forecasts"]["[ap:EXAMPL]"][0]["primary_hours"] == pytest.approx(
        data["unheld_primary_hours"])
    assert answer["programs"][0]["logins"]["claude"] == "personal"
    assert fresh["[ap:EXAMPL]"]["claude"] == "personal"
    assert stand["comparison"]["losses"] == []


@pytest.mark.parametrize("cause", ["bucket", "hard cap", "paced line"])
def test_stand_real_move_names_lost_lines_and_rearms(fixture, monkeypatch, tmp_path, cause, isolated):
    pr, state = stand_problem(fixture, debt=-24 if cause == "bucket" else 0, paused=True)
    if cause != "bucket":
        # Rebuild native rules, just as a look does, with the captured limit.
        personal = next(w for w in fixture["windows"] if w["account"] == "claude:personal")
        if cause == "hard cap":
            personal["used"] = 99
            fixture["prices"]["committed_p90"][personal["id"]] = 2
        else:
            elapsed = (personal["seconds"] - personal["resets_at"] + fixture["now"]) / 3600
            personal["used"] = .95 * personal["limit"] * (elapsed + 4) / (personal["seconds"] / 3600)
        pr, _ = problem(fixture, state)
        loop.apply_login_stands(pr, state, {"claude_default_for_new_work": "personal"})
    fresh = {}
    answer = loop.decide(pr, None, fresh_logins=fresh)
    stand = pr["login_stability"]["claude"]
    assert stand["forced"] and not stand["held"]
    assert stand["comparison"]["losses"][0]["unheld_lines"] == 1
    assert stand["comparison"]["losses"][0]["held_lines"] == 0
    assert "would wait (0 instead of 1 lines)" in stand["why"]
    assert pr["programs"][0]["words"] in stand["why"]
    if cause == "hard cap":
        assert "hard cap" in stand["why"]
    elif cause == "paced line":
        assert "paced line" in stand["why"]
    calls = []
    def switched(args, text=""):
        calls.append(args)
        assert args == ["claude_accounts", "use", "third", "--json"]
        return command_result({"action": "default_only", "changed": True,
                               "restarted": False, "account": {"label": "third"}})
    monkeypatch.setattr(loop, "_launch", switched)
    record = {"look": pr["now"], "actions": [], "allocation": answer}
    answer["mode"] = "acting"
    from engine.alloc import Allocator
    from engine.store import Store
    with Store.open() as store:
        loop.perform_login_switches(
            record, tmp_path / "look.json", pr,
            {"claude_default_for_new_work": "personal"},
            state, [], {}, fresh, set(), write=Allocator(store), look_id="look:fixture",
            next_slot=lambda: 0, now=pr["now"])
    assert len(calls) == 1
    assert state["login_stands"]["claude"] == {"selected": "third", "since": pr["now"]}
    assert stand["why"] in record["actions"][0]["why"]
    # Reading the confirmed destination on the next look keeps that exact age.
    later = copy.deepcopy(pr)
    later["now"] += 900
    later.pop("login_stability")
    loop.apply_rules(later, state)
    loop.apply_login_stands(later, state, {"claude_default_for_new_work": "third"})
    assert later["login_stability"]["claude"]["until"] == pr["now"] + 6 * 3600


def test_stand_no_new_loss_clears_the_previous_login_recommendation_once(fixture, monkeypatch, tmp_path):
    state = notice17_fixture(fixture)
    state.update(mode="acting", acting_on=["*"])
    calls = notice17_calls(monkeypatch)
    first, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert first["login_comparisons"]["claude"]["target"] == "personal"
    assert len(calls) == 1
    # The next observation is third again, but its held fill retains the
    # personal sessions already running. No lines are lost and no fresh login
    # work remains to recommend, so the old recommendation really clears.
    fixture["now"] += 900
    second, state, _ = run_fixture(fixture, tmp_path, state=state)
    assert second["problem"]["login_stability"]["claude"]["held"]
    assert not second["problem"]["login_stability"]["claude"]["forced"]
    assert second["login_comparisons"]["claude"]["target"] is None
    assert len(calls) == 2
    notice = next(a for a in second["actions"] if a["kind"] == "manager_notice")
    assert notice["changes"] == {"new": [], "changed": [], "cleared": ["manager:login:claude"]}
    fixture["now"] += 900
    run_fixture(fixture, tmp_path, state=state)
    assert len(calls) == 2
