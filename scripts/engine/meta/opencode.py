"""Program Core's OpenCode card writer: its one decision ([ap:E7O4O0] §2.5, U05 [ap:DJYJQ4]).

OpenCode has no per-session process: one service owns every session, and Program Core's reader is the one observer
that writes an OpenCode session's card (Meta's session row). Its phase word is one function of four native facts:

- *an owned execution*: the session's id in the service's ``active`` map → ``running``;
- *a pending input*: an input in the session's inbox that no execution owns yet → ``waiting``;
- *a running shell*: a background shell the session's own location runs under its id → ``waiting``;
- *the episode's terminal witness*: the typed ``idle`` message closing the last execution, with its outcome.

A session is ``done`` (its work positively empty, its episode closed) only when all three work reads say so. A work
read that cannot be made reads ``unknown``, never idle; a session whose last execution left ``active`` with no closing
witness reads ``unknown`` too (its episode's close is unknown). A session with no accepted input is never started, not
done (``starting`` within the launch grace, else ``attention``). Archive is a separate fact and never absence: only the
service's 404 is ``gone``.

``observe`` takes the reads as callables, so a caller reads only what the decision needs, in the order it needs it:
``oc_seat.wait_phase`` (the fresh observation every waiter and Meta's turn end make through this code) and any batch
observer alike. A read that raises a 404 (``status`` 404) means the session is gone. Pure: no I/O of its own.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import time

UNSENT_GRACE = 120.0       # seconds a session with no message yet reads starting: its first input is being sent
GONE = "the OpenCode server no longer has this session (deleted?); nothing more will happen there"


@dataclass(frozen=True)
class Observation:
    """One observation of an OpenCode session: its phase word and the facts it rests on (None: not read)."""
    phase: str                                  # running · waiting · done · starting · attention · unknown · gone
    reason: str = ""
    archived: bool = False                      # the service's archive timestamp: a fact beside the phase, never gone
    execution: bool | None = None               # its id in the active map
    pending: list | None = None                 # its inbox (inputs no execution owns yet)
    shells: list | None = None                  # its own running background shells
    messages: list | None = None                # its history as read (None while an execution or an input decided)
    witness: dict | None = field(default=None)  # the typed idle message that closed its last execution


def _gone(error) -> bool:
    return getattr(error, "status", None) == 404


def _why(error) -> str:
    status = getattr(error, "status", None)
    if status is not None:
        return f"{status} {getattr(error, 'tag', '') or ''}".strip()
    text = str(error).splitlines()[0][:160] if str(error) else ""
    return text or type(error).__name__


def _kind(message) -> str:
    return str((message or {}).get("type") or "?")


# @beacon[
#   id=engine-meta-opencode@observe,
#   slice_labels=opc-seat-lifecycle,opc-opencode-sessions,opc-program-core,
#   kind=ast,
#   comment=The OpenCode card writer's one decision (E7O4O0 §2.5): from the session record (None: 404), its active membership and three injected reads (inbox, history, its location's shells) → Observation: gone only on 404; archive a separate fact; running on an owned execution; waiting on a pending input or a running shell; done only when all three work reads say empty and the newest message is the closing idle witness; unknown when a work read fails or the last execution left active without its witness; starting/attention before any input. Reads are made lazily in that order.,
# ]
def observe(session: dict | None, *, active: bool, inbox, messages, shells, watched=None,
            now: float | None = None) -> Observation:
    """One OpenCode session's phase from its native facts (see the module). ``session`` is its record (None: the
    service answered 404); ``active``: its id is in the active map; ``inbox``, ``messages`` and ``shells`` are
    callables reading its inbox, its history (oldest first) and its own location's running shells, each made only when
    the decision needs it; ``watched`` (optional) counts the Switchboard watches it owns, a wait it holds."""
    if session is None:
        return Observation("gone", GONE)
    archived = bool(isinstance(session.get("time"), dict) and session["time"].get("archived"))
    if active:
        return Observation("running", "", archived, execution=True)
    try:
        pending = list(inbox() or [])
    except Exception as error:  # noqa: BLE001 — an inbox that cannot be read is never an empty one
        if _gone(error):
            return Observation("gone", GONE)
        return Observation("unknown", f"its inbox could not be read ({_why(error)}); never assuming idle", archived,
                           execution=False)
    if pending:
        return Observation("waiting", f"{len(pending)} input(s) pending in its inbox; no execution owns them yet",
                           archived, execution=False, pending=pending)
    try:
        history = list(messages() or [])
    except Exception as error:  # noqa: BLE001
        if _gone(error):
            return Observation("gone", GONE)
        return Observation("unknown", f"its history could not be read ({_why(error)})", archived, execution=False,
                           pending=pending)
    if not history:
        created = (session.get("time") or {}).get("created")
        now = time.time() if now is None else now
        if isinstance(created, (int, float)) and not isinstance(created, bool) and created > 0 \
                and (now - created / 1000.0) < UNSENT_GRACE:
            return Observation("starting", "created; its first message is being sent", archived, execution=False,
                               pending=pending, messages=history)
        return Observation("attention", "no input was ever sent to this session", archived, execution=False,
                           pending=pending, messages=history)
    if _kind(history[-1]) != "idle":
        return Observation("unknown", "its execution left the active set and no closing idle marker is written yet: "
                           "its episode's close is unknown", archived, execution=False, pending=pending,
                           messages=history)
    try:
        running = list(shells() or [])
    except Exception as error:  # noqa: BLE001 — fail closed: never assume done when shells cannot be read
        if _gone(error):
            return Observation("gone", GONE)
        return Observation("unknown", f"its background shells could not be read ({_why(error)}); never assuming done",
                           archived, execution=False, pending=pending, messages=history, witness=history[-1])
    if running:
        return Observation("waiting", "", archived, execution=False, pending=pending, shells=running,
                           messages=history, witness=history[-1])
    held = watched() if watched is not None else 0
    if held > 0:
        return Observation("waiting", f"idle, waiting on {held} open Switchboard watch(es): the Switchboard wakes it",
                           archived, execution=False, pending=pending, shells=running, messages=history,
                           witness=history[-1])
    return Observation("done", "", archived, execution=False, pending=pending, shells=running, messages=history,
                       witness=history[-1])
