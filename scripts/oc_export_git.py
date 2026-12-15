#!/usr/bin/env python3
"""nexus-data's committer: exact paths, never a status, two locks (run.lock + writer.lock), foreground priority.

The export never walks the working tree (on E: through WSL every file costs a slow call, and the tree grows by about
90,000 files a year). It adds the paths it wrote, removes the paths it removed, reads what is committed from the object
store (`ls-tree`, `grep` on HEAD), and asks `diff --cached` whether anything changed. A run that changed nothing makes
no commit.

Locks (P4 rev 2.8 §11c S10.1/S10.2, drvfs-safe S10.5 fix-forward):
- ``run.lock`` and ``writer.lock`` live in ``.git/nexus-export-locks/`` (outside ``.git/nexus-export/``) so
  renaming ``.git/nexus-export/`` to ``.git/nexus-export.retired/`` on WSL drvfs never holds an open lock
  descriptor inside the renamed directory (avoiding NTFS ``EACCES``).
- ``run.lock`` serializes one export run at a time (tick + sweep, checkpoint, export now). Foreground writers never
  take it.
- ``writer.lock`` is held only for an apply or request drain. Callers enter strictly through ``Repo.foreground()``
  (writes a live waiting mark in ``.git/nexus-export/waiting/`` before opening ``writer.lock``, takes a blocking
  flock, verifies ``RETIRED`` + inode) or ``Repo.bulk()`` (yields immediately whenever a live waiting mark stands,
  polling every 50 ms until clear).
- ``Repo.housekeeping()`` runs ``git gc --auto`` (plain ``gc`` for the view clone) at idle priority without holding ``writer.lock`` or ``run.lock``,
  backed by ``core.filesRefLockTimeout=10000`` and ``core.packedRefsTimeout=10000``.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import threading
import time

from oc_export_layout import GITATTRIBUTES, NEXUSIGNORE, REPO_README

GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}
IDENTITY = ("nexus-data export", "nexus-data@localhost")
REF_LOCK_TIMEOUT_MS = "10000"
RETIRED_MAX_HOPS = 2
DOUBLE_RETIRED_RETRY_S = 0.5
DOUBLE_RETIRED_POLL_S = 0.05
BULK_YIELD_POLL_S = 0.05

_WAIT_MARK_LOCK = threading.Lock()
_WAIT_MARK_COUNTS: dict[Path, int] = {}


class GitError(RuntimeError):
    pass


class Busy(RuntimeError):
    """Another writer holds the repository, or double-RETIRED blocked resolution."""


def proc_start_time(pid: int) -> str | None:
    """The shared process witness's start tick as a string (the form stored in wait marks and claims), or None for
    an absent, exited or zombie process. ``oc_export_relocate`` keeps reading a synthetic /proc with its own read."""
    from proc_witness import proc_witness
    seen = proc_witness(int(pid)) if isinstance(pid, int) else None
    return str(seen["start_ticks"]) if seen else None


def proc_boot_id() -> str | None:
    """This boot's id, recorded beside a new start tick so a start tick reused after a reboot cannot match."""
    from proc_witness import boot_id
    return boot_id()


def proc_alive(pid: int, start_time: str, boot_id: str | None = None) -> bool:
    """True iff pid is alive, not a zombie, and carries the exact recorded start tick; a recorded boot id (new
    records) must be this boot's. A legacy record without one still proves the start tick on this boot."""
    from proc_witness import witness_matches
    return witness_matches({"pid": pid, "start_ticks": start_time, "boot_id": boot_id}) is True


def _read_retired(nx_path: Path) -> Path | None:
    """If .git/nexus-export is a RETIRED regular file, parse and return its target repo Path; else None."""
    try:
        st = os.lstat(nx_path)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    try:
        raw = nx_path.read_text(encoding="utf-8").strip()
    except OSError as error:
        raise Busy(f"unreadable RETIRED marker at {nx_path}: {error}") from None
    if not raw:
        raise Busy(f"empty RETIRED marker at {nx_path}")
    target = None
    if raw.startswith("{"):
        try:
            data = json.loads(raw)
        except ValueError as error:
            raise Busy(f"malformed RETIRED JSON at {nx_path}: {error}") from None
        if isinstance(data, dict):
            target = data.get("target") or data.get("repository") or data.get("path")
    else:
        for line in raw.splitlines():
            stripped = line.strip()
            if stripped:
                target = stripped
                break
    if not target or not isinstance(target, str):
        raise Busy(f"RETIRED marker at {nx_path} carries no target path")
    return Path(target)


def _resolve_retired_once(repo_path: Path, max_hops: int = RETIRED_MAX_HOPS) -> tuple[Path, bool]:
    """Follow up to max_hops RETIRED regular-file redirects. Returns (resolved_path, is_double_retired)."""
    cur = Path(repo_path)
    hops = 0
    while True:
        nx = cur / ".git" / "nexus-export"
        target = _read_retired(nx)
        if target is None:
            return cur, False
        if hops >= max_hops:
            return cur, True
        if target == cur:
            return cur, True
        cur = target
        hops += 1


def _flock_blocking(handle, timeout: float | None = None, *, label: str = "nexus-data") -> None:
    """Acquire exclusive flock without polling: fast LOCK_NB try, then genuine blocking LOCK_EX.

    When timeout is finite, a daemon thread blocks in LOCK_EX so wakeup is immediate on release;
    if the deadline expires first, the thread closes ``handle`` immediately if/when LOCK_EX returns.
    """
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return
    except BlockingIOError:
        pass
    if timeout is not None and timeout <= 0:
        raise Busy(f"another writer holds {label}") from None
    if timeout is None:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return
    acquired = threading.Event()
    guard = threading.Lock()
    state = {"abandoned": False, "error": None}

    def waiter():
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except BaseException as exc:  # noqa: BLE001
            with guard:
                state["error"] = exc
                abandoned = state["abandoned"]
                acquired.set()
            if abandoned:
                with contextlib.suppress(OSError):
                    handle.close()
            return
        with guard:
            abandoned = state["abandoned"]
            if not abandoned:
                acquired.set()
        if abandoned:
            with contextlib.suppress(OSError):
                handle.close()

    thread = threading.Thread(target=waiter, name="nexus-flock-wait", daemon=True)
    thread.start()
    if not acquired.wait(timeout):
        with guard:
            if not acquired.is_set():
                state["abandoned"] = True
                err = Busy(f"another writer holds {label}")
                err._handle_abandoned = True
                raise err from None
    if state["error"] is not None:
        raise state["error"]


def _acquire_wait_mark(waiting_dir: Path) -> Path:
    """Write .git/nexus-export/waiting/<pid>-<start_time>~<boot_id> before opening writer.lock. The boot suffix is
    new; a reader still accepts a legacy name without it."""
    pid = os.getpid()
    start_time = proc_start_time(pid) or "0"
    boot = proc_boot_id()
    stem = f"{pid}-{start_time}" + (f"~{boot}" if boot else "")
    waiting_dir.mkdir(parents=True, exist_ok=True)
    mark = waiting_dir / stem
    with _WAIT_MARK_LOCK:
        count = _WAIT_MARK_COUNTS.get(mark, 0)
        if count == 0 or not mark.exists():
            side = waiting_dir / f".{stem}.{threading.get_ident()}.tmp"
            side.write_text(f"{pid} {start_time} {boot or ''}\n", encoding="ascii")
            os.replace(side, mark)
        _WAIT_MARK_COUNTS[mark] = count + 1
    return mark


def _release_wait_mark(mark: Path | None) -> None:
    if mark is None:
        return
    with _WAIT_MARK_LOCK:
        count = _WAIT_MARK_COUNTS.get(mark, 0)
        if count <= 1:
            _WAIT_MARK_COUNTS.pop(mark, None)
            with contextlib.suppress(OSError):
                mark.unlink()
        else:
            _WAIT_MARK_COUNTS[mark] = count - 1


def _same_inode(handle, path: Path) -> bool:
    try:
        fd_stat = os.fstat(handle.fileno())
        disk_stat = os.stat(path)
    except OSError:
        return False
    return (fd_stat.st_dev, fd_stat.st_ino) == (disk_stat.st_dev, disk_stat.st_ino)


# @beacon[
#   id=oc-export-git@Repo,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=nexus-data's committer: exact paths only (add, rm, mv), never a status or a working-tree walk; two locks in dedicated .git/nexus-export-locks/ (outside .git/nexus-export/ for drvfs-safe S10.5 retirement: run_lock for one export run at a time, writer.lock entered only through foreground() and bulk() with waiting marks, blocking flock, RETIRED 2-hop redirect and post-flock RETIRED/inode verification); sets core.filesRefLockTimeout and core.packedRefsTimeout to 10000 ms; housekeeping runs idle-priority git gc outside both locks, automatic for the writable repo and plain gc for the view clone; ancestry request-trailer lookup and latest Journal-Through lookup.,
# ]
class Repo:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = None
        self._run_lock = None
        self._timeouts_ensured = False
        self.last_wait_s: float = 0.0

    # ------------------------------------------------------------------ plumbing
    def git(self, *args: str, input_text: str | None = None, check: bool = True, timeout: int = 600) -> str:
        env = {**os.environ, **GIT_ENV}
        done = subprocess.run(["git", "-C", str(self.path), *args], input=input_text, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env, timeout=timeout)
        if check and done.returncode != 0:
            raise GitError(f"git {' '.join(args[:3])}: {(done.stderr or done.stdout).strip()[:400]}")
        return done.stdout if check else (done.returncode, done.stdout)

    @property
    def git_dir(self) -> Path:
        return self.path / ".git"

    def exists(self) -> bool:
        return (self.path / ".git").is_dir()

    def state_dir(self) -> Path:
        """Local bookkeeping inside .git: never committed, never walked by Git."""
        folder = self.git_dir / "nexus-export"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def lock_dir(self) -> Path:
        """Dedicated lock directory inside .git, outside .git/nexus-export/ (drvfs-safe S10.5 retirement)."""
        folder = self.git_dir / "nexus-export-locks"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    @property
    def writer_lock_path(self) -> Path:
        return self.git_dir / "nexus-export-locks" / "writer.lock"

    @property
    def run_lock_path(self) -> Path:
        return self.git_dir / "nexus-export-locks" / "run.lock"

    def resolve_retired(self, *, retry_double: bool = False) -> Path:
        """Follow bounded 2-hop RETIRED regular-file redirects, updating self.path.

        Double-RETIRED fails closed with Busy immediately when retry_double is False (Repo.bulk / run_lock);
        foreground callers retry briefly (500 ms at 50 ms intervals) before failing closed with Busy.
        """
        origin = self.path
        deadline = (time.monotonic() + DOUBLE_RETIRED_RETRY_S) if retry_double else None
        while True:
            resolved, double_retired = _resolve_retired_once(origin, max_hops=RETIRED_MAX_HOPS)
            if not double_retired:
                self.path = resolved
                return resolved
            if not retry_double or time.monotonic() >= deadline:
                raise Busy(f"nexus-export double-RETIRED at {origin}") from None
            time.sleep(DOUBLE_RETIRED_POLL_S)

    def has_live_waiters(self) -> bool:
        """True if any live foreground waiter mark stands in .git/nexus-export/waiting/; prunes dead marks."""
        nx = self.git_dir / "nexus-export"
        if _read_retired(nx) is not None:
            return False
        waiting = nx / "waiting"
        try:
            entries = list(waiting.iterdir())
        except OSError:
            return False
        alive = False
        for entry in entries:
            name = entry.name
            if name.startswith("."):
                continue
            pid_s, sep, rest = name.partition("-")
            if not sep or not pid_s.isdigit() or not rest:
                continue
            start_s, _, boot = rest.partition("~")
            if not start_s:
                continue
            if proc_alive(int(pid_s), start_s, boot or None):
                alive = True
            else:
                with contextlib.suppress(OSError):
                    entry.unlink()
        return alive

    def record_foreground_wait(self, wait_s: float, *, now: float | None = None) -> None:
        """Append one foreground wait sample (under writer.lock) for S10.6 export/status.json."""
        try:
            log = self.state_dir() / "foreground-waits.jsonl"
            line = json.dumps({"at": time.time() if now is None else float(now),
                               "wait_s": round(float(wait_s), 6)}) + "\n"
            fd = os.open(log, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o644)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)
        except OSError:
            pass

    # ------------------------------------------------------------------ locks
    def lock(self, *, wait: bool = False, wait_s: float | None = None):
        """Low-level writer.lock acquisition; production callers use Repo.foreground() or Repo.bulk()."""
        nx = self.git_dir / "nexus-export"
        if _read_retired(nx) is not None:
            raise FileExistsError(f"nexus-export is RETIRED at {nx}")
        lock_path = self.lock_dir() / "writer.lock"
        handle = open(lock_path, "a")
        try:
            if wait or wait_s is not None:
                _flock_blocking(handle, wait_s if wait_s is not None else None, label=str(self.path))
            else:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Busy(f"another export holds {self.path}") from None
        except BaseException as exc:
            if not getattr(exc, "_handle_abandoned", False):
                with contextlib.suppress(OSError):
                    handle.close()
            raise
        self._lock = handle
        return self

    def unlock(self):
        if self._lock:
            with contextlib.suppress(OSError):
                self._lock.close()
            self._lock = None

    def run_unlock(self):
        if self._run_lock:
            with contextlib.suppress(OSError):
                self._run_lock.close()
            self._run_lock = None

    @contextlib.contextmanager
    def foreground(self, *, wait_s: float | None = 900.0):
        """Acquire writer.lock with foreground priority (waiting mark + blocking flock + RETIRED/inode check)."""
        started = time.monotonic()
        deadline = None if wait_s is None else started + wait_s
        hops = 0
        while True:
            self.resolve_retired(retry_double=True)
            nx = self.git_dir / "nexus-export"
            waiting = nx / "waiting"
            lock_path = self.writer_lock_path
            mark = None
            try:
                mark = _acquire_wait_mark(waiting)
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                self.lock(wait=True, wait_s=remaining)
            except (FileExistsError, NotADirectoryError, FileNotFoundError):
                _release_wait_mark(mark)
                self.unlock()
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export transition did not settle at {self.path}") from None
                continue
            except OSError as error:
                _release_wait_mark(mark)
                self.unlock()
                if error.errno in (errno.ENOTDIR, errno.EEXIST, errno.ENOENT) or (
                    error.errno == errno.EACCES and _read_retired(nx) is not None
                ):
                    hops += 1
                    if hops > RETIRED_MAX_HOPS + 2:
                        raise Busy(f"nexus-export transition did not settle at {self.path}") from None
                    continue
                raise
            except BaseException:
                _release_wait_mark(mark)
                self.unlock()
                raise
            # Verify RETIRED + (st_dev, st_ino) after flock before claiming ownership.
            if _read_retired(nx) is not None or not _same_inode(self._lock, lock_path):
                self.unlock()
                _release_wait_mark(mark)
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export retired/replaced while waiting at {self.path}") from None
                continue
            _release_wait_mark(mark)
            break
        self.last_wait_s = max(0.0, time.monotonic() - started)
        self.record_foreground_wait(self.last_wait_s)
        try:
            yield self
        finally:
            self.unlock()

    @contextlib.contextmanager
    def bulk(self, *, wait_s: float | None = None):
        """Acquire writer.lock for export/bulk applies, yielding immediately to any live foreground waiter."""
        deadline = None if wait_s is None else time.monotonic() + wait_s
        hops = 0
        while True:
            self.resolve_retired(retry_double=False)
            nx = self.git_dir / "nexus-export"
            lock_path = self.writer_lock_path
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            try:
                self.lock(wait=True, wait_s=remaining)
            except (FileExistsError, NotADirectoryError, FileNotFoundError):
                self.unlock()
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export retired while acquiring bulk writer at {self.path}") from None
                continue
            except OSError as error:
                self.unlock()
                if error.errno in (errno.ENOTDIR, errno.EEXIST, errno.ENOENT) or (
                    error.errno == errno.EACCES and _read_retired(nx) is not None
                ):
                    hops += 1
                    if hops > RETIRED_MAX_HOPS + 2:
                        raise Busy(f"nexus-export retired while acquiring bulk writer at {self.path}") from None
                    continue
                raise
            if _read_retired(nx) is not None or not _same_inode(self._lock, lock_path):
                self.unlock()
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export retired/replaced at {self.path}") from None
                continue
            if self.has_live_waiters():
                self.unlock()
                while self.has_live_waiters():
                    if _read_retired(nx) is not None:
                        break
                    if deadline is not None and time.monotonic() >= deadline:
                        raise Busy(f"foreground waiters held {self.path}") from None
                    time.sleep(BULK_YIELD_POLL_S)
                continue
            break
        try:
            yield self
        finally:
            self.unlock()

    @contextlib.contextmanager
    def run_lock(self, *, wait: bool = False, wait_s: float | None = None):
        """Serialize one export run (tick+sweep, checkpoint, now); foreground writers never take run.lock."""
        deadline = None if wait_s is None else time.monotonic() + wait_s
        hops = 0
        while True:
            self.resolve_retired(retry_double=False)
            nx = self.git_dir / "nexus-export"
            lock_path = self.run_lock_path
            try:
                if _read_retired(nx) is not None:
                    raise FileExistsError(f"nexus-export is RETIRED at {nx}")
                lock_path.parent.mkdir(parents=True, exist_ok=True)
                handle = open(lock_path, "a")
            except (FileExistsError, NotADirectoryError, FileNotFoundError):
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export retired while acquiring run.lock at {self.path}") from None
                continue
            try:
                if wait or wait_s is not None:
                    remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                    _flock_blocking(handle, remaining, label=f"run.lock ({self.path})")
                else:
                    try:
                        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except BlockingIOError:
                        raise Busy(f"another export run holds {self.path}") from None
            except BaseException:
                with contextlib.suppress(OSError):
                    handle.close()
                raise
            if _read_retired(nx) is not None or not _same_inode(handle, lock_path):
                with contextlib.suppress(OSError):
                    handle.close()
                hops += 1
                if hops > RETIRED_MAX_HOPS + 2:
                    raise Busy(f"nexus-export retired/replaced on run.lock at {self.path}") from None
                continue
            self._run_lock = handle
            break
        try:
            yield self
        finally:
            self.run_unlock()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.unlock()

    # ------------------------------------------------------------------ creation & config
    def ensure_ref_lock_timeouts(self) -> None:
        """Set core.filesRefLockTimeout and core.packedRefsTimeout to 10000 ms so commits wait for gc."""
        if self._timeouts_ensured or not self.exists():
            return
        for key in ("core.filesRefLockTimeout", "core.packedRefsTimeout"):
            code, out = self.git("config", "--get", key, check=False)
            if code != 0 or out.strip() != REF_LOCK_TIMEOUT_MS:
                self.git("config", key, REF_LOCK_TIMEOUT_MS)
        self._timeouts_ensured = True

    def init(self) -> None:
        """git init, no line-ending conversion, a README, a .nexusignore and .gitattributes, one first commit."""
        self.path.mkdir(parents=True, exist_ok=True)
        if not self.exists():
            self.git("init", "-q", "-b", "main")
        for key, value in (("core.autocrlf", "false"), ("core.safecrlf", "false"), ("core.quotepath", "false"),
                           ("user.name", IDENTITY[0]), ("user.email", IDENTITY[1]), ("gc.auto", "0"),
                           ("commit.gpgsign", "false"), ("core.untrackedCache", "false"),
                           ("core.filesRefLockTimeout", REF_LOCK_TIMEOUT_MS),
                           ("core.packedRefsTimeout", REF_LOCK_TIMEOUT_MS)):
            self.git("config", key, value)
        self._timeouts_ensured = True
        written = []
        for name, text in (("README.md", REPO_README), (".nexusignore", NEXUSIGNORE), (".gitattributes", GITATTRIBUTES)):
            target = self.path / name
            if not target.exists():
                target.write_bytes(text.encode("utf-8"))
                written.append(name)
        if written:
            self.add(written)
        if self.head() is None:
            self.commit("nexus-data · created\n\nReason: created by oc.sh export run\n", allow_empty=True)

    # ------------------------------------------------------------------ reading what is committed
    def head(self) -> str | None:
        code, out = self.git("rev-parse", "--verify", "-q", "HEAD", check=False)
        return out.strip() if code == 0 and out.strip() else None

    def head_message(self) -> str:
        return self.git("log", "-1", "--format=%B") if self.head() else ""

    def latest_export_message(self) -> str:
        """Commit message of the newest commit reachable from HEAD carrying a Journal-Through trailer."""
        if not self.head():
            return ""
        code, out = self.git("log", "-1", "--grep=^Journal-Through:", "--format=%B", check=False)
        return out if code == 0 else ""

    def find_request_commit(self, base: str | None, request_id: str) -> str | None:
        """Return the commit SHA in base..HEAD (by ancestry, no clock) carrying exact `Request: <id>`, else None."""
        if not self.head() or not request_id:
            return None
        needle = f"Request: {request_id}"
        rev_range = "HEAD"
        if base:
            code, _ = self.git("cat-file", "-e", f"{base}^{{commit}}", check=False)
            if code == 0:
                rev_range = f"{base}..HEAD"
        code, out = self.git("log", "--fixed-strings", f"--grep={needle}", "--format=%H%x1f%B%x1e",
                             rev_range, check=False)
        if code != 0 or not out:
            return None
        for entry in out.split("\x1e"):
            if not entry.strip():
                continue
            sha, _, body = entry.partition("\x1f")
            sha = sha.strip()
            if sha and any(line.strip() == needle for line in body.splitlines()):
                return sha
        return None

    def ls_dirs(self, prefix: str) -> list[str]:
        """Every committed directory under `prefix` (recursive), from the object store."""
        if not self.head():
            return []
        out = self.git("ls-tree", "-r", "-d", "--name-only", "HEAD", "--", prefix)
        return [line for line in out.splitlines() if line]

    def ls_files(self, prefix: str) -> list[str]:
        if not self.head():
            return []
        out = self.git("ls-tree", "-r", "--name-only", "HEAD", "--", prefix)
        return [line for line in out.splitlines() if line]

    def show(self, path: str) -> str | None:
        code, out = self.git("show", f"HEAD:{path}", check=False)
        return out if code == 0 else None

    def log_messages(self, grep: str, limit: int = 500) -> list[str]:
        if not self.head():
            return []
        out = self.git("log", f"-{limit}", f"--grep={grep}", "--format=%B%x00")
        return [m.strip() for m in out.split("\x00") if m.strip()]

    # ------------------------------------------------------------------ writing
    def write(self, rel: str, data: bytes) -> bool:
        """Write beside, then rename: a reader or a killed run never sees half a file. True when the bytes changed."""
        target = self.path / rel
        try:
            if target.read_bytes() == data:
                return False
        except (FileNotFoundError, IsADirectoryError):
            pass
        target.parent.mkdir(parents=True, exist_ok=True)
        side = target.with_name(f".{target.name}.nexus-tmp")
        side.write_bytes(data)
        os.replace(side, target)
        return True

    def add(self, paths: list[str]) -> None:
        for start in range(0, len(paths), 200):
            chunk = paths[start:start + 200]
            if chunk:
                self.git("add", "--", *chunk)

    def remove(self, paths: list[str]) -> None:
        for start in range(0, len(paths), 200):
            chunk = paths[start:start + 200]
            if chunk:
                self.git("rm", "-q", "--ignore-unmatch", "--", *chunk)

    def move(self, src: str, dst: str) -> None:
        (self.path / dst).parent.mkdir(parents=True, exist_ok=True)
        self.git("mv", "-k", "--", src, dst)

    def staged(self) -> bool:
        code, _ = self.git("diff", "--cached", "--quiet", check=False)
        return code == 1

    def staged_names(self) -> list[str]:
        out = self.git("diff", "--cached", "--name-status", "-M")
        return [line for line in out.splitlines() if line]

    def commit(self, message: str, *, allow_empty: bool = False) -> str:
        args = ["commit", "-q", "--no-verify", "--no-status", "-F", "-"]
        if allow_empty:
            args.insert(1, "--allow-empty")
        self.git(*args, input_text=message)
        return self.head() or ""

    def reset_index(self) -> None:
        """Drop whatever a failed program staged (the index back to HEAD, the working tree untouched and unwalked),
        so the next program's commit holds only its own paths."""
        if self.head():
            self.git("read-tree", "HEAD")

    def _gc_argv(self, *, auto: bool = True) -> list[str]:
        prefix: list[str] = []
        if shutil.which("ionice"):
            prefix += ["ionice", "-c", "3"]
        if shutil.which("nice"):
            prefix += ["nice", "-n", "19"]
        return [*prefix, "git", "-C", str(self.path),
                "-c", "gc.auto=6700", "-c", "gc.autoDetach=false",
                "-c", f"core.filesRefLockTimeout={REF_LOCK_TIMEOUT_MS}",
                "-c", f"core.packedRefsTimeout={REF_LOCK_TIMEOUT_MS}",
                "gc", *(["--auto"] if auto else []), "--quiet"]

    def housekeeping(self, *, detach: bool = False, auto: bool = True, spawn=None):
        """Git's own housekeeping at idle priority, taking neither writer.lock nor run.lock.

        Sets core.filesRefLockTimeout and core.packedRefsTimeout to 10000 ms so concurrent commits
        wait on gc's ref locks rather than failing. When detach=True (called after sweep releases
        run.lock), launches an independent idle-priority child via oc_usage_wake._SPAWN.
        auto=False packs the view clone explicitly without changing its stored gc.auto=0.
        """
        self.ensure_ref_lock_timeouts()
        cmd = self._gc_argv(auto=auto)
        env = {**os.environ, **GIT_ENV}
        if detach:
            if spawn is None:
                import oc_usage_wake
                spawn = oc_usage_wake._SPAWN
            return spawn(cmd, env=env, unit_prefix="oc-export-gc-",
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              env=env, timeout=3600)
        if done.returncode != 0:
            raise GitError(f"git gc: {(done.stderr or done.stdout).strip()[:400]}")
        return done.stdout
