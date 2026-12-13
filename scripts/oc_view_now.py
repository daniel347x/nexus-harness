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
from session_card import LIVE_PHASES
import json
import math
import os
import re
import shlex
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from oc_client import msg_created, msg_text, msg_tools, msg_type
from oc_common import cap_line, cap_list
from oc_running import brief, metadata, program_handle
from opencode_parts import has_parts, message_parts, with_parts

DB = Path.home() / ".local/share/opencode/opencode.db"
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
API_SECONDS = 20.0           # the API listing's deadline when the database cannot be read
EASTERN = ZoneInfo("America/New_York")
# The row groups, in their order: ⏸ means paused (Dan's mark, Program Core's answer: U03 [ap:2UPBBM] §5.5) and nothing
# else; Needs you is ✋
GLYPH = {"running": "▶", "needs_you": "✋", "paused": "⏸", "finished": "✓"}
ORDER = {group: n for n, group in enumerate(GLYPH)}
TRIMMED = "📦 trimmed (in History)"   # a program whose conversations History says were all trimmed
WINDOW_RE = re.compile(r"(\d+(?:\.\d+)?)\s*([mhd]?)\Z", re.I)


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


# ----------------------------------------------------------------------------- the session window

def _connect():
    if not DB.exists():
        raise FileNotFoundError(DB)
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)


def _json(text):
    try:
        value = json.loads(text) if isinstance(text, str) else text
    except (TypeError, ValueError):
        return None
    return value


def _session(row) -> dict:
    sid, parent, title, agent, model, md, created, updated = row
    return {"id": sid, "parentID": parent, "title": title or "", "agent": agent, "model": _json(model),
            "metadata": _json(md) if isinstance(_json(md), dict) else None,
            "time": {"created": int(created or 0), "updated": int(updated or 0)}}


SESSION_COLUMNS = "id, parent_id, title, agent, model, metadata, time_created, time_updated"


def db_sessions(where: str, params: tuple) -> list[dict] | None:
    """OpenCode sessions from its own database (read-only), in the API's shape; None when it cannot be read."""
    try:
        with _connect() as con:
            rows = con.execute(f"select {SESSION_COLUMNS} from session_v2 where {where}", params).fetchall()
    except (OSError, sqlite3.Error):
        return None
    return [_session(row) for row in rows]


def api_window(cut_ms: float, deadline: float) -> list[dict]:
    """The API's newest-first listing, paged until a page reaches past the window or the deadline passes."""
    from oc_client import _query, oc_raw
    items, query = [], _query({"limit": 200})
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("OpenCode session listing deadline exceeded")
        status, parsed = oc_raw("GET", "/api/session" + query, None, remaining)
        if status >= 400:
            raise RuntimeError(f"GET /api/session → {status}")
        page = (parsed or {}).get("data") or []
        items.extend(page)
        cursor = ((parsed or {}).get("cursor") or {}).get("next")
        oldest = min((((s.get("time") or {}).get("updated") or 0) for s in page), default=0)
        if not cursor or len(page) < 200 or oldest < cut_ms:
            return [s for s in items if ((s.get("time") or {}).get("updated") or 0) >= cut_ms]
        query = _query({"cursor": cursor, "limit": 200})


@dataclass
class Window:
    sessions: list
    status: dict
    status_ok: bool
    notes: list = field(default_factory=list)
    source: str = "database"
    claude: list = field(default_factory=list)   # the Claude sessions read (claude_asked says for what; claude_for widens)
    source_status: dict = field(default_factory=dict)
    history: dict = field(default_factory=dict)  # History's program units, once read (history_rows → program_reach)
    claude_asked: dict | None = None  # {programs, since_ms} window_inventory read; None: `claude` is every Claude session
    agy: list = field(default_factory=list)      # Antigravity/Neon sessions read (index-first, bounded changes/select)
    room: dict = field(default_factory=dict)     # Room's running inventory (room_inventory): the one live verdict

    def __post_init__(self):
        if not self.source_status:
            self.source_status = {"opencode": "ok" if self.status_ok else "unavailable",
                                  "claude": "ok",
                                  "antigravity": "ok"}

    def claude_for(self, programs=(), since_ms=None) -> list:
        """`claude`, first widened to the named programs' sessions of any age and to every session active since
        `since_ms`, each asked once (oc_claude_view.inventory: inventory by program, v1's window), unless it already
        holds every Claude session (a Window built whole). A read that fails marks Claude's coverage unavailable,
        with its note: never a shorter list taken for the whole."""
        asked = self.claude_asked
        if asked is None:
            return self.claude
        from oc_claude_view import inventory, program_core
        cores = [c for c in dict.fromkeys(map(program_core, programs or ())) if c and c not in asked["programs"]]
        since = since_ms if isinstance(since_ms, (int, float)) and since_ms < asked["since_ms"] else None
        if cores or since is not None:
            window = {"window_days": (time.time() * 1000 - since) / 86_400_000 + 60 / 86400} if since is not None else {}
            got = inventory(programs=cores, **window)
            asked["programs"].update(cores)
            if since is not None:
                asked["since_ms"] = since
            if not got["ok"]:
                self.source_status["claude"] = "unavailable"
                if got["note"] and got["note"] not in self.notes:
                    self.notes.append(got["note"])
            known = {s.get("id") for s in self.claude}
            self.claude.extend(s for s in got["sessions"] if s.get("id") not in known)
        return self.claude


BUSY_STATES = frozenset({"busy", "retry", "starting", "recovering", "bg-wait"})
AGY_CHANGES_LIMIT = 200
AGY_CHANGES_MAX_PAGES = 25


def _epoch_ms(value) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return 0
    return int(value * 1000) if value < 1e11 else int(value)


# session_card.phase's vocabulary → the token the boom's rows and the App's status column already speak.
PHASE_TOKENS = {"starting": "starting", "running": "busy", "recovering": "recovering", "waiting": "bg-wait",
                "attention": "attention", "done": "idle", "gone": "gone", "unknown": "unknown"}
ROOM_PAGE = 200     # Room pages running sessions and programs 200 at a time, as oc_posture.read_view reads them


def phase_token(phase) -> str | None:
    """The display token of one canonical work phase (``session_card.phase``); None while there is none."""
    if phase in (None, ""):
        return None
    return PHASE_TOKENS.get(str(phase).lower(), "unknown")


def _index_present(room) -> bool:
    """The public Room observation owns index presence as well as typed source coverage."""
    answer = room.coverage()
    return not answer.get("error") and bool((answer.get("data") or {}).get("index_present"))


# @beacon[
#   id=oc-view-now@room_inventory,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=The one Room-backed inventory every NOW consumer shares: Room.sessions(running=True) paged whole is the live set (each session's canonical phase as its display token), Room's sessions since the window start give every shown row its own current token without a full-table walk, and the answer's per-source coverage qualifies all of it. An absent index or an unreadable store is an explicit UNKNOWN (ok False), never an empty or idle answer.,
# ]
def room_inventory(cut_ms=None, *, room=None) -> dict:
    """Room's canonical inventory for NOW, running, find and the inbox.

    → {"ok": bool, "active": {sid: Room item}, "tokens": {sid: display token}, "coverage": {source: state},
    "room": the opened Room, "notes": [...]}. ``active`` is exactly Room's ``sessions(running=True)`` page: a session is
    live because the one oracle says so, never because a backend reported it busy. With ``cut_ms``, Room's sessions
    since that window start are read too (newest first, the index's own age bound), so every session the window shows
    gets Room's own current token — a session Room's running page omits is read from its canonical phase, never
    inferred idle; one Room does not hold stays absent and reads UNKNOWN. ``ok`` is False when the keeper's index is
    absent or the store cannot answer: callers then read every liveness question UNKNOWN — never idle and never
    finished. A caller may pass its own ``Room`` (``Room.over``) so a test or a batch shares one opened store."""
    from engine.room import Room
    out = {"ok": False, "active": {}, "tokens": {}, "coverage": {}, "room": None, "notes": []}
    try:
        opened = room if room is not None else Room.open()
        out["room"] = opened
        if not _index_present(opened):
            out["notes"].append("the keeper's Meta step has not run: running sessions UNKNOWN")
            return out
        cursor, coverage = None, {}
        while True:
            page = opened.sessions(running=True, limit=ROOM_PAGE, cursor=cursor)
            coverage = page.get("coverage") or coverage
            if page.get("error"):
                out["notes"].append(f"running sessions UNKNOWN: {(page['error'] or {}).get('message') or 'unread'}")
                return out
            for note in page.get("stale") or ():
                if note not in out["notes"]:
                    out["notes"].append(note)
            for item in page.get("items") or ():
                if isinstance(item, dict) and item.get("id"):
                    out["active"][item["id"]] = item
                    out["tokens"][item["id"]] = phase_token(item.get("phase")) or "unknown"
            if not page.get("has_more"):
                break
            cursor = page["next_cursor"]
        if cut_ms is not None:
            cursor = None
            since = float(cut_ms) / 1000.0
            while True:
                page = opened.sessions(since=since, limit=ROOM_PAGE, cursor=cursor)
                coverage = page.get("coverage") or coverage
                if page.get("error"):
                    out["notes"].append(f"session window UNKNOWN: {(page['error'] or {}).get('message') or 'unread'}")
                    return out
                for item in page.get("items") or ():
                    if isinstance(item, dict) and item.get("id"):
                        out["tokens"].setdefault(item["id"], phase_token(item.get("phase")) or "unknown")
                if not page.get("has_more"):
                    break
                cursor = page["next_cursor"]
        out["coverage"] = {name: (entry.get("state") if isinstance(entry, dict) else entry)
                           for name, entry in (coverage or {}).items()}
        out["ok"] = True
        return out
    except Exception as error:  # noqa: BLE001 — an unreadable running inventory is UNKNOWN, never an empty one
        out["notes"].append(f"running sessions UNKNOWN: {brief(error, 180)}")
        return out


def _session_from_room(item: dict) -> dict:
    """One Room running item in the inventory's session shape, for a live session the native readers did not list."""
    md = {key: item.get(key) for key in ("program", "socket", "kind", "role") if item.get(key)}
    if item.get("parent"):
        md["parent_seat"] = item["parent"]
    return {"id": item["id"], "title": item.get("title") or "", "agent": item.get("agent"),
            "model": item.get("model"), "metadata": md or None,
            "time": {"created": _epoch_ms(item.get("created")),
                     "updated": _epoch_ms(item.get("recency"))}}



def _agy_session_from_card(card: dict) -> dict:
    from engine.meta.rules import agy_session
    norm = {**card, "id": card.get("id") or card.get("execution_id")}
    s = agy_session(norm)
    labels = norm.get("labels") if isinstance(norm.get("labels"), dict) else {}
    md = dict(s.get("metadata") or {})
    for key in ("launched_by", "conductor_n", "seat_role", "kind"):
        if labels.get(key) not in (None, "") and key not in md:
            md[key] = labels[key]
    if norm.get("role") and "role" not in md:
        md["role"] = norm["role"]
    s["metadata"] = md
    if norm.get("archived") or norm.get("forgotten"):
        s["archived"] = True
    if norm.get("forgotten"):
        s["forgotten"] = norm["forgotten"]
    return s


def _agy_session_from_room(data: dict) -> dict:
    """One Room session item in the Neon display shape from Room's own display fields (agent, model, launched_by,
    archived, forgotten), so a display path never imports or reads the index per session."""
    md = {"backend": "antigravity"}
    if data.get("program"):
        md["program"] = data["program"]
    socket = data.get("socket")
    if socket:
        text = str(socket)
        md["socket"] = text if text.startswith("[ap:") else f"[ap:{text}]"
    for source, target in (("kind", "kind"), ("role", "seat_role"), ("parent", "parent_seat"),
                           ("launched_by", "launched_by")):
        if data.get(source) not in (None, ""):
            md[target] = data[source]
    out = {
        "id": data["id"],
        "backend": "antigravity",
        "title": data.get("title") or "",
        "agent": data.get("agent"),
        "model": data.get("model"),
        "time": {"created": _epoch_ms(data.get("created")), "updated": _epoch_ms(data.get("recency"))},
        "metadata": {key: value for key, value in md.items() if value not in (None, "")},
    }
    if data.get("archived"):
        out["archived"] = True
    if data.get("forgotten"):
        out["forgotten"] = data["forgotten"]
    return out


def _agy_status(value: dict, *, card: bool = False) -> str | None:
    """Project indexed evidence through Meta's shared reading; card callers use canonical Room session evidence."""
    from engine.meta import _reading
    if card:
        return _agy_card_status(value)
    facts = value.get("facts") if isinstance(value.get("facts"), dict) else {}
    if (value.get("archived") or facts.get("archived") or facts.get("forgotten")
            or any(isinstance(reason, str) and reason.startswith("forgotten:") for reason in facts.get("reasons") or ())
            or value.get("phase") == "gone" or facts.get("phase") == "gone"):
        return None
    row = value
    facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
    reading = _reading(row).value
    if reading == "busy":
        return "starting" if facts.get("phase") == "starting" else "busy"
    if reading == "waiting":
        return "bg-wait"
    if reading == "attention":
        return "attention"
    if reading == "UNKNOWN":
        return "unknown"
    return None


# @beacon[
#   id=oc-view-now@_agy_card_status,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=Read one Neon compatibility status through canonical Room session evidence; the canonical phase already carries the background-wait token, tombstones remain quiet, unknown remains explicit, and no raw-record turn RPC is made.,
# ]
def _agy_card_status(card: dict) -> str | None:
    """Compatibility lookup of one canonical Neon phase, without the retired raw-record turn RPC."""
    import oc_meta
    if card.get("archived") or card.get("forgotten") or card.get("phase") == "gone":
        return None
    sid = card.get("id") or card.get("execution_id")
    try:
        with oc_meta.open_room() as room:
            answer = room.session(sid)
            return oc_meta._room_status_token(answer)
    except Exception:  # noqa: BLE001 — unread canonical evidence is not idle
        return "unknown"


def _agy_changes_call(conn, *, since: int, limit: int):
    import oc_agy
    import oc_backend
    if isinstance(conn, oc_backend.HostConnection):
        return conn.call("antigravity", operation="changes", wait=False, since=since, limit=limit)
    return oc_agy.call(conn, "changes", since=since, limit=limit)


# @beacon[
#   id=oc-view-now@agy_inventory,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,
#   kind=ast,
#   comment=Read canonical Neon sessions from bounded Room cohorts (live, window-since, named-program members or the whole backend only in the broad mode), joining exact-ID native launch metadata from one batched Room read. Bounded host changes and select discover cold candidates only when needed; the exact IDs the index lacks are read fresh after the batch. Typed coverage preserves incomplete and unavailable distinctions; native diagnostics never make a done card busy.,
# ]
def agy_inventory(*, cut_ms: float | None = None, programs=(), live_only: bool = False,
                  host=None, meta=None, room=None) -> dict:
    """Canonical Neon inventory plus exact-ID native metadata, with explicit collection coverage."""
    from engine.meta.views import coverage_state, format_coverage
    from oc_claude_view import program_core
    import oc_agy
    import oc_backend
    import oc_meta

    prog_cores = {c for c in map(program_core, programs or ()) if c}
    program_handles = [p for p in dict.fromkeys(programs or ()) if p]
    cut_s = None if cut_ms is None else float(cut_ms) / 1000.0

    def _collect(opened) -> dict:
        by_id, envelopes = {}, []

        def _drain(fetch) -> None:
            rows, pages = oc_meta._room_pages(fetch)
            envelopes.extend(pages)
            for row in rows:
                if isinstance(row, dict) and row.get("id"):
                    by_id[row["id"]] = row

        if live_only:
            _drain(lambda cursor: opened.sessions(backend="antigravity", running=True, limit=500, cursor=cursor))
        else:
            if cut_s is not None:
                _drain(lambda cursor: opened.sessions(backend="antigravity", running=True, limit=500, cursor=cursor))
                _drain(lambda cursor: opened.sessions(backend="antigravity", since=cut_s, limit=500, cursor=cursor))
            if program_handles:
                _drain(lambda cursor: opened.sessions(backend="antigravity", programs=program_handles,
                                                      limit=500, cursor=cursor))
            if cut_s is None and not program_handles:
                _drain(lambda cursor: opened.sessions(backend="antigravity", limit=500, cursor=cursor))
        cov = oc_meta._room_typed_coverage(opened, envelopes, listing=True)
        entry = cov.get("antigravity") or {}
        if coverage_state(entry) == "not_offered" and not by_id and host is None:
            return {"status": "not_offered", "sessions": [], "status_map": {}, "note": ""}
        native, discovery_problem = {}, ""
        absent = not _index_present(opened)
        if host is not None or absent or entry.get("incomplete") or coverage_state(entry) != "ok":
            try:
                conn = host if host is not None else oc_backend.connect(require_seats=False, wait=False)
                health = getattr(conn, "health", None) or {}
                changes = oc_agy.supports_operation(conn, "changes") or health.get("antigravity_feed") == 1
                select = oc_agy.supports_operation(conn, "select")
                if not changes and not select:
                    raise RuntimeError("Antigravity host does not offer changes/select")
                if changes:
                    since = 0
                    for _ in range(AGY_CHANGES_MAX_PAGES):
                        page = _agy_changes_call(conn, since=since, limit=AGY_CHANGES_LIMIT)
                        for card in page.get("rows") or ():
                            sid = card.get("id") or card.get("execution_id")
                            if isinstance(sid, str) and sid.startswith("agy-"):
                                native[sid] = card
                        if not page.get("has_more"):
                            break
                        next_since = page.get("version")
                        if next_since is None or int(next_since) <= since:
                            raise ValueError("Antigravity changes cursor did not advance")
                        since = int(next_since)
                if select:
                    for core in sorted(prog_cores):
                        for card in oc_agy.select(conn, "program", core):
                            sid = card.get("id") or card.get("execution_id")
                            if isinstance(sid, str) and sid.startswith("agy-"):
                                native[sid] = card
                missing = [sid for sid in native if sid not in by_id]
                if missing:
                    by_id.update((sid, data) for sid, data in (opened.sessions_by_id(missing) or {}).items()
                                 if isinstance(data, dict) and data.get("id"))
                    for sid in [s for s in missing if s not in by_id]:
                        answer = opened.session(sid, fresh=True, index_only=False)
                        envelopes.append(answer)
                        data = answer.get("data") or {}
                        if data.get("id"):
                            by_id[sid] = data
            except Exception as error:  # noqa: BLE001 — retain indexed lower-bound evidence
                discovery_problem = brief(error, 120)
        sessions_by_id, status_map = {}, {}
        for sid, data in by_id.items():
            source = _agy_session_from_card(native[sid]) if sid in native else _agy_session_from_room(data)
            s = oc_meta._room_native(data, source)
            tok = oc_meta._room_status_token(data)
            updated = max(int((s.get("time") or {}).get("updated") or 0), _epoch_ms(data.get("recency")))
            in_prog = program_core(data.get("program")) in prog_cores
            if live_only and tok not in BUSY_STATES:
                continue
            if not live_only and cut_ms is not None and updated < cut_ms and tok not in BUSY_STATES and not in_prog:
                continue
            sessions_by_id[sid] = s
            if tok is not None:
                status_map[sid] = tok
        cov = oc_meta._room_typed_coverage(opened, envelopes, listing=True)
        entry = cov.get("antigravity") or {}
        status = ("not_offered" if coverage_state(entry) == "not_offered" and not by_id else
                  "ok" if coverage_state(entry) == "ok" and not entry.get("incomplete") and not discovery_problem else
                  "unavailable")
        note = (f"Antigravity sessions UNKNOWN: {discovery_problem or format_coverage(entry)}"
                if status == "unavailable" else "")
        ordered = sorted(sessions_by_id.values(), key=lambda s: -((s.get("time") or {}).get("updated") or 0))
        return {"status": status, "sessions": ordered, "status_map": status_map, "note": note}

    try:
        if room is not None:
            return _collect(room)
        with oc_meta.open_room(meta=meta) as opened:
            return _collect(opened)
    except Exception as error:  # noqa: BLE001 — explicit unavailable coverage, never fabricated idle/empty
        return {"status": "unavailable", "sessions": [], "status_map": {},
                "note": f"Antigravity host unavailable ({brief(error, 120)}); Neon sessions UNKNOWN"}


def session_status(window: Window, sid: str) -> str | None:
    """One session's current token from Room's own window data (room_inventory's paged read), or None (UNKNOWN) when
    Room does not hold it. Room's running page alone is never a not-running proof — it omits unknown, closed and gone
    sessions alike — so nothing here infers idle from absence, and no backend's busy list is read.
    Room's explicit unknown token is the nullable presenter field; optional native metadata failures never erase
    a known canonical token."""
    room = getattr(window, "room", None) or {}
    if not room.get("ok"):
        return None
    token = (room.get("tokens") or {}).get(sid)
    return None if token == "unknown" else token


def display_status(window: Window) -> dict:
    """The text projection's explicit UNKNOWN tokens, without discarding an available backend."""
    return {s["id"]: session_status(window, s["id"]) or "UNKNOWN" for s in window.sessions}


# @beacon[
#   id=oc-view-now@program_sessions,
#   slice_labels=opc-basic,opc-engine,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Drain one batched Room program-member read including History before exact-ID native metadata joins across all three backends. Preserve OpenCode SQL batching, parent and socket links, lower-bound failure handles and per-backend UNKNOWN coverage without title-based membership; Neon members come from Room's own display fields, never a per-session index read.,
# ]
def program_sessions(handles, claude=(), agy=(), *, window=None, failed=None, room=None) -> list[dict]:
    """Every canonical program member, any age, joined to native metadata by exact ID."""
    from engine.meta.rules import backend_of
    handles = [h for h in dict.fromkeys(handles) if h]
    if not handles:
        return []
    import oc_meta
    from engine.meta.views import coverage_state, format_coverage, unread

    def _collect(opened) -> list[dict]:
        canonical, failures, coverage, status = {}, [], {}, {}
        try:
            rows, pages = oc_meta._room_pages(lambda cursor: opened.sessions(
                programs=handles, include_history=True, limit=500, cursor=cursor))
            canonical.update((r["id"], r) for r in rows)
            typed = oc_meta._room_typed_coverage(opened, pages, listing=True)
            coverage.update(typed)
            errors = [p.get("error") for p in pages if p.get("error")]
            if errors or unread(typed) or coverage_state(typed.get("store")) != "ok":
                failures.append([*handles])
                if window is not None:
                    reason = next((error.get("message") for error in errors
                                   if isinstance(error, dict) and error.get("message")), None)
                    if reason is None:
                        entry = typed.get("history") if typed.get("history") else typed.get("store")
                        reason = format_coverage(entry)
                    note = f"program members of any age UNKNOWN: {reason}"
                    if note not in window.notes:
                        window.notes.append(note)
            for sid, data in canonical.items():
                token = oc_meta._room_status_token(data)
                status[sid] = token or ("gone" if data.get("state") == "ended" else "idle")
        except Exception as error:  # noqa: BLE001 — failed collection is not an empty proof
            failures.append([*handles])
            coverage = {b: {"state": "silent", "why": brief(error, 120)}
                        for b in ("opencode", "claude", "antigravity")}
        members = set(canonical)
        oc_ids = sorted(s for s in members if backend_of(str(s)) == "opencode")
        cc_ids = {s for s in members if backend_of(str(s)) == "claude"}
        agy_ids = sorted(s for s in members if backend_of(str(s)) == "antigravity")
        found = []
        for start in range(0, len(oc_ids), 100):
            part = oc_ids[start:start + 100]
            rows = db_sessions(f"id in ({','.join('?' * len(part))})", tuple(part))
            if rows is None:
                failures.append(part)
                if window is not None:
                    window.source_status["opencode"] = "unavailable"
                    window.notes.append("OpenCode all-age program metadata unavailable: older sessions UNKNOWN")
            found += rows or []
        agy_pool = {s["id"]: s for s in [*(getattr(window, "agy", None) or []), *(agy or ())]
                    if isinstance(s, dict) and s.get("id")}
        agy_found = [agy_pool[sid] for sid in agy_ids if sid in agy_pool]
        agy_found.extend(_agy_session_from_room(canonical[sid]) for sid in agy_ids if sid not in agy_pool)
        for part in failures:
            if failed is not None:
                failed.append(part)
            if window is not None:
                for backend in ("opencode", "claude", "antigravity"):
                    entry = coverage.get(backend) or {}
                    if coverage_state(entry) not in ("ok", "not_offered") or entry.get("incomplete"):
                        window.source_status[backend] = "unavailable"
                        note = (f"{backend} all-age program sessions unavailable: "
                                f"{format_coverage(entry)}; older sessions UNKNOWN")
                        if note not in window.notes:
                            window.notes.append(note)
        native = {s["id"]: s for s in found + [s for s in claude if s.get("id") in cc_ids] + agy_found}
        if window is not None:
            window.status.update(status)
            room_tokens = (getattr(window, "room", None) or {}).get("tokens")
            if isinstance(room_tokens, dict):
                for sid, data in canonical.items():
                    room_tokens.setdefault(sid, phase_token(data.get("phase")) or "unknown")
        return [oc_meta._room_native(data, native.get(sid)) for sid, data in canonical.items()]

    if room is not None:
        return _collect(room)
    try:
        with oc_meta.open_room() as opened:
            return _collect(opened)
    except Exception as error:  # noqa: BLE001 — an unopenable store is a failed collection, never a raised build
        if failed is not None:
            failed.append([*handles])
        if window is not None:
            note = f"program members of any age UNKNOWN: {brief(error, 160)}"
            if note not in window.notes:
                window.notes.append(note)
            for backend in ("opencode", "claude", "antigravity"):
                window.source_status[backend] = "unavailable"
        return []


# @beacon[
#   id=oc-view-now@_room_window_rows,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=Collect the NOW window's canonical identities in one Room through its exact cohorts: every live session of any age, every session active since the cut, the native candidates' and shell owners' exact ids in one batched read, and a fresh exact probe only for an id that batch does not hold. Keep all page coverage, explicit unknown and ended states, and the known-open shell waiting overlay.,
# ]
def _room_window_rows(candidates, shells, *, cut_ms=None, room=None):
    """Collect canonical identities and phases; native candidates and shell owners supply the exact ids to verify."""
    import oc_meta
    native_ids = list(dict.fromkeys(
        [*(str(s.get("id")) for s in candidates or () if isinstance(s, dict) and s.get("id")),
         *(str(sid) for sid in shells or () if sid)]))

    def _collect(opened):
        canonical, envelopes = {}, []

        def _drain(fetch) -> None:
            rows, pages = oc_meta._room_pages(fetch)
            envelopes.extend(pages)
            for row in rows:
                if isinstance(row, dict) and row.get("id"):
                    canonical.setdefault(row["id"], row)

        _drain(lambda cursor: opened.sessions(running=True, limit=500, cursor=cursor))
        if cut_ms is not None:
            _drain(lambda cursor: opened.sessions(since=float(cut_ms) / 1000.0, limit=500, cursor=cursor))
        if native_ids:
            for sid, data in (opened.sessions_by_id(native_ids) or {}).items():
                if isinstance(data, dict) and data.get("id"):
                    canonical.setdefault(sid, data)
            for sid in [value for value in native_ids if value not in canonical]:
                answer = opened.session(sid, fresh=True, index_only=False)
                envelopes.append(answer)
                data = answer.get("data") or {}
                if data.get("id"):
                    canonical[sid] = data
        status = {}
        for sid, data in canonical.items():
            token = oc_meta._room_status_token(data)
            if (sid in (shells or ()) and data.get("backend") == "opencode" and data.get("state") == "open"
                    and data.get("phase") in ("done", "waiting")):
                token = "bg-wait"
            if token is not None:
                status[sid] = token
            elif data.get("state") == "ended":
                status[sid] = "gone"
        return canonical, status, oc_meta._room_typed_coverage(opened, envelopes, listing=True)

    if room is not None:
        return _collect(room)
    with oc_meta.open_room() as opened:
        return _collect(opened)


# @beacon[
#   id=oc-view-now@window_inventory,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,opc-data-questions,
#   kind=ast,
#   comment=Build the three-backend NOW window from one shared Room cohort union, without a second inventory drain: live, since-cut, exact native and shell IDs, and fresh probes only for missing IDs. Canonical Room phases prove work, including pre-index births; native joins supply metadata only. Preserve source coverage, named-program members and shell diagnostics.,
# ]
def window_inventory(cut_ms: float, *, programs=(), room=None) -> Window:
    """Canonical recent and running sessions with native metadata and explicit independent source coverage."""
    import oc_meta
    from engine.meta.views import coverage_state, format_coverage
    from engine.meta.rules import backend_of
    from oc_claude_view import inventory as claude_inventory
    from oc_claude_view import program_core
    from oc_client import oc_running_shells
    if room is None:
        with oc_meta.open_room() as opened:
            result = window_inventory(cut_ms, programs=programs, room=opened)
        result.room["room"] = None
        return result
    notes, source, inventory_ok = [], "database", True
    sessions = db_sessions("time_updated >= ?", (int(cut_ms),))
    if sessions is None:
        source = "api"
        try:
            sessions = api_window(cut_ms, time.monotonic() + API_SECONDS)
        except Exception as error:  # noqa: BLE001 — an unreadable inventory is said, never an empty one
            inventory_ok = False
            sessions = []
            notes.append(f"OpenCode session inventory unavailable ({brief(error, 120)}); OpenCode rows missing")
    shells_ok, shells = True, {}
    try:
        shells = oc_running_shells()
    except Exception as error:  # noqa: BLE001 — shell coverage is unknown, never an idle or live claim
        shells_ok = False
        notes.append(f"OpenCode shell registry unreadable ({brief(error, 120)}); background waits UNKNOWN")
    shared = room
    days = (time.time() * 1000 - cut_ms) / 86_400_000
    claude = claude_inventory(**({"window_days": days + 60 / 86400} if days > 0 else {"live": True}),
                              programs=list(programs or ()), faults=True)
    if claude["note"]:
        notes.append(claude["note"])
    agy = agy_inventory(cut_ms=cut_ms, programs=programs, room=shared)
    if agy["note"]:
        notes.append(agy["note"])
    native = {s["id"]: s for s in [*sessions, *claude["sessions"], *agy["sessions"]]
              if isinstance(s, dict) and s.get("id")}
    try:
        canonical, status, cov = _room_window_rows(list(native.values()), shells, cut_ms=cut_ms, room=shared)
    except Exception as error:  # noqa: BLE001 — native metadata cannot restore unavailable canonical state
        canonical, status = {}, {}
        cov = {b: {"state": "silent", "why": brief(error, 120)}
               for b in ("opencode", "claude", "antigravity")}
    room_info = {
        "ok": (cov.get("store") or {}).get("state", "ok") == "ok",
        "active": {sid: data for sid, data in canonical.items()
                   if data.get("state") in ("starting", "open") and data.get("phase") in LIVE_PHASES},
        "tokens": {sid: phase_token(data.get("phase")) or "unknown" for sid, data in canonical.items()},
        "coverage": {name: coverage_state(entry) for name, entry in cov.items()},
        "room": shared, "notes": [],
    }
    source_status = {}
    for backend in ("opencode", "claude", "antigravity"):
        entry = cov.get(backend) or {}
        source_status[backend] = ("not_offered" if coverage_state(entry) == "not_offered" else
                                  "ok" if coverage_state(entry) == "ok" and not entry.get("incomplete") else "unavailable")
        if source_status[backend] == "unavailable":
            notes.append(f"{backend} states UNKNOWN: {format_coverage(entry)}")
    if not inventory_ok or not shells_ok:
        source_status["opencode"] = "unavailable"
    if not claude["ok"]:
        source_status["claude"] = "unavailable"
    if agy["status"] == "unavailable":
        source_status["antigravity"] = "unavailable"
    every = {sid: oc_meta._room_native(data, native.get(sid)) for sid, data in canonical.items()}
    sessions = [s for sid, s in every.items()
                if ((s.get("time") or {}).get("updated") or 0) >= cut_ms or _busy(status.get(sid))]
    cc_sessions = [s for s in every.values() if backend_of(s["id"]) == "claude"]
    agy_sessions = [s for s in every.values() if backend_of(s["id"]) == "antigravity"]
    window = Window(sessions, status, source_status["opencode"] == "ok", notes, source, cc_sessions,
                    source_status,
                    claude_asked={"programs": {c for c in map(program_core, programs or ()) if c},
                                  "since_ms": cut_ms if days > 0 else time.time() * 1000},
                    agy=agy_sessions, room=room_info)
    sessions += program_sessions(programs, cc_sessions, agy_sessions, window=window, room=shared)
    for note in window.room["notes"]:
        if note not in window.notes:
            window.notes.append(note)
    known = {s.get("id") for s in sessions}
    sessions += [_session_from_room(item) for sid, item in window.room["active"].items() if sid not in known]
    unique = {}
    for s in sessions:
        if isinstance(s, dict) and s.get("id"):
            unique[s["id"]] = s
    window.sessions = list(unique.values())
    return window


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


def program_kind(card=None, held=None) -> str | None:
    """Quick or full by the one authority (spec [ap:VXED27] §5, ruling [ap:72T3YU]): the 📇 card's recorded kind
    (that test's answer at the card's last write), else Meta's typed index kind when it holds the program (``held``:
    ``oc_meta.kinds`` over ``ProgramView.kind``), else None: unknown, never a title's words or the sessions' evidence."""
    if card and card.get("kind") in ("full", "quick"):
        return card["kind"]
    return held if held in ("full", "quick") else None


# @beacon[
#   id=oc-view-now@fill_kinds,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Every program row's quick or full by the one authority (program_kind: the card's recorded kind, else Meta's): one read of Meta's index (oc_meta.kinds), and only when some row's card names no kind; what neither holds stays None (shown unknown). NOW's program_reach and posture's read_view fill their rows through it.,
# ]
def fill_kinds(rows) -> None:
    """Set ``program_kind`` on every program row: its card's, else Meta's for the rows no card names (one read of Meta's
    index, only when such a row exists), else None."""
    programs = [r for r in rows if r.kind == "program"]
    for r in programs:
        r.program_kind = program_kind(r.card)
    missing = [r.handle for r in programs if r.program_kind is None]
    if missing:
        import oc_meta
        held = oc_meta.kinds(missing)
        for r in programs:
            r.program_kind = r.program_kind or program_kind(held=held.get(r.handle))


def launchers(sessions) -> set:
    """Every session a Conductor in this snapshot names as its `launched_by` (contract [ap:NO3P6I] §2.2): an OpenCode
    or Antigravity/Neon Conductor's metadata, or a Claude Conductor's immutable host labels as this process's inventory
    read them (oc_claude_view.host_record). A join over the sessions already held: no host call."""
    from engine.meta.rules import backend_of
    from oc_claude_view import host_record
    found = set()
    for s in sessions:
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or "")
        md = metadata(s)
        record = (host_record(sid) or {}) if backend_of(sid) == "claude" else {}
        labels = record.get("labels") if isinstance(record.get("labels"), dict) else {}
        by = md.get("launched_by") or labels.get("launched_by")
        if isinstance(by, str) and by and "conductor" in (md.get("kind"), md.get("standing_role"),
                                                          labels.get("kind"), record.get("role")):
            found.add(by)
    return found


# @beacon[
#   id=oc-view-now@_program_execution,
#   slice_labels=opc-addressing,
#   kind=ast,
#   comment=Read every listed handle's canonical program answer in paged Room.programs batches, projecting turn_live quiet_since active_sessions holder and status without a second derivation; preserve UNKNOWN when no answer is readable, with an optional shared Room for one batch.,
# ]
def _program_execution(handles: list[str], *, room=None) -> dict[str, dict]:
    """Room's canonical program answers for the listed programs: ``turn_live``, ``quiet_since``,
    ``active_sessions`` and the Conductor holder, exactly as ``Room.programs`` projects them — the read that carries
    them instead of a second derivation. One paged batch: the full listing costs seconds on Dan's estate and every NOW
    invocation pays it once. An unreadable program stays absent, and its caller reads it UNKNOWN rather than idle."""
    handles = [h for h in dict.fromkeys(handles) if h]
    if not handles:
        return {}
    import oc_meta

    def _collect(opened) -> dict[str, dict]:
        rows, _pages = oc_meta._room_pages(lambda cursor: opened.programs(
            handles=handles, include_sealed=True, limit=max(500, len(handles)), cursor=cursor))
        out: dict[str, dict] = {}
        for data in rows:
            if not isinstance(data, dict) or not data.get("program"):
                continue
            out[data["program"]] = {"turn_live": data.get("turn_live"), "quiet_since": data.get("quiet_since"),
                                    "active_sessions": tuple(data.get("active_sessions") or ()),
                                    "holder": data.get("holder") or {}, "status": data.get("status"),
                                    "pause": data.get("pause") or {}, "kind": data.get("kind")}
        return out

    try:
        if room is not None:
            return _collect(room)
        from engine.room import Room
        opened = Room.open()
        try:
            return _collect(opened)
        finally:
            opened.store.close()
    except Exception:  # noqa: BLE001 — Room unreadable or a test without an index: the program reads UNKNOWN
        return {}


def job_kind(lead, launched=frozenset()) -> str:
    """Mirror the Programs pane: a Manager job that launched a program (a Conductor's launched_by names it, whatever
    its title or --forklift hint) is a forklift; every other job is a quick worker."""
    return "forklift" if lead and lead.get("id") in launched else "quick worker"


# @beacon[
#   id=oc-view-now@_launched_by,
#   slice_labels=opc-basic,opc-addressing,
#   kind=ast,
#   comment=Every job lead some Conductor of any age names as its launched_by, from one indexed Room.sessions launcher read over the few leads. An unread launch relation leaves jobs quick, never a guessed forklift.,
# ]
def _launched_by(lead_ids, *, room=None) -> set:
    """The job lead ids at least one Conductor of any age names as ``launched_by``, from one Room read."""
    ids = [sid for sid in dict.fromkeys(lead_ids or ()) if isinstance(sid, str) and sid]
    if not ids:
        return set()
    import oc_meta

    def _collect(opened) -> set:
        rows, _pages = oc_meta._room_pages(lambda cursor: opened.sessions(
            launched_by=ids, kind="conductor", limit=500, cursor=cursor))
        return {row["launched_by"] for row in rows
                if isinstance(row, dict) and row.get("launched_by") in ids}

    try:
        if room is not None:
            return _collect(room)
        with oc_meta.open_room() as opened:
            return _collect(opened)
    except Exception:  # noqa: BLE001 — an unread launch relation leaves jobs quick, never a guessed forklift
        return set()


# @beacon[
#   id=oc-view-now@program_rows,
#   slice_labels=opc-basic,opc-addressing,opc-room-api,
#   kind=ast,
#   comment=Classify NOW rows from one batched Room program projection, including pause, kind, holder and execution facts; one indexed launcher read identifies forklifts of any age. Missing native or shell coverage qualifies negative work evidence as unknown without replacing positive Room work. Preserve cards, marks, seals and display recency without a second state oracle.,
# ]
def program_rows(window: Window, *, cards=None, now_ms=None, room=None) -> list[Row]:
    """Classify logical entries once; program liveness is Room's answer, never a backend's busy list."""
    from oc_pins import SessionPins
    from engine.meta.rules import ViewEntries, backend_of, lifecycle
    from program_cards import ProgramCards, core_of, group
    import oc_seal_ledger
    import oc_meta
    shared = room if room is not None else (getattr(window, "room", None) or {}).get("room")
    if shared is None:
        with oc_meta.open_room() as opened:
            return program_rows(window, cards=cards, now_ms=now_ms, room=opened)
    now_ms = now_ms or time.time() * 1000
    cards = cards or ProgramCards()
    try:
        pins = SessionPins().all()
    except Exception:  # noqa: BLE001 — marks only refine the grouping
        pins = {}
    try:
        seals = oc_seal_ledger.read()
    except Exception:  # noqa: BLE001
        seals = {}
    inventory = ViewEntries(window.sessions)
    prog_handles = [e.key[1] for e in inventory.job_recent if e.key[0] == "program"]
    execution = _program_execution(prog_handles, room=shared)
    paused = {core_of(handle): data["pause"] for handle, data in execution.items()}
    room_active = set((getattr(window, "room", None) or {}).get("active") or ())   # Room's live session set
    by_id = {s["id"]: s for s in window.sessions if isinstance(s, dict) and s.get("id")}
    lead_ids = [((e.leads or e.members)[0].get("id")) for e in inventory.job_recent
                if e.key[0] == "job" and (e.leads or e.members)]
    launched = _launched_by(lead_ids, room=shared)
    rows = []
    for e in inventory.job_recent:
        if e.key[0] == "program":
            handle = e.key[1]
            core = core_of(handle)
            card = cards.load(core)
            life = lifecycle(seals.get(core), request=(card or {}).get("seal_request"))   # Program Core's reading
            sealed = life["sealed"]
            mark = (pins.get("program:" + core) or {}).get("mark")
            info = execution.get(handle)
            holder = info["holder"] if info else {}
            members_by_id = {s["id"]: s for s in e.members if isinstance(s, dict) and s.get("id")}
            number = int(holder.get("number") or 0) or None
            if holder.get("session"):
                cid = holder["session"]
                lead = members_by_id.get(cid) or by_id.get(cid) or {
                    "id": cid, "backend": backend_of(cid), "time": {"updated": e.updated},
                    "metadata": {"program": handle, "kind": "conductor", "conductor_n": number},
                }
            else:
                # No live holder: the newest bound session is the window's newest Conductor when the window holds it
                # (a named program reads its members of any age). A not-live holder says its session is gone; a
                # sealed, unheld or unknown one claims no death.
                lead = e.conductors[-1] if e.conductors else (e.members[0] if e.members else None)
                if lead is not None and holder.get("status") == "not_live":
                    lead = {**lead, "_conductor_gone": True}
                if number is None and lead:
                    number = e.numbers.get(lead["id"])
            if info is not None:
                active, live, quiet_since = set(info["active_sessions"]), info["turn_live"], info["quiet_since"]
                if holder.get("status") == "unknown":
                    live = None
                if live is False and any(window.source_status.get(backend_of(s["id"])) == "unavailable"
                                         for s in e.members if isinstance(s, dict) and s.get("id")):
                    live, quiet_since = None, None
            else:
                # Room holds no program answer for it: its live members are still Room's, but its whole answer is
                # unknown, so nothing is read not-live (and nothing reads stuck).
                active, live, quiet_since = room_active, None, None
            busy = [s for s in e.members if s["id"] in active]
            times = [((s.get("time") or {}).get("updated") or 0) for s in e.members if s.get("id")]
            if lead:
                times.append((lead.get("time") or {}).get("updated") or 0)
            row_updated = max(times) if times else (e.updated or 0)
            verdict, reason = group(card, live=live, quiet_since=quiet_since,
                                    sealed=life, mark=mark, pause=paused.get(core))
            title = (card or {}).get("title") or _name(e.label)
            # Need you = stopped mid-way (halted, stuck, kept). A done program whose card still owes follow-ups
            # is finished, its Owed shown on its row: the card's own needs_you also covers those. Paused is Program
            # Core's status, busy or not (a member working shows on its lead).
            if verdict == "paused":
                kind = "paused"
            elif busy or verdict == "running":
                kind = "running"
            elif verdict == "needs_you" and not reason.startswith("owed"):
                kind = "needs_you"
            else:
                kind = "finished"
            owed = list(((card or {}).get("owed") or {}).get("items") or [])
            rows.append(Row(e.key, "program", handle, title, kind, reason, row_updated, busy, lead, number, e,
                            card, owed, sealed, program_kind=program_kind(
                                card, held=info.get("kind") if info else None)))
        else:
            busy = [s for s in e.members if s["id"] in room_active]
            lead = (e.leads or e.members)[0] if (e.leads or e.members) else None
            label = e.label if e.key[0] != "session" else "Session · " + brief((lead or {}).get("title"), 110)
            job = e.key[0] == "job"
            rows.append(Row(e.key, "job" if job else "session", (lead or {}).get("id", ""), label,
                            "running" if busy else "finished", "", e.updated, busy, lead, None, e,
                            first=first_activity(e.members) if job else None,
                            program_kind=job_kind(lead, launched) if job else None))
    rows.sort(key=lambda r: (ORDER[r.group], -r.updated))
    return rows


def complete_rows(rows: list[Row], window: Window, *, verbose=False, show_all=False, cards=None, now_ms=None,
                  room=None) -> list[Row]:
    """The program rows whose Conductors are shown (every running program's lead; with -v, each expanded program's
    current and earlier Conductors) rebuilt over their sessions of any age, the entry `oc.sh view "[ap:PROG]" -v`
    reads: an idle Conductor older than the window, or a previous one, is still found. Other rows are unchanged."""
    chained = [r.handle for r in rows if r.kind == "program" and (r.busy or (verbose and (r.group != "finished" or show_all)))]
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
    """'C-172 busy' · 'C-018 idle 19h' · a job's short session id and state."""
    from engine.meta.rules import backend_of
    lead = row.lead
    if not lead:
        return "no session observed"
    sid = lead["id"]
    who = (f"C-{row.number:03d}" if isinstance(row.number, int) else "Conductor") if row.kind == "program" \
        else sid[:11] if backend_of(sid) == "claude" else sid[:12]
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
                from program_cards import owed_line
                parts.append(brief(owed_line(row.owed[0]), 120) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
        else:
            state = ("done" if ((row.card or {}).get("result") or {}).get("state") == "done" else row.reason)
            age_s = age(row.updated, now_ms)
            parts += [state, age_s if age_s in ("now", "?") else f"{age_s} ago"] + ([TRIMMED] if row.trimmed else [])
            parts += facts
            if row.owed:
                from program_cards import owed_line
                parts.append("owed: " + brief(owed_line(row.owed[0]), 80) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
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
#   comment=Text projection of the shared NOW selection: Eastern as-of clock, compact rows (short kind/time, no agent count in text) and optional expanded blocks, shared oc_common.cap_line omission footers (finished, idle jobs/sessions, all-program -v expansion caps), no More: help footer, and visible UNKNOWN coverage.,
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
            and any(isinstance(s, dict) and str(s.get("id") or "").startswith("agy-") for s in window.sessions)):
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


def starred_beyond(rows: list[Row], cards=None) -> list[str]:
    """Starred programs whose card says they need Dan but which the window did not list (local stores only)."""
    from oc_pins import SessionPins
    from engine.meta.rules import lifecycle
    from program_cards import ProgramCards, core_of, group, pauses
    import oc_seal_ledger
    try:
        pins, seals = SessionPins().all(), oc_seal_ledger.read()
    except Exception:  # noqa: BLE001
        return []
    cards = cards or ProgramCards()
    listed = {core_of(r.handle) for r in rows if r.kind == "program"}
    starred = [core_of(key.split(":", 1)[1]) for key in pins if key.startswith("program:")]
    paused = pauses([core for core in starred if core not in listed])   # a paused program's question waits: not here
    out = []
    for key, pin in sorted(pins.items(), key=lambda kv: (kv[1].get("pinned_at") or 0, kv[0])):
        if not key.startswith("program:"):
            continue
        core = core_of(key.split(":", 1)[1])
        if core in listed:
            continue
        card = cards.load(core)
        verdict, reason = group(card, live=None, quiet_since=None, mark=pin.get("mark"),
                                sealed=lifecycle(seals.get(core), request=(card or {}).get("seal_request")),
                                pause=paused.get(core))
        if verdict == "needs_you" and not reason.startswith("owed"):
            out.append(f"[ap:{core}]")
    return out


# ----------------------------------------------------------------------------- verbose: messages

def _db_messages(sid: str, types, limit: int) -> list[dict] | None:
    """Newest-first API-shaped rows, including split assistant parts through opencode_parts; None when unreadable."""
    where = "session_id = ?" + (f" and type in ({','.join('?' * len(types))})" if types else "")
    out = []
    try:
        with _connect() as con:
            rows = con.execute(f"select id, type, time_created, data from session_message where {where} "
                               "order by seq desc limit ?", (sid, *(types or ()), limit)).fetchall()
            parts_table = has_parts(con)
            for mid, mtype, created, data in rows:
                m = _json(data)
                if isinstance(m, dict):
                    m = with_parts(mtype, m, message_parts(con, mid) if parts_table and mtype == "assistant" else None)
                    m["type"] = mtype
                    m.setdefault("time", {}).setdefault("created", created)
                    out.append(m)
    except (OSError, sqlite3.Error):
        return None
    return out


def newest_messages(sid: str, *, types=("assistant",), limit=SCAN) -> list[dict]:
    """Newest-first messages across all three backends: Claude transcript, Antigravity stored events v2
    (backward-paged via oc_agy.events_tail_until), or OpenCode SQLite/API."""
    from engine.meta.rules import backend_of
    backend = backend_of(sid)
    if backend == "claude":
        from oc_claude_view import messages as claude_messages
        msgs = [m for m in claude_messages(sid) if not types or msg_type(m) in types]
        return list(reversed(msgs))[:limit]
    if backend == "antigravity":
        from oc_claude_view import agy_messages
        msgs = agy_messages(sid, tail=limit, types=types, need_user_boundary=(types is None))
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
    found = _db_messages(sid, types, limit)
    if found is not None:
        return found
    from oc_client import oc_recent_messages
    if types and len(types) == 1:
        return oc_recent_messages(sid, n=limit, type=types[0])
    return [m for m in oc_recent_messages(sid, n=limit) if not types or msg_type(m) in types]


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
        from program_cards import owed_line
        owed = card.get("owed")
        lines = [owed_line(i).strip() for i in (owed.get("items") or [])] if owed else []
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
            from program_cards import owed_line
            out.extend(f"   - {owed_line(item)}" for item in part.get("items") or ["none"])
        elif key == "reports":
            from program_cards import report_line
            out.extend(f"   - {report_line(item)}" for item in part.get("items") or [])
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
                     "role": metadata(s).get("kind") or "worker", "status": session_status(window, s["id"]),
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
    """One proxy read for the view: each busy OpenCode session's relay marker (oc_relay_marker) joins its row."""
    from engine.meta.rules import backend_of
    from oc_relay_marker import relay_marker
    from oc_running import proxy_states
    if not any(s for r in rows for s in r.busy if backend_of(s["id"]) == "opencode"):
        return None
    proxy = proxy_states()
    for r in rows:
        r.markers = [m for m in (relay_marker(proxy, s["id"]) for s in r.busy if backend_of(s["id"]) == "opencode") if m]
    return proxy


def _named_row(handle: str, cards) -> Row:
    """A named program with no session in sight: its card alone, and Program Core's pause. Nothing here proves it
    idle, so its liveness stays unknown (``group`` never reads a program without evidence as stuck)."""
    from program_cards import core_of, group, pauses
    core = core_of(handle)
    card = cards.load(core)
    verdict, reason = group(card, live=None, quiet_since=None, sealed=None, mark=None, pause=pauses([core]).get(core))
    return Row(("program", handle), "program", handle, (card or {}).get("title") or "name unavailable",
               "paused" if verdict == "paused" else
               "needs_you" if verdict == "needs_you" and not reason.startswith("owed") else "finished",
               reason + " · no session observed", 0, [], None, None, None, card,
               list(((card or {}).get("owed") or {}).get("items") or []))


def history_sources() -> tuple[dict, dict, str | None]:
    """History's program units and --find's cached root titles (oc_view_find), both local: no Workflowy call."""
    from oc_view_find import cached_roots, read_history
    history, problem = read_history()
    return history, cached_roots(), problem


# @beacon[
#   id=oc-view-now@history_rows,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=History's programs in the NOW list through --find's index (no Workflowy call): restore missing names and last activity, mark fully trimmed programs unless busy or resumed, and add otherwise unlisted fully trimmed rows active in the window. Unreadable History is one note.,
# ]
def history_rows(rows: list[Row], cut_ms: float | None, window: Window, *, cards=None) -> list[Row]:
    """Apply History's names, marks and trimmed programs in NOW order."""
    from oc_pins import SessionPins
    from oc_view_find import program_index
    from program_cards import ProgramCards, core_of
    import oc_seal_ledger
    history, roots, problem = history_sources()
    window.history = history or {}
    if problem:
        window.notes.append(problem)
    listed = {core_of(r.handle): r for r in rows if r.kind == "program"}
    if not history:
        return rows
    added = [core for core, h in history.items() if cut_ms is not None and core not in listed
             and (h.get("last") or 0) >= cut_ms and h.get("conversations") and h.get("trimmed", 0) >= h["conversations"]]
    wanted = set(added) | (set(listed) & set(history))
    if not wanted:
        return rows
    cards = cards or ProgramCards()
    try:
        seals = oc_seal_ledger.read()
    except Exception:  # noqa: BLE001 — seals and stars refine the group only
        seals = {}
    try:
        pins = SessionPins().all()
    except Exception:  # noqa: BLE001
        pins = {}
    loaded = {core: listed[core].card if core in listed else cards.load(core) for core in wanted}
    entries = {e["core"]: e for e in program_index(
        {core: history[core] for core in wanted}, {core: card for core, card in loaded.items() if card}, {},
        {core: roots[core] for core in wanted if core in roots}, seals=seals, pins=pins, roots_known=False)}
    for core, row in listed.items():
        entry, last = entries.get(core), (history.get(core) or {}).get("last") or 0
        if not entry:
            continue
        if row.title == "name unavailable" and entry["title"] != "(untitled)":
            row.title = entry["title"]
        started = [(s.get("time") or {}).get("created") or 0 for s in getattr(row.entry, "members", None) or []]
        row.trimmed = entry["trimmed"] and not row.busy and all(at <= last + 60_000 for at in started)
        row.updated = row.updated or last
    if not added:
        return rows
    rows = rows + [Row(("program", entry["handle"]), "program", entry["handle"], entry["title"], entry["group"],
                       entry["reason"], history[core]["last"], [], None, None, None, loaded.get(core),
                       list(entry["owed"]), entry["sealed"], trimmed=True, program_kind=entry["kind"])
                   for core, entry in ((core, entries[core]) for core in added)]
    return sorted(rows, key=lambda r: (ORDER[r.group], -r.updated))


# @beacon[
#   id=oc-view-now@program_reach,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Each listed program's count, first activity and indexed kind from one Room.program_reach answer: exact non-warm live-plus-archive ID union, never a larger-count estimate from a separate History index. The card's recorded kind retains presentation precedence. Unknown reach stays unknown; no second session drain, private reader or Workflowy call.,
# ]
def program_reach(rows: list[Row], window: Window, *, room=None) -> None:
    """Set count, count coverage and earliest activity, and each program's kind (``fill_kinds``)."""
    from program_cards import core_of
    programs = [r for r in rows if r.kind == "program"]
    if not programs:
        return
    handles = [r.handle for r in programs]
    try:
        if room is not None:
            answer = room.program_reach(handles, include_history=True)
        else:
            import oc_meta
            with oc_meta.open_room() as opened:
                answer = opened.program_reach(handles, include_history=True)
    except Exception as error:  # noqa: BLE001 — an unread reach is said, never counted as zero
        answer = {"data": {}, "coverage": {}, "error": {"code": "unknown_coverage", "message": brief(error, 160)}}
    data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
    per = data.get("programs") if isinstance(data.get("programs"), dict) else {}
    coverage = answer.get("coverage") if isinstance(answer.get("coverage"), dict) else {}

    def state(source):
        entry = coverage.get(source)
        return entry.get("state") if isinstance(entry, dict) else entry

    store_ok = state("store") == "ok"
    history_state = state("history")
    history_unread = history_state in ("silent", "unknown", "stale", "not_indexed")
    partial = (answer.get("error") is not None or not store_ok or history_unread
               or any(window.source_status.get(backend) == "unavailable"
                      for backend in ("opencode", "claude", "antigravity")))
    for r in programs:
        facts = per.get(r.handle) if isinstance(per.get(r.handle), dict) else {}
        count = facts.get("session_count")
        r.agents = count if isinstance(count, int) and not isinstance(count, bool) else None
        r.first = wire_time(facts.get("first_created_at"), seconds=True)
        r.agents_partial = partial and r.agents is not None
        r.program_kind = program_kind(r.card, held=facts.get("kind")) or r.program_kind
    if partial:
        reasons = []
        if answer.get("error") is not None or not store_ok:
            reasons.append("the session index is unreadable")
        if history_unread:
            reasons.append("History is unreadable")
        if window.source_status.get("claude") != "ok":
            reasons.append("Claude sessions unavailable")
        if window.source_status.get("antigravity") == "unavailable":
            reasons.append("Antigravity sessions unavailable")
        note = "agent counts are lower bounds (≥): " + "; ".join(reasons or ["a source was unreadable"])
        if note not in window.notes:
            window.notes.append(note)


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
#   comment=Builds one shared NOW snapshot with live rows, History names and trimmed programs, and program reach, all reading ONE shared read-only Room passed to the inventory, program rows, completion and reach helpers. All-program -v expands all needs_you programs plus running programs capped at VERBOSE_SHOWN (min VERBOSE_MIN_RUNNING; --all lifts); named -v expands every named program. Account observation shows the cached perspective and live messages while the common owner handles eligible replacements; a parsed --operation-id is forwarded with the observation request.,
# ]
async def build_now(args) -> NowSnapshot:
    """Build one NOW observation, with immediate account projection and detached replacements, never a model wait."""
    from program_cards import ProgramCards
    import oc_meta
    spec = args.since or WINDOW
    seconds = window_seconds(spec)
    now_ms = time.time() * 1000
    programs = [program_handle(p) or p for p in (args.program or [])]
    cards = ProgramCards()
    omitted_expanded = 0
    with contextlib.ExitStack() as stack:
        room = stack.enter_context(oc_meta.open_room())
        window = window_inventory(now_ms - seconds * 1000, programs=programs, room=room)
        rows = program_rows(window, cards=cards, now_ms=now_ms, room=room)
        if not programs:
            rows = complete_rows(rows, window, verbose=args.verbose, show_all=args.all, cards=cards, now_ms=now_ms,
                                 room=room)
        if programs:
            found = {r.handle: r for r in rows if r.kind == "program"}
            rows = history_rows([found.get(h) or _named_row(h, cards) for h in programs], None, window, cards=cards)
            targets = rows
        else:
            rows = history_rows(rows, now_ms - seconds * 1000, window, cards=cards)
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
    proxy = mark_relays(rows)
    records = {}
    if (args.records or targets) and not args.no_workflowy:
        from oc_view import read_program_records_bounded
        listed = select_rows(rows, show_all=args.all or bool(programs), expanded=[r.handle for r in targets]).rows
        shown = [r.handle for r in rows if r.kind == "program" and
                  (r in targets or (args.records and r in listed))]
        records, notes = await read_program_records_bounded(shown)
        window.notes.extend(notes)
    summaries = {}
    if targets and getattr(args, "summary", True):
        from oc_view_summary import summarize_rows
        import asyncio
        summaries = await asyncio.to_thread(summarize_rows, targets, window, model=getattr(args, "summary_model", None), records=records,
                                           structured=True, hint=getattr(args, "hint", None),
                                           refresh=getattr(args, "refresh", False),
                                           json_mode=getattr(args, "json", False),
                                           research_agent=getattr(args, "research_agent", None),
                                           wait=getattr(args, "wait", None) is not None,
                                           standalone=getattr(args, "standalone", False),
                                           no_chinese=getattr(args, "no_chinese", False),
                                           tools=getattr(args, "tools", None),
                                           answer_agent=getattr(args, "answer_agent", None),
                                           helper_agent=getattr(args, "helper_agent", None),
                                           check_model=getattr(args, "check_model", None),
                                           combiner_model=getattr(args, "combiner_model", None),
                                           **({"collected": args.collected_standing} if getattr(args, "collected_standing", None) else {}),
                                           **({"prompt_author": True} if getattr(args, "prompt_author", False) else {}),
                                           keep_under=getattr(args, "keep_under", None),
                                           **({"operation_id": args.operation_id}
                                              if getattr(args, "operation_id", None) is not None else {}))
    elif targets:
        from oc_view_summary import model_choice, summary_result
        model, effort = model_choice(getattr(args, "summary_model", None))
        summaries = {r.handle: summary_result("disabled", model=model, effort=effort) for r in targets}
    details = {r.handle: program_detail(r, window, records=records, summary=summaries.get(r.handle)) for r in targets}
    from oc_relay_marker import relay_footer
    window.notes.extend(line.removeprefix("note: ") for line in relay_footer([m for r in rows for m in r.markers], proxy))
    return NowSnapshot(now_ms, spec, programs, bool(args.all), window, rows,
                       select_rows(rows, show_all=args.all or bool(programs), expanded=details),
                       records, bool(args.records), details, [] if programs else starred_beyond(rows, cards),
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
            and any(isinstance(s, dict) and str(s.get("id") or "").startswith("agy-")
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


MANAGER_FOREGROUND_S = 30      # a Manager's own foreground wait stops here, so Dan is never kept waiting on a boom
BACKGROUND_WAIT_S = 3000       # a background re-wait's --wait: one ring inside the one-hour Bash timeout it is run with (timeout: 3600000)
CALL_SEEN_S = 5.0              # how long to look for the Manager's own call in its transcript (it lands within a second)
TRANSCRIPT_TAIL = 1 << 20      # bytes of the transcript's end read for that call


def _holds_call(command, run: list[str]) -> bool:
    """True when one line of a shell command holds `view` (or oc_view.py) followed by exactly these arguments."""
    for line in str(command or "").splitlines():
        lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        try:
            words = list(lexer)
        except ValueError:
            continue                                   # a heredoc's own lines need not parse
        for i, word in enumerate(words):
            if (word == "view" or word.endswith("oc_view.py")) and words[i + 1:i + 1 + len(run)] == run:
                return True
    return False


def own_call_background(transcript: Path, argv: list[str]) -> bool | None:
    """This boom's own Bash call in its Claude Manager's transcript tail (the newest main-chain call holding `view` and
    exactly these arguments): True when it runs in the background, False in the foreground while it is unanswered,
    None when it is not there yet (an answered foreground call is an earlier one)."""
    size = transcript.stat().st_size
    with transcript.open("rb") as f:
        f.seek(max(0, size - TRANSCRIPT_TAIL))
        lines = f.read().split(b"\n")
    newest, answered = None, set()
    for raw in lines[1:] if size > TRANSCRIPT_TAIL else lines:   # a cut first line never parses
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict) or entry.get("isSidechain") is True:
            continue
        content = (entry.get("message") or {}).get("content") if isinstance(entry.get("message"), dict) else None
        for block in content if isinstance(content, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                answered.add(block.get("tool_use_id"))
            elif (entry.get("type") == "assistant" and block.get("type") == "tool_use" and block.get("name") == "Bash"
                  and isinstance(block.get("input"), dict) and _holds_call(block["input"].get("command"), argv)):
                newest = block
    if newest is None:
        return None
    if newest["input"].get("run_in_background") is True:
        return True
    return None if newest.get("id") in answered else False


def own_shell_background(session: dict) -> bool | None:
    """This boom's own shell in its OpenCode Manager's newest messages (the session's shell whose pid is our ancestor,
    oc_manager_fork.own_shell; the same reading as its call_proof): True when it runs in the background (its stored
    part carries the shellID), False while it runs in the foreground, None when neither is seen yet."""
    from oc_client import oc_recent_messages
    from oc_manager_fork import own_shell
    shell = own_shell(session)
    if not shell:
        return None
    for message in oc_recent_messages(session["id"], 20):
        for part in message.get("content") or []:
            state = part.get("state") or {}
            if part.get("type") != "tool" or part.get("name") != "shell":
                continue
            if (state.get("metadata") or {}).get("shellID") == shell.get("id"):
                return True
            inputs = state.get("input") or {}
            if (state.get("status") == "running" and inputs.get("background") is not True
                    and inputs.get("command") == shell.get("command")
                    and abs((part.get("time") or {}).get("ran", 0) - (shell.get("time") or {}).get("started", 0)) < 2000):
                return False
    return None


# @beacon[
#   id=oc-view-now@manager_call,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Keeps a boom from blocking its Manager: identifies a Manager caller (oc_doorbell.identify_caller; forks, Conductors, workers and the App are None) and, for a wait over 30 s, finds the Manager's own call (its Claude transcript's Bash run_in_background, or its OpenCode shell's background) so run_now and --find cap a foreground wait at 30 s and print the background re-wait line (rewait_line); unseen or unreadable waits as asked.,
# ]
def manager_call(wait, *, argv=None, env=None, runtime=None, claude_state=None, opencode_session=None,
                 opencode_shell=own_shell_background, seen_s=CALL_SEEN_S, sleep=time.sleep,
                 clock=time.monotonic) -> dict | None:
    """Is this boom run by a Manager conversation (oc_doorbell.identify_caller), and is its own call in the foreground?
    None for every other caller: a fork boom, a Conductor, a worker, the App, Dan's terminal. Else {'runtime',
    'foreground'}: foreground only when the wait is longer than MANAGER_FOREGROUND_S and the Manager's own call is
    seen running in the foreground (a Claude Manager's Bash call in its transcript without run_in_background, an
    OpenCode Manager's shell without background); unseen or unreadable stays False (the wait as asked)."""
    import oc_doorbell
    env = os.environ if env is None else env
    record, session = {}, {}

    def state(eid):
        if claude_state is not None:
            record.update(claude_state(eid) or {})
        else:
            import oc_backend   # never waits out a host restart: an unreadable record is an ordinary caller
            record.update(oc_backend.connect(env.get("CC_CONTEXT_HOST_SOCKET") or None, require_seats=False,
                                             wait=False).call("state", execution_id=eid) or {})
        return record

    def opencode(sid):
        session.update((opencode_session or oc_doorbell._opencode_session)(sid) or {})
        return session

    caller, _note = oc_doorbell.identify_caller("boom", env, runtime=runtime, claude_state=state,
                                                opencode_session=opencode)
    if caller is None:
        return None
    look, transcript = None, record.get("native_transcript_path_expected")
    if caller.backend == "claude" and transcript:
        run = list(sys.argv[1:] if argv is None else argv)
        look = lambda: own_call_background(Path(transcript), run)  # noqa: E731
    elif caller.backend == "opencode" and session.get("id"):
        look = lambda: opencode_shell(session)  # noqa: E731
    foreground = False
    if look is not None and (wait or 0) > MANAGER_FOREGROUND_S:
        deadline = clock() + seen_s
        try:
            while (seen := look()) is None and clock() < deadline:
                sleep(0.25)
            foreground = seen is False
        except Exception:  # noqa: BLE001 — the check never costs the boom: an unreadable call waits as asked
            pass
    return {"runtime": caller.backend, "foreground": foreground}


def rewait_line(state: str, command: str, seconds, manager: dict | None = None, *, default: int = 540) -> str:
    """The ⏳ line past a boom's wait. A Manager (manager_call's reading) is told to wait again in the background with
    --wait BACKGROUND_WAIT_S; anyone else (a fork boom waits in its own foreground) gets the same wait again, with the
    Manager's rule beside it."""
    from oc_doorbell import background_how, nearest_runtime
    if manager is None:
        return (f"⏳ {state} after {seconds} s. Wait again, never resending the question: "
                f"`{command} --wait {seconds or default}` (exit 2 again: rerun the same line). A Manager never waits "
                f"in its foreground: it runs that line with --wait {BACKGROUND_WAIT_S}, "
                f"{background_how(nearest_runtime(os.environ))}.")
    capped = (f" (a Manager's foreground wait stops at {MANAGER_FOREGROUND_S} s, so Dan is never kept waiting)"
              if manager.get("foreground") else "")
    return (f"⏳ {state} after {seconds} s{capped}. Wait again in the background, never resending the question: "
            f"start `{command} --wait {BACKGROUND_WAIT_S}` {background_how(manager.get('runtime'))}, answer Dan "
            f"meanwhile and read its outcome when it rings (still building: the same line, again in the background).")


def wait_on_line(pending, seconds, manager: dict | None = None) -> str:
    from published_source import stable_entry
    runs = " ".join(f"--wait-on {run_id}" for _, run_id in pending)
    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    return rewait_line("Still building", f"bash {launcher} view {runs}", seconds, manager)


# @beacon[
#   id=oc-view-now@run_now,
#   slice_labels=opc-basic,opc-boom,
#   kind=ast,
#   comment=Collect and project the same text or machine snapshot; --wait includes a cached standing account's active check or replacement, and the final observation collects completed receipts without starting them again. Still active runs retain the normal observation and owner recovery path. Unfinished waits lead with the exact re-arm; only proven Manager text can end cleanly while pending, and its foreground wait stops at 30 s. JSON keeps stderr diagnostics and never checks Manager identity. A pre-cutover BoomNotMigrated refusal is re-raised, never flattened into a failed observation.,
# ]
async def run_now(args) -> int:
    """Use one observation path for both projections, also when collecting finished waits."""
    from engine.prog.boom import BoomNotMigrated
    machine = getattr(args, "json", False)
    wait = getattr(args, "wait", None)
    unfinished, manager, failed = [], None, []
    try:
        with contextlib.redirect_stdout(sys.stderr) if machine else contextlib.nullcontext():
            snapshot = None
            pending = list(getattr(args, "wait_on_runs", None) or [])
            if not pending:
                snapshot = await build_now(args)
                if wait is not None:
                    pending = pending_builds(snapshot, refresh=getattr(args, "refresh", False))
            if pending:
                from oc_view_run import TERMINAL, find_run, wait_runs
                if not machine:   # a Manager waits in the background; its own foreground wait stops early
                    manager = await asyncio.to_thread(manager_call, wait)
                    if manager and manager["foreground"]:
                        wait = MANAGER_FOREGROUND_S
                unfinished = await asyncio.to_thread(wait_runs, pending, wait or 0)
                collect = snapshot is None or len(unfinished) < len(pending)
                if collect or not machine:
                    receipts = [run for program, run_id in pending
                                if (run := find_run(run_id, program=program))]
                    if not machine:
                        failed = [run for run in receipts if run.get("state") == "failed"]
                if collect:
                    # Do not open a second probe on collection of a finished standing receipt.
                    # A still-active run uses the ordinary observation path, which can recover its owner.
                    args.collected_standing = {run["program"]: run["runId"] for run in receipts
                                               if run.get("mode") == "summary" and run.get("state") in TERMINAL}
                    args.refresh = False
                    snapshot = await build_now(args)
    except BoomNotMigrated:
        raise
    except Exception as error:  # noqa: BLE001 — a valid machine request still has one explicit failure envelope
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
        if unfinished:
            print(wait_on_line(unfinished, wait), file=sys.stderr)
            return 2
        return 0 if envelope["status"] == "ok" else 2
    if failed:
        print("⚠️ boom needs attention: " + "; ".join(f"{run['runId']}: {run.get('error') or 'the build ended without an answer'}"
                                                    for run in failed))
    elif unfinished:
        print(wait_on_line(unfinished, wait, manager))
    print("\n".join(render_now(snapshot)))
    if failed:
        return 4
    if unfinished:
        from oc_doorbell import normal_code
        return normal_code(2, manager is not None and envelope["status"] == "ok")
    return 0 if envelope["status"] == "ok" else 2
