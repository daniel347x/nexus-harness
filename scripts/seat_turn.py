#!/usr/bin/env python3
"""seat_turn.py — one deep cross-backend lifecycle module for Claude, OpenCode, and Antigravity/Neon (P22 [ap:GKMXW8]).

    turn_end(session_id, *, host=None, record=None, receipt=None) -> TurnEnd
    read_state(handle, *, host=None) -> tuple[str, str, TurnEnd]
    state_dict(session_id, backend, turn) -> dict
    format_state_line(session_id, backend, turn) -> str
    ended_class(phase) -> str | None                       # the return lanes' one ended/live/unknown vocabulary
    return_phase(assessment) -> str
    card(session, *, fresh_if_stale=True, room_evidence=None) -> dict   # P3 W1.1: stored card/1, inert until W1.2 and W1.3
    changes(cursor, *, ids=None, hold_s=25.0, room_evidence=None) -> dict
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
  ended phases (``done``, ``attention``, ``gone``), ``None`` for ``unknown``. A phase that is not live is never
  labelled settled: only ``session_card.assess()["work"]["settled"]`` says that.
- ``owner``: typed host owner (``host`` · ``draining`` · ``owned`` · ``gone`` · ``unknown``) or ``None`` for OpenCode /
  absent / unreachable records.
- ``resumable``: ``True`` iff the process exited (``owner == "gone"``) yet a follow-up transparently resumes it.
- ``delivery_attention``: ``True`` iff ``phase in LIVE_PHASES`` and Antigravity has a current-turn required delivery in
  ``("incomplete", "unknown", "compacted")``.
- ``error``: ``None`` or ``{"category": str, "text": str}`` uniformly across all three backends and ``seat-state/1``.
- ``reasons``: lines in plain words.
- ``evidence``: backend-specific evidence held for callers so nothing is read twice (OpenCode ``session``, ``messages``,
  ``idle``; Claude ``record``, ``receipt``, ``recovery``, ``result``, ``busy_kinds``; Antigravity ``record``, ``receipt``).

``turn_end`` reads ``card/1`` and delegates its verdict to ``session_card``. Stored evidence preserves existing
callers' diagnostic and completion identities. A supplied card is reused without rereading it; a supplied Claude
receipt still names that exact input, never a later wake-up turn. The three private phase adapters are removed.

RAM evidence seam (Manager App only): ``card``, ``changes``, ``_watched`` and ``_stored_evidence`` accept an
optional ``room_evidence`` — the frozen ``HubSnapshot`` an ``AppRoomHub`` already published. An injected snapshot
answers every engine read from RAM (its session map, plus any engine index rows it carries) and never opens
``Store.reader()``; a snapshot that is not ``ready`` answers explicit unavailability, never a host or native
substitute. Non-App callers pass nothing and keep the stored reads unchanged.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
import asyncio
import copy
from contextvars import ContextVar
from contextlib import closing, contextmanager
import queue
import re
import threading
import time
from typing import Iterator

from session_card import LIVE_PHASES, PHASES

# Both vocabularies derive from the same card owner; unknown still blocks completion.
BLOCKING_PHASES = LIVE_PHASES | {"unknown"}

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
#   comment=One TurnEnd from card/1 through session_card and Program Core's watched-session rule; retain stored backend evidence for diagnostics and completion identity. Reuse a supplied card without rereading it, and keep receipt-only Claude questions bound to their exact input; no private backend phase reader remains.,
# ]
def turn_end(session_id: str, *, host=None, record: dict | None = None, receipt: dict | None = None) -> TurnEnd:
    """Read the card verdict, or the explicitly supplied Claude input's own receipt."""
    session_id = _execution_id(session_id)
    if receipt is not None and _backend_of(session_id) == "claude":
        import oc_claude
        return oc_claude._input_turn(receipt)
    supplied = isinstance(record, dict) and record.get("format") == "card/1"
    if isinstance(record, dict) and (record.get("execution_id") or record.get("id")) not in (None, session_id):
        return _card_turn(_unknown(session_id, "record_identity"))
    client = host
    if host is not None:
        from oc_backend import HostConnection
        client = host.client if isinstance(host, HostConnection) else host
    token = _reader_client.set(client) if client is not None else None
    try:
        current = record if supplied else card(session_id)
    finally:
        if token is not None:
            _reader_client.reset(token)
    evidence = _stored_evidence(session_id, current, host=host, record=None if supplied else record, receipt=receipt)
    return _card_turn(current, evidence=evidence, watched=_watched(session_id))


def _evidence_attr(source, name, default=None):
    """One field of an injected RAM snapshot (frozen record, mapping proxy or plain mapping)."""
    if source is None:
        return default
    if isinstance(source, Mapping):
        return source.get(name, default)
    return getattr(source, name, default)


def _evidence_sessions(room_evidence) -> Mapping:
    """The injected snapshot's native-prefixed session map (cc-, agy-, ses_), or an empty mapping."""
    sessions = _evidence_attr(room_evidence, "sessions_by_id")
    return sessions if isinstance(sessions, Mapping) else {}


def _evidence_row(room_evidence, session: str):
    """One session's RAM evidence row from an injected HubSnapshot, or None.

    The AppRoomHub snapshot is the only App-path source: ``sessions_by_id`` carries Room's session
    envelope (``watched_count`` included), and a snapshot may also carry the engine index rows
    (``engine_rows_by_id``/``rows_by_id``) or answer ``watched_evidence(session)``. No Store is opened.
    """
    if room_evidence is None:
        return None
    for name in ("watched_evidence", "row_evidence"):
        getter = _evidence_attr(room_evidence, name)
        if callable(getter):
            try:
                row = getter(session)
            except Exception:  # noqa: BLE001 — absent evidence is unknown, never a reason to open SQLite
                row = None
            if isinstance(row, Mapping):
                return row
    for name in ("engine_rows_by_id", "rows_by_id", "evidence_by_id"):
        rows = _evidence_attr(room_evidence, name)
        if isinstance(rows, Mapping) and session in rows and isinstance(rows[session], Mapping):
            return rows[session]
    row = _evidence_sessions(room_evidence).get(session)
    return row if isinstance(row, Mapping) else None


def _evidence_plain(value):
    """Mapping proxies to plain JSON-shaped values (card/1 owners deepcopy their stored form)."""
    if isinstance(value, Mapping):
        return {key: _evidence_plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_evidence_plain(item) for item in value]
    return value


def _evidence_facts(room_evidence, session: str):
    """Program Core's stored facts for one session from RAM, or None (never a Store read)."""
    row = _evidence_row(room_evidence, session)
    if row is None:
        return None
    facts = row.get("facts")
    if isinstance(facts, Mapping):
        return _evidence_plain(facts)
    watched = row.get("watched", row.get("watched_count"))
    if type(watched) is int and not isinstance(watched, bool):
        return {"watched": watched}
    return None


def _evidence_writer(room_evidence) -> dict:
    """Writer currency for a card built from a ready snapshot: the Hub's own age when it publishes one."""
    writer = _evidence_attr(room_evidence, "writer") or _evidence_attr(room_evidence, "engine_writer")
    if isinstance(writer, Mapping):
        return dict(writer)
    as_of = _evidence_attr(room_evidence, "as_of")
    age = (max(0.0, (time.time() - float(as_of)) * 1000)
           if isinstance(as_of, (int, float)) and not isinstance(as_of, bool) and as_of > 0 else 0.0)
    return {"tick_age_ms": age, "stalled": False}


def _evidence_card(session: str, room_evidence) -> dict:
    """One OpenCode card/1 from an injected HubSnapshot's RAM evidence; never opens the engine store."""
    import session_card
    if _evidence_attr(room_evidence, "status") != "ready":
        return _unknown(session, "read_unavailable")
    identity = _evidence_attr(room_evidence, "witness")
    row = _evidence_row(room_evidence, session)
    stored = None
    if isinstance(row, Mapping):
        facts = row.get("facts")
        if isinstance(facts, Mapping) and isinstance(facts.get("card1"), Mapping):
            stored = {"id": session, "facts": _evidence_plain(facts), "version": row.get("version")}
        elif isinstance(row.get("card1"), Mapping):
            stored = {"id": session, "facts": {"card1": _evidence_plain(row["card1"])},
                      "version": row.get("version")}
        elif isinstance(row.get("card"), Mapping) and isinstance(row["card"].get("card1"), Mapping):
            stored = {"id": session, "facts": {"card1": _evidence_plain(row["card"]["card1"])},
                      "version": row["card"].get("version")}
    built = session_card.from_meta_row(stored or {"id": session}, index_identity=identity)
    if stored is None and "not_indexed" not in (built.get("unknown") or ()):
        built["unknown"] = list(dict.fromkeys([*(built.get("unknown") or ()), "not_indexed"]))
    return _writer(built, _evidence_writer(room_evidence))


def _evidence_changes(cursor, ids, room_evidence) -> dict:
    """One snapshot's card answer with the immutable cursor/witness identity as the change cursor."""
    identity = _evidence_attr(room_evidence, "witness")
    since = int((cursor or {}).get("version") or 0)
    previous_identity = (cursor or {}).get("identity")
    reset = bool(previous_identity is not None and identity is not None and previous_identity != identity)
    snapshot_cursor = _evidence_attr(room_evidence, "cursor")
    version = (snapshot_cursor if type(snapshot_cursor) is int and not isinstance(snapshot_cursor, bool)
               else since)
    cards = ([] if ids is None else
             [_evidence_card(_execution_id(sid), room_evidence) for sid in ids])
    return {"cursor": {"identity": identity, "version": version}, "cards": cards, "reset": reset,
            "writer": _evidence_writer(room_evidence)}


def _watched(session: str, room_evidence=None) -> int:
    """Program Core's recorded open-watch count, not another watch census or card fact.

    An injected AppRoomHub snapshot answers strictly from RAM; without one the non-App stored read stays.
    """
    if room_evidence is not None:
        row = _evidence_row(room_evidence, session)
        if row is not None:
            for key in ("watched", "watched_count"):
                count = row.get(key)
                if type(count) is int and not isinstance(count, bool) and count > 0:
                    return count
            facts = row.get("facts")
            if isinstance(facts, Mapping):
                count = facts.get("watched")
                if type(count) is int and not isinstance(count, bool) and count > 0:
                    return count
        return 0
    from engine.store import Store
    from engine.meta import index
    try:
        with Store.reader() as store:
            row = index.session(store, session) or {}
        count = (row.get("facts") or {}).get("watched")
        return count if type(count) is int and count > 0 else 0
    except Exception:
        return 0


def _card_turn(current: dict, *, evidence: dict | None = None, watched: int = 0) -> TurnEnd:
    """The one verdict of an already read card; transports and waiters never decide a phase."""
    import session_card
    phase = session_card.effective_phase(current, watched_count=watched)
    reasons = tuple(session_card.phase_reasons(current))
    if watched and session_card.phase(current) == "done":
        reasons += (f"idle, waiting on {watched} open Switchboard watch(es): the Switchboard wakes it",)
    process, work = current.get("process") or {}, current.get("work") or {}
    runtime = current.get("runtime")
    state = process.get("state")
    owner = (None if runtime == "opencode" else "gone" if state == "absent" else
             ("host" if runtime == "claude" else "owned") if state in ("alive", "starting") else
             "draining" if state == "draining" else "unknown")
    faults = current.get("faults") or []
    terminal = next((f for f in faults if f.get("code") == "terminal_error"), None)
    outcome = (current.get("episode") or {}).get("outcome")
    raw = terminal.get("detail") if terminal is not None else None
    error = None
    if terminal is not None or outcome in ("failed", "interrupted"):
        detail = raw if isinstance(raw, dict) else {}
        error = {"category": str(detail.get("category") or outcome or "unknown"),
                 "text": str(detail.get("text") or detail.get("message")
                             or (str(raw) if raw is not None else "; ".join(reasons)))}
    kinds = tuple(name for name, holds in (
        ("background_tasks", bool(work.get("running"))), ("wake_pending", work.get("wake") == "pending"),
        ("pending_input", bool(work.get("pending_inputs"))), ("retry", bool(work.get("retry"))),
        ("recovery", bool(work.get("recovery"))), ("watches", bool(watched))) if holds)
    assessment = session_card.assess(current, context={"watched_count": watched})
    held = {"session": None, "messages": None, "idle": None, "record": None, "receipt": None,
            "recovery": None, "result": None, "busy_kinds": kinds,
            "input_id": (current.get("episode") or {}).get("input"), "assessment": assessment,
            **(evidence or {}), "card": current}
    return TurnEnd(phase, error, reasons, held, owner=owner,
                   resumable=bool(session_card.may_send(current).get("resume")),
                   delivery_attention=bool(phase in LIVE_PHASES and
                                           any(f.get("code") == "delivery_incomplete" for f in faults)))


def _stored_evidence(session: str, current: dict, *, host=None, record=None, receipt=None,
                     room_evidence=None) -> dict:
    """Fill the census keys from stored reads only; terminal OpenCode messages never judge phase."""
    name = _store_of(session)
    held = {}
    try:
        if name == "engine":
            if room_evidence is not None:
                # The AppRoomHub snapshot is the App's whole engine evidence: no second Store reader.
                held["session"] = _evidence_facts(room_evidence, session)
                return held
            from engine.store import Store
            from engine.meta import index
            try:
                with Store.reader() as store:
                    row = index.session(store, session) or {}
                held["session"] = row.get("facts")
            except Exception:
                held["session"] = None
            import session_card
            if session_card.phase(current) in ("done", "attention"):
                from oc_client import oc_messages, msg_type
                messages = oc_messages(session)
                held["messages"] = messages
                held["idle"] = messages[-1] if messages and msg_type(messages[-1]) == "idle" else None
            return held
        from oc_backend import HostConnection
        client = host.client if isinstance(host, HostConnection) else host or _host_client()
        if name == "claude":
            answer = client.call("session", id=session, fields="record", include=["recovery", "last_receipt", "synthetic"])
            raw = record if record is not None else answer.get("row")
            held.update(record=raw, receipt=receipt if receipt is not None else answer.get("last_receipt"),
                        recovery=answer.get("recovery"))
            import oc_claude
            held["result"] = oc_claude._wake_result(raw or {}) or oc_claude._last_result(held["receipt"])
        else:
            if record is None:
                answer = client.call("antigravity", operation="select", by="execution_id", value=session, limit=200)
                record = next(iter(answer.get("rows") or []), None)
            held["record"] = record
            mid = (record or {}).get("last_input_uuid")
            held["receipt"] = (receipt if receipt is not None else
                               client.call("antigravity", operation="receipt", execution_id=session,
                                           message_uuid=mid) if mid else None)
    except Exception as error:
        held["unavailable"] = str(error)
    return held


# @beacon[
#   id=seat-turn@_room_turn,
#   slice_labels=opc-seat-lifecycle,opc-room-api,
#   kind=ast,
#   comment=Acquire fresh canonical session lifecycle through Room (room.session(fresh=True)) first, then join native diagnostics from turn_end via dataclasses.replace without altering TurnEnd's read-only live property. Unknown Room evidence stays unknown, ended/not_found stays gone, closed preserves resumable metadata separately, and known-done recorded Switchboard watch waiting is preserved.,
# ]
def _room_turn(session_id: str, *, host=None) -> TurnEnd:
    """Canonical fresh Room session verdict joined with ``turn_end`` native diagnostics."""
    import dataclasses
    import oc_meta

    session_id = _execution_id(session_id)
    room_answer = None
    room_error = None
    try:
        with oc_meta.open_room() as room:
            room_answer = room.session(session_id, fresh=True, index_only=False)
    except Exception as exc:  # noqa: BLE001 — unreadable Room stays unknown
        room_error = str(exc)

    diag = turn_end(session_id, host=host)
    err = (room_answer or {}).get("error") or {}
    data = (room_answer or {}).get("data") or {}
    room_ev = dict(data) if data else {"error": err or room_error}
    evidence = {**(diag.evidence or {}), "room": room_ev}

    if room_error is not None:
        reasons = diag.reasons or (f"Room unavailable: {room_error}",)
        return dataclasses.replace(
            diag, phase="unknown", resumable=False, delivery_attention=False, reasons=reasons, evidence=evidence
        )
    if err.get("code") == "not_found" or data.get("state") == "ended" or data.get("phase") == "gone":
        owner = "gone" if diag.owner is not None else None
        reasons = diag.reasons or (err.get("message") or data.get("end_reason") or "session is gone",)
        return dataclasses.replace(
            diag, phase="gone", owner=owner, resumable=False, delivery_attention=False, reasons=reasons, evidence=evidence
        )
    if err or data.get("state") not in ("starting", "open", "closed") or data.get("phase") not in PHASES or data.get("phase") == "unknown":
        msg = err.get("message") or "session lifecycle is unknown"
        has_unk = any(w in r.casefold() for r in diag.reasons for w in ("unknown", "silent", "unavailable"))
        reasons = diag.reasons if has_unk else (*diag.reasons, msg)
        return dataclasses.replace(
            diag, phase="unknown", resumable=False, delivery_attention=False, reasons=reasons, evidence=evidence
        )

    phase = data["phase"]
    reasons = diag.reasons
    if phase == "done" and diag.phase == "waiting" and any("watch" in r.casefold() for r in diag.reasons):
        phase = "waiting"
    owner = diag.owner
    resumable = bool(diag.resumable)
    if data["state"] == "closed":
        if owner is not None or data.get("backend") in ("claude", "antigravity"):
            owner = "gone"
        resumable = True
    delivery_attention = bool(phase in LIVE_PHASES and diag.delivery_attention)
    return dataclasses.replace(
        diag,
        phase=phase,
        owner=owner,
        resumable=resumable,
        delivery_attention=delivery_attention,
        reasons=reasons,
        evidence=evidence,
    )


# @beacon[
#   id=seat-turn@read_state,
#   slice_labels=opc-seat-lifecycle,opc-room-api,
#   kind=ast,
#   comment=Resolve backend handles into canonical identity and one fresh Room-backed TurnEnd via _room_turn without prose matching or an OpenCode session-list fetch; malformed or ambiguous handles raise HandleError (including Neon's prefix_ambiguous), prefix_not_found is gone, and unavailable Room/cards remain unknown. State, info and standing share this path.,
# ]
def read_state(handle: str, *, host=None) -> tuple[str, str, TurnEnd]:
    """Resolve ``handle`` across all three backends without word-matching prose or OpenCode full-list fetches.

    Returns ``(canonical_id, backend, turn)`` or raises :class:`HandleError` ONLY for malformed/ambiguous handles.
    Neon's host prefix codes retain the existing ambiguous-handle and gone outcomes.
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
            return eid, "antigravity", _room_turn(eid, host=host)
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
            if e.code in ("invalid_handle", "ambiguous_handle", "prefix_ambiguous"):
                category = "ambiguous_handle" if e.code == "prefix_ambiguous" else e.code
                raise HandleError(category, str(e)) from None
            if e.code in (EXECUTION_NOT_FOUND, "prefix_not_found") and not e.lost:
                return h, "antigravity", TurnEnd("gone", reasons=(str(e),))
            return h, "antigravity", TurnEnd("unknown", reasons=(str(e),))
        except OSError as e:
            return h, "antigravity", TurnEnd("unknown", reasons=(str(e),))
        return eid, "antigravity", _room_turn(eid, host=conn)

    if low.startswith("cc-") or oc_backend._CANONICAL.fullmatch(low):
        body = low[3:] if low.startswith("cc-") else low
        if oc_backend._CANONICAL.fullmatch(body):
            eid = "cc-" + body
            return eid, "claude", _room_turn(eid, host=host)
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
        return eid, "claude", _room_turn(eid, host=conn)

    return h, "opencode", _room_turn(h, host=host)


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


def _strictly_settled(turn: TurnEnd) -> bool:
    """The strict settlement verdict: ``session_card.assess``' own answer, not the absence of a live phase."""
    evidence = turn.evidence if isinstance(turn.evidence, dict) else {}
    assessment = evidence.get("assessment")
    if not isinstance(assessment, dict):
        card = evidence.get("card")
        if not isinstance(card, dict):
            return False
        import session_card
        assessment = session_card.assess(card)
    return (assessment.get("work") or {}).get("settled") is True


# @beacon[
#   id=seat-turn@format_state_line,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=The canonical Line 1 headline for oc.sh seat state and seat info: the work phase and the strict settlement verdict display separately, live is printed only for a live phase, and no phase that is merely not live ever prints settled.,
# ]
def format_state_line(session_id: str, backend: str, turn: TurnEnd) -> str:
    """Canonical Line 1 verdict headline shared by ``oc.sh seat state`` and ``oc.sh seat info``: the work phase
    (``done``, ``attention``, ``waiting``, ``running`` …) stays distinct from ``session_card.assess``' strict
    ``settled``; a phase that is not live never prints ``settled`` unless that strict verdict says so."""
    icon = PHASE_ICONS.get(turn.phase, "❓")
    where = f"{backend} (owner={turn.owner})" if turn.owner else backend
    parts = [f"{icon} {session_id}", turn.phase]
    if turn.live is True:
        parts.append("live")
    elif turn.live is False and _strictly_settled(turn):
        parts.append("settled")
    parts.append(where)
    if turn.resumable:
        parts.append("resumable")
    if turn.delivery_attention:
        parts.append("delivery_attention")
    return " · ".join(parts)


# @beacon[
#   id=seat-turn@ended_class,
#   slice_labels=opc-seat-lifecycle,opc-engine,
#   kind=ast,
#   comment=The return lanes' one ended/live/unknown vocabulary over a canonical phase: done, attention and gone are ended, the live phases are live, unknown is unknown, and a legacy value is never misread as a dead failed phase.,
# ]
def ended_class(phase: str | None) -> str | None:
    """Canonical return-lane class of a canonical phase: ``done``, ``attention`` and ``gone`` are ``ended``; the
    live phases are ``live``; ``unknown`` (and any value that is no phase at all) is ``unknown``; ``None`` stays
    ``None``. There is no ``failed`` class: a failed turn is an ``attention`` end of the one card/1."""
    if phase is None:
        return None
    if phase == "ended" or phase in ("done", "attention", "gone"):
        return "ended"
    if phase in LIVE_PHASES:
        return "live"
    return "unknown"


# @beacon[
#   id=seat-turn@return_phase,
#   slice_labels=opc-seat-lifecycle,opc-engine,
#   kind=ast,
#   comment=The return lanes' phase from session_card.assess' own verdict: ended for a completed episode, live while the session's turn is live, and unknown whenever the assessment cannot tell.,
# ]
def return_phase(assessment: dict) -> str:
    """The return-lane phase of one ``session_card.assess`` verdict: ``ended``, ``live`` or ``unknown``."""
    work = assessment.get("work") if isinstance(assessment, dict) else None
    work = work if isinstance(work, dict) else {}
    if work.get("ended_class") == "ended":
        return "ended"
    if work.get("turn_live") is True:
        return "live"
    return "unknown"


# ------------------------------------------------------------------ stored reads (P3 W1.1, seams 1 and 2)

HOLD_S_MAX = 25.0
ENGINE_VERSION_CHECK_S = 0.5
_STORES = ("claude", "antigravity", "engine")
_fresh_cards: dict = {}
_fresh_lock = threading.Lock()
_reader_client = ContextVar("seat_turn_reader_client", default=None)
_hold_observer = ContextVar("seat_turn_hold_observer", default=None)
_follow_clock = ContextVar("seat_turn_follow_clock", default=None)


class _HandedOver(Exception):
    """An existing Manager doorbell, checked without inventing a heartbeat card."""


def _check_handover(superseded):
    line = superseded() if superseded else None
    if line:
        raise _HandedOver(line)


@contextmanager
def _watch_holds(superseded, *, host=None, clock=None):
    """Keep callers' existing host and injected clock, checking held returns without heartbeat cards."""
    token = _hold_observer.set(lambda: _check_handover(superseded))
    from oc_backend import HostConnection
    client = host.client if isinstance(host, HostConnection) else host
    reader = _reader_client.set(client) if client is not None else None
    clock_token = _follow_clock.set(clock) if clock is not None else None
    try:
        _check_handover(superseded)
        yield
    finally:
        _hold_observer.reset(token)
        if reader is not None:
            _reader_client.reset(reader)
        if clock_token is not None:
            _follow_clock.reset(clock_token)


def _store_of(session: str) -> str:
    backend = _backend_of(session)
    return "engine" if backend == "opencode" else backend


def _host_client():
    """Raw Reader transport: numeric Catalog ``wait`` is a parameter, never a connect policy."""
    supplied = _reader_client.get()
    if supplied is not None:
        return supplied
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
        with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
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
#   comment=Read one stored card/1 through the Reader or the read-only engine index and overlay writer age; only stale or unindexed OpenCode gets the writer's own fresh observation, shared within the process for session_card's bound and never persisted. Claude and Neon never observe on a read. An injected AppRoomHub snapshot answers the engine branch from RAM with no Store reader and explicit unavailability.,
# ]
def card(session: str, *, fresh_if_stale: bool = True, room_evidence=None) -> dict:
    """Current card/1, with no private keys; transports never decide lifecycle facts.

    An injected ``room_evidence`` (the AppRoomHub's frozen snapshot) answers the engine branch strictly
    from RAM and never opens ``Store.reader()``; a snapshot that is not ready yields an explicit
    unavailable card, never a host or native substitute. Non-App callers keep the stored read unchanged.
    """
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
        if room_evidence is not None:
            return _evidence_card(session, room_evidence)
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


def _component_changes(name, cursor, ids, hold_s, stop, room_evidence=None):
    if name == "engine" and room_evidence is not None:
        return _evidence_changes(cursor, ids, room_evidence)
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
#   comment=Hold stored card feeds with independent store cursors and resets; one selected store stays on the calling thread and mixed stores hold on at most three threads, returning at the first cards and dropping late cursors. Claude uses numeric wait, Neon hold_ms, and the engine autocommit data_version; larger selectors split within each store's existing limits. An injected AppRoomHub snapshot answers the engine component from immutable RAM with no Store reader.,
# ]
def changes(cursor: dict | None, *, ids: list[str] | None = None, hold_s: float = 25.0,
            room_evidence=None) -> dict:
    """``{cursor, cards, reset, writers}``; only answering components advance.

    An injected ``room_evidence`` answers the engine component from the AppRoomHub's frozen RAM
    snapshot (its immutable cursor/witness is the change cursor) and never opens ``Store.reader()``.
    Host components keep their existing holds.
    """
    hold_s = max(0.0, min(float(hold_s), HOLD_S_MAX))
    cursor = copy.deepcopy(cursor or {})
    groups = {name: None for name in _STORES} if ids is None else {}
    for sid in ids or ():
        groups.setdefault(_store_of(sid), []).append(_execution_id(sid))
    result = {"cursor": cursor, "cards": [], "reset": dict.fromkeys(_STORES, False), "writers": {}}
    stop = threading.Event()
    extra = {'room_evidence': room_evidence} if room_evidence is not None else {}
    def accept(name, answer):
        result["cursor"][name] = answer["cursor"]
        result["cards"].extend(answer["cards"])
        result["reset"][name] = answer["reset"]
        result["writers"][name] = answer["writer"]
    if len(groups) == 1:
        name = next(iter(groups))
        accept(name, _component_changes(name, cursor.get(name), groups[name], hold_s, stop, **extra))
    elif groups:
        completed = queue.Queue()
        def run(name, wanted):
            completed.put((name, _component_changes(name, cursor.get(name), wanted, hold_s, stop, **extra)))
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
    observer = _hold_observer.get()
    if observer is not None:
        observer()
    return result


# @beacon[
#   id=seat-turn@follow,
#   slice_labels=opc-session-lifecycle,opc-seat-lifecycle,opc-host-callers,
#   kind=ast,
#   comment=The one version follower: yield the initial card, then new store identities or versions until the monotonic deadline. Empty holds refresh only the yielded card's read-path writer metadata, never its stored facts or version, so the final verdict sees writer stalls without a heartbeat yield. Holds only through changes; no timer of its own.,
# ]
def follow(session: str, *, deadline: float) -> Iterator[dict]:
    """Yield versions only; writer metadata remains read-path evidence, refreshed on empty holds."""
    session = _execution_id(session)
    clock = _follow_clock.get() or time.monotonic
    initial = card(session)
    latest = initial
    yield initial
    name = _store_of(session)
    store = initial.get("store") or {}
    identity_key = "identity" if name == "engine" else "store"
    cursor = {name: {identity_key: store.get("identity"), "version": initial.get("version", 0)}}
    seen = (store.get("identity"), initial.get("version", 0))
    while clock() < deadline:
        answer = changes(cursor, ids=[session], hold_s=min(HOLD_S_MAX, max(0, deadline - clock())))
        cursor = answer["cursor"]
        writer = (answer.get("writers") or {}).get(name)
        if writer is not None:
            latest["writer"] = _writer(latest, writer)["writer"]
        for current in answer["cards"]:
            if current.get("id") != session:
                continue
            token = ((current.get("store") or {}).get("identity"), current.get("version", 0))
            if token[0] != seen[0] or token[1] > seen[1]:
                seen = token
                latest = current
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
#   comment=Hold router: asks the session's owner (Claude host hold or Neon antigravity hold, routed by ID prefix) to admit a tenure, base, or stays hold (armed watches are never holds). Refuses no_holds for OpenCode and not_advertised with no fallback when a host does not list hold.,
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
#   comment=Hold-release router: asks the session's owner to release a named hold while recording the typed decider (holds.decider). Refuses no_holds for OpenCode and not_advertised when a host does not list hold.,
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
#   comment=Sole by-hand close router (used by oc.sh seat close and watch dispositions; never called by the engine keeper): invokes Claude host close_input or Neon antigravity close with typed decider, force flag, and caller private binding for host-attested attribution. Refuses no_process for OpenCode and not_advertised with no fallback when a host does not list hold.,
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
