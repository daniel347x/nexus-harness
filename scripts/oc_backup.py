#!/usr/bin/env python3
"""The WSL backup: versions of WSL, Windows and local Git data in E:\\WSL-Backup (plan [ap:UT4IK9]).

    oc.sh backup init                        # mark the backup roots and create the staging folders
    oc.sh backup run --tier 15m|1h|6h|daily [--library|--library-catch-up]   # one snapshot, then thinning
    oc.sh backup library [--dry-run] [--weekly|--no-weekly]   # the day's credential-free set into the Library
    oc.sh backup status [--json]             # how fresh each group and the Library are, failures, alarms, disk use
    oc.sh backup verify [SNAPSHOT] [--json]  # prove the copies read back (weekly, Sunday 05:45)
    oc.sh backup prune --dry-run|--apply     # what thinning keeps and removes, and why
    oc.sh backup restore GROUP --from SNAPSHOT --to NEW_FOLDER   # for K, optional --repo NAME and --second-disk
    oc.sh backup restore B|D|E|F --from SNAPSHOT --in-place     # a database back in place: owner stopped, old aside
    oc.sh backup ack                         # clear a latched shrink or missing-source alarm, after checking
    oc.sh backup units [--install]           # backup and History capture systemd units (sudo for install)

Groups (config/backup.json): A small and critical files, whole every run; B OpenCode's database; C Claude
transcripts and the host's run folders, whole in the daily base and only the files changed since that base every
15 minutes; D History's database, only when it changed; every 6 hours E the usage database and F the Claude host
database; hourly G the Workflowy nodes cache; daily H the daemon's settings and pre-delete exports and I the
rebuild facts (manifests, /etc pieces, repo-local files, uncommitted worktree patches); J the Claude Code binaries
when their version changes; K daily Git stores and working changes, with an optional second disk, never in the
Library; L daily the engine's own Library folder (its root the Library's one setting, through root_key);
M daily the Manager memory index, keeping one local copy and three in the Library. A group with
a "folder" gets its own folder and retention. A SQLite database is copied
only by a one-step online backup into the staging folder on the Linux disk, checked with quick_check, then
compressed into the snapshot.

The Library job (wsl-backup-library.service, started on wsl-backup-daily.service success) builds a daily set from the
newest good local snapshots into E:\\WSL-Backup\\.staging-library, credential-free while library_credentials is "none" (credential files left out,
OpenCode's credential tables emptied, every known secret value masked, then every byte searched for each value),
and moves each folder into ManagerLibrary\\system-backup under a new name, never overwriting and never inside
SyncBack's 08:45-09:15 window; weekly it adds the host database and the full transcripts.
Its separate daily nexus-data item reuses the Git recovery capture, repacks only the staged object store and
keeps three recent Library capsules. It preserves Git bytes and includes ignored working files for this repository.

Deletes: thinning and the tool's own leftovers only, each through guarded_delete: inside a marked root,
path-resolved, name-checked, with flat snapshot folders and private Git staging workspaces. Sources are only read.
"""
from __future__ import annotations

import argparse
import contextlib
import copy
import fcntl
import fnmatch
import glob
import gzip
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import time
import urllib.parse
import zlib
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import history_capture_units
from published_source import stable_entry

HERE = Path(__file__).resolve().parent
CONFIG_PATH = HERE.parent / "config" / "backup.json"
UNIT_SOURCE_DIR = HERE / "systemd"
UNIT_DIR = Path("/etc/systemd/system")
UNITS = ("wsl-backup-15m.service", "wsl-backup-15m.timer", "wsl-backup-1h.service", "wsl-backup-1h.timer",
         "wsl-backup-6h.service", "wsl-backup-6h.timer", "wsl-backup-daily.service", "wsl-backup-daily.timer",
         "wsl-backup-library.service", "wsl-backup-weekly.service", "wsl-backup-weekly.timer")
TIMERS = ("wsl-backup-15m.timer", "wsl-backup-1h.timer", "wsl-backup-6h.timer", "wsl-backup-daily.timer",
          "wsl-backup-weekly.timer")

MARKER = ".oc-backup-root.json"
LOCAL_ID = "oc-backup:local"
LIBRARY_ID = "oc-backup:library"
STAGE_ID = "oc-backup:stage"
GIT_SECOND_ID = "oc-backup:git-second"
TIERS = ("15m", "1h", "6h", "daily")  # the run kinds; thinning keeps any snapshot of another kind
LADDER_TIERS = ("15m", "daily")  # A-D's (and H, I's) folders, thinned by the ladder; own folders by their retention
LONG_TIERS = ("1h", "6h", "daily", "library", "verify")  # holders whose displaced 15-minute runs are expected skips
STAMP = "%Y%m%dT%H%MZ"
# A group with its own folder (…-6h-usage, …-6h-host, …-1h-nodes, …-daily-claude, …-daily-git) keeps its versions; the
# Library holds …-library (the daily set), …-weekly-host, …-weekly-transcripts and …-exports folders.
SNAPSHOT_RE = re.compile(r"(\d{8}T\d{4}Z)-(15m|1h|6h|daily|weekly|library|exports)(?:-([a-z]+))?")
TMP_RE = re.compile(r"\.tmp-(\d{8}T\d{4}Z)-(15m|1h|6h|daily|weekly|library|exports)(?:-[a-z]+)?-(\d+)")
GIT_PACK_RE = re.compile(r"K-\d+\.tar\.gz")
GIT_STAGE_RE = re.compile(r"K-\d+-[0-9a-f]{8}\.git-check")
GIT_RETRY_DELAYS = (0, 2, 5)  # retry missed repositories in later passes, not back to back
# The groups' own file names: A-J and L as below, M only as a database, K only as its numbered Git packs.
SNAPSHOT_FILE_RE = re.compile(r"receipt\.json|[A-JL](-\d{1,2})?\.tar\.gz|[A-JLM]\.sqlite3\.gz|[A-JL]-manifest\.json\.gz"
                              rf"|[A-JL]\.json\.gz|{GIT_PACK_RE.pattern}")
STAGE_FILE_RE = re.compile(r"[A-JLM]-\d+-[0-9a-f]{8}\.sqlite3(-journal|-wal|-shm)?")
LIBRARY_DAILY_RE = re.compile(r"(\d{8}T\d{4}Z)-library")
LIBRARY_WEEKLY_RE = re.compile(r"(\d{8}T\d{4}Z)-weekly-(host|transcripts)")
LIBRARY_MEMORY_RE = re.compile(r"(\d{8}T\d{4}Z)-daily-memory")
LIBRARY_REPOSITORY_RE = re.compile(r"(\d{8}T\d{4}Z)-daily-nexus")
EXPORT_FILE_RE = re.compile(r"\d{8}-\d{6}-[^/\x00]*\.json\.gz")  # a pre-delete export keeps the daemon's own name
LIBRARY_STAGE_FILE_RE = re.compile(f"(?:{SNAPSHOT_FILE_RE.pattern})|(?:{EXPORT_FILE_RE.pattern})")
LIBRARY_STAGE = ".staging-library"
LIBRARY_FOLDERS = ("daily", "weekly", "exports")
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
DRIVE_ROOT_RE = re.compile(r"/mnt/[A-Za-z]/?")
SYNCBACK_WINDOW = ((8, 45), (9, 15))  # SyncBack's daily mirror runs at 09:00 local; the Library job keeps off it
EXIT_FAILED, EXIT_ALARM = 1, 3


class GuardError(RuntimeError):
    """A guard refused. Nothing was deleted or written."""


class SyncBackWindowError(GuardError):
    """The Library job was invoked inside SyncBack's 08:45-09:15 local mirror window."""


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
    for name, gcfg in (cfg.get("groups") or {}).items():
        key = gcfg.get("root_key")
        if key is not None and (not isinstance(key, str) or not key.strip() or "root" in gcfg):
            raise GuardError(f"{path}: group {name}: root_key names one Library setting, and never beside a root")
    cfg["_path"] = str(path)
    return cfg


def stage_dir(cfg):
    return Path(cfg["state_dir"]) / "stage"


def group_tiers(gcfg):
    """Read the group's cadence; the original default is every 15 minutes and in the daily base."""
    return gcfg.get("tiers") or ["15m", "daily"]


# @beacon[
#   id=backup@group_root,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Where a group's relative paths start, for every reader of a group's files (the pack, the unchanged-copy witness, verify's look at the live file): its own absolute root (G, H: the daemon's Windows folder), or the folder its root_key names in the Manager Library's one settings file (oc_history_settings.load(); L's library_dir, so the engine's Library folder is copied wherever that setting puts the Library and no path is written here), else the home. A key that names no absolute folder fails that group alone, loudly.,
# ]
def group_root(cfg, gcfg):
    """The folder a group's sources are relative to → Path; GuardError when its root_key names no absolute folder."""
    key = gcfg.get("root_key")
    if key is None:
        return Path(gcfg.get("root") or cfg["home"])
    import oc_history_settings
    value = getattr(oc_history_settings.load(), key, None)
    if not isinstance(value, str) or not os.path.isabs(value):
        raise GuardError(f"root_key {key!r}: the Manager Library's settings (config/session-history.json, "
                         f"oc_history_settings) name no absolute folder {key}")
    return Path(value)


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
    kind: str  # "dir": a flat folder of file_re files · "file": one regular file · "git-check": private scratch
    file_re: re.Pattern | None = None


def _snapshot_zones(root, marker_id):
    return {
        "snapshots": Zone("snapshots", root, marker_id, (root / "snapshots").resolve(), SNAPSHOT_RE,
                          "dir", SNAPSHOT_FILE_RE),
        "tmp": Zone("tmp", root, marker_id, (root / ".tmp").resolve(), TMP_RE, "dir", SNAPSHOT_FILE_RE),
    }


def zones(cfg, library=False):
    """Where the tool deletes: thinned snapshots, crashed runs' temporary folders, staging copies, the Library's
    staging folders and private Git workspaces; with library=True also its daily, weekly, memory and repository sets
    (never its exports)."""
    root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    stage = check_root(stage_dir(cfg), STAGE_ID, cfg)
    out = {
        **_snapshot_zones(root, LOCAL_ID),
        "stage": Zone("stage", stage, STAGE_ID, stage, STAGE_FILE_RE, "file"),
        "git-check": Zone("git-check", stage, STAGE_ID, stage, GIT_STAGE_RE, "git-check"),
        "library-stage": Zone("library-stage", root, LOCAL_ID, Path(os.path.realpath(root / LIBRARY_STAGE)), TMP_RE,
                              "dir", LIBRARY_STAGE_FILE_RE),
    }
    if library:
        lib = check_root(cfg.get("library_root"), LIBRARY_ID, cfg)
        out["library-daily"] = Zone("library-daily", lib, LIBRARY_ID, Path(os.path.realpath(lib / "daily")),
                                    LIBRARY_DAILY_RE, "dir", SNAPSHOT_FILE_RE)
        out["library-weekly"] = Zone("library-weekly", lib, LIBRARY_ID, Path(os.path.realpath(lib / "weekly")),
                                      LIBRARY_WEEKLY_RE, "dir", SNAPSHOT_FILE_RE)
        out["library-memory"] = Zone("library-memory", lib, LIBRARY_ID, Path(os.path.realpath(lib / "memory")),
                                      LIBRARY_MEMORY_RE, "dir", SNAPSHOT_FILE_RE)
        out["library-repository"] = Zone("library-repository", lib, LIBRARY_ID,
                                          Path(os.path.realpath(lib / "nexus-data")),
                                          LIBRARY_REPOSITORY_RE, "dir", SNAPSHOT_FILE_RE)
    return out


# @beacon[
#   id=backup@guarded_delete,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guards 2 and 3: the tool's one delete. Checks the marked root again and refuses empty or relative paths, symlinks, wrong containers and foreign names. Snapshot folders hold only the tool's own flat files; only its disposable Git staging workspaces on the Linux disk are removed as trees.,
# ]
def guarded_delete(path, zone, cfg):
    """Delete a named backup artifact or private Git staging workspace inside its marked zone."""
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
    if zone.kind == "git-check":
        if zone.marker_id != STAGE_ID or zone.container != root or not GIT_STAGE_RE.fullmatch(real.name):
            raise GuardError(f"refusing to delete {real}: not a Git check workspace")
        shutil.rmtree(real)
        return True
    entries = list(os.scandir(real))
    for entry in entries:
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or not zone.file_re.fullmatch(entry.name):
            raise GuardError(f"refusing to delete {real}: it holds {entry.name!r}, which this tool never writes")
    # The receipt goes last: a delete refused part-way (SyncBack holding a file open) leaves a folder that still
    # names itself, so the next run retries it.
    for entry in sorted(entries, key=lambda e: e.name == "receipt.json"):
        os.unlink(real / entry.name)
    os.rmdir(real)
    return True


def refuse_in_syncback_window(now=None):
    """The Library job never writes between 08:45 and 09:15 local time, around SyncBack's 09:00 mirror (§4.3)."""
    local = (now or datetime.now().astimezone()).astimezone()
    (h1, m1), (h2, m2) = SYNCBACK_WINDOW
    minutes = local.hour * 60 + local.minute
    if h1 * 60 + m1 <= minutes < h2 * 60 + m2:
        raise SyncBackWindowError(f"{local:%H:%M} is inside SyncBack's window 08:45-09:15: the Library job waits")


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


def walk_tree(home, sources, exclude, *, stable=False):
    """List a tree without following links; stable reads also witness each regular file's identity and times."""
    files, dirs, links, absent, unreadable, special = {}, [], [], [], [], 0
    by_source = {}
    skip = exclude if callable(exclude) else lambda rel: _excluded(rel, exclude)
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
            files[rel0] = _file_member(rel0, path0, st0, stable=stable)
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
                if skip(rel) or rel in files:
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
                    files[rel] = _file_member(rel, home / rel, st, stable=stable)
                    counts["files"] += 1
                    counts["bytes"] += st.st_size
                else:
                    special += 1  # sockets and pipes are runtime, never data
    return {"files": files, "dirs": dirs, "links": links, "absent": absent, "unreadable": unreadable,
            "special": special, "by_source": by_source}


def _file_stamp(st):
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _file_member(rel, path, st, *, stable=False):
    member = {"t": "file", "rel": rel, "path": str(path), "size": st.st_size, "mtime_ns": st.st_mtime_ns,
              "mode": st.st_mode & 0o7777, "uid": st.st_uid, "gid": st.st_gid,
              "inode": [st.st_dev, st.st_ino] if st.st_nlink > 1 else None}
    if stable:
        member["stamp"] = _file_stamp(st)
    return member


def _hardlinks(members):
    """A file linked under two names (J: the Claude Code version and its known-good copy) is stored once; the second
    name becomes a tar hard link to the first."""
    seen, out = {}, []
    for member in members:
        key = tuple(member["inode"]) if member["t"] == "file" and member.get("inode") else None
        if key and key in seen:
            out.append({"t": "hardlink", "rel": member["rel"], "link": seen[key], "mode": member["mode"],
                        "uid": member["uid"], "gid": member["gid"], "mtime_ns": member["mtime_ns"]})
            continue
        if key:
            seen[key] = member["rel"]
        out.append(member)
    return out


def tree_witness(cfg, gcfg):
    """Every file's name, size and mtime under a tree group's sources: unchanged means nothing to copy (J)."""
    listing = walk_tree(group_root(cfg, gcfg), gcfg["sources"], gcfg.get("exclude", []))
    return sorted([rel, m["size"], m["mtime_ns"]] for rel, m in listing["files"].items())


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
                if kind in ("link", "hardlink"):
                    info.type = tarfile.SYMTYPE if kind == "link" else tarfile.LNKTYPE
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
#   comment=Packs one file-tree group (A, H and L whole; J whole when its version changed; C whole in a base, else only files changed since its base, with a manifest saying where each file lives); sources are relative to group_root: the home, the group's own root (H: the daemon's Windows folder) or the Library folder its root_key names (L). Never follows a symlink; a file linked under two names is stored once; copies SQLite files found in the tree by online backup and skips their -wal/-shm; JSON rewritten whole (~/.claude.json) must parse, else one retry, else the last good copy.,
# ]
def pack_tree_group(cfg, name, gcfg, tmpdir, zones_, prev, base, snapshot):
    """Pack one tree group into tmpdir; return its receipt entry."""
    started = time.monotonic()
    home = group_root(cfg, gcfg)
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
    if shard_count == 1:
        members = _hardlinks(members)
    if gcfg.get("only_when_changed"):
        result["witness"] = sorted([rel, m["size"], m["mtime_ns"]] for rel, m in files.items())
        result["held_in"] = snapshot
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
#   comment=Packs one database group at its configured tier (M daily only): an unchanged size and mtime of the database and its WAL, or an identical checksum of a fresh online copy, can reuse its last copy when only_when_changed is set; a daily base always packs.,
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


def _gzip_bytes(data, target, level):
    """Compress bytes already in memory into a new file (never overwritten), fsynced; its size and checksum."""
    with open(target, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed:
            view = memoryview(data)
            for offset in range(0, len(data), 1 << 20):
                packed.write(view[offset:offset + (1 << 20)])
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(target).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def windows_to_wsl(path):
    """C:\\Users\\… → /mnt/c/Users/…; a POSIX path is returned as it is."""
    match = re.fullmatch(r"([A-Za-z]):[\\/](.*)", str(path))
    return f"/mnt/{match[1].lower()}/{match[2].replace(chr(92), '/')}" if match else str(path)


def _nodes_snapshot(folder):
    """The nodes-cache snapshot the daemon's coherence manifest names: (path, manifest) or (None, why).

    Only cartographer_jobs/.coherence/*/manifest.json is globbed: cartographer_jobs itself (62,000 job records) is
    never listed."""
    manifests = []
    for path in glob.glob(str(Path(folder) / "cartographer_jobs" / ".coherence" / "*" / "manifest.json")):
        data = read_json(path)
        if isinstance(data, dict) and data.get("base_snapshot_path"):
            manifests.append((str(data.get("updated_at") or ""), path, data))
    if not manifests:
        return None, "no coherence manifest names a nodes-cache snapshot"
    _, path, data = max(manifests)
    return Path(windows_to_wsl(data["base_snapshot_path"])), path


# @beacon[
#   id=backup@pack_nodes_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Group G, hourly: copies the Workflowy nodes-cache snapshot the daemon's coherence manifest names (its Windows path translated), read whole, size-checked and parsed as JSON, then gzipped into G.json.gz. The daemon keeps only a few snapshots minutes apart: a vanished or half-read one re-reads the manifest once and retries, else the run skips G with a warning (twice in a row is a failure). Never writes in the daemon's folder.,
# ]
def pack_nodes_group(cfg, name, gcfg, tmpdir):
    """Copy the named nodes-cache snapshot into tmpdir as G.json.gz; return its receipt entry."""
    started = time.monotonic()
    result = {"status": "ok", "title": gcfg.get("title", ""), "attempts": []}
    for attempt in range(2):
        source, manifest = _nodes_snapshot(gcfg["root"])
        if source is None:
            result["attempts"].append(manifest)
            continue
        try:
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as handle:
                size = os.fstat(handle.fileno()).st_size
                data = handle.read()
            if len(data) != size:
                raise SnapshotError(f"read {len(data)} of {size} bytes")
            parsed = json.loads(data)
        except (OSError, ValueError, SnapshotError) as error:
            result["attempts"].append(f"{source.name}: {type(error).__name__}: {error}"[:300])
            continue
        nodes = parsed.get("nodes") if isinstance(parsed, dict) else None
        del parsed
        result.update(source=str(source), source_name=source.name, manifest=manifest, bytes=len(data),
                      nodes=len(nodes) if isinstance(nodes, list) else None, measure={"bytes": len(data)},
                      packed=[_gzip_bytes(data, tmpdir / f"{name}.json.gz", gcfg.get("level", 6))])
        result["seconds"] = round(time.monotonic() - started, 2)
        return result
    result.update(status="skipped", error="the nodes-cache snapshot vanished or could not be read twice: "
                  + "; ".join(result["attempts"])[:300], seconds=round(time.monotonic() - started, 2))
    return result


def _sudo_read(path):
    """Read one root-only file through the narrow sudo rule (sudo -n /usr/bin/cat PATH, exactly as it names it)."""
    done = subprocess.run(["sudo", "-n", "/usr/bin/cat", str(path)], capture_output=True, timeout=60,
                          stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise OSError(f"sudo -n /usr/bin/cat {path}: {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.stdout


def _bytes_member(rel, data, mode=0o600, mtime=None, uid=None, gid=None):
    return {"t": "bytes", "rel": rel, "data": data, "size": len(data), "mode": mode,
            "mtime_ns": int((mtime if mtime is not None else time.time()) * 1e9),
            "uid": os.getuid() if uid is None else uid, "gid": os.getgid() if gid is None else gid}


def _run_capture(argv, env, cwd, timeout):
    """Run one read-only command; its output and exit code as text (never raises)."""
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, env=env, cwd=cwd, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout, done.stderr
    except (OSError, subprocess.SubprocessError) as error:
        return None, b"", f"{type(error).__name__}: {error}".encode()


# @beacon[
#   id=backup@pack_rebuild_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Group I, daily: one tar of rebuild facts: manifest command outputs, /etc pieces (root-only ones through the narrow sudo rule), named ignored repo files, named Windows Startup shortcuts (copied as bytes under windows-startup/), and the HEAD, status, patches and small untracked files of named home checkouts. Commands have a timeout and git writes nothing; missing optional files are noted.,
# ]
def pack_rebuild_group(cfg, name, gcfg, tmpdir):
    """Pack manifests, /etc pieces, named repo files and Windows Startup links, and checkout patches into I.tar.gz."""
    started = time.monotonic()
    home = cfg["home"]
    expand = lambda text: str(text).replace("~", home, 1) if str(text).startswith("~") else str(text)
    env = {"HOME": home, "LANG": "C.UTF-8", "PATH": ":".join(expand(p) for p in gcfg.get("path", ["/usr/bin", "/bin"]))}
    timeout = gcfg.get("command_timeout", 120)
    members, items, notes = [], {}, []
    for key, argv in (gcfg.get("commands") or {}).items():
        argv = [expand(a) for a in argv]
        code, out, err = _run_capture(argv, env, home, timeout)
        members.append(_bytes_member(f"manifests/{key}.txt", f"$ {' '.join(argv)}\n# exit {code}\n".encode() + out +
                                     (b"\n# stderr\n" + err if err else b"")))
        items[f"{name}:manifest:{key}"] = "ok" if code == 0 else "failed"
    for path in gcfg.get("etc") or []:
        key = f"{name}:{path}"
        try:
            st = os.stat(path)
            data = Path(path).read_bytes() if os.access(path, os.R_OK) else _sudo_read(path)
            members.append(_bytes_member(path.lstrip("/"), data, st.st_mode & 0o7777, st.st_mtime, st.st_uid, st.st_gid))
            items[key] = "ok"
        except FileNotFoundError:
            notes.append(f"{path} is absent")
        except OSError as error:
            items[key] = "failed"
            notes.append(f"{path}: {error}"[:300])
    local_files = []
    for path in gcfg.get("repo_local") or []:
        parts = Path(path).parts
        rel = "/".join(parts[parts.index("__repos") + 1:]) if "__repos" in parts else Path(path).name
        local_files.append((path, f"repo-local/{rel}"))
    local_files.extend((path, f"windows-startup/{Path(path).name}") for path in gcfg.get("windows_startup_links") or [])
    for path, rel in local_files:
        try:
            st = os.stat(path)
            members.append(_bytes_member(rel, Path(path).read_bytes(), st.st_mode & 0o7777, st.st_mtime))
        except FileNotFoundError:
            notes.append(f"{path} is absent")
        except OSError as error:
            items[f"{name}:{path}"] = "failed"
            notes.append(f"{path}: {error}"[:300])
    checkouts = []
    for pattern in gcfg.get("checkouts") or []:
        checkouts += sorted(glob.glob(str(Path(home) / pattern)))  # a plain listing of one named folder, never a walk
    git = ["/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    untracked_max = int(gcfg.get("untracked_max_bytes", 1 << 20))
    for folder in checkouts:
        label = os.path.relpath(folder, home)
        if not os.path.exists(os.path.join(folder, ".git")):
            notes.append(f"{label}: not a git checkout, skipped")
            continue
        run = lambda *args: _run_capture([*git, "-C", folder, *args], env, folder, timeout)
        code_h, head, _ = run("rev-parse", "HEAD")
        _, branch, _ = run("rev-parse", "--abbrev-ref", "HEAD")
        code_s, status_out, status_err = run("status", "--porcelain=v1", "--branch")
        code_d, diff, diff_err = run("diff", "HEAD", "--binary")
        code_u, untracked, _ = run("ls-files", "--others", "--exclude-standard", "-z")
        if None in (code_h, code_s, code_d, code_u) or code_s or code_d:
            items[f"{name}:checkout:{label}"] = "failed"
            notes.append(f"{label}: git failed: {(status_err or diff_err).decode('utf-8', 'replace')[:200]}")
            continue
        items[f"{name}:checkout:{label}"] = "ok"
        members.append(_bytes_member(f"checkouts/{label}/HEAD.txt", head + branch))
        members.append(_bytes_member(f"checkouts/{label}/status.txt", status_out))
        if diff:
            members.append(_bytes_member(f"checkouts/{label}/diff.patch", diff))
        for rel in [r for r in untracked.decode("utf-8", "surrogateescape").split("\0") if r]:
            path = os.path.join(folder, rel)
            try:
                st = os.lstat(path)
                if not stat.S_ISREG(st.st_mode):
                    continue
                if st.st_size > untracked_max:
                    notes.append(f"{label}/{rel}: untracked, {st.st_size} bytes, not copied (over {untracked_max})")
                    continue
                members.append(_bytes_member(f"checkouts/{label}/untracked/{rel}", Path(path).read_bytes(),
                                             st.st_mode & 0o7777, st.st_mtime))
            except OSError as error:
                notes.append(f"{label}/{rel}: {error}"[:200])
    members.append(_bytes_member("index.json", json.dumps({"group": name, "items": items, "notes": notes,
                                                           "checkouts": [os.path.relpath(f, home) for f in checkouts]},
                                                          indent=1).encode()))
    pack = _pack_members((str(tmpdir / f"{name}.tar.gz"), gcfg.get("level", 6), members))
    result = {"status": "ok", "title": gcfg.get("title", ""), "items": items, "notes": notes[:50],
              "packed": [{"file": pack["file"], "bytes": pack["bytes"], "sha256": pack["sha256"]}],
              "files": pack["files"], "bytes": pack["raw_bytes"], "checkouts": len(checkouts),
              "measure": {"bytes": pack["raw_bytes"]},  # checkouts come and go: no file-count shrink rule here
              "seconds": round(time.monotonic() - started, 2)}
    return result


# ---------------------------------------------------------------- Git stores and working changes

def _git_path(cfg, value):
    path = Path(windows_to_wsl(value))
    if path.parts and path.parts[0] == "~":
        path = Path(cfg["home"]).joinpath(*path.parts[1:])
    if not path.is_absolute():
        raise GuardError(f"expected an absolute Git backup path: {value}")
    return path.resolve()


def _git_read(cfg, gcfg, cwd, *args, options=(), allowed=(0,)):
    # A read must not refresh the index, run a monitor or hook, or fetch a missing object.
    env = {"HOME": cfg["home"], "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "GIT_OPTIONAL_LOCKS": "0",
           "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": "", "GIT_TERMINAL_PROMPT": "0"}
    code, out, err = _run_capture(
        ["/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.untrackedCache=false",
         "-c", "core.hooksPath=/dev/null", *options, *args], env, cwd, gcfg.get("command_timeout", 180))
    if code not in allowed:
        detail = err.decode("utf-8", "replace").strip().splitlines()
        raise SnapshotError(f"{cwd.name}: git {args[0]} failed: {detail[0][:220] if detail else f'exit {code}'}")
    return out


def _git_excluded(rel, patterns):
    """Match a basename anywhere or a slash-containing pattern against a checkout-relative path prefix."""
    parts = Path(rel).parts
    path_patterns = [p for p in patterns if "/" in p]
    names = [p for p in patterns if "/" not in p]
    return any(_excluded("/".join(parts[:i]), path_patterns) or _excluded(part, names)
               for i, part in enumerate(parts, 1))


def _git_admin_path(rel):
    parts = rel.split("/")[1:]  # relative to git/ or .git/
    return parts[2:] if parts[:1] == ["worktrees"] else parts


def _git_reference_path(rel):
    parts = _git_admin_path(rel)
    return not parts or parts[0] in ("HEAD", "packed-refs", "refs", "reftable", "gitdir", "commondir",
                                     "config", "config.worktree", "shallow")


def _git_admin_members(repo, *, objects=False, refs_only=False):
    """Read objects separately; the narrow recheck lists refs and worktree registrations, not indexes or logs."""
    def skip(rel):
        name = Path(rel).name
        return (not objects and rel == ".git/objects") or name.endswith(".lock") \
            or name in ("gc.pid", "OC-SENTINEL-DO-NOT-DELETE", "+OC-SENTINEL-DO-NOT-DELETE") \
            or (rel.startswith(".git/objects/") and name.startswith("tmp_")) \
            or (refs_only and not _git_reference_path(rel))

    tree = walk_tree(repo, [".git/objects" if objects else ".git"], skip, stable=True)
    has_head = ".git/HEAD" in tree["files"] or any(m["rel"] == ".git/HEAD" for m in tree["links"])
    if tree["unreadable"] or tree["absent"] or not tree["dirs"] or (not objects and not has_head):
        raise SnapshotError("the common Git directory moved or could not be fully read")
    return sorted((dict(m, rel="git" + m["rel"][4:]) for m in
                   tree["dirs"] + tree["links"] + list(tree["files"].values())), key=lambda m: m["rel"])


def _git_reference_witness(members):
    """Check these paths as a set: for example, a loose ref may move into packed-refs without a dangling object."""
    return {m["rel"]: m.get("stamp") or m.get("link") for m in members
            if m["t"] != "dir" and _git_reference_path(m["rel"])}


@contextlib.contextmanager
def _git_workspace(cfg, stage):
    scratch = stage.container / f"K-{os.getpid()}-{secrets.token_hex(4)}.git-check"
    scratch.mkdir(mode=0o700)
    try:
        yield scratch
    finally:
        guarded_delete(scratch, stage, cfg)


def _git_external_object_pointer(rel):
    return rel in ("git/objects/info/alternates", "git/objects/info/http-alternates") or (
        rel.startswith("git/objects/pack/") and rel.endswith(".promisor"))


def _stage_git_members(members, workspace):
    """Capture stable file bytes locally; later working edits cannot invalidate a file already copied."""
    out = []
    for m in members:
        rel, kind = m["rel"], m["t"]
        # Preserve these files in the archive without letting a check borrow live or remote objects.
        dest = workspace / ("object-pointers" if _git_external_object_pointer(rel) else "") / rel
        if kind == "dir":
            dest.mkdir(parents=True, exist_ok=True)
        elif kind == "link":
            if not rel.startswith("changes/"):
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not (dest.parent / m["link"]).resolve().is_relative_to(workspace):
                    raise SnapshotError(f"{rel}: Git admin link leaves the copied store")
                dest.symlink_to(m["link"])
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(m["path"], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            with os.fdopen(fd, "rb") as source, dest.open("xb") as target:
                opening = os.fstat(source.fileno())
                if _file_stamp(opening) != m["stamp"]:
                    # An index refresh or an append before the open is fine: copy this stable file version.
                    # Connectivity checks the resulting index and reflog objects; refs still use the set witness.
                    if (stat.S_ISREG(opening.st_mode) and rel.startswith("git/") and
                            _git_admin_path(rel)[:1] in (["index"], ["logs"])):
                        m = _file_member(rel, m["path"], opening, stable=True)
                    else:
                        raise SnapshotError(f"{rel}: changed before it could be staged")
                shutil.copyfileobj(source, target, length=1 << 20)
                if target.tell() != m["size"] or _file_stamp(os.fstat(source.fileno())) != m["stamp"]:
                    raise SnapshotError(f"{rel}: changed while being staged")
            m = dict(m, path=str(dest), staged=True)
        out.append(m)
    return out


def _git_worktree_changes(cfg, gcfg, repo, path, admin, workspace, roots, excluded_roots, allow_ignored, slot):
    """Read changes against the captured index; the Library repository also includes every ignored working file."""
    rel = next((path.relative_to(root) for root in roots if path.is_relative_to(root)), Path(path.name))
    patterns = gcfg.get("exclude", [])
    record = {"path": str(path), "state": "missing"}
    if _git_excluded(rel, patterns) or any(path.is_relative_to(root) for root in excluded_roots):
        return dict(record, state="excluded"), []
    dotgit = path / ".git"
    if admin != ".":
        try:
            line = dotgit.read_bytes().rstrip(b"\r\n") if not dotgit.is_symlink() and dotgit.is_file() else b""
        except FileNotFoundError:
            return record, []
        if not line.startswith(b"gitdir: "):
            return record, []
        target = (path / windows_to_wsl(os.fsdecode(line[8:]))).resolve()
        if target != repo / ".git" / admin:
            return record, []
    elif not dotgit.is_dir() or dotgit.is_symlink():
        return record, []

    # A repository's clean filter can write (for example Git LFS). Read the working bytes, not its filtered output.
    source_index = (f"--git-dir={workspace / 'git' / admin}", f"--work-tree={path}")
    keys = _git_read(cfg, gcfg, path, "config", "--null", "--name-only", "--get-regexp",
                     r"^filter\..*\.(process|clean)$", options=source_index, allowed=(0, 1))
    filters = sorted({os.fsdecode(k).rsplit(".", 1)[0] for k in keys.split(b"\0") if k})
    options = [v for base in filters for v in
               ("-c", base + ".process=", "-c", base + ".clean=", "-c", base + ".required=false")]
    status = _git_read(cfg, gcfg, path, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=no",
                       "--ignore-submodules=all", options=(*source_index, *options))
    tracked = {os.fsdecode(row[3:]): row[:2].decode("ascii") for row in status.split(b"\0") if row}
    tracked = {rel: xy for rel, xy in tracked.items() if not _git_excluded(rel, patterns)}
    ignore_options = [f"--exclude={'/' if '/' in p else ''}{p}" for p in patterns]
    others = _git_read(cfg, gcfg, path, "ls-files", "-z", "--others", "--exclude-standard", *ignore_options,
                       options=source_index)
    untracked = {os.fsdecode(rel) for rel in others.split(b"\0") if rel and not rel.endswith(b"/")}
    if gcfg.get("include_ignored"):
        others = _git_read(cfg, gcfg, path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard",
                           options=source_index)
        untracked.update(os.fsdecode(rel) for rel in others.split(b"\0") if rel and not rel.endswith(b"/"))
    ignored = {rel for rel in allow_ignored.get(path, [])
               if Path(rel).parts and not Path(rel).is_absolute() and ".." not in Path(rel).parts
               and not _git_excluded(rel, patterns)
               and _git_read(cfg, gcfg, path, "check-ignore", "--", "./" + rel, options=source_index, allowed=(0, 1))}
    overlay = f"changes/{slot}"
    members, removed, captured = [], [], []
    for rel in sorted({rel for rel, xy in tracked.items() if xy[1] != " "} | untracked | ignored):
        p = Path(rel)
        if p.is_absolute() or ".." in p.parts or not p.parts or ".git" in p.parts or _git_excluded(rel, patterns):
            continue
        source = path / p
        try:
            st = source.lstat() if source.parent == source.parent.resolve() else None
        except (FileNotFoundError, NotADirectoryError):
            st = None
        member_path = f"{overlay}/{rel}"
        if st and stat.S_ISREG(st.st_mode):
            members.append(_file_member(member_path, source, st, stable=True))
        elif st and stat.S_ISLNK(st.st_mode):
            members.append(dict(_link_member(member_path, source, st), stamp=_file_stamp(st)))
        else:
            if rel in tracked and tracked[rel][1] != " ":
                removed.append(rel)
            continue  # not a working file: directories, nested repositories and runtime nodes
        captured.append(rel)
    record.update(admin=admin, state="changed" if tracked or members else "clean")
    if record["state"] == "changed":
        record.update(overlay=overlay if members else None, tracked=tracked, files=captured, removed=removed)
    return record, members


def _git_checkout_members(cfg, gcfg, repo, workspace, roots, excluded_roots, allow_ignored, pool):
    # The staged registrations and indexes describe the same Git copy, even if another worktree is added later.
    registrations = [(repo, ".")]
    registry = workspace / "git/worktrees"
    for entry in sorted(registry.iterdir()) if registry.is_dir() else []:
        pointer = entry / "gitdir"
        if pointer.is_file():
            admin = f"worktrees/{entry.name}"
            original = repo / ".git" / admin / windows_to_wsl(os.fsdecode(pointer.read_bytes().rstrip(b"\r\n")))
            registrations.append((original.parent.resolve(), admin))

    def capture(slot, path, admin):
        for attempt in range(2):
            try:
                record, members = _git_worktree_changes(cfg, gcfg, repo, path, admin, workspace, roots,
                                                         excluded_roots, allow_ignored, slot)
                return record, _stage_git_members(members, workspace / f"work-{attempt}")
            except (OSError, SnapshotError):
                if attempt:
                    raise

    jobs = [pool.submit(capture, slot, path, admin) for slot, (path, admin) in enumerate(registrations)]
    records, members = [], []
    wait(jobs)  # every reader is finished before an error can close its workspace
    for job in jobs:
        record, files = job.result()
        records.append(record)
        members.extend(files)
    return records, members


def _unpack_git_archive(path, dest, *, check_only=False):
    """Extract a Git recovery capsule (or its Git store for fsck), leaving user files byte for byte."""
    def filter_member(member, target):
        # Preserve a changed working symlink as a link. Do not let an admin link lead Git out of the copy.
        return (tarfile.tar_filter if member.name.startswith("changes/") and member.issym()
                else tarfile.data_filter)(member, target)

    counts = {"files": 0, "raw_bytes": 0}
    with gzip.open(path, "rb") as gz:
        with tarfile.open(fileobj=gz, mode="r|") as tar:
            def selected():
                for member in tar:
                    if member.isfile():
                        counts["files"] += 1
                        counts["raw_bytes"] += member.size
                    if check_only and (member.name.startswith("changes/") or _git_external_object_pointer(member.name)):
                        continue  # check the objects actually in this archive, without a source disk or remote
                    yield member
            tar.extractall(dest, members=selected(), filter=filter_member)
        for _ in iter(lambda: gz.read(1 << 20), b""):
            pass  # gzip validates its trailer even for a skipped member
    manifest = read_json(dest / "index.json")
    if not isinstance(manifest, dict) or not isinstance(manifest.get("worktrees"), list) or not (dest / "git").is_dir():
        raise SnapshotError(f"{path.name}: its Git store or worktree inventory is missing")
    return manifest, counts


def _git_fsck(cfg, gcfg, scratch, *, full):
    _git_read(cfg, gcfg, scratch, "fsck", "--full" if full else "--connectivity-only", "--no-dangling", "--no-progress",
              options=(f"--git-dir={scratch / 'git'}", f"--work-tree={scratch}"))


def _check_git_archive(cfg, gcfg, path, stage, packed):
    with _git_workspace(cfg, stage) as scratch:
        manifest, counts = _unpack_git_archive(path, scratch, check_only=True)
        if any(counts[key] != packed[key] for key in counts):
            raise SnapshotError(f"{path.name}: its member sizes or counts differ from the receipt")
        _git_fsck(cfg, gcfg, scratch, full=True)
        return manifest


def _git_source_witness(repo):
    """A bounded capture's source inventory: admin metadata and working-file stamps, without reading file bodies."""
    tree = walk_tree(repo, ["."], lambda rel: ".git" in Path(rel).parts, stable=True)
    rows = [(m["rel"], m.get("stamp") or m.get("link")) for m in
            list(tree["files"].values()) + tree["links"] + _git_admin_members(repo)]
    rows += [("unreadable", row) for row in tree["unreadable"]]
    encoded = json.dumps(sorted(rows, key=lambda r: r[0]), sort_keys=True).encode()
    return {"sha256": hashlib.sha256(encoded).hexdigest(), "working_files": len(tree["files"]),
            "unreadable": len(tree["unreadable"])}


# @beacon[
#   id=backup@pack_git_repository,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The shared Git recovery capture: stages objects and metadata, witnesses refs, checks connectivity and saves each checkout's changes against its captured index. The Library opts into ignored files, before/after source witnesses and repacking only the private staged object store; ordinary K copies stay unchanged.,
# ]
def _pack_git_repository(cfg, gcfg, repo, target, stage, roots, excluded_roots, allow_ignored, pool):
    """Capture a Git store and overlays; optional Library compaction never writes in the source repository."""
    before = _git_source_witness(repo) if gcfg.get("capture_witness") else None
    started = iso(utc_now())
    with _git_workspace(cfg, stage) as workspace:
        objects = _stage_git_members(_git_admin_members(repo, objects=True), workspace)
        admin = _git_admin_members(repo)
        metadata = _stage_git_members(admin, workspace)
        if _git_reference_witness(admin) != _git_reference_witness(_git_admin_members(repo, refs_only=True)):
            raise SnapshotError("Git refs or worktree registrations changed during staging")
        _git_fsck(cfg, gcfg, workspace, full=False)
        records, work = _git_checkout_members(cfg, gcfg, repo, workspace, roots, excluded_roots, allow_ignored, pool)
        capture = {}
        if before is not None:
            after = _git_source_witness(repo)
            capture = {"started_at": started, "finished_at": iso(utc_now()), "before": before, "after": after,
                       "source_changed": before != after,
                       "basis": "Captured refs and indexes with working bytes read during the capture window."}
        manifest = {"repository": str(repo), "worktrees": records}
        if capture:
            manifest["capture"] = capture
        if gcfg.get("compact"):
            # Only this disposable Git store is repacked. Keep unreachable packed objects as well as all refs,
            # reflogs and indexes; loose unreachable objects remain in the staged store too.
            _git_read(cfg, gcfg, workspace, "repack", "-a", "-d", "--keep-unreachable",
                      options=(f"--git-dir={workspace / 'git'}", f"--work-tree={workspace}"))
            tree = walk_tree(workspace, ["git/objects"], [], stable=True)
            pointers = [m for m in objects if _git_external_object_pointer(m["rel"])]
            objects = tree["dirs"] + tree["links"] + list(tree["files"].values()) + pointers
            _git_fsck(cfg, gcfg, workspace, full=False)
        index = _bytes_member("index.json", json.dumps(manifest, indent=1).encode())
        pack = _pack_members((target, gcfg.get("level", 1), [*objects, *metadata, *work, index]))
        if pack["errors"] or pack["short"]:
            raise SnapshotError(f"a staged member could not be read: {(pack['errors'] or pack['short'])[0]}")
    return ({k: pack[k] for k in ("file", "bytes", "sha256", "files", "raw_bytes")},
             {"file": target.name, "worktrees": len(records), "dirty": sum(r["state"] == "changed" for r in records),
              "working_bytes": sum(m.get("size", 0) for m in work), **({"capture": capture} if capture else {})})


# @beacon[
#   id=backup@pack_git_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Captures the ordinary K roots or an explicit repository list for the daily Library item, using the shared staged Git capture. Retries misses in later passes and records each repository independently; no source writes. K's exclusions and retention are unchanged.,
# ]
def pack_git_group(cfg, name, gcfg, tmpdir, zones_, earlier):
    """Capture discovered or explicitly named repositories independently, retrying misses in later passes."""
    started = time.monotonic()
    roots = sorted({_git_path(cfg, path) for path in gcfg.get("roots", [])})
    excluded_roots = [_git_path(cfg, path) for path in gcfg.get("exclude_worktree_roots", [])]
    allow_ignored = {_git_path(cfg, path): values for path, values in gcfg.get("allow_ignored", {}).items()}
    patterns = gcfg.get("exclude", [])
    explicit = {_git_path(cfg, path) for path in gcfg.get("repositories", [])}
    repos = {p for p in explicit if (p / ".git").is_dir() and not (p / ".git").is_symlink()}
    missing = [str(p) for p in explicit - repos]
    for root in roots:
        try:
            repos.update(p for p in root.iterdir() if not p.is_symlink() and not _git_excluded(p.name, patterns)
                         and (p / ".git").is_dir() and not (p / ".git").is_symlink())
        except FileNotFoundError:
            missing.append(str(root))
    previous_misses = earlier.get("missed_repositories", {})
    for source in sorted(earlier.get("repositories", {}).keys() | previous_misses.keys()):
        path = Path(source)
        if path.parent in roots and path not in repos and not _git_excluded(path.name, patterns):
            missing.append(source)
    result = {"status": "ok", "title": gcfg.get("title", ""), "mode": "full", "packed": [], "repositories": {},
              "files": 0, "bytes": 0, "missing_required": missing, "measure": {"files": len(repos)}}
    retry_zone = Zone("git-attempt", zones_["tmp"].root, LOCAL_ID, tmpdir, GIT_PACK_RE, "file")
    pending = list(enumerate(sorted(repos)))
    errors = {}
    with ThreadPoolExecutor(max_workers=int(gcfg.get("scan_workers", 8))) as pool:
        for attempt, delay in enumerate(GIT_RETRY_DELAYS, 1):
            if not pending:
                break
            if delay:
                time.sleep(delay)
            retry = []
            for slot, repo in pending:
                target = tmpdir / f"{name}-{slot}.tar.gz"
                source = str(repo)
                try:
                    packed, archived = _pack_git_repository(cfg, gcfg, repo, target, zones_["git-check"],
                                                            roots, excluded_roots, allow_ignored, pool)
                    errors.pop(source, None)
                    result["repositories"][source] = dict(archived, attempts=attempt)
                    result["packed"].append(packed)
                    result["files"] += packed["files"]
                    result["bytes"] += packed["raw_bytes"]
                except (OSError, EOFError, ValueError, SnapshotError, tarfile.TarError, zlib.error) as error:
                    guarded_delete(target, retry_zone, cfg)
                    retry.append((slot, repo))
                    errors[source] = {"error": str(error)[:300], "attempts": attempt,
                                      "consecutive": previous_misses.get(source, {}).get("consecutive", 0) + 1}
            pending = retry
    if errors:
        result.update(mode="partial", missed_repositories=errors)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def _git_miss_line(source, missed):
    count = missed["consecutive"]
    runs = "one run" if count == 1 else f"{count} consecutive runs"
    return f"K: {Path(source).name} missed on {runs}: {missed['error']}"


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


def _git_last_good(snaps, sources):
    """Find the latest published archive of each requested repository on this backup disk."""
    wanted = set(sources)
    found = {}
    for snap in reversed(snaps):
        if not wanted:
            break
        entry = ((snap["receipt"] or {}).get("groups") or {}).get("K") or {}
        if entry.get("status") != "ok":
            continue
        for source in wanted.intersection(entry.get("repositories", {})):
            found[source] = snap
            wanted.remove(source)
    return found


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
#   slice_labels=opc-backup,opc-stores,
#   kind=ast,
#   comment=Guard 4: applies the shared ladder and each own-folder group's retention. K keeps its daily and weekly copies and the last good archive of any repository missed on the newest run, independently on each disk. Preserves dependencies, floors, unknown folders and unreadable receipts, and caps removals per run.,
# ]
def plan_thinning(snaps, cfg, tz=None):
    """Keep the ladder, dependencies and last good Git archives for current misses; cap removals per run."""
    tz = tz or datetime.now().astimezone().tzinfo
    ladder = cfg.get("ladder", {})
    keep = {}
    retained = {g["folder"]: (name, g["retention"], group_tiers(g)) for name, g in (cfg.get("groups") or {}).items()
                if g.get("retention") and g.get("folder")}
    words = {"6h": "6-hourly", "1h": "hourly", "daily": "copy"}

    def mark(snap, why):
        keep.setdefault(snap["name"], []).append(why)

    for snap in snaps:
        label = snap.get("label")
        if label is not None and (label not in retained or snap["tier"] not in retained[label][2]):
            mark(snap, f"folder {snap['name']} has no retention here: kept")
        elif label is None and snap["tier"] not in LADDER_TIERS:
            mark(snap, f"kind {snap['tier']} is not thinned here")
        elif not snap["receipt"]:
            mark(snap, "its receipt is unreadable: kept")
    local = lambda s: s["at"].astimezone(tz)
    week = lambda s: local(s).date() - timedelta(days=(local(s).weekday() + 1) % 7)
    for label, (group, rules, tiers) in retained.items():
        # Only folders holding a good copy count toward the retention; a failed run's folder can go.
        own = [s for s in snaps if s.get("label") == label and s["tier"] in tiers and
               (((s["receipt"] or {}).get("groups") or {}).get(group) or {}).get("status") == "ok"]
        newest = int(rules.get("newest", rules.get(tiers[0], 4)))
        for snap in own[-newest:]:
            mark(snap, f"{group} {words.get(tiers[0], tiers[0])}: among the newest {newest}")
        if rules.get("daily"):
            for snap in _bucket_firsts(own, lambda s: local(s).date())[-int(rules["daily"]):]:
                mark(snap, f"{group} daily: first of {local(snap):%a %d %b}")
        if rules.get("weekly"):
            for snap in _bucket_firsts(own, week)[-int(rules["weekly"]):]:
                mark(snap, f"{group} weekly: first of the week from Sunday {week(snap):%d %b}")
        if own:
            mark(own[-1], f"the newest copy of {group}")
            if group == "K":
                missed = own[-1]["receipt"]["groups"]["K"].get("missed_repositories", {})
                for source, held in sorted(_git_last_good(own, missed).items()):
                    mark(held, f"K: last good copy of {source}")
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


def record_run(root, entry, prefix=""):
    """receipts/: last-run, last-success or last-failure, and one line in runs.jsonl (rotated at 512 KB).

    The Library job keeps its own (prefix "library-"): library-last-run.json and so on."""
    folder = Path(root) / "receipts"
    folder.mkdir(exist_ok=True)
    write_json_atomic(folder / f"{prefix}last-run.json", entry)
    if entry.get("outcome") == "ok":
        write_json_atomic(folder / f"{prefix}last-success.json", entry)
    elif entry.get("outcome") in ("failed", "alarm"):
        write_json_atomic(folder / f"{prefix}last-failure.json", entry)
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
    for zone_name in ("tmp", "stage", "git-check", "library-stage"):
        zone = zones_.get(zone_name)
        if not zone:
            continue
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
#   comment=oc.sh backup run: publishes this tier's snapshots under the single-flight lock, latches shrink alarms and thins after a clean run. Daily includes ordinary K and its optional second disk; these local snapshots stay out of the Library, whose standalone unit makes its own nexus-data capture. The Library job (when requested) or hourly catch-up follows under the same lock. Exit 0 ok or skipped, 1 failed, 3 alarm.,
# ]
def run_snapshot(cfg, tier, now=None, library=None):
    """Snapshot this tier, copy K to its configured second disk if enabled, thin, then run the Library job if due."""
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
    wait = cfg.get("daily_lock_wait_seconds", 900) if tier in ("daily", "6h", "1h") else 0
    with run_lock(cfg, wait, tier) as lock:
        if lock["busy"]:
            return _busy_skip(cfg, lock, entry, root, f"wsl-backup {tier} {name}")
        write_json_atomic(root / "receipts" / "current-run.json",
                          {"state": "running", "tier": tier, "started_at": iso(started), "pid": os.getpid()})
        try:
            try:
                code, entry = _run_locked(cfg, tier, name, started, clock, entry, zones_, root)
            except Exception as error:  # noqa: BLE001 - a crashed run still leaves its receipt and a journal line
                entry.update(outcome="failed", error=f"{type(error).__name__}: {error}"[:400],
                             finished_at=iso(utc_now()))
                with contextlib.suppress(OSError):
                    record_run(root, entry)
                print(f"wsl-backup {tier} {name} FAILED: {entry['error']}")
                code = EXIT_FAILED
            if library:
                lib_code, lib_entry = _library_guarded(cfg, root, now=now, catch_up=library == "catch-up")
                if lib_entry is not None:
                    entry["library"] = {k: lib_entry.get(k) for k in ("set", "outcome", "reason", "error")}
                code = code or lib_code
            return code, entry
        finally:
            with contextlib.suppress(OSError):
                write_json_atomic(root / "receipts" / "current-run.json",
                                  {"state": "finished", "tier": tier, "started_at": iso(started),
                                   "finished_at": iso(utc_now()), "pid": os.getpid()})


def _busy_skip(cfg, lock, entry, root, title, prefix=""):
    """Another run holds the lock: an expected skip inside a long run's limit, a failure past it."""
    holder = lock.get("holder") or {}
    held = None
    with contextlib.suppress(ValueError, TypeError, KeyError):
        held = (utc_now() - datetime.strptime(holder["started_at"], "%Y-%m-%dT%H:%M:%SZ")
                .replace(tzinfo=timezone.utc)).total_seconds() / 60
    limit = _busy_limit(cfg, holder.get("tier"))
    too_long = held is not None and held > limit
    # A 15-minute run that lands inside a 6-hour (or daily, hourly, Library) run is the plan's skipped slot.
    expected = not too_long and holder.get("tier") in LONG_TIERS
    reason = (f"another run (pid {holder.get('pid')}, {holder.get('tier')}) has held the lock for "
              f"{held or 0:.0f} min (limit {limit:.0f})" if too_long else
              f"expected: the {holder.get('tier')} run (started {holder.get('started_at')}) holds the lock"
              if expected else f"another run ({holder.get('tier')}) is in progress")
    entry.update(outcome="failed" if too_long else "skipped", expected=expected, reason=reason,
                 finished_at=iso(utc_now()), holder=holder, error=reason if too_long else None)
    record_run(root, entry, prefix)
    print(f"{title} {'FAILED' if too_long else 'skipped'}: {reason}")
    return (EXIT_FAILED if too_long else 0), entry


def _unchanged_copy(cfg, group, gcfg, previous, snapshots_dir):
    """J: when its files are exactly those of its newest good copy, that copy's record (else None)."""
    earlier = (previous.get("groups") or {}).get(group) or {}
    holder = earlier.get("held_in") or earlier.get("copy_in")
    if earlier.get("status") != "ok" or not holder or not (snapshots_dir / holder).is_dir():
        return None
    witness = tree_witness(cfg, gcfg)
    if witness != earlier.get("witness"):
        return None
    return {"status": "ok", "title": gcfg.get("title", ""), "mode": "unchanged", "copy_in": holder,
            "witness": witness, "files": earlier.get("files"), "bytes": earlier.get("bytes"),
            "measure": earlier.get("measure")}


def _run_locked(cfg, tier, name, started, clock, entry, zones_, root):
    cleaned, problems = _cleanup_leftovers(cfg, zones_)
    snaps = list_snapshots(root)
    previous = previous_by_group(snaps)  # each group against its own last copy
    selected = [(g, gcfg) for g, gcfg in cfg["groups"].items() if tier in group_tiers(gcfg)]
    # Groups with a folder have their own retention. The last published K records both copies and misses.
    git_cfg = dict(selected).get("K") or {}
    if git_cfg:
        previous["git"] = next((r for s in reversed(snaps)
                                if (r := (((s["receipt"] or {}).get("groups") or {}).get("K") or {}))
                                and r.get("status") == "ok"), {})
    shared = [(g, gcfg) for g, gcfg in selected if not gcfg.get("folder")]
    unchanged = {}
    own = []
    for g, gcfg in selected:
        if not gcfg.get("folder"):
            continue
        if gcfg.get("only_when_changed") and gcfg["kind"] == "tree":
            same = _unchanged_copy(cfg, g, gcfg, previous, zones_["snapshots"].container)
            if same:
                unchanged[g] = same
                continue
        own.append((f"{name}-{gcfg['folder']}", [(g, gcfg)]))
    units = ([(name, shared)] if shared else []) + own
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
    git_receipt = None
    for unit, groups in units:
        receipt, unit_failures, unit_warnings = _pack_unit(cfg, tier, unit, groups, started, clock, zones_,
                                                           previous, base, unchanged if unit == name else None)
        failures += unit_failures
        warnings += unit_warnings
        alarms += receipt["alarms"]
        lines.update({g: _group_line(r) for g, r in receipt["groups"].items()})
        names.append(unit)
        if receipt["alarms"]:
            latched = latch_alarms(root, receipt["alarms"], unit)
        if receipt["groups"].get("K", {}).get("status") == "ok":
            git_receipt = receipt
    latched = latched or read_json(root / "receipts" / "ALARM.json")
    thinning = {"removed": [], "skipped": None}
    git_notes = {_git_miss_line(source, missed) for source, missed in
                 (git_receipt or {}).get("groups", {}).get("K", {}).get("missed_repositories", {}).items()}
    if latched:
        thinning["skipped"] = "an alarm is latched (oc.sh backup status; oc.sh backup ack after checking)"
    elif any(note not in git_notes for note in failures + warnings):
        thinning["skipped"] = "this run was not clean"
    else:
        # A partial K has a receipt and pins each missed repository's last good copy on that disk.
        plan = plan_thinning(list_snapshots(root), cfg)
        thinning["removed"], thin_problems = apply_thinning(cfg, plan, zones_)
        thinning["deferred"] = len(plan["deferred"])
        problems += thin_problems
    if git_receipt and git_cfg.get("second_root"):
        try:
            entry["git_second_disk"] = copy_git_to_second_disk(cfg, root, git_receipt,
                                                              thin=not thinning["skipped"])
        except (OSError, GuardError, SnapshotError) as error:
            failures.append(f"K second disk: {error}"[:400])
    outcome = "alarm" if latched else "failed" if failures else "ok"
    entry.update(outcome=outcome, finished_at=iso(utc_now()), seconds=round(time.monotonic() - clock, 1),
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


def _pack_unit(cfg, tier, unit, groups, started, clock, zones_, previous, base, unchanged=None):
    """Pack one snapshot folder's groups into a temporary folder, write its receipt, rename it into snapshots/.

    unchanged: own-folder groups found unchanged (J), recorded in this shared folder's receipt (copy_in names
    their folder, which is no dependency: J's own retention keeps it). Returns the receipt, the failures (an item
    not ok twice in a row, §5.3) and the warnings (not ok once). A K repository miss is independent of its peers."""
    tmpdir = zones_["tmp"].container / f".tmp-{unit}-{os.getpid()}"
    final = zones_["snapshots"].container / unit
    tmpdir.mkdir()
    receipt = {"tool": "oc-backup", "version": 1, "snapshot": unit, "tier": tier, "started_at": iso(started),
               "host": socket.gethostname(), "home": cfg["home"], "commit": _tool_commit(), "groups": {}}
    for group_name, gcfg in groups:
        try:
            if gcfg["kind"] == "tree":
                result = pack_tree_group(cfg, group_name, gcfg, tmpdir, zones_, previous, base, unit)
            elif gcfg["kind"] == "nodes":
                result = pack_nodes_group(cfg, group_name, gcfg, tmpdir)
            elif gcfg["kind"] == "rebuild":
                result = pack_rebuild_group(cfg, group_name, gcfg, tmpdir)
            elif gcfg["kind"] == "git":
                result = pack_git_group(cfg, group_name, gcfg, tmpdir, zones_, previous.get("git") or {})
            else:
                result = pack_sqlite_group(cfg, group_name, gcfg, tmpdir, zones_, previous, tier, unit,
                                           zones_["snapshots"].container)
        except (OSError, SnapshotError, sqlite3.Error, tarfile.TarError, GuardError) as error:
            result = {"status": "failed", "title": gcfg.get("title", ""),
                      "error": f"{type(error).__name__}: {error}"[:400]}
            if isinstance(error, NoRoomError):
                result["no_room"] = True
        receipt["groups"][group_name] = result
    receipt["groups"].update(unchanged or {})
    receipt["depends_on"] = sorted(
        {g.get("base") for g in receipt["groups"].values() if g.get("base") and g["base"] != unit} |
        {g.get("held_in") for g in receipt["groups"].values() if g.get("held_in") and g["held_in"] != unit})
    items = {}
    for group_name, group in receipt["groups"].items():
        items[group_name] = "ok" if group.get("status") == "ok" else group.get("status") or "failed"
        items.update(group.get("items") or {})
    receipt["items"] = items
    prev_items = previous.get("items") or {}
    errors = {g: r.get("error") for g, r in receipt["groups"].items() if r.get("status") != "ok"}
    failures, warnings = [], []
    nothing = all(r.get("status") == "failed" for r in receipt["groups"].values())
    for key, value in items.items():
        if value == "ok":
            continue
        twice = prev_items.get(key, "ok") != "ok"
        # At once, not only the second time: no room to stage (it will not fix itself), or a folder with no
        # good copy at all (nothing was backed up by this run).
        now = twice or nothing or (receipt["groups"].get(key) or {}).get("no_room")
        why = f"{key}: {errors[key]}" if key in errors else f"{key}: {value}"
        (failures if now else warnings).append(why + (" (twice in a row)" if twice else ""))
    for source, missed in receipt["groups"].get("K", {}).get("missed_repositories", {}).items():
        (failures if missed["consecutive"] >= 2 else warnings).append(_git_miss_line(source, missed))
    receipt["alarms"] = shrink_alarms(receipt, previous, cfg)
    receipt["finished_at"] = iso(utc_now())
    receipt["seconds"] = round(time.monotonic() - clock, 1)
    write_json_new(tmpdir / "receipt.json", receipt)
    _publish_snapshot(tmpdir, final)
    return receipt, failures, warnings


def _publish_snapshot(tmpdir, final):
    """Publish one complete, dated directory by a same-volume rename."""
    for attempt in range(6):  # Windows may hold a just-written file open for a moment (a virus scan)
        try:
            os.rename(tmpdir, final)
            return
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.5 * 2 ** attempt)


def _group_line(result):
    if result.get("status") != "ok":
        return f"{(result.get('status') or 'failed').upper()} ({(result.get('error') or '')[:80]})"
    packed = sum(p["bytes"] for p in result.get("packed") or [])
    if result.get("mode") == "unchanged":
        return f"unchanged (in {result.get('held_in') or result.get('copy_in')})"
    if result.get("mode") == "delta":
        return f"delta {result.get('files')} files {_mb(packed)} of {result.get('tree_files')}"
    if result.get("missed_repositories"):
        got = len(result["repositories"])
        return f"{got} of {got + len(result['missed_repositories'])} repositories {_mb(packed)}"
    return f"{result['files']} files {_mb(packed)}" if "files" in result else _mb(packed)


# ---------------------------------------------------------------- the Library: credential-free daily and weekly sets

SECRET_KEY_RE = re.compile(r"(?i)(token|secret|password|passwd|api_?key|apikey|private_?key|login|controlkey|"
                           r"runtimekey|authorization|cookie|^access$|^refresh$|^key$)$")
TEXT_SECRET_RE = re.compile(rb"(?im)^[ \t]*[\w.-]*(?:token|secret|password|api_?key)[ \t]*[:=][ \t]*['\"]?"
                            rb"([^\s'\"]{16,})")
PEM_RE = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(.*?)-----END", re.S)
# A reference or an example is no secret: OpenCode's "Bearer {file:…}" header, a plugin's "${API_KEY}".
PLACEHOLDER_RE = re.compile(rb"\$\{|\{env:|\{file:|(?i:your[-_ ]|example|placeholder|changeme)|<[A-Za-z_ -]{3,}>"
                            rb"|^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")  # an e-mail address is a name, not a secret
MIN_SECRET = 16
REDACTED = b"<redacted:oc-backup>"
MINE_JSON_MAX = 4 << 20


def _local_now():
    return datetime.now().astimezone()


def _json_leaves(obj, path=()):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield from _json_leaves(value, path + (str(key),))
    elif isinstance(obj, list):
        for index, value in enumerate(obj):
            yield from _json_leaves(value, path + (str(index),))
    else:
        yield path, obj


class SecretSet:
    """Known secret values, held in memory only (never written anywhere): each with a label naming its source."""

    def __init__(self):
        self.values = {}

    def add(self, value, label):
        if isinstance(value, str):
            value = value.encode("utf-8")
        if not isinstance(value, bytes):
            return
        value = value.strip()
        if len(value) < MIN_SECRET or PLACEHOLDER_RE.search(value):
            return
        self.values.setdefault(value, label)
        for scheme in (b"Bearer ", b"Basic ", b"bearer "):
            if value.startswith(scheme):
                self.add(value[len(scheme):], label)

    def mine(self, data, label, raw=False):
        """A raw token file whole; JSON leaves under secret-named keys; `key: value` lines; a PEM key's body."""
        if raw:
            self.add(data, label)
            return
        try:
            obj = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            obj = None
        if isinstance(obj, (dict, list)):
            for path, value in _json_leaves(obj):
                if path and isinstance(value, str) and SECRET_KEY_RE.search(path[-1]):
                    self.add(value, f"{label}:{path[-1]}")
            return
        for match in TEXT_SECRET_RE.finditer(data):
            self.add(match[1], f"{label}:line")
        for match in PEM_RE.finditer(data):
            lines = [line.strip() for line in match[1].splitlines() if len(line.strip()) >= MIN_SECRET]
            for line in lines[:1] + lines[len(lines) // 2:len(lines) // 2 + 1] + lines[-1:]:
                self.add(line, f"{label}:private-key")

    def needles(self):
        return sorted(self.values.items(), key=lambda item: -len(item[0]))  # longest first

    def by_source(self):
        out = {}
        for label in self.values.values():
            source = label.split(":")[0] + ":" + label.split(":")[1] if label.count(":") else label
            out[source] = out.get(source, 0) + 1
        return out


def _scrub(data, needles, mask=True):
    """Count every known value in data, and (mask) overwrite each with a same-length marker: sizes and offsets
    stay, so a SQLite file inside a tree stays well formed."""
    counts = {}
    for needle, label in needles:
        found = data.count(needle)
        if found:
            counts[label] = counts.get(label, 0) + found
            if mask:
                data = data.replace(needle, (REDACTED + b"#" * len(needle))[:len(needle)])
    return data, counts


def _add_counts(total, more):
    for label, count in (more or {}).items():
        total[label] = total.get(label, 0) + count
    return total


def _count_chunk(buf, tail, needles):
    """Matches in buf (tail + new bytes) not already counted in the tail, which ended the previous buffer."""
    counts = {}
    for needle, label in needles:
        found = buf.count(needle) - (tail.count(needle) if tail else 0)
        if found > 0:
            counts[label] = counts.get(label, 0) + found
    return counts


def _scan_stream(chunks, needles):
    counts, tail = {}, b""
    keep = max((len(n) for n, _ in needles), default=1) - 1
    for chunk in chunks:
        buf = tail + chunk
        _add_counts(counts, _count_chunk(buf, tail, needles))
        tail = buf[-keep:] if keep else b""
    return counts


def _gz_chunks(path, size=16 << 20):
    with gzip.open(path, "rb") as handle:
        for block in iter(lambda: handle.read(size), b""):
            yield block


def _scan_gz_job(job):
    path, needles = job
    return str(path), _scan_stream(_gz_chunks(path), needles)


def _scan_range_job(job):
    path, start, end, needles = job
    keep = max((len(n) for n, _ in needles), default=1) - 1
    with open(path, "rb") as handle:
        handle.seek(start)
        buf = handle.read(end - start + keep)
    counts = {}
    for needle, label in needles:  # a match starting in [start, end) belongs here; the overhang to the next range
        found = buf.count(needle) - buf[end - start:].count(needle)
        if found > 0:
            counts[label] = counts.get(label, 0) + found
    return counts


def _pool(workers):
    import multiprocessing
    from concurrent.futures import ProcessPoolExecutor
    return ProcessPoolExecutor(max_workers=max(1, workers), mp_context=multiprocessing.get_context("fork"))


def scan_files(paths, needles, workers=8, gz=True):
    """Every byte of each file (decompressed when gz) searched for every known value: {file name: {label: n}}."""
    if not needles or not paths:
        return {Path(p).name: {} for p in paths}
    if gz:
        with _pool(min(workers, len(paths))) as pool:
            return {Path(p).name: c for p, c in pool.map(_scan_gz_job, [(str(p), needles) for p in paths])}
    out = {}
    chunk = 64 << 20
    for path in paths:
        size = os.path.getsize(path)
        jobs = [(str(path), offset, min(offset + chunk, size), needles) for offset in range(0, size, chunk)] or []
        counts = {}
        with _pool(workers) as pool:
            for part in pool.map(_scan_range_job, jobs):
                _add_counts(counts, part)
        out[Path(path).name] = counts
    return out


def _sqlite_scan_job(job):
    path, table, columns, lo, hi, needles, want_rows = job
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True)
    con.text_factory = bytes
    counts, hits, rows, size = {}, {}, [], 0
    cols = ", ".join(f'"{c}"' for c in columns)
    rowid = "rowid, " if lo is not None else "NULL, "
    sql = f'SELECT {rowid}{cols} FROM "{table}"' + (" WHERE rowid BETWEEN ? AND ?" if lo is not None else "")

    def flush():
        found = _count_chunk(b"\0".join(v for r in rows for v in r[1:] if isinstance(v, bytes)), b"", needles)
        _add_counts(counts, found)
        if found and want_rows:  # a rare batch with a hit: which rows and columns, for the scrub's UPDATE
            present = [(i, n) for i, (n, label) in enumerate(needles) if label in found]
            for row in rows:
                for column, value in zip(columns, row[1:]):
                    if isinstance(value, bytes):
                        for index, needle in present:
                            if needle in value:
                                hits.setdefault(f"{column}\0{index}", []).append(row[0])

    try:
        for row in con.execute(sql, (lo, hi) if lo is not None else ()):
            rows.append(row)
            size += sum(len(v) for v in row[1:] if isinstance(v, bytes))
            if size >= 32 << 20:
                flush()
                rows, size = [], 0
        if rows:
            flush()
    finally:
        con.close()
    return table, counts, hits


def sqlite_secret_counts(path, needles, workers=8, rows=False):
    """Every TEXT and BLOB value of every table read through SQLite (a value split across overflow pages is whole
    here) and searched for every known value: {table: {label: n}}; tables are split by rowid across workers.
    rows=True also returns where: {table: {"column\\0needle index": [rowid, …]}}."""
    if not needles:
        return ({}, {}) if rows else {}
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True)
    jobs = []
    try:
        for table, sql in con.execute("SELECT name, sql FROM sqlite_master WHERE type='table'").fetchall():
            columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
            if not columns:
                continue
            if "without rowid" in (sql or "").lower():
                jobs.append((str(path), table, columns, None, None, needles, rows))
                continue
            lo, hi = con.execute(f'SELECT min(rowid), max(rowid) FROM "{table}"').fetchone()
            if lo is None:
                continue
            parts = max(1, min(workers, (hi - lo) // 20000 + 1))
            step = (hi - lo) // parts + 1
            jobs += [(str(path), table, columns, lo + i * step, min(hi, lo + (i + 1) * step - 1), needles, rows)
                     for i in range(parts)]
    finally:
        con.close()
    out, where = {}, {}
    with _pool(workers) as pool:
        for table, counts, hits in pool.map(_sqlite_scan_job, jobs):
            if counts:
                _add_counts(out.setdefault(table, {}), counts)
            for key, rowids in hits.items():
                where.setdefault(table, {}).setdefault(key, []).extend(rowids)
    return (out, where) if rows else out


def _omitted(name, patterns):
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _library_member(name, data, rules):
    """One file member bound for the Library: (bytes, counts) or None when left out; masks known values and, for
    a small JSON file, any value under a secret-named key (a run folder's mcp.json Authorization header)."""
    if _omitted(name, rules["omit"]):
        return None
    counts = {}
    if rules["mask"] and name.endswith(".json") and len(data) <= MINE_JSON_MAX:
        local = SecretSet()
        local.mine(data, f"{rules['group']}:{name}")
        extra = [(v, label) for v, label in local.needles() if v not in rules["known"]]
        if extra:
            data, found = _scrub(data, extra)
            _add_counts(counts, found)
    data, found = _scrub(data, rules["needles"], rules["mask"])
    return data, _add_counts(counts, found)


def _library_tar_job(job):
    """Re-pack one local tar.gz for the Library (left-out members, masked values): written to out, or, with
    wanted, only those files returned to the caller."""
    source, out, wanted, rules, level = job
    stats = {"files": 0, "raw_bytes": 0, "omitted": [], "masked": {}}
    collected = []

    def handle(tar_out):
        with tarfile.open(source, "r:gz") as tar:
            for member in tar:
                if wanted is not None and not (member.isfile() and member.name in wanted):
                    continue
                if member.isfile():
                    data = tar.extractfile(member).read()
                    kept = _library_member(member.name, data, rules)
                    if kept is None:
                        stats["omitted"].append(member.name)
                        continue
                    data, counts = kept
                    _add_counts(stats["masked"], counts)
                    info = copy.copy(member)
                    info.size = len(data)
                    stats["files"] += 1
                    stats["raw_bytes"] += len(data)
                    if tar_out is None:  # back to the parent process: a TarInfo read from a file does not pickle
                        collected.append(({"name": info.name, "mode": info.mode, "uid": info.uid, "gid": info.gid,
                                           "uname": info.uname, "gname": info.gname, "mtime": info.mtime,
                                           "pax": dict(info.pax_headers)}, data))
                    else:
                        tar_out.addfile(info, io.BytesIO(data))
                elif _omitted(member.name, rules["omit"]):
                    stats["omitted"].append(member.name)
                elif tar_out is not None:
                    tar_out.addfile(member)

    if out is None:
        handle(None)
        stats["collected"] = collected
        return stats
    with open(out, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, \
                tarfile.open(fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT) as tar_out:
            handle(tar_out)
        raw.flush()
        os.fsync(raw.fileno())
    stats.update(file=Path(out).name, bytes=writer.bytes, sha256=writer.sha.hexdigest())
    return stats


def _write_tar(out, members, level):
    """A new tar.gz of (member fields, bytes) pairs, fsynced: its name, size and checksum."""
    with open(out, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, \
                tarfile.open(fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT) as tar:
            for fields, data in members:
                info = tarfile.TarInfo(fields["name"])
                info.mode, info.uid, info.gid = fields["mode"], fields["uid"], fields["gid"]
                info.uname, info.gname, info.mtime, info.size = fields["uname"], fields["gname"], fields["mtime"], len(data)
                info.pax_headers = {k: v for k, v in fields.get("pax", {}).items() if k not in ("size", "path")}
                tar.addfile(info, io.BytesIO(data))
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(out).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def _copy_file(source, target, expect_sha=None):
    """Copy a packed file into a new staged file, fsyncing it and checking its checksum."""
    digest = hashlib.sha256()
    with open(source, "rb") as src, open(target, "xb") as dst:
        for block in iter(lambda: src.read(8 << 20), b""):
            digest.update(block)
            dst.write(block)
        dst.flush()
        os.fsync(dst.fileno())
    sha = digest.hexdigest()
    if expect_sha and sha != expect_sha:
        raise SnapshotError(f"{Path(source).name}: checksum {sha[:12]} is not the receipt's {expect_sha[:12]}")
    return {"file": Path(target).name, "bytes": os.path.getsize(target), "sha256": sha}


def _git_second_root(cfg):
    value = cfg["groups"].get("K", {}).get("second_root")
    return check_root(_git_path(cfg, value), GIT_SECOND_ID, cfg) if value else None


# @beacon[
#   id=backup@copy_git_to_second_disk,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=When K's second root is enabled, copies the finished dated Git archives and receipt with checksum checks, then atomically publishes on that disk and applies K's own retention. Never rereads a source or sends K to the Library.,
# ]
def copy_git_to_second_disk(cfg, local, receipt, *, thin):
    """Copy one published K snapshot, not its sources, into the marked second disk."""
    root = _git_second_root(cfg)
    zones_ = _snapshot_zones(root, GIT_SECOND_ID)
    _, problems = _cleanup_leftovers(cfg, zones_)
    snapshot = receipt["snapshot"]
    final = zones_["snapshots"].container / snapshot
    tmpdir = zones_["tmp"].container / f".tmp-{snapshot}-{os.getpid()}"
    if os.path.lexists(final):
        raise GuardError(f"{final} already exists: dated copies are not overwritten")
    tmpdir.mkdir()
    try:
        for item in receipt["groups"]["K"]["packed"]:
            _copy_file(local / "snapshots" / snapshot / item["file"], tmpdir / item["file"], item["sha256"])
        write_json_new(tmpdir / "receipt.json", receipt)
        _publish_snapshot(tmpdir, final)
    finally:
        guarded_delete(tmpdir, zones_["tmp"], cfg)
    removed, issues = apply_thinning(cfg, plan_thinning(list_snapshots(root), cfg), zones_) if thin else ([], [])
    return {"snapshot": snapshot, "removed": removed, "problems": problems + issues}


def _library_sources(snaps):
    """For every group, the newest local snapshot holding a good packed copy (C: the newest full daily base)."""
    out = {}
    for snap in reversed(snaps):
        for group, result in ((snap["receipt"] or {}).get("groups") or {}).items():
            if group in out or result.get("status") != "ok" or not result.get("packed"):
                continue
            if group == "C" and result.get("mode") != "full":
                continue
            out[group] = (snap, result)
    return out


def _library_sets(folder, regex):
    out = []
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    for entry in entries:
        match = regex.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        out.append({"name": entry.name, "path": Path(entry.path), "at": parse_stamp(match[1]),
                    "label": match[2] if match.lastindex and match.lastindex >= 2 else None,
                    "receipt": read_json(Path(entry.path) / "receipt.json")})
    out.sort(key=lambda s: (s["at"], s["name"]))
    return out


def _week_start(day):
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _rules(cfg, group, secrets, mask_extra=()):
    gcfg = cfg["groups"].get(group, {})
    none = cfg.get("library_credentials", "none") == "none"
    return {"group": group, "omit": list((gcfg.get("library") or {}).get("omit", [])) + list(mask_extra)
            if none else list(mask_extra), "mask": none, "needles": secrets.needles(),
            "known": set(secrets.values)}


# @beacon[
#   id=backup@collect_library_secrets,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The live credential check's first half: gathers every known secret value into memory only (never a receipt, the journal or a file): every secret-named field of A's credential files and of every small JSON file in A (OpenCode's own config carries a bearer header), H's broker_token, I's tunnel credential, every live run folder's mcp.json Authorization header, and OpenCode's credential and account tables from the staged copy of B; values of 16 characters or more.,
# ]
def collect_library_secrets(cfg, sources, zl):
    """(SecretSet, staged copy of B for its own item or None, problems) from the newest local snapshots."""
    secrets, problems, staged = SecretSet(), [], None
    for group in ("A", "H", "I"):
        if group not in sources:
            continue
        snap, result = sources[group]
        lib = (cfg["groups"].get(group, {}).get("library") or {})
        omit, raw = lib.get("omit", []), lib.get("raw", [])
        for item in result.get("packed") or []:
            try:
                with tarfile.open(snap["path"] / item["file"], "r:gz") as tar:
                    for member in tar:
                        if not member.isfile():
                            continue
                        secret_file = _omitted(member.name, omit)
                        if not secret_file and not (member.name.endswith(".json") and member.size <= MINE_JSON_MAX):
                            continue
                        data = tar.extractfile(member).read()
                        secrets.mine(data, f"{group}:{member.name}", raw=_omitted(member.name, raw))
            except (OSError, tarfile.TarError, EOFError) as error:
                problems.append(f"{group}: {snap['name']}/{item['file']} could not be read for its secrets: {error}")
    runs = Path(cfg["home"]) / ".local/state/opencode-companion/claude-headless"
    for path in sorted(glob.glob(str(runs / "*" / "g*" / "mcp.json"))):
        try:
            secrets.mine(Path(path).read_bytes(), f"C:{os.path.relpath(path, cfg['home'])}")
        except OSError as error:
            problems.append(f"C: {path}: {error}")
    if "B" in sources:
        snap, result = sources["B"]
        try:  # best effort: without a staged B its values go unsearched (noted) and B is carried as it is
            staged = _stage_packed_db(cfg, snap, "B", zl["stage"])
        except (OSError, SnapshotError) as error:
            problems.append(f"B: could not be staged to read its credential tables: {error}"[:300])
            return secrets, None, problems
        con = sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)
        try:
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "credential" in names:
                for cid, value in con.execute("SELECT id, value FROM credential"):
                    if isinstance(value, str):
                        before = len(secrets.values)
                        secrets.mine(value.encode(), f"B:credential:{cid}")
                        if len(secrets.values) == before:  # not JSON with named keys: the value itself
                            secrets.add(value, f"B:credential:{cid}")
            for table in ("account", "control_account"):
                if table in names:
                    for row in con.execute(f'SELECT access_token, refresh_token FROM "{table}"'):
                        for value in row:
                            secrets.add(value, f"B:{table}")
        finally:
            con.close()
    return secrets, staged, problems


def _stage_packed_db(cfg, snap, group, stage_zone, entry=None):
    """Unpack a packed database (a local snapshot's, or with entry a Library set's item) into the Linux staging
    folder (never a WAL database on /mnt), checksum first and the room checked: its path. A failed unpack leaves
    nothing behind."""
    entry = entry if entry is not None else ((snap["receipt"].get("groups") or {}).get(group) or {})
    packed = entry.get("packed") or []
    source = snap["path"] / f"{group}.sqlite3.gz"
    if packed:
        _verify_packed(snap["path"], packed)
    need = int(entry.get("bytes") or 0) + int(cfg.get("stage_reserve_bytes", 8 << 30))
    usage = os.statvfs(stage_zone.container)
    if usage.f_bavail * usage.f_frsize < need:
        raise NoRoomError(f"unpacking {group} needs {need / 1e9:.1f} GB free in {stage_zone.container}")
    target = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    try:
        with gzip.open(source, "rb") as src, open(target, "xb") as dst:
            for block in iter(lambda: src.read(16 << 20), b""):
                dst.write(block)
    except BaseException:
        _drop_staged([target], cfg, stage_zone)
        raise
    return target


def _drop_staged(paths, cfg, zone):
    for path in paths:
        if path:
            for leftover in (Path(path), *(Path(f"{path}{s}") for s in SQLITE_SIDECARS)):
                with contextlib.suppress(FileNotFoundError):
                    guarded_delete(leftover, zone, cfg)


# @beacon[
#   id=backup@library_scrub_sqlite,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=B (and F or M when its check finds a value) for the Library: on the staged copy (Linux disk), PRAGMA secure_delete=ON, configured credential tables emptied (schema kept), known values masked in their rows, then VACUUM INTO a fresh file, quick_check and both SQLite and raw-byte checks. Best effort: a remaining value or a scrub that cannot run never blocks the copy; library_credentials clear carries it unchanged.,
# ]
def library_scrub_sqlite(cfg, group, staged, secrets, out_dir, zl, workers):
    """Scrub the staged copy of a database into out_dir/GROUP.sqlite3.gz; return the item record."""
    lib = cfg["groups"][group].get("library") or {}
    item = {"status": "ok", "emptied": {}, "masked": {}}
    vacuumed = zl["stage"].container / f"{group}-{os.getpid()}-{secrets_token()}.sqlite3"
    needles = secrets.needles()
    started = time.monotonic()
    try:
        con = sqlite3.connect(staged)
        try:
            con.execute("PRAGMA secure_delete=ON")
            names = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in lib.get("empty_tables", []):
                if table in names:
                    item["emptied"][table] = con.execute(f'DELETE FROM "{table}"').rowcount
            con.commit()
            _, where = sqlite_secret_counts(staged, needles, workers, rows=True)
            for table, places in where.items():
                for key, rowids in places.items():
                    column, index = key.split("\0")
                    needle, label = needles[int(index)]
                    if None in rowids:  # best effort: a table without rowid keeps its value, noted
                        item.setdefault("unmasked", []).append(f"{table}.{column}:{label}")
                        continue
                    mask = (REDACTED + b"#" * len(needle))[:len(needle)].decode()
                    con.executemany(f'UPDATE "{table}" SET "{column}" = replace("{column}", ?, ?) WHERE rowid = ?',
                                    [(needle.decode("utf-8"), mask, r) for r in sorted(set(rowids))])
                    item["masked"][f"{table}.{column}:{label}"] = len(set(rowids))
            con.commit()
            item["scrub_seconds"] = round(time.monotonic() - started, 1)
            usage = os.statvfs(zl["stage"].container)
            need = os.path.getsize(staged) + int(cfg.get("stage_reserve_bytes", 8 << 30))
            if usage.f_bavail * usage.f_frsize < need:
                raise NoRoomError(f"{group}: VACUUM INTO needs {need / 1e9:.1f} GB free in {zl['stage'].container}")
            con.execute("VACUUM INTO ?", (str(vacuumed),))
            item["vacuum_seconds"] = round(time.monotonic() - started - item["scrub_seconds"], 1)
        finally:
            con.close()
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(vacuumed))}?mode=ro", uri=True)) as db:
            item["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        if item["quick_check"] != "ok":
            raise SnapshotError(f"{group}: quick_check on the scrubbed copy says {item['quick_check']!r}")
        item["check_sql"] = sqlite_secret_counts(vacuumed, needles, workers)
        item["check_raw"] = scan_files([vacuumed], needles, workers, gz=False)[vacuumed.name]
        # Best effort (Dan, decision 3): a value still found is noted, never a failure; every byte was just searched.
        found = sum(sum(c.values()) for c in item["check_sql"].values()) + sum(item["check_raw"].values())
        item.update(clean=not found, found=found, checked=True)
        item["bytes"] = os.path.getsize(vacuumed)
        item["packed"] = [gzip_file(vacuumed, out_dir / f"{group}.sqlite3.gz", cfg["groups"][group].get("level", 6), cfg)]
        item["seconds_to_pack"] = round(time.monotonic() - started, 1)
    finally:
        _drop_staged([vacuumed], cfg, zl["stage"])
    return item


def secrets_token():
    return secrets.token_hex(4)


def _check_item(item, out_dir, needles, workers):
    """The live credential check's second half: every byte of the item's files, decompressed, searched."""
    found = scan_files([out_dir / p["file"] for p in item.get("packed") or []], needles, workers)
    item["check"] = {name: counts for name, counts in found.items() if counts}
    item["found"] = sum(sum(c.values()) for c in found.values())
    return item


# @beacon[
#   id=backup@library_build_set,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Builds a daily Library set, separate memory index or live nexus-data Git recovery item, new exports, or weekly transcripts and host. Memory and repository items have independent three-copy retention. Git bytes are preserved intact; other credential scrubs remain best effort.,
# ]
def library_build_set(cfg, kind, tmpdir, sources, secrets, zl, ctx):
    """Fill tmpdir for one Library folder; returns its items and failures (each item records what it carries)."""
    none = cfg.get("library_credentials", "none") == "none"
    workers = int(cfg.get("scan_workers", 16))
    items, failures = {}, []
    needles = secrets.needles()

    def run_item(group, build):
        started = time.monotonic()
        try:
            item = build()
            if none and item.get("packed") and not item.get("clean") and not item.get("checked"):
                _check_item(item, tmpdir, needles, workers)
            if item.get("found"):  # the scrub is best effort: noted, never a failure, and the item still goes in
                item["note"] = f"{item['found']} known value(s) still found after the best-effort scrub: moved in"
            if item.get("status") == "ok" and not none:
                item["credentials"] = "clear: carried as they are"
        except (OSError, SnapshotError, sqlite3.Error, tarfile.TarError, GuardError, EOFError) as error:
            item = {"status": "failed", "error": f"{type(error).__name__}: {error}"[:400]}
        item["seconds"] = round(time.monotonic() - started, 2)
        items[group] = item
        if item["status"] != "ok":
            failures.append(f"{group}: {item.get('error')}")

    def tree_item(group, extra_omit=(), from_group=None):
        snap, result = sources[from_group or group]
        rules = _rules(cfg, group, secrets, extra_omit)
        if not rules["omit"] and not rules["mask"] and len(result["packed"]) == 1 and not extra_omit:
            packed = result["packed"][0]
            return {"status": "ok", "from": snap["name"], "files": result.get("files"),
                    "packed": [_copy_file(snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])]}
        _verify_packed(snap["path"], result["packed"])
        stats = _library_tar_job((str(snap["path"] / result["packed"][0]["file"]), str(tmpdir / f"{group}.tar.gz"),
                                  None, rules, cfg["groups"][group].get("level", 6)))
        return {"status": "ok", "from": snap["name"], "files": stats["files"], "raw_bytes": stats["raw_bytes"],
                "omitted": len(stats["omitted"]), "omitted_names": stats["omitted"][:60], "masked": stats["masked"],
                "packed": [{k: stats[k] for k in ("file", "bytes", "sha256")}]}

    if kind == "daily":
        for group in ("A", "B", "C", "G", "H", "I"):
            if group not in sources:
                items[group] = {"status": "failed", "error": "no good local copy to build from"}
                failures.append(f"{group}: no good local copy to build from")
                continue
            if group == "A":
                run_item("A", lambda: tree_item("A"))
            elif group == "B":
                def build_b():
                    snap, result = sources["B"]
                    packed = result["packed"][0]
                    as_is = lambda why=None: dict({"status": "ok", "from": snap["name"], "packed": [_copy_file(
                        snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])]},
                        **({"note": why, "checked": True} if why else {}))
                    if not none:
                        return as_is()
                    try:  # best effort: a scrub that cannot run never stops the copy, which goes in as it is
                        if ctx["b_staged"] is None:
                            raise SnapshotError("no staged copy of B to scrub")
                        item = library_scrub_sqlite(cfg, "B", ctx["b_staged"], secrets, tmpdir, zl, workers)
                    except (OSError, SnapshotError, sqlite3.Error) as error:
                        return as_is(f"the scrub could not run ({type(error).__name__}: {error})"[:300] +
                                     ": carried as it is")
                    item["from"] = snap["name"]
                    return item
                run_item("B", build_b)
            elif group == "C":
                run_item("C", lambda: _library_c_changed(cfg, sources["C"], tmpdir, secrets, ctx, workers))
            elif group == "G":
                run_item("G", lambda: _library_nodes(cfg, sources["G"], tmpdir, secrets, workers))
            elif group == "H":  # the settings only: each pre-delete export goes once, into exports/
                exports = (cfg["groups"]["H"].get("library") or {}).get("exports", "nexus_backups")
                run_item("H", lambda: tree_item("H", extra_omit=[exports, exports + "/*"]))
            elif group == "I":
                run_item("I", lambda: tree_item("I"))
    elif kind == "exports":
        run_item("H", lambda: _library_exports(cfg, sources["H"], tmpdir, secrets, ctx))
    elif kind == "transcripts":
        run_item("C", lambda: _library_c_full(cfg, sources["C"], tmpdir, secrets, ctx, workers))
    elif kind == "host":
        run_item("F", lambda: _library_sqlite(cfg, "F", sources["F"], tmpdir, secrets, zl, workers))
    elif kind == "memory":
        run_item("M", lambda: _library_sqlite(cfg, "M", sources["M"], tmpdir, secrets, zl, workers))
    elif kind == "repository":
        run_item("K", lambda: _library_repository(cfg, tmpdir, zl))
    return items, failures


# @beacon[
#   id=backup@library_repository,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The daily Library copy of the whole nexus-data repository: reuses the Git capture/retries and verifier, includes ignored working files, compacts only the staged store, preserves Git bytes and records concurrent source changes. No ordinary K repository is added to the Library.,
# ]
def _library_repository(cfg, tmpdir, zl):
    """Build and verify one byte-preserving Git recovery capsule for the configured Library repository."""
    settings = cfg["library_repository"]
    source = _git_path(cfg, settings["source"])
    gcfg = {"title": "nexus-data repository", "repositories": [str(source)], "level": settings.get("level", 6),
            "include_ignored": True, "capture_witness": True, "compact": True}
    item = pack_git_group(cfg, "K", gcfg, tmpdir, zl, {})
    if item.get("missing_required") or item.get("missed_repositories") or str(source) not in item["repositories"]:
        raise SnapshotError(f"the Library repository could not be captured: "
                            f"{item.get('missed_repositories') or item.get('missing_required')}")
    checked = _verify_git_group(cfg, gcfg, tmpdir, item, zl["git-check"])
    item.update(fsck=checked["fsck"], credentials="Git recovery bytes preserved intact", checked=True)
    capture = item["repositories"][str(source)]["capture"]
    if capture["source_changed"]:
        item["note"] = ("The source changed during capture. This copy preserves the captured refs and indexes "
                        "with working bytes read during the recorded window; later edits need the next copy.")
    return item


def _library_c_state(lib, ctx):
    """The files the Library's newest C copy holds ({rel: [size, mtime_ns]}), from this run or the Library."""
    if ctx.get("c_state") is not None:
        return ctx["c_state"]
    sets = _library_sets(lib / "daily", LIBRARY_DAILY_RE) + _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE)
    for snap in sorted(sets, key=lambda s: (s["at"], s["name"]), reverse=True):
        manifest = _load_manifest(snap["path"], "C")
        if manifest and isinstance(manifest.get("files"), dict):
            return manifest["files"]
    return None


def _write_c_manifest(tmpdir, state, base, changed):
    with open(tmpdir / "C-manifest.json.gz", "xb") as raw, \
            gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6, mtime=0) as packed:
        packed.write(json.dumps({"group": "C", "base": base, "changed": changed, "files": state},
                                separators=(",", ":")).encode("utf-8"))
    return {"file": "C-manifest.json.gz", "bytes": os.path.getsize(tmpdir / "C-manifest.json.gz"),
            "sha256": sha256_file(tmpdir / "C-manifest.json.gz")}


def _library_c_changed(cfg, source, tmpdir, secrets, ctx, workers):
    """C in the daily set: the files whose size or mtime differ from the Library's newest C copy, taken from the
    newest local daily base's shards (in parallel), masked, in one C.tar.gz, with the whole state beside it."""
    snap, result = source
    base_files = (_load_manifest(snap["path"], "C") or {}).get("files") or {}
    if not base_files:
        raise SnapshotError(f"{snap['name']} has no readable C manifest")
    state = _library_c_state(ctx["lib"], ctx)
    if state is None:
        raise SnapshotError("the Library holds no C copy yet: the weekly transcripts set comes first")
    rules = _rules(cfg, "C", secrets)
    wanted = {rel for rel, v in base_files.items() if state.get(rel) != [v[0], v[1]] and not _omitted(rel, rules["omit"])}
    _verify_packed(snap["path"], result["packed"])
    members = []
    stats_all = {"omitted": [], "masked": {}}
    if wanted:
        jobs = [(str(snap["path"] / p["file"]), None, wanted, rules, 6) for p in result["packed"]]
        with _pool(min(workers, len(jobs))) as pool:
            for stats in pool.map(_library_tar_job, jobs):
                members += stats["collected"]
                stats_all["omitted"] += stats["omitted"]
                _add_counts(stats_all["masked"], stats["masked"])
    members.sort(key=lambda m: m[0]["name"])
    packed = [_write_tar(tmpdir / "C.tar.gz", members, cfg["groups"]["C"].get("library_level", 6))]
    new_state = {rel: [v[0], v[1]] for rel, v in base_files.items() if not _omitted(rel, rules["omit"])}
    packed.append(_write_c_manifest(tmpdir, new_state, snap["name"], len(members)))
    ctx["c_state"] = new_state
    return {"status": "ok", "from": snap["name"], "changed": len(members), "tree_files": len(new_state),
            "raw_bytes": sum(len(d) for _, d in members), "masked": stats_all["masked"],
            "omitted": len(stats_all["omitted"]), "packed": packed}


def _library_c_full(cfg, source, tmpdir, secrets, ctx, workers):
    """The weekly transcripts set: every shard of the newest local daily base re-packed in parallel, masked."""
    snap, result = source
    base_files = (_load_manifest(snap["path"], "C") or {}).get("files") or {}
    rules = _rules(cfg, "C", secrets)
    _verify_packed(snap["path"], result["packed"])
    if not rules["mask"] and not rules["omit"]:
        packed = [_copy_file(snap["path"] / p["file"], tmpdir / p["file"], p["sha256"]) for p in result["packed"]]
        stats_list = []
    else:
        jobs = [(str(snap["path"] / p["file"]), str(tmpdir / p["file"]), None, rules,
                 cfg["groups"]["C"].get("level", 1)) for p in result["packed"]]
        with _pool(min(workers, len(jobs))) as pool:
            stats_list = list(pool.map(_library_tar_job, jobs))
        packed = [{k: s[k] for k in ("file", "bytes", "sha256")} for s in stats_list]
    state = {rel: [v[0], v[1]] for rel, v in base_files.items() if not _omitted(rel, rules["omit"])}
    packed.append(_write_c_manifest(tmpdir, state, snap["name"], len(state)))
    ctx["c_state"] = state
    masked = {}
    for stats in stats_list:
        _add_counts(masked, stats["masked"])
    return {"status": "ok", "from": snap["name"], "files": sum(s["files"] for s in stats_list) or len(state),
            "raw_bytes": sum(s["raw_bytes"] for s in stats_list), "masked": masked,
            "omitted": sum(len(s["omitted"]) for s in stats_list), "packed": packed}


def _library_nodes(cfg, source, tmpdir, secrets, workers):
    """G: the newest hourly nodes-cache copy, copied as it is when no known value is in it, else masked."""
    snap, result = source
    packed = result["packed"][0]
    src = snap["path"] / packed["file"]
    _verify_packed(snap["path"], result["packed"])
    none = cfg.get("library_credentials", "none") == "none"
    found = scan_files([src], secrets.needles(), workers)[src.name] if none else {}
    if not found:  # every byte was just searched; the copy is checked identical by its checksum
        return {"status": "ok", "from": snap["name"], "source_name": result.get("source_name"),
                "clean": none, "found": 0, "packed": [_copy_file(src, tmpdir / packed["file"], packed["sha256"])]}
    with gzip.open(src, "rb") as handle:
        data, masked = _scrub(handle.read(), secrets.needles())
    return {"status": "ok", "from": snap["name"], "source_name": result.get("source_name"), "masked": masked,
            "packed": [_gzip_bytes(data, tmpdir / packed["file"], cfg["groups"]["G"].get("level", 6))]}


def _library_exports(cfg, source, tmpdir, secrets, ctx):
    """H's pre-delete exports: each one the Library does not hold yet (by name and checksum), masked, gzipped
    under its own name; the exports folders are never rotated."""
    snap, result = source
    prefix = (cfg["groups"]["H"].get("library") or {}).get("exports", "nexus_backups") + "/"
    held = set()
    for folder in _library_sets(ctx["lib"] / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports")):
        for name, entry in (((folder["receipt"] or {}).get("items") or {}).get("H", {}).get("exports") or {}).items():
            held.add((name, entry.get("raw_sha256")))
    held |= ctx.get("exports_held", set())
    _verify_packed(snap["path"], result["packed"])
    rules = _rules(cfg, "H", secrets)
    exports, packed, masked = {}, [], {}
    with tarfile.open(snap["path"] / result["packed"][0]["file"], "r:gz") as tar:
        for member in tar:
            if not (member.isfile() and member.name.startswith(prefix)):
                continue
            name = member.name[len(prefix):]
            data = tar.extractfile(member).read()
            raw_sha = hashlib.sha256(data).hexdigest()
            if "/" in name or (name, raw_sha) in held or not EXPORT_FILE_RE.fullmatch(name + ".gz"):
                continue
            data, counts = _scrub(data, rules["needles"], rules["mask"])
            _add_counts(masked, counts)
            out = _gzip_bytes(data, tmpdir / f"{name}.gz", 6)
            packed.append(out)
            exports[name] = {"raw_sha256": raw_sha, "bytes": len(data), "file": out["file"], "masked": counts}
    ctx["exports_held"] = held | {(n, e["raw_sha256"]) for n, e in exports.items()}
    return {"status": "ok", "from": snap["name"], "new": len(exports), "exports": exports, "masked": masked,
            "packed": packed}


# @beacon[
#   id=backup@library_sqlite,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=F weekly and M daily: searches a staged database through SQLite and as raw bytes; a clean packed copy is carried unchanged, otherwise scrubbed and checked by the existing SQLite scrubber. A scrub failure is noted and the copy still goes in.,
# ]
def _library_sqlite(cfg, group, source, tmpdir, secrets, zl, workers):
    """Carry a checked database into its own Library set, using the shared best-effort credential scrub."""
    snap, result = source
    packed = result["packed"][0]
    none = cfg.get("library_credentials", "none") == "none"
    item = {"status": "ok", "from": snap["name"]}
    if none:
        try:  # best effort: a check or scrub that cannot run never stops the copy, which goes in as it is
            staged = _stage_packed_db(cfg, snap, group, zl["stage"])
            try:
                started = time.monotonic()
                found_raw = scan_files([staged], secrets.needles(), workers, gz=False)[staged.name]
                found_sql = sqlite_secret_counts(staged, secrets.needles(), workers)
                item["check_seconds"] = round(time.monotonic() - started, 1)
                dirty = sum(found_raw.values()) + sum(sum(c.values()) for c in found_sql.values())
                if dirty:
                    item.update(found_before_scrub={"raw": found_raw, "sql": found_sql}, scrubbed=True)
                    item.update(library_scrub_sqlite(cfg, group, staged, secrets, tmpdir, zl, workers))
                    return item
            finally:
                _drop_staged([staged], cfg, zl["stage"])
            item.update(clean=True, found=0, check_raw=found_raw, check_sql=found_sql)  # the copy below is identical
        except (OSError, SnapshotError, sqlite3.Error) as error:
            item.update(note=f"the scrub could not run ({type(error).__name__}: {error})"[:300] + ": carried as it is",
                        checked=True, scrubbed=False)
    item["packed"] = [_copy_file(snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])]
    item["bytes"] = result.get("bytes")
    return item


def _move_in(tmpdir, final):
    """One staged Library folder into the Library: never inside SyncBack's window (checked here, before this
    move), never onto an existing name (on Linux a rename would replace it), one same-volume rename."""
    refuse_in_syncback_window(_local_now())
    if os.path.lexists(final):
        raise GuardError(f"{final} already exists: the Library never overwrites")
    final.parent.mkdir(exist_ok=True)
    for attempt in range(6):
        try:
            os.rename(tmpdir, final)
            return
        except OSError:
            if attempt == 5:
                raise
            time.sleep(0.5 * 2 ** attempt)


# @beacon[
#   id=backup@plan_library_thinning,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The Library's rotation: daily sets keep 14 days and monthly firsts, weekly items keep 4, and the separate memory and nexus-data items each keep their newest 3 good copies. Unreadable receipts stay, exports never rotate, and the shared removal cap still applies.,
# ]
def plan_library_thinning(daily, weekly, cfg, tz=None, memory=None, repository=None):
    """Keep the shared daily/weekly rotation and independent memory/repository newest-copy retention."""
    memory = memory or []
    repository = repository or []
    tz = tz or datetime.now().astimezone().tzinfo
    rules = cfg.get("library_retention", {})
    keep_days, keep_weeks = int(rules.get("daily", 14)), int(rules.get("weekly", 4))
    keep = {}

    def mark(snap, why):
        keep.setdefault(snap["name"], []).append(why)

    local = lambda s: s["at"].astimezone(tz)
    good = [s for s in daily if s["receipt"]]
    for snap in daily + weekly + memory + repository:
        if not snap["receipt"]:
            mark(snap, "its receipt is unreadable: kept")
    for snap in _bucket_firsts(good, lambda s: local(s).date())[-keep_days:]:
        mark(snap, f"daily: first of {local(snap):%a %d %b}")
    for snap in _bucket_firsts(good, lambda s: local(s).strftime("%Y%m")):
        mark(snap, f"monthly: first of {local(snap):%b %Y}")
    if good:
        mark(good[-1], "the newest set")
    if len(good) <= keep_days:
        for snap in good:
            mark(snap, f"floor: only {len(good)} daily sets, none is removed")
    for label in ("host", "transcripts"):
        own = [s for s in weekly if s["label"] == label and s["receipt"]]
        for snap in own[-keep_weeks:]:
            mark(snap, f"weekly {label}: among the newest {keep_weeks}")
    newest = int(((cfg.get("groups") or {}).get("M", {}).get("library") or {}).get("newest", 3))
    good_memory = [s for s in memory if ((s["receipt"] or {}).get("items") or {}).get("M", {}).get("status") == "ok"]
    for snap in good_memory[-newest:]:
        mark(snap, f"daily memory: among the newest {newest} good copies")
    newest = int((cfg.get("library_repository") or {}).get("newest", 3))
    good_repository = [s for s in repository
                       if ((s["receipt"] or {}).get("items") or {}).get("K", {}).get("status") == "ok"]
    for snap in good_repository[-newest:]:
        mark(snap, f"daily repository: among the newest {newest} good copies")
    candidates = sorted((s for s in daily + weekly + memory + repository if s["name"] not in keep),
                        key=lambda s: (s["at"], s["name"]))
    cap = int(cfg.get("max_removals_per_run", 4))
    return {"keep": keep, "remove": [{"name": s["name"], "zone": "library-repository" if s in repository else
                                     "library-memory" if s in memory else
                                     "library-daily" if s in daily else "library-weekly"}
                                     for s in candidates[:cap]], "deferred": [s["name"] for s in candidates[cap:]]}


def apply_library_thinning(cfg, plan, zl):
    """Rotation through guarded_delete only; a delete refused (SyncBack holding a file open) is a problem retried
    at the next run, never a failed run."""
    removed, problems = [], []
    for item in plan["remove"]:
        zone = zl[item["zone"]]
        try:
            if guarded_delete(zone.container / item["name"], zone, cfg):
                removed.append(item["name"])
        except (GuardError, OSError) as error:
            problems.append(f"{item['name']}: {error} (retried at the next run)")
    return removed, problems


def library_due(cfg, now=None):
    """Catch up a missing daily, memory or repository copy after 05:15, unless a Library run failed today."""
    local = (now or _local_now()).astimezone()
    if (local.hour, local.minute) < (5, 15):
        return False
    with contextlib.suppress(GuardError):
        refuse_in_syncback_window(local)
        try:
            lib = check_root(cfg.get("library_root"), LIBRARY_ID, cfg)
        except GuardError:
            return False
        sets = [s for s in _library_sets(lib / "daily", LIBRARY_DAILY_RE) if s["receipt"]]
        if sets and sets[-1]["at"].astimezone(local.tzinfo).date() == local.date():
            extras = []
            if "M" in cfg["groups"]:
                extras.append(("memory", LIBRARY_MEMORY_RE, "M"))
            if cfg.get("library_repository"):
                extras.append(("nexus-data", LIBRARY_REPOSITORY_RE, "K"))
            def present(folder, pattern, group):
                good = [s for s in _library_sets(lib / folder, pattern)
                        if ((s["receipt"] or {}).get("items") or {}).get(group, {}).get("status") == "ok"]
                return good and good[-1]["at"].astimezone(local.tzinfo).date() == local.date()
            if all(present(*extra) for extra in extras):
                return False
        last = read_json(Path(cfg["local_root"]) / "receipts" / "library-last-run.json") or {}
        when = _age_minutes(last.get("started_at"), local.astimezone(timezone.utc))
        if last.get("outcome") == "failed" and when is not None and when < (local.hour * 60 + local.minute):
            return False
        return True
    return False


def _library_guarded(cfg, root, now=None, weekly=None, dry_run=False, catch_up=False):
    """The Library job under a lock its caller holds: (exit code, run record or None when the catch-up had
    nothing to do). A crash is a recorded failure."""
    if catch_up and not library_due(cfg, now):
        return 0, None
    started = now or utc_now()
    entry = {"job": "library", "set": f"{started.strftime(STAMP)}-library", "started_at": iso(started),
             "credentials": cfg.get("library_credentials", "none"), "dry_run": dry_run, "catch_up": catch_up}
    try:
        return _library_locked(cfg, root, started, entry, weekly, dry_run)
    except Exception as error:  # noqa: BLE001 - a crashed Library run still leaves its receipt and a journal line
        entry.update(outcome="failed", error=f"{type(error).__name__}: {error}"[:400], finished_at=iso(utc_now()))
        with contextlib.suppress(OSError):
            if not dry_run:
                record_run(root, entry, "library-")
        print(f"wsl-backup library {entry['set']} FAILED: {entry['error']}")
        return EXIT_FAILED, entry


# @beacon[
#   id=backup@run_library,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The standalone Library job (oc.sh backup library, run by wsl-backup-library.service) under the existing run lock: builds the daily set, separate memory and nexus-data recovery items, exports and due weekly items in staging, verifies them and publishes new dated folders outside SyncBack's window. Independent retention runs only after a clean job with no alarm; a dry run moves nothing.,
# ]
def run_library(cfg, now=None, weekly=None, dry_run=False):
    """Build the daily Library items and due weekly copies under the existing run lock."""
    try:
        zones_ = zones(cfg)
    except GuardError as error:
        print(f"wsl-backup library FAILED: {error}")
        return EXIT_FAILED, {"outcome": "failed", "error": str(error)}
    root = zones_["snapshots"].root
    started = now or utc_now()
    with run_lock(cfg, cfg.get("daily_lock_wait_seconds", 900), "library") as lock:
        if lock["busy"]:
            entry = {"job": "library", "set": f"{started.strftime(STAMP)}-library", "started_at": iso(started)}
            return _busy_skip(cfg, lock, entry, root, f"wsl-backup library {entry['set']}", "library-")
        write_json_atomic(root / "receipts" / "current-run.json",
                          {"state": "running", "tier": "library", "started_at": iso(started), "pid": os.getpid()})
        try:
            return _library_guarded(cfg, root, now, weekly, dry_run)
        finally:
            with contextlib.suppress(OSError):
                write_json_atomic(root / "receipts" / "current-run.json",
                                  {"state": "finished", "tier": "library", "started_at": iso(started),
                                   "finished_at": iso(utc_now()), "pid": os.getpid()})


def _library_locked(cfg, root, started, entry, weekly, dry_run):
    clock = time.monotonic()
    title = f"wsl-backup library {entry['set']}"
    try:
        zl = zones(cfg, library=True)
    except GuardError as error:
        entry.update(outcome="failed", error=f"{error} (oc.sh backup init creates the Library root)",
                     finished_at=iso(utc_now()))
        if not dry_run:
            record_run(root, entry, "library-")
        print(f"{title} FAILED: {entry['error']}")
        return EXIT_FAILED, entry
    if not dry_run:
        try:
            refuse_in_syncback_window(started)
        except GuardError as error:
            entry.update(outcome="refused", expected=True, reason=str(error), finished_at=iso(utc_now()))
            record_run(root, entry, "library-")
            print(f"{title} refused (expected): {error}")
            return 0, entry
    lib = zl["library-daily"].root
    stage = zl["library-stage"].container
    stage.mkdir(exist_ok=True)
    for sub in LIBRARY_FOLDERS:
        (lib / sub).mkdir(exist_ok=True)
    tz = started.astimezone().tzinfo
    snaps = list_snapshots(root)
    sources = _library_sources(snaps)
    stamp = started.strftime(STAMP)
    plan = []
    if weekly is not False:
        for label, group in (("transcripts", "C"), ("host", "F")):
            due = weekly is True or not [s for s in _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE)
                                         if s["label"] == label and s["receipt"] and
                                         _week_start(s["at"].astimezone(tz).date()) ==
                                         _week_start(started.astimezone(tz).date())]
            if due:
                plan.append((label, f"{stamp}-weekly-{label}", "library-weekly", group))
    plan = [p for p in plan if p[0] == "transcripts"] + [("daily", f"{stamp}-library", "library-daily", None),
                                                         ("exports", f"{stamp}-exports", None, "H")] + \
        [p for p in plan if p[0] == "host"]
    if "M" in cfg["groups"]:
        plan.append(("memory", f"{stamp}-daily-memory", "library-memory", "M"))
    if cfg.get("library_repository"):
        plan.append(("repository", f"{stamp}-daily-nexus", "library-repository", None))
    ctx = {"lib": lib, "b_staged": None}
    entry.update(sets={}, items={}, failures=[], problems=[], moved=[], notes=[])
    refused = None
    try:
        secrets_, ctx["b_staged"], secret_problems = collect_library_secrets(cfg, sources, zl)
        entry["secrets"] = {"known": len(secrets_.values), "by_source": secrets_.by_source()}
        entry["notes"] = list(secret_problems)  # best effort: a source not read for its values is noted, never a failure
        for kind, name, zone_key, needs in plan:
            if needs and needs not in sources:
                entry["failures"].append(f"{kind}: no good local copy of {needs} to build from")
                continue
            tmpdir = stage / f".tmp-{name}-{os.getpid()}"
            tmpdir.mkdir()
            items, failures = library_build_set(cfg, kind, tmpdir, sources, secrets_, zl, ctx)
            entry["failures"] += failures
            if kind == "exports" and not (items.get("H") or {}).get("new"):
                guarded_delete(tmpdir, zl["library-stage"], cfg)  # no new export today: no folder
                entry["sets"][name] = {"new": 0}
                continue
            receipt = {"tool": "oc-backup", "version": 1, "set": name, "kind": kind, "started_at": iso(started),
                       "finished_at": iso(utc_now()), "credentials": entry["credentials"], "commit": _tool_commit(),
                       "host": socket.gethostname(), "secrets_known": len(secrets_.values), "items": items}
            write_json_new(tmpdir / "receipt.json", receipt)
            entry["sets"][name] = {g: _library_line(i) for g, i in items.items()}
            entry["items"][name] = items  # counts and names only; printed with --json, kept in the set's receipt
            final = (zl[zone_key].container if zone_key else
                     lib / "exports" if kind == "exports" else lib / "weekly") / name
            entry["notes"] += [f"{name} {g}: {i['note']}" for g, i in items.items() if i.get("note")]
            if dry_run or not any(i.get("status") == "ok" for i in items.values()):
                guarded_delete(tmpdir, zl["library-stage"], cfg)
                continue
            try:
                _move_in(tmpdir, final)
                entry["moved"].append(name)
            except SyncBackWindowError as error:
                refused = str(error)  # kept in staging; the next run builds afresh
                break
    finally:
        _drop_staged([ctx.get("b_staged")], cfg, zl["stage"])
    entry["thinning"] = {"removed": [], "skipped": None}
    latched = read_json(root / "receipts" / "ALARM.json")
    if dry_run:
        entry["thinning"]["skipped"] = "a dry run"
    elif latched:
        entry["thinning"]["skipped"] = "an alarm is latched"
    elif entry["failures"] or refused:
        entry["thinning"]["skipped"] = "this run was not clean"
    else:
        tplan = plan_library_thinning(_library_sets(lib / "daily", LIBRARY_DAILY_RE),
                                      _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE), cfg, tz,
                                      memory=_library_sets(lib / "memory", LIBRARY_MEMORY_RE),
                                      repository=_library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE))
        entry["thinning"]["removed"], problems = apply_library_thinning(cfg, tplan, zl)
        entry["problems"] += problems
    outcome = "failed" if entry["failures"] else "refused" if refused else "ok"
    entry.update(outcome=outcome, finished_at=iso(utc_now()), seconds=round(time.monotonic() - clock, 1),
                 reason=refused, expected=bool(refused and not entry["failures"]))
    if not dry_run:
        record_run(root, {k: v for k, v in entry.items() if k != "items"}, "library-")
    lines = [f"{n.rsplit('-', 1)[-1] if 'weekly' in n else n.split('-', 1)[1]}: " +
             " · ".join(f"{g} {line}" for g, line in s.items()) for n, s in entry["sets"].items()]
    print(f"{title} {outcome}{' (dry run)' if dry_run else ''} {entry['seconds']}s · secrets {len(secrets_.values) if 'secrets' in entry else '?'} "
          f"known · moved {len(entry['moved'])} · " + " | ".join(lines) +
          f" · rotated {len(entry['thinning']['removed'])}" +
          (f" · refused: {refused}" if refused else "") +
          (f" · FAILURES: {'; '.join(entry['failures'])}" if entry["failures"] else "") +
          (f" · problems: {'; '.join(entry['problems'])}" if entry["problems"] else "") +
          (f" · scrub notes {len(entry['notes'])}" if entry.get("notes") else ""))
    return (EXIT_FAILED if entry["failures"] else 0), entry


def _library_line(item):
    if item.get("status") != "ok":
        return f"FAILED ({(item.get('error') or '')[:100]})"
    size = _mb(sum(p["bytes"] for p in item.get("packed") or []))
    bits = [size]
    if "changed" in item:
        bits.insert(0, f"{item['changed']} changed")
    if "new" in item:
        bits.insert(0, f"{item['new']} new")
    if item.get("omitted"):
        bits.append(f"left out {item['omitted']}")
    if item.get("emptied"):
        bits.append(f"emptied {', '.join(item['emptied'])}")
    masked = sum((item.get("masked") or {}).values())
    if masked:
        bits.append(f"masked {masked}")
    if item.get("scrubbed"):
        bits.append(f"scrubbed {sum((item.get('masked') or {}).values())} row(s)")
    elif item.get("clean"):
        bits.append("clean")
    if "found" in item:
        bits.append(f"found {item['found']}")
    return " ".join(bits)


def library_status(cfg, now):
    """Report freshness and disk use for the Library's daily, memory, repository and weekly items."""
    out = {"root": cfg.get("library_root"), "credentials": cfg.get("library_credentials", "none"), "problems": []}
    stale = cfg.get("stale_minutes", {})
    try:
        lib = check_root(cfg.get("library_root"), LIBRARY_ID, cfg)
    except GuardError as error:
        out["problems"].append(f"Library: {error}")
        return out
    daily = [s for s in _library_sets(lib / "daily", LIBRARY_DAILY_RE) if s["receipt"]]
    weekly = [s for s in _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE) if s["receipt"]]
    exports = _library_sets(lib / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports"))
    memory = _library_sets(lib / "memory", LIBRARY_MEMORY_RE) if "M" in cfg["groups"] else []
    repository = _library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE) if cfg.get("library_repository") else []
    age = lambda s: _age_minutes(s["receipt"].get("finished_at"), now) if s.get("receipt") else None
    out["daily"] = {"count": len(daily), "newest": daily[-1]["name"] if daily else None,
                    "age_minutes": age(daily[-1]) if daily else None}
    limit = stale.get("library", 1560)
    newest_age = out["daily"]["age_minutes"]
    if not daily or (newest_age or 0) > limit:
        since = "ever" if not daily else f"{(newest_age or 0) / 60:.0f} h"
        out["problems"].append(f"Library: no daily set for {since} (limit {limit / 60:.0f} h)")
    if "M" in cfg["groups"]:
        good = [s for s in memory if ((s["receipt"] or {}).get("items") or {}).get("M", {}).get("status") == "ok"]
        out["memory"] = {"count": len(good), "newest": good[-1]["name"] if good else None,
                         "age_minutes": age(good[-1]) if good else None}
        if not good or out["memory"]["age_minutes"] is None or out["memory"]["age_minutes"] > limit:
            out["problems"].append(f"Library: no daily memory index within {limit / 60:.0f} h")
    if cfg.get("library_repository"):
        good = [s for s in repository if ((s["receipt"] or {}).get("items") or {}).get("K", {}).get("status") == "ok"]
        out["repository"] = {"count": len(good), "newest": good[-1]["name"] if good else None,
                             "age_minutes": age(good[-1]) if good else None,
                             "source": cfg["library_repository"]["source"]}
        if not good or out["repository"]["age_minutes"] is None or out["repository"]["age_minutes"] > limit:
            out["problems"].append(f"Library: no daily nexus-data repository within {limit / 60:.0f} h")
    out["weekly"] = {}
    for label in ("host", "transcripts"):
        own = [s for s in weekly if s["label"] == label]
        out["weekly"][label] = {"count": len(own), "newest": own[-1]["name"] if own else None,
                                "age_minutes": age(own[-1]) if own else None}
        wlimit = stale.get("library_weekly", 11520)
        if not own or (out["weekly"][label]["age_minutes"] or 0) > wlimit:
            out["problems"].append(f"Library: no weekly {label} set within {wlimit / 1440:.0f} days")
    out["exports"] = {"folders": len(exports), "files": sum(len(((e["receipt"] or {}).get("items") or {})
                                                                .get("H", {}).get("exports") or {}) for e in exports)}
    total = 0
    for snap in daily + weekly + exports + memory + repository:
        with contextlib.suppress(OSError):
            total += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
    out["bytes"] = total
    last = read_json(Path(cfg["local_root"]) / "receipts" / "library-last-run.json")
    out["last_run"] = {k: (last or {}).get(k) for k in ("set", "outcome", "started_at", "finished_at", "seconds",
                                                         "reason", "error", "failures", "moved", "secrets")} if last else None
    if last and last.get("outcome") == "failed":
        out["problems"].append(f"Library: the last run failed: {'; '.join(last.get('failures') or [last.get('error') or ''])}"[:400])
    return out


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
#   comment=oc.sh backup status reads receipts and each distinct backup service's (including wsl-backup-library.service) last result, start, duration and MemoryPeak. Failed units stay red until a newer good run of that tier (a Library receipt for wsl-backup-library.service); an earlier base completed before a unit failed does not clear it. Missing MemoryPeak is unknown. Existing stale-copy, Library, verification, Git-miss, alarm and disk readings remain; the App consumes this verdict and the Windows watchdog retains its independent receipt checks.,
# ]
def status_report(cfg, now=None):
    """Report receipt and unit health, clearing an old unit failure with a newer good tier run."""
    now = now or utc_now()
    out = {"state": "ok", "problems": [], "warnings": [], "root": cfg["local_root"], "checked_at": iso(now)}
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
    # A unit can time out after publishing an earlier base, without writing a failed run receipt.
    # Read the known services explicitly (systemctl globs see only loaded units), plus any
    # additional loaded backup service.
    services = [name for name in UNITS if name.endswith(".service")]
    properties = ("Id", "LoadState", "Result", "ActiveState", "ExecMainStartTimestamp", "ExecMainExitTimestamp",
                  "ExecMainStartTimestampMonotonic", "ExecMainExitTimestampMonotonic", "MemoryPeak")
    code, shown, error = _run_capture(
        ["systemctl", "show", *services, "wsl-backup-*.service", *[f"--property={p}" for p in properties]],
        dict(os.environ, LC_ALL="C", TZ="UTC"), HERE, 10)
    out["units"] = {}
    if code:
        out["warnings"].append("backup unit results could not be read: " + error.decode("utf-8", "replace").strip())

    def receipt_time(value):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
        except (AttributeError, TypeError, ValueError):
            return None

    def unit_time(value):
        try:
            # LC_ALL=C and TZ=UTC make systemctl's date independent of the caller's locale.
            return datetime.fromisoformat(" ".join(value.split()[1:3])).replace(tzinfo=timezone.utc)
        except (AttributeError, TypeError, ValueError):
            return None

    good_runs = [last_success or {}]
    for log in (receipts / "runs.jsonl.1", receipts / "runs.jsonl"):
        try:
            with log.open(encoding="utf-8") as stream:
                for line in stream:
                    with contextlib.suppress(ValueError):
                        row = json.loads(line)
                        if isinstance(row, dict) and row.get("outcome") == "ok":
                            good_runs.append(row)
        except OSError:
            pass
    for prefix, tier in (("verify-", "verify"), ("library-", "library")):
        row = read_json(receipts / f"{prefix}last-success.json") or {}
        if row:
            good_runs.append(dict(row, tier=tier))
    for block in shown.decode("utf-8", "replace").strip().split("\n\n"):
        values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        name = values.get("Id", "")
        if not name.startswith("wsl-backup-") or values.get("LoadState") != "loaded" or name in out["units"]:
            continue
        started = unit_time(values.get("ExecMainStartTimestamp"))
        ended = unit_time(values.get("ExecMainExitTimestamp"))
        start_tick = int(values.get("ExecMainStartTimestampMonotonic") or 0)
        end_tick = int(values.get("ExecMainExitTimestampMonotonic") or 0)
        duration = ((end_tick - start_tick) / 1_000_000 if start_tick and end_tick >= start_tick else
                    max(0, (now - started).total_seconds()) if started else None)
        peak = values.get("MemoryPeak", "")
        peak = int(peak) if peak.isdecimal() and int(peak) < 2**64 - 1 else None
        result = values.get("Result") or "unknown"
        tier = name.removeprefix("wsl-backup-").removesuffix(".service")
        tier = "verify" if tier == "weekly" else tier
        recovered = []
        if result not in ("success", "unknown") and started:
            for row in good_runs:
                begin, finish = receipt_time(row.get("started_at")), receipt_time(row.get("finished_at"))
                # The failed unit's own base is not a later good run: it finished
                # before the Library timeout. A manual success after that failure is.
                if (row.get("outcome") == "ok" and (row.get("tier") or row.get("job")) == tier and begin and finish
                        and begin > started and finish > (ended or started)):
                    recovered.append(finish)
        recovered_at = iso(max(recovered)) if recovered else None
        out["units"][name] = {"result": result, "started_at": iso(started) if started else None,
                              "duration_seconds": duration, "memory_peak_bytes": peak, "recovered_at": recovered_at}
        if result not in ("success", "unknown") and not recovered_at:
            out["problems"].append(f"{name}: last result {result}, started {iso(started) if started else 'unknown'}")
    stale = cfg.get("stale_minutes", {})
    # A 6-hour or daily run holds the lock for minutes and displaces 15-minute runs: while it is inside its
    # limit, 15-minute staleness waits; past the limit it is a problem of its own.
    current = read_json(receipts / "current-run.json") or {}
    in_progress = False
    if current.get("state") == "running" and current.get("tier") in LONG_TIERS:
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
    dailies = [s for s in snaps if s["tier"] == "daily" and not s["label"] and s["receipt"]]
    daily_age = _age_minutes(dailies[-1]["receipt"].get("finished_at"), now) if dailies else None
    out["last_daily"] = dailies[-1]["name"] if dailies else None
    out["last_daily_age_minutes"] = daily_age
    if daily_age is None or daily_age > stale.get("daily", 1560):
        out["problems"].append(f"no daily base for {'ever' if daily_age is None else f'{daily_age / 60:.0f} h'} "
                               f"(limit {stale.get('daily', 1560) / 60:.0f} h)")
    if alarm:
        out["problems"].append(f"alarm latched since {alarm.get('since')}: "
                               + "; ".join(a.get("detail", "") for a in alarm.get("alarms", [])[-3:]))
    groups = {}
    git_failures = set()
    for snap in reversed(snaps):
        for name, group in ((snap["receipt"] or {}).get("groups") or {}).items():
            if name in groups or group.get("status") != "ok":
                continue
            groups[name] = {"snapshot": snap["name"], "age_minutes": _age_minutes(snap["receipt"].get("finished_at"), now),
                            "mode": group.get("mode"), "held_in": group.get("held_in") or group.get("copy_in"),
                            "packed_bytes": sum(p["bytes"] for p in group.get("packed") or []),
                            "files": group.get("tree_files", group.get("files")), "bytes": group.get("tree_bytes", group.get("bytes")),
                            "title": group.get("title")}
            if name == "K":
                repositories = group.get("repositories", {})
                groups[name].update(repositories=len(repositories),
                                    changed_worktrees=sum(r["dirty"] for r in repositories.values()))
                missed = group.get("missed_repositories", {})
                held = _git_last_good(snaps, missed)
                groups[name]["missed_repositories"] = {}
                for source, miss in sorted(missed.items()):
                    last_good = held[source]["name"] if source in held else None
                    groups[name]["missed_repositories"][source] = dict(miss, last_good=last_good)
                    message = _git_miss_line(source, miss)
                    details = f"{message}; last good snapshot: {last_good or 'none yet'}"
                    if miss["consecutive"] >= 2:
                        git_failures.add(message)
                        out["problems"].append(details)
                    else:
                        out["warnings"].append(details)
    out["groups"] = groups
    if (last_run or {}).get("outcome") == "failed":
        reasons = last_run.get("failures") or [last_run.get("error") or ""]
        other = [reason for reason in reasons if reason not in git_failures]
        if other:
            out["problems"].append(f"the last run failed: {'; '.join(other)}")
    for name, gcfg in cfg["groups"].items():
        tiers = group_tiers(gcfg)
        limit = min(stale.get(t, 45) for t in tiers)
        if name in groups:
            groups[name]["stale_limit_minutes"] = limit
        if name not in groups:
            out["problems"].append(f"group {name} has no good copy")
        elif (groups[name]["age_minutes"] or 0) > limit and not (in_progress and "15m" in tiers):
            label = "published Git run" if name == "K" else "good copy"
            out["problems"].append(f"group {name}: the newest {label} is {groups[name]['age_minutes']:.0f} min old"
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
    if cfg.get("library_root"):
        out["library"] = library_status(cfg, now)
        out["problems"] += out["library"]["problems"]
    second = cfg["groups"].get("K", {}).get("second_root")
    if second:
        out["git_second_disk"] = row = {"root": second, "snapshot": None}
        try:
            copies = [s for s in list_snapshots(_git_second_root(cfg))
                      if ((s["receipt"] or {}).get("groups") or {}).get("K", {}).get("status") == "ok"]
            if copies:
                row.update(snapshot=copies[-1]["name"],
                           age_minutes=_age_minutes(copies[-1]["receipt"].get("finished_at"), now))
            if not copies or row["age_minutes"] is None or row["age_minutes"] > stale.get("daily", 1560):
                out["problems"].append("K second disk has no fresh copy")
        except (OSError, GuardError) as error:
            out["problems"].append(f"K second disk: {error}")
    out["verify"] = verify_status(cfg, root, snaps, now)
    out["problems"] += out["verify"]["problems"]
    if out["problems"]:
        out["state"] = "red"
    return out


def render_status(report):
    """Format status for the terminal, including the size and coverage of the Git copies."""
    lines = [f"WSL backup · {report.get('root')} · {report['state'].upper()}"]
    for problem in report.get("problems", []):
        lines.append(f"  ! {problem}")
    for warning in report.get("warnings", []):
        lines.append(f"  warning: {warning}")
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
        if "repositories" in group:
            changed = group["changed_worktrees"]
            where += f" · {group['repositories']} repositories, {changed} changed worktree{'s' if changed != 1 else ''}"
            if group["missed_repositories"]:
                where += f" · {len(group['missed_repositories'])} missed"
        lines.append(f"  {name} {(group.get('title') or '')[:42]:<42} {group.get('age_minutes') or 0:.0f} min ago"
                     f" · {where}")
    second = report.get("git_second_disk")
    if second:
        lines.append(f"  K second disk    {second['root']} · {second['snapshot'] or 'no good copy'}")
    snaps = report.get("snapshots") or {}
    if snaps:
        tiers = ", ".join(f"{k} {v}" for k, v in sorted(snaps.get("by_tier", {}).items()))
        lines.append(f"  snapshots {snaps.get('count')} ({tiers}) · {snaps.get('bytes', 0) / 1e9:.1f} GB · "
                     f"{(report.get('free_bytes') or 0) / 1e12:.1f} TB free")
    library = report.get("library") or {}
    if library.get("daily"):
        weekly = ", ".join(f"{label} {(w.get('age_minutes') or 0) / 1440:.1f} d ago" if w.get("newest") else
                           f"{label} none" for label, w in (library.get("weekly") or {}).items())
        last = library.get("last_run") or {}
        lines.append(f"  Library         {library['daily']['newest']} "
                     f"{(library['daily'].get('age_minutes') or 0) / 60:.1f} h ago ({library['daily']['count']} daily)"
                     f" · weekly: {weekly} · {library.get('exports', {}).get('files', 0)} exports · "
                     f"{(library.get('bytes') or 0) / 1e9:.1f} GB · credentials {library.get('credentials')}")
        if last:
            lines.append(f"  Library run     {last.get('set')} {last.get('outcome')}"
                         + (f": {last.get('reason')}" if last.get("reason") else ""))
    verify = report.get("verify") or {}
    if verify:
        good, last = verify.get("last_ok") or {}, verify.get("last_run") or {}
        lines.append(f"  verify          " + (f"{good.get('verify')} ok, {(verify.get('age_minutes') or 0) / 1440:.1f} d"
                                             f" ago ({good.get('seconds')} s)" if good else "none has run yet")
                     + (f" · last attempt {last.get('verify')} {last.get('outcome')}"
                        + (f": {last.get('reason')}" if last.get("reason") else "")
                        if last and last.get("verify") != good.get("verify") else ""))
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
#   id=backup@restore_git_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Restores the checked Git archives present in the selected snapshot, all or one. A missed repository must be restored from its last good date rather than silently substituted. Preserves the Git store and working overlays without writing to an original checkout.,
# ]
def restore_git_group(folder, entry, dest, repository):
    """Recover the selected Git archives, without substituting an older version for a missed source."""
    repos = entry["repositories"]
    selected = list(repos)
    if repository:
        sources = repos.keys() | entry.get("missed_repositories", {}).keys()
        selected = [r for r in sources if r == repository or Path(r).name == repository]
        if len(selected) != 1:
            raise SnapshotError(f"{repository!r} is absent or ambiguous: use the original absolute repository path")
        if selected[0] not in repos:
            raise SnapshotError(f"{repository!r} missed {folder.name}; select its last good snapshot from backup status")
    copies = {p["file"]: p for p in entry["packed"]}
    restored = {}
    for source in selected:
        archive = repos[source]["file"]
        if not GIT_PACK_RE.fullmatch(archive) or archive not in copies:
            raise SnapshotError(f"{source}: its Git archive is missing from the receipt")
        packed = copies[archive]
        _verify_packed(folder, [packed])
        target = dest if repository else dest / archive.removesuffix(".tar.gz")
        manifest, counts = _unpack_git_archive(folder / archive, target)
        if manifest.get("repository") != source or any(counts[key] != packed[key] for key in counts):
            raise SnapshotError(f"{archive}: its repository or members differ from the receipt")
        restored[source] = {"to": str(target), "worktrees": len(manifest["worktrees"]), **counts}
    return restored


# @beacon[
#   id=backup@restore_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup restore --to: checks checksums and unpacks one group's copy into a new side folder. K restores the archives present on the chosen date and disk and lists any repositories that missed. C reads its base, databases get quick_check, G parses and J can point to its own folder.,
# ]
def restore_group(cfg, group, snapshot, to, *, repository=None, second_disk=False):
    """Unpack a group into a new side folder; for Git, select a repository or disk and show any misses."""
    if group != "K" and (repository or second_disk):
        raise GuardError("--repo and --second-disk apply only to group K")
    root = _git_second_root(cfg) if second_disk else check_root(cfg["local_root"], LOCAL_ID, cfg)
    if root is None:
        raise GuardError("group K has no configured second disk")
    if not to or not os.path.isabs(str(to)):
        raise GuardError("--to must be an absolute path")
    dest = Path(to)
    if dest.exists() or dest.is_symlink():
        raise GuardError(f"{dest} already exists: a restore only writes into a new folder")
    real_parent = Path(os.path.realpath(dest.parent))
    for forbidden in (root, Path(cfg["local_root"]).resolve(), Path(cfg["state_dir"]).resolve()):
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
    if result.get("mode") == "unchanged" and result.get("copy_in"):  # J: the copy lives in its own folder
        return restore_group(cfg, group, result["copy_in"], to)
    dest.mkdir(parents=True)
    out = {"group": group, "snapshot": snapshot, "to": str(dest)}
    if gcfg["kind"] == "git":
        out["repositories"] = restore_git_group(snap_path, result, dest, repository)
        if result.get("missed_repositories"):
            out["missed_repositories"] = sorted(result["missed_repositories"])
        return out
    if gcfg["kind"] == "nodes":  # G: the nodes-cache snapshot back under its own name, parsed
        _verify_packed(snap_path, result.get("packed"))
        target = dest / (result.get("source_name") or "nodes_export_snapshot.json")
        with gzip.open(snap_path / result["packed"][0]["file"], "rb") as packed, open(target, "xb") as handle:
            for block in iter(lambda: packed.read(1 << 20), b""):
                handle.write(block)
        json.loads(target.read_bytes())
        out.update(path=str(target), bytes=target.stat().st_size, parses=True)
        return out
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


def _holders(paths):
    """Every other process holding one of paths open, read from /proc/*/fd (read-only): [(pid, name, path)], and
    how many processes could not be looked into (another user's)."""
    wanted = {os.path.realpath(str(p)) for p in paths}
    found, hidden = [], 0
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            fds = os.listdir(f"/proc/{entry.name}/fd")
        except PermissionError:
            hidden += 1
            continue
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(f"/proc/{entry.name}/fd/{fd}")
            except OSError:
                continue
            if target in wanted:
                try:
                    name = Path(f"/proc/{entry.name}/comm").read_text().strip()
                except OSError:
                    name = "?"
                found.append((int(entry.name), name, target))
    return found, hidden


def _lock_held(path):
    """Whether any process holds a lock on path, from /proc/locks (read-only: the lock is never taken here)."""
    try:
        st = os.stat(path)
    except FileNotFoundError:
        return False
    key = f"{os.major(st.st_dev):02x}:{os.minor(st.st_dev):02x}:{st.st_ino}"
    with open("/proc/locks", encoding="utf-8") as handle:
        return any(len(fields) > 5 and fields[5] == key for fields in (line.split() for line in handle))


def _unit_active(unit, user=False):
    """systemctl is-active, read-only: True, False, or None when it cannot tell (no bus)."""
    try:
        done = subprocess.run(["systemctl", *(["--user"] if user else []), "is-active", unit], capture_output=True,
                              text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    state = done.stdout.strip()
    return True if state in ("active", "activating", "reloading", "deactivating") else \
        False if state in ("inactive", "failed", "unknown") or done.returncode in (3, 4) else None


def _port_open(port):
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", int(port)), timeout=0.5):
        return True
    return False


def owner_running(cfg, group, target):
    """Why the owner of a group's database runs (empty when it does not), all read-only: any process holding the
    database or its -wal/-shm/-journal open (/proc/*/fd), and the group's own signs (config restore: a port that
    answers, a system or user unit active, a lock file held). A sign that cannot be read is a refusal too."""
    rules = cfg["groups"][group].get("restore") or {}
    reasons = []
    holders, _ = _holders([target, *(f"{target}{s}" for s in SQLITE_SIDECARS)])
    for pid, name, path in holders[:5]:
        reasons.append(f"{name} (pid {pid}) holds {Path(path).name} open")
    for port in rules.get("ports") or []:
        if _port_open(port):
            reasons.append(f"something answers on 127.0.0.1:{port}")
    for key, user in (("units", False), ("user_units", True)):
        for unit in rules.get(key) or []:
            active = _unit_active(unit, user)
            if active is None:
                reasons.append(f"cannot tell whether {unit} runs (systemctl{' --user' if user else ''} did not answer)")
            elif active:
                reasons.append(f"{unit} is active")
    for lock in rules.get("locks") or []:
        if _lock_held(Path(cfg["home"]) / lock):
            reasons.append(f"{Path(lock).name} is held")
    return reasons


# @beacon[
#   id=backup@restore_in_place,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup restore B|D|E|F --from SNAPSHOT --in-place: puts one database back at its own path and never deletes. Refuses while its owner runs (owner_running: any process holding the file or its -wal/-shm open, plus the group's port, units or lock), names what to stop and never stops it; unpacks the copy into the staging zone (checksum, room, quick_check must say ok); moves the current database and its -wal/-shm/-journal aside under new dated names (each checked absent first: a rename would replace it); then links the checked copy in (never onto an existing name) and drops the staged name through the guard, so no old -wal/-shm is ever left beside it.,
# ]
def restore_in_place(cfg, group, snapshot):
    """Put one database group back at its live path; returns what was moved aside and what went in."""
    gcfg = cfg["groups"].get(group)
    if not gcfg or gcfg.get("kind") != "sqlite":
        raise GuardError(f"--in-place puts a database group back (B, D, E, F); restore {group} into a side folder "
                         f"with --to and copy what you need (plan §6.1)")
    rules = gcfg.get("restore") or {}
    target = Path(cfg["home"]) / gcfg["source"]
    stop = rules.get("stop") or "its program"

    def refuse_if_running():
        running = owner_running(cfg, group, target)
        if running:
            raise GuardError(f"{group} is in use: {'; '.join(running)}. Stop {stop} first, then run this again; "
                             f"nothing was moved.")

    refuse_if_running()
    root = check_root(cfg["local_root"], LOCAL_ID, cfg)
    stage = zones(cfg)["stage"]
    receipt = read_json(root / "snapshots" / snapshot / "receipt.json") if SNAPSHOT_RE.fullmatch(snapshot) else None
    result = ((receipt or {}).get("groups") or {}).get(group)
    if not result or result.get("status") != "ok":
        raise SnapshotError(f"{snapshot} holds no good copy of group {group}")
    holder = result.get("held_in") or snapshot
    held = (((read_json(root / "snapshots" / holder / "receipt.json") or {}).get("groups") or {}).get(group)) or {}
    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    aside = {s: target.with_name(f"{target.name}.before-restore-{stamp}{s}") for s in ("", *SQLITE_SIDECARS)}
    taken = [p.name for p in aside.values() if os.path.lexists(p)]
    if taken:
        raise GuardError(f"{', '.join(taken)} already exists: nothing was moved (try again in a second)")
    if target.parent.exists() and os.stat(stage.container).st_dev != os.stat(target.parent).st_dev:
        raise GuardError(f"{stage.container} and {target.parent} are on different disks: restore into a side folder")
    staged = _stage_packed_db(cfg, {"path": root / "snapshots" / holder, "receipt": None}, group, stage, entry=held)
    out = {"group": group, "snapshot": snapshot, "from_snapshot": holder, "path": str(target), "moved_aside": {}}
    try:
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)) as db:
            out["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        if out["quick_check"] != "ok":
            raise SnapshotError(f"quick_check on the copy says {out['quick_check']!r}: nothing was moved")
        mode = os.stat(target).st_mode & 0o777 if target.exists() else 0o600
        os.chmod(staged, mode)
        refuse_if_running()  # once more, just before anything moves
        target.parent.mkdir(parents=True, exist_ok=True)
        for suffix, new in aside.items():
            current = Path(f"{target}{suffix}")
            if os.path.lexists(current):
                if os.path.lexists(new):
                    raise GuardError(f"{new.name} appeared meanwhile: stopped; already moved aside: {out['moved_aside']}")
                os.rename(current, new)
                out["moved_aside"][current.name] = new.name
        left = [f"{target.name}{s}" for s in ("", *SQLITE_SIDECARS) if os.path.lexists(f"{target}{s}")]
        if left:
            raise GuardError(f"{', '.join(left)} appeared beside the database meanwhile (is {stop} starting?): the "
                             f"current files are moved aside as {out['moved_aside']}; nothing went in")
        os.link(staged, target)  # never onto an existing name
    finally:
        _drop_staged([staged], cfg, stage)
    with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)) as db:
        out["quick_check_in_place"] = db.execute("PRAGMA quick_check").fetchone()[0]
    out["beside"] = [f"{target.name}{s}" for s in SQLITE_SIDECARS if os.path.lexists(f"{target}{s}")]
    out["start_again"] = rules.get("start") or f"start {stop.split(' (')[0]} again"
    return out


# ---------------------------------------------------------------- verify: every kind of copy reads back

VERIFY_JSON_MAX = 256 << 20  # a bigger .json member is still read through (gzip checks it), not parsed


def _verify_inline_db(head, handle, size, cfg, stage_zone, group):
    """A SQLite file inside a tree (A's small databases): into the staging zone, quick_check read-only, removed
    through the guard."""
    usage = os.statvfs(stage_zone.container)
    if usage.f_bavail * usage.f_frsize < size + int(cfg.get("stage_reserve_bytes", 8 << 30)):
        raise NoRoomError(f"checking a {size / 1e9:.1f} GB database needs more room in {stage_zone.container}")
    target = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    try:
        with open(target, "xb") as dst:
            dst.write(head)
            for block in iter(lambda: handle.read(16 << 20), b""):
                dst.write(block)
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)) as db:
            return db.execute("PRAGMA quick_check").fetchone()[0]
    finally:
        _drop_staged([target], cfg, stage_zone)


def _verify_tar_job(job):
    """Stream one packed tar.gz, never unpacked to disk: every member read through to the gzip trailer (its CRC
    and length checked), every .json parsed, every complete .jsonl line parsed (a torn last line counted: restore
    drops it), each SQLite member quick_checked in the staging zone. Counts, problems and each file's size."""
    path, cfg, stage_zone, group = job
    out = {"file": Path(path).name, "files": 0, "bytes": 0, "json": 0, "lines": 0, "torn": 0, "bad_json": [],
           "bad_lines": [], "databases": {}, "members": {}, "error": None}
    inline_max = int(cfg.get("inline_sqlite_max_bytes", 256 << 20))
    try:
        with gzip.open(path, "rb") as gz:
            with tarfile.open(fileobj=gz, mode="r|") as tar:
                for member in tar:
                    if not member.isfile():
                        continue
                    handle = tar.extractfile(member)
                    out["files"] += 1
                    out["bytes"] += member.size
                    out["members"][member.name] = member.size
                    head = handle.read(16)
                    if head == SQLITE_MAGIC and member.size <= inline_max:
                        try:
                            check = _verify_inline_db(head, handle, member.size, cfg, stage_zone, group)
                        except (sqlite3.Error, NoRoomError) as error:
                            check = f"{type(error).__name__}: {error}"[:200]
                        out["databases"][member.name] = check
                    elif member.name.endswith((".json", ".jsonl")) and member.size <= VERIFY_JSON_MAX:
                        data = head + handle.read()
                        if member.name.endswith(".json"):
                            out["json"] += 1
                            try:
                                json.loads(data)
                            except (ValueError, UnicodeDecodeError) as error:
                                out["bad_json"].append([member.name, type(error).__name__])
                            continue
                        lines = data.split(b"\n")
                        out["torn"] += bool(lines[-1])  # no newline at the end: copied mid-write
                        bad = 0
                        for line in lines[:-1]:
                            if line.strip():
                                out["lines"] += 1
                                try:
                                    json.loads(line)
                                except (ValueError, UnicodeDecodeError):
                                    bad += 1
                        if bad:
                            out["bad_lines"].append([member.name, bad])
                    else:
                        for _ in iter(lambda: handle.read(16 << 20), b""):
                            pass
            for _ in iter(lambda: gz.read(16 << 20), b""):  # to the trailer: gzip checks its CRC and length
                pass
    except FileNotFoundError as error:
        out["error"], out["kind"] = f"missing: {error.filename}", "failed"
    except (EOFError, tarfile.TarError, zlib.error, gzip.BadGzipFile) as error:
        out["error"], out["kind"] = f"unreadable: {type(error).__name__}: {error}"[:300], "failed"
    except OSError as error:  # a file another program holds open: tried again next time, twice is a failure
        out["error"], out["kind"] = f"could not be read now: {type(error).__name__}: {error}"[:300], "skipped"
    return out


def _sha_job(job):
    key, path, expected = job
    try:
        return key, ("ok" if sha256_file(path) == expected else "mismatch"), os.path.getsize(path)
    except FileNotFoundError:
        return key, "missing", 0
    except OSError as error:
        return key, f"unreadable now: {type(error).__name__}: {error}"[:200], 0


def _verify_db(cfg, folder, group, entry, stage_zone, empty_tables=()):
    """One packed database: its checksum, unpacked into the staging zone (room checked: a refusal is a failure,
    never a pass), quick_check on a read-only connection, its size against the receipt, and tables that must be
    empty; the staged copy removed through the guard."""
    started = time.monotonic()
    staged = _stage_packed_db(cfg, {"path": Path(folder), "receipt": None}, group, stage_zone, entry=entry)
    try:
        unpacked = time.monotonic()
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)) as db:
            check = db.execute("PRAGMA quick_check").fetchone()[0]
            size = db.execute("PRAGMA page_size").fetchone()[0] * db.execute("PRAGMA page_count").fetchone()[0]
            names = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            rows = {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in empty_tables if t in names}
    finally:
        _drop_staged([staged], cfg, stage_zone)
    out = {"status": "ok", "quick_check": check, "bytes": size, "unpack_seconds": round(unpacked - started, 1),
           "check_seconds": round(time.monotonic() - unpacked, 1)}
    problems = [] if check == "ok" else [f"quick_check says {check!r}"[:200]]
    if entry.get("bytes") and int(entry["bytes"]) != size:
        problems.append(f"{size} bytes, the receipt says {entry['bytes']}")
    if any(rows.values()):
        problems.append(f"tables that must be empty hold rows: {rows}")
        out["rows"] = rows
    if problems:
        out.update(status="failed", error="; ".join(problems))
    return out


def _verify_json_gz(path):
    with gzip.open(path, "rb") as handle:
        data = handle.read()
    parsed = json.loads(data)
    nodes = parsed.get("nodes") if isinstance(parsed, dict) else None
    return {"bytes": len(data), "nodes": len(nodes) if isinstance(nodes, list) else None,
            "raw_sha256": hashlib.sha256(data).hexdigest()}


def _same_in_source(cfg, group, rel, bad_lines=None):
    """A member that does not parse is the source's own state when the live file is just as unparsable: the copy is
    faithful, not corrupt (a warning, never a failure)."""
    gcfg = cfg["groups"].get(group) or {}
    try:
        data = (group_root(cfg, gcfg) / rel).read_bytes()
    except (OSError, GuardError):
        return False
    if bad_lines is None:
        try:
            json.loads(data)
            return False
        except (ValueError, UnicodeDecodeError):
            return True
    bad = 0
    for line in data.split(b"\n")[:-1]:
        if line.strip():
            try:
                json.loads(line)
            except (ValueError, UnicodeDecodeError):
                bad += 1
    return bad >= bad_lines


def _tar_verdict(cfg, group, results, expect=None):
    """Fold the tar jobs of one copy into its check: counts against the receipt, every problem named."""
    out = {"status": "ok", "files": sum(r["files"] for r in results), "bytes": sum(r["bytes"] for r in results),
           "json": sum(r["json"] for r in results), "lines": sum(r["lines"] for r in results),
           "torn": sum(r["torn"] for r in results), "databases": sum(len(r["databases"]) for r in results)}
    problems, warnings = [], []
    for r in results:
        if r["error"]:
            (problems if r.get("kind") == "failed" else warnings).append(f"{r['file']}: {r['error']}")
        for name, why in r["bad_json"]:
            same = _same_in_source(cfg, group, name)
            (warnings if same else problems).append(f"{r['file']}: {name} does not parse ({why})"
                                                    + (" (nor does the live file)" if same else ""))
        for name, bad in r["bad_lines"]:
            same = _same_in_source(cfg, group, name, bad)
            (warnings if same else problems).append(f"{r['file']}: {name} has {bad} line(s) that do not parse"
                                                    + (" (so has the live file)" if same else ""))
        for name, check in r["databases"].items():
            if check != "ok":
                problems.append(f"{r['file']}: database {name}: quick_check says {check!r}"[:300])
    for key, value in (expect or {}).items():
        if value is not None and out.get(key) != value and not any(r["error"] for r in results):
            problems.append(f"{out.get(key)} {key}, the receipt says {value}")
    if problems:
        out.update(status="failed", error="; ".join(problems[:5])[:600])
    elif warnings:
        out.update(status="skipped" if any(r["error"] for r in results) else "ok", warnings=warnings[:10])
    return out


def _members(results):
    merged = {}
    for r in results:
        merged.update(r["members"])
    return merged


def _verify_delta(snap, by_name, manifests):
    """A C delta finds its base: the base folder is there with a full C, and every file the delta's manifest places
    there is in the base's manifest with the same size. (problem or None, the manifest)"""
    result = ((snap["receipt"] or {}).get("groups") or {}).get("C") or {}
    manifest = manifests.setdefault(snap["name"], _load_manifest(snap["path"], "C"))
    if not manifest or not isinstance(manifest.get("files"), dict):
        return f"{snap['name']}: its C manifest is missing or unreadable", None
    base_name = result.get("base")
    if result.get("mode") == "full":
        others = [rel for rel, e in manifest["files"].items() if e[2] != snap["name"]]
        return (f"{snap['name']}: its full C manifest places {len(others)} file(s) elsewhere" if others else None), manifest
    base = by_name.get(base_name)
    base_c = (((base or {}).get("receipt") or {}).get("groups") or {}).get("C") or {}
    if not base or base_c.get("status") != "ok" or base_c.get("mode") != "full":
        return f"{snap['name']}: its C base {base_name} is missing or holds no full C", manifest
    base_files = (manifests.setdefault(base_name, _load_manifest(base["path"], "C")) or {}).get("files") or {}
    wrong = [rel for rel, e in manifest["files"].items() if e[2] not in (snap["name"], base_name) or
             (e[2] == base_name and (base_files.get(rel) or [None])[0] != e[0])]
    if wrong:
        return f"{snap['name']}: {len(wrong)} file(s) its manifest takes from {base_name} are not there: {wrong[:3]}", manifest
    return None, manifest


def _verify_plan_local(cfg, snaps, snapshot):
    """Which copies the deep checks read: with SNAPSHOT every group in it, else each group's newest good copy;
    an unchanged copy (D, J) is read where it lives. [(group, snap, entry, why)] and the groups with no copy."""
    by_name = {s["name"]: s for s in snaps}
    picks, absent = [], []
    if snapshot:
        chosen = [(g, by_name[snapshot]) for g in ((by_name[snapshot]["receipt"] or {}).get("groups") or {})]
    else:
        newest = {}
        for snap in reversed(snaps):
            for g, r in ((snap["receipt"] or {}).get("groups") or {}).items():
                if g not in newest and r.get("status") == "ok":
                    newest[g] = snap
        chosen = [(g, newest[g]) for g in cfg["groups"] if g in newest]
        absent = [g for g in cfg["groups"] if g not in newest]
    for g, snap in chosen:
        entry = snap["receipt"]["groups"][g]
        holder = entry.get("copy_in") or (entry.get("held_in") if entry.get("mode") == "unchanged" else None)
        if holder and holder != snap["name"]:
            held = by_name.get(holder)
            entry = (((held or {}).get("receipt") or {}).get("groups") or {}).get(g)
            if not held or not entry:
                picks.append((g, snap, None, f"its copy lives in {holder}, which is missing"))
                continue
            snap = held
        picks.append((g, snap, entry, None))
    return picks, absent


def _verify_git_group(cfg, gcfg, folder, entry, stage, *, sources=None):
    """Check the requested Git archives without borrowing objects from the live stores or remotes."""
    by_file = {r["file"]: source for source, r in entry["repositories"].items()}
    if sorted(by_file) != sorted(p["file"] for p in entry["packed"]):
        raise SnapshotError(f"{folder.name}: its repository list and Git archives differ")
    checked = 0
    for item in entry["packed"]:
        name = item["file"]
        if sources is not None and by_file[name] not in sources:
            continue
        if not GIT_PACK_RE.fullmatch(name):
            raise SnapshotError(f"{name}: not a Git archive name")
        manifest = _check_git_archive(cfg, gcfg, folder / name, stage, item)
        if manifest.get("repository") != by_file[name]:
            raise SnapshotError(f"{name}: its repository differs from the receipt")
        checked += 1
    misses = entry.get("missed_repositories", {})
    return {"repositories": checked, "fsck": "ok" if checked else "not run",
            "warnings": [f"{len(misses)} repositories missed this snapshot; see backup status"]
            if sources is None and misses else []}


# @beacon[
#   id=backup@verify_backup,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=oc.sh backup verify [SNAPSHOT] (Sunday 05:45): checks retained checksums, C bases, the newest copies and the Library under the run lock. Runs offline git fsck on the Git archives in the selected snapshot or the latest archive of each covered repository, including held copies after a miss. Checks the second disk's hashes if enabled.,
# ]
def verify_backup(cfg, snapshot=None, now=None):
    """Verify copies under the run lock, including the held Git archives when verifying all groups."""
    started = now or utc_now()
    name = f"{started.strftime(STAMP)}-verify"
    entry = {"verify": name, "scope": snapshot or "all", "started_at": iso(started)}
    prefix = "verify-one-" if snapshot else "verify-"
    try:
        zones_ = zones(cfg)
    except GuardError as error:
        print(f"wsl-backup verify {name} FAILED: {error}")
        return EXIT_FAILED, dict(entry, outcome="failed", error=str(error))
    root = zones_["snapshots"].root
    with run_lock(cfg, cfg.get("daily_lock_wait_seconds", 900), "verify") as lock:
        if lock["busy"]:
            return _busy_skip(cfg, lock, entry, root, f"wsl-backup verify {name}", prefix)
        write_json_atomic(root / "receipts" / "current-run.json",
                          {"state": "running", "tier": "verify", "started_at": iso(started), "pid": os.getpid()})
        try:
            return _verify_locked(cfg, root, zones_, entry, snapshot, prefix)
        except Exception as error:  # noqa: BLE001 - a crashed verify still leaves its receipt and a journal line
            entry.update(outcome="failed", error=f"{type(error).__name__}: {error}"[:400], finished_at=iso(utc_now()),
                         failures=[f"verify crashed: {type(error).__name__}: {error}"[:400]])
            with contextlib.suppress(OSError):
                record_run(root, entry, prefix)
            print(f"wsl-backup verify {name} FAILED: {entry['error']}")
            return EXIT_FAILED, entry
        finally:
            with contextlib.suppress(OSError):
                write_json_atomic(root / "receipts" / "current-run.json",
                                  {"state": "finished", "tier": "verify", "started_at": iso(started),
                                   "finished_at": iso(utc_now()), "pid": os.getpid()})


def _verify_locked(cfg, root, zones_, entry, snapshot, prefix):
    clock = time.monotonic()
    stage = zones_["stage"]
    snaps = list_snapshots(root)
    by_name = {s["name"]: s for s in snaps}
    if snapshot and (snapshot not in by_name or not by_name[snapshot]["receipt"]):
        raise GuardError(f"no readable snapshot {snapshot}")
    previous = read_json(root / "receipts" / f"{prefix}last-run.json") or {}
    cleaned, problems = _cleanup_leftovers(cfg, zones_)  # a crashed run's staging copies: so what is left is ours
    entry.update(cleaned=cleaned, problems=problems)
    checks, manifests = {}, {}
    workers = int(cfg.get("gzip_workers", 8))
    lib, lib_sets = None, {}
    if cfg.get("library_root") and not snapshot:
        try:
            lib = check_root(cfg["library_root"], LIBRARY_ID, cfg)
            lib_sets = {"daily": _library_sets(lib / "daily", LIBRARY_DAILY_RE),
                        "weekly": _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE),
                        "exports": _library_sets(lib / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports"))}
            if "M" in cfg["groups"]:
                lib_sets["memory"] = _library_sets(lib / "memory", LIBRARY_MEMORY_RE)
            if cfg.get("library_repository"):
                lib_sets["repository"] = _library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE)
        except GuardError as error:
            checks["library"] = {"status": "failed", "error": str(error)}
    # 1. Every packed file's checksum: every local snapshot (or the one) and every Library set.
    sha_jobs = []
    for snap in ([by_name[snapshot]] if snapshot else snaps):
        if not snap["receipt"]:
            checks.setdefault("receipts", {"status": "failed", "error": ""})["error"] += f"{snap['name']} unreadable; "
            continue
        for g, r in (snap["receipt"].get("groups") or {}).items():
            sha_jobs += [(f"{snap['name']}/{p['file']}", str(snap["path"] / p["file"]), p["sha256"])
                         for p in r.get("packed") or []]
    for kind, sets in lib_sets.items():
        for s in sets:
            if not s["receipt"]:
                checks.setdefault("library", {"status": "failed", "error": ""})
                checks["library"]["error"] = (checks["library"].get("error") or "") + f"{s['name']} unreadable; "
                continue
            for g, item in (s["receipt"].get("items") or {}).items():
                sha_jobs += [(f"Library {kind}/{s['name']}/{p['file']}", str(s["path"] / p["file"]), p["sha256"])
                             for p in item.get("packed") or []]
    if not snapshot and cfg["groups"].get("K", {}).get("second_root"):
        try:
            copies = list_snapshots(_git_second_root(cfg))
            if not copies:
                raise SnapshotError("no second-disk Git snapshot")
            for snap in copies:
                git_entry = ((snap["receipt"] or {}).get("groups") or {}).get("K") or {}
                if git_entry.get("status") != "ok":
                    raise SnapshotError(f"{snap['name']}: no readable K receipt on the second disk")
                sha_jobs.extend((f"second disk/{snap['name']}/{p['file']}", str(snap["path"] / p["file"]), p["sha256"])
                                for p in git_entry["packed"])
        except (OSError, GuardError, SnapshotError) as error:
            checks["K second disk"] = {"status": "failed", "error": str(error)}
    # 2. The deep checks: ordinary tars stream in the pool; databases and Git stores unpack one at a time.
    picks, absent = _verify_plan_local(cfg, snaps, snapshot)
    for g in absent:
        checks[g] = {"status": "failed", "error": "no good copy to verify"}
    tar_jobs = {}  # check key -> [future]
    db_jobs, json_jobs, git_jobs, post = [], [], [], []
    with _pool(workers) as pool:
        sha_futures = [pool.submit(_sha_job, job) for job in sha_jobs]

        def tars(key, folder, packed, group):
            tar_jobs[key] = [pool.submit(_verify_tar_job, (str(Path(folder) / p["file"]), cfg, stage, group))
                             for p in packed if p["file"].endswith(".tar.gz")]

        for g, snap, gentry, why in picks:
            if why:
                checks[g] = {"status": "failed", "snapshot": snap["name"], "error": why}
                continue
            kind = cfg["groups"].get(g, {}).get("kind", "tree")
            checks[g] = {"status": "ok", "snapshot": snap["name"]}
            if kind == "sqlite":
                db_jobs.append((g, snap["path"], g, gentry, ()))
            elif kind == "nodes":
                json_jobs.append((g, snap["path"] / gentry["packed"][0]["file"], gentry))
            elif kind == "git":
                git_jobs.append((g, snap, gentry, None))
                if not snapshot:
                    held_sources = {}
                    for source, held in _git_last_good(snaps, gentry.get("missed_repositories", {})).items():
                        held_sources.setdefault(held["name"], set()).add(source)
                    for held_name, sources in sorted(held_sources.items()):
                        held = by_name[held_name]
                        key = f"K held {held_name}"
                        checks[key] = {"status": "ok", "snapshot": held_name}
                        git_jobs.append((key, held, held["receipt"]["groups"]["K"], sources))
            else:
                tars(g, snap["path"], gentry.get("packed") or [], g)
                post.append((g, g, gentry, snap))
                if g == "C" and gentry.get("mode") == "delta":
                    base = by_name.get(gentry.get("base"))
                    base_c = (((base or {}).get("receipt") or {}).get("groups") or {}).get("C") or {}
                    if base and base_c.get("packed"):
                        tars("C base", base["path"], base_c["packed"], "C")
                        post.append(("C base", "C", base_c, base))
        newest = {kind: [s for s in sets if s["receipt"]] for kind, sets in lib_sets.items()}
        daily = newest.get("daily", [])[-1:] if lib else []
        if lib and not daily:
            checks["Library daily"] = {"status": "failed", "error": "the Library holds no daily set"}
        for s in daily:
            items = s["receipt"].get("items") or {}
            for g, item in items.items():
                if item.get("status") != "ok" or not item.get("packed"):
                    continue
                key = f"Library daily {g}"
                checks[key] = {"status": "ok", "snapshot": s["name"]}
                if g in ("B", "F"):
                    db_jobs.append((key, s["path"], g, item, ()))  # secrets never fail a verify (decision 3)
                elif g == "G":
                    json_jobs.append((key, s["path"] / item["packed"][0]["file"], item))
                else:
                    tars(key, s["path"], item["packed"], g)
                    post.append((key, g, item, s))
        for label in ("transcripts", "host"):
            own = [s for s in newest.get("weekly", []) if s["label"] == label][-1:] if lib else []
            for s in own:
                group = "C" if label == "transcripts" else "F"
                item = (s["receipt"].get("items") or {}).get(group) or {}
                key = f"Library weekly {label}"
                checks[key] = {"status": "ok", "snapshot": s["name"]}
                if group == "F":
                    db_jobs.append((key, s["path"], "F", item, ()))
                else:
                    tars(key, s["path"], item.get("packed") or [], "C")
                    post.append((key, "C", item, s))
        if lib and "M" in cfg["groups"]:
            good = [s for s in newest.get("memory", [])
                    if (s["receipt"].get("items") or {}).get("M", {}).get("status") == "ok"]
            key = "Library daily memory"
            if not good:
                checks[key] = {"status": "failed", "error": "the Library holds no good memory index"}
            else:
                snap = good[-1]
                checks[key] = {"status": "ok", "snapshot": snap["name"]}
                db_jobs.append((key, snap["path"], "M", snap["receipt"]["items"]["M"], ()))
        if lib and cfg.get("library_repository"):
            good = [s for s in newest.get("repository", [])
                    if (s["receipt"].get("items") or {}).get("K", {}).get("status") == "ok"]
            key = "Library daily repository"
            if not good:
                checks[key] = {"status": "failed", "error": "the Library holds no good repository copy"}
            else:
                snap = good[-1]
                checks[key] = {"status": "ok", "snapshot": snap["name"]}
                git_jobs.append((key, snap, snap["receipt"]["items"]["K"], None))
        for g, folder, group, gentry, empty in db_jobs:
            try:
                checks[g].update(_verify_db(cfg, folder, group, gentry, stage, empty))
            except NoRoomError as error:
                checks[g].update(status="failed", error=f"{error}: not checked, which is a failure")
            except FileNotFoundError as error:
                checks[g].update(status="failed", error=f"missing: {error.filename}")
            except (SnapshotError, sqlite3.Error, EOFError, zlib.error, gzip.BadGzipFile) as error:
                checks[g].update(status="failed", error=f"{type(error).__name__}: {error}"[:300])
            except OSError as error:
                checks[g].update(status="skipped", error=f"could not be read now: {error}"[:300])
        for g, path, gentry in json_jobs:
            try:
                got = _verify_json_gz(path)
                checks[g].update(bytes=got["bytes"], nodes=got["nodes"])
                if gentry.get("nodes") is not None and got["nodes"] != gentry["nodes"]:
                    checks[g].update(status="failed", error=f"{got['nodes']} nodes, the receipt says {gentry['nodes']}")
            except FileNotFoundError as error:
                checks[g].update(status="failed", error=f"missing: {error.filename}")
            except (ValueError, EOFError, zlib.error, gzip.BadGzipFile) as error:
                checks[g].update(status="failed", error=f"does not read back as JSON: {type(error).__name__}: {error}"[:300])
            except OSError as error:
                checks[g].update(status="skipped", error=f"could not be read now: {error}"[:300])
        for key, snap, gentry, sources in git_jobs:
            try:
                if gentry.get("status") != "ok":
                    raise SnapshotError(gentry.get("error") or "no good Git copy")
                checks[key].update(_verify_git_group(cfg, cfg["groups"].get("K", {}), snap["path"], gentry,
                                                     zones_["git-check"], sources=sources))
            except (OSError, SnapshotError, EOFError, tarfile.TarError, ValueError, zlib.error) as error:
                checks[key].update(status="failed", error=f"{type(error).__name__}: {error}"[:300])
        exports = {"status": "ok", "files": 0}
        for s in newest.get("exports", []) if lib else []:
            for export, meta in (((s["receipt"].get("items") or {}).get("H") or {}).get("exports") or {}).items():
                exports["files"] += 1
                try:
                    got = _verify_json_gz(s["path"] / meta["file"])
                    wrong = got["bytes"] != meta.get("bytes") or (not meta.get("masked") and
                                                                  got["raw_sha256"] != meta.get("raw_sha256"))
                    if wrong:
                        raise ValueError("its size or checksum is not the receipt's")
                except (OSError, ValueError, EOFError, zlib.error) as error:
                    exports.update(status="failed")
                    exports.setdefault("errors", []).append(f"{s['name']}/{meta.get('file')}: {error}"[:200])
        if lib:
            checks["Library exports"] = dict(exports, error="; ".join(exports.get("errors", [])[:3]) or None)
        sha = {"files": 0, "bytes": 0, "bad": [], "unreadable": []}
        for future in sha_futures:
            key, status, size = future.result()
            sha["files"] += 1
            sha["bytes"] += size
            if status in ("mismatch", "missing"):
                sha["bad"].append(f"{key}: {status}")
            elif status != "ok":
                sha["unreadable"].append(f"{key}: {status}")
        checks["checksums"] = {"status": "failed" if sha["bad"] else "skipped" if sha["unreadable"] else "ok",
                               "files": sha["files"], "bytes": sha["bytes"],
                               "error": "; ".join((sha["bad"] + sha["unreadable"])[:5]) or None}
        results = {key: [f.result() for f in futures] for key, futures in tar_jobs.items()}
    # 3. Fold the streams into their checks: counts against receipts, C against its manifests.
    for key, group, gentry, snap in post:
        library = key.startswith("Library")
        expect = {"files": gentry.get("changed" if key == "Library daily C" else "files"),
                  "bytes": gentry.get("raw_bytes" if library else "bytes")}
        verdict = _tar_verdict(cfg, group, results.get(key, []), expect)
        members = _members(results.get(key, []))
        if group == "C" and verdict["status"] == "ok":
            manifest = _load_manifest(snap["path"], "C") or {}
            files = manifest.get("files") if isinstance(manifest.get("files"), dict) else None
            if files is None:
                verdict.update(status="failed", error="its C manifest is missing or unreadable")
            elif library:
                state = {rel: v[0] for rel, v in files.items()}
                wrong = [m for m, size in members.items() if state.get(m) != size]
                if key.endswith("transcripts") and set(state) - set(members):
                    wrong += sorted(set(state) - set(members))
                if wrong:
                    verdict.update(status="failed", error=f"{len(wrong)} file(s) differ from its C manifest: {wrong[:3]}")
                verdict["tree_files"] = len(files)
            else:
                own = {rel: e[0] for rel, e in files.items() if e[2] == snap["name"]}
                wrong = [rel for rel, size in own.items() if members.get(rel) != size]
                if wrong:
                    verdict.update(status="failed", error=f"{len(wrong)} file(s) its manifest places here are not "
                                                          f"there as recorded: {wrong[:3]}")
                verdict["tree_files"] = len(files)
        checks.setdefault(key, {"snapshot": snap["name"]}).update(verdict)
    deltas = {"status": "ok", "checked": 0, "errors": []}
    for snap in ([by_name[snapshot]] if snapshot else snaps):
        c = (((snap["receipt"] or {}).get("groups") or {}).get("C") or {})
        if c.get("status") == "ok" and c.get("mode") in ("delta", "full"):
            deltas["checked"] += 1
            problem, _ = _verify_delta(snap, by_name, manifests)
            if problem:
                deltas["errors"].append(problem)
    if deltas["errors"]:
        deltas.update(status="failed", error="; ".join(deltas["errors"][:3]))
    checks["C deltas"] = {k: v for k, v in deltas.items() if k != "errors"}
    left = [p.name for p in stage.container.iterdir()
            if STAGE_FILE_RE.fullmatch(p.name) or GIT_STAGE_RE.fullmatch(p.name)]  # under the lock: ours
    if left:
        checks["staging"] = {"status": "failed", "error": f"left in staging: {left}"}
    # 4. The verdict: a bad check fails at once; a check that could not read a file now is skipped once, and fails
    # the second time in a row (plan §5.3).
    before = previous.get("checks") or {}
    failures, warnings = [], []
    for key, check in checks.items():
        if check.get("status") == "failed":
            failures.append(f"{key}: {check.get('error')}"[:400])
        elif check.get("status") == "skipped":
            twice = (before.get(key) or {}).get("status") in ("skipped", "failed")
            (failures if twice else warnings).append(f"{key}: {check.get('error')}"[:300] + (" (twice in a row)" if twice else ""))
        for warning in check.get("warnings") or []:
            warnings.append(f"{key}: {warning}"[:300])
    entry.update(outcome="failed" if failures else "ok", finished_at=iso(utc_now()),
                 seconds=round(time.monotonic() - clock, 1), failures=failures, warnings=warnings,
                 checks={k: {f: v for f, v in c.items() if f not in ("warnings",)} for k, c in checks.items()})
    record_run(root, entry, prefix)
    def line(key, c):
        if c.get("status") != "ok":
            return f"{key} {c.get('status', 'failed').upper()}"
        if "quick_check" in c:
            return f"{key} quick_check {c['quick_check']} {c.get('bytes', 0) / 1e9:.1f} GB"
        if "fsck" in c:
            return f"{key} git fsck {c['fsck']} ({c['repositories']} repositories)"
        if "nodes" in c:
            return f"{key} {c['nodes']} nodes" if c.get("nodes") is not None else \
                f"{key} parsed {c.get('bytes', 0) / 1e6:,.0f} MB"
        if "files" in c:
            return f"{key} {c['files']} files" + (f" {c['json']} json" if c.get("json") else "") + \
                   (f" {c['lines']} lines" if c.get("lines") else "")
        return f"{key} ok"
    print(f"wsl-backup verify {entry['verify']} {entry['outcome']} {entry['seconds']}s · " +
          " · ".join(line(k, c) for k, c in checks.items()) +
          (f" · FAILURES: {'; '.join(failures)}" if failures else "") +
          (f" · warnings: {'; '.join(warnings)}" if warnings else ""))
    return (EXIT_FAILED if failures else 0), entry


def verify_status(cfg, root, snaps, now):
    """The verify's part of status: the last full verify, its age; red when the last one failed (or a verify of one
    snapshot failed since) or none has passed within stale_minutes.verify (8 days; a backup younger than that is
    not overdue)."""
    receipts = root / "receipts"
    last, good, bad = (read_json(receipts / f"verify-last-{k}.json") for k in ("run", "success", "failure"))
    one_bad = read_json(receipts / "verify-one-last-failure.json")
    limit = cfg.get("stale_minutes", {}).get("verify", 11520)
    pick = lambda r: {k: (r or {}).get(k) for k in ("verify", "scope", "outcome", "started_at", "finished_at",
                                                     "seconds", "reason", "failures")} if r else None
    out = {"last_run": pick(last), "last_ok": pick(good), "stale_limit_minutes": limit, "problems": []}
    good_at = (good or {}).get("finished_at") or ""
    when = lambda r: ((r or {}).get("started_at") or "", (r or {}).get("finished_at") or "")  # ISO UTC: time order
    if bad and when(bad) > when(good):
        out["problems"].append(f"verify {bad.get('verify')} failed: "
                               + "; ".join((bad.get("failures") or [bad.get("error") or ""])[:3]))
    if one_bad and when(one_bad) > when(good):
        out["problems"].append(f"a verify of {one_bad.get('scope')} failed: "
                               + "; ".join((one_bad.get("failures") or [one_bad.get("error") or ""])[:2]))
    out["age_minutes"] = age = _age_minutes(good_at, now) if good else None
    if good is None:
        oldest = (now - snaps[0]["at"]).total_seconds() / 60 if snaps else None
        if oldest is not None and oldest > limit:
            out["problems"].append(f"no verify has ever passed, and the backup is {oldest / 1440:.0f} days old "
                                   f"(limit {limit / 1440:.0f} days): oc.sh backup verify")
    elif age is not None and age > limit:
        out["problems"].append(f"no verify has passed for {age / 1440:.1f} days (limit {limit / 1440:.0f} days): "
                               f"oc.sh backup verify")
    out["problems"] = [p[:400] for p in out["problems"]]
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
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    return {name: (UNIT_SOURCE_DIR / name).read_text(encoding="utf-8")
            .replace("@OC_SH@", launcher).replace("@USER@", cfg["user"]).replace("@HOME@", cfg["home"])
            for name in UNITS}


# @beacon[
#   id=oc-backup@units,
#   slice_labels=opc-runtime-code,
#   kind=ast,
#   comment=Shows or installs backup (including OnSuccess-triggered wsl-backup-library.service) and History-capture system units bound to the canonical stable_entry oc.sh path so each run dispatches published origin/main; preserves unchanged units and enables configured timers.,
# ]
def units(cfg, install):
    """Show backup and History timers; install both sets from the standard backup setup step."""
    if install:
        history_capture_units.install_capture_units()
        for name, text in render_units(cfg).items():
            target = UNIT_DIR / name
            current = target.read_text(encoding="utf-8") if target.exists() else None
            if current != text:
                _sudo("tee", str(target), input_text=text)
                _sudo("chmod", "0644", str(target))
                print(f"installed {target}")
        _sudo("systemctl", "daemon-reload")
        _sudo("systemctl", "enable", "--now", *TIMERS)
    done = subprocess.run(["systemctl", "list-timers", "--all", *TIMERS, history_capture_units.TIMER],
                          capture_output=True, text=True, timeout=60)
    print((done.stdout or done.stderr).strip())
    for service in (u for u in (*UNITS, history_capture_units.SERVICE) if u.endswith(".service")):
        shown = subprocess.run(["systemctl", "show", service, "-p", "Result", "-p", "ExecMainStatus",
                                "-p", "ExecMainExitTimestamp"], capture_output=True, text=True, timeout=60)
        print(f"{service}: " + " ".join(shown.stdout.split()))
    return 0


def _write_marker(folder, marker_id):
    write_json_atomic(Path(folder) / MARKER, {
        "id": marker_id, "tool": "oc-backup (opencode-companion scripts/oc_backup.py)", "created_at": iso(utc_now()),
        "note": "This folder belongs to the WSL backup. Its tool deletes only its own snapshot folders inside it, "
                "and only while this marker is here. Plan [ap:UT4IK9]."})


def _init_library(cfg, root):
    """The Library root ManagerLibrary\\system-backup with its marker (moved in from staging, like every Library
    file) and its daily, weekly and exports folders; never creates ManagerLibrary itself; refuses a folder that
    is not empty and has no marker."""
    lib = Path(cfg["library_root"])
    if not lib.parent.is_dir():
        raise GuardError(f"{lib.parent} is missing: the Library root is not created (wrong disk?)")
    if not lib.is_dir():
        lib.mkdir()
    if not (lib / MARKER).exists():
        if any(lib.iterdir()):
            raise GuardError(f"{lib} is not empty and has no marker: is it the right folder? Nothing written.")
        refuse_in_syncback_window(_local_now())
        part = root / LIBRARY_STAGE / f".library-marker-{os.getpid()}.json"
        _write_marker(part.parent, LIBRARY_ID)
        os.rename(part.parent / MARKER, part)
        if os.path.lexists(lib / MARKER):
            raise GuardError(f"{lib / MARKER} appeared meanwhile: nothing overwritten")
        os.rename(part, lib / MARKER)
    check_root(lib, LIBRARY_ID, cfg)
    for sub in LIBRARY_FOLDERS:
        (lib / sub).mkdir(exist_ok=True)
    return lib


def _init_snapshot_root(cfg, root, marker_id):
    if not root.is_dir():
        root.mkdir()
    marker = root / MARKER
    if not marker.exists():
        if any(root.iterdir()):
            raise GuardError(f"{root} is not empty and has no marker: is it the right folder? Nothing written.")
        _write_marker(root, marker_id)
    root = check_root(root, marker_id, cfg)
    for sub in ("snapshots", ".tmp"):
        (root / sub).mkdir(exist_ok=True)
    return root


def init(cfg):
    """Prepare the marked backup roots and staging folders (idempotent; sudo for /var/lib)."""
    root = _init_snapshot_root(cfg, Path(cfg["local_root"]), LOCAL_ID)
    for sub in ("receipts", LIBRARY_STAGE):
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
    lib = _init_library(cfg, root) if cfg.get("library_root") else None
    second = cfg["groups"].get("K", {}).get("second_root")
    if second:
        second = _init_snapshot_root(cfg, _git_path(cfg, second), GIT_SECOND_ID)
    print(f"ready: {root} (marker {LOCAL_ID}), {stage} (marker {STAGE_ID})"
          + (f", {lib} (marker {LIBRARY_ID})" if lib else "")
          + (f", {second} (marker {GIT_SECOND_ID})" if second else ""))
    return 0


# @beacon[
#   id=backup@main,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=The oc.sh backup surface: init, tiered run, library, status, verify, prune, restore, ack and units. Units installs backup and History capture together. Restore goes into a new side folder; K can select a repo and the optional second disk. Only the named databases can be restored in place.,
# ]
def main(argv=None):
    """Dispatch backup commands, including setup of the backup and History capture units."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", type=Path, help="default config/backup.json (or OC_BACKUP_CONFIG)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="prepare the marked roots and staging folders (idempotent)")
    command = sub.add_parser("run", help="one snapshot, then thinning")
    command.add_argument("--tier", choices=TIERS, required=True)
    then = command.add_mutually_exclusive_group()
    then.add_argument("--library", action="store_true",
                      help="then the Library job, under the same lock (optional; daily unit chains wsl-backup-library.service)")
    then.add_argument("--library-catch-up", action="store_true",
                      help="then the Library job, only when today's set is missing (hourly)")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("library", help="the day's credential-free set into ManagerLibrary\\system-backup")
    command.add_argument("--dry-run", action="store_true", help="build and check everything in staging, move nothing")
    weekly = command.add_mutually_exclusive_group()
    weekly.add_argument("--weekly", action="store_true", help="the weekly items now, whatever the day")
    weekly.add_argument("--no-weekly", action="store_true", help="no weekly items this run")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("status", help="freshness, failures, alarms, disk use")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("verify", help="prove the copies read back: checksums, quick_check, JSON, C bases, git fsck")
    command.add_argument("snapshot", nargs="?", help="one local snapshot (default: every kind of copy)")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("prune", help="what thinning keeps and removes")
    mode = command.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    command.add_argument("--json", action="store_true")
    command = sub.add_parser("restore", help="one group of one snapshot into a new side folder, or a database in place")
    command.add_argument("group")
    command.add_argument("--from", dest="snapshot", required=True)
    command.add_argument("--repo", help="for group K: one repository name or original absolute path")
    command.add_argument("--second-disk", action="store_true", help="for group K: read from the configured second disk")
    where = command.add_mutually_exclusive_group(required=True)
    where.add_argument("--to", help="a new side folder")
    where.add_argument("--in-place", action="store_true",
                       help="a database group (B, D, E, F) back at its own path: refuses while its owner runs, moves "
                            "the current file and its -wal/-shm aside, never deletes")
    sub.add_parser("ack", help="clear a latched alarm after checking the sources")
    command = sub.add_parser("units", help="the backup and History capture systemd system units")
    command.add_argument("--install", action="store_true")
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
        if args.command == "init":
            return init(cfg)
        if args.command == "run":
            code, entry = run_snapshot(cfg, args.tier, library="always" if args.library else
                                       "catch-up" if args.library_catch_up else None)
            if args.json:
                print(json.dumps(entry, indent=1))
            return code
        if args.command == "library":
            code, entry = run_library(cfg, weekly=True if args.weekly else False if args.no_weekly else None,
                                      dry_run=args.dry_run)
            if args.json:
                print(json.dumps(entry, indent=1, default=str))
            return code
        if args.command == "status":
            report = status_report(cfg)
            print(json.dumps(report, indent=1) if args.json else render_status(report))
            return 0 if report["state"] == "ok" else EXIT_FAILED
        if args.command == "verify":
            code, entry = verify_backup(cfg, args.snapshot)
            if args.json:
                print(json.dumps(entry, indent=1, default=str))
            return code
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
            if args.in_place and (args.repo or args.second_disk):
                raise GuardError("--repo and --second-disk are for a Git side restore")
            done = restore_in_place(cfg, args.group, args.snapshot) if args.in_place else \
                restore_group(cfg, args.group, args.snapshot, args.to, repository=args.repo, second_disk=args.second_disk)
            print(json.dumps(done, indent=1))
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
