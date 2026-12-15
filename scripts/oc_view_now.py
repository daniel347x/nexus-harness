"""The boom's NOW view: what is running, and what was recently active, one program per line.

`oc.sh view` (bare) lists every program and Manager job with activity inside the window (default 48 hours):
the running first, then the programs that need Dan (their 📇 card says halted, stuck or kept), then the newest
finished (a card's Owed follow-ups on the row). `-v` adds, per running or needs-you program, the card's Purpose | Result | Owed, the records pointers,
the current Conductor's newest assistant messages and latest tool call, the previous Conductor's closing turn ending
with its final message, the busy workers and the program's account (oc_view_summary; `--no-summary` skips it, so no
model or agent runs: the Manager's check-in, `-v --since 1h --no-summary`). `oc.sh view "[ap:PROG]" -v` is
the same block for one program, whatever its age.

Sources, all read-only: OpenCode's own database for the session window and the messages (the API when the
database cannot be read), the Claude host's inventory and transcripts, the local 📇 card store (ProgramCards),
the seal ledger, the star store, and History's program units through `--find`'s index (history_rows): a program
whose conversations were all trimmed keeps its row, marked 📦 trimmed, under its real name. A program whose
Conductors are shown (running, or expanded by `-v`) also gets its sessions of any age, as a named program does,
so an idle Conductor older than the window and its predecessors still appear. Program lines show their kind
from Room evidence, exact non-warm live plus History member reach across all three backends, and first and last activity
in Eastern time. Manager jobs show their kind and activity range too. The compact view makes no Workflowy call;
verbose and `--records` read each program root note once, cache-only (oc_view.read_program_records_bounded).
Text and --json project the same built
snapshot, including selections, omissions and verbose material; JSON never renders or pushes a modal.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from oc_client import msg_created, msg_text, msg_tools, msg_type
from oc_running import brief, program_handle


def _meta(session: dict | None) -> dict:
    md = session.get("metadata") if isinstance(session, dict) else None
    return md if isinstance(md, dict) else {}

WINDOW = "48h"
FINISHED_SHOWN = 10          # finished programs listed before "+N more" (--all lists every one)
VERBOSE_SHOWN = 10           # all-program -v expanded blocks cap (all needs_you stay visible + top running; --all lifts)
VERBOSE_MIN_RUNNING = 3      # minimum running programs expanded even when many programs need attention
CURRENT_TEXTS = 5            # the current Conductor's newest assistant messages with text
COMPACT_CURRENT_TEXTS = 2    # all-program -v: current Conductor's newest messages
TEXT_CROP = (350, 350)       # head/end characters kept of each of those
COMPACT_TEXT_CROP = (160, 100)  # all-program -v: tighter per-message crop
FINAL_CROP = (700, 900)      # head/end characters kept of the previous Conductor's final message
WORKER_LINES = 8             # busy workers listed per program in single-program verbose
COMPACT_WORKER_LINES = 4     # busy workers listed per program in all-program verbose
SCAN = 400                   # newest assistant messages scanned for text and the latest tool call
EASTERN = ZoneInfo("America/New_York")
GLYPH = {"running": "▶", "needs_you": "✋", "paused": "⏸", "finished": "✓"}
ORDER = {group: n for n, group in enumerate(GLYPH)}
TRIMMED = "📦 trimmed (in History)"
WINDOW_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([mhd]?)\Z", re.I)
_AP_CORE_RE = re.compile(r"\[ap:([A-Za-z0-9]+)\]", re.I)


def cap_list(items, limit: int) -> tuple[list, int]:
    seq = list(items)
    if limit is None or len(seq) <= limit:
        return seq, 0
    return seq[:max(0, limit)], len(seq) - max(0, limit)


def cap_line(omitted: int, *, flag: str = "--all", noun: str = "more") -> str:
    return f"+{omitted} more {noun} ({flag} lists every one)"


def _core_of(handle: str | None) -> str:
    text = str(handle or "").strip()
    m = _AP_CORE_RE.search(text)
    if m:
        return m.group(1).upper()
    return text.upper()


def _owed_line(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        return str(item.get("text") or item.get("summary") or item.get("title") or item.get("handle") or "")
    return str(item or "")


def _report_line(item) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, dict):
        parts = [str(item.get(k)) for k in ("handle", "title", "summary", "text") if item.get(k)]
        return " · ".join(parts)
    return str(item or "")


def _room_error(answer) -> str:
    err = answer.get("error") if isinstance(answer, dict) else answer
    if isinstance(err, dict):
        code = err.get("code") or "room_error"
        msg = err.get("message") or ""
        return f"{code}: {msg}".strip(": ")
    return str(err or "room_unreadable")


def _room_error_code(answer) -> str | None:
    err = answer.get("error") if isinstance(answer, dict) else None
    return err.get("code") if isinstance(err, dict) else None


def _require_room_ok(answer, verb: str) -> dict:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        raise RuntimeError(f"{verb}: {_room_error(answer)}")
    return answer


def _room_pages(fetch, verb: str) -> list[dict]:
    """Drain every cursor page of a Room list verb, failing loudly on any error."""
    out: list[dict] = []
    cursor = None
    while True:
        ans = _require_room_ok(fetch(cursor), verb)
        for item in ans.get("items") or ():
            if isinstance(item, dict):
                out.append(item)
        if not ans.get("more") and not ans.get("has_more"):
            break
        nxt = ans.get("cursor") or ans.get("next_cursor")
        if not nxt or nxt == cursor:
            break
        cursor = nxt
    return out


def window_seconds(spec: str) -> float:
    """'48h', '2d', '90m' or a bare number of hours, in seconds."""
    match = WINDOW_RE.fullmatch(str(spec or "").strip())
    if not match or float(match.group(1)) <= 0:
        raise ValueError(f"--since wants a duration like 6h, 2d or 90m, not {spec!r}")
    return float(match.group(1)) * {"m": 60, "h": 3600, "d": 86400, "": 3600}[match.group(2).lower()]


def age(ms, now_ms=None) -> str:
    """'now', '12m', '5h', '3d' since an epoch-millisecond clock."""
    if not isinstance(ms, (int, float)) or ms <= 0:
        return "?"
    seconds = max(0, ((now_ms or time.time() * 1000) - ms) / 1000)
    if seconds < 90:
        return "now"
    if seconds < 5400:
        return f"{int(seconds // 60)}m"
    if seconds < 172800:
        return f"{int(seconds // 3600)}h"
    return f"{int(seconds // 86400)}d"


def clock(ms) -> str:
    try:
        return datetime.fromtimestamp(ms / 1000, EASTERN).strftime("%m-%d %H:%M")
    except (TypeError, ValueError, OverflowError, OSError):
        return "?"


def eastern_stamp(ms) -> str | None:
    """The Programs pane's 24-hour date and time, with DST from America/New_York."""
    ms = wire_time(ms)
    if ms is None:
        return None
    try:
        return datetime.fromtimestamp(ms / 1000, EASTERN).strftime("%Y-%m-%d %H:%M ET")
    except (ValueError, OverflowError, OSError):
        return None


def activity_text(first, last, *, compact=False, short=False) -> str:
    start, end = eastern_stamp(first), eastern_stamp(last)
    if not start and not end:
        return "dates unknown"
    if short and start and end and start[:4] == end[:4]:
        if start[:10] == end[:10]:
            return f"{start[5:16]}→{end[11:16]}"
        return f"{start[5:10]}→{end[5:16]}"
    if compact and start and end and start[:4] == end[:4]:
        return f"{start[:-3]} → {end[5:]}"
    return f"{start or '?'} → {end or '?'}"


def crop(text, head, end) -> str:
    from oc_view_reports import crop_ends
    return crop_ends(text, end=end, head=head)


# ----------------------------------------------------------------------------- the session window (Room-only)

def _json(text):
    try:
        value = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return None
    return value


@dataclass
class Window:
    sessions: list
    status: dict
    status_ok: bool
    notes: list = field(default_factory=list)
    source: str = "room"
    claude: list = field(default_factory=list)
    source_status: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)
    claude_asked: dict | None = None
    agy: list = field(default_factory=list)
    room: dict = field(default_factory=dict)

    def __post_init__(self):
        if not self.source_status:
            self.source_status = {"opencode": "ok" if self.status_ok else "unavailable",
                                  "claude": "ok",
                                  "antigravity": "ok"}

    def claude_for(self, programs=(), since_ms=None) -> list:
        """Return Room-loaded Claude sessions (widening via Room.open_sessions(engine='claude') when needed)."""
        if self.claude_asked is None or not programs:
            return self.claude
        room = (self.room or {}).get("room")
        if room is None:
            return self.claude
        known = {s.get("id") for s in self.claude}
        for prog in programs:
            ans = _require_room_ok(room.open_sessions(engine="claude", program=prog), f"Room.open_sessions(claude,{prog})")
            for item in ans.get("items") or ():
                sid = item.get("id")
                if sid and sid not in known:
                    known.add(sid)
                    self.claude.append(_session_from_room(item))
        return self.claude


BUSY_STATES = frozenset({"busy", "running", "retry", "starting", "recovering", "bg-wait", "waiting"})


def _epoch_ms(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return 0
    return int(value * 1000) if value < 1e11 else int(value)


SHOWS_TOKENS = {
    "starting": "starting",
    "running": "busy",
    "busy": "busy",
    "recovering": "recovering",
    "waiting": "bg-wait",
    "bg-wait": "bg-wait",
    "prompt_open": "idle",
    "idle": "idle",
    "attention": "attention",
    "done": "idle",
    "gone": "gone",
    "closed": "gone",
    "unknown": "unknown",
    "not_known": "unknown",
}
ROOM_PAGE = 200


def phase_token(shows) -> str | None:
    """Display token strictly from Room's recorded `shows` field (never inferred)."""
    if shows in (None, ""):
        return None
    return SHOWS_TOKENS.get(str(shows).strip().lower(), "unknown")


def _session_from_room(item: dict) -> dict:
    """Project one Room session row into NOW's display session shape using recorded Room fields only."""
    engine = str(item.get("engine") or item.get("backend") or "").strip().lower() or None
    role = item.get("role")
    md = {key: item.get(key) for key in ("program", "socket", "role", "kind", "launched_by") if item.get(key)}
    if engine:
        md["engine"] = engine
        md["backend"] = engine
    if item.get("parent"):
        md["parent_seat"] = item["parent"]
    if role == "conductor" and item.get("number") is not None:
        md["conductor_n"] = item["number"]
    created = _epoch_ms(item.get("started_at") or item.get("created") or (item.get("time") or {}).get("created"))
    updated = _epoch_ms(item.get("updated_at") or item.get("recency") or (item.get("time") or {}).get("updated") or created)
    return {
        "id": item["id"],
        "engine": engine,
        "backend": engine,
        "role": role,
        "shows": item.get("shows"),
        "program": item.get("program"),
        "socket": item.get("socket"),
        "parent": item.get("parent"),
        "parentID": item.get("parent"),
        "title": item.get("title") or item.get("label") or "",
        "agent": item.get("agent"),
        "model": item.get("model"),
        "metadata": md or None,
        "time": {"created": created, "updated": updated},
        "transcript_path": item.get("transcript_path"),
    }


# @beacon[
#   id=oc-view-now@room_inventory,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Read NOW's session inventory strictly from Room.open_sessions() and Room.sessions_born(since, until), never Room.sessions() or engine databases; Room errors propagate visibly.,
# ]
def room_inventory(cut_ms=None, *, room=None) -> dict:
    """Room's canonical inventory for NOW from Room.open_sessions() + Room.sessions_born(since, until)."""
    from engine.room import Room
    owned = room is None
    opened = Room.open() if owned else room
    out = {"ok": False, "active": {}, "tokens": {}, "coverage": {"store": "ok"}, "room": opened, "notes": []}
    try:
        ans = _require_room_ok(opened.open_sessions(), "Room.open_sessions")
        for item in ans.get("items") or ():
            if isinstance(item, dict) and item.get("id"):
                tok = phase_token(item.get("shows")) or "unknown"
                out["tokens"][item["id"]] = tok
                if tok in BUSY_STATES:
                    out["active"][item["id"]] = item
        if cut_ms is not None:
            since = float(cut_ms) / 1000.0
            born = _room_pages(
                lambda cursor: opened.sessions_born(since, None, limit=ROOM_PAGE, cursor=cursor),
                "Room.sessions_born",
            )
            for item in born:
                if item.get("id"):
                    out["tokens"].setdefault(item["id"], phase_token(item.get("shows")) or "unknown")
        out["ok"] = True
        return out
    finally:
        if owned:
            opened.store.close()
            out["room"] = None


def _agy_session_from_room(data: dict) -> dict:
    return _session_from_room({**data, "engine": data.get("engine") or "antigravity"})


# @beacon[
#   id=oc-view-now@agy_inventory,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,
#   kind=ast,
#   comment=Read canonical Neon sessions strictly from Room.open_sessions(engine='antigravity') and Room.sessions_born; Room errors propagate visibly.,
# ]
def agy_inventory(*, cut_ms: float | None = None, programs=(), live_only: bool = False,
                  room=None) -> dict:
    """Canonical Neon inventory strictly from Room."""
    from engine.room import Room
    owned = room is None
    opened = Room.open() if owned else room
    try:
        by_id: dict[str, dict] = {}
        ans = _require_room_ok(opened.open_sessions(engine="antigravity"), "Room.open_sessions(antigravity)")
        for row in ans.get("items") or ():
            if isinstance(row, dict) and row.get("id"):
                by_id[row["id"]] = row
        if not live_only and cut_ms is not None:
            since = float(cut_ms) / 1000.0
            for row in _room_pages(
                lambda cursor: opened.sessions_born(since, None, limit=ROOM_PAGE, cursor=cursor),
                "Room.sessions_born",
            ):
                if row.get("id") and str(row.get("engine") or "").lower() == "antigravity":
                    by_id.setdefault(row["id"], row)
        prog_set = {program_handle(p) or p for p in (programs or ()) if p}
        sessions_map: dict[str, dict] = {}
        status_map: dict[str, str] = {}
        for sid, data in by_id.items():
            tok = phase_token(data.get("shows")) or "unknown"
            if live_only and tok not in BUSY_STATES:
                continue
            s = _agy_session_from_room(data)
            updated = (s.get("time") or {}).get("updated") or 0
            in_prog = (program_handle(data.get("program")) or data.get("program")) in prog_set
            if not live_only and cut_ms is not None and updated < cut_ms and tok not in BUSY_STATES and not in_prog:
                continue
            sessions_map[sid] = s
            status_map[sid] = tok
        ordered = sorted(sessions_map.values(), key=lambda s: -((s.get("time") or {}).get("updated") or 0))
        return {"status": "ok", "sessions": ordered, "status_map": status_map, "note": ""}
    finally:
        if owned:
            opened.store.close()


def session_status(window: Window, sid: str) -> str | None:
    """One session's current token from Room's own window data, or None when unknown."""
    room = getattr(window, "room", None) or {}
    if not room.get("ok"):
        return None
    token = (room.get("tokens") or {}).get(sid)
    return None if token == "unknown" else token


def display_status(window: Window) -> dict:
    """The text projection's explicit UNKNOWN tokens."""
    return {s["id"]: session_status(window, s["id"]) or "UNKNOWN" for s in window.sessions}


def _pk_sessions(opened, sids: list[str]) -> dict[str, dict]:
    """Explicit primary-key Room.session(sid) lookups over bounded session IDs."""
    found: dict[str, dict] = {}
    for sid in dict.fromkeys(s for s in sids if isinstance(s, str) and s):
        ans = opened.session(sid, live=False)
        if not isinstance(ans, dict):
            raise RuntimeError(f"Room.session({sid}): no answer")
        if ans.get("ok") is False or ans.get("error"):
            if _room_error_code(ans) == "not_found":
                continue
            raise RuntimeError(f"Room.session({sid}): {_room_error(ans)}")
        data = ans.get("data")
        if isinstance(data, dict) and data.get("id"):
            found[sid] = data
    return found


# @beacon[
#   id=oc-view-now@program_sessions,
#   slice_labels=opc-basic,opc-engine,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Read program member sessions strictly from Room.open_sessions(program=H), Room.seat('program:H'), and explicit primary-key Room.session(sid) lookups; Room errors propagate visibly.,
# ]
def program_sessions(handles, claude=(), agy=(), *, window=None, failed=None, room=None) -> list[dict]:
    """Every Room-recorded open or seat-held session for the listed programs via Room only."""
    from engine.room import Room
    handles = [h for h in dict.fromkeys(handles) if h]
    if not handles:
        return []
    owned = room is None
    opened = Room.open() if owned else room
    try:
        canonical: dict[str, dict] = {}
        holder_ids: list[str] = []
        for h in handles:
            ans = _require_room_ok(opened.open_sessions(program=h), f"Room.open_sessions(program={h})")
            for row in ans.get("items") or ():
                if isinstance(row, dict) and row.get("id"):
                    canonical[row["id"]] = row
            seat_ans = opened.seat(f"program:{h}")
            if isinstance(seat_ans, dict) and seat_ans.get("ok") is not False and not seat_ans.get("error"):
                sdata = seat_ans.get("data") if isinstance(seat_ans.get("data"), dict) else {}
                for holder_key in ("holder", "session_id", "session"):
                    sid = sdata.get(holder_key)
                    if isinstance(sid, str) and sid and sid not in canonical:
                        holder_ids.append(sid)
                for ten in sdata.get("tenures") or ():
                    if isinstance(ten, dict):
                        sid = ten.get("session_id") or ten.get("session")
                        if isinstance(sid, str) and sid and sid not in canonical:
                            holder_ids.append(sid)
            elif _room_error_code(seat_ans) not in (None, "not_found"):
                raise RuntimeError(f"Room.seat(program:{h}): {_room_error(seat_ans)}")
        if holder_ids:
            canonical.update(_pk_sessions(opened, holder_ids))
        out: list[dict] = []
        for sid, data in canonical.items():
            tok = phase_token(data.get("shows")) or "unknown"
            if window is not None:
                window.status[sid] = tok
                room_tokens = (getattr(window, "room", None) or {}).get("tokens")
                if isinstance(room_tokens, dict):
                    room_tokens[sid] = tok
            out.append(_session_from_room(data))
        return out
    finally:
        if owned:
            opened.store.close()


# @beacon[
#   id=oc-view-now@window_inventory,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Build the three-backend NOW window strictly from Room.open_sessions(), Room.sessions_born(since, until), and explicit PK Room.session(sid) lookups; Room errors propagate visibly.,
# ]
def window_inventory(cut_ms: float, *, programs=(), room=None) -> Window:
    """Canonical recent and open sessions across all three engines strictly from Room."""
    from engine.room import Room
    owned = room is None
    opened = Room.open() if owned else room
    try:
        canonical: dict[str, dict] = {}
        ans = _require_room_ok(opened.open_sessions(), "Room.open_sessions")
        for row in ans.get("items") or ():
            if isinstance(row, dict) and row.get("id"):
                canonical[row["id"]] = row
        since = float(cut_ms) / 1000.0
        for row in _room_pages(
            lambda cursor: opened.sessions_born(since, None, limit=ROOM_PAGE, cursor=cursor),
            "Room.sessions_born",
        ):
            if row.get("id"):
                canonical.setdefault(row["id"], row)
        parent_ids = [row["parent"] for row in canonical.values()
                      if isinstance(row.get("parent"), str) and row["parent"] not in canonical]
        if parent_ids:
            canonical.update(_pk_sessions(opened, parent_ids))

        status: dict[str, str] = {}
        active: dict[str, dict] = {}
        tokens: dict[str, str] = {}
        for sid, data in canonical.items():
            tok = phase_token(data.get("shows")) or "unknown"
            status[sid] = tok
            tokens[sid] = tok
            if tok in BUSY_STATES:
                active[sid] = data

        every = {sid: _session_from_room(data) for sid, data in canonical.items()}
        sessions = [s for sid, s in every.items()
                    if ((s.get("time") or {}).get("updated") or 0) >= cut_ms or _busy(status.get(sid))]
        cc_sessions = [s for s in every.values() if s.get("engine") == "claude"]
        agy_sessions = [s for s in every.values() if s.get("engine") == "antigravity"]
        room_info = {
            "ok": True,
            "active": active,
            "tokens": tokens,
            "coverage": {"store": "ok", "opencode": "ok", "claude": "ok", "antigravity": "ok"},
            "room": None if owned else opened,
            "notes": [],
        }
        source_status = {"opencode": "ok", "claude": "ok", "antigravity": "ok"}
        window = Window(
            sessions, status, True, [], "room", cc_sessions, source_status,
            claude_asked={"programs": set(programs or ()), "since_ms": cut_ms},
            agy=agy_sessions, room=room_info,
        )
        if programs:
            extra = program_sessions(programs, cc_sessions, agy_sessions, window=window, room=opened)
            sessions.extend(extra)
        unique = {}
        for s in sessions:
            if isinstance(s, dict) and s.get("id"):
                unique[s["id"]] = s
        window.sessions = list(unique.values())
        return window
    finally:
        if owned:
            opened.store.close()


# ----------------------------------------------------------------------------- program rows

@dataclass
class Row:
    key: tuple
    kind: str                 # program · job · session
    handle: str
    title: str
    group: str                # running · needs_you · paused · finished
    reason: str
    updated: float
    busy: list
    lead: dict | None
    number: int | None
    entry: object
    card: dict | None = None
    owed: list = field(default_factory=list)
    sealed: str | None = None
    markers: list = field(default_factory=list)
    trimmed: bool = False     # History holds its conversations only (history_rows)
    agents: int | None = None  # every session the program ever had (program_reach); None = not counted
    first: float | None = None  # its first activity, epoch ms (program_reach)
    agents_partial: bool = False  # a source was unreadable: agents is a lower bound
    program_kind: str | None = None  # full · quick · quick worker · forklift, separate from row kind


def _busy(state) -> bool:
    return state in BUSY_STATES


def _name(label: str) -> str:
    text = re.sub(r"^(?:Program|Group) \S+ · ", "", label)
    return re.sub(r"\s*\((?:registry verified|metadata ownership; name unverified|title-derived, unverified|"
                  r"explicit selector; ownership unverified)\)\s*$", "", text)


def first_activity(members, history_first=None) -> int | None:
    """The earliest positive session creation or History clock, in Unix milliseconds."""
    starts = (wire_time((s.get("time") or {}).get("created")) for s in members)
    earliest = min((t for t in starts if t is not None), default=None)
    return min((t for t in (earliest, wire_time(history_first)) if t is not None), default=None)


@dataclass
class _Entry:
    key: tuple
    label: str
    members: list = field(default_factory=list)
    conductors: list = field(default_factory=list)
    leads: list = field(default_factory=list)
    numbers: dict = field(default_factory=dict)
    updated: float = 0


def program_kind(card=None, held=None) -> str | None:
    """Quick or full strictly from Room.program_kind / card."""
    if held in ("full", "quick"):
        return held
    if card and card.get("kind") in ("full", "quick"):
        return card["kind"]
    return None


# @beacon[
#   id=oc-view-now@fill_kinds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Populate program_kind on every program row strictly from Room.program_kind.,
# ]
def fill_kinds(rows, *, room=None) -> None:
    """Set `program_kind` on every program row strictly from Room.program_kind."""
    from engine.room import Room
    programs = [r for r in rows if r.kind == "program"]
    missing = [r for r in programs if r.program_kind is None]
    if not missing:
        return
    owned = room is None
    opened = Room.open() if owned else room
    try:
        for r in missing:
            ans = opened.program_kind(r.handle)
            if isinstance(ans, dict) and ans.get("ok") is not False and not ans.get("error"):
                data = ans.get("data")
                val = data.get("kind") if isinstance(data, dict) else data
                r.program_kind = program_kind(r.card, held=val)
            elif _room_error_code(ans) not in (None, "not_found"):
                raise RuntimeError(f"Room.program_kind({r.handle}): {_room_error(ans)}")
    finally:
        if owned:
            opened.store.close()


def launchers(sessions) -> set:
    """Every session a Conductor in this snapshot names as its recorded `launched_by`."""
    found = set()
    for s in sessions:
        if not isinstance(s, dict):
            continue
        md = _meta(s)
        by = s.get("launched_by") or md.get("launched_by")
        role = str(s.get("role") or md.get("role") or md.get("kind") or "").lower()
        if isinstance(by, str) and by and "conductor" in role:
            found.add(by)
    return found


# @beacon[
#   id=oc-view-now@_program_execution,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=Read program rows and conductor seats strictly from Room.programs / Room.program / Room.seat_holders with visible error propagation.,
# ]
def _program_execution(handles: list[str], *, room=None) -> dict[str, dict]:
    """Room's canonical program and seat rows; Room errors propagate visibly."""
    from engine.room import Room
    handles = [h for h in dict.fromkeys(handles) if h]
    if not handles:
        return {}
    owned = room is None
    opened = Room.open() if owned else room
    try:
        all_progs = _room_pages(
            lambda cursor: opened.programs(include_sealed=True, limit=ROOM_PAGE, cursor=cursor),
            "Room.programs",
        )
        by_handle: dict[str, dict] = {}
        for row in all_progs:
            h = row.get("program") or row.get("handle") or row.get("id")
            if h:
                by_handle[h] = row
        holders_ans = _require_room_ok(opened.seat_holders(prefix="program:"), "Room.seat_holders")
        holders: dict[str, dict] = {}
        for hrow in holders_ans.get("items") or ():
            seat_name = str(hrow.get("seat") or "")
            if seat_name.startswith("program:"):
                holders[seat_name.removeprefix("program:")] = hrow
        out: dict[str, dict] = {}
        for h in handles:
            data = by_handle.get(h)
            if data is None:
                ans = opened.program(h, live=True)
                if isinstance(ans, dict) and ans.get("ok") is not False and not ans.get("error"):
                    data = ans.get("data") if isinstance(ans.get("data"), dict) else None
                elif _room_error_code(ans) not in (None, "not_found"):
                    raise RuntimeError(f"Room.program({h}): {_room_error(ans)}")
            if not data:
                continue
            hrow = holders.get(h) or {}
            out[h] = {
                "program": data,
                "lifecycle": data.get("lifecycle"),
                "paused_until": data.get("paused_until"),
                "shows": data.get("shows"),
                "title": data.get("title") or data.get("name"),
                "kind": data.get("kind"),
                "holder": hrow,
                "active_sessions": tuple(data.get("active_sessions") or ()),
            }
        return out
    finally:
        if owned:
            opened.store.close()


def job_kind(lead, launched=frozenset()) -> str:
    return "forklift" if lead and lead.get("id") in launched else "quick worker"


def _launched_by(lead_ids, *, room=None) -> set:
    """Every job lead ID named as `launched_by` by an open conductor in Room."""
    from engine.room import Room
    ids = {sid for sid in (lead_ids or ()) if isinstance(sid, str) and sid}
    if not ids:
        return set()
    owned = room is None
    opened = Room.open() if owned else room
    try:
        ans = _require_room_ok(opened.open_sessions(role="conductor"), "Room.open_sessions(conductor)")
        return {row["launched_by"] for row in ans.get("items") or ()
                if isinstance(row, dict) and row.get("launched_by") in ids}
    finally:
        if owned:
            opened.store.close()


def _room_card(opened, handle: str) -> dict | None:
    ans = opened.card(handle)
    if not isinstance(ans, dict):
        raise RuntimeError(f"Room.card({handle}): no answer")
    if ans.get("ok") is False or ans.get("error"):
        if _room_error_code(ans) == "not_found":
            return None
        raise RuntimeError(f"Room.card({handle}): {_room_error(ans)}")
    data = ans.get("data")
    return data if isinstance(data, dict) else None


def _classify_program(info: dict | None, card: dict | None, *, busy: list, now_s: float) -> tuple[str, str]:
    lifecycle = str((info or {}).get("lifecycle") or "").strip().lower()
    paused_until = (info or {}).get("paused_until")
    if lifecycle == "paused" or (isinstance(paused_until, (int, float)) and paused_until > now_s):
        return "paused", "paused"
    if lifecycle == "sealed":
        return "finished", "sealed"
    shows = str((info or {}).get("shows") or "").strip().lower()
    if busy or shows in ("running", "busy", "starting", "recovering"):
        return "running", shows or "running"
    res_state = str(((card or {}).get("result") or {}).get("state") or "").strip().lower()
    if res_state in ("halted", "stuck", "kept", "needs_you"):
        return "needs_you", res_state
    if shows == "attention":
        return "needs_you", "attention"
    return "finished", res_state or lifecycle or shows or "idle"


# @beacon[
#   id=oc-view-now@program_rows,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,
#   kind=ast,
#   comment=Classify NOW rows strictly from Room.programs, Room.seat_holders, Room.card, Room.marks, and Room session rows with visible error propagation.,
# ]
def program_rows(window: Window, *, cards=None, now_ms=None, room=None) -> list[Row]:
    """Classify logical entries strictly from Room facts; Room/MarkStore errors propagate visibly."""
    from engine.room import Room
    shared = room if room is not None else (getattr(window, "room", None) or {}).get("room")
    owned = shared is None
    if owned:
        shared = Room.open()
    try:
        now_ms = now_ms or time.time() * 1000
        now_s = now_ms / 1000.0
        room_active = set((getattr(window, "room", None) or {}).get("active") or ())
        by_id = {s["id"]: s for s in window.sessions if isinstance(s, dict) and s.get("id")}

        prog_groups: dict[str, list[dict]] = {}
        standalone: list[dict] = []
        for s in window.sessions:
            if not isinstance(s, dict) or not s.get("id"):
                continue
            prog = program_handle(s.get("program") or _meta(s).get("program"))
            if prog:
                prog_groups.setdefault(prog, []).append(s)
            else:
                standalone.append(s)

        prog_handles = sorted(prog_groups)
        execution = _program_execution(prog_handles, room=shared)
        lead_ids = [s["id"] for s in standalone]
        launched = _launched_by(lead_ids, room=shared)

        rows: list[Row] = []
        for handle in prog_handles:
            members = prog_groups[handle]
            info = execution.get(handle)
            card = cards.load(_core_of(handle)) if cards is not None and hasattr(cards, "load") else _room_card(shared, handle)
            holder = (info or {}).get("holder") or {}
            cid = holder.get("holder") or holder.get("session_id") or holder.get("session")
            conductors = [s for s in members if str(s.get("role") or _meta(s).get("role") or "").lower() == "conductor"]
            numbers = {s["id"]: (_meta(s).get("conductor_n") or s.get("number")) for s in conductors}
            members_by_id = {s["id"]: s for s in members}
            lead = members_by_id.get(cid) or by_id.get(cid) if cid else None
            if lead is None and cid:
                pk = _pk_sessions(shared, [cid]).get(cid)
                lead = _session_from_room(pk) if pk else None
            if lead is None:
                lead = conductors[-1] if conductors else (members[0] if members else None)
            number = holder.get("number") or (numbers.get(lead["id"]) if lead else None)
            if isinstance(number, str) and number.isdigit():
                number = int(number)
            elif not isinstance(number, int):
                number = None
            active = set((info or {}).get("active_sessions") or ()) | room_active
            busy = [s for s in members if s["id"] in active]
            times = [((s.get("time") or {}).get("updated") or 0) for s in members]
            if lead:
                times.append((lead.get("time") or {}).get("updated") or 0)
            row_updated = max(times) if times else 0
            title = (info or {}).get("title") or (card or {}).get("title") or handle
            entry = _Entry(("program", handle), title, members, conductors, [lead] if lead else [], numbers, row_updated)
            group_kind, reason = _classify_program(info, card, busy=busy, now_s=now_s)
            sealed = str((info or {}).get("lifecycle") or "").lower() == "sealed"
            owed = list(((card or {}).get("owed") or {}).get("items") or [])
            rows.append(Row(
                entry.key, "program", handle, title, group_kind, reason, row_updated, busy, lead, number, entry,
                card, owed, sealed,
                program_kind=program_kind(card, held=(info or {}).get("kind")),
            ))

        for s in standalone:
            sid = s["id"]
            busy = [s] if sid in room_active else []
            role = str(s.get("role") or _meta(s).get("role") or "").lower()
            is_job = role in ("quick", "quick_worker", "fork", "manager_fork", "helper")
            label = s.get("title") or sid
            updated = (s.get("time") or {}).get("updated") or 0
            entry = _Entry(("job" if is_job else "session", sid), label, [s], [], [s], {}, updated)
            rows.append(Row(
                entry.key, "job" if is_job else "session", sid, label,
                "running" if busy else "finished", "", updated, busy, s, None, entry,
                first=first_activity([s]) if is_job else None,
                program_kind=job_kind(s, launched) if is_job else None,
            ))

        rows.sort(key=lambda r: (ORDER[r.group], -r.updated))
        return rows
    finally:
        if owned:
            shared.store.close()


def complete_rows(rows: list[Row], window: Window, *, verbose=False, show_all=False, cards=None, now_ms=None,
                  room=None) -> list[Row]:
    chained = [r.handle for r in rows if r.kind == "program" and (r.busy or (verbose and (r.group != "finished" or show_all)))]
    if not chained:
        return rows
    known = {s.get("id") for s in window.sessions}
    extra = {s["id"]: s for s in program_sessions(chained, window.claude_for(programs=chained), window.agy,
                                                  window=window, room=room)
             if isinstance(s, dict) and s.get("id") and s["id"] not in known}
    if not extra:
        return rows
    window.sessions.extend(extra.values())
    better = {r.handle: r for r in program_rows(window, cards=cards, now_ms=now_ms, room=room)
              if r.kind == "program" and r.handle in chained}
    return [better.get(r.handle, r) if r.kind == "program" else r for r in rows]


def lead_text(row: Row, status: dict, now_ms: float) -> str:
    """'C-172 busy' · 'C-018 idle 19h' · a job's short session id and state (engine from Room, never prefix)."""
    lead = row.lead
    if not lead:
        return "no session observed"
    sid = lead["id"]
    engine = str(lead.get("engine") or lead.get("backend") or "").lower()
    who = (f"C-{row.number:03d}" if isinstance(row.number, int) else "Conductor") if row.kind == "program" \
        else sid[:11] if engine == "claude" else sid[:12]
    if lead.get("_conductor_gone"):
        return f"{who} gone (no live Conductor)"
    state = status.get(sid)
    if state in ("UNKNOWN", "unknown"):
        return f"{who} UNKNOWN"
    if _busy(state) or state not in (None, "idle", "idle?"):
        return f"{who} {state}"
    return f"{who} idle {age((lead.get('time') or {}).get('updated'), now_ms)}"


def reach_text(row: Row) -> str | None:
    """How many sessions the program has ever had; '≥' when a source was unreadable; None when not counted."""
    if not row.agents:
        return None
    return f"{'≥' if row.agents_partial else ''}{row.agents} agent{'' if row.agents == 1 else 's'}"


def row_line(row: Row, status: dict, now_ms: float) -> str:
    """The shared compact and verbose header: who/when, short kind and compact Eastern activity range."""
    glyph = GLYPH[row.group]
    if row.kind == "program":
        parts = [f"{glyph} {row.handle} {brief(row.title, 72)}"]
        others = [s for s in row.busy if not row.lead or s["id"] != row.lead["id"]]
        facts = [row.program_kind or "kind ?", activity_text(row.first, row.updated, compact=True, short=True)]
        facts = [part for part in facts if part]
        if row.group == "running":
            parts.append(lead_text(row, status, now_ms) + (f" +{len(others)} busy" if others else ""))
            parts += facts
            if row.owed:
                parts.append(f"owed {len(row.owed)}")
            if row.markers:
                parts.append(row.markers[0] + (f" (+{len(row.markers) - 1} more sessions)" if len(row.markers) > 1 else ""))
        elif row.group in ("needs_you", "paused"):
            # paused: 'paused since Dec 5' and, for a halted card, '· halted' (its question waits on its card)
            said = " · ".join(row.reason.split(" · ")[:2 if row.group == "paused" else 1])
            parts += [said, TRIMMED if row.trimmed and not row.lead else lead_text(row, status, now_ms)]
            if row.trimmed and row.lead:
                parts.append(TRIMMED)
            if row.group == "paused" and others:
                parts.append(f"+{len(others)} busy")
            parts += facts
            if row.owed:
                parts.append(brief(_owed_line(row.owed[0]), 120) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
        else:
            state = ("done" if ((row.card or {}).get("result") or {}).get("state") == "done" else row.reason)
            age_s = age(row.updated, now_ms)
            parts += [state, age_s if age_s in ("now", "?") else f"{age_s} ago"] + ([TRIMMED] if row.trimmed else [])
            parts += facts
            if row.owed:
                parts.append("owed: " + brief(_owed_line(row.owed[0]), 80) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
        return " · ".join(parts)
    title = re.sub(r"^(?:Quick job · |Session · )+", "", row.title)
    if row.program_kind == "quick worker":
        title = re.sub(r"^▸\s*⚡\s*quick worker\s*·\s*", "", title)
    title = title.replace(" (metadata stamp)", "").strip()
    label = f"{row.program_kind or 'session'} {brief(title, 100)}" if title else (row.program_kind or "session")
    parts = [f"{glyph} {label}", lead_text(row, status, now_ms)]
    others = [s for s in row.busy if not row.lead or s["id"] != row.lead["id"]]
    if others:
        parts.append(f"+{len(others)} busy")
    if row.kind == "job":
        parts.append(activity_text(row.first, row.updated, compact=True, short=True))
    return " · ".join(parts)


@dataclass
class Selection:
    rows: list[Row]
    counts: dict
    omitted: dict


def select_rows(rows: list[Row], *, show_all=False, expanded=()) -> Selection:
    """The existing compact display policy and complete pre-omission counts, shared by both projections."""
    programs = [r for r in rows if r.kind == "program"]
    jobs = [r for r in rows if r.kind != "program"]
    counts = {g: sum(r.group == g for r in programs) for g in GLYPH}
    if not counts["paused"]:     # counted only when a program is paused: a snapshot with none reads exactly as before
        del counts["paused"]
    counts.update(jobs=len(jobs), runningJobs=sum(r.group == "running" for r in jobs))
    finished = [r for r in programs if r.group == "finished"]
    shown_finished = finished if show_all else finished[:FINISHED_SHOWN]
    shown = [r for r in rows if r.handle in expanded or
             (r.kind == "program" and (r.group != "finished" or r in shown_finished)) or
             (r.kind != "program" and (r.group == "running" or show_all))]
    hidden = [r for r in rows if r not in shown]
    return Selection(shown, counts, {"finishedPrograms": sum(r.kind == "program" for r in hidden),
                                     "idleJobs": sum(r.kind == "job" for r in hidden),
                                     "otherSessions": sum(r.kind == "session" for r in hidden)})


# @beacon[
#   id=oc-view-now@render_compact,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Text projection of the shared NOW selection: Eastern as-of clock, compact rows (short kind/time, no agent count in text) and optional expanded blocks, local cap_line omission footers, and visible UNKNOWN coverage.,
# ]
def render_compact(rows: list[Row], window: Window, spec: str, *, show_all=False, records=None, now_ms=None,
                   beyond=(), expanded=None, title=None, selection=None, omitted_expanded: int = 0) -> list[str]:
    """`expanded` maps a row's handle to its verbose block, printed in place of its line (oc.sh view -v); `title`
    replaces the window phrase for named programs. The builder can supply its already-owned selection."""
    now_ms = now_ms or time.time() * 1000
    expanded = expanded or {}
    status = display_status(window)
    selection = selection or select_rows(rows, show_all=show_all, expanded=expanded)
    counts, omitted = selection.counts, selection.omitted
    head = (f"{title or 'NOW · active in the last ' + spec} · {counts['running']} running · {counts['needs_you']} need you · "
            + (f"{counts['paused']} paused · " if counts.get("paused") else "")
            + f"{counts['finished']} finished · {counts['jobs']} Manager jobs/sessions ({counts['runningJobs']} running)"
            f" · {eastern_stamp(now_ms)}")
    lines = [head] + [f"note: {brief(n, 200)}" for n in window.notes]
    if any(value not in ("ok", "not_offered") for value in window.source_status.values()) or (
            window.source_status.get("antigravity") == "not_offered"
            and any(isinstance(s, dict) and s.get("engine") == "antigravity" for s in window.sessions)):
        lines.append("note: source coverage incomplete; counts/groups are observed only, unavailable states UNKNOWN")
    for r in selection.rows:
        if r.handle in expanded:
            lines.extend(expanded[r.handle])
        elif r.kind == "program":
            lines.append(row_line(r, status, now_ms))
            if records and records.get(r.handle):
                lines.append("    " + records[r.handle])
        else:
            lines.append(row_line(r, status, now_ms))
    if omitted_expanded:
        lines.append("  " + cap_line(omitted_expanded, flag="--all", noun="running expanded"))
    if omitted["finishedPrograms"]:
        lines.append("  " + cap_line(omitted["finishedPrograms"], flag="--all", noun="finished"))
    idle_jobs, other_sessions = omitted["idleJobs"], omitted["otherSessions"]
    if idle_jobs and other_sessions:
        lines.append("  " + cap_line(idle_jobs + other_sessions, flag="--all",
                                     noun=f"idle ({idle_jobs} jobs, {other_sessions} sessions)"))
    elif idle_jobs:
        lines.append("  " + cap_line(idle_jobs, flag="--all", noun="idle jobs"))
    elif other_sessions:
        lines.append("  " + cap_line(other_sessions, flag="--all", noun="other sessions"))
    if beyond:
        lines.append(f"  ⭐ {len(beyond)} starred program(s) halted or stuck, last active before the window: "
                     + " ".join(beyond[:8]) + (" …" if len(beyond) > 8 else "") + " (oc.sh starred)")
    return lines


def starred_beyond(rows: list[Row], cards=None, *, room=None) -> list[str]:
    """Starred programs needing Dan outside the window strictly via Room.marks / Room.program / Room.card."""
    from engine.room import Room
    owned = room is None
    opened = Room.open() if owned else room
    try:
        marks = _room_pages(lambda cursor: opened.marks(kind="star", limit=ROOM_PAGE, cursor=cursor), "Room.marks")
        listed = {_core_of(r.handle) for r in rows if r.kind == "program"}
        now_s = time.time()
        out: list[str] = []
        for mark in marks:
            subject = str(mark.get("subject") or "")
            if not subject.startswith("program:"):
                continue
            core = _core_of(subject.split(":", 1)[1])
            if core in listed:
                continue
            handle = f"[ap:{core}]"
            ans = opened.program(handle, live=False)
            if isinstance(ans, dict) and ans.get("ok") is not False and not ans.get("error"):
                info = ans.get("data") if isinstance(ans.get("data"), dict) else None
            elif _room_error_code(ans) == "not_found":
                info = None
            else:
                raise RuntimeError(f"Room.program({handle}): {_room_error(ans)}")
            card = cards.load(core) if cards is not None and hasattr(cards, "load") else _room_card(opened, handle)
            group_kind, _ = _classify_program(info, card, busy=[], now_s=now_s)
            if group_kind == "needs_you":
                out.append(handle)
        return out
    finally:
        if owned:
            opened.store.close()


# ----------------------------------------------------------------------------- verbose: messages

def newest_messages(sid: str, *, types=("assistant",), limit=SCAN, room=None, session=None) -> list[dict]:
    """Newest-first messages strictly via Room-routed engine readers (opencode_records, claude_records, agy_records)."""
    from oc_view_reports import report_messages
    msgs = report_messages(sid, room=room, session=session)
    filtered = [m for m in msgs if not types or msg_type(m) in types]
    if types is None:
        last_prose = next((i for i in range(len(filtered) - 1, -1, -1)
                           if msg_type(filtered[i]) == "assistant" and msg_text(filtered[i]).strip()), None)
        if last_prose is not None:
            opener = next((i for i in range(last_prose - 1, -1, -1) if msg_type(filtered[i]) == "user"), None)
            if opener is not None:
                keep = max(limit, len(filtered) - opener)
                return list(reversed(filtered))[:keep]
    return list(reversed(filtered))[:limit]


def tool_brief(tool: dict) -> str:
    """One readable line for a tool call: name · status · its command, path or verb and params."""
    name, inp = str(tool.get("name") or "?"), tool.get("input")
    if isinstance(inp, dict):
        what = (inp.get("command") or inp.get("filePath") or inp.get("file_path") or inp.get("pattern")
                or inp.get("url") or inp.get("query"))
        if what is None and "verb" in inp:
            what = f"{inp.get('verb')} {json.dumps(inp.get('params'), ensure_ascii=False)}"
        if what is None:
            what = json.dumps(inp, ensure_ascii=False)
    else:
        what = inp
    return f"{name} · {tool.get('status') or '?'} · {brief(what, 200)}"


def _round_of(msgs: list[dict], position: int) -> set[int]:
    """The positions of the round (oc_view_reports.rounds) that holds one message of an oldest-first list."""
    from oc_view_reports import rounds
    return next((set(group["positions"]) for group in rounds(msgs) if position in group["positions"]), {position})


def balloon(sid: str, n=CURRENT_TEXTS):
    """(newest n assistant messages with text, and every text of its newest round with text, so a reply written
    beside a tool call is never lost to a short final, oldest first; the newest tool call with its message clock
    or None). Rounds are read in the newest SCAN messages."""
    msgs = list(reversed(newest_messages(sid, types=None)))
    tool = None
    for m in reversed(msgs):
        calls = msg_tools(m)
        if calls:
            tool = (calls[-1], msg_created(m))
            break
    texts = [position for position, m in enumerate(msgs) if msg_type(m) == "assistant" and msg_text(m).strip()]
    whole = _round_of(msgs, texts[-1]) if texts else set()
    return [msgs[position] for position in texts if position in whole or position in texts[-n:]], tool


def _handoff_turn_texts(sid: str, successor_created, n=3) -> tuple[list[dict], str, int, str | None]:
    """Same as :func:`handoff_texts`, plus the typed ``error`` when the closing turn could not be resolved."""
    from oc_view_reports import handoff_turn
    msgs = list(reversed(newest_messages(sid, types=None)))
    turn = handoff_turn(msgs, successor_created)
    final = turn.final if turn.error is None else turn.error
    texts = [position for position, m in enumerate(msgs) if msg_type(m) == "assistant" and msg_text(m).strip()]
    end = (next((i for i in range(len(texts) - 1, -1, -1) if msg_text(msgs[texts[i]]) == turn.final), None)
           if turn.error is None else None)
    if end is None:
        before = [msgs[position] for position in texts if msg_created(msgs[position]) <= (successor_created or 0)]
        return before[-n:], final, turn.wakes, turn.error
    whole = _round_of(msgs, texts[end])
    start = min([i for i in range(end + 1) if texts[i] in whole] + [max(0, end - n + 1)])
    return [msgs[position] for position in texts[start:end + 1]], final, turn.wakes, None


def handoff_texts(sid: str, successor_created, n=3) -> tuple[list[dict], str, int]:
    """The previous Conductor's closing turn ending with its final message (the last text of the turn spanning its
    successor's creation, oc_view_reports.handoff_turn): every assistant text of that round, and at least
    its last n texts, oldest first; (messages, the final's text or its UNKNOWN reason, later wake-up texts). A
    handoff final alone is often just "state saved"."""
    msgs, final, wakes, _error = _handoff_turn_texts(sid, successor_created, n=n)
    return msgs, final, wakes


def first_line(text: str, width=140) -> str:
    return brief(next((line.strip() for line in str(text or "").splitlines() if line.strip()), ""), width)


# ----------------------------------------------------------------------------- verbose: one block

def _card_lines(card: dict | None, *, compact: bool = False) -> list[str]:
    if not card:
        return ["📇 no card"] if compact else ["📇 no card (oc.sh card \"[ap:CORE]\" --purpose-file F writes one)"]
    resumed = card.get("resumed_at")
    result = card.get("result")
    stale_result = bool(result and resumed and (result.get("at") or 0) < resumed)
    if compact:
        out = []
        purpose = card.get("purpose")
        if purpose and str(purpose.get("text") or "").strip():
            out.append(f"📇 Purpose: {brief(purpose.get('text'), 160)}")
        progress = card.get("progress")
        if progress and str(progress.get("text") or "").strip():
            when = clock((progress.get("at") or 0) * 1000)
            out.append(f"📇 Progress ({when}): {brief(progress.get('text'), 180)}")
        if result and str(result.get("text") or "").strip() and (not progress or not stale_result):
            state = f" · {result['state']}" if result.get("state") else ""
            stale = " · pre-resume" if stale_result else ""
            out.append(f"📇 Result{state}{stale}: {brief(result.get('text'), 160)}")
        owed = card.get("owed")
        lines = [_owed_line(i).strip() for i in (owed.get("items") or [])] if owed else []
        items = [line for line in lines if line and line.lower() != "none"]
        if items:
            out.append("📇 Owed: " + " | ".join(brief(i, 120) for i in items[:3]) + (f" (+{len(items) - 3})" if len(items) > 3 else ""))
        return out
    out = []
    for key in ("purpose", "progress", "result", "reports", "owed"):
        part = card.get(key)
        if not part:
            continue
        stamp = " · ".join(str(x) for x in (clock((part.get("at") or 0) * 1000), part.get("by"),
                                             f"rev {part['rev']}" if part.get("rev", 1) > 1 else None,
                                             part.get("state")) if x)
        out.append(f"📇 {key.title()} · {stamp}")
        if key == "owed":
            out.extend(f"   - {_owed_line(item)}" for item in part.get("items") or ["none"])
        elif key == "reports":
            out.extend(f"   - {_report_line(item)}" for item in part.get("items") or [])
        else:
            out.extend("   " + line for line in str(part.get("text") or "").splitlines() if line.strip())
    if stale_result:
        out.append(f"   (resumed {clock(resumed * 1000)}: this Result is older than the resume)")
    return out


def wire_time(value, *, seconds=False) -> int | None:
    """Unix milliseconds; missing, non-finite and legacy zero-as-unknown clocks become null."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return int(value * (1000 if seconds else 1))


def _message_data(m: dict, head_end) -> dict:
    original = msg_text(m)
    text = crop(original, *head_end)
    # Use the crop owner's own cleanup, not raw whitespace/control differences, to identify an actual crop.
    whole = crop(original, len(original), len(original))
    return {"at": wire_time(msg_created(m)), "text": text, "cropped": text != whole}


def _message_lines(m: dict, head_end=None) -> list[str]:
    """Text projection of an already cropped message (raw messages remain accepted for callers)."""
    m = _message_data(m, head_end) if head_end is not None else m
    lines = m["text"].splitlines() or [""]
    return [f"   [{clock(m['at'])}] {lines[0]}"] + ["      " + line for line in lines[1:] if line.strip()]


@dataclass
class ConductorDetail:
    sid: str
    number: int | None
    role: str
    status: str | None
    messages: list = field(default_factory=list)
    latest_tool: dict | None = None
    wake_texts: int = 0
    error: str | None = None
    history_error: bool = False
    final: str | None = None

    def wire(self) -> dict:
        return {"sid": self.sid, "number": self.number, "role": self.role, "status": self.status,
                "messages": self.messages, "latestTool": self.latest_tool, "wakeTexts": self.wake_texts,
                "error": self.error}


@dataclass
class ProgramDetail:
    records: str | None
    conductors: list[ConductorDetail]
    busy: list
    omitted_busy: int
    summary: dict | None

    def wire(self) -> dict:
        from oc_view_summary import summary_wire
        return {"records": self.records, "conductors": [c.wire() for c in self.conductors], "busy": self.busy,
                "omittedBusy": self.omitted_busy, "summary": summary_wire(self.summary)}


# @beacon[
#   id=oc-view-now@program_detail,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The shared verbose-material builder extends program_block's existing selection: the current Conductor's newest five texts plus its newest round whole (balloon) and latest tool, the previous Conductor's closing turn whole, at least its last three texts, ending with its handoff final (handoff_texts), with the original message crops, plus the original busy-session order and WORKER_LINES rule; errors remain data and neither projection fetches histories independently.,
# ]
def program_detail(row: Row, window: Window, *, records=None, summary=None) -> ProgramDetail:
    """Collect the existing verbose block's material once, without rendering text or classifying another status."""
    e = row.entry
    conductors = list(getattr(e, "conductors", []) or [])
    leads = conductors[-2:] if conductors else ([row.lead] if row.lead else [])
    current = leads[-1] if leads else None
    items = []
    for lead in leads:
        previous = lead is not current
        item = ConductorDetail(lead["id"], getattr(e, "numbers", {}).get(lead["id"]) if previous else row.number,
                               "previous" if previous else "current", session_status(window, lead["id"]))
        try:
            if previous:
                texts, item.final, item.wake_texts, handoff_error = _handoff_turn_texts(
                    lead["id"], (current.get("time") or {}).get("created"))
                item.messages = [_message_data(m, FINAL_CROP if i == len(texts) - 1 else TEXT_CROP)
                                 for i, m in enumerate(texts)]
                if handoff_error:
                    item.error = handoff_error
            else:
                texts, tool = balloon(lead["id"])
                item.messages = [_message_data(m, TEXT_CROP) for m in texts]
                if tool and (not texts or tool[1] >= msg_created(texts[-1])):
                    item.latest_tool = {"at": wire_time(tool[1]), "text": tool_brief(tool[0])}
        except Exception as error:  # noqa: BLE001 — one unreadable history never stops either projection
            item.error, item.history_error = brief(error, 160), True
        items.append(item)
    others = sorted((s for s in row.busy if s["id"] not in {x["id"] for x in leads}),
                    key=lambda s: -((s.get("time") or {}).get("updated") or 0))
    busy = []
    for s in others[:WORKER_LINES]:
        latest_error = None
        try:
            newest = next((msg_text(m) for m in newest_messages(s["id"], limit=60) if msg_text(m).strip()), "")
        except Exception as error:  # noqa: BLE001 — record failure explicitly instead of hiding it
            newest, latest_error = "", brief(error, 160) or type(error).__name__
        busy.append({"sid": s["id"], "title": s.get("title") or "", "agent": s.get("agent"),
                     "role": s.get("role") or _meta(s).get("kind") or "worker", "status": session_status(window, s["id"]),
                     "updatedAt": wire_time((s.get("time") or {}).get("updated")),
                     "latestText": first_line(newest, 120) if newest else None,
                     "latestError": latest_error})
    return ProgramDetail((records or {}).get(row.handle) or None, items, busy,
                         max(0, len(others) - WORKER_LINES), summary)


# @beacon[
#   id=oc-view-now@program_block,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Text-only projection of program_detail's shared verbose material without 96-char bars: single-program -v keeps the full card, summary, current and previous Conductor messages; multi-program all-program -v (compact=True) prints one-line Purpose/Progress/Result/Owed, current Conductor's newest 2 compact messages, and capped busy lines.,
# ]
def program_block(row: Row, window: Window, *, records=None, summary=None, now_ms=None, detail=None,
                  compact: bool = False, show_records: bool = True) -> list[str]:
    """Render shared detail; standalone callers delegate collection to the same program_detail owner."""
    now_ms = now_ms or time.time() * 1000
    status = display_status(window)
    detail = detail if detail is not None else program_detail(row, window, records=records,
                                                            summary=summary if isinstance(summary, dict) else None)
    lines = ["", row_line(row, status, now_ms)]
    if detail.records and (show_records or not compact):
        lines.append(detail.records)
    if row.kind == "program":
        lines += _card_lines(row.card, compact=compact)
    if isinstance(summary, list):
        lines += summary
    elif detail.summary:
        from oc_view_summary import summary_lines
        lines += summary_lines(detail.summary)
    # The wire retains oldest-first identity order; the established text prints current before previous.
    for c in reversed(detail.conductors):
        if compact and c.role != "current":
            continue
        if compact:
            label = f"C-{c.number:03d}" if row.kind == "program" and isinstance(c.number, int) else "Lead"
            if c.history_error:
                lines.append(f"{label} ({c.sid[:12]}) {c.status or 'UNKNOWN'} · messages unavailable: {c.error}")
                continue
            shown_msgs = c.messages[-COMPACT_CURRENT_TEXTS:]
            if shown_msgs or c.latest_tool:
                lines.append(f"{label} ({c.sid[:12]}) {c.status or 'UNKNOWN'}:")
                for m in shown_msgs:
                    trimmed = {"at": m["at"], "text": crop(m["text"], *COMPACT_TEXT_CROP)}
                    lines += _message_lines(trimmed)
                if c.latest_tool:
                    lines.append(f"   tool [{clock(c.latest_tool['at'])}]: {brief(c.latest_tool['text'], 120)}")
            continue
        if c.role == "current":
            label = f"Conductor -{c.number:03d}" if row.kind == "program" and isinstance(c.number, int) else "Lead session"
            head = f"{label} · {c.sid} · {c.status or 'UNKNOWN'} · "
            if c.history_error:
                lines.append(head + f"messages unavailable: {c.error}")
                continue
            lines.append(head + f"its newest {len(c.messages)} assistant messages, oldest first:")
        else:
            label = f"Conductor -{c.number:03d}" if isinstance(c.number, int) else "Previous Conductor"
            if c.history_error:
                lines.append(f"{label} (previous) · {c.sid} · final message unavailable: {c.error}")
                continue
            lines.append(f"{label} (previous) · {c.sid} · {c.status or 'UNKNOWN'} · "
                         f"its last {len(c.messages)} assistant messages, ending with its handoff-turn final"
                         + (f" (+{c.wake_texts} later wake-up texts)" if c.wake_texts else "") + ":")
            if not c.messages:
                lines.append("   " + brief(c.final, 200))
        for m in c.messages:
            lines += _message_lines(m)
        if c.latest_tool:
            lines.append(f"   latest tool call [{clock(c.latest_tool['at'])}]: {c.latest_tool['text']}")
    if detail.busy or detail.omitted_busy:
        total_busy = len(detail.busy) + detail.omitted_busy
        if compact:
            shown_busy = detail.busy[:COMPACT_WORKER_LINES]
            omitted_busy = total_busy - len(shown_busy)
            lines.append(f"Busy ({total_busy}):")
            for s in shown_busy:
                tail = (f" · “{brief(s['latestText'], 80)}”" if s["latestText"]
                        else " · messages unavailable" if s.get("latestError") else "")
                lines.append(f"   {s['sid'][:12]} · {s['status'] or 'UNKNOWN'} · {s['agent'] or s['role'] or '?'}"
                             f" · {brief(s['title'], 65)}" + tail)
        else:
            omitted_busy = detail.omitted_busy
            lines.append(f"Busy sessions ({total_busy}):")
            for s in detail.busy:
                tail = (f" · “{s['latestText']}”" if s["latestText"]
                        else f" · messages unavailable: {brief(s['latestError'], 120)}" if s.get("latestError") else "")
                lines.append(f"   {s['sid'][:14]} · {s['status'] or 'UNKNOWN'} · {s['role']}/{s['agent'] or '?'}"
                             f" · {brief(s['title'], 90)}" + tail)
        if omitted_busy:
            lines.append("   " + cap_line(omitted_busy, flag="--all", noun="busy"))
    return lines


# ----------------------------------------------------------------------------- the entry point

def mark_relays(rows: list[Row]):
    """One proxy read for busy OpenCode sessions (engine from Room, never prefix)."""
    from oc_relay_marker import relay_marker
    from oc_running import proxy_states
    if not any(s for r in rows for s in r.busy if str(s.get("engine") or "").lower() == "opencode"):
        return None
    proxy = proxy_states()
    for r in rows:
        r.markers = [m for m in (relay_marker(proxy, s["id"]) for s in r.busy
                                 if str(s.get("engine") or "").lower() == "opencode") if m]
    return proxy


def _named_row(handle: str, cards=None, *, room=None) -> Row:
    """A named program with no open session in sight: read strictly from Room.program and Room.card."""
    from engine.room import Room
    owned = room is None
    opened = Room.open() if owned else room
    try:
        ans = opened.program(handle, live=False)
        if isinstance(ans, dict) and ans.get("ok") is not False and not ans.get("error"):
            info = ans.get("data") if isinstance(ans.get("data"), dict) else None
        elif _room_error_code(ans) == "not_found":
            info = None
        else:
            raise RuntimeError(f"Room.program({handle}): {_room_error(ans)}")
        card = cards.load(_core_of(handle)) if cards is not None and hasattr(cards, "load") else _room_card(opened, handle)
        group_kind, reason = _classify_program(info, card, busy=[], now_s=time.time())
        title = (info or {}).get("title") or (card or {}).get("title") or "name unavailable"
        sealed = str((info or {}).get("lifecycle") or "").lower() == "sealed"
        return Row(
            ("program", handle), "program", handle, title, group_kind,
            reason + " · no session observed", 0, [], None, None, None, card,
            list(((card or {}).get("owed") or {}).get("items") or []), sealed,
            program_kind=program_kind(card, held=(info or {}).get("kind")),
        )
    finally:
        if owned:
            opened.store.close()


def history_sources(*, room=None) -> tuple[dict, dict, str | None]:
    """History's archived program units (labelled historical) and Room.programs() titles."""
    from engine.room import Room
    from oc_view_find import read_history
    history, problem = read_history()
    owned = room is None
    opened = Room.open() if owned else room
    try:
        prog_rows = _room_pages(
            lambda cursor: opened.programs(include_sealed=True, limit=ROOM_PAGE, cursor=cursor),
            "Room.programs",
        )
        roots = {
            _core_of(r.get("program") or r.get("handle") or r.get("id")): {
                "title": r.get("title") or r.get("name") or "",
                "kind": r.get("kind"),
                "lifecycle": r.get("lifecycle"),
            }
            for r in prog_rows if (r.get("program") or r.get("handle") or r.get("id"))
        }
    finally:
        if owned:
            opened.store.close()
    return history, roots, problem


# @beacon[
#   id=oc-view-now@history_rows,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Apply History's archived program titles and trimmed rows using Room.programs() and Room.card().,
# ]
def history_rows(rows: list[Row], cut_ms: float | None, window: Window, *, cards=None, room=None) -> list[Row]:
    """Apply History's names and trimmed programs in NOW order using Room facts only."""
    from engine.room import Room
    history, roots, problem = history_sources(room=room)
    window.history = history or {}
    if problem:
        window.notes.append(problem)
    listed = {_core_of(r.handle): r for r in rows if r.kind == "program"}
    if not history:
        return rows
    added = [core for core, h in history.items() if cut_ms is not None and core not in listed
             and (h.get("last") or 0) >= cut_ms and h.get("conversations") and h.get("trimmed", 0) >= h["conversations"]]
    for core, row in listed.items():
        h = history.get(core) or {}
        last = h.get("last") or 0
        title = (roots.get(core) or {}).get("title") or h.get("title")
        if row.title == "name unavailable" and title and title != "(untitled)":
            row.title = title
        started = [(s.get("time") or {}).get("created") or 0 for s in getattr(row.entry, "members", None) or []]
        trimmed_all = bool(h.get("conversations") and h.get("trimmed", 0) >= h["conversations"])
        row.trimmed = trimmed_all and not row.busy and all(at <= last + 60_000 for at in started)
        row.updated = row.updated or last
    if not added:
        return rows
    owned = room is None
    opened = Room.open() if owned else room
    try:
        extra_rows: list[Row] = []
        for core in added:
            handle = f"[ap:{core}]"
            h = history[core]
            info = roots.get(core) or {}
            card = cards.load(core) if cards is not None and hasattr(cards, "load") else _room_card(opened, handle)
            group_kind, reason = _classify_program(info, card, busy=[], now_s=time.time())
            title = info.get("title") or (card or {}).get("title") or h.get("title") or "(untitled)"
            sealed = str(info.get("lifecycle") or "").lower() == "sealed"
            extra_rows.append(Row(
                ("program", handle), "program", handle, title, group_kind, reason,
                h.get("last") or 0, [], None, None, None, card,
                list(((card or {}).get("owed") or {}).get("items") or []), sealed,
                trimmed=True, program_kind=program_kind(card, held=info.get("kind")),
            ))
    finally:
        if owned:
            opened.store.close()
    return sorted(rows + extra_rows, key=lambda r: (ORDER[r.group], -r.updated))


# @beacon[
#   id=oc-view-now@program_reach,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Set each program row's kind, agent count, and first activity strictly from Room.program_kind and observed Room/History session counts.,
# ]
def program_reach(rows: list[Row], window: Window, *, room=None) -> None:
    """Set agent count, earliest activity, and program kind strictly from Room + History."""
    programs = [r for r in rows if r.kind == "program"]
    if not programs:
        return
    fill_kinds(programs, room=room)
    for r in programs:
        members = getattr(r.entry, "members", None) or []
        hist = (window.history or {}).get(_core_of(r.handle)) or {}
        hist_count = hist.get("conversations") if isinstance(hist.get("conversations"), int) else 0
        count = max(len(members), hist_count) if (members or hist_count) else None
        r.agents = count
        r.first = first_activity(members, hist.get("first"))
        r.agents_partial = any(window.source_status.get(b) == "unavailable" for b in ("opencode", "claude", "antigravity"))


@dataclass
class NowSnapshot:
    as_of: float
    spec: str
    programs: list
    show_all: bool
    window: Window
    rows: list[Row]
    selection: Selection
    records: dict
    records_requested: bool
    details: dict[str, ProgramDetail]
    beyond: list
    error: str | None = None
    omitted_expanded: int = 0


# @beacon[
#   id=oc-view-now@build_now,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Build one shared NOW snapshot strictly from one opened Room (Room.open_sessions, Room.sessions_born, Room.programs, Room.card, Room.marks) plus History (labelled historical) with visible error propagation.,
# ]
async def build_now(args) -> NowSnapshot:
    """Build one NOW observation strictly from Room and History."""
    from engine.room import Room
    spec = args.since or WINDOW
    seconds = window_seconds(spec)
    now_ms = time.time() * 1000
    programs = [program_handle(p) or p for p in (args.program or [])]
    omitted_expanded = 0
    room = Room.open()
    try:
        window = window_inventory(now_ms - seconds * 1000, programs=programs, room=room)
        rows = program_rows(window, now_ms=now_ms, room=room)
        if not programs:
            rows = complete_rows(rows, window, verbose=args.verbose, show_all=args.all, now_ms=now_ms, room=room)
        if programs:
            found = {r.handle: r for r in rows if r.kind == "program"}
            rows = history_rows([found.get(h) or _named_row(h, room=room) for h in programs], None, window, room=room)
            targets = rows
        else:
            rows = history_rows(rows, now_ms - seconds * 1000, window, room=room)
            if args.verbose:
                if args.all:
                    targets = [r for r in rows if r.kind == "program"]
                else:
                    needs = [r for r in rows if r.kind == "program" and r.group == "needs_you"]
                    running = [r for r in rows if r.kind == "program" and r.group == "running"]
                    run_limit = max(VERBOSE_MIN_RUNNING, VERBOSE_SHOWN - len(needs))
                    shown_running, _ = cap_list(running, run_limit)
                    omitted_expanded = len(running) - len(shown_running)
                    chosen = {r.handle for r in needs} | {r.handle for r in shown_running}
                    targets = [r for r in rows if r.kind == "program" and r.handle in chosen]
            else:
                targets = []
        program_reach(rows, window, room=room)
        beyond = [] if programs else starred_beyond(rows, room=room)
    finally:
        room.store.close()
    proxy = mark_relays(rows)
    records = {}
    if (args.records or targets) and not args.no_workflowy:
        from oc_view import read_program_records
        listed = select_rows(rows, show_all=args.all or bool(programs), expanded=[r.handle for r in targets]).rows
        shown = [r.handle for r in rows if r.kind == "program" and
                 (r in targets or (args.records and r in listed))]
        records, notes = await read_program_records(shown)
        window.notes.extend(notes)
    summaries = {}
    if targets and getattr(args, "summary", True):
        from oc_view_summary import summarize_rows
        summaries = await asyncio.to_thread(
            summarize_rows, targets, window, model=getattr(args, "summary_model", None), records=records,
            structured=True, hint=getattr(args, "hint", None),
            refresh=getattr(args, "refresh", False),
            json_mode=getattr(args, "json", False),
            research_agent=getattr(args, "research_agent", None),
            wait=getattr(args, "wait", None) is not None,
            standalone=getattr(args, "standalone", False),
            tools=getattr(args, "tools", None),
            answer_agent=getattr(args, "answer_agent", None),
            helper_agent=getattr(args, "helper_agent", None),
            check_model=getattr(args, "check_model", None),
            combiner_model=getattr(args, "combiner_model", None),
            **({"collected": args.collected_standing} if getattr(args, "collected_standing", None) else {}),
            **({"prompt_author": True} if getattr(args, "prompt_author", False) else {}),
            keep_under=getattr(args, "keep_under", None),
            **({"operation_id": args.operation_id}
               if getattr(args, "operation_id", None) is not None else {}),
            programless=bool(getattr(args, "programless", False)),
            exclusions=getattr(args, "exclusions", None),
        )
    elif targets:
        from oc_view_summary import model_choice, summary_result
        model, effort = model_choice(getattr(args, "summary_model", None))
        summaries = {r.handle: summary_result("disabled", model=model, effort=effort) for r in targets}
    details = {r.handle: program_detail(r, window, records=records, summary=summaries.get(r.handle)) for r in targets}
    from oc_relay_marker import relay_footer
    window.notes.extend(line.removeprefix("note: ") for line in relay_footer([m for r in rows for m in r.markers], proxy))
    return NowSnapshot(now_ms, spec, programs, bool(args.all), window, rows,
                       select_rows(rows, show_all=args.all or bool(programs), expanded=details),
                       records, bool(args.records), details, beyond,
                       omitted_expanded=omitted_expanded)


def render_now(snapshot: NowSnapshot) -> list[str]:
    """The established text layout, entirely projected from the same snapshot as the wire envelope."""
    multi = not bool(snapshot.programs)
    expanded = {r.handle: program_block(r, snapshot.window, now_ms=snapshot.as_of, detail=snapshot.details[r.handle],
                                        compact=multi, show_records=snapshot.records_requested or not multi)
                for r in snapshot.rows if r.handle in snapshot.details}
    return render_compact(snapshot.rows, snapshot.window, snapshot.spec,
                          records=snapshot.records if snapshot.records_requested else None, now_ms=snapshot.as_of,
                          beyond=snapshot.beyond, expanded=expanded, selection=snapshot.selection,
                          title=("PROGRAM VIEW · " + " ".join(snapshot.programs)) if snapshot.programs else None,
                          omitted_expanded=snapshot.omitted_expanded)


def card_wire(card: dict | None) -> dict | None:
    """Project the existing card without inventing another status or result freshness store."""
    if not card:
        return None
    out = {"purpose": None, "progress": None, "result": None, "owed": None, "resumedAt": wire_time(card.get("resumed_at"), seconds=True)}
    for key in ("purpose", "progress", "result", "owed"):
        part = card.get(key)
        if part:
            item = {"by": part.get("by"), "at": wire_time(part.get("at"), seconds=True)}
            item.update({"items": list(part.get("items") or [])} if key == "owed" else {"text": part.get("text") or ""})
            if key == "result":
                item["state"] = part.get("state")
            out[key] = item
    return out


def entry_wire(row: Row, snapshot: NowSnapshot) -> dict:
    lead = row.lead
    last = wire_time(row.updated)
    return {"kind": row.kind, "handle": row.handle, "title": row.title, "group": row.group, "reason": row.reason,
            "updatedAt": last, "sealed": row.sealed, "owed": list(row.owed),
            "markers": list(row.markers) + ([TRIMMED] if row.trimmed else []), "busyCount": len(row.busy),
            "agentCount": row.agents, "programKind": row.program_kind,
            "firstAt": wire_time(row.first), "lastAt": last,
            "firstAtEt": eastern_stamp(row.first), "lastAtEt": eastern_stamp(last),
            "lead": {"sid": lead["id"], "number": row.number, "status": session_status(snapshot.window, lead["id"]),
                     "updatedAt": wire_time((lead.get("time") or {}).get("updated"))} if lead else None,
            "card": card_wire(row.card),
            "detail": snapshot.details[row.handle].wire() if row.handle in snapshot.details else None}


# @beacon[
#   id=oc-view-now@snapshot_wire,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=U56 Boom v1 machine projection of the shared snapshot: fixed schema millisecond clocks complete pre-omission counts display membership and summary provenance; unavailable coverage stays qualified partial or error and never becomes a successful empty list.,
# ]
def snapshot_wire(snapshot: NowSnapshot) -> dict:
    """One UTF-8 JSON object's data; this projection performs no reads, formatting scrape or model calls."""
    sources = snapshot.window.source_status
    missing = [name for name, status in sources.items() if status not in ("ok", "not_offered")]
    if (sources.get("antigravity") == "not_offered" and "antigravity" not in missing
            and any(isinstance(s, dict) and s.get("engine") == "antigravity"
                    for s in snapshot.window.sessions)):
        missing.append("antigravity")
    history_errors = [c.error for d in snapshot.details.values() for c in d.conductors if c.error]
    usable = any(status == "ok" for status in sources.values()) or bool(snapshot.window.sessions) or any(r.card for r in snapshot.rows)
    status = "error" if snapshot.error or not usable else "partial" if missing or history_errors else "ok"
    error = snapshot.error
    notes = list(snapshot.window.notes)
    notes.extend(note for d in snapshot.details.values() for note in (d.summary or {}).get("notes") or []
                 if note not in notes)
    if missing:
        error = error or "Core observation incomplete: " + ", ".join(missing) + " unavailable"
        notes.append("Source coverage incomplete; counts and groups describe observed rows only, unavailable states UNKNOWN")
    if history_errors:
        error = error or "Some Conductor history or handoff evidence is unavailable"
    if snapshot.records_requested:
        # Compact detail must remain null. Explicit --records pointers therefore travel as diagnostic notes.
        notes.extend(f"{r.handle} {snapshot.records[r.handle]}" for r in snapshot.selection.rows
                     if r.handle in snapshot.records and r.handle not in snapshot.details)
    match = WINDOW_RE.fullmatch(snapshot.spec.strip())
    spec = f"{float(match.group(1)):g}{match.group(2).lower() or 'h'}" if match else snapshot.spec
    return {"schemaVersion": 1, "mode": "program" if snapshot.programs else "list", "asOf": wire_time(snapshot.as_of),
            "since": spec, "all": snapshot.show_all, "status": status, "sourceStatus": dict(sources), "notes": notes,
            "counts": snapshot.selection.counts, "omitted": snapshot.selection.omitted, "starredBeyond": list(snapshot.beyond),
            "entries": [entry_wire(r, snapshot) for r in snapshot.selection.rows], "error": error}


# @beacon[
#   id=oc-view-now@pending_builds,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Selects active standing account checks or builds for --wait even on a matching cache hit; a tool question still waits only when the requested answer is missing or explicitly refreshed.,
# ]
def pending_builds(snapshot, *, refresh=False) -> list:
    """Return (program, runId) pairs to wait on, including a standing account's freshness probe and a stored question
    answer's update (its records checked, then brought up to date: cache.updating, [ap:NO3P6I] §1.8)."""
    from oc_view_run import TERMINAL
    pending = []
    for detail in snapshot.details.values():
        summary = detail.summary or {}
        run = summary.get("update") or {}
        if not run.get("runId") or run.get("state") in TERMINAL:
            continue
        cache = summary.get("cache") or {}
        if refresh or summary.get("mode") == "summary" or not cache.get("focusMatched") or cache.get("updating"):
            pending.append((run.get("program"), run["runId"]))
    return pending


def identify_manager_caller(env=None, *, room=None) -> dict | None:
    """Identify a Manager caller strictly from I-3 session_identity + Room.session(S) (zero transcript scraping,
    zero proximity heuristic, zero doorbell/host polling)."""
    from engine.identity import IdentityRefused, session_identity
    from engine.room import Room

    try:
        sid = session_identity(os.environ if env is None else env)
    except IdentityRefused:
        return None
    owned = room is None
    opened = Room.open() if owned else room
    try:
        ans = opened.session(sid, live=False)
        if not isinstance(ans, dict) or ans.get("ok") is False or ans.get("error"):
            if _room_error_code(ans) == "not_found":
                return None
            raise RuntimeError(f"Room.session({sid}): {_room_error(ans)}")
        data = ans.get("data") if isinstance(ans.get("data"), dict) else {}
        role = str(data.get("role") or "").strip().lower()
        if role != "manager":
            return None
        return {
            "session_id": sid,
            "role": role,
            "engine": str(data.get("engine") or "").strip().lower() or "not recorded",
        }
    finally:
        if owned:
            opened.store.close()


def _background_hint(engine: str | None) -> str:
    eng = str(engine or "").strip().lower()
    if eng == "claude":
        return "in the background (run_in_background: true)"
    if eng == "antigravity":
        return "in the background (WaitMsBeforeAsync: 500, IsDaemon: false)"
    if eng == "opencode":
        return "in the background (background: true)"
    return "in the background"


def rewait_line(state: str, command: str, manager: dict | None = None) -> str:
    """The ⏳ re-wait line using Room.session(S).engine strictly."""
    if manager is None:
        return (f"⏳ {state}. Wait again, never resending the question: "
                f"`{command} --wait`. A Manager runs that line in the background.")
    how = _background_hint(manager.get("engine"))
    return (f"⏳ {state}. Wait again in the background, never resending the question: "
            f"start `{command} --wait` {how}, answer Dan meanwhile and read its outcome when it returns.")


def wait_on_line(pending, manager: dict | None = None) -> str:
    from published_source import stable_entry
    runs = " ".join(f"--wait-on {run_id}" for _, run_id in pending)
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    return rewait_line("Still building", f"bash {launcher} view {runs}", manager)


# @beacon[
#   id=oc-view-now@run_now,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Collect and project NOW text or JSON strictly from Room; waits delegate to oc_view_run.await_boom_runs (Unit 2 Room.await_boom_runs, zero deadline or sleep) and surface both 'failed' and 'cancelled' terminal outcomes visibly.,
# ]
async def run_now(args) -> int:
    """Use one Room-backed observation path for both projections, delegating waits to await_boom_runs."""
    machine = getattr(args, "json", False)
    wait = getattr(args, "wait", None)
    failed: list[dict] = []
    cancelled: list[dict] = []
    try:
        with contextlib.redirect_stdout(sys.stderr) if machine else contextlib.nullcontext():
            snapshot = None
            pending = list(getattr(args, "wait_on_runs", None) or [])
            if not pending:
                snapshot = await build_now(args)
                if wait is not None:
                    pending = pending_builds(snapshot, refresh=getattr(args, "refresh", False))
            if pending:
                from oc_view_run import TERMINAL, await_boom_runs
                finished = await asyncio.to_thread(await_boom_runs, pending)
                receipts = [row for row in finished.values() if isinstance(row, dict)]
                if not machine:
                    failed = [run for run in receipts if run.get("state") == "failed"]
                    cancelled = [run for run in receipts if run.get("state") == "cancelled"]
                args.collected_standing = {
                    run["program"]: run.get("runId") or run.get("run_id") or run.get("id")
                    for run in receipts
                    if run.get("mode") == "summary" and run.get("state") in TERMINAL and run.get("program")
                }
                args.refresh = False
                snapshot = await build_now(args)
    except Exception as error:
        if not machine:
            if isinstance(error, ValueError):
                print(f"view: {error}")
                return 2
            raise
        window = Window([], {}, False, [], source_status={"opencode": "unavailable", "claude": "unavailable",
                                                          "antigravity": "unavailable"})
        snapshot = NowSnapshot(time.time() * 1000, args.since or WINDOW, list(args.program or []), bool(args.all),
                               window, [], select_rows([]), {}, False, {}, [], f"NOW observation failed: {brief(error, 200)}")
    envelope = snapshot_wire(snapshot)
    if machine:
        print(json.dumps(envelope, ensure_ascii=False, allow_nan=False))
        return 0 if envelope["status"] == "ok" else 2
    if failed:
        print("⚠️ boom needs attention: " + "; ".join(
            f"{run.get('runId') or run.get('run_id') or run.get('id')}: "
            f"{run.get('error') or run.get('error_detail') or 'the build ended without an answer'}"
            for run in failed
        ))
    if cancelled:
        print("⛔ boom cancelled: " + "; ".join(
            f"{run.get('runId') or run.get('run_id') or run.get('id')}: "
            f"{run.get('error') or run.get('error_detail') or 'cancelled'}"
            for run in cancelled
        ))
    print("\n".join(render_now(snapshot)))
    if failed or cancelled:
        return 4
    return 0 if envelope["status"] == "ok" else 2
