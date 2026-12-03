"""P3 staged pre-screen publication, recovery and blind-first file boundaries."""
import copy
import json
from pathlib import Path

import pytest

import oc_relay as R
import relay_file_records as F
from test_relay_records import RecordingRuntime, addendum, arm, git_repo, piece, plan
from test_relay_prescreen_records import records_state, stage_state


def staged_fixture(tmp_path, monkeypatch, *, trace_count=3, base_count=2, output="exact output ✓\n"):
    work = git_repo(tmp_path)
    head = R.git_facts(str(work), None).value["head"]
    state = records_state(work, head, head, plan())
    state["options"]["scratch"] = str(tmp_path / "scratch")
    state["record_format"] = 3
    state["closing"] = {"reason": "cap_reached", "detail": "OPEN ONLY CAP CAUSE"}
    trace = [{"series": state["series"], "piece": "P1", "id": f"P1.{i + 1}",
              "kind": "test", "run": "fixture command", "expect": {"exit": 0},
              "status": "available", "result": "green",
              "value": {"run": "fixture command", "exit": 0, "stdout": output, "stderr": ""}}
             for i in range(trace_count)]
    base = [{"series": state["series"], "piece": "P1", "test": f"test_{i}",
             "status": "available", "value": {"run": "base command", "exit": 0,
                                               "stdout": output, "stderr": ""}}
            for i in range(base_count)]
    trace[-1]["result"] = "red"
    trace[-1]["value"]["exit"] = 2
    staged = {
        "run_id": "fixture-run", "paths": {"open_worktree": "/fixture/open", "blind_worktree": "/fixture/blind",
                                           "source_diff": "/fixture/source.diff"},
        "base": head, "head": head, "git": {"status": "available", "value": {"base": head, "head": head}, "detail": ""},
        "trees": {"status": "available", "value": {}, "detail": ""},
        "trace": trace, "base_runs": base, "comparisons": [],
        "sections": {
            "done_when_trace": {"status": "available", "items": trace},
            "base_tests": {"status": "available", "items": base},
            "test_integrity": {"status": "available", "changes": [], "acceptance": [],
                               "acceptance_recordings": [], "detail": ""},
            "what_ran": {"status": "unknown", "items": [{"series": state["series"], "leg": 1,
                           "status": "unknown", "detail": "OPEN ONLY WHAT RAN", "tests": []}]},
            "process": {"status": "unknown", "items": [{"series": state["series"], "leg": 1,
                         "status": "unknown", "detail": "OPEN ONLY PROCESS"}]},
            "piece_checks": {"applications": [], "repairs": [], "attempts": [],
                              "unresolved": [{"series": state["series"], "piece": "P1", "check": "P1:1",
                                              "phase": "queued", "detail": "OPEN ONLY CHECK"}]},
        },
        "final_departures": [{"series": state["series"], "leg": 1, "status": "available",
                              "text": "S1: OPEN ONLY DEPARTURE", "detail": ""}],
    }
    store = stage_state(tmp_path, monkeypatch, state)
    path = R.prescreen_manifest_path(state, staged["run_id"])
    R.write_staged_prescreen(path, staged)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    counter = tmp_path / "command-counter"
    counter.write_text("0", encoding="utf-8")
    def command_would_run(*a, **k):
        counter.write_text(str(int(counter.read_text()) + 1), encoding="utf-8")
        pytest.fail("Staged publication ran a command")
    monkeypatch.setattr(R, "run_command", command_would_run)
    runtime.run_prescreen = command_would_run
    runtime.prescreen_worktrees = command_would_run
    return state, store, runtime, staged, counter


@pytest.mark.parametrize("fault", ["none", "after_file", "after_entry", "after_summary"])
def test_staged_recovery_and_phase_separation(tmp_path, monkeypatch, fault):
    state, store, runtime, staged, counter = staged_fixture(tmp_path, monkeypatch)
    before_state = store.path.read_bytes()
    before_manifest = R.prescreen_manifest_path(state, staged["run_id"]).read_bytes()
    if fault == "after_file":
        original = runtime.capture
        def interrupted(*a):
            runtime.capture = original
            raise RuntimeError("Lost after files")
        runtime.capture = interrupted
    elif fault in ("after_entry", "after_summary"):
        runtime.lose_capture_ack = True
        runtime.lose_capture_match = "🧾 Pre-screen evidence" if fault == "after_entry" else "🔓 Pre-screen"
    if fault != "none":
        with pytest.raises(RuntimeError):
            R.build_prescreen(state, runtime, run_id=staged["run_id"])
    result = R.build_prescreen(state, runtime, run_id=staged["run_id"])
    writes = len(runtime.captures), len(runtime.appends)
    assert R.build_prescreen(state, runtime, run_id=staged["run_id"]) == result
    assert (len(runtime.captures), len(runtime.appends)) == writes
    assert len(runtime.captures) == 4 and not runtime.appends
    assert store.path.read_bytes() != before_state  # the evidence Dock receipt only
    assert R.prescreen_manifest_path(state, staged["run_id"]).read_bytes() == before_manifest
    assert counter.read_text() == "0"
    blind = runtime.notes[result["handle"]]
    opened = runtime.notes[result["open_handle"]]
    blind_entry = runtime.notes[result["blind_evidence"]["handle"]]
    assert blind.startswith("```yaml\npaths:\n")
    assert "OPEN ONLY" not in blind + blind_entry
    assert "OPEN ONLY" in opened
    assert "exact output" not in "".join(runtime.notes.values())
    for phase in ("blind", "open"):
        entry_note = runtime.notes[result[f"{phase}_evidence"]["handle"]]
        entry = R.relay_identity(entry_note, "artifact")
        body = json.loads(Path(entry["file"]).read_bytes())
        assert ("OPEN ONLY" in json.dumps(body)) == (phase == "open")
        assert entry["file"].endswith(f".{phase}.json")
        index = R.relay_identity(entry_note, "index")
        if phase == "blind":
            assert index["done_when_trace"]["count"] == 3
            assert index["base_tests"]["count"] == 2
    trace = R.relay_identity(blind, "done_when_trace")
    assert trace["count"] == 3 and trace["counts"]["green"] == 2 and trace["counts"]["red"] == 1
    assert trace["items"][0]["id"] == "P1.3"
    locator = trace["items"][0]["evidence"]
    assert locator["file"].endswith(".blind.json") and "section" not in locator
    raw, problem = F.read_locator(locator)
    assert problem is None and json.loads(raw) == staged["trace"][-1]
    assert json.loads(raw)["value"]["stdout"] == "exact output ✓\n"
    runtime.notes["[ap:FINDER]"] = "Pinned " + " ".join(R.AUDIT_TOKENS)
    runtime.notes["[ap:ADJUDICATOR]"] = "Pinned " + " ".join(R.AUDIT_TOKENS)
    store.update(lambda current: current.update(
        audit_progress={}, audit_sockets={"finder": "[ap:FINDER]", "adjudicator": "[ap:ADJUDICATOR]"},
        prescreen_run=result, prescreen=result["handle"]))
    assert R.fill_audit_slots(store, runtime) is None
    for handle in ("[ap:FINDER]", "[ap:ADJUDICATOR]"):
        assert result["handle"] in runtime.notes[handle]
        assert result["open_handle"] not in runtime.notes[handle]
        assert not any(token in runtime.notes[handle] for token in R.AUDIT_TOKENS)


def test_five_hundred_trace_and_two_hundred_base_rows_are_report_sized(tmp_path, monkeypatch):
    state, store, runtime, staged, counter = staged_fixture(
        tmp_path, monkeypatch, trace_count=500, base_count=200, output="RAW CHANNEL MARKER\n" * 50)
    result = R.build_prescreen(state, runtime, run_id=staged["run_id"])
    assert all(len(row["note"].encode("utf-8")) < 50_000 for row in runtime.captures)
    assert all("RAW CHANNEL MARKER" not in row["note"] for row in runtime.captures)
    trace = R.relay_identity(runtime.notes[result["handle"]], "done_when_trace")
    base = R.relay_identity(runtime.notes[result["handle"]], "base_tests")
    assert trace["count"] == 500 and base["count"] == 200
    assert json.loads(F.read_locator(trace["evidence"])[0]) == staged["trace"]
    assert json.loads(F.read_locator(base["evidence"])[0]) == staged["base_runs"]


def test_default_flip_is_prospective_and_explicit_legacy_is_preserved(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    def args(*flags):
        return R.parser().parse_args(["start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]",
            "--agent", "fixture", "--round", "--worktree", str(work), "--scratch", str(tmp_path / "scratch"), *flags])
    assert R.validate_start(args(), runtime)["record_format"] == 3
    assert R.validate_start(args("--records", "compact"), runtime)["record_format"] == 3
    assert R.validate_start(args("--records", "legacy"), runtime)["record_format"] == 1
    assert R.record_format_of({"record_format": 2}) == 2 and R.record_format_of({}) == 1
    monkeypatch.setattr(R, "state_root", lambda: tmp_path / "state")
    monkeypatch.setattr(R, "spawn_owner", lambda store: (None, None))
    assert R.start(args(), runtime=runtime) == 0
    assert R.SeriesStore("[ap:SERIES]").read()["record_format"] == 3
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
    assert R.SeriesStore("[ap:SERIES]").read()["record_format"] == 3


def test_receipt_unknown_is_reported_once_per_leg_not_once_per_copied_test(tmp_path, monkeypatch):
    state, store, runtime, staged, counter = staged_fixture(tmp_path, monkeypatch)
    tests = [{"id": f"test-{i}", "session": "ses_fixture", "run": "exact test command",
              "exit_code": 0, "after_last_edit": True,
              "receipt_tree_hashes": {"status": "unknown", "detail": "Fixture receipt gap"}}
             for i in range(200)]
    row = staged["sections"]["what_ran"]["items"][0]
    row.update(tests=tests, receipts={"status": "unknown", "detail": "Fixture receipt gap"})
    R.write_staged_prescreen(R.prescreen_manifest_path(state, staged["run_id"]), staged)
    result = R.build_prescreen(state, runtime, run_id=staged["run_id"])
    report = R.relay_identity(runtime.notes[result["open_handle"]], "what_ran")
    assert report["status"] == "unknown" and report["counts"] == {"unknown": 1}
    assert len(report["items"]) == 1 and report["items"][0]["status"] == "unknown"
    assert report["legs"][0]["receipt_status_counts"] == {"unknown": 200}
    assert report["legs"][0]["exit_counts"] == {"0": 200}
    complete = json.loads(F.read_locator(report["evidence"])[0])
    assert complete[0]["tests"] == tests


@pytest.mark.parametrize("scenario", ["ordinary", "back", "low_confidence", "cap"])
def test_format_2_and_3_keep_semantic_outcomes_and_seat_starts(tmp_path, monkeypatch, scenario):
    observed = []
    original_parts = R.capture_in_parts
    for fmt in (2, 3):
        root = tmp_path / str(fmt)
        root.mkdir()
        command = "test -f scripts/repaired.py" if scenario == "back" else "true"
        pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test", "run": command,
                                        "expect": {"exit": 0}}]), piece("P2"), piece("P3")]
        work = git_repo(root)
        runtime = RecordingRuntime(pieces, worktree=work, tmp=root)
        if scenario == "low_confidence":
            runtime.landings = [addendum(confidence="low", doubts="Fixture doubt")]
        store = arm(root, monkeypatch, runtime, real_prescreen=True)
        store.update(lambda state: state.update(record_format=fmt))
        if scenario == "cap":
            store.update(lambda state: state["options"].update(legs=1))
        monkeypatch.setattr(R, "capture_in_parts", original_parts if fmt == 2 else
                            lambda *a, **k: pytest.fail("Format 3 called a multipart writer"))
        code = R.owner(store, runtime=runtime)
        state = store.read()
        observed.append({
            "code": code, "reason": state["outcome"]["reason"], "clean": state.get("clean"),
            "done": state["done"], "credit": [leg.get("credited") for leg in state["legs"]],
            "starts": [(row["agent"], row["role"]) for row in runtime.started],
            "backs": len(runtime.back_messages),
            "evaluations": [[{
                "action": evaluation["result"]["action"], "reason": evaluation["result"]["reason"],
                "complete": evaluation["result"]["complete"],
                "checks": [(row["id"], row["status"], row.get("reason"))
                           for row in evaluation["result"]["checks"]],
            } for evaluation in leg.get("evaluations", [])] for leg in state["legs"]],
        })
    assert observed[0] == observed[1]
