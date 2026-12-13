#!/usr/bin/env python3
"""oc_peek.py — grep → pin → window over a session's history. The boom answers *what's the status?*;
oc_peek answers *what exactly happened here?*

    oc.sh peek ("[ap:PROG]" [--worker current|all|N] | --sid SID)     # Conductor by default; ses_… or cc-…
        --index [--all]                one line per message (newest 40 by default; --all for whole history):
                                       '#126 13:48 219.6s assistant [thinking, wf.node×2, shell] "first ~90 chars"'
        --grep TEXT [--regex] [--all]  search reasoning, text, tool inputs and outputs (first 40 hits; --all for all)
        --at IDX [--before 3 --after 5]   the window: thinking + text + tool input/output for IDX-3..IDX+5
        --turns N | --since 10m        the 'recent' shortcuts when an index is not needed (units s/m/h/d)
        --tools none|names|io          how tool parts render inside a window (default io for --at; names otherwise)
        --all | --full | --crop N      default guards huge parts head+tail; --all/--full prints whole; --crop N crops chars
    oc.sh peek "[ap:PROG]" --wait-steer "[ap:STEER]" --deadline 2026-11-22T12:50:00Z
                                       exact recorded relay: wait in the foreground for its reply and live disposition

The message index is the 0-based position in GET /api/session/{id}/message, oldest first — append-only, so it is a
stable pin: grep to find, window to read (the node.search → node.read(offset, limit) pattern). Every message type shows:
an assistant's thinking, text and tool calls; a user, synthetic or system message's text; a shell command and its
output; a compaction's summary; the idle marker closing each run, with its outcome. --sid accepts an exact id or a
literal id prefix (the boom's `--workers` prints sid8 = ses_ + 8 hex); Room alone resolves it — Room.session for the
exact id (a cold session included, a bare Claude UUID prefixed through the shared codec), then every Room.sessions page
for a prefix, whose ambiguity is judged only after the last page; an unread Room is UNKNOWN, never an empty answer.
Plain UTF-8 text, never a modal push, never a send. Default mode: --index.

Claude Code sessions (`cc-…`, a Conductor, seat, quick worker or helper on the Claude host) read the same way: --sid
takes the exact id, a bare UUID or cc- plus a literal hex prefix, and a program whose current Conductor runs on
Claude peeks it (its workers: the sessions it dispatched). The history is the session's native Claude
Code transcript, in the same shapes (oc_claude_view): one assistant message per model response with its tool calls and
their results, prompts and steers as user, background-task notifications (a worker's return) as synthetic; the index is
the position in that list, append-only like OpenCode's. Status is the canonical phase Room holds: busy · waiting ·
idle · ended · unknown.

When the live copy is gone or unreadable, the same command reads History's reduced copy, without restoring it.
--original tries the verified full original before History (live still wins). Every session block names its copy;
History omits thinking/tool outputs and keeps tool inputs as short previews. History keys also work with --sid.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from datetime import datetime, timedelta

from oc_backend import EXIT_RUNNING, is_agy_handle, is_claude_handle
from oc_claude_view import inventory as claude_inventory
from oc_claude_view import archived_sessions, claude_handle, conversation, CopyUnavailable
from oc_claude_view import is_agy_id, is_claude_id, phase_note
from oc_client import msg_tools, tool_output_text
import oc_receipt
from workflowy_read import split_node_read
from oc_common import (
    AP_RE,
    WorkflowyHTTP,
    cap_list,
    row_backend,
    extract_yaml_block,
    hms,
    model_ref_str,
    msg_cost,
    msg_created,
    msg_text,
    msg_tokens,
    msg_type,
    note_json,
    oc_messages,
    oc_sessions,
    oc_status,
    pick_workers,
    run_bounded,
    sessions_by_id,
    who,
)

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
STEER_HEADER = re.compile(r"(?m)^\*Sent by oc_steer\.py · steer to the Conductor · session "
                          r"`(?P<sid>(?:ses_|cc-|agy-)[\w-]+)` · status at send: \*\*[^\n]*?\*\* · (?P<delivery>[^\n]+)\*$")
STEER_ID = re.compile(r"\b(?:msg_[A-Za-z0-9]+|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\b",
                      re.I)
RELAY_FROM = re.compile(r"(?m)^Relay from: +((?:ses_|cc-|agy-)[A-Za-z0-9_-]+)[ \t]*$")
DECISION_NAME = re.compile(r"^(?:\[name: [^]]+\]\s*)?(?:\[ap:[A-Za-z0-9]+\]\s*)?[^\w]*DECISION\b"
                           r"|(?<!\S)#prog-decision(?:--[\w-]+)?(?=\s|$)")


def utc_deadline(value: str) -> datetime:
    """The same absolute UTC deadline stated in the steer, not a new duration from each read."""
    if value.endswith(" UTC"):
        value = value.removesuffix(" UTC") + "+00:00"
    try:
        deadline = datetime.fromisoformat(value)
        if deadline.utcoffset() == timedelta(0):
            return deadline
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("use an absolute UTC deadline, e.g. 2026-11-22T12:50:00Z")


async def _live_note(wf, handle: str) -> tuple[str, str]:
    # Do not silently promote an archived record to a live disposition.
    raw = await wf.read_note_text(handle)
    if (note_json(raw) or {}).get("error"):
        first, _, _ = raw.partition("\n")
        raise RuntimeError(f"could not read {handle} live: {first or 'no note returned'}")
    archived, name, body = split_node_read(raw)
    if archived or not name:
        raise RuntimeError(f"could not read {handle} live: {'archived node' if archived else 'no note returned'}")
    return name, body


def _steer_input(note: str) -> tuple[str, str, str, str | None]:
    # Only the send header can supply the session and message ID, never a quote in the steer's body.
    _, _, tail = note.lstrip("\n").partition("\n\n")
    header, _, message = tail.partition("\n\n")
    m = STEER_HEADER.match(header)
    if not m or not (mid := STEER_ID.search(m["delivery"])):
        raise ValueError("the Steer AP has no recorded Conductor session and native message ID")
    relay = RELAY_FROM.search(message)
    return m["sid"], mid[0], m["delivery"], relay[1] if relay else None


def _after_steer(sid: str, mid: str) -> list[dict] | None:
    if is_agy_handle(sid):
        import oc_agy
        from oc_claude_view import agy_events_to_messages
        conn = oc_agy.connect(wait=False)
        receipt = oc_agy.call(conn, "receipt", execution_id=sid, message_uuid=mid)
        if not isinstance(receipt, dict) or not receipt.get("consumed") or type(receipt.get("consumption_step")) is not int:
            return None
        gen = receipt.get("generation")
        cstep = receipt["consumption_step"]
        page = oc_agy.events_all(conn, sid)
        rows = page["rows"]
        found = next((i for i, r in enumerate(rows)
                      if r.get("generation") == gen and r.get("step_index") == cstep), None)
        if found is None:
            return None
        return agy_events_to_messages(rows[found + 1:], host=conn, eid=sid, include_tool_bodies=True)
    if not is_claude_handle(sid):
        from oc_ask import opencode_after
        return opencode_after(sid, mid)[0]
    from oc_claude_view import messages
    history = messages(sid)
    found = next((i for i, m in enumerate(history) if m["id"] == mid and msg_type(m) == "user"), None)
    return history[found + 1:] if found is not None else None


def _captured_decisions(window: list[dict]) -> set[str]:
    """Legacy replies can cite a Decision the Conductor captured in this input's own window."""
    handles = set()
    for m in window:
        for tool in msg_tools(m):
            args = tool["input"]
            params = args.get("params") if isinstance(args, dict) else None
            if (not isinstance(params, dict) or args.get("verb") != "point.capture"
                    or tool["status"] != "completed" or not DECISION_NAME.search(str(params.get("name") or ""))):
                continue
            ack = note_json(tool["output"]) or {}
            ap = ack.get("ap_id") or (ack.get("detail") or {}).get("ap_id")
            if ack.get("success") and isinstance(ap, str) and AP_RE.fullmatch(ap):
                handles.add(ap)
    return handles


async def _steer_disposition(wf, program: str, steer: str, mid: str, relay: str | None, after: list[dict],
                             *, quick: bool, claude: bool) -> tuple[bool, str, str, str]:
    """(linked pair?, chat reply, live record, read gap). Unlinked chat is only cutoff evidence."""
    from oc_ask import cut_window
    window, _ = cut_window(after)

    def cites(text: str) -> bool:
        return steer.casefold() in text.casefold() or any(
            re.search(rf"(?<![\w-]){re.escape(key)}(?![\w-])", text) for key in (mid, relay) if key)

    replies = [(i < len(window), msg_text(m)) for i, m in enumerate(after)
               if msg_type(m) == "assistant" and (claude or m.get("finish") or (m.get("time") or {}).get("completed"))
               and msg_text(m).strip()]
    # Consider a completed assistant step, not the session's idle state: a Conductor can have background work.
    links = [(own, reply, [m[0] for m in AP_RE.finditer(reply)]) for own, reply in replies]
    captured = _captured_decisions(window)
    candidates = dict.fromkeys(sorted(captured) + [
        h for own, reply, hs in links if own or cites(reply) for h in hs if h not in (program, steer)
    ])
    seen_reply = next((r for own, r, hs in reversed(links)
                       if cites(r) or (own and (hs or "quick_state.record" in r))), "")
    record, gap = "", ""

    if quick:
        _, root = await _live_note(wf, program)
        state = (extract_yaml_block(root, "quick_state") or {}).get("quick_state") or {}
        line = state.get("record") if isinstance(state, dict) else None
        if isinstance(line, str) and cites(line):
            record = f"quick_state.record · {program}\n{line}"
            for own, reply, hs in links:
                if (own or cites(reply)) and (program in hs or "quick_state.record" in reply):
                    return True, reply, record, ""

    async def decisions(handles):
        nonlocal record, gap
        for handle in handles:
            try:
                name, body = await _live_note(wf, handle)
            except (RuntimeError, OSError) as e:
                gap = str(e).splitlines()[0]
                continue
            if not DECISION_NAME.search(name) or not body.strip():
                continue
            linked = cites(body)
            if not linked and (relay or handle not in captured):
                continue
            decision = f"DECISION · {handle}\n" + body.rstrip("\n")
            for own, reply, hs in links:
                if handle in hs and (own or linked):
                    return True, reply, decision, ""
            if not record:
                record = decision
        return None

    if pair := await decisions(candidates):
        return pair
    if relay and not record:
        # An acceptance can be written before the chat reply, even outside the Conductor's current tool window.
        # Search just this unique relay witness in the program's DECISIONs; read any hit live before using it.
        hits = await wf.call("node", "search", {"root_handle": program, "name_filter": "DECISION",
                                               "query": relay, "case_sensitive": True, "context_lines": 0})
        if error := (note_json(hits) or {}).get("error"):
            gap = str(error)
        found = [m[0] for line in hits.splitlines() if line.startswith("Matched ")
                 and (m := AP_RE.search(line)) and m[0] not in candidates]
        if pair := await decisions(dict.fromkeys(found)):
            return pair
    return False, seen_reply, record, gap


# @beacon[
#   id=oc-peek@wait_steer,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Foreground wait on one recorded Conductor steer across OpenCode, Claude and Antigravity/Neon until its original UTC cutoff. Follow the native input ID (via host receipt consumption_step + stored events for agy-), return the matching chat reply and live DECISION or quick state record, and report any partial evidence at cutoff without resending or choosing a launcher.,
# ]
def wait_steer(program: str, steer: str, deadline: datetime, *, clock=time.monotonic, wall=time.time,
               sleep=time.sleep, out=print) -> int:
    """Read only. The deadline bounds history and Workflowy I/O as well as sleeps; evidence seen late is not an answer."""
    from oc_ask import POLL
    cutoff = clock() + deadline.timestamp() - wall()
    until = deadline.isoformat().replace("+00:00", "Z")
    delivery, reply, record, gap = "record not read before cutoff", "", "", ""
    sid = mid = relay = quick = None

    async def start():
        async with WorkflowyHTTP() as wf:
            _, text = await _live_note(wf, steer)
            return text

    async def inspect(after):
        nonlocal quick
        async with WorkflowyHTTP() as wf:
            if quick is None:   # quick or full by Room's kind (§5), never a root-note re-read
                from engine.room import Room
                room = Room.open()
                try:
                    quick = (room.program(program).get("data") or {}).get("kind") == "quick"
                finally:
                    room.store.close()
            return await _steer_disposition(wf, program, steer, mid, relay, after,
                                             quick=quick, claude=is_claude_handle(sid))

    async def history():
        return await asyncio.to_thread(_after_steer, sid, mid)

    while (remaining := cutoff - clock()) > 0:
        try:
            if sid is None:
                text = run_bounded(start, remaining)
                try:
                    sid, mid, delivery, relay = _steer_input(text)
                except ValueError as e:
                    out(f"Cannot follow {steer}: {e}. Nothing was sent.")
                    return 1
            if (remaining := cutoff - clock()) <= 0:
                break
            after = run_bounded(history, remaining)
            if after is not None:
                delivery = "delivered; exact input is in the Conductor's conversation"
                if (remaining := cutoff - clock()) <= 0:
                    break
                complete, said, saved, gap = run_bounded(lambda: inspect(after), remaining)
                if clock() >= cutoff:
                    break
                if complete:
                    out(f"Answer to {steer} · {sid} · {mid} (before {until})")
                    out(f"Conductor reply:\n{said}\n\n{saved}")
                    return 0
                reply, record = said or reply, saved or record
        except Exception as e:  # A read gap says nothing about the Conductor's judgment.
            gap = str(e).splitlines()[0] if str(e) else type(e).__name__
        if (remaining := cutoff - clock()) > 0:
            sleep(min(POLL, remaining))

    out(f"No complete answer observed for {steer} by {until}.")
    out(f"Delivery: {delivery}" + (f" · {sid} · {mid}" if sid else ""))
    if reply:
        out(f"Reply evidence (not a complete answer):\n{reply}")
    if record:
        out(f"Live disposition read before cutoff:\n{record}")
    if gap:
        out(f"Last read gap: {gap}")
    return EXIT_RUNNING


# ----------------------------------------------------------------------------- session selection


def _pick_workers_for_conductor(parent_sid: str, sessions: list[dict], which: str, status: dict[str, str]) -> list[dict]:
    """Select workers beneath parent_sid; handles Neon Conductors whose workers link via metadata.parent_seat."""
    if is_agy_id(parent_sid):
        def linked(s: dict) -> bool:
            md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
            return parent_sid in (s.get("parentID"), md.get("parent_seat"), md.get("conductor_sid"), md.get("conductor"))
        kids = sorted([s for s in sessions if s.get("id") != parent_sid and linked(s)],
                      key=lambda s: (s.get("time") or {}).get("updated", 0), reverse=True)
        if not kids:
            return []
        if which == "all":
            return kids
        if which == "current":
            live = [k for k in kids if status.get(k["id"], "idle") != "idle"]
            return [live[0] if live else kids[0]]
        try:
            n = int(which)
        except ValueError:
            raise SystemExit(f"--worker/--workers expects current | all | N, got '{which}'")
        return kids[: max(0, n)]
    return pick_workers(parent_sid, sessions, which, status)


# @beacon[
#   id=oc-peek@select_sessions,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Select a program's fresh canonical Room holder and all paged linked members off-loop; one --sid is answered by Room alone through _room_targets. Unknown never selects an older holder, only proved non-live permits tenure History fallback, and complete native copies retain their existing router.,
# ]
async def select_sessions(args: argparse.Namespace, sessions: list[dict], status: dict[str, str]) -> list[dict]:
    """Program selection uses fresh Room evidence and proved-non-live History fallback; --sid delegates to Room."""
    if args.sid:
        return _room_targets(args.sid)[0]
    agy_error = getattr(args, "_agy_error", "")

    def history_only():
        try:
            live_ids = {s['id'] for s in sessions}
            return archived_sessions(live_ids)
        except Exception as error:
            print(f"  (note: History is unavailable ({error}))")
            return []

    if not args.program:
        raise SystemExit("give a program handle (with optional --worker) or --sid")
    import oc_meta
    from engine.meta.rules import ConductorUnknown
    by_id = sessions_by_id(sessions)

    def program_read():
        with oc_meta.open_room() as room:
            members, pages = oc_meta._room_pages(lambda cursor: room.program(
                args.program, sessions=True, fresh=True, index_only=False, include_history=True, cursor=cursor))
            first = pages[0]
            error = next((p["error"] for p in pages if p.get("error")), None)
            if error:
                first = {**first, "error": error}
            if (first.get("error") or {}).get("code") == "not_found":
                raise LookupError((first.get("error") or {}).get("message") or "program not found")
            holder = (first.get("data") or {}).get("holder") or {}
            current = oc_meta._room_holder_verdict({**first, "data": holder}, args.program)
            tenures = []
            if current is None:
                tenures, history_pages = oc_meta._room_pages(lambda cursor: room.tenures(
                    f"program:{args.program}", cursor=cursor))
                if any(p.get("error") for p in history_pages):
                    raise ConductorUnknown(f"{args.program}: tenure coverage is unknown")
            return current, members, tenures

    try:
        current, members, tenures = await asyncio.to_thread(program_read)
    except (ConductorUnknown, LookupError) as error:
        raise SystemExit(f"{args.program}: {error} — use --sid") from None
    historical = []
    if not current or current[0] not in by_id or args.worker:
        historical = history_only()
    history_by_id = sessions_by_id(historical)
    sid = current[0] if current else next(
        (t["session"] for t in sorted(tenures, key=lambda t: int(t.get("number") or 0), reverse=True)
         if t.get("session") in history_by_id), None)
    if not sid:
        raise SystemExit(f"{args.program}: no registry row has a live or History session (rows: {len(tenures)}) "
                         "— use --sid")
    conductor = by_id.get(sid) or history_by_id.get(sid) or {'id': sid}
    if not args.worker:
        return [conductor]
    pool = {s["id"]: s for s in sessions + historical}
    canonical = {row["id"]: oc_meta._room_native(row, pool.get(row["id"])) for row in members}
    canonical.update((s["id"], s) for s in historical if s["id"] not in canonical)
    workers = _pick_workers_for_conductor(conductor["id"], list(canonical.values()), args.worker, status)
    if not workers:
        raise SystemExit(f"{conductor.get('title')}: no worker (child) sessions")
    return workers


# ----------------------------------------------------------------------------- one --sid, Room alone

SID_ALIASES = ('claude:', 'opencode:', 'antigravity:')


def _sid_name(handle: str) -> str:
    """One --sid as typed: its History-key alias (`claude:`/`opencode:`/`antigravity:`) stripped, never corrected."""
    text = str(handle or "").strip().strip("`'\"")
    return text.split(':', 1)[1] if text.startswith(SID_ALIASES) else text


def _sid_lookup(text: str) -> tuple[str | None, str | None]:
    """An exact canonical id through the shared identity codecs (a bare Claude UUID becomes its cc- id), else the
    literal id prefix as typed. Never a native listing, never a guess."""
    from session_ids import parse_session_id
    if is_claude_handle(text):                       # cc-… or a bare canonical UUID
        exact, _prefix = claude_handle(text)
        return (exact, None) if exact else (None, text)
    try:
        return parse_session_id(text, min_opencode_len=1).canonical_id, None
    except ValueError:
        return (None, text) if ":" not in text else (None, None)


def _room_target(row: dict, coverage: dict | None) -> tuple[dict, str, bool]:
    """One Room session item in the session shape peek renders, with its canonical phase reading and coverage."""
    from engine.meta.rules import PHASE_READINGS
    entry = (coverage or {}).get(row.get("backend"))
    state = entry.get("state") if isinstance(entry, dict) else entry
    backend_ok = state in (None, "ok")
    reading = PHASE_READINGS.get(str(row.get("phase") or "unknown").lower(), ("UNKNOWN", None))[0]
    metadata = {"parent_seat": row["parent"]} if row.get("parent") else None
    target = {"id": row["id"], "title": row.get("title") or "", "agent": row.get("agent"),
              "model": row.get("model"), "parentID": row.get("parent"), "metadata": metadata}
    return target, (reading.lower() if backend_ok else "unknown"), backend_ok


def _open_room():
    """A read-only Room over the one engine store; the caller closes it. Tests inject their own Room here."""
    from engine.room import Room
    return Room.open()


def _prefix_backend(prefix: str) -> str | None:
    """The one backend a literal id prefix can name (every runtime session id starts with its own backend's prefix)."""
    for start, backend in (("ses_", "opencode"), ("cc-", "claude"), ("agy-", "antigravity")):
        if prefix.startswith(start):
            return backend
    return None


def _room_prefix_rows(room, prefix: str) -> tuple[list[dict], dict]:
    """Every Room page of one literal id prefix, drained before any ambiguity is judged. An unread index or backend
    coverage makes any candidate count UNKNOWN — never a no-match and never a unique proof."""
    backend = _prefix_backend(prefix)
    if backend is None:
        raise SystemExit(f"❌ no session matches {prefix!r} (no runtime session id starts with it)")
    rows, cursor, coverage, used = [], None, {}, set()
    while True:
        if cursor is not None:
            if cursor in used:
                raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room repeated its cursor")
            used.add(cursor)
        page = room.sessions(prefix=prefix, limit=500, cursor=cursor)
        coverage = page.get("coverage") or coverage
        error = page.get("error") or {}
        reason = str(error.get("message") or error.get("code")) if error else (
            "Room answered not ok" if page.get("ok") is False else "")
        if reason:
            raise SystemExit(f"❌ {prefix!r} cannot be resolved: session coverage is unknown ({reason})")
        if not isinstance(page.get("items"), list):
            raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room returned no items list")
        for source in ("store", backend):
            entry = (page.get("coverage") or {}).get(source)
            state = entry.get("state") if isinstance(entry, dict) else entry
            if state != "ok":
                raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room coverage for {source} is "
                                 f"{state or 'missing'}")
        rows.extend(item for item in page["items"] if isinstance(item, dict) and item.get("id"))
        more = page.get("has_more")
        if not isinstance(more, bool):
            raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room returned no has_more flag")
        if not more:
            return rows, coverage
        nxt = page.get("next_cursor")
        if not isinstance(nxt, str) or not nxt:
            raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room returned no next cursor")
        if nxt == cursor or nxt in used:
            raise SystemExit(f"❌ {prefix!r} cannot be resolved: Room repeated its cursor")
        cursor = nxt


def _resolve_in_room(room, text: str) -> tuple[list[dict], dict[str, str], dict[str, bool]]:
    """An exact id through Room.session (a cold session included), its literal prefix only after every Room page."""
    exact, prefix = _sid_lookup(text)
    if exact:
        answer = room.session(exact)
        error = answer.get("error") or {}
        if not error:
            data = answer.get("data") or {}
            if not data.get("id"):
                raise SystemExit(f"❌ {text!r} cannot be resolved: Room returned no session data")
            target, status, backend_ok = _room_target(data, answer.get("coverage"))
            return [target], {target["id"]: status}, {target["id"]: backend_ok}
        if error.get("code") != "not_found":
            raise SystemExit(f"❌ {text!r} cannot be resolved: session coverage is unknown "
                             f"({error.get('message') or error.get('code')})")
        prefix = prefix or exact
    if not prefix:
        raise SystemExit(f"❌ {text!r} is not a session id (a ses_… id, a cc-… or bare Claude UUID, an agy-… id, "
                         "or a literal id prefix)")
    rows, coverage = _room_prefix_rows(room, prefix)
    unique = {row["id"]: row for row in rows}
    if not unique:
        raise SystemExit(f"❌ no session matches {text!r} (an exact id, a bare Claude UUID, or a literal id prefix)")
    if len(unique) > 1:
        listing = "\n".join(f"  {sid}  {(row.get('title') or '')[:70]}" for sid, row in list(unique.items())[:8])
        raise SystemExit(f"❌ {text!r} is ambiguous ({len(unique)} sessions start with it); give more characters:\n"
                         f"{listing}")
    row = next(iter(unique.values()))
    target, status, backend_ok = _room_target(row, coverage)
    return [target], {target["id"]: status}, {target["id"]: backend_ok}


# @beacon[
#   id=oc-peek@room_targets,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Resolve one --sid through Room alone: exact ids through Room.session (a bare Claude UUID prefixed by the shared codec, a cold session included), literal runtime-id prefixes through every Room.sessions page with ambiguity judged only after the last page. An unread or missing Room, store or backend coverage is UNKNOWN, never an empty, unique or no-match answer.,
# ]
def _room_targets(handle: str) -> tuple[list[dict], dict[str, str], dict[str, bool]]:
    """Resolve one --sid through Room alone; an unread or missing Room is UNKNOWN, never an empty success."""
    text = _sid_name(handle)
    if not text:
        raise SystemExit("give a session id or a literal id prefix after --sid")
    exact, prefix = _sid_lookup(text)
    if exact is None and _prefix_backend(prefix or "") is None:
        raise SystemExit(f"❌ no session matches {text!r} (no runtime session id starts with it)")
    try:
        room = _open_room()
    except Exception as error:  # noqa: BLE001 — no Room means no identity proof
        raise SystemExit(f"❌ {text!r} cannot be resolved: Room is unavailable "
                         f"({str(error).splitlines()[0] if str(error) else type(error).__name__})") from None
    try:
        return _resolve_in_room(room, text)
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 — an unread Room is UNKNOWN, never a not-found or an empty list
        raise SystemExit(f"❌ {text!r} cannot be resolved: session coverage is unknown "
                         f"({str(error).splitlines()[0] if str(error) else type(error).__name__})") from None
    finally:
        close = getattr(getattr(room, "store", None), "close", None)
        if callable(close):
            try:
                close()
            except Exception:  # noqa: BLE001 — its owner already closed it
                pass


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
    """Head-and-tail guard for huge single window parts (lines or chars); leaves normal parts untouched."""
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
            head_chars = GUARD_HEAD_CHARS
            break
        head.append(ln)
        head_chars += len(ln) + 1
    rest = lines[len(head):]
    tail_rev: list[str] = []
    tail_chars = 0
    for ln in reversed(rest):
        if len(tail_rev) >= GUARD_TAIL_LINES:
            break
        if tail_rev and tail_chars + len(ln) + 1 > GUARD_TAIL_CHARS:
            break
        if not tail_rev and len(ln) > GUARD_TAIL_CHARS:
            tail_rev.append(ln[-GUARD_TAIL_CHARS:])
            tail_chars = GUARD_TAIL_CHARS
            break
        tail_rev.append(ln)
        tail_chars += len(ln) + 1
    tail = list(reversed(tail_rev))
    omitted_lines = max(0, len(lines) - len(head) - len(tail))
    shown_chars = sum(len(x) for x in head) + sum(len(x) for x in tail)
    omitted_chars = max(0, len(s) - shown_chars)
    if omitted_lines == 0 and omitted_chars == 0:
        return s
    elision = (f"… [+{omitted_lines} more lines ({omitted_chars:,} chars) · {flag}]"
               if omitted_lines > 0 else f"… [+{omitted_chars:,} more chars · {flag}]")
    return "\n".join([*head, elision, *tail])


def items(m: dict) -> list[dict]:
    """A message's readable pieces: an assistant's `content` items (text · reasoning · tool); any other message is one
    piece of its own type carrying its text, or its fields when it has none (an idle marker's outcome, a switch)."""
    if msg_type(m) == "assistant":
        return list(m.get("content") or [])
    text = msg_text(m)
    if not text:
        rest = {k: v for k, v in m.items() if k not in ("id", "time", "type", "metadata", "sessionID")}
        text = json.dumps(rest, ensure_ascii=False, default=str) if rest else ""
    return [{"type": msg_type(m), "text": text}]


def piece_kind(p: dict) -> str:
    t = p.get("type")
    if t == "reasoning":
        return "thinking"
    if t == "tool":
        return f"tool:{p.get('name', '?')}"
    if t in ("text", "user", "synthetic", "system"):
        return "text"
    return str(t or "?")


def part_kinds(pieces: list[dict]) -> list[str]:
    kinds: list[str] = []
    for p in pieces:
        k = piece_kind(p)
        if k.startswith("tool:") or k not in kinds:
            kinds.append(k)
    return kinds


def short_tool_name(name: str | None) -> str:
    """Shorten verbose MCP tool names for compact --index display (mcp__workflowy__node → wf.node)."""
    n = name or "?"
    for pre in ("mcp__workflowy__", "mcp_workflowy_", "workflowy_", "workflowy-"):
        if n.startswith(pre):
            return "wf." + n[len(pre):]
    if n in ("mcp__context__context_status", "mcp_context_context_status"):
        return "context_status"
    if n.startswith("mcp__") and "__" in n[5:]:
        server, tool = n[5:].split("__", 1)
        return f"{server}.{tool}"
    return n


def index_part_kinds(pieces: list[dict]) -> list[str]:
    """Compact part badges for --index: short tool names with repeats collapsed as name×N."""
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


def first_words(pieces: list[dict]) -> str:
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


def tool_io(p: dict) -> tuple[str, str, str]:
    st = p.get("state") or {}
    inp = st.get("input")
    inp_s = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False, indent=1, default=str) if inp is not None else ""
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
#   comment=Render compact --index lines (stable #idx pins, duration, compact role, short/collapsed tool badges, preview); caps to the newest limit messages via oc_common.cap_list(tail=True) with a leading +N more earlier · --all line when truncated.,
# ]
def render_index(msgs: list[dict], *, limit: int | None = None, agent: str | None = None) -> None:
    """Stable message pins plus stored created→completed wall seconds; missing/live durations stay unknown."""
    indexed = list(enumerate(msgs))
    shown, more = cap_list(indexed, limit, flag="--all", noun="earlier", tail=True)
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
        print(f"#{idx:<4} {hms(msg_created(m))} {duration:>6} {role} [{', '.join(index_part_kinds(pieces))}]{err} \"{first_words(pieces)}\"")


# @beacon[
#   id=auto-beacon@render_grep-np6r,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Grep reasoning, text and tool I/O with compact short tool labels, regex-match span guarding, and oc_common.cap_list default capping (--all for every hit).,
# ]
def render_grep(
    msgs: list[dict],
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
            fields: list[tuple[str, str]] = []
            if p.get("type") == "tool":
                _st, inp_s, out_s = tool_io(p)
                tname = short_tool_name(p.get("name"))
                fields.append((f"{tname}/in", inp_s))
                fields.append((f"{tname}/out", out_s))
            else:
                fields.append((piece_kind(p), p.get("text", "")))
            for label, hay in fields:
                shown = 0
                for mt in pat.finditer(hay or ""):
                    a, b = mt.start(), mt.end()
                    pre = WS.sub(" ", hay[max(0, a - GREP_CONTEXT_CHARS): a])
                    mid = WS.sub(" ", hay[a:b])
                    if len(mid) > MAX_GREP_MATCH_CHARS:
                        mid = mid[:100] + f"…[+{len(mid) - 140} chars]…" + mid[-40:]
                    post = WS.sub(" ", hay[b: b + GREP_CONTEXT_CHARS])
                    line = f"#{idx:<4} [{role}/{label}] …{pre}»{mid}«{post}…"
                    shown += 1
                    if shown >= max_per_part:
                        more_in_part = sum(1 for _ in pat.finditer(hay)) - shown
                        if more_in_part > 0:
                            line += f" (+{more_in_part} in part)"
                        rows.append(line)
                        break
                    rows.append(line)
    visible, more = cap_list(rows, limit, flag="--all", noun="hits")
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
#   comment=Render one copy's message window without 96-char divider walls: shorten tool names, guard huge single parts head+tail by default (--all/--full for whole, --crop N for explicit char crop), preserve stored token/cost/finish fields.,
# ]
def render_window(
    msgs: list[dict],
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
        head = f"#{idx} {hms(msg_created(m), seconds=True)} {role}"
        if msg_type(m) == "assistant":
            head += f"  {model_ref_str(m.get('model'))}"
            if 'tokens' in m:
                tk = msg_tokens(m)
                head += (f"  tokens in={tk['input']} out={tk['output']} reas={tk['reasoning']}"
                         f" cache r={tk['cache']['read']} w={tk['cache']['write']}")
            if 'cost' in m:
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
        raise SystemExit(f"--since expects e.g. 10m, 2h, 90s, 1d (got '{spec}')")
    n, unit = int(m.group(1)), m.group(2) or "m"
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


# ----------------------------------------------------------------------------- main


def window_tools(msgs: list[dict], indices: list[int]) -> list[dict]:
    """Selected peek window's tool rows carrying raw tool-part state before display formatting."""
    rows: list[dict] = []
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
#   comment=Peek selected live or archived conversations across OpenCode, Claude and Antigravity/Neon through conversation with every copy and limit named; one --sid is resolved by Room alone (exact Room.session, literal prefixes over every Room page, no native listing or status read), while a program keeps the existing membership owner with bounded Neon sessions via oc_view_now.agy_inventory. --index caps to newest DEFAULT_INDEX_LIMIT messages, --grep caps to DEFAULT_GREP_LIMIT hits, and windows guard huge parts head+tail unless --all/--full or explicit --crop is passed; Neon tool_step bodies hydrate only for --grep or --tools io windows. Unreadable selections do not hide readable copies; under --json emit one trailing Contract C receipt with tools[].state for window modes.,
# ]
async def run(args: argparse.Namespace) -> int:
    modes = [bool(args.index), args.grep is not None, args.at is not None, args.turns is not None, args.since is not None]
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
    observed_tools: list[dict] | None = None

    args.sid = _sid_name(args.sid) if args.sid else args.sid
    if args.sid:
        # One --sid is Room's alone: exact through Room.session (cold included), prefixes through every Room page.
        # No native session list, active-status read, host inventory or resolver scan runs on this branch.
        targets, status, room_ok = await asyncio.to_thread(_room_targets, args.sid)
        claude = {"ok": True, "sessions": [], "status": {}, "note": ""}
    else:
        room_ok = {}
        try:
            sessions = oc_sessions()
        except Exception as e:  # noqa: BLE001
            print(f"  (note: OpenCode unavailable: {e})")
            sessions = []
        status_ok, status = oc_status()
        claude = (claude_inventory(programs=[args.program], families=True) if args.program
                  else claude_inventory())
        if claude["note"]:
            print(f"  (note: {claude['note']})")
        agy_sessions: list[dict] = []
        agy_status: dict[str, str] = {}
        agy_status_ok = True
        agy_error = ""
        if args.program:
            from oc_view_now import agy_inventory
            agy = agy_inventory(programs=[args.program])
            if agy.get("note"):
                print(f"  (note: {agy['note']})")
            agy_sessions = agy["sessions"]
            agy_status = agy["status_map"]
            if agy.get("status") == "unavailable":
                agy_status_ok = False
        sessions = sessions + claude["sessions"] + agy_sessions
        status = {**status, **claude["status"], **agy_status}
        args._agy_error = agy_error
        targets = await select_sessions(args, sessions, status)

    failed = False
    for target_i, s in enumerate(targets):
        if target_i > 0:
            print()
        sid = s["id"]
        try:
            if is_agy_id(sid):
                read = conversation(sid, original=getattr(args, 'original', False),
                                    include_tool_bodies=need_tool_bodies)
            else:
                read = conversation(sid, original=getattr(args, 'original', False))
        except CopyUnavailable as error:
            print(f"▶ {s.get('title') or '(untitled)'}\n  sid={sid}\n  copy: none readable · {error}")
            failed = True
            continue
        msgs = read['messages']
        backend_ok = (room_ok.get(sid, False) if args.sid else
                      (agy_status_ok if is_agy_id(sid)
                       else claude.get("ok", True) if is_claude_id(sid)
                       else status_ok))
        st = status.get(sid, "unknown" if args.sid else "idle") if backend_ok else "unknown"
        if read['copy'] != 'live':
            st = 'trimmed' if read['row']['pruned_at'] else 'not live'
        parent = f"  parent={s['parentID'][:12]}…" if s.get("parentID") else ""
        md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
        if is_claude_id(sid) or is_agy_id(sid):
            link = md.get("parent_seat") or md.get("conductor_sid")
            parent = f"  parent={link}" if link else ""
        print(f"▶ {s.get('title') or '(untitled)'}")
        print(f"  sid={sid}  agent={s.get('agent') or '?'}  status={st}  messages={len(msgs)}{parent}")
        print(f"  copy: {read['label']}")
        if phase_note(s):
            print(f"  {phase_note(s)}")
        if not msgs:
            print("(no messages)")
            if is_window_mode and observed_tools is None:
                observed_tools = []
            continue
        if args.index:
            render_index(
                msgs,
                limit=None if getattr(args, "all", False) else DEFAULT_INDEX_LIMIT,
                agent=s.get("agent"),
            )
        elif args.grep is not None:
            render_grep(
                msgs,
                args.grep,
                args.regex,
                limit=None if getattr(args, "all", False) else DEFAULT_GREP_LIMIT,
                agent=s.get("agent"),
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
            render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=s.get("agent"))
        elif args.turns is not None:
            if observed_tools is None:
                observed_tools = []
            n = max(1, args.turns)
            idxs = list(range(max(0, len(msgs) - n), len(msgs)))
            print(f"last {len(idxs)} message(s) #{idxs[0]}..#{idxs[-1]}  (tools={tools}, {window_fit})")
            observed_tools.extend(window_tools(msgs, idxs))
            render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=s.get("agent"))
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
            render_window(msgs, idxs, tools, crop_n, guard=use_guard, agent=s.get("agent"))
    if getattr(args, "json", False):
        subject_sid = targets[0]["id"] if len(targets) == 1 else None
        subject_agent = targets[0].get("agent") if len(targets) == 1 else None
        subject_root = args.program if args.program else None
        oc_receipt.emit_receipt(
            "failed" if failed else "ok",
            session=subject_sid,
            agent=subject_agent,
            root=subject_root,
            tools=observed_tools,
            error=oc_receipt.make_error("operation_failed", "one or more session copies were unreadable") if failed else None,
        )
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="grep → pin → window over a session's history (OpenCode ses_…, Claude Code cc-…, or Neon agy-…)")
    ap.add_argument("program", nargs="?", help="program root handle, e.g. [ap:Y3DWY2] — its live Conductor by default")
    ap.add_argument("--worker", help="instead of the Conductor: current | all | N of its worker (child) sessions")
    ap.add_argument("--sid", help="one session: an exact id (ses_…, cc-…, agy-…, a bare Claude UUID) or a literal id "
                                  "prefix resolved through Room, or a History key opencode:… / claude:… / antigravity:…")
    ap.add_argument("--original", action="store_true", help="when no live copy is readable, try its verified full original before History")
    ap.add_argument("--index", action="store_true",
                    help=f"one line per message, newest {DEFAULT_INDEX_LIMIT} by default (--all for whole history; default mode)")
    ap.add_argument("--all", action="store_true",
                    help=f"uncap output: every --index message (default {DEFAULT_INDEX_LIMIT}), every --grep hit "
                         f"(default {DEFAULT_GREP_LIMIT}), and unguarded window parts")
    ap.add_argument("--grep", help=f"search reasoning, text, tool inputs and tool outputs (first {DEFAULT_GREP_LIMIT} hits; --all for all)")
    ap.add_argument("--regex", action="store_true", help="treat --grep as a regular expression")
    ap.add_argument("--at", type=int, help="window around message index IDX")
    ap.add_argument("--before", type=int, default=3, help="messages before --at (default 3)")
    ap.add_argument("--after", type=int, default=5, help="messages after --at (default 5)")
    ap.add_argument("--turns", type=int, help="the last N messages as a window")
    ap.add_argument("--since", help="messages created in the last 10m / 2h / 1d as a window")
    ap.add_argument("--tools", choices=["none", "names", "io"], help="tool parts in windows (default: io for --at, names otherwise)")
    ap.add_argument("--crop", type=int, default=None, help="explicit per-part char crop in windows (overrides head+tail guard)")
    ap.add_argument("--full", action="store_true", help="no guarding or cropping in windows (same as --all for windows)")
    ap.add_argument("--wait-steer", metavar="STEER_AP", help="foreground wait for the reply to this recorded Conductor steer "
                    "and its live DECISION or quick_state.record (give its program and --deadline); never sends")
    ap.add_argument("--deadline", type=utc_deadline, help="with --wait-steer: the original absolute UTC deadline")
    ap.add_argument("--json", action="store_true",
                    help="emit one compact Contract C JSON receipt as the last line of stdout")
    args = ap.parse_args(argv)
    if args.wait_steer is not None or args.deadline is not None:
        if not args.program or not args.wait_steer or args.deadline is None:
            ap.error("--wait-steer needs the program root, the recorded Steer AP and --deadline")
        if args.worker or args.sid or args.index or args.all or any(v is not None for v in
                                                                   (args.grep, args.at, args.turns, args.since)):
            ap.error("--wait-steer follows the recorded Conductor; omit other peek selectors and modes")
        rc = wait_steer(args.program, args.wait_steer, args.deadline)
        if args.json:
            outcome = "ok" if rc == 0 else ("unknown" if rc == EXIT_RUNNING else "failed")
            oc_receipt.emit_receipt(outcome, root=args.program,
                                    error=None if rc == 0 else oc_receipt.make_error("operation_failed", f"wait-steer exit {rc}"))
        sys.exit(rc)
    if not args.program and not args.sid:
        ap.error("give a program handle or --sid")
    try:
        rc = asyncio.run(run(args))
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
            oc_receipt.emit_receipt("failed", root=args.program if args.program else None,
                                    error=oc_receipt.make_error("operation_failed", msg))
        sys.exit(rc)
    sys.exit(rc)


if __name__ == "__main__":
    main()
