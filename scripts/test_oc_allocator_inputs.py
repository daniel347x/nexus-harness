"""Leg 24 input regressions on captured shapes, never live accounts."""
import copy
import json
from pathlib import Path

import pytest

import allocator_windows as windows
import oc_allocator_loop as loop


FIXTURE = Path(__file__).parent / "fixtures/allocator/loop/look.json"


@pytest.mark.parametrize("scope,kind,model", [
    ("model:Fable", "weekly", "Fable"),
    ("product", "monthly", None),
])
def test_inputs24_scoped_dated_line_agrees_without_another_bucket(scope, kind, model):
    f = json.loads(FIXTURE.read_text())
    f["windows"][0].update(used=0, pace={})
    account = f["windows"][0]
    if model:
        account.update(id="claude:third/weekly", account="claude:third", pool="claude")
        chosen = f["programs"]["programs"][0]["ladders"]["implementers"]["seats"][0]
        chosen.update(seat="claude-fable-5-2@max", agent="fable52-max",
                      routes=[{"agent": "fable52-max", "pool": "claude"}])
    scoped = {**copy.deepcopy(account), "id": account["account"] + "/scoped",
              "kind": kind, "scope": scope, "model": model, "used": 89,
              "resets_at": f["now"] + 6 * 3600}
    f["windows"].append(scoped)
    measured = f["prices"]["programs"]["[ap:EXAMPLE]"]
    key = "claude-fable-5-2@max" if model else "gpt-6.1-sol@xhigh"
    measured["prices"][key + "|implementers"] = {account["id"]: {
        "mean": .001, "p90": .001, "label": "measured"}}
    measured["prices"][key + "|implementers"][scoped["id"]] = {
        "mean": .6, "p90": .6, "label": "measured"}
    state = loop.initial_state()
    state["programs"]["[ap:EXAMPLE]"] = {"state": "queued", "lines": 0,
                                         "audit_level": "standard", "seats": {}}
    pr = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    p, child = pr["programs"][0], pr["windows"][-1]
    child = next(w for w in pr["windows"] if w["id"] == scoped["id"])
    assert windows.has_paced_line(child)
    assert child["paced_room"][0] == pytest.approx(6)
    cockpit = {**child, "kind": "model_allowance" if model else "product", "source_kind": kind,
               "period": kind, "reset": child["resets_at"], "size": child["limit"],
               "counts_as_room": True, "aim": .95}
    assert windows.has_paced_line(cockpit)
    assert windows.paced_room(cockpit, pr["periods"][0]["end"], now=f["now"]) == pytest.approx(
        child["paced_room"][0])
    loop.update_credits(pr, state, {}, since=f["now"] - 3600)
    assert child["id"] not in state["programs"][p["key"]]["credit_hours"]
    p["share"] = .1
    seat = loop.routes_for(p, "implementers", pr["windows"])[0]
    room = loop.FillRoom(pr)
    # A scoped limit has one pool-wide pace, not another tenth-share bucket.
    assert room.take(p, "implementers", seat, 6)[0]
    room = loop.FillRoom(pr)
    assert not room.take(p, "implementers", seat, 11)[0]
    if model:
        unrelated = loop.routes_for(p, "implementers", pr["windows"])[1]
        assert loop.FillRoom(pr).take(p, "implementers", unrelated, 11)[0]


@pytest.mark.parametrize("kind,used,expected", [
    ("weekly", 91, "claude-fable-5-2@max"),
    ("rolling_5h", 91, "gpt-6.1-sol-fast@xhigh"),
    ("weekly", 100, "gpt-6.1-sol-fast@xhigh"),
])
def test_inputs24_scoped_watch_solver_and_fill(kind, used, expected):
    import oc_allocator_plan as plan
    from test_oc_allocator_plan import NOW, SOL, problem, program, seat, window
    fable = "claude-fable-5-2@max"
    p = program(choices=[seat(fable, "claude"), seat(SOL, "chatgpt", tier="acceptable")])
    p.update(state="running", max_lines=1, patience_hours=1)
    p["rule"]["lines"] = 1
    p["current"].update(lines=1, seats={"implementers": [{
        "agent": fable, "seat": fable, "lines": 1}]}, since=NOW - 86400)
    pr = problem([p], [
        window("claude:main"),
        window("claude:main", suffix="weekly:fable", kind=kind, scope="model:Fable",
               model=fable.partition("@")[0], used=used, seconds=18000 if kind == "rolling_5h" else 604800),
        window("chatgpt:personal")], horizon=6)
    state = loop.initial_state()
    state["programs"][p["key"]] = {**copy.deepcopy(pr["programs"][0]["current"]), "state": "running"}
    loop.apply_rules(pr, state)
    solved = plan.solve(pr, time_limit=15)
    assert solved.get("schema") == "seat-allocation/2", solved
    for allocation in (solved, loop.greedy_fill(pr)):
        row = allocation["programs"][0]
        assert row["lines"] == 1
        assert row["seats"]["implementers"][0]["seat"] == expected


def test_inputs24_no_scoped_windows_keep_identical_answers(monkeypatch):
    import oc_allocator_plan as plan
    from test_oc_allocator_plan import problem
    pr = problem(horizon=6)
    actual_solver, actual_fill = plan.solve(pr, time_limit=15), loop.greedy_fill(pr)
    def prior(window):
        return (window.get("kind") in {"weekly", "monthly", "daily", "period", "cash_day"} and
                window.get("scope", "account") == "account" and not window.get("rolling") and
                not window.get("opens_at_first_use") and window.get("resets_at") is not None)
    monkeypatch.setattr(windows, "has_paced_line", prior)
    assert json.dumps(plan.solve(pr, time_limit=15), sort_keys=True) == json.dumps(actual_solver, sort_keys=True)
    assert json.dumps(loop.greedy_fill(pr), sort_keys=True) == json.dumps(actual_fill, sort_keys=True)
