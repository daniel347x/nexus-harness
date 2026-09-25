#!/usr/bin/env python3
"""oc_peek.py — grep → pin → window over a session's history. The boom answers *what's the status?*;
oc_peek answers *what exactly happened here?*

    python scripts/oc_peek.py ("[ap:PROG]" [--worker current|all|N] | --sid SID)     # Conductor by default
        --index                        one line per message for the WHOLE history:
                                       '#126 13:48 assistant [thinking, tool:bash, tool:context_status] "first ~90 chars"'
        --grep TEXT [--regex]          search EVERYTHING — reasoning, text, tool inputs, tool outputs —
                                       hits as '#idx [role/part-type] …snippet with the »match« marked…'
        --at IDX [--before 3 --after 5]   the window: full thinking + text + tool input/output for IDX-3..IDX+5
        --turns N | --since 10m        the 'recent' shortcuts when an index is not needed (units s/m/h/d)
        --tools none|names|io          how tool parts render inside a window (default io for --at; names otherwise)
        --crop N (default 4000) | --full   per-part crop in windows

The message index is the 0-based position in GET /session/{id}/message — append-only, so it is a stable pin:
grep to find, window to read (the node.search → node.read(offset, limit) pattern). --sid accepts a unique prefix
(the boom's `--workers` prints sid8 = ses_ + 8 hex). Plain UTF-8 text, never a modal push, never a send. Default mode: --index.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time

from oc_common import (
    Workflowy,
    hms,
    newest_live_row,
    oc_messages,
    oc_sessions,
    oc_status,
    pick_workers,
    registry_rows,
    resolve_sid_prefix,
    sessions_by_id,
)

RULE = "=" * 96
THIN = "-" * 96
WS = re.compile(r"\s+")


# ----------------------------------------------------------------------------- session selection


async def select_sessions(args: argparse.Namespace, sessions: list[dict], status: dict[str, str]) -> list[dict]:
    if args.sid:
        return [resolve_sid_prefix(args.sid, sessions)]
    if not args.program:
        raise SystemExit("give a program handle (with optional --worker) or --sid")
    by_id = sessions_by_id(sessions)
    async with Workflowy() as wf:
        _, root_note = await wf.read_note(args.program)
    rows = registry_rows(root_note)
    row = newest_live_row(rows, by_id)
    if not row:
        raise SystemExit(f"{args.program}: no registry row has a live session (rows: {len(rows)}) — use --sid")
    conductor = by_id[row["opencode_session_id"]]
    if not args.worker:
        return [conductor]
    workers = pick_workers(conductor["id"], sessions, args.worker, status)
    if not workers:
        raise SystemExit(f"{conductor.get('title')}: no worker (child) sessions")
    return workers


# ----------------------------------------------------------------------------- rendering helpers


def snippet(s: str, n: int = 90) -> str:
    s = WS.sub(" ", (s or "").strip())
    return s if len(s) <= n else s[: n - 1] + "…"


def crop(s: str, n: int | None) -> str:
    if n is None or len(s) <= n:
        return s
    return s[:n] + f"\n…[+{len(s) - n} chars; --full to uncrop]"


def who(info: dict) -> str:
    role = info.get("role", "?")
    agent = info.get("agent")
    return role if role == "user" or not agent else f"{role}({agent})"


def part_kinds(parts: list[dict]) -> list[str]:
    kinds: list[str] = []
    for p in parts:
        t = p.get("type")
        if t == "reasoning" and "thinking" not in kinds:
            kinds.append("thinking")
        elif t == "text" and "text" not in kinds:
            kinds.append("text")
        elif t == "tool":
            kinds.append(f"tool:{p.get('tool', '?')}")
    return kinds


def first_words(parts: list[dict]) -> str:
    for want in ("text", "reasoning"):
        for p in parts:
            if p.get("type") == want and p.get("text", "").strip():
                return snippet(p["text"])
    for p in parts:
        if p.get("type") == "tool":
            inp = (p.get("state") or {}).get("input")
            return snippet(json.dumps(inp, ensure_ascii=False, default=str) if inp is not None else "")
    return ""


def tool_io(p: dict) -> tuple[str, str, str]:
    st = p.get("state") or {}
    inp = st.get("input")
    inp_s = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False, indent=1, default=str) if inp is not None else ""
    out = st.get("output")
    out_s = out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1, default=str) if out is not None else ""
    if not out_s and st.get("error"):
        out_s = f"ERROR: {st.get('error')}"
    return st.get("status", "?"), inp_s, out_s


# ----------------------------------------------------------------------------- modes


def render_index(msgs: list[dict]) -> None:
    for idx, m in enumerate(msgs):
        info = m.get("info") or {}
        parts = m.get("parts") or []
        kinds = part_kinds(parts)
        t = (info.get("time") or {}).get("created")
        err = " ⚠️error" if info.get("error") else ""
        print(f"#{idx:<4} {hms(t)} {who(info):<22} [{', '.join(kinds)}]{err} \"{first_words(parts)}\"")


# @beacon[
#   id=auto-beacon@render_grep-np6r,
#   role=render_grep,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def render_grep(msgs: list[dict], needle: str, regex: bool, max_per_part: int = 3) -> int:
    pat = re.compile(needle if regex else re.escape(needle), re.I)
    hits = 0
    for idx, m in enumerate(msgs):
        info = m.get("info") or {}
        for p in m.get("parts") or []:
            t = p.get("type")
            fields: list[tuple[str, str]] = []
            if t in ("text", "reasoning"):
                fields.append(("thinking" if t == "reasoning" else "text", p.get("text", "")))
            elif t == "tool":
                _st, inp_s, out_s = tool_io(p)
                fields.append((f"tool:{p.get('tool', '?')}/input", inp_s))
                fields.append((f"tool:{p.get('tool', '?')}/output", out_s))
            for label, hay in fields:
                shown = 0
                for mt in pat.finditer(hay or ""):
                    a, b = mt.start(), mt.end()
                    pre = WS.sub(" ", hay[max(0, a - 70): a])
                    mid = WS.sub(" ", hay[a:b])
                    post = WS.sub(" ", hay[b: b + 70])
                    print(f"#{idx:<4} [{who(info)}/{label}] …{pre}»{mid}«{post}…")
                    hits += 1
                    shown += 1
                    if shown >= max_per_part:
                        more = len(list(pat.finditer(hay))) - shown
                        if more > 0:
                            print(f"      (+{more} more in this part)")
                        break
    print(THIN)
    print(f"{hits} hit(s) in {len(msgs)} messages · window one with: --at IDX [--before B --after A]")
    return hits


# @beacon[
#   id=auto-beacon@render_window-ots6,
#   role=render_window,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
def render_window(msgs: list[dict], indices: list[int], tools: str, crop_n: int | None) -> None:
    for idx in indices:
        if idx < 0 or idx >= len(msgs):
            continue
        m = msgs[idx]
        info = m.get("info") or {}
        parts = m.get("parts") or []
        t = info.get("time") or {}
        head = f"#{idx} {hms(t.get('created'), seconds=True)} {who(info)}"
        if info.get("role") == "assistant":
            tk = info.get("tokens") or {}
            cache = tk.get("cache") or {}
            head += (f"  {info.get('providerID')}/{info.get('modelID')}"
                     f"  tokens in={tk.get('input')} out={tk.get('output')} reas={tk.get('reasoning')}"
                     f" cache r={cache.get('read')} w={cache.get('write')}  cost={info.get('cost')}")
            if info.get("finish"):
                head += f"  finish={info['finish']}"
        if info.get("error"):
            head += f"  ⚠️ error={json.dumps(info['error'], default=str)[:200]}"
        print(THIN)
        print(head)
        for p in parts:
            kind = p.get("type")
            if kind == "reasoning":
                print("  ┃ thinking:")
                for ln in crop(p.get("text", "").rstrip(), crop_n).splitlines():
                    print(f"  ┃ {ln}")
            elif kind == "text":
                print("  text:")
                for ln in crop(p.get("text", "").rstrip(), crop_n).splitlines():
                    print(f"    {ln}")
            elif kind == "tool":
                if tools == "none":
                    continue
                st, inp_s, out_s = tool_io(p)
                print(f"  ▸ tool {p.get('tool', '?')} [{st}]")
                if tools == "io":
                    if inp_s:
                        print("    input:")
                        for ln in crop(inp_s, crop_n).splitlines():
                            print(f"      {ln}")
                    if out_s:
                        print("    output:")
                        for ln in crop(out_s, crop_n).splitlines():
                            print(f"      {ln}")
            elif kind in ("step-start", "step-finish"):
                continue
            else:
                print(f"  ({kind}) {snippet(json.dumps(p, default=str), 160)}")


def parse_since(spec: str) -> float:
    m = re.fullmatch(r"(\d+)\s*([smhd]?)", spec.strip().lower())
    if not m:
        raise SystemExit(f"--since expects e.g. 10m, 2h, 90s, 1d (got '{spec}')")
    n, unit = int(m.group(1)), m.group(2) or "m"
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


# ----------------------------------------------------------------------------- main


# @beacon[
#   id=auto-beacon@run-8u1a,
#   role=run,
#   slice_labels=opc-basic,
#   kind=ast,
# ]
async def run(args: argparse.Namespace) -> int:
    modes = [bool(args.index), args.grep is not None, args.at is not None, args.turns is not None, args.since is not None]
    if sum(modes) > 1:
        raise SystemExit("pick ONE of --index / --grep / --at / --turns / --since")
    if sum(modes) == 0:
        args.index = True
    tools = args.tools or ("io" if args.at is not None else "names")
    crop_n = None if args.full else args.crop

    try:
        sessions = oc_sessions()
    except Exception as e:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {e}")
    status_ok, status = oc_status()
    targets = await select_sessions(args, sessions, status)

    for s in targets:
        sid = s["id"]
        msgs = oc_messages(sid)
        st = status.get(sid, "idle") if status_ok else "unknown"
        parent = f"  parent={s['parentID'][:12]}…" if s.get("parentID") else ""
        print(RULE)
        print(f"▶ {s.get('title') or '(untitled)'}")
        print(f"  sid={sid}  agent={s.get('agent') or '?'}  status={st}  messages={len(msgs)}{parent}")
        print(RULE)
        if not msgs:
            print("(no messages)")
            continue
        if args.index:
            render_index(msgs)
        elif args.grep is not None:
            render_grep(msgs, args.grep, args.regex)
        elif args.at is not None:
            lo, hi = max(0, args.at - args.before), min(len(msgs) - 1, args.at + args.after)
            if args.at >= len(msgs):
                print(f"#{args.at} is beyond the last message (#{len(msgs) - 1})")
                continue
            print(f"window #{lo}..#{hi} around #{args.at}  (tools={tools}, crop={'off' if crop_n is None else crop_n})")
            render_window(msgs, list(range(lo, hi + 1)), tools, crop_n)
        elif args.turns is not None:
            n = max(1, args.turns)
            idxs = list(range(max(0, len(msgs) - n), len(msgs)))
            print(f"last {len(idxs)} message(s) #{idxs[0]}..#{idxs[-1]}  (tools={tools}, crop={'off' if crop_n is None else crop_n})")
            render_window(msgs, idxs, tools, crop_n)
        elif args.since is not None:
            cutoff = (time.time() - parse_since(args.since)) * 1000
            idxs = [i for i, m in enumerate(msgs) if ((m.get("info") or {}).get("time") or {}).get("created", 0) >= cutoff]
            if not idxs:
                print(f"no messages in the last {args.since}")
                continue
            print(f"{len(idxs)} message(s) in the last {args.since}: #{idxs[0]}..#{idxs[-1]}  (tools={tools}, crop={'off' if crop_n is None else crop_n})")
            render_window(msgs, idxs, tools, crop_n)
    return 0


def main() -> None:
    ap = argparse.ArgumentParser(description="grep → pin → window over an OpenCode session's history")
    ap.add_argument("program", nargs="?", help="program root handle, e.g. [ap:Y3DWY2] — its live Conductor by default")
    ap.add_argument("--worker", help="instead of the Conductor: current | all | N of its worker (child) sessions")
    ap.add_argument("--sid", help="explicit OpenCode session id or unique prefix (any session, child or top-level)")
    ap.add_argument("--index", action="store_true", help="one line per message, whole history (default mode)")
    ap.add_argument("--grep", help="search reasoning, text, tool inputs and tool outputs")
    ap.add_argument("--regex", action="store_true", help="treat --grep as a regular expression")
    ap.add_argument("--at", type=int, help="window around message index IDX")
    ap.add_argument("--before", type=int, default=3, help="messages before --at (default 3)")
    ap.add_argument("--after", type=int, default=5, help="messages after --at (default 5)")
    ap.add_argument("--turns", type=int, help="the last N messages as a window")
    ap.add_argument("--since", help="messages created in the last 10m / 2h / 1d as a window")
    ap.add_argument("--tools", choices=["none", "names", "io"], help="tool parts in windows (default: io for --at, names otherwise)")
    ap.add_argument("--crop", type=int, default=4000, help="per-part crop in windows (default 4000 chars)")
    ap.add_argument("--full", action="store_true", help="no cropping")
    args = ap.parse_args()
    if not args.program and not args.sid:
        ap.error("give a program handle or --sid")
    sys.exit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
