"""Bounded byte/text logging and the real start.sh plumbing, with no production processes or paths."""
import ctypes
import gzip
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
from unittest.mock import patch

import diagnostic_log as D
from test_published_source_fixture import write_bound_snapshot_manifest
from test_service_env import stage_host_launcher


STUB = '#!/bin/sh\n# A controlled user manager for this fixture: it re-emits the fixture\'s own context, so the builder is the only thing\n# that decides what a service gets and every other name here stays behind.\nfor name in HOME PATH XDG_STATE_HOME XDG_CONFIG_HOME XDG_DATA_HOME XDG_CACHE_HOME LANG TMPDIR \\\n            OC_PROXY_PORT OC_PROXY_UPSTREAM OC_STREAM_NATIVE_ROOT OC_CLAUDE_HOST_SOCKET OC_DOORBELL_DIR \\\n            TEST_START_FAILURE TEST_LEGACY_LISTENER TEST_NO_FD_BROKER \\\n            LEGACY_FIXTURE_DIR LEGACY_HOLD_AT LEGACY_FAIL_AT LEGACY_NO_FD_BROKER \\\n            COLLECTOR_PIDS QUIET_CALLS REFUSE; do\n  eval "value=\\${$name-}"\n  [ -n "$value" ] && printf \'%s=%s\\n\' "$name" "$value"\ndone\nexit 0\n'


def test_startup_trim_keeps_recent_lines_and_same_inode(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "MAX_BYTES", 80)
    monkeypatch.setattr(D, "KEEP_BYTES", 40)
    path = tmp_path / "diagnostic.log"
    path.write_bytes(b"old\n" * 100 + b"newest diagnostic\n")
    inode = path.stat().st_ino
    D.DiagnosticLog(path)
    assert path.stat().st_size <= 40
    assert path.read_bytes().endswith(b"newest diagnostic\n")
    assert path.stat().st_ino == inode
    assert [p.name for p in tmp_path.iterdir()] == ["diagnostic.log"]


def test_every_write_is_bounded_even_a_huge_unbroken_chunk(tmp_path, monkeypatch):
    monkeypatch.setattr(D, "MAX_BYTES", 80)
    monkeypatch.setattr(D, "KEEP_BYTES", 40)
    with patch.object(D.os, "open", wraps=D.os.open) as opened:
        log = D.DiagnosticLog(tmp_path / "diagnostic.log")
        assert opened.call_args.args[2] == 0o600  # DrvFs need not expose POSIX mode bits.
    for n in range(100):
        log.write(f"row {n}\n")
        assert log.path.stat().st_size <= 80
    log.write(b"x" * 1000 + b"\nend\n")
    assert log.path.read_bytes().endswith(b"end\n")
    assert log.path.stat().st_size <= 40


def test_concurrent_processes_share_one_bounded_file_without_line_interleaving(tmp_path):
    path = tmp_path / "diagnostic.log"
    code = """import sys
from pathlib import Path
from diagnostic_log import DiagnosticLog
out = DiagnosticLog(Path(sys.argv[1]))
for i in range(500):
    out.write((sys.argv[2] * 2000 + '\\n').encode())
"""
    env = dict(os.environ, PYTHONPATH=str(Path(D.__file__).parent))
    children = [subprocess.Popen([sys.executable, "-c", code, str(path), str(n)], env=env)
                for n in range(5)]
    try:
        for child in children:
            assert child.wait(timeout=15) == 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.wait()
    assert path.stat().st_size <= D.MAX_BYTES
    assert all(len(set(line)) == 1 and len(line) == 2000 for line in path.read_bytes().splitlines())


def test_stream_cli_is_silent_and_bounded(tmp_path):
    path = tmp_path / "diagnostic.log"
    result = subprocess.run([sys.executable, D.__file__, str(path)],
                            input=b"old\n" * (D.MAX_BYTES // 2) + b"newest\n",
                            capture_output=True, timeout=15)
    assert (result.returncode, result.stdout, result.stderr) == (0, b"", b"")
    assert path.stat().st_size <= D.MAX_BYTES
    assert path.read_bytes().endswith(b"newest\n")


def test_legacy_history_receipts_survive_rotation_and_new_receipts_use_their_own_sink(tmp_path, monkeypatch):
    import oc_history

    monkeypatch.setattr(D, "MAX_BYTES", 80)
    monkeypatch.setattr(D, "KEEP_BYTES", 40)
    path = tmp_path / "history.log"
    original = b'2026-11-04 history: restore {"original":"valuable"}\n' + b"diagnostic\n" * 100
    path.write_bytes(original)
    log = D.DiagnosticLog(path)
    preserved = path.with_name("history-operations-legacy.log.gz")
    with gzip.open(preserved, "rb") as archive:
        assert archive.read() == original
    before = preserved.read_bytes()
    for i in range(100):
        D.DiagnosticLog(path).write(f"new diagnostic {i}\n")
    assert path.stat().st_size <= 80 and preserved.read_bytes() == before
    from types import SimpleNamespace
    settings = SimpleNamespace(archive_path=str(tmp_path / "archive.sqlite3"))
    for i in range(100):
        oc_history.history_log('restore {"original":"never rotate me"}', settings)
    receipt = path.with_name("history-operations.log").read_text()
    assert receipt.count('history: restore {"original":"never rotate me"}') == 100
    assert len(receipt) > 80
    assert preserved.read_bytes() == before
    assert not list(tmp_path.glob(".history-legacy-*"))


def test_detached_archive_wrapper_bounds_child_output_and_keeps_its_exit_code(tmp_path):
    path = tmp_path / "history.log"
    code = "import os; os.write(1, b'x' * (5 * 1024 * 1024)); os.write(2, b'\\nlast stderr\\n'); exit(7)"
    result = subprocess.run([sys.executable, D.__file__, "--run", str(path), sys.executable, "-c", code],
                            capture_output=True, timeout=15)
    assert (result.returncode, result.stdout, result.stderr) == (7, b"", b"")
    assert path.stat().st_size <= D.MAX_BYTES
    assert path.read_bytes().endswith(b"last stderr\n")


def test_start_stop_restart_keep_server_pid_and_quiet_gate(tmp_path):
    # Reap our own synthetic daemon children, including on Linux containers whose PID 1 does not reap.
    assert ctypes.CDLL(None).prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    repo = Path(D.__file__).resolve().parents[1]
    pane = tmp_path / "repo" / "transcription-pane"
    scripts = pane.parent / "scripts"
    tools = pane / "tools"
    tools.mkdir(parents=True)
    stage_host_launcher(scripts)
    manifest = write_bound_snapshot_manifest(pane.parent)
    shutil.copy2(repo / "scripts" / "service_env.py", scripts / "service_env.py")
    shutil.copy2(repo / "scripts" / "native_surface.py", scripts / "native_surface.py")
    (pane.parent / "config").mkdir(exist_ok=True)
    shutil.copy2(repo / "config" / "native_surface.toml", pane.parent / "config" / "native_surface.toml")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "systemctl").write_text(STUB, encoding="utf-8")
    (bin_dir / "systemctl").chmod(0o755)
    shutil.copy2(repo / "transcription-pane" / "start.sh", pane / "start.sh")
    logger = Path(D.__file__).read_text().replace("    log = DiagnosticLog(args[-1])", """    if not trim_only:
        with open(os.environ['COLLECTOR_PIDS'], 'a') as pids:
            pids.write(str(os.getpid()) + '\\n')
    log = DiagnosticLog(args[-1])""")
    assert "COLLECTOR_PIDS" in logger, "fixture did not instrument the log collector"
    (scripts / "diagnostic_log.py").write_text(logger)
    (pane / "server.py").write_text("""import argparse, os, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / 'scripts'))
import diagnostic_log

parser = argparse.ArgumentParser()
parser.add_argument('--log-file', required=True)
args, _ = parser.parse_known_args()
dlog = diagnostic_log.DiagnosticLog(pathlib.Path(args.log_file))

def emit(text):
    stamp = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    dlog.write(''.join(f'{stamp} {line}\\n' for line in text.splitlines()))

emit('stdout startup')
emit('stderr startup')
dlog.write(b'x' * (5 * 1024 * 1024) + b'\\n')
emit('newest server diagnostic')
while True: time.sleep(.05)
""")
    (tools / "pane_quiet.py").write_text("""import os, pathlib, sys
with open(os.environ['QUIET_CALLS'], 'a') as out: out.write(' '.join(sys.argv[1:]) + '\\n')
sys.exit(3 if pathlib.Path(os.environ['REFUSE']).exists() else 0)
""")
    home = tmp_path / "home"
    env = dict(os.environ, HOME=str(home), QUIET_CALLS=str(tmp_path / "quiet"),
               REFUSE=str(tmp_path / "refuse"), COLLECTOR_PIDS=str(tmp_path / "collectors"),
               CC_CONTEXT_BINDING="fake-cc-binding", AGY_CONTEXT_BINDING="fake-agy-binding",
               PATH=f"{tmp_path}/bin:" + os.environ.get("PATH", "/usr/bin:/bin"))
    state = home / ".local/state/opencode-companion"
    state.mkdir(parents=True)
    log = state / "transcription-pane.log"
    log.write_bytes(b"old\n" * (D.MAX_BYTES // 2) + b"previous diagnostic\n")
    pidfile = state / "transcription-pane.pid"
    lock_file = tmp_path / "caller-owner.lock"
    lock_file.write_text("lock", encoding="utf-8")
    raw_fd = os.open(str(lock_file), os.O_RDWR)
    os.set_inheritable(raw_fd, True)
    servers, reapers = [], []

    def call(*args):
        return subprocess.run(["bash", str(pane / "start.sh"), *args], env=env,
                              pass_fds=(raw_fd,), capture_output=True, text=True, timeout=15)

    def adopt_server():
        pid = int(pidfile.read_text())
        servers.append(pid)
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        assert b"server.py" in cmdline and b"--log-file" in cmdline
        thread = threading.Thread(target=lambda: os.waitpid(pid, 0), daemon=True)
        thread.start()
        reapers.append(thread)
        return pid

    try:
        started = call()
        assert started.returncode == 0, (started.stdout, started.stderr)
        first = adopt_server()
        assert "running" in call("status").stdout
        # Pipe-free detached launch: zero inherited caller FDs, zero pipe FDs, zero leaked binding env vars!
        proc_env = Path(f"/proc/{first}/environ").read_bytes()
        assert b"CC_CONTEXT_BINDING=" not in proc_env
        assert b"AGY_CONTEXT_BINDING=" not in proc_env
        fd_targets = [os.readlink(e.path) for e in os.scandir(f"/proc/{first}/fd")]
        assert not any("caller-owner.lock" in t for t in fd_targets), fd_targets
        assert not any(t.startswith("pipe:") for t in fd_targets), fd_targets
        assert log.stat().st_size <= D.MAX_BYTES
        assert log.read_bytes().endswith(b"newest server diagnostic\n")
        assert re.fullmatch(
            rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} newest server diagnostic",
            log.read_bytes().splitlines()[-1],
        )
        Path(env["REFUSE"]).touch()
        assert call("restart", "--max", "0").returncode == 3
        assert int(pidfile.read_text()) == first
        Path(env["REFUSE"]).unlink()
        restarted = call("restart")
        assert restarted.returncode == 0, (restarted.stdout, restarted.stderr)
        assert adopt_server() != first
        assert "restarted at" in restarted.stdout
        assert Path(env["QUIET_CALLS"]).read_text().splitlines() == [
            "--max 0",
            "",
            f"--ready --expect-companion {manifest['commit']}",
        ]
        assert call("stop").returncode == 0
        assert not pidfile.exists()
        # Zero external diagnostic_log pipe collectors spawned across start and restart (only --trim ran).
        assert not Path(env["COLLECTOR_PIDS"]).exists()
    finally:
        os.close(raw_fd)
        for pid in {*servers, *(int(p) for p in ([pidfile.read_text().strip()] if pidfile.exists() else []) if p.isdigit())}:
            try:
                os.kill(pid, 15)
            except ProcessLookupError:
                pass
        for thread in reapers:
            thread.join(5)
            assert not thread.is_alive()
