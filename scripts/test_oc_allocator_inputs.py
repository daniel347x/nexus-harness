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
                      tier="acceptable", q=.8, rating=4,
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
    p = program(choices=[seat(fable, "claude", tier="acceptable"),
                         seat(SOL, "chatgpt", tier="last_resort")])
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


@pytest.mark.parametrize("reading,expected", [
    ({"available": False}, "gpt-6.1-sol-fast@xhigh"),
    ({"available": True}, "gpt-6-astra@xhigh"),
    ({}, "gpt-6-astra@xhigh"),
])
@pytest.mark.parametrize("decider", ["solver", "fill"])
def test_inputs24_astra_availability_reaches_both_deciders(reading, expected, decider):
    import oc_allocator_plan as plan
    from test_oc_allocator_plan import NOW, SOL, problem, program, seat, window
    astra = "gpt-6-astra@xhigh"
    p = program(choices=[seat(astra, "chatgpt"), seat(SOL, "chatgpt", tier="acceptable")])
    p.update(state="running", max_lines=1, patience_hours=1)
    p["rule"]["lines"] = 1
    p["current"].update(lines=1, seats={"implementers": [{
        "agent": astra, "seat": astra, "lines": 1}]}, since=NOW - 60)
    meter = window("chatgpt:personal")
    meter["models"] = {"gpt-6-astra": reading}
    pr = problem([p], [meter], horizon=6)
    allocation = plan.solve(pr, time_limit=15) if decider == "solver" else loop.greedy_fill(pr)
    assert allocation.get("schema") == "seat-allocation/2", allocation
    row = allocation["programs"][0]
    loop.keep_stable(row, pr["programs"][0], pr["language"]["defaults"], NOW,
                     windows=pr["windows"])
    assert row["lines"] == 1 and not row["wait"]
    assert row["seats"]["implementers"][0]["seat"] == expected


def test_inputs24_unavailable_dormant_choice_is_not_selected():
    from test_oc_allocator_plan import problem, program, seat, window
    p = program(choices=[seat("gpt-6-astra@xhigh", "chatgpt")])
    meter = window("chatgpt:personal")
    meter["models"] = {"gpt-6-astra": {"available": False}}
    pr = problem([p], [meter], horizon=6)
    route = loop.routes_for(pr["programs"][0], "implementers", pr["windows"])[0]
    assert not loop.FillRoom(pr).take(pr["programs"][0], "implementers", route, 0)[0]


def test_inputs24_last_answer_cannot_restore_unavailable_astra(monkeypatch):
    import importlib
    import types
    from test_oc_allocator_plan import NOW, SOL, problem, program, seat, window
    astra = "gpt-6-astra@xhigh"
    p = program(choices=[seat(astra, "chatgpt"), seat(SOL, "chatgpt", tier="acceptable")])
    p.update(state="running", max_lines=1, patience_hours=1)
    p["rule"]["lines"] = 1
    p["current"].update(lines=1, seats={"implementers": [{
        "agent": SOL, "seat": SOL, "lines": 1}]}, logins={"chatgpt": "personal"}, since=NOW - 86400)
    meter = window("chatgpt:personal")
    meter["models"] = {"gpt-6-astra": {"available": False}}
    pr = problem([p], [meter], horizon=6)
    old = {**copy.deepcopy(p["current"]), "key": p["key"], "state": "running",
           "seats": {"implementers": [{"agent": astra, "seat": astra, "lines": 1}]}}
    actual_import = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", lambda name: types.SimpleNamespace(
        solve=lambda *a, **k: {"status": "no_solver"}) if name == "oc_allocator_plan" else actual_import(name))
    answer = loop.decide(pr, {"programs": [old]})
    assert answer["programs"][0]["seats"]["implementers"][0]["seat"] == SOL


def test_inputs24_models_survive_windows_and_stale_stays_open():
    from test_oc_allocator_plan import NOW, window
    native = window("chatgpt:personal")
    usage = {"accounts": [{"id": "chatgpt:personal", "provider": "chatgpt", "status": "ok",
                           "observed_at": NOW, "models": {"gpt-6-astra": {"available": False}},
                           "windows": [{**native, "id": "weekly", "resets_at": NOW + 3600}]}]}
    built = windows.build_windows(usage, now=NOW)[0]
    assert built.get("models") == usage["accounts"][0]["models"]
    built["basis"] = "stale"
    assert windows.model_available(built, "gpt-6-astra@xhigh", now=NOW)
    usage["accounts"][0]["models"]["gpt-6-astra"]["available"] = True
    all_available = windows.build_windows(usage, now=NOW)
    usage["accounts"][0].pop("models")
    assert json.dumps(all_available, sort_keys=True) == json.dumps(
        windows.build_windows(usage, now=NOW), sort_keys=True)


def test_inputs24_available_models_keep_identical_answers(monkeypatch):
    import oc_allocator_plan as plan
    from test_oc_allocator_plan import SOL, problem, program, seat
    pr = problem([program(choices=[seat("gpt-6-astra@xhigh", "chatgpt"),
                                    seat(SOL, "chatgpt", tier="acceptable")])], horizon=6)
    pr["windows"][0]["models"] = {"gpt-6-astra": {"available": True}}
    actual_solver, actual_fill = plan.solve(pr, time_limit=15), loop.greedy_fill(pr)
    monkeypatch.setattr(windows, "model_available", lambda *args, **kwargs: True)
    assert json.dumps(plan.solve(pr, time_limit=15), sort_keys=True) == json.dumps(actual_solver, sort_keys=True)
    assert json.dumps(loop.greedy_fill(pr), sort_keys=True) == json.dumps(actual_fill, sort_keys=True)


@pytest.mark.parametrize("used", [False, True])
def test_inputs24_go_first_use_and_monday_week_reach_windows(tmp_path, used):
    from datetime import datetime, timezone
    import sqlite3
    from oc_usage_ledger import parse_ledger
    now = datetime(2026, 11, 17, 12, tzinfo=timezone.utc).timestamp()
    monday = datetime(2026, 11, 16, tzinfo=timezone.utc).timestamp()
    settings = {"providers": ["opencode-go"], "limits": {"deepseek-v4.1-flash": 200},
                "windows": [
                    {"id": "5h", "seconds": 18000, "share": .2, "reset": "first_use"},
                    {"id": "weekly", "seconds": 604800, "share": .5, "reset": "weekly_utc"},
                    {"id": "monthly", "share": 1, "anchor": "2026-11-10T00:00:00Z"}]}
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE calls (provider TEXT, model TEXT, timestamp REAL, usage_known INTEGER, api_proxy_usd REAL)")
    db.execute("INSERT INTO calls VALUES ('opencode-go','deepseek-v4.1-flash',?,1,2)", (monday - 60,))
    if used:
        db.execute("INSERT INTO calls VALUES ('opencode-go','deepseek-v4.1-flash',?,1,1)", (now - 7200,))
    parsed = parse_ledger(db, settings, now)
    db.close()
    account = {"id": "ledger:go", "provider": "ledger", "status": "ok", "observed_at": now, **parsed}
    rows = {w["source_id"]: w for w in windows.build_windows(
        {"accounts": [account]}, now=now, ledger_settings={"ledger:go": settings})}
    short = rows["5h"]
    assert short["opens_at_first_use"] and not short["rolling"]
    assert short["reset"] == (now + 3 * 3600 if used else None)
    assert short["paced_room"] is None
    assert loop.rolling_peak({**short, "seconds": short["width"]}, 3, now, now + 4 * 3600) == (
        short["used"] + 3)
    assert rows["weekly"]["reset"] == monday + 604800
    assert rows["weekly"]["used"] == (1 if used else 0)
    assert not rows["weekly"]["rolling"] and windows.has_paced_line(rows["weekly"])
    assert rows["monthly"]["used"] == (3 if used else 2)


def test_inputs24_legacy_rolling_ledger_stays_rolling():
    from test_oc_allocator_plan import NOW
    usage = {"accounts": [{"id": "ledger:old", "provider": "ledger", "status": "ok",
                           "observed_at": NOW, "windows": [{
                               "id": "5h", "kind": "rolling_5h", "scope": "account",
                               "unit": "percent", "limit": 100, "used": 0, "seconds": 18000,
                               "resets_at": None, "reset_semantics": "unknown"}]}]}
    row = windows.build_windows(usage, now=NOW)[0]
    assert row["rolling"] and not row["opens_at_first_use"]
