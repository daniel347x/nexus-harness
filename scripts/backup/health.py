"""Atomic 3-state health evaluation, publication, scoped alarms.json, N-10 due rings, and status rendering.

Clock-free, recorded-facts-only evaluation (U8-P9 / 15-s15:117-126):
- `evaluate_health`: 100% read-only evaluation of `ok | degraded | red` from recorded facts only
  (zero wall-clock staleness comparisons, zero age-against-limit verdicts, zero unit/run reconciliation).
- `units[uname]` serializes systemd's own `Result`, `ActiveState`, `started_at`, and `exited_at`
  (ExecMainExitTimestamp verbatim or None, U9K-2); `"unknown"` or `""` reads `"not known"` and turns red.
- `due[key]` reads each configured key's N-10 `backup-due:` ring through `Room.backup_deadline(key)` with
  ISO-8601 `passed_at` matching `transcription-pane/backup_status.py`.
- `last_good_at` is display-only and read freshly from vault records (never carried from prior `health.json`).
- Every failed read (`unit_states`, `_tool_commit`, `runs.jsonl(.1)`, corrupt decisions, receipts, byte counts,
  `statvfs`, or Room errors) renders `"not known (<reason>)"` and turns health red.
- `due_first`: primary-only (`role:primary`) N-10 initial ring issuer behind `oc.sh backup due --first`.
"""
from __future__ import annotations

import json
import math
import os
import posixpath
import re
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Protocol, Sequence

import published_source

from . import catalog as _catalog
from . import decisions as _decisions
from .catalog import Catalog, is_clean_group_receipt
from .decisions import (
    ActiveDecisions,
    GuardError,
    _parse_iso,
    list_delete_receipts,
    load_active,
    resolve_decisions_dir,
)
from .vault import (
    GIT_SECOND_ID,
    LIBRARY_DAILY_RE,
    LIBRARY_ID,
    LIBRARY_MEMORY_RE,
    LIBRARY_REPOSITORY_RE,
    LIBRARY_WEEKLY_RE,
    LOCAL_ID,
    STAMP,
    check_root,
    git_second_root,
    iso,
    list_snapshots,
    parse_stamp,
    read_json,
    run_lock,
    utc_now,
    write_json_atomic,
)

HERE = Path(__file__).resolve().parents[1]

DEGRADED_NOTICE_CODES = frozenset(
    {
        "incidental_sqlite_unrecoverable",
        "parse_check_fallback",
        "git_repo_missed_once",
        "degraded_capture",
    }
)
INFORMATIONAL_NOTICE_CODES = frozenset(
    {
        "staged_hot_journal_recovered",
        "baseline_reset",
        "optional_absent",
        "ignored_degraded",
    }
)
ESCALATING_DEGRADED_CODES = frozenset(
    {
        "incidental_sqlite_unrecoverable",
        "parse_check_fallback",
        "degraded_capture",
    }
)

ALL_HEALTH_TIERS = ("15m", "1h", "6h", "daily", "library", "verify")


def _discovered_unit_maps() -> tuple[dict[str, str], dict[str, str], tuple[str, ...]]:
    """Derive tier <-> systemd unit maps dynamically from engine.discover_units() (no hardcoded dict)."""
    from .engine import discover_units

    all_units, _timers = discover_units()
    services = tuple(u for u in all_units if u.endswith(".service"))
    tier_to_unit: dict[str, str] = {}
    unit_to_tier: dict[str, str] = {}
    for uname in services:
        stem = uname.removeprefix("wsl-backup-").removesuffix(".service")
        tier = "verify" if stem == "weekly" else stem
        tier_to_unit[tier] = uname
        unit_to_tier[uname] = tier
    return tier_to_unit, unit_to_tier, services


# ---------------------------------------------------------------- SystemdPort & data models


@dataclass(frozen=True)
class UnitState:
    name: str
    load_state: str = "loaded"
    result: str = "success"
    active_state: str = "inactive"
    started_at: str | None = None
    exited_at: str | None = None
    duration_s: float | None = None
    memory_peak_bytes: int | None = None


class SystemdPort(Protocol):
    def unit_states(self, units: Sequence[str]) -> dict[str, UnitState]: ...


def _parse_unit_time(value: str | None) -> datetime | None:
    if not value:
        return None
    parts = value.split()
    if len(parts) < 3:
        return None
    try:
        return datetime.fromisoformat(" ".join(parts[1:3])).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


class DefaultSystemdPort:
    """Production SystemdPort querying `systemctl show` under LC_ALL=C TZ=UTC."""

    def __init__(self) -> None:
        self.last_error: str | None = None

    def unit_states(self, units: Sequence[str]) -> dict[str, UnitState]:
        self.last_error = None
        properties = (
            "Id",
            "LoadState",
            "Result",
            "ActiveState",
            "ExecMainStartTimestamp",
            "ExecMainExitTimestamp",
            "ExecMainStartTimestampMonotonic",
            "ExecMainExitTimestampMonotonic",
            "MemoryPeak",
        )
        argv = [
            "systemctl",
            "show",
            *list(units),
            "wsl-backup-*.service",
            *[f"--property={p}" for p in properties],
        ]
        try:
            done = subprocess.run(
                argv,
                capture_output=True,
                env=dict(os.environ, LC_ALL="C", TZ="UTC"),
                cwd=str(HERE),
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as err:
            self.last_error = f"{type(err).__name__}: {err}"
            return {}
        if done.returncode != 0:
            self.last_error = done.stderr.decode("utf-8", "replace").strip() or f"exit {done.returncode}"
            return {}

        now = utc_now()
        out: dict[str, UnitState] = {}
        raw = done.stdout.decode("utf-8", "replace").strip()
        if not raw:
            return out
        for block in raw.split("\n\n"):
            values = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
            name = values.get("Id", "")
            if not name or name in out or values.get("LoadState") != "loaded":
                continue
            started = _parse_unit_time(values.get("ExecMainStartTimestamp"))
            ended = _parse_unit_time(values.get("ExecMainExitTimestamp"))
            start_tick = int(values.get("ExecMainStartTimestampMonotonic") or 0)
            end_tick = int(values.get("ExecMainExitTimestampMonotonic") or 0)
            if start_tick and end_tick >= start_tick:
                duration: float | None = round((end_tick - start_tick) / 1_000_000, 2)
            elif started is not None:
                duration = round(max(0.0, (now - started).total_seconds()), 2)
            else:
                duration = None
            peak_raw = values.get("MemoryPeak", "")
            peak = int(peak_raw) if peak_raw.isdecimal() and int(peak_raw) < (2**64 - 1) else None
            out[name] = UnitState(
                name=name,
                load_state=values.get("LoadState", "loaded"),
                result=values.get("Result") or "unknown",
                active_state=values.get("ActiveState") or "unknown",
                started_at=iso(started) if started else None,
                exited_at=iso(ended) if ended else None,
                duration_s=duration,
                memory_peak_bytes=peak,
            )
        return out


@dataclass
class ItemNotice:
    code: str
    group: str
    path: str
    detail: str
    first_seen: str
    consecutive: int = 1
    pinned_snapshot: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "group": self.group,
            "path": self.path,
            "detail": self.detail,
            "first_seen": self.first_seen,
            "consecutive": self.consecutive,
            "pinned_snapshot": self.pinned_snapshot,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ItemNotice:
        return cls(
            code=str(data["code"]),
            group=str(data["group"]),
            path=str(data["path"]),
            detail=str(data.get("detail", "")),
            first_seen=str(data.get("first_seen", "")),
            consecutive=int(data.get("consecutive", 1)),
            pinned_snapshot=data.get("pinned_snapshot"),
        )


@dataclass
class UnaccountedEntry:
    item_id: str
    canonical_path: str
    watched_root: str
    source_kind: str  # "watched_root_unaccounted" | "degraded_capture"
    pending_decision_id: str | None
    entry_type: str
    size_bytes: int
    file_count: int
    dir_count: int
    mtime_ns: int
    first_seen_at: str
    last_seen_at: str
    seen_runs: int
    why: str
    hints: dict[str, Any] = field(default_factory=dict)
    holder_evidence: dict[str, Any] = field(default_factory=dict)
    witness: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "canonical_path": self.canonical_path,
            "watched_root": self.watched_root,
            "source_kind": self.source_kind,
            "pending_decision_id": self.pending_decision_id,
            "entry_type": self.entry_type,
            "size_bytes": self.size_bytes,
            "file_count": self.file_count,
            "dir_count": self.dir_count,
            "mtime_ns": self.mtime_ns,
            "first_seen_at": self.first_seen_at,
            "last_seen_at": self.last_seen_at,
            "seen_runs": self.seen_runs,
            "why": self.why,
            "hints": self.hints,
            "holder_evidence": self.holder_evidence,
            "witness": self.witness,
        }


@dataclass
class HealthVerdict:
    schema_version: int
    state: str  # "ok" | "degraded" | "red"
    checked_at: str
    published_at: str
    published_by_tier: str | None
    tool_commit: str | None
    problems: list[str]
    notices: list[dict[str, Any]]
    unaccounted: list[dict[str, Any]]
    unaccounted_count: int
    active_decisions_count: int
    recent_delete_receipts: list[dict[str, Any]]
    tiers: dict[str, dict[str, Any]]
    domains: dict[str, dict[str, Any]]
    alarms: dict[str, dict[str, Any]]
    verify: dict[str, Any]
    disk_free_bytes: int | str | None
    last_success: dict[str, Any] | None
    alarm: bool
    root: str | None = None
    groups: dict[str, Any] = field(default_factory=dict)
    snapshots: dict[str, Any] = field(default_factory=dict)
    library: dict[str, Any] | None = None
    last_run: dict[str, Any] | None = None
    last_failure: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    units: dict[str, Any] = field(default_factory=dict)
    due: dict[str, dict[str, Any]] = field(default_factory=dict)
    git_second_disk: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "schema": "backup-health/2",
            "schema_version": self.schema_version,
            "state": self.state,
            "checked_at": self.checked_at,
            "published_at": self.published_at,
            "published_by_tier": self.published_by_tier,
            "tool_commit": self.tool_commit,
            "problems": list(self.problems),
            "notices": list(self.notices),
            "unaccounted": list(self.unaccounted),
            "unaccounted_count": self.unaccounted_count,
            "active_decisions_count": self.active_decisions_count,
            "recent_delete_receipts": list(self.recent_delete_receipts),
            "tiers": self.tiers,
            "domains": self.domains,
            "alarms": self.alarms,
            "verify": self.verify,
            "disk_free_bytes": self.disk_free_bytes,
            "last_success": self.last_success,
            "alarm": self.alarm,
            "root": self.root,
            "groups": self.groups,
            "snapshots": self.snapshots,
            "last_run": self.last_run,
            "last_failure": self.last_failure,
            "warnings": list(self.warnings),
            "units": self.units,
            "due": self.due,
        }
        if self.library is not None:
            out["library"] = self.library
        if self.git_second_disk is not None:
            out["git_second_disk"] = self.git_second_disk
        return out


# ---------------------------------------------------------------- helpers


def _tool_commit() -> str:
    try:
        identity = published_source.identity_from_file(HERE)
    except published_source.SourceError as err:
        return f"not known ({err})"
    if identity is not None:
        commit = identity.get("commit")
        if isinstance(commit, str) and commit.strip():
            return commit.strip()
        return "not known (published-source identity missing commit)"
    try:
        done = subprocess.run(
            ["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as err:
        return f"not known ({type(err).__name__}: {err})"
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip() or f"exit {done.returncode}"
        return f"not known ({detail})"
    out = done.stdout.strip()
    if not out:
        return "not known (empty git rev-parse output)"
    return out


def _mb(value: int | float | None) -> str:
    v = value or 0
    return f"{v / 1e6:,.0f} MB" if v >= 1e6 else f"{v / 1e3:,.0f} KB"


def _read_optional_json(path: Path, problems: list[str], label: str) -> Any:
    """Read an optional JSON file; absence returns None cleanly, unreadable/corrupt records a red problem."""
    if not path.exists():
        return None
    try:
        return read_json(path)
    except (OSError, ValueError) as err:
        problems.append(f"{label} ({path.name}) unreadable: not known ({err})")
        return None


def _list_snapshots_checked(root: Path, problems: list[str]) -> list[dict[str, Any]]:
    """List snapshots recording unreadable/corrupt receipt.json entries as red problems instead of swallowing."""
    from .vault import SNAPSHOT_RE

    out: list[dict[str, Any]] = []
    folder = Path(root) / "snapshots"
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    except OSError as err:
        problems.append(f"snapshots folder ({folder}) unreadable: not known ({err})")
        return out
    for entry in entries:
        match = SNAPSHOT_RE.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        receipt_path = Path(entry.path) / "receipt.json"
        try:
            receipt = read_json(receipt_path)
            if not isinstance(receipt, dict):
                raise ValueError(f"expected JSON object, got {type(receipt).__name__}")
        except (OSError, ValueError) as err:
            problems.append(f"snapshot {entry.name} receipt unreadable: not known ({err})")
            receipt = None
        out.append(
            {
                "name": entry.name,
                "path": Path(entry.path),
                "at": parse_stamp(match[1]),
                "tier": match[2],
                "label": match[3],
                "receipt": receipt,
            }
        )
    out.sort(key=lambda s: (s["at"], s["tier"] != "daily", s["name"]))
    return out


def _library_sets(folder: Path, regex: Any, problems: list[str] | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    except OSError as err:
        if problems is None:
            raise
        problems.append(f"Library folder ({folder}) unreadable: not known ({err})")
        return out

    for entry in entries:
        match = regex.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        receipt_path = Path(entry.path) / "receipt.json"
        if problems is None and not receipt_path.exists():
            receipt = None
        else:
            try:
                receipt = read_json(receipt_path)
                if not isinstance(receipt, dict):
                    raise ValueError(f"expected JSON object, got {type(receipt).__name__}")
            except (OSError, ValueError) as err:
                if problems is None:
                    raise
                problems.append(f"Library set {entry.name} receipt unreadable: not known ({err})")
                receipt = None
        out.append(
            {
                "name": entry.name,
                "path": Path(entry.path),
                "at": parse_stamp(match[1]),
                "label": match[2] if match.lastindex and match.lastindex >= 2 else None,
                "receipt": receipt,
            }
        )
    out.sort(key=lambda s: (s["at"], s["name"]))
    return out


def _git_last_good(snaps: list[dict[str, Any]], sources: Any) -> dict[str, dict[str, Any]]:
    wanted = set(sources)
    found: dict[str, dict[str, Any]] = {}
    for snap in reversed(snaps):
        if not wanted:
            break
        entry = ((snap["receipt"] or {}).get("groups") or {}).get("K") or {}
        if not is_clean_group_receipt(entry):
            continue
        for source in wanted.intersection(entry.get("repositories", {})):
            found[source] = snap
            wanted.remove(source)
    return found


# Asset kinds for which catalog.py makes Asset.required the Catalog owner of kind == "missing_required" alarms.
# Excludes kind == "git" (where Asset.required is always () while pack_git_group emits missing_required for missing
# roots and vanished repositories), as well as "nodes" and "rebuild".
MISSING_REQUIRED_CATALOG_KINDS: frozenset[str] = frozenset({"tree", "sqlite"})


def is_retired_group(cat: Catalog, group: Any) -> bool:
    """True iff `group` is a known Catalog asset explicitly retired via empty `tiers`."""
    if not isinstance(group, str):
        return False
    asset = cat.groups.get(group)
    return asset is not None and not asset.tiers


def _alarm_superseded_by_catalog(entry: Mapping[str, Any], cat: Catalog) -> str | None:
    """Return a supersession reason iff the current Catalog ended this alarm's obligation; else None."""
    grp = entry.get("group")
    asset = cat.groups.get(grp) if isinstance(grp, str) else None
    if asset is None:
        return None  # Fail closed: unknown group stays latched until explicit ack.
    if not asset.tiers:
        return f"group {grp} has no configured tiers (retired from capture)"
    if entry.get("kind") == "missing_required" and asset.kind in MISSING_REQUIRED_CATALOG_KINDS:
        if not asset.required:
            return f"group {grp} ({asset.kind}) has no required sources in current catalog"
        raw_src = entry.get("source")
        if isinstance(raw_src, str) and raw_src.strip():
            norm_src = posixpath.normpath(raw_src.strip()).strip("/")
            if norm_src not in asset.required:
                return f"source {norm_src} is no longer required in group {grp}"
        return None  # Fail closed: still required, or legacy alarm without structured source.
    return None  # Active shrink/emptied, or non-tree/sqlite missing_required (incl. active git K): stays latched until explicit ack.


def _domain_for_group(cat: Catalog, group: str | None) -> str:
    if group and group in cat.groups:
        return cat.groups[group].retention_domain
    return "ladder"


def _legacy_alarm_to_domains(legacy: dict[str, Any], cat: Catalog) -> dict[str, dict[str, Any]]:
    domains: dict[str, dict[str, Any]] = {}
    since = legacy.get("since") or iso(utc_now())
    for item in legacy.get("alarms") or []:
        if not isinstance(item, dict):
            continue
        grp = item.get("group")
        domain = _domain_for_group(cat, grp)
        kind_raw = str(item.get("kind") or "shrink")
        kind = "missing_required" if kind_raw == "missing" else kind_raw
        entry: dict[str, Any] = {
            "domain": domain,
            "group": grp or "A",
            "raised_at": item.get("raised_at") or since,
            "snapshot": item.get("snapshot") or "",
            "kind": kind,
            "detail": str(item.get("detail") or "migrated from legacy ALARM.json"),
            "files_before": item.get("files_before"),
            "files_after": item.get("files_after"),
            "bytes_before": item.get("bytes_before"),
            "bytes_after": item.get("bytes_after"),
            "credits_applied": list(item.get("credits_applied") or []),
            "migrated_from_v1": True,
        }
        raw_src = item.get("source")
        if isinstance(raw_src, str) and raw_src.strip():
            entry["source"] = raw_src.strip()
        domains[domain] = entry
    if not domains and legacy:
        domains["ladder"] = {
            "domain": "ladder",
            "group": "A",
            "raised_at": since,
            "snapshot": "",
            "kind": "shrink",
            "detail": str(legacy.get("note") or "migrated from legacy ALARM.json"),
            "files_before": None,
            "files_after": None,
            "bytes_before": None,
            "bytes_after": None,
            "credits_applied": [],
            "migrated_from_v1": True,
        }
    return domains


# ---------------------------------------------------------------- alarms.json v2 + locked reconciliation


def _read_alarm_store(vault_root: Path, cat: Catalog) -> tuple[dict[str, dict[str, Any]], bool]:
    """Read and structurally validate receipts/alarms.json and optional legacy ALARM.json without mutating disk."""
    receipts = Path(vault_root) / "receipts"
    legacy_path = receipts / "ALARM.json"
    v2_path = receipts / "alarms.json"
    domains: dict[str, dict[str, Any]] = {}

    if v2_path.exists():
        v2 = read_json(v2_path)
        if not isinstance(v2, dict):
            raise GuardError(f"{v2_path}: expected JSON object")
        if "domains" not in v2:
            raise GuardError(f"{v2_path}: missing required 'domains' object")
        raw_domains = v2["domains"]
        if not isinstance(raw_domains, dict):
            raise GuardError(
                f"{v2_path}: expected 'domains' to be JSON object, got {type(raw_domains).__name__}"
            )
        for dom, entry in raw_domains.items():
            if not isinstance(entry, dict):
                raise GuardError(
                    f"{v2_path}: domain {dom!r} entry must be JSON object, got {type(entry).__name__}"
                )
            domains[str(dom)] = dict(entry)

    had_legacy = legacy_path.exists()
    if had_legacy:
        legacy = read_json(legacy_path)
        if not isinstance(legacy, dict):
            raise GuardError(f"{legacy_path}: expected JSON object")
        migrated = _legacy_alarm_to_domains(legacy, cat)
        for dom, entry in migrated.items():
            domains.setdefault(dom, entry)

    return domains, had_legacy


def load_alarms(vault_root: Path, cat: Catalog) -> dict[str, dict[str, Any]]:
    """Read-only load of receipts/alarms.json merged with any unmigrated legacy ALARM.json, filtered by Catalog."""
    domains, _had_legacy = _read_alarm_store(vault_root, cat)
    return {
        dom: entry
        for dom, entry in domains.items()
        if _alarm_superseded_by_catalog(entry, cat) is None
    }


# @beacon[
#   id=backup@reconcile_alarms,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Under run.lock, validates receipts/alarms.json structure (JSON object with dict domains and object domain entries) and optional legacy ALARM.json via _read_alarm_store before any archival or write (raising GuardError and leaving files untouched on malformed structure), then archives Catalog-superseded alarms (retired tiers=[] for any kind, or ended missing_required for tree/sqlite only; active git K missing_required and unknown groups stay latched until ack) to alarm-<STAMP>-<dom>-superseded.json before atomically updating alarms.json and renaming ALARM.json last.,
# ]
def reconcile_alarms(
    vault_root: Path,
    cat: Catalog,
    now: datetime | None = None,
    *,
    superseded_out: list[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Reconcile legacy ALARM.json and Catalog-superseded alarms under run.lock (never creates ALARM.json)."""
    domains, had_legacy = _read_alarm_store(vault_root, cat)
    receipts = Path(vault_root) / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    legacy_path = receipts / "ALARM.json"
    v2_path = receipts / "alarms.json"

    now_dt = now or utc_now()
    stamp = now_dt.astimezone(timezone.utc).strftime(STAMP)
    superseded: list[str] = []
    for dom, entry in sorted(list(domains.items())):
        reason = _alarm_superseded_by_catalog(entry, cat)
        if reason is None:
            continue
        domains.pop(dom)
        archive_path = receipts / f"alarm-{stamp}-{dom}-superseded.json"
        idx = 0
        while archive_path.exists():
            idx += 1
            archive_path = receipts / f"alarm-{stamp}-{dom}-superseded-{idx}.json"
        write_json_atomic(
            archive_path,
            {
                "schema_version": 2,
                "superseded_at": iso(now_dt),
                "domain": dom,
                "reason": reason,
                "alarm": entry,
            },
        )
        superseded.append(dom)
        if superseded_out is not None:
            superseded_out.append(dom)

    if had_legacy or superseded:
        write_json_atomic(v2_path, {"schema": "backup-alarms/2", "schema_version": 2, "domains": domains})

    if had_legacy:
        archived = receipts / f"alarm-{stamp}-migrated.json"
        idx = 0
        while archived.exists():
            idx += 1
            archived = receipts / f"alarm-{stamp}-migrated-{idx}.json"
        os.replace(legacy_path, archived)

    return domains


def latch_domain_alarms(
    vault_root: Path,
    cat: Catalog,
    alarms: list[dict[str, Any]],
    snapshot: str,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """Latch scoped domain alarms into receipts/alarms.json under run.lock (never writes ALARM.json)."""
    receipts = Path(vault_root) / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    domains = reconcile_alarms(vault_root, cat, now)
    raised_iso = iso(now or utc_now())
    for item in alarms:
        grp = str(item.get("group") or "A")
        domain = str(item.get("domain") or _domain_for_group(cat, grp))
        kind_raw = str(item.get("kind") or "shrink")
        kind = "missing_required" if kind_raw == "missing" else kind_raw
        entry: dict[str, Any] = {
            "domain": domain,
            "group": grp,
            "raised_at": item.get("raised_at") or raised_iso,
            "snapshot": snapshot,
            "kind": kind,
            "detail": str(item.get("detail") or ""),
            "files_before": item.get("files_before"),
            "files_after": item.get("files_after"),
            "bytes_before": item.get("bytes_before"),
            "bytes_after": item.get("bytes_after"),
            "credits_applied": list(item.get("credits_applied") or []),
        }
        raw_src = item.get("source")
        if isinstance(raw_src, str) and raw_src.strip():
            entry["source"] = raw_src.strip()
        domains[domain] = entry
    write_json_atomic(receipts / "alarms.json", {"schema": "backup-alarms/2", "schema_version": 2, "domains": domains})
    return domains


# ---------------------------------------------------------------- run receipt helpers


def record_run(vault_root: Path, entry: dict[str, Any], prefix: str = "", *, allow_last_success: bool = True) -> None:
    """Write last-run, a verify-only last-success (on ok|degraded when allowed) or last-failure, and append runs.jsonl."""
    folder = Path(vault_root) / "receipts"
    folder.mkdir(parents=True, exist_ok=True)
    write_json_atomic(folder / f"{prefix}last-run.json", entry)
    outcome = entry.get("outcome")
    if outcome in ("ok", "degraded") and allow_last_success:
        if prefix in ("verify-", "verify-one-"):
            write_json_atomic(folder / f"{prefix}last-success.json", entry)
    elif outcome in ("failed", "alarm", "red"):
        write_json_atomic(folder / f"{prefix}last-failure.json", entry)
    log = folder / "runs.jsonl"
    try:
        if log.stat().st_size > 512 * 1024:
            os.replace(log, folder / "runs.jsonl.1")
    except FileNotFoundError:
        pass
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, separators=(",", ":")) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


# ---------------------------------------------------------------- Library & verify status projections (clock-free)


def _library_status(cat: Catalog, vault_root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {
        "root": str(cat.library_root) if cat.library_root else None,
        "credentials": cat.library_credentials,
        "problems": [],
    }
    try:
        lib = check_root(cat.library_root, LIBRARY_ID, cat)
    except GuardError as error:
        out["problems"].append(f"Library: {error}")
        return out

    daily = [s for s in _library_sets(lib / "daily", LIBRARY_DAILY_RE, out["problems"]) if s["receipt"]]
    weekly = [s for s in _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE, out["problems"]) if s["receipt"]]
    exports = _library_sets(lib / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports"), out["problems"])
    memory = _library_sets(lib / "memory", LIBRARY_MEMORY_RE, out["problems"]) if "M" in cat.groups else []
    repository = _library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE, out["problems"]) if cat.library_repository else []

    out["daily"] = {
        "count": len(daily),
        "newest": daily[-1]["name"] if daily else None,
        "finished_at": daily[-1]["receipt"].get("finished_at") if daily else None,
        "last_good_at": daily[-1]["receipt"].get("finished_at") if daily else None,
    }

    if "M" in cat.groups:
        good_m = [s for s in memory if is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get("M"))]
        out["memory"] = {
            "count": len(good_m),
            "newest": good_m[-1]["name"] if good_m else None,
            "finished_at": good_m[-1]["receipt"].get("finished_at") if good_m else None,
            "last_good_at": good_m[-1]["receipt"].get("finished_at") if good_m else None,
        }

    if cat.library_repository:
        good_r = [s for s in repository if is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get("K"))]
        out["repository"] = {
            "count": len(good_r),
            "newest": good_r[-1]["name"] if good_r else None,
            "finished_at": good_r[-1]["receipt"].get("finished_at") if good_r else None,
            "last_good_at": good_r[-1]["receipt"].get("finished_at") if good_r else None,
            "source": cat.library_repository.get("source"),
        }

    out["weekly"] = {}
    for label in ("host", "transcripts"):
        own = [s for s in weekly if s["label"] == label]
        out["weekly"][label] = {
            "count": len(own),
            "newest": own[-1]["name"] if own else None,
            "finished_at": own[-1]["receipt"].get("finished_at") if own else None,
            "last_good_at": own[-1]["receipt"].get("finished_at") if own else None,
        }

    out["exports"] = {
        "folders": len(exports),
        "files": sum(
            len(((e["receipt"] or {}).get("items") or {}).get("H", {}).get("exports") or {}) for e in exports
        ),
    }

    total = 0
    bytes_error: str | None = None
    for snap in daily + weekly + exports + memory + repository:
        try:
            total += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
        except OSError as err:
            bytes_error = f"not known ({err})"
            out["problems"].append(f"Library bytes unreadable ({snap['name']}): {bytes_error}")
    out["bytes"] = bytes_error if bytes_error is not None else total

    last = _read_optional_json(Path(vault_root) / "receipts" / "library-last-run.json", out["problems"], "Library last run")
    out["last_run"] = (
        {
            k: last.get(k)
            for k in ("set", "outcome", "started_at", "finished_at", "seconds", "reason", "error", "failures", "moved", "secrets")
        }
        if isinstance(last, dict)
        else None
    )
    if isinstance(last, dict) and last.get("outcome") in ("failed", "alarm"):
        detail = "; ".join(str(x) for x in (last.get("failures") or [last.get("error") or ""]))
        out["problems"].append(f"Library: the last run failed: {detail}"[:400])
    return out


def _verify_status(vault_root: Path) -> dict[str, Any]:
    receipts = Path(vault_root) / "receipts"
    problems: list[str] = []
    last = _read_optional_json(receipts / "verify-last-run.json", problems, "verify last run")
    good = _read_optional_json(receipts / "verify-last-success.json", problems, "verify last success")
    bad = _read_optional_json(receipts / "verify-last-failure.json", problems, "verify last failure")
    one_bad = _read_optional_json(receipts / "verify-one-last-failure.json", problems, "verify-one last failure")

    def _pick(row: Any) -> dict[str, Any] | None:
        if not isinstance(row, dict):
            return None
        return {
            "snapshot": row.get("verify") or row.get("scope"),
            "verify": row.get("verify"),
            "scope": row.get("scope"),
            "outcome": row.get("outcome"),
            "started_at": row.get("started_at"),
            "finished_at": row.get("finished_at"),
            "seconds": row.get("seconds"),
            "reason": row.get("reason"),
            "failures": row.get("failures"),
        }

    def _when(row: Any) -> tuple[str, str]:
        if not isinstance(row, dict):
            return ("", "")
        return (str(row.get("started_at") or ""), str(row.get("finished_at") or ""))

    last_failed_out: dict[str, Any] | None = None
    if isinstance(bad, dict) and _when(bad) > _when(good):
        last_failed_out = _pick(bad)
        detail = "; ".join(str(x) for x in (bad.get("failures") or [bad.get("error") or ""])[:3])
        problems.append(f"verify {bad.get('verify')} failed: {detail}"[:400])
    if isinstance(one_bad, dict) and _when(one_bad) > _when(good):
        if last_failed_out is None:
            last_failed_out = _pick(one_bad)
        detail = "; ".join(str(x) for x in (one_bad.get("failures") or [one_bad.get("error") or ""])[:2])
        problems.append(f"a verify of {one_bad.get('scope')} failed: {detail}"[:400])

    return {
        "last_ok": _pick(good),
        "last_failed": last_failed_out,
        "last_run": _pick(last),
        "problems": problems,
    }


def _apply_ignore_to_notices(
    notices: list[dict[str, Any]],
    active: ActiveDecisions,
) -> list[dict[str, Any]]:
    """Suppress non-informational degraded notices covered by active ignore decisions (C1, §5.6 #6)."""
    if not active.ignore_paths:
        return [dict(n) for n in notices]
    ign_paths = [Path(p) for p in active.ignore_paths]
    out: list[dict[str, Any]] = []
    for raw in notices:
        n = dict(raw)
        code = str(n.get("code") or "")
        path_str = str(n.get("path") or "")
        if code in DEGRADED_NOTICE_CODES and path_str.startswith("/"):
            p = Path(path_str)
            if any(p == ip or p.is_relative_to(ip) for ip in ign_paths):
                n["code"] = "ignored_degraded"
                n["detail"] = f"ignored by active decision ({code}: {n.get('detail', '')})"
                n["pinned_snapshot"] = None
        out.append(n)
    return out


def _domain_for_snapshot(snap: dict[str, Any], cat: Catalog) -> str:
    label = snap.get("label")
    if label is None:
        return "ladder"
    for asset in cat.groups.values():
        if asset.folder == label:
            return asset.retention_domain
    return str(label)


def _strict_critical_alarm_exists(alarms: dict[str, dict[str, Any]], cat: Catalog) -> bool:
    for _dom, entry in alarms.items():
        if not isinstance(entry, dict):
            return True
        if _alarm_superseded_by_catalog(entry, cat) is not None:
            continue
        if entry.get("kind") == "missing_required":
            return True
        grp = entry.get("group")
        asset = cat.groups.get(grp) if isinstance(grp, str) else None
        if asset is None:
            return True
        if asset.criticality == "critical" and asset.shrink_policy == "strict":
            return True
    return False


# ---------------------------------------------------------------- N-10 backup-due rings (Room + --first)


def _epoch_to_iso(raw: Any) -> str | None:
    """Convert a finite numeric epoch or ISO-8601 UTC value into canonical UTC ISO-8601, or None."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            return None
        return iso(datetime.fromtimestamp(val, timezone.utc))
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        try:
            val = float(text)
        except ValueError:
            parsed = _parse_iso(text)
            return iso(parsed) if parsed is not None else None
        if not math.isfinite(val):
            return None
        return iso(datetime.fromtimestamp(val, timezone.utc))
    return None


def _wake_due_to_iso(wake: Any) -> str | None:
    """Parse an `at:<epoch>` wake string into canonical UTC ISO-8601, or None when absent/unparseable."""
    if not isinstance(wake, str):
        return None
    text = wake.strip()
    if not text.startswith("at:"):
        return None
    payload = text[3:].strip()
    if not payload:
        return None
    return _epoch_to_iso(payload)


def _due_key_last_good(report: Mapping[str, Any], key: str, ring: Mapping[str, Any]) -> str | None:
    """Resolve the display-only last_good_at timestamp for one due key from report records."""
    direct = ring.get("last_good_at")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    tiers = report.get("tiers")
    if isinstance(tiers, Mapping):
        tier_entry = tiers.get(key)
        if isinstance(tier_entry, Mapping):
            val = tier_entry.get("last_good_at")
            if isinstance(val, str) and val.strip():
                return val.strip()
    if key == "verify":
        verify = report.get("verify")
        if isinstance(verify, Mapping):
            last_ok = verify.get("last_ok")
            if isinstance(last_ok, Mapping):
                val = last_ok.get("finished_at") or last_ok.get("last_good_at")
                if isinstance(val, str) and val.strip():
                    return val.strip()
            for cand in ("last_good_at", "finished_at"):
                val = verify.get(cand)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    if key == "k-second":
        sec = report.get("git_second_disk")
        if isinstance(sec, Mapping):
            for cand in ("last_good_at", "finished_at"):
                val = sec.get(cand)
                if isinstance(val, str) and val.strip():
                    return val.strip()
    if key.startswith("library-"):
        library = report.get("library")
        if isinstance(library, Mapping):
            if key.startswith("library-weekly-"):
                label = key[len("library-weekly-") :]
                weekly = library.get("weekly")
                if isinstance(weekly, Mapping):
                    sub = weekly.get(label)
                    if isinstance(sub, Mapping):
                        for cand in ("last_good_at", "finished_at"):
                            val = sub.get(cand)
                            if isinstance(val, str) and val.strip():
                                return val.strip()
            else:
                sub_key = key[len("library-") :]
                sub = library.get(sub_key)
                if isinstance(sub, Mapping):
                    for cand in ("last_good_at", "finished_at"):
                        val = sub.get(cand)
                        if isinstance(val, str) and val.strip():
                            return val.strip()
    return None


def _read_due_rings(
    cat: Catalog,
    problems: list[str],
    *,
    room: Any = None,
    include_due: bool = False,
    room_error: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Read each key in cat.backup_due_s via Room.backup_deadline(key), matching backup_status.py."""
    keys = sorted(cat.backup_due_s)
    if not keys or (room is None and not include_due and room_error is None):
        return {}
    owned_room: Any = None
    active_room = room
    eff_error = room_error
    if active_room is None and eff_error is None and include_due:
        try:
            from engine.room import Room

            owned_room = Room.open()
            active_room = owned_room
        except Exception as err:  # noqa: BLE001 — fail closed as red due reading
            eff_error = f"{type(err).__name__}: {err}"

    due_out: dict[str, dict[str, Any]] = {}
    try:
        if eff_error is not None:
            problems.append(f"backup due rings unreadable: not known ({eff_error})")
            for key in keys:
                due_out[key] = {
                    "key": key,
                    "state": "not_known",
                    "error": f"not known ({eff_error})",
                    "renewed_at": None,
                    "due_at": None,
                    "passed_at": None,
                }
            return due_out

        for key in keys:
            try:
                ans = active_room.backup_deadline(key)
            except Exception as err:  # noqa: BLE001 — fail closed as red due reading
                err_txt = f"not known ({type(err).__name__}: {err})"
                due_out[key] = {
                    "key": key,
                    "state": "not_known",
                    "error": err_txt,
                    "renewed_at": None,
                    "due_at": None,
                    "passed_at": None,
                }
                problems.append(f"backup due ring {key}: {err_txt}")
                continue

            if isinstance(ans, dict) and ans.get("ok") is True:
                data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
                msg = data.get("message") if isinstance(data.get("message"), dict) else {}
                m_state = msg.get("state")
                raw_passed = msg.get("passed_at")
                passed_at_iso: str | None = None
                if m_state == "passed" and raw_passed is not None:
                    passed_at_iso = _epoch_to_iso(raw_passed)
                renewed_at_iso = _epoch_to_iso(msg.get("created_at"))
                due_at_iso = _wake_due_to_iso(msg.get("wake"))
                due_out[key] = {
                    "key": key,
                    "n": data.get("n"),
                    "message_id": data.get("message_id"),
                    "state": m_state,
                    "wake": msg.get("wake"),
                    "renewed_at": renewed_at_iso,
                    "due_at": due_at_iso,
                    "passed_at": passed_at_iso,
                    "sender": msg.get("sender"),
                    "body": msg.get("body"),
                }
                if m_state == "passed":
                    body_text = msg.get("body") or ""
                    suffix = f": {body_text}" if body_text else ""
                    since_txt = renewed_at_iso or "not recorded"
                    due_txt = due_at_iso or "not recorded"
                    problems.append(
                        f"no renewal of the {key} backup deadline recorded since {since_txt}; "
                        f"it fell due at {due_txt} (ring passed at {passed_at_iso}){suffix}"
                    )
            else:
                code = ans.get("code") if isinstance(ans, dict) else None
                if code is None and isinstance(ans, dict) and isinstance(ans.get("error"), dict):
                    code = ans["error"].get("code")
                if code == "not_found":
                    due_out[key] = {
                        "key": key,
                        "state": "not_recorded",
                        "renewed_at": None,
                        "due_at": None,
                        "passed_at": None,
                    }
                else:
                    msg_txt = (
                        ans.get("message")
                        if isinstance(ans, dict) and ans.get("message")
                        else str(ans)
                    )
                    err_txt = f"not known ({code or 'error'}: {msg_txt})"
                    due_out[key] = {
                        "key": key,
                        "state": "not_known",
                        "error": err_txt,
                        "renewed_at": None,
                        "due_at": None,
                        "passed_at": None,
                    }
                    problems.append(f"backup due ring {key}: {err_txt}")
    finally:
        if owned_room is not None:
            owned_room.store.close()
    return due_out


# @beacon[
#   id=backup@due_first,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Primary-only (role:primary) N-10 initial backup-deadline issuer behind `oc.sh backup due --first`: validates cat.backup_due_s strictly against catalog.configured_due_keys(cat) before opening Store(create=False) and invokes engine.operations.store.issue_first_backup_deadline for each configured key, skipping only already_exists and raising loudly on any mismatch or authority refusal.,
# ]
def due_first(
    cat: Catalog,
    *,
    store: Any = None,
    caller: str | None = None,
    env: Mapping[str, Any] | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Validate cat.backup_due_s and issue missing first N-10 backup-due rings (role:primary only)."""
    due_map = _catalog.validate_backup_due_s(cat)
    ordered_keys = _catalog.configured_due_keys(cat)

    from engine.operations.store import issue_first_backup_deadline
    from engine.state import StateRefused
    from engine.store import Store, default_path

    owned_store: Any = None
    active_store = store
    if active_store is None:
        owned_store = Store.open(default_path(), create=False)
        active_store = owned_store

    issued: list[dict[str, Any]] = []
    already_present: list[str] = []
    try:
        for key in ordered_keys:
            try:
                res = issue_first_backup_deadline(
                    active_store,
                    key=key,
                    due_s=due_map[key],
                    caller=caller,
                    env=env,
                    now=now,
                )
            except StateRefused as err:
                if err.code == "already_exists":
                    already_present.append(key)
                    continue
                raise
            msg = res["message"]
            issued.append(
                {
                    "key": res["key"],
                    "n": res["n"],
                    "message_id": res["message_id"],
                    "wake": msg.get("wake"),
                    "sender": msg.get("sender"),
                    "body": msg.get("body"),
                }
            )
    finally:
        if owned_store is not None:
            owned_store.close()
    return {"issued": issued, "already_present": already_present}


def evaluate_status_with_due(cat: Catalog, ports: Any) -> HealthVerdict:
    """CLI `oc.sh backup status` entry: wires Room (from ports.store or Room.open()) into evaluate_health."""
    room = None
    if getattr(ports, "store", None) is not None:
        from engine.room import Room

        room = Room.over(ports.store)
    return evaluate_health(
        cat,
        cat.local_root,
        ports.systemd,
        ports.clock.utc_now(),
        decisions_dir=cat.decisions_dir,
        room=room,
        include_due=(room is None and bool(cat.backup_due_s)),
    )


# ---------------------------------------------------------------- evaluate_health & publish_health


# @beacon[
#   id=backup@evaluate_health,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Clock-free read-only 3-state ok|degraded|red health evaluation from recorded facts only: resolves _tool_commit via published_source.identity_from_file(HERE) first (fail-closed on SourceError; git rev-parse only outside a published snapshot), reads alarms via load_alarms/_read_alarm_store (failing closed red on malformed v2 domains container or non-object domain entries) and filters Catalog-superseded alarms (retired tiers=[] for any kind or ended tree/sqlite missing_required; active git K missing_required preserved latched), drops retired-group carried notices/unaccounted entries and gates standard-group no-copy warnings on asset.tiers, serializes systemd ExecMainExitTimestamp as units[u].exited_at ('not known'+red on unknown/empty unit Result), reads Room.backup_deadline(key) into due, computes display-only last_good_at fresh from vault records, and fails closed red on unreadable figures, corrupt decisions, runs.jsonl errors, or systemd_port errors.,
# ]
def evaluate_health(
    cat: Catalog,
    vault_root: Path | str,
    systemd_port: SystemdPort,
    now: datetime,
    *,
    decisions_dir: Path | str | None = None,
    published_by_tier: str | None = None,
    extra_notices: Sequence[dict[str, Any]] | None = None,
    unaccounted: Sequence[dict[str, Any]] | None = None,
    last_thinned_by_domain: dict[str, str] | None = None,
    room: Any = None,
    include_due: bool = False,
    room_error: str | None = None,
) -> HealthVerdict:
    """Evaluate 3-state backup health strictly read-only from recorded facts (zero clock staleness)."""
    now_utc = now.astimezone(timezone.utc)
    now_iso = iso(now_utc)
    dec_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)

    problems: list[str] = []
    warnings: list[str] = []

    try:
        active = load_active(dec_dir)
    except (OSError, GuardError) as err:
        active = ActiveDecisions()
        problems.append(f"active decisions unreadable: not known ({err})")
    if active.corrupt_files:
        problems.append(f"corrupt active decision file(s): {', '.join(active.corrupt_files)}")

    try:
        recent_receipts = [r.to_dict() for r in list_delete_receipts(dec_dir, limit=20)]
    except (OSError, GuardError, KeyError, TypeError, ValueError) as err:
        recent_receipts = []
        problems.append(f"delete receipts unreadable: not known ({err})")

    commit_val = _tool_commit()
    if commit_val.startswith("not known"):
        problems.append(f"tool_commit: {commit_val}")

    due_out = _read_due_rings(cat, problems, room=room, include_due=include_due, room_error=room_error)

    # Verify marked vault root first (§5.3 rule 1).
    try:
        root = check_root(vault_root, LOCAL_ID, cat)
    except GuardError as error:
        problems.insert(0, str(error))
        empty_tiers = {
            t: {
                "last_good_at": None,
                "last_good_snapshot": None,
                "last_outcome": None,
                "newest_run": None,
                "unit": None,
            }
            for t in ALL_HEALTH_TIERS
        }
        return HealthVerdict(
            schema_version=2,
            state="red",
            checked_at=now_iso,
            published_at=now_iso,
            published_by_tier=published_by_tier,
            tool_commit=commit_val,
            problems=problems,
            notices=[],
            unaccounted=[],
            unaccounted_count=0,
            active_decisions_count=len(active.decisions),
            recent_delete_receipts=recent_receipts,
            tiers=empty_tiers,
            domains={},
            alarms={},
            verify={"last_ok": None, "last_failed": None, "last_run": None},
            disk_free_bytes=None,
            last_success=None,
            alarm=False,
            root=str(vault_root),
            due=due_out,
        )

    receipts_dir = root / "receipts"
    prev_health_raw = _read_optional_json(receipts_dir / "health.json", problems, "previous health")
    prev_health = prev_health_raw if (isinstance(prev_health_raw, dict) and prev_health_raw.get("schema_version") == 2) else {}
    prev_domains = prev_health.get("domains") if isinstance(prev_health.get("domains"), dict) else {}

    last_run = _read_optional_json(receipts_dir / "last-run.json", problems, "last run")
    last_failure = _read_optional_json(receipts_dir / "last-failure.json", problems, "last failure")
    try:
        alarms = load_alarms(root, cat)
    except (OSError, ValueError, GuardError) as err:
        alarms = {}
        problems.append(f"alarms unreadable: not known ({err})")

    snaps = _list_snapshots_checked(root, problems)

    # Active notices (explicit from run_tier, else carried from previous health.json minus retired groups), with active ignore applied.
    if extra_notices is not None:
        raw_notices = list(extra_notices)
    else:
        raw_notices = [
            n
            for n in (prev_health.get("notices") or [])
            if not (isinstance(n, dict) and is_retired_group(cat, n.get("group")))
        ]
    notices = _apply_ignore_to_notices(raw_notices, active)

    # Unaccounted entries (explicit from run_tier, else carried from previous health.json), omitting newly ignored paths and retired degraded captures.
    if unaccounted is not None:
        unaccounted_list = [dict(u) for u in unaccounted]
    else:
        unaccounted_list = []
        ign_paths = [Path(p) for p in active.ignore_paths]
        for raw_u in prev_health.get("unaccounted") or []:
            if not isinstance(raw_u, dict):
                continue
            hints = raw_u.get("hints")
            if (
                raw_u.get("source_kind") == "degraded_capture"
                and isinstance(hints, dict)
                and is_retired_group(cat, hints.get("group"))
            ):
                continue
            cp = str(raw_u.get("canonical_path") or "")
            if cp.startswith("/") and any(Path(cp) == ip or Path(cp).is_relative_to(ip) for ip in ign_paths):
                continue
            u_copy = dict(raw_u)
            u_copy["pending_decision_id"] = active.pending_delete_id(cp)
            unaccounted_list.append(u_copy)

    # Gather historical runs across runs.jsonl(.1) and verify-last-success.json; count unparsable lines as red!
    good_runs: list[dict[str, Any]] = []
    newest_run_by_tier: dict[str, dict[str, Any]] = {}
    for log_name in ("runs.jsonl.1", "runs.jsonl"):
        log_path = receipts_dir / log_name
        try:
            stream = log_path.open(encoding="utf-8")
        except FileNotFoundError:
            continue
        except OSError as err:
            problems.append(f"{log_name} unreadable: not known ({err})")
            continue
        bad_lines = 0
        try:
            for raw_line in stream:
                if not raw_line.strip():
                    continue
                try:
                    row = json.loads(raw_line)
                except ValueError:
                    bad_lines += 1
                    continue
                if not isinstance(row, dict):
                    bad_lines += 1
                    continue
                rt = row.get("tier") or row.get("job")
                if isinstance(rt, str) and rt:
                    newest_run_by_tier[rt] = {
                        "outcome": row.get("outcome"),
                        "started_at": row.get("started_at"),
                        "finished_at": row.get("finished_at"),
                        "snapshot": row.get("snapshot") or row.get("set") or row.get("verify"),
                        "error": row.get("error"),
                    }
                if row.get("outcome") in ("ok", "degraded"):
                    good_runs.append(row)
        except OSError as err:
            problems.append(f"{log_name} read error: not known ({err})")
        finally:
            stream.close()
        if bad_lines > 0:
            problems.append(f"{log_name}: {bad_lines} unparsable line(s) (not known)")

    verify_success = _read_optional_json(receipts_dir / "verify-last-success.json", problems, "verify last success")
    if isinstance(verify_success, dict):
        good_runs.append(dict(verify_success, tier="verify"))

    # Query systemd unit states via injected SystemdPort (unit list discovered dynamically).
    _tier_to_unit, unit_to_tier, discovered_services = _discovered_unit_maps()
    unit_states: dict[str, UnitState] = {}
    if systemd_port is not None:
        try:
            unit_states = systemd_port.unit_states(list(discovered_services))
        except (OSError, RuntimeError, subprocess.SubprocessError) as err:
            problems.append(f"backup unit results could not be read: not known ({err})")
        port_err = getattr(systemd_port, "last_error", None)
        if port_err:
            problems.append(f"backup unit results could not be read: not known ({port_err})")

    units_out: dict[str, dict[str, Any]] = {}
    unit_by_tier: dict[str, dict[str, Any]] = {}
    for uname, us in sorted(unit_states.items()):
        if not uname.startswith("wsl-backup-") or us.load_state != "loaded":
            continue
        tier_key = unit_to_tier.get(uname)
        if tier_key is None:
            stem = uname.removeprefix("wsl-backup-").removesuffix(".service")
            tier_key = "verify" if stem == "weekly" else stem
        raw_result = us.result
        eff_result = "not known" if (raw_result is None or raw_result in ("", "unknown")) else raw_result
        unit_record = {
            "name": uname,
            "load_state": us.load_state,
            "result": eff_result,
            "active_state": us.active_state,
            "start": us.started_at,
            "started_at": us.started_at,
            "exited_at": us.exited_at,
            "duration_s": us.duration_s,
            "duration_seconds": us.duration_s,
            "memory_peak_bytes": us.memory_peak_bytes,
        }
        units_out[uname] = unit_record
        if tier_key in ALL_HEALTH_TIERS:
            unit_by_tier[tier_key] = {
                "name": uname,
                "result": eff_result,
                "active_state": us.active_state,
                "start": us.started_at,
                "started_at": us.started_at,
                "exited_at": us.exited_at,
                "duration_s": us.duration_s,
                "memory_peak_bytes": us.memory_peak_bytes,
            }
        if eff_result != "success":
            problems.append(
                f"{uname}: last result {eff_result}, exited {us.exited_at or 'not recorded'}, "
                f"started {us.started_at or 'not recorded'}"
            )

    # Scan newest good copy per group across snapshots (display-only recorded timestamps; zero age).
    groups_summary: dict[str, dict[str, Any]] = {}
    git_failures: set[str] = set()
    for snap in reversed(snaps):
        receipt = snap["receipt"] or {}
        for gname, gdata in (receipt.get("groups") or {}).items():
            if gname in groups_summary or not is_clean_group_receipt(gdata):
                continue
            finished = receipt.get("finished_at")
            groups_summary[gname] = {
                "snapshot": snap["name"],
                "finished_at": finished,
                "last_good_at": finished,
                "mode": gdata.get("mode"),
                "held_in": gdata.get("held_in") or gdata.get("copy_in"),
                "packed_bytes": sum(p.get("bytes", 0) for p in gdata.get("packed") or []),
                "files": gdata.get("tree_files", gdata.get("files")),
                "bytes": gdata.get("tree_bytes", gdata.get("bytes")),
                "title": gdata.get("title"),
            }
            if gname == "K":
                repositories = gdata.get("repositories") or {}
                groups_summary[gname].update(
                    repositories=len(repositories),
                    changed_worktrees=sum(r.get("dirty", 0) for r in repositories.values() if isinstance(r, dict)),
                )
                missed = gdata.get("missed_repositories") or {}
                held_map = _git_last_good(snaps, missed)
                groups_summary[gname]["missed_repositories"] = {}
                for source, miss in sorted(missed.items()):
                    last_good = held_map[source]["name"] if source in held_map else None
                    groups_summary[gname]["missed_repositories"][source] = dict(miss, last_good=last_good)
                    count = int(miss.get("consecutive", 1))
                    runs_word = "one run" if count == 1 else f"{count} consecutive runs"
                    msg = f"K: {Path(source).name} missed on {runs_word}: {miss.get('error', '')}"
                    details = f"{msg}; last good snapshot: {last_good or 'none yet'}"
                    if count >= 2:
                        git_failures.add(msg)
                        problems.append(details)
                    else:
                        warnings.append(details)

    # Check latest run failure (critical failures / NoRoomError / missing_required).
    if isinstance(last_run, dict) and last_run.get("outcome") in ("failed", "alarm"):
        if last_run.get("outcome") == "failed":
            reasons = last_run.get("failures") or ([last_run.get("error")] if last_run.get("error") else [])
            other = [r for r in reasons if r and r not in git_failures]
            if other:
                problems.append(f"the last run failed: {'; '.join(str(x) for x in other)}")

    # Compute Library and verify status (clock-free).
    lib_stat: dict[str, Any] | None = None
    if cat.library_root is not None:
        lib_stat = _library_status(cat, root)
        problems.extend(lib_stat["problems"])

    verify_stat = _verify_status(root)
    problems.extend(verify_stat["problems"])

    # Per-tier display-only last_good_at read strictly from vault records (NEVER carried from prior health.json!).
    tiers_out: dict[str, dict[str, Any]] = {}

    def _newest_tier_good(tier_name: str) -> tuple[str | None, str | None, str | None]:
        best_dt: datetime | None = None
        best_at: str | None = None
        best_snap: str | None = None
        best_outcome: str | None = None

        def _consider(ts_str: str | None, snap_name: str | None, outcome: str | None) -> None:
            nonlocal best_dt, best_at, best_snap, best_outcome
            dt = _parse_iso(ts_str)
            if dt is None:
                return
            if best_dt is None or dt > best_dt:
                best_dt = dt
                best_at = iso(dt)
                best_snap = snap_name
                best_outcome = outcome

        if tier_name == "15m":
            tier_groups = {a.group for a in cat.groups.values() if "15m" in a.tiers}
            for s in snaps:
                if s["tier"] in ("15m", "daily") and s["receipt"]:
                    gmap = s["receipt"].get("groups") or {}
                    present = [g for g in tier_groups if g in gmap]
                    if present and all(
                        is_clean_group_receipt(gmap[g])
                        for g in present
                        if cat.groups[g].criticality == "critical"
                    ):
                        _consider(s["receipt"].get("finished_at"), s["name"], "ok")
        elif tier_name == "daily":
            for s in snaps:
                if s["tier"] == "daily" and s["receipt"]:
                    gmap = s["receipt"].get("groups") or {}
                    if gmap and all(
                        is_clean_group_receipt(g)
                        for gname, g in gmap.items()
                        if gname in cat.groups and cat.groups[gname].criticality == "critical"
                    ):
                        _consider(s["receipt"].get("finished_at"), s["name"], "ok")
        elif tier_name in ("1h", "6h"):
            for s in snaps:
                if s["tier"] == tier_name and s["receipt"]:
                    gmap = s["receipt"].get("groups") or {}
                    if gmap and all(
                        is_clean_group_receipt(g)
                        for gname, g in gmap.items()
                        if gname in cat.groups and cat.groups[gname].criticality == "critical"
                    ):
                        _consider(s["receipt"].get("finished_at"), s["name"], "ok")
        elif tier_name == "library":
            if lib_stat and (lib_stat.get("daily") or {}).get("finished_at"):
                _consider(lib_stat["daily"]["finished_at"], lib_stat["daily"].get("newest"), "ok")
        elif tier_name == "verify":
            v_ok = verify_stat.get("last_ok")
            if isinstance(v_ok, dict):
                _consider(v_ok.get("finished_at"), v_ok.get("verify"), v_ok.get("outcome") or "ok")

        for row in good_runs:
            rt = row.get("tier") or row.get("job")
            if rt == tier_name or (tier_name == "15m" and rt == "daily"):
                _consider(row.get("finished_at"), row.get("snapshot") or row.get("set") or row.get("verify"), row.get("outcome"))

        return best_at, best_snap, best_outcome

    for tier_name in ALL_HEALTH_TIERS:
        last_good_at, last_good_snap, last_outcome = _newest_tier_good(tier_name)
        if tier_name in ("15m", "1h", "6h", "daily"):
            tier_configured = any(tier_name in a.tiers for a in cat.groups.values())
        elif tier_name == "library":
            tier_configured = cat.library_root is not None
        else:
            tier_configured = True
        if not tier_configured and last_outcome is None:
            last_outcome = "not_configured"
        tiers_out[tier_name] = {
            "last_good_at": last_good_at,
            "last_good_snapshot": last_good_snap,
            "last_outcome": last_outcome,
            "newest_run": newest_run_by_tier.get(tier_name),
            "unit": unit_by_tier.get(tier_name),
        }

    # Active standard group with no copy yet stays a displayed warning (never red by age; retired groups exempt).
    for gname, asset in cat.groups.items():
        if asset.tiers and gname not in groups_summary and asset.criticality != "critical":
            warnings.append(f"standard group {gname} has no copy yet")

    # K second disk display fact if configured (never red by age; errors still red).
    git_second_out: dict[str, Any] | None = None
    k_asset = cat.groups.get("K")
    second_raw = k_asset.raw.get("second_root") if k_asset is not None else None
    if second_raw:
        git_second_out = {"root": second_raw, "snapshot": None, "finished_at": None, "last_good_at": None}
        try:
            sec_root = git_second_root(cat)
            assert sec_root is not None
            sec_snaps = _list_snapshots_checked(sec_root, problems)
            copies = [
                s
                for s in sec_snaps
                if is_clean_group_receipt(((s["receipt"] or {}).get("groups") or {}).get("K"))
            ]
            if copies:
                fin = copies[-1]["receipt"].get("finished_at")
                git_second_out.update(snapshot=copies[-1]["name"], finished_at=fin, last_good_at=fin)
        except (OSError, GuardError) as error:
            problems.append(f"K second disk: {error}")

    # Alarms check (§5.3 rule 7).
    for dom, entry in sorted(alarms.items()):
        detail = entry.get("detail") or f"alarm on {dom}"
        if _strict_critical_alarm_exists({dom: entry}, cat):
            problems.append(f"alarm latched on domain {dom} since {entry.get('raised_at')}: {detail}")
        else:
            warnings.append(f"alarm latched on non-critical domain {dom}: {detail}")

    # Domain inventory & snapshot stats (fail closed on unreadable bytes / statvfs).
    counts_by_tier: dict[str, int] = {}
    domain_counts: dict[str, int] = {}
    total_snap_bytes = 0
    snap_bytes_error: str | None = None
    for snap in snaps:
        kind_key = snap["tier"] + (f"-{snap['label']}" if snap.get("label") else "")
        counts_by_tier[kind_key] = counts_by_tier.get(kind_key, 0) + 1
        dom = _domain_for_snapshot(snap, cat)
        domain_counts[dom] = domain_counts.get(dom, 0) + 1
        try:
            total_snap_bytes += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
        except OSError as err:
            snap_bytes_error = f"not known ({err})"
            problems.append(f"snapshot bytes unreadable ({snap['name']}): {snap_bytes_error}")

    domains_out: dict[str, dict[str, Any]] = {}
    for dom_id in cat.retention_domains:
        if dom_id.startswith("library-"):
            continue
        prev_d = prev_domains.get(dom_id) if isinstance(prev_domains.get(dom_id), dict) else {}
        thinned_at = (last_thinned_by_domain or {}).get(dom_id) or prev_d.get("last_thinned_at")
        domains_out[dom_id] = {
            "alarm": alarms.get(dom_id),
            "snapshot_count": domain_counts.get(dom_id, 0),
            "last_thinned_at": thinned_at,
        }

    disk_free: int | str | None
    try:
        usage = os.statvfs(root)
        disk_free = usage.f_bavail * usage.f_frsize
    except OSError as err:
        disk_free = f"not known ({err})"
        problems.append(f"disk free space unreadable: {disk_free}")

    # Deduplicate problems preserving order.
    dedup_problems: list[str] = []
    seen_p: set[str] = set()
    for p in problems:
        if p not in seen_p:
            seen_p.add(p)
            dedup_problems.append(p)

    # Top-level display-only last_success (newest good 15m/daily or newest configured tier from vault records).
    last_good_summary: dict[str, Any] | None = None
    t15 = tiers_out.get("15m") or {}
    if t15.get("last_good_at"):
        last_good_summary = {
            "snapshot": t15.get("last_good_snapshot"),
            "tier": "15m",
            "finished_at": t15.get("last_good_at"),
        }
    else:
        best_dt: datetime | None = None
        for tname in ("daily", "6h", "1h", "library", "verify"):
            ti = tiers_out.get(tname) or {}
            dt = _parse_iso(ti.get("last_good_at"))
            if dt is not None and (best_dt is None or dt > best_dt):
                best_dt = dt
                last_good_summary = {
                    "snapshot": ti.get("last_good_snapshot"),
                    "tier": tname,
                    "finished_at": ti.get("last_good_at"),
                }

    has_degraded_notice = any(str(n.get("code") or "") in DEGRADED_NOTICE_CODES for n in notices)
    if dedup_problems:
        state = "red"
    elif has_degraded_notice:
        state = "degraded"
    else:
        state = "ok"

    published_at = now_iso if published_by_tier is not None else str(prev_health.get("published_at") or now_iso)
    pub_tier = published_by_tier if published_by_tier is not None else prev_health.get("published_by_tier")

    return HealthVerdict(
        schema_version=2,
        state=state,
        checked_at=now_iso,
        published_at=published_at,
        published_by_tier=pub_tier,
        tool_commit=commit_val,
        problems=dedup_problems,
        notices=notices,
        unaccounted=unaccounted_list,
        unaccounted_count=len(unaccounted_list),
        active_decisions_count=len(active.decisions),
        recent_delete_receipts=recent_receipts,
        tiers=tiers_out,
        domains=domains_out,
        alarms=alarms,
        verify={
            "last_ok": verify_stat.get("last_ok"),
            "last_failed": verify_stat.get("last_failed"),
            "last_run": verify_stat.get("last_run"),
        },
        disk_free_bytes=disk_free,
        last_success=last_good_summary,
        alarm=bool(alarms),
        root=str(root),
        groups=groups_summary,
        snapshots={
            "count": len(snaps),
            "by_tier": counts_by_tier,
            "bytes": snap_bytes_error if snap_bytes_error is not None else total_snap_bytes,
            "oldest": snaps[0]["name"] if snaps else None,
            "newest": snaps[-1]["name"] if snaps else None,
        },
        library=lib_stat,
        last_run=last_run if isinstance(last_run, dict) else None,
        last_failure=last_failure if isinstance(last_failure, dict) else None,
        warnings=warnings,
        units=units_out,
        due=due_out,
        git_second_disk=git_second_out,
    )


# @beacon[
#   id=backup@publish_health,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Publishes receipts/health.json (schema backup-health/2) atomically (temp + os.replace) strictly under run.lock, and records the run; the retired last-success.json and library-last-success.json shims are neither written nor read (only verify-* last-success files are kept).,
# ]
def publish_health(
    verdict: HealthVerdict,
    vault_root: Path | str,
    *,
    run_entry: dict[str, Any] | None = None,
    run_prefix: str = "",
) -> Path:
    """Atomically write receipts/health.json (call ONLY while holding run.lock)."""
    receipts = Path(vault_root) / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    health_path = receipts / "health.json"
    write_json_atomic(health_path, verdict.to_dict())

    if run_entry is not None:
        allow_success = verdict.state in ("ok", "degraded") or run_prefix in ("library-", "verify-", "verify-one-")
        record_run(Path(vault_root), run_entry, prefix=run_prefix, allow_last_success=allow_success)
    return health_path


def read_health_observer(vault_root: Path | str) -> dict[str, Any]:
    """Read receipts/health.json as an observer: missing, corrupt or unknown-schema ALWAYS evaluates red (C6, §5.3 #8)."""
    path = Path(vault_root) / "receipts" / "health.json"
    try:
        data = read_json(path)
    except (OSError, ValueError) as err:
        data = None
        reason = f"{path} is missing or unreadable ({err})"
    else:
        reason = f"{path} is missing or unreadable"
    schema = data.get("schema") if isinstance(data, dict) else None
    if (
        not isinstance(data, dict)
        or data.get("state") not in ("ok", "degraded", "red")
        or (schema is not None and schema != "backup-health/2")
    ):
        return {
            "schema": "backup-health/2",
            "schema_version": 2,
            "state": "red",
            "checked_at": iso(utc_now()),
            "problems": [reason],
            "notices": [],
            "unaccounted": [],
            "unaccounted_count": 0,
            "alarm": False,
        }
    return {**data, "schema": schema or "backup-health/2"}


# @beacon[
#   id=backup@ack_alarms,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Acknowledges one domain alarm or all latched alarms in receipts/alarms.json under run.lock, reconciles legacy ALARM.json and Catalog-superseded alarms via reconcile_alarms (republishing health.json if reconciliation cleared alarms), archives each acknowledged entry to alarm-<STAMP>-<domain>-acknowledged.json, and republishes receipts/health.json atomically.,
# ]
def ack_alarms(
    cat: Catalog,
    vault_root: Path | str,
    *,
    domain: str | None = None,
    all_domains: bool = False,
    systemd_port: SystemdPort | None = None,
    now: datetime | None = None,
) -> list[str]:
    """Acknowledge scoped domain alarm(s) under run.lock and republish health.json (§5.4)."""
    root = check_root(vault_root, LOCAL_ID, cat)
    now_dt = now or utc_now()
    receipts = root / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)

    with run_lock(cat, True, "ack") as lock:
        if lock["busy"]:
            raise GuardError("a backup run is in progress; retry oc.sh backup ack in a moment")
        superseded: list[str] = []
        domains = reconcile_alarms(root, cat, now_dt, superseded_out=superseded)
        if not domains:
            if superseded:
                port = systemd_port if systemd_port is not None else DefaultSystemdPort()
                verdict = evaluate_health(cat, root, port, now_dt, decisions_dir=cat.decisions_dir)
                publish_health(verdict, root)
            return []
        if domain is not None and not all_domains:
            if domain not in domains:
                if superseded:
                    port = systemd_port if systemd_port is not None else DefaultSystemdPort()
                    verdict = evaluate_health(cat, root, port, now_dt, decisions_dir=cat.decisions_dir)
                    publish_health(verdict, root)
                return []
            targets = [domain]
        else:
            targets = sorted(domains.keys())

        stamp = now_dt.astimezone(timezone.utc).strftime(STAMP)
        acked: list[str] = []
        for dom in targets:
            entry = domains.pop(dom)
            archive_path = receipts / f"alarm-{stamp}-{dom}-acknowledged.json"
            idx = 0
            while archive_path.exists():
                idx += 1
                archive_path = receipts / f"alarm-{stamp}-{dom}-acknowledged-{idx}.json"
            write_json_atomic(
                archive_path,
                {
                    "schema_version": 2,
                    "acknowledged_at": iso(now_dt),
                    "domain": dom,
                    "alarm": entry,
                },
            )
            acked.append(dom)

        write_json_atomic(receipts / "alarms.json", {"schema": "backup-alarms/2", "schema_version": 2, "domains": domains})
        port = systemd_port if systemd_port is not None else DefaultSystemdPort()
        verdict = evaluate_health(cat, root, port, now_dt, decisions_dir=cat.decisions_dir)
        publish_health(verdict, root)
        return acked


# ---------------------------------------------------------------- render_text & render_unaccounted


def render_text(verdict: HealthVerdict | dict[str, Any]) -> str:
    """Format human-readable status from recorded timestamps and facts only (zero clock age wording)."""
    report = verdict.to_dict() if isinstance(verdict, HealthVerdict) else dict(verdict)
    lines = [f"WSL backup · {report.get('root')} · {str(report.get('state', 'red')).upper()}"]
    for problem in report.get("problems") or []:
        lines.append(f"  ! {problem}")
    for notice in report.get("notices") or []:
        code = str(notice.get("code") or "")
        if code in DEGRADED_NOTICE_CODES:
            pin = f", pinned={notice['pinned_snapshot']}" if notice.get("pinned_snapshot") else ""
            lines.append(
                f"  degraded [{code}] {notice.get('group')} {notice.get('path')}: "
                f"{notice.get('detail')} (consecutive={notice.get('consecutive', 1)}{pin})"
            )
    for warning in report.get("warnings") or []:
        lines.append(f"  warning: {warning}")
    unaccounted_count = int(report.get("unaccounted_count") or 0)
    if unaccounted_count > 0:
        lines.append(f"  unaccounted     {unaccounted_count} item(s) — run `oc.sh backup unaccounted`")
    active_dec = int(report.get("active_decisions_count") or 0)
    if active_dec > 0:
        lines.append(f"  decisions       {active_dec} active")
    success = report.get("last_success") or {}
    if success:
        lines.append(
            f"  last good run   {success.get('snapshot')} ({success.get('finished_at') or 'not recorded'})"
        )
    tiers = report.get("tiers") or {}
    if tiers:
        bits = []
        for tname in ALL_HEALTH_TIERS:
            ti = tiers.get(tname) or {}
            if ti.get("last_outcome") == "not_configured":
                continue
            outcome = ti.get("last_outcome") or "none"
            when = ti.get("last_good_at") or "never"
            bits.append(f"{tname}={outcome}({when})")
        if bits:
            lines.append("  tiers           " + " · ".join(bits))
    units = report.get("units") or {}
    if units:
        ubits = [
            f"{name}={u.get('result')} (exited={u.get('exited_at') or 'none'})"
            for name, u in sorted(units.items())
            if isinstance(u, dict)
        ]
        if ubits:
            lines.append("  units           " + " · ".join(ubits))
    due = report.get("due") or {}
    if due:
        dbits = []
        for key, ring in sorted(due.items()):
            if not isinstance(ring, dict):
                continue
            rstate = ring.get("state") or "not_known"
            renewed_txt = ring.get("renewed_at")
            due_txt = ring.get("due_at") or _wake_due_to_iso(ring.get("wake"))
            passed_txt = ring.get("passed_at")
            last_good_txt = _due_key_last_good(report, key, ring)
            parts: list[str] = []
            if renewed_txt:
                parts.append(f"renewed={renewed_txt}")
            if due_txt:
                parts.append(f"due={due_txt}")
            if passed_txt:
                parts.append(f"passed={passed_txt}")
            if not parts and ring.get("error"):
                parts.append(str(ring["error"]))
            if last_good_txt:
                parts.append(f"last_good={last_good_txt}")
            dbits.append(f"{key}={rstate}" + (f" ({', '.join(parts)})" if parts else ""))
        if dbits:
            lines.append("  due             " + " · ".join(dbits))
    for name, group in sorted((report.get("groups") or {}).items()):
        where = (
            f"unchanged since {group['held_in']}"
            if group.get("mode") == "unchanged"
            else f"{group.get('mode') or ''} {_mb(group.get('packed_bytes'))} packed".strip()
        )
        if "repositories" in group:
            changed = group.get("changed_worktrees", 0)
            where += f" · {group['repositories']} repositories, {changed} changed worktree{'s' if changed != 1 else ''}"
            if group.get("missed_repositories"):
                where += f" · {len(group['missed_repositories'])} missed"
        lines.append(
            f"  {name} {(group.get('title') or '')[:42]:<42} {group.get('finished_at') or 'not recorded'} · {where}"
        )
    snaps = report.get("snapshots") or {}
    if snaps:
        by_t = ", ".join(f"{k} {v}" for k, v in sorted((snaps.get("by_tier") or {}).items()))
        sbytes = snaps.get("bytes")
        bytes_txt = f"{sbytes / 1e9:.1f} GB" if isinstance(sbytes, (int, float)) else str(sbytes)
        dfree = report.get("disk_free_bytes")
        free_txt = f"{dfree / 1e12:.1f} TB free" if isinstance(dfree, (int, float)) else f"free {dfree}"
        lines.append(f"  snapshots       {snaps.get('count', 0)} ({by_t}) · {bytes_txt} · {free_txt}")
    library = report.get("library") or {}
    if library.get("daily"):
        weekly = ", ".join(
            f"{label} {w.get('finished_at') or 'not recorded'}" if w.get("newest") else f"{label} none"
            for label, w in (library.get("weekly") or {}).items()
        )
        lbytes = library.get("bytes")
        lbytes_txt = f"{lbytes / 1e9:.1f} GB" if isinstance(lbytes, (int, float)) else str(lbytes)
        lines.append(
            f"  Library         {library['daily']['newest']} "
            f"({library['daily'].get('finished_at') or 'not recorded'}, {library['daily']['count']} daily)"
            f" · weekly: {weekly} · {library.get('exports', {}).get('files', 0)} exports · "
            f"{lbytes_txt} · credentials {library.get('credentials')}"
        )
    verify = report.get("verify") or {}
    if verify:
        good = verify.get("last_ok") or {}
        if good:
            lines.append(
                f"  verify          {good.get('verify') or good.get('snapshot')} ok "
                f"({good.get('finished_at') or 'not recorded'})"
            )
        else:
            lines.append("  verify          none has run yet")
    failure = report.get("last_failure") or {}
    if failure:
        detail = "; ".join(str(x) for x in (failure.get("failures") or [failure.get("error") or ""]))
        lines.append(f"  last failure    {failure.get('snapshot')} {failure.get('finished_at')}: {detail}")
    else:
        lines.append("  last failure    none")
    return "\n".join(lines)


def render_unaccounted(entries: Sequence[UnaccountedEntry | dict[str, Any]]) -> str:
    """Format unaccounted entries for terminal inspection and decision authoring."""
    if not entries:
        return "no unaccounted entries"
    lines = [f"Unaccounted entries ({len(entries)}):"]
    for raw in entries:
        item = raw.to_dict() if isinstance(raw, UnaccountedEntry) else dict(raw)
        holders = item.get("holder_evidence") or {}
        in_use = "IN-USE" if holders.get("active_in_use") else "idle"
        pending = f" · pending={item['pending_decision_id']}" if item.get("pending_decision_id") else ""
        lines.append(
            f"  {item.get('item_id')} [{item.get('source_kind')}] {item.get('canonical_path')} "
            f"({item.get('entry_type')}, {item.get('file_count', 0)} files, {_mb(item.get('size_bytes'))}, "
            f"seen={item.get('seen_runs', 1)}, {in_use}{pending})"
        )
        if item.get("why"):
            lines.append(f"    why: {item['why']}")
        hints = item.get("hints") or {}
        hot = hints.get("sqlite_hot_journals") or []
        if hot:
            lines.append(f"    hot journals: {', '.join(hot[:5])}")
        unreadable = hints.get("unreadable_errors") or []
        if unreadable:
            lines.append(f"    unreadable: {'; '.join(unreadable[:5])}")
        if holders.get("open_fd_pids"):
            lines.append(f"    open_fd_pids: {holders['open_fd_pids']}")
    return "\n".join(lines)
