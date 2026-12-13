#!/usr/bin/env python3
"""List a Manager's background doorbells and still-running starts, without changing anything.

    oc.sh doorbells                         # this conversation, from its runtime's own execution identity
    oc.sh doorbells --manager cc-12345678   # a Claude Manager conversation (a unique cc- prefix works)
    oc.sh doorbells --manager ses_e817ae9a  # an OpenCode Manager session (a unique ses_ prefix works)
    oc.sh doorbells --manager agy-12345678  # a stored native Manager (a unique agy- prefix works)
    oc.sh doorbells --session 226           # Manager-Session label, possibly several conversations
    oc.sh doorbells --all

All three Manager runtimes are shown. Native Neon Managers use the existing host's stored role selection,
state task coverage and waiter registry; unexposed task commands do not invent a target. A Claude Manager's bells
are its host background tasks; an OpenCode
Manager's are its live native shells (`/api/shell` — version 2.0.24's ShellGroup, "List currently
running shell commands", Location-scoped) whose command is a recognized doorbell (`seat wait`, a
`--fork-self` call, a timer). `/api/job` is not a public route in that version: Job is a core
service, so shells are the surface. A shell carries its creating session in `metadata.sessionID`;
the shell tool's history `metadata.shellID` ties a tool call to its shell and is used only to join
a fork call to its fork by the exact `fork_call` id (bounded to that Manager's last SHELL_HISTORY
assistant messages; no other session's history is read). The existing doorbell registry
(~/.local/state/opencode-companion/doorbells/) is read lock-free and read-only to confirm a live
waiter when no shell lists it; nothing is written or registered.

A Manager is a ROOT session whose actual agent is manager/manager-gpt and whose metadata carries
no seat/worker/helper/fork ownership stamp (`oc_running.is_manager_session`). A title or the
Manager-Session stamp is provenance, never authority. The caller's own runtime is decided by its
nearest process ancestor, so an OPENCODE_SESSION_ID inherited from a Claude Code shell (or the
reverse) cannot select the wrong Manager. No Workflowy reads, persistent cache, registration,
re-arming or host controls.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import shlex
import sys
import time
import urllib.parse

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_backend
import oc_claude
import oc_doorbell
import oc_running
import seat_turn
from session_kinds import has_trait
from engine.meta.rules import session_of
from oc_client import oc_get, oc_list, oc_recent_messages
from oc_unbog import session_name

REPO = Path(__file__).resolve().parent.parent
SESSION_ID = re.compile(r"(?:(?:cc-|agy-|ses_)[\w-]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
CC_ID = re.compile(r"cc-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
TERMINAL = {"completed", "failed", "killed", "stopped"}
SHELL_HISTORY = 60                       # bounded recent assistant messages, one Manager, for a shell → tool-call join
RECENT_START_S = 24 * 3600               # an unreadable active map: only recent starts are listed, as liveness unknown


def plain(value):
    return " ".join(str(value or "").split())


def number(value):
    text = str(value or "")
    m = re.fullmatch(r"0*(\d+)(-[a-z])?", text, re.I)
    return str(int(m[1])) + (m[2] or "").lower() if m else None


def age(stamp, now):
    if not isinstance(stamp, (int, float)):
        return "? (start time unavailable)"
    seconds = max(0, int(now - stamp))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    return f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


# @beacon[
#   id=oc-doorbells@host_records,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=The Claude records a doorbell listing starts from, asked never read off every record: every Manager at any age (inventory by role), everything v1 calls live (the busy set and live starts, a kept tombstone included), and every session active since the oldest live fork launched or the oldest unfinished background task of a live Manager began, at least the unsent-start grace (a fork a task launched, the Conductors a live fork launched, a start still sending).,
# ]
def host_records(call, now=None, since=()):
    """[summary row] by id: the Managers (any age), v1 `list live`, and `inventory by window` back to the oldest of: a
    live Manager's unfinished task start, a live fork's launch, any moment in `since`, and oc_claude.UNSENT_GRACE ago. A
    session a fork launched or a task started is newer than that fork or task, so the window holds every one of them."""
    from claude_headless.client import list_all
    from oc_claude_view import asked_rows
    now = time.time() if now is None else now
    rows = {r["execution_id"]: r for r in asked_rows(call, "role", ["Manager"])}
    for r in list_all(call, live=True, summary=True):
        if isinstance(r, dict) and r.get("execution_id"):
            rows.setdefault(r["execution_id"], r)
    return window_records(call, list(rows.values()), now, since)


def window_records(call, records, now, since=()):
    """Extend the window using canonical card work, never the pre-admission seat_busy marker."""
    from oc_claude_view import asked_rows
    starts = [*since]
    for r in records:
        if r.get("role") == "Manager" and r.get("owner") in ("host", "draining"):
            starts += [t.get("started_at") for t in (r.get("background_tasks") or {}).values()
                       if isinstance(t, dict) and t.get("status") not in TERMINAL]
        kind = (r.get("labels") or {}).get("kind")
        if (kind == "fork" or has_trait(kind, "is_fork")) and _work_live(r) is not False:
            starts.append(r.get("first_launched_at"))
    oldest = min((s for s in starts if isinstance(s, (int, float)) and not isinstance(s, bool)), default=now)
    rows = {r["execution_id"]: r for r in records if r.get("execution_id")}
    for r in asked_rows(call, "window", [max(oc_claude.UNSENT_GRACE, now - oldest + 60)]):
        rows.setdefault(r["execution_id"], r)
    return [rows[eid] for eid in sorted(rows)]

def _work_live(record):
    """A stored card's orthogonal work verdict, including unknown rather than a false idle."""
    from session_card import assess, from_claude_row
    body = {**record, "id": record.get("id") or record.get("execution_id")}
    return assess(from_claude_row(body, store_identity=(record.get("store") or {}).get("identity")))["work"]["turn_live"]


# @beacon[
#   id=oc-doorbells@related_records,
#   slice_labels=opc-basic,opc-engine,
#   kind=ast,
#   comment=The Claude records a doorbell listing adds (never every record): exact ids, and each named program's sessions at any age, which are Meta's members (spec VXED27 §5 M9; oc_meta.members, its index else its fresh read, never the host's own program column), all asked of the host by id in one indexed question.,
# ]
def related_records(call, records, *, ids=(), programs=(), meta=None):
    """`records` plus the sessions these keys select, in one indexed question (never every record): exact ids, and a
    program's sessions at any age, which are Meta's members (``oc_meta.members``, of ``meta`` when given: a compare's),
    each asked of the host by id."""
    from engine.meta.rules import program_handle
    from oc_claude_view import asked_rows
    have = {r.get("execution_id") for r in records}
    members = set()
    if programs:
        import oc_meta
        members, unread = oc_meta.members([h for h in map(program_handle, programs) if h], meta=meta)
        for part in unread:     # said, never read as none
            print(f"(note: Meta could not answer {', '.join(part)} whole: its sessions here are a lower bound)",
                  file=sys.stderr)
    found = asked_rows(call, "ids", sorted({i for i in [*ids, *members] if CC_ID.fullmatch(str(i or "")) and i not in have}))
    out = list(records)
    for r in found:
        if r.get("execution_id") not in have:
            have.add(r["execution_id"])
            out.append(r)
    return out


def related_claude(call, records, bells, registry=(), now=None):
    """`records` plus every Claude session the listing names, so it reads as it did over every record: each bell's and
    each live registry waiter's target (by id); the Conductors a fork a bell waits on launched (the window back to that
    fork's launch: they are newer than it); every session of each busy Conductor's program and the launchers its
    Conductors name (by program, then by id: a fork's program successors)."""
    def labels(r):
        return r.get("labels") if isinstance(r.get("labels"), dict) else {}

    def conductor(r):
        kind = labels(r).get("kind")
        return (not has_trait(kind, "is_fork")
                and (kind == "conductor" or r.get("role") == "conductor"))

    now = time.time() if now is None else now
    records = related_records(call, records, ids=[c.get("target") for b in bells for c in b["targets"]]
                              + [w.get("target") for w in registry or ()])
    waited = {c.get("target") for b in bells for c in b["targets"] if c.get("fork")}
    older = [r.get("first_launched_at") for r in records   # a busy fork's launch is in host_records' window already
              if r.get("execution_id") in waited and _work_live(r) is False]
    if older:
        records = window_records(call, records, now, older)
    programs = [r.get("program") or labels(r).get("program_core")
                 for r in records if conductor(r) and _work_live(r) is not False]
    records = related_records(call, records, programs=programs)
    return related_records(call, records, ids=[labels(r).get("launched_by") for r in records if conductor(r)])


# @beacon[
#   id=oc-doorbells@_room_names,
#   slice_labels=opc-manager,opc-room-api,
#   kind=ast,
#   comment=Shared CLI display names and typed Manager numbers through read-only Room.marks(kind="name"), draining every page and closing the store on success or refusal. Native cc-/agy- prefixes drop and ses_ keys stay; empty names retain their typed numbers. No AppRoomHub is imported or started.,
# ]
def _room_names():
    """Active name marks and typed Manager stamps by native key, without an in-process App Hub."""
    from engine.room import Room
    room = Room.open()
    try:
        names, session_numbers = {}, {}
        cursor = None
        while True:
            page = room.marks(kind="name", limit=100, cursor=cursor)
            if page.get("ok") is False or page.get("error"):
                error = page.get("error") or {}
                raise ValueError(f"{error.get('code') or 'name marks unavailable'}: "
                                 f"{error.get('message') or 'Room refused the name marks read'}")
            for row in page.get("items") or ():
                subject = row.get("subject") or ""
                if subject.startswith("session:cc-"):
                    native = subject[len("session:cc-"):]
                elif subject.startswith("session:agy-"):
                    native = subject[len("session:agy-"):]
                elif subject.startswith("session:ses_"):
                    native = subject[len("session:"):]
                else:
                    continue
                value = row.get("value")
                if isinstance(value, str) and value:
                    names[native] = value
                stamped = (row.get("meta") or {}).get("manager_session")
                if stamped:
                    session_numbers[native] = str(stamped)
            if not page.get("has_more"):
                return names, session_numbers
            cursor = page["next_cursor"]
    finally:
        room.store.close()


# @beacon[
#   id=oc-doorbells@manager_number,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=One typed Manager number reader for either native runtime: immutable labels.manager_session, record.manager_session, then Room name-mark metadata by the Claude native UUID or Antigravity host UUID; never display titles or transcript prose.,
# ]
def manager_number(record, session_numbers=None):
    """Typed Manager number for a native Manager, using host identity rather than Antigravity conversation identity."""
    labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
    eid = str(record.get("execution_id") or "")
    native_uuid = ((record.get("host_uuid") or eid[4:]) if eid.startswith("agy-")
                   else record.get("native_uuid") or (eid[3:] if eid.startswith("cc-") else ""))
    mapped = session_numbers.get(native_uuid) if isinstance(session_numbers, dict) and native_uuid else None
    return number(labels.get("manager_session")) or number(record.get("manager_session")) or number(mapped)


# @beacon[
#   id=oc-doorbells@manager_scopes,
#   slice_labels=opc-basic,opc-claude-seats,opc-manager,
#   kind=ast,
#   comment=Native Manager scopes keyed by exact execution id: stored role Manager is authority, manager_number supplies typed numbering, and the id selects Claude or Antigravity; worker forks are excluded irrespective of title or relay labels.,
# ]
def manager_scopes(records, names, read_label=lambda path: None, *, session_numbers=None):
    """Stored Claude or Antigravity Manager records, never title-inferred workers."""
    scopes = {}
    for r in records:
        if r.get("role") != "Manager":
            continue
        eid = r["execution_id"]
        labels = r.get("labels") or {}
        native = eid.startswith("agy-")
        identity = r.get("host_uuid") or eid[4:] if native else r.get("native_uuid") or eid[3:]
        title = names.get(identity) or labels.get("title") or ""
        stamped = manager_number(r, session_numbers)
        nums = {stamped} - {None}
        scopes[eid] = {"backend": "antigravity" if native else "claude", "record": r, "title": title, "numbers": nums}
    return scopes


# @beacon[
#   id=oc-doorbells@opencode_managers,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=OpenCode Manager scope: only a session oc_running.is_manager_session accepts (a root actual manager/manager-gpt agent with no seat/worker/helper/fork ownership stamp); the Manager-Session number comes solely from metadata.manager_session, never from title text.,
# ]
def opencode_managers(sessions):
    """OpenCode Manager conversations → {sid: {backend, record, title, numbers}}."""
    scopes = {}
    for s in sessions or []:
        if not isinstance(s, dict) or not s.get("id") or not oc_running.is_manager_session(s):
            continue
        title = plain(s.get("title"))
        md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
        stamped = number(md.get("manager_session"))
        numbers = {stamped} if stamped else set()
        scopes[s["id"]] = {"backend": "opencode", "record": s, "title": title, "numbers": numbers}
    return scopes


def calling_runtime(env, runtime=None):
    """Use the nearest known runtime, otherwise its execution handle. Native child environments clear inherited
    Claude and OpenCode identities; AGY_CONTEXT_EXECUTION_ID identifies a native worker, never a terminal."""
    if runtime in ("claude", "opencode", "antigravity"):
        return runtime
    if env.get("AGY_CONTEXT_EXECUTION_ID"):
        return "antigravity"
    if env.get("CC_CONTEXT_EXECUTION_ID"):
        return "claude"
    if env.get("OPENCODE_SESSION_ID"):
        return "opencode"
    return None


# @beacon[
#   id=oc-doorbells@select_managers,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Select typed Managers on all runtimes by all, session number, explicit execution prefix or the caller's nearest runtime identity; native agy selection reuses stored Manager scopes rather than a second inventory or a display-title inference.,
# ]
def select_managers(args, host, records, scopes, env, opencode=None, runtime=None):
    """Choose among already typed Manager scopes; native worker forks never become candidates."""
    # not a Manager test: it chooses among Managers already decided (is_manager_session, the host's role) (§5)
    opencode = opencode or {}
    every = {**scopes, **opencode}
    if args.all:
        return list(every), set().union(*(s["numbers"] for s in every.values())) if every else set()
    if args.session is not None:
        n = number(args.session)
        if n is None:
            raise ValueError("--session takes a Manager-Session number, e.g. 226")
        return [key for key, s in every.items() if n in s["numbers"]], {n}
    handle = (args.manager or "").strip().strip("`'\"")
    if handle:
        if handle.startswith("agy-"):
            hits = [eid for eid in scopes if eid == handle] or [eid for eid in scopes if eid.startswith(handle)]
            if len(hits) == 1:
                return hits, set(scopes[hits[0]]["numbers"])
            raise ValueError(f"{handle} names {'several native Managers; use the full id' if hits else 'no stored native Manager'}")
        hits = [sid for sid in opencode if sid == handle] or [sid for sid in opencode if sid.startswith(handle)]
        if len(hits) == 1:
            return [hits[0]], set(opencode[hits[0]]["numbers"])
        if len(hits) > 1:
            raise ValueError(f"{handle} names several OpenCode sessions; use the full ses_ id")
        if handle.startswith("ses_"):
            raise ValueError(f"{handle} is not an OpenCode Manager session (a root manager/manager-gpt agent with no "
                             "seat ownership); use --manager, --session NNN or --all")
        if host is None:
            raise oc_backend.SeatError("❌ the Claude host is unavailable; a Claude Manager handle cannot be checked now. "
                                       "Use --manager ses_…, --session NNN or --all for OpenCode.")
        eid = oc_backend.resolve_claude_id(handle, host, records)
        if eid not in scopes:
            raise ValueError(f"{eid} is not a host Manager conversation; use --manager, --session or --all")
        return [eid], set(scopes[eid]["numbers"])
    runtime = calling_runtime(env, runtime)
    if runtime == "antigravity":
        eid = str(env.get("AGY_CONTEXT_EXECUTION_ID") or "")
        if eid not in scopes or scopes[eid].get("backend") != "antigravity":
            raise ValueError(f"{eid or 'the caller'} is not a stored Antigravity Manager; use --manager, --session or --all")
        return [eid], set(scopes[eid]["numbers"])
    if runtime == "opencode":
        sid = str(env.get("OPENCODE_SESSION_ID") or "")
        if not sid.startswith("ses_"):
            raise ValueError("no calling OpenCode Manager in OPENCODE_SESSION_ID; use --manager ses_…, "
                             "--session NNN or --all")
        if sid not in opencode:
            raise ValueError(f"{sid} is not an OpenCode Manager session (a root manager/manager-gpt agent with no "
                             "seat ownership); use --manager, --session NNN or --all")
        return [sid], set(opencode[sid]["numbers"])
    if runtime == "claude":
        eid = str(env.get("CC_CONTEXT_EXECUTION_ID") or "")
        if not CC_ID.fullmatch(eid):
            raise ValueError("no calling Claude Manager in CC_CONTEXT_EXECUTION_ID; use --manager cc-…, "
                             "--session NNN or --all")
        if host is None:
            raise oc_backend.SeatError("❌ the Claude host is unavailable; the calling conversation cannot be checked now")
        eid = oc_backend.resolve_claude_id(eid, host, records)
        if eid not in scopes:
            raise ValueError(f"{eid} is not a host Manager conversation; use --manager, --session or --all")
        return [eid], set(scopes[eid]["numbers"])
    raise ValueError("no calling Manager in CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID or OPENCODE_SESSION_ID; "
                     "use --manager, --session NNN or --all")


def option(args, name, default=None):
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1:]
    return default


def strip_session(argv):
    """`oc_seat.py --session 227-a ‹subcommand›`: the Manager-Session stamp comes before the subcommand."""
    while argv and (argv[0] == "--session" or argv[0].startswith("--session=")):
        argv = argv[2:] if argv[0] == "--session" else argv[1:]
    return argv


def command_calls(command):
    """Display-only shell reading. Recognize executed launcher argv, not quoted examples or descriptions.

    Pipelines, loops, timeout/env wrappers and shell -c are common on doorbells, and a seat's own
    `--session NNN-x` stamp may precede its subcommand. This is deliberately not the host's stop-admission
    grammar: nothing here authorizes an effect.
    """
    if not isinstance(command, str):
        return []
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
        lex.whitespace_split = True
        words = list(lex)
    except ValueError:
        return []
    groups, group = [], []
    for word in words:
        if word and all(c in ";&|()" for c in word):
            groups.append(group)
            group = []
        else:
            group.append(word)
    groups.append(group)
    found = []
    for argv in groups:
        while argv and (argv[0] in ("do", "then", "while", "until", "exec", "env")
                        or re.fullmatch(r"[A-Za-z_]\w*=.*", argv[0])):
            argv = argv[1:]
        if argv and Path(argv[0]).name == "timeout":
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                argv = argv[1:]
            argv = argv[1:]
        if argv and Path(argv[0]).name in ("bash", "sh"):
            if len(argv) >= 3 and argv[1] in ("-c", "-lc"):
                found.extend(command_calls(argv[2]))
                continue
            argv = argv[1:]
        elif argv and re.fullmatch(r"python(?:3(?:\.\d+)?)?", Path(argv[0]).name):
            argv = argv[1:]
            while argv and argv[0].startswith("-"):
                flag, argv = argv[0], argv[1:]
                if flag == "-X":
                    argv = argv[1:]
        if not argv:
            continue
        script = Path(argv[0]).name
        if script == "oc.sh":
            argv = argv[1:]
        elif script in ("oc_seat.sh", "oc_seat.py", "oc_claude.py"):
            argv = ["seat", *argv[1:]]
        elif script == "oc_timer.py":
            argv = ["timer", *argv[1:]]
        else:
            continue
        if argv[:1] == ["seat"]:
            argv = ["seat", *strip_session(argv[1:])]
        if argv[:1] == ["timer"]:
            found.append({"kind": "timer", "target": " ".join(argv[1:])})
        elif argv[:2] == ["seat", "wait"]:
            # A fork's bell: `wait --fork ID`, or the older spelling `--forklift ID` (one flag; the id may stand apart).
            args = argv[2:]
            flag, socket = next((a for a in args if a in ("--fork", "--forklift")), None), option(args, "--socket")
            named = option(args, flag) if flag else None
            fork = (named if named and SESSION_ID.fullmatch(named)
                    else next((a for a in args if SESSION_ID.fullmatch(a)), None)) if flag else None
            target = fork or socket or next((a for a in args if SESSION_ID.fullmatch(a)), None)
            found.append({"kind": "fork wait" if flag else "seat wait", "target": target,
                          "socket": bool(socket), "fork": fork, "mode": option(args, "--doorbell", "auto")})
        elif argv[:2] == ["seat", "quick"] and "--fork-self" in argv:
            # Every fork call is a fork's bell; --forklift is only the call's hint.
            found.append({"kind": "fork call", "fork_self": True, "mode": option(argv, "--doorbell", "auto"),
                          "title": option(argv, "--title")})
    return found


# @beacon[
#   id=oc-doorbells@task_input,
#   slice_labels=opc-claude-seats,
#   kind=ast,
#   comment=Ask the host for this task's exact retained input and parse only that; a lean projection, an oversize payload or an absent row is explicitly unavailable and never proves coverage.,
# ]
def task_input(host, record, task):
    """The host's own retained tool input for this exact task (never a snapshot, a summary or a cropped command)."""
    try:
        answer = host.call("background_task_input", execution_id=record["execution_id"],
                           generation=record.get("generation"), tool_use_id=task.get("tool_use_id"),
                           task_id=task.get("task_id"), run_id=task.get("run_id"), wait=False)
    except (oc_backend.SeatError, ValueError, TypeError) as e:
        return None, None, "full input unavailable: " + plain(e)
    item = answer.get("input") if isinstance(answer, dict) else None
    if not isinstance(item, dict) or answer.get("available") is not True:
        return None, None, ("full input oversize; unavailable" if isinstance(answer, dict) and answer.get("oversize")
                            else "full input not exposed by the host")
    try:
        payload = json.loads(item["input_raw"])
    except (KeyError, TypeError, ValueError):
        return None, None, "full input unreadable"
    if not isinstance(payload, dict):
        return None, None, "full input unreadable"
    return {"name": item.get("tool_name"), **payload}, payload.get("command"), ""


def live_tasks(host, managers, scopes, records):
    bells, notes = [], []
    for eid in managers:
        r = scopes[eid]["record"]
        tasks = r.get("background_tasks") or {}
        if r.get("owner") not in ("host", "draining"):
            if tasks or r.get("owner") == "unknown":
                notes.append(f"{eid}: task liveness {r.get('owner') or 'unknown'}; stale/unproved tasks not counted live")
            continue
        if r.get("background_level_known") is False or (r.get("background_unsettled") and not tasks):
            notes.append(f"{eid}: background task level unsettled; this list may be incomplete")
        for tid, task in tasks.items():
            if task.get("status") in TERMINAL:
                continue
            source, command, note = task_input(host, r, {**task, "task_id": tid})
            # Only the exact retained input is classified; an unavailable one shows no target and claims no coverage.
            calls = [] if note else command_calls(command)
            # The immutable fork_call join identifies the fork even before its launch call prints an id.
            linked = [f for f in records if (f.get("forked_from") or (f.get("labels") or {}).get("forked_from")) == eid
                      and (f.get("labels") or {}).get("fork_call") == task.get("tool_use_id")
                      and task.get("tool_use_id")]
            targets = []
            kinds, descriptions = [], []
            for call in calls:
                kinds.append(call["kind"])
                if call.get("fork_self"):
                    if len(linked) == 1:
                        call["target"] = call["fork"] = linked[0]["execution_id"]
                    else:
                        descriptions.append(f"{call.get('title') or '?'} (fork id not yet exposed)")
                if call.get("target"):
                    descriptions.append(call["target"])
                    if call.get("mode") != "none":
                        targets.append(call)
            if not kinds:
                kinds = ["native child" if task.get("task_type") == "local_agent" else "background task"]
                descriptions = ["target unavailable"]
            bells.append({"manager": eid, "id": tid, "task": task, "kind": ", ".join(dict.fromkeys(kinds)),
                          "description": "; ".join(descriptions), "targets": targets, "command": command,
                          "label": task.get("description") or (source or {}).get("description") or "",
                          "note": note, "source": (source or {}).get("name") or task.get("task_type")})
    return bells, notes


# @beacon[
#   id=oc-doorbells@agy_tasks,
#   slice_labels=opc-manager,opc-claude-seats,
#   kind=ast,
#   comment=Read native Manager task facts from the existing state owner and display their actual coverage; do not reconstruct commands from transcript prose or infer targets from task ids, and keep registered waiter coverage separate.,
# ]
def agy_tasks(host, managers):
    """Native task inventory, with honest unknown target or coverage when the host supplies no command evidence."""
    import oc_agy
    bells, notes = [], []
    for eid in managers:
        try:
            record = oc_agy.state(host, eid) or {}
            tasks = record.get("tasks") or {}
            if record.get("owner") != "owned":
                notes.append(f"{eid}: native task liveness {record.get('owner') or 'UNKNOWN'}; no live task claimed")
                continue
            if tasks.get("coverage") != "complete":
                notes.append(f"{eid}: native task coverage UNKNOWN; listed tasks are only observed facts")
            for task in tasks.get("items") or []:
                if task.get("state") in TERMINAL:
                    continue
                bells.append({"manager": eid, "id": task.get("id") or "unknown task", "task": task,
                              "kind": "background task", "description": "target unavailable", "targets": [],
                              "command": None, "label": "", "note": "native task command is not exposed",
                              "source": "manage_task"})
        except oc_backend.SeatError as error:
            notes.append(f"{eid}: native task inventory UNKNOWN ({plain(error)})")
    return bells, notes


def opencode_shells(managers, scopes, *, get=None):
    """A selected OpenCode Manager's live native shells, from the public Location-scoped `/api/shell` list.

    One bounded GET per distinct session directory (all Manager sessions usually share one). A shell is
    attributed by `metadata.sessionID`, the creating session the shell tool stamps. Returns ([(manager, Info)], notes).
    """
    get = oc_get if get is None else get
    found, notes, cache = [], [], {}
    for sid in managers:
        record = scopes[sid]["record"]
        location = record.get("location") if isinstance(record.get("location"), dict) else {}
        directory = location.get("directory")
        path = "/api/shell" + ("?" + urllib.parse.urlencode({"location[directory]": directory}) if directory else "")
        if path not in cache:
            try:
                data = get(path, timeout=10)
                if not isinstance(data, list):
                    raise ValueError("unexpected shell-list response")
                cache[path] = data
            except Exception as e:  # noqa: BLE001 — an unreadable location is not an empty shell list
                cache[path] = None
                notes.append(f"OpenCode shells UNKNOWN at {directory or 'the default location'}: "
                             f"{plain(e) or type(e).__name__}")
        for shell in cache[path] or []:
            if (isinstance(shell, dict) and shell.get("status") == "running"
                    and (shell.get("metadata") or {}).get("sessionID") == sid):
                found.append((sid, shell))
    return found, notes


def shell_tool_ids(sid, shell_ids, *, recent=None):
    """{shell id: the native tool-call id that created it} from a bounded window of THIS Manager's history.

    The shell tool part's state metadata carries `shellID`; the part's own `id` is the native tool id a
    fork's `fork_call` names. Any read problem is an empty map: the join then falls back to the title.
    """
    recent = oc_recent_messages if recent is None else recent
    wanted, ids = set(shell_ids), {}
    try:
        for message in recent(sid, SHELL_HISTORY, type="assistant"):
            for part in (message.get("content") or []):
                if not isinstance(part, dict) or part.get("type") != "tool":
                    continue
                if part.get("name") not in ("shell", "bash"):
                    continue
                state = part.get("state") if isinstance(part.get("state"), dict) else {}
                shell = (state.get("metadata") or {}).get("shellID")
                if shell in wanted and isinstance(part.get("id"), str) and part["id"]:
                    ids.setdefault(shell, part["id"])
    except Exception:  # noqa: BLE001 — a history read is a convenience, never a doorbell's authority
        return {}
    return ids


def fork_title(title, stamped):
    """True when a fork's stamped title ends with the call's exact --title (`… · T`)."""
    title, stamped = plain(title), plain(stamped)
    return bool(title) and (stamped == title or stamped.endswith("· " + title) or stamped.endswith("▸ " + title))


def fork_for_call(call, manager, sessions, shell, tool_id=None):
    """The ONE registered manager_fork or legacy fork this Manager call created, or None.

    Exact `fork_call` first (the native tool-call id, or the shell id if that is what got stamped), else
    the call's exact --title among forks created after this shell started — only when exactly one matches.
    Several title matches is no match: this is display, and a claim is never a guess.
    """
    shell_id = str(shell.get("id") or "")
    started = (shell.get("time") or {}).get("started")
    matches = []
    for s in sessions:
        md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
        if md.get("kind") not in ("manager_fork", "fork") or md.get("forked_from") != manager:
            continue
        exact = {str(md.get("fork_call") or ""), str(md.get("fork_shell") or "")}
        if (tool_id and tool_id in exact) or (shell_id and shell_id in exact):
            return s
        created = (s.get("time") or {}).get("created")
        if (fork_title(call.get("title"), s.get("title"))
                and (not isinstance(started, (int, float)) or not isinstance(created, (int, float))
                     or created >= started)):
            matches.append(s)
    return matches[0] if len(matches) == 1 else None


# @beacon[
#   id=oc-doorbells@opencode_bells,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=An OpenCode Manager's live shells as doorbell rows exactly like a Claude host's background tasks: only a shell whose command is a recognized doorbell becomes a bell (a running build is not one), its parsed wait/fork call gives the targets, a fork call is joined to its fork by the exact fork_call id (native tool id or shell id) or a unique exact --title, an unjoined fork is left unwatched with no id claimed, and a FOREGROUND call's still-running shell watches nothing (that call returns; the Manager must re-arm). No other session's history is read.,
# ]
def opencode_bells(managers, shells, sessions, *, tool_ids=None):
    tool_ids = tool_ids or {}
    bells = []
    for manager, shell in shells:
        calls = command_calls(shell.get("command"))
        if not calls:
            continue                     # a running shell that is not a doorbell is not listed as one
        started = (shell.get("time") or {}).get("started")
        tool_id = tool_ids.get(shell.get("id"))
        targets, kinds, descriptions = [], [], []
        for call in calls:
            kinds.append(call["kind"])
            foreground = False
            if call.get("fork_self"):
                fork = fork_for_call(call, manager, sessions, shell, tool_id)
                if fork is not None:
                    call["target"] = call["fork"] = fork["id"]
                    md = fork.get("metadata") if isinstance(fork.get("metadata"), dict) else {}
                    # A FOREGROUND call returns after the start: this shell is the start, not the bell.
                    foreground = md.get("fork_mode") == "foreground"
                else:
                    descriptions.append(f"{call.get('title') or '?'} (fork id not yet exposed)")
            if call.get("target"):
                descriptions.append(call["target"])
                if call.get("mode") != "none" and not foreground:
                    targets.append(call)
        bells.append({"manager": manager, "id": shell.get("id"), "kind": ", ".join(dict.fromkeys(kinds)),
                      "description": "; ".join(descriptions), "targets": targets,
                      "command": shell.get("command"), "label": "", "note": "", "source": "shell",
                      "task": {"started_at": started / 1000.0 if isinstance(started, (int, float)) else None,
                               "tool_use_id": tool_id, "task_type": "shell"}})
    return bells


def registered_waiters(directory=None):
    """Every LIVE waiter in the existing doorbell registry, read-only and lock-free (writers replace whole files).

    Returns [{target, conversation, label, started}]. A missing directory or an unreadable file is skipped:
    this is confirmation evidence, and the shell list remains the primary surface.
    """
    root = Path(directory) if directory else oc_doorbell.state_dir()
    rows = []
    try:
        files = sorted(root.glob("*.json"))
    except OSError:
        return rows
    for path in files:
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        target = plain(doc.get("target") or path.stem)
        for waiter in doc.get("waiters") or []:
            if isinstance(waiter, dict) and oc_doorbell.alive(waiter):
                rows.append({"target": target, "conversation": str(waiter.get("conversation") or ""),
                             "label": waiter.get("label"), "started": waiter.get("started")})
    return rows


def resolved_waiters(waiters, sessions):
    """Resolve a registry target spelled as a unique session prefix (or an AP socket form) to the session id."""
    from oc_socket_wait import canonical
    known = {s["id"] for s in sessions if isinstance(s, dict) and s.get("id")}
    for waiter in waiters:
        target = canonical(waiter.get("target") or "")
        if target not in known:
            hits = [sid for sid in known if sid.startswith(target)]
            if len(hits) == 1:
                target = hits[0]
        waiter["target"] = target
    return waiters


def registry_watchers(session, waiters):
    """Live registered waiters ON this very session (its id or socket), never the session itself."""
    from oc_socket_wait import canonical
    md = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    identities = {session.get("id")}
    if md.get("socket"):
        identities.add(canonical(md["socket"]))
    return [w for w in waiters or []
            if w.get("target") in identities and w.get("conversation") != session.get("id")]


def sessions_from(records, opencode):
    """Project existing host cards through each runtime's shared session adapter, preserving launch metadata."""
    sessions = []
    for r in records:
        if str(r.get("execution_id") or "").startswith("agy-"):
            from engine.meta.rules import agy_session
            s = agy_session(r)
        else:
            s = session_of(r)
        s["metadata"].update(r.get("labels") or {})
        s["role"], s["record"] = r.get("role"), r
        sessions.append(s)
    for s in opencode or []:
        if isinstance(s, dict) and s.get("id"):
            sessions.append({**s, "backend": "opencode"})
    return sessions


def normalize_targets(bells, host, records, sessions):
    """The waiter resolves ids before arming; compare those same identities, not its original short spelling."""
    from oc_socket_wait import canonical
    known = {s["id"] for s in sessions}
    for bell in bells:
        for call in bell["targets"]:
            target = call["target"]
            if call.get("socket"):
                call["target"] = canonical(target)
            elif target not in known:
                try:
                    if oc_backend.is_claude_handle(target):
                        if host is None:
                            raise oc_backend.SeatError("the Claude host is unavailable")
                        call["target"] = oc_backend.resolve_claude_id(target, host, records)
                    else:
                        hits = [sid for sid in known if sid.startswith(target)]
                        if len(hits) == 1:
                            call["target"] = hits[0]
                        else:
                            bell["note"] = f"target identity UNKNOWN: {target} (not an exact or unique prefix)"
                except oc_backend.SeatError as e:
                    bell["note"] = "target identity UNKNOWN: " + plain(e)
            if call.get("fork"):
                call["fork"] = call["target"]


def opencode_live_forks(managers, sessions, now=None):
    """Unsent-start display uses the cap's same pending predicate; active and queued rows join separately."""
    from oc_manager_fork import pending_start
    return {s["id"] for s in sessions if (s.get("metadata") or {}).get("forked_from") in managers
            and pending_start(s, now)}


# @beacon[
#   id=oc-doorbells@started_sessions,
#   slice_labels=opc-basic,opc-manager,
#   kind=ast,
#   comment=List live registered Manager forks and historical fork rows with the same re-arm semantics and provenance scope; registered forks never establish Conductor programs or successors through inherited roles. Existing legacy liveness and quick-seat rules stay unchanged.,
# ]
def started_sessions(sessions, managers, numbers, active, live_forks, all_managers=False, label_scope=False,
                     unknown=(), now=None):
    forks = {s["id"]: s for s in sessions if (s.get("metadata") or {}).get("kind") in ("manager_fork", "fork")
             and ((s.get("metadata") or {}).get("forked_from") in managers or
                  (label_scope and number((s.get("metadata") or {}).get("manager_session")) in numbers))}
    # A fork that launched (launched_by: a Conductor names it) is a forklift, whatever its hint. Include current
    # successors of programs a fork launched, without claiming a bell follows a successor.
    programs, launched = {}, launched_by(sessions)
    for s in sessions:
        md = s.get("metadata") or {}
        if (md.get("launched_by") in forks and not has_trait(md.get("kind"), "is_fork")
                and (md.get("kind") == "conductor" or s.get("role") == "conductor")):
            root = md.get("program") or md.get("program_core")
            if root:
                programs[str(root).removeprefix("[ap:").removesuffix("]").upper()] = md["launched_by"]
    unknown, now = set(unknown), (time.time() if now is None else now)
    found = []
    for s in sessions:
        sid, md = s["id"], s.get("metadata") or {}
        live = sid in active or sid in live_forks
        unknown_here = False
        if not live and s.get("backend") in unknown:
            created = (s.get("time") or {}).get("created")
            live = isinstance(created, (int, float)) and now - created / 1000.0 < RECENT_START_S
            unknown_here = live
        if not live:
            continue
        root = md.get("program") or md.get("program_core")
        key = str(root).removeprefix("[ap:").removesuffix("]").upper() if root else None
        if sid in forks:
            kind = "forklift" if sid in launched else "fork"
            via = md.get("forked_from") or f"Manager-Session-{md.get('manager_session')} stamp"
        elif (not has_trait(md.get("kind"), "is_fork")
              and (md.get("kind") == "conductor" or s.get("role") == "conductor") and key in programs):
            kind, via = ("quick program" if md.get("quick_program") else "full program"), programs[key]
        elif (md.get("quick") and md.get("kind") == "seat" and not root
              and not any(md.get(k) for k in ("parent_seat", "conductor_sid", "conductor_id"))
              and (all_managers or number(md.get("manager_session")) in numbers)):
            kind, via = "quick seat", f"Manager-Session-{md.get('manager_session')} stamp"
        else:
            continue
        item = {"session": s, "kind": kind, "via": via}
        if unknown_here:
            item["phase"] = "liveness unknown"
        elif md.get("fork_launch_pending"):
            item["phase"] = "starting"
        found.append(item)
    return sorted(found, key=lambda x: ((x["session"].get("time") or {}).get("created") or 0, x["session"]["id"]))


def covered(bell, session, sessions):
    from oc_socket_wait import canonical
    sid, md = session["id"], session.get("metadata") or {}
    for call in bell["targets"]:
        target = call.get("target")
        if target == sid:
            return True
        if call.get("socket") and md.get("socket") and canonical(md["socket"]) == target:
            return True
        if call.get("program_target") == sid:
            return True
    return False


def launched_by(sessions) -> set:
    """Every session a Conductor in this listing names as its `launched_by` (contract [ap:NO3P6I] §2.2), joined over
    sessions already held. Registered forks never inherit holder roles; historical fallback behavior is unchanged."""
    return {md["launched_by"] for s in sessions
            if (md := s.get("metadata") or {}).get("launched_by")
            and not has_trait(md.get("kind"), "is_fork")
            and (md.get("kind") == "conductor" or s.get("role") == "conductor")}


def program_targets(bells, lookup, launched=None):
    """Mirror oc_seat.fork_wait for any fork's bell in mode program or auto (auto: the fork's RING line decides; a ring
    at the launch ends the call, and with it this claim): exactly one ignited Conductor, a quick program's, may be
    waited on (an allocated record is not a launch); two or more ring at the fork's end, so they give no coverage.
    `launched` (launched_by over the listing) limits the lookups to the forks that launched."""
    cache, notes = {}, []
    for bell in bells:
        for call in bell["targets"]:
            if not call.get("fork") or call.get("mode") not in ("program", "auto"):
                continue
            call.pop("program_target", None)
            target = call["target"]
            if launched is not None and target not in launched:
                continue
            if target not in cache:
                try:
                    cache[target] = lookup(target)
                except Exception as e:
                    cache[target] = ([], plain(e))
            rows, error = cache[target]
            ignited = [r for r in rows if r.get("ignited")]
            if error:
                notes.append(f"{target}: fork program coverage UNKNOWN: {error}")
            elif len(ignited) == 1 and ignited[0].get("quick"):
                call["program_target"] = ignited[0]["id"]
    return list(dict.fromkeys(notes))


def queued_starts(candidates, active, read_inbox):
    """The OpenCode wait also considers accepted inbox work, which can precede the active-session map."""
    rows = [s for s in candidates if s["id"].startswith("ses_") and s["id"] not in active]
    def read(s):
        try:
            return s, bool(read_inbox(s["id"])), None
        except Exception as e:
            return s, False, plain(e)
    pending, notes = set(), []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for s, queued, error in pool.map(read, rows):
            if queued or error:
                pending.add(s["id"])
                s["doorbell_activity"] = "unknown" if error else "queued"
            if error:
                notes.append(f"{s['id']}: OpenCode inbox UNKNOWN: {error}")
    return pending, notes


def rearm(item):
    sid = item["session"]["id"]
    if item["kind"] in ("fork", "forklift"):
        return f"oc.sh seat wait --fork {sid} --max 3000"   # every fork's bell (fork_wait), launched or not
    return f"oc.sh seat wait {sid} --max 3000"


def identity(s):
    md = s.get("metadata") or {}
    return " · ".join(plain(v) for v in (s.get("title"), md.get("socket"), md.get("program") or md.get("program_core"),
                                         f"fork_mode {md['fork_mode']}" if md.get("fork_mode") else None) if v)


def _watch_active(w: dict, active: set[str] | None = None) -> bool:
    """True when an engine watch is actively waiting (open and never rung, fork-claimed, or its target is active)."""
    if w.get("state") != "open":
        return False
    if not w.get("rang_at") or w.get("claimed_by"):
        return True
    target = w.get("target")
    if active is not None:
        return bool(target and target in active)
    return w.get("kind") not in ("finished", "result")


def inbox_lines(inbox: dict | None, by_id: dict, *, active: set[str] | None = None,
                collapse_all: bool = False) -> list[str]:
    """The engine's watches (oc_inbox_agent.watch_report: its keeper and watched programs, owner the Manager on
    duty), listed beside the Managers' bells and never registered as a Manager waiter."""
    from oc_common import cap_line, cap_list
    watches = (inbox or {}).get("watches") or []
    keeper = (inbox or {}).get("keeper") or {}
    if not watches and not keeper.get("live"):
        return []
    lines = ["", "The engine's watches (for the Manager on duty: a change of state reaches it, the inbox's batch while "
                 "it covers, else the primary at once):",
             f"  keeper · {'live' if keeper.get('live') else 'down'}" + (f" · pid {keeper['pid']}" if keeper.get("pid")
                                                                          else "")
             + (f" · {keeper['why']}" if keeper.get("why") else "")]
    if collapse_all:
        active_count = sum(1 for w in watches if _watch_active(w, active))
        noun = f"engine {'watch' if len(watches) == 1 else 'watches'} ({active_count} active)"
        shown, more = cap_list(watches, 0, flag="oc.sh inbox_agent watches", noun=noun)
    else:
        shown = [w for w in watches if _watch_active(w, active)]
        omitted = len(watches) - len(shown)
        more = cap_line(omitted, flag="oc.sh inbox_agent watches",
                        noun="rang/idle watch" if omitted == 1 else "rang/idle watches")
    for w in shown:
        target = w.get("target")
        lines.append(f"  {w.get('program') or '-'} · "
                     + (f"{target} · {identity(by_id[target])}" if target in by_id else target or "its Conductor not "
                                                                                                    "known yet")
                     + f" · {w['state']}"
                     + (" · the keeper looks at it" if w.get("waiting") else " · nothing looks at it now"
                        if w["state"] == "open" else "")
                     + (f" · rang {time.strftime('%H:%M', time.gmtime(w['rang_at']))} UTC ({w.get('kind')})"
                        if w.get("rang_at") else "")
                     + (f" · its stop goes to fork {w['claimed_by']}'s doorbell" if w.get("claimed_by") else ""))
    if more:
        lines.append("  " + more)
    return lines


# @beacon[
#   id=oc-doorbells@render,
#   slice_labels=opc-basic,opc-claude-seats,opc-room-api,
#   kind=ast,
#   comment=Render existing Manager doorbells, recorded watches and started-session coverage. Missing cached phases come from canonical Room session evidence, never a raw-record turn RPC or an invented running default; retain re-arm lines and existing concise projections.,
# ]
def render(managers, scopes, bells, started, sessions, notes, now, coverage_bells=None, registry=None, inbox=None,
           *, active=None, collapse_watches=False, collapse_quiet_managers=False):
    from oc_common import cap_line
    by_id = {s["id"]: s for s in sessions}
    coverage_bells = bells if coverage_bells is None else coverage_bells
    waiters = resolved_waiters(list(registry or []), sessions)
    inbox_open = [w for w in (inbox or {}).get("watches") or [] if w.get("state") == "open" and w.get("target")]
    for item in started:
        item["watchers"] = [b for b in coverage_bells if covered(b, item["session"], sessions)]
        item["registry_watchers"] = registry_watchers(item["session"], waiters)
        item["inbox_watchers"] = [w for w in inbox_open if w["target"] == item["session"]["id"]]
    unwatched = sum(not (item["watchers"] or item["registry_watchers"] or item["inbox_watchers"]) for item in started)
    lines = [f"{len(bells)} doorbells live · {unwatched} started session{'s' if unwatched != 1 else ''} unwatched"
             + (f" · the engine watches {len((inbox or {}).get('watches'))}" if (inbox or {}).get("watches")
                else ""), "", "Live doorbells:"]
    if not managers:
        lines.append("  (none)")
    else:
        quiet = 0
        shown_managers = 0
        for eid in managers:
            own = [b for b in bells if b["manager"] == eid]
            if collapse_quiet_managers and not own:
                quiet += 1
                continue
            shown_managers += 1
            scope = scopes[eid]
            title = plain(scope["title"])
            if not title:
                title = session_name(scope["record"]) if scope.get("backend") == "claude" else (
                    "Antigravity Manager" if scope.get("backend") == "antigravity" else "OpenCode Manager")
            lines.append(f"  {eid} · {title}" + (
                " (Antigravity)" if scope.get("backend") == "antigravity" else
                " (OpenCode)" if scope.get("backend") == "opencode" else ""))
            if not own:
                lines.append("    (none)")
            for b in own:
                targets = []
                for call in b["targets"]:
                    target = call["target"]
                    targets.append(target + (" · " + identity(by_id[target]) if target in by_id else ""))
                lines.append(f"    {b['id']} · {b['kind']} · {'; '.join(targets) or b['description']} · "
                             f"age {age(b['task'].get('started_at'), now)}")
                if b["label"]:
                    lines.append(f"      {plain(b['label'])}")
                if not b["targets"] or b["note"]:
                    lines.append(f"      exposed: {plain(b['command']) or plain(b['source']) or '(no tool input)'}")
                if b["note"]:
                    lines.append("      " + b["note"])
        if collapse_quiet_managers and not shown_managers:
            lines.append("  (none)")
        more_quiet = cap_line(quiet, flag="", noun="quiet manager" if quiet == 1 else "quiet managers")
        if more_quiet:
            lines.append("  " + more_quiet)
    lines.extend(inbox_lines(inbox, by_id, active=active, collapse_all=collapse_watches))
    lines.extend(["", "Started: running / scheduled / liveness unknown (idle is not an accepted Result):"])
    if not started:
        lines.append("  (none)")
    for item in started:
        s = item["session"]
        watching = ", ".join([f"{b['manager']}/{b['id']}" for b in item["watchers"]]
                             + [f"registry/{str(w.get('conversation') or '?')[:11]}…"
                                for w in item["registry_watchers"]]
                             + ["engine/watch" + ("" if ((inbox or {}).get("keeper") or {}).get("live")
                                                  else " (keeper down)")
                                for _ in item.get("inbox_watchers") or []])
        status = "watched · " + watching if watching else "unwatched"
        phase = item.get("phase") or s.get("doorbell_activity")
        if not phase:
            try:
                import oc_meta
                with oc_meta.open_room() as room:
                    answer = room.session(s["id"])
                    data = answer.get("data") or {}
                    phase = ("unknown" if oc_meta._room_status_token(answer) == "unknown" else
                             "gone" if (answer.get("error") or {}).get("code") == "not_found" else
                             data.get("phase") or "unknown")
            except Exception:  # noqa: BLE001 — unknown evidence is not a running default
                phase = "unknown"
        via = item["via"]
        source = scopes.get(via) if isinstance(via, str) else None
        if source and source.get("backend") == "opencode":
            via = f"{source.get('title') or 'OpenCode Manager'} ({via})"
        lines.append(f"  {s['id']} · {item['kind']} · {status} · {identity(s)} · via {via} · {phase}")
        if not watching:
            lines.append("    re-arm: " + rearm(item))
    if unwatched:
        lines.append(oc_doorbell.wake_line(
            f"the {unwatched} unwatched session{'s' if unwatched != 1 else ''} above "
            f"stop{'s' if unwatched == 1 else ''}", oc_doorbell.ONLY_LOOKS, "each one's re-arm line above"))
    if any(item["kind"] == "quick seat" for item in started):
        notes.append("Fresh quick seats have only a Manager-Session stamp, not an exact creating-conversation id.")
    if any(not b["targets"] and b["kind"] == "background task" for b in coverage_bells):
        notes.append("Some task targets are unavailable/unrecognized; unwatched means no confirmed matching doorbell.")
    if any(item["registry_watchers"] for item in started):
        notes.append("registry/… watchers are live waiters read from the existing doorbell registry (no shell listed them).")
    lines.extend("note: " + plain(n) for n in notes)
    return "\n".join(lines)


# @beacon[
#   id=oc-doorbells@main,
#   slice_labels=opc-basic,opc-claude-seats,opc-room-api,
#   kind=ast,
#   comment=Read-only Manager doorbell inventory across all three runtimes: paged Room name marks supply display names and typed numbers without an App Hub; unavailable names are explicit and retain host-label provenance. Fully paged Room phases supply display state and Room's running inventory alone proves work. Preserve native roles tasks and lock-free waiter proof without registering sending or re-arming anything.,
# ]
def main(argv=None, *, environ=None):
    """List typed Managers and existing task evidence, reading names through Room rather than the App Hub."""
    parser = argparse.ArgumentParser(prog="oc.sh doorbells", description=__doc__)
    selectors = parser.add_mutually_exclusive_group()
    selectors.add_argument("--manager", help="a cc-, agy- or ses_ Manager id (a unique prefix works)")
    selectors.add_argument("--session", help="Manager-Session number NNN (a typed provenance label)")
    selectors.add_argument("--all", action="store_true", help="every Manager on each runtime")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    runtime = oc_doorbell.nearest_runtime(env) if environ is None else None
    try:
        notes = []
        # A dead Claude host must never hide OpenCode's bells; only a Claude Manager selection needs it.
        host, records, call = None, [], None
        from claude_headless.client import HostError
        try:
            from oc_claude_view import observer_call
            # A read-only inventory: one fast attempt, never a host restart's wait. A dead Claude host must never hide
            # OpenCode's bells; only a Claude Manager selection needs it, and it then reports UNKNOWN loudly.
            host = oc_backend.connect(env.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False, wait=False)
            call = observer_call(host)
            records = host_records(call)
        except (oc_backend.SeatError, OSError, HostError) as e:
            host, call = None, None
            asking = calling_runtime(env, runtime)
            explicit_claude = bool(args.manager) and not str(args.manager).strip().startswith(("ses_", "agy-"))
            if explicit_claude or (not args.manager and not args.all and args.session is None and asking == "claude"):
                raise
            notes.append("Claude host UNKNOWN: " + (plain(e) or type(e).__name__)
                         + "; Claude Managers and their doorbells are not listed")
        try:
            opencode = oc_list("/api/session", timeout=20, deadline=time.monotonic() + 30)
            if not isinstance(opencode, list):
                raise ValueError("unexpected session list response")
            opencode_ok = True
        except Exception as e:  # noqa: BLE001 — an unavailable backend is not an empty inventory
            opencode, opencode_ok = [], False
            notes.append("OpenCode sessions UNKNOWN: " + (plain(e) or type(e).__name__))
        # CLI processes have no App Hub: ask the same Room mark authority directly.
        try:
            names, session_numbers = _room_names()
        except Exception as error:  # noqa: BLE001 — unavailable names never erase known host-label provenance
            names, session_numbers = {}, {}
            notes.append("Room session names UNKNOWN: " + plain(error)
                         + "; Manager numbers come from host labels only")
        scopes = manager_scopes(records, names, session_numbers=session_numbers)
        agy_host, agy_records, agy_scopes = None, [], {}
        try:
            import oc_agy
            agy_host = oc_agy.connect(env.get("AGY_CONTEXT_HOST_SOCKET") or None, wait=False)
            agy_records = oc_agy.select(agy_host, "role", "Manager")
            agy_scopes = manager_scopes(agy_records, names, session_numbers=session_numbers)
        except (oc_backend.SeatError, OSError, ValueError) as error:
            if ((args.manager and str(args.manager).strip().startswith("agy-"))
                    or (not args.manager and not args.all and args.session is None
                        and calling_runtime(env, runtime) == "antigravity")):
                raise
            notes.append("Antigravity host UNKNOWN: " + plain(error) + "; native Manager doorbells are not listed")
        oc_scopes = opencode_managers(opencode)
        if not opencode_ok and (
                (args.manager and str(args.manager).strip().startswith("ses_"))
                or (not args.manager and not args.all and args.session is None
                    and calling_runtime(env, runtime) == "opencode")):
            raise ValueError("OpenCode sessions UNKNOWN; cannot resolve a Manager now. Retry when the server is "
                             "readable.")
        # The handle is resolved by the host itself (oc_backend.resolve_claude_id asks it), not among held rows.
        managers, numbers = select_managers(args, host, None, {**scopes, **agy_scopes}, env, oc_scopes, runtime=runtime)
        claude_managers = [m for m in managers if m in scopes]
        agy_managers = [m for m in managers if m in agy_scopes]
        opencode_selected = [m for m in managers if m in oc_scopes]
        coverage_bells, task_notes = ([], [])
        if host is not None:
            coverage_bells, task_notes = live_tasks(host, list(scopes), scopes, records)
        bells = [b for b in coverage_bells if b["manager"] in claude_managers]
        notes.extend(n for n in task_notes if any(n.startswith(eid + ":") for eid in claude_managers))
        shells, shell_notes = opencode_shells(opencode_selected, oc_scopes)
        notes.extend(shell_notes)
        tool_ids = {}
        for sid in opencode_selected:
            # Only a fork call needs the shell → native tool-call join; a plain wait names its target itself.
            ids = [sh.get("id") for mgr, sh in shells if mgr == sid and sh.get("id")
                   and any(call.get("fork_self") for call in command_calls(sh.get("command")))]
            if ids:
                tool_ids.update(shell_tool_ids(sid, ids))
        oc_bells = opencode_bells(opencode_selected, shells, opencode, tool_ids=tool_ids)
        bells.extend(oc_bells)
        coverage_bells.extend(oc_bells)
        if agy_host is not None:
            native_bells, native_notes = agy_tasks(agy_host, agy_managers)
            bells.extend(native_bells)
            coverage_bells.extend(native_bells)
            notes.extend(native_notes)
            # Exact parent selection reuses the stored feed; no new native inventory or lifecycle oracle.
            for eid in agy_managers:
                agy_records.extend(oc_agy.select(agy_host, "parent", eid))
        registry = registered_waiters(env.get("OC_DOORBELL_DIR") or None) if opencode_selected or agy_managers else []
        for eid in claude_managers + agy_managers:
            if not args.all and not {**scopes, **agy_scopes}[eid]["numbers"]:
                notes.append(f"{eid}: Manager-Session attribution UNKNOWN; fresh quick seats cannot be assigned by "
                             "conversation. Use --session NNN.")
        if host is not None and (getattr(host, "health", {}).get("seat_interface") or 0) < oc_backend.SEAT_INTERFACE:
            notes.append("Started-session provenance UNKNOWN: host does not expose the seat label interface; "
                         "showing fields it does expose.")
        sessions = sessions_from(records + agy_records, opencode)
        normalize_targets(coverage_bells, host, None, sessions)
        if call is not None:   # the sessions the listing names beyond its starting records, asked by key
            records = related_claude(call, records, coverage_bells, registry)
            sessions = sessions_from(records + agy_records, opencode)
        phases, active, unknown = {}, set(), ()
        active_oc = None
        try:
            import oc_meta
            from engine.meta.views import coverage_state, format_coverage
            with oc_meta.open_room() as room:
                indexed, pages = oc_meta._room_pages(lambda cursor: room.sessions(cursor=cursor))
                by_room = {row["id"]: row for row in indexed}
                for s in sessions:
                    sid = s["id"]
                    answer = {"data": by_room[sid]} if sid in by_room else room.session(sid)
                    data = answer.get("data") or {}
                    token = oc_meta._room_status_token(answer)
                    phases[sid] = ("unknown" if token == "unknown" else
                                   "gone" if (answer.get("error") or {}).get("code") == "not_found" else
                                   data.get("phase") or "unknown")
                    if token in ("busy", "starting", "recovering", "bg-wait"):
                        active.add(sid)
                cov = oc_meta._room_typed_coverage(room, pages, listing=True)
                unknown = tuple(b for b in ("claude", "opencode", "antigravity")
                                if coverage_state(cov.get(b)) not in ("ok", "not_offered")
                                or cov.get(b, {}).get("incomplete"))
                for backend in unknown:
                    notes.append(f"{backend} liveness UNKNOWN: {format_coverage(cov.get(backend))}")
                if "opencode" not in unknown:
                    active_oc = {sid: {} for sid in active if sid.startswith("ses_")}
        except Exception as error:  # noqa: BLE001 — starts remain provenance, never an affirmative liveness claim
            unknown = ("claude", "opencode", "antigravity")
            notes.append("Room liveness UNKNOWN: " + plain(error))
        from oc_view_now import room_inventory
        observed = room_inventory()
        active = set(observed["active"])
        notes.extend(observed["notes"])
        unknown = tuple(b for b in ("claude", "opencode", "antigravity")
                        if b in unknown or not observed["ok"] or observed["coverage"].get(b) != "ok")
        from oc_seat import launched_conductors, live_manager_forks
        live_forks = opencode_live_forks(opencode_selected, opencode)
        live_forks |= {r["execution_id"] for r in agy_records
                       if (r.get("labels") or {}).get("fork_source") == "manager"
                       and (r.get("parent") or (r.get("labels") or {}).get("forked_from")) in agy_managers
                        and r["execution_id"] in active}
        if host is not None:
            for eid in claude_managers:
                live_forks |= {r["execution_id"] for r in live_manager_forks(host, eid, records)
                               if r["execution_id"] in active}
        notes.extend(program_targets(coverage_bells, lambda fork: launched_conductors(fork, host=host),
                                     launched_by(sessions)))
        started = started_sessions(sessions, managers, numbers, active, live_forks, args.all,
                                    args.session is not None, unknown=unknown)
        for item in started:
            item["phase"] = phases.get(item["session"]["id"], "unknown")
        if args.session and not managers:
            notes.append(f"Doorbell conversation mapping UNKNOWN for Manager-Session-{args.session}; "
                         "matching starts are listed by provenance label.")
        inbox = None
        try:   # the engine's watches: read from its store, listed, never registered as a Manager waiter
            import oc_inbox_agent
            inbox = oc_inbox_agent.watch_report()
        except Exception as e:  # noqa: BLE001
            notes.append("The engine's watches UNKNOWN: " + (plain(e) or type(e).__name__))
        collapse_watches = args.session is not None or bool(args.manager)
        watched = [] if collapse_watches else [
            w.get("target") for w in (inbox or {}).get("watches") or []
            if _watch_active(w, active)
        ]
        if call is not None and any(t not in {s["id"] for s in sessions} for t in watched if t):
            sessions = sessions + sessions_from([r for r in related_records(call, [], ids=watched)
                                                 if r["execution_id"] not in {s["id"] for s in sessions}], [])
        print(render(managers, {**scopes, **agy_scopes, **oc_scopes}, bells, started, sessions, notes, time.time(),
                     coverage_bells, registry, inbox=inbox, active=active,
                     collapse_watches=collapse_watches, collapse_quiet_managers=bool(args.all)))
        return 1 if any("UNKNOWN" in n or "incomplete" in n or "liveness" in n for n in notes) else 0
    except (oc_backend.SeatError, ValueError, OSError) as e:
        print("oc.sh doorbells: " + str(e), file=sys.stderr)
        return e.exit_code if isinstance(e, oc_backend.SeatError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
