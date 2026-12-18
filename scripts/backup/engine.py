"""Backup execution engine: tiered runs, Library, verify, unconditional thinning, unaccounted scan, and units.

Implements MasterSpec [ap:K22O85] §5.1, §5.5, §5.6, §5.7, §5.8, and §6.5 (C5-C9, C11, C16-C19):
- Single-flight `run.lock` with strict lock order `run.lock -> decisions.lock`.
- `reconcile_admitted` before shrink checks + unmirrored delete-receipt sync to `receipts/deletes/`.
- Isolated per-asset capture with glob source expansion, private-staged incidental SQLite hot-journal
  recovery (ZERO writes to source), and zero 256 MB inline-SQLite cap cliff.
- Scoped `shrink_alarms` with `catalog_fingerprint` one-shot `baseline_reset` and unified §5.5
  incremental high-water `shrink-credits.json` consumption (committed strictly after publish).
- Unconditional per-domain `plan_thinning` + universal Last-Good Pin (zero global thinning freeze).
- `scan_unaccounted` persisting `unaccounted-seen.json` and elevating persistent `consecutive >= 2`
  cataloged `DegradedItem` notices into `health.json.unaccounted[]` (`source_kind: "degraded_capture"`).
- Dynamic systemd unit discovery (`scripts/systemd/wsl-backup-*.{service,timer}`).
"""
from __future__ import annotations

import contextlib
import copy
import fnmatch
import glob
import gzip
import hashlib
import io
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
import tomllib
import urllib.parse
import zlib
from collections.abc import Mapping
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import nexus_adapter

from . import catalog as _catalog
from . import decisions as _decisions
from . import health as _health
from . import vault as _vault
from .catalog import (
    Asset,
    Catalog,
    _excluded,
    asset_admits_member,
    assets_for_tier,
    catalog_fingerprint,
    classify_watched_entry,
    is_clean_group_receipt,
    scope_admits_member,
)
from .decisions import (
    GLOB_CHARS,
    VALID_EXECUTORS,
    DeleteReceipt,
    GuardError,
    ShrinkCreditDelta,
    canonicalize_path,
    check_live_holders,
    capture_witness,
    consume_shrink_credits,
    load_active,
    reconcile_admitted,
    resolve_decisions_dir,
    utc_iso,
)
from .health import (
    DEGRADED_NOTICE_CODES,
    ESCALATING_DEGRADED_CODES,
    DefaultSystemdPort,
    ItemNotice,
    SystemdPort,
    _git_last_good,
    _library_sets,
    _mb,
    _tool_commit,
    evaluate_health,
    is_retired_group,
    latch_domain_alarms,
    load_alarms,
    publish_health,
    reconcile_alarms,
    record_run,
)
from .vault import (
    EXIT_ALARM,
    EXIT_FAILED,
    EXPORT_FILE_RE,
    GIT_PACK_RE,
    GIT_SECOND_ID,
    GIT_STAGE_RE,
    LADDER_TIERS,
    LIBRARY_DAILY_RE,
    LIBRARY_FOLDERS,
    LIBRARY_ID,
    LIBRARY_MEMORY_RE,
    LIBRARY_REPOSITORY_RE,
    LIBRARY_STAGE,
    LIBRARY_WEEKLY_RE,
    LOCAL_ID,
    MARKER,
    SNAPSHOT_RE,
    SQLITE_MAGIC,
    SQLITE_SIDECARS,
    STAGE_FILE_RE,
    STAGE_ID,
    STAMP,
    ClockPort,
    DefaultClockPort,
    DefaultLibrarySettingsPort,
    DefaultSudoReadPort,
    LibrarySettingsPort,
    NoRoomError,
    SnapshotError,
    SudoReadPort,
    SyncBackWindowError,
    Zone,
    _copy_file,
    _drop_staged,
    _gzip_bytes,
    _load_manifest,
    _publish_snapshot,
    _stage_packed_db,
    _unpack_git_archive,
    _verify_packed,
    check_root,
    execute_approved_delete,
    git_path,
    git_second_root,
    group_root,
    guarded_delete,
    gzip_file,
    iso,
    list_snapshots,
    parse_stamp,
    read_json,
    refuse_in_syncback_window,
    run_lock,
    sha256_file,
    snapshot_zones,
    sqlite_snapshot,
    sqlite_witness,
    utc_now,
    windows_to_wsl,
    write_json_atomic,
    write_json_new,
    zones,
)

HERE = Path(__file__).resolve().parents[1]
UNIT_SOURCE_DIR = HERE / "systemd"
UNIT_DIR = Path("/etc/systemd/system")
DEFAULT_OWNERSHIP_CONFIG = HERE.parent / "config" / "field_ownership.toml"
BACKUP_DUE_ACT = "backup_deadline"
LIBRARY_DUE_KEY_BY_KIND: dict[str, str] = {
    "daily": "library-daily",
    "memory": "library-memory",
    "repository": "library-repository",
    "host": "library-weekly-host",
    "transcripts": "library-weekly-transcripts",
}
LIBRARY_DUE_KEY_ORDER: tuple[str, ...] = (
    "library-daily",
    "library-memory",
    "library-repository",
    "library-weekly-host",
    "library-weekly-transcripts",
)
VERIFY_JSON_MAX = 256 << 20

SECRET_KEY_RE = re.compile(
    r"(?i)(token|secret|password|passwd|api_?key|apikey|private_?key|login|controlkey|"
    r"runtimekey|authorization|cookie|^access$|^refresh$|^key$)$"
)
TEXT_SECRET_RE = re.compile(
    rb"(?im)^[ \t]*[\w.-]*(?:token|secret|password|api_?key)[ \t]*[:=][ \t]*['\"]?([^\s'\"]{16,})"
)
PEM_RE = re.compile(rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(.*?)-----END", re.S)
PLACEHOLDER_RE = re.compile(
    rb"\$\{|\{env:|\{file:|(?i:your[-_ ]|example|placeholder|changeme)|<[A-Za-z_ -]{3,}>"
    rb"|^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$"
)
MIN_SECRET = 16
REDACTED = b"<redacted:oc-backup>"
MINE_JSON_MAX = 4 << 20


# ---------------------------------------------------------------- BackupPorts


@dataclass
class BackupPorts:
    systemd: SystemdPort
    library_settings: LibrarySettingsPort
    sudo_read: SudoReadPort
    clock: ClockPort
    store: Any = None
    env: Mapping[str, Any] | None = None
    due_ring_port: Any = None


def default_ports() -> BackupPorts:
    return BackupPorts(
        systemd=DefaultSystemdPort(),
        library_settings=DefaultLibrarySettingsPort(),
        sudo_read=DefaultSudoReadPort(),
        clock=DefaultClockPort(),
    )


def _fsync_durable_paths(paths: Sequence[Path]) -> None:
    """Fsync each existing receipt file and its parent directory before issuing N-10 due rings."""
    dirs: set[Path] = set()
    for p in paths:
        target = Path(p)
        if not target.is_file():
            continue
        fd = os.open(target, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        dirs.add(target.parent)
    for d in sorted(dirs):
        if not d.is_dir():
            continue
        dfd = os.open(d, os.O_RDONLY | os.O_CLOEXEC)
        try:
            os.fsync(dfd)
        except OSError as err:
            # Some virtual filesystems (e.g. DrvFs) return EINVAL on directory fsync; file fsync above already ran.
            if err.errno not in (22, 1):
                raise
        finally:
            os.close(dfd)


def _invocation_id_from(env: Mapping[str, Any] | None) -> str | None:
    src = os.environ if env is None else env
    raw = src.get("INVOCATION_ID")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


# @beacon[
#   id=backup@due_ring,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Renews each vouched N-10 backup-due:<key>:<n> ring in declared order strictly AFTER durable owner receipts are fsynced, calling O0 engine.operations.store.renew_backup_deadline with BACKUP_DUE_ACT and recorded-facts-only wording; refuses missing backup_due_s keys loudly with zero code default and never retries or re-sends on failure.,
# ]
def due_ring(
    cat: Catalog,
    keys: Sequence[str],
    *,
    writer_unit: str,
    invocation_id: str | None,
    receipt_ref: str,
    finished_at: datetime,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Renew one or more vouched N-10 backup-due rings strictly after durable owner receipts."""
    ordered_keys = tuple(keys)
    if not ordered_keys:
        return []
    if not isinstance(writer_unit, str) or not writer_unit.strip():
        raise GuardError(f"due_ring requires a non-empty writer_unit, got {writer_unit!r}")
    if not isinstance(receipt_ref, str) or not receipt_ref.strip():
        raise GuardError(f"due_ring requires a non-empty receipt_ref, got {receipt_ref!r}")
    resolved_dues: list[tuple[str, int]] = []
    for key in ordered_keys:
        due_s = cat.backup_due_s.get(key)
        if type(due_s) is not int or due_s <= 0:
            raise GuardError(
                f"{cat.config_path}: backup_due_s has no valid positive integer duration for key {key!r}"
            )
        resolved_dues.append((key, due_s))

    from engine.operations.store import renew_backup_deadline

    owned_store = False
    store_obj = store
    if store_obj is None:
        from engine.store import Store, default_path

        store_obj = Store.open(default_path())
        owned_store = True

    finished_utc = finished_at.astimezone(timezone.utc)
    t0_iso = iso(finished_utc)
    ts = finished_utc.timestamp()
    inv_text = (
        invocation_id.strip()
        if isinstance(invocation_id, str) and invocation_id.strip()
        else "not recorded"
    )
    renewed: list[dict[str, Any]] = []
    try:
        for key, due_s in resolved_dues:
            due_iso = iso(finished_utc + timedelta(seconds=due_s))
            body = (
                f"no renewal of the {key} backup deadline recorded since {t0_iso} "
                f"(writer: {writer_unit}, invocation: {inv_text}, receipt: {receipt_ref}); "
                f"it fell due at {due_iso}; the vault's own receipts, shown by oc.sh backup status, "
                f"record what succeeded."
            )
            res = renew_backup_deadline(
                store_obj,
                key=key,
                due_s=due_s,
                body=body,
                act=BACKUP_DUE_ACT,
                env=env,
                now=ts,
            )
            renewed.append(res)
    finally:
        if owned_store:
            store_obj.close()
    return renewed


def _call_due_ring(
    ports: BackupPorts,
    cat: Catalog,
    keys: Sequence[str],
    *,
    writer_unit: str,
    receipt_ref: str,
    finished_at: datetime,
) -> list[dict[str, Any]]:
    fn = ports.due_ring_port if ports.due_ring_port is not None else due_ring
    return fn(
        cat,
        keys,
        writer_unit=writer_unit,
        invocation_id=_invocation_id_from(ports.env),
        receipt_ref=receipt_ref,
        finished_at=finished_at,
        store=ports.store,
        env=ports.env,
    )


# ---------------------------------------------------------------- subprocess & tree helpers


def _run_capture(argv: Sequence[str], env: dict[str, str], cwd: Path | str) -> tuple[int | None, bytes, bytes]:
    try:
        done = subprocess.run(argv, capture_output=True, env=env, cwd=str(cwd), stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout, done.stderr
    except (OSError, subprocess.SubprocessError) as error:
        return None, b"", f"{type(error).__name__}: {error}".encode()


def _file_stamp(st: os.stat_result) -> tuple[int, int, int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _file_member(rel: str, path: Path | str, st: os.stat_result, *, stable: bool = False) -> dict[str, Any]:
    member: dict[str, Any] = {
        "t": "file",
        "rel": rel,
        "path": str(path),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "mode": st.st_mode & 0o7777,
        "uid": st.st_uid,
        "gid": st.st_gid,
        "inode": [st.st_dev, st.st_ino] if st.st_nlink > 1 else None,
    }
    if stable:
        member["stamp"] = _file_stamp(st)
    return member


def _dir_member(rel: str, st: os.stat_result) -> dict[str, Any]:
    return {
        "t": "dir",
        "rel": rel,
        "mode": st.st_mode & 0o7777,
        "mtime_ns": st.st_mtime_ns,
        "uid": st.st_uid,
        "gid": st.st_gid,
    }


def _link_member(rel: str, path: Path | str, st: os.stat_result) -> dict[str, Any]:
    target = os.readlink(path)
    return {
        "t": "link",
        "rel": rel,
        "link": target,
        "mode": st.st_mode & 0o7777,
        "mtime_ns": st.st_mtime_ns,
        "uid": st.st_uid,
        "gid": st.st_gid,
    }


def _bytes_member(
    rel: str,
    data: bytes,
    mode: int = 0o600,
    mtime: float | None = None,
    uid: int | None = None,
    gid: int | None = None,
) -> dict[str, Any]:
    return {
        "t": "bytes",
        "rel": rel,
        "data": data,
        "size": len(data),
        "mode": mode,
        "mtime_ns": int((mtime if mtime is not None else time.time()) * 1e9),
        "uid": os.getuid() if uid is None else uid,
        "gid": os.getgid() if gid is None else gid,
    }


def walk_tree(
    home: Path,
    sources: Sequence[str],
    exclude: Sequence[str] | Any,
    *,
    stable: bool = False,
) -> dict[str, Any]:
    """Walk a file tree without following symlinks, enforcing scope_admits_member across roots and descendants."""
    files: dict[str, dict[str, Any]] = {}
    dirs: list[dict[str, Any]] = []
    seen_dirs: set[str] = set()
    links: list[dict[str, Any]] = []
    seen_links: set[str] = set()
    absent: list[str] = []
    unreadable: list[list[str]] = []
    special = 0
    by_source: dict[str, dict[str, int]] = {}
    file_source: dict[str, str] = {}

    for source in sources:
        rel_key = source.strip("/")
        if not rel_key:
            continue
        src_scope = (rel_key,)
        if any(ch in rel_key for ch in GLOB_CHARS):
            matches = sorted(glob.glob(rel_key, root_dir=home, include_hidden=True))
            rel_targets = []
            for m in matches:
                rel_m = m.replace(os.sep, "/").strip("/")
                if rel_m and not rel_m.startswith("..") and scope_admits_member(src_scope, exclude, rel_m):
                    rel_targets.append(rel_m)
            if not rel_targets:
                absent.append(rel_key)
                continue
        else:
            if not scope_admits_member(src_scope, exclude, rel_key):
                continue
            rel_targets = [rel_key]

        counts = by_source.setdefault(rel_key, {"files": 0, "bytes": 0})
        for rel0 in rel_targets:
            path0 = home / rel0
            try:
                st0 = os.lstat(path0)
            except FileNotFoundError:
                if rel0 == rel_key:
                    absent.append(rel_key)
                continue
            except OSError as error:
                unreadable.append([rel0, str(error)])
                continue
            stack: list[str] = []
            if stat.S_ISLNK(st0.st_mode):
                if rel0 not in seen_links:
                    try:
                        member = _link_member(rel0, path0, st0)
                    except FileNotFoundError:
                        continue
                    except OSError as error:
                        unreadable.append([rel0, f"{type(error).__name__}: {error.strerror or error}"])
                        continue
                    seen_links.add(rel0)
                    links.append(member)
            elif stat.S_ISREG(st0.st_mode):
                if rel0 not in files:
                    files[rel0] = _file_member(rel0, path0, st0, stable=stable)
                    file_source[rel0] = rel_key
                    counts["files"] += 1
                    counts["bytes"] += st0.st_size
            elif stat.S_ISDIR(st0.st_mode):
                if rel0 not in seen_dirs:
                    seen_dirs.add(rel0)
                    dirs.append(_dir_member(rel0, st0))
                    stack.append(rel0)
            else:
                special += 1
            while stack:
                rel_dir = stack.pop()
                try:
                    entries = list(os.scandir(home / rel_dir))
                except FileNotFoundError:
                    continue  # concurrent approved deletion tolerated cleanly (C15)
                except OSError as error:
                    unreadable.append([rel_dir, f"{type(error).__name__}: {error.strerror or error}"])
                    continue
                for entry in entries:
                    rel = f"{rel_dir}/{entry.name}"
                    if not scope_admits_member(src_scope, exclude, rel) or rel in files:
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError as error:
                        unreadable.append([rel, f"{type(error).__name__}: {error.strerror or error}"])
                        continue
                    if stat.S_ISLNK(st.st_mode):
                        if rel not in seen_links:
                            try:
                                member = _link_member(rel, home / rel, st)
                            except FileNotFoundError:
                                continue
                            except OSError as error:
                                unreadable.append([rel, f"{type(error).__name__}: {error.strerror or error}"])
                                continue
                            seen_links.add(rel)
                            links.append(member)
                    elif stat.S_ISDIR(st.st_mode):
                        if rel not in seen_dirs:
                            seen_dirs.add(rel)
                            dirs.append(_dir_member(rel, st))
                            stack.append(rel)
                    elif stat.S_ISREG(st.st_mode):
                        files[rel] = _file_member(rel, home / rel, st, stable=stable)
                        file_source[rel] = rel_key
                        counts["files"] += 1
                        counts["bytes"] += st.st_size
                    else:
                        special += 1
    return {
        "files": files,
        "dirs": dirs,
        "links": links,
        "absent": absent,
        "unreadable": unreadable,
        "special": special,
        "by_source": by_source,
        "file_source": file_source,
    }


def _hardlinks(members: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: dict[tuple[int, int], str] = {}
    out: list[dict[str, Any]] = []
    for member in members:
        key = tuple(member["inode"]) if member["t"] == "file" and member.get("inode") else None
        if key and key in seen:
            out.append(
                {
                    "t": "hardlink",
                    "rel": member["rel"],
                    "link": seen[key],
                    "mode": member["mode"],
                    "uid": member["uid"],
                    "gid": member["gid"],
                    "mtime_ns": member["mtime_ns"],
                }
            )
            continue
        if key:
            seen[key] = member["rel"]
        out.append(member)
    return out


def tree_witness(cat: Catalog, asset: Asset, library_settings: LibrarySettingsPort | None = None) -> list[list[Any]]:
    listing = walk_tree(group_root(cat, asset, library_settings), asset.effective_sources, asset.effective_excludes)
    return sorted([rel, m["size"], m["mtime_ns"]] for rel, m in listing["files"].items())


def _measure_by_source(
    by_source: dict[str, dict[str, int]], dropped: dict[str, list[int]]
) -> dict[str, dict[str, int]]:
    """Per-source file/byte counts of what is actually packed: a dropped SQLite sidecar is never counted."""
    out: dict[str, dict[str, int]] = {}
    for src, counts in by_source.items():
        drop_files, drop_bytes = dropped.get(src, (0, 0))
        out[src] = {
            "files": max(0, int(counts.get("files", 0)) - int(drop_files)),
            "bytes": max(0, int(counts.get("bytes", 0)) - int(drop_bytes)),
        }
    return out


def _is_sqlite(path: str | Path, size: int) -> bool:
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


def _read_parsed(path: str | Path) -> tuple[bytes | None, os.stat_result | None]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            data = handle.read()
        json.loads(data.decode("utf-8"))
        return data, st
    except (OSError, ValueError, UnicodeDecodeError):
        return None, None


def _last_good_path(cat: Catalog, rel: str) -> Path:
    return cat.state_dir / "last-good" / rel.replace("/", "%")


def _pack_members(job: tuple[str, int, list[dict[str, Any]]]) -> dict[str, Any]:
    from .vault import _ExactReader, _HashWriter

    out_path, level, members = job
    stats: dict[str, list[int]] = {}
    errors: list[list[str]] = []
    short: list[str] = []
    vanished: list[str] = []
    raw_bytes = 0
    count = 0
    with open(out_path, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, tarfile.open(
            fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT
        ) as tar:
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
                except FileNotFoundError:
                    vanished.append(member["rel"])
                    continue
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
    return {
        "file": Path(out_path).name,
        "bytes": writer.bytes,
        "sha256": writer.sha.hexdigest(),
        "files": count,
        "raw_bytes": raw_bytes,
        "stats": stats,
        "errors": errors,
        "short": short,
        "vanished": vanished,
    }


def _shards(members: list[dict[str, Any]], count: int) -> list[list[dict[str, Any]]]:
    buckets: list[list[dict[str, Any]]] = [[] for _ in range(max(1, count))]
    loads = [0] * len(buckets)
    for member in members:
        if member["t"] in ("dir", "link"):
            buckets[0].append(member)
    for member in sorted((m for m in members if m["t"] not in ("dir", "link")), key=lambda m: m.get("size", 0), reverse=True):
        idx = loads.index(min(loads))
        buckets[idx].append(member)
        loads[idx] += member.get("size", 0) or 1
    return [b for b in buckets if b]


def _run_pack_jobs(jobs: list[tuple[str, int, list[dict[str, Any]]]]) -> list[dict[str, Any]]:
    if len(jobs) <= 1:
        return [_pack_members(job) for job in jobs]
    with ProcessPoolExecutor(max_workers=len(jobs), mp_context=multiprocessing.get_context("fork")) as pool:
        return list(pool.map(_pack_members, jobs))


def _pool(workers: int) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(max_workers=max(1, workers), mp_context=multiprocessing.get_context("fork"))


# ---------------------------------------------------------------- pack_tree_group


def _apply_parse_checks(
    cat: Catalog,
    asset: Asset,
    root: Path,
    members: list[dict[str, Any]],
    notices: list[dict[str, Any]],
    now_iso: str,
) -> None:
    patterns = asset.parse_check
    if not patterns:
        return
    last_good_dir = cat.state_dir / "last-good"
    last_good_dir.mkdir(parents=True, exist_ok=True)
    for idx, member in enumerate(members):
        if member["t"] != "file" or member.get("staged") or not _excluded(member["rel"], patterns):
            continue
        data, st = _read_parsed(member["path"])
        keep = _last_good_path(cat, member["rel"])
        canon = str(root / member["rel"])
        if data is not None and st is not None:
            members[idx] = dict(
                member,
                t="bytes",
                data=data,
                size=len(data),
                mtime_ns=st.st_mtime_ns,
                mode=st.st_mode & 0o7777,
            )
            try:
                if not keep.exists() or keep.read_bytes() != data:
                    part = keep.with_name(keep.name + f".{os.getpid()}.part")
                    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600)
                    with os.fdopen(fd, "wb") as handle:
                        handle.write(data)
                    os.replace(part, keep)
            except OSError as error:
                notices.append(
                    ItemNotice(
                        code="degraded_capture",
                        group=asset.group,
                        path=str(keep),
                        detail=f"could not update parse-check last-good cache for {member['rel']}: {error}",
                        first_seen=now_iso,
                    ).to_dict()
                )
            continue
        try:
            good = keep.read_bytes()
        except OSError:
            good = None
        if good is not None:
            members[idx] = dict(member, t="bytes", data=good, size=len(good))
            notices.append(
                ItemNotice(
                    code="parse_check_fallback",
                    group=asset.group,
                    path=canon,
                    detail=f"{member['rel']} did not parse twice: packed last good copy",
                    first_seen=now_iso,
                ).to_dict()
            )
        else:
            notices.append(
                ItemNotice(
                    code="parse_check_fallback",
                    group=asset.group,
                    path=canon,
                    detail=f"{member['rel']} did not parse twice and has no last good copy: packed as is",
                    first_seen=now_iso,
                ).to_dict()
            )


# @beacon[
#   id=backup@pack_tree_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs one file-tree Asset (full or delta C/S) expanding glob sources against resolved_root, running private-staged incidental SQLite hot-journal recovery (zero source writes, zero 256 MB cap cliff), emitting typed ItemNotices (staged_hot_journal_recovered, incidental_sqlite_unrecoverable, parse_check_fallback, optional_absent, degraded_capture), measuring packed files per source with dropped SQLite sidecars excluded, and failing a critical tree with any missing_required (the partial snapshot is still packed and published) or >5% unreadable files.,
# ]
def pack_tree_group(
    cat: Catalog,
    asset: Asset,
    tmpdir: Path,
    zones_: dict[str, Zone],
    prev: dict[str, Any],
    base: dict[str, Any] | None,
    snapshot: str,
    *,
    library_settings: LibrarySettingsPort | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    """Pack one tree Asset into tmpdir; return its receipt entry with typed notices and catalog_fingerprint."""
    started = time.monotonic()
    stamp_iso = now_iso or utc_iso()
    name = asset.group
    root = group_root(cat, asset, library_settings)
    listing = walk_tree(root, asset.effective_sources, asset.effective_excludes)
    notices: list[dict[str, Any]] = []
    result: dict[str, Any] = {
        "status": "ok",
        "title": asset.title,
        "sources": list(asset.effective_sources),
        "catalog_fingerprint": catalog_fingerprint(asset),
        "warnings": [],
        "notices": notices,
    }
    missing = [src for src in asset.required if not (root / src).exists() and not (root / src).is_symlink()]
    if missing:
        result["missing_required"] = missing
        if asset.criticality == "critical":
            # WO1 capture honesty: an incomplete critical tree is never a clean copy. The remaining
            # readable sources are still packed and the partial snapshot published below, the scoped
            # missing_required alarm still fires (shrink_alarms reads it before the status check), and
            # sibling Assets of the unit carry on normally.
            result["status"] = "failed"
            result["error"] = f"missing required source(s): {', '.join(missing)}"
    absent_optional = [src for src in listing["absent"] if src not in missing]
    if absent_optional:
        result["absent"] = absent_optional
        for src in absent_optional:
            notices.append(
                ItemNotice(
                    code="optional_absent",
                    group=name,
                    path=str(root / src),
                    detail=f"optional source {src} is absent",
                    first_seen=stamp_iso,
                ).to_dict()
            )
    if listing["unreadable"]:
        result["unreadable"] = listing["unreadable"][:50]

    files = listing["files"]
    sqlite_rels = {rel for rel, m in files.items() if _is_sqlite(m["path"], m["size"])}
    staged: list[Path] = []
    members: list[dict[str, Any]] = []
    skipped: list[list[str]] = []
    # Every file whose base SQLite database is packed as a consistent online copy; its -wal/-shm/-journal
    # is neither packed nor measured (an ephemeral sidecar is not a shrink signal).
    dropped_sidecars: dict[str, list[int]] = {}

    for rel in sorted(files):
        member = files[rel]
        if rel.endswith(SQLITE_SIDECARS) and any(
            rel[: -len(s)] in sqlite_rels for s in SQLITE_SIDECARS if rel.endswith(s)
        ):
            drop = dropped_sidecars.setdefault(str(listing["file_source"].get(rel) or ""), [0, 0])
            drop[0] += 1
            drop[1] += int(member.get("size") or 0)
            continue
        if rel in sqlite_rels:
            try:
                snap_copy = sqlite_snapshot(
                    member["path"],
                    name,
                    cat,
                    zones_["stage"],
                    recover_incidental_hot_journal=True,
                )
            except NoRoomError:
                for p in staged:
                    guarded_delete(p, zones_["stage"], cat)
                raise
            except SnapshotError as error:
                skipped.append([rel, str(error)[:300]])
                notices.append(
                    ItemNotice(
                        code="incidental_sqlite_unrecoverable",
                        group=name,
                        path=str(root / rel),
                        detail=str(error)[:300],
                        first_seen=stamp_iso,
                    ).to_dict()
                )
                continue
            if snap_copy.get("recovered_hot_journal"):
                notices.append(
                    ItemNotice(
                        code="staged_hot_journal_recovered",
                        group=name,
                        path=str(root / rel),
                        detail="incidental SQLite hot journal recovered in private staging (zero source writes)",
                        first_seen=stamp_iso,
                    ).to_dict()
                )
            staged.append(snap_copy["staged"])
            members.append(dict(member, path=str(snap_copy["staged"]), staged=True, size=snap_copy["bytes"]))
            continue
        members.append(member)

    members = listing["dirs"] + listing["links"] + members
    _apply_parse_checks(cat, asset, root, members, notices, stamp_iso)

    full = (not asset.delta) or (base is None)
    manifest: dict[str, list[Any]] | None = None
    base_files: dict[str, list[Any]] = {}
    if asset.delta:
        result["mode"] = "full" if full else "delta"
        result["base"] = snapshot if full else base["name"]
        if full:
            base_files = {}
        else:
            base_manifest_path = Path(base["path"]) / f"{name}-manifest.json.gz"
            base_files = (_load_manifest(base["path"], name) or {}).get("files", {}) if base_manifest_path.exists() else {}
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
    shard_count = int(asset.raw.get("full_shards", 1)) if full else 1
    if shard_count == 1:
        members = _hardlinks(members)
    if asset.only_when_changed:
        result["witness"] = sorted([rel, m["size"], m["mtime_ns"]] for rel, m in files.items())
        result["held_in"] = snapshot

    buckets = _shards(members, shard_count) or [[]]
    names = [f"{name}.tar.gz"] if len(buckets) == 1 else [f"{name}-{i}.tar.gz" for i in range(len(buckets))]
    jobs = [(str(tmpdir / file_name), asset.level, bucket) for file_name, bucket in zip(names, buckets)]
    cleanup_errors: list[str] = []
    try:
        packs = _run_pack_jobs(jobs)
    finally:
        for path in staged:
            if not os.path.lexists(path):
                continue
            try:
                guarded_delete(path, zones_["stage"], cat)
            except (GuardError, OSError) as cleanup_err:
                cleanup_errors.append(f"staging cleanup {path.name}: {cleanup_err}")
    if cleanup_errors:
        result["warnings"].extend(cleanup_errors)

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

    # Enforce §5.3 rule 2: >5% unreadable in a critical tree fails the critical asset; <=5% degrades cleanly.
    all_unreadable = list(listing["unreadable"]) + list(errors)
    total_seen = len(files) + len(listing["unreadable"])
    if all_unreadable:
        if asset.criticality == "critical" and total_seen > 0 and (len(all_unreadable) / total_seen) > 0.05:
            result["status"] = "failed"
            result["error"] = f"{len(all_unreadable)}/{total_seen} (>5%) files unreadable in critical tree {name}"
        else:
            for rel, err_text in all_unreadable[:50]:
                notices.append(
                    ItemNotice(
                        code="degraded_capture",
                        group=name,
                        path=str(root / rel),
                        detail=str(err_text)[:300],
                        first_seen=stamp_iso,
                    ).to_dict()
                )

    if manifest is not None:
        for p in packs:
            for rel, (size, mtime_ns) in p["stats"].items():
                manifest[rel] = [size, mtime_ns, snapshot]
        for rel, _why in errors:
            known = base_files.get(rel) if not full else None
            if known:
                manifest[rel] = list(known)
        with open(tmpdir / f"{name}-manifest.json.gz", "xb") as raw, gzip.GzipFile(
            fileobj=raw, mode="wb", compresslevel=6, mtime=0
        ) as packed:
            packed.write(
                json.dumps(
                    {"group": name, "snapshot": snapshot, "base": result["base"], "files": manifest},
                    separators=(",", ":"),
                ).encode("utf-8")
            )
        result["tree_files"] = len(manifest)
        result["tree_bytes"] = sum(v[0] for v in manifest.values())
        result["measure"] = {"files": len(manifest), "bytes": result["tree_bytes"]}
    else:
        result["measure"] = {"files": result["files"], "bytes": result["bytes"]}
    result["measure_by_source"] = _measure_by_source(listing["by_source"], dropped_sidecars)
    if listing["special"]:
        result["special_skipped"] = listing["special"]
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


# ---------------------------------------------------------------- pack_sqlite_group, nodes, rebuild


# @beacon[
#   id=backup@pack_sqlite_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs one active declared SQLite Asset (catalog groups of kind "sqlite" with non-empty tiers: today B, D, E, F, M, N, and claims Group P; retired tiers: [] groups such as V are skipped by assets_for_tier) via online sqlite_snapshot with zero inline-size cap, catalog_fingerprint stamping, and optional only_when_changed reuse against an earlier clean receipt only.,
# ]
def pack_sqlite_group(
    cat: Catalog,
    asset: Asset,
    tmpdir: Path,
    zones_: dict[str, Zone],
    prev: dict[str, Any],
    tier: str,
    snapshot: str,
    snapshots_dir: Path,
) -> dict[str, Any]:
    """Online-backup one declared SQLite Asset into tmpdir (or reuse unchanged copy when configured)."""
    started = time.monotonic()
    name = asset.group
    rel_src = asset.sources[0] if asset.sources else str(asset.raw.get("source"))
    source = cat.home / rel_src
    result: dict[str, Any] = {
        "status": "ok",
        "title": asset.title,
        "source": rel_src,
        "catalog_fingerprint": catalog_fingerprint(asset),
        "notices": [],
    }
    if not source.exists():
        result.update(status="failed", error=f"{rel_src} is missing")
        if asset.required:
            result["missing_required"] = [rel_src]
        return result
    witness = sqlite_witness(source)
    result["witness"] = witness
    earlier = ((prev or {}).get("groups") or {}).get(name) or {}
    holder = earlier.get("held_in")
    reusable = bool(
        asset.only_when_changed
        and tier != "daily"
        and is_clean_group_receipt(earlier)
        and holder
        and (snapshots_dir / holder / f"{name}.sqlite3.gz").is_file()
    )
    if reusable and earlier.get("witness") == witness:
        result.update(
            mode="unchanged",
            held_in=holder,
            raw_sha256=earlier.get("raw_sha256"),
            bytes=earlier.get("bytes"),
            measure=earlier.get("measure"),
            seconds=round(time.monotonic() - started, 2),
        )
        return result
    snap_copy = sqlite_snapshot(source, name, cat, zones_["stage"], recover_incidental_hot_journal=False)
    try:
        raw_sha = sha256_file(snap_copy["staged"]) if asset.only_when_changed else None
        result.update(
            bytes=snap_copy["bytes"],
            quick_check=snap_copy["quick_check"],
            raw_sha256=raw_sha,
            backup_seconds=snap_copy["seconds"],
            backup_step_seconds=snap_copy["backup_step_seconds"],
            quick_check_seconds=snap_copy["quick_check_seconds"],
            stage_free_before=snap_copy["stage_free_before"],
            measure={"bytes": snap_copy["bytes"]},
        )
        if reusable and raw_sha and earlier.get("raw_sha256") == raw_sha:
            result.update(mode="unchanged", held_in=holder)
        else:
            packing = time.monotonic()
            result.update(
                mode="packed",
                held_in=snapshot,
                packed=[gzip_file(snap_copy["staged"], tmpdir / f"{name}.sqlite3.gz", asset.level, cat)],
            )
            result["compress_seconds"] = round(time.monotonic() - packing, 2)
    finally:
        guarded_delete(snap_copy["staged"], zones_["stage"], cat)
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


# @beacon[
#   id=backup@pack_nodes_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs Group G (Workflowy nodes-cache snapshot named by the daemon coherence manifest) read-only into G.json.gz with one manifest retry, decoding exclusively through nexus_adapter.read_manifest_snapshot (strict v1 manifest and snapshot envelopes, zero fallback) and recording nodes/snapshot_schema_version/epoch_number/epoch_id for floor_only shrink checks and catalog_fingerprint stamping.,
# ]
def pack_nodes_group(cat: Catalog, asset: Asset, tmpdir: Path) -> dict[str, Any]:
    started = time.monotonic()
    name = asset.group
    root = asset.resolved_root or Path(str(asset.raw.get("root")))
    result: dict[str, Any] = {
        "status": "ok",
        "title": asset.title,
        "catalog_fingerprint": catalog_fingerprint(asset),
        "attempts": [],
        "notices": [],
    }
    for _attempt in range(2):
        raw_bytes: list[bytes] = []
        try:
            manifest, snap = nexus_adapter.read_manifest_snapshot(
                root, require_single_account=False, raw_bytes_out=raw_bytes
            )
        except nexus_adapter.NexusAdapterError as error:
            prefix = ""
            if error.code == "unsupported_manifest_schema":
                prefix = "unsupported coherence manifest schema_version: "
            elif error.code in ("unsupported_snapshot_schema", "invalid_snapshot_envelope"):
                prefix = "NEXUS snapshot_schema_version / nodes_export error: "
            result["attempts"].append(f"{prefix}{error}"[:300])
            continue
        except (OSError, ValueError, SnapshotError) as error:
            result["attempts"].append(f"{type(error).__name__}: {error}"[:300])
            continue
        data = raw_bytes[0]
        result.update(
            source=str(manifest.snapshot_path),
            source_name=manifest.snapshot_path.name,
            manifest=str(manifest.manifest_path),
            bytes=len(data),
            nodes=snap.node_count,
            snapshot_schema_version=snap.snapshot_schema_version,
            epoch_number=snap.epoch_number,
            epoch_id=snap.epoch_id,
            measure={"bytes": len(data)},
            packed=[_gzip_bytes(data, tmpdir / f"{name}.json.gz", asset.level)],
        )
        result["seconds"] = round(time.monotonic() - started, 2)
        return result
    result.update(
        status="failed",
        error="the nodes-cache snapshot vanished or could not be read twice: " + "; ".join(result["attempts"])[:300],
        seconds=round(time.monotonic() - started, 2),
    )
    return result


# @beacon[
#   id=backup@pack_rebuild_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Packs standard Group I (rebuild manifests, /etc via injected SudoReadPort, repo-local files, Windows Startup links, and checkout patches) into I.tar.gz, degrading cleanly on individual item errors without failing the daily run.,
# ]
def pack_rebuild_group(
    cat: Catalog,
    asset: Asset,
    tmpdir: Path,
    sudo_read: SudoReadPort,
    *,
    now_iso: str | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    stamp_iso = now_iso or utc_iso()
    name = asset.group
    gcfg = asset.raw
    home = str(cat.home)
    expand = lambda text: str(text).replace("~", home, 1) if str(text).startswith("~") else str(text)
    env = {"HOME": home, "LANG": "C.UTF-8", "PATH": ":".join(expand(p) for p in gcfg.get("path", ["/usr/bin", "/bin"]))}
    members: list[dict[str, Any]] = []
    items: dict[str, str] = {}
    notes: list[str] = []
    notices: list[dict[str, Any]] = []

    for key, argv in (gcfg.get("commands") or {}).items():
        argv_e = [expand(a) for a in argv]
        code, out, err = _run_capture(argv_e, env, home)
        members.append(
            _bytes_member(
                f"manifests/{key}.txt",
                f"$ {' '.join(argv_e)}\n# exit {code}\n".encode() + out + (b"\n# stderr\n" + err if err else b""),
            )
        )
        items[f"{name}:manifest:{key}"] = "ok" if code == 0 else "failed"
        if code != 0:
            notices.append(
                ItemNotice(
                    code="degraded_capture",
                    group=name,
                    path=f"manifest:{key}",
                    detail=f"manifest command {key} exited {code}",
                    first_seen=stamp_iso,
                ).to_dict()
            )

    for path_str in gcfg.get("etc") or []:
        key = f"{name}:{path_str}"
        try:
            st = os.stat(path_str)
            data = Path(path_str).read_bytes() if os.access(path_str, os.R_OK) else sudo_read.read_root_file(Path(path_str))
            members.append(_bytes_member(path_str.lstrip("/"), data, st.st_mode & 0o7777, st.st_mtime, st.st_uid, st.st_gid))
            items[key] = "ok"
        except FileNotFoundError:
            notes.append(f"{path_str} is absent")
        except OSError as error:
            items[key] = "failed"
            notes.append(f"{path_str}: {error}"[:300])
            notices.append(
                ItemNotice(
                    code="degraded_capture",
                    group=name,
                    path=path_str,
                    detail=str(error)[:300],
                    first_seen=stamp_iso,
                ).to_dict()
            )

    local_files: list[tuple[str, str]] = []
    for path_str in gcfg.get("repo_local") or []:
        parts = Path(path_str).parts
        rel = "/".join(parts[parts.index("__repos") + 1 :]) if "__repos" in parts else Path(path_str).name
        local_files.append((path_str, f"repo-local/{rel}"))
    local_files.extend((p, f"windows-startup/{Path(p).name}") for p in gcfg.get("windows_startup_links") or [])
    for path_str, rel in local_files:
        try:
            st = os.stat(path_str)
            members.append(_bytes_member(rel, Path(path_str).read_bytes(), st.st_mode & 0o7777, st.st_mtime))
        except FileNotFoundError:
            notes.append(f"{path_str} is absent")
        except OSError as error:
            items[f"{name}:{path_str}"] = "failed"
            notes.append(f"{path_str}: {error}"[:300])
            notices.append(
                ItemNotice(
                    code="degraded_capture",
                    group=name,
                    path=path_str,
                    detail=str(error)[:300],
                    first_seen=stamp_iso,
                ).to_dict()
            )

    checkouts: list[str] = []
    for pattern in gcfg.get("checkouts") or []:
        checkouts += sorted(glob.glob(str(cat.home / pattern)))
    git_cmd = ["/usr/bin/git", "--no-optional-locks", "-c", "core.fsmonitor=false"]
    untracked_max = int(gcfg.get("untracked_max_bytes", 1 << 20))
    for folder in checkouts:
        label = os.path.relpath(folder, home)
        if not os.path.exists(os.path.join(folder, ".git")):
            notes.append(f"{label}: not a git checkout, skipped")
            continue
        run_git = lambda *args: _run_capture([*git_cmd, "-C", folder, *args], env, folder)
        code_h, head, _ = run_git("rev-parse", "HEAD")
        _, branch, _ = run_git("rev-parse", "--abbrev-ref", "HEAD")
        code_s, status_out, status_err = run_git("status", "--porcelain=v1", "--branch")
        code_d, diff, diff_err = run_git("diff", "HEAD", "--binary")
        code_u, untracked, _ = run_git("ls-files", "--others", "--exclude-standard", "-z")
        if None in (code_h, code_s, code_d, code_u) or code_s or code_d:
            items[f"{name}:checkout:{label}"] = "failed"
            err_msg = (status_err or diff_err).decode("utf-8", "replace")[:200]
            notes.append(f"{label}: git failed: {err_msg}")
            notices.append(
                ItemNotice(
                    code="degraded_capture",
                    group=name,
                    path=folder,
                    detail=f"git failed: {err_msg}",
                    first_seen=stamp_iso,
                ).to_dict()
            )
            continue
        items[f"{name}:checkout:{label}"] = "ok"
        members.append(_bytes_member(f"checkouts/{label}/HEAD.txt", head + branch))
        members.append(_bytes_member(f"checkouts/{label}/status.txt", status_out))
        if diff:
            members.append(_bytes_member(f"checkouts/{label}/diff.patch", diff))
        for rel in [r for r in untracked.decode("utf-8", "surrogateescape").split("\0") if r]:
            p = os.path.join(folder, rel)
            try:
                st = os.lstat(p)
                if not stat.S_ISREG(st.st_mode):
                    continue
                if st.st_size > untracked_max:
                    notes.append(f"{label}/{rel}: untracked, {st.st_size} bytes, not copied (over {untracked_max})")
                    continue
                members.append(_bytes_member(f"checkouts/{label}/untracked/{rel}", Path(p).read_bytes(), st.st_mode & 0o7777, st.st_mtime))
            except OSError as error:
                notes.append(f"{label}/{rel}: {error}"[:200])

    members.append(
        _bytes_member(
            "index.json",
            json.dumps({"group": name, "items": items, "notes": notes, "checkouts": [os.path.relpath(f, home) for f in checkouts]}, indent=1).encode(),
        )
    )
    pack = _pack_members((str(tmpdir / f"{name}.tar.gz"), asset.level, members))
    return {
        "status": "ok",
        "title": asset.title,
        "catalog_fingerprint": catalog_fingerprint(asset),
        "items": items,
        "notes": notes[:50],
        "notices": notices,
        "packed": [{"file": pack["file"], "bytes": pack["bytes"], "sha256": pack["sha256"]}],
        "files": pack["files"],
        "bytes": pack["raw_bytes"],
        "checkouts": len(checkouts),
        "measure": {"bytes": pack["raw_bytes"]},
        "seconds": round(time.monotonic() - started, 2),
    }


# ---------------------------------------------------------------- Git recovery capture (Group K & Library repo)


def _git_read(cat: Catalog, gcfg: dict[str, Any], cwd: Path, *args: str, options: tuple[str, ...] = (), allowed: tuple[int, ...] = (0,)) -> bytes:
    """Run source-read-only Git commands with room for the measured native object pack."""
    env = {
        "HOME": str(cat.home),
        "PATH": "/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
        "GIT_TERMINAL_PROMPT": "0",
    }
    code, out, err = _run_capture(
        [
            "/usr/bin/git",
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
            "-c",
            "core.hooksPath=/dev/null",
            *options,
            *args,
        ],
        env,
        cwd,
    )
    if code not in allowed:
        detail = err.decode("utf-8", "replace").strip().splitlines()
        raise SnapshotError(f"{cwd.name}: git {args[0]} failed: {detail[0][:220] if detail else f'exit {code}'}")
    return out


def _git_excluded(rel: str | Path, patterns: Sequence[str]) -> bool:
    parts = Path(rel).parts
    path_patterns = [p for p in patterns if "/" in p]
    names = [p for p in patterns if "/" not in p]
    return any(
        any(fnmatch.fnmatchcase("/".join(parts[:i]), pp) for pp in path_patterns)
        or any(fnmatch.fnmatchcase(part, np) for np in names)
        for i, part in enumerate(parts, 1)
    )


def _git_admin_path(rel: str) -> list[str]:
    parts = rel.split("/")[1:]
    return parts[2:] if parts[:1] == ["worktrees"] else parts


def _git_admin_members(repo: Path) -> list[dict[str, Any]]:
    """Inventory durable recovery metadata, never the live object store or ref files."""
    def skip(rel: str) -> bool:
        name = Path(rel).name
        parts = _git_admin_path(rel)
        return (
            (bool(parts) and parts[0] in ("objects", "refs", "packed-refs", "reftable"))
            or name.endswith(".lock")
            or (len(parts) == 1 and name in ("FETCH_HEAD", "COMMIT_EDITMSG", "MERGE_MSG", "ORIG_HEAD"))
            or name in (
                "gc.pid", "OC-SENTINEL-DO-NOT-DELETE", "+OC-SENTINEL-DO-NOT-DELETE",
            )
        )

    tree = walk_tree(repo, [".git"], skip, stable=True)
    has_head = ".git/HEAD" in tree["files"] or any(m["rel"] == ".git/HEAD" for m in tree["links"])
    if tree["unreadable"] or tree["absent"] or not tree["dirs"] or not has_head:
        raise SnapshotError("the common Git directory moved or could not be fully read")
    return sorted(
        (dict(m, rel="git" + m["rel"][4:]) for m in tree["dirs"] + tree["links"] + list(tree["files"].values())),
        key=lambda m: m["rel"],
    )


@contextlib.contextmanager
def _git_workspace(cat: Catalog, stage: Zone) -> Any:
    scratch = stage.container / f"K-{os.getpid()}-{secrets.token_hex(4)}.git-check"
    scratch.mkdir(mode=0o700)
    try:
        yield scratch
    finally:
        guarded_delete(scratch, stage, cat)


def _stage_git_members(members: list[dict[str, Any]], workspace: Path) -> list[dict[str, Any]]:
    """Freeze opened Git metadata files; require stable bytes for working overlays."""
    out: list[dict[str, Any]] = []
    for m in members:
        rel, kind = m["rel"], m["t"]
        dest = workspace / rel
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
                if rel.startswith("git/"):
                    # Git replaces indexes and config atomically. An open descriptor
                    # keeps that version; reflogs may append, so read only its prefix.
                    m = _file_member(rel, m["path"], opening, stable=True)
                    data = source.read(opening.st_size)
                    if _git_admin_path(rel)[:1] == ["logs"]:
                        data = data[:data.rfind(b"\n") + 1]
                    target.write(data)
                else:
                    if _file_stamp(opening) != m["stamp"]:
                        raise SnapshotError(f"{rel}: changed before it could be staged")
                    shutil.copyfileobj(source, target, length=1 << 20)
                    if target.tell() != m["size"] or _file_stamp(os.fstat(source.fileno())) != m["stamp"]:
                        raise SnapshotError(f"{rel}: changed while being staged")
            m = dict(m, path=str(dest), staged=True)
        out.append(m)
    return out


def _git_worktree_changes(
    cat: Catalog,
    gcfg: dict[str, Any],
    repo: Path,
    path: Path,
    admin: str,
    workspace: Path,
    roots: list[Path],
    excluded_roots: list[Path],
    allow_ignored: dict[Path, list[str]],
    slot: int,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    rel = next((path.relative_to(root) for root in roots if path.is_relative_to(root)), Path(path.name))
    patterns = gcfg.get("exclude", [])
    record: dict[str, Any] = {"path": str(path), "state": "missing"}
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

    source_index = (f"--git-dir={workspace / 'git' / admin}", f"--work-tree={path}")
    keys = _git_read(cat, gcfg, path, "config", "--null", "--name-only", "--get-regexp", r"^filter\..*\.(process|clean)$", options=source_index, allowed=(0, 1))
    filters = sorted({os.fsdecode(k).rsplit(".", 1)[0] for k in keys.split(b"\0") if k})
    options = tuple(v for base in filters for v in ("-c", base + ".process=", "-c", base + ".clean=", "-c", base + ".required=false"))
    status = _git_read(cat, gcfg, path, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=no", "--ignore-submodules=all", options=(*source_index, *options))
    tracked = {os.fsdecode(row[3:]): row[:2].decode("ascii") for row in status.split(b"\0") if row}
    tracked = {r: xy for r, xy in tracked.items() if not _git_excluded(r, patterns)}
    ignore_options = [f"--exclude={'/' if '/' in p else ''}{p}" for p in patterns]
    others = _git_read(cat, gcfg, path, "ls-files", "-z", "--others", "--exclude-standard", *ignore_options, options=source_index)
    untracked = {os.fsdecode(r) for r in others.split(b"\0") if r and not r.endswith(b"/")}
    if gcfg.get("include_ignored"):
        others2 = _git_read(cat, gcfg, path, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", options=source_index)
        untracked.update(os.fsdecode(r) for r in others2.split(b"\0") if r and not r.endswith(b"/"))
    ignored = {
        r
        for r in allow_ignored.get(path, [])
        if Path(r).parts
        and not Path(r).is_absolute()
        and ".." not in Path(r).parts
        and not _git_excluded(r, patterns)
        and _git_read(cat, gcfg, path, "check-ignore", "--", "./" + r, options=source_index, allowed=(0, 1))
    }
    overlay = f"changes/{slot}"
    members: list[dict[str, Any]] = []
    removed: list[str] = []
    captured: list[str] = []
    for r in sorted({r for r, xy in tracked.items() if xy[1] != " "} | untracked | ignored):
        p = Path(r)
        if p.is_absolute() or ".." in p.parts or not p.parts or ".git" in p.parts or _git_excluded(r, patterns):
            continue
        source = path / p
        try:
            st = source.lstat() if source.parent == source.parent.resolve() else None
        except (FileNotFoundError, NotADirectoryError):
            st = None
        member_path = f"{overlay}/{r}"
        if st and stat.S_ISREG(st.st_mode):
            members.append(_file_member(member_path, source, st, stable=True))
        elif st and stat.S_ISLNK(st.st_mode):
            try:
                link_m = _link_member(member_path, source, st)
            except FileNotFoundError:
                if r in tracked and tracked[r][1] != " ":
                    removed.append(r)
                continue
            except OSError as error:
                raise SnapshotError(f"{path.name}/{r}: cannot read symlink target: {error}") from error
            members.append(dict(link_m, stamp=_file_stamp(st)))
        else:
            if r in tracked and tracked[r][1] != " ":
                removed.append(r)
            continue
        captured.append(r)
    record.update(admin=admin, state="changed" if tracked or members else "clean")
    if record["state"] == "changed":
        record.update(overlay=overlay if members else None, tracked=tracked, files=captured, removed=removed)
    return record, members


def _git_checkout_members(
    cat: Catalog,
    gcfg: dict[str, Any],
    repo: Path,
    workspace: Path,
    roots: list[Path],
    excluded_roots: list[Path],
    allow_ignored: dict[Path, list[str]],
    pool: ThreadPoolExecutor,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    registrations: list[tuple[Path, str]] = [(repo, ".")]
    registry = workspace / "git/worktrees"
    for entry in sorted(registry.iterdir()) if registry.is_dir() else []:
        pointer = entry / "gitdir"
        if pointer.is_file():
            admin = f"worktrees/{entry.name}"
            original = repo / ".git" / admin / windows_to_wsl(os.fsdecode(pointer.read_bytes().rstrip(b"\r\n")))
            registrations.append((original.parent.resolve(), admin))

    def capture(slot: int, path: Path, admin: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        record, members = _git_worktree_changes(cat, gcfg, repo, path, admin, workspace, roots, excluded_roots, allow_ignored, slot)
        return record, _stage_git_members(members, workspace / "work")

    jobs = [pool.submit(capture, slot, path, admin) for slot, (path, admin) in enumerate(registrations)]
    records: list[dict[str, Any]] = []
    members: list[dict[str, Any]] = []
    wait(jobs)
    for job in jobs:
        rec, files = job.result()
        records.append(rec)
        members.extend(files)
    return records, members


def _git_fsck(cat: Catalog, gcfg: dict[str, Any], scratch: Path, *, full: bool) -> None:
    _git_read(
        cat,
        gcfg,
        scratch,
        "fsck",
        "--full" if full else "--connectivity-only",
        "--no-dangling",
        "--no-progress",
        options=(f"--git-dir={scratch / 'git'}", f"--work-tree={scratch}"),
    )


def _check_git_archive(cat: Catalog, gcfg: dict[str, Any], path: Path, stage: Zone, packed: dict[str, Any]) -> dict[str, Any]:
    with _git_workspace(cat, stage) as scratch:
        manifest, counts = _unpack_git_archive(path, scratch, check_only=True)
        if any(counts[key] != packed[key] for key in counts):
            raise SnapshotError(f"{path.name}: its member sizes or counts differ from the receipt")
        _git_fsck(cat, gcfg, scratch, full=True)
        return manifest


def _git_source_witness(cat: Catalog, gcfg: dict[str, Any], repo: Path) -> dict[str, Any]:
    tree = walk_tree(repo, ["."], lambda rel: ".git" in Path(rel).parts, stable=True)
    rows: list[Any] = [(m["rel"], m.get("stamp") or m.get("link")) for m in list(tree["files"].values()) + tree["links"] + _git_admin_members(repo)]
    rows.append(("refs", os.fsdecode(_git_read(cat, gcfg, repo, "for-each-ref", "--format=%(objectname) %(refname) %(symref)"))))
    rows += [("unreadable", row) for row in tree["unreadable"]]
    encoded = json.dumps(sorted(rows, key=lambda r: r[0]), sort_keys=True).encode()
    return {"sha256": hashlib.sha256(encoded).hexdigest(), "working_files": len(tree["files"]), "unreadable": len(tree["unreadable"])}


# @beacon[
#   id=backup@_pack_git_repository,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Freezes durable metadata and Git-enumerated refs then uses Git pack-objects over those refs, reflogs and indexes to materialize a self-contained private store; removes its source alternate before connectivity checking and captures working overlays without copying live object files.,
# ]
def _pack_git_repository(
    cat: Catalog,
    gcfg: dict[str, Any],
    repo: Path,
    target: Path,
    stage: Zone,
    roots: list[Path],
    excluded_roots: list[Path],
    allow_ignored: dict[Path, list[str]],
    pool: ThreadPoolExecutor,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Pack one pinned recovery view through Git, retaining the existing archive layout."""
    before = _git_source_witness(cat, gcfg, repo) if gcfg.get("capture_witness") else None
    started = iso(utc_now())
    with _git_workspace(cat, stage) as workspace:
        metadata = _stage_git_members(_git_admin_members(repo), workspace)
        gitdir = workspace / "git"
        (gitdir / "refs").mkdir(exist_ok=True)
        registry = gitdir / "worktrees"
        admins = [Path(".")]
        if registry.is_dir():
            admins.extend(Path("worktrees") / p.name for p in sorted(registry.iterdir()) if p.is_dir())
        for admin in admins:
            private_refs = ("refs/bisect/", "refs/worktree/", "refs/rewritten/") if admin != Path(".") else ()
            refs = _git_read(
                cat, gcfg, repo, "for-each-ref", "--format=%(objectname) %(refname) %(symref)", *private_refs,
                options=(f"--git-dir={repo / '.git' / admin}",),
            )
            for line in refs.splitlines():
                oid, ref, symref = line.split(b" ", 2)
                dest = gitdir / admin / os.fsdecode(ref)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((b"ref: " + symref if symref else oid) + b"\n")

        # Include captured pseudorefs such as MERGE_HEAD, even when they name
        # objects outside every branch, reflog and index. These roots are private.
        pins = gitdir / "refs" / f"backup-capture-{secrets.token_hex(8)}"
        pin_count = 0
        for member in metadata:
            parts = _git_admin_path(member["rel"])
            if member["t"] == "file" and len(parts) == 1 and parts[0].isupper():
                for oid in Path(member["path"]).read_bytes().splitlines():
                    if re.fullmatch(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})", oid):
                        pins.mkdir(parents=True, exist_ok=True)
                        (pins / str(pin_count)).write_bytes(oid + b"\n")
                        pin_count += 1

        # The alternate is only a read source for Git's object traversal. Git
        # writes the closure of the frozen refs, reflogs and indexes locally.
        # A source commit or fetch can no longer introduce a ref after its
        # objects have already been copied.
        (gitdir / "objects" / "pack").mkdir(parents=True)
        (gitdir / "objects" / "info").mkdir()
        alternate = gitdir / "objects" / "info" / "alternates"
        alternate.write_bytes(os.fsencode(repo / ".git" / "objects") + b"\n")
        _git_read(
            cat, gcfg, workspace, "pack-objects", "--all", "--reflog", "--indexed-objects",
            str(gitdir / "objects" / "pack" / "pack"),
            options=(f"--git-dir={gitdir}", f"--work-tree={workspace}"),
        )
        alternate.unlink()
        if pins.is_dir():
            for pin in pins.iterdir():
                pin.unlink()
            pins.rmdir()
        _git_fsck(cat, gcfg, workspace, full=False)
        records, work = _git_checkout_members(cat, gcfg, repo, workspace, roots, excluded_roots, allow_ignored, pool)
        capture: dict[str, Any] = {}
        if before is not None:
            after = _git_source_witness(cat, gcfg, repo)
            capture = {
                "started_at": started,
                "finished_at": iso(utc_now()),
                "before": before,
                "after": after,
                "source_changed": before != after,
                "basis": "Captured refs and indexes with working bytes read during the capture window.",
            }
        manifest: dict[str, Any] = {"repository": str(repo), "worktrees": records}
        if capture:
            manifest["capture"] = capture
        tree = walk_tree(workspace, ["git"], [], stable=True)
        copied = {m["rel"] for m in metadata}
        # Keep original modes, owners and times for frozen metadata; generated
        # refs and Git's new pack files get their private-store attributes.
        store = metadata + [
            m for m in tree["dirs"] + tree["links"] + list(tree["files"].values())
            if m["rel"] not in copied
        ]
        index = _bytes_member("index.json", json.dumps(manifest, indent=1).encode())
        pack = _pack_members((str(target), int(gcfg.get("level", 1)), [*store, *work, index]))
        if pack["errors"] or pack["short"]:
            raise SnapshotError(f"a staged member could not be read: {(pack['errors'] or pack['short'])[0]}")
    return (
        {k: pack[k] for k in ("file", "bytes", "sha256", "files", "raw_bytes")},
        {
            "file": target.name,
            "worktrees": len(records),
            "dirty": sum(r["state"] == "changed" for r in records),
            "working_bytes": sum(m.get("size", 0) for m in work),
            **({"capture": capture} if capture else {}),
        },
    )


# @beacon[
#   id=backup@pack_git_group,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Captures each local Git repository once through a self-contained Git-native private snapshot with connectivity checks; single-day misses emit git_repo_missed_once notices with Last-Good Pin while consecutive >=2 misses escalate to red.,
# ]
def pack_git_group(
    cat: Catalog,
    name: str,
    gcfg: dict[str, Any],
    tmpdir: Path,
    zones_: dict[str, Zone],
    earlier: dict[str, Any],
    *,
    asset: Asset | None = None,
    now_iso: str | None = None,
) -> dict[str, Any]:
    started = time.monotonic()
    stamp_iso = now_iso or utc_iso()
    roots = sorted({git_path(cat, p) for p in gcfg.get("roots", [])})
    excluded_roots = [git_path(cat, p) for p in gcfg.get("exclude_worktree_roots", [])]
    allow_ignored = {git_path(cat, p): vals for p, vals in (gcfg.get("allow_ignored") or {}).items()}
    patterns = gcfg.get("exclude", [])
    explicit = {git_path(cat, p) for p in gcfg.get("repositories", [])}
    repos = {p for p in explicit if (p / ".git").is_dir() and not (p / ".git").is_symlink()}
    missing = [str(p) for p in explicit - repos]
    for root in roots:
        try:
            repos.update(
                p
                for p in root.iterdir()
                if not p.is_symlink() and not _git_excluded(p.name, patterns) and (p / ".git").is_dir() and not (p / ".git").is_symlink()
            )
        except FileNotFoundError:
            missing.append(str(root))
    previous_misses = earlier.get("missed_repositories", {})
    for source in sorted(earlier.get("repositories", {}).keys() | previous_misses.keys()):
        p = Path(source)
        if p.parent in roots and p not in repos and not _git_excluded(p.name, patterns):
            missing.append(source)

    result: dict[str, Any] = {
        "status": "ok",
        "title": gcfg.get("title", ""),
        "mode": "full",
        "packed": [],
        "repositories": {},
        "files": 0,
        "bytes": 0,
        "missing_required": missing,
        "measure": {"files": len(repos)},
        "notices": [],
    }
    if asset is not None:
        result["catalog_fingerprint"] = catalog_fingerprint(asset)
    archive_zone = Zone("git-attempt", zones_["tmp"].root, LOCAL_ID, tmpdir, GIT_PACK_RE, "file")
    errors: dict[str, dict[str, Any]] = {}
    with ThreadPoolExecutor(max_workers=int(gcfg.get("scan_workers", 8))) as pool:
        for slot, repo in enumerate(sorted(repos)):
            target = tmpdir / f"{name}-{slot}.tar.gz"
            source = str(repo)
            try:
                packed, archived = _pack_git_repository(cat, gcfg, repo, target, zones_["git-check"], roots, excluded_roots, allow_ignored, pool)
                result["repositories"][source] = dict(archived, attempts=1)
                result["packed"].append(packed)
                result["files"] += packed["files"]
                result["bytes"] += packed["raw_bytes"]
            except (OSError, EOFError, ValueError, SnapshotError, tarfile.TarError, zlib.error) as error:
                cleanup_err_text: str | None = None
                if os.path.lexists(target):
                    try:
                        guarded_delete(target, archive_zone, cat)
                    except (GuardError, OSError) as cleanup_err:
                        cleanup_err_text = str(cleanup_err)[:200]
                err_msg = str(error)[:300]
                if cleanup_err_text:
                    err_msg = f"{err_msg} (cleanup error: {cleanup_err_text})"[:300]
                errors[source] = {
                    "error": err_msg,
                    "attempts": 1,
                    "consecutive": int(previous_misses.get(source, {}).get("consecutive", 0)) + 1,
                }
                if cleanup_err_text:
                    errors[source]["cleanup_error"] = cleanup_err_text
    if errors:
        result.update(mode="partial", missed_repositories=errors)
        for src, miss in sorted(errors.items()):
            if int(miss["consecutive"]) == 1:
                result["notices"].append(
                    ItemNotice(
                        code="git_repo_missed_once",
                        group=name,
                        path=src,
                        detail=f"{Path(src).name} missed once: {miss['error']}",
                        first_seen=stamp_iso,
                        consecutive=1,
                    ).to_dict()
                )
    result["seconds"] = round(time.monotonic() - started, 2)
    return result


def copy_git_to_second_disk(cat: Catalog, local: Path, receipt: dict[str, Any], *, thin: bool) -> dict[str, Any]:
    root = git_second_root(cat)
    assert root is not None
    zones_ = snapshot_zones(root, GIT_SECOND_ID)
    _, problems = _cleanup_leftovers(cat, zones_)
    snapshot = receipt["snapshot"]
    final = zones_["snapshots"].container / snapshot
    tmpdir = zones_["tmp"].container / f".tmp-{snapshot}-{os.getpid()}"
    if os.path.lexists(final):
        raise GuardError(f"{final} already exists: dated copies are not overwritten")
    tmpdir.mkdir()
    try:
        for item in receipt["groups"]["K"]["packed"]:
            _copy_file(local / "snapshots" / snapshot / item["file"], tmpdir / item["file"], item["sha256"])
        write_json_new(tmpdir / "receipt.json", {**receipt, "schema": receipt.get("schema") or "backup-snapshot/1"})
        _publish_snapshot(tmpdir, final)
    finally:
        if os.path.lexists(tmpdir):
            try:
                guarded_delete(tmpdir, zones_["tmp"], cat)
            except (GuardError, OSError) as cleanup_err:
                problems.append(f"second-disk staging cleanup {tmpdir.name}: {cleanup_err}")
    if thin:
        plan = plan_thinning(list_snapshots(root), cat)
        removed, issues = apply_thinning(cat, plan, zones_)
    else:
        removed, issues = [], []
    return {"snapshot": snapshot, "removed": removed, "problems": problems + issues}


# ---------------------------------------------------------------- Scoped shrink_alarms (§5.4, §5.5)


def previous_by_group(snaps: list[dict[str, Any]]) -> dict[str, Any]:
    """For every group, its entry and snapshot metadata in the newest snapshot holding it."""
    groups: dict[str, dict[str, Any]] = {}
    started_by_group: dict[str, str] = {}
    snap_by_group: dict[str, str] = {}
    for snap in reversed(snaps):
        receipt = snap["receipt"] or {}
        for gname, gdata in (receipt.get("groups") or {}).items():
            if gname in groups or not isinstance(gdata, dict):
                continue
            groups[gname] = gdata
            if receipt.get("started_at"):
                started_by_group[gname] = str(receipt["started_at"])
            snap_by_group[gname] = snap["name"]
    return {"groups": groups, "started_by_group": started_by_group, "snap_by_group": snap_by_group}


# @beacon[
#   id=backup@shrink_alarms,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Evaluates domain-scoped shrink alarms across strict, floor_only, and off policies: emits scoped missing_required alarms (including structured source, preserved by health.latch_domain_alarms in alarms.json) BEFORE any status gate, compares only against a clean earlier receipt, emits one-shot baseline_reset when catalog_fingerprint changes, and offsets strict baselines with incremental high-water shrink-credits.json deltas.,
# ]
def shrink_alarms(
    current: dict[str, Any],
    previous: dict[str, Any],
    cat: Catalog,
    *,
    decisions_dir: Path | None = None,
    snap_id: str = "",
    commit_credits: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, ShrinkCreditDelta]]:
    """Evaluate scoped alarms + baseline_reset notices + shrink-credit deltas for one snapshot receipt."""
    rules = cat.shrink or {}
    limit = float(rules.get("limit", 0.3))
    min_files = int(rules.get("min_files", 20))
    now_iso = utc_iso()
    dec_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)

    alarms: list[dict[str, Any]] = []
    notices: list[dict[str, Any]] = []
    deltas: dict[str, ShrinkCreditDelta] = {}

    for name, group in (current.get("groups") or {}).items():
        asset = cat.groups.get(name)
        domain = asset.retention_domain if asset is not None else "ladder"
        policy = asset.shrink_policy if asset is not None else "strict"

        # missing_required is NEVER skipped (even on baseline_reset or policy == off).
        for src in group.get("missing_required") or []:
            alarms.append(
                {
                    "domain": domain,
                    "group": name,
                    "kind": "missing_required",
                    "source": src,
                    "detail": f"required source {src} is missing",
                    "files_before": None,
                    "files_after": None,
                    "bytes_before": None,
                    "bytes_after": None,
                    "credits_applied": [],
                }
            )

        if group.get("status") != "ok":
            continue
        if policy == "off":
            continue

        if policy == "floor_only":
            floor = asset.shrink_floor if asset is not None else {}
            if "min_nodes" in floor:
                min_n = int(floor["min_nodes"])
                nodes_now = group.get("nodes")
                if nodes_now is None or int(nodes_now) < min_n:
                    alarms.append(
                        {
                            "domain": domain,
                            "group": name,
                            "kind": "emptied",
                            "detail": f"{name} has {nodes_now} nodes (floor {min_n})",
                            "files_before": None,
                            "files_after": nodes_now,
                            "bytes_before": None,
                            "bytes_after": group.get("bytes"),
                            "credits_applied": [],
                        }
                    )
            if "min_files" in floor:
                min_f = int(floor["min_files"])
                files_now = int((group.get("measure") or {}).get("files", 0))
                if files_now < min_f:
                    alarms.append(
                        {
                            "domain": domain,
                            "group": name,
                            "kind": "emptied",
                            "detail": f"{name} has {files_now} files (floor {min_f})",
                            "files_before": None,
                            "files_after": files_now,
                            "bytes_before": None,
                            "bytes_after": (group.get("measure") or {}).get("bytes"),
                            "credits_applied": [],
                        }
                    )
            continue

        # policy == "strict"
        earlier = ((previous or {}).get("groups") or {}).get(name) or {}
        if not is_clean_group_receipt(earlier):
            continue

        cur_fp = group.get("catalog_fingerprint")
        prev_fp = earlier.get("catalog_fingerprint")
        if cur_fp and cur_fp != prev_fp:
            notices.append(
                ItemNotice(
                    code="baseline_reset",
                    group=name,
                    path=str(asset.resolved_root if asset and asset.resolved_root else name),
                    detail=(
                        f"catalog_fingerprint changed ({(str(prev_fp) if prev_fp else 'v1')[:12]} -> "
                        f"{str(cur_fp)[:12]}): skipped percentage shrink comparison once"
                    ),
                    first_seen=now_iso,
                ).to_dict()
            )
            continue

        since_iso = str(((previous or {}).get("started_by_group") or {}).get(name) or "")
        delta = consume_shrink_credits(
            name,
            since_iso,
            snap_id or str(current.get("snapshot") or ""),
            dec_dir,
            cat=cat,
            commit=commit_credits,
        )
        deltas[name] = delta
        credit_ids = list(delta.credit_ids)

        now_m = group.get("measure") or {}
        then_m = earlier.get("measure") or {}
        is_tree = "files" in now_m
        min_bytes = int(rules.get("tree_min_bytes" if is_tree else "db_min_bytes", 1 << 20))

        files_now = now_m.get("files")
        files_then_raw = then_m.get("files")
        bytes_now = now_m.get("bytes")
        bytes_then_raw = then_m.get("bytes")

        eff_files_then = max(0, int(files_then_raw) - delta.removed_files) if isinstance(files_then_raw, int) else None
        eff_bytes_then = max(0, int(bytes_then_raw) - delta.removed_bytes) if isinstance(bytes_then_raw, int) else None

        if is_tree and eff_files_then is not None and eff_files_then >= min_files and isinstance(files_now, int):
            if files_now < eff_files_then * (1.0 - limit):
                alarms.append(
                    {
                        "domain": domain,
                        "group": name,
                        "kind": "emptied" if files_now == 0 else "shrink",
                        "detail": f"{name}: {eff_files_then} files became {files_now} (limit {int(limit * 100)}%)",
                        "files_before": files_then_raw,
                        "files_after": files_now,
                        "bytes_before": bytes_then_raw,
                        "bytes_after": bytes_now,
                        "credits_applied": credit_ids,
                    }
                )
        if eff_bytes_then is not None and isinstance(bytes_now, int) and eff_bytes_then >= (1 << 20):
            if bytes_now < eff_bytes_then * (1.0 - limit) and (eff_bytes_then - bytes_now) >= min_bytes:
                pct = ((eff_bytes_then - bytes_now) / eff_bytes_then) * 100.0 if eff_bytes_then else 0.0
                alarms.append(
                    {
                        "domain": domain,
                        "group": name,
                        "kind": "shrink",
                        "detail": f"{name} shrank {pct:.1f}% ({eff_bytes_then} bytes -> {bytes_now} bytes; limit {int(limit * 100)}%)",
                        "files_before": files_then_raw,
                        "files_after": files_now,
                        "bytes_before": bytes_then_raw,
                        "bytes_after": bytes_now,
                        "credits_applied": credit_ids,
                    }
                )
        for src, counts in (group.get("measure_by_source") or {}).items():
            then_src = (earlier.get("measure_by_source") or {}).get(src) or {}
            src_credit = delta.by_source.get(src) or {}
            then_f_raw = int(then_src.get("files", 0))
            eff_src_f = max(0, then_f_raw - int(src_credit.get("files", 0)))
            now_f = int(counts.get("files", 0))
            if eff_src_f >= min_files and now_f < eff_src_f * (1.0 - limit):
                alarms.append(
                    {
                        "domain": domain,
                        "group": name,
                        "source": src,
                        "kind": "emptied" if now_f == 0 else "shrink",
                        "detail": f"{src}: {eff_src_f} files became {now_f}",
                        "files_before": then_f_raw,
                        "files_after": now_f,
                        "bytes_before": then_src.get("bytes"),
                        "bytes_after": counts.get("bytes"),
                        "credits_applied": credit_ids,
                    }
                )
    return alarms, notices, deltas


# ---------------------------------------------------------------- Unconditional Per-Domain Thinning + Universal Last-Good Pin


def _bucket_firsts(snaps: list[dict[str, Any]], key: Any) -> list[dict[str, Any]]:
    firsts: dict[Any, dict[str, Any]] = {}
    for snap in snaps:
        firsts.setdefault(key(snap), snap)
    return [firsts[k] for k in sorted(firsts)]


def _week_start(day: Any) -> Any:
    return day - timedelta(days=(day.weekday() + 1) % 7)


# @beacon[
#   id=backup@plan_thinning,
#   slice_labels=opc-backup,opc-stores,
#   kind=ast,
#   comment=Domain-owned retention with every zero band disabled: admits recorded dependency closures within per-group/carried-folder budgets; preserves newest clean points, Last-Good Pins, unreadable receipts and domain pauses, reporting normal selection, protected excess and cap-deferred inventory separately.,
# ]
def plan_thinning(
    snaps: list[dict[str, Any]],
    cat: Catalog,
    tz: Any = None,
    *,
    latched_domains: set[str] | frozenset[str] = frozenset(),
    pinned_snapshots: dict[str, list[str]] | None = None,
) -> dict[str, Any]:
    """Select clean points by declared bands, budgeting their complete recorded closure."""
    tz = tz or datetime.now().astimezone().tzinfo
    normal: dict[str, list[str]] = {}
    protected: dict[str, list[str]] = {}
    dependencies: dict[str, list[str]] = {}
    errors: list[str] = []
    paused = set(latched_domains)
    by_name = {s["name"]: s for s in snaps}

    def closure(name: str) -> set[str]:
        found: set[str] = set()
        queue = [name]
        while queue:
            current = queue.pop()
            if current in found:
                continue
            if current not in by_name:
                error = f"{name}: recorded dependency {current} is missing"
                if error not in errors:
                    errors.append(error)
                continue
            found.add(current)
            queue.extend((by_name[current].get("receipt") or {}).get("depends_on") or [])
        return found

    def mark_into(target: dict[str, list[str]], name: str, why: str) -> None:
        for member in closure(name):
            reason = why if member == name else f"needed by {name}"
            if reason not in target.setdefault(member, []):
                target[member].append(reason)
            if member != name:
                dependencies.setdefault(member, []).append(f"needed by {name}")

    def mark(snap: dict[str, Any], why: str) -> None:
        mark_into(protected, snap["name"], why)

    def counts(names: set[str]) -> dict[str, int]:
        out: dict[str, int] = {}
        for name in names:
            for group in (by_name[name].get("receipt") or {}).get("groups") or {}:
                out[group] = out.get(group, 0) + 1
        return out

    def fits(names: set[str]) -> bool:
        for group, count in counts(names).items():
            if group in cat.groups:
                rules = cat.domain_for(group).keep
                if count > rules["max_copies"]:
                    return False
        return True

    # Build own-folder domain registry from catalog.
    folder_to_group: dict[str, Asset] = {
        asset.folder: asset for asset in cat.groups.values() if asset.folder
    }

    for snap in snaps:
        label = snap.get("label")
        if label is not None:
            asset = folder_to_group.get(label)
            if asset is None or snap["tier"] not in asset.tiers:
                mark(snap, f"folder {snap['name']} has no retention here: kept")
            elif not snap["receipt"]:
                mark(snap, "its receipt is unreadable: kept")
            elif asset.retention_domain in paused:
                mark(snap, f"domain {asset.retention_domain} alarm latched: kept")
        else:
            if snap["tier"] not in LADDER_TIERS:
                mark(snap, f"kind {snap['tier']} is not thinned here")
            elif not snap["receipt"]:
                mark(snap, "its receipt is unreadable: kept")
            elif "ladder" in paused:
                mark(snap, "domain ladder alarm latched: kept")

    local = lambda s: s["at"].astimezone(tz)
    optional: list[tuple[int, dict[str, Any], str]] = []
    for asset in cat.groups.values():
        if not asset.tiers:
            continue
        rules = cat.domain_for(asset.group).keep
        own = [
            s
            for s in snaps
            if s.get("label") == asset.folder
            and s["tier"] in asset.tiers
            and is_clean_group_receipt(((s["receipt"] or {}).get("groups") or {}).get(asset.group))
        ]
        if not own:
            continue

        if asset.group == "K":
            missed = own[-1]["receipt"]["groups"]["K"].get("missed_repositories") or {}
            for source, held in sorted(_git_last_good(own, missed).items()):
                mark(held, f"last-good pin: K missed {source}")
        daily_pool = own if asset.folder else [s for s in own if s["tier"] == "daily"]
        bands = {
            "newest": own, "15m": own, "1h": own,
            "hourly": _bucket_firsts(own, lambda s: local(s).strftime("%Y%m%d%H")),
            "6h": _bucket_firsts(own, lambda s: (local(s).date(), local(s).hour // 6)),
            "daily": _bucket_firsts(daily_pool, lambda s: local(s).date()),
            "weekly": _bucket_firsts(daily_pool, lambda s: _week_start(local(s).date())),
            "monthly": _bucket_firsts(daily_pool, lambda s: local(s).strftime("%Y%m")),
        }
        for band, count in rules.items():
            if band not in bands or count == 0:
                continue
            for snap in reversed(bands[band][-count:]):
                why = f"{band}: {asset.group} selected from its domain"
                if band == "newest":
                    mark_into(normal, snap["name"], why)
                else:
                    priority = 0 if band == "daily" and own[-1]["at"] - snap["at"] > timedelta(days=1) else 1
                    optional.append((priority, snap, why))

    # 3. Universal Last-Good Pin (replaces K-only git_notes hack across every asset/domain!).
    for pin_snap, reasons in (pinned_snapshots or {}).items():
        if pin_snap in by_name:
            for why in reasons:
                mark(by_name[pin_snap], f"last-good pin: {why}")

    optional.sort(key=lambda row: (row[0], -row[1]["at"].timestamp(), row[1]["name"]))
    for _, snap, why in optional:
        if fits(set(normal) | set(protected) | closure(snap["name"])):
            mark_into(normal, snap["name"], why)
    keep = {n: normal.get(n, []) + protected.get(n, []) for n in set(normal) | set(protected)}

    # 5. Per-domain removal capping so one domain's backlog never starves sibling domains.
    remove: list[dict[str, Any]] = []
    deferred: list[str] = []
    candidates_by_domain: dict[str, list[dict[str, Any]]] = {}
    for snap in snaps:
        if snap["name"] in keep:
            continue
        label = snap.get("label")
        dom_id = folder_to_group[label].retention_domain if (label and label in folder_to_group) else "ladder"
        candidates_by_domain.setdefault(dom_id, []).append(snap)

    for dom_id, cands in sorted(candidates_by_domain.items()):
        cap = cat.retention_domains[dom_id].max_removals_per_run
        for snap in cands[:cap]:
            remove.append(
                {
                    "name": snap["name"],
                    "domain": dom_id,
                    "why": "outside every tier of its retention" if snap.get("label") else "outside every tier of the ladder",
                }
            )
        deferred.extend(s["name"] for s in cands[cap:])

    return {
        "keep": keep,
        "normal_keep": normal,
        "protected_keep": protected,
        "dependency_keep": dependencies,
        "dependency_counts": counts(set(dependencies)),
        "selected_counts": counts(set(normal)),
        "protected_counts": counts(set(protected)),
        "protected_excess": {
            g: n - cat.domain_for(g).keep["max_copies"]
            for g, n in counts(set(keep)).items()
            if g in cat.groups and n > cat.domain_for(g).keep["max_copies"]
        },
        "dependency_errors": errors,
        "remove": remove,
        "deferred": deferred,
        "paused_domains": sorted(paused),
    }


def apply_thinning(cat: Catalog, plan: dict[str, Any], zones_: dict[str, Zone]) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    problems: list[str] = []
    for item in plan["remove"]:
        path = zones_["snapshots"].container / item["name"]
        try:
            if guarded_delete(path, zones_["snapshots"], cat):
                removed.append(item["name"])
        except (GuardError, OSError) as error:
            problems.append(f"{item['name']}: {error}")
    return removed, problems


# ---------------------------------------------------------------- scan_unaccounted (§5.6)


def _inspect_dir_hints(canonical: str) -> tuple[int, list[str], list[dict[str, Any]], list[str]]:
    """Compute dir_count, sqlite_hot_journals, up to 20 sample_children, and unreadable_errors for an unrecognized directory."""
    dir_count = 0
    hot_journals: list[str] = []
    unreadable_errors: list[str] = []
    stack: list[tuple[str, str]] = [(canonical, "")]
    while stack:
        cur, pref = stack.pop()
        try:
            entries = list(os.scandir(cur))
        except FileNotFoundError:
            continue
        except OSError as err:
            unreadable_errors.append(f"{pref or '.'}: not known ({type(err).__name__}: {err.strerror or err})")
            continue
        for entry in entries:
            rel = f"{pref}/{entry.name}" if pref else entry.name
            try:
                est = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError as err:
                unreadable_errors.append(f"{rel}: not known ({type(err).__name__}: {err.strerror or err})")
                continue
            if stat.S_ISDIR(est.st_mode):
                dir_count += 1
                stack.append((entry.path, rel))
            elif stat.S_ISREG(est.st_mode) and entry.name.endswith("-journal") and len(hot_journals) < 20:
                hot_journals.append(rel)

    sample_children: list[dict[str, Any]] = []
    try:
        top_entries = sorted(os.scandir(canonical), key=lambda e: e.name)[:20]
    except FileNotFoundError:
        top_entries = []
    except OSError as err:
        top_entries = []
        err_line = f".: not known ({type(err).__name__}: {err.strerror or err})"
        if err_line not in unreadable_errors:
            unreadable_errors.append(err_line)
    for entry in top_entries:
        try:
            cw = capture_witness(entry.path)
            ch = check_live_holders(entry.path)
        except FileNotFoundError:
            continue
        except (OSError, GuardError) as err:
            err_txt = f"not known ({type(err).__name__}: {err})"
            unreadable_errors.append(f"{entry.name}: {err_txt}")
            sample_children.append(
                {
                    "name": entry.name,
                    "canonical_path": entry.path,
                    "entry_type": "not known",
                    "error": err_txt,
                }
            )
            continue
        child_j: list[str] = []
        child_errs: list[str] = []
        if cw.entry_type == "dir":
            cstack = [(entry.path, "")]
            while cstack and len(child_j) < 10:
                cd, cp = cstack.pop()
                try:
                    c_entries = list(os.scandir(cd))
                except FileNotFoundError:
                    continue
                except OSError as err:
                    c_loc = f"{entry.name}/{cp}" if cp else entry.name
                    err_line = f"{c_loc}: not known ({type(err).__name__}: {err.strerror or err})"
                    child_errs.append(err_line)
                    if err_line not in unreadable_errors:
                        unreadable_errors.append(err_line)
                    continue
                for ce in c_entries:
                    crel = f"{cp}/{ce.name}" if cp else ce.name
                    try:
                        is_d = ce.is_dir(follow_symlinks=False)
                        is_f = ce.is_file(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    except OSError as err:
                        err_line = f"{entry.name}/{crel}: not known ({type(err).__name__}: {err.strerror or err})"
                        child_errs.append(err_line)
                        if err_line not in unreadable_errors:
                            unreadable_errors.append(err_line)
                        continue
                    if is_d:
                        cstack.append((ce.path, crel))
                    elif is_f and ce.name.endswith("-journal"):
                        child_j.append(crel)
        child_row: dict[str, Any] = {
            "name": entry.name,
            "canonical_path": entry.path,
            "entry_type": cw.entry_type,
            "size_bytes": cw.size_bytes,
            "file_count": cw.file_count,
            "mtime_ns": cw.max_data_mtime_ns,
            "sqlite_hot_journals": child_j,
            "holder_evidence": {
                "active_in_use": ch.active_in_use,
                "open_fd_pids": list(ch.open_fd_pids),
                "lock_symlinks": [dict(x) for x in ch.lock_symlinks],
            },
        }
        if child_errs:
            child_row["unreadable_errors"] = child_errs
        sample_children.append(child_row)
    return dir_count, hot_journals, sample_children, unreadable_errors


def _probable_owner(name: str) -> str:
    return "unknown"


# @beacon[
#   id=backup@scan_unaccounted,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Shallow-scans watched_roots excluding Asset sources, known_unbacked, known_ephemeral, and active ignore/allowlist decisions; persists unaccounted-seen.json for transient active-process suppression; emits persistent consecutive >=2 DegradedItem notices with source_kind='degraded_capture' while skipping retired (tiers=[]) groups.,
# ]
def scan_unaccounted(
    cat: Catalog,
    decisions_dir: Path | str | None = None,
    degraded_items: Sequence[ItemNotice | dict[str, Any]] = (),
    *,
    prev_seen: dict[str, Any] | None = None,
    seen_path: Path | None = None,
    include_ignored: bool = False,
    persist_seen: bool = True,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Scan watched_roots and persistent cataloged degraded notices to produce UnaccountedEntry dicts (§5.6)."""
    store_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)
    active = load_active(store_dir)
    now_iso = iso(now or utc_now())
    seen_file = seen_path if seen_path is not None else (cat.state_dir / "unaccounted-seen.json")

    if prev_seen is not None:
        tracker: dict[str, dict[str, Any]] = {
            str(k): dict(v) for k, v in prev_seen.items() if isinstance(v, dict)
        }
    else:
        loaded = read_json(seen_file) if seen_file.exists() else None
        tracker = (
            {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
            if isinstance(loaded, dict)
            else {}
        )

    entries_out: list[dict[str, Any]] = []
    emitted_paths: set[str] = set()
    ign_paths = [Path(p) for p in active.ignore_paths]

    # 1. Shallow scan (depth 1) of watched_roots.
    for wr in cat.watched_roots:
        wr_path = Path(os.path.realpath(str(cat.home / wr)))
        if not wr_path.is_dir():
            continue
        try:
            children = sorted(os.scandir(wr_path), key=lambda e: e.name)
        except OSError:
            continue
        for child in children:
            try:
                canon = canonicalize_path(child.path, home=cat.home)
            except GuardError:
                continue
            cls = classify_watched_entry(cat, canon, active)
            if cls == "ignored" and not include_ignored:
                continue
            if cls not in ("unaccounted", "ignored"):
                continue
            try:
                witness = capture_witness(canon)
            except (FileNotFoundError, OSError, GuardError):
                continue
            holders = check_live_holders(canon)
            pending_id = active.pending_delete_id(canon)

            prev_row = tracker.get(canon)
            if prev_row is not None:
                seen_runs = int(prev_row.get("seen_runs", 0)) + 1
                first_seen = str(prev_row.get("first_seen_at") or now_iso)
            else:
                seen_runs = 1
                first_seen = now_iso
            tracker[canon] = {"first_seen_at": first_seen, "last_seen_at": now_iso, "seen_runs": seen_runs}

            # Anti-noise rule (§5.6 #3): surface run #1 if idle, or seen_runs >= 2 if active, or pending delete.
            should_surface = (not holders.active_in_use) or (seen_runs >= 2) or (pending_id is not None) or (include_ignored and cls == "ignored")
            if not should_surface:
                continue

            dir_count = 0
            hot_journals: list[str] = []
            sample_children: list[dict[str, Any]] = []
            hint_errors: list[str] = []
            if witness.entry_type == "dir":
                dir_count, hot_journals, sample_children, hint_errors = _inspect_dir_hints(canon)

            item_id = "ua-" + hashlib.sha256(canon.encode("utf-8")).hexdigest()[:12]
            why = (
                f"ignored entry under ~/{wr} (shown because --all was requested)"
                if cls == "ignored"
                else f"unrecognized top-level entry under ~/{wr} (not in Asset Catalog, known_unbacked, known_ephemeral, or active ignore/allowlist)"
            )
            hints_payload: dict[str, Any] = {
                "probable_owner": _probable_owner(child.name),
                "sqlite_hot_journals": hot_journals,
                "sample_children": sample_children,
            }
            if hint_errors:
                hints_payload["unreadable_errors"] = hint_errors
            entries_out.append(
                {
                    "item_id": item_id,
                    "canonical_path": canon,
                    "watched_root": str(wr_path),
                    "source_kind": "watched_root_unaccounted",
                    "pending_decision_id": pending_id,
                    "entry_type": witness.entry_type,
                    "size_bytes": witness.size_bytes,
                    "file_count": witness.file_count,
                    "dir_count": dir_count,
                    "mtime_ns": witness.max_data_mtime_ns,
                    "first_seen_at": first_seen,
                    "last_seen_at": now_iso,
                    "seen_runs": seen_runs,
                    "why": why,
                    "hints": hints_payload,
                    "holder_evidence": holders.to_dict(),
                    "witness": witness.to_dict(),
                }
            )
            emitted_paths.add(canon)

    # 2. Persistent cataloged DegradedItem notices reaching consecutive >= 2 (§5.6 #6, D2).
    for raw_notice in degraded_items:
        notice = raw_notice.to_dict() if isinstance(raw_notice, ItemNotice) else dict(raw_notice)
        if is_retired_group(cat, notice.get("group")):
            continue
        code = str(notice.get("code") or "")
        consecutive = int(notice.get("consecutive", 1))
        if code not in ESCALATING_DEGRADED_CODES or consecutive < 2:
            continue
        raw_p = str(notice.get("path") or "")
        if not raw_p.startswith("/"):
            continue
        try:
            canon = canonicalize_path(raw_p, home=cat.home)
        except GuardError:
            canon = raw_p
        if canon in emitted_paths:
            continue
        cpath = Path(canon)
        is_ignored = any(cpath == ip or cpath.is_relative_to(ip) for ip in ign_paths)
        if is_ignored and not include_ignored:
            continue

        witness_obj = None
        entry_type = "not known"
        size_bytes: int | None = None
        file_count: int | None = None
        mtime_ns: int | None = None
        witness_error: str | None = None
        try:
            witness_obj = capture_witness(canon)
            entry_type = witness_obj.entry_type
            size_bytes = witness_obj.size_bytes
            file_count = witness_obj.file_count
            mtime_ns = witness_obj.max_data_mtime_ns
        except (OSError, GuardError) as error:
            witness_error = f"not known ({error})"
        holders = check_live_holders(canon)
        pending_id = active.pending_delete_id(canon)

        matched_wr = str(cat.home)
        for wr in cat.watched_roots:
            wr_real = Path(os.path.realpath(str(cat.home / wr)))
            if cpath.is_relative_to(wr_real):
                matched_wr = str(wr_real)
                break

        first_seen = str(notice.get("first_seen") or now_iso)
        tracker[canon] = {"first_seen_at": first_seen, "last_seen_at": now_iso, "seen_runs": consecutive}
        item_id = "ua-" + hashlib.sha256(f"degraded:{canon}".encode("utf-8")).hexdigest()[:12]
        entries_out.append(
            {
                "item_id": item_id,
                "canonical_path": canon,
                "watched_root": matched_wr,
                "source_kind": "degraded_capture",
                "pending_decision_id": pending_id,
                "entry_type": entry_type,
                "size_bytes": size_bytes,
                "file_count": file_count,
                "dir_count": 0,
                "mtime_ns": mtime_ns,
                "first_seen_at": first_seen,
                "last_seen_at": now_iso,
                "seen_runs": consecutive,
                "why": f"persistent degraded capture ({code} in group {notice.get('group')} for {consecutive} consecutive runs): {notice.get('detail', '')}",
                "hints": {
                    "probable_owner": _probable_owner(cpath.name),
                    "degraded_code": code,
                    "group": notice.get("group"),
                    "pinned_snapshot": notice.get("pinned_snapshot"),
                    **({"witness_error": witness_error} if witness_error is not None else {}),
                },
                "holder_evidence": holders.to_dict(),
                "witness": witness_obj.to_dict() if witness_obj is not None else None,
            }
        )
        emitted_paths.add(canon)

    # Prune tracker paths no longer on disk and persist atomically.
    pruned_tracker = {p: row for p, row in tracker.items() if os.path.lexists(p)}
    if persist_seen and (prev_seen is None or seen_path is not None):
        write_json_atomic(seen_file, pruned_tracker, mode=0o600)

    entries_out.sort(key=lambda e: (e["source_kind"], e["canonical_path"]))
    return entries_out


# ---------------------------------------------------------------- Receipt mirror sync & apply_decisions


def _sync_unmirrored_delete_receipts(cat: Catalog, root: Path) -> int:
    """Sync any unmirrored delete receipts from ext4 decisions/receipts/ to local_root/receipts/deletes/."""
    src_dir = resolve_decisions_dir(cat.decisions_dir) / "receipts"
    if not src_dir.is_dir():
        return 0
    dst_dir = root / "receipts" / "deletes"
    dst_dir.mkdir(parents=True, exist_ok=True)
    synced = 0
    entries = list(os.scandir(src_dir))
    for entry in entries:
        if not entry.name.endswith(".json") or entry.name.startswith("."):
            continue
        dst_file = dst_dir / entry.name
        if dst_file.exists():
            continue
        data = read_json(entry.path)
        if isinstance(data, dict):
            write_json_atomic(dst_file, data)
            synced += 1
    return synced


# @beacon[
#   id=backup@apply_decisions,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Executes one or all active delete DecisionRecords via backup.vault.execute_approved_delete without touching run.lock, honoring takeover_shell cleanly.,
# ]
def apply_decisions(
    cat: Catalog,
    *,
    decision_id: str | None = None,
    decisions_dir: Path | str | None = None,
    ports: BackupPorts | None = None,
    takeover_shell: bool = False,
) -> list[DeleteReceipt]:
    """Execute one named delete decision or every active/executing delete decision via backup.vault."""
    store_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)
    active = load_active(store_dir)
    if decision_id is not None:
        matches = [d for d in active.decisions if d.decision_id == decision_id]
        if not matches:
            raise FileNotFoundError(f"active decision not found: {decision_id}")
        selected = matches
        if selected[0].action != "delete":
            raise GuardError(f"decision {decision_id} has action={selected[0].action!r}, not 'delete'")
    else:
        selected = [
            d
            for d in active.decisions
            if d.action == "delete" and any(t.consumed_at is None for t in d.targets)
        ]
    receipts: list[DeleteReceipt] = []
    for dec in selected:
        receipts.append(execute_approved_delete(dec, cat, store_dir, takeover_shell=takeover_shell))
    return receipts


# ---------------------------------------------------------------- run_tier & prune_now


def _cleanup_leftovers(cat: Catalog, zones_: dict[str, Zone]) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    problems: list[str] = []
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
                    guarded_delete(entry.path, zone, cat)
                    removed.append(entry.name)
                except (GuardError, OSError) as error:
                    problems.append(f"{entry.name}: {error}")
    return removed, problems


# @beacon[
#   id=backup@_busy_skip,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Records an expected lock-held skip naming the current holder's recorded pid, tier, and started_at with exit 0 and zero age-against-limit failure logic (a hung holder is ended by its own systemd unit deadline, U8-P14).,
# ]
def _busy_skip(
    cat: Catalog,
    lock: dict[str, Any],
    entry: dict[str, Any],
    root: Path,
    title: str,
    now_utc: datetime,
    prefix: str = "",
) -> tuple[int, dict[str, Any]]:
    holder = lock.get("holder") or {}
    reason = (
        f"another run (pid {holder.get('pid')}, {holder.get('tier')}, "
        f"started {holder.get('started_at')}) holds the lock"
    )
    entry.update(
        outcome="skipped",
        expected=True,
        reason=reason,
        finished_at=iso(now_utc),
        holder=holder,
        error=None,
    )
    record_run(root, entry, prefix, allow_last_success=False)
    print(f"{title} skipped: {reason}")
    return 0, entry


def _unchanged_copy(
    cat: Catalog,
    asset: Asset,
    previous: dict[str, Any],
    snapshots_dir: Path,
    library_settings: LibrarySettingsPort | None = None,
) -> dict[str, Any] | None:
    earlier = (previous.get("groups") or {}).get(asset.group) or {}
    holder = earlier.get("held_in") or earlier.get("copy_in")
    if not is_clean_group_receipt(earlier) or not holder or not (snapshots_dir / holder).is_dir():
        return None
    witness = tree_witness(cat, asset, library_settings)
    if witness != earlier.get("witness"):
        return None
    return {
        "status": "ok",
        "title": asset.title,
        "mode": "unchanged",
        "copy_in": holder,
        "catalog_fingerprint": catalog_fingerprint(asset),
        "witness": witness,
        "files": earlier.get("files"),
        "bytes": earlier.get("bytes"),
        "measure": earlier.get("measure"),
        "notices": [],
    }


# @beacon[
#   id=backup@_find_delta_base,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Selects the newest clean full snapshot matching expected catalog_fingerprint for a delta tree group (C or S), forcing a clean post-change full base on scope edits without pinning old bases.,
# ]
def _find_delta_base(
    snaps: list[dict[str, Any]],
    group: str,
    tier: str,
    now_utc: datetime,
    *,
    expected_fingerprint: str | None = None,
) -> dict[str, Any] | None:
    def _eligible(s: dict[str, Any]) -> bool:
        if not s.get("receipt"):
            return False
        g = (s["receipt"].get("groups") or {}).get(group)
        if not is_clean_group_receipt(g) or g.get("mode") != "full":
            return False
        if expected_fingerprint is not None and g.get("catalog_fingerprint") != expected_fingerprint:
            return False
        return True

    if group == "C":
        if tier == "daily":
            return None
        return next((s for s in reversed(snaps) if _eligible(s)), None)
    # Other delta groups (e.g. daily delta Group S): reuse a clean matching full base from within the last 7 days.
    for s in reversed(snaps):
        if _eligible(s):
            if (now_utc - s["at"]) < timedelta(days=7):
                return s
            return None
    return None


def _group_line(result: dict[str, Any]) -> str:
    if result.get("status") != "ok":
        return f"{(result.get('status') or 'failed').upper()} ({(result.get('error') or '')[:80]})"
    packed = sum(p.get("bytes", 0) for p in result.get("packed") or [])
    if result.get("mode") == "unchanged":
        return f"unchanged (in {result.get('held_in') or result.get('copy_in')})"
    if result.get("mode") == "delta":
        return f"delta {result.get('files')} files {_mb(packed)} of {result.get('tree_files')}"
    if result.get("missed_repositories"):
        got = len(result["repositories"])
        return f"{got} of {got + len(result['missed_repositories'])} repositories {_mb(packed)}"
    return f"{result['files']} files {_mb(packed)}" if "files" in result else _mb(packed)


def _merge_notices(
    prev_notices: list[dict[str, Any]],
    new_notices: list[dict[str, Any]],
    captured_groups: set[str],
    last_good_by_group: dict[str, str],
    active: _decisions.ActiveDecisions,
    now_iso: str,
    cat: Catalog,
) -> list[dict[str, Any]]:
    """Update degraded notice streaks, attach Last-Good Pins, reset clean groups, preserve active other tiers."""
    prev_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    retained: list[dict[str, Any]] = []
    for raw in prev_notices:
        if not isinstance(raw, dict):
            continue
        grp = str(raw.get("group") or "")
        code = str(raw.get("code") or "")
        path = str(raw.get("path") or "")
        if grp in captured_groups:
            if code in DEGRADED_NOTICE_CODES:
                prev_by_key[(code, grp, path)] = raw
        else:
            # Keep active degraded notices from other tiers untouched; drop retired (tiers=[]) groups.
            if code in DEGRADED_NOTICE_CODES and not is_retired_group(cat, grp):
                retained.append(dict(raw))

    ign_paths = [Path(p) for p in active.ignore_paths]
    merged: list[dict[str, Any]] = list(retained)
    for raw in new_notices:
        n = dict(raw)
        code = str(n.get("code") or "")
        grp = str(n.get("group") or "")
        path = str(n.get("path") or "")
        if code in DEGRADED_NOTICE_CODES:
            if path.startswith("/") and any(Path(path) == ip or Path(path).is_relative_to(ip) for ip in ign_paths):
                n["code"] = "ignored_degraded"
                n["detail"] = f"ignored by active decision ({code}: {n.get('detail', '')})"
                n["pinned_snapshot"] = None
            else:
                prev_match = prev_by_key.get((code, grp, path))
                if prev_match is not None:
                    n["first_seen"] = prev_match.get("first_seen") or now_iso
                    n["consecutive"] = int(prev_match.get("consecutive", 1)) + 1
                    n["pinned_snapshot"] = prev_match.get("pinned_snapshot") or last_good_by_group.get(grp)
                else:
                    n["first_seen"] = n.get("first_seen") or now_iso
                    n["consecutive"] = int(n.get("consecutive", 1))
                    n["pinned_snapshot"] = n.get("pinned_snapshot") or last_good_by_group.get(grp)
        merged.append(n)
    return merged


# @beacon[
#   id=backup@run_tier,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Executes one backup tier (15m|1h|6h|daily) under kernel flock run.lock (15m non-blocking busy-skip; 1h/6h/daily blocking): reconciles legacy ALARM.json and Catalog-superseded alarms via reconcile_alarms, reconciles shell-admitted decisions, syncs delete receipts, captures assets (writing health._tool_commit() into receipts and the SQLite source path on SQLite degraded notices), drops carried notices for retired (tiers=[]) groups while preserving active cross-tier notices via _merge_notices, commits shrink credits, runs per-domain thinning with Last-Good Pin, scans unaccounted, publishes health.json atomically, renews backup-due rings after fsync, and delegates --library/--library-catch-up to run_library after releasing the tier lock.,
# ]
def run_tier(
    cat: Catalog,
    tier: str,
    ports: BackupPorts | None = None,
    *,
    library: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Run one backup tier end-to-end under run.lock (§5.1, C5-C9, C14-C16)."""
    ports = ports or default_ports()
    started = ports.clock.utc_now().astimezone(timezone.utc)
    clock = time.monotonic()
    name = f"{started.strftime(STAMP)}-{tier}"
    entry: dict[str, Any] = {"snapshot": name, "tier": tier, "started_at": iso(started)}

    try:
        zones_ = zones(cat)
    except GuardError as error:
        entry.update(outcome="failed", error=str(error), finished_at=iso(ports.clock.utc_now()))
        print(f"wsl-backup {tier} {name} FAILED: {error}")
        return EXIT_FAILED, entry

    root = zones_["snapshots"].root
    wait_lock = tier in ("1h", "6h", "daily")
    code = EXIT_FAILED
    with run_lock(cat, wait_lock, tier) as lock:
        if lock["busy"]:
            return _busy_skip(cat, lock, entry, root, f"wsl-backup {tier} {name}", ports.clock.utc_now())
        try:
            code, entry = _run_tier_locked(cat, tier, name, started, clock, entry, zones_, root, ports)
        except Exception as error:  # noqa: BLE001
            entry.update(
                outcome="failed",
                error=f"{type(error).__name__}: {error}"[:400],
                finished_at=iso(ports.clock.utc_now()),
            )
            try:
                record_run(root, entry, allow_last_success=False)
                verdict = evaluate_health(
                    cat, root, ports.systemd, ports.clock.utc_now(), decisions_dir=cat.decisions_dir, published_by_tier=tier
                )
                publish_health(verdict, root)
            except Exception as record_err:
                raise RuntimeError(
                    f"wsl-backup {tier} {name} FAILED ({entry['error']}); "
                    f"failed to record failure ({type(record_err).__name__}: {record_err})"
                ) from error
            print(f"wsl-backup {tier} {name} FAILED: {entry['error']}")
            code = EXIT_FAILED
    # The tier lock is released (and its health.json was published under that lock) BEFORE any Library work.
    # Library work runs only through run_library, under its own tier="library" lock, preserving this unit's writer_unit.
    if library:
        lib_code, lib_entry = run_library(
            cat,
            ports,
            catch_up=(library == "catch-up"),
            writer_unit=f"job:wsl-backup-{tier}",
        )
        if lib_entry is not None:
            entry["library"] = {k: lib_entry.get(k) for k in ("set", "outcome", "reason", "error")}
        code = code or lib_code
    return code, entry


def _run_tier_locked(
    cat: Catalog,
    tier: str,
    name: str,
    started: datetime,
    clock: float,
    entry: dict[str, Any],
    zones_: dict[str, Zone],
    root: Path,
    ports: BackupPorts,
) -> tuple[int, dict[str, Any]]:
    now_iso = iso(started)
    reconcile_alarms(root, cat, started)
    # Strictly under run.lock -> decisions.lock BEFORE shrink checks (C14, C15).
    reconciled = reconcile_admitted(cat, cat.decisions_dir)
    _sync_unmirrored_delete_receipts(cat, root)

    cleaned, problems = _cleanup_leftovers(cat, zones_)
    snaps = list_snapshots(root)
    previous = previous_by_group(snaps)
    health_path = root / "receipts" / "health.json"
    prev_health = (read_json(health_path) or {}) if health_path.exists() else {}
    prev_notices = list(prev_health.get("notices") or []) if isinstance(prev_health, dict) else []

    selected = assets_for_tier(cat, tier)
    git_asset = next((a for a in selected if a.group == "K"), None)
    if git_asset is not None:
        previous["git"] = next(
            (
                r
                for s in reversed(snaps)
                if (r := (((s["receipt"] or {}).get("groups") or {}).get("K") or {})) and is_clean_group_receipt(r)
            ),
            {},
        )

    shared = [a for a in selected if not a.folder]
    unchanged: dict[str, dict[str, Any]] = {}
    own: list[tuple[str, list[Asset]]] = []
    for asset in selected:
        if not asset.folder:
            continue
        if asset.only_when_changed and asset.kind == "tree":
            same = _unchanged_copy(cat, asset, previous, zones_["snapshots"].container, ports.library_settings)
            if same:
                unchanged[asset.group] = same
                continue
        own.append((f"{name}-{asset.folder}", [asset]))

    units_plan: list[tuple[str, list[Asset]]] = ([(name, shared)] if shared else []) + own
    taken = [u for u, _ in units_plan if (zones_["snapshots"].container / u).exists()]
    if not units_plan or taken:
        entry.update(
            outcome="failed",
            finished_at=iso(ports.clock.utc_now()),
            error=(
                f"snapshot {', '.join(taken)} already exists (two runs in one minute)"
                if taken
                else f"no group is copied at tier {tier}"
            ),
        )
        record_run(root, entry, allow_last_success=False)
        verdict = evaluate_health(
            cat, root, ports.systemd, ports.clock.utc_now(), decisions_dir=cat.decisions_dir, published_by_tier=tier
        )
        publish_health(verdict, root)
        print(f"wsl-backup {tier} {name} FAILED: {entry['error']}")
        return EXIT_FAILED, entry

    zones_["tmp"].container.mkdir(exist_ok=True)
    zones_["snapshots"].container.mkdir(exist_ok=True)

    critical_failures: list[str] = []
    new_alarms: list[dict[str, Any]] = []
    unit_notices: list[dict[str, Any]] = []
    lines: dict[str, str] = {}
    names: list[str] = []
    captured_groups: set[str] = set()
    git_receipt: dict[str, Any] | None = None

    for unit_name, assets in units_plan:
        receipt, u_failures, u_notices, u_alarms = _pack_unit(
            cat,
            tier,
            unit_name,
            assets,
            started,
            clock,
            zones_,
            previous,
            snaps,
            ports,
            unchanged if unit_name == name else None,
        )
        critical_failures.extend(u_failures)
        unit_notices.extend(u_notices)
        new_alarms.extend(u_alarms)
        for gname, gres in receipt["groups"].items():
            lines[gname] = _group_line(gres)
            captured_groups.add(gname)
        names.append(unit_name)
        if u_alarms:
            latch_domain_alarms(root, cat, u_alarms, unit_name, ports.clock.utc_now())
        if is_clean_group_receipt(receipt["groups"].get("K")):
            git_receipt = receipt

    # Build last-good snapshot map per group for universal Last-Good Pin.
    active_dec = load_active(cat.decisions_dir)
    last_good_by_group: dict[str, str] = {}
    for snap in reversed(snaps):
        for gname, gdata in ((snap["receipt"] or {}).get("groups") or {}).items():
            if gname not in last_good_by_group and is_clean_group_receipt(gdata):
                last_good_by_group[gname] = snap["name"]
    if git_receipt:
        k_missed = git_receipt["groups"]["K"].get("missed_repositories") or {}
        held_git = _git_last_good(snaps, k_missed)
        for n in unit_notices:
            if n.get("code") == "git_repo_missed_once" and n.get("path") in held_git:
                n["pinned_snapshot"] = held_git[n["path"]]["name"]

    merged_notices = _merge_notices(
        prev_notices, unit_notices, captured_groups, last_good_by_group, active_dec, now_iso, cat
    )

    # UNCONDITIONAL per-domain thinning (A3: ONLY alarmed domains pause; sibling domains always thin!).
    latched_map = load_alarms(root, cat)
    latched_domains = set(latched_map.keys())
    pinned_map: dict[str, list[str]] = {}
    for n in merged_notices:
        if n.get("code") in DEGRADED_NOTICE_CODES and n.get("pinned_snapshot"):
            pinned_map.setdefault(str(n["pinned_snapshot"]), []).append(f"{n.get('group')}:{n.get('code')}")

    thin_now = ports.clock.utc_now()
    tplan = plan_thinning(
        list_snapshots(root),
        cat,
        tz=ports.clock.local_now().tzinfo,
        latched_domains=latched_domains,
        pinned_snapshots=pinned_map,
    )
    removed, thin_problems = apply_thinning(cat, tplan, zones_)
    problems.extend(thin_problems)
    thinned_ts: dict[str, str] = {
        dom_id: iso(thin_now)
        for dom_id in cat.retention_domains
        if not dom_id.startswith("library-") and dom_id not in latched_domains
    }
    thinning_info = {
        "removed": removed,
        "deferred": len(tplan["deferred"]),
        "paused_domains": tplan["paused_domains"],
        **{key: tplan[key] for key in ("normal_keep", "protected_keep", "selected_counts",
                                     "protected_counts", "protected_excess", "dependency_keep", "dependency_counts",
                                     "dependency_errors")},
    }

    # Optional K second disk copy (pauses second-disk thinning ONLY if "git" domain is alarmed).
    if git_receipt and git_asset is not None and git_asset.raw.get("second_root"):
        try:
            entry["git_second_disk"] = copy_git_to_second_disk(
                cat, root, git_receipt, thin=("git" not in latched_domains)
            )
        except (OSError, GuardError, SnapshotError) as error:
            critical_failures.append(f"K second disk: {error}"[:400])

    # Scan unaccounted (persists unaccounted-seen.json + surfaces consecutive >=2 degraded notices).
    unaccounted_entries = scan_unaccounted(
        cat,
        cat.decisions_dir,
        degraded_items=merged_notices,
        now=ports.clock.utc_now(),
    )

    has_strict_new_alarm = any(
        a.get("kind") == "missing_required"
        or (cat.groups.get(str(a.get("group"))) is not None and cat.groups[str(a.get("group"))].criticality == "critical")
        for a in new_alarms
    )
    has_degraded = any(n.get("code") in DEGRADED_NOTICE_CODES for n in merged_notices)

    if has_strict_new_alarm:
        run_outcome = "alarm"
        exit_code = EXIT_ALARM
    elif critical_failures:
        run_outcome = "failed"
        exit_code = EXIT_FAILED
    elif has_degraded:
        run_outcome = "degraded"
        exit_code = 0
    else:
        run_outcome = "ok"
        exit_code = 0

    finished_dt = ports.clock.utc_now()
    entry.update(
        outcome=run_outcome,
        finished_at=iso(finished_dt),
        seconds=round(time.monotonic() - clock, 1),
        snapshot=names[0] if len(names) == 1 else name,
        snapshots=names,
        failures=critical_failures,
        notices=merged_notices,
        alarms=new_alarms,
        thinning=thinning_info,
        problems=problems,
        cleaned=cleaned,
        reconciled_deletes=len(reconciled),
        unaccounted_count=len(unaccounted_entries),
        groups=lines,
    )

    # First record last-run / runs.jsonl (without advancing last-success yet until full verdict confirms state != red).
    verdict_pre = evaluate_health(
        cat,
        root,
        ports.systemd,
        finished_dt,
        decisions_dir=cat.decisions_dir,
        published_by_tier=tier,
        extra_notices=merged_notices,
        unaccounted=unaccounted_entries,
        last_thinned_by_domain=thinned_ts,
    )
    allow_ls = (run_outcome in ("ok", "degraded")) and (verdict_pre.state in ("ok", "degraded"))
    record_run(root, entry, allow_last_success=allow_ls)

    # Re-evaluate with updated last-run/last-success/runs.jsonl and publish health.json atomically under run.lock!
    verdict = evaluate_health(
        cat,
        root,
        ports.systemd,
        finished_dt,
        decisions_dir=cat.decisions_dir,
        published_by_tier=tier,
        extra_notices=merged_notices,
        unaccounted=unaccounted_entries,
        last_thinned_by_domain=thinned_ts,
    )
    publish_health(verdict, root)

    # N-10 backup-due rings: renew strictly AFTER the vouching owner receipts are durably fsynced, own tier first.
    if run_outcome in ("ok", "degraded"):
        vouched_keys: list[str] = [tier]
        if tier == "daily":
            vouched_keys.append("15m")
        second_disk_info = entry.get("git_second_disk")
        if isinstance(second_disk_info, dict) and second_disk_info.get("snapshot"):
            vouched_keys.append("k-second")
        durable_paths: list[Path] = [
            root / "receipts" / "runs.jsonl",
            root / "receipts" / "last-run.json",
            *(zones_["snapshots"].container / u / "receipt.json" for u in names),
        ]
        if isinstance(second_disk_info, dict) and second_disk_info.get("snapshot"):
            sec_root = git_second_root(cat)
            if sec_root is not None:
                durable_paths.append(sec_root / "snapshots" / str(second_disk_info["snapshot"]) / "receipt.json")
        _fsync_durable_paths(durable_paths)
        entry["due_rings"] = _call_due_ring(
            ports,
            cat,
            vouched_keys,
            writer_unit=f"job:wsl-backup-{tier}",
            receipt_ref=f"snapshot:{entry['snapshot']}",
            finished_at=finished_dt,
        )

    print(
        f"wsl-backup {tier} {name} {run_outcome} {entry['seconds']}s · "
        + " · ".join(f"{g} {line}" for g, line in entry["groups"].items())
        + f" · thinned {len(removed)}"
        + (f" · paused {','.join(tplan['paused_domains'])}" if tplan["paused_domains"] else "")
        + (f" · FAILURES: {'; '.join(critical_failures)}" if critical_failures else "")
        + (f" · notices {len([n for n in merged_notices if n.get('code') in DEGRADED_NOTICE_CODES])}" if has_degraded else "")
        + (f" · ALARM: {'; '.join(a['detail'] for a in new_alarms)}" if new_alarms else "")
    )
    return exit_code, entry


def _pack_unit(
    cat: Catalog,
    tier: str,
    unit: str,
    assets: list[Asset],
    started: datetime,
    clock: float,
    zones_: dict[str, Zone],
    previous: dict[str, Any],
    snaps: list[dict[str, Any]],
    ports: BackupPorts,
    unchanged: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[str], list[dict[str, Any]], list[dict[str, Any]]]:
    tmpdir = zones_["tmp"].container / f".tmp-{unit}-{os.getpid()}"
    final = zones_["snapshots"].container / unit
    tmpdir.mkdir()
    now_iso = iso(started)
    receipt: dict[str, Any] = {
        "tool": "oc-backup",
        "schema": "backup-snapshot/1",
        "version": 2,
        "snapshot": unit,
        "tier": tier,
        "started_at": now_iso,
        "host": socket.gethostname(),
        "home": str(cat.home),
        "commit": _tool_commit(),
        "groups": {},
    }
    critical_failures: list[str] = []
    notices: list[dict[str, Any]] = []

    for asset in assets:
        gname = asset.group
        try:
            if asset.kind == "tree":
                base = (
                    _find_delta_base(snaps, gname, tier, started, expected_fingerprint=catalog_fingerprint(asset))
                    if asset.delta
                    else None
                )
                result = pack_tree_group(
                    cat,
                    asset,
                    tmpdir,
                    zones_,
                    previous,
                    base,
                    unit,
                    library_settings=ports.library_settings,
                    now_iso=now_iso,
                )
            elif asset.kind == "nodes":
                result = pack_nodes_group(cat, asset, tmpdir)
            elif asset.kind == "rebuild":
                result = pack_rebuild_group(cat, asset, tmpdir, ports.sudo_read, now_iso=now_iso)
            elif asset.kind == "git":
                result = pack_git_group(
                    cat, gname, asset.raw, tmpdir, zones_, previous.get("git") or {}, asset=asset, now_iso=now_iso
                )
            else:
                result = pack_sqlite_group(
                    cat, asset, tmpdir, zones_, previous, tier, unit, zones_["snapshots"].container
                )
        except NoRoomError as error:
            result = {
                "status": "failed",
                "title": asset.title,
                "error": f"{type(error).__name__}: {error}"[:400],
                "no_room": True,
                "notices": [],
            }
            critical_failures.append(f"{gname}: {result['error']}")
        except (OSError, SnapshotError, sqlite3.Error, tarfile.TarError, GuardError) as error:
            result = {
                "status": "failed",
                "title": asset.title,
                "error": f"{type(error).__name__}: {error}"[:400],
                "notices": [],
            }
            if asset.criticality == "critical":
                critical_failures.append(f"{gname}: {result['error']}")
            else:
                notice_path = (
                    str(asset.resolved_root / asset.sources[0])
                    if asset.kind == "sqlite" and asset.resolved_root is not None and asset.sources
                    else str(asset.resolved_root or gname)
                )
                notices.append(
                    ItemNotice(
                        code="degraded_capture",
                        group=gname,
                        path=notice_path,
                        detail=result["error"],
                        first_seen=now_iso,
                    ).to_dict()
                )
        else:
            if result.get("status") != "ok":
                if asset.criticality == "critical" or result.get("no_room"):
                    critical_failures.append(f"{gname}: {result.get('error') or result.get('status')}")
                else:
                    notice_path = (
                        str(asset.resolved_root / asset.sources[0])
                        if asset.kind == "sqlite" and asset.resolved_root is not None and asset.sources
                        else str(asset.resolved_root or gname)
                    )
                    notices.append(
                        ItemNotice(
                            code="degraded_capture",
                            group=gname,
                            path=notice_path,
                            detail=str(result.get("error") or result.get("status")),
                            first_seen=now_iso,
                        ).to_dict()
                    )
            notices.extend(result.get("notices") or [])
            if gname == "K":
                for src, miss in (result.get("missed_repositories") or {}).items():
                    if int(miss.get("consecutive", 1)) >= 2:
                        critical_failures.append(
                            f"K: {Path(src).name} missed on {miss['consecutive']} consecutive runs: {miss.get('error', '')}"
                        )
        receipt["groups"][gname] = result

    receipt["groups"].update(unchanged or {})
    receipt["depends_on"] = sorted(
        {g.get("base") for g in receipt["groups"].values() if g.get("base") and g["base"] != unit}
        | {g.get("held_in") for g in receipt["groups"].values() if g.get("held_in") and g["held_in"] != unit}
    )

    # Preview shrink_alarms + credits BEFORE atomic publish (commit=False).
    alarms, reset_notices, deltas = shrink_alarms(
        receipt, previous, cat, decisions_dir=cat.decisions_dir, snap_id=unit, commit_credits=False
    )
    notices.extend(reset_notices)
    credits_applied_all = sorted({cid for d in deltas.values() for cid in d.credit_ids})
    if credits_applied_all:
        receipt["shrink_credits_applied"] = credits_applied_all
    receipt["alarms"] = alarms
    receipt["notices"] = notices
    receipt["finished_at"] = iso(ports.clock.utc_now())
    receipt["seconds"] = round(time.monotonic() - clock, 1)

    write_json_new(tmpdir / "receipt.json", receipt)
    _publish_snapshot(tmpdir, final)

    # Commit high-water / applied_in_snapshot strictly AFTER atomic snapshot publish (§5.5, C14)!
    for gname, delta in deltas.items():
        if delta.removed_files > 0 or delta.removed_bytes > 0 or delta.credit_ids:
            since_iso = str((previous.get("started_by_group") or {}).get(gname) or "")
            consume_shrink_credits(gname, since_iso, unit, cat.decisions_dir, cat=cat, commit=True)

    return receipt, critical_failures, notices, alarms


# @beacon[
#   id=backup@prune_now,
#   slice_labels=opc-backup,opc-stores,
#   kind=ast,
#   comment=CLI entry behind oc.sh backup prune (--dry-run | --apply): loads Catalog-filtered latched domain alarms via load_alarms (--dry-run) or reconciles legacy/superseded alarms via reconcile_alarms (--apply) and pins degraded snapshots from active (non-retired) health.json notices, plans per-domain thinning via plan_thinning, and when --apply holds run.lock removes only unlatched expired snapshots via guarded_delete.,
# ]
def prune_now(
    cat: Catalog,
    ports: BackupPorts | None = None,
    *,
    apply: bool = False,
) -> tuple[int, dict[str, Any]]:
    """Plan or apply unconditional per-domain retention thinning (§5.1)."""
    ports = ports or default_ports()
    zones_ = zones(cat)
    root = zones_["snapshots"].root

    def _pinned_from_health() -> dict[str, list[str]]:
        health_path = root / "receipts" / "health.json"
        ph = (read_json(health_path) or {}) if health_path.exists() else {}
        pins: dict[str, list[str]] = {}
        for n in (ph.get("notices") or []) if isinstance(ph, dict) else []:
            if (
                isinstance(n, dict)
                and not is_retired_group(cat, n.get("group"))
                and n.get("code") in DEGRADED_NOTICE_CODES
                and n.get("pinned_snapshot")
            ):
                pins.setdefault(str(n["pinned_snapshot"]), []).append(f"{n.get('group')}:{n.get('code')}")
        return pins

    if not apply:
        alarms = load_alarms(root, cat)
        plan = plan_thinning(
            list_snapshots(root),
            cat,
            tz=ports.clock.local_now().tzinfo,
            latched_domains=set(alarms.keys()),
            pinned_snapshots=_pinned_from_health(),
        )
        return 0, plan

    with run_lock(cat, True, "prune") as lock:
        if lock["busy"]:
            raise GuardError("a backup run is in progress; try again in a minute")
        now_dt = ports.clock.utc_now()
        alarms = reconcile_alarms(root, cat, now_dt)
        latched = set(alarms.keys())
        plan = plan_thinning(
            list_snapshots(root),
            cat,
            tz=ports.clock.local_now().tzinfo,
            latched_domains=latched,
            pinned_snapshots=_pinned_from_health(),
        )
        removed, problems = apply_thinning(cat, plan, zones_)
        thinned_ts = {
            d: iso(now_dt) for d in cat.retention_domains if not d.startswith("library-") and d not in latched
        }
        verdict = evaluate_health(
            cat, root, ports.systemd, now_dt, decisions_dir=cat.decisions_dir, last_thinned_by_domain=thinned_ts
        )
        publish_health(verdict, root)
    return 0, {"removed": removed, "problems": problems, "paused_domains": plan["paused_domains"]}


# ---------------------------------------------------------------- Library (credential scrubbing & rotation)


def _json_leaves(obj: Any, path: tuple[str, ...] = ()) -> Any:
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _json_leaves(v, path + (str(k),))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _json_leaves(v, path + (str(i),))
    else:
        yield path, obj


class SecretSet:
    def __init__(self) -> None:
        self.values: dict[bytes, str] = {}

    def add(self, value: Any, label: str) -> None:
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
                self.add(value[len(scheme) :], label)

    def mine(self, data: bytes, label: str, raw: bool = False) -> None:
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
            for line in lines[:1] + lines[len(lines) // 2 : len(lines) // 2 + 1] + lines[-1:]:
                self.add(line, f"{label}:private-key")

    def needles(self) -> list[tuple[bytes, str]]:
        return sorted(self.values.items(), key=lambda item: -len(item[0]))

    def by_source(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for label in self.values.values():
            source = label.split(":")[0] + ":" + label.split(":")[1] if label.count(":") else label
            out[source] = out.get(source, 0) + 1
        return out


def _scrub(data: bytes, needles: list[tuple[bytes, str]], mask: bool = True) -> tuple[bytes, dict[str, int]]:
    counts: dict[str, int] = {}
    for needle, label in needles:
        found = data.count(needle)
        if found:
            counts[label] = counts.get(label, 0) + found
            if mask:
                data = data.replace(needle, (REDACTED + b"#" * len(needle))[: len(needle)])
    return data, counts


def _add_counts(total: dict[str, int], more: dict[str, int] | None) -> dict[str, int]:
    for label, count in (more or {}).items():
        total[label] = total.get(label, 0) + count
    return total


def _count_chunk(buf: bytes, tail: bytes, needles: list[tuple[bytes, str]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for needle, label in needles:
        found = buf.count(needle) - (tail.count(needle) if tail else 0)
        if found > 0:
            counts[label] = counts.get(label, 0) + found
    return counts


def _scan_stream(chunks: Any, needles: list[tuple[bytes, str]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    tail = b""
    keep = max((len(n) for n, _ in needles), default=1) - 1
    for chunk in chunks:
        buf = tail + chunk
        _add_counts(counts, _count_chunk(buf, tail, needles))
        tail = buf[-keep:] if keep else b""
    return counts


def _gz_chunks(path: str, size: int = 16 << 20) -> Any:
    with gzip.open(path, "rb") as handle:
        for block in iter(lambda: handle.read(size), b""):
            yield block


def _scan_gz_job(job: tuple[str, list[tuple[bytes, str]]]) -> tuple[str, dict[str, int]]:
    path, needles = job
    return path, _scan_stream(_gz_chunks(path), needles)


def _scan_range_job(job: tuple[str, int, int, list[tuple[bytes, str]]]) -> dict[str, int]:
    path, start, end, needles = job
    keep = max((len(n) for n, _ in needles), default=1) - 1
    with open(path, "rb") as handle:
        handle.seek(start)
        buf = handle.read(end - start + keep)
    counts: dict[str, int] = {}
    for needle, label in needles:
        found = buf.count(needle) - buf[end - start :].count(needle)
        if found > 0:
            counts[label] = counts.get(label, 0) + found
    return counts


def scan_files(paths: Sequence[Path | str], needles: list[tuple[bytes, str]], workers: int = 8, gz: bool = True) -> dict[str, dict[str, int]]:
    if not needles or not paths:
        return {Path(p).name: {} for p in paths}
    if gz:
        with _pool(min(workers, len(paths))) as pool:
            return {Path(p).name: c for p, c in pool.map(_scan_gz_job, [(str(p), needles) for p in paths])}
    out: dict[str, dict[str, int]] = {}
    chunk = 64 << 20
    for path in paths:
        size = os.path.getsize(path)
        jobs = [(str(path), offset, min(offset + chunk, size), needles) for offset in range(0, size, chunk)] or []
        counts: dict[str, int] = {}
        with _pool(workers) as pool:
            for part in pool.map(_scan_range_job, jobs):
                _add_counts(counts, part)
        out[Path(path).name] = counts
    return out


def _sqlite_scan_job(job: tuple[str, str, list[str], int | None, int | None, list[tuple[bytes, str]], bool]) -> tuple[str, dict[str, int], dict[str, list[Any]]]:
    path, table, columns, lo, hi, needles, want_rows = job
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True)
    con.text_factory = bytes
    counts: dict[str, int] = {}
    hits: dict[str, list[Any]] = {}
    rows: list[Any] = []
    size = 0
    cols = ", ".join(f'"{c}"' for c in columns)
    rowid = "rowid, " if lo is not None else "NULL, "
    sql = f'SELECT {rowid}{cols} FROM "{table}"' + (" WHERE rowid BETWEEN ? AND ?" if lo is not None else "")

    def flush() -> None:
        found = _count_chunk(b"\0".join(v for r in rows for v in r[1:] if isinstance(v, bytes)), b"", needles)
        _add_counts(counts, found)
        if found and want_rows:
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


def sqlite_secret_counts(path: Path | str, needles: list[tuple[bytes, str]], workers: int = 8, rows: bool = False) -> Any:
    if not needles:
        return ({}, {}) if rows else {}
    con = sqlite3.connect(f"file:{urllib.parse.quote(str(path))}?mode=ro", uri=True)
    jobs: list[Any] = []
    try:
        for schema, table, tbl_type, _ncol, wr, _strict in con.execute("PRAGMA table_list").fetchall():
            if schema != "main" or tbl_type != "table" or table.startswith("sqlite_"):
                continue
            columns = [r[1] for r in con.execute(f'PRAGMA table_info("{table}")')]
            if not columns:
                continue
            if wr:
                jobs.append((str(path), table, columns, None, None, needles, rows))
                continue
            lo, hi = con.execute(f'SELECT min(rowid), max(rowid) FROM "{table}"').fetchone()
            if lo is None:
                continue
            parts = max(1, min(workers, (hi - lo) // 20000 + 1))
            step = (hi - lo) // parts + 1
            jobs += [
                (str(path), table, columns, lo + i * step, min(hi, lo + (i + 1) * step - 1), needles, rows)
                for i in range(parts)
            ]
    finally:
        con.close()
    out: dict[str, dict[str, int]] = {}
    where: dict[str, dict[str, list[Any]]] = {}
    with _pool(workers) as pool:
        for table, counts, hits in pool.map(_sqlite_scan_job, jobs):
            if counts:
                _add_counts(out.setdefault(table, {}), counts)
            for key, rowids in hits.items():
                where.setdefault(table, {}).setdefault(key, []).extend(rowids)
    return (out, where) if rows else out


def _omitted(name: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatchcase(name, p) for p in patterns)


def _rules_admits(name: str, rules: dict[str, Any]) -> bool:
    scope_sources = rules.get("scope_sources")
    if scope_sources is not None:
        if not scope_admits_member(scope_sources, rules.get("scope_excludes") or (), name):
            return False
    return not _omitted(name, rules["omit"])


def _library_member(name: str, data: bytes, rules: dict[str, Any]) -> tuple[bytes, dict[str, int]] | None:
    if not _rules_admits(name, rules):
        return None
    counts: dict[str, int] = {}
    if rules["mask"] and name.endswith(".json") and len(data) <= MINE_JSON_MAX:
        local_sec = SecretSet()
        local_sec.mine(data, f"{rules['group']}:{name}")
        extra = [(v, label) for v, label in local_sec.needles() if v not in rules["known"]]
        if extra:
            data, found = _scrub(data, extra)
            _add_counts(counts, found)
    data, found = _scrub(data, rules["needles"], rules["mask"])
    return data, _add_counts(counts, found)


def _library_tar_job(job: tuple[str, str | None, set[str] | None, dict[str, Any], int]) -> dict[str, Any]:
    from .vault import _HashWriter

    source, out, wanted, rules, level = job
    stats: dict[str, Any] = {"files": 0, "raw_bytes": 0, "omitted": [], "masked": {}}
    collected: list[tuple[dict[str, Any], bytes]] = []

    def handle(tar_out: tarfile.TarFile | None) -> None:
        with tarfile.open(source, "r:gz") as tar:
            for member in tar:
                if wanted is not None and not (member.isfile() and member.name in wanted):
                    continue
                if member.isfile():
                    if not _rules_admits(member.name, rules):
                        stats["omitted"].append(member.name)
                        continue
                    extracted = tar.extractfile(member)
                    data = extracted.read() if extracted is not None else b""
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
                    if tar_out is None:
                        collected.append(
                            (
                                {
                                    "name": info.name,
                                    "mode": info.mode,
                                    "uid": info.uid,
                                    "gid": info.gid,
                                    "uname": info.uname,
                                    "gname": info.gname,
                                    "mtime": info.mtime,
                                    "pax": dict(info.pax_headers),
                                },
                                data,
                            )
                        )
                    else:
                        tar_out.addfile(info, io.BytesIO(data))
                elif member.islnk():
                    if not _rules_admits(member.name, rules) or not _rules_admits(member.linkname, rules):
                        stats["omitted"].append(member.name)
                    elif tar_out is not None:
                        tar_out.addfile(member)
                elif not _rules_admits(member.name, rules):
                    stats["omitted"].append(member.name)
                elif tar_out is not None:
                    tar_out.addfile(member)

    if out is None:
        handle(None)
        stats["collected"] = collected
        return stats
    with open(out, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, tarfile.open(
            fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT
        ) as tar_out:
            handle(tar_out)
        raw.flush()
        os.fsync(raw.fileno())
    stats.update(file=Path(out).name, bytes=writer.bytes, sha256=writer.sha.hexdigest())
    return stats


def _write_tar(out: Path, members: list[tuple[dict[str, Any], bytes]], level: int) -> dict[str, Any]:
    from .vault import _HashWriter

    with open(out, "xb") as raw:
        writer = _HashWriter(raw)
        with gzip.GzipFile(fileobj=writer, mode="wb", compresslevel=level, mtime=0) as packed, tarfile.open(
            fileobj=packed, mode="w|", format=tarfile.PAX_FORMAT
        ) as tar:
            for fields, data in members:
                info = tarfile.TarInfo(fields["name"])
                info.mode, info.uid, info.gid = fields["mode"], fields["uid"], fields["gid"]
                info.uname, info.gname, info.mtime, info.size = (
                    fields["uname"],
                    fields["gname"],
                    fields["mtime"],
                    len(data),
                )
                info.pax_headers = {k: v for k, v in fields.get("pax", {}).items() if k not in ("size", "path")}
                tar.addfile(info, io.BytesIO(data))
        raw.flush()
        os.fsync(raw.fileno())
    return {"file": Path(out).name, "bytes": writer.bytes, "sha256": writer.sha.hexdigest()}


def _library_sources(snaps: list[dict[str, Any]]) -> dict[str, tuple[dict[str, Any], dict[str, Any]]]:
    out: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
    for snap in reversed(snaps):
        for group, result in ((snap["receipt"] or {}).get("groups") or {}).items():
            if group in out or not is_clean_group_receipt(result) or not result.get("packed"):
                continue
            if group == "C" and result.get("mode") != "full":
                continue
            out[group] = (snap, result)
    return out


def _rules(cat: Catalog, group: str, sec: SecretSet, mask_extra: Sequence[str] = ()) -> dict[str, Any]:
    asset = cat.groups.get(group)
    lib = asset.library if asset is not None else {}
    none_mode = cat.library_credentials == "none"
    out: dict[str, Any] = {
        "group": group,
        "omit": list(lib.get("omit", [])) + list(mask_extra) if none_mode else list(mask_extra),
        "mask": none_mode,
        "needles": sec.needles(),
        "known": set(sec.values),
    }
    if asset is not None and group == "C":
        out["scope_sources"] = tuple(asset.effective_sources)
        out["scope_excludes"] = tuple(asset.effective_excludes)
    return out


# @beacon[
#   id=backup@collect_library_secrets,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Collects known secret values into memory only from newest local snapshots (A, H, I, Group C declared tree mcp.json reads governed by asset_admits_member, and staged B credential tables) for best-effort Library scrubbing.,
# ]
def collect_library_secrets(
    cat: Catalog,
    sources: dict[str, tuple[dict[str, Any], dict[str, Any]]],
    zl: dict[str, Zone],
) -> tuple[SecretSet, Path | None, list[str]]:
    sec = SecretSet()
    problems: list[str] = []
    staged: Path | None = None
    for group in ("A", "H", "I"):
        if group not in sources:
            continue
        snap, result = sources[group]
        lib = cat.groups[group].library if group in cat.groups else {}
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
                        extracted = tar.extractfile(member)
                        data = extracted.read() if extracted is not None else b""
                        sec.mine(data, f"{group}:{member.name}", raw=_omitted(member.name, raw))
            except (OSError, tarfile.TarError, EOFError) as error:
                problems.append(f"{group}: {snap['name']}/{item['file']} could not be read for its secrets: {error}")
    asset_c = cat.groups.get("C")
    if asset_c is not None and asset_c.kind == "tree":
        c_root = group_root(cat, asset_c)
        listing = walk_tree(c_root, asset_c.effective_sources, asset_c.effective_excludes)
        for rel in sorted(listing["files"]):
            if os.path.basename(rel) != "mcp.json" or not asset_admits_member(asset_c, rel):
                continue
            member = listing["files"][rel]
            if int(member.get("size") or 0) > MINE_JSON_MAX:
                continue
            try:
                sec.mine(Path(member["path"]).read_bytes(), f"C:{rel}")
            except OSError as error:
                problems.append(f"C: {member['path']}: {error}")
    if "B" in sources:
        snap, _result = sources["B"]
        try:
            staged = _stage_packed_db(cat, snap, "B", zl["stage"])
        except (OSError, SnapshotError) as error:
            problems.append(f"B: could not be staged to read its credential tables: {error}"[:300])
            return sec, None, problems
        con = sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)
        try:
            b_empty = set((cat.groups["B"].library or {}).get("empty_tables") or ())
            if "credential" in b_empty:
                for cid, value in con.execute("SELECT id, value FROM credential"):
                    if isinstance(value, str):
                        before = len(sec.values)
                        sec.mine(value.encode(), f"B:credential:{cid}")
                        if len(sec.values) == before:
                            sec.add(value, f"B:credential:{cid}")
            for table in ("account", "control_account"):
                if table in b_empty:
                    for row in con.execute(f'SELECT access_token, refresh_token FROM "{table}"'):
                        for value in row:
                            sec.add(value, f"B:{table}")
        finally:
            con.close()
    return sec, staged, problems


# @beacon[
#   id=backup@library_scrub_sqlite,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Best-effort Library SQLite scrubber on Linux staging: PRAGMA secure_delete=ON, empties configured credential tables, masks known secret values in rows, VACUUM INTO a clean file, quick_check, and SQL+raw verification.,
# ]
def library_scrub_sqlite(
    cat: Catalog,
    group: str,
    staged: Path,
    sec: SecretSet,
    out_dir: Path,
    zl: dict[str, Zone],
    workers: int,
) -> dict[str, Any]:
    asset = cat.groups[group]
    lib = asset.library or {}
    item: dict[str, Any] = {"status": "ok", "emptied": {}, "masked": {}}
    vacuumed = zl["stage"].container / f"{group}-{os.getpid()}-{secrets.token_hex(4)}.sqlite3"
    needles = sec.needles()
    started = time.monotonic()
    try:
        con = sqlite3.connect(staged)
        try:
            con.execute("PRAGMA secure_delete=ON")
            for table in lib.get("empty_tables", []):
                item["emptied"][table] = con.execute(f'DELETE FROM "{table}"').rowcount
            con.commit()
            _, where = sqlite_secret_counts(staged, needles, workers, rows=True)
            for table, places in where.items():
                for key, rowids in places.items():
                    column, index = key.split("\0")
                    needle, label = needles[int(index)]
                    if None in rowids:
                        item.setdefault("unmasked", []).append(f"{table}.{column}:{label}")
                        continue
                    mask = (REDACTED + b"#" * len(needle))[: len(needle)].decode()
                    con.executemany(
                        f'UPDATE "{table}" SET "{column}" = replace("{column}", ?, ?) WHERE rowid = ?',
                        [(needle.decode("utf-8"), mask, r) for r in sorted(set(rowids))],
                    )
                    item["masked"][f"{table}.{column}:{label}"] = len(set(rowids))
            con.commit()
            item["scrub_seconds"] = round(time.monotonic() - started, 1)
            usage = os.statvfs(zl["stage"].container)
            need = os.path.getsize(staged) + int(cat.stage_reserve_bytes)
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
        found = sum(sum(c.values()) for c in item["check_sql"].values()) + sum(item["check_raw"].values())
        item.update(clean=not found, found=found, checked=True)
        item["bytes"] = os.path.getsize(vacuumed)
        item["packed"] = [gzip_file(vacuumed, out_dir / f"{group}.sqlite3.gz", asset.level, cat)]
        item["seconds_to_pack"] = round(time.monotonic() - started, 1)
    finally:
        _drop_staged([vacuumed], cat, zl["stage"])
    return item


def _check_item(item: dict[str, Any], out_dir: Path, needles: list[tuple[bytes, str]], workers: int) -> dict[str, Any]:
    found = scan_files([out_dir / p["file"] for p in item.get("packed") or []], needles, workers)
    item["check"] = {name: counts for name, counts in found.items() if counts}
    item["found"] = sum(sum(c.values()) for c in found.values())
    return item


class _LibraryCDependencyError(SnapshotError):
    """A named dependency failed to read; its identity still requires protection."""

    def __init__(self, base: str, message: str) -> None:
        super().__init__(message)
        self.base = base


def _library_c_payload(cat: Catalog, snap: dict[str, Any]) -> dict[str, int]:
    """Check packed bytes with the existing workers and return regular-file membership."""
    item = ((snap.get("receipt") or {}).get("items") or {}).get("C") or {}
    packed = item.get("packed")
    if not is_clean_group_receipt(item) or not isinstance(packed, list) or not packed:
        raise SnapshotError(f"{snap['name']}: no clean packed C item")
    _verify_packed(snap["path"], packed)
    jobs = [(str(snap["path"] / p["file"]), cat, zones(cat)["stage"], "C")
            for p in packed if p["file"].endswith(".tar.gz")]
    if not jobs:
        raise SnapshotError(f"{snap['name']}: no C tar payload")
    with _pool(min(cat.gzip_workers, len(jobs))) as pool:
        results = list(pool.map(_verify_tar_job, jobs))
    verdict = _tar_verdict(cat, "C", results, DefaultLibrarySettingsPort(), {
        "files": item.get("changed", item.get("files")), "bytes": item.get("raw_bytes")})
    if verdict["status"] != "ok":
        raise SnapshotError(f"{snap['name']}: {verdict.get('error') or 'C tar integrity was not checked'}")
    members: dict[str, int] = {}
    for result in results:
        if result["error"]:
            raise SnapshotError(f"{snap['name']}: {result['error']}")
        if set(members) & set(result["members"]):
            raise SnapshotError(f"{snap['name']}: duplicate C payload members")
        members.update(result["members"])
    return members


# @beacon[
#   id=backup@_library_c_base,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Sole decoder/resolver of receipt.items.C.library_base: absent is legacy/unrecorded, null is a checked self-contained full, and a string resolves only its exact clean compatible weekly full; never infers a predecessor or substitutes another base.,
# ]
def _library_c_base(cat: Catalog, snap: dict[str, Any], cache: dict[str, Any] | None = None) -> dict[str, Any]:
    """Read the one Library dependency fact and validate the full it promises."""
    cache = cache if cache is not None else {}
    if snap["name"] in cache:
        return cache[snap["name"]]
    item = ((snap.get("receipt") or {}).get("items") or {}).get("C") or {}
    if "library_base" not in item:
        return {"kind": "unrecorded", "base": None}
    value = item["library_base"]
    match = LIBRARY_WEEKLY_RE.fullmatch(value) if isinstance(value, str) else None
    if value is not None and (match is None or match[2] != "transcripts" or cat.library_root is None):
        raise SnapshotError(f"{snap['name']}: invalid Library C base {value!r}")

    def failed(message: str) -> SnapshotError:
        return _LibraryCDependencyError(value, message) if isinstance(value, str) else SnapshotError(message)

    if not is_clean_group_receipt(item):
        raise failed(f"{snap['name']}: C item is not clean")
    try:
        manifest = _load_manifest(snap["path"], "C")
        files = manifest["files"]
        if not isinstance(files, dict) or any(
            not isinstance(rel, str) or not isinstance(value, list) or len(value) != 2
            or type(value[0]) is not int or value[0] < 0
            or not isinstance(value[1], (int, float))
            for rel, value in files.items()
        ):
            raise ValueError("invalid target file states")
    except (OSError, ValueError, KeyError, TypeError, EOFError, zlib.error) as error:
        raise failed(f"{snap['name']}: C manifest is unreadable: {error}") from error
    fingerprint = item.get("catalog_fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        raise failed(f"{snap['name']}: C scope fingerprint is missing")
    decoded: dict[str, Any] = {"files": files, "base": None, "fingerprint": fingerprint}
    if value is None:
        members = _library_c_payload(cat, snap)
        if members != {rel: state[0] for rel, state in files.items()}:
            raise SnapshotError(f"{snap['name']}: C full payload does not cover its complete manifest")
        decoded.update(kind="full", members=members)
    elif isinstance(value, str):
        assert match is not None and cat.library_root is not None
        path = cat.library_root / "weekly" / value
        if path.is_symlink():
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value} is a symlink")
        try:
            receipt = read_json(path / "receipt.json")
        except (OSError, ValueError) as error:
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value} is unreadable: {error}") from error
        if not isinstance(receipt, dict) or receipt.get("kind") != "transcripts":
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value} is not a transcript full")
        base = dict(name=value, path=path, receipt=receipt, at=parse_stamp(match[1]), label="transcripts")
        # A weekly item cannot itself depend on another weekly item.
        base_item = (receipt.get("items") or {}).get("C") or {}
        if base_item.get("library_base", "unrecorded") is not None:
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value} is not self-contained")
        try:
            base_read = _library_c_base(cat, base, cache)
        except (SnapshotError, GuardError, OSError) as error:
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value}: {error}") from error
        if base_read["fingerprint"] != fingerprint:
            raise _LibraryCDependencyError(value, f"{snap['name']}: Library C base {value} has an incompatible scope")
        decoded.update(kind="delta", base=base, base_read=base_read)
    else:
        raise SnapshotError(f"{snap['name']}: invalid Library C base {value!r}")
    cache[snap["name"]] = decoded
    return decoded


# @beacon[
#   id=backup@_library_c_state,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Selects identity and state of a compatible published weekly C full through the sole base reader; never uses daily points or staged context state; records damaged candidates rather than certifying them.,
# ]
def _library_c_state(cat: Catalog, ctx: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """Only a compatible durably published weekly full can supply a new daily base."""
    cache: dict[str, Any] = {}
    for snap in reversed(_library_sets(ctx["lib"] / "weekly", LIBRARY_WEEKLY_RE,
                                      problems=ctx.setdefault("c_base_errors", []))):
        if snap["label"] != "transcripts":
            continue
        try:
            if not snap["receipt"] or snap["receipt"].get("kind") != "transcripts":
                raise SnapshotError(f"{snap['name']}: not a readable transcript receipt")
            decoded = _library_c_base(cat, snap, cache)
        except (SnapshotError, GuardError, OSError) as error:
            ctx.setdefault("c_base_errors", []).append(f"{snap['name']}: {error}")
            continue
        if decoded["kind"] == "full" and decoded["fingerprint"] == catalog_fingerprint(cat.groups["C"]):
            return snap, decoded["files"]
    return None


def _verify_library_c(cat: Catalog, snap: dict[str, Any], cache: dict[str, Any]) -> dict[str, Any]:
    """Prove target-only reconstruction from the exact recorded full or own full payload."""
    decoded = _library_c_base(cat, snap, cache)
    if decoded["kind"] == "unrecorded":
        _library_c_payload(cat, snap)
        return {"status": "skipped", "error": "legacy C dependency is unrecorded; reconstruction is not certified"}
    if decoded["kind"] == "delta":
        target = decoded["files"]
        base = decoded["base_read"]["files"]
        required = {rel: state[0] for rel, state in target.items() if base.get(rel) != state}
        members = _library_c_payload(cat, snap)
        if members != required:
            missing = sorted(set(required) - set(members))
            unexpected = sorted(set(members) - set(required))
            raise SnapshotError(
                f"{snap['name']}: C cumulative payload differs from required members "
                f"(missing {missing[:3]}, unexpected {unexpected[:3]})")
    return {"status": "ok", "tree_files": len(decoded["files"]),
            "library_base": decoded["base"]["name"] if decoded["base"] else None}


def _write_c_manifest(tmpdir: Path, state: dict[str, Any], base: str, changed: int) -> dict[str, Any]:
    with open(tmpdir / "C-manifest.json.gz", "xb") as raw, gzip.GzipFile(
        fileobj=raw, mode="wb", compresslevel=6, mtime=0
    ) as packed:
        packed.write(json.dumps({"group": "C", "base": base, "changed": changed, "files": state}, separators=(",", ":")).encode("utf-8"))
    return {
        "file": "C-manifest.json.gz",
        "bytes": os.path.getsize(tmpdir / "C-manifest.json.gz"),
        "sha256": sha256_file(tmpdir / "C-manifest.json.gz"),
    }


# @beacon[
#   id=backup@_library_c_changed,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Builds cumulative C deltas against an exact published weekly full; without a usable full calls the existing full writer inside the daily set, recording null rather than refusing capture or guessing history.,
# ]
def _library_c_changed(cat: Catalog, source: tuple[dict[str, Any], dict[str, Any]], tmpdir: Path, sec: SecretSet, ctx: dict[str, Any], workers: int) -> dict[str, Any]:
    """Pack all current differences from the named weekly full, never from yesterday."""
    snap, result = source
    asset_c = cat.groups["C"]
    base_files = (_load_manifest(snap["path"], "C") or {}).get("files")
    if not isinstance(base_files, dict):
        raise SnapshotError(f"{snap['name']} has no readable C manifest")
    selected = _library_c_state(cat, ctx)
    if selected is None:
        item = _library_c_full(cat, source, tmpdir, sec, ctx, workers)
        if ctx.get("c_base_errors"):
            item["note"] = "Independent daily full; unusable weekly candidates: " + "; ".join(ctx["c_base_errors"])
        return item
    weekly, state = selected
    rules = _rules(cat, "C", sec)
    wanted = {
        rel
        for rel, v in base_files.items()
        if state.get(rel) != [v[0], v[1]]
        and asset_admits_member(asset_c, rel)
        and not _omitted(rel, rules["omit"])
    }
    _verify_packed(snap["path"], result["packed"])
    members: list[tuple[dict[str, Any], bytes]] = []
    stats_all: dict[str, Any] = {"omitted": [], "masked": {}}
    if wanted:
        jobs = [(str(snap["path"] / p["file"]), None, wanted, rules, 6) for p in result["packed"]]
        with _pool(min(workers, len(jobs))) as pool:
            for st_res in pool.map(_library_tar_job, jobs):
                members += st_res["collected"]
                stats_all["omitted"] += st_res["omitted"]
                _add_counts(stats_all["masked"], st_res["masked"])
    members.sort(key=lambda m: m[0]["name"])
    lib_lvl = int(asset_c.raw.get("library_level", 6))
    packed = [_write_tar(tmpdir / "C.tar.gz", members, lib_lvl)]
    new_state = {
        rel: [v[0], v[1]]
        for rel, v in base_files.items()
        if asset_admits_member(asset_c, rel) and not _omitted(rel, rules["omit"])
    }
    packed.append(_write_c_manifest(tmpdir, new_state, snap["name"], len(members)))
    return {
        "status": "ok",
        "library_base": weekly["name"],
        "catalog_fingerprint": catalog_fingerprint(asset_c),
        "from": snap["name"],
        "changed": len(members),
        "tree_files": len(new_state),
        "raw_bytes": sum(len(d) for _, d in members),
        "masked": stats_all["masked"],
        "omitted": len(stats_all["omitted"]),
        "packed": packed,
    }


# @beacon[
#   id=backup@_library_c_full,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Builds a scoped self-contained C payload and target manifest with explicit null Library base and captured catalog fingerprint, for weekly fulls and daily bootstrap alike.,
# ]
def _library_c_full(cat: Catalog, source: tuple[dict[str, Any], dict[str, Any]], tmpdir: Path, sec: SecretSet, ctx: dict[str, Any], workers: int) -> dict[str, Any]:
    """Emit the same explicit self-contained representation for weekly and daily fulls."""
    snap, result = source
    asset_c = cat.groups["C"]
    base_files = (_load_manifest(snap["path"], "C") or {}).get("files")
    if not isinstance(base_files, dict):
        raise SnapshotError(f"{snap['name']} has no readable C manifest")
    rules = _rules(cat, "C", sec)
    _verify_packed(snap["path"], result["packed"])
    state = {
        rel: [v[0], v[1]]
        for rel, v in base_files.items()
        if asset_admits_member(asset_c, rel) and not _omitted(rel, rules["omit"])
    }
    scope_matches = result.get("catalog_fingerprint") == catalog_fingerprint(asset_c)
    if scope_matches and not rules["mask"] and not rules["omit"]:
        packed = [_copy_file(snap["path"] / p["file"], tmpdir / p["file"], p["sha256"]) for p in result["packed"]]
        stats_list: list[dict[str, Any]] = []
        files_count = result.get("files") if result.get("files") is not None else len(state)
        raw_bytes = result.get("bytes")
    else:
        jobs = [(str(snap["path"] / p["file"]), str(tmpdir / p["file"]), None, rules, asset_c.level) for p in result["packed"]]
        with _pool(min(workers, len(jobs))) as pool:
            stats_list = list(pool.map(_library_tar_job, jobs))
        packed = [{k: s[k] for k in ("file", "bytes", "sha256")} for s in stats_list]
        files_count = sum(s["files"] for s in stats_list)
        raw_bytes = sum(s["raw_bytes"] for s in stats_list)
    packed.append(_write_c_manifest(tmpdir, state, snap["name"], len(state)))
    masked: dict[str, int] = {}
    for st_res in stats_list:
        _add_counts(masked, st_res["masked"])
    return {
        "status": "ok",
        "library_base": None,
        "catalog_fingerprint": catalog_fingerprint(asset_c),
        "from": snap["name"],
        "files": files_count,
        "raw_bytes": raw_bytes,
        "masked": masked,
        "omitted": sum(len(s["omitted"]) for s in stats_list),
        "packed": packed,
    }


def _library_nodes(cat: Catalog, source: tuple[dict[str, Any], dict[str, Any]], tmpdir: Path, sec: SecretSet, workers: int) -> dict[str, Any]:
    snap, result = source
    packed = result["packed"][0]
    src = snap["path"] / packed["file"]
    _verify_packed(snap["path"], result["packed"])
    none_mode = cat.library_credentials == "none"
    found = scan_files([src], sec.needles(), workers)[src.name] if none_mode else {}
    if not found:
        return {
            "status": "ok",
            "from": snap["name"],
            "source_name": result.get("source_name"),
            "clean": none_mode,
            "found": 0,
            "packed": [_copy_file(src, tmpdir / packed["file"], packed["sha256"])],
        }
    with gzip.open(src, "rb") as handle:
        data, masked = _scrub(handle.read(), sec.needles())
    return {
        "status": "ok",
        "from": snap["name"],
        "source_name": result.get("source_name"),
        "masked": masked,
        "packed": [_gzip_bytes(data, tmpdir / packed["file"], cat.groups["G"].level)],
    }


def _library_exports(cat: Catalog, source: tuple[dict[str, Any], dict[str, Any]], tmpdir: Path, sec: SecretSet, ctx: dict[str, Any]) -> dict[str, Any]:
    snap, result = source
    prefix = (cat.groups["H"].library or {}).get("exports", "nexus_backups") + "/"
    held: set[tuple[str, Any]] = set()
    for folder in _library_sets(ctx["lib"] / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports")):
        for ename, entry in (((folder["receipt"] or {}).get("items") or {}).get("H", {}).get("exports") or {}).items():
            held.add((ename, entry.get("raw_sha256")))
    held |= ctx.get("exports_held", set())
    _verify_packed(snap["path"], result["packed"])
    rules = _rules(cat, "H", sec)
    exports: dict[str, dict[str, Any]] = {}
    packed: list[dict[str, Any]] = []
    masked: dict[str, int] = {}
    with tarfile.open(snap["path"] / result["packed"][0]["file"], "r:gz") as tar:
        for member in tar:
            if not (member.isfile() and member.name.startswith(prefix)):
                continue
            ename = member.name[len(prefix) :]
            extracted = tar.extractfile(member)
            data = extracted.read() if extracted is not None else b""
            raw_sha = hashlib.sha256(data).hexdigest()
            if "/" in ename or (ename, raw_sha) in held or not EXPORT_FILE_RE.fullmatch(ename + ".gz"):
                continue
            data, counts = _scrub(data, rules["needles"], rules["mask"])
            _add_counts(masked, counts)
            out = _gzip_bytes(data, tmpdir / f"{ename}.gz", 6)
            packed.append(out)
            exports[ename] = {"raw_sha256": raw_sha, "bytes": len(data), "file": out["file"], "masked": counts}
    ctx["exports_held"] = held | {(n, e["raw_sha256"]) for n, e in exports.items()}
    return {"status": "ok", "from": snap["name"], "new": len(exports), "exports": exports, "masked": masked, "packed": packed}


def _library_sqlite(
    cat: Catalog,
    group: str,
    source: tuple[dict[str, Any], dict[str, Any]],
    tmpdir: Path,
    sec: SecretSet,
    zl: dict[str, Zone],
    workers: int,
) -> dict[str, Any]:
    snap, result = source
    packed = result["packed"][0]
    none_mode = cat.library_credentials == "none"
    item: dict[str, Any] = {"status": "ok", "from": snap["name"]}
    if none_mode:
        try:
            staged = _stage_packed_db(cat, snap, group, zl["stage"])
            try:
                started = time.monotonic()
                found_raw = scan_files([staged], sec.needles(), workers, gz=False)[staged.name]
                found_sql = sqlite_secret_counts(staged, sec.needles(), workers)
                item["check_seconds"] = round(time.monotonic() - started, 1)
                dirty = sum(found_raw.values()) + sum(sum(c.values()) for c in found_sql.values())
                if dirty:
                    item.update(found_before_scrub={"raw": found_raw, "sql": found_sql}, scrubbed=True)
                    item.update(library_scrub_sqlite(cat, group, staged, sec, tmpdir, zl, workers))
                    return item
            finally:
                _drop_staged([staged], cat, zl["stage"])
            item.update(clean=True, found=0, check_raw=found_raw, check_sql=found_sql)
        except (OSError, SnapshotError, sqlite3.Error) as error:
            item.update(
                note=f"the scrub could not run ({type(error).__name__}: {error})"[:300] + ": carried as it is",
                checked=True,
                scrubbed=False,
            )
    item["packed"] = [_copy_file(snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])]
    item["bytes"] = result.get("bytes")
    return item


def _library_repository(cat: Catalog, tmpdir: Path, zl: dict[str, Zone]) -> dict[str, Any]:
    assert cat.library_repository is not None
    settings = cat.library_repository
    source = git_path(cat, settings["source"])
    gcfg = {
        "title": "nexus-data repository",
        "repositories": [str(source)],
        "level": settings.get("level", 6),
        "include_ignored": True,
        "capture_witness": True,
    }
    item = pack_git_group(cat, "K", gcfg, tmpdir, zl, {})
    if item.get("missing_required") or item.get("missed_repositories") or str(source) not in item["repositories"]:
        raise SnapshotError(
            f"the Library repository could not be captured: {item.get('missed_repositories') or item.get('missing_required')}"
        )
    checked = _verify_git_group(cat, gcfg, tmpdir, item, zl["git-check"])
    item.update(fsck=checked["fsck"], credentials="Git recovery bytes preserved intact", checked=True)
    capture = item["repositories"][str(source)]["capture"]
    if capture["source_changed"]:
        item["note"] = (
            "The source changed during capture. This copy preserves the captured refs and indexes "
            "with working bytes read during the recorded window; later edits need the next copy."
        )
    return item


def _library_daily_groups(cat: Catalog) -> list[str]:
    """The existing daily membership is shared by construction and clean-set selection."""
    groups = [g for g in ("A", "B", "C", "G", "H", "I") if g in cat.groups]
    if "N" in cat.groups and cat.groups["N"].library.get("daily"):
        groups.append("N")
    return groups


# @beacon[
#   id=backup@library_build_set,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Builds daily, memory, nexus-data, export and weekly sets with existing scope/scrub/clean-item rules; daily C is full or cumulative against its recorded published weekly full; filters all C member types and manifests through the catalog predicate and disables verbatim copying on scope mismatch; daily includes N when configured.,
# ]
def library_build_set(
    cat: Catalog,
    kind: str,
    tmpdir: Path,
    sources: dict[str, tuple[dict[str, Any], dict[str, Any]]],
    sec: SecretSet,
    zl: dict[str, Zone],
    ctx: dict[str, Any],
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Build the existing set membership; C writers return explicit dependency facts."""
    none_mode = cat.library_credentials == "none"
    workers = cat.scan_workers
    items: dict[str, dict[str, Any]] = {}
    failures: list[str] = []
    needles = sec.needles()

    def run_item(group: str, build: Any) -> None:
        started = time.monotonic()
        try:
            item = build()
            if none_mode and item.get("packed") and not item.get("clean") and not item.get("checked"):
                _check_item(item, tmpdir, needles, workers)
            if item.get("found"):
                item["note"] = f"{item['found']} known value(s) still found after the best-effort scrub: moved in"
            if is_clean_group_receipt(item) and not none_mode:
                item["credentials"] = "clear: carried as they are"
        except (OSError, SnapshotError, sqlite3.Error, tarfile.TarError, GuardError, EOFError) as error:
            item = {"status": "failed", "error": f"{type(error).__name__}: {error}"[:400]}
        item["seconds"] = round(time.monotonic() - started, 2)
        items[group] = item
        if not is_clean_group_receipt(item):
            failures.append(f"{group}: {item.get('error')}")

    def tree_item(group: str, extra_omit: Sequence[str] = (), from_group: str | None = None) -> dict[str, Any]:
        snap, result = sources[from_group or group]
        rules = _rules(cat, group, sec, extra_omit)
        if not rules["omit"] and not rules["mask"] and len(result["packed"]) == 1 and not extra_omit:
            packed = result["packed"][0]
            return {
                "status": "ok",
                "from": snap["name"],
                "files": result.get("files"),
                "packed": [_copy_file(snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])],
            }
        _verify_packed(snap["path"], result["packed"])
        stats = _library_tar_job(
            (str(snap["path"] / result["packed"][0]["file"]), str(tmpdir / f"{group}.tar.gz"), None, rules, cat.groups[group].level)
        )
        return {
            "status": "ok",
            "from": snap["name"],
            "files": stats["files"],
            "raw_bytes": stats["raw_bytes"],
            "omitted": len(stats["omitted"]),
            "omitted_names": stats["omitted"][:60],
            "masked": stats["masked"],
            "packed": [{k: stats[k] for k in ("file", "bytes", "sha256")}],
        }

    if kind == "daily":
        for group in _library_daily_groups(cat):
            if group not in cat.groups:
                continue
            if group not in sources:
                items[group] = {"status": "failed", "error": "no good local copy to build from"}
                failures.append(f"{group}: no good local copy to build from")
                continue
            if group == "A":
                run_item("A", lambda: tree_item("A"))
            elif group == "B":
                def build_b() -> dict[str, Any]:
                    snap, result = sources["B"]
                    packed = result["packed"][0]
                    as_is = lambda why=None: dict(
                        {
                            "status": "ok",
                            "from": snap["name"],
                            "packed": [_copy_file(snap["path"] / packed["file"], tmpdir / packed["file"], packed["sha256"])],
                        },
                        **({"note": why, "checked": True} if why else {}),
                    )
                    if not none_mode:
                        return as_is()
                    try:
                        if ctx["b_staged"] is None:
                            raise SnapshotError("no staged copy of B to scrub")
                        item = library_scrub_sqlite(cat, "B", ctx["b_staged"], sec, tmpdir, zl, workers)
                    except (OSError, SnapshotError, sqlite3.Error) as error:
                        return as_is(f"the scrub could not run ({type(error).__name__}: {error})"[:300] + ": carried as it is")
                    item["from"] = snap["name"]
                    return item

                run_item("B", build_b)
            elif group == "N":
                run_item("N", lambda: _library_sqlite(cat, "N", sources["N"], tmpdir, sec, zl, workers))
            elif group == "C":
                run_item("C", lambda: _library_c_changed(cat, sources["C"], tmpdir, sec, ctx, workers))
            elif group == "G":
                run_item("G", lambda: _library_nodes(cat, sources["G"], tmpdir, sec, workers))
            elif group == "H":
                exports = (cat.groups["H"].library or {}).get("exports", "nexus_backups")
                run_item("H", lambda: tree_item("H", extra_omit=[exports, exports + "/*"]))
            elif group == "I":
                run_item("I", lambda: tree_item("I"))
    elif kind == "exports":
        run_item("H", lambda: _library_exports(cat, sources["H"], tmpdir, sec, ctx))
    elif kind == "transcripts":
        run_item("C", lambda: _library_c_full(cat, sources["C"], tmpdir, sec, ctx, workers))
    elif kind == "host":
        run_item("F", lambda: _library_sqlite(cat, "F", sources["F"], tmpdir, sec, zl, workers))
    elif kind == "memory":
        run_item("M", lambda: _library_sqlite(cat, "M", sources["M"], tmpdir, sec, zl, workers))
    elif kind == "repository":
        run_item("K", lambda: _library_repository(cat, tmpdir, zl))
    return items, failures


# @beacon[
#   id=backup@plan_library_thinning,
#   slice_labels=opc-backup,opc-stores,
#   kind=ast,
#   comment=Domain-owned clean Library targets with monthly firsts ended: retains exact C bases including paused points within the normal C union budget; holds the whole available legacy cohort until new coverage fills, then expires old daily identities and drains under independent domain caps; exports never rotate.,
# ]
def plan_library_thinning(
    daily: list[dict[str, Any]],
    weekly: list[dict[str, Any]],
    cat: Catalog,
    tz: Any = None,
    memory: list[dict[str, Any]] | None = None,
    repository: list[dict[str, Any]] | None = None,
    *,
    latched_domains: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Separate normal recovery promises from protected and expired physical inventory."""
    memory = memory or []
    repository = repository or []
    normal: dict[str, list[str]] = {}
    protected: dict[str, list[str]] = {}
    paused = set(latched_domains)
    populations = {"library-daily": daily, "library-weekly": weekly,
                   "library-memory": memory, "library-repository": repository}
    by_name = {s["name"]: s for population in populations.values() for s in population}
    decoded: dict[str, Any] = {}
    cache: dict[str, Any] = {}
    errors: dict[str, str] = {}
    base_names: dict[str, str] = {}

    def mark(target: dict[str, list[str]], name: str, why: str) -> None:
        if name not in by_name:
            return
        target.setdefault(name, []).append(why)
        base = base_names.get(name)
        if base is not None and base in by_name:
            target.setdefault(base, []).append(f"needed by {name}")

    for snap in daily + [s for s in weekly if s["label"] == "transcripts"]:
        if "C" not in cat.groups:
            continue
        try:
            value = _library_c_base(cat, snap, cache)
            decoded[snap["name"]] = value
            if value["base"] is not None:
                base_names[snap["name"]] = value["base"]["name"]
        except (SnapshotError, GuardError, OSError) as error:
            errors[snap["name"]] = str(error)
            if isinstance(error, _LibraryCDependencyError):
                base_names[snap["name"]] = error.base
            mark(protected, snap["name"], f"C dependency unreadable: {error}")
    expected = _library_daily_groups(cat)
    clean_daily = [s for s in daily if s["receipt"] and all(
        is_clean_group_receipt((s["receipt"].get("items") or {}).get(g)) for g in expected)]
    legacy = [s for s in daily if decoded.get(s["name"], {}).get("kind") == "unrecorded"]
    new = [s for s in clean_daily if "C" not in cat.groups or
           decoded.get(s["name"], {}).get("kind") in ("full", "delta")]
    target = cat.retention_domains["library-daily"].keep["daily"]
    c_budget = cat.retention_domains["library-daily"].keep["max_copies"]
    weekly_budget = cat.retention_domains["library-weekly"].keep["max_copies"]

    def c_names(names: set[str]) -> set[str]:
        return {name for name in names if
                "C" in ((by_name[name].get("receipt") or {}).get("items") or {})}

    def admit(snap: dict[str, Any], why: str) -> bool:
        names = set(normal) | {snap["name"]}
        if snap["name"] in base_names:
            names.add(base_names[snap["name"]])
        if len(c_names(names)) > min(c_budget, weekly_budget):
            return False
        mark(normal, snap["name"], why)
        return True

    selected_daily = []
    for snap in reversed(new):
        if len(selected_daily) == target:
            break
        if admit(snap, "daily: among the newest clean new-format sets"):
            selected_daily.append(snap["name"])
    hold = bool(legacy) and len(selected_daily) < target
    if hold:
        for snap in legacy + [s for s in weekly if s["label"] == "transcripts"]:
            mark(protected, snap["name"], "legacy cohort hold: clean new coverage is still filling")
    for domain, population in populations.items():
        upstream = {"library-daily": "ladder", "library-memory": "memory",
                    "library-repository": "git"}
        for snap in population:
            alarm_domain = (("host" if snap["label"] == "host" else "ladder")
                            if domain == "library-weekly" else upstream[domain])
            if not snap["receipt"]:
                mark(protected, snap["name"], "its receipt is unreadable: kept")
            if domain in paused or alarm_domain in paused:
                mark(protected, snap["name"], f"domain {alarm_domain} alarm latched: kept")
    weekly_count = cat.retention_domains["library-weekly"].keep["weekly"]
    for label, group in (("transcripts", "C"), ("host", "F")):
        own = [s for s in weekly if s["label"] == label and
               is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get(group))
               and s["name"] not in errors]
        if weekly_count:
            for snap in reversed(own[-weekly_count:]):
                admit(snap, f"weekly {label}: among the newest clean sets")
    for domain, population, group in (("library-memory", memory, "M"),
                                       ("library-repository", repository, "K")):
        if not population:
            continue
        count = cat.retention_domains[domain].keep["newest"]
        good = [s for s in population if
                is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get(group))]
        if count:
            for snap in good[-count:]:
                mark(normal, snap["name"], f"{domain}: among the newest clean sets")
    keep = {n: normal.get(n, []) + protected.get(n, []) for n in set(normal) | set(protected)}
    remove = []
    deferred = []
    for domain, population in populations.items():
        candidates = sorted((s for s in population if s["name"] not in keep),
                            key=lambda s: (s["at"], s["name"]))
        if not candidates:
            continue
        cap = cat.retention_domains[domain].max_removals_per_run
        remove.extend({"name": s["name"], "zone": domain} for s in candidates[:cap])
        deferred.extend(s["name"] for s in candidates[cap:])
    return {
        "keep": keep,
        "normal_keep": normal,
        "protected_keep": protected,
        "dependency_keep": {n: base for n, base in base_names.items() if n in keep},
        "dependency_counts": {"C": len({base for n, base in base_names.items() if n in keep})},
        "selected_counts": {"daily": len(selected_daily), "C": len(c_names(set(normal)))},
        "protected_counts": {"C": len(c_names(set(protected)))},
        "protected_excess": {"C": max(0, len(c_names(set(keep))) - c_budget)},
        "transition_hold": hold,
        "dependency_errors": errors,
        "paused_domains": sorted(paused),
        "remove": remove,
        "deferred": deferred,
    }


def apply_library_thinning(cat: Catalog, plan: dict[str, Any], zl: dict[str, Zone]) -> tuple[list[str], list[str]]:
    removed: list[str] = []
    problems: list[str] = []
    for item in plan["remove"]:
        zone = zl[item["zone"]]
        try:
            if guarded_delete(zone.container / item["name"], zone, cat):
                removed.append(item["name"])
        except (GuardError, OSError) as error:
            problems.append(f"{item['name']}: {error} (retried at the next run)")
    return removed, problems


def _move_in(tmpdir: Path, final: Path, clock: ClockPort) -> None:
    refuse_in_syncback_window(clock.local_now())
    if os.path.lexists(final):
        raise GuardError(f"{final} already exists: the Library never overwrites")
    final.parent.mkdir(exist_ok=True)
    os.rename(tmpdir, final)


def _in_syncback_window(local: datetime) -> bool:
    """Explicit predicate wrapping refuse_in_syncback_window (catches ONLY SyncBackWindowError)."""
    try:
        refuse_in_syncback_window(local)
    except SyncBackWindowError:
        return True
    return False


# @beacon[
#   id=backup@library_due,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Decides whether hourly Library catch-up should run using an explicit SyncBackWindowError predicate, named check_root error recording, and local calendar-date comparison on library-last-run.json (raising loudly on unreadable/corrupt JSON with zero minutes-since-midnight arithmetic or GuardError swallow).,
# ]
def library_due(cat: Catalog, now_local: datetime, *, problems: list[str] | None = None) -> bool:
    local = now_local.astimezone()
    if (local.hour, local.minute) < (5, 15):
        return False
    if _in_syncback_window(local):
        return False
    try:
        lib = check_root(cat.library_root, LIBRARY_ID, cat)
    except GuardError as error:
        if problems is not None:
            problems.append(f"library_due: {error}")
        return False
    sets = [s for s in _library_sets(lib / "daily", LIBRARY_DAILY_RE) if s["receipt"]]
    if sets and sets[-1]["at"].astimezone(local.tzinfo).date() == local.date():
        extras: list[tuple[str, Any, str]] = []
        if "M" in cat.groups:
            extras.append(("memory", LIBRARY_MEMORY_RE, "M"))
        if cat.library_repository:
            extras.append(("nexus-data", LIBRARY_REPOSITORY_RE, "K"))

        def present(folder: str, pattern: Any, group: str) -> bool:
            good = [
                s
                for s in _library_sets(lib / folder, pattern)
                if is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get(group))
            ]
            return bool(good) and good[-1]["at"].astimezone(local.tzinfo).date() == local.date()

        if all(present(*extra) for extra in extras):
            return False
    last_path = cat.local_root / "receipts" / "library-last-run.json"
    if last_path.exists():
        last = json.loads(last_path.read_text(encoding="utf-8"))
        if not isinstance(last, dict):
            raise GuardError(f"{last_path}: expected JSON object, got {type(last).__name__}")
        if last.get("outcome") == "failed":
            raw_started = last.get("started_at")
            if not isinstance(raw_started, str) or not raw_started.strip():
                raise GuardError(f"{last_path}: failed run record is missing started_at")
            started_dt = datetime.fromisoformat(raw_started.strip().replace("Z", "+00:00"))
            if started_dt.tzinfo is None:
                started_dt = started_dt.replace(tzinfo=timezone.utc)
            if started_dt.astimezone(local.tzinfo).date() == local.date():
                return False
    return True


def _library_line(item: dict[str, Any]) -> str:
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
        bits.append(f"scrubbed {masked} row(s)")
    elif item.get("clean"):
        bits.append("clean")
    if "found" in item:
        bits.append(f"found {item['found']}")
    return " ".join(bits)


def _library_guarded(
    cat: Catalog,
    root: Path,
    ports: BackupPorts,
    *,
    weekly: bool | None = None,
    dry_run: bool = False,
    catch_up: bool = False,
    writer_unit: str | None = None,
) -> tuple[int, dict[str, Any] | None]:
    if catch_up and not library_due(cat, ports.clock.local_now()):
        return 0, None
    started = ports.clock.utc_now().astimezone(timezone.utc)
    entry: dict[str, Any] = {
        "job": "library",
        "set": f"{started.strftime(STAMP)}-library",
        "started_at": iso(started),
        "credentials": cat.library_credentials,
        "dry_run": dry_run,
        "catch_up": catch_up,
    }
    try:
        return _library_locked(
            cat, root, started, entry, weekly, dry_run, ports, writer_unit=writer_unit or "job:wsl-backup-library"
        )
    except Exception as error:  # noqa: BLE001
        entry.update(outcome="failed", error=f"{type(error).__name__}: {error}"[:400], finished_at=iso(ports.clock.utc_now()))
        if not dry_run:
            try:
                record_run(root, entry, "library-", allow_last_success=False)
            except Exception as record_err:
                raise RuntimeError(
                    f"wsl-backup library {entry['set']} FAILED ({entry['error']}); "
                    f"failed to record failure ({type(record_err).__name__}: {record_err})"
                ) from error
        print(f"wsl-backup library {entry['set']} FAILED: {entry['error']}")
        return EXIT_FAILED, entry


# @beacon[
#   id=backup@run_library,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Library job under run.lock (standalone blocking, hourly catch-up non-blocking): publishes scoped/scrubbed daily, memory, nexus-data, exports and weekly receipts before dependency-aware per-domain thinning; only published weekly payload supplies a daily C base; preserves SyncBack refusal, alarm reconciliation, tool commit, due rings and recorded health.,
# ]
def run_library(
    cat: Catalog,
    ports: BackupPorts | None = None,
    *,
    weekly: bool | None = None,
    dry_run: bool = False,
    catch_up: bool = False,
    writer_unit: str | None = None,
) -> tuple[int, dict[str, Any] | None]:
    """Publish before thinning; a staged weekly attempt is never a daily dependency."""
    ports = ports or default_ports()
    if catch_up and not library_due(cat, ports.clock.local_now()):
        return 0, None
    try:
        zones_ = zones(cat)
    except GuardError as error:
        print(f"wsl-backup library FAILED: {error}")
        return EXIT_FAILED, {"outcome": "failed", "error": str(error)}
    root = zones_["snapshots"].root
    started = ports.clock.utc_now().astimezone(timezone.utc)
    wait_lock = not catch_up
    with run_lock(cat, wait_lock, "library") as lock:
        if lock["busy"]:
            entry = {"job": "library", "set": f"{started.strftime(STAMP)}-library", "started_at": iso(started)}
            return _busy_skip(cat, lock, entry, root, f"wsl-backup library {entry['set']}", ports.clock.utc_now(), "library-")
        if catch_up and not library_due(cat, ports.clock.local_now()):
            # Another Library run completed while we waited for the lock: nothing to build, no state written.
            return 0, None
        code, res = _library_guarded(
            cat, root, ports, weekly=weekly, dry_run=dry_run, catch_up=catch_up, writer_unit=writer_unit
        )
        if res is None:
            return 0, None
        if not dry_run:
            verdict = evaluate_health(
                cat, root, ports.systemd, ports.clock.utc_now(), decisions_dir=cat.decisions_dir, published_by_tier="library"
            )
            publish_health(verdict, root)
        return code, res


# @beacon[
#   id=backup@_library_locked,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Durable Library orchestrator under run.lock: serializes item dependency facts in receipt.json before publishing each folder, then computes and records the one dependency-aware plan and delegates removal to the existing guarded apply path.,
# ]
def _library_locked(
    cat: Catalog,
    root: Path,
    started: datetime,
    entry: dict[str, Any],
    weekly: bool | None,
    dry_run: bool,
    ports: BackupPorts,
    *,
    writer_unit: str = "job:wsl-backup-library",
) -> tuple[int, dict[str, Any]]:
    """Write dependency-bearing receipts before publication and report computed retention."""
    clock = time.monotonic()
    title = f"wsl-backup library {entry['set']}"
    try:
        zl = zones(cat, library=True)
    except GuardError as error:
        entry.update(outcome="failed", error=f"{error} (oc.sh backup init creates the Library root)", finished_at=iso(ports.clock.utc_now()))
        if not dry_run:
            record_run(root, entry, "library-", allow_last_success=False)
        print(f"{title} FAILED: {entry['error']}")
        return EXIT_FAILED, entry
    if not dry_run:
        try:
            refuse_in_syncback_window(ports.clock.local_now())
        except GuardError as error:
            entry.update(outcome="refused", expected=True, reason=str(error), finished_at=iso(ports.clock.utc_now()))
            record_run(root, entry, "library-", allow_last_success=False)
            print(f"{title} refused (expected): {error}")
            return 0, entry

    lib = zl["library-daily"].root
    stage = zl["library-stage"].container
    stage.mkdir(exist_ok=True)
    for sub in LIBRARY_FOLDERS:
        (lib / sub).mkdir(exist_ok=True)
    tz = ports.clock.local_now().tzinfo
    snaps = list_snapshots(root)
    sources = _library_sources(snaps)
    stamp = started.strftime(STAMP)
    plan: list[tuple[str, str, str | None, str | None]] = []
    if weekly is not False:
        for label, group in (("transcripts", "C"), ("host", "F")):
            if group not in cat.groups:
                continue
            due = weekly is True or not [
                s
                for s in _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE)
                if s["label"] == label
                and s["receipt"]
                and _week_start(s["at"].astimezone(tz).date()) == _week_start(started.astimezone(tz).date())
            ]
            if due:
                plan.append((label, f"{stamp}-weekly-{label}", "library-weekly", group))
    plan = (
        [p for p in plan if p[0] == "transcripts"]
        + [("daily", f"{stamp}-library", "library-daily", None)]
        + ([("exports", f"{stamp}-exports", None, "H")] if "H" in cat.groups else [])
        + [p for p in plan if p[0] == "host"]
    )
    if "M" in cat.groups:
        plan.append(("memory", f"{stamp}-daily-memory", "library-memory", "M"))
    if cat.library_repository:
        plan.append(("repository", f"{stamp}-daily-nexus", "library-repository", None))

    ctx: dict[str, Any] = {"lib": lib, "b_staged": None}
    entry.update(sets={}, items={}, failures=[], problems=[], moved=[], notes=[])
    clean_sets: dict[str, tuple[str, Path]] = {}
    refused: str | None = None
    try:
        secrets_, ctx["b_staged"], secret_problems = collect_library_secrets(cat, sources, zl)
        entry["secrets"] = {"known": len(secrets_.values), "by_source": secrets_.by_source()}
        entry["notes"] = list(secret_problems)
        for kind, sname, zone_key, needs in plan:
            if needs and needs not in sources:
                entry["failures"].append(f"{kind}: no good local copy of {needs} to build from")
                continue
            tmpdir = stage / f".tmp-{sname}-{os.getpid()}"
            tmpdir.mkdir()
            items, failures = library_build_set(cat, kind, tmpdir, sources, secrets_, zl, ctx)
            entry["failures"] += failures
            if kind == "exports" and not (items.get("H") or {}).get("new"):
                guarded_delete(tmpdir, zl["library-stage"], cat)
                entry["sets"][sname] = {"new": 0}
                continue
            receipt = {
                "tool": "oc-backup",
                "schema": "backup-snapshot/1",
                "version": 2,
                "set": sname,
                "kind": kind,
                "started_at": iso(started),
                "finished_at": iso(ports.clock.utc_now()),
                "credentials": entry["credentials"],
                "commit": _tool_commit(),
                "host": socket.gethostname(),
                "secrets_known": len(secrets_.values),
                "items": items,
            }
            write_json_new(tmpdir / "receipt.json", receipt)
            entry["sets"][sname] = {g: _library_line(i) for g, i in items.items()}
            entry["items"][sname] = items
            final = (zl[zone_key].container if zone_key else lib / "exports" if kind == "exports" else lib / "weekly") / sname
            entry["notes"] += [f"{sname} {g}: {i['note']}" for g, i in items.items() if i.get("note")]
            if dry_run or not any(is_clean_group_receipt(i) for i in items.values()):
                guarded_delete(tmpdir, zl["library-stage"], cat)
                continue
            try:
                _move_in(tmpdir, final, ports.clock)
                entry["moved"].append(sname)
                due_key = LIBRARY_DUE_KEY_BY_KIND.get(kind)
                if due_key and not failures and items and all(is_clean_group_receipt(i) for i in items.values()):
                    clean_sets[due_key] = (sname, final / "receipt.json")
            except SyncBackWindowError as error:
                refused = str(error)
                break
    finally:
        _drop_staged([ctx.get("b_staged")], cat, zl["stage"])

    # Unconditional per-domain Library thinning (only alarmed upstream domains pause; SyncBack refusal skips write).
    entry["thinning"] = {"removed": [], "skipped": None}
    latched_map = reconcile_alarms(root, cat, ports.clock.utc_now())
    if dry_run:
        entry["thinning"]["skipped"] = "a dry run"
    elif refused:
        entry["thinning"]["skipped"] = "refused inside SyncBack window"
    else:
        tplan = plan_library_thinning(
            _library_sets(lib / "daily", LIBRARY_DAILY_RE),
            _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE),
            cat,
            tz,
            memory=_library_sets(lib / "memory", LIBRARY_MEMORY_RE),
            repository=_library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE),
            latched_domains=set(latched_map.keys()),
        )
        entry["thinning"].update(tplan)
        entry["thinning"]["removed"], probs = apply_library_thinning(cat, tplan, zl)
        entry["problems"] += probs

    outcome = "failed" if entry["failures"] else "refused" if refused else "ok"
    finished_dt = ports.clock.utc_now()
    entry.update(
        outcome=outcome,
        finished_at=iso(finished_dt),
        seconds=round(time.monotonic() - clock, 1),
        reason=refused,
        expected=bool(refused and not entry["failures"]),
    )
    if not dry_run:
        record_run(root, {k: v for k, v in entry.items() if k != "items"}, "library-", allow_last_success=(outcome == "ok"))
        vouched_keys = [k for k in LIBRARY_DUE_KEY_ORDER if k in clean_sets]
        if outcome in ("ok", "degraded") and vouched_keys:
            durable_paths = [
                root / "receipts" / "runs.jsonl",
                root / "receipts" / "library-last-run.json",
                *(clean_sets[k][1] for k in vouched_keys),
            ]
            _fsync_durable_paths(durable_paths)
            receipt_ref = ", ".join(f"library:{clean_sets[k][0]}" for k in vouched_keys)
            entry["due_rings"] = _call_due_ring(
                ports,
                cat,
                vouched_keys,
                writer_unit=writer_unit,
                receipt_ref=receipt_ref,
                finished_at=finished_dt,
            )
    print(f"{title} {outcome}{' (dry run)' if dry_run else ''} {entry['seconds']}s · moved {len(entry['moved'])} · rotated {len(entry['thinning']['removed'])}")
    return (EXIT_FAILED if entry["failures"] else 0), entry


# ---------------------------------------------------------------- run_verify (including delete receipts)


def _verify_inline_db(head: bytes, handle: Any, size: int, cat: Catalog, stage_zone: Zone, group: str) -> str:
    usage = os.statvfs(stage_zone.container)
    if usage.f_bavail * usage.f_frsize < size + int(cat.stage_reserve_bytes):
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
        _drop_staged([target], cat, stage_zone)


def _verify_tar_job(job: tuple[str, Catalog, Zone, str]) -> dict[str, Any]:
    path, cat, stage_zone, group = job
    out: dict[str, Any] = {
        "file": Path(path).name,
        "files": 0,
        "bytes": 0,
        "json": 0,
        "lines": 0,
        "torn": 0,
        "bad_json": [],
        "bad_lines": [],
        "databases": {},
        "members": {},
        "error": None,
    }
    try:
        with gzip.open(path, "rb") as gz:
            with tarfile.open(fileobj=gz, mode="r|") as tar:
                for member in tar:
                    if not member.isfile():
                        continue
                    handle = tar.extractfile(member)
                    assert handle is not None
                    out["files"] += 1
                    out["bytes"] += member.size
                    out["members"][member.name] = member.size
                    head = handle.read(16)
                    if head == SQLITE_MAGIC:
                        try:
                            check = _verify_inline_db(head, handle, member.size, cat, stage_zone, group)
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
                        out["torn"] += int(bool(lines[-1]))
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
            for _ in iter(lambda: gz.read(16 << 20), b""):
                pass
    except FileNotFoundError as error:
        out["error"], out["kind"] = f"missing: {error.filename}", "failed"
    except (EOFError, tarfile.TarError, zlib.error, gzip.BadGzipFile) as error:
        out["error"], out["kind"] = f"unreadable: {type(error).__name__}: {error}"[:300], "failed"
    except OSError as error:
        out["error"], out["kind"] = f"could not be read now: {type(error).__name__}: {error}"[:300], "skipped"
    return out


def _sha_job(job: tuple[str, str, str]) -> tuple[str, str, int]:
    key, path, expected = job
    try:
        return key, ("ok" if sha256_file(path) == expected else "mismatch"), os.path.getsize(path)
    except FileNotFoundError:
        return key, "missing", 0
    except OSError as error:
        return key, f"unreadable now: {type(error).__name__}: {error}"[:200], 0


def _verify_db(cat: Catalog, folder: Path, group: str, entry: dict[str, Any], stage_zone: Zone, empty_tables: tuple[str, ...] = ()) -> dict[str, Any]:
    started = time.monotonic()
    staged = _stage_packed_db(cat, {"path": Path(folder), "receipt": None}, group, stage_zone, entry=entry)
    try:
        unpacked = time.monotonic()
        with contextlib.closing(sqlite3.connect(f"file:{urllib.parse.quote(str(staged))}?mode=ro", uri=True)) as db:
            check = db.execute("PRAGMA quick_check").fetchone()[0]
            size = db.execute("PRAGMA page_size").fetchone()[0] * db.execute("PRAGMA page_count").fetchone()[0]
            rows = {t: db.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in empty_tables}
    finally:
        _drop_staged([staged], cat, stage_zone)
    out: dict[str, Any] = {
        "status": "ok",
        "quick_check": check,
        "bytes": size,
        "unpack_seconds": round(unpacked - started, 1),
        "check_seconds": round(time.monotonic() - unpacked, 1),
    }
    problems = [] if check == "ok" else [f"quick_check says {check!r}"[:200]]
    if entry.get("bytes") and int(entry["bytes"]) != size:
        problems.append(f"{size} bytes, the receipt says {entry['bytes']}")
    if any(rows.values()):
        problems.append(f"tables that must be empty hold rows: {rows}")
        out["rows"] = rows
    if problems:
        out.update(status="failed", error="; ".join(problems))
    return out


def _verify_json_gz(path: Path) -> dict[str, Any]:
    """Read one gzipped JSON file once and report raw size, raw SHA-256 and the parsed document.

    A pure JSON + bytes + SHA-256 verifier: it never interprets the document's shape, so Group H's plain
    Workflowy export JSON and a NEXUS envelope are both read here and decoded by their own owner readers.
    """
    with gzip.open(path, "rb") as handle:
        data = handle.read()
    parsed = json.loads(data)
    return {
        "bytes": len(data),
        "parsed": parsed,
        "raw_sha256": hashlib.sha256(data).hexdigest(),
    }


def _same_in_source(cat: Catalog, group: str, rel: str, library_settings: LibrarySettingsPort, bad_lines: int | None = None) -> bool:
    asset = cat.groups.get(group)
    if asset is None:
        return False
    try:
        data = (group_root(cat, asset, library_settings) / rel).read_bytes()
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


def _tar_verdict(cat: Catalog, group: str, results: list[dict[str, Any]], library_settings: LibrarySettingsPort, expect: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "ok",
        "files": sum(r["files"] for r in results),
        "bytes": sum(r["bytes"] for r in results),
        "json": sum(r["json"] for r in results),
        "lines": sum(r["lines"] for r in results),
        "torn": sum(r["torn"] for r in results),
        "databases": sum(len(r["databases"]) for r in results),
    }
    problems: list[str] = []
    warnings: list[str] = []
    for r in results:
        if r["error"]:
            (problems if r.get("kind") == "failed" else warnings).append(f"{r['file']}: {r['error']}")
        for mname, why in r["bad_json"]:
            same = _same_in_source(cat, group, mname, library_settings)
            (warnings if same else problems).append(
                f"{r['file']}: {mname} does not parse ({why})" + (" (nor does the live file)" if same else "")
            )
        for mname, bad in r["bad_lines"]:
            same = _same_in_source(cat, group, mname, library_settings, bad)
            (warnings if same else problems).append(
                f"{r['file']}: {mname} has {bad} line(s) that do not parse" + (" (so has the live file)" if same else "")
            )
        for mname, check in r["databases"].items():
            if check != "ok":
                problems.append(f"{r['file']}: database {mname}: quick_check says {check!r}"[:300])
    for key, value in (expect or {}).items():
        if value is not None and out.get(key) != value and not any(r["error"] for r in results):
            problems.append(f"{out.get(key)} {key}, the receipt says {value}")
    if problems:
        out.update(status="failed", error="; ".join(problems[:5])[:600])
    elif warnings:
        out.update(status="skipped" if any(r["error"] for r in results) else "ok", warnings=warnings[:10])
    return out


def _verify_delta(snap: dict[str, Any], group: str, by_name: dict[str, dict[str, Any]], manifests: dict[tuple[str, str], Any]) -> tuple[str | None, Any]:
    result = ((snap["receipt"] or {}).get("groups") or {}).get(group) or {}
    key_m = (snap["name"], group)
    if key_m not in manifests:
        mpath = Path(snap["path"]) / f"{group}-manifest.json.gz"
        if not mpath.exists():
            manifests[key_m] = None
        else:
            try:
                manifests[key_m] = _load_manifest(snap["path"], group)
            except (OSError, ValueError, EOFError, gzip.BadGzipFile):
                manifests[key_m] = None
    manifest = manifests[key_m]
    if not manifest or not isinstance(manifest.get("files"), dict):
        return f"{snap['name']}: its {group} manifest is missing or unreadable", None
    base_name = result.get("base")
    if result.get("mode") == "full":
        others = [rel for rel, e in manifest["files"].items() if e[2] != snap["name"]]
        return (f"{snap['name']}: its full {group} manifest places {len(others)} file(s) elsewhere" if others else None), manifest
    base = by_name.get(str(base_name))
    base_g = (((base or {}).get("receipt") or {}).get("groups") or {}).get(group) or {}
    if not base or not isinstance(base_g, dict) or base_g.get("status") != "ok" or base_g.get("mode") != "full":
        return f"{snap['name']}: its {group} base {base_name} is missing or holds no full {group}", manifest
    base_key = (str(base_name), group)
    if base_key not in manifests:
        bmpath = Path(base["path"]) / f"{group}-manifest.json.gz"
        if not bmpath.exists():
            manifests[base_key] = None
        else:
            try:
                manifests[base_key] = _load_manifest(base["path"], group)
            except (OSError, ValueError, EOFError, gzip.BadGzipFile):
                manifests[base_key] = None
    base_files = (manifests[base_key] or {}).get("files") or {}
    wrong = [
        rel
        for rel, e in manifest["files"].items()
        if e[2] not in (snap["name"], base_name) or (e[2] == base_name and (base_files.get(rel) or [None])[0] != e[0])
    ]
    if wrong:
        return f"{snap['name']}: {len(wrong)} file(s) its {group} manifest takes from {base_name} are not there: {wrong[:3]}", manifest
    return None, manifest


def _verify_git_group(cat: Catalog, gcfg: dict[str, Any], folder: Path, entry: dict[str, Any], stage: Zone, *, sources: set[str] | None = None) -> dict[str, Any]:
    by_file = {r["file"]: source for source, r in entry["repositories"].items()}
    if sorted(by_file) != sorted(p["file"] for p in entry["packed"]):
        raise SnapshotError(f"{folder.name}: its repository list and Git archives differ")
    checked = 0
    for item in entry["packed"]:
        fname = item["file"]
        if sources is not None and by_file[fname] not in sources:
            continue
        if not GIT_PACK_RE.fullmatch(fname):
            raise SnapshotError(f"{fname}: not a Git archive name")
        manifest = _check_git_archive(cat, gcfg, folder / fname, stage, item)
        if manifest.get("repository") != by_file[fname]:
            raise SnapshotError(f"{fname}: its repository differs from the receipt")
        checked += 1
    misses = entry.get("missed_repositories") or {}
    return {
        "repositories": checked,
        "fsck": "ok" if checked else "not run",
        "warnings": [f"{len(misses)} repositories missed this snapshot; see backup status"] if sources is None and misses else [],
    }


def _verify_delete_receipts(root: Path) -> dict[str, Any]:
    """Validate mirrored delete receipts in local_root/receipts/deletes/ (§5.7 step 7)."""
    deletes_dir = root / "receipts" / "deletes"
    if not deletes_dir.is_dir():
        return {"status": "ok", "receipts": 0}
    checked = 0
    errors: list[str] = []
    for entry in sorted(os.scandir(deletes_dir), key=lambda e: e.name):
        if not entry.name.endswith(".json") or entry.name.startswith("."):
            continue
        checked += 1
        try:
            data = read_json(entry.path)
        except (OSError, ValueError) as err:
            errors.append(f"{entry.name}: unreadable JSON ({err})")
            continue
        if not isinstance(data, dict):
            errors.append(f"{entry.name}: unreadable JSON")
            continue
        try:
            rec = DeleteReceipt.from_dict(data)
        except (KeyError, TypeError, ValueError) as err:
            errors.append(f"{entry.name}: invalid schema ({err})")
            continue
        if rec.schema_version != 1 or rec.executor not in VALID_EXECUTORS:
            errors.append(f"{entry.name}: unsupported schema_version or executor")
            continue
        for tgt in rec.targets:
            if tgt.post_state in ("deleted", "deleted_by_shell"):
                if os.path.lexists(tgt.canonical_path):
                    # Allowed ONLY if a brand-new inode was legitimately created later at that path (§5.7 #7).
                    try:
                        st = os.lstat(tgt.canonical_path)
                    except OSError:
                        continue
                    if tgt.witness is None or (st.st_dev, st.st_ino) == (tgt.witness.st_dev, tgt.witness.st_ino):
                        errors.append(
                            f"{entry.name}: deleted target {tgt.canonical_path} still exists on disk with original inode"
                        )
    if errors:
        return {"status": "failed", "receipts": checked, "error": "; ".join(errors[:5])[:400]}
    return {"status": "ok", "receipts": checked}


def _snapshot_receipt_schema_error(receipt: Any) -> str | None:
    """None for a v2 receipt with no `schema` (historical) or `backup-snapshot/1`; else the refusal text."""
    if not isinstance(receipt, dict):
        return None
    schema = receipt.get("schema")
    if schema is None or schema == "backup-snapshot/1":
        return None
    return f"unsupported backup snapshot schema {schema!r}"


def _verify_plan_local(cat: Catalog, snaps: list[dict[str, Any]], snapshot: str | None) -> tuple[list[tuple[str, dict[str, Any], Any, str | None]], list[str]]:
    by_name = {s["name"]: s for s in snaps}
    picks: list[tuple[str, dict[str, Any], Any, str | None]] = []
    absent: list[str] = []
    if snapshot:
        chosen = [(g, by_name[snapshot]) for g in ((by_name[snapshot]["receipt"] or {}).get("groups") or {})]
    else:
        newest: dict[str, dict[str, Any]] = {}
        for snap in reversed(snaps):
            for g, r in ((snap["receipt"] or {}).get("groups") or {}).items():
                if g not in newest and is_clean_group_receipt(r):
                    newest[g] = snap
        chosen = [(g, newest[g]) for g in cat.groups if g in newest]
        absent = [g for g in cat.groups if g not in newest and cat.groups[g].tiers and cat.groups[g].criticality == "critical"]
    for g, snap in chosen:
        schema_error = _snapshot_receipt_schema_error(snap["receipt"])
        if schema_error is not None:
            picks.append((g, snap, None, schema_error))
            continue
        gentry = snap["receipt"]["groups"][g]
        if not is_clean_group_receipt(gentry):
            # An operator-named snapshot is verified honestly: an incomplete group reports the
            # missing-required failure instead of a green checksum-only pass.
            detail = gentry.get("error") or f"missing required source(s): {', '.join(gentry.get('missing_required') or [])}"
            picks.append((g, snap, None, f"the receipt is not a clean copy: {detail}"))
            continue
        holder = gentry.get("copy_in") or (gentry.get("held_in") if gentry.get("mode") == "unchanged" else None)
        if holder and holder != snap["name"]:
            held = by_name.get(holder)
            held_schema_error = _snapshot_receipt_schema_error((held or {}).get("receipt"))
            if held_schema_error is not None:
                picks.append((g, snap, None, f"{holder}: {held_schema_error}"))
                continue
            gentry = (((held or {}).get("receipt") or {}).get("groups") or {}).get(g)
            if not held or not is_clean_group_receipt(gentry):
                picks.append((g, snap, None, f"its copy lives in {holder}, which is missing or is not a clean copy"))
                continue
            snap = held
        picks.append((g, snap, gentry, None))
    return picks, absent


# @beacon[
#   id=backup@run_verify,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Full or single-snapshot verification under blocking run.lock: checks new-format retained/protected daily C reconstruction against exact full dependencies, not just archive integrity; preserves clean local/retired receipts, strict G envelopes, SHA-256, tar/JSON/SQLite, C/S local manifests, Git, exports and delete receipts, renewing the verify due ring only after durable full success.,
# ]
def run_verify(
    cat: Catalog,
    ports: BackupPorts | None = None,
    *,
    snapshot: str | None = None,
) -> tuple[int, dict[str, Any]]:
    """Verify existing formats and every retained new daily C reconstruction under run.lock."""
    ports = ports or default_ports()
    started = ports.clock.utc_now().astimezone(timezone.utc)
    vname = f"{started.strftime(STAMP)}-verify"
    entry: dict[str, Any] = {"verify": vname, "scope": snapshot or "all", "started_at": iso(started)}
    prefix = "verify-one-" if snapshot else "verify-"
    try:
        zones_ = zones(cat)
    except GuardError as error:
        print(f"wsl-backup verify {vname} FAILED: {error}")
        return EXIT_FAILED, dict(entry, outcome="failed", error=str(error))
    root = zones_["snapshots"].root
    with run_lock(cat, True, "verify") as lock:
        if lock["busy"]:
            return _busy_skip(cat, lock, entry, root, f"wsl-backup verify {vname}", ports.clock.utc_now(), prefix)
        try:
            code, res = _verify_locked(cat, root, zones_, entry, snapshot, prefix, ports)
            verdict = evaluate_health(
                cat, root, ports.systemd, ports.clock.utc_now(), decisions_dir=cat.decisions_dir, published_by_tier="verify"
            )
            publish_health(verdict, root)
            return code, res
        except Exception as error:  # noqa: BLE001
            entry.update(
                outcome="failed",
                error=f"{type(error).__name__}: {error}"[:400],
                finished_at=iso(ports.clock.utc_now()),
                failures=[f"verify crashed: {type(error).__name__}: {error}"[:400]],
            )
            try:
                record_run(root, entry, prefix, allow_last_success=False)
                verdict = evaluate_health(
                    cat, root, ports.systemd, ports.clock.utc_now(), decisions_dir=cat.decisions_dir, published_by_tier="verify"
                )
                publish_health(verdict, root)
            except Exception as record_err:
                raise RuntimeError(
                    f"wsl-backup verify {vname} FAILED ({entry['error']}); "
                    f"failed to record failure ({type(record_err).__name__}: {record_err})"
                ) from error
            print(f"wsl-backup verify {vname} FAILED: {entry['error']}")
            return EXIT_FAILED, entry


# @beacon[
#   id=backup@_verify_locked,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Production verification orchestrator: verifies every normal or genuinely protected new daily C point by set identity against its exact recorded full using the sole base reader, preserving local, SQLite, Git, export and delete-receipt checks; legacy absence never becomes reconstructed success.,
# ]
def _verify_locked(
    cat: Catalog,
    root: Path,
    zones_: dict[str, Zone],
    entry: dict[str, Any],
    snapshot: str | None,
    prefix: str,
    ports: BackupPorts,
) -> tuple[int, dict[str, Any]]:
    """Verify retained C reconstruction plus the existing integrity and owner checks."""
    clock = time.monotonic()
    _sync_unmirrored_delete_receipts(cat, root)
    stage = zones_["stage"]
    snaps = list_snapshots(root)
    by_name = {s["name"]: s for s in snaps}
    if snapshot and (snapshot not in by_name or not by_name[snapshot]["receipt"]):
        raise GuardError(f"no readable snapshot {snapshot}")
    prev_path = root / "receipts" / f"{prefix}last-run.json"
    previous = (read_json(prev_path) or {}) if prev_path.exists() else {}
    cleaned, problems = _cleanup_leftovers(cat, zones_)
    entry.update(cleaned=cleaned, problems=problems)
    checks: dict[str, dict[str, Any]] = {}
    manifests: dict[tuple[str, str], Any] = {}
    workers = cat.gzip_workers
    lib: Path | None = None
    lib_sets: dict[str, list[dict[str, Any]]] = {}

    if cat.library_root is not None and not snapshot:
        try:
            lib = check_root(cat.library_root, LIBRARY_ID, cat)
            lib_sets = {
                "daily": _library_sets(lib / "daily", LIBRARY_DAILY_RE),
                "weekly": _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE),
                "exports": _library_sets(lib / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports")),
            }
            if "M" in cat.groups:
                lib_sets["memory"] = _library_sets(lib / "memory", LIBRARY_MEMORY_RE)
            if cat.library_repository:
                lib_sets["repository"] = _library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE)
        except GuardError as error:
            checks["library"] = {"status": "failed", "error": str(error)}

    sha_jobs: list[tuple[str, str, str]] = []
    for snap in [by_name[snapshot]] if snapshot else snaps:
        if not snap["receipt"]:
            checks.setdefault("receipts", {"status": "failed", "error": ""})["error"] += f"{snap['name']} unreadable; "
            continue
        for _g, r in (snap["receipt"].get("groups") or {}).items():
            sha_jobs += [(f"{snap['name']}/{p['file']}", str(snap["path"] / p["file"]), p["sha256"]) for p in r.get("packed") or []]
    for kind, sets in lib_sets.items():
        for s in sets:
            if not s["receipt"]:
                checks.setdefault("library", {"status": "failed", "error": ""})
                checks["library"]["error"] = (checks["library"].get("error") or "") + f"{s['name']} unreadable; "
                continue
            for _g, item in (s["receipt"].get("items") or {}).items():
                sha_jobs += [(f"Library {kind}/{s['name']}/{p['file']}", str(s["path"] / p["file"]), p["sha256"]) for p in item.get("packed") or []]

    k_asset = cat.groups.get("K")
    if not snapshot and k_asset is not None and k_asset.raw.get("second_root"):
        try:
            sec_root = git_second_root(cat)
            assert sec_root is not None
            copies = list_snapshots(sec_root)
            if not copies:
                raise SnapshotError("no second-disk Git snapshot")
            for snap in copies:
                git_entry = ((snap["receipt"] or {}).get("groups") or {}).get("K") or {}
                if not is_clean_group_receipt(git_entry):
                    raise SnapshotError(f"{snap['name']}: no readable K receipt on the second disk")
                sha_jobs.extend((f"second disk/{snap['name']}/{p['file']}", str(snap["path"] / p["file"]), p["sha256"]) for p in git_entry["packed"])
        except (OSError, GuardError, SnapshotError) as error:
            checks["K second disk"] = {"status": "failed", "error": str(error)}

    picks, absent = _verify_plan_local(cat, snaps, snapshot)
    for g in absent:
        checks[g] = {"status": "failed", "error": "no good copy to verify"}

    tar_jobs: dict[str, list[Any]] = {}
    db_jobs: list[tuple[str, Path, str, dict[str, Any], tuple[str, ...]]] = []
    json_jobs: list[tuple[str, Path, dict[str, Any], bool]] = []
    git_jobs: list[tuple[str, dict[str, Any], dict[str, Any], set[str] | None]] = []
    post: list[tuple[str, str, dict[str, Any], dict[str, Any]]] = []

    with _pool(workers) as pool:
        sha_futures = [pool.submit(_sha_job, job) for job in sha_jobs]

        def tars(key: str, folder: Path, packed: list[dict[str, Any]], group: str) -> None:
            tar_jobs[key] = [
                pool.submit(_verify_tar_job, (str(Path(folder) / p["file"]), cat, stage, group))
                for p in packed
                if p["file"].endswith(".tar.gz")
            ]

        for g, snap, gentry, why in picks:
            if why:
                checks[g] = {"status": "failed", "snapshot": snap["name"], "error": why}
                continue
            asset = cat.groups.get(g)
            kind = asset.kind if asset is not None else "tree"
            checks[g] = {"status": "ok", "snapshot": snap["name"]}
            if kind == "sqlite":
                db_jobs.append((g, snap["path"], g, gentry, ()))
            elif kind == "nodes":
                json_jobs.append((g, snap["path"] / gentry["packed"][0]["file"], gentry, True))
            elif kind == "git":
                git_jobs.append((g, snap, gentry, None))
                if not snapshot:
                    held_sources: dict[str, set[str]] = {}
                    for source, held in _git_last_good(snaps, gentry.get("missed_repositories") or {}).items():
                        held_sources.setdefault(held["name"], set()).add(source)
                    for held_name, sources in sorted(held_sources.items()):
                        held = by_name[held_name]
                        key = f"K held {held_name}"
                        checks[key] = {"status": "ok", "snapshot": held_name}
                        git_jobs.append((key, held, held["receipt"]["groups"]["K"], sources))
            else:
                tars(g, snap["path"], gentry.get("packed") or [], g)
                post.append((g, g, gentry, snap))
                if gentry.get("mode") == "delta" and gentry.get("base"):
                    base = by_name.get(gentry["base"])
                    base_g = (((base or {}).get("receipt") or {}).get("groups") or {}).get(g) or {}
                    if base and base_g.get("packed"):
                        tars(f"{g} base", base["path"], base_g["packed"], g)
                        post.append((f"{g} base", g, base_g, base))

        newest = {kind: [s for s in sets if s["receipt"]] for kind, sets in lib_sets.items()}
        daily = newest.get("daily", [])[-1:] if lib else []
        if lib and not daily:
            checks["Library daily"] = {"status": "failed", "error": "the Library holds no daily set"}
        if lib and "C" in cat.groups:
            lplan = plan_library_thinning(
                lib_sets.get("daily", []), lib_sets.get("weekly", []), cat,
                memory=lib_sets.get("memory", []), repository=lib_sets.get("repository", []),
                latched_domains=set(load_alarms(root, cat).keys()))
            c_cache: dict[str, Any] = {}
            for retained in lib_sets.get("daily", []):
                if retained["name"] not in lplan["keep"]:
                    continue
                key = f"Library C {retained['name']}"
                try:
                    checks[key] = dict(_verify_library_c(cat, retained, c_cache),
                                       snapshot=retained["name"])
                except (SnapshotError, GuardError, OSError, ValueError, EOFError, zlib.error) as error:
                    checks[key] = {"status": "failed", "snapshot": retained["name"], "error": str(error)}
        for s in daily:
            for g, item in (s["receipt"].get("items") or {}).items():
                if g == "C":
                    continue
                if not is_clean_group_receipt(item) or not item.get("packed"):
                    continue
                key = f"Library daily {g}"
                checks[key] = {"status": "ok", "snapshot": s["name"]}
                if g in ("B", "F", "N"):
                    db_jobs.append((key, s["path"], g, item, ()))
                elif g == "G":
                    json_jobs.append((key, s["path"] / item["packed"][0]["file"], item, True))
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
                    try:
                        value = _library_c_base(cat, s)
                        if value["kind"] == "unrecorded":
                            members = _library_c_payload(cat, s)
                            files = (_load_manifest(s["path"], "C") or {})["files"]
                            if members != {rel: state[0] for rel, state in files.items()}:
                                raise SnapshotError(f"{s['name']}: legacy weekly full coverage differs")
                    except (SnapshotError, GuardError, OSError, ValueError, KeyError, EOFError, zlib.error) as error:
                        checks[key].update(status="failed", error=str(error))
        if lib and "M" in cat.groups:
            good_m = [s for s in newest.get("memory", []) if is_clean_group_receipt((s["receipt"].get("items") or {}).get("M"))]
            key = "Library daily memory"
            if not good_m:
                checks[key] = {"status": "failed", "error": "the Library holds no good memory index"}
            else:
                snap = good_m[-1]
                checks[key] = {"status": "ok", "snapshot": snap["name"]}
                db_jobs.append((key, snap["path"], "M", snap["receipt"]["items"]["M"], ()))
        if lib and cat.library_repository:
            good_r = [s for s in newest.get("repository", []) if is_clean_group_receipt((s["receipt"].get("items") or {}).get("K"))]
            key = "Library daily repository"
            if not good_r:
                checks[key] = {"status": "failed", "error": "the Library holds no good repository copy"}
            else:
                snap = good_r[-1]
                checks[key] = {"status": "ok", "snapshot": snap["name"]}
                git_jobs.append((key, snap, snap["receipt"]["items"]["K"], None))

        for g, folder, group, gentry, empty in db_jobs:
            try:
                checks[g].update(_verify_db(cat, folder, group, gentry, stage, empty))
            except NoRoomError as error:
                checks[g].update(status="failed", error=f"{error}: not checked, which is a failure")
            except FileNotFoundError as error:
                checks[g].update(status="failed", error=f"missing: {error.filename}")
            except (SnapshotError, sqlite3.Error, EOFError, zlib.error, gzip.BadGzipFile) as error:
                checks[g].update(status="failed", error=f"{type(error).__name__}: {error}"[:300])
            except OSError as error:
                checks[g].update(status="skipped", error=f"could not be read now: {error}"[:300])
        for g, path, gentry, nexus in json_jobs:
            try:
                got = _verify_json_gz(path)
                parsed = got.pop("parsed")
                checks[g].update(bytes=got["bytes"])
                if nexus:
                    snap = nexus_adapter.parse_snapshot_v1(parsed)
                    checks[g].update(
                        nodes=snap.node_count,
                        snapshot_schema_version=snap.snapshot_schema_version,
                        epoch_number=snap.epoch_number,
                        epoch_id=snap.epoch_id,
                    )
                    if gentry.get("nodes") is not None and snap.node_count != gentry["nodes"]:
                        checks[g].update(status="failed", error=f"{snap.node_count} nodes, the receipt says {gentry['nodes']}")
                del parsed
            except FileNotFoundError as error:
                checks[g].update(status="failed", error=f"missing: {error.filename}")
            except (nexus_adapter.NexusAdapterError, SnapshotError, ValueError, EOFError, zlib.error, gzip.BadGzipFile) as error:
                checks[g].update(status="failed", error=f"does not read back as NEXUS v1 JSON: {type(error).__name__}: {error}"[:300])
            except OSError as error:
                checks[g].update(status="skipped", error=f"could not be read now: {error}"[:300])
        for key, snap, gentry, sources in git_jobs:
            try:
                if not is_clean_group_receipt(gentry):
                    raise SnapshotError(gentry.get("error") or "no good Git copy")
                k_raw = cat.groups["K"].raw if "K" in cat.groups else {}
                checks[key].update(_verify_git_group(cat, k_raw, snap["path"], gentry, zones_["git-check"], sources=sources))
            except (OSError, SnapshotError, EOFError, tarfile.TarError, ValueError, zlib.error) as error:
                checks[key].update(status="failed", error=f"{type(error).__name__}: {error}"[:300])

        exports_chk: dict[str, Any] = {"status": "ok", "files": 0}
        for s in newest.get("exports", []) if lib else []:
            for _export, meta in (((s["receipt"].get("items") or {}).get("H") or {}).get("exports") or {}).items():
                exports_chk["files"] += 1
                try:
                    got = _verify_json_gz(s["path"] / meta["file"])
                    wrong = got["bytes"] != meta.get("bytes") or (not meta.get("masked") and got["raw_sha256"] != meta.get("raw_sha256"))
                    if wrong:
                        raise ValueError("its size or checksum is not the receipt's")
                except (OSError, ValueError, EOFError, zlib.error) as error:
                    exports_chk["status"] = "failed"
                    exports_chk.setdefault("errors", []).append(f"{s['name']}/{meta.get('file')}: {error}"[:200])
        if lib:
            checks["Library exports"] = dict(exports_chk, error="; ".join(exports_chk.get("errors", [])[:3]) or None)

        sha = {"files": 0, "bytes": 0, "bad": [], "unreadable": []}
        for future in sha_futures:
            key, status, size = future.result()
            sha["files"] += 1
            sha["bytes"] += size
            if status in ("mismatch", "missing"):
                sha["bad"].append(f"{key}: {status}")
            elif status != "ok":
                sha["unreadable"].append(f"{key}: {status}")
        checks["checksums"] = {
            "status": "failed" if sha["bad"] else "skipped" if sha["unreadable"] else "ok",
            "files": sha["files"],
            "bytes": sha["bytes"],
            "error": "; ".join((sha["bad"] + sha["unreadable"])[:5]) or None,
        }
        results = {key: [f.result() for f in futures] for key, futures in tar_jobs.items()}

    for key, group, gentry, snap in post:
        is_lib = key.startswith("Library")
        expect = {
            "files": gentry.get("files"),
            "bytes": gentry.get("raw_bytes" if is_lib else "bytes"),
        }
        verdict = _tar_verdict(cat, group, results.get(key, []), ports.library_settings, expect)
        members: dict[str, int] = {}
        for r in results.get(key, []):
            members.update(r["members"])
        if group in ("C", "S") and verdict["status"] == "ok" and gentry.get("mode") in ("delta", "full", None):
            mpath = Path(snap["path"]) / f"{group}-manifest.json.gz"
            if not mpath.exists():
                manifest = {}
            else:
                try:
                    manifest = _load_manifest(snap["path"], group) or {}
                except (OSError, ValueError, EOFError, gzip.BadGzipFile):
                    manifest = {}
            files_m = manifest.get("files") if isinstance(manifest.get("files"), dict) else None
            if files_m is None and (group == "C" or (gentry.get("mode") == "delta")):
                verdict.update(status="failed", error=f"its {group} manifest is missing or unreadable")
            elif files_m is not None:
                if not is_lib:
                    own = {rel: e[0] for rel, e in files_m.items() if e[2] == snap["name"]}
                    wrong = [rel for rel, sz in own.items() if members.get(rel) != sz]
                    if wrong:
                        verdict.update(status="failed", error=f"{len(wrong)} file(s) its {group} manifest places here differ: {wrong[:3]}")
                    verdict["tree_files"] = len(files_m)
        checks.setdefault(key, {"snapshot": snap["name"]}).update(verdict)

    # Verify delta chains for all delta groups (C and S).
    for dgroup in ("C", "S"):
        deltas_chk: dict[str, Any] = {"status": "ok", "checked": 0, "errors": []}
        for snap in [by_name[snapshot]] if snapshot else snaps:
            dg = ((snap["receipt"] or {}).get("groups") or {}).get(dgroup) or {}
            if dg.get("status") == "ok" and dg.get("mode") in ("delta", "full") and (Path(snap["path"]) / f"{dgroup}-manifest.json.gz").exists():
                deltas_chk["checked"] += 1
                prob, _ = _verify_delta(snap, dgroup, by_name, manifests)
                if prob:
                    deltas_chk["errors"].append(prob)
        if deltas_chk["checked"] > 0 or dgroup == "C":
            if deltas_chk["errors"]:
                deltas_chk.update(status="failed", error="; ".join(deltas_chk["errors"][:3]))
            checks[f"{dgroup} deltas"] = {k: v for k, v in deltas_chk.items() if k != "errors"}

    # Verify mirrored delete receipts (§5.7 step 7).
    if not snapshot:
        checks["delete_receipts"] = _verify_delete_receipts(root)

    left = [p.name for p in stage.container.iterdir() if STAGE_FILE_RE.fullmatch(p.name) or GIT_STAGE_RE.fullmatch(p.name)]
    if left:
        checks["staging"] = {"status": "failed", "error": f"left in staging: {left}"}

    before = previous.get("checks") or {}
    failures: list[str] = []
    warnings: list[str] = []
    for key, check in checks.items():
        if check.get("status") == "failed":
            failures.append(f"{key}: {check.get('error')}"[:400])
        elif check.get("status") == "skipped":
            twice = (before.get(key) or {}).get("status") in ("skipped", "failed")
            (failures if twice else warnings).append(
                f"{key}: {check.get('error')}"[:300] + (" (twice in a row)" if twice else "")
            )
        for warning in check.get("warnings") or []:
            warnings.append(f"{key}: {warning}"[:300])

    verify_finished_dt = ports.clock.utc_now()
    entry.update(
        outcome="failed" if failures else "ok",
        finished_at=iso(verify_finished_dt),
        seconds=round(time.monotonic() - clock, 1),
        failures=failures,
        warnings=warnings,
        checks={k: {f: v for f, v in c.items() if f not in ("warnings",)} for k, c in checks.items()},
    )
    record_run(root, entry, prefix, allow_last_success=(not failures))
    if snapshot is None and not failures:
        durable_paths = [
            root / "receipts" / "runs.jsonl",
            root / "receipts" / f"{prefix}last-run.json",
            root / "receipts" / f"{prefix}last-success.json",
        ]
        _fsync_durable_paths(durable_paths)
        entry["due_rings"] = _call_due_ring(
            ports,
            cat,
            ["verify"],
            writer_unit="job:wsl-backup-weekly",
            receipt_ref=f"verify:{entry['verify']}",
            finished_at=verify_finished_dt,
        )
    print(
        f"wsl-backup verify {entry['verify']} {entry['outcome']} {entry['seconds']}s · "
        + f"{len(checks)} checks"
        + (f" · FAILURES: {'; '.join(failures)}" if failures else "")
    )
    return (EXIT_FAILED if failures else 0), entry


# ---------------------------------------------------------------- Dynamic Systemd Units & Snapshot Listing


def discover_units(unit_source_dir: Path | None = None) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Dynamically discover all scripts/systemd/wsl-backup-*.{service,timer} files (ZERO static list!)."""
    src = Path(unit_source_dir) if unit_source_dir is not None else UNIT_SOURCE_DIR
    if not src.is_dir():
        return (), ()
    found = sorted(
        entry.name
        for entry in os.scandir(src)
        if entry.is_file(follow_symlinks=False)
        and entry.name.startswith("wsl-backup-")
        and (entry.name.endswith(".service") or entry.name.endswith(".timer"))
    )
    timers = tuple(name for name in found if name.endswith(".timer"))
    return tuple(found), timers


def render_units(
    cat_or_cfg: Catalog | dict[str, Any],
    *,
    unit_source_dir: Path | None = None,
    origin: str | None = None,
) -> dict[str, str]:
    """Render every dynamically discovered wsl-backup-*.{service,timer} unit bound to stable_entry oc.sh."""
    from published_source import stable_entry

    src = Path(unit_source_dir) if unit_source_dir is not None else UNIT_SOURCE_DIR
    all_units, _timers = discover_units(src)
    launcher = str(stable_entry("scripts/oc.sh", origin=origin or str(HERE / "oc_backup.py")))
    user = cat_or_cfg.user if isinstance(cat_or_cfg, Catalog) else str(cat_or_cfg["user"])
    home = str(cat_or_cfg.home) if isinstance(cat_or_cfg, Catalog) else str(cat_or_cfg["home"])
    return {
        name: (src / name)
        .read_text(encoding="utf-8")
        .replace("@OC_SH@", launcher)
        .replace("@USER@", user)
        .replace("@HOME@", home)
        for name in all_units
    }


def _sudo_cmd(*command: str, input_text: str | None = None) -> str:
    done = subprocess.run(["sudo", "-n", *command], input=input_text, capture_output=True, text=True, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"sudo {' '.join(command)}: {(done.stderr or done.stdout).strip()}")
    return done.stdout


def _verify_timers_in_unit_registry(
    timers: Sequence[str],
    *,
    expected_manager: str | None = None,
    ownership_config: Path | None = None,
    unit_source_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """Enforce X-12 enable-time gate via O9's single oc_tripwire.check_timer_registry_for_enable."""
    import oc_tripwire

    reg_path = Path(ownership_config) if ownership_config is not None else DEFAULT_OWNERSHIP_CONFIG
    src_dir = Path(unit_source_dir) if unit_source_dir is not None else UNIT_SOURCE_DIR
    matched: dict[str, dict[str, Any]] = {}
    for timer in timers:
        timer_tpl = src_dir / timer
        try:
            row = oc_tripwire.check_timer_registry_for_enable(
                timer,
                manager=expected_manager,
                timer_path=timer_tpl if timer_tpl.exists() else None,
                registry_path=reg_path,
            )
        except (OSError, ValueError) as error:
            msg = str(error)
            if "timer_not_in_registry" in msg:
                raise GuardError(
                    f"X-12 unit registry refusal: timer {timer!r} is absent from {reg_path} [[units]] ({msg})"
                ) from error
            raise GuardError(f"X-12 unit registry refusal ({reg_path}): {msg}") from error
        expected_service = timer.removesuffix(".timer") + ".service"
        if row.get("unit") != expected_service:
            raise GuardError(
                f"X-12 unit registry refusal: timer {timer!r} pairs with unit={row.get('unit')!r}, expected {expected_service!r}"
            )
        matched[timer] = row
    return matched


# @beacon[
#   id=backup@install_or_show_units,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=CLI entry behind oc.sh backup units [--install]: dynamically discovers all wsl-backup-* unit templates (zero History capture coupling), validates every timer against the ONE unit registry via _verify_timers_in_unit_registry (oc_tripwire.check_timer_registry_for_enable), derives manager ('system'|'user'), default unit dir, sudo vs direct writes, and systemctl vs systemctl --user solely from each returned registry row, and prints timer and service status.,
# ]
def install_or_show_units(
    cat_or_cfg: Catalog | dict[str, Any],
    install: bool,
    *,
    unit_dir: Path | None = None,
    unit_source_dir: Path | None = None,
    origin: str | None = None,
    ownership_config: Path | None = None,
) -> int:
    """Show or install all dynamically discovered wsl-backup-* units under the X-12 [[units]] registry gate."""
    import oc_tripwire
    import tempfile

    src = Path(unit_source_dir) if unit_source_dir is not None else UNIT_SOURCE_DIR
    reg_path = Path(ownership_config) if ownership_config is not None else DEFAULT_OWNERSHIP_CONFIG
    all_units, timers = discover_units(src)
    matched = _verify_timers_in_unit_registry(
        timers,
        ownership_config=reg_path,
        unit_source_dir=src,
    )

    def _manager_for(unit_name: str) -> str:
        timer_name = unit_name if unit_name.endswith(".timer") else unit_name.removesuffix(".service") + ".timer"
        row = matched.get(timer_name)
        if row is None:
            raise GuardError(f"X-12 unit registry refusal: unit {unit_name!r} has no registry row for {timer_name!r}")
        mgr = row["manager"]
        if mgr not in ("system", "user"):
            raise GuardError(f"X-12 unit registry refusal: invalid manager {mgr!r} for {timer_name!r}")
        return mgr

    def _dir_for(manager: str) -> Path:
        if unit_dir is not None:
            return Path(unit_dir)
        if manager == "system":
            return Path("/etc/systemd/system")
        return Path.home() / ".config" / "systemd" / "user"

    def _write_user_unit(target: Path, content: str) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=f".{target.name}.")
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(content.encode("utf-8"))
            os.chmod(tmp_name, 0o644)
            os.replace(tmp_name, target)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _run_user_systemctl(*args: str) -> str:
        res = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"systemctl --user {' '.join(args)}: {(res.stderr or res.stdout).strip()}")
        return res.stdout

    managers_in_order = list(dict.fromkeys(_manager_for(timer) for timer in timers))
    if install:
        rendered = render_units(cat_or_cfg, unit_source_dir=src, origin=origin)
        for name, text in rendered.items():
            mgr = _manager_for(name)
            target = _dir_for(mgr) / name
            current = target.read_text(encoding="utf-8") if target.exists() and not target.is_symlink() else None
            if current != text:
                if mgr == "system":
                    _sudo_cmd("tee", str(target), input_text=text)
                    _sudo_cmd("chmod", "0644", str(target))
                else:
                    _write_user_unit(target, text)
                print(f"installed {target}")
        for timer in timers:
            mgr = _manager_for(timer)
            timer_target = _dir_for(mgr) / timer
            if timer_target.exists():
                try:
                    oc_tripwire.check_timer_registry_for_enable(
                        timer,
                        manager=mgr,
                        timer_path=timer_target,
                        registry_path=reg_path,
                    )
                except (OSError, ValueError) as error:
                    raise GuardError(f"X-12 unit registry refusal ({reg_path}): {error}") from error
        for mgr in managers_in_order:
            mgr_timers = tuple(t for t in timers if _manager_for(t) == mgr)
            if mgr == "system":
                _sudo_cmd("systemctl", "daemon-reload")
                if mgr_timers:
                    _sudo_cmd("systemctl", "enable", "--now", *mgr_timers)
            else:
                _run_user_systemctl("daemon-reload")
                if mgr_timers:
                    _run_user_systemctl("enable", "--now", *mgr_timers)
    for mgr in managers_in_order:
        mgr_timers = tuple(t for t in timers if _manager_for(t) == mgr)
        prefix = ["systemctl"] if mgr == "system" else ["systemctl", "--user"]
        done = subprocess.run(
            [*prefix, "list-timers", "--all", *mgr_timers],
            capture_output=True,
            text=True,
        )
        print((done.stdout or done.stderr).strip())
    for service in (u for u in all_units if u.endswith(".service")):
        mgr = _manager_for(service)
        prefix = ["systemctl"] if mgr == "system" else ["systemctl", "--user"]
        shown = subprocess.run(
            [*prefix, "show", service, "-p", "Result", "-p", "ExecMainStatus", "-p", "ExecMainExitTimestamp"],
            capture_output=True,
            text=True,
        )
        print(f"{service}: " + " ".join(shown.stdout.split()))
    return 0


def list_snapshots_summary(cat: Catalog) -> list[dict[str, Any]]:
    """Summarize all snapshots under cat.local_root/snapshots for `oc.sh backup list`."""
    root = check_root(cat.local_root, LOCAL_ID, cat)
    rows: list[dict[str, Any]] = []
    for snap in list_snapshots(root):
        rec = snap["receipt"] or {}
        total_bytes: int | None = None
        bytes_error: str | None = None
        try:
            total_bytes = sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
        except OSError as error:
            bytes_error = f"not known ({error})"
        row: dict[str, Any] = {
            "snapshot": snap["name"],
            "tier": snap["tier"],
            "label": snap["label"],
            "at": iso(snap["at"]),
            "groups": sorted((rec.get("groups") or {}).keys()),
            "depends_on": rec.get("depends_on") or [],
            "bytes": total_bytes,
            "readable": bool(snap["receipt"]),
        }
        if bytes_error is not None:
            row["bytes_error"] = bytes_error
        rows.append(row)
    return rows
