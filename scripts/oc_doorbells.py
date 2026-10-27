#!/usr/bin/env python3
"""List a Claude Manager's background doorbells and still-running starts, without changing anything.

    oc.sh doorbells                       # this conversation, from CC_CONTEXT_EXECUTION_ID
    oc.sh doorbells --manager cc-12345678  # another conversation (unique cc- prefix works)
    oc.sh doorbells --session 226          # Manager-Session label, possibly several conversations
    oc.sh doorbells --all

The host's task membership is authoritative; commands explain it, never start anything.
Manager-Session stamps on fresh seats are provenance, not exact conversation ownership.
No Workflowy reads, persistent cache, registration, re-arming or host controls.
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

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import oc_backend
import oc_claude
from oc_claude_view import session_of
from oc_client import oc_get, oc_list
from oc_unbog import session_name

REPO = Path(__file__).resolve().parent.parent
NUMBER = re.compile(r"Manager-Session-(\d+(?:-[a-z])?)\b", re.I)
SESSION_ID = re.compile(r"(?:(?:cc-|ses_)[\w-]+|[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})")
TERMINAL = {"completed", "failed", "killed", "stopped"}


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


def manager_scopes(records, names, read_label=lambda path: None):
    scopes = {}
    for r in records:
        if r.get("role") != "Manager":
            continue
        eid = r["execution_id"]
        labels = r.get("labels") or {}
        title = names.get(r.get("native_uuid") or eid[3:]) or labels.get("title") or ""
        nums = {number(labels.get("manager_session"))}
        nums.update(number(m[1]) for m in NUMBER.finditer(title))
        if not nums - {None} and r.get("native_transcript_path_expected"):
            label = read_label(Path(r["native_transcript_path_expected"])) or ""
            nums.update(number(m[1]) for m in NUMBER.finditer(label))
        scopes[eid] = {"record": r, "title": title, "numbers": nums - {None}}
    return scopes


def select_managers(args, host, records, scopes, env):
    if args.all:
        return list(scopes), set().union(*(s["numbers"] for s in scopes.values())) if scopes else set()
    if args.session is not None:
        n = number(args.session)
        if n is None:
            raise ValueError("--session takes a Manager-Session number, e.g. 226")
        return [eid for eid, s in scopes.items() if n in s["numbers"]], {n}
    handle = args.manager or env.get("CC_CONTEXT_EXECUTION_ID")
    if not handle:
        raise ValueError("no calling Claude Manager in CC_CONTEXT_EXECUTION_ID; use --manager cc-…, --session NNN or --all")
    eid = oc_backend.resolve_claude_id(handle, host, records)
    if eid not in scopes:
        raise ValueError(f"{eid} is not a host Manager conversation; use --manager, --session or --all")
    return [eid], set(scopes[eid]["numbers"])


def option(args, name, default=None):
    for i, arg in enumerate(args):
        if arg == name and i + 1 < len(args):
            return args[i + 1]
        if arg.startswith(name + "="):
            return arg[len(name) + 1:]
    return default


def command_calls(command):
    """Display-only shell reading. Recognize executed launcher argv, not quoted examples or descriptions.

    Pipelines, loops, timeout/env wrappers and shell -c are common on doorbells. This is
    deliberately not the host's stop-admission grammar: nothing here authorizes an effect.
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
        if argv[:1] == ["timer"]:
            found.append({"kind": "timer", "target": " ".join(argv[1:])})
        elif argv[:2] == ["seat", "wait"]:
            args = argv[2:]
            forklift, socket = option(args, "--forklift"), option(args, "--socket")
            target = forklift or socket or next((a for a in args if SESSION_ID.fullmatch(a)), None)
            found.append({"kind": "forklift wait" if forklift else "seat wait", "target": target,
                          "socket": bool(socket), "forklift": forklift,
                          "mode": option(args, "--doorbell", "launch")})
        elif argv[:2] == ["seat", "quick"] and "--fork-self" in argv:
            found.append({"kind": "forklift call" if "--forklift" in argv else "fork call",
                          "fork_self": True, "mode": option(argv, "--doorbell", "launch"),
                          "title": option(argv, "--title")})
    return found


def task_input(host, record, task):
    """Use the cheap host projection; recover missing/cropped input through its existing read-only snapshot."""
    source = task.get("tool_input") or {}
    command = source.get("command")
    note = ""
    if (not command or len(command) >= 1024) and task.get("tool_use_id"):
        try:
            snapshot = host.call("tool_snapshot", execution_id=record["execution_id"],
                                 generation=record.get("generation"), tool_use_id=task["tool_use_id"])
            item = snapshot.get("input") or {}
            payload = json.loads(item.get("input_raw") or "{}")
            if item:
                source = {"name": item.get("name"), **payload}
                command = source.get("command")
            else:
                note = "full input not exposed by the host"
        except (oc_backend.SeatError, ValueError, TypeError) as e:
            note = "full input unavailable: " + plain(e)
    return source, command, note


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
            source, command, note = task_input(host, r, task)
            # A cropped command may omit --doorbell none or the real target; display it but do not claim coverage.
            calls = [] if note and command and len(command) >= 1024 else command_calls(command)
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
                        call["target"] = linked[0]["execution_id"]
                        if (linked[0].get("labels") or {}).get("forklift"):
                            call["forklift"] = call["target"]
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
                          "label": task.get("description") or source.get("description") or "",
                          "note": note, "source": source.get("name") or task.get("task_type")})
    return bells, notes


def sessions_from(records, opencode):
    sessions = []
    for r in records:
        s = session_of(r)
        s["metadata"].update(r.get("labels") or {})
        s["role"], s["record"] = r.get("role"), r
        sessions.append(s)
    return sessions + opencode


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
                        call["target"] = oc_backend.resolve_claude_id(target, host, records)
                    else:
                        hits = [sid for sid in known if sid.startswith(target)]
                        if len(hits) == 1:
                            call["target"] = hits[0]
                        else:
                            bell["note"] = f"target identity UNKNOWN: {target} (not an exact or unique prefix)"
                except oc_backend.SeatError as e:
                    bell["note"] = "target identity UNKNOWN: " + plain(e)
            if call.get("forklift"):
                call["forklift"] = call["target"]


def started_sessions(sessions, managers, numbers, active, live_forks, all_managers=False, label_scope=False):
    forks = {s["id"]: s for s in sessions if (s.get("metadata") or {}).get("kind") == "fork"
             and ((s.get("metadata") or {}).get("forked_from") in managers or
                  (label_scope and number((s.get("metadata") or {}).get("manager_session")) in numbers))}
    # Include current successors of programs a forklift launched, without claiming a bell follows a successor.
    programs = {}
    for s in sessions:
        md = s.get("metadata") or {}
        if md.get("launched_by") in forks and (md.get("kind") == "conductor" or s.get("role") == "conductor"):
            root = md.get("program") or md.get("program_core")
            if root:
                programs[str(root).removeprefix("[ap:").removesuffix("]").upper()] = md["launched_by"]
    found = []
    for s in sessions:
        sid, md = s["id"], s.get("metadata") or {}
        if sid not in active and sid not in live_forks:
            continue
        root = md.get("program") or md.get("program_core")
        key = str(root).removeprefix("[ap:").removesuffix("]").upper() if root else None
        if sid in forks:
            kind = "forklift" if md.get("forklift") else "fork"
            via = md.get("forked_from") or f"Manager-Session-{md.get('manager_session')} stamp"
        elif (md.get("kind") == "conductor" or s.get("role") == "conductor") and key in programs:
            kind, via = ("quick program" if md.get("quick_program") else "full program"), programs[key]
        elif (md.get("quick") and md.get("kind") == "seat" and not root
              and not any(md.get(k) for k in ("parent_seat", "conductor_sid", "conductor_id"))
              and (all_managers or number(md.get("manager_session")) in numbers)):
            kind, via = "quick seat", f"Manager-Session-{md.get('manager_session')} stamp"
        else:
            continue
        found.append({"session": s, "kind": kind, "via": via})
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


def program_targets(bells, lookup):
    """Mirror forklift_wait's single, ignited quick-Conductor rule (an allocated record is not a launch)."""
    cache, notes = {}, []
    for bell in bells:
        for call in bell["targets"]:
            if not call.get("forklift") or call.get("mode") != "program":
                continue
            call.pop("program_target", None)
            target = call["target"]
            if target not in cache:
                try:
                    cache[target] = lookup(target)
                except Exception as e:
                    cache[target] = ([], plain(e))
            rows, error = cache[target]
            if error:
                notes.append(f"{target}: forklift program coverage UNKNOWN: {error}")
            elif len(rows) == 1 and rows[0].get("quick") and rows[0].get("ignited"):
                call["program_target"] = rows[0]["id"]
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
    if item["kind"] == "forklift":
        return f"oc.sh seat wait --forklift {sid} --max 3000"
    return f"oc.sh seat wait {sid} --max 3000" + (" --tail 20000" if item["kind"] == "fork" else "")


def identity(s):
    md = s.get("metadata") or {}
    return " · ".join(plain(v) for v in (s.get("title"), md.get("socket"), md.get("program") or md.get("program_core")) if v)


def render(managers, scopes, bells, started, sessions, notes, now, coverage_bells=None):
    by_id = {s["id"]: s for s in sessions}
    coverage_bells = bells if coverage_bells is None else coverage_bells
    for item in started:
        item["watchers"] = [b for b in coverage_bells if covered(b, item["session"], sessions)]
    unwatched = sum(not item["watchers"] for item in started)
    lines = [f"{len(bells)} doorbells live · {unwatched} started session{'s' if unwatched != 1 else ''} unwatched",
             "", "Live doorbells:"]
    if not managers:
        lines.append("  (none)")
    for eid in managers:
        scope = scopes[eid]
        title = scope["title"] or " / ".join(f"Manager-Session-{n}" for n in sorted(scope["numbers"]))
        lines.append(f"  {eid} · {plain(title) or session_name(scope['record'])}")
        own = [b for b in bells if b["manager"] == eid]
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
    lines.extend(["", "Started: running / scheduled / liveness unknown (idle is not an accepted Result):"])
    if not started:
        lines.append("  (none)")
    for item in started:
        s = item["session"]
        watching = ", ".join(f"{b['manager']}/{b['id']}" for b in item["watchers"])
        status = "watched · " + watching if watching else "unwatched"
        phase = s.get("doorbell_activity") or (oc_claude.seat_phase(s["record"])[0] if s.get("record") else "running")
        lines.append(f"  {s['id']} · {item['kind']} · {status} · {identity(s)} · via {item['via']} · {phase}")
        if not watching:
            lines.append("    re-arm: " + rearm(item))
    if any(item["kind"] == "quick seat" for item in started):
        notes.append("Fresh quick seats have only a Manager-Session stamp, not an exact creating-conversation id.")
    if any(not b["targets"] and b["kind"] == "background task" for b in coverage_bells):
        notes.append("Some task targets are unavailable/unrecognized; unwatched means no confirmed matching doorbell.")
    lines.extend("note: " + plain(n) for n in notes)
    return "\n".join(lines)


# @beacon[
#   id=oc-doorbells@main,
#   slice_labels=opc-basic,opc-claude-seats,
#   kind=ast,
#   comment=Read-only Manager doorbell inventory from host task membership and immutable start labels on both backends; uses each Manager's own name/token, normalizes wait targets, confirms single ignited quick-Conductor program bells and prints unwatched re-arm commands with explicit unknowns. Never registers waits or controls the host.,
# ]
def main(argv=None, *, environ=None):
    parser = argparse.ArgumentParser(prog="oc.sh doorbells", description=__doc__)
    selectors = parser.add_mutually_exclusive_group()
    selectors.add_argument("--manager", help="another Claude Manager's cc- id or unique prefix")
    selectors.add_argument("--session", help="Manager-Session number NNN (a provenance label)")
    selectors.add_argument("--all", action="store_true", help="every host Manager")
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        host = oc_backend.connect(env.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False)
        records = host.call("list", summary=True, all=True) or []
        # Reuse the pane's name and bounded first-human-message token readers, never the shared current stamp.
        sys.path.append(str(REPO / "transcription-pane"))
        from claude_launch import SessionNames
        from claude_reader import ClaudeReader
        def read_label(path):
            reader = ClaudeReader([{"id": "host", "root": str(path.parent)}])
            return reader.session_label("host", path)
        scopes = manager_scopes(records, SessionNames().all(), read_label)
        managers, numbers = select_managers(args, host, records, scopes, env)
        coverage_bells, task_notes = live_tasks(host, list(scopes), scopes, records)
        bells = [b for b in coverage_bells if b["manager"] in managers]
        notes = [n for n in task_notes if any(n.startswith(eid + ":") for eid in managers)]
        for eid in managers:
            if not args.all and not scopes[eid]["numbers"]:
                notes.append(f"{eid}: Manager-Session attribution UNKNOWN; fresh quick seats cannot be assigned by conversation. Use --session NNN.")
        if (getattr(host, "health", {}).get("seat_interface") or 0) < oc_backend.SEAT_INTERFACE:
            notes.append("Started-session provenance UNKNOWN: host does not expose the seat label interface; showing fields it does expose.")
        if args.session and not managers:
            notes.append(f"Doorbell conversation mapping UNKNOWN for Manager-Session-{args.session}; matching starts are listed by provenance label.")
        try:
            opencode = oc_list("/api/session", timeout=20, deadline=time.monotonic() + 30)
            active_oc = oc_get("/api/session/active", timeout=20)
            if not isinstance(active_oc, dict):
                raise ValueError("unexpected active-session response")
        except Exception as e:  # an unavailable backend is not an empty inventory
            opencode, active_oc = [], {}
            notes.append("OpenCode sessions UNKNOWN: " + plain(e))
        sessions = sessions_from(records, opencode)
        normalize_targets(coverage_bells, host, records, sessions)
        active = set(active_oc) | {r["execution_id"] for r in records if oc_backend.seat_busy(r)}
        from oc_seat import launched_conductors, live_manager_forks
        live_forks = {r["execution_id"] for eid in managers for r in live_manager_forks(host, eid, records)}
        notes.extend(program_targets(coverage_bells, lambda fork: launched_conductors(fork, host=host)))
        candidates = started_sessions(sessions, managers, numbers, {s["id"] for s in sessions}, live_forks,
                                      args.all, args.session is not None)
        queued, inbox_notes = queued_starts([i["session"] for i in candidates], active,
                                           lambda sid: oc_get(f"/api/session/{sid}/inbox", timeout=20))
        active.update(queued)
        notes.extend(inbox_notes)
        started = started_sessions(sessions, managers, numbers, active, live_forks, args.all, args.session is not None)
        print(render(managers, scopes, bells, started, sessions, notes, time.time(), coverage_bells))
        return 1 if any("UNKNOWN" in n or "incomplete" in n or "liveness" in n for n in notes) else 0
    except (oc_backend.SeatError, ValueError, OSError) as e:
        print("oc.sh doorbells: " + str(e), file=sys.stderr)
        return e.exit_code if isinstance(e, oc_backend.SeatError) else 1


if __name__ == "__main__":
    raise SystemExit(main())
