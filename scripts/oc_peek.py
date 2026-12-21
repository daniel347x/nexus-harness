#!/usr/bin/env python3
"""oc_peek.py — grep → pin → window over a session's conversation strictly via Room (Destination 2, U9-P1).

    oc.sh peek ("[ap:PROG]" [--worker current|all|N] | --sid SID)
        --index [--all]                one line per message (newest 40 by default; --all for whole history)
        --grep TEXT [--regex] [--all]  search reasoning, text, tool inputs and outputs
        --at IDX [--before 3 --after 5]  window around message IDX
        --turns N | --since 10m        recent message window shortcuts
        --tools none|names|io          tool rendering in windows
        --all | --full | --crop N      uncap or crop window parts
        --wait-steer "[ap:STEER]"      wait on the steer's Room ring/reply (I-10, zero sleep/deadline)

Resolves `--sid` strictly through `Room.session(S)` / `Room.session_by_prefix(prefix)` (with explicit
History lookup for unrowed archived ids), and resolves program targets strictly through `Room.program(P)`
and `Room.running_sessions(program=P)`. Pure Room-first resolution with no prefix-to-engine heuristics,
no YAML state reads, no sleep/polling loops, and no per-call deadlines.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from typing import Any, Mapping

from oc_claude_view import CopyUnavailable, NoSessionRowError, conversation, phase_note
from oc_client import (
    model_ref_str,
    msg_cost,
    msg_created,
    msg_text,
    msg_tokens,
    msg_tools,
    msg_type,
    tool_output_text,
    who,
)
import oc_receipt

DEFAULT_INDEX_LIMIT = 40
DEFAULT_GREP_LIMIT = 40
DEFAULT_PART_CHARS = 2000
DEFAULT_PART_LINES = 36
GUARD_HEAD_LINES = 18
GUARD_TAIL_LINES = 12
GUARD_HEAD_CHARS = 1200
GUARD_TAIL_CHARS = 800
GREP_CONTEXT_CHARS = 60
MAX_GREP_MATCH_CHARS = 160
WS = re.compile(r"\s+")
SID_ALIASES = ("claude:", "opencode:", "antigravity:")


def _cap_list(rows: list[Any], limit: int | None, *, flag: str = "--all", noun: str = "more", tail: bool = False) -> tuple[list[Any], str | None]:
    if limit is None or len(rows) <= limit:
        return rows, None
    omitted = len(rows) - limit
    shown = rows[-limit:] if tail else rows[:limit]
    return shown, f"+{omitted} more {noun} · {flag}"


def _hms(ms: int | None, *, seconds: bool = False) -> str:
    if not ms:
        return "--:--:--" if seconds else "--:--"
    ts = ms / 1000.0 if ms > 1e11 else float(ms)
    return time.strftime("%H:%M:%S" if seconds else "%H:%M", time.localtime(ts))


def _open_room():
    from engine.room import Room

    return Room.open()


def _sid_name(handle: str) -> str:
    text = str(handle or "").strip().strip("`'\"")
    return text.split(":", 1)[1] if text.startswith(SID_ALIASES) else text


# ----------------------------------------------------------------------------- I-10 ring-based wait_steer


# @beacon[
#   id=oc-peek@wait_steer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Find a steer by its exact message primary key or stored record at Room, then follow its existing answer chain through the armed state watch. No global steer drain, sleep loop, wall-clock deadline or identity heuristic.,
# ]
def wait_steer(program: str, steer: str, *, room: Any = None, out: Any = print) -> int:
    """Wait on an exact stored steer identity and its Room answer chain through the existing armed watch."""
    owned = room is None
    active_room = _open_room() if owned else room
    try:
        def _find_steer() -> dict[str, Any] | None:
            if steer.isdecimal():
                ans = active_room.message(steer)
                if isinstance(ans, dict) and (ans.get("error") or {}).get("code") == "not_found":
                    return None
                if not isinstance(ans, dict) or ans.get("error"):
                    raise RuntimeError(f"Room.message({steer}) failed: {(ans or {}).get('error')}")
                row = ans.get("data")
                return dict(row) if isinstance(row, Mapping) and row.get("kind") == "steer" else None
            ans = active_room.messages(kind="steer", record=steer, limit=1)
            if not isinstance(ans, dict) or ans.get("error"):
                raise RuntimeError(f"Room.messages(record={steer}) failed: {(ans or {}).get('error')}")
            items = ans.get("items") or []
            return dict(items[0]) if items else None

        def _check_reply(msg_row: Mapping[str, Any]) -> tuple[str, dict[str, Any] | None]:
            ans = active_room.active_answer_for(msg_row["id"])
            if not isinstance(ans, dict):
                raise RuntimeError("Room.active_answer_for returned non-dict")
            err = ans.get("error")
            if err:
                code = err.get("code") if isinstance(err, dict) else str(err)
                if code != "not_found":
                    raise RuntimeError(f"Room.active_answer_for failed: {err}")
                return "pending", None
            data = ans.get("data")
            if isinstance(data, Mapping) and data.get("state") in ("passed", "returned"):
                return str(data["state"]), dict(data)
            return "pending", (dict(data) if isinstance(data, Mapping) else None)

        steer_row = _find_steer()
        if steer_row is None:
            out(f"Cannot follow {steer} for {program}: no recorded steer message in Room.")
            return 1

        with active_room.open_state_watch() as watch:
            while True:
                cur = active_room.message(steer_row["id"])
                if not isinstance(cur, dict) or cur.get("error"):
                    raise RuntimeError(f"Room.message({steer_row['id']}) failed: {(cur or {}).get('error')}")
                mdata = cur.get("data") or steer_row
                if mdata.get("state") == "returned":
                    out(f"Steer {steer} returned: {mdata.get('returned_why') or 'not recorded'}")
                    return 1
                state, reply = _check_reply(mdata)
                if state == "passed" and reply is not None:
                    out(f"Answer to {steer} · message {reply['id']} · sender {reply.get('sender') or 'not recorded'}")
                    if reply.get("body"):
                        out(str(reply["body"]))
                    return 0
                if state == "returned" and reply is not None:
                    out(f"Answer to {steer} returned: {reply.get('returned_why') or 'not recorded'}")
                    return 1
                watch.wait()
    finally:
        if owned:
            active_room.store.close()


# ----------------------------------------------------------------------------- session selection (Room only)


# @beacon[
#   id=oc-peek@room_targets,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Resolve one --sid strictly via Room.session(exact) then Room.session_by_prefix(prefix), falling back to exact verified History lookup only when unrowed; zero prefix-to-engine guesses and zero Room.sessions(prefix=...).,
# ]
def _room_targets(handle: str, *, room: Any = None) -> list[dict[str, Any]]:
    text = _sid_name(handle)
    if not text:
        raise SystemExit("give a session id or literal id prefix after --sid")
    owned = room is None
    active_room = _open_room() if owned else room
    try:
        ans = active_room.session(text)
        if not isinstance(ans, dict):
            raise SystemExit(f"❌ {text!r} cannot be resolved: Room returned non-dict")
        err = ans.get("error")
        if not err:
            data = ans.get("data")
            if isinstance(data, Mapping) and data.get("id"):
                return [dict(data)]
            raise SystemExit(f"❌ {text!r} cannot be resolved: Room returned no session data")
        code = err.get("code") if isinstance(err, dict) else str(err)
        if code != "not_found":
            raise SystemExit(f"❌ {text!r} cannot be resolved: Room error ({err})")

        pref_ans = active_room.session_by_prefix(text)
        if not isinstance(pref_ans, dict):
            raise SystemExit(f"❌ {text!r} cannot be resolved: Room.session_by_prefix returned non-dict")
        pref_err = pref_ans.get("error")
        if not pref_err:
            pdata = pref_ans.get("data")
            if isinstance(pdata, Mapping) and pdata.get("id"):
                full_ans = active_room.session(pdata["id"])
                if isinstance(full_ans, dict) and not full_ans.get("error") and isinstance(full_ans.get("data"), Mapping):
                    return [dict(full_ans["data"])]
                return [dict(pdata)]
        else:
            pcode = pref_err.get("code") if isinstance(pref_err, dict) else str(pref_err)
            if pcode == "ambiguous_prefix":
                matches = ((pref_ans.get("data") or {}).get("matches") or ())[:8]
                listing = "\n".join(f"  {sid}" for sid in matches)
                raise SystemExit(f"❌ {text!r} is ambiguous; give more characters:\n{listing}")
            if pcode != "not_found":
                raise SystemExit(f"❌ {text!r} cannot be resolved: Room.session_by_prefix error ({pref_err})")

        # Unrowed id: check History for an exact historical session row (never prefix-routed).
        from oc_claude_view import archived_sessions

        hist_hits = archived_sessions(set(), _sid=text, _prefix=False)
        if len(hist_hits) == 1:
            return [hist_hits[0]]
        if len(hist_hits) > 1:
            listing = "\n".join(f"  {s['id']}" for s in hist_hits[:8])
            raise SystemExit(f"❌ {text!r} is ambiguous in History:\n{listing}")
        raise SystemExit(f"❌ no_session_row: no session matches {text!r}")
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-peek@select_sessions,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Select targets through Room.program and its running_sessions population, or explicit session reads; no meta rules or native inventory scans.,
# ]
def select_sessions(args: argparse.Namespace, *, room: Any = None) -> list[dict[str, Any]]:
    """Select program lead, program workers, or explicit --sid strictly from Room."""
    if args.sid:
        return _room_targets(args.sid, room=room)
    if not args.program:
        raise SystemExit("give a program handle (with optional --worker) or --sid")

    owned = room is None
    active_room = _open_room() if owned else room
    try:
        prog_ans = active_room.program(args.program)
        if not isinstance(prog_ans, dict) or prog_ans.get("error"):
            err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else "malformed Room.program answer"
            raise SystemExit(f"{args.program}: {err} — use --sid")
        pdata = prog_ans.get("data") or {}
        lead_id = pdata.get("lead")
        lead_state = pdata.get("lead_state")
        if not args.worker:
            if not lead_id:
                raise SystemExit(f"{args.program}: no session holds program:{args.program} — use --sid")
            if isinstance(lead_state, Mapping) and lead_state.get("id"):
                return [dict(lead_state)]
            return _room_targets(str(lead_id), room=active_room)

        open_ans = active_room.running_sessions(program=args.program)
        if not isinstance(open_ans, dict) or open_ans.get("error"):
            err = (open_ans or {}).get("error") if isinstance(open_ans, dict) else "malformed Room.running_sessions answer"
            raise SystemExit(f"{args.program}: Room.running_sessions failed: {err}")
        kids = [
            dict(row)
            for row in (open_ans.get("items") or ())
            if isinstance(row, Mapping) and row.get("id") and row.get("id") != lead_id
        ]
        kids.sort(key=lambda r: float(r.get("started_at") or 0.0), reverse=True)
        if not kids:
            raise SystemExit(f"{args.program}: no open worker sessions")
        which = str(args.worker)
        if which == "all":
            return kids
        if which == "current":
            live = [k for k in kids if k.get("shows") in ("running", "prompt open", "waiting (requires action)")]
            return [live[0] if live else kids[0]]
        try:
            n = int(which)
        except ValueError:
            raise SystemExit(f"--worker expects current | all | N, got {which!r}")
        return kids[: max(0, n)]
    finally:
        if owned:
            active_room.store.close()


# ----------------------------------------------------------------------------- rendering helpers


def snippet(s: str, n: int = 90) -> str:
    s = WS.sub(" ", (s or "").strip())
    return s if len(s) <= n else s[: n - 1] + "…"


def crop(s: str, n: int | None) -> str:
    if n is None or len(s) <= n:
        return s
    return s[:n] + f"\n…[+{len(s) - n} chars; --all to uncrop]"


def guard_part(
    s: str,
    *,
    max_chars: int = DEFAULT_PART_CHARS,
    max_lines: int = DEFAULT_PART_LINES,
    flag: str = "--all",
) -> str:
    if not s:
        return ""
    lines = s.splitlines()
    if len(s) <= max_chars and len(lines) <= max_lines:
        return s
    if len(lines) == 1:
        head_s = s[:GUARD_HEAD_CHARS]
        tail_s = s[-GUARD_TAIL_CHARS:]
        omitted_chars = len(s) - len(head_s) - len(tail_s)
        if omitted_chars <= 0:
            return s
        return f"{head_s}\n… [+{omitted_chars:,} more chars · {flag}]\n{tail_s}"
    head: list[str] = []
    head_chars = 0
    for ln in lines[:GUARD_HEAD_LINES]:
        if head and head_chars + len(ln) + 1 > GUARD_HEAD_CHARS:
            break
        if not head and len(ln) > GUARD_HEAD_CHARS:
            head.append(ln[:GUARD_HEAD_CHARS])
            break
        head.append(ln)
        head_chars += len(ln) + 1
    rest = lines[len(head) :]
    tail_rev: list[str] = []
    tail_chars = 0
    for ln in reversed(rest):
        if len(tail_rev) >= GUARD_TAIL_LINES:
            break
        if tail_rev and tail_chars + len(ln) + 1 > GUARD_TAIL_CHARS:
            break
        if not tail_rev and len(ln) > GUARD_TAIL_CHARS:
            tail_rev.append(ln[-GUARD_TAIL_CHARS:])
            break
        tail_rev.append(ln)
        tail_chars += len(ln) + 1
    tail = list(reversed(tail_rev))
    omitted_lines = max(0, len(lines) - len(head) - len(tail))
    shown_chars = sum(len(x) for x in head) + sum(len(x) for x in tail)
    omitted_chars = max(0, len(s) - shown_chars)
    if omitted_lines == 0 and omitted_chars == 0:
        return s
    elision = (
        f"… [+{omitted_lines} more lines ({omitted_chars:,} chars) · {flag}]"
        if omitted_lines > 0
        else f"… [+{omitted_chars:,} more chars · {flag}]"
    )
    return "\n".join([*head, elision, *tail])


def items(m: dict[str, Any]) -> list[dict[str, Any]]:
    if msg_type(m) == "assistant":
        return list(m.get("content") or [])
    text = msg_text(m)
    if not text:
        rest = {k: v for k, v in m.items() if k not in ("id", "time", "type", "metadata", "sessionID")}
        text = json.dumps(rest, ensure_ascii=False, default=str) if rest else ""
    return [{"type": msg_type(m), "text": text}]


def piece_kind(p: dict[str, Any]) -> str:
    t = p.get("type")
    if t == "reasoning":
        return "thinking"
    if t == "tool":
        return f"tool:{p.get('name', '?')}"
    if t in ("text", "user", "synthetic", "system"):
        return "text"
    return str(t or "?")


def short_tool_name(name: str | None) -> str:
    n = name or "?"
    for pre in ("mcp__workflowy__", "mcp_workflowy_", "workflowy_", "workflowy-"):
        if n.startswith(pre):
            return "wf." + n[len(pre) :]
    if n in ("mcp__context__context_status", "mcp_context_context_status"):
        return "context_status"
    if n.startswith("mcp__") and "__" in n[5:]:
        server, tool = n[5:].split("__", 1)
        return f"{server}.{tool}"
    return n


def index_part_kinds(pieces: list[dict[str, Any]]) -> list[str]:
    non_tools: list[str] = []
    tool_counts: dict[str, int] = {}
    for p in pieces:
        if p.get("type") == "tool":
            label = short_tool_name(p.get("name"))
            tool_counts[label] = tool_counts.get(label, 0) + 1
        else:
            k = piece_kind(p)
            if k not in non_tools:
                non_tools.append(k)
    tools = [f"{name}×{count}" if count > 1 else name for name, count in tool_counts.items()]
    return non_tools + tools


def first_words(pieces: list[dict[str, Any]]) -> str:
    for want in ("text", "thinking"):
        for p in pieces:
            if p.get("type") != "tool" and piece_kind(p) == want and (p.get("text") or "").strip():
                return snippet(p["text"])
    for p in pieces:
        if p.get("type") == "tool":
            inp = (p.get("state") or {}).get("input")
            return snippet(json.dumps(inp, ensure_ascii=False, default=str) if inp is not None else "")
        if (p.get("text") or "").strip():
            return snippet(p["text"])
    return ""


def tool_io(p: dict[str, Any]) -> tuple[str, str, str]:
    st = p.get("state") or {}
    inp = st.get("input")
    inp_s = (
        inp
        if isinstance(inp, str)
        else json.dumps(inp, ensure_ascii=False, indent=1, default=str)
        if inp is not None
        else ""
    )
    out_s = tool_output_text(st)
    err = st.get("error")
    if not out_s and err:
        out_s = f"ERROR: {err.get('message') if isinstance(err, dict) else err}"
    return st.get("status", "?"), inp_s, out_s


# ----------------------------------------------------------------------------- modes


# @beacon[
#   id=oc-peek@render_index,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render compact --index lines with stable #idx pins, duration, role, short tool badges, and head preview; caps to newest limit messages with --all override.,
# ]
def render_index(msgs: list[dict[str, Any]], *, limit: int | None = None, agent: str | None = None) -> None:
    indexed = list(enumerate(msgs))
    shown, more = _cap_list(indexed, limit, flag="--all", noun="earlier", tail=True)
    if more:
        print(more)
    same_agent = f"assistant ({agent})" if agent else None
    for idx, m in shown:
        pieces = items(m)
        err = " ⚠️error" if m.get("error") else ""
        clock = m.get("time") or {}
        a, b = clock.get("created"), clock.get("completed")
        duration = f"{(b - a) / 1000:.1f}s" if isinstance(a, (int, float)) and isinstance(b, (int, float)) and b >= a else "—"
        role = who(m)
        if same_agent and role == same_agent:
            role = "assistant"
        print(f"#{idx:<4} {_hms(msg_created(m))} {duration:>6} {role} [{', '.join(index_part_kinds(pieces))}]{err} \"{first_words(pieces)}\"")


# @beacon[
#   id=auto-beacon@render_grep-np6r,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Grep reasoning, text, and tool I/O across conversation messages with compact short tool labels and default capping (--all for every hit).,
# ]
def render_grep(
    msgs: list[dict[str, Any]],
    needle: str,
    regex: bool,
    max_per_part: int = 3,
    *,
    limit: int | None = None,
    agent: str | None = None,
) -> int:
    pat = re.compile(needle if regex else re.escape(needle), re.I)
    same_agent = f"assistant ({agent})" if agent else None
    rows: list[str] = []
    for idx, m in enumerate(msgs):
        role = who(m)
        if same_agent and role == same_agent:
            role = "assistant"
        for p in items(m):
            fields_list: list[tuple[str, str]] = []
            if p.get("type") == "tool":
                _st, inp_s, out_s = tool_io(p)
                tname = short_tool_name(p.get("name"))
                fields_list.append((f"{tname}/in", inp_s))
                fields_list.append((f"{tname}/out", out_s))
            else:
                fields_list.append((piece_kind(p), p.get("text", "")))
            for label, hay in fields_list:
                shown = 0
                for mt in pat.finditer(hay or ""):
                    a, b = mt.start(), mt.end()
                    pre = WS.sub(" ", hay[max(0, a - GREP_CONTEXT_CHARS) : a])
                    mid = WS.sub(" ", hay[a:b])
                    if len(mid) > MAX_GREP_MATCH_CHARS:
                        mid = mid[:100] + f"…[+{len(mid) - 140} chars]…" + mid[-40:]
                    post = WS.sub(" ", hay[b : b + GREP_CONTEXT_CHARS])
                    line = f"#{idx:<4} [{role}/{label}] …{pre}»{mid}«{post}…"
                    shown += 1
                    if shown >= max_per_part:
                        more_in_part = sum(1 for _ in pat.finditer(hay)) - shown
                        if more_in_part > 0:
                            line += f" (+{more_in_part} in part)"
                        rows.append(line)
                        break
                    rows.append(line)
    visible, more = _cap_list(rows, limit, flag="--all", noun="hits")
    for line in visible:
        print(line)
    if more:
        print(more)
    print(f"{len(rows)} hit(s) in {len(msgs)} messages · --at IDX [--before B --after A]")
    return len(rows)


# @beacon[
#   id=auto-beacon@render_window-ots6,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render one copy's message window with short tool names, head+tail part guarding (--all/--full uncaps, --crop N crops), and stored token/cost/finish metadata.,
# ]
def render_window(
    msgs: list[dict[str, Any]],
    indices: list[int],
    tools: str,
    crop_n: int | None,
    *,
    guard: bool = False,
    agent: str | None = None,
) -> None:
    same_agent = f"assistant ({agent})" if agent else None

    def _fit(text: str) -> str:
        if crop_n is not None:
            return crop(text, crop_n)
        if guard:
            return guard_part(text)
        return text

    for idx in indices:
        if idx < 0 or idx >= len(msgs):
            continue
        m = msgs[idx]
        role = who(m)
        if same_agent and role == same_agent:
            role = "assistant"
        head = f"#{idx} {_hms(msg_created(m), seconds=True)} {role}"
        if msg_type(m) == "assistant":
            head += f"  {model_ref_str(m.get('model'))}"
            if "tokens" in m:
                tk = msg_tokens(m)
                head += (
                    f"  tokens in={tk['input']} out={tk['output']} reas={tk['reasoning']}"
                    f" cache r={tk['cache']['read']} w={tk['cache']['write']}"
                )
            if "cost" in m:
                head += f"  cost={msg_cost(m)}"
        if m.get("finish"):
            head += f"  finish={m['finish']}"
        if m.get("error"):
            head += f"  ⚠️ error={json.dumps(m['error'], default=str)[:200]}"
        print(f"── {head}")
        for p in items(m):
            kind = p.get("type")
            if kind == "reasoning":
                print("  ┃ thinking:")
                for ln in _fit((p.get("text") or "").rstrip()).splitlines():
                    print(f"  ┃ {ln}")
            elif kind == "tool":
                if tools == "none":
                    continue
                st, inp_s, out_s = tool_io(p)
                print(f"  ▸ tool {short_tool_name(p.get('name'))} [{st}]")
                if tools == "io":
                    if inp_s:
                        print("    input:")
                        for ln in _fit(inp_s).splitlines():
                            print(f"      {ln}")
                    if out_s:
                        print("    output:")
                        for ln in _fit(out_s).splitlines():
                            print(f"      {ln}")
            else:
                print("  text:" if piece_kind(p) == "text" else f"  ({kind}):")
                for ln in _fit((p.get("text") or "").rstrip()).splitlines():
                    print(f"    {ln}")


def parse_since(spec: str) -> float:
    m = re.fullmatch(r"(\d+)\s*([smhd]?)", spec.strip().lower())
    if not m:
        raise SystemExit(f"--since expects e.g. 10m, 2h, 90s, 1d (got {spec!r})")
    n, unit = int(m.group(1)), m.group(2) or "m"
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def window_tools(msgs: list[dict[str, Any]], indices: list[int]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for idx in indices:
        if idx < 0 or idx >= len(msgs):
            continue
        for p in items(msgs[idx]):
            if p.get("type") == "tool":
                st = (p.get("state") or {}).get("status", "?")
                rows.append({"name": str(p.get("name") or "?"), "state": str(st)})
    return rows


# @beacon[
#   id=auto-beacon@run-8u1a,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Peek selected live or historical conversations strictly via Room.program / Room.session / Room.session_by_prefix and oc_claude_view.conversation; no prefix heuristics or per-call deadlines.,
# ]
def run(args: argparse.Namespace, *, room: Any = None) -> int:
    modes = [
        bool(args.index),
        args.grep is not None,
        args.at is not None,
        args.turns is not None,
        args.since is not None,
    ]
    if sum(modes) > 1:
        raise SystemExit("pick ONE of --index / --grep / --at / --turns / --since")
    if sum(modes) == 0:
        args.index = True
    tools = args.tools or ("io" if args.at is not None else "names")
    uncapped = bool(getattr(args, "all", False) or getattr(args, "full", False))
    crop_n = None if uncapped else getattr(args, "crop", None)
    use_guard = not uncapped and crop_n is None
    window_fit = "all" if uncapped else f"crop={crop_n}" if crop_n is not None else "guarded"
    is_window_mode = args.at is not None or args.turns is not None or args.since is not None
    need_tool_bodies = args.grep is not None or (is_window_mode and tools == "io")
    observed_tools: list[dict[str, str]] | None = None

    owned = room is None
    active_room = _open_room() if owned else room
    try:
        targets = select_sessions(args, room=active_room)
        failed = False
        for target_i, s in enumerate(targets):
            if target_i > 0:
                print()
            sid = str(s["id"])
            try:
                read = conversation(
                    sid,
                    original=getattr(args, "original", False),
                    include_tool_bodies=need_tool_bodies,
                    room=active_room,
                )
            except (CopyUnavailable, NoSessionRowError, Exception) as error:
                title = s.get("label") or s.get("title") or "(untitled)"
                print(f"▶ {title}\n  sid={sid}\n  copy: none readable · {type(error).__name__}: {error}")
                failed = True
                continue
            msgs = read["messages"]
            shows = s.get("shows") or ("historical" if read["copy"] == "historical" else "not known")
            parent = f"  parent={s['parent']}" if s.get("parent") else ""
            title = s.get("label") or s.get("title") or "(untitled)"
            role_label = s.get("role") or "not recorded"
            print(f"▶ {title}")
            print(f"  sid={sid}  engine={s.get('engine') or 'not recorded'}  role={role_label}  shows={shows}  messages={len(msgs)}{parent}")
            print(f"  copy: {read['label']}")
            note = phase_note(s)
            if note:
                print(f"  {note}")
            if not msgs:
                print("(no messages)")
                if is_window_mode and observed_tools is None:
                    observed_tools = []
                continue
            if args.index:
                render_index(msgs, limit=None if getattr(args, "all", False) else DEFAULT_INDEX_LIMIT, agent=role_label)
            elif args.grep is not None:
                render_grep(
                    msgs,
                    args.grep,
                    args.regex,
                    limit=None if getattr(args, "all", False) else DEFAULT_GREP_LIMIT,
                    agent=role_label,
                )
            elif args.at is not None:
                if observed_tools is None:
                    observed_tools = []
                lo, hi = max(0, args.at - args.before), min(len(msgs) - 1, args.at + args.after)
                if args.at >= len(msgs):
                    print(f"#{args.at} is beyond the last message (#{len(msgs) - 1})")
                    continue
                print(f"window #{lo}..#{hi} around #{args.at}  (tools={tools}, {window_fit})")
                idxs = list(range(lo, hi + 1))
                observed_tools.extend(window_tools(msgs, idxs))
                render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=role_label)
            elif args.turns is not None:
                if observed_tools is None:
                    observed_tools = []
                n = max(1, args.turns)
                idxs = list(range(max(0, len(msgs) - n), len(msgs)))
                print(f"last {len(idxs)} message(s) #{idxs[0]}..#{idxs[-1]}  (tools={tools}, {window_fit})")
                observed_tools.extend(window_tools(msgs, idxs))
                render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=role_label)
            elif args.since is not None:
                if observed_tools is None:
                    observed_tools = []
                cutoff = (time.time() - parse_since(args.since)) * 1000
                idxs = [i for i, m in enumerate(msgs) if msg_created(m) >= cutoff]
                if not idxs:
                    print(f"no messages in the last {args.since}")
                    continue
                print(f"{len(idxs)} message(s) in the last {args.since}: #{idxs[0]}..#{idxs[-1]}  (tools={tools}, {window_fit})")
                observed_tools.extend(window_tools(msgs, idxs))
                render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=role_label)
        if getattr(args, "json", False):
            subject_sid = targets[0]["id"] if len(targets) == 1 else None
            subject_role = targets[0].get("role") if len(targets) == 1 else None
            subject_root = args.program if args.program else None
            oc_receipt.emit_receipt(
                "failed" if failed else "ok",
                session=subject_sid,
                agent=subject_role,
                root=subject_root,
                tools=observed_tools,
                error=oc_receipt.make_error("operation_failed", "one or more session copies were unreadable") if failed else None,
            )
        return 1 if failed else 0
    finally:
        if owned:
            active_room.store.close()


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="grep → pin → window over a session's conversation strictly via Room")
    ap.add_argument("program", nargs="?", help="program root handle, e.g. [ap:Y3DWY2] — its held lead by default")
    ap.add_argument("--worker", help=(
        "open program sessions except the lead: all or newest N; current prefers running, "
        "prompt open or waiting (requires action), otherwise newest"
    ))
    ap.add_argument("--sid", help="one session: exact id or literal prefix resolved through Room (or History key)")
    ap.add_argument("--original", action="store_true", help="for recorded historical copies, request verified full original; no reduced-copy fallback")
    ap.add_argument("--index", action="store_true", help=f"one line per message, newest {DEFAULT_INDEX_LIMIT} by default")
    ap.add_argument("--all", action="store_true", help="uncap --index, --grep, and window part guards")
    ap.add_argument("--grep", help=f"search reasoning, text, tool inputs and tool outputs (first {DEFAULT_GREP_LIMIT} hits)")
    ap.add_argument("--regex", action="store_true", help="treat --grep as a regular expression")
    ap.add_argument("--at", type=int, help="window around message index IDX")
    ap.add_argument("--before", type=int, default=3, help="messages before --at (default 3)")
    ap.add_argument("--after", type=int, default=5, help="messages after --at (default 5)")
    ap.add_argument("--turns", type=int, help="the last N messages as a window")
    ap.add_argument("--since", help="messages created in the last 10m / 2h / 1d as a window")
    ap.add_argument("--tools", choices=["none", "names", "io"], help="tool parts in windows (default: io for --at, names otherwise)")
    ap.add_argument("--crop", type=int, default=None, help="explicit per-part char crop in windows")
    ap.add_argument("--full", action="store_true", help="no guarding or cropping in windows")
    ap.add_argument("--wait-steer", metavar="STEER_AP", help="wait on the steer's Room ring/reply (I-10, zero deadline)")
    ap.add_argument("--json", action="store_true", help="emit one compact Contract C JSON receipt as the last line of stdout")
    args = ap.parse_args(argv)
    if args.wait_steer is not None:
        if not args.program:
            ap.error("--wait-steer needs the program root")
        rc = wait_steer(args.program, args.wait_steer)
        if args.json:
            oc_receipt.emit_receipt(
                "ok" if rc == 0 else "failed",
                root=args.program,
                error=None if rc == 0 else oc_receipt.make_error("operation_failed", f"wait-steer exit {rc}"),
            )
        sys.exit(rc)
    if not args.program and not args.sid:
        ap.error("give a program handle or --sid")
    try:
        rc = run(args)
    except SystemExit as exc:
        if not args.json:
            raise
        code = exc.code
        if isinstance(code, str):
            print(code, file=sys.stderr, flush=True)
            rc, msg = 1, code
        elif isinstance(code, int):
            rc, msg = code, "" if code == 0 else f"exit {code}"
        else:
            rc, msg = (0, "") if code is None else (1, str(code))
        if rc != 0:
            oc_receipt.emit_receipt(
                "failed",
                root=args.program if args.program else None,
                error=oc_receipt.make_error("operation_failed", msg),
            )
        sys.exit(rc)
    sys.exit(rc)


if __name__ == "__main__":
    main()
