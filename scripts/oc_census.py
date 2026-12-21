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


class SourceError(RuntimeError):
    """Loud failure reading a census source, config pointer, or stored report."""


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
    path = Path(path)
    try:
        with open(path, encoding="utf-8") as stream:
            value = json.load(stream)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise SourceError(f"json_unreadable: {path}: {error}") from None
    if not isinstance(value, dict):
        raise SourceError(f"json_unreadable: {path}: expected JSON object, got {type(value).__name__}")
    return value


def _workflowy_daemon_dir(spec, *, pointers_path=None) -> Path:
    """Resolve the declared [nexus] state_dir path whole via workflowy_endpoint.state_dir; never glob."""
    import workflowy_endpoint

    if pointers_path is not None:
        path = Path(pointers_path)
    else:
        raw_ptr = spec.get("pointers", "config/workflowy_pointers.toml")
        cand = Path(raw_ptr)
        path = cand if cand.is_absolute() else (HERE.parent / cand)
    section_name = spec.get("section", "nexus")
    key_name = spec.get("key", "state_dir")
    if section_name != "nexus" or key_name != "state_dir":
        raise SourceError(
            f"workflowy_daemon_dir_unconfigured: {path} unsupported pointer [{section_name}].{key_name} "
            "(only [nexus].state_dir is owned by workflowy_endpoint.state_dir)"
        )
    try:
        return workflowy_endpoint.state_dir(path)
    except workflowy_endpoint.WorkflowyEndpointError as error:
        if error.code == "workflowy_pointers_unreadable":
            raise SourceError(f"pointers_unreadable: {error}") from None
        raise SourceError(f"workflowy_daemon_dir_unconfigured: {error}") from None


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
        done = subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], capture_output=True, text=True)
        return "idle" if done.returncode == 0 else "idle I/O priority could not be set"
    except OSError:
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
    """The one strict export.json predicate: default_path only when export.json does not exist.

    An existing export.json that is unreadable, malformed, non-object, or carries an empty, non-string or
    relative repository raises a named SourceError instead of returning None or falling back.
    """
    settings_path = spec.get("settings_path")
    if settings_path:
        path = _path(settings_path, home)
        try:
            raw_text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            default = spec.get("default_path")
            return _path(default, home) if default else None
        except (OSError, UnicodeDecodeError) as error:
            raise SourceError(f"export_settings_unreadable: {path}: {error}") from None
        try:
            data = json.loads(raw_text)
        except ValueError as error:
            raise SourceError(f"export_settings_unreadable: {path}: {error}") from None
        if not isinstance(data, dict):
            raise SourceError(f"export_settings_unreadable: {path}: expected JSON object")
        repository = data.get("repository")
        if not isinstance(repository, str) or not repository.strip():
            raise SourceError(f"export_settings_unreadable: {path}: missing or non-string repository")
        from nexus_adapter import windows_to_wsl
        resolved = windows_to_wsl(Path(repository.strip()).expanduser())
        if not resolved.is_absolute():
            raise SourceError(f"export_settings_unreadable: {path}: repository path is relative: {repository!r}")
        return resolved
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
        done = subprocess.run(argv, capture_output=True, text=True)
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


# @beacon[
#   id=oc-census@_process_reading,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Applies the existing process predicates per observed field: a known mismatch excludes a row despite other missing fields; unresolved membership or unreadable matched RSS makes only this line unknown with PID/field/error evidence, retaining known matching PIDs and never publishing a subtotal.,
# ]
def _process_reading(source, rows, home):
    """Sum known matches, or report an unknown total with the unresolved PID, field and OS error.

    Predicates are conjunctive: any known mismatch excludes a process, while only missing required
    fields leave membership unresolved. Missing RSS on a known match is not zero.
    """
    executable_paths = [str(_path(p, home)) for p in source.get("executable_paths", [])]
    script_paths = [str(_path(p, home)) for p in source.get("script_paths", [])]
    comm_patterns, required_args = source.get("comm_patterns", []), source.get("args", [])
    selected, missing = [], []
    total = 0
    for row in rows:
        unknown_fields = []
        exe, comm, argv = (_field(row, name) for name in ("exe", "comm", "argv"))
        if not executable_paths:
            continue
        if exe is None:
            unknown_fields.append("exe")
        elif not any(fnmatch.fnmatchcase(str(exe), p) for p in executable_paths):
            continue
        if comm_patterns:
            if comm is None:
                unknown_fields.append("comm")
            elif not any(fnmatch.fnmatchcase(str(comm), p) for p in comm_patterns):
                continue
        if script_paths or required_args:
            if argv is None:
                unknown_fields.append("argv")
            else:
                if script_paths and not any(fnmatch.fnmatchcase(arg, p) for p in script_paths for arg in argv[1:]):
                    continue
                if not all(arg in argv[1:] for arg in required_args):
                    continue
        pid = _field(row, "pid")
        if not unknown_fields:
            selected.append(pid)
            rss = _field(row, "rss")
            if rss is None:
                unknown_fields.append("rss")
            else:
                total += rss
        field_errors = _field(row, "field_errors") or {}
        missing.extend(f"PID {pid} {name}: {field_errors.get(name, 'not known')}" for name in unknown_fields)
    out = {"value": total if selected and not missing else None, "pids": selected}
    if missing:
        out["missing"] = "; ".join(missing)
    elif not selected:
        out["missing"] = "no process matched the executable path"
    return out


def _vitals():
    done = subprocess.run(["/bin/bash", str(HERE / "oc.sh"), "vitals", "--since", "24h", "--json"],
                          capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "vitals could not be read")
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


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
                            capture_output=True, text=True)
    if listed.returncode:
        raise RuntimeError(listed.stderr.strip() or "backup unit files could not be listed")
    names = [line.split()[0] for line in listed.stdout.splitlines()
             if line.startswith("wsl-backup-") and line.split()[0].endswith(".service")]
    if not names:
        return []
    properties = ("Id,LoadState,Result,ActiveState,ExecMainStartTimestampMonotonic,"
                  "ExecMainExitTimestampMonotonic,MemoryPeak")
    done = subprocess.run(["systemctl", "show", "--property=" + properties, *names],
                          capture_output=True, text=True)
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

    An absent health.json returns {}; an unreadable, malformed, or wrong-schema file raises SourceError loudly.
    """
    local_root = config["local_root"] if isinstance(config, Mapping) else getattr(config, "local_root", None)
    if not local_root:
        return {}
    path = Path(local_root) / "receipts" / "health.json"
    health = _json(path)
    if health is None:
        return {}
    if "schema" in health:
        if health["schema"] != "backup-health/2":
            raise SourceError(f"json_unreadable: {path}: unsupported backup health schema {health['schema']!r}")
        if "schema_version" in health and not (
                type(health["schema_version"]) is int and health["schema_version"] == 2):
            raise SourceError(f"json_unreadable: {path}: unsupported backup health schema_version {health['schema_version']!r}")
    elif not (type(health.get("schema_version")) is int and health["schema_version"] == 2):
        raise SourceError(f"json_unreadable: {path}: missing or invalid backup health schema_version")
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
        done = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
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
    status_path = Path(status_path)
    status_rec = _json(status_path)
    if status_rec is None:
        return None
    report_ref = status_rec.get("report")
    if not isinstance(report_ref, str) or not report_ref.strip():
        raise SourceError(f"json_unreadable: {status_path}: missing report path")
    report_path = Path(report_ref)
    report = _json(report_path)
    if report is None:
        return None
    if "programs" not in report or "manager_sessions" not in report:
        raise SourceError(f"json_unreadable: {report_path}: missing programs or manager_sessions")
    return report


def _latest_archive_daily_receipt(folder):
    """Read Unit 7's newest archive-daily-receipt/1 JSON via loud _json; None only when no receipt exists."""
    folder = Path(folder)
    if not folder.is_dir():
        return None
    reports = sorted(folder.glob("daily-*.json"))
    if not reports:
        return None
    path = reports[-1]
    report = _json(path)
    if report is None:
        return None
    if "schema" in report and report["schema"] != "archive-daily-receipt/1":
        raise SourceError(f"json_unreadable: {path}: unexpected archive receipt schema {report['schema']!r}")
    return report


def _receipt_releases(receipt):
    """Extract per-program release booleans from Unit 7's archive-daily-receipt/1; unclear holds stay unknown."""
    if receipt is None:
        return None
    result = {}
    unclear = {"freeze_unavailable", "freeze_facts_unread", "freeze_register_malformed"}
    rows = receipt.get("programs")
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
            continue
        if "release" in facts:
            result[handle] = bool(facts["release"])
    return result


def _receipt_holds(receipt):
    """Extract held programs from Unit 7's archive-daily-receipt/1 hold_records."""
    if receipt is None:
        return None
    holds = {}
    rows = receipt.get("programs")
    for row in (rows if isinstance(rows, list) else ()):
        if not isinstance(row, Mapping):
            continue
        handle = row.get("program")
        if not isinstance(handle, str) or not handle:
            continue
        hold_records = [h for h in (row.get("hold_records") or ()) if isinstance(h, Mapping)]
        if not hold_records and row.get("outcome") != "held":
            continue
        first_held = row.get("first_held")
        if epoch(first_held) is None:
            candidates = []
            for rec in hold_records:
                raw_ts = rec.get("first_held") if rec.get("first_held") is not None else rec.get("since")
                parsed = epoch(raw_ts)
                if parsed is not None:
                    candidates.append((parsed, raw_ts))
            if candidates:
                candidates.sort(key=lambda pair: pair[0])
                first_held = candidates[0][1]
            else:
                first_held = None
        reasons = [str(rec.get("detail") or rec.get("kind")) for rec in hold_records if rec.get("detail") or rec.get("kind")]
        if not reasons and isinstance(row.get("holds"), list):
            reasons = [str(h) for h in row["holds"] if h]
        holds[handle] = {
            "first_held": first_held,
            "why": "; ".join(reasons) if reasons else None,
            "hold_records": [dict(rec) for rec in hold_records],
        }
    return holds


def _open_census_room(*, room=None, store=None):
    """Return (room, owned_store_to_close) using Room.over(store) or Store.reader() via Room.open()."""
    from engine.room import Room
    if room is not None:
        return room, None
    if store is not None:
        return Room.over(store), None
    opened = Room.open()
    return opened, opened.store


def _room_program_states(*, room=None, store=None):
    """Read core Room.programs(include_sealed=True, live=False) facts; fail loudly on store/Room error."""
    import anchor_ids
    reader, owned = _open_census_room(room=room, store=store)
    by_core = {}
    try:
        cursor = None
        while True:
            kwargs = {"include_sealed": True, "limit": 500, "live": False}
            if cursor is not None:
                kwargs["cursor"] = cursor
            ans = reader.programs(**kwargs)
            if not isinstance(ans, dict) or ans.get("ok") is not True:
                err = ans.get("error") if isinstance(ans, dict) else ans
                raise SourceError(f"room_programs_failed: {err}")
            for item in ans.get("items") or ():
                if not isinstance(item, Mapping):
                    continue
                core = anchor_ids.ap_core(item.get("id"))
                if not core:
                    continue
                lifecycle = item.get("lifecycle")
                kind = item.get("kind")
                stance = item.get("stance")
                sealed = lifecycle == "sealed"
                unknown = lifecycle is None or kind is None
                finished = (not sealed) and (not unknown) and (stance == "done")
                by_core[core] = {
                    "kind": kind,
                    "lifecycle": lifecycle,
                    "stance": stance,
                    "finished": finished,
                    "sealed": sealed,
                    "unknown": unknown,
                }
            if not ans.get("has_more") or not ans.get("next_cursor"):
                break
            cursor = ans["next_cursor"]
    finally:
        if owned is not None:
            owned.close()
    return by_core


def _room_primary_manager(*, room=None, store=None) -> str | None:
    """Read the current primary Manager number via Room.seat('role:primary') -> Room.session(holder)."""
    reader, owned = _open_census_room(room=room, store=store)
    try:
        ans = reader.seat("role:primary")
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            err = ans.get("error") if isinstance(ans, dict) else ans
            raise SourceError(f"room_seat_failed: {err}")
        data = ans.get("data") if isinstance(ans.get("data"), Mapping) else {}
        if data.get("status") != "held" or not data.get("holder"):
            return None
        holder = data["holder"]
        seat_num = data.get("seat_number")
        if isinstance(seat_num, int) and not isinstance(seat_num, bool):
            return str(seat_num)
        sess_ans = reader.session(holder, live=False)
        if not isinstance(sess_ans, dict) or sess_ans.get("ok") is not True:
            err = sess_ans.get("error") if isinstance(sess_ans, dict) else sess_ans
            raise SourceError(f"room_session_failed: {err}")
        sdata = sess_ans.get("data") if isinstance(sess_ans.get("data"), Mapping) else {}
        snum = sdata.get("seat_number")
        if isinstance(snum, int) and not isinstance(snum, bool):
            return str(snum)
        label = sdata.get("label")
        if isinstance(label, str) and label.strip():
            match = re.search(r"(\d+)", label)
            if match:
                return match.group(1)
        return None
    finally:
        if owned is not None:
            owned.close()


_FAILED = object()


# @beacon[
#   id=oc-census@measure,
#   slice_labels=opc-stores,opc-backup,
#   kind=ast,
#   comment=Measure config/census.json with zero timeouts and zero silent default swallows: SQLite 100-byte headers (store:neon-index header + saved .db count only), hardlink-deduped folder walks, declared [nexus] state_dir for store:workflowy-daemon, process RSS via adapters.os_probes, journalctl disk usage, owners' JSON status records (loud SourceError on unreadable/malformed files), backup units/health, vitals, and core Room.programs + Room.seat('role:primary') + Unit 7 archive-daily-receipt/1 facts. Every loader or config error records a named source_error on the report and affected line.,
# ]
def measure(config, *, home=None, proc=None, now=None, sources=None, previous=None, repo=None,
            walk_ceiling=WALK_ENTRY_CEILING, room=None, store=None, pointers_path=None):
    """Measure read-only inputs and S6's program lines; every loader/file failure records a named source_error."""
    home, proc, now = Path(home or Path.home()), Path(proc or "/proc"), time.time() if now is None else now
    previous = previous or {}
    supplied = sources is not None
    cache = dict(sources or {})
    errors = {}

    def source(name, load):
        if name not in cache:
            if supplied:
                return None
            try:
                cache[name] = load()
            except Exception as error:
                cache[name] = _FAILED
                errors[name] = f"{type(error).__name__}: {error}"
        if cache[name] is _FAILED:
            raise SourceError(errors[name])
        return cache[name]

    lines = config["lines"]
    roots = [_path(p, home) for p in config.get("roots", [])]
    class_paths = {line["id"]: _paths(line, home) for line in lines}
    class_excludes = {line["id"]: _paths(line, home, "exclude") for line in lines}
    nexus_paths = {}
    nexus_errors = {}
    daemon_paths = {}
    daemon_errors = {}
    for line in lines:
        spec = line.get("source") or {}
        spec_type = spec.get("type")
        if line["kind"] == "sqlite":
            class_paths[line["id"]] += [Path(str(path) + suffix) for path in class_paths[line["id"]]
                                        for suffix in ("-wal", "-shm")]
        elif spec_type == "nexus_data":
            try:
                repo_path = _nexus_repo_path(spec, home)
                nexus_paths[line["id"]] = repo_path
                if repo_path is not None:
                    class_paths[line["id"]] = [repo_path]
            except SourceError as error:
                nexus_errors[line["id"]] = str(error)
                errors[line["id"]] = str(error)
        elif spec_type == "workflowy_daemon_dir":
            try:
                dpath = _workflowy_daemon_dir(spec, pointers_path=pointers_path)
                daemon_paths[line["id"]] = dpath
                class_paths[line["id"]] = [dpath]
            except SourceError as error:
                daemon_errors[line["id"]] = str(error)
                errors[line["id"]] = str(error)
    targets = []
    path_ceilings = {}
    for line in lines:
        if line["kind"] != "tree":
            continue
        spec_type = (line.get("source") or {}).get("type")
        if spec_type in {"weekly_tree", "workflowy_daemon_dir"}:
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
    # A path is a status source, not a second registry. The first observed activation stays in the reports.
    records = {}
    record_errors = {}
    for line in lines:
        spec = line.get("source") or {}
        spec_type = spec.get("type")
        if spec.get("path") and spec_type in {"daily_record", "map", "workflowy", "nexus_write", "nexus_view"}:
            try:
                record = _json(_path(spec["path"], home))
            except SourceError as error:
                record_errors[line["id"]] = str(error)
                errors[line["id"]] = str(error)
                continue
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
            if line["id"] in record_errors:
                raise SourceError(record_errors[line["id"]])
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
            elif kind == "workflowy_daemon_dir":
                if line["id"] in daemon_errors:
                    raise SourceError(daemon_errors[line["id"]])
                dpath = daemon_paths[line["id"]]
                weekly = (previous.get("weekly") or {}).get(line["id"])
                if weekly:
                    reading.update(weekly)
                    reading["weekly_measured_at"] = weekly.get("measured_at")
                    reading.setdefault("paths", [str(dpath)])
                else:
                    reading.update(value=None, paths=[str(dpath)],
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
                if line["id"] in nexus_errors:
                    raise SourceError(nexus_errors[line["id"]])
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
                reading.update(sqlite_header(paths[0]))
                reading["paths"] = [str(p) for p in paths]
            elif kind == "journal_usage":
                jdata = source("journal_usage", _journal_usage)
                if isinstance(jdata, Mapping):
                    reading.update(jdata)
                if reading.get("value") is None:
                    reading["missing"] = "journal disk usage is unavailable"
            elif kind == "daily_record":
                record = records.get(line["id"])
                reading.update(value=epoch((record or {}).get("at")), record=record,
                               rule={**(record or {}), "daily": True})
                if record is None:
                    reading["missing"] = "owner has not published its status record"
            elif kind == "runtime_prune":
                record = cache.get("runtime_prune")
                if not isinstance(record, Mapping):
                    reading.update(value=None, record=None, rule=None,
                                   worktrees_unknown_since="not recorded", missing="not recorded")
                else:
                    rec_dict = dict(record)
                    reading.update(value=epoch(rec_dict.get("at")), record=rec_dict,
                                   rule={**rec_dict, "daily": True})
                    unknown_wt = rec_dict.get("worktrees_unknown")
                    reading["worktrees_unknown"] = unknown_wt if isinstance(unknown_wt, int) else 0
                    raw_since = rec_dict.get("worktrees_unknown_since")
                    reading["worktrees_unknown_since"] = raw_since if epoch(raw_since) is not None else "not recorded"
                    if rec_dict.get("worktrees_unknown_largest"):
                        reading["largest_folders"] = rec_dict["worktrees_unknown_largest"]
            elif kind == "workflowy":
                record = records.get(line["id"])
                reading.update(value=(record or {}).get("text_bytes"), record=record)
                if record is None:
                    reading["missing"] = "no nightly Workflowy status record"
            elif kind in {"workflowy_finished", "workflowy_manager_sessions", "workflowy_held"}:
                inventory = source("workflowy_inventory",
                                   lambda: _workflowy_inventory(_path(spec["path"], home)))
                matches, unknown = [], []
                reading.update(value=None, matches=matches)
                if inventory is None:
                    reading["missing"] = "the nightly Workflowy census inventory is unavailable"
                elif kind == "workflowy_finished":
                    statuses = source("workflowy_statuses", lambda: _room_program_states(room=room, store=store))
                    releases = source(
                        "workflowy_releases",
                        lambda: _receipt_releases(
                            source("archive_daily_receipt",
                                   lambda: _latest_archive_daily_receipt(_path(spec["daily_path"], home)))
                        ),
                    )
                    if statuses is None:
                        reading["missing"] = "Room program states are unavailable"
                    elif releases is None:
                        reading["missing"] = "archive daily receipt not published"
                    else:
                        import anchor_ids
                        for program in inventory["programs"]:
                            core = anchor_ids.ap_core(program["handle"])
                            pstatus = statuses.get(core)
                            if pstatus is None or pstatus.get("unknown"):
                                if program["bytes"] > line["line"]:
                                    unknown.append(program["handle"])
                            elif pstatus.get("kind") == "full" and pstatus.get("finished") and not pstatus.get("sealed"):
                                released = releases.get(program["handle"])
                                if released is False:
                                    matches.append(program)
                                elif released is None and program["bytes"] > line["line"]:
                                    unknown.append(program["handle"])
                        value = max((row["bytes"] for row in matches), default=0)
                        reading["value"] = None if unknown and value <= line["line"] else value
                elif kind == "workflowy_manager_sessions":
                    primary = source("primary_manager", lambda: _room_primary_manager(room=room, store=store))
                    primary_num = str(primary).split("-", 1)[0] if primary is not None else ""
                    if not primary_num.isdigit():
                        reading["missing"] = "the current primary Manager Session number is unavailable"
                    else:
                        matches.extend(row for row in inventory["manager_sessions"]
                                       if row["newest_session"] < int(primary_num))
                        reading.update(value=max((row["bytes"] for row in matches), default=0), primary=int(primary_num))
                else:
                    holds = source(
                        "workflowy_holds",
                        lambda: _receipt_holds(
                            source("archive_daily_receipt",
                                   lambda: _latest_archive_daily_receipt(_path(spec["daily_path"], home)))
                        ),
                    )
                    if holds is None:
                        reading["missing"] = "archive daily receipt not published"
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
                raw_vitals = source("vitals", _vitals)
                samples = [r for r in (raw_vitals or []) if now - DAY <= r.get("t", 0) <= now]
                reading.update(_memory_reading(samples, line) if kind == "vitals_memory" else _loop_reading(samples))
            elif kind == "backup_units":
                units = source("units", lambda: _unit_rows(now))
                successes = source("backup_success", lambda: _backup_success(_backup_config()))
                successes = successes if isinstance(successes, Mapping) else {}
                if not units:
                    reading.update(id=line["id"].replace("{unit}", "units"), value=None,
                                   missing="no backup unit records")
                    result.append(reading)
                    continue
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
                data = source("backup_health", lambda: _json(_path(spec["path"], home)))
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
                                   missing="receipts/health.json is absent")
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
                if line["rule"] == "runtime:prune" and isinstance(cache.get("runtime_prune"), Mapping):
                    owner = dict(cache["runtime_prune"])
                reading["rule"] = {**(owner or {}), "daily": True} if owner else None
                if owner is None:
                    reading["rule_missing"] = "delete-rule owner has not published a status record"
        except SourceError as error:
            reading.update(value=None, source_error=str(error), missing=str(error))
            errors.setdefault(line["id"], str(error))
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
    for key in ("rule", "record", "missing", "source_error", "rule_missing", "duration_seconds", "memory_peak",
                "oldest_unrefreshed", "refreshed_through", "main",
                "matches", "unknown", "primary", "wal_bytes", "page_count", "live_pages",
                "freelist_count", "free_bytes", "saved_conversations", "partial",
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
#   comment=Judge each limits line by its way and observed activation clock, retaining keyed causes in the report while unobserved legs read pending activation. Folders past their walk ceiling read partial and raise walk_ceiling once; export lines check nexus:write/nexus:view and temporary_in_git; runtime:prune checks staleness, failure, and week-long worktrees_unknown strictly from the record's own timestamp (zero backward inference). Windowed stores check their rule, slow stores check growth and projection, and unknown never clears an open cause; only literal after_arrival true enters item detail.,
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


def _item_key_slug(key) -> str:
    return ":".join(str(part) for part in key)


def publish_items(report, *, previous=None, store=None, send_notice=None, env=None):
    """Send act-2 Mail notices to role:inbox under job:oc-census for each raised/cleared item; never swallow errors."""
    previous = previous or {}
    published = {tuple(key) for key in (previous.get("intake") or {}).get("published_keys", [])}
    active = {tuple(item["key"]): item for item in report["items"]}
    to_raise = [item for key, item in active.items() if key not in published]
    to_clear = [list(key) for key in sorted(published, key=lambda k: json.dumps(k)) if key not in active]
    sent = []
    state = {
        "mode": "mail",
        "published_keys": [list(k) for k in sorted(published, key=lambda key: json.dumps(key))],
        "sent": sent,
    }
    report["intake"] = state
    if not to_raise and not to_clear:
        return
    report_at = str(report.get("at") or "")
    owned_store = None
    try:
        if send_notice is None:
            from engine.msg.store import Mail
            from engine.store import Store
            if store is None:
                owned_store = Store.open()
                active_store = owned_store
            else:
                active_store = store
            mail = Mail(active_store)
            dispatch = mail.send
        else:
            dispatch = send_notice

        for item in to_raise:
            key_str = f"census:raise:{_item_key_slug(item['key'])}:{report_at}"
            body = json.dumps({"action": "raise", "source": "census", "item": item}, ensure_ascii=False)
            dispatch(kind="notice", to="role:inbox", key=key_str, body=body, attested_actor=True, act="notice", env=env)
            published.add(tuple(item["key"]))
            sent.append({"action": "raise", "key": key_str})
            state["published_keys"] = [list(k) for k in sorted(published, key=lambda k: json.dumps(k))]
        for key in to_clear:
            key_str = f"census:clear:{_item_key_slug(key)}:{report_at}"
            body = json.dumps({"action": "clear", "source": "census", "key": key}, ensure_ascii=False)
            dispatch(kind="notice", to="role:inbox", key=key_str, body=body, attested_actor=True, act="notice", env=env)
            published.discard(tuple(key))
            sent.append({"action": "clear", "key": key_str})
            state["published_keys"] = [list(k) for k in sorted(published, key=lambda k: json.dumps(k))]
    finally:
        if owned_store is not None:
            owned_store.close()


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
    if not paths:
        return None
    path = paths[-1]
    try:
        report = _json(path)
    except SourceError as error:
        raise SourceError(f"census report unreadable: {path}: {error}") from None
    if report is None or epoch(report.get("at")) is None:
        raise SourceError(f"census report unreadable: {path}: missing or invalid 'at' timestamp")
    return report


def _age(seconds):
    if seconds < 60:
        return f"{max(0, seconds):.0f} seconds"
    if seconds < 3600:
        return f"{seconds / 60:.0f} minutes"
    if seconds < DAY:
        return f"{seconds / 3600:.1f} hours"
    return f"{seconds / DAY:.1f} days"


def status(folder=None, *, now=None):
    """Only the newest small report; answers 'not measured yet' only when no report exists, failing visibly on corrupt files."""
    now = time.time() if now is None else now
    try:
        report = _latest(Path(folder or report_dir()))
    except SourceError as error:
        return {"line": str(error), "error": str(error), "source_error": str(error), "lines": [], "items": []}
    if report is None:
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
#   comment=Measure dbstat only on the newest backup copy of a group declared kind "sqlite" by the backup catalog; discover the group set rather than hard-code letters, and return {} for other kinds. Decompress at idle priority into a private temporary census-cache folder and remove it on success or failure. Report table/index bytes, including typed Neon controls, without opening the live host store.,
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
#   comment=Measure weekly outside-root 9P folders (oc-scratch, E: worktrees, C:\tmp, Workflowy daemon from [nexus] state_dir, and E: nexus-data when configured on E:) at idle priority under the 200,000-entry walk ceiling, outside the daily census run; config errors surface loudly as source_error.,
# ]
def weekly_outside(config, *, home=None, now=None, walk_ceiling=WALK_ENTRY_CEILING, pointers_path=None):
    home = Path(home or Path.home())
    now = time.time() if now is None else now
    measured_at = stamp(now)
    results = {}
    for line in config["lines"]:
        spec = line.get("source") or {}
        kind = spec.get("type")
        try:
            if kind == "weekly_tree":
                paths = _paths(line, home)
            elif kind == "workflowy_daemon_dir":
                paths = [_workflowy_daemon_dir(spec, pointers_path=pointers_path)]
            elif kind == "hybrid_tree":
                paths = _paths(line, home, "weekly_paths")
            elif kind == "nexus_data":
                repo_path = _nexus_repo_path(spec, home)
                paths = [repo_path] if repo_path is not None and _is_slow_9p(repo_path) else []
            else:
                continue
        except SourceError as error:
            results[line["id"]] = {
                "value": None, "source_error": str(error), "missing": str(error), "measured_at": measured_at,
            }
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
        if omitted > 0:
            lines.append(f"  +{omitted} more clear/pending lines · --all")
    for item in items:
        lines.append(_fmt_item(item))
    return "\n".join(lines)


# @beacon[
#   id=oc-census@main,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=oc.sh census: measure and judge once, send act-2 Mail notices to role:inbox under job:oc-census (failing non-zero on Mail or probe source_errors), and atomically keep 60 daily reports. --status fails visibly on corrupt reports; --tables accepts 0 args (every surviving backup_group SQLite line on a temporary backup copy) or 1 LINE; --weekly measures slow 9P outside-root lines on Sundays; --report-only skips notices and report writes.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh census", description=__doc__)
    parser.add_argument("--status", action="store_true", help="read the newest report without measuring")
    parser.add_argument("--all", action="store_true", help="include clear and pending store lines in text output")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--tables", nargs="?", const="__ALL__", default=None, metavar="LINE",
                        help="table and index bytes on the newest backup copy of LINE (or all backup-grouped SQLite lines when omitted)")
    parser.add_argument("--weekly", action="store_true", help="measure slow 9P outside-root lines into the weekly store")
    parser.add_argument("--report-only", action="store_true", help="measure and judge without notices or report writes")
    args = parser.parse_args(argv)
    if args.status:
        report = status()
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report, show_all=args.all))
        return 1 if (report.get("error") or report.get("source_error")) else 0
    priority = idle_io()
    config, folder, now = load_table(), report_dir(), time.time()
    try:
        previous = _latest(folder) or {}
    except SourceError as error:
        print(str(error), file=sys.stderr)
        return 1
    if args.weekly:
        results = weekly_outside(config, now=now)
        weekly_errors = {lid: row["source_error"] for lid, row in results.items() if row.get("source_error")}
        if previous and not args.report_only:
            report = _apply_weekly_trees(previous, results, config, time.time())
            try:
                publish_items(report, previous=previous)
            except Exception as error:
                print(f"Census notice publication failed: {error}", file=sys.stderr)
                return 1
            save_report(report)
        payload = {"at": stamp(now), "io_priority": priority,
                   "wall_seconds": round(time.time() - now, 3), "weekly": results,
                   "source_errors": weekly_errors}
        print(json.dumps(payload, ensure_ascii=False, indent=2) if args.json else
              "\n".join(f"{line_id}: {json.dumps(row.get('value'))} · {row.get('measured_at')}"
                        + (" · partial" if row.get("partial") else "")
                        + (f" · ERROR {row['source_error']}" if row.get("source_error") else "")
                        for line_id, row in results.items()))
        if weekly_errors:
            for lid, err in weekly_errors.items():
                print(f"Census weekly error ({lid}): {err}", file=sys.stderr)
            return 1
        return 0
    if args.tables is not None:
        if args.tables == "__ALL__":
            selected = [r for r in config["lines"] if r.get("kind") == "sqlite" and r.get("backup_group")]
            results, table_errors = [], {}
            for line in selected:
                try:
                    results.append(tables(line))
                except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as error:
                    table_errors[line["id"]] = str(error)
            if args.json:
                print(json.dumps({"at": stamp(now), "lines": results, "errors": table_errors},
                                 ensure_ascii=False, indent=2))
            else:
                for res in results:
                    print(f"{res['id']} · backup {res['backup']}\n" +
                          "\n".join(f"{row['name']}: {row['bytes']} table bytes · {row['index_bytes']} index bytes · "
                                    f"{row['total_bytes']} total bytes" for row in res["tables"]))
            if table_errors:
                for lid, err in table_errors.items():
                    print(f"Census table read failed ({lid}): {err}", file=sys.stderr)
                return 1
            return 0
        line = next((r for r in config["lines"] if r["id"] == args.tables), None)
        if line is None:
            parser.error(f"no line {args.tables} in config/census.json")
        try:
            result = tables(line)
            if (line.get("source") or {}).get("type") == "weekly_table" and previous and not args.report_only:
                report = _weekly(previous, result, config, time.time())
                publish_items(report, previous=previous)
                save_report(report)
            print(json.dumps(result, ensure_ascii=False, indent=2) if args.json else
                  f"{result['id']} · backup {result['backup']}\n" +
                  "\n".join(f"{row['name']}: {row['bytes']} table bytes · {row['index_bytes']} index bytes · "
                            f"{row['total_bytes']} total bytes" for row in result["tables"]))
            return 0
        except (OSError, ValueError, RuntimeError, sqlite3.DatabaseError) as error:
            print(f"Census table read failed: {error}", file=sys.stderr)
            return 1
    try:
        history = [r for path in _report_paths(folder) if (r := _json(path)) is not None]
    except SourceError as error:
        print(f"census report unreadable: {error}", file=sys.stderr)
        return 1
    data = measure(config, previous=previous, now=now)
    report = judge(config, data, previous=previous, history=history, now=now)
    report.update(io_priority=priority, wall_seconds=round(time.time() - now, 3))
    if args.report_only:
        report["intake"] = {"mode": "report only", "published_keys": [], "sent": []}
    else:
        try:
            publish_items(report, previous=previous)
        except Exception as error:
            print(f"Census notice publication failed: {error}", file=sys.stderr)
            return 1
        save_report(report)
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report, show_all=args.all))
    if report.get("source_errors"):
        for src, err in report["source_errors"].items():
            print(f"Census source_error ({src}): {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
