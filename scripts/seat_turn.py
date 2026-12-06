#!/usr/bin/env python3
"""seat_turn.py — one deep cross-backend lifecycle module for Claude, OpenCode, and Antigravity/Neon (P22 [ap:GKMXW8]).

    turn_end(session_id, *, host=None, record=None, receipt=None) -> TurnEnd
    read_state(handle, *, host=None) -> tuple[str, str, TurnEnd]
    state_dict(session_id, backend, turn) -> dict
    format_state_line(session_id, backend, turn) -> str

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
