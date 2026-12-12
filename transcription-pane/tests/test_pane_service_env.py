"""Run the copied pane launcher with the real cleaner and disposable exec-only helpers."""

import ctypes
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.request

import pytest


REPO = Path(__file__).resolve().parents[2]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))
from test_published_source_fixture import write_bound_snapshot_manifest  # noqa: E402


def _planted_names() -> list[str]:
    """One name per runtime prefix and every session name of the inventory: what the caller carries and must not pass."""
    import tomllib
    document = tomllib.loads((REPO / "config" / "native_surface.toml").read_text(encoding="utf-8"))
    names = {f"{prefix}PROBE" for table in document["runtime"].values() for prefix in table["env_prefixes"]}
    for table in document["surface"].values():
        names |= {name for name, entry in (table.get("env") or {}).items() if entry.get("status") == "session"}
    return sorted(names)

EVENT_HELPER = """
import json, os, sys
from pathlib import Path

def event(helper, **facts):
    row = json.dumps({"helper": helper, "pid": os.getpid(), **facts}) + "\\n"
    fd = os.open(os.environ["PANE_FIXTURE_CALLS"], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, row.encode())
    finally:
        os.close(fd)
"""
HOST = EVENT_HELPER + """
event("host", argv=sys.argv[1:])
os.execvp(sys.argv[1], sys.argv[1:])
"""
LOGGER = EVENT_HELPER + """
event("trim" if "--trim" in sys.argv else "logger")
if "--trim" not in sys.argv:
    while sys.stdin.buffer.read(65536):
        pass
"""
GATE = EVENT_HELPER + """
pidfile = Path(os.environ["PANE_FIXTURE_PIDFILE"])
event("gate", argv=sys.argv[1:], server_pid=int(pidfile.read_text()) if pidfile.exists() else None)
"""
SERVER = EVENT_HELPER + """
import signal
from http.server import BaseHTTPRequestHandler, HTTPServer

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass

def stopped(*args):
    event("server exit")
    sys.exit(0)

signal.signal(signal.SIGTERM, stopped)
server = HTTPServer(("127.0.0.1", 0), Handler)
facts = {
    "pid": os.getpid(),
    "port": server.server_port,
    "cwd": os.getcwd(),
    "argv": sys.argv,
    "path": os.environ.get("PATH", ""),
    "identity_present": {name: name in os.environ for name in json.loads(os.environ["PANE_FIXTURE_IDENTITY_NAMES"])},
    "kept": {name: os.environ.get(name) for name in json.loads(os.environ["PANE_FIXTURE_KEEP_NAMES"])},
    "undeclared_present": [name for name in json.loads(os.environ["PANE_FIXTURE_ABSENT_NAMES"])
                           if name in os.environ],
}
Path(os.environ["PANE_FIXTURE_RECORDS"], str(os.getpid()) + ".json").write_text(json.dumps(facts))
event("server")
server.serve_forever()
"""


class PaneFixture:
    """Own only this tree's recorded processes; never expose the inherited environment."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "pane-service-env-fixture"
        self.pane = self.root / "tree/transcription-pane"
        self.scripts = self.pane.parent / "scripts"
        (self.pane / "tools").mkdir(parents=True)
        self.scripts.mkdir()
        self.script = self.pane / "start.sh"
        self.manifest = write_bound_snapshot_manifest(self.pane.parent)
        shutil.copy2(REPO / "transcription-pane/start.sh", self.script)
        shutil.copy2(REPO / "scripts/service_env.py", self.scripts / "service_env.py")
        shutil.copy2(REPO / "scripts/native_surface.py", self.scripts / "native_surface.py")
        (self.pane.parent / "config").mkdir()
        shutil.copy2(REPO / "config" / "native_surface.toml", self.pane.parent / "config/native_surface.toml")
        assert self.script.read_bytes() == (REPO / "transcription-pane/start.sh").read_bytes()
        assert (self.scripts / "service_env.py").read_bytes() == (REPO / "scripts/service_env.py").read_bytes()
        for path, source in (
            (self.scripts / "memory_cap_host.py", HOST),
            (self.scripts / "diagnostic_log.py", LOGGER),
            (self.pane / "tools/pane_quiet.py", GATE),
            (self.pane / "server.py", SERVER),
        ):
            path.write_text(source, encoding="utf-8")
        self.home = self.root / "home"
        self.cwd = self.root / "caller cwd"
        self.records = self.root / "records"
        for path in (self.home, self.cwd, self.records):
            path.mkdir()
        self.calls_path = self.root / "calls.jsonl"
        self.pidfile = self.home / ".local/state/opencode-companion/transcription-pane.pid"
        # What the built server must hold: the manager's HOME and the one XDG folder the App declares.
        self.kept = {"HOME": str(self.home), "XDG_STATE_HOME": str(self.home / ".local/state")}
        self.undeclared = ["PANE_SERVICE_MARKER", "OPENAI_API_KEY", "XDG_CONFIG_HOME", "XDG_DATA_HOME"]
        self.planted = _planted_names()
        # A controlled user manager first on the fixture PATH: the builder's only source of ordinary context. The
        # fixture's own plumbing travels through it, so never through an undeclared name in the caller's environment.
        self.manager_env = {
            "HOME": str(self.home), "LANG": "C.UTF-8", "PATH": f"{self.home}/bin:/usr/bin:/bin",
            "XDG_STATE_HOME": str(self.home / ".local/state"),
            "PANE_FIXTURE_CALLS": str(self.calls_path), "PANE_FIXTURE_RECORDS": str(self.records),
            "PANE_FIXTURE_PIDFILE": str(self.pidfile),
            "PANE_FIXTURE_KEEP_NAMES": json.dumps(sorted(self.kept)),
            "PANE_FIXTURE_IDENTITY_NAMES": json.dumps(self.planted),
            "PANE_FIXTURE_ABSENT_NAMES": json.dumps(self.undeclared),
        }
        (self.home / "bin").mkdir()
        stub = self.home / "bin/systemctl"
        stub.write_text("#!/bin/sh\nprintf '%s\\n' " + " ".join(
            shlex.quote(f"{name}={value}") for name, value in self.manager_env.items()) + "\n", encoding="utf-8")
        stub.chmod(0o755)
        self.env = dict(os.environ)
        # The wrapper's own pid and log live under HOME, before any build: never let that be the real home.
        self.env["HOME"] = str(self.home)
        self.env.update({name: f"pane-fixture-{index}" for index, name in enumerate(self.planted)})
        self.env.update(PANE_SERVICE_MARKER="fixture words: $ never passed", OPENAI_API_KEY="sk-pane-fixture-only",
                        XDG_CONFIG_HOME=str(self.home / ".config"), XDG_DATA_HOME=str(self.home / ".local/share"))
        self.env["PATH"] = f"{self.home}/bin:/usr/bin:/bin"
        assert Path(self.env["HOME"]).resolve() == self.home.resolve()
        assert str(self.home) != str(Path(os.path.expanduser("~")))
        self.env.update(
            PANE_FIXTURE_CALLS=str(self.calls_path),
            PANE_FIXTURE_RECORDS=str(self.records),
            PANE_FIXTURE_PIDFILE=str(self.pidfile),
            PANE_FIXTURE_KEEP_NAMES=json.dumps(sorted(self.kept)),
            PANE_FIXTURE_IDENTITY_NAMES=json.dumps(self.planted),
            PANE_FIXTURE_ABSENT_NAMES=json.dumps(self.undeclared),
        )
        self.waiters = {}
        self.reaped = {}
        self.wrappers = []
        self.direct_children = []

    def calls(self):
        return [json.loads(line) for line in self.calls_path.read_text().splitlines()] if self.calls_path.exists() else []

    def reap(self, pid):
        self.reaped[pid] = os.waitpid(pid, 0)

    def adopt(self, pid):
        if pid not in self.waiters:
            waiter = threading.Thread(target=self.reap, args=(pid,), daemon=True)
            self.waiters[pid] = waiter
            waiter.start()

    def adopt_detached(self):
        for row in self.calls():
            if row["helper"] in ("host", "logger", "server") and row["pid"] not in self.waiters:
                try:
                    status = Path(f"/proc/{row['pid']}/status").read_text()
                except FileNotFoundError:
                    continue
                # The pipe reader is the server's child until that server exits.
                if re.search(rf"^PPid:\s+{os.getpid()}$", status, re.MULTILINE):
                    self.adopt(row["pid"])

    def call(self, *args):
        """Run only the copy; reap detached children before another lifecycle call."""
        child = subprocess.Popen(
            ["bash", str(self.script), *args], cwd=self.cwd, env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.wrappers.append(child.pid)
        try:
            stdout, stderr = child.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=5)
            raise
        finally:
            self.adopt_detached()
        return subprocess.CompletedProcess(child.args, child.returncode, stdout, stderr)

    def record(self, pid):
        path = self.records / f"{pid}.json"
        deadline = time.monotonic() + 5
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert path.exists(), "Private server did not record its named facts"
        facts = json.loads(path.read_text())
        assert facts["port"] != 9911
        with urllib.request.urlopen(f"http://127.0.0.1:{facts['port']}/", timeout=30) as response:
            assert response.status == 200
        return facts

    def old_server(self):
        """Seed the restart with a disposable live server and an active waitpid owner."""
        child = subprocess.Popen(
            ["python3", str(self.pane / "server.py")], env=self.env, cwd=self.cwd,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        self.direct_children.append(child)
        self.adopt(child.pid)
        self.record(child.pid)
        self.pidfile.parent.mkdir(parents=True)
        self.pidfile.write_text(str(child.pid))
        return child.pid

    def gone(self, pid):
        self.waiters[pid].join(5)
        assert not self.waiters[pid].is_alive(), "Private child was not reaped"
        assert not Path(f"/proc/{pid}").exists(), "Private child still exists"

    def cleanup(self):
        self.adopt_detached()
        for pid in self.waiters:
            if pid not in self.reaped:
                try:
                    os.kill(pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
        for waiter in self.waiters.values():
            waiter.join(5)
        self.adopt_detached()
        for pid in self.waiters:
            self.waiters[pid].join(5)
            if self.waiters[pid].is_alive():
                os.kill(pid, signal.SIGKILL)
            self.gone(pid)
        for child in self.direct_children:
            child.returncode = os.waitstatus_to_exitcode(self.reaped[child.pid][1])
        for pid in self.wrappers + [row["pid"] for row in self.calls()]:
            assert not Path(f"/proc/{pid}").exists(), "A recorded fixture process survived cleanup"


@pytest.fixture
def service_pane(tmp_path):
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int()
    assert libc.prctl(37, ctypes.byref(previous), 0, 0, 0) == 0  # PR_GET_CHILD_SUBREAPER
    assert libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    pane = PaneFixture(tmp_path)
    try:
        yield pane
    finally:
        try:
            pane.cleanup()
        finally:
            assert libc.prctl(36, previous.value, 0, 0, 0) == 0


@pytest.mark.parametrize(
    "args",
    [
        pytest.param((), id="default-start"),
        pytest.param(("start",), id="explicit-start"),
        pytest.param(("restart", "--max", "7"), id="restart-running-server"),
    ],
)
def test_clean_server_keeps_pid_environment_and_lifecycle(service_pane, args):
    pane = service_pane
    old = pane.old_server() if args and args[0] == "restart" else None
    launched = pane.call(*args)
    assert (launched.returncode, launched.stderr) == (0, "")
    pid = int(pane.pidfile.read_text())
    facts = pane.record(pid)
    assert facts["pid"] == pid
    expected_log = str(pane.home / ".local/state/opencode-companion/transcription-pane.log")
    assert facts["argv"] == [str(pane.pane / "server.py"), "--log-file", expected_log]
    assert Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") == [
        b"python3", str(pane.pane / "server.py").encode(), b"--log-file", expected_log.encode(), b"",
    ]
    # Zero external pipe-logger subprocesses and zero pipe FDs on the detached server.
    assert not any(row["helper"] == "logger" for row in pane.calls())
    fd_targets = [os.readlink(e.path) for e in os.scandir(f"/proc/{pid}/fd")]
    assert not any(t.startswith("pipe:") for t in fd_targets), fd_targets
    assert facts["cwd"] == str(pane.cwd)
    assert facts["kept"] == pane.kept        # the manager's HOME and the declared XDG_STATE_HOME
    assert facts["undeclared_present"] == []  # storage keys and fixture markers stay in the caller
    path = facts["path"].split(os.pathsep)
    assert path[:2] == [f"{pane.home}/.local/bin", f"{pane.home}/.opencode/bin"]
    assert path[2:5] == [f"{pane.home}/bin", "/usr/bin", "/bin"]
    started_line = f"started (pid {pid}): http://127.0.0.1:9911\n"
    if old is None:
        assert launched.stdout == started_line
    else:
        pane.gone(old)
        assert pid != old
        # A restart checks the snapshot's inventory before it stops anything, and reports that build by name.
        lines = launched.stdout.splitlines(keepends=True)
        assert lines[0].startswith("service=manager-app inventory="), lines[0]
        assert lines[0].rstrip().endswith("fallback=false path_skipped=0")
        assert re.fullmatch(
            re.escape(f"stopped (pid {old})\n" + started_line)
            + rf"restarted at \d{{2}}:\d{{2}}:\d{{2}} \(companion {re.escape(str(pane.manifest['commit'])[:8])}, nexus \): open pane tabs resync by themselves; reload the page only for browser-side changes\n",
            "".join(lines[1:]),
        )
        calls = pane.calls()
        gates = [row for row in calls if row["helper"] == "gate"]
        assert [(row["argv"], row["server_pid"]) for row in gates] == [
            (["--max", "7"], old),
            (["--ready", "--expect-companion", str(pane.manifest["commit"])], pid),
        ]
        old_exit = next(index for index, row in enumerate(calls) if row["helper"] == "server exit" and row["pid"] == old)
        new_start = next(index for index, row in enumerate(calls) if row["helper"] == "server" and row["pid"] == pid)
        assert calls.index(gates[0]) < old_exit < new_start < calls.index(gates[1])
    status = pane.call("status")
    assert (status.returncode, status.stdout, status.stderr) == (
        0, f"running (pid {pid}) on http://127.0.0.1:9911\n", "",
    )
    before = pane.calls()
    again = pane.call("start")
    assert (again.returncode, again.stdout, again.stderr) == (
        0, f"already running (pid {pid}) on http://127.0.0.1:9911\n", "",
    )
    assert pane.calls() == before
    assert int(pane.pidfile.read_text()) == pid
    stopped = pane.call("stop")
    assert (stopped.returncode, stopped.stdout, stopped.stderr) == (0, "stopped\n", "")
    assert not pane.pidfile.exists()
    pane.gone(pid)
    inactive = pane.call("status")
    assert (inactive.returncode, inactive.stdout, inactive.stderr) == (0, "not running\n", "")
    print(f"Preserved lifecycle, PID, command line, cwd and named markers: {args or ('default start',)}")
    # Keep this last so the base run also proves the unchanged lifecycle and kept inputs.
    assert sum(facts["identity_present"].values()) == 0, "Caller identity reached the private server"


def test_help_with_real_cleaner_staged_is_inert(service_pane):
    pane = service_pane
    result = pane.call("restart", "--max", "7", "--help")
    assert (result.returncode, result.stdout, result.stderr) == (
        0, f"usage: {pane.script} [start|stop|status|restart [--max SECONDS]]\n", "",
    )
    assert pane.calls() == []
    assert not (pane.home / ".local").exists() and not pane.pidfile.exists()
    assert list(pane.records.iterdir()) == []


def test_detached_launch_closes_inherited_caller_fds_and_strips_bindings(service_pane, tmp_path):
    """Detached start.sh launch closes caller FDs > 2 (e.g. owner.lock), strips CC/AGY bindings, and spawns zero pipes."""
    pane = service_pane
    lock_file = tmp_path / "caller-owner.lock"
    lock_file.write_text("lock", encoding="utf-8")
    raw_fd = os.open(str(lock_file), os.O_RDWR)
    os.set_inheritable(raw_fd, True)
    env = dict(pane.env)
    env["CC_CONTEXT_BINDING"] = "fake-cc-binding-token"
    env["AGY_CONTEXT_BINDING"] = "fake-agy-binding-token"
    try:
        child = subprocess.Popen(
            ["bash", str(pane.script), "start"],
            cwd=pane.cwd,
            env=env,
            pass_fds=(raw_fd,),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        pane.wrappers.append(child.pid)
        try:
            stdout, stderr = child.communicate(timeout=30)
        finally:
            pane.adopt_detached()
        assert (child.returncode, stderr) == (0, ""), (stdout, stderr)
        pid = int(pane.pidfile.read_text())
        pane.record(pid)
        proc_env = Path(f"/proc/{pid}/environ").read_bytes()
        assert b"CC_CONTEXT_BINDING=" not in proc_env
        assert b"AGY_CONTEXT_BINDING=" not in proc_env
        fd_targets = [os.readlink(e.path) for e in os.scandir(f"/proc/{pid}/fd")]
        assert not any("caller-owner.lock" in t for t in fd_targets), fd_targets
        assert not any(t.startswith("pipe:") for t in fd_targets), fd_targets
        assert not any(row["helper"] == "logger" for row in pane.calls())
    finally:
        os.close(raw_fd)
