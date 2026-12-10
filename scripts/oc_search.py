#!/usr/bin/env python3
"""oc_search.py — search EVERY session at once, OpenCode and Claude Code: what was said, thought and run, across all programs.

The boom (oc_view) answers *what's the status?* for one program; oc_peek greps one program's sessions through the API.
This reads OpenCode's own database directly (read-only), so a question about the whole history takes seconds instead
of hundreds of API reads: *was `webfetch` ever called? which seats ran `ssh-gpu1_*`? where did anyone write
"journal replay"?*

    oc.sh search --grep TEXT [--regex] [--case]    search every session's messages: text,
                                                                         reasoning, tool inputs and tool outputs,
                                                                         user and system messages
    oc.sh search --tools [--by-agent]             tool-call counts across every session
    oc.sh search --tool NAME [--grep TEXT]        the calls of one tool (its input), optionally
                                                                         only those whose input or output matches

  Filters (combine freely):  --program "[ap:X]" (the program's sessions, as Meta answers it: conductors, seats,
  workers, helpers and their children; a conversation no longer live by the program History archived it under) ·
  --title SUBSTR · --agent NAME · --since 7d (s/m/h/d) · --sid SID (one session, or a unique prefix)
  Output:  --max-hits 25 (total, default) · --per-session 3 · --crop 140 · --all (uncapped)

Each hit prints `#N` = the message's position in the session (oldest first), the same index `oc.sh peek --sid SID --at N`
takes. Run it like every oc_* script, through `oc.sh` (from
Windows it re-runs itself inside WSL, where the database lives: ~/.local/share/opencode/opencode.db). Read-only: it
opens the database with mode=ro and never writes, sends or pushes to the modal. History-only main conversations use
the same filters, with History's verified reduced copy as fallback, or its verified full original with --original.
Copies and reduced-copy omissions are named; nothing is restored, extracted, indexed or cached.

Claude Code sessions (`cc-…`: Conductors, seats, quick workers and helpers on the Claude host, Managers too) are
searched alongside: the host's `list` (one call; for `--sid cc-…` only the sessions that id names) gives their titles,
agents and times for the same filters, and each
admitted session's native Claude Code transcript is read through oc_claude_view, in OpenCode's message shapes, so
`#N` is the same index `oc_peek --sid cc-… --at N` takes. A Claude host that does not answer is said in one line;
OpenCode's sessions are still searched. `--claude-only` / `--opencode-only` narrow to one backend.
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from opencode_parts import has_parts, message_parts, with_parts

DB = Path.home() / ".local/share/opencode/opencode.db"
WS = re.compile(r"\s+")
DEFAULT_MAX_HITS = 25
DEFAULT_PER_SESSION = 3
DEFAULT_CROP = 140
TITLE_CAP = 60
MAX_FAILED_NOTES = 5
EXPECTED_PATH_RX = re.compile(r" \(expected /[^)]+\)")


def to_wsl_path(p: Path) -> str:
    s = str(p.resolve())
    if len(s) > 2 and s[1] == ":":
        return "/mnt/" + s[0].lower() + s[2:].replace("\\", "/")
    return s.replace("\\", "/")


def rerun_in_wsl() -> int:
    """On Windows the database is inside WSL: run this same script there, with the same arguments."""
    cmd = ["wsl.exe", "-e", "python3", to_wsl_path(Path(__file__)), *sys.argv[1:]]
    return subprocess.run(cmd, env=dict(os.environ, OC_SEARCH_IN_WSL="1")).returncode


def since_ms(spec: str) -> int:
    m = re.fullmatch(r"(\d+)([smhd])", spec.strip())
    if not m:
        raise SystemExit(f"--since must look like 30m, 6h or 7d, got {spec!r}")
    n, unit = int(m.group(1)), m.group(2)
    return int((time.time() - n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]) * 1000)


def day(ms: int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ms / 1000)) if ms else "?"


def connect() -> sqlite3.Connection:
    if not DB.exists():
        raise SystemExit(f"OpenCode's database is not at {DB}")
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def admits(session, args, since=None):
    """One metadata filter for live and History-only sessions, applied before any body read."""
    title, agent = session.get('title') or '', session.get('agent') or ''
    sid = (args.sid or '').split(':', 1)[-1]
    return not (sid and not session['id'].startswith(sid)
                or args.program and not of_program(session, args)
                or args.title and args.title.lower() not in title.lower()
                or args.agent and agent != args.agent
                or since is not None and ((session.get('time') or {}).get('updated') or 0) < since)


# @beacon[
#   id=oc-search@of_program,
#   slice_labels=opc-basic,opc-engine,opc-room-api,
#   kind=ast,
#   comment=Admit live program sessions only through fully paged Room membership beneath oc_meta.members. Preserve History-only program attribution and reject title-only outsiders without changing complete native copy acquisition.,
# ]
def of_program(session, args, *, meta=None) -> bool:
    """Whether ``session`` is ``--program``'s: a History-only conversation (``session['history']``) by the program
    History archived it under, every live one by Room membership (``program_filter``)."""
    members, core = program_filter(args, meta=meta)
    history = session.get('history')
    if isinstance(history, dict):
        return bool(core) and history.get('program_core') == core
    return session['id'] in members


# @beacon[
#   id=oc-search@program_filter,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Cache one fully paged canonical Room membership selection per search request through the public oc_meta.members seam, retaining History core attribution and the explicit lower-bound note.,
# ]
def program_filter(args, *, meta=None) -> tuple[set, str | None]:
    """Canonical Room member ids and the History core, asked once per request off the caller event loop."""
    found = getattr(args, '_program', None)
    if found is None:
        import oc_meta
        from engine.meta.rules import program_handle
        handle = program_handle(args.program) or args.program.strip()
        members, unread = oc_meta.members([handle], meta=meta)
        if unread:
            print(f"(note: Meta could not read {handle} whole: its live sessions found are a lower bound.)")
        core = re.fullmatch(r'\[ap:([A-Z0-9]{6})\]', handle)
        found = args._program = (members, core.group(1) if core else None)
    return found


def session_info(session):
    md = session.get('metadata') or {}
    return {'title': session.get('title') or '', 'agent': session.get('agent') or '',
            'parent': session.get('parentID') or md.get('parent_seat') or md.get('conductor_sid'),
            'created': (session.get('time') or {}).get('created'),
            'claude': session['id'].startswith('cc-'),
            'antigravity': session['id'].startswith('agy-'),
            'history': session.get('history')}


# @beacon[
#   id=oc-search@agy_sessions,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Select Neon program members through Room and global indexed sessions through fully drained Room pages before native metadata filters. Exact-SID and cold prefix discovery retain the existing bounded host readers; native message snapshots and tool hydration stay with their complete-copy owners.,
# ]
def agy_sessions(args: argparse.Namespace, *, _live_ids=None) -> dict[str, dict]:
    """Canonical Neon selection with exact-ID native metadata filters, never an unfiltered host list.

    Exact or prefix SID reads retain the existing bounded resolver. Program selection uses Room members;
    global selection drains Room sessions and discovers cold candidates through bounded host pages only when
    coverage needs it. Each cold candidate receives canonical Room evidence before admission. Native complete
    message acquisition, tool hydration, snapshot accounting and readable unknown-lifecycle copies stay separate.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import oc_agy
    from claude_headless.agy_reads import PREFIX_AMBIGUOUS, PREFIX_NOT_FOUND
    from oc_backend import SeatError
    from oc_view_now import _agy_session_from_card
    import oc_meta

    canonical, cold, selected = {}, False, None
    if not args.sid:
        if args.program:
            members, _ = program_filter(args)
            selected = {sid for sid in members if str(sid).startswith("agy-")}
        else:
            try:
                from engine.meta import index
                from engine.meta.views import coverage_state
                with oc_meta.open_room() as room:
                    rows, pages = oc_meta._room_pages(lambda cursor: room.sessions(backend="antigravity", cursor=cursor))
                    canonical = {row["id"]: row for row in rows}
                    selected = set(canonical)
                    cov = oc_meta._room_typed_coverage(room, pages, listing=True)
                    entry = cov.get("antigravity") or {}
                    cold = not index.present(room.store) or entry.get("incomplete") or coverage_state(entry) != "ok"
            except Exception as error:  # noqa: BLE001 — canonical collection unavailable, never native authority
                print(f"(note: Room Neon selection unavailable ({error}): live Neon sessions were NOT searched.)")
                return {}

    try:
        conn = oc_agy.connect(wait=False)
    except (SeatError, OSError) as e:
        first = str(e).splitlines()[0][:160]
        print(f"(note: Antigravity host unavailable ({first}): live Neon sessions were NOT searched.)")
        return {}
    health = getattr(conn, "health", None) or {}
    has_changes = oc_agy.supports_operation(conn, "changes") or health.get("antigravity_feed") == 1
    has_select = oc_agy.supports_operation(conn, "select")
    if not has_changes and not has_select:
        print("(note: Antigravity host unavailable (changes/select not offered): live Neon sessions were NOT searched.)")
        return {}

    def _page_changes() -> dict[str, dict]:
        cards_by_id: dict[str, dict] = {}
        since_v = 0
        while True:
            page = oc_agy.call(conn, "changes", since=since_v, limit=200)
            if not isinstance(page, dict) or not isinstance(page.get("rows"), list):
                raise SeatError("malformed Antigravity changes page")
            for card in page["rows"]:
                if isinstance(card, dict):
                    cid = card.get("id") or card.get("execution_id")
                    if isinstance(cid, str) and cid.startswith("agy-"):
                        cards_by_id[cid] = card
            if not page.get("has_more"):
                break
            next_v = page.get("version")
            if type(next_v) is not int or next_v <= since_v:
                raise SeatError("Antigravity changes cursor did not advance")
            since_v = next_v
        return cards_by_id

    cards_by_id: dict[str, dict] = {}
    sid_arg = (args.sid or "").split(":", 1)[-1]
    try:
        if sid_arg.startswith("agy-"):
            flat = sid_arg[4:].replace("-", "").lower()
            if has_select and len(flat) >= 8 and re.fullmatch(r"[0-9a-f]+", flat):
                try:
                    eid = oc_agy.resolve_id(sid_arg, conn)
                    for card in oc_agy.select(conn, "execution_id", eid):
                        cid = card.get("id") or card.get("execution_id")
                        if isinstance(cid, str) and cid.startswith("agy-"):
                            cards_by_id[cid] = card
                except SeatError as e:
                    if e.code == PREFIX_NOT_FOUND:
                        pass
                    elif e.code == PREFIX_AMBIGUOUS and has_changes:
                        cards_by_id = _page_changes()
                    else:
                        raise
            elif has_changes:
                cards_by_id = _page_changes()
            else:
                print("(note: Antigravity host unavailable (changes not offered for short prefix): live Neon sessions were NOT searched.)")
                return {}
        elif selected is not None and has_select and not cold:
            for mid in sorted(selected):
                for card in oc_agy.select(conn, "execution_id", mid):
                    cid = card.get("id") or card.get("execution_id")
                    if isinstance(cid, str) and cid.startswith("agy-"):
                        cards_by_id[cid] = card
        elif has_changes:
            cards_by_id = _page_changes()
            if not sid_arg:
                with oc_meta.open_room() as room:
                    for cid in cards_by_id:
                        answer = room.session(cid, fresh=True, index_only=False)
                        if (answer.get("data") or {}).get("id"):
                            canonical[cid] = answer["data"]
                    selected = set(canonical)
        else:
            print("(note: Antigravity host unavailable (changes not offered): live Neon sessions were NOT searched.)")
            return {}
    except (SeatError, OSError) as e:
        first = str(e).splitlines()[0][:160]
        print(f"(note: Antigravity host unavailable ({first}): live Neon sessions were NOT searched.)")
        return {}

    since = since_ms(args.since) if args.since else None
    admitted: dict[str, dict] = {}
    for card in cards_by_id.values():
        s = _agy_session_from_card(card)
        if selected is not None and s["id"] not in selected:
            continue
        if s["id"] in canonical:
            s = oc_meta._room_native(canonical[s["id"]], s)
        if _live_ids is not None:
            _live_ids.add(s['id'])
        if admits(s, args, since):
            admitted[s['id']] = session_info(s)
    return admitted


def claude_sessions(args: argparse.Namespace, *, _live_ids=None) -> dict[str, dict]:
    """The Claude host's sessions the same filters admit, in sessions()'s shape, and every id read into `_live_ids`.

    `--sid cc-…` (an exact id, or `cc-` and 8 or more hex) asks for just the sessions that id can name (inventory by
    ids or by prefix): only they can be admitted, and History's copies are narrowed by the same id, so those are all
    `_live_ids` must hold. Every other filter is a title substring, an agent or an age that no host index answers, and
    History's copies are then compared with every id the host knows, so it reads every session at any age (one host
    `list`): an honest full read."""
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from oc_claude_view import claude_handle, inventory
    exact, prefix = claude_handle(args.sid) if (args.sid or '').startswith('cc-') else (None, None)
    found = inventory(ids=[exact]) if exact else inventory(prefixes=[prefix]) if prefix else inventory()
    if found["note"]:
        print(f"(note: {found['note']})")
    since = since_ms(args.since) if args.since else None
    admitted = {}
    for s in found["sessions"]:
        if _live_ids is not None:
            _live_ids.add(s['id'])
        if admits(s, args, since):
            admitted[s['id']] = session_info(s)
    return admitted


def sessions(con: sqlite3.Connection, args: argparse.Namespace) -> dict[str, dict]:
    """The sessions the filters admit: id → {title, agent, parent, created}."""
    since = since_ms(args.since) if args.since else None
    admitted = {}
    for sid, title, agent, parent, created, updated in con.execute(
            'SELECT id,title,agent,parent_id,time_created,time_updated FROM session_v2'):
        session = {'id': sid, 'title': title, 'agent': agent, 'parentID': parent,
                   'time': {'created': created, 'updated': updated}}
        if admits(session, args, since):
            admitted[sid] = session_info(session)
    return admitted


def fields(mtype: str, data: dict):
    """(label, text) for everything searchable in one stored message. Encrypted reasoning is skipped."""
    if mtype in ("user", "system", "synthetic"):
        yield mtype, data.get("text") or ""
        return
    for c in data.get("content") or []:
        kind = c.get("type")
        if kind in ("text", "reasoning"):
            yield kind, c.get("text") or ""
        elif kind == "tool":
            name = c.get("name") or "?"
            st = c.get("state") or {}
            inp = st.get('input')
            yield f"tool:{name} input", inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False) if inp is not None else ""
            out = "".join(x.get("text", "") for x in st.get("content") or [] if isinstance(x, dict))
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
        rx = re.compile(args.grep, 0 if args.case else re.IGNORECASE)
    else:
        rx = re.compile(re.escape(args.grep), 0 if args.case else re.IGNORECASE)
    return rx


def claude_rows(sid: str, *, original=False, _decoded=False, **kwargs):
    """One shared copy read; private workers may defer it, while ordinary/default rows stay JSON text."""
    from oc_claude_view import conversation
    read = conversation(sid, original=original, **kwargs)
    if not isinstance(read, dict):
        return read, None
    return read, [(m['type'], (m.get('time') or {}).get('created') or 0,
                   m if _decoded else json.dumps(m, separators=(',', ':')))
                  for m in read['messages']]


_UNSET = object()


def _clip(text: str, limit: int) -> str:
    s = WS.sub(" ", (text or "").strip())
    return s if len(s) <= limit else s[: limit - 1] + "…"


def _short_label(label: str) -> str:
    """Shorten verbose MCP Workflowy/context tool names in hit labels while keeping tool:<name> <io>."""
    if not label.startswith("tool:"):
        return label
    name, sep, tail = label[5:].partition(" ")
    for pre in ("mcp__workflowy__", "mcp_workflowy_", "workflowy_", "workflowy-"):
        if name.startswith(pre):
            return f"tool:wf.{name[len(pre):]}{sep}{tail}"
    if name in ("mcp__context__context_status", "mcp_context_context_status"):
        return f"tool:context_status{sep}{tail}"
    return label


def _compact_failure(entry: str) -> str:
    """Keep the conversation key and every error code while stripping repeated ids and verbose expected paths."""
    key, sep, rest = entry.partition(": ")
    if not sep:
        return entry
    cleaned = EXPECTED_PATH_RX.sub("", rest)
    bare_id = key.split(":", 1)[1] if ":" in key else key
    cleaned = cleaned.replace(f"{key}: ", "").replace(f"{bare_id}: ", "")
    return f"{key}: {cleaned}"


def copy_notes(accounting, *, show_all: bool = False):
    """One run's copy limitations/failures, once each, for both text and tool-count output."""
    counts = accounting['copies']
    if counts['History']:
        print("(note: History has no thinking and no tool outputs, tool inputs as 120-char previews; "
              f"--original reads {counts['History']} full original(s).)")
    if accounting.get('history_error'):
        print(f"(note: History is unavailable ({accounting['history_error']}): conversations that are no longer live were NOT searched.)")
    if accounting['failed']:
        from oc_common import cap_list
        entries = [_compact_failure(e) for e in accounting['failed']]
        shown, more = cap_list(entries, None if show_all else MAX_FAILED_NOTES, flag="--all", noun="unreadable")
        tail = f"; {more}" if more else ""
        print(f"(note: {len(entries)} conversation(s) could not be read (" + '; '.join(shown) + tail + '): not searched.)')
    if accounting['older']:
        print(f"(note: {accounting['older']} History cop(ies) predate archive version 3: their mid-turn messages "
              'are only in the full originals (--original).)')


def _accounting():
    return {'copies': collections.Counter(), 'failed': [], 'older': 0}


def _history_worker_init():
    """Carry the archiver's no-bytecode-write behavior into spawn, before repository job imports."""
    sys.dont_write_bytecode = True


def _history_executor():
    """Transient CPU workers, without inherited SQLite connections or repository bytecode writes."""
    from concurrent.futures import ProcessPoolExecutor
    import multiprocessing
    return ProcessPoolExecutor(max_workers=4, mp_context=multiprocessing.get_context('spawn'),
                               initializer=_history_worker_init)


_HISTORY_BATCH_SIZE = 16
_HISTORY_PENDING = 64
_HISTORY_PIPELINE_MIN = 4096


def _history_batch(reads):
    """Amortize process transport, keeping each existing router continuation and failure separate."""
    out = []
    for call, args, kwargs in reads:
        try:
            out.append(call(*args, **kwargs))
        except Exception as error:
            out.append(error)
    return out


def messages(con: sqlite3.Connection, sids: list[str], prefilter: str | None, *, admitted=None, original=False,
             _history=_UNSET, accounting=None, _decoded=False, include_tool_bodies: bool = True,
             tool_name_filter: str | None = None):
    """(session, position, type, created, data) for the admitted sessions, oldest first within each session.
    Live assistant rows regain split parts through opencode_parts before literal prefiltering, without
    changing positions; rows with no parts keep their original JSON bytes.
    History still validates each whole admitted body once; proven misses skip only unrendered work.
    Private literal renderers batch bounded snapshot-acquired bodies through the same router continuation.
    SQLite stays on this thread; results/errors are consumed in admission order and workers always drain.
    Smaller admitted History workloads avoid process startup and keep the synchronous route. This is an
    execution cutover only: every admitted copy is still read and validated. Default JSON rows, original
    reads and nonliteral callers also keep their synchronous behavior."""
    from concurrent.futures import Future
    import oc_history as history
    import oc_history_settings
    from oc_claude_view import conversation, CopyUnavailable
    settings = oc_history_settings.load()
    parts_table = con is not None and has_parts(con)
    owned = _history is _UNSET
    archive = None
    pool = None
    pending = collections.deque()
    queued = []
    parallel = (_decoded and prefilter is not None and not original
                and sum(bool((admitted or {}).get(sid, {}).get('history')) for sid in sids) >= _HISTORY_PIPELINE_MIN)
    accounting = accounting if accounting is not None else _accounting()
    def flush():
        nonlocal pool
        if not queued:
            return
        batch = queued[:]
        queued.clear()
        try:
            if pool is None:
                pool = _history_executor()
            completed = pool.submit(_history_batch, [(call, args, kw) for _, call, args, kw, _ in batch])
        except Exception as error:
            for future, _, _, _, _ in batch:
                future.set_exception(CopyUnavailable(f'History unavailable: {error}'))
            return
        def deliver(done):
            try:
                outcomes = done.result()
            except BaseException as error:
                for future, _, _, _, _ in batch:
                    future.set_exception(CopyUnavailable(f'History unavailable: {error}'))
            else:
                for (future, _, _, _, complete), outcome in zip(batch, outcomes):
                    if isinstance(outcome, Exception):
                        future.set_exception(outcome)
                    else:
                        if complete is not None:
                            outcome['row'] = complete
                        future.set_result(outcome)
        completed.add_done_callback(deliver)
    def submit(call, *args, _complete_row=None, **kw):
        future = Future()
        queued.append((future, call, args, kw, _complete_row))
        if len(queued) >= _HISTORY_BATCH_SIZE:
            flush()
        return future
    def receive(sid, read, rows):
        session = (admitted or {}).get(sid, {})
        try:
            if isinstance(read, Exception):
                raise read
            if isinstance(read, Future):
                read = read.result()
                rows = [(m['type'], (m.get('time') or {}).get('created') or 0, m) for m in read['messages']]
        except (CopyUnavailable, OSError, sqlite3.Error) as error:
            key = ('claude:' if sid.startswith('cc-') else 'antigravity:' if sid.startswith('agy-') else 'opencode:') + sid
            accounting['failed'].append(f'{key}: {error}')
            return
        session['copy'] = read['copy']
        session['copy_label'] = read['label']
        accounting['copies'][read['copy']] += 1
        if read['copy'] == 'History' and read['row']['archive_version'] < 3:
            accounting['older'] += 1
        for pos, (mtype, created, data) in enumerate(rows):
            if isinstance(data, dict) or prefilter is None or '\\u' in data or re.search(re.escape(prefilter), data, re.IGNORECASE):
                yield sid, pos, mtype, created, data
    try:
        try:
            archive = history.open_archive(settings.archive_path, readonly=True) if owned else _history
            if archive is None:
                accounting['history_error'] = f"History's database is missing at {settings.archive_path}"
            elif owned:
                archive.execute('BEGIN')
        except Exception as error:
            accounting['history_error'] = str(error)
        for sid in sids:
            session = (admitted or {}).get(sid, {})
            try:
                if sid.startswith('cc-'):
                    read, rows = claude_rows(sid, original=original, _history=archive, _settings=settings,
                                             _prefilter=prefilter, _decoded=_decoded,
                                             _submit=submit if parallel else None)
                elif sid.startswith('agy-') and not session.get('history'):
                    read, rows = claude_rows(sid, original=original, include_tool_bodies=include_tool_bodies,
                                             tool_name_filter=tool_name_filter, _history=archive, _settings=settings,
                                             _prefilter=prefilter, _decoded=_decoded,
                                             _submit=submit if parallel else None)
                elif session.get('history'):
                    read = conversation(sid, original=original, _history=archive, _settings=settings, _live=False,
                                        _prefilter=prefilter, _submit=submit if parallel else None)
                    rows = None if isinstance(read, Future) else [
                        (m['type'], (m.get('time') or {}).get('created') or 0,
                         m if _decoded else json.dumps(m, separators=(',', ':'))) for m in read['messages']]
                else:
                    stored = con.execute('SELECT id,type,time_created,data FROM session_message WHERE session_id=? '
                                         'ORDER BY seq,time_created,id', (sid,)).fetchall()
                    rows = []
                    for mid, mtype, created, data in stored:
                        parts = message_parts(con, mid) if parts_table and mtype == 'assistant' else None
                        if parts:
                            merged = with_parts(mtype, json.loads(data), parts)
                            data = merged if _decoded else json.dumps(merged, separators=(',', ':'))
                        rows.append((mtype, created, data))
                    read = {'copy': 'live', 'label': 'live', 'row': None}
            except (CopyUnavailable, OSError, sqlite3.Error) as error:
                read, rows = error, None
            pending.append((sid, read, rows))
            if not isinstance(read, Future):
                # Do not buffer live SQL/native bodies behind further reads.
                flush()
                while pending:
                    yield from receive(*pending.popleft())
            elif len(pending) >= _HISTORY_PENDING:
                flush()
                # Free a whole transport batch, not one slot: one-at-a-time draining would turn
                # every subsequent submission back into a single-item process message.
                for _ in range(min(_HISTORY_BATCH_SIZE, len(pending))):
                    yield from receive(*pending.popleft())
        flush()
        while pending:
            yield from receive(*pending.popleft())
    finally:
        try:
            try:
                flush()
            finally:
                if pool is not None:
                    pool.shutdown(wait=True)
        finally:
            if owned and archive is not None:
                archive.close()


def cmd_tools(con: sqlite3.Connection, admitted: dict[str, dict], by_agent: bool, *, original=False, _history=_UNSET,
              accounting=None, show_all: bool = False) -> None:
    """Count tools from SQL JSON or existing copy-message dicts without encoding dicts just to parse them."""
    counts, where, agents = collections.Counter(), collections.defaultdict(set), collections.defaultdict(collections.Counter)
    accounting = accounting if accounting is not None else _accounting()
    for sid, _, mtype, _, data in messages(con, list(admitted), None, admitted=admitted, original=original,
                                          _history=_history, accounting=accounting, _decoded=True,
                                          include_tool_bodies=False):
        if mtype != 'assistant':
            continue
        decoded = data if isinstance(data, dict) else json.loads(data)
        for c in decoded.get("content") or []:
            if c.get("type") == "tool":
                n = c.get("name") or "?"
                counts[n] += 1; where[n].add(sid); agents[n][admitted[sid]["agent"]] += 1
    copies = accounting['copies']
    print(f"Tool calls across {sum(copies.values())} session(s) ({copies['live']} live, {copies['History']} History, "
          f"{copies['full original']} full original):\n")
    for n, k in counts.most_common():
        line = f"  {n:38} {k:7} calls in {len(where[n]):4} sessions"
        if by_agent:
            line += "   " + ", ".join(f"{a or '?'} {c}" for a, c in agents[n].most_common(6))
        print(line)
    if not counts:
        print("  (none)")
    copy_notes(accounting, show_all=show_all)


# @beacon[
#   id=oc-search@cmd_search,
#   slice_labels=opc-basic,
#   kind=ast,
#   comment=Render matching --grep / --tool hits with concise session headers (60-char titles, no repeated per-session peek lines), shortened Workflowy/context tool labels, defaults of 25 hits / 3 per session / 140-char crop (--all uncaps), and shared oc_common.cap_line omission footers.,
# ]
def cmd_search(con: sqlite3.Connection, admitted: dict[str, dict], args: argparse.Namespace, *, _history=_UNSET,
               accounting=None) -> None:
    """Render fields and stable indexes from existing dicts or narrowed SQL JSON, retaining escaped tool names."""
    rx = matcher(args)
    tool = args.tool
    show_all = bool(getattr(args, "all", False))
    max_hits = None if show_all else args.max_hits
    per_session = args.per_session if args.per_session is not None else (None if show_all else DEFAULT_PER_SESSION)
    prefilter = None
    if rx is not None and not args.regex:
        prefilter = args.grep.lower() if not args.case else None
        if prefilter is not None and json.dumps(args.grep)[1:-1].lower() != prefilter:
            prefilter = None   # characters JSON escapes (quotes, newlines, non-ASCII) would not match the raw row
    if tool and prefilter is None and rx is None:
        encoded_tool = json.dumps(tool).lower()
        if '\\u' not in encoded_tool:
            prefilter = '"name":' + encoded_tool
    order = sorted(admitted, key=lambda s: admitted[s]["created"] or 0)
    total, shown_sessions, per = 0, 0, collections.Counter()
    current = None
    omitted_max = 0
    accounting = accounting if accounting is not None else _accounting()
    for sid, pos, mtype, created, raw in messages(con, order, prefilter, admitted=admitted,
            original=getattr(args, 'original', False), _history=_history, accounting=accounting, _decoded=True,
            include_tool_bodies=True, tool_name_filter=tool):
        data = raw if isinstance(raw, dict) else json.loads(raw)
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
                parent = f" ← {s['parent'][:11]}" if s.get("parent") else ""
                print(f"\n▶ {sid} · {_clip(s['title'], TITLE_CAP)} · {s['agent'] or '?'}{parent} · {day(s['created'])} · {s['copy']}")
                if s['copy_label'] != s['copy']:
                    print(f"   copy: {s['copy_label']}")
                current = sid; shown_sessions += 1
            from oc_client import who
            role = who({**data, 'type': mtype}) if mtype == 'user' else mtype
            print(f"   #{pos} {day(created)[11:]} [{role}/{_short_label(label)}] {hit}")
            per[sid] += 1; total += 1
    if current is not None:
        footer(current, per[current], per_session)
    if omitted_max:
        from oc_common import cap_line
        print("\n" + cap_line(omitted_max, flag="--all", noun="hit" if omitted_max == 1 else "hits"))
    copies = accounting['copies']
    print(f"\n{total} hit(s) shown in {shown_sessions} session(s), out of {sum(copies.values())} session(s) searched: "
          f"{copies['live']} live, {copies['History']} History, {copies['full original']} full original.")
    if total and copies['full original']:
        print("peek a full-original hit: oc.sh peek --sid <sid> --at N --original")
    copy_notes(accounting, show_all=show_all)


def footer(sid: str, hits: int, per_session: int | None) -> None:
    if per_session is not None and hits > per_session:
        from oc_common import cap_line
        more = cap_line(hits - per_session, flag="--all", noun="in session")
        if more:
            print(f"   {more}")


# @beacon[
#   id=oc-search@main,
#   role=main,
#   slice_labels=opc-basic,opc-room-api,
#   kind=ast,
#   comment=Search complete native and History conversations selected by canonical Room program or Neon membership. Retain exact-SID discovery, one SQLite snapshot per store, literal prefilter and parts restoration, ordered copy accounting and lazy Neon tool hydration; never reconstruct complete messages from compact Room turns.,
# ]
def main() -> int:
    """Search Room-selected sessions through existing complete-copy snapshots and ordered accounting."""
    ap = argparse.ArgumentParser(description="Search every session at once, OpenCode (its database), Claude Code (the host's transcripts), and Neon/Antigravity (stored host reads); read-only.")
    ap.add_argument("--grep", help="text to find in messages: text, reasoning, tool inputs and outputs, user/system")
    ap.add_argument("--regex", action="store_true", help="treat --grep as a regular expression")
    ap.add_argument("--case", action="store_true", help="case-sensitive")
    ap.add_argument("--tools", action="store_true", help="tool-call counts across the admitted sessions")
    ap.add_argument("--by-agent", action="store_true", help="with --tools: which agents made the calls")
    ap.add_argument("--tool", help="only this tool's calls (its input; with --grep, input or output must match)")
    ap.add_argument("--program", help="the program's sessions (Meta's members; a conversation no longer live by the "
                                      "program History archived it under), e.g. \"[ap:9ONSIN]\"")
    ap.add_argument("--title", help="sessions whose title contains this text")
    ap.add_argument("--agent", help="sessions run as this agent (conductor = a conductor since Manager-Session-149, build before it; manager = a Manager Session)")
    ap.add_argument("--since", help="sessions active in the last 30m / 6h / 7d")
    ap.add_argument("--sid", help="session id/prefix (ses_…, cc-…, or agy-…), or History key opencode:… / claude:… / antigravity:…")
    ap.add_argument('--original', action='store_true', help='live first, otherwise one verified full original read per admitted conversation before History (about 0.1–0.25 s each)')
    only = ap.add_mutually_exclusive_group()
    only.add_argument("--claude-only", action="store_true", help="search only Claude Code sessions (cc-…)")
    only.add_argument("--opencode-only", action="store_true", help="search only OpenCode sessions (ses_…)")
    ap.add_argument("--all", action="store_true", help="show every matching hit (uncaps --max-hits and --per-session)")
    ap.add_argument("--max-hits", type=int, default=DEFAULT_MAX_HITS,
                    help=f"max hits shown (default {DEFAULT_MAX_HITS}; ignored with --all)")
    ap.add_argument("--per-session", type=int, default=None,
                    help=f"max hits per session (default {DEFAULT_PER_SESSION}; uncapped with --all)")
    ap.add_argument("--crop", type=int, default=DEFAULT_CROP,
                    help=f"snippet width in chars (default {DEFAULT_CROP})")
    args = ap.parse_args()
    if not (args.grep or args.tools or args.tool):
        ap.error("give --grep TEXT, --tools, or --tool NAME")
    if os.name == "nt" and not os.environ.get("OC_SEARCH_IN_WSL"):
        return rerun_in_wsl()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if args.sid and args.sid.startswith(('claude:', 'opencode:', 'antigravity:')):
        args.sid = args.sid.split(':', 1)[1]
    sid_arg = args.sid or ''
    agy_sid = sid_arg.startswith('agy-')
    claude_sid = sid_arg.startswith('cc-')
    oc_sid = sid_arg.startswith('ses_')
    con = None
    archive = None
    accounting = _accounting()
    try:
        if not args.claude_only and not claude_sid and not agy_sid:
            con = connect()
            con.execute('BEGIN')  # One snapshot avoids per-session lock/pager reopening as well as admission/body drift.
        live_ids = {r[0] for r in con.execute('SELECT id FROM session_v2')} if con else set()
        admitted = {} if (args.claude_only or claude_sid or agy_sid) else sessions(con, args)
        if not args.opencode_only and not oc_sid and not agy_sid:
            admitted.update(claude_sessions(args, _live_ids=live_ids))
        if not args.opencode_only and not args.claude_only and not oc_sid and not claude_sid:
            admitted.update(agy_sessions(args, _live_ids=live_ids))
        import oc_history as history
        import oc_history_settings
        from oc_claude_view import archived_sessions
        settings = oc_history_settings.load()
        try:
            archive = history.open_archive(settings.archive_path, readonly=True)
            if archive is None:
                raise RuntimeError(f"History's database is missing at {settings.archive_path}")
            archive.execute('BEGIN')
            since = since_ms(args.since) if args.since else None
            for session in archived_sessions(live_ids, _history=archive, _settings=settings,
                                             _sid=args.sid or None, _prefix=True):
                sid = session['id']
                if (args.claude_only or claude_sid) and not sid.startswith('cc-'):
                    continue
                if (args.opencode_only or oc_sid) and sid.startswith(('cc-', 'agy-')):
                    continue
                if agy_sid and not sid.startswith('agy-'):
                    continue
                if admits(session, args, since):
                    admitted[sid] = session_info(session)
        except Exception as error:
            accounting['history_error'] = str(error)
        if not admitted:
            print('No session matches those filters.')
            copy_notes(accounting)
            return 1
        if args.tools:
            cmd_tools(con, admitted, args.by_agent, original=args.original, _history=archive,
                      accounting=accounting, show_all=args.all)
        else:
            cmd_search(con, admitted, args, _history=archive, accounting=accounting)
        return 0
    finally:
        if archive is not None:
            archive.close()
        if con is not None:
            con.close()


if __name__ == "__main__":
    sys.exit(main())
