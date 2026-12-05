"""Meta's answers (spec [ap:VXED27] §3): frozen dataclasses, JSON by ``asdict`` (``as_json``).

Every view carries its ``coverage`` (per source: ``ok`` · ``stale since T`` · ``silent``) and its ``problems``:
UNKNOWN is a value, a dead source is coverage, and two sources that disagree become a problem naming both, never a
silent pick. An answer that lists sessions from Meta's index (a program's members, a socket's sessions, the overview)
also says in its OpenCode coverage when the index's OpenCode history does not reach the beginning: ``backfill
incomplete since F`` (every session last updated since F is indexed, older ones may be missing), or with no floor when
none is recorded; alone when the feed reads ok, after ``; `` otherwise. ``unread(coverage)`` is the one reading of it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

UNKNOWN = "UNKNOWN"
INCOMPLETE = "backfill incomplete"   # an OpenCode coverage reading: the index's history does not reach the beginning


# @beacon[
#   id=engine-meta@unread,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The backends whose sessions an answer could not list whole (the reader contract: a lower bound, never none): those its coverage reads silent, and OpenCode while Meta's index does not hold that backend's whole history (backfill incomplete since its floor). Empty: whole as far as its sources say. A reader that shows a program's members or a socket's sessions names them unread when this is not empty.,
# ]
def unread(coverage: dict | None) -> tuple:
    """(``claude`` and/or ``opencode``): the backends whose sessions this answer lists only in part; () when whole."""
    cov = coverage or {}
    return tuple(b for b in ("claude", "opencode")
                 if str(cov.get(b, "")).startswith("silent") or INCOMPLETE in str(cov.get(b, "")))


@dataclass(frozen=True)
class Reading:
    """A state read from a backend at a time: busy · waiting · idle · ended · UNKNOWN."""
    value: str = UNKNOWN
    at: float | None = None


@dataclass(frozen=True)
class SocketSession:
    id: str
    backend: str
    kind: str | None
    state: str
    started: float | None


@dataclass(frozen=True)
class SessionView:
    id: str
    backend: str
    place: str
    role: str | None
    program: str | None
    conductor: str | None
    started_by: str | None
    socket: str | None
    line: str | None
    leg: int | None
    state: Reading
    started: float | None
    launcher: str | None
    holds: str | None
    problems: tuple = ()
    coverage: dict = field(default_factory=dict)
    # the registry number of its Conductor (its own for a program's Conductor), ``rules.conductor_number``; None unknown
    conductor_n: int | None = None


@dataclass(frozen=True)
class SocketView:
    handle: str
    program: str | None
    line: str | None
    leg: int | None
    status: str
    heading: str | None
    result: str | None
    dispatched: float | None
    started: float | None
    landed: float | None
    worker: str | None
    sessions: tuple = ()          # SocketSession, newest first
    problems: tuple = ()
    coverage: dict = field(default_factory=dict)
    marker: str | None = None     # its newest marker line as ‹line›:‹heading› (a second landing on one socket moves it)
    human: str | None = None      # the landed Result section's own `For the human →` pointer, [ap:…]


@dataclass(frozen=True)
class RunningLeg:
    line: str | None
    leg: int | None
    socket: str
    worker: str | None
    since: float | None


@dataclass(frozen=True)
class ProgramView:
    handle: str
    name: str | None
    kind: str
    promoted: dict | None
    status: str                   # sealed · paused · running · halted · done · UNKNOWN (rules.program_status)
    launched_by: str | None
    conductor: dict | None        # {session, number, state} | None
    tenures: tuple = ()           # {number, session, state, live}
    lines: tuple = ()             # {name, legs: [{socket, leg, status, worker, dispatched, started, landed}]}
    running: tuple = ()           # RunningLeg: a list, never one guess (seven lines running give seven)
    support: tuple = ()
    members: tuple = ()           # session ids
    shape: dict | None = None
    problems: tuple = ()
    coverage: dict = field(default_factory=dict)
    version: int = 0
    # the root's records a ring reads (R7 of [ap:2QSGA4]), eleven keys: {quick: {state, result, question, updated} |
    # None (a full program; updated quick_state's time, U04), card: {state, at, text, owed, resumed_at, seal_request} |
    # None (the 📇 card's Result part and its typed seal request), resumed_at: the 📇 card's resume stamp whatever its
    # Result (U03: a resume ends a pause in every card state), seal: the root's seal pointer, pause: Dan's pause record
    # as the root holds it (rules.pause_record: None, the record, or {problem}), pause_dropped: a pause record the root
    # lost without an unpause (rules.pause_dropped), why: [a record unread], read_at, and U04's three readings
    # ([ap:06TT8A] §6.1, rules.program_records then rules.finish_records): waits and milestones, each an envelope
    # {items, coverage: {state: ok · stale · unknown · conflict · not_read, since, why, sources}, revision, read_at},
    # and stop: {since, stops, last_at, anchor, identity, ended} | None (no stop recorded)}; None until the step has
    # read the root (the three readings with it). A list whose coverage is not ok is never "nothing" (rules.open_waits)
    records: dict | None = None
    # its lifecycle from the seal records (R8 of [ap:R8L9XH], rules.lifecycle): {sealed: completed | stopped | None,
    # seal, sealed_at, seal_requested: {by, at, why, fulfilled} | None, problems}
    lifecycle: dict | None = None
    # what it is doing now ([ap:JRXE4M], rules.program_activity): sealed · working · waiting · resting · no live
    # Conductor · UNKNOWN; a reading, never stored
    activity: str | None = None
    # its pause (U03, [ap:2UPBBM] §5.2, rules.pause_now): None (never paused) · {unknown: why} (its record cannot be
    # read; status UNKNOWN) · {in_force, since, by, via, why, ref, ended: None | {by: unpause | seal | resume | work,
    # at}}, times in epoch seconds; while in force status reads paused and it adds underlying, the status the same
    # facts give unpaused (a halted one keeps its question in view). Read, never stored
    pause: dict | None = None


@dataclass(frozen=True)
class ProgramCard:
    handle: str
    name: str | None
    kind: str
    status: str
    conductor: dict | None
    running: tuple = ()
    version: int = 0


@dataclass(frozen=True)
class Overview:
    programs: tuple = ()
    outside: dict = field(default_factory=dict)   # {managers, standing, jobs, unplaced}: session ids
    coverage: dict = field(default_factory=dict)


@dataclass(frozen=True)
class ChangeEvent:
    id: int
    kind: str
    at: float
    program: str | None
    session: str | None
    subject: str | None
    facts: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Changes:
    cursor: int
    events: tuple = ()
    touched: tuple = ()
    reset: bool = False


def as_json(view: Any) -> Any:
    """A view (or a list of them) as plain JSON data."""
    if isinstance(view, (list, tuple)):
        return [as_json(v) for v in view]
    return asdict(view)
