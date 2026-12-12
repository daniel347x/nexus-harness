"""W6-Ops-IPC Chain 1 r1: real-boundary regression tests for WO-1..WO-6.

Every seam below is the committed production bytes executed at a real boundary: an
isolated real Git harness for the published-source route, real `source_entry.sh
--read-mode` reads, a real `service.json` registration, real /proc reads through the
shared witness, and a real `wake.sh` run with poisoned text tools. No live service is
started, stopped or signaled, and nothing touches $HOME or the live runtime store.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

import pytest

import oc_engine
import proc_witness
from test_published_source_fixture import (
    build_published_source_harness,
    write_bound_snapshot_manifest,
)
from test_w6_ops_ipc_p1_prelude import SCRIPTS, private_env


ROOT = SCRIPTS.parent
MISSING = object()


def _run(argv, *, cwd, env, timeout=120):
    return subprocess.run([str(item) for item in argv], cwd=str(cwd), env=env,
                          capture_output=True, text=True, timeout=timeout)


def _executable(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


def _json_lines(text: str) -> list[dict]:
    objects = []
    for line in text.splitlines():
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            objects.append(value)
    return objects


def _last_json(text: str) -> dict:
    objects = _json_lines(text)
    assert objects, f"no JSON object in stdout: {text!r}"
    return objects[-1]


def _inside(path: str | Path, root: Path) -> bool:
    return str(path).startswith(str(root) + os.sep)


# ---------------------------------------------------------------- WO-1: shared prelude

def _prelude_header(relative: str) -> str:
    """The exact declared prelude header of one real production launcher, through its closing fi."""
    text = (ROOT / relative).read_text(encoding="utf-8")
    marker = 'source "$HERE/../scripts/_published_source_prelude.sh"'
    assert marker in text, f"{relative} no longer sources the one shared prelude"
    end = text.index("\nfi\n", text.index(marker)) + len("\nfi\n")
    return text[:end]


def _json_probe() -> str:
    """A JSON-only tail standing in for the launcher body: proves which tree executed it."""
    return (
        "\npython3 -I - \"$HERE\" <<'PY'\n"
        "import json, os, sys\n"
        "print(json.dumps({'file': os.path.realpath(sys.argv[1]),\n"
        "                  'entered': os.environ.get('OPC_SOURCE_ENTERED_ROOT'),\n"
        "                  'nexus': os.environ.get('OPC_TARGET_NEXUS_COMMIT')}))\n"
        "PY\n"
    )


_LAUNCH_PROBE = (
    "import json, os\n"
    "print(json.dumps({'file': os.path.realpath(__file__),"
    " 'entered': os.environ.get('OPC_SOURCE_ENTERED_ROOT')}))\n"
)

_CHILD_REFRESH_ENGINE = (
    "import json, os, subprocess\n"
    "assert 'OPC_SOURCE_ENTERED_ROOT' not in os.environ\n"
    "root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))\n"
    "child = os.path.join(root, 'proxy', 'oc_payload_proxy.sh')\n"
    "done = subprocess.run(['bash', child, 'restart'], capture_output=True, text=True, timeout=120)\n"
    "print(json.dumps({'child_rc': done.returncode, 'child_out': done.stdout, 'child_err': done.stderr}))\n"
    "raise SystemExit(0 if done.returncode == 0 else 1)\n"
)


def _companion_files(engine_probe: str) -> dict[str, str]:
    return {
        "scripts/_published_source_prelude.sh":
            (SCRIPTS / "_published_source_prelude.sh").read_text(encoding="utf-8"),
        "scripts/oc.sh": (SCRIPTS / "oc.sh").read_text(encoding="utf-8"),
        "scripts/claude_restart.sh": (SCRIPTS / "claude_restart.sh").read_text(encoding="utf-8"),
        "proxy/oc_payload_proxy.sh": _prelude_header("proxy/oc_payload_proxy.sh") + _json_probe(),
        "transcription-pane/start.sh": _prelude_header("transcription-pane/start.sh") + _json_probe(),
        "scripts/_oc_wsl_env.sh": 'export PY="$OC_PY"\n',
        "scripts/oc_engine.py": engine_probe,
        "scripts/service_env.py": "import sys\nsys.exit(0)\n",
        "scripts/claude_headless/__init__.py": "",
        "scripts/claude_headless/restart.py": _LAUNCH_PROBE,
    }


def _harness_env(tmp_path: Path) -> dict:
    env = private_env(tmp_path)
    env["OC_PY"] = sys.executable
    env.pop("OPC_SOURCE_ENTERED_ROOT", None)
    return env


def test_wo1_refreshing_launchers_reenter_snapshot_cleanly_from_checkout(tmp_path):
    harness = build_published_source_harness(tmp_path, extra_companion_files=_companion_files(_LAUNCH_PROBE))
    env = _harness_env(tmp_path)
    target = harness.runtime_root / "opencode-companion" / harness.initial_commit
    cases = [
        ("scripts/oc.sh", ["engine", "restart"], None),
        ("scripts/claude_restart.sh", ["--warm"], None),
        ("proxy/oc_payload_proxy.sh", ["restart"], None),
        ("transcription-pane/start.sh", ["restart"], harness.initial_nexus_commit),
    ]
    for relative, args, nexus_commit in cases:
        done = _run(["bash", harness.primary / relative, *args], cwd=harness.primary, env=env)
        assert done.returncode == 0, (relative, done.stdout, done.stderr)
        assert "fatal: not a git repository" not in (done.stdout + done.stderr), relative
        payload = _last_json(done.stdout)
        assert _inside(payload["file"], target), (relative, payload)
        assert payload["entered"] in (None, ""), (relative, payload)
        if nexus_commit is not None:
            assert payload["nexus"] == nexus_commit, (relative, payload)
        assert (target / ".published-source.json").is_file()


def test_wo1_direct_bound_snapshot_refresh_advances_to_new_origin_main(tmp_path):
    harness = build_published_source_harness(tmp_path, extra_companion_files=_companion_files(_LAUNCH_PROBE))
    env = _harness_env(tmp_path)
    first = _run(["bash", harness.primary / "scripts" / "oc.sh", "engine", "restart"],
                 cwd=harness.primary, env=env)
    assert first.returncode == 0, (first.stdout, first.stderr)
    snapshot = harness.runtime_root / "opencode-companion" / harness.initial_commit
    assert (snapshot / ".published-source.json").is_file()

    v2 = ("import json, os\n"
          "print(json.dumps({'file': os.path.realpath(__file__),"
          " 'entered': os.environ.get('OPC_SOURCE_ENTERED_ROOT'), 'version': 'v2'}))\n")
    advanced = harness.push_remote_only({"scripts/oc_engine.py": v2},
                                        message="chain 1 r1: advance origin/main for the bound snapshot")
    assert advanced != harness.initial_commit

    done = _run(["bash", snapshot / "scripts" / "oc.sh", "engine", "restart"], cwd=snapshot, env=env)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "fatal: not a git repository" not in (done.stdout + done.stderr)
    payload = _last_json(done.stdout)
    new_target = harness.runtime_root / "opencode-companion" / advanced
    assert _inside(payload["file"], new_target), payload
    assert payload.get("version") == "v2", payload
    assert payload["entered"] in (None, ""), payload


def test_wo1_nested_child_refresh_launcher_runs_prelude_normally(tmp_path):
    harness = build_published_source_harness(
        tmp_path, extra_companion_files=_companion_files(_CHILD_REFRESH_ENGINE))
    env = _harness_env(tmp_path)
    first = _run(["bash", harness.primary / "scripts" / "oc.sh", "engine", "restart"],
                 cwd=harness.primary, env=env)
    assert first.returncode == 0, (first.stdout, first.stderr)
    snapshot = harness.runtime_root / "opencode-companion" / harness.initial_commit

    advanced = harness.push_remote_only({"scripts/c1-reflection-marker.txt": "chain 1 r1\n"},
                                        message="chain 1 r1: second commit for the nested launcher proof")
    assert advanced != harness.initial_commit

    done = _run(["bash", snapshot / "scripts" / "oc.sh", "engine", "restart"], cwd=snapshot, env=env)
    assert done.returncode == 0, (done.stdout, done.stderr)
    parent = _last_json(done.stdout)
    assert parent.get("child_rc") == 0, parent
    assert "fatal: not a git repository" not in parent.get("child_err", "")
    child = _last_json(parent.get("child_out", ""))
    assert _inside(child["file"], harness.runtime_root / "opencode-companion" / advanced), child
    assert child["entered"] in (None, ""), child


def test_wo1_direct_refresh_fails_closed_when_checkout_missing_or_not_git(tmp_path):
    tree = tmp_path / "bound"
    scripts = tree / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(SCRIPTS / "source_entry.sh", scripts / "source_entry.sh")
    (scripts / "source_entry.sh").chmod(0o755)
    shutil.copyfile(SCRIPTS / "published_source.py", scripts / "published_source.py")
    not_git = tmp_path / "not-a-repository"
    not_git.mkdir()
    write_bound_snapshot_manifest(tree, checkout=not_git)
    env = private_env(tmp_path)

    argv = ["bash", scripts / "source_entry.sh", "--refresh", "scripts/oc.sh", "--", "engine", "restart"]
    missing_git = _run(argv, cwd=tmp_path, env=env)
    assert missing_git.returncode == 1, (missing_git.stdout, missing_git.stderr)
    assert "cannot resolve canonical Git repository" in missing_git.stderr

    (tree / ".published-source.json").write_text("{broken JSON", encoding="utf-8")
    corrupt = _run(argv, cwd=tmp_path, env=env)
    assert corrupt.returncode == 1, (corrupt.stdout, corrupt.stderr)
    assert "cannot resolve canonical Git repository" in corrupt.stderr


# ---------------------------------------------------------------- WO-2: --read-mode

def _manifest_data(root: Path) -> dict:
    return {
        "schema": 1,
        "repository": "opencode-companion",
        "remote": "origin",
        "branch": "main",
        "commit": "a" * 40,
        "tree": "b" * 40,
        "root": str(root.resolve()),
        "checkout": str((root.parent / "checkout").resolve()),
    }


def _read_mode_tree(tmp_path: Path, *, with_python: bool) -> Path:
    tree = tmp_path / "read-mode"
    scripts = tree / "scripts"
    scripts.mkdir(parents=True)
    shutil.copyfile(SCRIPTS / "source_entry.sh", scripts / "source_entry.sh")
    (scripts / "source_entry.sh").chmod(0o755)
    if with_python:
        shutil.copyfile(SCRIPTS / "published_source.py", scripts / "published_source.py")
    return tree


def _read_mode(tree: Path, env: dict, tmp_path: Path) -> subprocess.CompletedProcess:
    return _run(["bash", tree / "scripts" / "source_entry.sh", "--read-mode"], cwd=tmp_path, env=env)


@pytest.mark.parametrize("case,expected", [
    ("absent", "checkout_local"),
    ("published", "published"),
    ("legacy schema one", "published"),
    ("checkout local", "checkout_local"),
])
def test_wo2_read_mode_valid_manifests_without_python_beside_them(tmp_path, case, expected):
    """No `published_source.py` beside the seam: only the pure-Bash fast path can answer exit 0."""
    tree = _read_mode_tree(tmp_path, with_python=False)
    manifest = tree / ".published-source.json"
    if case != "absent":
        data = _manifest_data(tree)
        if case == "published":
            data["mode"] = "published"
        elif case == "checkout local":
            data["mode"] = "checkout_local"
        manifest.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    done = _read_mode(tree, private_env(tmp_path), tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.strip() == expected
    assert "cannot load published_source" not in done.stderr


def test_wo2_read_mode_valid_manifests_zero_python_startup_and_fail_closed_on_invalid(tmp_path):
    """A valid non-canonical manifest takes the validated Python read; every invalid one exits 2."""
    tree = _read_mode_tree(tmp_path, with_python=False)
    shutil.copyfile(SCRIPTS / "published_source.py", tree / "scripts" / "published_source.py")
    env = private_env(tmp_path)
    data = _manifest_data(tree)
    data.update({"mode": "published", "extra": True})
    (tree / ".published-source.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    done = _read_mode(tree, env, tmp_path)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert done.stdout.strip() == "published"

    for case in ("corrupt json", "empty file", "wrong schema", "bool schema", "int mode", "null mode",
                 "bool mode", "list mode", "dict mode", "empty mode", "bogus mode"):
        data = _manifest_data(tree)
        if case == "corrupt json":
            text = "{not json"
        elif case == "empty file":
            text = ""
        else:
            if case == "wrong schema":
                data["schema"] = 999
            elif case == "bool schema":
                data["schema"] = True
            elif case == "int mode":
                data["mode"] = 123
            elif case == "null mode":
                data["mode"] = None
            elif case == "bool mode":
                data["mode"] = True
            elif case == "list mode":
                data["mode"] = ["published"]
            elif case == "dict mode":
                data["mode"] = {"v": "published"}
            elif case == "empty mode":
                data["mode"] = ""
            else:
                data["mode"] = "bogus"
            text = json.dumps(data, indent=2) + "\n"
        (tree / ".published-source.json").write_text(text, encoding="utf-8")
        done = _read_mode(tree, env, tmp_path)
        assert done.returncode == 2, (case, done.stdout, done.stderr)
        assert done.stdout.strip() == "", (case, done.stdout)
        assert done.stderr.strip(), case


# ---------------------------------------------------------------- WO-3: load recorder

def _load_recorder_tree(tmp_path: Path) -> tuple[Path, Path, Path, dict]:
    tree = tmp_path / "tree"
    here = tree / "scripts" / "stallwatch"
    here.mkdir(parents=True)
    shutil.copyfile(SCRIPTS / "stallwatch" / "load_recorder.sh", here / "load_recorder.sh")
    shutil.copyfile(SCRIPTS / "proc_witness.py", tree / "scripts" / "proc_witness.py")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "systemctl", "#!/bin/bash\nprintf '0\\n'\n")
    _executable(bin_dir / "opencode",
                "#!/bin/bash\ncase \"$*\" in *location*) echo '[]' ;; *) echo '{\"healthy\":true}' ;; esac\n")
    env = private_env(tmp_path)
    env.update(PATH=f"{bin_dir}:/usr/bin:/bin", STALLWATCH_DIR=str(tmp_path / "load"))
    return tree, here, bin_dir, env


def _service_json(env: dict) -> Path:
    path = Path(env["XDG_STATE_HOME"]) / "opencode" / "service.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def test_wo3_load_recorder_falls_back_to_service_json_when_systemd_returns_zero(tmp_path):
    tree, here, bin_dir, env = _load_recorder_tree(tmp_path)
    secret = "SUPER_SECRET_DO_NOT_LEAK"
    _service_json(env).write_text(json.dumps({
        "id": "svc-1", "pid": os.getpid(), "password": secret,
        "url": "http://127.0.0.1:4096", "version": "2.4.0",
    }), encoding="utf-8")
    done = _run(["bash", here / "load_recorder.sh", "--once"], cwd=tmp_path, env=env, timeout=60)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert f"pid {os.getpid()}" in done.stdout, done.stdout
    assert "opencode not running" not in done.stdout
    assert secret not in done.stdout + done.stderr


@pytest.mark.parametrize("case", ["corrupt json", "bool pid", "absent registration"])
def test_wo3_load_recorder_reports_not_running_on_corrupt_or_invalid_service_json(tmp_path, case):
    tree, here, bin_dir, env = _load_recorder_tree(tmp_path)
    if case != "absent registration":
        text = "{broken JSON" if case == "corrupt json" else json.dumps({"pid": True, "password": "nope"})
        _service_json(env).write_text(text, encoding="utf-8")
    done = _run(["bash", here / "load_recorder.sh", "--once"], cwd=tmp_path, env=env, timeout=60)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "opencode not running" in done.stdout, done.stdout
    assert "Traceback" not in done.stdout + done.stderr
    assert "SUPER_SECRET" not in done.stdout + done.stderr


# ---------------------------------------------------------------- WO-4: process CPU identity

def _put_proc(root: Path, pid: int, *, comm: str, ticks: int, start: int) -> None:
    path = root / str(pid)
    path.mkdir(parents=True, exist_ok=True)
    fields = ["S"] + ["0"] * 19
    fields[11], fields[12], fields[19] = str(ticks), "0", str(start)
    (path / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields), encoding="utf-8")


def test_wo4_process_cpu_rejects_mismatched_expected_pid_even_when_old_pid_is_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(oc_engine, "PROC", tmp_path)
    (tmp_path / "sys" / "kernel" / "random").mkdir(parents=True)
    (tmp_path / "sys" / "kernel" / "random" / "boot_id").write_text("fake boot", encoding="utf-8")
    (tmp_path / "uptime").write_text("1000.0 0.0", encoding="utf-8")
    _put_proc(tmp_path, 4242, comm="old (worker) process", ticks=120, start=10)
    _put_proc(tmp_path, 5353, comm="new (worker) process", ticks=340, start=20)

    expected = oc_engine.process_cpu(4242)
    assert "error" not in expected, expected
    assert expected["ticks"] == 120 and expected["boot"] == "fake boot"

    result = oc_engine.process_cpu(5353, expected)
    assert "error" in result and "replaced" in result["error"], result
    assert proc_witness.PROC == Path("/proc")
    assert proc_witness.BOOT_ID_PATH == Path("/proc/sys/kernel/random/boot_id")


# ---------------------------------------------------------------- WO-6: stall watch wake

def _wake_tree(tmp_path: Path) -> tuple[Path, Path, dict]:
    tree = tmp_path / "tree"
    here = tree / "scripts" / "stallwatch"
    here.mkdir(parents=True)
    shutil.copyfile(SCRIPTS / "stallwatch" / "wake.sh", here / "wake.sh")
    shutil.copyfile(SCRIPTS / "oc_receipt.py", tree / "scripts" / "oc_receipt.py")

    feed = tmp_path / "feed.py"
    feed.write_text(
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        'with open(os.environ["TEST_CALLS"], "a") as log: log.write(json.dumps(args) + "\\n")\n'
        'assert "--json" in args and "--receipt-file" not in args, args\n'
        'key = "room" if args[:2] == ["room", "sessions"] else args[0]\n'
        'print((pathlib.Path(os.environ["TEST_DATA"]) / (key + ".json")).read_text())\n',
        encoding="utf-8",
    )
    _executable(tree / "scripts" / "oc.sh",
                f"#!/bin/bash\nexec {shlex.quote(sys.executable)} {shlex.quote(str(feed))} \"$@\"\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _executable(bin_dir / "curl", '#!/bin/bash\nprintf \'%s\\n\' '
                '\'{"observation":{"worker_state":"running","coverage":"ok","proxy_pid":42}}\'\n')
    for name in ("grep", "awk"):
        _executable(bin_dir / name, '#!/bin/bash\nprintf "%s\\n" "$0" >> "$TEST_SCRAPERS"\nexit 91\n')

    env = private_env(tmp_path)
    env.update(PATH=f"{bin_dir}:/usr/bin:/bin",
               TEST_CALLS=str(tmp_path / "calls.jsonl"),
               TEST_SCRAPERS=str(tmp_path / "scrapers"),
               TEST_DATA=str(tmp_path),
               STALLWATCH_DIR=str(tmp_path / "load"))
    return tree, here, env


def _write_feed(tmp_path: Path, name: str, payload) -> None:
    (tmp_path / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")


def test_wo6_wake_filters_non_gpt_sessions_and_merges_room_timestamps_for_stall(tmp_path):
    from oc_receipt import build_receipt

    tree, here, env = _wake_tree(tmp_path)
    now = int(time.time())
    stalled = "ses_gpt_stalled"
    _write_feed(tmp_path, "view", {
        "schemaVersion": 1, "mode": "running", "asOf": now * 1000, "status": "ok",
        "notes": [], "error": None, "accounts": {}, "managers_active": 0,
        "sessions": [
            {"sid": "cc-mgr001", "backend": "claude", "status": "running",
             "model": "anthropic/claude-opus-4", "title": "manager"},
            {"sid": "agy-aud001", "backend": "antigravity", "status": "running",
             "model": "google/gemini-3", "title": "auditor"},
            {"sid": "ses_ds001", "backend": "opencode", "status": "running",
             "model": "deepseek/deepseek-v4.1", "title": "helper"},
            {"sid": stalled, "backend": "opencode", "status": "running",
             "model": "openai/gpt-6.1-sol", "title": "stalled worker"},
        ],
    })
    _write_feed(tmp_path, "room", {
        "ok": True, "as_of": now, "items": [
            {"id": "cc-mgr001", "backend": "claude", "state": "open", "recency": now - 120},
            {"id": "agy-aud001", "backend": "antigravity", "state": "open", "recency": now - 240},
            {"id": "ses_ds001", "backend": "opencode", "state": "open", "recency": now - 360},
            {"id": stalled, "backend": "opencode", "state": "open",
             "recency": now - 900, "created": now - 1800, "title": "stalled worker"},
        ],
    })
    _write_feed(tmp_path, "peek", build_receipt(
        "ok", session=stalled, tools=[{"name": "read", "state": "completed"}]))
    done = _run(["bash", here / "wake.sh"], cwd=tmp_path, env=env, timeout=120)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert not Path(env["TEST_SCRAPERS"]).exists(), "wake still invokes grep or awk"
    assert "RUNNING 4 sessions" in done.stdout, done.stdout
    assert stalled in done.stdout and "<<< STALL SIGNATURE" in done.stdout, done.stdout
    for absent in ("cc-mgr001", "agy-aud001", "ses_ds001"):
        assert absent not in done.stdout, (absent, done.stdout)
    asked = [json.loads(line) for line in Path(env["TEST_CALLS"]).read_text().splitlines()]
    assert all("--json" in args and "--receipt-file" not in args for args in asked), asked
    peeked = [args for args in asked if args and args[0] == "peek"]
    assert len(peeked) == 1 and stalled in peeked[0], asked


def test_wo6_wake_does_not_resurrect_rejected_sessions_from_room(tmp_path):
    tree, here, env = _wake_tree(tmp_path)
    now = int(time.time())
    _write_feed(tmp_path, "view", {
        "schemaVersion": 1, "mode": "running", "asOf": now * 1000, "status": "ok",
        "notes": [], "error": None, "accounts": {}, "managers_active": 0,
        "sessions": [
            {"sid": "cc-mgr001", "backend": "claude", "status": "running",
             "model": "anthropic/claude-opus-4", "title": "manager"},
            {"sid": "ses_ds001", "backend": "opencode", "status": "running",
             "model": "deepseek/deepseek-v4.1", "title": "helper"},
        ],
    })
    _write_feed(tmp_path, "room", {
        "ok": True, "as_of": now, "items": [
            {"id": "cc-mgr001", "backend": "claude", "state": "open"},
            {"id": "ses_ds001", "backend": "opencode", "state": "open"},
        ],
    })
    _write_feed(tmp_path, "peek", {"receipt": 1, "outcome": "ok", "tools": []})
    done = _run(["bash", here / "wake.sh"], cwd=tmp_path, env=env, timeout=120)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert "RUNNING 2 sessions" in done.stdout, done.stdout
    asked = [json.loads(line) for line in Path(env["TEST_CALLS"]).read_text().splitlines()]
    assert not [args for args in asked if args and args[0] == "peek"], asked
    assert "cc-mgr001" not in done.stdout and "ses_ds001" not in done.stdout, done.stdout


@pytest.mark.parametrize("status", ["busy", "retry", "recovering", "starting"])
def test_wo6_wake_accepts_live_view_statuses_and_peeks_only_the_stalled_gpt_session(tmp_path, status):
    """The real `view --running --json` schema: OpenCode's session status `type` in `status`, a dict
    `model`, float-seconds `recency` in `room.json`. An active turn in any live token must reach the
    detail/stall loop; bg-wait, non-OpenCode backends and DeepSeek stay out while the header counts all."""
    from oc_receipt import build_receipt

    tree, here, env = _wake_tree(tmp_path)
    now = time.time()
    stalled = "ses_gpt_stalled"
    _write_feed(tmp_path, "view", {
        "schemaVersion": 1, "mode": "running", "asOf": int(now * 1000), "status": "ok",
        "notes": [], "error": None, "accounts": {}, "managers_active": 1,
        "sessions": [
            {"sid": "cc-mgr001", "backend": "claude", "status": "busy",
             "model": {"providerID": "anthropic", "id": "claude-opus-4-6", "variant": "max"},
             "agent": "manager", "title": "manager"},
            {"sid": "cc-warm001", "backend": "claude", "status": "bg-wait",
             "model": {"providerID": "anthropic", "id": "claude-opus-4-6"},
             "agent": "conductor", "title": "warm conductor"},
            {"sid": "agy-aud001", "backend": "antigravity", "status": "busy",
             "model": {"providerID": "google", "id": "gemini-3-pro"},
             "agent": "auditor", "title": "auditor"},
            {"sid": "ses_ds001", "backend": "opencode", "status": "bg-wait",
             "model": {"providerID": "opendesign", "id": "deepseek-v4.1-flash"},
             "agent": "quick-ds41opendesign-flash", "title": "helper"},
            {"sid": "ses_gpt_bgwait", "backend": "opencode", "status": "bg-wait",
             "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
             "agent": "quick-sol61-xhigh", "title": "waiting worker"},
            {"sid": stalled, "backend": "opencode", "status": status,
             "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
             "agent": "quick-sol61-xhigh"},
        ],
    })
    _write_feed(tmp_path, "room", {
        "ok": True, "as_of": now, "items": [
            {"id": "cc-mgr001", "backend": "claude", "state": "open", "recency": now - 120},
            {"id": "cc-warm001", "backend": "claude", "state": "open", "recency": now - 180},
            {"id": "agy-aud001", "backend": "antigravity", "state": "open", "recency": now - 240},
            {"id": "ses_ds001", "backend": "opencode", "state": "open",
             "model": {"providerID": "opendesign", "id": "deepseek-v4.1-flash"},
             "agent": "quick-ds41opendesign-flash", "recency": now - 360},
            {"id": "ses_gpt_bgwait", "backend": "opencode", "state": "open",
             "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
             "agent": "quick-sol61-xhigh", "recency": now - 480},
            {"id": stalled, "backend": "opencode", "state": "open",
             "model": {"providerID": "openai", "id": "gpt-6.1-sol", "variant": "xhigh"},
             "agent": "quick-sol61-xhigh", "recency": now - 900.0, "created": now - 1800.0,
             "title": "stalled worker (room)"},
        ],
    })
    _write_feed(tmp_path, "peek", build_receipt(
        "ok", session=stalled,
        tools=[{"name": "read", "state": "completed"}, {"name": "bash", "state": "completed"}]))
    done = _run(["bash", here / "wake.sh"], cwd=tmp_path, env=env, timeout=120)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert not Path(env["TEST_SCRAPERS"]).exists(), "wake still invokes grep or awk"
    assert "RUNNING 6 sessions · managers active 1" in done.stdout, done.stdout
    detail_lines = [line for line in done.stdout.splitlines() if " last msg " in line]
    assert len(detail_lines) == 1, done.stdout
    detail = detail_lines[0]
    assert detail.startswith(f"{stalled} {status} last msg "), detail
    assert detail.endswith("· stalled worker (room)  <<< STALL SIGNATURE"), detail
    assert "read [completed] bash [completed]" in detail, detail
    age = int(re.search(r"last msg (\d+)s", detail).group(1))
    assert 895 <= age <= 910, detail          # float-seconds room.json `recency`, last_call_at absent
    for absent in ("cc-mgr001", "cc-warm001", "agy-aud001", "ses_ds001", "ses_gpt_bgwait"):
        assert absent not in done.stdout, (absent, done.stdout)
    asked = [json.loads(line) for line in Path(env["TEST_CALLS"]).read_text().splitlines()]
    assert all("--json" in args and "--receipt-file" not in args for args in asked), asked
    peeked = [args for args in asked if args and args[0] == "peek"]
    assert len(peeked) == 1 and stalled in peeked[0], asked
