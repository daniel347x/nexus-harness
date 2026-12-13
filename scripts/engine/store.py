"""The engine's one store (spec [ap:D0GOY0] §3): one SQLite file holding every engine module's tables.

What a caller learns:

- ``Store.open(path=None)``: the live file, ``$XDG_STATE_HOME/opencode-companion/engine/engine.sqlite3`` on the WSL
  disk (``OC_ENGINE_DIR`` names another folder, for tests and tools). Never under ``/mnt/``: working SQLite files and
  their locks stay on the WSL disk (``docs/session-history.md``); backups reach the Manager Library.
- ``Store.memory()``: the same store in memory, for tests.
- ``Store.reader(path, raise_on_stale=False)`` / ``store.check_reader_floors()``: a read-only view that survives a
  breaking epoch it is too old for (``reader_stale_error`` records it, the open reader stays usable for a typed answer)
  while a live check — before every ``Room`` query, and once before the reader returns, or strictly with
  ``raise_on_stale=True`` — refuses it with ``StaleBuildError``. Additive releases leave both floors at 0 and never raise.
- Tests and unadmitted Git checkouts cannot open the OS account's canonical live path for writing;
  explicit private paths and read-only ``Store.reader()`` keep their existing behavior.
- ``store.close()`` (or ``with Store.open() as store:``) closes the file; a store dropped without it closes as its last
  reference goes, so a one-line ``Seats.open().holder(…)`` leaves nothing open.
- ``store.schema(name, steps, min_writer_version=0, min_reader_version=0)``: bring one module's tables up to date,
  additively. ``name`` is the module (``seats``) or one part of it (``seats.tenures``); each name keeps its own
  version, so parts built side by side never share a counter. A step is one SQL statement or a sequence of them,
  applied once, in order, and never edited after it ships (append a step instead). A *breaking* release raises one of
  the two floors instead of refusing old builds outright: a writer whose code carries fewer steps than the store's
  writer floor is refused with ``StaleBuildError``, a reader below the reader floor likewise. Both default ``0``, so an
  additive release never locks an un-restarted old process out of a compatible store.
- ``with store.write(module) as tx:`` one transaction (``BEGIN IMMEDIATE``, so writers across processes queue
  behind the busy timeout). ``module`` is one module name or a declared set of them (``("strand", "msg")``, the
  one outbox pair a module writes with another); ``tx.execute(sql, args)`` may write only tables named with the
  declared modules' prefixes: ``engine_``, ``seats_``, ``meta_``, ``sb_`` (the Switchboard), ``alloc_``, ``desk_``,
  ``msg_``, ``strand_``. Anything else is refused with ``WriteRefused`` and the transaction rolls back. A write
  whose modules all lie inside the open transaction's declared set nests into it as a child ``Tx`` scoped to
  those prefixes (no nested ``BEGIN``/``COMMIT``/savepoint); a write outside the open set is refused. A migration's
   own steps, and only inside ``store.schema()``, may also drop its module's own tables, indexes and columns.
- ``store.read(sql, args)``: rows; a read never writes.
- ``with store.read_snapshot() as snap:`` one read-only WAL snapshot across statements; nested snapshots join it,
  and one inside a write reads that transaction without ending it. Writes and once-only acts cannot enter a snapshot.
- ``with store.once(key) as act:`` the once-only act: ``act.intend(intent)`` records the intent durably before the
  act, ``act.done(outcome, evidence)`` the outcome after it, ``act.release()`` frees a key on which nothing was done.
  A key already acted on is refused (``act.outcome`` says how it went). ``store.intents_pending()`` lists intents
  with no outcome (a crash between intent and outcome), for reconciliation.
- ``store.backup(dest)``: SQLite's online copy.
- The journal (§21, ``engine_events``): ``tx.event(kind, …)`` appends one event inside a module's own transaction (so it
  commits with that module's rows), ``store.event(module, kind, …)`` in a short one of its own, ``store.events(…)``
  reads them. ``kind`` is one of ``EVENT_KINDS``, the closed list (P7). The store writes the row for the module that
  records it, as it writes ``engine_once`` for every module: no module's SQL ever names the journal, so the prefix rule
  has no exception.
- Any thread may use a store, whichever thread opened it (``asyncio.to_thread``, an executor, the event loop's own): a
  thread waits for another thread's statement or transaction as a process waits for another process's, and is refused
  (``StoreError``) after ``LOCK_SECONDS``, never hung.

What it hides: the path and its private folder, WAL and ``synchronous=FULL`` (the host store's house pattern), the busy
timeout that lets CLI verbs, the keeper and readers share one file, the prefix rule's enforcement (an SQLite authorizer,
so no SQL is parsed here), the version table ``engine_schema``, the once-only table ``engine_once`` and the journal; and
the one connection every thread shares (``check_same_thread=False``) under the store's one re-entrant lock, held around
each statement and its rows, each transaction from ``BEGIN`` to ``COMMIT``, the mode the authorizer reads, the schema
versions, ``once``'s own reads and records, ``backup`` and ``close``. A once-only act itself runs unlocked (a Door send
can take seconds): the database keeps it once-only, across threads as across processes.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import pwd
import re
import sqlite3
import stat
import sys
import threading
import time
from typing import Any, Callable, Iterator, Sequence
import weakref

MODULES = ("engine", "seats", "meta", "sb", "desk", "alloc", "mark", "msg", "strand", "dk", "prog", "relay")  # each writes only tables named "<module>_…"
# The closed cross-module outbox allowlist (spec [ap:L7WER9] §6.1): a declared multi-module write is legal only
# between these pairs. ("meta", "prog") is W6-Engine-Typed's one addition, strictly for typed_migrate.py's atomic
# cutover commit; no other pair is added.
OUTBOX_WRITES: frozenset[tuple[str, str]] = frozenset({
    ("strand", "msg"), ("dk", "msg"), ("dk", "desk"), ("desk", "dk"), ("desk", "msg"),
    ("msg", "desk"), ("seats", "msg"), ("msg", "seats"), ("sb", "msg"), ("alloc", "msg"),
    ("prog", "msg"), ("prog", "seats"), ("prog", "dk"),
    ("prog", "desk"),   # W5-B.6: ProgRecords.seal's atomic Desk convergence (desk_rulings delivery_state)
    ("meta", "prog"),   # W6-Engine-Typed typed_migrate.py atomic cutover commit only
})
# The breaking-epoch manifest ([ap:RNQJZT] §3.4): every production ``store.schema`` name → the module holding its
# steps and the attribute naming them. ``_code_version_for`` resolves a name this process never applied lazily from
# here (a cross-module OUTBOX_WRITES pair must never fence itself), and an unknown name answers 0 — an old build that
# does not know a brand-new breaking sub-schema is fenced by it (0 < 1), never trusted with it.
# @beacon[
#   id=engine-store@CODE_SCHEMA_MODULES,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=The one manifest mapping every production engine_schema name to (module, steps attribute) so a cross-module write resolves another module's code version lazily instead of fencing itself; an unknown name answers 0, which is how a brand-new breaking sub-schema fences an old build.,
# ]
CODE_SCHEMA_MODULES: dict[str, tuple[str, str]] = {
    "engine": ("engine.store", "ENGINE_SCHEMA"),
    "seats.tenures": ("engine.seats.tenures", "SCHEMA"),
    "seats.duties": ("engine.seats.clock", "SCHEMA"),
    "seats.coverage": ("engine.seats.health", "COVERAGE_SCHEMA"),
    "seats.recoveries": ("engine.seats.recover", "SCHEMA"),
    "seats.mirror": ("engine.seats.mirror", "SCHEMA"),
    "seats.waits": ("engine.seats.policy", "SCHEMA"),
    "seats.queue": ("engine.seats.queue", "SCHEMA"),
    "meta.index": ("engine.meta.index", "SCHEMA"),
    "meta.closes": ("engine.meta.closes", "CLOSES_SCHEMA"),
    "meta.records": ("engine.meta.records", "SCHEMA"),
    "sb.cursor": ("engine.switchboard", "CURSOR_SCHEMA"),
    "sb.switch": ("engine.switchboard", "SWITCH_SCHEMA"),
    "sb.actions": ("engine.switchboard.actions", "SCHEMA"),
    "sb.commitments": ("engine.switchboard.commitments", "SCHEMA"),
    "sb.mirror": ("engine.switchboard.mirror", "SCHEMA"),
    "sb.watches": ("engine.switchboard.watches", "SCHEMA"),
    "desk": ("engine.desk.schema", "DESK_SCHEMA"),
    "alloc": ("engine.alloc.schema", "SCHEMA"),
    "mark": ("engine.mark.schema", "SCHEMA"),
    "msg": ("engine.msg.schema", "MSG_SCHEMA"),
    "strand": ("engine.strand.schema", "STRAND_SCHEMA"),
    "prog.records": ("engine.prog.schema", "PROG_SCHEMA"),
    "prog.boom": ("engine.prog.boom", "BOOM_SCHEMA"),
    "prog.bookkeeping": ("engine.prog.bookkeeping", "BOOKKEEPING_SCHEMA"),
    "prog.cards": ("engine.prog.cards", "CARDS_SCHEMA"),
    "prog.reports": ("engine.prog.reports", "REPORTS_SCHEMA"),
    "prog.rows": ("engine.prog.rows", "ROWS_SCHEMA"),
    "seats.forks": ("engine.seats.forks", "FORKS_SCHEMA"),
    "relay": ("engine.relay.schema", "RELAY_SCHEMA"),
    "dk": ("engine.dk.schema", "DK_SCHEMA"),
}
# The lazy resolution cache: one import and one ``len()`` per schema name per process, only ever filled when a live
# writer floor is above zero.
_RESOLVED_CODE_VERSIONS: dict[str, int] = {}
RESTORE_MARKER_NAME = "restore-marker.json"   # the Group N restore's one marker, beside the store file (W2-A §6.2)
STORE_DIR_ENV = "OC_ENGINE_DIR"
FILE_NAME = "engine.sqlite3"
BUSY_SECONDS = 30.0   # how long a writer waits for another process's transaction before giving up
LOCK_SECONDS = 2 * BUSY_SECONDS   # how long a thread waits for another thread's use of the store (one transaction that
                                  # waited the busy timeout to begin, then ran) before it is refused: never a hang

# W2-C's closed retirement allowlists: the only tables and schema-version names the store may ever drop or forget.
RETIRED_TABLES: frozenset[str] = frozenset({"desk_deliveries", "seats_deliveries", "sb_digest"})
RETIRED_SCHEMA_NAMES: frozenset[str] = frozenset({"seats.deliveries", "sb.digest"})
FK_CLEANUP_TABLES: frozenset[str] = frozenset({"desk_runs", "desk_rulings"})

# The engine's own tables (module "engine"). The keeper (S-B) and the journal (S-C) append their steps here.
# Step 9's two additive floor columns are named once: a database that already carries them (a hand-built fixture, or a
# file whose version row was reset) replays Step 9 as a no-op instead of failing on a duplicate column.
FLOOR_STEPS: tuple[str, ...] = (
    "ALTER TABLE engine_schema ADD COLUMN min_writer_version INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE engine_schema ADD COLUMN min_reader_version INTEGER NOT NULL DEFAULT 0",
)
ENGINE_SCHEMA: tuple = (
    # 1 · the once-only acts: the intent is committed before the act, the outcome after it (§3, P11)
    ("CREATE TABLE engine_once(key TEXT PRIMARY KEY, intent TEXT NOT NULL, intent_at REAL NOT NULL, "
     "outcome TEXT, outcome_at REAL, evidence TEXT)",
     "CREATE INDEX engine_once_pending ON engine_once(intent_at) WHERE outcome IS NULL"),
    # 2 · the keeper's heartbeat (§5, §13.2): one row, rewritten as each pass starts and ends
    ("CREATE TABLE engine_heartbeat(id INTEGER PRIMARY KEY CHECK (id = 1), pass INTEGER NOT NULL, "
     "started_at REAL NOT NULL, ended_at REAL, pid INTEGER, steps TEXT, errors TEXT)",),
    # 3 · the journal (§21): one row per event, written by the store for the module that records it (Tx.event)
    ("CREATE TABLE engine_events(id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL, "
     "module TEXT NOT NULL, program TEXT, session TEXT, subject TEXT, body TEXT NOT NULL)",
     "CREATE INDEX engine_events_at ON engine_events(at)",
     "CREATE INDEX engine_events_program ON engine_events(program, at)"),
    # 4 · P3 E3.2: age index for bounded retention steps on settled once-only records
    ("CREATE INDEX IF NOT EXISTS engine_once_outcome_at ON engine_once(outcome_at)",),
    # 5 · W2-A P1: deterministic restore-marker consumption and quarantine receipts
    ("CREATE TABLE IF NOT EXISTS engine_restore_receipts("
     "receipt_id TEXT PRIMARY KEY, "
     "marker_class TEXT NOT NULL CHECK(marker_class IN ('valid', 'malformed', 'unreadable')), "
     "status TEXT NOT NULL CHECK(status IN ('held', 'corrupt_quarantined')), "
     "quarantined_path TEXT, "
     "held_messages INTEGER NOT NULL DEFAULT 0, "
     "held_presentations INTEGER NOT NULL DEFAULT 0, "
     "recorded_at REAL NOT NULL, "
     "details_json TEXT NOT NULL DEFAULT '{}' CHECK(json_valid(details_json)))",),
    # 6 · W4-E P1: the change-follower query — Room.changes(kinds=…) filters (kind, id) under one index
    ("CREATE INDEX IF NOT EXISTS engine_events_kind_id ON engine_events(kind, id)",),
    # 7 · W6-Engine-Typed P1: typed engine_once columns + partial index + backfill (trigger deferred to P8 Step 8)
    ("ALTER TABLE engine_once ADD COLUMN owner_module TEXT NULL "
     "CHECK(owner_module IS NULL OR owner_module IN "
     "('engine','seats','meta','sb','desk','alloc','mark','msg','strand','dk','prog','relay'))",
     "ALTER TABLE engine_once ADD COLUMN intent_kind TEXT NULL "
     "CHECK(intent_kind IS NULL OR length(trim(intent_kind)) > 0)",
     "ALTER TABLE engine_once ADD COLUMN target_key TEXT NULL",
     "CREATE INDEX IF NOT EXISTS engine_once_owner_kind "
     "ON engine_once(owner_module, intent_kind, target_key) WHERE outcome IS NULL",
     "UPDATE engine_once SET "
     "owner_module = CASE "
     "WHEN key LIKE 'sb:%' OR key LIKE 'told:%' THEN 'sb' "
     "WHEN key LIKE 'seats:%' THEN 'seats' "
     "WHEN key LIKE 'desk:%' THEN 'desk' "
     "ELSE 'msg' END, "
     "intent_kind = CASE "
     "WHEN key LIKE 'sb:start:%' OR key LIKE 'sb:start_seat:%' THEN 'start_seat' "
     "WHEN key LIKE 'sb:wake:%' THEN 'wake' "
     "WHEN key LIKE 'sb:write:%' THEN 'write' "
     "WHEN key LIKE 'told:%' THEN 'watch_told' "
     "WHEN key LIKE 'sb:%' THEN COALESCE(NULLIF(json_extract(intent, '$.kind'), ''), 'sb_action') "
     "ELSE 'send' END, "
     "target_key = COALESCE(NULLIF(json_extract(intent, '$.socket'), ''), "
     "NULLIF(json_extract(intent, '$.target'), ''), key) "
     "WHERE owner_module IS NULL"),
    # 8 · W6-Engine-Typed P8 Enforcement: abort untyped 3-col inserts from old-snapshot detached children
    ("CREATE TRIGGER IF NOT EXISTS engine_once_require_typed "
     "BEFORE INSERT ON engine_once "
     "WHEN NEW.owner_module IS NULL OR NEW.intent_kind IS NULL OR NEW.target_key IS NULL "
     "BEGIN "
     "SELECT RAISE(ABORT, 'engine_once requires typed owner_module, intent_kind, target_key'); "
     "END",),
    # 9 · W5-B.6: the explicit breaking-epoch floors ([ap:RNQJZT]). Strictly additive and DEFAULT 0: an old build reads
    # and writes a migrated store untouched unless a breaking release deliberately raised a floor.
    FLOOR_STEPS,
)
RETENTION_DELETE_LIMIT = 500      # P3 E3.2: maximum rows deleted in one retention transaction
RETENTION_EXAMINE_LIMIT = 2000    # P3 E3.2: maximum index entries examined in one retention transaction
# The journal's closed list of event kinds (P7; unit 2's spec [ap:VXED27] §7): one writer and one meaning per kind.
# An unknown kind is refused, and so is a kind recorded by a module that is not its writer (the guard §9).
# Meta's observations: what a feed showed it. pause.changed (U03, [ap:2UPBBM] §5.2): a root re-read found its pause
# record changed ({now, before}), never at a program's first sight.
# session.closed, session.captured, session.forgotten (U05, [ap:E7O4O0] §3.3): the coarse lifecycle facts the state
# machine reads, each close and forget with its typed decider (engine.meta.holds.decider) beside its proof; records only,
# never rung and never in the inbox's log. session.context (P3b, [ap:CTTBDO] §6.6.3): the session's projected
# card/1.context figures changed, one coalesced record per Meta pass, likewise never rung and never logged.
# hold.admitted, hold.released, hold.refused, hold.orphaned (P3 [ap:Y1I5DT] E1.5): the hold step's acts and its
# orphan, records only likewise.
# program.changed (W4-E P1): a program's materialized summary bundle changed, written inside Meta.step's own transaction.
# session.changed (W4-E Chain 1): record-only, emitted when an already-indexed tracked session's displayed phase or busy
# bit moves without "seat.started" or "steer.arrived" — the App followers read it, never the Manager's inbox log.
META_KINDS: tuple = ("seat.started", "seat.ended", "steer.arrived", "leg.changed", "conductor.seated", "conductor.gone",
                     "pause.changed", "session.closed", "session.captured", "session.forgotten", "session.context",
                     "hold.admitted", "hold.released", "hold.refused", "hold.orphaned",
                     "program.changed", "session.changed")
# The Switchboard's verdicts and decisions: unit 1's turn-end verdicts (names and meanings unchanged; seat.failed, a
# turn that ended on an error its backend recorded, joined them: [ap:Q6S2S2]), a rule's timer, a commitment's change and
# an action's outcome.
SB_KINDS: tuple = ("socket.landed", "seat.halted", "seat.gone", "seat.failed", "seat.rested", "seat.stalled",
                   "seat.waiting", "timer.fired", "commitment.changed", "action.done")
ALLOC_KINDS: tuple = ("alloc.policy_changed", "alloc.look_recorded", "alloc.queue_changed", "alloc.hold_changed",
                      "alloc.spike_changed", "alloc.ladder_changed", "alloc.directive_committed",
                      "alloc.actuation_recorded", "alloc.actuation_resolved", "alloc.look_checkpoint_committed",
                      "alloc.price_run_recorded", "alloc.artifact_registered", "alloc.notice_recorded",
                      "alloc.reconciled")
# The mailbox's facts (W2-A §6.1): each written by the msg package alone, beside its own rows in one transaction.
MSG_KINDS: tuple = ("mail.sent", "mail.delivered", "mail.withdrawn", "mail.returned", "mail.held",
                    "mail.resolved", "mail.answered", "mail.handover_opened", "mail.handover_resolved",
                    "review_presentation_retry")
# The strand's loss record: strand.recorded, written by the strand package alone.
STRAND_KINDS: tuple = ("strand.recorded",)
# The docket's decision facts (W3-A §6.1): one beat each in a decision's life, written by the dk package alone.
DK_KINDS: tuple = ("decision.opened", "decision.answered", "decision.applied",
                   "decision.closed", "decision.resume_paid")
# The program records' facts (W4-B §2.1): each written by the prog package alone, beside its own rows in one
# transaction — plus the queue's own invalidation so W4-E's SnapshotBuilder hears every SealQueue change, and Tail
# Packet 3's four card/owed/report/row change facts the followers read (each still prog's alone).
PROG_KINDS: tuple[str, ...] = ("prog.record_changed", "prog.wait_changed", "prog.sealed", "prog.reopened",
                               "prog.seal_request_changed", "prog.pause_changed", "prog.config_changed",
                               "prog.card_changed", "prog.owed_changed", "prog.report_changed", "prog.row_changed")
# The seats' notification (W4-E P1 §5.1): a program Conductor tenure opened or ended, written by the seats package
# alone beside its own rows in the same transaction; standing roles emit none. "fork.reported" (Tail Packet 3) is a
# fork report's own record, likewise seats' alone.
SEATS_KINDS: tuple[str, ...] = ("tenure.changed", "fork.reported")
SEATS_QUEUE_KINDS: tuple[str, ...] = (
    "seats.item_admitted", "seats.item_arrived", "seats.item_undelivered", "seats.reconcile_applied",
)
MARK_EVENT_KINDS: tuple[str, ...] = (
    "mark.changed", "mark.note_changed", "mark.view_changed", "mark.tag_def_changed", "mark.meta_changed",
)
# The series relay's facts (Tail Packet 3 §4.1): each written by the relay package alone beside its own rows in the
# same transaction — a series root, a leg, a delegated piece check or an audit changed.
RELAY_KINDS: tuple[str, ...] = ("relay.series_changed", "relay.leg_changed", "relay.piece_check_changed",
                                "relay.audit_changed")
EVENT_KINDS: tuple = (META_KINDS + SB_KINDS + ALLOC_KINDS + MSG_KINDS + STRAND_KINDS + DK_KINDS
                      + SEATS_KINDS + SEATS_QUEUE_KINDS + PROG_KINDS + MARK_EVENT_KINDS + RELAY_KINDS)
# kind → the module that may record it: one writer per kind (§7). steer.arrived is Meta's alone: the watches read it
# (§19), and never write it.
WRITERS: dict = {**{k: ("meta",) for k in META_KINDS}, **{k: ("sb",) for k in SB_KINDS},
                 **{k: ("alloc",) for k in ALLOC_KINDS}, **{k: ("msg",) for k in MSG_KINDS},
                 **{k: ("strand",) for k in STRAND_KINDS}, **{k: ("dk",) for k in DK_KINDS},
                 **{k: ("seats",) for k in SEATS_KINDS},
                 **{k: ("seats",) for k in SEATS_QUEUE_KINDS},
                 **{k: ("prog",) for k in PROG_KINDS}, **{k: ("mark",) for k in MARK_EVENT_KINDS},
                 **{k: ("relay",) for k in RELAY_KINDS}}

_NAME = re.compile(r"^(?P<module>[a-z]+)(?:\.[a-z][a-z0-9_]*)?$")
_TRUSTED, _READ_ONLY = object(), object()
_READS = {sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}
_READ_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list",
                 "journal_mode", "synchronous", "busy_timeout", "foreign_keys", "user_version", "data_version",
                 "page_count", "page_size", "freelist_count", "integrity_check", "quick_check"}   # read, never set
# The six introspection pragmas always carry the table/index name in SQLite's arg2; they never write. Parameterized
# quick_check(table) is admitted separately inside _authorize only during _in_schema on an owned module table
# (W5-B.5a), while argumentless PRAGMA quick_check / integrity_check (arg2 is None) remain allowed via _READ_PRAGMAS.
# Every other readable pragma above is value-bearing (journal_mode, busy_timeout, …) and stays argument-free here.
# W2-A called the same set ``_PRAGMA_ARGUMENT_READS`` and W5-A ``_TABLE_READ_PRAGMAS``; main's name is the one kept.
_INTROSPECTION_PRAGMAS = {"table_info", "table_xinfo", "index_list", "index_info", "index_xinfo", "foreign_key_list"}
# action → which callback arguments name what it writes (each must carry the module's prefix)
_WRITES = {
    sqlite3.SQLITE_INSERT: (0,), sqlite3.SQLITE_UPDATE: (0,), sqlite3.SQLITE_DELETE: (0,),
    sqlite3.SQLITE_CREATE_TABLE: (0,), sqlite3.SQLITE_CREATE_VIEW: (0,),
    sqlite3.SQLITE_CREATE_INDEX: (0, 1), sqlite3.SQLITE_CREATE_TRIGGER: (0, 1),
    sqlite3.SQLITE_REINDEX: (0,),   # SQLite asks it of every index a CREATE INDEX builds
    sqlite3.SQLITE_DROP_TRIGGER: (0, 1),   # a module drops only a trigger whose name and table carry its prefix
    sqlite3.SQLITE_ALTER_TABLE: (1,),
}
# Drops are never an ordinary write (the schema stays additive). Inside Store.schema() alone, a module may drop its
# own prefixed tables and indexes: the one step that rebuilds a table it already owns (W2-B P2's desk_rulings).
_SCHEMA_WRITES = {sqlite3.SQLITE_DROP_TABLE: (0,), sqlite3.SQLITE_DROP_INDEX: (0, 1)}


class StoreError(Exception):
    """A store operation refused or failed, said plainly."""


class WriteRefused(StoreError):
    """A write outside the writing module's own tables, or any write through ``read``: nothing was written."""


# @beacon[
#   id=engine-store@StaleBuildError,
#   slice_labels=opc-engine,opc-data-map,
#   kind=ast,
#   comment=One breaking-epoch refusal at the Store authority: names the schema, the store's floor and this build's code version, says nothing was written and names the cure (restart on published origin/main). Raised by Store.schema, the outermost Store.write and Act.intend alone; Act.done and Act.release never raise it.,
# ]
class StaleBuildError(WriteRefused):
    """This process's build is older than a breaking epoch the store records: nothing was written.

    The schema's ``min_writer_version`` (or ``min_reader_version`` for a reader) is the code version a breaking release
    requires; a process whose code carries fewer steps is refused here at the one ``Store`` authority, so an
    un-restarted old writer can never write an incompatible shape (a CLI exits 75, a resident App answers 503, the
    keeper stops and waits for a restart). Additive releases leave both floors at 0 and never raise this."""

    def __init__(self, schema_name: str, disk_floor: int, code_version: int, *, floor_kind: str = "writer"):
        self.schema_name = schema_name
        self.disk_floor = int(disk_floor)
        self.code_version = int(code_version)
        self.floor_kind = floor_kind
        super().__init__(
            f"stale build: {schema_name} needs {floor_kind} version >= {self.disk_floor}, this build carries "
            f"{self.code_version}: restart this process on published origin/main (nothing was written)")


class ProgError(StoreError):
    """The base of every ``engine.prog`` error (W4-B): the program records' domain failure, said plainly."""


class ProgNotMigrated(ProgError):
    """The program records are not migrated yet (``prog_meta['records_migrated_at']`` unset): every writer and every
    replacement reader refuses with zero side effects (CLI exit 75, App HTTP 503), never an empty answer.

    Defined here, not in ``engine.prog``, so ``Watches.step`` and ``MailWorker.deliver`` import it from
    ``engine.store`` with no ``engine.prog`` import and no circular ``msg → prog`` import."""


class ProgNotFound(ProgError, LookupError):
    """A program record that does not exist."""


class ProgConflict(ProgError):
    """A compare-and-set version mismatch or an illegal transition: the enclosing transaction rolls back."""


class ProgInvalidRecord(ProgError, ValueError):
    """A malformed handle, kind, subkind, ending or JSON payload."""


class OnceRefused(StoreError):
    """A second act on a once-only key: it was already acted on, or another process holds its intent."""


class OnceCancelled(OnceRefused):
    """A caller's read-only guard refused inside BEGIN IMMEDIATE before any engine_once row was written."""


@dataclass(frozen=True)
class Pending:
    """An intent recorded with no outcome yet: its act may or may not have happened, so it is reconciled, never
    simply repeated. The typed fields are the W6-P1 ones (``None`` on a store that predates ``ENGINE_SCHEMA`` Step 7)."""
    key: str
    intent: dict
    intent_at: float
    owner_module: str | None = None
    intent_kind: str | None = None
    target_key: str | None = None


@dataclass(frozen=True)
class RetentionStep:
    """Outcome of one bounded retention step inside a single ``BEGIN IMMEDIATE`` transaction (P3 E3.2)."""
    examined: int
    deleted: int
    cursor: tuple[float, int] | None
    exhausted: bool


def step_retention_delete(
    tx: "Tx",
    *,
    table: str,
    age_expr: str,
    cutoff: float,
    after: tuple[float, int] | None = None,
    columns: str = "",
    predicate=None,
    nullable_age: bool = False,
    delete_limit: int = RETENTION_DELETE_LIMIT,
    examine_limit: int = RETENTION_EXAMINE_LIMIT,
) -> RetentionStep:
    """Delete at most ``delete_limit`` eligible rows chosen from at most ``examine_limit`` bare-index entries in
    ``(age_expr, rowid)`` ascending order strictly after ``after`` and below ``cutoff``, inside the caller's open
    ``BEGIN IMMEDIATE`` transaction. Two-branch resume seeks ``(age = ? AND rowid > ?)`` then ``(age > ? AND age < ?)``
    so SQLite uses the age index directly with no table scan or temp B-tree even when many rows share one age."""
    if delete_limit < 1 or examine_limit < 1:
        raise ValueError("retention delete_limit and examine_limit must be positive")
    select_cols = f"rowid AS _rowid, {age_expr} AS _age" + (f", {columns}" if columns else "")
    fetch_limit = min(delete_limit + 1, examine_limit) if predicate is None else examine_limit
    if after is None:
        where = f"{age_expr} IS NOT NULL AND {age_expr} < ?" if nullable_age else f"{age_expr} < ?"
        candidates = tx.execute(
            f"SELECT {select_cols} FROM {table} WHERE {where} ORDER BY {age_expr}, rowid LIMIT ?",
            (cutoff, fetch_limit),
        ).fetchall()
    else:
        last_age, last_rowid = after[0], int(after[1])
        if last_age >= cutoff:
            candidates = []
        else:
            candidates = tx.execute(
                f"SELECT {select_cols} FROM {table} WHERE {age_expr} = ? AND rowid > ? ORDER BY rowid LIMIT ?",
                (last_age, last_rowid, fetch_limit),
            ).fetchall()
            rem = fetch_limit - len(candidates)
            if rem > 0:
                candidates.extend(
                    tx.execute(
                        f"SELECT {select_cols} FROM {table} WHERE {age_expr} > ? AND {age_expr} < ? "
                        f"ORDER BY {age_expr}, rowid LIMIT ?",
                        (last_age, cutoff, rem),
                    ).fetchall()
                )
    to_delete: list[int] = []
    examined = 0
    last_key = after
    hit_delete_cap = False
    for row in candidates:
        if len(to_delete) >= delete_limit:
            hit_delete_cap = True
            break
        examined += 1
        last_key = (row["_age"], int(row["_rowid"]))
        if predicate is None or predicate(row):
            to_delete.append(int(row["_rowid"]))
    deleted = 0
    if to_delete:
        for at in range(0, len(to_delete), 500):
            chunk = to_delete[at:at + 500]
            deleted += tx.execute(
                f"DELETE FROM {table} WHERE rowid IN ({','.join('?' * len(chunk))})",
                chunk,
            ).rowcount
    exhausted = (not hit_delete_cap) and (len(candidates) < fetch_limit)
    return RetentionStep(
        examined=examined,
        deleted=deleted,
        cursor=None if exhausted else last_key,
        exhausted=exhausted,
    )


def default_path() -> Path:
    """The live store's file: ``$OC_ENGINE_DIR/engine.sqlite3`` when set, else under ``$XDG_STATE_HOME``."""
    folder = os.environ.get(STORE_DIR_ENV)
    if folder:
        return Path(folder) / FILE_NAME
    state = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(state) / "opencode-companion" / "engine" / FILE_NAME


@contextmanager
def patience(seconds: float) -> Iterator[None]:
    """Within the block, every ``Store.open()`` in this process waits at most ``seconds`` (not ``BUSY_SECONDS``) for
    another process's transaction, then refuses (``database is locked``). For a watchdog that must tell, never hang,
    when the store is held: ``oc.sh engine check``, whose own look and whose whole send path are as patient. Restored
    when the block ends."""
    global BUSY_SECONDS
    before, BUSY_SECONDS = BUSY_SECONDS, float(seconds)
    try:
        yield
    finally:
        BUSY_SECONDS = before


def _authorizer(store: weakref.ref):
    """The connection's authorizer: the store's prefix rule, reached through a weak reference. The store's own bound
    method would tie the store and its connection in a cycle, so a store dropped without ``close()``
    (``Seats.open().holder(…)``) would live on, its file, -wal and -shm open, until some later full garbage collection;
    held weakly, the store goes as its last reference does, and closes its connection then (``Store.__del__``). A
    statement prepared after that is refused."""
    def authorize(action, arg1, arg2, db_name, source):
        owner = store()
        return sqlite3.SQLITE_DENY if owner is None else owner._authorize(action, arg1, arg2, db_name, source)
    return authorize


def _module_of(name: str) -> str:
    m = _NAME.match(name or "")
    if not m or m["module"] not in MODULES:
        raise StoreError(f"{name!r} is not an engine module (one of {', '.join(MODULES)}, optionally `.part`)")
    return m["module"]


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _normalize_modules(module: str | Iterable[str]) -> tuple[str, ...]:
    """One module name, or a non-empty declared set of them → deduplicated module names in sorted order."""
    if isinstance(module, str):
        if module not in MODULES:
            raise StoreError(f"{module!r} is not an engine module ({', '.join(MODULES)})")
        return (module,)
    if isinstance(module, (bytes, bytearray)) or not isinstance(module, Iterable):
        raise StoreError(f"{module!r} is not an engine module ({', '.join(MODULES)})")
    items = list(module)   # consumed once: tuples, sets and one-shot iterators all work
    if not items:
        raise StoreError("declared write module set must be non-empty")
    for item in items:
        if not isinstance(item, str) or item not in MODULES:
            raise StoreError(f"{item!r} is not an engine module ({', '.join(MODULES)})")
    return tuple(sorted(set(items)))


def _code_version_for(name: str, instance_versions: dict[str, int]) -> int:
    """This build's code version for schema ``name``: what this process already applied, else the lazy manifest.

    The instance's own record comes first, so a test's synthetic schema (and every module this process has opened) is
    never fenced by a guess. Otherwise ``CODE_SCHEMA_MODULES[name]`` resolves the steps once per process; a name this
    build does not know answers ``0`` — which is how a brand-new breaking sub-schema refuses an old build rather than
    being entrusted to it."""
    if name in instance_versions:
        return int(instance_versions[name])
    cached = _RESOLVED_CODE_VERSIONS.get(name)
    if cached is not None:
        return cached
    target = CODE_SCHEMA_MODULES.get(name)
    if target is None:
        _RESOLVED_CODE_VERSIONS[name] = 0
        return 0
    module_path, attr = target
    try:
        version = len(getattr(import_module(module_path), attr))
    except Exception:  # noqa: BLE001 — an unimportable manifest entry is not trustworthy: fail closed as unknown
        version = 0
    _RESOLVED_CODE_VERSIONS[name] = version
    return version


def _fsync_dir(directory: Path) -> None:
    """Make a directory entry (a rename, a consumed marker) durable across a crash."""
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _classify_restore_marker(marker_path: Path) -> dict[str, Any] | None:
    """Read-only classification of the Group N restore marker: ``None`` (absent) or the valid/malformed/unreadable record.

    ``receipt_id`` and ``quarantined_path`` come from the marker's immutable content and file identity alone, never a
    wall clock, so a crash retry derives the identical pair. Nothing here writes."""
    try:
        info = os.lstat(marker_path)
    except FileNotFoundError:
        return None

    def corrupt(marker_class: str, content_sha: str | None, reason: str) -> dict[str, Any]:
        if marker_class == "unreadable":
            receipt_id = f"unreadable:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}"
            quarantined = marker_path.parent / f"{RESTORE_MARKER_NAME}.corrupt-unreadable-{info.st_dev}-{info.st_ino}"
        else:
            receipt_id = f"corrupt:{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{content_sha}"
            quarantined = marker_path.parent / f"{RESTORE_MARKER_NAME}.corrupt-{content_sha[:12]}-{info.st_ino}"
        return {"state": "restore_marker_corrupt", "marker_class": marker_class, "status": "corrupt_quarantined",
                "receipt_id": receipt_id, "quarantined_path": str(quarantined), "payload": None,
                "consumed": False, "reason": reason}

    if not stat.S_ISREG(info.st_mode):
        return corrupt("unreadable", None, "restore marker is not a regular file")
    try:
        with open(marker_path, "rb") as handle:
            raw_bytes = handle.read()
    except OSError as exc:
        return corrupt("unreadable", None, f"restore marker could not be read ({type(exc).__name__})")
    content_sha = hashlib.sha256(raw_bytes).hexdigest()[:24]
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except ValueError:
        return corrupt("malformed", content_sha, "restore marker is not a UTF-8 JSON object")
    if not isinstance(payload, dict):
        return corrupt("malformed", content_sha, "restore marker is not a UTF-8 JSON object")
    reason = None
    if type(payload.get("schema_version")) is not int or payload["schema_version"] != 1:
        reason = "schema_version is not the integer 1"
    else:
        for field in ("group", "snapshot", "restored_at", "engine_db"):
            value = payload.get(field)
            if not (isinstance(value, str) and value):
                reason = f"{field} is not a non-empty string"
                break
    if reason is None and "phase" in payload:
        if not (payload["phase"] is None or payload["phase"] in ("linking", "linked")):
            reason = "phase is not absent, null, 'linking' or 'linked'"
    consumed_at = payload.get("consumed_at")
    if reason is None and not (consumed_at is None or (isinstance(consumed_at, str) and consumed_at)):
        reason = "consumed_at is not null or a non-empty string"
    if reason is not None:
        return corrupt("malformed", content_sha, reason)
    if isinstance(consumed_at, str):
        return {"state": None, "marker_class": "valid", "status": "held", "receipt_id": None,
                "quarantined_path": None, "payload": payload, "consumed": True, "reason": None}
    fields = f"{payload['group']}|{payload['snapshot']}|{payload['restored_at']}|{payload['engine_db']}"
    receipt_id = f"valid:{hashlib.sha256(fields.encode('utf-8')).hexdigest()[:24]}"
    return {"state": "restore_pending", "marker_class": "valid", "status": "held", "receipt_id": receipt_id,
            "quarantined_path": None, "payload": payload, "consumed": False, "reason": None}


def _canonical_live_path() -> Path:
    """The operating-system account's live store, independent of HOME and XDG overrides."""
    return (Path(pwd.getpwuid(os.getuid()).pw_dir) / ".local" / "state" /
            "opencode-companion" / "engine" / FILE_NAME).resolve()


# @beacon[
#   id=engine-store@_is_unadmitted_git_checkout,
#   slice_labels=opc-engine,opc-stores,
#   kind=ast,
#   comment=Admit non-checkout runtime trees and verified checkout_local primary roots only; a git-file worktree never gains live-store write authority from a copied manifest.,
# ]
def _is_unadmitted_git_checkout() -> bool:
    """Check the executing source tree's existing published-source admission, without Git or live-store I/O."""
    repo_root = Path(__file__).resolve().parents[2]
    git = repo_root / ".git"
    if git.is_file():
        return True
    if not git.exists():
        return False
    from published_source import MODE_CHECKOUT_LOCAL, SourceError, _read_manifest
    try:
        manifest = _read_manifest(repo_root, expected_repo="opencode-companion", strict=True)
        return not (manifest and manifest["mode"] == MODE_CHECKOUT_LOCAL
                    and Path(manifest["checkout"]).resolve() == repo_root)
    except (OSError, ValueError, SourceError):
        return True


# @beacon[
#   id=engine@Store,
#   slice_labels=opc-engine,opc-data-map,opc-stores,
#   kind=ast,
#   comment=One prefix-authorized SQLite store across engine, seats, meta, sb, desk, alloc, mark, msg, strand, dk, prog and relay with test and unadmitted-checkout isolation at live writer open, hydrated additive schemas (schema-only quick_check(table) permits SQLite's internal ADD COLUMN CHECK validation and schema-scoped DROP COLUMN admission on an owned main table only), subset-only nested BEGIN IMMEDIATE writes, read-only WAL snapshots and one writer per journal kind including MARK_EVENT_KINDS, RELAY_KINDS, fork.reported and prog.{card,owed,report,row}_changed. last_tx_event_id comes from the root Tx only after COMMIT and stays None on rollback or event-free writes. Explicit min_writer_version/min_reader_version breaking floors (Step 9, DEFAULT 0) fence stale builds at Store.schema, the outermost Store.write and Act.intend alone via CODE_SCHEMA_MODULES, while Store.check_reader_floors refuses a stale reader live without closing it; additive releases never lock an old build out. Typed guarded once intents retain the Step 8 old-writer trigger; closed-allowlist retirement verifies copied rows and foreign keys. Group N restore receipts commit holds before acknowledgment or quarantine and readers report restore state without writing. One re-entrant lock protects the connection across threads.,
# ]
class Store:
    """One engine store: one SQLite connection with the prefix rule, the schema versions and the once-only acts,
    shared by every thread of the process under the store's one lock (``_held``)."""

    OUTBOX_WRITES = OUTBOX_WRITES   # the closed cross-module allowlist, reachable from the class too (W6-P1)

    def __init__(self, db: sqlite3.Connection, path: Path | None):
        self._lock = threading.RLock()   # the one lock: the connection and every piece of state below (``_held``)
        self.db = db
        self.path = path
        self.db.row_factory = sqlite3.Row
        self._mode: Any = _TRUSTED
        self._denied: str | None = None
        self._tx: Tx | None = None
        self.last_tx_event_id: int | None = None
        self._read_tx: ReadSnapshot | None = None
        self._versions: dict[str, int] = {}
        self._min_writers: dict[str, int] = {}   # the store's breaking-epoch floors, by schema name (W5-B.6)
        self._min_readers: dict[str, int] = {}
        self._code_versions: dict[str, int] = {}   # what THIS build applied, by schema name (never a guess)
        self._has_floor_columns: bool = False
        self.reader_stale_error: StaleBuildError | None = None   # the last live reader-floor refusal (check_reader_floors)
        self._in_schema: bool = False   # only Store.schema() may drop a module's own tables (_SCHEMA_WRITES)
        self.db.set_authorizer(_authorizer(weakref.ref(self)))   # weakly: a dropped store closes at once
        self._run("CREATE TABLE IF NOT EXISTS engine_schema(name TEXT PRIMARY KEY, version INTEGER NOT NULL, "
                  "updated_at REAL NOT NULL)")
        # Hydrate every applied schema's version, as Store.reader() does: a fresh Store.open() must recognize the
        # schemas already on disk, so a lazy schema() check made inside an open "msg" transaction is an O(1)
        # no-op instead of a widening "seats" write that would be refused (W2-A Chain 1 r2, WO-2). A store written
        # before ENGINE_SCHEMA Step 9 has no floor columns and hydrates with both floors empty, zero OperationalError.
        self._hydrate_schema_table()
        self._mode = _READ_ONLY
        self.schema("engine", ENGINE_SCHEMA)
        # Step 9 has now added the floor columns on a store that predated them; hydrate once more so the floors are
        # live in this process without a second open.
        self._hydrate_schema_table()

    # ------------------------------------------------------------------ opening

    @classmethod
    def open(cls, path: str | os.PathLike | None = None) -> "Store":
        """Open a private WSL writer; tests and unadmitted Git sources cannot write the canonical live store."""
        path = Path(path) if path else default_path()
        resolved = path.expanduser().resolve()
        if resolved.as_posix().startswith("/mnt/"):
            raise StoreError(f"the engine's store stays on the WSL disk, never under /mnt/ ({resolved}): SQLite's "
                             "locks are unreliable on the Windows drive; its backups reach the Manager Library")
        if resolved == _canonical_live_path():
            if (os.environ.get("OC_TEST_ISOLATION") == "1" or os.environ.get("PYTEST_CURRENT_TEST")
                    or "pytest" in sys.modules):
                raise StoreError(f"live_store_refused_in_test: pass an explicit private engine path ({resolved})")
            if _is_unadmitted_git_checkout():
                raise StoreError(f"live_store_refused_from_checkout: use a private engine path ({resolved})")
        resolved.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(resolved.parent, 0o700)
        db = sqlite3.connect(resolved, isolation_level=None, timeout=BUSY_SECONDS, cached_statements=0,
                             check_same_thread=False)   # any thread, one at a time: the store's lock (_held)
        try:
            db.execute(f"PRAGMA busy_timeout={int(BUSY_SECONDS * 1000)}")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            os.chmod(resolved, 0o600)
            store = cls(db, resolved)
            store._consume_restore_marker()
            return store
        except BaseException:
            db.close()
            raise

    @classmethod
    def reader(cls, path: str | os.PathLike | None = None, *, raise_on_stale: bool = False) -> "Store":
        """A read-only view of a store file (``oc.sh meta``, ``meta compare``): SQLite's ``mode=ro``, every statement
        under the read rule, no schema step. ``read_snapshot()`` opens a read-only BEGIN DEFERRED WAL snapshot too.
        A module's ``schema()`` is a no-op when the file already holds that version, and refused otherwise;
        any write is refused. A missing file raises.

        ``check_reader_floors()`` runs before this returns: a non-additive breaking epoch this build is too old for
        sets ``reader_stale_error`` and leaves the reader open, so a caller such as ``Room`` can answer its typed
        unavailable coverage instead of losing the connection (its per-query check raises ``StaleBuildError``).
        ``raise_on_stale=True`` is the strict boundary for a bare CLI/App reader: it closes the connection and raises
        ``StaleBuildError`` instead of returning a store it cannot safely read."""
        path = Path(path) if path else default_path()
        resolved = path.expanduser().resolve()
        if not resolved.exists():
            raise StoreError(f"no engine store at {resolved}")
        db = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, isolation_level=None, timeout=BUSY_SECONDS,
                             cached_statements=0, check_same_thread=False)   # any thread, under the store's lock
        store = cls.__new__(cls)
        store._lock = threading.RLock()   # as __init__: the one lock (``_held``), which a reader needs too
        store.db, store.path = db, resolved
        db.row_factory = sqlite3.Row
        store._mode, store._denied, store._tx = _READ_ONLY, None, None
        store.last_tx_event_id = None
        store._read_tx = None
        store._in_schema = False   # only Store.schema() sets it; a reader's writes are refused anyway
        store._versions = {}
        store._min_writers, store._min_readers = {}, {}
        store._code_versions = {}
        store._has_floor_columns = False
        store.reader_stale_error = None
        store._hydrate_schema_table()   # a pre-Step-9 backup hydrates with empty floors, never OperationalError
        db.set_authorizer(_authorizer(weakref.ref(store)))
        store.read_only = True
        try:
            store.check_reader_floors()
        except StaleBuildError:
            if raise_on_stale:
                db.close()
                raise
        return store

    @classmethod
    def memory(cls) -> "Store":
        """The in-memory adapter: the same interface and rules, nothing on disk (tests)."""
        db = sqlite3.connect(":memory:", isolation_level=None, cached_statements=0, check_same_thread=False)
        db.execute("PRAGMA foreign_keys=ON")
        return cls(db, None)

    def restore_marker_state(self) -> str | None:
        """Read-only fail-closed restore-marker check: ``None`` | ``'restore_pending'`` | ``'restore_marker_corrupt'``.

        It reads the filesystem alone — no SQLite table, no schema step, no marker write — so it works on
        ``Store.reader()``, on an old database without ``engine_restore_receipts``, and on ``Store.memory()`` (which
        has no disk marker and answers ``None``)."""
        if self.path is None:
            return None
        info = _classify_restore_marker(self.path.parent / RESTORE_MARKER_NAME)
        return None if info is None else info["state"]

    def enable_foreign_keys(self) -> None:
        """Enforce this connection's declared foreign keys (outside any transaction, where the pragma would no-op).

        SQLite runs with foreign-key enforcement off by default; a module that declares references (the allocator's
        actuation ledger does) calls this once before its schema step. The pragma is per connection, and setting it
        inside an open transaction is silently ignored, so this is called on the writer path only, before any
        ``BEGIN``. It writes no row.
        """
        with self._held():
            self._run("PRAGMA foreign_keys=ON")

    def close(self) -> None:
        """Close the connection, from any thread; another thread's open transaction ends first."""
        with self._held():
            self.db.close()

    def __del__(self) -> None:
        # A store dropped without close() (Seats.open().holder(…)) closes its file now, as a file object does, from
        # whichever thread drops it. Its connection alone never would before a full garbage collection (CPython's
        # sqlite3 keeps each connection in a cycle with its own statement cache), so a long-lived process or a long
        # test run would hold every such store's file, -wal and -shm open until then. No lock: with the last reference
        # gone, no thread is using the store.
        try:
            self.db.close()
        except Exception:  # noqa: BLE001 — never raise from the collector (a half-built store, interpreter shutdown)
            pass

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ------------------------------------------------------------------ schema

    # @beacon[
    #   id=engine-store@Store.schema,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Bring one schema's tables to len(steps) under the module prefix rule, recording this build's version FIRST so a cross-module OUTBOX write never self-fences. A live writer floor above this build refuses before any DDL; a reader's min_reader floor refuses likewise. The W2-A WO-2 fast path returns without entering a write when both the disk version and the declared floors are already satisfied, and a breaking release may raise a floor inside the same transaction as its steps.,
    # ]
    def schema(self, name: str, steps: Sequence, *, min_writer_version: int = 0,
               min_reader_version: int = 0) -> int:
        """Bring ``name``'s tables to version ``len(steps)``: apply the steps not yet applied, in order, in one
        transaction, under the module's prefix rule. → the version. Additive: a store a newer build migrated further
        is left as it is (its extra tables and columns do not disturb older code), and both floors default 0 so an
        additive release never locks an un-restarted old build out.

        A *breaking* release raises a floor instead: ``min_writer_version`` refuses every write from a build whose code
        carries fewer steps (``StaleBuildError``), ``min_reader_version`` every reader below it. A breaking release
        with no DDL appends one no-op step (``("SELECT 1",)``) so its version is the floor it declares."""
        module = _module_of(name)
        wanted = len(steps)
        with self._held():
            # FIRST, before any early return or check: this process carries ``wanted`` steps for ``name`` now, so its
            # own cross-module write must never fence itself on a floor it is about to satisfy (W5-B.6).
            self._code_versions[name] = max(self._code_versions.get(name, 0), wanted)
            if not getattr(self, "read_only", False) and self._min_writers.get(name, 0) > wanted:
                raise StaleBuildError(name, self._min_writers[name], wanted)
            if getattr(self, "read_only", False) and self._min_readers.get(name, 0) > wanted:
                raise StaleBuildError(name, self._min_readers[name], wanted, floor_kind="reader")
            # W2-A WO-2's no-op: a version and declared floors already satisfied return without entering a write, so
            # a lazy schema() check inside an open "msg" transaction never widens it to another module.
            if (self._versions.get(name, -1) >= wanted
                    and self._min_writers.get(name, 0) >= min_writer_version
                    and self._min_readers.get(name, 0) >= min_reader_version):
                return self._versions[name]
            with self.write(module) as tx:
                row = self._run("SELECT version FROM engine_schema WHERE name=?", (name,)).fetchone()
                version = row[0] if row else 0
                disk_writer, disk_reader = self._disk_floors(name)
                if disk_writer > wanted:   # a floor another process raised since this store opened
                    raise StaleBuildError(name, disk_writer, wanted)
                self._in_schema = True
                # A file that already carries the floor columns (its version row was reset, or a fixture built it):
                # re-running Step 9's ALTERs would be a duplicate column, so they replay as the no-op they are.
                already_floored = set(FLOOR_STEPS) if name == "engine" and self._has_floor_columns else set()
                try:
                    for step in steps[version:]:
                        for statement in ([step] if isinstance(step, str) else step):
                            if statement in already_floored:
                                continue
                            tx.execute(statement)
                finally:
                    self._in_schema = False
                new_version = max(version, wanted)
                new_writer = max(disk_writer, int(min_writer_version))
                new_reader = max(disk_reader, int(min_reader_version))
                if version < wanted or new_writer != disk_writer or new_reader != disk_reader:
                    if self._has_floor_columns:
                        self._run("INSERT INTO engine_schema(name, version, updated_at, min_writer_version, "
                                  "min_reader_version) VALUES (?,?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                                  "version=excluded.version, updated_at=excluded.updated_at, "
                                  "min_writer_version=excluded.min_writer_version, "
                                  "min_reader_version=excluded.min_reader_version",
                                  (name, new_version, time.time(), new_writer, new_reader))
                    else:
                        # The step that adds the floor columns is itself the first one to run here (Step 9), so the
                        # row is written before this store has re-read the columns; defaults keep both floors at 0.
                        self._run("INSERT INTO engine_schema(name, version, updated_at) VALUES (?,?,?) "
                                  "ON CONFLICT(name) DO UPDATE SET version=excluded.version, "
                                  "updated_at=excluded.updated_at",
                                  (name, new_version, time.time()))
            self._versions[name] = max(version, wanted)
            self._min_writers[name] = max(self._min_writers.get(name, 0), disk_writer, int(min_writer_version))
            self._min_readers[name] = max(self._min_readers.get(name, 0), disk_reader, int(min_reader_version))
            return self._versions[name]

    # @beacon[
    #   id=engine-store@Store.check_reader_floors,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=The live read-only breaking-epoch check for readers: one indexed read of positive min_reader_version rows, each compared with this build's code version (instance record first, manifest second, unknown 0). A floor above the code records reader_stale_error and raises StaleBuildError; nothing is written and the reader stays open, so Room can answer coverage store stale_build on every query, including after another process raised the floor.,
    # ]
    def check_reader_floors(self) -> None:
        """Refuse a non-additive breaking epoch live, from any open store (reader or writer), writing nothing.

        Called by ``Store.reader()`` before it returns and by ``Room`` before each query (a resident reader notices a
        floor another writer raised after it opened). A passing check clears ``reader_stale_error``; a refusal records
        the error there and raises it, and the store stays open and usable for the caller's typed answer."""
        self.reader_stale_error = None
        if not getattr(self, "_has_floor_columns", False):
            # A resident reader may have opened a pre-Step-9 backup before another
            # process installed the additive columns and then raised a breaking floor.
            with self._held():
                self._hydrate_schema_table()
            if not self._has_floor_columns:
                return
        with self._held():
            rows = self._run("SELECT name, min_reader_version FROM engine_schema "
                             "WHERE min_reader_version > 0").fetchall()
        for row in rows:
            name, floor = row["name"], int(row["min_reader_version"])
            code_version = _code_version_for(name, self._code_versions)
            if floor > code_version:
                error = StaleBuildError(name, floor, code_version, floor_kind="reader")
                self.reader_stale_error = error
                raise error

    # ------------------------------------------------------------------ retirement

    def commit_retired_drop(self, tables: Sequence[str], *, schema_names: Sequence[str] = (),
                            pre_check: Callable[[], None] | None = None,
                            on_dropped: Callable[[list[str]], None] | None = None) -> list[str]:
        """Drop closed-allowlist retired tables and forget their schema versions in ONE trusted transaction.

        Every name is validated against ``RETIRED_TABLES``/``RETIRED_SCHEMA_NAMES`` before a transaction opens, so an
        invalid request changes nothing. Inside one ``BEGIN IMMEDIATE`` the optional ``pre_check`` runs first, each
        present table is dropped through ``self._run``, its ``engine_schema`` row is deleted, and ``PRAGMA
        foreign_key_check`` must come back empty or the whole retirement rolls back (``StoreError``); ``on_dropped``
        then runs inside the same transaction. The in-process schema versions are forgotten only after the commit.
        → the sorted tables actually dropped (``[]`` when they are already absent)."""
        if getattr(self, "read_only", False):
            raise WriteRefused("a read never writes")
        if isinstance(tables, (str, bytes)) or isinstance(schema_names, (str, bytes)):
            raise WriteRefused("tables and schema_names are sequences of names, never a bare string")
        for table in tables:
            if not isinstance(table, str) or table not in RETIRED_TABLES:
                raise WriteRefused(f"table {table!r} is not in RETIRED_TABLES")
        for schema in schema_names:
            if not isinstance(schema, str) or schema not in RETIRED_SCHEMA_NAMES:
                raise WriteRefused(f"schema {schema!r} is not in RETIRED_SCHEMA_NAMES")
        req_tables = sorted(set(tables))
        req_schemas = sorted(set(schema_names))
        with self._own():
            if pre_check is not None:
                pre_check()
            present = {r[0] for r in self._run("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            dropped = [t for t in req_tables if t in present]
            for table in dropped:
                self._run(f'DROP TABLE IF EXISTS "{table}"')
            for schema in req_schemas:
                self._run("DELETE FROM engine_schema WHERE name = ?", (schema,))
            fk_rows = self._run("PRAGMA foreign_key_check").fetchall()
            if fk_rows:
                raise StoreError(f"foreign_key_check failed after dropping {dropped}: "
                                 f"{[tuple(r) for r in fk_rows[:5]]}")
            if on_dropped is not None:
                on_dropped(dropped)
        for schema in req_schemas:
            self._versions.pop(schema, None)
        return dropped

    # @beacon[
    #   id=engine@Store.drop_retired_tables,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Drops only the closed RETIRED_TABLES allowlist (desk_deliveries, seats_deliveries, sb_digest), deleting their RETIRED_SCHEMA_NAMES versions and proving PRAGMA foreign_key_check empty in the same trusted transaction, so a failure (F-3) rolls back every drop and schema delete; returns the sorted tables actually dropped.,
    # ]
    def drop_retired_tables(self, tables: Sequence[str], *, schema_names: Sequence[str] = ()) -> list[str]:
        """Retire closed-allowlist tables and their schema versions (see ``commit_retired_drop``)."""
        return self.commit_retired_drop(tables, schema_names=schema_names)

    # @beacon[
    #   id=engine@Store.rebuild_table_drop_fk,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Rebuilds an FK_CLEANUP_TABLES table whose shipped DDL still references desk_deliveries, copying every row through a side table in one trusted transaction: identical column order, row count and index shapes, PRAGMA foreign_key_check empty, and an interruption (F-1) rolls back to the old table; an already-clean or absent table is an idempotent no-op returning False.,
    # ]
    def rebuild_table_drop_fk(self, table: str, new_create_sql: str, index_sqls: Sequence[str]) -> bool:
        """Rebuild ``table`` without its obsolete ``desk_deliveries`` foreign key, preserving every row and index."""
        if getattr(self, "read_only", False):
            raise WriteRefused("a read never writes")
        if not (isinstance(table, str) and table in FK_CLEANUP_TABLES):
            raise WriteRefused(f"table {table!r} is not in FK_CLEANUP_TABLES")
        if not (isinstance(new_create_sql, str) and "desk_deliveries" not in new_create_sql.lower()):
            raise WriteRefused("replacement DDL must not reference desk_deliveries")
        existing = self.read("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))
        if not existing or "desk_deliveries" not in (existing[0]["sql"] or "").lower():
            return False
        tmp_table = f"{table}__w2c_rebuild"
        tmp_create_sql = re.sub(
            rf'(CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?)["`]?\b{re.escape(table)}\b["`]?',
            rf'\1"{tmp_table}"', new_create_sql, count=1, flags=re.IGNORECASE,
        )
        with self._own():
            current = self.read("SELECT sql FROM sqlite_master WHERE type='table' AND name=?", (table,))
            if not current or "desk_deliveries" not in (current[0]["sql"] or "").lower():
                return False
            before_cols = [r["name"] for r in self._run(f'PRAGMA table_info("{table}")').fetchall()]
            before_count = self._run(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            self._run(f'DROP TABLE IF EXISTS "{tmp_table}"')
            self._run(tmp_create_sql)
            new_cols = [r["name"] for r in self._run(f'PRAGMA table_info("{tmp_table}")').fetchall()]
            if new_cols != before_cols:
                raise StoreError(f"rebuild column mismatch for {table}: {new_cols} != {before_cols}")
            self._run(f'INSERT INTO "{tmp_table}" SELECT * FROM "{table}"')
            self._run(f'DROP TABLE "{table}"')
            self._run(new_create_sql)
            self._run(f'INSERT INTO "{table}" SELECT * FROM "{tmp_table}"')
            self._run(f'DROP TABLE "{tmp_table}"')
            for idx_sql in index_sqls:
                self._run(idx_sql)
            after_count = self._run(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
            if after_count != before_count:
                raise StoreError(f"rebuild row-count mismatch for {table}: {after_count} != {before_count}")
            fk_rows = self._run(f'PRAGMA foreign_key_check("{table}")').fetchall()
            if fk_rows:
                raise StoreError(f"foreign_key_check failed on {table}: {[tuple(r) for r in fk_rows[:5]]}")
        return True

    # ------------------------------------------------------------------ write and read

    # @beacon[
    #   id=engine-store@Store.write,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=One writer transaction (BEGIN IMMEDIATE) for one module or a declared OUTBOX_WRITES set, nesting into a compatible open transaction and refusing a widening one. The outermost BEGIN first enforces the live breaking-epoch floors (engine always, and every positive floor whose module this write declares) with one empty indexed read in the steady state, rolling the whole transaction back with StaleBuildError before a byte is written.,
    # ]
    @contextmanager
    def write(self, module: str | Iterable[str]) -> Iterator["Tx"]:
        """One transaction for one module or a declared set of them; it commits when the block ends and rolls back on
        any exception. The store's lock is held from ``BEGIN`` to ``COMMIT``: another thread's statement never joins
        this transaction, and another thread's write waits for it (as another process's does) instead of nesting into
        it or being refused. A write whose modules are all inside the open transaction's set nests into it as a child
        ``Tx`` scoped to those prefixes (no nested ``BEGIN``/``COMMIT``/savepoint); a widening write is refused.
        ``last_tx_event_id`` is the root transaction's last event only after COMMIT succeeds, otherwise None. The one
        transaction's outermost ``BEGIN`` also enforces the live breaking-epoch floors (``StaleBuildError``, nothing
        written): ``engine``'s floor always, and any other raised floor whose module this write declares."""
        if getattr(self, "read_only", False):
            raise WriteRefused(f"a {module!r} write on a read-only store (Store.reader): nothing was written")
        wanted = _normalize_modules(module)
        wanted_set = frozenset(wanted)
        wanted_label = wanted[0] if len(wanted) == 1 else "+".join(wanted)
        with self._held():
            if self._read_tx is not None:
                raise StoreError(f"a {wanted_label} write inside an open read_snapshot()")
            if self._tx is not None:   # this thread's own open transaction: no other thread holds the lock now
                if not (wanted_set <= self._tx.modules):
                    raise StoreError(f"cannot widen open {self._tx.module} transaction to {wanted_label}: "
                                     "one module's transaction at a time")
                prev_tx = self._tx
                child = Tx(self, wanted)
                self._tx = child
                try:
                    yield child
                finally:
                    child._active = False
                    self._tx = prev_tx
                return
            self.last_tx_event_id = None
            self._run("BEGIN IMMEDIATE")
            if self._has_floor_columns:
                try:
                    self._enforce_writer_floors(wanted_set)
                except BaseException:
                    self._rollback()
                    raise
            tx = self._tx = Tx(self, wanted)
            try:
                yield tx
            except BaseException:
                tx._active = False
                self._tx = None
                self._rollback()
                raise
            tx._active = False
            self._tx = None
            try:
                self._run("COMMIT")
            except BaseException:
                self._rollback()
                raise
            self.last_tx_event_id = tx._last_event_id

    def read(self, sql: str, args: Sequence = ()) -> list[sqlite3.Row]:
        """Rows of one statement; any write through it is refused."""
        with self._held():   # the rows are fetched under the lock too: fetching steps the statement on the connection
            return self._execute(_READ_ONLY, sql, args, "read() never writes").fetchall()

    @contextmanager
    def read_snapshot(self) -> Iterator["ReadSnapshot"]:
        """One read-only snapshot, joining an existing snapshot or write without ending its transaction."""
        with self._held():
            if self._read_tx is not None:
                yield self._read_tx
                return
            if self._tx is not None:
                snap = self._read_tx = ReadSnapshot(self)
                try:
                    yield snap
                finally:
                    snap._closed = True
                    self._read_tx = None
                return
            self._run("BEGIN DEFERRED")
            snap = self._read_tx = ReadSnapshot(self)
            try:
                yield snap
            except BaseException:
                snap._closed = True
                self._read_tx = None
                self._rollback()
                raise
            snap._closed = True
            self._read_tx = None
            try:
                self._run("COMMIT")
            except BaseException:
                self._rollback()
                raise

    @contextmanager
    def table_census(self) -> Iterator["Store"]:
        """Share ONE ``sqlite_master`` census across a group of read-only schema probes, opening NO transaction.

        ``tables()`` caches its census per open transaction or snapshot, so a bulk listing's probes cost one query.
        A single-entity read (``Room.program``, ``Room.tenures`` …) has no such transaction, and it must not open one
        just to share the census: a read stays a plain read-only SELECT sequence, with no ``BEGIN DEFERRED`` of its
        own. This scope gives those probes the same one-census reading without a transaction. Nested scopes share the
        outermost census and restore in order; the census is dropped when its outermost scope ends.
        """
        token = object()
        scopes = getattr(self, "_census_scopes", None)
        if scopes is None:
            scopes = self._census_scopes = []
        scopes.append(token)
        try:
            yield self
        finally:
            try:
                scopes.remove(token)
            except ValueError:
                pass
            if not scopes:
                cached = getattr(self, "_table_census", None)
                if cached is not None and cached[0] is token:
                    self._table_census = None

    def tables(self) -> dict[str, str]:
        """Every table's name → CREATE statement, from ONE ``sqlite_master`` read per transaction, snapshot or
        ``table_census()`` scope.

        A bulk listing asks several schema questions inside one snapshot (the session index, the record tables, the
        seat tenures and the program records); one query per question would make a page's statement count depend on
        the number of helpers rather than on the page. The census is keyed by the open transaction object or census
        scope and dropped with it, so a table created after a snapshot is seen by the next one — never inside the
        snapshot SQLite has already fixed.
        """
        scopes = getattr(self, "_census_scopes", None)
        tx = self._read_tx or self._tx or (scopes[0] if scopes else None)
        if tx is None:
            return {row["name"]: row["sql"] for row in self.read(
                "SELECT name, sql FROM sqlite_master WHERE type='table'")}
        cached = getattr(self, "_table_census", None)
        if cached is None or cached[0] is not tx:
            cached = (tx, {row["name"]: row["sql"] for row in self.read(
                "SELECT name, sql FROM sqlite_master WHERE type='table'")})
            self._table_census = cached
        return cached[1]

    def table_exists(self, name: str) -> bool:
        """Whether the store carries ``name``, from the one per-snapshot ``tables()`` census."""
        return name in self.tables()

    def table_sql(self, name: str) -> str | None:
        """``name``'s CREATE statement, or ``None``, from the one per-snapshot ``tables()`` census."""
        return self.tables().get(name)

    # ------------------------------------------------------------------ once-only acts

    @contextmanager
    def once(self, key: str) -> Iterator["Act"]:
        """The once-only act for ``key``: its recorded intent and outcome, and the three ways to change them. The lock
        covers this read and each of ``intend``, ``done`` and ``release`` (one short transaction each), never the act
        between them: an act may take seconds (a Door send), and the database keeps it once-only (the intent's primary
        key, ``outcome IS NULL``), across threads exactly as across processes."""
        if not isinstance(key, str) or not key.strip():
            raise StoreError("a once-only key is a non-empty string")
        with self._held():
            if self._read_tx is not None:
                raise StoreError("once() inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("once() inside an open write transaction: an intent commits on its own, before the act")
            act = Act(self, key, self._once_row(key))
        yield act

    # ------------------------------------------------------------------ the journal

    def event(self, module: str, kind: str, **fields) -> int:
        """Append one journal event as ``module``, in a short transaction of its own (``Tx.event`` inside one)."""
        with self.write(module) as tx:
            return tx.event(kind, **fields)

    def events(self, *, since: float | None = None, until: float | None = None, kinds: Sequence[str] = (),
               program: str | None = None, limit: int | None = None) -> list[dict]:
        """Journal events, oldest first, each with its ``body`` fields spread in (``id``, ``at``, ``kind``, ``module``,
        ``program``, ``session``, ``subject``, then the fields)."""
        where, args = [], []
        if since is not None:
            where.append("at >= ?")
            args.append(since)
        if until is not None:
            where.append("at < ?")
            args.append(until)
        if kinds:
            where.append(f"kind IN ({','.join('?' * len(kinds))})")
            args.extend(kinds)
        if program is not None:
            where.append("program = ?")
            args.append(program)
        sql = "SELECT * FROM engine_events" + (f" WHERE {' AND '.join(where)}" if where else "") + " ORDER BY at, id"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        out = []
        for row in self.read(sql, args):
            body = json.loads(row["body"]) if row["body"] else {}
            out.append({**{k: row[k] for k in ("id", "at", "kind", "module", "program", "session", "subject")},
                        **{k: v for k, v in body.items() if k not in ("id", "at", "kind", "module")}})
        return out

    def intents_pending(self) -> list[Pending]:
        """Every intent with no outcome, oldest first: an act that may or may not have happened. Column-safe on a
        store that predates ``ENGINE_SCHEMA`` Step 7 (its typed fields answer ``None``)."""
        with self._held():
            rows = self._run("SELECT * FROM engine_once WHERE outcome IS NULL "
                             "ORDER BY intent_at, key").fetchall()
        return [Pending(r["key"], json.loads(r["intent"]), r["intent_at"],
                        r["owner_module"] if "owner_module" in r.keys() else None,
                        r["intent_kind"] if "intent_kind" in r.keys() else None,
                        r["target_key"] if "target_key" in r.keys() else None) for r in rows]

    def pending_once(self, owner_module: str | None = None,
                     intent_kind: str | None = None) -> list[Pending]:
        """Pending intents (``outcome IS NULL``) filtered by the typed columns, oldest first: the W6-P1 typed
        reconciliation query (a store that predates ``ENGINE_SCHEMA`` Step 7 has no such columns and raises)."""
        where, args = ["outcome IS NULL"], []
        if owner_module is not None:
            where.append("owner_module = ?")
            args.append(owner_module)
        if intent_kind is not None:
            where.append("intent_kind = ?")
            args.append(intent_kind)
        with self._held():
            rows = self._run("SELECT * FROM engine_once WHERE " + " AND ".join(where)
                             + " ORDER BY intent_at, key", args).fetchall()
        return [Pending(r["key"], json.loads(r["intent"]), r["intent_at"],
                        r["owner_module"], r["intent_kind"], r["target_key"]) for r in rows]

    # ------------------------------------------------------------------ backup

    def backup(self, dest: str | os.PathLike) -> Path:
        """SQLite's online copy into ``dest`` (written beside it, then renamed into place); never the live file."""
        with self._held():
            if self._read_tx is not None:
                raise StoreError("backup() inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("backup() inside an open write transaction")
            dest = Path(dest).expanduser()
            if self.path is not None and dest.resolve() == self.path:
                raise StoreError("a backup never overwrites the live store")
            dest.parent.mkdir(parents=True, exist_ok=True)
            partial = dest.with_name(f"{dest.name}.partial-{os.getpid()}")
            target = sqlite3.connect(partial)
            try:
                self.db.backup(target)
            finally:
                target.close()
            os.replace(partial, dest)
            return dest

    # ------------------------------------------------------------------ hidden machinery

    def _hydrate_schema_table(self) -> None:
        """Read ``engine_schema`` into this store's in-memory schema state, with or without the Step 9 floor columns.

        A store written by this build carries ``min_writer_version`` and ``min_reader_version``; a fresh database whose
        Step 9 has not run yet, a backup taken before it, and a ``Store.reader()`` opened on either hydrate from
        ``name, version`` alone with both floors empty — never an ``OperationalError`` for a column that does not exist."""
        columns = {row["name"] for row in self._run("PRAGMA table_info(engine_schema)")}
        if "min_writer_version" in columns and "min_reader_version" in columns:
            rows = self._run("SELECT name, version, min_writer_version, min_reader_version FROM engine_schema").fetchall()
            self._versions = {row["name"]: row["version"] for row in rows}
            self._min_writers = {row["name"]: row["min_writer_version"] for row in rows}
            self._min_readers = {row["name"]: row["min_reader_version"] for row in rows}
            self._has_floor_columns = True
        else:
            self._versions = {row["name"]: row["version"]
                              for row in self._run("SELECT name, version FROM engine_schema").fetchall()}
            self._min_writers, self._min_readers = {}, {}
            self._has_floor_columns = False

    def _disk_floors(self, name: str) -> tuple[int, int]:
        """A schema row's live ``(min_writer_version, min_reader_version)``; ``(0, 0)`` before Step 9 or with no row."""
        if not self._has_floor_columns:
            return 0, 0
        row = self._run("SELECT min_writer_version, min_reader_version FROM engine_schema WHERE name=?",
                        (name,)).fetchone()
        return (int(row[0]), int(row[1])) if row is not None else (0, 0)

    def _enforce_writer_floors(self, wanted: frozenset[str]) -> None:
        """The breaking-epoch fence at the outermost write, inside its ``BEGIN IMMEDIATE``.

        One indexed read of the positive writer floors (no rows in the steady state: an additive release leaves every
        floor at 0, so an un-restarted old build is never locked out). A floor whose module this transaction declares,
        or ``engine``'s own floor, above this build's code version refuses the whole transaction with
        ``StaleBuildError``: the caller rolls back, so not a byte is written."""
        rows = self._run("SELECT name, min_writer_version FROM engine_schema WHERE min_writer_version > 0").fetchall()
        for row in rows:
            name, floor = row["name"], int(row["min_writer_version"])
            if name.split(".", 1)[0] not in wanted and name != "engine":
                continue
            code_version = _code_version_for(name, self._code_versions)
            if floor > code_version:
                raise StaleBuildError(name, floor, code_version)

    def _enforce_intend_floor(self) -> None:
        """The breaking-epoch fence for a new external act, inside ``Act.intend``'s own transaction.

        Only ``Act.intend``: ``Act.done``, ``Act.release`` and retirement drops never raise ``StaleBuildError`` (C12),
        so an external side effect already executed always records its receipt. ``engine``'s floor alone is read; a
        store without the Step 9 columns has no floor and never refuses."""
        if not getattr(self, "_has_floor_columns", False):
            return
        row = self._run("SELECT min_writer_version FROM engine_schema WHERE name='engine'").fetchone()
        if row is None:
            return
        floor = int(row[0])
        code_version = _code_version_for("engine", self._code_versions)
        if floor > code_version:
            raise StaleBuildError("engine", floor, code_version)

    @contextmanager
    def _held(self) -> Iterator[None]:
        """The store's one lock, around every use of its connection and of the state beside it (the authorizer's
        ``_mode`` and ``_denied``, the open ``_tx``, the schema ``_versions``): any thread may use the store, one at a
        time. Re-entrant, so a write nests and a schema step writes on the thread that holds it. A thread waits for
        another's statement or transaction as a process waits for another process's, and after ``LOCK_SECONDS`` is
        refused (nothing done), never hung: a thread that holds the store while it waits on another thread that needs
        it would otherwise wait forever."""
        if not self._lock.acquire(timeout=LOCK_SECONDS):
            raise StoreError(f"the store stayed in use by another thread for {LOCK_SECONDS:g} s: refused, nothing done "
                             "(a thread holding the store must never wait on another thread that needs it)")
        try:
            yield
        finally:
            self._lock.release()

    def _authorize(self, action, arg1, arg2, db_name, source):
        mode = self._mode
        if mode is _TRUSTED or action in _READS:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA:
            if arg1 in _READ_PRAGMAS and (arg2 is None or arg1 in _INTROSPECTION_PRAGMAS):
                return sqlite3.SQLITE_OK
            if (arg1 == "quick_check" and getattr(self, "_in_schema", False)
                    and mode is not _READ_ONLY and isinstance(arg2, str)
                    and any(arg2.startswith(prefix) for prefix in ((mode,) if isinstance(mode, str) else mode))):
                # SQLite validates ADD COLUMN CHECK with an internal quick_check(table) during schema admission.
                return sqlite3.SQLITE_OK
            return self._deny(f"PRAGMA {arg1} belongs to the store")
        if mode is _READ_ONLY:
            return self._deny("a read never writes")
        names = _WRITES.get(action)
        if names is None and getattr(self, "_in_schema", False):
            names = _SCHEMA_WRITES.get(action)   # a schema step may drop only its own module's tables and indexes
        if names is None:
            return self._deny("only inserts, updates, deletes and additive DDL on the module's own tables")
        if (db_name == "temp" and getattr(self, "_in_schema", False)
                and isinstance(arg1, str) and arg1.startswith("sqlite_")):
            # SQLite's own temp-schema bookkeeping while a migration's ALTER TABLE renames a module table.
            return sqlite3.SQLITE_OK
        schema_column_drop = (action == sqlite3.SQLITE_ALTER_TABLE and getattr(self, "_in_schema", False)
                              and arg1 == "main" and isinstance(db_name, str) and bool(db_name))
        if db_name not in (None, "main") and not schema_column_drop:
            return self._deny(f"the store has one database (not {db_name})")
        args = (arg1, arg2)
        prefixes = (mode,) if isinstance(mode, str) else mode
        for i in names:
            name = args[i] or ""
            if name.startswith("sqlite_"):
                continue   # SQLite's own names (sqlite_master, sqlite_sequence, autoindexes); no user object has one
            if not any(name.startswith(p) for p in prefixes):
                if len(prefixes) == 1:
                    p = prefixes[0]
                    return self._deny(f"module {p[:-1]!r} may write only {p}* tables, not {name}")
                mods = "+".join(p[:-1] for p in prefixes)
                allowed_desc = ", ".join(f"{p}*" for p in prefixes)
                return self._deny(f"modules {mods!r} may write only {allowed_desc} tables, not {name}")
        return sqlite3.SQLITE_OK

    def _deny(self, why: str) -> int:
        self._denied = why
        return sqlite3.SQLITE_DENY

    def _execute(self, mode, sql: str, args: Sequence, refused: str, many: bool = False):
        """Every statement runs here, under ``mode``'s rule and the store's lock; SQLite's own errors (a duplicate key
        …) pass unchanged. A caller that fetches rows from the cursor holds the lock across the fetch as well (``read``,
        ``_once_row``; a ``Tx``'s rows are fetched inside its transaction, which holds it)."""
        with self._held():
            previous, self._mode, self._denied = self._mode, mode, None
            try:
                return self.db.executemany(sql, args) if many else self.db.execute(sql, args)
            except sqlite3.DatabaseError:
                if self._denied:
                    raise WriteRefused(f"{refused}: {self._denied}") from None
                raise
            finally:
                self._mode = previous

    def _run(self, sql: str, args: Sequence = ()):
        """The store's own statements (its tables, transaction control): trusted."""
        return self._execute(_TRUSTED, sql, args, "the store")

    def _rollback(self) -> None:
        with self._held():
            if self.db.in_transaction:
                self._run("ROLLBACK")

    def _once_row(self, key: str) -> sqlite3.Row | None:
        with self._held():
            return self._run("SELECT * FROM engine_once WHERE key=?", (key,)).fetchone()

    @contextmanager
    def _own(self) -> Iterator[None]:
        """One short trusted transaction of the store's own (an intent, an outcome, a release), under the lock from
        ``BEGIN`` to ``COMMIT``."""
        with self._held():
            if self._read_tx is not None:
                raise StoreError("a once-only record inside an open read_snapshot()")
            if self._tx is not None:
                raise StoreError("a once-only record inside an open write transaction")
            self._run("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._rollback()
                raise
            self._run("COMMIT")

    def _consume_restore_marker(self) -> None:
        """Consume the Group N restore marker beside the store file, in two crash-safe steps (W2-A §6.2).

        Step 1 is one ``BEGIN IMMEDIATE`` that holds non-terminal messages and rearmable handover presentations, alerts
        the manager for a corrupt marker (strictly after the hold sweep, so the alert itself stays pending) and records
        one ``engine_restore_receipts`` row; it commits before Step 2 touches the marker (the ``consumed_at`` rewrite,
        or the atomic quarantine rename). A retry that finds the receipt already recorded skips Step 1 entirely, so
        operator-released rows are never re-held and the alert is never duplicated. A corrupt marker never refuses the
        store's boot."""
        if self.path is None:
            return
        marker_path = self.path.parent / RESTORE_MARKER_NAME
        info = _classify_restore_marker(marker_path)
        if info is None or info["consumed"]:
            return   # normal boot, or a marker already consumed: a complete no-op, nothing written
        marker_class = info["marker_class"]
        receipt_id = info["receipt_id"]
        status = info["status"]
        quarantined_path = info["quarantined_path"]
        with self._own():
            existing = self._run(
                "SELECT receipt_id, status, quarantined_path FROM engine_restore_receipts WHERE receipt_id = ?",
                (receipt_id,),
            ).fetchone()
            if existing is not None:
                # A crash retry: Step 1 already committed. Skip every hold, abandon, presentation hold and alert.
                if marker_class != "valid" and existing["quarantined_path"]:
                    quarantined_path = existing["quarantined_path"]
            else:
                hold_why = "restore" if marker_class == "valid" else "restore_marker_corrupt"
                held_messages, held_presentations = 0, 0
                has_msg = self._run(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_messages'").fetchone() is not None
                if has_msg:
                    # 1 · the hold sweep FIRST, so nothing it holds blocks the corrupt-marker alert below
                    held_messages = self._run(
                        "UPDATE msg_messages SET state='held', why=?, waiting_for=NULL, version=version+1 "
                        "WHERE state IN ('pending', 'delivering', 'uncertain')",
                        (hold_why,),
                    ).rowcount
                    # 2 · fence pre-restore sending witnesses, preserving any evidence they already carry
                    has_attempts = self._run(
                        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='msg_attempts'"
                    ).fetchone() is not None
                    if has_attempts:
                        abandon_evidence = _dump({"reason": hold_why, "receipt_id": receipt_id})
                        self._run(
                            "UPDATE msg_attempts SET state='abandoned', evidence=COALESCE(evidence, ?) "
                            "WHERE state='sending' AND message IN ("
                            "SELECT id FROM msg_messages WHERE state='held' AND why=?)",
                            (abandon_evidence, hold_why),
                        )
                    # 3 · rearmable handover presentations held too
                    held_presentations = self._run(
                        "UPDATE msg_messages SET state='held', why=?, settled_at=NULL, version=version+1 "
                        "WHERE about LIKE 'handover:M-%' AND state IN ('withdrawn', 'returned') "
                        "AND why IN ('review_owner_changed', 'review_route_unavailable')",
                        (hold_why,),
                    ).rowcount
                    # 4 · the corrupt-marker alert SECOND (strictly after 1-3), one insert per receipt
                    if marker_class in ("malformed", "unreadable"):
                        now_ts = time.time()
                        alert_key = f"restore-marker-corrupt:{receipt_id}"
                        alert_body = (
                            f"Restore marker quarantined ({marker_class}): receipt_id={receipt_id}, "
                            f"quarantined_path={quarantined_path}."
                        )
                        alert_sha = hashlib.sha256(alert_body.encode("utf-8")).hexdigest()
                        self._run(
                            'INSERT OR IGNORE INTO msg_messages('
                            'key, kind, sender, authority, sender_actor, sender_class, author_kind, '
                            'recipient, "when", body, body_sha, state, created_at, due_at'
                            ") VALUES (?, 'notice', 'engine', 'system', 'engine', 'system', 'system_notice', "
                            "'manager', 'now', ?, ?, 'pending', ?, ?)",
                            (alert_key, alert_body, alert_sha, now_ts, now_ts),
                        )
                # 5 · the receipt LAST in Step 1
                details: dict[str, Any] = {"marker_path": str(marker_path)}
                if marker_class == "valid":
                    details.update({
                        "group": info["payload"]["group"],
                        "snapshot": info["payload"]["snapshot"],
                        "restored_at": info["payload"]["restored_at"],
                        "phase": info["payload"].get("phase"),
                    })
                elif info.get("reason"):
                    details["reason"] = info["reason"]
                self._run(
                    "INSERT INTO engine_restore_receipts("
                    "receipt_id, marker_class, status, quarantined_path, "
                    "held_messages, held_presentations, recorded_at, details_json"
                    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (receipt_id, marker_class, status, quarantined_path,
                     held_messages, held_presentations, time.time(), _dump(details)),
                )
        # Step 2, strictly after Step 1 committed (never before). ``os.fsync``/``os.replace`` stay attribute lookups
        # on ``os`` so a test can observe the exact staged-fsync → replace → directory-fsync sequence.
        if marker_class == "valid":
            updated = dict(info["payload"])   # every original key, unknown additive ones included
            updated["consumed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            tmp = marker_path.with_name(f".{RESTORE_MARKER_NAME}.tmp-{os.getpid()}-{threading.get_ident()}")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.fchmod(fd, 0o600)
                with os.fdopen(fd, "wb") as handle:
                    handle.write(json.dumps(updated, indent=2, sort_keys=True).encode("utf-8") + b"\n")
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp, marker_path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            _fsync_dir(marker_path.parent)
        else:
            os.replace(marker_path, quarantined_path)
            _fsync_dir(marker_path.parent)


class ReadSnapshot:
    """The read-only statements of one open snapshot; it is unusable after its outermost context ends."""

    def __init__(self, store: Store):
        self.store = store
        self._closed = False

    def read(self, sql: str, args: Sequence = ()) -> list[sqlite3.Row]:
        with self.store._held():
            if self._closed or self.store._read_tx is None:
                raise StoreError("this read snapshot has ended")
            return self.store._execute(_READ_ONLY, sql, args, "read_snapshot() never writes").fetchall()

    def tables(self) -> dict[str, str]:
        """Every table's name → CREATE statement, from the open snapshot's one per-snapshot census."""
        with self.store._held():
            if self._closed or self.store._read_tx is None:
                raise StoreError("this read snapshot has ended")
            return self.store.tables()

    def table_exists(self, name: str) -> bool:
        """Whether the store carries ``name``, from the open snapshot's one per-snapshot census."""
        with self.store._held():
            if self._closed or self.store._read_tx is None:
                raise StoreError("this read snapshot has ended")
            return self.store.table_exists(name)

    def table_sql(self, name: str) -> str | None:
        """``name``'s CREATE statement, or ``None``, from the open snapshot's one per-snapshot census."""
        with self.store._held():
            if self._closed or self.store._read_tx is None:
                raise StoreError("this read snapshot has ended")
            return self.store.table_sql(name)


class Tx:
    """One open transaction, scoped to one module or a declared set of them: ``execute``/``executemany`` write only
    under the scoped prefixes. It belongs to the thread that opened it (which holds the store's lock until the
    outermost transaction ends); used from another thread, it waits for that end and is then refused as ended. A
    nested ``Store.write`` inside the set yields a fresh child ``Tx``: no nested ``BEGIN``/``COMMIT``/savepoint."""

    def __init__(self, store: Store, modules: str | tuple[str, ...]):
        mods = (modules,) if isinstance(modules, str) else tuple(modules)
        self.store = store
        self.modules: frozenset[str] = frozenset(mods)
        self.prefixes: tuple[str, ...] = tuple(f"{m}_" for m in mods)
        self.module: str = mods[0] if len(mods) == 1 else "+".join(mods)
        self.prefix: str | None = self.prefixes[0] if len(self.prefixes) == 1 else None
        self._active: bool = True
        # A root has no self-reference: dropping an ended Tx must not defer Store cleanup to cyclic GC.
        self._root = (store._tx._root or store._tx) if store._tx is not None else None
        self._last_event_id: int | None = None

    def execute(self, sql: str, args: Sequence = ()) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self.prefixes, sql, args, f"{self.module} write refused")

    def executemany(self, sql: str, rows: Sequence[Sequence]) -> sqlite3.Cursor:
        with self.store._held():
            self._open()
            return self.store._execute(self.prefixes, sql, rows, f"{self.module} write refused", many=True)

    def event(self, kind: str, *, at: float | None = None, program: str | None = None, session: str | None = None,
              subject: str | None = None, module: str | None = None, **fields) -> int:
        """Append one journal event inside this transaction, recorded as the one writer the kind allows (§21). The
        store writes the row, never the module's SQL, so the prefix rule stays exceptionless. ``kind``: one of
        EVENT_KINDS; ``module`` names the writer explicitly when the transaction declares more than one possible one.
        → its id, also recorded on the root Tx for Store.last_tx_event_id after commit."""
        with self.store._held():
            self._open()
            if kind not in EVENT_KINDS:
                raise StoreError(f"{kind!r} is not an event kind (the closed list: {', '.join(EVENT_KINDS)})")
            allowed = self.modules.intersection(WRITERS[kind])
            if module is not None:
                if module not in allowed:
                    raise WriteRefused(f"{kind} is recorded by {' or '.join(WRITERS[kind])}, never by {module} "
                                       "(one writer per kind)")
                writer = module
            else:
                if len(allowed) == 0:
                    raise WriteRefused(f"{kind} is recorded by {' or '.join(WRITERS[kind])}, never by {self.module} "
                                       "(one writer per kind)")
                if len(allowed) > 1:
                    raise WriteRefused(f"{kind} has multiple authorized writers in {self.module} "
                                       f"({', '.join(sorted(allowed))}): pass module= explicitly")
                writer = next(iter(allowed))
            cursor = self.store._run(
                "INSERT INTO engine_events(at, kind, module, program, session, subject, body) VALUES (?,?,?,?,?,?,?)",
                (time.time() if at is None else float(at), kind, writer, program, session, subject, _dump(fields)))
            eid = int(cursor.lastrowid)
            root_tx = self._root or self
            root_tx._last_event_id = eid
            return eid

    def _open(self) -> None:
        if not self._active or self.store._tx is not self:
            raise StoreError("this transaction has ended")


class Act:
    """One once-only key as recorded: ``intent`` (dict or None), ``outcome`` (str or None) and ``evidence``."""

    def __init__(self, store: Store, key: str, row: sqlite3.Row | None):
        self.store = store
        self.key = key
        self._load(row)

    def _load(self, row: sqlite3.Row | None) -> None:
        self.intent: dict | None = json.loads(row["intent"]) if row else None
        self.intent_at: float | None = row["intent_at"] if row else None
        self.outcome: str | None = row["outcome"] if row else None
        self.outcome_at: float | None = row["outcome_at"] if row else None
        self.evidence: dict | None = json.loads(row["evidence"]) if row and row["evidence"] else None
        columns = row.keys() if row is not None else ()
        self.owner_module: str | None = row["owner_module"] if "owner_module" in columns else None
        self.intent_kind: str | None = row["intent_kind"] if "intent_kind" in columns else None
        self.target_key: str | None = row["target_key"] if "target_key" in columns else None

    # @beacon[
    #   id=engine-store@Act.intend,
    #   slice_labels=opc-engine,opc-data-map,
    #   kind=ast,
    #   comment=Commit one typed intent before any external effect, inside its own BEGIN IMMEDIATE, with the caller's read-only guard first. The engine's breaking writer floor is checked here and only here in the once-only act: a stale build never starts a new external act, while Act.done and Act.release always record or free an act that already happened (C12).,
    # ]
    def intend(self, intent: dict, *, owner_module: str | None = None, intent_kind: str | None = None,
               target_key: str | None = None,
               guard: Callable[[ReadSnapshot], bool] | None = None) -> dict:
        """Commit intent before effect. A caller's ``guard`` runs read-only inside the same ``BEGIN IMMEDIATE`` before
        the row is written, so a falsy answer raises ``OnceCancelled`` with zero rows.

        The store's ``engine`` breaking floor also fences here, before the row: a build older than the store's breaking
        epoch never starts a new external act (``StaleBuildError``). ``done`` and ``release`` never check it (C12).

        A typed act names its owner and kind: ``owner_module`` (one of ``MODULES``), ``intent_kind`` and ``target_key``
        must all be non-empty strings, or the intent is refused with ``ValueError`` before ``BEGIN IMMEDIATE`` opens —
        nothing is written and no transaction is taken (``FM-5``). The ``ENGINE_SCHEMA`` Step 8 trigger
        ``engine_once_require_typed`` is the same rule at the SQLite boundary, for an old-snapshot child whose own
        Python predates it."""
        if self.outcome is not None:
            raise OnceRefused(f"{self.key} was already acted on ({self.outcome}); it is never acted on again")
        if self.intent is not None:
            raise OnceRefused(f"{self.key} already holds an intent: reconcile it, never replace it")
        if not isinstance(owner_module, str) or not owner_module.strip() or owner_module not in MODULES:
            raise ValueError(f"owner_module must be one of {MODULES}, got {owner_module!r}")
        if not isinstance(intent_kind, str) or not intent_kind.strip():
            raise ValueError(f"intent_kind must be a non-empty string, got {intent_kind!r}")
        if not isinstance(target_key, str) or not target_key.strip():
            raise ValueError(f"target_key must be a non-empty string, got {target_key!r}")
        text, at = _dump(intent), time.time()
        try:
            with self.store._own():
                self.store._enforce_intend_floor()   # W5-B.6: engine's breaking floor fences a NEW external act only
                if guard is not None:
                    snap = self.store._read_tx = ReadSnapshot(self.store)
                    try:
                        allowed = bool(guard(snap))
                    finally:
                        snap._closed = True
                        self.store._read_tx = None
                    if not allowed:
                        raise OnceCancelled(f"{self.key}: caller guard refused before intent")
                self.store._run(
                    "INSERT INTO engine_once(key, intent, intent_at, owner_module, intent_kind, target_key) "
                    "VALUES (?,?,?,?,?,?)", (self.key, text, at, owner_module, intent_kind, target_key))
        except sqlite3.IntegrityError:
            self._load(self.store._once_row(self.key))
            raise OnceRefused(f"{self.key}: another process recorded its intent first") from None
        self.intent, self.intent_at = json.loads(text), at
        self.owner_module, self.intent_kind, self.target_key = owner_module, intent_kind, target_key
        return self.intent

    def done(self, outcome: str, evidence: dict | None = None) -> str:
        """Record the outcome after the act; the first outcome recorded for a key wins. → the recorded outcome."""
        if not isinstance(outcome, str) or not outcome:
            raise StoreError("an outcome is a non-empty string")
        if self.intent is None:
            raise StoreError(f"{self.key}: done() before intend(); the intent is recorded before the act")
        with self.store._own():
            changed = self.store._run(
                "UPDATE engine_once SET outcome=?, outcome_at=?, evidence=? WHERE key=? AND outcome IS NULL",
                (outcome, time.time(), _dump(evidence) if evidence is not None else None, self.key)).rowcount
        row = self.store._once_row(self.key)
        if not changed and row is None:
            raise OnceRefused(f"{self.key} was released while this act ran; nothing recorded")
        self._load(row)
        return self.outcome

    def release(self) -> None:
        """Free a key on which nothing was done, so it may be acted on again. An act with an outcome never is."""
        if self.outcome is not None:
            raise OnceRefused(f"{self.key} was acted on ({self.outcome}); it is never released")
        with self.store._own():
            self.store._run("DELETE FROM engine_once WHERE key=? AND outcome IS NULL", (self.key,))
        self._load(self.store._once_row(self.key))
        if self.outcome is not None:
            raise OnceRefused(f"{self.key} was acted on by another process ({self.outcome}); not released")
