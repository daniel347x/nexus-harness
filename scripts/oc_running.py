"""Lightweight, read-only boom inventory. No messages, reports, renders, or persistent cache.

Ownership is evidence, not a directory heuristic. Unknowns and unverified title candidates
remain visible; root enrichment is optional, size/count/time bounded, and never supplies status.
"""
from __future__ import annotations

import json
import re
import time
import urllib.request

from oc_client import model_ref_str
from session_kinds import has_trait

ROOT_LIMIT = 4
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
#   comment=Drain Room.sessions(running=True) as the sole three-backend running inventory and project its typed model account and agent facts for text JSON and records. Require complete page envelopes and non-repeating cursors; read only exact Room parent IDs for ownership ancestry, never native inventories or usage SQL. Retain every page's coverage and the separate proxy footer.,
# ]
async def collect_running(no_workflowy=False, verify_programs=False):
    """One Room-only observation shared by both presenters; no session facts are read around Room.

    Only running pages are enumerated. Exact parent IDs keep idle Manager/job ancestry available for the existing
    ownership presenter without scanning unrelated historical rows. Unknown coverage stays visible on every page;
    an incomplete page or any repeated continuation is unknown rather than a complete running inventory.
    """
    from engine.room import Room
    from engine.meta.rules import ViewEntries
    from oc_meta import _room_native
    from oc_view_now import phase_token

    notes, items, active, coverage, as_of = [], {}, {}, {}, None
    try:
        room = Room.open()
        try:
            cursor, seen_cursors = None, set()
            while True:
                page = room.sessions(running=True, limit=500, cursor=cursor)
                if not page.get("ok") or page.get("error"):
                    raise RuntimeError((page.get("error") or {}).get("message") or "running inventory unreadable")
                for source, state in (page.get("coverage") or {}).items():
                    if coverage.get(source) in (None, "ok", "fresh") or state not in ("ok", "fresh"):
                        coverage[source] = state
                    if source in ("store", "index") and state not in ("ok", "fresh"):
                        raise RuntimeError(f"{source}: {state}")
                    if state in ("silent", "stale", "unknown", "unavailable"):
                        notes.append(f"{source}: {state}")
                notes.extend(page.get("stale") or ())
                as_of = page.get("as_of")
                if not isinstance(page.get("items"), list) or not isinstance(page.get("has_more"), bool):
                    raise RuntimeError("running inventory page is incomplete")
                for item in page["items"]:
                    items[item["id"]] = item
                    active[item["id"]] = {"type": phase_token(item.get("phase")) or "unknown"}
                if not page.get("has_more"):
                    break
                after = page.get("next_cursor")
                if not isinstance(after, str) or not after or after == cursor or after in seen_cursors:
                    raise RuntimeError("running inventory continuation missing, unchanged or repeated")
                seen_cursors.add(after)
                cursor = after
            # These are exact ownership witnesses, never additional running candidates.
            asked = set(items)
            parents = {item["parent"] for item in items.values() if item.get("parent")} - asked
            while parents:
                asked.update(parents)
                found = room.sessions_by_id(sorted(parents))
                items.update(found)
                parents = {item["parent"] for item in found.values() if item.get("parent")} - asked
        finally:
            room.store.close()
    except Exception as error:  # noqa: BLE001 — an unreadable canonical inventory is never zero running
        return {"error": f"running sessions UNKNOWN: {brief(error, 180)}"}
    sessions = []
    for item in items.values():
        model = item.get("model")
        native_model = ({"id": model["id"], "providerID": model.get("provider"),
                         "variant": model.get("variant")} if isinstance(model, dict) else None)
        row = _room_native(item, {"agent": item.get("agent"), "model": native_model})
        for key in ("manager_session", "conductor_n", "fork_source", "lifetime_class"):
            if item.get(key) is not None:
                row["metadata"][key] = item[key]
        sessions.append(row)
    roots = {}
    if verify_programs and not no_workflowy and sessions:
        from engine.meta.rules import RunningOwners  # Meta's ownership ladder (spec VXED27 §5 M1)
        candidates = RunningOwners(sessions).candidates(active)
        roots, extra = await verify_running_roots(candidates)
        notes.extend(extra)
    # Built after verification, exactly as the text renderer builds it: ownership evidence includes verified roots.
    inventory = ViewEntries(sessions, roots)
    return {"active": active, "sessions": sessions, "inventory": inventory, "roots": roots,
            "proxy": proxy_states() if active else None, "notes": list(dict.fromkeys(notes)),
            "empty": not active, "exit": 2 if notes else 0, "coverage": coverage, "as_of": as_of}


def running_pool_labels(sessions):
    """{sid: pool column} for the running text rows: the shared derivation, `pool ?` when unknown.

    One ChatGPT active-account read and one subscriptions-registry read back the whole map; any
    unreadable source leaves its pools as `pool ?` (the JSON envelope carries the reason instead)."""
    from oc_running_accounts import pool_map, resolve_pool_context
    try:
        context = resolve_pool_context()
        mapped = pool_map(sessions, chatgpt_active=context.get("chatgpt_active"), plan_labels=context.get("plan_labels"))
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
                         running_pool_labels([s for s in data["sessions"] if s["id"] in data["active"]])))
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
#   comment=view --running --json projects the shared Room-only running observation with typed model agent account and role facts; unknown fields remain absent or null and no usage-ledger or native-host enrichment occurs. Preserve account grouping Manager counts and explicit partial or error envelopes.,
# ]
async def run_running_json(no_workflowy=False, verify_programs=False):
    envelope = await running_envelope(no_workflowy=no_workflowy, verify_programs=verify_programs)
    print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
    return 0 if envelope["status"] == "ok" else 2
