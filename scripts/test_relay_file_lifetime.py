"""P3 arming registration and the read-only missed-deletion account."""
import argparse
import asyncio
import copy
import json
from pathlib import Path

import pytest

import oc_dev_artifacts as D
import oc_relay as R
from test_relay_records import RecordingRuntime, arm, git_repo


def armed(tmp_path, monkeypatch):
    runtime = RecordingRuntime(worktree=git_repo(tmp_path), tmp=tmp_path)
    store = arm(tmp_path, monkeypatch, runtime)
    return store, runtime


def test_scratch_in_git_refuses_before_state_or_publication(tmp_path, monkeypatch):
    work = git_repo(tmp_path)
    runtime = RecordingRuntime(worktree=work, tmp=tmp_path)
    monkeypatch.setattr(R, "state_root", lambda: tmp_path / "state")
    monkeypatch.setattr(R, "spawn_owner", lambda *a: pytest.fail("Refused arming started an owner"))
    args = R.parser().parse_args([
        "start", "--series", "[ap:SERIES]", "--program", "[ap:PROG]", "--agent", "fixture",
        "--round", "--worktree", str(work), "--scratch", str(work / "not_created"),
    ])
    with pytest.raises(R.FormError, match="inside Git"):
        R.start(args, runtime=runtime)
    assert not (tmp_path / "state").exists()
    assert not runtime.captures and not runtime.appends
    assert not (work / "not_created").exists()


def test_registration_deduplicates_and_existing_cleanup_reads_it(tmp_path, monkeypatch):
    store, runtime = armed(tmp_path, monkeypatch)
    state = store.read()
    R.register_series_artifacts(state, runtime)
    R.register_series_artifacts(state, runtime)
    lists = [child for child in runtime.children("[ap:PROG]") if D.development_list(child["name"])]
    assert len(lists) == 1
    rows = D.listed_roots(runtime.notes[lists[0]["uuid"]])
    root = R.series_records_root(state)
    assert [row["path"] for row in rows] == [str(root)]
    assert rows[0]["release"] == "at seal"
    assert D.release_status(rows[0])[0] == "due"
    root.mkdir(parents=True)
    (root / "observation.json").write_text("{}", encoding="utf-8")
    status, detail = D.remove_root(str(root), dry_run=True)
    assert status == "would_remove" and root.exists()

    class Reply:
        data = {}
        def note(self, *a): pass
        def warn(self, *a): pass
    async def root_children(*a, **k):
        return runtime.children("[ap:PROG]")
    async def read_node(wf, handle):
        name, note = runtime.read(handle)
        return {"name": name, "note": note, "error": None}
    async def no_edit(*a, **k):
        pytest.fail("Dry-run cleanup wrote a note")
    reply = Reply()
    asyncio.run(D.cleanup_program(None, "PROG", None, reply, dry_run=True,
        read_node=read_node, root_children=root_children, edit_note=no_edit,
        quiescence=lambda: (True, [], [])))
    assert reply.data["development_artifacts"]["paths"][0]["status"] == "would_remove"
    assert root.exists()


def test_failed_registration_leaves_arming_successful(tmp_path, monkeypatch, capsys):
    runtime = RecordingRuntime(worktree=git_repo(tmp_path), tmp=tmp_path)
    runtime.append = lambda *a: (_ for _ in ()).throw(RuntimeError("Fixture list write failed"))
    store = arm(tmp_path, monkeypatch, runtime)
    state = store.read()
    assert state["series"] == "[ap:SERIES]"
    output = capsys.readouterr().out
    assert str(R.series_records_root(state)) in output
    assert " · at seal" in output and "by hand" in output


def test_registration_creates_an_absent_list(tmp_path, monkeypatch):
    store, runtime = armed(tmp_path, monkeypatch)
    runtime.child_rows["[ap:PROG]"] = []
    R.register_series_artifacts(store.read(), runtime)
    child = runtime.children("[ap:PROG]")[0]
    assert D.development_list(child["name"])
    assert len(D.listed_roots(runtime.notes[child["uuid"]])) == 1


def test_missed_deletion_report_is_read_only_and_nonzero(tmp_path, monkeypatch, capsys):
    store, runtime = armed(tmp_path, monkeypatch)
    state = store.read()
    root = R.series_records_root(state)
    root.mkdir(parents=True)
    (root / "observation.json").write_bytes(b"recorded bytes\n")
    runtime.sealed_program = lambda program: ("sealed", "Fixture seal")
    before = {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    captures, appends = copy.deepcopy(runtime.captures), copy.deepcopy(runtime.appends)
    assert R.retained_artifacts(argparse.Namespace(json=True), runtime=runtime) == 1
    report = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert report["roots"][0]["sealed"] == "sealed"
    assert report["roots"][0]["bytes"] == len(b"recorded bytes\n")
    assert "outlived" in report["roots"][0]["problem"]
    assert before == {path: path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    assert runtime.captures == captures and runtime.appends == appends
    runtime.sealed_program = lambda program: ("open", "Fixture open program")
    runtime.child_rows["[ap:PROG]"] = []
    assert R.retained_artifacts(argparse.Namespace(json=True), runtime=runtime) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["roots"][0]["listed"] is False and "not listed" in report["roots"][0]["problem"]
    runtime.sealed_program = lambda program: (_ for _ in ()).throw(RuntimeError("Fixture read unavailable"))
    assert R.retained_artifacts(argparse.Namespace(json=True), runtime=runtime) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["roots"][0]["root"] == str(root)
    assert report["roots"][0]["sealed"] == "unknown" and report["roots"][0]["listed"] is None
