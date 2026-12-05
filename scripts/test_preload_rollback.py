"""Rollback script: the flag is real, drift stops a write, the git line can revert a merge.

Never calls Workflowy. The writer in these tests is a fake.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent / "preload_rewrite" / "rollback_toolkit.py"
sys.path.insert(0, str(SCRIPT.parent))
import rollback_toolkit as rb  # noqa: E402

DEV = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/conductor-preload-VSDYWR/halt2")
BASE_T = DEV / "after_check_toolkit.json"
BASE_O = DEV / "after_check_outside.json"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def test_i_mean_it_is_a_declared_flag():
    result = _run("--help")
    assert result.returncode == 0
    assert "--i-mean-it" in result.stdout
    assert "Dan's own test edits" in result.stdout
    assert "--overwrite-drifted" in result.stdout
    assert "--skip-drifted" in result.stdout


def test_apply_without_i_mean_it_refuses_before_a_writer():
    result = _run("--apply", "--current-toolkit", str(BASE_T), "--current-outside", str(BASE_O))
    assert result.returncode == 2
    assert "unrecognized arguments" not in result.stderr
    assert "--i-mean-it" in result.stdout


def test_git_line_reverts_the_merge():
    line = rb.git_revert_line()
    assert "revert -m 1 --no-edit" in line
    assert "b666c73542893110673cafc06732da50204d3c89" in line


def _apply(extra: list[str], live_toolkit: Path, writer: list) -> int:
    return rb.main(
        ["--apply", "--i-mean-it",
         "--current-toolkit", str(BASE_T), "--current-outside", str(BASE_O),
         "--live-toolkit", str(live_toolkit), "--live-outside", str(BASE_O), *extra],
        writer=lambda rows: writer.append(rows),
    )


def test_i_mean_it_reaches_the_writer_when_nothing_drifted():
    seen: list = []
    code = _apply([], BASE_T, seen)
    assert code == 0
    assert seen and seen[0]
    assert all(row.get("action") for row in seen[0])


def test_drift_stops_before_the_writer(tmp_path: Path):
    live = json.loads(BASE_T.read_text(encoding="utf-8"))
    live["nodes"][2]["note"] = (live["nodes"][2].get("note") or "") + "\nDan's test edit"
    path = tmp_path / "live.json"
    path.write_text(json.dumps(live), encoding="utf-8")
    seen: list = []
    code = _apply([], path, seen)
    assert code == 3
    assert seen == []


def test_skip_drifted_writes_the_rest(tmp_path: Path):
    live = json.loads(BASE_T.read_text(encoding="utf-8"))
    drifted_id = live["nodes"][2]["id"]
    live["nodes"][2]["note"] = (live["nodes"][2].get("note") or "") + "\nDan's test edit"
    path = tmp_path / "live.json"
    path.write_text(json.dumps(live), encoding="utf-8")
    seen: list = []
    code = _apply(["--skip-drifted"], path, seen)
    assert code == 0
    written = {row.get("node_id") for row in seen[0]}
    assert drifted_id not in written
    assert seen[0]


def test_overwrite_drifted_reaches_the_writer(tmp_path: Path):
    live = json.loads(BASE_T.read_text(encoding="utf-8"))
    live["nodes"][2]["note"] = (live["nodes"][2].get("note") or "") + "\nDan's test edit"
    path = tmp_path / "live.json"
    path.write_text(json.dumps(live), encoding="utf-8")
    seen: list = []
    code = _apply(["--overwrite-drifted"], path, seen)
    assert code == 0
    assert seen and seen[0]


def test_decision_stops_skips_and_overwrites():
    restores = [{"action": "restore-note", "handle": "A", "node_id": "aaaa"},
                {"action": "restore-note", "handle": "B", "node_id": "bbbb"}]
    drifted = [{"handle": "A", "node_id": "aaaa", "diff": "line 1"}]
    assert rb.apply_decision(restores, drifted, overwrite=False, skip=False)["stop"] is True
    skipped = rb.apply_decision(restores, drifted, overwrite=False, skip=True)
    assert [row["handle"] for row in skipped["write"]] == ["B"]
    assert [row["handle"] for row in skipped["skipped"]] == ["A"]
    overwritten = rb.apply_decision(restores, drifted, overwrite=True, skip=False)
    assert overwritten["stop"] is False
    assert len(overwritten["write"]) == 2


def test_asyncio_apply_checks_structured_error_not_substring(tmp_path: Path, monkeypatch):
    import oc_common

    ops_file = tmp_path / "halt2" / "rollback_ops.jsonl"
    ops_file.parent.mkdir(parents=True)
    monkeypatch.setattr(rb, "DEV", tmp_path)
    monkeypatch.setattr(rb, "emit_ops", lambda restores, path: path.write_text(
        json.dumps({"verb": "edit", "params": {"node_handle": "h1", "note": "x"}}) + "\n", encoding="utf-8"))

    def make_client(reply_text: str):
        class FakeHTTP:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return None

            async def call(self, family, verb, params):
                return reply_text
        return FakeHTTP

    # Success reply whose diff text contains error-like strings must succeed.
    monkeypatch.setattr(oc_common, "WorkflowyHTTP", make_client(json.dumps({
        "success": True, "diff": 'contains "error" and "success": false in note text'})))
    assert rb.asyncio_apply([{"action": "restore-note"}]) == 0

    # Structured NEXUS errors (generic or specific codes) must fail rollback.
    for code in ("operation_failed", "account_write_blocked"):
        monkeypatch.setattr(oc_common, "WorkflowyHTTP", make_client(json.dumps({
            "success": False, "operation": "node.edit", "error": {"code": code, "message": "failed"}})))
        assert rb.asyncio_apply([{"action": "restore-note"}]) == 1
