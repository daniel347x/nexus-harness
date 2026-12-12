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
``oc_seat.wait_phase`` (a waiter's fresh observation) and Meta's step and fresh reads (``feeds.ServerOpenCode.card``)
alike. A read that raises a 404 (``status`` 404) means the session is gone. Pure: no I/O of its own.

**The card** (P3 [ap:Y1I5DT] E2.1): the observation carries its ``card/1`` (``Observation.card``), built with
``session_card``'s constructors, the decision written as the card's facts so that ``session_card.phase(card)`` reads the
same phase (a turn its closing marker or newest assistant message ended on an error is ``attention``, its outcome
``failed`` or ``interrupted``, as ``oc_seat._turn_end`` reads it). Meta's step stores it as the session row's
``facts.card1``, the one stored form W1's OpenCode adapter reads (``session_card.from_meta_row``).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import time

import session_card

from . import rules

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
    card: dict | None = field(default=None, compare=False)   # its card/1, this decision's facts (None: no id to name)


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
#   comment=OpenCode card writer's single observation decision and card/1 builder: lazily reads session record (None on 404), active membership, inbox, newest messages, and location shells to return gone (404 only), running (owned execution), waiting (pending input, running shell, or owned watch), done (all empty plus closing idle witness), attention (closing turn error or pre-input fault), or unknown (failed work read or missing witness). Archive stays a separate fact.,
# ]
def observe(session: dict | None, *, active: bool, inbox, messages, shells, watched=None,
            now: float | None = None, sid: str | None = None) -> Observation:
    """One OpenCode session's phase from its native facts (see the module). ``session`` is its record (None: the
    service answered 404); ``active``: its id is in the active map; ``inbox``, ``messages`` and ``shells`` are
    callables reading its inbox, its history (oldest first; its newest messages suffice) and its own location's running
    shells, each made only when the decision needs it; ``watched`` (optional) counts the Switchboard watches it owns, a
    wait it holds. ``sid`` names the session when its record cannot (a 404). The answer carries its ``card/1``."""
    now = time.time() if now is None else now
    seen = _decide(session, active=active, inbox=inbox, messages=messages, shells=shells, watched=watched, now=now)
    return replace(seen, card=card_of(seen, session, sid=sid, now=now))


def _decide(session, *, active, inbox, messages, shells, watched, now) -> Observation:
    """``observe``'s decision, in its order: the module's rules, one return each."""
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


# ------------------------------------------------------------------------------------------------ the card (E2.1)

_IDLE_WORK = {"coverage": "complete", "running": 0, "wake": "none", "pending_inputs": 0, "native_idle": True}


def _error_text(err) -> str | None:
    """One OpenCode error object (an assistant message's, or the idle marker's own) in one line; None for none."""
    if not err:
        return None
    if not isinstance(err, dict):
        return " ".join(str(err).split())[:300]
    words = " ".join(str(err.get("message") or "").split())
    return (f"{err.get('type') or 'error'}" + (f" {err['status']}" if err.get("status") else "")
            + (f": {words[:300]}" if words else ""))


def outcome(history: list | None) -> tuple[str | None, str | None]:
    """How the newest turn ended → (``episode.outcome``, its error in words), read as ``oc_seat._turn_error`` reads it
    (``test_meta_card1_phase`` pins the two equal): the error on the newest assistant message, else the closing idle
    marker's own, else the marker's outcome ``failed``. With an error: ``failed``, or ``interrupted`` when the marker
    says OpenCode interrupted the turn. Without one: ``succeeded`` when the marker says so, else ``unknown``. No
    closing marker: (None, None)."""
    if not history or _kind(history[-1]) != "idle":
        return None, None
    marker = history[-1]
    said = marker.get("outcome")
    said = str(said.get("type") or said) if isinstance(said, dict) else str(said or "?")
    newest = next((m for m in reversed(history) if _kind(m) == "assistant"), None)
    text = (_error_text((newest or {}).get("error")) or _error_text(marker.get("error"))
            or ("OpenCode reported that the turn failed" if said == "failed" else None))
    if text:
        return ("interrupted" if said == "interrupted" else "failed"), text
    return ("succeeded" if said == "succeeded" else "unknown"), None


def _groups(seen: Observation, now: float) -> dict:
    """The decision as ``card/1``'s groups (P2 [ap:DSXMTG] §3.2), so that ``session_card.phase`` reads ``seen.phase``.
    OpenCode has no process (``none``); a session whose first input is being sent is ``starting``."""
    idle = {"state": "idle", "started_by": "input"}
    process = {"state": "none", "ready": True}
    if seen.phase == "gone":
        return {"process": {"state": "none"}, "forgotten": {"at": now, "decider": session_card.decider("unknown")}}
    if seen.phase == "running":
        return {"process": process, "turn": {"state": "in_progress", "started_by": "input"},
                "episode": {"state": "open"}, "work": {"native_idle": False}}
    history = seen.messages
    if seen.pending:                                        # an input no execution owns yet (its history unread)
        return {"process": process, "turn": idle, "work": {"pending_inputs": len(seen.pending)}}
    if history is None:                                     # a work read failed before the history (unknown)
        return {"process": process, "turn": idle, "work": {}}
    if not history:                                         # no input ever: starting within its grace, else attention
        if seen.phase == "starting":
            return {"process": {"state": "starting", "ready": False}, "turn": idle, "episode": {"state": "none"},
                    "work": _IDLE_WORK}
        return {"process": process, "turn": idle, "episode": {"state": "none"}, "work": _IDLE_WORK,
                "faults": [{"code": "never_started", "detail": seen.reason}]}
    if seen.witness is None:                                # it left active with no closing marker: its close unknown
        return {"process": process, "turn": {"state": "unknown"}, "episode": {"state": "unknown"},
                "work": {"pending_inputs": 0}}
    said, error = outcome(history)
    last = next((m.get("id") for m in reversed(history) if _kind(m) == "user"), None)
    episode = {"state": "closed", "input": last, "outcome": said}
    faults = [{"code": "terminal_error", "detail": error}] if error else []
    if seen.shells is None:                                 # its shells unread: work unknown
        return {"process": process, "turn": idle, "episode": episode, "work": {"pending_inputs": 0},
                "faults": faults}
    tasks = [{"id": str(sh.get("id") or "?"), "state": "running"} for sh in seen.shells]
    work = {**_IDLE_WORK, "tasks": tasks, "running": len(tasks),
            "wake": "pending" if (seen.phase == "waiting" and not tasks) else "none"}   # a watch it owns wakes it
    return {"process": process, "turn": idle, "episode": episode, "work": work, "faults": faults}


def _model_ref(raw) -> tuple[str | None, str | None]:
    """One native model reference as (``provider/model``, variant): OpenCode's ``{providerID, id, variant}`` dict
    (a message's or a session's own) or a ``provider/model`` string; anything else reads (None, None)."""
    if isinstance(raw, dict):
        provider, model = raw.get("providerID"), raw.get("id") or raw.get("modelID")
        name = (f"{provider}/{model}" if isinstance(provider, str) and provider
                and isinstance(model, str) and model else model if isinstance(model, str) and model else None)
        variant = next((raw[key] for key in ("variant", "effort")
                        if isinstance(raw.get(key), str) and raw[key]), None)
        return name, variant
    return (raw, None) if isinstance(raw, str) and raw else (None, None)


def _message_ref(message: dict) -> tuple[str | None, str | None]:
    """One assistant message's own model and level: its native ``model`` object, else the message's public
    ``providerID``/``modelID`` fields (its own ``variant``/``effort``; never its message ``id`` as a model name)."""
    native = message.get("model")
    if native is not None:
        return _model_ref(native)
    provider, model = message.get("providerID"), message.get("modelID")
    name = (f"{provider}/{model}" if isinstance(provider, str) and provider
            and isinstance(model, str) and model else model if isinstance(model, str) and model else None)
    variant = next((message[key] for key in ("variant", "effort")
                    if isinstance(message.get(key), str) and message[key]), None)
    return name, variant


def _display(seen: Observation, session: dict, labels: dict) -> dict | None:
    """The session's five-key display: its directory, the newest assistant turn's own model and level (the session's
    stamped model before any answer, or while a turn is live), and OpenCode's two unstated facts, or None."""
    cwd = session.get("directory") if isinstance(session.get("directory"), str) and session.get("directory") else None
    model = effort = None
    answered = False
    for message in reversed(seen.messages or ()):
        if isinstance(message, dict) and (message.get("type") == "assistant" or message.get("role") == "assistant"):
            model, effort = _message_ref(message)
            answered = True
            break
    if not answered:
        model, effort = _model_ref(session.get("model"))
        if model is None:
            model, effort = _model_ref(labels.get("model"))
        if effort is None:
            effort = next((value for value in (labels.get("variant"), session.get("variant"))
                           if isinstance(value, str) and value), None)
    if cwd is None and model is None and effort is None:
        return None
    return {"cwd": cwd, "actual_model": model, "actual_effort": effort,
            "workflowy_ready": None, "quota_halt": None}


def card_of(seen: Observation, session: dict | None, *, sid: str | None, now: float) -> dict | None:
    """``seen`` as one ``card/1`` (Program Core is its writer; the store's version and identity are the reader's
    overlay, ``session_card.from_meta_row``); None when nothing names the session. Its class is the stamped one; an
    unstamped session the one Manager test classifies as a Manager (``rules.is_manager``: its agent and no ownership
    stamp, never a title) is ``manager`` (P3 rev 2.5 E2.1, B5), as the watch's ``items.detail_of`` reads it. A card over
    16 KiB keeps its identity and drops its labels. Its display carries the session's directory and the newest
    assistant turn's own model and level; before any answer, or while a turn is live, the session's stamped model."""
    session = session if isinstance(session, dict) else {}
    sid = session.get("id") or sid
    if not sid:
        return None
    labels = session.get("metadata") if isinstance(session.get("metadata"), dict) else {}
    role = labels.get("seat_role") or labels.get("role")
    identity = {"program": labels.get("program"), "socket": labels.get("socket"),
                "parent": session.get("parentID") or labels.get("parent_seat"), "role": role,
                "agent": labels.get("agent")}
    lifetime = session_card.lifetime_class(labels, role)
    if lifetime == "unknown" and rules.is_manager(session):   # B5: no launcher stamps an OpenCode Manager
        lifetime = "manager"
    built = dict(id=sid, runtime="opencode", native_id=sid, generation=None,
                 lifetime_class=lifetime, identity=identity,
                 schedule={"coverage": "complete"}, store={"kind": "engine", "identity": None}, updated_at=now,
                 display=_display(seen, session, labels),
                 **_groups(seen, now))
    try:
        return session_card.card(labels=labels, **built)
    except ValueError:
        return session_card.card(labels={}, **built)
