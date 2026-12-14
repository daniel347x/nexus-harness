#!/usr/bin/python3 -I
"""Unprivileged shell entry point and storage for the command memory cap."""
from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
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
import uuid


INSTALL_DIR = Path("/usr/local/lib/oc-memory-cap")
TOOLS = "engine-room-tools"
CGROUP = Path("/sys/fs/cgroup")
GIB = 1024 ** 3
SESSION = (64 * GIB, 80 * GIB, 8 * GIB)
SHARED = (160 * GIB, 192 * GIB, 24 * GIB)
MEMORY_FILES = ("memory.high", "memory.max", "memory.swap.max")
ALIASES = ("bash", "zsh", "sh", "pwsh", "powershell", "cmd", "shell")
REAL_SHELL = "OC_MEMORY_REAL_SHELL"
CLAUDE_ID = "OC_MEMORY_CLAUDE_ID"
CLAUDE_SHELL = "CLAUDE_CODE_SHELL"
CLAUDE_PREVIOUS = "OC_MEMORY_CLAUDE_SHELL_PREVIOUS"
SCOPE = re.compile(r"oc-mem-([a-f0-9]{32})\.scope\Z")
SID = re.compile(r"ses_[a-zA-Z0-9]{1,100}\Z")
CUID = re.compile(r"cc-[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}\Z")
BUS = (
    "/usr/bin/sudo", "-n", "/usr/bin/busctl", "--system", "--timeout=2s", "call",
    "org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS commands (
    id TEXT PRIMARY KEY, at REAL NOT NULL, body TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notices (
    id TEXT PRIMARY KEY, at REAL NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'pending', receipt TEXT
);
"""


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


def profile() -> Profile:
    installed = Path(__file__).resolve().parent
    if installed != INSTALL_DIR:
        lab = installed / "memory-cap-test.json"
        if lab.is_file():
            data = json.loads(lab.read_text())
            return Profile(Path(data["state"]), data["slice"], tuple(data["session"]), tuple(data["shared"]), True)
    home = Path(pwd.getpwuid(os.getuid()).pw_dir)
    return Profile(home / ".local/state/opencode-companion/memory-cap")


def connection(config: Profile) -> sqlite3.Connection:
    return sqlite3.connect(config.state / "events.sqlite3", timeout=0.5)


def initialize(config: Profile) -> None:
    config.state.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(connection(config)) as db, db:
        db.execute("PRAGMA journal_mode = WAL")
        db.executescript(SCHEMA)
    (config.state / "events.sqlite3").chmod(0o600)


def warn(text: str) -> None:
    line = f"Command memory cap: {text}"
    try:
        syslog.syslog(syslog.LOG_WARNING, line)
    except OSError:
        pass
    try:
        os.write(2, (line + "\n").encode("utf-8", errors="replace"))
    except OSError:
        pass


def cgroup(pid: str | int = "self") -> str:
    for line in Path(f"/proc/{pid}/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            return line[3:]
    raise OSError("No unified cgroup found")


def move_to(path: str, pid: int) -> None:
    """Migrate only the exact launch PID, not a process group or parent."""
    target = CGROUP / path.lstrip("/") / "cgroup.procs"
    result = subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/tee", "--", str(target)],
                            input=f"{pid}\n", stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, timeout=3)
    if result.returncode:
        raise OSError(result.stderr.strip()[:240] or "could not write cgroup.procs")
    if cgroup(pid) != path:
        raise OSError("the new cgroup did not read back")


def limits_at(path: str) -> tuple[int, ...]:
    directory = CGROUP / path.lstrip("/")
    return tuple(int((directory / name).read_text().strip()) for name in MEMORY_FILES)


def session_key(backend: str, sid: str) -> str:
    if backend == "claude" and CUID.fullmatch(sid):
        return "claude_" + sid[3:].replace("-", "")
    if backend == "opencode" and SID.fullmatch(sid):
        return "opencode_" + sid
    raise ValueError("No valid native conversation ID")


def command_text(argv: list[str], backend: str) -> str:
    # Claude embeds the authored command inside its shell setup and cwd readback.
    text = argv[-1] if len(argv) > 1 else argv[0]
    if backend == "claude" and " && eval " in text and " && pwd -P >|" in text:
        text = text.rsplit(" && pwd -P >|", 1)[0].split(" && eval ", 1)[1]
    text = " ".join("".join(char if char.isprintable() else " " for char in text).split())
    return text if len(text) <= 600 else text[:597] + "..."


def scope_for(config: Profile, backend: str, sid: str, key: str) -> tuple[str, str, str]:
    session = f"{config.slice}-{session_key(backend, sid)}.slice"
    scope = f"oc-mem-{key}.scope"
    return session, scope, f"{config.parent}/{session}/{scope}"


def attach(pid: int, session: str, scope: str, expected: str) -> None:
    # Only systemd's management RPC is privileged; no shell argv, environment, or command is sent to sudo.
    done = subprocess.run(
        [*BUS, "StartTransientUnit", "ssa(sv)a(sa(sv))", scope, "fail",
         "5", "PIDs", "au", "1", str(pid), "Slice", "s", session, "OOMPolicy", "s", "continue",
         "CollectMode", "s", "inactive-or-failed", "MemoryAccounting", "b", "true", "0"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
    )
    if done.returncode:
        raise OSError((done.stderr or done.stdout).strip()[:240] or "systemd could not start the scope")
    deadline = time.monotonic() + 1
    while cgroup(pid) != expected:
        if time.monotonic() >= deadline:
            raise OSError("systemd did not confirm membership")
        time.sleep(0.01)


def remember(config: Profile, key: str, body: dict) -> None:
    with closing(connection(config)) as db, db:
        db.execute("INSERT INTO commands VALUES (?, ?, ?)", (key, time.time(), json.dumps(body)))


def observed(config: Profile, key: str, at: float, body: dict) -> None:
    # The kernel journal, systemd's scope journal, and a surviving shell observer can all witness the same kill.
    with closing(connection(config)) as db, db:
        db.execute("INSERT OR IGNORE INTO notices (id, at, body) VALUES (?, ?, ?)",
                   (key, at, json.dumps(body)))


def read_notice(config: Profile, key: str) -> str | None:
    with closing(connection(config)) as db:
        row = db.execute("SELECT state FROM notices WHERE id = ?", (key,)).fetchone()
    return row[0] if row else None


def kills(fd: int) -> int:
    try:
        values = dict(row.split() for row in os.pread(fd, 4096, 0).decode().splitlines())
        return int(values["oom_kill"])
    except (OSError, ValueError, KeyError):
        # The last command process may have exited and systemd already removed the empty cgroup.
        return 0


def inline_notice(config: Profile, key: str, record: dict, *, witnessed: bool) -> bool:
    """Wait briefly on the notice receipt only after an OOM witness or an otherwise ambiguous SIGKILL."""
    state = None
    try:
        if witnessed:
            observed(config, key, time.time(), {**record, "source": "memory.events.local"})
        deadline = time.monotonic() + (4 if witnessed else 0.5)
        while True:
            state = read_notice(config, key)
            if state == "admitted" or time.monotonic() >= deadline:
                break
            time.sleep(0.05)
    except sqlite3.Error:
        pass
    if not (state or witnessed):
        return False
    if state == "admitted":
        aftermath = "the Manager's route accepted the notice"
    elif state == "sending":
        aftermath = "the watcher is checking whether the Manager's route accepted the notice"
    elif state:
        aftermath = "the notice for the Manager is queued"
    else:
        aftermath = "the independent watcher will look for the kill"
    warn(f"the kernel killed a process from this command; {aftermath}.")
    return True


# @beacon[
#   id=oc-memory-cap@await_command,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Waits on a capped shell child via pidfd_open and cgroup memory.events.local POLLPRI/POLLERR (kills() coerces OSError to 0), triggering inline_notice (INSERT OR IGNORE into events.sqlite3 + 50ms poll up to 4s, swallowing sqlite3.Error) and preserving exit status.,
# ]
def await_command(pid: int, fd: int, config: Profile, key: str, record: dict) -> int:
    noted = False
    if fd >= 0:
        # cgroup files notify on POLLPRI/POLLERR. pidfd wakes this observer without a periodic per-command poll.
        pidfd = -1
        try:
            pidfd = os.pidfd_open(pid)
            poll = select.poll()
            poll.register(pidfd, select.POLLIN)
            poll.register(fd, select.POLLPRI | select.POLLERR)
            while True:
                changed = dict(poll.poll())
                if kills(fd) and not noted:
                    noted = inline_notice(config, key, record, witnessed=True)
                if pidfd in changed:
                    break
                if noted or changed.get(fd, 0) & select.POLLHUP:
                    poll.unregister(fd)
        except OSError:
            pass
        finally:
            if pidfd >= 0:
                os.close(pidfd)
    _, raw = os.waitpid(pid, 0)
    code = os.waitstatus_to_exitcode(raw)
    if not noted:
        witnessed = fd >= 0 and bool(kills(fd))
        if witnessed or code in (-signal.SIGKILL, 128 + signal.SIGKILL):
            inline_notice(config, key, record, witnessed=witnessed)
    return code


# @beacon[
#   id=oc-memory-cap@run_command,
#   slice_labels=opc-basic,opc-claude-seats,opc-runtime-code,
#   kind=ast,
#   comment=Allocates a fresh uuid4().hex per-command scope (oc-mem-<key>.scope) under engine-room-tools-<backend>_<sid>.slice, records it in events.sqlite3 (swallowing sqlite3.Error), attaches via sudo -n busctl StartTransientUnit (OOMPolicy=continue, 1s cgroup poll) and verifies limits, falling back to uncapped execution in origin cgroup on attach or limit-readback error.,
# ]
def run_command(argv: list[str], env: dict[str, str], config: Profile, backend: str, sid: str) -> int:
    """Put only the child in the cap; the tool-facing wait process stays outside."""
    key = uuid.uuid4().hex
    session, scope, expected = scope_for(config, backend, sid, key)
    record = {"backend": backend, "session": sid, "command": command_text(argv, backend),
              "scope": expected, "session_limits": config.session, "shared_limits": config.shared,
              "test": config.test}
    reader, writer = os.pipe2(os.O_CLOEXEC)
    child_signals = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGQUIT)
    previous = {}
    waiting_signals = []
    pid = 0

    def forward(signum, _frame):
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
        os._exit(125)  # the engine stopped its shim before it released the child

    os.close(reader)
    for kind in waiting_signals:
        forward(kind, None)
    fd = -1
    try:
        try:
            remember(config, key, record)
        except sqlite3.Error as error:
            warn(f"could not record command identity for {backend} {sid}: {error}.")
        origin = None
        try:
            origin = cgroup(pid)
            attach(pid, session, scope, expected)
            directory = CGROUP / expected.lstrip("/")
            if (limits_at(config.parent) != config.shared or limits_at(str(Path(expected).parent)) != config.session
                    or (directory / "memory.oom.group").read_text().strip() != "0"):
                raise OSError("the configured memory settings did not read back")
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            if origin:
                try:
                    if cgroup(pid) == expected:
                        move_to(origin, pid)
                except (OSError, subprocess.SubprocessError) as move_error:
                    warn(f"could not restore the command's original cgroup ({move_error}).")
            warn(f"attachment not confirmed for {backend} {sid}; running the command once without waiting "
                 f"for the cap ({error}).")
        else:
            try:
                fd = os.open(CGROUP / expected.lstrip("/") / "memory.events.local", os.O_RDONLY | os.O_CLOEXEC)
                os.pread(fd, 4096, 0)  # arm notifications before allowing the shell to allocate
            except OSError:
                pass  # the journal watcher remains independent
        try:
            os.write(writer, b"1")
        except BrokenPipeError:
            pass  # native cancellation before command start
        finally:
            os.close(writer)
        return await_command(pid, fd, config, key, record)
    finally:
        if fd >= 0:
            os.close(fd)
        for kind, handler in previous.items():
            signal.signal(kind, handler)


# @beacon[
#   id=oc-memory-cap@shim,
#   slice_labels=opc-basic,opc-runtime-code,
#   kind=ast,
#   comment=Installed shell-alias entry point (/usr/local/lib/oc-memory-cap/commits/<C>/memory_cap_exec.py): resolves session identity by ambient env precedence (OC_MEMORY_CLAUDE_ID over OPENCODE_SESSION_ID; no Neon hook), falling back to uncapped os.execvpe when session id is absent or invalid.,
# ]
def shim() -> None:
    env = dict(os.environ)
    real = env.pop(REAL_SHELL, "")
    cid = env.pop(CLAUDE_ID, "")
    old_override = env.pop(CLAUDE_PREVIOUS, "")
    ocid = env.get("OPENCODE_SESSION_ID", "")
    if cid:
        if old_override:
            env[CLAUDE_SHELL] = old_override
        else:
            env.pop(CLAUDE_SHELL, None)
    backend, sid = ("claude", cid) if cid else ("opencode", ocid)
    argv = [real or "/bin/bash", *sys.argv[1:]]
    try:
        if not sid:
            os.execvpe(argv[0], argv, env)  # a native terminal or a probe, not an agent tool
        session_key(backend, sid)
        config = profile()
    except (OSError, ValueError, KeyError) as error:
        warn(f"attachment unavailable; running the original shell once ({error}).")
        os.execvpe(argv[0], argv, env)
    code = run_command(argv, env, config, backend, sid)
    if code < 0:
        signum = -code
        if signum not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)
    raise SystemExit(code)


if __name__ == "__main__":
    shim()
