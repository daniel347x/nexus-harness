"""Stamp each usage-ledger call with its job phase and its own activity.

Phase is forward-only inside a job segment: the latest boundary already crossed,
never what the call itself did. Activity is that call. A follow-up job is its own
segment. Implementer eligibility uses the launch stamp when present, otherwise
the legacy role. The boundaries and categories come from oc_telemetry.

A boundary that cannot be determined is absent. The call then stays in the last
phase that was determined, or NULL when the role has no phase reading or the
session cannot be read. Nothing here guesses a phase.
"""
from __future__ import annotations

import re
import sqlite3
import time

from oc_stamp import ROWS
from oc_telemetry import HOST_DB, OC_DB, Inventory, analyze_session, classify, load_steps, norm_handle, own_steps, segment_bounds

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
    "conductor": {1: "loading", 2: "active", 3: "wrap-up", 4: "post-handoff"},
}
NOTE_EDITS = {"edit", "append_note", "prepend_note"}
CONDUCTOR_VERBS = {
    "edit", "etch", "append_note", "prepend_note", "move", "complete", "uncomplete", "delete",
    "update_emoji", "prepend_emoji", "append_emoji", "point.capture", "point.extract",
    "point.assign_id", "point.remove_id", "point.promote", "point.touch", "dock.create",
    "dock.update", "dock.promote", "dock.demote", "add", "remove", "rename", "batch",
    "purge.apply", "tags.ensure", "tags.remove", "sync_node", "fix", "map.refresh",
    "create", "update", "merge.persist",
}
LAUNCH_RX = re.compile(r"oc_seat\.sh\s+(?:quick|dispatch|fork|resume)\b|oc_self_resume\.sh|oc_map_refresh\.sh|oc\.sh\s+(?:launch|quick|seal)\b")
MESSAGE_RX = re.compile(r"oc\.sh\s+(?:steer|ask)\b")
GIT_RX = re.compile(r"\bgit\b.*\b(?:commit|push|merge|rebase|cherry-pick)\b")
DRY_RX = re.compile(r"(?:^|\s)--(?:help|dry-run)\b")
# The closing commands that start a Conductor's wrap-up: the legacy self-resume wrapper, and the hand-over that
# replaces it, whether invoked through the generic launcher or its own CLI.
CLOSING_RX = re.compile(r"oc_self_resume\.sh|oc\.sh\s+handoff\b|oc_handoff\.py\b")
REPORT = "[ap:USCX03]"
SHARE_CAP = 40


def family_of(seat_role, stamp_row=None, stamp_v=None):
    """Implementer is decided by the launch row when stamped; other families retain their legacy rule."""
    if stamp_row in ROWS and stamp_row.split(".", 1)[0] == "IMPL":
        return "implementer"
    role = (seat_role or "").strip().lower()
    if role == "implementer":
        return "implementer" if stamp_v is None and stamp_row is None else None
    if role == "conductor":
        return "conductor"
    if role in ("adjudicator", "adjudicator / verdict") or "auditor" in role:
        return "auditor"
    if role in ("recon", "pre-pass / base"):
        return "recon"  # a pre-pass is a reading job: loading, reading, its Result
    if role in ("spec author", "prompt author", "pre-pass fork"):
        return "author"  # a pre-pass fork writes from inherited reading (prompt, spec, consolidation)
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


def _same_root(handle, program_root):
    left, right = norm_handle(handle), norm_handle(program_root)
    if not left or not right:
        return False
    if left == right:
        return True
    hexes = set("0123456789abcdef-")
    return len(left) >= 8 and len(right) >= 8 and left[:8].lower() == right[:8].lower() \
        and set((left + right).lower()) <= hexes


def _shell_act(command):
    if not command or DRY_RX.search(command):
        return None
    if LAUNCH_RX.search(command):
        return "launch"
    if MESSAGE_RX.search(command):
        return "message"
    if GIT_RX.search(command):
        return "repository write"
    return None


def _workflowy_act(call, program_root):
    if not str(call.get("tool") or "").startswith("wf.") or call.get("verb") not in CONDUCTOR_VERBS:
        return False
    if call.get("verb") in NOTE_EDITS and _same_root((call.get("h") or {}).get("node_handle"), program_root):
        return False
    return True


def _reads_report(call):
    if not str(call.get("tool") or "").startswith("wf.") or call.get("verb") in CONDUCTOR_VERBS:
        return False
    blob = " ".join(str(v) for v in (call.get("h") or {}).values()) + " " + str(call.get("spec") or "")
    return REPORT in blob or "USCX03" in blob


def _self_resume(call):
    """True for a non-dry-run closing command: `oc_self_resume.sh`, `oc.sh handoff` or direct `oc_handoff.py`."""
    command = call.get("cmd") or ""
    return bool(CLOSING_RX.search(command)) and not DRY_RX.search(command)


# @beacon[
#   id=usage-db-phases@conductor_phases,
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Places a Conductor's four forward-only phases from the first ACT, the Conductor Report or the self-resume/hand-over closing command, and the end of that turn; an absent ACT falls back to the first end-of-turn or leaves the session loading.,
# ]
def conductor_phases(calls, program_root):
    """(phase_n per call, flag, loaded_context, act_kind). calls are timestamp order, each with tools and context.

    Loading ends at the first ACT, and that call is active. Wrap-up starts at the first later report read, report
    capture or closing command (`oc_self_resume.sh`, `oc.sh handoff`, `oc_handoff.py`). Post-handoff starts after the
    end-of-turn of that closing command, or of the report capture when there is no closing command. No ACT and no
    end-of-turn leaves every call loading and flags loading_unfinished.
    """
    act_at = act_kind = None
    for index, call in enumerate(calls):
        if any(_workflowy_act(tool, program_root) for tool in call["tools"]):
            act_at, act_kind = index, "workflowy write"
            break
        kind = next((found for tool in call["tools"] if (found := _shell_act(tool.get("cmd") or ""))), None)
        if kind:
            act_at, act_kind = index, kind
            break
    if act_at is None:
        for index, call in enumerate(calls):
            if call.get("known") and not call["tools"]:
                act_at, act_kind = index, "end-of-turn"
                break
    if act_at is None:
        return [1] * len(calls), "loading_unfinished", None, None
    wrap_at = resume_at = report_at = None
    for index, call in enumerate(calls):
        if index < act_at:
            continue
        resumed = any(_self_resume(tool) for tool in call["tools"])
        captured = any(tool.get("report_capture") for tool in call["tools"])
        if resumed and resume_at is None:
            resume_at = index
        if captured and report_at is None:
            report_at = index
        if wrap_at is None and (resumed or captured or any(_reads_report(tool) for tool in call["tools"])):
            wrap_at = index
    post_at = None
    marker = resume_at if resume_at is not None else report_at
    if marker is not None:
        for index, call in enumerate(calls):
            if index >= marker and call.get("known") and not call["tools"]:
                post_at = index + 1
                break
    numbers = []
    for index, _call in enumerate(calls):
        if post_at is not None and index >= post_at:
            numbers.append(4)
        elif wrap_at is not None and index >= wrap_at:
            numbers.append(3)
        elif index >= act_at:
            numbers.append(2)
        else:
            numbers.append(1)
    return numbers, None, calls[act_at].get("context"), act_kind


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
    found["stamp_v"] = row["stamp_v"]
    found["stamp_row"] = row["stamp_row"]
    found["program_root"] = row["program_root"] if "program_root" in row.keys() else None
    return found


def _unavailable(row):
    if "/agent-" in row["id"]:
        return "native subagent transcript is sidechain; not classified"
    if row["backend"] not in ("opencode", "claude"):
        return "no session transcript for this source"
    return None


def _write_stamps(db, sid, by_call):
    current = {row[0]: tuple(row[1:]) for row in db.execute(
        "SELECT id, phase, phase_n, activity, segment_id FROM calls WHERE session_id=?", (sid,))}
    updates = [(*stamp, call_id) for call_id, stamp in by_call.items() if call_id in current and current[call_id] != stamp]
    if updates:
        db.executemany("UPDATE calls SET phase=?, phase_n=?, activity=?, segment_id=? WHERE id=?", updates)
    return len(updates)


def _stamp_conductor(db, session, steps, shared):
    """One Conductor sequence, timestamp order, not telemetry's implementer boundaries."""
    sid = session["sid"]
    analyze_session(session, steps, shared)
    activity = {}
    prefix = "claude:" if session.get("backend") == "claude" else "opencode:"
    known = {}
    for step in steps:
        if step.get("k") != "assistant" or not step.get("id"):
            continue
        message_id = str(step["id"])
        known[message_id] = step.get("calls") or []
        if not step.get("calls"):
            activity[message_id] = "prose"
    ctx = {"socket": norm_handle(session.get("socket") or ""), "own": set(), "helpers": set(), "titles": {}}
    if ctx["socket"]:
        ctx["own"].add(ctx["socket"])
    for step in steps:
        if step.get("k") != "assistant" or not step.get("id") or not step.get("calls"):
            continue
        items = []
        for call in step["calls"]:
            cat, _note = classify(call, ctx)
            items.append({"cat": cat, "weight": (call.get("out_len") or 0) + (call.get("in_len") or 0)})
        activity[str(step["id"])] = activity_of(items)
    rows = db.execute("SELECT id, timestamp, context_tokens FROM calls WHERE session_id=? ORDER BY timestamp, id", (sid,))
    ordered = []
    for row in rows:
        message_id = row["id"][len(prefix):] if row["id"].startswith(prefix) else ""
        ordered.append({"id": row["id"], "context": row["context_tokens"], "mid": message_id,
                        "tools": known.get(message_id, []), "known": message_id in known})
    numbers, flag, loaded, kind = conductor_phases(ordered, session.get("program_root"))
    names = PHASE_NAMES["conductor"]
    by_call = {}
    for call, number in zip(ordered, numbers):
        by_call[call["id"]] = (names[number], number, activity.get(call["mid"]) if call["known"] else None, f"{sid}#0")
    db.execute("UPDATE sessions SET loaded_context=?, act_kind=?, phase_flag=? WHERE id=?", (loaded, kind, flag, sid))
    return _write_stamps(db, sid, by_call)


def worker_stamps(session, steps, shared, family):
    """Project one worker history to exact ledger call IDs, without writing."""
    sid = session["sid"]
    prefix = "claude:" if session.get("backend") == "claude" else "opencode:"
    names = PHASE_NAMES.get(family)
    owned = own_steps(session, steps)
    analysis = analyze_session(session, steps, shared)
    bounds = segment_bounds(owned)
    if len(bounds) != len(analysis["segments"]):
        return {}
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
            by_id[prefix + str(step["id"])] = (names[number] if number else None, number,
                                              activity_of(tools.get(step["id"])), segment_id)
    return by_id


def _stamp_loaded(db, session, steps, shared):
    """Stamp one loaded session from telemetry's segments. Unmatched calls are left as they are."""
    family = family_of(session.get("seat_role"), session.get("stamp_row"), session.get("stamp_v"))
    if family == "conductor":
        return _stamp_conductor(db, session, steps, shared)
    stamps = worker_stamps(session, steps, shared, family)
    return _write_stamps(db, session["sid"], stamps) if stamps else 0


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
#   slice_labels=opc-basic,opc-usage-store,
#   kind=ast,
#   comment=Stamps phase and activity from telemetry's classifier, including worktrees and implementers identified by launch row. Conductor phases use the first ACT; unreadable history is left alone.,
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
        "SELECT id, backend, seat_role, stamp_v, stamp_row, socket, title, agent, first_call, program_root FROM sessions "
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
                except (RuntimeError, OSError, sqlite3.Error, UnicodeError, ValueError) as error:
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
