#!/usr/bin/env python3
"""seat_turn.py — how a seat's turn ended: one question, one answer, for both backends (R10 [ap:AFOLBN], a binding
reading of spec [ap:VXED27] §6 and §20).

    turn_end(session_id, *, host=None, record=None, receipt=None) -> TurnEnd

``TurnEnd`` (frozen): ``phase`` · ``error`` · ``reasons`` · ``evidence``.

- ``phase``: ``starting`` (Claude: launching, or its first message still being sent) · ``running`` · ``waiting`` (its
  turn ended idle on background work of its own, which resumes it: an OpenCode background shell, a Claude background
  task) · ``recovering`` (Claude: the host sends one ``continue``) · ``done`` · ``attention`` · ``gone`` (the backend
  says the session no longer exists: OpenCode 404, a Claude record unknown to the host or archived) · ``unknown`` (the
  backend could not be read: it decides nothing, never ``done``).
- ``error``: None, or ``{"category", "text"}`` when the turn ended on an error its backend recorded, never matched on
  words: OpenCode's error on the newest assistant message or on the server's idle marker (or the marker's outcome
  ``failed``), the category ``interrupted`` when the marker says the turn was interrupted, else ``failed``; Claude's
  result flagged ``is_error`` / ``terminal_error``, the category the host's classifier recorded (``interrupted`` for
  an authorized interrupt). An error always reads ``attention``: an error is never a clean end.
- ``reasons``: lines in plain words (an error's own line among them).
- ``evidence``: what a caller needs for its own record: OpenCode ``messages`` and ``idle`` (the closing marker);
  Claude ``record``, ``receipt``, ``recovery`` and ``result`` (the newest result: a background-task wake-up's when it
  is the newest of all, else the newest input's).
- ``word``: the phase as ``oc.sh wait``, ``status`` and the listings print it; they never had a word for waiting, so a
  session waiting on its own background work reads ``running`` there.

Two adapters stand behind the call, each where its backend's readers live and private to it: OpenCode's in
``oc_seat`` (``oc_seat._turn_end``: ``wait_phase``, the error reader ``_turn_error``), Claude's in ``oc_claude``
(``oc_claude._turn_end``: the record's phase ``_seat_phase``, ``_last_result``, ``_wake_result``, ``_turn_error``).
The call dispatches by the id's backend (``cc-`` or a bare canonical UUID is Claude's, anything else OpenCode's). It
never raises for a backend that cannot be read: that is ``unknown``.
Explicit ``agy-`` host ids dispatch first to Antigravity's host phase projection. Its native conversation UUID is
not another accepted host-id spelling. Job collection adds the socket Result and required delivery checks in the
ordinary seat adapter; neither changes the native phase.

What a caller already holds is passed, so nothing is read twice (Claude's only: an OpenCode turn end is one read of
its server, ``wait_phase``):
- ``record``: the session's host record as the caller read it (the host's ``state``, or a list row). It is judged as
  given; with ``host`` too, its pending recovery, its newest input's receipt (or, while busy, its pending inputs' receipts)
  are read through that host. With no ``host``, nothing more is read: a list row's answer (its receipt unread, so an
  error only the receipt holds is not seen).
- ``receipt``: an input's receipt: the turn on THAT input, judged from the receipt alone, nothing read (a question's
  own turn: ``oc_ask``). A background-task wake-up after it is another turn.
- ``host``: the Claude host to read through (``oc_backend.HostConnection``, or anything with its ``call(method,
  **params)``, e.g. Meta's one connection per pass). With nothing given, a new connection's one fast attempt.
"""
from __future__ import annotations

from dataclasses import dataclass, field

PHASES = ("starting", "running", "waiting", "recovering", "done", "attention", "gone", "unknown")


# @beacon[
#   id=seat-turn@TurnEnd,
#   slice_labels=opc-seat-lifecycle,
#   kind=ast,
#   comment=Frozen cross-backend turn-end result (phase, error, reasons, evidence); its .word property silently collapses waiting into running for legacy status and wait callers.,
# ]
@dataclass(frozen=True)
class TurnEnd:
    """How a session's newest turn ended (or that it has not): see the module's docstring."""
    phase: str
    error: dict | None = field(default=None, hash=False)
    reasons: tuple[str, ...] = ()
    evidence: dict = field(default_factory=dict, hash=False, compare=False)

    @property
    def word(self) -> str:
        """The phase as ``oc.sh wait``, ``status`` and the listings print it (running for waiting)."""
        return "running" if self.phase == "waiting" else self.phase


# @beacon[
#   id=seat-turn@turn_end,
#   slice_labels=opc-engine,opc-claude-seats,opc-seat-lifecycle,
#   kind=ast,
#   comment=Shared internal cross-backend lifecycle dispatcher: routes agy- to oc_agy._turn_end, cc- to oc_claude._turn_end, and everything else to oc_seat._turn_end. Never raises (unreadable backends return unknown); no Conductor CLI exposes it directly today.,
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
