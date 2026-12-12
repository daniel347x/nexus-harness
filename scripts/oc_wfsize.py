#!/usr/bin/env python3
"""Nightly Workflowy text sizes and the relay's read-only retained-root report.

Text sizes come from the daemon's manifest-named disk cache, without a daemon
request or refresh. The scheduled child also calls the existing relay report,
which reads program metadata but never writes Workflowy or deletes relay roots.
Bare invocation is a dry size measurement; only --scheduled changes local state.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
import gzip
import html
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

MB = 1_000_000
KIB = 1024
NODE_STEP = 100 * KIB  # Dan's 2026-12-02 ruling: an alert line, never a write limit.
DOCUMENT_STEP = 2 * MB
PROGRAM_STEP = MB
BUDGET = 50 * MB
KEEP_NIGHTS = 30
UTC = timezone.utc
HERE = Path(__file__).resolve().parent
LAUNCHER = HERE / "oc.sh"
INBOX_LOG = re.compile(r"^📜\s*Inbox log\s*·\s*\d{4}-\d{2}-\d{2}(?:\s+#\S+)*$")
NIGHT_FILE = re.compile(r"^\d{4}-\d{2}-\d{2}\.(?:json\.gz|json|txt)$")
# This is oc_steer.ARCHIVE_CAP, reused by the archive notice transport. Leave
# room for its label and evidence pointer; overflow is explicitly named, not cropped.
MESSAGE_BUDGET = 190_000


def state_dir():
    return Path.home() / ".local/state/opencode-companion/workflowy-size"


def plain(value):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", value)).split())


def title(row):
    return row.get("name", row.get("nm", ""))


def handle(key, name):
    """The node's own leading AP in its canonical spelling, else its short handle."""
    import anchor_ids
    found = anchor_ids.leading_ap(plain(name))
    return f"[ap:{found[1].upper()}]" if found else key[:8]


def at(value):
    if isinstance(value, (float, int)):
        return datetime.fromtimestamp(value, UTC)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(UTC)


def stamp(value):
    return at(value).isoformat(timespec="seconds").replace("+00:00", "Z")


def write_json(path, value):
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


def read_json(path):
    raw = path.read_bytes()
    return json.loads(gzip.decompress(raw) if path.name.endswith(".gz") else raw)


# @beacon[
#   id=oc-wfsize@measure_records,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Count exact UTF-8 name plus note bytes including completed nodes. Assign nearest-program ownership without double counting nested programs, with the program-root tag read from record_kinds (never a literal), and retain pure seal-reader root facts plus Manager Session block sizes for the census. No cards live status requests or note payloads are retained.,
# ]
def measure_records(nodes):
    """Linear byte accounting and pure root facts; no card reads, runtime probes or retained note bodies."""
    from oc_seal_status import parse_root
    from record_kinds import program_root_tag
    program_root = re.compile(rf"(?:^|\s)#{re.escape(program_root_tag())}(?:\s|$)")
    rows = {row["id"]: row for row in nodes}
    sizes = {}
    programs = {}
    for key, row in rows.items():
        name, note = title(row), row.get("note", row.get("no", ""))
        if note is None:
            note = ""
        if not isinstance(name, str) or not isinstance(note, str):
            raise ValueError(f"Node {key} has a non-text name or note")
        sizes[key] = len(name.encode("utf-8")) + len(note.encode("utf-8"))
        if program_root.search(plain(name)):
            parsed = parse_root(note)
            quick = parsed.get("quick_state")
            facts = {k: parsed.get(k) for k in ("program", "kind", "pointer")}
            facts.update(quick_state={"state": quick.get("state")} if quick else None,
                         pause=bool(parsed.get("pause")))
            programs[key] = {"id": key, "handle": handle(key, name), "title": plain(name), "bytes": 0, "nodes": 0,
                             "seal_facts": facts}
    owners = {}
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
    identities = {}
    families = {}
    for key, row in rows.items():
        owner = owners[key]
        name = plain(title(row))
        identities[key] = {"id": key, "handle": handle(key, name), "title": name,
                           "program": programs[owner]["handle"] if owner else None,
                           "program_title": programs[owner]["title"] if owner else "outside a program",
                           "bytes": sizes[key]}
        if owner:
            programs[owner]["bytes"] += sizes[key]
            programs[owner]["nodes"] += 1
        # Only this exact known daily series is grouped; unrelated dated pages
        # and other parents remain distinct writers.
        without_ap = re.sub(r"^\[ap:[A-Za-z0-9]+\]\s*", "", name)
        if INBOX_LOG.fullmatch(without_ap):
            families[key] = "inbox-log:" + str(row.get("parent_id"))
    return {"nodes": sizes, "programs": programs, "identities": identities, "families": families,
            "manager_sessions": manager_session_blocks(rows, sizes),
            "text_bytes": sum(sizes.values()), "node_count": len(rows)}


# @beacon[
#   id=oc-wfsize@manager_session_blocks,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Measure each session Dock or containing block directly beneath Manager Sessions from the same UTF-8 node sizes. Reuse carry_forward's session-title reader and report each block's newest session number; the census compares it with the current primary. No program or session is moved or marked.,
# ]
def manager_session_blocks(rows, sizes):
    """A disjoint block inventory, not a second definition of which sessions may be archived."""
    import manager_session_ids
    from oc_common import MANAGER_SESSIONS_DOCK
    from oc_archive_inventory import title as archive_title
    if MANAGER_SESSIONS_DOCK not in rows:
        return []
    owners = {MANAGER_SESSIONS_DOCK: None}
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
    blocks = {}
    for key, row in rows.items():
        owner = owners.get(key)
        if owner is None:
            continue
        name = plain(title(rows[owner]))
        block = blocks.setdefault(owner, {"id": owner, "handle": handle(owner, name), "title": name,
                                          "bytes": 0, "newest_session": None})
        block["bytes"] += sizes[key]
        if session := manager_session_ids.extract_from_dock_name(archive_title(row)):
            block["newest_session"] = max(block["newest_session"] or 0, session.ordinal)
    return [block for block in blocks.values() if block["newest_session"] is not None]


# @beacon[
#   id=oc-wfsize@measure,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Reuse oc_archive.measure_cache by import for the authoritative manifest path and epoch check. Count text bytes from that same parse, retry the reader once on a vanished snapshot, and record snapshot provenance without replaying journals or contacting the daemon.,
# ]
def measure(runtime=None):
    import oc_archive

    runtime = runtime if runtime is not None else oc_archive.runtime_path()
    cache = oc_archive.measure_cache(runtime, include_nodes=True)
    if cache["status"] in ("missing", "changed_during_read") and cache["source"].get("snapshot"):
        cache = oc_archive.measure_cache(runtime, include_nodes=True)
    if "node_records" not in cache:
        raise ValueError(f"Cache {cache['status']}: {cache.get('detail')}")
    result = measure_records(cache.pop("node_records"))
    result.update(snapshot_timestamp=stamp(cache["snapshot_timestamp"]), epoch_number=cache["epoch_number"],
                  snapshot_path=cache["source"]["snapshot"], cache_file_bytes=cache["file_bytes"],
                  manifest_updated_at=cache["manifest_updated_at"])
    return result


def identity_line(row):
    program = (f"{row['program']} {row['program_title']}" if row.get("program") else "outside a program")
    return f"{row['handle']} {row['title']} · {row['bytes']:,} bytes · program {program}"


def compact_measurement(current):
    return {k: v for k, v in current.items() if k not in ("identities", "families")}


def measurement_identity(current):
    """The named base and its total, without another copy of its node map."""
    return {k: current[k] for k in ("snapshot_path", "snapshot_timestamp", "epoch_number", "text_bytes", "node_count")}


def first_report(current):
    """Small human-readable dry-run evidence; no full node table or payload."""
    big = sorted(current["identities"].values(), key=lambda row: (-row["bytes"], row["id"]))
    return {**{k: v for k, v in current.items() if k not in ("nodes", "identities", "families", "programs")},
            "budget_bytes": BUDGET, "over_budget_bytes": current["text_bytes"] - BUDGET,
            "budget_multiple": current["text_bytes"] / BUDGET,
            "nodes_at_least_100_kib": sum(n >= NODE_STEP for n in current["nodes"].values()),
            "nodes_at_least_256_kib": sum(n >= 256 * KIB for n in current["nodes"].values()),
            "largest_nodes": big[:10],
            "largest_programs": sorted(current["programs"].values(), key=lambda row: (-row["bytes"], row["id"]))[:10]}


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
        current["snapshot_path"], current["epoch_number"], current["snapshot_timestamp"])
    anchors = dict(previous.get("anchors", {})) if previous else {}
    family_state = dict(previous.get("family_state", {})) if previous else {}
    # Drop dead node anchors; daily family records remain only while their parent
    # exists. History retention is independent of this small current noise state.
    anchors = {key: size for key, size in anchors.items() if key in current["nodes"]}
    family_state = {key: value for key, value in family_state.items()
                    if key.removeprefix("inbox-log:") in current["nodes"]}
    report = {**first_report(current), "measured_at": stamp(now), "baseline": baseline, "same_snapshot": same,
              "base": measurement_identity(old or current), "rebaseline": bool(rebaseline_reason),
              "rebaseline_reason": rebaseline_reason,
              "programs": list(current["programs"].values()),
              "since": old["snapshot_timestamp"] if old else None, "interval_days": None,
              "net_bytes": None, "added_bytes": None, "removed_bytes": None, "alerts": [],
              "program_growth": [], "growth_sources": [], "repeat_nodes": 0, "repeat_bytes": 0}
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
            reason = ("new node" if key not in old["nodes"] else f"first {NODE_STEP // KIB} KiB crossing" if before < NODE_STEP
                      else f"another {NODE_STEP // KIB} KiB of growth"
                      if size - anchors.get(key, before) >= NODE_STEP else None)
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
            report["alerts"].insert(0, {"kind": "document", "reason": "document additions exceed 2 MB",
                                       "bytes": current["text_bytes"], "added_bytes": report["added_bytes"]})
    # Small daily growth must accumulate from the baseline/last alert, not from
    # last night. Keep an anchor for a newly large node even on an unchanged run.
    for key, size in current["nodes"].items():
        if size >= NODE_STEP:
            anchors.setdefault(key, size)
    return report, {"day": day, "base": compact_measurement(old or current),
                    "measurement": compact_measurement(current), "anchors": anchors, "family_state": family_state}


def budget_line(report):
    size = report["text_bytes"]
    excess = size - BUDGET
    line = (f"Workflowy: {size / MB:.1f} MB of text against a 50 MB budget ({size / BUDGET:.2f}×; "
            + (f"{excess / MB:.1f} MB over budget)" if excess > 0 else f"{-excess / MB:.1f} MB under budget)"))
    if report.get("rebaseline"):
        line += f" · rebaseline: {report['rebaseline_reason']}; no joined growth comparison"
    elif report.get("same_snapshot"):
        line += f" · no new snapshot since {report['snapshot_timestamp']}"
    elif report.get("baseline"):
        line += " · baseline, no growth comparison yet"
    elif report.get("net_bytes") is not None:
        line += (f" · net {report['net_bytes'] / MB:+.2f} MB, additions +{report['added_bytes'] / MB:.2f} MB,"
                 f" removed {report['removed_bytes'] / MB:.2f} MB"
                 f" since {report['since']}")
    line += f" · snapshot {report['snapshot_timestamp']}"
    if report.get("repeat_bytes"):
        line += f" · known inbox logs +{report['repeat_bytes'] / MB:.2f} MB (summary only)"
    if report.get("largest_programs"):
        largest = report["largest_programs"][0]
        line += f" · largest program {largest['handle']} {largest['bytes'] / MB:.1f} MB"
    return line


def report_text(report, report_path):
    lines = [budget_line(report)]
    if base := report.get("base"):
        lines.append(f"Comparison base: {base['snapshot_path']} · epoch {base['epoch_number']} · "
                     f"snapshot {base['snapshot_timestamp']} · total {base['text_bytes']:,} bytes. "
                     f"Current total: {report['text_bytes']:,} bytes.")
    if report.get("same_snapshot"):
        lines.append("No growth claim is made from the same snapshot.")
    if report.get("interval_days") is not None:
        days = report["interval_days"]
        lines.append(f"Snapshot interval: {days:.2f} days. Additions {report['added_bytes']:,} bytes; "
                     f"net {report['net_bytes']:+,} bytes; removed or shrunk {report['removed_bytes']:,} bytes.")
        if days > 1.5:
            lines.append("Gap: apply the one-day thresholds to the whole interval, not its daily average; "
                         "the peak day is unknown.")
    # All contributing programs precede node details, not just the largest three.
    for row in sorted(report.get("program_growth", []), key=lambda r: (-r["added_bytes"], r["id"])):
        lines.append(f"Program {row['handle']} {row['title']} · {row['bytes']:,} bytes total · "
                     f"additions +{row['added_bytes']:,} bytes · net {row['net_bytes']:+,} bytes")
    for row in report.get("alerts", []):
        if row["kind"] == "node":
            lines.append(f"{row['reason']}: {identity_line(row)} · additions +{row['added_bytes']:,} bytes")
        elif row["kind"] == "document":
            lines.append(f"Document additions exceed 2 MB: +{row['added_bytes']:,} bytes; "
                         f"{row['bytes']:,} bytes total.")
        else:
            lines.append(f"Program additions exceed 1 MB: {row['handle']} {row['title']} · "
                         f"+{row['added_bytes']:,} bytes; {row['bytes']:,} bytes total.")
    if any(row["kind"] in ("document", "program") for row in report.get("alerts", [])):
        named = {row["id"] for row in report["alerts"] if row["kind"] == "node"}
        for row in sorted(report.get("growth_sources", []), key=lambda r: (-r["added_bytes"], r["id"])):
            if row["id"] not in named:
                lines.append(f"Addition source: {identity_line(row)} · additions +{row['added_bytes']:,} bytes")
    if report.get("repeat_bytes"):
        lines.append(f"Known daily inbox logs: {report['repeat_nodes']} new page(s), "
                     f"+{report['repeat_bytes']:,} bytes; summary only, not a fresh node alert.")
    lines.extend(report.get("relay_artifacts", []))
    lines.append(f"Full local report: {report_path}")
    lines.append("This is a size report, not a halt or a repair order. No acknowledgement is needed.")
    return "\n".join(lines)


def notice_message(text, path):
    """Whole rows within the existing archive cap; explicit overflow points to the whole report."""
    if len(text) <= MESSAGE_BUDGET:
        return text
    lines = text.splitlines()
    tail = (f"\nFurther rows are in the full local report: {path}\n"
            "This is a size report, not a halt. No acknowledgement is needed.")
    kept = []
    used = len(tail) + 120
    for line in lines:
        if used + len(line) + 1 > MESSAGE_BUDGET:
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept) + f"\n{len(lines) - len(kept)} further report rows were not inlined." + tail


def notice_path(folder, day):
    return folder / "notices" / f"{day}-wfsize.json"


def retain_notice(folder, day, text, report_path):
    """Retain one size notice through the one notice writer: schema, frozen Mail key and delivery block included."""
    import oc_archive_schedule
    path = notice_path(folder, day)
    oc_archive_schedule.write_notice(path, {"kind": "workflowy_size", "notice_kind": "workflowy_size", "day": day,
                                            "report": str(report_path),
                                            "text": notice_message(text, report_path)})
    return path


def prune(folder, notices, today):
    """Thirty calendar nights; a notice still owing the Manager keeps its report pair and is never removed."""
    import oc_archive_schedule
    cutoff = (today - timedelta(days=KEEP_NIGHTS - 1)).isoformat()
    nights = [path for child in ("nights", "reports") for path in (folder / child).glob("*")
              if NIGHT_FILE.fullmatch(path.name) and path.name[:10] < cutoff]
    notices_folder = notices / "notices"
    expired = [path for path in notices_folder.glob("*-wfsize.json") if path.name[:10] < cutoff]
    if not nights and not expired:
        return  # nothing expires tonight: no lock, and no notices directory for a quiet night
    with oc_archive_schedule.notices_lock(notices_folder):
        for path in nights:
            notice = notice_path(notices, path.name[:10])
            if notice.exists() and oc_archive_schedule.pending(notice):
                continue
            path.unlink(missing_ok=True)
        for path in expired:
            if path.is_file() and not oc_archive_schedule.pending(path):
                for suffix in (".admitted", ".seen", ".dispatched"):
                    path.with_suffix(suffix).unlink(missing_ok=True)
                path.unlink(missing_ok=True)


# @beacon[
#   id=oc-wfsize@relay_artifact_lines,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Call the relay's existing read-only artifact report once and name each reported root problem with its program and available size. Exit 1 can mean findings, not a failed call; healthy roots stay quiet and a call failure becomes one notice line. No deletion, retry or relay-file threshold.,
# ]
def relay_artifact_lines():
    """Consume oc_relay.retained_artifacts' roots/errors JSON without duplicating its inventory."""
    try:
        done = subprocess.run(["/bin/bash", str(LAUNCHER), "relay", "artifacts", "--json"],
                              capture_output=True, text=True, encoding="utf-8", timeout=240, check=False)
        if done.returncode not in (0, 1):
            raise RuntimeError(f"relay artifacts exited with {done.returncode}")
        report = json.loads(done.stdout)
        roots, errors = report["roots"], report["errors"]
        if not isinstance(roots, list) or not isinstance(errors, list):
            raise ValueError("relay artifacts did not return roots and errors lists")
        lines = []
        for row in roots:
            if not row["problem"]:
                continue  # The report also lists healthy roots retained until seal.
            problem = " ".join(row["problem"].split())
            line = f"Relay artifact root: {row['root']} · program {row['program']} · {problem}"
            if row.get("bytes") is not None:
                line += f" · {row['bytes']:,} bytes"
            lines.append(line)
        if errors:
            lines.append("Relay artifact report incomplete: " + "; ".join(" ".join(str(e).split()) for e in errors))
        if done.returncode and not lines:
            raise RuntimeError("relay artifacts exited with 1 without reported problems")
        return lines
    except Exception as error:  # Only this independent report fails; size measurement still runs.
        return [f"Relay artifact report failed: {type(error).__name__}: {' '.join(str(error).split())}"]


def failure(folder, notices, now, error, *, extra_lines=()):
    """Keep the last budget reading and new relay findings; suppress unchanged size-failure spam."""
    path = folder / "status.json"
    try:
        old = read_json(path)
    except (OSError, ValueError):
        old = {}
    detail = f"{type(error).__name__}: {error}"
    base = old.get("budget_line", "Workflowy: size not measured yet against the 50 MB budget")
    write_json(path, {**old, "budget_line": base, "line": base + f" · size check failed: {detail}",
                      "error": detail, "checked_at": stamp(now)})
    print(f"Workflowy size check failed: {detail}", file=sys.stderr, flush=True)
    if detail != old.get("error") or extra_lines:
        text = (f"Workflowy size check failed at {stamp(now)}: {detail}\n{base}\n"
                "No new growth measurement is available. The archive job continues unchanged. "
                "No acknowledgement is needed.")
        if extra_lines:
            text += "\n" + "\n".join(extra_lines)
        return retain_notice(notices, now.date().isoformat(), text, path)
    return None


# @beacon[
#   id=oc-wfsize@run_nightly,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Measure the text cache and compare against one named previous-night base, keeping it on same-day reruns. Retain thirty nights and publish the base total additions removals net and explicit rebaseline in reports and status; a missing unreadable or reset state starts a labelled baseline. Relay findings still share the one retained notice, delivered through the shared Mail commit, and no size failure stops the archive run.,
# ]
def run_nightly(folder, notices, now, *, runtime=None, deliver=None):
    """Publish an auditable nightly comparison and isolate relay and size failures from archiving."""
    path = None
    relay_lines = None
    try:
        saved = folder / "state.json.gz"
        reason = None
        try:
            previous = read_json(saved) if saved.exists() else None
        except (OSError, ValueError, EOFError) as error:
            previous = None
            reason = f"saved comparison state is unreadable ({type(error).__name__})"
        prior_reports = sorted((folder / "reports").glob("????-??-??.json"))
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
        current = measure(runtime)
        report, state = compare(current, previous, now, rebaseline_reason=reason)
        relay_lines = relay_artifact_lines()
        if relay_lines:
            report["relay_artifacts"] = relay_lines
        day = now.date().isoformat()
        report_path = folder / "reports" / f"{day}.json"
        write_json(report_path, report)
        if report["alerts"] or relay_lines:
            path = retain_notice(notices, day, report_text(report, report_path), report_path)
        write_json(folder / "nights" / f"{day}.json.gz", state["measurement"])
        write_json(saved, state)
        line = budget_line(report)
        comparison = {k: report[k] for k in ("base", "baseline", "rebaseline", "rebaseline_reason", "since",
                                             "added_bytes", "removed_bytes", "net_bytes")}
        write_json(folder / "status.json", {**comparison, "line": line, "budget_line": line, "checked_at": stamp(now),
                                          "snapshot_timestamp": report["snapshot_timestamp"],
                                          "epoch_number": report["epoch_number"], "text_bytes": report["text_bytes"],
                                          "node_count": report["node_count"], "report": str(report_path)})
        print(line, flush=True)
        prune(folder, notices, now.date())
    except Exception as error:  # Isolated reporting; never the archive's result or its critical path.
        try:
            if relay_lines is None:
                relay_lines = relay_artifact_lines()
            path = failure(folder, notices, now, error, extra_lines=relay_lines)
        except Exception as failed:
            print(f"Workflowy size failure report could not be stored: {failed}", file=sys.stderr, flush=True)
    if path is not None and deliver is not None:
        try:
            deliver(path)
        except Exception as error:
            print(f"Workflowy size notice remains pending at {path}: {error}", file=sys.stderr, flush=True)
    return 0


# @beacon[
#   id=oc-wfsize@status,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Read the small stored nightly result including its named base total additions removals net and rebaseline marker, never the daemon cache. An absent or unreadable result is unknown and an overdue run is named beside its last observed budget reading.,
# ]
def status(folder=None, now=None):
    folder, now = folder or state_dir(), now or datetime.now(UTC)
    try:
        result = read_json(folder / "status.json")
        line = result["line"]
        if (now - at(result["checked_at"])).total_seconds() > 36 * 3600:
            line += f" · nightly size check overdue (last run {result['checked_at']})"
        return {**result, "line": line}
    except (OSError, ValueError, KeyError, TypeError):
        return {"line": "Workflowy: size not measured yet against the 50 MB budget (nightly size result unavailable)"}


def deliver_notice(path):
    """Only the one shared archive Mail commit sends; a failed commit leaves the notice pending for the next tick."""
    import oc_archive_schedule
    code = oc_archive_schedule.commit_notice_to_mail(Path(path))
    if code:
        print(f"Workflowy size notice is waiting for the next Manager: {path}", file=sys.stderr)
    return code


def dry_run_text(current, report, *, show_all=False):
    """Compact human/agent summary of a dry-run cache measurement."""
    from oc_common import cap_list

    lines = [
        budget_line(report),
        (f"Nodes: {report['node_count']:,} total · {report['nodes_at_least_100_kib']} ≥ 100 KiB · "
         f"{report['nodes_at_least_256_kib']} ≥ 256 KiB · cache {report['cache_file_bytes'] / MB:.1f} MB "
         f"(epoch {report['epoch_number']})"),
    ]
    all_programs = sorted(current["programs"].values(), key=lambda r: (-r["bytes"], r["id"]))
    shown_progs, prog_cap = cap_list(all_programs, None if show_all else 15, flag="--all", noun="programs")
    if shown_progs:
        lines.append(f"\nLargest programs ({len(shown_progs)} of {len(all_programs)}):")
        for r in shown_progs:
            lines.append(f"  {r['bytes'] / MB:6.1f} MB · {r['nodes']:5d} nodes · {r['handle']} {r['title'][:70]}")
        if prog_cap:
            lines.append("  " + prog_cap)

    all_nodes = sorted(current["identities"].values(), key=lambda r: (-r["bytes"], r["id"]))
    large_nodes = [r for r in all_nodes if r["bytes"] >= NODE_STEP] or all_nodes[:10]
    shown_nodes, node_cap = cap_list(large_nodes if show_all else all_nodes, None if show_all else 10,
                                     flag="--all", noun="nodes")
    if shown_nodes:
        lines.append(f"\nLargest nodes (top {len(shown_nodes)}):")
        for r in shown_nodes:
            prog = r.get("program") or "outside"
            lines.append(f"  {r['bytes'] / KIB:7.1f} KiB · {r['handle']} {r['title'][:60]} · {prog}")
        if not show_all and len(large_nodes) > len(shown_nodes):
            from oc_common import cap_line
            if cap := cap_line(len(large_nodes) - len(shown_nodes), flag="--all", noun="nodes ≥ 100 KiB"):
                lines.append("  " + cap)
        elif node_cap and show_all:
            lines.append("  " + node_cap)

    all_sessions = sorted(current["manager_sessions"], key=lambda r: (-r["bytes"], r["id"]))
    shown_sess, sess_cap = cap_list(all_sessions, None if show_all else 5, flag="--all",
                                    noun="Manager Session blocks")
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
#   comment=oc.sh wfsize defaults to a concise text dry-run measurement (budget line, node counts, top 15 programs, top 10 nodes, top 5 Manager Session blocks capped via oc_common.cap_list; --all expands; --json emits the full dry-run JSON schema; --output writes that JSON file). The archive's scheduled child alone updates local state and delivers through the existing notice route.,
# ]
def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="write the dry-run JSON report here, not to live state")
    parser.add_argument("--runtime", type=Path, help="read a synthetic or explicitly named daemon runtime")
    parser.add_argument("--all", action="store_true", help="expand all programs, ≥100 KiB nodes, and Manager Session blocks")
    parser.add_argument("--json", action="store_true", help="print the full dry-run measurement as JSON")
    parser.add_argument("--scheduled", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--notice-folder", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.scheduled:
        from oc_archive_schedule import schedule_dir
        return run_nightly(state_dir(), args.notice_folder or schedule_dir(), datetime.now(UTC),
                           runtime=args.runtime, deliver=deliver_notice)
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
