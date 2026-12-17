#!/usr/bin/python3 -I
"""Unprivileged shell entry point and storage for the command memory cap."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import select
import signal
import sqlite3
import subprocess
import sys
import syslog
import time
from typing import Any, Callable, Mapping, Protocol
import uuid

_SELF_DIR = str(Path(__file__).resolve().parent)
if _SELF_DIR not in sys.path:
    sys.path.insert(0, _SELF_DIR)

from engine.identity import IdentityRefused, session_identity  # noqa: E402


INSTALL_DIR = Path("/usr/local/lib/oc-memory-cap")
TOOLS = "engine-room-tools"
CGROUP = Path("/sys/fs/cgroup")
GIB = 1024 ** 3
SESSION = (64 * GIB, 80 * GIB, 8 * GIB)
SHARED = (160 * GIB, 192 * GIB, 24 * GIB)
MEMORY_FILES = ("memory.high", "memory.max", "memory.swap.max")
CAP_CONFIG_SCHEMA = "command-memory-cap/1"
CAP_CONFIG_REL = Path("config") / "command_memory_cap.json"
UNKNOWN_SESSION = "not known"
UNKNOWN_SLICE_SUFFIX = "unknown"
REAL_SHELL = "OC_MEMORY_REAL_SHELL"
CLAUDE_ID = "OC_MEMORY_CLAUDE_ID"
CLAUDE_SHELL = "CLAUDE_CODE_SHELL"
CLAUDE_PREVIOUS = "OC_MEMORY_CLAUDE_SHELL_PREVIOUS"
SCOPE = re.compile(r"oc-mem-([a-f0-9]{32})\.scope\Z")
JOB_PATH_RE = re.compile(r'^\s*o\s+"(/org/freedesktop/systemd1/job/[^"]+)"\s*\Z')
BUS = (
    "/usr/bin/sudo", "-n", "/usr/bin/busctl", "--system", "--timeout=infinity", "call",
    "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, at REAL NOT NULL, body TEXT NOT NULL
);
"""


class AttachError(OSError):
    """Raised when systemd scope attachment or cgroup readback fails (fail closed)."""


class SystemdBus(Protocol):
    """Minimal subscribed D-Bus contract required by attach()."""

    kept_results: dict[str, str]
    disconnected: str | None

    def subscribe(self) -> None: ...
    def run_while_dispatching(self, cmd: list[str]) -> tuple[int, str, str]: ...
    def dispatch_pending(self) -> None: ...
    def get_job_state(self, job_path: str) -> str | None: ...
    def wait_for_job(self, job_path: str) -> str: ...
    def close(self) -> None: ...


@dataclass(frozen=True)
class Profile:
    state: Path
    slice: str = TOOLS
    session: tuple[int, int, int] = SESSION
    shared: tuple[int, int, int] = SHARED
    test: bool = False

    @property
    def parent(self) -> str:
        parts = self.slice.split("-")
        return "/" + "/".join("-".join(parts[:i]) + ".slice" for i in range(1, len(parts) + 1))


def cap_config_path() -> Path:
    """Return the single authoritative config/command_memory_cap.json path for this closure or checkout."""
    here = Path(__file__).resolve().parent
    if here.name == "scripts":
        return here.parent / CAP_CONFIG_REL
    return here / CAP_CONFIG_REL


def load_cap_config(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """Read and strictly validate config/command_memory_cap.json; refuse loudly on any error."""
    target = cap_config_path() if path is None else Path(os.fspath(path))
    raw = target.read_text(encoding="utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"{target}: config must be a JSON object")
    if data.get("schema") != CAP_CONFIG_SCHEMA:
        raise ValueError(f"{target}: schema must be {CAP_CONFIG_SCHEMA!r}, got {data.get('schema')!r}")
    install_path = data.get("install_path")
    if not isinstance(install_path, str) or not install_path.strip():
        raise ValueError(f"{target}: install_path must be a non-empty string")
    native_names = data.get("native_names")
    if not isinstance(native_names, list) or not native_names:
        raise ValueError(f"{target}: native_names must be a non-empty list")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in native_names:
        if (
            not isinstance(item, str)
            or not item
            or item != item.strip()
            or "/" in item
            or "\\" in item
            or item in (".", "..")
            or any(ch.isspace() for ch in item)
        ):
            raise ValueError(f"{target}: invalid native_names entry {item!r}")
        if item in seen:
            raise ValueError(f"{target}: duplicate native_names entry {item!r}")
        seen.add(item)
        cleaned.append(item)
    return {
        "schema": CAP_CONFIG_SCHEMA,
        "install_path": install_path,
        "native_names": cleaned,
    }


def aliases(path: str | os.PathLike[str] | None = None) -> tuple[str, ...]:
    """Return the single authoritative shell-alias list from config/command_memory_cap.json."""
    return tuple(load_cap_config(path)["native_names"])


def profile() -> Profile:
    installed = Path(__file__).resolve().parent
    if installed != INSTALL_DIR and installed.parent != INSTALL_DIR / "commits":
        lab = installed / "memory-cap-test.json"
        if lab.is_file():
            data = json.loads(lab.read_text(encoding="utf-8"))
            return Profile(Path(data["state"]), data["slice"], tuple(data["session"]), tuple(data["shared"]), True)
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return Profile(home / ".local/state/opencode-companion/memory-cap")


def connection(config: Profile) -> sqlite3.Connection:
    return sqlite3.connect(config.state / "events.sqlite3")


def initialize(config: Profile) -> None:
    config.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(connection(config)) as db, db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    (config.state / "events.sqlite3").chmod(0o600)


def warn(text: str) -> None:
    line = f"Command memory cap: {text}"
    syslog_error: OSError | None = None
    try:
        syslog.syslog(syslog.LOG_WARNING, line)
    except OSError as error:
        syslog_error = error
    payload = (line + "\n").encode("utf-8", errors="replace")
    if syslog_error is not None:
        payload += f"Command memory cap: syslog failed: {syslog_error}\n".encode("utf-8", errors="replace")
    os.write(2, payload)


def cgroup(pid: str | int = "self") -> str:
    for line in Path(f"/proc/{pid}/cgroup").read_text(encoding="utf-8").splitlines():
        if line.startswith("0::"):
            return line[3:]
    raise OSError("No unified cgroup found")


def move_to(path: str, pid: int) -> None:
    """Migrate only the exact launch PID, not a process group or parent."""
    target = CGROUP / path.lstrip("/") / "cgroup.procs"
    result = subprocess.run(
        ["/usr/bin/sudo", "-n", "/usr/bin/tee", "--", str(target)],
        input=f"{pid}\n",
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )
    if result.returncode:
        raise OSError(result.stderr.strip()[:240] or "could not write cgroup.procs")
    if cgroup(pid) != path:
        raise OSError("the new cgroup did not read back")


def limits_at(path: str) -> tuple[int, ...]:
    directory = CGROUP / path.lstrip("/")
    return tuple(int((directory / name).read_text(encoding="utf-8").strip()) for name in MEMORY_FILES)


def session_slice_key(sid: str | None) -> str:
    """Sanitize an opaque session identifier for systemd slice-name syntax without inferring domain engine."""
    if not sid or sid == UNKNOWN_SESSION:
        return UNKNOWN_SLICE_SUFFIX
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", sid).strip("_")
    if not cleaned:
        return UNKNOWN_SLICE_SUFFIX
    if len(cleaned) > 120:
        digest = hashlib.sha256(sid.encode("utf-8")).hexdigest()[:31]
        cleaned = f"{cleaned[:88]}_{digest}"
    return cleaned


def command_text(argv: list[str]) -> str:
    # Unwrap Claude's shell wrapper when present for notice display text only.
    text = argv[-1] if len(argv) > 1 else argv[0]
    if " && eval " in text and " && pwd -P >|" in text:
        text = text.rsplit(" && pwd -P >|", 1)[0].split(" && eval ", 1)[1]
    text = " ".join("".join(char if char.isprintable() else " " for char in text).split())
    return text if len(text) <= 600 else text[:597] + "..."


def scope_for(config: Profile, sid: str | None, key: str) -> tuple[str, str, str]:
    session = f"{config.slice}-{session_slice_key(sid)}.slice"
    scope = f"oc-mem-{key}.scope"
    return session, scope, f"{config.parent}/{session}/{scope}"


def parse_job_path(stdout: str) -> str:
    match = JOB_PATH_RE.match(stdout)
    if not match:
        raise AttachError(f"memory_cap_unattached: malformed StartTransientUnit reply {stdout.strip()[:200]!r}")
    return match.group(1)


def build_start_transient_cmd(pid: int, session: str, scope: str) -> list[str]:
    # Only systemd's management RPC is privileged; no shell argv, environment, or command is sent to sudo.
    return [
        *BUS,
        "StartTransientUnit",
        "ssa(sv)a(sa(sv))",
        scope,
        "replace",
        "5",
        "PIDs", "au", "1", str(pid),
        "Slice", "s", session,
        "OOMPolicy", "s", "continue",
        "CollectMode", "s", "inactive-or-failed",
        "MemoryAccounting", "b", "true",
        "0",
    ]


class _SystemdDbusClient:
    """Private system D-Bus connection subscribing to systemd JobRemoved with GLib dispatch and zero time limits."""

    def __init__(self) -> None:
        import dbus
        from dbus.mainloop.glib import DBusGMainLoop
        from gi.repository import GLib

        self._dbus = dbus
        self._glib = GLib
        self._context = GLib.MainContext.default()
        self._loop = GLib.MainLoop(self._context)
        self._bus = dbus.SystemBus(mainloop=DBusGMainLoop(), private=True)
        self._manager = dbus.Interface(
            self._bus.get_object("org.freedesktop.systemd1", "/org/freedesktop/systemd1"),
            "org.freedesktop.systemd1.Manager",
        )
        self._subscribed = False
        self._waiting_job: str | None = None
        self.kept_results: dict[str, str] = {}
        self.disconnected: str | None = None

    def _on_job_removed(self, _job_id: Any, job_path: Any, _unit: Any, result: Any) -> None:
        path_str = str(job_path)
        self.kept_results[path_str] = str(result)
        if self._waiting_job == path_str and self._loop.is_running():
            self._loop.quit()

    def _on_disconnected(self, *_args: Any) -> None:
        if self.disconnected is None:
            self.disconnected = "bus connection lost"
        if self._loop.is_running():
            self._loop.quit()

    def _on_name_owner_changed(self, name: Any, _old_owner: Any, new_owner: Any) -> None:
        if str(name) == "org.freedesktop.systemd1" and not str(new_owner):
            if self.disconnected is None:
                self.disconnected = "systemd manager disconnected"
            if self._loop.is_running():
                self._loop.quit()

    def subscribe(self) -> None:
        try:
            self._bus.add_signal_receiver(
                self._on_job_removed,
                signal_name="JobRemoved",
                dbus_interface="org.freedesktop.systemd1.Manager",
                bus_name="org.freedesktop.systemd1",
                path="/org/freedesktop/systemd1",
            )
            self._bus.add_signal_receiver(
                self._on_disconnected,
                signal_name="Disconnected",
                dbus_interface="org.freedesktop.DBus.Local",
                path="/org/freedesktop/DBus/Local",
            )
            self._bus.add_signal_receiver(
                self._on_name_owner_changed,
                signal_name="NameOwnerChanged",
                dbus_interface="org.freedesktop.DBus",
                bus_name="org.freedesktop.DBus",
                path="/org/freedesktop/DBus",
                arg0="org.freedesktop.systemd1",
            )
            self._manager.Subscribe()
            self._subscribed = True
        except self._dbus.DBusException as error:
            raise AttachError(f"memory_cap_unattached: {error.get_dbus_name() or error}") from error

    def run_while_dispatching(self, cmd: list[str]) -> tuple[int, str, str]:
        GLib = self._glib
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert proc.stdout is not None and proc.stderr is not None
        out_fd = proc.stdout.fileno()
        err_fd = proc.stderr.fileno()
        os.set_blocking(out_fd, False)
        os.set_blocking(err_fd, False)
        pidfd = os.pidfd_open(proc.pid)

        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        done = {"stdout": False, "stderr": False, "pid": False}
        watch_ids: dict[str, int | None] = {"stdout": None, "stderr": None, "pid": None}

        def _maybe_quit() -> None:
            if (done["stdout"] and done["stderr"] and done["pid"]) or self.disconnected is not None:
                if self._loop.is_running():
                    self._loop.quit()

        def _drain_pipe(fd: int, chunks: list[bytes], key: str) -> bool:
            while True:
                try:
                    data = os.read(fd, 65536)
                except BlockingIOError:
                    return True
                except OSError:
                    done[key] = True
                    watch_ids[key] = None
                    _maybe_quit()
                    return False
                if not data:
                    done[key] = True
                    watch_ids[key] = None
                    _maybe_quit()
                    return False
                chunks.append(data)

        def _on_stdout(_fd: int, _cond: int) -> bool:
            return _drain_pipe(out_fd, out_chunks, "stdout")

        def _on_stderr(_fd: int, _cond: int) -> bool:
            return _drain_pipe(err_fd, err_chunks, "stderr")

        def _on_pidfd(_fd: int, _cond: int) -> bool:
            done["pid"] = True
            watch_ids["pid"] = None
            _maybe_quit()
            return False

        try:
            watch_ids["stdout"] = GLib.io_add_watch(out_fd, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, _on_stdout)
            watch_ids["stderr"] = GLib.io_add_watch(err_fd, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, _on_stderr)
            watch_ids["pid"] = GLib.io_add_watch(pidfd, GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR, _on_pidfd)
            if self.disconnected is None and not (done["stdout"] and done["stderr"] and done["pid"]):
                self._loop.run()
        finally:
            for wid in watch_ids.values():
                if wid is not None:
                    GLib.source_remove(wid)
            os.close(pidfd)
            if proc.poll() is None:
                proc.terminate()
            returncode = proc.wait()
            for stream, chunks in ((proc.stdout, out_chunks), (proc.stderr, err_chunks)):
                try:
                    rest = stream.read()
                    if rest:
                        chunks.append(rest)
                except OSError:
                    pass
                stream.close()
        return (
            returncode,
            b"".join(out_chunks).decode("utf-8", errors="replace"),
            b"".join(err_chunks).decode("utf-8", errors="replace"),
        )

    def dispatch_pending(self) -> None:
        while self._context.iteration(False):
            pass

    def get_job_state(self, job_path: str) -> str | None:
        try:
            state = self._bus.call_blocking(
                "org.freedesktop.systemd1",
                job_path,
                "org.freedesktop.DBus.Properties",
                "Get",
                "ss",
                ("org.freedesktop.systemd1.Job", "State"),
            )
            return str(state)
        except self._dbus.DBusException as error:
            name = error.get_dbus_name() or ""
            if name == "org.freedesktop.DBus.Error.UnknownObject":
                return None
            if name in (
                "org.freedesktop.DBus.Error.Disconnected",
                "org.freedesktop.DBus.Error.NoReply",
                "org.freedesktop.DBus.Error.NameHasNoOwner",
                "org.freedesktop.DBus.Error.ServiceUnknown",
            ):
                self.disconnected = f"{name}: {error}"
            raise AttachError(f"memory_cap_unattached: {name or error}") from error

    def wait_for_job(self, job_path: str) -> str:
        self.dispatch_pending()
        if job_path in self.kept_results:
            return self.kept_results[job_path]
        if self.disconnected is not None:
            raise AttachError(f"memory_cap_unattached: {self.disconnected}")
        self._waiting_job = job_path
        try:
            while job_path not in self.kept_results and self.disconnected is None:
                self._loop.run()
        finally:
            self._waiting_job = None
        if job_path in self.kept_results:
            return self.kept_results[job_path]
        raise AttachError(f"memory_cap_unattached: {self.disconnected or UNKNOWN_SESSION}")

    def close(self) -> None:
        if self._subscribed and self.disconnected is None:
            try:
                self._manager.Unsubscribe()
            except Exception:
                pass
        self._subscribed = False
        try:
            self._bus.close()
        except Exception:
            pass


# @beacon[
#   id=oc-memory-cap@attach,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Subscribes to systemd JobRemoved before launching privileged replace-mode busctl --timeout=infinity StartTransientUnit while GLib dispatches, keeps every JobRemoved since Subscribe(), resolves unseen jobs with one ordered Properties.Get(State) and an unbounded wait on live jobs, fails closed on bus disconnect or non-done result, and verifies child /proc/<pid>/cgroup once with zero poll or time limit.,
# ]
def attach(
    pid: int,
    session: str,
    scope: str,
    expected: str,
    *,
    bus_factory: Callable[[], SystemdBus] | None = None,
    run_start_unit: Callable[[list[str], SystemdBus], tuple[int, str, str]] | None = None,
) -> None:
    cmd = build_start_transient_cmd(pid, session, scope)
    bus = _SystemdDbusClient() if bus_factory is None else bus_factory()
    try:
        bus.subscribe()
        if run_start_unit is None:
            returncode, stdout, stderr = bus.run_while_dispatching(cmd)
        else:
            returncode, stdout, stderr = run_start_unit(cmd, bus)
        bus.dispatch_pending()
        if bus.disconnected is not None:
            raise AttachError(f"memory_cap_unattached: {bus.disconnected}")
        if returncode != 0:
            detail = (stderr or stdout).strip()[:240] or "systemd could not start the scope"
            raise AttachError(f"memory_cap_unattached: {detail}")
        job_path = parse_job_path(stdout)
        if job_path in bus.kept_results:
            result = bus.kept_results[job_path]
        else:
            state = bus.get_job_state(job_path)
            bus.dispatch_pending()
            if state is None:
                if job_path in bus.kept_results:
                    result = bus.kept_results[job_path]
                else:
                    raise AttachError(f"memory_cap_unattached: {UNKNOWN_SESSION}")
            else:
                result = bus.wait_for_job(job_path)
        if bus.disconnected is not None and result != "done":
            raise AttachError(f"memory_cap_unattached: {bus.disconnected}")
        if result != "done":
            raise AttachError(f"memory_cap_unattached: {result or UNKNOWN_SESSION}")
    finally:
        bus.close()

    actual = cgroup(pid)
    if actual != expected:
        raise AttachError(f"memory_cap_unattached: child cgroup {actual!r} != {expected!r}")


def remember(config: Profile, key: str, body: dict[str, Any]) -> None:
    with closing(connection(config)) as db, db:
        db.execute("INSERT INTO commands VALUES (?, ?, ?)", (key, time.time(), json.dumps(body)))


def kills(fd: int) -> int | None:
    """Return kernel oom_kill + oom_group_kill from memory.events.local, or None (not known) on error."""
    if fd < 0:
        return None
    try:
        values: dict[str, str] = {}
        for row in os.pread(fd, 4096, 0).decode("utf-8").splitlines():
            parts = row.split()
            if len(parts) == 2:
                values[parts[0]] = parts[1]
        if "oom_kill" not in values and "oom_group_kill" not in values:
            return None
        return int(values.get("oom_kill", "0")) + int(values.get("oom_group_kill", "0"))
    except (OSError, ValueError, KeyError):
        return None


# @beacon[
#   id=oc-memory-cap@await_command,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Waits on a capped shell child via pidfd_open and cgroup memory.events.local POLLPRI/POLLERR (logging OSError instead of swallowing), warning OOM strictly on positive kernel oom_kill/oom_group_kill and reporting plain SIGKILL as killed by SIGKILL without notices table or polls.,
# ]
def await_command(pid: int, fd: int, config: Profile, key: str, record: dict[str, Any]) -> int:
    del config, key, record  # independent journal watcher handles Mail notices
    oom_noted = False
    if fd >= 0:
        pidfd = -1
        try:
            pidfd = os.pidfd_open(pid)
            poll = select.poll()
            poll.register(pidfd, select.POLLIN)
            poll.register(fd, select.POLLPRI | select.POLLERR)
            while True:
                changed = dict(poll.poll())
                count = kills(fd)
                if isinstance(count, int) and count > 0 and not oom_noted:
                    oom_noted = True
                    warn("the kernel OOM killer ended a process from this command.")
                if pidfd in changed:
                    break
                if oom_noted or changed.get(fd, 0) & select.POLLHUP:
                    poll.unregister(fd)
        except OSError as error:
            warn(f"cgroup event wait failed while monitoring child {pid}: {error}")
        finally:
            if pidfd >= 0:
                os.close(pidfd)
    _, raw = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(raw)
    if not oom_noted:
        final_count = kills(fd)
        if isinstance(final_count, int) and final_count > 0:
            warn("the kernel OOM killer ended a process from this command.")
        elif code in (-signal.SIGKILL, 128 + signal.SIGKILL):
            warn("killed by SIGKILL")
    return code


# @beacon[
#   id=oc-memory-cap@run_command,
#   slice_labels=opc-basic,opc-claude-seats,opc-runtime-code,
#   kind=ast,
#   comment=Forks a held shell child, records its command row (logging sqlite3.Error and continuing capped), attaches via subscribed replace-mode StartTransientUnit and verifies child /proc/<pid>/cgroup plus shared/session limits and memory.oom.group=0 once; on any failure closes the release pipe so the child exits 125 without exec, reaps it, warns memory_cap_unattached, and returns 126 with zero uncapped path.,
# ]
def run_command(
    argv: list[str],
    env: dict[str, str],
    config: Profile,
    sid: str,
    *,
    identity_error: str | None = None,
    attach_fn: Callable[[int, str, str, str], None] | None = None,
) -> int:
    """Put only the child in the cap; the tool-facing wait process stays outside."""
    key = uuid.uuid4().hex
    session, scope, expected = scope_for(config, sid, key)
    record: dict[str, Any] = {
        "session": sid,
        "command": command_text(argv),
        "scope": expected,
        "session_limits": list(config.session),
        "shared_limits": list(config.shared),
        "test": config.test,
    }
    if identity_error is not None:
        record["identity_error"] = identity_error
    reader, writer = os.pipe2(os.O_CLOEXEC)
    child_signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGQUIT)
    previous: dict[int, Any] = {}
    waiting_signals: list[int] = []
    pid = 0

    def forward(signum: int, _frame: Any) -> None:
        # The engines normally send to the process group. Keep that group unchanged but
        # also handle clients that signal just the native child PID.
        if pid:
            try:
                os.kill(pid, signum)
            except ProcessLookupError:
                pass
        else:
            waiting_signals.append(signum)

    for kind in child_signals:
        previous[kind] = signal.signal(kind, forward)
    pid = os.fork()
    if not pid:
        os.close(writer)
        for kind in (*child_signals, signal.SIGPIPE, signal.SIGXFSZ):
            signal.signal(kind, signal.SIG_DFL)
        try:
            if os.read(reader, 1):
                os.close(reader)
                os.execvpe(argv[0], argv, env)
        except OSError as error:
            os.write(2, (f"{argv[0]}: {error.strerror}\n").encode(errors="replace"))
            os._exit(127 if isinstance(error, FileNotFoundError) else 126)
        os._exit(125)  # refused attach or engine stopped shim before releasing child

    os.close(reader)
    for kind in waiting_signals:
        forward(kind, None)
    fd = -1
    writer_open = True
    try:
        try:
            remember(config, key, record)
        except sqlite3.Error as error:
            warn(f"could not record command identity for session {sid}: {error}.")
        do_attach = attach if attach_fn is None else attach_fn
        try:
            do_attach(pid, session, scope, expected)
            directory = CGROUP / expected.lstrip("/")
            if (
                limits_at(config.parent) != config.shared
                or limits_at(str(Path(expected).parent)) != config.session
                or (directory / "memory.oom.group").read_text(encoding="utf-8").strip() != "0"
            ):
                raise AttachError("memory_cap_unattached: configured memory settings did not read back")
        except (AttachError, OSError, ValueError, subprocess.SubprocessError) as error:
            os.close(writer)
            writer_open = False
            os.waitpid(pid, 0)
            reason = str(error)
            if not reason.startswith("memory_cap_unattached:"):
                reason = f"memory_cap_unattached: {reason}"
            warn(reason)
            return 126
        try:
            fd = os.open(CGROUP / expected.lstrip("/") / "memory.events.local", os.O_RDONLY | os.O_CLOEXEC)
            os.pread(fd, 4096, 0)  # arm notifications before allowing the shell to allocate
        except OSError as error:
            if fd >= 0:
                os.close(fd)
                fd = -1
            warn(f"could not open memory.events.local for {expected}: {error}")
        try:
            os.write(writer, b"1")
        except BrokenPipeError:
            pass  # native cancellation before command start
        finally:
            os.close(writer)
            writer_open = False
        return await_command(pid, fd, config, key, record)
    finally:
        if writer_open:
            os.close(writer)
        if fd >= 0:
            os.close(fd)
        for kind, handler in previous.items():
            signal.signal(kind, handler)


# @beacon[
#   id=oc-memory-cap@shim,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Pure fail-closed shell-alias entry point (/usr/local/lib/oc-memory-cap/commits/<C>/memory_cap_exec.py): validates config/command_memory_cap.json (refusing exit 126 if unreadable), reads I-3 engine.identity.session_identity (running unknown identity capped under engine-room-tools-unknown.slice labelled not known), keeps Route (a) pure memory cap with no halt refusal, and never falls back to uncapped exec.,
# ]
def shim(
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    config_path: str | os.PathLike[str] | None = None,
    profile_fn: Callable[[], Profile] | None = None,
    run_fn: Callable[..., int] | None = None,
) -> None:
    env = dict(os.environ if environ is None else environ)
    real = env.pop(REAL_SHELL, "")
    cid = env.pop(CLAUDE_ID, "")
    old_override = env.pop(CLAUDE_PREVIOUS, "")
    if cid:
        if old_override:
            env[CLAUDE_SHELL] = old_override
        else:
            env.pop(CLAUDE_SHELL, None)
    args = list(sys.argv[1:]) if argv is None else list(argv)
    cmd_argv = [real or "/bin/bash", *args]
    try:
        load_cap_config(config_path)
        config = profile() if profile_fn is None else profile_fn()
    except (OSError, ValueError, KeyError) as error:
        warn(f"memory_cap_unattached: {error}")
        raise SystemExit(126) from error

    identity_error: str | None = None
    try:
        sid = session_identity(env)
    except IdentityRefused as error:
        sid = UNKNOWN_SESSION
        identity_error = error.code

    runner = run_command if run_fn is None else run_fn
    code = runner(cmd_argv, env, config, sid, identity_error=identity_error)
    if code < 0:
        signum = -code
        if signum not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
    raise SystemExit(code)


if __name__ == "__main__":
    shim()
