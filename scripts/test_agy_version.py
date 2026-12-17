"""Tests for scripts/agy_version.py and scripts/agy_version.sh: status, check, mark-good, rollback.

Every test pins HOME/XDG_STATE_HOME under tmp_path and uses a fixture binary named `agy`; the check test runs the
shell wrapper through a bound view and proves with a trap first on PATH that no `agy` process is ever started (NP7).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
STATE = "opencode-companion/native-surface"

pytestmark = pytest.mark.skipif(os.name != "posix", reason="symlinks and shell fakes: WSL/Linux only")


@pytest.fixture()
def home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("OC_CLAUDE_HOST_SOCKET", str(tmp_path / "no-such.sock"))
    return home


def fixture_binary(path: Path, extra: bytes = b"") -> Path:
    from test_native_check import DELIVERY_LITERALS
    # The four launch flags the V4 cli_flags check requires as byte literals (P5 §6.3).
    data = (b'#!/bin/sh\nANTIGRAVITY_AGENT=1\nAGY_ACCOUNT=fixture\n'
            b'--process-per-session\n--dangerously-skip-permissions\n--log-file\n--json\n')
    data += b'\n'.join(literal.encode() for literal in DELIVERY_LITERALS) + b'\n' + extra + b'exit 0\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    path.chmod(0o755)
    return path


def run(home: Path, *args: str, extra_env: dict | None = None, bound: Path | None = None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("OC_AGY")}
    env["HOME"] = str(home)
    env["XDG_STATE_HOME"] = os.environ["XDG_STATE_HOME"]
    env.update(extra_env or {})
    script = (bound / "scripts/agy_version.sh") if bound else (HERE / "agy_version.py")
    command = ["bash", str(script), *args] if bound else [sys.executable, str(script), *args]
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=180)


def test_status_names_the_hash_the_host_version_and_the_last_verdict(home, tmp_path):
    import hashlib
    binary = fixture_binary(home / ".local/bin/agy")
    expected = hashlib.sha256(binary.read_bytes()).hexdigest()
    done = run(home, "status", "--binary", str(binary),
               "--state-root", str(tmp_path / "state"),
               "--copies-dir", str(tmp_path / "copies"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"installed: sha256 {expected}" in done.stdout
    assert "kept copies (0): none" in done.stdout
    assert "last verdict: none" in done.stdout


def test_check_writes_a_post_install_verdict_and_never_starts_agy(home, tmp_path):
    from test_published_source_fixture import stage_bound_worktree_view
    bound = stage_bound_worktree_view(tmp_path / "bound", checkout=REPO)
    binary = fixture_binary(home / "bin/agy")
    trap = tmp_path / "trap"
    trap.mkdir()
    marker = tmp_path / "agy-was-started"
    trap_agy = trap / "agy"
    trap_agy.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 99\n")
    trap_agy.chmod(0o755)
    login = home / ".gemini/antigravity-cli/antigravity-oauth-token"
    login.parent.mkdir(parents=True, exist_ok=True)
    login.write_text(json.dumps({"id_token_email": "agy-fixture-9f3c@example.invalid",
                                 "refresh_token": "NP8-SENTINEL-VALUE-never-printed"}))
    state = tmp_path / "xdg" / STATE
    done = run(home, "check", "--binary", str(binary), "--state-root", str(state), extra_env={
        "PATH": f"{trap}:{os.environ['PATH']}"}, bound=bound)
    assert done.returncode == 0, done.stdout + done.stderr
    assert not marker.exists(), "the check started agy"
    (verdict_path,) = state.glob("check-antigravity-*.json")
    verdict = json.loads(verdict_path.read_text())
    assert verdict["mode"] == "post-install" and verdict["runtime"] == "antigravity"
    checks = {entry["id"]: entry for entry in verdict["checks"]}
    assert checks["namespace_literals"]["state"] == "ok"
    assert checks["delivery_literals"]["state"] == "ok" and checks["delivery_literals"]["found"] == []
    assert "AGY_ACCOUNT" in checks["namespace_literals"]["coverage"] or "names recorded" in \
        checks["namespace_literals"]["coverage"]
    assert verdict["state"] == "items" and [item["name"] for item in verdict["items"]] == ["login_shape"]
    sentinel = "NP8-SENTINEL-VALUE-never-printed"
    written = verdict_path.read_text() + "".join(p.read_text() for p in state.glob("names-*.txt"))
    assert sentinel not in written
    binary.write_bytes(binary.read_bytes().replace(b"overwriteResult", b"renamedResult"))
    done = run(home, "check", "--binary", str(binary), "--state-root", str(state), extra_env={
        "PATH": f"{trap}:{os.environ['PATH']}"}, bound=bound)
    assert done.returncode == 0 and not marker.exists(), done.stdout + done.stderr
    assert "overwriteResult" in done.stdout  # Existing wrapper remains advisory and names the failure.
    import hashlib
    missing_sha12 = hashlib.sha256(binary.read_bytes()).hexdigest()[:12]
    verdict = json.loads((state / f"check-antigravity-{missing_sha12}.json").read_text())
    assert {"surface": "delivery_literal", "name": "overwriteResult", "change": "missing",
            "check": "delivery_literals"} in verdict["items"]


def test_mark_good_keeps_two_copies_and_rollback_restores_the_bytes(home, tmp_path):
    binary = fixture_binary(home / ".local/bin/agy")
    original = binary.read_bytes()
    copies = tmp_path / "copies"
    state = tmp_path / "state"
    assert run(home, "mark-good", "--binary", str(binary), "--copies-dir", str(copies),
               "--state-root", str(state)).returncode == 0
    assert len([p for p in copies.iterdir() if p.name != "index.json"]) == 1
    assert len(json.loads((copies / "index.json").read_text())["copies"]) == 1
    binary.write_bytes(b"#!/bin/sh\necho replaced\n")
    done = run(home, "rollback", "--binary", str(binary), "--copies-dir", str(copies))
    assert done.returncode == 0, done.stdout + done.stderr
    assert binary.read_bytes() == original
    # At most two copies are kept, newest first in index.json.
    for index in range(3):
        binary.write_bytes(f"#!/bin/sh\n# build {index}\nANTIGRAVITY_AGENT=1\n".encode())
        assert run(home, "mark-good", "--binary", str(binary), "--copies-dir", str(copies),
                   "--state-root", str(state)).returncode == 0
    assert len([p for p in copies.iterdir() if p.name != "index.json"]) == 2
    assert len(json.loads((copies / "index.json").read_text())["copies"]) == 2


def test_rollback_with_no_kept_copy_exits_one(home, tmp_path):
    binary = fixture_binary(home / ".local/bin/agy")
    done = run(home, "rollback", "--binary", str(binary), "--copies-dir", str(tmp_path / "empty"))
    assert done.returncode == 1
    assert "no_kept_copy" in done.stdout + done.stderr


def test_there_is_no_update_verb_and_no_agy_invocation_in_the_sources(home):
    done = run(home, "update")
    assert done.returncode == 2  # argparse: invalid choice
    assert "update" in (done.stdout + done.stderr)
    for name in ("agy_version.py", "agy_version.sh"):
        text = (HERE / name).read_text(encoding="utf-8")
        assert '"agy"' not in text and "'agy'" not in text
        assert "subprocess.run([\"agy" not in text and "os.exec" not in text
