#!/usr/bin/env python3
"""nexus-data's committer: exact paths, never a status, two locks (run.lock + writer.lock), foreground priority.

The export never walks the working tree (on E: through WSL every file costs a slow call, and the tree grows by about
90,000 files a year). It adds the paths it wrote, removes the paths it removed, reads what is committed from the object
store (`ls-tree`, `grep` on HEAD), and asks `diff --cached` whether anything changed. A run that changed nothing makes
no commit.

Locks (P4 rev 2.8 §11c S10.1/S10.2, drvfs-safe S10.5 fix-forward, Destination 2 direct OS flock):
- ``run.lock`` and ``writer.lock`` live in ``.git/nexus-export-locks/`` (outside ``.git/nexus-export/``) so
  renaming ``.git/nexus-export/`` to ``.git/nexus-export.retired/`` on WSL drvfs never holds an open lock
  descriptor inside the renamed directory (avoiding NTFS ``EACCES``).
- ``run.lock`` serializes one export run at a time (run, sweep, checkpoint, export now). Foreground writers never
  take it.
- ``writer.lock`` is held only for an apply or request drain. Callers enter strictly through ``Repo.foreground()``
  (writes a live waiting mark in ``.git/nexus-export/waiting/`` before opening ``writer.lock``, takes direct OS
  blocking ``fcntl.flock(LOCK_EX)``, verifies ``RETIRED`` + inode) or ``Repo.bulk()`` (drops ``writer.lock`` and
  raises ``Busy`` immediately whenever a live waiting mark stands, with zero polling or sleep).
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

_WAIT_MARK_LOCK = threading.Lock()
_WAIT_MARK_COUNTS: dict[Path, int] = {}


class GitError(RuntimeError):
    pass


class Busy(RuntimeError):
    """Another writer holds the repository, live foreground waiters stand, or double-RETIRED blocked resolution."""


def proc_start_time(pid: int) -> str | None:
    """The I-9 process witness's start tick as a string, or None for an absent, exited or zombie process."""
    from engine.state.process import capture_witness
    seen = capture_witness(pid)
    return str(seen["pid_start"]) if seen else None


def proc_boot_id() -> str | None:
    """This boot's id via I-9, recorded beside a new start tick so a start tick reused after reboot cannot match."""
    from engine.state.process import capture_witness
    seen = capture_witness(os.getpid())
    return seen["boot_id"] if seen else None


def proc_alive(pid: int, start_time: str, boot_id: str | None = None) -> bool:
    """True iff pid is alive, not a zombie, and carries the exact recorded start tick and boot id via I-9."""
    from engine.state.process import read_process
    return read_process(pid, start_time, boot_id) == "alive"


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


def _flock_blocking(handle) -> None:
    """Acquire exclusive flock directly via OS blocking LOCK_EX (zero polling, zero deadline)."""
    fcntl.flock(handle, fcntl.LOCK_EX)


def parse_waiting_mark(name: str) -> tuple[int, str, str] | None:
    """Parse one waiting-mark filename '<pid>-<start_time>~<boot_id>'; returns None on any other shape."""
    if not name or name.startswith("."):
        return None
    pid_s, sep, rest = name.partition("-")
    if not sep or not pid_s.isdigit() or not rest:
        return None
    start_s, tilde, boot = rest.partition("~")
    if not tilde or not start_s or not start_s.isdigit() or not boot:
        return None
    pid = int(pid_s)
    if pid <= 0:
        return None
    return pid, start_s, boot


# @beacon[
#   id=oc-export-git@verified_waiters,
#   slice_labels=opc-export,
#   kind=ast,
#   comment=Single parser and I-9 capture_witness verifier of waiting marks (<pid>-<start_time>~<boot_id>) shared by Repo.has_live_waiters (prune=True) and oc_export_relocate (prune=False); no bootless compatibility branch.,
# ]
def verified_waiters(
    waiting_dirs: Path | list[Path] | tuple[Path, ...],
    *,
    prune: bool = False,
    proc_root: Path = Path("/proc"),
) -> set[tuple[int, str]]:
    """Parse and verify waiting marks via I-9 capture_witness(pid): pid, pid_start, and current boot_id must match."""
    from engine.state.process import capture_witness

    dirs = [waiting_dirs] if isinstance(waiting_dirs, (str, Path)) else list(waiting_dirs)
    verified: set[tuple[int, str]] = set()
    for wdir in dirs:
        try:
            entries = list(Path(wdir).iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.name.startswith("."):
                continue
            parsed = parse_waiting_mark(entry.name)
            if parsed is None:
                if prune:
                    with contextlib.suppress(OSError):
                        entry.unlink()
                continue
            pid, start_s, boot = parsed
            witness = capture_witness(pid, proc=proc_root)
            if (
                witness is not None
                and witness["pid"] == pid
                and str(witness["pid_start"]) == start_s
                and witness["boot_id"] == boot
            ):
                verified.add((pid, start_s))
            elif prune:
                with contextlib.suppress(OSError):
                    entry.unlink()
    return verified


def _acquire_wait_mark(waiting_dir: Path) -> Path:
    """Write .git/nexus-export/waiting/<pid>-<start_time>~<boot_id> before opening writer.lock."""
    from engine.state.process import capture_witness

    pid = os.getpid()
    witness = capture_witness(pid)
    if witness is None:
        raise Busy(f"cannot capture I-9 process witness for waiting mark pid {pid}")
    start_time = str(witness["pid_start"])
    boot = witness["boot_id"]
    stem = f"{pid}-{start_time}~{boot}"
    waiting_dir.mkdir(parents=True, exist_ok=True)
    mark = waiting_dir / stem
    with _WAIT_MARK_LOCK:
        count = _WAIT_MARK_COUNTS.get(mark, 0)
        if count == 0 or not mark.exists():
            side = waiting_dir / f".{stem}.{threading.get_ident()}.tmp"
            side.write_text(f"{pid} {start_time} {boot}\n", encoding="ascii")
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
#   comment=nexus-data's committer: exact paths only (add, rm, mv), never a status or a working-tree walk; two locks in dedicated .git/nexus-export-locks/ (run_lock for one export run at a time, writer.lock entered through foreground() and bulk() with direct OS flock LOCK_EX or LOCK_NB, I-9 waiting marks, immediate Busy on double-RETIRED or live foreground waiters in bulk(), and post-flock RETIRED/inode verification); sets core.filesRefLockTimeout and core.packedRefsTimeout to 10000 ms; synchronous idle-priority housekeeping outside both locks (--auto for the writable repo, plain gc for the view clone); ancestry request-trailer lookup.,
# ]
class Repo:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = None
        self._run_lock = None
        self._timeouts_ensured = False
        self.last_foreground_wait: float = 0.0

    # ------------------------------------------------------------------ plumbing
    def git(self, *args: str, input_text: str | None = None, check: bool = True) -> str:
        env = {**os.environ, **GIT_ENV}
        done = subprocess.run(["git", "-C", str(self.path), *args], input=input_text, capture_output=True,
                              text=True, encoding="utf-8", errors="replace", env=env)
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

    def resolve_retired(self) -> Path:
        """Follow bounded 2-hop RETIRED regular-file redirects, updating self.path; double-RETIRED fails Busy immediately."""
        origin = self.path
        resolved, double_retired = _resolve_retired_once(origin, max_hops=RETIRED_MAX_HOPS)
        if double_retired:
            raise Busy(f"nexus-export double-RETIRED at {origin}") from None
        self.path = resolved
        return resolved

    def has_live_waiters(self) -> bool:
        """True if any live foreground waiter mark stands in .git/nexus-export/waiting/; prunes dead/malformed marks via I-9."""
        nx = self.git_dir / "nexus-export"
        if _read_retired(nx) is not None:
            return False
        return bool(verified_waiters([nx / "waiting"], prune=True))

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
    def lock(self, *, wait: bool = False):
        """Low-level writer.lock acquisition: direct OS blocking LOCK_EX or non-blocking LOCK_EX | LOCK_NB."""
        nx = self.git_dir / "nexus-export"
        if _read_retired(nx) is not None:
            raise FileExistsError(f"nexus-export is RETIRED at {nx}")
        lock_path = self.lock_dir() / "writer.lock"
        handle = open(lock_path, "a")
        try:
            if wait:
                _flock_blocking(handle)
            else:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    raise Busy(f"another export holds {self.path}") from None
        except BaseException:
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
    def foreground(self, *, wait: bool = True):
        """Acquire writer.lock with foreground priority (waiting mark + direct OS flock + RETIRED/inode check)."""
        started = time.monotonic()
        hops = 0
        while True:
            self.resolve_retired()
            nx = self.git_dir / "nexus-export"
            waiting = nx / "waiting"
            lock_path = self.writer_lock_path
            mark = None
            try:
                mark = _acquire_wait_mark(waiting)
                self.lock(wait=wait)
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
        self.last_foreground_wait = max(0.0, time.monotonic() - started)
        self.record_foreground_wait(self.last_foreground_wait)
        try:
            yield self
        finally:
            self.unlock()

    @contextlib.contextmanager
    def bulk(self, *, wait: bool = True):
        """Acquire writer.lock for export/bulk applies; drops lock and raises Busy immediately if foreground waits."""
        hops = 0
        while True:
            self.resolve_retired()
            nx = self.git_dir / "nexus-export"
            lock_path = self.writer_lock_path
            try:
                self.lock(wait=wait)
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
                raise Busy(f"foreground waiters held {self.path}") from None
            break
        try:
            yield self
        finally:
            self.unlock()

    @contextlib.contextmanager
    def run_lock(self, *, wait: bool = False):
        """Serialize one export run (run, sweep, checkpoint, now); direct OS LOCK_EX or non-blocking LOCK_NB."""
        hops = 0
        while True:
            self.resolve_retired()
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
                if wait:
                    _flock_blocking(handle)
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

    def housekeeping(self, *, auto: bool = True) -> str:
        """Git's own housekeeping at idle priority inside the caller's unit, taking neither writer.lock nor run.lock.

        auto=False packs the view clone explicitly without changing its stored gc.auto=0.
        """
        self.ensure_ref_lock_timeouts()
        cmd = self._gc_argv(auto=auto)
        env = {**os.environ, **GIT_ENV}
        done = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
        if done.returncode != 0:
            raise GitError(f"git gc: {(done.stderr or done.stdout).strip()[:400]}")
        return done.stdout
