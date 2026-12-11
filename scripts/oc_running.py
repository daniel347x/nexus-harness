"""Lightweight, read-only boom inventory. No messages, reports, renders, or persistent cache.

Ownership is evidence, not a directory heuristic. Unknowns and unverified title candidates
remain visible; root enrichment is optional, size/count/time bounded, and never supplies status.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

from oc_client import OPENCODE_BASE, model_ref_str, oc_get, oc_list
from session_kinds import has_trait

ROOT_LIMIT = 4
ROOT_BYTES = 16 * 1024
ROOT_TOTAL_BYTES = 48 * 1024
WORKFLOWY_SECONDS = 2.5
VERIFY_PROCESS_SECONDS = 3.5
ACTIVE_SECONDS = 30         # the active list: a loaded OpenCode answers slowly (6-7 s seen), not never; UNKNOWN past this
INVENTORY_SECONDS = 30      # the API session listing's deadline when OpenCode's database cannot be read
# The ownership ladder lives in Meta's rules (spec [ap:VXED27] §5 M1) and its callers import it from there (M1a); its
# helpers are re-exported here until their callers move.
from engine.meta.rules import MANAGER_AGENTS, Owner, brief, metadata, program_handle  # noqa: E402,F401

# Compatibility re-exports retained only for out-of-scope legacy callers (oc_managers.py, oc_kimi_seats.py);
# Meta's own ownership ladder no longer parses session titles.
CONDUCTOR_RE = re.compile(r"^\s*\[ap:([A-Z0-9]+)\]-(\d+)\b(?!\s*[▸>])")
SEAT_RE = re.compile(r"^\s*\[ap:([A-Z0-9]+)\]-(\d+)\s*[▸>]\s*(.+)$")

# @beacon[
#   id=oc-running@is_manager_session,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The one mutation-authority Manager test: a root session running an actual Manager agent, with no seat/worker/helper/conductor/warm/quick/program/fork ownership stamp in its metadata (metadata may be null); a title or folder never grants it. Display ownership in RunningOwners stays separate.,
# ]
def is_manager_session(session) -> bool:
    """A genuine Manager conversation: a root session whose actual agent is in MANAGER_AGENTS and whose metadata
    carries no worker/seat/helper/conductor/warm/quick/program/fork ownership stamp.

    Metadata may be null, and `kind: manager` is allowed. The title and the working folder are never evidence: a
    `Manager-Session-NNN` name or a manager-sessions directory alone is not a Manager. RunningOwners' title-based
    display inference is deliberately not this test — this one is the classifier for mutation authority."""
    if not isinstance(session, dict) or session.get("parentID"):
        return False
    if session.get("agent") not in MANAGER_AGENTS:
        return False
    raw = session.get("metadata")
    if raw is not None and not isinstance(raw, dict):
        return False
    md = raw or {}
    if md.get("kind") not in (None, "", "manager"):
        return False
    return not any(md.get(key) for key in (
        "quick", "program", "socket", "parent_seat", "seat_base", "warm_sid", "fork", "forked_from",
        "conductor_sid", "conductor", "conductor_n", "seat_role"))


def _tenure_row(item: dict) -> dict:
    """One tenure in the shape the registry-shaped readers consume: Room's projection plus report, execution and
    the legacy opencode_session_id an older reader matches an OpenCode base session by."""
    row = dict(item)
    row["report"] = item.get("report_ap")
    session = item.get("session")
    row["execution"] = {"backend": item.get("backend"), "id": session,
                        "model": item.get("model"), "variant": item.get("variant")}
    row["opencode_session_id"] = session if str(session or "").lower().startswith("ses_") else None
    return row


def _room_tenures(program: str) -> list[dict]:
    """Every tenure of one program, newest first, drained fail-closed through oc_common.all_tenures."""
    from engine.room import Room
    from oc_common import all_tenures
    room = Room.open()
    try:
        return [_tenure_row(item) for item in all_tenures(room, program, index_only=True)]
    finally:
        room.store.close()


# @beacon[
#   id=oc-running@read_running_roots,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Optional bounded root identity enrichment for active ownership candidates only: the root's own program_interface mapping is the identity gate (an empty sessions mirror still passes) and every tenure of the program is drained from Room.tenures into registry_rows/registry; no reports, socket reads or renders.,
# ]
async def read_running_roots(handles):
    from oc_view import Workflowy, extract_yaml_block

    facts = {}
    notes = []
    degraded = set()

    async def read():
        total = 0
        async with Workflowy() as wf:
            for handle in handles[:ROOT_LIMIT]:
                try:
                    header = await wf.call("node", "read", {"node_handle": handle, "size_only": True})
                    size = re.search(r"(\d+) bytes", header)
                    if not size or int(size[1]) > ROOT_BYTES or total + int(size[1]) > ROOT_TOTAL_BYTES:
                        notes.append("some program roots exceed the lightweight read budget")
                        continue
                    total += int(size[1])
                    text = await wf.call("node", "read", {"node_handle": handle, "max_lines": 120})
                    # Never parse a clamped/changed/oversized note as a complete registry.
                    if len(text.encode("utf-8")) > ROOT_BYTES + 1024 or "[note:" in text or text.startswith("⚠"):
                        continue
                    block = extract_yaml_block(text, "program_interface")
                    iface = (block if isinstance(block, dict) else {}).get("program_interface")
                    if not isinstance(iface, dict):
                        continue
                    policy = (extract_yaml_block(text, "policy") or {}).get("policy")
                    name = header.splitlines()[0]
                    name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
                    name = re.sub(r"^\[ap:[^\]]*\]\s*", "", name)
                    name = re.sub(r"(?:\s+#[^\s#]+)+\s*$", "", name)
                    ap = re.search(r"\[ap:[A-Z0-9]+\]", header.splitlines()[0], re.I)
                    canonical = program_handle(ap[0]) if ap else handle
                    try:
                        rows = _room_tenures(canonical)
                    except Exception:  # noqa: BLE001 — unreadable tenure rows are said, never a guessed registry
                        rows = []
                        degraded.add("the tenure rows of some program roots could not be read")
                    facts[handle] = {"validated": True, "name": name,
                                     "canonical": canonical,
                                     "quick": isinstance(policy, dict) and policy.get("profile") == "quick",
                                     "registry_rows": rows,
                                     "registry": [row["session"] for row in rows if row.get("session")]}
                except Exception:
                    notes.append("some program roots could not be verified")

    if degraded:
        notes.extend(sorted(degraded))
    if len(handles) > ROOT_LIMIT:
        notes.append(f"program verification capped at {ROOT_LIMIT} roots")
    if handles:
        try:
            await asyncio.wait_for(read(), timeout=WORKFLOWY_SECONDS)
        except Exception:
            notes.append("program verification unavailable/timed out; unverified labels retained")
    return facts, list(dict.fromkeys(notes))



async def verify_running_roots(handles):
    """Room's own running program roots: canonical name, kind and tenure sessions, read in-process.

    No subprocess, no Workflowy root read and no persistent cache: the running set is Room.programs(running=True),
    and each asked handle's projection is Room.program. An unreadable Room leaves the labels unverified, never
    guessed."""
    if not handles:
        return {}, []
    facts = {}
    try:
        from engine.room import Room
        room = Room.open()
        try:
            running, cursor = set(), None
            while True:
                answer = room.programs(running=True, limit=100, cursor=cursor)
                if answer.get("ok") is False or answer.get("error"):
                    raise RuntimeError((answer.get("error") or {}).get("message") or "programs unreadable")
                for row in answer.get("items") or ():
                    handle = row.get("program") if isinstance(row, dict) else None
                    if handle:
                        running.add(handle)
                if not answer.get("has_more") or not answer.get("next_cursor"):
                    break
                cursor = answer["next_cursor"]
            for handle in handles[:ROOT_LIMIT]:
                if handle not in running:
                    continue
                answer = room.program(handle, index_only=True)
                data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
                if not data:
                    continue
                facts[handle] = {"validated": True, "name": data.get("name") or "",
                                 "canonical": data.get("program") or handle,
                                 "quick": data.get("kind") == "quick",
                                 "registry_rows": [],
                                 "registry": [t["session"] for t in (data.get("tenures") or [])
                                              if isinstance(t, dict) and t.get("session")]}
        finally:
            room.store.close()
    except Exception:  # noqa: BLE001 — unverified labels stay visible, never a guess
        facts = {}
    notes = [f"program verification capped at {ROOT_LIMIT} roots"] if len(handles) > ROOT_LIMIT else []
    if not facts:
        notes.append("program verification unavailable/deadline exceeded; unverified labels retained")
    return facts, notes


def proxy_states():
    """One shared batch observation/retry read; unavailability remains explicit, never healthy-empty."""
    from oc_stream_status import read_status
    return read_status(timeout=1)


def short_ids(sids):
    from engine.meta.rules import backend_of
    sids = sorted(sids)
    result = {}
    for i, sid in enumerate(sids):
        # cc-<uuid>: the cc- and the uuid's first 8-hex segment, without its trailing dash.
        width = min(11 if backend_of(sid) == "claude" else 12, len(sid))
        neighbors = sids[max(0, i - 1):i] + sids[i + 1:i + 2]
        while width < len(sid) and any(other.startswith(sid[:width]) for other in neighbors):
            width += 1
        result[sid] = sid[:width]
    return result


def live_children(inventory, active_ids):
    """Direct parent/parent-seat links among active sessions only: the +N child/helper evidence, no walking."""
    children = {}
    for sid in active_ids:
        s = inventory.by_id.get(sid)
        if not isinstance(s, dict):
            continue
        for parent in {p for p in (s.get("parentID"), metadata(s).get("parent_seat")) if isinstance(p, str)}:
            if parent in active_ids and parent != sid:
                children.setdefault(parent, set()).add(sid)
    return children


# @beacon[
#   id=oc-running@session_role,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Shared lean-row and running-JSON role projection: registered fork traits win over inherited Conductor agents or bindings; preserve historical fork binding and root-agent rules plus existing holder and quick-worker precedence.,
# ]
def session_role(inventory, sid, session):
    """Project roles for lean rows and running JSON. Registered fork kinds win over inherited Conductor agents
    or bindings; legacy forks retain explicit binding precedence but never inherit a root Conductor agent.
    Other holder and quick-worker rules are unchanged. Managers render their own role in the JSON envelope."""
    owners = inventory.owners
    s = session if isinstance(session, dict) else {}
    md = metadata(s)
    if has_trait(md.get("kind"), "is_fork"):
        return md["kind"]
    root_conductor = s.get("agent") == "conductor" and not s.get("parentID") and md.get("kind") != "fork"
    role = "conductor" if sid in owners.bindings or root_conductor else md.get("kind") or ("worker" if s.get("parentID") else "session")
    if md.get("quick") and role in ("seat", "helper"):
        role = "quick-helper" if role == "helper" else "quick-worker"
    return role


def _lean_role_agent(role: str, agent: str | None) -> str:
    """Compact role/agent token: drops redundant conductor/conductor, ? agents, and quick-worker/quick-* doubling."""
    ag = str(agent or "").strip()
    if not ag or ag in ("?", role):
        return brief(role, 45)
    if role == "quick-worker" and ag.startswith("quick-"):
        return brief(ag, 45)
    return brief(f"{role}/{ag}", 45)


def _lean_title(entry, role: str, session: dict, *, single: bool = False) -> str | None:
    """Row title without repeating the parent Program/Quick job header already printed above it."""
    raw = str(session.get("title") or "").strip()
    if not raw:
        return "(session details unavailable)"
    if entry is not None and entry.key[0] == "program":
        prog = entry.key[1]
        if role == "conductor":
            match = re.match(rf"^{re.escape(prog)}-(\d+)\b", raw)
            if match:
                return f"-{int(match.group(1)):03d}"
        else:
            match = re.match(rf"^{re.escape(prog)}-(\d+)\s*[▸>]\s*(.*)$", raw)
            if match:
                tail = re.sub(r"^⚡\s*quick worker\s*·\s*", "", match.group(2).strip())
                return brief(f"-{int(match.group(1)):03d} ▸ {tail}" if tail else f"-{int(match.group(1)):03d}")
    if entry is not None and entry.key[0] == "job" and single:
        if brief(raw, 80).rstrip("…") in entry.label:
            return None
    return brief(raw)


def _lean_phase(phase: str | None, st: str) -> str:
    """Drop tautological busy prose ('accepted input awaiting its result; native turn running') on busy rows."""
    text = str(phase or "").strip()
    if not text:
        return ""
    if st in ("busy", "running") and text.startswith("claude: "):
        kept = [part.strip() for part in text[8:].split(";")
                if part.strip() and part.strip() not in (
                    "accepted input awaiting its result", "native turn running")]
        return ("claude: " + "; ".join(kept)) if kept else ""
    return text


def lean_row(inventory, sid, session, status, status_ok, ids, children, proxy=None, pool=None, *,
             entry=None, single: bool = False):
    """The shared running/recent row: sid · status · role/agent · model#variant · title + socket + active child/helper.

    Running passes the active API's own status values; recent passes oc_status, where absence is idle.
    `pool` (running only) is the row's account column beside the model, precomposed by the caller:
    a known pool name or `pool ?`; recent rows never carry one.
    From the supplied proxy batch a row adds at most a short live-backoff note and, for a session that is not
    idle, the one relay marker (oc_relay_marker); the exact relay list is `seat info SID --relay`. No history read.
    """
    s = session if isinstance(session, dict) else {}
    md = metadata(s)
    state = status.get(sid) if isinstance(status, dict) else None
    st = (state or "idle") if status_ok else "UNKNOWN"
    role = session_role(inventory, sid, s)
    model = s.get("model") or md.get("model")
    if not s.get("model") and isinstance(model, str) and "#" not in model and md.get("variant"):
        model += "#" + str(md["variant"])
    parts = [ids.get(sid, sid[:12]), brief(st, 20), _lean_role_agent(role, s.get("agent") or md.get("agent")),
             brief(model_ref_str(model), 70)]
    if pool:
        parts.append(brief(pool, 24))
    title = _lean_title(entry, role, s, single=single)
    if title is not None:
        parts.append(title)
    sock = md.get("socket")
    if sock:
        sock_s = brief(sock, 48)
        in_title = title is not None and sock_s in title
        in_job_head = single and entry is not None and entry.key[0] == "job" and sock_s in entry.label
        if not in_title and not in_job_head:
            parts.append("socket " + sock_s)
    if children.get(sid):
        parts.append(f"+{len(children[sid])} active child/helper")
    from engine.meta.rules import backend_of
    if backend_of(sid) == "opencode" and proxy is not None:
        from oc_relay_marker import backoff_note, relay_marker
        note = backoff_note(proxy, sid)
        marker = relay_marker(proxy, sid) if st not in ("idle", "idle?") else None
        parts.extend(text for text in (note, marker) if text)
    from oc_claude_view import phase_note
    pnote = _lean_phase(phase_note(s), st)
    if pnote:
        parts.append(brief(pnote, 100))
    problem = inventory.owners.owner(sid).problem
    if problem:
        parts.append("! " + brief(problem, 100))
    return "  " + " · ".join(parts)


# @beacon[
#   id=oc-running@render_lean_entry,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared lean running/recent rows, one line per session (deduped role/agent, parent program/job title, socket and routine busy phase note) with at most one relay marker from one proxy status batch; live sessions or newest conductor/lead plus two workers, never histories.,
# ]
def render_lean_entry(inventory, entry, status_ok, status, proxy=None, active_only=False, pools=None):
    """The entry's header followed by its session rows, shared by running and recent.

    active_only=True renders exactly the active SIDs in `status` (running, whose status values are the
    active API's own). Otherwise every live session in the entry is shown; when none is live, the
    newest/current conductor (or newest lead) plus the entry's newest up to two workers. Shared proxy
    observations use the supplied batch, with no history calls. `pools` (running only) maps sid → the
    row's pool column; recent passes none and renders exactly as before.
    """
    status = status if isinstance(status, dict) else {}
    ids = short_ids(set(inventory.by_id) | set(status))
    if active_only:
        active_ids = set(status)
        # Recent excludes parked warm material; a positively active warm execution must still be
        # retained in running, which omits only identified Manager conversations.
        chosen = sorted((s for sid, s in inventory.by_id.items()
                         if sid in status and inventory.keys.get(sid) == entry.key), key=lambda s: s["id"])
    else:
        active_ids = ({sid for sid, st in status.items()
                       if st not in ("idle", "idle?", "attention", "failed", "unknown", "UNKNOWN", None)}
                      if status_ok else set())
        chosen = [s for s in entry.members if s["id"] in active_ids]
        if not chosen:
            head = entry.conductors[-1] if entry.conductors else (entry.leads[0] if entry.leads else (entry.members[0] if entry.members else None))
            # Entry-wide newest workers, not only those beneath the head: a program's newest worker
            # may sit under an older conductor.
            workers = sorted((w for w in inventory.workers(entry) if not head or w["id"] != head["id"]),
                             key=lambda s: (-((s.get("time") or {}).get("updated") or 0), s["id"]))
            chosen = ([head] if head else []) + workers[:2]
    children = live_children(inventory, active_ids)
    single = len(chosen) == 1
    return [entry.label] + [lean_row(inventory, s["id"], s, status, status_ok, ids, children, proxy,
                                     pools.get(s["id"]) if pools else None, entry=entry, single=single) for s in chosen]


def render_running(active, sessions, roots=None, proxy=None, notes=(), pools=None):
    from engine.meta.rules import ViewEntries  # Meta's grouping (spec VXED27 §5 M1)

    inventory = ViewEntries(sessions, roots)
    owners = inventory.owners
    omitted = sum(owners.is_manager_conversation(sid) for sid in active)
    active = {sid: state for sid, state in active.items() if not owners.is_manager_conversation(sid)}
    # Running status is the active API's own value; never overwritten with oc_status busy/idle.
    status = {sid: (state.get("type") if isinstance(state, dict) and state.get("type") else "active") for sid, state in active.items()}
    groups = {}
    for sid in status:
        groups.setdefault(inventory.keys.get(sid, ("session", sid)), []).append(sid)
    unknown = sum(owners.owner(sid).kind == "unknown" for sid in status)
    lines = [f"RUNNING · {len(status)} active sessions · {len(groups)} groups · {unknown} unknown ownership"]
    if omitted:
        lines.append(f"{omitted} active Manager conversation(s) omitted; their jobs remain eligible.")
    lines.extend(f"note: {brief(note, 200)}" for note in notes)
    ids = short_ids(set(inventory.by_id) | set(status))
    children = live_children(inventory, set(status))
    for key, sids in sorted(groups.items(), key=lambda item: (item[0][0] == "unknown", item[0])):
        entry = inventory.groups.get(key)
        if entry is None:
            # Inventory absent: each retained active SID remains an honest unresolved logical entry.
            for sid in sorted(sids):
                if owners.owner(sid).kind == "program":
                    lines.append(owners.label(owners.owner(sid)))
                else:
                    lines.append(f"Session {ids[sid]} · {brief(owners.by_id.get(sid, {}).get('title') or 'session details unavailable')} (ownership UNKNOWN)")
                lines.append(lean_row(inventory, sid, owners.by_id.get(sid, {}), status, True, ids, children, proxy,
                                      pools.get(sid) if pools else None))
            continue
        lines.extend(render_lean_entry(inventory, entry, True, status, proxy=proxy, active_only=True, pools=pools))
    if not status:
        lines.append("No running sessions observed; unavailable sources may hide background work." if notes else
                     "No jobs running (Manager conversations omitted)." if omitted else "No sessions running.")
    else:
        from oc_relay_marker import relay_footer
        lines.extend(relay_footer(lines, proxy))
    return "\n".join(lines)


# @beacon[
#   id=oc-running@collect_running,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=One three-backend running observation shared by text JSON and records: Room's running page alone proves work while exact-ID native metadata enriches Room-owned identity and placement. Preserve independent source coverage partial results and retained live IDs; unreadable canonical inventory is UNKNOWN rather than zero running.,
# ]
async def collect_running(no_workflowy=False, verify_programs=False):
    """The 3-backend running observation both projections share; nothing prints here.

    Room's running page decides which sessions are live; the native readers supply the inventory rows, the notes and
    per-backend coverage (an unreadable backend is said, never an empty list). Returns
    {'active', 'sessions', 'inventory', 'roots', 'proxy', 'notes', 'empty', 'exit'}, or {'error': …} when Room cannot
    answer."""
    from engine.meta.rules import ViewEntries  # Meta's grouping (spec VXED27 §5 M1)
    from oc_claude_view import inventory as claude_inventory
    from oc_client import oc_running_shells
    from oc_view_now import agy_inventory, db_sessions, room_inventory, _session_from_room

    notes: list[str] = []
    result = 0
    room = room_inventory()
    for note in room["notes"]:
        if note not in notes:
            notes.append(note)
    if not room["ok"]:
        return {"error": "running sessions UNKNOWN: Room's running inventory could not be read"
                         + (f" ({'; '.join(room['notes'])})" if room["notes"] else "")}
    active = {sid: {"type": token} for sid, token in room["tokens"].items()}
    opencode_ok = True
    try:
        oc_active = oc_get("/api/session/active", timeout=ACTIVE_SECONDS)
        if not isinstance(oc_active, dict):
            raise ValueError("invalid active-session response")
    except Exception as error:  # noqa: BLE001 — keep reading Claude and Antigravity independently
        opencode_ok = False
        notes.append(f"status UNKNOWN at {OPENCODE_BASE}: {brief(error, 180)}; OpenCode inventory UNKNOWN")
        result = 2

    if opencode_ok:
        try:
            oc_running_shells()
        except Exception as error:  # noqa: BLE001 — keep observed turns, without claiming full shell coverage
            notes.append(f"OpenCode shell registry unreadable ({brief(error, 120)}); background waits UNKNOWN")
            result = 2

    claude = claude_inventory()
    if not claude["ok"]:
        if claude["note"]:
            notes.append(claude["note"])
        result = 2

    agy = agy_inventory(live_only=True)
    if agy["status"] == "unavailable":
        if agy["note"]:
            notes.append(agy["note"])
        result = 2

    if not active:
        return {"active": {}, "sessions": [], "inventory": ViewEntries([], {}), "roots": {},
                "proxy": None, "notes": notes, "empty": True, "exit": result}

    oc_sessions_list: list = []
    if opencode_ok:
        oc_sessions_list = db_sessions("1 = 1", ())  # OpenCode's own database, read-only: milliseconds under any load
        if oc_sessions_list is None:
            try:
                oc_sessions_list = oc_list("/api/session", timeout=INVENTORY_SECONDS,
                                           deadline=time.monotonic() + INVENTORY_SECONDS)
            except Exception as error:
                oc_sessions_list = []
                notes.append(f"session inventory unavailable: {brief(error, 120)}; active SIDs retained")
                result = 2
    sessions = oc_sessions_list + claude["sessions"] + agy["sessions"]
    import oc_meta
    sessions = [oc_meta._room_native(room["active"][s["id"]], s) if s.get("id") in room["active"] else s
                for s in sessions]
    known = {s.get("id") for s in sessions if isinstance(s, dict)}
    sessions += [_session_from_room(item) for sid, item in room["active"].items() if sid not in known]
    roots = {}
    if verify_programs and not no_workflowy and sessions:
        from engine.meta.rules import RunningOwners  # Meta's ownership ladder (spec VXED27 §5 M1)
        candidates = RunningOwners(sessions).candidates(active)
        roots, extra = await verify_running_roots(candidates)
        notes.extend(extra)
    # Built after verification, exactly as the text renderer builds it: ownership evidence includes verified roots.
    inventory = ViewEntries(sessions, roots)
    return {"active": active, "sessions": sessions, "inventory": inventory, "roots": roots,
            "proxy": proxy_states(), "notes": notes, "empty": False, "exit": result}


def running_pool_labels(sessions):
    """{sid: pool column} for the running text rows: the shared derivation, `pool ?` when unknown.

    One ChatGPT active-account read and one subscriptions-registry read back the whole map; any
    unreadable source leaves its pools as `pool ?` (the JSON envelope carries the reason instead)."""
    from oc_claude_view import host_record
    from oc_running_accounts import pool_map, resolve_pool_context
    try:
        context = resolve_pool_context()
        mapped = pool_map(sessions, host_record, context.get("chatgpt_active"), context.get("plan_labels"))
    except Exception:  # noqa: BLE001 — a failed derivation blanks the column, never the rows
        return {}
    return {sid: (pool or "pool ?") for sid, (pool, _) in mapped.items()}


# @beacon[
#   id=oc-running@run_running,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Server-wide one-line running jobs from collect_running's shared observation: omit identified Manager conversations only (the one count line stays), each row gains the pool beside its model; bounded optional ownership verification, no histories, modal push, or pure-read doorbell footer.,
# ]
async def run_running(no_workflowy=False, verify_programs=False):
    data = await collect_running(no_workflowy=no_workflowy, verify_programs=verify_programs)
    if data.get("error"):
        print(f"RUNNING · {data['error']}")
        print("Cannot enumerate running sessions; this is not a zero-running result.")
        return 2
    if data["empty"]:
        print(render_running({}, [], notes=data["notes"]))
        return data["exit"]
    print(render_running(data["active"], data["sessions"], data["roots"], data["proxy"], data["notes"],
                         running_pool_labels(data["sessions"])))
    return data["exit"]


async def running_envelope(no_workflowy=False, verify_programs=False) -> dict:
    """The structured ``view --running --json`` envelope from ``collect_running`` (shared by CLI JSON and callers)."""
    from oc_running_accounts import build_running_json, error_envelope, resolve_pool_context
    data = await collect_running(no_workflowy=no_workflowy, verify_programs=verify_programs)
    if data.get("error"):
        return error_envelope(data["error"])
    return build_running_json(data["inventory"], data["active"], notes=data["notes"],
                              context=resolve_pool_context())


# @beacon[
#   id=oc-running@run_running_json,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=view --running --json: the same collect_running observation projected as the seat allocator's envelope via running_envelope — every active session with its pool (Claude login from the host record; ChatGPT follows the active account), usage-ledger fields where the database has them, the accounts block by pool and seat role, Manager conversations included and counted; exit 2 on an unreadable active list with the explicit error envelope, no model call.,
# ]
async def run_running_json(no_workflowy=False, verify_programs=False):
    envelope = await running_envelope(no_workflowy=no_workflowy, verify_programs=verify_programs)
    print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    return 0 if envelope["status"] == "ok" else 2
