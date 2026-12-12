"""Immutable W6A-P4: numeric parity, typed solver references and stored evidence."""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3

import pytest

from test_w6_alloc_p1_store import NOW, P, api, call, database, insert, need, owner_operation, rows
from test_w6_alloc_p2_room_cli import items, unwrap

FIXTURES = Path(__file__).parent / "fixtures" / "allocator"


def typed_keys(value):
    """Adapt frozen pre-W6 fixture keys at this external test-input boundary."""
    if isinstance(value, dict):
        return {(tuple(k.split("|")) if isinstance(k, str) and "|" in k else k): typed_keys(v)
                for k, v in value.items()}
    if isinstance(value, list):
        return [typed_keys(x) for x in value]
    return value


def small_problem():
    """Use the existing public problem builder, not a fake LP or fake solver."""
    import oc_allocator_loop as loop
    f = json.loads((FIXTURES / "loop" / "look.json").read_text())
    f["now"] = NOW
    for w in f["windows"]:
        w.update(used=0, resets_at=NOW+86400, pace={})
    p = f["programs"]["programs"][0]
    p.update(key=P, program=P, **{"class": "important"})
    p.update(start=None, hard=True, hold_lines=1, share=1, max_lines=1)
    f["prices"]["programs"][P] = f["prices"]["programs"].pop("[ap:EXAMPLE]")
    state = loop.initial_state()
    state["programs"][P] = {"state": "running", "lines": 1, "seats": {}, "audit_level": "standard",
                             "since": NOW-86400}
    f["programs"]["horizon_hours"] = 6
    problem = loop.build_problem(f["windows"], f["programs"], typed_keys(f["prices"]), state, NOW)
    loop.apply_rules(problem, state)
    return problem


@pytest.mark.parametrize("kind,value,limit", [
    ("fraction_of_limit", .8, 80), ("absolute", 80, 80), ("absolute", 0, 0),
])
def test_typed_cap_matches_numeric_price_kernel_and_boundary(kind, value, limit):
    import oc_allocator_price as price
    m = api("engine.alloc.models")
    cap = need(m, "Cap")(kind, value, "fraction" if kind == "fraction_of_limit" else "points")
    window = {"id": "pool:main/weekly", "account": "pool:main", "pool": "pool", "unit": "points",
              "scope": "account", "kind": "weekly", "limit": 100, "used": 0,
              "resets_at": 3600, "seconds": 3600, "basis": "measured", "pace": {}}
    for spent, expected in ((limit, True), (limit+1, False)):
        profiles = {window["id"]: [{"start": 0, "end": 3600, "mean": spent, "p90": spent}]}
        def run(c):
            return price.fits_now({}, {"now": 0, "windows": [window], "profiles": profiles,
                                      "program": {"share": 1, "cap": {"pool": c}}})
        actual, numeric = run(cap), run(limit)
        assert actual["fits"] is expected
        assert actual == numeric


def test_price_retains_frozen_numeric_figures_with_typed_inputs():
    import oc_allocator_price as price
    m = api("engine.alloc.models")
    context = typed_keys(json.loads((FIXTURES / "price" / "context.json").read_text()))
    plan = {"program": context["program"].get("program", "[ap:P]"), "lines": 2,
            "audit_level": "thorough", "final_audit": False,
            "seats": {name: ladder["seats"][0] for name, ladder in context["program"]["ladders"].items()}}
    context["program"]["cap"] = {"chatgpt": m.Cap("fraction_of_limit", .8, "fraction")}
    before = copy.deepcopy((plan, context))
    typed = price.price(plan, context)
    numeric_context = copy.deepcopy(context)
    for w in numeric_context["windows"]:
        if w["pool"] == "chatgpt":
            numeric_context["program"]["cap"]["chatgpt"] = .8 * w["limit"]
    numeric = price.price(plan, numeric_context)
    # The input hash may differ because one input has an explicitly typed cap.
    for key in ("figures", "fits_now", "windows"):
        assert typed[key] == numeric[key]
    assert (plan, context) == before


def test_status_uses_typed_lookbacks_with_exact_one_six_twenty_four_hour_totals(tmp_path):
    import allocator_status as status
    m = api("engine.alloc.models")
    values = status.LOOKBACKS
    typed = list(values.values()) if isinstance(values, dict) else list(values)
    assert typed and all(isinstance(v, m.Lookback) for v in typed)
    assert sorted(x.duration_seconds for x in typed) == [3600, 21600, 86400]
    path = tmp_path / "usage.sqlite"
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE calls(id TEXT,session_id TEXT,timestamp REAL,provider TEXT,billing_account TEXT,
                           model TEXT,thinking_level TEXT,api_proxy_usd REAL,glm_credits REAL,source_cost_usd REAL);
        CREATE TABLE sessions(id TEXT,program_root TEXT,seat_role TEXT,agent TEXT);
        CREATE TABLE programs(id TEXT,name TEXT);
        """)
        db.execute("INSERT INTO programs VALUES (?,?)", (P, "A measured program"))
        db.execute("INSERT INTO sessions VALUES ('s',?,'implementer','quick-sol61-xhigh')", (P,))
        for ident, age, amount in (("one", 3599, 2), ("six", 21599, 3), ("day", 86399, 4), ("old", 86401, 8)):
            db.execute("INSERT INTO calls VALUES (?,'s',?,'openai','personal','gpt-6.1-sol','xhigh',?,NULL,NULL)",
                       (ident, NOW-age, amount))
    report, cash, weights, notes = status.read_ledger_burn(
        path, [{"id": "chatgpt:personal", "provider": "chatgpt"}], {P: {}}, now=NOW)
    burn = report[P]["burn"][0]
    formatted = {m.format_lookback(k) if isinstance(k, m.Lookback) else k: v
                 for k, v in burn["amounts"].items()}
    assert sorted(formatted.values()) == [2, 5, 9]
    assert not notes


class WriteOnlyLabel(str):
    """Debug text can be emitted, never inspected to recover a solver identity."""
    def forbidden(self, *a, **kw):
        raise AssertionError("Solver decisions inspected a human debug label instead of a closed reference")
    startswith = endswith = split = rsplit = index = find = removesuffix = forbidden
    __contains__ = forbidden


def poison(model):
    model.names[:] = [WriteOnlyLabel(f"Opaque column {i}") for i in range(len(model.names))]
    for i, row in enumerate(model.rows):
        row.name = WriteOnlyLabel(f"Opaque constraint {i}")
    for i, risk in enumerate(model.risks):
        risk.name = WriteOnlyLabel(f"Opaque risk {i}")
    return model


def ref_values(mapping):
    return list(mapping.values()) if isinstance(mapping, dict) else list(mapping)


def test_closed_ref_maps_cover_model_geometry_and_funding_obstruction_ignores_labels(monkeypatch):
    import oc_allocator_plan as plan
    m = api("engine.alloc.models")
    problem = small_problem()
    built = plan._build_model(problem, relaxed=False)
    assert hasattr(built, "var_refs") and hasattr(built, "row_refs") and hasattr(built, "risk_refs")
    variables, constraints, risks = (ref_values(getattr(built, n)) for n in ("var_refs", "row_refs", "risk_refs"))
    assert len(variables) == len(built.lower) and len(constraints) == len(built.rows)
    assert len(risks) == len(built.risks)
    assert all(isinstance(v.kind, m.VariableRefKind) for v in variables)
    assert all(isinstance(v.kind, m.ConstraintRefKind) for v in constraints + risks)
    expected = plan._funding_obstruction(built, 0)
    actual = plan._funding_obstruction(poison(built), 0)
    def semantic(value):
        if isinstance(value, dict):
            return {k: semantic(v) for k, v in value.items() if k not in ("row", "name")}
        return [semantic(v) for v in value] if isinstance(value, list) else value
    assert semantic(actual) == semantic(expected)


def test_plan_binding_windows_and_allocation_are_independent_of_debug_names(monkeypatch):
    import oc_allocator_plan as plan
    m = api("engine.alloc.models")
    problem = small_problem()
    baseline = plan.solve(copy.deepcopy(problem))
    assert baseline.get("schema") == "seat-allocation/2", baseline
    build = plan._build_model
    seen = []
    def labels(*a, **kw):
        model = build(*a, **kw)
        assert all(isinstance(v.kind, m.VariableRefKind) for v in ref_values(model.var_refs))
        seen.append(model)
        return poison(model)
    monkeypatch.setattr(plan, "_build_model", labels)
    actual = plan.solve(copy.deepcopy(problem))
    assert seen and actual.get("schema") == baseline["schema"]
    for a, b in zip(actual["programs"], baseline["programs"]):
        for field in ("key", "lines", "seats", "role_seats", "audit_level", "state"):
            assert a[field] == b[field]
        assert a.get("wait") == b.get("wait")
    assert actual.get("pools") == baseline.get("pools")


def test_plan_program_cap_uses_Cap_not_a_string_slicer():
    import oc_allocator_plan as plan
    m = api("engine.alloc.models")
    problem = small_problem()
    problem["programs"][0]["cap"] = {"chatgpt": m.Cap("fraction_of_limit", .8, "fraction")}
    typed = plan.solve(copy.deepcopy(problem))
    problem["programs"][0]["cap"] = {"chatgpt": m.Cap("absolute", 80, "points")}
    absolute = plan.solve(copy.deepcopy(problem))
    assert typed.get("schema") == absolute.get("schema") == "seat-allocation/2"
    assert [r["lines"] for r in typed["programs"]] == [r["lines"] for r in absolute["programs"]]
    assert typed["programs"][0]["seats"] == absolute["programs"][0]["seats"]


def test_price_runs_cells_have_opaque_ids_and_lossless_separate_columns(tmp_path):
    from engine.room import Room
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        run = {"run_id": "run-1", "look_id": "look-1", "program": P, "seed": 1,
               "basis_fingerprint": "b"*64, "schema_version": "allocator-price-run/1", "created_at": NOW}
        cell = {"program": P, "ladder": "implementers", "role": "quick worker", "agent": "sol61-xhigh",
                "model": "gpt-6.1-sol", "effort": "xhigh", "account": "personal", "pool": "chatgpt",
                "window_id": "chatgpt:personal/weekly", "mean_rate": 2.5, "p90_rate": 3.5,
                "evidence_label": "measured", "speed_value": 1.5, "speed_label": "prior", "fallback_code": ""}
        owner_operation(writer, "alloc_price_runs", "create", run, cells=[cell])
        stored = rows(store, "alloc_price_cells")
        assert len(stored) == 1
        ident = stored[0]["cell_id"]
        assert ident and "|" not in ident and all(c in "0123456789abcdef" for c in ident.lower())
        for key, value in cell.items():
            assert stored[0][key] == value
        answer = need(Room.over(store), "allocator_price_runs")(run_id="run-1", include_cells=True)
        text = json.dumps(unwrap(answer))
        assert ident in text and "quick worker" in text and "xhigh" in text
        assert rows(store, "alloc_price_runs")[0]["basis_fingerprint"] == run["basis_fingerprint"]


def test_optional_pricing_persistence_uses_Allocator_without_Room_dependency(tmp_path, monkeypatch):
    import oc_allocator_price as price
    from engine.room import Room
    context = typed_keys(json.loads((FIXTURES / "price" / "context.json").read_text()))
    selected = {"program": "[ap:P]", "lines": 2, "audit_level": "thorough", "final_audit": False,
                "seats": {n: ladder["seats"][0] for n, ladder in context["program"]["ladders"].items()}}
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        monkeypatch.setattr(Room, "open", lambda *a, **kw: pytest.fail("P4 must not depend on P2 Room"))
        pure = price.price(selected, context)
        signature = inspect.signature(price.price)
        channels = {}
        for name, parameter in signature.parameters.items():
            if not any(word in name for word in ("allocator", "store", "persist", "writer")):
                continue
            channels[name] = (True if isinstance(parameter.default, bool) or parameter.annotation is bool else
                              writer.store if "store" in name or name in {"db", "database"} else writer)
        if any(p.kind == p.VAR_KEYWORD for p in signature.parameters.values()):
            channels.setdefault("allocator", writer)
        assert channels, "Bind the implementation's optional persistence channel in this test-only adapter"
        persisted = call(price, "price", plan=selected, context=context, run_id="persisted-price",
                         look_id="look-price", **channels)
        for key in ("figures", "fits_now", "windows"):
            assert persisted[key] == pure[key]
        assert rows(store, "alloc_price_runs") and rows(store, "alloc_price_cells")


@pytest.mark.parametrize("damage", ["tamper", "missing"])
def test_artifact_registry_verifies_SHA256_without_sibling_fallback(tmp_path, damage):
    from engine.room import Room
    blob = tmp_path / "opaque-evidence.bin"
    payload = b'{"schema":"seat-allocation-problem/2","programs":[]}'
    blob.write_bytes(payload)
    sibling = blob.with_suffix(".problem.json")
    sibling.write_bytes(payload)  # A tempting legacy fallback must never rescue the bad registry entry.
    with database(tmp_path / "engine.sqlite3") as (store, writer):
        record = dict(artifact_id="artifact-1", look_id="look-1", artifact_kind="problem_input",
                      path=str(blob), sha256=hashlib.sha256(payload).hexdigest(), size_bytes=len(payload),
                      schema_name="seat-allocation-problem/2", created_at=NOW)
        owner_operation(writer, "alloc_artifacts", "create", record)
        room = Room.over(store)
        assert "artifact-1" in json.dumps(need(room, "allocator_artifacts")(look_id="look-1"))
        if damage == "tamper":
            blob.write_bytes(b"Changed after registration")
        else:
            blob.unlink()
        try:
            answer = room.allocator_artifacts(look_id="look-1")
        except api().CoverageError:
            pass
        else:
            assert answer["ok"] is False, "Bad evidence must not become a successful artifact read"
            from oc_room import exit_code
            assert exit_code(answer) == 5


@pytest.mark.parametrize("group", ["claude", "chatgpt"])
def test_preserved_REPRODUCTION_ROWS_reduced_numeric_benchmarks(group):
    import oc_allocator_replay as replay
    n, baseline, programs = replay.load(FIXTURES / "replay" / "hourly.json")
    window = replay.Window(n, baseline[group], programs[group], 0, 1.3)
    expected = json.loads((FIXTURES / "replay" / "reduced_expected.json").read_text())["rows"]
    checked = []
    for row in expected:
        if row["group"] != group or row["config"] not in replay.REPRODUCTION_ROWS:
            continue
        actual = replay.bucket_simulate(window, replay.BUCKET_CONFIGS[row["config"]], 0)
        for key, value in row["expected"].items():
            assert actual[key] == pytest.approx(value) if isinstance(value, (int, float)) else actual[key] == value
        checked.append(row["config"])
    assert checked, "The parity fixture must actually cover a REPRODUCTION_ROWS benchmark"
