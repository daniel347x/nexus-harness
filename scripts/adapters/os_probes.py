"""The ONE offline OS probe adapter: /proc file holders, Chromium SingletonLocks, /proc/locks and process samples.

Pure stdlib, and apart from the Engine Room's control plane (never `engine.*`, `oc_meta`, `Room` or `Mail`).
PID liveness is never judged here: it delegates strictly to `scripts/proc_witness.py`, so a zombie, a reused PID
and a cross-boot witness all read exactly as that one witness says.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import socket
import stat
from typing import Any, Sequence

from proc_witness import DEAD_STATES, boot_id, proc_witness, witness_matches


PROC = Path("/proc")
PROC_LOCKS = Path("/proc/locks")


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
    pid: int
    exe: str
    argv: tuple[str, ...]
    rss: int
    comm: str


def pid_is_alive(pid: int) -> bool:
    """A live, non-zombie PID, strictly as `proc_witness` reads it (no raw /proc stat, no os.kill)."""
    return proc_witness(pid, include_boot_id=False) is not None


# @beacon[
#   id=os-probes@scan_proc_fds,
#   slice_labels=opc-backup,opc-delete-guard,opc-stores,
#   kind=ast,
#   comment=Scans /proc/<pid>/fd for open file descriptors naming any given path exactly (or, with match_descendants, also anything strictly underneath, with a trailing-slash prefix so /tmp/data never matches /tmp/data-other), counting permission-hidden fd directories and optionally reading each holder's comm.,
# ]
def scan_proc_fds(
    paths: Sequence[Path | str],
    *,
    match_descendants: bool = False,
    include_comm: bool = False,
    proc_root: Path = PROC,
    exclude_pid: int | None = None,
) -> ProcFdScan:
    """Find the processes holding any of `paths` open; exact matches unless `match_descendants`."""
    targets: set[str] = set()
    for raw in paths:
        text = str(raw)
        targets.add(text.rstrip("/") or "/")
        try:
            if not os.path.islink(text):
                targets.add(os.path.realpath(text).rstrip("/") or "/")
        except OSError:
            pass
    prefixes = tuple(target + "/" for target in targets if target != "/")
    skip_pid = os.getpid() if exclude_pid is None else exclude_pid
    holders: list[FdHolder] = []
    pids: set[int] = set()
    hidden_count = 0
    root = Path(proc_root)
    try:
        with os.scandir(root) as entries:
            process_entries = list(entries)
    except OSError:
        return ProcFdScan(holders=(), pids=(), hidden_count=0)
    for entry in process_entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == skip_pid:
            continue
        try:
            with os.scandir(root / entry.name / "fd") as fd_entries:
                descriptors = list(fd_entries)
        except PermissionError:
            hidden_count += 1
            continue
        except OSError:
            continue
        for descriptor in descriptors:
            try:
                link = os.readlink(descriptor.path)
            except OSError:
                continue
            clean = link.removesuffix(" (deleted)").rstrip("/") or "/"
            matched = clean in targets or (
                match_descendants and ("/" in targets or any(clean.startswith(prefix) for prefix in prefixes))
            )
            if not matched:
                continue
            if include_comm:
                try:
                    comm = (root / entry.name / "comm").read_text(encoding="utf-8", errors="replace").strip()
                except OSError:
                    comm = "?"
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
    """Read one Chromium `SingletonLock` symlink (`<hostname>-<pid>`); judge its PID only when the host matches."""
    try:
        target = os.readlink(lock_path)
    except OSError:
        return None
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
#   comment=Walks a folder without following symlinks and returns every Chromium SingletonLock symlink it finds (or the path itself when it is one), sorted by relative name, each judged through parse_singleton_lock so a live same-host PID is the shared proc_witness answer and a dangling SingletonSocket still reads present.,
# ]
def find_singleton_locks(
    canonical_path: str,
    *,
    hostname: str | None = None,
) -> tuple[SingletonLockInfo, ...]:
    """Find every `SingletonLock` under (or at) `canonical_path`, without following any symlink."""
    results: list[SingletonLockInfo] = []
    try:
        info = os.lstat(canonical_path)
    except OSError:
        return ()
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
        except OSError:
            continue
        for entry in children:
            rel = f"{rel_prefix}/{entry.name}" if rel_prefix else entry.name
            try:
                child = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            if stat.S_ISLNK(child.st_mode) and entry.name == "SingletonLock":
                lock = parse_singleton_lock(Path(entry.path), rel, hostname=hostname)
                if lock is not None:
                    results.append(lock)
            elif stat.S_ISDIR(child.st_mode):
                stack.append((entry.path, rel))
    results.sort(key=lambda item: item.name)
    return tuple(results)


def lock_held(path: Path, *, proc_locks_path: Path = PROC_LOCKS) -> bool:
    """Whether `/proc/locks` shows a flock on this file's inode."""
    try:
        info = os.stat(path)
    except OSError:
        return False
    key = f"{os.major(info.st_dev):02x}:{os.minor(info.st_dev):02x}:{info.st_ino}"
    try:
        with open(proc_locks_path, encoding="utf-8") as handle:
            return any(len(fields) > 5 and fields[5] == key for fields in (line.split() for line in handle))
    except OSError:
        return False


# @beacon[
#   id=os-probes@list_processes,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Samples every numeric /proc entry for the daily census: exe (a deleted marker stripped), argv, RSS from statm times the page size, and comm with the executable's name as its fallback; a process that exits mid-read is simply skipped.,
# ]
def list_processes(*, proc_root: Path = PROC) -> list[ProcessSample]:
    """One sample per readable numeric `/proc/<pid>` entry; a process that exits during the read is skipped."""
    page_size = os.sysconf("SC_PAGE_SIZE")
    root = Path(proc_root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return []
    samples: list[ProcessSample] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            exe = os.readlink(entry / "exe").removesuffix(" (deleted)")
            argv = tuple(part.decode("utf-8", "replace") for part in (entry / "cmdline").read_bytes().split(b"\0") if part)
            rss = int((entry / "statm").read_text(encoding="utf-8").split()[1]) * page_size
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
            except FileNotFoundError:
                comm = Path(exe).name
            samples.append(ProcessSample(pid=int(entry.name), exe=exe, argv=argv, rss=rss, comm=comm))
        except (OSError, ValueError, IndexError):
            continue
    return samples
