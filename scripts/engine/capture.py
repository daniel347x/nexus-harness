"""The keeper's capture before a restart (Dan's authorization [ap:16HJLP], on the incident [ap:NQ8WW9]): what a hung
keeper is stuck on, saved before it is restarted, with the standard library alone (this host has no py-spy, gdb or
pyrasite, and needs none).

What a caller learns:

- ``arm(context=…)``, once, inside the keeper (``oc.sh engine run``, before its first pass). SIGUSR2 is then answered
  twice. ``faulthandler`` writes every thread's Python stack from its C signal handler, whatever the interpreter is
  doing (a thread blocked in C, the GIL held elsewhere), into the keeper's spool ``captures/keeper-‹pid›.spool``. It
  chains to a Python handler that, once the main thread runs Python again (a blocking wait it sits in is interrupted and
  runs it at once), appends the Python view between two markers: the keeper's own context (``context()``: its pass, its
  step, that pass's Workflowy deadline), every thread by name with its whole stack, and every loop's pending asyncio
  tasks, each with its await chain down to what it waits on. The handler never takes a lock, never imports and never
  raises into the keeper; a capture of a healthy keeper costs its pass a few milliseconds and changes nothing.
- ``take(candidates, …)``, outside it (``oc.sh engine capture`` and ``oc.sh engine restart``): one capture at a time.
  Each candidate pid (the heartbeat's, systemd's MainPID) is read from /proc, and the first live keeper (its command line
  runs ``oc_engine.py run``: the unit's bash launcher execs Python) is the one. It is signalled only when armed, its
  SigCgt catching SIGUSR2 and its spool present, since SIGUSR2's default action would end it, and through a pidfd, so a
  pid reused since the look is never hit. What the signal added to the spool within ``WAIT`` is copied into a folder of
  its own, ``captures/‹UTC stamp›-pid‹pid›/``: ``faulthandler.txt``, ``python.txt`` and ``capture.json``, the receipt
  (who, what /proc said of the process and each thread, what was produced, or the precise failure). Outcomes: captured
  (the Python view complete) · partial (every thread's C-side stack alone: the main thread ran no Python within WAIT) ·
  failed (nothing: no live keeper, not armed, no dump). ``summary`` names the folder or the failure, never the stacks.

What it hides: the spool and its markers, the signal's route, the wait. The captures folder sits beside the engine's
store (``engine.store.default_path``), outside Git, and is never pruned but for the empty spools of keepers gone.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import faulthandler
import gc
import json
import linecache
import os
from pathlib import Path
import signal
import sys
import threading
import time
import traceback

SIGNAL = signal.SIGUSR2   # SIGUSR1 is the Claude rig host's freeze signal; the keeper answers this one alone
WAIT = 10.0               # seconds after the signal for the Python view (the C dump takes milliseconds)
POLL = 0.05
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
_ARMED: dict = {}         # this process's arming: the spool's descriptor and the keeper's context


def default_folder() -> Path:
    """The captures folder: beside the engine's store (``$OC_ENGINE_DIR`` for tests), never in Git."""
    from .store import default_path
    return default_path().parent / FOLDER


# ---------------------------------------------------------------------------------------------- inside the keeper

# @beacon[
#   id=engine-capture@arm,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Arms the running keeper for a capture before restart ([ap:16HJLP]), once, from oc.sh engine run before its first pass: faulthandler dumps every thread's stack from C into captures/keeper-‹pid›.spool on SIGUSR2, then chains to a Python handler that appends the keeper's context (pass, step, the pass's Workflowy deadline), every thread by name and every loop's pending asyncio tasks with their await chains; never a lock, an import or a raise inside the handler. Prunes empty spools of keepers gone.,
# ]
def arm(*, folder: Path | str | None = None, context=None) -> dict:
    """Make this process answer SIGUSR2 with its capture (the module's first item) → {armed, signal, spool,
    python_view (the Python handler too: only the main thread may install one), error}. ``context`` is called inside the
    handler for the keeper's own facts: it must read plain attributes only, never take a lock."""
    folder = Path(folder) if folder is not None else default_folder()
    spool = folder / SPOOL.format(pid=os.getpid())
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        _prune(folder)
        fd = os.open(spool, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)   # not inherited by children (PEP 446)
    except OSError as error:
        return {"armed": False, "signal": SIGNAL.name, "spool": str(spool), "python_view": False,
                "error": f"{type(error).__name__}: {error}"}
    _ARMED.update(fd=fd, context=context, spool=str(spool))
    python_view = threading.current_thread() is threading.main_thread()
    try:
        if python_view:
            signal.signal(SIGNAL, _on_signal)     # first: faulthandler's C handler chains to it
        faulthandler.register(SIGNAL, file=fd, all_threads=True, chain=python_view)
    except (OSError, RuntimeError, ValueError) as error:
        return {"armed": python_view, "signal": SIGNAL.name, "spool": str(spool), "python_view": python_view,
                "error": f"faulthandler: {type(error).__name__}: {error}"}
    return {"armed": True, "signal": SIGNAL.name, "spool": str(spool), "python_view": python_view, "error": None}


def arm_words(armed: dict) -> str:
    """The service's journal line for its arming."""
    if not armed.get("armed"):
        return (f"⚠️ capture NOT armed ({armed.get('error')}): oc.sh engine restart will say so and restart without a "
                "capture")
    view = ("; its threads by name, pending asyncio tasks and context once its main thread runs Python"
            if armed.get("python_view") else "")
    return (f"capture armed: {armed['signal']} → {armed['spool']} (every thread's stack from C at the signal{view})"
            + (f"; {armed['error']}" if armed.get("error") else ""))


def _on_signal(signum, frame) -> None:
    """The Python view, run on the main thread after faulthandler's dump: never raises into the keeper."""
    fd = _ARMED.get("fd")
    if fd is None:
        return
    try:
        text = _view(frame)
    except Exception as error:  # noqa: BLE001 — a capture never breaks the pass it interrupts
        text = "\n".join([BEGIN, json.dumps({"pid": os.getpid(), "at": time.time(),
                                             "error": f"{type(error).__name__}: {error}"[:500]}), END, ""])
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
    head = {"pid": os.getpid(), "at": time.time(), "threads": threads, "tasks": tasks, "loops": loops,
            "keeper": keeper}
    return "\n".join([BEGIN, json.dumps(head, ensure_ascii=False, sort_keys=True, default=str), "",
                      "## threads (oldest call first)", *thread_lines, "",
                      "## pending asyncio tasks (each with its await chain, outer to inner)", *task_lines, END, ""])


def _threads(frame) -> tuple[int, list[str]]:
    frames = sys._current_frames()
    if frame is not None:
        frames[threading.get_ident()] = frame     # where the main thread was when the signal came, not this handler
    known = dict(getattr(threading, "_active", {}))   # read, never threading.enumerate(): that takes a lock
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
    loops: dict = {}
    for task in pending:
        try:
            loop = task.get_loop()
        except Exception:  # noqa: BLE001
            loop = None
        loops.setdefault(id(loop), (loop, []))[1].append(task)
    lines: list[str] = []
    for loop, tasks in loops.values():
        owner = getattr(loop, "_thread_id", None)
        where = (f"running in thread {known[owner].name}" if owner in known else
                 "not running" if owner is None else f"running in thread ident {owner:#x}")
        lines.append(f"--- loop {_brief(loop)} · {where}")
        for task in tasks:
            lines.append(f"  task {task.get_name()!r}: {_brief(task)}")
            lines.extend(_chain(task.get_coro()))
    if not pending:
        lines.append("(no pending tasks)")
    return len(pending), len(loops), lines


def _pending_tasks(module) -> list:
    """Every loop's pending tasks, from asyncio's own bookkeeping (3.12: ``_scheduled_tasks`` and ``_eager_tasks``, as
    ``asyncio.all_tasks`` reads them, for every loop at once), else every Task the garbage collector holds."""
    found: list = []
    pools = [getattr(module, name, None) for name in ("_scheduled_tasks", "_eager_tasks")]
    if pools[0] is not None and sys.version_info < (3, 14):
        for pool in pools:
            for _ in range(100):
                try:
                    found.extend(list(pool or ()))
                    break
                except RuntimeError:      # it changed size during the copy (another thread): again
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
    """A suspended coroutine's await chain, outer to inner (``task.get_stack`` gives only its outermost frame), down to
    the awaitable it waits on."""
    lines: list[str] = []
    seen: set = set()
    while coro is not None and len(lines) < CHAIN_LIMIT and id(coro) not in seen:
        seen.add(id(coro))
        frame = (getattr(coro, "cr_frame", None) or getattr(coro, "gi_frame", None)
                 or getattr(coro, "ag_frame", None))
        name = getattr(coro, "__qualname__", None) or type(coro).__name__
        if frame is None:
            lines.append(f"    {name} (no frame: finished, or not started)")
            break
        code = frame.f_code
        source = _source(code.co_filename, frame.f_lineno)
        lines.append(f'    File "{code.co_filename}", line {frame.f_lineno}, in {name}'
                     + (f"\n      {source}" if source else ""))
        awaited = (getattr(coro, "cr_await", None) or getattr(coro, "gi_yieldfrom", None)
                   or getattr(coro, "ag_await", None))
        if awaited is None:
            break
        if not any(hasattr(awaited, a) for a in ("cr_frame", "gi_frame", "ag_frame")):
            lines.append("    awaiting " + ("the future its task waits on (wait_for above)"
                                            if type(awaited).__name__ == "FutureIter" else _brief(awaited)))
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
        view = view[os.write(fd, view):]


def _prune(folder: Path) -> None:
    """The empty spools of keepers gone (never signalled): removed at each arming, so one per keeper start never piles
    up. A spool holding a dump is kept."""
    for path in Path(folder).glob(SPOOL.format(pid="*")):
        try:
            pid = int(path.name[len("keeper-"):-len(".spool")])
            if path.stat().st_size == 0 and not _alive(pid):
                path.unlink()
        except (ValueError, OSError):
            continue


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


# ---------------------------------------------------------------------------------------------- outside it

def describe(pid) -> dict:
    """What /proc says of ``pid`` now (no signal, no ptrace): alive (a zombie is not), its command line and state,
    armed (its SigCgt catches SIGUSR2), and each thread's name, state and kernel wait channel."""
    if not pid:
        return {"alive": False, "why": "no pid"}
    base = PROC / str(int(pid))
    try:
        status = dict(line.split(":", 1) for line in (base / "status").read_text(encoding="utf-8",
                                                                                 errors="replace").splitlines()
                      if ":" in line)
        cmdline = [arg.decode("utf-8", "replace") for arg in (base / "cmdline").read_bytes().split(b"\0") if arg]
    except (FileNotFoundError, ProcessLookupError):
        return {"alive": False, "pid": int(pid), "why": f"pid {pid} is not running"}
    except OSError as error:
        return {"alive": False, "pid": int(pid), "why": f"pid {pid}: /proc unreadable ({type(error).__name__})"}
    state = status.get("State", "").strip()
    if state.startswith(("Z", "X")):
        return {"alive": False, "pid": int(pid), "state": state, "why": f"pid {pid} has exited ({state})"}
    try:
        caught = int(status.get("SigCgt", "0").strip() or "0", 16)
    except ValueError:
        caught = 0
    threads = []
    try:
        tasks = sorted((base / "task").iterdir(), key=lambda p: int(p.name))
    except (OSError, ValueError):
        tasks = []
    for task in tasks:
        stat, wchan = _read(task / "stat"), _read(task / "wchan")
        threads.append({"tid": int(task.name), "name": _read(task / "comm"),
                        "state": stat.rsplit(")", 1)[1].split()[0] if ")" in stat else "?",
                        "wchan": wchan if wchan not in ("", "0") else None})
    return {"alive": True, "pid": int(pid), "cmdline": cmdline, "state": state,
            "armed": bool(caught >> (int(SIGNAL) - 1) & 1), "threads": threads}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def is_keeper(seen: dict) -> bool:
    """The service's own process: oc.sh execs ``python … scripts/oc_engine.py run``, so its command line names
    oc_engine.py with ``run`` after it (the minute check's ``check`` and the bash launcher are not it)."""
    args = seen.get("cmdline") or []
    return bool(seen.get("alive")) and any(Path(arg).name == "oc_engine.py" and args[i + 1:i + 2] == ["run"]
                                           for i, arg in enumerate(args))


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


# @beacon[
#   id=engine-capture@take,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=One capture of the keeper from outside it (oc.sh engine capture and restart): the first candidate pid (heartbeat's, then systemd's MainPID) that /proc shows alive and running oc_engine.py run; signalled through a pidfd only when armed (SigCgt catches SIGUSR2 and its spool exists: SIGUSR2's default would end it); what the signal added within WAIT is copied into captures/‹UTC stamp›-pid‹pid›/ (faulthandler.txt, python.txt, capture.json). Outcomes captured · partial (C stacks only) · failed, the precise failure always in the receipt; one capture at a time.,
# ]
def take(candidates, *, folder: Path | str | None = None, why: str = "by hand", facts: dict | None = None,
         wait: float = WAIT, now: float | None = None) -> dict:
    """One capture (the module's second item). ``candidates``: [(source, pid)] in order of trust → the receipt, also
    saved as capture.json in its folder: {at, why, pid, outcome, failure, path, candidates, facts, process,
    signalled_at, faulthandler, python}. Only a busy lock or an unwritable folder leaves no capture.json."""
    folder = Path(folder) if folder is not None else default_folder()
    now = time.time() if now is None else now
    receipt: dict = {"at": now, "why": why, "pid": None, "outcome": FAILED, "failure": None, "path": None,
                     "candidates": [], "facts": facts or {}}
    try:
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    except OSError as error:
        receipt["failure"] = f"the captures folder {folder} cannot be made ({type(error).__name__}: {error})"
        return receipt
    with _alone(folder) as alone:
        if not alone:
            receipt["failure"] = f"another capture is running now ({folder / LOCK}): nothing signalled"
            return receipt
        chosen = _choose(candidates, receipt["candidates"])
        out = _new_folder(folder, now, chosen["pid"] if chosen else None)
        receipt["path"] = str(out)
        if chosen is None:
            receipt["failure"] = "no live keeper process: " + ("; ".join(
                f"{c['from']}: {c['verdict']}" for c in receipt["candidates"]) or "no candidate pid")
        else:
            receipt.update(pid=chosen["pid"], process=chosen)
            _signal_and_copy(receipt, folder, out, wait)
        _save(out, receipt)
    return receipt


def _choose(candidates, said: list) -> dict | None:
    """Each candidate's verdict, one row per process (a pid named by both sources is one row), and the first live
    keeper."""
    chosen, rows = None, {}
    for source, pid in candidates:
        if pid and pid in rows:
            rows[pid]["from"] += f", {source}"
            continue
        seen = describe(pid)
        verdict = ("no pid" if not pid else seen.get("why") if not seen.get("alive") else "the keeper"
                   if is_keeper(seen) else f"pid {pid} is not the keeper (it runs {' '.join(seen['cmdline'])[:160]})")
        row = {"from": source, "pid": pid, "verdict": verdict}
        said.append(row)
        if pid:
            rows[pid] = row
        if chosen is None and verdict == "the keeper":
            chosen = seen
    return chosen


def _signal_and_copy(receipt: dict, folder: Path, out: Path, wait: float) -> None:
    pid, seen = receipt["pid"], receipt["process"]
    spool = folder / SPOOL.format(pid=pid)
    if not seen.get("armed"):
        receipt["failure"] = (f"the keeper (pid {pid}) never armed its capture: it does not catch {SIGNAL.name} (it "
                              "started before the capture landed, or its arming failed: the first journal line of "
                              f"that run says which); not signalled, since {SIGNAL.name} would end it")
        return
    if not spool.exists():
        receipt["failure"] = (f"the keeper (pid {pid}) catches {SIGNAL.name} but has no spool at {spool}: not "
                              "signalled")
        return
    before = spool.stat().st_size
    try:
        _send(pid)
    except OSError as error:   # gone since the look (a pidfd never reaches its successor), or not ours to signal
        receipt["failure"] = f"the signal to pid {pid} failed ({type(error).__name__}: {error})"
        return
    receipt["signalled_at"] = time.time()
    stacks, view = _split(_collect(spool, before, wait))
    complete = END.encode() in view
    if stacks.strip():
        (out / "faulthandler.txt").write_bytes(stacks)
        receipt["faulthandler"] = {"file": "faulthandler.txt", "bytes": len(stacks),
                                   "threads": sum(line.startswith((b"Thread 0x", b"Current thread 0x"))
                                                  for line in stacks.splitlines())}
    if view:
        (out / "python.txt").write_bytes(view)
        receipt["python"] = {"file": "python.txt", "bytes": len(view), "complete": complete, **_counts(view)}
    if complete:
        receipt["outcome"] = CAPTURED
    elif stacks.strip():
        receipt["outcome"] = PARTIAL
        receipt["failure"] = (f"no Python view within {wait:g} s" + (" (it began, unfinished)" if view else "")
                              + ": the keeper's main thread ran no Python code (blocked in C, or the signal reached "
                              "another thread); every thread's stack is in faulthandler.txt")
    else:
        states = ", ".join(f"{t['name']} {t['state']}" + (f" ({t['wchan']})" if t.get("wchan") else "")
                           for t in describe(pid).get("threads") or [])
        receipt["failure"] = f"no dump within {wait:g} s of the signal (its threads: {states or 'unreadable'})"


def _send(pid: int) -> None:
    """SIGUSR2 to exactly ``pid``: through a pidfd opened before /proc is read once more, so a pid reused since the
    look is never signalled (os.kill where this Python has no pidfd)."""
    opener, sender = getattr(os, "pidfd_open", None), getattr(signal, "pidfd_send_signal", None)
    if opener is None or sender is None:
        os.kill(pid, SIGNAL)
        return
    fd = opener(pid)
    try:
        again = describe(pid)
        if not (is_keeper(again) and again.get("armed")):
            raise ProcessLookupError(f"pid {pid} changed since the look: "
                                     f"{again.get('why') or 'no longer the armed keeper'}")
        sender(fd, SIGNAL)
    finally:
        os.close(fd)


def _collect(spool: Path, before: int, wait: float) -> bytes:
    """What the spool gained since ``before``: as soon as the Python view's end marker is in it, else at ``wait``."""
    end, mark = time.monotonic() + max(0.0, wait), END.encode()
    while True:
        try:
            with open(spool, "rb") as f:
                f.seek(before)
                added = f.read(READ_LIMIT)
        except OSError:
            added = b""
        if mark in added or time.monotonic() >= end:
            return added
        time.sleep(POLL)


def _split(added: bytes) -> tuple[bytes, bytes]:
    """faulthandler's dump (everything before the Python view's begin marker) and the Python view (to its end marker,
    or to what there is)."""
    begin = added.find(BEGIN.encode())
    if begin < 0:
        return added, b""
    stacks, view = added[:begin], added[begin:]
    end = view.find(END.encode())
    return stacks, (view[:end + len(END)] + b"\n" if end >= 0 else view)


def _counts(view: bytes) -> dict:
    try:
        head = json.loads(view.split(b"\n", 2)[1])
        return {k: head.get(k) for k in ("threads", "tasks", "loops")} | (
            {"error": head["error"]} if head.get("error") else {})
    except (IndexError, ValueError, AttributeError):
        return {}


def _new_folder(folder: Path, now: float, pid) -> Path:
    base = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now)) + (f"-pid{pid}" if pid else "-nopid")
    out, n = folder / base, 2
    while out.exists():
        out, n = folder / f"{base}-{n}", n + 1
    out.mkdir(mode=0o700)
    return out


def _save(out: Path, receipt: dict) -> None:
    partial = out / f"capture.json.partial-{os.getpid()}"
    with open(partial, "w", encoding="utf-8") as f:
        json.dump(receipt, f, ensure_ascii=False, indent=1, sort_keys=True, default=str)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(partial, 0o600)
    os.replace(partial, out / "capture.json")


def record(receipt: dict, **more) -> None:
    """Add what followed the capture (the restart's outcome) to its capture.json."""
    receipt.update(more)
    if receipt.get("path"):
        _save(Path(receipt["path"]), receipt)


def summary(receipt: dict) -> str:
    """The receipt in one line: the folder and what it holds, or the precise failure; never a stack."""
    pid, path = receipt.get("pid"), receipt.get("path")
    beat = (receipt.get("facts") or {}).get("heartbeat") or {}
    who = f"pid {pid}" + (f", pass {beat['pass']}" if beat.get("pass") and beat.get("pid") == pid else "")
    if receipt.get("outcome") == CAPTURED:
        py = receipt.get("python") or {}
        return (f"Captured the keeper ({who}) → {path}: {py.get('threads')} threads, {py.get('tasks')} pending "
                f"asyncio task(s) in {py.get('loops')} loop(s), its pass and step (python.txt); every thread's C-side "
                "stack (faulthandler.txt)")
    if receipt.get("outcome") == PARTIAL:
        return f"Capture partial for the keeper ({who}) → {path}: {receipt.get('failure')}"
    return f"⚠️ CAPTURE FAILED: {receipt.get('failure')}" + (f" (record: {path}/capture.json)" if path else "")
