"""Track 1c (WO-13): demand inputs and cockpit artifacts read through Room and fail closed.

An ordinary empty store keeps its ordinary meaning; an unimported W6 store, or a registered
artifact that was deleted or tampered with, raises CoverageError and exits 5 at the CLI.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_w6_alloc_p1_store as legacy  # noqa: E402

P = legacy.P
NOW = legacy.NOW
LOOK_ID = "look:track-c"
KEY = "track-c-program"
PROBLEM = {"programs": [{
    "key": KEY, "program": P,
    "demand": {"prior": {"d": 0.5}, "constants": {"x": 1}},
    "ladders": {"implementers": {"roles": ["implementer"]}},
}]}


def telemetry():
    import importlib
    return importlib.import_module("allocator_telemetry")


def cockpit():
    import importlib
    return importlib.import_module("oc_allocator_cockpit")


def coverage_error():
    from engine.alloc import CoverageError
    return CoverageError


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ENGINE_DIR", str(tmp_path / "engine"))
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path / "allocator"))
    return tmp_path


def engine_path(home):
    return home / "engine" / "engine.sqlite3"


def admitted_store(home):
    from engine.alloc import Allocator
    from engine.store import Store
    store = Store.open(engine_path(home), create=True)
    Allocator(store)
    return store


def write_file(home, name, payload):
    path = home / "artifacts" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def register(home, path, kind):
    from engine.alloc import Allocator
    from engine.store import Store
    payload = path.read_bytes()
    with Store.open(engine_path(home), create=True) as store:
        Allocator(store).register_artifact(
            artifact_id=f"{kind}:{LOOK_ID}:{path.name}", look_id=LOOK_ID, artifact_kind=kind,
            path=str(path), sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload))


def set_last_look(home):
    from engine.store import Store
    with Store.open(engine_path(home)) as store:
        with store.write("alloc") as tx:
            tx.execute("UPDATE alloc_look_state SET last_look_id=? WHERE scope='*'", (LOOK_ID,))


def commit_problem(home):
    path = write_file(home, "problem.json", PROBLEM)
    register(home, path, "problem_input")
    set_last_look(home)
    return path


def add_queue_exposure(home):
    from engine.store import Store
    with Store.open(engine_path(home)) as store:
        legacy.insert(store, "alloc_queue", queue_key=KEY, program=P, updated_at=NOW,
                      updated_by="fixture", source="dan",
                      demand_exposure_json=json.dumps([[NOW, 2.0]]))


def look_record():
    return {
        "look": NOW, "look_id": LOOK_ID,
        "allocation": {"schema": "seat-allocation/2", "look": NOW, "decider": "solver",
                       "programs": [{"key": P, "program": P, "words": "Track C program",
                                     "class": "ordinary", "care": "flexible", "lines": 2,
                                     "why": "fixture"}]},
        "compiled_programs": {"schema": "allocator-programs/1", "programs": [
            {"key": P, "program": P, "words": "Track C program", "class": "ordinary",
             "care": "flexible", "lines": 2, "demand": {"duty": 0.5}}]},
        "problem": {"schema": "seat-allocation-problem/2", "now": NOW, "programs": [
            {"key": P, "program": P, "demand": {"prior": {}, "constants": {}}, "ladders": {}}]},
        "context": {"now": NOW, "windows": [], "rates": [], "multipliers": {}, "seed": 1,
                    "runs": 10, "horizon_hours": 24},
    }


def commit_look(home):
    path = write_file(home, "look.json", look_record())
    register(home, path, "look_snapshot")
    set_last_look(home)
    return path


def break_file(path, fault):
    if fault == "missing":
        path.unlink()
    else:
        path.write_text('{"tampered": true}', encoding="utf-8")


def usage_db(home):
    path = home / "usage.sqlite3"
    sqlite3.connect(path).close()
    return path


def stub_pools(monkeypatch):
    import allocator_status
    monkeypatch.setattr(allocator_status, "_read_status_inputs",
                        lambda args: ({"usage": {}, "running": {}}, []))
    monkeypatch.setattr(allocator_status, "build_status", lambda *args, **kwargs: {
        "schema": "allocator-status/1", "as_of": NOW, "notes": [],
        "programs": [], "accounts": [], "windows": [], "landing_aim": .95,
        "claude_reserve_points_a_day": 10, "openrouter_dollars_a_day": 20})


# --- allocator_telemetry._demand_state_inputs ------------------------------------------------


def test_missing_engine_store_is_an_ordinary_empty_answer(home):
    assert telemetry()._demand_state_inputs(None) == ({}, {})


def test_admitted_store_without_look_is_an_ordinary_empty_answer(home):
    admitted_store(home).close()
    assert telemetry()._demand_state_inputs(None) == ({}, {})


def test_registered_look_without_problem_artifact_is_an_ordinary_empty_answer(home):
    admitted_store(home).close()
    set_last_look(home)
    assert telemetry()._demand_state_inputs(None) == ({}, {})


def test_registered_problem_and_queue_ledgers_read_through_room(home):
    admitted_store(home).close()
    commit_problem(home)
    add_queue_exposure(home)
    programs, exposure = telemetry()._demand_state_inputs(None)
    assert programs == {KEY: {"root": P, "primary_roles": ["implementer"], "conductor_roles": [],
                              "prior": {"d": 0.5}, "constants": {"x": 1}}}
    assert exposure == {KEY: [[NOW, 2.0]]}


def test_unimported_store_raises_and_cli_exits_5(home, capsys):
    with legacy.database(engine_path(home), old=True):
        pass
    with pytest.raises(coverage_error(), match="w6_cutover_import_required"):
        telemetry()._demand_state_inputs(None)
    import oc_allocator
    assert oc_allocator.main(["telemetry", "demand", "--db", str(usage_db(home))]) == 5
    assert "w6_cutover_import_required" in capsys.readouterr().err


@pytest.mark.parametrize("fault", ["missing", "tampered"])
def test_registered_problem_fails_closed_and_cli_exits_5(home, capsys, fault):
    admitted_store(home).close()
    problem = commit_problem(home)
    break_file(problem, fault)
    with pytest.raises(coverage_error(), match="artifact integrity failed"):
        telemetry()._demand_state_inputs(None)
    import oc_allocator
    assert oc_allocator.main(["telemetry", "demand", "--db", str(usage_db(home))]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err


# --- oc_allocator_cockpit --------------------------------------------------------------------


@pytest.mark.parametrize("fault", ["missing", "tampered"])
def test_registered_look_snapshot_fails_closed_and_verbs_exit_5(home, monkeypatch, capsys, fault):
    look = commit_look(home)
    break_file(look, fault)
    directory = home / "allocator"
    with pytest.raises(coverage_error(), match="artifact integrity failed"):
        cockpit()._latest(directory)
    stub_pools(monkeypatch)
    assert cockpit().main(["why", P]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err
    assert cockpit().main(["status"]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err
    assert cockpit().main(["what-if", P, "lines=3"]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err


@pytest.mark.parametrize("fault", ["missing", "tampered"])
def test_registered_problem_input_fails_closed_and_verbs_exit_5(home, monkeypatch, capsys, fault):
    look = commit_look(home)
    problem = commit_problem(home)
    break_file(problem, fault)
    record = json.loads(look.read_text(encoding="utf-8"))
    with pytest.raises(coverage_error(), match="artifact integrity failed"):
        cockpit()._problem(record, look)
    stub_pools(monkeypatch)
    assert cockpit().main(["status"]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err
    assert cockpit().main(["what-if", P, "lines=3"]) == 5
    assert "artifact integrity failed" in capsys.readouterr().err


def test_admitted_empty_store_status_zero_and_why_two(home, monkeypatch, capsys):
    admitted_store(home).close()
    stub_pools(monkeypatch)
    assert cockpit().main(["status"]) == 0
    assert "POOLS" in capsys.readouterr().out
    assert cockpit().main(["why", P]) == 2
    assert "no recorded choice" in capsys.readouterr().out


def test_missing_engine_store_status_zero_and_why_two(home, monkeypatch, capsys):
    stub_pools(monkeypatch)
    assert cockpit().main(["status"]) == 0
    assert "no look has run yet" in capsys.readouterr().out
    assert cockpit().main(["why", P]) == 2
    assert "no look has run yet" in capsys.readouterr().out
