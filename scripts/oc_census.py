#!/usr/bin/env python3
"""The daily store census (P4 [ap:4DPUFC] rev 2.8 plus [ap:YPAYMJ] Amendment 3 and [ap:PYL0DZ] item 5).

One limits table; headers, bounded allocated folder bytes (200,000-entry walk ceiling), /proc RSS,
journal disk usage and owners' records. No live SQLite connection and no Antigravity CLI listing.
Only --tables opens SQLite, on a temporary backup copy. --weekly measures slow 9P outside-root paths
outside the two-minute daily run. --report-only measures and judges without intake, report writes or
report pruning.
"""
from __future__ import annotations

import argparse
from collections.abc import Mapping
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import fnmatch
import glob
import gzip
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time


HERE = Path(__file__).resolve().parent
UTC = timezone.utc
DAY = 86400
MIB = 1 << 20
REPORT_DAYS = 60
DAILY_STALE = 36 * 3600
NEXUS_STALE = 3600
WALK_ENTRY_CEILING = 200_000
_JOURNAL_SIZE_RE = re.compile(r"take up\s+([0-9]+(?:\.[0-9]+)?)\s*([KMGTPE]?)(?:i?B)?", re.IGNORECASE)
_IEC = {"": 1, "K": 1 << 10, "M": 1 << 20, "G": 1 << 30, "T": 1 << 40, "P": 1 << 50, "E": 1 << 60}


def stamp(at):
    return datetime.fromtimestamp(at, UTC).isoformat().replace("+00:00", "Z")


def epoch(value):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return (parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)).timestamp()
        except ValueError:
            return None
    return None


def report_dir():
    return Path.home() / ".local/state/opencode-companion/census"


def load_table(path=None):
    with open(path or HERE.parent / "config/census.json", encoding="utf-8") as stream:
        return json.load(stream)


def _json(path):
    try:
        with open(path, encoding="utf-8") as stream:
            value = json.load(stream)
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _path(value, home):
    return Path(str(home) + value[1:]) if value.startswith("~/") else Path(value)


def _paths(line, home, field="paths"):
    found = []
    for pattern in line.get(field, []):
        expanded = str(_path(pattern, home))
        found.extend(Path(p) for p in glob.glob(expanded)) if glob.has_magic(expanded) else found.append(Path(expanded))
    return list(dict.fromkeys(found))


def _under(path, root):
    return path == root or root in path.parents


def idle_io():
    """The unit is idle already; hand calls put their walks and inherited children at the same I/O priority."""
    try:
        done = subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True,
                              text=True, timeout=5)
        return "idle" if done.returncode == 0 else "idle I/O priority could not be set"
    except (OSError, subprocess.TimeoutExpired):
        return "idle I/O priority is unavailable"


def sqlite_header(path):
    """Exactly 100 bytes, closed immediately. This function never connects to SQLite or reads a WAL body."""
    path = Path(path)
    with open(path, "rb") as stream:
        raw = stream.read(100)
    if len(raw) != 100 or raw[:16] != b"SQLite format 3\0":
        raise ValueError(f"{path}: no complete SQLite header")
    page_size = struct.unpack_from(">H", raw, 16)[0]
    page_size = 65536 if page_size == 1 else page_size
    pages = struct.unpack_from(">I", raw, 28)[0]
    free = struct.unpack_from(">I", raw, 36)[0]
    if page_size < 512 or page_size > 65536 or page_size & (page_size - 1) or free > pages:
        raise ValueError(f"{path}: invalid SQLite page geometry")
    try:
        wal = Path(str(path) + "-wal").stat().st_size
    except FileNotFoundError:
        wal = 0
    live = (pages - free) * page_size
    return {"value": live, "live_bytes": live, "file_bytes": path.stat().st_size, "wal_bytes": wal,
            "page_size": page_size, "page_count": pages, "live_pages": pages - free,
            "freelist_count": free, "free_bytes": free * page_size}


def _is_slow_9p(path):
    return str(path).startswith("/mnt/")


def _nexus_repo_path(spec, home):
    """The one strict export.json predicate: default_path only when the relocation file does not exist.

    An existing export.json that is unreadable, malformed, non-object, or carries an empty, non-string or
    relative repository fails closed with None instead of silently pinning the old repository.
    """
    settings_path = spec.get("settings_path")
    if settings_path:
        path = _path(settings_path, home)
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            default = spec.get("default_path")
            return _path(default, home) if default else None
        except OSError:
            return None
        try:
            data = json.loads(raw_text)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        repository = data.get("repository")
        if not isinstance(repository, str) or not repository.strip():
            return None
        from nexus_adapter import windows_to_wsl
        resolved = windows_to_wsl(Path(repository.strip()).expanduser())
        return resolved if resolved.is_absolute() else None
    default = spec.get("default_path")
    return _path(default, home) if default else None


def _saved_conversations(path):
    """Count saved native .db files directly without opening SQLite or calling the CLI."""
    try:
        with os.scandir(path) as listing:
            return sum(1 for entry in listing if entry.name.endswith(".db"))
    except FileNotFoundError:
        return 0


def _parse_journal_bytes(text):
    match = _JOURNAL_SIZE_RE.search(text or "")
    if not match:
        raise ValueError(f"journalctl disk-usage output could not be parsed: {text!r}")
    return int(round(float(match.group(1)) * _IEC[match.group(2).upper()]))


def _journal_usage():
    out = {}
    for key, argv in (("system", ["journalctl", "--disk-usage"]),
                      ("user", ["journalctl", "--user", "--disk-usage"])):
        done = subprocess.run(argv, capture_output=True, text=True, timeout=10)
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or f"{' '.join(argv)} exited with {done.returncode}")
        text = (done.stdout or done.stderr).strip()
        out[f"{key}_bytes"] = _parse_journal_bytes(text)
        out[f"{key}_raw"] = text
    out["value"] = out["system_bytes"] + out["user_bytes"]
    return out


def _line_ceiling(line, default=WALK_ENTRY_CEILING):
    value = line.get("ceiling")
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else default


class _Trees:
    """One metadata walk per outer root, bounded by per-line or default walk_ceiling entries per folder budget."""

    def __init__(self, roots, targets, *, walk_ceiling=WALK_ENTRY_CEILING, path_ceilings=None):
        self.sizes = {}
        self.counts = {}
        self.errors = {}
        self.truncated = set()
        self.top_children = {}
        self.entries = []
        self.walk_ceiling = walk_ceiling
        self.path_ceilings = dict(path_ceilings or {})
        root_set = set(roots)
        target_set = set(targets)
        wanted = root_set | target_set
        outer = []
        for path in sorted(wanted, key=lambda p: (len(p.parts), str(p))):
            if not any(_under(path, parent) for parent in outer):
                outer.append(path)

        def walk(path, *, top_root=None, budget=None, budget_owner=None, budget_limit=None, seen=None):
            if seen is None:
                seen = set()
            is_container_root = path in root_set and path not in target_set
            starts_budget = (budget is None or path in target_set or
                             (top_root is not None and top_root not in target_set))
            if starts_budget:
                budget = [0, False]
                budget_owner = path
                budget_limit = self.path_ceilings.get(path, walk_ceiling)
            try:
                st = path.lstat()
                is_link = path.is_symlink()
                is_dir = not is_link and path.is_dir()
                # Deduplicate hardlinked non-directory inodes (e.g. runtime blob pool) within an outer walk.
                if not is_dir and st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    if key in seen:
                        value = 0
                    else:
                        seen.add(key)
                        value = st.st_blocks * 512
                else:
                    value = st.st_blocks * 512
                count = 0
                children_sizes = []
                if is_dir:
                    with os.scandir(path) as listing:
                        children = sorted(listing, key=lambda item: item.name)
                    for child in children:
                        sub = Path(child.path)
                        sub_own_budget = is_container_root or sub in target_set
                        if not sub_own_budget:
                            if budget[0] >= budget_limit:
                                budget[1] = True
                                self.truncated.add(budget_owner)
                                break
                            budget[0] += 1
                        sub_size, sub_count = walk(
                            sub,
                            top_root=path if path in root_set else None,
                            budget=None if sub_own_budget else budget,
                            budget_owner=None if sub_own_budget else budget_owner,
                            budget_limit=None if sub_own_budget else budget_limit,
                            seen=seen,
                        )
                        count += 1 + sub_count
                        if sub_size is None:
                            self.errors[path] = self.errors.get(sub, "an entry could not be measured")
                        else:
                            value += sub_size
                            if path in wanted:
                                children_sizes.append({"name": sub.name, "path": str(sub), "bytes": sub_size})
                if path in self.errors:
                    value = None
                if path in wanted:
                    self.sizes[path] = value
                    self.counts[path] = count
                    if children_sizes:
                        self.top_children[path] = sorted(children_sizes, key=lambda r: (-r["bytes"], r["name"]))[:10]
                if top_root is not None:
                    entry_partial = path in self.truncated or (
                        top_root in target_set and budget_owner in self.truncated and budget[1])
                    self.entries.append({
                        "root": str(top_root), "path": str(path), "name": path.name,
                        "kind": "symlink" if is_link else "tree" if is_dir else "file",
                        "value": value, "entry_count": count,
                        **({"partial": True} if entry_partial else {}),
                        **({"missing": self.errors[path]} if path in self.errors else {}),
                    })
                return value, count
            except FileNotFoundError:
                if path in wanted:
                    self.sizes[path] = 0
                    self.counts[path] = 0
                self.errors[path] = "path is absent"
                return 0, 0
            except OSError as error:
                self.errors[path] = str(error)
                if path in wanted:
                    self.sizes[path] = None
                    self.counts[path] = 0
                return None, 0

        for root in sorted(outer):
            walk(root)
        # Visit any nested target missed because an ancestor stopped at walk_ceiling, or absent targets.
        for target in sorted(wanted.difference(self.sizes), key=lambda p: (len(p.parts), str(p))):
            try:
                target.lstat()
            except FileNotFoundError:
                self.sizes[target] = 0
                self.counts[target] = 0
            except OSError as error:
                self.sizes[target] = None
                self.counts[target] = 0
                self.errors[target] = str(error)
            else:
                walk(target)

    def is_partial(self, paths, excludes=()):
        return any(
            any(_under(node, p) for p in paths) and not any(_under(node, e) for e in excludes)
            for node in self.truncated
        )


def _tree_reading(trees, paths, excludes=(), *, walk_ceiling=WALK_ENTRY_CEILING, include_largest=False):
    present = [p for p in paths if trees.sizes.get(p) is not None]
    if paths and len(present) != len(paths):
        return {
            "value": None,
            "missing": "; ".join(f"{p}: {trees.errors.get(p, 'not measured')}" for p in paths if p not in present),
            "paths": [str(p) for p in paths],
        }
    value = sum(trees.sizes[p] for p in present) - sum(trees.sizes.get(p) or 0 for p in excludes)
    count = max(0, sum(trees.counts.get(p, 0) for p in present) - sum(trees.counts.get(p, 0) for p in excludes))
    partial = trees.is_partial(paths, excludes) or count > walk_ceiling
    out = {"value": value, "paths": [str(p) for p in paths], "entry_count": count}
    if partial:
        out.update(partial=True, walk_ceiling=walk_ceiling)
    if include_largest:
        largest = [
            child for p in present for child in trees.top_children.get(p, [])
            if not any(_under(Path(child["path"]), e) for e in excludes)
        ]
        if largest:
            out["largest_folders"] = sorted(largest, key=lambda r: (-r["bytes"], r["name"]))[:10]
    return out


def _field(row, key):
    """Read a process-sample field from a Mapping fixture or from a real `ProcessSample` attribute."""
    if isinstance(row, Mapping):
        return row.get(key)
    return getattr(row, key, None)


def _process_reading(source, rows, home):
    def matches(row):
        argv = _field(row, "argv") or ()
        if not any(fnmatch.fnmatchcase(str(_field(row, "exe") or ""), str(_path(p, home)))
                   for p in source.get("executable_paths", [])):
            return False
        if source.get("comm_patterns") and not any(fnmatch.fnmatchcase(str(_field(row, "comm") or ""), p)
                                                   for p in source["comm_patterns"]):
            return False
        if source.get("script_paths") and not any(fnmatch.fnmatchcase(arg, str(_path(p, home)))
                                                  for p in source["script_paths"] for arg in argv[1:]):
            return False
        return all(arg in argv[1:] for arg in source.get("args", []))

    selected = [r for r in rows if matches(r)]
    return {"value": sum(_field(r, "rss") or 0 for r in selected) if selected else None,
            "pids": [_field(r, "pid") for r in selected],
            **({} if selected else {"missing": "no process matched the executable path"})}


def _vitals():
    done = subprocess.run(["/bin/bash", str(HERE / "oc.sh"), "vitals", "--since", "24h", "--json"],
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "vitals could not be read")
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def _host_health():
    """The read-only host projection: `Room.health()["host"]` plus its close receipts; never a host RPC."""
    import oc_meta
    unavailable = {
        "status": "missing",
        "present": False,
        "stale": True,
        "polled_at": None,
        "age_s": None,
        "observer_active": False,
        "lifecycle_active": False,
        "forget_neon": False,
        "antigravity_native": None,
        "lifecycle": None,
        "lifecycle_memory": None,
        "lifecycle_memory_at": None,
        "lifecycle_memory_stale": True,
        "closes": [],
    }
    try:
        with oc_meta.open_room() as room:
            ans = room.health()
            closes_ans = room.closes(limit=100)
    except Exception:
        return unavailable
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        return unavailable
    cov = ans.get("coverage") or {}
    if not isinstance(cov, Mapping) or cov.get("store") != "ok":
        return unavailable
    data = ans.get("data") or {}
    keeper = data.get("keeper") or {}
    if isinstance(keeper, Mapping) and keeper.get("stale") is True:
        return unavailable
    host = data.get("host")
    if not isinstance(host, dict) or host.get("present") is not True:
        status = host.get("status", "missing") if isinstance(host, dict) else "missing"
        return {**unavailable, "status": status}
    closes_items = closes_ans.get("items") if isinstance(closes_ans, dict) and closes_ans.get("ok") else []
    return {**host, "present": True, "closes": list(closes_items or ())}


def _memory_reading(records, line):
    records = sorted(records, key=lambda r: r["t"])
    start = previous = None
    longest = 0
    values = []
    limit = line["line"]
    for record in records:
        value = (record.get("mem") or {}).get("available_mb")
        value = value * MIB if isinstance(value, (int, float)) else None
        if value is not None:
            values.append(value)
        # The vitals timer samples once a minute. Missing minutes do not prove an uninterrupted low span.
        consecutive = previous is not None and 0 < record["t"] - previous <= 90
        if value is not None and value < limit:
            start = start if consecutive and start is not None else record["t"]
            longest = max(longest, record["t"] - start)
        else:
            start = None
        previous = record["t"]
    return {"value": min(values) if values else None, "low_span_seconds": longest, "samples": len(values),
            **({} if values else {"missing": "no available-memory samples in the last 24 hours"})}


def _loop_reading(records):
    lags, stalls, hours = [], [], {}
    for record in records:
        host = record.get("claude_host") or {}
        lag, stall, busy = (host.get(k) for k in ("loop_lag_max_ms", "worst_step_ms", "busy_pct"))
        if isinstance(lag, (int, float)):
            lags.append(lag)
        if isinstance(stall, (int, float)):
            stalls.append(stall)
        if isinstance(busy, (int, float)):
            span = record.get("interval_s") or 60
            group = hours.setdefault(int(record["t"] // 3600), [0, 0])
            group[0] += busy * span
            group[1] += span
    lags.sort()
    value = {"max_stall_ms": max([*stalls, *lags], default=None),
             "lag_p99_ms": lags[max(0, math.ceil(len(lags) * 0.99) - 1)] if lags else None,
             "max_hourly_busy_pct": max((total / span for total, span in hours.values()), default=None)}
    return {"value": value if any(v is not None for v in value.values()) else None, "samples": len(records),
            **({} if any(v is not None for v in value.values()) else
               {"missing": "no host loop samples in the last 24 hours"})}


def _unit_rows(now):
    # A wildcard show sees only loaded units. Successful inactive units may already be unloaded.
    listed = subprocess.run(["systemctl", "list-unit-files", "wsl-backup-*.service", "--no-legend", "--no-pager"],
                            capture_output=True, text=True, timeout=10)
    if listed.returncode:
        raise RuntimeError(listed.stderr.strip() or "backup unit files could not be listed")
    names = [line.split()[0] for line in listed.stdout.splitlines()
             if line.startswith("wsl-backup-") and line.split()[0].endswith(".service")]
    if not names:
        return []
    properties = ("Id,LoadState,Result,ActiveState,ExecMainStartTimestampMonotonic,"
                  "ExecMainExitTimestampMonotonic,MemoryPeak")
    done = subprocess.run(["systemctl", "show", "--property=" + properties, *names],
                          capture_output=True, text=True, timeout=10)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "backup units could not be read")
    rows = []
    for block in done.stdout.strip().split("\n\n"):
        row = dict(line.split("=", 1) for line in block.splitlines() if "=" in line)
        if not row.get("Id") or row.get("LoadState") == "not-found":
            continue
        start = int(row.get("ExecMainStartTimestampMonotonic") or 0) / 1_000_000
        end = int(row.get("ExecMainExitTimestampMonotonic") or 0) / 1_000_000
        row["started_at"] = now - time.monotonic() + start if start else None
        row["duration_seconds"] = (max(0, (time.monotonic() if row.get("ActiveState") == "activating"
                                         else end) - start) if start else None)
        rows.append(row)
    return rows


def _backup_config():
    """The published catalog itself; no shim loader, no ImportError fallback."""
    from backup import catalog
    return catalog.load_catalog()


def _backup_success(config):
    """Only the existing backup truth: strict `backup-health/2` receipts/health.json, no legacy fallback.

    Its tiers carry the run of each tier that last ended ok or degraded; a newer successful run clears a failed
    unit result. A missing, corrupt, wrong-schema or legacy-schema health file contributes nothing.
    """
    local_root = config["local_root"] if isinstance(config, Mapping) else getattr(config, "local_root", None)
    if not local_root:
        return {}
    health = _json(Path(local_root) / "receipts" / "health.json")
    if not isinstance(health, dict):
        return {}
    if "schema" in health:
        if health["schema"] != "backup-health/2":
            return {}
        if "schema_version" in health and not (
                type(health["schema_version"]) is int and health["schema_version"] == 2):
            return {}
    elif not (type(health.get("schema_version")) is int and health["schema_version"] == 2):
        return {}
    successes = {}
    tiers = health.get("tiers")
    for tier, info in (tiers.items() if isinstance(tiers, dict) else ()):
        if isinstance(info, dict) and info.get("last_outcome") in ("ok", "degraded"):
            at = epoch(info.get("last_good_at"))
            if at is not None:
                successes[tier] = max(successes.get(tier, 0), at)
    return successes


def map_reading(record, repo, now):
    """P4-R3: date the first unrefreshed first-parent commit, never the mark's age."""
    through = record.get("refreshed_through")
    if not through:
        return {"value": None, "missing": "map has no refreshed-through mark", "record": record}

    def git(*args):
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, timeout=10)
        if done.returncode:
            raise RuntimeError(done.stderr.strip() or "map commit range could not be read")
        return done.stdout.strip()

    main = git("rev-parse", "main")
    commits = git("rev-list", "--first-parent", "--reverse", f"{through}..main").splitlines()
    first = commits[0] if commits else None
    behind = max(0, now - int(git("show", "-s", "--format=%ct", first))) if first else 0
    return {"value": behind, "behind_seconds": behind, "oldest_unrefreshed": first,
            "refreshed_through": through, "main": main, "record": record}


def _workflowy_inventory(status_path):
    """The nightly report already owns all text sizes and derived root facts."""
    status = _json(status_path)
    if not status or not isinstance(status.get("report"), str):
        return None
    report = _json(Path(status["report"]))
    if report is None or "programs" not in report or "manager_sessions" not in report:
        return None
    return report


def _workflowy_releases(folder):
    """Release is the archive owner's existing freeze fact, not another release register.

    The newest `archive-daily-receipt/1` report decides; unclear holds stay unknown, and indexed Room program
    facts join in only where the receipt neither resolved nor held a program.
    """
    reports = sorted(Path(folder).glob("daily-*.json"))
    if not reports:
        return None
    try:
        report = json.loads(reports[-1].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(report, dict):
        return None
    if "schema" in report and report["schema"] != "archive-daily-receipt/1":
        return None
    result, unclear_handles = {}, set()
    unclear = {"freeze_unavailable", "freeze_facts_unread", "freeze_register_malformed"}
    rows = report.get("programs")
    for row in (rows if isinstance(rows, list) else ()):
        if not isinstance(row, Mapping):
            continue
        handle = row.get("program")
        if not isinstance(handle, str) or not handle:
            continue
        facts = row.get("freeze_facts")
        facts = facts if isinstance(facts, Mapping) else {}
        kinds = {hold.get("kind") for hold in (row.get("hold_records") or ()) if isinstance(hold, Mapping)}
        if kinds & unclear:
            unclear_handles.add(handle)
        elif "release" in facts:
            result[handle] = bool(facts["release"])
    # Join indexed Room program facts; a receipt row or an unclear hold always stays authoritative.
    import oc_meta
    try:
        with oc_meta.open_room() as room:
            cursor = None
            while True:
                kwargs = {"include_sealed": True, "limit": 500}
                if cursor is not None:
                    kwargs["cursor"] = cursor
                ans = room.programs(**kwargs)
                if not isinstance(ans, dict) or ans.get("ok") is not True:
                    break
                for item in ans.get("items") or ():
                    if not isinstance(item, Mapping):
                        continue
                    handle = item.get("program")
                    if not isinstance(handle, str) or not handle or handle in result or handle in unclear_handles:
                        continue
                    lifecycle = item.get("lifecycle")
                    lifecycle = lifecycle if isinstance(lifecycle, Mapping) else {}
                    for fact in ("release", "released"):
                        if fact in lifecycle:
                            result[handle] = bool(lifecycle[fact])
                            break
                        if fact in item:
                            result[handle] = bool(item[fact])
                            break
                if not ans.get("has_more") or not ans.get("next_cursor"):
                    break
                cursor = ans["next_cursor"]
    except Exception:
        pass  # A census read without an engine store keeps the receipt's own facts.
    return result


def _workflowy_statuses(inventory):
    """Room's indexed program facts over the nightly inventory's handles; fail closed to unknown."""
    import anchor_ids
    import oc_meta
    programs = inventory.get("programs") or ()
    by_core = {}
    try:
        with oc_meta.open_room() as room:
            cursor = None
            while True:
                kwargs = {"include_sealed": True, "limit": 500}
                if cursor is not None:
                    kwargs["cursor"] = cursor
                ans = room.programs(**kwargs)
                if not isinstance(ans, dict) or ans.get("ok") is not True:
                    return None
                cov = ans.get("coverage") or {}
                if (not isinstance(cov, Mapping)
                        or cov.get("store") != "ok"
                        or cov.get("index") not in (None, "ok")
                        or cov.get("workflowy") not in (None, "ok")):
                    return None
                for item in ans.get("items") or ():
                    if not isinstance(item, Mapping):
                        continue
                    core = anchor_ids.ap_core(item.get("program"))
                    if not core:
                        continue
                    lifecycle = item.get("lifecycle") if isinstance(item.get("lifecycle"), dict) else {}
                    pause = item.get("pause") if isinstance(item.get("pause"), dict) else {}
                    status_val = item.get("status")
                    status_norm = status_val.strip().lower() if isinstance(status_val, str) else None
                    by_core[core] = {
                        "kind": item.get("kind"),
                        "finished": status_norm in ("done", "finished"),
                        "sealed": bool(lifecycle.get("sealed")) or status_norm == "sealed",
                        "unknown": bool(status_norm in (None, "", "unknown", "unreadable") or pause.get("unknown")),
                    }
                if not ans.get("has_more") or not ans.get("next_cursor"):
                    break
                cursor = ans["next_cursor"]
    except Exception:
        return None
    result = {}
    for row in (programs if isinstance(programs, (list, tuple)) else ()):
        if not isinstance(row, Mapping):
            continue
        core = anchor_ids.ap_core(row.get("handle"))
        if core and core in by_core:
            result[core] = by_core[core]
    return result


def _workflowy_primary():
    """The primary seat's number from Room; never the retired .oc_config.json."""
    import oc_meta
    try:
        with oc_meta.open_room() as room:
            ans = room.holder("primary")
    except Exception:
        return None
    if not isinstance(ans, dict) or ans.get("ok") is not True:
        return None
    data = ans.get("data")
    if not isinstance(data, dict) or type(data.get("number")) is not int:
        return None
    return data["number"]


# @beacon[
#   id=oc-census@measure,
#   slice_labels=opc-stores,opc-backup,
#   kind=ast,
#   comment=Measure the limits table (config/census.json) at idle I/O priority: SQLite 100-byte headers (including store:neon-index with saved .db count and Room.health()['host'].antigravity_native), hardlink-deduped folder walks bounded by default 200k or per-line ceiling (e.g. store:runtime-source at 2M, ~/oc-worktrees, store:claude-side, memory vectors/state), process RSS through adapters.os_probes.list_processes, journalctl disk usage, owners' status records, backup units and vitals, strict backup-health/2 receipts/health.json unaccounted count (backup:unaccounted; missing/unreadable reads unknown), and store:backup-decisions. Program statuses and the primary seat read through Room.programs and Room.holder; host health and lifecycle through Room.health()['host'] and Room.closes, whose read-time staleness keeps a quiet keeper unknown instead of green. Slow 9P outside-root lines report cached weekly figures with dates instead of stalling the daily run.,
# ]
def measure(config, *, home=None, proc=None, now=None, sources=None, previous=None, repo=None,
            walk_ceiling=WALK_ENTRY_CEILING):
    """Measure read-only inputs and S6's program lines; latch only observed activation in the existing report."""
    home, proc, now = Path(home or Path.home()), Path(proc or "/proc"), time.time() if now is None else now
    previous = previous or {}
    supplied = sources is not None
    cache = dict(sources or {})
    errors = {}

    def source(name, load, default):
        if name not in cache:
            try:
                cache[name] = default if supplied else load()
            except Exception as error:
                cache[name] = default
                errors[name] = f"{type(error).__name__}: {error}"
        return cache[name]

    lines = config["lines"]
    roots = [_path(p, home) for p in config.get("roots", [])]
    class_paths = {line["id"]: _paths(line, home) for line in lines}
    class_excludes = {line["id"]: _paths(line, home, "exclude") for line in lines}
    nexus_paths = {}
    for line in lines:
        spec = line.get("source") or {}
        if line["kind"] == "sqlite":
            class_paths[line["id"]] += [Path(str(path) + suffix) for path in class_paths[line["id"]]
                                        for suffix in ("-wal", "-shm")]
        elif spec.get("type") == "nexus_data":
            repo_path = _nexus_repo_path(spec, home)
            nexus_paths[line["id"]] = repo_path
            if repo_path is not None:
                class_paths[line["id"]] = [repo_path]
    targets = []
    path_ceilings = {}
    for line in lines:
        if line["kind"] != "tree":
            continue
        spec_type = (line.get("source") or {}).get("type")
        if spec_type == "weekly_tree":
            continue
        line_ceiling = line.get("ceiling")
        has_custom_ceiling = isinstance(line_ceiling, int) and not isinstance(line_ceiling, bool) and line_ceiling > 0
        if spec_type == "nexus_data":
            repo_path = nexus_paths.get(line["id"])
            if repo_path is not None and not _is_slow_9p(repo_path):
                targets.append(repo_path)
                if has_custom_ceiling:
                    path_ceilings[repo_path] = max(path_ceilings.get(repo_path, 0), line_ceiling)
            continue
        line_paths = _paths(line, home)
        targets.extend([*line_paths, *_paths(line, home, "exclude")])
        if has_custom_ceiling:
            for p in line_paths:
                path_ceilings[p] = max(path_ceilings.get(p, 0), line_ceiling)
    trees = _Trees(roots, targets, walk_ceiling=walk_ceiling, path_ceilings=path_ceilings)
    activations = dict(previous.get("activations") or {})
    activations.update(cache.get("activations") or {})
    activation_names = {(line.get("judged_from") or {}).get("activation") for line in lines
                        if isinstance(line.get("judged_from"), dict)}
    if "N1" in activation_names or any(
            (line.get("source") or {}).get("type") in {"lifecycle", "vitals_loop", "neon_index"} for line in lines):
        health = source("health", _host_health, {})
        health = health if isinstance(health, Mapping) else {}
        if "present" in health:
            # The Room host projection: stale, error or missing host facts activate nothing at all.
            if health.get("present") is True:
                if health.get("observer_active") is True:
                    activations.setdefault("H1", stamp(now))
                if health.get("lifecycle_active") is True:
                    activations.setdefault("H2", stamp(now))
                if health.get("forget_neon") is True:
                    activations.setdefault("N1", stamp(now))
        else:
            # Explicit caller-supplied fixtures keep the direct host payload shape (no "present" key).
            antigravity = health.get("antigravity")
            if isinstance(antigravity, dict) and isinstance(antigravity.get("observer"), dict):
                activations.setdefault("H1", stamp(now))
            if isinstance(health.get("lifecycle"), dict):
                activations.setdefault("H2", stamp(now))
            if "forget_neon" in (health.get("implemented") or []):
                activations.setdefault("N1", stamp(now))
    if "S3" in activation_names:
        published = source("opencode_config", lambda: _json(HERE.parent / "config/opencode.json"), {})
        if isinstance(published, dict) and published.get("snapshots") is False:
            snapshot = home / ".local/share/opencode/snapshot"
            try:
                snapshot.lstat()
            except FileNotFoundError:
                activations.setdefault("S3", stamp(now))
            except OSError as error:
                errors["S3"] = f"{type(error).__name__}: {error}"
    # A path is a status source, not a second registry. The first observed activation stays in the reports.
    records = {}
    for line in lines:
        spec = line.get("source") or {}
        spec_type = spec.get("type")
        if spec.get("path") and spec_type in {"daily_record", "runtime_prune", "map", "workflowy", "nexus_write", "nexus_view"}:
            record = _json(_path(spec["path"], home))
            records[line["id"]] = record
            if record and epoch(record.get("at")) is not None:
                if spec_type in {"nexus_write", "nexus_view"}:
                    activations.setdefault("S10", stamp(now))
                    if any(record.get(k) is not None for k in ("view_head", "view_behind_s", "view_blocked")):
                        activations.setdefault("S10.5", stamp(now))
                else:
                    activation = spec.get("activation") or ("C11.1" if spec_type == "map" else None)
                    if activation:
                        activations.setdefault(activation, stamp(now))
            if line["id"] == "history:trim" and record and epoch(record.get("last_trim_at")) is not None:
                activations.setdefault("S1:first_trim", record["last_trim_at"])
    result = []
    for line in lines:
        reading = {**line, "measured_at": stamp(now)}
        spec = line.get("source") or {}
        kind = spec.get("type")
        try:
            paths = _paths(line, home)
            if kind == "weekly_table":
                weekly = (previous.get("weekly") or {}).get(line["id"])
                reading.update(weekly or {"value": None, "missing": "no weekly backup table reading yet"})
            elif kind == "weekly_tree":
                weekly = (previous.get("weekly") or {}).get(line["id"])
                if weekly:
                    reading.update(weekly)
                    reading["weekly_measured_at"] = weekly.get("measured_at")
                else:
                    reading.update(value=None, paths=[str(p) for p in paths],
                                   missing="no weekly outside-root reading yet")
            elif kind == "hybrid_tree":
                excludes = _paths(line, home, "exclude")
                line_ceiling = _line_ceiling(line, walk_ceiling)
                daily = _tree_reading(trees, paths, excludes, walk_ceiling=line_ceiling, include_largest=True)
                weekly = (previous.get("weekly") or {}).get(line["id"])
                weekly_paths = [str(p) for p in _paths(line, home, "weekly_paths")]
                daily_bytes = daily.get("value")
                weekly_bytes = weekly.get("value") if weekly else None
                reading.update(daily)
                reading["daily_bytes"] = daily_bytes
                reading["daily_paths"] = daily.get("paths", [str(p) for p in paths])
                reading["weekly_bytes"] = weekly_bytes
                reading["weekly_paths"] = (weekly or {}).get("paths", weekly_paths)
                reading["weekly_measured_at"] = (weekly or {}).get("measured_at")
                if daily.get("largest_folders"):
                    reading["daily_largest_folders"] = daily["largest_folders"]
                if weekly and weekly_bytes is not None:
                    reading["value"] = (daily_bytes + weekly_bytes) if daily_bytes is not None else weekly_bytes
                    combined = [*(daily.get("largest_folders") or []), *(weekly.get("largest_folders") or [])]
                    if combined:
                        dedup = {r["path"]: r for r in combined}
                        reading["largest_folders"] = sorted(dedup.values(), key=lambda r: (-r["bytes"], r["name"]))[:10]
                    if weekly.get("partial"):
                        reading["partial"] = True
                        reading["walk_ceiling"] = weekly.get("walk_ceiling", line_ceiling)
                    if weekly.get("entry_count") is not None:
                        reading["weekly_entry_count"] = weekly["entry_count"]
                else:
                    reading["weekly_missing"] = "no weekly E: worktrees reading yet"
            elif kind == "nexus_data":
                repo_path = nexus_paths.get(line["id"])
                status_record = _json(_path(spec["status_path"], home)) if spec.get("status_path") else None
                if status_record and "churn_7d" in status_record:
                    reading["churn_7d"] = status_record["churn_7d"]
                if repo_path is not None and not _is_slow_9p(repo_path):
                    reading.update(_tree_reading(trees, [repo_path], walk_ceiling=_line_ceiling(line, walk_ceiling)))
                    reading["measured_mode"] = "daily"
                else:
                    weekly = (previous.get("weekly") or {}).get(line["id"])
                    reading["measured_mode"] = "weekly"
                    if weekly:
                        reading.update(weekly)
                        reading["weekly_measured_at"] = weekly.get("measured_at")
                    else:
                        reading.update(value=None, paths=[str(repo_path)] if repo_path else [],
                                       missing="no weekly outside-root reading yet")
            elif kind == "nexus_write":
                record = records.get(line["id"])
                reading.update(record=record, s10_5_active="S10.5" in activations)
                if record is None:
                    reading.update(value=None, missing="export owner has not published its status record")
                else:
                    reading["value"] = {
                        "foreground_wait_s_max": record.get("foreground_wait_s_max"),
                        "oldest_request_s": record.get("oldest_request_s"),
                        "apply_s_p50": record.get("apply_s_p50"),
                        "pending_requests": record.get("pending_requests"),
                    }
            elif kind == "nexus_view":
                record = records.get(line["id"])
                reading["record"] = record
                if record is None or all(record.get(k) is None for k in ("view_head", "view_behind_s", "view_blocked")):
                    reading.update(value=None, missing="export view publication status is not published yet")
                else:
                    reading["value"] = {
                        "view_head": record.get("view_head"),
                        "view_behind_s": record.get("view_behind_s"),
                        "view_blocked": record.get("view_blocked"),
                    }
            elif kind == "neon_index":
                if spec.get("conversations_path"):
                    reading["saved_conversations"] = _saved_conversations(_path(spec["conversations_path"], home))
                health = source("health", _host_health, {})
                health = health if isinstance(health, Mapping) else {}
                if "present" in health:
                    native = health.get("antigravity_native") if health.get("present") is True else None
                else:
                    antigravity = health.get("antigravity")
                    native = antigravity.get("native") if isinstance(antigravity, dict) else None
                if isinstance(native, dict):
                    reading["native"] = native
                reading.update(sqlite_header(paths[0]))
                reading["paths"] = [str(p) for p in paths]
            elif kind == "journal_usage":
                reading.update(source("journal_usage", _journal_usage, {}))
                if reading.get("value") is None:
                    reading["missing"] = errors.get("journal_usage", "journal disk usage is unavailable")
            elif kind == "daily_record":
                record = records.get(line["id"])
                reading.update(value=epoch((record or {}).get("at")), record=record,
                               rule={**(record or {}), "daily": True})
                if record is None:
                    reading["missing"] = "owner has not published its status record"
            elif kind == "runtime_prune":
                record = records.get(line["id"])
                reading.update(value=epoch((record or {}).get("at")), record=record,
                               rule={**(record or {}), "daily": True})
                if record is None:
                    reading["missing"] = "owner has not published its status record"
                else:
                    unknown_wt = record.get("worktrees_unknown")
                    if isinstance(unknown_wt, int) and unknown_wt > 0:
                        prev_line = next((r for r in (previous.get("lines") or []) if r.get("id") == line["id"]), None)
                        prev_since = (prev_line or {}).get("worktrees_unknown_since")
                        reading["worktrees_unknown_since"] = prev_since if epoch(prev_since) is not None else stamp(now)
                        reading["worktrees_unknown"] = unknown_wt
                    else:
                        reading["worktrees_unknown_since"] = None
                        reading["worktrees_unknown"] = unknown_wt if isinstance(unknown_wt, int) else 0
                    if record.get("worktrees_unknown_largest"):
                        reading["largest_folders"] = record["worktrees_unknown_largest"]
            elif kind == "workflowy":
                record = records.get(line["id"])
                reading.update(value=(record or {}).get("text_bytes"), record=record)
                if record is None:
                    reading["missing"] = "no nightly Workflowy status record"
            elif kind in {"workflowy_finished", "workflowy_manager_sessions", "workflowy_held"}:
                inventory = source("workflowy_inventory",
                                   lambda: _workflowy_inventory(_path(spec["path"], home)), None)
                matches, unknown = [], []
                reading.update(value=None, matches=matches)
                if inventory is None:
                    reading["missing"] = "the nightly Workflowy census inventory is unavailable"
                elif kind == "workflowy_finished":
                    statuses = source("workflowy_statuses", lambda: _workflowy_statuses(inventory), None)
                    releases = source("workflowy_releases",
                                      lambda: _workflowy_releases(_path(spec["daily_path"], home)), None)
                    if statuses is None or releases is None:
                        reading["missing"] = "seal status or the archive's Release facts are unavailable"
                    else:
                        import anchor_ids
                        for program in inventory["programs"]:
                            core = anchor_ids.ap_core(program["handle"])
                            status = statuses.get(core)
                            if status is None or status.get("unknown"):
                                if program["bytes"] > line["line"]:
                                    unknown.append(program["handle"])
                            elif status.get("kind") == "full" and status.get("finished") and not status.get("sealed"):
                                released = releases.get(program["handle"])
                                if released is False:
                                    matches.append(program)
                                elif released is None and program["bytes"] > line["line"]:
                                    unknown.append(program["handle"])
                        value = max((row["bytes"] for row in matches), default=0)
                        reading["value"] = None if unknown and value <= line["line"] else value
                elif kind == "workflowy_manager_sessions":
                    primary = source("primary_manager", _workflowy_primary, None)
                    if not str(primary).isdigit():
                        reading["missing"] = "the current primary Manager Session number is unavailable"
                    else:
                        matches.extend(row for row in inventory["manager_sessions"]
                                       if row["newest_session"] < int(primary))
                        reading.update(value=max((row["bytes"] for row in matches), default=0), primary=int(primary))
                else:
                    holds = source("workflowy_holds", lambda: _json(_path(spec["holds_path"], home)), None)
                    if holds is None:
                        reading["missing"] = "the archive's current held list is unavailable"
                    else:
                        programs = {row["handle"]: row for row in inventory["programs"]}
                        for handle, held in holds.items():
                            if handle not in programs:
                                continue
                            started = epoch(held.get("first_held"))
                            if started is None:
                                unknown.append(handle)
                            else:
                                matches.append({**programs[handle], "held_seconds": max(0, now - started),
                                                "first_held": held["first_held"], "why": held.get("why")})
                        value = max((row["held_seconds"] for row in matches), default=0)
                        reading["value"] = None if unknown and value <= line["line"] else value
                if unknown:
                    reading["unknown"] = unknown
                    if reading["value"] is None:
                        reading["missing"] = "some program states are unknown"
            elif kind == "map":
                record = records.get(line["id"])
                if record:
                    if repo is None:
                        from published_source import stable_entry
                        repo = stable_entry("scripts/oc.sh", origin=__file__).parent.parent
                    reading.update(map_reading(record, repo, now))
                else:
                    reading.update(value=None, missing="map owner has not published its status record")
            elif kind in {"vitals_memory", "vitals_loop"}:
                samples = [r for r in source("vitals", _vitals, []) if now - DAY <= r.get("t", 0) <= now]
                reading.update(_memory_reading(samples, line) if kind == "vitals_memory" else _loop_reading(samples))
            elif kind == "lifecycle":
                health = source("health", _host_health, {})
                health = health if isinstance(health, Mapping) else {}
                if "present" in health and health.get("present") is not True:
                    reading.update(value=None, lifecycle=None, lifecycle_memory=None,
                                   missing="host health or lifecycle_memory is stale/unavailable")
                else:
                    lifecycle, memory = health.get("lifecycle"), health.get("lifecycle_memory")
                    if health.get("lifecycle_active") is True or isinstance(lifecycle, dict):
                        activations.setdefault("H2", stamp(now))
                    past_grace = memory.get("past_grace") if isinstance(memory, dict) else None
                    reading.update(value=past_grace.get("rss_bytes") if isinstance(past_grace, dict) else None,
                                   lifecycle=lifecycle, lifecycle_memory=memory)
                    if reading["value"] is None:
                        reading["missing"] = "host health or lifecycle_memory is stale/unavailable"
            elif kind == "backup_units":
                units = source("units", lambda: _unit_rows(now), [])
                successes = source("backup_success", lambda: _backup_success(_backup_config()), {})
                if not units:
                    reading.update(id=line["id"].replace("{unit}", "units"), value=None,
                                   missing=errors.get("units", "no backup unit records"))
                    result.append(reading)
                for unit in units:
                    name = unit["Id"].removesuffix(".service")
                    tier = name.removeprefix("wsl-backup-")
                    raw_peak = unit.get("MemoryPeak")
                    peak = int(raw_peak) if str(raw_peak).isdigit() else None
                    failed = (bool(unit.get("Result")) and unit["Result"] != "success" and
                              (successes.get(tier, 0) <= (unit.get("started_at") or 0)))
                    result.append({**reading, "id": line["id"].replace("{unit}", name), "value": unit,
                                   "unit_failed": failed, "duration_seconds": unit.get("duration_seconds"),
                                   "memory_peak": peak, "daily": tier == "daily"})
                continue
            elif kind == "backup_unaccounted":
                # The backup's one health truth: its own live unaccounted count, never a copy.
                data = source("backup_health", lambda: _json(_path(spec["path"], home)), None)
                if isinstance(data, dict):
                    rows = data.get("unaccounted")
                    rows = rows if isinstance(rows, list) else []
                    count = data.get("unaccounted_count")
                    try:
                        value = int(count) if count is not None else len(rows)
                    except (TypeError, ValueError):
                        value = len(rows)
                    reading.update(value=value, unaccounted=rows, state=data.get("state"))
                else:
                    reading.update(value=None, state=None,
                                   missing=errors.get("backup_health")
                                   or "receipts/health.json is missing or unreadable")
            elif kind == "disk_free":
                reading["value"] = shutil.disk_usage(_path(spec["path"], home)).free
            elif line["kind"] == "sqlite":
                reading.update(sqlite_header(paths[0]))
                reading["paths"] = [str(p) for p in paths]
            elif line["kind"] == "tree":
                excludes = _paths(line, home, "exclude")
                reading.update(_tree_reading(
                    trees, paths, excludes, walk_ceiling=_line_ceiling(line, walk_ceiling),
                    include_largest=line["id"].startswith("scratch:") or line["id"] == "store:runtime-source",
                ))
            elif line["kind"] == "file":
                reading["value"] = sum(p.stat().st_size for p in paths if p.exists())
                reading["paths"] = [str(p) for p in paths]
            elif line["kind"] == "process":
                if "processes" not in cache:
                    from adapters import os_probes
                    cache["processes"] = os_probes.list_processes(proc_root=proc)
                reading.update(_process_reading(spec, cache["processes"], home))
            else:
                reading.update(value=None, missing="source has not been built yet")
            if line.get("rule"):
                owner = records.get(line["rule"])
                reading["rule"] = {**(owner or {}), "daily": True} if owner else None
                if owner is None:
                    reading["rule_missing"] = "delete-rule owner has not published a status record"
        except (OSError, ValueError, RuntimeError, IndexError, TypeError) as error:
            reading.update(value=None, missing=f"{type(error).__name__}: {error}")
        result.append(reading)
    # Every direct entry is visible, even when its class is a family of stores below it.
    for entry in trees.entries:
        path = Path(entry["path"])
        entry["classes"] = [
            line["id"] for line in lines
            if any(_under(path, target) or _under(target, path) for target in class_paths[line["id"]])
            and not any(_under(path, excluded) for excluded in class_excludes[line["id"]])
        ]
        if not entry["classes"] and config.get("entry_default"):
            default = config["entry_default"]
            result.append({
                **default, "id": default["id"].replace("{path}", str(path)), "paths": [str(path)],
                "unclassed": True, "value": entry["value"], "entry_count": entry.get("entry_count", 0),
                "measured_at": stamp(now),
                **({"partial": True, "walk_ceiling": walk_ceiling} if entry.get("partial") else {}),
                **({"missing": entry["missing"]} if entry.get("missing") else {}),
            })
    return {"lines": result, "entries": sorted(trees.entries, key=lambda r: (r["root"], r["name"])),
            "roots": [{
                "path": str(p), "value": trees.sizes.get(p), "entry_count": trees.counts.get(p, 0),
                **({"partial": True} if p in trees.truncated else {}),
                **({"missing": trees.errors[p]} if p in trees.errors else {}),
            } for p in roots],
            "activations": activations, "weekly": previous.get("weekly") or {}, "source_errors": errors}


def _judged_at(line, activations):
    value = line.get("judged_from", "now")
    if value == "now":
        return 0
    if isinstance(value, dict):
        start = epoch(activations.get(value["activation"]))
        return None if start is None else start + value.get("after_days", 0) * DAY
    return epoch(value)


def _rule_reasons(rule, now):
    if not rule:
        return []
    reasons = []
    if rule.get("ok") is False:
        reasons.append("rule_failed")
    at = epoch(rule.get("at"))
    if rule.get("daily") and at is not None and now - at > DAILY_STALE:
        reasons.append("rule_stale")
    return reasons


def _causes(line, now, baseline):
    value, limit, way = line.get("value"), line.get("line"), line["way"]
    found = []
    detail = {"owner": line["owner"], "value": value, "line": limit, "file_bytes": line.get("file_bytes"),
              "seven_days_earlier": baseline[1] if baseline else None, "projection": None}
    if line.get("after_arrival") is True:
        detail["after_arrival"] = True
    if line["kind"] == "sqlite":
        detail["tables_command"] = f"oc.sh census --tables {line['id']}"
    for key in ("rule", "record", "missing", "rule_missing", "duration_seconds", "memory_peak",
                "oldest_unrefreshed", "refreshed_through", "main", "lifecycle", "lifecycle_memory",
                "matches", "unknown", "primary", "wal_bytes", "page_count", "live_pages",
                "freelist_count", "free_bytes", "saved_conversations", "native", "partial",
                "entry_count", "walk_ceiling", "churn_7d", "largest_folders", "daily_bytes",
                "weekly_bytes", "weekly_measured_at", "measured_mode", "system_bytes", "user_bytes",
                "worktrees_unknown", "worktrees_unknown_since", "state"):
        if key in line:
            detail[key] = line[key]
    spec = line.get("source") or {}
    kind = spec.get("type")
    if line.get("partial"):
        found.append("walk_ceiling")
    if kind in {"daily_record", "runtime_prune"}:
        found += _rule_reasons(line.get("rule"), now)
    if kind == "runtime_prune":
        rec = line.get("record") or {}
        unknown_wt = rec.get("worktrees_unknown")
        if isinstance(unknown_wt, int) and unknown_wt > 0:
            since = epoch(line.get("worktrees_unknown_since"))
            limit_days = limit.get("worktrees_unknown_days", 7) if isinstance(limit, dict) else 7
            if since is not None and now - since >= limit_days * DAY:
                found.append("over_line")
                detail["worktrees_unknown"] = unknown_wt
                if rec.get("worktrees_unknown_largest"):
                    detail["largest_folders"] = rec["worktrees_unknown_largest"]
    elif kind == "nexus_write":
        record = line.get("record") or {}
        if record.get("ok") is False:
            found.append("rule_failed")
        at = epoch(record.get("at"))
        stale_limit = limit.get("stale_seconds", NEXUS_STALE) if isinstance(limit, dict) else NEXUS_STALE
        if at is not None and now - at > stale_limit:
            found.append("rule_stale")
        if isinstance(value, dict) and isinstance(limit, dict):
            if ((value.get("foreground_wait_s_max") or 0) > limit["foreground_wait_s"] or
                (value.get("oldest_request_s") or 0) > limit["oldest_request_s"] or
                (line.get("s10_5_active") and (value.get("apply_s_p50") or 0) > limit["apply_s_p50"])):
                found.append("over_line")
    elif kind == "nexus_view":
        record = line.get("record") or {}
        if record.get("ok") is False:
            found.append("rule_failed")
        at = epoch(record.get("at"))
        stale_limit = limit.get("stale_seconds", NEXUS_STALE) if isinstance(limit, dict) else NEXUS_STALE
        if at is not None and now - at > stale_limit:
            found.append("rule_stale")
        if isinstance(value, dict) and isinstance(limit, dict):
            if value.get("view_blocked") or (value.get("view_behind_s") or 0) > limit["view_behind_s"]:
                found.append("over_line")
    elif kind == "backup_units":
        if line.get("unit_failed"):
            found.append("unit_failed")
        if line.get("daily") and (line.get("duration_seconds") or 0) > limit["daily_seconds"]:
            found.append("run_long")
    elif kind == "backup_unaccounted":
        allowed = limit.get("max_unaccounted", 0) if isinstance(limit, dict) else limit
        if isinstance(value, (int, float)) and isinstance(allowed, (int, float)) and value > allowed:
            found.append("unaccounted")
            rows = line.get("unaccounted") if isinstance(line.get("unaccounted"), list) else []
            # Live health.json rows carry "canonical_path" (§5.6); a legacy receipt's "path" still names its path.
            detail["unaccounted_paths"] = [str(row.get("canonical_path") or row.get("path")) for row in rows
                                           if isinstance(row, dict) and (row.get("canonical_path") or row.get("path"))][:12]
            detail["command"] = "oc.sh backup unaccounted"
    elif kind == "vitals_loop" and isinstance(value, dict):
        if ((value.get("max_stall_ms") or 0) >= limit["stall_ms"] or
            (value.get("lag_p99_ms") or 0) > limit["lag_p99_ms"] or
            (value.get("max_hourly_busy_pct") or 0) > limit["hourly_busy_pct"]):
            found.append("over_line")
    elif isinstance(value, (int, float)) and isinstance(limit, (int, float)):
        if spec.get("type") == "vitals_memory":
            crossed = value < limit and line.get("low_span_seconds", 0) >= line.get("span_seconds", 600)
        else:
            crossed = value < limit if line.get("comparison") == "below" else value > limit
        if crossed:
            found.append(line.get("reason", "over_line"))
    if kind == "nexus_data":
        churn = line.get("churn_7d")
        churn_bytes = (churn.get("bytes") if isinstance(churn, dict)
                       else churn if isinstance(churn, (int, float)) else None)
        churn_limit = line.get("churn_7d_limit")
        if churn_bytes is not None and isinstance(churn_limit, (int, float)) and churn_bytes > churn_limit:
            found.append("temporary_in_git")
    if way == "windowed":
        found += _rule_reasons(line.get("rule"), now)
    record = line.get("record") or {}
    if kind == "map" and record.get("ok") is False:
        found.append("rule_failed")
    if kind == "workflowy":
        if record.get("ok") is False or record.get("error"):
            found.append("rule_failed")
        at = epoch(record.get("checked_at"))
        if at is not None and now - at > line["stale_seconds"]:
            found.append("rule_stale")
    if line["kind"] == "sqlite" and isinstance(value, (int, float)):
        if (line.get("file_bytes") or 0) > 2 * value and (line.get("free_bytes") or 0) > 2_000_000_000:
            found.append("file_divergent")
    if way == "slow" and baseline and isinstance(value, (int, float)):
        at, old = baseline
        weekly = (value - old) * 7 * DAY / (now - at)
        projection = value + weekly * 90 / 7
        detail.update(growth_7d=weekly, projection=projection)
        if weekly > line.get("growth_7d", 6_000_000):
            found.append("unclassed_growth" if line.get("unclassed") else "not_slow")
        if not line.get("unclassed") and isinstance(limit, (int, float)) and projection > limit:
            found.append("heading_past")
    return list(dict.fromkeys(found)), detail


# @beacon[
#   id=oc-census@judge,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Judge each limits line by its way and observed activation clock, retaining keyed causes in the report while unobserved legs read pending activation. Folders past their walk ceiling read partial and raise walk_ceiling once; export lines check nexus:write/nexus:view and temporary_in_git; runtime:prune checks staleness, failure, and week-long worktrees_unknown. Windowed stores check their rule, slow stores check growth and projection, and unknown never clears an open cause; only literal after_arrival true enters item detail.,
# ]
def judge(config, measured, *, previous=None, history=(), now=None):
    """Derive keyed causes and the intake detail, including only an explicitly declared arrival flag."""
    now = time.time() if now is None else now
    previous = previous or {}
    old_items = {tuple(item["key"]): item for item in previous.get("items", [])}
    sorted_history = sorted(history, key=lambda r: epoch(r["at"]) or 0)
    past = {}
    for report in sorted_history:
        at = epoch(report["at"])
        if at is not None and at <= now - 7 * DAY:
            for line in report["lines"]:
                if isinstance(line.get("value"), (int, float)):
                    past[line["id"]] = at, line["value"]
    items, lines = [], []
    for raw in measured["lines"]:
        line = dict(raw)
        if (line.get("source") or {}).get("type") == "runtime_prune":
            rec = line.get("record") or {}
            unknown_wt = rec.get("worktrees_unknown")
            if isinstance(unknown_wt, int) and unknown_wt > 0 and epoch(line.get("worktrees_unknown_since")) is None:
                prev_row = next((r for r in (previous.get("lines") or []) if r.get("id") == line["id"]), None)
                inferred = (prev_row or {}).get("worktrees_unknown_since")
                if epoch(inferred) is None:
                    for h_report in reversed(sorted_history):
                        h_at = epoch(h_report.get("at"))
                        if h_at is None or h_at > now:
                            continue
                        h_row = next((r for r in (h_report.get("lines") or []) if r.get("id") == line["id"]), None)
                        if h_row is None:
                            continue
                        h_unknown = (h_row.get("record") or {}).get("worktrees_unknown")
                        if isinstance(h_unknown, int) and h_unknown > 0:
                            inferred = h_row.get("worktrees_unknown_since") or h_report.get("at")
                        else:
                            break
                line["worktrees_unknown_since"] = inferred if epoch(inferred) is not None else stamp(now)
        start = _judged_at(line, measured.get("activations") or {})
        line["judged_at"] = stamp(start) if start else None
        if start is None:
            line["judgment"] = "pending activation"
        elif now < start:
            line["judgment"] = "not yet judged"
        else:
            causes, detail = _causes(line, now, past.get(line["id"]))
            line["reasons"] = causes
            line["judgment"] = (
                "partial" if line.get("partial") else
                "crossed" if causes else
                "unknown" if line.get("value") is None else
                "clear"
            )
            for reason in causes:
                key = (line["id"], config["revision"], reason)
                old = old_items.get(key)
                items.append({"key": list(key), "reason": reason, "raised_at": old["raised_at"] if old else now,
                              "detail": detail, "disposed": old.get("disposed") if old else None})
            if line.get("value") is None:
                known = {tuple(item["key"]) for item in items}
                items.extend(item for key, item in old_items.items()
                             if key[0] == line["id"] and key[1] == config["revision"] and key not in known)
        lines.append(line)
    active = {tuple(item["key"]) for item in items}
    return {**measured, "at": stamp(now), "revision": config["revision"], "lines": lines, "items": items,
            "raised": [item for item in items if tuple(item["key"]) not in old_items],
            "cleared": [list(key) for key in old_items if key not in active]}


def intake_available():
    """Probe the published verb each run, without writing anything or inventing another intake."""
    try:
        done = subprocess.run(["/bin/bash", str(HERE / "oc.sh"), "standing", "item", "raise", "--help"],
                              capture_output=True, text=True, timeout=30)
        return done.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def publish_items(report, *, available, previous=None):
    """One raise array and one clear array; the queue's key index owns disposal and retry idempotence."""
    previous = previous or {}
    published = {tuple(key) for key in (previous.get("intake") or {}).get("published_keys", [])}
    active = {tuple(item["key"]): item for item in report["items"]}
    state = {"mode": "intake" if available else "report only", "published_keys": [list(k) for k in sorted(
        published, key=lambda key: json.dumps(key))], "error": None}
    report["intake"] = state
    if not available:
        return
    for verb, payload in (("raise", [item for key, item in active.items() if key not in published]),
                          ("clear", [list(key) for key in published if key not in active])):
        if not payload:
            continue
        try:
            done = subprocess.run(["/bin/bash", str(HERE / "oc.sh"), "standing", "item", verb, "--json", "-"],
                                  input=json.dumps(payload), capture_output=True, text=True, timeout=60)
            if done.returncode:
                raise RuntimeError(done.stderr.strip() or f"standing item {verb} exited with {done.returncode}")
            if verb == "raise":
                published.update(tuple(item["key"]) for item in payload)
            else:
                published.difference_update(tuple(key) for key in payload)
        except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
            state["error"] = f"{type(error).__name__}: {error}"
            break
    state["published_keys"] = [list(k) for k in sorted(published, key=lambda key: json.dumps(key))]


def _report_paths(folder):
    return sorted(path for path in folder.glob("????-??-??.json") if _day(path) is not None)


def _day(path):
    try:
        return date.fromisoformat(path.stem)
    except ValueError:
        return None


def prune_reports(folder, now):
    cutoff = datetime.fromtimestamp(now, UTC).date() - timedelta(days=REPORT_DAYS - 1)
    for path in _report_paths(folder):
        if _day(path) < cutoff:
            path.unlink()


def save_report(report, folder=None, *, prune=True):
    folder = Path(folder or report_dir())
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (report["at"][:10] + ".json")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, prefix=".census-", delete=False) as sink:
        partial = Path(sink.name)
        try:
            json.dump(report, sink, ensure_ascii=False, separators=(",", ":"))
            sink.write("\n")
            sink.flush()
            os.fsync(sink.fileno())
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
    try:
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)
    if prune:
        prune_reports(folder, epoch(report["at"]))
    return target


def _latest(folder):
    paths = _report_paths(folder)
    return _json(paths[-1]) if paths else None


def _age(seconds):
    if seconds < 60:
        return f"{max(0, seconds):.0f} seconds"
    if seconds < 3600:
        return f"{seconds / 60:.0f} minutes"
    if seconds < DAY:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / DAY:.1f} days"


def status(folder=None, *, now=None):
    """Only the newest small report, including its measured values and open causes."""
    now = time.time() if now is None else now
    report = _latest(Path(folder or report_dir()))
    if report is None or epoch(report.get("at")) is None:
        return {"line": "Stores: not measured yet", "lines": [], "items": []}
    age = now - epoch(report["at"])
    if age > DAILY_STALE:
        line = f"Stores: stale, last census {_age(age)} ago"
    else:
        crossed = len({item["key"][0] for item in report["items"]})
        oldest = min((item["raised_at"] for item in report["items"]), default=None)
        line = f"Stores: {crossed} lines crossed · oldest item {_age(now - oldest) if oldest is not None else 'none'}"
    return {**report, "line": line}


# @beacon[
#   id=oc-census@_sqlite_backup_groups,
#   slice_labels=opc-stores,opc-backup,
#   kind=ast,
#   comment=Discover the SQLite groups and vault root from the backup catalog (a Catalog, an injected Mapping, or None to load backup.catalog.load_catalog at call time): the census measures every kind "sqlite" group by discovery, never a hardcoded letter set.,
# ]
def _sqlite_backup_groups(backup_config=None) -> tuple[set[str], Path | None]:
    """The catalog's SQLite group letters and vault root; tests may inject a Catalog or a Mapping."""
    if backup_config is None:
        from backup import catalog as backup_catalog
        backup_config = backup_catalog.load_catalog()
    if isinstance(backup_config, Mapping):
        groups = backup_config.get("groups") or {}
        root = backup_config.get("local_root")
        return (
            {g for g, gcfg in groups.items() if isinstance(gcfg, Mapping) and gcfg.get("kind") == "sqlite"},
            Path(root).expanduser() if root else None,
        )
    return (
        {g for g, a in backup_config.groups.items() if a.kind == "sqlite"},
        backup_config.local_root,
    )


def _newest_backup(group, local_root):
    from oc_backup import list_snapshots
    if local_root is None:
        raise ValueError(f"the backup catalog has no local_root for group {group}")
    snapshots = list_snapshots(Path(local_root))
    for snapshot in reversed(snapshots):
        record = ((snapshot["receipt"] or {}).get("groups") or {}).get(group) or {}
        if record.get("status") != "ok":
            continue
        holder = record.get("held_in") or record.get("copy_in") or snapshot["name"]
        path = Path(local_root) / "snapshots" / holder / f"{group}.sqlite3.gz"
        if path.is_file():
            return path
    raise ValueError(f"no good group {group} backup copy is available")


# @beacon[
#   id=oc-census@tables,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Measure dbstat only on the newest backup copy of the line's backup group when that group is declared kind "sqlite" in the backup catalog (the SQLite group set is discovered, never a letter literal, and any other kind returns {}), decompressed at idle priority into a private temporary census-cache folder and removed on success or failure. Report table and index bytes; the Sunday host-Neon step uses agy_records and never opens the live host store.,
# ]
def tables(line, *, backup_config=None, cache=None):
    group = line.get("backup_group")
    sqlite_groups, local_root = _sqlite_backup_groups(backup_config)
    if group not in sqlite_groups:
        return {}
    path = _newest_backup(group, local_root)
    cache = Path(cache or Path.home() / ".cache/opencode-companion/census")
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="tables-", dir=cache) as temporary:
        copied = Path(temporary) / f"{group}.sqlite3"
        with gzip.open(path, "rb") as source, open(copied, "xb") as sink:
            shutil.copyfileobj(source, sink, length=1 << 20)
        with closing(sqlite3.connect(copied.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            objects = {name: {"name": name, "table": owner, "kind": kind, "bytes": 0}
                       for name, owner, kind in db.execute("SELECT name, tbl_name, type FROM sqlite_schema")}
            sizes = []
            for name, size in db.execute("SELECT name, sum(pgsize) FROM dbstat GROUP BY name"):
                sizes.append({**objects.get(name, {"name": name, "table": name, "kind": "table"}), "bytes": size})
            grouped = {}
            for obj in sizes:
                entry = grouped.setdefault(obj["table"], {"name": obj["table"], "bytes": 0, "index_bytes": 0,
                                                          "total_bytes": 0})
                entry["index_bytes" if obj["kind"] == "index" else "bytes"] += obj["bytes"]
                entry["total_bytes"] += obj["bytes"]
            header = sqlite_header(copied)
        return {"id": line["id"], "backup": str(path), "backup_group": group, "at": stamp(time.time()),
                "objects": sorted(sizes, key=lambda r: (-r["bytes"], r["name"])),
                "tables": sorted(grouped.values(), key=lambda r: (-r["total_bytes"], r["name"])),
                **header}


# @beacon[
#   id=oc-census@weekly_outside,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Measure weekly outside-root 9P folders (oc-scratch, E: worktrees, C:\tmp, Workflowy daemon, and E: nexus-data when configured on E:) at idle priority under the 200,000-entry walk ceiling, outside the daily census run.,
# ]
def weekly_outside(config, *, home=None, now=None, walk_ceiling=WALK_ENTRY_CEILING):
    home = Path(home or Path.home())
    now = time.time() if now is None else now
    measured_at = stamp(now)
    results = {}
    for line in config["lines"]:
        spec = line.get("source") or {}
        kind = spec.get("type")
        if kind == "weekly_tree":
            paths = _paths(line, home)
        elif kind == "hybrid_tree":
            paths = _paths(line, home, "weekly_paths")
        elif kind == "nexus_data":
            repo_path = _nexus_repo_path(spec, home)
            paths = [repo_path] if repo_path is not None and _is_slow_9p(repo_path) else []
        else:
            continue
        if not paths:
            continue
        excludes = _paths(line, home, "exclude")
        line_ceiling = _line_ceiling(line, walk_ceiling)
        trees = _Trees([], [*paths, *excludes], walk_ceiling=line_ceiling)
        reading = _tree_reading(trees, paths, excludes, walk_ceiling=line_ceiling, include_largest=True)
        reading["measured_at"] = measured_at
        results[line["id"]] = reading
    return results


def _apply_weekly_trees(report, results, config, now):
    weekly = {**(report.get("weekly") or {}), **results}
    updated_lines = []
    for row in report["lines"]:
        if row["id"] not in results:
            updated_lines.append(row)
            continue
        reading = results[row["id"]]
        merged = dict(row)
        spec = row.get("source") or {}
        if spec.get("type") == "hybrid_tree":
            daily_bytes = merged.get("daily_bytes")
            weekly_bytes = reading.get("value")
            merged["weekly_bytes"] = weekly_bytes
            merged["weekly_measured_at"] = reading["measured_at"]
            merged["weekly_paths"] = reading.get("paths", merged.get("weekly_paths"))
            if weekly_bytes is not None:
                merged.pop("weekly_missing", None)
                merged["value"] = (daily_bytes + weekly_bytes) if daily_bytes is not None else weekly_bytes
            elif reading.get("missing"):
                merged["weekly_missing"] = reading["missing"]
            if reading.get("partial"):
                merged["partial"] = True
                merged["walk_ceiling"] = reading.get("walk_ceiling", WALK_ENTRY_CEILING)
            if reading.get("entry_count") is not None:
                merged["weekly_entry_count"] = reading["entry_count"]
            combined = [*(merged.get("daily_largest_folders") or merged.get("largest_folders") or []),
                        *(reading.get("largest_folders") or [])]
            if combined:
                dedup = {r["path"]: r for r in combined}
                merged["largest_folders"] = sorted(dedup.values(), key=lambda r: (-r["bytes"], r["name"]))[:10]
        else:
            merged.update(reading)
            merged["weekly_measured_at"] = reading["measured_at"]
            if reading.get("value") is not None:
                merged.pop("missing", None)
        updated_lines.append(merged)
    inputs = {**report, "weekly": weekly, "lines": updated_lines}
    judged = judge(config, inputs, previous=report, now=now)
    # A Sunday outside-root walk must not make yesterday's daily census look fresh.
    judged["at"] = report["at"]
    return judged


def _weekly(report, result, config, now):
    line = next(line for line in config["lines"] if line["id"] == result["id"])
    wanted = line["source"]["table"]
    entry = next((r for r in result["tables"] if r["name"] == wanted), None)
    reading = {"value": entry["total_bytes"] if entry else None, "measured_at": result["at"],
               "backup": result["backup"], "table": wanted, "file_bytes": result["file_bytes"],
               **({} if entry else {"missing": f"backup has no table {wanted}"})}
    inputs = {**report, "weekly": {**(report.get("weekly") or {}), result["id"]: reading},
              "lines": [{**row, **reading} if row["id"] == result["id"] else row for row in report["lines"]]}
    judged = judge(config, inputs, previous=report, now=now)
    # A Sunday table read must not make yesterday's daily census look fresh.
    judged["at"] = report["at"]
    return judged


def _fmt_num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value >= 1_000_000_000:
        return f"{value / 1e9:.2f} GB"
    if value >= 1_000_000:
        return f"{value / 1e6:.1f} MB"
    if value >= 10_000:
        return f"{value / 1e3:.1f} KB"
    return str(value)


def _fmt_value(value):
    if value is None:
        return "null"
    if (num := _fmt_num(value)) is not None:
        return num
    if isinstance(value, dict):
        if "Result" in value and "ActiveState" in value:
            dur = value.get("duration_seconds")
            dur_txt = f", {dur:.0f}s" if isinstance(dur, (int, float)) else ""
            return f"{value.get('Result')} ({value.get('ActiveState')}{dur_txt})"
        text = json.dumps(value, ensure_ascii=False)
        return text if len(text) <= 100 else text[:99] + "…"
    return json.dumps(value, ensure_ascii=False)


def _fmt_line(row):
    parts = [f"{row['id']}: {_fmt_value(row.get('value'))}"]
    if row.get("line") is not None:
        parts.append(f"limit {_fmt_value(row.get('line'))}")
    parts.append(row.get("judgment", "not judged"))
    if row.get("partial") and "entry_count" in row:
        parts.append(f"{row['entry_count']} entries")
    if row.get("missing"):
        parts.append(str(row["missing"]))
    return "  " + " · ".join(parts)


def _fmt_item(item):
    key = item.get("key") or []
    line_id = key[0] if key else "?"
    reason = item.get("reason") or (key[2] if len(key) > 2 else "?")
    detail = item.get("detail") or {}
    parts = [f"Item {line_id} [{reason}]"]
    if detail.get("owner"):
        parts.append(f"owner: {detail['owner']}")
    if detail.get("value") is not None:
        v = _fmt_value(detail["value"])
        lim = _fmt_value(detail["line"]) if detail.get("line") is not None else None
        parts.append(f"{v} / {lim}" if lim else v)
    if detail.get("tables_command"):
        parts.append(str(detail["tables_command"]))
    rec = detail.get("record")
    if isinstance(rec, dict) and rec.get("line"):
        parts.append(str(rec["line"])[:140])
    return "  " + " · ".join(parts)


def _text(report, *, show_all=False):
    from oc_common import cap_line
    head = report.get("line", f"Census at {report.get('at', 'unknown time')} · revision {report.get('revision')}")
    if report.get("at") and report["at"] not in head:
        head += f" · {report['at']}"
    lines = [head]
    rows = report.get("lines") or []
    items = report.get("items") or []
    entries = report.get("entries") or []
    if rows or items or entries:
        counts = {}
        for row in rows:
            j = row.get("judgment", "not judged")
            counts[j] = counts.get(j, 0) + 1
        order = ("crossed", "partial", "unknown", "pending activation", "not yet judged", "clear")
        ordered = [f"{counts[k]} {k}" for k in order if counts.get(k)]
        ordered += [f"{v} {k}" for k, v in sorted(counts.items()) if k not in order]
        summary = f"Summary: {len(rows)} lines" + (f" ({', '.join(ordered)})" if ordered else "")
        summary += f" · {len(items)} open item(s)"
        if entries:
            summary += f" · {len(entries)} filesystem entries (in --json)"
        lines.append(summary)
    if show_all:
        for row in rows:
            lines.append(_fmt_line(row))
    else:
        attention = ("crossed", "partial", "unknown")
        shown = [row for row in rows if row.get("judgment") in attention]
        for row in sorted(shown, key=lambda r: (attention.index(r.get("judgment")), r["id"])):
            lines.append(_fmt_line(row))
        omitted = len(rows) - len(shown)
        if cap := cap_line(omitted, flag="--all", noun="clear/pending lines"):
            lines.append("  " + cap)
    for item in items:
        lines.append(_fmt_item(item))
    return "\n".join(lines)


# @beacon[
#   id=oc-census@main,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=oc.sh census: measure and judge once, use the standing-item intake when available, and atomically keep 60 daily reports. --status only reads; default text shows summary counts, crossed/partial/unknown lines (clear/pending capped via oc_common.cap_line; --all lists every line) and concise open items without raw filesystem entry dumps (--json keeps the full report); --tables only opens a temporary backup copy; --weekly measures slow 9P outside-root lines on Sundays outside the daily run; --report-only prints acceptance evidence without intake or report writes.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh census", description=__doc__)
    parser.add_argument("--status", action="store_true", help="read the newest report without measuring")
    parser.add_argument("--all", action="store_true", help="include clear and pending store lines in text output")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--tables", metavar="LINE", help="table and index bytes on this line's newest backup copy")
    parser.add_argument("--weekly", action="store_true", help="measure slow 9P outside-root lines into the weekly store")
    parser.add_argument("--report-only", action="store_true", help="measure and judge without intake or report writes")
    args = parser.parse_args(argv)
    if args.status:
        report = status()
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report, show_all=args.all))
        return 0
    priority = idle_io()
    config, folder, now = load_table(), report_dir(), time.time()
    previous = _latest(folder) or {}
    if args.weekly:
        results = weekly_outside(config, now=now)
        if previous and not args.report_only:
            report = _apply_weekly_trees(previous, results, config, time.time())
            publish_items(report, available=intake_available(), previous=previous)
            save_report(report)
        payload = {"at": stamp(now), "io_priority": priority,
                   "wall_seconds": round(time.time() - now, 3), "weekly": results}
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else
              "\n".join(f"{line_id}: {json.dumps(row.get('value'))} · {row.get('measured_at')}"
                        + (" · partial" if row.get("partial") else "")
                        for line_id, row in results.items()))
        return 0
    if args.tables:
        line = next((r for r in config["lines"] if r["id"] == args.tables), None)
        if line is None:
            parser.error(f"no line {args.tables} in config/census.json")
        try:
            result = tables(line)
            if (line.get("source") or {}).get("type") == "weekly_table" and previous and not args.report_only:
                report = _weekly(previous, result, config, time.time())
                publish_items(report, available=intake_available(), previous=previous)
                save_report(report)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
                  f"{result['id']} · backup {result['backup']}\n" +
                  "\n".join(f"{row['name']}: {row['bytes']} table bytes · {row['index_bytes']} index bytes · "
                            f"{row['total_bytes']} total bytes" for row in result["tables"]))
            return 0
        except (OSError, ValueError, sqlite3.DatabaseError) as error:
            print(f"Census table read failed: {error}", file=sys.stderr)
            return 1
    history = [r for path in _report_paths(folder) if (r := _json(path)) is not None]
    data = measure(config, previous=previous, now=now)
    report = judge(config, data, previous=previous, history=history, now=now)
    report.update(io_priority=priority, wall_seconds=round(time.time() - now, 3))
    if args.report_only:
        report["intake"] = {"mode": "report only", "published_keys": [], "error": None}
    else:
        publish_items(report, available=intake_available(), previous=previous)
        save_report(report)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report, show_all=args.all))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
