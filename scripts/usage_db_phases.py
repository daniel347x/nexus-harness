"""Stamp each usage-ledger call with its job phase and its own activity.

Phase is forward-only inside a job segment: the latest boundary already crossed,
never what the call itself did. Activity is that call. A follow-up job is its own
segment. The role is the ledger's sessions.seat_role. Boundaries and categories
come from oc_telemetry; this module does not classify a tool a second way.

A boundary that cannot be determined is absent. The call then stays in the last
phase that was determined, or NULL when the role has no phase reading or the
session cannot be read. Nothing here guesses a phase.
"""
from __future__ import annotations

import sqlite3
import time

from oc_telemetry import HOST_DB, OC_DB, Inventory, analyze_session, load_steps, norm_handle, own_steps, segment_bounds

ACTIVITY = {
    "src-read": "source read", "src-read?": "source read", "src-read-unknown": "source read?",
    "src-edit": "edit", "src-edit?": "edit", "doc-read": "doc read", "wf-read": "workflowy read",
    "ctx": "context", "wf-work": "workflowy write", "test": "test", "probe": "probe",
    "scratch": "scratch", "delegate": "helper", "helper-read": "helper", "report": "report writing",
    "other": "other",
}
CONTENT_READ = {"src-read", "src-read?", "doc-read", "wf-read"}
NON_REPORT_WRITE = {"src-edit", "src-edit?", "wf-work"}
PHASE_NAMES = {
    "implementer": {1: "loading", 2: "recon", 3: "implementation", 4: "finalization"},
    "auditor": {1: "loading", 2: "reading the target", 3: "judging", 4: "verdict"},
    "recon": {1: "loading", 2: "reading", 3: "writing", 4: "report"},
    "author": {1: "loading", 2: "reading", 3: "writing", 4: "report"},
}
SHARE_CAP = 40


def family_of(seat_role):
    """The phase reading for a ledger role, or None when that role gets activity only."""
    role = (seat_role or "").strip().lower()
    if role == "implementer":
        return "implementer"
    if role in ("adjudicator", "adjudicator / verdict") or "auditor" in role:
        return "auditor"
    if role == "recon":
        return "recon"
    if role in ("spec author", "prompt author"):
        return "author"
    return None


def activity_of(items):
    """One plain activity for a round trip: the largest tool by input plus output, else prose."""
    if not items:
        return "prose"
    best = max(items, key=lambda item: (item["weight"], item["cat"]))
    return ACTIVITY.get(best["cat"], "other")


def phase_at(idx, cuts):
    """The highest phase whose boundary is already at or before this message. A later lower boundary never pulls it back."""
    found = None
    for cut, number in cuts:
        if idx >= cut and (found is None or number > found):
            found = number
    return found


def implementer_cuts(boundaries):
    """Telemetry's own boundaries. An absent boundary is not invented; the call stays in the phase before it."""
    cuts = [(-1, 1)]
    for number, key in ((2, "first_source_read"), (3, "first_edit"), (4, "first_report_write")):
        point = (boundaries or {}).get(key) or {}
        if point.get("idx") is not None:
            cuts.append((point["idx"], number))
    return cuts


def reading_cuts(placed):
    """Auditor, RECON and author cuts from the same categories.

    Phase 2 starts at the first source, doc or Workflowy read that is not the worker's own socket.
    A read of that socket is the assignment, so it stays in loading. An opaque command is not a read
    boundary. Phase 3 starts at the first non-report write. Phase 4 starts at the first report after
    that write, or at the first report when the job has no other write.
    """
    reads = [item for item in placed if item["cat"] in CONTENT_READ and not (item["cat"] == "wf-read" and item.get("own"))]
    writes = [item for item in placed if item["cat"] in NON_REPORT_WRITE]
    reports = [item for item in placed if item["cat"] == "report"]
    cuts = [(-1, 1)]
    if reads:
        cuts.append((reads[0]["idx"], 2))
    if writes:
        cuts.append((writes[0]["idx"], 3))
        later = next((item["idx"] for item in reports if item["idx"] > writes[-1]["idx"]), None)
        if later is not None:
            cuts.append((later, 4))
    elif reports:
        cuts.append((reports[0]["idx"], 4))
    return cuts


def group_key(row):
    socket = (row["socket"] or "").strip()
    if socket.startswith("[ap:") or (len(socket) >= 8 and all(c in "0123456789abcdefABCDEF-" for c in socket)):
        return "socket:" + norm_handle(socket)
    return "session:" + row["id"]


def _session_dict(inv, row):
    if row["backend"] not in ("opencode", "claude") or "/agent-" in row["id"]:
        return None
    found = inv.get(row["id"])
    if found is None and row["backend"] == "opencode":
        found = {"sid": row["id"], "backend": "opencode", "title": row["title"] or "",
                 "agent": row["agent"] or "", "created": 0}
    if found is None:
        return None
    found = dict(found)
    if row["socket"] and not found.get("socket"):
        found["socket"] = row["socket"]
    found["seat_role"] = row["seat_role"]
    return found


def _unavailable(row):
    if "/agent-" in row["id"]:
        return "native subagent transcript is sidechain; not classified"
    if row["backend"] not in ("opencode", "claude"):
        return "no session transcript for this source"
    return None


def _stamp_loaded(db, session, steps, shared):
    """Stamp one loaded session from telemetry's segments. Unmatched calls are left as they are."""
    sid = session["sid"]
    family = family_of(session.get("seat_role"))
    names = PHASE_NAMES.get(family)
    owned = own_steps(session, steps)
    analysis = analyze_session(session, steps, shared)
    bounds = segment_bounds(owned)
    if len(bounds) != len(analysis["segments"]):
        return 0
    by_id = {}
    for segment, (start, end) in zip(analysis["segments"], bounds):
        cuts = None
        if family == "implementer":
            cuts = implementer_cuts(segment["boundaries"])
        elif family:
            cuts = reading_cuts(segment["placed"])
        tools = {}
        for item in segment["placed"]:
            tools.setdefault(item.get("id"), []).append(item)
        segment_id = f"{sid}#{segment['index']}"
        for step in owned[start:end]:
            if step.get("k") != "assistant" or not step.get("id"):
                continue
            number = phase_at(step["i"], cuts) if cuts else None
            by_id[step["id"]] = (names[number] if number else None, number,
                                 activity_of(tools.get(step["id"])), segment_id)
    if not by_id:
        return 0
    prefix = "claude:" if session.get("backend") == "claude" else "opencode:"
    current = {row[0]: tuple(row[1:]) for row in db.execute(
        "SELECT id, phase, phase_n, activity, segment_id FROM calls WHERE session_id=?", (sid,))}
    updates = [(*stamp, prefix + str(message_id)) for message_id, stamp in by_id.items()
               if prefix + str(message_id) in current and current[prefix + str(message_id)] != stamp]
    if updates:
        db.executemany("UPDATE calls SET phase=?, phase_n=?, activity=?, segment_id=? WHERE id=?", updates)
    return len(updates)


def _groups(rows, wanted):
    by_id = {row["id"]: row for row in rows}
    wanted_keys = {group_key(by_id[sid]) for sid in wanted if sid in by_id}
    groups = {}
    for row in rows:
        key = group_key(row)
        if row["id"] in wanted or key in wanted_keys:
            groups.setdefault(key, []).append(row)
    for key, members in list(groups.items()):
        if len(members) > SHARE_CAP:
            for row in members:
                if row["id"] in wanted:
                    groups.setdefault("session:" + row["id"], [row])
            del groups[key]
    return groups


# @beacon[
#   id=usage-db-phases@stamp_phases,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Stamps phase and activity on ledger calls by reusing telemetry's classifier; phase is the latest boundary crossed in the job segment, activity is the call, and an unreadable session stays NULL.,
# ]
def stamp_phases(db, since=None, until=None, opencode_db=None, host_db=None, progress=None):
    """Stamp calls in the window (both bounds optional: all loaded calls). Quiet. Does not guess."""
    started = time.time()
    where, params = [], []
    if since is not None:
        where.append("timestamp>=?")
        params.append(since)
    if until is not None:
        where.append("timestamp<?")
        params.append(until)
    sql = "SELECT DISTINCT session_id FROM calls" + (" WHERE " + " AND ".join(where) if where else "")
    wanted = {row[0] for row in db.execute(sql, params)}
    rows = [dict(row) for row in db.execute(
        "SELECT id, backend, seat_role, socket, title, agent, first_call FROM sessions "
        "WHERE id IN (SELECT DISTINCT session_id FROM calls)")]
    groups = _groups(rows, wanted)
    inv = Inventory(opencode_db or OC_DB, host_db or HOST_DB)
    receipt = {"sessions": 0, "stamped": 0, "unavailable": 0, "calls_updated": 0, "reasons": {}}
    ordered = sorted(groups.items(), key=lambda item: min((row["first_call"] or 0) for row in item[1]))
    try:
        for number, (_key, members) in enumerate(ordered, 1):
            if progress and number % 100 == 0:
                progress(number, len(ordered))
            members.sort(key=lambda row: ((row["first_call"] or 0), row["id"]))
            shared = {"own": set(), "helpers": set(), "titles": {}}
            for row in members:
                if row["id"] not in wanted and len(members) == 1:
                    continue
                reason = _unavailable(row)
                session = None if reason else _session_dict(inv, row)
                if session is None and not reason:
                    reason = "session not in local records"
                if reason:
                    if row["id"] in wanted:
                        receipt["sessions"] += 1
                        receipt["unavailable"] += 1
                        receipt["reasons"][reason] = receipt["reasons"].get(reason, 0) + 1
                    continue
                try:
                    steps, _how = load_steps(inv, session, True)
                except (RuntimeError, OSError, sqlite3.Error) as error:
                    if row["id"] in wanted:
                        receipt["sessions"] += 1
                        receipt["unavailable"] += 1
                        text = str(error)[:160]
                        receipt["reasons"][text] = receipt["reasons"].get(text, 0) + 1
                    continue
                if row["id"] in wanted:
                    receipt["sessions"] += 1
                    receipt["calls_updated"] += _stamp_loaded(db, session, steps, shared)
                    receipt["stamped"] += 1
                else:
                    analyze_session(session, steps, shared)
            if number % 25 == 0:
                db.commit()
    finally:
        if inv.con is not None:
            inv.con.close()
    db.commit()
    receipt["seconds"] = round(time.time() - started, 1)
    return receipt
