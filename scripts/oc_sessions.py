#!/usr/bin/env python3
"""oc_sessions.py — OpenCode session monitor and shelf snapshot built strictly on Room (U7-P11).

    oc.sh sessions                          # console view grouped from Room; writes nothing
    oc.sh sessions --to-dock                # etch a fresh program-monitoring snapshot
    oc.sh sessions --to-dock --mode shelves # etch a fresh shelf snapshot (Workflowy-only)
    oc.sh sessions --program "[ap:B6900D]"  # scoped view for one or more programs
    oc.sh sessions --prune --dry-run        # delegate to history_trim.run (read-only plan)

All program membership, roles, seats, sockets, lifecycles, sealed timestamps, and recorded
human-report links come strictly from Room (`Room.session`, `Room.session_chain`,
`Room.running_sessions`, `Room.program`, `Room.programs`, `Room.seat`, `Room.reports`,
`Room.dev_roots`, `Room.snapshots`, `Room.snapshot`).
OpenCode `metadata` and `agent` fields are never read, Workflowy replies fail closed via
`_require_wf_ok`, shelf peeks fail closed via `_shelf_rows`, git checks carry no local wait
cap and never swallow errors, and both snapshot writers are strictly etch-only over Store
module `snapshots` (`§3.9.10`: mint unique `[ap:CORE]`, commit row before capture, etch
without deleting anything). Explicit single-session deletion lives solely in
`oc.sh history purge --key` (design §3.9.11).
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))


SNAPSHOT_DOCK = "f5e26e71-70b4-45b0-9f78-43350f4d850a"
SUBAGENT_SUFFIX_RE = re.compile(r"\s*\(@[\w.\-]+ subagent\)\s*$")
AP_RE = re.compile(r"\[ap:([A-Z0-9]{6})\]")
RECENT_UNATTRIBUTED_S = 24 * 3600
MAX_UNATTRIBUTED_LISTED = 10
REPORT_CHARS = 6000
KIND_EMOJI = {
    "conductor": "🎼",
    "worker": "🔧",
    "seat": "🪑",
    "helper": "🔩",
    "warm": "🔥",
    "session": "💬",
}
UNKNOWN = "not known"

REPOS_ROOT = "/mnt/e/__daniel347x/__Dan_Root/__repos"
WORKTREE_REPOS = ("opencode-companion", "workflowy-nexus-mcp-tools", "samplemealplan")
WORKTREE_MAIN = "main"


class SessionsReadError(RuntimeError):
    """Room could not be read or returned an error."""


class ShelfReadError(RuntimeError):
    """A shelf dock.peek reply failed or was malformed."""


class WorkflowyReplyError(RuntimeError):
    """A Workflowy write or render reply was not confirmed with success=True."""


class GitCommandError(RuntimeError):
    """A read-only git inspection command failed."""


# ----------------------------------------------------------------------------- pure helpers


def ap_core(text: Any) -> str | None:
    """Extract the 6-character AP core from '[ap:CORE]', or None."""
    if not isinstance(text, str):
        return None
    match = AP_RE.search(text)
    return match.group(1) if match else None


def canonical_program(value: Any) -> str:
    """Normalize '[ap:CORE]' or bare 6-char CORE to '[ap:CORE]', or raise ValueError."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"invalid program handle: {value!r}")
    raw = value.strip()
    core = ap_core(raw)
    if core is None:
        if re.fullmatch(r"[A-Za-z0-9]{6}", raw):
            core = raw.upper()
        else:
            raise ValueError(f"invalid program handle: {value!r}")
    return f"[ap:{core}]"


def note_json(text: Any) -> dict[str, Any] | None:
    """Parse a JSON object string (or return an existing dict); return None on non-dict/invalid JSON."""
    if isinstance(text, dict):
        return text
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def find_yaml_key(obj: Any, key: str) -> Any:
    """Find the first value for `key` in a nested JSON dict/list structure, or None."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for value in obj.values():
            found = find_yaml_key(value, key)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = find_yaml_key(item, key)
            if found is not None:
                return found
    return None


def ago(ts_ms: int | float | None, *, now_s: float | None = None) -> str:
    """Human relative age from an epoch-millisecond timestamp."""
    if not ts_ms:
        return "—"
    now = time.time() if now_s is None else float(now_s)
    secs = max(0.0, now - float(ts_ms) / 1000.0)
    if secs < 60:
        return f"{int(secs)}s ago"
    if secs < 3600:
        return f"{int(secs // 60)}m ago"
    if secs < 86400:
        return f"{int(secs // 3600)}h ago"
    return f"{int(secs // 86400)}d ago"


def _t(s: Mapping[str, Any], key: str) -> int:
    time_map = s.get("time")
    if isinstance(time_map, Mapping):
        raw = time_map.get(key)
        if isinstance(raw, (int, float)):
            return int(raw)
    return 0


def _cost(s: Mapping[str, Any]) -> float:
    try:
        return float(s.get("cost") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def _model(s: Mapping[str, Any]) -> str:
    m = s.get("model")
    if isinstance(m, Mapping):
        pid, mid = m.get("providerID"), m.get("id")
        return f"{pid}/{mid}" if pid and mid else str(mid or pid or "?")
    return str(m or "?")


def _usd(x: float) -> str:
    return f"${x:.4f}" if 0 < x < 0.005 else f"${x:.2f}"


def _clean_title(title: str) -> str:
    t = SUBAGENT_SUFFIX_RE.sub("", title or "(untitled)").strip()
    return t[:90] + ("…" if len(t) > 90 else "")


def _prefix_key(title: str) -> str:
    first = (title or "(untitled)").strip().split()[0] if (title or "").strip() else "(untitled)"
    head = re.split(r"-[A-Z]?\d", first, maxsplit=1)[0].rstrip("-_·")
    return (head or first)[:40]


def _reading(sid: str, states: Mapping[str, str]) -> str:
    return states.get(sid) or UNKNOWN


def _state_txt(value: str) -> str:
    return "🟢 running" if value == "running" else value


def _handle(key: str | None) -> str:
    if not key:
        return "not recorded"
    return f"[ap:{key}]" if re.fullmatch(r"[A-Z0-9]{6}", key) else f"`{key}`"


def _count_nodes(d: Mapping[str, Any]) -> int:
    return 1 + sum(_count_nodes(c) for c in d.get("children", ()))


def split_handles(values: Sequence[str] | None) -> list[str]:
    """Split comma- or whitespace-separated handle arguments; drop pasted backticks."""
    out: list[str] = []
    for v in values or ():
        out.extend(x.strip().strip("`") for x in re.split(r"[,\s]+", v) if x.strip().strip("`"))
    return out


# ----------------------------------------------------------------------------- strict Workflowy gate


# @beacon[
#   id=oc_sessions@_require_wf_ok,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Strict fail-closed gate for every Workflowy reply in oc_sessions (anchor.point.capture, glimpse.run, anchor.point.promote): requires a decoded JSON dict with success is True and no truthy error, raising WorkflowyReplyError on None, malformed JSON, non-dict, missing/false success, or error.,
# ]
def _require_wf_ok(reply: Any, op: str) -> dict[str, Any]:
    """Require a Workflowy reply to decode to a dict with `success is True` and no error."""
    decoded = note_json(reply)
    if not isinstance(decoded, dict):
        preview = repr(reply)[:200]
        raise WorkflowyReplyError(f"{op}: malformed or non-object Workflowy reply: {preview}")
    if decoded.get("success") is not True or decoded.get("error"):
        err = decoded.get("error")
        detail = json.dumps(err, ensure_ascii=False)[:240] if err is not None else f"success={decoded.get('success')!r}"
        raise WorkflowyReplyError(f"{op}: Workflowy call did not succeed: {detail}")
    return decoded


@asynccontextmanager
async def _workflowy_client(wf: Any = None):
    """Yield an injected Workflowy test double, or open the real Workflowy client."""
    if wf is not None:
        yield wf
        return
    from oc_common import Workflowy

    async with Workflowy() as live_wf:
        yield live_wf


# ----------------------------------------------------------------------------- model & Room-only layout


class Node:
    """One session in the program display tree."""

    def __init__(
        self,
        s: dict[str, Any],
        kind: str,
        *,
        room_row: Mapping[str, Any] | None = None,
    ) -> None:
        self.s = s
        self.kind = kind
        self.room_row: dict[str, Any] | None = dict(room_row) if room_row is not None else None
        self.children: list[Node] = []
        self.socket: str | None = (
            str(room_row["socket"]) if room_row and isinstance(room_row.get("socket"), str) and room_row["socket"] else None
        )
        self.seat: str | None = (
            str(room_row["seat"]) if room_row and isinstance(room_row.get("seat"), str) else None
        )
        self.seat_number: int | None = (
            int(room_row["seat_number"]) if room_row and isinstance(room_row.get("seat_number"), int) else None
        )
        self.holds_seat: bool = bool(room_row.get("holds_seat")) if room_row else False
        self.shows: str | None = (
            str(room_row["shows"]) if room_row and isinstance(room_row.get("shows"), str) else None
        )
        self.stop_kind: str | None = (
            str(room_row["stop_kind"]) if room_row and isinstance(room_row.get("stop_kind"), str) else None
        )
        self.covered_seq: int | None = (
            int(room_row["covered_seq"]) if room_row and isinstance(room_row.get("covered_seq"), int) else None
        )
        self.report_handles: list[str] = []

    @property
    def sid(self) -> str:
        return str(self.s["id"])

    def subtree_cost(self) -> float:
        return sum(c.subtree_cost() + _cost(c.s) for c in self.children)

    def count(self) -> int:
        return 1 + sum(c.count() for c in self.children)

    def running(self, states: Mapping[str, str]) -> int:
        return int(_reading(self.sid, states) == "running") + sum(c.running(states) for c in self.children)

    def unknown(self, states: Mapping[str, str]) -> int:
        return int(_reading(self.sid, states) == UNKNOWN) + sum(c.unknown(states) for c in self.children)

    def last(self) -> int:
        return max([_t(self.s, "updated")] + [c.last() for c in self.children])


class Program:
    """One program projected strictly from Room.program, Room.seat, Room.reports, and Room.session."""

    def __init__(self, core: str) -> None:
        self.core = core
        self.name = f"[ap:{core}]"
        self.lifecycle: str | None = None
        self.sealed: bool = False
        self.sealed_at: float | None = None
        self.shows: str | None = None
        self.lead: str | None = None
        self.conductor: dict[str, Any] | None = None
        self.conductors: dict[int, Node] = {}
        self.orphans: list[Node] = []
        self.reports: list[dict[str, Any]] = []
        self.read_error: str = ""

    @property
    def handle(self) -> str:
        return f"[ap:{self.core}]"

    def nodes(self) -> list[Node]:
        return [self.conductors[n] for n in sorted(self.conductors)] + self.orphans

    def count(self) -> int:
        return sum(n.count() for n in self.nodes())

    def cost(self) -> float:
        return sum(_cost(n.s) + n.subtree_cost() for n in self.nodes())

    def running(self, states: Mapping[str, str]) -> int:
        return sum(n.running(states) for n in self.nodes())

    def unknown(self, states: Mapping[str, str]) -> int:
        return sum(n.unknown(states) for n in self.nodes())

    def last(self) -> int:
        return max([n.last() for n in self.nodes()] or [0])


def _kind_from_room(room_row: Mapping[str, Any]) -> str:
    role = room_row.get("role")
    if isinstance(role, str) and role in KIND_EMOJI:
        return role
    if isinstance(role, str) and role == "quick-worker":
        return "worker"
    if isinstance(role, str) and role == "quick-helper":
        return "helper"
    if room_row.get("seat"):
        return "seat"
    return "session"


# @beacon[
#   id=oc_sessions@lay_out,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Lay out one program's session tree strictly from Room.session rows (program, role, parent, seat, seat_number, holds_seat, shows, socket) plus OpenCode native parentID for unrowed children only, with zero reads of OpenCode metadata or agent fields.,
# ]
def lay_out(
    p: Program,
    members: Sequence[dict[str, Any]],
    room_rows: Mapping[str, Mapping[str, Any]],
    linked: Mapping[str, dict[str, Any]] | None = None,
) -> None:
    """Populate `p.conductors` and `p.orphans` strictly from `room_rows` and OpenCode native `parentID`."""
    mine = {str(s["id"]): s for s in members}
    all_linked: dict[str, dict[str, Any]] = {**(linked or {}), **mine}
    ordered = sorted(mine.values(), key=lambda s: (_t(s, "created"), str(s["id"])))
    nodes: dict[str, Node] = {}
    program_seat = f"program:{p.handle}"

    def _next_conductor_slot() -> int:
        slot = 1
        while slot in p.conductors:
            slot += 1
        return slot

    # 1. Conductors identified strictly by Room role=='conductor' or seat=='program:[ap:CORE]'.
    for s in ordered:
        sid = str(s["id"])
        row = room_rows.get(sid)
        if row is None:
            continue
        if row.get("role") == "conductor" or row.get("seat") == program_seat:
            seat_num = row.get("seat_number")
            slot = int(seat_num) if isinstance(seat_num, int) and seat_num > 0 and seat_num not in p.conductors else _next_conductor_slot()
            node = Node(s, "conductor", room_row=row)
            nodes[sid] = p.conductors[slot] = node

    # 2. Rowed non-conductor members: attach by Room.parent first, then native parentID, else orphan.
    rowed_remaining = [s for s in ordered if str(s["id"]) not in nodes and str(s["id"]) in room_rows]
    grew = True
    while grew:
        grew = False
        for s in rowed_remaining:
            sid = str(s["id"])
            if sid in nodes:
                continue
            row = room_rows[sid]
            parent_sid = row.get("parent") if isinstance(row.get("parent"), str) and row.get("parent") else None
            native_parent = s.get("parentID") if isinstance(s.get("parentID"), str) and s.get("parentID") else None
            host = nodes.get(parent_sid or "") or nodes.get(native_parent or "")
            if host is not None:
                node = Node(s, _kind_from_room(row), room_row=row)
                nodes[sid] = node
                host.children.append(node)
                grew = True

    for s in rowed_remaining:
        sid = str(s["id"])
        if sid in nodes:
            continue
        row = room_rows[sid]
        node = Node(s, _kind_from_room(row), room_row=row)
        nodes[sid] = node
        p.orphans.append(node)

    # 3. Unrowed OpenCode child sessions: attach along native parentID chain only (no role/socket copied).
    def _nearest_placed_parent(s: Mapping[str, Any]) -> Node | None:
        seen: set[str] = {str(s["id"])}
        cur: Mapping[str, Any] | None = s
        while cur is not None:
            pid = cur.get("parentID")
            if not isinstance(pid, str) or not pid or pid in seen:
                return None
            seen.add(pid)
            if pid in nodes:
                return nodes[pid]
            cur = all_linked.get(pid)
        return None

    unrowed = [s for s in ordered if str(s["id"]) not in nodes]
    grew = True
    while grew:
        grew = False
        for s in unrowed:
            sid = str(s["id"])
            if sid in nodes:
                continue
            direct_pid = s.get("parentID")
            host = nodes.get(direct_pid) if isinstance(direct_pid, str) else None
            if host is None:
                host = _nearest_placed_parent(s)
            if host is not None:
                node = Node(s, "worker", room_row=None)
                nodes[sid] = node
                host.children.append(node)
                grew = True

    for s in unrowed:
        sid = str(s["id"])
        if sid in nodes:
            continue
        node = Node(s, "session", room_row=None)
        nodes[sid] = node
        p.orphans.append(node)

    for node in nodes.values():
        node.children.sort(key=lambda c: (_t(c.s, "created"), c.sid))


def _native_parent_chain(sid: str, by_id: Mapping[str, Mapping[str, Any]]) -> list[str]:
    """Nearest-first native parentID chain for one OpenCode session (cycle-guarded)."""
    chain: list[str] = []
    seen: set[str] = set()
    cur: str | None = sid
    while cur and cur not in seen:
        seen.add(cur)
        chain.append(cur)
        entry = by_id.get(cur)
        pid = entry.get("parentID") if isinstance(entry, Mapping) else None
        cur = pid if isinstance(pid, str) and pid else None
    return chain


def _paginate_room_programs(room: Any, *, live: bool = True) -> dict[str, dict[str, Any]]:
    """Page open program rows via Room.programs(lifecycle="open"); fail closed on error."""
    out: dict[str, dict[str, Any]] = {}
    cursor: str | None = None
    seen_cursors: set[str] = set()
    while True:
        kwargs: dict[str, Any] = {"lifecycle": "open", "limit": 100, "live": live}
        if cursor is not None:
            kwargs["cursor"] = cursor
        ans = room.programs(**kwargs)
        if not isinstance(ans, dict) or ans.get("ok") is not True:
            code = ans.get("code") if isinstance(ans, dict) else "unreadable"
            err = ans.get("error") if isinstance(ans, dict) else repr(ans)
            raise SessionsReadError(f"Room.programs failed ({code}): {err}")
        for row in ans.get("items") or ():
            if isinstance(row, dict) and isinstance(row.get("id"), str):
                out[row["id"]] = row
        if not ans.get("has_more"):
            break
        nxt = ans.get("next_cursor")
        if not isinstance(nxt, str) or not nxt or nxt in seen_cursors:
            raise SessionsReadError("Room.programs pagination cursor did not advance")
        seen_cursors.add(nxt)
        cursor = nxt
    return out


def _display_dict_for_room_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Synthetic display dict for an open Room session absent from OpenCode's live list."""
    started_ms = int(float(row["started_at"]) * 1000) if row.get("started_at") is not None else 0
    updated_raw = row.get("stopped_at") if row.get("stopped_at") is not None else row.get("started_at")
    updated_ms = int(float(updated_raw) * 1000) if updated_raw is not None else started_ms
    return {
        "id": str(row["id"]),
        "title": str(row.get("label") or row.get("role") or row["id"]),
        "model": row.get("model"),
        "time": {"created": started_ms, "updated": updated_ms},
        "cost": 0.0,
    }


def _attach_recorded_reports(p: Program) -> None:
    """Attach recorded Room.reports handles to nodes strictly by recorded socket/target link."""
    by_target: dict[str, list[str]] = {}
    for rep in p.reports:
        rap = rep.get("report_ap")
        if not isinstance(rap, str) or not rap:
            continue
        for link in rep.get("links") or ():
            if isinstance(link, Mapping) and isinstance(link.get("target_ap"), str):
                by_target.setdefault(link["target_ap"], []).append(rap)
    for top in p.nodes():
        for node in _postorder(top):
            if node.socket and node.socket in by_target:
                node.report_handles = list(dict.fromkeys(by_target[node.socket]))


def load_programs_from_room(
    room: Any,
    sessions: Sequence[Mapping[str, Any]],
    only_programs: Sequence[str] | None = None,
    *,
    live: bool = True,
) -> tuple[list[Program], list[dict[str, Any]], dict[str, str], dict[str, dict[str, Any]]]:
    """Group OpenCode sessions and open Room sessions strictly via PK Room.session, Room.session_chain,
    Room.running_sessions(program=handle), Room.program, Room.seat, Room.programs(lifecycle="open"), and
    Room.reports. Explicit only_programs define the population without reading the general program inventory."""
    wants = list(dict.fromkeys(canonical_program(x) for x in (only_programs or ())))
    by_id: dict[str, dict[str, Any]] = {str(s["id"]): dict(s) for s in sessions if isinstance(s, Mapping) and s.get("id")}

    room_rows: dict[str, dict[str, Any]] = {}
    states: dict[str, str] = {}
    grouped: dict[str, list[str]] = {}

    # 1. Group every OpenCode session strictly by PK Room.session(sid) or Room.session_chain(chain).
    for sid in by_id:
        ans = room.session(sid, live=live)
        if not isinstance(ans, dict):
            raise SessionsReadError(f"Room.session({sid!r}) returned malformed reply")
        if ans.get("ok") is True:
            row = ans.get("data")
            if not isinstance(row, dict):
                raise SessionsReadError(f"Room.session({sid!r}) returned malformed data")
            room_rows[sid] = row
            states[sid] = str(row.get("shows") or UNKNOWN)
            prog = row.get("program")
            if isinstance(prog, str) and prog:
                grouped.setdefault(prog, []).append(sid)
        elif ans.get("code") == "not_found":
            states[sid] = UNKNOWN
            chain = _native_parent_chain(sid, by_id)
            if len(chain) > 1:
                ch = room.session_chain(chain)
                if not isinstance(ch, dict) or ch.get("ok") is not True:
                    code = ch.get("code") if isinstance(ch, dict) else "unreadable"
                    err = ch.get("error") if isinstance(ch, dict) else repr(ch)
                    raise SessionsReadError(f"Room.session_chain({sid!r}) failed ({code}): {err}")
                cdata = ch.get("data") or {}
                if cdata.get("found") and isinstance(cdata.get("program"), str) and cdata["program"]:
                    grouped.setdefault(cdata["program"], []).append(sid)
        else:
            raise SessionsReadError(f"Room.session({sid!r}) failed ({ans.get('code')}): {ans.get('error')}")

    # 2. Select program handles: explicit handles define the population; otherwise use the open inventory
    #    and union already known native-group handles.
    if wants:
        handles = wants
    else:
        prog_index = _paginate_room_programs(room, live=live)
        open_handles = [pid for pid, row in prog_index.items() if row.get("lifecycle") == "open"]
        handles = list(dict.fromkeys([*open_handles, *grouped.keys()]))

    programs: list[Program] = []
    placed_sids: set[str] = set()

    for handle in handles:
        core = ap_core(handle)
        if core is None:
            raise SessionsReadError(f"invalid canonical program handle from Room: {handle!r}")
        p = Program(core)

        p_ans = room.program(handle, live=live)
        if not isinstance(p_ans, dict):
            raise SessionsReadError(f"Room.program({handle!r}) returned malformed reply")
        if p_ans.get("ok") is True:
            pdata = p_ans.get("data") or {}
            p.name = str(pdata.get("title") or handle)
            p.lifecycle = pdata.get("lifecycle") if isinstance(pdata.get("lifecycle"), str) else None
            p.sealed = p.lifecycle == "sealed"
            p.sealed_at = float(pdata["sealed_at"]) if pdata.get("sealed_at") is not None else None
            p.shows = str(pdata["shows"]) if isinstance(pdata.get("shows"), str) else None
            p.lead = str(pdata["lead"]) if isinstance(pdata.get("lead"), str) else None
        elif p_ans.get("code") == "not_found":
            p.shows = "not recorded"
        else:
            raise SessionsReadError(f"Room.program({handle!r}) failed ({p_ans.get('code')}): {p_ans.get('error')}")

        seat_ans = room.seat(f"program:{handle}")
        if not isinstance(seat_ans, dict) or seat_ans.get("ok") is not True:
            code = seat_ans.get("code") if isinstance(seat_ans, dict) else "unreadable"
            err = seat_ans.get("error") if isinstance(seat_ans, dict) else repr(seat_ans)
            raise SessionsReadError(f"Room.seat('program:{handle}') failed ({code}): {err}")
        sdata = seat_ans.get("data") or {}
        if sdata.get("status") == "held" and sdata.get("holder"):
            p.conductor = {
                "session": sdata["holder"],
                "number": sdata.get("seat_number"),
            }

        open_ans = room.running_sessions(program=handle, live=live)
        if not isinstance(open_ans, dict) or open_ans.get("ok") is not True:
            code = open_ans.get("code") if isinstance(open_ans, dict) else "unreadable"
            err = open_ans.get("error") if isinstance(open_ans, dict) else repr(open_ans)
            raise SessionsReadError(f"Room.running_sessions({handle!r}) failed ({code}): {err}")

        member_ids: list[str] = list(grouped.get(handle, ()))
        for item in open_ans.get("items") or ():
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                continue
            osid = item["id"]
            room_rows[osid] = item
            states[osid] = str(item.get("shows") or UNKNOWN)
            if osid not in member_ids:
                member_ids.append(osid)

        rep_ans = room.reports(home_program=handle, include_also=True, limit=100)
        if isinstance(rep_ans, dict) and rep_ans.get("ok") is True and not rep_ans.get("error"):
            p.reports = [r for r in (rep_ans.get("items") or ()) if isinstance(r, dict)]
        else:
            code = rep_ans.get("code") if isinstance(rep_ans, dict) else "unreadable"
            err = rep_ans.get("error") if isinstance(rep_ans, dict) else repr(rep_ans)
            raise SessionsReadError(f"Room.reports({handle!r}) failed ({code}): {err}")

        member_dicts = [
            by_id[mid] if mid in by_id else _display_dict_for_room_row(room_rows[mid])
            for mid in member_ids
        ]
        lay_out(p, member_dicts, room_rows, by_id)
        _attach_recorded_reports(p)
        for top in p.nodes():
            for n in _postorder(top):
                placed_sids.add(n.sid)
        if p.nodes() or handle in wants:
            programs.append(p)

    unattributed = [] if wants else [s for sid, s in by_id.items() if sid not in placed_sids]
    programs.sort(key=lambda prog: (-prog.running(states), -prog.last(), prog.core))
    return programs, unattributed, states, room_rows


# ----------------------------------------------------------------------------- rendering


def _postorder(node: Node) -> list[Node]:
    out: list[Node] = []
    for c in node.children:
        out.extend(_postorder(c))
    return out + [node]


def _all_nodes(p: Program) -> list[Node]:
    return [n for top in p.nodes() for n in _postorder(top)]


def _workers_of(node: Node) -> list[Node]:
    out: list[Node] = []
    for c in node.children:
        out.append(c)
        out.extend(_workers_of(c))
    return sorted(out, key=lambda n: (_t(n.s, "created"), n.sid))


def seal_date_txt(p: Program) -> str:
    """Format Room.program.sealed_at, or 'date not recorded' when absent (never last activity)."""
    if p.sealed_at is None:
        return "date not recorded"
    dt = datetime.fromtimestamp(p.sealed_at, tz=timezone.utc)
    return f"{dt:%Y-%m-%d} ({ago(p.sealed_at * 1000.0)})"


def current(p: Program, short: bool = False) -> str:
    """Display the current Room.seat holder for this program."""
    if p.conductor and p.conductor.get("session"):
        num = p.conductor.get("number")
        tag = f"-{int(num):03d}" if isinstance(num, int) and num > 0 else str(p.conductor["session"])[:12]
        return tag if short else f"current {tag}"
    return "no holder" if short else "no current Conductor"


def session_line(node: Node, states: Mapping[str, str]) -> str:
    s = node.s
    st_txt = _state_txt(_reading(node.sid, states))
    if node.kind == "conductor":
        sub = node.subtree_cost()
        below = f" (+${sub:.2f} below, {node.count() - 1} sessions)" if node.children else ""
        return (
            f"{KIND_EMOJI['conductor']} -??? · conductor · {st_txt} · {ago(_t(s, 'updated'))} · "
            f"{_usd(_cost(s))}{below} · {node.sid[:12]}"
        )
    return (
        f"{KIND_EMOJI.get(node.kind, '•')} {_clean_title(str(s.get('title') or ''))} · {node.kind} · "
        f"{st_txt} · {ago(_t(s, 'updated'))} · {_usd(_cost(s))} · {node.sid[:12]}"
    )


def conductor_label(p: Program, n: int, node: Node, states: Mapping[str, str]) -> str:
    del p
    return session_line(node, states).replace("-???", f"-{n:03d}", 1)


def session_note(node: Node) -> str:
    s = node.s
    bits = [
        f"sid `{node.sid}`",
        f"model `{_model(s)}`",
        f"shows `{node.shows or UNKNOWN}`",
        f"socket `{node.socket or 'not recorded'}`",
    ]
    if node.stop_kind is not None:
        bits.append(f"stop_kind `{node.stop_kind}`")
    if node.covered_seq is not None:
        bits.append(f"covered_seq `{node.covered_seq}`")
    if node.report_handles:
        bits.append("reports " + ", ".join(node.report_handles))
    else:
        bits.append("reports `not recorded`")
    if s.get("parentID"):
        bits.append(f"parentID `{s['parentID']}`")
    return " · ".join(bits) + f"\n\nRead it: `oc.sh peek --sid {node.sid[:14]} --index`"


def program_row(p: Program, states: Mapping[str, str]) -> str:
    b, u = p.running(states), p.unknown(states)
    dot = "🟢" if b else ("🔒" if p.sealed else ("❔" if u else "⚪"))
    state = " · ".join(x for x in (f"{b} running" if b else "", f"{u} not known" if u else "") if x) or (p.shows or "idle")
    sealed = f" · sealed {seal_date_txt(p)}" if p.sealed else ""
    rep_txt = f" · {len(p.reports)} report(s)" if p.reports else " · reports not recorded"
    return (
        f"{dot} {p.name} [ap:{p.core}] · {current(p)} · {p.count()} sessions · {state} · "
        f"last {ago(p.last())} · ${_cost_sum(p):.2f}{sealed}{rep_txt}"
    )


def _cost_sum(p: Program) -> float:
    return p.cost()


def _row(w: Node, states: Mapping[str, str]) -> str:
    s = w.s
    st = _state_txt(_reading(w.sid, states))
    ind = "↳ " if w.kind == "helper" else ""
    return (
        f"{ind}{KIND_EMOJI.get(w.kind, '•')} {_clean_title(str(s.get('title') or ''))} · {w.kind} · "
        f"{st} · {ago(_t(s, 'updated'))} · {_usd(_cost(s))}"
    )


def workers_note(p: Program, title: str, ws: list[Node], states: Mapping[str, str]) -> tuple[str, list[str]]:
    del p
    toc = [
        f"# {title}",
        "",
        "| # | session | kind | status | socket | report | last | cost |",
        "|---:|---|---|---|---|---|---|---:|",
    ]
    console: list[str] = []
    for idx, w in enumerate(ws, start=1):
        st = _state_txt(_reading(w.sid, states))
        name = _clean_title(str(w.s.get("title") or "")).replace("|", "/")
        sock = w.socket or "not recorded"
        rep = ", ".join(w.report_handles) if w.report_handles else "not recorded"
        toc.append(
            f"| {idx} | {name} | {KIND_EMOJI.get(w.kind, '•')} {w.kind} | {st} | "
            f"{sock} | {rep} | {ago(_t(w.s, 'updated'))} | {_usd(_cost(w.s))} |"
        )
        console.append(f"{idx:>3} {_row(w, states)} · socket {sock} · report {rep}")
    return "\n".join(toc) + "\n", console


def to_tree(p: Program, states: Mapping[str, str]) -> dict[str, Any]:
    kids: list[dict[str, Any]] = []
    for n in sorted(p.conductors):
        c = p.conductors[n]
        ws = _workers_of(c)
        cnode: dict[str, Any] = {"name": conductor_label(p, n, c, states), "note": session_note(c)}
        if ws:
            cost = sum(_cost(w.s) for w in ws)
            title = f"🧾 Workers & seats · -{n:03d} · {len(ws)} sessions · ${cost:.2f}"
            note, console = workers_note(p, title, ws, states)
            cnode["children"] = [{"name": title, "note": note, "_console": console}]
        kids.append(cnode)
    if p.orphans:
        title = f"❓ Not tied to a conductor session · {len(p.orphans)} session(s)"
        note, console = workers_note(p, title, sorted(p.orphans, key=lambda o: (_t(o.s, "created"), o.sid)), states)
        kids.append({"name": title, "note": note, "_console": console})
    return {"name": program_row(p, states), "children": kids}


def split_sealed(sealed: list[Program], keep: int) -> tuple[list[Program], list[Program]]:
    ordered = sorted(sealed, key=lambda p: -(p.sealed_at if p.sealed_at is not None else -1.0))
    k = max(0, keep)
    return ordered[:k], ordered[k:]


def pick_sealed(
    sealed: list[Program],
    keep: int,
    show: set[str] | frozenset[str] = frozenset(),
) -> tuple[list[Program], list[Program]]:
    shown, collapsed = split_sealed(sealed, keep)
    extra = [p for p in collapsed if p.core in show]
    return shown + extra, [p for p in collapsed if p not in extra]


def pick_live(
    live: list[Program],
    keep: int,
    show: set[str] | frozenset[str] = frozenset(),
    states: Mapping[str, str] | None = None,
) -> tuple[list[Program], list[Program]]:
    if keep <= 0:
        return list(live), []
    st = states or {}
    shown = [p for i, p in enumerate(live) if i < keep or p.core in show or p.running(st)]
    return shown, [p for p in live if p not in shown]


def sealed_tree(sealed: list[Program], shown: int = 0) -> dict[str, Any] | None:
    if not sealed:
        return None
    table = [
        "| program | sealed | conductor sessions | sessions | cost | last activity |",
        "|---|---|---|---:|---:|---|",
    ]
    for p in sealed:
        convs = " · ".join(f"-{n:03d} `{p.conductors[n].sid[:12]}`" for n in sorted(p.conductors)) or "—"
        table.append(
            f"| {p.name} [ap:{p.core}] | {seal_date_txt(p)} | {convs} | {p.count()} | "
            f"${p.cost():.2f} | {ago(p.last())} |"
        )
    total = sum(p.count() for p in sealed)
    cost = sum(p.cost() for p in sealed)
    convs_total = sum(len(p.conductors) for p in sealed)
    table.append(f"| **Total · {len(sealed)} programs** | | **{convs_total}** | **{total}** | **${cost:.2f}** | |")
    above = f"The {shown} most recently sealed are shown in full above. " if shown else ""
    note = "Older sealed programs.\n\n" + above + "\n\n" + "\n".join(table)
    return {
        "name": f"🔒 Older sealed programs · {len(sealed)} · {total} sessions · ${cost:.2f}",
        "note": note,
        "_console": [
            f"   {p.name} [ap:{p.core}] · sealed {seal_date_txt(p)} · {p.count()} sessions · ${p.cost():.2f}"
            for p in sealed
        ],
    }


def live_tree(live: list[Program], shown: int = 0) -> dict[str, Any] | None:
    if not live:
        return None
    table = [
        "| program | current | conductor sessions | sessions | cost | last activity |",
        "|---|---|---|---:|---:|---|",
    ]
    for p in live:
        convs = " · ".join(f"-{n:03d} `{p.conductors[n].sid[:12]}`" for n in sorted(p.conductors)) or "—"
        table.append(
            f"| {p.name} [ap:{p.core}] | {current(p, short=True)} | {convs} | {p.count()} | "
            f"${p.cost():.2f} | {ago(p.last())} |"
        )
    total = sum(p.count() for p in live)
    cost = sum(p.cost() for p in live)
    table.append(f"| **Total · {len(live)} programs** | | | **{total}** | **${cost:.2f}** | |")
    note = f"Open programs not among the {shown} shown in full above.\n\n" + "\n".join(table)
    return {
        "name": f"⏸️ Older open programs · {len(live)} · {total} sessions · ${cost:.2f}",
        "note": note,
        "_console": [
            f"   {p.name} [ap:{p.core}] · last {ago(p.last())} · {p.count()} sessions · ${p.cost():.2f}"
            for p in live
        ],
    }


def unattributed_tree(
    rest: list[dict[str, Any]],
    states: Mapping[str, str],
    show_sids: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any] | None:
    if not rest:
        return None
    counts = Counter(_prefix_key(str(s.get("title") or "")) for s in rest)
    newest: dict[str, int] = {}
    for s in rest:
        k = _prefix_key(str(s.get("title") or ""))
        newest[k] = max(newest.get(k, 0), _t(s, "updated"))
    table = ["| sessions | name starts with | last activity |", "|---:|---|---|"]
    for k, c in counts.most_common():
        table.append(f"| {c} | `{k}` | {ago(newest[k])} |")
    now_ms = time.time() * 1000.0
    listed = [
        s
        for s in rest
        if _reading(str(s["id"]), states) == "running" or (now_ms - _t(s, "updated")) < RECENT_UNATTRIBUTED_S * 1000
    ]
    listed = sorted(listed, key=lambda s: _t(s, "updated"), reverse=True)[:MAX_UNATTRIBUTED_LISTED]
    listed += [s for s in rest if s["id"] in show_sids and s not in listed]
    recent = [f"- {_row(Node(s, 'session'), states)} · `{s['id']}`" for s in listed]
    note = (
        "Sessions with no Room program row.\n\n"
        + "\n".join(table)
        + (f"\n\n## Recent or named by --show\n\n" + "\n".join(recent) if recent else "")
    )
    return {
        "name": f"❔ Unattributed · {len(rest)} sessions · {len(counts)} name groups",
        "note": note,
        "_console": [f"   {c:>3} × {k}" for k, c in counts.most_common()],
    }


def forest(
    progs: list[Program],
    rest: list[dict[str, Any]],
    states: Mapping[str, str],
    sealed_detail: bool,
    recent_sealed: int = 3,
    show: set[str] | frozenset[str] = frozenset(),
    show_sids: set[str] | frozenset[str] = frozenset(),
    recent_live: int = 0,
) -> list[dict[str, Any]]:
    live = [p for p in progs if not p.sealed]
    live_shown, live_collapsed = pick_live(live, recent_live, show, states)
    sealed = [p for p in progs if p.sealed]
    shown, collapsed = pick_sealed(sealed, len(sealed) if sealed_detail else recent_sealed, show)
    out = [to_tree(p, states) for p in live_shown]
    if (lt := live_tree(live_collapsed, len(live_shown))):
        out.append(lt)
    out += [to_tree(p, states) for p in shown]
    if (st := sealed_tree(collapsed, len(shown))):
        out.append(st)
    if (ut := unattributed_tree(rest, states, show_sids)):
        out.append(ut)
    return out


def resolve_handles(
    handles: Sequence[str],
    progs: Sequence[Program],
    rest: Sequence[Mapping[str, Any]],
) -> tuple[set[str], set[str], list[str]]:
    cores: set[str] = set()
    sids: set[str] = set()
    bad: list[str] = []
    for h in handles:
        core = ap_core(h) or (h.upper() if re.fullmatch(r"[A-Za-z0-9]{6}", h) else None)
        if core:
            if any(p.core == core for p in progs):
                cores.add(core)
            else:
                bad.append(h)
            continue
        hits = {p.core for p in progs for n in _all_nodes(p) if n.sid == h} if h else set()
        rhits = {str(s["id"]) for s in rest if s.get("id") == h} if h else set()
        if not (hits or rhits):
            bad.append(h)
        cores |= hits
        sids |= rhits
    return cores, sids, bad


def etchable(d: Mapping[str, Any]) -> dict[str, Any]:
    """Strip console-only keys before node.etch."""
    out: dict[str, Any] = {k: v for k, v in d.items() if k in ("name", "note")}
    if d.get("children"):
        out["children"] = [etchable(c) for c in d["children"]]
    return out


def total_tracked(progs: Sequence[Program], rest: Sequence[Mapping[str, Any]]) -> float:
    return sum(p.cost() for p in progs) + sum(_cost(s) for s in rest)


def running_summary(states: Mapping[str, str]) -> str:
    running = sum(1 for v in states.values() if v == "running")
    unknown = sum(1 for v in states.values() if v == UNKNOWN)
    return f"{running} running" + (f" · {unknown} not known" if unknown else "")


def print_text(
    trees: Sequence[Mapping[str, Any]],
    total: int,
    n_programs: int,
    states: Mapping[str, str],
    cost: float | None = None,
) -> None:
    def walk(d: Mapping[str, Any], depth: int) -> None:
        print("   " * depth + str(d["name"]))
        for line in d.get("_console", ()):
            print("   " * (depth + 1) + str(line))
        for c in d.get("children", ()):
            walk(c, depth + 1)

    print(
        f"{total} sessions · {n_programs} program(s) · {running_summary(states)}"
        + (f" · ${cost:,.2f} total tracked" if cost is not None else "")
    )
    print("=" * 100)
    for t in trees:
        walk(t, 0)
        print()


# ----------------------------------------------------------------------------- git worktrees (read-only)


def _git(
    cwd: str,
    *args: str,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> subprocess.CompletedProcess[str]:
    """Run one read-only git command with zero local wait cap; raise GitCommandError on OS failure."""
    cmd = ["git", "--no-optional-locks", "-C", cwd, *args]
    try:
        return runner(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
        )
    except OSError as error:
        raise GitCommandError(f"git {' '.join(args)} failed in {cwd}: {error}") from error


def parse_worktree_list(text: str) -> list[dict[str, Any]]:
    """Parse `git worktree list --porcelain` into one dict per checkout."""
    out: list[dict[str, Any]] = []
    for block in text.strip().split("\n\n"):
        d: dict[str, Any] = {}
        for line in block.splitlines():
            key, _, val = line.partition(" ")
            d[key] = val
        if "worktree" in d:
            branch = d.get("branch")
            d["branch"] = branch.removeprefix("refs/heads/") if isinstance(branch, str) and branch else None
            out.append(d)
    return out


def landed_state(
    primary: str,
    head: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, bool]:
    """Determine whether `head` is in `main` via ancestry or `git cherry`; fail loudly on git error."""
    r = _git(primary, "merge-base", "--is-ancestor", head, WORKTREE_MAIN, runner=runner)
    if r.returncode == 0:
        return "in main", True
    if r.returncode != 1:
        detail = (r.stderr or r.stdout or "").strip() or f"exit {r.returncode}"
        raise GitCommandError(f"git merge-base failed in {primary}: {detail}")
    c = _git(primary, "cherry", WORKTREE_MAIN, head, runner=runner)
    if c.returncode != 0:
        detail = (c.stderr or c.stdout or "").strip() or f"exit {c.returncode}"
        raise GitCommandError(f"git cherry failed in {primary}: {detail}")
    marks = [ln[:1] for ln in c.stdout.splitlines() if ln.strip()]
    unique = marks.count("+")
    if not unique and marks:
        return f"in main by patch ({len(marks)} rebased commit(s))", True
    return f"not in main: {unique} unique commit(s)", False


def dirty_state(
    path: str,
    *,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> tuple[str, bool]:
    """Inspect working-tree cleanliness via `git status --porcelain=v1`; fail loudly on git error."""
    if not Path(path).is_dir():
        return "missing on disk", False
    r = _git(path, "status", "--porcelain=v1", runner=runner)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip() or f"exit {r.returncode}"
        raise GitCommandError(f"git status failed in {path}: {detail}")
    lines = [ln for ln in r.stdout.splitlines() if ln.strip()]
    untracked = sum(1 for ln in lines if ln.startswith("??"))
    tracked = len(lines) - untracked
    if not lines:
        return "clean", True
    parts = [
        f"{tracked} modified" if tracked else "",
        f"{untracked} untracked path(s)" if untracked else "",
    ]
    return " + ".join(p for p in parts if p), False


def _format_recorded_owner(dev_root: Mapping[str, Any] | None) -> str:
    """Format ownership strictly from a recorded dev_roots row, else 'not recorded'."""
    if not isinstance(dev_root, Mapping):
        return "not recorded"
    bits = []
    if dev_root.get("program"):
        bits.append(str(dev_root["program"]))
    if dev_root.get("created_by"):
        bits.append(f"by {dev_root['created_by']}")
    if dev_root.get("session_id"):
        bits.append(f"session `{dev_root['session_id']}`")
    return " · ".join(bits) if bits else "not recorded"


# @beacon[
#   id=oc_sessions@worktree_rows,
#   slice_labels=opc-basic,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Advisory git-worktree inventory over WORKTREE_REPOS: runs read-only git commands with zero local wait cap and loud GitCommandError propagation, and reads ownership strictly from Room.dev_roots(root_path=..., state='active') or injected dev_roots rows (showing 'not recorded' when absent, failing closed on Room errors, zero CWD guessing).,
# ]
def worktree_rows(
    repos: Sequence[str] = WORKTREE_REPOS,
    root: str = REPOS_ROOT,
    *,
    dev_roots: Mapping[str, Mapping[str, Any]] | None = None,
    room: Any = None,
    runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> list[dict[str, Any]]:
    """Return one advisory row per linked worktree across `repos`; raises GitCommandError on git failure."""
    jobs: list[tuple[str, str, dict[str, Any]]] = []
    for name in repos:
        primary = f"{root}/{name}"
        r = _git(primary, "worktree", "list", "--porcelain", runner=runner)
        if r.returncode != 0:
            detail = (r.stderr or r.stdout or "").strip() or f"exit {r.returncode}"
            raise GitCommandError(f"{name}: git worktree list failed: {detail}")
        jobs.extend((name, primary, w) for w in parse_worktree_list(r.stdout)[1:])

    owners_map: dict[str, Mapping[str, Any]] = {}
    if dev_roots is not None:
        for raw_key, row in dev_roots.items():
            owners_map[str(raw_key)] = row
            owners_map[os.path.realpath(str(raw_key))] = row
    elif room is not None and jobs:
        for _name, _primary, w in jobs:
            wt_path = str(w["worktree"])
            canon = os.path.realpath(wt_path)
            if canon in owners_map:
                continue
            ans = room.dev_roots(root_path=canon, state="active")
            if not isinstance(ans, dict) or ans.get("ok") is not True or ans.get("error"):
                err = ans.get("error") if isinstance(ans, dict) else ans
                code = ans.get("code") if isinstance(ans, dict) else "room_unavailable"
                raise SessionsReadError(f"Room.dev_roots({canon!r}) failed ({code}): {err}")
            items = ans.get("items") or ()
            if items:
                owners_map[canon] = items[0]
                owners_map[wt_path] = items[0]

    def one(job: tuple[str, str, dict[str, Any]]) -> dict[str, Any]:
        name, primary, w = job
        path = str(w["worktree"])
        canon = os.path.realpath(path)
        head = str(w.get("HEAD") or "")
        landed, in_main = landed_state(primary, head, runner=runner) if head else ("? (no HEAD)", False)
        if "prunable" in w:
            dirty, clean = "prunable: no checkout (`git worktree prune` clears the record)", False
        else:
            dirty, clean = dirty_state(path, runner=runner)
        removable = in_main and clean
        owner_row = owners_map.get(canon) or owners_map.get(path)
        return {
            "repo": name,
            "primary": primary,
            "path": path,
            "branch": w["branch"] or f"detached {head[:8]}",
            "head": head[:8],
            "landed": landed,
            "in_main": in_main,
            "dirty": dirty,
            "clean": clean,
            "locked": "locked" in w,
            "owner": _format_recorded_owner(owner_row),
            "command": f'git -C "{primary}" worktree remove "{path}"' if removable else None,
        }

    if not jobs:
        return []
    with ThreadPoolExecutor(max_workers=min(8, len(jobs))) as pool:
        return list(pool.map(one, jobs))


def worktrees_tree(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
    if not rows:
        return None
    n_rm = sum(1 for w in rows if w.get("command"))
    table = ["| repo | worktree | branch · HEAD | in main? | state | owner |", "|---|---|---|---|---|---|"]
    for w in rows:
        table.append(
            f"| {w['repo']} | `{w['path']}` | `{w['branch']}` · `{w['head']}` | {w['landed']} | "
            f"{w['dirty']}{' · 🔒 locked' if w['locked'] else ''} | {w['owner']} |"
        )
    cmds = [str(w["command"]) for w in rows if w.get("command")]
    note = (
        "**Advisory: shown here, never removed by this script.**\n\n"
        + "\n".join(table)
        + ("\n\n## Landed and clean: removal command\n\n```bash\n" + "\n".join(cmds) + "\n```" if cmds else "")
    )
    console = []
    for w in rows:
        console.append(
            f"   {w['repo']} · {str(w['path']).rsplit('/', 1)[-1]} · {w['branch']} · {w['landed']} · "
            f"{w['dirty']} · owner {w['owner']}"
        )
        if w.get("command"):
            console.append(f"      $ {w['command']}")
    return {
        "name": f"🌳 Git worktrees · {len(rows)} linked · {n_rm} landed and clean",
        "note": note,
        "_console": console,
    }


# ----------------------------------------------------------------------------- Dock snapshot writes (etch-only, Store module snapshots)

_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


class _SnapshotCursor:
    """Minimal read-only cursor adapting ReadSnapshot.read for check_caller."""

    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchone(self) -> Any:
        return self._rows[0] if self._rows else None


class _SnapshotTx:
    """Minimal read-only Tx adapter over Store.read_snapshot() for check_caller."""

    def __init__(self, snap: Any) -> None:
        self._snap = snap

    def execute(self, sql: str, args: Sequence[Any] = ()) -> _SnapshotCursor:
        return _SnapshotCursor(list(self._snap.read(sql, args)))


def _utc_iso(now_fn: Callable[[], datetime] | None = None) -> str:
    dt = datetime.now(timezone.utc) if now_fn is None else now_fn()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _canonical_scope_key(
    mode: str,
    *,
    scope_key: str | None = None,
    programs: Sequence[str] | None = None,
) -> str:
    if mode in ("program", "shelves"):
        return ""
    if mode != "scoped":
        raise ValueError(f"unsupported snapshot mode: {mode!r}")
    if programs:
        return ",".join(sorted({canonical_program(p) for p in programs}))
    if scope_key and scope_key.strip():
        parts = [p.strip() for p in scope_key.split(",") if p.strip()]
        return ",".join(sorted({canonical_program(p) for p in parts}))
    raise ValueError("scoped snapshot requires at least one program handle")


def _attest_snapshot_caller(store: Any, *, env: Mapping[str, Any] | None = None) -> str:
    """Attest an open session caller strictly via aligned I-3 before writing a snapshot."""
    from engine.identity import IdentityRefused, session_identity
    from engine.state import StateRefused
    from engine.state.sessions import check_caller

    try:
        sid = session_identity(env)
    except IdentityRefused as error:
        raise SessionsReadError(f"{error.code}: {error.message}") from None
    with store.read_snapshot() as snap:
        try:
            check_caller(_SnapshotTx(snap), sid, env=env)
        except StateRefused as error:
            raise SessionsReadError(f"{error.code}: {error.message}") from None
    return sid


def _mint_and_insert_snapshot(
    store: Any,
    *,
    dock: str,
    mode: str,
    scope_key: str,
    created_by: str,
    created_at: str,
    handle_fn: Callable[[], str] | None = None,
) -> str:
    """Mint a fresh unique 6-char base36 [ap:CORE] checked against Room.snapshot and commit before NEXUS capture."""
    from engine.room import Room
    from engine.snapshots import schema as snapshots_schema

    snapshots_schema.ensure(store)
    room = Room.over(store)
    with store.write("snapshots") as tx:
        for _ in range(128):
            if handle_fn is not None:
                candidate = canonical_program(handle_fn())
            else:
                core = "".join(secrets.choice(_BASE36) for _ in range(6))
                candidate = f"[ap:{core}]"
            ans = room.snapshot(candidate, tx=tx)
            if isinstance(ans, dict) and ans.get("code") == "not_found":
                tx.execute(
                    """INSERT INTO snapshots (
                           handle, dock, mode, scope_key, root_uuid,
                           created_at, created_by, etched_at
                       ) VALUES (?, ?, ?, ?, NULL, ?, ?, NULL)""",
                    (candidate, dock, mode, scope_key, created_at, created_by),
                )
                return candidate
            if isinstance(ans, dict) and ans.get("ok") is True:
                continue
            raise SessionsReadError(f"Room.snapshot({candidate}) failed during minting: {ans}")
    raise SessionsReadError("could not allocate a unique snapshot [ap:CORE] handle")


def _extract_captured_uuid(reply_dict: Mapping[str, Any]) -> str | None:
    """Extract the created root UUID from an anchor.point.capture acknowledgement."""
    detail = reply_dict.get("detail")
    if isinstance(detail, Mapping):
        for key in ("uuid", "node_id"):
            val = detail.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        ids = detail.get("root_node_ids")
        if isinstance(ids, list) and ids and isinstance(ids[0], str) and ids[0].strip():
            return ids[0].strip()
    top_uuid = reply_dict.get("uuid")
    if isinstance(top_uuid, str) and top_uuid.strip():
        return top_uuid.strip()
    ids = find_yaml_key(reply_dict, "root_node_ids")
    if isinstance(ids, list) and ids and isinstance(ids[0], str) and ids[0].strip():
        return ids[0].strip()
    return None


# @beacon[
#   id=oc_sessions@write_snapshot,
#   slice_labels=opc-basic,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Etch-only program/scoped snapshot writer over Store module snapshots (Design §3.9.10): attests I-3 caller, mints a unique [ap:CORE] handle checked via Room.snapshot, commits the snapshots row before calling anchor.point.capture(nodes=[root], ap_id=handle), updates root_uuid and etched_at on acknowledgement, and deletes nothing.,
# ]
async def write_snapshot(
    root: dict[str, Any],
    dock: str,
    dry_run: bool,
    mode: str = "program",
    modal_tab: str | None = None,
    *,
    scope_key: str = "",
    programs: Sequence[str] | None = None,
    wf: Any = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    handle_fn: Callable[[], str] | None = None,
) -> int:
    """Mint and record one `snapshots` row, then etch via `anchor.point.capture`; delete nothing."""
    from engine.store import Store

    if mode not in ("program", "scoped"):
        raise ValueError(f"write_snapshot mode must be 'program' or 'scoped', got {mode!r}")
    canon_scope = _canonical_scope_key(mode, scope_key=scope_key, programs=programs)
    n_nodes = _count_nodes(root)
    if dry_run:
        print(
            f"DRY RUN — would etch 1 snapshot ({n_nodes} nodes, mode={mode}) under {dock[:8]} "
            "(etch-only via snapshots table; zero deletes)"
        )
        return 0

    opened_store = Store.open() if store is None else None
    active_store = opened_store if opened_store is not None else store
    try:
        caller = _attest_snapshot_caller(active_store, env=env)
        created_at = _utc_iso(now_fn)
        handle = _mint_and_insert_snapshot(
            active_store,
            dock=dock,
            mode=mode,
            scope_key=canon_scope,
            created_by=caller,
            created_at=created_at,
            handle_fn=handle_fn,
        )

        async with _workflowy_client(wf) as client:
            t0 = time.time()
            reply = await client.call(
                "anchor",
                "point.capture",
                {"parent_handle": dock, "nodes": [root], "ap_id": handle},
            )
            j = _require_wf_ok(reply, "anchor.point.capture")
            new_id = _extract_captured_uuid(j)
            if not new_id:
                raise WorkflowyReplyError(
                    f"anchor.point.capture: confirmed success=True but uuid/root_node_ids was missing: {str(reply)[:240]}"
                )
            etched_at = _utc_iso(now_fn)
            with active_store.write("snapshots") as tx:
                tx.execute(
                    "UPDATE snapshots SET root_uuid = ?, etched_at = ? WHERE handle = ?",
                    (new_id, etched_at, handle),
                )
            print(f"📸 wrote snapshot {handle} · {n_nodes} nodes · {time.time() - t0:.0f}s · {new_id}")
            if modal_tab:
                modal_reply = await client.call(
                    "glimpse",
                    "run",
                    {"root_handle": new_id, "sort_by": "none", "push_to_modal": True, "target_tab": modal_tab},
                )
                _require_wf_ok(modal_reply, "glimpse.run")
                print(f"   modal ← snapshot {new_id[:8]} → tab '{modal_tab}'")
            return 0
    finally:
        if opened_store is not None:
            opened_store.close()


# ----------------------------------------------------------------------------- shelf snapshots (mode 'shelves')


def _shelf_selection(spec: str | None) -> list[tuple[str, str, str]]:
    from oc_shelves import pick_shelves

    if not (spec and spec.strip()):
        return pick_shelves(None)
    keys = [k.strip() for k in spec.split(",") if k.strip()]
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for k in keys:
        for s in pick_shelves(k):
            if s[0] not in seen:
                seen.add(s[0])
                out.append(s)
    if not out:
        raise SystemExit("--shelf matched no shelf; run `oc.sh shelves --list` for the table")
    return out


# @beacon[
#   id=oc_sessions@_shelf_rows,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Read direct shelf children via anchor.dock.peek strictly fail-closed: requires decoded dict with success is True, no error, and rows as a list of dicts, raising ShelfReadError rather than coercing failure into an empty list.,
# ]
async def _shelf_rows(wf: Any, handle: str) -> list[dict[str, Any]]:
    """Return a shelf's direct children strictly fail-closed; raises ShelfReadError on any failure."""
    txt = await wf.call(
        "anchor",
        "dock.peek",
        {"dock_handle": handle, "detail": "full", "sort_by": "created", "sort_direction": "desc"},
    )
    j = note_json(txt)
    if not isinstance(j, dict):
        raise ShelfReadError(f"shelf {handle}: dock.peek returned non-JSON or non-object reply: {str(txt)[:200]}")
    if j.get("success") is not True or j.get("error"):
        err = j.get("error")
        detail = json.dumps(err, ensure_ascii=False)[:200] if err is not None else f"success={j.get('success')!r}"
        raise ShelfReadError(f"shelf {handle}: dock.peek failed: {detail}")
    rows = j.get("rows")
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        raise ShelfReadError(f"shelf {handle}: dock.peek returned malformed rows")
    return rows


async def shelves_preview(
    args: argparse.Namespace,
    *,
    wf: Any = None,
    shelves: Sequence[tuple[str, str, str]] | None = None,
) -> int:
    from oc_shelves import clean_name

    selected = list(shelves) if shelves is not None else _shelf_selection(args.shelf)
    async with _workflowy_client(wf) as client:
        for _key, label, handle in selected:
            rows = await _shelf_rows(client, handle)
            taken = rows[: max(0, int(args.recent))]
            print(f"\n=== {label} — newest {len(taken)} (of {len(rows)})")
            for r in taken:
                print("  " + clean_name(str(r.get("name", ""))))
    print(f"\n(shelves snapshot: newest {args.recent} per shelf · pass --to-dock to write it, --dry-run to preview)")
    return 0


def _extract_single_promoted_uuid(reply_dict: Mapping[str, Any]) -> str | None:
    """Require a 1-element promote results list with status=='promoted' and non-empty copy.uuid."""
    detail = reply_dict.get("detail")
    if not isinstance(detail, Mapping):
        return None
    results = detail.get("results")
    if not isinstance(results, list) or len(results) != 1:
        return None
    first = results[0]
    if not isinstance(first, Mapping) or first.get("status") != "promoted":
        return None
    copy = first.get("copy")
    if not isinstance(copy, Mapping):
        return None
    uuid = copy.get("uuid")
    return uuid.strip() if isinstance(uuid, str) and uuid.strip() else None


# @beacon[
#   id=oc_sessions@write_shelves_snapshot,
#   slice_labels=opc-basic,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=Etch-only shelf snapshot writer over Store module snapshots (Design §3.9.10): attests I-3 caller, mints a unique [ap:CORE] handle checked via Room.snapshot, commits the snapshots row before calling anchor.point.capture(name+content+ap_id), updates root_uuid on acknowledgement, promotes derivative shelf/subshelf/item copies fail-closed, records etched_at on clean completion, and deletes nothing.,
# ]
async def write_shelves_snapshot(
    args: argparse.Namespace,
    *,
    wf: Any = None,
    shelves: Sequence[tuple[str, str, str]] | None = None,
    subshelves: Mapping[str, Sequence[tuple[str, str, str]]] | None = None,
    clean_name_fn: Callable[[str], str] | None = None,
    store: Any = None,
    env: Mapping[str, Any] | None = None,
    now_fn: Callable[[], datetime] | None = None,
    handle_fn: Callable[[], str] | None = None,
) -> int:
    """Mint and record one `snapshots` row, capture root via `anchor.point.capture`, and promote derivative copies."""
    from engine.store import Store

    if clean_name_fn is None or subshelves is None:
        from oc_shelves import SUBSHELVES as _DEFAULT_SUBSHELVES, clean_name as _default_clean_name

        if subshelves is None:
            subshelves = _DEFAULT_SUBSHELVES
        if clean_name_fn is None:
            clean_name_fn = _default_clean_name

    selected = list(shelves) if shelves is not None else _shelf_selection(args.shelf)
    recent_n = max(0, int(args.recent))
    limit_txt = f"newest {recent_n} each + root notes" if recent_n else "root notes only (no item copies)"
    root = {
        "name": f"📸 Shelf Snapshot · {datetime.now():%Y-%m-%d %H:%M} · {len(selected)} shelves · {limit_txt} · derivative copies",
        "note": (
            "Generated by `scripts/oc_sessions.py --to-dock --mode shelves` (opencode-companion). "
            "Etch-only snapshot recorded in Store module `snapshots` (§3.9.10); deletes nothing."
        ),
    }

    if args.dry_run:
        async with _workflowy_client(wf) as client:
            print(
                f"DRY RUN — would etch the shelf snapshot root under {args.dock[:8]} and promote "
                f"{len(selected)} shelf root note(s) (etch-only; zero deletes):"
            )
            for key, label, handle in selected:
                rows = await _shelf_rows(client, handle)
                print(f"   {label}  ·  {handle}")
                for _skey, slabel, _shandle in subshelves.get(key, ()):
                    print(f"         ⧉ subshelf · {slabel}")
                if recent_n:
                    for r in rows[:recent_n]:
                        print(f"      ⧉ {clean_name_fn(str(r.get('name', '')))[:110]}")
            return 0

    opened_store = Store.open() if store is None else None
    active_store = opened_store if opened_store is not None else store
    try:
        caller = _attest_snapshot_caller(active_store, env=env)
        created_at = _utc_iso(now_fn)
        snap_handle = _mint_and_insert_snapshot(
            active_store,
            dock=args.dock,
            mode="shelves",
            scope_key="",
            created_by=caller,
            created_at=created_at,
            handle_fn=handle_fn,
        )

        async with _workflowy_client(wf) as client:
            t0 = time.time()
            capture_raw = await client.call(
                "anchor",
                "point.capture",
                {"parent_handle": args.dock, "name": root["name"], "content": root["note"], "ap_id": snap_handle},
            )
            capture_dict = _require_wf_ok(capture_raw, "anchor.point.capture")
            root_id = _extract_captured_uuid(capture_dict)
            if not root_id:
                raise WorkflowyReplyError(
                    f"anchor.point.capture: confirmed success=True but uuid/root_node_ids was missing: {str(capture_raw)[:240]}"
                )
            with active_store.write("snapshots") as tx:
                tx.execute(
                    "UPDATE snapshots SET root_uuid = ? WHERE handle = ?",
                    (root_id, snap_handle),
                )
            print(f"📸 wrote snapshot root {snap_handle} · {time.time() - t0:.0f}s · {root_id}")

            landed = 0
            failed = 0
            for key, label, handle in selected:
                rows = await _shelf_rows(client, handle)
                print(f"   {label}")
                try:
                    pr_raw = await client.call(
                        "anchor",
                        "point.promote",
                        {"items": [{"handle": handle, "destination": root_id, "mode": "derivative", "children": False}]},
                    )
                    pr = _require_wf_ok(pr_raw, f"anchor.point.promote({handle})")
                except WorkflowyReplyError as error:
                    failed += 1
                    print(f"      ⚠️ shelf-root copy failed (aborting this shelf, zero root fallback): {error}")
                    continue

                section_id = _extract_single_promoted_uuid(pr)
                if section_id is None:
                    failed += 1
                    print(
                        f"      ⚠️ shelf-root promote did not return 1 promoted copy.uuid for {handle}; "
                        "aborting subshelves and items for this shelf"
                    )
                    continue

                landed += 1
                print("      ⧉ derived · shelf root note")

                for _skey, slabel, shandle in subshelves.get(key, ()):
                    try:
                        prs_raw = await client.call(
                            "anchor",
                            "point.promote",
                            {"items": [{"handle": shandle, "destination": section_id, "mode": "derivative", "children": False}]},
                        )
                        prs = _require_wf_ok(prs_raw, f"anchor.point.promote({shandle})")
                    except WorkflowyReplyError as error:
                        failed += 1
                        print(f"      ⚠️ subshelf copy failed · {slabel}: {error}")
                        continue
                    if _extract_single_promoted_uuid(prs) is None:
                        failed += 1
                        print(f"      ⚠️ subshelf promote returned no promoted copy.uuid · {slabel}")
                    else:
                        landed += 1
                        print(f"      ⧉ derived · subshelf {slabel}")

                items = [
                    {"handle": str(r["uuid"]), "destination": section_id, "mode": "derivative"}
                    for r in (rows[:recent_n] if recent_n else [])
                    if r.get("uuid")
                ]
                if items:
                    try:
                        pr2_raw = await client.call("anchor", "point.promote", {"items": items})
                        pr2 = _require_wf_ok(pr2_raw, f"anchor.point.promote({handle}:items)")
                    except WorkflowyReplyError as error:
                        failed += len(items)
                        print(f"      ⚠️ batch item promote failed · {label}: {error}")
                        continue
                    detail = pr2.get("detail") if isinstance(pr2.get("detail"), Mapping) else {}
                    results = detail.get("results")
                    if not isinstance(results, list) or len(results) != len(items):
                        got_len = len(results) if isinstance(results, list) else 0
                        failed += max(1, len(items) - got_len)
                        print(
                            f"      ⚠️ batch item promote returned {got_len} result(s) for {len(items)} item(s); "
                            "refusing silent partial success"
                        )
                        continue
                    for res in results:
                        if isinstance(res, Mapping) and res.get("status") == "promoted":
                            landed += 1
                            what = clean_name_fn(str((res.get("from") or {}).get("title", "")))[:100] or str(res.get("handle"))
                            print(f"      ⧉ derived · {what}")
                        else:
                            failed += 1
                            status = res.get("status") if isinstance(res, Mapping) else "malformed"
                            reason = res.get("reason") if isinstance(res, Mapping) else repr(res)
                            print(f"      ⚠️ {status} · {str(reason)[:160]}")

            if failed == 0:
                etched_at = _utc_iso(now_fn)
                with active_store.write("snapshots") as tx:
                    tx.execute(
                        "UPDATE snapshots SET etched_at = ? WHERE handle = ?",
                        (etched_at, snap_handle),
                    )
            print(f"📸 shelf snapshot complete {snap_handle} · {landed} derivative cop{'y' if landed == 1 else 'ies'} · {time.time() - t0:.0f}s")
            return 1 if failed else 0
    finally:
        if opened_store is not None:
            opened_store.close()


# ----------------------------------------------------------------------------- prune delegation


# @beacon[
#   id=oc_sessions@run_prune,
#   slice_labels=opc-basic,opc-history,opc-trim,
#   kind=ast,
#   comment=Delegates --prune directly to history_trim.run (first-class per-engine GC and dry-run plan); zero local delete door or age override.,
# ]
def run_prune(
    dry_run: bool = False,
    *,
    programs: Sequence[str] | None = None,
    trim_run_fn: Callable[..., Mapping[str, Any]] | None = None,
    **kwargs: Any,
) -> tuple[int, int]:
    """Delegate `--prune` to `history_trim.run`."""
    if trim_run_fn is None:
        from history_trim import run as trim_run_fn

    result = trim_run_fn(dry_run=dry_run, programs=programs, **kwargs)
    return len(result.get("deleted") or ()), len(result.get("failures") or ())


# ----------------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="OpenCode session monitor and shelf snapshot (Room-backed)")
    ap.add_argument("--to-dock", action="store_true", help="etch the snapshot under the snapshots Dock (etch-only)")
    ap.add_argument("--mode", choices=["program", "shelves"], default="program")
    ap.add_argument("--recent", type=int, default=0, metavar="N")
    ap.add_argument("--shelf", metavar="KEYS")
    ap.add_argument("--dock", default=SNAPSHOT_DOCK)
    ap.add_argument("--modal", nargs="?", const="OpenCode SNAPSHOT", metavar="TAB")
    ap.add_argument("--program", action="append", metavar="H")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--sealed-detail", action="store_true")
    ap.add_argument("--recent-sealed", type=int, default=3, metavar="N")
    ap.add_argument("--prune", action="store_true", help="delegate to history_trim.run")
    ap.add_argument("--show", action="append", metavar="H")
    ap.add_argument("--report-chars", type=int, default=REPORT_CHARS)
    ap.add_argument("--no-reports", action="store_true")
    ap.add_argument("--no-worktrees", action="store_true")
    return ap


# @beacon[
#   id=oc_sessions@main,
#   slice_labels=opc-basic,opc-trim,opc-engine-stores,
#   kind=ast,
#   comment=CLI entrypoint for oc.sh sessions: Room-backed program monitoring and Workflowy-only shelf snapshots, etch-only Dock writes recorded in Store module snapshots with strict _require_wf_ok, fail-closed _shelf_rows, no-timeout loud git worktree facts wired to Room.dev_roots, --prune delegated to history_trim.run, and zero --delete or persist flags.,
# ]
def main(argv: Sequence[str] | None = None) -> int:
    ap = build_parser()
    args = ap.parse_args(list(argv) if argv is not None else None)
    args.program = split_handles(args.program) or None
    if args.modal:
        args.to_dock = True

    if args.mode == "shelves":
        for flag in ("program", "prune", "show", "modal"):
            if getattr(args, flag, None):
                raise SystemExit(f"--mode shelves is a Workflowy-only shelf snapshot; --{flag} makes no sense with it")
        if not args.to_dock:
            return asyncio.run(shelves_preview(args))
        return asyncio.run(write_shelves_snapshot(args))

    if args.prune:
        _deleted, failed = run_prune(dry_run=bool(args.dry_run), programs=args.program)
        if not args.to_dock:
            return 1 if failed else 0

    from engine.room import Room
    from oc_client import oc_sessions as fetch_opencode_sessions

    try:
        sessions = fetch_opencode_sessions()
    except Exception as error:  # noqa: BLE001
        raise SystemExit(f"OpenCode unavailable: {error}") from error

    t0 = time.time()
    room = Room.open()
    wt = None
    try:
        progs, rest, states, _room_rows = load_programs_from_room(room, sessions, args.program, live=True)
        if not (args.program or args.no_worktrees):
            wt = worktrees_tree(worktree_rows(room=room))
    except SessionsReadError as error:
        raise SystemExit(f"❌ Room could not be read ({error}): nothing shown or written") from error
    finally:
        room.store.close()

    expand_sealed = bool(args.sealed_detail or args.program)
    show_cores, show_sids, bad = resolve_handles(split_handles(args.show), progs, rest)
    for h in bad:
        print(f"⚠️ --show {h}: matches no program or session")

    recent_live = 0 if args.program else int(args.recent)
    trees = forest(
        progs,
        rest,
        states,
        expand_sealed,
        recent_sealed=int(args.recent_sealed),
        show=show_cores,
        show_sids=show_sids,
        recent_live=recent_live,
    )
    if wt is not None:
        trees.append(wt)
    print(f"(read in {time.time() - t0:.1f}s)")

    if not (args.to_dock and args.quiet):
        print_text(trees, len(sessions), len(progs), states, total_tracked(progs, rest))
    if not args.to_dock:
        return 0

    live_count = sum(1 for p in progs if not p.sealed)
    scope = f" · {', '.join(args.program)}" if args.program else ""
    lead_title = "📸 Program Snapshot ·" if args.program else "📸 Snapshot ·"
    root = {
        "name": (
            f"{lead_title} program monitoring · {datetime.now():%Y-%m-%d %H:%M} · "
            f"{live_count} open program(s) · {len(progs) - live_count} sealed · "
            f"{len(sessions)} sessions · {running_summary(states)} · "
            f"${total_tracked(progs, rest):,.2f} total tracked{scope}"
        ),
        "note": (
            "Generated by `scripts/oc_sessions.py --to-dock` (opencode-companion). "
            "Room-backed etch-only snapshot recorded in Store module `snapshots` (§3.9.10); deletes nothing."
        ),
        "children": [etchable(t) for t in trees],
    }
    return asyncio.run(
        write_snapshot(
            root,
            args.dock,
            bool(args.dry_run),
            mode="scoped" if args.program else "program",
            programs=args.program,
            modal_tab=args.modal,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
