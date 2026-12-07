#!/usr/bin/env python3
"""seat_turn.py — one deep cross-backend lifecycle module for Claude, OpenCode, and Antigravity/Neon (P22 [ap:GKMXW8]).

    turn_end(session_id, *, host=None, record=None, receipt=None) -> TurnEnd
    read_state(handle, *, host=None) -> tuple[str, str, TurnEnd]
    state_dict(session_id, backend, turn) -> dict
    format_state_line(session_id, backend, turn) -> str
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
import re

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
#   comment=Resolve backend handles into canonical identity and one TurnEnd without prose matching or an OpenCode session-list fetch; malformed or ambiguous handles raise HandleError, including Neon's prefix_ambiguous, while prefix_not_found is gone and unavailable backend observations remain unknown.,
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
            if e.code in ("invalid_handle", "ambiguous_handle", "prefix_ambiguous"):
                category = "ambiguous_handle" if e.code == "prefix_ambiguous" else e.code
                raise HandleError(category, str(e)) from None
            if e.code in (EXECUTION_NOT_FOUND, "prefix_not_found") and not e.lost:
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
