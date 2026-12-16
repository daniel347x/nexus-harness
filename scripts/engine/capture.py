"""The keeper's capture before a restart (Dan's authorization [ap:16HJLP], Unit 4 11-s11:93,112,176):
what a hung keeper is stuck on, saved before it is restarted, with the standard library alone.

What a caller learns:

- ``arm(context=…)``, once, inside the keeper (``oc.sh engine run``, before its first pass). Opens
  ``captures/keeper-‹pid›.spool`` (PEP 446 ``O_CLOEXEC``) BEFORE installing ``SIGUSR2``'s Python handler
  and ``faulthandler.register``. ``faulthandler`` writes every thread's Python stack from its C signal
  handler into the spool and chains to a Python handler appending the keeper's context, every thread by
  name, and every loop's pending asyncio tasks with their await chains. Never takes a lock, never imports,
  never raises into the keeper, and performs zero spool pruning.
- ``take(…)``, outside it (``oc.sh engine capture`` and ``oc.sh engine restart``): one capture at a time,
  bound strictly by the 8-step pidfd protocol (``11-s11:112``):
    Precheck: require ``os.pidfd_open`` and ``signal.pidfd_send_signal`` (no ``os.kill`` fallback).
    (1) Read ``P = MainPID`` from ``systemctl show -p MainPID --value oc-engine.service``.
    (2) ``fd = pidfd_open(P, 0)`` held inside ``try: ... finally: close_fd(fd)``.
    (3) Read ``/proc/self/fdinfo/<fd>`` ``Pid:`` == ``P``.
    (4) Re-read ``MainPID`` while ``fd`` stays open == ``P`` (rejects forked/recycled child reuse).
    (5) Re-read ``/proc/self/fdinfo/<fd>`` ``Pid:`` == ``P``.
    (6) Verify ``/proc/<P>/cgroup`` == ``0::/system.slice/oc-engine.service``,
        ``/proc/<P>/status`` ``SigCgt`` catches ``SIGUSR2`` (strict hex parse, never defaulted to 0),
        and ``captures/keeper-<P>.spool`` exists.
    (7) Re-read ``/proc/self/fdinfo/<fd>`` ``Pid:`` == ``P``.
    (8) Send ``SIGUSR2`` through ``pidfd_send_signal(fd, SIGUSR2)``.
  Fails closed on every unreadable ``/proc`` or ``SigCgt`` read. Collects what the signal added to the
  spool via Linux ``inotify`` + ``select`` (event-driven, zero sleep poll loop).
"""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
import ctypes
import fcntl
import faulthandler
import gc
import json
import linecache
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import threading
import time
import traceback
from typing import Any

SIGNAL = signal.SIGUSR2   # SIGUSR1 is the Claude rig host's freeze signal; the keeper answers this one alone
WAIT = 10.0               # seconds after the signal for the Python view (the C dump takes milliseconds)
FOLDER = "captures"       # beside the engine's store
SPOOL = "keeper-{pid}.spool"
LOCK = ".capture.lock"
BEGIN = "=== keeper capture: python view ==="
END = "=== end of the keeper capture's python view ==="
READ_LIMIT = 32 << 20     # bytes one capture copies from the spool at most
TASKS_LIMIT = 500         # pending tasks one view lists at most
CHAIN_LIMIT = 40          # coroutine frames of one task's await chain
CAPTURED, PARTIAL, FAILED = "captured", "partial", "failed"
PROC = Path("/proc")
UNIT_NAME = "oc-engine.service"
EXPECTED_CGROUP = f"0::/system.slice/{UNIT_NAME}"

# Structured failure codes (11-s11:112)
CAPTURE_PIDFD_UNSUPPORTED = "capture_pidfd_unsupported"
CAPTURE_NO_MAIN_PID = "capture_no_main_pid"
CAPTURE_TARGET_UNBOUND = "capture_target_unbound"
CAPTURE_NOT_ARMED = "capture_not_armed"
CAPTURE_PROC_UNREADABLE = "capture_proc_unreadable"

# Linux inotify constants (x86_64/arm64 ABI)
_IN_MODIFY = 0x00000002
_IN_CLOSE_WRITE = 0x00000008
_IN_NONBLOCK = 0o0004000
_IN_CLOEXEC = 0o2000000

_UNSET: Any = object()
_ARMED: dict[str, Any] = {}  # this process's arming: the spool's descriptor and the keeper's context


class CaptureBindingError(Exception):
    """Structured fail-closed refusal during the 8-step pidfd capture binding."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


def default_folder() -> Path:
    """The captures folder: beside the engine's store (``$OC_ENGINE_DIR`` for tests), never in Git."""
    from .store import default_path

    return default_path().parent / FOLDER


# ---------------------------------------------------------------------------------------------- inside the keeper

# @beacon[
#   id=engine-capture@arm,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Arms the running keeper for a capture before restart (11-s11:93,112): opens captures/keeper-<pid>.spool (O_CLOEXEC, zero pruning) BEFORE installing SIGUSR2's Python handler and faulthandler.register; never takes a lock, imports, or raises inside the handler.,
# ]
def arm(*, folder: Path | str | None = None, context=None) -> dict[str, Any]:
    """Open ``captures/keeper-<pid>.spool`` (O_CLOEXEC) BEFORE installing SIGUSR2 handlers (zero pruning)."""
    folder_path = Path(folder) if folder is not None else default_folder()
    spool = folder_path / SPOOL.format(pid=os.getpid())
    try:
        folder_path.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Open the spool BEFORE installing SIGUSR2 (PEP 446 sets O_CLOEXEC automatically).
        fd = os.open(spool, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError as error:
        return {
            "armed": False,
            "signal": SIGNAL.name,
            "spool": str(spool),
            "python_view": False,
            "error": f"{type(error).__name__}: {error}",
        }
    _ARMED.update(fd=fd, context=context, spool=str(spool))
    python_view = threading.current_thread() is threading.main_thread()
    previous_handler = None
    try:
        if python_view:
            previous_handler = signal.signal(SIGNAL, _on_signal)  # first: faulthandler's C handler chains to it
        faulthandler.register(SIGNAL, file=fd, all_threads=True, chain=python_view)
    except (OSError, RuntimeError, ValueError) as error:
        if python_view and previous_handler is not None:
            try:
                signal.signal(SIGNAL, previous_handler)
            except (OSError, RuntimeError, ValueError):
                pass
        try:
            os.close(fd)
        except OSError:
            pass
        _ARMED.clear()
        return {
            "armed": False,
            "signal": SIGNAL.name,
            "spool": str(spool),
            "python_view": False,
            "error": f"faulthandler: {type(error).__name__}: {error}",
        }
    return {
        "armed": True,
        "signal": SIGNAL.name,
        "spool": str(spool),
        "python_view": python_view,
        "error": None,
    }


def arm_words(armed: dict[str, Any]) -> str:
    """The service's journal line for its arming."""
    if not armed.get("armed"):
        return (
            f"⚠️ capture NOT armed ({armed.get('error')}): oc.sh engine restart will say so and restart without a "
            "capture"
        )
    view = (
        "; its threads by name, pending asyncio tasks and context once its main thread runs Python"
        if armed.get("python_view")
        else ""
    )
    return (
        f"capture armed: {armed['signal']} → {armed['spool']} (every thread's stack from C at the signal{view})"
        + (f"; {armed['error']}" if armed.get("error") else "")
    )


def _on_signal(signum, frame) -> None:
    """The Python view, run on the main thread after faulthandler's dump: never raises into the keeper."""
    fd = _ARMED.get("fd")
    if fd is None:
        return
    try:
        text = _view(frame)
    except Exception as error:  # noqa: BLE001 — a capture never breaks the pass it interrupts
        text = "\n".join(
            [
                BEGIN,
                json.dumps({"pid": os.getpid(), "at": time.time(), "error": f"{type(error).__name__}: {error}"[:500]}),
                END,
                "",
            ]
        )
    try:
        _write(fd, text)
    except OSError:
        pass


def _view(frame) -> str:
    context = _ARMED.get("context")
    try:
        keeper = context() if context is not None else None
    except Exception as error:  # noqa: BLE001 — said in the view, never raised
        keeper = {"error": f"{type(error).__name__}: {error}"[:300]}
    threads, thread_lines = _threads(frame)
    tasks, loops, task_lines = _tasks()
    head = {
        "pid": os.getpid(),
        "at": time.time(),
        "threads": threads,
        "tasks": tasks,
        "loops": loops,
        "keeper": keeper,
    }
    return "\n".join(
        [
            BEGIN,
            json.dumps(head, ensure_ascii=False, sort_keys=True, default=str),
            "",
            "## threads (oldest call first)",
            *thread_lines,
            "",
            "## pending asyncio tasks (each with its await chain, outer to inner)",
            *task_lines,
            END,
            "",
        ]
    )


def _threads(frame) -> tuple[int, list[str]]:
    frames = sys._current_frames()
    if frame is not None:
        frames[threading.get_ident()] = frame  # where the main thread was when the signal came, not this handler
    known = dict(getattr(threading, "_active", {}))  # read, never threading.enumerate(): that takes a lock
    main = threading.main_thread().ident
    lines: list[str] = []
    for ident, top in frames.items():
        thread = known.get(ident)
        marks = [f"ident {ident:#x}"]
        if thread is not None and getattr(thread, "native_id", None):
            marks.append(f"tid {thread.native_id}")
        if thread is not None and thread.daemon:
            marks.append("daemon")
        if ident == main:
            marks.append("main")
        lines.append(f"--- thread {thread.name if thread is not None else '?'} ({', '.join(marks)})")
        lines.extend(line.rstrip("\n") for line in traceback.format_stack(top))
    return len(frames), lines


def _tasks() -> tuple[int, int, list[str]]:
    module = sys.modules.get("asyncio.tasks")
    if module is None:
        return 0, 0, ["(asyncio is not loaded in this process: no tasks)"]
    pending = _pending_tasks(module)
    known = dict(getattr(threading, "_active", {}))
    loops: dict[int, tuple[Any, list[Any]]] = {}
    for task in pending:
        try:
            loop = task.get_loop()
        except Exception:  # noqa: BLE001
            loop = None
        loops.setdefault(id(loop), (loop, []))[1].append(task)
    lines: list[str] = []
    for loop, tasks in loops.values():
        owner = getattr(loop, "_thread_id", None)
        where = (
            f"running in thread {known[owner].name}"
            if owner in known
            else "not running"
            if owner is None
            else f"running in thread ident {owner:#x}"
        )
        lines.append(f"--- loop {_brief(loop)} · {where}")
        for task in tasks:
            lines.append(f"  task {task.get_name()!r}: {_brief(task)}")
            lines.extend(_chain(task.get_coro()))
    if not pending:
        lines.append("(no pending tasks)")
    return len(pending), len(loops), lines


def _pending_tasks(module) -> list[Any]:
    """Every loop's pending tasks, from asyncio's own bookkeeping else every Task in gc."""
    found: list[Any] = []
    pools = [getattr(module, name, None) for name in ("_scheduled_tasks", "_eager_tasks")]
    if pools[0] is not None and sys.version_info < (3, 14):
        for pool in pools:
            for _ in range(100):
                try:
                    found.extend(list(pool or ()))
                    break
                except RuntimeError:  # changed size during copy (another thread): retry copy
                    continue
    else:
        kind = getattr(module, "Task", None)
        found = [o for o in gc.get_objects() if kind is not None and isinstance(o, kind)]
    pending, seen = [], set()
    for task in found:
        if id(task) in seen:
            continue
        seen.add(id(task))
        try:
            if not task.done():
                pending.append(task)
        except Exception:  # noqa: BLE001
            continue
    return pending[:TASKS_LIMIT]


def _chain(coro) -> list[str]:
    """A suspended coroutine's await chain, outer to inner, down to the awaitable it waits on."""
    lines: list[str] = []
    seen: set[int] = set()
    while coro is not None and len(lines) < CHAIN_LIMIT and id(coro) not in seen:
        seen.add(id(coro))
        frame = (
            getattr(coro, "cr_frame", None)
            or getattr(coro, "gi_frame", None)
            or getattr(coro, "ag_frame", None)
        )
        name = getattr(coro, "__qualname__", None) or type(coro).__name__
        if frame is None:
            lines.append(f"    {name} (no frame: finished, or not started)")
            break
        code = frame.f_code
        source = _source(code.co_filename, frame.f_lineno)
        lines.append(
            f'    File "{code.co_filename}", line {frame.f_lineno}, in {name}'
            + (f"\n      {source}" if source else "")
        )
        awaited = (
            getattr(coro, "cr_await", None)
            or getattr(coro, "gi_yieldfrom", None)
            or getattr(coro, "ag_await", None)
        )
        if awaited is None:
            break
        if not any(hasattr(awaited, a) for a in ("cr_frame", "gi_frame", "ag_frame")):
            lines.append(
                "    awaiting "
                + (
                    "the future its task waits on (wait_for above)"
                    if type(awaited).__name__ == "FutureIter"
                    else _brief(awaited)
                )
            )
            break
        coro = awaited
    return lines


def _source(filename: str, lineno: int) -> str:
    try:
        return linecache.getline(filename, lineno).strip()
    except Exception:  # noqa: BLE001
        return ""


def _brief(obj) -> str:
    try:
        return repr(obj)[:400]
    except Exception as error:  # noqa: BLE001
        return f"<{type(obj).__name__}: repr failed: {type(error).__name__}>"


def _write(fd: int, text: str) -> None:
    view = memoryview(text.encode("utf-8", "replace"))
    while view:
        view = view[os.write(fd, view) :]


# ---------------------------------------------------------------------------------------------- outside it

def _default_read_main_pid(unit: str = UNIT_NAME) -> int:
    """Read live MainPID directly from ``systemctl show -p MainPID --value <unit>`` (fail closed)."""
    cmd = ["systemctl", "show", "-p", "MainPID", "--value", unit]
    try:
        done = subprocess.run(cmd, capture_output=True, text=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"systemctl show failed ({type(error).__name__}: {error})") from None
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[:240] or f"exit {done.returncode}"
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"systemctl show failed: {detail}")
    raw = (done.stdout or "").strip()
    if not raw.isdigit():
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"invalid MainPID for {unit}: {raw!r}")
    pid = int(raw)
    if pid <= 0:
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"{unit} has no live MainPID ({pid})")
    return pid


def _default_read_proc_file(path: Path | str) -> str:
    """Read a /proc text file strictly (never swallows OSError or UnicodeDecodeError)."""
    return Path(path).read_text(encoding="utf-8")


def _read_proc_strict(proc_reader: Callable[[Path | str], str], path: Path) -> str:
    try:
        text = proc_reader(path)
    except (OSError, UnicodeDecodeError) as error:
        raise CaptureBindingError(
            CAPTURE_PROC_UNREADABLE,
            f"cannot read {path} ({type(error).__name__}: {error})",
        ) from None
    if not isinstance(text, str):
        raise CaptureBindingError(CAPTURE_PROC_UNREADABLE, f"non-string /proc read for {path}: {type(text).__name__}")
    return text


def _parse_fdinfo_pid(text: str, fd: int) -> int:
    for line in text.splitlines():
        if line.startswith("Pid:"):
            raw = line[len("Pid:") :].strip()
            try:
                return int(raw)
            except ValueError:
                raise CaptureBindingError(
                    CAPTURE_PROC_UNREADABLE,
                    f"unparseable Pid in /proc/self/fdinfo/{fd}: {line!r}",
                ) from None
    raise CaptureBindingError(CAPTURE_PROC_UNREADABLE, f"missing Pid line in /proc/self/fdinfo/{fd}")


def _parse_sigcgt(text: str, pid: int) -> int:
    for line in text.splitlines():
        if line.startswith("SigCgt:"):
            raw = line[len("SigCgt:") :].strip()
            if not raw:
                raise CaptureBindingError(CAPTURE_PROC_UNREADABLE, f"empty SigCgt in /proc/{pid}/status")
            try:
                return int(raw, 16)
            except ValueError:
                raise CaptureBindingError(
                    CAPTURE_PROC_UNREADABLE,
                    f"unparseable SigCgt in /proc/{pid}/status: {raw!r}",
                ) from None
    raise CaptureBindingError(CAPTURE_PROC_UNREADABLE, f"missing SigCgt in /proc/{pid}/status")


def _parse_single_cgroup_line(text: str, pid: int) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) != 1:
        raise CaptureBindingError(
            CAPTURE_TARGET_UNBOUND,
            f"expected single cgroup line in /proc/{pid}/cgroup, got {len(lines)}: {lines!r}",
        )
    return lines[0]


def describe(
    pid: Any,
    *,
    read_proc_file: Callable[[Path | str], str] | None = None,
) -> dict[str, Any]:
    """Diagnostic-only /proc summary for ``pid``; fails closed on unreadable /proc or SigCgt (zero swallows)."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return {"alive": False, "pid": pid, "armed": None, "why": "no pid"}
    proc_reader = _default_read_proc_file if read_proc_file is None else read_proc_file
    base = PROC / str(pid)
    try:
        status_text = proc_reader(base / "status")
    except (FileNotFoundError, ProcessLookupError):
        return {"alive": False, "pid": pid, "armed": None, "why": f"pid {pid} is not running"}
    except (OSError, UnicodeDecodeError) as error:
        return {
            "alive": None,
            "pid": pid,
            "armed": None,
            "error_code": CAPTURE_PROC_UNREADABLE,
            "why": f"pid {pid}: /proc/{pid}/status unreadable ({type(error).__name__}: {error})",
        }

    status = dict(line.split(":", 1) for line in status_text.splitlines() if ":" in line)
    state = status.get("State", "").strip()
    if state.startswith(("Z", "X")):
        return {"alive": False, "pid": pid, "state": state, "armed": None, "why": f"pid {pid} has exited ({state})"}

    try:
        caught = _parse_sigcgt(status_text, pid)
    except CaptureBindingError as error:
        return {
            "alive": True,
            "pid": pid,
            "state": state,
            "armed": None,
            "error_code": error.code,
            "why": error.message,
        }

    threads: list[dict[str, Any]] = []
    threads_error: str | None = None
    try:
        tasks = sorted((base / "task").iterdir(), key=lambda p: int(p.name))
    except (OSError, ValueError) as error:
        tasks = []
        threads_error = f"{type(error).__name__}: {error}"
    for task in tasks:
        t_row: dict[str, Any] = {"tid": int(task.name)}
        try:
            t_row["name"] = proc_reader(task / "comm").strip()
        except (OSError, UnicodeDecodeError):
            t_row["name"] = "not known"
        try:
            stat_text = proc_reader(task / "stat").strip()
            t_row["state"] = stat_text.rsplit(")", 1)[1].split()[0] if ")" in stat_text else "not known"
        except (OSError, UnicodeDecodeError, IndexError):
            t_row["state"] = "not known"
        try:
            wchan_text = proc_reader(task / "wchan").strip()
            t_row["wchan"] = wchan_text if wchan_text not in ("", "0") else None
        except (OSError, UnicodeDecodeError):
            t_row["wchan"] = "not known"
        threads.append(t_row)

    out: dict[str, Any] = {
        "alive": True,
        "pid": pid,
        "state": state,
        "armed": bool(caught & (1 << (int(SIGNAL) - 1))),
        "threads": threads,
    }
    if threads_error is not None:
        out["threads_error"] = threads_error
    return out


@contextmanager
def _alone(folder: Path):
    """One capture at a time (two operators, or a capture and a restart): a second finds the lock held."""
    with open(Path(folder) / LOCK, "a", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _send(
    *,
    folder: Path,
    read_main_pid: Callable[[], int] | None = None,
    pidfd_open: Callable[[int, int], int] | None = _UNSET,
    pidfd_send_signal: Callable[..., Any] | None = _UNSET,
    read_proc_file: Callable[[Path | str], str] | None = None,
    close_fd: Callable[[int], Any] = os.close,
) -> tuple[int, Path, int]:
    """Execute the exact 8-step pidfd capture binding (11-s11:112); returns ``(pid, spool, before_bytes)``."""
    opener = getattr(os, "pidfd_open", None) if pidfd_open is _UNSET else pidfd_open
    sender = getattr(signal, "pidfd_send_signal", None) if pidfd_send_signal is _UNSET else pidfd_send_signal
    if opener is None or sender is None:
        raise CaptureBindingError(
            CAPTURE_PIDFD_UNSUPPORTED,
            "os.pidfd_open and signal.pidfd_send_signal are required (no os.kill fallback)",
        )

    main_pid_reader = _default_read_main_pid if read_main_pid is None else read_main_pid
    proc_reader = _default_read_proc_file if read_proc_file is None else read_proc_file

    # Step 1: P = MainPID from systemctl show -p MainPID --value oc-engine.service.
    try:
        pid = main_pid_reader()
    except CaptureBindingError:
        raise
    except Exception as error:  # noqa: BLE001 — fail closed on unreadable MainPID source
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"MainPID read failed ({type(error).__name__}: {error})") from None
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        raise CaptureBindingError(CAPTURE_NO_MAIN_PID, f"invalid MainPID: {pid!r}")

    # Step 2: fd = pidfd_open(P, 0); hold fd in try/finally so it ALWAYS closes on every path.
    try:
        fd = opener(pid, 0)
    except OSError as error:
        raise CaptureBindingError(
            CAPTURE_TARGET_UNBOUND,
            f"pidfd_open({pid}, 0) failed ({type(error).__name__}: {error})",
        ) from None
    if isinstance(fd, bool) or not isinstance(fd, int) or fd < 0:
        raise CaptureBindingError(CAPTURE_TARGET_UNBOUND, f"pidfd_open({pid}, 0) returned invalid fd: {fd!r}")

    fdinfo_path = PROC / "self" / "fdinfo" / str(fd)
    try:
        # Step 3: /proc/self/fdinfo/<fd> Pid: equals P.
        pid_step3 = _parse_fdinfo_pid(_read_proc_strict(proc_reader, fdinfo_path), fd)
        if pid_step3 != pid:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 3 fdinfo Pid {pid_step3} != MainPID {pid}",
            )

        # Step 4: re-read MainPID while fd stays open; must still equal P (rejects forked/recycled child reuse).
        try:
            pid_recheck = main_pid_reader()
        except CaptureBindingError as error:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 4 MainPID recheck failed: {error.message}",
            ) from None
        except Exception as error:  # noqa: BLE001
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 4 MainPID recheck failed ({type(error).__name__}: {error})",
            ) from None
        if isinstance(pid_recheck, bool) or not isinstance(pid_recheck, int) or pid_recheck != pid:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 4 MainPID changed from {pid} to {pid_recheck!r} while pidfd was open",
            )

        # Step 5: re-read /proc/self/fdinfo/<fd> Pid: equals P.
        pid_step5 = _parse_fdinfo_pid(_read_proc_strict(proc_reader, fdinfo_path), fd)
        if pid_step5 != pid:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 5 fdinfo Pid {pid_step5} != MainPID {pid}",
            )

        # Step 6: /proc/<P>/cgroup == 0::/system.slice/oc-engine.service, /proc/<P>/status SigCgt catches SIGUSR2,
        # and captures/keeper-<P>.spool exists.
        cgroup_line = _parse_single_cgroup_line(_read_proc_strict(proc_reader, PROC / str(pid) / "cgroup"), pid)
        if cgroup_line != EXPECTED_CGROUP:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 6 cgroup mismatch for pid {pid}: got {cgroup_line!r}, expected {EXPECTED_CGROUP!r}",
            )
        sigcgt = _parse_sigcgt(_read_proc_strict(proc_reader, PROC / str(pid) / "status"), pid)
        if (sigcgt & (1 << (int(SIGNAL) - 1))) == 0:
            raise CaptureBindingError(
                CAPTURE_NOT_ARMED,
                f"pid {pid} does not catch {SIGNAL.name} (SigCgt={sigcgt:#x}); not signalled",
            )
        spool = folder / SPOOL.format(pid=pid)
        if not spool.is_file():
            raise CaptureBindingError(
                CAPTURE_NOT_ARMED,
                f"pid {pid} catches {SIGNAL.name} but has no spool at {spool}; not signalled",
            )

        # Step 7: re-read /proc/self/fdinfo/<fd> Pid: equals P.
        pid_step7 = _parse_fdinfo_pid(_read_proc_strict(proc_reader, fdinfo_path), fd)
        if pid_step7 != pid:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"step 7 fdinfo Pid {pid_step7} != MainPID {pid}",
            )

        try:
            before = spool.stat().st_size
        except OSError as error:
            raise CaptureBindingError(
                CAPTURE_NOT_ARMED,
                f"cannot stat spool {spool} before signal ({type(error).__name__}: {error})",
            ) from None

        # Step 8: signal via pidfd_send_signal(fd, SIGUSR2) only (never os.kill).
        try:
            sender(fd, SIGNAL)
        except OSError as error:
            raise CaptureBindingError(
                CAPTURE_TARGET_UNBOUND,
                f"pidfd_send_signal(fd={fd}, {SIGNAL.name}) failed ({type(error).__name__}: {error})",
            ) from None
        return pid, spool, before
    finally:
        try:
            close_fd(fd)
        except OSError:
            pass


# @beacon[
#   id=engine-capture@take,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One diagnostic capture of oc-engine.service via exact 8-step pidfd binding (11-s11:112): requires pidfd_open + pidfd_send_signal (no kill fallback), verifies MainPID + fdinfo + MainPID recheck + fdinfo + cgroup + strict SigCgt + spool + fdinfo before signalling, closes fd in finally, collects spool additions via Linux inotify (event-driven, zero sleep), and saves faulthandler.txt/python.txt/capture.json.,
# ]
def take(
    *,
    folder: Path | str | None = None,
    why: str = "by hand",
    facts: dict[str, Any] | None = None,
    wait: float = WAIT,
    now: float | None = None,
    read_main_pid: Callable[[], int] | None = None,
    pidfd_open: Callable[[int, int], int] | None = _UNSET,
    pidfd_send_signal: Callable[..., Any] | None = _UNSET,
    read_proc_file: Callable[[Path | str], str] | None = None,
    close_fd: Callable[[int], Any] = os.close,
) -> dict[str, Any]:
    """Run one 8-step pidfd-bound capture of ``oc-engine.service`` and save its receipt folder."""
    folder_path = Path(folder) if folder is not None else default_folder()
    ts = time.time() if now is None else float(now)
    receipt: dict[str, Any] = {
        "at": ts,
        "why": why,
        "pid": None,
        "outcome": FAILED,
        "failure": None,
        "failure_code": None,
        "path": None,
        "facts": dict(facts) if facts else {},
    }
    try:
        folder_path.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as error:
        receipt["failure"] = f"the captures folder {folder_path} cannot be made ({type(error).__name__}: {error})"
        return receipt

    with _alone(folder_path) as alone:
        if not alone:
            receipt["failure"] = f"another capture is running now ({folder_path / LOCK}): nothing signalled"
            return receipt

        try:
            pid, spool, before = _send(
                folder=folder_path,
                read_main_pid=read_main_pid,
                pidfd_open=pidfd_open,
                pidfd_send_signal=pidfd_send_signal,
                read_proc_file=read_proc_file,
                close_fd=close_fd,
            )
        except CaptureBindingError as error:
            out = _new_folder(folder_path, ts, None)
            receipt["path"] = str(out)
            receipt["failure_code"] = error.code
            receipt["failure"] = f"{error.code}: {error.message}"
            _save(out, receipt)
            return receipt

        out = _new_folder(folder_path, ts, pid)
        receipt["pid"] = pid
        receipt["path"] = str(out)
        receipt["signalled_at"] = time.time()
        if read_proc_file is None:
            receipt["process"] = describe(pid)

        stacks, view = _split(_collect(spool, before, wait))
        complete = END.encode() in view
        if stacks.strip():
            (out / "faulthandler.txt").write_bytes(stacks)
            receipt["faulthandler"] = {
                "file": "faulthandler.txt",
                "bytes": len(stacks),
                "threads": sum(
                    line.startswith((b"Thread 0x", b"Current thread 0x")) for line in stacks.splitlines()
                ),
            }
        if view:
            (out / "python.txt").write_bytes(view)
            receipt["python"] = {"file": "python.txt", "bytes": len(view), "complete": complete, **_counts(view)}
        if complete:
            receipt["outcome"] = CAPTURED
        elif stacks.strip():
            receipt["outcome"] = PARTIAL
            receipt["failure"] = (
                f"no Python view within {wait:g} s"
                + (" (it began, unfinished)" if view else "")
                + ": the keeper's main thread ran no Python code (blocked in C, or the signal reached "
                "another thread); every thread's stack is in faulthandler.txt"
            )
        else:
            seen = describe(pid, read_proc_file=read_proc_file)
            states = ", ".join(
                f"{t['name']} {t['state']}" + (f" ({t['wchan']})" if t.get("wchan") else "")
                for t in seen.get("threads") or []
            )
            receipt["failure"] = f"no dump within {wait:g} s of the signal (its threads: {states or 'not known'})"
        _save(out, receipt)
    return receipt


def _collect(spool: Path, before: int, wait: float) -> bytes:
    """What the spool gained since ``before``: event-driven via Linux inotify + select (zero sleep)."""
    deadline = time.monotonic() + max(0.0, wait)
    mark = END.encode()

    def _read_added() -> bytes:
        with open(spool, "rb") as f:
            f.seek(before)
            return f.read(READ_LIMIT)

    try:
        added = _read_added()
    except OSError:
        return b""
    if mark in added or wait <= 0.0:
        return added

    libc = ctypes.CDLL(None, use_errno=True)
    ifd = int(libc.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC))
    if ifd < 0:
        return added
    try:
        wd = int(libc.inotify_add_watch(ifd, os.fsencode(spool), _IN_MODIFY | _IN_CLOSE_WRITE))
        if wd < 0:
            return added
        # Re-read immediately after registering the watch so writes between initial read and add_watch are caught.
        added = _read_added()
        if mark in added:
            return added
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0.0:
                return _read_added()
            ready, _, _ = select.select([ifd], [], [], remaining)
            if ready:
                try:
                    os.read(ifd, 4096)
                except BlockingIOError:
                    pass
            added = _read_added()
            if mark in added or not ready:
                return added
    except OSError:
        return added
    finally:
        try:
            os.close(ifd)
        except OSError:
            pass


def _split(added: bytes) -> tuple[bytes, bytes]:
    """faulthandler's dump (before BEGIN) and the Python view (through END, or what arrived)."""
    begin = added.find(BEGIN.encode())
    if begin < 0:
        return added, b""
    stacks, view = added[:begin], added[begin:]
    end = view.find(END.encode())
    return stacks, (view[: end + len(END)] + b"\n" if end >= 0 else view)


def _counts(view: bytes) -> dict[str, Any]:
    try:
        head = json.loads(view.split(b"\n", 2)[1])
        return {k: head.get(k) for k in ("threads", "tasks", "loops")} | (
            {"error": head["error"]} if head.get("error") else {}
        )
    except (IndexError, ValueError, AttributeError):
        return {}


def _new_folder(folder: Path, now: float, pid: int | None) -> Path:
    base = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + (f"-pid{pid}" if pid else "-nopid")
    out, n = folder / base, 2
    while out.exists():
        out, n = folder / f"{base}-{n}", n + 1
    out.mkdir(mode=0o700)
    return out


def _save(out: Path, receipt: dict[str, Any]) -> None:
    partial = out / f"capture.json.partial-{os.getpid()}"
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(receipt, f, ensure_ascii=False, indent=1, sort_keys=True, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(partial, 0o600)
    os.replace(partial, out / "capture.json")


def record(receipt: dict[str, Any], **more: Any) -> None:
    """Add what followed the capture (the restart's outcome) to its capture.json."""
    receipt.update(more)
    if receipt.get("path"):
        _save(Path(receipt["path"]), receipt)


def summary(receipt: dict[str, Any]) -> str:
    """The receipt in one line: the folder and what it holds, or the precise failure; never a stack."""
    pid, path = receipt.get("pid"), receipt.get("path")
    who = f"pid {pid}" if pid else "no pid"
    if receipt.get("outcome") == CAPTURED:
        py = receipt.get("python") or {}
        return (
            f"Captured the keeper ({who}) → {path}: {py.get('threads')} threads, {py.get('tasks')} pending "
            f"asyncio task(s) in {py.get('loops')} loop(s), its pass and step (python.txt); every thread's C-side "
            "stack (faulthandler.txt)"
        )
    if receipt.get("outcome") == PARTIAL:
        return f"Capture partial for the keeper ({who}) → {path}: {receipt.get('failure')}"
    return f"⚠️ CAPTURE FAILED: {receipt.get('failure')}" + (f" (record: {path}/capture.json)" if path else "")
