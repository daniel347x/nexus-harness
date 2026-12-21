"""The ONE offline OS probe adapter: /proc file holders, Chromium SingletonLocks, /proc/locks and process samples.

Pure stdlib apart from `engine.state.process.capture_witness` (so a zombie, a reused PID, and a cross-boot
witness all read through that one witness). Unreadable OS state raises `OsProbeUnknown`
("not known (<reason>)"), except process samples retain individually denied fields as None with their
OS errors. No probe invents an observed value when its source cannot be read.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import socket
import stat
from typing import Any, Sequence

from engine.state.process import capture_witness


PROC = Path("/proc")
PROC_LOCKS = Path("/proc/locks")


class OsProbeUnknown(RuntimeError):
    """Raised when an OS probe cannot read its source; callers must hold or fail closed, never guess."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(f"not known ({reason})")


@dataclass(frozen=True)
class FdHolder:
    pid: int
    comm: str
    target: str


@dataclass(frozen=True)
class ProcFdScan:
    holders: tuple[FdHolder, ...]
    pids: tuple[int, ...]
    hidden_count: int


@dataclass(frozen=True)
class SingletonLockInfo:
    name: str
    target: str
    host_match: bool
    pid: int | None
    pid_alive: bool
    socket_present: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "target": self.target,
            "host_match": self.host_match,
            "pid": self.pid,
            "pid_alive": self.pid_alive,
            "socket_present": self.socket_present,
        }


@dataclass(frozen=True)
class ProcessSample:
    """One own-UID observation; None fields carry their OS errors in field_errors."""

    pid: int
    exe: str | None
    argv: tuple[str, ...] | None
    rss: int | None
    comm: str | None
    field_errors: dict[str, str] = field(default_factory=dict)


def pid_is_alive(pid: int) -> bool:
    """A live, non-zombie PID, strictly as `proc_witness` reads it (no raw /proc stat, no os.kill)."""
    return capture_witness(pid) is not None


# @beacon[
#   id=os-probes@scan_proc_fds,
#   slice_labels=opc-backup,opc-delete-guard,opc-stores,
#   kind=ast,
#   comment=Scans /proc/<pid>/fd for open file descriptors naming any given path (or descendants with match_descendants), counting permission-hidden fd directories in hidden_count and failing closed with OsProbeUnknown ("not known") on unreadable proc_root or unexpected OSErrors rather than returning empty.,
# ]
def scan_proc_fds(
    paths: Sequence[Path | str],
    *,
    match_descendants: bool = False,
    include_comm: bool = False,
    proc_root: Path | None = None,
    exclude_pid: int | None = None,
) -> ProcFdScan:
    """Find the processes holding any of `paths` open; fail closed with OsProbeUnknown on unreadable /proc."""
    targets: set[str] = set()
    for raw in paths:
        text = str(raw)
        targets.add(text.rstrip("/") or "/")
        try:
            if not os.path.islink(text):
                targets.add(os.path.realpath(text).rstrip("/") or "/")
        except FileNotFoundError:
            pass
        except OSError as err:
            raise OsProbeUnknown(f"cannot resolve target path {text}: {err}") from err
    prefixes = tuple(target + "/" for target in targets if target != "/")
    skip_pid = os.getpid() if exclude_pid is None else exclude_pid
    holders: list[FdHolder] = []
    pids: set[int] = set()
    hidden_count = 0
    root = Path(PROC if proc_root is None else proc_root)
    try:
        with os.scandir(root) as entries:
            process_entries = list(entries)
    except OSError as err:
        raise OsProbeUnknown(f"cannot scan {root}: {err}") from err
    for entry in process_entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == skip_pid:
            continue
        fd_dir = root / entry.name / "fd"
        try:
            with os.scandir(fd_dir) as fd_entries:
                descriptors = list(fd_entries)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            hidden_count += 1
            continue
        except OSError as err:
            raise OsProbeUnknown(f"cannot scan {fd_dir}: {err}") from err
        for descriptor in descriptors:
            try:
                link = os.readlink(descriptor.path)
            except (FileNotFoundError, ProcessLookupError):
                continue
            except PermissionError:
                hidden_count += 1
                continue
            except OSError as err:
                raise OsProbeUnknown(f"cannot readlink {descriptor.path}: {err}") from err
            clean = link.removesuffix(" (deleted)").rstrip("/") or "/"
            matched = clean in targets or (
                match_descendants and ("/" in targets or any(clean.startswith(prefix) for prefix in prefixes))
            )
            if not matched:
                continue
            if include_comm:
                try:
                    comm = (root / entry.name / "comm").read_text(encoding="utf-8", errors="replace").strip()
                except (FileNotFoundError, ProcessLookupError):
                    comm = "?"
                except OSError:
                    comm = "not known"
            else:
                comm = ""
            holders.append(FdHolder(pid=pid, comm=comm, target=clean))
            pids.add(pid)
    return ProcFdScan(holders=tuple(holders), pids=tuple(sorted(pids)), hidden_count=hidden_count)


def parse_singleton_lock(
    lock_path: Path,
    rel_name: str,
    *,
    hostname: str | None = None,
) -> SingletonLockInfo | None:
    """Read one Chromium `SingletonLock` symlink (`<hostname>-<pid>`); None only if absent, OsProbeUnknown on other OSError."""
    try:
        target = os.readlink(lock_path)
    except FileNotFoundError:
        return None
    except OSError as err:
        raise OsProbeUnknown(f"cannot read SingletonLock {lock_path}: {err}") from err
    host = socket.gethostname() if hostname is None else hostname
    host_part, separator, pid_str = target.rpartition("-")
    pid: int | None = None
    host_match = False
    pid_alive = False
    if separator and host_part and pid_str.isdigit():
        pid = int(pid_str)
        host_match = host_part == host
        if host_match:
            pid_alive = pid_is_alive(pid)
    socket_present = os.path.lexists(lock_path.parent / "SingletonSocket")
    return SingletonLockInfo(
        name=rel_name,
        target=target,
        host_match=host_match,
        pid=pid,
        pid_alive=pid_alive,
        socket_present=socket_present,
    )


# @beacon[
#   id=os-probes@find_singleton_locks,
#   slice_labels=opc-backup,opc-delete-guard,
#   kind=ast,
#   comment=Walks a folder without following symlinks and returns every Chromium SingletonLock symlink judged through parse_singleton_lock; returns () only if absent and raises OsProbeUnknown ("not known") on unreadable lstat, scandir, stat, or readlink errors.,
# ]
def find_singleton_locks(
    canonical_path: str,
    *,
    hostname: str | None = None,
) -> tuple[SingletonLockInfo, ...]:
    """Find every `SingletonLock` under (or at) `canonical_path`; fail closed with OsProbeUnknown on unreadable entries."""
    results: list[SingletonLockInfo] = []
    try:
        info = os.lstat(canonical_path)
    except FileNotFoundError:
        return ()
    except OSError as err:
        raise OsProbeUnknown(f"cannot lstat {canonical_path}: {err}") from err
    if stat.S_ISLNK(info.st_mode):
        if os.path.basename(canonical_path) == "SingletonLock":
            lock = parse_singleton_lock(Path(canonical_path), "SingletonLock", hostname=hostname)
            if lock is not None:
                results.append(lock)
        return tuple(results)
    if not stat.S_ISDIR(info.st_mode):
        return tuple(results)
    stack: list[tuple[str, str]] = [(canonical_path, "")]
    while stack:
        current_dir, rel_prefix = stack.pop()
        try:
            with os.scandir(current_dir) as entries:
                children = list(entries)
        except FileNotFoundError:
            continue
        except OSError as err:
            raise OsProbeUnknown(f"cannot scan {current_dir}: {err}") from err
        for entry in children:
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                child = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as err:
                raise OsProbeUnknown(f"cannot stat {entry.path}: {err}") from err
            if stat.S_ISLNK(child.st_mode) and entry.name == "SingletonLock":
                lock = parse_singleton_lock(Path(entry.path), rel, hostname=hostname)
                if lock is not None:
                    results.append(lock)
            elif stat.S_ISDIR(child.st_mode):
                stack.append((entry.path, rel))
    results.sort(key=lambda item: item.name)
    return tuple(results)


def lock_held(path: Path, *, proc_locks_path: Path | None = None) -> bool:
    """Whether `/proc/locks` shows a flock on this file's inode; False only if absent, OsProbeUnknown on unreadable stat or /proc/locks."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        return False
    except OSError as err:
        raise OsProbeUnknown(f"cannot stat lock {path}: {err}") from err
    key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    locks_path = PROC_LOCKS if proc_locks_path is None else proc_locks_path
    try:
        with open(locks_path, encoding="utf-8") as handle:
            return any(len(fields) > 5 and fields[5] == key for fields in (line.split() for line in handle))
    except OSError as err:
        raise OsProbeUnknown(f"cannot read {locks_path}: {err}") from err


# @beacon[
#   id=os-probes@list_processes,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Samples own-UID numeric /proc entries for the daily census with independent exe/argv/rss/comm observations: denied fields and missing comm stay None with sample-local OS errors; skips other UIDs and exited entries, while unreadable root/lstat, unexpected OS errors and malformed statm still raise OsProbeUnknown.,
# ]
def list_processes(*, proc_root: Path | None = None) -> list[ProcessSample]:
    """Sample own-UID entries, preserving denied fields and missing comm as None with OS errors.

    Other UIDs and mid-read exits are skipped. Root/ownership failures, unexpected field errors and
    malformed statm raise OsProbeUnknown; observed empty values and zero RSS remain concrete.
    """
    page_size = os.sysconf("SC_PAGE_SIZE")
    uid = os.geteuid()
    root = Path(PROC if proc_root is None else proc_root)
    try:
        entries = list(root.iterdir())
    except OSError as err:
        raise OsProbeUnknown(f"cannot list {root}: {err}") from err
    samples: list[ProcessSample] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if os.lstat(entry).st_uid != uid:
                continue
            field_errors: dict[str, str] = {}
            try:
                exe = os.readlink(entry / "exe").removesuffix(" (deleted)")
            except PermissionError as err:
                exe = None
                field_errors["exe"] = f"{type(err).__name__}: {err}"
            try:
                argv = tuple(part.decode("utf-8", "replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part)
            except PermissionError as err:
                argv = None
                field_errors["argv"] = f"{type(err).__name__}: {err}"
            try:
                statm_parts = (entry / "statm").read_text(encoding="utf-8").split()
                rss = int(statm_parts[1]) * page_size
            except PermissionError as err:
                rss = None
                field_errors["rss"] = f"{type(err).__name__}: {err}"
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except (PermissionError, FileNotFoundError, ProcessLookupError) as err:
                comm = None
                field_errors["comm"] = f"{type(err).__name__}: {err}"
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (OSError, ValueError, IndexError) as err:
            raise OsProbeUnknown(f"cannot inspect {entry}: {err}") from err
        samples.append(ProcessSample(pid=int(entry.name), exe=exe, argv=argv, rss=rss, comm=comm,
                                     field_errors=field_errors))
    return samples
