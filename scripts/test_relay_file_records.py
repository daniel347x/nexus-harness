"""P3 file records: real publishers, with only Workflowy and seat IO recorded.

The public default is switched only with the last writer. These fixtures pin
format 3 in their private state; no live series or relay state is used.
"""
import copy
import hashlib
import importlib
import json
from pathlib import Path

import pytest
import yaml

import oc_relay as R
from test_relay_records import (
    RecordingRuntime, arm, evaluation_payload, git_repo, landed_leg,
    summary_fences,
)


def fixture(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    store.update(lambda state: state.update(record_format=3))
    return store, runtime, landed_leg(store)


def payload(stdout, stderr="", *, exit_code=0):
    command = "fixture command"
    return evaluation_payload(
        [{"id": "P1.1", "run": command, "exit": exit_code,
          "stdout": stdout, "stderr": stderr}],
        [{"piece": "P1", "id": "P1.1", "kind": "test", "run": command,
          "expect": {"exit": 0}}],
    )


def evaluation_file(store):
    state = store.read()
    return (Path(state["options"]["scratch"]) / "relay" / "SERIES"
            / "evidence" / "evaluation" / "leg-1-evaluation-1.json")


def test_persisted_formats_are_not_switched():
    assert [R.record_format_of(state) for state in (
        {}, {"record_format": 1}, {"record_format": 2}, {"record_format": 3}
    )] == [1, 1, 2, 3]


@pytest.mark.parametrize("stdout", [
    "line one\n" * 250_000,
    "x" * (2 * 1024 * 1024),
    "héllo — 世界 ✓\r\nsecond line\n",
    "",
], ids=["multiline", "one_line", "unicode", "empty"])
def test_evaluation_artifact_and_exact_reader(tmp_path, monkeypatch, capsys, stdout):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload(stdout, "stderr ✓\n")
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    path = evaluation_file(store)
    assert path.is_file()
    raw = path.read_bytes()
    body = json.loads(raw)
    assert raw == (json.dumps(body, ensure_ascii=False, sort_keys=True,
                              separators=(",", ":")) + "\n").encode("utf-8")
    assert body["facts"]["claims"][0]["stdout"] == stdout
    assert body["facts"]["checks"][0]["data"] == {"ref": "facts.claims"}
    receipt = leg["evaluation_pending"]["evidence"]
    assert receipt["file"] == str(path)
    entry_note = runtime.notes[receipt["handle"]]
    entry = R.yaml_form(entry_note, "artifact")[0]["artifact"]
    assert entry == {"file": str(path), "bytes": len(raw),
                     "sha256": hashlib.sha256(raw).hexdigest()}
    assert R.relay_identity(entry_note, "facts") is None
    assert len(entry_note.encode("utf-8")) < 10_000
    assert "until the seal of [ap:PROG]" in entry_note
    assert R.relay_identity(entry_note, "relay_record")["record_format"] == 3
    summary = yaml.safe_load(summary_fences(runtime, leg["socket"])[0].body)["facts"]
    assert summary["record_format"] == 3
    check = summary["checks"][0]["evidence"]
    assert "section" not in check
    assert check["json_path"] == ["facts", "checks", 0]
    assert check["key"] == "C8"
    files = importlib.import_module("relay_file_records")
    locator = files.file_locator(receipt["handle"], "P1.1", entry, body,
                                 ["facts", "claims", 0, "stdout"])
    assert locator["bytes"] == len(stdout.encode("utf-8"))
    assert locator["sha256"] == hashlib.sha256(stdout.encode("utf-8")).hexdigest()
    capsys.readouterr()
    assert R.main(["evidence", "--locator", json.dumps(locator)]) == 0
    assert capsys.readouterr().out == stdout
    selected = files.select_value(body, check["json_path"])
    assert R.main(["evidence", "--locator", json.dumps(check)]) == 0
    assert capsys.readouterr().out == files.canonical_json(selected).decode("utf-8")
    path.unlink()
    assert R.main(["evidence", "--locator", json.dumps(locator)]) != 0
    assert "missing" in capsys.readouterr().err.lower()


def test_reader_prints_changed_value_before_reporting_mismatch(tmp_path, monkeypatch, capsys):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("original")
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    path = evaluation_file(store)
    body = json.loads(path.read_bytes())
    files = importlib.import_module("relay_file_records")
    locator = files.file_locator("handle", "P1.1", {"file": str(path)}, body,
                                 ["facts", "claims", 0, "stdout"])
    body["facts"]["claims"][0]["stdout"] = "changed"
    path.write_bytes(files.canonical_json(body) + b"\n")
    capsys.readouterr()
    assert R.main(["evidence", "--locator", json.dumps(locator)]) != 0
    observed = capsys.readouterr()
    assert observed.out == "changed"
    assert "sha256" in observed.err and "bytes" in observed.err
    assert len(observed.err.splitlines()) == 1


@pytest.mark.parametrize("fault", ["after_file", "after_entry", "after_summary"])
def test_evaluation_recovery_never_runs_commands(tmp_path, monkeypatch, fault):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("recorded observation\n" * 1000)
    monkeypatch.setattr(R, "run_command", lambda *a, **k: pytest.fail("Recovery ran a command"))
    if fault == "after_entry":
        runtime.lose_capture_ack = True
    elif fault == "after_file":
        original = runtime.capture
        def interrupted(*args):
            runtime.capture = original
            raise RuntimeError("Lost after the artifact was persisted")
        runtime.capture = interrupted
    else:
        original = runtime.append
        def interrupted(*args, **kw):
            original(*args, **kw)
            runtime.append = original
            raise RuntimeError("Lost after the summary was committed")
        runtime.append = interrupted
    with pytest.raises(RuntimeError):
        R.append_evaluation_facts(store, runtime, leg, facts, result)
    path = evaluation_file(store)
    before = path.read_bytes()
    leg = copy.deepcopy(store.read()["legs"][0])
    # A later edit cannot change the original observation's departure snapshot.
    runtime.notes[leg["socket"]] += "\nUnrelated later authored text.\n"
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    assert path.read_bytes() == before
    assert len(runtime.captures) == 1
    assert len(summary_fences(runtime, leg["socket"])) == 1
    assert leg["evaluation_pending"]["written"] is True


def test_same_key_different_file_is_not_overwritten(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("first")
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    path = evaluation_file(store)
    before = path.read_bytes()
    leg["evaluation_pending"] = {"number": 1}
    changed, result = payload("different")
    with pytest.raises(RuntimeError, match="conflict"):
        R.append_evaluation_facts(store, runtime, leg, changed, result)
    assert path.read_bytes() == before
    assert len(runtime.captures) == 1


def test_output_growth_changes_no_green_note_except_count_digits(tmp_path, monkeypatch):
    sizes = []
    for size in (1024, 5 * 1024 * 1024):
        root = tmp_path / str(size)
        root.mkdir()
        store, runtime, leg = fixture(root, monkeypatch)
        facts, result = payload("x" * size)
        R.append_evaluation_facts(store, runtime, leg, facts, result)
        sizes.append([len(item["note"].encode("utf-8")) for item in runtime.captures]
                     + [len(summary_fences(runtime, leg["socket"])[0].text.encode("utf-8"))])
    # Absolute fixture paths and byte-count digits differ, not the output body.
    assert all(abs(a - b) < 50 for a, b in zip(*sizes))
    assert all(size < 10_000 for group in sizes for size in group)


def test_unavailable_and_not_reached_keep_exact_locators(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload(None, None, exit_code=2)
    facts["done_when_items"].append({
        "piece": "P1", "id": "P1.2", "kind": "test", "run": "not reached",
        "expect": {"exit": 0},
    })
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    summary = yaml.safe_load(summary_fences(runtime, leg["socket"])[0].body)["facts"]
    assert [row["result"] for row in summary["issues"]] == ["red", "not_reached"]
    assert summary["issues"][0]["stdout_lines"] == "unknown"
    assert all("section" not in row["evidence"] for row in summary["issues"])
    body = json.loads(evaluation_file(store).read_bytes())
    files = importlib.import_module("relay_file_records")
    assert files.select_value(body, summary["issues"][0]["evidence"]["json_path"])["stdout"] is None
    assert files.select_value(body, summary["issues"][1]["evidence"]["json_path"])["id"] == "P1.2"


def test_red_output_has_no_tail_and_checker_uses_the_file(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    marker = "RAW OUTPUT MUST STAY IN THE FILE"
    facts, result = payload(marker * 50, marker, exit_code=2)
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    assert all(marker not in note for note in runtime.notes.values())
    assert all(marker not in row["text"] for row in runtime.appends)
    retained = copy.deepcopy(leg["evaluation_pending"])
    leg["evaluations"] = [retained]
    selection = R.evaluation_check_selection(runtime, store.read(), leg, 1)
    assert selection["issues"][0]["result"] == "red"
    assert selection["checks"][0]["evidence"]["file"] == str(evaluation_file(store))
    assert selection["issues"][0]["evidence"]["key"] == "P1.1"
    assert all(not key.endswith("_tail") for key in selection["issues"][0])
    evaluation_file(store).unlink()
    selection = R.evaluation_check_selection(runtime, store.read(), leg, 1)
    assert selection["status"] == "unknown"
    assert "missing" in selection["detail"].lower()


def test_summary_conflict_does_not_append_or_overwrite(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("retained")
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    leg["evaluation_pending"].pop("written")
    runtime.notes[leg["socket"]] = runtime.notes[leg["socket"]].replace(
        "record_format: 3", "record_format: 3\n  conflicting: true")
    before = runtime.notes[leg["socket"]]
    with pytest.raises(RuntimeError, match="conflict"):
        R.append_evaluation_facts(store, runtime, leg, facts, result)
    assert runtime.notes[leg["socket"]] == before


def test_entry_index_counts_observations_not_dictionary_fields(tmp_path, monkeypatch):
    store, runtime, leg = fixture(tmp_path, monkeypatch)
    facts, result = payload("complete retained output")
    R.append_evaluation_facts(store, runtime, leg, facts, result)
    entry = runtime.notes[leg["evaluation_pending"]["evidence"]["handle"]]
    index = R.relay_identity(entry, "index")
    assert index["facts"]["counts"]["claims"] == 1
    assert index["facts"]["counts"]["checks"] == 1
    assert "count" not in index["facts"]
