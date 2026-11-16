"""Reduced frozen grids; the full benchmark is a separately collected command."""
import builtins
import copy
import hashlib
import importlib
import json
from pathlib import Path
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
FIXTURES = Path(__file__).parent / "fixtures" / "allocator" / "replay"


def module():
    return importlib.import_module("oc_allocator_replay")


@pytest.fixture(autouse=True)
def state_home(tmp_path, monkeypatch):
    monkeypatch.setenv("OC_ALLOCATOR_STATE", str(tmp_path))


@pytest.fixture(scope="module")
def traces():
    return module().load(FIXTURES / "hourly.json")


@pytest.mark.parametrize("group", ["claude", "chatgpt"])
def test_reduced_table_matches_the_original_draws_exactly(traces, group):
    replay = module()
    n, baseline, programs = traces
    window = replay.Window(n, baseline[group], programs[group], 0, 1.3)
    rows = replay._json(FIXTURES / "reduced_expected.json")["rows"]
    for row in rows:
        if row["group"] != group:
            continue
        actual = (replay.bucket_simulate(window, replay.BUCKET_CONFIGS[row["config"]], 0)
                  if row["model"] == "buckets" else
                  replay.base_simulate(window, replay.BASE_CONFIGS[row["config"]], 0))
        for name, expected in row["expected"].items():
            assert actual[name] == expected, (row["config"], name)


def test_frozen_extract_hashes_and_counts_are_pinned():
    for name, count, digest in [
        ("hourly.json", 2738, "6dc3b5910a3779a3f9940e70e24e34eb9ffeb03f31a000a5ca2c99d648a551c1"),
        ("hourly_roles.json", 5434, "57ad824e725bb50ad4588e8dfac97a21c7bca7e7ac6e240b0dc4f63e8682c003")]:
        content = (FIXTURES / name).read_bytes()
        assert hashlib.sha256(content).hexdigest() == digest
        assert len(json.loads(content)) == count


def test_work_is_separately_deferred_and_lost_without_changing_landing(traces):
    replay = module()
    n, baseline, programs = traces
    window = replay.Window(n, baseline["claude"], programs["claude"], 0, 1.3)
    base = replay.base_simulate(window, replay.BASE_CONFIGS["fable_w0.5"], 0)
    bucket = replay.bucket_simulate(window, replay.BUCKET_CONFIGS["band 2h, pool relay 3h"], 0)
    assert base["deferred"] == 0 and base["lost"] > 0
    assert bucket["deferred"] > 0 and bucket["unfinished"] > 0
    assert bucket["lost"] == bucket["discarded"] + bucket["unfinished"]
    stretched = replay.base_simulate(window, replay.BASE_CONFIGS["fable_w0.5"], 0, stretch=True)
    assert stretched["deferred"] > 0
    assert stretched["lost"] == stretched["discarded"] + stretched["unfinished"]


def test_history_comparison_does_not_invent_points():
    rows = module().history_comparison(FIXTURES / "hourly.json")
    assert len(rows) == 2
    assert all(row["status"] == "not comparable" for row in rows)
    assert all(row["normalized_history"] == pytest.approx(100) for row in rows)
    assert all("meter start and end" in row["needed"] for row in rows)


def test_aim_acceptance_exposes_individual_misses_and_ten_waits():
    sample = {"landing": 98., "waits": 10}
    current = {"rows": [{"group": "chatgpt", "live": {"landing": 95.5}, "samples": [{**sample, "live": True}]}]}
    result = module().acceptance_check({"published_grid": True, "rows": [{"met": True}]},
                                       current, [], {}, 95)
    assert result["a"] is True
    assert result["c"][0]["mean_met"] is True
    assert result["c"][0]["outside_aim"] == 1 and result["c"][0]["outside_waits"] == 1
    assert result["c"][0]["met"] is False


def test_cast_rule_port_matches_original(traces):
    replay = module()
    cast = replay.HistoricalCast()
    _, baseline, programs = cast.load(FIXTURES / "hourly_roles.json")
    actual = cast.simulate(cast.window(baseline, programs, 0, 1.3), 10, 0, solver="rule")
    assert actual == replay._json(FIXTURES / "reduced_expected.json")["cast_rule"]


def test_cast_expected_table_has_all_percentage_columns():
    rows = module()._cast_expected(FIXTURES / "run_exact.txt")
    assert len(rows) == 8
    assert len(rows[(1.3, 10)]) == 10
    assert rows[(1.3, 10)][6] == 65.7


def test_ortools_missing_skips_only_cast(monkeypatch):
    original = builtins.__import__
    def missing(name, *args, **kwargs):
        if name.startswith("ortools"):
            raise ImportError("OR-Tools not installed")
        return original(name, *args, **kwargs)
    monkeypatch.setattr(builtins, "__import__", missing)
    assert module().cast_regression("not read", "not read") == {
        "skipped": "OR-Tools not installed", "rows": []}


def test_exact_cast_comparison_with_recording_model(monkeypatch):
    replay = module()
    expected = replay._cast_expected(FIXTURES / "run_exact.txt")
    class Model:
        pools = ("gpt", "cl", "grok", "kimi", "glm", "go")
        def load(self, path):
            return 168, None, None
        def window(self, baseline, programs, start, multiple):
            return multiple
        def simulate(self, window, importance, seed, solver):
            row = expected[(window, importance)]
            return {"land": row[:6], "all": row[6] / 100,
                    "cls": dict(zip(("doing", "cond", "sup"), (v / 100 for v in row[7:])))}
    monkeypatch.setattr(replay, "HistoricalCast", Model)
    monkeypatch.setitem(sys.modules, "ortools", types.ModuleType("ortools"))
    library = types.ModuleType("ortools.linear_solver")
    library.pywraplp = object()
    monkeypatch.setitem(sys.modules, "ortools.linear_solver", library)
    result = replay.cast_regression("recording model", FIXTURES / "run_exact.txt")
    assert len(result["rows"]) == 8 and all(row["met"] for row in result["rows"])


def test_exact_solver_optional_smoke():
    pytest.importorskip("ortools.linear_solver.pywraplp")
    model = module().HistoricalCast()
    flows = {s: (1. if s == "g_doing" else 0.) for s in model.streams}
    options = {"fixture": {s: model.permitted(s, 10, False) for s in model.streams}}
    chosen, load = model.exact_look(["fixture"], {"fixture": ([0.] * 6, flows)}, [100.] * 6, options, 10)
    assert chosen["fixture"][1] == 1 and max(load) <= 100


def test_reduced_main_finishes_when_cast_is_skipped(monkeypatch, tmp_path, capsys):
    replay = module()
    monkeypatch.setattr(replay, "cast_regression", lambda *args, **kwargs: {
        "skipped": "OR-Tools not installed", "rows": []})
    before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in FIXTURES.rglob("*") if p.is_file()}
    assert replay.main(["--seeds", "1", "--stride", "168"]) == 0
    text = capsys.readouterr().out
    assert all(f"({letter})" in text for letter in "abcd")
    assert "about 3.05 independent weeks" in text
    assert "reduced grid, not the published acceptance run" in text
    assert "not comparable" in text and "skipped: OR-Tools not installed" in text
    assert "historical cast ordering from the 2026 replay, not Dan's policy" in text
    assert "deferred (served late)" in text and "lost before horizon" in text
    assert not list(tmp_path.iterdir())
    assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in before}


def test_historical_exception_is_exactly_one_sealed_fixture():
    replay = module()
    exempt = FIXTURES / "historical" / "historical_cast_2026.json"
    def walk(value, path):
        if isinstance(value, dict):
            ratings = value.get("ratings") or {}
            grok = [v for k, v in ratings.items() if "grok" in k.lower()]
            glm = [v for k, v in ratings.items() if "glm" in k.lower()]
            if grok and glm:
                assert min(grok) >= min(glm), path
            tiers = ("preferred", "acceptable", "last_resort")
            flattened = [(str(seat).lower(), rank) for rank, tier in enumerate(tiers)
                         for seat in value.get(tier, []) if isinstance(value.get(tier), list)]
            grok = [rank for seat, rank in flattened if "grok" in seat]
            glm = [rank for seat, rank in flattened if "glm" in seat]
            if grok and glm:
                assert min(grok) >= min(glm), path
            assert not any("fable" in seat for seat, rank in flattened if rank == 0), path
            for item in value.values():
                walk(item, path)
        elif isinstance(value, list):
            for item in value:
                walk(item, path)
    for path in (FIXTURES.parent).rglob("*.json"):
        if path != exempt:
            walk(json.loads(path.read_text()), path)
    data = replay._json(exempt)
    for stream in ("g_doing", "c_doing"):
        options = data["options"][stream]
        assert next(o[3] for o in options if o[1] == "grok") < next(o[3] for o in options if o[1] == "glm")
    assert replay.HISTORICAL_CAST == exempt
    for path in Path(__file__).parent.glob("oc_allocator*.py"):
        if path.name != "oc_allocator_replay.py":
            assert "historical_cast_2026" not in path.read_text()


def test_production_replay_has_no_path_insertion_or_timeout():
    source = Path(module().__file__).read_text()
    assert "sys.path.insert" not in source
    assert "SetTimeLimit(" not in source
    assert "subprocess" not in source
