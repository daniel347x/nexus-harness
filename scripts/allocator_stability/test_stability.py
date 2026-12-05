"""Targeted tests for the replay, not the allocator's broad test set."""
from __future__ import annotations

import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from allocator_stability.chain import journal_stub
from allocator_stability.frozen import (canonical, compiled_programs, perturb,
                                        reconstruct_state, refresh_observations)
from allocator_stability.metrics import compare_decisions, input_drift, pause_counts
from allocator_stability.oracle import check_answer, nested_p90
from allocator_stability.run import collect_saved, freeze, report_exit, summarize


def example():
    import oc_allocator_compile as compiler
    from test_oc_allocator_plan import NOW, SOL, problem, program, seat, window
    p = problem([program(choices=[seat(SOL, "chatgpt")])],
                [window("chatgpt:personal", reset=6)], horizon=6)
    p["programs"][0]["state"] = "running"
    p["programs"][0]["current"]["lines"] = 1
    p["programs"][0]["measured_spend"] = {"chatgpt:personal/weekly": 2.0}
    return {"look": NOW, "problem": p,
            "programs": {"programs": copy.deepcopy(p["programs"]),
                         "language": copy.deepcopy(compiler.LANGUAGE),
                         "seat_caps": p["seat_caps"], "rules": p["rules"]},
            "allocation": {"programs": [], "notes": [], "needs_you": []}}


@pytest.mark.parametrize("kind,sign", [("meter_plus", 1), ("meter_minus", -1)])
def test_meter_is_half_percentage_point_in_native_units(kind, sign):
    record = example()
    w = record["problem"]["windows"][0]
    w.update(limit=160000, used=10000)
    got, delta = perturb(record, kind, w["id"], "unused")
    assert got["problem"]["windows"][0]["used"] == 10000 + sign * 800
    assert record["problem"]["windows"][0]["used"] == 10000
    assert delta["effective"]
    assert got["problem"]["now"] == record["problem"]["now"]


@pytest.mark.parametrize("kind,delta", [("clock_plus", 900), ("clock_minus", -900)])
def test_clock_moves_only_now_and_keeps_absolute_reset(kind, delta):
    record = example()
    got, info = perturb(record, kind, "", "")
    assert got["problem"]["now"] == record["problem"]["now"] + delta
    assert got["problem"]["windows"] == record["problem"]["windows"]
    assert info["effective"]


def test_spend_nudge_is_one_program_not_a_meter_change():
    record = example()
    key = record["problem"]["programs"][0]["key"]
    got, delta = perturb(record, "spend_plus", "", key)
    assert got["problem"]["programs"][0]["measured_spend"]["chatgpt:personal/weekly"] == 2.02
    assert got["problem"]["windows"] == record["problem"]["windows"]
    assert delta["effective"]
    _, missing = perturb(record, "spend_plus", "", "missing")
    assert not missing["effective"]


def test_refresh_observations_does_not_apply_proposals_or_reset_carried_credit():
    record = example()
    p = record["problem"]["programs"][0]
    state = reconstruct_state(record["problem"], record)
    state["programs"][p["key"]]["credit_hours"] = {"native": 17}
    state["manager_notice_candidates"] = {"items": {"notice": {"count": 1}}}
    p["current"]["lines"] = 2
    refresh_observations(state, record["problem"], record)
    assert state["programs"][p["key"]]["lines"] == 2
    assert state["programs"][p["key"]]["credit_hours"] == {"native": 17}
    assert state["manager_notice_candidates"]["items"]["notice"]["count"] == 1
    assert state["mode"] == "dry_run"


def test_old_record_has_a_labelled_compiled_fallback_and_pinned_budget():
    record = example()
    record.pop("programs")
    import oc_allocator_compile as compiler
    got = compiled_programs(record, compiler.LANGUAGE)
    assert got["programs"][0]["key"] == record["problem"]["programs"][0]["key"]
    assert got["language"]["defaults"]["solve_seconds"] == compiler.LANGUAGE["defaults"]["solve_seconds"]


def test_notice_stub_never_calls_a_sender_and_keeps_attempt_failure_explicit():
    record = {}
    notice = {"kind": "manager_notice", "attempted": True}
    journal_stub(record, Path("/unused"), notice, execute=True)
    assert record["actions"][0]["attempted_live"] is False
    assert notice["receipt"]["delivery_state"] == "not sent"
    with pytest.raises(RuntimeError, match="external call"):
        journal_stub(record, Path("/unused"), {"kind": "steer"}, execute=True)


def test_semantic_notice_signatures_ignore_clock_text_but_count_seat_flips():
    a = {"allocation": {"programs": [{"key": "p", "lines": 1, "seats": {"x": "a"}}]},
         "manager_recommendations": {"n": {"signature": "same", "text": "at 01:00"}},
         "settled_recommendations": {"n": {"signature": "same"}}}
    b = copy.deepcopy(a)
    b["manager_recommendations"]["n"]["text"] = "at 01:15"
    assert not compare_decisions(a, b)["any_flip"]
    b["allocation"]["programs"][0]["seats"]["x"] = "b"
    assert compare_decisions(a, b)["counts"]["seats"] == 1


def test_barely_changed_excludes_new_allowances_and_changed_permissions():
    a = example()["problem"]
    b = copy.deepcopy(a)
    b["now"] += 900
    assert input_drift(a, b)["eligible"]
    b["windows"][0]["resets_at"] += 604800
    assert not input_drift(a, b)["eligible"]


def test_barely_changed_allows_small_price_drift_but_not_new_flight_or_cap():
    a = example()["problem"]
    b = copy.deepcopy(a)
    b["now"] += 900
    p = b["programs"][0]
    cell = next(iter(next(iter(p["prices"].values())).values()))
    cell["mean"] *= 1.005
    cell["basis"] = "A newer measurement"
    assert input_drift(a, b)["eligible"]
    b["windows"][0]["in_flight_p90"] = 2
    assert not input_drift(a, b)["eligible"]
    b["windows"][0]["in_flight_p90"] = a["windows"][0]["in_flight_p90"]
    p["cap"] = {"chatgpt": 3}
    assert not input_drift(a, b)["eligible"]


def test_mass_pause_excludes_dan_hold_and_counts_critical():
    p = example()["problem"]
    a = p["programs"][0]
    a["class"] = "critical"
    b = copy.deepcopy(a)
    b.update(key="held", hold=True)
    p["programs"].append(b)
    result = pause_counts(p, {"programs": [
        {"key": a["key"], "state": "paused", "lines": 0},
        {"key": "held", "state": "paused", "lines": 0},
    ]})
    assert result["critical_pause"] and not result["mass_pause"]
    assert len(result["excluded"]) == 1


def test_empty_forecast_is_not_a_limit_pass():
    result = check_answer(example()["problem"], {"solver": {"forecasts": {}}})
    assert result["status"] == "unchecked"
    assert result["coverage_gaps"]


def answer_fixture(problem, *, hours=1):
    p = problem["programs"][0]
    chosen = p["ladders"]["implementers"]["seats"][0]
    account = problem["windows"][0]["account"]
    start, end = problem["now"], problem["periods"][0]["end"]
    return {
        "programs": [{"key": p["key"], "state": "running", "lines": 1,
                      "seats": {"implementers": [{**chosen, "lines": 1}]},
                      "role_seats": {}, "logins": {"chatgpt": account.split(":")[1]}}],
        "solver": {"forecasts": {p["key"]: [{
            "start": start, "end": end, "primary_hours": hours, "accepted_work": hours,
            "seat_hours": {"implementers": {f"{chosen['seat']}|{account}": hours}},
        }]}},
    }


def test_independent_oracle_detects_a_physical_negative_control():
    p = example()["problem"]
    answer = answer_fixture(p)
    good = check_answer(p, answer)
    assert good["status"] == "checked"
    assert not good["violations"]
    seat = p["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    p["programs"][0]["prices"][seat + "|implementers"][p["windows"][0]["id"]].update(mean=120, p90=140)
    bad = check_answer(p, answer)
    assert {"paced mean", "hard p90"} <= {r["check"] for r in bad["violations"]}


def test_multi_account_fleet_checks_physical_aim_not_each_accounts_pace():
    p = example()["problem"]
    other = copy.deepcopy(p["windows"][0])
    other.update(id="chatgpt:work/weekly", account="chatgpt:work")
    p["windows"].append(other)
    w = p["windows"][0]
    w.update(used=94, resets_at=p["now"] + 168 * 3600)
    answer = answer_fixture(p)
    seat = p["programs"][0]["ladders"]["implementers"]["seats"][0]["seat"]
    p["programs"][0]["prices"][seat + "|implementers"][w["id"]].update(mean=.5, p90=.9)
    result = check_answer(p, answer)
    assert not any(r["check"] == "paced mean" and r["window"] == w["id"]
                   for r in result["checks"])
    assert not result["violations"]
    p["programs"][0]["prices"][seat + "|implementers"][w["id"]]["p90"] = 1.1
    assert any(r["check"] == "ChatGPT physical p90"
               for r in check_answer(p, answer)["violations"])


def test_nested_p90_keeps_within_and_between_program_correlations():
    assert nested_p90(3, {"a": [1], "b": [1]}) == pytest.approx(3 + 1.28 * (2.5 ** .5))
    assert nested_p90(3, {"a": [1, 1]}) == pytest.approx(3 + 1.28 * (3 ** .5))


def test_guard_blocks_external_writes_and_network_in_a_child(tmp_path):
    code = """
import sys, pathlib, types, socket
sys.path.insert(0, sys.argv[1])
from allocator_stability.chain import install_guard
install_guard(types.SimpleNamespace(), pathlib.Path(sys.argv[2]))
pathlib.Path(sys.argv[2], 'allowed.json').write_text('{}')
blocked = 0
try:
    pathlib.Path(sys.argv[2]).parent.joinpath('forbidden.json').write_text('{}')
except RuntimeError:
    blocked += 1
try:
    socket.socket().connect(('127.0.0.1', 9))
except RuntimeError:
    blocked += 1
assert blocked == 2
"""
    scripts = str(Path(__file__).resolve().parents[1])
    completed = subprocess.run([sys.executable, "-B", "-c", code, scripts, str(tmp_path)],
                               capture_output=True, text=True, timeout=15)
    assert completed.returncode == 0, completed.stderr


def test_real_tiny_chain_is_read_only_and_carries_notice_state(tmp_path, monkeypatch):
    """One small native fixture tests the runner seam, not the allocator suite."""
    from allocator_stability import chain
    import oc_allocator_compile as compiler
    import oc_allocator_loop as loop
    import oc_allocator_plan as plan
    import oc_allocator_cockpit as cockpit
    record = example()
    from allocator_stability.frozen import dump
    record_path = tmp_path / "record.json"
    dump(record_path, record)
    monkeypatch.setattr(chain, "_LOOP", loop)
    monkeypatch.setattr(chain, "_PLAN", plan)
    monkeypatch.setattr(chain, "_COMPILER", compiler)
    monkeypatch.setattr(chain, "_COCKPIT", cockpit)
    monkeypatch.setattr(chain, "_OUTPUT", tmp_path)
    monkeypatch.setattr(loop, "_launch", chain.forbidden)
    monkeypatch.setattr(loop, "record_action", journal_stub)
    monkeypatch.setattr(loop, "atomic_json", chain.forbidden)
    state = reconstruct_state(record["problem"], record)
    got = chain.execute({"tag": "tiny", "kind": "original", "record": str(record_path),
                         "state": state, "last": {}, "first": True, "demand": "off",
                         "meter": "chatgpt:personal/weekly", "program": "unused"})
    assert got["status"] == "completed", got.get("traceback")
    assert got["native"]
    timings = got["native"][0]["solver_timings"]
    assert timings["total_seconds"] >= 0
    assert any(name.startswith("ties · ") for stage in ("plan", "one_look")
               for name in timings.get(stage, {}).get("phases", {}))
    assert got["record"]["allocation"]["mode"] == "dry_run"
    assert "manager_notice_candidates" in got["state_out"]
    assert got["state_out"]["programs"] == state["programs"] or got["state_out"]["pools"]


@pytest.mark.parametrize("variants", ["meter_plus,spend_plus", ""])
def test_freeze_exports_only_tracked_source_folders_and_accounts_for_controls(tmp_path, variants):
    from types import SimpleNamespace
    repo, looks, output = tmp_path / "repo", tmp_path / "looks", tmp_path / "output"
    repo.mkdir()
    looks.mkdir()
    (repo / "scripts").mkdir()
    (repo / "config").mkdir()
    (repo / "scripts" / "fixture.py").write_text("pass\n")
    (repo / "config" / "fixture.json").write_text("{}\n")
    for arguments in (["init", "-q"], ["add", "."],
                      ["-c", "user.name=Runner test", "-c", "user.email=runner@example.test",
                       "commit", "-qm", "Add a tiny source fixture"]):
        subprocess.run(["git", "-C", str(repo), *arguments], check=True,
                       capture_output=True, timeout=15)
    record = example()
    for name in ("one", "two", "three"):
        (looks / f"{name}.json").write_text(json.dumps(record))
    args = SimpleNamespace(out=str(output), looks=str(looks), repo=str(repo), commit="HEAD",
                           only=None, meter=None, program=None, demand="off",
                           variants=variants, workers=8, demand_bundle=None,
                           captured_control=True)
    manifest, _ = freeze(args)
    assert manifest["requested_executions"] == 3 * (1 + (len(variants.split(",")) if variants else 0))
    assert manifest["requested_captured_controls"] == 3
    assert (output / "snapshot/scripts/fixture.py").is_file()
    assert not (output / "snapshot/packages").exists()
    assert (output / "inputs/one.json").read_bytes() == (looks / "one.json").read_bytes()


def test_captured_controls_do_not_inflate_chain_counts(tmp_path):
    manifest = {"looks": [], "variants": [], "requested_executions": 0,
                "requested_captured_controls": 1, "allocator_commit": "commit",
                "allocator_tree": "tree", "demand": "off",
                "provenance": {"missing": []}}
    report = summarize(manifest, [{
        "tag": "control", "variant": "captured_control", "status": "completed",
        "allocation": False, "native_status": "infeasible", "stage": "one look",
    }], tmp_path)
    assert report["totals"]["executions"] == 0
    assert report["captured_controls"]["one_look_infeasible"] == 1
    assert report["totals"]["missing_executions"] == 0


def test_a_new_programs_post_debit_credit_is_seeded_once(monkeypatch):
    from allocator_stability import chain
    import oc_allocator_compile as compiler
    import oc_allocator_loop as loop
    record = example()
    p = record["problem"]["programs"][0]
    wid = record["problem"]["windows"][0]["id"]
    p["credit_hours"] = {wid: 10}
    state = reconstruct_state(record["problem"], record)
    monkeypatch.setattr(chain, "_LOOP", loop)
    monkeypatch.setattr(chain, "_COMPILER", compiler)
    chain.prepare(record, state, True, "off", {})
    assert state["programs"][p["key"]]["cap_spend"][wid] == 2
    state["last_look_at"] = record["problem"]["now"]
    later = copy.deepcopy(record)
    later["problem"]["now"] += 900
    later["look"] += 900
    newcomer = copy.deepcopy(later["problem"]["programs"][0])
    newcomer.update(key="new program", program="new program", credit_hours={wid: 7})
    later["problem"]["programs"].append(newcomer)
    later["programs"]["programs"].append(copy.deepcopy(newcomer))
    new_keys = refresh_observations(state, later["problem"], later)
    assert new_keys == {"new program"}
    chain.prepare(later, state, False, "off", {}, new_keys=new_keys)
    assert state["programs"]["new program"]["credit_hours"][wid] == 7
    assert state["programs"][p["key"]]["credit_hours"][wid] != 10


def test_wait_only_changes_are_visible_and_arrivals_do_not_make_zero_denominators():
    a = {"allocation": {"programs": [{"key": "p", "state": "paused", "lines": 0,
                                      "wait": {"reason": "turn", "account": "one"}}]}}
    b = copy.deepcopy(a)
    b["allocation"]["programs"][0]["wait"] = {"reason": "hard_cap", "account": "two"}
    comparison = compare_decisions(a, b)
    assert comparison["any_flip"] and comparison["counts"]["wait"] == 1
    assert comparison["counts"]["lines"] == 0
    a["allocation"]["programs"][0]["state"] = "not_on_queue"
    arrived = compare_decisions(a, b)
    assert arrived["inventory_changes"] == ["p"]
    assert arrived["counts"]["lines"] == 0
    assert arrived["denominators"]["lines"] == 0


def test_a_declared_cap_is_a_pause_event_but_not_a_false_pause_candidate():
    p = example()["problem"]
    program = p["programs"][0]
    program["class"] = "critical"
    program["rule"]["pause"] = "cap"
    result = pause_counts(p, {"programs": [{
        "key": program["key"], "state": "paused", "lines": 0,
        "wait": {"reason": "cap"},
    }]})
    assert result["critical_pause"]
    assert len(result["paused"]) == 1
    assert not result["eligible_fundable_probes"]
    assert "declared program cap" in result["excluded"][0]["excluded_because"]


def report_fixture():
    problem = example()["problem"]
    key = problem["programs"][0]["key"]
    record = {"allocation": {"programs": [{"key": key, "state": "running", "lines": 1}]}}
    return {
        "tag": "one", "variant": "original", "status": "completed",
        "record": record, "problem": problem, "input_problem": problem,
        "boundaries": {}, "whole_look_fallback": False, "decider": "solver",
        "pauses": pause_counts(problem, record["allocation"]),
        "candidate_fundable_pauses": 0, "confirmed_fundable_pauses": 0,
        "unresolved_paused_programs": 0, "route_probes": [],
        "oracle": {"status": "unchecked", "violations": [], "coverage_gaps": ["Fixture"]},
        "final_oracle": {"status": "undecided"}, "native": [], "timings": {"total": 1},
    }


def test_best_found_and_unstaged_rejections_are_not_hidden_as_zero_statuses(tmp_path):
    manifest = {"looks": [{"tag": "one"}], "variants": [], "requested_executions": 1,
                "requested_captured_controls": 0, "allocator_commit": "commit",
                "allocator_tree": "tree", "demand": "off", "provenance": {"missing": []}}
    result = report_fixture()
    result["native"] = [
        {"allocation": True, "status": "best_found"},
        {"allocation": False, "status": "infeasible", "stage": None},
        {"allocation": False, "status": "native error"},
    ]
    period_end = result["problem"]["periods"][0]["end"]
    result["oracle"]["violations"] = [
        {"check": "paced mean", "at": period_end + 1},
        {"check": "hard p90", "at": period_end},
        {"check": "seat admission"},
    ]
    summary = summarize(manifest, [result], tmp_path)
    assert summary["totals"]["accepted_best_found_native_calls"] == 1
    assert summary["totals"]["infeasible_without_stage"] == 1
    assert summary["totals"]["native_errors"] == 1
    assert summary["totals"]["timeout_native_calls"] == 0
    assert summary["totals"]["native_calls_by_reported_status"]["best_found"] == 1
    assert summary["totals"]["future_forecast_limit_violations"] == 1
    assert summary["totals"]["period_zero_limit_violations"] == 1
    assert summary["totals"]["non_temporal_limit_violations"] == 1
    summary["captured_controls"].update(requested=1, missing=1)
    assert report_exit(summary) == 1


def test_collection_reclassifies_counts_without_calling_an_allocator(tmp_path, monkeypatch):
    from allocator_stability.frozen import dump
    from allocator_stability import chain
    manifest = {"looks": [{"tag": "one"}], "variants": [], "requested_executions": 1,
                "requested_captured_controls": 0, "allocator_commit": "commit",
                "allocator_tree": "tree", "demand": "off", "provenance": {"missing": []}}
    result = report_fixture()
    p = result["problem"]["programs"][0]
    p["class"], p["rule"]["pause"] = "critical", "cap"
    result["record"]["allocation"]["programs"][0].update(state="paused", lines=0, wait={"reason": "cap"})
    result["route_probes"] = [{"key": p["key"], "status": "candidate"}]
    dump(tmp_path / "manifest.json", manifest)
    dump(tmp_path / "run-receipt.json", {"completed": True})
    dump(tmp_path / "runs/one/original/result.json", result)
    monkeypatch.setattr(chain, "execute", lambda *a, **k: pytest.fail("Collection called the allocator"))
    report = collect_saved(tmp_path)
    assert report["totals"]["critical_pause_executions"] == 1
    assert report["totals"]["candidate_fundable_pauses"] == 0
    assert (tmp_path / "collection-receipt.json").is_file()


def test_whole_look_fallback_uses_typed_solver_and_native_fields_not_notes():
    from allocator_stability.chain import _whole_look_fallback
    assert _whole_look_fallback({"decider": "solver", "notes": ["solver: fallback"]}, [{"allocation": False}]) is False
    assert _whole_look_fallback({"decider": "greedy", "solver": {"status": "infeasible", "fallback": True}, "notes": []}) is True
    assert _whole_look_fallback({"decider": "last", "solver": {"status": "no_solver", "fallback": True}, "notes": ["reworded"]}) is True
    assert _whole_look_fallback({"decider": "greedy", "solver": {"status": "ok", "fallback": False}, "notes": ["solver: x"]}) is False
    assert _whole_look_fallback({"decider": "greedy", "notes": ["reworded"]}, [{"allocation": False}]) is True
    assert _whole_look_fallback({"decider": "greedy", "notes": ["reworded"]}, [{"allocation": True}]) is False
