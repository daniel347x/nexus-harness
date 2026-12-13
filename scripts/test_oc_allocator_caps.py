"""Frozen cap checks through the real loop and solver; no runtime calls."""
import copy
import importlib
import json
from pathlib import Path

import pytest

import oc_allocator_loop as loop
import oc_allocator_plan as plan


ROOT = Path(__file__).parent / "fixtures/allocator/loop"
SPEC = json.loads((ROOT / "capped-pools24.json").read_text())


def capped_look():
    f = json.loads((ROOT / "look.json").read_text())
    now = f["now"]
    f["programs"]["horizon_hours"] = 6
    f["programs"]["seat_caps"] = {"kimi": SPEC["cap"]}
    f["windows"][0].update(used=0, pace={})
    for pool in ("kimi", "claude"):
        f["windows"].append({**copy.deepcopy(f["windows"][0]), "id": f"{pool}:main/weekly",
                             "account": f"{pool}:main", "pool": pool, "used": 0})
    template = f["programs"]["programs"][0]
    template.update(care="open", share=1, max_lines=1, start=None)
    template["ladders"]["implementers"]["seats"] = template["ladders"]["implementers"]["seats"][:1]
    template["ladders"]["conductor"] = {
        "roles": ["conductor"], "strict": False, "exposure": 1, "seats": [
            {"agent": agent, "seat": key, "tier": tier, "q": q, "rating": rating,
             "routes": [{"agent": agent, "pool": pool}]}
            for agent, key, pool, tier, q, rating in (
                ("kimi31-max", SPEC["kimi"], "kimi", "preferred", 1, 1),
                ("opus55-xhigh", SPEC["opus"], "claude", "acceptable", .8, 4))]}
    prices = f["prices"]["programs"]["[ap:EXAMPLE]"]
    prices.update(backlog_line_hours=100, overhead_seat_hours_per_hour={"conductor": 1})
    prices["prices"] = {
        ("gpt-6.1-sol@xhigh", "implementers"): {"chatgpt:personal/weekly": {
            "mean": .001, "p90": .001, "label": "measured"}},
        **{(seat, "conductor"): {f"{pool}:main/weekly": {
            "mean": .001, "p90": .001, "label": "measured"}}
           for seat, pool in ((SPEC["kimi"], "kimi"), (SPEC["opus"], "claude"))}}
    f["programs"]["programs"], f["prices"]["programs"] = [], {}
    state = loop.initial_state()
    state["spend_cursor"] = {"at": None, "started_at": None, "seen": {}}
    for i in range(SPEC["programs"]):
        key = f"[ap:CAP{i}]"
        p = copy.deepcopy(template)
        p.update(key=key, program=key, words=f"cap program {i}", queue_place=i + 1,
                 queue_weight=1 + i / 10)
        f["programs"]["programs"].append(p)
        f["prices"]["programs"][key] = copy.deepcopy(prices)
        conductor = p["ladders"]["conductor"]["seats"][0 if i < 4 else 1]
        state["programs"][key] = {
            "state": "running", "lines": 1, "observed_lines": 1,
            "seats": {"implementers": [{"agent": "sol61-xhigh", "seat": "gpt-6.1-sol@xhigh", "lines": 1}],
                      "conductor": loop.clean_seat(conductor)},
            "role_seats": {}, "logins": {"chatgpt": "personal", "claude": "main"},
            "audit_level": "standard", "since": now - (60 if i < 4 else 86400)}
    # A saved "running" is not evidence: this look observes one session per program. The
    # sessions carry no pool, so they make the programs live without booking a cap seat.
    f["running"]["sessions"] = [{"sid": f"ses_{key.strip('[]').lower()}", "program": key}
                                for key in (row["key"] for row in f["programs"]["programs"])]
    return f, state


def seats(record):
    return [r["seats"]["conductor"]["seat"] for r in record["allocation"]["programs"]
            if r["state"] != "not_on_queue"]


def run(f, state, tmp_path, monkeypatch, solver=True):
    monkeypatch.setattr(loop, "_launch", lambda *a, **k: pytest.fail("No external calls"))
    monkeypatch.setattr(loop.subprocess, "run", lambda *a, **k: pytest.fail("No subprocess calls"))
    if not solver:
        actual = importlib.import_module
        monkeypatch.setattr(importlib, "import_module", lambda name: type(
            "NoSolver", (), {"solve": staticmethod(lambda *a, **k: {"status": "no_solver"})})
            if name == "oc_allocator_plan" else actual(name))
    return loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                             state, tmp_path, f["now"])


@pytest.mark.parametrize("solver", [True, False])
def test_capped24_six_programs_stable_three_looks(tmp_path, monkeypatch, solver):
    f, state = capped_look()
    selections = []
    for look in range(3):
        record, _, _ = run(f, state, tmp_path / str(look), monkeypatch, solver)
        selections.append(seats(record))
        assert selections[-1].count(SPEC["kimi"]) == 4
        assert selections[-1].count(SPEC["opus"]) == 2
        assert all(r["lines"] == 1 and not r["wait"] for r in record["allocation"]["programs"])
        assert all("Kimi is full" in r["why"] for r in record["allocation"]["programs"]
                   if r["seats"]["conductor"]["seat"] == SPEC["opus"])
        f["now"] += 900
    assert selections[0] == selections[1] == selections[2]


@pytest.mark.parametrize("solver", [True, False])
def test_capped24_swap_waits_for_departure(tmp_path, monkeypatch, solver):
    f, state = capped_look()
    # A is now required to leave Kimi, but its current session still runs.
    f["programs"]["programs"][0]["ladders"]["conductor"]["seats"] = [
        f["programs"]["programs"][0]["ladders"]["conductor"]["seats"][1]]
    first, _, _ = run(f, state, tmp_path / "before handoff", monkeypatch, solver)
    assert seats(first)[0] == SPEC["opus"]
    assert seats(first).count(SPEC["kimi"]) == 3
    assert seats(first)[4:] == [SPEC["opus"]] * 2
    f["now"] += 900   # one committed look per instant; the next observation is a later look
    # A delivered allocation is not evidence that the old session has ended.
    state["programs"]["[ap:CAP0]"]["seats"]["conductor"] = {
        "agent": "opus55-xhigh", "seat": SPEC["opus"]}
    f["running"]["sessions"] = [
        s for s in f["running"]["sessions"] if s["program"] != "[ap:CAP0]"] + [{
            "sid": "departing conductor", "program": "[ap:CAP0]", "pool": "kimi:main",
            "seat_role": "conductor", "agent": "kimi31-max",
            "model": {"id": "kimi-k3.1-pro", "variant": "max"}}]
    overlap, _, _ = run(f, state, tmp_path / "handoff pending", monkeypatch, solver)
    assert seats(overlap).count(SPEC["kimi"]) == 3
    # The next observation confirms that the departing program finished.
    f["programs"]["programs"].pop(0)
    state["programs"].pop("[ap:CAP0]")
    f["running"]["sessions"] = [s for s in f["running"]["sessions"]
                                if s["program"] != "[ap:CAP0]"]
    f["now"] += 900
    after, _, _ = run(f, state, tmp_path / "after handoff", monkeypatch, solver)
    assert seats(after).count(SPEC["kimi"]) == 4
    assert all(r["lines"] == 1 and not r["wait"] for r in after["allocation"]["programs"])


@pytest.mark.parametrize("solver", [True, False])
def test_capped24_overfull_standing_kept_no_new_seats(tmp_path, monkeypatch, solver):
    f, state = capped_look()
    f["prices"]["running"] = {"sessions": [
        *f["running"]["sessions"],
        *({"sid": f"outside-{i}", "program": "[ap:OUTSIDE]", "pool": "kimi:main"}
          for i in range(SPEC["outside_sessions"]))]}
    f["running"] = copy.deepcopy(f["prices"]["running"])
    record, _, text = run(f, state, tmp_path, monkeypatch, solver)
    assert seats(record).count(SPEC["kimi"]) == 4
    assert seats(record)[4:] == [SPEC["opus"]] * 2
    assert "over its" in text and "seat cap" in text
    if solver:
        assert record["allocation"]["decider"] == "solver"


def test_capped24_queue_session_not_in_allocation_is_counted(tmp_path, monkeypatch):
    f, state = capped_look()
    # Four additional sessions belong to a queue program on Opus, not its allocation.
    f["prices"]["running"] = {"sessions": [
        {"sid": f"manual-{i}", "program": "[ap:CAP5]", "pool": "kimi:main",
         "seat_role": "conductor", "agent": "kimi31-max",
         "model": {"id": "kimi-k3.1-pro", "variant": "max"}} for i in range(4)]}
    pr = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    assert pr["seat_caps"]["kimi"] == 0
    # A matching observed session is already booked and is not subtracted twice.
    f["prices"]["running"]["sessions"] = [dict(f["prices"]["running"]["sessions"][0],
                                               program="[ap:CAP0]")]
    pr = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    assert pr["seat_caps"]["kimi"] == 4


@pytest.mark.parametrize("override", ["stand", "pin", "last"])
def test_capped24_final_override_cannot_restore_a_fifth(tmp_path, monkeypatch, override):
    f, state = capped_look()
    # All four existing seats remain booked; an override tries to add a fifth.
    if override == "pin":
        saved = state["programs"]["[ap:CAP4]"]
        pin = copy.deepcopy(saved)
        pin["seats"]["conductor"] = loop.clean_seat(
            f["programs"]["programs"][4]["ladders"]["conductor"]["seats"][0])
        saved.update(pinned_until=f["now"] + 3600, pinned_allocation=pin)
    else:
        actual = loop.decide
        def fifth(*args, **kwargs):
            result = actual(*args, **kwargs)
            row = result["programs"][4]
            row["seats"]["conductor"] = loop.clean_seat(
                f["programs"]["programs"][4]["ladders"]["conductor"]["seats"][0])
            return result
        monkeypatch.setattr(loop, "decide", fifth)
    record, _, _ = run(f, state, tmp_path, monkeypatch, solver=False)
    assert seats(record).count(SPEC["kimi"]) == 4
    assert seats(record)[4] == SPEC["opus"]
    assert "Kimi is full" in record["allocation"]["programs"][4]["why"]


def test_capped24_immediate_undo_uses_the_same_cap_owner(tmp_path, monkeypatch):
    f, state = capped_look()
    record, saved, _ = run(f, state, tmp_path, monkeypatch, solver=False)
    target = saved["programs"]["[ap:CAP4]"]
    previous = loop.allocation_fields(target)
    previous["seats"]["conductor"] = loop.clean_seat(
        f["programs"]["programs"][4]["ladders"]["conductor"]["seats"][0])
    target["previous_allocation"] = previous
    saved.update(mode="acting", acting_on=["*"])
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))
    # The undo command loads the loop state from Room; this fixture's state is the
    # in-memory saved state the look just produced, not a legacy state.json sidecar.
    monkeypatch.setattr(loop, "_load_loop_state", lambda: saved)
    monkeypatch.setattr(loop.time, "time", lambda: f["now"] + 60)
    # The denied fifth Kimi promise is replaced by the already serving Opus,
    # so undo needs neither an external command nor a new refusal.
    assert loop.main(["undo", "[ap:CAP4]"]) == 0
    after = saved["programs"]["[ap:CAP4]"]
    assert after["pinned_allocation"]["seats"]["conductor"]["seat"] == SPEC["opus"]
    assert after["seats"]["conductor"]["seat"] == SPEC["opus"]


def test_capped24_explicit_account_routes_keep_the_pool_cap(tmp_path, monkeypatch):
    f, state = capped_look()
    for p in f["programs"]["programs"]:
        p["ladders"]["conductor"]["seats"][0]["routes"][0]["pool"] = "kimi:main"
    pr = loop.build_problem(f["windows"], f["programs"], f["prices"], state, f["now"])
    route = loop.routes_for(pr["programs"][4], "conductor", pr["windows"])[0]
    assert route["pool"] == "kimi"
    assert not loop.FillRoom(pr).take(pr["programs"][4], "conductor", route, 6)[0]
    record, _, _ = run(f, state, tmp_path, monkeypatch, solver=False)
    assert seats(record).count(SPEC["kimi"]) == 4
