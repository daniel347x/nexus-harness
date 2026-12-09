"""Fresh look reader sharing and diagnostic timing checks, entirely offline."""
from __future__ import annotations

import copy
import json
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

import allocator_actuation as actuation
import oc_allocator_loop as loop


@pytest.mark.parametrize("envelope", [
    {"sessions": [], "asOf": "fixed"},
    {"status": "partial", "notes": ["One runtime is unreadable."], "sessions": [
        {"sid": "b", "program": "[ap:MDQ6N8]", "role": "worker", "seat_role": "implementer", "pool": "chatgpt"},
        {"sid": "a", "program": "mdq6n8", "role": "conductor", "pool": "claude"},
        {"sid": "c", "program": "[ap:MDQ6N8]", "role": "unknown"},
        {"sid": "d", "program": "[ap:OTHER1]", "role": "quick worker"},
        None, {"sid": "missing"}]},
    {"sessions": [{"sid": "a", "program": "job:invalid", "role": "helper"}]},
    {"status": "error", "sessions": [], "error": "The runtime is unavailable."},
    {"sessions": [{"program": "[ap:MDQ6N8]"}]},
])
def test_p2_running_projection_matches_standalone_without_observing(monkeypatch, envelope):
    before = copy.deepcopy(envelope)
    receipt = {"exit_code": 0, "error": None, "stderr": "", "stdout": json.dumps(envelope)}
    calls = []
    monkeypatch.setattr(actuation, "_invoke", lambda args: calls.append(args) or copy.deepcopy(receipt))
    expected = actuation.count_lines("[ap:MDQ6N8]")
    actual = actuation.count_lines_from_running("[ap:MDQ6N8]", envelope)
    assert actual == expected
    assert calls == [["view", "--running", "--json", "--no-workflowy"]]
    assert envelope == before


def test_p2_live_counts_come_from_the_one_observation_never_a_second_reader(monkeypatch):
    programs = {"programs": [{"key": "queue", "program": "[ap:MDQ6N8]"}]}
    files = {"programs": programs, "prices": {}, "windows": [], "usage": {}}
    args = SimpleNamespace(now=42, statements=None, programs="programs", prices="prices",
                           windows="windows", usage="usage", running=None)
    monkeypatch.setattr(loop, "read_json", lambda path: copy.deepcopy(files[str(path)]))
    attribution = {"sessions": [{"sid": "ses_seat", "program": "[ap:MDQ6N8]"}],
                   "asOf": 42, "status": "partial", "notes": ["one backend is silent"]}
    calls, observed = [], []

    def launch(arguments):
        calls.append(arguments)
        return copy.deepcopy(attribution)

    def room_execution(*, room=None, attribution=None):
        observed.append(attribution)
        return {"sessions": [{"sid": "ses_seat", "program": "[ap:MDQ6N8]", "seat_role": "implementer"}],
                "asOf": 42000, "status": "ok", "notes": [], "error": None}

    monkeypatch.setattr(loop, "_launch", launch)
    monkeypatch.setattr(loop, "room_execution", room_execution)
    monkeypatch.setattr(actuation, "count_lines",
                        lambda root: pytest.fail("the look never falls back to a per-root reader"))
    windows, compiled, prices, running, counts, now = loop.read_live(args, {})
    assert calls == [["view", "--running", "--json", "--no-workflowy"]]     # attribution, the only launch
    assert observed == [attribution]                                      # joined by the one Room answer
    assert running["status"] == "ok" and running["asOf"] == 42000
    assert set(counts) == {"queue", "[ap:MDQ6N8]"}                        # both roots share that observation
    assert counts["queue"]["lines"] == 1 and counts["queue"]["seat_count"] == 1
    assert counts["[ap:MDQ6N8]"]["lines"] == 1


def test_p2_live_observation_never_falls_back_when_the_engine_cannot_answer(monkeypatch):
    args = SimpleNamespace(now=42, statements=None, programs="programs", prices="prices",
                           windows="windows", usage=None, running=None)
    files = {"programs": {"programs": []}, "prices": {}, "windows": []}
    monkeypatch.setattr(loop, "read_json", lambda path: copy.deepcopy(files[str(path)]))
    monkeypatch.setattr(loop, "_launch", lambda arguments: {"sessions": [], "notes": []})
    monkeypatch.setattr(loop, "room_execution", lambda **kw: (_ for _ in ()).throw(
        ValueError("the engine cannot answer for observed execution: fixture unreadable")))
    monkeypatch.setattr(actuation, "count_lines",
                        lambda root: pytest.fail("no observation must never become a fallback reading"))
    with pytest.raises(ValueError, match="engine cannot answer"):
        loop.read_live(args, {})


def test_p2_independent_live_readers_overlap_and_keep_serial_bytes(monkeypatch):
    import oc_allocator_compile as compiler
    import allocator_windows
    import oc_allocator_price
    running_started, usage_started, telemetry_started = (threading.Event() for _ in range(3))
    telemetry_finished = threading.Event()
    running = {"sessions": [], "claude_default_for_new_work": "personal"}
    programs = {"programs": [], "pools": {}}
    usage = {"subscriptions": {"accounts": []}}
    statements = {"schema": "fixture statements"}
    args = SimpleNamespace(now=42, statements=None, programs=None, prices=None,
                           windows=None, usage=None, running=None)
    calls, room_calls = [], []
    def launch(arguments):
        calls.append(tuple(arguments))
        if arguments[0] == "view":
            return {"sessions": [], "notes": []}                 # the seat attribution, readable
        if arguments[0] == "usage":
            usage_started.set()
            return copy.deepcopy(usage)
        assert arguments[:2] == ["usage_db", "query"]
        assert telemetry_finished.is_set(), "The cash owner must not overlap the ledger snapshot."
        return {"rows": []}
    def room_execution(*, room=None, attribution=None):
        room_calls.append(attribution)
        running_started.set()
        return copy.deepcopy(running)
    def read_statements(_directory):
        # Hang guards prove the dependency graph, not a performance threshold.
        assert running_started.wait(10)
        assert usage_started.wait(10)
        assert telemetry_started.wait(10)
        return copy.deepcopy(statements)
    def telemetry(pending, since, now):
        telemetry_started.set()
        compiled, exposure = pending.result(timeout=10)
        assert compiled == programs and exposure is None
        telemetry_finished.set()
        return {"rates": {}, "multipliers": {"rows": []}}
    monkeypatch.setattr(loop, "_launch", launch)
    monkeypatch.setattr(loop, "room_execution", room_execution)
    monkeypatch.setattr(loop, "read_statements", read_statements)
    monkeypatch.setattr(loop, "read_telemetry", telemetry)
    monkeypatch.setattr(compiler, "compile_programs", lambda *a: copy.deepcopy(programs))
    monkeypatch.setattr(allocator_windows, "build_windows", lambda *a, **k: [])
    monkeypatch.setattr(loop, "build_problem", lambda *a: {"windows": []})
    for _ in range(2):
        windows, compiled, prices, observed, counts, now = loop.read_live(args, {})
        assert windows == [] and observed == running and counts == {} and now == 42
        assert compiled["programs"] == programs["programs"]
        assert prices == {
            "rates": {}, "multipliers": {"rows": []}, "running": running,
            "remaining_hours": __import__("oc_allocator").DEFAULT_REMAINING_HOURS,
            "context": {"now": 42, "windows": [], "rates": {}, "multipliers": {},
                        "seed": 1, "runs": 200, "horizon_hours": 168},
            "input_basis": {"windows": "live Stage 1 windows", "programs": "live statements compiled by G2",
                            "prices": "live Stage 1 telemetry", "running": "live running envelope"},
            "statements": statements}
        assert {"running", "usage", "telemetry", "statements", "compile", "cash",
                "windows", "counts", "build_problem.preview", "read_live"} <= prices.timings.keys()
        assert "timings" not in json.loads(loop.canonical(prices))
        running_started.clear()
        usage_started.clear()
        telemetry_started.clear()
        telemetry_finished.clear()
    assert sum(command[0] == "view" for command in calls) == 2
    assert sum(command[0] == "usage" for command in calls) == 2
    assert sum(command[0] == "usage_db" for command in calls) == 2
    assert room_calls == [{"sessions": [], "notes": []}] * 2                   # one Room answer per look


def test_p2_solve_wall_diagnostics_never_enter_decision_bytes(monkeypatch):
    from oc_allocator_plan import PlanAnswer
    answer = PlanAnswer(schema="seat-allocation/2", programs=[])
    answer.timings = {"plan": {"build": .25}, "look": {"solve": .5}}
    plan = SimpleNamespace(solve=lambda *a, **k: answer)
    original = loop.importlib.import_module
    monkeypatch.setattr(loop.importlib, "import_module",
                        lambda name: plan if name == "oc_allocator_plan" else original(name))
    before = loop.canonical(answer)
    timings = {"unheld": [], "held": [], "fleet": []}
    problem = {"language": {"defaults": {"solve_seconds": 60}}}
    for name in timings:
        assert loop._decide_once(problem, None, fresh_logins={}, time_limit=60,
                                 timings=timings, pass_name=name) is answer
        assert timings[name][0]["wall_seconds"] >= 0
        assert timings[name][0]["solver_wall_seconds"] == answer.timings
    assert loop.canonical(answer) == before
    assert problem == {"language": {"defaults": {"solve_seconds": 60}}}


def test_p2_saved_look_timings_stay_outside_inputs_state_and_allocation(tmp_path, monkeypatch):
    from test_oc_allocator_loop import FIXTURE, seeded
    fixture = json.loads(FIXTURE.read_text())
    monkeypatch.setattr(loop, "decide", lambda problem, last, **kwargs: loop.greedy_fill(problem))
    monkeypatch.setattr(loop, "_launch", lambda *a, **k: pytest.fail("No external reader or action belongs here."))
    records, states = [], []
    for index in range(2):
        f = copy.deepcopy(fixture)
        if index:
            f["prices"] = loop._TimedInputs(f["prices"], timings={"running": 1.25, "telemetry": 2.5})
        record, state, cockpit = loop.perform_look(f["windows"], f["programs"], f["prices"], f["running"],
                                                  seeded(f), tmp_path / str(index), f["now"])
        records.append(record)
        states.append(state)
        saved = json.loads((tmp_path / str(index) / state["last_allocation"]).read_text())
        assert saved["timings"] == record["timings"]
        assert set(record["timings"]["build_problem"]) == {"initial", "final"}
        assert set(record["timings"]["solves"]) == {"unheld", "held", "fleet"}
        for key in ("allocation", "problem", "context", "evaluator_context", "programs", "statements"):
            assert "timings" not in loop.canonical(record[key])
        assert "timings" not in loop.canonical(state) and "telemetry" not in cockpit.casefold()
    for key in ("allocation", "problem", "context", "evaluator_context", "programs", "statements"):
        assert loop.canonical(records[0][key]) == loop.canonical(records[1][key])
    assert records[1]["timings"]["readers"] == {"running": 1.25, "telemetry": 2.5}
