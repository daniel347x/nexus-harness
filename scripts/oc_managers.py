#!/usr/bin/env python3
"""oc_managers.py — who the current Manager is, every open or closed sub-session, and who may steer whom.

    oc.sh managers [--session NNN[-x]] [--json]

Prints the current primary Manager (the newest Manager-Session-NNN Dock at the Manager Sessions root: its number, Dock,
conversation, backend, busy or idle); every 🟢 open and 🔚 closed (not yet folded) sub-session page, with its parent
number, page handle and conversation (🔭 = the watch, a page tagged #mgr-watch); whom a program's question reaches now
(`Programs ask:`, current_target); which sub-session runs the watch (`Watch:`, current_watch); the allocator agent
(`Allocator:`) and the inbox agent (`Inbox:`); which of these the caller is (--session NNN[-x], else its own
conversation, CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID: a Manager, Conductor, worker, helper or
other session, caller_identity); and whom the caller may steer. --json prints the same as one object. Read-only.

A conversation is found by its typed Manager-Session number (oc_doorbells' stored role and session readers).
When several carry one number, the most recently active one is shown and the output says so.

Steering between Managers (Dan's rules; `oc.sh steer --manager` enforces them with steer_rule, on this same state):
  · any Manager session may steer any other Manager session: current or older primary, open or closed sub-session
  · an older primary target gets a status line naming the current Manager; a closed sub-session gets its page status
  · only the current primary's message tells a closed sub-session to reopen first, then proceed
  · any known non-Manager session (a Conductor, a worker, lead seat or helper, a Manager's fork, the inbox agent, a
    session known only by its id) may steer the current primary or open sub-sessions only and never rules; a
    conversation known not to be a Manager never acts as one (its --session)
  · refused: a folded page (it cannot be reopened); yourself; an unknown sender, target or current Manager; a target
    whose conversation cannot be found. A non-Manager's closed or older target is pointed at the current Manager
The Manager on duty (bare `oc.sh steer --manager`, current_target): the inbox agent while it covers or is starting
(oc_inbox_agent, `Inbox:` line; it batches for the primary), else the current primary directly; neither reachable →
refused, nothing sent. `--manager primary` is the current primary itself, never the inbox agent (how the watch and the
inbox agent's batches reach it), except for the Seat allocator, whose notices the inbox agent takes while it covers. A
registered inbox agent session calls as kind `inbox`, label Inbox-NNN (as_inbox). A page still tagged #mgr-inbox (a
retired tag) routes nothing; the directory notes it.
The watch (current_watch): the most recent open sub-session whose page carries #mgr-watch runs it; several → a warning
(the others stand down); a page carrying both tags is both, with a note. With no such page open, the inbox agent runs it
(its hourly check-in, which the engine's keeper wakes as the watch role's duty); a page always wins. Election is never
coverage (`Coverage:`). `Dan waits on:` lists the programs the Manager marked waited on (oc.sh standing wait-on): the
delivery table sends their finish, HALT, death or error stop to the primary at once, and their question to the Desk
first (what the Desk does not take reaches the primary at once).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import json
import os
import re
import shlex
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from oc_common import (  # noqa: E402
    CONFIG_SOURCE, MANAGER_SESSIONS_DOCK, SUB_SESSIONS_CONTAINER, WorkflowyHTTP, cached_children,
    newest_session_row, parse_session_id, sub_session_pages,
)
import anchor_ids  # noqa: E402  — the one AP codec
from manager_session_ids import format_short_stamp, parse_manager_session  # noqa: E402

OC_SH = "bash /mnt/e/__daniel347x/__Dan_Root/__repos/opencode-companion/scripts/oc.sh"
REPO = Path(__file__).resolve().parent.parent
READ_TIMEOUT_S = 30
RETIRED_TAG = "mgr-inbox"   # a retired page tag: it routes nothing; a page still carrying it gets a note
_RETIRED_RE = re.compile(r"(?:^|\s)#mgr-inbox(?=\s|$)")
WATCH_TAG = "mgr-watch"   # on a sub-session's page: it runs the watch (the hourly liveness and quota loop)
_WATCH_RE = re.compile(r"(?:^|\s)#mgr-watch(?=\s|$)")
NON_MANAGER = ("conductor", "worker", "lead seat", "helper", "session", "inbox")   # caller_identity's non-Managers
INBOX_ID = "inbox"        # current_target's id for the inbox agent (oc_inbox_agent), never a Manager-Session number
UNREACHED = "decide by your HALT table, or HALT as before; nothing was sent"   # no Manager can be reached now
UNREACHED_MANAGER = "nothing was sent: keep the message, say it in your own chat, and send it again at your next wake"


def norm(raw) -> str | None:
    """'260' · '258-a' (zero-padded, as the stamps are), or None for anything that is not a Manager-Session number."""
    try:
        return format_short_stamp(parse_manager_session(raw, allow_bare=True))
    except ValueError:
        return None


# ----------------------------------------------------------------------------- reading

def pages_of(rows) -> list[dict]:
    """Pure. oc_common.sub_session_pages, each page also carrying `watch` (its name carries #mgr-watch) and `retired`
    (it still carries the retired #mgr-inbox, which routes nothing)."""
    names = {r.get("uuid"): r.get("name") or "" for r in rows or [] if isinstance(r, dict)}
    return [{**p, "watch": bool(_WATCH_RE.search(names.get(p["uuid"], ""))),
             "retired": bool(_RETIRED_RE.search(names.get(p["uuid"], "")))} for p in sub_session_pages(rows)]


async def read_pages() -> tuple[tuple[int, dict] | None, list[dict]]:
    """Cache-only: the newest Manager-Session Dock (number, row) and the open and closed sub-session pages."""
    async with WorkflowyHTTP() as wf:
        _, docks = await cached_children(wf, MANAGER_SESSIONS_DOCK)
        _, rows = await cached_children(wf, SUB_SESSIONS_CONTAINER)
    return newest_session_row(docks), pages_of(rows)


def _pane_readers(notes: list[str]):
    """The Manager App's display names, label reader, and typed manager_session stamps (read-only imports)."""
    try:
        sys.path.append(str(REPO / "transcription-pane"))
        from claude_launch import SessionNames
        from claude_reader import ClaudeReader
        store = SessionNames()
        names = store.all()
        session_numbers = store.manager_sessions()
    except Exception as e:  # noqa: BLE001
        notes.append(f"Manager App session names unreadable ({str(e)[:100]}): Claude numbers come from host labels only")
        return {}, lambda path: None, {}

    def read_label(path):
        return ClaudeReader([{"id": "host", "root": str(path.parent)}]).session_label("host", path)
    return names, read_label, session_numbers


def claude_status(record: dict) -> tuple[str, bool | None]:
    """A Claude Manager's turn in a word or two, and whether it is busy (None: not known)."""
    if record.get("owner") == "gone":
        return "process ended (a steer resumes it)", False
    if record.get("owner") == "unknown" or record.get("state") == "ownership_unknown":
        return "ownership unknown", None
    from claude_headless.host import own_turn_busy
    if record.get("pending_message_uuids") or own_turn_busy(record):
        return "busy", True
    tasks = record.get("background_tasks") or {}
    return (f"idle ({len(tasks)} background task(s))" if tasks else "idle"), False


def conversation(cid: str, backend: str, scope: dict, status: str, busy: bool | None, active_at,
                 *, room_item: dict | None = None) -> dict:
    item = room_item or {}
    return {"id": cid, "backend": backend, "numbers": sorted({n for n in map(norm, scope["numbers"]) if n}),
            "title": scope.get("title") or "", "status": status, "busy": busy, "active_at": active_at,
            "prompt_drift": (list(item["prompt_drift"])
                             if isinstance(item.get("prompt_drift"), (list, tuple)) else None),
            "context": copy.deepcopy(item["context"]) if isinstance(item.get("context"), dict) else None}


# @beacon[
#   id=opc-manager@read_conversations,
#   slice_labels=opc-manager,opc-room-api,
#   kind=ast,
#   comment=Acquire canonical 3-backend session identity and state through paged Room.sessions (plus Room.session for cold exact IDs), carrying Room._session_data prompt_drift and context onto each conversation, joining native host records, typed SessionNames and OpenCode metadata by exact SID while keeping per-backend coverage honest; worker forks never enter the directory and unavailable Room coverage never restores native lifecycle.,
# ]
def _opened_room():
    """A read-only Room over the existing store, closed after the caller's block.

    App readers enter through Room.open so a test's own Room.open injection is honored;
    production still reads Store.reader and never opens the live Meta feeds here."""
    from contextlib import contextmanager
    from engine.room import Room

    @contextmanager
    def opened():
        room = Room.open()
        try:
            yield room
        finally:
            try:
                room.store.close()
            except Exception:  # noqa: BLE001 — a reader its owner already closed
                pass
    return opened()


def read_conversations(records=None) -> tuple[dict[str, dict], dict[str, bool], list[str]]:
    """Manager inventory backed by canonical Room state plus exact-SID native Manager labels; `records` supplies Claude rows."""
    import oc_backend
    import oc_doorbells
    import oc_meta
    from engine.meta.views import format_coverage, is_silent
    from oc_client import oc_list
    convs: dict[str, dict] = {}
    ok = {"claude": False, "opencode": False, "antigravity": False}
    notes: list[str] = []
    pane = _pane_readers(notes)
    names, read_label = pane[0], pane[1]
    session_numbers = pane[2] if len(pane) > 2 else {}
    from claude_headless.client import HostError

    room_ok = False
    room_by_id: dict[str, dict] = {}
    typed_cov: dict[str, dict] = {}
    room_err = ""

    def _project_claude(r_item: dict | None, native_rec: dict) -> tuple[str, bool | None]:
        if r_item is None or r_item.get("state") == "unknown" or r_item.get("phase") in (None, "unknown"):
            return "ownership unknown", None
        if r_item.get("state") == "ended" or r_item.get("phase") == "gone":
            return "ended", False
        if r_item.get("state") == "closed":
            return "process ended (a steer resumes it)", False
        if r_item.get("phase") in ("starting", "running", "recovering"):
            return "busy", True
        tasks = native_rec.get("background_tasks") or {}
        if tasks:
            return f"idle ({len(tasks)} background task(s))", False
        if r_item.get("phase") == "waiting":
            return "idle (background tasks)", False
        return "idle", False

    def _project_agy(r_item: dict | None) -> tuple[str, bool | None]:
        if r_item is None or r_item.get("state") == "unknown" or r_item.get("phase") in (None, "unknown"):
            return "ownership or work unknown", None
        if r_item.get("state") == "ended" or r_item.get("phase") == "gone":
            return "ended", False
        if r_item.get("state") == "closed":
            return "process ended (a steer resumes it)", False
        if r_item.get("phase") in ("starting", "running", "recovering"):
            return "busy", True
        if r_item.get("phase") == "waiting":
            return "idle (background tasks)", False
        return "idle", False

    def _project_oc(r_item: dict | None) -> bool | None:
        if r_item is None or r_item.get("state") == "unknown" or r_item.get("phase") in (None, "unknown"):
            return None
        if r_item.get("state") == "open" and r_item.get("phase") in ("starting", "running", "recovering"):
            return True
        return False

    try:
        with _opened_room() as room:
            room_rows, room_pages = oc_meta._room_pages(lambda cursor: room.sessions(cursor=cursor))
            room_by_id = {r["id"]: r for r in room_rows if r.get("id")}
            typed_cov = oc_meta._room_typed_coverage(room, room_pages, listing=True)
            if is_silent(typed_cov.get("store")) or any((p.get("coverage") or {}).get("store", "ok") != "ok" for p in room_pages):
                room_err = format_coverage(typed_cov.get("store")) or "store unavailable"
            else:
                room_ok = True

            def _ensure_room_item(sid: str) -> dict | None:
                if sid in room_by_id:
                    return room_by_id[sid]
                ans = room.session(sid)
                if (ans.get("error") or {}).get("code") == "not_found":
                    return None
                data = ans.get("data")
                if isinstance(data, dict):
                    room_by_id[sid] = data
                    return data
                return None

            if not room_ok:
                notes.append(f"Room session inventory UNKNOWN ({room_err}): Manager conversations not listed")
                return convs, ok, notes

            if is_silent(typed_cov.get("claude")):
                notes.append(f"Claude host UNKNOWN ({format_coverage(typed_cov['claude'])}): Claude Manager conversations not listed")
            else:
                try:
                    from oc_claude_view import asked_rows, observer_call
                    if records is None:   # the Managers only, any age (inventory by role), never every record
                        host = oc_backend.connect(os.environ.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False, wait=False)
                        records = asked_rows(observer_call(host), "role", ["Manager"])
                    for eid, scope in oc_doorbells.manager_scopes(records, names, read_label,
                                                                  session_numbers=session_numbers).items():
                        r = scope["record"]
                        r_item = _ensure_room_item(eid)
                        active_at = r.get("last_activity_at") or r.get("first_launched_at") or (
                            (r_item or {}).get("recency") or (r_item or {}).get("created"))
                        convs[eid] = conversation(eid, "claude", scope, *_project_claude(r_item, r), active_at,
                                                  room_item=r_item)
                    ok["claude"] = True
                except (oc_backend.SeatError, OSError, HostError) as e:
                    notes.append(f"Claude host UNKNOWN ({str(e).splitlines()[0][:120]}): Claude Manager conversations not listed")

            if is_silent(typed_cov.get("antigravity")):
                notes.append(f"Antigravity host UNKNOWN ({format_coverage(typed_cov['antigravity'])}): native Manager conversations not listed")
            else:
                try:
                    import oc_agy
                    host = oc_agy.connect(os.environ.get("AGY_CONTEXT_HOST_SOCKET") or None, wait=False)
                    agy_records = list(oc_agy.select(host, "role", "Manager") or ())
                    for eid, scope in oc_doorbells.manager_scopes(agy_records, names,
                                                                  session_numbers=session_numbers).items():
                        r = scope["record"]
                        r_item = _ensure_room_item(eid)
                        active_at = r.get("recency") or r.get("created") or (
                            (r_item or {}).get("recency") or (r_item or {}).get("created"))
                        convs[eid] = conversation(eid, "antigravity", scope, *_project_agy(r_item), active_at,
                                                  room_item=r_item)
                    ok["antigravity"] = True
                except (oc_backend.SeatError, OSError, HostError, ValueError) as e:
                    notes.append(f"Antigravity host UNKNOWN ({str(e).splitlines()[0][:120]}): native Manager conversations not listed")

            if is_silent(typed_cov.get("opencode")):
                notes.append(f"OpenCode sessions UNKNOWN ({format_coverage(typed_cov['opencode'])}): OpenCode Manager conversations not listed")
            else:
                try:
                    sessions = oc_list("/api/session", timeout=20, deadline=time.monotonic() + 30)
                    if not isinstance(sessions, list):
                        raise ValueError("unexpected session list response")
                    oc_unknown_noted = False
                    for sid, scope in oc_doorbells.opencode_managers(sessions).items():
                        t = scope["record"].get("time") or {}
                        r_item = _ensure_room_item(sid)
                        busy = _project_oc(r_item)
                        if busy is None and not oc_unknown_noted:
                            oc_unknown_noted = True
                            notes.append("OpenCode busy/idle UNKNOWN")
                        active_at = (t.get("updated") or t.get("created") or 0) / 1000 or (
                            (r_item or {}).get("recency") or (r_item or {}).get("created") or None)
                        convs[sid] = conversation(sid, "opencode", scope,
                                                  {True: "busy", False: "idle"}.get(busy, "busy/idle UNKNOWN"),
                                                  busy, active_at, room_item=r_item)
                    ok["opencode"] = True
                except Exception as e:  # noqa: BLE001 — an unreadable backend is not an empty one
                    notes.append(f"OpenCode sessions UNKNOWN ({str(e)[:120]}): OpenCode Manager conversations not listed")
    except Exception as e:  # noqa: BLE001 — unreadable Room never restores native lifecycle
        notes.append(f"Room session inventory UNKNOWN ({str(e)[:120]}): Manager conversations not listed")
    return convs, ok, notes


def agy_status(record: dict) -> tuple[str, bool | None]:
    """Project the stored native card's own status without observing or resuming it."""
    if record.get("owner") == "gone":
        return "process ended (a steer resumes it)", False
    if record.get("owner") != "owned" or record.get("phase") == "unknown":
        return "ownership or work unknown", None
    busy = record.get("busy")
    if busy is True:
        return "busy", True
    if record.get("phase") == "waiting":
        return "idle (background tasks)", False
    return (record.get("phase") or "idle"), busy if isinstance(busy, bool) else None


def conversations_for(convs: dict[str, dict], sid: str) -> list[dict]:
    """The conversations carrying Manager-Session-‹sid›, the most recently active first."""
    return sorted((c for c in convs.values() if sid in c["numbers"]), key=lambda c: c["active_at"] or 0, reverse=True)


def caller_of(convs: dict[str, dict], ok: dict[str, bool], env, runtime: str | None) -> dict:
    """The calling runtime's exact conversation; only an inventoried Manager carries directory authority."""
    from oc_doorbells import calling_runtime
    rt = calling_runtime(env, runtime)
    key = {"claude": "CC_CONTEXT_EXECUTION_ID", "opencode": "OPENCODE_SESSION_ID",
           "antigravity": "AGY_CONTEXT_EXECUTION_ID"}.get(rt)
    cid = str(env.get(key) or "") if key else ""
    if not cid:
        return {"conversation": None, "backend": rt, "manager": None, "numbers": []}
    if cid in convs:
        return {"conversation": cid, "backend": rt, "manager": True, "numbers": convs[cid]["numbers"]}
    return {"conversation": cid, "backend": rt, "manager": False if ok.get(rt) else None, "numbers": []}


# ----------------------------------------------------------------------------- who is calling: the true sender

def short_id(cid: str) -> str:
    """A session id as a label carries it: cc- or agy- plus 8 hex (their routers take it), an OpenCode id whole."""
    if cid.startswith("cc-"):
        return cid[:11]
    if cid.startswith("agy-"):
        return cid[:12]
    return cid


def _ap(handle) -> str | None:
    """'[ap:X]' for an explicit `[ap:X]`/`ap:X` handle through the one AP codec, or for a bare AP core of at least
    four ASCII alphanumerics with no lowercase letters (a digit-only core such as `123456` is valid); None for
    anything else (a UUID, nothing)."""
    text = str(handle or "").strip()
    lowered = text.lower()
    if lowered.startswith("[ap:") or lowered.startswith("ap:"):
        core = anchor_ids.ap_core(text)
        return anchor_ids.canonical_ap(text) if core is not None and len(core) >= 4 else None
    if len(text) >= 4 and text.isascii() and text.isalnum() and text == text.upper():
        return anchor_ids.canonical_ap(text)
    return None


def _leading_ap(name: str | None) -> str | None:
    """Extract a leading AP handle from a full Dock title, independently of its decoration and tags."""
    match = re.match(r"^\s*\[ap:([A-Z0-9]{2,})\]", str(name or ""), re.I)
    return f"[ap:{match.group(1).upper()}]" if match else None


def kind_of(who: dict | None) -> str:
    """caller_identity's kind; a bare caller_of answer reads as manager (known) or unknown (anything else)."""
    who = who or {}
    return who.get("kind") or ("manager" if who.get("manager") else "unknown")


# @beacon[
#   id=opc-manager@identity_of,
#   slice_labels=opc-manager,opc-addressing,
#   kind=ast,
#   comment=Shared sender identity from runtime identity and stored role or launch labels: Claude and Antigravity Managers carry Manager authority, their worker forks carry only scoped Manager relay rights, and workers helpers or Conductor forks gain neither from titles. Stores canonical addresses directly in who['reply']: program:[ap:P] for Conductors, socket:[ap:S] for workers/lead seats/helpers with a socket, and session:<exact-cid> for socketless program sessions (zero --sid minted).,
# ]
def identity_of(caller: dict, record: dict | None) -> dict:
    """Pure. caller_of's answer plus the caller's own native host record or OpenCode session → the identity:
    caller_of's fields and {kind: manager | conductor | worker | lead seat | helper | session | unknown, program,
    socket, conductor_n, lead, stamp, fork, result, label, reply}. `label` is the SENDER of the label grammar
    (oc_steer.LABEL_HEAD): `Conductor -NNN of [ap:P]`, `worker|lead seat|helper on [ap:S]`, else `session ‹id›`; a
    Manager's comes from its stamp. `reply` is the canonical address string that reaches the caller
    (`program:[ap:P]`, `socket:[ap:S]`, `session:<exact-cid>`, or None), formatted into runnable `oc.sh steer "…"`
    prose tails by `oc_steer._reply_hint` (labels stay short; exact ids avoid prefix lookups). `fork`: a
    Manager's fork, the one `session` that relays Dan's ruling (as its Manager); `stamp` is its own Manager-Session
    number, `result` its own 🍴 Result / 🚜 Forklift AP when its launch recorded one. Unknown = no session id (a terminal). A session id whose own record cannot be read (no Claude host role,
    no OpenCode session) is `session ‹id›` with `unread`: known only by its id, it never carries a Manager's label or
    relays Dan's. Conductor is the host's role `conductor` (Claude or Antigravity), Antigravity labels
    `standing_role: conductor` (keeping `role: worker` and never reusing `kind`), or OpenCode metadata kind
    `conductor`, or agent `conductor` with no parentID and no seat kind: a worker, lead seat or helper never is. A
    Conductor fork (`fork_source: conductor`, oc_seat fork --self) is tested first on both runtimes: a `session` of its
    program, never a Manager's fork, with no Manager stamp and no Manager steering rights (ruling R10).
    Native helpers retain worker role and kind=helper; only typed Manager lineage grants scoped fork relay rights,
    never Manager directory membership, primary adoption or another self-fork."""
    who = {**caller, "kind": "unknown", "program": None, "socket": None, "conductor_n": None, "lead": None,
           "stamp": None, "fork": False, "result": None, "label": None, "reply": None}
    cid = caller.get("conversation")
    if caller.get("manager"):
        return {**who, "kind": "manager"}
    if not cid:
        return who
    rec = record if isinstance(record, dict) else {}
    host_record = caller.get("backend") in ("claude", "antigravity")
    if not rec.get("role" if host_record else "id"):
        return {**who, "kind": "session", "manager": False, "unread": True, "label": f"session {short_id(cid)}"}
    if host_record:
        role, labels = rec.get("role"), rec.get("labels") or {}
        if role == "Manager":
            return {**who, "kind": "manager", "manager": True}
        program, socket, n = rec.get("program"), rec.get("socket"), labels.get("registry_n") or labels.get("conductor_n")
        if labels.get("fork_source") == "conductor":   # R10: a Conductor fork is never a Manager's fork
            kind = "session"
        elif (role == "conductor" and caller.get("backend") in ("claude", "antigravity")) or (
                caller.get("backend") == "antigravity" and labels.get("standing_role") == "conductor"):
            kind = "conductor"
        elif labels.get("fork_source") == "manager" or (
                caller.get("backend") == "claude" and labels.get("kind") == "fork"):
            kind, who["stamp"], who["fork"] = "session", norm(labels.get("manager_session")), True
            who["result"] = _ap(labels.get("result"))
        elif role == "helper" or (
                caller.get("backend") == "antigravity" and labels.get("kind") == "helper"):
            kind, who["lead"] = "helper", rec.get("parent")
        elif role in ("worker", "base"):
            kind = "lead seat" if labels.get("seat_role") == "lead" else "worker"
        else:
            kind = "session"
    else:
        from oc_running import CONDUCTOR_RE, SEAT_RE, is_manager_session
        if is_manager_session(rec):
            return {**who, "kind": "manager", "manager": True}
        md = rec.get("metadata") if isinstance(rec.get("metadata"), dict) else {}
        title = str(rec.get("title") or "")
        m = CONDUCTOR_RE.match(title)
        titled = m or SEAT_RE.match(title)
        program = md.get("program") or (titled.group(1) if titled else None)
        socket, n = md.get("socket"), md.get("conductor_n") or (m.group(2) if m else None)
        if md.get("fork_source") == "conductor":   # R10: before the agent test, since its agent stays `conductor`
            kind = "session"
        elif md.get("kind") == "conductor" or (rec.get("agent") == "conductor" and not rec.get("parentID")
                                               and not md.get("kind") and not (md.get("seat_role") or md.get("role"))):
            kind = "conductor"
        elif md.get("kind") == "helper":
            kind, who["lead"] = "helper", md.get("parent_seat") or rec.get("parentID")
        elif (md.get("seat_role") or md.get("role")) == "lead":
            kind = "lead seat"
        elif md.get("kind") == "fork" or md.get("fork_source") == "manager":
            kind, who["stamp"], who["fork"] = "session", norm(md.get("manager_session")), True
            who["result"] = _ap(md.get("result"))
        elif md.get("kind") in ("seat", "warm") or rec.get("parentID"):
            kind = "worker"
        else:
            kind = "session"
    program, socket = _ap(program) or program or None, _ap(socket)
    who.update(kind=kind, manager=False, program=program, socket=socket)
    if kind == "conductor" and str(n or "").isdigit() and _ap(program):
        who["conductor_n"] = int(n)
        who["label"] = f"Conductor -{int(n):03d} of {program}"
        who["reply"] = f"program:{program}"
        return who
    who["label"] = f"{kind} on {socket}" if kind in ("worker", "lead seat", "helper") and socket else \
        f"session {short_id(cid)}"
    if socket:
        who["reply"] = f"socket:{socket}"
    elif _ap(program):
        who["reply"] = f"session:{cid}"
    return who


def read_own(backend: str | None, cid: str):
    """The caller's own host record or OpenCode session; unread native identities remain sessions, never Dan."""
    try:
        if backend == "antigravity":
            import oc_agy
            import oc_backend
            host = oc_backend.connect(os.environ.get("AGY_CONTEXT_HOST_SOCKET") or None,
                                      require_seats=False, wait=False)
            return oc_agy.state(host, cid)
        if backend == "claude":
            import oc_backend
            host = oc_backend.connect(os.environ.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False, wait=False)
            return host.call("state", execution_id=cid, wait=False)
        if backend == "opencode":
            from oc_client import oc_session
            return oc_session(cid)
    except Exception:  # noqa: BLE001 — unread is unknown, never a guess
        return None
    return None


# @beacon[
#   id=oc-managers@caller_identity,
#   slice_labels=opc-basic,opc-claude-seats,opc-room-api,
#   kind=ast,
#   comment=Identify the actual caller from its runtime identity, canonical Room session/program/holder acquisition and native own-record launch-label supplement: typed Managers on each runtime, scoped Manager-fork relays, Conductors, workers and helpers; an unread native identity remains its own session, never Dan or a guessed Manager.,
# ]
def caller_identity(env=None, *, runtime: str | None = "auto", convs: dict | None = None, ok: dict | None = None,
                    read=None) -> dict:
    """identity_of the calling conversation. `convs`/`ok` (read_conversations) settle a Manager without a read;
    otherwise canonical session/program/holder facts come from Room joined with the native own-record supplement."""
    import oc_doorbell
    import oc_meta
    env = os.environ if env is None else env
    rt = oc_doorbell.nearest_runtime(env) if runtime == "auto" else runtime
    caller = caller_of(convs or {}, ok or {}, env, rt)
    record = None
    if caller["conversation"] and not caller["manager"]:
        cid = caller["conversation"]
        room_data, room_holder = None, None
        try:
            with oc_meta.open_room() as room:
                s_ans = room.session(cid)
                if (s_ans.get("error") or {}).get("code") != "not_found" and isinstance(s_ans.get("data"), dict):
                    room_data = s_ans["data"]
                    prog = room_data.get("program")
                    if prog:
                        p_ans = room.program(prog)
                        holder = (p_ans.get("data") or {}).get("holder")
                        if isinstance(holder, dict):
                            room_holder = holder
        except Exception:  # noqa: BLE001 — unreadable Room leaves record supplement to decide unread/identity
            room_data = None
        record = (read or read_own)(caller["backend"], cid)
        if isinstance(record, dict) and isinstance(room_data, dict):
            merged = dict(record)
            if caller.get("backend") in ("claude", "antigravity"):
                if room_data.get("program"):
                    merged["program"] = room_data["program"]
                if room_data.get("socket"):
                    merged["socket"] = room_data["socket"]
                if room_data.get("parent"):
                    merged["parent"] = room_data["parent"]
                if room_holder and room_holder.get("session") == cid and room_holder.get("number"):
                    labels = dict(merged.get("labels") or {})
                    labels.setdefault("registry_n", room_holder["number"])
                    merged["labels"] = labels
            else:
                md = dict(merged.get("metadata") or {})
                if room_data.get("program"):
                    md["program"] = room_data["program"]
                if room_data.get("socket"):
                    md["socket"] = room_data["socket"]
                if room_data.get("parent"):
                    md["parent_seat"] = room_data["parent"]
                if room_holder and room_holder.get("session") == cid and room_holder.get("number"):
                    md.setdefault("conductor_n", room_holder["number"])
                merged["metadata"] = md
            record = merged
    return as_inbox(identity_of(caller, record))


def as_inbox(who: dict) -> dict:
    """A registered inbox agent session (oc_inbox_agent.registered) speaks as itself: kind `inbox`, label Inbox-NNN,
    its page as its socket, no program; a Manager never is one. Any other identity passes through unchanged."""
    if who.get("manager") or not who.get("conversation"):
        return who
    try:
        import oc_inbox_agent
        found = oc_inbox_agent.registered(who["conversation"])
    except Exception:  # noqa: BLE001 - an unreadable inbox state leaves the identity as read
        found = None
    if not found:
        return who
    return {**who, "kind": "inbox", "manager": False, "label": found["title"], "reply": "oc.sh steer --manager",
            "program": None, "socket": _ap(found.get("page")), "conductor_n": None, "inbox": found}


# ----------------------------------------------------------------------------- the one state, and the rules on it

def assemble(newest, pages: list[dict], convs: dict[str, dict], ok: dict[str, bool], caller: dict, *,
             session: str | None = None, notes=(), inbox: dict | None = None) -> dict:
    """Pure. The state both `oc.sh managers` and `oc_steer --manager` read: the current primary, its sub-sessions with
    their conversations, the caller, (caller known) steer_rule for each of the others, and `inbox`, the inbox agent's
    status (oc_inbox_agent.status; None: not read, as the host's coverage reader)."""
    notes = list(notes)
    current = f"{newest[0]:03d}" if newest else None

    def attach(entry: dict) -> dict:
        found = conversations_for(convs, entry["id"])
        entry["conversation"] = found[0] if found else None
        entry["others"] = [c["id"] for c in found[1:]]
        if entry["others"]:
            notes.append(f"{len(found)} conversations carry Manager-Session-{entry['id']}: shown, the most recently "
                         f"active ({found[0]['id']}); the others: {', '.join(entry['others'])}")
        return entry

    sessions = []
    if newest:
        sessions.append(attach({"id": current, "kind": "primary", "state": "current", "dock": newest[1].get("uuid")}))
    for p in pages:
        sessions.append(attach({"id": p["id"], "kind": "sub", "state": p["state"], "parent": p["parent"],
                                "page": p["page"], "page_uuid": p["uuid"], "topic": p["topic"],
                                "watch": bool(p.get("watch"))}))
    stale = [p["id"] for p in pages if p["state"] == "closed" and p.get("watch")]
    if stale:
        notes.append(f"🔚 closed {', '.join(stale)} still carr{'ies' if len(stale) == 1 else 'y'} #{WATCH_TAG}: never "
                     "the watch while closed, but reopened it would be (take the tag off its page)")
    retired = [p["id"] for p in pages if p.get("retired")]
    if retired:
        notes.append(f"{', '.join(retired)} still carr{'ies' if len(retired) == 1 else 'y'} #{RETIRED_TAG}, a retired "
                     "tag that routes nothing: the inbox agent takes the programs' messages (take the tag off its page)")
    me, how = (norm(session), "--session") if session else (None, None)
    if not me and caller.get("manager") and len(caller.get("numbers") or []) == 1:
        me, how = caller["numbers"][0], f"its own conversation {caller['conversation']}"
    state = {"current": current, "sessions": sessions, "caller": {**caller, "id": me, "how": how}, "notes": notes,
             "conversations": convs, "reads": ok, "inbox_agent": inbox}
    if me:
        state["may_steer"] = {s["id"]: steer_rule(state, me, s["id"]) for s in sessions if s["id"] != me}
    elif kind_of(caller) in NON_MANAGER:
        state["may_steer"] = {s["id"]: steer_rule(state, None, s["id"], who=caller) for s in sessions}
    state["programs_ask"] = current_target(state)
    state["watch"] = {**current_watch(state), **watch_coverage(None)}
    return state


# @beacon[
#   id=oc-managers@manager_state,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read the shared Manager directory once and pass newest Dock, all sub-session pages and conversations together to primary adoption; root and concurrent sub-session tenures reconcile independently. Local-only notices reuse adopted authority without Workflowy reads or tenure changes.,
# ]
async def manager_state(*, session: str | None = None, env=None, runtime: str | None = "auto", who: dict | None = None,
                        read=None, local_only=False) -> dict:
    """Read once, assemble the directory and reconcile the canonical three-part primary and sub-session reading.
    `session` names the caller explicitly; else its own conversation
    (caller_identity: `who`, an identity already read, is reused when it is a known non-Manager; `read` as there).
    local_only reuses the primary's adopted tenure, never reads Workflowy or changes role tenures."""
    import oc_doorbell
    env = os.environ if env is None else env
    notes: list[str] = []

    async def pages():
        if local_only:
            holder = await asyncio.to_thread(adopt_primary, reading=(None, [], {}))
            number = norm(holder.title) if holder else None
            if number and number.isdigit():
                return (int(number), {}), []
            notes.append("Workflowy UNKNOWN (local-only notice; no adopted primary): using existing local duty fallback")
            return None, []
        try:
            newest, found = await asyncio.wait_for(read_pages(), READ_TIMEOUT_S)
            if newest is None:
                notes.append("no Manager-Session-NNN Dock at the Manager Sessions root")
            return newest, found
        except Exception as e:  # noqa: BLE001
            notes.append(f"Workflowy UNKNOWN ({str(e)[:140]}): the current Manager and the sub-session pages are not known")
            return None, []

    (newest, found), (convs, ok, more), inbox = await asyncio.gather(
        pages(), asyncio.to_thread(read_conversations), asyncio.to_thread(read_inbox_agent))
    rt = oc_doorbell.nearest_runtime(env) if runtime == "auto" else runtime
    if kind_of(who) in NON_MANAGER and not caller_of(convs, ok, env, rt).get("manager"):
        caller = who
    else:
        caller = caller_identity(env, runtime=rt, convs=convs, ok=ok, read=read)
    state = assemble(newest, found, convs, ok, caller, session=session, notes=notes + more, inbox=inbox)
    if local_only:
        return state
    try:   # the reading is reconciled into the primary's tenure (§11.3): batches reach it when Workflowy cannot be read
        await asyncio.to_thread(adopt_primary, reading=(newest, found, convs))
    except Exception as e:  # noqa: BLE001 — never fails the directory
        notes.append(f"the primary's tenure was not reconciled ({str(e)[:120]})")
    try:   # a #mgr-watch page elected from this reading holds the watch's tenure; else the inbox holds it (§11.3)
        await asyncio.to_thread(elect_watch, state)
    except Exception as e:  # noqa: BLE001 — never fails the directory
        notes.append(f"the watch's tenure was not reconciled ({str(e)[:120]})")
    state["standing"] = await asyncio.to_thread(read_standing)
    state["watch"].update(watch_coverage(state["standing"]))
    state["allocator"] = await asyncio.to_thread(read_allocator)
    return state


def standing_roles() -> dict[str, str]:
    """The declared standing roles (config/standing_roles.toml) → {name: held · adopted · elected}."""
    from engine.seats import load
    return {name: role.how for name, role in load().roles.items()}


# @beacon[
#   id=oc-managers@adopt_primary,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=Reconcile the newest primary Dock with explicit ordinal and Dock metadata, then always reconcile every open or closed sub-session page independently through Seats bind_sub_session or end_sub_session, including older parents and pages with no conversation; unchanged or conversation-less roots never skip sub-sessions, and unreadable readings retain the adopted root.,
# ]
def adopt_primary(seats=None, *, reading=None):
    """Reconcile root and sub-session tenures from ``(newest, pages, conversations)``; return the root holder."""
    from engine.seats import Seats
    from engine.seats import tenures
    seats = seats or Seats.open()
    try:
        if reading is None:
            newest, pages = asyncio.run(asyncio.wait_for(read_pages(), READ_TIMEOUT_S))
            convs = read_conversations()[0]
        else:
            newest, pages, convs = reading
    except Exception:  # noqa: BLE001 — Workflowy unreadable: the adopted tenure stands (B0125's case)
        return seats.holder("primary")
    holder = seats.holder("primary")
    if newest:
        root_num = int(newest[0])
        root_title = f"Manager-Session-{root_num:03d}"
        found = conversations_for(convs or {}, f"{root_num:03d}")
        if found:
            root_session = found[0]["id"]
            meta_dict = newest[1] if isinstance(newest[1], dict) else {}
            root_dock_ap = _leading_ap(meta_dict.get("name"))
            root_uuid = meta_dict.get("uuid")
            root_page = root_uuid
            if holder is None or (
                    holder.session, holder.number, holder.title, holder.page, holder.dock_ap, holder.record_dock_uuid
            ) != (root_session, root_num, root_title, root_page, root_dock_ap, root_uuid):
                holder = seats.hand_over(
                    "primary", to=root_session, number=root_num, title=root_title, page=root_page,
                    dock_ap=root_dock_ap, record_dock_uuid=root_uuid, ending="adopted",
                    source="workflowy_adopted", tell=False).tenure
    for page in pages or ():
        sub_num = int(page["parent"])
        sub_letter = str(page["id"]).split("-", 1)[1].lower()
        sub_dock_ap = _ap(page.get("page"))
        sub_uuid = page.get("uuid")
        found_sub = conversations_for(convs or {}, page["id"])
        sid_or_none = found_sub[0]["id"] if found_sub else None
        if page.get("state") == "open":
            seats.bind_sub_session(
                sub_num, sub_letter, to=sid_or_none, title=f"Manager-Session-{sub_num:03d}-{sub_letter}",
                page=sub_uuid, dock_ap=sub_dock_ap, record_dock_uuid=sub_uuid, source="workflowy_adopted")
        elif page.get("state") == "closed":
            existing = tenures.get(seats.store, "", "primary", sub_num, sub_ordinal=sub_letter)
            if existing is not None and existing.open:
                seats.end_sub_session(sub_num, sub_letter, ending="ended")
    return holder


def read_allocator():
    """The allocator agent's status (`oc.sh allocator_agent status`), or unknown; never fails the directory."""
    try:
        import oc_allocator_agent
        return oc_allocator_agent.status()
    except Exception as e:  # noqa: BLE001
        return {"status": "unknown", "session": None, "reason": f"unreadable ({str(e)[:120]})"}


def read_inbox_agent():
    """The inbox agent's status (`oc.sh inbox_agent status`), or unknown; never fails the directory. Unknown never
    takes the programs' messages: they go to the Manager on duty as before."""
    try:
        import oc_inbox_agent
        return oc_inbox_agent.status()
    except Exception as e:  # noqa: BLE001
        return {"status": "unknown", "session": None, "reason": f"unreadable ({str(e)[:120]})"}


def inbox_conversation(agent: dict) -> dict:
    """The inbox agent as a conversation entry (describe's shape)."""
    from engine.meta.rules import backend_of
    sid = agent["session"]
    return {"id": sid, "backend": backend_of(sid),
            "numbers": [], "title": agent.get("title") or "Inbox", "status": agent["status"], "busy": None,
            "active_at": agent.get("last_wake_at")}


def inbox_how(agent: dict) -> str:
    """How the inbox takes a program's message (`Programs ask:`): its batch window is the delivery table's (§17)."""
    from engine.seats import policy
    return (f"the inbox agent {agent.get('title') or 'Inbox'} ({agent['status']}): it settles bookkeeping itself and "
            f"batches the rest to the primary every {policy.window() / 60:g} minutes (what the delivery table sends at "
            "once goes straight to the primary, a program's question to the Desk first)")


def inbox_target(state: dict) -> dict:
    """`--manager inbox`: the registered inbox agent itself, covering, starting or overdue (a word to an overdue inbox
    wakes it), never a stood-down or unregistered one → current_target's shape, kind `inbox`."""
    agent = state.get("inbox_agent") or {}
    if agent.get("status") in ("covering", "starting", "overdue") and agent.get("session"):
        return {"id": INBOX_ID, "kind": "inbox", "conversation": inbox_conversation(agent), "why": "",
                "warnings": [f"the inbox agent is overdue: {agent.get('reason')}"] if agent["status"] == "overdue"
                else [], "how": inbox_how(agent), "inbox": _inbox_entry(agent)}
    return {"id": None, "kind": "inbox", "conversation": None, "how": "", "warnings": [],
            "why": f"no inbox agent covers ({agent.get('status') or 'unknown'}: {agent.get('reason') or 'not read'})"}


def _inbox_entry(agent: dict) -> dict:
    from engine.meta.rules import backend_of
    sid = agent["session"]
    return {"session": sid, "title": agent.get("title") or "Inbox", "page": agent.get("page"),
            "status": agent["status"], "reason": agent.get("reason"),
            "backend": backend_of(sid)}


# @beacon[
#   id=oc-managers@read_standing,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=Seats' one health reading for every standing role, each evaluated with the same injectable index holder liveness (the account's own store, never a host read), the keeper heartbeat, watch coverage, Dan's waited-on marks and Meta.reaping's queue counts. The Manager directory and its JSON share this snapshot; an unreadable store says why, never covering or an invented empty queue.,
# ]
def read_standing(now=None) -> dict:
    """{"roles": {role: {state, reason, title, session, page, facts}}, "keeper": {pass, at, errors} | None,
    "coverage": the watch's coverage record | None, "waits": [the waited-on marks], "reaping": queue counts}; {"error": why} when the engine's
    store cannot be read."""
    try:
        from engine.seats import Seats, health as seat_health, policy
        from engine.meta import Meta
        s = Seats.open()
        meta = Meta(s.store)
        roles = {}
        for name in s.roles.roles:
            r = s.health(name, now=now, holder_live=meta.holder_live)
            roles[name] = {"state": r.state, "reason": r.reason, "title": r.holder.title if r.holder else None,
                           "session": r.holder.session if r.holder else None,
                           "page": r.holder.page if r.holder else None, "facts": r.facts}
        beat = seat_health.keeper(s.store)
        keeper = {k: beat.get(k) for k in ("pass", "at", "errors")} if beat else None
        return {"roles": roles, "keeper": keeper, "coverage": seat_health.coverage(s.store),
                "waits": policy.waits(s.store), "reaping": meta.reaping(now)}
    except Exception as e:  # noqa: BLE001
        return {"error": f"the engine's store could not be read ({str(e)[:160]})"}


# @beacon[
#   id=oc-managers@watch_coverage,
#   slice_labels=opc-basic,opc-engine,opc-addressing,
#   kind=ast,
#   comment=The watch's coverage as the Watch line shows it: Seats' one reading of the watch role (covering while its check-in is not late, the keeper runs and the holder's index liveness is live) and the revision of its last coverage notice. Keeps its nine-key success shape and four-key unread fallback exactly; unknown when not read.,
# ]
def watch_coverage(standing: dict | None) -> dict:
    """The watch's coverage as the Watch line shows it: Seats' reading of the watch role (covering while its check-in
    is not late, the keeper runs and its holder is live per the index) and the revision of its last coverage notice;
    unknown when not read."""
    if not standing or standing.get("error") or "watch" not in (standing.get("roles") or {}):
        return {"health": "unknown", "covering": False, "owner": "primary",
                "reason": (standing or {}).get("error") or "coverage not read"}
    reading = standing["roles"]["watch"]
    coverage = standing.get("coverage") or {}
    facts = reading.get("facts") or {}
    covering = reading["state"] == "covering"
    return {"health": reading["state"], "covering": covering, "owner": "watch" if covering else "primary",
            "reason": reading["reason"], "holder": reading.get("title"), "revision": coverage.get("revision"),
            "acknowledged_by": coverage.get("acknowledged_by"), "last_check_at": facts.get("last_done_at"),
            "next_wake_at": facts.get("next_due_at")}


def keeper_line(standing: dict | None, now=None) -> str | None:
    """The engine line `oc.sh managers` prints first when the keeper is not running (§13.2), else None."""
    from engine.seats.health import STALE_AFTER
    if not standing or standing.get("error"):
        return f"⚠️  Engine: {(standing or {}).get('error') or 'not read'}"
    beat = standing.get("keeper")
    if beat is None:
        return ("⚠️  Engine: the engine's keeper has never run on this store: every standing role reads unknown and "
                "nothing wakes the standing roles' duties or sends the inbox's batch (oc.sh engine status; systemctl "
                "start oc-engine)")
    now = time.time() if now is None else now
    if now - float(beat.get("at") or 0) > STALE_AFTER:
        when = datetime.fromtimestamp(float(beat.get("at") or 0), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        return (f"⚠️  Engine: the engine's keeper has not run since {when}: every standing role reads unknown and "
                "programs reach the primary (oc.sh engine status; systemctl status oc-engine)")
    return None


def elect_watch(state: dict, seats=None):
    """Reconcile the watch's tenure with this reading (§11.3): the newest open #mgr-watch page whose conversation is
    known holds it (a tenure titled Manager-Session-NNN-x on its page); with no such page, its tenure ends and the
    inbox holds the watch again. Only a complete reading decides (the current primary known). → the watch's tenure."""
    from engine.seats import Seats, tenures
    if state.get("current") is None:
        return None
    seats = seats or Seats.open()
    own = tenures.holder(seats.store, seats.roles, "watch")
    chosen = current_watch(state)
    conv = (chosen.get("conversation") or {}).get("id") if chosen.get("kind") != "inbox" else None
    if chosen.get("id") and chosen.get("kind") != "inbox" and conv:
        row = next((x for x in state.get("sessions") or [] if x["id"] == chosen["id"]), {})
        title, page = f"Manager-Session-{chosen['id']}", row.get("page_uuid") or row.get("page")
        if own is not None and (own.session, own.title) == (conv, title):
            return own
        return seats.hand_over("watch", to=conv, title=title, page=page, ending="adopted",
                               expect=own.number if own else 0, tell=False).tenure
    if own is not None and not (chosen.get("id") and chosen.get("kind") != "inbox"):
        seats.stand_down("watch", tell=False)   # no page holds the watch now: the inbox holds it again
    return seats.holder("watch")


def classify(state: dict, sid: str) -> dict:
    """{id, kind: primary|sub, state}. A primary is current · older · newer (no such Dock); a sub-session is open or
    closed (its page), or unlisted (no open or closed page: folded, or never started)."""
    nnn, letter = parse_session_id(sid)
    if not letter:
        cur = state.get("current")
        st = "unknown" if cur is None else "current" if nnn == cur else "older" if int(nnn) < int(cur) else "newer"
        return {"id": nnn, "kind": "primary", "state": st}
    sid = f"{nnn}-{letter}"
    page = next((s for s in state.get("sessions") or [] if s["id"] == sid and s["kind"] == "sub"), None)
    return {"id": sid, "kind": "sub", "state": page["state"] if page else "unlisted", "page": page}


# @beacon[
#   id=oc-managers@steer_rule,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Shared Manager steering policy: any Manager session may message any other current or older primary or open or closed sub-session. Older and closed targets get plain status lines; only the current primary tells a closed target to reopen. Known non-Managers retain current-primary and open-sub-session access only. Refused: yourself, unknown sender or current Manager, nonexistent primary targets and folded pages. Conversation lookup is checked by the delivery route.,
# ]
def steer_rule(state: dict, sender: str | None, target: str, who: dict | None = None) -> dict:
    """Any Manager may message another Manager, including older primaries and closed sub-sessions.
    → {allowed, short, why, reopen, instead}: `reopen` only tells a closed target of the current primary to reopen;
    other older or closed targets get status notes from the delivery route. `instead` advises a non-Manager to use
    the current Manager. `who` is a non-Manager caller's identity: its access stays current primary or open sub-sessions."""
    cur = state.get("current")

    def out(allowed, short, why, reopen=False, instead=None):
        return {"allowed": allowed, "short": short, "why": why, "reopen": reopen, "instead": instead}

    if cur is None:
        return out(False, "UNKNOWN", "the current Manager is UNKNOWN (the Manager Sessions Dock could not be read), so "
                                     "the steering rules cannot be applied")
    non = kind_of(who) in NON_MANAGER
    if non:
        s, t = {"id": None, "kind": "sub", "state": "open"}, classify(state, target)
    elif not norm(sender):
        return out(False, "sender unknown", "who is sending is unknown: pass --session NNN (a sub-session: NNN-x)")
    else:
        s, t = classify(state, sender), classify(state, target)
    me, them = s["id"], t["id"]
    if me == them:
        return out(False, "yourself", f"Manager-Session-{them} is you")
    if t["kind"] == "primary":
        if t["state"] == "newer":
            return out(False, "no such session", f"there is no Manager-Session-{them}: the newest Manager-Session Dock "
                                                  f"is {cur}")
        if t["state"] == "current":
            return out(True, "current Manager", f"Manager-Session-{them} is the current Manager")
        if non:
            return out(False, "no longer current", f"could not steer Manager-Session-{them}: it is no longer the current "
                                                   f"Manager ({cur} is)", instead=cur)
        return out(True, "older Manager", f"Manager-Session-{them} is no longer the current Manager "
                                          f"(Manager-Session-{cur} is)")
    if t["state"] == "open":
        return out(True, "open", f"sub-session {them} is open (🟢)")
    if t["state"] == "closed":
        if non:
            return out(False, "closed", f"could not steer sub-session {them}: it is closed (🔚)", instead=cur)
        if s["kind"] == "primary" and s["state"] == "current":
            return out(True, "closed: told to reopen", f"sub-session {them} is closed (🔚): the message tells it to "
                                                         "reopen, then proceed", reopen=True)
        return out(True, "closed", f"sub-session {them} is closed (🔚): the message includes its page status")
    return out(False, "folded", f"sub-session {them} has no open or closed page: it is folded, and a folded page cannot "
                                "be reopened (or it never existed); `oc.sh session sub` starts a fresh one",
               instead=cur if s["kind"] == "sub" else None)


def sender_identity(state: dict, nnn: str, source: str) -> tuple[str | None, str | None]:
    """The sending session for oc_steer: its verified stamp (--session, else .oc_config.json), checked against the
    caller's own conversation. A config stamp sent from a conversation that is another Manager session, or no Manager
    at all, is unknown; an explicit --session from a Manager is taken as given (warned when it disagrees), and from a
    conversation known NOT to be a Manager it is refused: it never borrows a Manager's stamp. → (sender or None, line)."""
    me = norm(nnn)
    caller = state.get("caller") or {}
    numbers, conv = caller.get("numbers") or [], caller.get("conversation")
    if source != CONFIG_SOURCE:
        if caller.get("manager") is False:
            who = caller.get("label") or f"{conv}, which is not a Manager conversation"
            return None, (f"{source} {me} refused: {who} never acts as a Manager, so it cannot borrow "
                          f"Manager-Session-{me}'s stamp. Drop --session: the message is labelled as yours")
        if caller.get("manager") and numbers and me not in numbers:
            return me, (f"⚠️ acting as Manager-Session-{me} by explicit {source}; this conversation reads as "
                        f"Manager-Session-{'/'.join(numbers)}")
        return me, None
    if caller.get("manager") is False:
        return None, (f"who is sending is unknown: {conv} is not a Manager conversation, and {me} is only "
                      f"{CONFIG_SOURCE}'s number. Pass --session NNN[-x], the Manager session you act for")
    if caller.get("manager") and numbers and me not in numbers:
        return None, (f"who is sending is unknown: {CONFIG_SOURCE} says {me}, but this conversation is "
                      f"Manager-Session-{'/'.join(numbers)}. Pass --session "
                      f"{numbers[0] if len(numbers) == 1 else 'NNN[-x]'}")
    return me, None


# @beacon[
#   id=oc-managers@resolve_target,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Resolves --manager handles (current, primary, NNN, NNN-x, or raw session id) against manager_state into (session number, conversation, why).,
# ]
def resolve_target(state: dict, handle: str) -> tuple[str | None, dict | None, str]:
    """`--manager`'s handle → (session number, its conversation or None, why). A number (260, 258-a) takes its most
    recently active conversation; a cc-, agy- or ses_ id or unique prefix must carry exactly one typed number."""
    h = (handle or "").strip().strip("`'\"")
    convs = state.get("conversations") or {}
    if not h.startswith(("cc-", "ses_", "agy-")):
        sid = norm(h)
        if not sid:
            return None, None, f"'{handle}' is neither a Manager-Session number (260, 258-a) nor a cc-…/ses_…/agy-… id"
        found = conversations_for(convs, sid)
        return sid, (found[0] if found else None), (f"{len(found)} conversations carry Manager-Session-{sid}: the "
                                                     "most recently active" if len(found) > 1 else "")
    hits = [c for k, c in convs.items() if k == h] or [c for k, c in convs.items() if k.startswith(h)]
    if len(hits) > 1:
        return None, None, f"{h} names several Manager conversations; give the full id"
    if not hits:
        backend = "claude" if h.startswith("cc-") else "antigravity" if h.startswith("agy-") else "opencode"
        if not (state.get("reads") or {}).get(backend):
            source = {"claude": "Claude host", "antigravity": "Antigravity host", "opencode": "OpenCode server"}[backend]
            return None, None, (f"{h}: the {source} could not be "
                                "read, so whether it is a Manager conversation is UNKNOWN")
        return None, None, (f"{h} is not a Manager conversation (a Conductor or worker: "
                            f"oc.sh steer \"[ap:PROG]\" --sid {h})")
    conv = hits[0]
    if len(conv["numbers"]) != 1:
        carried = "no Manager-Session number" if not conv["numbers"] else f"several ({', '.join(conv['numbers'])})"
        return None, conv, (f"{conv['id']} is a Manager conversation whose title and labels carry {carried}: "
                            "address it by its number")
    return conv["numbers"][0], conv, ""


def steer_command(target: str, sender: str | None, file: str | None = None, rules: bool = False) -> str:
    """The exact `oc.sh steer --manager` line for a refusal's advice (no sender: a non-Manager, which passes no stamp;
    no target: bare --manager, the Manager on duty)."""
    return (f"{OC_SH} steer --manager" + (f" {target}" if target else "") + (f" --session {sender}" if sender else "")
            + f" --file {shlex.quote(file or 'steer.md')} {'--rules' if rules else '--asks'}")


def recency(sid: str) -> tuple[int, str]:
    """A session number's place in time: the higher Manager-Session number, then the later letter (1000-a > 999-z)."""
    nnn, letter = parse_session_id(sid)
    return int(nnn), letter or ""


# @beacon[
#   id=oc-managers@current_target,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=The Manager on duty, which bare `oc.sh steer --manager` reaches (no lookup by the caller): the inbox agent while it covers or is starting (id `inbox`, kind `inbox`; note inbox_conversation/_inbox_entry currently split cc- vs opencode, dropping antigravity) → else the current primary's conversation directly → nobody. A Manager sender and `primary` skip the inbox agent; `allocator` notices reach the inbox agent while it covers.,
# ]
def current_target(state: dict, *, manager: bool = False, primary: bool = False, allocator: bool = False) -> dict:
    """→ {id, conversation, how, why, warnings} (and, for the inbox agent, kind `inbox` and `inbox`, its entry). id
    None: no Manager can be reached now (`why` says so and ends with the fallback). `manager`: the sender is a
    Manager, for whom `current` is the current primary. `primary`: the current primary itself, never the inbox agent.
    `allocator`: the Seat allocator, whose notices the inbox agent takes while it covers."""
    warnings: list[str] = []

    def none(why):
        return {"id": None, "conversation": None, "how": "", "warnings": warnings,
                "why": f"no current Manager can be reached now ({why}): "
                       f"{UNREACHED_MANAGER if manager else UNREACHED}"}

    from engine.seats.address import manager_role
    agent = state.get("inbox_agent") or {}
    if (manager_role(agent.get("status")) == "inbox" and agent.get("session")
            and (allocator or not (manager or primary))):
        return {"id": INBOX_ID, "kind": "inbox", "conversation": inbox_conversation(agent), "why": "",
                "warnings": warnings, "how": inbox_how(agent), "inbox": _inbox_entry(agent)}
    if state.get("current") is None:
        return none("the current Manager is UNKNOWN: the Manager Sessions Dock could not be read")
    row = next((s for s in state.get("sessions") or [] if s["kind"] == "primary"), None)
    if row and row["conversation"]:
        if primary:
            why = " (`--manager primary`)"
        elif manager:
            why = ""
        elif agent.get("status") in (None, "unknown"):
            why = ", as no inbox agent covers" + (f" ({agent['reason']})" if agent.get("reason") else "")
        else:
            why = f", as the inbox agent does not cover ({agent['status']}: {agent.get('reason') or '?'})"
        return {"id": row["id"], "conversation": row["conversation"], "why": "", "warnings": warnings,
                "how": "the current primary" + why}
    return none(f"no conversation carries Manager-Session-{state['current']}, the newest Manager-Session Dock (a new "
                "Manager Session opening?)")


WATCH_INBOX = ("covering", "starting", "overdue")   # inbox agent statuses current_watch elects (never stopped/unknown)


# @beacon[
#   id=oc-managers@current_watch,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Elect the newest open #mgr-watch page without a health shortcut or older-watch failback; with no page open, the registered inbox agent (covering, starting or overdue; id `inbox`, kind `inbox`). Health is projected separately; other pages stand down and an elected page or inbox never proves an armed timer.,
# ]
def current_watch(state: dict) -> dict:
    """Election only → {id, conversation, others, warnings} (the inbox agent also kind `inbox` and `inbox`, its entry);
    health is separate. A page always wins; the inbox agent runs the watch only while no #mgr-watch page is open."""
    watches = sorted((s for s in state.get("sessions") or [] if s["kind"] == "sub" and s["state"] == "open"
                      and s.get("watch")), key=lambda s: recency(s["id"]), reverse=True)
    if not watches:
        agent = state.get("inbox_agent") or {}
        if agent.get("status") in WATCH_INBOX and agent.get("session"):
            return {"id": INBOX_ID, "kind": "inbox", "conversation": inbox_conversation(agent), "others": [],
                    "warnings": [], "inbox": _inbox_entry(agent)}
        return {"id": None, "conversation": None, "others": [], "warnings": []}
    run, others = watches[0], [s["id"] for s in watches[1:]]
    warnings = [f"several watches: {len(watches)} open sub-sessions carry #{WATCH_TAG} "
                f"({', '.join(s['id'] for s in watches)}). The most recent, {run['id']}, runs; {', '.join(others)} "
                + ("stands down at its next wake (no re-arm) until Dan closes it" if len(others) == 1 else
                   "stand down at their next wakes (no re-arm) until Dan closes them")] if others else []
    return {"id": run["id"], "conversation": run["conversation"], "others": others, "warnings": warnings}


# ----------------------------------------------------------------------------- printing

def describe(conv: dict | None) -> str:
    """One Manager conversation's actual runtime and stored status."""
    if not conv:
        return "conversation not found"
    backend = {"claude": "Claude Code", "opencode": "OpenCode", "antigravity": "Antigravity (Neon)"}
    return f"{conv['id']} ({backend.get(conv['backend'], conv['backend'])}) · {conv['status']}"


def _drift_line(conv: dict | None) -> str | None:
    """The neutral DOCTRINE DRIFT warning Room carries on one Manager conversation, or None."""
    drift = (conv or {}).get("prompt_drift")
    if isinstance(drift, (list, tuple)) and drift:
        return ("  ⚠️  DOCTRINE DRIFT at launch (skipped prompt overrides or worker-only marker faults): "
                + ", ".join(str(x) for x in drift))
    return None


def role_of(who: dict) -> str:
    """classify's answer in words."""
    return {("primary", "current"): "the current primary", ("primary", "older"): "an older primary",
            ("primary", "newer"): "no such Dock yet", ("sub", "open"): "a sub-session, 🟢 open",
            ("sub", "closed"): "a sub-session, 🔚 closed",
            ("sub", "unlisted"): "a sub-session with no open or closed page"}.get((who["kind"], who["state"]),
                                                                                   who["state"])


def you_line(state: dict) -> str:
    c = state["caller"]
    if c.get("id"):
        watch = state.get("watch") or {}
        down = (f" · ⚠️ not the running watch ({watch['id']} is): stand down, no re-arm"
                if c["id"] in (watch.get("others") or []) else "")
        if classify(state, c["id"])["state"] == "closed":
            down += " · closed: stop only your own timer; no watch re-arm"
        return f"You: Manager-Session-{c['id']}, {role_of(classify(state, c['id']))} (by {c['how']}){down}"
    if kind_of(c) in NON_MANAGER:
        unread = " (its own record could not be read, so it is known by its id)" if c.get("unread") else ""
        return (f"You: {c.get('label') or c['conversation']} ({c['conversation']}, not a Manager{unread}): "
                "current primary or open sub-sessions only, never a ruling; bare --manager reaches the Manager on duty "
                "(Programs ask, above)")
    if c.get("manager") and c.get("numbers"):
        why = f"{c['conversation']} carries several numbers ({', '.join(c['numbers'])})"
    elif c.get("manager"):
        why = f"{c['conversation']} carries no Manager-Session number"
    elif c.get("manager") is False:
        why = f"{c['conversation']} is not a Manager conversation"
    elif c.get("conversation"):
        why = f"{c['conversation']} could not be checked"
    else:
        why = "no CC_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID"
    return f"You: unknown ({why}); pass --session NNN[-x] to see whom you may steer"


# @beacon[
#   id=oc-managers@render,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Renders `oc.sh managers` summary text (Current Manager, Sub-sessions, Programs ask, Watch, Allocator, Inbox, other standing roles), surfacing Room's neutral DOCTRINE DRIFT warning under any Manager conversation whose prompt_drift is non-empty. Standing lines print reusable role addresses (role:allocator, role:inbox, role:<name>) beside holder titles via oc_allocator_agent.line / oc_inbox_agent.line.,
# ]
def render(state: dict) -> str:
    lines = []
    engine = keeper_line(state.get("standing")) if "standing" in state else None
    if engine:
        lines.append(engine)   # said first (§13.2): no keeper, no duties woken, no batch sent
    primary = next((s for s in state["sessions"] if s["kind"] == "primary"), None)
    if primary:
        lines.append(f"Current Manager: Manager-Session-{primary['id']} · Dock {(primary['dock'] or '?')[:8]} · "
                     f"{describe(primary['conversation'])}")
        if dline := _drift_line(primary.get("conversation")):
            lines.append(dline)
    else:
        lines.append("Current Manager: UNKNOWN")
    subs = [s for s in state["sessions"] if s["kind"] == "sub"]
    lines.append("Sub-sessions:" if subs else "Sub-sessions: none open or closed")
    for s in subs:
        mark = "🟢 open  " if s["state"] == "open" else "🔚 closed"
        topic = f" — {s['topic']}" if s["topic"] else ""
        watch = f" · 🔭 watch (#{WATCH_TAG})" if s.get("watch") else ""
        lines.append(f"  {mark} {s['id']}  of {s['parent']} · page {s['page']} · {describe(s['conversation'])}{topic}"
                     f"{watch}")
        if dline := _drift_line(s.get("conversation")):
            lines.append("  " + dline)
    ask = state.get("programs_ask") or current_target(state)
    if ask.get("kind") == "inbox":
        lines.append(f"Programs ask: {ask['how']} · {describe(ask['conversation'])} (bare `oc.sh steer --manager`; "
                     "the allocator's notices too)")
    else:
        lines.append(f"Programs ask: Manager-Session-{ask['id']}, {ask['how']} · {describe(ask['conversation'])} "
                     "(bare `oc.sh steer --manager`)" if ask["id"] else f"Programs ask: nobody: {ask['why']}")
    lines.extend(f"  ⚠️  {w}" for w in ask.get("warnings") or [])
    watch = state.get("watch") or current_watch(state)
    if watch.get("kind") == "inbox":
        lines.append(f"Watch: the inbox agent {watch['inbox'].get('title') or 'Inbox'}, as no sub-session carries "
                     f"#{WATCH_TAG} · {describe(watch['conversation'])}")
    else:
        lines.append(f"Watch: sub-session {watch['id']} (#{WATCH_TAG}) · {describe(watch['conversation'])}"
                     if watch["id"] else
                     f"Watch: none open (no open sub-session carries #{WATCH_TAG}; `oc.sh session sub --watch` starts one)")
    lines.extend(f"  ⚠️  {w}" for w in watch.get("warnings") or [])
    health = watch.get("health", "unknown")
    lines.append(f"  Coverage: {health} · " + ("the watch covers: the engine wakes its check-in; stop only your own "
                 "check-in/quota timers" if watch.get("covering") else "no watch covers the check-in now; primary "
                 "checks") + f" · {watch.get('reason', 'coverage not read')}")
    if watch.get("revision") is not None:
        def at(ts):
            return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%H:%M UTC") if ts else "none"
        ack = (f"acknowledged" if watch.get("acknowledged_by") else
               f"acknowledge with oc.sh standing ack {watch['revision']}")
        lines.append(f"  Revision {watch['revision']} ({ack}) · last check-in {at(watch.get('last_check_at'))} · "
                     f"next due {at(watch.get('next_wake_at'))}")
    allocator = state.get("allocator")
    if allocator is not None:
        import oc_allocator_agent
        lines.append("Allocator: " + oc_allocator_agent.line({"title": None, "page": None, "host": None,
                                                             **allocator}))
    agent = state.get("inbox_agent")
    if agent is not None:
        import oc_inbox_agent
        lines.append("Inbox: " + oc_inbox_agent.line({"title": None, "page": None, "host": None, **agent}))
    shown = ("inbox", "allocator", "primary", "watch")
    for name, reading in ((state.get("standing") or {}).get("roles") or {}).items():
        if name not in shown:   # any other declared standing role: one line from the same reading (§11.2)
            title, sid = reading.get("title"), reading.get("session")
            who = f"{title} (role:{name})" if title else (f"role:{name}" if sid else "none")
            bits = [reading["state"], who, *([sid] if sid else ()), reading["reason"]]
            lines.append(f"{name.capitalize()}: " + " · ".join(bits))
    if (state.get("standing") or {}).get("waits"):   # the delivery table's mark (oc.sh standing wait-on)
        import oc_standing
        lines.append(oc_standing.waits_line(state["standing"]["waits"]))
    lines.extend(f"⚠️  {login['warning']}" for login in state.get("claude_logins", []) if login.get("warning"))
    if state.get("archive"):
        lines.append(f"Archive: {state['archive']['line']} (oc.sh archive_schedule --status)")
        lines.extend(f"  needs a fix: {line}" for line in state["archive"].get("fixes") or ())
    if state.get("workflowy_size"):
        lines.append(state["workflowy_size"]["line"])
    if state.get("stores"):
        lines.append(state["stores"]["line"])
    if state.get("reaping"):
        lines.append(state["reaping"]["line"])
    lines.append(you_line(state))
    if state.get("may_steer"):
        lines.append("You may steer: " + " · ".join(
            f"{sid} {'✅' if r['allowed'] else '⛔ ' + r['short']}" for sid, r in state["may_steer"].items()))
    lines.extend(f"(note: {n})" for n in state["notes"])
    return "\n".join(lines)


def public(state: dict) -> dict:
    """The JSON form: everything but the full conversation inventory."""
    return {k: state[k] for k in ("current", "sessions", "programs_ask", "watch", "allocator", "inbox_agent", "standing",
                                  "claude_logins", "caller", "may_steer", "notes", "archive", "workflowy_size",
                                  "stores", "reaping") if k in state}


def archive_health() -> dict | None:
    """The daily archive's own health (oc_archive_alerts.status: timer, newest due slot, waiting notices, what is
    held), read from systemd and local files only; None when it cannot be read, never a failure of this listing."""
    try:
        import oc_archive_alerts
        import oc_archive_schedule
        return oc_archive_alerts.status(oc_archive_schedule.schedule_dir())
    except Exception:  # noqa: BLE001
        return None


# @beacon[
#   id=oc-managers@workflowy_size_health,
#   slice_labels=opc-workflowy-size,
#   kind=ast,
#   comment=Read the nightly sentinel's small stored budget result for the Manager directory; never load the daemon snapshot and never fail the directory when the result is unavailable.,
# ]
def workflowy_size_health() -> dict:
    """Only the sentinel's small stored status; never open or parse the daemon's nodes cache here."""
    try:
        import oc_wfsize
        return oc_wfsize.status()
    except Exception:  # A size-report failure cannot fail the Manager directory.
        return {"line": "Workflowy: size unavailable against the 50 MB budget (nightly result could not be read)"}


# @beacon[
#   id=oc-managers@reaping_health,
#   slice_labels=opc-program-core,opc-watch-items,
#   kind=ast,
#   comment=Join resident and watch telemetry with Room close/release/durability evidence; project numeric browser counts separately from Room lists, warn on faults, and keep unreadable evidence visibly unavailable rather than green.,
# ]
def reaping_health(standing: dict | None, *, health: dict | None = None, room_health=None) -> dict:
    """Read-only health projection; Room retains its lists and the browser receives counts."""
    if health is None:
        try:
            from oc_backend import connect
            health = connect(require_seats=False, wait=False).health or {}
        except Exception:
            health = {}
    lifecycle = health.get("lifecycle") or {}
    queue = (standing or {}).get("reaping") or {}
    resident = lifecycle.get("resident")
    past = lifecycle.get("past_grace")
    resident_n = sum(resident.values()) if isinstance(resident, dict) else resident
    past_n = past.get("count") if isinstance(past, dict) else past
    oldest = queue.get("oldest_item_s")
    age = f"{oldest:.0f} s" if oldest is not None else "none" if queue.get("items_open") == 0 else "unknown"
    if room_health is None:
        try:
            from engine.room import Room
            with Room.open() as room:
                room_health = room.health()
        except Exception:
            room_health = {}
    data = room_health.get("data") if isinstance(room_health, dict) else None
    closes = data.get("closes") if isinstance(data, dict) and room_health.get("ok") is True else None
    available = (isinstance(closes, dict) and closes.get("populated_by") == "w1-g"
                 and isinstance(closes.get("close_stuck"), list) and isinstance(closes.get("release_stuck"), list)
                 and isinstance(closes.get("closes_in_flight"), dict)
                 and isinstance(closes.get("host_durability"), dict))
    durability = closes["host_durability"] if available else {}
    available = available and durability.get("status") in ("ok", "degraded", "unhealthy", "unknown")
    available = available and isinstance(durability.get("unhealthy"), list)
    counts = closes["closes_in_flight"] if available else None
    available = available and all(type(counts.get(rt)) is int and counts[rt] >= 0
                                  for rt in ("claude", "neon", "opencode"))
    stuck = len(closes["close_stuck"]) if available else None
    releases = len(closes["release_stuck"]) if available else None
    unhealthy = (durability["status"] in ("degraded", "unhealthy") or bool(durability["unhealthy"])) if available else None
    warnings = []
    if stuck:
        warnings.append(f"⚠ close_stuck {stuck}")
    if releases:
        warnings.append(f"⚠ release_stuck {releases}")
    if unhealthy:
        warnings.append("⚠ host durability unhealthy")
    if not available or durability.get("status") == "unknown":
        warnings.append("⚠ close evidence unavailable")
    telemetry_known = resident_n is not None and past_n is not None and type(queue.get("items_open")) is int
    if not telemetry_known:
        warnings.append("⚠ lifecycle telemetry unavailable")
    line = (f"Reaping: resident {resident_n if resident_n is not None else 'unknown'}"
            f" · past grace {past_n if past_n is not None else 'unknown'}"
            f" · watch items {queue.get('items_open', 'unknown')} · oldest {age}")
    known = available and durability.get("status") != "unknown"
    return {"resident": resident, "past_grace": past, **queue,
            "close_stuck": stuck, "release_stuck": releases, "host_durability_unhealthy": unhealthy,
            "closes_in_flight": dict(counts) if available else None,
            "available": bool(known), "ok": known and telemetry_known and not warnings, "degraded": bool(warnings),
            "line": line + (" · " + " · ".join(warnings) if warnings else "")}


def _compact_store_item(item: dict) -> dict:
    detail = item.get("detail") if isinstance(item.get("detail"), dict) else {}
    out = {
        "key": item.get("key"),
        "reason": item.get("reason"),
        "raised_at": item.get("raised_at"),
        "owner": detail.get("owner"),
        "disposed": item.get("disposed"),
    }
    val = detail.get("value")
    if isinstance(val, (int, float, str)):
        out["value"] = val
    elif detail.get("duration_seconds") is not None:
        out["duration_seconds"] = detail["duration_seconds"]
    line = detail.get("line")
    if line is not None:
        out["line"] = line
    return out


# @beacon[
#   id=oc-managers@stores_health,
#   slice_labels=opc-stores,
#   kind=ast,
#   comment=Read only the census's newest stored report and return a compact summary (line, at, revision, counts, open items, raised/cleared keys) without the full lines or entries arrays; a result older than 36 hours reads stale. Never measure a store or contact the watch intake from the Manager directory.,
# ]
def stores_health() -> dict:
    """The census owns measurement and items; the Manager directory only reads a compact summary of its last report."""
    try:
        import oc_census
        raw = oc_census.status()
    except Exception:
        return {"line": "Stores: unavailable, census report could not be read"}
    if not isinstance(raw, dict):
        return {"line": "Stores: unavailable, census report could not be read"}
    items = raw.get("items") or []
    raised = raw.get("raised") or []
    cleared = raw.get("cleared") or []
    lines = raw.get("lines") or []
    entries = raw.get("entries") or []
    crossed = len({item["key"][0] for item in items if isinstance(item, dict) and item.get("key")})
    out: dict = {"line": raw.get("line") or "Stores: unavailable"}
    if raw.get("at") is not None:
        out["at"] = raw["at"]
    if raw.get("revision") is not None:
        out["revision"] = raw["revision"]
    out["counts"] = {
        "lines": len(lines),
        "entries": len(entries),
        "crossed": crossed,
        "items": len(items),
        "raised": len(raised),
        "cleared": len(cleared),
    }
    out["items"] = [_compact_store_item(i) for i in items if isinstance(i, dict)]
    out["raised"] = [i["key"] if isinstance(i, dict) and "key" in i else i for i in raised]
    out["cleared"] = list(cleared)
    if raw.get("source_errors"):
        out["source_errors"] = raw["source_errors"]
    intake_err = (raw.get("intake") or {}).get("error") if isinstance(raw.get("intake"), dict) else None
    if intake_err:
        out["intake_error"] = intake_err
    return out


# @beacon[
#   id=oc-managers@main,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read-only Manager directory with unchanged routing: keeper and standing roles, sign-in warnings, archive health, the stored Workflowy budget, the stored Stores census line and the reaping line (host lifecycle beside Meta's watch queue). Size readings use their last local reports; neither measures a store. Never scan session state or the nodes cache for these lines; JSON carries all three. Its JSON envelope carries schema managers-status/1 beside the fifteen public keys. Exit 1 when the primary is unknown.,
# ]
def main(argv=None) -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    ap = argparse.ArgumentParser(prog="oc.sh managers", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--session", help="who you are: NNN (a primary) or NNN-x (a sub-session); default: your own "
                                      "conversation")
    ap.add_argument("--json", action="store_true", help="print the same as one JSON object")
    a = ap.parse_args(argv)
    if a.session is not None and not norm(a.session):
        ap.error(f"--session {a.session!r} is not NNN or NNN-x (e.g. 260, 258-a)")
    state = asyncio.run(manager_state(session=a.session))
    from claude_headless.accounts import login_statuses
    state["claude_logins"] = login_statuses()
    state["archive"] = archive_health()
    state["workflowy_size"] = workflowy_size_health()
    state["stores"] = stores_health()
    state["reaping"] = reaping_health(state.get("standing"))
    if a.json:
        payload = public(state)
        payload["schema"] = "managers-status/1"
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(render(state))
    return 0 if state["current"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
