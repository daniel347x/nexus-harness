#!/usr/bin/env python3
"""The WSL backup: snapshots of the home's irreplaceable files into E:\\WSL-Backup (plan [ap:UT4IK9]).

    oc.sh backup init                        # once per machine: the local root and its marker, the staging folder
    oc.sh backup run --tier 15m|6h|daily     # one snapshot, then thinning (the systemd units run these)
    oc.sh backup status [--json]             # how fresh each group is, the last failure, alarms, disk use
    oc.sh backup prune --dry-run|--apply     # what thinning keeps and removes, and why
    oc.sh backup restore GROUP --from SNAPSHOT --to NEW_FOLDER   # into a new side folder, never in place
    oc.sh backup ack                         # clear a latched shrink or missing-source alarm, after checking
    oc.sh backup units [--install]           # the systemd system units in /etc/systemd/system (sudo)

Groups (config/backup.json): A small and critical files, whole every run; B OpenCode's database; C Claude
transcripts and the host's run folders, whole in the daily base and only the files changed since that base every
15 minutes; D History's database, only when it changed; every 6 hours E the usage database and F the Claude host
database, each in its own folder with its own retention. A SQLite database is copied only by a one-step online
backup into the staging folder on the Linux disk, checked with quick_check, then compressed into the snapshot.

Deletes: thinning and the tool's own leftovers only, each through guarded_delete: inside a marked root,
path-resolved, name-checked, and only flat folders of the tool's own files. Sources are only read.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import fnmatch
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE.parent / "config" / "backup.json"
UNIT_SOURCE_DIR = HERE / "systemd"
UNIT_DIR = Path("/etc/systemd/system")
UNITS = ("wsl-backup-15m.service", "wsl-backup-15m.timer", "wsl-backup-6h.service", "wsl-backup-6h.timer",
         "wsl-backup-daily.service", "wsl-backup-daily.timer")
TIMERS = ("wsl-backup-15m.timer", "wsl-backup-6h.timer", "wsl-backup-daily.timer")

MARKER = ".oc-backup-root.json"
LOCAL_ID = "oc-backup:local"
LIBRARY_ID = "oc-backup:library"
STAGE_ID = "oc-backup:stage"
TIERS = ("15m", "6h", "daily")  # the run kinds; thinning keeps any snapshot of another kind
LADDER_TIERS = ("15m", "daily")  # A-D's folders, thinned by the ladder; 6h folders by their group's retention
STAMP = "%Y%m%dT%H%MZ"
# A 6-hour run writes one folder per group (…-6h-usage, …-6h-host), so each group keeps its own versions.
SNAPSHOT_RE = re.compile(r"(\d{8}T\d{4}Z)-(15m|6h|daily|weekly)(?:-([a-z]+))?")
TMP_RE = re.compile(r"\.tmp-(\d{8}T\d{4}Z)-(15m|6h|daily|weekly)(?:-[a-z]+)?-(\d+)")
SNAPSHOT_FILE_RE = re.compile(r"receipt\.json|[A-J](-\d{1,2})?\.tar\.gz|[A-J]\.sqlite3\.gz|[A-J]-manifest\.json\.gz")
STAGE_FILE_RE = re.compile(r"[A-J]-\d+-[0-9a-f]{8}\.sqlite3(-journal|-wal|-shm)?")
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
DRIVE_ROOT_RE = re.compile(r"/mnt/[A-Za-z]/?")
SYNCBACK_WINDOW = ((8, 45), (9, 15))  # SyncBack's daily mirror runs at 09:00 local; the Library job keeps off it
EXIT_FAILED, EXIT_ALARM = 1, 3


class GuardError(RuntimeError):
    """A guard refused. Nothing was deleted or written."""


class SnapshotError(RuntimeError):
    """One database or file could not be copied safely."""


class NoRoomError(SnapshotError):
    """The Linux disk cannot hold a staging copy: a failure at once, since it will not fix itself by the next run."""


# ---------------------------------------------------------------- configuration and the marked roots

def load_config(path=None):
    """Read config/backup.json (or OC_BACKUP_CONFIG, or --config) and refuse empty or relative paths."""
    path = Path(path or os.environ.get("OC_BACKUP_CONFIG") or CONFIG_PATH)
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for key in ("user", "home", "local_root", "state_dir"):
        value = cfg.get(key)
        if not isinstance(value, str) or not value.strip():
            raise GuardError(f"{path}: {key} is empty")
    for key in ("home", "local_root", "state_dir", "library_root"):
        if key in cfg and not os.path.isabs(str(cfg[key])):
            raise GuardError(f"{path}: {key} must be an absolute path")
    if cfg.get("library_credentials", "none") not in ("none", "clear"):
        raise GuardError(f"{path}: library_credentials must be none or clear")
    if os.path.realpath(cfg["home"]) in ("/", "/home"):
        raise GuardError(f"{path}: home cannot be {cfg['home']}")
    cfg["_path"] = str(path)
    return cfg


def stage_dir(cfg):
    return Path(cfg["state_dir"]) / "stage"


def group_tiers(gcfg):
    """The run kinds that copy a group: A-D every 15 minutes and in the daily base, E and F every 6 hours."""
    return gcfg.get("tiers") or ["15m", "daily"]


def _busy_limit(cfg, holder_tier):
    """Minutes another run may hold the lock before a run it displaces counts as failed (a 6-hour run is long)."""
    value = cfg.get("busy_fail_minutes", 40)
    if isinstance(value, dict):
        return float(value.get(holder_tier, value.get("default", 40)))
    return float(value)


def _forbidden(cfg):
    home = os.path.realpath(cfg["home"])
    return {"/", "/home", "/mnt", "/var", "/var/lib", "/tmp", "/etc", "/usr", "/root", home,
            os.path.realpath(str(Path.home()))}


# @beacon[
#   id=backup@check_root,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guard 1: a backup root must be absolute, exist, sit outside the home, never be / or a drive root, and hold the tool's marker file with the expected id; a missing marker (wrong disk, unmounted drive, empty variable) stops the run.,
# ]
def check_root(path, marker_id, cfg):
    """Return the resolved root, or raise GuardError: absolute, outside the home, existing, marked with marker_id."""
    if path is None or not str(path).strip():
        raise GuardError("a backup root is empty")
    if not os.path.isabs(str(path)):
        raise GuardError(f"backup root {path} is not absolute")
    real = Path(os.path.realpath(str(path)))
    home = Path(os.path.realpath(cfg["home"]))
    if str(real) in _forbidden(cfg) or DRIVE_ROOT_RE.fullmatch(str(real)) or home in real.parents:
        raise GuardError(f"{real} can never be a backup root")
    if not real.is_dir():
        raise GuardError(f"backup root {real} is missing (wrong disk or unmounted drive?)")
    marker = real / MARKER
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"{marker} is missing or unreadable: {real} is not this tool's root") from None
    if not isinstance(data, dict) or data.get("id") != marker_id:
        raise GuardError(f"{marker} names {data.get('id') if isinstance(data, dict) else data!r}, not {marker_id!r}")
    return real


@dataclass(frozen=True)
class Zone:
    """Where guarded_delete may act: directly inside container, which sits inside a marked root."""
    name: str
    root: Path
    marker_id: str
    container: Path
    entry_re: re.Pattern
    kind: str  # "dir": a flat folder of file_re files · "file": one regular file
    file_re: re.Pattern | None = None


def zones(cfg):
    """The three places the tool deletes in: thinned snapshots, crashed runs' temporary folders, staging copies."""
    root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    stage = check_root(stage_dir(cfg), STAGE_ID, cfg)
    return {
        "snapshots": Zone("snapshots", root, LOCAL_ID, Path(os.path.realpath(root / "snapshots")), SNAPSHOT_RE,
                          "dir", SNAPSHOT_FILE_RE),
        "tmp": Zone("tmp", root, LOCAL_ID, Path(os.path.realpath(root / ".tmp")), TMP_RE, "dir", SNAPSHOT_FILE_RE),
        "stage": Zone("stage", stage, STAGE_ID, stage, STAGE_FILE_RE, "file"),
    }


# @beacon[
#   id=backup@guarded_delete,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guards 2 and 3: the tool's one delete. Refuses an empty or relative path, a symlink, anything not directly inside its zone's container inside a re-checked marked root, a name that is not the tool's own pattern, and a folder holding anything but the tool's own flat files; no recursive delete exists.,
# ]
def guarded_delete(path, zone, cfg):
    """Delete one snapshot folder, temporary folder or staging file of this tool's own, or raise GuardError."""
    if path is None or not str(path).strip() or str(path).strip() in (".", "..", "/"):
        raise GuardError("refusing to delete an empty path")
    if not os.path.isabs(str(path)):
        raise GuardError(f"refusing to delete a relative path: {path}")
    root = check_root(zone.root, zone.marker_id, cfg)
    if root != zone.root or not (zone.container == root or root in zone.container.parents):
        raise GuardError(f"{zone.name}: its folder {zone.container} is not inside the marked root {root}")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise GuardError(f"refusing to delete through a symlink: {path}")
    real = Path(os.path.realpath(str(path)))
    if real.parent != zone.container or real == root or str(real) in _forbidden(cfg) \
            or DRIVE_ROOT_RE.fullmatch(str(real)):
        raise GuardError(f"refusing to delete {real}: not directly inside {zone.container}")
    if not zone.entry_re.fullmatch(real.name):
        raise GuardError(f"refusing to delete {real}: the name is not one this tool makes")
    if zone.kind == "file":
        if not stat.S_ISREG(st.st_mode):
            raise GuardError(f"refusing to delete {real}: not a regular file")
        os.unlink(real)
        return True
    if not stat.S_ISDIR(st.st_mode):
        raise GuardError(f"refusing to delete {real}: not a folder")
    entries = list(os.scandir(real))
    for entry in entries:
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or not zone.file_re.fullmatch(entry.name):
            raise GuardError(f"refusing to delete {real}: it holds {entry.name!r}, which this tool never writes")
    for entry in entries:
        os.unlink(real / entry.name)
    os.rmdir(real)
    return True


def refuse_in_syncback_window(now=None):
    """The Library job never writes between 08:45 and 09:15 local time, around SyncBack's 09:00 mirror (§4.3)."""
    local = (now or datetime.now().astimezone()).astimezone()
    (h1, m1), (h2, m2) = SYNCBACK_WINDOW
    minutes = local.hour * 60 + local.minute
    if h1 * 60 + m1 <= minutes < h2 * 60 + m2:
        raise GuardError(f"{local:%H:%M} is inside SyncBack's window 08:45-09:15: the Library job waits")


# ---------------------------------------------------------------- small file helpers

def utc_now():
    return datetime.now(timezone.utc)


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(text):
    return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)


def write_json_new(path, data):
    """Write a new JSON file (never overwriting), flushed to disk: the receipt inside a snapshot."""
    with open(path, "x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def write_json_atomic(path, data):
    path = Path(path)
    part = path.with_name(f".{path.name}.{os.getpid()}.part")
    with open(part, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(part, path)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


class _HashWriter:
    """A write-only file wrapper that counts and hashes what passes through it."""

    def __init__(self, handle):
        self.handle, self.sha, self.bytes = handle, hashlib.sha256(), 0

    def write(self, data):
        self.handle.write(data)
        self.sha.update(data)
        self.bytes += len(data)
        return len(data)

    def flush(self):
        self.handle.flush()


class _ExactReader:
    """Reads exactly size bytes; a file that shrank under the read is padded, so the archive stays well formed."""

    def __init__(self, handle, size):
        self.handle, self.left, self.short = handle, size, False

    def read(self, n=-1):
        if self.left <= 0:
            return b""
        n = self.left if n is None or n < 0 or n > self.left else n
        chunks, need = [], n
        while need:
            data = self.handle.read(need)
            if not data:
                self.short = True
                chunks.append(b"\0" * need)
                break
            chunks.append(data)
            need -= len(data)
        self.left -= n
        return b"".join(chunks)


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _gzip_chunk(job):
    path, offset, length, level = job
    with open(path, "rb") as handle:
        handle.seek(offset)
        return gzip.compress(handle.read(length), compresslevel=level, mtime=0)


def gzip_file(source, target, level, cfg=None):
    """Compress source into target (created new, never overwritten), fsynced; returns its size and checksum.

    A big file (the host database, 32 GB) is compressed in 64 MB pieces by parallel workers and written in order
    as one multi-member gzip file, which gunzip and Python's gzip read as one stream (what pigz does)."""
    cfg = cfg or {}
    size = os.path.getsize(source)
    workers = int(cfg.get("gzip_workers", 8))
    with open(target, "xb") as raw:
        writer = _HashWriter(raw)
        if workers > 1 and size >= int(cfg.get("parallel_gzip_min_bytes", 256 << 20)):
            import collections
            import multiprocessing
            from concurrent.futures import ProcessPoolExecutor
            chunk = int(cfg.get("gzip_chunk_bytes", 64 << 20))
            jobs = iter([(str(source), offset, min(chunk, size - offset), level) for offset in range(0, size, chunk)])
            with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("fork")) as pool:
                pending = collections.deque(pool.submit(_gzip_chunk, job) for job in
                                            [j for _, j in zip(range(workers * 3), jobs)])
                while pending:  # in order, with a bounded number of pieces in memory
                    writer.write(pending.popleft().result())
                    following = next(jobs, None)
                    if following:
                        pending.append(pool.submit(_gzip_chunk, following))
        else:
            with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, \
                    open(source, "rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    packed.write(block)
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(target).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def _stage_room(source, stage, cfg):
    """Refuse a staging copy the Linux disk cannot hold: the database and its WAL plus a reserve must fit."""
    need = sum(os.path.getsize(f"{source}{s}") for s in ("", "-wal") if os.path.exists(f"{source}{s}"))
    need += int(cfg.get("stage_reserve_bytes", 8 << 30))
    usage = os.statvfs(stage)
    free = usage.f_bavail * usage.f_frsize
    if free < need:
        raise NoRoomError(f"staging {source.name} needs {need / 1e9:.1f} GB free in {stage}, only {free / 1e9:.1f} GB:"
                            " nothing copied")
    return free


# ---------------------------------------------------------------- SQLite: one-step online backup into staging

# @beacon[
#   id=backup@sqlite_snapshot,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The only way a database is copied: checks the Linux disk has room for the copy (database + WAL + a reserve, else refuses), opens the source read-only, backs it up in one step (one read transaction, so it never restarts on a busy writer) into a new file in the staging folder, then PRAGMA quick_check on the copy; a failed check raises and leaves nothing behind.,
# ]
def sqlite_snapshot(source, group, cfg, stage_zone):
    """Copy one live SQLite database consistently into the staging folder; return the staged copy's facts."""
    source = Path(source)
    st = os.lstat(source)
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError(f"{source} is not a regular file")
    stage_free = _stage_room(source, stage_zone.container, cfg)
    started = time.monotonic()
    target = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    last_error = None
    for attempt in range(2):
        try:
            dst = sqlite3.connect(target)
            try:
                dst.execute("PRAGMA synchronous=OFF")
                src = sqlite3.connect(f"file:{urllib.parse.quote(str(source))}?mode=ro", uri=True, timeout=30)
                try:
                    src.backup(dst)  # pages=-1: every page in one step, under one read transaction
                finally:
                    src.close()  # the source is released before the copy is checked
                backed_up = time.monotonic()
                # The copy carries the source's WAL flag: make it a plain file, so no -wal or -shm is
                # ever made beside it here, and a restored copy opens without one.
                dst.execute("PRAGMA journal_mode=DELETE")
                check = dst.execute("PRAGMA quick_check").fetchone()[0]
                page_size = dst.execute("PRAGMA page_size").fetchone()[0]
                page_count = dst.execute("PRAGMA page_count").fetchone()[0]
            finally:
                dst.close()
            if check != "ok":
                raise SnapshotError(f"quick_check on the copy of {source} says {check!r}")
            return {"staged": target, "bytes": page_size * page_count, "quick_check": check,
                    "seconds": round(time.monotonic() - started, 2),
                    "backup_step_seconds": round(backed_up - started, 2),
                    "quick_check_seconds": round(time.monotonic() - backed_up, 2), "stage_free_before": stage_free}
        except (sqlite3.Error, SnapshotError) as error:
            last_error = error
            for leftover in (target, *(target.with_name(target.name + s) for s in SQLITE_SIDECARS)):
                guarded_delete(leftover, stage_zone, cfg)
            if isinstance(error, SnapshotError) or attempt:
                break
            time.sleep(2)
    raise SnapshotError(f"{source}: {type(last_error).__name__}: {last_error}")


def sqlite_witness(source):
    """Size and mtime of a database and its WAL: unchanged means the database is unchanged."""
    out = {}
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{source}{suffix}")
            out[suffix or "db"] = [st.st_size, st.st_mtime_ns]
        except FileNotFoundError:
            out[suffix or "db"] = None
    return out


# ---------------------------------------------------------------- file trees

def _excluded(rel, patterns):
    return any(fnmatch.fnmatchcase(rel, pattern) for pattern in patterns)


def walk_tree(home, sources, exclude):
    """List every file, folder and symlink under the sources (relative to home), never following a symlink."""
    files, dirs, links, absent, unreadable, special = {}, [], [], [], [], 0
    by_source = {}
    for source in sources:
        rel0 = source.strip("/")
        path0 = home / rel0
        try:
            st0 = os.lstat(path0)
        except FileNotFoundError:
            absent.append(rel0)
            continue
        except OSError as error:
            unreadable.append([rel0, str(error)])
            continue
        counts = by_source.setdefault(rel0, {"files": 0, "bytes": 0})
        stack = []
        if stat.S_ISLNK(st0.st_mode):
            links.append(_link_member(rel0, path0, st0))
        elif stat.S_ISREG(st0.st_mode):
            files[rel0] = _file_member(rel0, path0, st0)
            counts["files"] += 1
            counts["bytes"] += st0.st_size
        elif stat.S_ISDIR(st0.st_mode):
            dirs.append(_dir_member(rel0, st0))
            stack.append(rel0)
        while stack:
            rel_dir = stack.pop()
            try:
                entries = list(os.scandir(home / rel_dir))
            except OSError as error:
                unreadable.append([rel_dir, f"{type(error).__name__}: {error.strerror or error}"])
                continue
            for entry in entries:
                rel = f"{rel_dir}/{entry.name}"
                if _excluded(rel, exclude) or rel in files:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                except OSError as error:
                    unreadable.append([rel, f"{type(error).__name__}: {error.strerror or error}"])
                    continue
                if stat.S_ISLNK(st.st_mode):
                    links.append(_link_member(rel, home / rel, st))
                elif stat.S_ISDIR(st.st_mode):
                    dirs.append(_dir_member(rel, st))
                    stack.append(rel)
                elif stat.S_ISREG(st.st_mode):
                    files[rel] = _file_member(rel, home / rel, st)
                    counts["files"] += 1
                    counts["bytes"] += st.st_size
                else:
                    special += 1  # sockets and pipes are runtime, never data
    return {"files": files, "dirs": dirs, "links": links, "absent": absent, "unreadable": unreadable,
            "special": special, "by_source": by_source}


def _file_member(rel, path, st):
    return {"t": "file", "rel": rel, "path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
            "mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid}


def _dir_member(rel, st):
    return {"t": "dir", "rel": rel, "mode": st.st_mode & 0o7777, "mtime_ns": st.st_mtime_ns,
            "uid": st.st_uid, "gid": st.st_gid}


def _link_member(rel, path, st):
    try:
        target = os.readlink(path)
    except OSError:
        target = ""
    return {"t": "link", "rel": rel, "link": target, "mode": st.st_mode & 0o7777, "mtime_ns": st.st_mtime_ns,
            "uid": st.st_uid, "gid": st.st_gid}


def _is_sqlite(path, size):
    if size < 512:
        return False
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        return os.read(fd, 16) == SQLITE_MAGIC
    finally:
        os.close(fd)


def _read_parsed(path):
    """Read a file rewritten whole (~/.claude.json): it must parse as JSON; one retry after half a second."""
    for attempt in range(2):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as handle:
                st = os.fstat(handle.fileno())
                data = handle.read()
            json.loads(data.decode("utf-8"))
            return data, st
        except (OSError, ValueError, UnicodeDecodeError):
            if attempt:
                return None, None
            time.sleep(0.5)
    return None, None


def _last_good_path(cfg, rel):
    return Path(cfg["state_dir"]) / "last-good" / rel.replace("/", "%")


def _pack_members(job):
    """Write one tar.gz of members (new file, never overwritten): returns its checksum and what each file held."""
    out_path, level, members = job
    stats, errors, short, raw_bytes, count = {}, [], [], 0, 0
    with open(out_path, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, \
                tarfile.open(fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for member in members:
                info = tarfile.TarInfo(member["rel"])
                info.mode, info.uid, info.gid = member["mode"], member["uid"], member["gid"]
                info.mtime = member["mtime_ns"] / 1e9
                kind = member["t"]
                if kind == "dir":
                    info.type = tarfile.DIRTYPE
                    tar.addfile(info)
                    continue
                if kind == "link":
                    info.type = tarfile.SYMTYPE
                    info.linkname = member["link"]
                    tar.addfile(info)
                    continue
                if kind == "bytes":
                    data = member["data"]
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                    stats[member["rel"]] = [len(data), member["mtime_ns"]]
                    raw_bytes += len(data)
                    count += 1
                    continue
                try:
                    fd = os.open(member["path"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
                except OSError as error:
                    errors.append([member["rel"], f"{type(error).__name__}: {error.strerror or error}"])
                    continue
                with os.fdopen(fd, "rb", buffering=1 << 20) as handle:
                    st = os.fstat(handle.fileno())
                    if not stat.S_ISREG(st.st_mode):
                        errors.append([member["rel"], "no longer a regular file"])
                        continue
                    staged = member.get("staged")
                    mtime_ns = member["mtime_ns"] if staged else st.st_mtime_ns
                    info.size, info.mtime = st.st_size, mtime_ns / 1e9
                    if not staged:
                        info.mode = st.st_mode & 0o7777
                    reader = _ExactReader(handle, st.st_size)
                    tar.addfile(info, reader)
                    if reader.short:
                        short.append(member["rel"])
                stats[member["rel"]] = [st.st_size, mtime_ns]
                raw_bytes += st.st_size
                count += 1
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(out_path).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest(),
            "files": count, "raw_bytes": raw_bytes, "stats": stats, "errors": errors, "short": short}


def _shards(members, count):
    """Spread files over count archives, largest first onto the lightest; folders and links go with the first."""
    buckets = [[] for _ in range(max(1, count))]
    loads = [0] * len(buckets)
    for member in members:
        if member["t"] in ("dir", "link"):
            buckets[0].append(member)
    for member in sorted((m for m in members if m["t"] not in ("dir", "link")),
                         key=lambda m: m.get("size", 0), reverse=True):
        index = loads.index(min(loads))
        buckets[index].append(member)
        loads[index] += member.get("size", 0) or 1
    return [bucket for bucket in buckets if bucket]


def _run_pack_jobs(jobs):
    if len(jobs) <= 1:
        return [_pack_members(job) for job in jobs]
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    with ProcessPoolExecutor(max_workers=len(jobs), mp_context=multiprocessing.get_context("fork")) as pool:
        return list(pool.map(_pack_members, jobs))


# @beacon[
#   id=backup@pack_tree_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs one file-tree group (A whole; C whole in a base, else only files changed since its base, with a manifest saying where each file lives). Never follows a symlink; copies SQLite files found in the tree by online backup and skips their -wal/-shm; JSON rewritten whole (~/.claude.json) must parse, else one retry, else the last good copy.,
# ]
def pack_tree_group(cfg, name, gcfg, tmpdir, zones_, prev, base, snapshot):
    """Pack one tree group into tmpdir; return its receipt entry."""
    started = time.monotonic()
    home = Path(cfg["home"])
    listing = walk_tree(home, gcfg["sources"], gcfg.get("exclude", []))
    result = {"status": "ok", "title": gcfg.get("title", ""), "sources": gcfg["sources"], "warnings": [],
              "items": {}}
    missing = [src for src in gcfg.get("required", []) if not (home / src).exists() and not (home / src).is_symlink()]
    if missing:
        result["missing_required"] = missing
    absent_optional = [src for src in listing["absent"] if src not in missing]
    if absent_optional:
        result["absent"] = absent_optional
    if listing["unreadable"]:
        result["unreadable"] = listing["unreadable"][:50]
    files = listing["files"]
    sqlite_rels = {rel for rel, m in files.items() if _is_sqlite(m["path"], m["size"])}
    staged, members, skipped = [], [], []
    for rel in sorted(files):
        member = files[rel]
        if rel.endswith(SQLITE_SIDECARS) and any(rel[:-len(s)] in sqlite_rels for s in SQLITE_SIDECARS
                                                  if rel.endswith(s)):
            continue  # a database's -wal/-shm/-journal is never copied: its online backup holds it
        if rel in sqlite_rels:
            if member["size"] > cfg.get("inline_sqlite_max_bytes", 256 << 20):
                skipped.append([rel, "a large SQLite database: it belongs in its own group"])
                continue
            try:
                copy = sqlite_snapshot(member["path"], name, cfg, zones_["stage"])
            except SnapshotError as error:
                skipped.append([rel, str(error)[:300]])
                result["items"][f"{name}:{rel}"] = "skipped"
                continue
            staged.append(copy["staged"])
            members.append(dict(member, path=str(copy["staged"]), staged=True, size=copy["bytes"]))
            continue
        members.append(member)
    members = listing["dirs"] + listing["links"] + members  # folders keep their modes; symlinks stay symlinks
    _apply_parse_checks(cfg, gcfg, name, members, result)
    full = not gcfg.get("delta") or base is None
    manifest = None
    if gcfg.get("delta"):
        result["mode"] = "full" if full else "delta"
        result["base"] = snapshot if full else base["name"]
        base_files = {} if full else (_load_manifest(base["path"], name) or {}).get("files", {})
        if not full and not base_files:
            full, result["mode"], result["base"] = True, "full", snapshot
        manifest = {}
        if not full:
            changed = []
            for member in members:
                if member["t"] != "file":
                    if member["t"] == "link":
                        changed.append(member)
                    continue
                known = base_files.get(member["rel"])
                if known and known[0] == member["size"] and known[1] == member["mtime_ns"] and not member.get("staged"):
                    manifest[member["rel"]] = [known[0], known[1], known[2]]
                else:
                    changed.append(member)
            members = changed
    else:
        result["mode"] = "full"
    if not full:
        members = [m for m in members if m["t"] != "dir"]
    shard_count = gcfg.get("full_shards", 1) if full else 1
    buckets = _shards(members, shard_count) or [[]]
    names = [f"{name}.tar.gz"] if len(buckets) == 1 else [f"{name}-{i}.tar.gz" for i in range(len(buckets))]
    jobs = [(str(tmpdir / file_name), gcfg.get("level", 6), bucket) for file_name, bucket in zip(names, buckets)]
    try:
        packs = _run_pack_jobs(jobs)
    finally:
        for path in staged:
            guarded_delete(path, zones_["stage"], cfg)
    result["packed"] = [{"file": p["file"], "bytes": p["bytes"], "sha256": p["sha256"]} for p in packs]
    result["files"] = sum(p["files"] for p in packs)
    result["bytes"] = sum(p["raw_bytes"] for p in packs)
    errors = [e for p in packs for e in p["errors"]]
    short = [s for p in packs for s in p["short"]]
    if errors:
        result["read_errors"] = errors[:50]
    if short:
        result["warnings"].append(f"{len(short)} file(s) shrank while being read (padded): {short[:5]}")
    if skipped:
        result["skipped"] = skipped[:50]
    if manifest is not None:
        for p in packs:
            for rel, (size, mtime_ns) in p["stats"].items():
                manifest[rel] = [size, mtime_ns, snapshot]
        for rel, why in errors:  # a changed file that could not be read now: its base copy still stands
            known = (base_files if not full else {}).get(rel)
            if known:
                manifest[rel] = list(known)
        with open(tmpdir / f"{name}-manifest.json.gz", "xb") as raw, \
                gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6, mtime=0) as packed:
            packed.write(json.dumps({"group": name, "snapshot": snapshot, "base": result["base"],
                                     "files": manifest}, separators=(",", ":")).encode("utf-8"))
        result["tree_files"] = len(manifest)
        result["tree_bytes"] = sum(v[0] for v in manifest.values())
        result["measure"] = {"files": len(manifest), "bytes": result["tree_bytes"]}
    else:
        result["measure"] = {"files": result["files"], "bytes": result["bytes"]}
    result["measure_by_source"] = listing["by_source"]
    if listing["special"]:
        result["special_skipped"] = listing["special"]
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def _apply_parse_checks(cfg, gcfg, name, members, result):
    """Replace each rewritten-whole JSON file by bytes that parse, or by the last good copy (state_dir/last-good)."""
    patterns = gcfg.get("parse_check", [])
    if not patterns:
        return
    for index, member in enumerate(members):
        if member["t"] != "file" or member.get("staged") or not _excluded(member["rel"], patterns):
            continue
        key = f"{name}:{member['rel']}"
        data, st = _read_parsed(member["path"])
        keep = _last_good_path(cfg, member["rel"])
        if data is not None:
            members[index] = dict(member, t="bytes", data=data, size=len(data), mtime_ns=st.st_mtime_ns,
                                  mode=st.st_mode & 0o7777)
            result["items"][key] = "ok"
            try:
                if not keep.exists() or keep.read_bytes() != data:
                    part = keep.with_name(keep.name + f".{os.getpid()}.part")
                    with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as handle:
                        handle.write(data)
                    os.replace(part, keep)
            except OSError as error:
                result["warnings"].append(f"could not keep the last good copy of {member['rel']}: {error}")
            continue
        try:
            good = keep.read_bytes()
        except OSError:
            good = None
        if good is not None:
            members[index] = dict(member, t="bytes", data=good, size=len(good))
            result["items"][key] = "kept_last_good"
            result["warnings"].append(f"{member['rel']} did not parse twice: the last good copy was packed")
        else:
            result["items"][key] = "unparsed"
            result["warnings"].append(f"{member['rel']} did not parse twice and has no last good copy: packed as is")


def _load_manifest(snapshot_path, name):
    try:
        with gzip.open(Path(snapshot_path) / f"{name}-manifest.json.gz", "rb") as handle:
            return json.loads(handle.read().decode("utf-8"))
    except (OSError, ValueError, EOFError):
        return None


# @beacon[
#   id=backup@pack_sqlite_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs one database group (B every run; D only when it changed): an unchanged size and mtime of the database and its WAL, or an identical checksum of a fresh online copy, records where the last copy lives instead of packing it again; a daily base always packs.,
# ]
def pack_sqlite_group(cfg, name, gcfg, tmpdir, zones_, prev, tier, snapshot, snapshots_dir):
    """Online-backup one database group into tmpdir (or point at the snapshot already holding it)."""
    started = time.monotonic()
    source = Path(cfg["home"]) / gcfg["source"]
    result = {"status": "ok", "title": gcfg.get("title", ""), "source": gcfg["source"]}
    if not source.exists():
        result.update(status="failed", error=f"{gcfg['source']} is missing")
        if gcfg.get("required"):
            result["missing_required"] = [gcfg["source"]]
        return result
    witness = sqlite_witness(source)
    result["witness"] = witness
    earlier = ((prev or {}).get("groups") or {}).get(name) or {}
    holder = earlier.get("held_in")
    reusable = (gcfg.get("only_when_changed") and tier != "daily" and earlier.get("status") == "ok"
                and holder and (snapshots_dir / holder / f"{name}.sqlite3.gz").is_file())
    if reusable and earlier.get("witness") == witness:
        result.update(mode="unchanged", held_in=holder, raw_sha256=earlier.get("raw_sha256"),
                      bytes=earlier.get("bytes"), measure=earlier.get("measure"),
                      seconds=round(time.monotonic() - started, 2))
        return result
    copy = sqlite_snapshot(source, name, cfg, zones_["stage"])
    try:
        # The raw checksum is only for "only when it changed" (D); E and F are packed every run.
        raw_sha = sha256_file(copy["staged"]) if gcfg.get("only_when_changed") else None
        result.update(bytes=copy["bytes"], quick_check=copy["quick_check"], raw_sha256=raw_sha,
                      backup_seconds=copy["seconds"], backup_step_seconds=copy["backup_step_seconds"],
                      quick_check_seconds=copy["quick_check_seconds"], stage_free_before=copy["stage_free_before"],
                      measure={"bytes": copy["bytes"]})
        if reusable and raw_sha and earlier.get("raw_sha256") == raw_sha:
            result.update(mode="unchanged", held_in=holder)
        else:
            packing = time.monotonic()
            result.update(mode="packed", held_in=snapshot,
                          packed=[gzip_file(copy["staged"], tmpdir / f"{name}.sqlite3.gz", gcfg.get("level", 6), cfg)])
            result["compress_seconds"] = round(time.monotonic() - packing, 2)
    finally:
        guarded_delete(copy["staged"], zones_["stage"], cfg)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


# ---------------------------------------------------------------- snapshots, alarms and thinning

def list_snapshots(root):
    """Every snapshot folder, oldest first, with its receipt (None when unreadable)."""
    out = []
    folder = Path(root) / "snapshots"
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    for entry in entries:
        match = SNAPSHOT_RE.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        out.append({"name": entry.name, "path": Path(entry.path), "at": parse_stamp(match[1]), "tier": match[2],
                    "label": match[3], "receipt": read_json(Path(entry.path) / "receipt.json")})
    out.sort(key=lambda s: (s["at"], s["tier"] != "daily", s["name"]))
    return out


def previous_by_group(snaps):
    """For every group, its entry in the newest snapshot holding it, and that snapshot's items for it.

    A run compares each group with that group's own last copy, so a 6-hour folder (E, F) never stands in for
    A-D's previous run, nor a 15-minute one for E and F's."""
    groups, items = {}, {}
    for snap in reversed(snaps):
        receipt = snap["receipt"] or {}
        for name, group in (receipt.get("groups") or {}).items():
            if name in groups:
                continue
            groups[name] = group
            items.update({key: value for key, value in (receipt.get("items") or {}).items()
                          if key == name or key.startswith(f"{name}:")})
    return {"groups": groups, "items": items}


# @beacon[
#   id=backup@shrink_alarms,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guard 5: compares each group with its own previous copy (previous_by_group); a tree with more than 30 % fewer files (or much smaller), a database more than 30 % smaller, a whole source folder emptied, or a required source missing raises an alarm that latches and stops thinning until oc.sh backup ack.,
# ]
def shrink_alarms(current, previous, cfg):
    """The alarms this snapshot raises against the previous one (empty when nothing shrank)."""
    rules = cfg.get("shrink", {})
    limit = float(rules.get("limit", 0.3))
    min_files = int(rules.get("min_files", 20))
    alarms = []
    for name, group in (current.get("groups") or {}).items():
        for src in group.get("missing_required") or []:
            alarms.append({"kind": "missing", "group": name, "source": src,
                           "detail": f"required source {src} is missing"})
        earlier = ((previous or {}).get("groups") or {}).get(name) or {}
        if group.get("status") != "ok" or earlier.get("status") != "ok":
            continue
        now_m, then_m = group.get("measure") or {}, earlier.get("measure") or {}
        tree = "files" in now_m
        min_bytes = int(rules.get("tree_min_bytes" if tree else "db_min_bytes", 1 << 20))
        files_now, files_then = now_m.get("files"), then_m.get("files")
        if tree and isinstance(files_then, int) and files_then >= min_files and isinstance(files_now, int) \
                and files_now < files_then * (1 - limit):
            alarms.append({"kind": "shrink", "group": name, "detail": f"{files_then} files became {files_now}"})
        bytes_now, bytes_then = now_m.get("bytes"), then_m.get("bytes")
        if isinstance(bytes_then, int) and isinstance(bytes_now, int) and bytes_then >= (1 << 20) \
                and bytes_now < bytes_then * (1 - limit) and bytes_then - bytes_now >= min_bytes:
            alarms.append({"kind": "shrink", "group": name, "detail": f"{bytes_then} bytes became {bytes_now}"})
        for src, counts in (group.get("measure_by_source") or {}).items():
            then = (earlier.get("measure_by_source") or {}).get(src) or {}
            if then.get("files", 0) >= min_files and counts.get("files", 0) < then["files"] * (1 - limit):
                alarms.append({"kind": "shrink", "group": name, "source": src,
                               "detail": f"{src}: {then['files']} files became {counts.get('files', 0)}"})
    return alarms


def _bucket_firsts(snaps, key):
    firsts = {}
    for snap in snaps:
        firsts.setdefault(key(snap), snap)
    return [firsts[k] for k in sorted(firsts)]


# @beacon[
#   id=backup@plan_thinning,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guard 4, the ladder (8 · 12 · 8 · 14 · 8 · 12) for A-D's folders, and each 6-hour group's own retention (E 4 six-hourly + 7 daily; F 4 + 7 + 4 weekly): keeps the newest runs, the first run of each hour, six-hour block, day, week (from Sunday) and month, plus every snapshot a kept one depends on; never removes from a tier that holds no more than its count, never an unknown kind or folder, never more than a set number per run.,
# ]
def plan_thinning(snaps, cfg, tz=None):
    """Decide which snapshots stay (with every reason) and which go, oldest first, capped per run."""
    tz = tz or datetime.now().astimezone().tzinfo
    ladder = cfg.get("ladder", {})
    keep = {}
    retained = {g["folder"]: (name, g["retention"]) for name, g in (cfg.get("groups") or {}).items()
                if g.get("retention") and g.get("folder")}

    def mark(snap, why):
        keep.setdefault(snap["name"], []).append(why)

    for snap in snaps:
        if snap.get("label") is not None and (snap["tier"] != "6h" or snap.get("label") not in retained):
            mark(snap, f"folder {snap['name']} has no retention here: kept")
        elif snap.get("label") is None and snap["tier"] not in LADDER_TIERS:
            mark(snap, f"kind {snap['tier']} is not thinned here")
        elif not snap["receipt"]:
            mark(snap, "its receipt is unreadable: kept")
    local = lambda s: s["at"].astimezone(tz)
    week = lambda s: local(s).date() - timedelta(days=(local(s).weekday() + 1) % 7)
    for label, (group, rules) in retained.items():
        # Only folders holding a good copy count toward the retention; a failed run's folder can go.
        own = [s for s in snaps if s.get("label") == label and s["tier"] == "6h" and
               (((s["receipt"] or {}).get("groups") or {}).get(group) or {}).get("status") == "ok"]
        newest = int(rules.get("6h", 4))
        for snap in own[-newest:]:
            mark(snap, f"{group} 6-hourly: among the newest {newest}")
        if rules.get("daily"):
            for snap in _bucket_firsts(own, lambda s: local(s).date())[-int(rules["daily"]):]:
                mark(snap, f"{group} daily: first of {local(snap):%a %d %b}")
        if rules.get("weekly"):
            for snap in _bucket_firsts(own, week)[-int(rules["weekly"]):]:
                mark(snap, f"{group} weekly: first of the week from Sunday {week(snap):%d %b}")
        if own:
            mark(own[-1], f"the newest copy of {group}")
        if len(own) <= newest:
            for snap in own:
                mark(snap, f"floor: only {len(own)} copies of {group}, none is removed")
    pool = [s for s in snaps if s.get("label") is None and s["tier"] in LADDER_TIERS and s["receipt"]]
    for snap in pool[-int(ladder.get("15m", 8)):]:
        mark(snap, "15-minute: among the newest")
    for snap in _bucket_firsts(pool, lambda s: local(s).strftime("%Y%m%d%H"))[-int(ladder.get("hourly", 12)):]:
        mark(snap, f"hourly: first of {local(snap):%H}:00")
    for snap in _bucket_firsts(pool, lambda s: (local(s).date(), local(s).hour // 6))[-int(ladder.get("6h", 8)):]:
        mark(snap, f"6-hourly: first of the {local(snap).hour // 6 * 6:02d}:00 block")
    dailies = [s for s in pool if s["tier"] == "daily"]
    for snap in _bucket_firsts(dailies, lambda s: local(s).date())[-int(ladder.get("daily", 14)):]:
        mark(snap, f"daily: {local(snap):%a %d %b}")
    for snap in _bucket_firsts(dailies, week)[-int(ladder.get("weekly", 8)):]:
        mark(snap, f"weekly: week from Sunday {week(snap):%d %b}")
    for snap in _bucket_firsts(dailies, lambda s: local(s).strftime("%Y%m"))[-int(ladder.get("monthly", 12)):]:
        mark(snap, f"monthly: {local(snap):%b %Y}")
    if pool:
        mark(pool[-1], "the newest snapshot")
    for tier, count in (("15m", ladder.get("15m", 8)), ("daily", ladder.get("daily", 14))):
        same = [s for s in pool if s["tier"] == tier]
        if len(same) <= int(count):
            for snap in same:
                mark(snap, f"floor: only {len(same)} {tier} snapshot(s), none is removed")
    by_name = {s["name"]: s for s in snaps}
    queue = list(keep)
    while queue:
        name = queue.pop()
        for dep in ((by_name.get(name) or {}).get("receipt") or {}).get("depends_on") or []:
            if dep in by_name and dep not in keep:
                mark(by_name[dep], f"needed by {name}")
                queue.append(dep)
            elif dep in by_name:
                keep[dep].append(f"needed by {name}")
    candidates = [s for s in snaps if s["name"] not in keep]
    cap = int(cfg.get("max_removals_per_run", 4))
    remove = [{"name": s["name"], "why": "outside every tier of its retention" if s.get("label")
               else "outside every tier of the ladder"} for s in candidates[:cap]]
    deferred = [s["name"] for s in candidates[cap:]]
    return {"keep": keep, "remove": remove, "deferred": deferred}


def apply_thinning(cfg, plan, zones_):
    removed, problems = [], []
    for item in plan["remove"]:
        path = zones_["snapshots"].container / item["name"]
        try:
            if guarded_delete(path, zones_["snapshots"], cfg):
                removed.append(item["name"])
        except (GuardError, OSError) as error:
            problems.append(f"{item['name']}: {error}")
    return removed, problems


# ---------------------------------------------------------------- the lock and the receipts

@contextlib.contextmanager
def run_lock(cfg, wait_seconds, tier):
    """The single-flight lock on the Linux disk: yields None when another run holds it past wait_seconds."""
    path = Path(cfg["state_dir"]) / "run.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    try:
                        holder = json.loads(os.pread(fd, 4096, 0).decode("utf-8") or "{}")
                    except ValueError:
                        holder = {}
                    yield {"busy": True, "holder": holder if isinstance(holder, dict) else {}}
                    return
                time.sleep(2)
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": os.getpid(), "tier": tier, "started_at": iso(utc_now())}).encode(), 0)
        try:
            yield {"busy": False}
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def record_run(root, entry, outcome_receipt=None):
    """receipts/: last-run, last-success or last-failure, and one line in runs.jsonl (rotated at 512 KB)."""
    folder = Path(root) / "receipts"
    folder.mkdir(exist_ok=True)
    write_json_atomic(folder / "last-run.json", entry)
    if entry.get("outcome") == "ok":
        write_json_atomic(folder / "last-success.json", entry)
    elif entry.get("outcome") in ("failed", "alarm"):
        write_json_atomic(folder / "last-failure.json", entry)
    log = folder / "runs.jsonl"
    try:
        if log.stat().st_size > 512 * 1024:
            os.replace(log, folder / "runs.jsonl.1")
    except FileNotFoundError:
        pass
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, separators=(",", ":")) + "\n")


def latch_alarms(root, alarms, snapshot):
    path = Path(root) / "receipts" / "ALARM.json"
    current = read_json(path) or {"alarms": [], "since": iso(utc_now())}
    current["alarms"].extend(dict(a, snapshot=snapshot) for a in alarms)
    current["alarms"] = current["alarms"][-50:]
    current["note"] = ("Thinning is stopped until someone checks the source and runs oc.sh backup ack. "
                       "Every snapshot is kept meanwhile.")
    write_json_atomic(path, current)
    return current


def _mb(value):
    return f"{(value or 0) / 1e6:,.0f} MB" if (value or 0) >= 1e6 else f"{(value or 0) / 1e3:,.0f} KB"


def _tool_commit():
    try:
        done = subprocess.run(["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"], capture_output=True,
                              text=True, timeout=10)
        return done.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _cleanup_leftovers(cfg, zones_):
    """Under the lock no other run is working: remove crashed runs' temporary folders and staging copies."""
    removed, problems = [], []
    for zone_name in ("tmp", "stage"):
        zone = zones_[zone_name]
        try:
            entries = list(os.scandir(zone.container))
        except FileNotFoundError:
            continue
        for entry in entries:
            if zone.entry_re.fullmatch(entry.name):
                try:
                    guarded_delete(entry.path, zone, cfg)
                    removed.append(entry.name)
                except (GuardError, OSError) as error:
                    problems.append(f"{entry.name}: {error}")
    return removed, problems


# @beacon[
#   id=backup@run_snapshot,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup run: checks both markers, takes the single-flight lock (a 15-minute run displaced by a 6-hour or daily run is an expected, recorded skip, failed only past that holder's limit; 6h and daily wait), marks the run in receipts/current-run.json, packs this tier's groups into one folder (a 6-hour run: one folder per group), writes each receipt, renames it into snapshots/, latches shrink alarms, and thins only after a clean run; one journal line; exits 0 ok or skipped, 1 failed, 3 alarm.,
# ]
def run_snapshot(cfg, tier, now=None):
    """One snapshot of this tier's groups, then thinning; returns (exit code, run record)."""
    started = now or utc_now()
    clock = time.monotonic()
    name = f"{started.strftime(STAMP)}-{tier}"
    entry = {"snapshot": name, "tier": tier, "started_at": iso(started)}
    try:
        zones_ = zones(cfg)
    except GuardError as error:
        entry.update(outcome="failed", error=str(error), finished_at=iso(utc_now()))
        print(f"wsl-backup {tier} {name} FAILED: {error}")
        return EXIT_FAILED, entry
    root = zones_["snapshots"].root
    wait = cfg.get("daily_lock_wait_seconds", 900) if tier in ("daily", "6h") else 0
    with run_lock(cfg, wait, tier) as lock:
        if lock["busy"]:
            holder = lock.get("holder") or {}
            held = None
            with contextlib.suppress(ValueError, TypeError, KeyError):
                held = (utc_now() - datetime.strptime(holder["started_at"], "%Y-%m-%dT%H:%M:%SZ")
                        .replace(tzinfo=timezone.utc)).total_seconds() / 60
            limit = _busy_limit(cfg, holder.get("tier"))
            too_long = held is not None and held > limit
            # A 15-minute run that lands inside a 6-hour (or daily) run is the plan's skipped slot, not a fault.
            expected = not too_long and holder.get("tier") in ("6h", "daily")
            reason = (f"another run (pid {holder.get('pid')}, {holder.get('tier')}) has held the lock for "
                      f"{held or 0:.0f} min (limit {limit:.0f})" if too_long else
                      f"expected: the {holder.get('tier')} run (started {holder.get('started_at')}) holds the lock"
                      if expected else f"another run ({holder.get('tier')}) is in progress")
            entry.update(outcome="failed" if too_long else "skipped", expected=expected, reason=reason,
                         finished_at=iso(utc_now()), holder=holder, error=reason if too_long else None)
            record_run(root, entry)
            print(f"wsl-backup {tier} {name} {'FAILED' if too_long else 'skipped'}: {reason}")
            return (EXIT_FAILED if too_long else 0), entry
        write_json_atomic(root / "receipts" / "current-run.json",
                          {"state": "running", "tier": tier, "started_at": iso(started), "pid": os.getpid()})
        try:
            return _run_locked(cfg, tier, name, started, clock, entry, zones_, root)
        except Exception as error:  # noqa: BLE001 - a crashed run still leaves its receipt and a journal line
            entry.update(outcome="failed", error=f"{type(error).__name__}: {error}"[:400], finished_at=iso(utc_now()))
            with contextlib.suppress(OSError):
                record_run(root, entry)
            print(f"wsl-backup {tier} {name} FAILED: {entry['error']}")
            return EXIT_FAILED, entry
        finally:
            with contextlib.suppress(OSError):
                write_json_atomic(root / "receipts" / "current-run.json",
                                  {"state": "finished", "tier": tier, "started_at": iso(started),
                                   "finished_at": iso(utc_now()), "pid": os.getpid()})


def _run_locked(cfg, tier, name, started, clock, entry, zones_, root):
    cleaned, problems = _cleanup_leftovers(cfg, zones_)
    snaps = list_snapshots(root)
    previous = previous_by_group(snaps)  # each group against its own last copy
    selected = [(g, gcfg) for g, gcfg in cfg["groups"].items() if tier in group_tiers(gcfg)]
    if tier == "6h":  # one folder per group, so each keeps its own retention
        units = [(f"{name}-{gcfg['folder']}", [(g, gcfg)]) for g, gcfg in selected]
    else:
        units = [(name, selected)] if selected else []
    taken = [unit for unit, _ in units if (zones_["snapshots"].container / unit).exists()]
    if not units or taken:
        entry.update(outcome="failed", finished_at=iso(utc_now()),
                     error=f"snapshot {', '.join(taken)} already exists (two runs in one minute)" if taken
                     else f"no group is copied at tier {tier}")
        record_run(root, entry)
        print(f"wsl-backup {tier} {name} FAILED: {entry['error']}")
        return EXIT_FAILED, entry
    base = None
    if tier != "daily":
        base = next((s for s in reversed(snaps) if s["receipt"] and
                     ((s["receipt"].get("groups") or {}).get("C") or {}).get("mode") == "full"), None)
    zones_["tmp"].container.mkdir(exist_ok=True)
    zones_["snapshots"].container.mkdir(exist_ok=True)
    failures, warnings, alarms, lines, names, latched = [], [], [], {}, [], None
    for unit, groups in units:
        receipt, unit_failures, unit_warnings = _pack_unit(cfg, tier, unit, groups, started, clock, zones_,
                                                           previous, base)
        failures += unit_failures
        warnings += unit_warnings
        alarms += receipt["alarms"]
        lines.update({g: _group_line(r) for g, r in receipt["groups"].items()})
        names.append(unit)
        if receipt["alarms"]:
            latched = latch_alarms(root, receipt["alarms"], unit)
    latched = latched or read_json(root / "receipts" / "ALARM.json")
    finished = iso(utc_now())
    thinning = {"removed": [], "skipped": None}
    if latched:
        thinning["skipped"] = "an alarm is latched (oc.sh backup status; oc.sh backup ack after checking)"
    elif failures or warnings:
        thinning["skipped"] = "this run was not clean"
    else:
        plan = plan_thinning(list_snapshots(root), cfg)
        thinning["removed"], thin_problems = apply_thinning(cfg, plan, zones_)
        thinning["deferred"] = len(plan["deferred"])
        problems += thin_problems
    outcome = "alarm" if latched else "failed" if failures else "ok"
    entry.update(outcome=outcome, finished_at=finished, seconds=round(time.monotonic() - clock, 1),
                 snapshot=names[0] if len(names) == 1 else name, snapshots=names,
                 failures=failures, warnings=warnings, alarms=alarms, thinning=thinning, problems=problems,
                 cleaned=cleaned, groups=lines)
    record_run(root, entry)
    print(f"wsl-backup {tier} {name} {outcome} {entry['seconds']}s · " +
          " · ".join(f"{g} {line}" for g, line in entry["groups"].items()) +
          f" · thinned {len(thinning['removed'])}" + (f" · {thinning['skipped']}" if thinning["skipped"] else "") +
          (f" · FAILURES: {'; '.join(failures)}" if failures else "") +
          (f" · warnings: {'; '.join(warnings)}" if warnings else "") +
          (f" · ALARM: {'; '.join(a['detail'] for a in alarms)}" if alarms else ""))
    return (EXIT_ALARM if latched else EXIT_FAILED if failures else 0), entry


def _pack_unit(cfg, tier, unit, groups, started, clock, zones_, previous, base):
    """Pack one snapshot folder's groups into a temporary folder, write its receipt, rename it into snapshots/.

    Returns the receipt, the failures (an item not ok twice in a row, §5.3) and the warnings (not ok once)."""
    tmpdir = zones_["tmp"].container / f".tmp-{unit}-{os.getpid()}"
    final = zones_["snapshots"].container / unit
    tmpdir.mkdir()
    receipt = {"tool": "oc-backup", "version": 1, "snapshot": unit, "tier": tier, "started_at": iso(started),
               "host": socket.gethostname(), "home": cfg["home"], "commit": _tool_commit(), "groups": {}}
    for group_name, gcfg in groups:
        try:
            if gcfg["kind"] == "tree":
                result = pack_tree_group(cfg, group_name, gcfg, tmpdir, zones_, previous, base, unit)
            else:
                result = pack_sqlite_group(cfg, group_name, gcfg, tmpdir, zones_, previous, tier, unit,
                                           zones_["snapshots"].container)
        except (OSError, SnapshotError, sqlite3.Error, tarfile.TarError, GuardError) as error:
            result = {"status": "failed", "title": gcfg.get("title", ""),
                      "error": f"{type(error).__name__}: {error}"[:400]}
            if isinstance(error, NoRoomError):
                result["no_room"] = True
        receipt["groups"][group_name] = result
    receipt["depends_on"] = sorted(
        {g.get("base") for g in receipt["groups"].values() if g.get("base") and g["base"] != unit} |
        {g.get("held_in") for g in receipt["groups"].values() if g.get("held_in") and g["held_in"] != unit})
    items = {}
    for group_name, group in receipt["groups"].items():
        items[group_name] = "ok" if group.get("status") == "ok" else "failed"
        items.update(group.get("items") or {})
    receipt["items"] = items
    prev_items = previous.get("items") or {}
    errors = {g: r.get("error") for g, r in receipt["groups"].items() if r.get("status") != "ok"}
    failures, warnings = [], []
    nothing = all(r.get("status") != "ok" for r in receipt["groups"].values())
    for key, value in items.items():
        if value == "ok":
            continue
        twice = prev_items.get(key, "ok") != "ok"
        # At once, not only the second time: no room to stage (it will not fix itself), or a folder with no
        # good copy at all (nothing was backed up by this run).
        now = twice or nothing or (receipt["groups"].get(key) or {}).get("no_room")
        why = f"{key}: {errors[key]}" if key in errors else f"{key}: {value}"
        (failures if now else warnings).append(why + (" (twice in a row)" if twice else ""))
    receipt["alarms"] = shrink_alarms(receipt, previous, cfg)
    receipt["finished_at"] = iso(utc_now())
    receipt["seconds"] = round(time.monotonic() - clock, 1)
    write_json_new(tmpdir / "receipt.json", receipt)
    for attempt in range(6):  # Windows may hold a just-written file open for a moment (a virus scan)
        try:
            os.rename(tmpdir, final)
            break
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.5 * 2 ** attempt)
    return receipt, failures, warnings


def _group_line(result):
    if result.get("status") != "ok":
        return f"FAILED ({(result.get('error') or '')[:80]})"
    packed = sum(p["bytes"] for p in result.get("packed") or [])
    if result.get("mode") == "unchanged":
        return f"unchanged (in {result.get('held_in')})"
    if result.get("mode") == "delta":
        return f"delta {result.get('files')} files {_mb(packed)} of {result.get('tree_files')}"
    return f"{result['files']} files {_mb(packed)}" if "files" in result else _mb(packed)


# ---------------------------------------------------------------- status, restore, ack, units, init

def _age_minutes(text, now):
    try:
        return round((now - datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc))
                     .total_seconds() / 60, 1)
    except (TypeError, ValueError):
        return None


# @beacon[
#   id=backup@status_report,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup status: red when the marker is missing, the last good run is over 45 minutes old, a group's newest good copy is older than its tier allows (A-D 45 minutes, E and F 7 hours), the last daily base over 26 hours, or an alarm is latched; a 6-hour or daily run still inside its lock limit suspends the 15-minute staleness (current-run.json). Per group the newest good copy and its age, the last failure, snapshot counts and disk use. The Manager App's warning box reads its --json.,
# ]
def status_report(cfg, now=None):
    """The backup's health as one dictionary (the App's warning box reads it)."""
    now = now or utc_now()
    out = {"state": "ok", "problems": [], "root": cfg["local_root"], "checked_at": iso(now)}
    try:
        root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    except GuardError as error:
        out.update(state="red", problems=[str(error)])
        return out
    receipts = root / "receipts"
    last_success = read_json(receipts / "last-success.json")
    last_failure = read_json(receipts / "last-failure.json")
    last_run = read_json(receipts / "last-run.json")
    alarm = read_json(receipts / "ALARM.json")
    snaps = list_snapshots(root)
    out["last_run"] = last_run
    out["last_success"] = last_success
    out["last_failure"] = last_failure
    out["alarm"] = alarm
    stale = cfg.get("stale_minutes", {})
    # A 6-hour or daily run holds the lock for minutes and displaces 15-minute runs: while it is inside its
    # limit, 15-minute staleness waits; past the limit it is a problem of its own.
    current = read_json(receipts / "current-run.json") or {}
    in_progress = False
    if current.get("state") == "running" and current.get("tier") in ("6h", "daily"):
        held = _age_minutes(current.get("started_at"), now)
        limit = _busy_limit(cfg, current["tier"])
        out["in_progress"] = {"tier": current["tier"], "started_at": current.get("started_at"), "minutes": held}
        if held is not None and held <= limit:
            in_progress = True
        else:
            out["problems"].append(f"a {current['tier']} run started {current.get('started_at')} has not finished "
                                   f"({held or 0:.0f} min, limit {limit:.0f})")
    age = _age_minutes((last_success or {}).get("finished_at"), now)
    out["last_success_age_minutes"] = age
    if (age is None or age > stale.get("15m", 45)) and not in_progress:
        out["problems"].append(f"no good run for {'ever' if age is None else f'{age:.0f} min'} "
                               f"(limit {stale.get('15m', 45)} min)")
    dailies = [s for s in snaps if s["tier"] == "daily" and s["receipt"]]
    daily_age = _age_minutes(dailies[-1]["receipt"].get("finished_at"), now) if dailies else None
    out["last_daily"] = dailies[-1]["name"] if dailies else None
    out["last_daily_age_minutes"] = daily_age
    if daily_age is None or daily_age > stale.get("daily", 1560):
        out["problems"].append(f"no daily base for {'ever' if daily_age is None else f'{daily_age / 60:.0f} h'} "
                               f"(limit {stale.get('daily', 1560) / 60:.0f} h)")
    if alarm:
        out["problems"].append(f"alarm latched since {alarm.get('since')}: "
                               + "; ".join(a.get("detail", "") for a in alarm.get("alarms", [])[-3:]))
    if (last_run or {}).get("outcome") == "failed":
        out["problems"].append(f"the last run failed: {'; '.join(last_run.get('failures') or [last_run.get('error') or ''])}")
    groups = {}
    for snap in reversed(snaps):
        for name, group in ((snap["receipt"] or {}).get("groups") or {}).items():
            if name in groups or group.get("status") != "ok":
                continue
            groups[name] = {"snapshot": snap["name"], "age_minutes": _age_minutes(snap["receipt"].get("finished_at"), now),
                            "mode": group.get("mode"), "held_in": group.get("held_in"),
                            "packed_bytes": sum(p["bytes"] for p in group.get("packed") or []),
                            "files": group.get("tree_files", group.get("files")), "bytes": group.get("tree_bytes", group.get("bytes")),
                            "title": group.get("title")}
    out["groups"] = groups
    for name, gcfg in cfg["groups"].items():
        tiers = group_tiers(gcfg)
        limit = min(stale.get(t, 45) for t in tiers)
        if name in groups:
            groups[name]["stale_limit_minutes"] = limit
        if name not in groups:
            out["problems"].append(f"group {name} has no good copy")
        elif (groups[name]["age_minutes"] or 0) > limit and not (in_progress and "15m" in tiers):
            out["problems"].append(f"group {name}: the newest good copy is {groups[name]['age_minutes']:.0f} min old"
                                   f" (limit {limit} min)")
    counts = {}
    total = 0
    for snap in snaps:
        kind = snap["tier"] + (f"-{snap['label']}" if snap.get("label") else "")
        counts[kind] = counts.get(kind, 0) + 1
        with contextlib.suppress(OSError):
            total += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
    out["snapshots"] = {"count": len(snaps), "by_tier": counts, "bytes": total,
                        "oldest": snaps[0]["name"] if snaps else None, "newest": snaps[-1]["name"] if snaps else None}
    with contextlib.suppress(OSError):
        usage = os.statvfs(root)
        out["free_bytes"] = usage.f_bavail * usage.f_frsize
    if out["problems"]:
        out["state"] = "red"
    return out


def render_status(report):
    lines = [f"WSL backup · {report.get('root')} · {report['state'].upper()}"]
    for problem in report.get("problems", []):
        lines.append(f"  ! {problem}")
    running = report.get("in_progress")
    if running:
        lines.append(f"  in progress     a {running['tier']} run since {running['started_at']} "
                     f"({running.get('minutes') or 0:.0f} min)")
    success = report.get("last_success") or {}
    if success:
        lines.append(f"  last good run   {success.get('snapshot')}, {report.get('last_success_age_minutes') or 0:.0f} "
                     f"min ago ({success.get('seconds')} s)")
    if report.get("last_daily"):
        lines.append(f"  last daily base {report['last_daily']}, {(report['last_daily_age_minutes'] or 0) / 60:.1f} h ago")
    for name, group in sorted((report.get("groups") or {}).items()):
        where = (f"unchanged since {group['held_in']}" if group.get("mode") == "unchanged"
                 else f"{group.get('mode') or ''} {_mb(group.get('packed_bytes'))} packed".strip())
        lines.append(f"  {name} {(group.get('title') or '')[:42]:<42} {group.get('age_minutes') or 0:.0f} min ago"
                     f" · {where}")
    snaps = report.get("snapshots") or {}
    if snaps:
        tiers = ", ".join(f"{k} {v}" for k, v in sorted(snaps.get("by_tier", {}).items()))
        lines.append(f"  snapshots {snaps.get('count')} ({tiers}) · {snaps.get('bytes', 0) / 1e9:.1f} GB · "
                     f"{(report.get('free_bytes') or 0) / 1e12:.1f} TB free")
    failure = report.get("last_failure") or {}
    lines.append(f"  last failure    {failure.get('snapshot')} {failure.get('finished_at')}: "
                 f"{'; '.join(failure.get('failures') or [failure.get('error') or ''])}" if failure else
                 "  last failure    none")
    return "\n".join(lines)


def _drop_torn_last_lines(folder):
    """An append-only transcript copied mid-write may end in half a line: cut back to its last newline."""
    dropped = []
    for dirpath, _, names in os.walk(folder):
        for file_name in names:
            if not file_name.endswith(".jsonl"):
                continue
            path = Path(dirpath) / file_name
            if path.is_symlink():
                continue
            with open(path, "r+b") as handle:
                size = handle.seek(0, os.SEEK_END)
                if not size:
                    continue
                handle.seek(size - 1)
                if handle.read(1) == b"\n":
                    continue
                keep, position = 0, size
                while position > 0:
                    step = min(1 << 16, position)
                    position -= step
                    handle.seek(position)
                    block = handle.read(step)
                    index = block.rfind(b"\n")
                    if index >= 0:
                        keep = position + index + 1
                        break
                handle.truncate(keep)
                dropped.append([str(path.relative_to(folder)), size - keep])
    return dropped


def _verify_packed(snapshot_path, packed):
    for item in packed or []:
        actual = sha256_file(Path(snapshot_path) / item["file"])
        if actual != item["sha256"]:
            raise SnapshotError(f"{snapshot_path.name}/{item['file']}: checksum {actual[:12]} is not {item['sha256'][:12]}")


# @beacon[
#   id=backup@restore_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup restore: unpacks one group of one snapshot into a NEW side folder only (never in place): checksums first; a C delta takes each file from wherever its manifest says (the base or the snapshot itself); a torn last line of a transcript is dropped; a database is unpacked and must pass quick_check.,
# ]
def restore_group(cfg, group, snapshot, to):
    """Unpack one group of one snapshot into the new folder `to`; return what was written."""
    root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    if not to or not os.path.isabs(str(to)):
        raise GuardError("--to must be an absolute path")
    dest = Path(to)
    if dest.exists() or dest.is_symlink():
        raise GuardError(f"{dest} already exists: a restore only writes into a new folder")
    real_parent = Path(os.path.realpath(dest.parent))
    for forbidden in (root, Path(os.path.realpath(cfg["state_dir"]))):
        if real_parent == forbidden or forbidden in real_parent.parents:
            raise GuardError(f"{dest} is inside the backup's own tree")
    snap_path = root / "snapshots" / snapshot
    receipt = read_json(snap_path / "receipt.json")
    if not SNAPSHOT_RE.fullmatch(snapshot) or not receipt:
        raise GuardError(f"no readable snapshot {snapshot}")
    result = (receipt.get("groups") or {}).get(group)
    gcfg = cfg["groups"].get(group)
    if not result or result.get("status") != "ok" or not gcfg:
        raise SnapshotError(f"{snapshot} holds no good copy of group {group}")
    dest.mkdir(parents=True)
    out = {"group": group, "snapshot": snapshot, "to": str(dest)}
    if gcfg["kind"] == "sqlite":
        holder = result.get("held_in") or snapshot
        holder_path = root / "snapshots" / holder
        held = read_json(holder_path / "receipt.json")
        packed = ((held or {}).get("groups") or {}).get(group, {}).get("packed")
        _verify_packed(holder_path, packed)
        target = dest / gcfg["source"]
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(holder_path / f"{group}.sqlite3.gz", "rb") as packed_db, open(target, "xb") as handle:
            for block in iter(lambda: packed_db.read(1 << 20), b""):
                handle.write(block)
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)) as db:
            out["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        out.update(path=str(target), from_snapshot=holder)
        return out
    _verify_packed(snap_path, result.get("packed"))
    sources = [(snap_path, result.get("packed") or [], None)]
    if result.get("mode") == "delta":
        manifest = _load_manifest(snap_path, group) or {"files": {}}
        base_name = result.get("base")
        base_path = root / "snapshots" / base_name
        base_receipt = read_json(base_path / "receipt.json") or {}
        base_packed = ((base_receipt.get("groups") or {}).get(group) or {}).get("packed") or []
        _verify_packed(base_path, base_packed)
        from_base = {rel for rel, entry in manifest["files"].items() if entry[2] == base_name}
        sources.insert(0, (base_path, base_packed, from_base))
    def owner_can_enter(member, path):
        member = tarfile.tar_filter(member, path)  # no absolute or escaping names, no special bits
        return member.replace(mode=member.mode | 0o700, deep=False) if member.isdir() else member

    written = [0]

    def chosen(tar, wanted):
        # From the base only the files the manifest still places there; the snapshot itself carries the rest and
        # every symlink. The two sets never overlap, so nothing is overwritten.
        for member in tar:
            if wanted is None or member.isdir() or (member.isfile() and member.name in wanted):
                written[0] += member.isfile()
                yield member

    for folder, packed, wanted in sources:
        for item in packed:
            with tarfile.open(folder / item["file"], "r:gz") as tar:
                tar.extractall(dest, members=chosen(tar, wanted), filter=owner_can_enter)
    out["files"] = written[0]
    out["torn_lines_dropped"] = _drop_torn_last_lines(dest)
    return out


def ack_alarm(cfg):
    root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    path = root / "receipts" / "ALARM.json"
    alarm = read_json(path)
    if not alarm:
        print("no alarm is latched")
        return 0
    target = root / "receipts" / f"alarm-{utc_now().strftime(STAMP)}-acknowledged.json"
    os.rename(path, target)
    print(f"acknowledged {len(alarm.get('alarms', []))} alarm(s) latched since {alarm.get('since')}; "
          f"kept as {target.name}. Thinning resumes at the next clean run.")
    return 0


def _sudo(*command, input_text=None):
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def render_units(cfg):
    launcher = str(HERE / "oc.sh")
    return {name: (UNIT_SOURCE_DIR / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", cfg["user"]).replace("@HOME@", cfg["home"])
            for name in UNITS}


def units(cfg, install):
    if install:
        for name, text in render_units(cfg).items():
            target = UNIT_DIR / name
            current = target.read_text(encoding="utf-8") if target.exists() else None
            if current != text:
                _sudo("tee", str(target), input_text=text)
                _sudo("chmod", "0644", str(target))
                print(f"installed {target}")
        _sudo("systemctl", "daemon-reload")
        _sudo("systemctl", "enable", "--now", *TIMERS)
    done = subprocess.run(["systemctl", "list-timers", "--all", *TIMERS], capture_output=True, text=True, timeout=60)
    print((done.stdout or done.stderr).strip())
    for service in ("wsl-backup-15m.service", "wsl-backup-6h.service", "wsl-backup-daily.service"):
        shown = subprocess.run(["systemctl", "show", service, "-p", "Result", "-p", "ExecMainStatus",
                                "-p", "ExecMainExitTimestamp"], capture_output=True, text=True, timeout=60)
        print(f"{service}: " + " ".join(shown.stdout.split()))
    return 0


def _write_marker(folder, marker_id):
    write_json_atomic(Path(folder) / MARKER, {
        "id": marker_id, "tool": "oc-backup (opencode-companion scripts/oc_backup.py)", "created_at": iso(utc_now()),
        "note": "This folder belongs to the WSL backup. Its tool deletes only its own snapshot folders inside it, "
                "and only while this marker is here. Plan [ap:UT4IK9]."})


def init(cfg):
    """Create the local root with its marker and the staging folder with its own (idempotent; sudo for /var/lib)."""
    root = Path(cfg["local_root"])
    if not root.is_dir():
        root.mkdir()
    marker = root / MARKER
    if not marker.exists():
        if any(root.iterdir()):
            raise GuardError(f"{root} is not empty and has no marker: is it the right folder? Nothing written.")
        _write_marker(root, LOCAL_ID)
    check_root(root, LOCAL_ID, cfg)
    for sub in ("snapshots", ".tmp", "receipts"):
        (root / sub).mkdir(exist_ok=True)
    state = Path(cfg["state_dir"])
    for folder in (state, state / "stage", state / "last-good"):
        if folder.is_dir():
            continue
        try:
            folder.mkdir(mode=0o700)
        except PermissionError:
            _sudo("install", "-d", "-o", cfg["user"], "-g", cfg["user"], "-m", "0700", str(folder))
    stage = stage_dir(cfg)
    if not (stage / MARKER).exists():
        _write_marker(stage, STAGE_ID)
    check_root(stage, STAGE_ID, cfg)
    print(f"ready: {root} (marker {LOCAL_ID}) and {stage} (marker {STAGE_ID})")
    return 0


# @beacon[
#   id=backup@main,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The oc.sh backup surface: init, run --tier 15m|6h|daily, status [--json], prune --dry-run|--apply, restore GROUP --from SNAPSHOT --to NEW_FOLDER, ack, units [--install].,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, help="default config/backup.json (or OC_BACKUP_CONFIG)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="the local root and its marker, the staging folder (idempotent)")
    command = sub.add_parser("run", help="one snapshot, then thinning")
    command.add_argument("--tier", choices=TIERS, required=True)
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("status", help="freshness, failures, alarms, disk use")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("prune", help="what thinning keeps and removes")
    mode = command.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("restore", help="one group of one snapshot into a new side folder")
    command.add_argument("group")
    command.add_argument("--from", dest="snapshot", required=True)
    command.add_argument("--to", required=True)
    sub.add_parser("ack", help="clear a latched alarm after checking the sources")
    command = sub.add_parser("units", help="the systemd system units")
    command.add_argument("--install", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "init":
            return init(cfg)
        if args.command == "run":
            code, entry = run_snapshot(cfg, args.tier)
            if args.json:
                print(json.dumps(entry, indent=1))
            return code
        if args.command == "status":
            report = status_report(cfg)
            print(json.dumps(report, indent=1) if args.json else render_status(report))
            return 0 if report["state"] == "ok" else EXIT_FAILED
        if args.command == "prune":
            zones_ = zones(cfg)
            root = zones_["snapshots"].root
            if args.apply:
                if read_json(root / "receipts" / "ALARM.json"):
                    raise GuardError("an alarm is latched: thinning is stopped (oc.sh backup ack after checking)")
                with run_lock(cfg, 60, "prune") as lock:
                    if lock["busy"]:
                        raise GuardError("a run is in progress; try again in a minute")
                    plan = plan_thinning(list_snapshots(root), cfg)
                    removed, problems = apply_thinning(cfg, plan, zones_)
                print(json.dumps({"removed": removed, "problems": problems}, indent=1) if args.json else
                      f"removed {len(removed)}: {', '.join(removed) or 'nothing'}" +
                      (f"\nproblems: {problems}" if problems else ""))
                return 0
            snaps = list_snapshots(root)
            plan = plan_thinning(snaps, cfg)
            if args.json:
                print(json.dumps(plan, indent=1))
                return 0
            removing = {item["name"]: item["why"] for item in plan["remove"]}
            for snap in snaps:
                why = removing.get(snap["name"])
                if why:
                    print(f"remove {snap['name']}  ({why})")
                elif snap["name"] in plan["deferred"]:
                    print(f"later  {snap['name']}  (outside the ladder; over this run's limit)")
                else:
                    print(f"keep   {snap['name']}  ({'; '.join(plan['keep'].get(snap['name'], []))})")
            if read_json(root / "receipts" / "ALARM.json"):
                print("an alarm is latched: no run thins until oc.sh backup ack")
            return 0
        if args.command == "restore":
            print(json.dumps(restore_group(cfg, args.group, args.snapshot, args.to), indent=1))
            return 0
        if args.command == "ack":
            return ack_alarm(cfg)
        if args.command == "units":
            return units(cfg, args.install)
    except (GuardError, SnapshotError, RuntimeError, OSError) as error:
        print(f"oc.sh backup {args.command}: {error}", file=sys.stderr)
        return EXIT_FAILED
    return 2


if __name__ == "__main__":
    sys.exit(main())
