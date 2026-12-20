"""Backup vault primitives: marked roots, guarded deletes, SQLite snapshots, restore, and approved-delete execution.

Implements MasterSpec [ap:K22O85] §5.1, §5.7, §5.8, and §6.5 (C1-C4, C12-C15, C18, C19):
- Guard 1 (`check_root`) and Guards 2-3 (`guarded_delete`) on marked backup zones, extended cleanly for
  v2 Groups `N` (engine.sqlite3), `S` (daily delta companion state), and `V` (Manager App v2 DB).
- `sqlite_snapshot`: one-step online SQLite backup into Linux staging with `PRAGMA quick_check`, plus
  strictly read-only private-staged incidental hot-journal recovery (ZERO writes to source).
- `execute_approved_delete`: pure-stdlib `O_NOFOLLOW` / `dir_fd` / `(st_dev, st_ino)` pinned bottom-up
  delete with pure boolean vault/shell mutual exclusion (`claim_for_vault` / `complete_vault_delete`,
  zero wall-clock timers, zero `run.lock`, receipt written LAST + mirrored to `receipts/deletes/`).
- `init_vaults`, `restore_side` (`restore_group` / `restore_git_group`), and `restore_in_place`
  (U8-P9 opener-excluding `<target>.maintenance.lock`, Group N staged `messages.mark_restored(tx)` +
  `<target>.restore.json` + `os.replace`, Group P keeping its configured `restore_marker`).
"""
from __future__ import annotations

import collections
import contextlib
import errno
import fcntl
import gzip
import hashlib
import json
import multiprocessing
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import tarfile
import time
import urllib.parse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Protocol

from adapters import os_probes

from . import catalog as _catalog
from . import decisions as _decisions
from .catalog import Asset, Catalog, is_clean_group_receipt
from .decisions import (
    DeleteReceipt,
    DeleteReceiptTarget,
    DecisionRecord,
    GuardError,
    ShrinkCredit,
    _is_ignored_sqlite_sidecar,
    _mode_to_entry_type,
    _new_id,
    canonicalize_path,
    claim_for_vault,
    complete_vault_delete,
    matching_strict_sources,
    resolve_decisions_dir,
    utc_iso,
    utc_now,
    verify_target,
    write_delete_receipt,
)

MARKER = ".oc-backup-root.json"
LOCAL_ID = "oc-backup:local"
LIBRARY_ID = "oc-backup:library"
STAGE_ID = "oc-backup:stage"
GIT_SECOND_ID = "oc-backup:git-second"

TIERS = ("15m", "1h", "6h", "daily")
LADDER_TIERS = ("15m", "daily")
STAMP = "%Y%m%dT%H%MZ"

SNAPSHOT_RE = re.compile(r"(\d{8}T\d{4}Z)-(15m|1h|6h|daily|weekly|library|exports)(?:-([a-z]+))?")
TMP_RE = re.compile(r"\.tmp-(\d{8}T\d{4}Z)-(15m|1h|6h|daily|weekly|library|exports)(?:-[a-z]+)?-(\d+)")
GIT_PACK_RE = re.compile(r"K-\d+\.tar\.gz")
GIT_STAGE_RE = re.compile(r"K-\d+-[0-9a-f]{8}\.git-check")
SNAPSHOT_FILE_RE = re.compile(
    r"receipt\.json|[A-JLNS](-\d{1,2})?\.tar\.gz|[A-JLMNPSV]\.sqlite3\.gz"
    rf"|[A-JLNS]-manifest\.json\.gz|[A-JLNS]\.json\.gz|{GIT_PACK_RE.pattern}"
)
STAGE_FILE_RE = re.compile(r"[A-JLMNPSV]-\d+-[0-9a-f]{8}(?:-recover)?\.sqlite3(-journal|-wal|-shm)?")
LIBRARY_DAILY_RE = re.compile(r"(\d{8}T\d{4}Z)-library")
LIBRARY_WEEKLY_RE = re.compile(r"(\d{8}T\d{4}Z)-weekly-(host|transcripts)")
LIBRARY_MEMORY_RE = re.compile(r"(\d{8}T\d{4}Z)-daily-memory")
LIBRARY_REPOSITORY_RE = re.compile(r"(\d{8}T\d{4}Z)-daily-nexus")
EXPORT_FILE_RE = re.compile(r"\d{8}-\d{6}-[^/\x00]*\.json\.gz")
LIBRARY_STAGE_FILE_RE = re.compile(f"(?:{SNAPSHOT_FILE_RE.pattern})|(?:{EXPORT_FILE_RE.pattern})")
LIBRARY_STAGE = ".staging-library"
LIBRARY_FOLDERS = ("daily", "weekly", "exports")
SQLITE_MAGIC = b"SQLite format 3\x00"
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
DRIVE_ROOT_RE = re.compile(r"/mnt/[A-Za-z]/?")
SYNCBACK_WINDOW = ((8, 45), (9, 15))

EXIT_FAILED, EXIT_ALARM = 1, 3


class SyncBackWindowError(GuardError):
    """The Library job was invoked inside SyncBack's 08:45-09:15 local mirror window."""


class SnapshotError(RuntimeError):
    """One database or file could not be copied safely."""


class NoRoomError(SnapshotError):
    """The Linux disk cannot hold a staging copy: an immediate failure."""


# ---------------------------------------------------------------- ports


class ClockPort(Protocol):
    def utc_now(self) -> datetime: ...
    def local_now(self) -> datetime: ...


class DefaultClockPort:
    def utc_now(self) -> datetime:
        return datetime.now(timezone.utc)

    def local_now(self) -> datetime:
        return datetime.now().astimezone()


class SudoReadPort(Protocol):
    def read_root_file(self, path: Path) -> bytes: ...


class DefaultSudoReadPort:
    def read_root_file(self, path: Path) -> bytes:
        done = subprocess.run(
            ["sudo", "-n", "/usr/bin/cat", str(path)],
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        if done.returncode != 0:
            err = done.stderr.decode("utf-8", "replace").strip()[:200]
            raise OSError(f"sudo -n /usr/bin/cat {path}: {err}")
        return done.stdout

    def run_sudo(self, *command: str, input_text: str | None = None) -> str:
        done = subprocess.run(
            ["sudo", "-n", *command],
            input=input_text,
            capture_output=True,
            text=True,
        )
        if done.returncode != 0:
            raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")
        return done.stdout


class LibrarySettingsPort(Protocol):
    def library_dir(self) -> Path | None: ...


class DefaultLibrarySettingsPort:
    def library_dir(self) -> Path | None:
        return self.get_key("library_dir")

    def get_key(self, key: str) -> Path | None:
        import oc_history_settings

        settings = oc_history_settings.load()
        value = getattr(settings, key, None)
        if not isinstance(value, str) or not os.path.isabs(value):
            return None
        return Path(value)


# ---------------------------------------------------------------- small file, time & path helpers


def local_now() -> datetime:
    return datetime.now().astimezone()


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_stamp(text: str) -> datetime:
    return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)


def windows_to_wsl(path: str | Path) -> str:
    """C:\\Users\\... -> /mnt/c/Users/...; a POSIX path is returned unchanged."""
    match = re.fullmatch(r"([A-Za-z]):[\\/](.*)", str(path))
    return f"/mnt/{match[1].lower()}/{match[2].replace(chr(92), '/')}" if match else str(path)


def write_json_new(path: Path | str, data: Any) -> None:
    """Write a new JSON file (never overwriting), fsynced."""
    with open(path, "x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())


def _fsync_dir(directory: Path) -> None:
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json_atomic(path: Path | str, data: Any, *, mode: int | None = None) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.part")
    raw = (json.dumps(data, indent=1, sort_keys=False) + "\n").encode("utf-8")
    open_mode = mode if mode is not None else 0o644
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, open_mode)
    closed = False
    try:
        os.write(fd, raw)
        if mode is not None:
            os.fchmod(fd, mode)
        os.fsync(fd)
        os.close(fd)
        closed = True
    except Exception as err:
        cleanup_errors: list[str] = []
        if not closed:
            try:
                os.close(fd)
            except OSError as close_err:
                cleanup_errors.append(f"close({part}): {close_err}")
        try:
            os.unlink(part)
        except FileNotFoundError:
            pass
        except OSError as unlink_err:
            cleanup_errors.append(f"unlink({part}): {unlink_err}")
        if cleanup_errors:
            err.add_note(f"cleanup failed: {'; '.join(cleanup_errors)}")
        raise
    os.replace(part, target)
    if mode is not None:
        os.chmod(target, mode)


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


class _HashWriter:
    """Write-only file wrapper counting and SHA-256 hashing bytes passing through."""

    def __init__(self, handle: Any) -> None:
        self.handle = handle
        self.sha = hashlib.sha256()
        self.bytes = 0

    def write(self, data: bytes | memoryview) -> int:
        self.handle.write(data)
        self.sha.update(data)
        self.bytes += len(data)
        return len(data)

    def flush(self) -> None:
        self.handle.flush()


class _ExactReader:
    """Reads exactly size bytes; pads with zeros if a file shrank under read."""

    def __init__(self, handle: Any, size: int) -> None:
        self.handle = handle
        self.left = size
        self.short = False

    def read(self, n: int = -1) -> bytes:
        if self.left <= 0:
            return b""
        n = self.left if n is None or n < 0 or n > self.left else n
        chunks: list[bytes] = []
        need = n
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


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _gzip_chunk(job: tuple[str, int, int, int]) -> bytes:
    path, offset, length, level = job
    with open(path, "rb") as handle:
        handle.seek(offset)
        return gzip.compress(handle.read(length), compresslevel=level, mtime=0)


def gzip_file(source: Path | str, target: Path | str, level: int, cat: Catalog | None = None) -> dict[str, Any]:
    """Compress source into a new file target (never overwritten), fsynced; return size and SHA-256."""
    size = os.path.getsize(source)
    workers = int(cat.gzip_workers if cat is not None else 8)
    parallel_min = int(cat.parallel_gzip_min_bytes if cat is not None else (256 << 20))
    chunk = int((cat.raw.get("gzip_chunk_bytes") if cat is not None else None) or (64 << 20))
    with open(target, "xb") as raw:
        writer = _HashWriter(raw)
        if workers > 1 and size >= parallel_min:
            jobs = iter(
                [(str(source), offset, min(chunk, size - offset), level) for offset in range(0, size, chunk)]
            )
            with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("fork")) as pool:
                pending = collections.deque(
                    pool.submit(_gzip_chunk, job) for _, job in zip(range(workers * 3), jobs)
                )
                while pending:
                    writer.write(pending.popleft().result())
                    following = next(jobs, None)
                    if following is not None:
                        pending.append(pool.submit(_gzip_chunk, following))
        else:
            with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, open(
                source, "rb"
            ) as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    packed.write(block)
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(target).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def _gzip_bytes(data: bytes, target: Path | str, level: int) -> dict[str, Any]:
    with open(target, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed:
            view = memoryview(data)
            for offset in range(0, len(data), 1 << 20):
                packed.write(view[offset : offset + (1 << 20)])
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(target).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def _copy_file(source: Path | str, target: Path | str, expect_sha: str | None = None) -> dict[str, Any]:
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


def _publish_snapshot(tmpdir: Path | str, final: Path | str) -> None:
    """Publish one complete dated directory by same-volume atomic rename."""
    os.rename(tmpdir, final)


def _verify_packed(snapshot_path: Path, packed: list[dict[str, Any]] | None) -> None:
    for item in packed or []:
        actual = sha256_file(Path(snapshot_path) / item["file"])
        if actual != item["sha256"]:
            raise SnapshotError(
                f"{snapshot_path.name}/{item['file']}: checksum {actual[:12]} is not {item['sha256'][:12]}"
            )


def _load_manifest(snapshot_path: Path | str, name: str) -> dict[str, Any]:
    manifest_path = Path(snapshot_path) / f"{name}-manifest.json.gz"
    with gzip.open(manifest_path, "rb") as handle:
        data = json.loads(handle.read().decode("utf-8"))
    if not isinstance(data, dict):
        raise SnapshotError(f"{manifest_path}: expected JSON object manifest, got {type(data).__name__}")
    return data


# ---------------------------------------------------------------- marked roots & guarded_delete


def _forbidden(cat: Catalog) -> set[str]:
    home = os.path.realpath(str(cat.home))
    return {
        "/",
        "/home",
        "/mnt",
        "/var",
        "/var/lib",
        "/tmp",
        "/etc",
        "/usr",
        "/root",
        home,
        os.path.realpath(str(Path.home())),
    }


def git_path(cat: Catalog, value: str | Path) -> Path:
    path = Path(windows_to_wsl(value))
    if path.parts and path.parts[0] == "~":
        path = cat.home.joinpath(*path.parts[1:])
    if not path.is_absolute():
        raise GuardError(f"expected an absolute Git backup path: {value}")
    return path.resolve()


def group_root(cat: Catalog, asset: Asset, library_settings: LibrarySettingsPort | None = None) -> Path:
    """Resolve the base directory for an Asset's relative paths."""
    if asset.root_key is None:
        return asset.resolved_root if asset.resolved_root is not None else cat.home
    port = library_settings if library_settings is not None else DefaultLibrarySettingsPort()
    resolved: Path | None = None
    if hasattr(port, "get_key") and callable(port.get_key):
        resolved = port.get_key(asset.root_key)
    elif asset.root_key == "library_dir":
        resolved = port.library_dir()
    if resolved is None or not os.path.isabs(str(resolved)):
        raise GuardError(
            f"root_key {asset.root_key!r}: the Manager Library's settings (config/session-history.json, "
            f"oc_history_settings) name no absolute folder {asset.root_key}"
        )
    return Path(resolved)


# @beacon[
#   id=backup@check_root,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guard 1: verifies a backup root is absolute, outside home, never / or a drive root, exists on disk, and carries .oc-backup-root.json with the expected marker_id; raises GuardError on any violation.,
# ]
def check_root(path: Path | str | None, marker_id: str, cat: Catalog) -> Path:
    """Return resolved root Path or raise GuardError: absolute, outside home, existing, marked."""
    if path is None or not str(path).strip():
        raise GuardError("a backup root is empty")
    if not os.path.isabs(str(path)):
        raise GuardError(f"backup root {path} is not absolute")
    real = Path(os.path.realpath(str(path)))
    home = Path(os.path.realpath(str(cat.home)))
    if str(real) in _forbidden(cat) or DRIVE_ROOT_RE.fullmatch(str(real)) or home in real.parents:
        raise GuardError(f"{real} can never be a backup root")
    if not real.is_dir():
        raise GuardError(f"backup root {real} is missing (wrong disk or unmounted drive?)")
    marker = real / MARKER
    try:
        data = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise GuardError(f"{marker} is missing or unreadable: {real} is not this tool's root") from None
    if not isinstance(data, dict) or data.get("id") != marker_id:
        found_id = data.get("id") if isinstance(data, dict) else data
        raise GuardError(f"{marker} names {found_id!r}, not {marker_id!r}")
    return real


@dataclass(frozen=True)
class Zone:
    """Where guarded_delete may act: directly inside container, which sits inside a marked root."""

    name: str
    root: Path
    marker_id: str
    container: Path
    entry_re: re.Pattern[str]
    kind: str  # "dir" | "file" | "git-check"
    file_re: re.Pattern[str] | None = None


def snapshot_zones(root: Path, marker_id: str) -> dict[str, Zone]:
    return {
        "snapshots": Zone(
            "snapshots", root, marker_id, (root / "snapshots").resolve(), SNAPSHOT_RE, "dir", SNAPSHOT_FILE_RE
        ),
        "tmp": Zone("tmp", root, marker_id, (root / ".tmp").resolve(), TMP_RE, "dir", SNAPSHOT_FILE_RE),
    }


def zones(cat: Catalog, *, library: bool = False) -> dict[str, Zone]:
    """Build marked deletion zones for local snapshots, staging, Git workspaces, and optionally Library."""
    root = check_root(cat.local_root, LOCAL_ID, cat)
    stage = check_root(cat.stage_dir(), STAGE_ID, cat)
    out: dict[str, Zone] = {
        **snapshot_zones(root, LOCAL_ID),
        "stage": Zone("stage", stage, STAGE_ID, stage, STAGE_FILE_RE, "file"),
        "git-check": Zone("git-check", stage, STAGE_ID, stage, GIT_STAGE_RE, "git-check"),
        "library-stage": Zone(
            "library-stage",
            root,
            LOCAL_ID,
            Path(os.path.realpath(str(root / LIBRARY_STAGE))),
            TMP_RE,
            "dir",
            LIBRARY_STAGE_FILE_RE,
        ),
    }
    if library:
        lib = check_root(cat.library_root, LIBRARY_ID, cat)
        out["library-daily"] = Zone(
            "library-daily", lib, LIBRARY_ID, Path(os.path.realpath(str(lib / "daily"))), LIBRARY_DAILY_RE, "dir", SNAPSHOT_FILE_RE
        )
        out["library-weekly"] = Zone(
            "library-weekly", lib, LIBRARY_ID, Path(os.path.realpath(str(lib / "weekly"))), LIBRARY_WEEKLY_RE, "dir", SNAPSHOT_FILE_RE
        )
        out["library-memory"] = Zone(
            "library-memory", lib, LIBRARY_ID, Path(os.path.realpath(str(lib / "memory"))), LIBRARY_MEMORY_RE, "dir", SNAPSHOT_FILE_RE
        )
        out["library-repository"] = Zone(
            "library-repository",
            lib,
            LIBRARY_ID,
            Path(os.path.realpath(str(lib / "nexus-data"))),
            LIBRARY_REPOSITORY_RE,
            "dir",
            SNAPSHOT_FILE_RE,
        )
    return out


def git_second_root(cat: Catalog) -> Path | None:
    k_asset = cat.groups.get("K")
    value = k_asset.raw.get("second_root") if k_asset is not None else None
    return check_root(git_path(cat, value), GIT_SECOND_ID, cat) if value else None


# @beacon[
#   id=backup@guarded_delete,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Guards 2 and 3: the backup vault's sole artifact deleter. Re-checks the marked root, refuses empty/relative/symlink/foreign targets, validates flat snapshot folders (unlinking receipt.json LAST), and removes disposable Git check workspaces only in the Linux stage root.,
# ]
def guarded_delete(path: Path | str | None, zone: Zone, cat: Catalog) -> bool:
    """Delete a named backup artifact or private Git staging workspace inside its marked zone."""
    if path is None or not str(path).strip() or str(path).strip() in (".", "..", "/"):
        raise GuardError("refusing to delete an empty path")
    if not os.path.isabs(str(path)):
        raise GuardError(f"refusing to delete a relative path: {path}")
    root = check_root(zone.root, zone.marker_id, cat)
    if root != zone.root or not (zone.container == root or root in zone.container.parents):
        raise GuardError(f"{zone.name}: its folder {zone.container} is not inside the marked root {root}")
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(st.st_mode):
        raise GuardError(f"refusing to delete through a symlink: {path}")
    real = Path(os.path.realpath(str(path)))
    if (
        real.parent != zone.container
        or real == root
        or str(real) in _forbidden(cat)
        or DRIVE_ROOT_RE.fullmatch(str(real))
    ):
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
    assert zone.file_re is not None
    for entry in entries:
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False) or not zone.file_re.fullmatch(entry.name):
            raise GuardError(f"refusing to delete {real}: it holds {entry.name!r}, which this tool never writes")
    # Unlink receipt.json LAST so a partial failure leaves a self-identifying folder for retry.
    for entry in sorted(entries, key=lambda e: e.name == "receipt.json"):
        os.unlink(real / entry.name)
    os.rmdir(real)
    return True


def refuse_in_syncback_window(now: datetime | None = None) -> None:
    """Refuse Library writes during SyncBack's 08:45-09:15 local mirror window."""
    local = (now or local_now()).astimezone()
    (h1, m1), (h2, m2) = SYNCBACK_WINDOW
    minutes = local.hour * 60 + local.minute
    if h1 * 60 + m1 <= minutes < h2 * 60 + m2:
        raise SyncBackWindowError(f"{local:%H:%M} is inside SyncBack's window 08:45-09:15: the Library job waits")


# ---------------------------------------------------------------- run_lock & snapshot listing


@contextlib.contextmanager
def run_lock(cat: Catalog, wait: bool, tier: str) -> Iterator[dict[str, Any]]:
    """Single-flight run.lock on the Linux state_dir via exact kernel flock (no polling, no sleep).

    When `wait` is False (the `15m` tier or the Library step requested by
    `run --tier 1h --library-catch-up`): one non-blocking `LOCK_EX | LOCK_NB`
    attempt yields `{busy: True, holder: ...}` immediately on `BlockingIOError`.
    The hourly tier releases its own blocking lock before that Library step.
    When `wait` is True (`1h`, `6h`, `daily`, standalone `library`, `verify`, `prune --apply`, `ack`):
    one blocking `LOCK_EX` has no internal wait deadline. When launched by systemd,
    `TimeoutStartSec=` bounds the whole service; a manual CLI has no containing unit deadline.
    """
    cat.state_dir.mkdir(parents=True, exist_ok=True)
    path = cat.state_dir / "run.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        if wait:
            fcntl.flock(fd, fcntl.LOCK_EX)
        else:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    holder = json.loads(os.pread(fd, 4096, 0).decode("utf-8") or "{}")
                except ValueError:
                    holder = {}
                yield {"busy": True, "holder": holder if isinstance(holder, dict) else {}}
                return
        os.ftruncate(fd, 0)
        os.pwrite(fd, json.dumps({"pid": os.getpid(), "tier": tier, "started_at": iso(utc_now())}).encode(), 0)
        try:
            yield {"busy": False}
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def list_snapshots(root: Path | str) -> list[dict[str, Any]]:
    """Every snapshot folder under root/snapshots, oldest first, with its receipt (None when unreadable)."""
    out: list[dict[str, Any]] = []
    folder = Path(root) / "snapshots"
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    for entry in entries:
        match = SNAPSHOT_RE.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        out.append(
            {
                "name": entry.name,
                "path": Path(entry.path),
                "at": parse_stamp(match[1]),
                "tier": match[2],
                "label": match[3],
                "receipt": read_json(Path(entry.path) / "receipt.json"),
            }
        )
    out.sort(key=lambda s: (s["at"], s["tier"] != "daily", s["name"]))
    return out


# ---------------------------------------------------------------- SQLite online snapshot + hot-journal recovery


def _stage_room(source: Path, stage: Path, cat: Catalog, *, extra_bytes: int = 0) -> int:
    need = extra_bytes
    for suffix in ("", "-wal", "-journal"):
        p = f"{source}{suffix}"
        if os.path.exists(p):
            need += os.path.getsize(p)
    need += int(cat.stage_reserve_bytes)
    usage = os.statvfs(stage)
    free = usage.f_bavail * usage.f_frsize
    if free < need:
        raise NoRoomError(
            f"staging {source.name} needs {need / 1e9:.1f} GB free in {stage}, only {free / 1e9:.1f} GB: nothing copied"
        )
    return free


def _copy_readonly_to_stage(src_path: Path, dst_path: Path) -> int:
    """Strictly read-only O_NOFOLLOW copy of one file into a new staging file (ZERO writes to source)."""
    fd = os.open(src_path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    total = 0
    with os.fdopen(fd, "rb", buffering=1 << 20) as src, open(dst_path, "xb") as dst:
        for block in iter(lambda: src.read(1 << 20), b""):
            dst.write(block)
            total += len(block)
        dst.flush()
    return total


def _recover_staged_hot_journal(
    source: Path,
    group: str,
    cat: Catalog,
    stage_zone: Zone,
    started: float,
    stage_free: int,
) -> dict[str, Any]:
    """Private-staged hot-journal recovery for an incidental SQLite file (§5.8; ZERO writes to source)."""
    journal_src = Path(f"{source}-journal")
    try:
        jst = os.lstat(journal_src)
        if not stat.S_ISREG(jst.st_mode):
            raise SnapshotError(f"{journal_src} is not a regular journal file")
    except OSError as err:
        raise SnapshotError(f"{source}: hot-journal missing or unreadable: {err}") from err

    _stage_room(source, stage_zone.container, cat, extra_bytes=jst.st_size)
    staged = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}-recover.sqlite3"
    staged_journal = staged.with_name(staged.name + "-journal")
    try:
        _copy_readonly_to_stage(source, staged)
        _copy_readonly_to_stage(journal_src, staged_journal)
        copied = time.monotonic()
        con = sqlite3.connect(str(staged), timeout=30)
        try:
            # Opening read-write on the private staged copy rolls back the staged hot journal safely.
            con.execute("PRAGMA journal_mode=DELETE")
            check = con.execute("PRAGMA quick_check").fetchone()[0]
            page_size = con.execute("PRAGMA page_size").fetchone()[0]
            page_count = con.execute("PRAGMA page_count").fetchone()[0]
        finally:
            con.close()
        for suffix in SQLITE_SIDECARS:
            side = staged.with_name(staged.name + suffix)
            if os.path.lexists(side):
                guarded_delete(side, stage_zone, cat)
        if check != "ok":
            raise SnapshotError(f"quick_check on staged hot-journal recovery of {source} says {check!r}")
        return {
            "staged": staged,
            "bytes": page_size * page_count,
            "quick_check": check,
            "seconds": round(time.monotonic() - started, 2),
            "backup_step_seconds": round(copied - started, 2),
            "quick_check_seconds": round(time.monotonic() - copied, 2),
            "stage_free_before": stage_free,
            "recovered_hot_journal": True,
        }
    except Exception as error:
        cleanup_errors: list[str] = []
        for leftover in (staged, *(staged.with_name(staged.name + s) for s in SQLITE_SIDECARS)):
            try:
                guarded_delete(leftover, stage_zone, cat)
            except FileNotFoundError:
                pass
            except (GuardError, OSError) as cleanup_err:
                cleanup_errors.append(f"{leftover.name}: {cleanup_err}")
        if cleanup_errors:
            error.add_note(f"staging cleanup failed: {'; '.join(cleanup_errors)}")
        if isinstance(error, (SnapshotError, NoRoomError)):
            raise
        raise SnapshotError(f"{source}: staged hot-journal recovery failed: {type(error).__name__}: {error}") from error


# @beacon[
#   id=backup@sqlite_snapshot,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=One-step online SQLite backup into Linux staging with PRAGMA quick_check; supports strictly read-only private-staged incidental hot-journal recovery (ZERO writes to source) when recover_incidental_hot_journal=True and mode=ro fails with readonly beside a -journal sidecar.,
# ]
def sqlite_snapshot(
    source: Path | str,
    group: str,
    cat: Catalog,
    stage_zone: Zone,
    *,
    recover_incidental_hot_journal: bool = False,
) -> dict[str, Any]:
    """Copy one live SQLite database consistently into staging; recover incidental hot journals strictly in staging."""
    src_path = Path(source)
    st = os.lstat(src_path)
    if not stat.S_ISREG(st.st_mode):
        raise SnapshotError(f"{src_path} is not a regular file")
    stage_free = _stage_room(src_path, stage_zone.container, cat)
    started = time.monotonic()
    target = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    try:
        dst = sqlite3.connect(target)
        try:
            dst.execute("PRAGMA synchronous=OFF")
            src = sqlite3.connect(f"file:{urllib.parse.quote(str(src_path))}?mode=ro", uri=True, timeout=30)
            try:
                src.backup(dst)
            finally:
                src.close()
            backed_up = time.monotonic()
            dst.execute("PRAGMA journal_mode=DELETE")
            check = dst.execute("PRAGMA quick_check").fetchone()[0]
            page_size = dst.execute("PRAGMA page_size").fetchone()[0]
            page_count = dst.execute("PRAGMA page_count").fetchone()[0]
        finally:
            dst.close()
        if check != "ok":
            raise SnapshotError(f"quick_check on the copy of {src_path} says {check!r}")
        return {
            "staged": target,
            "bytes": page_size * page_count,
            "quick_check": check,
            "seconds": round(time.monotonic() - started, 2),
            "backup_step_seconds": round(backed_up - started, 2),
            "quick_check_seconds": round(time.monotonic() - backed_up, 2),
            "stage_free_before": stage_free,
            "recovered_hot_journal": False,
        }
    except (sqlite3.Error, SnapshotError) as error:
        cleanup_errors: list[str] = []
        for leftover in (target, *(target.with_name(target.name + s) for s in SQLITE_SIDECARS)):
            try:
                guarded_delete(leftover, stage_zone, cat)
            except FileNotFoundError:
                pass
            except (GuardError, OSError) as cleanup_err:
                cleanup_errors.append(f"{leftover.name}: {cleanup_err}")
        if cleanup_errors:
            error.add_note(f"staging cleanup failed: {'; '.join(cleanup_errors)}")
        if (
            recover_incidental_hot_journal
            and isinstance(error, sqlite3.OperationalError)
            and "readonly" in str(error).lower()
            and os.path.exists(f"{src_path}-journal")
        ):
            return _recover_staged_hot_journal(src_path, group, cat, stage_zone, started, stage_free)
        raise SnapshotError(f"{src_path}: {type(error).__name__}: {error}") from error


def sqlite_witness(source: Path | str) -> dict[str, list[int] | None]:
    out: dict[str, list[int] | None] = {}
    for suffix in ("", "-wal"):
        try:
            st = os.stat(f"{source}{suffix}")
            out[suffix or "db"] = [st.st_size, st.st_mtime_ns]
        except FileNotFoundError:
            out[suffix or "db"] = None
    return out


def _drop_staged(paths: list[Path | None], cat: Catalog, zone: Zone) -> None:
    for path in paths:
        if path:
            for leftover in (Path(path), *(Path(f"{path}{s}") for s in SQLITE_SIDECARS)):
                with contextlib.suppress(FileNotFoundError):
                    guarded_delete(leftover, zone, cat)
            with contextlib.suppress(FileNotFoundError):
                os.unlink(Path(f"{path}.maintenance.lock"))


def _stage_packed_db(
    cat: Catalog,
    snap: dict[str, Any],
    group: str,
    stage_zone: Zone,
    entry: dict[str, Any] | None = None,
) -> Path:
    entry = entry if entry is not None else ((snap["receipt"].get("groups") or {}).get(group) or {})
    packed = entry.get("packed") or []
    source = Path(snap["path"]) / f"{group}.sqlite3.gz"
    if packed:
        _verify_packed(Path(snap["path"]), packed)
    need = int(entry.get("bytes") or 0) + int(cat.stage_reserve_bytes)
    usage = os.statvfs(stage_zone.container)
    if usage.f_bavail * usage.f_frsize < need:
        raise NoRoomError(f"unpacking {group} needs {need / 1e9:.1f} GB free in {stage_zone.container}")
    target = stage_zone.container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    try:
        with gzip.open(source, "rb") as src, open(target, "xb") as dst:
            for block in iter(lambda: src.read(16 << 20), b""):
                dst.write(block)
    except BaseException:
        _drop_staged([target], cat, stage_zone)
        raise
    return target


# ---------------------------------------------------------------- execute_approved_delete (§5.7)


@dataclass(frozen=True)
class ResidualDeleteError:
    """One child path an approved delete could not remove this pass."""

    path: str
    error: str


@dataclass
class TreeRemovalTally:
    """Accumulated bottom-up removal counters plus every residual child error (never one error aborts siblings)."""

    files: int = 0
    dirs: int = 0
    bytes: int = 0
    errors: list[ResidualDeleteError] = field(default_factory=list)

    def summary(self, limit: int = 5) -> str | None:
        if not self.errors:
            return None
        head = "; ".join(f"{item.path}: {item.error}" for item in self.errors[:limit])
        more = f" (+{len(self.errors) - limit} more)" if len(self.errors) > limit else ""
        return f"{len(self.errors)} residual error(s): {head}{more}"


def _unlink_tree_by_fd(dir_fd: int, display_path: str, tally: TreeRemovalTally) -> None:
    """Recursively remove directory contents bottom-up via dir_fd + O_NOFOLLOW, isolating per-child OSErrors."""
    try:
        names = os.listdir(dir_fd)
    except OSError as err:
        tally.errors.append(ResidualDeleteError(display_path or ".", f"{type(err).__name__}: {err}"))
        return
    for name in names:
        rel = f"{display_path}/{name}" if display_path else name
        try:
            est = os.lstat(name, dir_fd=dir_fd)
        except FileNotFoundError:
            continue
        except OSError as err:
            tally.errors.append(ResidualDeleteError(rel, f"{type(err).__name__}: {err}"))
            continue
        if stat.S_ISDIR(est.st_mode):
            try:
                child_fd = os.open(
                    name,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=dir_fd,
                )
            except OSError as err:
                tally.errors.append(ResidualDeleteError(rel, f"{type(err).__name__}: {err}"))
                continue
            try:
                cfst = os.fstat(child_fd)
                if (cfst.st_dev, cfst.st_ino) != (est.st_dev, est.st_ino):
                    raise GuardError(f"directory inode swap detected during removal of {name!r}")
                errors_before = len(tally.errors)
                _unlink_tree_by_fd(child_fd, rel, tally)
                if len(tally.errors) > errors_before:
                    # A child is still there; rmdir could only fail with ENOTEMPTY. Keep its explicit error.
                    continue
            finally:
                os.close(child_fd)
            try:
                os.rmdir(name, dir_fd=dir_fd)
                tally.dirs += 1
            except FileNotFoundError:
                continue
            except OSError as err:
                tally.errors.append(ResidualDeleteError(rel, f"{type(err).__name__}: {err}"))
        else:
            is_reg = stat.S_ISREG(est.st_mode)
            is_lnk = stat.S_ISLNK(est.st_mode)
            try:
                os.unlink(name, dir_fd=dir_fd)
            except FileNotFoundError:
                continue
            except OSError as err:
                tally.errors.append(ResidualDeleteError(rel, f"{type(err).__name__}: {err}"))
                continue
            if is_reg and not _is_ignored_sqlite_sidecar(name, est.st_size):
                tally.files += 1
                tally.bytes += est.st_size
            elif is_lnk:
                tally.files += 1


def _remove_pinned_target(
    canonical: str,
    expected_dev: int,
    expected_ino: int,
    expected_type: str,
    home: Path,
    tally: TreeRemovalTally | None = None,
) -> TreeRemovalTally:
    """Perform O_NOFOLLOW + dir_fd + fstat (st_dev, st_ino) pinned removal of one verified target."""
    tally = tally if tally is not None else TreeRemovalTally()
    if canonicalize_path(canonical, home=home) != canonical:
        raise GuardError(f"parent symlink swap detected before removal: {canonical}")
    parent = os.path.dirname(canonical) or "/"
    name = os.path.basename(canonical)
    if not name or name in (".", ".."):
        raise GuardError(f"refusing unsafe basename for {canonical}")
    if os.path.realpath(parent) != parent:
        raise GuardError(f"parent realpath mismatch before removal: {parent}")

    parent_fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        pst = os.lstat(name, dir_fd=parent_fd)
        cur_type = _mode_to_entry_type(pst.st_mode)
        if (pst.st_dev, pst.st_ino, cur_type) != (expected_dev, expected_ino, expected_type):
            raise GuardError(
                f"target inode/type changed right before removal at {canonical}: "
                f"expected ({expected_dev}, {expected_ino}, {expected_type}) "
                f"got ({pst.st_dev}, {pst.st_ino}, {cur_type})"
            )
        if expected_type in ("file", "symlink"):
            size = pst.st_size if expected_type == "file" else 0
            try:
                os.unlink(name, dir_fd=parent_fd)
            except FileNotFoundError:
                return tally
            except OSError as err:
                tally.errors.append(ResidualDeleteError(canonical, f"{type(err).__name__}: {err}"))
                return tally
            tally.files += 1
            tally.bytes += size
            return tally

        # Directory: pin root directory inode via O_NOFOLLOW + O_DIRECTORY + fstat before walking.
        root_fd = os.open(
            name,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
            dir_fd=parent_fd,
        )
        try:
            fst = os.fstat(root_fd)
            if (fst.st_dev, fst.st_ino) != (expected_dev, expected_ino):
                raise GuardError(
                    f"directory root inode mismatch after open at {canonical}: "
                    f"expected ({expected_dev}, {expected_ino}) got ({fst.st_dev}, {fst.st_ino})"
                )
            _unlink_tree_by_fd(root_fd, canonical, tally)
        finally:
            os.close(root_fd)

        if tally.errors:
            # Residual children remain: the root cannot be rmdir'd yet; every error stays explicit.
            return tally

        # Re-check parent realpath + lstat before removing empty root directory.
        if os.path.realpath(parent) != parent:
            raise GuardError(f"parent realpath changed before rmdir: {parent}")
        pst_after = os.lstat(name, dir_fd=parent_fd)
        if (pst_after.st_dev, pst_after.st_ino) != (expected_dev, expected_ino):
            raise GuardError(f"directory root inode changed before rmdir: {canonical}")
        try:
            os.rmdir(name, dir_fd=parent_fd)
        except FileNotFoundError:
            return tally
        except OSError as err:
            tally.errors.append(ResidualDeleteError(canonical, f"{type(err).__name__}: {err}"))
            return tally
        tally.dirs += 1
        return tally
    finally:
        os.close(parent_fd)


# @beacon[
#   id=backup@execute_approved_delete,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Executes an approved DecisionRecord v1 delete strictly outside run.lock: claims targets via pure boolean claim_for_vault (<1 ms decisions.lock, zero timers), verifies witness and live holders, deletes bottom-up via O_NOFOLLOW + dir_fd + fstat inode pinning (zero shell rm) while isolating every child OSError so one stuck file never aborts accessible siblings, records truthful cumulative files/bytes plus residual errors, keeps partially-completed targets unconsumed with caught progress on DecisionTarget for same-approval monotonic resume, prepares strict shrink credits from cumulative totals, writes/mirrors receipt LAST, and finalizes via complete_vault_delete.,
# ]
def execute_approved_delete(
    decision: DecisionRecord,
    cat: Catalog,
    decisions_dir: Path | str | None = None,
    *,
    takeover_shell: bool = False,
) -> DeleteReceipt:
    """Execute an approved delete decision with inode pinning, pure boolean shell exclusion, and receipt LAST (§5.7)."""
    store_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)
    started_at = utc_iso()

    # Step 1 (INSIDE <1 ms decisions.lock): claim eligible targets; pure boolean check on admitted_at.
    claimed_rec = claim_for_vault(decision.decision_id, store_dir, takeover_shell=takeover_shell)
    claimed_set = set(claimed_rec.claimed_paths)
    pending_set = set(claimed_rec.shell_pending_paths)
    was_executing = bool(claimed_rec.was_executing)
    protected = cat.protected_roots()

    # Step 2, 3, 4 (OUTSIDE decisions.lock): verify, remove with O_NOFOLLOW/dir_fd/fstat, prepare shrink credits.
    receipt_targets: list[DeleteReceiptTarget] = []
    prepared_credits: list[ShrinkCredit] = []

    for target in claimed_rec.targets:
        if target.consumed_at is not None:
            continue
        canonical = target.canonical_path
        prior_files = max(0, int(getattr(target, "vault_partial_files", 0) or 0))
        prior_dirs = max(0, int(getattr(target, "vault_partial_dirs", 0) or 0))
        prior_bytes = max(0, int(getattr(target, "vault_partial_bytes", 0) or 0))
        prior_progress = prior_files > 0 or prior_dirs > 0 or prior_bytes > 0
        if canonical in pending_set:
            receipt_targets.append(
                DeleteReceiptTarget(
                    canonical_path=canonical,
                    witness=target.witness,
                    removed_files=prior_files,
                    removed_dirs=prior_dirs,
                    removed_bytes=prior_bytes,
                    post_state="admitted_to_shell_pending",
                    count_source=None,
                    error=(
                        "target is currently admitted to shell; re-run with --takeover-shell "
                        "after confirming no admitted shell command is in flight"
                    ),
                    shrink_credit_ids=(),
                )
            )
            continue
        if canonical not in claimed_set:
            continue

        # Resume is enabled ONLY for this target's own prior progress (claim marked was_executing, a shell
        # admission, or a caught partial vault pass recorded on the DecisionTarget). Never blanket-enabled.
        allow_retry = was_executing or (target.admitted_at is not None) or prior_progress
        vr = verify_target(
            target,
            allow_partial_retry=allow_retry,
            home=cat.home,
            protected_roots=protected,
        )

        if not vr.ok:
            if vr.post_state == "already_absent":
                if was_executing and target.witness is not None:
                    # Resuming a crashed vault delete after final unlink: preserve full witnessed shrink credit.
                    removed_files = target.witness.file_count
                    removed_bytes = target.witness.size_bytes
                    credit_ids = _prepare_credits_for_target(
                        cat, claimed_rec.decision_id, canonical, removed_files, removed_bytes, prepared_credits
                    )
                    receipt_targets.append(
                        DeleteReceiptTarget(
                            canonical_path=canonical,
                            witness=target.witness,
                            removed_files=removed_files,
                            removed_dirs=prior_dirs,
                            removed_bytes=removed_bytes,
                            post_state="deleted",
                            count_source="witness_on_resume",
                            error=None,
                            shrink_credit_ids=tuple(credit_ids),
                        )
                    )
                elif prior_progress:
                    # Our own earlier pass removed these files; the root vanished since. Account it once and
                    # consume under the existing absence terminal rule (never a false zero-count receipt).
                    credit_ids = _prepare_credits_for_target(
                        cat, claimed_rec.decision_id, canonical, prior_files, prior_bytes, prepared_credits
                    )
                    receipt_targets.append(
                        DeleteReceiptTarget(
                            canonical_path=canonical,
                            witness=target.witness,
                            removed_files=prior_files,
                            removed_dirs=prior_dirs,
                            removed_bytes=prior_bytes,
                            post_state="already_absent",
                            count_source="vault_partial_cumulative",
                            error=None,
                            shrink_credit_ids=tuple(credit_ids),
                        )
                    )
                else:
                    receipt_targets.append(
                        DeleteReceiptTarget(
                            canonical_path=canonical,
                            witness=target.witness,
                            removed_files=0,
                            removed_dirs=0,
                            removed_bytes=0,
                            post_state="already_absent",
                            count_source=None,
                            error=None,
                            shrink_credit_ids=(),
                        )
                    )
            else:
                # held_in_use / witness_changed / error: leave bytes untouched; never bounce to manual rm.
                # Any earlier caught progress stays explicit and keeps its one-time credit preparation.
                credit_ids = (
                    _prepare_credits_for_target(
                        cat, claimed_rec.decision_id, canonical, prior_files, prior_bytes, prepared_credits
                    )
                    if prior_progress
                    else []
                )
                receipt_targets.append(
                    DeleteReceiptTarget(
                        canonical_path=canonical,
                        witness=target.witness,
                        removed_files=prior_files,
                        removed_dirs=prior_dirs,
                        removed_bytes=prior_bytes,
                        post_state=vr.post_state,
                        count_source="vault_partial_cumulative" if prior_progress else None,
                        error=vr.reason,
                        shrink_credit_ids=tuple(credit_ids),
                    )
                )
            continue

        assert target.witness is not None
        w = target.witness
        tally = TreeRemovalTally()
        try:
            _remove_pinned_target(canonical, w.st_dev, w.st_ino, w.entry_type, cat.home, tally)
            if os.path.lexists(canonical):
                tally.errors.append(
                    ResidualDeleteError(canonical, "target still exists on disk after removal")
                )
        except (GuardError, OSError) as err:
            post_state = "witness_changed" if isinstance(err, GuardError) and "swap" in str(err).lower() else "error"
            cumulative_files = prior_files + tally.files
            cumulative_bytes = prior_bytes + tally.bytes
            cumulative_dirs = prior_dirs + tally.dirs
            residual = tally.summary()
            credit_ids = (
                _prepare_credits_for_target(
                    cat, claimed_rec.decision_id, canonical, cumulative_files, cumulative_bytes, prepared_credits
                )
                if cumulative_files > 0 or cumulative_bytes > 0
                else []
            )
            receipt_targets.append(
                DeleteReceiptTarget(
                    canonical_path=canonical,
                    witness=w,
                    removed_files=cumulative_files,
                    removed_dirs=cumulative_dirs,
                    removed_bytes=cumulative_bytes,
                    post_state=post_state,
                    count_source=(
                        "vault_partial_cumulative"
                        if cumulative_files > 0 or cumulative_bytes > 0 or cumulative_dirs > 0
                        else None
                    ),
                    error=f"{err}" + (f"; {residual}" if residual else ""),
                    shrink_credit_ids=tuple(credit_ids),
                )
            )
            continue

        cumulative_files = prior_files + tally.files
        cumulative_bytes = prior_bytes + tally.bytes
        cumulative_dirs = prior_dirs + tally.dirs
        if tally.errors:
            # Real progress happened, but residual children remain: report it truthfully, credit exactly it,
            # keep the target unconsumed so the same recorded approval resumes once the obstacle clears.
            credit_ids = (
                _prepare_credits_for_target(
                    cat, claimed_rec.decision_id, canonical, cumulative_files, cumulative_bytes, prepared_credits
                )
                if cumulative_files > 0 or cumulative_bytes > 0
                else []
            )
            receipt_targets.append(
                DeleteReceiptTarget(
                    canonical_path=canonical,
                    witness=w,
                    removed_files=cumulative_files,
                    removed_dirs=cumulative_dirs,
                    removed_bytes=cumulative_bytes,
                    post_state="error",
                    count_source="vault_partial_cumulative" if prior_progress else "exact_walk",
                    error=tally.summary(),
                    shrink_credit_ids=tuple(credit_ids),
                )
            )
            continue

        if was_executing:
            final_files = w.file_count
            final_bytes = w.size_bytes
            count_source = "witness_on_resume"
        elif prior_progress:
            final_files = cumulative_files
            final_bytes = cumulative_bytes
            count_source = "vault_partial_cumulative"
        elif target.admitted_at is not None:
            final_files = w.file_count
            final_bytes = w.size_bytes
            count_source = "witness_on_resume"
        else:
            final_files = tally.files
            final_bytes = tally.bytes
            count_source = "exact_walk"

        credit_ids = _prepare_credits_for_target(
            cat, claimed_rec.decision_id, canonical, final_files, final_bytes, prepared_credits
        )
        receipt_targets.append(
            DeleteReceiptTarget(
                canonical_path=canonical,
                witness=w,
                removed_files=final_files,
                removed_dirs=cumulative_dirs,
                removed_bytes=final_bytes,
                post_state="deleted",
                count_source=count_source,
                error=None,
                shrink_credit_ids=tuple(credit_ids),
            )
        )


    # Step 5 (OUTSIDE decisions.lock): write receipt LAST + best-effort mirror to local_root/receipts/deletes/.
    now_dt = utc_now()
    finished_at = utc_iso(now_dt)
    for idx, cred in enumerate(prepared_credits):
        prepared_credits[idx] = ShrinkCredit(
            credit_id=cred.credit_id,
            decision_id=cred.decision_id,
            group=cred.group,
            source=cred.source,
            canonical_path=cred.canonical_path,
            removed_files=cred.removed_files,
            removed_bytes=cred.removed_bytes,
            recorded_at=finished_at,
            applied_in_snapshot=None,
        )

    receipt = DeleteReceipt(
        schema_version=1,
        receipt_id=_new_id("dr", now_dt),
        decision_id=claimed_rec.decision_id,
        decision_sha256=claimed_rec.decision_sha256,
        authorized_by=claimed_rec.authorized_by,
        executor="backup.vault",
        started_at=started_at,
        finished_at=finished_at,
        targets=tuple(receipt_targets),
    )
    write_delete_receipt(receipt, store_dir, mirror_root=cat.local_root)

    # Step 6 (INSIDE <1 ms decisions.lock): persist credits, stamp consumed_at, move active/ -> consumed/.
    if claimed_set:
        complete_vault_delete(
            claimed_rec.decision_id,
            receipt,
            store_dir,
            shrink_credits=prepared_credits,
        )

    return receipt


def _prepare_credits_for_target(
    cat: Catalog,
    decision_id: str,
    canonical: str,
    removed_files: int,
    removed_bytes: int,
    out: list[ShrinkCredit],
) -> list[str]:
    if removed_files <= 0 and removed_bytes <= 0:
        return []
    now_dt = utc_now()
    now_iso = utc_iso(now_dt)
    ids: list[str] = []
    for grp, src in matching_strict_sources(cat, canonical):
        cid = _new_id("sc", now_dt)
        out.append(
            ShrinkCredit(
                credit_id=cid,
                decision_id=decision_id,
                group=grp,
                source=src,
                canonical_path=canonical,
                removed_files=removed_files,
                removed_bytes=removed_bytes,
                recorded_at=now_iso,
                applied_in_snapshot=None,
            )
        )
        ids.append(cid)
    return ids


# ---------------------------------------------------------------- init_vaults


def _write_marker(folder: Path, marker_id: str) -> None:
    write_json_atomic(
        folder / MARKER,
        {
            "id": marker_id,
            "tool": "oc-backup (opencode-companion scripts/backup/)",
            "created_at": iso(utc_now()),
            "note": (
                "This folder belongs to the WSL backup. Its tool deletes only its own snapshot folders "
                "inside it, and only while this marker is here. Plan [ap:UT4IK9]."
            ),
        },
    )


def _init_snapshot_root(cat: Catalog, root: Path, marker_id: str) -> Path:
    if not root.is_dir():
        root.mkdir()
    marker = root / MARKER
    if not marker.exists():
        if any(root.iterdir()):
            raise GuardError(f"{root} is not empty and has no marker: is it the right folder? Nothing written.")
        _write_marker(root, marker_id)
    checked = check_root(root, marker_id, cat)
    for sub in ("snapshots", ".tmp"):
        (checked / sub).mkdir(exist_ok=True)
    return checked


def _init_library(cat: Catalog, local_root: Path, *, now: datetime | None = None) -> Path:
    assert cat.library_root is not None
    lib = cat.library_root
    if not lib.parent.is_dir():
        raise GuardError(f"{lib.parent} is missing: the Library root is not created (wrong disk?)")
    if not lib.is_dir():
        lib.mkdir()
    if not (lib / MARKER).exists():
        if any(lib.iterdir()):
            raise GuardError(f"{lib} is not empty and has no marker: is it the right folder? Nothing written.")
        refuse_in_syncback_window(now)
        stage_dir = local_root / LIBRARY_STAGE
        stage_dir.mkdir(exist_ok=True)
        part = stage_dir / f".library-marker-{os.getpid()}.json"
        _write_marker(stage_dir, LIBRARY_ID)
        os.rename(stage_dir / MARKER, part)
        if os.path.lexists(lib / MARKER):
            raise GuardError(f"{lib / MARKER} appeared meanwhile: nothing overwritten")
        os.rename(part, lib / MARKER)
    checked = check_root(lib, LIBRARY_ID, cat)
    for sub in LIBRARY_FOLDERS:
        (checked / sub).mkdir(exist_ok=True)
    return checked


def init_vaults(cat: Catalog, sudo_port: SudoReadPort | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    """Prepare marked backup roots, staging folders, receipts/deletes mirror, and decisions dir (idempotent)."""
    root = _init_snapshot_root(cat, cat.local_root, LOCAL_ID)
    for sub in ("receipts", "receipts/deletes", LIBRARY_STAGE):
        (root / sub).mkdir(parents=True, exist_ok=True)
    state = cat.state_dir
    for folder in (state, state / "stage", state / "last-good"):
        if folder.is_dir():
            continue
        try:
            folder.mkdir(mode=0o700)
        except PermissionError:
            port = sudo_port if sudo_port is not None else DefaultSudoReadPort()
            if hasattr(port, "run_sudo") and callable(port.run_sudo):
                port.run_sudo("install", "-d", "-o", cat.user, "-g", cat.user, "-m", "0700", str(folder))
            else:
                DefaultSudoReadPort().run_sudo("install", "-d", "-o", cat.user, "-g", cat.user, "-m", "0700", str(folder))
    stage = cat.stage_dir()
    if not (stage / MARKER).exists():
        _write_marker(stage, STAGE_ID)
    checked_stage = check_root(stage, STAGE_ID, cat)
    lib = _init_library(cat, root, now=now) if cat.library_root is not None else None
    k_asset = cat.groups.get("K")
    second_raw = k_asset.raw.get("second_root") if k_asset is not None else None
    second = _init_snapshot_root(cat, git_path(cat, second_raw), GIT_SECOND_ID) if second_raw else None
    _decisions._ensure_store_dirs(cat.decisions_dir)
    return {
        "local_root": str(root),
        "stage_dir": str(checked_stage),
        "library_root": str(lib) if lib is not None else None,
        "git_second_root": str(second) if second is not None else None,
        "decisions_dir": str(cat.decisions_dir),
    }


# ---------------------------------------------------------------- restore (side folder & in-place)


def _git_external_object_pointer(rel: str) -> bool:
    return rel in ("git/objects/info/alternates", "git/objects/info/http-alternates") or (
        rel.startswith("git/objects/pack/") and rel.endswith(".promisor")
    )


def _unpack_git_archive(path: Path, dest: Path, *, check_only: bool = False) -> tuple[dict[str, Any], dict[str, int]]:
    def filter_member(member: tarfile.TarInfo, target: str) -> tarfile.TarInfo:
        return (
            tarfile.tar_filter if member.name.startswith("changes/") and member.issym() else tarfile.data_filter
        )(member, target)

    counts = {"files": 0, "raw_bytes": 0}
    with gzip.open(path, "rb") as gz:
        with tarfile.open(fileobj=gz, mode="r|") as tar:
            def selected() -> Iterator[tarfile.TarInfo]:
                for member in tar:
                    if member.isfile():
                        counts["files"] += 1
                        counts["raw_bytes"] += member.size
                    if check_only and (member.name.startswith("changes/") or _git_external_object_pointer(member.name)):
                        continue
                    yield member

            tar.extractall(dest, members=selected(), filter=filter_member)
        for _ in iter(lambda: gz.read(1 << 20), b""):
            pass
    try:
        manifest = read_json(dest / "index.json")
    except (OSError, ValueError) as err:
        raise SnapshotError(f"{path.name}: its Git index.json is missing or unreadable: {err}") from err
    if not isinstance(manifest, dict) or not isinstance(manifest.get("worktrees"), list) or not (dest / "git").is_dir():
        raise SnapshotError(f"{path.name}: its Git store or worktree inventory is missing")
    return manifest, counts


def _drop_torn_last_lines(folder: Path) -> list[list[Any]]:
    dropped: list[list[Any]] = []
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


# @beacon[
#   id=backup@restore_git_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Restores verified Git recovery capsules from one snapshot without substituting older versions for missed repositories and without writing to any original checkout.,
# ]
def restore_git_group(
    folder: Path,
    entry: dict[str, Any],
    dest: Path,
    repository: str | None = None,
) -> dict[str, Any]:
    """Recover selected Git archives without substituting an older version for a missed source."""
    repos = entry["repositories"]
    selected = list(repos)
    if repository:
        sources = repos.keys() | entry.get("missed_repositories", {}).keys()
        selected = [r for r in sources if r == repository or Path(r).name == repository]
        if len(selected) != 1:
            raise SnapshotError(f"{repository!r} is absent or ambiguous: use the original absolute repository path")
        if selected[0] not in repos:
            raise SnapshotError(
                f"{repository!r} missed {folder.name}; select its last good snapshot from backup status"
            )
    copies = {p["file"]: p for p in entry["packed"]}
    restored: dict[str, Any] = {}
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


def _check_snapshot_receipt_schema(receipt: Any, snapshot: str) -> None:
    """Accept a v2 receipt with no `schema` (historical) or `backup-snapshot/1`; refuse any other value."""
    if not isinstance(receipt, dict):
        return
    schema = receipt.get("schema")
    if schema is not None and schema != "backup-snapshot/1":
        raise SnapshotError(f"{snapshot}: unsupported backup snapshot schema {schema!r}")


# @beacon[
#   id=backup@restore_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Side-folder restore for any v1 or v2 group (trees, delta trees C/S with base+manifest, SQLite B/D/E/F/M/N with quick_check, nodes G, Git K with optional --repo/--second-disk); selects only a clean receipt (status ok, no missing_required, holder included), verifies checksums and refuses existing or inside-vault destinations.,
# ]
def restore_group(
    cat: Catalog,
    group: str,
    snapshot: str,
    to: Path | str,
    *,
    repository: str | None = None,
    second_disk: bool = False,
) -> dict[str, Any]:
    """Unpack one group's copy from snapshot into a new side folder (v1+v2 compatible)."""
    if group != "K" and (repository or second_disk):
        raise GuardError("--repo and --second-disk apply only to group K")
    root = git_second_root(cat) if second_disk else check_root(cat.local_root, LOCAL_ID, cat)
    if root is None:
        raise GuardError("group K has no configured second disk")
    if not to or not os.path.isabs(str(to)):
        raise GuardError("--to must be an absolute path")
    dest = Path(to)
    if dest.exists() or dest.is_symlink():
        raise GuardError(f"{dest} already exists: a restore only writes into a new folder")
    real_parent = Path(os.path.realpath(str(dest.parent)))
    for forbidden in (root, cat.local_root.resolve(), cat.state_dir.resolve()):
        if real_parent == forbidden or forbidden in real_parent.parents:
            raise GuardError(f"{dest} is inside the backup's own tree")
    snap_path = root / "snapshots" / snapshot
    receipt_path = snap_path / "receipt.json"
    if not SNAPSHOT_RE.fullmatch(snapshot) or not receipt_path.exists():
        raise GuardError(f"no readable snapshot {snapshot}")
    receipt = read_json(receipt_path)
    if not isinstance(receipt, dict):
        raise GuardError(f"no readable snapshot {snapshot}")
    _check_snapshot_receipt_schema(receipt, snapshot)
    result = (receipt.get("groups") or {}).get(group)
    asset = cat.groups.get(group)
    if not is_clean_group_receipt(result) or asset is None:
        raise SnapshotError(f"{snapshot} holds no good copy of group {group}")
    if result.get("mode") == "unchanged" and result.get("copy_in"):
        return restore_group(cat, group, result["copy_in"], to)
    dest.mkdir(parents=True)
    out: dict[str, Any] = {"group": group, "snapshot": snapshot, "to": str(dest)}
    if asset.kind == "git":
        out["repositories"] = restore_git_group(snap_path, result, dest, repository)
        if result.get("missed_repositories"):
            out["missed_repositories"] = sorted(result["missed_repositories"])
        return out
    if asset.kind == "nodes":
        _verify_packed(snap_path, result.get("packed"))
        target = dest / (result.get("source_name") or "nodes_export_snapshot.json")
        with gzip.open(snap_path / result["packed"][0]["file"], "rb") as packed, open(target, "xb") as handle:
            for block in iter(lambda: packed.read(1 << 20), b""):
                handle.write(block)
        json.loads(target.read_bytes())
        out.update(path=str(target), bytes=target.stat().st_size, parses=True)
        return out
    if asset.kind == "sqlite":
        holder = result.get("held_in") or snapshot
        holder_path = root / "snapshots" / holder
        held = read_json(holder_path / "receipt.json")
        if not isinstance(held, dict):
            raise SnapshotError(f"{holder}: snapshot receipt is not a JSON object")
        _check_snapshot_receipt_schema(held, holder)
        held_group = (held.get("groups") or {}).get(group)
        if not is_clean_group_receipt(held_group):
            raise SnapshotError(f"{holder} holds no good copy of group {group}")
        packed = held_group.get("packed")
        _verify_packed(holder_path, packed)
        rel_src = asset.sources[0] if asset.sources else str(asset.raw.get("source") or f"{group}.sqlite3")
        target = dest / rel_src
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(holder_path / f"{group}.sqlite3.gz", "rb") as packed_db, open(target, "xb") as handle:
            for block in iter(lambda: packed_db.read(1 << 20), b""):
                handle.write(block)
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)) as db:
            out["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        out.update(path=str(target), from_snapshot=holder)
        return out

    _verify_packed(snap_path, result.get("packed"))
    sources: list[tuple[Path, list[dict[str, Any]], set[str] | None]] = [(snap_path, result.get("packed") or [], None)]
    if result.get("mode") == "delta":
        manifest = _load_manifest(snap_path, group)
        base_name = result.get("base")
        base_path = root / "snapshots" / str(base_name)
        base_receipt = read_json(base_path / "receipt.json")
        if not isinstance(base_receipt, dict):
            raise SnapshotError(f"{base_name}: delta base receipt is not a JSON object")
        base_packed = ((base_receipt.get("groups") or {}).get(group) or {}).get("packed") or []
        _verify_packed(base_path, base_packed)
        from_base = {rel for rel, item in manifest["files"].items() if item[2] == base_name}
        sources.insert(0, (base_path, base_packed, from_base))

    def owner_can_enter(member: tarfile.TarInfo, path: str) -> tarfile.TarInfo:
        member = tarfile.tar_filter(member, path)
        return member.replace(mode=member.mode | 0o700, deep=False) if member.isdir() else member

    written = [0]

    def chosen(tar: tarfile.TarFile, wanted: set[str] | None) -> Iterator[tarfile.TarInfo]:
        for member in tar:
            if wanted is None or member.isdir() or (member.isfile() and member.name in wanted):
                written[0] += int(member.isfile())
                yield member

    for folder, packed_list, wanted in sources:
        for item in packed_list:
            with tarfile.open(folder / item["file"], "r:gz") as tar:
                tar.extractall(dest, members=chosen(tar, wanted), filter=owner_can_enter)
    out["files"] = written[0]
    out["torn_lines_dropped"] = _drop_torn_last_lines(dest)
    return out


def restore_side(
    cat: Catalog,
    group: str,
    snapshot: str,
    to: Path | str,
    *,
    repository: str | None = None,
    second_disk: bool = False,
) -> dict[str, Any]:
    """Side-folder restore entry point (§5.1 public signature)."""
    return restore_group(cat, group, snapshot, to, repository=repository, second_disk=second_disk)


# ---------------------------------------------------------------- owner_running & restore_in_place


def _unit_active(unit: str, user: bool = False) -> bool | None:
    try:
        done = subprocess.run(
            ["systemctl", *(["--user"] if user else []), "is-active", unit],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    state = done.stdout.strip()
    if state in ("active", "activating", "reloading", "deactivating"):
        return True
    if state == "unknown" or not state:
        return None
    if state in ("inactive", "failed"):
        return False
    return None


def _port_open(port: int) -> bool:
    """Return True if 127.0.0.1:port accepts, False ONLY on ECONNREFUSED, OsProbeUnknown on any other OSError."""
    try:
        with socket.create_connection(("127.0.0.1", int(port))):
            return True
    except ConnectionRefusedError:
        return False
    except OSError as err:
        if err.errno == errno.ECONNREFUSED:
            return False
        raise os_probes.OsProbeUnknown(f"port 127.0.0.1:{port} probe failed: {err}") from err


# @beacon[
#   id=backup@owner_running,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Fail-closed read-only owner checks before in-place restore: each restore.units manager comes from oc_tripwire.load_unit_registry; undeclared or unreadable is not known; user_units is not read. Keeps system and user checks and refuses on open /proc fds, hidden_count > 0, OsProbeUnknown from fd/lock/port probes, missing unit_states entries, unknown/empty active_state, or _unit_active returning None.,
# ]
def owner_running(
    cat: Catalog,
    group: str,
    target: Path,
    *,
    systemd_port: Any = None,
    proc_root: Path | None = None,
    proc_locks_path: Path | None = None,
) -> list[str]:
    """Check database owners fail-closed, reading unit managers only through load_unit_registry."""
    asset = cat.groups[group]
    rules = asset.restore or {}
    reasons: list[str] = []
    try:
        scan = os_probes.scan_proc_fds(
            [target, *(f"{target}{s}" for s in SQLITE_SIDECARS)],
            match_descendants=False,
            include_comm=True,
            proc_root=proc_root,
        )
    except os_probes.OsProbeUnknown as err:
        reasons.append(f"cannot inspect /proc fds for {target.name}: {err}")
    else:
        if scan.hidden_count > 0:
            noun = "directory" if scan.hidden_count == 1 else "directories"
            reasons.append(f"cannot inspect {scan.hidden_count} hidden /proc fd {noun} (not known)")
        for holder in scan.holders[:5]:
            reasons.append(f"{holder.comm} (pid {holder.pid}) holds {Path(holder.target).name} open")
    for port in rules.get("ports") or []:
        try:
            if _port_open(int(port)):
                reasons.append(f"something answers on 127.0.0.1:{port}")
        except os_probes.OsProbeUnknown as err:
            reasons.append(f"cannot tell whether 127.0.0.1:{port} is open: {err}")
    units = rules.get("units") or []
    if units:
        import oc_tripwire

        try:
            registry = oc_tripwire.load_unit_registry()
        except Exception as err:
            reasons.extend(f"cannot tell whether {unit} runs (unit registry not known: {err})" for unit in units)
        else:
            for unit in units:
                row = next((r for r in registry if r.get("unit") == unit or r.get("timer") == unit), None)
                if row is None:
                    reasons.append(f"cannot tell whether {unit} runs (unit is not declared: not known)")
                    continue
                user = row["manager"] == "user"
                if not user and systemd_port is not None:
                    try:
                        states = systemd_port.unit_states([unit])
                    except (OSError, RuntimeError, subprocess.SubprocessError) as err:
                        reasons.append(f"cannot tell whether {unit} runs (not known: {err})")
                        continue
                    port_err = getattr(systemd_port, "last_error", None)
                    if port_err:
                        reasons.append(f"cannot tell whether {unit} runs (not known: {port_err})")
                        continue
                    us = states.get(unit) if isinstance(states, dict) else None
                    if us is None:
                        reasons.append(f"cannot tell whether {unit} runs (missing unit_states entry: not known)")
                    elif not us.active_state or us.active_state == "unknown":
                        reasons.append(f"cannot tell whether {unit} runs (active_state={us.active_state!r}: not known)")
                    elif us.active_state in ("active", "activating", "reloading", "deactivating"):
                        reasons.append(f"{unit} is active")
                else:
                    active = _unit_active(unit, user)
                    if active is None:
                        reasons.append(
                            f"cannot tell whether {unit} runs (not known; systemctl{' --user' if user else ''} did not answer or returned unknown)"
                        )
                    elif active:
                        reasons.append(f"{unit} is active")
    for lock in rules.get("locks") or []:
        try:
            if os_probes.lock_held(cat.home / lock, proc_locks_path=proc_locks_path):
                reasons.append(f"{Path(lock).name} is held")
        except os_probes.OsProbeUnknown as err:
            reasons.append(f"cannot tell whether {Path(lock).name} is held: {err}")
    return reasons


def _describe_existing_restore_record(record_path: Path) -> str:
    try:
        data = read_json(record_path)
    except (OSError, ValueError) as err:
        return f"unreadable ({type(err).__name__}: {err})"
    if not isinstance(data, dict):
        return f"unreadable (expected JSON object, got {type(data).__name__})"
    parts: list[str] = []
    if data.get("restore_id"):
        parts.append(f"restore_id={data['restore_id']}")
    if data.get("staged"):
        parts.append(f"staged={data['staged']}")
    moves = data.get("moves")
    if isinstance(moves, list) and moves:
        formatted = []
        for entry in moves:
            if isinstance(entry, dict):
                formatted.append(f"{entry.get('src')} -> {entry.get('aside')}")
            else:
                formatted.append(str(entry))
        parts.append(f"moves=[{', '.join(formatted)}]")
    return "; ".join(parts) if parts else "no files listed"


# @beacon[
#   id=backup@restore_in_place,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=U8-P9 in-place database restore: stages clean receipt copy, runs pre-restore quick_check, for Group N opens staged through Store.open(staged, create=False) and commits messages.mark_restored(tx) + wal_checkpoint(TRUNCATE) + journal_mode=DELETE + quick_check + chmod + fsync, then holds exclusive non-blocking <target>.maintenance.lock through final owner_running check, <target>.restore.json refusal/write, main-first aside moves, os.replace(staged, target), post-replace quick_check, and record deletion; Group N writes no restore marker while Group P keeps its configured restore_marker.,
# ]
def restore_in_place(
    cat: Catalog,
    group: str,
    snapshot: str,
    *,
    systemd_port: Any = None,
    now: datetime | None = None,
    proc_root: Path | None = None,
    proc_locks_path: Path | None = None,
    store_opener: Any = None,
    mark_restored_fn: Any = None,
) -> dict[str, Any]:
    """Put an in-place-enabled SQLite database group back at its live path under U8-P9 plain publication."""
    asset = cat.groups.get(group)
    if asset is None or asset.kind != "sqlite":
        allowed = sorted(
            g for g, a in cat.groups.items()
            if a.kind == "sqlite" and (a.raw.get("restore") or {}).get("in_place_enabled")
        )
        raise GuardError(
            f"--in-place puts a database group back ( {', '.join(allowed) or 'none'} ); "
            f"restore {group} into a side folder with --to"
        )
    rules = asset.restore or {}
    if rules.get("in_place_enabled") is False:
        raise GuardError(
            f"in_place_disabled: restore {group} --in-place is disabled in config/backup.json; "
            f"use `oc.sh backup restore {group} --from {snapshot} --to <side_dir>` for non-invasive inspection"
        )

    rel_src = asset.sources[0] if asset.sources else str(asset.raw.get("source"))
    target = cat.home / rel_src
    stop = rules.get("stop") or "its program"

    def refuse_if_running() -> None:
        running = owner_running(
            cat,
            group,
            target,
            systemd_port=systemd_port,
            proc_root=proc_root,
            proc_locks_path=proc_locks_path,
        )
        if running:
            raise GuardError(
                f"owner_running: {group} is in use: {'; '.join(running)}. Stop {stop} first, then run this again; "
                "nothing was moved."
            )

    refuse_if_running()
    root = check_root(cat.local_root, LOCAL_ID, cat)
    stage = zones(cat)["stage"]
    snap_receipt_path = root / "snapshots" / snapshot / "receipt.json"
    receipt = read_json(snap_receipt_path) if (SNAPSHOT_RE.fullmatch(snapshot) and snap_receipt_path.exists()) else None
    _check_snapshot_receipt_schema(receipt, snapshot)
    result = ((receipt or {}).get("groups") or {}).get(group)
    if not is_clean_group_receipt(result):
        raise SnapshotError(f"{snapshot} holds no good copy of group {group}")
    holder = result.get("held_in") or snapshot
    held_receipt_path = root / "snapshots" / holder / "receipt.json"
    held_receipt = read_json(held_receipt_path) if held_receipt_path.exists() else None
    _check_snapshot_receipt_schema(held_receipt, holder)
    held = (((held_receipt or {}).get("groups") or {}).get(group)) or {}
    if not is_clean_group_receipt(held):
        raise SnapshotError(f"{holder} holds no good copy of group {group} (its copy lives there)")

    restored_dt = now or utc_now()
    stamp = restored_dt.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    restore_id = f"{stamp}-{secrets.token_hex(4)}"
    if target.parent.exists() and os.stat(stage.container).st_dev != os.stat(target.parent).st_dev:
        raise GuardError(f"{stage.container} and {target.parent} are on different disks: restore into a side folder")

    staged = _stage_packed_db(cat, {"path": root / "snapshots" / holder, "receipt": None}, group, stage, entry=held)
    out: dict[str, Any] = {
        "group": group,
        "snapshot": snapshot,
        "from_snapshot": holder,
        "restore_id": restore_id,
        "path": str(target),
        "moved_aside": {},
    }
    moved_aside_marker: dict[str, str] = {}
    suffix_to_marker_key = {"": "db", "-wal": "wal", "-shm": "shm", "-journal": "journal"}
    record_path = target.with_name(f"{target.name}.restore.json")
    lock_path = target.with_name(f"{target.name}.maintenance.lock")

    try:
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)) as db:
            out["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
        if out["quick_check"] != "ok":
            raise SnapshotError(f"quick_check on the copy says {out['quick_check']!r}: nothing was moved")

        if group == "N":
            if store_opener is None:
                from engine.store import Store as EngineStore

                opener = EngineStore.open
            else:
                opener = store_opener
            if mark_restored_fn is None:
                from engine.state import messages as engine_messages

                mark_fn = engine_messages.mark_restored
            else:
                mark_fn = mark_restored_fn
            staged_store = opener(staged, create=False)
            try:
                with staged_store.write("state") as tx:
                    out["marked_restored"] = int(mark_fn(tx, now=restored_dt.timestamp()))
                with staged_store._held():
                    cp_rows = staged_store._run("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
                    if not cp_rows or int(cp_rows[0][0]) != 0:
                        raise SnapshotError(
                            f"wal_checkpoint(TRUNCATE) on staged {staged} did not finish cleanly: {cp_rows!r}"
                        )
                    jm_row = staged_store._run("PRAGMA journal_mode=DELETE").fetchone()
                    if not jm_row or str(jm_row[0]).lower() != "delete":
                        raise SnapshotError(
                            f"journal_mode=DELETE on staged {staged} returned {jm_row!r}"
                        )
            finally:
                staged_store.close()
            with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)) as db:
                out["quick_check"] = db.execute("PRAGMA quick_check").fetchone()[0]
            if out["quick_check"] != "ok":
                raise SnapshotError(
                    f"quick_check after mark_restored on staged {staged} says {out['quick_check']!r}: nothing was moved"
                )

        mode = os.stat(target).st_mode & 0o777 if target.exists() else 0o600
        os.chmod(staged, mode)
        _fsync_file(staged)

        target.parent.mkdir(parents=True, exist_ok=True)
        if os.stat(stage.container).st_dev != os.stat(target.parent).st_dev:
            raise GuardError(f"{stage.container} and {target.parent} are on different disks: restore into a side folder")

        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        locked = False
        try:
            os.fchmod(lock_fd, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
            except OSError as err:
                if err.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise GuardError(
                        f"store_maintenance: {lock_path.name} is held by another opener or restore"
                    ) from err
                raise

            refuse_if_running()

            if os.path.lexists(record_path):
                details = _describe_existing_restore_record(record_path)
                raise GuardError(
                    f"restore_in_progress: {record_path} exists ({details}); nothing was moved"
                )

            move_plan: list[tuple[Path, Path, str]] = []
            for suffix in ("", *SQLITE_SIDECARS):
                current = Path(f"{target}{suffix}")
                if os.path.lexists(current):
                    aside_path = target.with_name(f"{current.name}.before-restore-{restore_id}")
                    if os.path.lexists(aside_path):
                        raise GuardError(
                            f"{aside_path.name} already exists: nothing was moved (try again in a second)"
                        )
                    move_plan.append((current, aside_path, suffix))

            record_payload = {
                "schema": "backup-restore-record/1",
                "restore_id": restore_id,
                "group": group,
                "snapshot": snapshot,
                "target": str(target),
                "staged": str(staged),
                "moves": [{"src": str(src), "aside": str(dst)} for src, dst, _ in move_plan],
            }
            write_json_atomic(record_path, record_payload, mode=0o600)
            _fsync_dir(target.parent)

            # Group N writes NO restore marker; Group P keeps its configured restore_marker (15-s15:116).
            marker_rel = None if group == "N" else rules.get("restore_marker")
            marker_path: Path | None = None
            marker_payload: dict[str, Any] | None = None
            if isinstance(marker_rel, str) and marker_rel.strip():
                marker_path = Path(marker_rel) if os.path.isabs(marker_rel) else (cat.home / marker_rel)
                marker_payload = {
                    "schema": "engine-restore-marker/1",
                    "schema_version": 1,
                    "group": group,
                    "snapshot": snapshot,
                    "restored_at": iso(restored_dt),
                    "engine_db": str(target),
                    "moved_aside": {},
                    "consumed_at": None,
                    "phase": "linking",
                }
                write_json_atomic(marker_path, marker_payload, mode=0o600)
                _fsync_dir(marker_path.parent)

            for current, aside_path, suffix in move_plan:
                if os.path.lexists(aside_path):
                    raise GuardError(
                        f"{aside_path.name} appeared meanwhile: stopped; already moved aside: {out['moved_aside']}"
                    )
                os.rename(current, aside_path)
                out["moved_aside"][current.name] = aside_path.name
                moved_aside_marker[suffix_to_marker_key[suffix]] = str(aside_path)

            left = [f"{target.name}{s}" for s in ("", *SQLITE_SIDECARS) if os.path.lexists(f"{target}{s}")]
            if left:
                raise GuardError(
                    f"{', '.join(left)} appeared beside the database meanwhile (is {stop} starting?): the "
                    f"current files are moved aside as {out['moved_aside']}; nothing went in"
                )

            os.replace(staged, target)
            _fsync_dir(target.parent)

            with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(target))}?mode=ro", uri=True)) as db:
                out["quick_check_in_place"] = db.execute("PRAGMA quick_check").fetchone()[0]
            if out["quick_check_in_place"] != "ok":
                raise SnapshotError(
                    f"post-replace quick_check on {target} says {out['quick_check_in_place']!r}; "
                    f"{record_path} left on disk"
                )

            os.unlink(record_path)
            _fsync_dir(target.parent)

            if marker_path is not None and marker_payload is not None:
                linked_payload = {**marker_payload, "moved_aside": moved_aside_marker, "phase": "linked"}
                write_json_atomic(marker_path, linked_payload, mode=0o600)
                _fsync_dir(marker_path.parent)
                out["restore_marker"] = str(marker_path)
        finally:
            try:
                if locked:
                    fcntl.flock(lock_fd, fcntl.LOCK_UN)
            finally:
                os.close(lock_fd)
    finally:
        _drop_staged([staged], cat, stage)
        if group == "N":
            with contextlib.suppress(FileNotFoundError):
                os.unlink(stage.container / "state.wake")

    out["beside"] = [f"{target.name}{s}" for s in SQLITE_SIDECARS if os.path.lexists(f"{target}{s}")]
    out["start_again"] = rules.get("start") or f"start {stop.split(' (')[0]} again"
    return out
