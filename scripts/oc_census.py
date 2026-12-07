#!/usr/bin/env python3
"""The daily store census (P4 [ap:4DPUFC] rev 2.6 plus the rev 2.7 activation clocks).

One limits table; headers, allocated folder bytes, /proc RSS and owners' records.
No live SQLite connection. Only --tables opens SQLite, on a temporary backup copy.
--report-only measures and judges without intake, report writes or report pruning.
"""
from __future__ import annotations

import argparse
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
            "page_size": page_size, "page_count": pages, "freelist_count": free, "free_bytes": free * page_size}


class _Trees:
    """One metadata walk per outer root; absent target folders have zero bytes, unreadable ones stay unknown."""

    def __init__(self, roots, targets):
        self.sizes = {}
        self.errors = {}
        self.entries = []
        wanted = set(roots) | set(targets)
        outer = []
        for path in sorted(wanted, key=lambda p: (len(p.parts), str(p))):
            if not any(_under(path, parent) for parent in outer):
                outer.append(path)

        def walk(path, top_root=None):
            try:
                st = path.lstat()
                value = st.st_blocks * 512
                # lstat rather than stat makes symlinks finite and avoids recounting another store.
                if not path.is_symlink() and path.is_dir():
                    with os.scandir(path) as listing:
                        children = list(listing)
                    for child in children:
                        sub = Path(child.path)
                        size = walk(sub, path if path in roots else None)
                        if size is None:
                            self.errors[path] = self.errors.get(sub, "an entry could not be measured")
                        else:
                            value += size
                if path in self.errors:
                    value = None
                if path in wanted:
                    self.sizes[path] = value
                if top_root is not None:
                    self.entries.append({"root": str(top_root), "path": str(path), "name": path.name,
                                         "kind": "symlink" if path.is_symlink() else
                                         "tree" if path.is_dir() else "file", "value": value,
                                         **({"missing": self.errors[path]} if path in self.errors else {})})
                return value
            except FileNotFoundError:
                if path in wanted:
                    self.sizes[path] = 0
                self.errors[path] = "path is absent"
                return 0
            except OSError as error:
                self.errors[path] = str(error)
                if path in wanted:
                    self.sizes[path] = None
                return None

        for root in sorted(outer):
            walk(root)
        # A requested descendant that does not exist is not visited by its parent's walk.
        for target in wanted.difference(self.sizes):
            try:
                target.lstat()
            except FileNotFoundError:
                self.sizes[target] = 0
            except OSError as error:
                self.sizes[target] = None
                self.errors[target] = str(error)


def _processes(proc):
    rows = []
    page_size = os.sysconf("SC_PAGE_SIZE")
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            exe = os.readlink(entry / "exe").removesuffix(" (deleted)")
            argv = [x.decode("utf-8", "replace") for x in (entry / "cmdline").read_bytes().split(b"\0") if x]
            rss = int((entry / "statm").read_text().split()[1]) * page_size
            try:
                comm = (entry / "comm").read_text().strip()
            except FileNotFoundError:
                comm = Path(exe).name
            rows.append({"pid": int(entry.name), "exe": exe, "argv": argv, "rss": rss, "comm": comm})
        except (OSError, ValueError, IndexError):
            continue  # A process that exits during the read is not a zero-sized process.
    return rows


def _process_reading(source, rows, home):
    def matches(row):
        if not any(fnmatch.fnmatchcase(row["exe"], str(_path(p, home)))
                   for p in source.get("executable_paths", [])):
            return False
        if source.get("comm_patterns") and not any(fnmatch.fnmatchcase(row["comm"], p)
                                                   for p in source["comm_patterns"]):
            return False
        if source.get("script_paths") and not any(fnmatch.fnmatchcase(arg, str(_path(p, home)))
                                                  for p in source["script_paths"] for arg in row["argv"][1:]):
            return False
        return all(arg in row["argv"][1:] for arg in source.get("args", []))

    selected = [r for r in rows if matches(r)]
    return {"value": sum(r["rss"] for r in selected) if selected else None,
            "pids": [r["pid"] for r in selected],
            **({} if selected else {"missing": "no process matched the executable path"})}


def _vitals():
    done = subprocess.run(["/bin/bash", str(HERE / "oc.sh"), "vitals", "--since", "24h", "--json"],
                          capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "vitals could not be read")
    return [json.loads(line) for line in done.stdout.splitlines() if line.strip()]


def _host_health():
    from claude_headless.client import Client, SOCKET_PATH
    return Client(Path(os.environ.get("OC_CLAUDE_HOST_SOCKET", SOCKET_PATH))).request(
        "health", deadline=time.monotonic() + 10, lifecycle_memory=True)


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
    from oc_backup import load_config
    return load_config()


def _backup_success(config):
    """Only the existing backup receipts; a newer successful run clears a failed unit result."""
    from oc_backup import list_snapshots
    successes = {}
    for snapshot in list_snapshots(Path(config["local_root"])):
        receipt = snapshot["receipt"] or {}
        groups = receipt.get("groups") or {}
        if groups and all(g.get("status") == "ok" for g in groups.values()):
            at = epoch(receipt.get("started_at")) or snapshot["at"].timestamp()
            tier = snapshot["tier"]
            successes[tier] = max(successes.get(tier, 0), at)
    for path in (Path(config["local_root"]) / "receipts").glob("library-*.json"):
        receipt = _json(path) or {}
        if receipt.get("outcome") == "ok":
            at = epoch(receipt.get("started_at"))
            if at is not None:
                successes["library"] = max(successes.get("library", 0), at)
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
    """Release is the archive owner's existing freeze fact, not another release register."""
    reports = sorted(folder.glob("daily-*.json"))
    report = _json(reports[-1]) if reports else None
    if report is None:
        return None
    result = {}
    unclear = {"freeze_unavailable", "freeze_facts_unread", "freeze_register_malformed"}
    for row in report.get("programs", []):
        facts = row.get("freeze_facts") or {}
        kinds = {hold.get("kind") for hold in row.get("hold_records") or []}
        if row.get("program") and "release" in facts and not (kinds & unclear):
            result[row["program"]] = bool(facts["release"])
    return result


def _workflowy_statuses(inventory):
    """Reuse the seal reader over measured root facts and local JSON cards and seal lines; no SQLite or daemon call."""
    import oc_seal_ledger
    import oc_seal_status
    from program_cards import ProgramCards
    programs = inventory.get("programs") or []
    cores = [match[1] for row in programs if (match := re.fullmatch(r"\[ap:([A-Z0-9]{6})\]", row["handle"]))]
    cards, seals = ProgramCards().all(cores), oc_seal_ledger.latest()
    result = {}
    for row in programs:
        match = re.fullmatch(r"\[ap:([A-Z0-9]{6})\]", row["handle"])
        if not match:
            continue
        core, facts = match[1], row.get("seal_facts")
        if facts is None:
            result[core] = {"unknown": "the nightly measure has no seal-reader root facts"}
            continue
        pause = {"unknown": "the measured root has a pause record; its current state was not read"} if facts.get("pause") else None
        word = oc_seal_status.status_word(facts, cards.get(core), None, pause=pause)
        result[core] = {"kind": facts.get("kind"), "finished": word == oc_seal_status.FINISHED,
                        "sealed": core in seals or bool(facts.get("pointer")),
                        "unknown": word in {oc_seal_status.UNKNOWN, oc_seal_status.UNREADABLE}}
    return result


def _workflowy_primary():
    from oc_common import load_config
    return load_config().get("manager_session")


# @beacon[
#   id=oc-census@measure,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Measure the one limits table at idle priority: headers, folder bytes, process RSS, owners' records, installed backup units and vitals; add S6's three program lines from nightly sizes, the seal reader and existing archive Release and held records. Latch only observed activation in reports: N1 needs forget_neon and S3 needs no snapshot store with snapshots false published. Missing evidence stays pending; unknown status clears no item. No program is marked or moved and weekly dbstat stays separate.,
# ]
def measure(config, *, home=None, proc=None, now=None, sources=None, previous=None, repo=None):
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
    for line in lines:
        if line["kind"] == "sqlite":
            class_paths[line["id"]] += [Path(str(path) + suffix) for path in class_paths[line["id"]]
                                        for suffix in ("-wal", "-shm")]
    targets = [p for line in lines if line["kind"] == "tree" for p in
               [*_paths(line, home), *_paths(line, home, "exclude")]]
    trees = _Trees(roots, targets)
    activations = dict(previous.get("activations") or {})
    activations.update(cache.get("activations") or {})
    activation_names = {(line.get("judged_from") or {}).get("activation") for line in lines
                        if isinstance(line.get("judged_from"), dict)}
    if "N1" in activation_names or any(
            (line.get("source") or {}).get("type") in {"lifecycle", "vitals_loop"} for line in lines):
        health = source("health", _host_health, {})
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
        if spec.get("path") and spec.get("type") in {"daily_record", "map", "workflowy"}:
            record = _json(_path(spec["path"], home))
            records[line["id"]] = record
            activation = spec.get("activation") or ("C11.1" if spec.get("type") == "map" else None)
            if record and activation and epoch(record.get("at")) is not None:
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
            elif kind == "daily_record":
                record = records.get(line["id"])
                reading.update(value=epoch((record or {}).get("at")), record=record,
                               rule={**(record or {}), "daily": True})
                if record is None:
                    reading["missing"] = "owner has not published its status record"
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
                        for program in inventory["programs"]:
                            core = program["handle"].removeprefix("[ap:").removesuffix("]")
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
                lifecycle, memory = health.get("lifecycle"), health.get("lifecycle_memory")
                if isinstance(lifecycle, dict):
                    activations.setdefault("H2", stamp(now))
                reading.update(value=(memory or {}).get("past_grace", {}).get("rss_bytes")
                               if isinstance((memory or {}).get("past_grace"), dict) else None,
                               lifecycle=lifecycle, lifecycle_memory=memory)
                if reading["value"] is None:
                    reading["missing"] = "host has no lifecycle memory reading yet"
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
            elif kind == "disk_free":
                reading["value"] = shutil.disk_usage(_path(spec["path"], home)).free
            elif line["kind"] == "sqlite":
                reading.update(sqlite_header(paths[0]))
                reading["paths"] = [str(p) for p in paths]
            elif line["kind"] == "tree":
                present = [p for p in paths if trees.sizes.get(p) is not None]
                excludes = _paths(line, home, "exclude")
                if paths and len(present) != len(paths):
                    reading.update(value=None, missing="; ".join(f"{p}: {trees.errors.get(p, 'not measured')}"
                                                                 for p in paths if p not in present))
                else:
                    reading["value"] = sum(trees.sizes[p] for p in present) - sum(
                        trees.sizes.get(p) or 0 for p in excludes)
                reading["paths"] = [str(p) for p in paths]
            elif line["kind"] == "file":
                reading["value"] = sum(p.stat().st_size for p in paths if p.exists())
                reading["paths"] = [str(p) for p in paths]
            elif line["kind"] == "process":
                if "processes" not in cache:
                    cache["processes"] = _processes(proc)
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
        entry["classes"] = [line["id"] for line in lines if any(
            _under(path, target) or _under(target, path) for target in class_paths[line["id"]])]
        if not entry["classes"] and config.get("entry_default"):
            default = config["entry_default"]
            result.append({**default, "id": default["id"].replace("{path}", str(path)), "paths": [str(path)],
                           "unclassed": True, "value": entry["value"], "measured_at": stamp(now),
                           **({"missing": entry["missing"]} if entry.get("missing") else {})})
    return {"lines": result, "entries": sorted(trees.entries, key=lambda r: (r["root"], r["name"])),
            "roots": [{"path": str(p), "value": trees.sizes.get(p),
                       **({"missing": trees.errors[p]} if p in trees.errors else {})} for p in roots],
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
                "matches", "unknown", "primary"):
        if key in line:
            detail[key] = line[key]
    spec = line.get("source") or {}
    kind = spec.get("type")
    if kind == "daily_record":
        found += _rule_reasons(line.get("rule"), now)
    elif kind == "backup_units":
        if line.get("unit_failed"):
            found.append("unit_failed")
        if line.get("daily") and (line.get("duration_seconds") or 0) > limit["daily_seconds"]:
            found.append("run_long")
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
#   comment=Judge each limits line by its way and observed activation clock, retaining keyed causes in the report; unobserved legs read pending activation. Windowed stores check their rule, slow stores alone check growth and projection; unknown never clears an open cause. Only a literal after_arrival true on the line enters item detail, with no arrival registry.,
# ]
def judge(config, measured, *, previous=None, history=(), now=None):
    """Derive keyed causes and the intake detail, including only an explicitly declared arrival flag."""
    now = time.time() if now is None else now
    previous = previous or {}
    old_items = {tuple(item["key"]): item for item in previous.get("items", [])}
    past = {}
    for report in sorted(history, key=lambda r: epoch(r["at"]) or 0):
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
            line["judgment"] = "crossed" if causes else "unknown" if line.get("value") is None else "clear"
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


def _newest_backup(group, config):
    from oc_backup import list_snapshots
    snapshots = list_snapshots(Path(config["local_root"]))
    for snapshot in reversed(snapshots):
        record = ((snapshot["receipt"] or {}).get("groups") or {}).get(group) or {}
        if record.get("status") != "ok":
            continue
        holder = record.get("held_in") or record.get("copy_in") or snapshot["name"]
        path = Path(config["local_root"]) / "snapshots" / holder / f"{group}.sqlite3.gz"
        if path.is_file():
            return path
    raise ValueError(f"no good group {group} backup copy is available")


# @beacon[
#   id=oc-census@tables,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Measure dbstat only on the newest B/D/E/F/M backup copy, decompressed at idle priority into a private temporary census-cache folder and removed on success or failure. Report table and index bytes; the Sunday host-Neon step uses agy_records and never opens the live host store.,
# ]
def tables(line, *, backup_config=None, cache=None):
    config = backup_config or _backup_config()
    group = line.get("backup_group")
    if group not in {"B", "D", "E", "F", "M"}:
        raise ValueError(f"{line['id']} has no SQLite backup group in B, D, E, F or M")
    path = _newest_backup(group, config)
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


def _text(report):
    lines = [report.get("line", f"Census at {report.get('at', 'unknown time')} · revision {report.get('revision')}")]
    for row in report.get("lines", []):
        value = json.dumps(row.get("value"), ensure_ascii=False)
        lines.append(f"{row['id']}: {value} · line {json.dumps(row.get('line'))} · "
                     f"{row.get('judgment', 'not judged')}" +
                     (f" · {row['missing']}" if row.get("missing") else ""))
    for entry in report.get("entries", []):
        lines.append(f"Entry {entry['path']}: {entry['value']} allocated bytes · "
                     f"{', '.join(entry['classes']) or 'unclassed'}")
    for item in report.get("items", []):
        lines.append(f"Item {json.dumps(item['key'])}: {json.dumps(item['detail'], ensure_ascii=False)}")
    return "\n".join(lines)


# @beacon[
#   id=oc-census@main,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=oc.sh census: measure and judge once, use the standing-item intake when available, and atomically keep 60 daily reports. --status only reads; --tables only opens a temporary backup copy, with Sunday's Neon result joining the report; --report-only prints acceptance evidence without intake or report writes.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(prog="oc.sh census", description=__doc__)
    parser.add_argument("--status", action="store_true", help="read the newest report without measuring")
    parser.add_argument("--json", action="store_true", help="print the full report as JSON")
    parser.add_argument("--tables", metavar="LINE", help="table and index bytes on this line's newest backup copy")
    parser.add_argument("--report-only", action="store_true", help="measure and judge without intake or report writes")
    args = parser.parse_args(argv)
    if args.status:
        report = status()
        print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report))
        return 0
    priority = idle_io()
    config, folder, now = load_table(), report_dir(), time.time()
    previous = _latest(folder) or {}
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
    print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else _text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
