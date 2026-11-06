"""The boom's NOW view: what is running, and what was recently active, one program per line.

`oc.sh view` (bare) lists every program and Manager job with activity inside the window (default 48 hours):
the running first, then the programs that need Dan (their 📇 card says halted, stuck or kept), then the newest
finished (a card's Owed follow-ups on the row). `-v` adds, per running or needs-you program, the card's Purpose | Result | Owed, the records pointers,
the current Conductor's newest assistant messages and latest tool call, the previous Conductor's final message,
the busy workers and an LLM summary (oc_view_summary; `--no-summary` skips it). `oc.sh view "[ap:PROG]" -v` is
the same block for one program, whatever its age.

Sources, all read-only: OpenCode's own database for the session window and the messages (the API when the
database cannot be read), the Claude host's inventory and transcripts, the local 📇 card store (ProgramCards),
the seal ledger and the star store. A program whose Conductors are shown (running, or expanded by `-v`) also
gets its sessions of any age, as a named program does, so an idle Conductor older than the window and its
predecessors still appear. The compact view makes no Workflowy call; verbose and `--records` read each program
root note once, cache-only (oc_view.read_program_records_bounded).
"""
from __future__ import annotations

import concurrent.futures
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from oc_client import msg_created, msg_text, msg_tools, msg_type
from oc_running import brief, metadata, program_handle

DB = Path.home() / ".local/share/opencode/opencode.db"
WINDOW = "48h"
FINISHED_SHOWN = 10          # finished programs listed before "+N more" (--all lists every one)
CURRENT_TEXTS = 5            # the current Conductor's newest assistant messages with text
TEXT_CROP = (350, 350)       # head/end characters kept of each of those
FINAL_CROP = (700, 900)      # head/end characters kept of the previous Conductor's final message
WORKER_LINES = 8             # busy workers listed per program in verbose
SCAN = 400                   # newest assistant messages scanned for text and the latest tool call
API_SECONDS = 20.0           # the API listing's deadline when the database cannot be read
EASTERN = ZoneInfo("America/New_York")
GLYPH = {"running": "▶", "needs_you": "⏸", "finished": "✓"}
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
    claude: list = field(default_factory=list)   # every Claude session the host listed, any age (program_sessions)


def program_sessions(handles, claude=()) -> list[dict]:
    """Every session of these programs, any age: OpenCode database rows whose title or metadata names a handle (one
    read per hundred handles) and the given Claude sessions whose title names one."""
    handles = [h for h in dict.fromkeys(handles) if h]
    found = []
    for start in range(0, len(handles), 100):
        part = handles[start:start + 100]
        where = " or ".join(["instr(title, ?) > 0 or instr(coalesce(metadata, ''), ?) > 0"] * len(part))
        found += db_sessions(where, tuple(x for h in part for x in (h, h))) or []
    return found + [s for s in claude if handles and any(h in str(s.get("title") or "") for h in handles)]


# @beacon[
#   id=oc-view-now@window_inventory,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The NOW view's session window: OpenCode sessions updated since the cut from its own database read-only (the API's newest-first pages when unreadable), the Claude host's inventory filtered alike (the whole list kept for program_sessions), named programs' sessions of any age, live status of both, and any busy session the window missed; honest notes, never a guess.,
# ]
def window_inventory(cut_ms: float, *, programs=()) -> Window:
    """Every session updated since cut_ms on both backends, plus anything busy now, plus (for named programs) the
    program's sessions of any age. Status: OpenCode's active list and the Claude host's own tokens."""
    from oc_claude_view import inventory as claude_inventory
    from oc_client import oc_session, oc_status
    notes, source = [], "database"
    sessions = db_sessions("time_updated >= ?", (int(cut_ms),))
    if sessions is None:
        source = "api"
        try:
            sessions = api_window(cut_ms, time.monotonic() + API_SECONDS)
        except Exception as error:  # noqa: BLE001 — an unreadable inventory is said, never an empty one
            sessions = []
            notes.append(f"OpenCode session inventory unavailable ({brief(error, 120)}); OpenCode rows missing")
    status_ok, status = oc_status()
    if not status_ok:
        notes.append("OpenCode busy list unreadable: OpenCode states UNKNOWN")
    claude = claude_inventory()
    if claude["note"]:
        notes.append(claude["note"])
    for s in claude["sessions"]:
        updated = (s.get("time") or {}).get("updated") or 0
        if updated >= cut_ms or s["id"] in claude["status"]:
            sessions.append(s)
    sessions += program_sessions(programs, claude["sessions"])
    status = {**status, **claude["status"]}
    known = {s.get("id") for s in sessions}
    for sid in [sid for sid in status if sid not in known and not sid.startswith("cc-")]:
        try:
            sessions.append(oc_session(sid))
        except Exception:  # noqa: BLE001 — a busy session that will not read stays counted in the notes
            notes.append(f"busy session {sid} unreadable")
    unique = {}
    for s in sessions:
        if isinstance(s, dict) and s.get("id"):
            unique[s["id"]] = s
    return Window(list(unique.values()), status, status_ok, notes, source, claude["sessions"])


# ----------------------------------------------------------------------------- program rows

@dataclass
class Row:
    key: tuple
    kind: str                 # program · job · session
    handle: str
    title: str
    group: str                # running · needs_you · finished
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


def _busy(state) -> bool:
    return state not in (None, "idle", "idle?")


def _name(label: str) -> str:
    text = re.sub(r"^(?:Program|Group) \S+ · ", "", label)
    return re.sub(r"\s*\((?:registry verified|metadata ownership; name unverified|title-derived, unverified|"
                  r"explicit selector; ownership unverified)\)\s*$", "", text)


# @beacon[
#   id=oc-view-now@program_rows,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One row per logical entry in the window: busy sessions make it running; else a program's 📇 card decides through program_cards.group (halted, stuck or kept need Dan; done with or without Owed, sealed or unjudged are finished), with seal outcome and star mark; Manager jobs and stray sessions are running or finished by their own status.,
# ]
def program_rows(window: Window, *, cards=None, now_ms=None) -> list[Row]:
    from oc_pins import SessionPins
    from oc_view_entries import ViewEntries
    from program_cards import ProgramCards, core_of, group
    import oc_seal_ledger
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
    status = window.status if window.status_ok else {}
    rows = []
    for e in inventory.job_recent:
        busy = [s for s in e.members if _busy(status.get(s["id"]))]
        if e.key[0] == "program":
            handle = e.key[1]
            core = core_of(handle)
            card = cards.load(core)
            sealed = oc_seal_ledger.outcome(seals.get(core))
            mark = (pins.get("program:" + core) or {}).get("mark")
            verdict, reason = group(card, live=bool(busy), quiet_since=(e.updated / 1000) if e.updated else None,
                                    sealed=sealed, mark=mark)
            lead = e.conductors[-1] if e.conductors else (e.members[0] if e.members else None)
            number = e.numbers.get(lead["id"]) if lead else None
            title = (card or {}).get("title") or _name(e.label)
            # Need you = stopped mid-way (halted, stuck, kept). A done program whose card still owes follow-ups
            # is finished, its Owed shown on its row: the card's own needs_you also covers those.
            if busy or verdict == "running":
                kind = "running"
            elif verdict == "needs_you" and not reason.startswith("owed"):
                kind = "needs_you"
            else:
                kind = "finished"
            owed = list(((card or {}).get("owed") or {}).get("items") or [])
            rows.append(Row(e.key, "program", handle, title, kind, reason, e.updated, busy, lead, number, e,
                            card, owed, sealed))
        else:
            lead = (e.leads or e.members)[0] if (e.leads or e.members) else None
            label = e.label if e.key[0] != "session" else "Session · " + brief((lead or {}).get("title"), 110)
            rows.append(Row(e.key, "job" if e.key[0] == "job" else "session", (lead or {}).get("id", ""), label,
                            "running" if busy else "finished", "", e.updated, busy, lead, None, e))
    order = {"running": 0, "needs_you": 1, "finished": 2}
    rows.sort(key=lambda r: (order[r.group], -r.updated))
    return rows


def complete_rows(rows: list[Row], window: Window, *, verbose=False, show_all=False, cards=None, now_ms=None) -> list[Row]:
    """The program rows whose Conductors are shown (every running program's lead; with -v, each expanded program's
    current and earlier Conductors) rebuilt over their sessions of any age, the entry `oc.sh view "[ap:PROG]" -v`
    reads: an idle Conductor older than the window, or a previous one, is still found. Other rows are unchanged."""
    chained = [r.handle for r in rows if r.kind == "program" and (r.busy or (verbose and (r.group != "finished" or show_all)))]
    known = {s.get("id") for s in window.sessions}
    extra = {s["id"]: s for s in program_sessions(chained, window.claude)
             if isinstance(s, dict) and s.get("id") and s["id"] not in known}
    if not extra:
        return rows
    window.sessions.extend(extra.values())
    better = {r.handle: r for r in program_rows(window, cards=cards, now_ms=now_ms)
              if r.kind == "program" and r.handle in chained}
    return [better.get(r.handle, r) if r.kind == "program" else r for r in rows]


def lead_text(row: Row, status: dict, now_ms: float) -> str:
    """'C-172 busy' · 'C-018 idle 19h' · a job's short session id and state."""
    lead = row.lead
    if not lead:
        return "no session observed"
    sid = lead["id"]
    who = (f"C-{row.number:03d}" if isinstance(row.number, int) else "Conductor") if row.kind == "program" \
        else sid[:11] if sid.startswith("cc-") else sid[:12]
    state = status.get(sid)
    if _busy(state):
        return f"{who} {state}"
    return f"{who} idle {age((lead.get('time') or {}).get('updated'), now_ms)}"


def row_line(row: Row, status: dict, now_ms: float) -> str:
    """The one compact line of a program or job."""
    glyph = GLYPH[row.group]
    if row.kind == "program":
        parts = [f"{glyph} {row.handle} {brief(row.title, 72)}"]
        others = [s for s in row.busy if not row.lead or s["id"] != row.lead["id"]]
        if row.group == "running":
            parts.append(lead_text(row, status, now_ms) + (f" +{len(others)} busy" if others else ""))
            if row.owed:
                parts.append(f"owed {len(row.owed)}")
            if row.markers:
                parts.append(row.markers[0] + (f" (+{len(row.markers) - 1} more sessions)" if len(row.markers) > 1 else ""))
        elif row.group == "needs_you":
            parts += [row.reason.split(" · ")[0], lead_text(row, status, now_ms)]
            if row.owed:
                parts.append(brief(row.owed[0], 120) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
        else:
            state = ("done" if ((row.card or {}).get("result") or {}).get("state") == "done" else row.reason)
            parts += [state, f"last active {age(row.updated, now_ms)}"]
            if row.owed:
                parts.append("owed: " + brief(row.owed[0], 80) + (f" (+{len(row.owed) - 1})" if len(row.owed) > 1 else ""))
        return " · ".join(parts)
    title = re.sub(r"^Quick job · ", "", row.title)
    parts = [f"{glyph} {'job' if row.kind == 'job' else 'session'} {brief(title, 100)}", lead_text(row, status, now_ms)]
    others = [s for s in row.busy if not row.lead or s["id"] != row.lead["id"]]
    if others:
        parts.append(f"+{len(others)} busy")
    return " · ".join(parts)


# @beacon[
#   id=oc-view-now@render_compact,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=The bare oc.sh view: one header, one line per running and needs-you program and running Manager job, the newest finished programs (FINISHED_SHOWN unless --all), one count line for idle Manager jobs and stray sessions, starred programs needing Dan beyond the window, and the next-call hints.,
# ]
def render_compact(rows: list[Row], window: Window, spec: str, *, show_all=False, records=None, now_ms=None,
                   beyond=(), expanded=None, title=None) -> list[str]:
    """`expanded` maps a row's handle to its verbose block, printed in place of its line (oc.sh view -v); `title`
    replaces the window phrase for named programs."""
    now_ms = now_ms or time.time() * 1000
    expanded = expanded or {}
    status = window.status if window.status_ok else {}
    programs = [r for r in rows if r.kind == "program"]
    counts = {g: sum(r.group == g for r in programs) for g in GLYPH}
    jobs = [r for r in rows if r.kind != "program"]
    idle_jobs = [r for r in jobs if r.group != "running"]
    head = (f"{title or 'NOW · active in the last ' + spec} · {counts['running']} running · {counts['needs_you']} need you · "
            f"{counts['finished']} finished · {len(jobs)} Manager jobs/sessions ({len(jobs) - len(idle_jobs)} running)"
            f" · {datetime.now(EASTERN).strftime('%Y-%m-%d %H:%M')} EST")
    lines = [head] + [f"note: {brief(n, 200)}" for n in window.notes]
    finished = [r for r in programs if r.group == "finished"]
    shown_finished = finished if show_all else finished[:FINISHED_SHOWN]
    for r in rows:
        if r.handle in expanded:
            lines.extend(expanded[r.handle])
        elif r.kind == "program" and (r.group != "finished" or r in shown_finished):
            lines.append(row_line(r, status, now_ms))
            if records and records.get(r.handle):
                lines.append("    " + records[r.handle])
        elif r.kind != "program" and (r.group == "running" or show_all):
            lines.append(row_line(r, status, now_ms))
    if len(shown_finished) < len(finished):
        lines.append(f"  +{len(finished) - len(shown_finished)} more finished programs in the window (--all lists them)")
    if idle_jobs and not show_all:
        kinds = sum(r.kind == "job" for r in idle_jobs)
        lines.append(f"  +{kinds} idle Manager jobs (forks, quick jobs)"
                     + (f" and {len(idle_jobs) - kinds} other sessions" if len(idle_jobs) > kinds else "")
                     + " in the window (--all lists them)")
    if beyond:
        lines.append(f"  ⭐ {len(beyond)} starred program(s) halted or stuck, last active before the window: "
                     + " ".join(beyond[:8]) + (" …" if len(beyond) > 8 else "") + " (oc.sh starred)")
    lines.append('More: oc.sh view -v (card, Conductors\' latest words and a summary per running/needs-you program) · '
                 'oc.sh view "[ap:X]" -v (one program) · --since 6h · --records (pointer line per program)')
    return lines


def starred_beyond(rows: list[Row], cards=None) -> list[str]:
    """Starred programs whose card says they need Dan but which the window did not list (local stores only)."""
    from oc_pins import SessionPins
    from program_cards import ProgramCards, core_of, group
    import oc_seal_ledger
    try:
        pins, seals = SessionPins().all(), oc_seal_ledger.read()
    except Exception:  # noqa: BLE001
        return []
    cards = cards or ProgramCards()
    listed = {core_of(r.handle) for r in rows if r.kind == "program"}
    out = []
    for key, pin in sorted(pins.items(), key=lambda kv: (kv[1].get("pinned_at") or 0, kv[0])):
        if not key.startswith("program:"):
            continue
        core = core_of(key.split(":", 1)[1])
        if core in listed:
            continue
        verdict, reason = group(cards.load(core), live=None, quiet_since=None,
                                sealed=oc_seal_ledger.outcome(seals.get(core)), mark=pin.get("mark"))
        if verdict == "needs_you" and not reason.startswith("owed"):
            out.append(f"[ap:{core}]")
    return out


# ----------------------------------------------------------------------------- verbose: messages

def _db_messages(sid: str, types, limit: int) -> list[dict] | None:
    """Newest-first messages of one OpenCode session from its database, API-shaped; None when unreadable."""
    where = "session_id = ?" + (f" and type in ({','.join('?' * len(types))})" if types else "")
    try:
        with _connect() as con:
            rows = con.execute(f"select type, time_created, data from session_message where {where} "
                               "order by seq desc limit ?", (sid, *(types or ()), limit)).fetchall()
    except (OSError, sqlite3.Error):
        return None
    out = []
    for mtype, created, data in rows:
        m = _json(data)
        if isinstance(m, dict):
            m["type"] = mtype
            m.setdefault("time", {}).setdefault("created", created)
            out.append(m)
    return out


def newest_messages(sid: str, *, types=("assistant",), limit=SCAN) -> list[dict]:
    """Newest-first messages on either backend: OpenCode's database (its API as fallback), the Claude transcript."""
    if sid.startswith("cc-"):
        from oc_claude_view import messages as claude_messages
        msgs = [m for m in claude_messages(sid) if not types or msg_type(m) in types]
        return list(reversed(msgs))[:limit]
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


def balloon(sid: str, n=CURRENT_TEXTS):
    """(newest n assistant messages with text, oldest first; the newest tool call with its message clock or None)."""
    texts, tool = [], None
    for m in newest_messages(sid):
        if tool is None:
            calls = msg_tools(m)
            if calls:
                tool = (calls[-1], msg_created(m))
        if msg_text(m).strip():
            texts.append(m)
            if len(texts) >= n:
                break
    return list(reversed(texts)), tool


def handoff_texts(sid: str, successor_created, n=3) -> tuple[list[dict], str, int]:
    """The previous Conductor's last n assistant texts ending with its final message (the last text of the turn
    spanning its successor's creation, oc_view_reports.final_of_handoff_turn): (messages oldest first, the final's
    text or its UNKNOWN reason, later wake-up texts). A handoff final alone is often just "state saved"."""
    from oc_view_reports import final_of_handoff_turn
    msgs = list(reversed(newest_messages(sid, types=None)))
    final, wakes = final_of_handoff_turn(msgs, successor_created)
    texts = [m for m in msgs if msg_type(m) == "assistant" and msg_text(m).strip()]
    end = next((i for i in range(len(texts) - 1, -1, -1) if msg_text(texts[i]) == final), None)
    if end is None:
        before = [m for m in texts if msg_created(m) <= (successor_created or 0)]
        return before[-n:], final, wakes
    return texts[max(0, end - n + 1):end + 1], final, wakes


def first_line(text: str, width=140) -> str:
    return brief(next((line.strip() for line in str(text or "").splitlines() if line.strip()), ""), width)


# ----------------------------------------------------------------------------- verbose: one block

def _card_lines(card: dict | None) -> list[str]:
    if not card:
        return ["📇 no card (oc.sh card \"[ap:CORE]\" --purpose … writes one)"]
    out = []
    for key in ("purpose", "result", "owed"):
        part = card.get(key)
        if not part:
            continue
        stamp = " · ".join(str(x) for x in (clock((part.get("at") or 0) * 1000), part.get("by"),
                                             f"rev {part['rev']}" if part.get("rev", 1) > 1 else None,
                                             part.get("state")) if x)
        out.append(f"📇 {key.title()} · {stamp}")
        if key == "owed":
            out.extend(f"   - {item}" for item in part.get("items") or ["none"])
        else:
            out.extend("   " + line for line in str(part.get("text") or "").splitlines() if line.strip())
    resumed = card.get("resumed_at")
    result = card.get("result")
    if result and resumed and (result.get("at") or 0) < resumed:
        out.append(f"   (resumed {clock(resumed * 1000)}: this Result is older than the resume)")
    return out


def _message_lines(m: dict, head_end) -> list[str]:
    text = crop(msg_text(m), *head_end)
    lines = text.splitlines() or [""]
    return [f"   [{clock(msg_created(m))}] {lines[0]}"] + ["      " + line for line in lines[1:] if line.strip()]


# @beacon[
#   id=oc-view-now@program_block,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=One program's verbose block: header line, records pointers, the 📇 card's Purpose Result Owed, the optional summary, the current Conductor's newest five assistant texts and latest tool call, the previous Conductor's last three texts ending with its handoff-turn final, the busy sessions with their newest first line; reads only local stores and session histories.,
# ]
def program_block(row: Row, window: Window, *, records=None, summary=None, now_ms=None) -> list[str]:
    now_ms = now_ms or time.time() * 1000
    status = window.status if window.status_ok else {}
    lines = ["", "═" * 96, row_line(row, status, now_ms)]
    if records and records.get(row.handle):
        lines.append(records[row.handle])
    if row.kind == "program":
        lines += _card_lines(row.card)
    if summary:
        lines += summary
    e = row.entry
    conductors = list(getattr(e, "conductors", []) or [])
    leads = conductors[-2:] if conductors else ([row.lead] if row.lead else [])
    current = leads[-1] if leads else None
    if current:
        label = (f"Conductor -{row.number:03d}" if row.kind == "program" and isinstance(row.number, int)
                 else "Lead session")
        state = status.get(current["id"]) or "idle"
        try:
            texts, tool = balloon(current["id"])
            lines.append(f"{label} · {current['id']} · {state} · its newest {len(texts)} assistant messages, oldest first:")
            for m in texts:
                lines += _message_lines(m, TEXT_CROP)
            if tool and (not texts or tool[1] >= msg_created(texts[-1])):
                lines.append(f"   latest tool call [{clock(tool[1])}]: {tool_brief(tool[0])}")
        except Exception as error:  # noqa: BLE001 — one unreadable history never stops the view
            lines.append(f"{label} · {current['id']} · {state} · messages unavailable: {brief(error, 160)}")
    if len(leads) == 2:
        previous = leads[0]
        number = getattr(e, "numbers", {}).get(previous["id"])
        label = f"Conductor -{number:03d}" if isinstance(number, int) else "Previous Conductor"
        try:
            texts, final, wakes = handoff_texts(previous["id"], (current.get("time") or {}).get("created"))
            lines.append(f"{label} (previous) · {previous['id']} · {status.get(previous['id']) or 'idle'} · "
                         f"its last {len(texts)} assistant messages, ending with its handoff-turn final"
                         + (f" (+{wakes} later wake-up texts)" if wakes else "") + ":")
            if not texts:
                lines.append("   " + brief(final, 200))
            for index, m in enumerate(texts):
                lines += _message_lines(m, FINAL_CROP if index == len(texts) - 1 else TEXT_CROP)
        except Exception as error:  # noqa: BLE001
            lines.append(f"{label} (previous) · {previous['id']} · final message unavailable: {brief(error, 160)}")
    others = [s for s in row.busy if s["id"] not in {x["id"] for x in leads}]
    if others:
        lines.append(f"Busy sessions ({len(others)}):")
        for s in sorted(others, key=lambda s: -((s.get("time") or {}).get("updated") or 0))[:WORKER_LINES]:
            md = metadata(s)
            try:
                newest = next((msg_text(m) for m in newest_messages(s["id"], limit=60) if msg_text(m).strip()), "")
            except Exception:  # noqa: BLE001
                newest = ""
            lines.append(f"   {s['id'][:14]} · {status.get(s['id'])} · {md.get('kind') or 'worker'}/{s.get('agent') or '?'}"
                         f" · {brief(s.get('title'), 90)}" + (f" · “{first_line(newest, 120)}”" if newest else ""))
        if len(others) > WORKER_LINES:
            lines.append(f"   … {len(others) - WORKER_LINES} more busy")
    return lines


# ----------------------------------------------------------------------------- the entry point

def mark_relays(rows: list[Row]):
    """One proxy read for the view: each busy OpenCode session's relay marker (oc_relay_marker) joins its row."""
    from oc_relay_marker import relay_marker
    from oc_running import proxy_states
    if not any(s for r in rows for s in r.busy if not s["id"].startswith("cc-")):
        return None
    proxy = proxy_states()
    for r in rows:
        r.markers = [m for m in (relay_marker(proxy, s["id"]) for s in r.busy if not s["id"].startswith("cc-")) if m]
    return proxy


def _named_row(handle: str, cards) -> Row:
    """A named program with no session in sight: its card alone."""
    from program_cards import core_of, group
    card = cards.load(core_of(handle))
    verdict, reason = group(card, live=False, quiet_since=None, sealed=None, mark=None)
    return Row(("program", handle), "program", handle, (card or {}).get("title") or "name unavailable",
               "needs_you" if verdict == "needs_you" and not reason.startswith("owed") else "finished",
               reason + " · no session observed", 0, [], None, None, None, card,
               list(((card or {}).get("owed") or {}).get("items") or []))


# @beacon[
#   id=oc-view-now@run_now,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=oc.sh view's NOW mode: the window (--since, default 48h), one row per program/job, compact lines or -v blocks for running and needs-you programs (--all: every program; named programs: just those, any age), running and expanded programs' Conductors read past the window (complete_rows), records pointers when asked or verbose, one proxy read for running rows' relay markers, LLM summaries in verbose unless --no-summary; a running row ends the view with the one wake line; exit 2 when status is unknown.,
# ]
async def run_now(args) -> int:
    from program_cards import ProgramCards
    spec = args.since or WINDOW
    try:
        seconds = window_seconds(spec)
    except ValueError as error:
        print(f"view: {error}")
        return 2
    now_ms = time.time() * 1000
    programs = [program_handle(p) or p for p in (args.program or [])]
    window = window_inventory(now_ms - seconds * 1000, programs=programs)
    cards = ProgramCards()
    rows = program_rows(window, cards=cards, now_ms=now_ms)
    if not programs:
        rows = complete_rows(rows, window, verbose=args.verbose, show_all=args.all, cards=cards, now_ms=now_ms)
    proxy = mark_relays(rows)
    if programs:
        found = {r.handle: r for r in rows if r.kind == "program"}
        rows = [found.get(h) or _named_row(h, cards) for h in programs]
        targets = rows
    else:
        targets = [r for r in rows if r.kind == "program" and (r.group != "finished" or args.all)] if args.verbose else []
    records = {}
    if (args.records or targets) and not args.no_workflowy:
        from oc_view import read_program_records_bounded
        finished = [r for r in rows if r.kind == "program" and r.group == "finished"]
        listed = finished if (args.all or programs) else finished[:FINISHED_SHOWN]
        shown = [r.handle for r in rows if r.kind == "program" and
                 (r in targets or (args.records and (r.group != "finished" or r in listed)))]
        records, notes = await read_program_records_bounded(shown)
        window.notes.extend(notes)
    summaries = {}
    if targets and getattr(args, "summary", True):
        from oc_view_summary import summarize_rows
        summaries = summarize_rows(targets, window, model=getattr(args, "summary_model", None), records=records)
    expanded = {r.handle: program_block(r, window, records=records, summary=summaries.get(r.handle), now_ms=now_ms)
                for r in targets}
    from oc_relay_marker import relay_footer
    window.notes.extend(line.removeprefix("note: ") for line in relay_footer([m for r in rows for m in r.markers], proxy))
    lines = render_compact(rows, window, spec, show_all=args.all or bool(programs),
                           records=records if args.records else None, now_ms=now_ms,
                           beyond=[] if programs else starred_beyond(rows, cards), expanded=expanded,
                           title=("PROGRAM VIEW · " + " ".join(programs)) if programs else None)
    print("\n".join(lines))
    if any(r.group == "running" for r in rows):
        from oc_doorbell import ONLY_LOOKS, SEAT, WAKE_MAX, wake_line
        print(wake_line("a running row's session stops", ONLY_LOOKS, f"`{SEAT} wait ‹its id› --max {WAKE_MAX}`"))
    return 0 if window.status_ok else 2
