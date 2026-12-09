#!/usr/bin/env python3
"""oc.sh room: read-only questions and explicit close/hold commands with one complete JSON envelope."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import sys
import time

from engine.room import Room


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def parser():
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("json", "fresh", "index-only"):
        common.add_argument(f"--{flag}", action="store_true", default=argparse.SUPPRESS)
    common.add_argument("--limit", type=int, default=argparse.SUPPRESS)
    common.add_argument("--cursor", default=argparse.SUPPRESS)
    root = _Parser(description=__doc__, parents=[common])
    verbs = root.add_subparsers(dest="verb", required=True, parser_class=_Parser)
    for name in ("me", "resolve", "program", "holder", "tenures", "session", "sessions", "socket", "turns", "changes",
                 "programs", "holds", "health", "close", "closes", "hold", "release-hold"):
        p = verbs.add_parser(name, parents=[common])
        if name in ("resolve", "program", "holder", "tenures", "session", "socket", "turns", "holds",
                    "close", "hold", "release-hold"):
            p.add_argument("target")
        if name == "close":
            p.add_argument("--mode", choices=("automatic", "handover", "operator", "force", "final", "setup_cleanup"),
                           default="operator")
            p.add_argument("--generation", type=int)
            why = p.add_mutually_exclusive_group()
            why.add_argument("--why")
            why.add_argument("--why-file")
        if name == "closes":
            p.add_argument("--state")
            p.add_argument("--session")
            p.add_argument("--release-stuck", action="store_true")
        if name in ("hold", "release-hold"):
            p.add_argument("--ref", required=True)
        if name == "hold":
            p.add_argument("--class", dest="hold_class", choices=("stays", "tenure", "base"), default="stays")
            p.add_argument("--expiry", type=float)
        if name == "resolve":
            p.add_argument("--fallback-program")
        if name == "program":
            p.add_argument("--sessions", action="store_true")
            p.add_argument("--include-history", action="store_true")
            p.add_argument("--running", action="store_true")
        if name == "programs":
            p.add_argument("--running", action="store_true")
            p.add_argument("--status")
            p.add_argument("--kind")
            p.add_argument("--include-sealed", action="store_true")
        if name == "holds":
            p.add_argument("--session")
            p.add_argument("--role", default="conductor")
        if name in ("program", "sessions"):
            p.add_argument("--state")
        if name == "sessions":
            p.add_argument("--running", action="store_true")
            p.add_argument("--release-stuck", action="store_true")
            for flag in ("program", "kind", "lifetime-class", "backend"):
                p.add_argument(f"--{flag}")
        if name == "turns":
            p.add_argument("--last", type=int, default=20)
            p.add_argument("--around")
            p.add_argument("--grep")
            for flag in ("body", "include-tool-bodies", "original"):
                p.add_argument(f"--{flag}", action="store_true")
            p.add_argument("--tool-name-filter")
        if name == "changes":
            p.add_argument("--since", type=int, default=0)
            p.add_argument("--kinds", nargs="*")
    return root


def dispatch(room, args):
    a = vars(args)
    verb = a["verb"]
    fresh, indexed = a.get("fresh", False), a.get("index_only", False)
    if fresh and indexed:
        raise ValueError("fresh and index_only are mutually exclusive")
    if fresh and verb in ("sessions", "tenures", "changes", "programs"):
        raise ValueError(f"--fresh is not supported for the index-only {verb} query")
    if fresh and verb == "health":
        raise ValueError("--fresh is not supported for the read-only health query")
    modes = {"fresh": fresh, "index_only": indexed}
    page = {"limit": a.get("limit", 100 if verb == "changes" else 20), "cursor": a.get("cursor")}
    if verb == "close":
        why = a.get("why")
        if a.get("why_file"):
            why = sys.stdin.read() if a["why_file"] == "-" else Path(a["why_file"]).read_text(encoding="utf-8")
            why = why.strip()
        return room.close(a["target"], mode=a["mode"], why=why, generation=a.get("generation"))
    if verb == "closes":
        return room.closes(state=a.get("state"), session=a.get("session"),
                           release_stuck=a["release_stuck"], **page)
    if verb == "hold":
        return room.hold(a["target"], ref=a["ref"], hold_class=a["hold_class"], expiry=a.get("expiry"))
    if verb == "release-hold":
        return room.release_hold(a["target"], ref=a["ref"])
    if verb == "me":
        return room.me(fresh=fresh, index_only=not fresh)
    if verb == "programs":
        return room.programs(running=a["running"], status=a.get("status"), kind=a.get("kind"),
                             include_sealed=a["include_sealed"], **page)
    if verb == "holds":
        return room.holds(a["target"], session=a.get("session"), role=a.get("role") or "conductor", **modes)
    if verb == "health":
        return room.health()
    if verb == "resolve":
        return room.resolve(a["target"], fallback_program=a["fallback_program"], **modes)
    if verb == "program":
        return room.program(a["target"], sessions=a["sessions"], running=a["running"], state=a["state"],
                            include_history=a["include_history"], **page, **modes)
    if verb == "holder":
        return room.holder(a["target"], **modes)
    if verb == "tenures":
        return room.tenures(a["target"], index_only=indexed, **page)
    if verb == "session":
        return room.session(a["target"], **modes)
    if verb == "sessions":
        return room.sessions(**{k: a[k] for k in (
            "running", "program", "kind", "state", "lifetime_class", "backend", "release_stuck")},
                             **page)
    if verb == "socket":
        return room.socket(a["target"], **page, **modes)
    if verb == "turns":
        return room.turns(a["target"], **{k: a[k] for k in (
            "last", "around", "grep", "body", "include_tool_bodies", "tool_name_filter", "original")}, **page)
    return room.changes(since=int(page["cursor"]) if page["cursor"] is not None else a["since"],
                        limit=page["limit"], kinds=tuple(a["kinds"]) if a["kinds"] is not None else None)


def exit_code(answer):
    code = (answer.get("error") or {}).get("code")
    if code == "invalid_argument":
        return 2
    if code == "unknown_coverage" or str((answer.get("data") or {}).get("status", "")).lower() == "unknown":
        return 5
    if code == "copy_unavailable":
        return 5 if (answer.get("data") or {}).get("backend_unreachable") else 1
    return 0 if answer["ok"] else 1


def _at(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _state(row):
    return "closed (resumable)" if row.get("state") == "closed" else row.get("state") or row.get("status") or "unknown"


def present(answer, verb):
    """One compact line per entity or turn; neither a closed holder nor stale evidence is called running."""
    at, data = _at(answer["as_of"]), answer.get("data") or {}
    lines = []
    holder = data.get("holder") if verb == "program" else data if verb == "holder" else None
    if verb == "programs" and answer.get("items") is not None:
        for row in answer["items"]:
            head = row.get("holder") or {}
            who = (f"Conductor -{head['number']:03d}" if head.get("number") is not None else
                   f"session:{head['session']}" if head.get("session") else "unheld")
            turn = {True: "live", False: "quiet", None: "unknown"}.get(row.get("turn_live"), "unknown")
            lines.append(f"{row['program']} · {row.get('name') or 'unnamed'} · {row.get('kind')}"
                         f" · {row.get('status')} · turn {turn} · {who}"
                         f" · {(row.get('counts') or {}).get('active_sessions', 0)} active · as of {at}")
        if not answer["items"]:
            lines.append(f"no matching programs · as of {at}")
    elif verb == "holds" and data:
        verdict = {True: "holds", False: "does not hold", None: "unknown"}.get(data.get("ok"), "unknown")
        lines.append(f"{data.get('scope') or 'unknown scope'} · {data.get('role') or 'conductor'}"
                     f" · session:{data.get('session') or 'none'} · {verdict} · as of {at}")
        if data.get("holder_session"):
            number = data.get("holder_number")
            who = (f"Conductor -{number:03d}" if data.get("role") == "conductor" and number is not None else
                   f"{data.get('role')} tenure {number}" if number is not None else f"session:{data['holder_session']}")
            lines.append(f"holder {who} · {data.get('ended_reason') or 'holds'}")
        if data.get("refusal"):
            lines.append(data["refusal"])
    elif verb == "health" and data:
        lines.append(f"health {data.get('status') or 'unknown'} · as of {at}")
        keeper = data.get("keeper") or {}
        lines.append(f"keeper · {'present' if keeper.get('present') else 'absent'} · pass {keeper.get('pass')}"
                     f" · age {keeper.get('age_s')} s" + (" · stale" if keeper.get("stale") else ""))
        for role in (data.get("roles") or {}).values():
            late = f" · {role['overdue_kind']}" if role.get("overdue_kind") else ""
            lines.append(f"role:{role.get('role')} · {role.get('state')}{late} · {role.get('reason') or '—'}")
        backlog = data.get("watch_backlog") or {}
        lines.append(f"watch backlog · {backlog.get('items_open', 0)} open")
        closes = data.get("closes") or {}
        lines.append(f"closes · {closes.get('populated_by') or 'unpopulated'} · in flight {closes.get('closes_in_flight') or {}}")
        lines.append(f"close stuck · {len(closes.get('close_stuck') or [])}"
                     f" · release stuck · {len(closes.get('release_stuck') or [])}"
                     f" · host durability · {(closes.get('host_durability') or {}).get('status', 'unknown')}")
    elif holder is not None:
        number = holder.get("number")
        name = f"Conductor -{number:03d}" if number is not None and (
            verb == "program" or str(data.get("canonical") or "").startswith("program:")) else (
                data.get("canonical") or data.get("target") or "holder")
        lines.append(f"holder session:{holder.get('session') or 'none'} · {name} · {_state(holder)} · as of {at}")
    elif data and verb not in ("socket", "turns", "changes"):
        identity = data.get("canonical") or data.get("address") or (
            f"session:{data.get('id') or data.get('session')}" if data.get("id") or data.get("session") else verb)
        lines.append(f"{identity} · {_state(data)} · {data.get('phase') or 'unknown'} · as of {at}")
    if verb == "socket":
        lines.append(f"socket:{data.get('socket') or '?'} · {data.get('program') or 'no program'}"
                     f" · {data.get('status') or 'unknown'} · as of {at}")
    if verb == "turns" and data:
        lines.append(f"session:{data.get('session')} · {data.get('label') or data.get('copy') or 'copy unavailable'}"
                     f" · as of {at}")
    if verb == "changes" and data:
        lines.append(f"changes · head {data.get('head')} · reset {str(data.get('reset')).lower()} · as of {at}")
    for row in answer.get("items") or ():
        if verb == "programs":   # its rows are presented whole, never as session rows
            continue
        if verb == "closes":
            lines.append(f"session:{row['session_id']} · generation {row['generation']} · {row['mode']}"
                         f" · {row['state']} · outstanding {row['release_outstanding']}"
                         f" · {row.get('last_error') or 'no error'} · as of {at}")
            continue
        if verb == "turns":
            lines.append(f"{row['address']} · {row['role']} · {row['preview']}")
            if "text" in row:
                lines.append(row["text"])
                if row.get("tools"):
                    lines.append(json.dumps(row["tools"], ensure_ascii=False))
        elif verb == "changes":
            lines.append(f"{row['id']} · {row['kind']} · {row.get('program') or row.get('session') or row.get('subject') or '—'}")
        else:
            identity = row.get("id") or row.get("session") or "unbound"
            label = f" · tenure {row['number']}" if row.get("number") is not None else ""
            lines.append(f"session:{identity}{label} · {_state(row)} · {row.get('phase') or 'unknown'} · as of {at}")
    if not lines and answer.get("items") == []:
        lines.append(f"no matching rows · as of {at}")
    if answer.get("error"):
        lines.append(f"{answer['error']['code']}: {answer['error']['message']}")
    if data.get("redirect"):
        lines.append(data["redirect"])
    lines.extend(f"stale: {reason}" for reason in answer.get("stale") or ())
    if answer.get("next_cursor") is not None:
        lines.append(f"next cursor: {answer['next_cursor']}")
    return "\n".join(lines)


def _failure(code, message):
    return {"ok": code == "unknown_coverage", "as_of": time.time(),
            "coverage": {"store": "silent" if code == "unknown_coverage" else "unknown"},
            "stale": [message] if code == "unknown_coverage" else [], "data": None, "items": None,
            "has_more": False, "next_cursor": None, "error": {"code": code, "message": message}}


# @beacon[
#   id=oc-room@main,
#   slice_labels=opc-room-api,opc-basic,
#   kind=ast,
#   comment=Route read-only Room questions and explicit close hold and release-hold commands with the same nine-key envelope. Only command verbs open writable stores; closes and release-stuck inventories remain indexed reads and health preserves honest unknown or degraded state.,
# ]
def main(argv=None):
    """Select a reader or explicit command store, dispatch once and retain the uniform envelope."""
    argv = list(sys.argv[1:] if argv is None else argv)
    room, verb, as_json = None, "room", "--json" in argv
    try:
        args = parser().parse_args(argv)
        verb, as_json = args.verb, getattr(args, "json", False)
        room = Room.open_commands() if verb in ("close", "hold", "release-hold") else Room.open()
        answer = dispatch(room, args)
    except ValueError as error:
        answer = _failure("invalid_argument", str(error))
    except (OSError, RuntimeError, sqlite3.Error) as error:
        answer = _failure("unknown_coverage", str(error))
    finally:
        if room is not None:
            room.store.close()
    print(json.dumps(answer, ensure_ascii=False) if as_json else present(answer, verb))
    return exit_code(answer)


if __name__ == "__main__":
    sys.exit(main())
