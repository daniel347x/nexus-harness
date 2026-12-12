"""U4 · the relay's records · G2: the blind/open pre-screen and bounded Departures.

Each test drives the real serializer and publisher and their emitted notes,
with only the external Workflowy/seat boundary replaced by a recording
transport: git facts, worktree construction and command execution stay
production. Fixtures use explicit temporary roots, never a HOME assignment.
"""
import copy
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import oc_relay as R
from test_relay_records import (RecordingRuntime, addendum, arm, fenced, git_repo, header, piece, plan)
from test_relay_sqlite_fixtures import RelayFixture, engine_root, open_store, stamp_migrated


def relay_repo(tmp_path):
    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                              capture_output=True, text=True).stdout.strip()
    git("init")
    git("config", "user.name", "Relay test")
    git("config", "user.email", "relay@example.invalid")

    def commit(path, text):
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        git("add", ".")
        git("commit", "-m", "Fixture checkpoint")
        return git("rev-parse", "HEAD")
    return tmp_path, git, commit


def records_state(root, base, head, value=None, series="[ap:SERIES]", **changes):
    state = {"series": series, "program": "[ap:PROG]", "n": 1, "base": base, "head": head,
             "options": {"worktree": str(root), "scratch": str(root / "evidence")},
             "plan": value or plan(), "legs": [], "flags": [],
             "acceptance_baselines": {"status": "available", "value": {}, "detail": ""},
             "record_format": 2,
             "standing_prompt": {"ap": "[ap:SPROMP]", "sha256": "a" * 64}, "first_header": header(),
             "cast": {"step_down": ["cheap-one"], "step_up": [], "piece_check": [], "implementer": None,
                      "finder": None, "adjudicator": None}}
    state.update(changes)
    return state


def stage_state(tmp_path, monkeypatch, state):
    """Seed a fixture state into its own explicit migrated engine store, arming nothing else."""
    engine = engine_root(tmp_path, monkeypatch)
    handle = open_store(engine)
    stamp_migrated(handle)
    handle.close()
    store = RelayFixture(state["series"], root=engine)
    store.seed(state)
    return store


def note_fences(note, key):
    return [fence for fence in R.yaml_fences(note)
            if fence.body.partition("\n")[0].rstrip() == key + ":"]


def fence_value(note, key):
    return yaml.safe_load(note_fences(note, key)[0].body)[key]


def blind_and_open(runtime, result):
    return runtime.notes[result["handle"]], runtime.notes[result["open_handle"]]


def without_test_runs(snapshot):
    """The typed graph without the append-only test-run journal a pre-screen legitimately records."""
    return {key: value for key, value in snapshot.items() if key != "test_runs"}


def evaluation_record(ledger, facts, addendum_value, evidence_handle, number=1):
    return {"number": number, "ledger": {"status": "available", "value": ledger, "detail": ""},
            "facts": facts, "addendum": addendum_value,
            "git": {"status": "unknown", "value": None, "detail": "Retained git facts are unavailable"},
            "evidence": {"handle": evidence_handle, "key": f"evaluation/SERIES/1/{number}"},
            "result": {"checks": [{"id": "C11", "status": "flag", "reason": "",
                                   "detail": "Effort over size — OPEN-ONLY-PROCESS"}],
                       "action": "stop", "reason": "check_failed: effort", "detail": ""}}


def ledger_fixture(root):
    return {"sessions": [{"id": "ses_main", "backend": "opencode"}, {"id": "ses_helper", "backend": "opencode"}],
            "calls": [], "tools": [
                {"id": "edit", "session_id": "ses_main", "backend": "opencode", "tool": "shell", "class": "other",
                 "input": {"command": "edit file"}, "started_at": 1, "ended_at": 2, "exit_code": 0,
                 "edited_paths": [str(root / "source.txt")]},
                {"id": "tests", "session_id": "ses_main", "backend": "opencode", "tool": "shell", "class": "tests",
                 "input": {"command": "bash scripts/run_tests.sh"}, "started_at": 3, "ended_at": 4, "exit_code": 0},
                {"id": "remove", "session_id": "ses_helper", "backend": "opencode", "tool": "shell", "class": "other",
                 "input": {"command": "rm -rf /outside"}, "started_at": 5, "ended_at": 6, "exit_code": 0}],
            "backend": "opencode", "worktree": str(root), "scratch": str(root / "evidence"),
            "refreshed_at": 100, "refresh": {}}


def facts_fixture():
    return {"leg": 1, "ledger": {"status": "available", "value": None, "detail": ""},
            "git": {"status": "n/a", "value": None, "detail": ""},
            "receipts": {"status": "n/a", "value": None, "detail": "The companion runner writes no tree receipt"},
            "sessions": [{"id": "ses_main", "backend": "opencode", "agent": "fixture", "start": 1,
                          "end": 6, "calls": 3, "tokens": 9, "context": 3}],
            "totals": {"calls": 3, "tokens": 9},
            "tests": [{"id": "tests", "session": "ses_main", "run": "bash scripts/run_tests.sh",
                       "started_at": 3, "ended_at": 4, "exit_code": 0}],
            "last_errors": [], "claims": [], "attempts": []}


def test_blind_and_open_notes_are_separate_at_real_git_boundary(tmp_path, monkeypatch):
    root, git, commit = relay_repo(tmp_path)
    base = commit("scripts/test_old.py", "def test_old():\n    assert True\n")
    commit("scripts/test_deleted.py", "def test_deleted():\n    assert True\n")
    commit("scripts/test_renamed.py", "def test_renamed():\n    assert True\n")
    base = commit("source.txt", "base\n")
    (root / "scripts/test_deleted.py").unlink()
    (root / "scripts/test_renamed.py").rename(root / "renamed_source.py")
    commit("scripts/test_old.py", "def test_old():\n    assert False\n")
    commit("scripts/test_new.py", "def test_new():\n    assert True\n")
    head = commit("source.txt", "head\n")
    value = plan()
    value["pieces"][0]["done_when"] = [{"id": "P1.1", "kind": "check", "run": "cat source.txt",
                                        "expect": {"stdout_equals": "head\n"}}]
    value["pieces"][0]["tests"] = []
    state = records_state(root, base, head, value)
    state["closing"] = {"reason": "cap_reached", "code": 3,
                        "detail": "C14a · check_due · P1 · doubt: OPEN-ONLY-CAP\nC17 · cap_reached · OPEN-ONLY-CAP"}
    final = addendum(departures=["S1: OPEN-ONLY-DEPARTURE the reason"], done_when_unsure=["P1.1"])
    leg = {"leg": 1, "socket": "[ap:FIRSTL]", "session": "ses_main", "header": header(), "addendum": final,
           "evaluations": [evaluation_record(ledger_fixture(root), facts_fixture(), final, "[ap:EV1]")]}
    state["legs"] = [leg]
    stage_state(tmp_path, monkeypatch, state)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    runtime.notes["[ap:FIRSTL]"] = (R.leg_note(header(), []) + "\n## Result\n"
                                    + fenced({"addendum": final})
                                    + "\n## Departures\n\nS1: OPEN-ONLY-DEPARTURE the reason\n"
                                      "    the indented continuation\n")
    result = R.build_prescreen(state, runtime)
    blind, open_note = blind_and_open(runtime, result)
    blind_evidence = runtime.notes[result["blind_evidence"]["handle"]]
    open_evidence = runtime.notes[result["open_evidence"]["handle"]]

    # The blind page holds the paths first, the identity, the trace, the base
    # tests, test integrity and worktree availability — and no open material.
    assert blind.startswith("```yaml\npaths:\n")
    assert "OPEN-ONLY" not in blind and "OPEN-ONLY" not in blind_evidence
    for note in (blind, blind_evidence):
        for section in ("## What ran", "## Departures", "## Process", "## Landing gate at the cap",
                        "## Pointers"):
            assert section not in note
    identity = fence_value(blind, "pre_screen")
    assert identity["record_format"] == 2 and identity["base"] == base and identity["head"] == head
    assert identity["blind_evidence"]["handle"] == result["blind_evidence"]["handle"]
    assert identity["open_companion"]["handle"] == result["open_handle"]
    assert identity["open_companion"]["phase"] == "Phase 2, after the blind-test commit"
    # The open companion holds exactly the open sections and their markers.
    assert "## Landing gate at the cap" in open_note and "OPEN-ONLY-CAP" in open_note
    assert "Treat every piece held by C14a here as high risk for the audit." in open_note
    for section in ("## What ran", "## Departures", "## Process", "## Pointers"):
        assert section in open_note
    assert "OPEN-ONLY-DEPARTURE" in open_note
    assert "OPEN-ONLY-PROCESS" in open_note and "OPEN-ONLY-DEPARTURE" in open_evidence
    # Blind and open summaries are siblings under the series; neither owns bulk children.
    children = [row["uuid"] for row in runtime.child_rows["[ap:SERIES]"]]
    assert children == ["[ap:FIRSTL]", result["evidence_home"], result["open_handle"], result["handle"]]
    assert not runtime.child_rows.get(result["handle"]) and not runtime.child_rows.get(result["open_handle"])
    # Worktree construction, restoration and source-diff exclusions match current behavior.
    paths = {key: Path(path) for key, path in result["paths"].items()}
    assert (paths["blind_worktree"] / "scripts/test_old.py").read_bytes() == git(
        "show", f"{base}:scripts/test_old.py").encode() + b"\n"
    assert not (paths["blind_worktree"] / "scripts/test_new.py").exists()
    assert (paths["blind_worktree"] / "source.txt").read_text() == "head\n"
    diff = paths["source_diff"].read_text()
    assert "source.txt" in diff and "scripts/test_" not in diff
    status = subprocess.run(["git", "-C", str(paths["blind_worktree"]), "status", "--porcelain"],
                            capture_output=True, text=True, check=True)
    assert status.stdout == ""
    branch = subprocess.run(["git", "-C", str(paths["blind_worktree"]), "symbolic-ref", "-q", "HEAD"],
                            capture_output=True, text=True)
    assert branch.returncode == 1


def test_complete_trace_rows_and_raw_item_locators(tmp_path, monkeypatch):
    root, git, commit = relay_repo(tmp_path)
    commit("scripts/test_old.py", "def test_old():\n    assert True\n")
    base = commit("runner.sh", 'printf "%s" "$1"; test "$1" != "scripts/test_old.py::test_old"\n')
    base = commit("source.txt", "base\n")
    head = commit("source.txt", "head\n")
    value = plan()
    value["series"]["tests"]["run"] = "bash runner.sh"
    value["pieces"] = [value["pieces"][0]]
    value["pieces"][0]["done_when"] = [
        {"id": "P1.1", "kind": "test", "run": "printf 'GREEN-RAW'", "expect": {"exit": 0}},
        {"id": "P1.2", "kind": "check", "run": "for i in $(seq 1 20); do echo \"RED-LINE-$i\"; done; exit 1",
         "expect": {"exit": 0}},
        {"id": "P1.3", "kind": "review", "text": "Review the source seam"},
        {"id": "P1.4", "kind": "test", "run": "printf 'UNKNOWN-RAW'", "expect": {"exit": 0}}]
    value["pieces"][0]["tests"] = ["scripts/test_old.py::test_old", "scripts/test_absent.py"]
    other = plan()
    other["series"]["tests"]["run"] = "bash runner.sh"
    other["pieces"] = other["pieces"][:1]
    other["pieces"][0]["done_when"] = [{"id": "Q1.1", "kind": "test", "run": "printf 'OTHER-GREEN'",
                                        "expect": {"exit": 0}}]
    other["pieces"][0]["tests"] = []
    state = records_state(root, base, head, value)
    second = records_state(root, base, head, other, series="[ap:SECOND]")
    stage_state(tmp_path, monkeypatch, state)
    real_run = R.run_command

    def recording_run(command, worktree):
        if command == "printf 'UNKNOWN-RAW'":
            return R.Evidence("unknown", detail="The command could not be read: fixture")
        return real_run(command, worktree)
    monkeypatch.setattr(R, "run_command", recording_run)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    result = R.build_prescreen(state, runtime, records=[second, state])
    blind, _ = blind_and_open(runtime, result)

    rows = fence_value(blind, "done_when_trace")["items"]
    assert [(row["series"], row["id"], row["result"]) for row in rows] == [
        ("[ap:SECOND]", "Q1.1", "green"), ("[ap:SERIES]", "P1.1", "green"),
        ("[ap:SERIES]", "P1.2", "red"), ("[ap:SERIES]", "P1.3", "review"), ("[ap:SERIES]", "P1.4", "unknown")]
    green, red, review, unknown = rows[1], rows[2], rows[3], rows[4]
    assert green["run"] == "printf 'GREEN-RAW'" and green["expect"] == {"exit": 0}
    assert green["stdout_tail"] == "GREEN-RAW" and green["stdout_lines"] == 1
    assert green["excerpted"] is True
    assert red["exit"] == 1 and red["stdout_lines"] == 20
    assert red["stdout_tail"] == "".join(
        ("".join(f"RED-LINE-{n}\n" for n in range(1, 21))).splitlines(keepends=True)[-R.EXCERPT_LINES:])
    assert review["kind"] == "review" and review["result"] == "review" and "exit" not in review
    assert unknown["exit"] == "unknown" and unknown["excerpted"] is False
    base_rows = fence_value(blind, "base_tests")["items"]
    assert [(row["test"], row["status"]) for row in base_rows] == [
        ("scripts/test_old.py::test_old", "available"), ("scripts/test_absent.py", "n/a")]
    assert base_rows[0]["exit"] == 1 and base_rows[0]["stdout_tail"] == "scripts/test_old.py::test_old"
    assert base_rows[1]["detail"] == "The selection did not exist at the base"

    # Each locator reads the complete matching raw item in the blind evidence.
    evidence = runtime.notes[result["blind_evidence"]["handle"]]
    raw = fence_value(evidence, "done_when_trace")["items"]
    for row in rows:
        match = next(item for item in raw
                     if item["series"] == row["series"] and item["id"] == row["id"])
        assert row["evidence"] == {"handle": result["blind_evidence"]["handle"],
                                   "section": "done_when_trace",
                                   "key": {"series": row["series"], "piece": row["piece"], "item": row["id"]}}
        if row["result"] == "red":
            assert match["value"]["stdout"] == "".join(f"RED-LINE-{n}\n" for n in range(1, 21))
    raw_base = fence_value(evidence, "base_tests")["items"]
    assert raw_base[0]["value"]["stdout"] == "scripts/test_old.py::test_old"
    assert base_rows[0]["evidence"]["section"] == "base_tests"


def test_integrity_summary_and_corrections_do_not_copy_inventories(tmp_path, monkeypatch):
    root, git, commit = relay_repo(tmp_path)
    base = commit("scripts/test_old.py",
                  "def test_a():\n    assert True\ndef test_b():\n    assert True\ndef test_c():\n    assert True\n")
    base = commit("source.txt", "base\n")
    commit("scripts/test_old.py", "def test_a():\n    assert True\ndef test_new():\n    assert True\n")
    commit("scripts/test_broken.py", "def test_broken(:\n")
    head = commit("source.txt", "head\n")
    value = plan()
    value["series"]["acceptance_files"] = ["scripts/test_old.py"]
    for item in value["pieces"]:
        item["tests"] = []
    state = records_state(root, base, head, value)
    state["acceptance_baselines"] = R.acceptance_baselines(
        value, R.git_facts(root, base, acceptance_files=["scripts/test_old.py"], head=base))
    path = "scripts/test_old.py"
    old = R.git_facts(root, base, acceptance_files=[path]).value["acceptance"][path]
    new = R.git_facts(root, base, acceptance_files=[path], head=head).value["acceptance"][path]
    state["acceptance_recordings"] = [{"kind": "rerecorded", "head": head, "ruling": "[ap:DECISION]",
                                       "after_landing": [1, 1],
                                       "paths": [{"path": path, "old_sha256": old, "new_sha256": new}]}]
    state["legs"] = [{"leg": 1, "socket": "[ap:FIRSTL]", "header": header(), "evaluations": [
        evaluation_record(ledger_fixture(root), facts_fixture(), addendum(), "[ap:EV1]")]}]
    stage_state(tmp_path, monkeypatch, state)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    result = R.build_prescreen(state, runtime)
    blind, _ = blind_and_open(runtime, result)
    integrity = fence_value(blind, "test_integrity")
    by_path = {row["path"]: row for row in integrity["changes"]}
    old_row = by_path["scripts/test_old.py"]
    assert old_row["removed"] == ["test_b", "test_c"] and old_row["added"] == ["test_new"]
    assert old_row["before"]["functions"] == 3 and old_row["after"]["functions"] == 2
    assert "test_a" not in blind  # the unchanged inventory name is never pasted onto the page
    assert by_path["scripts/test_broken.py"]["status"] == "unknown"
    assert by_path["scripts/test_broken.py"]["detail"].startswith("Test integrity read failed")
    assert integrity["acceptance_recordings"][0]["ruling"] == "[ap:DECISION]"
    assert integrity["acceptance"][0]["equal"] is False
    # The raw inventories recover exactly, in the blind evidence.
    evidence = runtime.notes[result["blind_evidence"]["handle"]]
    raw = fence_value(evidence, "test_integrity")["changes"]
    raw_old = next(entry for entry in raw if entry["path"] == "scripts/test_old.py")
    assert raw_old["before"]["functions"] == ["test_a", "test_b", "test_c"]
    assert raw_old["after"]["functions"] == ["test_a", "test_new"]
    # Per-evaluation git bodies are referenced once, in the open evidence, not pasted again.
    open_evidence = runtime.notes[result["open_evidence"]["handle"]]
    refs = fence_value(open_evidence, "test_integrity")["evaluations"]
    assert refs[0]["evidence"] == {"handle": "[ap:EV1]", "section": "facts",
                                   "key": "evaluation/SERIES/1/1"}
    assert "git" not in refs[0] and "integrity" not in json.dumps(refs[0])


def test_final_departures_are_bounded_and_once_per_leg(tmp_path, monkeypatch):
    root, git, commit = relay_repo(tmp_path)
    base = commit("source.txt", "base\n")
    head = commit("source.txt", "head\n")
    state = records_state(root, base, head)
    state["plan"]["pieces"][0]["tests"] = []
    state["plan"]["pieces"][0]["done_when"] = [{"id": "P1.1", "kind": "review", "text": "Review"}]
    older = addendum(departures=["S1: OLDER-DECLARED-ONLY the older reason"])
    final = addendum(departures=["S2: FINAL-ENTRY the final reason", "P9.1 declared but absent"])
    leg = {"leg": 1, "socket": "[ap:FIRSTL]", "session": "ses_main", "header": header(), "addendum": final,
           "evaluations": [
               evaluation_record(ledger_fixture(root), facts_fixture(), older, "[ap:EVOLD]", number=1),
               evaluation_record(ledger_fixture(root), facts_fixture(), final, "[ap:EVNEW]", number=2)]}
    state["legs"] = [leg]
    stage_state(tmp_path, monkeypatch, state)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    runtime.notes["[ap:FIRSTL]"] = (
        R.leg_note(header(), [])
        + "\n## Result\n" + fenced({"addendum": older})
        + "\n## Departures\n\nS1: OLDER-DECLARED-ONLY the older reason\n"
        + "\n## Relay · BACK C8\n\nfix this, rewrite your addendum in place, land again\n"
        + "\n## Result\n" + fenced({"addendum": final})
        + "\n## Departures\n\n"
          "S2: FINAL-ENTRY the final reason\n"
          "    the indented continuation\n"
          "```\n## Fenced fake heading\n```\n"
          "S3: SECOND-FINAL-ENTRY kept though undeclared\n"
          "Trailing unrelated prose that must not be ingested.\n"
          + fenced({"facts": {"record_format": 2, "leg": 1, "evaluation": 2}})
        + "\n## Relay · BACK C8\n\na later BACK section the bound must stop before\n")
    result = R.build_prescreen(state, runtime)
    open_note = runtime.notes[result["open_handle"]]
    open_evidence = runtime.notes[result["open_evidence"]["handle"]]

    rows = fence_value(open_note, "departures")["items"]
    assert len(rows) == 1  # one final published row per leg, never one per evaluation
    row = rows[0]
    assert row["evaluation"] == 2
    # The final committed hand-up is the authority. The note's prose is never re-extracted, so an
    # undeclared line, a continuation or trailing report prose can not enter the published row.
    assert row["departures"] == ["S2: FINAL-ENTRY the final reason", "P9.1 declared but absent"]
    assert row["missing_lines"] == []
    assert row["extraction"] == "Final committed hand-up references; no live prose extraction"
    assert row["done_when_unsure"] == []
    assert row["lines"]["text"] == "S2: FINAL-ENTRY the final reason\nP9.1 declared but absent"
    for run_on in ("OLDER-DECLARED-ONLY", "fix this, rewrite your addendum",
                   "    the indented continuation", "S3: SECOND-FINAL-ENTRY", "Trailing unrelated prose",
                   "## Fenced fake heading"):
        assert run_on not in row["departures"] and run_on not in row["lines"]["text"]
        assert run_on not in open_note and run_on not in open_evidence
    # The internal projection still carries every addendum, and clean is unchanged.
    internal = result["sections"]["departures"]["items"][0]
    assert [entry["departures"] for entry in internal["addenda"]] == [
        ["S1: OLDER-DECLARED-ONLY the older reason"], ["S2: FINAL-ENTRY the final reason", "P9.1 declared but absent"]]
    legacy = copy.deepcopy(state)
    legacy.pop("record_format")
    legacy_runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    legacy_runtime.notes["[ap:FIRSTL]"] = runtime.notes["[ap:FIRSTL]"]
    legacy_result = R.build_prescreen(legacy, legacy_runtime)
    assert R.series_clean(state, result) == R.series_clean(legacy, legacy_result)
    # Older declarations remain at their canonical evidence references.
    refs = fence_value(open_evidence, "test_integrity")["evaluations"]
    assert [ref["evaluation"] for ref in refs] == [1, 2]
    assert refs[0]["evidence"]["handle"] == "[ap:EVOLD]"
    # A final addendum declaring none, with no Departures lines at all, shows that absence.
    state["legs"] = [{**leg, "evaluations": [], "addendum": addendum()}]
    stage_state(tmp_path, monkeypatch, state)
    runtime2 = RecordingRuntime(worktree=root, tmp=tmp_path)
    runtime2.notes["[ap:FIRSTL]"] = R.leg_note(header(), []) + "\n## Result\n" + fenced({"addendum": addendum()})
    result2 = R.build_prescreen(state, runtime2)
    absent = fence_value(runtime2.notes[result2["open_handle"]], "departures")["items"][0]
    assert absent["status"] == "n/a"
    assert absent["detail"] == "The final committed hand-up declares no departures"


def test_final_departures_come_only_from_the_final_own_result(tmp_path, monkeypatch):
    """WO-3 selection and missing lines: the row is built from the leg note's
    final own `## Result` only, and a declared entry with no id-bearing line is
    exposed as missing even when there is no Departures section at all."""
    root, git, commit = relay_repo(tmp_path)
    base = commit("source.txt", "base\n")
    head = commit("source.txt", "head\n")
    state = records_state(root, base, head)
    state["plan"]["pieces"][0]["tests"] = []
    state["plan"]["pieces"][0]["done_when"] = [{"id": "P1.1", "kind": "review", "text": "Review"}]
    # Leg 1: an older Result with a Departures entry, a BACK, then a newer
    # Result without one (the probe's first situation).
    older = addendum(departures=["S1: An older departure"])
    final = addendum()
    leg_one = {"leg": 1, "socket": "[ap:LEGONE]", "session": "ses_one", "header": header(), "addendum": final,
               "evaluations": [evaluation_record(ledger_fixture(root), facts_fixture(), older, "[ap:EVOLD]", number=1),
                               evaluation_record(ledger_fixture(root), facts_fixture(), final, "[ap:EVNEW]", number=2)]}
    # Leg 2: a final addendum that declares an entry while the note has no
    # Departures section at all (the probe's second situation).
    declaration = "S2: The declared line has no prose entry"
    declared = addendum(departures=[declaration])
    leg_two = {"leg": 2, "socket": "[ap:LEGTWO]", "session": "ses_two", "header": header(leg=2, pieces=["P2"]),
               "addendum": declared, "evaluations": [
                   evaluation_record(ledger_fixture(root), facts_fixture(), declared, "[ap:EVDEC]", number=1)]}
    state["legs"] = [leg_one, leg_two]
    stage_state(tmp_path, monkeypatch, state)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    runtime.notes["[ap:LEGONE]"] = (
        R.leg_note(header(), [])
        + "\n## Result\n" + fenced({"addendum": older})
        + "\n### Departures\nS1: An older departure\n"
        + "\n## Relay · BACK C8\n\nRepair the landing.\n"
        + "\n## Result\n" + fenced({"addendum": final}))
    runtime.notes["[ap:LEGTWO]"] = (R.leg_note(header(leg=2, pieces=["P2"]), [])
                                    + "\n## Result\n" + fenced({"addendum": declared}))
    result = R.build_prescreen(state, runtime)
    open_note = runtime.notes[result["open_handle"]]
    open_evidence = runtime.notes[result["open_evidence"]["handle"]]

    rows = fence_value(open_note, "departures")["items"]
    assert [row["leg"] for row in rows] == [1, 2]  # one final row per leg
    reused, declared_only = rows
    # The final committed hand-up of leg 1 declares none: an older Result's prose is not used, and the
    # older entry appears nowhere on the open pages.
    assert reused["evaluation"] == 2
    assert reused["departures"] == [] and reused["missing_lines"] == []
    assert reused["status"] == "n/a"
    assert reused["detail"] == "The final committed hand-up declares no departures"
    assert reused["lines"] == {"status": "n/a", "detail": "Committed hand-up references", "text": None}
    for note in (open_note, open_evidence):
        assert "S1: An older departure" not in note
    # A declared entry is the committed reference even when the note has no prose line for it: no live
    # prose is required, so nothing is reported missing.
    assert declared_only["departures"] == [declaration]
    assert declared_only["missing_lines"] == []
    assert declared_only["status"] == "available"
    assert declared_only["lines"] == {"status": "available", "detail": "Committed hand-up references",
                                      "text": declaration}
    assert "no live prose extraction" in declared_only["extraction"]
    evidence_rows = fence_value(open_evidence, "departures")["items"]
    assert evidence_rows[1]["departures"] == [declaration]
    # The internal projection still carries every addendum, and clean is unchanged.
    internal = result["sections"]["departures"]["items"]
    assert [entry["departures"] for entry in internal[0]["addenda"]] == [["S1: An older departure"], []]
    assert internal[1]["addenda"][0]["departures"] == [declaration]
    legacy = copy.deepcopy(state)
    legacy.pop("record_format")
    legacy_runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    legacy_runtime.notes["[ap:LEGONE]"] = runtime.notes["[ap:LEGONE]"]
    legacy_runtime.notes["[ap:LEGTWO]"] = runtime.notes["[ap:LEGTWO]"]
    legacy_result = R.build_prescreen(legacy, legacy_runtime)
    assert R.series_clean(state, result) == R.series_clean(legacy, legacy_result)


def test_integrity_method_is_honest_and_count_semantics_unchanged(tmp_path, monkeypatch):
    root, git, commit = relay_repo(tmp_path)
    unittest_style = (b"import unittest\n\nclass T(unittest.TestCase):\n"
                      b"    def test_unit(self):\n        self.assertEqual(1, 1)\n        self.assertTrue(2)\n")
    plain = b"def test_plain():\n    assert True\n"
    malformed = b"def test_bad(:\n"
    guide = b"# guide\nassert_like prose\n"
    base = commit("scripts/test_kept.py", "def test_kept():\n    assert True\ndef test_extra():\n    assert True\n")
    base = commit("source.txt", "base\n")
    commit("scripts/test_unit.py", unittest_style.decode())
    commit("scripts/test_plain.py", plain.decode())
    commit("scripts/test_bad.py", malformed.decode())
    commit("scripts/test_kept.py", "def test_kept():\n    assert True\n")
    head = commit("docs/test_guide.md", guide.decode())
    # Baseline measured values: ast.Assert only, the existing method untouched.
    unit = R.test_measures("scripts/test_unit.py", unittest_style)
    assert unit["assertions"] == 0 and unit["method"] == "Python AST" and "T.test_unit" in unit["functions"]
    assert R.test_measures("scripts/test_plain.py", plain)["assertions"] == 1
    assert R.test_measures("docs/test_guide.md", guide)["method"].startswith("Lexical")
    value = plan()
    value["series"]["tests"]["paths"] = ["scripts/test_*.py", "docs/test_*.md"]
    value["pieces"][0]["tests"] = []
    state = records_state(root, base, head, value)
    stage_state(tmp_path, monkeypatch, state)
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    result = R.build_prescreen(state, runtime)
    blind, _ = blind_and_open(runtime, result)
    changes = {row["path"]: row for row in fence_value(blind, "test_integrity")["changes"]}
    unit_row = changes["scripts/test_unit.py"]
    assert unit_row["before"]["method"] == "absent"
    assert unit_row["after"]["method"] == "Python AST" and unit_row["after"]["assertions"] == 0
    assert unit_row["after"]["functions"] == 1  # the measured count, not a claimed absence
    assert "ast.Assert" in unit_row["assertion_scope"] and "RS-27" in unit_row["assertion_scope"]
    assert "no assertions" not in json.dumps(unit_row)
    assert changes["docs/test_guide.md"]["after"]["method"].startswith("Lexical")
    assert changes["scripts/test_bad.py"]["status"] == "unknown"  # a parse failure stays unknown
    # C10's results and labels are exactly the raw entries, unchanged.
    entries = fence_value(runtime.notes[result["blind_evidence"]["handle"]], "test_integrity")["changes"]

    def landing_for(plan_value, integrity):
        return R.Landing(plan_value, header(), set(), R.known(""), R.known(""), R.known(""),
                         R.known({"integrity": integrity}), R.known(R.Check("W", "pass")),
                         R.known({"stalled": False}), {}, {}, 1, 16)

    ok_entries = [entry for entry in entries if entry["status"] == "available"]
    ctx = landing_for(value, ok_entries)
    ctx.addendum = addendum(pieces_done=["P1"])
    check = R.row_c10(ctx)
    assert check.data == ok_entries and check.status == "flag"
    # C14a still holds a risk-high piece whose tests flag under C10.
    flagged = copy.deepcopy(value)
    flagged["pieces"][0]["risk"] = "high"
    flagged["pieces"][0]["tests"] = ["scripts/test_kept.py::test_kept"]
    flagged["pieces"].append(piece("P2", after=["P1"]))
    ctx = landing_for(flagged, ok_entries)
    ctx.addendum = addendum(pieces_done=["P1"])
    ctx.reached = [check.record()]
    held = R.row_c14a(ctx)
    assert held.status == "stop" and held.reason == "check_due"
    assert held.data[0]["piece"] == "P1" and "C10: scripts/test_kept.py" in held.data[0]["detail"]
    # A parse failure stays unknown, never zero, and C10 says so.
    ctx = landing_for(value, [entry for entry in entries if entry["status"] == "unknown"])
    ctx.addendum = addendum(pieces_done=["P1"])
    broken = R.row_c10(ctx)
    assert broken.status == "unknown" and "Test integrity read failed" in broken.detail


def test_standalone_explicit_head_does_not_mutate_state_or_start(tmp_path, monkeypatch, capsys):
    root, git, commit = relay_repo(tmp_path)
    base = commit("source.py", "value = 1\n")
    newer = commit("source.py", "value = 2\n")
    state = records_state(root, base, base)
    state.update(outcome={"code": 3, "reason": "blocked", "detail": "Close short"},
                 ownerPid=123, ownerStart="fixture")
    store = stage_state(tmp_path, monkeypatch, state)
    before = without_test_runs(store.snapshot())
    runtime = RecordingRuntime(worktree=root, tmp=tmp_path)
    args = R.parser().parse_args(["prescreen", "--series", "[ap:SERIES]", "--base", base, "--head", newer])
    assert R.prescreen(args, runtime=runtime) == 0
    after = store.snapshot()
    assert without_test_runs(after) == before
    # The only journal rows a standalone pre-screen writes are its structured pre-screen test runs.
    assert after["test_runs"] and {row["scope_kind"] for row in after["test_runs"]} == {"prescreen"}
    assert not runtime.started
    out = capsys.readouterr().out
    blind_line = next(line for line in out.splitlines() if line.startswith("Pre-screen (blind):"))
    open_line = next(line for line in out.splitlines() if line.startswith("Pre-screen (open):"))
    blind_handle = blind_line.rsplit(" ", 1)[1]
    open_handle = open_line.rsplit(" ", 1)[1]
    assert "open_worktree" in out and "blind_worktree" in out
    # The published resolved head is the supplied commit, and both summaries exist as siblings.
    identity = fence_value(runtime.notes[blind_handle], "pre_screen")
    assert identity["head"] == newer and identity["base"] == base
    assert runtime.notes[open_handle]
    children = [row["uuid"] for row in runtime.child_rows["[ap:SERIES]"]]
    assert children == ["[ap:FIRSTL]", result_home(runtime), open_handle, blind_handle]


def result_home(runtime):
    for handle, name in runtime.names.items():
        if name == "🧾 Evidence · S1":
            return handle
    raise AssertionError("no evidence home")


def test_close_publication_recovers_staged_run_without_reexecution(tmp_path, monkeypatch):
    counter = tmp_path / "counter"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test",
                                      "run": f"printf x >> {counter}", "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    for item in pieces:
        item["tests"] = []
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(pieces, worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime, real_prescreen=True)
    assert R.owner(store, runtime=runtime) == 0
    # Both legs' claims and the close's trace each ran the command once.
    assert counter.read_text() == "xxx"

    # A second series whose close loses the blind evidence capture acknowledgement.
    counter2 = tmp_path / "counter2"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test",
                                      "run": f"printf x >> {counter2}", "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    for item in pieces:
        item["tests"] = []
    root = tmp_path / "second"
    root.mkdir()
    work2 = git_repo(root)
    runtime2 = RecordingRuntime(pieces, worktree=work2, tmp=root)
    store2 = arm(root, monkeypatch, runtime2, real_prescreen=True)
    runtime2.lose_capture_ack = True
    runtime2.lose_capture_match = "🧾 Pre-screen evidence"
    assert R.owner(store2, runtime=runtime2) == 1
    assert counter2.read_text() == "xxx"  # the trace ran once, then was staged
    state = store2.read()
    assert state["prescreen_pending_run"]["run_id"] and not state.get("prescreen_run")
    # The internal-error finish is terminal to a bare owner; resume clears it and the same owner re-enters.
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime2) == 0
    # Recovery reuses the pending run's staged data without running that command again.
    assert R.owner(store2, runtime=runtime2) == 0
    assert counter2.read_text() == "xxx"
    state = store2.read()
    assert state["prescreen_run"]["handle"] == state["prescreen"]
    assert not state.get("prescreen_pending_run")
    home = state["records"]["evidence_home"]
    keys = [R.relay_identity(runtime2.notes[child["uuid"]], "relay_record")["key"]
            for child in runtime2.child_rows[home]]
    blind_key = state["prescreen_run"]["blind_evidence"]["key"]
    open_key = state["prescreen_run"]["open_evidence"]["key"]
    assert [key for key in keys if key.startswith("evaluation/")] == [
        "evaluation/SERIES/1/1", "evaluation/SERIES/2/1"]
    assert [key for key in keys if key.startswith("prescreen/")] == [blind_key, open_key]
    # A fresh standalone invocation remains a distinct run: a new run id, a new
    # directory, a real re-execution, and the close record stays untouched.
    args = R.parser().parse_args(["prescreen", "--series", "[ap:SERIES]"])
    assert R.prescreen(args, runtime=runtime2) == 0
    assert counter2.read_text() == "xxxx"
    keys = [R.relay_identity(runtime2.notes[child["uuid"]], "relay_record")["key"]
            for child in runtime2.child_rows[home]]
    prescreen_keys = [key for key in keys if key.startswith("prescreen/")]
    assert len(prescreen_keys) == 4 and len(set(prescreen_keys)) == 4
    assert [key for key in keys if key.startswith("evaluation/")] == [
        "evaluation/SERIES/1/1", "evaluation/SERIES/2/1"]
    assert store2.read()["prescreen_run"]["blind_evidence"]["key"] == blind_key


ALIAS = re.compile(r"[&*]id\d+")


@pytest.mark.parametrize("lost", [
    "🧾 Pre-screen evidence · S1 · open",  # (i) the open evidence capture's reply is lost
    "🔓 Pre-screen",                        # (ii) the open summary capture's reply is lost
    "🔬 Pre-screen",                        # (iii) the blind summary capture's reply is lost
], ids=["open_evidence_reply_lost", "open_summary_reply_lost", "blind_summary_reply_lost"])
def test_replay_publication_reproduces_the_first_bodies(tmp_path, monkeypatch, lost):
    """WO-1 · F2: a staged pre-screen replay publishes the same bytes as the first publication.

    Each interruption lands after the open evidence item was committed, with
    the staged manifest complete. The recovery through the public resume
    transition must adopt the retained bodies — a replay reads expanded
    mappings, so only a serializer that never emits anchors or aliases can
    reproduce the first publication byte for byte. The fixture's leg ran its
    test after its last edit with receipt facts present, so the what-ran
    section shares the receipts object between its row and its tests' receipt
    tree hashes.
    """
    # The uninterrupted reference close, for the completion shape.
    reference_root = tmp_path / "reference"
    reference_root.mkdir()
    reference_counter = reference_root / "counter"
    reference_pieces = [
        piece("P1", done_when=[{"id": "P1.1", "kind": "test",
                                "run": f"printf x >> {reference_counter}", "expect": {"exit": 0}}]),
        piece("P2"), piece("P3")]
    for entry in reference_pieces:
        entry["tests"] = []
    reference_runtime = RecordingRuntime(reference_pieces, worktree=git_repo(reference_root), tmp=reference_root)
    reference = arm(reference_root, monkeypatch, reference_runtime, real_prescreen=True)
    assert R.owner(reference, runtime=reference_runtime) == 0
    reference_state = reference.read()
    reference_keys = [R.relay_identity(reference_runtime.notes[child["uuid"]], "relay_record")["key"]
                      for child in reference_runtime.child_rows[reference_state["records"]["evidence_home"]]]

    # The faulted close: interrupted at the parameterized point.
    counter = tmp_path / "counter"
    pieces = [piece("P1", done_when=[{"id": "P1.1", "kind": "test",
                                      "run": f"printf x >> {counter}", "expect": {"exit": 0}}]),
              piece("P2"), piece("P3")]
    for entry in pieces:
        entry["tests"] = []
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(pieces, worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime, real_prescreen=True)
    runtime.lose_capture_ack = True
    runtime.lose_capture_match = lost
    assert R.owner(store, runtime=runtime) == 1
    failed = store.read()
    run = failed["prescreen_pending_run"]["run_id"]
    assert not failed.get("prescreen_run")
    executions = counter.read_text()

    # The public resume transition hands the series back to the owner.
    assert R.resume(R.parser().parse_args(["resume", "--series", "[ap:SERIES]"]), runtime=runtime) == 0
    attempts = []

    def observe_publisher(frame, event, arg):
        if event == "call" and frame.f_code is R.publish_evidence_item.__code__:
            attempts.append((frame.f_locals["record"]["key"], frame.f_locals["body"]))

    sys.setprofile(observe_publisher)
    try:
        recovered_code = R.owner(store, runtime=runtime)
    finally:
        sys.setprofile(None)
    assert recovered_code == 0, "The replay of the same staged run must not stop with a publication conflict"
    recovered = store.read()
    # Every replayed body for a retained key is the first publication's exact bytes.
    retained = {R.relay_identity(runtime.notes[child["uuid"]], "relay_record")["key"]:
                runtime.notes[child["uuid"]]
                for child in runtime.child_rows[recovered["records"]["evidence_home"]]}
    replayed = [key for key, _ in attempts if key in retained]
    assert f"prescreen/SERIES/{run}/open" in replayed, "The replay must adopt the retained open evidence item"
    for key, attempted_body in attempts:
        if key in retained:
            assert retained[key].strip() == attempted_body.strip(), (
                f"The replay of {key} must publish the first publication's exact bytes")
    # The staged trace was reused: the done-when command did not run again.
    assert counter.read_text() == executions
    # Exactly one evidence item per run key, and one open and one blind summary.
    assert [key for key in retained if key.startswith("prescreen/")] == [
        f"prescreen/SERIES/{run}/blind", f"prescreen/SERIES/{run}/open"]
    assert [key for key in retained if key.startswith("evaluation/")] == [
        key for key in reference_keys if key.startswith("evaluation/")]
    # The faulted stop's own report stays an immutable publication beside the
    # final one; an uninterrupted close carries only the final report.
    assert len([key for key in retained if key.startswith("report/")]) == 2
    assert len([key for key in reference_keys if key.startswith("report/")]) == 1
    open_rows = [row for row in runtime.captures if row["name"].startswith("🔓 Pre-screen")]
    blind_rows = [row for row in runtime.captures if row["name"].startswith("🔬 Pre-screen")]
    assert len(open_rows) == 1 and len(blind_rows) == 1
    # No record body carries a YAML anchor or alias, and the what-ran section
    # really did hold the shared receipt facts (the fixture's condition).
    bodies = list(retained.values()) + [open_rows[0]["note"], blind_rows[0]["note"]]
    for body in bodies:
        assert not ALIAS.search(body), "A record body must not carry a YAML anchor or alias"
    what_ran = fence_value(retained[f"prescreen/SERIES/{run}/open"], "what_ran")["items"][0]
    assert what_ran["receipts"]["detail"] == "The companion runner writes no worker tree receipt"
    assert what_ran["tests"][0]["receipt_tree_hashes"] == what_ran["receipts"]
    # The pending run is settled with the same run id, and the close completes
    # as on an uninterrupted one.
    assert recovered["prescreen_run"]["blind_evidence"]["key"] == f"prescreen/SERIES/{run}/blind"
    assert not recovered.get("prescreen_pending_run")
    assert recovered["outcome"]["reason"] == reference_state["outcome"]["reason"] == "series_done"
    assert recovered["clean"] == reference_state["clean"] is True
    assert recovered["audit_progress"] == reference_state["audit_progress"]
    assert recovered["audit_progress"]["complete"] is False


class PartsRuntime(RecordingRuntime):
    """Recording transport with exact append separators and a cut during a named node's second append."""

    def __init__(self, *args, cut=None, lost_ack=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.writes, self.cut, self.lost_ack = [], cut, lost_ack
        self.part_counts = {}

    def capture(self, parent, name, note, *, record_kind="note"):
        self.writes.append(("capture", name, len(json.dumps(note))))
        return super().capture(parent, name, note)

    def append(self, handle, text, separator="\n\n"):
        self.writes.append(("append", self.names[handle], len(json.dumps(text))))
        self.part_counts[handle] = self.part_counts.get(handle, 0) + 1
        cut = (self.cut and self.names[handle].startswith(self.cut)
               and self.part_counts[handle] == 2)
        if cut and not self.lost_ack:
            self.cut = None
            raise RuntimeError("Fixture: the second part append failed")
        self.notes[handle] += separator + text
        self.appends.append({"handle": handle, "text": text, "separator": separator})
        if cut:
            self.cut = None
            raise RuntimeError("Fixture: the second part append reply was lost")


def staged_publication(tmp_path, monkeypatch, output, *, bulky=False, test_run=None):
    """A complete owner manifest, with raw channels in both blind and open evidence."""
    state = records_state(tmp_path, "base", "head")
    stage_state(tmp_path, monkeypatch, state)
    run_id = "publication-fixture"
    command = "fixture runner" + (" x" * 240_000 if bulky else "")
    value = {"exit": 1, "stdout": output, "stderr": output}
    if test_run is not None:
        value["test_run"] = test_run
    trace = [{"series": state["series"], "piece": "P1", "id": "P1.1", "kind": "test",
              "run": command, "expect": {"exit": 0}, "status": "available", "result": "red",
              "value": dict(value), "detail": ""}]
    base_runs = [{"series": state["series"], "piece": "P1", "test": "tests/test_old.py",
                  "status": "available", "value": dict(value), "detail": ""}]
    sections = {"done_when_trace": {"status": "available", "items": trace},
                "base_tests": {"status": "available", "items": base_runs},
                "test_integrity": {"status": "available", "changes": [], "acceptance": [],
                                   "acceptance_recordings": [], "evaluations": [], "detail": ""},
                "what_ran": {"status": "available", "items": [
                    {"series": state["series"], "leg": 1, "detail": "Measured run" + (" x" * 240_000 if bulky else ""),
                     "tests": [{"exit": 1, "stdout": output, "stderr": output}]}]},
                "departures": {"status": "n/a", "items": []},
                "process": {"status": "n/a", "items": []}}
    manifest = {"run_id": run_id, "paths": {"open_worktree": str(tmp_path / "open"),
                                         "blind_worktree": str(tmp_path / "blind"),
                                         "source_diff": str(tmp_path / "source.diff")},
                "base": "base", "head": "head", "git": R.evidence_record(R.known({})),
                "trees": R.evidence_record(R.known({})), "trace": trace, "base_runs": base_runs,
                "comparisons": [], "sections": sections, "final_departures": []}
    path = (Path(state["options"]["scratch"]) / "relay" / "SERIES" / "prescreen"
            / f"run-{run_id}.json")
    R.write_staged_prescreen(path, manifest)
    return state, run_id, path


def manifest_string(locator):
    value = json.loads(Path(locator["path"]).read_text(encoding="utf-8"))
    for key in locator["json_path"]:
        value = value[key]
    return value


@pytest.mark.parametrize("output", [
    "".join(f"runner row {index}: é ✓ " + "x" * 90 + "\r\n" for index in range(20_000)),
    "one line runner " + "é" * 1_100_000 + " failures: 1; tests: 80",
], ids=["multi_megabyte_multiline", "one_line_megabyte"])
def test_oversized_prescreen_outputs_keep_exact_head_tail_and_manifest_locator(tmp_path, monkeypatch, output):
    state, run_id, path = staged_publication(tmp_path, monkeypatch, output)
    manifest_before = path.read_bytes()
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    result = R.build_prescreen(state, runtime, run_id=run_id)
    blind = runtime.notes[result["blind_evidence"]["handle"]]
    open_note = runtime.notes[result["open_evidence"]["handle"]]
    rows = [(fence_value(blind, "done_when_trace")["items"][0]["value"], ["sections", "done_when_trace", "items", 0, "value"]),
            (fence_value(blind, "base_tests")["items"][0]["value"], ["sections", "base_tests", "items", 0, "value"]),
            (fence_value(open_note, "what_ran")["items"][0]["tests"][0], ["sections", "what_ran", "items", 0, "tests", 0])]
    lines = output.splitlines(keepends=True)
    for row, keys in rows:
        assert row["exit"] == 1
        for channel in ("stdout", "stderr"):
            raw = row[channel]
            assert isinstance(raw, dict), "Oversized raw output must become a head and tail with metadata"
            assert raw == {"excerpted": True,
                           "head": "".join(lines[:1])[:160],
                           "tail": "".join(lines[-2:])[-160:],
                           "test_run": None,
                           "lines": len(output.splitlines()), "characters": len(output),
                           "bytes": len(output.encode("utf-8")),
                           "sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
                           "manifest": {"path": str(path.resolve()), "json_path": keys + [channel]}}
            assert manifest_string(raw["manifest"]) == output
    assert path.read_bytes() == manifest_before  # publication never rewrites the complete staged record
    assert result["sections"]["done_when_trace"]["items"][0]["value"]["stdout"] == output
    assert all(size <= R.NOTE_PART_BYTES for _, _, size in runtime.writes)
    assert len(blind.encode()) < 150_000


@pytest.mark.parametrize("output", [
    "runner selection\r\n" + 'é ✓ "\t\\\n' * 200 + "totals: 1\n",
    "é" * 18_000,
], ids=["ordinary_output", "exactly_at_bound"])
def test_small_prescreen_outputs_stay_exact_and_unwrapped(tmp_path, monkeypatch, output):
    state, run_id, _ = staged_publication(tmp_path, monkeypatch, output)
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    result = R.build_prescreen(state, runtime, run_id=run_id)
    blind = runtime.notes[result["blind_evidence"]["handle"]]
    for section in ("done_when_trace", "base_tests"):
        raw = fence_value(blind, section)["items"][0]["value"]
        assert raw == {"exit": 1, "stdout": output, "stderr": output}
    assert all(size <= R.NOTE_PART_BYTES for _, _, size in runtime.writes)


@pytest.mark.parametrize("cut", [
    "🧾 Pre-screen evidence · S1 · blind", "🧾 Pre-screen evidence · S1 · open",
    "🔓 Pre-screen", "🔬 Pre-screen",
], ids=["blind_evidence", "open_evidence", "open_summary", "blind_summary"])
@pytest.mark.parametrize("lost_ack", [False, True], ids=["append_failed", "append_reply_lost"])
def test_partial_prescreen_publication_completes_same_node(tmp_path, monkeypatch, capsys, cut, lost_ack):
    state, run_id, path = staged_publication(tmp_path, monkeypatch, "small exact output\n", bulky=True)
    before = path.read_bytes()
    reference = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    R.build_prescreen(state, reference, run_id=run_id)
    expected = {reference.names[handle]: note for handle, note in reference.notes.items()
                if reference.names.get(handle, "").startswith(("🧾 Pre-screen", "🔓 Pre-screen", "🔬 Pre-screen"))}
    assert len(expected) == 4 and all(len(json.dumps(body)) > R.NOTE_PART_BYTES for body in expected.values())
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path, cut=cut, lost_ack=lost_ack)
    with pytest.raises(RuntimeError, match="second part append"):
        R.build_prescreen(state, runtime, run_id=run_id)
    handle = next(handle for handle, name in runtime.names.items() if name.startswith(cut))
    partial = runtime.notes[handle]
    assert partial != expected[runtime.names[handle]] and expected[runtime.names[handle]].startswith(partial)
    result = R.build_prescreen(state, runtime, run_id=run_id)
    if cut == "🔓 Pre-screen":
        # Its existing run key is in the final Pointers fence, not in this
        # partial. Per the Conductor's ruling, never guess which run it is.
        assert R.prescreen_summary_key(partial) is None
        assert runtime.notes[handle] == partial and result["open_handle"] != handle
        warning = (f"Warning: pre-screen summary {handle} has no readable run key; "
                   "left untouched while a fresh summary is published.")
        assert warning in capsys.readouterr().out.splitlines()
        blind_title = next(name for name in expected if name.startswith("🔬 Pre-screen"))
        expected[blind_title] = expected[blind_title].replace(handle, result["open_handle"])
        assert len(runtime.captures) == 5
    else:
        assert runtime.notes[handle] == expected[runtime.names[handle]]
        assert len(runtime.captures) == 4  # no replacement node for an identified partial
    actual = {runtime.names[handle]: note for handle, note in runtime.notes.items()
              if runtime.names.get(handle, "").startswith(("🧾 Pre-screen", "🔓 Pre-screen", "🔬 Pre-screen"))}
    assert actual == expected
    assert result["handle"] and result["open_handle"]
    assert all(size <= R.NOTE_PART_BYTES for _, _, size in runtime.writes)
    assert all(row["separator"] == "" for row in runtime.appends)
    assert path.read_bytes() == before


@pytest.mark.parametrize("prefix", ["🧾 Pre-screen evidence · S1 · blind", "🔓 Pre-screen", "🔬 Pre-screen"])
def test_same_run_nonprefix_prescreen_body_remains_a_publication_error(tmp_path, monkeypatch, prefix):
    state, run_id, _ = staged_publication(tmp_path, monkeypatch, "small output")
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    R.build_prescreen(state, runtime, run_id=run_id)
    handle = next(handle for handle, name in runtime.names.items() if name.startswith(prefix))
    runtime.notes[handle] += "A conflicting edit"
    before = copy.deepcopy(runtime.notes)
    with pytest.raises(RuntimeError, match="publication conflict"):
        R.build_prescreen(state, runtime, run_id=run_id)
    assert runtime.notes == before and len(runtime.captures) == 4


def test_start_warns_once_for_a_runner_with_a_lane_path(tmp_path, monkeypatch, capsys):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    runtime.notes["[ap:SPROMP]"] = runtime.notes["[ap:SPROMP]"].replace(
        "bash scripts/run_tests.sh", "node --test transcription-pane/tests/*.test.cjs")
    parsed_header = R.parse_leg_header(runtime.notes["[ap:FIRSTL]"])["series_leg"]
    parsed_header["standing_prompt"]["sha256"] = R.prompt_sha256(runtime.notes["[ap:SPROMP]"])
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(parsed_header, [])
    arm(tmp_path, monkeypatch, runtime)
    warnings = [line for line in capsys.readouterr().out.splitlines() if line.startswith("Warning:")]
    assert warnings == ["Warning: series.tests.run names a path or glob; each appended selection reruns the lane: "
                        "node --test transcription-pane/tests/*.test.cjs"]


def test_start_does_not_warn_for_an_absolute_interpreter_running_a_runner_script(tmp_path, monkeypatch, capsys):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    runtime.notes["[ap:SPROMP]"] = runtime.notes["[ap:SPROMP]"].replace(
        "bash scripts/run_tests.sh", "/opt/venv/bin/python scripts/run_tests.py -q")
    parsed_header = R.parse_leg_header(runtime.notes["[ap:FIRSTL]"])["series_leg"]
    parsed_header["standing_prompt"]["sha256"] = R.prompt_sha256(runtime.notes["[ap:SPROMP]"])
    runtime.notes["[ap:FIRSTL]"] = R.leg_note(parsed_header, [])
    arm(tmp_path, monkeypatch, runtime)
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("Warning:")] == []


def test_standalone_stages_full_outputs_without_changing_relay_state(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    head = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"],
                          check=True, text=True, capture_output=True).stdout.strip()
    state = records_state(work, head, head)
    store = stage_state(tmp_path, monkeypatch, state)
    before = without_test_runs(store.snapshot())
    output = "standalone output " + "x" * 1_100_000
    runtime = PartsRuntime(worktree=work, tmp=tmp_path)
    monkeypatch.setattr(runtime, "run_prescreen", lambda *args: R.known(
        {"exit": 0, "stdout": output, "stderr": ""}))
    args = R.parser().parse_args(["prescreen", "--series", state["series"]])
    assert R.prescreen(args, runtime=runtime) == 0
    after = store.snapshot()
    assert without_test_runs(after) == before
    assert len(after["test_runs"]) == 1
    assert not runtime.started
    evidence = next(runtime.notes[handle] for handle, name in runtime.names.items()
                    if name.startswith("🧾 Pre-screen evidence") and "blind" in name)
    raw = fence_value(evidence, "done_when_trace")["items"][0]["value"]["stdout"]
    assert isinstance(raw, dict)
    assert manifest_string(raw["manifest"]) == output
    assert Path(raw["manifest"]["path"]).is_relative_to(Path(state["options"]["scratch"]).resolve())
    manifest = json.loads(Path(raw["manifest"]["path"]).read_text(encoding="utf-8"))
    assert set(manifest) == {"run_id", "paths", "base", "head", "git", "trees", "trace", "base_runs",
                             "comparisons", "sections", "final_departures"}


def test_summary_recovery_decides_by_run_key_before_body_comparison(tmp_path):
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    title = "🔬 Pre-screen · same title"
    old = fenced({"pre_screen": {"blind_evidence": {"key": "prescreen/SERIES/old/blind"}}})
    new = fenced({"pre_screen": {"blind_evidence": {"key": "prescreen/SERIES/new/blind"}}})
    previous = runtime.capture("[ap:SERIES]", title, old)
    fresh = R.capture_recovering(runtime, "[ap:SERIES]", title, new)
    assert fresh != previous and runtime.notes[previous] == old
    # A matching title and prefix without a readable key are not identity.
    open_title = "🔓 Pre-screen · same title"
    prefix = "## What ran\n\n"
    orphan = runtime.capture("[ap:SERIES]", open_title, prefix)
    intended = prefix + fenced({"pointers": {"open_evidence": {"key": "prescreen/SERIES/new/open"}}})
    written = R.capture_recovering(runtime, "[ap:SERIES]", open_title, intended)
    assert written != orphan and runtime.notes[orphan] == prefix


@pytest.mark.parametrize("signals", [
    "✖ named Node failure (2ms)\n  AssertionError [ERR_ASSERTION]: wrong value\n"
    "  expected: 2\n  actual: 1\nℹ tests 80\nℹ pass 79\nℹ fail 1\nℹ skipped 0\n",
    "not ok 1 - named TAP failure\n  error: wrong value\n  expected: 2\n  actual: 1\n"
    "# tests 80\n# pass 79\n# fail 1\n# skipped 0\n",
    "FAILED tests/test_example.py::test_name - AssertionError: mismatch\n"
    "E       AssertionError: mismatch\n================ 1 failed, 2 passed in 0.2s ================\n",
    "FAIL: browser selection keeps the wrong target\nBrowser checks: 10 passed, 1 failed\n",
], ids=["node", "tap", "pytest", "browser"])
def test_oversized_runner_output_keeps_the_typed_test_summary_and_never_scrapes_prose(
        tmp_path, monkeypatch, signals):
    """The bounded excerpt carries a typed test run; runner prose is never parsed into totals or failure rows."""
    output = "runner invocation\n" + ('ℹ {"streamed telemetry": "' + "x" * 200 + '"}\n') * 200 + signals
    test_run = {"run_id": "SERIES-landing-1-fixture", "scope_kind": "landing", "test_selector": "bash runner.sh",
                "exit_code": 1, "passed": 79, "failed": 1, "errors": 0, "duration_s": 0.2}
    state, run_id, _ = staged_publication(tmp_path, monkeypatch, output, test_run=test_run)
    runtime = PartsRuntime(worktree=tmp_path, tmp=tmp_path)
    result = R.build_prescreen(state, runtime, run_id=run_id)
    raw = fence_value(runtime.notes[result["blind_evidence"]["handle"]],
                      "base_tests")["items"][0]["value"]["stdout"]
    # The typed record rides through the excerpt; no regex-scraped totals, failure names or diagnostics exist.
    assert raw["test_run"] == test_run
    assert set(raw) == {"excerpted", "head", "tail", "test_run", "lines", "characters", "bytes", "sha256",
                        "manifest"}
    assert raw["head"] == "runner invocation\n"
    assert raw["tail"] == "".join(output.splitlines(keepends=True)[-2:])[-160:]
    assert "streamed telemetry" not in raw["head"] + raw["tail"]
    assert manifest_string(raw["manifest"]) == output
