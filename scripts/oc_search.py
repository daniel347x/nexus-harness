#!/usr/bin/env python3
"""oc_search.py — display-only search across live Room sessions and labelled History (Destination 2, U9-P1 & U9-P7).

Searches across all three engines strictly via Room and native engine readers,
with no local engine DB reads, no host scans, no prefix routing, and visible History errors:
- Live session selection comes strictly from Room (`Room.running_sessions`, `Room.sessions_overlapping(since, until)`,
  `Room.session(S)`, `Room.session_by_prefix(prefix)`).
- Live bodies are read strictly by each Room session's recorded `engine`:
  - `opencode`: `oc_client.oc_messages(sid)` (OpenCode's HTTP API);
  - `claude`: `claude_records` at `transcript_path`;
  - `antigravity`: `agy_records` at `transcript_path` + `run_dir`.
- Archived sessions come from `oc.sh history` (`archive.sqlite3`), labelled `"historical copy"`,
  and any History error is surfaced visibly by name.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
from typing import Any, Iterator, Mapping

import agy_records
import claude_records
from oc_claude_view import (
    CopyUnavailable,
    agy_events_to_messages,
    archived_sessions,
    conversation,
    transcript_messages,
)
from oc_client import oc_messages, who

WS = re.compile(r"\s+")
DEFAULT_MAX_HITS = 25
DEFAULT_PER_SESSION = 3
DEFAULT_CROP = 140
TITLE_CAP = 60
MAX_FAILED_NOTES = 5
_AP_RE = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")


def _open_room():
    from engine.room import Room

    return Room.open()


def _cap_list(rows: list[Any], limit: int | None, *, flag: str = "--all", noun: str = "more") -> tuple[list[Any], str | None]:
    if limit is None or len(rows) <= limit:
        return rows, None
    omitted = len(rows) - limit
    return rows[:limit], f"+{omitted} more {noun} · {flag}"


def _cap_line(omitted: int, *, flag: str = "--all", noun: str = "hits") -> str:
    return f"+{omitted} more {noun} · {flag}" if omitted > 0 else ""


def _program_handle(value: Any) -> str | None:
    text = str(value or "").strip()
    m = _AP_RE.search(text)
    if m:
        return f"[ap:{m.group(1).upper()}]"
    if re.fullmatch(r"[A-Za-z0-9]{6}", text):
        return f"[ap:{text.upper()}]"
    return None


def since_seconds(spec: str) -> float:
    m = re.fullmatch(r"(\d+)([smhd])", spec.strip())
    if not m:
        raise SystemExit(f"--since must look like 30m, 6h or 7d, got {spec!r}")
    n, unit = int(m.group(1)), m.group(2)
    return time.time() - n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def day(ms: int | float | None) -> str:
    if not ms:
        return "?"
    ts = ms / 1000.0 if ms > 1e11 else float(ms)
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def session_info(row: Mapping[str, Any]) -> dict[str, Any]:
    """Project search metadata strictly from a Room.session row or labelled History row."""
    started = row.get("started_at")
    created_ms = int(started * 1000) if isinstance(started, (int, float)) and 0 < started < 1e11 else started
    return {
        "id": str(row["id"]),
        "engine": str(row.get("engine") or "not recorded"),
        "title": str(row.get("label") or row.get("title") or ""),
        "role": str(row.get("role") or "not recorded"),
        "program": row.get("program"),
        "parent": row.get("parent"),
        "created": created_ms,
        "transcript_path": row.get("transcript_path"),
        "engine_session_id": row.get("engine_session_id"),
        "run_dir": row.get("run_dir"),
        "live_state": row.get("live_state"),
        "last_activity_at": row.get("last_activity_at"),
        "purge_state": row.get("purge_state"),
        "history": row.get("history"),
        "copy": "historical" if row.get("history") else "live",
    }


def admits(info: Mapping[str, Any], args: argparse.Namespace) -> bool:
    """Filter strictly on Room/History fields before reading conversation bodies."""
    engine = info.get("engine")
    if getattr(args, "claude_only", False) and engine != "claude":
        return False
    if getattr(args, "opencode_only", False) and engine != "opencode":
        return False
    if getattr(args, "neon_only", False) and engine != "antigravity":
        return False
    if args.program:
        want_prog = _program_handle(args.program) or args.program.strip()
        if info.get("program") != want_prog:
            return False
    if args.title and args.title.lower() not in (info.get("title") or "").lower():
        return False
    if args.agent and (info.get("role") or "") != args.agent:
        return False
    if args.sid:
        want_sid = args.sid.split(":", 1)[1] if ":" in args.sid else args.sid
        if not str(info.get("id") or "").startswith(want_sid):
            return False
    return True


# @beacon[
#   id=oc-search@select_room_sessions,
#   slice_labels=opc-basic,opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Select sessions strictly from Room primary-key, prefix, activity-window or running-session reads; preserve explicit historical selection without local engine database reads or host scans.,
# ]
def select_room_sessions(args: argparse.Namespace, *, room: Any) -> dict[str, dict[str, Any]]:
    """Select live Room sessions matching filters strictly through Room."""
    engine: str | None = None
    if getattr(args, "claude_only", False):
        engine = "claude"
    elif getattr(args, "opencode_only", False):
        engine = "opencode"
    elif getattr(args, "neon_only", False):
        engine = "antigravity"

    program = (_program_handle(args.program) or args.program.strip()) if args.program else None
    rows: list[dict[str, Any]] = []

    if args.sid:
        sid = args.sid.split(":", 1)[1] if ":" in args.sid else args.sid
        ans = room.session(sid, live=False)
        if not isinstance(ans, dict):
            raise RuntimeError(f"Room.session({sid}) returned non-dict")
        err = ans.get("error")
        if not err and isinstance(ans.get("data"), Mapping):
            rows.append(dict(ans["data"]))
        elif err and (err.get("code") if isinstance(err, dict) else str(err)) != "not_found":
            raise RuntimeError(f"Room.session({sid}) failed: {err}")
        else:
            pans = room.session_by_prefix(sid)
            if not isinstance(pans, dict):
                raise RuntimeError(f"Room.session_by_prefix({sid}) returned non-dict")
            perr = pans.get("error")
            if not perr and isinstance(pans.get("data"), Mapping):
                rows.append(dict(pans["data"]))
            elif perr:
                pcode = perr.get("code") if isinstance(perr, dict) else str(perr)
                if pcode == "ambiguous_prefix":
                    for mid in (pans.get("data") or {}).get("matches") or ():
                        mans = room.session(mid, live=False)
                        if isinstance(mans, dict) and not mans.get("error") and isinstance(mans.get("data"), Mapping):
                            rows.append(dict(mans["data"]))
                elif pcode != "not_found":
                    raise RuntimeError(f"Room.session_by_prefix({sid}) failed: {perr}")
    elif args.since:
        since_ts = since_seconds(args.since)
        until_ts = time.time()
        if not hasattr(room, "sessions_overlapping"):
            raise RuntimeError(
                "sessions_overlapping_not_available: Room.sessions_overlapping(since, until) is pending Unit 2 F4"
            )
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            page = room.sessions_overlapping(since_ts, until_ts, engine=engine, program=program, limit=200, cursor=cursor)
            if not isinstance(page, dict) or page.get("ok") is False or page.get("error"):
                raise RuntimeError(f"Room.sessions_overlapping failed: {(page or {}).get('error')}")
            for item in page.get("items") or ():
                if isinstance(item, Mapping) and item.get("id"):
                    rows.append(dict(item))
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                raise RuntimeError("Room.sessions_overlapping cursor did not advance")
            seen.add(nxt)
            cursor = nxt
    else:
        ans = room.running_sessions(engine=engine, program=program, live=False)
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            raise RuntimeError(f"Room.running_sessions failed: {(ans or {}).get('error')}")
        rows.extend(dict(item) for item in (ans.get("items") or ()) if isinstance(item, Mapping) and item.get("id"))

    admitted: dict[str, dict[str, Any]] = {}
    for row in rows:
        info = session_info(row)
        if admits(info, args):
            admitted[info["id"]] = info
    return admitted


def fields(mtype: str, data: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
    """(label, text) for every searchable part of one message."""
    if mtype in ("user", "system", "synthetic"):
        yield mtype, str(data.get("text") or "")
        return
    for c in data.get("content") or ():
        if not isinstance(c, Mapping):
            continue
        kind = c.get("type")
        if kind in ("text", "reasoning"):
            yield str(kind), str(c.get("text") or "")
        elif kind == "tool":
            name = c.get("name") or "?"
            st = c.get("state") or {}
            inp = st.get("input")
            yield (
                f"tool:{name} input",
                inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False) if inp is not None else "",
            )
            out = "".join(x.get("text", "") for x in st.get("content") or () if isinstance(x, Mapping))
            out = out or str((st.get("metadata") or {}).get("output") or "")
            if st.get("error"):
                out += f"\n[error] {st.get('error')}"
            yield f"tool:{name} output", out


def snippet(text: str, start: int, end: int, crop: int) -> str:
    half = max(20, (crop - (end - start)) // 2)
    a, b = max(0, start - half), min(len(text), end + half)
    s = ("…" if a else "") + text[a:start] + "»" + text[start:end] + "«" + text[end:b] + ("…" if b < len(text) else "")
    return WS.sub(" ", s)


def matcher(args: argparse.Namespace):
    if not args.grep:
        return None
    if args.regex:
        return re.compile(args.grep, 0 if args.case else re.IGNORECASE)
    return re.compile(re.escape(args.grep), 0 if args.case else re.IGNORECASE)


def _clip(text: str, limit: int) -> str:
    s = WS.sub(" ", (text or "").strip())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _short_label(label: str) -> str:
    if not label.startswith("tool:"):
        return label
    name, sep, tail = label[5:].partition(" ")
    for pre in ("mcp__workflowy__", "mcp_workflowy_", "workflowy_", "workflowy-"):
        if name.startswith(pre):
            return f"tool:wf.{name[len(pre):]}{sep}{tail}"
    if name in ("mcp__context__context_status", "mcp_context_context_status"):
        return f"tool:context_status{sep}{tail}"
    return label


def _accounting() -> dict[str, Any]:
    return {"copies": collections.Counter(), "failed": [], "history_error": None}


def copy_notes(accounting: Mapping[str, Any], *, show_all: bool = False) -> None:
    counts = accounting["copies"]
    if counts["historical"]:
        print(
            "(note: historical copies come from History's reduced archive unless --original is passed; "
            f"{counts['historical']} historical session(s) searched.)"
        )
    if accounting.get("history_error"):
        print(f"(note: History read failed ({accounting['history_error']}): archived sessions were NOT searched.)")
    if accounting["failed"]:
        entries = list(accounting["failed"])
        shown, more = _cap_list(entries, None if show_all else MAX_FAILED_NOTES, flag="--all", noun="unreadable")
        tail = f"; {more}" if more else ""
        print(f"(note: {len(entries)} conversation(s) failed to read (" + "; ".join(shown) + tail + "): not searched.)")


def _read_session_messages(
    info: Mapping[str, Any],
    *,
    original: bool = False,
    include_tool_bodies: bool = True,
    tool_name_filter: str | None = None,
    room: Any = None,
    history_con: Any = None,
    history_settings: Any = None,
) -> tuple[str, str, list[dict[str, Any]]]:
    """Read messages for one admitted session strictly by recorded `engine` or labelled History."""
    sid = str(info["id"])
    engine = str(info.get("engine") or "not recorded")

    if info.get("history"):
        read = conversation(
            sid,
            original=original,
            room=room,
            _history=history_con,
            _settings=history_settings,
        )
        return read["copy"], read["label"], list(read["messages"])

    if engine == "opencode":
        msgs = oc_messages(sid)
        return "live", "live", list(msgs)
    if engine == "claude":
        records = claude_records.read_records(info.get("transcript_path"))
        return "live", "live", transcript_messages(records, agent=info.get("role"))
    if engine == "antigravity":
        engine_sid = info.get("engine_session_id")
        if not isinstance(engine_sid, str) or not engine_sid:
            raise agy_records.CopyUnavailableError(f"copy_unavailable: {sid} has no recorded engine_session_id")
        decoded = agy_records.read_conversation(
            info.get("transcript_path"),
            engine_session_id=engine_sid,
            host_session_id=sid,
            retained=info.get("run_dir"),
            include_tool_bodies=include_tool_bodies,
        )
        msgs = agy_events_to_messages(
            decoded["rows"],
            include_tool_bodies=include_tool_bodies,
            tool_name_filter=tool_name_filter,
            agent=info.get("role"),
        )
        return "live", "live", msgs
    raise CopyUnavailable(f"unsupported_engine: {sid}: {engine!r}")


def iter_messages(
    admitted: Mapping[str, dict[str, Any]],
    *,
    original: bool = False,
    include_tool_bodies: bool = True,
    tool_name_filter: str | None = None,
    accounting: dict[str, Any] | None = None,
    room: Any = None,
    history_con: Any = None,
    history_settings: Any = None,
) -> Iterator[tuple[str, int, str, int, dict[str, Any]]]:
    """Yield `(sid, pos, mtype, created_ms, message)` over admitted sessions; errors named explicitly."""
    acc = accounting if accounting is not None else _accounting()
    order = sorted(admitted, key=lambda s: admitted[s].get("created") or 0)
    for sid in order:
        info = admitted[sid]
        try:
            copy_kind, copy_label, msgs = _read_session_messages(
                info,
                original=original,
                include_tool_bodies=include_tool_bodies,
                tool_name_filter=tool_name_filter,
                room=room,
                history_con=history_con,
                history_settings=history_settings,
            )
        except Exception as error:
            acc["failed"].append(f"{info.get('engine')}:{sid}: {type(error).__name__}: {error}")
            continue
        info["copy"] = copy_kind
        info["copy_label"] = copy_label
        acc["copies"][copy_kind] += 1
        for pos, m in enumerate(msgs):
            mtype = str(m.get("type") or "?")
            created = int((m.get("time") or {}).get("created") or 0)
            yield sid, pos, mtype, created, m


def cmd_tools(
    admitted: Mapping[str, dict[str, Any]],
    by_agent: bool,
    *,
    original: bool = False,
    accounting: dict[str, Any] | None = None,
    show_all: bool = False,
    room: Any = None,
    history_con: Any = None,
    history_settings: Any = None,
) -> None:
    counts: collections.Counter[str] = collections.Counter()
    where: dict[str, set[str]] = collections.defaultdict(set)
    roles: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    acc = accounting if accounting is not None else _accounting()
    for sid, _, mtype, _, data in iter_messages(
        admitted,
        original=original,
        include_tool_bodies=False,
        accounting=acc,
        room=room,
        history_con=history_con,
        history_settings=history_settings,
    ):
        if mtype != "assistant":
            continue
        for c in data.get("content") or ():
            if isinstance(c, Mapping) and c.get("type") == "tool":
                name = str(c.get("name") or "?")
                counts[name] += 1
                where[name].add(sid)
                roles[name][admitted[sid].get("role") or "?"] += 1
    copies = acc["copies"]
    print(
        f"Tool calls across {sum(copies.values())} session(s) "
        f"({copies['live']} live, {copies['historical']} historical):\n"
    )
    for name, count in counts.most_common():
        line = f"  {name:38} {count:7} calls in {len(where[name]):4} sessions"
        if by_agent:
            line += "   " + ", ".join(f"{r or '?'} {c}" for r, c in roles[name].most_common(6))
        print(line)
    if not counts:
        print("  (none)")
    copy_notes(acc, show_all=show_all)


def footer(sid: str, hits: int, per_session: int | None) -> None:
    del sid
    if per_session is not None and hits > per_session:
        more = _cap_line(hits - per_session, flag="--all", noun="in session")
        if more:
            print(f"   {more}")


# @beacon[
#   id=oc-search@cmd_search,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Search admitted live Room sessions (OpenCode via oc_client.oc_messages, Claude via claude_records, Neon via agy_records) and labelled History sessions; surfaces read errors by name.,
# ]
def cmd_search(
    admitted: Mapping[str, dict[str, Any]],
    args: argparse.Namespace,
    *,
    accounting: dict[str, Any] | None = None,
    room: Any = None,
    history_con: Any = None,
    history_settings: Any = None,
) -> None:
    rx = matcher(args)
    tool = args.tool
    show_all = bool(getattr(args, "all", False))
    max_hits = None if show_all else args.max_hits
    per_session = args.per_session if args.per_session is not None else (None if show_all else DEFAULT_PER_SESSION)
    total, shown_sessions = 0, 0
    per: collections.Counter[str] = collections.Counter()
    current: str | None = None
    omitted_max = 0
    acc = accounting if accounting is not None else _accounting()

    for sid, pos, mtype, created, data in iter_messages(
        admitted,
        original=getattr(args, "original", False),
        include_tool_bodies=True,
        tool_name_filter=tool,
        accounting=acc,
        room=room,
        history_con=history_con,
        history_settings=history_settings,
    ):
        for label, text in fields(mtype, data):
            if tool and not label.startswith(f"tool:{tool} "):
                continue
            if rx is None:
                if not label.endswith("input"):
                    continue
                hit = snippet(text, 0, 0, args.crop).replace("»«", "", 1)
            else:
                m = rx.search(text)
                if not m:
                    continue
                hit = snippet(text, m.start(), m.end(), args.crop)
            if per_session is not None and per[sid] >= per_session:
                per[sid] += 1
                continue
            if max_hits is not None and total >= max_hits:
                omitted_max += 1
                continue
            if current != sid:
                if current is not None:
                    footer(current, per[current], per_session)
                s = admitted[sid]
                parent = f" ← {str(s['parent'])[:11]}" if s.get("parent") else ""
                print(
                    f"\n▶ {sid} · {_clip(s['title'], TITLE_CAP)} · {s['role']}{parent} · "
                    f"{day(s['created'])} · {s.get('copy_label') or s.get('copy')}"
                )
                current = sid
                shown_sessions += 1
            role = who({**data, "type": mtype}) if mtype == "user" else mtype
            print(f"   #{pos} {day(created)[11:]} [{role}/{_short_label(label)}] {hit}")
            per[sid] += 1
            total += 1

    if current is not None:
        footer(current, per[current], per_session)
    if omitted_max:
        print("\n" + _cap_line(omitted_max, flag="--all", noun="hit" if omitted_max == 1 else "hits"))
    copies = acc["copies"]
    print(
        f"\n{total} hit(s) shown in {shown_sessions} session(s), out of {sum(copies.values())} session(s) searched: "
        f"{copies['live']} live, {copies['historical']} historical."
    )
    copy_notes(acc, show_all=show_all)


# @beacon[
#   id=oc-search@main,
#   role=main,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Display-only search over unclosed Room sessions by default or explicit identity/overlap selections plus labelled History metadata; --since uses Room overlap and History last activity; --all removes total/default per-session caps but preserves explicit --per-session; recorded readers expose errors.,
# ]
def main(argv: list[str] | None = None, *, room: Any = None, include_history: bool = True) -> int:
    ap = argparse.ArgumentParser(
        description="Search live Room sessions (OpenCode API, Claude transcripts, Neon transcripts) and labelled History; read-only."
    )
    ap.add_argument("--grep", help="text to find in messages: text, reasoning, tool inputs and outputs, user/system")
    ap.add_argument("--regex", action="store_true", help="treat --grep as a regular expression")
    ap.add_argument("--case", action="store_true", help="case-sensitive")
    ap.add_argument("--tools", action="store_true", help="tool-call counts across the admitted sessions")
    ap.add_argument("--by-agent", action="store_true", help="with --tools: group counts by session role")
    ap.add_argument("--tool", help="only this tool's calls (its input; with --grep, input or output must match)")
    ap.add_argument("--program", help='the program handle, e.g. "[ap:9ONSIN]"')
    ap.add_argument("--title", help="sessions whose recorded label/title contains this text")
    ap.add_argument("--agent", help="sessions whose Room role matches this value")
    ap.add_argument("--since", help="Room overlap window; History last-activity cutoff (e.g. 30m / 6h / 7d)")
    ap.add_argument("--sid", help="session id or literal prefix resolved through Room, or History key")
    ap.add_argument("--original", action="store_true", help="for historical sessions, read verified full original")
    only = ap.add_mutually_exclusive_group()
    only.add_argument("--claude-only", action="store_true", help="search only Claude sessions")
    only.add_argument("--opencode-only", action="store_true", help="search only OpenCode sessions")
    only.add_argument("--neon-only", action="store_true", help="search only Antigravity/Neon sessions")
    ap.add_argument("--all", action="store_true", help="remove total hit cap and default per-session cap; explicit --per-session still applies")
    ap.add_argument("--max-hits", type=int, default=DEFAULT_MAX_HITS, help=f"max hits shown (default {DEFAULT_MAX_HITS})")
    ap.add_argument("--per-session", type=int, default=None, help=f"max hits per session (default {DEFAULT_PER_SESSION})")
    ap.add_argument("--crop", type=int, default=DEFAULT_CROP, help=f"snippet width in chars (default {DEFAULT_CROP})")
    args = ap.parse_args(argv)
    if not (args.grep or args.tools or args.tool):
        ap.error("give --grep TEXT, --tools, or --tool NAME")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    owned_room = room is None
    active_room = _open_room() if owned_room else room
    archive = None
    history_settings = None
    accounting = _accounting()
    try:
        admitted = select_room_sessions(args, room=active_room)
        live_ids = set(admitted)
        if include_history:
            import oc_history as history
            import oc_history_settings

            history_settings = oc_history_settings.load()
            try:
                archive = history.open_archive(history_settings.archive_path, readonly=True)
                if archive is None:
                    raise RuntimeError(f"History database missing at {history_settings.archive_path}")
                archive.execute("BEGIN")
                since_ms_val = int(since_seconds(args.since) * 1000) if args.since else None
                for hsession in archived_sessions(
                    live_ids,
                    _history=archive,
                    _settings=history_settings,
                    _sid=(args.sid.split(":", 1)[1] if args.sid and ":" in args.sid else args.sid) or None,
                    _prefix=True,
                ):
                    if since_ms_val is not None:
                        updated = (hsession.get("time") or {}).get("updated") or 0
                        if updated < since_ms_val:
                            continue
                    info = session_info(hsession)
                    if admits(info, args):
                        admitted[info["id"]] = info
            except Exception as error:
                accounting["history_error"] = f"{type(error).__name__}: {error}"
        if not admitted:
            print("No session matches those filters.")
            copy_notes(accounting, show_all=bool(args.all))
            return 1
        if args.tools:
            cmd_tools(
                admitted,
                args.by_agent,
                original=args.original,
                accounting=accounting,
                show_all=bool(args.all),
                room=active_room,
                history_con=archive,
                history_settings=history_settings,
            )
        else:
            cmd_search(
                admitted,
                args,
                accounting=accounting,
                room=active_room,
                history_con=archive,
                history_settings=history_settings,
            )
        return 0 if not accounting.get("history_error") else 2
    finally:
        if archive is not None:
            archive.close()
        if owned_room:
            active_room.store.close()


if __name__ == "__main__":
    raise SystemExit(main())
