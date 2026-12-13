"""Meta, the engine's read model (spec [ap:VXED27] Part A, §3–§9): five questions about every session and program,
answered from one place, and the engine's one look at the change feeds.

What a caller learns:

    from engine.meta import Meta, NoSuchProgram, NoSuchSession, NoSuchSocket
    meta = Meta(store, seats)              # Meta.open(seats=…) on the live store; Meta.reader() never writes it
    meta.session(id=None)   -> SessionView # None: the calling session (CC_CONTEXT_EXECUTION_ID / OPENCODE_SESSION_ID)
    meta.sessions(ids, *, fresh=False) -> {id: SessionView}   # question 1 for many at once: the index, read once
    meta.socket(handle)     -> SocketView  # the leg on this socket and every session ever on it
    meta.program(handle, *, shape=False, fresh=False) -> ProgramView
    meta.overview()         -> Overview    # every program as a card, and every session outside programs
    meta.changes(since=None)-> Changes     # journal events after a cursor, and what to ask again
    meta.step(now)          -> {did, errors}   # the keeper's: the one look (§6); not part of a caller's interface
    meta.backfill(now)      -> {did, errors, …} # oc.sh meta backfill: the step's history drain, now; likewise

Invariants (part of the interface): one answer per question, from the rules (``meta.rules``, the authority table);
sources that disagree become a ``problem`` naming both, never a silent pick; UNKNOWN is a value and every view lists
its ``coverage`` (a silent backend is never idle, gone or live for ever); state is a ``Reading`` with its time; a
singular question never guesses (``running`` is a list); cost follows the answer (the index, or ``fresh=True``'s cold
read of one program's sources); **read-only**: the five questions never write anything. ``step`` writes Meta's
``meta_*`` tables and journal kinds, then delegates watch intake to Seats after each commit. ``backfill`` writes only
the session rows the index lacks and the history's two
cursor rows, and nothing here writes Workflowy or starts, steers or stops a session.
Errors: ``NoSuchProgram`` · ``NoSuchSession`` · ``NoSuchSocket``, only when no source has the handle; a dead source
is coverage, never an exception. **A listing is whole only when its coverage says so:** an answer that lists sessions
from the index (``program(p).members``, ``socket(s).sessions``, the overview) carries ``backfill incomplete`` in its
OpenCode coverage until the index's record (``HISTORY``) says a read reached the beginning of OpenCode's list;
``unread(view.coverage)`` names the backends a reader must then show as a lower bound, never none. The step fills that
history itself (``_backfill``): the older pages a read left, or the whole list while the index is not known whole,
drain a few a pass as history (never announced), the record's floor lowering as they go to "0" at the list's end.
Likewise a leg's status: an open leg whose status was never taken from its socket's note (a row an earlier engine
indexed, a leg read from a listing) is still listed, its answer's ``legs`` coverage saying it may have landed, until the
step reads its note (``_rehydrate``, a few a pass, never announced) or a fresh read does.

What it hides: the feeds and their cursors (``feeds``), the index (``index``), the ownership ladder and the other rules
(``rules``), the fold, its renderers and the Library export (``fold``, ``render``, ``export``).

How a command-line reader asks Meta (the reader contract, M1a; every reader moved onto Meta follows it):
- **The opener:** ``oc_meta.open_meta()`` (the live store read-only, never written; with no store yet every answer is
  read fresh from the sources); from inside a running event loop, ``await oc_meta.program_now(p)`` (``program(p,
  fresh=True)`` on a thread: the records adapter runs each Workflowy read in a loop of its own).
- **A program's members, to show:** ``oc_meta.members(handles)`` (``program(p).members`` on a worker thread, with the
  programs it could not answer whole: a lower bound, never none), each member then read by id from the reader's own
  records (NOW, telemetry, the doorbells, search); a socket's sessions likewise through ``oc_meta.on_sockets(handles)``
  (``socket(s).sessions``; only an ``[ap:…]`` handle names any).
- **Many sessions' states, to show:** ``meta.sessions(ids)``, one batch (the holders and the coverage read once),
  never one ``session(s)`` per session; an id the index lacks reads UNKNOWN, never idle (the snapshot).
- **Index or fresh:** a reader that only shows (a listing, a card, a report) reads the index (``program(p)``,
  ``session(s)``, ``sessions(ids)``, ``socket(s)``, ``overview()``: what the keeper's last pass saw, with its coverage);
  a reader that acts on the answer (sends, starts, hands over, refuses, deletes) reads ``fresh=True`` (``program_now``
  from async code; ``sessions(ids, fresh=True)`` for its sessions' busy now).
- **The acting answer:** the Conductor a caller acts on is ``rules.acting_conductor(view)``: the view's own
  ``conductor`` (decided by ``rules.conductor_now``, R9 as amended in [ap:S0QDQS]), or why there is none (UNKNOWN
  while the newest bound row's backend cannot be read; nobody home); a caller holding its own registry rows maps it with
  ``rules.acting_row(view, rows)``. No reader keeps a rule of its own over the tenures.
- **The test seam:** each rewired reader is tested at least once through the real Meta on in-memory adapters
  (``test_engine_meta.meta_over``), never a stubbed answer alone; the conftest fence ``_no_live_meta`` refuses
  ``oc_meta.open_meta`` in every test, so a test hands the reader its ``meta_over`` (patching ``open_meta``).

Imports: the Store and Meta's own modules (§2, guard §9), plus the exact P3 owner seams in ``META_IMPORT_SEAMS``.
It reads Seats through ``holder()`` on the object it is handed, and live sources through the feeds' lazy readers.
"""
from __future__ import annotations

import copy
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
import re as _re
import sqlite3
import time
import tomllib
from typing import Any, Mapping, Sequence

from anchor_ids import ap_core, canonical_ap as ap_canonical, own_ap, try_parse_handle
import oc_stamp
import session_card
import session_kinds
from session_ids import parse_session_id
from workflowy_invocation import WorkflowyUnreachable, missed_since, pass_mark

from ..store import PROG_KINDS, SEATS_KINDS, ProgConflict, ProgNotMigrated, Store
from . import feeds as _feeds
from . import index, items as watch_items, kinds, records as record_kinds, rules, vocab
from . import closes as close_state
from .holds import decider
from .views import (INCOMPLETE, UNKNOWN, ChangeEvent, Changes, Overview, ProgramCard, ProgramView, Reading,
                    RunningLeg, SessionView, SocketSession, SocketView, any_silent, as_json, coverage_entry,
                    coverage_state, format_coverage, is_incomplete, is_not_offered, is_silent, problem_obj,
                    source_silent, unread)

__all__ = ["Meta", "NoSuchProgram", "NoSuchSession", "NoSuchSocket", "MetaLegConflict", "MetaLegStaleEpisode",
           "SessionView", "SocketView", "ProgramView",
           "Overview", "Changes", "Reading", "any_silent", "as_json", "coverage_entry", "coverage_state",
           "format_coverage", "is_incomplete", "is_not_offered", "is_silent", "source_silent", "unread"]

FEEDS = ("claude", "opencode", "antigravity", "workflowy")
BACKENDS = ("claude", "opencode", "antigravity")   # the session feeds, each read through its own adapter
# The antigravity feed while the host does not offer it (``feeds.FeedUnsupported``: a host that predates
# antigravity_feed, no adapter, or a store whose keeper never read it): its cursor row says why, and every answer's
# coverage reads it ``not offered``, never ``silent``, so a check that holds on any silent source decides as before.
NOT_OFFERED = "not offered"
# meta_cursors' row for the OpenCode history: its cursor is the floor (ms) since which the index holds every OpenCode
# session ("0": from the beginning; NULL or no row: not known, so incomplete). The feed's own record, never a source.
HISTORY = "opencode.history"
# meta_cursors' row for the drain of the OpenCode list's older pages (_backfill): its cursor is JSON {token, stop,
# below} while one is held, NULL when none is. The feed's own record, never a source.
BACKFILL = "opencode.backfill"
STALE_AFTER = 300.0          # the keeper's heartbeat older than this: every answer's coverage reads stale (D0 §13.2)
FRESH_PER_PASS = 1           # programs first seen, read from their records, per pass at most (live: ~1-3 s each)
FRESH_NOTES = 12             # a cold program() reads at most this many open legs' socket notes (those whose status is
                             # still their title's first, then newest first)
LEG_NOTES_PER_PASS = 3       # open legs whose status is still their title's, read from their socket's note per pass at
                             # most (_rehydrate; live: two daemon calls each)
MIRROR_OBSERVE_PER_PASS = 2  # active unsealed open-tenure program roots polled round-robin per pass at most
                             # (_observe_mirror_roots; journal-changed roots are already observed by _records)
INPUT_READS_PER_PASS = 40    # OpenCode sessions whose new inputs are read per pass at most (the rest next pass)
LINK_DEPTH = 8               # parent links the ladder's builder follows (_owners); real chains are one to three deep
OPEN_LEGS = ("dispatched", "running")
# a turn end's phase: done · attention · failed (it ended on an error its backend recorded: [ap:Q6S2S2]) · waiting · gone
ENDED_PHASES = {"done": "done", "attention": "attention", "failed": "failed", "waiting": "waiting", "gone": "gone"}
UNREAD = "unread"            # a turn end whose phase could not be read (UNKNOWN): it reads UNKNOWN and is read again
# W4-E LG-106: the records batch read failed. Distinct from ``None`` (the port's class offers no ``seals``, so the
# per-row ``port.seal`` fallback is preserved for test doubles), and never swallowed into ``ProgNotMigrated``.
_SEALS_FAILED = object()
_UNSET = object()            # W4-E: ``Meta.programs(seals=…)`` not supplied (probe the records port myself)


def _standing_role_names(path=None) -> tuple[str, ...]:
    """Read declared standing-role names without importing control code or duplicating Seats validation."""
    where = Path(path or os.environ.get("OC_STANDING_ROLES") or (
        Path(__file__).resolve().parents[3] / "config" / "standing_roles.toml"))
    data = tomllib.loads(where.read_text(encoding="utf-8"))
    if not isinstance(data.get("role"), dict):
        raise ValueError(f"{where}: missing or invalid [role] table")
    return tuple(str(k) for k in data["role"])


ROLES: tuple[str, ...] = _standing_role_names()
NO_SOCKET_CORE = "none named: a handle with no [ap:] core names no session by socket (rules.socket_core)"
BATCH = 500                  # ids a batch read (sessions()) asks the index for at once (SQLite's bound on parameters)
NOT_INDEXED = "not indexed: the keeper's Meta step has not seen it (a batch never reads one cold)"
# an answer's ``legs`` coverage (W6): open legs whose status was never taken from their socket's note (``noted``)
UNNOTED = "not yet read from the socket's note"
# a leg row's attributed landing ([ap:E7O4O0] §3.2): the episode its landing belongs to, how, and the note's revision
ATTRIBUTION = ("execution_id", "message_uuid", "attributed", "note_revision")
# meta_cursors' row for History's facts (§3.3: captured, forgotten): the newest History time (ms) already recorded
HISTORY_FACTS = "history.facts"
HISTORY_LIMIT = 500          # History rows one hourly read records at most (the rest next hour)
# W6-Engine-Typed: the two former packed meta_cursors rows of the hold step (P3 [ap:Y1I5DT] E1.4, E1.5) retired into
# typed fields on the ONE singleton meta_index_meta (`holds_snapshot` / `seatbases_snapshot`); the names stay here as
# the step's own vocabulary, never as cursor feeds.
SEATBASES = "seatbases"
HOLDS = "holds"
HOLD_PAGES = 10              # pages of changed session rows the hold step reads per pass at most (the rest next pass)
# Meta on card/1 (P3 [ap:Y1I5DT] E2.1): every session row carries its card under facts.card1
CARD_BACKFILL = 8            # OpenCode rows without a card the writer observes per pass at most, newest first
RUNTIMES = {"claude": "claude", "antigravity": "neon", "opencode": "opencode"}
_CANONICAL_UUID = _re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# W6-Engine-Typed: every bracketed Anchor Point handle (a program's, a job's, a SkyView's, a Brief's, a Project
# Map's) is read through H19's one codec, `anchor_ids.ap_core`, never a local regex (C23).


class NoSuchProgram(LookupError):
    """No source has this program."""


class NoSuchSession(LookupError):
    """No source has this session."""


class NoSuchSocket(LookupError):
    """No source has this socket."""


class MetaLegConflict(RuntimeError):
    """A stale or omitted ``expected_seq`` on an existing ``meta_leg_landings`` row: nothing written."""


class MetaLegStaleEpisode(RuntimeError):
    """A landing for an older or already-reopened episode: nothing written."""


# @beacon[
#   id=engine-meta@semantic_coverage_fingerprint,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=W4-E semantic coverage fingerprint: one deterministic 64-hex SHA-256 over the per-feed semantic states (state, never_read, OpenCode incomplete/floor), the records readability and index presence, excluding every volatile healthy-poll timestamp so 5 s heartbeats never churn a materialized summary.,
# ]
def semantic_coverage_fingerprint(coverage: Mapping[str, Any], *, records_state: str = "ok",
                                  index_present: bool = True) -> str:
    """W4-E: the semantic source-coverage identity a materialized program summary is guarded by.

    Only semantic keys are read: each feed's ``state`` and ``never_read`` (plus OpenCode's ``incomplete``/``floor``
    while its history has not reached the beginning), the records port's readability and the index's presence. The
    volatile healthy-poll stamps (``at``, ``started_at``, ``ended_at``, ``as_of``, ``since``) never enter, so twenty
    healthy heartbeats leave the fingerprint bit-for-bit identical while any real coverage change moves it at once.
    """
    payload = {
        "feeds": {
            feed: {
                "state": (coverage.get(feed) or {}).get("state"),
                "never_read": bool((coverage.get(feed) or {}).get("never_read", False)),
                **({
                    "incomplete": bool((coverage.get(feed) or {}).get("incomplete", False)),
                    "floor": (coverage.get(feed) or {}).get("floor"),
                } if feed == "opencode" else {}),
            }
            for feed in FEEDS
        },
        "records": records_state,
        "index": "ok" if index_present else "absent",
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _scheduled_wait(card_locals: Mapping[str, Any] | None, now: float) -> dict[str, Any] | None:
    """W4-E dual-boundary projection: the newest open ``scheduled_event`` wait, with ``wake_due``/``overdue``.

    ``card_locals`` is ``ProgRecords.card_locals``/``card_locals_many``'s per-program dict; its ``waits`` keep the
    durable ``prog_records`` bodies (``wait_kind``, ``due_at``, ``ended``/``ended_at``). ``None`` when no open
    scheduled wait exists, so a program without one carries no ``scheduled_wait`` key at all.
    """
    waits = (card_locals or {}).get("waits") or ()
    open_waits = [w for w in waits if isinstance(w, Mapping) and w.get("ended") is None
                  and w.get("ended_at") is None and w.get("wait_kind") in (None, "scheduled_event")
                  and w.get("due_at") is not None]
    if not open_waits:
        return None
    wait = open_waits[-1]     # card_locals_many orders opened_at ASC, id ASC: the newest is last
    try:
        due = float(wait["due_at"])
    except (TypeError, ValueError):
        return None
    moment = float(now)
    return {"wait_id": wait.get("id"), "wait_kind": wait.get("wait_kind"), "due_at": due,
            "reason": wait.get("reason"), "ref": wait.get("ref"), "wake_key": wait.get("wake_key"),
            "ended": None, "wake_due": bool(moment >= due),
            "overdue": bool(moment >= due + rules.QUIET_GRACE_S)}


# @beacon[
#   id=engine-meta@program_data,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=The canonical program dict shared by Room detail, listings and summary version 3: select only the open tenure for not_live or unknown holders and clear every holder identity on no_row or sealed. Execution and display-only card_summary share the same semantic hash; volatile as_of never does.,
# ]
def program_data(view: "ProgramView") -> dict[str, Any]:
    """Present execution, five-status holder facts and card_summary identically in every program answer."""
    reading = rules.acting_conductor(view)
    open_tenure = max((t for t in view.tenures if t.get("session")
                       and t.get("tenure_state", t.get("state")) == "open"),
                      key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or "")), default=None)
    current = (reading.tenure if reading.status == rules.ConductorStatus.LIVE else
               open_tenure if reading.status in (rules.ConductorStatus.NOT_LIVE, rules.ConductorStatus.UNKNOWN)
               else None) or {}
    ph = (current.get("phase") or "unknown") if current else None
    holder = {"session": reading.tenure.get("session") if reading.tenure else None,
              "number": current.get("number"),
              "backend": current.get("backend") or (
                  rules.backend_of(current.get("session")) if current.get("session") else None),
              "state": (current.get("lifecycle_state") or "unknown") if current else None, "phase": ph,
              "tenure_state": "open" if current else None,
              "state_at": current.get("state_at"), "state_source": current.get("state_source"),
              "status": reading.status.value, "why": reading.why, "end_reason": current.get("end_reason"),
              "since": current.get("since") or current.get("started_at"), "page": current.get("page"),
              "title": current.get("title"), "sub_ordinal": current.get("sub_ordinal"),
              "dock_ap": current.get("dock_ap"), "record_dock_uuid": current.get("record_dock_uuid"),
              "version": current.get("version"),
              "unknown_reason": reading.unknown_reason,
              "turn_live": None if reading.tenure is None or ph == "unknown" else ph in session_card.LIVE_PHASES}
    data = {"program": view.handle, "name": view.name, "kind": view.kind, "status": view.status,
            "version": view.version,
            "paused": bool((view.pause or {}).get("in_force")), "holder": holder,
            "lifecycle": dict(view.lifecycle) if isinstance(view.lifecycle, dict) else {},
            "pause": dict(view.pause) if isinstance(view.pause, dict) else {},
            "turn_live": view.turn_live, "quiet_since": view.quiet_since,
            "card_summary": dict(view.card_summary) if isinstance(view.card_summary, Mapping) else None,
            "active_sessions": list(view.active_sessions), "open_legs": [asdict(leg) for leg in view.running],
            "problems": list(view.problems),
            "counts": {"sessions": len(view.members), "tenures": len(view.tenures),
                       "open_legs": len(view.running), "active_sessions": len(view.active_sessions)}}
    wait = getattr(view, "scheduled_wait", None)
    if isinstance(wait, Mapping):
        data["scheduled_wait"] = dict(wait)
    return data


def _history_session_row(record, handle, *, prior=None, now=None):
    """The one History-prune projection shared by program detail and batched Room session pages."""
    sid = record["id"]
    backend = record.get("backend") or rules.backend_of(sid)
    return _lifecycle({**(prior or {}), "id": sid, "backend": backend, "program": handle,
        "kind": record.get("kind"), "title": record.get("title"), "created": record.get("created"),
        "archived": 1, "busy": 0, "phase": "gone", "phase_at": record.get("pruned_at"), "history": "pruned",
        "facts": {"title": record.get("title"), "card1": _gone_card(
            sid, backend, at=_epoch(record.get("pruned_at")),
            by=decider("history", f"pruned_at:{int(_num(record.get('pruned_at')) or 0)}"))}},
        prior=prior, now=now)


# @beacon[
#   id=engine-meta@Meta,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Answer canonical session program and change questions with explicit source coverage; ingest runtime feeds and the Workflowy journal without writing native control state. Expose the independent durable Close owner and project its generation release receipts and watch-intake facts without making query paths writable.,
# ]
class Meta:
    """The read model over one store. ``feeds`` (tests): ``{claude, opencode, journal, records}`` adapters (default:
    the live ones, ``feeds.production()``); ``watched() → session ids`` and ``open_work(program) → bool | None`` are
    the keeper's (the Switchboard's watches), so Meta never reads another module's tables; ``waits(program) → list |
    None`` is the Docket's current waits for a program (U04 [ap:06TT8A] §5: None, no Docket; the keeper passes none in
    U04), merged into ``records.waits`` at view time; ``library`` is the folder the diary and shape files go under
    (default: the Library's ``engine/programs``); ``snapshot() → (path, nodes)`` supplies births and hourly kinds
    reads in tests, unchanged on every call. The default ``records.read_snapshot`` uses one instance-local,
    file-identity-checked cache shared by both paths; other readers still parse afresh."""

    def __init__(self, store: Store, seats=None, *, feeds: dict | None = None, watched=None, open_work=None,
                 waits=None, library=None, snapshot=None, clock=time.time):
        self.store = store
        self.seats = seats
        self._feeds = dict(feeds) if feeds is not None else None
        self.watched = watched or (lambda: set())
        self.open_work = open_work
        self.waits = waits
        self.library = library
        self.snapshot = snapshot
        self._snapshot_cache: dict = {}   # only the latest unchanged snapshot; never shared between Meta instances
        self.clock = clock
        self._unanswered: set[str] = set()   # sockets _rehydrate asked for that the records did not return (this run)
        self._kind_retry: dict[tuple, tuple] = {}   # failed first-sight facts, retried without another Workflowy read
        self._kinds_cycle: dict | None = None       # P3 E3.2 / [ap:MJHIQZ]: one hourly cycle's compact carrier map + tail
        self._closes = None
        # W4-A P3: this pass's raw root mirror observations ({handle: program_interface.sessions}) for Keeper's mirror.
        self.last_mirror_observations: dict[str, list[dict]] = {}
        self.last_mirror_reads: int = 0
        self._mirror_observe_cursor: str | None = None

    @property
    def closes(self):
        """The lazy close owner; constructing or querying it never admits a schema."""
        if self._closes is None:
            self._closes = close_state.Close(self.store, meta=self, clock=self.clock)
        return self._closes

    def close_rows(self, sid):
        return close_state.for_session(self.store, sid)

    def close_health(self, *, host_health=None):
        return close_state.health_summary(self.store, host_health=host_health)

    def sync_close_items(self, subjects, *, host_health, now, report):
        """Close facts enter the same sanctioned intake seam; Seats still owns all queue writes."""
        try:
            watch_items.project_closes(self, subjects, host_health=host_health, now=now)
        except Exception as error:
            report["errors"].append(f"close intake: {type(error).__name__}: {error}")

    def record_hold_command(self, sid, *, ref, action, answer, decider):
        """Journal the existing host hold protocol without importing or executing control code."""
        kind = ("hold.admitted" if action == "hold" else "hold.released") if answer.get("ok", True) else "hold.refused"
        self.store.event("meta", kind, session=sid, ref=ref, decider=decider, answer=answer)

    @classmethod
    def open(cls, *, seats=None, **kw) -> "Meta":
        """Meta on the live store (the keeper's, and a writer's)."""
        return cls(Store.open(), seats, **kw)

    @classmethod
    def reader(cls, *, seats=None, **kw) -> "Meta":
        """Meta on a read-only view of the live store (``oc.sh meta``): it never writes it."""
        return cls(Store.reader(), seats, **kw)

    @property
    def feeds(self) -> dict:
        if self._feeds is None:
            self._feeds = (_feeds.production(store=self.store) if getattr(self.store, "read_only", False)
                           else _feeds.production())
        return self._feeds

    # ================================================================== the step (the keeper's, §6)

    # @beacon[
    #   id=engine-meta@step,
    #   slice_labels=opc-engine,opc-host-callers,opc-program-core,opc-data-map,
    #   kind=ast,
    #   comment=Keeper-only lifecycle projection: drain bounded schema-6 and failed-launch reclassification passes from stored cards before feeds. Commit changed OpenCode rows before host reads, then Claude and Neon plus records; unchanged quiet rows retain provenance and completed migrations perform no further writes. Tenures are read from seats_tenures and never written here; journal-changed roots plus a bounded round-robin slice of active unsealed open-tenure roots are recorded in last_mirror_observations for the Keeper's P8 mirror (never sealed, archived, ended, or finished history). Part B refreshes legacy card readings once for summary schema v2 and refreshes prog.card_changed/prog.owed_changed before committing programs and incrementally materializing meta_program_summaries in the same transaction, reusing one seals probe with zero churn on idle heartbeats and re-probing it once only when a prog.sealed or prog.reopened event landed after the probe.,
    # ]
    def step(self, now: float | None = None) -> dict:
        """Read feeds once, in two ``meta`` transactions (P3 [ap:Y1I5DT] E1.2): A, the OpenCode feed's sessions,
        events and cursor, committed before any host call; B, everything else, planned with A's sessions in memory
        and one batch of owned-watch counts from the Switchboard.
        Birth kinds persist before fallback inference in B's transaction. The watch intake follows each commit on
        its own replayable seats cursor (Store's module transactions never nest across owners).

        Before the feeds, drain lifecycle backfill and A1 reclassification in bounded transactions without source I/O.
        Birth facts override guesses only, never deliberate retypes or earlier
        births. An unreadable fact leaves inference and every other feed running.
        Birth ancestry uses this instance's file-checked snapshot cache unless a
        snapshot callable was injected; that callable is still read on each pass.
        Part B refreshes legacy v2 card readings and card-change event inputs before its one summary commit.
        """
        now = self.clock() if now is None else now
        index.ensure(self.store)
        self.last_mirror_observations = {}
        self.last_mirror_reads = 0
        self._lifecycle_backfill(now)
        self._lifecycle_fix1_reclassify(now)
        self._watch_socket_reads = {}   # this pass's exact socket reads, reused by E2's two-pass item producer
        report: dict = {"did": [], "errors": []}
        cursors = index.cursors(self.store)
        silent: dict[str, str] = {}
        moved: dict[str, tuple] = {}
        changed: dict[str, dict] = {}
        inferred: dict[str, dict] = {}
        births: list[dict] = []
        carriers: dict[str, set] = {}
        inputs: dict[tuple, tuple] = {}
        attempted: set[tuple] = set()
        failed_aps: set[str] = set()
        typed = None
        typing_failed = False

        # First-sight kinds belong to this step, not to a cold reader. The callback runs inside the existing
        # children loop; no second inventory pass or Workflowy read, and never a new judgment of a stored AP. It answers
        # the child's kind (the stored one, else this judgment; None when it could not be judged), which the children
        # loop finds legs by (piece 6), so nothing is judged twice.
        def infer_record(child, program, ap):
            nonlocal typed, typing_failed
            key = (program, ap, child.get("id"))
            if key in attempted:
                return (typed or {}).get(ap) or (inferred.get(ap) or {}).get("kind")
            attempted.add(key)
            try:
                if typed is None:
                    record_kinds.ensure(self.store)
                    typed = {row["ap"]: row["kind"] for row in self.store.read("SELECT ap, kind FROM meta_records")}
                if ap in typed:
                    return typed[ap]
                inputs[key] = (dict(child), program, ap)
                if ap in failed_aps:
                    self._kind_retry[key] = inputs[key]
                    return None
                nodes = carriers.setdefault(ap, set())
                if child.get("id"):
                    nodes.add(child["id"])
                catalog = kinds.load_kinds()
                answer = kinds.classify(child, ({"name": f"{program} #prog-root"},), catalog=catalog)
                if ap in inferred:
                    inferred[ap].update(carriers=len(nodes), node=next(iter(nodes)) if len(nodes) == 1 else None)
                    if any(inferred[ap].get(field) != answer[field] for field in ("kind", "program", "rule")):
                        inferred[ap].update(kind="unknown", program=None, rule=None)
                    if inferred[ap]["created_at"] != _epoch(child.get("created")):
                        inferred[ap]["created_at"] = None
                    return answer["kind"]
                inferred[ap] = {"ap": ap, **answer, "list_version": catalog.list_version,
                                "node": next(iter(nodes)) if len(nodes) == 1 else None, "carriers": len(nodes),
                                "source": "inferred", "typed_at": now, "created_at": _epoch(child.get("created")),
                                "seen_at": now}
                return answer["kind"]
            except Exception as error:  # noqa: BLE001 — typing is Overlay information, never a failed keeper pass
                typing_failed = True
                failed_aps.add(ap)
                inferred.pop(ap, None)
                self._kind_retry.update({key: args for key, args in inputs.items() if args[2] == ap})
                self._kind_retry[key] = (dict(child), program, ap)
                report["errors"].append(f"record kinds {ap}: {type(error).__name__}: "
                                        f"{' '.join(str(error).split())[:200]}")
                return None

        # Only failed facts are replayed: a first-seen program is already indexed next pass, so retaining just its
        # journal cursor would not revisit its children. This is not another inventory pass or a Workflowy read.
        retry, self._kind_retry = self._kind_retry, {}
        for args in retry.values():
            infer_record(*args)

        def feed(name, work):
            try:
                return work()
            except _feeds.FeedUnsupported as why:   # not offered (a host that predates it): its cursor says so, no error
                silent[name] = str(why)
                return None
            except Exception as error:  # noqa: BLE001 — one feed's failure never stops the others (D0 §5)
                silent[name] = f"{type(error).__name__}: {' '.join(str(error).split())[:200]}"
                report["errors"].append(f"{name}: {silent[name]}")
                return None

        # Part A (P3 [ap:Y1I5DT] E1.2, E7O4O0 §2.5): the OpenCode feed and its changed sessions' slice of the plan
        # (inputs, turn ends, inboxes, all through the OpenCode server: no host call), committed with the OpenCode
        # cursor before the Claude feed is first read, so a host that never answers delays no OpenCode card
        opened: dict[str, dict] = {}
        moved_a: dict[str, tuple] = {}
        prior = _num((cursors.get("opencode") or {}).get("cursor"))
        opencode = feed("opencode", lambda: _feeds.read_opencode(self.feeds["opencode"], prior))
        if opencode is not None:
            active = opencode.extra.get("active") or set()
            for s in opencode.items:
                if s.get("id"):     # listed: on the updated-sessions page this pass (CF-06 reads an idle one's inbox)
                    opened[s["id"]] = {**_opencode_row(s, active), "listed": True}
            for row in index.sessions(self.store, ids=active - set(opened)):    # newly busy, not yet updated
                if not row.get("busy"):
                    opened[row["id"]] = {**row, "busy": 1}
            for row in self._busy_opencode():                                 # left the active set: turned idle
                if row["id"] not in active and row["id"] not in opened:
                    opened[row["id"]] = {**row, "busy": 0}
            moved_a["opencode"] = (str(opencode.cursor), None)
            # the history's two records (HISTORY, BACKFILL) commit with the rows and cursor this read wrote: a gap left
            # open in B's transaction alone would be one the index claims whole
            self._backfill(opencode, cursors, active, opened, moved_a, report)
        unread = index.sessions(self.store, phase=UNREAD)    # a turn end whose phase was unread: read it again
        for row in unread:
            if _backend(row) == "opencode" and row["id"] not in opened and "opencode" not in silent:
                opened[row["id"]] = row
        looked = {name: (cursors.get(name) or {}).get("at") for name in BACKENDS}
        early = self._plan(opened, now, report, silent, looked)
        drained = self._card_backfill(opencode, set(early.sessions), report)
        with self.store.write("meta") as tx:
            index.put_sessions(tx, [{**row, **_typed_session_columns(row)}
                                    for row in list(early.sessions.values()) + drained])
            for kind, at, fields in sorted(early.events, key=lambda e: e[1]):
                tx.event(kind, at=at, **fields)
            for name, (cursor, identity) in moved_a.items():
                index.set_cursor(tx, name, cursor, store_identity=identity, now=now)
            if "opencode" in silent:
                index.set_silent(tx, "opencode", silent["opencode"], now=now)
        written = {sid: dict(row) for sid, row in early.sessions.items()}
        watch_items.sync(self, now, report, terms=False)

        # Part B: everything else, as before; its planning sees A's sessions, events and touched programs in memory
        claude = feed("claude", lambda: _feeds.read_claude(self.feeds["claude"], _load((cursors.get("claude") or {})
                                                                                       .get("cursor"))))
        if claude is not None:
            for card in claude.items:
                if card.get("id"):
                    changed[card["id"]] = watch_items.preserve(
                        _claude_row(card, store_identity=(claude.cursor or {}).get("store")), card)
            moved["claude"] = (json.dumps(claude.cursor), (claude.cursor or {}).get("store"))
            if claude.reset:
                report["did"].append("claude: the Catalog's store changed: resynced from 0")
        agy = feed("antigravity", lambda: _feeds.read_antigravity(self._port("antigravity"), _load(
            (cursors.get("antigravity") or {}).get("cursor"))))
        if agy is not None:
            for card in agy.items:
                if card.get("id"):
                    changed[card["id"]] = watch_items.preserve(
                        _antigravity_row(card, store_identity=(agy.cursor or {}).get("store")), card)
            moved["antigravity"] = (json.dumps(agy.cursor), (agy.cursor or {}).get("store"))
            if agy.reset:
                report["did"].append("antigravity: the host's store changed: resynced from 0")
        for row in unread:                                      # the host's unread turn ends (A read OpenCode's)
            if _backend(row) != "opencode" and row["id"] not in changed and _backend(row) not in silent:
                changed[row["id"]] = row
        journal = feed("workflowy", lambda: _feeds.read_journal(self.feeds["journal"],
                                                                (cursors.get("workflowy") or {}).get("cursor")))
        if journal is not None:
            moved["workflowy"] = (journal.cursor, None)
            if any(line.get("births") for line in journal.items):
                try:
                    record_kinds.ensure(self.store)
                    nodes = {}
                    try:
                        _, snapshot = (self.snapshot() if self.snapshot else
                                       record_kinds.read_snapshot(_cache=self._snapshot_cache))
                        nodes = {row["id"]: row for row in snapshot}
                    except (OSError, ValueError):
                        pass  # Indexed roots still recover the program; no new Workflowy read.
                    for row in index.programs(self.store):
                        nodes.setdefault(row["root_id"], {"name": f"{row['handle']} #prog-root"})
                    births = record_kinds.birth_rows(self.store, journal.items, nodes=nodes, now=now,
                                                    findings=report["errors"])
                except Exception as error:  # noqa: BLE001 — unreadable birth facts leave inference alone
                    report["errors"].append(f"record kinds births: {type(error).__name__}: "
                                            f"{' '.join(str(error).split())[:200]}")

        # B's plan starts from A's, in memory: _rebind, _reattribute, the turn-end card reads and a Conductor's turn end
        # judge A's sessions and events in this pass (the ladder reads A's rows from the index), and the programs A's
        # sessions touched are bumped in B; B writes none of A's rows or events again (below)
        plan = _Plan().merge(early).merge(self._plan(changed, now, report, silent, looked))
        self._pending = plan.sessions                  # this pass's sessions count as known before they are written
        self._silent_now = set(silent)                 # and this pass's silent feeds decide liveness (UNKNOWN)
        if journal is not None:
            mark = pass_mark()
            plan.merge(self._records(journal.items, now, report, infer=infer_record))
            if missed_since(mark):   # a read the lines asked for could not reach Workflowy (the keeper's deadline):
                moved.pop("workflowy", None)   # they are read again next pass, never skipped (each re-read is idempotent)
                report["errors"].append("workflowy: the journal's lines wait for the next pass (a record read could "
                                        "not reach Workflowy)")
        plan.merge(self._first_seen_programs(plan, now, report, infer=infer_record))
        step_seals, seals_as_of = self._observe_mirror_roots(report)
        self._rehydrate(plan, now, report)
        watch_items.sockets(self, plan, now, report)
        self._rebind(plan, now)
        self._reattribute(plan, now)
        plan.merge(self._turn_end_cards(plan, now))
        plan.merge(self._conductor_ended(plan, now))

        self._pending, self._silent_now = {}, None
        # Refresh cards before the commit: summaries must never advance their cursor over an old card reading.
        cur = index.program_summary_cursor(self.store)
        refreshed = set()
        if cur is None or cur.get("schema_version") != index.PROGRAM_SUMMARIES_SCHEMA_VERSION:
            for row in index.programs(self.store):
                records = row.get("records")
                if not isinstance(records, dict):
                    continue
                card = records.get("card")
                if card is None or "purpose" not in card or "progress" not in card:
                    handle = row["handle"]
                    self._read_card(handle, plan, now, row=plan.programs.get(handle) or row)
                    refreshed.add(handle)
        cur_event_id = int(cur.get("event_id", 0)) if cur is not None else 0
        for event in self.store.read(
                "SELECT DISTINCT program FROM engine_events WHERE id > ? "
                "AND kind IN ('prog.card_changed', 'prog.owed_changed') AND program IS NOT NULL",
                (cur_event_id,)):
            handle = event["program"]
            if handle not in refreshed:
                self._read_card(handle, plan, now)
                refreshed.add(handle)
        with self.store.write("meta") as tx:
            if births:
                try:
                    record_kinds.put(tx, births, findings=report["errors"])
                except Exception as error:  # noqa: BLE001 — birth reading cannot stop the step
                    report["errors"].append(f"record kinds births put: {type(error).__name__}: "
                                            f"{' '.join(str(error).split())[:200]}")
            if inferred:
                try:
                    record_kinds.put(tx, list(inferred.values()))
                except Exception as error:  # noqa: BLE001 — the journal stays so the next pass reads it again
                    typing_failed = True
                    self._kind_retry.update(inputs)
                    report["errors"].append(f"record kinds put: {type(error).__name__}: "
                                            f"{' '.join(str(error).split())[:200]}")
            if typing_failed:
                moved.pop("workflowy", None)
            # a session appears in one transaction only: A's rows stay A's unless B's own rules moved one (a registry
            # read this pass binding it, _rebind), whose row B then writes over A's
            index.put_sessions(tx, [{**row, **_typed_session_columns(row)}
                                    for sid, row in plan.sessions.items() if row != written.get(sid)])
            for row in plan.programs.values():
                # W6-Engine-Typed: a hand-created #prog-root discovered by this pass gains its durable 'standard'
                # truth row here (INSERT-only), so a program outside oc_quick.py's synchronous birth seed is never
                # missing from meta_program_truth after one keeper pass. A store that has not admitted the records
                # schema has no durable table to write: the step skips it rather than admitting a foreign schema.
                if self.store.table_exists("meta_program_truth"):
                    existing_truth = record_kinds.program_truth(tx, row.get("handle"))
                    if existing_truth is None:
                        record_kinds.put_program_truth(tx, {
                            "handle": row["handle"], "core": row.get("core") or ap_core(row["handle"]),
                            "root_id": row.get("root_id"),
                            "kind": row.get("kind") if row.get("kind") in ("quick", "full") else None,
                            "sensitivity_class": "standard", "updated_at": now})
                    elif not existing_truth.get("root_id") and row.get("root_id"):
                        # W6-Engine-Typed: a row born without a root id (an adopted or hand-created root) gains it
                        # here while every other durable field stays exactly as it was.
                        record_kinds.put_program_truth(tx, {**existing_truth, "root_id": row["root_id"],
                                                            "updated_at": now})
                index.put_program(tx, row)
            for row in plan.legs.values():
                index.put_leg(tx, row)
            # W6-Engine-Typed: durable landings a live socket read planned, written only when the durable row is
            # still the one the plan observed (a concurrent Meta.land_leg/reopen_leg wins and is only re-projected).
            for socket_key, planned in plan.landings.items():
                live = record_kinds.leg_landing(tx, socket_key)
                live_seq = int(live["landing_seq"]) if live is not None else None
                if live_seq != planned["observed_seq"]:
                    if live is not None:
                        self._project_landing(tx, live, now)
                    continue
                saved = record_kinds.put_leg_landing(tx, planned["row"])
                self._project_landing(tx, saved, now)
                tx.event("leg.changed", at=now, program=saved.get("program"), subject=socket_key,
                         status=saved["status"], heading=saved.get("landing_heading_text"),
                         landing_source=saved.get("landing_source"))
            for kind, at, fields in sorted(plan.events[len(early.events):], key=lambda e: e[1]):   # A's are written
                tx.event(kind, at=at, **fields)
            for handle in plan.touched:
                index.bump(tx, handle, now)
            for name, (cursor, identity) in moved.items():
                index.set_cursor(tx, name, cursor, store_identity=identity, now=now)
            for name, why in silent.items():
                if name != "opencode":                  # A's cursor row
                    index.set_silent(tx, name, why, now=now)
            # W4-E: the incremental materialization rides this same Part B transaction (§6.2 Steps 1–7), folding the
            # events it has just written and this pass's own changed sets; its one seals probe and coverage reading
            # are reused by every changed summary.
            try:
                self._materialize_program_summaries(
                    tx, now,
                    changed_programs=set(plan.programs) | set(plan.touched),
                    changed_session_programs={row.get("program") for row in plan.sessions.values()
                                              if row.get("program")},
                    changed_leg_programs={row.get("program") for row in plan.legs.values() if row.get("program")}
                    | {row["row"].get("program") for row in plan.landings.values() if row["row"].get("program")},
                    changed_tenure_programs=set(plan.tenures),
                    seals=step_seals, seals_as_of=seals_as_of)
            except ProgNotMigrated:
                raise
            except Exception as error:  # noqa: BLE001 — a projection failure is reported, never a failed keeper pass
                report["errors"].append(
                    f"program summaries: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
        # The watch projection judges each changed session through this same one liveness rule: hand it this pass's
        # silent feeds (the step's own set is cleared above), so it never re-reads the store's coverage per session.
        self._silent_now = set(silent)
        try:
            watch_items.sync(self, now, report)
        finally:
            self._silent_now = None
        self._watch_socket_reads = None
        if plan.events:
            counts: dict[str, int] = {}
            for kind, _, _ in plan.events:
                counts[kind] = counts.get(kind, 0) + 1
            report["did"].append("observed " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
        if plan.touched:
            try:
                from . import export
                said = export.export_touched(self, sorted(plan.touched), now=now)
                if said:
                    report["did"].append(said)
            except Exception as error:  # noqa: BLE001 — the files are exports: a failure is reported, never decides
                report["errors"].append(f"export: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
        return report

    # @beacon[
    #   id=engine-meta@Meta._seals,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=Probe the records port's batch seals once, forwarding optional handles and the caller's Store so Room.programs reads seals inside its one WAL snapshot. Non-migration failures remain _SEALS_FAILED with zero per-row fallback; ProgNotMigrated raises.,
    # ]
    def _seals(self, handles=None, *, store: Store | None = None):
        """One optional scoped, shared-Store batch: seals, None when unsupported, or _SEALS_FAILED."""
        port = self.feeds.get("records")
        batch = getattr(type(port), "seals", None) if port is not None else None
        if not callable(batch):
            return None
        try:
            return port.seals() if handles is None and store is None else port.seals(handles=handles, store=store)
        except ProgNotMigrated:
            raise
        except Exception:  # noqa: BLE001 — fail closed: a failed batch never fans out into N per-row reads
            return _SEALS_FAILED

    # @beacon[
    #   id=engine-meta@Meta._materialize_program_summaries,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=W4-E incremental materialization inside Meta.step's ONE Part B meta transaction: reuses the step's one seals batch probe (made by _observe_mirror_roots; a direct caller probes once here) and re-probes it once inside the transaction only when a prog.sealed or prog.reopened event landed after that probe's engine_events high-water mark, then one semantic coverage_fingerprint, deletes orphan summaries with deleted program.changed events, rebuilds from scratch when the cursor is ahead of the engine_events head (a truncated, even empty, journal) and folds only dirty/due/coverage-mismatched/missing-summary handles from cross-module prog and tenure events plus this pass's changed sets, upserts a summary only when its sha256, fingerprint or next_transition_at moves (integers come from counts; wire lists stay lists), emits program.changed strictly on a changed sha256, and advances the cursor to the post-write event head.,
    # ]
    def _materialize_program_summaries(self, tx, now: float, *, changed_programs: set[str],
                                       changed_session_programs: set[str], changed_leg_programs: set[str],
                                       changed_tenure_programs: set[str], seals=_UNSET, seals_as_of=_UNSET) -> dict[str, int]:
        """W4-E §6.2 Steps 1–7, all inside the caller's ``Store.write("meta")`` transaction.

        ``seals``: the step's one batch probe, already made by ``_observe_mirror_roots`` and reused here so a pass
        reads the seal index once; ``_UNSET`` probes it now (a caller outside the step). ``seals_as_of``: the
        ``engine_events`` high-water id taken just before that pass probe (``_UNSET`` when the pass made none): when a
        ``prog.sealed`` / ``prog.reopened`` row landed after it, the snapshot is stale and is re-probed ONCE inside
        this transaction, so a concurrent seal transition can never be committed over and cursored past. An idle or
        normal pass sees no such row and keeps exactly one probe."""
        cur = index.program_summary_cursor(tx.store)
        bounds = tx.store.read("SELECT MIN(id) AS floor, MAX(id) AS head FROM engine_events")[0]
        floor_id, head_id = bounds["floor"], bounds["head"]
        current_coverage = self._listing(self._coverage(now=now))
        if seals is _UNSET:
            seals = self._seals()          # a caller outside the step: probed inside this transaction, never stale
        elif seals_as_of is not _UNSET and tx.store.read(
                "SELECT 1 AS found FROM engine_events WHERE id > ? "
                "AND kind IN ('prog.sealed', 'prog.reopened') LIMIT 1", (int(seals_as_of),)):
            seals = self._seals()          # one re-probe: a seal transition landed after the pass's pre-I/O snapshot
        records_state = "silent" if seals is _SEALS_FAILED else "ok"
        fp = semantic_coverage_fingerprint(current_coverage, records_state=records_state, index_present=True)
        cur_event_id = int(cur.get("event_id", 0)) if cur is not None else 0
        full_rebuild = (cur is None or cur.get("schema_version") != index.PROGRAM_SUMMARIES_SCHEMA_VERSION
                        or (floor_id is not None and cur_event_id < int(floor_id) - 1)
                        or cur_event_id > int(head_id or 0))
        stale = index.stale_summary_handles(tx.store)
        if stale:
            index.delete_program_summaries(tx, stale)
            for handle in stale:
                tx.event("program.changed", at=now, program=handle, deleted=True)
        existing = {row["handle"] for row in index.programs(tx.store)}
        if full_rebuild:
            dirty = set(existing)
        else:
            dirty = set()
            event_programs = tx.store.read(
                "SELECT DISTINCT program FROM engine_events WHERE id > ? AND kind IN ("
                + ",".join("?" * len((*PROG_KINDS, *SEATS_KINDS))) + ") AND program IS NOT NULL",
                (int(cur.get("event_id", 0)), *PROG_KINDS, *SEATS_KINDS))
            dirty |= {row["program"] for row in event_programs if row["program"]}
            dirty |= set(index.due_program_summary_transitions(tx.store, now))
            dirty |= set(index.summary_coverage_mismatches(tx.store, fp))
            dirty |= (set(changed_programs) | set(changed_session_programs) | set(changed_leg_programs)
                      | set(changed_tenure_programs))
            dirty |= set(index.missing_summary_handles(tx.store))
            dirty &= existing
        written = 0
        if dirty:
            old_rows = index.program_summaries_by_handles(tx.store, sorted(dirty))
            views = self.programs(handles=sorted(dirty), include_work_facts=False,
                                  coverage=current_coverage, now=now, seals=seals)
            to_upsert = []
            for view in views:
                data = program_data(view)
                summary_json = json.dumps(data, sort_keys=True, separators=(",", ":"))
                summary_sha256 = hashlib.sha256(summary_json.encode("utf-8")).hexdigest()
                next_at = rules.compute_next_transition_at(view.pause, getattr(view, "scheduled_wait", None), now)
                old = old_rows.get(view.handle)
                holder = data["holder"] or {}
                if (old is None or old["summary_sha256"] != summary_sha256
                        or old["coverage_fingerprint"] != fp or old["next_transition_at"] != next_at):
                    to_upsert.append({
                        "handle": view.handle,
                        "is_running": 1 if data["status"] == "running" else 0,
                        "status": data["status"], "kind": data["kind"], "name": data["name"],
                        "paused": 1 if data["paused"] else 0,
                        "turn_live": (1 if data["turn_live"] is True else 0 if data["turn_live"] is False else None),
                        "quiet_since": data["quiet_since"],
                        "active_sessions": int(data["counts"]["active_sessions"]),
                        "open_legs": int(data["counts"]["open_legs"]),
                        "holder_session": holder.get("session"), "holder_number": holder.get("number"),
                        "holder_status": holder.get("status"), "summary_json": summary_json,
                        "summary_sha256": summary_sha256, "coverage_fingerprint": fp,
                        "next_transition_at": next_at, "source_rev": int(view.version or 0),
                        "updated_at": float(now)})
                if old is None or old["summary_sha256"] != summary_sha256:
                    tx.event("program.changed", at=now, program=view.handle, status=view.status)
            written = index.put_program_summaries(tx, to_upsert)
        new_head = int(tx.store.read("SELECT COALESCE(MAX(id), 0) AS id FROM engine_events")[0]["id"] or 0)
        index.set_program_summary_cursor(tx, event_id=new_head,
                                         schema_version=index.PROGRAM_SUMMARIES_SCHEMA_VERSION,
                                         coverage_fingerprint=fp, now=now)
        return {"dirty": len(dirty), "written": written, "deleted": len(stale)}

    def prune_sessions_step(self, now: float | None = None, *, days: float = 30,
                            after: tuple[float, int] | None = None,
                            delete_limit: int = 500, examine_limit: int = 2000):
        """One bounded indexed retention step over ``meta_sessions`` (P3 E3.2)."""
        now = self.clock() if now is None else now
        return index.prune_step(self.store, now, days=days, after=after,
                                delete_limit=delete_limit, examine_limit=examine_limit)

    def housekeeping_history(self, now: float | None = None) -> dict:
        """One hourly piece: record History's captured and forgotten facts past their cursor (bounded at HISTORY_LIMIT)."""
        now = self.clock() if now is None else now
        report = {"did": [], "errors": [], "done": True}
        if index.present(self.store):
            try:
                self._history_facts(now, report)
            except Exception as error:  # noqa: BLE001 — one housekeeping part never stops another
                report["errors"].append(f"meta history facts: {type(error).__name__}: "
                                        f"{' '.join(str(error).split())[:200]}")
        return report

    def housekeeping_kinds_step(self, now: float | None = None, *, limit: int = 500) -> dict:
        """One pass of Meta's hourly kinds-and-carriers cycle (P3 E3.2; ruling [ap:MJHIQZ]):
        observes the local snapshot once per cycle through the unchanged-file cache shared with births (or the
        injected callable), builds its compact carrier map and releases this pass's raw-node reference,
        commits inferred kinds in bounded 500-row transactions (stepped across passes when > 500), then reconciles
        stored carriers in 500-row ``ap``-ordered transactions until exhausted, dropping the in-memory map at end.
        Only the default snapshot cache retains the latest parsed nodes between cycles."""
        now = self.clock() if now is None else now
        report = {"did": [], "errors": [], "done": False}
        if self._kinds_cycle is None:
            try:
                _, nodes = (self.snapshot() if self.snapshot else
                            record_kinds.read_snapshot(_cache=self._snapshot_cache))
            except Exception as error:  # noqa: BLE001 — no snapshot means no new judgment or carrier count
                report["errors"].append(f"meta snapshot: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
                report["done"] = True
                return report
            carriers = record_kinds.carrier_map(nodes)
            remaining: list[dict] = []
            try:
                said = record_kinds.backfill_kinds(self.store, snapshot=nodes, archives=False, source="inferred",
                                                   write_limit=limit)
                report["errors"].extend(f"meta record kinds: {line}" for line in said["errors"])
                if said["inserted"]:
                    report["did"].append(f"meta: {said['inserted']} new record kind(s) inferred")
                remaining = list(said.get("remaining") or [])
            except Exception as error:  # noqa: BLE001 — carrier information is still reconciled if typing failed
                report["errors"].append(f"meta record kinds: {type(error).__name__}: "
                                        f"{' '.join(str(error).split())[:200]}")
            self._kinds_cycle = {"carriers": carriers, "remaining": remaining, "after": None,
                                 "now": now, "reconciled": 0}
            return report

        cycle = self._kinds_cycle
        if cycle["remaining"]:
            chunk = cycle["remaining"][:limit]
            cycle["remaining"] = cycle["remaining"][limit:]
            try:
                inserted = record_kinds.put_kinds_step(self.store, chunk)
                if inserted:
                    report["did"].append(f"meta: {inserted} new record kind(s) inferred")
            except Exception as error:  # noqa: BLE001 — carrier information is still reconciled if typing failed
                cycle["remaining"] = []
                report["errors"].append(f"meta record kinds: {type(error).__name__}: "
                                        f"{' '.join(str(error).split())[:200]}")
            return report

        try:
            count, after, exhausted = record_kinds.reconcile_carriers_step(
                self.store, cycle["carriers"], now=cycle["now"], after=cycle["after"], limit=limit)
        except Exception as error:  # noqa: BLE001 — a carrier change or unread count never stops the keeper
            self._kinds_cycle = None
            report["errors"].append(f"meta carriers: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
            report["done"] = True
            return report
        cycle["after"] = after
        cycle["reconciled"] += count
        if exhausted:
            total = cycle["reconciled"]
            self._kinds_cycle = None
            if total:
                report["did"].append(f"meta: {total} record carrier count(s) reconciled")
            report["done"] = True
        return report

    def housekeeping(self, now: float | None = None) -> dict:
        """Full hourly session prune, History facts, and first-sight kinds plus carrier counts from one local
        snapshot, never Workflowy. Each write commits in bounded 500-row steps; the keeper invokes each piece and step
        in its own pass."""
        now = self.clock() if now is None else now
        report = {"did": [], "errors": []}
        try:
            pruned = index.prune(self.store, now) if index.present(self.store) else 0
            if pruned:
                report["did"].append(f"meta: {pruned} old session row(s) pruned")
        except Exception as error:  # noqa: BLE001 — one housekeeping part never stops another
            report["errors"].append(f"meta prune: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
        hist = self.housekeeping_history(now)
        report["did"].extend(hist["did"])
        report["errors"].extend(hist["errors"])
        while True:
            step = self.housekeeping_kinds_step(now)
            report["did"].extend(step["did"])
            report["errors"].extend(step["errors"])
            if step["done"]:
                break
        return report

    # @beacon[
    #   id=engine-meta@backfill,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=The OpenCode history filled now, beside the running keeper (oc.sh meta backfill; spec VXED27 §6): one _backfill read (the drain held, or from the list's top while the index is not known whole), its sessions planned as the step plans them (history: never announced, touching no program), then added with HISTORY and the drain's token in one meta transaction. A row the keeper wrote meanwhile is never replaced, sessions written since the keeper's cursor are left to its next pass, and a record that moved under the read writes nothing. write=False plans only. → {did, errors, read, indexed, wrote, drained, failed, history}.,
    # ]
    def backfill(self, now: float | None = None, *, pages: int = _feeds.OPENCODE_BACKFILL_PAGES,
                 write: bool = True) -> dict:
        """One pass of the OpenCode history's drain outside the keeper's pass: the same reads and rows as the step's
        ``_backfill``, written alone (``meta_sessions`` rows the index lacks, ``HISTORY`` and ``BACKFILL``; nothing
        else). Refused with nothing read on a store the keeper's Meta step has not read OpenCode on (its first pass
        reads the history itself)."""
        now = self.clock() if now is None else now
        out = {"did": [], "errors": [], "read": 0, "indexed": 0, "wrote": 0, "drained": False, "failed": False,
               "history": None}
        if not index.present(self.store):
            out["errors"].append("no index on this store: the keeper's first pass, a cold start, reads the history")
            return out
        cursors = index.cursors(self.store)
        feed = cursors.get("opencode") or {}
        out["history"] = (cursors.get(HISTORY) or {}).get("cursor")
        keeper = _num(feed.get("cursor"))
        if keeper is None:
            out["errors"].append("the keeper has not read OpenCode on this store yet: its first read fills the history")
            return out
        try:
            active = set(self.feeds["opencode"].active())
        except Exception as error:  # noqa: BLE001 — OpenCode unreadable: nothing read, nothing written
            out["errors"].append(f"opencode: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
            out["failed"] = True
            return out
        changed: dict[str, dict] = {}
        moved: dict[str, tuple] = {}
        out.update(self._backfill(None, cursors, active, changed, moved, out, news_after=keeper, pages=pages))
        if not moved:
            return out
        plan = self._plan(changed, now, out, {}, {"opencode": feed.get("at")})
        if plan.events or plan.touched or plan.programs or plan.legs or plan.tenures:
            out["errors"].append("the backfill planned more than history rows: nothing written")
            return out
        out["history"] = moved.get(HISTORY, (out["history"],))[0]
        if not write:
            return out
        with self.store.write("meta") as tx:
            now_held = index.cursors(self.store)
            if any((now_held.get(k) or {}).get("cursor") != (cursors.get(k) or {}).get("cursor")
                   for k in (HISTORY, BACKFILL)):
                out["errors"].append("the history record moved under this read (the keeper wrote it): nothing "
                                     "written; read again")
                out["history"] = (now_held.get(HISTORY) or {}).get("cursor")
                return out
            out["wrote"] = index.put_sessions(tx, list(plan.sessions.values()), replace=False)
            for name, (cursor, identity) in moved.items():
                index.set_cursor(tx, name, cursor, store_identity=identity, now=now)
        return out

    # ------------------------------------------------------------------ the step's parts

    def _busy_opencode(self) -> list[dict]:
        return [r for r in index.sessions(self.store, busy=True) if r.get("backend") == "opencode"]

    def _backfill(self, read, cursors: dict, active, changed: dict, moved: dict, report: dict, *,
                  news_after: float | None = None, pages: int = _feeds.OPENCODE_BACKFILL_PAGES) -> dict:
        """The OpenCode history (§6: the index holds every session, whatever its age) and its record ``HISTORY``, the
        floor (ms) since which the index holds every OpenCode session ("0": from the beginning; NULL or no row: not
        known). ``read`` is the step's newest-first read this pass (None: ``backfill``, outside the pass).

        A read that ran past its pages opens a gap below what it read: ``HISTORY`` moves up to the oldest session it
        read, and ``BACKFILL`` holds the drain (``token``, where its read resumes; ``stop``, the cursor that read began
        from, where the gap ends, None on a cold start: the list's end; ``below``, the floor held before the gap); a
        later gap joins the drain held (its token, the older end). A read from no cursor that reached the list's end
        records the beginning. Otherwise, while a drain is held, or while the index is not known whole and none is
        (an index built before the record: a drain from the list's top), the next ``pages`` older pages are read:
        sessions the index lacks join ``changed`` as history (``backfill``: never announced, touching no program), and
        ``HISTORY`` lowers to the oldest session read as it goes; drained, it is "0" at the list's end and, at a gap's
        end, the floor held before that gap (never the beginning unless that was it). A failed read keeps the drain
        and marks nothing silent. ``news_after``: sessions written since this cursor are the newest-first read's,
        never the backfill's. → {read, indexed, drained, failed}."""
        said = {"read": 0, "indexed": 0, "drained": False, "failed": False}
        history = (cursors.get(HISTORY) or {}).get("cursor")
        held = _load((cursors.get(BACKFILL) or {}).get("cursor"))
        drain = held if isinstance(held, dict) else None
        if read is not None and read.extra.get("backfill"):      # past its pages: a gap opens below what it read
            floor = read.extra.get("floor")
            if drain:       # joins the drain held: its end stands while it is the older one, else the list's end
                stop = _num(drain.get("stop"))
                drain = {"token": read.extra["backfill"], "below": drain.get("below"),
                         "stop": stop if stop is not None and floor is not None and stop <= floor else None}
            else:
                drain = {"token": read.extra["backfill"], "stop": floor, "below": history}
            moved[HISTORY] = (_oldest(read.items), None)
            moved[BACKFILL] = (json.dumps(drain), None)
            return said                                         # a pass that ran past its own pages reads no older
        if read is not None and read.extra.get("floor") is None:    # from no cursor to the list's end: whole
            moved[HISTORY] = ("0", None)
            if drain:
                moved[BACKFILL] = (None, None)
            return {**said, "drained": True}
        if drain is None:
            if _num(history) == 0:
                return {**said, "drained": True}                # whole from the beginning: nothing to read
            drain = {"token": None, "stop": None, "below": None}    # not known whole: the list's top to its end
        try:
            older = _feeds.read_backfill(self.feeds["opencode"], drain.get("token"), _num(drain.get("stop")),
                                         pages=pages)
        except Exception as error:  # noqa: BLE001 — the drain is kept: the next pass reads it again
            report["errors"].append(f"opencode backfill: {type(error).__name__}: {' '.join(str(error).split())[:200]}")
            return {**said, "failed": True}
        ids = [s["id"] for s in older.items if s.get("id")]
        known = {r["id"] for r in index.sessions(self.store, ids=ids)} if ids else set()
        for s in older.items:
            sid = s.get("id")
            if not sid or sid in changed or sid in known:
                continue
            if news_after is not None and (_num((s.get("time") or {}).get("updated")) or 0) > news_after:
                continue                                        # written since the keeper's cursor: its next read's
            changed[sid] = {**_opencode_row(s, active), "backfill": True}
            said["indexed"] += 1
        said["read"] = len(older.items)
        if older.cursor is None:        # drained: the list's end, or the gap's (what held below it holds again)
            whole = "0" if drain.get("stop") is None else drain.get("below")
            moved[HISTORY] = (whole, None)
            if held:
                moved[BACKFILL] = (None, None)
            said["drained"] = True
        else:
            floors = [f for f in (_num(history), _num(_oldest(older.items))) if f]
            whole = str(min(floors)) if floors else history
            moved[HISTORY] = (whole, None)
            moved[BACKFILL] = (json.dumps({**drain, "token": older.cursor}), None)
        if said["indexed"] or said["drained"]:
            report["did"].append(f"opencode history: {said['indexed']} older session(s) indexed; {_whole(whole)}")
        return said

    # @beacon[
    #   id=engine-meta@_plan,
    #   slice_labels=opc-engine,opc-host-callers,
    #   kind=ast,
    #   comment=Plan ownership, lifecycle and accepted assignment facts with their clocks and newest-32 history without treating registration as work. Preserve accepted evidence, baseline news rules and card/watch ownership across feeds; active OpenCode cards retain last known display model and effort when the lazy observation has neither. Emit a coalesced record-only session.changed for a new or semantically changed persisted row not already carried by another event, including baseline and untracked inventory rows, so the Hub's single event feed never misses indexed membership or display changes; updated-at and version-only churn emit nothing.,
    # ]
    def _plan(self, changed: dict[str, dict], now: float, report: dict, silent: dict, looked: dict) -> "_Plan":
        """Owners, places and events for every changed session (the detail reads happen here, only on a change).
        A session seen for the first time is news (``seat.started``, its inputs) only when it is new since the
        previous look at its backend; on a cold start, or for an older session first seen now, it is the baseline:
        indexed, never announced, its newest input history. Record-only invalidations
        still carry a new baseline row to already-running inventory readers. Busy OpenCode observations preserve prior
        non-null display model and effort when the lazy writer has no replacement."""
        plan = _Plan()
        if not changed:
            return plan
        catalog = session_kinds.catalog()
        before = {r["id"]: r for r in index.sessions(self.store, ids=list(changed))}
        owners = self._owners(changed, catalog=catalog)
        holds = self._holds()
        watched = set(_quiet(self.watched) or ())
        owned = _owned_reader(self)   # the open Switchboard watches each session owns: one read a pass, never a row's
        input_reads = 0
        for sid, row in changed.items():
            old = before.get(sid)
            _own(row, owners.owner(sid), holds.get(sid), watched, catalog=catalog)
            row["updated_at"] = now
            for keep in ("phase", "phase_at", "line", "leg", "assignment", "assignment_at"):
                row.setdefault(keep, (old or {}).get(keep))
            accepted = ((old or {}).get("facts") or {}).get("qualifying_assignments")
            if accepted is not None:
                row["facts"] = {**(row.get("facts") or {}), "qualifying_assignments": accepted}
            if row.get("line") is None:      # §4: the line its start stamped first (a follow-up's replaces it below)
                row["line"] = vocab.line_of(row.get("facts"))
            backend = _backend(row)
            # its card (P3 [ap:Y1I5DT] E2.1): a host row brings its own (the feed's card, part 2's adapter); an OpenCode
            # one is written here by Program Core's writer (never for history read late: _card_backfill's)
            # observed only when it changed: busy (running, no read), first seen or cardless, turned idle, updated, or
            # a turn end read again (UNREAD, waiting); a session the list re-lists at its own cursor is read no more
            moved_on = (row.get("busy") or old is None or _card(old) is None or old.get("busy")
                        or (old.get("phase") in (UNREAD, "waiting"))
                        or float(row.get("recency") or 0) > float(old.get("recency") or 0))
            observed = backend != "opencode" or row.get("backfill") or backend in silent or not moved_on \
                or self._write_card(sid, row, report, owned) is not None
            if _card(row) is None and _card(old) is not None:      # its last card stands until its writer's next
                row["facts"] = {**(row.get("facts") or {}), "card1": _card(old)}
            if backend == "opencode" and row.get("busy") and _card(row) is not None:
                card1 = dict(_card(row))
                display = dict(card1.get("display") or {})
                previous_display = (_card(old) or {}).get("display") or {}
                for key in ("actual_model", "actual_effort"):
                    if display.get(key) is None and previous_display.get(key) is not None:
                        display[key] = previous_display[key]
                card1["display"] = session_card._display(display)
                row["facts"] = {**(row.get("facts") or {}), "card1": card1}
            _claim(row, owned)                                      # Program Core's own claim on a done host card (§18)
            row.update(_lifecycle(row, prior=old, now=now))
            migrating = old is not None and _card(old) is None     # indexed before Meta read cards: a baseline
            plan.sessions[sid] = row
            if not row["tracked"]:
                if old is None or any(row.get(key) != old.get(key) for key in index.SESSION_COLUMNS
                                      if key not in ("updated_at", "version")):
                    plan.events.append(("session.changed", now, {
                        "program": row.get("program"), "session": sid,
                        "subject": _core(row.get("socket")), "backend": row["backend"]}))
                continue
            prior_event_count = len(plan.events)     # P3b: any event this pass already carries the session's change
            program = row["program"]
            if program and not row.get("backfill"):            # history read late (a backfill) touches no program
                plan.touched.add(program)
            who = {"program": program, "session": sid, "subject": _core(row.get("socket"))}
            prior_event_count = len(plan.events)
            if old is not None and not _closed(old) and _closed(row):    # §3.3: a process was closed, with its proof
                plan.events.append(("session.closed", now, {**who, "backend": row["backend"], **_close_fact(row)}))
            previous = looked.get(backend)
            baseline = old is None and (bool(row.get("backfill")) or previous is None
                                        or float(row.get("created") or 0) < float(previous))
            if (old is None and not baseline) or (old is not None and not old.get("tracked")):
                plan.events.append(("seat.started", now, {**who, "backend": row["backend"], "place": row["place"],
                                                          "role": row.get("role"), "session_kind": row.get("kind"),
                                                          "parent": row.get("parent"), "title": row.get("title"),
                                                          "launched_by": row.get("launched_by"),
                                                          "line": row.get("line")}))   # the stamped line (§4)
            took = False
            seen = (old or {}).get("last_input")
            after = None
            if backend in ("claude", "antigravity"):   # the card names its newest input
                newest = row.get("last_input")
                due = bool(newest and newest != seen) and not baseline
                after = (old or {}).get("recency")     # the card that named ``seen``: every input since is newer
            else:                                      # the list does not: a changed session's inputs are read
                newest = None
                row["last_input"], row["last_input_at"] = seen, (old or {}).get("last_input_at")
                if baseline:
                    row["last_input_at"] = row.get("recency")   # inputs before this are history, never news
                after = None if seen else row.get("last_input_at")
                due = not baseline and input_reads < INPUT_READS_PER_PASS
                input_reads += 1 if due else 0
            if due:
                try:
                    taken, complete = self.feeds[backend].inputs(sid, seen, newest, after=after)
                except Exception as error:  # noqa: BLE001 — unread: the cause is unknown (doubt)
                    taken, complete = ([{"id": newest, "stamp": None, "read": False}] if newest else []), True
                    report["errors"].append(f"inputs {sid}: {type(error).__name__}")
                if not complete:
                    plan.events.append(("steer.arrived", now, {**who, "cause": "unknown", "input": None,
                                                               "doubt": "an earlier input may have been taken "
                                                                        "that could not be read one by one"}))
                for item in taken:
                    why = rules.cause(item.get("stamp")) if item.get("read") else "unknown"
                    plan.events.append(("steer.arrived", now, {**who, "cause": why, "input": item.get("id"),
                                                               **rules.stamp_who(item.get("stamp"))}))
                    if item.get("read") and (line := vocab.sent_line(item.get("stamp"))):
                        row["line"] = line   # §4: a follow-up that resumed it onto another line (the newest wins)
                    if item.get("read") and rules.assigns(item.get("stamp")):
                        row["assignment"] = item.get("id")   # E7O4O0 §3.2: the episode its socket's Result is owed for
                        item_at = item.get("at")
                        if not isinstance(item_at, (int, float)) or isinstance(item_at, bool) or not math.isfinite(item_at):
                            item_at = now   # This feed exposes acceptance here, not a source receipt clock.
                        row["assignment_at"] = float(item_at)
                        facts = dict(row.get("facts") or {})
                        history = {e["input"]: e for e in facts.get("qualifying_assignments") or ()
                                   if isinstance(e, dict) and e.get("input")}
                        if item.get("id"):
                            history.setdefault(item["id"], {"input": item["id"], "at": float(item_at),
                                                           "kind": why, "socket": row.get("socket")})
                        facts["qualifying_assignments"] = sorted(
                            history.values(), key=lambda e: (e["at"], e["input"]))[-32:]
                        row["facts"] = facts
                        if item.get("id") in history:
                            row["assignment_at"] = history[item["id"]]["at"]
                if backend == "opencode" and taken:
                    row["last_input"], row["last_input_at"] = taken[-1].get("id"), now
                took = bool(taken) or not complete
            was_busy = bool((old or {}).get("busy"))
            # a turn idle on its own background work runs on: when it changes, its phase is read again (its wait ended)
            waiting = (old or {}).get("phase") == "waiting"
            # an Antigravity card's phase moving while idle is a turn end too (attention → done)
            moved = backend == "antigravity" and old is not None and _card(old) is not None and _phase(old) != _phase(row)
            ended = (was_busy or took or waiting or moved or (old or {}).get("phase") == UNREAD) and not row.get("busy")
            if migrating:      # a row from before the cards: only a turn its feed shows ending now is news
                ended = (was_busy or took) and not row.get("busy")
                if not ended and row.get("phase") == UNREAD:
                    row["phase"] = rules.turn_ended(_card(row), watched=_watched(row)) or UNREAD
            if row.get("archived") and not (old or {}).get("archived"):
                ended = True
            if not ended and old is not None and backend == "opencode" and row.get("listed") \
                    and not row.get("busy") and backend not in silent \
                    and float(row.get("recency") or 0) > float(old.get("recency") or 0):    # updated while idle
                self._parked(row, now)
            if ended and old is not None:
                if backend in silent:
                    continue
                card = _card(row) if observed else None     # an OpenCode card unread this pass: nothing decided
                phase = rules.turn_ended(card, watched=_watched(row))
                reasons = _reasons(card, _watched(row)) if phase else ()
                # still waiting on its own background work: no new turn end (a changed context figure still shows below)
                if not (phase == "waiting" and waiting and not (was_busy or took)):
                    if phase in ENDED_PHASES:
                        row["phase"], row["phase_at"] = ENDED_PHASES[phase], now
                        plan.events.append(("seat.ended", now, {**who, "phase": ENDED_PHASES[phase],
                                                                "reasons": list(reasons),
                                                                **({"native": _native(row)}
                                                                   if backend == "antigravity" else {})}))
                        if phase == "gone" and backend != "antigravity":   # §2.6: its records deleted (404 / tombstone)
                            self._forgotten_outside_history(sid, row, who, plan, now, report)
                    else:   # UNKNOWN (or still settling) decides nothing, and is never lost: read again next pass
                        row["phase"], row["phase_at"] = UNREAD, now
            # P3b §6.6.3: ONE coalesced context record per session per pass, and none when a lifecycle event for this
            # session already carries the pass (its same-tx commit carries the updated card/1 figures). W4-E: the
            # record-only session.changed rides the same guard when the displayed phase or the busy bit moved.
            context_changed = (old is not None and not row.get("backfill") and not baseline
                               and backend not in silent
                               and len(plan.events) == prior_event_count
                               and _card_context_fingerprint(_card(old)) != _card_context_fingerprint(_card(row)))
            view_changed = False
            if (old is not None and row["tracked"] and not row.get("backfill") and backend not in silent
                    and len(plan.events) == prior_event_count):
                old_eff = session_card.effective_phase(_card(old), watched_count=_watched(old))
                new_eff = session_card.effective_phase(_card(row), watched_count=_watched(row))
                view_changed = bool(((old_eff != "unknown" and new_eff != "unknown" and old_eff != new_eff)
                                     or bool(old.get("busy")) != bool(row.get("busy"))))
            if view_changed:
                plan.events.append(("session.changed", now, {**who, "backend": row["backend"]}))
            if context_changed:
                plan.events.append(("session.context", now, {**who, "backend": row["backend"]}))
            if len(plan.events) == prior_event_count and (
                    old is None or any(row.get(key) != old.get(key) for key in index.SESSION_COLUMNS
                                       if key not in ("updated_at", "version"))):
                plan.events.append(("session.changed", now, {**who, "backend": row["backend"]}))
        return plan

    # @beacon[
    #   id=engine-meta@_forgotten_outside_history,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Record session.forgotten when a step finds a session gone (OpenCode 404, Claude tombstone) outside History: if History's archive shows it pruned, the hourly History read records decider history and nothing is written here; otherwise records session.forgotten now with decider unknown. Leaves unrecorded and named when History is unread.,
    # ]
    def _forgotten_outside_history(self, sid: str, row: dict, who: dict, plan: "_Plan", now: float,
                                   report: dict) -> None:
        """A gone session forgotten outside History (§2.6 of [ap:E7O4O0]: a 404 without History's deletion record is
        forgotten, its decider unknown). One that History pruned is recorded from History's own record instead
        (``_history_facts``, decider ``history``), so it is never recorded twice."""
        port = self.feeds.get("history")
        reader = getattr(port, "session", None) if port is not None else None
        if reader is None:
            return
        try:
            held = reader(sid)
        except Exception as error:  # noqa: BLE001 — History unread: no decider can be told, nothing recorded
            report["errors"].append(f"history {sid}: {type(error).__name__}")
            return
        if held and held.get("pruned_at"):
            return
        plan.events.append(("session.forgotten", now, {**who, "backend": row.get("backend"),
                                                       "decider": decider("unknown"),
                                                       "proof": "its backend no longer has it (no History prune)"}))

    # @beacon[
    #   id=engine-meta@_history_facts,
    #   slice_labels=opc-program-core,opc-history,
    #   kind=ast,
    #   comment=Read History facts hourly past meta_cursors history.facts (ms; first read starts now, replaying nothing): emits session.captured when a program session's capture moved (archived_at) and session.forgotten with typed decider history (ref pruned_at) for pruned sessions. Read-only on History; an unread archive is named and advances no cursor.,
    # ]
    def _history_facts(self, now: float, report: dict) -> None:
        """The facts History alone holds (§3.3 of [ap:E7O4O0]): a conversation captured (its archive written again) and
        a conversation forgotten (pruned from its backend on History's plan, decider ``history``), from the History
        port's ``changes`` past this store's cursor, at most ``HISTORY_LIMIT`` a read. The first read on a store
        records its cursor only (no history is news)."""
        port = self.feeds.get("history")
        if port is None or not hasattr(port, "changes"):
            return
        since = _num((index.cursors(self.store).get(HISTORY_FACTS) or {}).get("cursor"))
        try:
            rows = [] if since is None else list(port.changes(since, HISTORY_LIMIT))
        except Exception as error:  # noqa: BLE001 — History unread: nothing moves, read again next hour
            report["errors"].append(f"history facts: {type(error).__name__}: {' '.join(str(error).split())[:160]}")
            return
        newest, events = since if since is not None else now * 1000, []
        for r in rows:
            sid, program = r.get("id"), (f"[ap:{r['program_core']}]" if r.get("program_core") else None)
            pruned, archived = _num(r.get("pruned_at")), _num(r.get("archived_at"))
            who = {"program": program, "session": sid, "backend": r.get("backend")}
            if pruned is not None and pruned > since:
                events.append(("session.forgotten", pruned / 1000, {
                    **who, "decider": decider("history", f"pruned_at:{int(pruned)}"), "proof": "History's prune"}))
            if archived is not None and archived > since and program:
                events.append(("session.captured", archived / 1000, {**who, "archive_version": r.get(
                    "archive_version")}))
            newest = max(newest, pruned or 0, archived or 0)
        with self.store.write("meta") as tx:
            for kind, at, fields in sorted(events, key=lambda e: e[1]):
                tx.event(kind, at=at, **fields)
            index.set_cursor(tx, HISTORY_FACTS, str(int(newest)), now=now)
        if events:
            report["did"].append(f"meta: {len(events)} History fact(s) recorded")

    # @beacon[
    #   id=engine-meta@_parked,
    #   slice_labels=opc-program-core,opc-opencode-sessions,
    #   kind=ast,
    #   comment=Inspect an idle OpenCode session whose update time advanced with no new history input and no turn end, reading the card written this pass (inbox read first): a parked input (queued send with resume=False) or other own work sets waiting so its next change reads as a turn end; otherwise unchanged with no event emitted.,
    # ]
    def _parked(self, row: dict, now: float) -> None:
        """An idle OpenCode session updated since Meta last saw it (CF-06 of the Ledger [ap:BTDR9K]), read from the card
        its writer wrote this pass: an input waiting in its inbox (no execution owns it yet: a queued send), a shell or
        a watch of its own, reads ``waiting``. An unread card changes nothing: an UNREAD mark would make its recovery
        announce a turn end that never happened."""
        if rules.reading(_card(row)) == "waiting":
            row["phase"], row["phase_at"] = "waiting", now

    def _write_card(self, sid: str, row: dict, report: dict, owned) -> dict | None:
        """Program Core's OpenCode card writer for one row the step writes (P3 [ap:Y1I5DT] E2.1): an execution it owns
        reads running with no read; any other one fresh observation (``ServerOpenCode.card``: inbox, newest messages,
        its location's shells, the watches it owns: ``owned``, the pass's ``_owned_reader``). The card is stored on the
        row (``facts.card1``) → the card; None when the server could not be read (named; the row keeps its last card,
        and nothing is decided on it)."""
        facts = row.get("facts") or {}
        try:
            card = self.feeds["opencode"].card(sid, session=facts if facts.get("id") else None,
                                               active={sid} if row.get("busy") else set(),
                                               watched=lambda: owned(sid))
        except Exception as error:  # noqa: BLE001 — unread: nothing decided, read again on its next change
            report["errors"].append(f"card {sid}: {type(error).__name__}: {' '.join(str(error).split())[:120]}")
            return None
        if card is not None:
            row["facts"] = {**facts, "card1": card}
        return card

    # @beacon[
    #   id=engine-meta@_card_backfill,
    #   slice_labels=opc-program-core,opc-opencode-sessions,
    #   kind=ast,
    #   comment=Observe at most CARD_BACKFILL cardless OpenCode rows per pass and derive lifecycle from the resulting card through the shared row mapping. Commit in part A without events or input reads; unavailable observations leave the drain pending and named.,
    # ]
    def _card_backfill(self, read, skip: set, report: dict) -> list[dict]:
        """The OpenCode rows without a card (``index.cardless``), observed and returned with their cards, at most
        ``CARD_BACKFILL``, none of ``skip`` (rows this pass already wrote). ``read``: this pass's OpenCode feed read
        (None: the feed was not read, so nothing is)."""
        if read is None:
            return []
        active, out, owned = set(read.extra.get("active") or ()), [], _owned_reader(self)
        for row in index.cardless(self.store, "opencode", CARD_BACKFILL + len(skip)):
            if row["id"] in skip:
                continue
            if len(out) >= CARD_BACKFILL:
                break
            facts = row.get("facts") or {}
            try:
                card = self.feeds["opencode"].card(row["id"], session=facts if facts.get("id") else None,
                                                   active=active, watched=lambda sid=row["id"]: owned(sid))
            except Exception as error:  # noqa: BLE001 — the server unread: the drain waits for the next pass
                report["errors"].append(f"card backfill {row['id']}: {type(error).__name__}")
                break
            if card is not None:
                fresh = {**row, "facts": {**facts, "card1": card}}
                out.append(_lifecycle(fresh, prior=row, now=self.clock()))
        if out:
            report["did"].append(f"opencode cards: {len(out)} written for rows from before card/1")
        return out

    def _lifecycle_backfill(self, now: float) -> None:
        """Drain schema 6 once, in bounded transactions over stored cards only; a committed key resumes a crash."""
        key = "sessions.lifecycle6"
        mark = (index.cursors(self.store).get(key) or {}).get("cursor")
        if mark == "done":
            return
        after = mark or ""
        while True:
            rows = [index._row(r) for r in self.store.read(
                "SELECT * FROM meta_sessions WHERE id > ? ORDER BY id LIMIT ?", (after, BATCH))]
            with self.store.write("meta") as tx:
                mapped = []
                for row in rows:
                    if row.get("state_source") is None and _card(row) is not None:
                        built = _lifecycle(row, now=now, stale=True)
                        if built.get("state") is not None:
                            built["state_at"] = row.get("phase_at") or row.get("updated_at")
                            mapped.append(built)
                index.put_sessions(tx, mapped)
                after = rows[-1]["id"] if len(rows) == BATCH else "done"
                index.set_cursor(tx, key, after, now=now)
            if after == "done":
                return

    # @beacon[
    #   id=engine-meta@Meta._lifecycle_fix1_reclassify,
    #   slice_labels=opc-engine,opc-session-lifecycle,
    #   kind=ast,
    #   comment=Reclassify historical closed unspawned Claude launches and unattached Neon sessions once from stored cards in bounded transactions; cursor and updates commit together and done performs no more writes.,
    # ]
    def _lifecycle_fix1_reclassify(self, now: float) -> None:
        """Crash-resumable A1 Fix 1 pass; no schema change and no runtime or Workflowy reads."""
        key = "sessions.lifecycle_a1_fix1"
        mark = (index.cursors(self.store).get(key) or {}).get("cursor")
        if mark == "done":
            return
        after = mark or ""
        while True:
            rows = [index._row(r) for r in self.store.read(
                "SELECT * FROM meta_sessions WHERE state='closed' AND id > ? ORDER BY id LIMIT ?", (after, BATCH))]
            with self.store.write("meta") as tx:
                mapped = []
                for row in rows:
                    built = _lifecycle(row, prior=row, now=now)
                    if built.get("state") == "ended" and built.get("end_reason") in ("launch_failed", "no_native_id"):
                        mapped.append(built)
                index.put_sessions(tx, mapped)
                after = rows[-1]["id"] if len(rows) == BATCH else "done"
                index.set_cursor(tx, key, after, now=now)
            if after == "done":
                return

    def _read_seats_tenures(self, *, scope: str | None = None, session: str | None = None,
                            role: str | None = None, order_open_first: bool = True) -> list[dict]:
        """Read tenure authority, optionally in strict composite keyset order rather than holder-first order."""
        if not self.store.table_exists("seats_tenures"):
            return []
        where, args = [], []
        for column, value in (("scope", scope), ("session", session), ("role", role)):
            if value is not None:
                where.append(f"{column}=?")
                args.append(value)
        order = "(state = 'open') DESC, number DESC, sub_ordinal DESC" if order_open_first else (
            "number DESC, sub_ordinal DESC")
        rows = self.store.read(
            "SELECT * FROM seats_tenures" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY " + order, tuple(args))
        out = []
        for row in rows:
            item = dict(row)
            try:
                briefs = json.loads(item.get("briefs_json") or "[]")
            except (TypeError, ValueError):
                briefs = []
            item["briefs"] = briefs if isinstance(briefs, list) else []
            human = item.get("human_present")
            item["human_present"] = None if human is None else bool(human)
            item["tenure_state"] = item.get("state")
            out.append(item)
        return out

    def _read_mirror_conflicts(self, scope: str) -> list[str]:
        """Read P2's mirror conflicts for one scope, read-only and empty when that table is not present."""
        if not self.store.table_exists("seats_mirror_conflicts"):
            return []
        return [str(row["detail"]) for row in self.store.read(
            "SELECT detail FROM seats_mirror_conflicts WHERE scope=?", (scope,))]

    # @beacon[
    #   id=engine-meta@_mirror_conflicts_for,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=One O(1) grouped read of seats_mirror_conflicts for a whole program listing, 500 handles a chunk, so a page never runs one query per program.,
    # ]
    def _mirror_conflicts_for(self, handles: Sequence[str]) -> dict[str, list[str]]:
        """P2's mirror conflicts for many programs at once: ``{handle: [detail]}``, empty for a program with none."""
        want = [handle for handle in dict.fromkeys(handles or ()) if handle]
        out: dict[str, list[str]] = {handle: [] for handle in want}
        if not want or not self.store.table_exists("seats_mirror_conflicts"):
            return out
        for at in range(0, len(want), BATCH):
            chunk = want[at:at + BATCH]
            for row in self.store.read(
                    "SELECT scope, detail FROM seats_mirror_conflicts WHERE scope IN ("
                    + ",".join("?" * len(chunk)) + ")", tuple(f"program:{handle}" for handle in chunk)):
                scope = str(row["scope"] or "")
                if scope.startswith("program:") and scope[len("program:"):] in out:
                    out[scope[len("program:"):]].append(str(row["detail"]))
        return out

    # @beacon[
    #   id=engine-meta@_primary_tenures_for,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=One O(1) grouped read of the primary Manager tenures for a whole session batch, 500 ids a chunk, open and highest number first, so a listing never runs one seats_tenures query per session.,
    # ]
    def _primary_tenures_for(self, session_ids: Sequence[str]) -> dict[str, dict]:
        """Each session's primary Manager tenure (``scope=''``, ``role='primary'``), open and highest first."""
        want = [sid for sid in dict.fromkeys(session_ids or ()) if sid]
        out: dict[str, dict] = {}
        if not want or not self.store.table_exists("seats_tenures"):
            return out
        for at in range(0, len(want), BATCH):
            chunk = want[at:at + BATCH]
            for row in self.store.read(
                    "SELECT * FROM seats_tenures WHERE scope = '' AND role = 'primary' AND session IN ("
                    + ",".join("?" * len(chunk)) + ") "
                    "ORDER BY (state = 'open') DESC, number DESC, sub_ordinal DESC", tuple(chunk)):
                out.setdefault(row["session"], dict(row))
        return out

    def _observe_mirror_roots(self, report: dict, *, seals=_UNSET):
        """Observe raw root mirrors for active unsealed programs with an open conductor tenure, bounded per pass.

        Roots whose writes appear in the NEXUS write journal are already fed into ``last_mirror_observations`` by
        ``_records``; this pass polls at most ``MIRROR_OBSERVE_PER_PASS`` remaining active unsealed roots round-robin
        so hand edits in Workflowy are noticed without crawling sealed, archived, ended, or finished history.
        ``seals``: the pass's one batch probe when the caller already made it (``_UNSET``: this call makes it); the
        probe (``_UNSET`` when none was needed) is returned so the pass's program-summary materialization reuses the
        same batch instead of probing a second time. ``seals_as_of`` rides beside it: the ``engine_events`` high-water
        id read just BEFORE that probe (``_UNSET`` when this call made none), so the materialization can tell whether
        a ``prog.sealed`` / ``prog.reopened`` transition landed after the snapshot it is about to reuse.
        """
        if not self.store.table_exists("seats_tenures"):
            return seals, _UNSET
        open_scopes = self.store.read(
            "SELECT DISTINCT scope FROM seats_tenures "
            "WHERE scope LIKE 'program:%' AND role='conductor' AND state='open' ORDER BY scope"
        )
        if not open_scopes:
            return seals, _UNSET
        if seals is _UNSET:
            seals_as_of = int(self.store.read(
                "SELECT COALESCE(MAX(id), 0) AS id FROM engine_events")[0]["id"] or 0)
            seals = self._seals()
        else:
            seals_as_of = _UNSET
        if seals is _SEALS_FAILED:
            return seals, seals_as_of   # fail closed: never treat sealed programs as unsealed when seals cannot be read
        candidates = [str(row["scope"])[len("program:"):] for row in open_scopes]
        progs = {p["handle"]: p for p in index.programs(self.store)}
        summaries = index.program_summaries_by_handles(self.store, candidates)
        port = self.feeds.get("records")
        eligible: list[str] = []
        for handle in candidates:
            if handle in self.last_mirror_observations:
                continue
            prog = progs.get(handle) or {}
            if str(prog.get("name") or "").lstrip().startswith("⚠️"):
                continue
            if prog.get("status") in ("done", "halted", "sealed"):
                continue
            if seals is not None:
                seal_line = seals.get(_core(handle)) or seals.get(handle) if isinstance(seals, Mapping) else None
            else:
                seal_line = _quiet(port.seal, handle) if hasattr(port, "seal") else None
            if rules.lifecycle(seal_line, (prog.get("records") or {}).get("seal"), None)["sealed"]:
                continue
            summary = summaries.get(handle)
            if summary is not None:
                if str(summary.get("name") or "").lstrip().startswith("⚠️"):
                    continue
                if summary.get("status") in ("sealed", "done", "halted"):
                    continue
            eligible.append(handle)
        if not eligible:
            self._mirror_observe_cursor = None
            return seals, seals_as_of
        if len(eligible) <= MIRROR_OBSERVE_PER_PASS:
            batch = eligible
            self._mirror_observe_cursor = None
        else:
            after = [h for h in eligible if self._mirror_observe_cursor is None or h > self._mirror_observe_cursor]
            if not after:
                after = eligible
            batch = after[:MIRROR_OBSERVE_PER_PASS]
            if len(batch) < MIRROR_OBSERVE_PER_PASS:
                batch = batch + [h for h in eligible if h not in batch][:MIRROR_OBSERVE_PER_PASS - len(batch)]
            self._mirror_observe_cursor = batch[-1]
        mark = pass_mark()
        for handle in batch:
            if missed_since(mark):
                break
            try:
                self.last_mirror_reads += 1
                root = self.feeds["records"].root(handle)
            except Exception as error:  # noqa: BLE001 — one unread root never stops the pass
                report["errors"].append(f"mirror {handle}: {type(error).__name__}")
                if isinstance(error, WorkflowyUnreachable) or missed_since(mark):
                    break
                continue
            if root is not None:
                self.last_mirror_observations[handle] = _feeds.raw_mirror_rows(root.get("note") or "")
        return seals, seals_as_of

    def ineligible_mirror_conflict_scopes(self, extra_scopes=None) -> list[str]:
        """The ``program:<handle>`` scopes whose stored mirror conflicts can never clear: sealed or archived programs.

        A sealed or archived program's root keeps its last mirror as history, so a conflict recorded there is stale
        residue forever (the live failure this answers: a sealed program warned about on every listing). The answer
        covers the union of the stored ``seats_mirror_conflicts`` scopes and the caller's ``extra_scopes`` — a
        ``program:<handle>`` scope or a bare handle — so the Keeper can also skip a sealed program whose root was
        never observed and which carries no conflict row at all. Archived is read from the ⚠️ node name alone, which
        is safe even when the seal index cannot be read; sealed is read only when ``self._seals()`` answered
        (``_SEALS_FAILED`` fails CLOSED: no scope is called sealed on an unread seal index, so a live program is
        never pruned; a store whose seal index is not migrated yet — ``ProgNotMigrated`` — fails closed the same way
        and never crashes the keeper's mirror step). Every candidate is looked up by handle (``index.program``) with
        one batched summary read, so a five-second pass never scans the whole ``meta_programs`` table. Read-only:
        the caller
        (``seats.mirror.reconcile_mirror``) owns the one delete, and that module never imports Meta or names a
        ``meta_*`` table (Guard #1–#2)."""
        stored: list[str] = []
        if self.store.table_exists("seats_mirror_conflicts"):
            stored = [str(row["scope"]) for row in self.store.read(
                "SELECT scope FROM seats_mirror_conflicts WHERE scope LIKE 'program:%' ORDER BY scope")]
        handles: list[str] = []
        seen: set[str] = set()
        for raw in (*stored, *(extra_scopes or ())):
            handle = _mirror_scope_handle(raw)
            if handle and handle not in seen:
                seen.add(handle)
                handles.append(handle)
        if not handles:
            return []
        summaries = index.program_summaries_by_handles(self.store, handles)
        try:
            seals = self._seals()
        except ProgNotMigrated:
            seals = _SEALS_FAILED   # the seal index is not readable yet: fail CLOSED, never "not sealed"
        port = self.feeds.get("records")
        out = []
        for handle in handles:
            prog = index.program(self.store, handle) or {}
            summary = summaries.get(handle) or {}
            archived = (str(prog.get("name") or "").lstrip().startswith("⚠️")
                        or str(summary.get("name") or "").lstrip().startswith("⚠️"))
            sealed = False
            if seals is not _SEALS_FAILED:
                if seals is not None and isinstance(seals, Mapping):
                    seal_line = seals.get(_core(handle)) or seals.get(handle)
                else:
                    seal_line = _quiet(port.seal, handle) if hasattr(port, "seal") else None
                sealed = (prog.get("status") == "sealed"
                          or summary.get("status") == "sealed"
                          or rules.lifecycle(seal_line, (prog.get("records") or {}).get("seal"), None)["sealed"])
            if archived or sealed:
                out.append(f"program:{handle}")
        return sorted(set(out))

    # @beacon[
    #   id=engine-meta@_owners,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Build the shared ownership ladder from open seats_tenures bindings, typed launch metadata and linked ancestors. Cold reads may fetch missing ancestors through the bounded link walk using this Meta's feeds and pure stored-card row converter, never a per-row live watch reader; indexed passes do not. Conflicting facts remain problems, and titles never establish program ownership.,
    # ]
    def _owners(self, rows: dict[str, dict], *, roots: dict[str, list] | None = None,
                fetch: bool = False, catalog=None) -> rules.RunningOwners:
        """The ownership ladder over ``rows`` (``{id: row}``), their linked ancestors (the index's; with ``fetch``, read
        from their backend when the index lacks them) and every program's registry bindings: the index's, overlaid by
        ``roots`` (``{handle: registry rows}`` read now). The step and cold reads judge a session by it alike; fetched
        rows use this Meta's feeds and the pure stored-card converter, not a per-row live watch reader. ``catalog``:
        one hoisted session-kind catalog for the whole ladder (no stat per member)."""
        sessions = {sid: row.get("facts") or {} for sid, row in rows.items()}
        pending = {p for f in sessions.values() for p in rules.links(f)} - set(sessions)
        for _ in range(LINK_DEPTH):
            if not pending:
                break
            found = {r["id"]: r.get("facts") or {} for r in index.sessions(self.store, ids=pending)}
            for parent in sorted(pending - set(found)) if fetch else ():
                got = _quiet(lambda p: self._port(rules.backend_of(p)).session(p), parent)
                if got:      # an unread parent: the ladder says so (session/parent absent)
                    found[parent] = _row_of(rules.backend_of(parent), got).get("facts") or {}
            sessions.update(found)
            pending = {p for f in found.values() for p in rules.links(f)} - set(sessions)
        names = {p["handle"]: p.get("name") for p in index.programs(self.store)}
        grouped: dict[str, list[dict]] = {}
        for tenure in self._read_seats_tenures():
            scope = str(tenure.get("scope") or "")
            if scope.startswith("program:"):
                grouped.setdefault(scope[len("program:"):], []).append(tenure)
        registries = {}
        for handle, tenures in grouped.items():
            registry = [{"number": t.get("number"), "session": t.get("session"),
                         "execution": {"backend": t.get("backend"), "id": t.get("session")}}
                        for t in tenures if t.get("session")]
            registries[handle] = (names.get(handle), registry)
        for handle, registry in (roots or {}).items():
            # A root read now may still carry pre-cutover mirror rows the authority has not been backfilled with:
            # union them in by session instead of replacing the seats_tenures rows (a cold read must never lose a
            # tenure outside the bounded mirror; the mirror is the root's human copy, never the authority).
            name, base = registries.get(handle) or (names.get(handle), [])
            merged = list(base)
            seen = {rules.row_session_id(r) for r in merged if rules.row_session_id(r)}
            for row in registry or []:
                sid = rules.row_session_id(row)
                if sid and sid not in seen:
                    merged.append(row)
                    seen.add(sid)
            registries[handle] = (name, merged)
        return rules.RunningOwners([{**f, "id": sid} for sid, f in sessions.items()], {
            handle: {"validated": True, "name": name, "registry_rows": registry,
                     "registry": [s for s in (rules.row_session_id(r) for r in registry) if s]}
            for handle, (name, registry) in registries.items()}, catalog=catalog)

    def _rebind(self, plan: "_Plan", now: float) -> None:
        """A registry read this pass binds its sessions now, not only when they next change (§4: the registry binding
        is the ladder's first rung): each indexed session a newly read registry binds is judged again by the one
        ladder with this pass's registries, and moves when its answer did. No event: a binding learned is not a
        session started; the programs it leaves or joins are touched."""
        catalog = session_kinds.catalog()
        roots = {h: row.get("registry") or [] for h, row in plan.programs.items() if h in plan.tenures}
        bound = ({s for registry in roots.values() for s in (rules.row_session_id(r) for r in registry) if s}
                 | {t["session"] for h in roots for t in (plan.tenures.get(h) or ()) if t.get("session")})
        if not bound:
            return
        # Include descendants (parent links) of newly bound sessions so a Conductor's
        # subagent children move into the program in the same pass as their Conductor.
        pending = set(bound)
        while pending:
            more = {sid for sid, r in plan.sessions.items() if sid not in bound and r.get("parent") in pending}
            marks = ",".join("?" * len(pending))
            for r in self.store.read(f"SELECT id FROM meta_sessions WHERE parent IN ({marks})", tuple(pending)):
                if r["id"] not in bound:
                    more.add(r["id"])
            bound |= more
            pending = more
        rows = {r["id"]: r for r in index.sessions(self.store, ids=bound - set(plan.sessions))}
        rows.update({sid: dict(plan.sessions[sid]) for sid in bound & set(plan.sessions)})
        if not rows:
            return
        owners, holds, watched = (self._owners(rows, roots=roots, catalog=catalog), self._holds(),
                                  set(_quiet(self.watched) or ()))
        for sid, row in rows.items():
            was = (row.get("program"), row.get("place"), tuple(row.get("problems") or ()))
            _own(row, owners.owner(sid), holds.get(sid), watched, catalog=catalog)
            if (row["program"], row["place"], tuple(row["problems"])) == was:
                continue
            row["updated_at"] = now
            plan.sessions[sid] = row
            plan.touched |= {p for p in (row["program"], was[0]) if p}

    # @beacon[
    #   id=engine-meta@_holds,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Read standing holders from the attached Seats object using its current declared role names on every call. Minimal holder-only readers use the TOML names dynamically; no Seats import, fallback vocabulary or independent holder policy.,
    # ]
    def _holds(self) -> dict[str, str]:
        """Current standing holders in ONE SQL read (W4-E O(1)), over attached role declarations or TOML.

        The wide ``seats_tenures`` (``scope=''``, ``state='open'``) is read once, never one ``seats.holder`` query per
        declared role; a role without its own open row still resolves through ``Seats.holder`` (the elected fallback
        and declaration rules stay the owner's), so the ``{session: role}`` answer is unchanged.
        """
        out = {}
        if self.seats is None:
            return out
        declared = getattr(getattr(self.seats, "roles", None), "roles", None)
        names = tuple(declared) if declared is not None else _standing_role_names()
        rows = []
        ddl = self.store.table_sql("seats_tenures")
        if ddl is not None:
            wide = "scope" in ddl.lower() and "state" in ddl.lower()
            if wide:
                rows = self.store.read("SELECT * FROM seats_tenures WHERE scope = '' AND state = 'open'")
            else:
                rows = self.store.read("SELECT * FROM seats_tenures WHERE ended_at IS NULL")
        by_role: dict[str, dict] = {}
        for row in rows:
            by_role.setdefault(row["role"], dict(row))
        for role in names:
            found = by_role.get(role)
            if found is None:
                try:
                    tenure = self.seats.holder(role)
                except Exception:  # noqa: BLE001 — a role not declared or unreadable: no tenure from it
                    continue
                if tenure is not None and getattr(tenure, "session", None):
                    out.setdefault(tenure.session, role)
                continue
            if found.get("session"):
                out.setdefault(found["session"], role)
        return out

    # @beacon[
    #   id=engine-meta@_records,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Re-read tracked roots, direct-child arrivals, already indexed socket nodes and any socket holding durable landing truth on accepted journal writes, coalescing each affected record within the pass. Child writes refresh local card files; the typed policy and pause authorities are prog_records and are never read back from Workflowy here. Ordinary read errors remain reported findings; only the keeper deadline explicitly holds this journal cursor for retry.,
    # ]
    def _records(self, lines: list[dict], now: float, report: dict, *, infer=None) -> "_Plan":
        """Journal lines under a tracked root: its registry and records, its children or one socket re-read once this
        pass; a write to one of the root's children (its 📇 card among them) re-reads the card's local file only. An
        edit names no parent (the write journal's ``parent`` is a create's or a move's): the node above its target is
        read from its ``ancestors``, so ``oc.sh card``'s edit of the 📇 card re-reads it (I0OST4). W6-Engine-Typed: a
        socket whose durable landing truth exists is read even when its program is not yet re-indexed, and the typed
        policy/pause authorities are never re-read from Workflowy YAML here."""
        out = _Plan()
        progs = {p["root_id"]: p for p in index.programs(self.store) if p.get("root_id")}
        legs = {}
        for p in progs.values():
            for leg in index.legs(self.store, p["handle"]):
                if leg.get("node"):
                    legs[leg["node"]] = leg
        # W6-Engine-Typed: a socket's DURABLE landing truth outlives a rebuild (meta_leg_landings is outside
        # index.TABLES), so a journal edit to that socket is still read while its program is not yet re-indexed,
        # and a same-episode `## Continuation` is observed on the first pass after the rebuild.
        durable_sockets = (self.store.read("SELECT socket FROM meta_leg_landings")
                           if self.store.table_exists("meta_leg_landings") else ())
        for landing in durable_sockets:
            socket = landing["socket"]
            known = index.leg(self.store, socket) or {"socket": socket}
            legs.setdefault(socket, known)
            if known.get("node"):
                legs.setdefault(known["node"], known)
        registry, children, sockets, cards = set(), set(), set(), set()
        for line in lines:
            if line.get("outcome") not in (None, "accepted"):
                continue
            target, parent = line.get("target"), line.get("parent")
            if target in progs:
                registry.add(progs[target]["handle"])
            under = parent or _above(line)
            if under in progs:
                handle = progs[under]["handle"]
                cards.add(handle)
                if line.get("kind") == "create":
                    children.add(handle)
            for node in (target, parent):
                if node in legs:
                    sockets.add(legs[node]["socket"])
        for handle in sorted(registry):
            try:
                self._read_registry(handle, out, now)
            except Exception as error:  # noqa: BLE001
                report["errors"].append(f"registry {handle}: {type(error).__name__}")
        for handle in sorted(cards - registry):   # a root re-read reads its card too
            try:
                self._read_card(handle, out, now)
            except Exception as error:  # noqa: BLE001
                report["errors"].append(f"card {handle}: {type(error).__name__}")
        for handle in sorted(children):
            try:
                self._read_children(handle, out, now, infer=infer)
            except Exception as error:  # noqa: BLE001
                report["errors"].append(f"children {handle}: {type(error).__name__}")
        for socket in sorted(sockets):
            try:
                self._read_socket(socket, out, now)
            except Exception as error:  # noqa: BLE001
                report["errors"].append(f"socket {socket}: {type(error).__name__}")
        return out

    def _first_seen_programs(self, plan: "_Plan", now: float, report: dict, *, infer=None) -> "_Plan":
        """A program first seen (a tracked session names it) is read from its records, one a pass: this pass's
        touched programs first, then the backlog of every program indexed sessions name whose discovery never
        completed. Only a row with ``read_at`` set is known: a program a launch seeded synchronously
        (``read_at IS NULL``, ``root_id IS NULL``) still gets its first read."""
        out = _Plan()
        known = {p["handle"] for p in index.programs(self.store) if p.get("read_at") is not None} | set(plan.programs)
        backlog = list(dict.fromkeys([*sorted(plan.touched), *index.unindexed_programs(self.store)]))
        todo = [h for h in backlog if h not in known and str(h).startswith("[ap:")][:FRESH_PER_PASS]
        for handle in todo:
            try:
                root = self.feeds["records"].root(handle)
                if root is None:
                    continue
                self._program_row(handle, root, out, now, first=True)
                self._read_children(handle, out, now, announce=False, infer=infer)   # existing legs are history
            except Exception as error:  # noqa: BLE001 — read again when it is next touched
                report["errors"].append(f"program {handle}: {type(error).__name__}")
        return out

    def _program_row(self, handle: str, root: dict, out: "_Plan", now: float, *, first: bool = False) -> dict:
        """A program's index row from its root read now: its registry and the records a ring reads (R7). Dan's pause
        is NOT read from a root (W6-Engine-Typed): once ``prog_meta['engine_typed_migrated_at']`` is set
        ``prog_records(kind='pause')`` is the one pause authority, its transitions emit ``prog.pause_changed`` from
        ``ProgRecords.set_pause``/``clear_pause``, and ``records['pause']``/``records['pause_dropped']`` stay None
        here, so a Workflowy block can never override SQLite truth. Its waits, milestones and stop (U04,
        ``rules.program_records``) come from the same card read, over the row's earlier records."""
        note = root.get("note") or ""
        rows = _feeds.raw_mirror_rows(note)
        self.last_mirror_observations[handle] = rows
        old = index.program(self.store, handle) or {}
        # held: the row's earlier records, the one previous state every keeper below reads. This function keeps U03's
        # resume (an unread card keeps the one last read); rules.program_records keeps only U04's three readings (an
        # unread card's last good reading, stale)
        held = old.get("records") or {}
        quick = rules.quick_records(note)
        card, raw = self._card(handle)                  # one card read: its Result part and resume, and the raw record
        records = {"quick": quick, "resumed_at": held.get("resumed_at"), **card, "seal": rules.seal_pointer(note),
                   "pause": None, "pause_dropped": None,
                   "read_at": now}
        records.update(rules.program_records(quick, raw, card["why"], held, core=_core(handle), read_at=now))
        row = {**old, "handle": handle, "core": _core(handle), "root_id": root.get("id") or old.get("root_id"),
               "name": _name(root.get("name")) or old.get("name"), "kind": rules.program_kind(note),
               "promoted": old.get("promoted"), "status": _quick_state(note) or old.get("status"),
               "registry": rows, "read_at": now, "version": int(old.get("version") or 0), "updated_at": now,
               "records": records}
        # W6-Engine-Typed: the typed policy authority is prog_records(kind='program_config'), seeded at launch and by
        # the one-time cutover; the keeper never reads policy YAML back into it (the legacy meta_programs cache columns
        # are no longer written by index.put_program), and a Workflowy pause block is never read here at all:
        # Meta._program_view reads ProgRecords.pause the moment prog_meta['engine_typed_migrated_at'] is set.
        tenures = self._read_seats_tenures(scope=f"program:{handle}", role="conductor")
        row["conductor"], row["conductor_n"] = self._remembered(old, tenures)
        if not first and (row["conductor"], row["conductor_n"]) != (old.get("conductor"), old.get("conductor_n")) \
                and row["conductor"] and row["conductor_n"] is not None:
            out.events.append(("conductor.seated", now, {"program": handle, "session": row["conductor"],
                                                         "subject": f"-{int(row['conductor_n']):03d}",
                                                         "number": int(row["conductor_n"])}))
        out.tenures[handle] = tenures
        out.programs[handle] = row
        out.touched.add(handle)
        return row

    # @beacon[
    #   id=engine-meta@set_program_meta,
    #   slice_labels=opc-program-core,opc-engine,opc-room-api,
    #   kind=ast,
    #   comment=W6-Engine-Typed: the one writer of a program's DURABLE metadata (meta_program_truth: sensitivity class, job/card pointers, SkyView, Brief and Project Map APs, source commit, reusing the existing kind) and of its rebuildable meta_programs projection in ONE Store.write('meta') transaction; an explicit expected_version is an integer compare-and-set, every AP pointer is canonicalized or refused, and a hand-created root gains its 'standard' row through the keeper's INSERT OR IGNORE path.,
    # ]
    def set_program_meta(self, program: str, *, root_id: Any = _UNSET, sensitivity_class: Any = _UNSET,
                         job_ap: Any = _UNSET, card_node_uuid: Any = _UNSET, working_notes_uuid: Any = _UNSET,
                         skyview_ap: Any = _UNSET, brief_ap: Any = _UNSET, project_map_ap: Any = _UNSET,
                         source_commit: Any = _UNSET, kind: Any = _UNSET,
                         expected_version: int | None = None) -> dict:
        """Write durable truth and project it onto ``meta_programs``; → the saved ``meta_program_truth`` row."""
        handle = rules.program_handle(program) or str(program)
        core = ap_core(handle)
        if core is None:
            raise ValueError(f"a program handle is a bracketed [ap:CORE], not {program!r}")
        handle = f"[ap:{core}]"
        supplied = {"root_id": root_id, "sensitivity_class": sensitivity_class, "job_ap": job_ap,
                    "card_node_uuid": card_node_uuid, "working_notes_uuid": working_notes_uuid,
                    "skyview_ap": skyview_ap, "brief_ap": brief_ap, "project_map_ap": project_map_ap,
                    "source_commit": source_commit, "kind": kind}
        clean: dict[str, Any] = {}
        for key, value in supplied.items():
            if value is _UNSET:
                continue
            if value is not None:
                if key in ("job_ap", "skyview_ap", "brief_ap", "project_map_ap"):
                    core = ap_core(str(value).strip())
                    if core is None:
                        raise ValueError(f"{key} is one bracketed [ap:…] handle, not {value!r}")
                    value = f"[ap:{core}]"
                elif key == "sensitivity_class":
                    if value not in ("standard", "company_restricted"):
                        raise ValueError(f"sensitivity_class is standard or company_restricted, not {value!r}")
                elif key == "kind":
                    if value not in ("quick", "full"):
                        raise ValueError(f"kind is quick or full, not {value!r}")
                else:
                    value = str(value).strip() or None
            clean[key] = value
        index.ensure(self.store)
        record_kinds.ensure(self.store)
        now = float(self.clock())
        with self.store.write("meta") as tx:
            existing = record_kinds.program_truth(tx, handle)
            if expected_version is not None and (
                    existing is None or int(existing.get("version") or 0) != int(expected_version)):
                raise ProgConflict(f"{handle} program truth changed under expected version "
                                   f"{expected_version}; nothing written")
            row = {**{column: (existing or {}).get(column) for column in record_kinds.TRUTH_COLUMNS
                      if column not in ("version", "updated_at")}, **clean,
                   "handle": handle, "core": ap_core(handle) or handle[4:-1], "updated_at": now}
            saved = record_kinds.put_program_truth(tx, row)
            projection = index.program(self.store, handle)
            merged = dict(projection or {"handle": handle, "core": row["core"], "name": None,
                                         "registry": [], "version": 0})
            for column in index.PROGRAM_TYPED_COLUMNS:
                merged[column] = ((saved.get(column) or "standard") if column == "sensitivity_class"
                                  else saved.get(column))
            if saved.get("kind") is not None:
                merged["kind"] = saved["kind"]
            if saved.get("root_id") is not None:
                merged["root_id"] = saved["root_id"]
            merged.update(handle=handle, updated_at=now)
            index.put_program(tx, merged)
            return dict(saved)

    def _project_landing(self, tx, saved: dict, now: float) -> None:
        """Project one durable landing row onto ``meta_legs`` (only when the rebuildable index holds that table).

        ``index.put_leg`` reads the durable row back inside this same transaction and carries every landing column,
        so this writes the leg's surviving row with the durable truth laid over it.
        """
        if not tx.store.table_exists("meta_legs"):
            return
        leg = index.leg(tx.store, saved["socket"]) or {}
        index.put_leg(tx, {**leg, "socket": saved["socket"],
                           "program": saved.get("program") or leg.get("program"),
                           "read_at": leg.get("read_at") or now})

    # @beacon[
    #   id=engine-meta@land_leg,
    #   slice_labels=opc-program-core,opc-engine,opc-room-api,
    #   kind=ast,
    #   comment=Land through existing CAS and reopened-episode fences in one meta transaction. Live typed_api requires execution and input ids; historical settlement rejects statuses outside done or partial before I/O and proves an all-closed complete cohort or frozen ancestry with idle none/closed episodes, recording legacy_heading with episode_settled 1.,
    # ]
    def land_leg(self, socket: str, *, status: str, outcome: str,
                 result_execution_id: str | None = None, result_input_uuid: str | None = None,
                 human_ap: str | None = None, landing_heading_line: int | None = None,
                 landing_heading_text: str | None = None, expected_seq: int | None = None,
                 allow_same_episode: bool = False, note_revision: str | None = None,
                 landing_source: str = "typed_api", settle_historical: bool = False,
                 confirm_frozen: bool = False) -> dict:
        """Land an attributed episode or a done/partial historical settlement, retaining CAS and reopen fences."""
        from ..prog import ProgRecords  # noqa: F401 — the cutover gate lives on prog_meta; imported by the readers
        canonical = index.socket_handle(socket)
        if not canonical:
            raise ValueError(f"a socket handle is a bracketed [ap:CORE], not {socket!r}")
        if status not in record_kinds.LANDING_STATUSES:
            raise ValueError(f"status is one of {', '.join(record_kinds.LANDING_STATUSES)}, not {status!r}")
        if outcome not in record_kinds.LANDING_OUTCOMES:
            raise ValueError(f"outcome is one of {', '.join(record_kinds.LANDING_OUTCOMES)}, not {outcome!r}")
        if landing_source not in record_kinds.LANDING_SOURCES:
            raise ValueError(f"landing_source is one of {', '.join(record_kinds.LANDING_SOURCES)}, "
                             f"not {landing_source!r}")
        if settle_historical and status not in ("done", "partial"):
            raise ValueError(f"historical settlement requires status done or partial, not {status!r}")
        on = self._on_socket(canonical) if settle_historical else None
        frozen_verified = False
        frozen_cohort = None
        if settle_historical:
            if not self._historical_closed(on):
                frozen_verified = bool(confirm_frozen and self._historical_frozen(canonical, on))
                if not frozen_verified:
                    raise MetaLegConflict(
                        f"{canonical}: historical settlement needs a non-empty complete all-closed cohort, or "
                        "confirmed live frozen ancestry with idle open sessions (nothing written)")
                frozen_cohort = on
            current = rules.current_episode(on)
            result_execution_id = result_execution_id or (current[0] if current else None)
            result_input_uuid = result_input_uuid or (current[1] if current else None)
            landing_source = "legacy_heading"
        if not isinstance(result_execution_id, str) or not result_execution_id.strip():
            raise ValueError("result_execution_id is a non-empty session id")
        parse_session_id(result_execution_id)
        if result_input_uuid is not None and (
                not isinstance(result_input_uuid, str) or not result_input_uuid.strip()):
            raise ValueError("result_input_uuid is a non-empty input id")
        if not settle_historical and not result_input_uuid:
            raise ValueError("result_input_uuid is a non-empty input id")
        if expected_seq is not None and (isinstance(expected_seq, bool) or not isinstance(expected_seq, int)):
            raise ValueError("expected_seq is the integer landing sequence")
        if human_ap is not None and ap_core(str(human_ap).strip()) is None:
            raise ValueError(f"human_ap is one bracketed [ap:…] handle, not {human_ap!r}")
        record_kinds.ensure(self.store)
        index.ensure(self.store)
        now = float(self.clock())
        with self.store.write("meta") as tx:
            existing = record_kinds.leg_landing(tx, canonical)
            seq = int(existing["landing_seq"]) if existing is not None else None
            if existing is not None:
                if expected_seq is None or int(expected_seq) != seq:
                    raise MetaLegConflict(
                        f"{canonical} is at landing sequence {seq}; pass expected_seq={seq} (nothing written)")
                if ((existing.get("reopened_from_execution_id"), existing.get("reopened_from_input_uuid"))
                        == (result_execution_id, result_input_uuid)) and not (
                        allow_same_episode and int(expected_seq) == seq):
                    raise MetaLegStaleEpisode(
                        f"{canonical} was reopened from {result_execution_id} · {result_input_uuid}: that episode "
                        f"cannot land again without the typed allowance (nothing written)")
            # Recheck the indexed cohort under the same writer transaction as the landing.
            on = self._on_socket(canonical)
            if settle_historical and not self._historical_closed(on) and not (
                    frozen_verified and on == frozen_cohort):
                raise MetaLegConflict(f"{canonical}: the historical cohort changed (nothing written)")
            current = rules.current_episode(on)
            if not settle_historical and current is not None and not rules.landing_counts(
                    {"execution_id": result_execution_id, "message_uuid": result_input_uuid}, current):
                raise MetaLegStaleEpisode(
                    f"{canonical}'s current episode is {current[0]} · {current[1]}: an earlier landing is stale "
                    "(nothing written)")
            applied = now if status in ("done", "partial") else None
            row = {"socket": canonical,
                   "program": (existing or {}).get("program")
                   or (index.leg(self.store, canonical) or {}).get("program"),
                   "status": status, "outcome": outcome, "landing_source": landing_source,
                   "landing_seq": (seq + 1) if seq is not None else 1,
                   "landing_heading_line": landing_heading_line, "landing_heading_text": landing_heading_text,
                   "human_ap": human_ap, "result_execution_id": result_execution_id,
                   "result_input_uuid": result_input_uuid, "reopened_from_execution_id": None,
                   "reopened_from_input_uuid": None, "reopened_at": None, "note_revision": note_revision,
                   "landed_at": applied, "updated_at": now, "episode_settled": int(settle_historical)}
            saved = record_kinds.put_leg_landing(tx, row)
            self._project_landing(tx, saved, now)
            tx.event("leg.changed", at=now, program=saved.get("program"), subject=canonical,
                     status=saved["status"], heading=landing_heading_text, landing_source=landing_source)
            return dict(saved)

    def _historical_closed(self, on_sessions) -> bool:
        """The shared automated/operator historical gate: non-empty, complete session coverage, all closed."""
        coverage = self._listing(self._coverage())
        return bool(on_sessions) and all(
            is_not_offered(coverage.get(backend))
            or (coverage_state(coverage.get(backend)) == "ok" and not is_incomplete(coverage.get(backend)))
            for backend in BACKENDS) and all(row.get("state") in ("closed", "ended") for row in on_sessions)

    # @beacon[
    #   id=engine-meta@_historical_frozen,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Verify historical frozen ancestry and fresh cards for every open indexed session; only idle turns with none or closed episodes are positive evidence. Unknown or unreadable episodes fail closed; never reads closure_state or writes Workflowy.,
    # ]
    def _historical_frozen(self, socket: str, on_sessions) -> bool:
        """Read frozen ancestry and every open session's idle none/closed episode; no writes."""
        async def read(wf):
            reply = json.loads(await wf.call("node", "ancestors", {
                "node_handle": socket, "detail": "full", "metrics": False, "markers": False}))
            rows = reply.get("rows") if isinstance(reply, dict) and reply.get("success") else None
            return bool(rows) and any(str(tag).lstrip("#") == "frozen"
                                      for row in rows for tag in row.get("tags") or ())

        try:
            frozen = self.feeds["records"]._run(read)
            if not frozen:
                return False
            for row in on_sessions:
                if row.get("state") in ("closed", "ended"):
                    continue
                card = _card(self._fresh_session(row["id"])) or {}
                episode = card.get("episode") or {}
                if ((card.get("turn") or {}).get("state") != "idle"
                        or episode.get("state") not in ("none", "closed")):
                    return False
            return True
        except Exception:  # An unreadable source is not positive frozen/idle evidence.
            return False

    # @beacon[
    #   id=engine-meta@reopen_leg,
    #   slice_labels=opc-program-core,opc-engine,opc-room-api,
    #   kind=ast,
    #   comment=Explicit CAS reopen records the prior episode and reopen time clears landed_at outcome and episode_settled to 0 then bumps the sequence and projects onto meta_legs with leg.changed in one meta transaction.,
    # ]
    def reopen_leg(self, socket: str, *, expected_seq: int, status: str = "running",
                   reason: str | None = None) -> dict:
        """Reopen at the exact sequence, explicitly clearing historical episode settlement."""
        canonical = index.socket_handle(socket)
        if not canonical:
            raise ValueError(f"a socket handle is a bracketed [ap:CORE], not {socket!r}")
        if isinstance(expected_seq, bool) or not isinstance(expected_seq, int):
            raise ValueError("expected_seq is the integer landing sequence")
        if status not in ("running", "dispatched"):
            raise ValueError(f"status is running or dispatched, not {status!r}")
        record_kinds.ensure(self.store)
        index.ensure(self.store)
        now = float(self.clock())
        with self.store.write("meta") as tx:
            existing = record_kinds.leg_landing(tx, canonical)
            if existing is None or int(existing["landing_seq"]) != int(expected_seq):
                raise MetaLegConflict(
                    f"{canonical} is not at landing sequence {expected_seq}; nothing written")
            row = {**{column: existing.get(column) for column in record_kinds.LANDING_COLUMNS},
                   "status": status, "outcome": None, "landed_at": None, "episode_settled": 0,
                   "reopened_from_execution_id": existing.get("result_execution_id"),
                   "reopened_from_input_uuid": existing.get("result_input_uuid"),
                   "reopened_at": now, "landing_seq": int(expected_seq) + 1, "updated_at": now}
            saved = record_kinds.put_leg_landing(tx, row)
            self._project_landing(tx, saved, now)
            tx.event("leg.changed", at=now, program=saved.get("program"), subject=canonical,
                     status=status, reason=reason, landing_source=saved.get("landing_source"))
            return dict(saved)

    def _read_registry(self, handle: str, out: "_Plan", now: float) -> None:
        try:
            root = self.feeds["records"].root(handle)
        except Exception:
            # The root read failed: the index row keeps its last records (read_again next pass); the typed policy
            # authority is prog_records and is never re-read from a failed Workflowy read here.
            raise
        if root is not None:
            self._program_row(handle, root, out, now)

    def _card(self, handle: str) -> tuple[dict, dict | None]:
        """One read of the 📇 card's local file → (the records' card fields, the raw record). The fields: its Result
        part (``rules.card_records``) and its resume stamp whatever its Result (``resumed_at``: U03, a resume ends a
        pause in every card state); an unread card is named in ``why`` (a ring decided on it says so), never guessed,
        and its resume is left out (the row keeps the one last read). The raw record (None when unread or absent) is
        what ``rules.program_records`` reads its typed sections and ``resumed_how`` from (U04): no second read."""
        try:
            card = self.feeds["records"].card(handle)
            return ({"card": rules.card_records(card),
                     "resumed_at": card.get("resumed_at") if isinstance(card, dict) else None, "why": []},
                    card if isinstance(card, dict) else None)
        except Exception as error:  # noqa: BLE001 — named: doubt, never a pick
            return {"card": None, "why": [f"its card could not be read ({type(error).__name__}: "
                                          f"{' '.join(str(error).split())[:100]})"]}, None

    def _read_card(self, handle: str, out: "_Plan", now: float, *, row: dict | None = None) -> None:
        """A write under the root, not to it: only the card is read again; the row moves only when it changed. A row
        whose records were never read (indexed before them) is read whole from its root once instead. ``row``: the
        program's row as this pass already holds it (a turn end's re-read builds on the pass's rows, not the index's).
        Its waits, milestones and stop are computed again from this one card read (U04, ``rules.program_records``)
        over the row's earlier records, the same previous state ``_program_row`` reads; the merge below still keeps an
        unread card's earlier resume (U03)."""
        row = row or out.programs.get(handle) or index.program(self.store, handle)
        if not row:
            return
        records = row.get("records")
        if not records:
            self._read_registry(handle, out, now)
            return
        card, raw = self._card(handle)
        quick, core = records.get("quick"), _core(handle)
        # unchanged when the card's fields and the readings it gives, as of the row's own read time, are the row's
        same = rules.program_records(quick, raw, card["why"], records, core=core, read_at=records.get("read_at") or now)
        if all(records.get(k) == v for k, v in {**card, **same}.items()):
            return
        fresh = {**card, **rules.program_records(quick, raw, card["why"], records, core=core, read_at=now)}
        out.programs[handle] = {**row, "records": {**records, **fresh, "read_at": now}, "updated_at": now}
        out.touched.add(handle)

    # @beacon[
    #   id=engine-meta@_read_children,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Discover direct root children whose own AP is typed socket in meta_records (one table read per listing), else judge untyped APs in memory via kinds.classify (falling back to #prog-result only when kinds are unreadable) as initially dispatched legs. Indexed rows keep their status; the keeper's infer callback persists untyped APs in the same loop. Not recursive nested-socket discovery; title status words never establish completion.,
    # ]
    def _read_children(self, handle: str, out: "_Plan", now: float, *, announce: bool = True,
                       every: bool = False, infer=None) -> None:
        """A root's children: a child whose own leading AP is a ``socket`` record is a leg (dispatched until its note
        says more), never a citation of another page's AP. The kind is the stored one (``meta_records``, typed at birth,
        by the step's inference or by a retype), read once for the listing; an AP not typed yet takes the one-time
        judge's answer (``kinds.classify``, the step's own inference) in memory. A name's tag or title words decide
        nothing here (§2.3 item 8 of [ap:E7O4O0]: legs found by stored kind), unless no kind can be read at all:
        then ``_record_kind`` keeps the ``#prog-result`` tag's reading for that pass.
        Never read from its note here (``noted`` None: ``_rehydrate`` reads it); ``announce=False`` (a program first
        seen) indexes them without a ``leg.changed``. A leg already indexed is the journal's to re-read, but a row an
        earlier engine indexed without its node takes it from this listing (W6: its writes are matched again);
        ``every`` (the fresh read) gives every listed leg over its index row instead: the index's status, else
        dispatched. The keeper's optional ``infer`` callback sees each AP-bearing child in this same loop; a cold read
        has no callback and never types records."""
        listed = [(child, own_ap(str(child.get("name") or ""))) for child in self.feeds["records"].children(handle)]
        stored = record_kinds.kinds_of(self.store, [ap for _, ap in listed if ap]) or {}
        for child, socket in listed:
            name = str(child.get("name") or "")
            if not socket:
                continue
            judged = infer(child, handle, socket) if infer is not None else None
            if _record_kind(child, handle, stored.get(socket) or judged, judge=infer is None) != "socket":
                continue
            known = out.legs.get(socket) or index.leg(self.store, socket)
            if known is not None:
                if every:
                    out.legs[socket] = {**known, "program": handle,
                                        "title": _name(name) or known.get("title"),
                                        "status": known.get("status") or "dispatched",
                                        "node": child.get("id") or known.get("node")}
                elif not known.get("node") and child.get("id"):
                    out.legs[socket] = {**known, "node": child["id"]}
                continue
            status = "dispatched"
            # dispatched_at is the socket node's created time as the record gives it, or none: never this pass's
            # clock, since a leg's dispatch is the work that ends a pause (U03, rules.worked_at)
            row = {"socket": socket, "program": handle, "line": None, "leg": None,
                   "title": _name(name), "status": status, "heading": None, "result": None,
                   "node": child.get("id"), "dispatched_at": _epoch(child.get("created")), "started_at": None,
                   "landed_at": None, "worker": None, "read_at": now}
            out.legs[socket] = row
            if announce:
                out.events.append(("leg.changed", now, {"program": handle, "subject": socket, "status": status,
                                                        "previous": None, "line": row["line"], "leg": row["leg"]}))
            out.touched.add(handle)

    # @beacon[
    #   id=engine-meta@_read_socket,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Read socket marks and attributed landing through the shared durable historical fence; a settled episode keeps its durable status and landed_at until a later episode or explicit Continuation reopens it. Retain definitive found/no-node evidence for socket_unresolved without inventing history clocks.,
    # ]
    def _read_socket(self, socket: str, out: "_Plan", now: float, *, announce: bool = True) -> bool:
        """One socket re-read (over the row this pass already holds, else the index's): its status, heading and landing
        marks (R7) and the episode its landing is attributed to with the note's revision (``_judge_landing``), and its
        node as the read names it (W6: a row an earlier engine indexed without one is matched by its writes again). The
        row moves when any of them changed, or when its status was never taken from its note (``noted``);
        ``leg.changed`` only when its status moved (one meaning) and ``announce`` (``_rehydrate``'s reads are history:
        never announced, and no start or landing time is invented for them). → whether the records returned the socket
        (False: nothing learned). Historical settlement preserves durable status and landed_at until reopened."""
        leg = out.legs.get(socket) or index.leg(self.store, socket) or {}
        found = self.feeds["records"].socket(socket)
        if getattr(self, "_watch_socket_reads", None) is not None:
            self._watch_socket_reads[socket] = found is not None
        if found is None:
            return False
        on = self._on_socket(socket)
        judged = self._judge_landing(found, on, {**leg, "socket": socket})
        durable = record_kinds.leg_landing(self.store, socket)
        settled = (record_kinds.is_episode_settled(durable, rules.current_episode(on), on)
                   and not self._newer_continuation(found, durable))
        if announce:      # a live journal read: the durable landing truth may change with the note
            planned = self._plan_landing_change(socket, found, judged, leg, now)
            if planned is not None:
                out.landings[socket] = planned
            else:
                out.landings.pop(socket, None)
        status, heading = judged["status"], judged["heading"]
        node = found.get("id") or leg.get("node")
        said = (status, judged["marker"], judged["human"])
        if said == (leg.get("status"), leg.get("marker"), leg.get("human")) and node == leg.get("node") \
                and leg.get("noted") is not None and all(judged[k] == leg.get(k) for k in ATTRIBUTION):
            return True
        moved = status != leg.get("status")
        landed = moved or judged["marker"] != leg.get("marker")
        row = {**leg, "socket": socket, "title": _name(found.get("name")) or leg.get("title"), "status": status,
               "heading": heading, "marker": judged["marker"], "human": judged["human"], "node": node, "read_at": now,
               "noted": now, **{k: judged[k] for k in ATTRIBUTION},
               "started_at": leg.get("started_at") or (now if status != "dispatched" and announce else None),
               "landed_at": durable.get("landed_at") if settled else
               None if status in OPEN_LEGS else now if landed and announce else leg.get("landed_at"),
               "worker": leg.get("worker") or (on[-1]["id"] if on else None)}
        out.legs[socket] = row
        if moved and announce:
            out.events.append(("leg.changed", now, {"program": row.get("program"), "subject": socket, "status": status,
                                                    "previous": leg.get("status"), "heading": heading,
                                                    "line": row.get("line"), "leg": row.get("leg"),
                                                    "session": row.get("worker"), **_episode(row)}))
        if row.get("program") and said != (leg.get("status"), leg.get("marker"), leg.get("human")):
            out.touched.add(row["program"])
        return True

    def _on_socket(self, socket: str) -> list[dict]:
        """The sessions on one socket, newest first: the index's, with this pass's rows over them (a step's pending
        sessions, so a socket read in the pass that saw a new input judges against it)."""
        core = index.socket_handle(socket)
        if not core:
            return []
        rows = {r["id"]: r for r in index.sessions(self.store, socket=core)}
        rows.update({sid: r for sid, r in (getattr(self, "_pending", None) or {}).items() if r.get("socket") == core})
        return sorted(rows.values(), key=lambda r: (-(r.get("created") or 0), r["id"]))

    # @beacon[
    #   id=engine-meta@_judge_landing,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Judge note markers and episode attribution for live and cold reads; consult the NULL-safe durable historical fence before comparing input ids so settled legacy NULL inputs retain their status. A genuinely later episode or newer Continuation reopens settlement rather than landing an old Result.,
    # ]
    def _judge_landing(self, found: dict, on, leg: dict | None = None) -> dict:
        """A socket read's leg fields: ``status`` and ``heading`` (``rules.leg_status`` over its marker headings), its
        ``marker`` and ``human`` (``rules.socket_marks``), its ``note_revision``, and the landing's episode
        (``execution_id``, ``message_uuid``, ``attributed``: ``named`` when its own header names it; the episode the leg
        row recorded for this same marker; else ``observed``, the socket's current episode now). A landing that is not
        the current episode's (``rules.landing_counts`` against ``rules.current_episode(on)``) leaves the leg open:
        ``running`` once a session started, else ``dispatched``. A settled historical episode instead retains durable
        status and NULL-safe attribution until later work or an explicit newer Continuation. With no landing the
        episode fields are None."""
        leg = leg or {}
        note = found.get("note")
        status, heading = rules.leg_status(note, found.get("name"), started=bool(on))
        marks = rules.socket_marks(note)
        socket = leg.get("socket") or own_ap(found.get("name") or "")
        durable = record_kinds.leg_landing(self.store, socket) if socket else None
        episode = rules.current_episode(on)
        settled = record_kinds.is_episode_settled(durable, episode, on)
        if settled and not self._newer_continuation(found, durable):
            return {"status": durable["status"],
                    "heading": durable.get("landing_heading_text") or heading,
                    "marker": marks["marker"], "human": durable.get("human_ap") or marks["human"],
                    "note_revision": rules.note_revision(note),
                    "execution_id": durable.get("result_execution_id"),
                    "message_uuid": durable.get("result_input_uuid"), "attributed": "historical"}
        named = rules.landing_attribution(note)
        current_landing = bool(named and episode and (
            named.get("execution_id"), named.get("message_uuid")) == episode and status not in OPEN_LEGS)
        if durable and durable.get("episode_settled") and not settled and not current_landing:
            return {"status": "running" if on else "dispatched", "heading": None,
                    "marker": marks["marker"], "human": marks["human"],
                    "note_revision": rules.note_revision(note),
                    "execution_id": durable.get("result_execution_id"),
                    "message_uuid": durable.get("result_input_uuid"), "attributed": "historical"}
        attribution = None
        if status not in OPEN_LEGS:
            episode = rules.current_episode(on)
            if named:
                attribution = {**named, "attributed": "named"}
            elif marks["marker"] == leg.get("marker") and leg.get("attributed"):
                attribution = {k: leg.get(k) for k in ("execution_id", "message_uuid", "attributed")}
            elif episode:
                attribution = {"execution_id": episode[0], "message_uuid": episode[1], "attributed": "observed"}
            if not rules.landing_counts(attribution, episode):
                status, heading = ("running" if on else "dispatched"), None
        return {"status": status, "heading": heading, "marker": marks["marker"], "human": marks["human"],
                "note_revision": rules.note_revision(note),
                **{k: (attribution or {}).get(k) for k in ("execution_id", "message_uuid", "attributed")}}

    # @beacon[
    #   id=engine-meta@_plan_landing_change,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Plan durable socket changes under the observed sequence: newer Continuation or a later historical episode reopens with episode_settled 0; otherwise the shared NULL-safe settlement fence prevents socket_boundary overwrite of settled legacy inputs. Valid new live landings promote through the existing boundary and CAS path.,
    # ]
    def _plan_landing_change(self, socket: str, found: dict, judged: dict, leg: dict, now: float) -> dict | None:
        """Plan a fenced reopen or boundary landing; settled historical rows are never boundary replacements."""
        durable = record_kinds.leg_landing(self.store, socket)
        marker = judged.get("marker")
        heading_line = None
        if marker and ":" in str(marker):
            try:
                heading_line = int(str(marker).split(":", 1)[0]) + 1
            except ValueError:
                heading_line = None
        revision = judged.get("note_revision")
        observed_seq = int(durable["landing_seq"]) if durable is not None else None
        on = self._on_socket(socket)
        settled = record_kinds.is_episode_settled(durable, rules.current_episode(on), on)
        if durable is not None and durable.get("status") in ("done", "partial"):
            if self._newer_continuation(found, durable) or (
                    durable.get("episode_settled") and not settled and judged.get("status") in OPEN_LEGS):
                return self._landing_plan(socket, observed_seq, "reopen", {
                    **{column: durable.get(column) for column in record_kinds.LANDING_COLUMNS},
                    "status": "running", "outcome": None, "landed_at": None, "episode_settled": 0,
                    "reopened_from_execution_id": durable.get("result_execution_id"),
                    "reopened_from_input_uuid": durable.get("result_input_uuid"),
                    "reopened_at": float(now), "landing_seq": observed_seq + 1,
                    "note_revision": revision, "updated_at": float(now)})
            if settled:
                return None      # preserve even legacy NULL input ids; no socket_boundary replacement
            if judged.get("status") in OPEN_LEGS:
                return None      # an ordinary note without a newer Continuation never rewrites durable truth
        if judged.get("status") in OPEN_LEGS or not judged.get("execution_id"):
            return None
        if durable is not None and (
                (durable.get("reopened_from_execution_id"), durable.get("reopened_from_input_uuid"))
                == (judged.get("execution_id"), judged.get("message_uuid"))):
            return None      # the episode a reopen recorded cannot land again through the boundary
        if durable is not None and (
                (durable.get("result_execution_id"), durable.get("result_input_uuid"))
                == (judged.get("execution_id"), judged.get("message_uuid"))
                and durable.get("landing_heading_line") == heading_line
                and durable.get("status") == judged.get("status")):
            return None      # this exact landing (same episode, marker and status) is already held: no churn
        return self._landing_plan(socket, observed_seq, "land", {
            "socket": socket, "program": (durable or {}).get("program") or leg.get("program"),
            "status": judged["status"], "outcome": judged["status"], "landing_source": "socket_boundary",
            "landing_seq": (observed_seq + 1) if observed_seq is not None else 1,
            "landing_heading_line": heading_line, "landing_heading_text": judged.get("heading"),
            "human_ap": judged.get("human"), "result_execution_id": judged.get("execution_id"),
            "result_input_uuid": judged.get("message_uuid"), "reopened_from_execution_id": None,
            "reopened_from_input_uuid": None, "reopened_at": None, "note_revision": revision,
            "landed_at": float(now) if judged.get("status") in ("done", "partial") else None,
            "updated_at": float(now), "episode_settled": 0})

    @staticmethod
    def _newer_continuation(found: dict, durable: dict | None) -> bool:
        """The existing Continuation reopen rule, shared by judgment and durable planning; fences are ignored."""
        if not durable or durable.get("status") not in ("done", "partial"):
            return False
        from oc_landing import read_landing
        note = found.get("note") or ""
        marker = read_landing(note)
        if marker.state != "none" or marker.line is None:
            return False
        return (marker.line + 1 > int(durable.get("landing_heading_line") or 0)
                or (float(found.get("modified_at") or 0) >
                    float(durable.get("landed_at") or durable.get("updated_at") or 0)
                    and rules.note_revision(note) != durable.get("note_revision")))

    @staticmethod
    def _landing_plan(socket: str, observed_seq: int | None, event: str, row: dict) -> dict:
        """One planned durable landing change: the row to save, its observed sequence and what moved it."""
        return {"socket": socket, "observed_seq": observed_seq, "event": event,
                "row": {column: row.get(column) for column in record_kinds.LANDING_COLUMNS}}

    # @beacon[
    #   id=engine-meta@_reattribute,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Skip sockets without an indexed leg before further reads then rejudge through the NULL-safe historical settlement fence. Preserve settled legacy NULL inputs; a genuinely later session/input reopens durable truth with episode_settled 0 under the existing sequence-fenced plan without a note read.,
    # ]
    def _reattribute(self, plan: "_Plan", now: float) -> None:
        """A reused socket never reads done on an older Result: each socket a session changed on this pass has its
        landed, attributed leg judged again against its current episode, from the leg row alone (no note read).
        Only indexed legs need further reads. Historical settlement compares input clocks before reopening, so an
        old NULL input never reopens by itself."""
        for core in sorted({row["socket"] for row in plan.sessions.values() if row.get("socket")}):
            socket = index.socket_handle(core)
            if socket in plan.legs:
                continue
            leg = index.leg(self.store, socket)
            if not leg:
                continue
            durable = record_kinds.leg_landing(self.store, socket)
            on = self._on_socket(socket)
            episode = rules.current_episode(on)
            if record_kinds.is_episode_settled(durable, episode, on):
                continue
            expired_settlement = bool(durable and durable.get("episode_settled")
                                      and durable.get("status") in ("done", "partial"))
            landed, heading = rules.marker_status((leg or {}).get("marker"))
            if not expired_settlement and (landed is None or not leg.get("attributed")):
                continue
            if expired_settlement or not rules.landing_counts(
                    {k: leg.get(k) for k in ("execution_id", "message_uuid")}, episode):
                landed, heading = ("running" if on else "dispatched"), None
            if landed == leg.get("status"):
                continue
            row = {**leg, "status": landed, "heading": heading, "read_at": now,
                   "landed_at": None if landed in OPEN_LEGS else leg.get("landed_at") or now}
            plan.legs[socket] = row
            # W6-Engine-Typed: a newer assignment reopens the durable landing too, so the truth the rebuild overlays
            # from follows the same episode the projection just moved to.
            if durable is not None and durable.get("status") in ("done", "partial"):
                plan.landings[socket] = self._landing_plan(socket, int(durable["landing_seq"]), "reopen", {
                    **{column: durable.get(column) for column in record_kinds.LANDING_COLUMNS},
                    "status": landed, "outcome": None, "landed_at": None, "episode_settled": 0,
                    "reopened_from_execution_id": durable.get("result_execution_id"),
                    "reopened_from_input_uuid": durable.get("result_input_uuid"),
                    "reopened_at": float(now), "landing_seq": int(durable["landing_seq"]) + 1,
                    "updated_at": float(now)})
            plan.events.append(("leg.changed", now, {"program": row.get("program"), "subject": socket,
                                                     "status": landed, "previous": leg.get("status"),
                                                     "heading": heading, "line": row.get("line"),
                                                     "leg": row.get("leg"), "session": row.get("worker"),
                                                     **_episode(row)}))
            if row.get("program"):
                plan.touched.add(row["program"])

    # @beacon[
    #   id=engine-meta@_rehydrate,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=W6 of RZ9HAO, the supported upgrade of an earlier engine's leg rows: open legs whose status is still their title's (noted NULL: every row indexed before the noted column, node-less rows from before the listing named nodes included, and every leg read from a listing, a rebuild's first-seen programs too) are read from their socket's note through _read_socket, at most LEG_NOTES_PER_PASS a pass, newest first. Their real marker headings decide their status and landing marks and the read names their node; as history, nothing is announced and no time invented. A socket the records do not return, or whose read fails, is not asked again by this process (its program's answer keeps saying it may have landed; a restart asks once more); a read the keeper's deadline cut ends the pass's reading, read again next pass.,
    # ]
    def _rehydrate(self, plan: "_Plan", now: float, report: dict) -> None:
        read = {s for s, leg in plan.legs.items() if leg.get("noted")}     # this pass's journal re-reads
        found, landed = 0, 0
        for leg in index.unnoted(self.store, OPEN_LEGS, LEG_NOTES_PER_PASS, skip=read | self._unanswered):
            socket, mark = leg["socket"], pass_mark()
            try:
                answered = self._read_socket(socket, plan, now, announce=False)
            except Exception as error:  # noqa: BLE001 — one socket's failure never stops the step
                report["errors"].append(f"legs {socket}: {type(error).__name__}: "
                                        f"{' '.join(str(error).split())[:120]}")
                if missed_since(mark):   # the keeper's deadline: no answer, so it is read again next pass
                    return
                answered = False
            if not answered:
                self._unanswered.add(socket)
                continue
            found += 1
            landed += (plan.legs.get(socket) or leg).get("status") not in OPEN_LEGS
        if found:
            report["did"].append(f"legs: {found} open leg(s) read from their socket's note, {landed} had landed")

    def _turn_end_cards(self, plan: "_Plan", now: float) -> "_Plan":
        """A turn end in a program reads its 📇 card again, the Library's local file alone (never Workflowy): ``oc.sh
        card`` publishes that file only after the edit the journal records, so a pass may read the line before the
        file; a session's turn ends after its command returned, so what it wrote in that turn is in the index when its
        turn end is decided (I0OST4). A row whose records were never read waits for its root's read."""
        out, seen = _Plan(), set()
        for kind, _, fields in list(plan.events):
            program = fields.get("program")
            if kind != "seat.ended" or not program or program in seen:
                continue
            seen.add(program)
            row = plan.programs.get(program) or index.program(self.store, program)
            if row and row.get("records"):
                self._read_card(program, out, now, row=row)
        return out

    # @beacon[
    #   id=engine-meta@_conductor_ended,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=A turn end of a program's current Conductor (point 3 of IPTGJH, one place in Meta's step): the program's Conductor is decided again by the one rule (rules.conductor_now) over this pass's liveness and its index row follows, so the step's record never keeps a dead Conductor until the next registry write; a Conductor gone with no newer bound row live (never an older row: R9 as amended) and open work → conductor.gone once; UNKNOWN (a backend silent this pass) moves nothing and announces nothing.,
    # ]
    def _conductor_ended(self, plan: "_Plan", now: float) -> "_Plan":
        out = _Plan()
        for kind, _, fields in list(plan.events):
            program, session = fields.get("program"), fields.get("session")
            if kind != "seat.ended" or not program:
                continue
            before = index.program(self.store, program)   # the step writes at its end: this is the pass's start
            if not before or before.get("conductor") != session:
                continue
            p = out.programs.get(program) or plan.programs.get(program) or before
            tenures = plan.tenures.get(program) or self._read_seats_tenures(scope=f"program:{program}",
                                                                            role="conductor")
            reading = rules.conductor_now(tenures, self._live([t.get("session") for t in tenures]))
            if reading.status == rules.ConductorStatus.UNKNOWN:
                continue
            found = reading.tenure
            now_is = (found["session"], int(found.get("number") or 0)) if found else (None, None)
            if now_is != (p.get("conductor"), p.get("conductor_n")):
                out.programs[program] = {**p, "conductor": now_is[0], "conductor_n": now_is[1], "updated_at": now}
                out.touched.add(program)
            if found or fields.get("phase") != "gone" or self.open_work is None:
                continue
            if not _quiet(self.open_work, program):
                continue
            already = self.store.read("SELECT 1 FROM engine_events WHERE kind='conductor.gone' AND program=? AND "
                                      "session=? LIMIT 1", (program, session))
            if not already:
                out.events.append(("conductor.gone", now, {"program": program, "session": session,
                                                           "cause": "its session is gone",
                                                           "number": before.get("conductor_n")}))
        return out

    def _remembered(self, old: dict, tenures) -> tuple[str | None, int | None]:
        """The step's record of a program's Conductor (``meta_programs.conductor``, which ``_conductor_ended`` reads to
        know whose turn end moves it): the one rule over this pass's liveness; UNKNOWN keeps what it said before, so a
        silent backend decides nothing. Answers never read it: each view decides again (``_program_view``)."""
        reading = rules.conductor_now(tenures, self._live([t.get("session") for t in tenures]))
        if reading.tenure:
            return reading.tenure["session"], int(reading.tenure.get("number") or 0)
        if reading.status == rules.ConductorStatus.UNKNOWN:
            return old.get("conductor"), old.get("conductor_n")
        return None, None

    def _live(self, sessions=(), *, rows: dict | None = None, silent=None, rows_complete: bool = False):
        """→ ``live(session) → True | False | None``, the one liveness the rule reads (``rules.conductor_now``): None
        while its backend reads silent (``silent``; in the step, this pass's silent feeds; else the index's), else
        the card-derived lifecycle (including live A1 reclassification): starting/open/closed are resumable,
        ended is not; a missing row or card is unknown, and a row whose stored classification was never written
        derives it from its card exactly as ``Meta._program_view`` reads it, never a second authority.
        No source I/O occurs here; pending and supplied rows are looked up in O(len(ids))."""
        ids = [s for s in dict.fromkeys(sessions) if s]
        covered = rows_complete or (rows is not None and all(s in rows for s in ids))
        known = {} if covered else ({r["id"]: r for r in index.sessions(self.store, ids=ids)} if ids else {})
        pending = getattr(self, "_pending", None)
        if pending:
            for k in ids:
                if k in pending:
                    known[k] = pending[k]
        if rows:
            for k in ids:
                if k in rows:
                    known[k] = rows[k]
        if silent is None:
            silent = getattr(self, "_silent_now", None)
        if silent is None:
            coverage = self._coverage()
            silent = {b for b in BACKENDS if is_silent(coverage.get(b)) or is_not_offered(coverage.get(b))}

        def live(session):
            if rules.backend_of(session) in silent:
                return None
            r = known.get(session)
            state = _lifecycle_read(r, {}) if r else None
            if not r or state is None:
                return None
            return state in ("starting", "open", "closed")
        return live

    def holder_live(self, session: str) -> bool | None:
        """Index-only holder liveness: closed is resumable, ended is not, unread lifecycle is unknown."""
        return self._live([session])(session)

    # ================================================================== the five questions (read-only)

    # @beacon[
    #   id=engine-meta@Meta.session,
    #   slice_labels=opc-seat-lifecycle,opc-engine,opc-host-callers,opc-addressing,
    #   kind=ast,
    #   comment=Read one session without writing: preserve Reading, canonical lifecycle, display metadata and orthogonal assessment. Fresh reads use current source metadata; unreadable cards remain unknown, while ValueError propagates as an argument error rather than poisoning backend coverage.,
    # ]
    def session(self, id: str | None = None, *, fresh: bool = False, index_only: bool = False) -> SessionView:  # noqa: A002 — §3's name
        if fresh and index_only:
            raise ValueError("fresh and index_only are mutually exclusive")
        sid = id or calling_session()
        if not sid:
            raise NoSuchSession("no session id given, and this process names none (CC_CONTEXT_EXECUTION_ID, "
                                "OPENCODE_SESSION_ID)")
        row = index.session(self.store, sid)
        coverage = self._coverage()
        if index_only:
            if row is None:
                backend = rules.backend_of(sid)
                coverage = {
                    **coverage,
                    backend: coverage_entry("silent", why="not indexed (index_only)"),
                    "index": coverage_entry("not_indexed", why=NOT_INDEXED),
                }
                return self._session_view({"id": sid, "backend": backend, "place": UNKNOWN, "facts": {}},
                                          self._holds().get(sid), coverage)
            return self._session_view(row, self._holds().get(sid), coverage)
        if fresh:
            backend = rules.backend_of(sid)
            owned = _owned_reader(self, sid)        # the Switchboard owner's count, narrowed to this one session
            try:
                port = self._port(backend)
                found = port.session(sid)
                card = port.card(sid, session=found, watched=lambda: owned(sid)) \
                    if backend == "opencode" and found is not None else None
            except _feeds.FeedUnsupported as why:   # not offered: its session reads UNKNOWN (§3)
                coverage = {**coverage, backend: coverage_entry("not_offered", why=str(why), fresh=True)}
                if row is None:
                    coverage["index"] = coverage_entry("not_indexed", why="its backend does not offer this feed",
                                                       fresh=True)
                return self._session_view(row or {"id": sid, "backend": backend, "place": UNKNOWN, "facts": {}},
                                          self._holds().get(sid), coverage)
            except ValueError:
                raise
            except Exception as error:  # noqa: BLE001 — its backend unread: an answer with its coverage (§3)
                coverage = {**coverage, backend: coverage_entry("silent", why=type(error).__name__, fresh=True)}
                if row is None:
                    coverage["index"] = coverage_entry("not_indexed", why="its backend could not be read now",
                                                       fresh=True)
                return self._session_view(row or {"id": sid, "backend": backend, "place": UNKNOWN, "facts": {}},
                                          self._holds().get(sid), coverage)
            if row is None and found is None:
                raise NoSuchSession(f"no source has the session {sid}")
            now = self.clock()
            if found is not None:
                fresh_row = self._fresh_card(sid, _row_of(backend, found), card, owned=owned)
                if row is None:
                    view_row = _own(fresh_row, self._owners({sid: fresh_row}, fetch=True).owner(sid),
                                    self._holds().get(sid))
                    view_row["line"] = vocab.line_of(view_row.get("facts"))
                    stamp = oc_stamp.read_launch_stamp(view_row.get("facts")) or {}
                    if view_row.get("leg") is None and isinstance(stamp.get("leg"), int):
                        view_row["leg"] = stamp["leg"]
                else:
                    view_row = {**row, "busy": fresh_row["busy"], "archived": fresh_row["archived"],
                                "facts": fresh_row["facts"],
                                **{k: fresh_row[k] for k in ("parent", "kind", "title", "recency")
                                   if fresh_row.get(k) is not None}}
            else:
                view_row = {**row, "busy": 0, "facts": {**(row.get("facts") or {}), "card1": _gone_card(sid, backend)}}
            view_row.update(phase_at=now, updated_at=now)
            view_row = _lifecycle(view_row, prior=row, now=now)
            coverage = {**coverage, backend: coverage_entry("ok", fresh=True)}
            if row is None:
                coverage["index"] = coverage_entry("not_indexed", why="read from its backend now", fresh=True)
            return self._session_view(view_row, self._holds().get(sid), coverage)
        if row is None:
            backend = rules.backend_of(sid)
            try:
                row = self._fresh_session(sid)
            except NoSuchSession:
                raise
            except _feeds.FeedUnsupported as why:   # not offered: its session reads UNKNOWN (§3)
                coverage = {**coverage, backend: coverage_entry("not_offered", why=str(why), fresh=True),
                            "index": coverage_entry("not_indexed", why="its backend does not offer this feed", fresh=True)}
                return self._session_view({"id": sid, "backend": backend, "place": UNKNOWN, "facts": {}},
                                          self._holds().get(sid), coverage)
            except ValueError:
                raise
            except Exception as error:  # noqa: BLE001 — its backend unread: an answer with its coverage (§3)
                coverage = {**coverage, backend: coverage_entry("silent", why=type(error).__name__, fresh=True),
                            "index": coverage_entry("not_indexed", why="its backend could not be read now", fresh=True)}
                return self._session_view({"id": sid, "backend": backend, "place": UNKNOWN, "facts": {}},
                                          self._holds().get(sid), coverage)
            coverage = {**coverage, row["backend"]: coverage_entry("ok", fresh=True),
                        "index": coverage_entry("not_indexed", why="read from its backend now", fresh=True)}
            row["line"] = vocab.line_of(row.get("facts"))
            stamp = oc_stamp.read_launch_stamp(row.get("facts")) or {}
            if row.get("leg") is None and isinstance(stamp.get("leg"), int):
                row["leg"] = stamp["leg"]
        return self._session_view(row, self._holds().get(sid), coverage)

    # @beacon[
    #   id=engine-meta@sessions,
    #   slice_labels=opc-engine,
    #   kind=ast,
    #   comment=Batch session views with coverage, holders, legs and close rows gathered once; Conductor tenures are scoped to the cohort's programs. rows= reuses listing rows and coverage= preserves a caller's just-read History observation without mutating the index. One kind catalog serves the batch; missing non-fresh IDs never trigger native reads.,
    # ]
    def sessions(self, ids, *, fresh: bool = False, rows: dict | None = None,
                 coverage: dict | None = None) -> dict[str, SessionView]:
        """``session(id)`` for each of ``ids`` at once, from the index: ``{id: SessionView}`` in the order asked. One
        read of the coverage and of the standing holders for the whole batch, the index in chunks, and the batch's legs
        and durable close rows in one grouped read each (never one query per session). An id the index does
        not hold reads place and state UNKNOWN, its coverage saying so (``session(id)`` reads such a one fresh, one by
        one). ``rows``: a listing's already-read index rows (``{id: row}``), projected without a second read; ids it
        does not hold are read here. ``fresh``: every asked session read from its backend now (an indexed one's busy:
        OpenCode's active set, a Claude session by id; one the index lacks, whole by id, its place UNKNOWN and ended
        when no backend has it), the coverage naming each backend's read (``ok: read now`` or ``silent: why``)."""
        wanted = [sid for sid in dict.fromkeys(ids or ()) if sid]
        coverage = self._coverage() if coverage is None else dict(coverage)
        holds, read = self._holds(), dict(rows or {})
        for at in range(0, len(wanted), BATCH):
            missing = [sid for sid in wanted[at:at + BATCH] if sid not in read]
            if missing:
                read.update((r["id"], r) for r in index.sessions(self.store, ids=missing))
        if fresh:
            coverage = {**coverage, **self._busy_now(wanted, read)}
        sockets = [r.get("socket") for r in read.values() if r.get("socket")]
        legs = index.legs_by_socket(self.store, sockets) if sockets else {}
        closes = close_state.by_session(self.store, list(read))
        # A batch spanning more than one program reads every program's tenures once (a grouped read), never one
        # index.tenures query per program as `_session_view`'s lazy fill would (P0 #3, 2026-12-10).
        programs = {r.get("program") for r in read.values() if r.get("program")}
        by_prog = index.tenures_by_program(self.store, programs=programs) if programs else {}
        tenures = {p: by_prog.get(p, []) for p in programs}
        primary_tenures = self._primary_tenures_for(list(read))
        catalog = session_kinds.catalog()
        out = {}
        for sid in wanted:
            row = read.get(sid)
            out[sid] = self._session_view(row, holds.get(sid), coverage, tenures, legs=legs, closes=closes,
                                          primary_tenures=primary_tenures, catalog=catalog) if row \
                else SessionView(
                    sid, rules.backend_of(sid), UNKNOWN, None, None, None, None, None, None, None, Reading(UNKNOWN, None),
                    None, None, _holding(holds.get(sid)), (),
                    {**coverage, "index": coverage_entry("not_indexed", why=NOT_INDEXED)})
        return out

    # @beacon[
    #   id=engine-meta@Meta.claims,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Read-only batch claims for many sessions at once: reads index rows, Seats' holders, the seat-base map (falling back to the last readable copy when unreadable), and Switchboard's owned watch counts once each. Claims cover standing tenures, registered bases, and armed watches; every claim reads admitted False (admit_holds handles tenure and base holds).,
    # ]
    def claims(self, ids) -> dict[str, list[dict]]:
        """The claims (§3.3 of [ap:E7O4O0]) each of ``ids`` carries that Program Core can read, ``{id: [claim]}`` in
        the order asked (``holds.claims_of``): the standing role it holds, a registered base (its stamped class while
        it is a value in the seat-base map, P3 E1.4) and the open Switchboard watches it owns. None is admitted here:
        that is the owner's act, which ``admit_holds`` asks for."""
        from .holds import claims_of
        from ..switchboard import owned_watch_counts
        wanted = [sid for sid in dict.fromkeys(ids or ()) if sid]
        counts = owned_watch_counts(store=self.store, meta=self) if wanted else {}
        holders, rows = self._holds(), {}
        current, previous = self._seatbases()
        registered = current if current is not None else previous
        for at in range(0, len(wanted), BATCH):
            rows.update((r["id"], r) for r in index.sessions(self.store, ids=wanted[at:at + BATCH]))
        return {sid: claims_of(sid, role=holders.get(sid),
                               lifetime_class=_lifetime(rows[sid]) if sid in rows else "unknown",
                               watches=counts.get(sid, 0),
                               base_registered=sid in registered) for sid in wanted}

    def _seatbases(self) -> tuple[dict | None, dict]:
        """The seat-base map (``packages/seatbases.json``, the one registry of bases, E1.4) as ``{session id: handle}``
        now (None when it cannot be read: an unreadable map changes nothing) and as last read (the typed singleton
        ``meta_index_meta.seatbases_json``; W6-Engine-Typed retires the packed ``meta_cursors`` row)."""
        previous = _registered(index.seatbases_snapshot(self.store) or {})
        port = (self.feeds or {}).get("seatbases")
        if port is None:
            return None, previous
        try:
            now_map = port.read()
        except (Exception, SystemExit):  # noqa: BLE001 — read_map stops loudly on a malformed file: unreadable
            return None, previous
        return (_registered(now_map), previous) if isinstance(now_map, dict) else (None, previous)

    # @beacon[
    #   id=engine-meta@Meta.admit_holds,
    #   slice_labels=opc-program-core,
    #   kind=ast,
    #   comment=Run the hold-reconciliation step after Meta.step (checking host hold advertisement first; no-op against hosts that do not advertise hold): compares tenure and registered-base claims against stored holds, calls seat_turn once per admit/release with keeper attribution for recorded endings, emits hold.* events and step cursor, and routes two-pass hold_orphaned causes into the watch queue's program_core intake.,
    # ]
    def admit_holds(self, now: float | None = None) -> dict:
        """The hold step (P3 [ap:Y1I5DT] E1.5) → ``{did, errors}``. Does nothing while no host lists ``hold``. Claims
        come from Seats' holders and the seat-base map; the sessions whose cards show a standing tenure or base hold are
        found through ``index.session_changes`` (its own version cursor) and remembered (``HOLDS``). Each admit and
        release is asked once a pass, inside the pass's host leg; a refusal or a miss is tried again next pass.
        Remembered two-pass orphans enter the watch queue after the hold cursor commits."""
        from . import holds as _holds_mod
        now = self.clock() if now is None else now
        report: dict = {"did": [], "errors": []}
        port = (self.feeds or {}).get("holds")
        if port is None:
            return report
        live = tuple(b for b in ("claude", "antigravity") if _quiet(port.advertised, b))
        if not live:
            return report                               # inert until the host advertises the verbs (FA Q4)
        index.ensure(self.store)
        # W6-Engine-Typed: the two former packed ``meta_cursors`` rows are typed fields on the ONE singleton
        # ``meta_index_meta`` (holds_snapshot / seatbases_snapshot), read and written here only.
        state = index.holds_snapshot(self.store) or {}
        seen, holding, left = dict(state.get("seen") or {}), set(state.get("held") or ()), dict(state.get("left") or {})
        version, identity = int(state.get("version") or 0), state.get("identity")
        for _ in range(HOLD_PAGES):                     # cards that show a standing tenure or base hold, as they change
            page = index.session_changes(self.store, version, identity=identity)
            if page["reset"]:
                holding = set()
            identity, version = page["identity"], page["version"]
            holding.update(r["id"] for r in page["rows"] if _standing(r))
            if not page["has_more"]:
                break
        current, previous = self._seatbases()
        if current is not None:
            left.update({sid: handle for sid, handle in previous.items() if sid not in current})
            for sid in [s for s in left if s in current]:
                del left[sid]
        registered = current if current is not None else {}
        holders = self._holds()
        wanted = [sid for sid in dict.fromkeys([*holders, *registered, *previous, *holding, *left])
                  if _route(sid) in live]
        rows: dict[str, dict] = {}
        for at in range(0, len(wanted), BATCH):
            rows.update((r["id"], r) for r in index.sessions(self.store, ids=wanted[at:at + BATCH]))
        claims, held = {}, {}
        for sid, row in rows.items():
            if _backend(row) not in live:
                continue
            mine = _holds_mod.claims_of(sid, role=holders.get(sid), lifetime_class=_lifetime(row),
                                        base_registered=sid in registered)
            card = _card(row) or {}
            cards = [h for h in card.get("holds") or () if isinstance(h, dict)]
            if current is None:                         # unreadable map: no base admission, release or orphan
                cards = [h for h in cards if h.get("class") != "base"]
            for h in cards:
                if h.get("released") is not None or (h.get("class"), h.get("ref")) in {(c["class"], c["ref"])
                                                                                     for c in mine}:
                    continue
                if h.get("class") == "tenure" and str(h.get("ref") or "").startswith("role:"):
                    record = self._tenure_ended(str(h["ref"])[5:], sid)
                    if record is not None:              # ended with a record: released; unread (False): kept as is
                        mine.append({"class": "tenure", "session": sid, "ref": h["ref"], "expiry": None,
                                     "admitted": False, **({"ended": record} if record else {})})
                elif h.get("class") == "base" and sid in left:
                    mine.append({"class": "base", "session": sid, "ref": h.get("ref"), "expiry": None,
                                 "admitted": False, "ended": f"seatbases:{left[sid]}"})
            claims[sid] = mine
            held[sid] = {"holds": cards, "close": card.get("close"), "closed": _closed(row)}
        plan = _holds_mod.plan(claims, held, seen, now)
        out: list[tuple] = []
        for claim in plan.admit:
            asked = _quiet(port.hold, claim["session"], claim["class"], claim["ref"]) or {}
            ok = bool(asked.get("ok"))
            out.append(("hold.admitted" if ok else "hold.refused", claim["session"],
                        {"class": claim["class"], "ref": claim["ref"], "verb": "hold",
                         **({} if ok else {"code": asked.get("code") or "unanswered"})}))
            if ok:
                holding.add(claim["session"])
        for gone in plan.release:
            told = decider("keeper", gone["record"])
            asked = _quiet(port.release, gone["session"], gone["ref"], told) or {}
            ok = bool(asked.get("ok"))
            out.append(("hold.released" if ok else "hold.refused", gone["session"],
                        {"class": gone["class"], "ref": gone["ref"], "verb": "release", "decider": told,
                         **({} if ok else {"code": asked.get("code") or "unanswered"})}))
        for lost in plan.orphaned:                      # E2's intake makes it the item hold_orphaned
            out.append(("hold.orphaned", lost["session"], {"class": lost["class"], "ref": lost["ref"],
                                                           "since": lost["since"]}))
        holding = {sid for sid in holding if sid not in rows or _standing(rows[sid])
                   or any(c["session"] == sid for c in plan.admit)}
        left = {sid: handle for sid, handle in left.items() if sid not in rows or _standing(rows[sid], "base")}
        with self.store.write("meta") as tx:
            for kind, sid, fields in out:
                tx.event(kind, at=now, session=sid, program=(rows.get(sid) or {}).get("program"),
                         backend=_backend(rows.get(sid)), **fields)
            index.set_holds_snapshot(tx, {"seen": plan.seen, "held": sorted(holding), "left": left,
                                          "version": version, "identity": identity}, now=now)
            if current is not None:
                index.set_seatbases_snapshot(tx, {h: s for s, h in current.items()}, now=now)
        watch_items.orphans(self, held, plan.seen, rows, now)
        if out:
            counts: dict[str, int] = {}
            for kind, _, _ in out:
                counts[kind] = counts.get(kind, 0) + 1
            report["did"].append("holds: " + ", ".join(f"{n} {k}" for k, n in sorted(counts.items())))
        return report

    # @beacon[
    #   id=engine-meta@Meta.reaping,
    #   slice_labels=opc-program-core,opc-watch-items,
    #   kind=ast,
    #   comment=Ask the watch owner for its queue's open count and oldest current age for the reaping line, without a host call or a foreign table read in Meta. Resident and past_grace remain host health.lifecycle facts; a reopened item's age starts at reopened_at.,
    # ]
    def reaping(self, now: float | None = None) -> dict:
        """The queue half of P3 §4.8's reaping line, read-only (including before its additive schema is installed)."""
        from ..seats.watch import reaping
        now = self.clock() if now is None else now
        return reaping(self.store, at=now)

    def _tenure_ended(self, role: str, sid: str):
        """Seats' record that ``sid``'s tenure of ``role`` ended (``<ending>:<role>#<number>``: a handover or a
        stand-down), None when it holds no such record, False when Seats cannot be read (nothing decided this pass)."""
        if self.seats is None:
            return None
        try:
            tenure = getattr(self.seats.holds(role, sid), "tenure", None)
        except Exception:  # noqa: BLE001 — unread: never an orphan on a guess
            return False
        if tenure is None or getattr(tenure, "session", sid) != sid or getattr(tenure, "ended_at", None) is None:
            return None
        return f"{getattr(tenure, 'ending', None) or 'ended'}:{role}#{getattr(tenure, 'number', '?')}"

    # @beacon[
    #   id=engine-meta@Meta._busy_now,
    #   slice_labels=opc-seat-lifecycle,opc-engine,opc-host-callers,
    #   kind=ast,
    #   comment=Refresh an in-memory session batch from each session's card and current title recency and typed relationships. OpenCode shares its active set and shell reads through the card writer; Claude and Antigravity read stored cards by ID, never live observation. Missing sessions get gone cards, owned watches come from one shared owner read, failures qualify coverage, and nothing is persisted.,
    # ]
    def _busy_now(self, ids, rows: dict) -> dict:
        """``sessions(fresh=True)``: every asked session's card read from its backend now, ``rows`` updated in place
        (its facts with the card, busy, archived and current metadata), the readings then phase(card) through rules' one table →
        each backend's typed coverage entry. The watches each owns: one batch of the Switchboard owner's counts."""
        owned = _owned_reader(self)
        read = {}
        for backend in ("opencode", "claude", "antigravity"):
            mine = [sid for sid in ids if rules.backend_of(sid) == backend]
            if not mine:
                continue
            try:
                now = {}
                port = self._port(backend)
                if backend == "opencode":
                    active = set(port.active())
                    failed: set = set()       # §2.5: a location whose registry read failed; the others stand
                    if hasattr(port, "shells_by_location"):
                        shells, failed = port.shells_by_location()
                    else:
                        shells = port.shells() if hasattr(port, "shells") else {}
                    shells = shells if isinstance(shells, dict) else {}
                for sid in mine:
                    found = ((rows[sid].get("facts") or None) if backend == "opencode" and sid in rows
                             else port.session(sid))
                    if found is None:
                        now[sid] = (_gone(sid, backend) if sid not in rows else
                                    {"busy": 0, "facts": {**(rows[sid].get("facts") or {}),
                                                          "card1": _gone_card(sid, backend)}})
                        continue
                    card = port.card(sid, session=found, active=active, shells=shells, failed=failed,
                                     watched=lambda sid=sid: owned(sid)) \
                        if backend == "opencode" else None
                    fresh = self._fresh_card(sid, _row_of(backend, found, active if backend == "opencode" else ()),
                                             card, owned=owned)
                    now[sid] = ({**fresh, "place": UNKNOWN} if sid not in rows else
                                {"busy": fresh["busy"], "archived": fresh["archived"], "facts": fresh["facts"],
                                 **{k: fresh[k] for k in ("parent", "kind", "title", "recency")
                                    if fresh.get(k) is not None}})
            except _feeds.FeedUnsupported as why:   # not offered: its sessions read UNKNOWN by the index's coverage
                read[backend] = coverage_entry("not_offered", why=str(why), fresh=True)
                continue
            except Exception as error:  # noqa: BLE001 — that backend unread now: its sessions read UNKNOWN (§3)
                read[backend] = coverage_entry("silent", why=type(error).__name__, fresh=True)
                continue
            read[backend] = coverage_entry("ok", fresh=True)
            for sid, said in now.items():
                prior = rows.get(sid, {})
                rows[sid] = _lifecycle({**prior, **said}, prior=prior, now=self.clock())
        return read

    def _fresh_card(self, sid: str, row: dict, card: dict | None = None, *, owned) -> dict:
        """A row read from its backend now, with its card (P3 [ap:Y1I5DT] E2.1): OpenCode's ``card`` (its writer's
        fresh observation) stored on it, a host row's own as its feed gave it; the watches a done host session owns
        recorded beside it (Program Core's claim, ``_claim``; ``owned``: the Switchboard owner's counts, an
        ``_owned_reader``); busy from the card."""
        facts = dict(row.get("facts") or {})
        if card is not None:
            facts["card1"] = card
        fresh = _claim({**row, "id": row.get("id") or sid, "facts": facts}, owned)
        return _lifecycle({**fresh, "busy": 1 if rules.reading(_card(fresh)) == "busy" else 0},
                          prior=index.session(self.store, sid), now=self.clock())

    # @beacon[
    #   id=engine-meta@socket,
    #   slice_labels=opc-program-core,opc-addressing,
    #   kind=ast,
    #   comment=Read bracketed socket attribution with lifecycle provenance and canonical card phase beside unchanged legacy state. Fresh ok-backend absence produces answer-only ended with fresh_socket_gone, retaining creation order so older workers never revive. Index-only performs no source I/O; default keeps cold fallback.,
    # ]
    def socket(self, handle: str, *, fresh: bool = False, index_only: bool = False) -> SocketView:
        if fresh and index_only:
            raise ValueError("fresh and index_only are mutually exclusive")
        socket = rules.program_handle(handle) or str(handle)
        leg = index.leg(self.store, socket)
        coverage = self._listing(self._coverage())     # its sessions from the index (a read now replaces the backends')
        problems = []
        core = rules.socket_core(socket)     # no [ap:] core: it names no session by socket, never every session
        indexed_on = index.sessions(self.store, socket=core) if core else []
        on = list(indexed_on)
        if core is None:
            coverage = {**coverage, "sessions": coverage_entry("none_named", why=NO_SOCKET_CORE)}
        if leg is not None and leg.get("status") in OPEN_LEGS and not leg.get("noted"):   # W6: never read from its note
            coverage = {**coverage, "legs": coverage_entry("unnoted", why=f"this open leg is {UNNOTED}: listed on its "
                                                           "title alone, it may have landed")}
        if index_only:
            if leg is None:
                if not on:
                    miss_cov = {
                        **coverage,
                        "workflowy": coverage_entry("silent", why="not indexed (index_only)"),
                        "index": coverage_entry("not_indexed", why=NOT_INDEXED),
                    }
                    for b in BACKENDS:
                        if not is_not_offered(miss_cov.get(b)):
                            miss_cov[b] = coverage_entry("silent", why="not indexed (index_only)")
                    coverage = miss_cov
                    leg = {"socket": socket, "program": None, "line": None, "leg": None, "status": UNKNOWN,
                           "heading": None, "marker": None, "human": None}
                else:
                    line = next((r.get("line") or vocab.line_of(r.get("facts")) for r in on
                                 if r.get("line") or vocab.line_of(r.get("facts"))), None)
                    leg_n = next((r.get("leg") for r in on if r.get("leg") is not None), None)
                    leg = {"socket": socket, "program": None, "line": line, "leg": leg_n, "status": UNKNOWN,
                           "heading": None, "marker": None, "human": None}
                    coverage = {**coverage, "index": coverage_entry("not_indexed", why="leg not indexed (index_only)")}
        elif fresh:
            fresh_rows, said = self._fresh_on_socket(socket)
            by_id = {r["id"]: dict(r) for r in indexed_on}
            fresh_ids = {r["id"] for r in fresh_rows}
            for sid_k, r in by_id.items():
                if sid_k not in fresh_ids:
                    b = _backend(r)
                    if coverage_state(said.get(b)) == "ok":
                        r["phase"] = "gone"
                        r["busy"] = 0
                        extra = {"card1": _gone_card(sid_k, b)}
                        if b == "antigravity":
                            extra["phase"] = "gone"
                        r["facts"] = {**(r.get("facts") or {}), **extra}
                        r.update(_lifecycle(r, now=self.clock(), fresh_socket_gone=True))
            for fr in fresh_rows:
                prev = by_id.get(fr["id"])
                if prev is not None:
                    merged = {**prev, **fr}
                    if _card(merged) is None and _card(prev) is not None:
                        merged["facts"] = {**(merged.get("facts") or {}), "card1": _card(prev)}
                    if not merged.get("program") and prev.get("program"):
                        merged["program"] = prev["program"]
                    if not merged.get("created") and prev.get("created"):
                        merged["created"] = prev["created"]
                    if not merged.get("line") and prev.get("line"):
                        merged["line"] = prev["line"]
                    if merged.get("leg") is None and prev.get("leg") is not None:
                        merged["leg"] = prev["leg"]
                    by_id[fr["id"]] = merged
                else:
                    by_id[fr["id"]] = fr
            on = list(by_id.values())
            if leg is None:
                try:
                    found, read = self.feeds["records"].socket(socket), {"workflowy": coverage_entry("ok", fresh=True)}
                except Exception as error:  # noqa: BLE001 — its records unread: coverage, never an exception (§3)
                    found, read = None, {"workflowy": coverage_entry("silent", why=type(error).__name__, fresh=True)}
                read.update(said)
                coverage = {**coverage, **read}
                if found is None and not on and not _any_silent(read):
                    raise NoSuchSocket(f"no source has the socket {handle}")
                judged = self._judge_landing(found or {}, on)
                status, heading = judged["status"], judged["heading"]
                if found is None and is_silent(read.get("workflowy")):
                    status, heading = UNKNOWN, None
                line = next((r.get("line") or vocab.line_of(r.get("facts")) for r in on
                             if r.get("line") or vocab.line_of(r.get("facts"))), None)
                leg_n = next((r.get("leg") for r in on if r.get("leg") is not None), None)
                leg = {"socket": socket, "program": None, "line": line, "leg": leg_n, "status": status,
                       "heading": heading, "marker": judged["marker"], "human": judged["human"]}
                coverage = {**coverage, "index": coverage_entry("not_indexed", why="read from its records now",
                                                                fresh=True)}
            else:
                coverage = {**coverage, **said,
                            "index": coverage_entry("fresh", why="read fresh from its sources now", fresh=True)}
        elif leg is None:
            try:
                found, read = self.feeds["records"].socket(socket), {"workflowy": coverage_entry("ok", fresh=True)}
            except Exception as error:  # noqa: BLE001 — its records unread: coverage, never an exception (§3)
                found, read = None, {"workflowy": coverage_entry("silent", why=type(error).__name__, fresh=True)}
            if not on:
                on, said = self._fresh_on_socket(socket)
                read.update(said)
            coverage = {**coverage, **read}
            if found is None and not on and not _any_silent(read):
                raise NoSuchSocket(f"no source has the socket {handle}")
            judged = self._judge_landing(found or {}, on)     # its landing, attributed (§3.2 of [ap:E7O4O0])
            status, heading = judged["status"], judged["heading"]
            if found is None and is_silent(read.get("workflowy")):
                status, heading = UNKNOWN, None        # its note unread: never dispatched or running by default
            line = next((r.get("line") or vocab.line_of(r.get("facts")) for r in on
                         if r.get("line") or vocab.line_of(r.get("facts"))), None)
            leg_n = next((r.get("leg") for r in on if r.get("leg") is not None), None)
            leg = {"socket": socket, "program": None, "line": line, "leg": leg_n, "status": status,
                   "heading": heading, "marker": judged["marker"], "human": judged["human"]}
            coverage = {**coverage, "index": coverage_entry("not_indexed", why="read from its records now", fresh=True)}
        programs = {r.get("program") for r in on if r.get("program")}
        if leg.get("program"):
            programs.add(leg["program"])
        if len(programs) > 1:
            ordered = sorted(programs)
            problems.append(problem_obj("conflicting_programs", {
                "message": f"sessions on {socket} name different programs: {', '.join(ordered)}",
                "programs": ordered}))
        sessions = tuple(SocketSession(r["id"], r.get("backend") or "?", r.get("kind"), _reading(r, coverage).value,
                                       r.get("created"), _lifecycle_read(r, coverage), _lifetime(r),
                                       _canonical_phase(r, coverage), r.get("state_at"), r.get("state_source"),
                                       r.get("end_reason"))
                         for r in sorted(on, key=lambda r: -(r.get("created") or 0)))
        return SocketView(socket, leg.get("program") or (next(iter(programs)) if len(programs) == 1 else None),
                          leg.get("line"), leg.get("leg"), leg.get("status") or UNKNOWN, leg.get("heading"),
                          leg.get("result"), leg.get("dispatched_at"), leg.get("started_at"), leg.get("landed_at"),
                          leg.get("worker") or (sessions[-1].id if sessions else None), sessions, tuple(problems),
                          coverage, leg.get("marker"), leg.get("human"))

    # @beacon[
    #   id=engine-meta@program,
    #   slice_labels=opc-engine,opc-program-core,opc-addressing,
    #   kind=ast,
    #   comment=Read a program with canonical non-retired execution facts and optional same-snapshot member assessments. Closed holders remain resumable and ended never revives an older holder. Index-only reads SQLite plus the local seal ledger without source fallback; default and fresh modes preserve their existing source reads.,
    # ]
    def program(self, handle: str, *, shape: bool = False, fresh: bool = False,
                index_only: bool = False, sessions: bool = False) -> ProgramView:
        """Read one program; sessions opts into member details from this same snapshot, without rediscovery."""
        if fresh and index_only:
            raise ValueError("fresh and index_only are mutually exclusive")
        p = rules.program_handle(handle) or str(handle)
        row = None if fresh else index.program(self.store, p)
        coverage = self._coverage()
        if index_only:
            if row is None:
                snapshot = {"row": {"handle": p, "name": None, "kind": UNKNOWN, "registry": [], "version": 0},
                            "legs": [], "tenures": index.tenures_for(self.store, p), "members": []}
                coverage = {**coverage, "workflowy": coverage_entry("silent", why="not indexed (index_only)"),
                            "index": coverage_entry("not_indexed", why=NOT_INDEXED)}
            else:
                snapshot = {"row": row, "legs": _socket_legs(self.store, index.legs(self.store, p)),
                            "tenures": index.tenures_for(self.store, p), "members": index.sessions(self.store, program=p)}
            return self._program_view(p, snapshot, self._listing(coverage), shape=shape, sessions=sessions)
        if row is None:
            snapshot = self._fresh_program(p)
            idx = (coverage_entry("fresh", why="read fresh from its sources now", fresh=True) if fresh else
                   coverage_entry("not_indexed", why="read fresh from its sources now", fresh=True))
            coverage = {**coverage, **snapshot["read"], "index": idx, "linked": self._linked(coverage)}
        else:
            snapshot = {"row": row, "legs": _socket_legs(self.store, index.legs(self.store, p)),
                        "tenures": index.tenures_for(self.store, p), "members": index.sessions(self.store, program=p)}
        # its members come from the index on both paths (a fresh read joins the index's to those stamped now), and the
        # sessions History pruned from their backends (no backend lists them any more)
        pruned = self._pruned(p, snapshot)
        if pruned is not None:
            coverage = {**coverage, "history": pruned}
        return self._program_view(p, snapshot, self._listing(coverage), shape=shape, sessions=sessions)

    def _linked(self, coverage: dict) -> dict:
        """A cold read's typed ``linked`` coverage: the sessions it knows only through the index (a child by its parent
        link, a session a link ties to one it found) are whole only while the index is current: ``{state: 'ok'}``; else
        the index's own typed reading of the backends it links (``stale`` or ``silent``; ``silent`` with ``never_read``
        when no index exists). A feed with state ``not_offered`` is skipped (non-blocking)."""
        if not index.present(self.store):
            return coverage_entry("silent",
                                  why="never read (no index on this store: the keeper's Meta step has not run on it)",
                                  never_read=True)
        entries = [coverage.get(b) for b in BACKENDS]
        for wanted in ("silent", "stale"):
            hit = next((e for e in entries if coverage_state(e) == wanted), None)
            if hit is not None:
                return coverage_entry(wanted, since=hit.get("since"), why=hit.get("why"),
                                      never_read=bool(hit.get("never_read")))
        return coverage_entry("ok")

    def _pruned(self, handle: str, snapshot: dict) -> dict | None:
        """History's pruned sessions of this program (Meta's History adapter) joined to the snapshot's members, each a
        session no backend holds (ended). A readable live member keeps its own row; History refines a generic gone
        placeholder to trimmed, preserving its transition clock. Return typed History coverage, or None without
        that adapter. No source or index is written."""
        port = self.feeds.get("history")
        if port is None:
            return None
        try:
            rows = port.pruned(handle)
        except Exception as error:  # noqa: BLE001 — History unread: coverage, never an exception (§3)
            return coverage_entry("silent", why=type(error).__name__)
        members = {m["id"]: m for m in snapshot.get("members") or []}
        for r in rows:
            sid = r.get("id")
            if not sid:
                continue
            prior = members.get(sid)
            if prior and rules.session_state(_card(prior))[0] != "ended":
                continue
            members[sid] = _history_session_row(r, handle, prior=prior, now=self.clock())
        snapshot["members"] = list(members.values())
        return coverage_entry("ok")

    def _tenures_for(self, handles: Sequence[str]) -> dict[str, list[dict[str, Any]]]:
        """W4-E: one grouped ``seats_tenures`` read for many programs, mapped to the tenure row shape
        ``_program_view``/``program_data`` read."""
        want = list(dict.fromkeys(handles))
        out: dict[str, list[dict[str, Any]]] = {handle: [] for handle in want}
        if not want:
            return out
        ddl = self.store.table_sql("seats_tenures")
        wide = bool(ddl) and "scope" in ddl.lower()
        if wide:
            for at in range(0, len(want), BATCH):
                chunk = want[at:at + BATCH]
                rows = self.store.read(
                    "SELECT * FROM seats_tenures WHERE role = 'conductor' AND scope IN ("
                    + ",".join("?" * len(chunk)) + ") ORDER BY number, sub_ordinal",
                    tuple(f"program:{handle}" for handle in chunk))
                for row in rows:
                    scope = str(row["scope"] or "")
                    if not scope.startswith("program:"):
                        continue
                    handle = scope[len("program:"):]
                    if handle in out:
                        out[handle].append({**dict(row), "program": handle,
                                            "tenure_state": row["state"],
                                            "since": row["started_at"], "until": row["ended_at"],
                                            "ending": row["ending"], "page": row["page"],
                                            "title": row["title"], "backend": row["backend"],
                                            "role": row["role"]})
        for handle in out:
            out[handle].sort(key=lambda row: int(row.get("number") or 0))
        return out

    def _tenure_sessions(self, tenures: Mapping[str, Sequence[Mapping[str, Any]]],
                         members_by_prog: Mapping[str, set]) -> dict[str, dict]:
        """W4-E ``LG-104``/``LG-106``: the sessions a program's tenures name that its OWN members do not, deduplicated
        and fetched in 500-id chunks — per-program filtering, never one global union, and zero per-program fallback."""
        needed: list[str] = []
        seen: set[str] = set()
        for prog, rows in (tenures or {}).items():
            known = members_by_prog.get(prog) or set()
            for t in rows or ():
                sid = t.get("session")
                if sid and sid not in known and sid not in seen:
                    seen.add(sid)
                    needed.append(sid)
        found: dict[str, dict] = {}
        for at in range(0, len(needed), 500):
            for row in index.sessions(self.store, ids=needed[at:at + 500]):
                found[row["id"]] = row
        return found
    def _card_locals_for(self, handle: str) -> dict[str, Any]:
        """One program's W4-B card locals (waits, resume, stop, milestones); no producer or no table → nothing.

        A store without the ``prog_meta`` schema predates W4-B: it has no scheduled waits (nothing to project). A store
        that HAS the schema but is not migrated keeps W4-B's fail-closed gate: ``ProgNotMigrated`` propagates.
        """
        if not self.store.table_exists("prog_meta"):
            return {}
        try:
            from ..prog import ProgRecords
            return ProgRecords.card_locals(self.store, handle)
        except ProgNotMigrated:
            raise
        except Exception:  # noqa: BLE001 — no producer (or no matching table row): no scheduled waits
            return {}

    # @beacon[
    #   id=engine-meta@Meta.programs,
    #   slice_labels=opc-program-core,opc-engine,opc-room-api,
    #   kind=ast,
    #   comment=Read all indexed programs through one shared listing coverage snapshot, one seal-ledger batch read (seals(), falling back per row only for records ports without it) and one grouped read each of legs, members, tenures and P2 mirror conflicts, then the canonical program view; no cold fallback or store writes.,
    # ]
    def programs(self, *, handles: Sequence[str] | None = None, include_work_facts: bool = True,
                 coverage: dict | None = None, now: float | None = None,
                 seals: Any = _UNSET) -> tuple[ProgramView, ...]:
        """Read indexed ProgramViews sharing one listing coverage snapshot (W4-E: grouped reads, lean listings)."""
        ts = float(self.clock() if now is None else now)
        wanted = None if handles is None else list(dict.fromkeys(handles))
        rows = index.programs(self.store)
        if wanted is not None:
            keep = set(wanted)
            rows = [row for row in rows if row["handle"] in keep]
        if not rows:
            return []
        cov = dict(coverage) if coverage is not None else self._listing(self._coverage(now=ts))
        if not index.present(self.store):
            cov = {**cov, "index": coverage_entry("absent", why="the keeper's Meta step has not run")}
        seals_val = self._seals() if seals is _UNSET else seals
        if seals_val is _SEALS_FAILED:
            cov = {**cov, "records": coverage_entry("silent", since=ts, why="seals_batch_failed")}
        chosen = [row["handle"] for row in rows]
        by_handle = {row["handle"]: row for row in rows}
        members: dict[str, list[dict]] = {handle: [] for handle in chosen}
        member_ids: dict[str, set] = {handle: set() for handle in chosen}
        for at in range(0, len(chosen), BATCH):
            chunk = chosen[at:at + BATCH]
            for member in (index._row(row) for row in self.store.read(
                    "SELECT * FROM meta_sessions WHERE program IN ("
                    + ",".join("?" * len(chunk))
                    + ") ORDER BY COALESCE(recency, created, 0) DESC, id DESC", tuple(chunk))):
                members[member["program"]].append(member)
                member_ids[member["program"]].add(member["id"])
        legs: dict[str, list[dict]] = {handle: [] for handle in chosen}
        all_legs: list[dict] = []
        for at in range(0, len(chosen), BATCH):
            chunk = chosen[at:at + BATCH]
            all_legs.extend(dict(row) for row in self.store.read(
                "SELECT * FROM meta_legs WHERE program IN ("
                + ",".join("?" * len(chunk)) + ") ORDER BY dispatched_at, socket", tuple(chunk)))
        for leg in _socket_legs(self.store, all_legs):
            if leg.get("program") in legs:
                legs[leg["program"]].append(leg)
        tenures = self._tenures_for(chosen)
        tenure_sessions = self._tenure_sessions(tenures, member_ids)
        card_locals: dict[str, dict] = {}
        if self.store.table_exists("prog_meta"):
            try:
                from ..prog import ProgRecords
                card_locals = ProgRecords.card_locals_many(self.store, chosen)
            except ProgNotMigrated:
                raise
            except Exception:  # noqa: BLE001 — no producer (or no matching table row): no scheduled waits
                card_locals = {}
        catalog = session_kinds.catalog() if any(members.values()) else None
        mirror_conflicts = self._mirror_conflicts_for(chosen)
        typed_authorities = self._typed_authority_batch(chosen)
        return tuple(self._program_view(
            handle, {"row": by_handle[handle], "legs": legs[handle], "members": members[handle],
                     "tenures": tenures[handle], "card_locals": card_locals.get(handle, {})},
            cov, include_work_facts=include_work_facts, seals=seals_val, tenure_sessions=tenure_sessions,
            catalog=catalog, now=ts, rows_complete=True,
            mirror_conflicts=mirror_conflicts.get(handle, ()),
            typed=typed_authorities.get(handle, _UNSET)) for handle in chosen)

    @staticmethod
    def _socket_legs_kept(legs: list[dict], kinds: dict | None) -> list[dict]:
        """``_socket_legs`` over legs already read in one batch: keep a leg unless its stored kind contradicts socket."""
        if not legs or not kinds:
            return legs
        return [leg for leg in legs if kinds.get(leg["socket"], "socket") == "socket"]

    def overview(self) -> Overview:
        coverage = self._listing(self._coverage())
        cards = []
        rows = index.programs(self.store)
        seals = self._seals()
        catalog = session_kinds.catalog()
        legs = index.legs_by_program(self.store)
        members = index.sessions_by_program(self.store)
        tenures = index.tenures_by_program(self.store)
        kinds = record_kinds.kinds_of(
            self.store, [leg["socket"] for found in legs.values() for leg in found]) if legs else None
        tenure_sessions = self._tenure_sessions(tenures, {h: {r["id"] for r in found} for h, found in members.items()})
        mirror_conflicts = self._mirror_conflicts_for([r["handle"] for r in rows])
        typed_authorities = self._typed_authority_batch([r["handle"] for r in rows])
        for row in rows:
            view = self._program_view(row["handle"], {
                "row": row, "legs": self._socket_legs_kept(legs.get(row["handle"]) or [], kinds),
                "members": members.get(row["handle"]) or [], "tenures": tenures.get(row["handle"]) or []},
                coverage, seals=seals, tenure_sessions=tenure_sessions, catalog=catalog,
                mirror_conflicts=mirror_conflicts.get(row["handle"], ()),
                typed=typed_authorities.get(row["handle"], _UNSET))
            cards.append(ProgramCard(view.handle, view.name, view.kind, view.status, view.conductor, view.running,
                                     view.version))
        outside: dict[str, list] = {"managers": [], "standing": [], "jobs": [], "unplaced": []}
        bucket = {"MANAGER": "managers", "INBOX": "standing", "ALLOCATOR": "standing", "QUICK_JOB": "jobs",
                  "FORK": "jobs", "FORKLIFT": "jobs", "SUB_SESSION": "jobs", "UNPLACED": "unplaced"}
        for r in index.sessions(self.store):
            if r.get("program") or r.get("archived") or _reading(r).value == "ended":
                continue
            place = r.get("place") or "UNPLACED"
            if place in bucket and (place != "UNPLACED" or r.get("busy")):
                outside[bucket[place]].append(r["id"])
        if not index.present(self.store):
            coverage = {**coverage, "index": coverage_entry(
                "absent", why="the keeper's Meta step has not run on this store")}
        return Overview(tuple(sorted(cards, key=lambda c: (c.status != "running", c.handle))),
                        {k: tuple(v) for k, v in outside.items()}, coverage)

    def changes(self, since: int | None = None) -> Changes:
        since = int(since or 0)
        rows = self.store.read("SELECT * FROM engine_events WHERE id > ? ORDER BY id", (since,))
        oldest = self.store.read("SELECT MIN(id) AS id FROM engine_events")
        first = int((oldest[0]["id"] if oldest else 0) or 0)
        reset = bool(since and first and since < first - 1)
        events, touched = [], []
        for r in rows:
            body = json.loads(r["body"]) if r["body"] else {}
            events.append(ChangeEvent(r["id"], r["kind"], r["at"], r["program"], r["session"], r["subject"], body))
            if r["program"] and r["program"] not in touched:
                touched.append(r["program"])
        return Changes(events[-1].id if events else since, tuple(events), tuple(touched), reset)

    # ------------------------------------------------------------------ views from rows

    # @beacon[
    #   id=engine-meta@_session_view,
    #   slice_labels=opc-program-core,opc-engine,opc-room-api,
    #   kind=ast,
    #   comment=Project indexed and cold-read rows into canonical SessionView with birth class, accounting owner, assessment, card phase, primary-role tenure identity, all seven typed meta_sessions columns, source-owned native_session_id (independent of display card), typed stored model/provider/agent, and W5-B.6 archived and forgotten display facts; reuse grouped legs, closes and tenures so a listing never reconstructs each session separately.,
    # ]
    def _session_view(self, row: dict, holds: str | None, coverage: dict, tenures: dict | None = None, *,
                      legs: dict | None = None, closes: dict | None = None,
                      primary_tenures: Mapping[str, dict] | None = None, catalog=None) -> SessionView:
        """One indexed or cold-read row with typed model/provider/agent, birth attribution and assessment.
        ``tenures`` ({program: its tenures}): a batch's cache,
        so its Conductor number reads each program's tenures once (``sessions``). ``legs`` ({socket: its leg}) and
        ``closes`` ({session id: its close rows}): the same batch's one grouped read of each, so a listing never asks
        the index once per session; None keeps the per-row reads. Canonical phase and metadata come
        from this answer's row, including fresh rows, never a reverse mapping of the legacy Reading. A History prune
        is terminal evidence from History itself, independent of the live backend's current availability. P3b projects
        the card's generation, account, manager_session, display, prompt_drift and (deep-copied) context beside it.
        Native conversation identity comes from this indexed or fresh row's source-owned facts."""
        from .views import session_model
        catalog = session_kinds.catalog() if catalog is None else catalog
        facts = row.get("facts") or {}
        evidence = {"history": coverage.get("history")} if row.get("history") == "pruned" else coverage
        state = _lifecycle_read(row, evidence)
        if state is not None and state != row.get("state"):
            row = _lifecycle(row, prior=row, now=self.clock())
        socket = index.socket_handle(row["socket"]) if row.get("socket") else None
        leg = (legs.get(socket) if legs is not None else index.leg(self.store, socket)) if socket else None
        stamp = oc_stamp.read_launch_stamp(facts) or {}
        stamp_leg = stamp.get("leg") if isinstance(stamp.get("leg"), int) else None
        program = row.get("program")
        if program and tenures is not None and program not in tenures:
            tenures[program] = index.tenures_for(self.store, program)
        bound = (tenures.get(program) if tenures is not None else index.tenures_for(self.store, program)) if program else ()
        tenure, is_conductor, conductor_n, kind, fork_source = _conductor_identity(row, facts, program, bound,
                                                                                   catalog=catalog)
        owner, watched = _accounting_owner(row), _watched(row)
        # P3b §6.6.3: the card's projected display facts, strictly additive beside W1-F2b's Conductor identity. The
        # assess call keeps the raw card (None stays None); the extraction reads a dict copy-or-empty.
        card = _card(row)
        shown = card or {}
        gen = shown.get("generation")
        generation = gen if type(gen) is int else None
        account = dict(shown["account"]) if isinstance(shown.get("account"), dict) else None
        labels = shown.get("labels") if isinstance(shown.get("labels"), dict) else {}
        raw_manager_session = labels.get("manager_session")
        manager_session = (raw_manager_session.strip() if isinstance(raw_manager_session, str)
                           and raw_manager_session.strip() else None)
        # W4-A: a primary-role tenure names the Manager Session it serves (its title, else its number + sub ordinal);
        # the authority's answer wins over a card label.
        own_tenures = ()
        if primary_tenures is not None:
            primary = primary_tenures.get(row["id"])
        else:
            own_tenures = (self._read_seats_tenures(session=row["id"], scope="", role="primary")
                           if hasattr(self, "_read_seats_tenures") else [])
            primary = own_tenures[0] if own_tenures else None
        if primary is not None:
            import re as _re
            match = _re.search(r"Manager-Session-([0-9]+)(?:-([a-z]))?", str(primary.get("title") or ""), _re.I)
            sub = (match.group(2).lower() if (match and match.group(2))
                   else str(primary.get("sub_ordinal") or "").strip().lower())
            if match:
                ordinal = int(match.group(1))
                manager_session = f"{ordinal}-{sub}" if sub else str(ordinal)
            elif primary.get("number") is not None:
                number = int(primary.get("number") or 0)
                manager_session = f"{number}-{sub}" if sub else str(number)
        given_display = shown.get("display")
        display = session_card._display(given_display)
        if not isinstance(given_display, dict) or "quota_halt" not in given_display:
            for fault in shown.get("faults") or ():
                if isinstance(fault, dict) and fault.get("code") == "quota_halt":
                    halt = session_card._quota_halt(fault.get("detail"))
                    if halt is not None:
                        display = session_card._display({**(display or {}), "quota_halt": halt})
                        break
        prompt_drift = session_card.prompt_drift_of(shown)
        context = copy.deepcopy(shown["context"]) if isinstance(shown.get("context"), dict) else None
        assessment = session_card.assess(card, context={
            "watched_count": watched, "coverage_state": coverage_state(evidence.get(_backend(row))),
            "source_revision": row.get("version"), "archived": bool(row.get("archived")),
            "fresh_socket_gone": row.get("end_reason") == "fresh_socket_gone",
            "accounting_owner": owner, "holder": holds if isinstance(holds, dict) else None},
            observed_at=row.get("updated_at"), now=self.clock())
        assessment = close_state.project_assessment(
            assessment, closes.get(row["id"], []) if closes is not None else self.close_rows(row["id"]))
        model = session_model(facts.get("model") or (display or {}).get("actual_model") or labels.get("model"))
        raw_agent = facts.get("agent") or labels.get("agent")
        agent = raw_agent if isinstance(raw_agent, str) and raw_agent else None
        return SessionView(row["id"], row.get("backend") or "?", row.get("place") or "UNPLACED", row.get("role"),
                           program, row.get("conductor"), rules.started_by(facts, row.get("launched_by")),
                           socket,
                           # §4: the stamped line (its start's, or a later follow-up's) first, else its indexed leg
                           row.get("line") or (leg or {}).get("line"),
                           (leg or {}).get("leg") if (leg or {}).get("leg") is not None else (
                               row.get("leg") if row.get("leg") is not None else stamp_leg),
                           _reading(row, evidence),
                           row.get("created"), row.get("launched_by"), _holding(holds),
                           tuple(row.get("problems") or ()), coverage,
                           conductor_n,
                           _lifetime(row), _lifecycle_read(row, evidence), row.get("state_at"), row.get("state_source"),
                           row.get("closed_at"), row.get("ended_at"), row.get("end_reason"), row.get("decider"),
                           _canonical_phase(row, evidence), row.get("parent"), kind,
                           row.get("recency"), row.get("title"), owner, watched, assessment,
                           tenure=tenure, is_conductor=is_conductor, fork_source=fork_source,
                           generation=generation, account=account, manager_session=manager_session,
                           display=display, prompt_drift=prompt_drift, context=context,
                           native_session_id=facts.get("native_session_id")
                           if isinstance(facts.get("native_session_id"), str) else None,
                           fork_at=rules.fork_boundary_epoch((facts or row) if isinstance(facts, dict) else row,
                                                             catalog=catalog),
                           has_card1=int(row.get("has_card1") or 0),
                           job_root_ap=row.get("job_root_ap"), worktree_path=row.get("worktree_path"),
                           repo_root=row.get("repo_root"), seat_role_id=row.get("seat_role_id"),
                           record_dock_uuid=row.get("record_dock_uuid"),
                           assignment_purpose=row.get("assignment_purpose"),
                           model=model, provider=model["provider"] if model else None, agent=agent,
                           archived=bool(row.get("archived") or facts.get("archived")),
                           forgotten=bool(facts.get("forgotten") or shown.get("forgotten")))

    # @beacon[
    #   id=engine-meta@_typed_program_authority,
    #   slice_labels=opc-program-core,opc-engine,
    #   kind=ast,
    #   comment=W6-Engine-Typed read seam for the two typed program authorities: a store without prog_meta, or one whose engine_typed_migrated_at is cleanly unset, is simply not migrated (the caller keeps the record its step read); once the gate is set, ProgRecords.pause and ProgRecords.program_config are the sole pause and policy facts (an absent row is a clean absence, never a YAML read-back), read through a direct gate query so a locked or unreadable store raises instead of looking unmigrated, and any SQLite/file/not-migrated error answers a fail-closed {'problem': why} pause that rules.pause_now turns into unknown — never a silent fall-back to Workflowy records['pause'].,
    # ]
    def _typed_program_authority(self, handle: str) -> tuple[bool, dict | None, dict | None]:
        """(migrated, the typed pause body or None, the typed program_config body or None); never a live read.

        Cleanly unmigrated is ``(False, None, None)``: no ``prog_meta`` table, or its gate key unset. An error on an
        admitted store is ``(True, {"problem": why}, None)``: ``rules.pause_now`` reads that as UNKNOWN, and the caller
        never falls back to the Workflowy record."""
        try:
            from ..prog import ProgRecords
            if not self.store.table_exists("prog_meta"):
                return False, None, None
            gate = self.store.read("SELECT value FROM prog_meta WHERE key = ?", ("engine_typed_migrated_at",))
            if not gate or gate[0][0] is None:
                return False, None, None
            if not self.store.table_exists("prog_records"):
                raise ProgNotMigrated("prog_records missing after engine_typed cutover")
            pause_row = ProgRecords.pause(self.store, handle)
            config_row = ProgRecords.program_config(self.store, handle)
            return (True, pause_row.body if pause_row is not None else None,
                    dict(config_row.body) if config_row is not None else None)
        except (sqlite3.Error, ProgNotMigrated, OSError) as error:
            why = f"could not be read from the typed engine store ({type(error).__name__}: {str(error)[:120]})"
            return True, {"problem": why}, None

    def _typed_authority_batch(self, handles: Sequence[str]) -> dict[str, tuple]:
        """One grouped read of the typed pause/config authorities for a bulk listing (constant SQL per page).

        W4-E's bulk O(1) rule: never one ProgRecords read per program. A store without the program schema, or one
        whose engine_typed gate is cleanly unset, answers the pre-cutover tuple for every handle; an error on an
        admitted store answers a fail-closed ``{'problem': why}`` pause for every handle (UNKNOWN), never ``{}``.
        """
        chosen = [handle for handle in handles if handle]
        if not chosen:
            return {}
        try:
            from ..prog import ProgRecords
            if not self.store.table_exists("prog_meta"):
                return {handle: (False, None, None) for handle in chosen}
            gate = self.store.read("SELECT value FROM prog_meta WHERE key = ?", ("engine_typed_migrated_at",))
            if not gate or gate[0][0] is None:
                return {handle: (False, None, None) for handle in chosen}
            if not self.store.table_exists("prog_records"):
                raise ProgNotMigrated("prog_records missing after engine_typed cutover")
            pauses = ProgRecords.pauses(self.store, chosen)
            configs = {record.program: dict(record.body)
                       for record in ProgRecords.list_typed_records(self.store, "program_config")}
            return {handle: (True, (pauses[handle].body if handle in pauses else None), configs.get(handle))
                    for handle in chosen}
        except (sqlite3.Error, ProgNotMigrated, OSError) as error:
            why = f"could not be read from the typed engine store ({type(error).__name__}: {str(error)[:120]})"
            return {handle: (True, {"problem": why}, None) for handle in chosen}

    # @beacon[
    #   id=engine-meta@_program_view,
    #   slice_labels=opc-program-core,opc-optimizer-clock,opc-engine,
    #   kind=ast,
    #   comment=Project one program snapshot with canonical execution facts, accepted optimizer work and clock passes using one immutable kind catalog. Conductor membership comes from seats_tenures, never the root mirror; retired Conductors stay outside live turns and support. The sole eleven-row program_status predicate receives scheduled_wait and determines both status and pause.underlying; card_summary is display-only and None for unread records. Overlay durable meta_program_truth fields and typed program_config, and read ProgRecords.pause after the engine_typed gate without YAML read-back. Lean listings reuse batch seals and tenure-session maps without per-program reads.,
    # ]
    def _program_view(self, handle: str, snap: dict, coverage: dict, *, shape: bool = False,
                      sessions: bool = False, include_work_facts: bool = True, seals: Any = None,
                      tenure_sessions: dict | None = None, catalog=None, now: float | None = None,
                      rows_complete: bool = False,
                      mirror_conflicts: Sequence[str] | None = None, typed: Any = _UNSET) -> ProgramView:
        """Project one program, excluding retired Conductors from execution and quiet-time facts.

        W4-E: ``include_work_facts=False`` skips the optimizer work, clock passes, the waits hand-in and
        ``finish_records`` (a listing never reads them); ``seals`` carries one batch read's ``{core: seal}`` (or
        ``_SEALS_FAILED``: no seal line and ZERO per-row ``port.seal`` calls); ``tenure_sessions`` is the batch map of
        tenure sessions absent from ``members`` (``rows_complete``: never query per program); ``catalog`` is one shared
        session-kind catalog; ``now`` is this answer's single clock reading for pause/wait boundaries.
        ``mirror_conflicts``: this listing's one grouped P2 read for the program, ``None`` keeping a single read here.
        """
        ts = float(self.clock() if now is None else now)
        row, legs, members = snap["row"], snap.get("legs") or [], snap.get("members") or []
        # W6-Engine-Typed §6.2: the durable program truth (meta_program_truth, which index.put_program also overlays
        # on every rebuild) is laid over this answer's row, so a cold read and a rebuilt index both answer the typed
        # metadata the durable table holds — never a projected default once truth exists.
        truth = (record_kinds.program_truth(self.store, handle) or {}) if "sensitivity_class" not in row else {}
        if truth:
            row = {**row, **{column: ((truth.get(column) or "standard") if column == "sensitivity_class"
                                      else truth.get(column))
                             for column in index.PROGRAM_TYPED_COLUMNS}}
            if truth.get("kind") is not None:
                row = {**row, "kind": truth["kind"]}
        # its Conductor now, decided here by the one rule (rules.conductor_now, R9 of [ap:IPTGJH]) over the tenures
        # and this answer's liveness: a session it read, or the index's, neither archived nor gone; None (UNKNOWN)
        # while its backend reads silent (or not_offered for antigravity) in this answer's coverage.
        silent = {b for b in BACKENDS
                  if is_silent((coverage or {}).get(b)) or (b == "antigravity" and is_not_offered((coverage or {}).get(b)))}
        read = {m["id"]: m for m in members}
        tenures_rows = tuple(snap.get("tenures") or ())
        if tenure_sessions is None:
            tenure_sessions = self._tenure_sessions({handle: tenures_rows}, {handle: set(read)})
        known_sessions = {**read, **tenure_sessions}
        live = self._live([t.get("session") for t in tenures_rows], rows=known_sessions, silent=silent, rows_complete=True)

        def unknown_reason(t, c):
            """The typed four-cause reason a tenure's holder cannot be read here (None when it can), strictly O(1)."""
            session_id = t.get("session")
            backend = _backend(c) if c else (rules.backend_of(session_id) if session_id else "opencode")
            entry = (coverage or {}).get(backend)
            if session_id and (is_silent(entry) or (backend == "antigravity" and is_not_offered(entry))):
                return "backend_unreadable"
            if not c or session_id not in known_sessions:
                return "session_not_indexed"
            if _card(c) is None:
                return "card_missing"
            return "lifecycle_unknown"

        def tenure(t):
            c = known_sessions.get(t.get("session")) or {}
            projected = _lifecycle_read(c, coverage)
            if projected is not None and projected != c.get("state"):
                c = _lifecycle(c, prior=c, now=ts)
            state = _lifecycle_read(c, coverage)
            card = _card(c) or {}
            if (state == "open" and _backend(c) == "opencode"
                    and (card.get("process") or {}).get("state") == "absent"):
                # An OpenCode generation whose process is proved absent is the resumable closed reading, not a live
                # one: the holder evidence names the generation the tenure left behind.
                state = "closed"
            item = {**t, "live": live(t["session"]) if t.get("session") else None,
                    "lifecycle_state": state, "state_at": c.get("state_at"),
                    "state_source": c.get("state_source"), "phase": _canonical_phase(c, coverage),
                    "end_reason": c.get("end_reason")}
            item["unknown_reason"] = None if item["live"] is not None else unknown_reason(item, c)
            return item
        tenures = tuple(sorted((tenure(t) for t in tenures_rows),
                               key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or ""))))
        newest = max((int(t.get("number") or 0) for t in tenures if t.get("session")), default=0)
        current_ids = {t["session"] for t in tenures if t.get("session") and int(t.get("number") or 0) == newest}
        retired = {t["session"] for t in tenures if t.get("session")
                   and int(t.get("number") or 0) < newest} - current_ids
        problems = []
        registry = {t["session"] for t in tenures if t.get("session")}
        for m in members:
            md = rules.metadata(m.get("facts") or {})
            named = md.get("conductor_sid")
            if named and registry and named not in registry and md.get("conductor_n") is not None:
                problems.append(f"{m['id']} names a Conductor {named} the registry lacks")
        # its lifecycle from the seal records (R8): the seal index line from this answer's one batch read (W4-E), the
        # root's pointer and the card's typed request as the step last read them
        records = row.get("records") or {}
        port = self.feeds.get("records")
        if seals is _SEALS_FAILED:
            seal_line = None
        elif seals is not None:
            core = handle[4:-1] if str(handle).startswith("[ap:") else str(handle)
            seal_line = seals.get(core) if isinstance(seals, Mapping) else None
        else:
            seal_line = _quiet(port.seal, handle) if hasattr(port, "seal") else None
        lifecycle = rules.lifecycle(seal_line, records.get("seal"), (records.get("card") or {}).get("seal_request"))
        problems.extend(lifecycle["problems"])
        conflicts = (mirror_conflicts if mirror_conflicts is not None
                     else self._read_mirror_conflicts(f"program:{handle}"))
        problems.extend(f"mirror_conflict: {detail}" if "mirror_conflict" not in detail else detail
                        for detail in conflicts)
        if row.get("status") == "sealed" and not lifecycle["sealed"]:
            problems.append("its quick_state says sealed, but no seal record does: read as not sealed")
        conductor = None
        reading = rules.conductor_now(tenures, sealed=lifecycle["sealed"])
        found = reading.tenure
        if found:
            c = known_sessions.get(found["session"])
            conductor = {"session": found["session"], "number": found["number"],
                         "state": _reading(c, coverage).value if c else UNKNOWN,
                         "lifecycle_state": found.get("lifecycle_state"), "state_at": found.get("state_at"),
                         "state_source": found.get("state_source"), "phase": found.get("phase"),
                         "turn_live": None if found.get("phase") in (None, "unknown") else
                         found["phase"] in session_card.LIVE_PHASES}
        lines: dict[str, list] = {}
        running = []
        # §4 a leg's line and leg number: what its newest session's start (or follow-up) stamped, else the leg row's
        ordered = sorted(members, key=lambda m: m.get("created") or 0)
        stamped = {m["socket"]: m["line"] for m in ordered if m.get("socket") and m.get("line")}
        stamped_leg = {m["socket"]: m["leg"] for m in ordered if m.get("socket") and m.get("leg") is not None}
        by_socket: dict[str, list[dict]] = {}
        for m in ordered:
            if m.get("socket"):
                by_socket.setdefault(m["socket"], []).append(m)
        for leg in legs:
            core = index.socket_handle(leg["socket"])
            line = stamped.get(core) or leg.get("line")
            leg_n = stamped_leg.get(core) if core in stamped_leg else leg.get("leg")
            lines.setdefault(line or "(no line)", []).append(
                {"socket": leg["socket"], "leg": leg_n, "status": leg.get("status"),
                 "worker": leg.get("worker"), "dispatched": leg.get("dispatched_at"),
                 "started": leg.get("started_at"), "landed": leg.get("landed_at")})
            leg_members = by_socket.get(core, ())
            if (leg.get("status") in OPEN_LEGS and not (
                    leg_members and all(m["id"] in retired for m in leg_members))
                    and _leg_running(leg_members, silent)):
                running.append(RunningLeg(line, leg_n, leg["socket"], leg.get("worker"),
                                          leg.get("started_at") or leg.get("dispatched_at")))
        # W6: an open leg whose status was never taken from its socket's note is still listed, and the answer says so
        unnoted = [leg["socket"] for leg in legs if leg.get("status") in OPEN_LEGS and not leg.get("noted")]
        if unnoted:
            coverage = {**coverage, "legs": coverage_entry(
                "unnoted", why=f"{len(unnoted)} open leg(s) {UNNOTED}, listed on their titles alone and "
                f"possibly landed: {', '.join(unnoted[:6])}" + (", …" if len(unnoted) > 6 else ""))}
        on_legs = {index.socket_handle(leg["socket"]) for leg in legs}
        support = tuple(m["id"] for m in members if m["id"] != row.get("conductor") and m["id"] not in registry
                        and m.get("socket") not in on_legs)
        current_members = [m for m in members if m["id"] not in retired]
        turns = {m["id"]: _member_turn_live(m, coverage) for m in current_members}
        turn_live = (True if any(v is True for v in turns.values()) else
                     None if any(v is None for v in turns.values()) or any(
                         is_silent(coverage.get(b)) for b in BACKENDS) else False)
        active_sessions = tuple(m["id"] for m in sorted(
            current_members, key=lambda m: (-(m.get("recency") or m.get("created") or 0), m["id"]))
            if turns[m["id"]] is True)
        quiet_times = [t for m in current_members for t in (
            (((_card(m) or {}).get("turn") or {}).get("boundary_at") or {}).get("at"),
            m.get("phase_at"), m.get("recency"), m.get("created"))
            if isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t) and t > 0]
        quiet_since = max(quiet_times) if turn_live is False and quiet_times else None
        busy = turn_live is True
        catalog = catalog if catalog is not None else (session_kinds.catalog() if members else None)
        readable = [coverage_state(coverage.get(b)) == "ok" and not is_incomplete(coverage.get(b)) for b in BACKENDS]
        work_coverage = "complete" if all(readable) else "partial" if any(readable) else "unknown"
        legs_by_socket = {index.socket_handle(leg["socket"]): leg for leg in legs}
        if include_work_facts:
            units = [u for m in members for u in rules.qualifying_optimizer_work(
                m, legs_by_socket, handle, catalog=catalog)]
            units.sort(key=lambda u: (u["at"], u["id"]))
            qualifying_sessions = {u["session"] for u in units}
            work_facts = {"qualifying_units": units, "latest_at": max((u["at"] for u in units), default=None),
                          "active_qualifying": any(turns.get(sid) is True for sid in qualifying_sessions),
                          "coverage": work_coverage}
            clock_members = [{**m, "phase": _canonical_phase(m, coverage), "state": _lifecycle_read(m, coverage)}
                             for m in members]
            clock_passes = rules.clock_passes(clock_members, tower_history=snap.get("tower_history") or (),
                                             coverage=work_coverage)
        else:
            work_facts = None
            clock_passes = ()
        # its pause (U03, [ap:2UPBBM] §5.2, rules.pause_now): the typed pause fact once the engine_typed cutover gate
        # is set (ProgRecords.pause: an absent row is no pause, never the pre-cutover record), else Dan's record as the
        # step last read it; decided by rules.pause_now alone over the three record times read here, never the pass's
        # clock: a seal (the seal index line's time, a reopen line's included), a resume (the 📇 card's stamp, whatever
        # its Result) and real work (rules.worked_at: a socket created, a program session started)
        ends = {"sealed_at": float(seal_line["sealed_at"]) / 1000
                if isinstance(seal_line, dict) and isinstance(seal_line.get("sealed_at"), (int, float)) else None,
                "resumed_at": records.get("resumed_at", (records.get("card") or {}).get("resumed_at")),
                "worked_at": rules.worked_at(legs, members, handle, catalog=catalog)}
        typed_mode, typed_pause, config = (self._typed_program_authority(handle)
                                           if typed is _UNSET else typed)
        pause = rules.pause_now(typed_pause if typed_mode else records.get("pause"), now=ts, **ends)
        card_locals = snap.get("card_locals")
        if card_locals is None:
            card_locals = self._card_locals_for(handle)
        wait = _scheduled_wait(card_locals, ts)
        facts = {"turn_live": turn_live, "open_legs": bool(running), "card": records.get("card"),
                 "scheduled_wait": wait, "quick_state": row.get("status")}
        status = rules.program_status(lifecycle, pause=pause, **facts)
        if pause and pause.get("in_force"):     # what it would read unpaused (a halted one keeps its question in view)
            pause = {**pause, "underlying": rules.program_status(lifecycle, **facts)}
        dropped = records.get("pause_dropped")
        problems.extend(rules.pause_problems(pause, busy=[m["id"] for m in members if m.get("busy")],
                                             lost=rules.pause_now(dropped, now=ts, **ends) if dropped else None))
        if status == "sealed" and busy:
            problems.append("a member of this sealed program is busy: " + ", ".join(
                m["id"] for m in members if m.get("busy"))[:200])
        # U04 ([ap:06TT8A] §6.4): its waits, milestones and stop finished once here (rules.finish_records) with the
        # waits hand-in's answer for it (None with no hand-in; the exception when it raised), its lifecycle and this
        # view's actual status: paused while a pause is in force, never its underlying status (a pause ends no wait)
        finished = row.get("records")
        if include_work_facts and finished is not None:
            hand_in = None
            if self.waits is not None:
                try:
                    hand_in = self.waits(handle)
                except Exception as error:  # noqa: BLE001 — the hand-in failed: the keeper source reads unknown
                    hand_in = error
            finished = rules.finish_records(finished, keeper=hand_in, lifecycle=lifecycle, status=status,
                                            read_at=records.get("read_at"))
            coverage_ = (finished.get("waits") or {}).get("coverage") or {}
            if coverage_.get("state") == "conflict":
                problems.append(f"its waits read conflict: {coverage_.get('why')}"[:300])
        elif not include_work_facts:
            finished = ()
        view_shape = None
        if shape:     # U04 ([ap:06TT8A] §6.11): the shape takes each leg's status from these same leg rows
            from . import fold
            view_shape = fold.shape_of(self, handle, row=row, legs=legs)
        session_views = ()
        if sessions:
            holds, bound = self._holds(), {handle: tenures}
            sockets = {index.socket_handle(m["socket"]) for m in members if m.get("socket")}
            leg_by_socket = {leg["socket"]: leg for leg in index.legs_for_sockets(self.store, sockets)}
            closes_by_session = close_state.for_sessions(self.store, [m["id"] for m in members])
            primary_tenures = self._primary_tenures_for([m["id"] for m in members])
            session_views = tuple(self._session_view(m, holds.get(m["id"]), coverage, bound,
                                                     legs=leg_by_socket, closes=closes_by_session,
                                                     primary_tenures=primary_tenures)
                                  for m in members)
        card_summary = (rules.card_summary(records.get("card"), status=status)
                        if row.get("records") is not None else None)
        view = ProgramView(handle, row.get("name"), row.get("kind") or UNKNOWN, row.get("promoted"), status,
                           row.get("launched_by"), conductor, tenures,
                           tuple({"name": name, "legs": tuple(items)} for name, items in lines.items()),
                           tuple(sorted(running, key=lambda r: (r.line or "", r.leg or 0))), support,
                           tuple(m["id"] for m in members), view_shape, tuple(problems), coverage,
                           int(row.get("version") or 0), finished, lifecycle,
                           rules.program_activity(status, conductor, reading.status, busy=busy), pause=pause,
                            session_views=session_views, turn_live=turn_live, quiet_since=quiet_since,
                             active_sessions=active_sessions, card_summary=card_summary,
                             work_facts=work_facts, clock_passes=clock_passes,
                             sensitivity_class=(row.get("sensitivity_class") or "standard"),
                             job_ap=row.get("job_ap"), card_node_uuid=row.get("card_node_uuid"),
                             working_notes_uuid=row.get("working_notes_uuid"), skyview_ap=row.get("skyview_ap"),
                             brief_ap=row.get("brief_ap"), project_map_ap=row.get("project_map_ap"),
                             source_commit=row.get("source_commit"), config=config)
        if wait is not None:
            # W4-E: the frozen view carries its dual-boundary projection (views.py stays untouched; program_data lifts it).
            object.__setattr__(view, "scheduled_wait", wait)
        return view

    # ------------------------------------------------------------------ the cold paths (read-only)
    def _fresh_session(self, sid: str) -> dict:
        backend = rules.backend_of(sid)
        port = self._port(backend)
        found = port.session(sid)
        if not found:
            raise NoSuchSession(f"no source has the session {sid}")
        owned = _owned_reader(self, sid)    # its watches: the owner's, narrowed to it
        if backend == "opencode" and hasattr(port, "card"):
            card = port.card(sid, session=found, watched=lambda: owned(sid))
            row = self._fresh_card(sid, _row_of(backend, found), card, owned=owned)
        else:
            row = _claim(_row_of(backend, found), owned)
        return _own(row, self._owners({sid: row}, fetch=True).owner(sid), self._holds().get(sid))

    def _port(self, backend: str):
        """One session feed's adapter; an Antigravity adapter this Meta was not given is not offered (FeedUnsupported)."""
        port = self.feeds.get(backend)
        if port is None and backend == "antigravity":
            raise _feeds.FeedUnsupported("no Antigravity adapter on this Meta")
        return port if port is not None else self.feeds[backend]

    def note(self, handle: str) -> str:
        """A socket's note read now through Meta's records adapter (read-only; the one records source its marks come
        from): the text a watch checks an Antigravity turn end's Result attribution on (``oc_agy.collection``). Raises
        when the records do not have it or cannot be read (the watch's doubt)."""
        found = self.feeds["records"].socket(handle)
        if found is None:
            raise NoSuchSocket(f"no source has the socket {handle}")
        return found.get("note") or ""

    def _fresh_on_socket(self, socket: str) -> tuple[list[dict], dict]:
        """The sessions every offered backend holds on this socket now, judged by the one ladder → (rows, each
        backend's typed coverage entry: ``ok`` or ``silent``), a done host session's watches claimed beside its card
        (``_claim``, one batch of the owner's counts). A handle with no ``[ap:]`` core names none
        (``rules.socket_core``): no backend is asked, and the coverage says why. The pure row converters never open a
        default live reader; the watch overlay uses this Meta's batch-scoped owner reader."""
        if rules.socket_core(socket) is None:
            return [], {"sessions": coverage_entry("none_named", why=NO_SOCKET_CORE)}
        out, read, owned = [], {}, _owned_reader(self)
        for backend in BACKENDS:
            try:
                port = self._port(backend)
                found = port.select("socket", socket)
                if backend == "opencode" and found and hasattr(port, "card"):
                    active = set(port.active()) if hasattr(port, "active") else set()
                    built = [self._fresh_card(s["id"], _row_of(backend, s, active),
                                              port.card(s["id"], session=s, active=active,
                                                        watched=lambda sid=s["id"]: owned(sid)),
                                              owned=owned)
                             for s in found if s.get("id")]
                else:
                    built = [_claim(_row_of(backend, s), owned) for s in found]
                read[backend] = coverage_entry("ok", fresh=True)
            except _feeds.FeedUnsupported as why:   # not offered: record explicitly so cold never_read is never left behind
                read[backend] = coverage_entry("not_offered", why=str(why), fresh=True)
                continue
            except Exception as error:  # noqa: BLE001 — that backend reads silent for this answer
                read[backend] = coverage_entry("silent", why=type(error).__name__, fresh=True)
                continue
            out.extend(built)
        owners = self._owners({r["id"]: r for r in out}, fetch=True) if out else None
        for r in out:
            _own(r, owners.owner(r["id"]))
        return out, read

    # @beacon[
    #   id=engine-meta@_fresh_program,
    #   slice_labels=opc-engine,opc-host-callers,
    #   kind=ast,
    #   comment=Read one program and three backend selections through the shared lifecycle row mapping. OpenCode gets its existing card writer; a definitively absent exact registry session gets a gone card, while a failed read names silent coverage. Join indexed and linked sessions with bracketed sockets and bounded leg-note reads. No index write or per-row live watch reader; History is joined by the program answer.,
    # ]
    def _fresh_program(self, handle: str) -> dict:
        """One program from its sources now: its root and registry, its legs (every listed socket over its index row and
        the index's unlisted ones, an open leg's note read up to ``FRESH_NOTES``), and its members: the sessions its
        launch stamps name on both backends, the sessions its registry binds (read by id) and the index's members, each
        judged by the one ladder (``_owners``, with this registry) as the step judges it. Its row's records, waits,
        milestones and stop included (U04), are ``_program_row``'s over this read's card, the index row's records its
        previous. Row converters remain pure; this cold whole-program display keeps its documented exception of no
        watched overlay. Nothing is written."""
        read = {}
        try:
            root = self.feeds["records"].root(handle)
            read["workflowy"] = coverage_entry("ok", fresh=True)
        except Exception as error:  # noqa: BLE001 — the records unread: the backends may still know it
            root, read["workflowy"] = None, coverage_entry("silent", why=type(error).__name__, fresh=True)
        rows: dict[str, dict] = {}
        for backend in BACKENDS:
            try:
                for s in self._port(backend).select("program", handle):
                    row = _row_of(backend, s)
                    if backend == "opencode":
                        port = self._port(backend)
                        row = self._fresh_card(row["id"], row, port.card(row["id"], session=s),
                                               owned=lambda _: 0)
                    rows[row["id"]] = row
                read[backend] = coverage_entry("ok", fresh=True)
            except _feeds.FeedUnsupported as why:   # not offered: record explicitly so cold never_read is never left behind
                read[backend] = coverage_entry("not_offered", why=str(why), fresh=True)
                continue
            except Exception as error:  # noqa: BLE001 — that backend reads silent for this answer
                read[backend] = coverage_entry("silent", why=type(error).__name__, fresh=True)
        if root is None and not rows and not _any_silent(read):    # every offered source answered, and none has it (§3)
            raise NoSuchProgram(f"no source has the program {handle}")
        plan, now = _Plan(), self.clock()
        row = {"handle": handle, "name": None, "kind": UNKNOWN, "registry": [], "version": 0}
        if root is not None:
            try:
                row = self._program_row(handle, root, plan, now, first=True)
                self._read_children(handle, plan, now, announce=False, every=True)   # every listed leg, indexed or not
            except Exception as error:  # noqa: BLE001 — its records half read: coverage, never an exception (§3)
                read["workflowy"] = coverage_entry("silent", why=type(error).__name__, fresh=True)
        selected = set(rows)
        rows = {**{r["id"]: r for r in index.sessions(self.store, program=handle)}, **rows}
        # its registry as read now; with its records silent, the index's (as its tenures and legs fall back below)
        registry = row.get("registry") or (index.program(self.store, handle) or {}).get("registry") or []
        # its authority tenures: the root read's when it read one, else the one bounded read (never a live RPC fan-out
        # across every historical Conductor: only the open, else newest, session is fetched below)
        tenures_now = (plan.tenures.get(handle) if handle in plan.tenures
                       else self._read_seats_tenures(scope=f"program:{handle}", role="conductor"))
        active_ids = [t["session"] for t in tenures_now if t.get("session") and t.get("state") == "open"]
        if not active_ids and tenures_now:
            newest_t = max((t for t in tenures_now if t.get("session")),
                           key=lambda t: (int(t.get("number") or 0), str(t.get("sub_ordinal") or "")), default=None)
            if newest_t:
                active_ids = [newest_t["session"]]
        fetch_ids = list(dict.fromkeys([*(rules.row_session_id(r) for r in registry), *active_ids]))
        for sid in fetch_ids:
            if not sid:      # an unbound registry row names no session and therefore no backend
                continue
            backend = rules.backend_of(sid)
            if sid in selected or is_silent(read.get(backend)) or is_not_offered(read.get(backend)):
                continue
            known = index.session(self.store, sid)
            try:
                got = self._port(backend).session(sid)
                current = _row_of(backend, got) if got else _gone(sid, backend)
                if got and backend == "opencode":
                    current = self._fresh_card(sid, current, self._port(backend).card(sid, session=got),
                                               owned=lambda _: 0)
                known = _lifecycle({**(known or {}), **current}, prior=known, now=self.clock())
            except Exception as error:
                read[backend] = coverage_entry("silent", why=type(error).__name__, fresh=True)
            if known:     # an unstamped Conductor is a member by its binding, as on the index
                rows[sid] = known
        # the sessions the index links to these (a child by its parent, transitively): the step judged a child once,
        # when it was first seen, perhaps before its parent's binding was read; this read's ladder judges it again
        frontier = set(rows)
        for _ in range(LINK_DEPTH):
            found = [r for at in range(0, len(frontier), BATCH)
                     for r in index.sessions(self.store, parents=sorted(frontier)[at:at + BATCH]) if r["id"] not in rows]
            if not found:
                break
            rows.update((r["id"], r) for r in found)
            frontier = {r["id"] for r in found}
        owners = self._owners(rows, roots={handle: row.get("registry") or []} if root is not None else None,
                              fetch=True)
        members = {sid: _own(r, owners.owner(sid)) for sid, r in rows.items()}
        members = {sid: r for sid, r in members.items() if r["program"] == handle}
        # its legs (W6): every leg the listing gave now over its index row, and the index's legs the listing no longer
        # has (all of them while the records are silent) that are legs by stored kind (piece 6: a row whose page no
        # stored kind calls a socket is not one); an open leg's note decides its status, at most FRESH_NOTES read, the
        # ones whose status is still their title's first; one left unread is never presented as read
        legs = {leg["socket"]: leg for leg in _socket_legs(self.store, index.legs(self.store, handle))}
        legs.update(plan.legs)
        notes = 0 if not is_silent(read.get("workflowy")) else FRESH_NOTES   # silent: none is asked
        for leg in sorted(legs.values(), key=lambda leg: (bool(leg.get("noted")), -(leg.get("dispatched_at") or 0))):
            on = [m for m in members.values() if m.get("socket") == index.socket_handle(leg["socket"])]
            if on:
                leg["worker"] = sorted(on, key=lambda m: m.get("created") or 0)[0]["id"]
            if leg["status"] in OPEN_LEGS and notes < FRESH_NOTES:   # the title cannot say: its note decides
                notes += 1
                found = _quiet(self.feeds["records"].socket, leg["socket"])   # unread: its title's status stands
                if found is not None:     # its landing attributed against this read's sessions (§3.2 of [ap:E7O4O0])
                    judged = self._judge_landing(found, on, leg)
                    leg.update({k: judged[k] for k in ("status", "heading", *ATTRIBUTION)})
                    leg["noted"] = now       # this answer read it (nothing is written)
        # its Conductor is decided by the view (``_program_view``), over these members and this read's coverage
        legs = sorted(legs.values(), key=lambda leg: (leg.get("dispatched_at") or 0, leg["socket"]))
        return {"row": row, "legs": legs, "tenures": tenures_now,
                "members": list(members.values()), "read": read}

    # ------------------------------------------------------------------ coverage

    def _coverage(self, *, now: float | None = None) -> dict:
        """Per source: typed ``{state, since, ...}`` (``ok`` · ``stale`` · ``silent`` · ``not_offered``); the keeper's
        heartbeat stale makes every ``ok`` source ``stale`` (D0 §13.2) while leaving ``not_offered`` untouched.
        ``now`` (W4-E): one exact clock reading for a single-snapshot caller (``Meta.step(now)``, ``Room.programs``)."""
        moment = float(self.clock() if now is None else now)
        out = {name: coverage_entry("silent",
                                    why="never read (the keeper's Meta step has not run on this store)",
                                    never_read=True)
               for name in FEEDS}
        if index.present(self.store):
            held = index.cursors(self.store, feeds=FEEDS)
            if "antigravity" not in held and any(name in held for name in FEEDS):   # its keeper predates the feed
                out["antigravity"] = coverage_entry("not_offered",
                                                    why="this store's keeper predates the antigravity feed")
            for name, c in held.items():
                if name not in FEEDS:      # a feed's own record (HISTORY) is never a source of its own
                    continue
                if c.get("state") == "silent" and name == "antigravity" and _not_offered(c.get("why")):
                    out[name] = coverage_entry("not_offered", why=c.get("why") or _feeds.AGY_ABSENT)
                elif c.get("state") == "silent":
                    out[name] = coverage_entry("silent", since=c.get("since"), why=c.get("why") or "?")
                elif c.get("at"):
                    out[name] = coverage_entry("ok")
        beat = self.store.read("SELECT started_at, ended_at FROM engine_heartbeat WHERE id=1")
        last = max(float(beat[0]["started_at"] or 0), float(beat[0]["ended_at"] or 0)) if beat else 0.0
        if last and moment - last > STALE_AFTER:
            out = {k: (coverage_entry("stale", since=last) if coverage_state(v) == "ok" else v)
                   for k, v in out.items()}
        return out

    def _listing(self, coverage: dict) -> dict:
        """``coverage`` for an answer that lists sessions from the index (§6: the index holds every session, whatever
        its age): while the index's OpenCode history does not reach the beginning, its OpenCode coverage entry carries
        ``incomplete: True`` and ``floor`` (epoch seconds, or None when no floor is recorded). Unmarked when the record
        says a read reached the list's end, or when there is no index (nothing of it was listed)."""
        if not index.present(self.store):
            return coverage
        floor = _num(index.cursor(self.store, HISTORY))
        if floor == 0:
            return coverage
        current = coverage.get("opencode")
        base = dict(current) if isinstance(current, dict) else coverage_entry("ok")
        base["incomplete"] = True
        base["floor"] = (floor / 1000.0) if floor else None
        return {**coverage, "opencode": base}


class _Plan:
    """What one step will write: session, program, leg and landing rows, events, the programs touched."""

    def __init__(self):
        self.sessions: dict[str, dict] = {}
        self.programs: dict[str, dict] = {}
        self.legs: dict[str, dict] = {}
        self.tenures: dict[str, list] = {}
        self.events: list[tuple] = []
        self.touched: set = set()
        # W6-Engine-Typed: durable meta_leg_landings changes a socket read planned, each {"socket", "row",
        # "observed_seq", "event"}; Part B re-reads the live row and never overwrites a concurrent typed landing.
        self.landings: dict[str, dict] = {}

    def merge(self, other: "_Plan") -> "_Plan":
        self.sessions.update(other.sessions)
        self.programs.update(other.programs)
        self.legs.update(other.legs)
        self.tenures.update(other.tenures)
        self.events.extend(other.events)
        self.touched |= other.touched
        self.landings.update(other.landings)
        return self


# ---------------------------------------------------------------------- rows from the feeds

def _owned_reader(meta: "Meta", session: str | None = None):
    """``sid → int``: the open Switchboard watches each session owns, from the Switchboard's one reader on this Meta's
    store (``engine.switchboard.owned_watch_counts``: VXED27 §18 stage 2, the seam P3 §E2.1 names in the guard's
    ``META_IMPORT_SEAMS``), read in one batch at its first use and kept for the caller's pass: never once a row, and
    never when no row asks. ``session`` narrows the read to that one session (a single-session caller)."""
    read: list[dict] = []

    def owned(sid: str | None) -> int:
        if not read:
            from ..switchboard import owned_watch_counts
            read.append(owned_watch_counts(store=meta.store, meta=meta, **({"session": session} if session else {})))
        return read[0].get(sid, 0) if sid else 0
    return owned


def _claim(row: dict, owned) -> dict:
    """Program Core's own claim beside a host card (VXED27 §18 stage 2; P3 [ap:Y1I5DT] E2.1, ruled on [ap:NR88CX]): a
    Claude or Neon row whose card reads done records the open Switchboard watches its session owns as
    ``facts.watched`` (``owned``: an ``_owned_reader``), which ``rules.reading`` and ``rules.turn_ended`` read as
    waiting. An OpenCode row's card carries the fact itself (its writer's ``watched``). The one place Meta records it."""
    if _backend(row) != "opencode" and rules.reading(_card(row)) == "idle":
        row["facts"] = {**(row.get("facts") or {}), "watched": owned(row.get("id"))}
    return row


# @beacon[
#   id=engine-meta@_claude_row,
#   slice_labels=opc-engine,opc-program-core,
#   kind=ast,
#   comment=Map one Catalog row with bracketed socket identity and lifecycle from its own card/1 through the shared derivation. Preserve native proof and typed close decider; the part-2 adapter owns card validity and unknown coverage, and the read-path writer verdict is never stored.,
# ]
def _claude_row(card: dict, *, store_identity=None) -> dict:
    s = rules.card_session(card)
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    md = s.get("metadata") or {}
    stamp = oc_stamp.read_launch_stamp(labels) or {}
    leg = stamp.get("leg") if isinstance(stamp.get("leg"), int) else None
    try:
        card1 = _stored(session_card.from_claude_row(card, store_identity=store_identity))
    except ValueError:            # a row its adapter cannot read reads unknown, never a guess and never a failed pass
        card1 = _stored(session_card.unknown_card(id=card.get("id") or "?", runtime="claude", labels=labels,
                                                  store={"kind": "host_claude", "identity": store_identity},
                                                  codes=["card_unreadable"]))
    return _lifecycle({"id": card.get("id"), "backend": "claude",
            "socket": index.socket_handle(_core(card.get("socket") or md.get("socket"))),
            "parent": md.get("parent_seat"), "launched_by": labels.get("launched_by"),
            "kind": md.get("kind") or card.get("kind"), "role": labels.get("row") or labels.get("seat_role"),
            "line": vocab.line_of(labels), "leg": leg,
            "title": s.get("title"), "created": card.get("created"), "last_input": card.get("last_input_uuid"),
            "last_input_at": card.get("last_input_at"), "recency": card.get("recency"),
            "archived": 1 if card.get("archived") else 0,
            "busy": 1 if rules.reading(card1) == "busy" else 0,
            "facts": {**s, "state": card.get("state"), "owner": card.get("owner"),
                      "native_session_state": card.get("native_session_state"),
                      "exit_code": card.get("exit_code"), "close_reason": card.get("close_reason"),
                      "card1": card1}})


# @beacon[
#   id=engine-meta@_opencode_row,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Map one OpenCode session with canonical bracketed socket, typed launch relationships and timestamps. Lifecycle uses the shared card derivation when a card exists; the keeper or fresh observation supplies OpenCode's card through its existing writer, never a second phase tree.,
# ]
def _opencode_row(s: dict, active) -> dict:
    md = s.get("metadata") if isinstance(s.get("metadata"), dict) else {}
    t = s.get("time") or {}
    parsed_stamp = oc_stamp.read_launch_stamp(md) or {}
    leg = parsed_stamp.get("leg") if isinstance(parsed_stamp.get("leg"), int) else None
    return _lifecycle({"id": s.get("id"), "backend": "opencode", "socket": index.socket_handle(_core(md.get("socket"))),
            "parent": s.get("parentID") or md.get("parent_seat"), "launched_by": md.get("launched_by"),
            "kind": md.get("kind"), "role": parsed_stamp.get("row") or md.get("seat_role"),
            "line": vocab.line_of(md), "leg": leg, "title": s.get("title"),
            "created": (t.get("created") or 0) / 1000 or None, "last_input": md.get("last_input"),
            "recency": (t.get("updated") or 0) / 1000 or None, "archived": 0,
            "busy": 1 if s.get("id") in active else 0, "facts": dict(s)})


# the host's stored native facts an Antigravity row keeps verbatim (its card's names), with their freshness. The legacy
# ``context`` side-copy is retired (P3b, [ap:CTTBDO] §6.6.3): ``facts['card1']['context']`` is the one carrier.
AGY_FACTS = ("execution_id", "owner", "durability", "state", "phase", "delivery_attention", "occupied", "own_turn",
             "fully_idle", "wake_pending", "tasks", "pending_inputs", "delivery", "terminal_error", "reasons",
             "native_session_id", "generation", "agy_version", "updated_at", "last_input_uuid")


# @beacon[
#   id=engine-meta@_antigravity_row,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=Map a stored Neon row through the part-2 card adapter and shared lifecycle derivation with bracketed socket identity. Keep native facts, the launch boundary and card provenance; card1.context alone carries the context figures (no legacy side-copy), an absent unoccupied done or attention owner is closed and resumable, forgotten is ended, and a pending or behind card remains unknown.,
# ]
def _antigravity_row(card: dict, *, store_identity=None) -> dict:
    s = rules.agy_session(card)
    labels = card.get("labels") if isinstance(card.get("labels"), dict) else {}
    md = s.get("metadata") or {}
    stamp = oc_stamp.read_launch_stamp(labels) or {}
    leg = stamp.get("leg") if isinstance(stamp.get("leg"), int) else None
    card1 = _stored(session_card.from_neon_body(card, version=card.get("version"),
                                                card_version=card.get("card_version"),
                                                card_pending=card.get("card_pending"), store_identity=store_identity))
    return _lifecycle({"id": card.get("id"), "backend": "antigravity",
            "socket": index.socket_handle(_core(card.get("socket") or md.get("socket"))),
            "parent": md.get("parent_seat"), "launched_by": labels.get("launched_by"),
            "kind": md.get("kind") or card.get("kind"), "role": labels.get("row") or labels.get("seat_role"),
            "line": vocab.line_of(labels), "leg": leg,
            "title": s.get("title"), "created": card.get("created"), "last_input": card.get("last_input_uuid"),
            "last_input_at": card.get("last_input_at"), "recency": card.get("recency"),
            "archived": 1 if card.get("archived") else 0, "busy": 1 if rules.reading(card1) == "busy" else 0,
            "facts": {**s, **{k: card.get(k) for k in AGY_FACTS}, "socket": card.get("socket"),
                      "result_boundary": labels.get("result_boundary"), "card1": card1}})


def _row_of(backend: str, found: dict, active=()) -> dict:
    """One session read from its backend as an index row: the step's and every cold read's one mapping (a host row's
    card/1 by part 2's adapters; Program Core's watched claim beside it is its caller's, ``_claim``)."""
    if backend == "claude":
        return _claude_row(found)
    if backend == "antigravity":
        return _antigravity_row(found)
    return _opencode_row(found, set(active))


def _closed(row: dict | None) -> bool:
    """Whether a row's card says its process is closed, with the proof its owner keeps: Claude's owner ``gone`` (the
    host's exited generation); Antigravity's owner ``gone`` with its absence proved (``occupied`` False). An OpenCode
    session has no process, by nature: never."""
    facts = (row or {}).get("facts") or {}
    backend = (row or {}).get("backend")
    if backend == "claude":
        return facts.get("owner") == "gone"
    if backend == "antigravity":
        return facts.get("owner") == "gone" and facts.get("occupied") is False
    return False


# @beacon[
#   id=engine-meta@_close_fact,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Extract session.closed proof and typed decider from the closing card: carries the owner's facts and the card's recorded close decider (three keys; absent attested becomes false; non-typing deciders become unknown), else decider collector when Claude's typed close_reason is collected, else unknown. Never reads prose.,
# ]
def _close_fact(row: dict) -> dict:
    """``session.closed``'s fields: ``proof`` (the row's owner facts) and ``decider`` (``holds.decider``): the decider
    on its card/1's close carried unchanged (``kind``, ``ref``, ``attested``; one without ``attested`` reads
    ``attested: false``), else ``collector`` for Claude's typed ``close_reason`` ``collected``, else ``unknown``."""
    facts = row.get("facts") or {}
    keys = (("state", "owner", "exit_code", "close_reason") if row.get("backend") == "claude"
            else ("owner", "occupied", "generation", "agy_version"))
    held = ((_card(row) or {}).get("close") or {}).get("decider")
    try:
        if isinstance(held, dict):
            told = decider(held.get("kind"), held.get("ref"), held.get("attested", False))
        elif facts.get("close_reason") == "collected":
            told = decider("collector", "close_reason:collected")
        else:
            told = decider("unknown")
    except ValueError:            # a decider the card cannot type is no decider
        told = decider("unknown")
    return {"proof": {k: facts.get(k) for k in keys}, "decider": told}


def _route(session: str) -> str:
    """A session id's backend by its grammar, as seat_turn routes: ``agy-`` Neon, ``cc-`` or a bare canonical UUID
    Claude, anything else OpenCode."""
    low = str(session or "").strip().lower()
    if low.startswith("agy-"):
        return "antigravity"
    return "claude" if low.startswith("cc-") or _CANONICAL_UUID.fullmatch(low) else "opencode"


def _registered(mapping) -> dict:
    """A seat-base map ``{handle: session}`` as ``{session id: handle}``, each value read by the id grammar (a bare
    canonical UUID is the Claude id ``cc-<uuid>``, P3 E1.4); anything that is not a flat string map reads empty."""
    if not isinstance(mapping, dict):
        return {}
    out = {}
    for handle, value in mapping.items():
        if isinstance(handle, str) and isinstance(value, str) and value.strip():
            sid = value.strip()
            out[("cc-" + sid.lower()) if _CANONICAL_UUID.fullmatch(sid.lower()) else sid] = handle
    return out


def _standing(row: dict, cls: str | None = None) -> bool:
    """Whether a session row's card/1 shows a standing (unreleased) tenure or base hold (of ``cls`` when given)."""
    for h in (_card(row) or {}).get("holds") or ():
        if isinstance(h, dict) and h.get("released") is None and h.get("class") in ("tenure", "base") \
                and (cls is None or h.get("class") == cls):
            return True
    return False


def _location(row: dict) -> str | None:
    """An OpenCode session row's location (the folder whose shell registry runs its shells), from its stored session."""
    location = (row.get("facts") or {}).get("location")
    return location.get("directory") if isinstance(location, dict) else None


def _lifetime(row: dict) -> str:
    """A session's lifetime class (§3.1 of [ap:E7O4O0]): what its start stamped (``vocab.class_of``); a Manager its
    launcher does not stamp reads ``manager`` by its place (Meta's own typed reading, never a title); else ``unknown``."""
    if row.get("lifetime_class") in session_card.LIFETIME_CLASSES:
        return row["lifetime_class"]
    found = vocab.class_of(rules.metadata(row.get("facts") or {}) or row.get("facts") or {})
    return "manager" if found == "unknown" and row.get("place") == "MANAGER" else found


# @beacon[
#   id=engine-meta@sensitivity_program,
#   slice_labels=opc-program-core,opc-engine,opc-room-api,
#   kind=ast,
#   comment=W6-Engine-Typed durable company-facing resolution for ONE handle-shaped token, read-only and table-safe: exact [ap:CORE] / 6-char core / 36-char UUID / unique 8–32 hex root_id prefix against meta_program_truth, then child inheritance through durable meta_records (ap/node) and meta_legs (socket, through index.leg), then the rebuildable meta_programs index — "matched" (a truth row holds it), "ambiguous" (>1 truth prefix or >1 owning program), "unseeded" (a known program with no truth) or "unknown". The table names live here so engine.room names none outside this package.,
# ]
def sensitivity_program(store, token: str, kind: str) -> tuple[str, str | None]:
    """One handle-shaped token → ("matched"|"ambiguous"|"unseeded"|"unknown", the program handle or None)."""
    ap = None
    if kind in ("ap", "core"):
        core = token[4:-1] if kind == "ap" else token
        ap = f"[ap:{core.upper()}]"
    truth_rows: list = []
    if kind == "ap":
        truth = record_kinds.program_truth(store, ap)
        truth_rows = [{"handle": truth["handle"]}] if truth is not None else []
    elif kind == "core":
        truth_rows = store.read("SELECT handle FROM meta_program_truth WHERE core=?", (token.upper(),))
    elif kind == "uuid":
        truth_rows = store.read("SELECT handle FROM meta_program_truth WHERE lower(root_id)=?", (token.lower(),))
    elif kind == "prefix":
        truth_rows = store.read("SELECT handle FROM meta_program_truth WHERE lower(root_id) LIKE ?",
                                (token.lower() + "%",))
    if len(truth_rows) > 1:
        return "ambiguous", None
    if truth_rows:
        return "matched", truth_rows[0]["handle"]
    state, program = _sensitivity_child(store, token, kind, ap)
    if state is not None:
        if state == "ambiguous":
            return state, None
        return ("matched", program) if record_kinds.program_truth(store, program) is not None else ("unseeded", program)
    return _sensitivity_indexed(store, token, kind, ap)


def _sensitivity_child(store, token: str, kind: str, ap: str | None) -> tuple[str | None, str | None]:
    """A handle-shaped token's owning program through durable meta_records/meta_legs truth (child inheritance)."""
    programs: set[str] = set()
    if store.table_exists("meta_records"):
        if kind in ("ap", "core"):
            programs |= {r["program"] for r in store.read(
                "SELECT program FROM meta_records WHERE ap=? AND program IS NOT NULL", (ap,))}
        elif kind == "uuid":
            programs |= {r["program"] for r in store.read(
                "SELECT program FROM meta_records WHERE lower(node)=? AND program IS NOT NULL", (token.lower(),))}
        elif kind == "prefix":
            programs |= {r["program"] for r in store.read(
                "SELECT DISTINCT program FROM meta_records WHERE lower(node) LIKE ? AND program IS NOT NULL",
                (token.lower() + "%",))}
    if kind in ("ap", "core") and ap:
        leg = index.leg(store, ap)
        if leg is not None and leg.get("program"):
            programs.add(leg["program"])
    if len(programs) > 1:
        return "ambiguous", None
    if programs:
        return "matched", next(iter(programs))
    return None, None


def _sensitivity_indexed(store, token: str, kind: str, ap: str | None) -> tuple[str, str | None]:
    """A handle-shaped token's row on the rebuildable meta_programs (a known program lacking durable truth)."""
    if not store.table_exists("meta_programs"):
        return "unknown", None
    if kind in ("ap", "core"):
        rows = store.read("SELECT handle FROM meta_programs WHERE handle=? OR core=?", (ap, token.upper()))
    elif kind == "uuid":
        rows = store.read("SELECT handle FROM meta_programs WHERE lower(root_id)=?", (token.lower(),))
    else:
        rows = store.read("SELECT DISTINCT handle FROM meta_programs WHERE lower(root_id) LIKE ?",
                          (token.lower() + "%",))
    if len(rows) > 1:
        return "ambiguous", None
    if rows:
        return "unseeded", rows[0]["handle"]
    return "unknown", None


# @beacon[
#   id=engine-meta@_typed_session_columns,
#   slice_labels=opc-program-core,opc-engine,
#   kind=ast,
#   comment=W6-Engine-Typed session ingest: derive meta_sessions' six typed pointer/role columns once from the row's own facts (card/1 labels and display, the launch stamp, H04 oc_stamp's seat_role_id and assignment_purpose) without inventing a value; an explicit column already on the row is never overwritten and has_card1 is index.put_sessions' own derivation.,
# ]
def _typed_session_columns(row: dict) -> dict:
    """The typed meta_sessions columns a row's own facts give, filling only the ones it does not carry."""
    out = {key: row.get(key) for key in ("job_root_ap", "worktree_path", "repo_root", "seat_role_id",
                                          "record_dock_uuid", "assignment_purpose")}
    facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
    card = facts.get("card1") if isinstance(facts.get("card1"), dict) else {}
    holders = [card.get("labels") if isinstance(card.get("labels"), dict) else {},
               card.get("display") if isinstance(card.get("display"), dict) else {},
               rules.metadata(facts) if isinstance(rules.metadata(facts), dict) else {},
               facts]
    stamp = oc_stamp.read_launch_stamp(facts) or {}

    def pick(*keys) -> Any:
        for holder in holders:
            for key in keys:
                value = holder.get(key)
                if value not in (None, ""):
                    return value
        return None

    row_code = stamp.get("row") if isinstance(stamp.get("row"), str) else None
    row_code = row_code or pick("row", "row_code", "seat_row")
    row_code = row_code if isinstance(row_code, str) else None
    if out["job_root_ap"] is None:
        job = pick("job_root", "job_root_ap", "job")
        out["job_root_ap"] = ap_canonical(job) if job else None
    if out["worktree_path"] is None:
        worktree = pick("worktree", "worktree_path")
        out["worktree_path"] = str(worktree) if worktree else None
    if out["repo_root"] is None:
        repo = pick("repo", "repo_root")
        out["repo_root"] = str(repo) if repo else None
    if out["record_dock_uuid"] is None:
        dock = pick("record_dock", "record_dock_uuid", "dock_uuid")
        parsed = try_parse_handle(str(dock)) if dock else None
        out["record_dock_uuid"] = parsed.value if parsed is not None and parsed.kind == "uuid" else None
    if out["seat_role_id"] is None:
        out["seat_role_id"] = oc_stamp.seat_role_id(row_code)
    if out["assignment_purpose"] is None:
        code = oc_stamp.get_row(row_code)
        out["assignment_purpose"] = code.assignment_purpose if code is not None else None
    return out


def _episode(leg: dict) -> dict:
    """A ``leg.changed`` event's coarse landing fact (§3.3 of [ap:E7O4O0]: a landing was attributed): the episode its
    landing belongs to and how it was attributed; nothing while the leg has no attributed landing."""
    if not leg.get("attributed") or leg.get("status") in OPEN_LEGS:
        return {}
    return {"episode": {"session": leg.get("execution_id"), "input": leg.get("message_uuid"),
                        "attributed": leg.get("attributed"), "revision": leg.get("note_revision")}}


def _record_kind(child: dict, program: str, known: str | None, *, judge: bool) -> str | None:
    """One listed child's record kind: ``known`` (the stored kind, else the step's judgment this pass), else with
    ``judge`` (a cold read) the one-time judge's (``kinds.classify`` under its program's root, the inference the step
    stores), in memory and never written. A kind that cannot be read at all (the judgment failed: the step names it and
    retries) keeps the earlier reading, the ``#prog-result`` tag, for this pass only: an unreadable kind never loses a
    leg (records doctrine: no stored answer, the caller's own reading)."""
    if known:
        return known
    if judge:
        try:
            return kinds.classify(child, ({"name": f"{program} #prog-root"},), catalog=kinds.load_kinds())["kind"]
        except Exception:  # noqa: BLE001 — the judge failed: the earlier reading, below
            pass
    return "socket" if "#prog-result" in str(child.get("name") or "") else None


# @beacon[
#   id=engine-meta@_socket_legs,
#   slice_labels=opc-program-core,
#   kind=ast,
#   comment=Filter indexed leg rows for Meta views by excluding pages whose stored record kind in meta_records is not socket (e.g. retyped or legacy title-indexed pages; one meta_records read per call). Rows with no stored kind remain listed so untyped or deleted sockets stay visible.,
# ]
def _socket_legs(store: Store, legs) -> list[dict]:
    """The index's legs that stored kinds do not contradict (§2.3 item 8 of [ap:E7O4O0]): a row whose AP the durable
    record kinds type as anything but a ``socket`` is left out of an answer; a row with no stored kind, or with no stored
    answer available (``kinds_of`` None), stays."""
    legs = list(legs or ())
    if not legs:
        return legs
    stored = record_kinds.kinds_of(store, [leg["socket"] for leg in legs])
    if not stored:
        return legs
    return [leg for leg in legs if stored.get(leg["socket"], "socket") == "socket"]


def _tenure_number(value) -> int | None:
    """One registry number as an int (``seats_tenures.number``); None when it is not one."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number


def _conductor_identity(row: dict, facts: dict, program: str | None,
                        bound, *, catalog=None) -> tuple[dict | None, bool, int | None, str | None, str | None]:
    """A session's Conductor identity (W1-F2b P1), decided from typed facts and its program's registry tenures only.

    Its own tenure row when the registry binds it (``current`` is the newest bound number, registry order, never
    liveness or a closed state), else the typed Conductor predicate for one the registry has not caught up with, else a
    plain session. A Conductor's fork is never promoted (it keeps its base's number for display). Never writes and never
    reads a tenure column the registry does not hold: ``sub_ordinal`` is the authority's ``TEXT`` value verbatim.
    → (tenure or None, is_conductor, conductor_n, kind, its typed fork source or None).
    """
    labels = facts.get("labels") if isinstance(facts.get("labels"), dict) else {}
    metadata = facts.get("metadata") if isinstance(facts.get("metadata"), dict) else {}
    typed = {**metadata, **labels}
    typed_fork = facts.get("fork_source") or typed.get("fork_source")
    fork_source = typed_fork if isinstance(typed_fork, str) and typed_fork.strip() else (
        "conductor" if row.get("kind") == "conductor_fork" else None)
    session = {**facts, "id": row.get("id"), "role": row.get("role"), "kind": row.get("kind")}
    number = rules.conductor_number(session, bound or (), row.get("conductor"))
    if (facts.get("fork_source") == "conductor" or typed.get("fork_source") == "conductor"
            or typed.get("kind") == "fork" or typed.get("fork") is True
            or rules.has_trait(row.get("kind"), "is_fork", catalog=catalog)
            or rules.has_trait(typed.get("kind"), "is_fork", catalog=catalog)):
        return None, False, number, row.get("kind"), fork_source
    if program:
        mine = [t for t in bound or () if t.get("session") == row.get("id")]
        own = max(mine, key=lambda t: _tenure_number(t.get("number")) or 0) if mine else None
        own_n = _tenure_number(own.get("number")) if own is not None else None
        if own_n is not None:
            numbers = [n for n in (_tenure_number(t.get("number")) for t in bound or () if t.get("session"))
                       if n is not None]
            current = own_n == max(numbers) if numbers else False
            return ({"role": "conductor", "scope": f"program:{program}", "number": own_n,
                     "sub_ordinal": str(own.get("sub_ordinal") or ""),
                     "current": current}, True, own_n, "conductor", fork_source)
        if rules.is_conductor_session(session, catalog=catalog):
            return None, True, number, "conductor", fork_source
    return None, False, (None if program is None else number), row.get("kind"), fork_source


def _backend(row: dict | None) -> str:
    """A row's session feed: claude or antigravity as recorded, every other row OpenCode's (as before)."""
    backend = (row or {}).get("backend")
    return backend if backend in ("claude", "antigravity") else "opencode"


def _phase(row: dict | None) -> str | None:
    """The phase of a row's card/1 (``session_card.phase``), None while it has none."""
    card = _card(row)
    return session_card.phase(card) if card is not None else None


def _card(row: dict | None) -> dict | None:
    """A session row's card/1 (``facts.card1``: P3 [ap:Y1I5DT] E2.1), None while its writer has not written one."""
    card = ((row or {}).get("facts") or {}).get("card1")
    return card if isinstance(card, dict) else None


# @beacon[
#   id=engine-meta@_card_context_fingerprint,
#   slice_labels=opc-engine,
#   kind=ast,
#   comment=The twelve projected card/1.context fields as one comparable tuple (None without a context dict), so Meta emits one coalesced session.context event per pass exactly when a displayed figure changed.,
# ]
def _card_context_fingerprint(card: dict | None) -> tuple | None:
    """One card's projected display figures (P3b, [ap:CTTBDO] §6.6.3) as a comparable 12-tuple (``state``,
    ``generation``, ``occupancy_tokens``, ``window_tokens``, ``measured_at``, ``model``, ``message_id``, ``source``,
    ``reason``, ``planning_reference.tokens``, ``advisory.target_fraction``, ``advisory.fraction_used``); None while the
    card or its context is not a dict. Comparing two cards' tuples is how ``Meta._plan`` decides a ``session.context``."""
    if not isinstance(card, dict):
        return None
    ctx = card.get("context")
    if not isinstance(ctx, dict):
        return None
    ref = ctx.get("planning_reference") if isinstance(ctx.get("planning_reference"), dict) else {}
    adv = ctx.get("advisory") if isinstance(ctx.get("advisory"), dict) else {}
    return (ctx.get("state"), ctx.get("generation"), ctx.get("occupancy_tokens"), ctx.get("window_tokens"),
            ctx.get("measured_at"), ctx.get("model"), ctx.get("message_id"), ctx.get("source"), ctx.get("reason"),
            ref.get("tokens"), adv.get("target_fraction"), adv.get("fraction_used"))


def _stored(card: dict) -> dict:
    """A card as a row keeps it: ``writer`` is the read path's verdict at answer time, never stored (P2 §3.2)."""
    return {k: v for k, v in card.items() if k != "writer"}


def _watched(row: dict | None) -> int:
    """The open Switchboard watches a host session owned when its card last read done (Program Core's claim)."""
    n = ((row or {}).get("facts") or {}).get("watched")
    return n if isinstance(n, int) and not isinstance(n, bool) else 0


def _accounting_owner(row: dict) -> str | None:
    """Read immutable birth attribution, never today's catalog default."""
    facts = row.get("facts") or {}
    for value in (row.get("accounting_owner"), rules.metadata(facts).get("accounting_owner"),
                  (facts.get("labels") or {}).get("accounting_owner"),
                  ((_card(row) or {}).get("labels") or {}).get("accounting_owner")):
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _member_turn_live(row: dict, coverage: dict) -> bool | None:
    """Canonical phase when card-backed; only explicit busy evidence survives legacy rows."""
    if _card(row) is not None:
        ph = _canonical_phase(row, coverage)
        return None if ph == "unknown" else ph in session_card.LIVE_PHASES
    entry = coverage.get(_backend(row))
    return None if is_silent(entry) or is_not_offered(entry) else True if row.get("busy") else None


def _reasons(card: dict | None, watched: int) -> list[str]:
    """A turn end's reasons in plain words: its card's (``session_card.phase_reasons``), and the watches it waits on."""
    said = list(session_card.phase_reasons(card)) if isinstance(card, dict) else []
    if watched and session_card.phase(card) == "done":
        said.append(f"idle, waiting on {watched} open Switchboard watch(es): the Switchboard wakes it")
    return said


def _gone_card(sid: str, backend: str, *, at=None, by: dict | None = None) -> dict:
    """The card of a session no backend holds now (its records deleted, or pruned by History, ``by`` its decider)."""
    return session_card.card(id=sid, runtime=RUNTIMES.get(backend, "opencode"), store={"kind": "engine",
                                                                                      "identity": None},
                             forgotten={"at": at, "decider": by or decider("unknown")})


def _native(row: dict) -> dict:
    """The stored host facts an Antigravity turn end is decided on, journalled with its seat.ended (the watch reads
    Meta's events): the launch boundary (socket as launched, first input, result_boundary), the stored delivery
    summary, occupancy and owner, and their freshness (agy_version, updated_at)."""
    facts = row.get("facts") or {}
    return {"socket": facts.get("socket"), "last_input": facts.get("last_input_uuid"),
            "boundary": facts.get("result_boundary"), "delivery": facts.get("delivery"),
            "occupied": facts.get("occupied"), "owner": facts.get("owner"),
            "agy_version": facts.get("agy_version"), "updated_at": facts.get("updated_at")}


def _session_ignited(row: dict) -> bool:
    """Whether a seat session ever received its first input (typed ignition fact, never title or tag).

    Native ``last_input`` / ``facts.last_input_uuid`` is the primary typed proof across backends; an actively
    starting or running session (``busy``) also counts so startup and minimal live cards stay running, while a
    never-ignited seat (null ``last_input_uuid`` and not busy) does not.
    """
    facts = row.get("facts") or {}
    return bool(row.get("last_input") or facts.get("last_input_uuid") or row.get("busy"))


def _leg_running(sessions, silent) -> bool:
    """Whether an open leg counts as a running line: a leg with no indexed session yet stays open, and a leg
    whose sessions are on a silent backend stays open (never dropped on an outage); once sessions are known, at
    least one must be ignited (so a never-ignited socket is not a running line, while an ignited one with an
    unknown turn still is)."""
    if not sessions:
        return True
    if any(_backend(m) in silent for m in sessions):
        return True
    return any(_session_ignited(m) for m in sessions)


def _not_offered(why) -> bool:
    """A feed's silent reason that is its not being offered (``feeds.FeedUnsupported``), not an outage."""
    text = str(why or "")
    return text == _feeds.AGY_ABSENT or text.startswith("no Antigravity adapter")


# ---------------------------------------------------------------------- small helpers

def _own(row: dict, owner: rules.Owner, holds: str | None = None, watched=(), *, catalog=None) -> dict:
    """One session's answers from the ladder's Owner, on every path one way (``Meta._owners``): its program (a program
    owner's identity), its problems, its place, the Conductor it names (its stamp's; itself when it is a program's
    Conductor by its title) and whether the step tracks it. ``catalog``: a caller's one hoisted session-kind catalog.
    → the row, filled in place."""
    facts = row.get("facts") or {}
    md = rules.metadata(facts)
    row["program"] = owner.identity if owner.kind == "program" else None
    row["problems"] = [owner.problem] if owner.problem else []
    row["place"] = rules.place(facts, owner, holds, catalog=catalog)
    row["conductor"] = md.get("conductor_sid") or md.get("conductor") or (
        row.get("id") if row["program"] and rules.is_conductor_session(facts, catalog=catalog) else None)
    row["tracked"] = 1 if (row["program"] or row["place"] != "UNPLACED" or row.get("id") in watched) else 0
    return row


def _gone(sid: str, backend: str) -> dict:
    """A session no backend holds now (``sessions(fresh=True)`` of one the index lacks): ended (a gone card), its place
    UNKNOWN."""
    return _lifecycle({"id": sid, "backend": backend, "place": UNKNOWN, "busy": 0, "archived": 0, "phase": "gone",
                       "facts": {"card1": _gone_card(sid, backend)}})


LIFECYCLE_COLUMNS = ("state", "lifetime_class", "state_at", "state_source", "closed_at", "ended_at", "end_reason", "decider")


def _lifecycle(row: dict, *, prior=None, now=None, stale=False, fresh_socket_gone=False) -> dict:
    """One row derivation for all reads and writes: unknown retains knowledge; force-close uses its latch decider."""
    card = _card(row)
    state, reason = rules.session_state(card, archived=bool(row.get("archived")), fresh_socket_gone=fresh_socket_gone)
    now = time.time() if now is None else now
    old = prior or {}
    if state is None:
        return {**row, **{key: old.get(key) for key in LIFECYCLE_COLUMNS}}
    card = card or {}
    source = {"card_version": card.get("version"), "read_at": now,
              "store_kind": (card.get("store") or {}).get("kind"),
              "store_identity": (card.get("store") or {}).get("identity")}
    if stale:
        source["stale"] = True
    close, forgotten = card.get("close") or {}, card.get("forgotten") or {}
    forced = card.get("operator_force_closed") if isinstance(card.get("operator_force_closed"), dict) else {}
    return {**row, "state": state,
            "lifetime_class": card.get("class") if card.get("class") in session_card.LIFETIME_CLASSES else None,
            "state_at": old.get("state_at") if state == old.get("state") and old.get("state_at") is not None else now,
            "state_source": source, "closed_at": close.get("closed_at"),
            "ended_at": (old.get("ended_at") or now) if state == "ended" else None,
            "end_reason": reason, "decider": forced.get("decider") if reason == "force_closed" else (
                forgotten.get("decider") or close.get("decider") or (
                    _close_fact(row)["decider"] if state in ("closed", "ended") else None))}


def _lifecycle_read(row: dict, coverage: dict) -> str | None:
    """Derive lifecycle live from readable stored cards, including A1 before keeper reclassification."""
    entry = coverage.get(_backend(row))
    if is_silent(entry) or is_not_offered(entry):
        return None
    return rules.session_state(_card(row), archived=bool(row.get("archived")),
                               fresh_socket_gone=row.get("end_reason") == "fresh_socket_gone")[0]


def _canonical_phase(row: dict, coverage: dict) -> str:
    """The row's canonical card phase, masked when its backend cannot answer."""
    entry = coverage.get(_backend(row))
    return "unknown" if is_silent(entry) or is_not_offered(entry) else session_card.effective_phase(
        _card(row), watched_count=_watched(row))


# @beacon[
#   id=engine-meta@_reading,
#   slice_labels=opc-seat-lifecycle,opc-program-core,opc-addressing,
#   kind=ast,
#   comment=Preserve the legacy Reading alongside additive lifecycle fields: card phase through rules.reading, never the stored lifecycle as a second phase map. Silent or unoffered backend and missing card read UNKNOWN; a done host owning watches reads waiting. Its clock remains the row write or last turn end.,
# ]
def _reading(row: dict | None, coverage: dict | None = None) -> Reading:
    if not row:
        return Reading(UNKNOWN, None)
    backend = _backend(row)
    entry = (coverage or {}).get(backend)
    stalled = bool(coverage) and (is_silent(entry) or (backend == "antigravity" and is_not_offered(entry)))
    value = rules.reading(_card(row), stalled=stalled, watched=_watched(row))
    return Reading(value, row.get("updated_at") if value == "busy" else (row.get("phase_at") or row.get("updated_at")))


def _holding(role: str | None) -> str | None:
    return f"the {role}'s holder" if role else None


def _quiet(read, *args):
    try:
        return read(*args)
    except Exception:  # noqa: BLE001
        return None


def _any_silent(read: dict) -> bool:
    """Whether a cold read found any source silent (§3: then "no source has it" cannot be said)."""
    return any(is_silent(said) for said in (read or {}).values())


def _above(line: dict) -> str | None:
    """The node directly above a journal line's target, from its ``ancestors`` (the write journal lists them from the
    top, ending with the target itself); None when the line does not say. A transport fixture that lists only the
    ancestors above the target (its last entry is not the target) names its parent by that last entry."""
    chain, target = line.get("ancestors") or [], line.get("target")
    if not target:
        return None
    if len(chain) >= 2 and chain[-1] == target:
        return chain[-2]
    return chain[-1] if chain else None


def _load(text):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _num(text):
    try:
        return float(text) if text not in (None, "") else None
    except ValueError:
        return None


def _oldest(sessions) -> str | None:
    """The oldest ``time.updated`` (ms) among OpenCode sessions read, as ``HISTORY``'s floor; None when none says."""
    found = [u for u in (_num((s.get("time") or {}).get("updated")) for s in sessions) if u]
    return str(min(found)) if found else None


def _whole(floor) -> str:
    """``HISTORY``'s reading in words."""
    n = _num(floor)
    return "whole from the beginning" if n == 0 else f"whole since {_iso(n / 1000)}" if n else "not known whole"


# @beacon[
#   id=engine-meta@calling_session,
#   slice_labels=opc-engine,opc-addressing,
#   kind=ast,
#   comment=Reads the calling session id across all three runtimes: CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID, or OPENCODE_SESSION_ID.,
# ]
def calling_session() -> str | None:
    """The session this process runs in, as its runtime names it (CC_CONTEXT_EXECUTION_ID, AGY_CONTEXT_EXECUTION_ID,
    OPENCODE_SESSION_ID): the one reading of "the caller" (``session(None)``, the Switchboard's waits)."""
    return (os.environ.get("CC_CONTEXT_EXECUTION_ID")
            or os.environ.get("AGY_CONTEXT_EXECUTION_ID")
            or os.environ.get("OPENCODE_SESSION_ID")
            or None)


def _core(value) -> str | None:
    """One AP handle's core, through the shared codec: no local AP regex lives here (H19 P5)."""
    return ap_core(value)


def _mirror_scope_handle(value) -> str | None:
    """Normalize a ``program:<handle>`` scope or a bare program handle to the index's ``[ap:CORE]`` handle form."""
    text = str(value or "").strip()
    if text.lower().startswith("program:"):
        text = text.split(":", 1)[1].strip()
    if not text:
        return None
    core = _core(text)
    if core:
        return f"[ap:{core}]"
    if _re.fullmatch(r"[A-Za-z0-9]{2,}", text):
        return f"[ap:{text.upper()}]"
    return text


_POLICY_COLUMNS = ("stage_config_handle", "policy_source", "policy_json", "policy_revision",
                   "superseded_root_policy", "policy_as_of")


def _policy_fields(resolved: dict, old: dict, fallback_nodes) -> tuple[dict, dict]:
    """One resolved policy read's row columns and tracked node UUIDs (W1-F3 §6.1.3).

    A transient unreadable source keeps the last good cached policy exactly as stale, including its node map.
    """
    if resolved.get("policy_coverage") == "workflowy_unreadable" and old.get("policy_json") is not None:
        fields = {key: old.get(key) for key in _POLICY_COLUMNS}
        fields.update(policy_coverage="stale_workflowy_unreadable",
                      policy_last_error=resolved.get("policy_last_error"))
        return fields, dict(fallback_nodes or {})
    return {"stage_config_handle": resolved.get("stage_config_handle"),
            "policy_source": resolved.get("policy_source"), "policy_json": resolved.get("policy"),
            "policy_coverage": resolved.get("policy_coverage"),
            "policy_revision": resolved.get("policy_revision"),
            "superseded_root_policy": int(bool(resolved.get("superseded_root_policy"))),
            "policy_as_of": resolved.get("policy_as_of"),
            "policy_last_error": resolved.get("policy_last_error")}, dict(resolved.get("policy_nodes") or {})


def _name(value) -> str | None:
    text = _re.sub(r"^\[name:[^\]]*\]\s*", "", str(value or "")).strip()
    text = _re.sub(r"^\[ap:[^\]]*\]\s*", "", text)
    return _re.sub(r"(?:\s+#[^\s#]+)+\s*$", "", text).strip() or None


def _quick_state(note: str) -> str | None:
    found = rules._quick_block(note or "")
    state = (found[1] if found else {}).get("state")
    return {"done": "done", "halted": "halted", "running": "running", "sealed": "sealed"}.get(str(state or ""))


def _epoch(value) -> float | None:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) / (1000 if value > 1e11 else 1)
    return None


def _iso(ts) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(float(ts), timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "?"
