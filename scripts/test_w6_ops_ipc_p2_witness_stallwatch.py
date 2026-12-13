"""Immutable W6O-P2 acceptance tests for Part B §§B1–B6.

Real Linux child identities, zombie state, CLI parsing, files and shell argv are
used below. PID reuse is modeled by changing the recorded start tick while the
same numeric PID is alive. No real service is started, stopped or signaled.
"""
from __future__ import annotations

import ast
import inspect
import json
import os
from pathlib import Path
import re
import runpy
import shlex
import shutil
import subprocess
import sys
import time

import pytest

import proc_witness as witness
from test_w6_ops_ipc_p1_prelude import (
    PRELUDE, ROOT, SCRIPTS, manifest_at, nul_args, private_env, stage_shell,
)


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPTS / "proc_witness.py"), *map(str, args)],
                          capture_output=True, text=True, timeout=30)


def register(path: Path, pid: int) -> dict:
    done = cli("write", "--file", str(path), "--service", "payload-proxy", "--pid", str(pid),
               "--port", "4097", "--commit", "a" * 40, "--mode", "published")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert path.is_file(), "proc_witness write did not create its service-runtime registration"
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name,signature", [
    ("boot_id", "def boot_id() -> str | None: pass"),
    ("proc_witness", "def proc_witness(pid: int, *, include_boot_id: bool = True) -> dict | None: pass"),
    ("witness_matches",
     "def witness_matches(recorded: dict | None, *, current_boot_id: str | None = None) -> bool | None: pass"),
])
def test_existing_live_caller_python_signatures_remain_verbatim(name, signature):
    expected = ast.parse(signature).body[0]
    actual = ast.parse(inspect.getsource(getattr(witness, name))).body[0]
    assert ast.dump(actual.args) == ast.dump(expected.args)
    assert ast.dump(actual.returns) == ast.dump(expected.returns)


@pytest.mark.parametrize("comm", ["worker", "worker with spaces", "foo (bar) baz", "foo ) (bar)) baz"])
def test_existing_python_witness_preserves_safe_comm_parsing(monkeypatch, comm):
    fields = ["S"] + ["0"] * 18 + ["987654321"] + ["0"] * 8
    monkeypatch.setattr(witness, "_read_stat", lambda pid: f"{pid} ({comm}) {' '.join(fields)}\n")
    assert witness.proc_witness(4242, include_boot_id=False) == {
        "pid": 4242, "start_ticks": 987654321, "state": "S", "boot_id": None,
    }


def test_cli_write_and_verify_round_trip_a_real_live_identity(tmp_path):
    path = tmp_path / "proxy.registration.json"
    rec = register(path, os.getpid())
    current = witness.proc_witness(os.getpid())
    assert current is not None
    assert rec["schema"] == "service-runtime/1"
    assert rec["service"] == "payload-proxy" and rec["port"] == 4097
    assert rec["commit"] == "a" * 40 and rec["mode"] == "published"
    for key in ("pid", "start_ticks", "boot_id"):
        assert rec[key] == current[key]
    assert isinstance(rec["started_at"], (int, float))
    done = cli("verify", "--file", str(path), "--json")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert isinstance(json.loads(done.stdout), dict)


@pytest.mark.parametrize("damage", ["reused PID", "different boot"])
def test_cli_verify_rejects_a_live_pid_with_a_different_identity(tmp_path, damage):
    path = tmp_path / "proxy.registration.json"
    rec = register(path, os.getpid())
    if damage == "reused PID":
        rec["start_ticks"] += 1
    else:
        rec["boot_id"] = "a different boot"
    path.write_text(json.dumps(rec), encoding="utf-8")
    done = cli("verify", "--file", str(path), "--json")
    assert done.returncode == 1, (done.stdout, done.stderr)


@pytest.mark.parametrize("present,expected", [(False, 1), (True, 2)],
                         ids=["missing registration", "corrupt registration"])
def test_cli_verify_distinguishes_missing_from_corrupt_registration(tmp_path, present, expected):
    path = tmp_path / "proxy.registration.json"
    if present:
        path.write_text("{broken JSON", encoding="utf-8")
    done = cli("verify", "--file", str(path), "--json")
    assert done.returncode == expected, (done.stdout, done.stderr)


def test_cli_write_publishes_one_complete_registration_with_same_directory_replace(tmp_path, monkeypatch):
    path = tmp_path / "proxy.registration.json"
    old = {"schema": "service-runtime/1", "previous": "complete old registration"}
    path.write_text(json.dumps(old), encoding="utf-8")
    replacements = []
    real_replace = os.replace

    def replace(src, dst, *args, **kwargs):
        if Path(dst) == path:
            assert Path(src) != path and Path(src).parent == path.parent
            assert json.loads(path.read_text()) == old
            staged = json.loads(Path(src).read_text())
            assert staged["schema"] == "service-runtime/1" and staged["pid"] == os.getpid()
            replacements.append(staged)
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(sys, "argv", [
        str(SCRIPTS / "proc_witness.py"), "write", "--file", str(path),
        "--service", "payload-proxy", "--pid", str(os.getpid()),
        "--commit", "a" * 40, "--mode", "published",
    ])
    try:
        runpy.run_path(str(SCRIPTS / "proc_witness.py"), run_name="__main__")
    except SystemExit as exc:
        assert exc.code in (None, 0)
    assert len(replacements) == 1, "the CLI did not atomically replace the registration file"
    assert json.loads(path.read_text()) == replacements[0]


@pytest.fixture
def named_child():
    code = (
        "import ctypes, sys\n"
        'assert ctypes.CDLL(None).prctl(15, b"w6 (a) b) c", 0, 0, 0) == 0\n'
        'print("ready", flush=True)\n'
        "sys.stdin.buffer.read()\n"
    )
    child = subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert child.stdout.readline().strip() == "ready"
        yield child
    finally:
        if child.stdin and not child.stdin.closed:
            child.stdin.close()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)
        child.stdout.close()
        child.stderr.close()


@pytest.mark.exclusive
def test_cli_pid_cpu_parses_a_real_comm_with_spaces_and_parentheses(named_child):
    pid = named_child.pid
    assert "(w6 (a) b) c)" in Path(f"/proc/{pid}/stat").read_text()
    done = cli("pid-cpu", "--pid", str(pid), "--sample-ms", "20", "--json")
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.strip(), "pid-cpu emitted no structured sample"
    data = json.loads(done.stdout)
    assert {"pid", "alive", "state", "cpu_pct", "rss_bytes", "start_ticks", "boot_id"} <= data.keys()
    current = witness.proc_witness(pid)
    assert data["pid"] == pid and data["alive"] is True
    assert data["state"] not in {"Z", "X"}
    assert data["start_ticks"] == current["start_ticks"] and data["boot_id"] == current["boot_id"]
    assert isinstance(data["cpu_pct"], (int, float)) and data["cpu_pct"] >= 0
    assert type(data["rss_bytes"]) is int and data["rss_bytes"] > 0


@pytest.mark.exclusive
def test_cli_verification_rejects_a_real_unreaped_zombie(tmp_path, named_child):
    path = tmp_path / "proxy.registration.json"
    register(path, named_child.pid)
    named_child.stdin.close()
    # WNOWAIT observes exit without reaping, so the kernel really exposes state Z.
    os.waitid(os.P_PID, named_child.pid, os.WEXITED | os.WNOWAIT)
    assert Path(f"/proc/{named_child.pid}/stat").read_text().rpartition(")")[2].split()[0] == "Z"
    assert cli("verify", "--file", str(path), "--json").returncode == 1
    sample = cli("pid-cpu", "--pid", str(named_child.pid), "--sample-ms", "20", "--json")
    assert sample.stdout.strip(), "pid-cpu must describe the dead identity rather than invent live counters"
    data = json.loads(sample.stdout)
    assert data["pid"] == named_child.pid and data["alive"] is False


@pytest.mark.parametrize("relative", ["proxy/oc_payload_proxy.sh", "transcription-pane/start.sh"])
def test_service_wrappers_source_the_shared_prelude(relative):
    text = (ROOT / relative).read_text(encoding="utf-8")
    found = re.search(r"(?m)^\s*(?:source|\.)\s+[^\n]*_published_source_prelude\.sh", text)
    assert found is not None, f"{relative} still owns its published-source prelude"
    before = text[:found.start()]
    assert relative in before and "OPC_PRELUDE_SCRIPT=" in before
    assert "OPC_PRELUDE_REFRESH=" in before and "OPC_PRELUDE_SKIP=" in before


@pytest.mark.parametrize("relative,expected", [
    ("proxy/oc_payload_proxy.sh", ["--refresh", "proxy/oc_payload_proxy.sh", "--", "restart"]),
    ("transcription-pane/start.sh", [
        "--refresh", "--refresh-repo", "workflowy-nexus-mcp-tools",
        "transcription-pane/start.sh", "--", "restart",
    ]),
])
def test_service_refresh_handoffs_preserve_both_repository_policies(tmp_path, relative, expected):
    _, target, env, route, _ = stage_shell(tmp_path, relative)
    done = subprocess.run(["bash", str(target), "restart"], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert done.returncode == 73, (done.stdout, done.stderr)
    assert nul_args(route) == expected


@pytest.mark.parametrize("relative,registration,pid_name,state_name", [
    ("proxy/oc_payload_proxy.sh", "proxy.registration.json", "proxy.pid", "opencode-payload-proxy"),
    ("transcription-pane/start.sh", "pane.registration.json", "transcription-pane.pid", "opencode-companion"),
])
def test_service_status_verifies_registration_instead_of_trusting_a_reused_pid_file(
    tmp_path, relative, registration, pid_name, state_name,
):
    assert PRELUDE.is_file(), "the shared shell prelude has not been implemented"
    root, target, env, _, _ = stage_shell(tmp_path, relative, mode="published", bound=True)
    shutil.copyfile(SCRIPTS / "proc_witness.py", root / "scripts/proc_witness.py")
    env["PATH"] = "/usr/bin:/bin"
    env["OC_PY"] = sys.executable
    state = Path(env["HOME"]) / ".local/state" / state_name
    state.mkdir(parents=True)
    rec = {
        **witness.proc_witness(os.getpid()), "schema": "service-runtime/1",
        "service": "payload-proxy" if relative.startswith("proxy") else "manager-app",
        "mode": "published", "commit": "a" * 40, "started_at": 1.0,
        "port": 4097 if relative.startswith("proxy") else 9911,
    }
    rec["start_ticks"] += 1
    (state / registration).write_text(json.dumps(rec), encoding="utf-8")
    pid_file = state / pid_name
    pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
    # A read-only port probe can run, but it cannot touch a real listener.
    bin_dir = tmp_path / "status-bin"
    bin_dir.mkdir()
    (bin_dir / "ss").write_text("#!/bin/bash\nexit 0\n", encoding="utf-8")
    (bin_dir / "ss").chmod(0o755)
    env["PATH"] = f"{bin_dir}:/usr/bin:/bin"
    done = subprocess.run(["bash", "-x", str(target), "status"], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=20)
    assert re.search(r"proc_witness\.py[^\n]*verify[^\n]*--file", done.stderr), done.stderr
    assert registration in done.stderr
    assert not re.search(rf"^(?:already )?running \(pid {os.getpid()}\)", done.stdout, re.I | re.M), done.stdout
    assert pid_file.read_text() == f"{os.getpid()}\n"


def executable(path: Path, text: str):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def test_wake_consumes_real_json_shapes_without_text_scrapers_or_receipt_files(tmp_path):
    root = tmp_path / "tree"
    here = root / "scripts/stallwatch"
    here.mkdir(parents=True)
    (here / "wake.sh").write_bytes((SCRIPTS / "stallwatch/wake.sh").read_bytes())
    sid = "ses_w6structured123"
    now = int(time.time())
    calls = tmp_path / "calls.jsonl"
    data = tmp_path / "data"
    data.mkdir()
    # The models catalog is the one GPT identity rule wake reads: a positive selection needs it.
    (root / "scripts/model_catalog.py").write_bytes((SCRIPTS / "model_catalog.py").read_bytes())
    (root / "config").mkdir()
    (root / "config/models.json").write_bytes((SCRIPTS.parent / "config/models.json").read_bytes())
    page = {"ok": True, "as_of": now, "coverage": {"store": "ok", "opencode": "ok"}, "stale": [],
            "data": None, "items": [
                {"id": sid, "backend": "opencode", "state": "open", "phase": "running", "kind": "worker",
                 "created": now - 2000, "recency": now - 1200, "title": "Structured session", "turn_live": True,
                 "settled": False, "provider": "openai", "model": {"id": "gpt-6.1-sol", "provider": "openai",
                                                                   "variant": "high"}, "agent": "build"}],
            "has_more": False, "next_cursor": None, "error": None}
    (data / "page-1.json").write_text(json.dumps(page), encoding="utf-8")
    turns = {"ok": True, "as_of": now, "coverage": {"store": "ok", "opencode": "ok"}, "stale": [],
             "data": {"session": sid, "copy": "live"}, "items": [
                 {"address": f"turn:{sid}@msg_1", "message_id": "msg_1", "role": "assistant", "ts": now - 1200,
                  "preview": "done", "tool_count": 1,
                  "tool_states": [{"name": "structured_tool", "state": "completed"}]}],
             "has_more": False, "next_cursor": None, "error": None}
    (data / "turns.json").write_text(json.dumps(turns), encoding="utf-8")
    feed = tmp_path / "feed.py"
    feed.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['TEST_CALLS'], 'a') as log: log.write(json.dumps(args) + '\\n')\n"
        "assert '--json' in args and '--receipt-file' not in args, args\n"
        "data = pathlib.Path(os.environ['TEST_DATA'])\n"
        "assert args[:2] in (['room', 'sessions'], ['room', 'turns']), args\n"
        "if args[:2] == ['room', 'sessions']:\n"
        "    name = 'page-1.json'\n"
        "    if '--cursor' in args: name = 'page-' + args[args.index('--cursor') + 1] + '.json'\n"
        "else:\n"
        "    name = 'turns.json'\n"
        "print((data / name).read_text())\n",
        encoding="utf-8",
    )
    executable(root / "scripts/oc.sh",
               f'#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(feed))} "$@"\n')
    bin_dir = tmp_path / "bin"
    executable(bin_dir / "curl", '#!/bin/bash\nprintf \'%s\\n\' '
               '\'{"observation":{"worker_state":"running","coverage":"ok","proxy_pid":42}}\'\n')
    for name in ("grep", "awk"):
        executable(bin_dir / name, '#!/bin/bash\nprintf "%s\\n" "$0" >> "$TEST_SCRAPERS"\nexit 91\n')
    env = private_env(tmp_path)
    scrapers = tmp_path / "scrapers"
    env.update(PATH=f"{bin_dir}:/usr/bin:/bin", TEST_CALLS=str(calls), TEST_SCRAPERS=str(scrapers),
               TEST_DATA=str(data), STALLWATCH_DIR=str(tmp_path / "load"))
    done = subprocess.run(["bash", str(here / "wake.sh")], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, (done.stdout, done.stderr)
    asked = [json.loads(line) for line in calls.read_text().splitlines()]
    assert all("--json" in args and "--receipt-file" not in args for args in asked), asked
    sessions = [args for args in asked if args[:2] == ["room", "sessions"]]
    assert sessions and all("--running" in args and "--backend" in args and "--provider" in args
                            and "opencode" in args and "openai" in args for args in sessions), asked
    assert any(args[:2] == ["room", "turns"] and sid in args for args in asked), asked
    assert not any(args and args[0] in ("view", "peek") for args in asked), asked
    assert not scrapers.exists(), "wake still invokes grep or awk on CLI output"
    assert sid in done.stdout and "structured_tool [completed]" in done.stdout, done.stdout
    assert "<<< STALL SIGNATURE" in done.stdout and "RUNNING 1 OpenCode GPT sessions" in done.stdout, done.stdout


def test_load_recorder_routes_mainpid_to_pid_cpu_instead_of_pgrep_or_raw_stat_awk(tmp_path):
    root = tmp_path / "tree"
    here = root / "scripts/stallwatch"
    here.mkdir(parents=True)
    shutil.copyfile(SCRIPTS / "stallwatch/load_recorder.sh", here / "load_recorder.sh")
    calls = tmp_path / "calls"
    bin_dir = tmp_path / "bin"
    executable(bin_dir / "systemctl",
               '#!/bin/bash\nprintf "systemctl %s\\n" "$*" >> "$TEST_CALLS"\n'
               f'case " $* " in *" --value "*) echo {os.getpid()} ;; *) echo MainPID={os.getpid()} ;; esac\n')
    executable(bin_dir / "pgrep", "#!/bin/bash\nexit 0\n")
    executable(bin_dir / "opencode",
               '#!/bin/bash\ncase "$*" in *location*) echo "[]" ;; *) echo \'{"healthy":true}\' ;; esac\n')
    executable(root / "scripts/proc_witness.py",
               "import json, os, sys\n"
               'with open(os.environ["TEST_CALLS"], "a") as log: log.write("proc_witness " + " ".join(sys.argv[1:]) + "\\n")\n'
               'assert sys.argv[1] == "pid-cpu"\n'
               'pid = int(sys.argv[sys.argv.index("--pid") + 1])\n'
               'print(json.dumps({"pid": pid, "alive": True, "state": "S", "cpu_pct": 37.5, '
               '"rss_bytes": 123456768, "start_ticks": 999, "boot_id": "test boot"}))\n')
    env = private_env(tmp_path)
    env.update(PATH=f"{bin_dir}:/usr/bin:/bin", TEST_CALLS=str(calls),
               STALLWATCH_DIR=str(tmp_path / "load"))
    done = subprocess.run(["bash", str(here / "load_recorder.sh"), "--once"], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert calls.exists(), "load_recorder never asked systemctl or proc_witness"
    lines = calls.read_text().splitlines()
    assert any(line.startswith("systemctl ") and "show" in line and "MainPID" in line for line in lines), lines
    assert any(f"pid-cpu --pid {os.getpid()}" in line or
               (line.startswith("proc_witness ") and "pid-cpu" in line
                and f"--pid {os.getpid()}" in line) for line in lines), lines
    assert str(os.getpid()) in done.stdout and "not running" not in done.stdout
