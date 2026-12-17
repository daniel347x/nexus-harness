#!/usr/bin/env python3
"""One program's For-the-human pages: print a parcel, publish it in View, optionally push the modal. A Manager
fork's result page prints its For the human child's text instead.

Destination 2 (U9-P1): resolves programs strictly from Room.programs() / Room.program(), and fork result
pages strictly from Room.open_sessions(role='manager_fork'), Room.sessions_born(...), Room.reports(),
and History (labelled historical). Zero Workflowy program-root tag scans, zero sift disk caches, zero swallows,
and zero per-call timeouts.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import html
import json
from pathlib import Path
import re
import sqlite3
import sys
import time
from typing import Any
import urllib.error
import urllib.request

def _open_wf():
    from oc_view import WorkflowyHTTP

    return WorkflowyHTTP()


def _call_push_modal(wf, roots, tags, tab, mode, *, sort_by):
    from oc_view import push_modal

    return push_modal(wf, roots, tags, tab, mode, sort_by=sort_by)


TAGS = ["prog-human", "fog-dan"]
PANE = "http://127.0.0.1:9911"
HANDLE = re.compile(r"(?:\[ap:[a-z0-9]+\]|[0-9a-f]{8,36}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})", re.I)
AP_CORE_RE = re.compile(r"\[ap:([A-Za-z0-9]{6})\]")
BARE_AP_RE = re.compile(r"^[A-Za-z0-9]{6}$")


@dataclass(frozen=True)
class Program:
    uuid: str
    title: str
    handle: str
    manager: str = "not recorded"


@dataclass(frozen=True)
class ForkPage:
    handle: str
    title: str
    source: str  # "room" | "historical" | "workflowy"
    session_id: str | None = None


def plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", text)).strip()


def _normalize_ap(text: str) -> str | None:
    s = str(text or "").strip()
    m = AP_CORE_RE.fullmatch(s)
    if m:
        return f"[ap:{m.group(1).upper()}]"
    if BARE_AP_RE.fullmatch(s):
        return f"[ap:{s.upper()}]"
    return None


def checked_json(text: str) -> dict:
    data = json.loads(text)
    if not isinstance(data, dict) or data.get("success") is False or data.get("error"):
        error = data.get("error") if isinstance(data, dict) else text
        message = error.get("message") if isinstance(error, dict) else error
        raise RuntimeError("Workflowy: " + str(message or error or data))
    return data


def _check_room_answer(answer: Any, verb: str) -> dict[str, Any]:
    if not isinstance(answer, dict) or answer.get("ok") is False or answer.get("error"):
        err = answer.get("error") if isinstance(answer, dict) else answer
        if isinstance(err, dict):
            code = err.get("code") or "room_error"
            msg = err.get("message") or str(err)
            raise RuntimeError(f"Room.{verb} failed ({code}): {msg}")
        raise RuntimeError(f"Room.{verb} failed: {err}")
    return answer


def _room_programs(room: Any) -> list[dict[str, Any]]:
    """Drain all programs from Room.programs(include_sealed=True, live=False), failing visibly on error."""
    items: list[dict[str, Any]] = []
    cursor: str | None = None
    seen: set[str] = set()
    while True:
        ans = _check_room_answer(
            room.programs(include_sealed=True, live=False, limit=100, cursor=cursor),
            "programs",
        )
        batch = ans.get("items")
        if not isinstance(batch, list):
            raise RuntimeError(f"Room.programs returned non-list items: {type(batch).__name__}")
        items.extend(row for row in batch if isinstance(row, dict))
        nxt = ans.get("next_cursor") if ans.get("has_more") else None
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        cursor = nxt
    return items


def _room_fork_pages(room: Any) -> list[ForkPage]:
    """Collect manager_fork result sockets from Room.open_sessions, Room.sessions_born, and Room.reports."""
    by_handle: dict[str, ForkPage] = {}

    open_ans = _check_room_answer(room.open_sessions(role="manager_fork", live=False), "open_sessions")
    for row in open_ans.get("items") or []:
        if not isinstance(row, dict):
            continue
        sock = str(row.get("socket") or "").strip()
        if not sock:
            continue
        title = str(row.get("label") or row.get("id") or sock).strip()
        by_handle.setdefault(sock.upper(), ForkPage(handle=sock, title=title, source="room", session_id=row.get("id")))

    cursor: str | None = None
    seen: set[str] = set()
    while True:
        born_ans = _check_room_answer(room.sessions_born(0.0, time.time(), limit=200, cursor=cursor), "sessions_born")
        for row in born_ans.get("items") or []:
            if not isinstance(row, dict) or row.get("role") != "manager_fork":
                continue
            sock = str(row.get("socket") or "").strip()
            if not sock:
                continue
            title = str(row.get("label") or row.get("id") or sock).strip()
            by_handle.setdefault(
                sock.upper(), ForkPage(handle=sock, title=title, source="room", session_id=row.get("id"))
            )
        nxt = born_ans.get("next_cursor") if born_ans.get("has_more") else None
        if not nxt or nxt in seen:
            break
        seen.add(nxt)
        cursor = nxt

    rep_ans = _check_room_answer(room.reports(include_briefs=False, limit=200), "reports")
    for row in rep_ans.get("items") or []:
        if not isinstance(row, dict):
            continue
        rep_ap = str(row.get("report_ap") or "").strip()
        if not rep_ap:
            continue
        title = str(row.get("title") or rep_ap).strip()
        by_handle.setdefault(rep_ap.upper(), ForkPage(handle=rep_ap, title=title, source="room"))

    return list(by_handle.values())


def _history_fork_pages(db_path: Path | None = None) -> list[ForkPage]:
    """Read historical manager_fork sockets from History archive.sqlite3, labelled historical.

    Returns [] only when archive.sqlite3 does not exist yet; fails visibly on SQLite/read errors.
    """
    if db_path is None:
        import oc_history as history

        settings = history.load_settings()
        db_path = Path(settings["archive_db"])
    if not db_path.exists():
        return []
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id, title, socket, kind, role FROM sessions "
            "WHERE socket IS NOT NULL AND socket != '' AND (role = 'manager_fork' OR kind = 'fork')"
        ).fetchall()
    finally:
        con.close()

    out: list[ForkPage] = []
    for r in rows:
        sock = str(r["socket"] or "").strip()
        if not sock:
            continue
        title = str(r["title"] or r["id"] or sock).strip()
        out.append(ForkPage(handle=sock, title=f"{title} (historical)", source="historical", session_id=r["id"]))
    return out


def _program_from_room_row(row: dict[str, Any], *, uuid: str | None = None) -> Program:
    pid = str(row.get("id") or "").strip()
    title = str(row.get("title") or "").strip() or pid or "not recorded"
    return Program(uuid=uuid or pid, title=title, handle=pid, manager=str(row.get("started_by") or "not recorded"))


async def _resolve_uuid(wf: Any, handle: str) -> str:
    """Resolve one known program handle to its Workflowy UUID via node.resolve (single AP read, never a scan)."""
    if re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", handle, re.I):
        return handle
    data = checked_json(await wf.call("node", "resolve", {"handle": handle}))
    uid = data.get("uuid") or (data.get("detail") or {}).get("uuid")
    if not uid:
        raise RuntimeError(f"node.resolve returned no UUID for {handle}")
    return str(uid)


def lookup_programs(room: Any, query: str) -> list[Program]:
    """Resolve one or more programs strictly from Room.programs() / Room.program() (zero Workflowy scan)."""
    q = query.strip()
    ap = _normalize_ap(q)
    if ap is not None:
        ans = room.program(ap, live=False)
        if isinstance(ans, dict) and ans.get("ok") and isinstance(ans.get("data"), dict):
            return [_program_from_room_row(ans["data"])]
        err = (ans or {}).get("error") if isinstance(ans, dict) else None
        if isinstance(err, dict) and err.get("code") == "not_found":
            return []
        _check_room_answer(ans, "program")
        return []

    if HANDLE.fullmatch(q):
        boom_ans = room.resolve_boom_program(q)
        if isinstance(boom_ans, dict) and boom_ans.get("ok") and isinstance(boom_ans.get("data"), dict):
            bdata = boom_ans["data"]
            pid = str(bdata.get("program") or "").strip()
            puid = str(bdata.get("program_uuid") or "").strip() or None
            if pid:
                prog_ans = room.program(pid, live=False)
                if isinstance(prog_ans, dict) and prog_ans.get("ok") and isinstance(prog_ans.get("data"), dict):
                    return [_program_from_room_row(prog_ans["data"], uuid=puid)]
                err = (prog_ans or {}).get("error") if isinstance(prog_ans, dict) else None
                if not (isinstance(err, dict) and err.get("code") == "not_found"):
                    _check_room_answer(prog_ans, "program")
            return [Program(uuid=puid or pid or q, title=pid or q, handle=pid or q)]
        err = (boom_ans or {}).get("error") if isinstance(boom_ans, dict) else None
        if not (isinstance(err, dict) and err.get("code") in ("not_found", "invalid_argument")):
            _check_room_answer(boom_ans, "resolve_boom_program")

    all_progs = _room_programs(room)
    needle = q.casefold()
    matched: list[Program] = []
    for row in all_progs:
        pid = str(row.get("id") or "")
        title = str(row.get("title") or "")
        if needle in title.casefold() or needle in pid.casefold():
            matched.append(_program_from_room_row(row))
    return matched


def is_result_page(name: str) -> bool:
    from oc_view_find import page_title

    return page_title(plain(name)) is not None


async def result_human(wf: Any, page: str) -> str | None:
    """A Manager fork's result page -> its `🗣️ For the human` child's note, from the page's own
    `For the human -> [ap:...]` line (live or archived); None when it has none."""
    from oc_view_find import page_facts

    _, note = await wf.read_note(page)
    child = page_facts(note)["humanHandle"]
    if not child:
        return None
    _, text = await wf.read_note(child)
    return re.sub(r"^\s*\[note:[^\]\n]*\]\n", "", text.lstrip("\n")).strip("\n")


async def result_lookup(
    wf: Any,
    query: str,
    *,
    room: Any,
    history_db: Path | None = None,
) -> list[ForkPage]:
    """Resolve fork result pages strictly from Room (open_sessions, sessions_born, reports) and History
    (labelled historical). For an explicit handle not in Room/History, reads that single Workflowy note
    visibly (zero swallow, zero local sift cache)."""
    q = query.strip()
    pages = _room_fork_pages(room)
    seen_handles = {p.handle.upper() for p in pages}
    for hist in _history_fork_pages(history_db):
        if hist.handle.upper() not in seen_handles:
            pages.append(hist)
            seen_handles.add(hist.handle.upper())

    ap = _normalize_ap(q)
    if ap is not None or HANDLE.fullmatch(q):
        target = (ap or q).upper()
        direct = [p for p in pages if p.handle.upper() == target]
        if direct:
            return direct
        # Explicit handle not recorded as a program or fork socket in Room/History: read the single node visibly.
        name, _ = await wf.read_note(ap or q)
        clean_name = re.sub(r"^\[name:[^\]]*\]\s*", "", name)
        if is_result_page(clean_name):
            return [ForkPage(handle=ap or q, title=plain(clean_name), source="workflowy")]
        return []

    needle = q.casefold()
    return [
        p
        for p in pages
        if needle in p.title.casefold() or needle in p.handle.casefold()
    ]


def parcel(root: str) -> dict:
    """A self-contained, unnamed PROGRAMS view: tags, postfix policy and modified-ascending sort included."""
    return {
        "kind": "lightning_rod",
        "root_uuid": root,
        "match_scope": "name",
        "lightning": {"mode": "render_tags", "match_scope": "name", "tags": list(TAGS), "postfix_policy": "slice"},
        "sort_by": "modified",
        "sort_direction": "asc",
    }


def view_visit(p: Program, value: dict) -> dict:
    """Use View's existing pick wire format and FNV-1a/base36 root key (static/view-history.js rootKey)."""
    wire = json.dumps(["parcel", value], ensure_ascii=False, separators=(",", ":"))
    hashed = 0x811C9DC5
    for ch in wire:
        hashed = ((hashed ^ ord(ch)) * 0x01000193) & 0xFFFFFFFF
    key = ""
    while hashed:
        hashed, digit = divmod(hashed, 36)
        key = "0123456789abcdefghijklmnopqrstuvwxyz"[digit] + key
    label = "🗣️ For the human · " + p.title
    return {
        "schemaVersion": 1,
        "op": "visit",
        "key": "pick:parcel:" + (key or "0"),
        "root": {
            "id": 1,
            "root": True,
            "kind": "pick",
            "pick": "parcel",
            "name": label,
            "metadataVersion": 1,
            "description": "#prog-human + #fog-dan · modified, oldest first",
            "selection": {"kind": "parcel", "value": value, "label": label, "name": label, "body": True},
        },
    }


def push_view(p: Program, value: dict) -> None:
    request = urllib.request.Request(
        PANE + "/api/view/roots",
        data=json.dumps(view_visit(p, value)).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(f"View HTTP {error.code}: {error.read().decode('utf-8', errors='replace')}") from error
    if data.get("error") or not data.get("opened"):
        raise RuntimeError("View did not register the parcel: " + json.dumps(data))


# @beacon[
#   id=opc-human@run,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Resolve one program strictly from Room.programs()/Room.program(), print its unnamed PROGRAMS parcel (modified asc), publish it to shared View Recent roots and optionally push the modal; fork result pages resolve strictly from Room.open_sessions(role='manager_fork'), Room.sessions_born, Room.reports, and labelled History with zero program-root tag scans, zero sift caches, and zero swallows.,
# ]
async def run(args, *, room: Any = None, history_db: Path | None = None) -> int:
    """Publish one program's human accounts; stdout is the parcel alone, diagnostics go to stderr. A fork's result
    page prints its human child's text on stdout instead."""
    from engine.room import Room

    owned_room = room is None
    active_room = Room.open() if owned_room else room
    try:
        async with _open_wf() as wf:
            query = args.program.strip()
            matches = lookup_programs(active_room, query)
            pages: list[ForkPage] = []
            if not matches:
                pages = await result_lookup(wf, query, room=active_room, history_db=history_db)

            if pages:
                if len(pages) != 1:
                    print(f"0 programs and {len(pages)} fork result pages match {args.program!r}.", file=sys.stderr)
                    for page in pages:
                        print(f"  {page.handle} · {page.title}", file=sys.stderr)
                    print("Re-run with one page's handle.", file=sys.stderr)
                    return 2
                chosen = pages[0]
                text = await result_human(wf, chosen.handle)
                if text is None:
                    print(
                        f"{chosen.handle} is a fork's result page with no 🗣️ For the human child (a boom-only result, "
                        f"an older page, or a fork that ended before reporting): the page itself is the record "
                        f'(oc.sh view "{chosen.handle}").',
                        file=sys.stderr,
                    )
                    return 1
                print(text, flush=True)
                label = " · historical copy" if chosen.source == "historical" else ""
                print(
                    f"(a fork's result page {chosen.handle}{label}: its account printed; nothing published to View)",
                    file=sys.stderr,
                )
                return 0

            if len(matches) != 1:
                print(f"{len(matches)} programs match {args.program!r}.", file=sys.stderr)
                for p in matches:
                    print(f"  {p.title}\n    {p.handle} · {p.manager}", file=sys.stderr)
                if matches:
                    print("Re-run with a longer fragment or a handle; nothing pushed.", file=sys.stderr)
                return 2

            p = matches[0]
            root_uuid = await _resolve_uuid(wf, p.uuid)
            resolved_prog = Program(uuid=root_uuid, title=p.title, handle=p.handle, manager=p.manager)
            value = parcel(resolved_prog.uuid)
            print(json.dumps(value, ensure_ascii=False), flush=True)
            errors = []
            if args.view:
                try:
                    await asyncio.to_thread(push_view, resolved_prog, value)
                    print("View ← 🕘 Recent roots on phone and desktop (open the list, then this program).", file=sys.stderr)
                except Exception as error:
                    errors.append("View push failed: " + str(error))
            if args.modal:
                try:
                    note = await _call_push_modal(wf, [resolved_prog.uuid], list(TAGS), args.tab, "tags", sort_by="modified")
                    print(note, file=sys.stderr)
                except Exception as error:
                    errors.append("Modal push failed: " + str(error))
            for error in errors:
                print(error, file=sys.stderr)
            return 1 if errors else 0
    finally:
        if owned_room:
            active_room.store.close()


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        description="One program's For-the-human pages, by name fragment (case-insensitive) or handle.",
        epilog="Prints an unnamed PROGRAMS parcel: prog-human + fog-dan, full slice postfix policy, modified asc. "
        "Suppression above the selected root (and on the root itself) does not hide its pages. "
        "View publishes to shared Recent roots; it does not switch an already-open document. "
        "Program lookup reads Room.programs() / Room.program() (zero Workflowy program-root tag scan). "
        "A Manager fork's result page resolves from Room (open_sessions, sessions_born, reports) and labelled "
        "History, printing its For the human child's text instead.",
    )
    result.add_argument(
        "program",
        help='name fragment (e.g. "Millions of events") or [ap:CORE], UUID, 8-hex handle '
        "(a program root, or a fork's result page)",
    )
    result.add_argument(
        "--view",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="publish in View's Recent roots on phone and desktop (default: true; --no-view prints only)",
    )
    result.add_argument("--modal", action="store_true", help="also push to the Workflowy Markdown modal")
    result.add_argument("--tab", help="connected Workflowy tab alias or endpoint id (default: daemon's connected/default tab)")
    return result


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (RuntimeError, OSError, ValueError, KeyError, sqlite3.Error) as error:
        print("human: " + str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
