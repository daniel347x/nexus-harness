#!/usr/bin/env python3
"""Nightly Workflowy text sizes and read-only retained dev_roots visibility over Room.dev_roots.

Text sizes come from the daemon's manifest-named disk cache, without a daemon
request or refresh. Program roots are identified strictly from Room.programs()
(and kind/lifecycle/pause from Room.program / Room.program_kind) — zero #prog-root
regexes, zero root-note state scraping, zero legacy archive-schedule coupling,
and zero per-call timeouts.

Bare invocation is a dry size measurement; --scheduled runs the nightly
oc-wfsize.service accounting, 30-night prune (KEEP_NIGHTS = 30), and act-2
Mail notice (job:oc-wfsize).

Dry --json and --output return a JSON summary with the top 10 nodes and programs,
not the full node map. --all expands only the text lists, not that JSON summary.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta, timezone
import gzip
import html
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any

sys.dont_write_bytecode = True

MB = 1_000_000
KIB = 1024
NODE_STEP = 100 * KIB  # Dan's 2026-12-02 ruling: an alert line, never a write limit.
DOCUMENT_STEP = 2 * MB
PROGRAM_STEP = MB
BUDGET = 50 * MB
KEEP_NIGHTS = 30
UTC = timezone.utc
MANAGER_SESSIONS_DOCK = "adee3c89-5cf4-4c77-8887-a7c08b28f5cf"
INBOX_LOG = re.compile(r"^📜\s*Inbox log\s*·\s*\d{4}-\d{2}-\d{2}(?:\s+#\S+)*$")
NIGHT_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.(?:json\.gz|json|txt)$")
NOTICE_ALERTS_LIMIT = 20
NOTICE_PROGRAM_GROWTH_LIMIT = 15
NOTICE_GROWTH_SOURCES_LIMIT = 15
NOTICE_DEV_ROOTS_LIMIT = 25
NOTICE_LABEL_MAX_BYTES = 120


def state_dir() -> Path:
    return Path.home() / ".local/state/opencode-companion/workflowy-size"


def plain(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", value)).split())


def title(row: dict[str, Any]) -> str:
    return row.get("name", row.get("nm", ""))


def handle(key: str, name: str) -> str:
    """The node's own leading AP in its canonical spelling, else its short handle."""
    import anchor_ids

    found = anchor_ids.leading_ap(plain(name))
    return f"[ap:{found[1].upper()}]" if found else key[:8]


def at(value: Any) -> datetime:
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def stamp(value: Any) -> str:
    return at(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def write_json(path: Path, value: Any) -> None:
    """Atomic local state/report publication; gzip maps, never names or notes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix="." + path.name + "-", dir=path.parent)
    try:
        raw = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        with os.fdopen(fd, "wb") as stream:
            stream.write(gzip.compress(raw) if path.name.endswith(".gz") else raw)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def read_json(path: Path) -> Any:
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.name.endswith(".gz") else raw)


def _cap_line(omitted: int, *, flag: str = "--all", noun: str = "") -> str | None:
    if omitted <= 0:
        return None
    noun_text = (noun or "").strip()
    flag_text = (flag or "").strip()
    head = f"+{omitted} more {noun_text}" if noun_text else f"+{omitted} more"
    return f"{head} · {flag_text}" if flag_text else head


def _cap_list(items, limit: int | None, *, flag: str = "--all", noun: str = ""):
    rows = list(items)
    if limit is None or len(rows) <= limit:
        return rows, None
    shown = [] if limit == 0 else rows[:limit]
    return shown, _cap_line(len(rows) - len(shown), flag=flag, noun=noun)


def _room_programs_by_ap(room: Any = None) -> dict[str, dict[str, Any]]:
    """Read every program row from Room.programs(include_sealed=True, live=False), keyed by uppercase AP core."""
    import anchor_ids
    from engine.room import Room

    owned = room is None
    active = Room.open() if owned else room
    try:
        by_core: dict[str, dict[str, Any]] = {}
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            ans = active.programs(include_sealed=True, live=False, limit=100, cursor=cursor)
            if not isinstance(ans, dict) or not ans.get("ok") or ans.get("error"):
                err = ans.get("error") if isinstance(ans, dict) else ans
                raise RuntimeError(f"Room.programs failed: {err}")
            items = ans.get("items")
            if not isinstance(items, list):
                raise RuntimeError(f"Room.programs returned non-list items: {type(items).__name__}")
            for row in items:
                if not isinstance(row, dict):
                    continue
                pid = row.get("id")
                if not isinstance(pid, str):
                    raise RuntimeError(f"Room.programs returned malformed program id: {pid!r}")
                match = anchor_ids.leading_ap(pid)
                if match is None:
                    raise RuntimeError(f"Room.programs returned non-AP program id: {pid!r}")
                core = match[1].upper()
                kind_val = row.get("kind")
                if kind_val is None and hasattr(active, "program_kind"):
                    pk_ans = active.program_kind(pid)
                    if isinstance(pk_ans, dict) and pk_ans.get("ok"):
                        kind_val = (pk_ans.get("data") or {}).get("kind")
                by_core[core] = {
                    "id": pid,
                    "kind": kind_val if kind_val is not None else "not recorded",
                    "lifecycle": row.get("lifecycle") if row.get("lifecycle") is not None else "not recorded",
                    "paused_until": row.get("paused_until"),
                    "pause": row.get("paused_until") is not None,
                    "shows": row.get("shows"),
                }
            nxt = ans.get("next_cursor") if ans.get("has_more") else None
            if not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt
        return by_core
    finally:
        if owned:
            active.store.close()


# @beacon[
#   id=oc-wfsize@measure_records,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Count exact UTF-8 name plus note bytes including completed nodes. Identify program roots strictly from Room.programs() (and kind/lifecycle/pause from Room) without double counting nested programs, and retain Manager Session block sizes for display; zero #prog-root tag regexes or root-note parse_root scrapes.,
# ]
def measure_records(nodes, *, room: Any = None):
    """Linear byte accounting using Room.programs() for program roots; no tag/note scrapes or runtime probes."""
    import anchor_ids

    room_progs = _room_programs_by_ap(room=room)
    rows = {row["id"]: row for row in nodes}
    sizes: dict[str, int] = {}
    programs: dict[str, dict[str, Any]] = {}
    for key, row in rows.items():
        name, note = title(row), row.get("note", row.get("no", ""))
        if note is None:
            note = ""
        if not isinstance(name, str) or not isinstance(note, str):
            raise ValueError(f"Node {key} has a non-text name or note")
        sizes[key] = len(name.encode("utf-8")) + len(note.encode("utf-8"))
        match = anchor_ids.leading_ap(plain(name))
        core = match[1].upper() if match is not None else None
        if core is not None and core in room_progs:
            facts = room_progs[core]
            programs[key] = {
                "id": key,
                "handle": facts["id"],
                "title": plain(name),
                "bytes": 0,
                "nodes": 0,
                "room_facts": facts,
            }
    owners: dict[str, str | None] = {}
    for key in rows:
        chain, active, current = [], set(), key
        while current in rows and current not in owners and current not in active:
            chain.append(current)
            active.add(current)
            current = rows[current].get("parent_id")
        owner = owners.get(current)
        for item in reversed(chain):
            if item in programs:
                owner = item
            owners[item] = owner
    identities: dict[str, dict[str, Any]] = {}
    families: dict[str, str] = {}
    for key, row in rows.items():
        owner = owners[key]
        name = plain(title(row))
        identities[key] = {
            "id": key,
            "handle": handle(key, name),
            "title": name,
            "program": programs[owner]["handle"] if owner else None,
            "program_title": programs[owner]["title"] if owner else "outside a program",
            "bytes": sizes[key],
        }
        if owner:
            programs[owner]["bytes"] += sizes[key]
            programs[owner]["nodes"] += 1
        without_ap = re.sub(r"^\[ap:[A-Za-z0-9]+\]\s*", "", name)
        if INBOX_LOG.fullmatch(without_ap):
            families[key] = "inbox-log:" + str(row.get("parent_id"))
    return {
        "nodes": sizes,
        "programs": programs,
        "identities": identities,
        "families": families,
        "manager_sessions": manager_session_blocks(rows, sizes),
        "text_bytes": sum(sizes.values()),
        "node_count": len(rows),
    }


# @beacon[
#   id=oc-wfsize@manager_session_blocks,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Measure each session Dock or containing block directly beneath Manager Sessions from the same UTF-8 node sizes using oc_archive_inventory.title and manager_session_ids.extract_from_dock_name for display only.,
# ]
def manager_session_blocks(rows, sizes):
    """A disjoint display-only block inventory beneath Manager Sessions."""
    if MANAGER_SESSIONS_DOCK not in rows:
        return []
    import manager_session_ids
    from oc_archive_inventory import title as archive_title
    owners: dict[str, str | None] = {MANAGER_SESSIONS_DOCK: None}
    for key in rows:
        chain, active, current = [], set(), key
        while current in rows and current not in owners and current not in active:
            chain.append(current)
            active.add(current)
            current = rows[current].get("parent_id")
        owner = owners.get(current)
        for item in reversed(chain):
            if rows[item].get("parent_id") == MANAGER_SESSIONS_DOCK:
                owner = item
            owners[item] = owner
    blocks: dict[str, dict[str, Any]] = {}
    for key, row in rows.items():
        owner = owners.get(key)
        if owner is None:
            continue
        name = plain(title(rows[owner]))
        block = blocks.setdefault(
            owner,
            {"id": owner, "handle": handle(owner, name), "title": name, "bytes": 0, "newest_session": None},
        )
        block["bytes"] += sizes[key]
        if session := manager_session_ids.extract_from_dock_name(archive_title(row)):
            block["newest_session"] = max(block["newest_session"] or 0, session.ordinal)
    return [block for block in blocks.values() if block["newest_session"] is not None]


# @beacon[
#   id=oc-wfsize@measure,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Reuse oc_archive.measure_cache for the manifest path and epoch check, count text bytes with Room.programs() program ownership, and retry once on a vanished snapshot without contacting the daemon.,
# ]
def measure(runtime=None, *, room: Any = None):
    import oc_archive

    runtime = runtime if runtime is not None else oc_archive.runtime_path()
    cache = oc_archive.measure_cache(runtime, include_nodes=True, room=room)
    if cache["status"] in ("missing", "changed_during_read") and cache["source"].get("snapshot"):
        cache = oc_archive.measure_cache(runtime, include_nodes=True, room=room)
    if "node_records" not in cache:
        raise ValueError(f"Cache {cache['status']}: {cache.get('detail')}")
    result = measure_records(cache.pop("node_records"), room=room)
    result.update(
        snapshot_timestamp=stamp(cache["snapshot_timestamp"]),
        epoch_number=cache["epoch_number"],
        snapshot_path=cache["source"]["snapshot"],
        cache_file_bytes=cache["file_bytes"],
        manifest_updated_at=cache["manifest_updated_at"],
    )
    return result


def identity_line(row: dict[str, Any]) -> str:
    program = f"{row['program']} {row['program_title']}" if row.get("program") else "outside a program"
    return f"{row['handle']} {row['title']} · {row['bytes']:,} bytes · program {program}"


def compact_measurement(current: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in current.items() if k not in ("identities", "families")}


def measurement_identity(current: dict[str, Any]) -> dict[str, Any]:
    """The named base and its total, without another copy of its node map."""
    return {k: current[k] for k in ("snapshot_path", "snapshot_timestamp", "epoch_number", "text_bytes", "node_count")}


def first_report(current: dict[str, Any]) -> dict[str, Any]:
    """Dry-run JSON summary with top 10 nodes and programs; no full node map."""
    big = sorted(current["identities"].values(), key=lambda row: (-row["bytes"], row["id"]))
    return {
        **{k: v for k, v in current.items() if k not in ("nodes", "identities", "families", "programs")},
        "budget_bytes": BUDGET,
        "over_budget_bytes": current["text_bytes"] - BUDGET,
        "budget_multiple": current["text_bytes"] / BUDGET,
        "nodes_at_least_100_kib": sum(n >= NODE_STEP for n in current["nodes"].values()),
        "nodes_at_least_256_kib": sum(n >= 256 * KIB for n in current["nodes"].values()),
        "largest_nodes": big[:10],
        "largest_programs": sorted(current["programs"].values(), key=lambda row: (-row["bytes"], row["id"]))[:10],
    }


# @beacon[
#   id=oc-wfsize@compare,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Compare each night against one named previous-night snapshot and total; same-day reruns keep that base. Report total additions removals and net on that basis and label a rebaseline explicitly. Retain daily node and program growth alerts and accumulated node steps; known inbox logs remain summaries and gaps never dilute thresholds.,
# ]
def compare(current, previous, now, *, rebaseline_reason=None):
    """One comparison base per calendar night; a reset starts a labelled, unjoined baseline."""
    if rebaseline_reason:
        previous = None
    baseline = previous is None
    day = now.date().isoformat()
    old = (previous["base"] if previous.get("day") == day else previous["measurement"]) if previous else None
    same = old is not None and (old["snapshot_path"], old["epoch_number"], old["snapshot_timestamp"]) == (
        current["snapshot_path"],
        current["epoch_number"],
        current["snapshot_timestamp"],
    )
    anchors = dict(previous.get("anchors", {})) if previous else {}
    family_state = dict(previous.get("family_state", {})) if previous else {}
    anchors = {key: size for key, size in anchors.items() if key in current["nodes"]}
    family_state = {
        key: value for key, value in family_state.items() if key.removeprefix("inbox-log:") in current["nodes"]
    }
    report = {
        **first_report(current),
        "measured_at": stamp(now),
        "baseline": baseline,
        "same_snapshot": same,
        "base": measurement_identity(old or current),
        "rebaseline": bool(rebaseline_reason),
        "rebaseline_reason": rebaseline_reason,
        "programs": list(current["programs"].values()),
        "since": old["snapshot_timestamp"] if old else None,
        "interval_days": None,
        "net_bytes": None,
        "added_bytes": None,
        "removed_bytes": None,
        "alerts": [],
        "program_growth": [],
        "growth_sources": [],
        "repeat_nodes": 0,
        "repeat_bytes": 0,
    }
    if baseline:
        anchors = {key: size for key, size in current["nodes"].items() if size >= NODE_STEP}
        for key, family in current["families"].items():
            entry = family_state.setdefault(family, {"announced": False, "bytes": 0})
            entry["bytes"] = max(entry["bytes"], current["nodes"][key])
    elif not same:
        days = max((at(current["snapshot_timestamp"]) - at(old["snapshot_timestamp"])).total_seconds() / 86400, 0)
        report["interval_days"] = days
        deltas = {key: max(0, size - old["nodes"].get(key, 0)) for key, size in current["nodes"].items()}
        report["added_bytes"] = sum(deltas.values())
        report["net_bytes"] = current["text_bytes"] - old["text_bytes"]
        report["removed_bytes"] = report["added_bytes"] - report["net_bytes"]
        growth = defaultdict(int)
        for key, delta in deltas.items():
            row = current["identities"][key]
            growth[row["program"]] += delta
            if delta:
                report["growth_sources"].append({**row, "added_bytes": delta})
            size, before = row["bytes"], old["nodes"].get(key, 0)
            if not delta or size < NODE_STEP:
                continue
            reason = (
                "new node"
                if key not in old["nodes"]
                else f"first {NODE_STEP // KIB} KiB crossing"
                if before < NODE_STEP
                else f"another {NODE_STEP // KIB} KiB of growth"
                if size - anchors.get(key, before) >= NODE_STEP
                else None
            )
            family = current["families"].get(key)
            if family:
                entry = family_state.get(family, {"announced": False, "bytes": 0})
                if entry["announced"] and size < entry["bytes"] + NODE_STEP:
                    report["repeat_nodes"] += int(key not in old["nodes"])
                    report["repeat_bytes"] += delta
                    reason = None
                elif not entry["announced"] or size >= entry["bytes"] + NODE_STEP:
                    reason = "daily inbox log first named" if not entry["announced"] else "daily inbox log size step"
                    family_state[family] = {"announced": True, "bytes": max(size, entry["bytes"])}
            if reason:
                report["alerts"].append({"kind": "node", "reason": reason, **row, "added_bytes": delta})
                anchors[key] = size
            elif key not in anchors:
                anchors[key] = before
        for key, program in current["programs"].items():
            added = growth[program["handle"]]
            before = old["programs"].get(key, {}).get("bytes", 0)
            row = {**program, "added_bytes": added, "net_bytes": program["bytes"] - before}
            if added:
                report["program_growth"].append(row)
            if added > PROGRAM_STEP:
                report["alerts"].append({"kind": "program", "reason": "program additions exceed 1 MB", **row})
        if report["added_bytes"] > DOCUMENT_STEP:
            report["alerts"].insert(
                0,
                {
                    "kind": "document",
                    "reason": "document additions exceed 2 MB",
                    "bytes": current["text_bytes"],
                    "added_bytes": report["added_bytes"],
                },
            )
    for key, size in current["nodes"].items():
        if size >= NODE_STEP:
            anchors.setdefault(key, size)
    return report, {
        "day": day,
        "base": compact_measurement(old or current),
        "measurement": compact_measurement(current),
        "anchors": anchors,
        "family_state": family_state,
    }


def budget_line(report: dict[str, Any]) -> str:
    size = report["text_bytes"]
    excess = size - BUDGET
    line = (
        f"Workflowy: {size / MB:.1f} MB of text against a 50 MB budget ({size / BUDGET:.2f}×; "
        + (f"{excess / MB:.1f} MB over budget)" if excess > 0 else f"{-excess / MB:.1f} MB under budget)")
    )
    if report.get("rebaseline"):
        line += f" · rebaseline: {report['rebaseline_reason']}; no joined growth comparison"
    elif report.get("same_snapshot"):
        line += f" · no new snapshot since {report['snapshot_timestamp']}"
    elif report.get("baseline"):
        line += " · baseline, no growth comparison yet"
    elif report.get("net_bytes") is not None:
        line += (
            f" · net {report['net_bytes'] / MB:+.2f} MB, additions +{report['added_bytes'] / MB:.2f} MB,"
            f" removed {report['removed_bytes'] / MB:.2f} MB since {report['since']}"
        )
    line += f" · snapshot {report['snapshot_timestamp']}"
    if report.get("repeat_bytes"):
        line += f" · known inbox logs +{report['repeat_bytes'] / MB:.2f} MB (summary only)"
    if report.get("largest_programs"):
        largest = report["largest_programs"][0]
        line += f" · largest program {largest['handle']} {largest['bytes'] / MB:.1f} MB"
    return line


def _notice_label(value: Any, max_bytes: int = NOTICE_LABEL_MAX_BYTES) -> str:
    """Single-line display title capped on a UTF-8 boundary for Mail notices (disk JSON stays unmodified)."""
    text = " ".join(str(value or "").split())
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[: max(0, max_bytes - 3)].decode("utf-8", errors="ignore").rstrip() + "..."


def _notice_identity_line(row: Mapping[str, Any]) -> str:
    """Display-bounded equivalent of identity_line() for structured Mail notices."""
    if row.get("program"):
        program = f"{row['program']} {_notice_label(row.get('program_title'))}"
    else:
        program = "outside a program"
    return f"{row['handle']} {_notice_label(row.get('title'))} · {row['bytes']:,} bytes · program {program}"


def _format_retained_dev_roots_for_notice(lines_in: Sequence[str], pointer_label: str) -> list[str]:
    """Keep failure lines verbatim first, emit up to NOTICE_DEV_ROOTS_LIMIT active roots, and append an explicit overflow pointer."""
    failures: list[str] = []
    active: list[str] = []
    for line in lines_in:
        text = str(line)
        if text.startswith("Retained dev-roots report failed:"):
            failures.append(text)
        else:
            active.append(text)
    out = [*failures, *active[:NOTICE_DEV_ROOTS_LIMIT]]
    if len(active) > NOTICE_DEV_ROOTS_LIMIT:
        omitted = len(active) - NOTICE_DEV_ROOTS_LIMIT
        out.append(f"... and {omitted} more retained dev root(s); {pointer_label}")
    return out


# @beacon[
#   id=oc-wfsize@report_text,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Formats bounded structured nightly Workflowy size Mail notices (<=20 alerts/kind, <=15 program_growth, <=15 growth_sources, <=25 retained_dev_roots with failure lines always verbatim, 120-byte single-line title cap, always keeping repeat_bytes, Full local report path, and no-acknowledgement footer; zero post-hoc tail-chopping).,
# ]
def report_text(report: dict[str, Any], report_path: Path) -> str:
    """Format one structurally bounded Mail notice pointing to the complete local JSON report."""
    lines = [budget_line(report)]
    if base := report.get("base"):
        lines.append(
            f"Comparison base: {base['snapshot_path']} · epoch {base['epoch_number']} · "
            f"snapshot {base['snapshot_timestamp']} · total {base['text_bytes']:,} bytes. "
            f"Current total: {report['text_bytes']:,} bytes."
        )
    if report.get("same_snapshot"):
        lines.append("No growth claim is made from the same snapshot.")
    if report.get("interval_days") is not None:
        days = report["interval_days"]
        lines.append(
            f"Snapshot interval: {days:.2f} days. Additions {report['added_bytes']:,} bytes; "
            f"net {report['net_bytes']:+,} bytes; removed or shrunk {report['removed_bytes']:,} bytes."
        )
        if days > 1.5:
            lines.append(
                "Gap: apply the one-day thresholds to the whole interval, not its daily average; "
                "the peak day is unknown."
            )

    alerts = list(report.get("alerts", []))
    doc_alerts = [row for row in alerts if row.get("kind") == "document"]
    prog_alerts = sorted(
        (row for row in alerts if row.get("kind") not in ("document", "node")),
        key=lambda r: (-r["added_bytes"], r["id"]),
    )
    node_alerts = sorted(
        (row for row in alerts if row.get("kind") == "node"),
        key=lambda r: (-r["added_bytes"], r["id"]),
    )

    for row in doc_alerts[:1]:
        lines.append(
            f"Document additions exceed 2 MB: +{row['added_bytes']:,} bytes; {row['bytes']:,} bytes total."
        )
    for row in prog_alerts[:NOTICE_ALERTS_LIMIT]:
        lines.append(
            f"Program additions exceed 1 MB: {row['handle']} {_notice_label(row.get('title'))} · "
            f"+{row['added_bytes']:,} bytes; {row['bytes']:,} bytes total."
        )
    if len(prog_alerts) > NOTICE_ALERTS_LIMIT:
        omitted_rows = prog_alerts[NOTICE_ALERTS_LIMIT:]
        omitted_bytes = sum(r["added_bytes"] for r in omitted_rows)
        lines.append(
            f"... and {len(omitted_rows)} more program alert(s) covering +{omitted_bytes:,} bytes; "
            f"full list in {report_path}"
        )
    for row in node_alerts[:NOTICE_ALERTS_LIMIT]:
        lines.append(f"{row['reason']}: {_notice_identity_line(row)} · additions +{row['added_bytes']:,} bytes")
    if len(node_alerts) > NOTICE_ALERTS_LIMIT:
        omitted_rows = node_alerts[NOTICE_ALERTS_LIMIT:]
        omitted_bytes = sum(r["added_bytes"] for r in omitted_rows)
        lines.append(
            f"... and {len(omitted_rows)} more node alert(s) covering +{omitted_bytes:,} bytes; "
            f"full list in {report_path}"
        )

    prog_growth = sorted(report.get("program_growth", []), key=lambda r: (-r["added_bytes"], r["id"]))
    for row in prog_growth[:NOTICE_PROGRAM_GROWTH_LIMIT]:
        lines.append(
            f"Program {row['handle']} {_notice_label(row.get('title'))} · {row['bytes']:,} bytes total · "
            f"additions +{row['added_bytes']:,} bytes · net {row['net_bytes']:+,} bytes"
        )
    if len(prog_growth) > NOTICE_PROGRAM_GROWTH_LIMIT:
        omitted_rows = prog_growth[NOTICE_PROGRAM_GROWTH_LIMIT:]
        omitted_bytes = sum(r["added_bytes"] for r in omitted_rows)
        lines.append(
            f"... and {len(omitted_rows)} more growing program(s) covering +{omitted_bytes:,} bytes; "
            f"full list in {report_path}"
        )

    if any(row.get("kind") in ("document", "program") for row in alerts):
        named = {row["id"] for row in alerts if row.get("kind") == "node"}
        sources = [
            row
            for row in sorted(report.get("growth_sources", []), key=lambda r: (-r["added_bytes"], r["id"]))
            if row["id"] not in named
        ]
        for row in sources[:NOTICE_GROWTH_SOURCES_LIMIT]:
            lines.append(f"Addition source: {_notice_identity_line(row)} · additions +{row['added_bytes']:,} bytes")
        if len(sources) > NOTICE_GROWTH_SOURCES_LIMIT:
            omitted_rows = sources[NOTICE_GROWTH_SOURCES_LIMIT:]
            omitted_bytes = sum(r["added_bytes"] for r in omitted_rows)
            lines.append(
                f"... and {len(omitted_rows)} further growth source(s) covering +{omitted_bytes:,} bytes; "
                f"full list in {report_path}"
            )

    if report.get("repeat_bytes"):
        lines.append(
            f"Known daily inbox logs: {report['repeat_nodes']} new page(s), "
            f"+{report['repeat_bytes']:,} bytes; summary only, not a fresh node alert."
        )
    lines.extend(_format_retained_dev_roots_for_notice(report.get("retained_dev_roots", []), f"full list in {report_path}"))
    lines.append(f"Full local report: {report_path}")
    lines.append("This is a size report, not a halt or a repair order. No acknowledgement is needed.")
    return "\n".join(lines)


def send_notice(
    day: str,
    text: str,
    report_path: Path | None = None,
    *,
    kind_key: str = "report",
    store: Any = None,
    send_fn: Any = None,
    env: Any = None,
) -> dict[str, Any]:
    """Send act-2 Mail notice to role:inbox under job:oc-wfsize (T2U7C-3) directly via Mail."""
    del report_path  # retained in signature for direct callers; report_text() already formats bounded notices
    key = f"wfsize:{kind_key}:{day}"
    body = text
    if send_fn is not None:
        return send_fn(kind="notice", to="role:inbox", key=key, body=body, attested_actor=True, act="notice", env=env)
    from engine.msg.store import Mail
    from engine.store import Store

    owned = store is None
    active_store = Store.open() if owned else store
    try:
        mail = Mail(active_store)
        return mail.send(kind="notice", to="role:inbox", key=key, body=body, attested_actor=True, act="notice", env=env)
    finally:
        if owned:
            active_store.close()


def prune(folder: Path, today: date) -> list[str]:
    """Keep the newest KEEP_NIGHTS = 30 calendar nights strictly by YYYY-MM-DD filename prefix (zero file-mtime)."""
    cutoff = (today - timedelta(days=KEEP_NIGHTS - 1)).isoformat()
    removed: list[str] = []
    for child in ("nights", "reports"):
        sub = folder / child
        if not sub.exists():
            continue
        for path in sorted(sub.glob("*")):
            if NIGHT_FILE.fullmatch(path.name) and path.name[:10] < cutoff:
                path.unlink(missing_ok=True)
                removed.append(str(path))
    return removed


def _room_pages(label: str, fetch: Any) -> list[dict[str, Any]]:
    """Keyset-paginate a Room list endpoint to exhaustion, failing closed on any bad envelope or stuck cursor."""
    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        ans = fetch(cursor)
        if not isinstance(ans, dict) or ans.get("ok") is not True or ans.get("error"):
            err = ans.get("error") if isinstance(ans, dict) else ans
            raise RuntimeError(f"{label} failed: {err}")
        items = ans.get("items")
        if not isinstance(items, list):
            raise RuntimeError(f"{label} returned non-list items: {type(items).__name__}")
        for item in items:
            if not isinstance(item, dict):
                raise RuntimeError(f"{label} returned non-dict item: {type(item).__name__}")
            rows.append(item)
        has_more = ans.get("has_more")
        if not isinstance(has_more, bool):
            raise RuntimeError(f"{label} returned malformed has_more: {has_more!r}")
        if not has_more:
            return rows
        nxt = ans.get("next_cursor")
        if not isinstance(nxt, str) or not nxt:
            raise RuntimeError(f"{label} signaled has_more without next_cursor")
        if nxt in seen_cursors:
            raise RuntimeError(f"{label} returned non-advancing cursor: {nxt!r}")
        seen_cursors.add(nxt)
        cursor = nxt


# @beacon[
#   id=oc-wfsize@retained_dev_root_lines,
#   slice_labels=opc-workflowy-size,opc-room-api,
#   kind=ast,
#   comment=Read active F2 dev_roots on sealed unkept programs directly through paginated Room.programs, Room.marks(keep), and Room.dev_roots; surface Room failures visibly without masking size measurement.,
# ]
def retained_dev_root_lines(*, room: Any = None) -> list[str]:
    """Read active F2 dev_roots on sealed unkept programs directly from Room; never return [] on failure."""
    owned_room: Any = None
    try:
        import anchor_ids

        if room is None:
            from engine.room import Room

            owned_room = Room.open()
            active = owned_room
        else:
            active = room

        sealed_ids: set[str] = set()
        for row in _room_pages(
            "Room.programs",
            lambda c: active.programs(lifecycle="sealed", include_sealed=True, live=False, limit=100, cursor=c),
        ):
            pid = row.get("id")
            if not isinstance(pid, str):
                raise RuntimeError(f"Room.programs returned malformed program id: {pid!r}")
            parsed = anchor_ids.try_parse_handle(pid)
            if parsed is None or parsed.kind != "ap":
                raise RuntimeError(f"Room.programs returned non-AP program id: {pid!r}")
            if row.get("lifecycle") != "sealed":
                raise RuntimeError(f"Room.programs(lifecycle='sealed') returned lifecycle {row.get('lifecycle')!r}")
            sealed_ids.add(parsed.canonical)

        if not sealed_ids:
            return []

        kept_programs: set[str] = set()
        for row in _room_pages(
            "Room.marks",
            lambda c: active.marks(kind="keep", subject_prefix="program:", limit=200, cursor=c),
        ):
            if row.get("kind") != "keep":
                raise RuntimeError(f"Room.marks(kind='keep') returned kind {row.get('kind')!r}")
            subject = row.get("subject")
            if not isinstance(subject, str):
                raise RuntimeError(f"Room.marks returned malformed subject: {subject!r}")
            if row.get("cleared_at") is not None:
                continue
            if subject.startswith("program:"):
                raw_pid = subject[len("program:"):]
                if raw_pid.lower().startswith("[ap:") and raw_pid.endswith("]"):
                    parsed = anchor_ids.try_parse_handle(raw_pid)
                    if parsed is not None and parsed.kind == "ap":
                        kept_programs.add(parsed.canonical)

        found: list[tuple[str, str, str]] = []
        for pid in sorted(pid for pid in sealed_ids if pid not in kept_programs):
            for row in _room_pages(
                f"Room.dev_roots({pid})",
                lambda c, prog=pid: active.dev_roots(program=prog, state="active", limit=200, cursor=c),
            ):
                for field in ("root_path", "program", "kind", "state"):
                    val = row.get(field)
                    if not isinstance(val, str) or not val.strip():
                        raise RuntimeError(f"Room.dev_roots returned malformed {field!r}: {val!r}")
                parsed_prog = anchor_ids.try_parse_handle(row["program"])
                if parsed_prog is None or parsed_prog.kind != "ap" or parsed_prog.canonical != pid:
                    raise RuntimeError(f"Room.dev_roots({pid}) returned program {row['program']!r}")
                if row["state"] != "active":
                    raise RuntimeError(f"Room.dev_roots(state='active') returned state {row['state']!r}")
                line = (
                    f"Retained dev root: {row['root_path']} · program {row['program']}"
                    f" · kind {row['kind']} · active after seal"
                )
                created_at = row.get("created_at")
                if isinstance(created_at, str) and created_at.strip():
                    line += f" · created {created_at}"
                found.append((row["program"], row["root_path"], line))

        return [line for _, _, line in sorted(found, key=lambda item: (item[0], item[1]))]
    except Exception as error:
        return [f"Retained dev-roots report failed: {type(error).__name__}: {' '.join(str(error).split())}"]
    finally:
        if owned_room is not None:
            owned_room.store.close()


def _record_failure(folder: Path, now: datetime, error: Exception, *, extra_lines=(), store=None, send_fn=None, env=None):
    """Record failure in status.json and send act-2 Mail notice when the failure detail changed or retained dev-root lines exist."""
    path = folder / "status.json"
    old: dict[str, Any] = {}
    if path.exists():
        try:
            loaded = read_json(path)
            if isinstance(loaded, dict):
                old = loaded
        except (OSError, ValueError):
            old = {}
    detail = f"{type(error).__name__}: {error}"
    base = old.get("budget_line", "Workflowy: size not measured yet against the 50 MB budget")
    write_json(
        path,
        {
            **old,
            "budget_line": base,
            "line": base + f" · size check failed: {detail}",
            "error": detail,
            "checked_at": stamp(now),
        },
    )
    print(f"Workflowy size check failed: {detail}", file=sys.stderr, flush=True)
    if detail != old.get("error") or extra_lines:
        text = (
            f"Workflowy size check failed at {stamp(now)}: {detail}\n{base}\n"
            "No new growth measurement is available. No acknowledgement is needed."
        )
        if extra_lines:
            formatted_roots = _format_retained_dev_roots_for_notice(
                extra_lines,
                "full list via oc.sh dev_artifacts list --state active",
            )
            text += "\n" + "\n".join(formatted_roots)
        send_notice(now.date().isoformat(), text, path, kind_key="error", store=store, send_fn=send_fn, env=env)


# @beacon[
#   id=oc-wfsize@run_nightly,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Nightly oc-wfsize.service runner: shares one read-only Room across measure() and retained_dev_root_lines() over Room.dev_roots (zero oc_relay subprocess), compares against one named base, writes complete unclipped JSON to reports/YYYY-MM-DD.json (with retained_dev_roots when non-empty), prunes to KEEP_NIGHTS=30 by YYYY-MM-DD filename, sends structurally bounded Mail notices (bounded alerts/program_growth/growth_sources/retained_dev_roots with explicit omitted counts and Full local report path) to role:inbox under job:oc-wfsize on alerts, non-empty dev_root_lines, or failure, and exits non-zero on failure so ExecStopPost= reports it.,
# ]
def run_nightly(folder: Path, now: datetime, *, runtime=None, room=None, store=None, send_fn=None, env=None) -> int:
    """Publish complete nightly JSON report, prune 30 nights, and deliver structurally bounded act-2 notices under job:oc-wfsize."""
    owned_room: Any = None
    active_room: Any = room
    dev_root_lines: list[str] | None = None
    try:
        if active_room is None:
            from engine.room import Room

            owned_room = Room.open()
            active_room = owned_room
        saved = folder / "state.json.gz"
        reason = None
        try:
            previous = read_json(saved) if saved.exists() else None
        except (OSError, ValueError, EOFError) as error:
            previous = None
            reason = f"saved comparison state is unreadable ({type(error).__name__})"
        reports_dir = folder / "reports"
        prior_reports = sorted(reports_dir.glob("????-??-??.json")) if reports_dir.exists() else []
        latest = read_json(prior_reports[-1]) if prior_reports else None
        if previous is None and latest is not None:
            reason = reason or "saved comparison state is missing"
        elif previous is not None:
            if not isinstance(previous, dict) or "day" not in previous or "base" not in previous:
                reason = "saved state has no named nightly base"
            elif latest is None or measurement_identity(previous["measurement"]) != measurement_identity(latest):
                reason = "saved comparison state was reset without a matching nightly report"
            elif measurement_identity(previous["base"]) != latest.get("base"):
                reason = "saved comparison base was reset"
        current = measure(runtime, room=active_room)
        report, state = compare(current, previous, now, rebaseline_reason=reason)
        dev_root_lines = retained_dev_root_lines(room=active_room)
        if owned_room is not None:
            owned_room.store.close()
            owned_room = None
        if dev_root_lines:
            report["retained_dev_roots"] = dev_root_lines
        day = now.date().isoformat()
        report_path = folder / "reports" / f"{day}.json"
        write_json(report_path, report)
        write_json(folder / "nights" / f"{day}.json.gz", state["measurement"])
        write_json(saved, state)
        line = budget_line(report)
        comparison = {
            k: report[k]
            for k in ("base", "baseline", "rebaseline", "rebaseline_reason", "since", "added_bytes", "removed_bytes", "net_bytes")
        }
        write_json(
            folder / "status.json",
            {
                **comparison,
                "line": line,
                "budget_line": line,
                "checked_at": stamp(now),
                "snapshot_timestamp": report["snapshot_timestamp"],
                "epoch_number": report["epoch_number"],
                "text_bytes": report["text_bytes"],
                "node_count": report["node_count"],
                "report": str(report_path),
            },
        )
        print(line, flush=True)
        prune(folder, now.date())
        if report["alerts"] or dev_root_lines:
            send_notice(day, report_text(report, report_path), report_path, store=store, send_fn=send_fn, env=env)
        return 0
    except Exception as error:
        if dev_root_lines is None and active_room is not None:
            dev_root_lines = retained_dev_root_lines(room=active_room)
        if owned_room is not None:
            owned_room.store.close()
            owned_room = None
        _record_failure(folder, now, error, extra_lines=dev_root_lines or (), store=store, send_fn=send_fn, env=env)
        return 1
    finally:
        if owned_room is not None:
            owned_room.store.close()


# @beacon[
#   id=oc-wfsize@status,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Read the stored nightly status.json for oc.sh managers (oc_managers.read_workflowy_status), never the daemon cache: absent file returns 'not measured yet', entries older than 36 h append an overdue note, and an unreadable or malformed status.json raises visibly by name.,
# ]
def status(folder=None, now=None) -> dict[str, Any]:
    folder, now = Path(folder) if folder is not None else state_dir(), now or datetime.now(UTC)
    path = folder / "status.json"
    if not path.exists():
        return {"line": "Workflowy: size not measured yet against the 50 MB budget"}
    try:
        result = read_json(path)
        if not isinstance(result, dict) or "line" not in result or "checked_at" not in result:
            raise ValueError("missing required 'line' or 'checked_at' fields")
        line = str(result["line"])
        if (now - at(result["checked_at"])).total_seconds() > 36 * 3600:
            line += f" · nightly size check overdue (last run {result['checked_at']})"
        return {**result, "line": line}
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise RuntimeError(f"wfsize_status_unreadable: {path}: {error}") from error


def dry_run_text(current, report, *, show_all=False) -> str:
    """Compact human/agent summary of a dry-run cache measurement."""
    lines = [
        budget_line(report),
        (
            f"Nodes: {report['node_count']:,} total · {report['nodes_at_least_100_kib']} ≥ 100 KiB · "
            f"{report['nodes_at_least_256_kib']} ≥ 256 KiB · cache {report['cache_file_bytes'] / MB:.1f} MB "
            f"(epoch {report['epoch_number']})"
        ),
    ]
    all_programs = sorted(current["programs"].values(), key=lambda r: (-r["bytes"], r["id"]))
    shown_progs, prog_cap = _cap_list(all_programs, None if show_all else 15, flag="--all", noun="programs")
    if shown_progs:
        lines.append(f"\nLargest programs ({len(shown_progs)} of {len(all_programs)}):")
        for r in shown_progs:
            lines.append(f"  {r['bytes'] / MB:6.1f} MB · {r['nodes']:5d} nodes · {r['handle']} {r['title'][:70]}")
        if prog_cap:
            lines.append("  " + prog_cap)

    all_nodes = sorted(current["identities"].values(), key=lambda r: (-r["bytes"], r["id"]))
    large_nodes = [r for r in all_nodes if r["bytes"] >= NODE_STEP] or all_nodes[:10]
    shown_nodes, node_cap = _cap_list(
        large_nodes if show_all else all_nodes, None if show_all else 10, flag="--all", noun="nodes"
    )
    if shown_nodes:
        lines.append(f"\nLargest nodes (top {len(shown_nodes)}):")
        for r in shown_nodes:
            prog = r.get("program") or "outside"
            lines.append(f"  {r['bytes'] / KIB:7.1f} KiB · {r['handle']} {r['title'][:60]} · {prog}")
        if not show_all and len(large_nodes) > len(shown_nodes):
            if cap := _cap_line(len(large_nodes) - len(shown_nodes), flag="--all", noun="nodes ≥ 100 KiB"):
                lines.append("  " + cap)
        elif node_cap and show_all:
            lines.append("  " + node_cap)

    all_sessions = sorted(current["manager_sessions"], key=lambda r: (-r["bytes"], r["id"]))
    shown_sess, sess_cap = _cap_list(
        all_sessions, None if show_all else 5, flag="--all", noun="Manager Session blocks"
    )
    if shown_sess:
        lines.append(f"\nLargest Manager Session blocks ({len(shown_sess)} of {len(all_sessions)}):")
        for r in shown_sess:
            lines.append(f"  {r['bytes'] / MB:6.1f} MB · #{r['newest_session']} · {r['handle']} {r['title'][:60]}")
        if sess_cap:
            lines.append("  " + sess_cap)
    return "\n".join(lines)


# @beacon[
#   id=oc-wfsize@main,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=oc.sh wfsize defaults to a concise text dry-run measurement over Room.programs(). --all expands text lists only; --json and --output retain the JSON summary's top 10 nodes and programs without a full node map. --scheduled runs the nightly state update, 30-night prune, and conditional act-2 job:oc-wfsize notice.,
# ]
def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the dry-run JSON summary here, not to live state")
    parser.add_argument("--runtime", type=Path, help="read a synthetic or explicitly named daemon runtime")
    parser.add_argument("--all", action="store_true", help="expand text lists only; JSON retains its top 10 node and program summaries")
    parser.add_argument("--json", action="store_true", help="print the dry-run JSON summary (top 10 nodes and programs; no full node map)")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.scheduled:
        return run_nightly(state_dir(), datetime.now(UTC), runtime=args.runtime)
    try:
        current = measure(args.runtime)
        report = first_report(current)
        if args.output:
            write_json(args.output, report)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(dry_run_text(current, report, show_all=args.all))
        return 0
    except Exception as error:
        print(f"Workflowy size dry run failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
