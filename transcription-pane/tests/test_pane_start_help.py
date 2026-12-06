"""Exercise only a fixture copy of start.sh, with inert helpers and a private server."""

import json
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import threading
from types import SimpleNamespace
import urllib.error
import urllib.request

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))
from test_published_source_fixture import write_bound_snapshot_manifest  # noqa: E402


HELP_TOKENS = ("-h", "--h", "--he", "--hel", "--help")
SERVER = """
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200 if self.path == "/" else 404)
        self.end_headers()

    def log_message(self, *args):
        pass

server = HTTPServer(("127.0.0.1", 0), Handler)
print(server.server_port, flush=True)
server.serve_forever()
"""


def build_pane(tmp_path):
    """Copy the wrapper, replacing every reachable Python helper with an inert fake."""
    pane = tmp_path / "tree" / "transcription-pane"
    (pane / "tools").mkdir(parents=True)
    scripts = pane.parent / "scripts"
    scripts.mkdir()
    script = pane / "start.sh"
    write_bound_snapshot_manifest(pane.parent)
    shutil.copy2(Path(__file__).resolve().parents[1] / "start.sh", script)
    for path, helper in (
        (pane / "tools" / "pane_quiet.py", "gate"),
        (pane / "server.py", "server"),
        (scripts / "diagnostic_log.py", "logger"),
        (scripts / "memory_cap_host.py", "host"),
    ):
        fake = (
            "import json, os, sys\n"
            "with open(os.environ['FAKE_CALLS'], 'a') as out:\n"
            f"    print(json.dumps({{'helper': {helper!r}, 'argv': sys.argv[1:]}}), file=out)\n"
        )
        if helper == "gate":
            fake += (
                f"help_requested = any(arg in {HELP_TOKENS!r} for arg in sys.argv[1:])\n"
                "sys.exit(0 if help_requested else int(os.environ.get('FAKE_GATE_EXIT', '0')))\n"
            )
        else:
            fake += "sys.exit(0)\n"
        path.write_text(fake, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()
    calls_path = tmp_path / "calls.jsonl"
    state = home / ".local" / "state" / "opencode-companion"
    return SimpleNamespace(
        script=script,
        env=dict(os.environ, HOME=str(home), FAKE_CALLS=str(calls_path)),
        home=home,
        pid_path=state / "transcription-pane.pid",
        pid_bytes=None,
        log_path=state / "transcription-pane.log",
        calls_path=calls_path,
        server=None,
        port=None,
        reaped=[],
    )


def reap_server(pid, reaped):
    """Reap the direct child without holding Popen's wait lock."""
    reaped.append(os.waitpid(pid, 0))


def http_status(port):
    """Collect the private server's HTTP answer, including connection failures."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=1) as response:
            return response.status
    except (OSError, urllib.error.URLError) as error:
        return f"{type(error).__name__}: {error}"


@pytest.fixture
def isolated_pane(tmp_path):
    """Give each case a fresh private HOME, fake helper tree and ephemeral HTTP server."""
    pane = build_pane(tmp_path)
    pane.server = subprocess.Popen(
        [sys.executable, "-c", SERVER],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    waiter = threading.Thread(
        target=reap_server, args=(pane.server.pid, pane.reaped), daemon=True
    )
    waiter.start()
    try:
        assert select.select([pane.server.stdout], [], [], 5)[0], "Server port was not printed"
        pane.port = int(pane.server.stdout.readline())
        assert pane.port != 9911
        assert http_status(pane.port) == 200
        pane.pid_path.parent.mkdir(parents=True)
        pane.pid_bytes = str(pane.server.pid).encode("ascii")
        pane.pid_path.write_bytes(pane.pid_bytes)
        yield pane
    finally:
        if not pane.reaped:
            try:
                os.kill(pane.server.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        waiter.join(5)
        pane.server.stdout.close()
        assert not waiter.is_alive(), "Private server was not reaped"
        pane.server.returncode = os.waitstatus_to_exitcode(pane.reaped[0][1])


def run_copy(pane, args):
    """Execute only the fixture copy, with HOME changed solely in the child environment."""
    return subprocess.run(
        ["bash", str(pane.script), *args],
        env=pane.env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def collect_evidence(pane, result):
    """Read every effect before any test assertion can discard later evidence."""
    evidence = {
        "exit_code": result.returncode,
        "stdout": result.stdout,
        "stderr": result.stderr,
        "pid_bytes": pane.pid_path.read_bytes() if pane.pid_path.exists() else None,
        "calls": [
            json.loads(line)
            for line in (
                pane.calls_path.read_text(encoding="utf-8").splitlines()
                if pane.calls_path.exists()
                else []
            )
        ],
        "log_exists": pane.log_path.exists(),
    }
    if pane.server is not None:
        evidence["http_status"] = http_status(pane.port)
        evidence["reaped"] = list(pane.reaped)
    return evidence


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("-h",), id="short-help-alone"),
        pytest.param(("--help",), id="long-help-alone"),
        pytest.param(("start", "-h"), id="start-short-help"),
        pytest.param(("start", "--help"), id="start-long-help"),
        pytest.param(("stop", "-h"), id="stop-short-help"),
        pytest.param(("stop", "--help"), id="stop-long-help"),
        pytest.param(("status", "-h"), id="status-short-help"),
        pytest.param(("status", "--help"), id="status-long-help"),
        pytest.param(("restart", "-h"), id="restart-short-help"),
        pytest.param(("restart", "--help"), id="restart-long-help"),
        pytest.param(("--help", "restart"), id="long-help-before-restart"),
        pytest.param(("-h", "stop"), id="short-help-before-stop"),
        pytest.param(("restart", "--max", "5", "--help"), id="restart-max-long-help"),
        pytest.param(("restart", "--h"), id="restart-help-abbreviation-h"),
        pytest.param(("restart", "--he"), id="restart-help-abbreviation-he"),
        pytest.param(("restart", "--hel"), id="restart-help-abbreviation-hel"),
        pytest.param(("bogus", "--help"), id="unknown-command-long-help"),
    ],
)
def test_help_is_inert(isolated_pane, args):
    pane = isolated_pane
    evidence = collect_evidence(pane, run_copy(pane, args))
    assert evidence == {
        "exit_code": 0,
        "stdout": f"usage: {pane.script} [start|stop|status|restart [--max SECONDS]]\n",
        "stderr": "",
        "pid_bytes": pane.pid_bytes,
        "calls": [],
        "log_exists": False,
        "http_status": 200,
        "reaped": [],
    }, json.dumps(evidence, default=repr, indent=2)


@pytest.mark.parametrize(
    "args",
    [
        pytest.param(("--help",), id="long-help-alone"),
        pytest.param(("restart", "--help"), id="restart-long-help"),
    ],
)
def test_help_creates_no_state(tmp_path, args):
    pane = build_pane(tmp_path)
    evidence = collect_evidence(pane, run_copy(pane, args))
    evidence["home_entries"] = sorted(
        str(path.relative_to(pane.home)) for path in pane.home.rglob("*")
    )
    assert evidence == {
        "exit_code": 0,
        "stdout": f"usage: {pane.script} [start|stop|status|restart [--max SECONDS]]\n",
        "stderr": "",
        "pid_bytes": None,
        "calls": [],
        "log_exists": False,
        "home_entries": [],
    }, json.dumps(evidence, default=repr, indent=2)


def test_status_is_preserved(isolated_pane):
    pane = isolated_pane
    evidence = collect_evidence(pane, run_copy(pane, ("status",)))
    assert evidence == {
        "exit_code": 0,
        "stdout": f"running (pid {pane.server.pid}) on http://127.0.0.1:9911\n",
        "stderr": "",
        "pid_bytes": pane.pid_bytes,
        "calls": [],
        "log_exists": False,
        "http_status": 200,
        "reaped": [],
    }, json.dumps(evidence, default=repr, indent=2)


def test_refused_restart_is_preserved(isolated_pane):
    pane = isolated_pane
    pane.env["FAKE_GATE_EXIT"] = "3"
    evidence = collect_evidence(pane, run_copy(pane, ("restart", "--max", "7")))
    assert evidence == {
        "exit_code": 3,
        "stdout": "",
        "stderr": "",
        "pid_bytes": pane.pid_bytes,
        "calls": [{"helper": "gate", "argv": ["--max", "7"]}],
        "log_exists": False,
        "http_status": 200,
        "reaped": [],
    }, json.dumps(evidence, default=repr, indent=2)
