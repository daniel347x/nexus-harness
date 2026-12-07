#!/usr/bin/env python3
"""seat_turn.py — one deep cross-backend lifecycle module for Claude, OpenCode, and Antigravity/Neon (P22 [ap:GKMXW8]).

    turn_end(session_id, *, host=None, record=None, receipt=None) -> TurnEnd
    read_state(handle, *, host=None) -> tuple[str, str, TurnEnd]
    state_dict(session_id, backend, turn) -> dict
    format_state_line(session_id, backend, turn) -> str
    card(session, *, fresh_if_stale=True) -> dict          # P3 W1.1: stored card/1, inert until W1.2 and W1.3
    changes(cursor, *, ids=None, hold_s=25.0) -> dict
    follow(session, *, deadline) -> Iterator[dict]
    hold(session, cls, ref, expiry=None) -> dict            # P3 [ap:Y1I5DT] §4.1: the owner's verbs (seams 5, 6)
    release(session, ref, decider) -> dict
    close(session, decider, *, force=False, binding=None) -> dict

The three routers answer ``{"ok": True, "session", "verb", "answer"}`` or the typed refusal ``{"ok": False, "session",
"verb", "code", "why"}``; ``not_advertised`` (the host's lists do not name ``hold`` yet) changes nothing and has no
fallback to the old close.

``TurnEnd`` (frozen): ``phase`` · ``error`` · ``reasons`` · ``evidence`` · ``owner`` · ``resumable`` ·
``delivery_attention`` · ``live`` (property).

- ``phase``: ``starting`` · ``running`` · ``waiting`` (own turn ended idle on background work/shells/wakes/watches) ·
  ``recovering`` (Claude: host sending one ``continue``) · ``done`` · ``attention`` · ``gone`` · ``unknown``.
- ``live``: ``True`` for ``LIVE_PHASES`` (``starting``, ``running``, ``waiting``, ``recovering``), ``False`` for
  settled phases (``done``, ``attention``, ``gone``), ``None`` for ``unknown``.
- ``owner``: typed host owner (``host`` · ``draining`` · ``owned`` · ``gone`` · ``unknown``) or ``None`` for OpenCode /
  absent / unreachable records.
- ``resumable``: ``True`` iff the process exited (``owner == "gone"``) yet a follow-up transparently resumes it.
- ``delivery_attention``: ``True`` iff ``phase in LIVE_PHASES`` and Antigravity has a current-turn required delivery in
  ``("incomplete", "unknown", "compacted")``.
- ``error``: ``None`` or ``{"category": str, "text": str}`` uniformly across all three backends and ``seat-state/1``.
- ``reasons``: lines in plain words.
- ``evidence``: backend-specific evidence held for callers so nothing is read twice (OpenCode ``session``, ``messages``,
  ``idle``; Claude ``record``, ``receipt``, ``recovery``, ``result``, ``busy_kinds``; Antigravity ``record``, ``receipt``).

Three private adapters stand behind ``turn_end``: ``oc_agy._turn_end`` (Antigravity/Neon), ``oc_claude._turn_end``
(Claude Code: ``_seat_phase_typed``, ``_read_turn``, ``_last_result``, ``_wake_result``, ``_turn_error``), and
``oc_seat._turn_end`` (OpenCode: ``wait_phase``, ``_turn_error``). ``turn_end`` never raises for an unreachable backend
(returns ``TurnEnd("unknown", ...)``).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import asyncio
import copy
import queue
import re
import threading
import time
from typing import Iterator

PHASES = ("starting", "running", "waiting", "recovering", "done", "attention", "gone", "unknown")
LIVE_PHASES = frozenset({"starting", "running", "waiting", "recovering"})
BLOCKING_PHASES = frozenset({"starting", "running", "waiting", "recovering", "unknown"})

PHASE_ICONS = {
    "starting": "🛫",
    "running": "⚙️",
    "waiting": "⏳",
    "recovering": "⏸️",
    "done": "✅",
    "attention": "⚠️",
    "gone": "🪦",
    "unknown": "❓",
}


class HandleError(ValueError):
    """Typed handle validation/ambiguity error (never matched on English prose)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code       # "invalid_handle" | "ambiguous_handle"
        self.message = message


# @beacon[
#   id=seat-turn@TurnEnd,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Frozen cross-backend lifecycle verdict carrying phase, ownership, resumability, delivery attention, errors, reasons and source evidence; live is derived from LIVE_PHASES and remains unknown when phase is unknown.,
# ]
@dataclass(frozen=True)
class TurnEnd:
    """How a session's newest turn ended (or that it has not): see the module's docstring."""
    phase: str
    error: dict | None = field(default=None, hash=False)
    reasons: tuple[str, ...] = ()
    evidence: dict = field(default_factory=dict, hash=False, compare=False)
    owner: str | None = None
    resumable: bool = False
    delivery_attention: bool = False

    @property
    def live(self) -> bool | None:
        if self.phase == "unknown":
            return None
        return self.phase in LIVE_PHASES


# @beacon[
#   id=seat-turn@turn_end,
#   slice_labels=opc-engine,opc-claude-seats,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=One lifecycle observation for CLI state and info, fresh Meta reads, standing holders, return lanes and preflight; routes agy- and cc- to their host adapters and other ids to OpenCode. Callers own cadence and supplied host records avoid rereads; incompatible explicit OpenCode evidence raises TypeError.,
# ]
def turn_end(session_id: str, *, host=None, record: dict | None = None, receipt: dict | None = None) -> TurnEnd:
    """How ``session_id``'s newest turn ended (see the module's docstring for the shape and what may be passed)."""
    import oc_backend
    if oc_backend.is_agy_handle(session_id):
        import oc_agy
        return oc_agy._turn_end(session_id, host=host, record=record, receipt=receipt)
    if oc_backend.is_claude_handle(session_id):
        import oc_claude
        return oc_claude._turn_end(session_id, host=host, record=record, receipt=receipt)
    if host is not None or record is not None or receipt is not None:
        raise TypeError(f"turn_end({session_id!r}): host, record and receipt are a Claude session's (cc-…); an "
                        "OpenCode turn end is read from its server")
    import oc_seat
    return oc_seat._turn_end(session_id)


# @beacon[
#   id=seat-turn@read_state,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Resolve backend handles into canonical identity and one TurnEnd without prose matching or an OpenCode session-list fetch; malformed or ambiguous handles raise HandleError while unavailable backend observations remain unknown.,
# ]
def read_state(handle: str, *, host=None) -> tuple[str, str, TurnEnd]:
    """Resolve ``handle`` across all three backends without word-matching prose or OpenCode full-list fetches.

    Returns ``(canonical_id, backend, turn)`` or raises :class:`HandleError` ONLY for malformed/ambiguous handles.
    """
    import oc_backend
    from claude_headless.errors import EXECUTION_NOT_FOUND

    h = str(handle or "").strip().strip("`'\"")
    if not h or any(ch.isspace() for ch in h):
        raise HandleError("invalid_handle", f"❌ invalid session handle {handle!r}")

    low = h.lower()
    if low.startswith("agy-"):
        import oc_agy
        if eid := oc_agy.exact_id(h):
            return eid, "antigravity", turn_end(eid, host=host)
        flat = low[4:].replace("-", "")
        if not re.fullmatch(r"[0-9a-f]{8,}", flat):
            raise HandleError(
                "invalid_handle",
                f"❌ {handle!r}: use an exact agy- host id or agy- plus at least 8 hex characters",
            )
        try:
            conn = host or oc_agy.connect(wait=False)
            eid = oc_agy.resolve_id(h, conn)
        except oc_backend.SeatError as e:
            if e.code in ("invalid_handle", "ambiguous_handle"):
                raise HandleError(e.code, str(e)) from None
            if e.code == EXECUTION_NOT_FOUND and not e.lost:
                return h, "antigravity", TurnEnd("gone", reasons=(str(e),))
            return h, "antigravity", TurnEnd("unknown", reasons=(str(e),))
        except OSError as e:
            return h, "antigravity", TurnEnd("unknown", reasons=(str(e),))
        return eid, "antigravity", turn_end(eid, host=conn)

    if low.startswith("cc-") or oc_backend._CANONICAL.fullmatch(low):
        body = low[3:] if low.startswith("cc-") else low
        if oc_backend._CANONICAL.fullmatch(body):
            eid = "cc-" + body
            return eid, "claude", turn_end(eid, host=host)
        flat = body.replace("-", "")
        if not re.fullmatch(r"[0-9a-f]{8,}", flat):
            raise HandleError(
                "invalid_handle",
                f"❌ {handle!r}: give the exact cc-… id, or cc- plus at least 8 hex characters of it",
            )
        try:
            conn = host or oc_backend.connect(require_seats=False, wait=False)
            eid = oc_backend.resolve_claude_id(h, conn, wait=False)
        except oc_backend.SeatError as e:
            if e.code in ("invalid_handle", "ambiguous_handle"):
                raise HandleError(e.code, str(e)) from None
            if e.code == EXECUTION_NOT_FOUND and not e.lost:
                return h, "claude", TurnEnd("gone", reasons=(str(e),))
            return h, "claude", TurnEnd("unknown", reasons=(str(e),))
        except OSError as e:
            return h, "claude", TurnEnd("unknown", reasons=(str(e),))
        return eid, "claude", turn_end(eid, host=conn)

    return h, "opencode", turn_end(h)


def state_dict(session_id: str, backend: str, turn: TurnEnd) -> dict:
    """Build the canonical ``seat-state/1`` JSON dict (exact 10 keys)."""
    err = None
    if isinstance(turn.error, dict):
        err = {
            "category": str(turn.error.get("category") or "unknown"),
            "text": str(turn.error.get("text") or turn.error.get("message") or ""),
        }
    return {
        "schema": "seat-state/1",
        "session": session_id,
        "backend": backend,
        "phase": turn.phase,
        "live": turn.live,
        "owner": turn.owner,
        "resumable": bool(turn.resumable),
        "delivery_attention": bool(turn.delivery_attention),
        "error": err,
        "reasons": list(turn.reasons),
    }


def format_state_line(session_id: str, backend: str, turn: TurnEnd) -> str:
    """Canonical Line 1 verdict headline shared by ``oc.sh seat state`` and ``oc.sh seat info``."""
    icon = PHASE_ICONS.get(turn.phase, "❓")
    status = "live" if turn.live is True else ("settled" if turn.live is False else "unknown")
    where = f"{backend} (owner={turn.owner})" if turn.owner else backend
    parts = [f"{icon} {session_id}", turn.phase, status, where]
    if turn.resumable:
        parts.append("resumable")
    if turn.delivery_attention:
        parts.append("delivery_attention")
    return " · ".join(parts)


# ------------------------------------------------------------------ stored reads (P3 W1.1, seams 1 and 2)

HOLD_S_MAX = 25.0
ENGINE_VERSION_CHECK_S = 0.5
_STORES = ("claude", "antigravity", "engine")
_fresh_cards: dict = {}
_fresh_lock = threading.Lock()


def _store_of(session: str) -> str:
    backend = _backend_of(session)
    return "engine" if backend == "opencode" else backend


def _host_client():
    """Raw Reader transport: numeric Catalog ``wait`` is a parameter, never a connect policy."""
    from claude_headless.client import Client
    from oc_backend import host_socket
    return Client(host_socket())


def _unknown(session: str, code: str) -> dict:
    import session_card
    store = _store_of(session)
    runtime, kind = {"claude": ("claude", "host_claude"), "antigravity": ("neon", "host_neon"),
                     "engine": ("opencode", "engine")}[store]
    return session_card.unknown_card(id=session, runtime=runtime, store={"kind": kind}, codes=[code])


def _writer(card: dict, writer: dict | None) -> dict:
    """Overlay only read-path age and currency; the stall bounds belong to session_card."""
    import session_card
    result = copy.deepcopy(card)
    supplied = writer or {}
    age = supplied.get("tick_age_ms")
    kind = (result.get("store") or {}).get("kind")
    result["writer"] = {**(result.get("writer") or {}), **supplied,
                        "tick_age_ms": age,
                        "stalled": bool(supplied.get("stalled") or age is None
                                        or age > session_card.WRITER_STALL_MS[kind])}
    return result


def _host_card(name: str, row: dict, envelope: dict) -> dict:
    import session_card
    if name == "claude":
        projected = session_card.from_claude_row(row, store_identity=envelope.get("store"))
    else:
        projected = session_card.from_neon_body(
            row, version=row.get("version", envelope.get("version")),
            card_version=row.get("card_version", envelope.get("card_version")),
            card_pending=row.get("card_pending", envelope.get("card_pending", False)),
            store_identity=envelope.get("store"))
    return _writer(projected, row.get("writer") or envelope.get("writer"))


def _engine_writer(store) -> dict:
    from engine.meta import index
    import session_card
    at = (index.cursors(store).get("opencode") or {}).get("at")
    age = max(0, (time.time() - at) * 1000) if isinstance(at, (int, float)) else None
    return {"tick_age_ms": age, "stalled": age is None or age > session_card.WRITER_STALL_MS["engine"]}


def _history_prune(session: str) -> dict | None:
    """History's existing completed-deletion fact, read-only; no native database is opened."""
    import sqlite3
    from pathlib import Path
    import oc_history_settings
    import session_card
    path = Path(oc_history_settings.load().archive_path).expanduser().resolve()
    if not path.exists():
        return None
    try:
        with sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True) as db:
            row = db.execute("SELECT pruned_at FROM sessions WHERE backend='opencode' AND id=? "
                             "AND pruned_at IS NOT NULL", (session,)).fetchone()
        return ({"at": row[0] / 1000, "decider": session_card.decider("history", "pruned:" + session)}
                if row else None)
    except sqlite3.Error:
        return None


def _fresh_opencode(session: str) -> dict:
    """The writer's own fresh-card seam (E2.1); never remap a phase or write the index."""
    from engine.meta.feeds import ServerOpenCode
    import session_card
    try:
        built = ServerOpenCode().card(session)
        if built is None:
            return _unknown(session, "observation_unavailable")
    except Exception as error:
        if getattr(error, "status", None) != 404:
            return _unknown(session, "observation_unavailable")
        built = session_card.card(id=session, runtime="opencode", process={"state": "none"},
                                  store={"kind": "engine"},
                                  forgotten={"at": time.time(), "decider": session_card.decider("unknown")})
    if built.get("forgotten"):
        built = {**built, "forgotten": _history_prune(session) or built["forgotten"]}
    return built


# @beacon[
#   id=seat-turn@card,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=Read one stored card/1 through the Reader or the read-only engine index and overlay writer age; only stale or unindexed OpenCode gets the writer's own fresh observation, shared within the process for session_card's bound and never persisted. Claude and Neon never observe on a read.,
# ]
def card(session: str, *, fresh_if_stale: bool = True) -> dict:
    """Current card/1, with no private keys; transports never decide lifecycle facts."""
    session = _execution_id(session)
    name = _store_of(session)
    try:
        if name != "engine":
            client = _host_client()
            answer = (client.call("session", id=session, fields="card") if name == "claude" else
                      client.call("antigravity", operation="card", execution_id=session))
            if answer is None or (name == "claude" and answer.get("row") is None):
                import session_card
                gone = _unknown(session, "not_found")
                gone["forgotten"] = {"at": None, "decider": session_card.decider("unknown")}
                return gone
            row = answer.get("row") if name == "claude" else answer.get("card")
            return _host_card(name, row or {"execution_id": session}, answer)
        from engine.store import Store
        from engine.meta import index
        import session_card
        row, identity, age = None, None, None
        try:
            with Store.reader() as store:
                row = index.session(store, session)
                identity = (index.cursors(store).get(index.IDENTITY) or {}).get("cursor")
                age = _engine_writer(store)
        except (OSError, RuntimeError):
            pass
        except Exception as error:
            from engine.store import StoreError
            if not isinstance(error, StoreError):
                raise
        stored = _writer(session_card.from_meta_row(row or {"id": session}, index_identity=identity), age)
        if row is not None and not stored["writer"]["stalled"]:
            return stored
        if not fresh_if_stale:
            return stored
        bound = session_card.WRITER_STALL_MS["engine"] / 1000
        with _fresh_lock:
            now = time.monotonic()
            for key in list(_fresh_cards):
                if now - _fresh_cards[key][0] >= bound:
                    del _fresh_cards[key]
            if session not in _fresh_cards:
                _fresh_cards[session] = (now, copy.deepcopy(_fresh_opencode(session)))
            observed, cached = _fresh_cards[session]
            built = copy.deepcopy(cached)
        built["version"] = (row or {}).get("version") or 0
        built["store"] = {"kind": "engine", "identity": identity}
        if row is None:
            built["unknown"] = list(dict.fromkeys([*built.get("unknown", []), "not_indexed"]))
        return _writer(built, {"tick_age_ms": max(0, (time.monotonic() - observed) * 1000)})
    except Exception:
        return _unknown(session, "read_unavailable")


def _host_params(name, since, ids, hold_s):
    params = {"since": since, "limit": 500 if name == "claude" else 200}
    if ids is not None:
        params["ids"] = ids
    if name == "claude":
        return "changes", {**params, "fields": "card", "wait": hold_s}
    return "antigravity", {**params, "operation": "changes", "hold_ms": int(hold_s * 1000)}


def _host_page_steps(name, cursor, ids, hold_s):
    """One selector's page and reset state machine, shared by both socket transports."""
    before = cursor or {}
    since, identity, reset = int(before.get("version") or 0), before.get("store"), False
    cards, writer = [], {}
    while True:
        method, params = _host_params(name, since, ids, hold_s if not cards else 0)
        answer = yield method, params
        current = answer.get("store")
        if identity is not None and identity != current:
            since, identity, reset, cards, hold_s = 0, current, True, [], 0
            continue
        identity = current
        writer = answer.get("writer") or {}
        cards.extend(_host_card(name, row, answer) for row in answer.get("rows") or [])
        since = int(answer.get("version") or 0)
        if not answer.get("has_more"):
            return {"cursor": {"store": identity, "version": since}, "cards": cards,
                    "reset": reset, "writer": writer}
        hold_s = 0


def _host_pages(client, name, cursor, ids, hold_s):
    steps = _host_page_steps(name, cursor, ids, hold_s)
    method, params = next(steps)
    while True:
        answer = client.call(method, **params)
        try:
            method, params = steps.send(answer)
        except StopIteration as done:
            return done.value


async def _split_host_pages(client, name, cursor, chunks, hold_s):
    """Several held selectors on one thread, using the existing async socket transport."""
    async def query(ids, wait):
        steps = _host_page_steps(name, cursor, ids, wait)
        method, params = next(steps)
        while True:
            answer = await client.acall(method, **params)
            try:
                method, params = steps.send(answer)
            except StopIteration as done:
                return done.value
    tasks = {asyncio.create_task(query(ids, hold_s)): ids for ids in chunks}
    answers = []
    try:
        while tasks:
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                tasks.pop(task)
                answers.append(task.result())
            if any(answer["cards"] for answer in answers):
                # Advance a component only through every selector. Cancel its other holds,
                # then read those selectors immediately from the original cursor.
                remaining = list(tasks.values())
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                tasks.clear()
                answers.extend(await asyncio.gather(*(query(ids, 0) for ids in remaining)))
        return answers
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _host_changes(name, cursor, ids, hold_s):
    client = _host_client()
    limit = 500 if name == "claude" else 200
    chunks = [None] if ids is None else [ids[i:i + limit] for i in range(0, len(ids), limit)]
    if len(chunks) == 1:
        return _host_pages(client, name, cursor, chunks[0], hold_s)
    if hold_s == 0:
        answers = [_host_pages(client, name, cursor, chunk, 0) for chunk in chunks]
    else:
        answers = asyncio.run(_split_host_pages(client, name, cursor, chunks, hold_s))
    # Selectors may answer at different heads. The minimum complete-through version
    # cannot skip a change; repeated rows above that floor are filtered by follow.
    answer = min(answers, key=lambda a: a["cursor"]["version"])
    return {**answer, "cards": [c for a in answers for c in a["cards"]],
            "reset": any(a["reset"] for a in answers)}


def _engine_changes(cursor, ids, hold_s, stop):
    from engine.store import Store
    from engine.meta import index
    import session_card
    end = time.monotonic() + hold_s
    with Store.reader() as store:
        version = store.read("PRAGMA data_version")[0][0]
        since, identity = int((cursor or {}).get("version") or 0), (cursor or {}).get("identity")
        cards, reset = [], False
        while True:
            page = index.session_changes(store, since, identity=identity)
            reset = reset or page["reset"]
            since, identity = page["version"], page["identity"]
            age = _engine_writer(store)
            cards.extend(_writer(session_card.from_meta_row(row, index_identity=identity), age)
                         for row in page["rows"] if row.get("backend") == "opencode"
                         and (ids is None or row["id"] in ids))
            if page["has_more"]:
                continue
            if cards or time.monotonic() >= end or stop.is_set():
                return {"cursor": {"identity": identity, "version": since}, "cards": cards,
                        "reset": reset, "writer": age}
            # Autocommit reads only: no SQLite snapshot survives this hold.
            while not stop.is_set() and time.monotonic() < end:
                stop.wait(min(ENGINE_VERSION_CHECK_S, max(0, end - time.monotonic())))
                current = store.read("PRAGMA data_version")[0][0]
                if current != version:
                    version = current
                    break


def _component_changes(name, cursor, ids, hold_s, stop):
    started = time.monotonic()
    try:
        return (_engine_changes(cursor, ids, hold_s, stop) if name == "engine"
                else _host_changes(name, cursor, ids, hold_s))
    except Exception:
        # An unavailable stored feed is unknown, not an empty successful observation.
        # The adapter owns this hold too; follow never grows a timer or a hot retry loop.
        stop.wait(max(0, hold_s - (time.monotonic() - started)))
        return {"cursor": copy.deepcopy(cursor or {}), "cards": [_unknown(sid, "read_unavailable")
                                                                 for sid in ids or ()],
                "reset": False, "writer": {"tick_age_ms": None, "stalled": True}}


# @beacon[
#   id=seat-turn@changes,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=Hold stored card feeds with independent store cursors and resets; one selected store stays on the calling thread and mixed stores hold on at most three threads, returning at the first cards and dropping late cursors. Claude uses numeric wait, Neon hold_ms, and the engine autocommit data_version; larger selectors split within each store's existing limits.,
# ]
def changes(cursor: dict | None, *, ids: list[str] | None = None, hold_s: float = 25.0) -> dict:
    """``{cursor, cards, reset, writers}``; only answering components advance."""
    hold_s = max(0.0, min(float(hold_s), HOLD_S_MAX))
    cursor = copy.deepcopy(cursor or {})
    groups = {name: None for name in _STORES} if ids is None else {}
    for sid in ids or ():
        groups.setdefault(_store_of(sid), []).append(_execution_id(sid))
    result = {"cursor": cursor, "cards": [], "reset": dict.fromkeys(_STORES, False), "writers": {}}
    stop = threading.Event()
    def accept(name, answer):
        result["cursor"][name] = answer["cursor"]
        result["cards"].extend(answer["cards"])
        result["reset"][name] = answer["reset"]
        result["writers"][name] = answer["writer"]
    if len(groups) == 1:
        name = next(iter(groups))
        accept(name, _component_changes(name, cursor.get(name), groups[name], hold_s, stop))
    elif groups:
        completed = queue.Queue()
        def run(name, wanted):
            completed.put((name, _component_changes(name, cursor.get(name), wanted, hold_s, stop)))
        for name, wanted in groups.items():
            threading.Thread(target=run, args=(name, wanted), daemon=True, name=f"card-changes-{name}").start()
        try:
            for _ in groups:
                name, answer = completed.get()
                accept(name, answer)
                if answer["cards"]:
                    break
        finally:
            stop.set()
    return result


# @beacon[
#   id=seat-turn@follow,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=The one version follower: yield the session's initial card before holding, then each new store identity or version until the caller's monotonic deadline. Holds only through changes and never sleeps or yields a heartbeat; verdict and doorbell policy belong to its consumers.,
# ]
def follow(session: str, *, deadline: float) -> Iterator[dict]:
    """Yield now and each new card version; an empty hold is not a new version."""
    session = _execution_id(session)
    initial = card(session)
    yield initial
    name = _store_of(session)
    store = initial.get("store") or {}
    identity_key = "identity" if name == "engine" else "store"
    cursor = {name: {identity_key: store.get("identity"), "version": initial.get("version", 0)}}
    seen = (store.get("identity"), initial.get("version", 0))
    while time.monotonic() < deadline:
        answer = changes(cursor, ids=[session], hold_s=min(HOLD_S_MAX, max(0, deadline - time.monotonic())))
        cursor = answer["cursor"]
        for current in answer["cards"]:
            if current.get("id") != session:
                continue
            token = ((current.get("store") or {}).get("identity"), current.get("version", 0))
            if token[0] != seen[0] or token[1] > seen[1]:
                seen = token
                yield current


# ------------------------------------------------------------------ the owner's verbs (P3 [ap:Y1I5DT] §4.1, E1.6)

HOLD_CLASSES = ("tenure", "base", "stays")   # P2 [ap:DSXMTG] §3.4: an armed watch is never a hold


def _backend_of(session: str) -> str:
    """The id's grammar, as ``turn_end`` routes: ``agy-`` Neon, ``cc-`` or a bare canonical UUID Claude, else OpenCode."""
    import oc_backend
    if oc_backend.is_agy_handle(session):
        return "antigravity"
    if oc_backend.is_claude_handle(session):
        return "claude"
    return "opencode"


def _execution_id(session: str) -> str:
    """A Claude id in the host's ``cc-`` form (a bare canonical UUID gains its prefix); others unchanged."""
    s = session.strip()
    return s if not s or s.startswith(("cc-", "agy-")) or _backend_of(s) != "claude" else "cc-" + s.lower()


def _connect(backend: str):
    """The owner's host for ``backend`` (the test seam): the Claude host's connection, or the same host checked for
    the Antigravity interface. Raises what the connection raises."""
    if backend == "antigravity":
        import oc_agy
        return oc_agy.connect(wait=False)
    import oc_backend
    return oc_backend.connect(require_seats=False, wait=False)


def _advertised(backend: str, host) -> bool:
    """Whether the host lists ``hold`` (P2 §4.11, FA Q4): ``health.implemented`` for Claude, ``antigravity_operations``
    for Neon. Listed means hold, release and the decider-taking close are live; nothing else is read."""
    health = getattr(host, "health", None) or {}
    listed = health.get("implemented") if backend == "claude" else health.get("antigravity_operations")
    return "hold" in (listed or ())


def _refused(session: str, verb: str, code: str, why: str) -> dict:
    return {"ok": False, "session": session, "verb": verb, "code": code, "why": why}


def _owner_call(session: str, verb: str, act) -> dict:
    """Route one verb to its owner: OpenCode refused before any host is asked; a host that does not list ``hold``
    refused ``not_advertised`` with no call at all; a host error refused with its code. ``act(host, backend, eid)``
    makes the owner's call."""
    backend = _backend_of(session)
    if backend == "opencode":
        if verb == "close":
            return _refused(session, verb, "no_process", "an OpenCode session has no process to close; its records "
                                                         "are History's to delete")
        return _refused(session, verb, "no_holds", "an OpenCode session has no owner process to hold it")
    try:
        host = _connect(backend)
    except Exception as error:  # noqa: BLE001 — an absent or older host is a refusal, never a fallback
        return _refused(session, verb, getattr(error, "code", None) or "no_host",
                        " ".join(str(error).split())[:300] or type(error).__name__)
    if not _advertised(backend, host):
        return _refused(session, verb, "not_advertised", f"the {backend} host does not list hold yet (its hold, "
                                                         "release and decider-taking close are not live); nothing "
                                                         "was changed")
    try:
        answer = act(host, backend, _execution_id(session))
    except ValueError as error:                       # the owner refused the request itself (a bad class, an expiry)
        return _refused(session, verb, "refused", " ".join(str(error).split())[:300])
    except Exception as error:  # noqa: BLE001 — the owner's code, unchanged (SeatError carries it)
        return _refused(session, verb, getattr(error, "code", None) or type(error).__name__,
                        " ".join(str(error).split())[:300] or type(error).__name__)
    return {"ok": True, "session": session, "verb": verb, "answer": answer}


def _typed(decider: dict) -> dict:
    from engine.meta.holds import is_decider
    if not is_decider(decider):
        raise ValueError(f"a decider is engine.meta.holds.decider(kind, ref, attested), not {decider!r}")
    return decider


# @beacon[
#   id=seat-turn@hold,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=P3 §4.1's hold router (seam 5): asks the session's owner to hold it (class tenure, base or stays; an armed watch is never a hold), routed by the id's grammar to the Claude host's hold method or Neon's antigravity hold. Refused no_holds for OpenCode and not_advertised (no call, no fallback) until the host lists hold.,
# ]
def hold(session: str, cls: str, ref: str, expiry: float | None = None) -> dict:
    """Ask the owner to hold ``session`` for ``cls`` (``HOLD_CLASSES``) on ``ref`` until ``expiry`` (absolute wall time;
    None for tenure and base). → the routed answer or a typed refusal (module docstring). ValueError for a class
    that is never a hold."""
    if cls not in HOLD_CLASSES:
        raise ValueError(f"a hold's class is one of {', '.join(HOLD_CLASSES)}, not {cls!r}")

    def act(host, backend, eid):
        params = {"execution_id": eid, "class": cls, "ref": ref, "expiry": expiry}
        if backend == "antigravity":
            import oc_agy
            return oc_agy.call(host, "hold", **params)
        return host.call("hold", **params)
    return _owner_call(session, "hold", act)


# @beacon[
#   id=seat-turn@release,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=P3 §4.1's release router (seam 5): asks the session's owner to release the hold named ref, recording the typed decider (holds.decider; the engine's keeper for a claim that ended with a record). Refused no_holds for OpenCode and not_advertised (no call) until the host lists hold.,
# ]
def release(session: str, ref: str, decider: dict) -> dict:
    """Ask the owner to release ``session``'s hold ``ref``, decided by ``decider`` (a typed ``holds.decider``). → the
    routed answer or a typed refusal. ValueError for an untyped decider."""
    told = _typed(decider)

    def act(host, backend, eid):
        if backend == "antigravity":
            import oc_agy
            return oc_agy.call(host, "release", execution_id=eid, ref=ref, decider=told)
        return host.call("release", execution_id=eid, ref=ref, decider=told)
    return _owner_call(session, "release", act)


# @beacon[
#   id=seat-turn@close,
#   slice_labels=opc-seat-lifecycle,opc-program-core,
#   kind=ast,
#   comment=P3 §4.1's close router (seam 6), the only by-hand close (oc.sh seat close and the watch disposition call it; the engine never does, NP6): the Claude host's close_input (its generation read once) or Neon's antigravity close, with the typed decider, force, and the caller's private binding so the host records {manager | session, its id, attested true} itself. Refused no_process for OpenCode and not_advertised (no fallback to the old close) until the host lists hold.,
# ]
def close(session: str, decider: dict, *, force: bool = False, binding: str | None = None) -> dict:
    """Ask the owner to close ``session``, decided by ``decider`` (typed; the host overrides it with its own proof when
    ``binding``, the calling session's private binding, verifies). ``force`` passes the owner's idle gate. → the routed
    answer or a typed refusal. ValueError for an untyped decider."""
    told = _typed(decider)

    def act(host, backend, eid):
        params = {"execution_id": eid}
        if backend == "antigravity":
            import oc_agy
            params.update(force=bool(force), decider=told)
            if binding:
                params["binding"] = binding
            return oc_agy.call(host, "close", **params)
        record = host.call("state", execution_id=eid)          # the generation the close names, read once
        params.update(generation=(record or {}).get("generation"), decider=told, force=bool(force))
        if binding:
            params["binding"] = binding
        return host.call("close_input", **params)
    return _owner_call(session, "close", act)
