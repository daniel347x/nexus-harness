#!/usr/bin/env python3
"""oc.sh meta: Program Core's session, program and durable record-kind questions and explicit writers.

    oc.sh meta                              the overview: every program as a card, every session outside programs
    oc.sh meta me                           the calling session (CC_CONTEXT_EXECUTION_ID / OPENCODE_SESSION_ID)
    oc.sh meta session ‹id›                 one session: place, role, program, socket, line, leg, state, coverage
    oc.sh meta program "[ap:P]" [--now] [--shape [--svg|--mermaid]] [--fresh]
                                            one program (--now: each running line · leg · socket · worker · since)
    oc.sh meta socket "[ap:S]"              the leg on a socket and every session ever on it
    oc.sh meta changes [--since N]          Meta's journal events after a cursor
    oc.sh meta rebuild [--dry-run]          empty Meta's index and cursors (the keeper's next pass rebuilds them)
    oc.sh meta backfill [--dry-run] [--pages N]   fill the index's OpenCode history now, beside the running keeper
    oc.sh meta kind "[ap:X]"                one stored record kind and its provenance
    oc.sh meta kinds ["[ap:P]"] [--unknown]  stored kinds, optionally one program or only unknowns
    oc.sh meta kindless [--since TIME]      journal births missing a kind, grouped by creator
    oc.sh meta retype "[ap:X]" KIND --by WHO --why-file F   intentionally change a kind, with history
    oc.sh meta backfill-kinds [--dry-run]    type absent APs from the nodes snapshot and export archives
    oc.sh meta export "[ap:P]" [--library DIR]   rewrite that program's diary and shape in the Library
    oc.sh meta compare ‹reader› ‹handle›    each old reader's answer beside Meta's, on the live fleet (M1's check)

A count of listed sessions (a program's members, a socket's sessions, the overview's) reads ``at least N, unread:
‹backends›`` when Meta lists them only in part (``engine.meta.unread``: a backend silent, or the index's OpenCode
history not whole: ``backfill incomplete`` in the coverage), never 0 as if there were none.

Sessions come from three backends (``claude``, ``opencode``, ``antigravity``: the Claude host's native ``agy-`` seats,
read from its stored cards); while the host does not offer the Antigravity feed its coverage reads ``not offered``.
Every verb takes --json. Exit 0 known · 3 a source silent (the Antigravity feed not offered counts only for an
``agy-`` session's own answer) · 4 not found. Reads and dry runs open the store read-only
(``Store.reader``); only ``rebuild``, ``backfill``, ``retype`` and ``backfill-kinds`` write it.
``export`` writes only the Library's files;
``rebuild`` empties the index (``--dry-run`` says what it would empty); ``backfill`` adds only the OpenCode sessions the
index lacks and the history's record, pass after pass until drained (``--dry-run`` says what it would add).
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
import sys

COMPARE = ("conductor", "newest", "ledger", "kind", "peek", "socket", "members", "telemetry", "doorbells", "history",
           "search", "role", "blocks", "bysocket", "nowkind", "findkind", "workersocket", "seal")


def _at(ts) -> str:
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "—"


def open_meta(*, write: bool = False):
    """Meta on the live store: reads fall back to memory when unavailable, never writers.

    A source reader then retains its own reading. A writer must return its real
    Store error, not report a successful change to a discarded memory store.
    Seats only when it can read the holders without writing.
    """
    import sqlite3
    from engine.meta import Meta
    from engine.store import Store, StoreError
    try:
        store = Store.open() if write else Store.reader()
    except (StoreError, sqlite3.Error, OSError):
        if write:
            raise
        store = Store.memory()
    seats = None
    try:
        from engine.seats import Seats
        seats = Seats(store)
        seats.holder("inbox")
    except Exception:  # noqa: BLE001 — holders unreadable here: sessions read without their standing tenure
        seats = None
    return Meta(store, seats)


# @beacon[
#   id=oc-meta@open_room,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Open the canonical read-only Room over supplied or owned Meta evidence. Preserve the transient source fallback and bind an optional stdlib Workflowy client only for owned readers; restore the records runner and close only the owned store.,
# ]
@contextmanager
def open_room(*, meta=None, workflowy=None):
    """Yield real Room over Meta, retaining caller ownership and the cold stdlib host path."""
    from engine.room import Room
    owned = meta is None
    m = open_meta() if owned else meta
    rec, previous = None, None
    try:
        if workflowy is not None and owned:
            rec = m.feeds.get("records")
            if rec is not None and hasattr(rec, "_run"):
                previous = rec._run

                async def _run_with_client(work):
                    async with workflowy() as wf:
                        return await work(wf)

                rec._run = lambda work: asyncio.run(_run_with_client(work))
            else:
                rec = None
        yield Room.over(m.store, meta=m, seats=m.seats, clock=m.clock)
    finally:
        if rec is not None:
            rec._run = previous
        if owned:
            m.store.close()


def _room_holder_verdict(answer, program):
    """Normalize one holder answer; proved absence precedes its absent lifecycle, never unknown coverage."""
    from engine.meta.rules import ConductorUnknown
    err = answer.get("error") or {}
    if err.get("code") == "invalid_argument":
        raise ValueError(err.get("message") or "invalid program handle")
    if err.get("code") == "not_found":
        return None
    if err.get("code") == "unknown_coverage":
        raise ConductorUnknown(f"{program}: {err.get('message') or 'unknown coverage'}")
    data = answer.get("data") or {}
    status = data.get("status")
    if status in ("no_row", "sealed", "not_live", "not_found"):
        return None
    if status == "live" and data.get("session") and data.get("state") in ("starting", "open", "closed"):
        return str(data["session"]), int(data.get("number") or 0)
    raise ConductorUnknown(f"{program}: {data.get('reason') or data.get('why') or 'holder lifecycle unknown'}")


# @beacon[
#   id=oc-meta@room_holder,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Resolve the newest current Conductor across all three backends through fresh Room holder evidence. Return a known deliverable or closed resumable holder, None for proved absence, and the existing ConductorUnknown for unread lifecycle or store evidence; never substitute an older holder.,
# ]
def room_holder(program: str, *, meta=None, workflowy=None) -> tuple[str, int] | None:
    """The fresh synchronous holder seam for CLI actions and off-thread stdlib host readers."""
    import sqlite3
    from engine.meta.rules import ConductorUnknown, program_handle
    from engine.store import StoreError
    handle = program_handle(program) or str(program or "").strip()
    try:
        with open_room(meta=meta, workflowy=workflowy) as room:
            answer = room.holder(f"program:{handle}", fresh=True, index_only=False)
    except (StoreError, sqlite3.Error, OSError) as error:
        raise ConductorUnknown(f"{program}: {error}") from error
    return _room_holder_verdict(answer, program)


def _room_pages(fetch) -> tuple[list[dict], list[dict]]:
    """Drain a Room collection, retaining every page's evidence as well as every item."""
    items, envelopes, cursor = [], [], None
    while True:
        answer = fetch(cursor)
        envelopes.append(answer)
        items.extend(answer.get("items") or ())
        if not answer.get("has_more"):
            return items, envelopes
        cursor = answer["next_cursor"]


# @beacon[
#   id=oc-meta@_room_typed_coverage,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Bridge every Room page's flattened coverage back to typed Meta metadata without re-reading membership or lifecycle. Preserve incomplete floors and original reasons; any degraded page wins, fresh successful reads can clear old source silence, and store failures never become complete listings.,
# ]
def _room_typed_coverage(room, envelopes, *, listing=False, fresh=False, include_linked=False) -> dict[str, dict]:
    """Supplement Room coverage with the original typed reasons, backfill floor and linked-index metadata."""
    from engine.meta.views import coverage_entry, coverage_state
    rich = room.meta._coverage()
    listed = room.meta._listing(dict(rich)) if listing else dict(rich)
    base = {source: dict(entry) for source, entry in listed.items()}
    if include_linked:
        base["linked"] = room.meta._linked(rich)
    degraded = {"silent", "stale", "not_indexed", "not_offered", "unknown", "unnoted", "unavailable"}
    ranks = {"silent": 7, "unavailable": 7, "unknown": 6, "not_indexed": 5, "not_offered": 4,
             "stale": 3, "unnoted": 2}
    seen = {}
    store_problem = None
    for answer in envelopes:
        cov, err = answer.get("coverage") or {}, answer.get("error") or {}
        if cov.get("store", "ok") != "ok":
            store_problem = err.get("message") or "; ".join(answer.get("stale") or ()) or "Room store is unavailable"
        for source, state in cov.items():
            if source == "store":
                continue
            old = seen.get(source)
            if old is not None and ranks.get(old["state"], 0) > ranks.get(state, 0):
                continue
            original = listed.get(source) or rich.get(source) or base.get(source) or {}
            reason = original.get("why") if coverage_state(original) == state else None
            if state in degraded and not reason:
                reason = next((line.split(": ", 1)[1] for line in answer.get("stale") or ()
                               if line.startswith(f"{source}: ")), None) or err.get("message")
            entry = (coverage_entry("ok", fresh=True) if fresh and state == "ok" else
                     {**original, "state": state})
            if reason:
                entry["why"] = reason
            if listing and original.get("incomplete"):
                entry.update(incomplete=True, floor=original.get("floor"))
            seen[source] = entry
    for source, entry in seen.items():
        if fresh or entry["state"] in degraded or source not in base:
            base[source] = entry
    if store_problem:
        for source in {"claude", "opencode", "antigravity", *base}:
            old = base.get(source) or {}
            base[source] = {**old, "state": "silent", "why": store_problem}
        base["store"] = coverage_entry("silent", why=store_problem)
    else:
        base["store"] = coverage_entry("ok")
    return base


def _room_status_token(answer) -> str | None:
    """Project canonical Room lifecycle and phase; unknown or closed never implies positive running."""
    error = answer.get("error") or {}
    data = answer.get("data") if "data" in answer else answer
    data = data or {}
    if error.get("code") == "not_found" or data.get("state") == "ended" or data.get("phase") == "gone":
        return None
    if error or data.get("state") not in ("starting", "open", "closed") or data.get("phase") in (None, "unknown"):
        return "unknown"
    if data.get("state") == "closed":
        return "attention" if data.get("phase") == "attention" else None
    return {"starting": "starting", "running": "busy", "waiting": "bg-wait",
            "recovering": "recovering", "attention": "attention"}.get(data.get("phase"))


def _room_watch_wait(room, data) -> bool:
    """Retain the existing recorded-watch display overlay only after Room proves a known done phase."""
    if data.get("state") not in ("starting", "open", "closed") or data.get("phase") != "done":
        return False
    try:
        return room.meta.session(data["id"], index_only=True).state.value == "waiting"
    except Exception:  # noqa: BLE001 — unavailable watch metadata never manufactures a wait
        return False


def _room_native(data, native=None) -> dict:
    """Join canonical identity to exact-ID native display metadata without guessing agent, model or account."""
    out = dict(native or {})
    out.update(id=data["id"], backend=data.get("backend"), _room=dict(data))
    md = dict(out.get("metadata") or {})
    for source, target in (("program", "program"), ("socket", "socket"), ("parent", "parent_seat"),
                           ("kind", "kind"), ("role", "seat_role")):
        if source in data:
            md[target] = data[source]
    if "parent" in data:
        out["parentID"] = data["parent"]
    out["metadata"] = md
    if not out.get("title"):
        out["title"] = data.get("title") or ""
    times = dict(out.get("time") or {})
    for source, target in (("created", "created"), ("recency", "updated")):
        if not times.get(target) and isinstance(data.get(source), (float, int)):
            times[target] = int(data[source] * 1000)
    out["time"] = times
    return out


# @beacon[
#   id=oc-meta@program_now,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=The one way an async command-line reader asks Meta about a program now (the steer, a self-resume, the preflight): program(p, fresh=True) on a thread, because Meta's records adapter runs each Workflowy read in its own event loop and would read every root as unreadable on the caller's.,
# ]
async def program_now(handle: str):
    """``open_meta().program(handle, fresh=True)`` from inside a running event loop (on a thread). Raises
    ``NoSuchProgram`` as the question does."""
    return await asyncio.to_thread(lambda: open_meta().program(handle, fresh=True))


# @beacon[
#   id=oc-meta@members,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Which sessions belong to these programs, for a command-line reader that shows them (spec VXED27 §5 M3 NOW, M6 telemetry): Meta's program(p).members (its index as a display reader reads it, else its fresh read), always asked on a worker thread so a caller inside a running event loop is safe (Meta's records reads run loops of their own). → (member ids, the handles it could not answer whole: unreadable, or read with a backend silent: a lower bound, never none); a program no source has is none.,
# ]
def members(handles, *, meta=None) -> tuple[set, list]:
    """(the member ids of these programs, ``[[handle], …]`` for each program Meta could not answer whole) from ``meta``
    (default: ``open_meta()``), on a worker thread."""
    return _gather(handles, meta, "program")


# @beacon[
#   id=oc-meta@members_now,
#   slice_labels=opc-engine,opc-basic,opc-host-callers,
#   kind=ast,
#   comment=Read fresh program membership, then fresh state for those members and explicit extra ids on one worker thread, safely outside a running caller event loop. Program discovery spans all three backends plus indexed and History members; state refresh can read each native member again. Return the ProgramView and per-id SessionViews with their source coverage; fresh answers do not persist the index.,
# ]
def members_now(handle, also=(), *, meta=None):
    """(``program(handle, fresh=True)``, ``sessions(its members and also, fresh=True)``) from ``meta`` (default:
    ``open_meta()``), on a worker thread."""
    from concurrent.futures import ThreadPoolExecutor

    def ask():
        m = meta or open_meta()
        view = m.program(handle, fresh=True)
        return view, m.sessions(list(dict.fromkeys([*view.members, *(s for s in also if s)])), fresh=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(ask).result()


# @beacon[
#   id=oc-meta@on_sockets,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Read sessions attributed to named AP sockets through Meta on one worker thread: indexed membership first, with cold discovery across all three offered backends when needed. Return ids and the sockets whose membership could not be read whole as a lower bound, never an empty proof. Handles without a socket core are not queried.,
# ]
def on_sockets(handles, *, meta=None) -> tuple[set, list]:
    """(the ids of every session ever on these sockets, ``[[handle], …]`` for each socket Meta could not answer whole)
    from ``meta`` (default: ``open_meta()``), on a worker thread. Only an ``[ap:…]`` handle names a socket's sessions
    (``rules.socket_core``, the rule ``Meta.socket`` answers by): any other handle has none, so it is not asked (its
    answer would cost a records read for no session)."""
    from engine.meta.rules import socket_core
    return _gather([h for h in handles if socket_core(h)], meta, "socket")


# @beacon[
#   id=oc-meta@kinds,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Quick or full of the programs Meta holds, for a display reader whose 📇 card names no kind (ruling 72T3YU: oc_common.quick_policy is the one authority, and Meta's program(p).kind reads it): one read of Meta's index (overview(): no fresh read, no Workflowy call), asked only for the programs a reader could not answer itself. → {handle: quick|full}; a program Meta does not hold, or Meta unreadable, is absent (the reader shows it unknown, never a guess).,
# ]
def kinds(handles, *, meta=None) -> dict:
    """{handle: ``quick`` | ``full``} for each of these programs Meta's index holds, from ``meta`` (default:
    ``open_meta()``); none asked, none read. Never a fresh read: a program the index lacks is absent, as is every one
    when Meta cannot be read."""
    from engine.meta.rules import program_handle
    wanted = {program_handle(h) or h for h in handles if h}
    if not wanted:
        return {}
    try:
        cards = (meta or open_meta()).overview().programs
    except Exception:  # noqa: BLE001 — Meta unreadable: these kinds are unknown, never guessed
        return {}
    return {c.handle: c.kind for c in cards if c.handle in wanted and c.kind in ("quick", "full")}


# @beacon[
#   id=oc-meta@lines,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=Read indexed session lines in one non-fresh Meta batch for display and usage attribution. Lines come from typed launch or follow-up stamps and indexed leg evidence, not socket-title parsing. Omit sessions with no known line or an unavailable Meta answer so the reader can retain its own unstamped-history evidence.,
# ]
def lines(ids, *, meta=None) -> dict:
    """{session id: its line} for each of ``ids`` Meta's index places on a line, from ``meta`` (default:
    ``open_meta()``) in one batch; none asked, none read; Meta unreadable → {}."""
    wanted = [sid for sid in dict.fromkeys(ids or ()) if sid]
    if not wanted:
        return {}
    try:
        views = (meta or open_meta()).sessions(wanted)
    except Exception:  # noqa: BLE001 — Meta unreadable: these lines are unknown, never guessed
        return {}
    return {sid: view.line for sid, view in views.items() if view.line}


# @beacon[
#   id=oc-meta@places,
#   slice_labels=opc-engine,opc-basic,opc-pane,
#   kind=ast,
#   comment=Where each of these sessions sits in a program's tree, for a display reader (spec VXED27 §5 M13, §25 MA: the App's tree): Meta's session(s).program, conductor_n (its Conductor's registry number, rules.conductor_number) and started_by (rules.started_by, the tree's parent) from one batch read of its index (sessions(ids)), never a fresh read. → {id: {program, conductor_n, parent}}; an id the index does not hold, or Meta unreadable, is absent (the reader keeps the stamp's own reading, never a guess).,
# ]
def places(ids, *, meta=None) -> dict:
    """{session id: {``program``, ``conductor_n``, ``parent``}} for each of ``ids`` Meta's index holds, from ``meta``
    (default: ``open_meta()``) in one batch; none asked, none read; Meta unreadable → {}."""
    wanted = [sid for sid in dict.fromkeys(ids or ()) if isinstance(sid, str) and sid]
    if not wanted:
        return {}
    try:
        from engine.meta.views import coverage_state
        views = (meta or open_meta()).sessions(wanted)
    except Exception:  # noqa: BLE001 — Meta unreadable: these places are unknown, never guessed
        return {}
    return {sid: {"program": view.program, "conductor_n": view.conductor_n, "parent": view.started_by}
            for sid, view in views.items() if coverage_state((view.coverage or {}).get("index")) != "not_indexed"}


def _gather(handles, meta, question: str) -> tuple[set, list]:
    """One of Meta's questions (``program`` → its members, ``socket`` → its sessions) for each handle, off any running
    event loop (Meta's records reads run loops of their own): (the ids, the handles it could not answer whole)."""
    handles = [h for h in dict.fromkeys(handles) if h]
    if not handles:
        return set(), []
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(_ask, handles, meta, question).result()


def _ask(handles, meta, question: str) -> tuple[set, list]:
    from engine.meta import NoSuchProgram, NoSuchSocket
    from engine.meta.views import unread as coverage_unread
    found, unread = set(), []
    try:
        meta = meta or open_meta()
    except Exception:  # noqa: BLE001 — Meta could not be opened: every handle unread
        return found, [list(handles)]
    for handle in handles:
        try:
            view = meta.program(handle) if question == "program" else meta.socket(handle)
        except (NoSuchProgram, NoSuchSocket):   # every source answered and none has it (§3): no sessions
            continue
        except Exception:  # noqa: BLE001 — this handle's sessions unread: said, never none
            unread.append([handle])
            continue
        found.update(view.members if question == "program" else (s.id for s in view.sessions))
        if coverage_unread(view.coverage):
            unread.append([handle])   # silent, or OpenCode history not whole: a lower bound, never none
    return found, unread


def _silent(view_or_coverage, backend: str | None = None) -> bool:
    """A source the answer needed was silent: reads typed Meta coverage via ``engine.meta.views.any_silent``."""
    from engine.meta.views import any_silent
    if backend is None:
        backend = getattr(view_or_coverage, "backend", None)
    return any_silent(view_or_coverage, backend=backend)


def _cov(coverage: dict) -> str:
    from engine.meta.views import format_coverage
    return " · ".join(f"{k} {format_coverage(v)}" for k, v in (coverage or {}).items())


def _at_least(coverage: dict, n: int) -> str:
    """A count of listed sessions as a reader shows it: ``n``, or ``at least n, unread: ‹backends›`` when the answer
    lists them only in part (``views.unread``: a backend silent, or Meta's OpenCode history not whole), never ``0``
    as if there were none."""
    from engine.meta.views import unread
    short = unread(coverage)
    return f"at least {n}, unread: {', '.join(short)}" if short else str(n)


def show_session(v) -> str:
    return "\n".join([f"Session {v.id} ({v.backend}) · {v.place}" + (f" · {v.holds}" if v.holds else ""),
                      f"  program {v.program or '—'} · conductor {v.conductor or '—'} · role {v.role or '—'}",
                      f"  socket {v.socket or '—'} · line {v.line or '—'} · leg {v.leg or '—'}",
                      f"  state {v.state.value} (at {_at(v.state.at)}) · started {_at(v.started)} · "
                      f"by {v.started_by or '—'}"]
                     + [f"  ! {p}" for p in v.problems] + [f"  coverage: {_cov(v.coverage)}"])


def _stop_waits_milestones(v) -> list[str]:
    """U04 ([ap:06TT8A] §6.6): the program's stop, its open waits and its milestones, from Program Core's readings
    (``rules.open_waits``, the one rule for what it waits on); a list whose coverage is not ok prints unknown, never 0."""
    from engine.meta.rules import open_waits
    records = v.records if isinstance(v.records, dict) else {}
    waits, marks = records.get("waits") or {}, records.get("milestones") or {}
    said = {k: (env.get("coverage") or {}) for k, env in (("waits", waits), ("milestones", marks))}
    state = {k: c.get("state") or "not_read" for k, c in said.items()}
    typed = (said["waits"].get("sources") or {}).get("typed")
    n = open_waits(records)
    stop = records.get("stop")
    if stop:
        line = (f"  Stop: since {_at(stop['since']) if stop.get('since') else 'unknown'} · {stop.get('stops')} stop(s) "
                f"· last {_at(stop.get('last_at'))} · waiting on {len(n) if n is not None else 'unknown'} open wait(s)")
    else:
        line = "  Stop: none recorded" if typed == "ok" else f"  Stop: unknown · coverage {typed or state['waits']}"
    why = said["waits"].get("why")
    return [line, f"  Waits: {len(n) if n is not None else 'unknown'} open · coverage {state['waits']}"
                  + (f": {why}" if why else ""),
            f"  Milestones: {len(marks.get('items') or ()) if state['milestones'] in ('ok', 'stale') else 'unknown'}"
            f" · coverage {state['milestones']}"]


# @beacon[
#   id=oc-meta@show_program,
#   slice_labels=opc-engine,opc-basic,
#   kind=ast,
#   comment=oc.sh meta program's text: the program's status line, then (U04 06TT8A §6.6) its Stop (since, stops, last, how many open waits), its Waits (open count and coverage) and its Milestones (count and coverage), a list whose coverage is not ok printed unknown, never 0; then its Conductor, lifecycle, pause, running legs, tenures, members, problems and coverage. --json carries the same view through as_json.,
# ]
def show_program(v, *, now: bool = False) -> str:
    from engine.meta.rules import acting_conductor
    c, why = acting_conductor(v)
    life = v.lifecycle or {}
    asked = life.get("seal_requested")
    out = [f"Program {v.handle} · {v.name or 'name unavailable'} · {v.kind} · {v.status}"
           + (f" · {v.activity}" if v.activity and v.activity != v.status else ""),
           *_stop_waits_milestones(v),
           f"  Conductor: " + (f"-{int(c.get('number') or 0):03d} {c.get('session')} ({c.get('state')})" if c
                               else f"none · {why}")]
    if life.get("sealed") or asked:
        out.append("  Lifecycle: " + (f"sealed {life['sealed']} · {life.get('seal') or '—'} · {_at(life.get('sealed_at'))}"
                                      if life.get("sealed") else "open")
                   + (f" · seal requested by {asked.get('by') or '?'} {_at(asked.get('at'))}"
                      + (" (fulfilled)" if asked.get("fulfilled") else "") if asked else ""))
    pause = getattr(v, "pause", None) or {}
    if pause.get("since") is not None:     # U03: Program Core's answer (rules.pause_now); unreadable: a problem below
        who = f"by {pause.get('by') or '?'}" + (f" (via {pause['via']})" if pause.get("via") else "")
        if pause.get("in_force"):
            out.append(f"  ⏸ paused since {_at(pause['since'])} {who} · underlying {pause.get('underlying') or '?'}"
                       + (f" · why: {pause['why']}" if pause.get("why") else "")
                       + (f" · ref {pause['ref']}" if pause.get("ref") else ""))
        else:
            ended = pause.get("ended") or {}
            out.append(f"  Pause: ended by {ended.get('by') or '?'} {_at(ended.get('at'))} (paused since "
                       f"{_at(pause['since'])} {who})")
    out.append(f"  Running ({len(v.running)}):" if v.running else "  Running: nothing")
    for r in v.running:
        out.append(f"    {r.line or '(no line)'} · Leg {r.leg or '?'} · {r.socket} · {r.worker or '—'} · since "
                   f"{_at(r.since)}")
    if not now:
        out.append(f"  Tenures: " + (", ".join(f"-{t['number']:03d} {t.get('session') or '—'}" for t in v.tenures)
                                     or "—"))
        out.append(f"  Members {_at_least(v.coverage, len(v.members))} · support {len(v.support)} · lines "
                   f"{len(v.lines)} · version {v.version}")
    out += [f"  ! {p}" for p in v.problems] + [f"  coverage: {_cov(v.coverage)}"]
    return "\n".join(out)


def show_socket(v) -> str:
    out = [f"Socket {v.handle} · program {v.program or '—'} · {v.line or '(no line)'} · Leg {v.leg or '?'} · "
           f"{v.status}" + (f" · {v.heading}" if v.heading else "")]
    out += [f"  {s.id} · {s.backend} · {s.kind or '?'} · {s.state} · started {_at(s.started)}" for s in v.sessions]
    from engine.meta.views import unread
    if unread(v.coverage):                          # never an empty list read as none
        out.append(f"  Sessions: {_at_least(v.coverage, len(v.sessions))}")
    return "\n".join(out + [f"  ! {p}" for p in v.problems] + [f"  coverage: {_cov(v.coverage)}"])


def show_overview(v) -> str:
    out = [f"Programs ({len(v.programs)}):"]
    for c in v.programs:
        con = c.conductor or {}
        out.append(f"  {c.handle} · {c.status} · {c.kind} · {c.name or '—'}"
                   + (f" · -{int(con.get('number') or 0):03d}" if con else "") + (f" · {len(c.running)} running"
                                                                                   if c.running else ""))
    for k, ids in v.outside.items():
        out.append(f"{k.capitalize()} ({_at_least(v.coverage, len(ids))}): "
                   + (", ".join(ids[:12]) + (" …" if len(ids) > 12 else "") or "—"))
    return "\n".join(out + [f"coverage: {_cov(v.coverage)}"])


# ------------------------------------------------------------------ compare (old readers beside Meta)

_HISTORY: list = []


def _history_read() -> tuple[dict, dict]:
    """The ``history`` compare's two sides over one live OpenCode read (once per process, every handle the same read):
    ``{sid: core}`` by History's rule before M1a (``opencode_row``'s program; a parked warm fork, which it hides, by its
    stamp or its seat title) and by ``oc_history.programs_for_opencode`` now (Meta's ladder)."""
    if not _HISTORY:
        import oc_history
        from oc_client import oc_sessions
        from opencode_programs import SEAT_TITLE, _core, opencode_row
        by_id = {s["id"]: s for s in oc_sessions()}
        old = {}
        for sid, info in by_id.items():
            row = opencode_row(info, by_id)
            md = info.get("metadata") if isinstance(info.get("metadata"), dict) else {}
            title = SEAT_TITLE.match(info.get("title") or "")
            old[sid] = row.get("program") if row is not None else (
                _core(md.get("program")) or (title.group(1) if title else None))
        _HISTORY.extend([old, {sid: v[0] for sid, v in oc_history.programs_for_opencode(by_id).items()}])
    return _HISTORY[0], _HISTORY[1]


_SEARCH: list = []


def _search_read(archived_sessions, inventory, oc_search, closing) -> list[dict]:
    """The ``search`` compare's sessions (once per process): every live OpenCode session in its database, every Claude
    session the host lists, and every History-only conversation (with the program History archived it under)."""
    if not _SEARCH:
        with closing(oc_search.connect()) as con:
            live = [{"id": sid, "title": title} for sid, title in con.execute("SELECT id, title FROM session_v2")]
        claude = inventory()
        if not claude.get("ok"):
            raise RuntimeError(claude.get("note") or "the Claude host did not answer")
        live += [{"id": s["id"], "title": s.get("title")} for s in claude.get("sessions") or []]
        _SEARCH.extend(live + archived_sessions({s["id"] for s in live}))
    return _SEARCH


_KIND: dict = {}


def _kind_read(meta) -> dict:
    """The quick-or-full compares' shared reads (once per process): NOW's program rows over its window (the sessions'
    evidence the old rule read), every 📇 card, --find's cached root headings (their title-word kind, the old parse),
    --find's index built now as ``build_index`` builds it from local reads (``program_index``), and Meta's index kinds
    (``overview()``: the one authority's answer, where Meta holds the program)."""
    if not _KIND:
        import time
        import oc_view_find
        import oc_view_now
        from program_cards import ProgramCards
        window = oc_view_now.window_inventory((time.time() - oc_view_now.window_seconds(oc_view_now.WINDOW)) * 1000)
        cards = ProgramCards()
        every = cards.all()
        roots = oc_view_find.cached_roots()
        history, _ = oc_view_find.read_history()
        live, _ = oc_view_find.live_programs()
        _KIND.update(rows={r.handle: r for r in oc_view_now.program_rows(window, cards=cards) if r.kind == "program"},
                     cards=every, roots=roots, held={c.handle: c.kind for c in meta.overview().programs},
                     find={e["core"]: e for e in oc_view_find.program_index(history, every, live, roots)})
    return _KIND


_WORKERS: list = []


def _workers_read():
    """The ``workersocket`` compare's inventory (once per process): the boom's grouping (``ViewEntries``) over every
    OpenCode session and every Claude session the host lists, in OpenCode's shape."""
    if not _WORKERS:
        from oc_claude_view import inventory
        from oc_client import oc_sessions
        from engine.meta.rules import ViewEntries
        claude = inventory()
        if not claude.get("ok"):
            raise RuntimeError(claude.get("note") or "the Claude host did not answer")
        _WORKERS.append(ViewEntries([*oc_sessions(), *(claude.get("sessions") or [])]))
    return _WORKERS[0]


def _old_socket(session, prompt):
    """Typed session socket reader (shares ``rules.session_socket``; never parses prompt prose)."""
    from engine.meta.rules import session_socket
    return session_socket(session)[0]


def _old_kind(card, root, entry):
    """Program kind from typed sources only: card kind, root kind, Conductor ``quick_program`` stamp, or member
    ``quick`` stamp (never title emoji)."""
    from engine.meta.rules import metadata
    for source in (card, root):
        if source and source.get("kind") in ("full", "quick"):
            return source["kind"]
    if not entry:
        return None
    for conductor in reversed(entry.conductors):
        stamp = metadata(conductor).get("quick_program")
        if isinstance(stamp, bool):
            return "quick" if stamp else "full"
    return "quick" if any(metadata(s).get("quick") is True for s in entry.members) else "full"


def _window(handle) -> float | None:
    """A compare's window handle ("14d", "36h") in seconds, else None (a program handle)."""
    import re
    found = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([dh])\s*", str(handle or ""))
    return float(found[1]) * (86400 if found[2] == "d" else 3600) if found else None


def _ledger_sessions(handle) -> list[tuple]:
    """The usage ledger's sessions a role compare reads, read-only through its own reader: a program's (program_of_row
    over its root and stamp) or, for a window handle, every session with a call in it; each (id, row_code, seat_role,
    agent, title), its row the launch stamp's, else the taxonomy's read row (session_rows)."""
    import time
    from contextlib import closing
    from engine.meta.rules import program_handle, program_of_row
    from usage_db_quota import default_db
    from usage_db_sources import open_source
    window = _window(handle)
    with closing(open_source(default_db())) as db:
        if window:
            return [tuple(r) for r in db.execute(
                "SELECT s.id, sr.row_code, s.seat_role, s.agent, s.title FROM sessions s LEFT JOIN session_rows sr "
                "ON sr.session_id=s.id WHERE s.id IN (SELECT DISTINCT session_id FROM calls WHERE timestamp>=?)",
                (time.time() - window,))]
        p = program_handle(handle) or handle
        rows = db.execute("SELECT s.id, s.program_root, s.stamp_program, p.kind, sr.row_code, s.seat_role, s.agent, "
                          "s.title FROM sessions s LEFT JOIN programs p ON p.id=s.program_root LEFT JOIN session_rows "
                          "sr ON sr.session_id=s.id WHERE s.program_root=? OR s.stamp_program=?", (p, p)).fetchall()
    return [(r[0], *r[4:]) for r in rows if program_of_row(r[2], r[1], r[3]) == p]


# allocator_telemetry's own word table before M1a Leg 7 (ROLE_BLOCKS: the ledger's seat_role alone → a block), kept
# here only as the blocks compare's old side.
_OLD_BLOCKS = {
    "implementer": "implementers", "prose worker": "implementers", "quick worker": "implementers",
    "repair": "implementers", "repair leg": "implementers", "spike": "implementers",
    "spec author": "authors", "prompt author": "authors", "planner": "authors",
    "spine planner": "authors", "support planner": "authors",
    "findings auditor": "findings", "finder": "findings", "reviewer": "findings",
    "audit shard": "findings", "whole-wave finder": "findings",
    "focused auditor": "findings", "consolidation auditor": "findings",
    "strictness pass": "findings",
    "adjudicator": "deciding", "adjudicator / verdict": "deciding",
    "verdict": "deciding", "verdict author": "deciding",
    "conductor": "conductor",
    "consolidator": "support", "navigator": "support", "recon": "support",
    "test analyst": "support", "sidecar": "support", "parallelization sidecar": "support",
    "pre-pass / base": "support", "pre-pass fork": "support",
    "helper": "helpers", "quick helper": "helpers", "subagent": "helpers",
}


# @beacon[
#   id=oc-meta@_blocks_compare,
#   slice_labels=opc-engine,opc-allocator,
#   kind=ast,
#   comment=oc.sh meta compare blocks ‹window›: the allocator's seven blocks before M1a Leg 7 (_OLD_BLOCKS over the ledger's seat_role alone) beside what allocator_telemetry reads now (the session's row through rules.ROLE_BLOCKS, else Meta's derived reading), read-only over a ledger window (14d: the allocator's own): calls and sessions moved by old → new block with the rows behind them, the bootstrap's block token profiles old and new, and every SEAT LADDERS role's priced profile (what _list_rate prices a missing cell with), old and new.,
# ]
def _blocks_compare(handle) -> dict:
    """The allocator's blocks, old and new, over one ledger window (``handle``: "14d", the allocator's long window)."""
    import collections
    import time
    from contextlib import closing
    import allocator_telemetry as t
    from engine.meta.rules import role_block, role_reading
    from oc_allocator_price import _role
    from usage_db_quota import default_db
    from usage_db_sources import open_source
    until = time.time()
    since = until - (_window(handle) or 14 * 86400)

    def old_block(word):
        return _OLD_BLOCKS.get(str(word or "").casefold(), "unknown")

    def new_block(word):
        return role_block(role_reading(None, word)[0])
    with closing(open_source(default_db())) as db:
        calls = t._rows(db, since, until)
        moves, examples = collections.Counter(), collections.defaultdict(collections.Counter)
        sessions = collections.defaultdict(set)
        for r in calls:
            key = (old_block(r["role"]), r["block"])
            moves[key] += 1
            sessions[key].add(r["session_id"])
            examples[key][f"{r['role']} · {r['row']}{' (derived)' if r['derived'] else ''}"] += 1
        runs = t._runs(calls, since, until)
        new = t.pricing_bootstrap(db, runs, {}, until)["tokens_per_hour"]
        old = t.pricing_bootstrap(db, [{**run, "block": old_block(run["role"])} for run in runs], {}, until)[
            "tokens_per_hour"]
    try:
        from engine.meta.feeds import WorkflowyRecords
        from oc_common import extract_yaml_block
        note = (WorkflowyRecords().root("[ap:UM3CSW]") or {}).get("note") or ""
        ladder_roles = sorted((extract_yaml_block(note, "seat_ladders") or {}).get("roles") or {})
    except Exception as error:  # noqa: BLE001 — the ladders unread: said, and the rest still compared
        ladder_roles, unread = [], f"{type(error).__name__}: {error}"
    else:
        unread = None if ladder_roles else "no roles read from SEAT LADDERS [ap:UM3CSW]"

    def priced(role, profiles, block_of):   # oc_allocator_price._list_rate's profile for a missing cell
        key = role if profiles.get(role) else _role(role)
        tokens = profiles.get(role) or profiles.get(_role(role))
        if not tokens and _role(role) == "documentation maintainer":
            tokens = profiles.get("prose worker") or profiles.get("block:implementers")
            key = "prose worker" if profiles.get("prose worker") else "block:implementers"
        if not tokens:
            key = "block:" + block_of(_role(role))
            tokens = profiles.get(key)
        return key, ({k: round(v, 6) for k, v in tokens.items()} if tokens else None)
    ladders = {role: (priced(role, old, old_block), priced(role, new, new_block)) for role in ladder_roles}
    blocks = sorted(k for k in set(old) | set(new) if k.startswith("block:"))
    moved = sorted((k for k in moves if k[0] != k[1]), key=lambda k: -moves[k])
    differ_ladders = sorted(role for role, (o, n) in ladders.items() if o != n)
    return {"reader": "blocks", "handle": handle, "equal": not moved and not differ_ladders, "calls": len(calls),
            "old": {b: sum(n for (o, _), n in moves.items() if o == b) for b in sorted({o for o, _ in moves})},
            "meta": {b: sum(n for (_, c), n in moves.items() if c == b) for b in sorted({c for _, c in moves})},
            "only_old": [f"{o} → {n}: {moves[(o, n)]} calls, {len(sessions[(o, n)])} sessions" for o, n in moved],
            "only_meta": [f"{o} → {n}: " + "; ".join(f"{w} ×{c}" for w, c in examples[(o, n)].most_common(8))
                          for o, n in moved],
            "profiles_changed": [k for k in blocks if old.get(k) != new.get(k)],
            "profiles": {k: {"old": old.get(k), "new": new.get(k)} for k in blocks},
            "ladders": {role: {"old": o[0], "new": n[0], "same_profile": o[1] == n[1], "priced_old": o[1] is not None,
                               "priced_new": n[1] is not None} for role, (o, n) in ladders.items()},
            "ladders_differ": differ_ladders, "ladders_unread": unread}


def _light_workflowy():
    """The old readers' Workflowy reads through the lightweight client (the same reads; the full client's connect
    costs about a minute per handle, the lightweight one a second)."""
    from oc_common import Workflowy
    return Workflowy(lightweight=True)


_SEAL: list = []


def _seal_read():
    """The ``seal`` compare's live reads before M1-seal (once per process, every handle the same read): OpenCode's whole
    session list and its active set, and the Claude host's observer call."""
    if not _SEAL:
        import oc_claude
        from oc_claude_view import observer_call
        from oc_common import oc_sessions, oc_status
        ok, status = oc_status()
        if not ok:
            raise RuntimeError("/api/session/active did not answer")
        _SEAL.extend([oc_sessions(), status, observer_call(oc_claude.connect(require_seats=False, wait=False))])
    return _SEAL


def _old_quiescence(rows, program) -> tuple[bool, list[str], set]:
    """``oc_seal.quiescence`` before M1-seal (its own walk, kept here only as the ``seal`` compare's old side) → (clear,
    blockers, the sessions it checked): every Claude registry row on the host; each live OpenCode registry row and every
    descendant of it (a walk over the whole list); the program's top-level forks by their stamp; and its Claude members
    by program core, then by parent to closure (``oc_claude_view.program_members``), less its registry rows."""
    import oc_backend
    import oc_claude
    from oc_claude_view import program_members
    from oc_common import ap_core, children_of, row_backend, row_session_id
    sessions, status, call = _seal_read()
    by_id = {s.get("id"): s for s in sessions}
    blockers, checked = [], set()

    def descendants(sid):
        seen, out, todo = {sid}, [], [sid]
        while todo:
            for kid in children_of(todo.pop(), sessions):
                if kid.get("id") not in seen:
                    seen.add(kid["id"])
                    out.append(kid)
                    todo.append(kid["id"])
        return out
    for row in [r for r in rows if row_backend(r) == "claude"]:
        cid = row_session_id(row)
        checked.add(cid)
        try:
            st = oc_claude.status(cid)
        except Exception as e:  # noqa: BLE001
            from claude_headless.errors import EXECUTION_NOT_FOUND, error_code
            if error_code(e) != EXECUTION_NOT_FOUND or getattr(e, "lost", False):
                blockers.append(f"{cid}: the Claude host cannot say whether it is idle — not sealing blind")
            continue
        if st["busy"]:
            blockers.append(f"{cid} busy")
    live_rows = [r for r in rows if row_backend(r) == "opencode" and row_session_id(r) in by_id]
    for row in live_rows:
        sid = row_session_id(row)
        checked.add(sid)
        if status.get(sid, "idle") != "idle":
            blockers.append(f"{sid} busy")
            continue
        for kid in descendants(sid):
            checked.add(kid["id"])
            if status.get(kid["id"], "idle") != "idle":
                blockers.append(f"{kid['id']} busy")
    core = ap_core(program) or program
    forks = [s for s in sessions if not s.get("parentID")
             and (ap_core(str((s.get("metadata") or {}).get("program") or "")) == core)]
    for s in forks:
        checked.add(s["id"])
        if status.get(s["id"], "idle") != "idle":
            blockers.append(f"{s['id']} busy")
    program_ids = {row_session_id(r) for r in rows if row_session_id(r)} | {s["id"] for s in forks}
    for sid in [row_session_id(r) for r in live_rows]:
        program_ids |= {k["id"] for k in descendants(sid)}
    row_ids = {row_session_id(r) for r in rows if row_backend(r) == "claude"}
    found = program_members(call, core, set(program_ids) | row_ids)
    for eid, r in found.items():
        if eid in row_ids:
            continue
        checked.add(eid)
        if oc_backend.seat_busy(r):
            blockers.append(f"{eid} busy")
    return not blockers, blockers, {c for c in checked if c}


# @beacon[
#   id=oc-meta@_seal_compare,
#   slice_labels=opc-engine,opc-history,
#   kind=ast,
#   comment=oc.sh meta compare seal ‹handle…› (spec VXED27 §5 M7, M1-seal: shown equal first): the seal's quiescence before (_old_quiescence, its own live walk) beside now (oc_seal.quiet_verdict over Program Core's members_now), over the program's whole registry read once: the sessions each checks that still exist (read now through Meta: ended ones set apart), the verdicts and the busy sessions; equal when both live sets and both verdicts agree. History's pruned members and every ended one are counted beside, never a difference.,
# ]
def _seal_compare(meta, handle) -> dict:
    """The seal's quiescence, old and new, for one program, read now from the live fleet; both read-only."""
    import oc_seal
    from engine.meta.feeds import WorkflowyRecords
    from engine.meta.rules import program_handle
    from oc_common import row_session_id
    p = program_handle(handle) or handle
    records = WorkflowyRecords()
    root = records.root(p)
    if root is None:
        raise LookupError(f"{p}: the root does not read")
    rows = records.registry(p, root.get("note") or "")
    old_clear, old_blockers, old_ids = _old_quiescence(rows, p)
    view, said = members_now(p, [row_session_id(r) for r in rows if row_session_id(r)], meta=meta)
    new_clear, _notes, new_blockers = oc_seal.quiet_verdict(rows, view, said)
    readings = {sid: v.state.value for sid, v in said.items()}
    missing = sorted(old_ids - set(readings))
    if missing:     # the old side's sessions Meta does not name: read now too, so both sides are judged alike
        readings.update({sid: v.state.value for sid, v in meta.sessions(missing, fresh=True).items()})
    try:
        pruned = {r["id"] for r in meta.feeds["history"].pruned(p)} if meta.feeds.get("history") else set()
    except Exception:  # noqa: BLE001 — History unread: its count reads none, said by the coverage
        pruned = set()
    old_live = {s for s in old_ids if readings.get(s) != "ended"}
    new_live = {s for s in readings if s not in missing and readings[s] != "ended"}
    busy_old = sorted(b.split()[0] for b in old_blockers if b.endswith(" busy"))
    busy_new = sorted(s for s, state in readings.items() if state == "busy" and s not in missing)
    return {"reader": "seal", "handle": handle, "old": sorted(old_live), "meta": sorted(new_live),
            "equal": old_live == new_live and old_clear == new_clear,
            "only_old": [f"{s} ({readings.get(s)})" for s in sorted(old_live - new_live)],
            "only_meta": [f"{s} ({readings.get(s)})" for s in sorted(new_live - old_live)],
            "verdict": {"old": "clear" if old_clear else "blocked", "meta": "clear" if new_clear else "blocked"},
            "busy": {"old": busy_old, "meta": busy_new},
            "blockers": {"old": old_blockers[:5], "meta": new_blockers[:5]},
            "ended": {"old": len(old_ids) - len(old_live), "meta": len(said) - len(new_live),
                      "history_pruned": len(pruned & set(said))},
            "coverage": {k: v for k, v in (view.coverage or {}).items() if k in ("claude", "opencode", "antigravity",
                                                                                  "workflowy", "linked", "history")}}


# @beacon[
#   id=oc-meta@compare,
#   slice_labels=opc-room-api,opc-addressing,
#   kind=ast,
#   comment=Compare existing read-only controls with their current acquisition owners. The conductor control inlines the prior fresh Meta and lightweight Workflowy read beside fresh Room holder resolution, retaining tuple, None and UNKNOWN normalization without either retired shim.,
# ]
def compare(meta, reader: str, handle: str) -> dict:
    """Compare existing readers; conductor keeps the old fresh Meta control beside the new Room holder."""
    if reader == "conductor":
        from engine.meta import NoSuchProgram
        from engine.meta.rules import ConductorStatus, ConductorUnknown, acting_conductor
        m = open_meta()
        try:
            rec = m.feeds.get("records")
            if rec is not None and hasattr(rec, "_run"):
                async def _run_with_client(work):
                    async with _light_workflowy() as wf:
                        return await work(wf)
                rec._run = lambda work: asyncio.run(_run_with_client(work))
            reading = acting_conductor(m.program(handle, fresh=True))
            old = ((str(reading.tenure["session"]), int(reading.tenure.get("number") or 0)) if reading.tenure else
                   ("UNKNOWN" if reading.status == ConductorStatus.UNKNOWN else None))
        except NoSuchProgram:
            old = None
        except ConductorUnknown:
            old = "UNKNOWN"
        finally:
            m.store.close()
        try:
            new = room_holder(handle, meta=meta)
        except ConductorUnknown:
            new = "UNKNOWN"
    elif reader == "newest":
        # the newest-bound rule (before M1a, oc_launch's self-resume predecessor and oc_engage.conductor_of, both gone): the
        # highest-numbered registry row with a session, whatever its liveness, beside the Conductor Meta names now
        from engine.meta.feeds import WorkflowyRecords
        from engine.meta.rules import ConductorStatus, acting_conductor
        from oc_binding import row_binding, row_session_id
        records = WorkflowyRecords()
        root = records.root(handle) or {}
        bound = [r for r in records.registry(handle, root.get("note") or "") if row_binding(r)]
        top = max(bound, key=lambda r: int(r.get("number") or 0)) if bound else None
        old = (row_session_id(top), int(top.get("number") or 0)) if top else None
        reading = acting_conductor(meta.program(handle, fresh=True))
        found, why = reading
        new = ((found["session"], found["number"]) if found else
               (why if reading.status == ConductorStatus.UNKNOWN else None))
    elif reader == "ledger":
        # a usage-ledger session's program: the report's --program filter before M1a (program_root only) beside the
        # report's filter now (usage_db_report.program_sessions: rules.program_of_row, the one rule posture and the
        # allocator read), read-only on the live ledger through its own reader
        from contextlib import closing
        from usage_db_quota import default_db
        from usage_db_report import program_sessions
        from usage_db_sources import open_source
        with closing(open_source(default_db())) as db:
            old = sorted(r[0] for r in db.execute("SELECT id FROM sessions WHERE program_root=?", (handle,)))
            new = program_sessions(db, handle)
    elif reader == "kind":
        import oc_common
        from engine.meta.feeds import WorkflowyRecords
        root = WorkflowyRecords().root(handle) or {}
        old = "quick" if oc_common.quick_policy(root.get("note") or "") else "full"
        new = meta.program(handle, fresh=True).kind
    elif reader == "peek":
        # oc_peek's quick-or-full test before M1a (a quick_state block present in the root note) beside Meta's kind
        # (rules.program_kind: oc_common.quick_policy, the root's policy.profile, which oc_peek now calls)
        from engine.meta.feeds import WorkflowyRecords
        from oc_common import extract_yaml_block
        root = WorkflowyRecords().root(handle) or {}
        old = "quick" if extract_yaml_block(root.get("note") or "", "quick_state") else "full"
        new = meta.program(handle, fresh=True).kind
    elif reader == "socket":
        import oc_seat
        from oc_client import oc_sessions, oc_status
        ok, status = oc_status()
        old = sorted(r[1] for r in oc_seat.socket_rows(handle, oc_sessions(), ok, status))
        new = sorted(s.id for s in meta.socket(handle).sessions)
    elif reader == "members":
        # which sessions belong to a program: the rule the command-line readers kept before M1a (oc_engage's,
        # oc_view_now's and oc_telemetry's program_sessions: the program named in the session's metadata, or its
        # handle in the title), over every session both backends hold now, beside Meta's program(p).members (the
        # index, else its fresh read: what a display reader gets); only_old / only_meta name the difference
        from engine.meta.rules import metadata, program_handle
        from oc_claude_view import inventory
        from oc_client import oc_sessions
        claude = inventory()
        if not claude.get("ok"):
            raise RuntimeError(claude.get("note") or "the Claude host did not answer")
        every = [*(claude.get("sessions") or []), *oc_sessions()]
        p = program_handle(handle) or handle
        old = sorted({s["id"] for s in every if s.get("id") and (
            program_handle(metadata(s).get("program")) == p or p.upper() in str(s.get("title") or "").upper())})
        new = sorted(meta.program(p).members)
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old))}
    elif reader == "telemetry":
        # telemetry's program sessions (M6): oc_telemetry.Inventory.program's own rule before M1a over its own local
        # records (OpenCode's database and the host's records: the program in the metadata, or the handle in the
        # title) beside what it reads now (Meta's members through oc_meta.members, each read by id from those records)
        import oc_telemetry
        inv = oc_telemetry.Inventory()
        inv.meta = meta
        try:
            old = {s["sid"] for s in inv._oc("where instr(title, ?) > 0 or instr(metadata, ?) > 0", [handle, handle])
                   if s["program"] == handle or handle in s["title"]}
            old |= {sid for sid, r in inv.host.items()
                    if r.get("program") == handle or handle in ((r.get("labels") or {}).get("title") or "")}
            new = {s["sid"] for s in inv.program(handle)}
        finally:
            if inv.con is not None:
                inv.con.close()
        old, new = sorted(old), sorted(new)
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old)),
                **({"unread": True} if handle in inv.unread else {})}
    elif reader == "history":
        # History's OpenCode attribution (M8): its own rule before M1a (opencode_row's program, else a parked warm fork's
        # stamp or seat title) beside what it stores now (oc_history.programs_for_opencode: Meta's ladder over the same
        # read); "index" is Meta's own program(p).members on OpenCode, the one answer it must equal (index_equal)
        from engine.meta.rules import program_handle
        p = program_handle(handle) or handle
        old, new = (sorted(sid for sid, core in side.items() if core and f"[ap:{core}]" == p) for side in _history_read())
        index = sorted(m for m in meta.program(p).members if str(m).startswith("ses_"))
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old)),
                "index_equal": new == index, "only_index": sorted(set(index) - set(new)),
                "not_in_index": sorted(set(new) - set(index))}
    elif reader == "search":
        # oc.sh search --program (M5): its own rule before M1a (the handle in the session's title) beside what it admits
        # now (oc_search.of_program: Meta's members for a live session, History's archived program for a History-only
        # one), over every session search reads: OpenCode's database, the Claude host's list and History's own rows
        import argparse
        from contextlib import closing
        import oc_search
        from engine.meta.rules import program_handle
        from oc_claude_view import archived_sessions, inventory
        p = program_handle(handle) or handle
        args = argparse.Namespace(sid=None, program=p, title=None, agent=None, since=None)
        oc_search.program_filter(args, meta=meta)
        every = _search_read(archived_sessions, inventory, oc_search, closing)
        old = sorted(s["id"] for s in every if p in (s.get("title") or ""))
        new = sorted(s["id"] for s in every if oc_search.admits(s, args))
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old))}
    elif reader == "role":
        # posture's role group (§5 role) before M1a beside oc_posture.role_group now. Before: a codebook row by posture's
        # own prefix list (Leg 5 moved it onto rules.role_group), a session with none by posture's own words over its
        # seat_role, then its agent and title (Leg 7 moved it onto rules.role_reading). Now: the row, else Meta's one
        # derived reading, through rules.role_group. Over a program's ledger sessions (program_of_row), or with a window
        # for a handle ("14d", "36h": every ledger session with a call in it); a difference names the session's row, or
        # its derived one with the ledger's role it was read from
        import oc_posture
        from engine.meta.rules import role_reading

        def prefix_group(code):
            code = str(code or "").strip().upper()
            for prefix, group in (("AUDIT", "auditors"), ("IMPL", "doing"), ("PROMPT_AUTHOR", "authors"),
                                  ("PREPASS", "authors"), ("CONDUCTOR", "conductor")):
                if code.startswith(prefix):
                    return group
            return "other"

        def old_words(seat_role, agent, title):
            for text in (str(seat_role or "").lower(), f"{agent or ''} {title or ''}".lower()):
                if not text.strip():
                    continue
                if "conductor" in text:
                    return "conductor"
                if any(word in text for word in ("audit", "adjudicat", "recheck", "strictness", "verdict")):
                    return "auditors"
                if any(word in text for word in ("prompt author", "pre-pass", "prepass")):
                    return "authors"
                if any(word in text for word in ("implement", "repair", "quick worker")):
                    return "doing"
                return "other"
            return "other"
        rows = _ledger_sessions(handle)   # (id, row_code, seat_role, agent, title)
        old = {r[0]: prefix_group(r[1]) if str(r[1] or "").strip() else old_words(*r[2:]) for r in rows}
        new = {r[0]: oc_posture.role_group(*r[1:]) for r in rows}
        differ = sorted(sid for sid in old if old[sid] != new[sid])
        read = {r[0]: (role_reading(r[1], r[2], agent=r[3], title=r[4]), r[2]) for r in rows if r[0] in differ}
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": not differ,
                "sessions": len(rows), "only_old": [f"{sid} {old[sid]}" for sid in differ],
                "only_meta": [f"{sid} {new[sid]} (" + (f"derived {read[sid][0][0]} from {read[sid][1]!r}"
                                                         if read[sid][0][1] else f"row {read[sid][0][0]}") + ")"
                              for sid in differ]}
    elif reader == "blocks":
        return _blocks_compare(handle)
    elif reader == "bysocket":
        # telemetry's sessions on a socket (§5 "sessions on a socket"): Inventory.by_socket's own rule before M1a (a
        # session whose stamped socket, or whose host record's socket, is the handle's exact text) beside what it reads
        # now (Meta's socket(s).sessions through oc_meta.on_sockets, each read by id), over every socket of the program's
        # legs as Meta knows them
        import oc_telemetry
        from engine.meta.rules import program_handle
        p = program_handle(handle) or handle
        sockets = {leg["socket"] for line in meta.program(p).lines for leg in line["legs"] if leg.get("socket")}
        inv = oc_telemetry.Inventory()
        inv.meta = meta
        try:
            old = {s["sid"] for s in inv._oc("where instr(metadata, '\"socket\"') > 0", []) if s["socket"] in sockets}
            old |= {sid for sid, r in inv.host.items() if r.get("socket") in sockets}
            new = {s["sid"] for s in inv.by_socket(sockets)} if sockets else set()
        finally:
            if inv.con is not None:
                inv.con.close()
        old, new = sorted(old), sorted(new)
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old)),
                "sockets": len(sockets), **({"unread": sorted(inv.unread)} if inv.unread else {})}
    elif reader in ("nowkind", "findkind"):
        # quick or full ([ap:72T3YU]: oc_common.quick_policy the one authority). nowkind: NOW's, posture's read_view's
        # and oc_view's named program's reader before Leg 6 (_old_kind: the card, a root heading's title words, the
        # sessions' evidence over NOW's window) beside oc_view_now.fill_kinds now (the card's recorded kind, else
        # Meta's index); findkind: the same old rule beside --find's index entry now (oc_view_find.program_index: the
        # card's kind, else UNKNOWN). "truth" triages a difference: the root note's quick_policy read now (nowkind),
        # Meta's index kind where it holds the program (findkind; "not held" when it does not)
        import types
        import oc_view_now
        from engine.meta.rules import program_handle
        p = program_handle(handle) or handle
        core, read = p[4:-1], _kind_read(meta)
        row = read["rows"].get(p)
        card = row.card if row else read["cards"].get(core)
        old = _old_kind(card, read["roots"].get(core), row.entry if row else None)
        if reader == "nowkind":
            import oc_common
            from engine.meta.feeds import WorkflowyRecords
            shown = types.SimpleNamespace(kind="program", handle=p, card=card, program_kind=None)
            oc_view_now.fill_kinds([shown])
            new = shown.program_kind
            root = WorkflowyRecords().root(p)
            truth = ("quick" if oc_common.quick_policy(root.get("note") or "") else "full") if root else "unread"
        else:
            new = (read["find"].get(core) or {}).get("kind")
            truth = read["held"].get(p, "not held")
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new, "truth": truth}
    elif reader == "workersocket":
        # the boom's worker socket: oc_view_reports.socket_of_worker before Leg 6 (_old_socket: the stamp's socket, else
        # one read from the worker's first prompt) beside Meta's session(s).socket ([ap:72T3YU]: compare first against
        # it), over the program's workers as the boom selects them (ViewEntries' workers over every session both backends
        # hold); a difference is marked by its kind (found only in a prompt; a stamp naming its socket by a node's UUID or
        # 8-hex prefix, which Meta's index does not keep); "reader" is what the boom reads now (rules.session_socket over
        # the same session and prompt), reader_equal its equality with the old reader
        import oc_view_reports
        from engine.meta.rules import metadata, program_handle, session_socket
        p = program_handle(handle) or handle
        inventory = _workers_read()
        entry = next((e for e in inventory.groups.values() if e.key == ("program", p)), None)
        workers = inventory.workers(entry) if entry else []
        old, new, now, why = {}, {}, {}, {}
        for w in workers:
            sid, stamped = w["id"], program_handle(metadata(w).get("socket"))
            try:
                prompt = None if stamped else oc_view_reports.first_prompt(w, oc_view_reports.report_messages(sid))
            except Exception as error:  # noqa: BLE001 — its prompt unread: said, never read as none
                old[sid] = now[sid] = f"unread: {type(error).__name__}"
            if sid not in old:
                old[sid], now[sid] = _old_socket(w, prompt), session_socket(w, prompt)[0]
                why[sid] = ("its prompt only" if old[sid] and not stamped else
                            "stamped by a UUID or 8-hex" if stamped and not stamped.startswith("[ap:") else "")
            try:
                new[sid] = meta.session(sid).socket
            except Exception as error:  # noqa: BLE001
                new[sid] = f"unread: {type(error).__name__}"
        differ = sorted(s for s in old if old[s] != new[s])
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": not differ,
                "only_old": [f"{s} {old[s]}" + (f" ({why[s]})" if why.get(s) else "") for s in differ],
                "only_meta": [f"{s} {new[s]}" for s in differ], "workers": len(workers),
                "reader_equal": old == now}
    elif reader == "doorbells":
        # the doorbell listing's program sessions (M9, Claude records): the host's own program column before M1a
        # (asked_rows by program) beside oc_doorbells.related_records now (Meta's members, asked of the host by id)
        import oc_claude
        import oc_doorbells
        from engine.meta.rules import program_handle
        from oc_claude_view import asked_rows, observer_call
        call = observer_call(oc_claude.connect(require_seats=False, wait=False))
        p = program_handle(handle) or handle
        old = sorted({r.get("execution_id") for r in asked_rows(call, "program", [p[4:-1]])})
        new = sorted({r.get("execution_id") for r in oc_doorbells.related_records(call, [], programs=[p], meta=meta)})
        return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new,
                "only_old": sorted(set(old) - set(new)), "only_meta": sorted(set(new) - set(old))}
    elif reader == "seal":
        return _seal_compare(meta, handle)
    else:
        raise ValueError(f"no reader {reader!r} to compare (one of {', '.join(COMPARE)})")
    return {"reader": reader, "handle": handle, "old": old, "meta": new, "equal": old == new}


# ------------------------------------------------------------------ the history fill

BACKFILL_PASSES = 10_000     # passes one backfill runs at most (the live list drains in a few: a guard, never a budget)


def _history(floor) -> str:
    """The index's OpenCode history record (``HISTORY``'s floor, ms) in words."""
    try:
        n = float(floor) if floor not in (None, "") else None
    except (TypeError, ValueError):
        n = None
    return ("history whole from the beginning" if n == 0 else f"history whole since {_at(n / 1000)}" if n else
            "history not known whole")


# @beacon[
#   id=oc-meta@backfill,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=oc.sh meta backfill (spec VXED27 §6): the index's OpenCode history filled now, beside the running keeper and without waiting on it: Meta.backfill pass after pass (the keeper's own page budget each; one meta transaction a pass of the sessions the index lacks, HISTORY and the drain's token) until drained, the floor printed as it goes; --dry-run reads to the end and says what it would add, writing nothing. Exit 0 drained, 3 OpenCode unreadable, 1 refused or stopped.,
# ]
def backfill(meta, *, dry_run: bool = False, pages: int | None = None, as_json: bool = False) -> int:
    """Drain the OpenCode history now (``Meta.backfill`` until drained). Its sessions are tracked as the keeper's own
    Meta tracks them (the Switchboard's live watches); a dry run reads the whole drain in one pass and writes nothing."""
    from engine.meta import feeds
    if not dry_run:
        from engine.switchboard import watches
        meta.watched = lambda: {w["target"] for w in watches.live(meta.store) if w.get("target")}
    budget = 10 ** 6 if dry_run else (pages or feeds.OPENCODE_BACKFILL_PAGES)
    total = passes = 0
    said: dict = {}
    while passes < BACKFILL_PASSES:
        said = meta.backfill(pages=budget, write=not dry_run)
        passes += 1
        added = said["indexed"] if dry_run else said["wrote"]
        total += added
        print(json.dumps(said, default=str) if as_json else
              f"pass {passes}: read {said['read']}, {'would index' if dry_run else 'indexed'} {added} · "
              f"{_history(said['history'])}" + "".join(f"\n  ⚠️ {e}" for e in said["errors"]), flush=True)
        if dry_run or said["drained"] or said["errors"] or not said["read"]:
            break
    if not as_json:
        print(f"{'Would index' if dry_run else 'Indexed'} {total} OpenCode session(s) in {passes} pass(es): "
              f"{_history(said.get('history'))}" + ("" if said.get("drained") else " (not drained)"))
    if said.get("failed"):
        return 3
    return 0 if said.get("drained") and not said.get("errors") else 1


# ------------------------------------------------------------------ the command

# @beacon[
#   id=oc-meta@kindless,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=List accepted program births with no kind or derivative source from the existing journal, grouped by caller; optional since is an epoch or ISO time. Recover the recorded landing ancestry from local records and indexed roots only; never write the store or Workflowy.,
# ]
def kindless(meta, since=None) -> dict:
    """Warn-mode evidence from the journal, not a count inferred from stored kinds."""
    from engine.meta import index, kinds
    from engine.meta.records import _epoch, read_snapshot
    floor = _epoch(since)
    if since is not None and floor is None:
        raise ValueError("--since must be an epoch or ISO time")
    nodes, errors = {}, []
    try:
        _, rows = (getattr(meta, "snapshot", None) or read_snapshot)()
        nodes = {row["id"]: row for row in rows}
    except (OSError, ValueError) as error:
        errors.append(f"ancestry snapshot: {error}")
    if index.present(meta.store):
        for row in index.programs(meta.store):
            nodes.setdefault(row["root_id"], {"name": f"{row['handle']} #prog-root"})
    lines, _ = meta.feeds["journal"].read(None)
    groups = {}
    for _, line in lines:
        if not isinstance(line, dict) or line.get("outcome") != "accepted":
            continue
        moment = _epoch(line.get("t"))
        if floor is not None and (moment is None or moment < floor):
            continue
        ancestry = line.get("parent_ancestors") if "parent_ancestors" in line else line.get("ancestors")
        chain = [nodes[uid] for uid in reversed(ancestry or []) if uid in nodes]
        program = kinds.classify({}, chain)["program"]
        if program is None or not isinstance(line.get("births"), list):
            continue
        for birth in line["births"]:
            if not isinstance(birth, dict) or birth.get("record_kind") is not None or birth.get("derived_from"):
                continue
            caller = line.get("caller")
            key = json.dumps(caller, ensure_ascii=False, sort_keys=True)
            group = groups.setdefault(key, {"caller": caller, "births": []})
            group["births"].append({"time": line.get("t"), "program": program, "seam": line.get("seam"), **birth})
    return {"since": since, "creators": list(groups.values()),
            "count": sum(len(g["births"]) for g in groups.values()), "errors": errors}

# @beacon[
#   id=oc-meta@main,
#   slice_labels=opc-engine,opc-record-kinds,
#   kind=ast,
#   comment=Route the Meta CLI's overview, session, socket, program, changes, rebuild, backfill, export and comparison questions. Kind and kinds read stored record classifications, retype records an intentional kind change, backfill-kinds types absent records, and kindless audits journal births by creator; these are not socket landing queries. Every verb supports JSON, and reads or dry runs open the store read-only.,
# ]
def main(argv=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="oc.sh meta", description=__doc__.split("\n\n")[0])
    parser.add_argument("--json", action="store_true")
    verbs = parser.add_subparsers(dest="verb")
    verbs.add_parser("me").add_argument("--json", action="store_true")
    s = verbs.add_parser("session")
    s.add_argument("id")
    s.add_argument("--fresh", action="store_true")
    s.add_argument("--json", action="store_true")
    p = verbs.add_parser("program")
    p.add_argument("handle")
    for flag in ("--now", "--shape", "--svg", "--mermaid", "--fresh", "--json"):
        p.add_argument(flag, action="store_true")
    k = verbs.add_parser("socket")
    k.add_argument("handle")
    k.add_argument("--json", action="store_true")
    c = verbs.add_parser("changes")
    c.add_argument("--since", type=int, default=0)
    c.add_argument("--json", action="store_true")
    r = verbs.add_parser("rebuild")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument("--json", action="store_true")
    b = verbs.add_parser("backfill")
    b.add_argument("--dry-run", action="store_true")
    b.add_argument("--pages", type=int, default=None, help="older pages a pass (default: the keeper's own budget)")
    b.add_argument("--json", action="store_true")
    rk = verbs.add_parser("kind", help="one stored record kind")
    rk.add_argument("ap")
    rk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    rks = verbs.add_parser("kinds", help="stored record kinds, optionally unknowns only")
    rks.add_argument("program", nargs="?")
    rks.add_argument("--unknown", action="store_true")
    rks.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    kl = verbs.add_parser("kindless", help="journal births missing a kind, grouped by creator")
    kl.add_argument("--since", help="epoch seconds or ISO time")
    kl.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    rt = verbs.add_parser("retype", help="intentionally type or retype a record, with history")
    rt.add_argument("ap")
    rt.add_argument("kind")
    from oc_common import prose_flag
    prose_flag(rt, "--by", required=True, help="who is recording the retype")
    prose_flag(rt, "--why", required=True, help="why the kind is changing")
    rt.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    bk = verbs.add_parser("backfill-kinds", help="type absent records from the nodes cache and archives")
    bk.add_argument("--snapshot", help="read this snapshot instead of the daemon's manifest-named one")
    bk.add_argument("--archives", help="read this archives directory instead of the Library's Workflowy folder")
    bk.add_argument("--dry-run", action="store_true")
    bk.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    e = verbs.add_parser("export")
    e.add_argument("handle")
    e.add_argument("--library", help="write under this folder instead of the Library's engine/programs (a check)")
    e.add_argument("--json", action="store_true")
    m = verbs.add_parser("compare")
    m.add_argument("reader", choices=COMPARE)
    m.add_argument("handle", nargs="+", help="one or more handles, each compared on its own")
    m.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    from engine.meta import NoSuchProgram, NoSuchSession, NoSuchSocket, as_json, index
    verb = args.verb or "overview"
    try:
        if verb == "kindless":
            value = kindless(open_meta(), args.since)
            print(json.dumps(value, ensure_ascii=False) if args.json else
                  f"Kindless births: {value['count']}\n" + "\n".join(
                      f"{json.dumps(group['caller'], ensure_ascii=False)}: {len(group['births'])}"
                      for group in value["creators"]) + "\n".join(f"\n! {e}" for e in value["errors"]))
            return 3 if value["errors"] else 0
        if verb in ("kind", "kinds", "retype", "backfill-kinds"):
            from engine.meta import records as record_store
            from engine.store import StoreError
            import sqlite3
            try:
                meta = open_meta(write=verb == "retype" or verb == "backfill-kinds" and not args.dry_run)
                if verb == "kind":
                    value = record_store.record(meta.store, args.ap)
                elif verb == "kinds":
                    value = (record_store.unknown(meta.store, args.program) if args.unknown else
                             record_store.records(meta.store, args.program))
                elif verb == "retype":
                    value = record_store.retype(meta.store, args.ap, args.kind, args.by, args.why)
                else:
                    value = record_store.backfill_kinds(meta.store, snapshot=args.snapshot,
                                                        archives=args.archives if args.archives is not None else True,
                                                        dry_run=args.dry_run)
                if args.json:
                    print(json.dumps(value, ensure_ascii=False))
                elif verb == "backfill-kinds":
                    print(json.dumps(value, ensure_ascii=False, indent=2))
                else:
                    for row in value if isinstance(value, list) else [value] if value else []:
                        print(f"{row['ap']}: {row['kind']} · {row['family']} · program {row['program'] or 'none'} · "
                              f"source {row['source']} · rule {row['rule'] or 'none'} · carriers {row['carriers']}")
                    if value is None:
                        print(f"{args.ap}: no stored kind; retain the Workflowy reading")
                return (4 if verb == "kind" and value is None else
                        3 if verb == "backfill-kinds" and value.get("errors") else 0)
            except (StoreError, sqlite3.Error, OSError, ValueError) as error:
                print(json.dumps({"error": str(error)}) if args.json else f"oc.sh meta: {error}",
                      file=sys.stdout if args.json else sys.stderr)
                return 1
        if verb == "rebuild":
            meta = open_meta(write=not args.dry_run)
            counts = {t: (meta.store.read(f"SELECT COUNT(*) AS n FROM {t}")[0]["n"] if index.present(meta.store)
                          else 0) for t in index.TABLES}
            if not args.dry_run:
                index.drop(meta.store)
            said = {"emptied" if not args.dry_run else "would empty": counts}
            print(json.dumps(said) if args.json else ("Would empty " if args.dry_run else "Emptied ")
                  + ", ".join(f"{t} ({n})" for t, n in counts.items()) + ": the keeper's next pass rebuilds them")
            return 0
        if verb == "backfill":
            return backfill(open_meta(write=not args.dry_run), dry_run=args.dry_run, pages=args.pages,
                            as_json=args.json)
        meta = open_meta()
        if verb == "export":
            from engine.meta import export
            import time
            if args.library:
                meta.library = args.library
            written = export.export_program(meta, args.handle, now=time.time(), force=True)
            where = export.folder(meta, args.handle)
            print(json.dumps({"lines": written, "folder": str(where)}) if args.json else
                  f"{args.handle}: {written} new diary line(s); shape rewritten in {where}")
            return 0
        if verb == "compare":
            differs = 0
            for handle in args.handle:
                try:
                    row = compare(meta, args.reader, handle)
                except Exception as error:  # noqa: BLE001 — one handle unreadable: said, and the rest still compared
                    row = {"reader": args.reader, "handle": handle, "old": None, "meta": None, "equal": False,
                           "error": f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"}
                differs += 0 if row["equal"] else 1
                said = (f"\n  only old  {row['only_old']}\n  only meta {row['only_meta']}" if "only_old" in row
                        else f"\n  old  {row['old']}\n  meta {row['meta']}")
                if "truth" in row:
                    said += f"\n  truth {row['truth']}"
                if "reader_equal" in row:
                    said += f"\n  the reader now: {'equal' if row['reader_equal'] else 'DIFFERS'} to the old one"
                if "index_equal" in row:
                    said += (f"\n  index {'equal' if row['index_equal'] else 'DIFFERS'}: only index {row['only_index']}"
                             f" · not in index {row['not_in_index']}")
                if "verdict" in row:
                    said += (f"\n  live {len(row['old'])} old · {len(row['meta'])} meta · verdict old "
                             f"{row['verdict']['old']} · meta {row['verdict']['meta']} · busy old {row['busy']['old']} "
                             f"· meta {row['busy']['meta']} · ended {row['ended']} · {row['coverage']}")
                print(json.dumps(row, default=str) if args.json else
                      f"{row['reader']} {row['handle']}: {'equal' if row['equal'] else 'DIFFERS'}"
                      + (f" ({row['error']})" if row.get("error") else "") + said, flush=True)
            if len(args.handle) > 1 and not args.json:
                print(f"{len(args.handle) - differs} of {len(args.handle)} equal")
            return 0
        if verb == "changes":
            v = meta.changes(args.since)
            if args.json:
                print(json.dumps(as_json(v), default=str))
            else:
                for ev in v.events:
                    print(f"{ev.id} {_at(ev.at)} {ev.kind} {ev.program or '—'} {ev.session or ''} {ev.subject or ''}")
                print(f"cursor {v.cursor}" + (" · RESET: re-read the overview" if v.reset else ""))
            return 0
        if verb in ("me", "session"):
            v = meta.session(None if verb == "me" else args.id, fresh=bool(getattr(args, "fresh", False)))
            print(json.dumps(as_json(v), default=str) if args.json else show_session(v))
            return 3 if _silent(v, v.backend) else 0
        if verb == "socket":
            v = meta.socket(args.handle)
            print(json.dumps(as_json(v), default=str) if args.json else show_socket(v))
            return 3 if _silent(v) else 0
        if verb == "program":
            v = meta.program(args.handle, shape=args.shape or args.svg or args.mermaid, fresh=args.fresh)
            if args.svg or args.mermaid:
                from engine.meta import render
                print(render.svg(v.shape) if args.svg else render.mermaid(v.shape))
            else:
                print(json.dumps(as_json(v), default=str) if args.json else show_program(v, now=args.now))
            return 3 if _silent(v) else 0
        v = meta.overview()
        print(json.dumps(as_json(v), default=str) if args.json else show_overview(v))
        return 3 if _silent(v) else 0
    except (NoSuchProgram, NoSuchSession, NoSuchSocket) as error:
        print(f"oc.sh meta: {error}", file=sys.stderr)
        return 4


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    sys.exit(main())
