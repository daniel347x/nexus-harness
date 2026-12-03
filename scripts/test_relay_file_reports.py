"""P3 report detail files and physically separate, unwired phase artifacts."""
import copy
import hashlib
import json

import pytest
import yaml

import oc_relay as R
import relay_file_records as F
from test_relay_file_records import fixture, payload


def report_fixture(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("RAW EVALUATION OUTPUT\n" * 1000)
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    leg["evaluations"] = [copy.deepcopy(leg["evaluation_pending"])]
    leg["checks"] = result["checks"]
    store.update(lambda state: state.update(legs=[leg]))
    return store, runtime


def test_report_detail_and_summary_recover_without_raw_bodies(tmp_path, monkeypatch):
    store, runtime = report_fixture(tmp_path, monkeypatch)
    outcome = {"reason": "series_done", "detail": "Fixture complete", "code": 0}
    runtime.lose_capture_ack = True
    runtime.lose_capture_match = "📊 Series report"
    with pytest.raises(RuntimeError):
        R.write_report(store, runtime, outcome)
    report = R.write_report(store, runtime, outcome)
    assert R.write_report(store, runtime, outcome) == report
    summary = R.yaml_form(runtime.notes[report], "series_report")[0]["series_report"]
    locator = summary["report"]
    raw, problem = F.read_locator(locator)
    assert problem is None and json.loads(raw)["exit"]["reason"] == "series_done"
    pointer = summary["legs"][0]["evaluations"][0]["evidence"]
    assert pointer["file"] and "section" not in pointer
    detail = json.loads(raw)
    check_ref = detail["legs"][0]["checks"][0]["data"]["ref"]
    assert check_ref["file"] == pointer["file"] and check_ref["json_path"] == ["facts", "claims"]
    assert all("RAW EVALUATION OUTPUT" not in note for note in runtime.notes.values())
    entries = [item for item in runtime.captures if item["name"].startswith("🧾 Report evidence")]
    assert len(entries) == 1 and len(entries[0]["note"].encode("utf-8")) < 10_000
    store.update(lambda state: state.update(deferred_audit={"report": report}, audit={"verdict": "GO"}))
    R.complete_report_links(store, runtime, "[ap:LATER]")
    assert "Superseded by [ap:LATER]" in runtime.notes[report]


def test_report_histories_are_counts_and_exact_fingerprints(tmp_path, monkeypatch):
    store, runtime = report_fixture(tmp_path, monkeypatch)
    history = [{"piece": "P1", "reason": f"Recorded hand-up {i}", "ruling": "[ap:RULING]"}
               for i in range(2000)]
    store.update(lambda state: state.update(ordered_hand_ups=history, acceptance_recordings=history))
    state = store.read()
    outcome = {"reason": "series_done", "detail": "Fixture complete", "code": 0}
    full = R.report_payload(state, outcome)
    # Measure before projecting: these two histories drive the bulk, not outputs.
    assert len(F.canonical_json(full["series_report"]["ordered_hand_ups"])) > 100_000
    report = R.write_report(store, runtime, outcome)
    summary = R.yaml_form(runtime.notes[report], "series_report")[0]["series_report"]
    assert len(runtime.notes[report].encode("utf-8")) < 20_000
    for key in ("ordered_hand_ups", "acceptance_recordings"):
        assert summary[key]["count"] == len(history)
        raw, problem = F.read_locator(summary[key]["evidence"])
        assert problem is None
        assert json.loads(raw) == full["series_report"][key]


def test_flag_inventories_stay_in_the_report_file(tmp_path, monkeypatch):
    store, runtime = report_fixture(tmp_path, monkeypatch)
    marker = "RAW INVENTORY MUST NOT ENTER WORKFLOWY"
    store.update(lambda state: state.update(flags=[
        {"leg": 1, "id": "C10", "status": "flag", "reason": "", "detail": "Integrity finding",
         "data": {"inventory": marker * 5000}},
    ]))
    report = R.write_report(store, runtime, {"reason": "check_failed", "detail": "Integrity finding", "code": 3})
    assert all(marker not in note for note in runtime.notes.values())
    summary = R.yaml_form(runtime.notes[report], "series_report")[0]["series_report"]
    flags = summary["totals"]["flags"]
    assert flags["count"] == 1 and flags["items"][0]["id"] == "C10"
    assert "data" not in flags["items"][0]
    raw, problem = F.read_locator(flags["items"][0]["evidence"])
    assert problem is None and marker in json.loads(raw)["data"]["inventory"]


@pytest.mark.parametrize("prior_format", [1, 2])
def test_format_3_lumped_report_keeps_predecessor_at_its_original_home(tmp_path, monkeypatch, prior_format):
    store, runtime = report_fixture(tmp_path, monkeypatch)
    state = store.read()
    prior = copy.deepcopy(state)
    prior.update(series="[ap:PRIOR]", record_format=prior_format, lumped_records=[], n=0)
    leg = prior["legs"][0]
    leg["socket"] = "[ap:PRIORLEG]"
    evaluation = leg["evaluations"][0]
    record = {"record_format": prior_format, "kind": "evaluation", "series": prior["series"],
              "key": "evaluation/PRIOR/1/1"}
    old_note = R.evaluation_evidence_note(evaluation["facts"], record)
    runtime.notes["[ap:PRIORLEG]"] = old_note
    if prior_format == 1:
        evaluation.pop("evidence")
    else:
        evaluation["evidence"] = {"handle": "[ap:PRIOREVIDENCE]", "key": record["key"]}
        runtime.notes["[ap:PRIOREVIDENCE]"] = old_note
    original_prior = copy.deepcopy(prior)
    old_notes = {key: value for key, value in runtime.notes.items() if key.startswith("[ap:PRIOR")}
    store.update(lambda current: current.update(lumped_records=[prior]))
    report = R.write_report(store, runtime, {"reason": "series_done", "detail": "Mixed-format fixture", "code": 0})
    summary = R.relay_identity(runtime.notes[report], "series_report")
    pointer = summary["legs"][0]["evaluations"][0]
    if prior_format == 1:
        assert pointer["socket"] == "[ap:PRIORLEG]" and "evidence" not in pointer
    else:
        assert pointer["evidence"] == {"handle": "[ap:PRIOREVIDENCE]", "section": "facts", "key": record["key"]}
    assert store.read()["lumped_records"][0] == original_prior
    assert all(runtime.notes[key] == value for key, value in old_notes.items())


def test_phase_artifacts_are_separate_and_repeatable(tmp_path, monkeypatch):
    store, runtime = report_fixture(tmp_path, monkeypatch)
    state = store.read()
    open_marker = "OPEN MATERIAL MUST NOT ENTER THE BLIND ARTIFACT"
    staged = {
        "run_id": "fixture-run", "base": state["base"], "head": state["head"],
        "paths": {"open_worktree": "/fixture/open", "blind_worktree": "/fixture/blind",
                  "source_diff": "/fixture/source.diff"},
        "trees": {"status": "available", "value": {}, "detail": ""},
        "sections": {
            "done_when_trace": {"status": "available", "items": [
                {"series": state["series"], "piece": "P1", "id": "P1.1", "value": {
                    "stdout": "complete blind stdout\n", "stderr": ""}, "result": "green"}]},
            "base_tests": {"status": "n/a", "items": []},
            "test_integrity": {"status": "available", "changes": [], "acceptance": [],
                               "acceptance_recordings": [], "detail": "",
                               "evaluations": [{"open_only": open_marker}]},
            "what_ran": {"status": "available", "items": [{"run": open_marker}]},
            "process": {"status": "available", "items": [{"detail": open_marker}]},
            "piece_checks": {"applications": [{"detail": open_marker}], "attempts": [], "unresolved": []},
        },
        "final_departures": [{"status": "available", "text": open_marker}],
    }
    artifacts = R.stage_prescreen_artifacts(store, state, staged)
    before = {phase: open(artifacts[phase]["artifact"]["file"], "rb").read() for phase in ("blind", "open")}
    assert open_marker.encode("utf-8") not in before["blind"]
    assert open_marker.encode("utf-8") in before["open"]
    for phase in ("blind", "open"):
        entry = artifacts[phase]["artifact"]
        assert entry["sha256"] == hashlib.sha256(before[phase]).hexdigest()
        assert entry["bytes"] == len(before[phase])
    assert R.stage_prescreen_artifacts(store, state, staged) == artifacts
    assert len(runtime.captures) == 1  # evaluation only; phase writers publish nothing
    changed = copy.deepcopy(staged)
    changed["sections"]["done_when_trace"]["items"][0]["value"]["stdout"] = "different"
    with pytest.raises(RuntimeError, match="conflict"):
        R.stage_prescreen_artifacts(store, state, changed)
    assert open(artifacts["blind"]["artifact"]["file"], "rb").read() == before["blind"]
