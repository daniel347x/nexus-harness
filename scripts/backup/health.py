"""Atomic 3-state health evaluation, publication, scoped alarms.json, and status rendering.

Implements MasterSpec [ap:K22O85] §5.1, §5.3, §5.4, and §6.5 (C6, C9, C10, C11, C18):
- `evaluate_health`: 100% read-only evaluation of `ok | degraded | red` across all 6 tiers
  (`15m`, `1h`, `6h`, `daily`, `library`, `verify`), preserving unrelated tiers' `last_good_at`
  and re-evaluating every tier's `stale` against `now` so an hourly/daily run NEVER masks a stale 15m tier.
- `publish_health`: atomic temp + `os.replace` publication of `receipts/health.json` strictly under
  `run.lock`, plus write-only backward-compatible `last-success.json` / `library-last-success.json`
  on `ok | degraded` (never on `red`) so the pre-U4 Windows watchdog never cries wolf.
- `alarms.json` v2 per-domain latching + one-time `ALARM.json` migration (never writes `ALARM.json`),
  and `ack_alarms` per-domain or `--all` acknowledgement with atomic `health.json` republication.
- `render_text` revealing every `degraded` notice immediately from run #1 (D2) and `render_unaccounted`.
"""
from __future__ import annotations

import contextlib
import json
import os
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, Sequence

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
    LONG_TIERS,
    STAMP,
    check_root,
    git_second_root,
    iso,
    list_snapshots,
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
TIER_TO_UNIT = {
    "15m": "wsl-backup-15m.service",
    "1h": "wsl-backup-1h.service",
    "6h": "wsl-backup-6h.service",
    "daily": "wsl-backup-daily.service",
    "library": "wsl-backup-library.service",
    "verify": "wsl-backup-weekly.service",
}
UNIT_TO_TIER = {v: k for k, v in TIER_TO_UNIT.items()}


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
                timeout=10,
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
    disk_free_bytes: int | None
    last_success: dict[str, Any] | None
    last_success_age_minutes: float | None
    alarm: bool
    root: str | None = None
    groups: dict[str, Any] = field(default_factory=dict)
    snapshots: dict[str, Any] = field(default_factory=dict)
    library: dict[str, Any] | None = None
    in_progress: dict[str, Any] | None = None
    last_run: dict[str, Any] | None = None
    last_failure: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)
    units: dict[str, Any] = field(default_factory=dict)
    git_second_disk: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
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
            "last_success_age_minutes": self.last_success_age_minutes,
            "alarm": self.alarm,
            "root": self.root,
            "groups": self.groups,
            "snapshots": self.snapshots,
            "in_progress": self.in_progress,
            "last_run": self.last_run,
            "last_failure": self.last_failure,
            "warnings": list(self.warnings),
            "units": self.units,
        }
        if self.library is not None:
            out["library"] = self.library
        if self.git_second_disk is not None:
            out["git_second_disk"] = self.git_second_disk
        return out


# ---------------------------------------------------------------- helpers


def _age_minutes(text: str | None, now: datetime) -> float | None:
    dt = _parse_iso(text)
    if dt is None:
        return None
    return round((now.astimezone(timezone.utc) - dt).total_seconds() / 60.0, 1)


def _busy_limit(cat: Catalog, holder_tier: str | None) -> float:
    bfm = cat.busy_fail_minutes or {}
    if holder_tier and holder_tier in bfm:
        return float(bfm[holder_tier])
    return float(bfm.get("default", 40.0))


def _tool_commit() -> str | None:
    try:
        done = subprocess.run(
            ["git", "-C", str(HERE), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
        return done.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _mb(value: int | float | None) -> str:
    v = value or 0
    return f"{v / 1e6:,.0f} MB" if v >= 1e6 else f"{v / 1e3:,.0f} KB"


def _library_sets(folder: Path, regex: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    try:
        entries = list(os.scandir(folder))
    except FileNotFoundError:
        return out
    from .vault import parse_stamp

    for entry in entries:
        match = regex.fullmatch(entry.name)
        if not match or entry.is_symlink() or not entry.is_dir(follow_symlinks=False):
            continue
        out.append(
            {
                "name": entry.name,
                "path": Path(entry.path),
                "at": parse_stamp(match[1]),
                "label": match[2] if match.lastindex and match.lastindex >= 2 else None,
                "receipt": read_json(Path(entry.path) / "receipt.json"),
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
        domains[domain] = {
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


# ---------------------------------------------------------------- alarms.json v2 + one-time ALARM.json migration


def load_alarms(vault_root: Path, cat: Catalog) -> dict[str, dict[str, Any]]:
    """Read-only load of receipts/alarms.json merged in-memory with any unmigrated legacy ALARM.json."""
    receipts = Path(vault_root) / "receipts"
    domains: dict[str, dict[str, Any]] = {}
    legacy = read_json(receipts / "ALARM.json")
    if isinstance(legacy, dict):
        domains.update(_legacy_alarm_to_domains(legacy, cat))
    v2 = read_json(receipts / "alarms.json")
    if isinstance(v2, dict) and isinstance(v2.get("domains"), dict):
        for dom, entry in v2["domains"].items():
            if isinstance(entry, dict):
                domains[str(dom)] = dict(entry)
    return domains


def migrate_legacy_alarm(
    vault_root: Path,
    cat: Catalog,
    now: datetime | None = None,
) -> dict[str, dict[str, Any]]:
    """One-time migration of legacy ALARM.json -> alarms.json (call ONLY under run.lock; never creates ALARM.json)."""
    receipts = Path(vault_root) / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    legacy_path = receipts / "ALARM.json"
    v2_path = receipts / "alarms.json"
    existing_v2 = read_json(v2_path)
    domains: dict[str, dict[str, Any]] = {}
    if isinstance(existing_v2, dict) and isinstance(existing_v2.get("domains"), dict):
        domains.update({str(k): dict(v) for k, v in existing_v2["domains"].items() if isinstance(v, dict)})
    if not legacy_path.exists():
        return domains
    legacy = read_json(legacy_path)
    if isinstance(legacy, dict):
        migrated = _legacy_alarm_to_domains(legacy, cat)
        for dom, entry in migrated.items():
            domains.setdefault(dom, entry)
    write_json_atomic(v2_path, {"schema_version": 2, "domains": domains})
    stamp = (now or utc_now()).astimezone(timezone.utc).strftime(STAMP)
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
    domains = migrate_legacy_alarm(vault_root, cat, now)
    raised_iso = iso(now or utc_now())
    for item in alarms:
        grp = str(item.get("group") or "A")
        domain = str(item.get("domain") or _domain_for_group(cat, grp))
        kind_raw = str(item.get("kind") or "shrink")
        kind = "missing_required" if kind_raw == "missing" else kind_raw
        domains[domain] = {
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
    write_json_atomic(receipts / "alarms.json", {"schema_version": 2, "domains": domains})
    return domains


# ---------------------------------------------------------------- run receipt helpers


def write_current_run(vault_root: Path, payload: dict[str, Any]) -> None:
    receipts = Path(vault_root) / "receipts"
    receipts.mkdir(parents=True, exist_ok=True)
    write_json_atomic(receipts / "current-run.json", payload)


def record_run(vault_root: Path, entry: dict[str, Any], prefix: str = "", *, allow_last_success: bool = True) -> None:
    """Write last-run, last-success (on ok|degraded when allowed) or last-failure, and append runs.jsonl."""
    folder = Path(vault_root) / "receipts"
    folder.mkdir(parents=True, exist_ok=True)
    write_json_atomic(folder / f"{prefix}last-run.json", entry)
    outcome = entry.get("outcome")
    if outcome in ("ok", "degraded") and allow_last_success:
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


# ---------------------------------------------------------------- Library & verify status projections


def _library_status(cat: Catalog, vault_root: Path, now: datetime) -> dict[str, Any]:
    out: dict[str, Any] = {
        "root": str(cat.library_root) if cat.library_root else None,
        "credentials": cat.library_credentials,
        "problems": [],
    }
    stale = cat.stale_minutes or {}
    try:
        lib = check_root(cat.library_root, LIBRARY_ID, cat)
    except GuardError as error:
        out["problems"].append(f"Library: {error}")
        return out

    import re

    daily = [s for s in _library_sets(lib / "daily", LIBRARY_DAILY_RE) if s["receipt"]]
    weekly = [s for s in _library_sets(lib / "weekly", LIBRARY_WEEKLY_RE) if s["receipt"]]
    exports = _library_sets(lib / "exports", re.compile(r"(\d{8}T\d{4}Z)-exports"))
    memory = _library_sets(lib / "memory", LIBRARY_MEMORY_RE) if "M" in cat.groups else []
    repository = _library_sets(lib / "nexus-data", LIBRARY_REPOSITORY_RE) if cat.library_repository else []

    def _set_age(s: dict[str, Any]) -> float | None:
        return _age_minutes(s["receipt"].get("finished_at"), now) if s.get("receipt") else None

    out["daily"] = {
        "count": len(daily),
        "newest": daily[-1]["name"] if daily else None,
        "finished_at": daily[-1]["receipt"].get("finished_at") if daily else None,
        "age_minutes": _set_age(daily[-1]) if daily else None,
    }
    limit = float(stale.get("library", 1560))
    newest_age = out["daily"]["age_minutes"]
    if not daily or newest_age is None or newest_age > limit:
        since = "ever" if not daily else f"{(newest_age or 0) / 60:.0f} h"
        out["problems"].append(f"Library: no daily set for {since} (limit {limit / 60:.0f} h)")

    if "M" in cat.groups:
        good_m = [s for s in memory if is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get("M"))]
        out["memory"] = {
            "count": len(good_m),
            "newest": good_m[-1]["name"] if good_m else None,
            "age_minutes": _set_age(good_m[-1]) if good_m else None,
        }
        if not good_m or out["memory"]["age_minutes"] is None or out["memory"]["age_minutes"] > limit:
            out["problems"].append(f"Library: no daily memory index within {limit / 60:.0f} h")

    if cat.library_repository:
        good_r = [s for s in repository if is_clean_group_receipt(((s["receipt"] or {}).get("items") or {}).get("K"))]
        out["repository"] = {
            "count": len(good_r),
            "newest": good_r[-1]["name"] if good_r else None,
            "age_minutes": _set_age(good_r[-1]) if good_r else None,
            "source": cat.library_repository.get("source"),
        }
        if not good_r or out["repository"]["age_minutes"] is None or out["repository"]["age_minutes"] > limit:
            out["problems"].append(f"Library: no daily nexus-data repository within {limit / 60:.0f} h")

    out["weekly"] = {}
    wlimit = float(stale.get("library_weekly", 11520))
    for label in ("host", "transcripts"):
        own = [s for s in weekly if s["label"] == label]
        out["weekly"][label] = {
            "count": len(own),
            "newest": own[-1]["name"] if own else None,
            "age_minutes": _set_age(own[-1]) if own else None,
        }
        if not own or out["weekly"][label]["age_minutes"] is None or out["weekly"][label]["age_minutes"] > wlimit:
            out["problems"].append(f"Library: no weekly {label} set within {wlimit / 1440:.0f} days")

    out["exports"] = {
        "folders": len(exports),
        "files": sum(
            len(((e["receipt"] or {}).get("items") or {}).get("H", {}).get("exports") or {}) for e in exports
        ),
    }
    total = 0
    for snap in daily + weekly + exports + memory + repository:
        with contextlib.suppress(OSError):
            total += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))
    out["bytes"] = total

    last = read_json(Path(vault_root) / "receipts" / "library-last-run.json")
    out["last_run"] = (
        {
            k: last.get(k)
            for k in ("set", "outcome", "started_at", "finished_at", "seconds", "reason", "error", "failures", "moved", "secrets")
        }
        if isinstance(last, dict)
        else None
    )
    if isinstance(last, dict) and last.get("outcome") == "failed":
        detail = "; ".join(last.get("failures") or [last.get("error") or ""])
        out["problems"].append(f"Library: the last run failed: {detail}"[:400])
    return out


def _verify_status(cat: Catalog, vault_root: Path, snaps: list[dict[str, Any]], now: datetime) -> dict[str, Any]:
    receipts = Path(vault_root) / "receipts"
    last = read_json(receipts / "verify-last-run.json")
    good = read_json(receipts / "verify-last-success.json")
    bad = read_json(receipts / "verify-last-failure.json")
    one_bad = read_json(receipts / "verify-one-last-failure.json")
    limit = float((cat.stale_minutes or {}).get("verify", 11520))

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

    problems: list[str] = []
    last_failed_out: dict[str, Any] | None = None
    if isinstance(bad, dict) and _when(bad) > _when(good):
        last_failed_out = _pick(bad)
        detail = "; ".join((bad.get("failures") or [bad.get("error") or ""])[:3])
        problems.append(f"verify {bad.get('verify')} failed: {detail}"[:400])
    if isinstance(one_bad, dict) and _when(one_bad) > _when(good):
        if last_failed_out is None:
            last_failed_out = _pick(one_bad)
        detail = "; ".join((one_bad.get("failures") or [one_bad.get("error") or ""])[:2])
        problems.append(f"a verify of {one_bad.get('scope')} failed: {detail}"[:400])

    good_at = (good or {}).get("finished_at") if isinstance(good, dict) else None
    age = _age_minutes(good_at, now) if good_at else None
    stale = False
    if good is None:
        oldest = (now.astimezone(timezone.utc) - snaps[0]["at"]).total_seconds() / 60.0 if snaps else None
        if oldest is not None and oldest > limit:
            stale = True
            problems.append(
                f"no verify has ever passed, and the backup is {oldest / 1440:.0f} days old "
                f"(limit {limit / 1440:.0f} days): oc.sh backup verify"
            )
    elif age is not None and age > limit:
        stale = True
        problems.append(
            f"no verify has passed for {age / 1440:.1f} days (limit {limit / 1440:.0f} days): oc.sh backup verify"
        )

    return {
        "last_ok": _pick(good),
        "last_failed": last_failed_out,
        "last_run": _pick(last),
        "age_minutes": age,
        "stale_limit_minutes": limit,
        "stale": stale,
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
    for dom, entry in alarms.items():
        if not isinstance(entry, dict):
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


# ---------------------------------------------------------------- evaluate_health & publish_health


# @beacon[
#   id=backup@evaluate_health,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=100% read-only evaluation of 3-state ok|degraded|red health across all 6 tiers: the newest good copy per group and each tier's last_good_at count only clean receipts (status ok, no missing_required), preserving unrelated tiers' last_good_at and re-evaluating every tier's staleness against now so hourly/daily runs never mask a stale 15m tier.,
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
) -> HealthVerdict:
    """Evaluate 3-state backup health strictly read-only (never writes health.json or takes run.lock)."""
    now_utc = now.astimezone(timezone.utc)
    now_iso = iso(now_utc)
    dec_dir = resolve_decisions_dir(decisions_dir if decisions_dir is not None else cat.decisions_dir)
    active = load_active(dec_dir)
    recent_receipts = [r.to_dict() for r in list_delete_receipts(dec_dir, limit=20)]

    # Verify marked vault root first (§5.3 rule 1).
    try:
        root = check_root(vault_root, LOCAL_ID, cat)
    except GuardError as error:
        empty_tiers = {
            t: {
                "last_good_at": None,
                "last_good_snapshot": None,
                "last_outcome": None,
                "age_minutes": None,
                "stale_minutes": float((cat.stale_minutes or {}).get(t, 45)),
                "stale": True,
                "in_progress": None,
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
            tool_commit=_tool_commit(),
            problems=[str(error)],
            notices=[],
            unaccounted=[],
            unaccounted_count=0,
            active_decisions_count=len(active.decisions),
            recent_delete_receipts=recent_receipts,
            tiers=empty_tiers,
            domains={},
            alarms={},
            verify={"last_ok": None, "last_failed": None},
            disk_free_bytes=None,
            last_success=None,
            last_success_age_minutes=None,
            alarm=False,
            root=str(vault_root),
        )

    receipts_dir = root / "receipts"
    prev_health = read_json(receipts_dir / "health.json")
    if not isinstance(prev_health, dict) or prev_health.get("schema_version") != 2:
        prev_health = {}
    prev_tiers = prev_health.get("tiers") if isinstance(prev_health.get("tiers"), dict) else {}
    prev_domains = prev_health.get("domains") if isinstance(prev_health.get("domains"), dict) else {}

    last_run = read_json(receipts_dir / "last-run.json")
    last_success_file = read_json(receipts_dir / "last-success.json")
    last_failure = read_json(receipts_dir / "last-failure.json")
    current_run = read_json(receipts_dir / "current-run.json")
    alarms = load_alarms(root, cat)
    snaps = list_snapshots(root)

    problems: list[str] = []
    warnings: list[str] = []

    # Active notices (explicit from run_tier, else carried from previous health.json), with active ignore applied.
    raw_notices = list(extra_notices) if extra_notices is not None else list(prev_health.get("notices") or [])
    notices = _apply_ignore_to_notices(raw_notices, active)

    # Unaccounted entries (explicit from run_tier, else carried from previous health.json), omitting newly ignored paths.
    if unaccounted is not None:
        unaccounted_list = [dict(u) for u in unaccounted]
    else:
        unaccounted_list = []
        ign_paths = [Path(p) for p in active.ignore_paths]
        for raw_u in prev_health.get("unaccounted") or []:
            if not isinstance(raw_u, dict):
                continue
            cp = str(raw_u.get("canonical_path") or "")
            if cp.startswith("/") and any(Path(cp) == ip or Path(cp).is_relative_to(ip) for ip in ign_paths):
                continue
            u_copy = dict(raw_u)
            u_copy["pending_decision_id"] = active.pending_delete_id(cp)
            unaccounted_list.append(u_copy)

    # Gather historical good runs across runs.jsonl(.1) and per-tier last-success files for unit recovery & tier times.
    good_runs: list[dict[str, Any]] = []
    if isinstance(last_success_file, dict):
        good_runs.append(last_success_file)
    for log_name in ("runs.jsonl.1", "runs.jsonl"):
        log_path = receipts_dir / log_name
        try:
            with log_path.open(encoding="utf-8") as stream:
                for line in stream:
                    with contextlib.suppress(ValueError):
                        row = json.loads(line)
                        if isinstance(row, dict) and row.get("outcome") in ("ok", "degraded"):
                            good_runs.append(row)
        except OSError:
            pass
    for prefix, tname in (("verify-", "verify"), ("library-", "library")):
        row = read_json(receipts_dir / f"{prefix}last-success.json")
        if isinstance(row, dict):
            good_runs.append(dict(row, tier=tname))

    # Query systemd unit states via injected SystemdPort.
    unit_states = systemd_port.unit_states(list(TIER_TO_UNIT.values())) if systemd_port is not None else {}
    if isinstance(systemd_port, DefaultSystemdPort) and systemd_port.last_error:
        warnings.append(f"backup unit results could not be read: {systemd_port.last_error}")

    units_out: dict[str, dict[str, Any]] = {}
    unit_by_tier: dict[str, dict[str, Any]] = {}
    for uname, us in sorted(unit_states.items()):
        if not uname.startswith("wsl-backup-") or us.load_state != "loaded":
            continue
        tier_key = UNIT_TO_TIER.get(uname)
        if tier_key is None:
            stem = uname.removeprefix("wsl-backup-").removesuffix(".service")
            tier_key = "verify" if stem == "weekly" else stem
        started_dt = _parse_iso(us.started_at)
        exited_dt = _parse_iso(us.exited_at)
        recovered: list[datetime] = []
        if us.result not in ("success", "unknown", "") and started_dt is not None:
            for row in good_runs:
                row_tier = row.get("tier") or row.get("job")
                if row_tier != tier_key or row.get("outcome") not in ("ok", "degraded"):
                    continue
                begin = _parse_iso(row.get("started_at"))
                finish = _parse_iso(row.get("finished_at"))
                if begin is not None and finish is not None and begin > started_dt and finish > (exited_dt or started_dt):
                    recovered.append(finish)
        recovered_at = iso(max(recovered)) if recovered else None
        unit_record = {
            "name": uname,
            "result": us.result,
            "start": us.started_at,
            "started_at": us.started_at,
            "duration_s": us.duration_s,
            "duration_seconds": us.duration_s,
            "memory_peak_bytes": us.memory_peak_bytes,
            "recovered_at": recovered_at,
        }
        units_out[uname] = unit_record
        if tier_key in ALL_HEALTH_TIERS:
            unit_by_tier[tier_key] = {
                "name": uname,
                "result": us.result,
                "start": us.started_at,
                "duration_s": us.duration_s,
                "memory_peak_bytes": us.memory_peak_bytes,
            }
        if us.result not in ("success", "unknown", "") and not recovered_at:
            problems.append(f"{uname}: last result {us.result}, started {us.started_at or 'unknown'}")

    # Active in-progress run check (current-run.json).
    in_progress_info: dict[str, Any] | None = None
    in_progress_explains_15m = False
    if isinstance(current_run, dict) and current_run.get("state") == "running" and current_run.get("tier") in LONG_TIERS:
        held = _age_minutes(current_run.get("started_at"), now_utc)
        limit = _busy_limit(cat, current_run.get("tier"))
        in_progress_info = {
            "tier": current_run["tier"],
            "started_at": current_run.get("started_at"),
            "minutes": held,
        }
        if held is not None and held <= limit:
            in_progress_explains_15m = True
        else:
            problems.append(
                f"a {current_run['tier']} run started {current_run.get('started_at')} has not finished "
                f"({held or 0:.0f} min, limit {limit:.0f})"
            )

    # Scan newest good copy per group across snapshots.
    groups_summary: dict[str, dict[str, Any]] = {}
    git_failures: set[str] = set()
    for snap in reversed(snaps):
        receipt = snap["receipt"] or {}
        for gname, gdata in (receipt.get("groups") or {}).items():
            if gname in groups_summary or not is_clean_group_receipt(gdata):
                continue
            groups_summary[gname] = {
                "snapshot": snap["name"],
                "finished_at": receipt.get("finished_at"),
                "age_minutes": _age_minutes(receipt.get("finished_at"), now_utc),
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

    # Compute Library and verify status.
    lib_stat: dict[str, Any] | None = None
    if cat.library_root is not None:
        lib_stat = _library_status(cat, root, now_utc)
        problems.extend(lib_stat["problems"])

    verify_stat = _verify_status(cat, root, snaps, now_utc)
    problems.extend(verify_stat["problems"])

    # Build per-tier freshness across all 6 tiers (preserving unrelated tiers' last_good_at, re-evaluating stale!).
    stale_cfg = cat.stale_minutes or {}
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

        # 1. Previous health.json entry (preserves unrelated tiers' last_good_at!).
        prev_t = prev_tiers.get(tier_name)
        if isinstance(prev_t, dict) and prev_t.get("last_good_at"):
            _consider(prev_t.get("last_good_at"), prev_t.get("last_good_snapshot"), prev_t.get("last_outcome"))

        # 2. Snapshots on disk.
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
            lib_ok = read_json(receipts_dir / "library-last-success.json")
            if isinstance(lib_ok, dict):
                _consider(lib_ok.get("finished_at"), lib_ok.get("set"), lib_ok.get("outcome") or "ok")
        elif tier_name == "verify":
            v_ok = verify_stat.get("last_ok")
            if isinstance(v_ok, dict):
                _consider(v_ok.get("finished_at"), v_ok.get("verify"), v_ok.get("outcome") or "ok")

        # 3. Historical good runs from runs.jsonl for exact outcome (ok vs degraded).
        for row in good_runs:
            rt = row.get("tier") or row.get("job")
            if rt == tier_name or (tier_name == "15m" and rt == "daily"):
                _consider(row.get("finished_at"), row.get("snapshot") or row.get("set") or row.get("verify"), row.get("outcome"))

        return best_at, best_snap, best_outcome

    for tier_name in ALL_HEALTH_TIERS:
        limit = float(stale_cfg.get(tier_name, 45.0))
        last_good_at, last_good_snap, last_outcome = _newest_tier_good(tier_name)
        age = _age_minutes(last_good_at, now_utc)

        if tier_name in ("15m", "1h", "6h", "daily"):
            tier_configured = any(tier_name in a.tiers for a in cat.groups.values())
        elif tier_name == "library":
            tier_configured = cat.library_root is not None
        else:  # verify
            tier_configured = True

        tier_in_progress = in_progress_info if (in_progress_info and in_progress_info.get("tier") == tier_name) else None
        if tier_name == "verify":
            is_stale = bool(verify_stat.get("stale", False))
        elif not tier_configured:
            is_stale = False
            if last_outcome is None:
                last_outcome = "not_configured"
        else:
            is_stale = (age is None) or (age > limit)
            if tier_name == "15m" and is_stale and in_progress_explains_15m:
                is_stale = False

        if is_stale and tier_name != "verify" and tier_name != "library":
            age_desc = "ever" if age is None else f"{age:.0f} min"
            problems.append(f"tier {tier_name}: no good run for {age_desc} (limit {limit:.0f} min)")

        tiers_out[tier_name] = {
            "last_good_at": last_good_at,
            "last_good_snapshot": last_good_snap,
            "last_outcome": last_outcome,
            "age_minutes": age,
            "stale_minutes": limit,
            "stale": is_stale,
            "in_progress": tier_in_progress or (in_progress_info if tier_name == "15m" and in_progress_explains_15m else None),
            "unit": unit_by_tier.get(tier_name),
        }

    # Per-group freshness checks.
    for gname, asset in cat.groups.items():
        limit = min(float(stale_cfg.get(t, 45.0)) for t in asset.tiers)
        if gname in groups_summary:
            groups_summary[gname]["stale_limit_minutes"] = limit
        if gname not in groups_summary:
            if asset.criticality == "critical":
                problems.append(f"group {gname} has no good copy")
            else:
                warnings.append(f"standard group {gname} has no copy yet")
        else:
            gage = groups_summary[gname].get("age_minutes")
            if gage is not None and gage > limit and not (in_progress_explains_15m and "15m" in asset.tiers):
                if asset.criticality == "critical":
                    label = "published Git run" if gname == "K" else "good copy"
                    problems.append(f"group {gname}: the newest {label} is {gage:.0f} min old (limit {limit:.0f} min)")

    # K second disk check if configured.
    git_second_out: dict[str, Any] | None = None
    k_asset = cat.groups.get("K")
    second_raw = k_asset.raw.get("second_root") if k_asset is not None else None
    if second_raw:
        git_second_out = {"root": second_raw, "snapshot": None}
        try:
            sec_root = git_second_root(cat)
            assert sec_root is not None
            copies = [
                s
                for s in list_snapshots(sec_root)
                if is_clean_group_receipt(((s["receipt"] or {}).get("groups") or {}).get("K"))
            ]
            if copies:
                git_second_out.update(
                    snapshot=copies[-1]["name"],
                    age_minutes=_age_minutes(copies[-1]["receipt"].get("finished_at"), now_utc),
                )
            if not copies or git_second_out.get("age_minutes") is None or git_second_out["age_minutes"] > float(stale_cfg.get("daily", 1560)):
                problems.append("K second disk has no fresh copy")
        except (OSError, GuardError) as error:
            problems.append(f"K second disk: {error}")

    # Alarms check (§5.3 rule 7).
    for dom, entry in sorted(alarms.items()):
        detail = entry.get("detail") or f"alarm on {dom}"
        if _strict_critical_alarm_exists({dom: entry}, cat):
            problems.append(f"alarm latched on domain {dom} since {entry.get('raised_at')}: {detail}")
        else:
            warnings.append(f"alarm latched on non-critical domain {dom}: {detail}")

    # Domain inventory & snapshot stats.
    counts_by_tier: dict[str, int] = {}
    domain_counts: dict[str, int] = {}
    total_snap_bytes = 0
    for snap in snaps:
        kind_key = snap["tier"] + (f"-{snap['label']}" if snap.get("label") else "")
        counts_by_tier[kind_key] = counts_by_tier.get(kind_key, 0) + 1
        dom = _domain_for_snapshot(snap, cat)
        domain_counts[dom] = domain_counts.get(dom, 0) + 1
        with contextlib.suppress(OSError):
            total_snap_bytes += sum(e.stat(follow_symlinks=False).st_size for e in os.scandir(snap["path"]))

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

    disk_free: int | None = None
    with contextlib.suppress(OSError):
        usage = os.statvfs(root)
        disk_free = usage.f_bavail * usage.f_frsize

    # Deduplicate problems preserving order.
    dedup_problems: list[str] = []
    seen_p: set[str] = set()
    for p in problems:
        if p not in seen_p:
            seen_p.add(p)
            dedup_problems.append(p)

    # Top-level backward-compatible last_success (reflects newest good 15m/daily run if present, else last-success.json).
    last_good_summary: dict[str, Any] | None = None
    t15 = tiers_out.get("15m") or {}
    if t15.get("last_good_at"):
        last_good_summary = {
            "snapshot": t15.get("last_good_snapshot"),
            "tier": "15m",
            "finished_at": t15.get("last_good_at"),
        }
    elif isinstance(last_success_file, dict) and last_success_file.get("finished_at"):
        last_good_summary = {
            "snapshot": last_success_file.get("snapshot"),
            "tier": last_success_file.get("tier"),
            "finished_at": last_success_file.get("finished_at"),
        }
    else:
        # Fall back to newest configured tier with a good run (e.g., daily-only test catalogs).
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

    last_success_age = (
        _age_minutes(last_good_summary.get("finished_at"), now_utc) if isinstance(last_good_summary, dict) else None
    )

    # Exact §5.3 3-state determination.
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
        tool_commit=_tool_commit(),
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
            "age_minutes": verify_stat.get("age_minutes"),
        },
        disk_free_bytes=disk_free,
        last_success=last_good_summary,
        last_success_age_minutes=last_success_age,
        alarm=bool(alarms),
        root=str(root),
        groups=groups_summary,
        snapshots={
            "count": len(snaps),
            "by_tier": counts_by_tier,
            "bytes": total_snap_bytes,
            "oldest": snaps[0]["name"] if snaps else None,
            "newest": snaps[-1]["name"] if snaps else None,
        },
        library=lib_stat,
        in_progress=in_progress_info,
        last_run=last_run if isinstance(last_run, dict) else None,
        last_failure=last_failure if isinstance(last_failure, dict) else None,
        warnings=warnings,
        units=units_out,
        git_second_disk=git_second_out,
    )


# @beacon[
#   id=backup@publish_health,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Publishes receipts/health.json atomically (temp + os.replace) strictly under run.lock, and maintains write-only backward-compatible last-success.json (and library-last-success.json) strictly on ok|degraded states (never on red) so pre-U4 Windows watchdog never cries wolf.,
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
    elif verdict.state in ("ok", "degraded") and isinstance(verdict.last_success, dict):
        # Maintain backward-compatible write-only last-success.json on ok|degraded (never on red; §5.3, C18).
        ls_path = receipts / "last-success.json"
        existing = read_json(ls_path)
        new_ts = _parse_iso(verdict.last_success.get("finished_at"))
        old_ts = _parse_iso(existing.get("finished_at")) if isinstance(existing, dict) else None
        if new_ts is not None and (old_ts is None or new_ts >= old_ts):
            write_json_atomic(
                ls_path,
                {
                    "snapshot": verdict.last_success.get("snapshot"),
                    "tier": verdict.last_success.get("tier"),
                    "outcome": verdict.state,
                    "finished_at": verdict.last_success.get("finished_at"),
                },
            )
    return health_path


def read_health_observer(vault_root: Path | str) -> dict[str, Any]:
    """Read receipts/health.json as an observer: missing or corrupt ALWAYS evaluates red (C6, §5.3 #8)."""
    path = Path(vault_root) / "receipts" / "health.json"
    data = read_json(path)
    if not isinstance(data, dict) or data.get("state") not in ("ok", "degraded", "red"):
        return {
            "schema_version": 2,
            "state": "red",
            "checked_at": iso(utc_now()),
            "problems": [f"{path} is missing or unreadable"],
            "notices": [],
            "unaccounted": [],
            "unaccounted_count": 0,
            "alarm": False,
        }
    return data


# @beacon[
#   id=backup@ack_alarms,
#   slice_labels=opc-backup,
#   kind=ast,
#   comment=Acknowledges one domain alarm or all latched alarms in receipts/alarms.json under run.lock, archives each acknowledged entry to alarm-<STAMP>-<domain>-acknowledged.json, migrates any legacy ALARM.json, and republishes receipts/health.json atomically.,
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

    with run_lock(cat, 60, "ack") as lock:
        if lock["busy"]:
            raise GuardError("a backup run is in progress; retry oc.sh backup ack in a moment")
        domains = migrate_legacy_alarm(root, cat, now_dt)
        if not domains:
            return []
        if domain is not None and not all_domains:
            if domain not in domains:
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

        write_json_atomic(receipts / "alarms.json", {"schema_version": 2, "domains": domains})
        port = systemd_port if systemd_port is not None else DefaultSystemdPort()
        verdict = evaluate_health(cat, root, port, now_dt, decisions_dir=cat.decisions_dir)
        publish_health(verdict, root)
        return acked


# ---------------------------------------------------------------- render_text & render_unaccounted


def render_text(verdict: HealthVerdict | dict[str, Any]) -> str:
    """Format human-readable status, immediately revealing every degraded notice from run #1 (D2)."""
    report = verdict.to_dict() if isinstance(verdict, HealthVerdict) else dict(verdict)
    lines = [f"WSL backup · {report.get('root')} · {str(report.get('state', 'red')).upper()}"]
    for problem in report.get("problems") or []:
        lines.append(f"  ! {problem}")
    # Revelation invariant (D2): reveal EVERY non-informational degraded notice immediately from run #1.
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
    running = report.get("in_progress")
    if running:
        lines.append(
            f"  in progress     a {running['tier']} run since {running['started_at']} "
            f"({running.get('minutes') or 0:.0f} min)"
        )
    success = report.get("last_success") or {}
    if success:
        lines.append(
            f"  last good run   {success.get('snapshot')}, {report.get('last_success_age_minutes') or 0:.0f} min ago"
        )
    tiers = report.get("tiers") or {}
    if tiers:
        bits = []
        for tname in ALL_HEALTH_TIERS:
            ti = tiers.get(tname) or {}
            if ti.get("last_outcome") == "not_configured":
                continue
            age = ti.get("age_minutes")
            flag = "STALE" if ti.get("stale") else (ti.get("last_outcome") or "none")
            age_txt = f"{age:.0f}m" if isinstance(age, (int, float)) else "never"
            bits.append(f"{tname}={flag}({age_txt})")
        if bits:
            lines.append("  tiers           " + " · ".join(bits))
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
            f"  {name} {(group.get('title') or '')[:42]:<42} {group.get('age_minutes') or 0:.0f} min ago · {where}"
        )
    snaps = report.get("snapshots") or {}
    if snaps:
        by_t = ", ".join(f"{k} {v}" for k, v in sorted((snaps.get("by_tier") or {}).items()))
        lines.append(
            f"  snapshots       {snaps.get('count', 0)} ({by_t}) · {snaps.get('bytes', 0) / 1e9:.1f} GB · "
            f"{(report.get('disk_free_bytes') or 0) / 1e12:.1f} TB free"
        )
    library = report.get("library") or {}
    if library.get("daily"):
        weekly = ", ".join(
            f"{label} {(w.get('age_minutes') or 0) / 1440:.1f} d ago" if w.get("newest") else f"{label} none"
            for label, w in (library.get("weekly") or {}).items()
        )
        lines.append(
            f"  Library         {library['daily']['newest']} "
            f"{(library['daily'].get('age_minutes') or 0) / 60:.1f} h ago ({library['daily']['count']} daily)"
            f" · weekly: {weekly} · {library.get('exports', {}).get('files', 0)} exports · "
            f"{(library.get('bytes') or 0) / 1e9:.1f} GB · credentials {library.get('credentials')}"
        )
    verify = report.get("verify") or {}
    if verify:
        good = verify.get("last_ok") or {}
        if good:
            lines.append(
                f"  verify          {good.get('verify') or good.get('snapshot')} ok, "
                f"{(verify.get('age_minutes') or 0) / 1440:.1f} d ago"
            )
        else:
            lines.append("  verify          none has run yet")
    failure = report.get("last_failure") or {}
    if failure:
        detail = "; ".join(failure.get("failures") or [failure.get("error") or ""])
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
        if holders.get("open_fd_pids"):
            lines.append(f"    open_fd_pids: {holders['open_fd_pids']}")
    return "\n".join(lines)
