"""Meta's answers (spec [ap:VXED27] §3): frozen dataclasses, JSON by ``asdict`` (``as_json``).

Every view carries its ``coverage`` (per source: a typed ``{state, since, ...}`` dict with ``state`` in
``ok`` · ``stale`` · ``silent`` · ``not_offered`` · ``absent`` · ``not_indexed`` · ``fresh`` · ``none_named`` ·
``unnoted``; ``incomplete: True`` with ``floor`` when OpenCode backfill has not reached the beginning; formatted for
humans by ``format_coverage``) and its ``problems``: UNKNOWN is a value, a dead source is coverage, and two sources
that disagree become a problem naming both, never a silent pick. ``unread(coverage)`` is the one reading of whether a
backend's session listing is incomplete or silent.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
from typing import Any

UNKNOWN = "UNKNOWN"
INCOMPLETE = "backfill incomplete"   # display prefix for an OpenCode coverage reading whose backfill has not finished
BACKENDS = ("claude", "opencode", "antigravity")
# H19 P5: Meta's closed machine vocabularies. A session's end, and a view's problem, is one of these codes; the
# English sentence beside it is display text and never a decision.
END_REASONS: tuple[str, ...] = (
    "fresh_socket_gone", "force_closed", "trimmed", "forgotten", "archived", "launch_failed", "no_native_id",
)
PROBLEM_CODES: tuple[str, ...] = (
    "conflicting_programs", "invalid_socket_handle", "invalid_program_handle", "duplicate_session_id",
    "missing_card", "card_unreadable", "registry_mismatch", "stale_source", "unknown_backend",
)


def problem_obj(code: str, detail: Any = None) -> dict[str, Any]:
    """One closed structured problem: ``{code, detail}`` and nothing else (H19 P5).

    ``code`` is one of ``PROBLEM_CODES`` (``ValueError`` otherwise); ``detail`` is an optional JSON value, held to a
    finite ``json.dumps`` (``TypeError``/``ValueError`` from an unserializable or NaN detail). A view's English problem
    sentence lives in ``detail['message']``; it is display text, never the machine identity.
    """
    if not isinstance(code, str) or code not in PROBLEM_CODES:
        raise ValueError(f"unknown problem code: {code!r}")
    if detail is not None:
        json.dumps(detail, allow_nan=False)
    return {"code": code, "detail": detail}


def _iso_utc(ts: Any) -> str:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool) and ts:
        return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return "?"


# @beacon[
#   id=engine-meta@coverage_entry,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Builds one typed per-source coverage dict ({state, since, optional why/fresh/incomplete/floor/never_read}) for Meta views so every caller decides from typed fields instead of status-sentence prefixes.,
# ]
def coverage_entry(state: str, *, since: float | None = None, why: str | None = None, fresh: bool = False,
                   incomplete: bool = False, floor: float | None = None, never_read: bool = False) -> dict:
    """One typed coverage reading: always carries ``state`` and ``since``; optional detail fields when applicable."""
    out: dict[str, Any] = {"state": state, "since": since}
    if why is not None:
        out["why"] = why
    if fresh:
        out["fresh"] = True
    if incomplete:
        out["incomplete"] = True
        out["floor"] = floor
    if never_read:
        out["never_read"] = True
    return out


def coverage_state(entry: Any) -> str | None:
    """The typed state of one coverage entry (``ok`` · ``stale`` · ``silent`` · ``not_offered`` · ``absent`` · …),
    else None."""
    return entry.get("state") if isinstance(entry, dict) else None


def is_silent(entry: Any) -> bool:
    """Whether one typed coverage entry reports its source silent (unreadable now or never read); ``not_offered`` is
    never silent."""
    return coverage_state(entry) == "silent"


def is_not_offered(entry: Any) -> bool:
    """Whether one typed coverage entry reports its feed not offered (non-blocking for other backends and listings)."""
    return coverage_state(entry) == "not_offered"


def is_incomplete(entry: Any) -> bool:
    """Whether one typed coverage entry marks its backend listing incomplete (backfill floor not yet reached)."""
    return isinstance(entry, dict) and bool(entry.get("incomplete"))


def format_coverage(entry: Any) -> str:
    """Human-readable sentence for one typed coverage entry; never used to decide state."""
    if not isinstance(entry, dict):
        return str(entry or "")
    state = str(entry.get("state") or "")
    why = entry.get("why")
    since = entry.get("since")
    if state == "ok":
        base = "ok: read now" if entry.get("fresh") else "ok"
    elif state == "stale":
        base = f"stale since {_iso_utc(since)}"
    elif state == "silent":
        if since is not None:
            base = f"silent since {_iso_utc(since)}: {why or '?'}"
        else:
            base = f"silent: {why or '?'}"
    elif state == "not_offered":
        base = f"not offered: {why}" if why else "not offered"
    elif state == "absent":
        base = f"absent: {why}" if why else "absent"
    elif state == "not_indexed":
        if why and str(why).startswith("not indexed"):
            base = str(why)
        else:
            base = f"not indexed: {why}" if why else "not indexed"
    elif state in ("fresh", "none_named", "unnoted"):
        base = str(why) if why else state
    else:
        base = f"{state}: {why}" if why else state
    if entry.get("incomplete"):
        floor = entry.get("floor")
        mark = (f"{INCOMPLETE} since {_iso_utc(floor)}: older sessions may be missing" if floor else
                f"{INCOMPLETE} (no floor recorded): older sessions may be missing")
        return mark if base == "ok" else f"{base}; {mark}"
    return base


# @beacon[
#   id=engine-meta@unread,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The backends (claude, opencode, antigravity) whose sessions an answer could not list whole (the reader contract: a lower bound, never none), read from typed coverage entries: state=='silent' or incomplete==True; state=='not_offered' stays non-blocking (never silent or incomplete). Empty: whole as far as its sources say. A reader that shows a program's members or a socket's sessions names them unread when this is not empty.,
# ]
def unread(coverage: dict | None) -> tuple:
    """(``claude``, ``opencode`` and/or ``antigravity``): the backends whose sessions this answer lists only in part;
    () when whole. A feed with state ``not_offered`` is non-blocking."""
    cov = coverage or {}
    return tuple(b for b in BACKENDS
                 if is_silent(cov.get(b)) or is_incomplete(cov.get(b)))


def source_silent(view_or_coverage, source: str, *, backend: str | None = None) -> bool:
    """Whether one named Meta coverage source is unreadable for this decision (one typed coverage reader).

    An Antigravity feed with state ``not_offered`` counts only when ``backend == 'antigravity'``; for every other
    backend or listing it stays non-blocking.
    """
    cov = getattr(view_or_coverage, "coverage", view_or_coverage)
    if not isinstance(cov, dict):
        return False
    if backend is None:
        backend = getattr(view_or_coverage, "backend", None)
    entry = cov.get(source)
    if is_silent(entry):
        return True
    return source == "antigravity" and backend == "antigravity" and is_not_offered(entry)


def any_silent(view_or_coverage, *, backend: str | None = None) -> bool:
    """Whether any coverage source needed by a Meta view was silent or stale (one typed coverage reader).

    An Antigravity feed marked ``not_offered`` counts only for an Antigravity session's own answer
    (``backend == 'antigravity'``). A Claude-only or OpenCode-only session answer (``backend in ('claude',
    'opencode')``) is not held by an Antigravity-only outage.
    """
    cov = getattr(view_or_coverage, "coverage", view_or_coverage)
    if not isinstance(cov, dict):
        return False
    if backend is None:
        backend = getattr(view_or_coverage, "backend", None)
    idx = cov.get("index")
    fresh = isinstance(idx, dict) and bool(idx.get("fresh"))
    for k, v in cov.items():
        if k == "index":
            continue
        if k == "antigravity" and backend in ("claude", "opencode"):
            continue
        st = coverage_state(v)
        bad = ("silent", "stale", "not_offered") if (k == "antigravity" and backend == "antigravity") else ("silent", "stale")
        if st in bad and (not fresh or not (isinstance(v, dict) and v.get("never_read"))):
            return True
    return False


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
    lifecycle_state: str | None = None
    lifetime_class: str = "unknown"
    phase: str = "unknown"
    state_at: float | None = None
    state_source: dict | None = None
    end_reason: str | None = None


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
    # its lifetime class ([ap:E7O4O0] §3.1, ``vocab.class_of``): job · conductor · manager · standing · base, as its start
    # stamped it; ``unknown`` for a session born before the stamp or by a creator that passes none (held, never reaped)
    lifetime_class: str = "unknown"
    lifecycle_state: str | None = None
    state_at: float | None = None
    state_source: dict | None = None
    closed_at: float | None = None
    ended_at: float | None = None
    end_reason: str | None = None
    decider: dict | None = None
    phase: str = "unknown"
    parent: str | None = None
    kind: str | None = None
    recency: float | None = None
    title: str | None = None
    accounting_owner: str | None = None
    watched_count: int = 0
    assessment: dict | None = None
    # W1-F2b: its own Conductor tenure row (``{"role", "scope", "number", "sub_ordinal", "current"}``) when the
    # registry binds it, else None; ``is_conductor`` is the typed identity (a Conductor's fork stays false and keeps
    # its base's number). ``current`` is registry order (the program's newest bound number), never liveness.
    tenure: dict | None = None
    is_conductor: bool = False
    # W1-F2b: the typed fork source its launch facts carry (``conductor`` for a Conductor's own fork); None otherwise.
    # Display consumers use it to keep a self-fork out of the Conductor slot without promoting or guessing.
    fork_source: str | None = None
    # P3b: the card/1 facts Meta projects for display and the Switchboard, strictly additive. An OpenCode row's card
    # carries no context group (``engine.meta.opencode.card_of``), so ``context`` is None there.
    generation: int | None = None
    account: dict | None = None
    manager_session: str | None = None
    display: dict | None = None
    prompt_drift: list[str] | None = None
    context: dict | None = None
    # the typed fork birth boundary Room projects from the session row (W4-E); None unless a fork stamp names it
    fork_at: float | None = None
    # W6-Engine-Typed (§6.3): the seven typed meta_sessions columns every Room/SessionView reader projects, all with
    # safe defaults for a row read before the cutover (0/None: no card, no job root, no location, no seat role)
    has_card1: int = 0
    job_root_ap: str | None = None
    worktree_path: str | None = None
    repo_root: str | None = None
    seat_role_id: str | None = None
    record_dock_uuid: str | None = None
    assignment_purpose: str | None = None
    # W5-B.6 + W5-B.8: lightweight display facts and typed model/provider/agent, projected without private index reads.
    model: dict | None = None
    provider: str | None = None
    agent: str | None = None
    archived: bool = False
    forgotten: bool = False
    # Native conversation identity is an indexed source fact, independent of the display card.
    native_session_id: str | None = None


def session_model(value) -> dict | None:
    """Project the stored model fact into Room's typed reference; absent fields stay unknown."""
    if isinstance(value, dict):
        name = value.get("id") or value.get("modelID")
        provider = value.get("provider") or value.get("providerID")
        variant = value.get("variant")
    elif isinstance(value, str) and value:
        reference, mark, variant = value.partition("#")
        provider, sep, name = reference.partition("/")
        if not sep:
            name, provider = provider, None
        variant = variant if mark else None
    else:
        return None
    if not isinstance(name, str) or not name:
        return None
    return {"id": name, "provider": provider if isinstance(provider, str) and provider else None,
            "variant": variant if isinstance(variant, str) and variant else None}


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
    status: str                   # sealed · paused · running · waiting · halted · done · UNKNOWN (rules.program_status)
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
    # None (a full program; updated quick_state's time, U04), card: {state, at, text, owed, resumed_at, seal_request,
    # purpose, progress} | None (the card's eight-key reading, even without Result), resumed_at: its resume stamp whatever its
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
    # Optional same-snapshot member details for program(sessions=True); members keeps its legacy session-ID tuple.
    session_views: tuple[SessionView, ...] = ()
    turn_live: bool | None = None
    quiet_since: float | None = None
    active_sessions: tuple[str, ...] = ()
    card_summary: dict | None = None
    work_facts: dict = field(default_factory=lambda: {
        "qualifying_units": [], "latest_at": None, "active_qualifying": False, "coverage": "unknown"})
    clock_passes: dict = field(default_factory=lambda: {
        "passes": [], "latest": None, "running": None, "excluded_towers": [], "coverage": "unknown"})
    # W6-Engine-Typed (§6.2): the eight typed meta_programs columns (durable meta_program_truth overlaid by index
    # put_program) and the program's typed policy authority row's body, read only after the engine_typed cutover
    sensitivity_class: str = "standard"
    job_ap: str | None = None
    card_node_uuid: str | None = None
    working_notes_uuid: str | None = None
    skyview_ap: str | None = None
    brief_ap: str | None = None
    project_map_ap: str | None = None
    source_commit: str | None = None
    config: dict | None = None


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
