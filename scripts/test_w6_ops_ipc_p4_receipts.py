"""Immutable W6O-P4 acceptance tests for Contract C v2, Part B §§B3–B6.

File receipts are authoritative even when stdout contains contradictory JSON
and later human progress. Real child shells exercise all four Ops consumers.
The v1 stdout channel stays available to callers that have not migrated.
"""
from __future__ import annotations

import ast
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import pytest

import oc_receipt as receipts
from test_w6_ops_ipc_p1_prelude import PRELUDE, ROOT, SCRIPTS, manifest_at, private_env


@pytest.fixture(autouse=True)
def no_inherited_receipt_file(monkeypatch):
    monkeypatch.delenv("OC_RECEIPT_FILE", raising=False)


def file_api():
    write = getattr(receipts, "write_receipt_file", None)
    read = getattr(receipts, "read_receipt_file", None)
    assert callable(write), "Contract C v2 write_receipt_file is missing"
    assert callable(read), "Contract C v2 read_receipt_file is missing"
    return write, read


def test_file_receipt_round_trip_stamps_v2_and_keeps_the_command_payload(tmp_path):
    write, read = file_api()
    path = tmp_path / "caller owned receipt.json"
    receipt = receipts.build_receipt(
        "ok", session="ses_from_file", socket="[ap:SOCK01]", root="[ap:TEST01]",
        allocation="created", ignited=True, report={"path": "/fixture/report.json"},
    )
    assert write(str(path), receipt) == path
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2
    for key in receipts.FIELDS:
        assert data[key] == receipt[key]
    assert read(str(path)) == data


def test_atomic_receipt_publish_observes_a_complete_temp_file_beside_an_unchanged_old_file(tmp_path, monkeypatch):
    write, read = file_api()
    path = tmp_path / "receipt.json"
    old = {**receipts.build_receipt("not_run"), "schema_version": 2}
    path.write_text(json.dumps(old), encoding="utf-8")
    replacement = receipts.build_receipt("ok", session="ses_new_identity")
    observed = []
    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        if Path(dst) == path:
            assert Path(src) != path and Path(src).parent == path.parent
            assert read(path) == old
            staged = json.loads(Path(src).read_text(encoding="utf-8"))
            assert staged["schema_version"] == 2 and staged["session"] == "ses_new_identity"
            observed.append(staged)
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    write(path, replacement)
    assert len(observed) == 1, "the destination was not published through one atomic os.replace"
    assert read(path) == observed[0]


def test_interruption_before_atomic_replace_cannot_truncate_the_previous_receipt(tmp_path, monkeypatch):
    write, read = file_api()
    path = tmp_path / "receipt.json"
    old = {**receipts.build_receipt("not_run"), "schema_version": 2}
    path.write_text(json.dumps(old), encoding="utf-8")
    old_bytes = path.read_bytes()
    real_replace = os.replace

    def interrupt(src, dst, *args, **kwargs):
        if Path(dst) == path:
            assert Path(src).parent == path.parent and Path(src) != path
            raise OSError("fixture interruption before publication")
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(OSError, match="fixture interruption"):
        write(path, receipts.build_receipt("ok"))
    assert path.read_bytes() == old_bytes and read(path) == old


def test_absent_receipt_is_none_not_a_fabricated_success(tmp_path):
    _, read = file_api()
    assert read(tmp_path / "absent.json") is None


@pytest.mark.parametrize("bad", ["{", '{"schema_version":2,"outcome":', "human progress\n{broken JSON}"])
def test_corrupt_file_receipt_raises_value_error(tmp_path, bad):
    _, read = file_api()
    path = tmp_path / "receipt.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError):
        read(path)


def test_file_reader_preserves_the_existing_unknown_outcome_compatibility(tmp_path):
    """No new closed enum is invented merely because transport changed."""
    _, read = file_api()
    data = {**receipts.build_receipt("ok"), "schema_version": 2, "outcome": "future_state"}
    path = tmp_path / "future.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert read(path)["outcome"] == "future_state"


@pytest.mark.parametrize("channel", ["explicit parameter", "environment"])
def test_emit_receipt_keeps_file_json_completely_out_of_human_stdout(tmp_path, monkeypatch, capsys, channel):
    path = tmp_path / "receipt.json"
    stream = io.StringIO()
    stream.write("human progress stays human\n")
    kwargs = {"receipt_file": path} if channel == "explicit parameter" else {}
    if channel == "environment":
        monkeypatch.setenv("OC_RECEIPT_FILE", str(path))
    emitted = receipts.emit_receipt("ok", session="ses_file_only", stream=stream, **kwargs)
    assert stream.getvalue() == "human progress stays human\n"
    assert capsys.readouterr().out == ""
    assert path.is_file()
    data = json.loads(path.read_text())
    assert data["schema_version"] == 2 and data["session"] == emitted["session"] == "ses_file_only"


@pytest.mark.parametrize("outcome", ["ok", "failed", "unknown", "not_run", "degraded", "dry_run"])
def test_omitting_receipt_file_preserves_v1_stdout_for_unmigrated_callers(outcome):
    stream = io.StringIO()
    stream.write("human progress\n")
    emitted = receipts.emit_receipt(outcome, stream=stream)
    human, parsed = receipts.split_receipt(stream.getvalue())
    assert human == "human progress\n"
    assert parsed == emitted == receipts.build_receipt(outcome)
    assert parsed["receipt"] == 1 and "schema_version" not in parsed


def call_receipt_cli(args):
    try:
        return receipts._cli(args)
    except SystemExit as exc:
        return exc.code


def test_receipt_cli_accepts_receipt_file_and_emits_no_json_on_stdout(tmp_path, capsys):
    path = tmp_path / "receipt.json"
    assert call_receipt_cli(["emit", "--outcome", "failed", "--checks-failed", "3",
                             "--receipt-file", str(path)]) == 0
    assert capsys.readouterr().out == ""
    data = json.loads(path.read_text())
    assert data["schema_version"] == 2 and data["outcome"] == "failed" and data["checks_failed"] == 3


def test_receipt_cli_without_file_keeps_v1_stdout(capsys):
    assert call_receipt_cli(["emit", "--outcome", "ok", "--session", "ses_legacy"]) == 0
    data = receipts.read_receipt(capsys.readouterr().out)
    assert data["receipt"] == 1 and data["session"] == "ses_legacy" and "schema_version" not in data


def test_bound_launcher_receipt_file_reaches_an_existing_emit_caller_without_new_producer_flags(tmp_path):
    """The public flag must reach old emit_receipt callers without editing out-of-scope units."""
    assert PRELUDE.is_file(), "the shared launcher seam has not been implemented"
    root = tmp_path / "bound"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    manifest_at(root, "published")
    for name in ("oc.sh", "_published_source_prelude.sh", "_oc_wsl_env.sh", "published_source.py", "oc_receipt.py"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (scripts / "oc_w6_receipt_probe.py").write_text(
        "import argparse\n"
        "from oc_receipt import emit_receipt\n"
        "parser = argparse.ArgumentParser()\n"
        'parser.add_argument("--json", action="store_true")\n'
        "args = parser.parse_args()\n"
        'print("human progress after the command")\n'
        'if args.json: emit_receipt("ok", session="ses_existing_emit_caller")\n',
        encoding="utf-8",
    )
    path = tmp_path / "caller receipt.json"
    env = private_env(tmp_path)
    env["OC_PY"] = sys.executable
    done = subprocess.run(["bash", str(scripts / "oc.sh"), "w6_receipt_probe",
                           "--json", "--receipt-file", str(path)],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout == "human progress after the command\n"
    data = json.loads(path.read_text())
    assert data["schema_version"] == 2 and data["session"] == "ses_existing_emit_caller"


def producer_edge(tmp_path, monkeypatch, *, outcome="ok", code=0, **fields):
    """A real child process writes an independent v2 file and misleading stdout."""
    folder = tmp_path / "producer"
    folder.mkdir()
    file_receipt = {**receipts.build_receipt(outcome, **fields), "schema_version": 2}
    stdout_receipt = receipts.build_receipt("ok", session="ses_stdout_decoy",
                                              report={"path": "/wrong/stdout/report.json"})
    data = tmp_path / "producer-data.json"
    calls = tmp_path / "producer-calls.jsonl"
    data.write_text(json.dumps({"file": file_receipt, "stdout": stdout_receipt, "code": code}), encoding="utf-8")
    script = tmp_path / "producer.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        'data = json.loads(pathlib.Path(os.environ["W6_PRODUCER_DATA"]).read_text())\n'
        "args = sys.argv[1:]\n"
        'with open(os.environ["W6_PRODUCER_CALLS"], "a") as log: log.write(json.dumps(args) + "\\n")\n'
        'path = args[args.index("--receipt-file") + 1] if "--receipt-file" in args else next('
        '(arg.split("=", 1)[1] for arg in args if arg.startswith("--receipt-file=")), None)\n'
        "if path:\n"
        "    target = pathlib.Path(path)\n"
        '    temporary = target.with_name(target.name + ".producer-tmp")\n'
        '    temporary.write_text(json.dumps(data["file"]) + "\\n")\n'
        "    os.replace(temporary, target)\n"
        'print("human progress before the decoy")\n'
        'print(json.dumps(data["stdout"]))\n'
        'print("human progress after the decoy")\n'
        'raise SystemExit(data["code"])\n',
        encoding="utf-8",
    )
    for name in ("oc.sh", "oc_seat.sh", "restart_oc_server.sh", "oc_upgrade.sh"):
        (folder / name).write_text(
            f'#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(script))} "$@"\n',
            encoding="utf-8")
    monkeypatch.setenv("W6_PRODUCER_DATA", str(data))
    monkeypatch.setenv("W6_PRODUCER_CALLS", str(calls))
    return folder, calls, file_receipt


def assert_file_channel(calls):
    rows = [json.loads(line) for line in calls.read_text().splitlines()]
    assert len(rows) == 1
    assert "--receipt-file" in rows[0] or any(arg.startswith("--receipt-file=") for arg in rows[0]), rows
    return rows[0]


def test_archive_schedule_reads_the_child_file_receipt_and_preserves_child_exit(tmp_path, monkeypatch, capsys):
    import oc_archive_schedule as archive
    report = tmp_path / "actual report.json"
    folder, calls, _ = producer_edge(tmp_path, monkeypatch, outcome="dry_run", code=18,
                                     report={"path": str(report)})
    monkeypatch.setattr(archive, "LAUNCHER", folder / "oc.sh")
    code, path, last = archive.run_archive(False)
    assert code == 18 and path == report.resolve()
    assert last == "human progress after the decoy"
    assert "human progress after the decoy" in capsys.readouterr().out
    assert_file_channel(calls)


def test_optimizer_uses_the_file_session_not_stdout_guessing(tmp_path, monkeypatch):
    import oc_optimizer as optimizer
    folder, calls, _ = producer_edge(tmp_path, monkeypatch, session="ses_file_winner")
    monkeypatch.setattr(optimizer, "HERE", folder)
    sid, display, code = optimizer.start_seat("quick-sol61-max", "[ap:SOCK01]", None)
    assert (sid, code) == ("ses_file_winner", 0)
    assert "human progress after the decoy" in display
    assert_file_channel(calls)


def test_restart_projects_file_outcome_without_running_a_restart_or_a_popup(tmp_path, monkeypatch, capsys):
    import oc_restart as restart
    folder, calls, _ = producer_edge(tmp_path, monkeypatch, outcome="degraded")
    monkeypatch.setattr(restart, "HERE", folder)
    monkeypatch.setattr(restart, "oc_status", lambda: (True, {}))
    monkeypatch.setattr(restart.time, "sleep", lambda seconds: None)
    popups = []
    monkeypatch.setattr(restart, "popup", lambda title, text: popups.append((title, text)))
    restart.worker(60)
    assert len(popups) == 1 and "NO WORKFLOWY" in popups[0][0], popups
    assert "human progress after the decoy" in capsys.readouterr().out
    assert_file_channel(calls)


def test_upgrade_watch_reads_checks_failed_from_the_file_receipt(tmp_path, monkeypatch):
    import oc_upgrade_watch as upgrade
    folder, calls, _ = producer_edge(tmp_path, monkeypatch, outcome="failed", code=4, checks_failed=3)
    monkeypatch.setattr(upgrade, "HERE", folder)
    report = upgrade.contract_check("v2.3.1", tmp_path)
    assert report["exit"] == 4 and report["verdict"] == "3 contract check(s) fail"
    assert "human progress after the decoy" in Path(report["output"]).read_text()
    args = assert_file_channel(calls)
    assert "--check" in args and "v2.3.1" in args


@pytest.mark.parametrize("name", [
    "oc_archive_schedule.py", "oc_optimizer.py", "oc_restart.py", "oc_upgrade_watch.py",
])
def test_ops_callers_no_longer_import_or_call_split_receipt(name):
    tree = ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))
    imports = [alias.name for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
               and node.module == "oc_receipt" for alias in node.names]
    calls = [node.func for node in ast.walk(tree) if isinstance(node, ast.Call)]
    assert "split_receipt" not in imports
    assert not any(isinstance(call, ast.Attribute) and call.attr == "split_receipt" or
                   isinstance(call, ast.Name) and call.id == "split_receipt" for call in calls)
