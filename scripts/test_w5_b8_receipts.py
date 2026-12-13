"""W5-B.8 acceptance tests: process-local receipt transport.

The launcher pairs a caller-owned destination with the PID of the process it execs as
OC_RECEIPT_FILE/OC_RECEIPT_PID, and unsets both when the flag is omitted. emit_receipt
honours the ambient destination only for the process named by OC_RECEIPT_PID, so a direct
Python grandchild (oc_quick -> oc_launch, before the outer emit) keeps its v1 stdout and
never overwrites the parent's receipt. No live host, daemon or engine is touched: launcher
tests run in a private published-source tree with stub producers.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

import oc_receipt as receipts
from test_w6_ops_ipc_p1_prelude import SCRIPTS, private_env


@pytest.fixture(autouse=True)
def no_inherited_receipt_env(monkeypatch):
    monkeypatch.delenv("OC_RECEIPT_FILE", raising=False)
    monkeypatch.delenv("OC_RECEIPT_PID", raising=False)


def test_matching_pid_pairs_this_process_with_the_ambient_destination(tmp_path, monkeypatch, capsys):
    path = tmp_path / "paired.json"
    monkeypatch.setenv("OC_RECEIPT_FILE", str(path))
    monkeypatch.setenv("OC_RECEIPT_PID", str(os.getpid()))
    assert receipts._env_receipt_file() == str(path)
    emitted = receipts.emit_receipt("ok", session="ses_paired")
    assert capsys.readouterr().out == ""
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2
    assert data["session"] == emitted["session"] == "ses_paired"


def test_foreign_pid_leaves_the_ambient_destination_to_its_owner(tmp_path, monkeypatch, capsys):
    path = tmp_path / "parent.json"
    monkeypatch.setenv("OC_RECEIPT_FILE", str(path))
    monkeypatch.setenv("OC_RECEIPT_PID", str(os.getpid() + 1))
    assert receipts._env_receipt_file() is None
    emitted = receipts.emit_receipt("ok", session="ses_child")
    assert not path.exists()
    human, parsed = receipts.split_receipt(capsys.readouterr().out)
    assert human == ""
    assert parsed == emitted
    assert parsed["session"] == "ses_child" and "schema_version" not in parsed


def test_unset_pid_keeps_the_direct_monkeypatch_destination(tmp_path, monkeypatch, capsys):
    path = tmp_path / "direct.json"
    monkeypatch.setenv("OC_RECEIPT_FILE", str(path))
    assert receipts._env_receipt_file() == str(path)
    receipts.emit_receipt("ok", session="ses_direct")
    assert capsys.readouterr().out == ""
    assert json.loads(path.read_text(encoding="utf-8"))["session"] == "ses_direct"


def test_empty_ambient_destination_is_not_a_file_request(monkeypatch, capsys):
    monkeypatch.setenv("OC_RECEIPT_FILE", "")
    monkeypatch.setenv("OC_RECEIPT_PID", str(os.getpid()))
    assert receipts._env_receipt_file() is None
    emitted = receipts.emit_receipt("ok")
    _, parsed = receipts.split_receipt(capsys.readouterr().out)
    assert parsed == emitted


@pytest.mark.parametrize("ambient_pid", ["matching", "foreign"])
def test_explicit_destination_always_wins_over_the_ambient_pair(tmp_path, monkeypatch, ambient_pid):
    ambient = tmp_path / "ambient.json"
    explicit = tmp_path / "explicit.json"
    ambient.write_text("untouched\n", encoding="utf-8")
    monkeypatch.setenv("OC_RECEIPT_FILE", str(ambient))
    monkeypatch.setenv("OC_RECEIPT_PID",
                       str(os.getpid()) if ambient_pid == "matching" else "1")
    emitted = receipts.emit_receipt("ok", session="ses_explicit", receipt_file=explicit)
    assert json.loads(explicit.read_text(encoding="utf-8"))["session"] == emitted["session"] == "ses_explicit"
    assert ambient.read_text(encoding="utf-8") == "untouched\n"


def test_destination_is_resolved_per_call_never_captured(tmp_path, monkeypatch):
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    monkeypatch.setenv("OC_RECEIPT_FILE", str(first))
    monkeypatch.setenv("OC_RECEIPT_PID", str(os.getpid()))
    assert receipts._env_receipt_file() == str(first)
    monkeypatch.setenv("OC_RECEIPT_FILE", str(second))
    assert receipts._env_receipt_file() == str(second)
    monkeypatch.delenv("OC_RECEIPT_PID")
    assert receipts._env_receipt_file() == str(second)
    monkeypatch.delenv("OC_RECEIPT_FILE")
    assert receipts._env_receipt_file() is None


NO_IMPORT_MUTATION = """\
import json, os
import oc_receipt
expected = {os.environ["W5B8_AMBIENT_PATH"], os.environ["W5B8_AMBIENT_PID"]}
print(json.dumps({
    "file": os.environ.get("OC_RECEIPT_FILE"),
    "pid": os.environ.get("OC_RECEIPT_PID"),
    "captured": sorted(name for name, value in vars(oc_receipt).items()
                       if isinstance(value, str) and value in expected),
}))
"""


def test_import_neither_mutates_the_environment_nor_captures_the_destination(tmp_path):
    path = str(tmp_path / "ambient.json")
    pid = "424242"
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env.update(PYTHONPATH=str(SCRIPTS), OC_RECEIPT_FILE=path, OC_RECEIPT_PID=pid,
               W5B8_AMBIENT_PATH=path, W5B8_AMBIENT_PID=pid)
    done = subprocess.run([sys.executable, "-c", NO_IMPORT_MUTATION], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"file": path, "pid": pid, "captured": []}
    assert not Path(path).exists()


CHILD_SCRIPT = """\
from oc_receipt import emit_receipt
emit_receipt("ok", session="ses_direct_child")
"""

PARENT_SCRIPT = """\
import json, os, subprocess, sys
from oc_receipt import emit_receipt
os.environ["OC_RECEIPT_PID"] = str(os.getpid())
child = subprocess.run([sys.executable, os.environ["W5B8_CHILD"]], capture_output=True, text=True)
with open(os.environ["W5B8_SNAPSHOT"], "w", encoding="utf-8") as out:
    out.write(open(os.environ["OC_RECEIPT_FILE"], encoding="utf-8").read())
emit_receipt("ok", session="ses_outer_parent")
print(json.dumps({"child_stdout": child.stdout, "child_code": child.returncode}))
"""


def test_direct_python_grandchild_keeps_stdout_and_never_hijacks_the_parent_destination(tmp_path):
    dest = tmp_path / "parent.json"
    dest.write_text("previous receipt\n", encoding="utf-8")
    child = tmp_path / "child.py"
    child.write_text(CHILD_SCRIPT, encoding="utf-8")
    parent = tmp_path / "parent.py"
    parent.write_text(PARENT_SCRIPT, encoding="utf-8")
    snapshot = tmp_path / "snapshot.txt"
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("OC_RECEIPT_") and key != "PYTHONPATH"}
    env.update(PYTHONPATH=str(SCRIPTS), W5B8_CHILD=str(child),
               W5B8_SNAPSHOT=str(snapshot), OC_RECEIPT_FILE=str(dest))
    done = subprocess.run([sys.executable, str(parent)], env=env,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    report = json.loads(done.stdout)
    assert report["child_code"] == 0
    human, parsed = receipts.split_receipt(report["child_stdout"])
    assert human == ""
    assert parsed is not None and parsed["session"] == "ses_direct_child"
    assert "schema_version" not in parsed
    assert snapshot.read_text(encoding="utf-8") == "previous receipt\n"
    published = json.loads(dest.read_text(encoding="utf-8"))
    assert published["schema_version"] == 2 and published["session"] == "ses_outer_parent"
    assert receipts.read_receipt(done.stdout) is None


PROBE = """\
import json, os, sys
info = {
    "pid": os.getpid(),
    "receipt_file": os.environ.get("OC_RECEIPT_FILE"),
    "receipt_pid": os.environ.get("OC_RECEIPT_PID"),
    "argv": sys.argv[1:],
}
target = os.environ.get("W5B8_INFO")
if target:
    with open(target, "w", encoding="utf-8") as out:
        json.dump(info, out)
if os.environ.get("W5B8_EMIT") == "1":
    from oc_receipt import emit_receipt
    emit_receipt("ok", session="ses_launcher_probe")
if os.environ.get("W5B8_EXIT"):
    raise SystemExit(int(os.environ["W5B8_EXIT"]))
"""

LAUNCHER_CASES = [
    ("oc.sh", ["w5b8_probe"]),
    ("oc_seat.sh", ["list"]),
    ("restart_oc_server.sh", ["--check"]),
]


def launcher_tree(tmp_path):
    """A private published-source tree whose producers are probes, never live commands."""
    root = tmp_path / "tree"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    for name in ("oc.sh", "oc_seat.sh", "restart_oc_server.sh",
                 "_published_source_prelude.sh", "_oc_wsl_env.sh", "_oc_cli_run.py", "oc_receipt.py"):
        shutil.copyfile(SCRIPTS / name, scripts / name)
    (scripts / "source_entry.sh").write_text(
        "#!/bin/bash\n"
        'if [ "${1:-}" = "--read-mode" ]; then printf "%s\\n" published; exit 0; fi\n'
        "exit 73\n",
        encoding="utf-8",
    )
    for name in ("oc_w5b8_probe.py", "oc_seat.py", "opencode_server.py"):
        (scripts / name).write_text(PROBE, encoding="utf-8")
    return root


def launcher_env(tmp_path):
    env = private_env(tmp_path)
    env["OC_PY"] = sys.executable
    return env


@pytest.mark.parametrize("launcher,args", LAUNCHER_CASES)
@pytest.mark.parametrize("flag_form", ["space", "equals"])
def test_launcher_pairs_the_destination_with_the_process_it_execs(tmp_path, launcher, args, flag_form):
    root = launcher_tree(tmp_path)
    path = tmp_path / "launcher receipt.json"
    info = tmp_path / "info.json"
    env = launcher_env(tmp_path)
    env.update(W5B8_INFO=str(info), W5B8_EMIT="1")
    flag = ["--receipt-file", str(path)] if flag_form == "space" else [f"--receipt-file={path}"]
    done = subprocess.run(["bash", str(root / "scripts" / launcher), *args, *flag],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (done.stdout, done.stderr)
    record = json.loads(info.read_text(encoding="utf-8"))
    assert record["receipt_file"] == str(path)
    assert record["receipt_pid"] == str(record["pid"])
    assert "--receipt-file" not in record["argv"]
    assert not any(arg.startswith("--receipt-file=") for arg in record["argv"])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2 and data["session"] == "ses_launcher_probe"
    assert done.stdout == ""


@pytest.mark.parametrize("launcher,args", LAUNCHER_CASES)
def test_launcher_without_the_flag_unsets_an_inherited_destination(tmp_path, launcher, args):
    root = launcher_tree(tmp_path)
    info = tmp_path / "info.json"
    inherited = tmp_path / "outer receipt.json"
    env = launcher_env(tmp_path)
    env.update(W5B8_INFO=str(info), OC_RECEIPT_FILE=str(inherited), OC_RECEIPT_PID="1")
    done = subprocess.run(["bash", str(root / "scripts" / launcher), *args],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (done.stdout, done.stderr)
    record = json.loads(info.read_text(encoding="utf-8"))
    assert record["receipt_file"] is None
    assert record["receipt_pid"] is None
    assert not inherited.exists()


def test_oc_sh_missing_venv_branch_pairs_the_subshell_that_becomes_python(tmp_path):
    root = launcher_tree(tmp_path)
    path = tmp_path / "missing venv receipt.json"
    info = tmp_path / "info.json"
    bindir = tmp_path / "minimal-bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    env = private_env(tmp_path)   # no OC_PY and a private HOME without the companion venv
    assert "OC_PY" not in env
    assert not (Path(env["HOME"]) / ".local/share/opencode-companion/venv").exists()
    # A non-zero producer exit proves the child-process branch ran and its exit code was preserved:
    # only that branch prints the venv repair line. The receipt must still be paired and published.
    env.update(PATH=f"{bindir}:/usr/bin:/bin", W5B8_INFO=str(info), W5B8_EMIT="1", W5B8_EXIT="37")
    done = subprocess.run(["bash", str(root / "scripts" / "oc.sh"), "w5b8_probe",
                           "--receipt-file", str(path)],
                          env=env, cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 37, (done.stdout, done.stderr)
    assert "companion venv is not built" in done.stderr
    record = json.loads(info.read_text(encoding="utf-8"))
    assert record["receipt_file"] == str(path)
    assert record["receipt_pid"] == str(record["pid"])
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"] == 2 and data["session"] == "ses_launcher_probe"
