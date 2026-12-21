"""The boom's program search: `oc.sh view --find QUESTION` names zero, one or a few programs.

Builds the search index strictly from Room (`Room.programs`, `ProgramCards.load`, `Room.marks`,
`Room.running_sessions(role='manager_fork')`, `Room.sessions_born`) and History's archive (labelled
historical), failing visibly on any Room, History, or Workflowy read error. Runs the finder seat
via `oc_view_research.run_stage_seat` and prunes finished run receipts past the newest KEEP_RUNS
by their recorded `finishedAt` (listing any finished run without `finishedAt`, never deleting it).
"""
from __future__ import annotations

import asyncio
import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

STATE = Path.home() / ".local/state/opencode-companion/view-find"
SCRATCH = Path("/mnt/e/__daniel347x/__Dan_Root/__repos/oc-scratch/opencode-companion/boom-find")
DEFAULT_FIND_AGENT = "quick-ds41go-flash"
MANAGER_SESSIONS = "adee3c89"
CARD_LENS = '{"tags": ["prog-card"], "root": "adee3c89"}'
ROOT_LENS = '{"tags": ["prog-root"], "root": "adee3c89"}'
PROGRAMS_LENS = "1b629c25"
HUMAN_LENS = "fe91e78a"
SESSIONS_LENS = "44437d2a"   # kept strictly as a find-worker prompt hint
KEEP_RUNS = 200
LIVE_DAYS = 7
RECENT_DAYS = 7
MATCHES_MAX = 5
CROP = {"title": 160, "purpose": 240, "result": 160, "owed": 100, "reason": 300, "human": 240, "programs": 200}
EASTERN = ZoneInfo("America/New_York")
TERMINAL = ("ready", "failed", "cancelled")
GLYPH = {"running": "▶", "needs_you": "✋", "paused": "⏸", "finished": "✓"}
_AP = re.compile(r"\[ap:([A-Za-z0-9]+)\]")
_CONDUCTOR_PREFIX = re.compile(r"^\[ap:[A-Za-z0-9]+\]-\d+\s*[·:\-–—]\s*")
_MATCH = re.compile(r"^\W*match\s+\[ap:([A-Za-z0-9]+)\]\s*[·:\-–—]?\s*(.*)$", re.I)
_NONE = re.compile(r"^\W*none\b\s*[·:\-–—]?\s*(.*)$", re.I)
_TAGS = re.compile(r"(?:\s+#[\w-]+)+\s*$")
_RESULT_TITLE = re.compile(r"^(?:\[ap:([A-Za-z0-9]{6})\]\s*)?((?:📦\s*)*)(🍴 Result|🚜 Forklift) · (.+)$")
_STUB = re.compile(r"Created by (forklift|quick fork worker) \"(.*?)\" \(((?:cc-|ses_|agy-)[^)\s]+)\)")
_WORKER = re.compile(r"(?m)^Worker:\s*((?:cc-|ses_|agy-)[^\s·]+)\s*·\s*(?:\S+\s+)?of Manager-Session-(\d+(?:-[a-z])?)")


def crop(text, width) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= width else text[:width - 1].rstrip() + "…"


def day(ms, *, short=False) -> str | None:
    if not isinstance(ms, (int, float)) or ms <= 0:
        return None
    return datetime.fromtimestamp(ms / 1000, EASTERN).strftime("%m-%d" if short else "%Y-%m-%d")


def conductor_title(title) -> str:
    return re.sub(r"^⚡\s*", "", _CONDUCTOR_PREFIX.sub("", str(title or "").strip())).strip()


def manager_session(value) -> str | None:
    found = re.search(r"(\d+)(-[a-z])?\s*$", str(value or "").strip(), re.I)
    return f"{int(found.group(1))}{(found.group(2) or '').lower()}" if found else None


def _ms_number(entry) -> int:
    found = re.match(r"\d+", str(entry.get("ms") or ""))
    return int(found.group()) if found else 0


def _room_error_code(answer: Any) -> str | None:
    if not isinstance(answer, dict):
        return None
    err = answer.get("error")
    if isinstance(err, dict):
        code = err.get("code")
        return str(code) if code else None
    return None


def _require_room_ok(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        raise RuntimeError(f"{verb} unreadable: {err}")
    return answer


# ----------------------------------------------------------------------------- History + Room index sources


# @beacon[
#   id=opc-history@history_programs,
#   slice_labels=opc-history,
#   kind=ast,
#   comment=Read archived program units strictly from History's declared schema (manager_ordinal, manager_sub_ordinal columns directly with zero runtime schema probing).,
# ]
def history_programs(con) -> dict:
    """core -> History facts for archived program units using the declared archive schema."""
    out: dict[str, dict[str, Any]] = {}
    for core, first, last, conversations, sealed_at, seal in con.execute(
        "SELECT program_core, first_at, last_at, sessions, sealed_at, seal FROM units "
        "WHERE kind = 'program' AND program_core IS NOT NULL"
    ):
        out[core] = {
            "first": first,
            "last": last,
            "conversations": conversations or 0,
            "trimmed": 0,
            "sealedAt": sealed_at,
            "seal": seal,
            "title": None,
            "ms": None,
        }
    for core, title, ordinal, sub_ordinal, role, pruned in con.execute(
        "SELECT program_core, title, manager_ordinal, manager_sub_ordinal, role, pruned_at FROM sessions "
        "WHERE program_core IS NOT NULL ORDER BY created_at"
    ):
        entry = out.get(core)
        if entry is None:
            continue
        entry["trimmed"] += 1 if pruned else 0
        if ordinal is not None:
            entry["ms"] = entry["ms"] or (f"{ordinal}-{sub_ordinal}" if sub_ordinal else str(ordinal))
        if role == "conductor" and title and not entry["title"]:
            entry["title"] = conductor_title(title)
        entry.setdefault("anyTitle", conductor_title(title) if title else None)
    for entry in out.values():
        entry["title"] = entry["title"] or entry.pop("anyTitle", None)
        entry.pop("anyTitle", None)
    return out


def read_history() -> tuple[dict, str | None]:
    """Read archived program units from History; returns ({}, note) only if absent, failing visibly on errors."""
    import oc_history
    import oc_history_settings

    archive_path = oc_history_settings.load().archive_path
    if not Path(archive_path).exists():
        return {}, "History archive not found (historical): archived programs omitted"
    con = oc_history.open_archive(archive_path, readonly=True)
    if con is None:
        return {}, "History archive not found (historical): archived programs omitted"
    try:
        return history_programs(con), None
    finally:
        con.close()


def page_title(name) -> tuple[str, str, str, bool] | None:
    found = _RESULT_TITLE.match(_TAGS.sub("", str(name or "").strip()))
    if not found:
        return None
    return (
        (found.group(1) or "").upper(),
        "forklift" if found.group(3) == "🚜 Forklift" else "fork",
        found.group(4).strip(),
        "📦" in found.group(2),
    )


def human_text(note) -> str:
    return re.sub(r"\n*Full record →[^\n]*\s*$", "", str(note or "")).strip()


def page_facts(note) -> dict:
    note = str(note or "")
    stub, worker = _STUB.search(note), _WORKER.search(note)
    route = re.search(r"(?m)^ROUTE:\s*(.+)$", note)
    human = re.search(r"(?m)^For the human →\s*(\[ap:[A-Za-z0-9]{6}\])", note)
    programs, block = [], re.search(r"(?m)^Programs:[ \t]*\n((?:[ \t]*\n)*(?:- .*\n?)+)", note)
    for line in (block.group(1) if block else "").splitlines():
        if line.startswith("- "):
            programs.append(" ".join(line[2:].split()))
    report = bool(re.sub(r"^\s*Created by [^\n]*", "", note).strip())
    return {
        "fork": (stub and stub.group(3)) or (worker and worker.group(1)) or None,
        "ms": manager_session(worker.group(2)) if worker else None,
        "route": route.group(1).strip() if route else None,
        "programs": programs,
        "humanHandle": human.group(1) if human else None,
        "reported": report,
    }


def fork_dates(con, forks) -> dict:
    forks_list, out = [f for f in dict.fromkeys(forks) if f], {}
    for start in range(0, len(forks_list), 500):
        chunk = forks_list[start : start + 500]
        for sid, created, last in con.execute(
            f"SELECT id, created_at, last_at FROM sessions WHERE id IN ({','.join('?' * len(chunk))})",
            chunk,
        ):
            out[sid] = (created, last)
    return out


def read_fork_dates(forks) -> dict:
    """Read fork dates from History archive; fails visibly on archive error (returns {} only when archive absent)."""
    import oc_history
    import oc_history_settings

    archive_path = oc_history_settings.load().archive_path
    if not Path(archive_path).exists():
        return {}
    con = oc_history.open_archive(archive_path, readonly=True)
    if con is None:
        return {}
    try:
        return fork_dates(con, forks)
    finally:
        con.close()


# @beacon[
#   id=oc-view-find@room_programs,
#   slice_labels=opc-boom,opc-room-api,
#   kind=ast,
#   comment=Keep the complete program and card finder index while selecting only program Star subjects at Room before mark hydration. Preserve recorded metadata, canonical card loading and visible owner failures without a cross-family mark drain.,
# ]
def room_programs(*, room: Any = None) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], set[str]]:
    """Return the complete program/card index and owner-selected program stars without unrelated marks."""
    from engine.room import Room
    from program_cards import ProgramCards

    owned = room is None
    active_room = Room.open() if owned else room
    cards_owner = ProgramCards()
    try:
        programs: dict[str, dict[str, Any]] = {}
        cards: dict[str, dict[str, Any]] = {}
        cursor: str | None = None
        seen: set[str] = set()
        while True:
            page = _require_room_ok(
                active_room.programs(include_sealed=True, limit=200, cursor=cursor),
                "Room.programs",
            )
            for row in page.get("items") or ():
                if not isinstance(row, dict):
                    continue
                handle = str(row.get("id") or "")
                m = _AP.search(handle)
                if not m:
                    continue
                core = m.group(1).upper()
                programs[core] = row
                card = cards_owner.load(handle, room=active_room)
                if card is not None:
                    cards[core] = card
            if not page.get("has_more"):
                break
            nxt = page.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in seen:
                break
            seen.add(nxt)
            cursor = nxt

        starred: set[str] = set()
        m_cursor: str | None = None
        m_seen: set[str] = set()
        while True:
            mpage = _require_room_ok(
                active_room.marks(kind="star", subject_prefix="program:", limit=200, cursor=m_cursor),
                "Room.marks",
            )
            for mark in mpage.get("items") or ():
                if not isinstance(mark, dict):
                    continue
                subj = str(mark.get("subject") or "")
                if subj.startswith("program:"):
                    m = _AP.search(subj)
                    if m:
                        starred.add(m.group(1).upper())
            if not mpage.get("has_more"):
                break
            nxt = mpage.get("next_cursor")
            if not isinstance(nxt, str) or not nxt or nxt in m_seen:
                break
            m_seen.add(nxt)
            m_cursor = nxt

        return programs, cards, starred
    finally:
        if owned:
            active_room.store.close()


# @beacon[
#   id=oc-view-find@room_fork_results,
#   slice_labels=opc-boom,opc-room-api,
#   kind=ast,
#   comment=Read recorded Manager-fork result sockets from role-selected Room running and birth-window reads plus labelled History, without projecting other roles; fail visibly on either owner's read error.,
# ]
def room_fork_results(*, room: Any = None) -> dict[str, dict[str, Any]]:
    """Return core -> fork result record from SQL-selected Room manager_fork sessions and labelled History."""
    from engine.room import Room
    import oc_history
    import oc_history_settings

    pages: dict[str, dict[str, Any]] = {}
    owned = room is None
    active_room = Room.open() if owned else room
    try:
        rows: list[dict[str, Any]] = []
        o_ans = _require_room_ok(
            active_room.running_sessions(role="manager_fork"),
            "Room.running_sessions(role='manager_fork')",
        )
        rows.extend(r for r in (o_ans.get("items") or ()) if isinstance(r, dict))
        if hasattr(active_room, "sessions_born"):
            cursor: str | None = None
            seen: set[str] = set()
            now_s = time.time()
            while True:
                page = _require_room_ok(
                    active_room.sessions_born(0.0, now_s + 60.0, role="manager_fork", limit=500, cursor=cursor),
                    "Room.sessions_born",
                )
                for r in page.get("items") or ():
                    if isinstance(r, dict):
                        rows.append(r)
                if not page.get("has_more"):
                    break
                nxt = page.get("next_cursor")
                if not isinstance(nxt, str) or not nxt or nxt in seen:
                    break
                seen.add(nxt)
                cursor = nxt
        for r in rows:
            m = _AP.search(str(r.get("socket") or ""))
            if not m:
                continue
            core = m.group(1).upper()
            pages[core] = {
                "core": core,
                "kind": "fork",
                "title": str(r.get("label") or r.get("title") or core),
                "archived": False,
                "fork": r.get("id"),
                "ms": None,
                "route": None,
                "programs": [],
                "human": None,
                "humanHandle": None,
                "reported": True,
                "source": "room",
            }
    finally:
        if owned:
            active_room.store.close()

    archive_path = oc_history_settings.load().archive_path
    if Path(archive_path).exists():
        con = oc_history.open_archive(archive_path, readonly=True)
        if con is not None:
            try:
                for sid, title, socket, ordinal, sub_ordinal in con.execute(
                    "SELECT id, title, socket, manager_ordinal, manager_sub_ordinal "
                    "FROM sessions WHERE role = 'manager_fork' AND socket IS NOT NULL"
                ):
                    m = _AP.search(str(socket or ""))
                    if not m:
                        continue
                    core = m.group(1).upper()
                    if core in pages:
                        continue
                    ms = f"{ordinal}-{sub_ordinal}" if ordinal is not None and sub_ordinal else (
                        str(ordinal) if ordinal is not None else None
                    )
                    pages[core] = {
                        "core": core,
                        "kind": "fork",
                        "title": str(title or core),
                        "archived": True,
                        "fork": sid,
                        "ms": ms,
                        "route": None,
                        "programs": [],
                        "human": None,
                        "humanHandle": None,
                        "reported": True,
                        "source": "historical",
                    }
            finally:
                con.close()
    return pages


# @beacon[
#   id=oc-view-find@result_index,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Build --find index rows for Manager fork results from Room manager_fork sockets and History dates.,
# ]
def result_index(pages, dates, *, since_ms=None) -> list[dict]:
    entries = []
    for core, page in (pages or {}).items():
        first, last = (dates or {}).get(page.get("fork") or "", (None, None))
        if since_ms and (not last or last < since_ms):
            continue
        state = (
            f"ROUTE {page['route']}"
            if page.get("route")
            else "reported"
            if page.get("reported")
            else "no report: the fork ended before writing one"
        )
        where = "historical (History)" if page.get("source") == "historical" else "Room session"
        entries.append({
            "core": core,
            "handle": f"[ap:{core}]",
            "type": "result",
            "kind": f"{page.get('kind') or 'fork'} result",
            "title": page.get("title") or "(unlabelled)",
            "ms": page.get("ms"),
            "first": first,
            "last": last,
            "fork": page.get("fork"),
            "state": state,
            "where": where,
            "group": "finished",
            "human": (page.get("human") or "").strip(),
            "humanHandle": page.get("humanHandle"),
            "programs": list(page.get("programs") or []),
        })
    entries.sort(key=lambda e: (e["last"] is None, -(e["last"] or 0), -_ms_number(e), e["core"]))
    return entries


def merged_index(programs, results) -> list[dict]:
    return sorted(
        list(programs) + list(results),
        key=lambda e: (e.get("last") is None, -(e.get("last") or 0), -_ms_number(e), e["core"]),
    )


# @beacon[
#   id=oc-view-find@live_programs,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Project Room-backed NOW classifications (window_inventory + program_rows) over LIVE_DAYS across all three engines, failing visibly on Room error.,
# ]
def live_programs(days=LIVE_DAYS, *, room: Any = None) -> tuple[dict, list]:
    """core -> NOW classification from Room over the last `days`, failing visibly on Room error."""
    from oc_view_now import program_kind, program_rows, window_inventory

    window = window_inventory(time.time() * 1000 - days * 86_400_000, room=room)
    rows = program_rows(window, room=room)
    out = {}
    for row in rows:
        found = _AP.search(row.handle or "") if row.kind == "program" else None
        if not found:
            continue
        members = getattr(row.entry, "members", []) or []
        created = [(s.get("time") or {}).get("created") for s in members]
        out[found.group(1).upper()] = {
            "group": row.group,
            "reason": row.reason,
            "updated": row.updated or None,
            "first": min((c for c in created if c), default=None),
            "busy": len(row.busy),
            "title": row.title,
            "kind": program_kind(row.card, held=row.program_kind),
        }
    return out, list(window.notes)


# ----------------------------------------------------------------------------- program_index


def _state(prog_row, card, live) -> str:
    parts = []
    if live and live.get("busy"):
        parts.append("running now")
    shows = (prog_row or {}).get("shows")
    if isinstance(shows, str) and shows:
        parts.append(shows)
    lifecycle = (prog_row or {}).get("lifecycle")
    if lifecycle == "sealed":
        sealed_at = (prog_row or {}).get("sealed_at")
        ms = sealed_at * 1000 if isinstance(sealed_at, (int, float)) and sealed_at < 1e11 else sealed_at
        parts.append("sealed" + (f" {day(ms, short=True)}" if day(ms) else ""))
    elif lifecycle == "open" and not (live and live.get("busy")):
        parts.append("open")
    result = (card or {}).get("result") or {}
    if result.get("state"):
        parts.append(str(result["state"]))
    return " · ".join(dict.fromkeys(parts)) or "not recorded"


def _where(history, live, prog_row) -> str:
    parts = []
    if history:
        total, trimmed = history.get("conversations") or 0, history.get("trimmed") or 0
        parts.append(
            "conversations trimmed (historical)"
            if total and trimmed >= total
            else f"{trimmed} of {total} conversations trimmed (historical)"
            if trimmed
            else "conversations recorded (historical)"
        )
    elif live:
        parts.append("Room sessions live")
    if prog_row:
        parts.append("Room program")
    return " · ".join(parts)


# @beacon[
#   id=oc-view-find@program_index,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Build the finder index from Room programs and the shared NOW phase classification, preserving ProgramCards, open Owed, marks and labelled History without private pause parsing.,
# ]
def program_index(
    history,
    cards,
    live,
    room_progs=None,
    *,
    starred: set[str] | None = None,
    since_ms=None,
) -> list[dict]:
    """Merge Room programs, ProgramCards.load cards (open Owed only), live Room classifications, and History (historical)."""
    from oc_view_now import _classify_program, open_owed

    room_progs = room_progs or {}
    starred = starred or set()
    entries = []
    everyone = set(history) | set(cards) | set(live) | set(room_progs)
    now_s = time.time()
    for core in everyone:
        h = history.get(core)
        c = cards.get(core) or {}
        l = live.get(core)
        p = room_progs.get(core) or {}
        started_at = p.get("started_at")
        started_ms = started_at * 1000 if isinstance(started_at, (int, float)) and started_at < 1e11 else started_at
        purpose_at = ((c.get("purpose") or {}).get("at") or 0) * 1000 or None
        result_at = ((c.get("result") or {}).get("at") or 0) * 1000 or None
        first = min((x for x in ((h or {}).get("first"), (l or {}).get("first"), started_ms, purpose_at) if x), default=None)
        last = max((x for x in ((h or {}).get("last"), (l or {}).get("updated"), started_ms, purpose_at, result_at) if x), default=None)
        if since_ms and (not last or last < since_ms):
            continue
        lifecycle = str(p.get("lifecycle") or "").strip().lower()
        sealed = lifecycle == "sealed"
        if l:
            display = l["group"]
            reason = l.get("reason") or ""
        else:
            display, reason = _classify_program(p or None, c, busy=[], now_s=now_s)
        owed = open_owed(c)
        kind = p.get("kind") or (l or {}).get("kind") or "not recorded"
        entries.append({
            "core": core,
            "handle": f"[ap:{core}]",
            "title": p.get("title") or c.get("title") or (l or {}).get("title") or (h or {}).get("title") or "(unlabelled)",
            "kind": kind,
            "ms": (h or {}).get("ms"),
            "first": first,
            "last": last,
            "group": display,
            "sealed": sealed,
            "sealedAt": p.get("sealed_at") or (h or {}).get("sealedAt"),
            "reason": reason,
            "state": _state(p, c, l),
            "where": _where(h, l, p),
            "trimmed": bool(h and h.get("conversations") and h.get("trimmed", 0) >= h["conversations"] and not l),
            "card": bool(c.get("purpose")),
            "purpose": ((c.get("purpose") or {}).get("text") or "").strip(),
            "result": ((c.get("result") or {}).get("text") or "").strip(),
            "owed": owed,
        })
    entries.sort(key=lambda e: (e["last"] is None, -(e["last"] or 0), -_ms_number(e), e["core"]))
    return entries


def span(entry) -> str:
    from oc_view_now import activity_text

    return activity_text(entry.get("first"), entry.get("last"), compact=True)


def index_line(entry) -> str:
    head = [
        entry["handle"],
        entry.get("kind") or "not recorded",
        f"MS-{entry['ms']}" if entry.get("ms") else "MS-?",
        span(entry),
        entry.get("state"),
        entry.get("where"),
        crop(entry["title"], CROP["title"]),
    ]
    line = " · ".join(part for part in head if part)
    if entry.get("type") == "result":
        if entry.get("human"):
            line += " ‖ For the human: " + crop(entry["human"], CROP["human"])
        if entry.get("programs"):
            line += " ‖ Programs: " + crop("; ".join(entry["programs"]), CROP["programs"])
        return line
    if entry.get("purpose"):
        line += " ‖ Purpose: " + crop(entry["purpose"], CROP["purpose"])
    if entry.get("result"):
        line += " ‖ Result: " + crop(entry["result"], CROP["result"])
    if entry.get("owed"):
        from program_cards import owed_line

        line += " ‖ Owed: " + crop(owed_line(entry["owed"][0]), CROP["owed"]) + (
            f" (+{len(entry['owed']) - 1})" if len(entry["owed"]) > 1 else ""
        )
    return line


def recent_phrase(recent, results=0) -> str:
    if not recent:
        return f"No program{' or fork result' if results else ''} was active in the last {RECENT_DAYS} days."
    return (
        f"Lines 4 to {recent + 3} are the {recent} programs{' and fork results' if results else ''} active in "
        f"the last {RECENT_DAYS} days."
    )


RESULT_LINE = (
    "A fork result's line (a Manager fork's result page, its own [ap:CORE]): handle · "
    "fork|forklift result · Manager session · first → last activity of the fork · state · source · title."
)


def index_text(entries, *, notes=(), since=None, now=None) -> tuple[str, int]:
    now = time.time() if now is None else now
    recent = sum(1 for e in entries if e.get("last") and e["last"] >= (now - RECENT_DAYS * 86400) * 1000)
    results = sum(1 for e in entries if e.get("type") == "result")
    dated = [e["last"] for e in entries if e.get("last")]
    header = [
        f"# Program index · {len(entries) - results} programs"
        + (f" and {results} fork results" if results else "")
        + (f" active in the last {since}" if since else "")
        + (f" · {day(min(dated))} → {day(max(dated))}" if dated else "")
        + " · newest activity first · built "
        + datetime.fromtimestamp(now, EASTERN).strftime("%Y-%m-%d %H:%M")
        + " EST",
        "# One line per program: handle · quick|full (not recorded when unset) · Manager session · first → last "
        "activity · state · source · title ‖ Purpose ‖ Result ‖ Owed."
        + (" " + RESULT_LINE if results else ""),
        "# " + recent_phrase(recent, results) + "".join(f" Note: {note}." for note in notes),
    ]
    return "\n".join(header + [index_line(e) for e in entries]) + "\n", recent


# ----------------------------------------------------------------------------- finder prompt & start


# @beacon[
#   id=oc-view-find@find_prompt,
#   slice_labels=opc-boom,opc-addressing,
#   kind=ast,
#   comment=Build the boom program-finder brief (`oc.sh view --find`), keeping SESSIONS_LENS strictly as a find-worker prompt hint and resolving scripts/oc.sh via published_source.stable_entry.,
# ]
def find_prompt(question, *, index_path, answer_path, programs, recent, results=0) -> str:
    from published_source import stable_entry

    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    return "\n\n".join([
        "You are a QUICK WORKER finding programs for Dan: the boom's program search (`oc.sh view --find`). "
        "You read and search; you never change anything.",
        "Dan's question, verbatim (JSON): " + json.dumps(question, ensure_ascii=False),
        (
            "Find what Dan means: zero, one or a few. A program, full or quick, with its own [ap:CORE] root; or a "
            "Manager fork's result page with its own [ap:CORE] when the work was done by a fork itself."
            if results
            else "Find the programs Dan means: zero, one or a few. Programs only, full and quick, each with its own [ap:CORE] root."
        ),
        f"1. The index: {index_path}. {programs} programs"
        + (f" and {results} fork results" if results else "")
        + ", one line each, newest activity first. "
        + (RESULT_LINE + " " if results else "")
        + recent_phrase(recent, results)
        + (" Read them whole." if recent else ""),
        "2. Decide from the index when you can. Dig only when the index cannot decide (at most four searches):\n"
        f"   - cards: slice_group verb sift, lens {CARD_LENS}, include_archives: true;\n"
        f"   - programs: slice_group sift, lens \"{PROGRAMS_LENS}\", include_archives: true, max_nodes 30;\n"
        f"   - human accounts: slice_group sift, lens \"{HUMAN_LENS}\", include_archives: true;\n"
        f"   - roots: slice_group sift, lens {ROOT_LENS}, match_scope 'name', include_archives: true;\n"
        + (f"   - Manager sessions: slice_group sift, lens \"{SESSIONS_LENS}\", include_archives: true, max_nodes 30;\n" if results else "")
        + f"   - one program: node read \"[ap:CORE]\", or `bash {launcher} card \"[ap:CORE]\" --show`.",
        f"3. Answer in the file {answer_path} (UTF-8), one line per match, best first, at most {MATCHES_MAX}:\n"
        "   match [ap:CORE] · why it matches, in one plain sentence Dan can check\n"
        "or the single line `none · what you looked for, and why nothing fits`. "
        "Then put the same lines under ## Result in your own socket.",
        "Rules: read-only; write nothing but the answer file and your socket's Result. Start no helpers. Never message, "
        "steer or ask any program or session. No map or cache refresh, no restarts, no browser.",
    ]) + "\n"


# @beacon[
#   id=oc-view-find@launch_finder,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Forward the actual selected finder row unchanged through the shared one-attempt selected-stage dispatcher, preserving actual caller authority and explicit exclusions without another choice.,
# ]
def launch_finder(launch, *, socket, title, log_path, producer_key, exclusions=(), catalog=None):
    """Start the carried finder choice through the shared selected-stage owner."""
    import oc_view_research as research

    sid = research._start_one(
        launch,
        socket=socket,
        title=title,
        log_path=log_path,
        launcher="oc_view.find",
        default_row="MGR_TOOL.finder",
        exclusions=exclusions,
        producer_key=producer_key,
        catalog=catalog,
    )
    return sid, launch


# ----------------------------------------------------------------------------- receipts & retention (U9-P13 item 11)


def _load(path) -> dict | None:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError):
        return None


def _save(path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def receipt_path(run_id, *, state_dir: Path | None = None) -> Path:
    return (state_dir or STATE) / "runs" / f"{run_id}.json"


def load_run(run_id, *, state_dir: Path | None = None) -> dict | None:
    return _load(receipt_path(run_id, state_dir=state_dir)) if re.fullmatch(r"find-[0-9a-f]{6,32}", str(run_id or "")) else None


def save_run(run, *, state_dir: Path | None = None, **changes) -> dict:
    run.update(changes)
    _save(receipt_path(run["runId"], state_dir=state_dir), run)
    return run


@contextlib.contextmanager
def _locked(name, *, state_dir: Path | None = None):
    folder = (state_dir or STATE) / "locks"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(folder / f"{name}.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def find_key(question, *, since=None, agent=None) -> str:
    return hashlib.sha256(json.dumps([question, since, agent], ensure_ascii=False).encode("utf-8")).hexdigest()[:24]


# @beacon[
#   id=oc-view-find@prune_runs,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Prune finished find runs in STATE/runs/ keeping the newest KEEP_RUNS (200) strictly by recorded finishedAt; runs without a recorded finishedAt are listed and never removed.,
# ]
def prune_runs(*, state_dir: Path | None = None, keep: int = KEEP_RUNS) -> dict[str, Any]:
    """Keep the newest `keep` finished runs by recorded `finishedAt`; list unrecorded ones without removing them."""
    runs_dir = (state_dir or STATE) / "runs"
    result: dict[str, Any] = {"removed": [], "unrecorded": [], "errors": []}
    if not runs_dir.is_dir():
        return result
    dated: list[tuple[float, Path, dict[str, Any]]] = []
    for entry in sorted(os.listdir(runs_dir)):
        if not entry.startswith("find-") or not entry.endswith(".json"):
            continue
        path = runs_dir / entry
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            result["errors"].append(f"{path}: {type(error).__name__}: {error}")
            continue
        if not isinstance(raw, dict):
            result["errors"].append(f"{path}: receipt is not a JSON object")
            continue
        if raw.get("state") not in TERMINAL:
            continue
        fin = raw.get("finishedAt")
        if isinstance(fin, bool) or not isinstance(fin, (int, float)):
            result["unrecorded"].append(str(raw.get("runId") or path.stem))
            continue
        dated.append((float(fin), path, raw))
    dated.sort(key=lambda item: (-item[0], item[1].name))
    for _fin, path, run in dated[max(0, keep) :]:
        try:
            path.unlink()
            result["removed"].append(str(run.get("runId") or path.stem))
        except OSError as error:
            result["errors"].append(f"{path}: {type(error).__name__}: {error}")
            continue
        scratch = run.get("scratch")
        if scratch and Path(scratch).name == run.get("runId") and Path(scratch).exists():
            try:
                shutil.rmtree(scratch)
            except OSError as error:
                result["errors"].append(f"{scratch}: {type(error).__name__}: {error}")
    return result


# ----------------------------------------------------------------------------- build_index, start, render


async def build_index(wf=None, *, since=None, refresh=False, now=None, room: Any = None) -> tuple[list[dict], list[str], dict]:
    """Build program + fork-result index strictly from Room and History (failing visibly on errors)."""
    del wf, refresh
    from oc_view_now import window_seconds

    now = time.time() if now is None else now

    def _collect():
        history, history_note = read_history()
        live, live_notes = live_programs(room=room)
        r_progs, r_cards, starred = room_programs(room=room)
        pages = room_fork_results(room=room)
        dates = read_fork_dates([p.get("fork") for p in pages.values()])
        return history, history_note, r_progs, r_cards, starred, live, live_notes, pages, dates

    history, history_note, r_progs, r_cards, starred, live, live_notes, pages, dates = await asyncio.to_thread(_collect)
    since_ms = (now - window_seconds(since)) * 1000 if since else None
    programs = program_index(history, r_cards, live, r_progs, starred=starred, since_ms=since_ms)
    entries = merged_index(programs, result_index(pages, dates, since_ms=since_ms))
    notes = [n for n in (history_note, *live_notes) if n]
    sources = {
        "history": len(history),
        "cards": len(r_cards),
        "live": len(live),
        "programs": len(r_progs),
        "results": len(pages),
    }
    return entries, notes, sources


def parse_answer(text) -> tuple[list[tuple[str, str]], str | None]:
    matches, none = [], None
    for line in str(text or "").splitlines():
        found = _MATCH.match(line)
        if found:
            core = found.group(1).upper()
            if core not in {c for c, _ in matches} and len(matches) < MATCHES_MAX:
                matches.append((core, found.group(2).strip()))
            continue
        empty = _NONE.match(line)
        if empty and none is None:
            none = empty.group(1).strip() or "nothing fits"
    return matches, none


# @beacon[
#   id=oc-view-find@start_find,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Build the Room/History find index once and execute one finder attempt through the shared selected-stage owner; read actual returned session provenance through the existing Room row reader and keep selected model/effort separately labelled as requested.,
# ]
async def start_find(run, *, refresh=False, room: Any = None, state_dir: Path | None = None) -> dict:
    """Build index from Room/History and execute the finder seat via run_stage_seat."""
    from oc_view import Workflowy
    from oc_view_answer import _read_session_row
    import oc_view_research as research
    from oc_view_run import result_parent

    scratch = Path(run["scratch"])
    scratch.mkdir(parents=True, exist_ok=True, mode=0o700)
    index_path, log_path = scratch / "program-index.txt", scratch / "finder.log"
    try:
        entries, notes, sources = await build_index(since=run.get("since"), refresh=refresh, room=room)
        text, recent = index_text(entries, notes=notes, since=run.get("since"))
        index_path.write_text(text, encoding="utf-8", newline="\n")
        _save(scratch / "program-index.json", {"entries": entries})
        dated = [e["last"] for e in entries if e.get("last")]
        results = sum(1 for e in entries if e.get("type") == "result")
        save_run(
            run,
            state_dir=state_dir,
            state="searching",
            indexPath=str(index_path),
            logPath=str(log_path),
            index={
                "programs": len(entries) - results,
                "results": results,
                "recent": recent,
                "notes": notes,
                "sources": sources,
                "from": min(dated) if dated else None,
                "to": max(dated) if dated else None,
            },
        )
        async with Workflowy(lightweight=True) as wf:
            parent = await result_parent(wf, run)
            save_run(run, state_dir=state_dir, finderParent=parent)

            async def progress(**changes):
                rows = (changes.get("seats") or run.get("seats") or {}).get("finder") or []
                if rows:
                    row = rows[-1]
                    observed = (
                        await asyncio.to_thread(_read_session_row, row["session"], room=room)
                        if row["session"] else None
                    )
                    changes.update(
                        sessionId=row["session"],
                        socket=row["socket"],
                        answerPath=row["deliverable"],
                        investigator={
                            **research.investigator_of({
                                **row,
                                "requested": rows[0]["agent"],
                            }, session=observed),
                            "end": row["end"],
                            "reasons": row["reasons"],
                        },
                    )
                save_run(run, state_dir=state_dir, **changes)

            async def prepare(row, parent_sock):
                a_dir = Path(row["attemptDir"])
                row["deliverable"] = str(a_dir / "answer.txt")
                prompt = find_prompt(
                    run["question"],
                    index_path=run["indexPath"],
                    answer_path=row["deliverable"],
                    programs=run["index"]["programs"],
                    recent=run["index"]["recent"],
                    results=run["index"].get("results", 0),
                )
                row["socket"] = await research._capture_socket(
                    wf,
                    parent_sock or run["finderParent"],
                    "🔎 Boom find · " + crop(run["question"], 80),
                    prompt,
                )

            def start(row):
                return launch_finder(
                    row,
                    socket=row["socket"],
                    title="Boom find · " + crop(run["question"], 60),
                    log_path=run["logPath"],
                    producer_key=row["attemptKey"],
                    exclusions=run.get("exclusions") or (),
                )[0]

            async def check(row):
                matches, none = parse_answer(Path(row["deliverable"]).read_text(encoding="utf-8"))
                if not matches and none is None:
                    raise research.ResearchError("The answer file contains no match or none lines.")
                return matches, none

            row, (matches, none) = await research.run_stage_seat(
                run,
                "finder",
                prepare=prepare,
                start=start,
                check=check,
                wf=wf,
                log=run["logPath"],
                progress=progress,
                room=room,
            )
            by_core = {e["core"]: e for e in entries}
            return save_run(
                run,
                state_dir=state_dir,
                state="ready",
                finishedAt=time.time(),
                none=None if matches else none,
                incomplete=row["end"]["phase"] != "done",
                matches=[{"core": core, "reason": reason, "entry": by_core.get(core)} for core, reason in matches],
            )
    except (SystemExit, Exception) as error:
        return save_run(run, state_dir=state_dir, state="failed", finishedAt=time.time(), error=crop(error, 400))


def _age(ms, now) -> str:
    seconds = max(0, now - ms / 1000)
    return f"{int(seconds // 3600)}h" if seconds < 172800 else f"{int(seconds // 86400)}d"


def match_lines(number, match, *, now=None) -> list[str]:
    """Render recorded match facts and explicit question-file hints, not recipient-liveness evidence."""
    now = time.time() if now is None else now
    entry, handle = match.get("entry"), f"[ap:{match['core']}]"
    if not entry:
        return [
            f"{number}. ? {handle} (not in the index: the finder found it elsewhere)",
            f"   why: {crop(match.get('reason'), CROP['reason'])}",
            f'   look closer: oc.sh view "{handle}" -v',
        ]
    facts = [
        entry.get("kind") or "kind not recorded",
        f"MS-{entry['ms']}" if entry.get("ms") else None,
        span(entry) + (f" (last active {_age(entry['last'], now)} ago)" if entry.get("last") else ""),
        entry.get("state"),
        entry.get("where"),
    ]
    result = entry.get("type") == "result"
    glyph = ("🚜" if entry.get("kind", "").startswith("forklift") else "🍴") if result else GLYPH.get(entry.get("group"), "✓")
    lines = [
        f"{number}. {glyph} {handle} {crop(entry['title'], 110)} · " + " · ".join(f for f in facts if f),
        f"   why: {crop(match.get('reason'), CROP['reason'])}",
    ]
    if result:
        if entry.get("human"):
            lines.append(f"   🗣️ For the human: {crop(entry['human'], 200)}")
        if entry.get("programs"):
            lines.append(f"   Programs: {crop('; '.join(entry['programs']), 200)}")
        looks = [f'oc.sh view "{handle}"', f'oc.sh human "{handle}"']
        if entry.get("fork"):
            looks.append(
                f"oc.sh ask {entry['fork']} --file QUESTION_FILE (recorded fork id, not proof of a live reader)"
            )
        lines.append("   look closer: " + " · ".join(looks))
        return lines
    if entry.get("purpose"):
        lines.append(f"   📇 Purpose: {crop(entry['purpose'], 200)}")
    looks = [f'oc.sh view "{handle}" -v']
    if entry.get("card"):
        looks.append(f'oc.sh card "{handle}" --show')
    looks.append(
        f'oc.sh ask "{handle}" --file QUESTION_FILE'
        if not entry.get("trimmed")
        else "(conversations trimmed; this row supplies no current ask recipient)"
    )
    lines.append("   look closer: " + " · ".join(looks))
    return lines


def render_find(run, *, now=None) -> list[str]:
    now = time.time() if now is None else now
    index, matches = run.get("index") or {}, run.get("matches") or []
    who = run.get("investigator") or {}
    finder = f"{who.get('model') or who.get('agent')}" + (
        f" ({who['agent']})" if who.get("agent") and who.get("model") else ""
    )
    if who.get("fallback") and who.get("requested"):
        finder += f", after {who['requested']} ended without a usable answer"
    took = f"{int((run.get('finishedAt') or now) - (run.get('startedAt') or now))} s"
    count = (
        f"{len(matches)} possible matches"
        if len(matches) > 1
        else "1 match"
        if matches
        else "no program clearly matches"
    )
    scope = (
        f"{index.get('programs', '?')} programs"
        + (f" and {index['results']} fork results" if index.get("results") else "")
        + " indexed"
        + (f" ({day(index['from'])} → {day(index['to'])})" if index.get("from") else "")
    )
    lines = [
        f"FIND · “{crop(run['question'], 120)}” · {count} · {scope}"
        + (f" · --since {run['since']}" if run.get("since") else "")
        + f" · {finder} · {took}"
    ]
    lines += [f"note: {n}" for n in index.get("notes") or []]
    if run.get("incomplete"):
        lines.append(
            f"Finder incomplete · {(who.get('end') or {}).get('category') or (who.get('end') or {}).get('phase')}"
            + (" · " + "; ".join(who["reasons"]) if who.get("reasons") else "")
        )
    for number, match in enumerate(matches, 1):
        lines += match_lines(number, match, now=now)
    if not matches:
        lines.append(f"   searched: {crop(run.get('none'), 400)}")
        lines.append("   Try other words, a date or part of its title, or a frontier finder: --find-agent quick-opus55-high.")
    lines.append(f"Finder's socket: {run.get('socket')} · its index: {run.get('indexPath')}")
    return lines


def wait_on_line(run, manager: dict | None = None) -> str:
    from oc_view_now import rewait_line
    from published_source import stable_entry

    launcher = str(stable_entry("scripts/oc.sh", origin=__file__))
    return rewait_line("Still searching", f"bash {launcher} view --wait-on {run['runId']}", manager=manager)


def finish(run, *, room: Any = None, state_dir: Path | None = None) -> int:
    """Render terminal find result ('ready', 'failed', or 'cancelled') or pending re-wait line (zero deadline)."""
    state = run.get("state")
    if state == "cancelled":
        reason = run.get("error") or run.get("cancelledReason") or "cancelled"
        print(f"FIND · “{crop(run['question'], 120)}” · cancelled: {reason}")
        return 1
    if state == "failed":
        print(f"FIND · “{crop(run['question'], 120)}” · failed: {run.get('error')}")
        print("   Search again, or choose an explicit --find-agent.")
        return 1
    if state == "ready":
        print("\n".join(render_find(run)))
        return 0
    from oc_view_now import identify_manager_caller

    manager = identify_manager_caller(room=room)
    print(wait_on_line(run, manager))
    return 0 if manager is not None else 2


# @beacon[
#   id=oc-view-find@run_find,
#   slice_labels=opc-boom,
#   kind=ast,
#   comment=Run a fresh Room-backed program search (no 1-hour answer cache, no env overrides), recording attested I-3 callerSession (None on terminal no_identity, raising on conflicting identities), pruning finished receipts past KEEP_RUNS by recorded finishedAt and surfacing cancelled/failed/ready states explicitly.,
# ]
def run_find(args, *, room: Any = None, state_dir: Path | None = None) -> int:
    """`oc.sh view --find QUESTION` (or `--wait-on find-...`): fresh Room-backed find with zero reuse cache."""
    from engine.identity import IdentityRefused, session_identity

    pruned = prune_runs(state_dir=state_dir)
    for err in pruned.get("errors") or ():
        print(f"note: find prune error: {err}")

    if getattr(args, "wait_on", None):
        runs = [load_run(run_id, state_dir=state_dir) for run_id in args.wait_on]
        missing = [run_id for run_id, run in zip(args.wait_on, runs) if not run]
        if missing:
            print(f"view: --wait-on {missing[0]}: no such program search")
            return 2
        return max(finish(run, room=room, state_dir=state_dir) for run in runs)

    agent = getattr(args, "find_agent", None)
    key = find_key(args.find, since=args.since, agent=agent)
    try:
        caller_sid: str | None = session_identity()
    except IdentityRefused as error:
        if error.code != "no_identity":
            raise
        caller_sid = None
    with _locked("key-" + key, state_dir=state_dir):
        run_id = "find-" + uuid.uuid4().hex[:12]
        run = save_run(
            {
                "schema_version": 2,
                "runId": run_id,
                "key": key,
                "question": args.find,
                "since": args.since,
                "agent": agent,
                "programless": True,
                "exclusions": [],
                "state": "indexing",
                "startedAt": time.time(),
                "finishedAt": None,
                "scratch": str(SCRATCH / run_id),
                "callerSession": caller_sid,
            },
            state_dir=state_dir,
        )
        run = asyncio.run(start_find(run, refresh=bool(getattr(args, "refresh", False)), room=room, state_dir=state_dir))
    return finish(run, room=room, state_dir=state_dir)
