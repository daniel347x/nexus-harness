"""Real-boundary regressions for Manager App systemd Type=notify startup readiness ([ap:5JE3E2]).

Tests the real boundaries with zero sleep/polling loops and without touching $HOME or live services:
1. scripts/service_env.py + config/native_surface.toml + scripts/oc_native.py preserve and account for NOTIFY_SOCKET.
2. Full ExecStart chain (source_entry.sh -> start.sh serve -> memory_cap_host.py -> service_env.py -> server.py)
   preserves MainPID across every exec/execvpe hop and delivers NOTIFY_SOCKET intact.
3. Real server.py::main() in a real subprocess (main thread for signal.signal(SIGTERM)) emits READY=1 over a real
   AF_UNIX/SOCK_DGRAM NOTIFY_SOCKET after bind+init, lets pane_quiet.ready() succeed immediately on the first call,
   pops NOTIFY_SOCKET from os.environ (while /proc/<pid>/environ retains it), handles broken/unset NOTIFY_SOCKET,
   EADDRINUSE, pre-bind policy error, and graceful main-thread SIGTERM shutdown cleanly.
4. scripts/systemd/oc-manager-app.service declares Type=notify and NotifyAccess=main without WatchdogSec=.
"""
from __future__ import annotations

import errno
import json
import os
from pathlib import Path
import pwd
import shutil
import signal
import socket
import subprocess
import sys
import tempfile

import pytest

PANE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = PANE_DIR.parent
SCRIPTS_DIR = REPO_ROOT / "scripts"
for _p in (str(PANE_DIR), str(SCRIPTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import native_surface  # noqa: E402
import oc_native  # noqa: E402
import published_source  # noqa: E402
import server  # noqa: E402
from test_published_source_fixture import build_published_source_harness  # noqa: E402
from tools import pane_quiet  # noqa: E402


_MANAGER_ENV_STUB = (
    "#!/bin/sh\n"
    "if [ \"$1\" = \"--user\" ] && [ \"$2\" = \"show-environment\" ]; then\n"
    "  printf 'HOME=/home/someone\\nPATH=/usr/bin:/bin\\nLANG=C.UTF-8\\n"
    "TERM=manager-term\\nCLAUDE_CODE_SESSION_ID=manager-session\\n'\n"
    "  exit 0\n"
    "fi\n"
    "echo \"unexpected systemctl invocation: $*\" >&2\n"
    "exit 99\n"
)


def _make_systemctl_stub(tmp_path: Path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    stub = bin_dir / "systemctl"
    stub.write_text(_MANAGER_ENV_STUB, encoding="utf-8")
    stub.chmod(0o755)
    return bin_dir


def _short_sock_dir() -> Path:
    """Create a short ext4 directory under TMPDIR so AF_UNIX sun_path stays well under 108 bytes."""
    return Path(tempfile.mkdtemp(prefix="n-", dir=os.environ.get("TMPDIR") or None))


def _build_snapshots(tmp_path: Path):
    harness = build_published_source_harness(
        tmp_path,
        extra_companion_files={
            "transcription-pane/static/index.html": "<!doctype html><html><body>ok</body></html>\n",
        },
        extra_nexus_files={
            "workflowy-glimpse-cache/marked.min.js": "/* marked */\n",
        },
    )
    store = published_source.SourceStore(
        {
            "opencode-companion": harness.primary,
            "workflowy-nexus-mcp-tools": harness.nexus_primary,
        },
        root=harness.runtime_root,
    )
    c1 = store.materialize("opencode-companion", harness.initial_commit)
    n1 = store.materialize("workflowy-nexus-mcp-tools", harness.initial_nexus_commit)
    return harness, store, c1, n1


_SERVER_MAIN_HARNESS = r"""
import json
import os
from pathlib import Path
import signal
import sys

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
for entry in (cfg["pane_dir"], cfg["scripts_dir"]):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import published_source
import server

real_store = published_source.SourceStore(
    {
        "opencode-companion": Path(cfg["primary"]),
        "workflowy-nexus-mcp-tools": Path(cfg["nexus_primary"]),
    },
    root=Path(cfg["runtime_root"]),
)

server.published_source.identity_from_file = lambda _path: dict(cfg["companion_source"])
server.published_source.SourceStore = lambda: real_store
server.HOST = "127.0.0.1"
server.PORT = int(cfg["port"])

if cfg["mode"] == "policy_error":
    def _bad_policy():
        raise ValueError("invalid Cloudflare configuration")
    server.load_remote_policy = _bad_policy
else:
    server.load_remote_policy = lambda: None

created = []
obs = {"notify_socket_at_serve_forever": "__not_entered__"}
orig_http_server = server.ThreadingHTTPServer
port_file = Path(cfg["port_file"])
ready_pipe_fd = cfg.get("ready_pipe_fd")


class ObservingHTTPServer(orig_http_server):
    def __init__(self, server_address, RequestHandlerClass, bind_and_activate=True):
        created.append(self)
        super().__init__(server_address, RequestHandlerClass, bind_and_activate=bind_and_activate)
        tmp_port = port_file.with_suffix(".tmp")
        tmp_port.write_text(str(self.server_address[1]), encoding="utf-8")
        os.replace(tmp_port, port_file)

    def serve_forever(self, poll_interval=0.05):
        obs["notify_socket_at_serve_forever"] = os.environ.get("NOTIFY_SOCKET")
        if ready_pipe_fd is not None:
            os.write(int(ready_pipe_fd), b"R")
            os.close(int(ready_pipe_fd))
        return super().serve_forever(poll_interval=poll_interval)


server.ThreadingHTTPServer = ObservingHTTPServer

sigterm_before = signal.getsignal(signal.SIGTERM)
result = {
    "rc": None,
    "error_type": None,
    "error_errno": None,
    "error_message": None,
    "server_constructed": 0,
    "socket_closed": None,
    "sigterm_restored": None,
    "notify_socket_at_serve_forever": None,
    "notify_socket_after_main": None,
}
try:
    result["rc"] = server.main([])
except BaseException as exc:
    result["error_type"] = type(exc).__name__
    result["error_errno"] = getattr(exc, "errno", None)
    result["error_message"] = str(exc)
finally:
    result["server_constructed"] = len(created)
    if created:
        sock = getattr(created[0], "socket", None)
        result["socket_closed"] = (sock is None or sock.fileno() == -1)
    result["sigterm_restored"] = (signal.getsignal(signal.SIGTERM) == sigterm_before)
    result["notify_socket_at_serve_forever"] = obs["notify_socket_at_serve_forever"]
    result["notify_socket_after_main"] = os.environ.get("NOTIFY_SOCKET")
    Path(cfg["result_file"]).write_text(json.dumps(result), encoding="utf-8")

sys.exit(0 if result["rc"] == 0 else 1)
"""


def _spawn_server_main(
    tmp_path: Path,
    harness,
    c1,
    *,
    mode: str,
    port: int = 0,
    notify_socket: str | None = None,
    ready_pipe_write_fd: int | None = None,
) -> tuple[subprocess.Popen[str], Path, Path]:
    cfg_path = tmp_path / f"cfg-{mode}.json"
    port_file = tmp_path / f"port-{mode}.txt"
    result_file = tmp_path / f"result-{mode}.json"
    cfg = {
        "pane_dir": str(PANE_DIR),
        "scripts_dir": str(SCRIPTS_DIR),
        "primary": str(harness.primary),
        "nexus_primary": str(harness.nexus_primary),
        "runtime_root": str(harness.runtime_root),
        "companion_source": c1.to_dict(),
        "mode": mode,
        "port": port,
        "port_file": str(port_file),
        "result_file": str(result_file),
        "ready_pipe_fd": ready_pipe_write_fd,
    }
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    env = dict(os.environ)
    if notify_socket is None:
        env.pop("NOTIFY_SOCKET", None)
    else:
        env["NOTIFY_SOCKET"] = notify_socket
    pass_fds = (ready_pipe_write_fd,) if ready_pipe_write_fd is not None else ()
    proc = subprocess.Popen(
        [sys.executable, "-c", _SERVER_MAIN_HARNESS, str(cfg_path)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        pass_fds=pass_fds,
    )
    return proc, port_file, result_file


# ---------------------------------------------------------------------------- 1. service_env + oc_native accounting


def test_service_env_and_oc_native_preserve_and_account_for_notify_socket(tmp_path: Path, monkeypatch) -> None:
    """Real service_env.py preserves NOTIFY_SOCKET for manager-app while stripping runtime vars;
    real oc_native.reading() accounts for NOTIFY_SOCKET with zero service:manager-app item."""
    bin_dir = _make_systemctl_stub(tmp_path)
    planted = {
        "CLAUDE_CODE_SESSION_ID": "leak-claude",
        "OPENCODE_SESSION_ID": "leak-opencode",
        "ANTIGRAVITY_AGENT": "leak-agy",
        "CC_CONTEXT_BINDING": "leak-cc-binding",
        "AGY_CONTEXT_BINDING": "leak-agy-binding",
    }
    probe = [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
    out = subprocess.run(
        [sys.executable, str(SCRIPTS_DIR / "service_env.py"), "--service", "manager-app", *probe],
        env={
            **planted,
            "NOTIFY_SOCKET": "/run/systemd/notify",
            "PATH": str(bin_dir) + os.pathsep + "/usr/bin:/bin",
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    seen = json.loads(out.stdout)

    # Also evaluate real oc_native.reading() against the real native_surface inventory before asserting,
    # so old-code failures clearly report both halves.
    monkeypatch.setattr(oc_native, "DEFAULT_STATE_ROOT", tmp_path / "native-state")
    monkeypatch.setattr(oc_native, "BINARY_PATHS", {})
    monkeypatch.setattr(oc_native, "_load_inventory", lambda: native_surface)
    monkeypatch.setattr(
        oc_native,
        "_read_manager",
        lambda: {"HOME": "/home/someone", "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"},
    )
    monkeypatch.setattr(oc_native, "_service_pids", lambda host_health, *, unread=None: {"manager-app": 4242})
    monkeypatch.setattr(
        oc_native,
        "_read_proc_environ",
        lambda pid: {
            "HOME": "/home/someone",
            "PATH": "/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "NOTIFY_SOCKET": "/run/systemd/notify",
        },
    )
    reading = oc_native.reading(host_health={}, now=1765195260.0)

    leaked = sorted(k for k in planted if k in seen)
    assert leaked == [], f"runtime vars leaked through service_env.py: {leaked}"
    assert seen["HOME"] == pwd.getpwuid(os.getuid()).pw_dir
    assert seen.get("NOTIFY_SOCKET") == "/run/systemd/notify", (
        f"service_env.py stripped NOTIFY_SOCKET; oc_native items={reading['items']}"
    )
    assert reading["unread"] == []
    assert reading["items"] == [], f"oc_native reported unaccounted names for manager-app: {reading['items']}"


# ---------------------------------------------------------------------------- 2. Full ExecStart exec-chain MainPID


def test_start_sh_serve_exec_chain_preserves_mainpid_and_notify_socket(tmp_path: Path) -> None:
    """Real source_entry.sh -> start.sh serve -> memory_cap_host.py -> service_env.py -> server.py
    keeps MainPID invariant across every exec hop and delivers NOTIFY_SOCKET intact."""
    bin_dir = _make_systemctl_stub(tmp_path)
    probe_out = tmp_path / "probe-server.json"
    notify_path = tmp_path / "notify.sock"

    probe_server_py = (
        "import json, os\n"
        "from pathlib import Path\n"
        f"Path({str(probe_out)!r}).write_text(\n"
        "    json.dumps({\n"
        "        'pid': os.getpid(),\n"
        "        'notify_socket': os.environ.get('NOTIFY_SOCKET'),\n"
        "        'env_keys': sorted(os.environ.keys()),\n"
        "    }),\n"
        "    encoding='utf-8',\n"
        ")\n"
    )
    inert_memory_cap_exec = (
        "from _memory_cap_exec_impl import Profile, TOOLS, warn\n\n"
        "def cgroup():\n    return '/init.scope'\n\n"
        "def move_to(*args):\n    raise AssertionError('test fixture must never move a cgroup')\n"
    )

    extra_files: dict[str, str | bytes] = {
        "transcription-pane/start.sh": (PANE_DIR / "start.sh").read_text(encoding="utf-8"),
        "transcription-pane/server.py": probe_server_py,
        "scripts/_published_source_prelude.sh": (SCRIPTS_DIR / "_published_source_prelude.sh").read_text(encoding="utf-8"),
        "scripts/memory_cap_host.py": (SCRIPTS_DIR / "memory_cap_host.py").read_text(encoding="utf-8"),
        "scripts/_memory_cap_exec_impl.py": (SCRIPTS_DIR / "memory_cap_exec.py").read_text(encoding="utf-8"),
        "scripts/memory_cap_exec.py": inert_memory_cap_exec,
        "scripts/engine/__init__.py": (SCRIPTS_DIR / "engine" / "__init__.py").read_text(encoding="utf-8"),
        "scripts/engine/identity.py": (SCRIPTS_DIR / "engine" / "identity.py").read_text(encoding="utf-8"),
        "scripts/engine/state/process.py": (SCRIPTS_DIR / "engine" / "state" / "process.py").read_text(encoding="utf-8"),
        "scripts/service_env.py": (SCRIPTS_DIR / "service_env.py").read_text(encoding="utf-8"),
        "scripts/native_surface.py": (SCRIPTS_DIR / "native_surface.py").read_text(encoding="utf-8"),
        "config/native_surface.toml": (REPO_ROOT / "config" / "native_surface.toml").read_text(encoding="utf-8"),
    }
    harness = build_published_source_harness(tmp_path, extra_companion_files=extra_files)
    # Materialize once via SourceStore so source_entry.sh tests the exact exec path into the bound snapshot.
    store = published_source.SourceStore(
        {"opencode-companion": harness.primary},
        root=harness.runtime_root,
    )
    store.materialize("opencode-companion", harness.initial_commit)

    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '/usr/bin:/bin')}"
    env["OC_PY"] = sys.executable
    env["NOTIFY_SOCKET"] = str(notify_path)
    env["CLAUDE_CODE_SESSION_ID"] = "leak-claude"
    env["OPENCODE_SESSION_ID"] = "leak-opencode"
    env["CC_CONTEXT_BINDING"] = "leak-cc"
    env["AGY_CONTEXT_BINDING"] = "leak-agy"

    proc = subprocess.Popen(
        [
            "/bin/bash",
            str(harness.primary / "scripts" / "source_entry.sh"),
            "transcription-pane/start.sh",
            "--",
            "serve",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    stdout, stderr = proc.communicate(timeout=20)
    assert proc.returncode == 0, f"ExecStart chain failed (rc={proc.returncode}): stdout={stdout!r} stderr={stderr!r}"
    assert probe_out.is_file(), f"probe server.py did not run; stderr={stderr!r}"

    observed = json.loads(probe_out.read_text(encoding="utf-8"))
    assert observed["pid"] == proc.pid, (
        f"MainPID changed across exec chain: spawned={proc.pid}, server={observed['pid']}"
    )
    assert observed["notify_socket"] == str(notify_path), (
        f"NOTIFY_SOCKET did not survive ExecStart chain: observed={observed['notify_socket']!r}"
    )
    for leaked in ("CLAUDE_CODE_SESSION_ID", "OPENCODE_SESSION_ID", "CC_CONTEXT_BINDING", "AGY_CONTEXT_BINDING"):
        assert leaked not in observed["env_keys"], f"runtime var {leaked} leaked into server.py"


# ---------------------------------------------------------------------------- 3. Real server.main() + AF_UNIX + SIGTERM


def test_server_main_notifies_ready_after_bind_and_pane_quiet_succeeds_immediately(
    tmp_path: Path, monkeypatch
) -> None:
    """Real server.main() in a subprocess (main thread) emits READY=1 over a real AF_UNIX/SOCK_DGRAM socket
    only after bind+init, lets pane_quiet.ready() succeed immediately on the first call, pops NOTIFY_SOCKET
    from os.environ (keeping /proc/<pid>/environ intact), and exits 0 on real SIGTERM."""
    harness, _store, c1, n1 = _build_snapshots(tmp_path)
    sock_dir = _short_sock_dir()
    notify_path = sock_dir / "s"
    notify_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    proc = None
    try:
        notify_sock.bind(str(notify_path))
        notify_sock.settimeout(6.0)
        proc, port_file, result_file = _spawn_server_main(
            tmp_path,
            harness,
            c1,
            mode="ready_and_sigterm",
            port=0,
            notify_socket=str(notify_path),
        )

        # Block directly on the real AF_UNIX socket: zero sleep, zero polling loop.
        datagram = notify_sock.recv(1024)
        assert datagram == b"READY=1"

        bound_port = int(port_file.read_text(encoding="utf-8").strip())
        monkeypatch.setattr(pane_quiet, "PANE", f"http://127.0.0.1:{bound_port}")
        # Single immediate readback with zero retry: proves bind+listen and startup state preceded READY=1.
        assert pane_quiet.ready(expect_companion=c1.commit, expect_nexus=n1.commit) == 0

        # Kernel /proc/<pid>/environ still holds NOTIFY_SOCKET (for oc.sh native status accounting).
        proc_env_entries = Path(f"/proc/{proc.pid}/environ").read_bytes().split(b"\0")
        assert f"NOTIFY_SOCKET={notify_path}".encode("utf-8") in proc_env_entries

        # Real main-thread SIGTERM shuts down cleanly and returns exit 0.
        proc.send_signal(signal.SIGTERM)
        stdout, stderr = proc.communicate(timeout=10)
        assert proc.returncode == 0, f"expected clean SIGTERM exit 0, got {proc.returncode}: {stdout!r} {stderr!r}"

        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["rc"] == 0
        assert result["notify_socket_at_serve_forever"] is None, (
            f"NOTIFY_SOCKET must be popped from os.environ after READY=1: {result}"
        )
        assert result["notify_socket_after_main"] is None
        assert result["socket_closed"] is True
        assert result["sigterm_restored"] is True

        # Confirm the bound port is no longer listening after clean shutdown.
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_tcp:
            assert probe_tcp.connect_ex(("127.0.0.1", bound_port)) != 0
    finally:
        notify_sock.close()
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_server_main_broken_notify_socket_raises_oserror_and_closes_listener(tmp_path: Path) -> None:
    """A configured but missing/unbound NOTIFY_SOCKET raises OSError loudly, closes httpd, and restores SIGTERM."""
    harness, _store, c1, _n1 = _build_snapshots(tmp_path)
    sock_dir = _short_sock_dir()
    missing_path = sock_dir / "missing"
    proc = None
    try:
        proc, _port_file, result_file = _spawn_server_main(
            tmp_path,
            harness,
            c1,
            mode="broken_notify",
            port=0,
            notify_socket=str(missing_path),
        )
        stdout, stderr = proc.communicate(timeout=6)
        assert proc.returncode != 0, f"broken NOTIFY_SOCKET must fail loudly: stdout={stdout!r} stderr={stderr!r}"
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["error_type"] in ("FileNotFoundError", "ConnectionRefusedError", "OSError"), result
        assert result["server_constructed"] == 1
        assert result["socket_closed"] is True, f"listener leaked after sd_notify OSError: {result}"
        assert result["sigterm_restored"] is True, f"SIGTERM not restored after sd_notify OSError: {result}"
        assert result["notify_socket_after_main"] == str(missing_path)
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_server_main_unset_notify_socket_starts_cleanly_and_sd_notify_supports_abstract(
    tmp_path: Path, monkeypatch
) -> None:
    """Unset NOTIFY_SOCKET returns False and still starts cleanly; abstract @ sockets work over AF_UNIX."""
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert server.sd_notify("READY=1") is False
    assert server.sd_notify("READY=1", notify_socket="") is False

    # Verify abstract Unix socket support (@name -> \0name) against the real Linux kernel.
    abstract_name = f"oc-test-pane-notify-{os.getpid()}"
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind("\0" + abstract_name)
        sock.settimeout(2.0)
        assert server.sd_notify("READY=1", notify_socket="@" + abstract_name) is True
        assert sock.recv(1024) == b"READY=1"

    harness, _store, c1, n1 = _build_snapshots(tmp_path)
    read_fd, write_fd = os.pipe()
    os.set_inheritable(write_fd, True)
    proc = None
    try:
        proc, port_file, result_file = _spawn_server_main(
            tmp_path,
            harness,
            c1,
            mode="unset_notify",
            port=0,
            notify_socket=None,
            ready_pipe_write_fd=write_fd,
        )
        os.close(write_fd)
        write_fd = -1
        # Wait directly on the pipe written right before serve_forever (zero sleep/polling).
        assert os.read(read_fd, 1) == b"R"
        bound_port = int(port_file.read_text(encoding="utf-8").strip())
        monkeypatch.setattr(pane_quiet, "PANE", f"http://127.0.0.1:{bound_port}")
        assert pane_quiet.ready(expect_companion=c1.commit, expect_nexus=n1.commit) == 0

        proc.send_signal(signal.SIGTERM)
        stdout, stderr = proc.communicate(timeout=10)
        assert proc.returncode == 0, f"unset-notify SIGTERM failed: {stdout!r} {stderr!r}"
        result = json.loads(result_file.read_text(encoding="utf-8"))
        assert result["rc"] == 0
        assert result["socket_closed"] is True
        assert result["sigterm_restored"] is True
    finally:
        os.close(read_fd)
        if write_fd >= 0:
            os.close(write_fd)
        if proc is not None and proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_server_main_bind_failure_and_policy_error_emit_zero_notify(tmp_path: Path) -> None:
    """Bind failure (EADDRINUSE) and pre-bind policy failure never emit READY=1; policy error fails before bind."""
    harness, _store, c1, _n1 = _build_snapshots(tmp_path)
    sock_dir = _short_sock_dir()
    notify_path = sock_dir / "s"
    notify_sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    occupier = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        notify_sock.bind(str(notify_path))
        occupier.bind(("127.0.0.1", 0))
        occupier.listen(1)
        occupied_port = occupier.getsockname()[1]

        # Sub-case (d): EADDRINUSE emits zero datagram.
        proc_bind, _pf1, res1_file = _spawn_server_main(
            tmp_path,
            harness,
            c1,
            mode="eaddrinuse",
            port=occupied_port,
            notify_socket=str(notify_path),
        )
        proc_bind.communicate(timeout=10)
        assert proc_bind.returncode != 0
        res1 = json.loads(res1_file.read_text(encoding="utf-8"))
        assert res1["error_errno"] == errno.EADDRINUSE, res1
        with pytest.raises(BlockingIOError):
            notify_sock.recv(1024, socket.MSG_DONTWAIT)

        # Pre-bind policy error fails BEFORE ThreadingHTTPServer constructs/binds and emits zero datagram.
        proc_pol, _pf2, res2_file = _spawn_server_main(
            tmp_path,
            harness,
            c1,
            mode="policy_error",
            port=0,
            notify_socket=str(notify_path),
        )
        proc_pol.communicate(timeout=10)
        assert proc_pol.returncode != 0
        res2 = json.loads(res2_file.read_text(encoding="utf-8"))
        assert res2["error_type"] == "ValueError", res2
        assert res2["server_constructed"] == 0, f"server bound before load_remote_policy() failed: {res2}"
        with pytest.raises(BlockingIOError):
            notify_sock.recv(1024, socket.MSG_DONTWAIT)
    finally:
        occupier.close()
        notify_sock.close()
        shutil.rmtree(sock_dir, ignore_errors=True)


# ---------------------------------------------------------------------------- 4. Systemd unit template


def test_oc_manager_app_unit_template_is_type_notify_main() -> None:
    """scripts/systemd/oc-manager-app.service declares Type=notify + NotifyAccess=main with no WatchdogSec=."""
    unit_text = (REPO_ROOT / "scripts" / "systemd" / "oc-manager-app.service").read_text(encoding="utf-8")
    lines = [line.strip() for line in unit_text.splitlines()]
    assert "Type=notify" in lines
    assert "NotifyAccess=main" in lines
    assert 'ExecStart=/bin/bash "@REPO@/scripts/source_entry.sh" transcription-pane/start.sh -- serve' in lines
    assert 'ExecStopPost=/bin/bash "@OC_SH@" engine stopped' in lines
    assert "Restart=always" in lines
    assert "WatchdogSec=" not in unit_text
    assert "TimeoutStartSec=" not in unit_text
